"""Finance-confirmed WON deals awaiting an explicit Sales -> Support conversion.

Nine isolated in-memory SQLite scenarios map 1:1 to the requested behaviour:

1. Finance confirmation marks the lead WON, keeps the Sales owner and creates
   no Support handoff, assignment or onboarding notification.
2. The persistent Sales notification uses the exact required title/message and
   reaches only the responsible Sales owner and their Sales Manager.
3. The notification stays unread (and visible in the notification centre)
   across repeated fetches/re-login until the explicit conversion succeeds.
4. The Sales pending-conversion queue is complete and scoped to the owner,
   their Sales Manager and Admins; Support/other Sales users cannot see it.
5. Support cannot see the customer in assigned leads, assignments or onboarding
   notifications before Sales converts the deal.
6. Conversion is blocked until Finance has fully verified a paid WON deal.
7. Only the responsible Sales owner, their Sales Manager or an Admin may
   convert; other Sales users, Support and Finance are rejected.
8. Conversion is idempotent, creates exactly one Support handoff and completes
   the persistent Sales notification only after success.
9. Payment history/audit is preserved, and a later Support status update never
   overwrites the Sales status, Sales owner or Finance payment snapshot.
"""

import os
import sys
import unittest
from datetime import datetime

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models  # noqa: F401 - registers every model on Base.metadata
from database import Base
from models.audit_log import AuditLog
from models.customer import Customer
from models.employee import Employee
from models.finance import CustomerSubscription, Payment, SubscriptionHistory
from models.lead import Lead, LeadStatusHistory
from models.notification import Notification
from models.user import User
from models.workflow import FinanceHandoff, SupportHandoff
from routers.leads import get_support_assigned_leads
from routers.notifications import get_notifications
from routers.workflow import list_pending_support_conversions
from services.sales_conversion_notifications import (
    PAYMENT_CONFIRMED_WON_MESSAGE,
    PAYMENT_CONFIRMED_WON_TITLE,
    PAYMENT_CONFIRMED_WON_TYPE,
)
from services.workflow_service import WorkflowService


class PaymentConfirmedWonConversionTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        Session = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)
        self.db = Session()
        self._phone_counter = 9700000000

        self.admin_user, self.admin_emp = self._make_person(
            "pcw_admin", "ADMIN", "ADMINISTRATION"
        )
        self.sales_manager_user, self.sales_manager_emp = self._make_person(
            "pcw_sales_mgr", "SALES_MANAGER", "SALES"
        )
        self.sales_exec_user, self.sales_exec_emp = self._make_person(
            "pcw_sales_exec",
            "SALES_EXECUTIVE",
            "SALES",
            manager_emp=self.sales_manager_emp,
        )
        self.other_sales_exec_user, self.other_sales_exec_emp = self._make_person(
            "pcw_other_sales_exec",
            "SALES_EXECUTIVE",
            "SALES",
            manager_emp=self.sales_manager_emp,
        )
        self.support_manager_user, self.support_manager_emp = self._make_person(
            "pcw_support_mgr", "SUPPORT_MANAGER", "SUPPORT"
        )
        self.support_exec_user, self.support_exec_emp = self._make_person(
            "pcw_support_exec",
            "SUPPORT_EXECUTIVE",
            "SUPPORT",
            manager_emp=self.support_manager_emp,
        )
        self.finance_user, self.finance_emp = self._make_person(
            "pcw_finance", "FINANCE", "FINANCE"
        )

    def tearDown(self):
        self.db.close()
        Base.metadata.drop_all(bind=self.engine)
        self.engine.dispose()

    # ------------------------------------------------------------------
    # Fixtures
    # ------------------------------------------------------------------
    def _make_person(self, username, role, department, status="ACTIVE", manager_emp=None):
        user = User(
            username=username,
            hashed_password="not-used-in-tests",
            role=role,
            department=department,
            is_active=status == "ACTIVE",
        )
        self.db.add(user)
        self.db.commit()
        self.db.refresh(user)

        employee = Employee(
            user_id=user.id,
            manager_id=manager_emp.id if manager_emp else None,
            department=department,
            name=username.replace("_", " ").title(),
            email=f"{username}@example.test",
            phone="9811111111",
            username=username,
            role=role,
            status=status,
        )
        self.db.add(employee)
        self.db.commit()
        self.db.refresh(employee)
        return user, employee

    def _make_lead(self, status="NEW", assigned_to=None, department_id=None):
        self._phone_counter += 1
        lead = Lead(
            name=f"Payment Won Lead {self._phone_counter}",
            phone=str(self._phone_counter),
            email=f"paymentwon{self._phone_counter}@example.com",
            company=f"Payment Won Co {self._phone_counter}",
            source="MANUAL",
            status=status,
            assigned_to=assigned_to,
            department_id=department_id,
        )
        self.db.add(lead)
        self.db.commit()
        self.db.refresh(lead)
        return lead

    def _make_customer(self, lead):
        customer = (
            self.db.query(Customer)
            .filter(Customer.converted_from_lead == lead.id)
            .first()
        )
        if customer:
            return customer
        customer = Customer(
            company_name=lead.company or lead.name,
            contact_name=lead.name,
            phone=lead.phone,
            email=lead.email,
            converted_from_lead=lead.id,
        )
        self.db.add(customer)
        self.db.commit()
        self.db.refresh(customer)
        return customer

    def _make_handoff(self, lead, amount=100000.0):
        customer = self._make_customer(lead)
        handoff = FinanceHandoff(
            lead_id=lead.id,
            customer_id=customer.id,
            customer_name=lead.name,
            company_name=lead.company,
            phone=lead.phone,
            email=lead.email,
            final_amount=amount,
            paid_amount=0.0,
            status="PAYMENT_PENDING",
            payment_status="PAYMENT_PENDING",
            payment_mode="BANK_TRANSFER",
            finance_verification_status=None,
            support_conversion_status="PENDING",
            sales_employee_id=lead.assigned_to,
            sales_employee_name=(
                lead.assigned_employee.name if lead.assigned_employee else None
            ),
        )
        self.db.add(handoff)
        self.db.commit()
        self.db.refresh(handoff)
        return handoff

    def _confirm(self, lead, amount=100000.0, paid_amount=None):
        handoff = self._make_handoff(lead, amount=amount)
        WorkflowService.confirm_finance_payment(
            db=self.db,
            handoff_id=handoff.id,
            payment_data={
                "payment_mode": "BANK_TRANSFER",
                "bank_reference": f"UTR-PCW-{lead.id}",
                "payment_date": "2026-11-25",
                "paid_amount": amount if paid_amount is None else paid_amount,
            },
            current_user=self.finance_user,
        )
        self.db.expire_all()
        return (
            self.db.query(FinanceHandoff)
            .filter(FinanceHandoff.id == handoff.id)
            .one()
        )

    def _won_confirmed_lead(self, amount=100000.0):
        lead = self._make_lead(assigned_to=self.sales_exec_emp.id)
        handoff = self._confirm(lead, amount=amount)
        self.db.expire_all()
        return (
            self.db.query(Lead).filter(Lead.id == lead.id).one(),
            handoff,
        )

    def _notifications_for(self, user, notification_type=None, unread_only=False):
        query = self.db.query(Notification).filter(Notification.user_id == user.id)
        if notification_type:
            query = query.filter(Notification.notification_type == notification_type)
        if unread_only:
            query = query.filter(Notification.is_read == False)  # noqa: E712
        return query.order_by(Notification.id).all()

    # ------------------------------------------------------------------
    # 1. Finance confirmation stays a Sales WON milestone
    # ------------------------------------------------------------------
    def test_01_finance_confirmation_marks_won_without_support_handover(self):
        lead = self._make_lead(assigned_to=self.sales_exec_emp.id)
        handoff = self._confirm(lead)

        self.db.expire_all()
        lead = self.db.query(Lead).filter(Lead.id == lead.id).one()

        self.assertEqual(lead.status, "WON")
        self.assertEqual(lead.assigned_to, self.sales_exec_emp.id)
        self.assertIsNone(lead.support_employee_id)
        self.assertEqual(handoff.status, "PAID")
        self.assertEqual(handoff.payment_status, "PAID")
        self.assertEqual(handoff.support_conversion_status, "READY")

        self.assertEqual(
            self.db.query(SupportHandoff)
            .filter(SupportHandoff.lead_id == lead.id)
            .count(),
            0,
            "Finance confirmation must not create a Support handoff",
        )

        support_user_ids = [self.support_manager_user.id, self.support_exec_user.id]
        self.assertEqual(
            self.db.query(Notification)
            .filter(
                Notification.user_id.in_(support_user_ids),
                Notification.notification_type.in_(
                    ["SUPPORT_CONVERSION", "SUPPORT_CONVERSION_PENDING"]
                ),
            )
            .count(),
            0,
            "Support must not receive an onboarding notification before conversion",
        )

        won_history = (
            self.db.query(LeadStatusHistory)
            .filter(
                LeadStatusHistory.lead_id == lead.id,
                LeadStatusHistory.new_status == "WON",
            )
            .count()
        )
        self.assertEqual(won_history, 1)

        # The verified receipt is reconciled into the Finance payment ledger.
        # One handoff produces exactly one Payment row, linked to the invoice
        # and the handoff so the dashboard never counts the deal twice.
        ledger_rows = (
            self.db.query(Payment)
            .filter(Payment.finance_handoff_id == handoff.id)
            .all()
        )
        self.assertEqual(len(ledger_rows), 1)
        self.assertEqual(float(ledger_rows[0].amount), 100000.0)
        self.assertEqual(ledger_rows[0].status, "PAID")
        self.assertEqual(ledger_rows[0].payment_method, "BANK_TRANSFER")
        self.assertEqual(ledger_rows[0].lead_id, lead.id)
        self.assertIsNotNone(ledger_rows[0].invoice_id)

        # A fully paid deal becomes an active customer subscription exactly
        # once, with its CREATE history and the Finance handoff as the key.
        subscriptions = (
            self.db.query(CustomerSubscription)
            .filter(CustomerSubscription.finance_handoff_id == handoff.id)
            .all()
        )
        self.assertEqual(len(subscriptions), 1)
        subscription = subscriptions[0]
        self.assertEqual(subscription.status, "ACTIVE")
        self.assertEqual(float(subscription.total_amount), 100000.0)
        self.assertEqual(subscription.customer_id, handoff.customer_id)
        histories = (
            self.db.query(SubscriptionHistory)
            .filter(SubscriptionHistory.subscription_id == subscription.id)
            .all()
        )
        self.assertEqual(len(histories), 1)
        self.assertEqual(histories[0].action_type, "CREATE")

    # ------------------------------------------------------------------
    # 2. Exact persistent notification and recipient scope
    # ------------------------------------------------------------------
    def test_02_payment_confirmed_notification_copy_and_recipients(self):
        lead, _handoff = self._won_confirmed_lead()
        link_url = f"/leads?openLeadId={lead.id}"

        owner_notes = self._notifications_for(
            self.sales_exec_user, PAYMENT_CONFIRMED_WON_TYPE
        )
        manager_notes = self._notifications_for(
            self.sales_manager_user, PAYMENT_CONFIRMED_WON_TYPE
        )

        self.assertEqual(len(owner_notes), 1)
        self.assertEqual(len(manager_notes), 1)
        for note in owner_notes + manager_notes:
            self.assertEqual(note.title, "Payment Confirmed – Lead Won!")
            self.assertEqual(note.title, PAYMENT_CONFIRMED_WON_TITLE)
            self.assertEqual(note.message, PAYMENT_CONFIRMED_WON_MESSAGE)
            self.assertEqual(note.link_url, link_url)
            self.assertFalse(note.is_read)

        self.assertEqual(
            self._notifications_for(
                self.other_sales_exec_user, PAYMENT_CONFIRMED_WON_TYPE
            ),
            [],
            "An unrelated Sales Executive must not receive the notification",
        )
        self.assertEqual(
            self.db.query(Notification)
            .filter(
                Notification.user_id.in_(
                    [
                        self.support_manager_user.id,
                        self.support_exec_user.id,
                        self.finance_user.id,
                    ]
                ),
                Notification.notification_type == PAYMENT_CONFIRMED_WON_TYPE,
            )
            .count(),
            0,
        )

        self.assertEqual(
            self.db.query(Notification)
            .filter(Notification.link_url == link_url)
            .count(),
            2,
            "Only the responsible Sales owner and their manager are notified",
        )

    # ------------------------------------------------------------------
    # 3. Notification remains unread/persistent until conversion
    # ------------------------------------------------------------------
    def test_03_notification_persists_across_reload_until_conversion(self):
        lead, _handoff = self._won_confirmed_lead()

        first_fetch = get_notifications(
            is_read=False, limit=100, db=self.db, current_user=self.sales_exec_user
        )
        second_fetch = get_notifications(
            is_read=False, limit=100, db=self.db, current_user=self.sales_exec_user
        )

        for fetched in (first_fetch, second_fetch):
            matching = [
                note
                for note in fetched
                if note.notification_type == PAYMENT_CONFIRMED_WON_TYPE
            ]
            self.assertEqual(len(matching), 1)
            self.assertFalse(matching[0].is_read)
            self.assertEqual(
                matching[0].link_url, f"/leads?openLeadId={lead.id}"
            )

        # Reading the notification centre (or reloading the CRM) must not
        # silently complete the Sales action.
        note = self._notifications_for(
            self.sales_exec_user, PAYMENT_CONFIRMED_WON_TYPE
        )[0]
        self.assertFalse(note.is_read)

    # ------------------------------------------------------------------
    # 4. Sales dashboard/queue is complete and correctly scoped
    # ------------------------------------------------------------------
    def test_04_pending_conversion_queue_is_complete_and_sales_scoped(self):
        lead, handoff = self._won_confirmed_lead(amount=125000.0)

        owner_rows = list_pending_support_conversions(
            db=self.db, current_user=self.sales_exec_user
        )
        manager_rows = list_pending_support_conversions(
            db=self.db, current_user=self.sales_manager_user
        )
        admin_rows = list_pending_support_conversions(
            db=self.db, current_user=self.admin_user
        )

        self.assertEqual(len(owner_rows), 1)
        self.assertEqual(len(manager_rows), 1)
        self.assertEqual(len(admin_rows), 1)

        row = owner_rows[0]
        self.assertEqual(row["lead_id"], lead.id)
        self.assertEqual(row["customer_name"], lead.name)
        self.assertEqual(row["company_name"], lead.company)
        self.assertEqual(row["amount"], 125000.0)
        self.assertIsNotNone(row["payment_confirmed_at"])
        self.assertEqual(row["sales_employee_id"], self.sales_exec_emp.id)
        self.assertEqual(row["sales_employee_name"], self.sales_exec_emp.name)
        self.assertEqual(row["lead_url"], f"/leads?openLeadId={lead.id}")

        self.assertEqual(
            list_pending_support_conversions(
                db=self.db, current_user=self.other_sales_exec_user
            ),
            [],
            "An unrelated Sales Executive must not see another owner's queue",
        )

        with self.assertRaises(HTTPException) as ctx:
            list_pending_support_conversions(
                db=self.db, current_user=self.support_manager_user
            )
        self.assertEqual(ctx.exception.status_code, 403)

    # ------------------------------------------------------------------
    # 5. Support cannot see the customer before conversion
    # ------------------------------------------------------------------
    def test_05_support_is_blind_until_sales_converts(self):
        lead, _handoff = self._won_confirmed_lead()

        manager_queue = get_support_assigned_leads(
            search=None,
            status=None,
            priority=None,
            source=None,
            assigned_agent_id=None,
            skip=0,
            limit=50,
            db=self.db,
            current_user=self.support_manager_user,
        )
        exec_queue = get_support_assigned_leads(
            search=None,
            status=None,
            priority=None,
            source=None,
            assigned_agent_id=None,
            skip=0,
            limit=50,
            db=self.db,
            current_user=self.support_exec_user,
        )

        self.assertEqual(manager_queue["total"], 0)
        self.assertEqual(manager_queue["items"], [])
        self.assertEqual(exec_queue["total"], 0)
        self.assertEqual(exec_queue["items"], [])
        self.assertEqual(
            self.db.query(SupportHandoff)
            .filter(SupportHandoff.lead_id == lead.id)
            .count(),
            0,
        )
        self.assertEqual(
            self.db.query(Notification)
            .filter(
                Notification.user_id.in_(
                    [self.support_manager_user.id, self.support_exec_user.id]
                ),
                Notification.notification_type.in_(
                    ["SUPPORT_CONVERSION", "SUPPORT_CONVERSION_PENDING"]
                ),
            )
            .count(),
            0,
        )

    # ------------------------------------------------------------------
    # 6. Conversion requires a fully confirmed paid WON deal
    # ------------------------------------------------------------------
    def test_06_conversion_requires_full_finance_confirmation_and_won(self):
        # No Finance handoff at all.
        no_payment_lead = self._make_lead(
            status="WON", assigned_to=self.sales_exec_emp.id
        )
        with self.assertRaises(ValueError) as ctx:
            WorkflowService.convert_to_support(
                db=self.db,
                lead_id=no_payment_lead.id,
                current_user=self.sales_exec_user,
            )
        self.assertIn("not been confirmed by Finance", str(ctx.exception))

        # Finance has only confirmed a partial payment.
        partial_lead = self._make_lead(assigned_to=self.sales_exec_emp.id)
        self._confirm(partial_lead, amount=100000.0, paid_amount=40000.0)
        with self.assertRaises(ValueError) as ctx:
            WorkflowService.convert_to_support(
                db=self.db,
                lead_id=partial_lead.id,
                current_user=self.sales_exec_user,
            )
        self.assertIn("fully confirmed by Finance", str(ctx.exception))

        # A payment record exists but Finance has not verified it.
        pending_lead = self._make_lead(
            status="WON", assigned_to=self.sales_exec_emp.id
        )
        self._make_handoff(pending_lead)
        with self.assertRaises(ValueError) as ctx:
            WorkflowService.convert_to_support(
                db=self.db,
                lead_id=pending_lead.id,
                current_user=self.sales_exec_user,
            )
        self.assertIn("fully confirmed by Finance", str(ctx.exception))

        # A fully paid deal that is not WON is still blocked.
        not_won_lead = self._make_lead(assigned_to=self.sales_exec_emp.id)
        self._confirm(not_won_lead)
        not_won_lead.status = "CONTACTED"
        self.db.commit()
        with self.assertRaises(ValueError) as ctx:
            WorkflowService.convert_to_support(
                db=self.db,
                lead_id=not_won_lead.id,
                current_user=self.sales_exec_user,
            )
        self.assertIn("Only a WON deal", str(ctx.exception))

        # The fully verified, paid WON deal converts.
        valid_lead, _handoff = self._won_confirmed_lead()
        result = WorkflowService.convert_to_support(
            db=self.db,
            lead_id=valid_lead.id,
            current_user=self.sales_exec_user,
        )
        self.assertTrue(result["success"])

    # ------------------------------------------------------------------
    # 7. Conversion RBAC
    # ------------------------------------------------------------------
    def test_07_conversion_rbac_owner_manager_admin_only(self):
        owner_lead, _ = self._won_confirmed_lead()
        with self.assertRaises(PermissionError):
            WorkflowService.convert_to_support(
                db=self.db,
                lead_id=owner_lead.id,
                current_user=self.other_sales_exec_user,
            )
        with self.assertRaises(PermissionError):
            WorkflowService.convert_to_support(
                db=self.db,
                lead_id=owner_lead.id,
                current_user=self.support_manager_user,
            )
        with self.assertRaises(PermissionError):
            WorkflowService.convert_to_support(
                db=self.db,
                lead_id=owner_lead.id,
                current_user=self.finance_user,
            )

        # The responsible Sales Executive may convert their own WON deal.
        self.assertTrue(
            WorkflowService.convert_to_support(
                db=self.db,
                lead_id=owner_lead.id,
                current_user=self.sales_exec_user,
            )["success"]
        )

        # The reporting Sales Manager may convert a team member's WON deal.
        manager_lead, _ = self._won_confirmed_lead()
        self.assertTrue(
            WorkflowService.convert_to_support(
                db=self.db,
                lead_id=manager_lead.id,
                current_user=self.sales_manager_user,
            )["success"]
        )

        # Admin may convert any WON deal.
        admin_lead, _ = self._won_confirmed_lead()
        self.assertTrue(
            WorkflowService.convert_to_support(
                db=self.db,
                lead_id=admin_lead.id,
                current_user=self.admin_user,
            )["success"]
        )

    # ------------------------------------------------------------------
    # 8. Idempotency and notification completion
    # ------------------------------------------------------------------
    def test_08_conversion_is_idempotent_and_completes_sales_notification(self):
        lead, _handoff = self._won_confirmed_lead()

        self.assertEqual(
            self.db.query(SupportHandoff)
            .filter(SupportHandoff.lead_id == lead.id)
            .count(),
            0,
        )
        self.assertTrue(
            all(
                not note.is_read
                for note in self._notifications_for(
                    self.sales_exec_user, PAYMENT_CONFIRMED_WON_TYPE
                )
            )
        )

        first = WorkflowService.convert_to_support(
            db=self.db,
            lead_id=lead.id,
            current_user=self.sales_exec_user,
        )
        self.assertTrue(first["success"])
        self.assertIsNotNone(first["support_handoff_id"])

        self.db.expire_all()
        self.assertEqual(
            self.db.query(SupportHandoff)
            .filter(SupportHandoff.lead_id == lead.id)
            .count(),
            1,
            "Exactly one Support handoff must be created",
        )

        for user in (self.sales_exec_user, self.sales_manager_user):
            notes = self._notifications_for(
                user, PAYMENT_CONFIRMED_WON_TYPE
            )
            self.assertEqual(len(notes), 1)
            self.assertTrue(
                notes[0].is_read,
                "The Sales action notification must complete after conversion",
            )

        with self.assertRaises(ValueError) as ctx:
            WorkflowService.convert_to_support(
                db=self.db,
                lead_id=lead.id,
                current_user=self.sales_exec_user,
            )
        self.assertIn("already been converted", str(ctx.exception))

        self.assertEqual(
            list_pending_support_conversions(
                db=self.db, current_user=self.sales_exec_user
            ),
            [],
            "The pending-conversion indicator must disappear after conversion",
        )

    # ------------------------------------------------------------------
    # 9. Audit preservation and independent Support status
    # ------------------------------------------------------------------
    def test_09_conversion_preserves_audit_and_support_status_is_independent(self):
        lead, handoff = self._won_confirmed_lead(amount=150000.0)
        original_paid = handoff.paid_amount
        original_verified_at = handoff.finance_verified_at
        original_reference = handoff.bank_reference

        result = WorkflowService.convert_to_support(
            db=self.db,
            lead_id=lead.id,
            current_user=self.sales_manager_user,
        )
        self.assertTrue(result["success"])

        self.db.expire_all()
        lead = self.db.query(Lead).filter(Lead.id == lead.id).one()
        handoff = (
            self.db.query(FinanceHandoff)
            .filter(FinanceHandoff.id == handoff.id)
            .one()
        )
        support = (
            self.db.query(SupportHandoff)
            .filter(SupportHandoff.lead_id == lead.id)
            .one()
        )

        # Finance payment history is untouched by the conversion.
        self.assertEqual(handoff.paid_amount, original_paid)
        self.assertEqual(handoff.finance_verified_at, original_verified_at)
        self.assertEqual(handoff.bank_reference, original_reference)
        self.assertEqual(handoff.payment_status, "PAID")
        self.assertEqual(lead.assigned_to, self.sales_exec_emp.id)

        # Both Sales lifecycle steps and the conversion audit remain recorded.
        sales_history = [
            row.new_status
            for row in self.db.query(LeadStatusHistory)
            .filter(LeadStatusHistory.lead_id == lead.id)
            .order_by(LeadStatusHistory.id)
            .all()
        ]
        self.assertIn("WON", sales_history)
        self.assertIn("CONVERTED_TO_SUPPORT", sales_history)
        self.assertEqual(
            self.db.query(AuditLog)
            .filter(
                AuditLog.action == "CONVERT_TO_SUPPORT",
                AuditLog.entity_id == str(lead.id),
            )
            .count(),
            1,
        )
        self.assertGreaterEqual(
            self.db.query(AuditLog)
            .filter(
                AuditLog.action == "FINANCE_PAYMENT_VERIFIED",
                AuditLog.entity_id == str(handoff.id),
            )
            .count(),
            1,
        )

        # Support onboarding proceeds independently.
        WorkflowService.update_support_status(
            db=self.db,
            support_id=support.id,
            update_data={"support_status": "ONBOARDING"},
            current_user=self.support_manager_user,
        )
        self.db.expire_all()
        lead = self.db.query(Lead).filter(Lead.id == lead.id).one()
        support = self.db.query(SupportHandoff).filter(SupportHandoff.id == support.id).one()

        self.assertEqual(lead.status, "CONVERTED_TO_SUPPORT")
        self.assertEqual(lead.assigned_to, self.sales_exec_emp.id)
        self.assertEqual(support.onboarding_status, "ONBOARDING")
        self.assertEqual(
            self.db.query(LeadStatusHistory)
            .filter(
                LeadStatusHistory.lead_id == lead.id,
                LeadStatusHistory.new_status == "WON",
            )
            .count(),
            1,
            "A Support status update must not rewrite the Sales WON history",
        )
        handoff = self.db.query(FinanceHandoff).filter(FinanceHandoff.id == handoff.id).one()
        self.assertEqual(handoff.paid_amount, original_paid)

        # Support can now see the converted customer (manager queue) and was
        # notified after the explicit conversion.
        manager_queue = get_support_assigned_leads(
            search=None,
            status=None,
            priority=None,
            source=None,
            assigned_agent_id=None,
            skip=0,
            limit=50,
            db=self.db,
            current_user=self.support_manager_user,
        )
        self.assertIn(lead.id, [item["id"] for item in manager_queue["items"]])
        self.assertGreaterEqual(
            self.db.query(Notification)
            .filter(
                Notification.user_id.in_(
                    [self.support_manager_user.id, self.support_exec_user.id]
                ),
                Notification.notification_type == "SUPPORT_CONVERSION",
            )
            .count(),
            1,
        )

    # ------------------------------------------------------------------
    # 10. Sales Lead pending-conversion queue follows the reporting branch
    # ------------------------------------------------------------------
    def test_10_sales_lead_pending_conversion_queue_is_branch_scoped(self):
        sales_lead_user, sales_lead_emp = self._make_person(
            "pcw_sales_lead",
            "SALES_LEAD",
            "SALES",
            manager_emp=self.sales_manager_emp,
        )
        lead_exec_user, lead_exec_emp = self._make_person(
            "pcw_lead_sales_exec",
            "SALES_EXECUTIVE",
            "SALES",
            manager_emp=sales_lead_emp,
        )
        bd_user, bd_emp = self._make_person(
            "pcw_bd_exec",
            "BD_EXECUTIVE",
            "BUSINESS_DEVELOPMENT",
        )

        def confirmed_lead(assigned_to, *, department_id=None):
            lead = self._make_lead(
                assigned_to=assigned_to,
                department_id=department_id,
            )
            self._confirm(lead)
            return lead

        own_lead = confirmed_lead(sales_lead_emp.id)
        subordinate_lead = confirmed_lead(lead_exec_emp.id)
        existing_exec_lead = confirmed_lead(self.sales_exec_emp.id)
        sibling_lead = confirmed_lead(self.other_sales_exec_emp.id)
        manager_lead = confirmed_lead(self.sales_manager_emp.id)
        unassigned_lead = confirmed_lead(None)
        bd_lead = confirmed_lead(
            bd_emp.id, department_id="BUSINESS_DEVELOPMENT"
        )

        self.db.expire_all()
        lead_ids = {
            "own": own_lead.id,
            "subordinate": subordinate_lead.id,
            "existing_exec": existing_exec_lead.id,
            "sibling": sibling_lead.id,
            "manager": manager_lead.id,
            "unassigned": unassigned_lead.id,
            "bd": bd_lead.id,
        }
        manager_branch_ids = {
            lead_ids["own"],
            lead_ids["subordinate"],
            lead_ids["existing_exec"],
            lead_ids["sibling"],
            lead_ids["manager"],
            lead_ids["unassigned"],
        }

        def queue_ids(user):
            return {
                row["lead_id"]
                for row in list_pending_support_conversions(
                    db=self.db, current_user=user
                )
            }

        self.assertEqual(
            queue_ids(sales_lead_user),
            {lead_ids["own"], lead_ids["subordinate"]},
        )
        self.assertEqual(
            queue_ids(lead_exec_user), {lead_ids["subordinate"]}
        )
        self.assertEqual(
            queue_ids(self.sales_exec_user), {lead_ids["existing_exec"]}
        )
        self.assertEqual(
            queue_ids(self.other_sales_exec_user), {lead_ids["sibling"]}
        )
        self.assertEqual(queue_ids(self.sales_manager_user), manager_branch_ids)
        self.assertEqual(queue_ids(self.admin_user), manager_branch_ids)
        self.assertNotIn(lead_ids["bd"], queue_ids(self.admin_user))
        self.assertNotIn(lead_ids["bd"], queue_ids(self.sales_manager_user))
        self.assertNotIn(lead_ids["bd"], queue_ids(sales_lead_user))

        for denied_user in (
            self.support_manager_user,
            self.support_exec_user,
            bd_user,
        ):
            with self.subTest(user=denied_user.username):
                with self.assertRaises(HTTPException) as ctx:
                    list_pending_support_conversions(
                        db=self.db, current_user=denied_user
                    )
                self.assertEqual(ctx.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()
