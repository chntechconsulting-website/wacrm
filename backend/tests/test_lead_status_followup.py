"""Status changes and optional follow-up scheduling.

A normal Sales status change updates only the status and leaves every existing
scheduled follow-up untouched. Follow-up scheduling is an explicit, independent
action that can still be combined with a status change in one request. These
tests use an isolated in-memory SQLite database and never touch the live CRM.
"""

import os
import sys
import unittest
from datetime import date, timedelta

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models  # noqa: F401 - registers every model on Base.metadata
from database import Base
from models.activity import LeadActivity
from models.employee import Employee
from models.followup import Followup, FollowupHistory
from models.lead import Lead, LeadStatusHistory
from models.user import User
from routers.leads import change_lead_status
from schemas.lead import LeadStatusRequest


class LeadStatusFollowupTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        Session = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)
        self.db = Session()

        self.sales_user, self.sales_emp = self._make_person(
            "followup_sales", "SALES_EXECUTIVE", "SALES"
        )
        self.lead = Lead(
            name="Follow-up Discipline Customer",
            phone="9888000222",
            email="followup.discipline@example.com",
            company="Discipline Industries",
            source="MANUAL",
            status="NEW",
            assigned_to=self.sales_emp.id,
        )
        self.db.add(self.lead)
        self.db.commit()
        self.db.refresh(self.lead)

    def tearDown(self):
        self.db.close()
        Base.metadata.drop_all(bind=self.engine)
        self.engine.dispose()

    def _make_person(self, username, role, department):
        user = User(
            username=username,
            hashed_password="not-used-in-tests",
            role=role,
            department=department,
            is_active=True,
        )
        self.db.add(user)
        self.db.commit()
        self.db.refresh(user)

        employee = Employee(
            user_id=user.id,
            name=username.replace("_", " ").title(),
            email=f"{username}@example.com",
            phone="9800000001",
            username=username,
            role=role,
            department=department,
            status="ACTIVE",
        )
        self.db.add(employee)
        self.db.commit()
        self.db.refresh(employee)
        return user, employee

    def _change(self, status, **followup):
        return change_lead_status(
            lead_id=self.lead.id,
            status_req=LeadStatusRequest(status=status, **followup),
            db=self.db,
            current_user=self.sales_user,
        )

    def _followup_count(self):
        return self.db.query(Followup).filter(Followup.lead_id == self.lead.id).count()

    def test_open_status_without_followup_date_updates_status_directly(self):
        for status in (
            "CONTACTED",
            "INTERESTED",
            "QUALIFIED",
            "PROPOSAL SENT",
            "NEGOTIATION",
            "RNR",
            "FOLLOW-UP",
            "NEW LEAD",
        ):
            with self.subTest(status=status):
                self.lead.status = "NEW"
                self.lead.followup_date = None
                self.lead.followup_time = None
                self.db.query(Followup).filter(
                    Followup.lead_id == self.lead.id
                ).delete()
                self.db.query(LeadStatusHistory).filter(
                    LeadStatusHistory.lead_id == self.lead.id
                ).delete()
                self.db.commit()

                result = self._change(status)

                self.assertEqual(result.status, status)
                self.db.refresh(self.lead)
                self.assertEqual(self.lead.status, status)
                self.assertIsNone(self.lead.followup_date)
                self.assertIsNone(self.lead.followup_time)
                self.assertEqual(self._followup_count(), 0)
                self.assertEqual(
                    self.db.query(LeadStatusHistory)
                    .filter(LeadStatusHistory.lead_id == self.lead.id)
                    .count(),
                    1,
                )

    def test_status_change_leaves_existing_followup_untouched(self):
        original_date = date.today() + timedelta(days=2)
        self._change(
            "CONTACTED",
            followup_date=original_date,
            followup_time="09:15 AM",
            followup_priority="HIGH",
            followup_notes="Keep this schedule",
        )
        followup = (
            self.db.query(Followup)
            .filter(Followup.lead_id == self.lead.id)
            .one()
        )
        followup_id = followup.id
        reminder_owner_id = followup.reminder_owner_id

        result = self._change("QUALIFIED")

        self.assertEqual(result.status, "QUALIFIED")
        self.db.refresh(self.lead)
        self.assertEqual(self.lead.status, "QUALIFIED")
        self.assertEqual(self.lead.followup_date, original_date)
        self.assertEqual(self.lead.followup_time, "09:15 AM")

        self.db.refresh(followup)
        self.assertEqual(self._followup_count(), 1)
        self.assertEqual(followup.id, followup_id)
        self.assertEqual(followup.followup_date, original_date)
        self.assertEqual(followup.followup_time, "09:15 AM")
        self.assertEqual(followup.priority, "HIGH")
        self.assertEqual(followup.notes, "Keep this schedule")
        self.assertEqual(followup.status, "Pending")
        self.assertEqual(followup.assigned_to, self.sales_emp.id)
        self.assertEqual(followup.created_by, self.sales_emp.id)
        self.assertEqual(followup.reminder_owner_id, reminder_owner_id)

    def test_explicit_followup_creates_followup_in_one_transaction(self):
        target_date = date.today() + timedelta(days=2)
        result = self._change(
            "CONTACTED",
            followup_date=target_date,
            followup_time="11:30 AM",
            followup_priority="HIGH",
            followup_notes="Call back with the revised pricing",
        )

        self.assertEqual(result.status, "CONTACTED")
        self.db.refresh(self.lead)
        self.assertEqual(self.lead.status, "CONTACTED")
        self.assertEqual(self.lead.followup_date, target_date)
        self.assertEqual(self.lead.followup_time, "11:30 AM")

        followups = (
            self.db.query(Followup)
            .filter(Followup.lead_id == self.lead.id)
            .all()
        )
        self.assertEqual(len(followups), 1)
        followup = followups[0]
        self.assertEqual(followup.assigned_to, self.sales_emp.id)
        self.assertEqual(followup.created_by, self.sales_emp.id)
        self.assertEqual(followup.followup_date, target_date)
        self.assertEqual(followup.followup_time, "11:30 AM")
        self.assertEqual(followup.priority, "HIGH")
        self.assertEqual(followup.status, "Pending")
        self.assertEqual(
            followup.notes, "Call back with the revised pricing"
        )
        self.assertEqual(followup.creator_department, "SALES")
        self.assertEqual(followup.assigned_department, "SALES")
        self.assertEqual(followup.owner_department, "SALES")

        history = (
            self.db.query(LeadStatusHistory)
            .filter(LeadStatusHistory.lead_id == self.lead.id)
            .all()
        )
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0].old_status, "NEW")
        self.assertEqual(history[0].new_status, "CONTACTED")

        activities = (
            self.db.query(LeadActivity)
            .filter(LeadActivity.lead_id == self.lead.id)
            .all()
        )
        activity_types = [activity.activity_type for activity in activities]
        self.assertIn("STATUS_CHANGED", activity_types)
        self.assertIn("FOLLOW_UP_SCHEDULED", activity_types)

    def test_repeated_explicit_followup_reschedules_instead_of_duplicating(self):
        first_date = date.today() + timedelta(days=2)
        second_date = date.today() + timedelta(days=4)

        self._change(
            "CONTACTED",
            followup_date=first_date,
            followup_time="11:30 AM",
            followup_priority="HIGH",
            followup_notes="First schedule",
        )
        self._change(
            "QUALIFIED",
            followup_date=second_date,
            followup_time="04:15 PM",
            followup_priority="LOW",
            followup_notes="Revised schedule",
        )

        followups = (
            self.db.query(Followup)
            .filter(Followup.lead_id == self.lead.id)
            .all()
        )
        self.assertEqual(len(followups), 1)
        followup = followups[0]
        self.assertEqual(followup.followup_date, second_date)
        self.assertEqual(followup.followup_time, "04:15 PM")
        self.assertEqual(followup.priority, "LOW")
        self.assertEqual(followup.notes, "Revised schedule")
        self.assertEqual(followup.status, "Pending")
        self.assertFalse(followup.reminder_sent)

        actions = [
            row.action
            for row in self.db.query(FollowupHistory)
            .filter(FollowupHistory.followup_id == followup.id)
            .order_by(FollowupHistory.id.asc())
            .all()
        ]
        self.assertEqual(actions, ["CREATED", "RESCHEDULED"])

    def test_terminal_status_is_exempt(self):
        result = self._change("LOST")

        self.assertEqual(result.status, "LOST")
        self.db.refresh(self.lead)
        self.assertEqual(self.lead.status, "LOST")
        self.assertEqual(self._followup_count(), 0)

    def test_trial_status_is_exempt(self):
        result = self._change("TRIAL")

        self.assertEqual(result.status, "TRIAL")
        self.db.refresh(self.lead)
        self.assertEqual(self.lead.status, "TRIAL")
        self.assertEqual(self._followup_count(), 0)

    def test_past_followup_date_is_rejected(self):
        with self.assertRaises(HTTPException) as ctx:
            self._change(
                "CONTACTED",
                followup_date=date.today() - timedelta(days=2),
            )
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("past", ctx.exception.detail.lower())

        self.db.rollback()
        self.db.refresh(self.lead)
        self.assertEqual(self.lead.status, "NEW")
        self.assertEqual(self._followup_count(), 0)

    def test_invalid_priority_is_rejected(self):
        with self.assertRaises(HTTPException) as ctx:
            self._change(
                "CONTACTED",
                followup_date=date.today() + timedelta(days=2),
                followup_priority="URGENT",
            )
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("priority", ctx.exception.detail.lower())

        self.db.rollback()
        self.db.refresh(self.lead)
        self.assertEqual(self.lead.status, "NEW")
        self.assertEqual(self._followup_count(), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
