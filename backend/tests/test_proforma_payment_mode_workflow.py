"""Proforma Payment Mode workflow scenarios A-E.

Isolated in-memory SQLite only. No live CRM record is read or written.

Scenarios:
A. Online Payment Link -> gateway verified -> WON -> Support -> assigned.
B. Bank Transfer -> authorized Finance confirm -> WON -> Support -> assigned.
C. Finance reject -> Sales notification -> clarification -> resubmit -> confirm.
D. Repeated webhook -> one Payment / one Support conversion.
E. Unauthorized Finance confirmation is denied.

Additional guard: reading the Proforma Payment Details modal never creates a
Customer or any other record.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import models  # noqa: E402,F401 - registers every table on Base.metadata
import services.activity_visibility_service  # noqa: E402,F401 - listeners
from config import settings  # noqa: E402
from database import Base, get_db  # noqa: E402
from main import app  # noqa: E402
from models.audit_log import AuditLog  # noqa: E402
from models.customer import Customer  # noqa: E402
from models.employee import Employee  # noqa: E402
from models.finance import Payment  # noqa: E402
from models.lead import Lead, LeadStatusHistory  # noqa: E402
from models.notification import Notification  # noqa: E402
from models.quotation import Quotation  # noqa: E402
from models.user import User  # noqa: E402
from models.workflow import FinanceHandoff, SupportHandoff  # noqa: E402
from services.auth import get_current_user  # noqa: E402


# Test-only credential. The application has no built-in integration key, so the
# suite configures one through the same environment variable production uses.
TEST_INTEGRATION_KEY = "wacrm_test_proforma_integration_key"


class ProformaPaymentModeWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        cls.original_upload_dir = settings.UPLOAD_DIR
        cls.upload_dir = tempfile.mkdtemp(prefix="wa_payment_proof_test_")
        settings.UPLOAD_DIR = cls.upload_dir

    @classmethod
    def tearDownClass(cls):
        settings.UPLOAD_DIR = cls.original_upload_dir
        shutil.rmtree(cls.upload_dir, ignore_errors=True)

    def setUp(self):
        self._previous_integration_key = os.environ.get("CRM_EXTERNAL_API_KEY")
        os.environ["CRM_EXTERNAL_API_KEY"] = TEST_INTEGRATION_KEY
        Base.metadata.drop_all(bind=self.engine)
        Base.metadata.create_all(bind=self.engine)
        self.Session = sessionmaker(
            autocommit=False, autoflush=False, bind=self.engine
        )
        self.db = self.Session()
        self._seed()
        app.dependency_overrides[get_db] = self._override_db
        self.client = TestClient(app)
        self._as(self.admin_user)
        self.integration_headers = {
            "X-API-Key": TEST_INTEGRATION_KEY,
            "Content-Type": "application/json",
        }

    def tearDown(self):
        if self._previous_integration_key is None:
            os.environ.pop("CRM_EXTERNAL_API_KEY", None)
        else:
            os.environ["CRM_EXTERNAL_API_KEY"] = self._previous_integration_key
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)
        self.client.close()
        self.db.close()

    def _override_db(self):
        try:
            yield self.db
        finally:
            pass

    # ------------------------------------------------------------------
    # Fixtures
    # ------------------------------------------------------------------
    def _make_person(
        self,
        username,
        role,
        department,
        manager_user=None,
        manager_emp=None,
    ):
        user = User(
            username=username,
            hashed_password="not-used-in-tests",
            role=role,
            department=department,
            reporting_manager_id=manager_user.id if manager_user else None,
            is_active=True,
        )
        self.db.add(user)
        self.db.flush()

        employee = Employee(
            user_id=user.id,
            manager_id=manager_emp.id if manager_emp else None,
            reporting_manager_id=manager_user.id if manager_user else None,
            department=department,
            name=username.replace("_", " ").title(),
            email=f"{username}@example.test",
            phone="9800000001",
            username=username,
            role=role,
            status="ACTIVE",
        )
        self.db.add(employee)
        self.db.flush()
        return user, employee

    def _seed(self):
        self.admin_user, self.admin_emp = self._make_person(
            "pm_admin", "ADMIN", "ADMINISTRATION"
        )
        self.sales_user, self.sales_emp = self._make_person(
            "pm_sales", "SALES_EXECUTIVE", "SALES"
        )
        self.finance_user, self.finance_emp = self._make_person(
            "pm_finance", "FINANCE", "FINANCE"
        )
        self.support_manager_user, self.support_manager_emp = self._make_person(
            "pm_support_mgr", "SUPPORT_MANAGER", "SUPPORT"
        )
        self.support_exec_user, self.support_exec_emp = self._make_person(
            "pm_support_exec",
            "SUPPORT_EXECUTIVE",
            "SUPPORT",
            manager_user=self.support_manager_user,
            manager_emp=self.support_manager_emp,
        )

        self.lead = Lead(
            name="Gamma Systems",
            phone="9990003333",
            email="gamma@example.com",
            company="Gamma Systems Pvt Ltd",
            status="NEW",
            source="MANUAL",
            assigned_to=self.sales_emp.id,
        )
        self.db.add(self.lead)
        self.db.flush()

        self.customer = Customer(
            company_name="Gamma Systems Pvt Ltd",
            contact_name="Gamma Systems",
            phone="9990003333",
            email="gamma@example.com",
            converted_from_lead=self.lead.id,
        )
        self.db.add(self.customer)
        self.db.flush()

        self.proforma = Quotation(
            doc_type="proforma",
            doc_number="PI-PM-0001",
            status="issued",
            payment_status="unpaid",
            lead_id=self.lead.id,
            customer_id=self.customer.id,
            customer_name="Gamma Systems",
            company_name="Gamma Systems Pvt Ltd",
            phone="9990003333",
            email="gamma@example.com",
            address="12 Mount Road, Chennai, Tamil Nadu 600002",
            gstin="33AAAGM1234A1Z5",
            pdf_url="/api/v1/integrations/waquote/proformas/1/download",
            subtotal=100000.0,
            tax_total=18000.0,
            grand_total=118000.0,
            amount_paid=0.0,
            external_proforma_id="ERP-PM-1",
            line_items=[
                {
                    "description": "WAHRMS Business Subscription",
                    "qty": 25,
                    "rate": 4000,
                    "amount": 100000,
                },
                {
                    "description": "GST (18%)",
                    "qty": 1,
                    "rate": 18000,
                    "amount": 18000,
                },
            ],
        )
        self.db.add(self.proforma)
        self.db.commit()
        self.db.refresh(self.lead)
        self.db.refresh(self.proforma)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _as(self, user):
        app.dependency_overrides[get_current_user] = lambda: user

    def _refresh(self, model, ident):
        self.db.expire_all()
        return self.db.query(model).filter(model.id == ident).first()

    def _get_details(self, lead_id=None):
        return self.client.get(
            f"/api/workflow/leads/{lead_id or self.lead.id}/proforma-payment"
        )

    def _select_mode(self, mode, **overrides):
        payload = {
            "payment_mode": mode,
            "proforma_id": self.proforma.id,
            "send_link": False,
        }
        payload.update(overrides)
        return self.client.post(
            f"/api/workflow/leads/{self.lead.id}/proforma-payment-mode",
            json=payload,
        )

    def _confirm(self, handoff_id, **overrides):
        payload = {
            "paid_amount": 118000.0,
            "payment_mode": "BANK_TRANSFER",
            "bank_reference": "UTR-PM-0001",
            "payment_reference": "UTR-PM-0001",
            "bank_name": "HDFC Bank",
            "payment_date": "2026-11-24T09:15:00",
            "invoice_number": "CHN/INV/26/PM01",
        }
        payload.update(overrides)
        return self.client.post(
            f"/api/workflow/finance/handoffs/{handoff_id}/confirm-payment",
            json=payload,
        )

    def _review(self, handoff_id, action, reason):
        return self.client.post(
            f"/api/workflow/finance/handoffs/{handoff_id}/{action}",
            json={"reason": reason},
        )

    def _convert(self):
        return self.client.post(
            f"/api/leads/{self.lead.id}/convert-to-support", json={}
        )

    def _assign_support(self, employee_id=None):
        return self.client.put(
            f"/api/leads/{self.lead.id}/support-assign",
            json={"assigned_agent_id": employee_id or self.support_exec_emp.id},
        )

    def _post_webhook(self, txn="TXN-PM-0001", event="payment.success"):
        return self.client.post(
            "/api/integrations/proforma/payments/webhook",
            json={
                "event": event,
                "data": {
                    "document": {
                        "id": "ERP-PM-1",
                        "number": "PI-PM-0001",
                        "paymentStatus": "PAID",
                    },
                    "payment": {
                        "id": f"EXT-{txn}",
                        "transactionId": txn,
                        "amount": 118000.0,
                        "method": "UPI",
                        "paymentDate": "2026-11-24T10:30:00+05:30",
                        "bankName": "HDFC Bank",
                    },
                },
            },
            headers=self.integration_headers,
        )

    def _handoff(self):
        return (
            self.db.query(FinanceHandoff)
            .filter(FinanceHandoff.proforma_id == self.proforma.id)
            .one()
        )

    def _finance_handoff_payload(self, handoff_id):
        response = self.client.get("/api/workflow/finance/handoffs")
        self.assertEqual(response.status_code, 200, response.text)
        for item in response.json():
            if item.get("id") == handoff_id:
                return item
        self.fail(f"Finance handoff #{handoff_id} was not returned to Finance.")

    def _notifications(self, user_id, notification_type=None):
        query = self.db.query(Notification).filter(Notification.user_id == user_id)
        if notification_type:
            query = query.filter(
                Notification.notification_type == notification_type
            )
        return query.all()

    # ------------------------------------------------------------------
    # Scenario A
    # ------------------------------------------------------------------
    def test_scenario_a_online_link_verified_won_support_assigned(self):
        self._as(self.sales_user)

        details = self._get_details()
        self.assertEqual(details.status_code, 200, details.text)
        body = details.json()
        self.assertEqual(body["lead_id"], self.lead.id)
        self.assertEqual(body["client_name"], "Gamma Systems")
        self.assertEqual(body["company_name"], "Gamma Systems Pvt Ltd")
        self.assertEqual(body["proforma_number"], "PI-PM-0001")
        self.assertEqual(body["proforma_amount"], 118000.0)
        self.assertIsNone(body["payment_mode"])
        self.assertTrue(body["can_select_payment_mode"])

        selected = self._select_mode("ONLINE_LINK")
        self.assertEqual(selected.status_code, 200, selected.text)
        selected_body = selected.json()
        self.assertEqual(selected_body["payment_mode"], "ONLINE_LINK")
        self.assertEqual(
            selected_body["finance_verification_status"], "AWAITING_PAYMENT"
        )
        self.assertTrue(selected_body["payment_link"])
        self.assertNotEqual(selected_body["payment_link_status"], "PAID")
        self.assertFalse(selected_body["can_select_payment_mode"])

        # A generated link is not regenerated while the gateway is still
        # awaiting payment; Sales shares the existing link instead.
        duplicate_link = self._select_mode("ONLINE_LINK")
        self.assertEqual(duplicate_link.status_code, 400, duplicate_link.text)
        self.assertIn(
            "already been submitted", duplicate_link.json()["detail"].lower()
        )

        lead = self._refresh(Lead, self.lead.id)
        self.assertEqual(lead.status, "NEW", "Link generation must not mark WON.")

        # Finance cannot manually confirm an online link; only a verified
        # gateway webhook may do that.
        handoff = self._handoff()
        self._as(self.finance_user)
        denied = self._confirm(handoff.id)
        self.assertEqual(denied.status_code, 400, denied.text)
        self.assertEqual(self._refresh(Lead, self.lead.id).status, "NEW")

        webhook = self._post_webhook()
        self.assertEqual(webhook.status_code, 200, webhook.text)
        self.assertEqual(webhook.json()["status"], "processed")

        lead = self._refresh(Lead, self.lead.id)
        handoff = self._refresh(FinanceHandoff, handoff.id)
        self.assertEqual(lead.status, "WON")
        self.assertEqual(handoff.finance_verification_status, "VERIFIED")
        self.assertEqual(handoff.payment_link_status, "PAID")
        self.assertEqual(handoff.support_conversion_status, "READY")
        self.assertEqual(handoff.payment_mode, "ONLINE_LINK")

        payment = (
            self.db.query(Payment)
            .filter(Payment.proforma_id == self.proforma.id)
            .one()
        )
        self.assertEqual(payment.transaction_reference, "TXN-PM-0001")
        self.assertEqual(payment.lead_id, self.lead.id)

        # A verified payment makes the deal WON but does not create a Support
        # handoff or notify Support. Only the responsible Sales owner receives
        # the pending Convert to Support action.
        self.assertEqual(
            self.db.query(SupportHandoff)
            .filter(SupportHandoff.lead_id == self.lead.id)
            .count(),
            0,
        )
        self.assertTrue(
            self._notifications(self.sales_user.id, "PAYMENT_CONFIRMED_WON")
        )
        self.assertFalse(
            self._notifications(self.support_manager_user.id, "SUPPORT_ONBOARDING")
        )

        self._as(self.admin_user)
        converted = self._convert()
        self.assertEqual(converted.status_code, 200, converted.text)
        lead = self._refresh(Lead, self.lead.id)
        handoff = self._refresh(FinanceHandoff, handoff.id)
        self.assertEqual(lead.status, "CONVERTED_TO_SUPPORT")
        self.assertEqual(handoff.support_conversion_status, "CONVERTED")

        support = (
            self.db.query(SupportHandoff)
            .filter(SupportHandoff.lead_id == self.lead.id)
            .one()
        )
        self.assertEqual(support.finance_handoff_id, handoff.id)
        self.assertEqual(support.proforma_number, "PI-PM-0001")
        self.assertEqual(support.onboarding_status, "NEW")

        before_assignment = len(self._notifications(self.support_exec_user.id))
        assigned = self._assign_support()
        self.assertEqual(assigned.status_code, 200, assigned.text)
        self.assertTrue(assigned.json().get("success"))

        support = self._refresh(SupportHandoff, support.id)
        lead = self._refresh(Lead, self.lead.id)
        self.assertEqual(support.assigned_agent_id, self.support_exec_emp.id)
        self.assertEqual(lead.support_employee_id, self.support_exec_emp.id)
        after_assignment = len(self._notifications(self.support_exec_user.id))
        self.assertGreater(
            after_assignment,
            before_assignment,
            "The assigned Support employee must be notified.",
        )

        # The Convert-to-Support card reads the same record without creating
        # anything and exposes the payment, product and assignment snapshot.
        card = self._get_details()
        self.assertEqual(card.status_code, 200, card.text)
        card_body = card.json()
        self.assertEqual(card_body["sales_employee_id"], self.sales_emp.id)
        self.assertEqual(card_body["sales_employee_name"], self.sales_emp.name)
        self.assertTrue(card_body["products"])
        self.assertIsNotNone(card_body["support_handoff_id"])
        self.assertEqual(
            card_body["support_assigned_to_id"], self.support_exec_emp.id
        )
        self.assertEqual(
            card_body["support_assigned_to_name"], self.support_exec_emp.name
        )
        self.assertEqual(card_body["support_conversion_status"], "CONVERTED")
        self.assertEqual(card_body["payment_status"], "PAID")

        # Support sees the payment confirmation and assignment, but the bank
        # reference stays protected for Finance/Sales.
        self._as(self.support_manager_user)
        support_card = self._get_details()
        self.assertEqual(support_card.status_code, 200, support_card.text)
        support_card_body = support_card.json()
        self.assertEqual(support_card_body["payment_status"], "PAID")
        self.assertIsNone(support_card_body["payment_reference"])
        self.assertIsNone(support_card_body["bank_reference"])
        self.assertIsNone(support_card_body["payment_proof_url"])
        self.assertEqual(
            support_card_body["support_assigned_to_id"],
            self.support_exec_emp.id,
        )

    # ------------------------------------------------------------------
    # Scenario B
    # ------------------------------------------------------------------
    def test_scenario_b_bank_transfer_finance_confirm_won_support_assigned(self):
        self._as(self.sales_user)

        # Sales submits only the payment mode and an optional note. The legacy
        # UTR/date parameters are still accepted for compatibility but must be
        # ignored and cleared on the new Bank Transfer request.
        selected = self._select_mode(
            "BANK_TRANSFER",
            bank_reference="UTR-SALES-MUST-BE-IGNORED",
            payment_date="2026-11-20T08:00:00",
            notes="Please verify the NEFT credit before invoicing.",
        )
        self.assertEqual(selected.status_code, 200, selected.text)
        body = selected.json()
        self.assertEqual(body["payment_mode"], "BANK_TRANSFER")
        self.assertEqual(
            body["finance_verification_status"], "PENDING_VERIFICATION"
        )
        self.assertFalse(body["can_confirm_payment"])
        self.assertFalse(body["can_select_payment_mode"])
        self.assertIsNone(body["bank_reference"])
        self.assertIsNone(body["payment_date"])
        self.assertEqual(
            body["notes"], "Please verify the NEFT credit before invoicing."
        )
        self.assertEqual(self._refresh(Lead, self.lead.id).status, "NEW")

        # The submitted request is locked while Finance reviews it. A second
        # submit must not overwrite the request or create a duplicate.
        duplicate = self._select_mode(
            "BANK_TRANSFER", bank_reference="UTR-BANK-DUPLICATE"
        )
        self.assertEqual(duplicate.status_code, 400, duplicate.text)
        self.assertIn(
            "already been submitted", duplicate.json()["detail"].lower()
        )

        handoff = self._handoff()

        # Finance receives the COMPLETE customer and Proforma snapshot, not just
        # the UTR and amount.
        self._as(self.finance_user)
        finance_payload = self._finance_handoff_payload(handoff.id)
        self.assertEqual(finance_payload["customer_name"], "Gamma Systems")
        self.assertEqual(finance_payload["company_name"], "Gamma Systems Pvt Ltd")
        self.assertEqual(finance_payload["contact_person"], "Gamma Systems")
        self.assertEqual(finance_payload["phone"], "9990003333")
        self.assertEqual(finance_payload["email"], "gamma@example.com")
        self.assertEqual(
            finance_payload["company_address"],
            "12 Mount Road, Chennai, Tamil Nadu 600002",
        )
        self.assertEqual(finance_payload["customer_gstin"], "33AAAGM1234A1Z5")
        self.assertEqual(finance_payload["lead_id"], self.lead.id)
        self.assertEqual(finance_payload["proforma_id"], self.proforma.id)
        self.assertEqual(finance_payload["proforma_number"], "PI-PM-0001")
        self.assertEqual(finance_payload["proforma_url"], self.proforma.pdf_url)
        self.assertEqual(finance_payload["final_amount"], 118000.0)
        self.assertEqual(finance_payload["sales_employee_name"], self.sales_emp.name)
        # Finance must capture the UTR and payment date; Sales supplied neither.
        self.assertIsNone(finance_payload["payment_reference"])
        self.assertIsNone(finance_payload["bank_reference"])
        self.assertIsNone(finance_payload["payment_date"])
        self.assertTrue(finance_payload["products_services"])
        self.assertEqual(
            finance_payload["notes_for_finance"],
            "Please verify the NEFT credit before invoicing.",
        )
        self.assertEqual(
            finance_payload["lead_url"], f"/leads?openLeadId={self.lead.id}"
        )
        self.assertEqual(
            finance_payload["customer_url"],
            f"/customers?customerId={self.customer.id}",
        )

        self.assertTrue(
            self._notifications(
                self.finance_user.id, "FINANCE_VERIFICATION_PENDING"
            )
        )

        self._as(self.finance_user)

        # Finance cannot verify the transfer without the UTR and the actual
        # payment date; both are now owned by Finance.
        missing_utr = self._confirm(
            handoff.id, bank_reference=None, payment_reference=None
        )
        self.assertEqual(missing_utr.status_code, 400, missing_utr.text)
        self.assertIn("utr", missing_utr.json()["detail"].lower())

        missing_date = self._confirm(handoff.id, payment_date=None)
        self.assertEqual(missing_date.status_code, 400, missing_date.text)
        self.assertIn("payment date", missing_date.json()["detail"].lower())

        over_limit = self._confirm(handoff.id, paid_amount=120000.0)
        self.assertEqual(over_limit.status_code, 400, over_limit.text)
        self.assertIn("exceed", over_limit.json()["detail"].lower())
        self.assertEqual(
            self._refresh(FinanceHandoff, handoff.id).finance_verification_status,
            "PENDING_VERIFICATION",
        )

        # The bank proof is optional, but when supplied it must be uploaded
        # through Finance and cannot be an arbitrary external URL.
        proof_upload = self.client.post(
            f"/api/workflow/finance/handoffs/{handoff.id}/payment-proof",
            files={
                "file": (
                    "bank-proof.png",
                    b"\x89PNG\r\n\x1a\n" + b"proof-bytes",
                    "image/png",
                )
            },
        )
        self.assertEqual(proof_upload.status_code, 200, proof_upload.text)
        proof_url = proof_upload.json()["url"]
        self.assertTrue(
            proof_url.startswith("/uploads/finance_payment_proofs/"),
            proof_url,
        )

        invalid_proof = self._confirm(
            handoff.id, payment_proof_url="https://example.test/proof.png"
        )
        self.assertEqual(invalid_proof.status_code, 400, invalid_proof.text)
        self.assertIn("proof", invalid_proof.json()["detail"].lower())

        confirmed = self._confirm(
            handoff.id,
            bank_reference="UTR-BANK-9001",
            payment_reference="UTR-BANK-9001",
            payment_proof_url=proof_url,
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        confirmed_body = confirmed.json()
        self.assertEqual(confirmed_body["status"], "PAID")
        self.assertEqual(
            confirmed_body["finance_verification_status"], "VERIFIED"
        )
        self.assertEqual(
            confirmed_body["finance_verified_by_id"], self.finance_user.id
        )
        self.assertIsNotNone(confirmed_body["finance_verified_at"])
        self.assertEqual(
            confirmed_body["payment_reference"], "UTR-BANK-9001"
        )
        self.assertEqual(
            confirmed_body["payment_date"], "2026-11-24T09:15:00"
        )
        self.assertEqual(confirmed_body["payment_proof_url"], proof_url)
        self.assertEqual(
            confirmed_body["notes_for_finance"],
            "Please verify the NEFT credit before invoicing.",
        )
        self.assertEqual(
            confirmed_body["support_conversion_status"], "READY"
        )

        lead = self._refresh(Lead, self.lead.id)
        self.assertEqual(lead.status, "WON")
        self.assertEqual(lead.quotetask_quotation_status, "PAID")

        # Reopening the Sales payment modal after confirmation must show the
        # submitted UTR/payment date/notes as read-only, never a blank form.
        self._as(self.sales_user)
        completed_details = self._get_details()
        self.assertEqual(completed_details.status_code, 200, completed_details.text)
        completed_body = completed_details.json()
        self.assertFalse(completed_body["can_select_payment_mode"])
        self.assertEqual(completed_body["bank_reference"], "UTR-BANK-9001")
        self.assertEqual(
            completed_body["payment_date"], "2026-11-24T09:15:00"
        )
        self.assertEqual(
            completed_body["notes"],
            "Please verify the NEFT credit before invoicing.",
        )

        history = (
            self.db.query(LeadStatusHistory)
            .filter(LeadStatusHistory.lead_id == self.lead.id)
            .all()
        )
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0].new_status, "WON")

        audit = (
            self.db.query(AuditLog)
            .filter(
                AuditLog.action == "FINANCE_PAYMENT_VERIFIED",
                AuditLog.entity_id == str(handoff.id),
            )
            .first()
        )
        self.assertIsNotNone(audit)
        self.assertEqual(audit.user_id, self.finance_user.id)

        # Finance confirmation leaves the customer with Sales. No Support
        # handoff exists and Support has not been notified yet.
        self.assertEqual(
            self.db.query(SupportHandoff)
            .filter(SupportHandoff.lead_id == self.lead.id)
            .count(),
            0,
        )
        self.assertTrue(
            self._notifications(self.sales_user.id, "PAYMENT_CONFIRMED_WON")
        )
        self.assertFalse(
            self._notifications(self.support_manager_user.id, "SUPPORT_ONBOARDING")
        )

        self._as(self.admin_user)
        converted = self._convert()
        self.assertEqual(converted.status_code, 200, converted.text)
        assigned = self._assign_support()
        self.assertEqual(assigned.status_code, 200, assigned.text)

        lead = self._refresh(Lead, self.lead.id)
        support = (
            self.db.query(SupportHandoff)
            .filter(SupportHandoff.lead_id == self.lead.id)
            .one()
        )
        handoff = self._refresh(FinanceHandoff, handoff.id)
        self.assertEqual(lead.status, "CONVERTED_TO_SUPPORT")
        self.assertEqual(handoff.support_conversion_status, "CONVERTED")
        self.assertEqual(support.assigned_agent_id, self.support_exec_emp.id)
        self.assertEqual(lead.support_employee_id, self.support_exec_emp.id)

    # ------------------------------------------------------------------
    # Scenario C
    # ------------------------------------------------------------------
    def test_scenario_c_reject_clarify_resubmit_confirm(self):
        self._as(self.sales_user)
        selected = self._select_mode(
            "BANK_TRANSFER", notes="Payment sent via NEFT."
        )
        self.assertEqual(selected.status_code, 200, selected.text)
        self.assertIsNone(selected.json()["bank_reference"])
        handoff_id = self._handoff().id

        self._as(self.finance_user)
        rejected = self._review(handoff_id, "reject-payment", "No funds received.")
        self.assertEqual(rejected.status_code, 200, rejected.text)
        rejected_body = rejected.json()
        self.assertEqual(
            rejected_body["finance_verification_status"], "REJECTED"
        )
        self.assertEqual(rejected_body["rejection_reason"], "No funds received.")
        self.assertEqual(self._refresh(Lead, self.lead.id).status, "NEW")

        rejection_notes = self._notifications(
            self.sales_user.id, "FINANCE_PAYMENT_REJECTED"
        )
        self.assertTrue(rejection_notes)
        self.assertIn("No funds received", rejection_notes[0].message)

        # Sales sees the rejected state as editable and resubmits the request.
        self._as(self.sales_user)
        resubmitted = self._select_mode(
            "BANK_TRANSFER", notes="Resubmitted; payment credited today."
        )
        self.assertEqual(resubmitted.status_code, 200, resubmitted.text)
        resubmitted_body = resubmitted.json()
        self.assertEqual(
            resubmitted_body["finance_verification_status"],
            "PENDING_VERIFICATION",
        )
        self.assertIsNone(resubmitted_body["rejection_reason"])
        self.assertIsNone(resubmitted_body["bank_reference"])
        self.assertEqual(
            resubmitted_body["notes"], "Resubmitted; payment credited today."
        )

        # Finance asks for clarification instead of rejecting.
        self._as(self.finance_user)
        clarified = self._review(
            handoff_id,
            "request-clarification",
            "Please confirm the exact transaction reference.",
        )
        self.assertEqual(clarified.status_code, 200, clarified.text)
        clarified_body = clarified.json()
        self.assertEqual(
            clarified_body["finance_verification_status"],
            "CLARIFICATION_REQUESTED",
        )
        self.assertEqual(
            clarified_body["clarification_reason"],
            "Please confirm the exact transaction reference.",
        )
        self.assertTrue(
            self._notifications(
                self.sales_user.id, "FINANCE_CLARIFICATION_REQUESTED"
            )
        )

        # Sales resubmits after clarification.
        self._as(self.sales_user)
        clarified_details = self._get_details()
        self.assertEqual(clarified_details.status_code, 200)
        self.assertTrue(clarified_details.json()["can_select_payment_mode"])
        resubmitted = self._select_mode(
            "BANK_TRANSFER", notes="Clarification answered."
        )
        self.assertEqual(resubmitted.status_code, 200, resubmitted.text)
        self.assertEqual(
            resubmitted.json()["finance_verification_status"],
            "PENDING_VERIFICATION",
        )
        self.assertIsNone(resubmitted.json()["clarification_reason"])
        self.assertIsNone(resubmitted.json()["bank_reference"])

        # Finance confirms the corrected payment and supplies the UTR.
        self._as(self.finance_user)
        missing_utr = self._confirm(
            handoff_id, bank_reference=None, payment_reference=None
        )
        self.assertEqual(missing_utr.status_code, 400, missing_utr.text)
        confirmed = self._confirm(
            handoff_id,
            bank_reference="UTR-REJECT-3",
            payment_reference="UTR-REJECT-3",
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        self.assertEqual(confirmed.json()["finance_verification_status"], "VERIFIED")
        self.assertEqual(confirmed.json()["bank_reference"], "UTR-REJECT-3")
        self.assertEqual(self._refresh(Lead, self.lead.id).status, "WON")

        duplicate = self._confirm(
            handoff_id,
            bank_reference="UTR-REJECT-3",
            payment_reference="UTR-REJECT-3",
        )
        self.assertEqual(duplicate.status_code, 400, duplicate.text)
        self.assertIn("already", duplicate.json()["detail"].lower())

    # ------------------------------------------------------------------
    # Scenario D
    # ------------------------------------------------------------------
    def test_scenario_d_repeated_webhook_and_conversion_are_idempotent(self):
        self._as(self.sales_user)
        selected = self._select_mode("ONLINE_LINK")
        self.assertEqual(selected.status_code, 200, selected.text)
        handoff_id = self._handoff().id

        first = self._post_webhook(txn="TXN-DUP-1")
        second = self._post_webhook(txn="TXN-DUP-1")
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(first.json()["status"], "processed")
        self.assertEqual(second.json()["status"], "duplicate")

        self.assertEqual(self.db.query(Payment).count(), 1)
        self.assertEqual(
            self.db.query(SupportHandoff).count(),
            0,
            "A verified payment must not create a Support handoff.",
        )
        self.assertEqual(
            self.db.query(LeadStatusHistory)
            .filter(LeadStatusHistory.new_status == "WON")
            .count(),
            1,
        )
        self.assertEqual(self.db.query(FinanceHandoff).count(), 1)

        self._as(self.admin_user)
        converted = self._convert()
        self.assertEqual(converted.status_code, 200, converted.text)
        duplicate_conversion = self._convert()
        self.assertEqual(duplicate_conversion.status_code, 400)
        self.assertEqual(self.db.query(SupportHandoff).count(), 1)

        # A late replay of the same gateway event must not undo the Support
        # conversion or create a second Payment.
        replay = self._post_webhook(txn="TXN-DUP-1")
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(replay.json()["status"], "duplicate")
        lead = self._refresh(Lead, self.lead.id)
        handoff = self._refresh(FinanceHandoff, handoff_id)
        self.assertEqual(lead.status, "CONVERTED_TO_SUPPORT")
        self.assertEqual(handoff.support_conversion_status, "CONVERTED")
        self.assertEqual(self.db.query(Payment).count(), 1)
        self.assertEqual(self.db.query(SupportHandoff).count(), 1)

    # ------------------------------------------------------------------
    # Scenario E
    # ------------------------------------------------------------------
    def test_scenario_e_unauthorized_finance_confirmation_is_denied(self):
        self._as(self.sales_user)
        selected = self._select_mode("BANK_TRANSFER")
        self.assertEqual(selected.status_code, 200, selected.text)
        self.assertIsNone(selected.json()["bank_reference"])
        handoff_id = self._handoff().id

        for unauthorized in (self.sales_user, self.support_manager_user):
            self._as(unauthorized)
            denied = self._confirm(
                handoff_id,
                bank_reference="UTR-UNAUTH-1",
                payment_reference="UTR-UNAUTH-1",
            )
            self.assertEqual(denied.status_code, 403, denied.text)
            handoff = self._refresh(FinanceHandoff, handoff_id)
            self.assertEqual(
                handoff.finance_verification_status, "PENDING_VERIFICATION"
            )
            self.assertEqual(self._refresh(Lead, self.lead.id).status, "NEW")
            self.assertIsNone(handoff.finance_verified_by_id)
            self.assertIsNone(handoff.finance_verified_at)

    # ------------------------------------------------------------------
    # Legacy handoff amount sync
    # ------------------------------------------------------------------
    def test_legacy_unlinked_handoff_syncs_amount_to_selected_proforma(self):
        # Handoffs created before the Proforma link can carry a stale amount.
        # Selecting the payment mode must bind the Proforma and make its total
        # the amount Finance verifies.
        legacy = FinanceHandoff(
            lead_id=self.lead.id,
            customer_id=self.customer.id,
            customer_name="Gamma Systems",
            company_name="Gamma Systems Pvt Ltd",
            final_amount=75000.0,
            paid_amount=0.0,
            status="PAYMENT_PENDING",
            payment_status="PAYMENT_PENDING",
            finance_verification_status="AWAITING_PAYMENT",
            support_conversion_status="PENDING",
        )
        self.db.add(legacy)
        self.db.commit()

        self._as(self.sales_user)
        selected = self._select_mode("BANK_TRANSFER")
        self.assertEqual(selected.status_code, 200, selected.text)
        self.assertEqual(selected.json()["finance_handoff_id"], legacy.id)
        self.assertEqual(selected.json()["proforma_amount"], 118000.0)

        self.db.expire_all()
        legacy = self._refresh(FinanceHandoff, legacy.id)
        self.assertEqual(legacy.proforma_id, self.proforma.id)
        self.assertEqual(legacy.final_amount, 118000.0)

        self._as(self.finance_user)
        payload = self._finance_handoff_payload(legacy.id)
        self.assertEqual(payload["proforma_id"], self.proforma.id)
        self.assertEqual(payload["final_amount"], 118000.0)

        confirmed = self._confirm(legacy.id)
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        self.assertEqual(self._refresh(Lead, self.lead.id).status, "WON")

    # ------------------------------------------------------------------
    # Read-only guard
    # ------------------------------------------------------------------
    def test_get_payment_details_never_creates_customer_or_records(self):
        # A Lead that has a Proforma but no Customer yet.
        self.db.delete(self.customer)
        self.db.commit()
        self.proforma.customer_id = None
        self.db.commit()

        self._as(self.admin_user)
        before_customers = self.db.query(Customer).count()
        before_handoffs = self.db.query(FinanceHandoff).count()

        response = self._get_details()
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertIsNone(body["customer_id"])
        self.assertEqual(body["client_name"], "Gamma Systems")
        self.assertEqual(body["company_name"], "Gamma Systems Pvt Ltd")

        self.assertEqual(self.db.query(Customer).count(), before_customers)
        self.assertEqual(self.db.query(FinanceHandoff).count(), before_handoffs)


if __name__ == "__main__":
    unittest.main(verbosity=2)
