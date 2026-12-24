"""Tests for the Sales Lead workspace, Sales hierarchy drill-down and migration.

Covers:
* strict Sales Lead team scoping (dashboard, My Team, employee detail)
* Sales Manager / Admin hierarchy overview, options and filtered lists
* unified de-duplicated activity stream (calls, recordings, notes, follow-ups,
  quotations, assignments, status history, creation fallback)
* hierarchy assignment mutation + audit log and rejection rules
* follow-up reminder ownership (creator-only) while visibility is team-scoped
* dashboard context routing and response shapes
* idempotent, non-destructive SALES_LEAD permission migration
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import models  # noqa: F401 - register every ORM model/table
from database import Base
from models.activity import LeadActivity
from models.audit_log import AuditLog
from models.call_log import CallLog
from models.call_note import CallNote
from models.employee import Employee
from models.followup import Followup
from models.lead import Lead, LeadAssignment, LeadStatusHistory
from models.quotation import Quotation
from models.role import Role, RolePermission
from models.sales_target import SalesTarget
from models.user import User
from routers import reports
from services import sales_lead_service as svc
from services.hierarchy_service import (
    ROLE_SALES_EXECUTIVE,
    ROLE_SALES_LEAD,
    ROLE_SALES_MANAGER,
    get_eligible_managers,
    reassign_manager_reports,
    validate_reporting_manager,
)
from services.permission_catalog import SYSTEM_MODULES
from services.permission_service import get_default_role_permissions
from utils.timezone import get_ist_now


class SalesLeadWorkspaceTest(unittest.TestCase):
    """End-to-end service tests on a fresh in-memory SQLite database."""

    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:", connect_args={"check_same_thread": False}
        )
        Base.metadata.create_all(bind=self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.db = self.Session()
        self.now = get_ist_now()
        self.today = self.now.date()
        self._seed()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    # ------------------------------------------------------------------
    # Seed helpers
    # ------------------------------------------------------------------
    def _user(self, username, role, department, *, active=True):
        user = User(
            username=username,
            hashed_password="test-hash",
            role=role,
            department=department,
            is_active=active,
        )
        self.db.add(user)
        self.db.flush()
        return user

    def _employee(
        self,
        name,
        user,
        role,
        department,
        *,
        manager=None,
        status="ACTIVE",
        phone="9000000000",
    ):
        emp = Employee(
            user_id=user.id if user else None,
            name=name,
            email=f"{name.lower().replace(' ', '.')}@example.test",
            phone=phone,
            username=user.username if user else name.lower().replace(" ", "."),
            role=role,
            department=department,
            status=status,
        )
        if manager is not None:
            emp.manager_id = manager.id
            emp.reporting_manager_id = manager.user_id if manager.user_id else manager.id
        self.db.add(emp)
        self.db.flush()
        if user is not None and manager is not None:
            user.reporting_manager_id = manager.user_id if manager.user_id else None
            self.db.flush()
        return emp

    def _lead(self, name, assigned_to, status, *, department_id=None, **kwargs):
        lead = Lead(
            name=name,
            phone=f"98{abs(hash(name)) % 100000000:08d}",
            email=f"{name.lower().replace(' ', '.')}@lead.test",
            source="Manual",
            status=status,
            assigned_to=assigned_to.id if assigned_to else None,
            department_id=department_id,
            created_at=self.now,
            updated_at=self.now,
            **kwargs,
        )
        self.db.add(lead)
        self.db.flush()
        return lead

    def _call(
        self,
        key,
        employee,
        lead,
        status,
        duration,
        *,
        created_at=None,
        recording_url=None,
    ):
        call = CallLog(
            lead_id=lead.id if lead else None,
            employee_id=employee.id,
            provider="TESTPBX",
            provider_call_id=f"TEST-CALL-{key}",
            from_number="1001",
            to_number=lead.phone if lead else "9999999999",
            call_status=status,
            call_direction="OUTBOUND",
            duration_seconds=duration,
            recording_url=recording_url,
            created_at=created_at or self.now,
        )
        self.db.add(call)
        self.db.flush()
        return call

    def _followup(
        self,
        lead,
        assigned_to,
        created_by,
        *,
        followup_date,
        status="Pending",
        reminder_owner=None,
        created_at=None,
        completed_at=None,
        notes="Follow up note",
    ):
        followup = Followup(
            lead_id=lead.id,
            assigned_to=assigned_to.id,
            created_by=created_by.id,
            reminder_owner_id=(reminder_owner or created_by).id,
            followup_date=followup_date,
            followup_time="10:00 AM",
            notes=notes,
            priority="MEDIUM",
            followup_type="CALL",
            status=status,
            creator_department="SALES",
            assigned_department="SALES",
            owner_department="SALES",
            created_at=created_at or self.now,
            updated_at=completed_at or created_at or self.now,
            completed_at=completed_at,
            completed_by=assigned_to.id if completed_at else None,
        )
        self.db.add(followup)
        self.db.flush()
        return followup

    def _activity(
        self,
        lead,
        employee,
        activity_type,
        description,
        *,
        created_at=None,
        related_entity_type=None,
        related_entity_id=None,
        department="SALES",
    ):
        activity = LeadActivity(
            lead_id=lead.id if lead else None,
            employee_id=employee.id if employee else None,
            performed_by=employee.id if employee else None,
            activity_type=activity_type,
            related_entity_type=related_entity_type,
            related_entity_id=related_entity_id,
            department=department,
            description=description,
            created_at=created_at or self.now,
        )
        self.db.add(activity)
        self.db.flush()
        return activity

    def _seed(self):
        # Organisation ---------------------------------------------------
        self.admin_user = self._user("admin_test", "ADMIN", "ADMINISTRATION")

        self.mgr1_user = self._user("mgr1_test", "SALES_MANAGER", "SALES")
        self.mgr1 = self._employee(
            "Manager One", self.mgr1_user, "SALES_MANAGER", "SALES", phone="9100000001"
        )
        self.mgr2_user = self._user("mgr2_test", "SALES_MANAGER", "SALES")
        self.mgr2 = self._employee(
            "Manager Two", self.mgr2_user, "SALES_MANAGER", "SALES", phone="9100000002"
        )

        self.lead1_user = self._user("lead1_test", "SALES_LEAD", "SALES")
        self.lead1 = self._employee(
            "Lead One", self.lead1_user, "SALES_LEAD", "SALES",
            manager=self.mgr1, phone="9200000001",
        )
        self.lead2_user = self._user("lead2_test", "SALES_LEAD", "SALES")
        self.lead2 = self._employee(
            "Lead Two", self.lead2_user, "SALES_LEAD", "SALES",
            manager=self.mgr1, phone="9200000002",
        )
        self.lead3_user = self._user("lead3_test", "SALES_LEAD", "SALES")
        self.lead3 = self._employee(
            "Lead Three", self.lead3_user, "SALES_LEAD", "SALES",
            manager=self.mgr2, phone="9200000003",
        )

        self.exec1_user = self._user("exec1_test", "SALES_EXECUTIVE", "SALES")
        self.exec1 = self._employee(
            "Exec One", self.exec1_user, "SALES_EXECUTIVE", "SALES",
            manager=self.lead1, phone="9300000001",
        )
        self.exec2_user = self._user("exec2_test", "SALES_EXECUTIVE", "SALES")
        self.exec2 = self._employee(
            "Exec Two", self.exec2_user, "SALES_EXECUTIVE", "SALES",
            manager=self.lead1, phone="9300000002",
        )
        self.exec3_user = self._user("exec3_test", "SALES_EXECUTIVE", "SALES")
        self.exec3 = self._employee(
            "Exec Three", self.exec3_user, "SALES_EXECUTIVE", "SALES",
            manager=self.lead2, phone="9300000003",
        )
        self.exec4_user = self._user("exec4_test", "SALES_EXECUTIVE", "SALES")
        self.exec4 = self._employee(
            "Exec Four", self.exec4_user, "SALES_EXECUTIVE", "SALES",
            manager=self.lead3, phone="9300000004",
        )
        self.exec5_user = self._user("exec5_test", "SALES_EXECUTIVE", "SALES")
        self.exec5 = self._employee(
            "Exec Five", self.exec5_user, "SALES_EXECUTIVE", "SALES",
            manager=self.lead1, status="INACTIVE", phone="9300000005",
        )

        self.support_user = self._user("support_test", "SUPPORT_EXECUTIVE", "SUPPORT")
        self.support_emp = self._employee(
            "Support Person", self.support_user, "SUPPORT_EXECUTIVE", "SUPPORT"
        )
        self.finance_user = self._user("finance_test", "FINANCE", "FINANCE")
        self.finance_emp = self._employee(
            "Finance Person", self.finance_user, "FINANCE", "FINANCE"
        )
        self.bd_user = self._user("bd_test", "BD_EXECUTIVE", "BUSINESS_DEVELOPMENT")
        self.bd_emp = self._employee(
            "BD Person", self.bd_user, "BD_EXECUTIVE", "BUSINESS_DEVELOPMENT"
        )
        self.generic_sales_user = self._user("generic_sales", "EMPLOYEE", "SALES")
        self.generic_sales_emp = self._employee(
            "Generic Sales", self.generic_sales_user, "EMPLOYEE", "SALES",
            manager=self.lead2,
        )
        self.generic_support_user = self._user("generic_support", "EMPLOYEE", "SUPPORT")
        self.generic_support_emp = self._employee(
            "Generic Support", self.generic_support_user, "EMPLOYEE", "SUPPORT"
        )

        # Leads ----------------------------------------------------------
        self.lead_e1_new = self._lead("Alpha New", self.exec1, "NEW LEAD")
        self.lead_e1_contacted = self._lead("Alpha Contacted", self.exec1, "CONTACTED")
        self.lead_e1_interested = self._lead("Alpha Interested", self.exec1, "INTERESTED")
        self.lead_e1_won = self._lead(
            "Alpha Won",
            self.exec1,
            "WON",
            quotetask_quotation_amount=1500.0,
        )
        self.lead_e1_lost = self._lead("Alpha Lost", self.exec1, "LOST")
        self.lead_e2_new = self._lead("Beta New", self.exec2, "NEW LEAD")
        self.lead_l1_own = self._lead("Lead Own", self.lead1, "CONTACTED")
        self.lead_e3_new = self._lead("Gamma New", self.exec3, "NEW LEAD")
        self.lead_e4_interested = self._lead("Delta Interested", self.exec4, "INTERESTED")
        self.lead_unassigned = self._lead("Unassigned Lead", None, "NEW LEAD")
        self.lead_bd = self._lead(
            "BD Lead",
            self.bd_emp,
            "NEW LEAD",
            department_id="BUSINESS_DEVELOPMENT",
        )

        # Calls ----------------------------------------------------------
        self.call1 = self._call(
            "1",
            self.exec1,
            self.lead_e1_new,
            "ANSWERED",
            60,
            created_at=self.now - timedelta(minutes=30),
            recording_url="https://example.com/recordings/call1.mp3",
        )
        self.call2 = self._call(
            "2",
            self.exec1,
            self.lead_e1_contacted,
            "MISSED",
            0,
            created_at=self.now - timedelta(minutes=20),
        )
        self.call3 = self._call(
            "3",
            self.exec2,
            self.lead_e2_new,
            "ANSWERED",
            0,
            created_at=self.now - timedelta(minutes=10),
        )
        self.call4 = self._call(
            "4",
            self.exec3,
            self.lead_e3_new,
            "ANSWERED",
            90,
            created_at=self.now - timedelta(minutes=5),
        )

        # Follow-ups (creator-only reminder ownership) --------------------
        self.f1 = self._followup(
            self.lead_e1_new,
            self.exec1,
            self.exec1,
            followup_date=self.today - timedelta(days=3),
            reminder_owner=self.exec1,
            created_at=self.now - timedelta(hours=5),
            notes="Overdue E1 follow-up",
        )
        # Created by the Sales Lead for an executive -> the Lead owns the
        # reminder even though the executive is assigned.
        self.f2 = self._followup(
            self.lead_e1_contacted,
            self.exec1,
            self.lead1,
            followup_date=self.today,
            reminder_owner=self.lead1,
            created_at=self.now - timedelta(hours=4),
            notes="Today follow-up from Lead",
        )
        self.f3 = self._followup(
            self.lead_e2_new,
            self.exec2,
            self.exec2,
            followup_date=self.today + timedelta(days=2),
            reminder_owner=self.exec2,
            created_at=self.now - timedelta(hours=3),
            notes="Upcoming E2 follow-up",
        )
        self.f4 = self._followup(
            self.lead_e2_new,
            self.exec2,
            self.exec2,
            followup_date=self.today - timedelta(days=1),
            status="Completed",
            reminder_owner=self.exec2,
            created_at=self.now - timedelta(hours=2),
            completed_at=self.now - timedelta(hours=1),
            notes="Completed E2 follow-up",
        )
        self.f5 = self._followup(
            self.lead_e3_new,
            self.exec3,
            self.exec3,
            followup_date=self.today - timedelta(days=2),
            reminder_owner=self.exec3,
            created_at=self.now - timedelta(hours=2),
            notes="E3 follow-up",
        )
        self.f_bd = self._followup(
            self.lead_bd,
            self.bd_emp,
            self.bd_emp,
            followup_date=self.today,
            reminder_owner=self.bd_emp,
            created_at=self.now,
            notes="BD follow-up",
        )
        # The BD follow-up is owned by the BD department despite the helper's
        # default Sales snapshot.
        self.f_bd.creator_department = "BUSINESS_DEVELOPMENT"
        self.f_bd.assigned_department = "BUSINESS_DEVELOPMENT"
        self.f_bd.owner_department = "BUSINESS_DEVELOPMENT"

        # Call note on call2 --------------------------------------------
        self.note1 = CallNote(
            call_id=self.call2.id,
            lead_id=self.lead_e1_contacted.id,
            note="Customer asked for a callback tomorrow",
            created_by=self.exec1.id,
            created_at=self.now - timedelta(minutes=20),
            updated_at=self.now - timedelta(minutes=20),
        )
        self.db.add(self.note1)
        self.db.flush()

        # Base activities ------------------------------------------------
        self.a1 = self._activity(
            self.lead_e1_new,
            self.exec1,
            "CREATED",
            "Lead created",
            created_at=self.now - timedelta(hours=6),
            related_entity_type="LEAD",
            related_entity_id=self.lead_e1_new.id,
        )
        self.a2 = self._activity(
            self.lead_e1_new,
            self.exec1,
            "CALL",
            "Outbound call completed",
            created_at=self.call1.created_at,
            related_entity_type="CALL",
            related_entity_id=self.call1.id,
        )
        self.a3 = self._activity(
            self.lead_e1_new,
            self.exec1,
            "FOLLOW_UP_CREATED",
            "Follow-up scheduled",
            created_at=self.f1.created_at,
            related_entity_type="FOLLOWUP",
            related_entity_id=self.f1.id,
        )
        self.a4 = self._activity(
            self.lead_e1_won,
            self.exec1,
            "STATUS_CHANGED",
            "Status changed: CONTACTED -> WON",
            created_at=self.now - timedelta(hours=5, minutes=40),
        )
        self.a5 = self._activity(
            self.lead_e1_contacted,
            self.exec1,
            "NOTE_ADDED",
            "Call note added",
            created_at=self.note1.created_at,
            related_entity_type="CALL",
            related_entity_id=self.call2.id,
        )
        self.a6 = self._activity(
            self.lead_e3_new,
            self.exec3,
            "NOTE_ADDED",
            "Out of Lead One branch",
            created_at=self.now - timedelta(hours=6, minutes=10),
        )
        self.a7 = self._activity(
            self.lead_bd,
            self.bd_emp,
            "NOTE_ADDED",
            "BD activity",
            created_at=self.now - timedelta(hours=6, minutes=20),
            department="BUSINESS_DEVELOPMENT",
        )
        self.a8 = self._activity(
            self.lead_l1_own,
            self.lead1,
            "NOTE_ADDED",
            "Lead One own note",
            created_at=self.now - timedelta(hours=6, minutes=30),
        )

        # Supplemental records without base activities ---------------------
        self.assignment = LeadAssignment(
            lead_id=self.lead_e2_new.id,
            assigned_to=self.exec2.id,
            assigned_by=self.lead1.id,
            assigned_at=self.now - timedelta(hours=7),
            assignment_method="MANUAL",
            notes="Assigned by Lead One",
        )
        self.db.add(self.assignment)
        self.status_history = LeadStatusHistory(
            lead_id=self.lead_e1_interested.id,
            old_status="CONTACTED",
            new_status="INTERESTED",
            changed_by=self.exec1.id,
            changed_at=self.now - timedelta(hours=7, minutes=10),
        )
        self.db.add(self.status_history)
        self.quotation = Quotation(
            doc_type="quotation",
            doc_number="QUO-TEST-0001",
            status="issued",
            payment_status="unpaid",
            lead_id=self.lead_e1_interested.id,
            created_by=self.exec1.id,
            assigned_to=self.exec1.id,
            customer_name=self.lead_e1_interested.name,
            company_name="Alpha Co",
            grand_total=500.0,
            issue_date=self.now - timedelta(hours=7, minutes=20),
            created_at=self.now - timedelta(hours=7, minutes=20),
            updated_at=self.now - timedelta(hours=7, minutes=20),
        )
        self.db.add(self.quotation)
        self.db.flush()

        # Targets for the current month ------------------------------------
        self.month_targets = {}
        for emp, amount in (
            (self.exec1, 3000.0),
            (self.exec2, 1000.0),
            (self.lead1, 500.0),
        ):
            target = SalesTarget(
                employee_id=emp.id,
                target_amount=amount,
                period_type="monthly",
                period_month=self.now.month,
                period_year=self.now.year,
                created_by=self.admin_user.id,
            )
            self.db.add(target)
            self.month_targets[emp.id] = target

        self.db.commit()

    # ------------------------------------------------------------------
    # Small helpers
    # ------------------------------------------------------------------
    def _assert_http_error(self, code, func, *args, **kwargs):
        with self.assertRaises(HTTPException) as ctx:
            func(*args, **kwargs)
        self.assertEqual(ctx.exception.status_code, code, ctx.exception.detail)
        return ctx.exception

    def _by_id(self, rows, key="employee_id"):
        return {row.get(key): row for row in rows}

    # ------------------------------------------------------------------
    # Sales Lead dashboard / My Team / employee detail
    # ------------------------------------------------------------------
    def test_sales_lead_dashboard_metrics_and_scope(self):
        payload = svc.get_sales_lead_dashboard(self.lead1_user, self.db)
        scope = payload["scope"]
        self.assertEqual(payload["role"], "SALES_LEAD")
        self.assertEqual(payload["department"], "SALES")
        self.assertFalse(scope["include_unassigned"])
        self.assertEqual(
            set(scope["scope_ids"]),
            {self.lead1.id, self.exec1.id, self.exec2.id, self.exec5.id},
        )
        self.assertEqual(
            set(scope["member_ids"]),
            {self.exec1.id, self.exec2.id, self.exec5.id},
        )

        summary = payload["summary"]
        # Strictly Lead One + E1 + E2 + inactive E5 leads; no E3/E4/unassigned/BD.
        self.assertEqual(summary["total_leads"], 7)
        self.assertEqual(summary["assigned_leads"], 7)
        self.assertEqual(summary["new_leads"], 2)
        self.assertEqual(summary["contacted_leads"], 6)
        # Interested is cumulative: the won deal has also passed the
        # interested stage.
        self.assertEqual(summary["interested_leads"], 2)
        self.assertEqual(summary["won_leads"], 1)
        self.assertEqual(summary["lost_leads"], 1)
        self.assertEqual(summary["won_lost"], {"won": 1, "lost": 1})

        self.assertEqual(summary["total_calls"], 3)
        self.assertEqual(summary["answered_calls"], 2)
        self.assertEqual(summary["connected_calls"], 1)
        self.assertEqual(summary["completed_calls"], 1)
        self.assertEqual(summary["missed_calls"], 1)
        self.assertEqual(summary["failed_calls"], 0)
        self.assertEqual(summary["total_call_duration_seconds"], 60)
        self.assertEqual(summary["connected_call_duration_seconds"], 60)

        self.assertEqual(summary["pending_followups"], 3)
        self.assertEqual(summary["overdue_followups"], 1)
        self.assertEqual(summary["today_followups"], 1)
        self.assertEqual(summary["completed_followups"], 1)
        self.assertEqual(summary["total_followups"], 4)

        self.assertEqual(summary["revenue"], 1500.0)
        self.assertEqual(summary["converted_deals"], 1)
        self.assertEqual(summary["target_amount"], 4500.0)
        self.assertEqual(summary["remaining_target"], 3000.0)
        self.assertEqual(summary["achievement_percentage"], 33.3)
        self.assertEqual(summary["sales_achievement"], 33.3)
        self.assertEqual(summary["conversion_rate"], 14.3)
        self.assertEqual(summary["total_employees"], 3)
        self.assertEqual(summary["active_employees"], 2)

        # Own performance includes Lead One's own lead and target.
        own = payload["my_performance"]
        self.assertEqual(own["total_leads"], 1)
        self.assertEqual(own["target_amount"], 500.0)

        team = self._by_id(payload["team_performance"])
        self.assertEqual(
            set(team.keys()), {self.exec1.id, self.exec2.id, self.exec5.id}
        )
        e1 = team[self.exec1.id]
        self.assertEqual(e1["employee_code"], f"EMP-{self.exec1.id:04d}")
        self.assertEqual(e1["assigned_leads"], 5)
        self.assertEqual(e1["completed_calls"], 1)
        self.assertEqual(e1["total_calls"], 2)
        self.assertEqual(e1["pending_followups"], 2)
        self.assertEqual(e1["won_lost"], {"won": 1, "lost": 1})
        self.assertEqual(e1["revenue"], 1500.0)
        self.assertEqual(e1["target_amount"], 3000.0)
        self.assertEqual(e1["sales_achievement"], 50.0)
        self.assertIsNotNone(e1["last_activity_at"])
        self.assertIsNotNone(e1["email"])
        self.assertIsNotNone(e1["phone"])
        self.assertEqual(e1["designation"], "Sales Executive")
        e2 = team[self.exec2.id]
        self.assertEqual(e2["assigned_leads"], 1)
        self.assertEqual(e2["completed_calls"], 0)
        self.assertEqual(e2["total_calls"], 1)
        self.assertEqual(e2["pending_followups"], 1)
        self.assertEqual(e2["target_amount"], 1000.0)
        e5 = team[self.exec5.id]
        self.assertEqual(e5["status"], "INACTIVE")
        self.assertEqual(e5["assigned_leads"], 0)

        # Team-scoped follow-up sections exclude other branches/BD.
        self.assertEqual(payload["followup_summary"]["today"], 1)
        self.assertEqual(payload["followup_summary"]["overdue"], 1)
        self.assertEqual(payload["followup_summary"]["upcoming"], 2)
        self.assertEqual(len(payload["overdue_followups"]), 1)
        self.assertEqual(len(payload["today_followup_items"]), 1)
        self.assertEqual(len(payload["upcoming_followups"]), 2)

        # Creator-only reminders for Lead One: only f2 is owned by the Lead.
        self.assertEqual(payload["reminder_today_followups"], 1)
        self.assertEqual(payload["reminder_overdue_follow_ups"], 0)
        self.assertEqual(payload["reminder_upcoming_followups"][0]["id"], self.f2.id)

        # Recent activities are restricted to the Lead's own branch.
        all_recent = svc.get_sales_lead_dashboard(
            self.lead1_user, self.db, activity_limit=50
        )["recent_activities"]
        self.assertTrue(all_recent)
        lead_ids = {event.get("lead_id") for event in all_recent}
        self.assertNotIn(self.lead_e3_new.id, lead_ids)
        self.assertNotIn(self.lead_e4_interested.id, lead_ids)
        self.assertNotIn(self.lead_unassigned.id, lead_ids)
        self.assertNotIn(self.lead_bd.id, lead_ids)
        for event in all_recent:
            self.assertNotEqual(event.get("employee_id"), self.exec3.id)
            self.assertNotEqual(event.get("employee_id"), self.bd_emp.id)

    def test_sales_manager_and_admin_dashboard_scopes(self):
        mgr_payload = svc.get_sales_lead_dashboard(self.mgr1_user, self.db)
        mgr_scope = mgr_payload["scope"]
        self.assertEqual(mgr_payload["role"], "SALES_MANAGER")
        self.assertTrue(mgr_scope["include_unassigned"])
        # The legacy generic EMPLOYEE role in SALES resolves as a Sales
        # Executive team member and is included in the roster scope.
        self.assertEqual(
            set(mgr_scope["scope_ids"]),
            {
                self.mgr1.id,
                self.lead1.id,
                self.lead2.id,
                self.exec1.id,
                self.exec2.id,
                self.exec3.id,
                self.exec5.id,
                self.generic_sales_emp.id,
            },
        )
        summary = mgr_payload["summary"]
        self.assertEqual(summary["total_leads"], 9)  # + E3 lead + unassigned
        self.assertEqual(summary["new_leads"], 4)
        self.assertEqual(summary["contacted_leads"], 7)  # E3 lead called by call4
        self.assertEqual(summary["interested_leads"], 2)
        self.assertEqual(summary["won_leads"], 1)
        self.assertEqual(summary["lost_leads"], 1)
        self.assertEqual(summary["total_calls"], 4)
        self.assertEqual(summary["answered_calls"], 3)
        self.assertEqual(summary["connected_calls"], 2)
        self.assertEqual(summary["missed_calls"], 1)
        self.assertEqual(summary["pending_followups"], 4)
        self.assertEqual(summary["completed_followups"], 1)
        self.assertEqual(summary["overdue_followups"], 2)
        self.assertEqual(summary["target_amount"], 4500.0)
        self.assertEqual(summary["revenue"], 1500.0)
        self.assertEqual(summary["total_employees"], 7)
        self.assertEqual(summary["active_employees"], 6)

        team = self._by_id(mgr_payload["team_performance"])
        self.assertEqual(
            set(team.keys()),
            {
                self.lead1.id,
                self.lead2.id,
                self.exec1.id,
                self.exec2.id,
                self.exec3.id,
                self.exec5.id,
                self.generic_sales_emp.id,
            },
        )
        self.assertNotIn(self.mgr2.id, team)
        self.assertNotIn(self.lead3.id, team)
        self.assertNotIn(self.exec4.id, team)
        self.assertEqual(team[self.exec3.id]["assigned_leads"], 1)
        self.assertEqual(team[self.exec3.id]["connected_calls"], 1)
        self.assertEqual(team[self.generic_sales_emp.id]["assigned_leads"], 0)

        # Manager reminders are creator-only (Manager One created none).
        self.assertEqual(mgr_payload["reminder_today_followups"], 0)
        self.assertEqual(mgr_payload["reminder_overdue_follow_ups"], 0)
        self.assertEqual(mgr_payload["reminder_upcoming_followups"], [])

        admin_payload = svc.get_sales_lead_dashboard(self.admin_user, self.db)
        admin_scope = admin_payload["scope"]
        self.assertEqual(admin_payload["role"], "ADMIN")
        self.assertTrue(admin_scope["include_unassigned"])
        self.assertEqual(
            set(admin_scope["scope_ids"]),
            {
                self.mgr1.id,
                self.mgr2.id,
                self.lead1.id,
                self.lead2.id,
                self.lead3.id,
                self.exec1.id,
                self.exec2.id,
                self.exec3.id,
                self.exec4.id,
                self.exec5.id,
                self.generic_sales_emp.id,
            },
        )
        admin_summary = admin_payload["summary"]
        # BD lead is excluded; unassigned Sales lead is included.
        self.assertEqual(admin_summary["total_leads"], 10)
        self.assertEqual(admin_summary["new_leads"], 4)
        self.assertEqual(admin_summary["contacted_leads"], 8)
        self.assertEqual(admin_summary["interested_leads"], 3)
        self.assertEqual(admin_summary["total_calls"], 4)
        self.assertEqual(admin_summary["connected_calls"], 2)
        self.assertEqual(admin_summary["pending_followups"], 4)
        self.assertEqual(admin_summary["total_employees"], 11)
        self.assertEqual(admin_summary["active_employees"], 10)

    def test_dashboard_role_and_department_rejections(self):
        forbidden_users = [
            self.exec1_user,
            self.support_user,
            self.finance_user,
            self.bd_user,
            self.generic_sales_user,
            self.generic_support_user,
        ]
        for user in forbidden_users:
            with self.subTest(user=user.username):
                self._assert_http_error(
                    403, svc.get_sales_lead_dashboard, user, self.db
                )
        # Team / employee detail share the same authorization gate.
        self._assert_http_error(403, svc.get_my_team, self.exec1_user, self.db)
        self._assert_http_error(
            403, svc.get_employee_detail, self.exec1_user, self.db, self.exec1.id
        )

    def test_my_team_and_filters(self):
        payload = svc.get_my_team(self.lead1_user, self.db)
        self.assertEqual(payload["total"], 3)
        self.assertEqual(
            {row["employee_id"] for row in payload["employees"]},
            {self.exec1.id, self.exec2.id, self.exec5.id},
        )
        names = [row["name"] for row in payload["employees"]]
        self.assertTrue(all("Exec" in name for name in names))
        for row in payload["employees"]:
            for key in (
                "employee_id",
                "employee_code",
                "name",
                "designation",
                "email",
                "phone",
                "status",
                "assigned_leads",
                "completed_calls",
                "pending_followups",
                "last_activity_at",
                "won_lost",
                "sales_achievement",
            ):
                self.assertIn(key, row)
        self.assertEqual(payload["summary"]["total_employees"], 3)
        self.assertEqual(payload["summary"]["active_employees"], 2)

        searched = svc.get_my_team(self.lead1_user, self.db, search="Exec One")
        self.assertEqual([row["employee_id"] for row in searched["employees"]], [self.exec1.id])

        inactive = svc.get_my_team(self.lead1_user, self.db, status_filter="INACTIVE")
        self.assertEqual([row["employee_id"] for row in inactive["employees"]], [self.exec5.id])

        executives = svc.get_my_team(
            self.lead1_user, self.db, role_filter="SALES_EXECUTIVE"
        )
        self.assertEqual(len(executives["employees"]), 3)
        leads = svc.get_my_team(self.lead1_user, self.db, role_filter="SALES_LEAD")
        self.assertEqual(leads["employees"], [])
        self.assertEqual(leads["total"], 0)

        mgr_team = svc.get_my_team(self.mgr1_user, self.db)
        self.assertEqual(mgr_team["total"], 7)
        self.assertIn(self.generic_sales_emp.id, {row["employee_id"] for row in mgr_team["employees"]})
        admin_team = svc.get_my_team(self.admin_user, self.db)
        self.assertEqual(admin_team["total"], 11)

        self._assert_http_error(
            400, svc.get_my_team, self.lead1_user, self.db,
            start_date="2026-02-10", end_date="2026-02-01",
        )

    def test_lead_assignment_targets_include_lead_role_without_self_assignment(self):
        from routers.leads import (
            can_assign_sales_employee,
            get_assignable_sales_employees,
        )

        lead_targets = {
            emp.id for emp in get_assignable_sales_employees(self.lead1_user, self.db)
        }
        self.assertEqual(lead_targets, {self.exec1.id, self.exec2.id})
        self.assertNotIn(self.lead1.id, lead_targets)
        self.assertTrue(can_assign_sales_employee(self.lead1_user, self.exec1, self.db))
        self.assertFalse(can_assign_sales_employee(self.lead1_user, self.lead1, self.db))
        self.assertFalse(can_assign_sales_employee(self.lead1_user, self.exec3, self.db))

        manager_targets = {
            emp.id for emp in get_assignable_sales_employees(self.mgr1_user, self.db)
        }
        self.assertIn(self.lead1.id, manager_targets)
        self.assertIn(self.generic_sales_emp.id, manager_targets)
        self.assertNotIn(self.mgr1.id, manager_targets)
        self.assertNotIn(self.exec4.id, manager_targets)

        admin_targets = {
            emp.id for emp in get_assignable_sales_employees(self.admin_user, self.db)
        }
        self.assertIn(self.lead1.id, admin_targets)
        self.assertIn(self.exec4.id, admin_targets)
        self.assertNotIn(self.support_emp.id, admin_targets)
        self.assertNotIn(self.bd_emp.id, admin_targets)
        self.assertTrue(can_assign_sales_employee(self.admin_user, self.lead1, self.db))

    def test_employee_detail_strict_scope(self):
        detail = svc.get_employee_detail(
            self.lead1_user, self.db, self.exec1.id, limit=50
        )
        self.assertEqual(detail["employee"]["employee_id"], self.exec1.id)
        self.assertEqual(detail["employee"]["manager_employee_id"], self.lead1.id)
        self.assertEqual(detail["metrics"]["total_leads"], 5)
        self.assertEqual(detail["leads_total"], 5)
        self.assertEqual(len(detail["leads"]), 5)
        self.assertEqual(detail["calls_total"], 2)
        call_ids = {call["id"] for call in detail["calls"]}
        self.assertEqual(call_ids, {self.call1.id, self.call2.id})
        recorded = next(call for call in detail["calls"] if call["id"] == self.call1.id)
        self.assertEqual(recorded["recording_url"], "https://example.com/recordings/call1.mp3")
        self.assertEqual(detail["followups_total"], 2)
        self.assertEqual(len(detail["pending_followups"]), 2)
        self.assertEqual([note["id"] for note in detail["notes"]], [self.note1.id])
        self.assertTrue(detail["timeline"])
        self.assertTrue(
            all(e.get("employee_id") == self.exec1.id for e in detail["timeline"])
        )

        # Inactive team member is still within scope.
        inactive = svc.get_employee_detail(self.lead1_user, self.db, self.exec5.id)
        self.assertEqual(inactive["employee"]["status"], "INACTIVE")

        # Other branch / unassigned / BD employees are denied.
        for employee in (self.exec3, self.exec4, self.lead2, self.bd_emp, self.support_emp):
            with self.subTest(employee=employee.name):
                self._assert_http_error(
                    403, svc.get_employee_detail, self.lead1_user, self.db, employee.id
                )
        # Lead One cannot use hierarchy-only employee detail even for own team.
        self._assert_http_error(
            403,
            svc.get_employee_detail,
            self.lead1_user,
            self.db,
            self.exec1.id,
            hierarchy_mode=True,
        )

        # Manager branch includes E3 but not E4 / BD.
        mgr_e3 = svc.get_employee_detail(self.mgr1_user, self.db, self.exec3.id)
        self.assertEqual(mgr_e3["employee"]["employee_id"], self.exec3.id)
        self.assertEqual(mgr_e3["metrics"]["total_leads"], 1)
        self._assert_http_error(
            403, svc.get_employee_detail, self.mgr1_user, self.db, self.exec4.id
        )
        self._assert_http_error(
            403, svc.get_employee_detail, self.mgr1_user, self.db, self.bd_emp.id
        )
        # Admin can inspect every Sales employee.
        admin_e4 = svc.get_employee_detail(self.admin_user, self.db, self.exec4.id)
        self.assertEqual(admin_e4["metrics"]["total_leads"], 1)
        self._assert_http_error(
            404, svc.get_employee_detail, self.admin_user, self.db, 999999
        )

    # ------------------------------------------------------------------
    # Hierarchy overview / options
    # ------------------------------------------------------------------
    def test_hierarchy_overview_and_options(self):
        mgr_view = svc.get_sales_hierarchy_overview(self.mgr1_user, self.db)
        self.assertEqual(mgr_view["employee_count"], 8)
        self.assertEqual(len(mgr_view["roots"]), 1)
        self.assertEqual(mgr_view["roots"][0]["employee_id"], self.mgr1.id)
        self.assertEqual(mgr_view["root_employee_id"], self.mgr1.id)
        self.assertEqual(
            mgr_view["role_counts"],
            {"SALES_MANAGER": 1, "SALES_LEAD": 2, "SALES_EXECUTIVE": 5},
        )
        self.assertEqual(
            {node["employee_id"] for node in mgr_view["nodes"]},
            {
                self.mgr1.id,
                self.lead1.id,
                self.lead2.id,
                self.exec1.id,
                self.exec2.id,
                self.exec3.id,
                self.exec5.id,
                self.generic_sales_emp.id,
            },
        )
        nodes = self._by_id(mgr_view["nodes"])
        # team_size counts descendants in the reporting branch (excluding self).
        self.assertEqual(nodes[self.mgr1.id]["team_size"], 7)
        self.assertEqual(nodes[self.lead1.id]["team_size"], 3)
        self.assertEqual(nodes[self.lead2.id]["team_size"], 2)
        self.assertEqual(nodes[self.lead2.id]["manager_employee_id"], self.mgr1.id)
        self.assertEqual(nodes[self.generic_sales_emp.id]["manager_employee_id"], self.lead2.id)
        self.assertEqual(nodes[self.lead1.id]["manager_employee_id"], self.mgr1.id)
        self.assertEqual(nodes[self.exec1.id]["manager_employee_id"], self.lead1.id)
        # Subtree totals cover assigned team members; the unassigned Sales lead
        # remains in the top-level overall totals only.
        self.assertEqual(nodes[self.mgr1.id]["totals"]["total_leads"], 8)
        self.assertEqual(nodes[self.lead1.id]["totals"]["total_leads"], 7)
        self.assertEqual(nodes[self.lead2.id]["totals"]["total_leads"], 1)
        self.assertEqual(nodes[self.mgr1.id]["totals"]["revenue"], 1500.0)
        self.assertEqual(mgr_view["totals"]["total_leads"], 9)

        admin_view = svc.get_sales_hierarchy_overview(self.admin_user, self.db)
        self.assertEqual(admin_view["employee_count"], 11)
        self.assertEqual(len(admin_view["roots"]), 2)
        self.assertEqual(
            admin_view["role_counts"],
            {"SALES_MANAGER": 2, "SALES_LEAD": 3, "SALES_EXECUTIVE": 6},
        )
        admin_nodes = self._by_id(admin_view["nodes"])
        self.assertEqual(admin_nodes[self.mgr2.id]["team_size"], 2)
        self.assertEqual(admin_nodes[self.mgr2.id]["totals"]["total_leads"], 1)
        self.assertEqual(admin_view["totals"]["total_leads"], 10)

        self._assert_http_error(
            403, svc.get_sales_hierarchy_overview, self.lead1_user, self.db
        )
        for user in (self.exec1_user, self.support_user, self.finance_user, self.bd_user):
            self._assert_http_error(
                403, svc.get_sales_hierarchy_overview, user, self.db
            )

        # Options ---------------------------------------------------------
        mgr_opts = svc.get_sales_hierarchy_options(self.mgr1_user, self.db)
        self.assertFalse(mgr_opts["can_assign_sales_leads"])
        self.assertTrue(mgr_opts["can_assign_sales_executives"])
        self.assertEqual(
            {e["employee_id"] for e in mgr_opts["assignable_employees"]},
            {self.exec1.id, self.exec2.id, self.exec3.id, self.generic_sales_emp.id},
        )
        self.assertEqual(
            {e["employee_id"] for e in mgr_opts["managers"]},
            {self.mgr1.id, self.lead1.id, self.lead2.id},
        )
        self.assertEqual(
            {e["employee_id"] for e in mgr_opts["sales_leads"]},
            {self.lead1.id, self.lead2.id},
        )

        admin_opts = svc.get_sales_hierarchy_options(self.admin_user, self.db)
        self.assertTrue(admin_opts["can_assign_sales_leads"])
        self.assertEqual(
            {e["employee_id"] for e in admin_opts["assignable_employees"]},
            {
                self.lead1.id,
                self.lead2.id,
                self.lead3.id,
                self.exec1.id,
                self.exec2.id,
                self.exec3.id,
                self.exec4.id,
                self.generic_sales_emp.id,
            },
        )
        self.assertEqual(
            {e["employee_id"] for e in admin_opts["managers"]},
            {
                self.mgr1.id,
                self.mgr2.id,
                self.lead1.id,
                self.lead2.id,
                self.lead3.id,
            },
        )
        self.assertEqual(
            set(admin_opts["manager_options_by_employee_role"].keys()),
            {"SALES_LEAD", "SALES_EXECUTIVE"},
        )
        self._assert_http_error(
            403, svc.get_sales_hierarchy_options, self.lead1_user, self.db
        )

    # ------------------------------------------------------------------
    # Hierarchy assignment
    # ------------------------------------------------------------------
    def test_admin_assigns_executive_and_writes_audit_log(self):
        result = svc.assign_sales_hierarchy(
            self.admin_user,
            self.db,
            employee_id=self.exec1.id,
            manager_employee_id=self.lead2.id,
        )
        self.assertTrue(result["success"])
        self.assertEqual(result["employee"]["manager_employee_id"], self.lead2.id)
        self.assertEqual(result["previous_manager"]["employee_id"], self.lead1.id)

        self.db.refresh(self.exec1)
        self.db.refresh(self.exec1_user)
        self.assertEqual(self.exec1.manager_id, self.lead2.id)
        self.assertEqual(self.exec1.reporting_manager_id, self.lead2_user.id)
        self.assertEqual(self.exec1_user.reporting_manager_id, self.lead2_user.id)

        audits = (
            self.db.query(AuditLog)
            .filter(AuditLog.action == "SALES_HIERARCHY_ASSIGNMENT")
            .all()
        )
        self.assertEqual(len(audits), 1)
        audit = audits[0]
        self.assertEqual(audit.entity_type, "EMPLOYEE")
        self.assertEqual(audit.entity_id, str(self.exec1.id))
        self.assertEqual(audit.user_id, self.admin_user.id)
        details = json.loads(audit.details)
        self.assertEqual(details["employee_id"], self.exec1.id)
        self.assertEqual(details["new_manager_employee_id"], self.lead2.id)
        self.assertEqual(details["previous"]["resolved_manager_employee_id"], self.lead1.id)
        self.assertEqual(details["actor_role"], "ADMIN")

        # Team scopes immediately reflect the move.
        l1_scope = svc.get_sales_scope(self.lead1_user, self.db)
        l2_scope = svc.get_sales_scope(self.lead2_user, self.db)
        self.assertNotIn(self.exec1.id, l1_scope.scope_ids)
        self.assertIn(self.exec1.id, l2_scope.scope_ids)
        self.assertEqual(
            {row["employee_id"] for row in svc.get_my_team(self.lead2_user, self.db)["employees"]},
            {self.exec1.id, self.exec3.id, self.generic_sales_emp.id},
        )

    def test_admin_assigns_sales_lead_and_reporting_manager_fallback(self):
        # reporting_manager_id resolves an employee id when no manager_employee_id.
        result = svc.assign_sales_hierarchy(
            self.admin_user,
            self.db,
            employee_id=self.lead1.id,
            reporting_manager_id=self.mgr2.id,
        )
        self.assertTrue(result["success"])
        self.db.refresh(self.lead1)
        self.db.refresh(self.lead1_user)
        self.assertEqual(self.lead1.manager_id, self.mgr2.id)
        self.assertEqual(self.lead1.reporting_manager_id, self.mgr2_user.id)
        self.assertEqual(self.lead1_user.reporting_manager_id, self.mgr2_user.id)

        # Lead One and its team now belong to Manager Two's branch.
        scope = svc.get_sales_scope(self.mgr2_user, self.db)
        self.assertIn(self.lead1.id, scope.scope_ids)
        self.assertIn(self.exec1.id, scope.scope_ids)
        self.assertNotIn(self.lead1.id, svc.get_sales_scope(self.mgr1_user, self.db).scope_ids)

        # A Sales Executive can also be reassigned directly to a Sales Manager.
        exec_result = svc.assign_sales_hierarchy(
            self.admin_user,
            self.db,
            employee_id=self.exec2.id,
            manager_employee_id=self.mgr1.id,
        )
        self.assertTrue(exec_result["success"])
        self.db.refresh(self.exec2)
        self.assertEqual(self.exec2.manager_id, self.mgr1.id)

    def test_manager_assigns_own_branch_executive_only(self):
        result = svc.assign_sales_hierarchy(
            self.mgr1_user,
            self.db,
            employee_id=self.exec1.id,
            manager_employee_id=self.mgr1.id,
        )
        self.assertTrue(result["success"])
        self.db.refresh(self.exec1)
        self.assertEqual(self.exec1.manager_id, self.mgr1.id)
        self.assertEqual(self.exec1.reporting_manager_id, self.mgr1_user.id)
        audit = (
            self.db.query(AuditLog)
            .filter(AuditLog.action == "SALES_HIERARCHY_ASSIGNMENT")
            .one()
        )
        self.assertEqual(audit.user_id, self.mgr1_user.id)
        self.assertEqual(json.loads(audit.details)["actor_role"], "SALES_MANAGER")

        # Cross-branch executive.
        self._assert_http_error(
            403,
            svc.assign_sales_hierarchy,
            self.mgr1_user,
            self.db,
            employee_id=self.exec4.id,
            manager_employee_id=self.lead2.id,
        )
        # Manager outside the caller's branch.
        self._assert_http_error(
            403,
            svc.assign_sales_hierarchy,
            self.mgr1_user,
            self.db,
            employee_id=self.exec1.id,
            manager_employee_id=self.lead3.id,
        )
        # Sales Managers cannot reassign Sales Leads.
        self._assert_http_error(
            403,
            svc.assign_sales_hierarchy,
            self.mgr1_user,
            self.db,
            employee_id=self.lead1.id,
            manager_employee_id=self.mgr2.id,
        )
        # Sales Leads cannot change the hierarchy at all.
        self._assert_http_error(
            403,
            svc.assign_sales_hierarchy,
            self.lead1_user,
            self.db,
            employee_id=self.exec1.id,
            manager_employee_id=self.lead1.id,
        )

    def test_hierarchy_assignment_rejections(self):
        # Sales Lead must report to a Sales Manager.
        self._assert_http_error(
            400,
            svc.assign_sales_hierarchy,
            self.admin_user,
            self.db,
            employee_id=self.lead1.id,
            manager_employee_id=self.exec1.id,
        )
        # Executive cannot manage another executive.
        self._assert_http_error(
            400,
            svc.assign_sales_hierarchy,
            self.admin_user,
            self.db,
            employee_id=self.exec1.id,
            manager_employee_id=self.exec2.id,
        )
        # Inactive target and inactive manager.
        self._assert_http_error(
            400,
            svc.assign_sales_hierarchy,
            self.admin_user,
            self.db,
            employee_id=self.exec5.id,
            manager_employee_id=self.lead1.id,
        )
        inactive_mgr_user = self._user("inactive_mgr", "SALES_MANAGER", "SALES", active=False)
        inactive_mgr = self._employee(
            "Inactive Manager", inactive_mgr_user, "SALES_MANAGER", "SALES",
            status="INACTIVE",
        )
        self._assert_http_error(
            400,
            svc.assign_sales_hierarchy,
            self.admin_user,
            self.db,
            employee_id=self.exec1.id,
            manager_employee_id=inactive_mgr.id,
        )
        # Non-Sales employee cannot enter the Sales hierarchy.
        self._assert_http_error(
            400,
            svc.assign_sales_hierarchy,
            self.admin_user,
            self.db,
            employee_id=self.support_emp.id,
            manager_employee_id=self.lead1.id,
        )
        self._assert_http_error(
            400,
            svc.assign_sales_hierarchy,
            self.admin_user,
            self.db,
            employee_id=self.exec1.id,
            manager_employee_id=self.support_emp.id,
        )
        # Missing entities.
        self._assert_http_error(
            404,
            svc.assign_sales_hierarchy,
            self.admin_user,
            self.db,
            employee_id=999999,
            manager_employee_id=self.lead1.id,
        )
        self._assert_http_error(
            404,
            svc.assign_sales_hierarchy,
            self.admin_user,
            self.db,
            employee_id=self.exec1.id,
            manager_employee_id=999999,
        )

    def test_hierarchy_assignment_cycle_detection(self):
        # Create a legacy manager that already reports to Lead One; assigning
        # Lead One under that manager would close a reporting cycle.
        cycle_user = self._user("cycle_mgr", "SALES_MANAGER", "SALES")
        cycle_mgr = self._employee(
            "Cycle Manager", cycle_user, "SALES_MANAGER", "SALES",
            manager=self.lead1,
        )
        err = self._assert_http_error(
            400,
            svc.assign_sales_hierarchy,
            self.admin_user,
            self.db,
            employee_id=self.lead1.id,
            manager_employee_id=cycle_mgr.id,
        )
        self.assertIn("circular", str(err.detail).lower())
        self.assertEqual(
            self.db.query(AuditLog)
            .filter(AuditLog.action == "SALES_HIERARCHY_ASSIGNMENT")
            .count(),
            0,
        )

    # ------------------------------------------------------------------
    # Unified activity stream
    # ------------------------------------------------------------------
    def test_unified_activity_dedupe_enrichment_and_summary(self):
        result = svc.get_sales_hierarchy_activities(
            self.mgr1_user, self.db, page_size=200
        )
        events = result["activities"]
        by_type = result["summary"]["by_type"]
        self.assertEqual(result["total"], 26)
        self.assertEqual(
            by_type,
            {
                "LEAD_CREATED": 9,
                "CALL": 4,
                "NOTE": 3,
                "FOLLOWUP_CREATED": 5,
                "FOLLOWUP_COMPLETED": 1,
                "QUOTATION": 1,
                "LEAD_ASSIGNED": 1,
                "STATUS_CHANGED": 1,
                "WON": 1,
            },
        )

        # Call base event enriched and deduplicated against CallLog supplement.
        call1_events = [e for e in events if e.get("call_id") == self.call1.id]
        self.assertEqual(len(call1_events), 1)
        call_event = call1_events[0]
        self.assertEqual(call_event["activity_type"], "CALL")
        self.assertEqual(call_event["duration_seconds"], 60)
        self.assertEqual(call_event["call_status"], "ANSWERED")
        self.assertEqual(
            call_event["recording_url"], "https://example.com/recordings/call1.mp3"
        )
        self.assertTrue(call_event["has_recording"])
        self.assertEqual(call_event["employee_id"], self.exec1.id)

        # CallLogs without a base activity are supplemented exactly once.
        # call2 has both a CALL call log and a CALL-linked note; both carry the
        # call id, but only one CALL event exists.
        call2_events = [e for e in events if e.get("call_id") == self.call2.id]
        self.assertEqual(
            {e["activity_type"] for e in call2_events}, {"CALL", "NOTE"}
        )
        call2_calls = [e for e in call2_events if e["activity_type"] == "CALL"]
        self.assertEqual(len(call2_calls), 1)
        self.assertEqual(call2_calls[0]["duration_seconds"], 0)
        self.assertFalse(call2_calls[0]["has_recording"])

        # Call note: base NOTE_ADDED and CallNote record deduped to one event;
        # the explicit lead notes from Lead One and Exec Three remain.
        notes = [e for e in events if e["activity_type"] == "NOTE"]
        self.assertEqual(len(notes), 3)
        note_events = [e for e in notes if e.get("lead_id") == self.lead_e1_contacted.id]
        self.assertEqual(len(note_events), 1)
        self.assertEqual(note_events[0]["employee_id"], self.exec1.id)
        self.assertIn("callback tomorrow", note_events[0]["description"])

        # Follow-up f1 has base + record -> one creation event; f4 complete adds
        # its completion event even though creation/completion share the same
        # follow-up entity; f2/f3/f4/f5 each contribute creation events.
        f1_events = [
            e for e in events
            if e.get("followup_id") == self.f1.id
            and e["activity_type"] == "FOLLOWUP_CREATED"
        ]
        self.assertEqual(len(f1_events), 1)
        self.assertEqual(len([e for e in events if e["activity_type"] == "FOLLOWUP_CREATED"]), 5)
        completed = [e for e in events if e["activity_type"] == "FOLLOWUP_COMPLETED"]
        self.assertEqual(len(completed), 1)
        self.assertEqual(completed[0]["followup_id"], self.f4.id)
        self.assertEqual(completed[0]["employee_id"], self.exec2.id)

        # Quotation supplement.
        quotations = [e for e in events if e["activity_type"] == "QUOTATION"]
        self.assertEqual(len(quotations), 1)
        self.assertEqual(quotations[0]["doc_number"], "QUO-TEST-0001")
        self.assertEqual(quotations[0]["grand_total"], 500.0)

        # Assignment supplement.
        assignments = [e for e in events if e["activity_type"] == "LEAD_ASSIGNED"]
        self.assertEqual(len(assignments), 1)
        self.assertEqual(assignments[0]["assigned_to_id"], self.exec2.id)
        self.assertEqual(assignments[0]["assigned_by_id"], self.lead1.id)
        self.assertEqual(assignments[0]["lead_id"], self.lead_e2_new.id)

        # Status history supplement.
        statuses = [
            e for e in events
            if e["activity_type"] == "STATUS_CHANGED"
            and e["lead_id"] == self.lead_e1_interested.id
        ]
        self.assertEqual(len(statuses), 1)
        self.assertEqual(statuses[0]["old_status"], "CONTACTED")
        self.assertEqual(statuses[0]["new_status"], "INTERESTED")

        # Lead creation fallback exists for leads without a CREATED activity.
        e2_created = [
            e for e in events
            if e["activity_type"] == "LEAD_CREATED"
            and e["lead_id"] == self.lead_e2_new.id
        ]
        self.assertEqual(len(e2_created), 1)
        self.assertEqual(e2_created[0]["source"], "lead")
        self.assertEqual(e2_created[0]["employee_id"], self.exec2.id)

        # Out-of-branch and BD data never leak into Manager One's stream.
        event_lead_ids = {e.get("lead_id") for e in events}
        self.assertNotIn(self.lead_e4_interested.id, event_lead_ids)
        self.assertNotIn(self.lead_bd.id, event_lead_ids)
        self.assertIn(self.lead_e3_new.id, event_lead_ids)  # E3 is in M1 branch
        self.assertNotIn(self.bd_emp.id, {e.get("employee_id") for e in events})
        for event in events:
            self.assertIsNotNone(event["created_at"])
            self.assertTrue(event["created_at"].endswith("Z"))
            self.assertNotIn("_ts", event)

    def test_activity_filters_pagination_and_timeline(self):
        # Filters ---------------------------------------------------------
        call_only = svc.get_sales_hierarchy_activities(
            self.mgr1_user, self.db, activity_type="CALL", page_size=200
        )
        self.assertEqual(call_only["total"], 4)
        self.assertTrue(all(e["activity_type"] == "CALL" for e in call_only["activities"]))

        note_filter = svc.get_sales_hierarchy_activities(
            self.mgr1_user, self.db, activity_type="NOTE_ADDED", page_size=200
        )
        self.assertEqual(note_filter["total"], 3)
        self.assertTrue(all(e["activity_type"] == "NOTE" for e in note_filter["activities"]))

        e2_only = svc.get_sales_hierarchy_activities(
            self.mgr1_user, self.db, employee_id=self.exec2.id, page_size=200
        )
        self.assertTrue(e2_only["activities"])
        self.assertTrue(
            all(e.get("employee_id") == self.exec2.id for e in e2_only["activities"])
        )

        won_leads = svc.get_sales_hierarchy_activities(
            self.mgr1_user, self.db, lead_status="WON", page_size=200
        )
        self.assertTrue(won_leads["activities"])
        self.assertEqual({e["lead_id"] for e in won_leads["activities"]}, {self.lead_e1_won.id})

        searched = svc.get_sales_hierarchy_activities(
            self.mgr1_user, self.db, search="call", page_size=200
        )
        self.assertTrue(searched["activities"])

        # Pagination.
        page1 = svc.get_sales_hierarchy_activities(
            self.mgr1_user, self.db, page=1, page_size=5, order="asc"
        )
        page2 = svc.get_sales_hierarchy_activities(
            self.mgr1_user, self.db, page=2, page_size=5, order="asc"
        )
        self.assertEqual(page1["total"], 26)
        self.assertEqual(len(page1["activities"]), 5)
        self.assertEqual(page1["pages"], 6)
        self.assertEqual(len(page2["activities"]), 5)
        self.assertFalse(
            {e["id"] for e in page1["activities"]} & {e["id"] for e in page2["activities"]}
        )
        self.assertLessEqual(
            page1["activities"][0]["created_at"], page1["activities"][-1]["created_at"]
        )

        # Date filtering.
        tomorrow = (self.today + timedelta(days=1)).isoformat()
        future = svc.get_sales_hierarchy_activities(
            self.mgr1_user, self.db, start_date=tomorrow
        )
        self.assertEqual(future["total"], 0)
        self._assert_http_error(
            400,
            svc.get_sales_hierarchy_activities,
            self.mgr1_user,
            self.db,
            start_date="not-a-date",
        )
        self._assert_http_error(
            400,
            svc.get_sales_hierarchy_activities,
            self.mgr1_user,
            self.db,
            start_date="2026-05-02",
            end_date="2026-05-01",
        )

        # Lead timeline (Admin/Manager only) -----------------------------
        timeline = svc.get_sales_lead_timeline(
            self.mgr1_user, self.db, self.lead_e1_new.id
        )
        self.assertEqual(timeline["lead"]["id"], self.lead_e1_new.id)
        self.assertEqual(timeline["total"], 3)
        self.assertEqual(
            {e["activity_type"] for e in timeline["timeline"]},
            {"LEAD_CREATED", "CALL", "FOLLOWUP_CREATED"},
        )
        e2_timeline = svc.get_sales_lead_timeline(
            self.mgr1_user, self.db, self.lead_e2_new.id
        )
        self.assertEqual(
            {e["activity_type"] for e in e2_timeline["timeline"]},
            {
                "LEAD_CREATED",
                "CALL",
                "LEAD_ASSIGNED",
                "FOLLOWUP_CREATED",
                "FOLLOWUP_COMPLETED",
            },
        )
        # Other branch lead is hidden from Manager One.
        self._assert_http_error(
            404, svc.get_sales_lead_timeline, self.mgr1_user, self.db, self.lead_e4_interested.id
        )
        # Sales Leads cannot use hierarchy endpoints.
        self._assert_http_error(
            403, svc.get_sales_lead_timeline, self.lead1_user, self.db, self.lead_e1_new.id
        )
        self._assert_http_error(
            403, svc.get_sales_hierarchy_activities, self.lead1_user, self.db
        )
        self._assert_http_error(
            403, svc.get_sales_hierarchy_leads, self.lead1_user, self.db
        )

    def test_hierarchy_leads_filters(self):
        mgr_leads = svc.get_sales_hierarchy_leads(
            self.mgr1_user, self.db, page_size=100
        )
        self.assertEqual(mgr_leads["total"], 9)
        self.assertEqual(
            {lead["id"] for lead in mgr_leads["leads"]},
            {
                self.lead_e1_new.id,
                self.lead_e1_contacted.id,
                self.lead_e1_interested.id,
                self.lead_e1_won.id,
                self.lead_e1_lost.id,
                self.lead_e2_new.id,
                self.lead_l1_own.id,
                self.lead_e3_new.id,
                self.lead_unassigned.id,
            },
        )

        by_employee = svc.get_sales_hierarchy_leads(
            self.mgr1_user, self.db, employee_id=self.exec1.id, page_size=100
        )
        self.assertEqual(by_employee["total"], 5)

        by_lead = svc.get_sales_hierarchy_leads(
            self.mgr1_user, self.db, sales_lead_id=self.lead1.id, page_size=100
        )
        self.assertEqual(by_lead["total"], 7)

        by_manager = svc.get_sales_hierarchy_leads(
            self.mgr1_user, self.db, manager_employee_id=self.lead1.id, page_size=100
        )
        self.assertEqual(by_manager["total"], 7)

        won = svc.get_sales_hierarchy_leads(
            self.mgr1_user, self.db, lead_status="WON", page_size=100
        )
        self.assertEqual({lead["id"] for lead in won["leads"]}, {self.lead_e1_won.id})

        search = svc.get_sales_hierarchy_leads(
            self.mgr1_user, self.db, search="Alpha Contacted", page_size=100
        )
        self.assertEqual([lead["id"] for lead in search["leads"]], [self.lead_e1_contacted.id])

        # Cross-branch filters are denied rather than silently empty.
        self._assert_http_error(
            403,
            svc.get_sales_hierarchy_leads,
            self.mgr1_user,
            self.db,
            employee_id=self.exec4.id,
        )
        self._assert_http_error(
            403,
            svc.get_sales_hierarchy_leads,
            self.mgr1_user,
            self.db,
            sales_lead_id=self.lead3.id,
        )
        self._assert_http_error(
            403,
            svc.get_sales_hierarchy_leads,
            self.mgr1_user,
            self.db,
            manager_employee_id=self.mgr2.id,
        )

        # Admin sees the entire Sales pipeline, including other branches and
        # unassigned leads, but never BD leads.
        admin_leads = svc.get_sales_hierarchy_leads(
            self.admin_user, self.db, page_size=100
        )
        self.assertEqual(admin_leads["total"], 10)
        self.assertNotIn(self.lead_bd.id, {lead["id"] for lead in admin_leads["leads"]})

        # Admin can request a specific branch lead / manager.
        admin_lead3 = svc.get_sales_hierarchy_leads(
            self.admin_user, self.db, sales_lead_id=self.lead3.id, page_size=100
        )
        self.assertEqual({lead["id"] for lead in admin_lead3["leads"]}, {self.lead_e4_interested.id})

    # ------------------------------------------------------------------
    # Period / target resolution
    # ------------------------------------------------------------------
    def test_period_resolution_and_empty_period_dashboard(self):
        if self.now.month == 1:
            prev_year, prev_month = self.now.year - 1, 12
        else:
            prev_year, prev_month = self.now.year, self.now.month - 1
        previous = svc.get_sales_lead_dashboard(
            self.lead1_user,
            self.db,
            period_type="monthly",
            period_year=prev_year,
            period_month=prev_month,
        )
        # Revenue and target follow the selected accounting period; operational
        # counts remain all-time unless explicit operational dates are supplied.
        self.assertEqual(previous["summary"]["total_leads"], 7)
        self.assertEqual(previous["summary"]["total_calls"], 3)
        self.assertEqual(previous["summary"]["revenue"], 0.0)
        self.assertEqual(previous["summary"]["target_amount"], 0.0)
        self.assertEqual(previous["summary"]["achievement_percentage"], 0.0)
        self.assertEqual(previous["period"]["period_year"], prev_year)
        self.assertEqual(previous["period"]["period_month"], prev_month)
        self.assertIsNone(previous["period"]["operational_start_date"])

        tomorrow = (self.today + timedelta(days=1)).isoformat()
        future_range = svc.get_sales_lead_dashboard(
            self.lead1_user,
            self.db,
            start_date=tomorrow,
            end_date=tomorrow,
        )
        self.assertEqual(future_range["summary"]["total_leads"], 0)
        self.assertEqual(future_range["summary"]["total_calls"], 0)
        self.assertEqual(future_range["period"]["operational_start_date"], tomorrow)
        self.assertEqual(future_range["period"]["operational_end_date"], tomorrow)
        # Revenue/target still use the current accounting period.
        self.assertEqual(future_range["summary"]["revenue"], 1500.0)
        self.assertEqual(future_range["summary"]["target_amount"], 4500.0)

        quarterly = svc.resolve_period("quarterly", self.now.year, 2)
        self.assertEqual(quarterly["period_start"], datetime(self.now.year, 4, 1))
        self.assertEqual(quarterly["period_end"], datetime(self.now.year, 7, 1))
        yearly = svc.resolve_period("yearly", self.now.year)
        self.assertIsNone(yearly["period_month"])
        self.assertEqual(yearly["period_start"], datetime(self.now.year, 1, 1))
        self.assertEqual(yearly["period_end"], datetime(self.now.year + 1, 1, 1))
        explicit = svc.resolve_period(start_date="2026-03-01", end_date="2026-03-31")
        self.assertEqual(explicit["start_date"], "2026-03-01")
        self.assertEqual(explicit["end_date"], "2026-03-31")
        self.assertEqual(explicit["start_dt"], datetime(2026, 3, 1))
        self.assertEqual(explicit["end_dt"], datetime(2026, 4, 1))

        self._assert_http_error(400, svc.resolve_period, period_type="weekly")
        self._assert_http_error(400, svc.resolve_period, period_type="monthly", period_month=13)
        self._assert_http_error(400, svc.resolve_period, period_type="quarterly", period_month=5)
        self._assert_http_error(400, svc.resolve_period, period_year=1900)
        self._assert_http_error(400, svc.resolve_period, start_date="2026-02-30")
        self._assert_http_error(
            400, svc.resolve_period, start_date="2026-02-02", end_date="2026-02-01"
        )
        self._assert_http_error(
            400,
            svc.get_sales_lead_dashboard,
            self.lead1_user,
            self.db,
            start_date="bad-date",
        )

    # ------------------------------------------------------------------
    # Dashboard context routing / reports endpoint shape
    # ------------------------------------------------------------------
    def test_dashboard_context_and_reports_dashboard_shape(self):
        cases = [
            (self.admin_user, None, "both", "ADMIN"),
            (self.mgr1_user, self.mgr1, "sales", "SALES_MANAGER"),
            (self.lead1_user, self.lead1, "sales", "SALES_LEAD"),
            (self.exec1_user, self.exec1, "sales", "SALES_EXECUTIVE"),
            (self.support_user, self.support_emp, "support", "SUPPORT_EXECUTIVE"),
            (self.finance_user, self.finance_emp, "finance", "FINANCE"),
            (self.bd_user, self.bd_emp, "bd", "BD_EXECUTIVE"),
        ]
        for user, employee, expected_type, expected_role in cases:
            with self.subTest(user=user.username):
                context = reports.get_dashboard_context(user, employee, self.db)
                self.assertEqual(context["dashboard_type"], expected_type)
                self.assertEqual(context["role"], expected_role)

        # Generic labels fall back to effective department context.
        generic_sales = reports.get_dashboard_context(
            self.generic_sales_user, self.generic_sales_emp, self.db
        )
        self.assertEqual(generic_sales["dashboard_type"], "sales")
        generic_support = reports.get_dashboard_context(
            self.generic_support_user, self.generic_support_emp, self.db
        )
        self.assertEqual(generic_support["dashboard_type"], "support")

        # Sales Leads receive the common Sales dashboard payload restricted to
        # their own reporting branch, never the legacy dedicated payload.
        stats = reports.dashboard_stats(db=self.db, current_user=self.lead1_user)
        self.assertEqual(stats["dashboard_type"], "sales")
        self.assertEqual(stats["role"], "SALES_LEAD")
        self.assertEqual(stats["department"], "SALES")
        self.assertEqual(stats["total_leads"], 7)
        self.assertEqual(stats["new_leads"], 2)
        self.assertEqual(stats["contacted_leads"], 6)
        self.assertEqual(stats["qualified_leads"], 1)
        self.assertEqual(stats["converted_leads"], 1)
        self.assertEqual(stats["lost_leads"], 1)
        self.assertEqual(stats["connected_calls"], 2)
        self.assertEqual(stats["total_customers"], 0)
        self.assertEqual(
            {
                (row["employee_name"], row["count"])
                for row in stats["employee_lead_counts"]
            },
            {
                (self.lead1.name, 1),
                (self.exec1.name, 5),
                (self.exec2.name, 1),
                (self.exec5.name, 0),
            },
        )
        self.assertEqual(
            {row["name"] for row in stats["team_performance"]},
            {self.lead1.name, self.exec1.name, self.exec2.name},
        )
        self.assertEqual(
            stats["followup_summary"],
            {"today": 1, "overdue": 1, "upcoming": 2},
        )
        self.assertEqual(
            {row["notes"] for row in stats["upcoming_followups"]},
            {"Today follow-up from Lead", "Upcoming E2 follow-up"},
        )
        self.assertEqual(
            {row["notes"] for row in stats["overdue_followups"]},
            {"Overdue E1 follow-up"},
        )
        self.assertEqual(
            {row["notes"] for row in stats["today_followup_items"]},
            {"Today follow-up from Lead"},
        )
        # E3 belongs to another Sales Lead and must never leak into the count,
        # follow-up queue, or today's activities.
        self.assertNotIn("E3 follow-up", {
            row["notes"]
            for key in (
                "upcoming_followups",
                "overdue_followups",
                "today_followup_items",
            )
            for row in stats[key]
        })
        self.assertNotIn("sales_lead", stats)
        self.assertNotIn("bd", stats)
        self.assertNotIn("support", stats)

    # ------------------------------------------------------------------
    # Hierarchy validation helpers (Sales Lead role)
    # ------------------------------------------------------------------
    def test_reporting_manager_sales_lead_rules(self):
        lead_managers = get_eligible_managers("SALES_LEAD", "SALES", db=self.db)
        lead_manager_ids = {m.get("id") or m.get("user_id") for m in lead_managers}
        self.assertIn(self.mgr1_user.id, lead_manager_ids)
        self.assertIn(self.mgr2_user.id, lead_manager_ids)
        self.assertNotIn(self.lead1_user.id, lead_manager_ids)
        self.assertTrue(
            all(m.get("role") == ROLE_SALES_MANAGER for m in lead_managers)
        )

        exec_managers = get_eligible_managers("SALES_EXECUTIVE", "SALES", db=self.db)
        exec_manager_ids = {m.get("id") or m.get("user_id") for m in exec_managers}
        self.assertIn(self.mgr1_user.id, exec_manager_ids)
        self.assertIn(self.lead1_user.id, exec_manager_ids)
        self.assertIn(self.lead2_user.id, exec_manager_ids)
        self.assertTrue(
            all(m.get("role") in (ROLE_SALES_MANAGER, ROLE_SALES_LEAD) for m in exec_managers)
        )

        # Sales Lead reporting manager validation.
        ok, err = validate_reporting_manager(
            self.lead1_user.id, "SALES_LEAD", "SALES", self.mgr1_user.id, self.db
        )
        self.assertTrue(ok, err)
        ok, err = validate_reporting_manager(
            self.lead1_user.id, "SALES_LEAD", "SALES", self.lead2_user.id, self.db
        )
        self.assertFalse(ok)
        self.assertIn("Sales Manager", err)
        ok, err = validate_reporting_manager(
            self.lead1_user.id, "SALES_LEAD", "SALES", self.support_user.id, self.db
        )
        self.assertFalse(ok)
        ok, err = validate_reporting_manager(
            self.lead1_user.id, "SALES_LEAD", "SALES", None, self.db
        )
        self.assertFalse(ok)
        self.assertIn("Sales Manager", err)

        # Sales Executive can report to Lead or Manager, not another Executive.
        for manager_user in (self.lead1_user, self.lead2_user, self.mgr1_user):
            ok, err = validate_reporting_manager(
                self.exec1_user.id, "SALES_EXECUTIVE", "SALES", manager_user.id, self.db
            )
            self.assertTrue(ok, f"{manager_user.username}: {err}")
        ok, err = validate_reporting_manager(
            self.exec1_user.id, "SALES_EXECUTIVE", "SALES", self.exec2_user.id, self.db
        )
        self.assertFalse(ok)
        ok, err = validate_reporting_manager(
            self.exec1_user.id, "SALES_EXECUTIVE", "SALES", self.exec1_user.id, self.db
        )
        self.assertFalse(ok)

    def test_reassign_manager_reports_to_another_sales_lead(self):
        count = reassign_manager_reports(
            old_manager_id=self.lead1_user.id,
            new_manager_id=self.lead2_user.id,
            db=self.db,
        )
        self.assertEqual(count, 3)  # E1, E2, E5
        for emp, user in (
            (self.exec1, self.exec1_user),
            (self.exec2, self.exec2_user),
            (self.exec5, self.exec5_user),
        ):
            self.db.refresh(emp)
            self.db.refresh(user)
            self.assertEqual(user.reporting_manager_id, self.lead2_user.id)
            self.assertEqual(emp.manager_id, self.lead2.id)
            self.assertEqual(emp.reporting_manager_id, self.lead2_user.id)

        l1_scope = svc.get_sales_scope(self.lead1_user, self.db)
        self.assertEqual(l1_scope.scope_ids, [self.lead1.id])
        l2_scope = svc.get_sales_scope(self.lead2_user, self.db)
        self.assertTrue(
            {self.exec1.id, self.exec2.id, self.exec3.id, self.exec5.id}.issubset(
                set(l2_scope.scope_ids)
            )
        )


class SalesLeadMigrationTest(unittest.TestCase):
    """Migration is idempotent, additive and never overwrites customization."""

    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:", connect_args={"check_same_thread": False}
        )
        Base.metadata.create_all(bind=self.engine)
        self.db = sessionmaker(bind=self.engine)()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _import_migration(self):
        from migrations.apply_sales_lead_role_migration import (
            MIGRATION_KEY,
            apply_migration,
        )

        return apply_migration, MIGRATION_KEY

    def _perm(self, role_id, module):
        return (
            self.db.query(RolePermission)
            .filter(RolePermission.role_id == role_id, RolePermission.module == module)
            .one()
        )

    def test_first_run_creates_role_and_permissions_then_is_idempotent(self):
        apply_migration, migration_key = self._import_migration()

        result = apply_migration(self.db)
        self.assertTrue(result["applied"])
        self.assertTrue(result["role_created"])
        self.assertEqual(result["permissions_created"], len(SYSTEM_MODULES))
        self.assertEqual(result["permissions_existing"], 0)

        role = self.db.query(Role).filter(Role.name == "SALES_LEAD").one()
        permissions = (
            self.db.query(RolePermission)
            .filter(RolePermission.role_id == role.id)
            .all()
        )
        self.assertEqual(len(permissions), len(SYSTEM_MODULES))

        leads_perm = self._perm(role.id, "leads")
        self.assertTrue(leads_perm.has_access)
        self.assertTrue(leads_perm.can_view)
        self.assertTrue(leads_perm.can_assign)
        self.assertEqual(leads_perm.view_scope, "team")
        invoices_perm = self._perm(role.id, "invoices")
        self.assertFalse(invoices_perm.has_access)
        self.assertEqual(invoices_perm.view_scope, "none")

        defaults = get_default_role_permissions("SALES_LEAD")
        self.assertEqual(
            set(defaults.keys()), {row.module for row in permissions}
        )

        row = self.db.execute(
            text("SELECT migration_key FROM wacrm_schema_migrations WHERE migration_key = :k"),
            {"k": migration_key},
        ).first()
        self.assertIsNotNone(row)

        second = apply_migration(self.db)
        self.assertFalse(second["applied"])
        self.assertEqual(second["permissions_created"], 0)
        self.assertEqual(
            self.db.query(RolePermission)
            .filter(RolePermission.role_id == role.id)
            .count(),
            len(SYSTEM_MODULES),
        )
        self.assertEqual(
            self.db.query(Role).filter(Role.name == "SALES_LEAD").count(), 1
        )

    def test_migration_preserves_existing_role_permissions_and_other_roles(self):
        apply_migration, _ = self._import_migration()

        # Pre-existing role with a customized module and an unrelated role.
        role = Role(
            name="SALES_LEAD",
            display_name="Custom Sales Lead",
            description="Existing deployment customization",
            is_system=False,
            is_active=True,
        )
        other_role = Role(
            name="SALES_EXECUTIVE",
            display_name="Sales Executive",
            description="Unrelated role",
            is_system=False,
            is_active=True,
        )
        self.db.add_all([role, other_role])
        self.db.flush()
        custom_lead_perm = RolePermission(
            role_id=role.id,
            module="leads",
            has_access=True,
            can_view=True,
            can_create=False,
            can_edit=False,
            can_delete=False,
            can_export=False,
            can_approve=False,
            can_assign=False,
            can_call=False,
            can_whatsapp=False,
            view_scope="own",
        )
        other_perm = RolePermission(
            role_id=other_role.id,
            module="leads",
            has_access=True,
            can_view=True,
            view_scope="company",
        )
        self.db.add_all([custom_lead_perm, other_perm])
        self.db.commit()

        result = apply_migration(self.db)
        self.assertTrue(result["applied"])
        self.assertFalse(result["role_created"])
        self.assertEqual(result["permissions_existing"], 1)
        self.assertEqual(result["permissions_created"], len(SYSTEM_MODULES) - 1)

        # Existing role metadata and customized permission are untouched.
        self.db.refresh(role)
        self.db.refresh(custom_lead_perm)
        self.assertEqual(role.display_name, "Custom Sales Lead")
        self.assertEqual(role.description, "Existing deployment customization")
        self.assertTrue(custom_lead_perm.has_access)
        self.assertTrue(custom_lead_perm.can_view)
        self.assertFalse(custom_lead_perm.can_assign)
        self.assertEqual(custom_lead_perm.view_scope, "own")

        # Missing module rows are added from defaults.
        invoices_perm = self._perm(role.id, "invoices")
        self.assertFalse(invoices_perm.has_access)
        calls_perm = self._perm(role.id, "calls")
        self.assertTrue(calls_perm.has_access)
        self.assertEqual(calls_perm.view_scope, "team")

        # Unrelated role data is untouched.
        self.db.refresh(other_perm)
        self.assertTrue(other_perm.has_access)
        self.assertEqual(other_perm.view_scope, "company")
        self.assertEqual(
            self.db.query(RolePermission)
            .filter(RolePermission.role_id == other_role.id)
            .count(),
            1,
        )
        self.assertEqual(self.db.query(Role).count(), 2)

        # Running again is a no-op.
        again = apply_migration(self.db)
        self.assertFalse(again["applied"])
        self.assertEqual(
            self.db.query(RolePermission)
            .filter(RolePermission.role_id == role.id)
            .count(),
            len(SYSTEM_MODULES),
        )


if __name__ == "__main__":
    unittest.main()
