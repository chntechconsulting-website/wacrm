"""Tests for the WA HRMS Client Onboarding API integration.

The client is exercised against an in-memory ``httpx.MockTransport`` so the
tests assert the exact URL, method, headers and body without ever contacting
WA HRMS. The CRM router endpoints are called directly with a patched client,
mirroring the existing Channel Partner test file.
"""

import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from pydantic import ValidationError

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from integrations.wahrms_channel_partner.client import (
    ChannelPartnerAPIError,
    ChannelPartnerClient,
)
from integrations.wahrms_channel_partner.config import EffectiveConfig
from integrations.wahrms_onboarding.client import OnboardingAPIError
from routers.channel_partners import (
    LinkPartnerClientRequest,
    OnboardingCreateRequest,
    OnboardingQuoteRequest,
    _onboarding_http_error,
    create_channel_partner_onboarding,
    get_channel_partner_onboarding,
    link_channel_partner_client,
    quote_channel_partner_onboarding,
)

BASE_URL = "https://api.example.com/api/v1/integrations/channel-partners"
API_KEY = "wak_test_key"


def make_config() -> EffectiveConfig:
    return EffectiveConfig(
        base_url=BASE_URL,
        api_key=API_KEY,
        base_url_source="environment",
        api_key_source="environment",
    )


class FakeChannelPartnerConfig:
    configured = True
    is_channel_partner_key = False
    base_url = BASE_URL
    api_key = API_KEY


class OnboardingClientTests(unittest.TestCase):
    def _client(self, handler):
        return ChannelPartnerClient(
            make_config(),
            transport=httpx.MockTransport(handler),
            sleep_func=lambda _seconds: None,
        )

    def test_quote_posts_to_onboarding_quote(self):
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["request"] = request
            return httpx.Response(200, json={"subtotalPaise": 2736000})

        with self._client(handler) as client:
            payload = {"planId": "professional", "billingCycle": "yearly", "employeeCount": 120}
            result = client.quote_onboarding(payload)

        request = seen["request"]
        self.assertEqual(request.method, "POST")
        self.assertEqual(
            request.url.path,
            "/api/v1/integrations/channel-partners/onboarding/quote",
        )
        self.assertEqual(request.headers["Authorization"], f"Bearer {API_KEY}")
        self.assertEqual(json.loads(request.content), payload)
        self.assertEqual(result, {"subtotalPaise": 2736000})

    def test_create_posts_to_onboarding_root(self):
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["request"] = request
            return httpx.Response(201, json={"id": "ob_1", "stage": "draft"})

        with self._client(handler) as client:
            payload = {"companyName": "Sri Lakshmi Textiles Pvt Ltd", "planId": "professional"}
            result = client.create_onboarding(payload)

        self.assertEqual(seen["request"].method, "POST")
        self.assertEqual(seen["request"].url.path, "/api/v1/integrations/channel-partners/onboarding")
        self.assertEqual(json.loads(seen["request"].content), payload)
        self.assertEqual(result["id"], "ob_1")

    def test_get_onboarding_uses_uuid_path(self):
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["request"] = request
            return httpx.Response(200, json={"id": "9b0e", "stage": "trial_active"})

        with self._client(handler) as client:
            result = client.get_onboarding("9b0e")

        self.assertEqual(seen["request"].method, "GET")
        self.assertEqual(
            seen["request"].url.path,
            "/api/v1/integrations/channel-partners/onboarding/9b0e",
        )
        self.assertEqual(result["stage"], "trial_active")

    def test_add_partner_client_posts_subscription_order_id(self):
        seen = {}
        partner_id = "6f1c2d3e-0000-0000-0000-000000000000"

        def handler(request: httpx.Request) -> httpx.Response:
            seen["request"] = request
            return httpx.Response(200, json={"ok": True})

        with self._client(handler) as client:
            result = client.add_partner_client(partner_id, "9b0e-uuid")

        self.assertEqual(seen["request"].method, "POST")
        self.assertEqual(
            seen["request"].url.path,
            f"/api/v1/integrations/channel-partners/{partner_id}/clients",
        )
        self.assertEqual(
            json.loads(seen["request"].content), {"subscriptionOrderId": "9b0e-uuid"}
        )
        self.assertEqual(result, {"ok": True})

    def test_create_retries_transient_errors_then_raises(self):
        calls = {"count": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["count"] += 1
            return httpx.Response(500, json={"message": "temporary"})

        with self._client(handler) as client:
            with self.assertRaises(ChannelPartnerAPIError) as ctx:
                client.create_onboarding({"companyName": "X"})

        # max_retries defaults to 2 -> one initial attempt plus two retries.
        self.assertEqual(calls["count"], 3)
        self.assertEqual(ctx.exception.status_code, 500)

    def test_duplicate_create_returns_409_without_retry(self):
        calls = {"count": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["count"] += 1
            return httpx.Response(
                409, json={"statusCode": 409, "message": "An open onboarding already exists."}
            )

        with self._client(handler) as client:
            with self.assertRaises(ChannelPartnerAPIError) as ctx:
                client.create_onboarding({"companyName": "X"})

        self.assertEqual(calls["count"], 1)
        self.assertEqual(ctx.exception.status_code, 409)


class OnboardingRouterTests(unittest.TestCase):
    def test_quote_forwards_payload_and_returns_price(self):
        captured = {}

        class FakeClient:
            def __init__(self, config):
                self.config = config

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def quote_onboarding(self, payload):
                captured["payload"] = payload
                return {"subtotalPaise": 100, "effectiveDiscountBps": 1000}

        body = OnboardingQuoteRequest(planId="professional", billingCycle="yearly", employeeCount=120)
        with patch(
            "routers.channel_partners.load_onboarding_effective_config",
            return_value=FakeChannelPartnerConfig(),
        ), patch("routers.channel_partners.OnboardingClient", FakeClient):
            result = quote_channel_partner_onboarding(body=body, db=None, _=None)

        self.assertEqual(captured["payload"], {"planId": "professional", "billingCycle": "yearly", "employeeCount": 120})
        self.assertEqual(result, {"subtotalPaise": 100, "effectiveDiscountBps": 1000})

    def test_quote_rejects_unknown_field(self):
        with self.assertRaises(ValidationError):
            OnboardingQuoteRequest(
                planId="professional",
                billingCycle="yearly",
                employeeCount=120,
                planID="misspelt",
            )

    def test_create_returns_201_and_is_audited(self):
        audit_calls = []

        class FakeClient:
            def __init__(self, config):
                self.config = config

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def create_onboarding(self, payload):
                return {"id": "9b0e-uuid", "stage": "draft", "companyName": "Sri Lakshmi"}

        body = OnboardingCreateRequest(
            companyName="Sri Lakshmi Textiles Pvt Ltd",
            contactName="Karthik S",
            contactEmail="karthik@srilakshmitextiles.in",
            contactPhone="9876543210",
            stateCode="33",
            planId="professional",
            serviceType="both",
            billingCycle="yearly",
            employeeCount=120,
            requestedSubdomain="srilakshmi",
            salesAgentName="Acme HR Consulting",
            notes="Two shifts, payroll from April.",
            trialDays=0,
        )
        with patch(
            "routers.channel_partners.load_onboarding_effective_config",
            return_value=FakeChannelPartnerConfig(),
        ), patch(
            "routers.channel_partners.OnboardingClient", FakeClient
        ), patch(
            "routers.channel_partners.log_audit",
            side_effect=lambda **kwargs: audit_calls.append(kwargs),
        ):
            response = create_channel_partner_onboarding(
                body=body,
                request=SimpleNamespace(client=SimpleNamespace(host="127.0.0.1")),
                db=None,
                current_user=SimpleNamespace(id=1, username="admin"),
            )

        self.assertIsInstance(response, JSONResponse)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(json.loads(response.body)["id"], "9b0e-uuid")
        self.assertEqual(len(audit_calls), 1)
        self.assertEqual(audit_calls[0]["action"], "CREATE_CHANNEL_PARTNER_ONBOARDING")
        self.assertEqual(audit_calls[0]["entity_id"], "9b0e-uuid")
        # trialDays=0 (no trial) must survive model_dump(exclude_none=True).
        self.assertEqual(audit_calls[0]["details"], "Created WA HRMS onboarding for Sri Lakshmi Textiles Pvt Ltd.")

    def test_get_maps_missing_onboarding_to_404(self):
        class FakeClient:
            def __init__(self, config):
                self.config = config

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get_onboarding(self, onboarding_id):
                raise OnboardingAPIError("No onboarding with that ID.", status_code=404)

        with patch(
            "routers.channel_partners.load_onboarding_effective_config",
            return_value=FakeChannelPartnerConfig(),
        ), patch("routers.channel_partners.OnboardingClient", FakeClient):
            with self.assertRaises(HTTPException) as ctx:
                get_channel_partner_onboarding(
                    onboarding_id="00000000-0000-0000-0000-000000000000",
                    db=None,
                    _=None,
                )

        self.assertEqual(ctx.exception.status_code, 404)
        self.assertEqual(ctx.exception.detail, "No onboarding with that ID.")

    def test_link_client_forwards_and_is_audited(self):
        captured = {}
        audit_calls = []

        class FakeClient:
            def __init__(self, config):
                self.config = config

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def add_partner_client(self, partner_id, subscription_order_id):
                captured["partner_id"] = partner_id
                captured["subscription_order_id"] = subscription_order_id
                return {"partnerId": partner_id, "subscriptionOrderId": subscription_order_id}

        body = LinkPartnerClientRequest(subscriptionOrderId="9b0e-uuid")
        with patch(
            "routers.channel_partners.load_effective_config",
            return_value=FakeChannelPartnerConfig(),
        ), patch(
            "routers.channel_partners.ChannelPartnerClient", FakeClient
        ), patch(
            "routers.channel_partners.log_audit",
            side_effect=lambda **kwargs: audit_calls.append(kwargs),
        ):
            result = link_channel_partner_client(
                partner_id="6f1c2d3e-0000-0000-0000-000000000000",
                body=body,
                request=SimpleNamespace(client=SimpleNamespace(host="127.0.0.1")),
                db=None,
                current_user=SimpleNamespace(id=1, username="admin"),
            )

        self.assertEqual(
            captured["partner_id"], "6f1c2d3e-0000-0000-0000-000000000000"
        )
        self.assertEqual(captured["subscription_order_id"], "9b0e-uuid")
        self.assertEqual(result["subscriptionOrderId"], "9b0e-uuid")
        self.assertEqual(len(audit_calls), 1)
        self.assertEqual(audit_calls[0]["action"], "LINK_CHANNEL_PARTNER_CLIENT")
        self.assertEqual(audit_calls[0]["entity_id"], "9b0e-uuid")

    def test_link_client_rejects_unknown_field(self):
        with self.assertRaises(ValidationError):
            LinkPartnerClientRequest(subscriptionOrderID="9b0e")

    def test_not_configured_returns_503(self):
        class Unconfigured:
            configured = False
            base_url = ""
            api_key = ""

        with patch(
            "routers.channel_partners.load_onboarding_effective_config",
            return_value=Unconfigured(),
        ):
            with self.assertRaises(HTTPException) as ctx:
                quote_channel_partner_onboarding(
                    body=OnboardingQuoteRequest(
                        planId="professional", billingCycle="yearly", employeeCount=120
                    ),
                    db=None,
                    _=None,
                )
        self.assertEqual(ctx.exception.status_code, 503)


class OnboardingErrorMappingTests(unittest.TestCase):
    def test_rate_limit_keeps_status_and_retry_after(self):
        error = ChannelPartnerAPIError("Slow down.", status_code=429, retry_after=12.0)
        mapped = _onboarding_http_error(error)
        self.assertEqual(mapped.status_code, 429)
        self.assertEqual(mapped.headers, {"Retry-After": "12"})

    def test_unauthorized_becomes_gateway_error(self):
        error = ChannelPartnerAPIError("bad key", status_code=401)
        mapped = _onboarding_http_error(error)
        self.assertEqual(mapped.status_code, 502)
        self.assertIn("API key", mapped.detail)

    def test_server_error_hides_upstream_details(self):
        error = ChannelPartnerAPIError("internal-bucket secret-token", status_code=500)
        mapped = _onboarding_http_error(error)
        self.assertEqual(mapped.status_code, 502)
        self.assertNotIn("internal-bucket", mapped.detail)
        self.assertNotIn("secret-token", mapped.detail)


if __name__ == "__main__":
    unittest.main()
