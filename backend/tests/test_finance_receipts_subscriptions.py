"""Finance receipts and subscriptions must reconcile with the workflow.

Regression coverage for the audit findings where the Payments page and revenue
reports read only the (empty) Payment ledger while the Finance dashboard
counted verified workflow invoices/handoffs, and where converted deals never
appeared on the Subscriptions page.
"""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import models  # noqa: E402,F401 - registers every table on Base.metadata
from database import Base  # noqa: E402
from models.customer import Customer  # noqa: E402
from models.finance import (  # noqa: E402
    CustomerSubscription,
    Payment,
    SubscriptionHistory,
)
from models.lead import Lead  # noqa: E402
from models.workflow import FinanceHandoff  # noqa: E402
from services.finance_service import FinanceService  # noqa: E402


class FinanceReceiptsSubscriptionsTests(unittest.TestCase):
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

        self.customer = Customer(
            company_name="Receipt Test Co",
            contact_name="Receipt Test",
            phone="9000011111",
            email="receipts@example.com",
        )
        self.db.add(self.customer)
        self.db.commit()
        self.db.refresh(self.customer)

        self.lead = Lead(
            name="Receipt Test",
            phone="9000011111",
            company="Receipt Test Co",
            status="WON",
        )
        self.db.add(self.lead)
        self.db.commit()
        self.db.refresh(self.lead)
        self.customer.converted_from_lead = self.lead.id
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _paid_handoff(
        self,
        *,
        payment_status="PAID",
        status="PAID",
        amount=118000.0,
        invoice_number="CHN/INV/26/0001",
    ):
        handoff = FinanceHandoff(
            lead_id=self.lead.id,
            customer_id=self.customer.id,
            customer_name=self.customer.contact_name,
            company_name=self.customer.company_name,
            final_amount=amount,
            paid_amount=amount,
            status=status,
            payment_status=payment_status,
            payment_mode="BANK_TRANSFER",
            invoice_number=invoice_number,
            bank_reference="UTR-RECEIPT-1",
            payment_date=datetime(2026, 5, 10, 10, 30, 0),
            confirmed_at=datetime(2026, 5, 10, 10, 30, 0),
            finance_verification_status="VERIFIED",
            sales_employee_id=None,
        )
        self.db.add(handoff)
        self.db.commit()
        self.db.refresh(handoff)
        return handoff

    def test_legacy_paid_handoff_appears_in_payments_and_revenue(self):
        handoff = self._paid_handoff()

        listing = FinanceService.list_payments(self.db)
        self.assertEqual(listing["total"], 1)
        item = listing["items"][0]
        self.assertEqual(item["source"], "WORKFLOW_HANDOFF")
        self.assertEqual(item["finance_handoff_id"], handoff.id)
        self.assertEqual(item["status"], "PAID")
        self.assertEqual(item["amount"], 118000.0)

        report = FinanceService.get_revenue_report(
            self.db,
            "monthly",
            start_date=datetime(2026, 5, 1),
            end_date=datetime(2026, 5, 31, 23, 59, 59),
        )
        self.assertEqual(report["total_revenue"], 118000.0)
        self.assertEqual(report["rows"][0]["month"], "2026-05")

    def test_ledger_row_supersedes_the_legacy_handoff_receipt(self):
        handoff = self._paid_handoff()
        self.db.add(
            Payment(
                payment_number="PAY-2026-0001",
                customer_id=self.customer.id,
                finance_handoff_id=handoff.id,
                lead_id=self.lead.id,
                amount=118000.0,
                currency="INR",
                payment_method="BANK_TRANSFER",
                payment_type="MANUAL",
                status="PAID",
                payment_date=datetime(2026, 5, 10, 10, 30, 0),
            )
        )
        self.db.commit()

        listing = FinanceService.list_payments(self.db)
        self.assertEqual(listing["total"], 1, "A linked receipt must not repeat")
        self.assertEqual(listing["items"][0]["source"], "LEDGER")

        report = FinanceService.get_revenue_report(
            self.db,
            "monthly",
            start_date=datetime(2026, 5, 1),
            end_date=datetime(2026, 5, 31, 23, 59, 59),
        )
        self.assertEqual(report["total_revenue"], 118000.0)

    def test_listing_subscriptions_backfills_paid_handoffs_once(self):
        handoff = self._paid_handoff()

        first = FinanceService.list_subscriptions(self.db)
        self.assertEqual(first["total"], 1)
        item = first["items"][0]
        self.assertTrue(item["subscription_number"].startswith("SUB-2026-"))
        self.assertEqual(item["total_amount"], 118000.0)
        self.assertAlmostEqual(item["subscription_amount"], 100000.0, places=2)
        self.assertAlmostEqual(item["tax_amount"], 18000.0, places=2)
        self.assertEqual(item["status"], "ACTIVE")

        subscription = (
            self.db.query(CustomerSubscription)
            .filter(CustomerSubscription.finance_handoff_id == handoff.id)
            .one()
        )
        histories = (
            self.db.query(SubscriptionHistory)
            .filter(SubscriptionHistory.subscription_id == subscription.id)
            .all()
        )
        self.assertEqual(len(histories), 1)
        self.assertEqual(histories[0].action_type, "CREATE")

        # A second page load must reuse the same contract.
        second = FinanceService.list_subscriptions(self.db)
        self.assertEqual(second["total"], 1)
        self.assertEqual(
            self.db.query(CustomerSubscription).count(),
            1,
            "Backfill must be idempotent",
        )

    def test_partially_paid_handoff_does_not_create_active_subscription(self):
        handoff = self._paid_handoff(payment_status="PARTIALLY_PAID")

        subscription = FinanceService.ensure_subscription_for_handoff(
            self.db, handoff
        )
        self.assertIsNone(subscription)
        self.assertEqual(self.db.query(CustomerSubscription).count(), 0)

    def test_ensure_subscription_is_idempotent_when_called_directly(self):
        handoff = self._paid_handoff()

        first = FinanceService.ensure_subscription_for_handoff(self.db, handoff)
        second = FinanceService.ensure_subscription_for_handoff(self.db, handoff)
        self.db.commit()

        self.assertIsNotNone(first)
        self.assertEqual(first.id, second.id)
        self.assertEqual(self.db.query(CustomerSubscription).count(), 1)


if __name__ == "__main__":
    unittest.main()
