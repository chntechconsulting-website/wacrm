"""Daily Lead Assignments view regression coverage.

The day-by-day assignment view must group LeadAssignment history events (and
legacy leads without history) by IST calendar day, normalise the CRM's mixed
IST/UTC timestamp conventions, hide Support-only events by default and keep the
same role/department scoping as the All Leads list.

Isolated in-memory SQLite only. No live CRM record is read or written.

Run from the repository root:
    backend\\venv\\Scripts\\python.exe -m unittest backend.tests.test_daily_lead_assignments -v
"""

import os
import sys
import unittest
from datetime import datetime, time, timedelta

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models  # noqa: F401 - registers every model on Base.metadata
from database import Base, get_db
from main import app as fastapi_app
from models.employee import Employee
from models.lead import Lead, LeadAssignment
from models.user import User
from services.auth import get_current_user
from utils.timezone import get_ist_now


ENDPOINT = "/api/leads/assignments/daily"


class DailyLeadAssignmentsTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        Session = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )
        self.db = Session()

        self.admin_user, self.admin_emp = self._make_person(
            "daily_admin", "ADMIN", "ADMINISTRATION"
        )
        self.manager_user, self.manager_emp = self._make_person(
            "daily_sales_manager", "SALES_MANAGER", "SALES"
        )
        self.exec_user, self.exec_emp = self._make_person(
            "daily_sales_exec",
            "SALES_EXECUTIVE",
            "SALES",
            manager_emp=self.manager_emp,
        )
        self.other_manager_user, self.other_manager_emp = self._make_person(
            "daily_sales_manager_b", "SALES_MANAGER", "SALES"
        )
        self.other_exec_user, self.other_exec_emp = self._make_person(
            "daily_sales_exec_b",
            "SALES_EXECUTIVE",
            "SALES",
            manager_emp=self.other_manager_emp,
        )
        self.support_user, self.support_emp = self._make_person(
            "daily_support_exec", "SUPPORT_EXECUTIVE", "SUPPORT"
        )
        self.support_manager_user, self.support_manager_emp = self._make_person(
            "daily_support_manager", "SUPPORT_MANAGER", "SUPPORT"
        )
        self.finance_user, self.finance_emp = self._make_person(
            "daily_finance", "FINANCE", "FINANCE"
        )
        self.bd_user, self.bd_emp = self._make_person(
            "daily_bd_exec", "BD_EXECUTIVE", "BUSINESS_DEVELOPMENT"
        )
        self._phone_counter = 9300000000

    def tearDown(self):
        fastapi_app.dependency_overrides.pop(get_db, None)
        fastapi_app.dependency_overrides.pop(get_current_user, None)
        self.db.close()
        Base.metadata.drop_all(bind=self.engine)
        self.engine.dispose()

    # ------------------------------------------------------------------
    # Fixtures
    # ------------------------------------------------------------------
    def _make_person(
        self, username, role, department, status="ACTIVE", manager_emp=None
    ):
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
            phone="9800000000",
            username=username,
            role=role,
            status=status,
        )
        self.db.add(employee)
        self.db.commit()
        self.db.refresh(employee)
        return user, employee

    def _next_phone(self):
        self._phone_counter += 1
        return str(self._phone_counter)

    def _make_lead(
        self,
        name="Daily Assignment Lead",
        source="MANUAL",
        assigned_to=None,
        assigned_by=None,
        assigned_at=None,
        created_at=None,
        department_id=None,
        status="ASSIGNED",
        email=None,
        company=None,
        phone=None,
    ):
        lead = Lead(
            name=name,
            phone=phone or self._next_phone(),
            email=email,
            company=company,
            source=source,
            status=status,
            department_id=department_id,
            assigned_to=assigned_to,
            assigned_by=assigned_by,
            assigned_at=assigned_at,
            created_at=created_at or datetime(2026, 1, 1, 9, 0, 0),
        )
        self.db.add(lead)
        self.db.commit()
        self.db.refresh(lead)
        return lead

    def _make_assignment(
        self,
        lead,
        assigned_to,
        assigned_at,
        method="MANUAL",
        assigned_by=None,
        notes=None,
    ):
        assignment = LeadAssignment(
            lead_id=lead.id,
            assigned_to=assigned_to,
            assigned_by=assigned_by,
            assigned_at=assigned_at,
            assignment_method=method,
            notes=notes,
        )
        self.db.add(assignment)
        self.db.commit()
        self.db.refresh(assignment)
        return assignment

    def _get(self, user, **params):
        fastapi_app.dependency_overrides[get_db] = lambda: self.db
        fastapi_app.dependency_overrides[get_current_user] = lambda: user
        client = TestClient(fastapi_app)
        return client.get(ENDPOINT, params=params)

    def _ok(self, user, **params):
        response = self._get(user, **params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    # ------------------------------------------------------------------
    # grouping, ordering and summaries
    # ------------------------------------------------------------------
    def test_groups_assignments_by_ist_day_with_summaries(self):
        lead1 = self._make_lead(
            name="Alpha Lead",
            source="META",
            assigned_to=self.exec_emp.id,
            assigned_by=self.manager_emp.id,
            assigned_at=datetime(2026, 2, 10, 10, 0, 0),
            created_at=datetime(2026, 2, 9, 10, 0, 0),
            company="Acme",
            email="alpha@example.test",
            phone="9876500001",
        )
        assignment1 = self._make_assignment(
            lead1,
            self.exec_emp.id,
            datetime(2026, 2, 10, 10, 0, 0),
            method="MANUAL",
            assigned_by=self.manager_emp.id,
            notes="First call",
        )
        lead2 = self._make_lead(
            name="Beta Lead",
            source="EXCEL",
            assigned_to=self.manager_emp.id,
            assigned_by=self.admin_emp.id,
            assigned_at=datetime(2026, 2, 10, 18, 0, 0),
            created_at=datetime(2026, 2, 10, 9, 0, 0),
        )
        assignment2 = self._make_assignment(
            lead2,
            self.manager_emp.id,
            datetime(2026, 2, 10, 18, 0, 0),
            method="EXCEL_IMPORT",
            assigned_by=self.admin_emp.id,
        )
        lead3 = self._make_lead(
            name="Gamma Lead",
            source="WEBSITE",
            assigned_to=self.exec_emp.id,
            assigned_by=self.admin_emp.id,
            assigned_at=datetime(2026, 2, 11, 7, 30, 0),
            created_at=datetime(2026, 2, 9, 9, 0, 0),
        )
        assignment3 = self._make_assignment(
            lead3,
            self.exec_emp.id,
            # Stored as UTC-naive and normalised to 07:30 IST on the 11th.
            datetime(2026, 2, 11, 2, 0, 0),
            method="MANUAL",
            assigned_by=self.admin_emp.id,
        )

        day10 = self._ok(self.admin_user, date_filter="2026-02-10")
        self.assertEqual(day10["start_date"], "2026-02-10")
        self.assertEqual(day10["end_date"], "2026-02-10")
        self.assertEqual(day10["days_in_range"], 1)
        self.assertEqual(day10["total_assignments"], 2)
        self.assertEqual(day10["total_leads"], 2)
        self.assertEqual(day10["total_employees"], 2)
        self.assertEqual(len(day10["days"]), 1)

        day = day10["days"][0]
        self.assertEqual(day["date"], "2026-02-10")
        self.assertEqual(day["weekday"], "Tuesday")
        self.assertFalse(day["is_today"])
        self.assertEqual(day["total"], 2)
        self.assertEqual(day["unique_leads"], 2)
        self.assertEqual(
            {entry["employee_id"]: entry["count"] for entry in day["employee_counts"]},
            {self.exec_emp.id: 1, self.manager_emp.id: 1},
        )

        ordered = day["assignments"]
        self.assertEqual([item["assignment_id"] for item in ordered], [assignment2.id, assignment1.id])
        self.assertEqual(ordered[0]["assigned_at"], "2026-02-10T18:00:00+05:30")
        self.assertEqual(ordered[1]["assigned_at"], "2026-02-10T15:30:00+05:30")
        self.assertEqual(ordered[0]["id"], f"a-{assignment2.id}")
        self.assertEqual(ordered[0]["assignment_method"], "EXCEL_IMPORT")
        self.assertEqual(ordered[0]["assigned_to_name"], self.manager_emp.name)
        self.assertEqual(ordered[0]["assigned_by_name"], self.admin_emp.name)
        self.assertEqual(ordered[1]["notes"], "First call")
        self.assertEqual(ordered[1]["lead_name"], "Alpha Lead")
        self.assertEqual(ordered[1]["source"], "META")
        self.assertEqual(ordered[1]["lead_status"], "ASSIGNED")
        self.assertIsNotNone(ordered[1]["lead_number"])

        range_body = self._ok(
            self.admin_user, start_date="2026-02-10", end_date="2026-02-11"
        )
        self.assertEqual(range_body["days_in_range"], 2)
        self.assertEqual(range_body["total_assignments"], 3)
        self.assertEqual(range_body["total_leads"], 3)
        self.assertEqual(
            [entry["date"] for entry in range_body["days"]],
            ["2026-02-11", "2026-02-10"],
        )
        self.assertEqual(
            [entry["date"] for entry in range_body["daily_totals"]],
            ["2026-02-10", "2026-02-11"],
        )
        self.assertEqual(
            [entry["count"] for entry in range_body["daily_totals"]], [2, 1]
        )
        day11 = range_body["days"][0]
        self.assertEqual(day11["weekday"], "Wednesday")
        self.assertEqual(day11["assignments"][0]["assignment_id"], assignment3.id)
        self.assertEqual(day11["assignments"][0]["assigned_at"], "2026-02-11T07:30:00+05:30")

        methods = {entry["method"]: entry["count"] for entry in range_body["method_summary"]}
        self.assertEqual(methods, {"MANUAL": 2, "EXCEL_IMPORT": 1})
        employees = {
            entry["employee_id"]: entry for entry in range_body["employee_summary"]
        }
        self.assertEqual(employees[self.exec_emp.id]["total"], 2)
        self.assertEqual(employees[self.exec_emp.id]["unique_leads"], 2)
        self.assertEqual(employees[self.exec_emp.id]["active_days"], 2)
        self.assertEqual(employees[self.exec_emp.id]["today_count"], 0)
        self.assertEqual(employees[self.manager_emp.id]["total"], 1)

    # ------------------------------------------------------------------
    # timezone normalisation and support events
    # ------------------------------------------------------------------
    def test_timezone_normalisation_around_midnight_ist(self):
        # Late UTC manual event lands on the next IST calendar day.
        utc_manual_lead = self._make_lead(
            name="UTC Midnight Lead",
            assigned_to=self.exec_emp.id,
            created_at=datetime(2026, 2, 1, 10, 0, 0),
        )
        self._make_assignment(
            utc_manual_lead,
            self.exec_emp.id,
            datetime(2026, 2, 10, 20, 0, 0),
            method="MANUAL",
            assigned_by=self.manager_emp.id,
        )

        # Creation-time manual assignment follows the IST-naive Lead.created_at.
        creation_time_lead = self._make_lead(
            name="Creation Time Lead",
            assigned_to=self.exec_emp.id,
            created_at=datetime(2026, 2, 10, 23, 30, 0),
        )
        self._make_assignment(
            creation_time_lead,
            self.exec_emp.id,
            datetime(2026, 2, 10, 23, 30, 30),
            method="MANUAL",
        )

        # Excel imports and telephony flows are IST-naive.
        import_lead = self._make_lead(
            name="Import Lead",
            source="EXCEL",
            assigned_to=self.manager_emp.id,
            created_at=datetime(2026, 2, 10, 8, 0, 0),
        )
        self._make_assignment(
            import_lead,
            self.manager_emp.id,
            datetime(2026, 2, 10, 23, 45, 0),
            method="EXCEL_IMPORT",
            assigned_by=self.admin_emp.id,
        )

        on_10th = self._ok(self.admin_user, date_filter="2026-02-10")
        on_11th = self._ok(self.admin_user, date_filter="2026-02-11")

        self.assertEqual(
            {item["lead_name"] for item in on_10th["days"][0]["assignments"]},
            {"Creation Time Lead", "Import Lead"},
        )
        self.assertEqual(
            [item["lead_name"] for item in on_11th["days"][0]["assignments"]],
            ["UTC Midnight Lead"],
        )
        self.assertEqual(
            on_11th["days"][0]["assignments"][0]["assigned_at"],
            "2026-02-11T01:30:00+05:30",
        )
        creation_item = next(
            item
            for item in on_10th["days"][0]["assignments"]
            if item["lead_name"] == "Creation Time Lead"
        )
        self.assertEqual(creation_item["assigned_at"], "2026-02-10T23:30:30+05:30")

    def test_support_assignment_methods_are_excluded_unless_requested(self):
        lead = self._make_lead(
            name="Trial Lead",
            source="WEBSITE",
            assigned_to=self.exec_emp.id,
        )
        self._make_assignment(
            lead,
            self.support_emp.id,
            # TRIAL_SUPPORT is stored as UTC-naive -> 01:30 IST on the 11th.
            datetime(2026, 2, 10, 20, 0, 0),
            method="TRIAL_SUPPORT",
            assigned_by=self.support_manager_emp.id,
        )
        self._make_assignment(
            lead,
            self.support_emp.id,
            # MANUAL_SUPPORT is stored as IST-naive -> stays on the 10th.
            datetime(2026, 2, 10, 23, 30, 0),
            method="MANUAL_SUPPORT",
            assigned_by=self.support_manager_emp.id,
        )
        self._make_assignment(
            lead,
            self.exec_emp.id,
            datetime(2026, 2, 10, 12, 0, 0),
            method="MANUAL",
            assigned_by=self.manager_emp.id,
        )

        default_10th = self._ok(self.admin_user, date_filter="2026-02-10")
        self.assertEqual(default_10th["total_assignments"], 1)
        self.assertEqual(
            default_10th["days"][0]["assignments"][0]["assignment_method"], "MANUAL"
        )
        self.assertFalse(default_10th["include_support"])

        included_10th = self._ok(
            self.admin_user, date_filter="2026-02-10", include_support="true"
        )
        self.assertEqual(included_10th["total_assignments"], 2)
        self.assertTrue(included_10th["include_support"])
        self.assertEqual(
            {item["assignment_method"] for item in included_10th["days"][0]["assignments"]},
            {"MANUAL", "MANUAL_SUPPORT"},
        )

        included_11th = self._ok(
            self.admin_user, date_filter="2026-02-11", include_support="true"
        )
        self.assertEqual(included_11th["total_assignments"], 1)
        trial_item = included_11th["days"][0]["assignments"][0]
        self.assertEqual(trial_item["assignment_method"], "TRIAL_SUPPORT")
        self.assertEqual(trial_item["assigned_at"], "2026-02-11T01:30:00+05:30")

        # Explicit method filter can request a Support method directly.
        explicit = self._ok(self.admin_user, date_filter="2026-02-10", method="MANUAL_SUPPORT")
        self.assertEqual(explicit["total_assignments"], 1)
        self.assertEqual(
            explicit["days"][0]["assignments"][0]["assignment_method"], "MANUAL_SUPPORT"
        )

    # ------------------------------------------------------------------
    # role and department scoping
    # ------------------------------------------------------------------
    def test_role_scoping_matches_leads_visibility(self):
        timestamp = datetime(2026, 3, 5, 10, 0, 0)
        lead_manager = self._make_lead(
            name="Manager Lead", assigned_to=self.manager_emp.id
        )
        self._make_assignment(
            lead_manager, self.manager_emp.id, timestamp, method="EXCEL_IMPORT"
        )
        lead_exec = self._make_lead(name="Own Exec Lead", assigned_to=self.exec_emp.id)
        self._make_assignment(
            lead_exec, self.exec_emp.id, timestamp, method="EXCEL_IMPORT"
        )
        lead_other = self._make_lead(
            name="Other Team Lead", assigned_to=self.other_exec_emp.id
        )
        self._make_assignment(
            lead_other, self.other_exec_emp.id, timestamp, method="EXCEL_IMPORT"
        )

        self.assertEqual(
            self._ok(self.admin_user, date_filter="2026-03-05")["total_assignments"], 3
        )

        manager_body = self._ok(self.manager_user, date_filter="2026-03-05")
        self.assertEqual(manager_body["total_assignments"], 2)
        self.assertEqual(
            {item["lead_name"] for item in manager_body["days"][0]["assignments"]},
            {"Manager Lead", "Own Exec Lead"},
        )

        exec_body = self._ok(self.exec_user, date_filter="2026-03-05")
        self.assertEqual(exec_body["total_assignments"], 1)
        self.assertEqual(
            exec_body["days"][0]["assignments"][0]["lead_name"], "Own Exec Lead"
        )

        # Filtering to an employee outside the caller's team yields nothing.
        out_of_scope = self._ok(
            self.manager_user,
            date_filter="2026-03-05",
            assigned_to=self.other_exec_emp.id,
        )
        self.assertEqual(out_of_scope["total_assignments"], 0)

        for blocked_user in (
            self.support_user,
            self.support_manager_user,
            self.finance_user,
        ):
            response = self._get(blocked_user, date_filter="2026-03-05")
            self.assertEqual(response.status_code, 403, response.text)

    def test_bd_department_isolation(self):
        timestamp = datetime(2026, 5, 5, 10, 0, 0)
        bd_lead = self._make_lead(
            name="BD Opportunity",
            source="MANUAL",
            assigned_to=self.bd_emp.id,
            department_id="BUSINESS_DEVELOPMENT",
        )
        self._make_assignment(
            bd_lead,
            self.bd_emp.id,
            timestamp,
            method="EXCEL_IMPORT",
            assigned_by=self.admin_emp.id,
        )
        normal_lead = self._make_lead(
            name="Sales Opportunity",
            source="MANUAL",
            assigned_to=self.exec_emp.id,
            department_id=None,
        )
        self._make_assignment(
            normal_lead,
            self.exec_emp.id,
            timestamp,
            method="EXCEL_IMPORT",
            assigned_by=self.manager_emp.id,
        )

        bd_body = self._ok(self.bd_user, date_filter="2026-05-05")
        self.assertEqual(bd_body["total_assignments"], 1)
        self.assertEqual(
            bd_body["days"][0]["assignments"][0]["lead_name"], "BD Opportunity"
        )

        admin_body = self._ok(self.admin_user, date_filter="2026-05-05")
        self.assertEqual(admin_body["total_assignments"], 1)
        self.assertEqual(
            admin_body["days"][0]["assignments"][0]["lead_name"], "Sales Opportunity"
        )

        exec_body = self._ok(self.exec_user, date_filter="2026-05-05")
        self.assertEqual(exec_body["total_assignments"], 1)
        self.assertEqual(
            exec_body["days"][0]["assignments"][0]["lead_name"], "Sales Opportunity"
        )

    # ------------------------------------------------------------------
    # legacy fallback and filters
    # ------------------------------------------------------------------
    def test_legacy_fallback_without_duplicating_recorded_history(self):
        legacy_lead = self._make_lead(
            name="Legacy Lead",
            assigned_to=self.exec_emp.id,
            assigned_by=self.manager_emp.id,
            assigned_at=datetime(2026, 2, 10, 11, 0, 0),
        )
        history_lead = self._make_lead(
            name="History Lead",
            assigned_to=self.exec_emp.id,
            assigned_by=self.manager_emp.id,
            assigned_at=datetime(2026, 2, 10, 12, 0, 0),
        )
        recorded = self._make_assignment(
            history_lead,
            self.exec_emp.id,
            # UTC-naive MANUAL event -> 12:00 IST on the same day.
            datetime(2026, 2, 10, 6, 30, 0),
            method="MANUAL",
            assigned_by=self.manager_emp.id,
        )

        body = self._ok(self.admin_user, date_filter="2026-02-10")
        self.assertEqual(body["total_assignments"], 2)
        self.assertEqual(body["total_leads"], 2)
        self.assertEqual(
            {item["lead_name"] for item in body["days"][0]["assignments"]},
            {"Legacy Lead", "History Lead"},
        )

        legacy_item = next(
            item
            for item in body["days"][0]["assignments"]
            if item["lead_name"] == "Legacy Lead"
        )
        self.assertEqual(legacy_item["assignment_method"], "ASSIGNED")
        self.assertIsNone(legacy_item["assignment_id"])
        self.assertEqual(legacy_item["id"], f"l-{legacy_lead.id}")
        self.assertEqual(legacy_item["assigned_at"], "2026-02-10T11:00:00+05:30")
        self.assertEqual(legacy_item["assigned_to_name"], self.exec_emp.name)

        history_items = [
            item
            for item in body["days"][0]["assignments"]
            if item["lead_name"] == "History Lead"
        ]
        self.assertEqual(len(history_items), 1)
        self.assertEqual(history_items[0]["assignment_id"], recorded.id)
        self.assertEqual(history_items[0]["assignment_method"], "MANUAL")
        self.assertEqual(history_items[0]["assigned_at"], "2026-02-10T12:00:00+05:30")

        # Restricting to the legacy method only drops recorded events.
        legacy_only = self._ok(
            self.admin_user, date_filter="2026-02-10", method="ASSIGNED"
        )
        self.assertEqual(legacy_only["total_assignments"], 1)
        self.assertEqual(
            legacy_only["days"][0]["assignments"][0]["lead_name"], "Legacy Lead"
        )

    def test_filters_search_source_employee_and_assigner(self):
        timestamp = datetime(2026, 4, 1, 9, 0, 0)
        lead1 = self._make_lead(
            name="Alpha Solar",
            source="META",
            company="Acme Corp",
            email="alpha@acme.test",
            phone="9876543210",
            assigned_to=self.exec_emp.id,
            assigned_by=self.admin_emp.id,
        )
        self._make_assignment(
            lead1,
            self.exec_emp.id,
            timestamp,
            method="EXCEL_IMPORT",
            assigned_by=self.admin_emp.id,
        )
        lead2 = self._make_lead(
            name="Beta Wind",
            source="WEBSITE",
            company="Beta LLC",
            phone="9123456780",
            assigned_to=self.other_exec_emp.id,
            assigned_by=self.manager_emp.id,
        )
        self._make_assignment(
            lead2,
            self.other_exec_emp.id,
            timestamp,
            method="EXCEL_IMPORT",
            assigned_by=self.manager_emp.id,
        )
        lead3 = self._make_lead(
            name="Gamma Power",
            source="MANUAL",
            phone="9000011111",
            assigned_to=self.exec_emp.id,
            assigned_by=self.admin_emp.id,
        )
        self._make_assignment(
            lead3,
            self.exec_emp.id,
            timestamp,
            method="EXCEL_IMPORT",
            assigned_by=self.admin_emp.id,
        )

        def names(**params):
            body = self._ok(self.admin_user, date_filter="2026-04-01", **params)
            return {item["lead_name"] for item in body["days"][0]["assignments"]} if body["days"] else set()

        self.assertEqual(names(search="alpha"), {"Alpha Solar"})
        self.assertEqual(names(search="acme"), {"Alpha Solar"})
        self.assertEqual(names(search="9876543210"), {"Alpha Solar"})
        self.assertEqual(names(search="9123456780"), {"Beta Wind"})
        self.assertEqual(names(search="no-such-lead"), set())
        self.assertEqual(names(source="WEBSITE"), {"Beta Wind"})
        self.assertEqual(names(source="meta"), {"Alpha Solar"})
        self.assertEqual(names(source="MANUAL"), {"Gamma Power"})
        self.assertEqual(names(source="CHANNEL_PARTNER"), set())
        self.assertEqual(names(assigned_to=self.exec_emp.id), {"Alpha Solar", "Gamma Power"})
        self.assertEqual(names(assigned_by=self.manager_emp.id), {"Beta Wind"})
        self.assertEqual(names(method="EXCEL_IMPORT"), {"Alpha Solar", "Beta Wind", "Gamma Power"})
        self.assertEqual(names(method="MANUAL"), set())

    # ------------------------------------------------------------------
    # validation and default range
    # ------------------------------------------------------------------
    def test_validation_errors_and_default_range(self):
        bad_date = self._get(self.admin_user, date_filter="not-a-date")
        self.assertEqual(bad_date.status_code, 400, bad_date.text)

        bad_start = self._get(self.admin_user, start_date="2026-13-01")
        self.assertEqual(bad_start.status_code, 400, bad_start.text)

        bad_end = self._get(self.admin_user, end_date="nope")
        self.assertEqual(bad_end.status_code, 400, bad_end.text)

        reversed_range = self._get(
            self.admin_user, start_date="2026-02-11", end_date="2026-02-10"
        )
        self.assertEqual(reversed_range.status_code, 400, reversed_range.text)

        too_wide = self._get(
            self.admin_user, start_date="2025-01-01", end_date="2025-12-31"
        )
        self.assertEqual(too_wide.status_code, 400, too_wide.text)

        today_ist = get_ist_now().date()
        empty_default = self._ok(self.admin_user)
        self.assertEqual(empty_default["end_date"], today_ist.isoformat())
        self.assertEqual(
            empty_default["start_date"],
            (today_ist - timedelta(days=6)).isoformat(),
        )
        self.assertEqual(empty_default["today"], today_ist.isoformat())
        self.assertEqual(empty_default["days_in_range"], 7)
        self.assertEqual(len(empty_default["daily_totals"]), 7)
        self.assertEqual(empty_default["daily_totals"][-1]["date"], today_ist.isoformat())
        self.assertTrue(empty_default["daily_totals"][-1]["is_today"])
        self.assertEqual(empty_default["days"], [])
        self.assertEqual(empty_default["total_assignments"], 0)

        # Only start_date provided: end defaults to today.
        today_lead = self._make_lead(
            name="Today Lead",
            assigned_to=self.exec_emp.id,
            created_at=datetime.combine(today_ist - timedelta(days=10), time(10, 0)),
        )
        self._make_assignment(
            today_lead,
            self.exec_emp.id,
            datetime.combine(today_ist, time(9, 0)),
            method="EXCEL_IMPORT",
            assigned_by=self.manager_emp.id,
        )
        default_with_today = self._ok(self.admin_user)
        self.assertEqual(default_with_today["today_count"], 1)
        self.assertEqual(default_with_today["total_assignments"], 1)
        self.assertEqual(default_with_today["days"][0]["date"], today_ist.isoformat())
        self.assertTrue(default_with_today["days"][0]["is_today"])

        three_days = self._ok(
            self.admin_user, start_date=(today_ist - timedelta(days=2)).isoformat()
        )
        self.assertEqual(three_days["days_in_range"], 3)
        self.assertEqual(three_days["end_date"], today_ist.isoformat())

        future_start = (today_ist + timedelta(days=5)).isoformat()
        future_body = self._ok(self.admin_user, start_date=future_start)
        self.assertEqual(future_body["start_date"], future_start)
        self.assertEqual(future_body["end_date"], future_start)
        self.assertEqual(future_body["days_in_range"], 1)

        # 92 days is the maximum allowed span; 93 days is rejected.
        max_range = self._ok(
            self.admin_user,
            start_date=(today_ist - timedelta(days=91)).isoformat(),
            end_date=today_ist.isoformat(),
        )
        self.assertEqual(max_range["days_in_range"], 92)
        self.assertEqual(len(max_range["daily_totals"]), 92)

        over_max = self._get(
            self.admin_user,
            start_date=(today_ist - timedelta(days=92)).isoformat(),
            end_date=today_ist.isoformat(),
        )
        self.assertEqual(over_max.status_code, 400, over_max.text)


if __name__ == "__main__":
    unittest.main()
