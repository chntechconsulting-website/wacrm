"""Phase 3 tenant isolation tests.

These tests use an isolated in-memory SQLite database and a fresh SQLAlchemy
session per HTTP request, matching the production request/session boundary.
No production table or row is touched.
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.abspath("backend"))

import jwt
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models  # noqa: F401
from config import settings
from database import Base, get_db
from main import app as fastapi_app
from models.activity import LeadActivity
from models.brochure_enquiry import BrochureEnquiry
from models.call_log import CallLog
from models.customer import Customer
from models.deletion_request import DeletionRequest
from models.employee import Employee
from models.excel_import import ExcelImportBatch
from models.finance import CustomerSubscription, Payment, RefundRequest
from models.followup import Followup
from models.integration import IntegrationConfig
from models.lead import Lead, AutoAssignConfig
from models.meta_page import MetaPage
from models.monitoring import FieldVisit
from models.notification import Notification
from models.office_sim import OfficeSimMapping
from models.quotation import Quotation
from models.role import Role
from models.sales_target import SalesTarget
from models.support import (
    CustomerPOC,
    EmployeeLeave,
    SupportCoverageAssignment,
    SupportInteraction,
)
from models.user import User
from models.whatsapp import Conversation, WhatsAppMessage
from models.whatsapp_ad_lead import WhatsAppAdAttribution
from models.workflow import FinanceHandoff, SupportHandoff
from services.auth import create_access_token
from services.followup_reminder_service import check_and_trigger_followup_reminders
from services.lead_assignment_service import auto_assign_pending_leads
from services.tenant_context import (
    TenantIsolationError,
    set_session_tenant,
)

PASSWORD = "TestCrmAdmin!2026#"
PASSWORD_HASH = (
    "$2b$12$QlCPQEd2R37fEQAEA11kxu5K19q6O6zBG4V5zMWiG6POGHZNOn6tO"
)


class Phase3TenantIsolationTests(unittest.TestCase):
    def setUp(self):
        self.previous_enforcement = settings.TENANT_ENFORCEMENT
        settings.TENANT_ENFORCEMENT = True

        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        self.Session = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)

        db = self.Session()
        try:
            self.tenant_a_user = User(
                username="tenant-a-admin",
                hashed_password=PASSWORD_HASH,
                role="ADMIN",
                department="ADMINISTRATION",
                is_active=True,
                tenant_id="tnt_a",
            )
            self.tenant_b_user = User(
                username="tenant-b-admin",
                hashed_password=PASSWORD_HASH,
                role="ADMIN",
                department="ADMINISTRATION",
                is_active=True,
                tenant_id="tnt_b",
            )
            self.tenant_chn_user = User(
                username="tenant-chn-admin",
                hashed_password=PASSWORD_HASH,
                role="ADMIN",
                department="ADMINISTRATION",
                is_active=True,
                tenant_id="tnt_chn",
            )
            db.add_all(
                [self.tenant_a_user, self.tenant_b_user, self.tenant_chn_user]
            )
            db.flush()

            self.lead_a = Lead(
                name="Tenant A lead",
                phone="9100000001",
                tenant_id="tnt_a",
            )
            self.lead_b = Lead(
                name="Tenant B lead",
                phone="9100000002",
                tenant_id="tnt_b",
            )
            self.lead_chn = Lead(
                name="CHN lead",
                phone="9100000003",
                tenant_id="tnt_chn",
            )
            self.lead_legacy_null = Lead(
                name="Legacy NULL lead",
                phone="9100000004",
                tenant_id=None,
            )
            db.add_all(
                [self.lead_a, self.lead_b, self.lead_chn, self.lead_legacy_null]
            )
            db.commit()
            db.refresh(self.tenant_a_user)
            db.refresh(self.tenant_b_user)
            db.refresh(self.tenant_chn_user)
            db.refresh(self.lead_a)
            db.refresh(self.lead_b)
            db.refresh(self.lead_chn)
            db.refresh(self.lead_legacy_null)
            self.lead_a_id = self.lead_a.id
            self.lead_b_id = self.lead_b.id
            self.tenant_a_user_id = self.tenant_a_user.id
            self.tenant_b_user_id = self.tenant_b_user.id
        finally:
            db.close()

        def override_get_db():
            request_db = self.Session()
            try:
                yield request_db
            finally:
                request_db.close()

        fastapi_app.dependency_overrides[get_db] = override_get_db
        self.client = TestClient(fastapi_app)

    def tearDown(self):
        settings.TENANT_ENFORCEMENT = self.previous_enforcement
        fastapi_app.dependency_overrides.pop(get_db, None)
        self.client.close()
        Base.metadata.drop_all(bind=self.engine)
        self.engine.dispose()

    def login(self, username):
        response = self.client.post(
            "/api/auth/login",
            json={"username": username, "password": PASSWORD},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return {
            "Authorization": f"Bearer {response.json()['access_token']}"
        }

    def lead_names(self, headers):
        response = self.client.get(
            "/api/leads?page=1&page_size=50", headers=headers
        )
        self.assertEqual(response.status_code, 200, response.text)
        return {item["name"] for item in response.json()["items"]}

    def test_login_token_contains_tenant_and_user_id(self):
        response = self.client.post(
            "/api/auth/login",
            json={"username": "tenant-a-admin", "password": PASSWORD},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = jwt.decode(
            response.json()["access_token"],
            settings.SECRET_KEY,
            algorithms=[settings.ALGORITHM],
        )
        self.assertEqual(payload["tenant_id"], "tnt_a")
        self.assertEqual(payload["user_id"], self.tenant_a_user_id)

    def test_lead_reads_are_tenant_scoped(self):
        headers_a = self.login("tenant-a-admin")
        self.assertEqual(self.lead_names(headers_a), {"Tenant A lead"})

        headers_b = self.login("tenant-b-admin")
        self.assertEqual(self.lead_names(headers_b), {"Tenant B lead"})

    def test_cross_tenant_lead_detail_is_404(self):
        headers_a = self.login("tenant-a-admin")
        response = self.client.get(
            f"/api/leads/{self.lead_b_id}", headers=headers_a
        )
        self.assertEqual(response.status_code, 404, response.text)

    def test_cross_tenant_update_is_404(self):
        headers_a = self.login("tenant-a-admin")
        response = self.client.put(
            f"/api/leads/{self.lead_b_id}",
            json={"name": "Hijacked"},
            headers=headers_a,
        )
        self.assertEqual(response.status_code, 404, response.text)

    def test_token_with_foreign_tenant_is_rejected(self):
        token = create_access_token(
            {
                "sub": "tenant-a-admin",
                "user_id": self.tenant_a_user_id,
                "tenant_id": "tnt_b",
                "role": "ADMIN",
            }
        )
        response = self.client.get(
            "/api/auth/me", headers={"Authorization": f"Bearer {token}"}
        )
        self.assertEqual(response.status_code, 401, response.text)

    def test_old_token_without_tenant_resolves_from_user_row(self):
        token = create_access_token(
            {
                "sub": "tenant-a-admin",
                "user_id": self.tenant_a_user_id,
                "role": "ADMIN",
            }
        )
        response = self.client.get(
            "/api/auth/me", headers={"Authorization": f"Bearer {token}"}
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["username"], "tenant-a-admin")

    def test_legacy_null_rows_are_visible_only_to_chn(self):
        headers_chn = self.login("tenant-chn-admin")
        self.assertEqual(
            self.lead_names(headers_chn),
            {"CHN lead", "Legacy NULL lead"},
        )

        headers_a = self.login("tenant-a-admin")
        self.assertNotIn("Legacy NULL lead", self.lead_names(headers_a))

    def test_orm_reads_writes_and_bulk_operations_are_scoped(self):
        db = self.Session()
        set_session_tenant(db, "tnt_a")
        try:
            self.assertEqual(
                {lead.name for lead in db.query(Lead).all()},
                {"Tenant A lead"},
            )
            self.assertIsNone(db.get(Lead, self.lead_b_id))

            stamped = Lead(name="Stamped lead", phone="9100000005")
            db.add(stamped)
            db.commit()
            self.assertEqual(stamped.tenant_id, "tnt_a")

            db.add(
                Lead(
                    name="Cross tenant insert",
                    phone="9100000006",
                    tenant_id="tnt_b",
                )
            )
            with self.assertRaises(TenantIsolationError):
                db.commit()
            db.rollback()

            self.assertEqual(
                db.query(Lead)
                .filter(Lead.id == self.lead_b_id)
                .update({Lead.name: "Hijacked"}),
                0,
            )
            self.assertEqual(
                db.query(Lead).filter(Lead.id == self.lead_b_id).delete(),
                0,
            )
        finally:
            db.close()

    def test_activity_department_snapshot_is_tenant_scoped(self):
        db = self.Session()
        try:
            employee_a = Employee(
                name="Activity A Exec",
                email="activity-a@example.com",
                username="activity-a",
                role="SALES_EXECUTIVE",
                department="SALES",
                status="ACTIVE",
                tenant_id="tnt_a",
            )
            employee_b = Employee(
                name="Activity B Exec",
                email="activity-b@example.com",
                username="activity-b",
                role="SUPPORT_EXECUTIVE",
                department="SUPPORT",
                status="ACTIVE",
                tenant_id="tnt_b",
            )
            db.add_all([employee_a, employee_b])
            db.commit()
            db.refresh(employee_a)
            db.refresh(employee_b)
            employee_a_id = employee_a.id
            employee_b_id = employee_b.id
        finally:
            db.close()

        db = self.Session()
        set_session_tenant(db, "tnt_a")
        try:
            own_activity = LeadActivity(
                lead_id=self.lead_a_id,
                performed_by=employee_a_id,
                activity_type="NOTE_ADDED",
                description="Own employee activity",
            )
            forged_activity = LeadActivity(
                lead_id=self.lead_a_id,
                performed_by=employee_b_id,
                activity_type="NOTE_ADDED",
                description="Forged foreign employee activity",
            )
            db.add_all([own_activity, forged_activity])
            db.commit()
            db.refresh(own_activity)
            db.refresh(forged_activity)

            self.assertEqual(own_activity.tenant_id, "tnt_a")
            self.assertEqual(own_activity.department, "SALES")
            self.assertEqual(forged_activity.tenant_id, "tnt_a")
            self.assertIsNone(forged_activity.department)
        finally:
            db.close()

    def test_lead_subroutes_reject_foreign_lead_ids(self):
        headers_a = self.login("tenant-a-admin")

        for path in (
            f"/api/leads/{self.lead_b_id}/proformas",
            f"/api/leads/{self.lead_b_id}/purchase-details",
            f"/api/leads/{self.lead_b_id}/assignments",
            f"/api/leads/{self.lead_b_id}/support-assignment",
        ):
            response = self.client.get(path, headers=headers_a)
            self.assertEqual(response.status_code, 404, f"{path}: {response.text}")

        note = self.client.post(
            f"/api/leads/{self.lead_b_id}/notes",
            headers=headers_a,
            json={"note": "cross-tenant note"},
        )
        self.assertEqual(note.status_code, 404, note.text)

        status = self.client.put(
            f"/api/leads/{self.lead_b_id}/status",
            headers=headers_a,
            json={"status": "CONTACTED"},
        )
        self.assertEqual(status.status_code, 404, status.text)

        followup = self.client.post(
            "/api/followups",
            headers=headers_a,
            json={
                "lead_id": self.lead_b_id,
                "followup_date": date.today().isoformat(),
                "followup_time": "10:00 AM",
                "notes": "cross-tenant followup",
            },
        )
        self.assertEqual(followup.status_code, 404, followup.text)

        delete = self.client.delete(
            f"/api/leads/{self.lead_b_id}", headers=headers_a
        )
        self.assertEqual(delete.status_code, 404, delete.text)

        won = self.client.post(
            f"/api/leads/{self.lead_b_id}/won",
            headers=headers_a,
            json={"total_deal_amount": 100.0},
        )
        self.assertEqual(won.status_code, 400, won.text)

        convert = self.client.post(
            f"/api/leads/{self.lead_b_id}/convert-to-support",
            headers=headers_a,
            json={"note": "cross-tenant conversion"},
        )
        self.assertEqual(convert.status_code, 400, convert.text)

        won_amount = self.client.put(
            f"/api/leads/{self.lead_b_id}/won-amount",
            headers=headers_a,
            json={"amount": 123.0},
        )
        self.assertEqual(won_amount.status_code, 404, won_amount.text)

        support_assign = self.client.put(
            f"/api/leads/{self.lead_b_id}/support-assign",
            headers=headers_a,
            json={"assigned_agent_id": self.tenant_a_user_id},
        )
        self.assertEqual(support_assign.status_code, 404, support_assign.text)

        support_status = self.client.put(
            f"/api/leads/{self.lead_b_id}/support-status",
            headers=headers_a,
            json={"support_status": "ACTIVE"},
        )
        self.assertEqual(support_status.status_code, 404, support_status.text)

        assign = self.client.put(
            f"/api/leads/{self.lead_b_id}/assign",
            headers=headers_a,
            json={"assigned_to": self.tenant_a_user_id},
        )
        self.assertEqual(assign.status_code, 404, assign.text)

        retry_sync = self.client.post(
            f"/api/leads/{self.lead_b_id}/channel-partner/retry-sync",
            headers=headers_a,
        )
        self.assertEqual(retry_sync.status_code, 404, retry_sync.text)

        for path in (
            f"/api/workflow/leads/{self.lead_b_id}/proforma-payment",
            f"/api/integrations/waquote/lead-context/{self.lead_b_id}",
            f"/api/whatsapp/conversations/by-lead/{self.lead_b_id}",
        ):
            response = self.client.get(path, headers=headers_a)
            self.assertEqual(response.status_code, 404, f"{path}: {response.text}")

        payment_mode = self.client.post(
            f"/api/workflow/leads/{self.lead_b_id}/proforma-payment-mode",
            headers=headers_a,
            json={"payment_mode": "BANK_TRANSFER"},
        )
        self.assertEqual(payment_mode.status_code, 400, payment_mode.text)
        self.assertIn("not found", payment_mode.text.lower())

        for path in (
            f"/api/leads/{self.lead_b_id}/waquote/documents",
            f"/api/leads/{self.lead_b_id}/download-quotation",
            f"/api/leads/{self.lead_b_id}/download-proforma",
            f"/api/leads/{self.lead_b_id}/download-invoice",
            f"/api/workflow/deal/{self.lead_b_id}/summary",
            f"/api/workflow/deal/{self.lead_b_id}/timeline",
            f"/api/workflow/leads/{self.lead_b_id}/proformas",
        ):
            response = self.client.get(path, headers=headers_a)
            self.assertEqual(response.status_code, 404, f"{path}: {response.text}")

        for path in (
            f"/api/leads/{self.lead_b_id}/waquote/sync",
            f"/api/leads/{self.lead_b_id}/quotetask/create-quotation",
            f"/api/leads/{self.lead_b_id}/quotetask/sync",
            f"/api/workflow/deal/{self.lead_b_id}/handoff-to-finance",
        ):
            response = self.client.post(path, headers=headers_a)
            self.assertEqual(response.status_code, 404, f"{path}: {response.text}")

        workflow_won = self.client.post(
            f"/api/workflow/deal/{self.lead_b_id}/won",
            headers=headers_a,
            json={"total_deal_amount": 100.0},
        )
        self.assertEqual(workflow_won.status_code, 400, workflow_won.text)

        db = self.Session()
        set_session_tenant(db, "tnt_b")
        try:
            self.assertEqual(
                db.query(Followup)
                .filter(Followup.notes == "cross-tenant followup")
                .count(),
                0,
            )
            survivor = db.query(Lead).filter(Lead.id == self.lead_b_id).one()
            self.assertEqual(survivor.name, "Tenant B lead")
            self.assertNotEqual(survivor.status, "WON")
            self.assertIsNone(survivor.quotetask_quotation_amount)
            self.assertEqual(
                db.query(FinanceHandoff)
                .filter(FinanceHandoff.lead_id == self.lead_b_id)
                .count(),
                0,
            )
            self.assertEqual(
                db.query(SupportHandoff)
                .filter(SupportHandoff.lead_id == self.lead_b_id)
                .count(),
                0,
            )
        finally:
            db.close()

    def test_import_batch_revoke_is_tenant_scoped(self):
        db = self.Session()
        try:
            batch_b = ExcelImportBatch(
                filename="tenant-b-import.xlsx",
                uploaded_by_id=self.tenant_b_user_id,
                uploaded_by_username="tenant-b-admin",
                total_rows=1,
                imported_count=1,
                status="ACTIVE",
                tenant_id="tnt_b",
            )
            db.add(batch_b)
            db.commit()
            db.refresh(batch_b)
            batch_b_id = batch_b.id
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")
        response = self.client.post(
            f"/api/leads/import/batches/{batch_b_id}/revoke",
            headers=headers_a,
            json={"preserve_call_logs": True},
        )
        self.assertEqual(response.status_code, 404, response.text)

        db = self.Session()
        try:
            self.assertEqual(
                db.query(ExcelImportBatch)
                .filter(ExcelImportBatch.id == batch_b_id)
                .one()
                .status,
                "ACTIVE",
            )
        finally:
            db.close()

    def test_whatsapp_ad_attributions_are_tenant_scoped(self):
        db = self.Session()
        try:
            attribution_b = WhatsAppAdAttribution(
                lead_id=self.lead_b_id,
                phone="9180000001",
                contact_name="Ad Beta",
                source_type="ad",
                source_id="ad-phase3-beta",
                resolution_status="PENDING",
                tenant_id="tnt_b",
            )
            db.add(attribution_b)
            db.commit()
            db.refresh(attribution_b)
            attribution_b_id = attribution_b.id
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")

        detail = self.client.get(
            f"/api/whatsapp-ad-leads/{attribution_b_id}", headers=headers_a
        )
        self.assertEqual(detail.status_code, 404, detail.text)

        resolve = self.client.post(
            f"/api/whatsapp-ad-leads/{attribution_b_id}/resolve-attribution",
            headers=headers_a,
        )
        self.assertEqual(resolve.status_code, 404, resolve.text)

        listing = self.client.get("/api/whatsapp-ad-leads", headers=headers_a)
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertNotIn("Ad Beta", listing.text)

        db = self.Session()
        try:
            survivor = db.query(WhatsAppAdAttribution).filter(
                WhatsAppAdAttribution.id == attribution_b_id
            ).one()
            self.assertEqual(survivor.resolution_status, "PENDING")
        finally:
            db.close()

    def test_meta_pages_and_hub_are_tenant_scoped(self):
        db = self.Session()
        try:
            page_b = MetaPage(
                page_id="phase3-meta-page-b",
                page_name="Meta Page Beta",
                encrypted_access_token="encrypted-placeholder",
                status="CONNECTED",
                tenant_id="tnt_b",
            )
            db.add(page_b)
            db.commit()
            page_b_id = page_b.page_id
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")

        listing = self.client.get(
            "/api/integrations/meta/pages", headers=headers_a
        )
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertNotIn("Meta Page Beta", listing.text)

        for path in (
            f"/api/integrations/meta/pages/{page_b_id}/connect",
            f"/api/integrations/meta/pages/{page_b_id}/disconnect",
        ):
            response = self.client.post(path, headers=headers_a)
            self.assertEqual(
                response.status_code, 404, f"{path}: {response.text}"
            )

        delete = self.client.delete(
            f"/api/integrations/meta/pages/{page_b_id}", headers=headers_a
        )
        self.assertEqual(delete.status_code, 404, delete.text)

        sync = self.client.post(
            f"/api/integrations/meta/pages/{page_b_id}/sync", headers=headers_a
        )
        self.assertEqual(sync.status_code, 200, sync.text)
        self.assertFalse(sync.json()["success"], sync.text)

        refresh = self.client.post(
            f"/api/integrations/meta/pages/{page_b_id}/refresh",
            headers=headers_a,
            json={"access_token": "cross-tenant-token"},
        )
        self.assertEqual(refresh.status_code, 200, refresh.text)
        self.assertFalse(refresh.json()["success"], refresh.text)

        # Phase 6 replaced the legacy gate with per-tenant credentials. Tenant A
        # may manage its own META config, but that must never create or modify
        # tenant B's configuration.
        for action, payload in (
            ("configure", {"config_data": {"page_id": "tenant-a-only"}}),
            ("connect", None),
            ("disconnect", None),
        ):
            response = self.client.post(
                f"/api/integrations/hub/meta/{action}",
                headers=headers_a,
                json=payload,
            )
            self.assertEqual(
                response.status_code, 200, f"{action}: {response.text}"
            )

        db = self.Session()
        try:
            configs = {
                row.tenant_id: row
                for row in db.query(IntegrationConfig)
                .filter(IntegrationConfig.integration_type == "META")
                .all()
            }
            self.assertIn("tnt_a", configs)
            self.assertNotIn("tnt_b", configs)
            self.assertEqual(
                json.loads(configs["tnt_a"].config_data),
                {"page_id": "tenant-a-only"},
            )
        finally:
            db.close()

        db = self.Session()
        try:
            survivor = db.query(MetaPage).filter(
                MetaPage.page_id == page_b_id
            ).one()
            self.assertEqual(survivor.status, "CONNECTED")
            self.assertEqual(survivor.page_name, "Meta Page Beta")
            self.assertEqual(
                survivor.encrypted_access_token, "encrypted-placeholder"
            )
        finally:
            db.close()

    def test_waquote_documents_and_downloads_are_tenant_scoped(self):
        db = self.Session()
        try:
            quotation_b = Quotation(
                doc_type="quotation",
                doc_number="PHASE3-WQ-B",
                status="issued",
                payment_status="unpaid",
                customer_name="WQ Beta",
                company_name="WQ Beta company",
                subtotal=100.0,
                grand_total=118.0,
                tax_total=18.0,
                issue_date=datetime.utcnow(),
                tenant_id="tnt_b",
            )
            db.add(quotation_b)
            db.commit()
            db.refresh(quotation_b)
            quotation_b_id = quotation_b.id
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")
        base = f"/api/integrations/waquote/documents/{quotation_b_id}"

        for path in (
            base,
            f"{base}/lead-matches",
            f"/api/integrations/waquote/quotations/{quotation_b_id}/download",
            f"/api/integrations/waquote/proformas/{quotation_b_id}/download",
            f"/api/integrations/waquote/invoices/{quotation_b_id}/download",
        ):
            response = self.client.get(path, headers=headers_a)
            self.assertEqual(response.status_code, 404, f"{path}: {response.text}")

        for path, payload in (
            (f"{base}/link-lead", {"lead_id": self.lead_a_id}),
            (f"{base}/sync-destination", None),
            (
                f"/api/integrations/waquote/quotations/{quotation_b_id}/generate-proforma",
                None,
            ),
        ):
            response = self.client.post(path, headers=headers_a, json=payload)
            self.assertEqual(response.status_code, 404, f"{path}: {response.text}")

        update = self.client.put(
            base,
            headers=headers_a,
            json={"customer_name": "Hijacked quotation"},
        )
        self.assertEqual(update.status_code, 404, update.text)

        db = self.Session()
        try:
            survivor = db.query(Quotation).filter(
                Quotation.id == quotation_b_id
            ).one()
            self.assertEqual(survivor.customer_name, "WQ Beta")
            self.assertEqual(survivor.doc_number, "PHASE3-WQ-B")
        finally:
            db.close()

    def test_moving_a_row_to_another_tenant_is_blocked(self):
        db = self.Session()
        set_session_tenant(db, "tnt_a")
        try:
            lead = db.query(Lead).filter(Lead.id == self.lead_a_id).one()
            lead.tenant_id = "tnt_b"
            with self.assertRaises(TenantIsolationError):
                db.commit()
            db.rollback()
        finally:
            db.close()

    def test_enforcement_off_keeps_legacy_read_behavior(self):
        settings.TENANT_ENFORCEMENT = False
        headers_a = self.login("tenant-a-admin")
        self.assertEqual(
            self.lead_names(headers_a),
            {
                "Tenant A lead",
                "Tenant B lead",
                "CHN lead",
                "Legacy NULL lead",
            },
        )

    def test_admin_purge_only_deletes_the_current_tenant(self):
        headers_a = self.login("tenant-a-admin")
        response = self.client.post(
            "/api/reports/export/purge-leads-calls", headers=headers_a
        )
        self.assertEqual(response.status_code, 200, response.text)

        db = self.Session()
        try:
            remaining = {
                lead.name
                for lead in db.query(Lead).all()
            }
        finally:
            db.close()

        self.assertNotIn("Tenant A lead", remaining)
        self.assertIn("Tenant B lead", remaining)
        self.assertIn("CHN lead", remaining)
        self.assertIn("Legacy NULL lead", remaining)

    def test_followup_reminder_job_is_tenant_aware(self):
        db = self.Session()
        try:
            employee_a = Employee(
                name="Reminder A Exec",
                email="reminder-a@example.test",
                username="reminder-a",
                role="SALES_EXECUTIVE",
                status="ACTIVE",
                user_id=self.tenant_a_user_id,
                tenant_id="tnt_a",
            )
            employee_b = Employee(
                name="Reminder B Exec",
                email="reminder-b@example.test",
                username="reminder-b",
                role="SALES_EXECUTIVE",
                status="ACTIVE",
                user_id=self.tenant_b_user_id,
                tenant_id="tnt_b",
            )
            db.add_all([employee_a, employee_b])
            db.flush()

            soon = (datetime.now() + timedelta(minutes=30)).strftime("%H:%M")
            followup_a = Followup(
                lead_id=self.lead_a_id,
                assigned_to=employee_a.id,
                followup_date=date.today(),
                followup_time=soon,
                status="Pending",
                tenant_id="tnt_a",
            )
            followup_b = Followup(
                lead_id=self.lead_b_id,
                assigned_to=employee_b.id,
                followup_date=date.today(),
                followup_time=soon,
                status="Pending",
                tenant_id="tnt_b",
            )
            db.add_all([followup_a, followup_b])
            db.commit()

            triggered = check_and_trigger_followup_reminders(db)
            self.assertEqual(triggered, 2)

            notifications = db.query(Notification).filter(
                Notification.notification_type == "FOLLOWUP"
            ).all()
            self.assertEqual(len(notifications), 2)
            self.assertEqual(
                {notification.tenant_id for notification in notifications},
                {"tnt_a", "tnt_b"},
            )
            self.assertEqual(
                {(n.user_id, n.tenant_id) for n in notifications},
                {
                    (self.tenant_a_user_id, "tnt_a"),
                    (self.tenant_b_user_id, "tnt_b"),
                },
            )
        finally:
            db.close()

    def test_auto_assignment_job_uses_each_tenants_employees(self):
        db = self.Session()
        try:
            employee_a = Employee(
                name="Assignment A Exec",
                email="assignment-a@example.test",
                username="assignment-a",
                role="SALES_EXECUTIVE",
                status="ACTIVE",
                tenant_id="tnt_a",
            )
            employee_b = Employee(
                name="Assignment B Exec",
                email="assignment-b@example.test",
                username="assignment-b",
                role="SALES_EXECUTIVE",
                status="ACTIVE",
                tenant_id="tnt_b",
            )
            db.add_all([employee_a, employee_b])
            db.flush()

            db.add_all(
                [
                    AutoAssignConfig(
                        enabled=True,
                        waiting_time_minutes=0,
                        assignment_method="LEAST_ASSIGNED",
                        eligible_roles="SALES_EXECUTIVE,SALES_MANAGER",
                        working_hours_enabled=False,
                        tenant_id="tnt_a",
                    ),
                    AutoAssignConfig(
                        enabled=True,
                        waiting_time_minutes=0,
                        assignment_method="LEAST_ASSIGNED",
                        eligible_roles="SALES_EXECUTIVE,SALES_MANAGER",
                        working_hours_enabled=False,
                        tenant_id="tnt_b",
                    ),
                ]
            )

            old = datetime.utcnow() - timedelta(hours=2)
            lead_a = Lead(
                name="Unassigned A lead",
                phone="9100000101",
                status="NEW",
                created_at=old,
                tenant_id="tnt_a",
            )
            lead_b = Lead(
                name="Unassigned B lead",
                phone="9100000102",
                status="NEW",
                created_at=old,
                tenant_id="tnt_b",
            )
            db.add_all([lead_a, lead_b])
            db.commit()

            auto_assign_pending_leads(db)

            rows = {
                lead.name: lead
                for lead in db.query(Lead)
                .filter(Lead.name.in_(["Unassigned A lead", "Unassigned B lead"]))
                .all()
            }
            self.assertEqual(rows["Unassigned A lead"].assigned_to, employee_a.id)
            self.assertEqual(rows["Unassigned B lead"].assigned_to, employee_b.id)
        finally:
            db.close()

    # ------------------------------------------------------------------
    # Cross-tenant IDOR matrix
    # ------------------------------------------------------------------
    def test_customer_reads_and_deletes_are_tenant_scoped(self):
        db = self.Session()
        try:
            customer_a = Customer(
                company_name="Tenant A customer",
                contact_name="A Contact",
                phone="9110000001",
                tenant_id="tnt_a",
            )
            customer_b = Customer(
                company_name="Tenant B customer",
                contact_name="B Contact",
                phone="9110000002",
                tenant_id="tnt_b",
            )
            db.add_all([customer_a, customer_b])
            db.commit()
            db.refresh(customer_b)
            customer_b_id = customer_b.id
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")
        listing = self.client.get("/api/customers", headers=headers_a)
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual(
            {row["company_name"] for row in listing.json()},
            {"Tenant A customer"},
        )

        detail = self.client.get(
            f"/api/customers/{customer_b_id}", headers=headers_a
        )
        self.assertEqual(detail.status_code, 404, detail.text)

        deleted = self.client.delete(
            f"/api/customers/{customer_b_id}", headers=headers_a
        )
        self.assertEqual(deleted.status_code, 404, deleted.text)

        db = self.Session()
        try:
            self.assertIsNotNone(db.query(Customer).filter(
                Customer.id == customer_b_id
            ).first())
        finally:
            db.close()

    def test_followup_detail_is_404_across_tenants(self):
        db = self.Session()
        try:
            employee_a = Employee(
                name="Followup A Owner",
                email="followup-a@example.test",
                username="followup-a",
                role="SALES_EXECUTIVE",
                status="ACTIVE",
                tenant_id="tnt_a",
            )
            employee_b = Employee(
                name="Followup B Owner",
                email="followup-b@example.test",
                username="followup-b",
                role="SALES_EXECUTIVE",
                status="ACTIVE",
                tenant_id="tnt_b",
            )
            db.add_all([employee_a, employee_b])
            db.flush()

            followup_a = Followup(
                lead_id=self.lead_a_id,
                assigned_to=employee_a.id,
                followup_date=date.today(),
                followup_time="10:00",
                status="Pending",
                tenant_id="tnt_a",
            )
            followup_b = Followup(
                lead_id=self.lead_b_id,
                assigned_to=employee_b.id,
                followup_date=date.today(),
                followup_time="10:00",
                status="Pending",
                tenant_id="tnt_b",
            )
            db.add_all([followup_a, followup_b])
            db.commit()
            db.refresh(followup_b)
            followup_b_id = followup_b.id
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")
        response = self.client.get(
            f"/api/followups/{followup_b_id}", headers=headers_a
        )
        self.assertEqual(response.status_code, 404, response.text)

        update = self.client.put(
            f"/api/followups/{followup_b_id}",
            json={"status": "Completed"},
            headers=headers_a,
        )
        self.assertEqual(update.status_code, 404, update.text)

    def test_notifications_cannot_be_read_across_tenants(self):
        db = self.Session()
        try:
            notification_a = Notification(
                user_id=self.tenant_a_user_id,
                title="Tenant A notification",
                message="A only",
                notification_type="GENERAL",
                is_read=False,
                tenant_id="tnt_a",
            )
            notification_b = Notification(
                user_id=self.tenant_b_user_id,
                title="Tenant B notification",
                message="B only",
                notification_type="GENERAL",
                is_read=False,
                tenant_id="tnt_b",
            )
            db.add_all([notification_a, notification_b])
            db.commit()
            db.refresh(notification_a)
            db.refresh(notification_b)
            notification_a_id = notification_a.id
            notification_b_id = notification_b.id
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")
        listing = self.client.get("/api/notifications", headers=headers_a)
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual(
            {row["title"] for row in listing.json()},
            {"Tenant A notification"},
        )

        cross_read = self.client.put(
            f"/api/notifications/{notification_b_id}/read", headers=headers_a
        )
        self.assertEqual(cross_read.status_code, 404, cross_read.text)

        own_read = self.client.put(
            f"/api/notifications/{notification_a_id}/read", headers=headers_a
        )
        self.assertEqual(own_read.status_code, 200, own_read.text)

        cross_delete = self.client.delete(
            f"/api/notifications/{notification_b_id}", headers=headers_a
        )
        self.assertEqual(cross_delete.status_code, 404, cross_delete.text)

        db = self.Session()
        try:
            self.assertFalse(
                db.query(Notification)
                .filter(Notification.id == notification_b_id)
                .one()
                .is_read
            )
        finally:
            db.close()

    def test_employee_reads_and_updates_are_tenant_scoped(self):
        db = self.Session()
        try:
            employee_a = Employee(
                name="Tenant A employee",
                email="employee-a@example.com",
                username="employee-a",
                role="SALES_EXECUTIVE",
                status="ACTIVE",
                tenant_id="tnt_a",
            )
            employee_b = Employee(
                name="Tenant B employee",
                email="employee-b@example.com",
                username="employee-b",
                role="SALES_EXECUTIVE",
                status="ACTIVE",
                tenant_id="tnt_b",
            )
            db.add_all([employee_a, employee_b])
            db.commit()
            db.refresh(employee_a)
            db.refresh(employee_b)
            employee_a_id = employee_a.id
            employee_b_id = employee_b.id
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")
        listing = self.client.get("/api/employees", headers=headers_a)
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual(
            {row["name"] for row in listing.json()},
            {"Tenant A employee"},
        )

        cross_update = self.client.put(
            f"/api/employees/{employee_b_id}",
            json={"name": "Hijacked employee"},
            headers=headers_a,
        )
        self.assertEqual(cross_update.status_code, 404, cross_update.text)

        own_update = self.client.put(
            f"/api/employees/{employee_a_id}",
            json={"name": "Renamed A employee"},
            headers=headers_a,
        )
        self.assertEqual(own_update.status_code, 200, own_update.text)

        cross_delete = self.client.delete(
            f"/api/employees/{employee_b_id}", headers=headers_a
        )
        self.assertEqual(cross_delete.status_code, 404, cross_delete.text)

        db = self.Session()
        try:
            survivor = db.query(Employee).filter(
                Employee.id == employee_b_id
            ).one()
            self.assertEqual(survivor.name, "Tenant B employee")
            self.assertEqual(survivor.status, "ACTIVE")
        finally:
            db.close()

    def test_export_stats_are_tenant_scoped(self):
        db = self.Session()
        try:
            db.add_all(
                [
                    CallLog(
                        provider="MOBILE_SIM",
                        provider_call_id="TENANT_A_CALL",
                        from_number="9120000001",
                        to_number="9120000002",
                        call_status="COMPLETED",
                        call_direction="OUTBOUND",
                        tenant_id="tnt_a",
                    ),
                    CallLog(
                        provider="MOBILE_SIM",
                        provider_call_id="TENANT_B_CALL",
                        from_number="9120000003",
                        to_number="9120000004",
                        call_status="COMPLETED",
                        call_direction="OUTBOUND",
                        tenant_id="tnt_b",
                    ),
                ]
            )
            db.commit()
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")
        response = self.client.get(
            "/api/reports/export/stats", headers=headers_a
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json(),
            {
                "matching_leads": 1,
                "matching_calls": 1,
                "total_database_leads": 1,
                "total_database_calls": 1,
            },
        )

    def test_user_administration_cannot_touch_another_tenant(self):
        headers_a = self.login("tenant-a-admin")

        cross_update = self.client.put(
            f"/api/users/{self.tenant_b_user_id}",
            json={},
            headers=headers_a,
        )
        self.assertEqual(cross_update.status_code, 404, cross_update.text)

        cross_reset = self.client.post(
            f"/api/users/{self.tenant_b_user_id}/reset-password",
            json={"new_password": "Hijacked!2026#"},
            headers=headers_a,
        )
        self.assertEqual(cross_reset.status_code, 404, cross_reset.text)

        cross_delete = self.client.delete(
            f"/api/users/{self.tenant_b_user_id}", headers=headers_a
        )
        self.assertEqual(cross_delete.status_code, 404, cross_delete.text)

        cross_toggle = self.client.post(
            f"/api/users/{self.tenant_b_user_id}/toggle-status", headers=headers_a
        )
        self.assertEqual(cross_toggle.status_code, 404, cross_toggle.text)

        cross_reassign = self.client.post(
            f"/api/users/{self.tenant_b_user_id}/reassign-reports",
            headers=headers_a,
            json={"new_manager_id": self.tenant_a_user_id},
        )
        self.assertEqual(cross_reassign.status_code, 404, cross_reassign.text)

        listing = self.client.get("/api/users", headers=headers_a)
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual(
            {row["username"] for row in listing.json()},
            {"tenant-a-admin"},
        )

        db = self.Session()
        try:
            survivor = db.query(User).filter(
                User.id == self.tenant_b_user_id
            ).one()
            self.assertTrue(survivor.is_active)
        finally:
            db.close()

    def test_roles_and_office_sim_are_scoped(self):
        db = self.Session()
        try:
            role_a = Role(
                name="PHASE3_ROLE_A",
                display_name="Phase3 Role A",
                tenant_id="tnt_a",
            )
            role_b = Role(
                name="PHASE3_ROLE_B",
                display_name="Phase3 Role B",
                tenant_id="tnt_b",
            )
            employee_a = Employee(
                user_id=self.tenant_a_user_id,
                name="Office SIM Alpha",
                email="office-sim-alpha@acme.com",
                username="office-sim-alpha",
                role="SALES_EXECUTIVE",
                department="SALES",
                status="ACTIVE",
                tenant_id="tnt_a",
            )
            employee_b = Employee(
                user_id=self.tenant_b_user_id,
                name="Office SIM Beta",
                email="office-sim-beta@acme.com",
                username="office-sim-beta",
                role="SALES_EXECUTIVE",
                department="SALES",
                status="ACTIVE",
                tenant_id="tnt_b",
            )
            db.add_all([role_a, role_b, employee_a, employee_b])
            db.flush()

            mapping_a = OfficeSimMapping(
                employee_id=employee_a.id,
                phone_number="9180000001",
                sim_fingerprint="phase3-office-sim-a",
                status="VERIFIED",
                tenant_id="tnt_a",
            )
            mapping_b = OfficeSimMapping(
                employee_id=employee_b.id,
                phone_number="9180000002",
                sim_fingerprint="phase3-office-sim-b",
                status="VERIFIED",
                tenant_id="tnt_b",
            )
            db.add_all([mapping_a, mapping_b])
            db.commit()
            db.refresh(role_b)
            db.refresh(mapping_b)
            role_b_id = role_b.id
            mapping_b_id = mapping_b.id
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")

        roles = self.client.get("/api/roles", headers=headers_a)
        self.assertEqual(roles.status_code, 200, roles.text)
        role_names = {row["name"] for row in roles.json()}
        self.assertIn("PHASE3_ROLE_A", role_names)
        self.assertNotIn("PHASE3_ROLE_B", role_names)

        role_detail = self.client.get(f"/api/roles/{role_b_id}", headers=headers_a)
        self.assertEqual(role_detail.status_code, 404, role_detail.text)

        role_update = self.client.put(
            f"/api/roles/{role_b_id}",
            json={"display_name": "Hijacked role"},
            headers=headers_a,
        )
        self.assertEqual(role_update.status_code, 404, role_update.text)

        role_delete = self.client.delete(
            f"/api/roles/{role_b_id}", headers=headers_a
        )
        self.assertEqual(role_delete.status_code, 404, role_delete.text)

        office_sim = self.client.get("/api/office-sim", headers=headers_a)
        self.assertEqual(office_sim.status_code, 200, office_sim.text)
        self.assertTrue(office_sim.json()["configured"])
        self.assertEqual(office_sim.json()["phone_number"], "9180000001")

        db = self.Session()
        try:
            self.assertEqual(
                db.query(Role).filter(Role.id == role_b_id).one().display_name,
                "Phase3 Role B",
            )
            self.assertEqual(
                db.query(OfficeSimMapping)
                .filter(OfficeSimMapping.id == mapping_b_id)
                .one()
                .phone_number,
                "9180000002",
            )
        finally:
            db.close()

    def test_team_insights_and_admin_endpoints_are_scoped(self):
        db = self.Session()
        try:
            employee_a = Employee(
                user_id=self.tenant_a_user_id,
                name="Insights Alpha",
                email="insights-alpha@acme.com",
                username="insights-alpha",
                role="SALES_EXECUTIVE",
                department="SALES",
                status="ACTIVE",
                tenant_id="tnt_a",
            )
            employee_b = Employee(
                user_id=self.tenant_b_user_id,
                name="Insights Beta",
                email="insights-beta@acme.com",
                username="insights-beta",
                role="SALES_EXECUTIVE",
                department="SALES",
                status="ACTIVE",
                tenant_id="tnt_b",
            )
            db.add_all([employee_a, employee_b])
            db.commit()
            db.refresh(employee_b)
            employee_b_id = employee_b.id
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")

        dashboard = self.client.get(
            "/api/team-insights/dashboard?preset=LAST_7_DAYS", headers=headers_a
        )
        self.assertEqual(dashboard.status_code, 200, dashboard.text)
        body = dashboard.json()
        self.assertEqual(
            {row["name"] for row in body["filter_options"]["employees"]},
            {"Insights Alpha"},
        )
        self.assertEqual(
            {row["name"] for row in body["employees"]},
            {"Insights Alpha"},
        )

        foreign_employee = self.client.get(
            "/api/team-insights/dashboard"
            f"?preset=LAST_7_DAYS&employee_id={employee_b_id}",
            headers=headers_a,
        )
        self.assertEqual(
            foreign_employee.status_code, 400, foreign_employee.text
        )

        admin_employees = self.client.get(
            "/api/admin/employees?department=SALES", headers=headers_a
        )
        self.assertEqual(admin_employees.status_code, 200, admin_employees.text)
        self.assertEqual(
            {row["name"] for row in admin_employees.json()["items"]},
            {"Insights Alpha"},
        )

        for path in ("/api/admin/overview", "/api/admin/reports"):
            response = self.client.get(path, headers=headers_a)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertNotIn("Insights Beta", response.text)

        foreign_team = self.client.post(
            "/api/admin/teams",
            headers=headers_a,
            json={
                "name": "Beta Team",
                "department": "SALES",
                "manager_id": employee_b_id,
            },
        )
        self.assertEqual(foreign_team.status_code, 400, foreign_team.text)
        self.assertIn("manager", foreign_team.text.lower())

        admin_teams = self.client.get("/api/admin/teams", headers=headers_a)
        self.assertEqual(admin_teams.status_code, 200, admin_teams.text)
        self.assertNotIn("Beta Team", admin_teams.text)

    def test_finance_invoices_and_csv_export_are_scoped(self):
        db = self.Session()
        try:
            invoice_a = Quotation(
                doc_type="invoice",
                doc_number="PHASE3-INV-A",
                status="issued",
                payment_status="unpaid",
                customer_name="Invoice Alpha",
                company_name="Alpha customer",
                subtotal=100.0,
                grand_total=118.0,
                tax_total=18.0,
                issue_date=datetime.utcnow(),
                tenant_id="tnt_a",
            )
            invoice_b = Quotation(
                doc_type="invoice",
                doc_number="PHASE3-INV-B",
                status="issued",
                payment_status="unpaid",
                customer_name="Invoice Beta",
                company_name="Beta customer",
                subtotal=200.0,
                grand_total=236.0,
                tax_total=36.0,
                issue_date=datetime.utcnow(),
                tenant_id="tnt_b",
            )
            db.add_all([invoice_a, invoice_b])
            db.commit()
            db.refresh(invoice_b)
            invoice_b_id = invoice_b.id
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")

        invoices = self.client.get("/api/finance/invoices", headers=headers_a)
        self.assertEqual(invoices.status_code, 200, invoices.text)
        self.assertEqual(
            {row["invoice_number"] for row in invoices.json()["items"]},
            {"PHASE3-INV-A"},
        )

        detail = self.client.get(
            f"/api/finance/invoices/{invoice_b_id}", headers=headers_a
        )
        self.assertEqual(detail.status_code, 404, detail.text)

        csv_export = self.client.get(
            "/api/finance/reports/export-csv?type=gst", headers=headers_a
        )
        self.assertEqual(csv_export.status_code, 200, csv_export.text)
        self.assertIn("PHASE3-INV-A", csv_export.text)
        self.assertIn("Invoice Alpha", csv_export.text)
        self.assertNotIn("PHASE3-INV-B", csv_export.text)
        self.assertNotIn("Invoice Beta", csv_export.text)

    def test_cross_tenant_finance_and_ivr_references_are_rejected(self):
        db = self.Session()
        try:
            customer_a = Customer(
                company_name="Link Alpha",
                contact_name="Alpha Contact",
                phone="9111000001",
                tenant_id="tnt_a",
            )
            customer_b = Customer(
                company_name="Link Beta",
                contact_name="Beta Contact",
                phone="9111000002",
                tenant_id="tnt_b",
            )
            invoice_a = Quotation(
                doc_type="invoice",
                doc_number="PHASE3-LINK-INV-A",
                status="issued",
                payment_status="unpaid",
                customer_name="Link Alpha",
                company_name="Link Alpha",
                subtotal=100.0,
                grand_total=118.0,
                tax_total=18.0,
                issue_date=datetime.utcnow(),
                tenant_id="tnt_a",
            )
            invoice_b = Quotation(
                doc_type="invoice",
                doc_number="PHASE3-LINK-INV-B",
                status="issued",
                payment_status="unpaid",
                customer_name="Link Beta",
                company_name="Link Beta",
                subtotal=200.0,
                grand_total=236.0,
                tax_total=36.0,
                issue_date=datetime.utcnow(),
                tenant_id="tnt_b",
            )
            db.add_all([customer_a, customer_b, invoice_a, invoice_b])
            db.flush()

            payment_b = Payment(
                payment_number="PHASE3-PAY-B",
                customer_id=customer_b.id,
                invoice_id=invoice_b.id,
                amount=236.0,
                payment_method="BANK_TRANSFER",
                payment_type="MANUAL",
                status="PAID",
                payment_date=datetime.utcnow(),
                notes="Tenant B payment",
                tenant_id="tnt_b",
            )
            db.add(payment_b)
            db.flush()
            refund_b = RefundRequest(
                refund_number="PHASE3-REF-B",
                customer_id=customer_b.id,
                payment_id=payment_b.id,
                invoice_id=invoice_b.id,
                amount=10.0,
                reason="Tenant B refund",
                status="REQUESTED",
                tenant_id="tnt_b",
            )
            db.add(refund_b)
            db.commit()
            db.refresh(customer_a)
            db.refresh(invoice_a)
            db.refresh(invoice_b)
            db.refresh(payment_b)
            db.refresh(refund_b)
            customer_a_id = customer_a.id
            customer_b_id = customer_b.id
            invoice_a_id = invoice_a.id
            invoice_b_id = invoice_b.id
            payment_b_id = payment_b.id
            refund_b_id = refund_b.id
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")

        foreign_customer = self.client.post(
            "/api/finance/payments/manual",
            headers=headers_a,
            json={
                "customer_id": customer_b_id,
                "amount": 118.0,
                "notes": "phase3-foreign-customer",
            },
        )
        self.assertEqual(foreign_customer.status_code, 400, foreign_customer.text)
        self.assertIn("Customer not found", foreign_customer.text)

        foreign_invoice = self.client.post(
            "/api/finance/payments/manual",
            headers=headers_a,
            json={
                "customer_id": customer_a_id,
                "invoice_id": invoice_b_id,
                "amount": 118.0,
                "notes": "phase3-foreign-invoice",
            },
        )
        self.assertEqual(foreign_invoice.status_code, 400, foreign_invoice.text)
        self.assertIn("Invoice not found", foreign_invoice.text)

        foreign_lead = self.client.post(
            "/api/finance/payments/manual",
            headers=headers_a,
            json={
                "customer_id": customer_a_id,
                "invoice_id": invoice_a_id,
                "lead_id": self.lead_b_id,
                "amount": 118.0,
                "notes": "phase3-foreign-lead",
            },
        )
        self.assertEqual(foreign_lead.status_code, 400, foreign_lead.text)
        self.assertIn("Lead not found", foreign_lead.text)

        foreign_razorpay_invoice = self.client.post(
            "/api/finance/payments/razorpay/verify",
            headers=headers_a,
            json={
                "customer_id": customer_a_id,
                "invoice_id": invoice_b_id,
                "amount": 118.0,
                "razorpay_payment_id": "pay_phase3_foreign",
            },
        )
        self.assertEqual(
            foreign_razorpay_invoice.status_code,
            400,
            foreign_razorpay_invoice.text,
        )
        self.assertIn("Invoice not found", foreign_razorpay_invoice.text)

        foreign_refund_payment = self.client.post(
            "/api/finance/refunds",
            headers=headers_a,
            json={
                "customer_id": customer_a_id,
                "payment_id": payment_b_id,
                "amount": 10.0,
                "reason": "phase3-foreign-refund",
            },
        )
        self.assertEqual(
            foreign_refund_payment.status_code,
            400,
            foreign_refund_payment.text,
        )
        self.assertIn("Payment not found", foreign_refund_payment.text)

        foreign_refund_update = self.client.put(
            f"/api/finance/refunds/{refund_b_id}/status",
            headers=headers_a,
            json={"status": "APPROVED"},
        )
        self.assertEqual(
            foreign_refund_update.status_code,
            404,
            foreign_refund_update.text,
        )
        self.assertIn("Refund request not found", foreign_refund_update.text)

        foreign_ivr_call = self.client.post(
            "/api/ivr/call",
            headers=headers_a,
            json={
                "lead_id": self.lead_b_id,
                "customer_phone": "9100000002",
            },
        )
        self.assertEqual(foreign_ivr_call.status_code, 404, foreign_ivr_call.text)

        foreign_manual_call = self.client.post(
            "/api/ivr/manual-call",
            headers=headers_a,
            json={
                "lead_id": self.lead_b_id,
                "customer_phone": "9100000002",
                "call_status": "COMPLETED",
            },
        )
        self.assertEqual(
            foreign_manual_call.status_code, 404, foreign_manual_call.text
        )

        db = self.Session()
        try:
            self.assertEqual(
                {pay.payment_number for pay in db.query(Payment).all()},
                {"PHASE3-PAY-B"},
            )
            self.assertEqual(
                {ref.refund_number for ref in db.query(RefundRequest).all()},
                {"PHASE3-REF-B"},
            )
            self.assertEqual(db.query(CallLog).count(), 0)
        finally:
            db.close()

        own_payment = self.client.post(
            "/api/finance/payments/manual",
            headers=headers_a,
            json={
                "customer_id": customer_a_id,
                "invoice_id": invoice_a_id,
                "lead_id": self.lead_a_id,
                "amount": 118.0,
                "notes": "phase3-own-payment",
            },
        )
        self.assertEqual(own_payment.status_code, 200, own_payment.text)
        own_payment_id = own_payment.json()["payment_id"]

        own_refund = self.client.post(
            "/api/finance/refunds",
            headers=headers_a,
            json={
                "customer_id": customer_a_id,
                "payment_id": own_payment_id,
                "invoice_id": invoice_a_id,
                "amount": 10.0,
                "reason": "phase3-own-refund",
            },
        )
        self.assertEqual(own_refund.status_code, 200, own_refund.text)

        db = self.Session()
        set_session_tenant(db, "tnt_a")
        try:
            payment = db.query(Payment).filter(
                Payment.id == own_payment_id
            ).one()
            self.assertEqual(payment.tenant_id, "tnt_a")
            self.assertEqual(payment.customer_id, customer_a_id)
            self.assertEqual(payment.invoice_id, invoice_a_id)
            self.assertEqual(payment.lead_id, self.lead_a_id)

            refund = db.query(RefundRequest).filter(
                RefundRequest.refund_number == own_refund.json()["refund_number"]
            ).one()
            self.assertEqual(refund.tenant_id, "tnt_a")
            self.assertEqual(refund.payment_id, own_payment_id)
        finally:
            db.close()

    def test_subscription_mutations_and_finance_reports_are_scoped(self):
        db = self.Session()
        try:
            customer_a = Customer(
                company_name="Subscribe Alpha",
                contact_name="Alpha Billing",
                phone="9122000001",
                tenant_id="tnt_a",
            )
            customer_b = Customer(
                company_name="Subscribe Beta",
                contact_name="Beta Billing",
                phone="9122000002",
                tenant_id="tnt_b",
            )
            db.add_all([customer_a, customer_b])
            db.flush()

            subscription_a = CustomerSubscription(
                subscription_number="PHASE3-SUB-A",
                customer_id=customer_a.id,
                plan_code="business",
                plan_name="WAHRMS Business",
                billing_cycle="yearly",
                licence_count=1,
                subscription_amount=700.0,
                tax_amount=126.0,
                total_amount=826.0,
                status="ACTIVE",
                start_date=datetime.utcnow(),
                renewal_date=datetime.utcnow() + timedelta(days=90),
                tenant_id="tnt_a",
            )
            subscription_b = CustomerSubscription(
                subscription_number="PHASE3-SUB-B",
                customer_id=customer_b.id,
                plan_code="business",
                plan_name="WAHRMS Business",
                billing_cycle="yearly",
                licence_count=1,
                subscription_amount=700.0,
                tax_amount=126.0,
                total_amount=826.0,
                status="ACTIVE",
                start_date=datetime.utcnow(),
                renewal_date=datetime.utcnow() + timedelta(days=90),
                tenant_id="tnt_b",
            )
            invoice_a = Quotation(
                doc_type="invoice",
                doc_number="PHASE3-SUB-INV-A",
                status="issued",
                payment_status="unpaid",
                customer_name="Subscribe Alpha",
                company_name="Subscribe Alpha",
                subtotal=100.0,
                grand_total=118.0,
                tax_total=18.0,
                issue_date=datetime.utcnow(),
                tenant_id="tnt_a",
            )
            invoice_b = Quotation(
                doc_type="invoice",
                doc_number="PHASE3-SUB-INV-B",
                status="issued",
                payment_status="unpaid",
                customer_name="Subscribe Beta",
                company_name="Subscribe Beta",
                subtotal=200.0,
                grand_total=236.0,
                tax_total=36.0,
                issue_date=datetime.utcnow(),
                tenant_id="tnt_b",
            )
            db.add_all(
                [
                    customer_a,
                    customer_b,
                    subscription_a,
                    subscription_b,
                    invoice_a,
                    invoice_b,
                ]
            )
            db.commit()
            db.refresh(subscription_a)
            db.refresh(subscription_b)
            db.refresh(invoice_b)
            subscription_a_id = subscription_a.id
            subscription_b_id = subscription_b.id
            invoice_b_id = invoice_b.id
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")

        listing = self.client.get(
            "/api/finance/subscriptions", headers=headers_a
        )
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual(
            {row["subscription_number"] for row in listing.json()["items"]},
            {"PHASE3-SUB-A"},
        )

        foreign_upgrade = self.client.post(
            f"/api/finance/subscriptions/{subscription_b_id}/upgrade-downgrade",
            headers=headers_a,
            json={"plan_code": "pro", "licence_count": 5},
        )
        self.assertEqual(foreign_upgrade.status_code, 404, foreign_upgrade.text)

        foreign_addon = self.client.post(
            f"/api/finance/subscriptions/{subscription_b_id}/add-on",
            headers=headers_a,
            json={"name": "Beta addon", "code": "BETA", "amount": 10.0},
        )
        self.assertEqual(foreign_addon.status_code, 404, foreign_addon.text)

        foreign_renew = self.client.post(
            f"/api/finance/subscriptions/{subscription_b_id}/renew",
            headers=headers_a,
            json={"payment_method": "BANK_TRANSFER"},
        )
        self.assertEqual(foreign_renew.status_code, 404, foreign_renew.text)

        foreign_pdf = self.client.get(
            f"/api/finance/invoices/{invoice_b_id}/pdf", headers=headers_a
        )
        self.assertEqual(foreign_pdf.status_code, 404, foreign_pdf.text)

        report = self.client.get(
            "/api/finance/reports?type=gst", headers=headers_a
        )
        self.assertEqual(report.status_code, 200, report.text)
        report_numbers = {
            row["invoice_number"] for row in report.json()["rows"]
        }
        self.assertEqual(report_numbers, {"PHASE3-SUB-INV-A"})
        self.assertNotIn("PHASE3-SUB-INV-B", report.text)

        db = self.Session()
        try:
            unchanged_b = db.query(CustomerSubscription).filter(
                CustomerSubscription.id == subscription_b_id
            ).one()
            self.assertEqual(unchanged_b.plan_code, "business")
            self.assertEqual(unchanged_b.licence_count, 1)
            self.assertEqual(unchanged_b.total_amount, 826.0)
            self.assertEqual(
                db.query(Payment)
                .filter(Payment.customer_id == unchanged_b.customer_id)
                .count(),
                0,
            )
        finally:
            db.close()

        own_upgrade = self.client.post(
            f"/api/finance/subscriptions/{subscription_a_id}/upgrade-downgrade",
            headers=headers_a,
            json={"plan_code": "pro", "licence_count": 2},
        )
        self.assertEqual(own_upgrade.status_code, 200, own_upgrade.text)
        self.assertEqual(own_upgrade.json()["plan_name"], "WAHRMS Pro")

        own_addon = self.client.post(
            f"/api/finance/subscriptions/{subscription_a_id}/add-on",
            headers=headers_a,
            json={"name": "Priority support", "code": "PRIORITY", "amount": 50.0},
        )
        self.assertEqual(own_addon.status_code, 200, own_addon.text)

        own_renew = self.client.post(
            f"/api/finance/subscriptions/{subscription_a_id}/renew",
            headers=headers_a,
            json={"payment_method": "BANK_TRANSFER"},
        )
        self.assertEqual(own_renew.status_code, 200, own_renew.text)

        db = self.Session()
        try:
            self.assertEqual(
                db.query(CustomerSubscription)
                .filter(CustomerSubscription.id == subscription_a_id)
                .one()
                .tenant_id,
                "tnt_a",
            )
            renewal_payment = db.query(Payment).one()
            self.assertEqual(renewal_payment.tenant_id, "tnt_a")
            self.assertEqual(
                renewal_payment.notes,
                "Renewal payment collected for Subscription PHASE3-SUB-A",
            )
        finally:
            db.close()

    def test_sales_reports_reject_foreign_salesperson_ids(self):
        db = self.Session()
        try:
            employee_b = Employee(
                name="Report Beta Exec",
                email="report-beta@example.com",
                username="report-beta",
                role="SALES_EXECUTIVE",
                department="SALES",
                status="ACTIVE",
                tenant_id="tnt_b",
            )
            db.add(employee_b)
            db.commit()
            db.refresh(employee_b)
            employee_b_id = employee_b.id
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")
        for path in (
            "/api/reports/sales-overview",
            "/api/reports/sales-revenue",
        ):
            response = self.client.get(
                path,
                headers=headers_a,
                params={"salesperson_id": employee_b_id},
            )
            self.assertEqual(response.status_code, 403, response.text)
            self.assertNotIn("Report Beta Exec", response.text)

    def test_whatsapp_conversations_are_scoped(self):
        db = self.Session()
        try:
            conversation_a = Conversation(
                phone="9190000001",
                contact_name="WhatsApp Alpha",
                unread_count=2,
                tenant_id="tnt_a",
            )
            conversation_b = Conversation(
                phone="9190000002",
                contact_name="WhatsApp Beta",
                unread_count=3,
                tenant_id="tnt_b",
            )
            db.add_all([conversation_a, conversation_b])
            db.flush()
            db.add_all(
                [
                    WhatsAppMessage(
                        conversation_id=conversation_a.id,
                        direction="INBOUND",
                        message_type="TEXT",
                        body="Message Alpha only",
                        provider_message_id="phase3-wa-alpha",
                        tenant_id="tnt_a",
                    ),
                    WhatsAppMessage(
                        conversation_id=conversation_b.id,
                        direction="INBOUND",
                        message_type="TEXT",
                        body="Message Beta only",
                        provider_message_id="phase3-wa-beta",
                        tenant_id="tnt_b",
                    ),
                ]
            )
            db.commit()
            db.refresh(conversation_b)
            conversation_b_id = conversation_b.id
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")

        listing = self.client.get(
            "/api/whatsapp/conversations", headers=headers_a
        )
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual(
            {row["phone"] for row in listing.json()},
            {"9190000001"},
        )
        self.assertNotIn("Message Beta only", listing.text)

        detail = self.client.get(
            f"/api/whatsapp/conversations/{conversation_b_id}",
            headers=headers_a,
        )
        self.assertEqual(detail.status_code, 404, detail.text)

        mark_read = self.client.put(
            f"/api/whatsapp/conversations/{conversation_b_id}/read",
            headers=headers_a,
        )
        self.assertEqual(mark_read.status_code, 404, mark_read.text)

        archive = self.client.put(
            f"/api/whatsapp/conversations/{conversation_b_id}/archive",
            headers=headers_a,
        )
        self.assertEqual(archive.status_code, 404, archive.text)

        db = self.Session()
        try:
            survivor = db.query(Conversation).filter(
                Conversation.id == conversation_b_id
            ).one()
            self.assertEqual(survivor.unread_count, 3)
            self.assertFalse(survivor.is_archived)
        finally:
            db.close()

    def test_workflow_handoff_details_are_tenant_scoped(self):
        db = self.Session()
        try:
            finance_a = FinanceHandoff(
                lead_id=self.lead_a_id,
                customer_id=1,
                customer_name="Finance A customer",
                final_amount=100.0,
                tenant_id="tnt_a",
            )
            finance_b = FinanceHandoff(
                lead_id=self.lead_b_id,
                customer_id=2,
                customer_name="Finance B customer",
                final_amount=200.0,
                tenant_id="tnt_b",
            )
            support_a = SupportHandoff(
                lead_id=self.lead_a_id,
                customer_id=1,
                customer_name="Support A customer",
                total_deal_amount=100.0,
                tenant_id="tnt_a",
            )
            support_b = SupportHandoff(
                lead_id=self.lead_b_id,
                customer_id=2,
                customer_name="Support B customer",
                total_deal_amount=200.0,
                tenant_id="tnt_b",
            )
            db.add_all([finance_a, finance_b, support_a, support_b])
            db.commit()
            db.refresh(finance_b)
            db.refresh(support_b)
            finance_b_id = finance_b.id
            support_b_id = support_b.id
            finance_b_before = (
                finance_b.status,
                finance_b.payment_status,
                finance_b.finance_verification_status,
            )
            support_b_before = (
                support_b.onboarding_status,
                support_b.assigned_agent_id,
            )
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")
        finance_detail = self.client.get(
            f"/api/workflow/finance/handoffs/{finance_b_id}", headers=headers_a
        )
        self.assertEqual(finance_detail.status_code, 404, finance_detail.text)

        support_detail = self.client.get(
            f"/api/workflow/support/handoffs/{support_b_id}", headers=headers_a
        )
        self.assertEqual(support_detail.status_code, 404, support_detail.text)

        confirm = self.client.post(
            f"/api/workflow/finance/handoffs/{finance_b_id}/confirm-payment",
            headers=headers_a,
            json={"paid_amount": 200.0, "payment_mode": "Bank Transfer"},
        )
        self.assertEqual(confirm.status_code, 404, confirm.text)

        clarification = self.client.post(
            f"/api/workflow/finance/handoffs/{finance_b_id}/request-clarification",
            headers=headers_a,
            json={"reason": "cross-tenant clarification"},
        )
        self.assertEqual(clarification.status_code, 400, clarification.text)

        rejection = self.client.post(
            f"/api/workflow/finance/handoffs/{finance_b_id}/reject-payment",
            headers=headers_a,
            json={"reason": "cross-tenant rejection"},
        )
        self.assertEqual(rejection.status_code, 400, rejection.text)

        proof = self.client.post(
            f"/api/workflow/finance/handoffs/{finance_b_id}/payment-proof",
            headers=headers_a,
            files={
                "file": (
                    "proof.pdf",
                    b"%PDF-1.4 cross-tenant proof",
                    "application/pdf",
                )
            },
        )
        self.assertEqual(proof.status_code, 404, proof.text)

        invoice = self.client.get(
            f"/api/workflow/finance/handoffs/{finance_b_id}/download-invoice",
            headers=headers_a,
        )
        self.assertEqual(invoice.status_code, 404, invoice.text)

        support_status = self.client.put(
            f"/api/workflow/support/handoffs/{support_b_id}/status",
            headers=headers_a,
            json={"support_status": "ACTIVE"},
        )
        self.assertEqual(support_status.status_code, 404, support_status.text)

        support_reassign = self.client.put(
            f"/api/workflow/support/handoffs/{support_b_id}/reassign",
            headers=headers_a,
            json={"support_manager_id": self.tenant_a_user_id},
        )
        self.assertEqual(support_reassign.status_code, 400, support_reassign.text)

        db = self.Session()
        try:
            finance_after = (
                db.query(FinanceHandoff)
                .filter(FinanceHandoff.id == finance_b_id)
                .one()
            )
            support_after = (
                db.query(SupportHandoff)
                .filter(SupportHandoff.id == support_b_id)
                .one()
            )
            self.assertEqual(
                (
                    finance_after.status,
                    finance_after.payment_status,
                    finance_after.finance_verification_status,
                ),
                finance_b_before,
            )
            self.assertEqual(
                (
                    support_after.onboarding_status,
                    support_after.assigned_agent_id,
                ),
                support_b_before,
            )
        finally:
            db.close()

    def test_support_pocs_interactions_and_leaves_are_scoped(self):
        db = self.Session()
        try:
            employee_a = Employee(
                user_id=self.tenant_a_user_id,
                name="Support A employee",
                email="support-a@example.com",
                username="support-a",
                role="SUPPORT_MANAGER",
                department="SUPPORT",
                status="ACTIVE",
                tenant_id="tnt_a",
            )
            employee_b = Employee(
                name="Support B employee",
                email="support-b@example.com",
                username="support-b",
                role="SUPPORT_MANAGER",
                department="SUPPORT",
                status="ACTIVE",
                tenant_id="tnt_b",
            )
            db.add_all([employee_a, employee_b])
            db.flush()

            customer_b = Customer(
                company_name="Support B customer",
                contact_name="Support B contact",
                phone="9200000002",
                converted_from_lead=self.lead_b_id,
                tenant_id="tnt_b",
            )
            db.add(customer_b)
            db.flush()

            poc_b = CustomerPOC(
                lead_id=self.lead_b_id,
                customer_id=customer_b.id,
                name="Support B POC",
                mobile="9200000011",
                notes="Beta secret POC",
                tenant_id="tnt_b",
            )
            db.add(poc_b)
            db.flush()

            interaction_b = SupportInteraction(
                customer_id=customer_b.id,
                lead_id=self.lead_b_id,
                customer_poc_id=poc_b.id,
                interaction_type="MANUAL",
                discussion="Beta private interaction",
                handling_employee_id=employee_b.id,
                created_by_employee_id=employee_b.id,
                tenant_id="tnt_b",
            )
            leave_b = EmployeeLeave(
                employee_id=employee_b.id,
                leave_type="CASUAL",
                start_date=date.today(),
                end_date=date.today() + timedelta(days=2),
                status="PENDING",
                reason="Beta private leave",
                tenant_id="tnt_b",
            )
            coverage_b = SupportCoverageAssignment(
                customer_id=customer_b.id,
                lead_id=self.lead_b_id,
                original_employee_id=employee_b.id,
                backup_employee_id=employee_b.id,
                start_date=date.today(),
                end_date=date.today() + timedelta(days=2),
                status="ACTIVE",
                tenant_id="tnt_b",
            )
            db.add_all([interaction_b, leave_b, coverage_b])
            db.commit()
            db.refresh(employee_b)
            db.refresh(customer_b)
            db.refresh(poc_b)
            db.refresh(interaction_b)
            db.refresh(leave_b)
            db.refresh(coverage_b)
            employee_b_id = employee_b.id
            customer_b_id = customer_b.id
            poc_b_id = poc_b.id
            interaction_b_id = interaction_b.id
            leave_b_id = leave_b.id
            coverage_b_id = coverage_b.id
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")

        for path in (
            f"/api/support/customers/{self.lead_b_id}/history",
            f"/api/support/customers/{self.lead_b_id}/pocs",
            f"/api/support/interactions/{interaction_b_id}",
            f"/api/support/leaves/{leave_b_id}",
            f"/api/support/leaves/{leave_b_id}/customers",
        ):
            response = self.client.get(path, headers=headers_a)
            self.assertEqual(response.status_code, 404, f"{path}: {response.text}")

        foreign_customer = self.client.get(
            f"/api/support/customers/{self.lead_a_id}/pocs"
            f"?customer_id={customer_b_id}",
            headers=headers_a,
        )
        self.assertEqual(foreign_customer.status_code, 404, foreign_customer.text)

        create_poc = self.client.post(
            f"/api/support/customers/{self.lead_b_id}/pocs",
            headers=headers_a,
            json={"name": "Intruder POC", "mobile": "9200000099"},
        )
        self.assertEqual(create_poc.status_code, 404, create_poc.text)

        update_poc = self.client.put(
            f"/api/support/pocs/{poc_b_id}",
            headers=headers_a,
            json={"notes": "Hijacked POC"},
        )
        self.assertEqual(update_poc.status_code, 404, update_poc.text)

        primary_poc = self.client.put(
            f"/api/support/pocs/{poc_b_id}/primary", headers=headers_a
        )
        self.assertEqual(primary_poc.status_code, 404, primary_poc.text)

        create_interaction = self.client.post(
            f"/api/support/customers/{self.lead_b_id}/interactions",
            headers=headers_a,
            json={"discussion": "cross-tenant interaction"},
        )
        self.assertEqual(
            create_interaction.status_code, 404, create_interaction.text
        )

        attachment = self.client.post(
            f"/api/support/interactions/{interaction_b_id}/attachments",
            headers=headers_a,
            files={"file": ("note.txt", b"cross-tenant attachment", "text/plain")},
        )
        self.assertEqual(attachment.status_code, 404, attachment.text)

        for path, payload in (
            (f"/api/support/leaves/{leave_b_id}/approve", None),
            (f"/api/support/leaves/{leave_b_id}/reject", None),
            (f"/api/support/leaves/{leave_b_id}/cancel", None),
            (
                f"/api/support/leaves/{leave_b_id}/coverage",
                {
                    "backup_employee_id": employee_b_id,
                    "all_assigned_customers": True,
                },
            ),
        ):
            response = self.client.post(path, headers=headers_a, json=payload)
            self.assertEqual(response.status_code, 404, f"{path}: {response.text}")

        foreign_leave = self.client.post(
            "/api/support/leaves",
            headers=headers_a,
            json={
                "employee_id": employee_b_id,
                "leave_type": "CASUAL",
                "start_date": date.today().isoformat(),
                "end_date": (date.today() + timedelta(days=1)).isoformat(),
            },
        )
        self.assertEqual(foreign_leave.status_code, 400, foreign_leave.text)
        self.assertIn("support employee", foreign_leave.text.lower())

        restore = self.client.post(
            f"/api/support/coverage/{coverage_b_id}/restore", headers=headers_a
        )
        self.assertEqual(restore.status_code, 404, restore.text)

        leaves_a = self.client.get(
            "/api/support/leaves?include_past=true", headers=headers_a
        )
        self.assertEqual(leaves_a.status_code, 200, leaves_a.text)
        self.assertEqual(leaves_a.json(), [])

        employees_a = self.client.get("/api/support/employees", headers=headers_a)
        self.assertEqual(employees_a.status_code, 200, employees_a.text)
        self.assertEqual(
            {row["employee_name"] for row in employees_a.json()},
            {"Support A employee"},
        )

        db = self.Session()
        set_session_tenant(db, "tnt_b")
        try:
            poc_after = db.query(CustomerPOC).filter(CustomerPOC.id == poc_b_id).one()
            interaction_after = (
                db.query(SupportInteraction)
                .filter(SupportInteraction.id == interaction_b_id)
                .one()
            )
            leave_after = (
                db.query(EmployeeLeave)
                .filter(EmployeeLeave.id == leave_b_id)
                .one()
            )
            self.assertEqual(poc_after.notes, "Beta secret POC")
            self.assertEqual(
                interaction_after.discussion, "Beta private interaction"
            )
            self.assertEqual(leave_after.status, "PENDING")
            self.assertEqual(leave_after.reason, "Beta private leave")
            coverage_after = (
                db.query(SupportCoverageAssignment)
                .filter(SupportCoverageAssignment.id == coverage_b_id)
                .one()
            )
            self.assertEqual(coverage_after.status, "ACTIVE")
            self.assertEqual(
                db.query(CustomerPOC)
                .filter(CustomerPOC.lead_id == self.lead_b_id)
                .count(),
                1,
            )
            self.assertEqual(
                db.query(SupportInteraction)
                .filter(SupportInteraction.customer_id == customer_b_id)
                .count(),
                1,
            )
            self.assertEqual(
                db.query(EmployeeLeave)
                .filter(EmployeeLeave.employee_id == employee_b_id)
                .count(),
                1,
            )
        finally:
            db.close()

        headers_b = self.login("tenant-b-admin")
        leave_b_response = self.client.get(
            f"/api/support/leaves/{leave_b_id}", headers=headers_b
        )
        self.assertEqual(leave_b_response.status_code, 200, leave_b_response.text)
        self.assertEqual(
            leave_b_response.json()["reason"], "Beta private leave"
        )

    def test_activity_and_field_visit_reject_foreign_references(self):
        db = self.Session()
        try:
            employee_a = Employee(
                user_id=self.tenant_a_user_id,
                name="Activity A employee",
                email="activity-a@example.com",
                username="activity-a",
                role="SALES_EXECUTIVE",
                department="SALES",
                status="ACTIVE",
                tenant_id="tnt_a",
            )
            employee_b = Employee(
                name="Activity B employee",
                email="activity-b@example.com",
                username="activity-b",
                role="SALES_EXECUTIVE",
                department="SALES",
                status="ACTIVE",
                tenant_id="tnt_b",
            )
            customer_b = Customer(
                company_name="Activity B customer",
                contact_name="Activity B contact",
                phone="9200000022",
                converted_from_lead=self.lead_b_id,
                tenant_id="tnt_b",
            )
            db.add_all([employee_a, employee_b, customer_b])
            db.commit()
            db.refresh(employee_b)
            db.refresh(customer_b)
            employee_b_id = employee_b.id
            customer_b_id = customer_b.id
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")

        for payload in (
            {"lead_id": self.lead_b_id, "description": "foreign lead activity"},
            {
                "customer_id": customer_b_id,
                "description": "foreign customer activity",
            },
            {
                "employee_id": employee_b_id,
                "description": "foreign employee activity",
            },
        ):
            response = self.client.post(
                "/api/activities", headers=headers_a, json=payload
            )
            self.assertEqual(response.status_code, 404, response.text)

        own_activity = self.client.post(
            "/api/activities",
            headers=headers_a,
            json={"lead_id": self.lead_a_id, "description": "own tenant activity"},
        )
        self.assertEqual(own_activity.status_code, 201, own_activity.text)

        for payload in (
            {"lead_id": self.lead_b_id, "customer_name": "Foreign lead visit"},
            {
                "customer_id": customer_b_id,
                "customer_name": "Foreign customer visit",
            },
        ):
            response = self.client.post(
                "/api/field-visits", headers=headers_a, json=payload
            )
            self.assertEqual(response.status_code, 404, response.text)

        own_visit = self.client.post(
            "/api/field-visits",
            headers=headers_a,
            json={
                "lead_id": self.lead_a_id,
                "customer_name": "Own tenant visit",
                "visit_outcome": "Completed",
            },
        )
        self.assertEqual(own_visit.status_code, 201, own_visit.text)

        foreign_checkin = self.client.post(
            "/api/employee-monitoring/field-visits/check-in",
            headers=headers_a,
            json={
                "lead_id": self.lead_b_id,
                "customer_name": "Foreign check-in",
            },
        )
        self.assertEqual(foreign_checkin.status_code, 404, foreign_checkin.text)

        own_checkin = self.client.post(
            "/api/employee-monitoring/field-visits/check-in",
            headers=headers_a,
            json={
                "lead_id": self.lead_a_id,
                "customer_name": "Own tenant check-in",
            },
        )
        self.assertEqual(own_checkin.status_code, 200, own_checkin.text)

        db = self.Session()
        try:
            self.assertEqual(
                db.query(LeadActivity)
                .filter(LeadActivity.description == "foreign lead activity")
                .count(),
                0,
            )
            self.assertEqual(
                db.query(LeadActivity)
                .filter(LeadActivity.description == "foreign customer activity")
                .count(),
                0,
            )
            self.assertEqual(
                db.query(LeadActivity)
                .filter(LeadActivity.description == "foreign employee activity")
                .count(),
                0,
            )
            self.assertEqual(
                db.query(LeadActivity)
                .filter(LeadActivity.description == "own tenant activity")
                .count(),
                1,
            )
            self.assertEqual(
                db.query(FieldVisit)
                .filter(FieldVisit.customer_name == "Foreign lead visit")
                .count(),
                0,
            )
            self.assertEqual(
                db.query(FieldVisit)
                .filter(FieldVisit.customer_name == "Foreign customer visit")
                .count(),
                0,
            )
            self.assertEqual(
                db.query(FieldVisit)
                .filter(FieldVisit.customer_name == "Foreign check-in")
                .count(),
                0,
            )
            self.assertEqual(
                db.query(FieldVisit)
                .filter(FieldVisit.customer_name == "Own tenant visit")
                .count(),
                1,
            )
            self.assertEqual(
                db.query(FieldVisit)
                .filter(FieldVisit.customer_name == "Own tenant check-in")
                .count(),
                1,
            )
        finally:
            db.close()

    def test_employee_monitoring_rejects_foreign_employee_ids(self):
        db = self.Session()
        try:
            employee_b = Employee(
                name="Monitoring B employee",
                email="monitoring-b@example.com",
                username="monitoring-b",
                role="SALES_EXECUTIVE",
                department="SALES",
                status="ACTIVE",
                tenant_id="tnt_b",
            )
            db.add(employee_b)
            db.commit()
            db.refresh(employee_b)
            employee_b_id = employee_b.id
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")
        for path in (
            f"/api/employee-monitoring/{employee_b_id}",
            f"/api/employee-monitoring/{employee_b_id}/calls",
            f"/api/employee-monitoring/{employee_b_id}/leads",
            f"/api/employee-monitoring/{employee_b_id}/conversions",
            f"/api/employee-monitoring/{employee_b_id}/activities",
            f"/api/employee-monitoring/{employee_b_id}/field-visits",
        ):
            response = self.client.get(path, headers=headers_a)
            self.assertEqual(response.status_code, 404, f"{path}: {response.text}")

    def test_brochure_field_visit_target_and_deletion_request_are_scoped(self):
        db = self.Session()
        try:
            employee_a = Employee(
                name="Matrix A employee",
                email="matrix-a@example.com",
                username="matrix-a",
                role="SALES_EXECUTIVE",
                department="SALES",
                status="ACTIVE",
                tenant_id="tnt_a",
            )
            employee_b = Employee(
                name="Matrix B employee",
                email="matrix-b@example.com",
                username="matrix-b",
                role="SALES_EXECUTIVE",
                department="SALES",
                status="ACTIVE",
                tenant_id="tnt_b",
            )
            db.add_all([employee_a, employee_b])
            db.flush()

            brochure_a = BrochureEnquiry(
                name="Brochure A",
                phone="9130000001",
                dedupe_key="phase3-brochure-a",
                tenant_id="tnt_a",
            )
            brochure_b = BrochureEnquiry(
                name="Brochure B",
                phone="9130000002",
                dedupe_key="phase3-brochure-b",
                tenant_id="tnt_b",
            )
            visit_a = FieldVisit(
                employee_id=employee_a.id,
                customer_name="Visit A",
                status="COMPLETED",
                tenant_id="tnt_a",
            )
            visit_b = FieldVisit(
                employee_id=employee_b.id,
                customer_name="Visit B",
                status="COMPLETED",
                tenant_id="tnt_b",
            )
            target_a = SalesTarget(
                employee_id=employee_a.id,
                target_amount=1000.0,
                period_type="yearly",
                period_year=2026,
                tenant_id="tnt_a",
            )
            target_b = SalesTarget(
                employee_id=employee_b.id,
                target_amount=2000.0,
                period_type="yearly",
                period_year=2026,
                tenant_id="tnt_b",
            )
            deletion_request_b = DeletionRequest(
                entity_type="LEAD",
                entity_id=self.lead_b_id,
                entity_name="Tenant B lead",
                requested_by_user_id=self.tenant_b_user_id,
                status="PENDING",
                tenant_id="tnt_b",
            )
            db.add_all(
                [
                    brochure_a,
                    brochure_b,
                    visit_a,
                    visit_b,
                    target_a,
                    target_b,
                    deletion_request_b,
                ]
            )
            db.commit()
            db.refresh(brochure_b)
            db.refresh(visit_b)
            db.refresh(target_b)
            db.refresh(deletion_request_b)
            brochure_b_id = brochure_b.id
            visit_b_id = visit_b.id
            target_b_id = target_b.id
            deletion_request_b_id = deletion_request_b.id
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")

        brochure_list = self.client.get(
            "/api/brochure-enquiries", headers=headers_a
        )
        self.assertEqual(brochure_list.status_code, 200, brochure_list.text)
        self.assertEqual(
            {row["name"] for row in brochure_list.json()["items"]},
            {"Brochure A"},
        )
        brochure_detail = self.client.get(
            f"/api/brochure-enquiries/{brochure_b_id}", headers=headers_a
        )
        self.assertEqual(brochure_detail.status_code, 404, brochure_detail.text)
        brochure_update = self.client.patch(
            f"/api/brochure-enquiries/{brochure_b_id}",
            json={"notes": "Hijacked"},
            headers=headers_a,
        )
        self.assertEqual(brochure_update.status_code, 404, brochure_update.text)

        visit_detail = self.client.get(
            f"/api/field-visits/{visit_b_id}", headers=headers_a
        )
        self.assertEqual(visit_detail.status_code, 404, visit_detail.text)

        target_update = self.client.put(
            f"/api/sales-targets/{target_b_id}",
            json={"target_amount": 1.0},
            headers=headers_a,
        )
        self.assertEqual(target_update.status_code, 404, target_update.text)
        target_delete = self.client.delete(
            f"/api/sales-targets/{target_b_id}", headers=headers_a
        )
        self.assertEqual(target_delete.status_code, 404, target_delete.text)

        approve = self.client.post(
            f"/api/delete-requests/{deletion_request_b_id}/approve",
            headers=headers_a,
        )
        self.assertEqual(approve.status_code, 404, approve.text)

        reject = self.client.post(
            f"/api/delete-requests/{deletion_request_b_id}/reject",
            headers=headers_a,
            json={"reason": "cross-tenant reject"},
        )
        self.assertEqual(reject.status_code, 404, reject.text)

        db = self.Session()
        try:
            self.assertIsNotNone(
                db.query(SalesTarget).filter(SalesTarget.id == target_b_id).first()
            )
            self.assertEqual(
                db.query(DeletionRequest)
                .filter(DeletionRequest.id == deletion_request_b_id)
                .one()
                .status,
                "PENDING",
            )
            self.assertIsNotNone(
                db.query(Lead).filter(Lead.id == self.lead_b_id).first()
            )
        finally:
            db.close()

    def test_public_doocti_endpoints_are_bound_to_the_legacy_tenant(self):
        db = self.Session()
        try:
            db.add_all(
                [
                    Customer(
                        company_name="DooCTI A customer",
                        contact_name="DooCTI A contact",
                        phone="9140000001",
                        tenant_id="tnt_a",
                    ),
                    Customer(
                        company_name="DooCTI B customer",
                        contact_name="DooCTI B contact",
                        phone="9140000002",
                        tenant_id="tnt_b",
                    ),
                    Customer(
                        company_name="DooCTI CHN customer",
                        contact_name="DooCTI CHN contact",
                        phone="9140000003",
                        tenant_id="tnt_chn",
                    ),
                ]
            )
            db.commit()
        finally:
            db.close()

        contacts = self.client.get("/api/doocti/contacts")
        self.assertEqual(contacts.status_code, 200, contacts.text)
        body = contacts.json()
        self.assertEqual(body["total"], 1)
        self.assertEqual(
            {row["company"] for row in body["items"]},
            {"DooCTI CHN customer"},
        )

        foreign_lookup = self.client.get(
            f"/api/doocti/lead-by-number?number={self.lead_b.phone}"
        )
        self.assertEqual(foreign_lookup.status_code, 200, foreign_lookup.text)
        self.assertNotIn("Tenant B lead", foreign_lookup.text)

        chn_lookup = self.client.get(
            f"/api/doocti/lead-by-number?number={self.lead_chn.phone}"
        )
        self.assertEqual(chn_lookup.status_code, 200, chn_lookup.text)
        self.assertIn("CHN lead", chn_lookup.text)

        created = self.client.get(
            "/api/doocti/lead-by-number?number=9777700123&auto_create=true"
        )
        self.assertEqual(created.status_code, 200, created.text)
        self.assertTrue(created.json()["auto_created"], created.text)

        db = self.Session()
        try:
            auto_lead = (
                db.query(Lead)
                .filter(Lead.phone == "9777700123")
                .one()
            )
            self.assertEqual(auto_lead.tenant_id, settings.LEGACY_TENANT_ID)
        finally:
            db.close()

    def test_public_call_control_and_crm_proxy_are_legacy_bound(self):
        db = self.Session()
        try:
            call_b = CallLog(
                provider="DOOCTI",
                provider_call_id="PHASE3_PUBLIC_B_CALL",
                from_number="9150000001",
                to_number="9150000002",
                call_status="RINGING",
                call_direction="INBOUND",
                tenant_id="tnt_b",
            )
            db.add(call_b)
            db.commit()
            db.refresh(call_b)
            call_b_id = call_b.id
        finally:
            db.close()

        # A public call-control callback cannot hang up another tenant's call.
        response = self.client.post(
            f"/api/doocti/calls/{call_b_id}/disconnect"
        )
        self.assertEqual(response.status_code, 404, response.text)

        # The public webphone proxy creates only legacy/CHN call rows.
        proxied = self.client.post(
            "/crm/call",
            json={
                "phone_number": "9777700456",
                "station": "1001",
                "crm_unique_id": "PHASE3_CRM_PROXY_CALL",
            },
        )
        self.assertEqual(proxied.status_code, 200, proxied.text)
        self.assertEqual(proxied.json()["uid"], "PHASE3_CRM_PROXY_CALL")

        db = self.Session()
        try:
            self.assertEqual(
                db.query(CallLog)
                .filter(CallLog.id == call_b_id)
                .one()
                .call_status,
                "RINGING",
            )
            created = (
                db.query(CallLog)
                .filter(CallLog.provider_call_id == "PHASE3_CRM_PROXY_CALL")
                .one()
            )
            self.assertEqual(created.tenant_id, settings.LEGACY_TENANT_ID)
            self.assertEqual(created.to_number, "9777700456")
        finally:
            db.close()

    def test_authenticated_ivr_call_routes_are_tenant_scoped(self):
        db = self.Session()
        try:
            call_b = CallLog(
                provider="MOBILE_SIM",
                provider_call_id="PHASE3_AUTH_B_CALL",
                from_number="9170000001",
                to_number="9170000002",
                call_status="COMPLETED",
                call_direction="OUTBOUND",
                duration_seconds=30,
                tenant_id="tnt_b",
            )
            db.add(call_b)
            db.commit()
            db.refresh(call_b)
            call_b_id = call_b.id
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")

        # Positive control: tenant B can still read its own call, so the 404s
        # below prove tenant scoping rather than a broken route.
        own_detail = self.client.get(
            f"/api/ivr/calls/{call_b_id}", headers=self.login("tenant-b-admin")
        )
        self.assertEqual(own_detail.status_code, 200, own_detail.text)
        self.assertEqual(own_detail.json()["id"], call_b_id)

        detail = self.client.get(
            f"/api/ivr/calls/{call_b_id}", headers=headers_a
        )
        self.assertEqual(detail.status_code, 404, detail.text)
        self.assertNotIn("9170000001", detail.text)

        recording = self.client.get(
            f"/api/ivr/calls/{call_b_id}/recording", headers=headers_a
        )
        self.assertEqual(recording.status_code, 404, recording.text)

        for path, payload in (
            ("update-status", {"call_status": "FAILED"}),
            ("disconnect", None),
            ("terminate", None),
            ("reject", None),
            ("ai-summary", None),
            ("recording-status", {"status": "UPLOAD_FAILED"}),
        ):
            response = self.client.post(
                f"/api/ivr/calls/{call_b_id}/{path}",
                headers=headers_a,
                json=payload,
            )
            self.assertEqual(
                response.status_code, 404, f"{path}: {response.text}"
            )

        upload = self.client.post(
            f"/api/ivr/calls/{call_b_id}/recording",
            headers=headers_a,
            files={
                "file": (
                    "call.mp3",
                    b"ID3" + b"\x00" * 2048,
                    "audio/mpeg",
                )
            },
        )
        self.assertEqual(upload.status_code, 404, upload.text)

        # Every rejected request left tenant B's row untouched.
        db = self.Session()
        try:
            row = db.get(CallLog, call_b_id)
            self.assertEqual(row.call_status, "COMPLETED")
            self.assertIsNone(row.ai_summary)
            self.assertIsNone(row.recording_status)
            self.assertIsNone(row.recording_url)
            self.assertIsNone(row.ended_at)
        finally:
            db.close()

    def test_csv_exports_never_include_another_tenants_rows(self):
        db = self.Session()
        try:
            db.add_all(
                [
                    CallLog(
                        provider="DOOCTI",
                        provider_call_id="PHASE3_EXPORT_A_CALL",
                        from_number="9160000001",
                        to_number="9160000002",
                        call_status="COMPLETED",
                        call_direction="OUTBOUND",
                        tenant_id="tnt_a",
                    ),
                    CallLog(
                        provider="DOOCTI",
                        provider_call_id="PHASE3_EXPORT_B_CALL",
                        from_number="9160000003",
                        to_number="9160000004",
                        call_status="COMPLETED",
                        call_direction="OUTBOUND",
                        tenant_id="tnt_b",
                    ),
                ]
            )
            db.commit()
        finally:
            db.close()

        headers_a = self.login("tenant-a-admin")

        leads_csv = self.client.get(
            "/api/reports/export/leads?format=csv", headers=headers_a
        )
        self.assertEqual(leads_csv.status_code, 200, leads_csv.text)
        self.assertIn("Tenant A lead", leads_csv.text)
        self.assertNotIn("Tenant B lead", leads_csv.text)
        self.assertNotIn("CHN lead", leads_csv.text)
        self.assertNotIn("Legacy NULL lead", leads_csv.text)

        calls_csv = self.client.get(
            "/api/reports/export/call-logs?format=csv", headers=headers_a
        )
        self.assertEqual(calls_csv.status_code, 200, calls_csv.text)
        self.assertIn("PHASE3_EXPORT_A_CALL", calls_csv.text)
        self.assertNotIn("PHASE3_EXPORT_B_CALL", calls_csv.text)

    def test_public_ivr_webhook_writes_use_the_legacy_tenant(self):
        from integrations.ivr.webhook import handle_incoming_ivr_webhook

        db = self.Session()
        try:
            response = handle_incoming_ivr_webhook(
                db,
                {
                    "uuid": "PHASE3_PUBLIC_IVR_TENANT",
                    "direction": "INBOUND",
                    "from": "9777700001",
                    "to": "09513886363",
                    "call_status": "ANSWERED",
                    "duration": 12,
                },
                {},
            )
            self.assertEqual(response["status"], "success")
            lead = db.query(Lead).filter(Lead.id == response["lead_id"]).one()
            call = db.query(CallLog).filter(CallLog.id == response["call_id"]).one()
        finally:
            db.close()

        self.assertEqual(lead.tenant_id, settings.LEGACY_TENANT_ID)
        self.assertEqual(call.tenant_id, settings.LEGACY_TENANT_ID)

    def test_authenticated_responses_sign_tenant_upload_urls(self):
        from pathlib import Path

        db = self.Session()
        try:
            employee = Employee(
                user_id=self.tenant_a_user_id,
                name="Avatar Employee",
                email="avatar-a@example.com",
                username="avatar-a",
                role="SALES_EXECUTIVE",
                department="SALES",
                status="ACTIVE",
                tenant_id="tnt_a",
            )
            db.add(employee)
            db.commit()
            db.refresh(employee)
            photo_path = f"/uploads/profiles/{employee.id}/avatar.png"
            employee.photo_url = photo_path
            db.commit()
            employee_id = employee.id
        finally:
            db.close()

        previous_upload_dir = settings.UPLOAD_DIR
        with tempfile.TemporaryDirectory() as upload_dir:
            settings.UPLOAD_DIR = upload_dir
            try:
                target = (
                    Path(upload_dir)
                    / "profiles"
                    / str(employee_id)
                    / "avatar.png"
                )
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"\x89PNG\r\n\x1a\navatar")

                headers = self.login("tenant-a-admin")
                response = self.client.get("/api/auth/me", headers=headers)
                self.assertEqual(response.status_code, 200, response.text)
                signed = response.json()["photo_url"]
                self.assertTrue(
                    signed.startswith(f"/api/media/profiles/{employee_id}/"),
                    signed,
                )
                self.assertIn("sig=", signed)

                served = self.client.get(signed)
                self.assertEqual(served.status_code, 200, served.text)
                self.assertEqual(served.content, b"\x89PNG\r\n\x1a\navatar")

                # The signed URL is not a public replacement for the mount:
                # another tenant cannot use it and the original path stays 404.
                self.assertEqual(
                    self.client.get(photo_path).status_code, 404
                )
                headers_b = self.login("tenant-b-admin")
                me_b = self.client.get("/api/auth/me", headers=headers_b)
                self.assertEqual(me_b.status_code, 200, me_b.text)
                self.assertIsNone(me_b.json()["photo_url"])
            finally:
                settings.UPLOAD_DIR = previous_upload_dir

    def test_tenant_upload_write_mode_serves_signed_tenant_files(self):
        from pathlib import Path

        db = self.Session()
        try:
            employee = Employee(
                user_id=self.tenant_a_user_id,
                name="Tenant Storage Employee",
                email="storage-a@example.com",
                username="storage-a",
                role="SALES_EXECUTIVE",
                department="SALES",
                status="ACTIVE",
                tenant_id="tnt_a",
            )
            db.add(employee)
            db.commit()
            db.refresh(employee)
            employee_id = employee.id
        finally:
            db.close()

        previous_upload_dir = settings.UPLOAD_DIR
        previous_write = settings.TENANT_STORAGE_WRITE
        previous_dual = settings.TENANT_STORAGE_DUAL_READ
        with tempfile.TemporaryDirectory() as upload_dir:
            settings.UPLOAD_DIR = upload_dir
            settings.TENANT_STORAGE_WRITE = "tenant"
            settings.TENANT_STORAGE_DUAL_READ = True
            try:
                headers = self.login("tenant-a-admin")
                response = self.client.post(
                    "/api/profile/photo",
                    headers=headers,
                    files={
                        "file": (
                            "avatar.png",
                            b"\x89PNG\r\n\x1a\nstorage-avatar",
                            "image/png",
                        )
                    },
                )
                self.assertEqual(response.status_code, 201, response.text)
                signed = response.json()["photo_url"]
                self.assertTrue(
                    signed.startswith(f"/api/media/profiles/{employee_id}/"),
                    signed,
                )
                self.assertIn("sig=", signed)

                tenant_files = list(
                    (
                        Path(upload_dir)
                        / "tenants"
                        / "tnt_a"
                        / "profiles"
                        / str(employee_id)
                    ).glob("avatar_*.png")
                )
                self.assertEqual(len(tenant_files), 1, tenant_files)
                self.assertFalse(
                    (Path(upload_dir) / "profiles" / str(employee_id)).exists()
                )

                served = self.client.get(signed)
                self.assertEqual(served.status_code, 200, served.text)
                self.assertEqual(
                    served.content, b"\x89PNG\r\n\x1a\nstorage-avatar"
                )
            finally:
                settings.UPLOAD_DIR = previous_upload_dir
                settings.TENANT_STORAGE_WRITE = previous_write
                settings.TENANT_STORAGE_DUAL_READ = previous_dual

    def test_hub_is_tenant_scoped_and_channel_partners_fail_closed(self):
        headers_a = self.login("tenant-a-admin")
        hub = self.client.get("/api/integrations/hub/status", headers=headers_a)
        self.assertEqual(hub.status_code, 200, hub.text)
        entries = {item["integration_type"]: item for item in hub.json()}
        self.assertEqual(set(entries), {"WHATSAPP", "IVR", "WEBSITE"})
        for integration_type, entry in entries.items():
            self.assertEqual(
                entry["status"], "NOT_CONNECTED", integration_type
            )
            self.assertEqual(entry["masked_config"], {}, integration_type)

        channel_partners = self.client.get(
            "/api/channel-partners/partners", headers=headers_a
        )
        self.assertEqual(channel_partners.status_code, 403, channel_partners.text)

        headers_chn = self.login("tenant-chn-admin")
        chn_hub = self.client.get(
            "/api/integrations/hub/status", headers=headers_chn
        )
        self.assertEqual(chn_hub.status_code, 200, chn_hub.text)
        chn_partners = self.client.get(
            "/api/channel-partners/partners", headers=headers_chn
        )
        self.assertEqual(chn_partners.status_code, 200, chn_partners.text)


if __name__ == "__main__":
    unittest.main()
