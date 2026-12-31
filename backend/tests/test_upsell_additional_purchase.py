"""Existing-customer Additional Purchase (Upsell) regression tests.

Isolated in-memory SQLite only. No live CRM record is read or written.

Coverage:
* Licence extraction ignores bundle quantities (for example qty=480 for
  40 employees x 12 months) and resolves the employee count from line items,
  Finance handoffs or the active subscription.
* Upsell context exposes customer purchase history, totals, payments and
  pricing without leaking Support-only payment notes to Sales.
* Upsell Proforma creation is linked to the same customer and an original
  purchase, never mutates the original invoice/lead reference, and stores
  audit metadata.
* Original parent documents with upsell children are locked for edits; upsell
  documents keep their customer/parent linkage and only refresh added licences.
* Finance full payment creates a separate invoice/payment and increments (or
  creates) the active subscription idempotently, while partial payment creates
  the separate invoice/payment without activating additional licences.
* ERP webhook payments are idempotent, resolve via invoice_id/proforma_id and
  never change the original lead's legacy quotation mirrors.
* Upsell invoices are classified as Upsell Revenue with a unique deal key and
  are exposed by the dashboard and sales revenue APIs.
"""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import models  # noqa: E402,F401 - registers every table on Base.metadata
import services.activity_visibility_service  # noqa: E402,F401 - listeners
from database import Base, get_db  # noqa: E402
from main import app  # noqa: E402
from models.audit_log import AuditLog  # noqa: E402
from models.customer import Customer  # noqa: E402
from models.employee import Employee  # noqa: E402
from models.finance import (  # noqa: E402
    CustomerSubscription,
    Payment,
    SubscriptionHistory,
)
from models.lead import Lead  # noqa: E402
from models.quotation import Quotation  # noqa: E402
from models.user import User  # noqa: E402
from models.workflow import FinanceHandoff  # noqa: E402
from services.auth import get_current_user  # noqa: E402
from services.finance_service import FinanceService  # noqa: E402
from services.proforma_payment_service import ProformaPaymentService  # noqa: E402
from services.revenue_service import RevenueService  # noqa: E402
from services.upsell_service import (  # noqa: E402
    build_customer_upsell_context,
    extract_line_item_licences,
    get_document_licence_count,
)

TEST_INTEGRATION_KEY = "wacrm_test_upsell_integration_key"


class UpsellAdditionalPurchaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )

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
        app.dependency_overrides[get_current_user] = lambda: self.admin_user
        self.client = TestClient(app)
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
    def _make_person(self, username, role, department):
        user = User(
            username=username,
            hashed_password="not-used-in-tests",
            role=role,
            department=department,
            is_active=True,
        )
        self.db.add(user)
        self.db.flush()
        employee = Employee(
            user_id=user.id,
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
            "up_admin", "ADMIN", "ADMINISTRATION"
        )
        self.sales_user, self.sales_emp = self._make_person(
            "up_sales", "SALES_EXECUTIVE", "SALES"
        )
        self.finance_user, self.finance_emp = self._make_person(
            "up_finance", "FINANCE", "FINANCE"
        )
        self.support_user, self.support_emp = self._make_person(
            "up_support", "SUPPORT_EXECUTIVE", "SUPPORT"
        )

        now = datetime.utcnow()
        self.lead = Lead(
            name="Vinoth",
            phone="9043799530",
            email="vinoth@example.test",
            company="Elangovan & Brothers",
            status="WON",
            source="REFERRAL",
            city="Chennai",
            assigned_to=self.sales_emp.id,
        )
        self.db.add(self.lead)
        self.db.flush()

        self.customer = Customer(
            company_name="Elangovan & Brothers",
            contact_name="Vinoth",
            phone="9043799530",
            email="vinoth@example.test",
            location="12 Mount Road, Chennai",
            converted_from_lead=self.lead.id,
        )
        self.db.add(self.customer)
        self.db.flush()

        self.base_invoice = Quotation(
            doc_type="invoice",
            doc_number="CHN/INV/26/0001",
            status="issued",
            payment_status="paid",
            lead_id=self.lead.id,
            customer_id=self.customer.id,
            customer_name="Vinoth",
            company_name="Elangovan & Brothers",
            phone="9043799530",
            email="vinoth@example.test",
            address="12 Mount Road, Chennai",
            state="Tamil Nadu",
            state_code="33",
            selected_bundle="hr_atm",
            product_category="wahrms",
            subtotal=40000.0,
            cgst=3600.0,
            sgst=3600.0,
            tax_total=7200.0,
            grand_total=47200.0,
            amount_paid=47200.0,
            issue_date=now - timedelta(days=30),
            prepared_by="Sales Executive",
            line_items=[
                {
                    "description": (
                        "WAHRMS Business Subscription\n"
                        "Plan: business\n"
                        "No. of Onboardings: 40\n"
                        "Duration: 12"
                    ),
                    "name": "WAHRMS Business Subscription",
                    "isBundleDetail": True,
                    "onboardingCount": "40",
                    "durationMonths": 12,
                    "quoteMode": "custom",
                    "planCode": "business",
                    "planName": "Business",
                    # Bundle quantity (40 employees x 12 months): must never
                    # be mistaken for the employee licence count.
                    "qty": 480,
                    "rate": 1000.0,
                    "gstRate": 0.18,
                    "amount": 40000.0,
                }
            ],
        )
        self.db.add(self.base_invoice)
        self.db.flush()

        self.lead.quotetask_quotation_id = str(self.base_invoice.id)
        self.lead.quotetask_quotation_number = self.base_invoice.doc_number
        self.lead.quotetask_quotation_status = "PAID"
        self.lead.quotetask_quotation_amount = 47200.0

        self.base_payment = Payment(
            payment_number="PAY-2026-0001",
            customer_id=self.customer.id,
            invoice_id=self.base_invoice.id,
            lead_id=self.lead.id,
            amount=47200.0,
            currency="INR",
            payment_method="BANK_TRANSFER",
            payment_type="MANUAL",
            status="PAID",
            transaction_reference="UTR-BASE-0001",
            bank_name="HDFC Bank",
            payment_date=now - timedelta(days=29),
            notes="Base purchase internal finance note",
        )
        self.db.add(self.base_payment)

        self.subscription = CustomerSubscription(
            subscription_number="SUB-2026-0001",
            customer_id=self.customer.id,
            lead_id=self.lead.id,
            plan_code="business",
            plan_name="WAHRMS Business",
            bundle_code="hr_atm",
            product_category="WAHRMS",
            billing_cycle="yearly",
            licence_count=40,
            subscription_amount=40000.0,
            tax_amount=7200.0,
            total_amount=47200.0,
            status="ACTIVE",
            start_date=now - timedelta(days=30),
            renewal_date=now + timedelta(days=335),
        )
        self.db.add(self.subscription)
        self.db.commit()
        for obj in (
            self.lead,
            self.customer,
            self.base_invoice,
            self.base_payment,
            self.subscription,
        ):
            self.db.refresh(obj)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _as(self, user):
        app.dependency_overrides[get_current_user] = lambda: user

    def _refresh(self, model, ident):
        self.db.expire_all()
        return self.db.query(model).filter(model.id == ident).first()

    def _upsell_line_item(self, added, rate=1000.0):
        return {
            "description": (
                "WAHRMS Business Subscription\n"
                "Plan: business\n"
                f"No. of Onboardings: {added}\n"
                "Duration: 12"
            ),
            "name": "WAHRMS Business Subscription",
            "isBundleDetail": True,
            "onboardingCount": str(added),
            "durationMonths": 12,
            "quoteMode": "custom",
            "planCode": "business",
            "planName": "Business",
            "qty": added * 12,
            "rate": rate,
            "gstRate": 0.18,
            "amount": round(added * rate, 2),
        }

    def _make_upsell_proforma(self, added=5, doc_number=None, **overrides):
        subtotal = float(overrides.pop("subtotal", added * 1000.0))
        tax_total = float(overrides.pop("tax_total", round(subtotal * 0.18, 2)))
        grand_total = float(
            overrides.pop("grand_total", round(subtotal + tax_total, 2))
        )
        line_items = overrides.pop(
            "line_items", [self._upsell_line_item(added)]
        )
        data = {
            "doc_type": "proforma",
            "doc_number": doc_number
            or f"CHN/PI/2627/UP{self.db.query(Quotation).count() + 1:04d}",
            "status": "issued",
            "payment_status": "unpaid",
            "lead_id": self.lead.id,
            "customer_id": self.customer.id,
            "customer_name": "Vinoth",
            "company_name": "Elangovan & Brothers",
            "phone": "9043799530",
            "email": "vinoth@example.test",
            "address": "12 Mount Road, Chennai",
            "state": "Tamil Nadu",
            "state_code": "33",
            "selected_bundle": "hr_atm",
            "product_category": "wahrms",
            "is_upsell": True,
            "parent_quotation_id": self.base_invoice.id,
            "upsell_original_licences": 40,
            "upsell_added_licences": added,
            "subtotal": subtotal,
            "tax_total": tax_total,
            "grand_total": grand_total,
            "amount_paid": 0.0,
            "issue_date": datetime.utcnow(),
            "line_items": line_items,
        }
        data.update(overrides)
        doc = Quotation(**data)
        self.db.add(doc)
        self.db.commit()
        self.db.refresh(doc)
        return doc

    def _create_upsell_via_api(self, added=5, **overrides):
        payload = {
            "doc_type": "proforma",
            "product_category": "wahrms",
            "selected_bundle": "hr_atm",
            "status": "issued",
            "payment_status": "unpaid",
            "customer_id": self.customer.id,
            "lead_id": self.lead.id,
            "is_upsell": True,
            "parent_quotation_id": self.base_invoice.id,
            "upsell_original_licences": 40,
            "upsell_added_licences": added,
            "source_quotation_id": 999999,
            "source_quotation_number": "BAD-SOURCE",
            "customer_name": "Vinoth",
            "company_name": "Elangovan & Brothers",
            "phone": "9043799530",
            "email": "vinoth@example.test",
            "address": "12 Mount Road, Chennai",
            "state": "Tamil Nadu",
            "state_code": "33",
            "subtotal": round(added * 1000.0, 2),
            "tax_total": round(added * 180.0, 2),
            "grand_total": round(added * 1180.0, 2),
            "line_items": [self._upsell_line_item(added)],
        }
        payload.update(overrides)
        with patch(
            "services.destination_sync_service.DestinationSyncService.sync_proforma_to_destination",
            return_value={"ok": True, "status": "PENDING"},
        ):
            return self.client.post(
                "/api/integrations/waquote/documents", json=payload
            )

    def _select_bank_transfer(self, proforma, as_user=None):
        self._as(as_user or self.sales_user)
        response = self.client.post(
            f"/api/workflow/leads/{self.lead.id}/proforma-payment-mode",
            json={
                "payment_mode": "BANK_TRANSFER",
                "proforma_id": proforma.id,
                "send_link": False,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.db.expire_all()
        handoff = (
            self.db.query(FinanceHandoff)
            .filter(FinanceHandoff.proforma_id == proforma.id)
            .order_by(FinanceHandoff.id.desc())
            .first()
        )
        self.assertIsNotNone(handoff)
        return handoff

    def _confirm(self, handoff_id, paid_amount, invoice_number, **overrides):
        self._as(self.finance_user)
        payload = {
            "paid_amount": paid_amount,
            "payment_mode": "BANK_TRANSFER",
            "bank_reference": f"UTR-{handoff_id}",
            "payment_reference": f"UTR-{handoff_id}",
            "bank_name": "HDFC Bank",
            "payment_date": "2026-12-01T10:00:00",
            "invoice_number": invoice_number,
        }
        payload.update(overrides)
        return self.client.post(
            f"/api/workflow/finance/handoffs/{handoff_id}/confirm-payment",
            json=payload,
        )

    # ------------------------------------------------------------------
    # Licence extraction and context
    # ------------------------------------------------------------------
    def test_licence_extraction_ignores_bundle_quantity(self):
        self.assertIsNone(
            extract_line_item_licences(
                [{"description": "WAHRMS Business", "qty": 480, "rate": 1000}]
            )
        )
        self.assertEqual(
            extract_line_item_licences(
                [
                    {
                        "description": "WAHRMS Business\nNo. of Onboardings: 40",
                        "qty": 480,
                    }
                ]
            ),
            40,
        )
        self.assertEqual(
            extract_line_item_licences(
                [
                    {
                        "description": "WAHRMS Business",
                        "onboardingCount": "25",
                        "qty": 300,
                    }
                ]
            ),
            25,
        )
        self.assertEqual(
            get_document_licence_count(
                self.db, self.base_invoice, customer_id=self.customer.id
            ),
            40,
        )

    def test_upsell_context_metrics_history_payments_and_access(self):
        # Admin sees full payment notes; Sales sees the same safe history
        # without internal finance notes.
        self._as(self.admin_user)
        admin_response = self.client.get(
            f"/api/customers/{self.customer.id}/upsell-context"
        )
        self.assertEqual(admin_response.status_code, 200, admin_response.text)
        body = admin_response.json()
        summary = body["summary"]
        self.assertEqual(summary["originalEmployeeCount"], 40)
        self.assertEqual(summary["additionalEmployeeCount"], 0)
        self.assertEqual(summary["totalPurchasedEmployees"], 40)
        self.assertEqual(summary["activeEmployeeLicences"], 40)
        self.assertEqual(summary["totalPurchaseValue"], 47200.0)
        self.assertEqual(summary["totalPaidAmount"], 47200.0)
        self.assertEqual(summary["outstandingBalance"], 0.0)

        self.assertEqual(body["parentQuotationId"], self.base_invoice.id)
        self.assertEqual(body["parentQuotationNumber"], self.base_invoice.doc_number)
        self.assertEqual(body["baseDocument"]["licenceCount"], 40)
        self.assertEqual(body["pricing"]["unitPrice"], 1000.0)
        self.assertEqual(body["pricing"]["durationMonths"], 12)
        self.assertEqual(body["pricing"]["planCode"], "business")
        self.assertEqual(body["subscription"]["licenceCount"], 40)
        self.assertEqual(len(body["history"]), 1)
        self.assertEqual(body["history"][0]["licenceCount"], 40)
        self.assertEqual(len(body["payments"]), 1)
        self.assertEqual(body["payments"][0]["amount"], 47200.0)
        self.assertEqual(
            body["payments"][0]["notes"], "Base purchase internal finance note"
        )

        self._as(self.sales_user)
        sales_response = self.client.get(
            f"/api/customers/{self.customer.id}/upsell-context"
        )
        self.assertEqual(sales_response.status_code, 200, sales_response.text)
        sales_body = sales_response.json()
        self.assertEqual(sales_body["summary"]["originalEmployeeCount"], 40)
        self.assertEqual(len(sales_body["payments"]), 1)
        self.assertNotIn("notes", sales_body["payments"][0])
        self.assertIsNone(sales_body["payments"][0]["bankName"])

        self._as(self.finance_user)
        finance_response = self.client.get(
            f"/api/customers/{self.customer.id}/upsell-context"
        )
        self.assertEqual(finance_response.status_code, 200, finance_response.text)

        self._as(self.support_user)
        support_response = self.client.get(
            f"/api/customers/{self.customer.id}/upsell-context"
        )
        self.assertEqual(support_response.status_code, 403)

    # ------------------------------------------------------------------
    # Upsell Proforma creation / update guards
    # ------------------------------------------------------------------
    def test_upsell_proforma_creation_links_customer_parent_and_audit(self):
        self._as(self.admin_user)
        response = self._create_upsell_via_api(added=5)
        self.assertEqual(response.status_code, 200, response.text)
        created = response.json()["document"]
        self.assertTrue(created["isUpsell"])
        self.assertEqual(created["customerId"], self.customer.id)
        self.assertEqual(created["parentQuotationId"], self.base_invoice.id)
        self.assertEqual(
            created["parentQuotationNumber"], self.base_invoice.doc_number
        )
        self.assertEqual(created["upsellOriginalLicences"], 40)
        self.assertEqual(created["upsellAddedLicences"], 5)
        self.assertIsNone(created["sourceQuotationId"])
        self.assertIsNone(created["sourceQuotationNumber"])
        self.assertEqual(created["docType"], "proforma")
        self.assertEqual(created["grandTotal"], 5900.0)

        self.db.expire_all()
        upsell = (
            self.db.query(Quotation)
            .filter(Quotation.doc_number == created["number"])
            .one()
        )
        self.assertTrue(upsell.is_upsell)
        self.assertEqual(upsell.customer_id, self.customer.id)
        self.assertEqual(upsell.parent_quotation_id, self.base_invoice.id)
        self.assertEqual(upsell.lead_id, self.lead.id)
        self.assertEqual(upsell.upsell_original_licences, 40)
        self.assertEqual(upsell.upsell_added_licences, 5)
        self.assertIsNone(upsell.source_quotation_id)
        self.assertIsNone(upsell.source_quotation_number)

        # Original invoice and the lead's official quotation reference stay
        # exactly as they were.
        original = self._refresh(Quotation, self.base_invoice.id)
        self.assertEqual(original.payment_status, "paid")
        self.assertEqual(original.amount_paid, 47200.0)
        self.assertEqual(original.grand_total, 47200.0)
        self.assertEqual(original.pdf_url, self.base_invoice.pdf_url)
        lead = self._refresh(Lead, self.lead.id)
        self.assertEqual(lead.status, "WON")
        self.assertEqual(lead.quotetask_quotation_id, str(self.base_invoice.id))
        self.assertEqual(lead.quotetask_quotation_number, self.base_invoice.doc_number)
        self.assertEqual(lead.quotetask_quotation_status, "PAID")

        audit = (
            self.db.query(AuditLog)
            .filter(AuditLog.action == "UPSELL_PROFORMA_CREATED")
            .order_by(AuditLog.id.desc())
            .first()
        )
        self.assertIsNotNone(audit)
        self.assertEqual(audit.entity_id, str(upsell.id))
        self.assertIn("Original licences: 40", audit.details)
        self.assertIn("Added licences: 5", audit.details)

        # Context now reflects the new additional purchase, but the active
        # subscription licences remain unchanged until Finance confirms payment.
        context = build_customer_upsell_context(self.db, self.customer)
        self.assertEqual(context["summary"]["originalEmployeeCount"], 40)
        self.assertEqual(context["summary"]["additionalEmployeeCount"], 5)
        self.assertEqual(context["summary"]["totalPurchasedEmployees"], 45)
        self.assertEqual(context["summary"]["activeEmployeeLicences"], 40)
        self.assertEqual(context["summary"]["totalPurchaseValue"], 53100.0)
        self.assertEqual(context["summary"]["totalPaidAmount"], 47200.0)
        self.assertEqual(context["summary"]["outstandingBalance"], 5900.0)
        self.assertEqual(len(context["history"]), 2)

    def test_upsell_creation_validation_rejects_invalid_requests(self):
        self._as(self.admin_user)
        base_payload = {
            "doc_type": "proforma",
            "customer_id": self.customer.id,
            "parent_quotation_id": self.base_invoice.id,
            "upsell_added_licences": 5,
            "customer_name": "Vinoth",
            "subtotal": 5000.0,
            "tax_total": 900.0,
            "grand_total": 5900.0,
            "line_items": [self._upsell_line_item(5)],
        }

        quotation = self._create_upsell_via_api(
            **{**base_payload, "doc_type": "quotation"}
        )
        self.assertEqual(quotation.status_code, 400, quotation.text)
        self.assertIn("Proforma", quotation.json()["detail"])

        no_customer = self._create_upsell_via_api(
            **{**base_payload, "customer_id": None}
        )
        self.assertEqual(no_customer.status_code, 400, no_customer.text)
        self.assertIn("existing customer", no_customer.json()["detail"].lower())

        no_licences = self._create_upsell_via_api(
            **{
                **base_payload,
                "upsell_added_licences": 0,
                "line_items": [
                    {"description": "WAHRMS Business", "qty": 480, "rate": 1000}
                ],
            }
        )
        self.assertEqual(no_licences.status_code, 400, no_licences.text)
        self.assertIn("licence count", no_licences.json()["detail"].lower())

        foreign_parent = self._create_upsell_via_api(
            **{**base_payload, "parent_quotation_id": 999999}
        )
        self.assertEqual(foreign_parent.status_code, 400, foreign_parent.text)

    def test_parent_document_is_locked_and_upsell_update_keeps_linkage(self):
        self._as(self.admin_user)
        created_response = self._create_upsell_via_api(added=5)
        self.assertEqual(created_response.status_code, 200, created_response.text)
        upsell_id = created_response.json()["document"]["rawId"]

        # The original purchase is now referenced as a parent and cannot be
        # edited. Use Finance (who can normally edit tax invoices) so the
        # parent-lock guard itself is exercised.
        self._as(self.finance_user)
        parent_update = self.client.put(
            f"/api/integrations/waquote/documents/{self.base_invoice.id}",
            json={
                "doc_type": "invoice",
                "doc_number": self.base_invoice.doc_number,
                "status": "issued",
                "payment_status": "paid",
                "customer_id": self.customer.id,
                "customer_name": "Vinoth",
                "company_name": "Elangovan & Brothers",
                "subtotal": 40000.0,
                "tax_total": 7200.0,
                "grand_total": 47200.0,
                "amount_paid": 47200.0,
                "line_items": [self._upsell_line_item(40)],
            },
        )
        self.assertEqual(parent_update.status_code, 409, parent_update.text)
        self.assertIn("Additional Purchase", parent_update.json()["detail"])

        # Upsell cannot be converted into another document type.
        convert_attempt = self.client.put(
            f"/api/integrations/waquote/documents/{upsell_id}",
            json={
                "doc_type": "quotation",
                "doc_number": "CHN/PI/2627/UP0001",
                "status": "issued",
                "payment_status": "unpaid",
                "customer_id": self.customer.id,
                "customer_name": "Vinoth",
                "subtotal": 5000.0,
                "tax_total": 900.0,
                "grand_total": 5900.0,
                "line_items": [self._upsell_line_item(5)],
            },
        )
        self.assertEqual(convert_attempt.status_code, 400, convert_attempt.text)

        # Editing the upsell refreshes only the added-licence count and never
        # allows source/parent/customer pointers to be hijacked.
        self._as(self.admin_user)
        updated = self.client.put(
            f"/api/integrations/waquote/documents/{upsell_id}",
            json={
                "doc_type": "proforma",
                "doc_number": "CHN/PI/2627/UP0001",
                "status": "issued",
                "payment_status": "unpaid",
                "customer_id": 999999,
                "lead_id": self.lead.id,
                "parent_quotation_id": 999999,
                "is_upsell": True,
                "source_quotation_id": self.base_invoice.id,
                "source_quotation_number": "HIJACKED",
                "upsell_added_licences": 8,
                "customer_name": "Vinoth",
                "company_name": "Elangovan & Brothers",
                "subtotal": 8000.0,
                "tax_total": 1440.0,
                "grand_total": 9440.0,
                "line_items": [self._upsell_line_item(8)],
            },
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        doc = updated.json()["document"]
        self.assertEqual(doc["upsellAddedLicences"], 8)
        stored = self._refresh(Quotation, upsell_id)
        self.assertTrue(stored.is_upsell)
        self.assertEqual(stored.customer_id, self.customer.id)
        self.assertEqual(stored.parent_quotation_id, self.base_invoice.id)
        self.assertEqual(stored.upsell_original_licences, 40)
        self.assertEqual(stored.upsell_added_licences, 8)
        self.assertIsNone(stored.source_quotation_id)
        self.assertIsNone(stored.source_quotation_number)

        # Setting is_upsell on an unrelated existing document is rejected.
        self._as(self.admin_user)
        original_quotation = Quotation(
            doc_type="quotation",
            doc_number="CHN/QT/2627/0001",
            status="issued",
            payment_status="unpaid",
            customer_id=self.customer.id,
            customer_name="Vinoth",
            grand_total=1000.0,
        )
        self.db.add(original_quotation)
        self.db.commit()
        self.db.refresh(original_quotation)
        flag_attempt = self.client.put(
            f"/api/integrations/waquote/documents/{original_quotation.id}",
            json={
                "doc_type": "quotation",
                "doc_number": original_quotation.doc_number,
                "status": "issued",
                "payment_status": "unpaid",
                "customer_id": self.customer.id,
                "customer_name": "Vinoth",
                "is_upsell": True,
                "grand_total": 1000.0,
                "line_items": [],
            },
        )
        self.assertEqual(flag_attempt.status_code, 400, flag_attempt.text)

    # ------------------------------------------------------------------
    # Finance payment isolation and activation
    # ------------------------------------------------------------------
    def test_finance_partial_payment_creates_separate_invoice_without_licence_activation(self):
        upsell = self._make_upsell_proforma(
            added=5, doc_number="CHN/PI/2627/UP2001"
        )
        handoff = self._select_bank_transfer(upsell)
        self.assertEqual(handoff.quotation_id, upsell.id)
        self.assertEqual(handoff.proforma_id, upsell.id)
        self.assertEqual(handoff.licence_count, 5)
        self.assertEqual(handoff.customer_id, self.customer.id)

        response = self._confirm(
            handoff.id, 2000.0, "CHN/INV/2627/UP2001"
        )
        self.assertEqual(response.status_code, 200, response.text)

        self.db.expire_all()
        upsell_after = self._refresh(Quotation, upsell.id)
        self.assertEqual(upsell_after.payment_status, "partial")
        self.assertEqual(upsell_after.amount_paid, 2000.0)

        # A separate tax invoice is created for this upsell Proforma only.
        upsell_invoice = (
            self.db.query(Quotation)
            .filter(
                Quotation.source_quotation_id == upsell.id,
                Quotation.doc_type == "invoice",
            )
            .one()
        )
        self.assertEqual(upsell_invoice.doc_number, "CHN/INV/2627/UP2001")
        self.assertTrue(upsell_invoice.is_upsell)
        self.assertEqual(upsell_invoice.parent_quotation_id, self.base_invoice.id)
        self.assertEqual(upsell_invoice.customer_id, self.customer.id)
        self.assertEqual(upsell_invoice.grand_total, 5900.0)
        self.assertEqual(upsell_invoice.amount_paid, 2000.0)
        self.assertEqual(upsell_invoice.payment_status, "partial")

        # The original paid invoice and the original lead mirrors are intact.
        original = self._refresh(Quotation, self.base_invoice.id)
        self.assertEqual(original.payment_status, "paid")
        self.assertEqual(original.amount_paid, 47200.0)
        self.assertEqual(original.grand_total, 47200.0)
        lead = self._refresh(Lead, self.lead.id)
        self.assertEqual(lead.status, "WON")
        self.assertEqual(lead.quotetask_quotation_id, str(self.base_invoice.id))
        self.assertEqual(lead.quotetask_quotation_number, self.base_invoice.doc_number)
        self.assertEqual(lead.quotetask_quotation_status, "PAID")

        # Finance ledger row references its own invoice and Proforma.
        payment = (
            self.db.query(Payment)
            .filter(Payment.finance_handoff_id == handoff.id)
            .one()
        )
        self.assertEqual(payment.invoice_id, upsell_invoice.id)
        self.assertEqual(payment.proforma_id, upsell.id)
        self.assertEqual(payment.amount, 2000.0)

        # Partial payment must not activate the additional employee licences.
        subscription = self._refresh(CustomerSubscription, self.subscription.id)
        self.assertEqual(subscription.licence_count, 40)
        self.assertEqual(subscription.total_amount, 47200.0)
        self.assertEqual(
            self.db.query(SubscriptionHistory)
            .filter(SubscriptionHistory.customer_id == self.customer.id)
            .count(),
            0,
        )

    def test_finance_full_payment_increments_subscription_idempotently(self):
        upsell = self._make_upsell_proforma(
            added=5, doc_number="CHN/PI/2627/UP2002"
        )
        handoff = self._select_bank_transfer(upsell)
        response = self._confirm(
            handoff.id, 5900.0, "CHN/INV/2627/UP2002"
        )
        self.assertEqual(response.status_code, 200, response.text)

        self.db.expire_all()
        upsell_invoice = (
            self.db.query(Quotation)
            .filter(
                Quotation.source_quotation_id == upsell.id,
                Quotation.doc_type == "invoice",
            )
            .one()
        )
        self.assertTrue(upsell_invoice.is_upsell)
        self.assertEqual(upsell_invoice.parent_quotation_id, self.base_invoice.id)
        self.assertEqual(upsell_invoice.payment_status, "paid")
        self.assertEqual(upsell_invoice.amount_paid, 5900.0)

        subscription = self._refresh(CustomerSubscription, self.subscription.id)
        self.assertEqual(subscription.licence_count, 45)
        self.assertEqual(subscription.subscription_amount, 45000.0)
        self.assertEqual(subscription.tax_amount, 8100.0)
        self.assertEqual(subscription.total_amount, 53100.0)
        self.assertEqual(
            self.db.query(CustomerSubscription)
            .filter(CustomerSubscription.customer_id == self.customer.id)
            .count(),
            1,
        )
        histories = (
            self.db.query(SubscriptionHistory)
            .filter(SubscriptionHistory.customer_id == self.customer.id)
            .all()
        )
        self.assertEqual(len(histories), 1)
        history = histories[0]
        self.assertEqual(history.action_type, "UPGRADE")
        self.assertEqual(
            history.details["source"], "UPSELL_ADDITIONAL_PURCHASE"
        )
        self.assertEqual(history.details["upsell_finance_handoff_id"], handoff.id)
        self.assertEqual(history.details["proforma_id"], upsell.id)
        self.assertEqual(history.details["added_licences"], 5)
        self.assertEqual(history.details["old_licence_count"], 40)
        self.assertEqual(history.details["new_licence_count"], 45)

        # Retrying the activation helper must be idempotent for this handoff.
        reloaded_handoff = self._refresh(FinanceHandoff, handoff.id)
        FinanceService.ensure_subscription_for_handoff(
            self.db, reloaded_handoff, performed_by_id=self.finance_user.id
        )
        self.db.commit()
        self.db.expire_all()
        subscription = self._refresh(CustomerSubscription, self.subscription.id)
        self.assertEqual(subscription.licence_count, 45)
        self.assertEqual(subscription.total_amount, 53100.0)
        self.assertEqual(
            self.db.query(SubscriptionHistory)
            .filter(SubscriptionHistory.customer_id == self.customer.id)
            .count(),
            1,
        )
        # Context now reports the confirmed additional licences as active.
        context = build_customer_upsell_context(self.db, self.customer)
        self.assertEqual(context["summary"]["originalEmployeeCount"], 40)
        self.assertEqual(context["summary"]["additionalEmployeeCount"], 5)
        self.assertEqual(context["summary"]["totalPurchasedEmployees"], 45)
        self.assertEqual(context["summary"]["activeEmployeeLicences"], 45)
        self.assertEqual(context["summary"]["totalPurchaseValue"], 53100.0)
        self.assertEqual(context["summary"]["totalPaidAmount"], 53100.0)
        self.assertEqual(context["summary"]["outstandingBalance"], 0.0)

        # Original invoice was never mutated.
        original = self._refresh(Quotation, self.base_invoice.id)
        self.assertEqual(original.payment_status, "paid")
        self.assertEqual(original.amount_paid, 47200.0)
        self.assertEqual(original.grand_total, 47200.0)

    def test_finance_full_payment_creates_fallback_subscription_when_missing(self):
        # Remove the customer's existing contract to exercise the fallback.
        self.db.query(SubscriptionHistory).filter(
            SubscriptionHistory.customer_id == self.customer.id
        ).delete()
        self.db.delete(self.subscription)
        self.db.commit()

        upsell = self._make_upsell_proforma(
            added=3, doc_number="CHN/PI/2627/UP2003"
        )
        handoff = self._select_bank_transfer(upsell)
        response = self._confirm(
            handoff.id, 3540.0, "CHN/INV/2627/UP2003"
        )
        self.assertEqual(response.status_code, 200, response.text)

        self.db.expire_all()
        subscriptions = (
            self.db.query(CustomerSubscription)
            .filter(CustomerSubscription.customer_id == self.customer.id)
            .all()
        )
        self.assertEqual(len(subscriptions), 1)
        created = subscriptions[0]
        self.assertEqual(created.licence_count, 3)
        self.assertEqual(created.status, "ACTIVE")
        self.assertEqual(created.finance_handoff_id, handoff.id)
        self.assertEqual(created.total_amount, 3540.0)
        history = (
            self.db.query(SubscriptionHistory)
            .filter(SubscriptionHistory.subscription_id == created.id)
            .one()
        )
        self.assertEqual(history.action_type, "CREATE")
        self.assertEqual(
            history.details["source"], "UPSELL_ADDITIONAL_PURCHASE"
        )
        self.assertEqual(history.details["upsell_finance_handoff_id"], handoff.id)
        self.assertEqual(history.details["added_licences"], 3)

    def test_finance_confirmation_rejects_invoice_number_collision_with_parent(self):
        upsell = self._make_upsell_proforma(
            added=2, doc_number="CHN/PI/2627/UP2004"
        )
        handoff = self._select_bank_transfer(upsell)
        response = self._confirm(
            handoff.id, 2360.0, self.base_invoice.doc_number
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("Invoice number", response.json()["detail"])

        self.db.expire_all()
        original = self._refresh(Quotation, self.base_invoice.id)
        self.assertEqual(original.payment_status, "paid")
        self.assertEqual(original.amount_paid, 47200.0)
        self.assertEqual(original.grand_total, 47200.0)
        self.assertEqual(
            self.db.query(Quotation)
            .filter(
                Quotation.source_quotation_id == upsell.id,
                Quotation.doc_type == "invoice",
            )
            .count(),
            0,
        )

    # ------------------------------------------------------------------
    # ERP webhook isolation and payment history lookups
    # ------------------------------------------------------------------
    def test_erp_webhook_upsell_is_idempotent_and_isolated(self):
        upsell = self._make_upsell_proforma(
            added=4,
            doc_number="CHN/PI/2627/UP2005",
            subtotal=4000.0,
            tax_total=720.0,
            grand_total=4720.0,
            external_proforma_id="ERP-UP-2005",
            line_items=[self._upsell_line_item(4)],
        )
        webhook_payload = {
            "event": "payment.success",
            "data": {
                "document": {
                    "id": "ERP-UP-2005",
                    "number": upsell.doc_number,
                    "paymentStatus": "PAID",
                },
                "payment": {
                    "id": "EXT-TXN-UP2005",
                    "transactionId": "TXN-UP-2005",
                    "amount": 4720.0,
                    "method": "UPI",
                    "paymentDate": "2026-12-02T11:00:00+05:30",
                    "bankName": "HDFC Bank",
                },
            },
        }
        first = self.client.post(
            "/api/integrations/proforma/payments/webhook",
            json=webhook_payload,
            headers=self.integration_headers,
        )
        second = self.client.post(
            "/api/integrations/proforma/payments/webhook",
            json=webhook_payload,
            headers=self.integration_headers,
        )
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["status"], "processed")
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.json()["status"], "duplicate")

        self.db.expire_all()
        upsell_after = self._refresh(Quotation, upsell.id)
        self.assertEqual(upsell_after.payment_status, "paid")
        self.assertEqual(upsell_after.amount_paid, 4720.0)

        upsell_payments = (
            self.db.query(Payment)
            .filter(Payment.proforma_id == upsell.id)
            .all()
        )
        self.assertEqual(len(upsell_payments), 1)
        payment = upsell_payments[0]
        self.assertEqual(payment.amount, 4720.0)
        self.assertEqual(payment.invoice_id, upsell.id)
        self.assertEqual(payment.proforma_id, upsell.id)
        self.assertEqual(payment.transaction_reference, "TXN-UP-2005")

        # Only the upsell handoff is created; it points at the upsell Proforma
        # and carries only the added licences.
        handoff = (
            self.db.query(FinanceHandoff)
            .filter(FinanceHandoff.proforma_id == upsell.id)
            .one()
        )
        self.assertEqual(handoff.quotation_id, upsell.id)
        self.assertEqual(handoff.quotation_number, upsell.doc_number)
        self.assertEqual(handoff.licence_count, 4)
        self.assertEqual(handoff.customer_id, self.customer.id)
        self.assertEqual(handoff.status, "PAID")

        # Original invoice, lead status and lead legacy mirrors are untouched.
        original = self._refresh(Quotation, self.base_invoice.id)
        self.assertEqual(original.payment_status, "paid")
        self.assertEqual(original.amount_paid, 47200.0)
        lead = self._refresh(Lead, self.lead.id)
        self.assertEqual(lead.status, "WON")
        self.assertEqual(lead.quotetask_quotation_id, str(self.base_invoice.id))
        self.assertEqual(lead.quotetask_quotation_number, self.base_invoice.doc_number)
        self.assertEqual(lead.quotetask_quotation_status, "PAID")

        # Subscription increment happens once, even after the duplicate event.
        subscription = self._refresh(CustomerSubscription, self.subscription.id)
        self.assertEqual(subscription.licence_count, 44)
        self.assertEqual(subscription.total_amount, 51920.0)
        self.assertEqual(
            self.db.query(SubscriptionHistory)
            .filter(
                SubscriptionHistory.customer_id == self.customer.id,
                SubscriptionHistory.action_type == "UPGRADE",
            )
            .count(),
            1,
        )

        # Payment history and document lookups resolve rows linked only by
        # invoice_id or proforma_id.
        history = ProformaPaymentService.payment_history(
            self.db, upsell_after
        )
        self.assertEqual(history["payment_count"], 1)
        self.assertEqual(history["payments"][0]["payment_id"], payment.id)
        self.assertEqual(history["payments"][0]["transaction_id"], "TXN-UP-2005")

        self._as(self.admin_user)
        detail = self.client.get(
            f"/api/integrations/waquote/documents/{upsell.id}"
        )
        self.assertEqual(detail.status_code, 200, detail.text)
        detail_doc = detail.json()["document"]
        self.assertEqual(len(detail_doc["payments"]), 1)
        self.assertEqual(detail_doc["payments"][0]["id"], payment.id)
        self.assertTrue(detail_doc["isUpsell"])
        self.assertEqual(detail_doc["parentQuotationId"], self.base_invoice.id)

        invoice_detail = FinanceService.get_invoice_detail(self.db, upsell.id)
        # The upsell row is a proforma, not a tax invoice, so FinanceInvoice
        # detail intentionally returns None; payment history is still exposed
        # through the Proforma history/context APIs.
        self.assertIsNone(invoice_detail)

        context = build_customer_upsell_context(
            self.db, self.customer, include_payment_notes=True
        )
        self.assertEqual(len(context["payments"]), 2)
        self.assertEqual(context["summary"]["activeEmployeeLicences"], 44)
        self.assertEqual(context["summary"]["additionalEmployeeCount"], 4)
        self.assertEqual(context["summary"]["totalPurchaseValue"], 51920.0)
        self.assertEqual(context["summary"]["totalPaidAmount"], 51920.0)
        self.assertEqual(context["summary"]["outstandingBalance"], 0.0)

    # ------------------------------------------------------------------
    # Upsell Revenue classification
    # ------------------------------------------------------------------
    def test_revenue_classifies_upsell_invoice_separately_from_base_sale(self):
        # Base deal handoff + a confirmed upsell invoice through Finance flow.
        base_handoff = FinanceHandoff(
            lead_id=self.lead.id,
            customer_id=self.customer.id,
            quotation_id=self.base_invoice.id,
            quotation_number=self.base_invoice.doc_number,
            proforma_id=None,
            proforma_number=None,
            customer_name="Vinoth",
            company_name="Elangovan & Brothers",
            sales_employee_id=self.sales_emp.id,
            sales_employee_name=self.sales_emp.name,
            final_amount=47200.0,
            paid_amount=47200.0,
            status="PAID",
            payment_status="PAID",
            payment_mode="BANK_TRANSFER",
            invoice_number=self.base_invoice.doc_number,
            payment_date=datetime.utcnow() - timedelta(days=29),
            finance_verification_status="VERIFIED",
            support_conversion_status="READY",
        )
        self.db.add(base_handoff)
        self.db.commit()

        upsell = self._make_upsell_proforma(
            added=5, doc_number="CHN/PI/2627/UP2006"
        )
        handoff = self._select_bank_transfer(upsell)
        response = self._confirm(
            handoff.id, 5900.0, "CHN/INV/2627/UP2006"
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.db.expire_all()

        generator = RevenueService.get_won_sales_transactions(self.db)
        transactions = list(generator)
        self.assertEqual(len(transactions), 2)
        base_tx = next(tx for tx in transactions if not tx["is_upsell"])
        upsell_tx = next(tx for tx in transactions if tx["is_upsell"])
        self.assertEqual(base_tx["deal_key"], f"lead_{self.lead.id}")
        self.assertEqual(base_tx["amount"], 47200.0)
        self.assertEqual(base_tx["salesperson_id"], self.sales_emp.id)
        self.assertEqual(
            upsell_tx["deal_key"], f"upsell_invoice_{upsell_tx['invoice_id']}"
        )
        self.assertNotEqual(upsell_tx["deal_key"], base_tx["deal_key"])
        self.assertEqual(upsell_tx["amount"], 5900.0)
        self.assertEqual(upsell_tx["collected_amount"], 5900.0)
        self.assertEqual(upsell_tx["salesperson_id"], self.sales_emp.id)
        self.assertEqual(upsell_tx["parent_quotation_id"], self.base_invoice.id)
        self.assertEqual(upsell_tx["upsell_added_licences"], 5)

        summary = RevenueService.get_sales_summary(self.db)
        self.assertEqual(summary["total_revenue"], 53100.0)
        self.assertEqual(summary["collected_revenue"], 53100.0)
        self.assertEqual(summary["upsell_revenue"], 5900.0)
        self.assertEqual(summary["upsell_collected_revenue"], 5900.0)
        self.assertEqual(summary["upsell_transactions_count"], 1)
        self.assertEqual(summary["upsell_deals_count"], 1)
        self.assertEqual(summary["upsell_payments_count"], 1)

        # Dashboard API exposes the top-level upsell revenue summary used by
        # the Dashboard card.
        self._as(self.admin_user)
        dashboard_response = self.client.get("/api/reports/dashboard")
        self.assertEqual(
            dashboard_response.status_code, 200, dashboard_response.text
        )
        dashboard = dashboard_response.json()
        self.assertIn("upsell_revenue", dashboard)
        upsell_revenue = dashboard["upsell_revenue"]
        self.assertEqual(upsell_revenue["total_revenue"], 5900.0)
        self.assertEqual(upsell_revenue["collected_revenue"], 5900.0)
        self.assertEqual(upsell_revenue["transactions_count"], 1)
        self.assertEqual(upsell_revenue["deals_count"], 1)
        self.assertEqual(upsell_revenue["payments_count"], 1)

        # Sales Revenue report exposes the same upsell KPI in its kpis block.
        revenue_response = self.client.get("/api/reports/sales-revenue")
        self.assertEqual(
            revenue_response.status_code, 200, revenue_response.text
        )
        revenue_kpi = revenue_response.json()["kpis"]["upsell_revenue"]
        self.assertEqual(revenue_kpi["raw_val"], 0.06)
        self.assertEqual(revenue_kpi["transactions_count"], 1)
        self.assertEqual(revenue_kpi["deals_count"], 1)
        self.assertEqual(revenue_kpi["payments_count"], 1)

        # The base sale remains counted once in total revenue and totals
        # include the additional purchase in the same overall figure.
        self.assertEqual(summary["converted_count"], 2)

    def test_upsell_inherits_parent_sales_attribution_when_lead_unassigned(self):
        base_handoff = FinanceHandoff(
            lead_id=self.lead.id,
            customer_id=self.customer.id,
            quotation_id=self.base_invoice.id,
            quotation_number=self.base_invoice.doc_number,
            proforma_id=None,
            proforma_number=None,
            customer_name="Vinoth",
            company_name="Elangovan & Brothers",
            sales_employee_id=self.sales_emp.id,
            sales_employee_name=self.sales_emp.name,
            final_amount=47200.0,
            paid_amount=47200.0,
            status="PAID",
            payment_status="PAID",
            payment_mode="BANK_TRANSFER",
            invoice_number=self.base_invoice.doc_number,
            payment_date=datetime.utcnow() - timedelta(days=29),
            finance_verification_status="VERIFIED",
            support_conversion_status="READY",
        )
        self.db.add(base_handoff)
        # Converted lead no longer actively assigned to a Sales employee.
        self.lead.assigned_to = None
        self.db.commit()

        upsell = self._make_upsell_proforma(
            added=5, doc_number="CHN/PI/2627/UP2007"
        )
        # Admin (not Sales) creates the Additional Purchase handoff.
        handoff = self._select_bank_transfer(upsell, as_user=self.admin_user)
        self.assertEqual(handoff.sales_employee_id, self.sales_emp.id)
        self.assertEqual(handoff.sales_employee_name, self.sales_emp.name)

        confirm = self._confirm(
            handoff.id, 5900.0, "CHN/INV/2627/UP2007"
        )
        self.assertEqual(confirm.status_code, 200, confirm.text)
        self.db.expire_all()

        upsell_invoice = (
            self.db.query(Quotation)
            .filter(
                Quotation.source_quotation_id == upsell.id,
                Quotation.doc_type == "invoice",
            )
            .one()
        )
        # Simulate legacy data already attributed to Admin (prepared_by
        # "admin" matches the admin employee's name) with an unmatched lead.
        handoff = self._refresh(FinanceHandoff, handoff.id)
        handoff.sales_employee_id = self.admin_emp.id
        handoff.sales_employee_name = self.admin_emp.name
        upsell_invoice.prepared_by = "admin"
        self.db.commit()

        transactions = list(RevenueService.get_won_sales_transactions(self.db))
        upsell_tx = next(tx for tx in transactions if tx["is_upsell"])
        self.assertEqual(upsell_tx["amount"], 5900.0)
        self.assertEqual(upsell_tx["salesperson_id"], self.sales_emp.id)

        # Strict Sales-roster reporting (own/team scope) must include the
        # upsell under the parent deal's Sales owner instead of dropping it.
        summary = RevenueService.get_sales_summary(
            self.db,
            employee_ids_filter=[self.sales_emp.id],
            include_unassigned=False,
        )
        self.assertEqual(summary["total_revenue"], 53100.0)
        self.assertEqual(summary["upsell_revenue"], 5900.0)
        self.assertEqual(summary["upsell_transactions_count"], 1)
        self.assertEqual(summary["upsell_payments_count"], 1)

        self._as(self.admin_user)
        revenue_response = self.client.get("/api/reports/sales-revenue")
        self.assertEqual(
            revenue_response.status_code, 200, revenue_response.text
        )
        kpis = revenue_response.json()["kpis"]
        self.assertEqual(kpis["upsell_revenue"]["raw_val"], 0.06)
        self.assertEqual(kpis["upsell_revenue"]["transactions_count"], 1)

    def test_erp_webhook_upsell_inherits_parent_sales_when_lead_unassigned(self):
        base_handoff = FinanceHandoff(
            lead_id=self.lead.id,
            customer_id=self.customer.id,
            quotation_id=self.base_invoice.id,
            quotation_number=self.base_invoice.doc_number,
            proforma_id=None,
            proforma_number=None,
            customer_name="Vinoth",
            company_name="Elangovan & Brothers",
            sales_employee_id=self.sales_emp.id,
            sales_employee_name=self.sales_emp.name,
            final_amount=47200.0,
            paid_amount=47200.0,
            status="PAID",
            payment_status="PAID",
            payment_mode="BANK_TRANSFER",
            invoice_number=self.base_invoice.doc_number,
            payment_date=datetime.utcnow() - timedelta(days=29),
            finance_verification_status="VERIFIED",
            support_conversion_status="READY",
        )
        self.db.add(base_handoff)
        self.lead.assigned_to = None
        self.db.commit()

        upsell = self._make_upsell_proforma(
            added=4,
            doc_number="CHN/PI/2627/UP2008",
            subtotal=4000.0,
            tax_total=720.0,
            grand_total=4720.0,
            external_proforma_id="ERP-UP-2008",
            line_items=[self._upsell_line_item(4)],
        )
        response = self.client.post(
            "/api/integrations/proforma/payments/webhook",
            json={
                "event": "payment.success",
                "data": {
                    "document": {
                        "id": "ERP-UP-2008",
                        "number": upsell.doc_number,
                        "paymentStatus": "PAID",
                    },
                    "payment": {
                        "id": "EXT-TXN-UP2008",
                        "transactionId": "TXN-UP-2008",
                        "amount": 4720.0,
                        "method": "UPI",
                        "paymentDate": "2026-12-02T11:00:00+05:30",
                        "bankName": "HDFC Bank",
                    },
                },
            },
            headers=self.integration_headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "processed")

        self.db.expire_all()
        handoff = (
            self.db.query(FinanceHandoff)
            .filter(FinanceHandoff.proforma_id == upsell.id)
            .one()
        )
        self.assertEqual(handoff.sales_employee_id, self.sales_emp.id)
        self.assertEqual(handoff.sales_employee_name, self.sales_emp.name)
        self.assertEqual(handoff.status, "PAID")

    def test_second_proforma_payment_creates_separate_invoice_and_counts_both_payments(self):
        base_proforma = Quotation(
            doc_type="proforma",
            doc_number="CHN/PI/2627/0008",
            status="issued",
            payment_status="paid",
            lead_id=self.lead.id,
            customer_id=self.customer.id,
            customer_name="Vinoth",
            company_name="Elangovan & Brothers",
            phone="9043799530",
            email="vinoth@example.test",
            address="12 Mount Road, Chennai",
            state="Tamil Nadu",
            state_code="33",
            selected_bundle="hr_atm",
            product_category="wahrms",
            subtotal=40000.0,
            cgst=3600.0,
            sgst=3600.0,
            tax_total=7200.0,
            grand_total=47200.0,
            amount_paid=47200.0,
            issue_date=datetime.utcnow() - timedelta(days=31),
            line_items=self.base_invoice.line_items,
        )
        self.db.add(base_proforma)
        self.db.flush()
        base_proforma_id = base_proforma.id
        self.base_invoice.source_quotation_id = base_proforma_id
        self.base_invoice.source_quotation_number = base_proforma.doc_number

        second_proforma = Quotation(
            doc_type="proforma",
            doc_number="CHN/PI/2627/0030",
            status="issued",
            payment_status="unpaid",
            lead_id=self.lead.id,
            customer_id=self.customer.id,
            customer_name="Vinoth",
            company_name="Elangovan & Brothers",
            phone="9043799530",
            email="vinoth@example.test",
            address="12 Mount Road, Chennai",
            state="Tamil Nadu",
            state_code="33",
            selected_bundle="hr_atm",
            product_category="wahrms",
            is_upsell=False,
            subtotal=5000.0,
            cgst=450.0,
            sgst=450.0,
            tax_total=900.0,
            grand_total=5900.0,
            amount_paid=0.0,
            issue_date=datetime.utcnow(),
            line_items=[self._upsell_line_item(5)],
        )
        self.db.add(second_proforma)
        self.db.commit()
        second_proforma_id = second_proforma.id
        base_invoice_id = self.base_invoice.id

        handoff = self._select_bank_transfer(second_proforma)
        self.assertEqual(handoff.proforma_id, second_proforma_id)
        handoff_id = handoff.id
        response = self._confirm(handoff_id, 5900.0, "CHN/INV/26/0012")
        self.assertEqual(response.status_code, 200, response.text)
        self.db.expire_all()

        # The original base invoice stays completely untouched.
        original = self._refresh(Quotation, base_invoice_id)
        self.assertEqual(original.doc_number, "CHN/INV/26/0001")
        self.assertEqual(original.grand_total, 47200.0)
        self.assertEqual(original.amount_paid, 47200.0)
        self.assertEqual(original.payment_status, "paid")
        self.assertEqual(original.source_quotation_id, base_proforma_id)

        # The second Proforma gets its own invoice with its own line items.
        second_invoice = (
            self.db.query(Quotation)
            .filter(
                Quotation.source_quotation_id == second_proforma_id,
                Quotation.doc_type == "invoice",
            )
            .one()
        )
        self.assertNotEqual(second_invoice.id, base_invoice_id)
        self.assertEqual(second_invoice.doc_number, "CHN/INV/26/0012")
        self.assertEqual(second_invoice.grand_total, 5900.0)
        self.assertEqual(second_invoice.amount_paid, 5900.0)
        self.assertEqual(second_invoice.payment_status, "paid")
        self.assertEqual(
            second_invoice.line_items, [self._upsell_line_item(5)]
        )
        self.assertFalse(second_invoice.is_upsell)

        payment = (
            self.db.query(Payment)
            .filter(Payment.finance_handoff_id == handoff_id)
            .one()
        )
        self.assertEqual(payment.invoice_id, second_invoice.id)
        self.assertEqual(payment.proforma_id, second_proforma_id)
        self.assertEqual(payment.amount, 5900.0)

        summary = RevenueService.get_sales_summary(self.db)
        self.assertEqual(summary["total_revenue"], 53100.0)
        self.assertEqual(summary["collected_revenue"], 53100.0)
        self.assertEqual(summary["successful_payments_count"], 2)
        self.assertEqual(summary["upsell_revenue"], 0.0)

        self._as(self.admin_user)
        revenue_response = self.client.get("/api/reports/sales-revenue")
        self.assertEqual(
            revenue_response.status_code, 200, revenue_response.text
        )
        report = revenue_response.json()
        self.assertEqual(report["kpis"]["total_revenue"]["raw_val"], 0.53)
        self.assertEqual(report["kpis"]["total_revenue"]["payments_count"], 2)
        won_rows = [
            row for row in report["deals_details"] if row["origin"] != "PIPELINE"
        ]
        self.assertEqual(len(won_rows), 1)
        self.assertEqual(won_rows[0]["raw_amount"], 53100.0)
        self.assertEqual(
            set(won_rows[0]["invoice_ids"]),
            {base_invoice_id, second_invoice.id},
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
