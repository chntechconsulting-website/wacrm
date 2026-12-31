"""Isolated tests for the WA HRMS Onboarding API integration.

No test ever contacts WA HRMS: the HTTP client is exercised against an
``httpx.MockTransport`` and router/webhook tests use an in-memory SQLite
database. Covers the documented contract (base URL, ``woa_...`` auth, strict
bodies, read/write retry rules), webhook HMAC verification and idempotency,
event polling checkpoints, mirror convergence and integration administration.
"""

import hashlib
import hmac
import json
import os
import sys
import time
import unittest
from contextlib import ExitStack, contextmanager
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import models  # noqa: F401 - registers every model on Base.metadata
from database import Base, get_db
from integrations.wahrms_channel_partner.client import ChannelPartnerAPIError
from integrations.wahrms_onboarding import config as onboarding_config
from integrations.wahrms_onboarding.client import (
    OnboardingAPIError,
    OnboardingClient,
    OnboardingNotConfigured,
)
from integrations.wahrms_onboarding.config import (
    CHANNEL_PARTNER_KEY_MESSAGE,
    DEFAULT_BASE_URL,
    EffectiveConfig,
    decrypt_secret,
    effective_webhook_secret,
    load_effective_config,
    mask_secret,
    normalise_base_url,
    save_configuration,
    validate_api_key,
)
from integrations.wahrms_onboarding.webhook import webhook_router
from models.audit_log import AuditLog
from models.user import User
from models.wahrms_onboarding import (
    WahrmsOnboardingCase,
    WahrmsOnboardingIntegration,
    WahrmsOnboardingSyncCheckpoint,
    WahrmsOnboardingWebhookEvent,
    WahrmsOnboardingWebhookRejection,
)
from routers import wahrms_onboarding as onboarding_router
from routers.wahrms_onboarding import (
    add_note,
    cancel_onboarding,
    complete_onboarding,
    create_onboarding,
    extend_trial,
    get_integration_settings,
    get_onboarding,
    get_onboarding_settings,
    list_events,
    list_onboardings,
    onboarding_http_error,
    preview_payment_link,
    provision_onboarding,
    quote_onboarding,
    reprocess_event,
    require_wahrms_onboarding_edit,
    require_wahrms_onboarding_integration_access,
    require_wahrms_onboarding_view,
    resend_link,
    revoke_link,
    send_form,
    send_link,
    set_hold,
    start_trial,
    test_integration_connection,
    update_integration_settings,
    update_link_expiry,
    update_onboarding,
    update_onboarding_settings,
    poll_events_now,
)
from schemas.wahrms_onboarding import (
    AddNoteRequest,
    CancelRequest,
    ExtendTrialRequest,
    HoldRequest,
    IntegrationUpdateRequest,
    LinkExpiryRequest,
    OnboardingCreateRequest,
    OnboardingQuoteRequest,
    OnboardingSettingsUpdateRequest,
    OnboardingUpdateRequest,
)
from services.tenant_context import clear_session_tenant, set_session_tenant
from services.wahrms_onboarding_sync import (
    apply_event,
    checkpoint_snapshot,
    get_checkpoint,
    mark_event,
    poll_events_once,
    process_webhook_event,
    record_webhook_rejection,
    run_event_poll,
    store_webhook_event,
    sync_onboarding_list,
    upsert_onboarding,
    verify_webhook_signature,
)

BASE_URL = "https://api.example.com/api/v1/integrations/onboarding"
API_KEY = "woa_test_key_1234"
WEBHOOK_SECRET = "whsec_test_secret_1234"


def make_config(**overrides) -> EffectiveConfig:
    values = {
        "base_url": BASE_URL,
        "api_key": API_KEY,
        "base_url_source": "environment",
        "api_key_source": "environment",
    }
    values.update(overrides)
    return EffectiveConfig(**values)


def unconfigured_config() -> EffectiveConfig:
    return EffectiveConfig(
        base_url=BASE_URL,
        api_key="",
        base_url_source="environment",
        api_key_source="none",
    )


def sign(body: bytes, timestamp: int, secret: str = WEBHOOK_SECRET) -> str:
    digest = hmac.new(
        secret.encode("utf-8"),
        f"{timestamp}.".encode("utf-8") + body,
        hashlib.sha256,
    ).hexdigest()
    return f"t={timestamp},v1={digest}"


class FakeOnboardingClient:
    """Stand-in for the onboarding HTTP client; never reaches the network."""

    calls = []
    error = None
    response = {"id": "ob-1"}
    list_events_handler = None

    def __init__(self, config):
        self.config = config

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def method(*args, **kwargs):
            type(self).calls.append((name, args, kwargs))
            if name == "list_events" and type(self).list_events_handler is not None:
                return type(self).list_events_handler(*args, **kwargs)
            if type(self).error is not None:
                raise type(self).error
            value = type(self).response
            if isinstance(value, dict):
                return json.loads(json.dumps(value))
            return value

        return method


# ===========================================================================
# HTTP client tests
# ===========================================================================
class OnboardingClientTests(unittest.TestCase):
    def _client(self, handler, **kwargs):
        kwargs.setdefault("sleep_func", lambda _seconds: None)
        return OnboardingClient(
            make_config(),
            transport=httpx.MockTransport(handler),
            **kwargs,
        )

    def _capture(self, method_name, *args, status_code=200, response=None, **kwargs):
        seen = {}
        payload = response if response is not None else {"ok": True}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["request"] = request
            return httpx.Response(status_code, json=payload)

        client_kwargs = {}
        if "sleep_func" in kwargs:
            client_kwargs["sleep_func"] = kwargs.pop("sleep_func")
        with self._client(handler, **client_kwargs) as client:
            result = getattr(client, method_name)(*args, **kwargs)
        return seen["request"], result

    def test_base_url_auth_and_user_agent(self):
        request, result = self._capture("list_onboardings")
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.url.path, "/api/v1/integrations/onboarding")
        self.assertEqual(request.headers["Authorization"], f"Bearer {API_KEY}")
        self.assertEqual(request.headers["Accept"], "application/json")
        self.assertEqual(request.headers["User-Agent"], "WaCRM-Onboarding/1.0")
        self.assertEqual(result, {"ok": True})

    def test_list_onboardings_forwards_filters_and_hold(self):
        request, _ = self._capture(
            "list_onboardings", stage="draft", agent="Asha", search="acme", hold=True
        )
        self.assertEqual(
            dict(request.url.params),
            {
                "stage": "draft",
                "agent": "Asha",
                "search": "acme",
                "hold": "true",
            },
        )

    def test_list_onboardings_omits_empty_filters_and_false_hold(self):
        request, _ = self._capture("list_onboardings", hold=False)
        self.assertEqual(dict(request.url.params), {})

    def test_quote_posts_json_to_quote(self):
        payload = {
            "planId": "professional",
            "billingCycle": "yearly",
            "employeeCount": 120,
            "addOnSeats": {"attendance": 25},
            "manualDiscountBps": 500,
        }
        request, result = self._capture(
            "quote_onboarding", payload, response={"subtotalPaise": 2736000}
        )
        self.assertEqual(request.method, "POST")
        self.assertEqual(
            request.url.path, "/api/v1/integrations/onboarding/quote"
        )
        self.assertEqual(json.loads(request.content), payload)
        self.assertEqual(
            request.headers["Content-Type"], "application/json"
        )
        self.assertEqual(result, {"subtotalPaise": 2736000})

    def test_create_posts_to_root_and_accepts_201(self):
        payload = {
            "companyName": "Sri Lakshmi Textiles Pvt Ltd",
            "contactEmail": "karthik@srilakshmitextiles.in",
        }
        request, result = self._capture(
            "create_onboarding",
            payload,
            status_code=201,
            response={"id": "9b0e5c1a", "stage": "draft"},
        )
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.url.path, "/api/v1/integrations/onboarding")
        self.assertEqual(json.loads(request.content), payload)
        self.assertEqual(result["id"], "9b0e5c1a")

    def test_get_and_patch_use_uuid_path(self):
        request, result = self._capture(
            "get_onboarding", "9b0e5c1a", response={"id": "9b0e5c1a", "stage": "draft"}
        )
        self.assertEqual(request.method, "GET")
        self.assertEqual(
            request.url.path, "/api/v1/integrations/onboarding/9b0e5c1a"
        )
        self.assertEqual(result["stage"], "draft")

        request, _ = self._capture(
            "update_onboarding", "9b0e5c1a", {"employeeCount": 150}
        )
        self.assertEqual(request.method, "PATCH")
        self.assertEqual(
            request.url.path, "/api/v1/integrations/onboarding/9b0e5c1a"
        )
        self.assertEqual(json.loads(request.content), {"employeeCount": 150})

    def test_action_endpoints_match_the_contract(self):
        cases = [
            (
                "preview_payment_link",
                ("ob-1", {"days": 7}),
                "/ob-1/payment-link/preview",
                {"days": 7},
            ),
            (
                "preview_payment_link",
                ("ob-1", None),
                "/ob-1/payment-link/preview",
                {},
            ),
            (
                "send_link",
                ("ob-1", {"days": 7, "note": "Pay today"}),
                "/ob-1/send-link",
                {"days": 7, "note": "Pay today"},
            ),
            ("send_link", ("ob-1", None), "/ob-1/send-link", {}),
            ("resend_link", ("ob-1", {"days": 3}), "/ob-1/resend-link", {"days": 3}),
            ("resend_link", ("ob-1", None), "/ob-1/resend-link", {}),
            ("revoke_link", ("ob-1",), "/ob-1/revoke-link", {}),
            ("update_link_expiry", ("ob-1", 14), "/ob-1/link-expiry", {"days": 14}),
            ("start_trial", ("ob-1",), "/ob-1/start-trial", {}),
            (
                "extend_trial",
                ("ob-1", 5, "Customer asked"),
                "/ob-1/extend-trial",
                {"days": 5, "reason": "Customer asked"},
            ),
            (
                "set_hold",
                ("ob-1", True, "Documents pending"),
                "/ob-1/hold",
                {"onHold": True, "reason": "Documents pending"},
            ),
            ("set_hold", ("ob-1", False), "/ob-1/hold", {"onHold": False}),
            (
                "cancel_onboarding",
                ("ob-1", "Duplicate"),
                "/ob-1/cancel",
                {"reason": "Duplicate"},
            ),
            ("cancel_onboarding", ("ob-1",), "/ob-1/cancel", {}),
            (
                "add_note",
                ("ob-1", "Called the customer", "call"),
                "/ob-1/notes",
                {"note": "Called the customer", "channel": "call"},
            ),
            ("send_form", ("ob-1",), "/ob-1/send-form", {}),
            ("provision", ("ob-1",), "/ob-1/provision", {}),
            ("complete", ("ob-1",), "/ob-1/complete", {}),
        ]

        for method_name, args, suffix, expected_body in cases:
            with self.subTest(method=method_name, suffix=suffix, args=args):
                request, _ = self._capture(method_name, *args)
                self.assertEqual(request.method, "POST")
                self.assertEqual(
                    request.url.path,
                    f"/api/v1/integrations/onboarding{suffix}",
                )
                self.assertEqual(json.loads(request.content), expected_body)

    def test_settings_and_events_endpoints(self):
        request, _ = self._capture("get_settings", response={"trialDays": 14})
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.url.path, "/api/v1/integrations/onboarding/settings")

        request, _ = self._capture(
            "update_settings", {"linkValidityDays": 30}
        )
        self.assertEqual(request.method, "PUT")
        self.assertEqual(request.url.path, "/api/v1/integrations/onboarding/settings")
        self.assertEqual(json.loads(request.content), {"linkValidityDays": 30})

        request, _ = self._capture(
            "list_events",
            after=1532,
            limit=900,
            event_type="onboarding.stage_changed,onboarding.created",
        )
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.url.path, "/api/v1/integrations/onboarding/events")
        self.assertEqual(
            dict(request.url.params),
            {
                "after": "1532",
                "limit": "500",
                "type": "onboarding.stage_changed,onboarding.created",
            },
        )

    def test_events_limit_is_clamped_and_optional_type_omitted(self):
        request, _ = self._capture("list_events", after=0, limit=0)
        self.assertEqual(dict(request.url.params), {"after": "0", "limit": "100"})

    def test_get_retries_5xx_then_succeeds(self):
        calls = {"count": 0}
        sleeps = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls["count"] += 1
            if calls["count"] < 3:
                return httpx.Response(503, json={"message": "temporary"})
            return httpx.Response(200, json={"id": "ob-1"})

        with self._client(handler, sleep_func=sleeps.append) as client:
            result = client.get_onboarding("ob-1")

        self.assertEqual(calls["count"], 3)
        self.assertEqual(sleeps, [1, 2])
        self.assertEqual(result, {"id": "ob-1"})

    def test_read_only_posts_retry_5xx_and_transport_errors(self):
        for method_name, args in (
            ("quote_onboarding", ({"planId": "professional"},)),
            ("preview_payment_link", ("ob-1", {"days": 7})),
        ):
            with self.subTest(method=method_name):
                calls = {"count": 0}

                def handler(request: httpx.Request) -> httpx.Response:
                    calls["count"] += 1
                    if calls["count"] == 1:
                        return httpx.Response(500, json={"message": "boom"})
                    return httpx.Response(200, json={"ok": True})

                with self._client(handler) as client:
                    result = getattr(client, method_name)(*args)
                self.assertEqual(calls["count"], 2)
                self.assertEqual(result, {"ok": True})

                transport_calls = {"count": 0}

                def transport_handler(request: httpx.Request) -> httpx.Response:
                    transport_calls["count"] += 1
                    if transport_calls["count"] < 3:
                        raise httpx.ConnectError("offline")
                    return httpx.Response(200, json={"ok": True})

                with self._client(transport_handler) as client:
                    result = getattr(client, method_name)(*args)
                self.assertEqual(transport_calls["count"], 3)
                self.assertEqual(result, {"ok": True})

    def test_get_gives_up_after_max_retries(self):
        calls = {"count": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["count"] += 1
            raise httpx.ConnectError("offline")

        with self._client(handler) as client:
            with self.assertRaises(OnboardingAPIError) as ctx:
                client.list_onboardings()

        self.assertEqual(calls["count"], 3)
        self.assertIsNone(ctx.exception.status_code)
        self.assertIn("Could not reach WA HRMS", ctx.exception.message)

    def test_writes_never_retry_5xx_or_transport_errors(self):
        write_cases = [
            ("create_onboarding", ({"companyName": "X"},)),
            ("update_onboarding", ("ob-1", {"employeeCount": 10})),
            ("send_link", ("ob-1", {"days": 7})),
            ("resend_link", ("ob-1", {})),
            ("revoke_link", ("ob-1",)),
            ("update_link_expiry", ("ob-1", 7)),
            ("start_trial", ("ob-1",)),
            ("extend_trial", ("ob-1", 5, "reason")),
            ("set_hold", ("ob-1", True)),
            ("cancel_onboarding", ("ob-1", "reason")),
            ("add_note", ("ob-1", "note", "call")),
            ("send_form", ("ob-1",)),
            ("provision", ("ob-1",)),
            ("complete", ("ob-1",)),
            ("update_settings", ({"trialDays": 14},)),
        ]
        for method_name, args in write_cases:
            with self.subTest(method=method_name):
                calls = {"count": 0}

                def server_handler(request: httpx.Request) -> httpx.Response:
                    calls["count"] += 1
                    return httpx.Response(500, json={"message": "server error"})

                with self._client(server_handler) as client:
                    with self.assertRaises(OnboardingAPIError) as ctx:
                        getattr(client, method_name)(*args)
                self.assertEqual(calls["count"], 1)
                self.assertEqual(ctx.exception.status_code, 500)

                transport_calls = {"count": 0}

                def transport_handler(request: httpx.Request) -> httpx.Response:
                    transport_calls["count"] += 1
                    raise httpx.ReadTimeout("timed out")

                with self._client(transport_handler) as client:
                    with self.assertRaises(OnboardingAPIError) as ctx:
                        getattr(client, method_name)(*args)
                self.assertEqual(transport_calls["count"], 1)
                self.assertIsNone(ctx.exception.status_code)

    def test_writes_retry_429_honouring_retry_after_with_cap(self):
        calls = {"count": 0}
        sleeps = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls["count"] += 1
            if calls["count"] == 1:
                return httpx.Response(
                    429,
                    json={"statusCode": 429, "message": "Slow down."},
                    headers={"Retry-After": "7"},
                )
            return httpx.Response(201, json={"id": "ob-1"})

        with self._client(handler, sleep_func=sleeps.append) as client:
            result = client.create_onboarding({"companyName": "Acme"})

        self.assertEqual(calls["count"], 2)
        # Retry-After is honoured but capped so a request thread does not hang.
        self.assertEqual(sleeps, [5.0])
        self.assertEqual(result["id"], "ob-1")

    def test_gets_retry_429_honouring_retry_after(self):
        calls = {"count": 0}
        sleeps = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls["count"] += 1
            if calls["count"] == 1:
                return httpx.Response(
                    429,
                    json={"statusCode": 429, "message": "Slow down."},
                    headers={"Retry-After": "2"},
                )
            return httpx.Response(200, json={"id": "ob-1"})

        with self._client(handler, sleep_func=sleeps.append) as client:
            result = client.get_onboarding("ob-1")

        self.assertEqual(calls["count"], 2)
        self.assertEqual(sleeps, [2.0])
        self.assertEqual(result["id"], "ob-1")

    def test_429_exhaustion_surfaces_retry_after(self):
        calls = {"count": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["count"] += 1
            return httpx.Response(
                429,
                json={"statusCode": 429, "message": "Over 600 requests."},
                headers={"Retry-After": "60"},
            )

        with self._client(handler) as client:
            with self.assertRaises(OnboardingAPIError) as ctx:
                client.create_onboarding({"companyName": "Acme"})

        self.assertEqual(calls["count"], 3)
        self.assertEqual(ctx.exception.status_code, 429)
        self.assertEqual(ctx.exception.retry_after, 60.0)
        self.assertEqual(ctx.exception.message, "Over 600 requests.")

    def test_non_json_success_is_reported(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"<html>oops</html>")

        with self._client(handler) as client:
            with self.assertRaises(OnboardingAPIError) as ctx:
                client.list_onboardings()
        self.assertEqual(ctx.exception.status_code, 200)
        self.assertIn("non-JSON", ctx.exception.message)

    def test_error_shape_and_retry_after_parsing(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                409,
                json={
                    "statusCode": 409,
                    "message": "An open onboarding already exists.",
                    "errors": {"contactEmail": ["exists"]},
                },
                headers={"Retry-After": "12"},
            )

        with self._client(handler) as client:
            with self.assertRaises(OnboardingAPIError) as ctx:
                client.create_onboarding({"companyName": "Acme"})

        error = ctx.exception
        self.assertEqual(error.status_code, 409)
        self.assertEqual(error.message, "An open onboarding already exists.")
        self.assertEqual(error.errors, {"contactEmail": ["exists"]})
        self.assertEqual(error.retry_after, 12.0)

    def test_test_connection_uses_settings_without_retries(self):
        calls = {"count": 0}

        def ok_handler(request: httpx.Request) -> httpx.Response:
            calls["count"] += 1
            self.assertEqual(request.url.path, "/api/v1/integrations/onboarding/settings")
            return httpx.Response(
                200,
                json={
                    "linkValidityDays": 7,
                    "selfServeTrialEnabled": True,
                    "trialDays": 14,
                },
            )

        with self._client(ok_handler) as client:
            result = client.test_connection()
        self.assertTrue(result["ok"])
        self.assertEqual(result["status_code"], 200)
        self.assertEqual(result["endpoint"], "/settings")
        self.assertIsInstance(result["latency_ms"], int)
        self.assertEqual(result["response"]["linkValidityDays"], 7)
        self.assertEqual(calls["count"], 1)

        fail_calls = {"count": 0}

        def fail_handler(request: httpx.Request) -> httpx.Response:
            fail_calls["count"] += 1
            return httpx.Response(500, json={"message": "server exploded"})

        with self._client(fail_handler) as client:
            result = client.test_connection()
        self.assertFalse(result["ok"])
        self.assertEqual(result["status_code"], 500)
        self.assertEqual(fail_calls["count"], 1)

    def test_test_connection_hints_for_401_and_403(self):
        for status in (401, 403):
            with self.subTest(status=status):

                def handler(request: httpx.Request) -> httpx.Response:
                    return httpx.Response(status, json={"message": "no access"})

                with self._client(handler) as client:
                    result = client.test_connection()
                self.assertFalse(result["ok"])
                self.assertEqual(result["status_code"], status)
                self.assertIn("woa_", result["message"])
                self.assertIn("scope", result["message"])
                self.assertIn("wak_", result["message"])

    def test_unconfigured_and_channel_partner_keys_are_refused(self):
        with self.assertRaises(OnboardingNotConfigured):
            OnboardingClient(unconfigured_config())
        with self.assertRaises(OnboardingNotConfigured) as ctx:
            OnboardingClient(make_config(api_key="wak_partner_key"))
        self.assertEqual(str(ctx.exception), CHANNEL_PARTNER_KEY_MESSAGE)


# ===========================================================================
# Configuration, secrets and strict schema tests
# ===========================================================================
class OnboardingConfigAndSchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=cls.engine)
        cls.Session = sessionmaker(bind=cls.engine, autoflush=False, autocommit=False)

    def setUp(self):
        self.db = self.Session()
        self.db.query(WahrmsOnboardingIntegration).delete()
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def test_default_base_url_and_effective_config_sources(self):
        with patch.object(
            onboarding_config, "env_base_url", return_value=DEFAULT_BASE_URL
        ), patch.object(
            onboarding_config, "env_api_key", return_value="woa_env_key_5678"
        ):
            config = load_effective_config(self.db)
        self.assertEqual(config.base_url, DEFAULT_BASE_URL)
        self.assertEqual(config.api_key, "woa_env_key_5678")
        self.assertEqual(config.base_url_source, "environment")
        self.assertEqual(config.api_key_source, "environment")
        self.assertTrue(config.configured)
        self.assertFalse(config.is_channel_partner_key)

    def test_environment_channel_partner_key_is_flagged_not_configured(self):
        with patch.object(
            onboarding_config, "env_base_url", return_value=DEFAULT_BASE_URL
        ), patch.object(
            onboarding_config, "env_api_key", return_value="wak_env_key"
        ):
            config = load_effective_config(self.db)
        self.assertTrue(config.is_channel_partner_key)
        with self.assertRaises(OnboardingNotConfigured):
            OnboardingClient(config)

    def test_validate_api_key_rejects_channel_partner_keys(self):
        self.assertEqual(validate_api_key("  woa_abc123  "), "woa_abc123")
        for value in ("wak_abc", "  WAK_abc  "):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as ctx:
                    validate_api_key(value)
                self.assertEqual(str(ctx.exception), CHANNEL_PARTNER_KEY_MESSAGE)

    def test_save_configuration_encrypts_and_masks_secrets(self):
        with self.assertRaises(ValueError):
            save_configuration(self.db, api_key="wak_refused")

        row = save_configuration(
            self.db,
            base_url="https://api.wahrms.com/api/v1/integrations/onboarding/",
            set_base_url=True,
            api_key="woa_secret_key_1234",
            webhook_secret="whsec_signing_secret_9876",
        )
        self.assertEqual(
            row.base_url,
            "https://api.wahrms.com/api/v1/integrations/onboarding",
        )
        self.assertEqual(row.api_key_last4, "1234")
        self.assertEqual(row.webhook_secret_last4, "9876")
        self.assertNotIn("woa_secret_key_1234", row.api_key_encrypted or "")
        self.assertNotIn("whsec_signing_secret_9876", row.webhook_secret_encrypted or "")
        self.assertEqual(decrypt_secret(row.api_key_encrypted), "woa_secret_key_1234")
        self.assertEqual(
            decrypt_secret(row.webhook_secret_encrypted), "whsec_signing_secret_9876"
        )

        config = load_effective_config(self.db)
        self.assertEqual(config.api_key, "woa_secret_key_1234")
        self.assertEqual(config.api_key_source, "database")
        self.assertEqual(config.base_url_source, "database")
        secret, source = effective_webhook_secret(self.db)
        self.assertEqual(secret, "whsec_signing_secret_9876")
        self.assertEqual(source, "database")
        self.assertTrue(mask_secret(config.api_key).endswith("1234"))
        self.assertNotIn("woa_secret_key", mask_secret(config.api_key))

    def test_clearing_secrets_falls_back_to_environment(self):
        save_configuration(
            self.db,
            api_key="woa_db_key_1234",
            webhook_secret="whsec_db_secret_1234",
        )
        save_configuration(self.db, clear_api_key=True, clear_webhook_secret=True)
        row = onboarding_config.get_integration_row(self.db)
        self.assertIsNone(row.api_key_encrypted)
        self.assertIsNone(row.webhook_secret_encrypted)
        with patch.object(onboarding_config, "env_api_key", return_value=""), patch.object(
            onboarding_config, "env_webhook_secret", return_value=""
        ):
            config = load_effective_config(self.db)
            secret, source = effective_webhook_secret(self.db)
        self.assertEqual(config.api_key, "")
        self.assertEqual(config.api_key_source, "none")
        self.assertEqual(secret, "")
        self.assertEqual(source, "none")

    def test_normalise_base_url_validation(self):
        self.assertEqual(
            normalise_base_url(" https://api.example.com/x/ "),
            "https://api.example.com/x",
        )
        self.assertIsNone(normalise_base_url(""))
        for value in ("ftp://example.com", "not-a-url", "https://"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    normalise_base_url(value)

    def test_effective_config_masks_short_secret_values(self):
        self.assertEqual(mask_secret("abcd"), "••••")
        self.assertEqual(mask_secret(""), "")

    def test_quote_schema_is_strict_and_accepts_documented_fields(self):
        body = OnboardingQuoteRequest(
            planId="professional",
            billingCycle="yearly",
            employeeCount=120,
            serviceType="both",
            addOns=["attendance"],
            addOnSeats={"attendance": 25},
            locationCount=2,
            couponCode="SAVE10",
            contactEmail="a@example.com",
            gstin="33ABCDE1234F1Z5",
            manualDiscountBps=500,
            orderId="ob-1",
        )
        self.assertEqual(body.addOnSeats, {"attendance": 25})
        self.assertEqual(body.manualDiscountBps, 500)
        with self.assertRaises(ValidationError):
            OnboardingQuoteRequest(
                planId="professional",
                billingCycle="yearly",
                employeeCount=120,
                planID="misspelt",
            )
        with self.assertRaises(ValidationError):
            OnboardingQuoteRequest(planId="professional", billingCycle="yearly")

    def test_create_schema_requires_fields_and_is_strict(self):
        required = {
            "companyName": "Sri Lakshmi Textiles Pvt Ltd",
            "contactName": "Karthik S",
            "contactEmail": "karthik@srilakshmitextiles.in",
            "contactPhone": "9876543210",
            "stateCode": "33",
            "planId": "professional",
            "serviceType": "both",
            "billingCycle": "yearly",
            "employeeCount": 120,
            "requestedSubdomain": "srilakshmi",
            "salesAgentName": "Acme HR Consulting",
            "notes": "Two shifts, payroll from April.",
        }
        body = OnboardingCreateRequest(
            **required,
            trialDays=0,
            manualDiscountBps=5000,
            addOnSeats={"attendance": 100},
            leadRef="lead-1",
        )
        dumped = body.model_dump(exclude_none=True)
        self.assertEqual(dumped["trialDays"], 0)
        self.assertEqual(dumped["addOnSeats"], {"attendance": 100})
        self.assertEqual(dumped["manualDiscountBps"], 5000)
        self.assertEqual(dumped["leadRef"], "lead-1")
        with self.assertRaises(ValidationError):
            OnboardingCreateRequest(**required, unknownField="x")
        missing = dict(required)
        missing.pop("contactEmail")
        with self.assertRaises(ValidationError):
            OnboardingCreateRequest(**missing)

    def test_update_schema_sends_only_supplied_fields(self):
        body = OnboardingUpdateRequest(employeeCount=150)
        self.assertEqual(body.model_dump(exclude_unset=True), {"employeeCount": 150})
        full = OnboardingUpdateRequest(
            **{
                "companyName": "New",
                "contactEmail": "new@example.com",
                "manualDiscountBps": 0,
                "addOnSeats": {"payroll": 10},
                "city": "Chennai",
            }
        )
        self.assertEqual(
            full.model_dump(exclude_unset=True),
            {
                "companyName": "New",
                "contactEmail": "new@example.com",
                "manualDiscountBps": 0,
                "addOnSeats": {"payroll": 10},
                "city": "Chennai",
            },
        )
        with self.assertRaises(ValidationError):
            OnboardingUpdateRequest(planID="wrong")

    def test_action_schemas_validate_required_and_literal_values(self):
        with self.assertRaises(ValidationError):
            AddNoteRequest(note="x", channel="sms")
        for channel in ("note", "call", "email", "whatsapp", "meeting"):
            self.assertEqual(
                AddNoteRequest(note="x", channel=channel).channel, channel
            )
        with self.assertRaises(ValidationError):
            ExtendTrialRequest(days=5)
        with self.assertRaises(ValidationError):
            ExtendTrialRequest(days=5, reason="")
        with self.assertRaises(ValidationError):
            HoldRequest(reason="missing onHold")
        with self.assertRaises(ValidationError):
            LinkExpiryRequest()
        with self.assertRaises(ValidationError):
            LinkExpiryRequest(days=7, unexpected=True)
        self.assertEqual(CancelRequest().reason, None)
        with self.assertRaises(ValidationError):
            OnboardingSettingsUpdateRequest(linkValidityDays=7, unknown=True)
        with self.assertRaises(ValidationError):
            IntegrationUpdateRequest(apiKey="wrong-casing")


# ===========================================================================
# Sync, webhook and polling tests
# ===========================================================================
class OnboardingWebhookAndSyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=cls.engine)
        cls.Session = sessionmaker(bind=cls.engine, autoflush=False, autocommit=False)

    def setUp(self):
        self.db = self.Session()
        for model in (
            WahrmsOnboardingWebhookRejection,
            WahrmsOnboardingWebhookEvent,
            WahrmsOnboardingCase,
            WahrmsOnboardingSyncCheckpoint,
            WahrmsOnboardingIntegration,
        ):
            self.db.query(model).delete()
        self.db.commit()

    def tearDown(self):
        self.db.close()

    # -- signature ------------------------------------------------------
    def test_signature_verification_rules(self):
        body = b'{"id":"evt_1","type":"ping","data":{}}'
        now = 1_800_000_000
        ok, reason = verify_webhook_signature(
            body, sign(body, now), WEBHOOK_SECRET, now=now
        )
        self.assertTrue(ok)
        self.assertEqual(reason, "ok")

        ok, reason = verify_webhook_signature(
            body, sign(body, now - 300), WEBHOOK_SECRET, now=now
        )
        self.assertTrue(ok)

        ok, reason = verify_webhook_signature(
            body, sign(body, now - 301), WEBHOOK_SECRET, now=now
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "timestamp_out_of_tolerance")

        ok, reason = verify_webhook_signature(
            body, sign(body, now, secret="whsec_other"), WEBHOOK_SECRET, now=now
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "signature_mismatch")

        tampered = b'{"id":"evt_1","type":"onboarding.created"}'
        ok, reason = verify_webhook_signature(
            tampered, sign(body, now), WEBHOOK_SECRET, now=now
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "signature_mismatch")

        cases = [
            (b"{}", f"t={now},v1=abc", ""),
            (body, None, WEBHOOK_SECRET),
            (body, "t=abc,v1=abc", WEBHOOK_SECRET),
            (body, "t=0,v1=abc", WEBHOOK_SECRET),
            (body, f"t={now}", WEBHOOK_SECRET),
            (body, f"t={now},v1=", WEBHOOK_SECRET),
        ]
        expected_reasons = [
            "webhook_secret_not_configured",
            "missing_signature",
            "invalid_timestamp",
            "invalid_signature_header",
            "invalid_signature_header",
            "invalid_signature_header",
        ]
        for (raw, header, secret), expected in zip(cases, expected_reasons):
            with self.subTest(header=header, secret=secret):
                ok, reason = verify_webhook_signature(
                    raw, header, secret, now=now
                )
                self.assertFalse(ok)
                self.assertEqual(reason, expected)

    # -- mapping --------------------------------------------------------
    def test_upsert_maps_onboarding_fields_and_sanitises_raw(self):
        raw = {
            "id": "ob-map-1",
            "stage": "trial_active",
            "paymentStatus": "not_required",
            "onHold": True,
            "source": "sales",
            "companyName": "Sri Lakshmi Textiles Pvt Ltd",
            "contactName": "Karthik S",
            "contactEmail": "karthik@example.com",
            "contactPhone": "9876543210",
            "requestedSubdomain": "srilakshmi",
            "workspaceUrl": "https://srilakshmi.wahrms.com",
            "planId": "professional",
            "billingCycle": "yearly",
            "employeeCount": 120,
            "serviceType": "both",
            "salesAgentName": "Asha",
            "leadRef": "lead-1",
            "couponCode": "SAVE10",
            "gstin": "33ABCDE1234F1Z5",
            "stateCode": "33",
            "city": "Chennai",
            "state": "Tamil Nadu",
            "pincode": "600001",
            "addressLine1": "12 Mount Road",
            "addressLine2": "Suite 4",
            "status": "active",
            "subtotalPaise": 2736000,
            "discountPaise": 273600,
            "totalPaise": 2462400,
            "trialDays": 14,
            "invoiceNumber": "INV-1001",
            "trialStartedAt": "2026-12-30T09:30:00.000Z",
            "trialEndsAt": "2027-01-13T09:30:00.000Z",
            "paymentLinkSentAt": "2026-12-30T09:35:00.000Z",
            "paymentLinkExpiresAt": "2027-01-06T09:35:00.000Z",
            "formSentAt": "2027-01-01T09:00:00.000Z",
            "formUploadedAt": "2027-01-02T09:00:00.000Z",
            "paidAt": "2027-01-01T10:00:00.000Z",
            "completedAt": "2027-01-03T10:00:00.000Z",
            "cancelledAt": None,
            "organizationId": "org-1",
            "slug": "srilakshmi",
            "approvals": [{"id": "ap-1", "status": "pending"}],
            "timeline": [{"id": "t-1", "channel": "system", "note": "Created"}],
            "apiKey": "must-never-be-stored",
            "createdAt": "2026-12-30T09:30:00.000Z",
            "updatedAt": "2027-01-03T10:00:00.000Z",
        }
        row = upsert_onboarding(self.db, raw, commit=True)
        self.assertEqual(row.external_id, "ob-map-1")
        self.assertEqual(row.stage, "trial_active")
        self.assertEqual(row.payment_status, "not_required")
        self.assertTrue(row.on_hold)
        self.assertEqual(row.source, "sales")
        self.assertEqual(row.company_name, "Sri Lakshmi Textiles Pvt Ltd")
        self.assertEqual(row.requested_subdomain, "srilakshmi")
        self.assertEqual(row.workspace_url, "https://srilakshmi.wahrms.com")
        self.assertEqual(row.employee_count, 120)
        self.assertEqual(row.subtotal_paise, 2736000)
        self.assertEqual(row.discount_paise, 273600)
        self.assertEqual(row.total_paise, 2462400)
        self.assertEqual(row.trial_days, 14)
        self.assertEqual(row.invoice_number, "INV-1001")
        self.assertEqual(row.organization_id, "org-1")
        self.assertEqual(row.approvals_json[0]["id"], "ap-1")
        self.assertEqual(row.timeline_json[0]["id"], "t-1")
        # ISO UTC timestamps are stored as naive IST for CRM display/filtering.
        self.assertEqual(
            row.source_created_at, datetime(2026, 12, 30, 15, 0, 0)
        )
        self.assertEqual(row.source_updated_at, datetime(2027, 1, 3, 15, 30, 0))
        self.assertEqual(row.trial_started_at, datetime(2026, 12, 30, 15, 0, 0))
        self.assertEqual(row.trial_ends_at, datetime(2027, 1, 13, 15, 0, 0))
        self.assertIsNone(row.cancelled_at)
        stored = json.dumps(row.raw_data)
        self.assertNotIn("must-never-be-stored", stored)
        self.assertIn("Sri Lakshmi Textiles Pvt Ltd", stored)

    def test_sync_onboarding_list_counts_cases_and_updates_mirror(self):
        payload = {
            "cases": [
                {
                    "id": "ob-list-1",
                    "stage": "draft",
                    "companyName": "Acme",
                    "updatedAt": "2026-12-30T09:00:00.000Z",
                    "priority": "high",
                },
                {
                    "id": "ob-list-2",
                    "stage": "link_sent",
                    "companyName": "Beta",
                    "updatedAt": "2026-12-30T09:05:00.000Z",
                },
            ],
            "counts": {"draft": 1, "link_sent": 1},
            "agents": ["Asha", "Ravi"],
        }
        self.assertEqual(sync_onboarding_list(self.db, payload), 2)
        self.assertEqual(
            self.db.query(WahrmsOnboardingCase).count(), 2
        )
        first = (
            self.db.query(WahrmsOnboardingCase)
            .filter(WahrmsOnboardingCase.external_id == "ob-list-1")
            .first()
        )
        self.assertEqual(first.stage, "draft")
        self.assertEqual(first.raw_data["priority"], "high")

        # A newer detail response adds fields and detail-only raw keys.
        upsert_onboarding(
            self.db,
            {
                "id": "ob-list-1",
                "stage": "draft",
                "companyName": "Acme",
                "updatedAt": "2026-12-30T10:00:00.000Z",
                "workspaceUrl": "https://acme.wahrms.com",
                "timeline": [{"id": "t1", "note": "Created"}],
            },
            commit=True,
        )
        self.db.refresh(first)
        self.assertEqual(first.workspace_url, "https://acme.wahrms.com")
        self.assertEqual(first.timeline_json[0]["id"], "t1")
        self.assertEqual(first.raw_data["priority"], "high")

        # A newer list summary must not wipe detail-only fields.
        sync_onboarding_list(
            self.db,
            {
                "cases": [
                    {
                        "id": "ob-list-1",
                        "stage": "link_sent",
                        "companyName": "Acme",
                        "updatedAt": "2026-12-30T11:00:00.000Z",
                    }
                ]
            },
        )
        self.db.refresh(first)
        self.assertEqual(first.stage, "link_sent")
        self.assertEqual(first.workspace_url, "https://acme.wahrms.com")
        self.assertEqual(first.raw_data["priority"], "high")
        self.assertIn("timeline", first.raw_data)
        self.assertEqual(self.db.query(WahrmsOnboardingCase).count(), 2)

    def test_stale_list_or_detail_does_not_overwrite_newer_state(self):
        upsert_onboarding(
            self.db,
            {
                "id": "ob-stale-1",
                "stage": "paid",
                "companyName": "New Name",
                "updatedAt": "2026-12-30T12:00:00.000Z",
            },
            commit=True,
        )
        upsert_onboarding(
            self.db,
            {
                "id": "ob-stale-1",
                "stage": "link_sent",
                "companyName": "Old Name",
                "updatedAt": "2026-12-30T11:00:00.000Z",
            },
            commit=True,
        )
        row = (
            self.db.query(WahrmsOnboardingCase)
            .filter(WahrmsOnboardingCase.external_id == "ob-stale-1")
            .first()
        )
        self.assertEqual(row.stage, "paid")
        self.assertEqual(row.company_name, "New Name")
        self.assertEqual(row.source_updated_at, datetime(2026, 12, 30, 17, 30, 0))

    # -- events ---------------------------------------------------------
    def _created_event_payload(self, **overrides):
        onboarding = {
            "id": "ob-event-1",
            "stage": "draft",
            "companyName": "Event Co",
            "contactEmail": "event@example.com",
            "source": "self_serve",
            "createdAt": "2026-12-30T09:00:00.000Z",
            "updatedAt": "2026-12-30T09:00:00.000Z",
        }
        onboarding.update(overrides)
        return {
            "id": "evt_created_1",
            "type": "onboarding.created",
            "createdAt": "2026-12-30T09:00:00.000Z",
            "data": {"onboarding": onboarding},
        }

    def test_apply_event_created_updated_stage_hold_and_ping(self):
        status = apply_event(
            self.db,
            event_type="onboarding.created",
            payload=self._created_event_payload(),
        )
        self.assertEqual(status, "processed")
        row = (
            self.db.query(WahrmsOnboardingCase)
            .filter(WahrmsOnboardingCase.external_id == "ob-event-1")
            .first()
        )
        self.assertEqual(row.stage, "draft")
        self.assertEqual(row.source, "self_serve")

        status = apply_event(
            self.db,
            event_type="onboarding.updated",
            payload={
                "id": "evt_updated_1",
                "type": "onboarding.updated",
                "createdAt": "2026-12-30T09:05:00.000Z",
                "data": {
                    "changedFields": ["employeeCount", "city"],
                    "onboarding": {
                        "id": "ob-event-1",
                        "stage": "draft",
                        "companyName": "Event Co",
                        "employeeCount": 75,
                        "city": "Coimbatore",
                        "source": "self_serve",
                        "updatedAt": "2026-12-30T09:05:00.000Z",
                    },
                },
            },
        )
        self.assertEqual(status, "processed")
        self.db.refresh(row)
        self.assertEqual(row.employee_count, 75)
        self.assertEqual(row.city, "Coimbatore")

        # stage_changed works even when only the event carries the stage.
        status = apply_event(
            self.db,
            event_type="onboarding.stage_changed",
            payload={
                "id": "evt_stage_1",
                "type": "onboarding.stage_changed",
                "createdAt": "2026-12-30T09:10:00.000Z",
                "data": {
                    "onboardingId": "ob-event-1",
                    "previousStage": "draft",
                    "stage": "link_sent",
                },
            },
        )
        self.assertEqual(status, "processed")
        self.db.refresh(row)
        self.assertEqual(row.stage, "link_sent")

        # stage_changed with embedded onboarding uses the data.stage field.
        status = apply_event(
            self.db,
            event_type="onboarding.stage_changed",
            payload={
                "id": "evt_stage_2",
                "type": "onboarding.stage_changed",
                "createdAt": "2026-12-30T09:15:00.000Z",
                "data": {
                    "onboarding": {
                        "id": "ob-event-1",
                        "stage": "stale_embedded",
                        "companyName": "Event Co",
                        "updatedAt": "2026-12-30T09:15:00.000Z",
                    },
                    "previousStage": "link_sent",
                    "stage": "paid",
                },
            },
        )
        self.assertEqual(status, "processed")
        self.db.refresh(row)
        self.assertEqual(row.stage, "paid")

        # hold_changed updates hold state and reason.
        status = apply_event(
            self.db,
            event_type="onboarding.hold_changed",
            payload={
                "id": "evt_hold_1",
                "type": "onboarding.hold_changed",
                "createdAt": "2026-12-30T09:20:00.000Z",
                "data": {
                    "onboarding": {
                        "id": "ob-event-1",
                        "stage": "paid",
                        "companyName": "Event Co",
                        "onHold": True,
                        "updatedAt": "2026-12-30T09:20:00.000Z",
                    },
                    "onHold": True,
                    "reason": "Documents pending",
                },
            },
        )
        self.assertEqual(status, "processed")
        self.db.refresh(row)
        self.assertTrue(row.on_hold)

        self.assertEqual(
            apply_event(
                self.db,
                event_type="ping",
                payload={"id": "evt_ping", "type": "ping", "data": {}},
            ),
            "processed",
        )
        self.assertEqual(
            apply_event(
                self.db,
                event_type="onboarding.unknown",
                payload={"id": "evt_unknown", "type": "onboarding.unknown"},
            ),
            "ignored",
        )
        # A stage event for an unknown onboarding is ignored, not an error.
        self.assertEqual(
            apply_event(
                self.db,
                event_type="onboarding.stage_changed",
                payload={
                    "id": "evt_ghost",
                    "type": "onboarding.stage_changed",
                    "data": {"onboardingId": "ob-missing", "stage": "paid"},
                },
            ),
            "ignored",
        )

    def test_out_of_order_event_is_ignored(self):
        apply_event(
            self.db,
            event_type="onboarding.created",
            payload=self._created_event_payload(
                stage="paid", updatedAt="2026-12-30T12:00:00.000Z"
            ),
        )
        old_payload = {
            "id": "evt_old",
            "type": "onboarding.stage_changed",
            "createdAt": "2026-12-30T11:00:00.000Z",
            "data": {
                "onboarding": {
                    "id": "ob-event-1",
                    "stage": "link_sent",
                    "companyName": "Old Name",
                    "updatedAt": "2026-12-30T11:00:00.000Z",
                },
                "previousStage": "draft",
                "stage": "link_sent",
            },
        }
        status = apply_event(
            self.db,
            event_type="onboarding.stage_changed",
            payload=old_payload,
            source_time=datetime(2026, 12, 30, 16, 30, 0),
        )
        self.assertEqual(status, "processed")
        row = (
            self.db.query(WahrmsOnboardingCase)
            .filter(WahrmsOnboardingCase.external_id == "ob-event-1")
            .first()
        )
        self.assertEqual(row.stage, "paid")
        self.assertEqual(row.company_name, "Event Co")

    def test_event_store_is_idempotent_and_keeps_safe_headers(self):
        payload = {"id": "evt_dup", "type": "ping", "data": {}}
        headers = {
            "WAHRMS-Event-Id": "evt_dup",
            "WAHRMS-Event": "ping",
            "WAHRMS-Delivery": "deliv-1",
            "WAHRMS-Signature": "t=1,v1=abc",
            "X-Secret": "must-not-be-stored",
        }
        first, duplicate_first = store_webhook_event(
            self.db,
            event_id="evt_dup",
            event_type="ping",
            payload=payload,
            headers=headers,
        )
        second, duplicate_second = store_webhook_event(
            self.db,
            event_id="evt_dup",
            event_type="ping",
            payload=payload,
            headers=headers,
        )
        self.assertFalse(duplicate_first)
        self.assertTrue(duplicate_second)
        self.assertEqual(first.id, second.id)
        self.assertEqual(first.delivery_id, "deliv-1")
        self.assertEqual(
            self.db.query(WahrmsOnboardingWebhookEvent)
            .filter(WahrmsOnboardingWebhookEvent.event_id == "evt_dup")
            .count(),
            1,
        )
        self.assertNotIn("must-not-be-stored", json.dumps(first.headers_json))

    # -- webhook endpoint ----------------------------------------------
    def _webhook_app(self):
        app = FastAPI()
        app.include_router(webhook_router)
        return TestClient(app)

    def test_webhook_endpoint_accepts_dedupes_and_processes(self):
        client = self._webhook_app()
        body = json.dumps(
            {
                "id": "evt_http_1",
                "type": "onboarding.created",
                "createdAt": "2026-12-30T09:30:00.000Z",
                "data": {
                    "onboarding": {
                        "id": "ob-http-1",
                        "stage": "draft",
                        "companyName": "HTTP Co",
                        "source": "sales",
                        "updatedAt": "2026-12-30T09:30:00.000Z",
                    }
                },
            }
        ).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "WA-HRMS-Webhooks/1.0",
            "WAHRMS-Signature": sign(body, int(time.time())),
            "WAHRMS-Event-Id": "evt_http_1",
            "WAHRMS-Event": "onboarding.created",
            "WAHRMS-Delivery": "delivery-http-1",
        }
        with patch(
            "integrations.wahrms_onboarding.webhook.load_webhook_secret",
            return_value=WEBHOOK_SECRET,
        ), patch(
            "integrations.wahrms_onboarding.webhook.SessionLocal", self.Session
        ), patch(
            "services.wahrms_onboarding_sync.SessionLocal", self.Session
        ):
            first = client.post(
                "/webhooks/wahrms-onboarding", content=body, headers=headers
            )
            second = client.post(
                "/webhooks/wahrms-onboarding", content=body, headers=headers
            )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["status"], "accepted")
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["status"], "duplicate")
        events = self.db.query(WahrmsOnboardingWebhookEvent).all()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].event_id, "evt_http_1")
        self.assertEqual(events[0].delivery_id, "delivery-http-1")
        self.assertEqual(events[0].status, "processed")
        row = (
            self.db.query(WahrmsOnboardingCase)
            .filter(WahrmsOnboardingCase.external_id == "ob-http-1")
            .first()
        )
        self.assertIsNotNone(row)
        self.assertEqual(row.company_name, "HTTP Co")
        integration = self.db.query(WahrmsOnboardingIntegration).first()
        self.assertEqual(integration.webhook_last_event_type, "onboarding.created")
        self.assertIsNotNone(integration.webhook_last_received_at)

    def test_webhook_endpoint_rejects_bad_signature_and_records_it(self):
        client = self._webhook_app()
        body = b'{"id":"evt_bad","type":"ping"}'
        with patch(
            "integrations.wahrms_onboarding.webhook.load_webhook_secret",
            return_value=WEBHOOK_SECRET,
        ), patch(
            "integrations.wahrms_onboarding.webhook.SessionLocal", self.Session
        ):
            response = client.post(
                "/webhooks/wahrms-onboarding",
                content=body,
                headers={
                    "Content-Type": "application/json",
                    "WAHRMS-Signature": f"t={int(time.time())},v1=deadbeef",
                    "WAHRMS-Event-Id": "evt_bad",
                    "WAHRMS-Event": "ping",
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["reason"], "signature_mismatch")
        rejection = self.db.query(WahrmsOnboardingWebhookRejection).first()
        self.assertIsNotNone(rejection)
        self.assertEqual(rejection.reason, "signature_mismatch")
        self.assertEqual(
            self.db.query(WahrmsOnboardingWebhookEvent).count(), 0
        )

    def test_webhook_endpoint_requires_configured_secret(self):
        client = self._webhook_app()
        body = b'{"id":"evt_no_secret","type":"ping"}'
        with patch(
            "integrations.wahrms_onboarding.webhook.load_webhook_secret",
            return_value="",
        ), patch(
            "integrations.wahrms_onboarding.webhook.SessionLocal", self.Session
        ):
            response = client.post(
                "/webhooks/wahrms-onboarding",
                content=body,
                headers={
                    "WAHRMS-Signature": sign(body, int(time.time())),
                    "WAHRMS-Event-Id": "evt_no_secret",
                    "WAHRMS-Event": "ping",
                },
            )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json()["reason"], "webhook_secret_not_configured"
        )
        rejection = self.db.query(WahrmsOnboardingWebhookRejection).first()
        self.assertEqual(rejection.reason, "webhook_secret_not_configured")

    def test_webhook_endpoint_rejects_bad_payloads_and_identity(self):
        client = self._webhook_app()
        now = int(time.time())
        with patch(
            "integrations.wahrms_onboarding.webhook.load_webhook_secret",
            return_value=WEBHOOK_SECRET,
        ), patch(
            "integrations.wahrms_onboarding.webhook.SessionLocal", self.Session
        ):
            invalid_json = b"not json"
            response = client.post(
                "/webhooks/wahrms-onboarding",
                content=invalid_json,
                headers={"WAHRMS-Signature": sign(invalid_json, now)},
            )
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()["reason"], "invalid_json")

            array_body = b"[1, 2, 3]"
            response = client.post(
                "/webhooks/wahrms-onboarding",
                content=array_body,
                headers={"WAHRMS-Signature": sign(array_body, now)},
            )
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()["reason"], "invalid_payload")

            anonymous = json.dumps({"data": {}}).encode("utf-8")
            response = client.post(
                "/webhooks/wahrms-onboarding",
                content=anonymous,
                headers={"WAHRMS-Signature": sign(anonymous, now)},
            )
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()["reason"], "missing_event_identity")

            stale = b'{"id":"evt_stale","type":"ping"}'
            response = client.post(
                "/webhooks/wahrms-onboarding",
                content=stale,
                headers={
                    "WAHRMS-Signature": sign(stale, now - 900),
                    "WAHRMS-Event-Id": "evt_stale",
                    "WAHRMS-Event": "ping",
                },
            )
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()["reason"], "timestamp_out_of_tolerance")

        self.assertEqual(
            self.db.query(WahrmsOnboardingWebhookEvent).count(), 0
        )

    def test_process_webhook_event_marks_processed_and_failed(self):
        event, _ = store_webhook_event(
            self.db,
            event_id="evt_bg_1",
            event_type="onboarding.created",
            payload=self._created_event_payload(),
            headers={},
        )
        with patch("services.wahrms_onboarding_sync.SessionLocal", self.Session):
            process_webhook_event(event.id)
        self.db.refresh(event)
        self.assertEqual(event.status, "processed")
        self.assertIsNotNone(event.processed_at)
        self.assertIsNone(event.error)

        # Reprocessing an already processed event is a no-op.
        with patch("services.wahrms_onboarding_sync.SessionLocal", self.Session):
            process_webhook_event(event.id)
        self.assertEqual(
            self.db.query(WahrmsOnboardingCase)
            .filter(WahrmsOnboardingCase.external_id == "ob-event-1")
            .count(),
            1,
        )

        failed, _ = store_webhook_event(
            self.db,
            event_id="evt_bg_fail",
            event_type="onboarding.created",
            payload=self._created_event_payload(id="ob-event-2"),
            headers={},
        )
        with patch("services.wahrms_onboarding_sync.SessionLocal", self.Session), patch(
            "services.wahrms_onboarding_sync.apply_event",
            side_effect=RuntimeError("boom"),
        ):
            process_webhook_event(failed.id)
        self.db.refresh(failed)
        self.assertEqual(failed.status, "failed")
        self.assertIn("boom", failed.error)

    # -- polling --------------------------------------------------------
    def test_poll_events_follows_has_more_and_advances_checkpoint(self):
        class FakeEventsClient:
            def __init__(self):
                self.calls = []

            def list_events(self, after=0, limit=100, event_type=None):
                self.calls.append((after, limit))
                if after == 0:
                    return {
                        "events": [
                            {
                                "id": "evt_poll_1",
                                "seq": 1,
                                "type": "onboarding.created",
                                "createdAt": "2026-12-30T09:00:00.000Z",
                                "data": {
                                    "onboarding": {
                                        "id": "ob-poll-1",
                                        "stage": "draft",
                                        "companyName": "Poll Co",
                                        "updatedAt": "2026-12-30T09:00:00.000Z",
                                    }
                                },
                            },
                            {
                                "id": "evt_poll_2",
                                "seq": 2,
                                "type": "onboarding.stage_changed",
                                "createdAt": "2026-12-30T09:05:00.000Z",
                                "data": {
                                    "onboardingId": "ob-poll-1",
                                    "stage": "link_sent",
                                },
                            },
                        ],
                        "nextAfter": 2,
                        "hasMore": True,
                    }
                return {
                    "events": [
                        {
                            "id": "evt_poll_3",
                            "seq": 3,
                            "type": "onboarding.stage_changed",
                            "createdAt": "2026-12-30T09:10:00.000Z",
                            "data": {
                                "onboardingId": "ob-poll-1",
                                "stage": "paid",
                            },
                        }
                    ],
                    "nextAfter": 3,
                    "hasMore": False,
                }

        fake = FakeEventsClient()
        result = poll_events_once(self.db, fake, batch_size=2)
        self.assertEqual(fake.calls, [(0, 2), (2, 2)])
        self.assertEqual(result["after"], 3)
        self.assertEqual(result["batches"], 2)
        self.assertEqual(result["processed"], 3)
        self.assertEqual(result["duplicates"], 0)
        self.assertEqual(result["failed"], 0)

        checkpoint = get_checkpoint(self.db, "events")
        self.assertEqual(int(checkpoint.last_after), 3)
        self.assertIsNotNone(checkpoint.last_success_at)
        self.assertIsNone(checkpoint.last_error)
        integration = self.db.query(WahrmsOnboardingIntegration).first()
        self.assertIsNotNone(integration.last_event_poll_at)
        self.assertIsNone(integration.last_event_poll_error)
        snapshot = checkpoint_snapshot(self.db)
        self.assertEqual(snapshot["lastProcessedCheckpoint"], 3)

        row = (
            self.db.query(WahrmsOnboardingCase)
            .filter(WahrmsOnboardingCase.external_id == "ob-poll-1")
            .first()
        )
        self.assertEqual(row.stage, "paid")
        self.assertEqual(
            self.db.query(WahrmsOnboardingWebhookEvent)
            .filter(WahrmsOnboardingWebhookEvent.source == "poll")
            .count(),
            3,
        )
        statuses = {
            event.status
            for event in self.db.query(WahrmsOnboardingWebhookEvent).all()
        }
        self.assertEqual(statuses, {"processed"})

        # The next poll resumes from the stored checkpoint.
        class EmptyClient:
            def list_events(self, after=0, limit=100, event_type=None):
                self.after = after
                return {"events": [], "nextAfter": after, "hasMore": False}

        empty = EmptyClient()
        second = poll_events_once(self.db, empty, batch_size=2)
        self.assertEqual(empty.after, 3)
        self.assertEqual(second["processed"], 0)
        self.assertEqual(second["after"], 3)

    def test_poll_events_dedupes_and_processes_pending_duplicates(self):
        existing, _ = store_webhook_event(
            self.db,
            event_id="evt_dup_existing",
            event_type="ping",
            payload={"id": "evt_dup_existing", "type": "ping"},
            headers={},
        )
        mark_event(self.db, existing, "processed")
        pending, _ = store_webhook_event(
            self.db,
            event_id="evt_dup_pending",
            event_type="onboarding.created",
            payload=self._created_event_payload(
                id="ob-dup-pending", updatedAt="2026-12-30T09:00:00.000Z"
            ),
            headers={},
        )
        self.assertEqual(pending.status, "pending")

        class FakeClient:
            def list_events(self, after=0, limit=100, event_type=None):
                return {
                    "events": [
                        {"id": "evt_dup_existing", "type": "ping", "seq": 1},
                        {
                            "id": "evt_dup_pending",
                            "type": "onboarding.created",
                            "seq": 2,
                            "createdAt": "2026-12-30T09:00:00.000Z",
                            "data": {
                                "onboarding": {
                                    "id": "ob-dup-pending",
                                    "stage": "draft",
                                    "companyName": "Pending Co",
                                    "updatedAt": "2026-12-30T09:00:00.000Z",
                                }
                            },
                        },
                    ],
                    "nextAfter": 2,
                    "hasMore": False,
                }

        result = poll_events_once(self.db, FakeClient(), batch_size=100)
        self.assertEqual(result["duplicates"], 2)
        self.assertEqual(result["processed"], 1)
        self.assertEqual(
            self.db.query(WahrmsOnboardingWebhookEvent).count(), 2
        )
        self.db.refresh(pending)
        self.assertEqual(pending.status, "processed")
        self.assertIsNotNone(
            self.db.query(WahrmsOnboardingCase)
            .filter(WahrmsOnboardingCase.external_id == "ob-dup-pending")
            .first()
        )

    def test_poll_events_records_error_and_raises(self):
        class FailingClient:
            def list_events(self, after=0, limit=100, event_type=None):
                raise OnboardingAPIError("upstream down", status_code=503)

        with self.assertRaises(OnboardingAPIError):
            poll_events_once(self.db, FailingClient())
        checkpoint = get_checkpoint(self.db, "events")
        self.assertIn("upstream down", checkpoint.last_error)
        self.assertIsNotNone(checkpoint.last_attempt_at)
        integration = self.db.query(WahrmsOnboardingIntegration).first()
        self.assertIn("upstream down", integration.last_event_poll_error)
        self.assertIsNotNone(integration.last_event_poll_at)

    def test_run_event_poll_handles_not_configured_and_success(self):
        with patch(
            "services.wahrms_onboarding_sync.SessionLocal", self.Session
        ), patch(
            "services.wahrms_onboarding_sync.load_effective_config",
            return_value=unconfigured_config(),
        ):
            self.assertIsNone(run_event_poll())

        class FakeClient:
            def __init__(self, config):
                self.config = config

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def list_events(self, after=0, limit=100, event_type=None):
                return {
                    "events": [
                        {"id": "evt_run_1", "type": "ping", "seq": 1}
                    ],
                    "nextAfter": 1,
                    "hasMore": False,
                }

        with patch(
            "services.wahrms_onboarding_sync.SessionLocal", self.Session
        ), patch(
            "services.wahrms_onboarding_sync.load_effective_config",
            return_value=make_config(),
        ), patch(
            "services.wahrms_onboarding_sync.OnboardingClient", FakeClient
        ):
            result = run_event_poll()
        self.assertIsNotNone(result)
        self.assertEqual(result["after"], 1)
        self.assertEqual(result["processed"], 1)

    def test_record_webhook_rejection_sanitises_fields(self):
        record_webhook_rejection(
            self.db,
            reason="x" * 300,
            remote_ip="127.0.0.1",
            signature_header="sig" * 300,
            raw_body=b"{}",
        )
        row = self.db.query(WahrmsOnboardingWebhookRejection).first()
        self.assertEqual(len(row.reason), 120)
        self.assertEqual(row.remote_ip, "127.0.0.1")
        self.assertEqual(len(row.signature_header), 500)
        self.assertEqual(
            row.body_sha256, hashlib.sha256(b"{}").hexdigest()
        )


# ===========================================================================
# Router tests (HTTP surface)
# ===========================================================================
class OnboardingRouterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=cls.engine)
        cls.Session = sessionmaker(bind=cls.engine, autoflush=False, autocommit=False)

    def setUp(self):
        self.db = self.Session()
        clear_session_tenant(self.db)
        for model in (
            WahrmsOnboardingWebhookRejection,
            WahrmsOnboardingWebhookEvent,
            WahrmsOnboardingCase,
            WahrmsOnboardingSyncCheckpoint,
            WahrmsOnboardingIntegration,
            AuditLog,
        ):
            self.db.query(model).delete()
        self.db.commit()

        self.admin = User(
            id=1,
            username="admin",
            role="ADMIN",
            is_active=True,
        )
        FakeOnboardingClient.calls = []
        FakeOnboardingClient.error = None
        FakeOnboardingClient.response = {"id": "ob-1"}
        FakeOnboardingClient.list_events_handler = None

        self.app = FastAPI()
        self.app.include_router(onboarding_router.router)
        self.app.dependency_overrides[get_db] = lambda: self.db
        self.app.dependency_overrides[
            onboarding_router.require_wahrms_onboarding_integration_access
        ] = lambda: None
        self.app.dependency_overrides[
            onboarding_router.require_wahrms_onboarding_view
        ] = lambda: self.admin
        self.app.dependency_overrides[
            onboarding_router.require_wahrms_onboarding_edit
        ] = lambda: self.admin
        self.app.dependency_overrides[onboarding_router.require_admin] = lambda: self.admin
        self.client = TestClient(self.app)

    def tearDown(self):
        clear_session_tenant(self.db)
        self.db.close()

    @contextmanager
    def _patched(self, config=None, patch_config=True, **client_attrs):
        stack = ExitStack()
        if patch_config:
            stack.enter_context(
                patch(
                    "routers.wahrms_onboarding.load_effective_config",
                    return_value=config or make_config(),
                )
            )
        stack.enter_context(
            patch(
                "routers.wahrms_onboarding.OnboardingClient",
                FakeOnboardingClient,
            )
        )
        for key, value in client_attrs.items():
            setattr(FakeOnboardingClient, key, value)
        try:
            yield stack
        finally:
            stack.close()

    def _create_body(self):
        return {
            "companyName": "Sri Lakshmi Textiles Pvt Ltd",
            "contactName": "Karthik S",
            "contactEmail": "karthik@srilakshmitextiles.in",
            "contactPhone": "9876543210",
            "stateCode": "33",
            "planId": "professional",
            "serviceType": "both",
            "billingCycle": "yearly",
            "employeeCount": 120,
            "requestedSubdomain": "srilakshmi",
            "salesAgentName": "Acme HR Consulting",
            "notes": "Two shifts, payroll from April.",
            "trialDays": 0,
            "addOnSeats": {"attendance": 25},
            "manualDiscountBps": 500,
        }

    def _audit_actions(self):
        return [
            row.action
            for row in self.db.query(AuditLog).order_by(AuditLog.id).all()
        ]

    # -- onboarding proxy ----------------------------------------------
    def test_list_onboardings_forwards_filters_and_mirrors(self):
        FakeOnboardingClient.response = {
            "cases": [
                {
                    "id": "ob-list-1",
                    "stage": "draft",
                    "companyName": "Acme",
                    "updatedAt": "2026-12-30T09:00:00.000Z",
                }
            ],
            "counts": {"draft": 1},
            "agents": ["Asha"],
            "total": 1,
        }
        with self._patched():
            response = self.client.get(
                "/wahrms-onboarding/onboardings",
                params={"stage": "draft", "agent": "Asha", "search": "acme", "hold": "true"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["counts"], {"draft": 1})
        self.assertEqual(
            FakeOnboardingClient.calls[0],
            (
                "list_onboardings",
                (),
                {"stage": "draft", "agent": "Asha", "search": "acme", "hold": True},
            ),
        )
        row = (
            self.db.query(WahrmsOnboardingCase)
            .filter(WahrmsOnboardingCase.external_id == "ob-list-1")
            .first()
        )
        self.assertIsNotNone(row)
        self.assertEqual(row.company_name, "Acme")
        self.assertEqual(self._audit_actions(), [])

    def test_quote_forwards_strict_body_without_audit(self):
        FakeOnboardingClient.response = {
            "subtotalPaise": 2736000,
            "effectiveDiscountBps": 500,
        }
        body = {
            "planId": "professional",
            "billingCycle": "yearly",
            "employeeCount": 120,
            "addOnSeats": {"attendance": 25},
            "manualDiscountBps": 500,
            "orderId": "ob-1",
        }
        with self._patched():
            response = self.client.post("/wahrms-onboarding/quote", json=body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["subtotalPaise"], 2736000)
        self.assertEqual(
            FakeOnboardingClient.calls[0], ("quote_onboarding", (body,), {})
        )
        self.assertEqual(self._audit_actions(), [])

        with self._patched():
            invalid = self.client.post(
                "/wahrms-onboarding/quote",
                json={"planId": "professional", "billingCycle": "yearly"},
            )
        self.assertEqual(invalid.status_code, 422)

    def test_create_returns_201_mirrors_and_audits(self):
        onboarding = {
            "id": "9b0e-uuid",
            "stage": "draft",
            "companyName": "Sri Lakshmi Textiles Pvt Ltd",
            "employeeCount": 120,
            "trialDays": 0,
            "manualDiscountBps": 500,
            "updatedAt": "2026-12-30T09:30:00.000Z",
        }
        with self._patched(response=onboarding):
            response = self.client.post(
                "/wahrms-onboarding/onboardings", json=self._create_body()
            )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["id"], "9b0e-uuid")
        method, args, _ = FakeOnboardingClient.calls[0]
        self.assertEqual(method, "create_onboarding")
        sent = args[0]
        self.assertEqual(sent["trialDays"], 0)
        self.assertEqual(sent["addOnSeats"], {"attendance": 25})
        self.assertEqual(sent["manualDiscountBps"], 500)
        self.assertEqual(sent["companyName"], "Sri Lakshmi Textiles Pvt Ltd")
        self.assertEqual(
            self._audit_actions(), ["CREATE_WAHRMS_ONBOARDING"]
        )
        audit = self.db.query(AuditLog).first()
        self.assertEqual(audit.entity_id, "9b0e-uuid")
        self.assertEqual(audit.entity_type, "WAHRMS_ONBOARDING")
        row = (
            self.db.query(WahrmsOnboardingCase)
            .filter(WahrmsOnboardingCase.external_id == "9b0e-uuid")
            .first()
        )
        self.assertIsNotNone(row)
        self.assertEqual(row.company_name, "Sri Lakshmi Textiles Pvt Ltd")

    def test_create_rejects_unknown_field(self):
        body = self._create_body()
        body["planID"] = "typo"
        with self._patched():
            response = self.client.post("/wahrms-onboarding/onboardings", json=body)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(FakeOnboardingClient.calls, [])

    def test_get_and_patch_with_nested_envelope_and_audit(self):
        FakeOnboardingClient.response = {
            "onboarding": {
                "id": "ob-nested",
                "stage": "draft",
                "companyName": "Nested Co",
                "updatedAt": "2026-12-30T09:30:00.000Z",
            }
        }
        with self._patched():
            response = self.client.get("/wahrms-onboarding/onboardings/ob-nested")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["onboarding"]["id"], "ob-nested")
        row = (
            self.db.query(WahrmsOnboardingCase)
            .filter(WahrmsOnboardingCase.external_id == "ob-nested")
            .first()
        )
        self.assertIsNotNone(row)
        self.assertEqual(row.company_name, "Nested Co")

        FakeOnboardingClient.calls = []
        FakeOnboardingClient.response = {
            "id": "ob-nested",
            "stage": "draft",
            "employeeCount": 150,
            "city": "Chennai",
            "updatedAt": "2026-12-30T10:30:00.000Z",
        }
        with self._patched():
            response = self.client.patch(
                "/wahrms-onboarding/onboardings/ob-nested",
                json={"employeeCount": 150, "city": "Chennai"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            FakeOnboardingClient.calls[0],
            (
                "update_onboarding",
                ("ob-nested", {"employeeCount": 150, "city": "Chennai"}),
                {},
            ),
        )
        self.assertEqual(self._audit_actions(), ["UPDATE_WAHRMS_ONBOARDING"])
        self.db.refresh(row)
        self.assertEqual(row.employee_count, 150)
        self.assertEqual(row.city, "Chennai")

    def test_action_routes_forward_bodies_and_audit(self):
        base = "/wahrms-onboarding/onboardings/ob-1"
        cases = [
            (
                "payment-link/preview",
                {"days": 7},
                "preview_payment_link",
                ("ob-1", {"days": 7}),
                None,
            ),
            (
                "payment-link/preview",
                None,
                "preview_payment_link",
                ("ob-1", {}),
                None,
            ),
            (
                "send-link",
                {"days": 7, "note": "Pay today"},
                "send_link",
                ("ob-1", {"days": 7, "note": "Pay today"}),
                "SEND_WAHRMS_ONBOARDING_LINK",
            ),
            ("send-link", None, "send_link", ("ob-1", {}), "SEND_WAHRMS_ONBOARDING_LINK"),
            (
                "resend-link",
                {"days": 3},
                "resend_link",
                ("ob-1", {"days": 3}),
                "RESEND_WAHRMS_ONBOARDING_LINK",
            ),
            (
                "resend-link",
                None,
                "resend_link",
                ("ob-1", {}),
                "RESEND_WAHRMS_ONBOARDING_LINK",
            ),
            (
                "revoke-link",
                None,
                "revoke_link",
                ("ob-1",),
                "REVOKE_WAHRMS_ONBOARDING_LINK",
            ),
            (
                "link-expiry",
                {"days": 14},
                "update_link_expiry",
                ("ob-1", 14),
                "UPDATE_WAHRMS_ONBOARDING_LINK_EXPIRY",
            ),
            (
                "start-trial",
                None,
                "start_trial",
                ("ob-1",),
                "START_WAHRMS_ONBOARDING_TRIAL",
            ),
            (
                "extend-trial",
                {"days": 5, "reason": "Customer asked"},
                "extend_trial",
                ("ob-1", 5, "Customer asked"),
                "EXTEND_WAHRMS_ONBOARDING_TRIAL",
            ),
            (
                "hold",
                {"onHold": True, "reason": "Documents pending"},
                "set_hold",
                ("ob-1", True, "Documents pending"),
                "HOLD_WAHRMS_ONBOARDING",
            ),
            (
                "cancel",
                {"reason": "Duplicate"},
                "cancel_onboarding",
                ("ob-1", "Duplicate"),
                "CANCEL_WAHRMS_ONBOARDING",
            ),
            (
                "cancel",
                None,
                "cancel_onboarding",
                ("ob-1", None),
                "CANCEL_WAHRMS_ONBOARDING",
            ),
            (
                "notes",
                {"note": "Called the customer", "channel": "call"},
                "add_note",
                ("ob-1", "Called the customer", "call"),
                "ADD_WAHRMS_ONBOARDING_NOTE",
            ),
            ("send-form", None, "send_form", ("ob-1",), "SEND_WAHRMS_ONBOARDING_FORM"),
            ("provision", None, "provision", ("ob-1",), "PROVISION_WAHRMS_ONBOARDING"),
            ("complete", None, "complete", ("ob-1",), "COMPLETE_WAHRMS_ONBOARDING"),
        ]
        for suffix, body, method_name, args, audit_action in cases:
            with self.subTest(suffix=suffix, body=body):
                FakeOnboardingClient.calls = []
                FakeOnboardingClient.response = {"status": "ok", "id": "ob-1"}
                with self._patched():
                    if body is None:
                        response = self.client.post(f"{base}/{suffix}")
                    else:
                        response = self.client.post(f"{base}/{suffix}", json=body)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["status"], "ok")
                actual_name, actual_args, actual_kwargs = FakeOnboardingClient.calls[0]
                self.assertEqual(actual_name, method_name)
                if method_name == "set_hold" and body and "reason" in body:
                    self.assertEqual(actual_args, ("ob-1", True))
                    self.assertEqual(actual_kwargs, {"reason": "Documents pending"})
                elif method_name == "cancel_onboarding":
                    self.assertEqual(actual_args, ("ob-1",))
                    self.assertEqual(
                        actual_kwargs,
                        {"reason": body.get("reason") if body else None},
                    )
                else:
                    self.assertEqual(actual_args, args)
                if audit_action:
                    last_audit = (
                        self.db.query(AuditLog)
                        .order_by(AuditLog.id.desc())
                        .first()
                    )
                    self.assertEqual(last_audit.action, audit_action)
                    self.assertEqual(last_audit.entity_id, "ob-1")

    def test_hold_updates_local_mirror_when_response_includes_on_hold(self):
        upsert_onboarding(
            self.db,
            {
                "id": "ob-hold-1",
                "stage": "draft",
                "companyName": "Hold Co",
                "onHold": False,
                "updatedAt": "2026-12-30T09:00:00.000Z",
            },
            commit=True,
        )
        with self._patched(response={"id": "ob-hold-1", "onHold": True}):
            response = self.client.post(
                "/wahrms-onboarding/onboardings/ob-hold-1/hold",
                json={"onHold": True, "reason": "Documents pending"},
            )
        self.assertEqual(response.status_code, 200)
        row = (
            self.db.query(WahrmsOnboardingCase)
            .filter(WahrmsOnboardingCase.external_id == "ob-hold-1")
            .first()
        )
        self.assertTrue(row.on_hold)

    def test_action_validation_errors(self):
        base = "/wahrms-onboarding/onboardings/ob-1"
        invalid_requests = [
            ("link-expiry", {}),
            ("extend-trial", {"days": 5}),
            ("extend-trial", {"days": 5, "reason": "   "}),
            ("hold", {"reason": "missing onHold"}),
            ("notes", {"note": "x", "channel": "sms"}),
            ("notes", {"note": "x"}),
        ]
        with self._patched():
            for path, body in invalid_requests:
                with self.subTest(path=path, body=body):
                    response = self.client.post(f"{base}/{path}", json=body)
                    self.assertEqual(response.status_code, 422)
        self.assertEqual(FakeOnboardingClient.calls, [])

    def test_not_configured_returns_503(self):
        with self._patched(config=unconfigured_config()):
            response = self.client.get("/wahrms-onboarding/onboardings")
            quote = self.client.post(
                "/wahrms-onboarding/quote",
                json={"planId": "professional", "billingCycle": "yearly", "employeeCount": 5},
            )
            settings = self.client.get("/wahrms-onboarding/settings")
        self.assertEqual(response.status_code, 503)
        self.assertIn("not configured", response.json()["detail"])
        self.assertEqual(quote.status_code, 503)
        self.assertEqual(settings.status_code, 503)

    def test_upstream_error_mapping(self):
        cases = [
            (OnboardingAPIError("Bad input", status_code=400), 400, "Bad input", None),
            (OnboardingAPIError("Not found", status_code=404), 404, "Not found", None),
            (
                OnboardingAPIError(
                    "An open onboarding already exists.", status_code=409
                ),
                409,
                "An open onboarding already exists.",
                None,
            ),
            (OnboardingAPIError("Invalid", status_code=422), 422, "Invalid", None),
            (
                OnboardingAPIError("Slow down.", status_code=429, retry_after=12.0),
                429,
                "Slow down.",
                {"retry-after": "12"},
            ),
            (
                OnboardingAPIError("bad key", status_code=401),
                502,
                "woa_",
                None,
            ),
            (
                OnboardingAPIError("no scope", status_code=403),
                502,
                "scope",
                None,
            ),
            (
                OnboardingAPIError("internal-bucket secret-token", status_code=500),
                502,
                "temporarily unavailable",
                None,
            ),
            (OnboardingAPIError("offline", status_code=None), 502, "Could not reach", None),
        ]
        for error, status, needle, headers in cases:
            with self.subTest(status=error.status_code):
                with self._patched(error=error):
                    response = self.client.get("/wahrms-onboarding/onboardings")
                self.assertEqual(response.status_code, status)
                self.assertIn(needle, response.json()["detail"])
                self.assertNotIn("internal-bucket", response.json()["detail"])
                self.assertNotIn("secret-token", response.json()["detail"])
                if headers:
                    for key, value in headers.items():
                        self.assertEqual(response.headers.get(key), value)

    def test_channel_partner_error_is_also_mapped(self):
        mapped = onboarding_http_error(
            ChannelPartnerAPIError("x", status_code=404)
        )
        self.assertEqual(mapped.status_code, 404)

    # -- upstream settings ---------------------------------------------
    def test_settings_get_and_put_cache_response_and_audit(self):
        settings_payload = {
            "linkValidityDays": 7,
            "selfServeTrialEnabled": True,
            "trialDays": 14,
        }
        with self._patched(response=settings_payload):
            response = self.client.get("/wahrms-onboarding/settings")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), settings_payload)
        self.assertEqual(FakeOnboardingClient.calls[0][0], "get_settings")
        integration = self.db.query(WahrmsOnboardingIntegration).first()
        self.assertEqual(integration.settings_json, settings_payload)
        self.assertIsNotNone(integration.settings_synced_at)
        self.assertEqual(self._audit_actions(), [])

        FakeOnboardingClient.calls = []
        updated = {
            "linkValidityDays": 30,
            "selfServeTrialEnabled": False,
            "trialDays": 21,
        }
        with self._patched(response=updated):
            response = self.client.put(
                "/wahrms-onboarding/settings",
                json={"linkValidityDays": 30, "trialDays": 21},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            FakeOnboardingClient.calls[0],
            (
                "update_settings",
                ({"linkValidityDays": 30, "trialDays": 21},),
                {},
            ),
        )
        self.assertEqual(
            self._audit_actions(), ["UPDATE_WAHRMS_ONBOARDING_SETTINGS"]
        )
        self.db.refresh(integration)
        self.assertEqual(integration.settings_json, updated)

        with self._patched():
            invalid = self.client.put(
                "/wahrms-onboarding/settings", json={"linkValidityDays": 7, "x": 1}
            )
        self.assertEqual(invalid.status_code, 422)

    def test_settings_upstream_error_maps(self):
        with self._patched(
            error=OnboardingAPIError("forbidden", status_code=403)
        ):
            response = self.client.get("/wahrms-onboarding/settings")
        self.assertEqual(response.status_code, 502)
        self.assertIn("scope", response.json()["detail"])

    # -- integration administration -------------------------------------
    def test_integration_settings_are_masked_and_saved(self):
        payload = {
            "base_url": "https://api.wahrms.com/api/v1/integrations/onboarding/",
            "api_key": "woa_router_key_9999",
            "webhook_secret": "whsec_router_secret_8888",
        }
        with self._patched(patch_config=False):
            response = self.client.put(
                "/wahrms-onboarding/integration", json=payload
            )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["configured"])
        self.assertTrue(body["apiKeyConfigured"])
        self.assertTrue(body["webhookSecretConfigured"])
        self.assertEqual(body["apiKeySource"], "database")
        self.assertEqual(body["webhookSecretSource"], "database")
        self.assertTrue(body["apiKeyMasked"].endswith("9999"))
        self.assertTrue(body["webhookSecretMasked"].endswith("8888"))
        self.assertEqual(
            body["baseUrl"],
            "https://api.wahrms.com/api/v1/integrations/onboarding",
        )
        self.assertEqual(body["webhookPath"], "/webhooks/wahrms-onboarding")
        raw = response.text
        self.assertNotIn("woa_router_key_9999", raw)
        self.assertNotIn("whsec_router_secret_8888", raw)
        self.assertEqual(body["scopes"], ["read", "write"])

        row = self.db.query(WahrmsOnboardingIntegration).first()
        self.assertNotIn("woa_router_key_9999", row.api_key_encrypted)
        self.assertNotIn("whsec_router_secret_8888", row.webhook_secret_encrypted)
        self.assertEqual(
            self._audit_actions(), ["UPDATE_WAHRMS_ONBOARDING_INTEGRATION"]
        )

        with self._patched(patch_config=False):
            fetched = self.client.get("/wahrms-onboarding/integration")
        self.assertEqual(fetched.status_code, 200)
        self.assertNotIn("woa_router_key_9999", fetched.text)
        self.assertNotIn("whsec_router_secret_8888", fetched.text)
        self.assertTrue(fetched.json()["apiKeyMasked"].endswith("9999"))

        with self._patched(patch_config=False):
            cleared = self.client.put(
                "/wahrms-onboarding/integration",
                json={"clear_api_key": True, "clear_webhook_secret": True},
            )
        self.assertEqual(cleared.status_code, 200)
        self.db.refresh(row)
        self.assertIsNone(row.api_key_encrypted)
        self.assertIsNone(row.webhook_secret_encrypted)

    def test_integration_rejects_channel_partner_key_and_bad_url(self):
        with self._patched():
            response = self.client.put(
                "/wahrms-onboarding/integration",
                json={"api_key": "wak_partner_key"},
            )
            bad_url = self.client.put(
                "/wahrms-onboarding/integration",
                json={"base_url": "ftp://not-allowed"},
            )
            unknown = self.client.put(
                "/wahrms-onboarding/integration",
                json={"apiKey": "wrong-casing"},
            )
        self.assertEqual(response.status_code, 400)
        self.assertIn("wak_", response.json()["detail"])
        self.assertEqual(bad_url.status_code, 400)
        self.assertIn("base URL", bad_url.json()["detail"])
        self.assertEqual(unknown.status_code, 422)
        row = self.db.query(WahrmsOnboardingIntegration).first()
        self.assertIsNone(row.api_key_encrypted)

    def test_integration_get_reports_unconfigured_state(self):
        with self._patched(config=unconfigured_config()):
            response = self.client.get("/wahrms-onboarding/integration")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertFalse(body["configured"])
        self.assertFalse(body["apiKeyConfigured"])
        self.assertEqual(body["webhookPath"], "/webhooks/wahrms-onboarding")

    def test_test_connection_success_and_failure(self):
        result = {
            "ok": True,
            "status_code": 200,
            "message": "Connected.",
            "latency_ms": 5,
            "endpoint": "/settings",
            "response": {"linkValidityDays": 7},
        }
        with self._patched(response=result):
            response = self.client.post(
                "/wahrms-onboarding/integration/test-connection"
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        self.assertEqual(
            FakeOnboardingClient.calls[0][0], "test_connection"
        )
        row = self.db.query(WahrmsOnboardingIntegration).first()
        self.assertEqual(row.settings_json, {"linkValidityDays": 7})
        self.assertIsNotNone(row.settings_synced_at)
        self.assertEqual(
            self._audit_actions(), ["TEST_WAHRMS_ONBOARDING_CONNECTION"]
        )

        failure = {
            "ok": False,
            "status_code": 401,
            "message": "bad key",
            "latency_ms": 3,
            "endpoint": "/settings",
        }
        with self._patched(response=failure):
            response = self.client.post(
                "/wahrms-onboarding/integration/test-connection"
            )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["ok"])

        with self._patched(config=unconfigured_config()):
            response = self.client.post(
                "/wahrms-onboarding/integration/test-connection"
            )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["ok"])
        self.assertIn("not configured", response.json()["message"])

    def test_poll_events_endpoint_runs_poll_and_audits(self):
        FakeOnboardingClient.list_events_handler = lambda *args, **kwargs: {
            "events": [
                {
                    "id": "evt_route_1",
                    "type": "onboarding.created",
                    "seq": 1,
                    "createdAt": "2026-12-30T09:00:00.000Z",
                    "data": {
                        "onboarding": {
                            "id": "ob-route-1",
                            "stage": "draft",
                            "companyName": "Route Co",
                            "updatedAt": "2026-12-30T09:00:00.000Z",
                        }
                    },
                }
            ],
            "nextAfter": 1,
            "hasMore": False,
        }
        with self._patched():
            response = self.client.post(
                "/wahrms-onboarding/integration/poll-events"
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["processed"], 1)
        self.assertEqual(response.json()["after"], 1)
        self.assertEqual(
            self._audit_actions(), ["POLL_WAHRMS_ONBOARDING_EVENTS"]
        )
        self.assertIsNotNone(
            self.db.query(WahrmsOnboardingCase)
            .filter(WahrmsOnboardingCase.external_id == "ob-route-1")
            .first()
        )

    def test_poll_events_endpoint_maps_upstream_errors(self):
        def fail(*args, **kwargs):
            raise OnboardingAPIError("rate limited", status_code=429, retry_after=30)

        FakeOnboardingClient.list_events_handler = fail
        with self._patched():
            response = self.client.post(
                "/wahrms-onboarding/integration/poll-events"
            )
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers.get("retry-after"), "30")

    def test_events_list_filters_and_reprocess_queues(self):
        first, _ = store_webhook_event(
            self.db,
            event_id="evt_list_1",
            event_type="ping",
            payload={"id": "evt_list_1", "type": "ping"},
            headers={},
        )
        mark_event(self.db, first, "processed")
        second, _ = store_webhook_event(
            self.db,
            event_id="evt_list_2",
            event_type="onboarding.created",
            payload={"id": "evt_list_2", "type": "onboarding.created"},
            headers={},
            source="poll",
        )
        second.status = "failed"
        second.error = "boom"
        self.db.commit()

        with self._patched():
            response = self.client.get(
                "/wahrms-onboarding/events",
                params={"status": "processed", "type": "ping", "source": "webhook", "limit": 10},
            )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["limit"], 10)
        self.assertEqual(body["items"][0]["eventId"], "evt_list_1")
        self.assertEqual(body["items"][0]["payload"]["type"], "ping")
        self.assertIn("lastProcessedCheckpoint", body["checkpoint"])

        queued = []

        def fake_processor(event_db_id):
            queued.append(event_db_id)

        self.app.dependency_overrides[onboarding_router.require_admin] = lambda: self.admin
        with self._patched(), patch(
            "routers.wahrms_onboarding.process_webhook_event",
            side_effect=fake_processor,
        ):
            response = self.client.post(
                "/wahrms-onboarding/events/evt_list_2/reprocess"
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(), {"status": "queued", "eventId": "evt_list_2"}
        )
        self.assertEqual(queued, [second.id])
        self.db.refresh(second)
        self.assertEqual(second.status, "pending")
        self.assertIsNone(second.error)
        self.assertIsNone(second.processed_at)

        with self._patched():
            missing = self.client.post(
                "/wahrms-onboarding/events/evt_missing/reprocess"
            )
        self.assertEqual(missing.status_code, 404)

    # -- permissions / tenant guard ------------------------------------
    def test_view_and_edit_permissions(self):
        admin = User(id=1, username="admin", role="ADMIN", is_active=True)
        sales = User(id=2, username="sales", role="SALES_EXECUTIVE", is_active=True)
        self.assertIs(
            require_wahrms_onboarding_view(current_user=admin, db=self.db), admin
        )
        with self.assertRaises(HTTPException) as ctx:
            require_wahrms_onboarding_view(current_user=sales, db=self.db)
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(HTTPException) as ctx:
            require_wahrms_onboarding_edit(current_user=sales, db=self.db)
        self.assertEqual(ctx.exception.status_code, 403)

    def test_legacy_tenant_guard_blocks_other_tenants(self):
        set_session_tenant(self.db, "tnt_other", enforce=True)
        other_user = User(
            id=3,
            username="other",
            role="ADMIN",
            is_active=True,
            tenant_id="tnt_other",
        )
        with self.assertRaises(HTTPException) as ctx:
            require_wahrms_onboarding_integration_access(
                current_user=other_user, db=self.db
            )
        self.assertEqual(ctx.exception.status_code, 403)
        clear_session_tenant(self.db)

    def test_direct_router_functions_work_without_http(self):
        with self._patched(response={"ok": True}):
            result = quote_onboarding(
                body=OnboardingQuoteRequest(
                    planId="professional", billingCycle="yearly", employeeCount=5
                ),
                db=self.db,
                _=self.admin,
            )
        self.assertEqual(result, {"ok": True})


if __name__ == "__main__":
    unittest.main()
