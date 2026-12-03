"""CRM general settings: persistence, validation and tenant isolation.

The Settings API is deliberately limited to non-secret organisation
preferences. These tests pin the behaviour that matters for trust:

* defaults are returned before anything is saved;
* only admins can write, while every authenticated user can read;
* invalid values are rejected without creating rows;
* legacy NULL rows belong to the CHN tenant and never leak to another tenant;
* a tenant-owned value always wins over a legacy NULL value.
"""

from __future__ import annotations

import json
import os
import sys
import unittest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import models  # noqa: E402,F401 - registers every table on Base.metadata
from config import settings  # noqa: E402
from database import Base, get_db  # noqa: E402
from main import app  # noqa: E402
from models.audit_log import AuditLog  # noqa: E402
from models.crm_setting import CrmSetting  # noqa: E402
from models.user import User  # noqa: E402
from services.auth import get_current_user  # noqa: E402
from services.tenant_context import (  # noqa: E402
    clear_session_tenant,
    get_session_tenant,
    set_session_tenant,
)


class CrmSettingsTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.drop_all(bind=self.engine)
        Base.metadata.create_all(bind=self.engine)
        self.Session = sessionmaker(
            autocommit=False, autoflush=False, bind=self.engine
        )
        self.db = self.Session()

        self.admin = User(
            username="settings_admin",
            hashed_password="not-used-in-tests",
            role="ADMIN",
            is_active=True,
        )
        self.sales = User(
            username="settings_sales",
            hashed_password="not-used-in-tests",
            role="SALES_EXECUTIVE",
            is_active=True,
        )
        self.db.add_all([self.admin, self.sales])
        self.db.commit()
        self.db.refresh(self.admin)
        self.db.refresh(self.sales)

        app.dependency_overrides[get_db] = self._override_db
        self._as(self.admin)
        set_session_tenant(self.db, settings.LEGACY_TENANT_ID)
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)
        self.client.close()
        self.db.close()
        self.engine.dispose()

    def _override_db(self):
        yield self.db

    def _as(self, user):
        app.dependency_overrides[get_current_user] = lambda: user

    def _payload(self, **overrides):
        payload = {
            "company_name": "Acme CRM",
            "currency": "INR",
            "timezone": "Asia/Kolkata",
            "date_format": "DD/MM/YYYY",
            "email_sender": "ops@acme.test",
        }
        payload.update(overrides)
        return payload

    def _get(self):
        return self.client.get("/api/crm-settings/general")

    def _put(self, **overrides):
        return self.client.put(
            "/api/crm-settings/general", json=self._payload(**overrides)
        )

    def _add_setting(self, key, value, tenant_id):
        # Seed rows without a request tenant: the flush hook would otherwise
        # stamp a NULL row with the current tenant or reject another tenant.
        previous = get_session_tenant(self.db)
        clear_session_tenant(self.db)
        try:
            self.db.add(
                CrmSetting(
                    key=key,
                    value_json=json.dumps(value),
                    tenant_id=tenant_id,
                )
            )
            self.db.commit()
        finally:
            if previous:
                set_session_tenant(self.db, previous)

    # ------------------------------------------------------------------
    # Defaults, persistence and validation
    # ------------------------------------------------------------------
    def test_defaults_are_returned_before_anything_is_saved(self):
        response = self._get()
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["company_name"], "WaCRM Solutions Ltd")
        self.assertEqual(body["currency"], "INR")
        self.assertEqual(body["timezone"], "Asia/Kolkata")
        self.assertEqual(body["date_format"], "DD/MM/YYYY")
        self.assertEqual(body["email_sender"], "support@wacrm.com")

    def test_admin_can_persist_settings_and_the_change_is_audited(self):
        response = self._put()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["company_name"], "Acme CRM")

        row = (
            self.db.query(CrmSetting)
            .filter(
                CrmSetting.key == "company_name",
                CrmSetting.tenant_id == settings.LEGACY_TENANT_ID,
            )
            .first()
        )
        self.assertIsNotNone(row)
        self.assertEqual(json.loads(row.value_json), "Acme CRM")

        audit = (
            self.db.query(AuditLog)
            .filter(AuditLog.action == "CRM_SETTINGS_UPDATED")
            .first()
        )
        self.assertIsNotNone(audit)
        self.assertIn("company_name", audit.details)

        # A subsequent GET reads the persisted value, not the default.
        self.assertEqual(self._get().json()["company_name"], "Acme CRM")

    def test_invalid_values_are_rejected_without_creating_rows(self):
        cases = [
            {"company_name": "   "},
            {"currency": "GBP"},
            {"date_format": "YY/MM/DD"},
            {"timezone": ""},
            {"email_sender": "@missing-local-part"},
        ]
        for overrides in cases:
            response = self._put(**overrides)
            self.assertEqual(
                response.status_code, 400, f"{overrides}: {response.text}"
            )
        self.assertEqual(self.db.query(CrmSetting).count(), 0)

    # ------------------------------------------------------------------
    # Permissions
    # ------------------------------------------------------------------
    def test_non_admin_can_read_but_cannot_write(self):
        self._as(self.sales)

        self.assertEqual(self._get().status_code, 200)
        response = self._put(company_name="Sales Tried This")
        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(self.db.query(CrmSetting).count(), 0)

    # ------------------------------------------------------------------
    # Tenant isolation
    # ------------------------------------------------------------------
    def test_legacy_null_rows_are_visible_only_to_the_legacy_tenant(self):
        self._add_setting("company_name", "Legacy CHN", None)
        self._add_setting("company_name", "Tenant B", "tnt_b")

        set_session_tenant(self.db, settings.LEGACY_TENANT_ID)
        self.assertEqual(self._get().json()["company_name"], "Legacy CHN")

        set_session_tenant(self.db, "tnt_b")
        self.assertEqual(self._get().json()["company_name"], "Tenant B")

        # A third tenant sees neither the CHN legacy row nor Tenant B's row.
        set_session_tenant(self.db, "tnt_c")
        self.assertEqual(
            self._get().json()["company_name"], "WaCRM Solutions Ltd"
        )

    def test_tenant_owned_value_wins_over_a_legacy_null_value(self):
        self._add_setting("company_name", "Legacy CHN", None)
        self._add_setting("company_name", "CHN Owned", settings.LEGACY_TENANT_ID)

        set_session_tenant(self.db, settings.LEGACY_TENANT_ID)
        self.assertEqual(self._get().json()["company_name"], "CHN Owned")

    def test_writing_as_another_tenant_does_not_overwrite_the_legacy_row(self):
        self._add_setting("company_name", "Legacy CHN", None)

        set_session_tenant(self.db, "tnt_b")
        response = self._put(company_name="Tenant B Owned")
        self.assertEqual(response.status_code, 200, response.text)

        legacy = (
            self.db.query(CrmSetting)
            .filter(
                CrmSetting.key == "company_name",
                CrmSetting.tenant_id.is_(None),
            )
            .one()
        )
        self.assertEqual(json.loads(legacy.value_json), "Legacy CHN")

        tenant_b = (
            self.db.query(CrmSetting)
            .filter(
                CrmSetting.key == "company_name",
                CrmSetting.tenant_id == "tnt_b",
            )
            .one()
        )
        self.assertEqual(json.loads(tenant_b.value_json), "Tenant B Owned")


if __name__ == "__main__":
    unittest.main()
