"""Phase 5/6 platform billing, usage, branding, notifications, support,
integrations, settings and Super Admin identities.

Isolated in-memory SQLite and a temporary upload root only. No live CRM record
or production upload file is read or written.

Run from the repository root:
    backend\\venv\\Scripts\\python.exe -m unittest backend.tests.test_superadmin_phase56 -v
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models  # noqa: F401 - registers every model on Base.metadata
from config import settings
from database import Base, get_db
from main import app as fastapi_app
from models.employee import Employee
from models.finance import Payment as CrmPayment
from models.integration import IntegrationConfig
from models.lead import Lead
from models.platform import (
    INVOICE_STATUS_PAID,
    INVOICE_STATUS_SENT,
    PlatformCompany,
    PlatformInvoice,
    PlatformNotification,
    PlatformNotificationDelivery,
    PlatformPayment,
    PlatformSetting,
    PlatformSupportAccess,
    SuperAdmin,
    SuperAdminAuditLog,
)
from models.user import User
from services.platform_usage import (
    assert_storage_quota,
    company_usage_payload,
    storage_usage,
)
from services.superadmin_auth import create_session, create_session_token
from services.tenant_integrations import get_tenant_config

PLATFORM_PASSWORD = "TestPlatform!2026#Admin"
PLATFORM_PASSWORD_HASH = (
    "$2b$12$dzXEI1UYr9M8JxKTvxuoY.z0efHJ3Ue/U.PrpUJpnpuL8NohqK2M2"
)
CRM_PASSWORD = "CompanyAdmin!2026#"


class Phase56TestBase(unittest.TestCase):
    def setUp(self):
        self.previous_upload_dir = settings.UPLOAD_DIR
        self.upload_dir = tempfile.mkdtemp(prefix="wacrm_phase56_uploads_")
        settings.UPLOAD_DIR = self.upload_dir

        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        self.Session = sessionmaker(
            bind=self.engine, autoflush=False, autocommit=False
        )
        self.db = self.Session()

        fastapi_app.dependency_overrides[get_db] = self._override_get_db
        self.client = TestClient(fastapi_app)

        self.platform_admin = SuperAdmin(
            username="platform.admin",
            email="platform.admin@example.com",
            hashed_password=PLATFORM_PASSWORD_HASH,
            full_name="Platform Admin",
            is_active=True,
            must_change_password=False,
        )
        self.db.add(self.platform_admin)
        self.db.commit()
        self.db.refresh(self.platform_admin)

        session = create_session(self.db, self.platform_admin, None)
        token = create_session_token(self.platform_admin, session)
        self.headers = {"Authorization": f"Bearer {token}"}

    def tearDown(self):
        fastapi_app.dependency_overrides.pop(get_db, None)
        self.db.close()
        Base.metadata.drop_all(bind=self.engine)
        self.engine.dispose()
        settings.UPLOAD_DIR = self.previous_upload_dir
        shutil.rmtree(self.upload_dir, ignore_errors=True)

    def _override_get_db(self):
        db = self.Session()
        try:
            yield db
        finally:
            db.close()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def create_plan(self, **overrides):
        payload = {
            "code": "GROWTH",
            "name": "Growth",
            "status": "ACTIVE",
            "billing_cycle": "MONTHLY",
            "currency": "INR",
            "base_price": 1000.0,
            "trial_days": 0,
            "max_users": 10,
            "max_leads": 100,
            "max_storage_gb": 10,
            "module_keys": ["dashboard", "leads", "customers"],
            "is_public": True,
            "sort_order": 10,
        }
        payload.update(overrides)
        response = self.client.post(
            "/api/superadmin/plans", json=payload, headers=self.headers
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def onboard_company(
        self,
        *,
        name,
        plan_id=None,
        username=None,
        email=None,
        domain=None,
        include_admin=False,
    ):
        slug = name.lower().replace(" ", "-")
        payload = {
            "name": name,
            "email": email or f"{slug}@example.com",
            "contact_person": "Owner",
            "country": "India",
            "domain": domain or f"{slug}.example.com",
            "timezone": "Asia/Kolkata",
            "currency": "INR",
            "date_format": "DD/MM/YYYY",
        }
        if plan_id is not None:
            payload["plan_id"] = plan_id
        if include_admin:
            payload["admin"] = {
                "name": "Owner",
                "username": username or f"{slug}.admin",
                "email": email or f"{slug}@example.com",
                "password": CRM_PASSWORD,
            }
        response = self.client.post(
            "/api/superadmin/companies", json=payload, headers=self.headers
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def add_user(self, tenant_id, username, *, active=True):
        user = User(
            tenant_id=tenant_id,
            username=username,
            hashed_password="x",
            role="SALES_EXECUTIVE",
            is_active=active,
        )
        self.db.add(user)
        self.db.flush()
        self.db.add(
            Employee(
                tenant_id=tenant_id,
                user_id=user.id,
                name=username,
                email=f"{username}@example.com",
                username=username,
                role="SALES_EXECUTIVE",
                status="ACTIVE",
            )
        )
        self.db.commit()
        self.db.refresh(user)
        return user

    def add_lead(self, tenant_id, name, phone):
        lead = Lead(
            tenant_id=tenant_id,
            name=name,
            phone=phone,
            source="Manual",
            status="NEW LEAD",
        )
        self.db.add(lead)
        self.db.commit()
        self.db.refresh(lead)
        return lead

    def db_company(self, company_id):
        self.db.expire_all()
        return (
            self.db.query(PlatformCompany)
            .filter(PlatformCompany.id == company_id)
            .first()
        )

    # ------------------------------------------------------------------
    # Billing
    # ------------------------------------------------------------------
    def test_platform_invoice_and_payment_never_touch_crm_finance(self):
        plan = self.create_plan()
        company = self.onboard_company(name="Billing Co", plan_id=plan["id"])[
            "company"
        ]

        invoice = self.client.post(
            "/api/superadmin/billing/invoices",
            json={
                "company_id": company["id"],
                "subscription_id": company["subscription_id"],
                "description": "Platform subscription",
                "subtotal": 1000,
                "tax_amount": 180,
                "status": "SENT",
            },
            headers=self.headers,
        )
        self.assertEqual(invoice.status_code, 201, invoice.text)
        invoice_body = invoice.json()
        self.assertEqual(invoice_body["total_amount"], 1180.0)
        self.assertEqual(invoice_body["status"], INVOICE_STATUS_SENT)
        self.assertEqual(invoice_body["outstanding"], 1180.0)

        first_payment = self.client.post(
            "/api/superadmin/billing/payments",
            json={
                "company_id": company["id"],
                "invoice_id": invoice_body["id"],
                "amount": 500,
                "gateway": "BANK_TRANSFER",
                "reference": "UTR-1",
            },
            headers=self.headers,
        )
        self.assertEqual(first_payment.status_code, 201, first_payment.text)

        partial = self.client.get(
            f"/api/superadmin/billing/invoices/{invoice_body['id']}",
            headers=self.headers,
        )
        self.assertEqual(partial.status_code, 200, partial.text)
        self.assertEqual(partial.json()["amount_paid"], 500.0)
        self.assertEqual(partial.json()["outstanding"], 680.0)
        self.assertEqual(partial.json()["status"], INVOICE_STATUS_SENT)

        second_payment = self.client.post(
            "/api/superadmin/billing/payments",
            json={
                "company_id": company["id"],
                "invoice_id": invoice_body["id"],
                "amount": 680,
                "gateway": "UPI",
            },
            headers=self.headers,
        )
        self.assertEqual(second_payment.status_code, 201, second_payment.text)

        paid = self.client.get(
            f"/api/superadmin/billing/invoices/{invoice_body['id']}",
            headers=self.headers,
        )
        self.assertEqual(paid.json()["status"], INVOICE_STATUS_PAID)
        self.assertEqual(paid.json()["amount_paid"], 1180.0)
        self.assertEqual(paid.json()["outstanding"], 0.0)

        overpay = self.client.post(
            "/api/superadmin/billing/payments",
            json={
                "company_id": company["id"],
                "invoice_id": invoice_body["id"],
                "amount": 1,
            },
            headers=self.headers,
        )
        self.assertEqual(overpay.status_code, 400, overpay.text)

        self.db.expire_all()
        self.assertEqual(self.db.query(PlatformInvoice).count(), 1)
        self.assertEqual(self.db.query(PlatformPayment).count(), 2)
        # Platform billing must never create a CRM Finance row.
        self.assertEqual(self.db.query(CrmPayment).count(), 0)

        history = self.client.get(
            f"/api/superadmin/billing/subscriptions/{company['subscription_id']}/history",
            headers=self.headers,
        )
        self.assertEqual(history.status_code, 200, history.text)
        events = {item["event"] for item in history.json()}
        self.assertIn("INVOICE_CREATED", events)
        self.assertIn("PAYMENT_RECORDED", events)

    def test_billing_metrics_use_only_real_ledger_rows(self):
        plan = self.create_plan()
        company = self.onboard_company(name="Metrics Co", plan_id=plan["id"])[
            "company"
        ]
        self.client.post(
            "/api/superadmin/billing/invoices",
            json={
                "company_id": company["id"],
                "subtotal": 2000,
                "tax_amount": 0,
                "status": "SENT",
            },
            headers=self.headers,
        )
        metrics = self.client.get(
            "/api/superadmin/billing/metrics", headers=self.headers
        )
        self.assertEqual(metrics.status_code, 200, metrics.text)
        body = metrics.json()
        self.assertTrue(body["available"])
        self.assertEqual(body["invoices"]["total"], 1)
        self.assertEqual(body["invoices"]["invoiced"], 2000.0)
        self.assertEqual(body["invoices"]["collected"], 0.0)
        self.assertEqual(body["invoices"]["outstanding"], 2000.0)
        self.assertEqual(body["payments"]["total"], 0)

        recent = self.client.get(
            "/api/superadmin/billing/recent-payments", headers=self.headers
        )
        self.assertEqual(recent.status_code, 200)
        self.assertEqual(recent.json()["items"], [])

    # ------------------------------------------------------------------
    # Usage and storage
    # ------------------------------------------------------------------
    def test_usage_counts_only_the_named_tenant(self):
        plan = self.create_plan(max_users=10, max_leads=10)
        company_a = self.onboard_company(
            name="Tenant Alpha", plan_id=plan["id"], include_admin=True
        )["company"]
        company_b = self.onboard_company(
            name="Tenant Beta", plan_id=plan["id"], include_admin=True
        )["company"]

        self.add_user(company_a["tenant_id"], "alpha.sales.1")
        self.add_user(company_a["tenant_id"], "alpha.sales.2", active=False)
        self.add_lead(company_a["tenant_id"], "Alpha Lead 1", "9000000001")
        self.add_lead(company_a["tenant_id"], "Alpha Lead 2", "9000000002")
        self.add_lead(company_a["tenant_id"], "Alpha Lead 3", "9000000003")
        self.add_user(company_b["tenant_id"], "beta.sales.1")
        self.add_lead(company_b["tenant_id"], "Beta Lead 1", "9000000004")

        usage_a = self.client.get(
            f"/api/superadmin/usage/companies/{company_a['id']}",
            headers=self.headers,
        )
        self.assertEqual(usage_a.status_code, 200, usage_a.text)
        body = usage_a.json()
        self.assertEqual(body["users"]["used"], 3)  # admin + two added
        self.assertEqual(body["users"]["active"], 2)  # admin + active added
        self.assertEqual(body["users"]["limit"], 10)
        self.assertEqual(body["leads"]["used"], 3)
        self.assertEqual(body["leads"]["limit"], 10)

        usage_b = self.client.get(
            f"/api/superadmin/usage/companies/{company_b['id']}",
            headers=self.headers,
        )
        self.assertEqual(usage_b.json()["users"]["used"], 2)
        self.assertEqual(usage_b.json()["leads"]["used"], 1)

        overview = self.client.get(
            "/api/superadmin/usage", headers=self.headers
        )
        self.assertEqual(overview.status_code, 200, overview.text)
        totals = overview.json()["totals"]
        self.assertEqual(totals["users"], 5)
        self.assertEqual(totals["leads"], 4)

    def test_storage_counts_existing_referenced_files_only(self):
        plan = self.create_plan()
        company = self.onboard_company(name="Storage Co", plan_id=plan["id"])[
            "company"
        ]
        tenant_id = company["tenant_id"]

        employee = (
            self.db.query(Employee)
            .filter(Employee.user_id == self.add_user(tenant_id, "storage.user").id)
            .first()
        )
        profile_dir = Path(self.upload_dir) / "profiles" / str(employee.id)
        profile_dir.mkdir(parents=True)
        (profile_dir / "avatar.jpg").write_bytes(b"x" * 1024)
        employee.photo_url = f"/uploads/profiles/{employee.id}/avatar.jpg"

        missing_employee = Employee(
            tenant_id=tenant_id,
            name="Missing File",
            email="missing.file@example.com",
            username="missing.file",
            role="SALES_EXECUTIVE",
            status="ACTIVE",
            photo_url="/uploads/profiles/999999/not-there.jpg",
        )
        self.db.add(missing_employee)
        self.db.commit()

        usage = storage_usage(self.db, tenant_id)
        self.assertEqual(usage["files"], 1)
        self.assertGreaterEqual(usage["bytes"], 1024)
        self.assertEqual(usage["missing_references"], 1)

        other_tenant = self.onboard_company(
            name="Other Storage Co", plan_id=plan["id"]
        )["company"]["tenant_id"]
        self.assertEqual(storage_usage(self.db, other_tenant)["files"], 0)

    def test_storage_quota_blocks_uploads_when_plan_is_exhausted(self):
        plan = self.create_plan(max_storage_gb=0)
        company = self.onboard_company(name="Quota Co", plan_id=plan["id"])[
            "company"
        ]
        tenant_id = company["tenant_id"]

        with self.assertRaises(Exception) as context:
            assert_storage_quota(self.db, tenant_id, additional_bytes=1)
        self.assertEqual(getattr(context.exception, "status_code", None), 402)

        # A company with no plan is not restricted.
        unrestricted = self.onboard_company(name="Free Co")["company"]
        assert_storage_quota(
            self.db, unrestricted["tenant_id"], additional_bytes=1024
        )

    def test_company_usage_payload_reports_real_plan_limits(self):
        plan = self.create_plan(max_users=2, max_leads=3, max_storage_gb=1)
        company = self.onboard_company(name="Limits Co", plan_id=plan["id"])[
            "company"
        ]
        self.db.expire_all()
        row = self.db_company(company["id"])
        payload = company_usage_payload(self.db, row)
        self.assertEqual(payload["plan_id"], plan["id"])
        self.assertEqual(payload["plan_name"], "Growth")
        self.assertEqual(payload["users"]["limit"], 2)
        self.assertEqual(payload["leads"]["limit"], 3)
        self.assertEqual(payload["storage"]["limit_gb"], 1)
        self.assertEqual(payload["storage"]["limit_bytes"], 1024 ** 3)

    # ------------------------------------------------------------------
    # Notifications
    # ------------------------------------------------------------------
    def test_notification_targeting_materialises_exact_deliveries(self):
        active_plan = self.create_plan(
            code="ACTIVE", name="Active", trial_days=0
        )
        trial_plan = self.create_plan(
            code="TRIAL", name="Trial", trial_days=14
        )
        active_a = self.onboard_company(
            name="Active A", plan_id=active_plan["id"]
        )["company"]
        active_b = self.onboard_company(
            name="Active B", plan_id=active_plan["id"]
        )["company"]
        trial_c = self.onboard_company(
            name="Trial C", plan_id=trial_plan["id"]
        )["company"]

        preview = self.client.post(
            "/api/superadmin/notifications/preview",
            json={"title": "x", "body": "y", "audience": "ACTIVE"},
            headers=self.headers,
        )
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(
            {item["id"] for item in preview.json()["items"]},
            {active_a["id"], active_b["id"]},
        )

        created = self.client.post(
            "/api/superadmin/notifications",
            json={
                "title": "Platform maintenance",
                "body": "Scheduled maintenance tonight.",
                "audience": "ACTIVE",
                "priority": "WARNING",
            },
            headers=self.headers,
        )
        self.assertEqual(created.status_code, 201, created.text)
        notification_id = created.json()["id"]
        self.assertEqual(created.json()["status"], "DRAFT")

        published = self.client.post(
            f"/api/superadmin/notifications/{notification_id}/publish",
            headers=self.headers,
        )
        self.assertEqual(published.status_code, 200, published.text)
        body = published.json()
        self.assertEqual(body["status"], "PUBLISHED")
        self.assertEqual(body["delivery_count"], 2)
        delivered_companies = {
            item["company_id"] for item in body["deliveries"]
        }
        self.assertEqual(delivered_companies, {active_a["id"], active_b["id"]})
        self.assertNotIn(trial_c["id"], delivered_companies)

        self.db.expire_all()
        self.assertEqual(
            self.db.query(PlatformNotificationDelivery).count(), 2
        )

        # Publishing again must not duplicate deliveries.
        republished = self.client.post(
            f"/api/superadmin/notifications/{notification_id}/publish",
            headers=self.headers,
        )
        self.assertEqual(republished.status_code, 200, republished.text)
        self.assertEqual(republished.json()["delivery_count"], 2)

    def test_published_notification_audience_cannot_change(self):
        plan = self.create_plan()
        self.onboard_company(name="Audience Co", plan_id=plan["id"])
        created = self.client.post(
            "/api/superadmin/notifications",
            json={
                "title": "Audience lock",
                "body": "Body",
                "audience": "ALL",
                "status": "PUBLISHED",
            },
            headers=self.headers,
        )
        self.assertEqual(created.status_code, 201, created.text)
        changed = self.client.patch(
            f"/api/superadmin/notifications/{created.json()['id']}",
            json={"audience": "TRIAL"},
            headers=self.headers,
        )
        self.assertEqual(changed.status_code, 400, changed.text)
        self.assertIn("cannot be changed", changed.json()["detail"])

    # ------------------------------------------------------------------
    # Support access
    # ------------------------------------------------------------------
    def test_support_access_expires_and_is_audited(self):
        plan = self.create_plan()
        company = self.onboard_company(name="Support Co", plan_id=plan["id"])[
            "company"
        ]

        blocked = self.client.get(
            f"/api/superadmin/support/companies/{company['id']}/diagnostics",
            headers=self.headers,
        )
        self.assertEqual(blocked.status_code, 403, blocked.text)

        granted = self.client.post(
            f"/api/superadmin/support/companies/{company['id']}/access",
            json={
                "reason": "Investigate a reported login issue",
                "hours": 1,
                "scope": "READ_ONLY",
            },
            headers=self.headers,
        )
        self.assertEqual(granted.status_code, 200, granted.text)
        access = granted.json()
        self.assertEqual(access["status"], "ACTIVE")
        self.assertEqual(access["scope"], "READ_ONLY")

        allowed = self.client.get(
            f"/api/superadmin/support/companies/{company['id']}/diagnostics",
            headers=self.headers,
        )
        self.assertEqual(allowed.status_code, 200, allowed.text)
        self.assertEqual(allowed.json()["tenant_id"], company["tenant_id"])

        # Move the real expiry into the past; no clock patching is involved.
        self.db.expire_all()
        row = (
            self.db.query(PlatformSupportAccess)
            .filter(PlatformSupportAccess.id == access["id"])
            .first()
        )
        row.expires_at = datetime.utcnow() - timedelta(minutes=1)
        self.db.commit()

        expired = self.client.get(
            f"/api/superadmin/support/companies/{company['id']}/diagnostics",
            headers=self.headers,
        )
        self.assertEqual(expired.status_code, 403, expired.text)

        listed = self.client.get(
            f"/api/superadmin/support/access?company_id={company['id']}",
            headers=self.headers,
        )
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.json()["items"][0]["status"], "EXPIRED")

        audit_actions = {
            row.action
            for row in self.db.query(SuperAdminAuditLog).all()
        }
        self.assertIn("PLATFORM_SUPPORT_ACCESS_GRANT", audit_actions)
        self.assertIn("PLATFORM_SUPPORT_DIAGNOSTICS_READ", audit_actions)

    def test_support_access_revocation_is_immediate(self):
        plan = self.create_plan()
        company = self.onboard_company(name="Revoke Co", plan_id=plan["id"])[
            "company"
        ]
        granted = self.client.post(
            f"/api/superadmin/support/companies/{company['id']}/access",
            json={"reason": "Diagnostics", "hours": 2},
            headers=self.headers,
        )
        self.assertEqual(granted.status_code, 200, granted.text)
        access_id = granted.json()["id"]

        revoked = self.client.post(
            f"/api/superadmin/support/access/{access_id}/revoke",
            json={"reason": "Issue resolved"},
            headers=self.headers,
        )
        self.assertEqual(revoked.status_code, 200, revoked.text)
        self.assertEqual(revoked.json()["status"], "REVOKED")

        blocked = self.client.get(
            f"/api/superadmin/support/companies/{company['id']}/diagnostics",
            headers=self.headers,
        )
        self.assertEqual(blocked.status_code, 403, blocked.text)

    # ------------------------------------------------------------------
    # Tenant integration credentials
    # ------------------------------------------------------------------
    def test_tenant_integration_credentials_are_isolated_and_masked(self):
        plan = self.create_plan()
        company_a = self.onboard_company(name="Integration A", plan_id=plan["id"])[
            "company"
        ]
        company_b = self.onboard_company(name="Integration B", plan_id=plan["id"])[
            "company"
        ]
        company_c = self.onboard_company(name="Integration C", plan_id=plan["id"])[
            "company"
        ]

        config_a = {
            "app_id": "app-a",
            "app_secret": "secret-a",
            "access_token": "token-a",
            "verify_token": "verify-a",
            "page_id": "page-a",
        }
        config_b = {
            "app_id": "app-b",
            "app_secret": "secret-b",
            "access_token": "token-b",
            "verify_token": "verify-b",
            "page_id": "page-b",
        }
        for company, config in ((company_a, config_a), (company_b, config_b)):
            response = self.client.patch(
                f"/api/superadmin/integrations/companies/{company['id']}/META",
                json={"status": "CONNECTED", "config_data": config},
                headers=self.headers,
            )
            self.assertEqual(response.status_code, 200, response.text)

        listed_a = self.client.get(
            f"/api/superadmin/integrations/companies/{company_a['id']}",
            headers=self.headers,
        )
        self.assertEqual(listed_a.status_code, 200, listed_a.text)
        meta_a = next(
            item
            for item in listed_a.json()["items"]
            if item["integration_type"] == "META"
        )
        self.assertEqual(meta_a["masked_config"]["app_id"], "app-a")
        self.assertNotEqual(meta_a["masked_config"]["app_secret"], "secret-a")
        self.assertIn("\u2022", meta_a["masked_config"]["app_secret"])

        listed_b = self.client.get(
            f"/api/superadmin/integrations/companies/{company_b['id']}",
            headers=self.headers,
        )
        meta_b = next(
            item
            for item in listed_b.json()["items"]
            if item["integration_type"] == "META"
        )
        self.assertEqual(meta_b["masked_config"]["app_id"], "app-b")
        self.assertNotIn("app-a", json.dumps(meta_b["masked_config"]))

        # A legacy NULL-tenant row must never leak to a non-legacy tenant.
        self.db.add(
            IntegrationConfig(
                tenant_id=None,
                integration_type="WEBSITE",
                status="CONNECTED",
                config_data=json.dumps({"api_key": "legacy-website-key"}),
            )
        )
        self.db.commit()
        self.assertIsNone(
            get_tenant_config(self.db, company_c["tenant_id"], "WEBSITE")
        )
        listed_c = self.client.get(
            f"/api/superadmin/integrations/companies/{company_c['id']}",
            headers=self.headers,
        )
        website_c = next(
            item
            for item in listed_c.json()["items"]
            if item["integration_type"] == "WEBSITE"
        )
        self.assertEqual(website_c["status"], "NOT_CONNECTED")
        self.assertEqual(website_c["masked_config"], {})

        # Sending the mask back preserves the real secret.
        unchanged = self.client.patch(
            f"/api/superadmin/integrations/companies/{company_a['id']}/META",
            json={
                "config_data": {
                    "app_secret": meta_a["masked_config"]["app_secret"]
                }
            },
            headers=self.headers,
        )
        self.assertEqual(unchanged.status_code, 200, unchanged.text)
        self.db.expire_all()
        row = (
            self.db.query(IntegrationConfig)
            .filter(
                IntegrationConfig.integration_type == "META",
                IntegrationConfig.tenant_id == company_a["tenant_id"],
            )
            .first()
        )
        self.assertEqual(json.loads(row.config_data)["app_secret"], "secret-a")

    def test_integration_cannot_be_connected_with_missing_fields(self):
        plan = self.create_plan()
        company = self.onboard_company(name="Incomplete Co", plan_id=plan["id"])[
            "company"
        ]
        response = self.client.patch(
            f"/api/superadmin/integrations/companies/{company['id']}/WHATSAPP",
            json={
                "status": "CONNECTED",
                "config_data": {"phone_number_id": "123"},
            },
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("missing required fields", response.json()["detail"])

        checked = self.client.post(
            f"/api/superadmin/integrations/companies/{company['id']}/WHATSAPP/test",
            headers=self.headers,
        )
        self.assertEqual(checked.status_code, 200, checked.text)
        self.assertFalse(checked.json()["configured"])
        self.assertIn("access_token", checked.json()["missing_fields"])

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    def test_settings_defaults_override_validation_and_reset(self):
        listed = self.client.get("/api/superadmin/settings", headers=self.headers)
        self.assertEqual(listed.status_code, 200, listed.text)
        items = {item["key"]: item for item in listed.json()["items"]}
        access_key = "platform.support_access_max_hours"
        self.assertEqual(items[access_key]["value"], 24)
        self.assertTrue(items[access_key]["is_default"])

        changed = self.client.patch(
            f"/api/superadmin/settings/{access_key}",
            json={"value": 48},
            headers=self.headers,
        )
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(changed.json()["value"], 48)
        self.assertFalse(changed.json()["is_default"])
        self.assertEqual(changed.json()["updated_by"], "platform.admin")

        invalid = self.client.patch(
            f"/api/superadmin/settings/{access_key}",
            json={"value": 999},
            headers=self.headers,
        )
        self.assertEqual(invalid.status_code, 400, invalid.text)

        unknown = self.client.patch(
            "/api/superadmin/settings/platform.unknown_key",
            json={"value": 1},
            headers=self.headers,
        )
        self.assertEqual(unknown.status_code, 404, unknown.text)

        reset = self.client.post(
            f"/api/superadmin/settings/{access_key}/reset",
            headers=self.headers,
        )
        self.assertEqual(reset.status_code, 200, reset.text)
        self.assertEqual(reset.json()["value"], 24)
        self.assertTrue(reset.json()["is_default"])

        self.db.expire_all()
        self.assertIsNone(
            self.db.query(PlatformSetting)
            .filter(PlatformSetting.key == access_key)
            .first()
        )

    # ------------------------------------------------------------------
    # Super Admin identities
    # ------------------------------------------------------------------
    def test_platform_user_creation_returns_password_once_and_can_login(self):
        created = self.client.post(
            "/api/superadmin/users",
            json={
                "username": "second.admin",
                "email": "second.admin@example.com",
                "full_name": "Second Admin",
            },
            headers=self.headers,
        )
        self.assertEqual(created.status_code, 201, created.text)
        body = created.json()
        initial_password = body["initial_password"]
        self.assertIsNotNone(initial_password)
        self.assertGreaterEqual(len(initial_password), 12)

        login = self.client.post(
            "/api/superadmin/auth/login",
            json={"username": "second.admin", "password": initial_password},
        )
        self.assertEqual(login.status_code, 200, login.text)
        self.assertTrue(login.json()["user"]["must_change_password"])

        self.db.expire_all()
        audit = (
            self.db.query(SuperAdminAuditLog)
            .filter(SuperAdminAuditLog.action == "SUPERADMIN_USER_CREATE")
            .first()
        )
        self.assertIsNotNone(audit)
        self.assertNotIn(initial_password, audit.details or "")

        # The initial password is never returned again.
        detail = self.client.get(
            f"/api/superadmin/users/{body['id']}", headers=self.headers
        )
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertIsNone(detail.json()["initial_password"])

    def test_platform_user_cannot_deactivate_self(self):
        response = self.client.patch(
            f"/api/superadmin/users/{self.platform_admin.id}",
            json={"is_active": False},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("your own", response.json()["detail"])

    # ------------------------------------------------------------------
    # Dashboard and audit
    # ------------------------------------------------------------------
    def test_dashboard_reports_real_phase56_metrics(self):
        plan = self.create_plan()
        company = self.onboard_company(
            name="Dashboard Co", plan_id=plan["id"], include_admin=True
        )["company"]
        invoice = self.client.post(
            "/api/superadmin/billing/invoices",
            json={
                "company_id": company["id"],
                "subtotal": 500,
                "tax_amount": 0,
                "status": "SENT",
            },
            headers=self.headers,
        )
        self.assertEqual(invoice.status_code, 201, invoice.text)
        self.client.post(
            "/api/superadmin/billing/payments",
            json={
                "company_id": company["id"],
                "invoice_id": invoice.json()["id"],
                "amount": 500,
            },
            headers=self.headers,
        )

        dashboard = self.client.get(
            "/api/superadmin/dashboard", headers=self.headers
        )
        self.assertEqual(dashboard.status_code, 200, dashboard.text)
        body = dashboard.json()
        self.assertTrue(body["billing"]["available"])
        self.assertEqual(body["billing"]["invoices"]["invoiced"], 500.0)
        self.assertEqual(body["billing"]["invoices"]["collected"], 500.0)
        self.assertEqual(body["billing"]["invoices"]["outstanding"], 0.0)
        self.assertEqual(len(body["recent_payments"]), 1)
        self.assertEqual(body["usage"]["totals"]["companies"], 1)
        self.assertIn("notifications", body)
        self.assertIn("support", body)

    def test_audit_filters_and_summary_use_real_rows(self):
        plan = self.create_plan()
        self.onboard_company(name="Audit Co", plan_id=plan["id"])

        filtered = self.client.get(
            "/api/superadmin/audit-logs?action=COMPANY_CREATE&target_type=COMPANY",
            headers=self.headers,
        )
        self.assertEqual(filtered.status_code, 200, filtered.text)
        self.assertGreaterEqual(filtered.json()["total"], 1)
        self.assertTrue(
            all(
                item["action"] == "COMPANY_CREATE"
                for item in filtered.json()["items"]
            )
        )

        future = (datetime.utcnow() + timedelta(days=1)).isoformat()
        empty = self.client.get(
            f"/api/superadmin/audit-logs?date_from={future}",
            headers=self.headers,
        )
        self.assertEqual(empty.status_code, 200, empty.text)
        self.assertEqual(empty.json()["total"], 0)

        summary = self.client.get(
            "/api/superadmin/audit-logs/summary", headers=self.headers
        )
        self.assertEqual(summary.status_code, 200, summary.text)
        actions = {item["action"] for item in summary.json()["by_action"]}
        self.assertIn("COMPANY_CREATE", actions)

    def test_system_health_reports_real_database_and_storage(self):
        response = self.client.get(
            "/api/superadmin/system-health", headers=self.headers
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["database"]["connected"])
        self.assertEqual(Path(body["storage"]["path"]), Path(self.upload_dir))

        database = self.client.get(
            "/api/superadmin/system-health/database", headers=self.headers
        )
        self.assertEqual(database.status_code, 200, database.text)
        self.assertTrue(database.json()["connected"])

        platform_data = self.client.get(
            "/api/superadmin/system-health/platform-data",
            headers=self.headers,
        )
        self.assertEqual(platform_data.status_code, 200, platform_data.text)
        self.assertEqual(platform_data.json()["companies"], 0)


if __name__ == "__main__":
    unittest.main()
