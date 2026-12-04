"""Business Development department isolation tests.

These tests use an in-memory SQLite database and synthetic records only. They
never connect to the live MySQL CRM database and never mutate production data.

Covered guarantees:
  * A BD Executive sees only their own BD leads.
  * A BD Manager sees their BD team, never Sales leads or another BD team.
  * Sales managers cannot read or bulk-assign BD leads by guessing IDs.
  * A normal Admin receives no BD leads, counts, dashboard, or notifications.
  * The explicitly granted BD special Admin sees BD records only through the
    BD section (``bd_only``), while normal views stay non-BD.
  * Export stats and the notifications sync respect the department split.

Run from the repository root:
    backend\\venv\\Scripts\\python.exe -m unittest backend.tests.test_bd_department_isolation -v
"""

import os
import sys
import unittest

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

import models  # noqa: F401 - registers every model on Base.metadata
from database import Base
from models.business_development import BdAccessGrant
from models.employee import Employee
from models.lead import Lead
from models.notification import Notification
from models.user import User
from routers.business_development import (
    bd_dashboard,
    get_bd_access,
    require_bd_access,
    require_bd_special_admin,
)
from routers.export import get_export_stats
from routers.leads import bulk_assign_leads, get_lead, list_leads
from routers.reports import dashboard_stats
from routers.users import (
    list_eligible_managers,
    list_users,
    update_user,
)
from services.hierarchy_service import (
    get_eligible_managers,
    validate_reporting_manager,
)
from schemas.lead import LeadBulkAssignRequest
from schemas.user import UserUpdateRequest
from services.business_development_service import (
    DEPT_BD,
    is_bd_special_admin,
    user_is_bd,
)
from services.notification_service import sync_notifications_from_real_data
from services.permission_service import seed_default_roles_if_needed


class BdDepartmentIsolationTests(unittest.TestCase):
    def setUp(self):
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

        seed_default_roles_if_needed(self.db)

        self.normal_admin_user, self.normal_admin_emp = self._make_person(
            "bd_normal_admin", "ADMIN", "ADMINISTRATION", name="Normal Admin"
        )
        self.special_admin_user, self.special_admin_emp = self._make_person(
            "bd_special_admin", "ADMIN", "ADMINISTRATION", name="BD Head"
        )
        self.db.add(
            BdAccessGrant(
                user_id=self.special_admin_user.id,
                username=self.special_admin_user.username,
                is_active=True,
                note="test grant",
            )
        )
        self.db.commit()

        self.sales_manager_user, self.sales_manager = self._make_person(
            "bd_sales_manager",
            "SALES_MANAGER",
            "SALES",
            name="Sales Manager",
            manager_user=self.normal_admin_user,
            manager_emp=self.normal_admin_emp,
        )
        self.sales_exec_user, self.sales_exec = self._make_person(
            "bd_sales_exec",
            "SALES_EXECUTIVE",
            "SALES",
            name="Sales Executive",
            manager_user=self.sales_manager_user,
            manager_emp=self.sales_manager,
        )

        self.bd_manager_user, self.bd_manager = self._make_person(
            "bd_manager",
            "BD_MANAGER",
            DEPT_BD,
            name="BD Manager",
            manager_user=self.normal_admin_user,
            manager_emp=self.normal_admin_emp,
        )
        self.bd_exec_a_user, self.bd_exec_a = self._make_person(
            "bd_exec_a",
            "BD_EXECUTIVE",
            DEPT_BD,
            name="BD Executive A",
            manager_user=self.bd_manager_user,
            manager_emp=self.bd_manager,
        )
        self.bd_exec_b_user, self.bd_exec_b = self._make_person(
            "bd_exec_b",
            "BD_EXECUTIVE",
            DEPT_BD,
            name="BD Executive B",
            manager_user=self.bd_manager_user,
            manager_emp=self.bd_manager,
        )
        # A second BD manager/team. The first manager must never see these rows.
        self.other_bd_manager_user, self.other_bd_manager = self._make_person(
            "bd_manager_b",
            "BD_MANAGER",
            DEPT_BD,
            name="BD Manager B",
            manager_user=self.normal_admin_user,
            manager_emp=self.normal_admin_emp,
        )
        self.other_bd_exec_user, self.other_bd_exec = self._make_person(
            "bd_exec_c",
            "BD_EXECUTIVE",
            DEPT_BD,
            name="BD Executive C",
            manager_user=self.other_bd_manager_user,
            manager_emp=self.other_bd_manager,
        )

        self.sales_lead = Lead(
            name="Sales Alpha Lead",
            phone="9300000001",
            status="NEW",
            source="MANUAL",
            assigned_to=self.sales_exec.id,
        )
        self.bd_lead_a = Lead(
            name="BD Alpha Lead",
            phone="9300000002",
            status="NEW",
            source="MANUAL",
            department_id=DEPT_BD,
            assigned_to=self.bd_exec_a.id,
        )
        self.bd_lead_b = Lead(
            name="BD Beta Lead",
            phone="9300000003",
            status="FOLLOW_UP",
            source="MANUAL",
            department_id=DEPT_BD,
            assigned_to=self.bd_exec_b.id,
        )
        self.other_bd_lead = Lead(
            name="BD Other Team Lead",
            phone="9300000004",
            status="NEW",
            source="MANUAL",
            department_id=DEPT_BD,
            assigned_to=self.other_bd_exec.id,
        )
        self.db.add_all(
            [
                self.sales_lead,
                self.bd_lead_a,
                self.bd_lead_b,
                self.other_bd_lead,
            ]
        )
        self.db.commit()
        for lead in (
            self.sales_lead,
            self.bd_lead_a,
            self.bd_lead_b,
            self.other_bd_lead,
        ):
            self.db.refresh(lead)

    def tearDown(self):
        self.db.close()
        Base.metadata.drop_all(bind=self.engine)
        self.engine.dispose()

    # ------------------------------------------------------------------
    # Fixtures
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
            is_active=True,
        )
        self.db.add(user)
        self.db.commit()
        self.db.refresh(user)

        employee = Employee(
            user_id=user.id,
            manager_id=manager_emp.id if manager_emp else None,
            department=department,
            name=name or username.replace("_", " ").title(),
            email=f"{username}@example.test",
            phone="9800000000",
            username=username,
            role=role,
            status="ACTIVE",
        )
        self.db.add(employee)
        self.db.commit()
        self.db.refresh(employee)
        return user, employee

    def _list_ids(self, user, bd_only=False):
        result = list_leads(
            db=self.db,
            current_user=user,
            status_val=None,
            page=None,
            page_size=None,
            limit=None,
            bd_only=bd_only,
        )
        return {
            (row["id"] if isinstance(row, dict) else row.id)
            for row in result["items"]
        }

    def _assign(self, user, lead_ids, assigned_to):
        return bulk_assign_leads(
            assign_req=LeadBulkAssignRequest(
                lead_ids=lead_ids,
                assigned_to=assigned_to,
            ),
            db=self.db,
            current_user=user,
        )

    def _listed_user_ids(self, user):
        rows = list_users(
            department=None,
            role=None,
            status=None,
            search=None,
            db=self.db,
            current_user=user,
        )
        return {row.id for row in rows}

    # ------------------------------------------------------------------
    # BD Executive / Manager visibility
    # ------------------------------------------------------------------
    def test_bd_executive_only_sees_own_bd_leads(self):
        ids = self._list_ids(self.bd_exec_a_user)
        self.assertIn(self.bd_lead_a.id, ids)
        self.assertNotIn(self.bd_lead_b.id, ids)
        self.assertNotIn(self.other_bd_lead.id, ids)
        self.assertNotIn(self.sales_lead.id, ids)

    def test_bd_executive_cannot_open_a_sales_lead_by_id(self):
        with self.assertRaises(HTTPException) as ctx:
            get_lead(
                lead_id=self.sales_lead.id,
                db=self.db,
                current_user=self.bd_exec_a_user,
            )
        self.assertEqual(ctx.exception.status_code, 403)

    def test_bd_executive_cannot_open_another_executives_lead(self):
        with self.assertRaises(HTTPException) as ctx:
            get_lead(
                lead_id=self.bd_lead_b.id,
                db=self.db,
                current_user=self.bd_exec_a_user,
            )
        self.assertEqual(ctx.exception.status_code, 403)

    def test_bd_manager_sees_only_their_team(self):
        ids = self._list_ids(self.bd_manager_user)
        self.assertIn(self.bd_lead_a.id, ids)
        self.assertIn(self.bd_lead_b.id, ids)
        self.assertNotIn(self.other_bd_lead.id, ids)
        self.assertNotIn(self.sales_lead.id, ids)

    # ------------------------------------------------------------------
    # Sales / normal Admin isolation
    # ------------------------------------------------------------------
    def test_sales_manager_list_excludes_bd_leads(self):
        ids = self._list_ids(self.sales_manager_user)
        self.assertIn(self.sales_lead.id, ids)
        self.assertNotIn(self.bd_lead_a.id, ids)
        self.assertNotIn(self.bd_lead_b.id, ids)
        self.assertNotIn(self.other_bd_lead.id, ids)

    def test_sales_manager_cannot_open_a_bd_lead_by_id(self):
        with self.assertRaises(HTTPException) as ctx:
            get_lead(
                lead_id=self.bd_lead_a.id,
                db=self.db,
                current_user=self.sales_manager_user,
            )
        self.assertEqual(ctx.exception.status_code, 403)

    def test_normal_admin_list_excludes_bd_leads_even_with_bd_only(self):
        default_ids = self._list_ids(self.normal_admin_user)
        self.assertIn(self.sales_lead.id, default_ids)
        self.assertNotIn(self.bd_lead_a.id, default_ids)
        self.assertNotIn(self.bd_lead_b.id, default_ids)

        bd_only_ids = self._list_ids(self.normal_admin_user, bd_only=True)
        self.assertEqual(bd_only_ids, set())

    def test_normal_admin_has_no_bd_access_or_dashboard(self):
        access = get_bd_access(
            current_user=self.normal_admin_user, db=self.db
        )
        self.assertFalse(access["has_bd_access"])
        self.assertFalse(access["is_bd_special_admin"])

        with self.assertRaises(HTTPException) as ctx:
            require_bd_access(
                current_user=self.normal_admin_user, db=self.db
            )
        self.assertEqual(ctx.exception.status_code, 403)

        with self.assertRaises(HTTPException) as ctx:
            require_bd_special_admin(
                current_user=self.normal_admin_user, db=self.db
            )
        self.assertEqual(ctx.exception.status_code, 403)

    # ------------------------------------------------------------------
    # Special Admin
    # ------------------------------------------------------------------
    def test_special_admin_is_identified_by_user_id_grant(self):
        self.assertTrue(
            is_bd_special_admin(self.special_admin_user, self.db)
        )
        self.assertFalse(
            is_bd_special_admin(self.normal_admin_user, self.db)
        )
        self.assertFalse(user_is_bd(self.special_admin_user, self.db))

    def test_special_admin_normal_view_excludes_bd_and_bd_view_includes_it(self):
        default_ids = self._list_ids(self.special_admin_user)
        self.assertIn(self.sales_lead.id, default_ids)
        self.assertNotIn(self.bd_lead_a.id, default_ids)
        self.assertNotIn(self.bd_lead_b.id, default_ids)
        self.assertNotIn(self.other_bd_lead.id, default_ids)

        bd_ids = self._list_ids(self.special_admin_user, bd_only=True)
        self.assertEqual(
            bd_ids,
            {self.bd_lead_a.id, self.bd_lead_b.id, self.other_bd_lead.id},
        )

    def test_special_admin_dashboard_contains_every_bd_lead(self):
        payload = bd_dashboard(
            current_user=self.special_admin_user, db=self.db
        )
        self.assertEqual(payload["department_id"], DEPT_BD)
        self.assertEqual(payload["scope"], "company")
        self.assertEqual(payload["totals"]["total"], 3)
        self.assertEqual(
            {row["employee_id"] for row in payload["employees"]},
            {
                self.bd_manager.id,
                self.bd_exec_a.id,
                self.bd_exec_b.id,
                self.other_bd_manager.id,
                self.other_bd_exec.id,
            },
        )

    def test_bd_dashboard_endpoint_has_no_sales_metrics(self):
        payload = dashboard_stats(
            db=self.db, current_user=self.bd_exec_a_user
        )
        self.assertEqual(payload["dashboard_type"], "bd")
        self.assertEqual(payload["bd"]["totals"]["total"], 1)
        self.assertNotIn("sales", payload)

    def test_normal_admin_dashboard_does_not_contain_bd_totals(self):
        payload = dashboard_stats(
            db=self.db, current_user=self.normal_admin_user
        )
        self.assertNotEqual(payload.get("dashboard_type"), "bd")
        self.assertNotIn("bd", payload)

    def test_normal_admin_dashboard_total_excludes_bd_leads_in_sales_buckets(self):
        # A BD lead must stay out of the Sales total even when its assignment is
        # missing or stale. These two rows are exactly the cases that the Sales
        # roster filter alone cannot catch.
        unassigned_bd_lead = Lead(
            name="BD Unassigned Lead",
            phone="9300000091",
            status="NEW",
            source="MANUAL",
            department_id=DEPT_BD,
            assigned_to=None,
        )
        misassigned_bd_lead = Lead(
            name="BD Stale Sales Assignment",
            phone="9300000092",
            status="NEW",
            source="MANUAL",
            department_id=DEPT_BD,
            assigned_to=self.sales_exec.id,
        )
        self.db.add_all([unassigned_bd_lead, misassigned_bd_lead])
        self.db.commit()

        payload = dashboard_stats(
            db=self.db, current_user=self.normal_admin_user
        )

        self.assertEqual(payload["total_leads"], 1)

        default_ids = self._list_ids(self.normal_admin_user)
        self.assertEqual(default_ids, {self.sales_lead.id})

    # ------------------------------------------------------------------
    # Users & Roles employee management
    # ------------------------------------------------------------------
    def test_normal_admin_employee_list_excludes_bd_users(self):
        ids = self._listed_user_ids(self.normal_admin_user)
        self.assertIn(self.sales_manager_user.id, ids)
        self.assertNotIn(self.bd_manager_user.id, ids)
        self.assertNotIn(self.bd_exec_a_user.id, ids)
        self.assertNotIn(self.other_bd_exec_user.id, ids)

    def test_special_admin_employee_list_includes_every_bd_user(self):
        ids = self._listed_user_ids(self.special_admin_user)
        for user in (
            self.bd_manager_user,
            self.bd_exec_a_user,
            self.bd_exec_b_user,
            self.other_bd_manager_user,
            self.other_bd_exec_user,
        ):
            self.assertIn(user.id, ids)

    def test_normal_admin_cannot_promote_a_user_to_bd(self):
        with self.assertRaises(HTTPException) as ctx:
            update_user(
                user_id=self.sales_exec_user.id,
                req_data=UserUpdateRequest(
                    role="BD_EXECUTIVE",
                    department=DEPT_BD,
                    reporting_manager_id=self.bd_manager_user.id,
                ),
                req=Request({"type": "http"}),
                db=self.db,
                current_user=self.normal_admin_user,
            )
        self.assertEqual(ctx.exception.status_code, 403)

        self.db.refresh(self.sales_exec_user)
        self.assertEqual(self.sales_exec_user.role, "SALES_EXECUTIVE")
        self.assertEqual(self.sales_exec_user.department, "SALES")

    def test_special_admin_can_promote_a_user_to_bd(self):
        updated = update_user(
            user_id=self.sales_exec_user.id,
            req_data=UserUpdateRequest(
                role="BD_EXECUTIVE",
                department=DEPT_BD,
                reporting_manager_id=self.bd_manager_user.id,
            ),
            req=Request({"type": "http"}),
            db=self.db,
            current_user=self.special_admin_user,
        )
        self.assertEqual(updated.role, "BD_EXECUTIVE")
        self.assertEqual(updated.department, DEPT_BD)

        self.db.refresh(self.sales_exec)
        self.assertEqual(self.sales_exec.role, "BD_EXECUTIVE")
        self.assertEqual(self.sales_exec.department, DEPT_BD)
        self.assertEqual(
            self.sales_exec.reporting_manager_id, self.bd_manager_user.id
        )

    def test_bd_executive_can_report_directly_to_an_admin(self):
        valid, error = validate_reporting_manager(
            user_id=None,
            role="BD_EXECUTIVE",
            department=DEPT_BD,
            reporting_manager_id=self.special_admin_user.id,
            db=self.db,
        )
        self.assertTrue(valid, error)

    def test_bd_executive_manager_choices_include_admins_and_bd_managers(self):
        managers = get_eligible_managers(
            role="BD_EXECUTIVE",
            department=DEPT_BD,
            db=self.db,
        )
        manager_ids = {row["id"] for row in managers}
        self.assertIn(self.special_admin_user.id, manager_ids)
        self.assertIn(self.bd_manager_user.id, manager_ids)

    def test_normal_admin_cannot_enumerate_bd_manager_choices(self):
        self.assertEqual(
            list_eligible_managers(
                role="BD_EXECUTIVE",
                department=None,
                exclude_user_id=None,
                db=self.db,
                current_user=self.normal_admin_user,
            ),
            [],
        )
        self.assertTrue(
            list_eligible_managers(
                role="BD_EXECUTIVE",
                department=None,
                exclude_user_id=None,
                db=self.db,
                current_user=self.special_admin_user,
            )
        )

    # ------------------------------------------------------------------
    # Bulk assignment
    # ------------------------------------------------------------------
    def test_sales_manager_cannot_bulk_assign_a_bd_lead(self):
        with self.assertRaises(HTTPException) as ctx:
            self._assign(
                self.sales_manager_user,
                [self.bd_lead_a.id],
                self.sales_exec.id,
            )
        self.assertEqual(ctx.exception.status_code, 403)

        self.db.refresh(self.bd_lead_a)
        self.assertEqual(self.bd_lead_a.assigned_to, self.bd_exec_a.id)

    def test_bd_lead_cannot_be_assigned_to_a_sales_employee(self):
        with self.assertRaises(HTTPException) as ctx:
            self._assign(
                self.bd_manager_user,
                [self.bd_lead_a.id],
                self.sales_exec.id,
            )
        self.assertEqual(ctx.exception.status_code, 400)

        self.db.refresh(self.bd_lead_a)
        self.assertEqual(self.bd_lead_a.assigned_to, self.bd_exec_a.id)

    def test_bd_manager_can_bulk_assign_within_their_team(self):
        result = self._assign(
            self.bd_manager_user,
            [self.bd_lead_a.id, self.bd_lead_b.id],
            self.bd_exec_a.id,
        )
        self.assertEqual(result["assigned_count"], 2)
        self.db.expire_all()
        for lead_id in (self.bd_lead_a.id, self.bd_lead_b.id):
            lead = self.db.query(Lead).filter(Lead.id == lead_id).one()
            self.assertEqual(lead.assigned_to, self.bd_exec_a.id)

    def test_bd_manager_cannot_bulk_assign_another_teams_lead(self):
        with self.assertRaises(HTTPException) as ctx:
            self._assign(
                self.bd_manager_user,
                [self.other_bd_lead.id],
                self.bd_exec_a.id,
            )
        self.assertEqual(ctx.exception.status_code, 403)

    def test_special_admin_cannot_mix_bd_and_sales_leads_in_one_batch(self):
        with self.assertRaises(HTTPException) as ctx:
            self._assign(
                self.special_admin_user,
                [self.bd_lead_a.id, self.sales_lead.id],
                self.bd_exec_a.id,
            )
        self.assertEqual(ctx.exception.status_code, 400)

    # ------------------------------------------------------------------
    # Export / notifications
    # ------------------------------------------------------------------
    def test_export_stats_exclude_bd_for_normal_admin(self):
        payload = get_export_stats(
            db=self.db, current_user=self.normal_admin_user, bd_only=False
        )
        self.assertEqual(payload["matching_leads"], 1)

    def test_export_stats_require_explicit_bd_only_for_special_admin(self):
        normal_payload = get_export_stats(
            db=self.db, current_user=self.special_admin_user, bd_only=False
        )
        self.assertEqual(normal_payload["matching_leads"], 1)

        bd_payload = get_export_stats(
            db=self.db, current_user=self.special_admin_user, bd_only=True
        )
        self.assertEqual(bd_payload["matching_leads"], 3)

    def test_notification_sync_never_leaks_bd_records_to_normal_admin(self):
        sync_notifications_from_real_data(self.db)

        normal_titles = {
            row.title
            for row in self.db.query(Notification)
            .filter(Notification.user_id == self.normal_admin_user.id)
            .all()
        }
        self.assertFalse(
            any("BD Alpha Lead" in title for title in normal_titles)
        )

        special_titles = {
            row.title
            for row in self.db.query(Notification)
            .filter(Notification.user_id == self.special_admin_user.id)
            .all()
        }
        self.assertTrue(
            any("BD Alpha Lead" in title for title in special_titles)
        )


if __name__ == "__main__":
    unittest.main()
