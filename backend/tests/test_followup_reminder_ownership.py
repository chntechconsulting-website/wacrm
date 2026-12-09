"""Creator-only follow-up reminder ownership tests.

These tests use an isolated in-memory SQLite database and never touch the live
MySQL CRM database. They cover the required scenarios:

* Employee A creates -> A receives the reminder.
* A's manager can view the record -> the manager receives no reminder.
* Employee B creates a separate record -> B receives its reminder.
* Admin can view all records -> Admin receives no reminder.
* A manager who creates a record receives that record's reminder.
"""

import os
import sys
import unittest
from datetime import date, datetime, timedelta

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models  # noqa: F401 - registers every model on Base.metadata
from database import Base
from models.employee import Employee
from models.followup import Followup
from models.lead import Lead
from models.notification import Notification
from models.user import User
from routers.followups import (
    create_followup,
    dismiss_followup_reminder,
    get_active_reminders,
    get_followup,
    list_followups,
    snooze_followup_reminder,
)
from schemas.followup import FollowupCreate, FollowupSnoozeRequest
from services.followup_reminder_owner_service import (
    backfill_followup_reminder_owners,
    ensure_followup_reminder_notification,
)
from services.followup_reminder_service import (
    check_and_trigger_followup_reminders,
)
from services.notification_service import sync_notifications_from_real_data
from services.permission_service import seed_default_roles_if_needed


class FollowupReminderOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        self.Session = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)
        self.db = self.Session()

        seed_default_roles_if_needed(self.db)

        self.admin_user, self.admin_emp = self._make_person(
            "reminder_admin", "ADMIN", "ADMINISTRATION", name="Reminder Admin"
        )
        self.manager_user, self.manager_emp = self._make_person(
            "reminder_manager",
            "SALES_MANAGER",
            "SALES",
            name="Reminder Manager",
            manager_user=self.admin_user,
            manager_emp=self.admin_emp,
        )
        self.exec_a_user, self.exec_a = self._make_person(
            "reminder_exec_a",
            "SALES_EXECUTIVE",
            "SALES",
            name="Reminder Exec A",
            manager_user=self.manager_user,
            manager_emp=self.manager_emp,
        )
        self.exec_b_user, self.exec_b = self._make_person(
            "reminder_exec_b",
            "SALES_EXECUTIVE",
            "SALES",
            name="Reminder Exec B",
            manager_user=self.manager_user,
            manager_emp=self.manager_emp,
        )

        self.lead_a = Lead(
            name="Reminder Lead A",
            phone="9300000001",
            status="NEW",
            assigned_to=self.exec_a.id,
        )
        self.lead_b = Lead(
            name="Reminder Lead B",
            phone="9300000002",
            status="NEW",
            assigned_to=self.exec_b.id,
        )
        self.db.add_all([self.lead_a, self.lead_b])
        self.db.commit()
        self.db.refresh(self.lead_a)
        self.db.refresh(self.lead_b)

    def tearDown(self):
        self.db.close()
        Base.metadata.drop_all(bind=self.engine)
        self.engine.dispose()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _make_person(
        self,
        username,
        role,
        department,
        name=None,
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
        self.db.commit()
        self.db.refresh(user)

        employee = Employee(
            user_id=user.id,
            manager_id=manager_emp.id if manager_emp else None,
            reporting_manager_id=manager_user.id if manager_user else None,
            department=department,
            name=name or username.replace("_", " ").title(),
            email=f"{username}@example.test",
            phone=f"98{user.id:08d}"[:10],
            username=username,
            role=role,
            status="ACTIVE",
        )
        self.db.add(employee)
        self.db.commit()
        self.db.refresh(employee)
        return user, employee

    def _due_soon(self):
        return datetime.now() + timedelta(minutes=30)

    def _create(self, user, lead, assigned_to=None, due=None):
        due = due or self._due_soon()
        return create_followup(
            f_in=FollowupCreate(
                lead_id=lead.id,
                assigned_to=assigned_to,
                followup_date=due.date(),
                followup_time=due.strftime("%I:%M %p"),
                notes="[REMINDER-OWNER] test follow-up",
                priority="MEDIUM",
                status="Pending",
            ),
            db=self.db,
            current_user=user,
        )

    def _stored(self, followup_id):
        self.db.expire_all()
        return self.db.query(Followup).filter(Followup.id == followup_id).first()

    def _reminder_notifications(self, user, followup_id=None):
        query = self.db.query(Notification).filter(
            Notification.user_id == user.id,
            Notification.entity_type == "FOLLOWUP_REMINDER",
        )
        if followup_id is not None:
            query = query.filter(Notification.entity_id == followup_id)
        return query.all()

    def _followup_notifications(self, user):
        return (
            self.db.query(Notification)
            .filter(
                Notification.user_id == user.id,
                Notification.notification_type == "FOLLOWUP",
            )
            .all()
        )

    # ------------------------------------------------------------------
    # 1. Employee A creates and receives the reminder.
    # ------------------------------------------------------------------
    def test_01_creator_becomes_owner_and_receives_reminder(self):
        out = self._create(self.exec_a_user, self.lead_a)

        stored = self._stored(out.id)
        self.assertEqual(stored.created_by, self.exec_a.id)
        self.assertEqual(stored.reminder_owner_id, self.exec_a.id)

        triggered = check_and_trigger_followup_reminders(self.db)
        self.assertEqual(triggered, 1)

        stored = self._stored(out.id)
        self.assertTrue(stored.reminder_sent)

        a_notifications = self._reminder_notifications(self.exec_a_user, out.id)
        self.assertEqual(len(a_notifications), 1)
        self.assertEqual(a_notifications[0].entity_id, out.id)
        self.assertEqual(self._reminder_notifications(self.manager_user), [])
        self.assertEqual(self._reminder_notifications(self.admin_user), [])

        # Repeated scheduler sweeps and repeated views never duplicate.
        self.assertEqual(check_and_trigger_followup_reminders(self.db), 0)
        get_active_reminders(db=self.db, current_user=self.exec_a_user)
        self.assertEqual(
            len(self._reminder_notifications(self.exec_a_user, out.id)), 1
        )

    # ------------------------------------------------------------------
    # 2. Manager monitoring does not own, consume, or suppress the reminder.
    # ------------------------------------------------------------------
    def test_02_manager_view_does_not_receive_or_suppress_creator_reminder(self):
        out = self._create(self.exec_a_user, self.lead_a)

        visible_ids = {
            row.id
            for row in list_followups(
                status_filter=None,
                status=None,
                priority_filter=None,
                priority=None,
                date_filter=None,
                search=None,
                lead_id=None,
                call_id=None,
                followup_type=None,
                type_filter=None,
                assigned_to_filter=None,
                assigned_to=None,
                department=None,
                upcoming_only=False,
                db=self.db,
                current_user=self.manager_user,
            )
        }
        self.assertIn(out.id, visible_ids)

        detail = get_followup(
            followup_id=out.id, db=self.db, current_user=self.manager_user
        )
        self.assertEqual(detail.reminder_owner_id, self.exec_a.id)
        self.assertEqual(detail.created_by_name, "Reminder Exec A")

        self.assertEqual(
            get_active_reminders(db=self.db, current_user=self.manager_user), []
        )
        self.assertFalse(self._stored(out.id).reminder_sent)
        self.assertEqual(self._reminder_notifications(self.manager_user), [])

        with self.assertRaises(HTTPException) as snooze_error:
            snooze_followup_reminder(
                out.id,
                FollowupSnoozeRequest(minutes=15),
                db=self.db,
                current_user=self.manager_user,
            )
        self.assertEqual(snooze_error.exception.status_code, 403)

        with self.assertRaises(HTTPException) as dismiss_error:
            dismiss_followup_reminder(
                out.id, db=self.db, current_user=self.manager_user
            )
        self.assertEqual(dismiss_error.exception.status_code, 403)

        # The creator's reminder is still untouched and now fires.
        stored = self._stored(out.id)
        self.assertFalse(stored.reminder_sent)
        self.assertFalse(stored.reminder_dismissed)
        self.assertEqual(check_and_trigger_followup_reminders(self.db), 1)
        self.assertEqual(
            len(self._reminder_notifications(self.exec_a_user, out.id)), 1
        )
        self.assertEqual(self._reminder_notifications(self.manager_user), [])

    # ------------------------------------------------------------------
    # 3. A separate follow-up belongs to its own creator.
    # ------------------------------------------------------------------
    def test_03_two_creators_own_their_separate_followups(self):
        out_a = self._create(self.exec_a_user, self.lead_a)
        out_b = self._create(self.exec_b_user, self.lead_b)

        self.assertEqual(self._stored(out_a.id).reminder_owner_id, self.exec_a.id)
        self.assertEqual(self._stored(out_b.id).reminder_owner_id, self.exec_b.id)

        self.assertEqual(check_and_trigger_followup_reminders(self.db), 2)

        a_notifications = self._reminder_notifications(self.exec_a_user, out_a.id)
        b_notifications = self._reminder_notifications(self.exec_b_user, out_b.id)
        self.assertEqual(len(a_notifications), 1)
        self.assertEqual(len(b_notifications), 1)
        self.assertEqual(a_notifications[0].entity_id, out_a.id)
        self.assertEqual(b_notifications[0].entity_id, out_b.id)
        self.assertEqual(self._reminder_notifications(self.manager_user), [])
        self.assertEqual(self._reminder_notifications(self.admin_user), [])

    # ------------------------------------------------------------------
    # 4. Admin visibility never becomes a reminder subscription.
    # ------------------------------------------------------------------
    def test_04_admin_view_does_not_receive_or_suppress_reminder(self):
        out = self._create(self.exec_a_user, self.lead_a)

        admin_ids = {
            row.id
            for row in list_followups(
                status_filter=None,
                status=None,
                priority_filter=None,
                priority=None,
                date_filter=None,
                search=None,
                lead_id=None,
                call_id=None,
                followup_type=None,
                type_filter=None,
                assigned_to_filter=None,
                assigned_to=None,
                department=None,
                upcoming_only=False,
                db=self.db,
                current_user=self.admin_user,
            )
        }
        self.assertIn(out.id, admin_ids)
        get_followup(followup_id=out.id, db=self.db, current_user=self.admin_user)

        self.assertEqual(
            get_active_reminders(db=self.db, current_user=self.admin_user), []
        )
        self.assertFalse(self._stored(out.id).reminder_sent)

        sync_notifications_from_real_data(self.db, user_id=self.admin_user.id)
        self.assertEqual(
            self._reminder_notifications(self.admin_user, out.id), []
        )
        self.assertFalse(
            any(
                n.entity_id == out.id and n.entity_type == "FOLLOWUP_SCHEDULED"
                for n in self._followup_notifications(self.admin_user)
            )
        )

        self.assertEqual(check_and_trigger_followup_reminders(self.db), 1)
        self.assertEqual(
            len(self._reminder_notifications(self.exec_a_user, out.id)), 1
        )
        self.assertEqual(self._reminder_notifications(self.admin_user), [])

    # ------------------------------------------------------------------
    # 5. A manager who creates a follow-up owns that reminder.
    # ------------------------------------------------------------------
    def test_05_manager_creating_followup_receives_own_reminder(self):
        out = self._create(self.manager_user, self.lead_a)

        stored = self._stored(out.id)
        self.assertEqual(stored.created_by, self.manager_emp.id)
        self.assertEqual(stored.reminder_owner_id, self.manager_emp.id)
        # The lead remains assigned to Exec A, proving that the reminder owner
        # follows the creator and not the assignee.
        self.assertEqual(stored.assigned_to, self.exec_a.id)

        self.assertEqual(check_and_trigger_followup_reminders(self.db), 1)
        self.assertEqual(
            len(self._reminder_notifications(self.manager_user, out.id)), 1
        )
        self.assertEqual(self._reminder_notifications(self.exec_a_user), [])

    # ------------------------------------------------------------------
    # 6. Active-reminder endpoint is creator-only and leaves others untouched.
    # ------------------------------------------------------------------
    def test_06_active_reminder_endpoint_is_creator_only(self):
        out_a = self._create(self.exec_a_user, self.lead_a)
        out_b = self._create(self.exec_b_user, self.lead_b)

        a_reminders = get_active_reminders(
            db=self.db, current_user=self.exec_a_user
        )
        self.assertEqual({row.id for row in a_reminders}, {out_a.id})
        self.assertTrue(self._stored(out_a.id).reminder_sent)
        self.assertFalse(self._stored(out_b.id).reminder_sent)
        self.assertEqual(
            len(self._reminder_notifications(self.exec_a_user, out_a.id)), 1
        )
        self.assertEqual(self._reminder_notifications(self.exec_b_user), [])

        manager_reminders = get_active_reminders(
            db=self.db, current_user=self.manager_user
        )
        self.assertEqual(manager_reminders, [])
        self.assertFalse(self._stored(out_b.id).reminder_sent)

        b_reminders = get_active_reminders(
            db=self.db, current_user=self.exec_b_user
        )
        self.assertEqual({row.id for row in b_reminders}, {out_b.id})
        self.assertTrue(self._stored(out_b.id).reminder_sent)
        self.assertEqual(
            len(self._reminder_notifications(self.exec_b_user, out_b.id)), 1
        )

    # ------------------------------------------------------------------
    # 7. A legacy reminder is never re-attributed to a different follow-up.
    # ------------------------------------------------------------------
    def test_07_legacy_notification_not_reattributed_to_new_followup(self):
        legacy = Notification(
            user_id=self.exec_a_user.id,
            title="Follow-up Reminder: Reminder Lead A",
            message="Old reminder for a different follow-up on the same lead.",
            notification_type="FOLLOWUP",
            link_url=f"/leads?openLeadId={self.lead_a.id}",
            entity_type=None,
            entity_id=None,
            is_read=False,
        )
        self.db.add(legacy)
        self.db.commit()
        self.db.refresh(legacy)

        out = self._create(self.exec_a_user, self.lead_a)
        stored = self._stored(out.id)
        created = ensure_followup_reminder_notification(
            self.db, stored, self.exec_a_user
        )
        self.db.commit()

        self.assertIsNotNone(created)
        self.assertEqual(created.entity_type, "FOLLOWUP_REMINDER")
        self.assertEqual(created.entity_id, out.id)
        self.assertIn("[REMINDER-OWNER]", created.message)

        self.db.refresh(legacy)
        self.assertIsNone(legacy.entity_type)
        self.assertIsNone(legacy.entity_id)
        self.assertNotEqual(legacy.id, created.id)

    # ------------------------------------------------------------------
    # 8. Legacy rows fall back to the creator before the assignee.
    # ------------------------------------------------------------------
    def test_08_legacy_row_backfill_prefers_creator_over_assignee(self):
        due = self._due_soon()
        legacy = Followup(
            lead_id=self.lead_a.id,
            assigned_to=self.exec_b.id,
            created_by=self.exec_a.id,
            followup_date=due.date(),
            followup_time=due.strftime("%I:%M %p"),
            notes="[REMINDER-OWNER] legacy row",
            priority="MEDIUM",
            status="Pending",
        )
        self.db.add(legacy)
        self.db.commit()
        self.db.refresh(legacy)

        self.assertGreaterEqual(backfill_followup_reminder_owners(self.db), 1)
        self.assertEqual(self._stored(legacy.id).reminder_owner_id, self.exec_a.id)

        self.assertEqual(check_and_trigger_followup_reminders(self.db), 1)
        self.assertEqual(
            len(self._reminder_notifications(self.exec_a_user, legacy.id)), 1
        )
        self.assertEqual(
            self._reminder_notifications(self.exec_b_user, legacy.id), []
        )


if __name__ == "__main__":
    unittest.main()
