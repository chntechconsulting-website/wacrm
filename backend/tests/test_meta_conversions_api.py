"""Isolated tests for the Meta Conversions API (CAPI) CRM integration.

Uses an in-memory SQLite database. The Meta Graph API is never called: every
network delivery test patches ``integrations.meta.capi_service.post_graph_event``.
"""

import json
import os
import sys
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models  # noqa: F401 - registers every model on Base.metadata
from database import Base, get_db
from integrations.meta.capi_config import (
    normalize_event_names_update,
    resolve_api_version,
    save_capi_config,
)
from integrations.meta.capi_payload import (
    build_ctwa_payload,
    build_native_payload,
    ctwa_event_id,
    effective_event_names,
    epoch_from_utc_naive,
    fit_event_id,
    hash_contact_fields,
    is_valid_leadgen_id,
    ist_to_utc_naive,
    native_initial_event_id,
    native_status_event_id,
    normalize_channel_source,
    normalize_country_for_hash,
    normalize_email_for_hash,
    normalize_name_for_hash,
    normalize_phone_for_hash,
    normalize_stage_for_status,
    resolve_event_name,
    sha256_hex,
    test_event_id,
)
from integrations.meta.capi_router import router as capi_router
from integrations.meta.capi_service import (
    backfill_initial_events,
    enqueue_ctwa_initial_for_attribution,
    enqueue_native_initial_for_lead,
    flush_pending_for_tenant,
)
from integrations.meta.crypto import decrypt_token, encrypt_token
from integrations.whatsapp_ads.service import WhatsAppAdLeadService
from models.activity import LeadActivity
from models.integration import IntegrationConfig
from models.lead import (
    AutoAssignConfig,
    Lead,
    LeadAssignment,
    LeadEnquiry,
    LeadNumber,
    LeadStatusHistory,
)
from models.meta_capi_event import (
    CHANNEL_CTWA,
    CHANNEL_LEAD_ADS,
    MetaCapiEvent,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_SENT,
    STATUS_SKIPPED,
)
from models.meta_page import MetaPage
from models.notification import Notification
from models.whatsapp import Conversation, WhatsAppMessage
from models.whatsapp_ad_lead import WhatsAppAdAttribution, WhatsAppWebhookEvent
from services.auth import get_current_user
from services.tenant_context import tenant_scope
from utils.timezone import get_ist_now

TENANT_A = "tnt_capi_a"
TENANT_B = "tnt_capi_b"
LEGACY_TENANT = "tnt_chn"
DATASET_A = "123456789012345"
DATASET_B = "987654321098765"
TOKEN_A = "EAAB-secret-token-A-123456"
TOKEN_B = "EAAB-secret-token-B-654321"
LEADGEN_A = "12345678901234567"
LEADGEN_B = "22345678901234568"
LEADGEN_REINQ = "32345678901234569"


class MetaConversionsApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=cls.engine)
        cls.Session = sessionmaker(
            bind=cls.engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )
        cls.current_user = SimpleNamespace(
            id=1,
            role="ADMIN",
            username="admin",
            tenant_id=TENANT_A,
            is_active=True,
        )

        def override_db():
            db = cls.Session()
            try:
                yield db
            finally:
                db.close()

        cls.app = FastAPI()
        cls.app.include_router(capi_router, prefix="/api")
        cls.app.dependency_overrides[get_db] = override_db
        cls.app.dependency_overrides[get_current_user] = lambda: cls.current_user
        cls.client = TestClient(cls.app)

    @classmethod
    def tearDownClass(cls):
        cls.client.close()

    def setUp(self):
        type(self).current_user = SimpleNamespace(
            id=1,
            role="ADMIN",
            username="admin",
            tenant_id=TENANT_A,
            is_active=True,
        )
        db = self.Session()
        try:
            for model in (
                MetaCapiEvent,
                WhatsAppWebhookEvent,
                WhatsAppAdAttribution,
                WhatsAppMessage,
                Conversation,
                Notification,
                LeadActivity,
                LeadAssignment,
                LeadStatusHistory,
                LeadEnquiry,
                LeadNumber,
                Lead,
                AutoAssignConfig,
                MetaPage,
                IntegrationConfig,
            ):
                db.query(model).delete(synchronize_session=False)
            db.commit()
        finally:
            db.close()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def as_user(self, role, tenant_id=TENANT_A, user_id=1):
        type(self).current_user = SimpleNamespace(
            id=user_id,
            role=role,
            username=f"{role.lower()}-{tenant_id}",
            tenant_id=tenant_id,
            is_active=True,
        )

    def configure(self, tenant_id=TENANT_A, **overrides):
        update = {
            "enabled": True,
            "dataset_id": DATASET_A if tenant_id == TENANT_A else DATASET_B,
            "access_token": TOKEN_A if tenant_id == TENANT_A else TOKEN_B,
            "test_event_code": "",
            "lead_event_source": "WA CRM",
        }
        update.update(overrides)
        db = self.Session()
        try:
            with tenant_scope(db, tenant_id, enforce=True):
                save_capi_config(db, tenant_id, update)
        finally:
            db.close()

    def add_lead(
        self,
        tenant_id=TENANT_A,
        *,
        source="META",
        meta_lead_id=LEADGEN_A,
        status="NEW LEAD",
        created_at=None,
        **overrides,
    ):
        values = {
            "name": "Ravi Sharma",
            "first_name": "Ravi",
            "last_name": "Sharma",
            "phone": "+91 91234 56780",
            "email": "Ravi.Sharma@Example.com",
            "city": "Bengaluru",
            "state": "Karnataka",
            "country": "India",
            "source": source,
            "status": status,
            "meta_lead_id": meta_lead_id,
        }
        if created_at is not None:
            values["created_at"] = created_at
            values["updated_at"] = created_at
            values["latest_enquiry_date"] = created_at
            values["first_enquiry_date"] = created_at
        values.update(overrides)
        db = self.Session()
        try:
            with tenant_scope(db, tenant_id, enforce=True):
                lead = Lead(**values)
                db.add(lead)
                db.commit()
                db.refresh(lead)
                return lead
        finally:
            db.close()

    def add_attribution(
        self,
        lead,
        *,
        ctwa_clid="click-attribution-1",
        business_account_id="waba-777",
        message_timestamp=None,
        created_at=None,
        tenant_id=TENANT_A,
        **overrides,
    ):
        values = {
            "lead_id": lead.id,
            "phone": lead.phone,
            "contact_name": lead.name,
            "message_text": "I saw your ad",
            "message_type": "text",
            "business_account_id": business_account_id,
            "channel": "WHATSAPP",
            "ctwa_clid": ctwa_clid,
            "source_type": "ad",
            "source_id": "ad-123",
            "resolution_status": "PENDING",
        }
        if message_timestamp is not None:
            values["message_timestamp"] = message_timestamp
        if created_at is not None:
            values["created_at"] = created_at
            values["updated_at"] = created_at
        values.update(overrides)
        db = self.Session()
        try:
            with tenant_scope(db, tenant_id, enforce=True):
                attribution = WhatsAppAdAttribution(**values)
                db.add(attribution)
                db.commit()
                db.refresh(attribution)
                return attribution
        finally:
            db.close()

    def events(self, tenant_id=TENANT_A):
        db = self.Session()
        try:
            with tenant_scope(db, tenant_id, enforce=True):
                return (
                    db.query(MetaCapiEvent)
                    .order_by(MetaCapiEvent.id.asc())
                    .all()
                )
        finally:
            db.close()

    def event_payload(self, event):
        return json.loads(event.payload_json)

    # ------------------------------------------------------------------
    # Hashing, normalization, payloads and stage mapping
    # ------------------------------------------------------------------

    def test_hashing_and_normalization(self):
        lead = SimpleNamespace(
            id=42,
            first_name=" Ravi ",
            last_name="Sharma!",
            name="Ravi Sharma",
            phone="+91 91234 56780",
            whatsapp_number=None,
            email="  Ravi.Sharma@Example.com ",
            city="Bengaluru",
            state="Karnataka",
            country="India",
        )
        hashed = hash_contact_fields(lead)
        self.assertEqual(hashed["em"], sha256_hex("ravi.sharma@example.com"))
        self.assertEqual(hashed["ph"], sha256_hex("919123456780"))
        self.assertEqual(hashed["fn"], sha256_hex("ravi"))
        self.assertEqual(hashed["ln"], sha256_hex("sharma"))
        self.assertEqual(hashed["ct"], sha256_hex("bengaluru"))
        self.assertEqual(hashed["st"], sha256_hex("karnataka"))
        self.assertEqual(hashed["country"], sha256_hex("in"))
        self.assertEqual(hashed["external_id"], sha256_hex("42"))
        # Raw PII is never placed in the hashed map.
        self.assertNotIn("Ravi", json.dumps(hashed))
        self.assertNotIn("91234", json.dumps(hashed))

        without_external = hash_contact_fields(lead, include_external_id=False)
        self.assertNotIn("external_id", without_external)

        invalid = hash_contact_fields(
            SimpleNamespace(
                id=7,
                first_name=None,
                last_name=None,
                name="",
                phone="abc",
                whatsapp_number=None,
                email="not-an-email",
                city=None,
                state=None,
                country="Atlantis",
            )
        )
        self.assertEqual(
            set(invalid.keys()), {"external_id"}, invalid
        )

        self.assertEqual(normalize_phone_for_hash("9123456780"), "919123456780")
        self.assertEqual(normalize_phone_for_hash("09123456780"), "919123456780")
        self.assertEqual(normalize_phone_for_hash("0091 91234 56780"), "919123456780")
        self.assertEqual(normalize_phone_for_hash("+1 (415) 555-0100"), "14155550100")
        self.assertEqual(normalize_phone_for_hash("123"), "")
        self.assertEqual(normalize_country_for_hash("India"), "in")
        self.assertEqual(normalize_country_for_hash("IN"), "in")
        self.assertEqual(normalize_country_for_hash("United States"), "us")
        self.assertEqual(normalize_country_for_hash("Atlantis"), "")
        self.assertEqual(normalize_name_for_hash("  Ravi   Kumar! "), "ravi kumar")
        self.assertEqual(normalize_email_for_hash(" USER@Example.COM "), "user@example.com")
        self.assertEqual(normalize_email_for_hash("bad"), "")

    def test_payload_builders_and_validation(self):
        self.assertTrue(is_valid_leadgen_id("1" * 15))
        self.assertTrue(is_valid_leadgen_id("1" * 16))
        self.assertTrue(is_valid_leadgen_id("1" * 17))
        self.assertFalse(is_valid_leadgen_id("1" * 14))
        self.assertFalse(is_valid_leadgen_id("1" * 18))
        self.assertFalse(is_valid_leadgen_id("lead-1"))
        self.assertFalse(is_valid_leadgen_id(None))

        self.assertEqual(normalize_channel_source("meta ads"), "META")
        self.assertEqual(normalize_channel_source("META_ADS"), "META")
        self.assertEqual(normalize_channel_source("whatsapp_ads"), "WHATSAPP_ADS")
        self.assertEqual(normalize_channel_source("ctwa"), "WHATSAPP_ADS")
        self.assertEqual(normalize_channel_source("MANUAL"), "MANUAL")

        lead = SimpleNamespace(
            id=11,
            first_name="Ravi",
            last_name="Sharma",
            name="Ravi Sharma",
            phone="9123456780",
            whatsapp_number=None,
            email="ravi@example.com",
            city="Pune",
            state="Maharashtra",
            country="India",
            meta_lead_id=LEADGEN_A,
            status="NEW LEAD",
        )
        payload = build_native_payload(
            lead,
            event_name="Lead",
            event_id="event-1",
            event_time=1762000000,
            lead_event_source="WA CRM",
            leadgen_id=LEADGEN_A,
        )
        self.assertIsNotNone(payload)
        self.assertEqual(payload["event_name"], "Lead")
        self.assertEqual(payload["event_time"], 1762000000)
        self.assertEqual(payload["action_source"], "system_generated")
        self.assertEqual(payload["event_id"], "event-1")
        self.assertEqual(payload["user_data"]["lead_id"], int(LEADGEN_A))
        self.assertEqual(payload["user_data"]["em"], sha256_hex("ravi@example.com"))
        self.assertEqual(payload["custom_data"]["lead_event_source"], "WA CRM")
        self.assertEqual(payload["custom_data"]["event_source"], "crm")
        payload_text = json.dumps(payload)
        self.assertNotIn("ravi@example.com", payload_text)
        self.assertNotIn("9123456780", payload_text)
        self.assertIsNone(
            build_native_payload(
                lead,
                event_name="Lead",
                event_id="event-2",
                event_time=1762000000,
                leadgen_id="not-numeric",
            )
        )

        attribution = SimpleNamespace(
            id=5,
            business_account_id="waba-123",
            ctwa_clid="click-raw-id",
        )
        ctwa_payload = build_ctwa_payload(
            lead,
            attribution,
            event_name="LeadSubmitted",
            event_id="event-ctwa",
            event_time=1762000001,
        )
        self.assertEqual(ctwa_payload["action_source"], "business_messaging")
        self.assertEqual(ctwa_payload["messaging_channel"], "whatsapp")
        self.assertEqual(
            ctwa_payload["user_data"]["whatsapp_business_account_id"], "waba-123"
        )
        # Click IDs are identifiers, never hashed.
        self.assertEqual(ctwa_payload["user_data"]["ctwa_clid"], "click-raw-id")
        self.assertEqual(ctwa_payload["user_data"]["ph"], sha256_hex("919123456780"))
        self.assertNotIn("ravi@example.com", json.dumps(ctwa_payload))
        self.assertNotIn("external_id", ctwa_payload["user_data"])

        # Missing ctwa_clid requires page_id + WABA + at least one hashed field.
        attribution_no_clid = SimpleNamespace(
            id=6,
            business_account_id="waba-123",
            ctwa_clid=None,
        )
        self.assertIsNone(
            build_ctwa_payload(
                lead,
                attribution_no_clid,
                event_name="LeadSubmitted",
                event_id="event-ctwa-2",
                event_time=1762000001,
            )
        )
        fallback = build_ctwa_payload(
            lead,
            attribution_no_clid,
            event_name="LeadSubmitted",
            event_id="event-ctwa-2",
            event_time=1762000001,
            page_id="555555555555555",
        )
        self.assertEqual(fallback["user_data"]["page_id"], "555555555555555")
        self.assertNotIn("ctwa_clid", fallback["user_data"])
        self.assertEqual(fallback["user_data"]["em"], sha256_hex("ravi@example.com"))

        contactless = SimpleNamespace(
            id=12,
            first_name=None,
            last_name=None,
            name="",
            phone="n/a",
            whatsapp_number=None,
            email="",
            city=None,
            state=None,
            country=None,
        )
        self.assertIsNone(
            build_ctwa_payload(
                contactless,
                attribution_no_clid,
                event_name="LeadSubmitted",
                event_id="event-ctwa-3",
                event_time=1762000001,
                page_id="555555555555555",
            )
        )
        self.assertIsNone(
            build_ctwa_payload(
                lead,
                SimpleNamespace(id=7, business_account_id="", ctwa_clid="click"),
                event_name="LeadSubmitted",
                event_id="event-ctwa-4",
                event_time=1762000001,
            )
        )

        # Stage mapping collapses won aliases and resolves configured events.
        for status in ("WON", "CONVERTED", "CONVERTED_TO_SUPPORT", "converted"):
            self.assertEqual(normalize_stage_for_status(status), "WON")
        self.assertEqual(normalize_stage_for_status("QUALIFIED"), "QUALIFIED")
        self.assertEqual(normalize_stage_for_status("TRIAL"), "TRIAL")
        self.assertIsNone(normalize_stage_for_status(None))
        self.assertIsNone(normalize_stage_for_status(""))

        self.assertEqual(resolve_event_name(None, "native", "LEAD_CREATED"), "Lead")
        self.assertEqual(resolve_event_name(None, "ctwa", "LEAD_CREATED"), "LeadSubmitted")
        custom = effective_event_names({"native": {"WON": "PurchaseCustom"}})
        self.assertEqual(custom["native"]["WON"], "PurchaseCustom")
        self.assertEqual(custom["native"]["LEAD_CREATED"], "Lead")
        self.assertEqual(
            resolve_event_name({"native": {"WON": "PurchaseCustom"}}, "native", "won"),
            "PurchaseCustom",
        )
        self.assertIsNone(resolve_event_name(None, "native", "NOT_INTERESTED"))

        self.assertEqual(
            native_initial_event_id(TENANT_A, LEADGEN_A, 1),
            f"capi:{TENANT_A}:leadgen:{LEADGEN_A}:LEAD_CREATED",
        )
        self.assertEqual(
            native_status_event_id(TENANT_A, 9, "WON"),
            f"capi:{TENANT_A}:lead:9:WON",
        )
        self.assertEqual(
            ctwa_event_id(TENANT_A, 4, "TRIAL"),
            f"capi:{TENANT_A}:ctwa:4:TRIAL",
        )
        test_id = test_event_id(TENANT_A)
        self.assertTrue(test_id.startswith(f"capi:{TENANT_A}:test:"))
        self.assertLessEqual(len(fit_event_id("x" * 500)), 191)
        self.assertTrue(fit_event_id("x" * 500).startswith("capi:sha256:"))

    # ------------------------------------------------------------------
    # Configuration API / encryption / role checks
    # ------------------------------------------------------------------

    def test_config_save_merge_encryption_and_masking(self):
        db = self.Session()
        try:
            db.add(
                IntegrationConfig(
                    tenant_id=TENANT_A,
                    integration_type="META",
                    status="CONNECTED",
                    config_data=json.dumps(
                        {
                            "page_id": "111111111111111",
                            "app_secret": "keep-app-secret",
                            "verify_token": "keep-verify-token",
                        }
                    ),
                )
            )
            db.commit()
        finally:
            db.close()

        response = self.client.put(
            "/api/integrations/meta/capi/config",
            json={
                "enabled": True,
                "dataset_id": DATASET_A,
                "access_token": TOKEN_A,
                "test_event_code": "TEST12345",
                "lead_event_source": "Acme CRM",
                "event_names": {
                    "native": {"QUALIFIED": "QualifiedLead", "WON": "PurchaseCustom"},
                    "ctwa": {"WON": "Purchase"},
                },
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertTrue(data["enabled"])
        self.assertTrue(data["configured"])
        self.assertTrue(data["active"])
        self.assertTrue(data["has_access_token"])
        self.assertTrue(data["test_mode"])
        self.assertEqual(data["dataset_id"], DATASET_A)
        self.assertEqual(data["test_event_code"], "TEST12345")
        self.assertEqual(data["lead_event_source"], "Acme CRM")
        self.assertEqual(data["event_names"]["native"]["LEAD_CREATED"], "Lead")
        self.assertEqual(data["event_names"]["native"]["WON"], "PurchaseCustom")
        self.assertEqual(data["event_names"]["ctwa"]["WON"], "Purchase")
        self.assertEqual(data["event_names"]["ctwa"]["LEAD_CREATED"], "LeadSubmitted")
        self.assertNotIn("access_token", data)
        self.assertNotIn(TOKEN_A, response.text)
        self.assertIn("EAAB-s", data["masked_access_token"])
        self.assertNotEqual(data["masked_access_token"], TOKEN_A)

        db = self.Session()
        try:
            row = (
                db.query(IntegrationConfig)
                .filter(IntegrationConfig.tenant_id == TENANT_A)
                .one()
            )
            stored = json.loads(row.config_data)
            self.assertEqual(stored["page_id"], "111111111111111")
            self.assertEqual(stored["app_secret"], "keep-app-secret")
            self.assertEqual(stored["verify_token"], "keep-verify-token")
            self.assertTrue(stored["capi_enabled"])
            self.assertEqual(stored["capi_dataset_id"], DATASET_A)
            self.assertEqual(stored["capi_test_event_code"], "TEST12345")
            self.assertEqual(stored["capi_lead_event_source"], "Acme CRM")
            self.assertNotEqual(stored["capi_access_token"], TOKEN_A)
            self.assertEqual(decrypt_token(stored["capi_access_token"]), TOKEN_A)
            # Defaults are not stored; only tenant overrides are kept.
            self.assertEqual(stored["capi_event_names"], {"native": {"WON": "PurchaseCustom"}})
        finally:
            db.close()

        # Omitting access_token preserves the stored encrypted token.
        response = self.client.put(
            "/api/integrations/meta/capi/config",
            json={
                "enabled": False,
                "dataset_id": DATASET_A,
                "test_event_code": "",
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertFalse(data["enabled"])
        self.assertTrue(data["has_access_token"])
        self.assertEqual(data["test_event_code"], "")
        self.assertEqual(data["event_names"]["native"]["WON"], "PurchaseCustom")
        self.assertEqual(data["lead_event_source"], "Acme CRM")
        db = self.Session()
        try:
            row = (
                db.query(IntegrationConfig)
                .filter(IntegrationConfig.tenant_id == TENANT_A)
                .one()
            )
            stored = json.loads(row.config_data)
            self.assertEqual(decrypt_token(stored["capi_access_token"]), TOKEN_A)
        finally:
            db.close()

        # Explicit clear removes the token.
        response = self.client.put(
            "/api/integrations/meta/capi/config",
            json={"enabled": False, "clear_access_token": True},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()["has_access_token"])
        self.assertEqual(response.json()["masked_access_token"], "")
        db = self.Session()
        try:
            row = (
                db.query(IntegrationConfig)
                .filter(IntegrationConfig.tenant_id == TENANT_A)
                .one()
            )
            stored = json.loads(row.config_data)
            self.assertNotIn("capi_access_token", stored)
            self.assertEqual(stored["app_secret"], "keep-app-secret")
        finally:
            db.close()

    def test_config_validation_errors(self):
        cases = [
            ({"enabled": True, "dataset_id": "not-numeric", "access_token": TOKEN_A}, "Dataset/Pixel ID"),
            ({"enabled": True, "dataset_id": "", "access_token": TOKEN_A}, "Dataset/Pixel ID"),
            ({"enabled": True, "dataset_id": DATASET_A, "access_token": ""}, "Access Token"),
            ({"enabled": False, "dataset_id": DATASET_A, "test_event_code": "bad code!"}, "Test Event Code"),
            ({"enabled": False, "api_version": "latest"}, "API version"),
            (
                {
                    "enabled": False,
                    "event_names": {"native": {"QUALIFIED": "X"}},
                },
                "Invalid Meta event name",
            ),
            (
                {"enabled": False, "event_names": {"unknown": {}}},
                "only supports",
            ),
            (
                {"enabled": False, "event_names": {"native": {"bad-key!": "Lead"}}},
                "Invalid event stage key",
            ),
        ]
        for payload, expected in cases:
            with self.subTest(payload=payload):
                response = self.client.put(
                    "/api/integrations/meta/capi/config", json=payload
                )
                self.assertEqual(response.status_code, 400, response.text)
                self.assertIn(expected, response.json()["detail"])

        # Clearing the token while enabling must fail.
        self.configure(TENANT_A)
        response = self.client.put(
            "/api/integrations/meta/capi/config",
            json={"enabled": True, "clear_access_token": True},
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("Access Token", response.json()["detail"])

        with self.assertRaises(ValueError):
            normalize_event_names_update({"native": {"QUALIFIED": "Lead"}} | {"bad": {}})
        # Normalize stage keys and trim event names.
        normalized = normalize_event_names_update(
            {"native": {"qualified": "  QualifiedLead  "}}
        )
        self.assertEqual(normalized, {"native": {"QUALIFIED": "QualifiedLead"}})
        # API version falls back to env/default and validates.
        with patch.dict(os.environ, {"META_API_VERSION": "v99.1"}, clear=False):
            self.assertEqual(resolve_api_version(), "v99.1")
        db = self.Session()
        try:
            saved = save_capi_config(
                db,
                TENANT_A,
                {"enabled": False, "api_version": ""},
            )
            self.assertEqual(saved["api_version"], resolve_api_version())
        finally:
            db.close()

    def test_tenant_configuration_isolation(self):
        self.configure(TENANT_A)
        self.as_user("ADMIN", TENANT_A)
        a = self.client.get("/api/integrations/meta/capi/status").json()
        self.assertTrue(a["enabled"])
        self.assertEqual(a["dataset_id"], DATASET_A)

        self.as_user("ADMIN", TENANT_B)
        response = self.client.get("/api/integrations/meta/capi/status")
        self.assertEqual(response.status_code, 200, response.text)
        b = response.json()
        self.assertFalse(b["enabled"])
        self.assertFalse(b["configured"])
        self.assertEqual(b["dataset_id"], "")
        self.assertFalse(b["has_access_token"])
        self.assertNotIn(DATASET_A, response.text)
        self.assertNotIn(TOKEN_A, response.text)

        # Non-legacy tenant does not inherit legacy-tenant config either.
        self.configure(LEGACY_TENANT)
        self.as_user("ADMIN", TENANT_B)
        b_again = self.client.get("/api/integrations/meta/capi/status").json()
        self.assertFalse(b_again["enabled"])
        self.assertEqual(b_again["dataset_id"], "")

    # ------------------------------------------------------------------
    # Lead hooks / outbox enqueue
    # ------------------------------------------------------------------

    def test_native_lead_insert_listener_enqueues_hashed_event(self):
        self.configure(TENANT_A, test_event_code="TESTINIT")
        created_ist = get_ist_now() - timedelta(hours=2)
        lead = self.add_lead(TENANT_A, created_at=created_ist)
        events = self.events(TENANT_A)
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event.tenant_id, TENANT_A)
        self.assertEqual(event.lead_id, lead.id)
        self.assertEqual(event.event_stage, "LEAD_CREATED")
        self.assertEqual(event.event_name, "Lead")
        self.assertEqual(event.channel, CHANNEL_LEAD_ADS)
        self.assertEqual(event.action_source, "system_generated")
        self.assertEqual(event.status, STATUS_PENDING)
        self.assertEqual(event.attempts, 0)
        self.assertEqual(
            event.event_id,
            f"capi:{TENANT_A}:leadgen:{LEADGEN_A}:LEAD_CREATED",
        )
        expected_utc = ist_to_utc_naive(created_ist)
        self.assertEqual(event.occurred_at, expected_utc)

        payload = self.event_payload(event)
        self.assertEqual(payload["event_name"], "Lead")
        self.assertEqual(payload["event_time"], epoch_from_utc_naive(expected_utc))
        self.assertEqual(payload["action_source"], "system_generated")
        self.assertEqual(payload["user_data"]["lead_id"], int(LEADGEN_A))
        self.assertEqual(payload["user_data"]["em"], sha256_hex("ravi.sharma@example.com"))
        self.assertEqual(payload["user_data"]["ph"], sha256_hex("919123456780"))
        self.assertEqual(payload["user_data"]["country"], sha256_hex("in"))
        self.assertEqual(payload["user_data"]["external_id"], sha256_hex(str(lead.id)))
        self.assertEqual(payload["custom_data"]["lead_event_source"], "WA CRM")
        self.assertEqual(payload["custom_data"]["event_source"], "crm")
        raw_payload = event.payload_json
        self.assertNotIn("ravi.sharma@example.com", raw_payload)
        self.assertNotIn("9123456780", raw_payload)
        self.assertNotIn("Ravi", raw_payload)

        # Wrong tenant isolation: tenant B sees nothing and its own lead uses B config.
        self.configure(TENANT_B)
        b_lead = self.add_lead(
            TENANT_B, meta_lead_id=LEADGEN_B, email="b@example.com", phone="+91 90000 00001"
        )
        self.assertEqual(len(self.events(TENANT_A)), 1)
        b_events = self.events(TENANT_B)
        self.assertEqual(len(b_events), 1)
        self.assertEqual(b_events[0].lead_id, b_lead.id)
        self.assertEqual(b_events[0].tenant_id, TENANT_B)
        payload_b = self.event_payload(b_events[0])
        self.assertEqual(
            payload_b["event_id"], f"capi:{TENANT_B}:leadgen:{LEADGEN_B}:LEAD_CREATED"
        )

    def test_lead_listener_ignores_disabled_or_ineligible_leads(self):
        # No config.
        self.add_lead(meta_lead_id="42345678901234561")
        self.assertEqual(len(self.events()), 0)

        # Config explicitly disabled.
        self.configure(TENANT_A, enabled=False)
        self.add_lead(meta_lead_id="52345678901234562")
        self.assertEqual(len(self.events()), 0)

        # Enabled but ineligible channel / leadgen ID.
        self.configure(TENANT_A, enabled=True)
        self.add_lead(meta_lead_id="not-a-leadgen-id")
        self.add_lead(meta_lead_id=None)
        self.add_lead(source="MANUAL", meta_lead_id="62345678901234563")
        self.add_lead(source="WEBSITE", meta_lead_id="72345678901234564")
        self.assertEqual(len(self.events()), 0)

        # Valid META lead after enable enqueues normally.
        lead = self.add_lead(meta_lead_id="82345678901234565")
        rows = self.events()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].lead_id, lead.id)
        self.assertEqual(rows[0].event_stage, "LEAD_CREATED")

    def test_native_status_transitions_map_stages_and_collapse_won_aliases(self):
        self.configure(TENANT_A)
        lead = self.add_lead(meta_lead_id=LEADGEN_A)

        db = self.Session()
        try:
            with tenant_scope(db, TENANT_A, enforce=True):
                db_lead = db.query(Lead).filter(Lead.id == lead.id).one()
                db_lead.status = "QUALIFIED"
                db.commit()
                db.refresh(db_lead)
                db_lead.status = "TRIAL"
                db.commit()
                db.refresh(db_lead)
                db_lead.status = "WON"
                db.commit()
                db.refresh(db_lead)
                # Same canonical stage -> deduped by stable event_id.
                db_lead.status = "CONVERTED"
                db.commit()
                db.refresh(db_lead)
                db_lead.status = "CONVERTED_TO_SUPPORT"
                db.commit()
                db.refresh(db_lead)
                # Unmapped status -> no CAPI event.
                db_lead.status = "NOT_INTERESTED"
                db.commit()
        finally:
            db.close()

        events = self.events(TENANT_A)
        by_stage = {}
        for event in events:
            by_stage.setdefault(event.event_stage, []).append(event)
        self.assertEqual(
            set(by_stage.keys()), {"LEAD_CREATED", "QUALIFIED", "TRIAL", "WON"}
        )
        self.assertEqual(len(by_stage["WON"]), 1)
        self.assertEqual(by_stage["QUALIFIED"][0].event_name, "QualifiedLead")
        self.assertEqual(
            by_stage["QUALIFIED"][0].event_id,
            f"capi:{TENANT_A}:lead:{lead.id}:QUALIFIED",
        )
        self.assertEqual(by_stage["TRIAL"][0].event_name, "SalesOpportunity")
        self.assertEqual(by_stage["WON"][0].event_name, "Converted")
        self.assertEqual(
            by_stage["WON"][0].event_id,
            f"capi:{TENANT_A}:lead:{lead.id}:WON",
        )
        self.assertEqual(by_stage["WON"][0].channel, CHANNEL_LEAD_ADS)
        for event in events:
            self.assertEqual(event.tenant_id, TENANT_A)

    def test_status_mapping_overrides_and_failure_does_not_break_lead_update(self):
        self.configure(
            TENANT_A,
            event_names={"native": {"WON": "PurchaseCustom"}, "ctwa": {}},
        )
        lead = self.add_lead(meta_lead_id=LEADGEN_A)
        db = self.Session()
        try:
            with tenant_scope(db, TENANT_A, enforce=True):
                db_lead = db.query(Lead).filter(Lead.id == lead.id).one()
                db_lead.status = "WON"
                db.commit()
        finally:
            db.close()
        won = [e for e in self.events() if e.event_stage == "WON"]
        self.assertEqual(len(won), 1)
        self.assertEqual(won[0].event_name, "PurchaseCustom")

        # A listener exception must never propagate into the lead update.
        with patch(
            "integrations.meta.capi_service.handle_lead_status_changed_on_connection",
            side_effect=RuntimeError("capi down"),
        ):
            db = self.Session()
            try:
                with tenant_scope(db, TENANT_A, enforce=True):
                    db_lead = db.query(Lead).filter(Lead.id == lead.id).one()
                    db_lead.status = "QUALIFIED"
                    db.commit()
                    db.refresh(db_lead)
                    self.assertEqual(db_lead.status, "QUALIFIED")
            finally:
                db.close()

    def test_native_reinquiry_explicit_enqueue_uses_incoming_leadgen_and_dedupes(self):
        self.configure(TENANT_A)
        lead = self.add_lead(meta_lead_id=LEADGEN_A)
        self.assertEqual(len(self.events()), 1)

        db = self.Session()
        try:
            with tenant_scope(db, TENANT_A, enforce=True):
                db_lead = db.query(Lead).filter(Lead.id == lead.id).one()
                enqueued = enqueue_native_initial_for_lead(
                    db,
                    db_lead,
                    leadgen_id=LEADGEN_REINQ,
                    occurred_at=db_lead.created_at,
                    commit=True,
                )
                self.assertIsNotNone(enqueued)
                self.assertEqual(
                    enqueued.event_id,
                    f"capi:{TENANT_A}:leadgen:{LEADGEN_REINQ}:LEAD_CREATED",
                )
                self.assertEqual(
                    json.loads(enqueued.payload_json)["user_data"]["lead_id"],
                    int(LEADGEN_REINQ),
                )
                # Same leadgen ID again is a no-op.
                again = enqueue_native_initial_for_lead(
                    db,
                    db_lead,
                    leadgen_id=LEADGEN_REINQ,
                    occurred_at=db_lead.created_at,
                    commit=True,
                )
                self.assertEqual(again.id, enqueued.id)
                self.assertIsNone(
                    enqueue_native_initial_for_lead(
                        db, db_lead, leadgen_id="bad", commit=True
                    )
                )
                db.refresh(db_lead)
                self.assertEqual(db_lead.meta_lead_id, LEADGEN_A)
        finally:
            db.close()

        events = self.events()
        self.assertEqual(len(events), 2)
        self.assertEqual(
            {e.event_id for e in events},
            {
                f"capi:{TENANT_A}:leadgen:{LEADGEN_A}:LEAD_CREATED",
                f"capi:{TENANT_A}:leadgen:{LEADGEN_REINQ}:LEAD_CREATED",
            },
        )

    def test_ctwa_initial_enqueue_and_status_transitions(self):
        self.configure(TENANT_A)
        message_time = get_ist_now() - timedelta(hours=1)
        lead = self.add_lead(
            source="WHATSAPP_ADS", meta_lead_id=None, email="ctwa@example.com"
        )
        self.assertEqual(len(self.events()), 0)
        attribution = self.add_attribution(
            lead, ctwa_clid="click-ctwa-1", message_timestamp=message_time
        )

        db = self.Session()
        try:
            with tenant_scope(db, TENANT_A, enforce=True):
                db_lead = db.query(Lead).filter(Lead.id == lead.id).one()
                db_attr = (
                    db.query(WhatsAppAdAttribution)
                    .filter(WhatsAppAdAttribution.id == attribution.id)
                    .one()
                )
                event = enqueue_ctwa_initial_for_attribution(db, db_lead, db_attr)
                self.assertIsNotNone(event)
                # Re-running is idempotent.
                again = enqueue_ctwa_initial_for_attribution(db, db_lead, db_attr)
                self.assertEqual(again.id, event.id)
                db.commit()

                db_lead.status = "QUALIFIED"
                db.commit()
                db_lead.status = "TRIAL"
                db.commit()
                db_lead.status = "WON"
                db.commit()
                db_lead.status = "CONVERTED"
                db.commit()
        finally:
            db.close()

        events = self.events(TENANT_A)
        by_stage = {}
        for event in events:
            self.assertEqual(event.channel, CHANNEL_CTWA)
            self.assertEqual(event.action_source, "business_messaging")
            self.assertEqual(event.attribution_id, attribution.id)
            self.assertEqual(event.lead_id, lead.id)
            by_stage.setdefault(event.event_stage, []).append(event)
        self.assertEqual(
            set(by_stage.keys()), {"LEAD_CREATED", "QUALIFIED", "TRIAL", "WON"}
        )
        self.assertEqual(len(by_stage["WON"]), 1)
        self.assertEqual(by_stage["LEAD_CREATED"][0].event_name, "LeadSubmitted")
        self.assertEqual(
            by_stage["LEAD_CREATED"][0].event_id,
            f"capi:{TENANT_A}:ctwa:{attribution.id}:LEAD_CREATED",
        )
        self.assertEqual(by_stage["QUALIFIED"][0].event_name, "QualifiedLead")
        self.assertEqual(by_stage["TRIAL"][0].event_name, "QualifiedLead")
        self.assertEqual(by_stage["WON"][0].event_name, "Purchase")
        self.assertEqual(
            by_stage["TRIAL"][0].event_id,
            f"capi:{TENANT_A}:ctwa:{attribution.id}:TRIAL",
        )

        payload = self.event_payload(by_stage["LEAD_CREATED"][0])
        self.assertEqual(payload["action_source"], "business_messaging")
        self.assertEqual(payload["messaging_channel"], "whatsapp")
        self.assertEqual(payload["user_data"]["whatsapp_business_account_id"], "waba-777")
        self.assertEqual(payload["user_data"]["ctwa_clid"], "click-ctwa-1")
        self.assertEqual(payload["user_data"]["em"], sha256_hex("ctwa@example.com"))
        self.assertNotIn("ctwa@example.com", by_stage["LEAD_CREATED"][0].payload_json)
        self.assertEqual(
            by_stage["LEAD_CREATED"][0].occurred_at,
            ist_to_utc_naive(message_time),
        )

    def test_ctwa_missing_clid_uses_tenant_page_or_meta_page_fallback(self):
        # No page configured -> cannot build fallback payload.
        self.configure(TENANT_A)
        lead = self.add_lead(source="WHATSAPP_ADS", meta_lead_id=None)
        attribution = self.add_attribution(
            lead,
            ctwa_clid=None,
            message_timestamp=get_ist_now() - timedelta(minutes=5),
        )
        db = self.Session()
        try:
            with tenant_scope(db, TENANT_A, enforce=True):
                db_lead = db.query(Lead).filter(Lead.id == lead.id).one()
                db_attr = (
                    db.query(WhatsAppAdAttribution)
                    .filter(WhatsAppAdAttribution.id == attribution.id)
                    .one()
                )
                self.assertIsNone(
                    enqueue_ctwa_initial_for_attribution(db, db_lead, db_attr)
                )
        finally:
            db.close()
        self.assertEqual(len(self.events()), 0)

        # Tenant META config page_id is used when present.
        db = self.Session()
        try:
            with tenant_scope(db, TENANT_A, enforce=True):
                row = (
                    db.query(IntegrationConfig)
                    .filter(IntegrationConfig.tenant_id == TENANT_A)
                    .one()
                )
                data = json.loads(row.config_data)
                data["page_id"] = "555555555555555"
                row.config_data = json.dumps(data)
                db.commit()
                enqueue_ctwa_initial_for_attribution(db, db_lead, db_attr)
                db.commit()
        finally:
            db.close()
        events = self.events(TENANT_A)
        self.assertEqual(len(events), 1)
        payload = self.event_payload(events[0])
        self.assertEqual(payload["user_data"]["page_id"], "555555555555555")
        self.assertNotIn("ctwa_clid", payload["user_data"])

        # Falls back to the tenant's first connected MetaPage.
        self.configure(TENANT_B)
        lead_b = self.add_lead(
            TENANT_B,
            source="WHATSAPP_ADS",
            meta_lead_id=None,
            email="pagefallback@example.com",
            phone="+91 90000 00002",
        )
        db = self.Session()
        try:
            with tenant_scope(db, TENANT_B, enforce=True):
                db.add(
                    MetaPage(
                        page_id="666666666666666",
                        page_name="Tenant B Page",
                        encrypted_access_token=encrypt_token("page-token-b"),
                        status="CONNECTED",
                    )
                )
                db.commit()
        finally:
            db.close()
        attr_b = self.add_attribution(
            lead_b,
            tenant_id=TENANT_B,
            ctwa_clid=None,
            business_account_id="waba-b",
            message_timestamp=get_ist_now() - timedelta(minutes=2),
        )
        db = self.Session()
        try:
            with tenant_scope(db, TENANT_B, enforce=True):
                db_lead = db.query(Lead).filter(Lead.id == lead_b.id).one()
                db_attr = (
                    db.query(WhatsAppAdAttribution)
                    .filter(WhatsAppAdAttribution.id == attr_b.id)
                    .one()
                )
                event = enqueue_ctwa_initial_for_attribution(db, db_lead, db_attr)
                db.commit()
        finally:
            db.close()
        payload_b = json.loads(event.payload_json)
        self.assertEqual(payload_b["user_data"]["page_id"], "666666666666666")
        self.assertEqual(
            payload_b["user_data"]["whatsapp_business_account_id"], "waba-b"
        )

    def test_ctwa_webhook_service_enqueues_initial_outbox_event(self):
        self.configure(LEGACY_TENANT)
        payload = {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "id": "waba-test-1",
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "messaging_product": "whatsapp",
                                "metadata": {
                                    "display_phone_number": "919999999999",
                                    "phone_number_id": "phone-number-test-1",
                                },
                                "contacts": [
                                    {
                                        "profile": {"name": "Ravi Sharma"},
                                        "wa_id": "9876543210",
                                    }
                                ],
                                "messages": [
                                    {
                                        "from": "9876543210",
                                        "id": "wamid.capi.ctwa.1",
                                        "timestamp": "1762000000",
                                        "type": "text",
                                        "text": {"body": "Interested in your ad"},
                                        "referral": {
                                            "source_url": "https://fb.me/ad-1",
                                            "source_id": "ad-1",
                                            "source_type": "ad",
                                            "headline": "Ad headline",
                                            "ctwa_clid": "click-webhook-1",
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                }
            ],
        }
        db = self.Session()
        try:
            with patch.dict(
                os.environ,
                {
                    "WHATSAPP_AD_APP_SECRET": "unused-service-test",
                    "WHATSAPP_AD_BUSINESS_ACCOUNT_ID": "waba-test-1",
                    "WHATSAPP_AD_MIRROR_INBOX": "false",
                    "WHATSAPP_AD_ACCESS_TOKEN": "",
                    "META_MARKETING_ACCESS_TOKEN": "",
                },
                clear=False,
            ):
                with tenant_scope(db, LEGACY_TENANT, enforce=True):
                    summary = WhatsAppAdLeadService.process_payload(db, payload)
            self.assertEqual(summary["processed"], 1, summary)
            lead = db.query(Lead).filter(Lead.source == "WHATSAPP_ADS").one()
            attribution = (
                db.query(WhatsAppAdAttribution)
                .filter(WhatsAppAdAttribution.lead_id == lead.id)
                .one()
            )
            event = (
                db.query(MetaCapiEvent)
                .filter(MetaCapiEvent.tenant_id == LEGACY_TENANT)
                .one()
            )
            self.assertEqual(event.channel, CHANNEL_CTWA)
            self.assertEqual(event.event_name, "LeadSubmitted")
            self.assertEqual(event.event_stage, "LEAD_CREATED")
            self.assertEqual(event.attribution_id, attribution.id)
            self.assertEqual(event.lead_id, lead.id)
            self.assertEqual(
                event.event_id,
                f"capi:{LEGACY_TENANT}:ctwa:{attribution.id}:LEAD_CREATED",
            )
            body = json.loads(event.payload_json)
            self.assertEqual(body["user_data"]["ctwa_clid"], "click-webhook-1")
            self.assertEqual(
                body["user_data"]["whatsapp_business_account_id"], "waba-test-1"
            )
            self.assertEqual(body["event_time"], 1762000000)
            self.assertNotIn("9876543210", event.payload_json)
            self.assertEqual(
                body["user_data"]["ph"], sha256_hex("919876543210")
            )
        finally:
            db.close()

    # ------------------------------------------------------------------
    # Delivery / retries / 7-day window
    # ------------------------------------------------------------------

    def _add_pending_event(self, tenant_id=TENANT_A, **overrides):
        values = {
            "tenant_id": tenant_id,
            "lead_id": None,
            "attribution_id": None,
            "event_id": f"capi:{tenant_id}:manual:{os.urandom(4).hex()}",
            "event_name": "Lead",
            "event_stage": "LEAD_CREATED",
            "channel": CHANNEL_LEAD_ADS,
            "action_source": "system_generated",
            "status": STATUS_PENDING,
            "attempts": 0,
            "next_attempt_at": datetime.utcnow() - timedelta(seconds=1),
            "payload_json": json.dumps(
                {
                    "event_name": "Lead",
                    "event_time": 1762000000,
                    "action_source": "system_generated",
                    "user_data": {"lead_id": int(LEADGEN_A)},
                }
            ),
            "occurred_at": datetime.utcnow() - timedelta(hours=1),
            "created_at": datetime.utcnow(),
            "updated_at": datetime.utcnow(),
        }
        values.update(overrides)
        db = self.Session()
        try:
            event = MetaCapiEvent(**values)
            db.add(event)
            db.commit()
            db.refresh(event)
            return event
        finally:
            db.close()

    def test_flush_sends_individual_event_with_test_code_and_marks_sent(self):
        self.configure(TENANT_A, test_event_code="TESTFLUSH")
        pending = self._add_pending_event()
        db = self.Session()
        try:
            with tenant_scope(db, TENANT_A, enforce=True):
                with patch(
                    "integrations.meta.capi_service.post_graph_event",
                    return_value=(
                        200,
                        {
                            "events_received": 1,
                            "messages": [],
                            "fbtrace_id": "trace-ok",
                        },
                        {},
                    ),
                ) as post:
                    result = flush_pending_for_tenant(db, TENANT_A, limit=10)
                self.assertEqual(result["processed"], 1)
                self.assertEqual(result["sent"], 1)
                self.assertEqual(result["failed"], 0)
                self.assertEqual(post.call_count, 1)
                kwargs = post.call_args.kwargs
                self.assertEqual(kwargs["api_version"], "v26.0")
                self.assertEqual(kwargs["dataset_id"], DATASET_A)
                self.assertEqual(kwargs["access_token"], TOKEN_A)
                body = kwargs["body"]
                self.assertEqual(len(body["data"]), 1)
                self.assertEqual(body["test_event_code"], "TESTFLUSH")
                self.assertEqual(body["data"][0]["event_name"], "Lead")

                pending = db.get(MetaCapiEvent, pending.id)
                self.assertEqual(pending.status, STATUS_SENT)
                self.assertEqual(pending.attempts, 1)
                self.assertIsNotNone(pending.sent_at)
                self.assertIsNone(pending.next_attempt_at)
                self.assertIsNone(pending.last_error)
                response = json.loads(pending.response_json)
                self.assertEqual(response["events_received"], 1)
                self.assertEqual(response["fbtrace_id"], "trace-ok")
                self.assertNotIn(TOKEN_A, pending.response_json)
        finally:
            db.close()

    def test_flush_omits_test_code_in_production_and_processes_one_at_a_time(self):
        self.configure(TENANT_A, test_event_code="")
        first = self._add_pending_event()
        second = self._add_pending_event()
        db = self.Session()
        try:
            with tenant_scope(db, TENANT_A, enforce=True):
                with patch(
                    "integrations.meta.capi_service.post_graph_event",
                    return_value=(200, {"events_received": 1}, {}),
                ) as post:
                    result = flush_pending_for_tenant(db, TENANT_A, limit=10)
                self.assertEqual(post.call_count, 2)
                for call in post.call_args_list:
                    self.assertNotIn("test_event_code", call.kwargs["body"])
                self.assertEqual(result["sent"], 2)
                first = db.get(MetaCapiEvent, first.id)
                second = db.get(MetaCapiEvent, second.id)
                self.assertEqual(first.status, STATUS_SENT)
                self.assertEqual(second.status, STATUS_SENT)
        finally:
            db.close()

    def test_flush_retries_retryable_errors_with_backoff_and_sanitizes_token(self):
        self.configure(TENANT_A, test_event_code="")
        pending = self._add_pending_event()
        now = datetime.utcnow()
        error_data = {
            "error": {
                "message": f"Temporary failure for token {TOKEN_A}",
                "code": 2,
                "fbtrace_id": "trace-retry",
            }
        }
        db = self.Session()
        try:
            with tenant_scope(db, TENANT_A, enforce=True):
                with patch(
                    "integrations.meta.capi_service.post_graph_event",
                    return_value=(503, error_data, {}),
                ):
                    result = flush_pending_for_tenant(db, TENANT_A, limit=10, now=now)
                self.assertEqual(result["retried"], 1)
                pending = db.get(MetaCapiEvent, pending.id)
                self.assertEqual(pending.status, STATUS_PENDING)
                self.assertEqual(pending.attempts, 1)
                self.assertIsNotNone(pending.next_attempt_at)
                delta = (pending.next_attempt_at - now).total_seconds()
                self.assertAlmostEqual(delta, 60, delta=2)
                self.assertIn("Temporary failure", pending.last_error)
                self.assertNotIn(TOKEN_A, pending.last_error)
                self.assertNotIn(TOKEN_A, pending.response_json or "")
                self.assertIn("[redacted]", pending.last_error)

                # Not due yet -> skipped by the due filter.
                with patch(
                    "integrations.meta.capi_service.post_graph_event",
                    side_effect=AssertionError("must not send before due"),
                ) as post_early:
                    early = flush_pending_for_tenant(
                        db, TENANT_A, limit=10, now=now + timedelta(seconds=30)
                    )
                self.assertEqual(early["processed"], 0)
                self.assertEqual(post_early.call_count, 0)

                # Once due again, success marks it SENT.
                with patch(
                    "integrations.meta.capi_service.post_graph_event",
                    return_value=(200, {"events_received": 1}, {}),
                ) as post_late:
                    late = flush_pending_for_tenant(
                        db, TENANT_A, limit=10, now=now + timedelta(seconds=61)
                    )
                self.assertEqual(late["sent"], 1)
                self.assertEqual(post_late.call_count, 1)
                pending = db.get(MetaCapiEvent, pending.id)
                self.assertEqual(pending.status, STATUS_SENT)
                self.assertEqual(pending.attempts, 2)
                self.assertIsNone(pending.last_error)
        finally:
            db.close()

    def test_flush_non_retryable_4xx_fails_and_network_error_stops_at_max_attempts(self):
        self.configure(TENANT_A)
        bad = self._add_pending_event()
        db = self.Session()
        try:
            with tenant_scope(db, TENANT_A, enforce=True):
                with patch(
                    "integrations.meta.capi_service.post_graph_event",
                    return_value=(
                        400,
                        {
                            "error": {
                                "message": f"Invalid OAuth access token {TOKEN_A}",
                                "type": "OAuthException",
                                "code": 190,
                                "error_subcode": 463,
                                "fbtrace_id": "trace-bad",
                            }
                        },
                        {},
                    ),
                ):
                    result = flush_pending_for_tenant(db, TENANT_A, limit=10)
                self.assertEqual(result["failed"], 1)
                bad = db.get(MetaCapiEvent, bad.id)
                self.assertEqual(bad.status, STATUS_FAILED)
                self.assertEqual(bad.attempts, 1)
                self.assertIsNone(bad.next_attempt_at)
                self.assertIn("Invalid OAuth", bad.last_error)
                self.assertIn("code 190", bad.last_error)
                self.assertIn("subcode 463", bad.last_error)
                self.assertNotIn(TOKEN_A, bad.last_error)
                self.assertNotIn(TOKEN_A, bad.response_json or "")
                self.assertIn("OAuthException", bad.response_json)
                self.assertIn("trace-bad", bad.response_json)
        finally:
            db.close()

        # Network exception retries until MAX_ATTEMPTS (5) then fails.
        network = self._add_pending_event(attempts=4)
        now = datetime.utcnow()
        db = self.Session()
        try:
            with tenant_scope(db, TENANT_A, enforce=True):
                with patch(
                    "integrations.meta.capi_service.post_graph_event",
                    side_effect=RuntimeError(f"timeout {TOKEN_A}"),
                ):
                    result = flush_pending_for_tenant(
                        db, TENANT_A, limit=10, now=now
                    )
                self.assertEqual(result["failed"], 1)
                network = db.get(MetaCapiEvent, network.id)
                self.assertEqual(network.status, STATUS_FAILED)
                self.assertEqual(network.attempts, 5)
                self.assertIsNone(network.next_attempt_at)
                self.assertNotIn(TOKEN_A, network.last_error)
                self.assertIn("[redacted]", network.last_error)
        finally:
            db.close()

    def test_flush_skips_events_older_than_seven_days(self):
        self.configure(TENANT_A)
        old = self._add_pending_event(
            occurred_at=datetime.utcnow() - timedelta(days=8)
        )
        recent = self._add_pending_event(
            occurred_at=datetime.utcnow() - timedelta(days=6)
        )
        db = self.Session()
        try:
            with tenant_scope(db, TENANT_A, enforce=True):
                with patch(
                    "integrations.meta.capi_service.post_graph_event",
                    return_value=(200, {"events_received": 1}, {}),
                ) as post:
                    result = flush_pending_for_tenant(db, TENANT_A, limit=10)
                self.assertEqual(post.call_count, 1)
                self.assertEqual(result["skipped"], 1)
                self.assertEqual(result["sent"], 1)
                old = db.get(MetaCapiEvent, old.id)
                recent = db.get(MetaCapiEvent, recent.id)
                self.assertEqual(old.status, STATUS_SKIPPED)
                self.assertEqual(old.attempts, 0)
                self.assertIn("7-day window", old.last_error)
                self.assertEqual(recent.status, STATUS_SENT)
        finally:
            db.close()

    def test_flush_does_nothing_when_disabled_or_unconfigured(self):
        self.configure(TENANT_A, enabled=False)
        pending = self._add_pending_event()
        db = self.Session()
        try:
            with tenant_scope(db, TENANT_A, enforce=True):
                with patch(
                    "integrations.meta.capi_service.post_graph_event",
                    side_effect=AssertionError("must not send"),
                ):
                    result = flush_pending_for_tenant(db, TENANT_A)
                self.assertFalse(result["enabled"])
                self.assertEqual(result["processed"], 0)
                pending = db.get(MetaCapiEvent, pending.id)
                self.assertEqual(pending.status, STATUS_PENDING)
        finally:
            db.close()

    # ------------------------------------------------------------------
    # API: status/events/roles/tenant isolation
    # ------------------------------------------------------------------

    def test_api_roles_and_tenant_isolation(self):
        self.configure(TENANT_A)
        self.configure(TENANT_B)
        lead_a = self.add_lead(meta_lead_id=LEADGEN_A, email="a@example.com")
        lead_b = self.add_lead(
            TENANT_B,
            meta_lead_id=LEADGEN_B,
            email="b@example.com",
            phone="+91 90000 00003",
        )
        event_a = self.events(TENANT_A)[0]
        event_b = self.events(TENANT_B)[0]

        # Admin A: full status/config visibility, no raw token.
        self.as_user("ADMIN", TENANT_A)
        response = self.client.get("/api/integrations/meta/capi/status")
        self.assertEqual(response.status_code, 200, response.text)
        status_a = response.json()
        self.assertEqual(status_a["stats"]["total"], 1)
        self.assertEqual(status_a["stats"]["pending"], 1)
        self.assertTrue(status_a["has_access_token"])
        self.assertNotIn(TOKEN_A, response.text)
        self.assertNotIn('"access_token":', response.text)

        response = self.client.get("/api/integrations/meta/capi/events")
        self.assertEqual(response.status_code, 200, response.text)
        events_a = response.json()["events"]
        self.assertEqual([e["id"] for e in events_a], [event_a.id])
        self.assertEqual(events_a[0]["lead_id"], lead_a.id)
        self.assertNotIn("payload_json", events_a[0])

        response = self.client.get(
            "/api/integrations/meta/capi/events", params={"status": "SENT"}
        )
        self.assertEqual(response.json()["events"], [])
        response = self.client.get(
            "/api/integrations/meta/capi/events", params={"status": "BOGUS"}
        )
        self.assertEqual(response.status_code, 400)

        # Manager can view but cannot mutate.
        self.as_user("MANAGER", TENANT_A)
        self.assertEqual(
            self.client.get("/api/integrations/meta/capi/status").status_code, 200
        )
        self.assertEqual(
            self.client.get("/api/integrations/meta/capi/events").status_code, 200
        )
        self.assertEqual(
            self.client.put(
                "/api/integrations/meta/capi/config", json={"enabled": False}
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post("/api/integrations/meta/capi/test", json={}).status_code,
            403,
        )
        self.assertEqual(
            self.client.post("/api/integrations/meta/capi/flush").status_code, 403
        )
        self.assertEqual(
            self.client.post("/api/integrations/meta/capi/backfill", json={}).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                f"/api/integrations/meta/capi/events/{event_a.id}/retry"
            ).status_code,
            403,
        )

        # Other roles cannot read.
        self.as_user("SALES_EXECUTIVE", TENANT_A)
        self.assertEqual(
            self.client.get("/api/integrations/meta/capi/status").status_code, 403
        )
        self.assertEqual(
            self.client.get("/api/integrations/meta/capi/events").status_code, 403
        )

        # Admin B only sees tenant B rows and cannot retry tenant A's event.
        self.as_user("ADMIN", TENANT_B)
        response = self.client.get("/api/integrations/meta/capi/status")
        status_b = response.json()
        self.assertEqual(status_b["stats"]["total"], 1)
        self.assertEqual(status_b["dataset_id"], DATASET_B)
        self.assertNotIn(DATASET_A, response.text)
        events_b = self.client.get("/api/integrations/meta/capi/events").json()["events"]
        self.assertEqual([e["id"] for e in events_b], [event_b.id])
        self.assertEqual(events_b[0]["lead_id"], lead_b.id)

        response = self.client.post(
            f"/api/integrations/meta/capi/events/{event_a.id}/retry"
        )
        self.assertEqual(response.status_code, 404, response.text)
        # Make event_a FAILED to ensure it is the tenant filter, not status.
        db = self.Session()
        try:
            row = db.query(MetaCapiEvent).filter(MetaCapiEvent.id == event_a.id).one()
            row.status = STATUS_FAILED
            row.last_error = "boom"
            db.commit()
        finally:
            db.close()
        response = self.client.post(
            f"/api/integrations/meta/capi/events/{event_a.id}/retry"
        )
        self.assertEqual(response.status_code, 404, response.text)

    # ------------------------------------------------------------------
    # API: test event, retry, flush, backfill
    # ------------------------------------------------------------------

    def test_test_event_endpoint_requires_test_code_and_sends_directly(self):
        self.configure(TENANT_A, test_event_code="")
        lead = self.add_lead(meta_lead_id=LEADGEN_A)
        self.add_lead(source="MANUAL", meta_lead_id=None, phone="+91 90000 00004")
        self.as_user("ADMIN", TENANT_A)

        response = self.client.post("/api/integrations/meta/capi/test", json={})
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("Test Event Code", response.json()["detail"])

        self.configure(TENANT_A, test_event_code="TESTDIRECT")
        before = len(self.events(TENANT_A))
        with patch(
            "integrations.meta.capi_service.post_graph_event",
            return_value=(
                200,
                {"events_received": 1, "messages": [], "fbtrace_id": "trace-direct"},
                {},
            ),
        ) as post:
            response = self.client.post(
                "/api/integrations/meta/capi/test", json={"lead_id": lead.id}
            )
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertTrue(result["success"])
        self.assertEqual(result["channel"], "native")
        self.assertEqual(result["event_name"], "Lead")
        self.assertEqual(result["lead_id"], lead.id)
        self.assertTrue(result["event_id"].startswith(f"capi:{TENANT_A}:test:"))
        self.assertEqual(result["events_received"], 1)
        self.assertEqual(result["fbtrace_id"], "trace-direct")
        self.assertEqual(post.call_count, 1)
        body = post.call_args.kwargs["body"]
        self.assertEqual(body["test_event_code"], "TESTDIRECT")
        self.assertEqual(body["data"][0]["event_id"], result["event_id"])
        self.assertEqual(body["data"][0]["event_name"], "Lead")
        # Direct test sending never creates an outbox row.
        self.assertEqual(len(self.events(TENANT_A)), before)

        # Without lead_id, picks the latest eligible recent Meta lead.
        with patch(
            "integrations.meta.capi_service.post_graph_event",
            return_value=(200, {"events_received": 1}, {}),
        ) as post_auto:
            response = self.client.post("/api/integrations/meta/capi/test", json={})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["success"])
        self.assertEqual(response.json()["lead_id"], lead.id)
        self.assertEqual(post_auto.call_count, 1)

        # Failure from Meta is reported safely without leaking the token.
        with patch(
            "integrations.meta.capi_service.post_graph_event",
            return_value=(
                400,
                {
                    "error": {
                        "message": f"Bad token {TOKEN_A}",
                        "code": 190,
                        "fbtrace_id": "trace-test-fail",
                    }
                },
                {},
            ),
        ):
            response = self.client.post(
                "/api/integrations/meta/capi/test", json={"lead_id": lead.id}
            )
        self.assertEqual(response.status_code, 200, response.text)
        failed = response.json()
        self.assertFalse(failed["success"])
        self.assertIn("Bad token", failed["error"])
        self.assertNotIn(TOKEN_A, response.text)

        # Ineligible lead and another tenant's lead are rejected.
        db = self.Session()
        try:
            manual_lead = (
                db.query(Lead).filter(Lead.source == "MANUAL").one()
            )
            manual_lead_id = manual_lead.id
        finally:
            db.close()
        response = self.client.post(
            "/api/integrations/meta/capi/test", json={"lead_id": manual_lead_id}
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.configure(TENANT_B)
        lead_b = self.add_lead(
            TENANT_B,
            meta_lead_id=LEADGEN_B,
            email="b2@example.com",
            phone="+91 90000 00005",
        )
        response = self.client.post(
            "/api/integrations/meta/capi/test", json={"lead_id": lead_b.id}
        )
        self.assertEqual(response.status_code, 404, response.text)

    def test_retry_and_flush_endpoints(self):
        self.configure(TENANT_A)
        lead = self.add_lead(meta_lead_id=LEADGEN_A)
        event = self.events(TENANT_A)[0]
        self.as_user("ADMIN", TENANT_A)

        # Pending events cannot be "retried".
        response = self.client.post(
            f"/api/integrations/meta/capi/events/{event.id}/retry"
        )
        self.assertEqual(response.status_code, 400, response.text)
        response = self.client.post("/api/integrations/meta/capi/events/999999/retry")
        self.assertEqual(response.status_code, 404, response.text)

        db = self.Session()
        try:
            row = db.query(MetaCapiEvent).filter(MetaCapiEvent.id == event.id).one()
            row.status = STATUS_FAILED
            row.attempts = 3
            row.last_error = "old error"
            row.next_attempt_at = None
            db.commit()
        finally:
            db.close()

        response = self.client.post(
            f"/api/integrations/meta/capi/events/{event.id}/retry"
        )
        self.assertEqual(response.status_code, 200, response.text)
        retried = response.json()["event"]
        self.assertEqual(retried["status"], STATUS_PENDING)
        self.assertEqual(retried["attempts"], 0)
        self.assertIsNone(retried["last_error"])
        self.assertIsNotNone(retried["next_attempt_at"])

        with patch(
            "integrations.meta.capi_service.post_graph_event",
            return_value=(200, {"events_received": 1}, {}),
        ) as post:
            response = self.client.post("/api/integrations/meta/capi/flush")
        self.assertEqual(response.status_code, 200, response.text)
        flush = response.json()
        self.assertEqual(flush["processed"], 1)
        self.assertEqual(flush["sent"], 1)
        self.assertEqual(post.call_count, 1)
        events = self.client.get("/api/integrations/meta/capi/events").json()["events"]
        self.assertEqual(events[0]["status"], STATUS_SENT)
        self.assertEqual(events[0]["lead_id"], lead.id)

        # Retry works for SKIPPED too.
        db = self.Session()
        try:
            row = db.query(MetaCapiEvent).filter(MetaCapiEvent.id == event.id).one()
            row.status = STATUS_SKIPPED
            db.commit()
        finally:
            db.close()
        response = self.client.post(
            f"/api/integrations/meta/capi/events/{event.id}/retry"
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["event"]["status"], STATUS_PENDING)

    def test_backfill_initial_events_window_truthful_timestamps_and_dedupe(self):
        # Save a disabled config first so lead insertion hooks do not enqueue.
        self.configure(TENANT_A, enabled=False)
        now_ist = get_ist_now()
        recent_created = now_ist - timedelta(days=2)
        old_created = now_ist - timedelta(days=10)

        recent_lead = self.add_lead(
            meta_lead_id=LEADGEN_A, created_at=recent_created
        )
        old_lead = self.add_lead(
            meta_lead_id=LEADGEN_REINQ,
            email="old@example.com",
            created_at=old_created,
        )
        invalid_lead = self.add_lead(
            meta_lead_id="not-valid",
            email="invalid@example.com",
            created_at=recent_created,
        )

        ctwa_lead = self.add_lead(
            source="WHATSAPP_ADS",
            meta_lead_id=None,
            email="ctwa-recent@example.com",
            created_at=now_ist - timedelta(days=1),
        )
        recent_attr = self.add_attribution(
            ctwa_lead,
            ctwa_clid="click-recent",
            message_timestamp=now_ist - timedelta(days=1),
            created_at=now_ist - timedelta(days=1),
        )
        old_ctwa_lead = self.add_lead(
            source="WHATSAPP_ADS",
            meta_lead_id=None,
            email="ctwa-old@example.com",
            phone="+91 90000 00006",
            created_at=old_created,
        )
        self.add_attribution(
            old_ctwa_lead,
            ctwa_clid="click-old",
            message_timestamp=old_created,
            created_at=old_created,
        )
        self.assertEqual(len(self.events(TENANT_A)), 0)

        self.configure(TENANT_A, enabled=True)
        self.as_user("ADMIN", TENANT_A)
        response = self.client.post(
            "/api/integrations/meta/capi/backfill", json={"days": 7, "limit": 200}
        )
        self.assertEqual(response.status_code, 200, response.text)
        summary = response.json()
        self.assertEqual(summary["days"], 7)
        self.assertEqual(summary["scanned"], 3)
        self.assertEqual(summary["enqueued"], 2)
        self.assertEqual(summary["existing"], 0)
        self.assertEqual(summary["skipped"], 1)
        self.assertFalse(summary["truncated"])

        events = self.events(TENANT_A)
        self.assertEqual(len(events), 2)
        by_channel = {e.channel: e for e in events}
        self.assertEqual(set(by_channel.keys()), {CHANNEL_LEAD_ADS, CHANNEL_CTWA})

        native_event = by_channel[CHANNEL_LEAD_ADS]
        self.assertEqual(native_event.lead_id, recent_lead.id)
        self.assertEqual(
            native_event.event_id,
            f"capi:{TENANT_A}:leadgen:{LEADGEN_A}:LEAD_CREATED",
        )
        expected_utc = ist_to_utc_naive(recent_created)
        self.assertEqual(native_event.occurred_at, expected_utc)
        self.assertEqual(
            self.event_payload(native_event)["event_time"],
            epoch_from_utc_naive(expected_utc),
        )
        # Recent lead timestamp, not `now`.
        self.assertLess(
            self.event_payload(native_event)["event_time"],
            epoch_from_utc_naive(ist_to_utc_naive(now_ist)) - 3600,
        )

        ctwa_event = by_channel[CHANNEL_CTWA]
        self.assertEqual(ctwa_event.lead_id, ctwa_lead.id)
        self.assertEqual(ctwa_event.attribution_id, recent_attr.id)
        self.assertEqual(
            ctwa_event.event_id,
            f"capi:{TENANT_A}:ctwa:{recent_attr.id}:LEAD_CREATED",
        )
        self.assertEqual(
            self.event_payload(ctwa_event)["user_data"]["ctwa_clid"],
            "click-recent",
        )
        self.assertEqual(
            ctwa_event.occurred_at,
            ist_to_utc_naive(now_ist - timedelta(days=1)),
        )

        # Old leads/attributions and invalid leadgen IDs were never enqueued.
        ids = {e.lead_id for e in events}
        self.assertNotIn(old_lead.id, ids)
        self.assertNotIn(invalid_lead.id, ids)
        self.assertNotIn(old_ctwa_lead.id, ids)

        # Second run dedupes by event_id; no additional rows.
        response = self.client.post(
            "/api/integrations/meta/capi/backfill", json={"days": 7, "limit": 200}
        )
        self.assertEqual(response.status_code, 200, response.text)
        second = response.json()
        self.assertEqual(second["enqueued"], 0)
        self.assertEqual(second["existing"], 2)
        self.assertEqual(len(self.events(TENANT_A)), 2)

    def test_backfill_validation_and_requires_enabled(self):
        self.as_user("ADMIN", TENANT_A)
        response = self.client.post(
            "/api/integrations/meta/capi/backfill", json={"days": 7, "limit": 200}
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("Enable the Conversions API", response.json()["detail"])

        self.configure(TENANT_A, enabled=False)
        response = self.client.post(
            "/api/integrations/meta/capi/backfill", json={"days": 7, "limit": 200}
        )
        self.assertEqual(response.status_code, 400, response.text)

        self.configure(TENANT_A, enabled=True)
        for payload in ({"days": 8}, {"days": 0}, {"days": 7, "limit": 0}):
            with self.subTest(payload=payload):
                response = self.client.post(
                    "/api/integrations/meta/capi/backfill", json=payload
                )
                self.assertEqual(response.status_code, 422, response.text)

        db = self.Session()
        try:
            with tenant_scope(db, TENANT_A, enforce=True):
                for kwargs in (
                    {"days": 8},
                    {"days": 0},
                    {"days": 7, "limit": 0},
                    {"days": 7, "limit": 1001},
                ):
                    with self.assertRaises(ValueError):
                        backfill_initial_events(db, TENANT_A, **kwargs)
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
