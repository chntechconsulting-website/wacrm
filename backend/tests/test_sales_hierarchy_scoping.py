"""End-to-end regression tests for the shared Sales hierarchy scoping.

These tests run against an isolated in-memory SQLite database with synthetic
rows only. They cover the Sales Manager -> Sales Lead -> Sales Executive tree,
reassignment refresh, strict Sales Lead/Executive no-unassigned rules, and
cross-department (Support/BD) isolation across the related CRM endpoints.
"""

import os
import sys
import unittest
from datetime import date, datetime, timedelta

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from fastapi import FastAPI, HTTPException, Response
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models  # noqa: F401 - register every model on Base.metadata
from database import Base, get_db
from models.activity import LeadActivity
from models.call_log import CallLog
from models.call_note import CallNote
from models.customer import Customer
from models.employee import Employee
from models.finance import Payment
from models.followup import Followup
from models.lead import Lead
from models.quotation import Quotation
from models.role import Role, RolePermission
from models.sales_target import SalesTarget
from models.user import User
from routers import auth as auth_router
from routers import call_notes as call_notes_router
from routers import employees as employees_router
from routers import followups as followups_router
from routers import ivr as ivr_router
from routers.activities import get_activities
from routers.call_notes import list_call_notes
from routers.customers import get_customer, list_customers
from routers.employee_monitoring import get_all_employee_call_records
from routers.employees import list_employees
from routers.followups import get_visible_followup, list_followups
from routers.ivr import get_call_log_details, list_call_logs
from routers.leads import get_lead, get_leads_stats, list_leads
from routers.reports import (
    dashboard_stats,
    sales_overview_report,
    sales_revenue_report,
)
from routers.sales_lead import sales_lead_team
from routers.sales_targets import (
    get_employee_achievements,
    get_my_target,
    get_targets,
)
from routers.users import build_user_detail, list_users
from services.auth import build_user_out, hash_password
from services.permission_service import seed_default_roles_if_needed
from services.sales_lead_service import get_my_team


class SalesHierarchyScopingTests(unittest.TestCase):
    START_DATE = "2026-10-01"
    END_DATE = "2026-11-30"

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

        self._phone_seq = 8100000000
        self.now = datetime(2026, 10, 15, 10, 0, 0)
        self.followup_day = date.today() + timedelta(days=5)
        self._seed()

    def tearDown(self):
        self.db.close()
        Base.metadata.drop_all(bind=self.engine)
        self.engine.dispose()

    # ------------------------------------------------------------------
    # Fixture helpers
    # ------------------------------------------------------------------
    def _next_phone(self):
        self._phone_seq += 1
        return str(self._phone_seq)

    def _person(
        self,
        username,
        role,
        department,
        *,
        name=None,
        manager=None,
        status="ACTIVE",
    ):
        user = User(
            username=username,
            hashed_password="test-hash",
            role=role,
            department=department,
            is_active=(status == "ACTIVE"),
        )
        self.db.add(user)
        self.db.flush()

        employee = Employee(
            user_id=user.id,
            name=name or username.replace("_", " ").title(),
            email=f"{username}@example.com",
            phone=self._next_phone(),
            username=username,
            role=role,
            department=department,
            status=status,
        )
        if manager is not None:
            employee.manager_id = manager.id
            if manager.user_id is not None:
                employee.reporting_manager_id = manager.user_id
                user.reporting_manager_id = manager.user_id
        self.db.add(employee)
        self.db.flush()
        return user, employee

    def _lead(self, key, assigned_to, status="NEW", *, source="Manual", department_id=None):
        lead = Lead(
            name=f"Hierarchy Lead {key}",
            phone=self._next_phone(),
            source=source,
            status=status,
            assigned_to=assigned_to.id if assigned_to is not None else None,
            department_id=department_id,
            created_at=self.now,
            updated_at=self.now,
        )
        self.db.add(lead)
        self.db.flush()
        return lead

    def _call(self, key, employee, lead, *, status="COMPLETED", direction="OUTBOUND"):
        call = CallLog(
            lead_id=lead.id if lead is not None else None,
            employee_id=employee.id if employee is not None else None,
            provider="TESTPBX",
            provider_call_id=f"HIER-CALL-{key}",
            from_number="1001" if direction == "OUTBOUND" else "9200000000",
            to_number=lead.phone if lead is not None else "9999999999",
            call_status=status,
            call_direction=direction,
            duration_seconds=60,
            created_at=self.now,
        )
        self.db.add(call)
        self.db.flush()
        return call

    def _customer(self, key, converted_from_lead=None):
        customer = Customer(
            company_name=f"Hierarchy Customer {key}",
            contact_name=f"Contact {key}",
            phone=self._next_phone(),
            converted_from_lead=converted_from_lead.id
            if converted_from_lead is not None
            else None,
            created_at=self.now,
        )
        self.db.add(customer)
        self.db.flush()
        return customer

    def _activity(self, key, lead, employee, *, department="SALES"):
        activity = LeadActivity(
            lead_id=lead.id if lead is not None else None,
            employee_id=employee.id if employee is not None else None,
            performed_by=employee.id if employee is not None else None,
            activity_type="NOTE_ADDED",
            department=department,
            description=f"Hierarchy activity {key}",
            created_at=self.now,
        )
        self.db.add(activity)
        self.db.flush()
        return activity

    def _call_note(self, key, call, employee):
        note = CallNote(
            call_id=call.id,
            lead_id=call.lead_id,
            note=f"Hierarchy call note {key}",
            created_by=employee.id,
        )
        self.db.add(note)
        self.db.flush()
        return note

    def _followup(
        self,
        key,
        lead,
        assigned_to,
        created_by,
        *,
        owner_department="SALES",
    ):
        followup = Followup(
            lead_id=lead.id,
            assigned_to=assigned_to.id,
            created_by=created_by.id,
            reminder_owner_id=created_by.id,
            followup_date=self.followup_day,
            followup_time="10:00 AM",
            notes=f"Hierarchy follow-up {key}",
            priority="MEDIUM",
            followup_type="CALL",
            status="Pending",
            creator_department=owner_department,
            assigned_department=owner_department,
            owner_department=owner_department,
            created_at=self.now,
            updated_at=self.now,
        )
        self.db.add(followup)
        self.db.flush()
        return followup

    def _invoice(self, key, customer, lead, employee, amount, issue_date):
        prepared_by = employee.name if employee is not None else "finance_login"
        invoice = Quotation(
            doc_type="invoice",
            doc_number=f"HIER/INV/{key}",
            status="issued",
            payment_status="paid",
            customer_id=customer.id,
            lead_id=lead.id if lead is not None else None,
            assigned_to=employee.id if employee is not None else None,
            created_by=employee.id if employee is not None else None,
            prepared_by=prepared_by,
            customer_name=customer.company_name,
            company_name=customer.company_name,
            grand_total=float(amount),
            amount_paid=float(amount),
            issue_date=issue_date,
            created_at=issue_date,
        )
        self.db.add(invoice)
        self.db.flush()
        payment = Payment(
            payment_number=f"HIER-PAY-{key}",
            customer_id=customer.id,
            invoice_id=invoice.id,
            amount=float(amount),
            status="PAID",
            payment_method="BANK_TRANSFER",
            payment_type="MANUAL",
            transaction_reference=f"HIER-UTR-{key}",
            payment_date=issue_date,
            created_at=issue_date,
        )
        self.db.add(payment)
        self.db.flush()
        return invoice

    def _target(
        self,
        employee,
        amount,
        *,
        year=2026,
        month=10,
        period_type="monthly",
    ):
        target = SalesTarget(
            employee_id=employee.id,
            target_amount=float(amount),
            period_type=period_type,
            period_month=month,
            period_year=year,
            created_by=self.admin_user.id,
        )
        self.db.add(target)
        self.db.flush()
        return target

    def _seed(self):
        # Sales hierarchy: mgr1 has leads 1 & 2, lead2 has exec3 and the
        # generic Sales employee, and mgr2 has lead3 with exec4.
        self.admin_user, self.admin_emp = self._person(
            "hier_admin", "ADMIN", "ADMINISTRATION", name="Hierarchy Admin"
        )
        self.mgr1_user, self.mgr1 = self._person(
            "hier_mgr1", "SALES_MANAGER", "SALES", name="Hierarchy Manager One"
        )
        self.mgr2_user, self.mgr2 = self._person(
            "hier_mgr2", "SALES_MANAGER", "SALES", name="Hierarchy Manager Two"
        )
        self.lead1_user, self.lead1 = self._person(
            "hier_lead1",
            "SALES_LEAD",
            "SALES",
            name="Hierarchy Lead One",
            manager=self.mgr1,
        )
        self.lead2_user, self.lead2 = self._person(
            "hier_lead2",
            "SALES_LEAD",
            "SALES",
            name="Hierarchy Lead Two",
            manager=self.mgr1,
        )
        self.lead3_user, self.lead3 = self._person(
            "hier_lead3",
            "SALES_LEAD",
            "SALES",
            name="Hierarchy Lead Three",
            manager=self.mgr2,
        )
        self.exec1_user, self.exec1 = self._person(
            "hier_exec1",
            "SALES_EXECUTIVE",
            "SALES",
            name="Hierarchy Exec One",
            manager=self.lead1,
        )
        self.exec2_user, self.exec2 = self._person(
            "hier_exec2",
            "SALES_EXECUTIVE",
            "SALES",
            name="Hierarchy Exec Two",
            manager=self.lead1,
        )
        self.exec3_user, self.exec3 = self._person(
            "hier_exec3",
            "SALES_EXECUTIVE",
            "SALES",
            name="Hierarchy Exec Three",
            manager=self.lead2,
        )
        self.exec4_user, self.exec4 = self._person(
            "hier_exec4",
            "SALES_EXECUTIVE",
            "SALES",
            name="Hierarchy Exec Four",
            manager=self.lead3,
        )
        self.exec5_user, self.exec5 = self._person(
            "hier_exec5",
            "SALES_EXECUTIVE",
            "SALES",
            name="Hierarchy Exec Five",
            manager=self.mgr1,
        )
        self.generic_sales_user, self.generic_sales = self._person(
            "hier_generic_sales",
            "EMPLOYEE",
            "SALES",
            name="Hierarchy Generic Sales",
            manager=self.lead2,
        )
        self.support_user, self.support = self._person(
            "hier_support", "SUPPORT_EXECUTIVE", "SUPPORT", name="Hierarchy Support"
        )
        self.bd_user, self.bd = self._person(
            "hier_bd", "BD_EXECUTIVE", "BUSINESS_DEVELOPMENT", name="Hierarchy BD"
        )

        self.users = {
            "admin": self.admin_user,
            "mgr1": self.mgr1_user,
            "mgr2": self.mgr2_user,
            "lead1": self.lead1_user,
            "lead2": self.lead2_user,
            "lead3": self.lead3_user,
            "exec1": self.exec1_user,
            "exec2": self.exec2_user,
            "exec3": self.exec3_user,
            "exec4": self.exec4_user,
            "exec5": self.exec5_user,
            "generic_sales": self.generic_sales_user,
            "support": self.support_user,
            "bd": self.bd_user,
        }
        self.emps = {
            "admin": self.admin_emp,
            "mgr1": self.mgr1,
            "mgr2": self.mgr2,
            "lead1": self.lead1,
            "lead2": self.lead2,
            "lead3": self.lead3,
            "exec1": self.exec1,
            "exec2": self.exec2,
            "exec3": self.exec3,
            "exec4": self.exec4,
            "exec5": self.exec5,
            "generic_sales": self.generic_sales,
            "support": self.support,
            "bd": self.bd,
        }

        self.sales_all_ids = {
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
            self.generic_sales.id,
        }
        self.mgr1_ids = {
            self.mgr1.id,
            self.lead1.id,
            self.lead2.id,
            self.exec1.id,
            self.exec2.id,
            self.exec3.id,
            self.exec5.id,
            self.generic_sales.id,
        }
        self.mgr2_ids = {self.mgr2.id, self.lead3.id, self.exec4.id}
        self.lead1_ids = {self.lead1.id, self.exec1.id, self.exec2.id}
        self.mgr1_user_ids = {self.users[key].id for key in (
            "mgr1", "lead1", "lead2", "exec1", "exec2", "exec3",
            "exec5", "generic_sales",
        )}
        self.mgr2_user_ids = {self.users[key].id for key in ("mgr2", "lead3", "exec4")}
        self.lead1_user_ids = {self.users[key].id for key in ("lead1", "exec1", "exec2")}

        # Non-BD leads: 9 total, including 1 unassigned and 1 Support-owned.
        # The Sales dashboard sees 8 of them (Sales-assigned plus unassigned).
        self.leads = {
            "e1": self._lead("e1", self.exec1, status="WON"),
            "e2": self._lead("e2", self.exec2, status="WON"),
            "lead1": self._lead("lead1", self.lead1, status="CONTACTED"),
            "e3": self._lead("e3", self.exec3, status="QUALIFIED"),
            "exec5": self._lead("exec5", self.exec5, status="NEW"),
            "generic": self._lead("generic", self.generic_sales, status="NEW"),
            "e4": self._lead("e4", self.exec4, status="WON"),
            "unassigned": self._lead("unassigned", None, status="NEW"),
            "support": self._lead("support", self.support, status="NEW"),
            "bd": self._lead(
                "bd",
                self.bd,
                status="NEW",
                department_id="BUSINESS_DEVELOPMENT",
            ),
        }

        self.calls = {
            "e1": self._call("e1", self.exec1, self.leads["e1"], status="COMPLETED"),
            "e2": self._call("e2", self.exec2, self.leads["e2"], status="ANSWERED"),
            "e3": self._call("e3", self.exec3, self.leads["e3"], status="COMPLETED"),
            "e4": self._call("e4", self.exec4, self.leads["e4"], status="COMPLETED"),
            "unassigned": self._call(
                "unassigned",
                None,
                self.leads["unassigned"],
                status="ANSWERED",
                direction="INBOUND",
            ),
            "support": self._call(
                "support",
                self.support,
                self.leads["support"],
                status="COMPLETED",
            ),
        }

        self.customers = {
            "unattached": self._customer("unattached"),
            "e1": self._customer("e1", self.leads["e1"]),
            "e2": self._customer("e2", self.leads["e2"]),
            "e3": self._customer("e3", self.leads["e3"]),
            "e4": self._customer("e4", self.leads["e4"]),
            "unassigned": self._customer("unassigned", self.leads["unassigned"]),
            "support": self._customer("support", self.leads["support"]),
            "bd": self._customer("bd", self.leads["bd"]),
        }

        self.activities = {
            "e1": self._activity("e1", self.leads["e1"], self.exec1),
            "e2": self._activity("e2", self.leads["e2"], self.exec2),
            "lead1": self._activity("lead1", self.leads["lead1"], self.lead1),
            "e3": self._activity("e3", self.leads["e3"], self.exec3),
            "e4": self._activity("e4", self.leads["e4"], self.exec4),
            "unassigned": self._activity(
                "unassigned", self.leads["unassigned"], self.admin_emp
            ),
            "support": self._activity(
                "support",
                self.leads["support"],
                self.support,
                department="SUPPORT",
            ),
            "bd": self._activity(
                "bd",
                self.leads["bd"],
                self.bd,
                department="BUSINESS_DEVELOPMENT",
            ),
        }

        self.followups = {
            "e1": self._followup(
                "e1", self.leads["e1"], self.exec1, self.exec1
            ),
            "e2": self._followup(
                "e2", self.leads["e2"], self.exec2, self.exec2
            ),
            "lead1": self._followup(
                "lead1", self.leads["lead1"], self.lead1, self.lead1
            ),
            "e3": self._followup(
                "e3", self.leads["e3"], self.exec3, self.exec3
            ),
            "e4": self._followup(
                "e4", self.leads["e4"], self.exec4, self.exec4
            ),
            "mgr1_unassigned": self._followup(
                "mgr1_unassigned",
                self.leads["unassigned"],
                self.mgr1,
                self.mgr1,
            ),
            "support": self._followup(
                "support",
                self.leads["support"],
                self.support,
                self.support,
                owner_department="SUPPORT",
            ),
            "bd": self._followup(
                "bd",
                self.leads["bd"],
                self.bd,
                self.bd,
                owner_department="BUSINESS_DEVELOPMENT",
            ),
        }

        self.invoices = {
            "e1": self._invoice(
                "0001",
                self.customers["e1"],
                self.leads["e1"],
                self.exec1,
                10000.0,
                datetime(2026, 10, 16, 10, 0, 0),
            ),
            "e2": self._invoice(
                "0002",
                self.customers["e2"],
                self.leads["e2"],
                self.exec2,
                15000.0,
                datetime(2026, 10, 17, 11, 0, 0),
            ),
            "e4": self._invoice(
                "0004",
                self.customers["e4"],
                self.leads["e4"],
                self.exec4,
                20000.0,
                datetime(2026, 10, 18, 12, 0, 0),
            ),
            "unassigned": self._invoice(
                "0003",
                self.customers["unattached"],
                None,
                None,
                41300.0,
                datetime(2026, 11, 6, 8, 25, 48),
            ),
        }
        self.targets = {
            "mgr1": self._target(self.mgr1, 100000.0),
            "mgr2": self._target(self.mgr2, 110000.0),
            "lead1": self._target(self.lead1, 50000.0),
            "lead2": self._target(self.lead2, 52000.0),
            "lead3": self._target(self.lead3, 53000.0),
            "exec1": self._target(self.exec1, 30000.0),
            "exec2": self._target(self.exec2, 20000.0),
            "exec3": self._target(self.exec3, 40000.0),
            "exec4": self._target(self.exec4, 25000.0),
            "exec5": self._target(self.exec5, 35000.0),
            "generic_sales": self._target(self.generic_sales, 15000.0),
        }
        self.db.commit()

    # ------------------------------------------------------------------
    # Assertion helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _ids(rows):
        return {
            row["id"] if isinstance(row, dict) else row.id
            for row in rows
        }

    def _assert_http_error(self, status_code, func, *args, **kwargs):
        with self.assertRaises(HTTPException) as ctx:
            func(*args, **kwargs)
        self.assertEqual(ctx.exception.status_code, status_code)
        return ctx.exception

    def _listed_users(self, user, sales_lead_id=None):
        return list_users(
            department=None,
            role=None,
            status=None,
            search=None,
            sales_lead_id=sales_lead_id,
            db=self.db,
            current_user=user,
        )

    def _listed_employees(self, user, status_filter=None):
        return list_employees(
            status_filter=status_filter,
            db=self.db,
            current_user=user,
        )

    def _listed_leads(self, user, *, sales_only=False):
        return list_leads(
            status_val=None,
            page=None,
            page_size=None,
            limit=None,
            bd_only=False,
            sales_only=sales_only,
            db=self.db,
            current_user=user,
        )

    def _lead_ids(self, user, *, sales_only=False):
        return self._ids(self._listed_leads(user, sales_only=sales_only)["items"])

    def _lead_stats(self, user, *, sales_only=False):
        return get_leads_stats(
            only_my=False,
            bd_only=False,
            sales_only=sales_only,
            db=self.db,
            current_user=user,
        )

    def _call_rows(self, user, *, employee_id=None):
        return list_call_logs(
            response=Response(),
            lead_id=None,
            employee_id=employee_id,
            call_status=None,
            direction=None,
            call_direction=None,
            provider=None,
            department=None,
            search=None,
            start_date=None,
            end_date=None,
            page=1,
            limit=100,
            bd_only=False,
            db=self.db,
            current_user=user,
        )

    def _monitoring_calls(self, user, *, employee_id=None):
        return get_all_employee_call_records(
            employee_id=employee_id,
            call_status=None,
            date_filter=None,
            search=None,
            db=self.db,
            current_user=user,
        )

    def _activities(self, user):
        return get_activities(
            lead_id=None,
            customer_id=None,
            employee_id=None,
            type=None,
            activity_type=None,
            source=None,
            scope=None,
            department=None,
            limit=100,
            offset=0,
            db=self.db,
            current_user=user,
        )

    def _customers(self, user):
        return list_customers(search=None, db=self.db, current_user=user)

    def _followups(self, user, *, call_id=None):
        return list_followups(
            status_filter=None,
            status=None,
            priority_filter=None,
            priority=None,
            date_filter=None,
            search=None,
            lead_id=None,
            call_id=call_id,
            followup_type=None,
            type_filter=None,
            assigned_to_filter=None,
            assigned_to=None,
            department=None,
            upcoming_only=False,
            db=self.db,
            current_user=user,
        )

    def _dashboard(self, user):
        return dashboard_stats(
            period_type=None,
            period_year=None,
            period_month=None,
            start_date=None,
            end_date=None,
            db=self.db,
            current_user=user,
        )

    def _overview(self, user, *, salesperson_id=None):
        return sales_overview_report(
            start_date=self.START_DATE,
            end_date=self.END_DATE,
            team=None,
            salesperson_id=salesperson_id,
            source=None,
            db=self.db,
            current_user=user,
        )

    def _revenue(self, user, *, salesperson_id=None):
        return sales_revenue_report(
            start_date=self.START_DATE,
            end_date=self.END_DATE,
            team=None,
            salesperson_id=salesperson_id,
            db=self.db,
            current_user=user,
        )

    def _my_target(self, user, *, year=2026, month=10, period_type="monthly"):
        return get_my_target(
            period_year=year,
            period_month=month,
            period_type=period_type,
            db=self.db,
            current_user=user,
        )

    def _achievements(
        self,
        user,
        *,
        year=2026,
        month=10,
        period_type="monthly",
        department=None,
        employee_id=None,
    ):
        return get_employee_achievements(
            period_year=year,
            period_month=month,
            period_type=period_type,
            department=department,
            employee_id=employee_id,
            db=self.db,
            current_user=user,
        )

    def _targets(
        self,
        user,
        *,
        year=2026,
        month=10,
        period_type="monthly",
        employee_id=None,
    ):
        return get_targets(
            period_year=year,
            period_month=month,
            period_type=period_type,
            employee_id=employee_id,
            db=self.db,
            current_user=user,
        )

    def _set_role_module_scope(
        self,
        role_name,
        modules,
        view_scope,
        *,
        has_access=True,
    ):
        role = self.db.query(Role).filter(Role.name == role_name).one()
        for module in modules:
            permission = (
                self.db.query(RolePermission)
                .filter(
                    RolePermission.role_id == role.id,
                    RolePermission.module == module,
                )
                .one()
            )
            permission.has_access = has_access
            permission.can_view = has_access
            permission.view_scope = view_scope
        self.db.commit()
        self.db.expire_all()

    def _scoped_access_snapshot(self, user):
        dashboard = self._dashboard(user)
        overview = self._overview(user)
        revenue = self._revenue(user)
        target = self._my_target(user)
        return {
            "dashboard": (
                dashboard["dashboard_type"],
                dashboard["role"],
                dashboard["department"],
                dashboard["total_leads"],
                dashboard["converted_leads"],
                dashboard["total_customers"],
                dashboard["connected_calls"],
                tuple(sorted(
                    (
                        row["name"],
                        row["leads"],
                        row["calls"],
                        row["followups"],
                        row["converted"],
                        row["revenue"],
                    )
                    for row in dashboard["team_performance"]
                )),
                tuple(sorted(
                    (row["employee_name"], row["count"])
                    for row in dashboard["employee_lead_counts"]
                )),
                tuple(sorted(
                    row["notes"] for row in dashboard["upcoming_followups"]
                )),
                tuple(sorted(
                    row["notes"] for row in dashboard["overdue_followups"]
                )),
                tuple(sorted(
                    row["notes"] for row in dashboard["today_followup_items"]
                )),
                tuple(sorted(
                    row["title"] for row in dashboard["today_activities"]
                )),
            ),
            "leads": tuple(sorted(self._lead_ids(user))),
            "calls": tuple(sorted(self._ids(self._call_rows(user).items))),
            "activities": tuple(sorted(self._ids(self._activities(user)))),
            "customers": tuple(sorted(self._ids(self._customers(user)))),
            "followups": tuple(sorted(self._ids(self._followups(user)))),
            "overview": (
                overview["kpis"]["total_leads"]["value"],
                overview["kpis"]["won_deals"]["value"],
                overview["kpis"]["total_revenue"]["value"],
                tuple(sorted(
                    row["name"] for row in overview["top_salespersons"]
                )),
                tuple(sorted(
                    row["id"]
                    for row in overview["filter_options"]["salespersons"]
                    if row["id"] != 0
                )),
            ),
            "revenue": (
                revenue["kpis"]["total_revenue"]["payments_count"],
                revenue["kpis"]["total_revenue"]["transactions_count"],
                revenue["kpis"]["total_revenue"]["raw_val"],
                tuple(sorted(
                    row["invoice_id"]
                    for row in revenue["deals_details"]
                    if row.get("invoice_id") is not None
                )),
                tuple(sorted(
                    row["name"] for row in revenue["revenue_by_salesperson"]
                )),
            ),
            "targets": tuple(sorted(
                row.employee_id for row in self._targets(user)
            )),
            "achievements": tuple(sorted(
                (row.employee_id, row.assigned_target, row.actual_revenue)
                for row in self._achievements(user)
            )),
            "my_target": (
                target.employee_id,
                target.has_target,
                target.assigned_target,
                target.actual_revenue,
                target.confirmed_invoices_count,
            ),
        }

    # ------------------------------------------------------------------
    # Directories + My Team
    # ------------------------------------------------------------------
    def test_employee_and_user_directory_hierarchy_and_reporting_metadata(self):
        # Employee directory follows the shared branch graph.
        self.assertEqual(self._ids(self._listed_employees(self.mgr1_user)), self.mgr1_ids)
        self.assertEqual(self._ids(self._listed_employees(self.mgr2_user)), self.mgr2_ids)
        self.assertEqual(self._ids(self._listed_employees(self.lead1_user)), self.lead1_ids)
        self.assertEqual(self._ids(self._listed_employees(self.exec1_user)), {self.exec1.id})

        # Admin sees the Sales roster and Support, but never BD.
        admin_emps = self._ids(self._listed_employees(self.admin_user))
        self.assertTrue(self.sales_all_ids.issubset(admin_emps))
        self.assertIn(self.support.id, admin_emps)
        self.assertNotIn(self.bd.id, admin_emps)

        # Manager/Lead user directories mirror their employee branch scope.
        mgr1_users = self._listed_users(self.mgr1_user)
        self.assertEqual({row.id for row in mgr1_users}, self.mgr1_user_ids)
        self.assertEqual(len(mgr1_users), len(self.mgr1_user_ids))
        self.assertEqual(
            {row.id for row in self._listed_users(self.mgr2_user)},
            self.mgr2_user_ids,
        )
        self.assertEqual(
            {row.id for row in self._listed_users(self.lead1_user)},
            self.lead1_user_ids,
        )

        # Admin sees non-BD users only and every returned row is deduplicated.
        admin_users = self._listed_users(self.admin_user)
        admin_user_ids = {row.id for row in admin_users}
        self.assertEqual(len(admin_users), len(admin_user_ids))
        self.assertTrue(set(self.users[key].id for key in self.users if key != "bd").issubset(admin_user_ids))
        self.assertNotIn(self.bd_user.id, admin_user_ids)

        # Reporting metadata is populated on directory rows and user detail.
        exec1_row = next(row for row in mgr1_users if row.id == self.exec1_user.id)
        self.assertEqual(exec1_row.reporting_to_employee_id, self.lead1.id)
        self.assertEqual(exec1_row.reporting_to_name, self.lead1.name)
        self.assertEqual(exec1_row.reporting_to_role, "SALES_LEAD")
        self.assertEqual(exec1_row.sales_lead_id, self.lead1.id)
        self.assertEqual(exec1_row.sales_lead_name, self.lead1.name)

        exec3_detail = build_user_detail(self.exec3_user, self.db)
        self.assertEqual(exec3_detail.reporting_to_employee_id, self.lead2.id)
        self.assertEqual(exec3_detail.reporting_to_role, "SALES_LEAD")
        self.assertEqual(exec3_detail.sales_lead_id, self.lead2.id)

        lead1_detail = build_user_detail(self.lead1_user, self.db)
        self.assertEqual(lead1_detail.reporting_to_employee_id, self.mgr1.id)
        self.assertEqual(lead1_detail.reporting_to_role, "SALES_MANAGER")
        self.assertEqual(lead1_detail.sales_lead_id, self.lead1.id)
        self.assertEqual(lead1_detail.sales_lead_name, self.lead1.name)

        # Sales Lead filter narrows within the manager's authorized branch.
        filtered = self._listed_users(self.mgr1_user, sales_lead_id=self.lead1.id)
        self.assertEqual(
            {row.id for row in filtered},
            {self.lead1_user.id, self.exec1_user.id, self.exec2_user.id},
        )
        self._assert_http_error(
            403, self._listed_users, self.mgr1_user, sales_lead_id=self.lead3.id
        )
        self._assert_http_error(
            403, self._listed_users, self.lead1_user, sales_lead_id=self.lead2.id
        )
        self._assert_http_error(
            404, self._listed_users, self.mgr1_user, sales_lead_id=self.exec1.id
        )
        self._assert_http_error(
            404, self._listed_users, self.mgr1_user, sales_lead_id=999999
        )

    def test_my_team_hierarchy_sales_lead_filter_and_reporting_columns(self):
        mgr_team = get_my_team(self.mgr1_user, self.db)
        self.assertEqual(mgr_team["total"], 7)
        self.assertEqual(mgr_team["total"], len(mgr_team["employees"]))
        self.assertEqual(
            {row["employee_id"] for row in mgr_team["employees"]},
            self.mgr1_ids - {self.mgr1.id},
        )
        self.assertEqual(
            {lead["employee_id"] for lead in mgr_team["sales_leads"]},
            {self.lead1.id, self.lead2.id},
        )
        by_id = {row["employee_id"]: row for row in mgr_team["employees"]}
        for row in mgr_team["employees"]:
            for key in (
                "reporting_to_employee_id",
                "reporting_to_name",
                "reporting_to_role",
                "sales_lead_id",
                "sales_lead_name",
            ):
                self.assertIn(key, row)
        self.assertEqual(by_id[self.exec1.id]["reporting_to_employee_id"], self.lead1.id)
        self.assertEqual(by_id[self.exec1.id]["reporting_to_role"], "SALES_LEAD")
        self.assertEqual(by_id[self.exec1.id]["sales_lead_id"], self.lead1.id)
        self.assertEqual(by_id[self.lead1.id]["reporting_to_employee_id"], self.mgr1.id)
        self.assertEqual(by_id[self.generic_sales.id]["reporting_to_employee_id"], self.lead2.id)

        mgr2_team = get_my_team(self.mgr2_user, self.db)
        self.assertEqual(mgr2_team["total"], 2)
        self.assertEqual(
            {row["employee_id"] for row in mgr2_team["employees"]},
            {self.lead3.id, self.exec4.id},
        )
        self.assertEqual(
            {lead["employee_id"] for lead in mgr2_team["sales_leads"]},
            {self.lead3.id},
        )

        lead_team = get_my_team(self.lead1_user, self.db)
        self.assertEqual(lead_team["total"], 2)
        self.assertEqual(
            {row["employee_id"] for row in lead_team["employees"]},
            {self.exec1.id, self.exec2.id},
        )
        self.assertEqual(lead_team["summary"]["total_employees"], 2)
        self.assertEqual(
            {lead["employee_id"] for lead in lead_team["sales_leads"]},
            {self.lead1.id},
        )

        admin_team = get_my_team(self.admin_user, self.db)
        self.assertEqual(admin_team["total"], 11)
        self.assertEqual(
            {row["employee_id"] for row in admin_team["employees"]},
            self.sales_all_ids,
        )

        # Router endpoint preserves the Sales Lead filter and recomputes summary.
        payload = sales_lead_team(
            period_type=None,
            period_year=None,
            period_month=None,
            start_date=None,
            end_date=None,
            search=None,
            status=None,
            role=None,
            sales_lead_id=self.lead1.id,
            db=self.db,
            current_user=self.mgr1_user,
        )
        self.assertEqual(payload["total"], 3)
        self.assertEqual(
            {row["employee_id"] for row in payload["employees"]},
            self.lead1_ids,
        )
        self.assertEqual(payload["summary"]["total_employees"], 3)
        self.assertEqual(payload["filters"]["sales_lead_id"], self.lead1.id)

        lead2_filtered = get_my_team(
            self.mgr1_user, self.db, sales_lead_id=self.lead2.id
        )
        self.assertEqual(
            {row["employee_id"] for row in lead2_filtered["employees"]},
            {self.lead2.id, self.exec3.id, self.generic_sales.id},
        )

        self._assert_http_error(
            403,
            get_my_team,
            self.mgr1_user,
            self.db,
            sales_lead_id=self.lead3.id,
        )
        self._assert_http_error(
            403,
            get_my_team,
            self.mgr2_user,
            self.db,
            sales_lead_id=self.lead1.id,
        )
        self._assert_http_error(
            403,
            get_my_team,
            self.lead1_user,
            self.db,
            sales_lead_id=self.lead2.id,
        )
        self._assert_http_error(
            404,
            get_my_team,
            self.mgr1_user,
            self.db,
            sales_lead_id=self.exec1.id,
        )
        self._assert_http_error(
            404,
            get_my_team,
            self.mgr1_user,
            self.db,
            sales_lead_id=999999,
        )

    def test_reassignment_refreshes_directories_team_and_scope_immediately(self):
        # Before reassignment, lead2 can select exec3 while lead1 cannot.
        self.assertEqual(
            self._ids(self._call_rows(self.lead2_user, employee_id=self.exec3.id).items),
            {self.calls["e3"].id},
        )
        self._assert_http_error(
            403, self._call_rows, self.lead1_user, employee_id=self.exec3.id
        )

        # Move exec3 from lead2 to lead1.
        self.exec3.manager_id = self.lead1.id
        self.exec3.reporting_manager_id = self.lead1_user.id
        self.exec3_user.reporting_manager_id = self.lead1_user.id
        self.db.commit()

        self.assertEqual(
            self._ids(self._listed_employees(self.lead1_user, status_filter="ACTIVE")),
            self.lead1_ids | {self.exec3.id},
        )
        self.assertNotIn(
            self.exec3.id,
            self._ids(self._listed_employees(self.lead2_user, status_filter="ACTIVE")),
        )
        self.assertEqual(
            self._ids(self._call_rows(self.lead1_user, employee_id=self.exec3.id).items),
            {self.calls["e3"].id},
        )
        self._assert_http_error(
            403, self._call_rows, self.lead2_user, employee_id=self.exec3.id
        )
        self.assertEqual(
            {row.id for row in self._listed_users(self.lead1_user)},
            self.lead1_user_ids | {self.exec3_user.id},
        )
        self.assertNotIn(
            self.exec3_user.id,
            {row.id for row in self._listed_users(self.lead2_user)},
        )
        self.assertIn(
            self.exec3.id,
            {row["employee_id"] for row in get_my_team(self.lead1_user, self.db)["employees"]},
        )
        self.assertNotIn(
            self.exec3.id,
            {row["employee_id"] for row in get_my_team(self.lead2_user, self.db)["employees"]},
        )
        self.assertIn(self.leads["e3"].id, self._lead_ids(self.lead1_user))

        # Move exec4 from mgr2/lead3 into mgr1/lead1: manager branch changes too.
        self.exec4.manager_id = self.lead1.id
        self.exec4.reporting_manager_id = self.lead1_user.id
        self.exec4_user.reporting_manager_id = self.lead1_user.id
        self.db.commit()

        self.assertEqual(get_my_team(self.mgr1_user, self.db)["total"], 8)
        self.assertIn(
            self.exec4.id,
            {row["employee_id"] for row in get_my_team(self.mgr1_user, self.db)["employees"]},
        )
        self.assertEqual(
            {row["employee_id"] for row in get_my_team(self.mgr2_user, self.db)["employees"]},
            {self.lead3.id},
        )
        self.assertNotIn(
            self.exec4.id,
            self._ids(self._listed_employees(self.mgr2_user)),
        )
        self.assertIn(self.exec4.id, self._ids(self._listed_employees(self.mgr1_user)))
        self.assertIn(
            self.exec4.id,
            self._ids(self._listed_employees(self.mgr1_user, status_filter="ACTIVE")),
        )
        self.assertNotIn(
            self.exec4.id,
            self._ids(self._listed_employees(self.mgr2_user, status_filter="ACTIVE")),
        )
        self.assertEqual(
            self._ids(self._call_rows(self.mgr1_user, employee_id=self.exec4.id).items),
            {self.calls["e4"].id},
        )
        self._assert_http_error(
            403, self._call_rows, self.mgr2_user, employee_id=self.exec4.id
        )
        self.assertIn(self.leads["e4"].id, self._lead_ids(self.mgr1_user))
        self.assertNotIn(self.leads["e4"].id, self._lead_ids(self.mgr2_user))
        self.assertEqual(self._lead_stats(self.mgr2_user)["allLeads"], 1)

    # ------------------------------------------------------------------
    # Leads
    # ------------------------------------------------------------------
    def test_leads_and_stats_follow_strict_hierarchy_scope(self):
        expected = {
            "mgr1": (
                self.mgr1_user,
                {self.leads[k].id for k in ("e1", "e2", "lead1", "e3", "exec5", "generic", "unassigned")},
            ),
            "mgr2": (
                self.mgr2_user,
                {self.leads["e4"].id, self.leads["unassigned"].id},
            ),
            "lead1": (
                self.lead1_user,
                {self.leads["e1"].id, self.leads["e2"].id, self.leads["lead1"].id},
            ),
            "exec1": (self.exec1_user, {self.leads["e1"].id}),
            "admin": (
                self.admin_user,
                {self.leads[k].id for k in (
                    "e1", "e2", "lead1", "e3", "exec5", "generic",
                    "e4", "unassigned", "support",
                )},
            ),
        }
        for label, (user, expected_ids) in expected.items():
            with self.subTest(actor=label):
                self.assertEqual(self._lead_ids(user), expected_ids)
                self.assertEqual(self._lead_stats(user)["allLeads"], len(expected_ids))
                self.assertNotIn(self.leads["bd"].id, expected_ids)

        self.assertEqual(self._lead_stats(self.mgr1_user)["wonLeads"], 2)
        self.assertEqual(self._lead_stats(self.lead1_user)["wonLeads"], 2)
        self.assertEqual(self._lead_stats(self.exec1_user)["wonLeads"], 1)
        self.assertEqual(self._lead_stats(self.mgr2_user)["wonLeads"], 1)
        self.assertEqual(self._lead_stats(self.admin_user)["wonLeads"], 3)
        self.assertEqual(self._lead_stats(self.mgr1_user)["callLogs"], 3)
        self.assertEqual(self._lead_stats(self.lead1_user)["callLogs"], 2)
        self.assertEqual(self._lead_stats(self.exec1_user)["callLogs"], 1)
        self.assertEqual(self._lead_stats(self.mgr2_user)["callLogs"], 1)

        # Sales-only population excludes the Support-assigned lead.
        self.assertEqual(
            self._lead_ids(self.admin_user, sales_only=True),
            {self.leads[k].id for k in (
                "e1", "e2", "lead1", "e3", "exec5", "generic", "e4", "unassigned",
            )},
        )
        self.assertNotIn(
            self.leads["support"].id,
            self._lead_ids(self.mgr1_user, sales_only=True),
        )

        # Direct lead access enforces the same branch.
        self.assertEqual(
            get_lead(
                lead_id=self.leads["e1"].id,
                db=self.db,
                current_user=self.lead1_user,
            ).id,
            self.leads["e1"].id,
        )
        self.assertEqual(
            get_lead(
                lead_id=self.leads["unassigned"].id,
                db=self.db,
                current_user=self.mgr1_user,
            ).id,
            self.leads["unassigned"].id,
        )
        for user, key, status_code in (
            (self.lead1_user, "e3", 403),
            (self.lead1_user, "unassigned", 403),
            (self.exec1_user, "e2", 403),
            (self.mgr1_user, "e4", 403),
            (self.mgr2_user, "e1", 403),
            (self.lead1_user, "support", 403),
        ):
            with self.subTest(user=user.username, lead=key):
                self._assert_http_error(
                    status_code,
                    get_lead,
                    lead_id=self.leads[key].id,
                    db=self.db,
                    current_user=user,
                )

    # ------------------------------------------------------------------
    # Dashboard + Sales reports
    # ------------------------------------------------------------------
    def test_dashboard_hierarchy_scope_and_unassigned_rules(self):
        expected = {
            "mgr1": {
                "user": self.mgr1_user,
                "total_leads": 7,
                "converted": 3,
                "customers": 5,
                "connected_calls": 3,
                "team_names": {
                    emp.name for key, emp in self.emps.items()
                    if key not in ("admin", "support", "bd", "mgr2", "lead3", "exec4")
                },
            },
            "mgr2": {
                "user": self.mgr2_user,
                "total_leads": 2,
                "converted": 2,
                "customers": 3,
                "connected_calls": 1,
                "team_names": {self.mgr2.name, self.lead3.name, self.exec4.name},
            },
            "exec1": {
                "user": self.exec1_user,
                "total_leads": 1,
                "converted": 1,
                "customers": 2,
                "connected_calls": 1,
                "team_names": {self.exec1.name},
            },
            "admin": {
                "user": self.admin_user,
                # Admin's Sales dashboard is Sales-roster plus unassigned:
                # the Support-assigned lead is not part of the Sales total.
                "total_leads": 8,
                "converted": 4,
                "customers": 7,
                "connected_calls": 4,
                "team_names": {emp.name for emp in self.emps.values() if emp.id in self.sales_all_ids},
            },
        }
        for label, spec in expected.items():
            with self.subTest(actor=label):
                data = self._dashboard(spec["user"])
                self.assertEqual(data["total_leads"], spec["total_leads"])
                self.assertEqual(data["converted_leads"], spec["converted"])
                self.assertEqual(data["total_customers"], spec["customers"])
                self.assertEqual(data["connected_calls"], spec["connected_calls"])
                self.assertEqual(
                    {row["name"] for row in data["team_performance"]},
                    spec["team_names"],
                )

        # Sales Leads receive the common Sales dashboard payload scoped to
        # their own reporting branch (never separate/legacy dashboard data).
        lead1_dash = self._dashboard(self.lead1_user)
        self.assertEqual(lead1_dash["dashboard_type"], "sales")
        self.assertEqual(lead1_dash["role"], "SALES_LEAD")
        self.assertEqual(lead1_dash["department"], "SALES")
        self.assertEqual(lead1_dash["total_leads"], 3)
        self.assertEqual(lead1_dash["converted_leads"], 2)
        self.assertEqual(lead1_dash["total_customers"], 3)
        self.assertEqual(lead1_dash["connected_calls"], 2)
        self.assertEqual(
            {row["name"] for row in lead1_dash["team_performance"]},
            {self.lead1.name, self.exec1.name, self.exec2.name},
        )
        self.assertEqual(
            {
                row["name"]: {
                    key: row[key]
                    for key in ("leads", "calls", "followups", "converted", "revenue")
                }
                for row in lead1_dash["team_performance"]
            },
            {
                self.lead1.name: {
                    "leads": 1,
                    "calls": 0,
                    "followups": 1,
                    "converted": 0,
                    "revenue": 0.0,
                },
                self.exec1.name: {
                    "leads": 1,
                    "calls": 1,
                    "followups": 1,
                    "converted": 1,
                    "revenue": 10000.0,
                },
                self.exec2.name: {
                    "leads": 1,
                    "calls": 1,
                    "followups": 1,
                    "converted": 1,
                    "revenue": 15000.0,
                },
            },
        )
        self.assertEqual(
            {
                row["employee_name"]: row["count"]
                for row in lead1_dash["employee_lead_counts"]
            },
            {self.lead1.name: 1, self.exec1.name: 1, self.exec2.name: 1},
        )
        self.assertEqual(
            {row["notes"] for row in lead1_dash["upcoming_followups"]},
            {
                "Hierarchy follow-up lead1",
                "Hierarchy follow-up e1",
                "Hierarchy follow-up e2",
            },
        )
        self.assertEqual(
            [row["notes"] for row in lead1_dash["upcoming_followups"]],
            [
                "Hierarchy follow-up e1",
                "Hierarchy follow-up e2",
                "Hierarchy follow-up lead1",
            ],
        )
        self.assertEqual(
            {row["title"] for row in lead1_dash["today_activities"]},
            {
                "Hierarchy activity lead1",
                "Hierarchy activity e1",
                "Hierarchy activity e2",
            },
        )
        self.assertNotIn("sales_lead", lead1_dash)
        self.assertNotIn("support", lead1_dash)
        self.assertNotIn("bd", lead1_dash)

    def test_custom_role_permission_scopes_never_widen_sales_hierarchy(self):
        actors = {
            "lead1": self.lead1_user,
            "exec1": self.exec1_user,
            "mgr1": self.mgr1_user,
            "admin": self.admin_user,
        }
        baseline = {
            label: self._scoped_access_snapshot(user)
            for label, user in actors.items()
        }

        # Explicit branch expectations for the fixture: no cross-branch,
        # Support, BD, or unassigned leakage.
        self.assertEqual(
            set(baseline["lead1"]["leads"]),
            {self.leads["lead1"].id, self.leads["e1"].id, self.leads["e2"].id},
        )
        self.assertEqual(
            set(baseline["lead1"]["followups"]),
            {
                self.followups["lead1"].id,
                self.followups["e1"].id,
                self.followups["e2"].id,
            },
        )
        self.assertEqual(
            set(baseline["lead1"]["activities"]),
            {
                self.activities["lead1"].id,
                self.activities["e1"].id,
                self.activities["e2"].id,
            },
        )
        self.assertEqual(set(baseline["lead1"]["targets"]), self.lead1_ids)
        self.assertEqual(set(baseline["mgr1"]["targets"]), self.mgr1_ids)
        self.assertEqual(set(baseline["exec1"]["targets"]), {self.exec1.id})
        self.assertEqual(set(baseline["admin"]["targets"]), self.sales_all_ids)

        for label in ("lead1", "exec1", "mgr1"):
            with self.subTest(actor=label):
                snapshot = baseline[label]
                self.assertNotIn(self.bd.id, snapshot["customers"])
                self.assertNotIn(self.support.id, snapshot["customers"])
                self.assertNotIn(self.followups["support"].id, snapshot["followups"])
                self.assertNotIn(self.followups["bd"].id, snapshot["followups"])
                self.assertNotIn(self.activities["support"].id, snapshot["activities"])
                self.assertNotIn(self.activities["bd"].id, snapshot["activities"])
                self.assertNotIn(self.leads["support"].id, snapshot["leads"])
                self.assertNotIn(self.leads["bd"].id, snapshot["leads"])
        self.assertNotIn(self.bd.id, baseline["admin"]["targets"])
        self.assertNotIn(self.support.id, baseline["admin"]["targets"])

        # A custom company-wide role scope must not widen any Sales hierarchy
        # role beyond its reporting branch.
        widen_modules = [
            "dashboard",
            "leads",
            "calls",
            "followups",
            "customers",
            "activities",
            "reports",
        ]
        for role_name in ("SALES_LEAD", "SALES_MANAGER", "SALES_EXECUTIVE"):
            self._set_role_module_scope(role_name, widen_modules, "company")

        widened = {
            label: self._scoped_access_snapshot(user)
            for label, user in actors.items()
        }
        for label in actors:
            with self.subTest(scope="company", actor=label):
                self.assertEqual(widened[label], baseline[label])

        # Narrowing custom scopes may hide records inside the branch, but must
        # still preserve the normalized hierarchy dashboard, follow-up,
        # activity, team, target, and revenue boundaries.
        narrow_modules = [
            "dashboard",
            "leads",
            "calls",
            "followups",
            "customers",
            "activities",
        ]
        self._set_role_module_scope("SALES_LEAD", narrow_modules, "own")
        self._set_role_module_scope("SALES_MANAGER", narrow_modules, "own")
        self._set_role_module_scope("SALES_EXECUTIVE", narrow_modules, "team")

        narrowed = {
            label: self._scoped_access_snapshot(user)
            for label, user in actors.items()
        }
        for label in actors:
            with self.subTest(scope="narrowed", actor=label):
                self.assertEqual(
                    narrowed[label]["dashboard"], baseline[label]["dashboard"]
                )
                for key in (
                    "calls",
                    "activities",
                    "customers",
                    "followups",
                    "overview",
                    "revenue",
                    "targets",
                    "achievements",
                    "my_target",
                ):
                    self.assertEqual(
                        narrowed[label][key],
                        baseline[label][key],
                        f"{label} {key}",
                    )
                self.assertTrue(
                    set(narrowed[label]["leads"]).issubset(
                        set(baseline[label]["leads"])
                    )
                )

    def test_sales_targets_and_achievements_follow_hierarchy_scope(self):
        target_users = {
            "mgr1": self.mgr1_user,
            "mgr2": self.mgr2_user,
            "lead1": self.lead1_user,
            "exec1": self.exec1_user,
            "admin": self.admin_user,
        }
        expected_target_ids = {
            "mgr1": self.mgr1_ids,
            "mgr2": self.mgr2_ids,
            "lead1": self.lead1_ids,
            "exec1": {self.exec1.id},
            "admin": self.sales_all_ids,
        }
        for label, expected_ids in expected_target_ids.items():
            with self.subTest(actor=label, endpoint="targets"):
                rows = self._targets(target_users[label])
                self.assertEqual({row.employee_id for row in rows}, expected_ids)
                self.assertEqual(len(rows), len(expected_ids))

        self.assertEqual(
            {
                row.employee_id
                for row in self._targets(
                    self.lead1_user, employee_id=self.exec1.id
                )
            },
            {self.exec1.id},
        )
        self.assertEqual(
            {
                row.employee_id
                for row in self._targets(
                    self.mgr1_user, employee_id=self.lead2.id
                )
            },
            {self.lead2.id},
        )
        for user, employee_id in (
            (self.lead1_user, self.exec3.id),
            (self.mgr1_user, self.exec4.id),
            (self.exec1_user, self.exec2.id),
            (self.mgr2_user, self.lead1.id),
        ):
            with self.subTest(user=user.username, employee_id=employee_id):
                self._assert_http_error(
                    403, self._targets, user, employee_id=employee_id
                )

        expected_achievements = {
            "mgr1": {
                self.mgr1.id: (100000.0, 0.0, 100000.0, 0.0, 0),
                self.lead1.id: (50000.0, 0.0, 50000.0, 0.0, 0),
                self.lead2.id: (52000.0, 0.0, 52000.0, 0.0, 0),
                self.exec1.id: (30000.0, 10000.0, 20000.0, 33.3, 1),
                self.exec2.id: (20000.0, 15000.0, 5000.0, 75.0, 1),
                self.exec3.id: (40000.0, 0.0, 40000.0, 0.0, 0),
                self.exec5.id: (35000.0, 0.0, 35000.0, 0.0, 0),
                self.generic_sales.id: (15000.0, 0.0, 15000.0, 0.0, 0),
            },
            "lead1": {
                self.lead1.id: (50000.0, 0.0, 50000.0, 0.0, 0),
                self.exec1.id: (30000.0, 10000.0, 20000.0, 33.3, 1),
                self.exec2.id: (20000.0, 15000.0, 5000.0, 75.0, 1),
            },
            "exec1": {
                self.exec1.id: (30000.0, 10000.0, 20000.0, 33.3, 1),
            },
        }
        for label, expected_rows in expected_achievements.items():
            with self.subTest(actor=label, endpoint="achievements"):
                rows = self._achievements(target_users[label])
                self.assertEqual(
                    {row.employee_id for row in rows}, set(expected_rows)
                )
                by_id = {row.employee_id: row for row in rows}
                for employee_id, values in expected_rows.items():
                    row = by_id[employee_id]
                    self.assertEqual(
                        (
                            row.assigned_target,
                            row.actual_revenue,
                            row.remaining_target,
                            row.achievement_percentage,
                            row.confirmed_invoices_count,
                        ),
                        values,
                    )
                    self.assertEqual(row.department, "SALES")

        admin_rows = self._achievements(self.admin_user)
        self.assertEqual(
            {row.employee_id for row in admin_rows}, self.sales_all_ids
        )
        self.assertNotIn(
            self.support.id, {row.employee_id for row in admin_rows}
        )
        self.assertNotIn(self.bd.id, {row.employee_id for row in admin_rows})
        admin_by_id = {row.employee_id: row for row in admin_rows}
        self.assertEqual(admin_by_id[self.exec1.id].actual_revenue, 10000.0)
        self.assertEqual(admin_by_id[self.exec2.id].actual_revenue, 15000.0)
        self.assertEqual(admin_by_id[self.exec4.id].actual_revenue, 20000.0)
        self.assertEqual(admin_by_id[self.exec4.id].assigned_target, 25000.0)
        self.assertEqual(sum(row.actual_revenue for row in admin_rows), 45000.0)

        self.assertEqual(
            {
                row.employee_id
                for row in self._achievements(
                    self.lead1_user, employee_id=self.exec1.id
                )
            },
            {self.exec1.id},
        )
        for user, employee_id in (
            (self.lead1_user, self.exec3.id),
            (self.mgr1_user, self.exec4.id),
            (self.exec1_user, self.exec2.id),
        ):
            with self.subTest(user=user.username, employee_id=employee_id):
                self._assert_http_error(
                    403,
                    self._achievements,
                    user,
                    employee_id=employee_id,
                )

        # The unassigned November invoice never leaks into a Sales user's
        # achievement or own-target revenue.
        november_rows = self._achievements(self.lead1_user, month=11)
        self.assertEqual(
            {row.employee_id for row in november_rows}, self.lead1_ids
        )
        for row in november_rows:
            self.assertEqual(row.actual_revenue, 0.0)
            self.assertEqual(row.confirmed_invoices_count, 0)
            self.assertEqual(row.assigned_target, 0.0)
        november_own = self._my_target(self.lead1_user, month=11)
        self.assertFalse(november_own.has_target)
        self.assertEqual(november_own.assigned_target, 0.0)
        self.assertEqual(november_own.actual_revenue, 0.0)

        own_targets = {
            "mgr1": (
                self.mgr1.id,
                self.mgr1.name,
                True,
                100000.0,
                0.0,
                100000.0,
                0.0,
                0,
            ),
            "mgr2": (
                self.mgr2.id,
                self.mgr2.name,
                True,
                110000.0,
                0.0,
                110000.0,
                0.0,
                0,
            ),
            "lead1": (
                self.lead1.id,
                self.lead1.name,
                True,
                50000.0,
                0.0,
                50000.0,
                0.0,
                0,
            ),
            "exec1": (
                self.exec1.id,
                self.exec1.name,
                True,
                30000.0,
                10000.0,
                20000.0,
                33.3,
                1,
            ),
            "admin": (
                self.admin_emp.id,
                self.admin_emp.name,
                False,
                0.0,
                0.0,
                0.0,
                0.0,
                0,
            ),
        }
        for label, values in own_targets.items():
            with self.subTest(actor=label, endpoint="my-target"):
                summary = self._my_target(target_users[label])
                self.assertEqual(
                    (
                        summary.employee_id,
                        summary.employee_name,
                        summary.has_target,
                        summary.assigned_target,
                        summary.actual_revenue,
                        summary.remaining_target,
                        summary.achievement_percentage,
                        summary.confirmed_invoices_count,
                    ),
                    values,
                )

        for denied_user in (self.support_user, self.bd_user):
            with self.subTest(user=denied_user.username):
                self._assert_http_error(403, self._my_target, denied_user)
                self._assert_http_error(403, self._achievements, denied_user)
                self._assert_http_error(403, self._targets, denied_user)

    def test_sales_overview_and_revenue_reports_scope_and_unassigned_rules(self):
        branch_names = {
            "mgr1": {self.emps[k].name for k in (
                "mgr1", "lead1", "lead2", "exec1", "exec2", "exec3",
                "exec5", "generic_sales",
            )},
            "mgr2": {self.mgr2.name, self.lead3.name, self.exec4.name},
            "lead1": {self.lead1.name, self.exec1.name, self.exec2.name},
            "exec1": {self.exec1.name},
            "admin": {emp.name for emp in self.emps.values() if emp.id in self.sales_all_ids},
        }
        branch_ids = {
            "mgr1": self.mgr1_ids,
            "mgr2": self.mgr2_ids,
            "lead1": self.lead1_ids,
            "exec1": {self.exec1.id},
            "admin": self.sales_all_ids,
        }
        overview_expected = {
            "mgr1": (self.mgr1_user, 7, 3, 66300.0),
            "mgr2": (self.mgr2_user, 2, 2, 61300.0),
            "lead1": (self.lead1_user, 3, 2, 25000.0),
            "exec1": (self.exec1_user, 1, 1, 10000.0),
            "admin": (self.admin_user, 8, 4, 86300.0),
        }
        for label, (user, total_leads, won, revenue) in overview_expected.items():
            with self.subTest(actor=label):
                overview = self._overview(user)
                self.assertEqual(overview["kpis"]["total_leads"]["value"], total_leads)
                self.assertEqual(overview["kpis"]["won_deals"]["value"], won)
                self.assertEqual(overview["kpis"]["total_revenue"]["value"], revenue)
                self.assertEqual(
                    {row["id"] for row in overview["filter_options"]["salespersons"] if row["id"] != 0},
                    branch_ids[label],
                )
                self.assertEqual(
                    {row["name"] for row in overview["top_salespersons"]},
                    branch_names[label],
                )

        revenue_expected = {
            "mgr1": (
                self.mgr1_user,
                3,
                3,
                0.66,
                {self.invoices["e1"].id, self.invoices["e2"].id, self.invoices["unassigned"].id},
            ),
            "mgr2": (
                self.mgr2_user,
                2,
                2,
                0.61,
                {self.invoices["e4"].id, self.invoices["unassigned"].id},
            ),
            "lead1": (
                self.lead1_user,
                2,
                2,
                0.25,
                {self.invoices["e1"].id, self.invoices["e2"].id},
            ),
            "exec1": (
                self.exec1_user,
                1,
                1,
                0.1,
                {self.invoices["e1"].id},
            ),
            "admin": (
                self.admin_user,
                4,
                4,
                0.86,
                {
                    self.invoices["e1"].id,
                    self.invoices["e2"].id,
                    self.invoices["e4"].id,
                    self.invoices["unassigned"].id,
                },
            ),
        }
        for label, (user, payments, transactions, raw_val, invoice_ids) in revenue_expected.items():
            with self.subTest(actor=label):
                report = self._revenue(user)
                kpi = report["kpis"]["total_revenue"]
                self.assertEqual(kpi["payments_count"], payments)
                self.assertEqual(kpi["transactions_count"], transactions)
                self.assertEqual(kpi["raw_val"], raw_val)
                self.assertEqual(kpi["collected_raw"], raw_val)
                self.assertEqual(
                    {
                        row["invoice_id"]
                        for row in report["deals_details"]
                        if row.get("invoice_id") is not None
                    },
                    invoice_ids,
                )
                self.assertEqual(
                    {row["name"] for row in report["revenue_by_salesperson"]},
                    branch_names[label],
                )
                self.assertEqual(
                    {row["id"] for row in report["filter_options"]["salespersons"] if row["id"] != 0},
                    branch_ids[label],
                )

                if label in ("lead1", "exec1"):
                    self.assertNotIn(
                        self.invoices["unassigned"].id,
                        {
                            row["invoice_id"]
                            for row in report["deals_details"]
                            if row.get("invoice_id") is not None
                        },
                    )

        # Cross-branch salesperson filters are rejected, own allowed filter works.
        self._assert_http_error(
            403, self._revenue, self.lead1_user, salesperson_id=self.exec3.id
        )
        self._assert_http_error(
            403, self._revenue, self.mgr1_user, salesperson_id=self.exec4.id
        )
        self._assert_http_error(
            403, self._overview, self.mgr1_user, salesperson_id=self.exec4.id
        )
        self._assert_http_error(
            403, self._overview, self.lead1_user, salesperson_id=self.lead2.id
        )
        own_revenue = self._revenue(self.exec1_user, salesperson_id=self.exec1.id)
        self.assertEqual(own_revenue["kpis"]["total_revenue"]["payments_count"], 1)
        own_overview = self._overview(self.mgr1_user, salesperson_id=self.exec1.id)
        self.assertEqual(own_overview["kpis"]["won_deals"]["value"], 1)

    # ------------------------------------------------------------------
    # Call logs  + recordings/details + employee monitoring
    # ------------------------------------------------------------------
    def test_ivr_calls_and_employee_monitoring_follow_hierarchy(self):
        id_by_call = {key: call.id for key, call in self.calls.items()}

        # IVR list keeps the legacy unassigned INBOUND bucket but never crosses
        # the team branch or department.
        mgr1_calls = self._ids(self._call_rows(self.mgr1_user).items)
        self.assertEqual(
            mgr1_calls,
            {
                id_by_call["e1"],
                id_by_call["e2"],
                id_by_call["e3"],
                id_by_call["unassigned"],
            },
        )
        mgr2_calls = self._ids(self._call_rows(self.mgr2_user).items)
        self.assertEqual(
            mgr2_calls,
            {id_by_call["e4"], id_by_call["unassigned"]},
        )
        lead1_calls = self._ids(self._call_rows(self.lead1_user).items)
        self.assertTrue({id_by_call["e1"], id_by_call["e2"]}.issubset(lead1_calls))
        self.assertTrue(
            {id_by_call["e3"], id_by_call["e4"], id_by_call["support"]}.isdisjoint(lead1_calls)
        )
        exec1_calls = self._ids(self._call_rows(self.exec1_user).items)
        self.assertIn(id_by_call["e1"], exec1_calls)
        self.assertTrue(
            {id_by_call["e2"], id_by_call["e3"], id_by_call["e4"], id_by_call["support"]}.isdisjoint(exec1_calls)
        )

        self.assertEqual(
            self._ids(self._call_rows(self.mgr1_user, employee_id=self.exec1.id).items),
            {id_by_call["e1"]},
        )
        self._assert_http_error(
            403, self._call_rows, self.mgr1_user, employee_id=self.exec4.id
        )
        self._assert_http_error(
            403, self._call_rows, self.lead1_user, employee_id=self.exec3.id
        )

        # Call detail / recording authorization uses the same branch.
        detail = get_call_log_details(
            call_id=str(self.calls["e1"].id),
            response=Response(),
            db=self.db,
            current_user=self.lead1_user,
        )
        self.assertEqual(detail.id, self.calls["e1"].id)
        detail = get_call_log_details(
            call_id=str(self.calls["e4"].id),
            response=Response(),
            db=self.db,
            current_user=self.admin_user,
        )
        self.assertEqual(detail.id, self.calls["e4"].id)
        for user, key, status_code in (
            (self.lead1_user, "e3", 403),
            (self.lead1_user, "e4", 403),
            (self.lead1_user, "support", 403),
            (self.exec1_user, "e2", 403),
            (self.mgr1_user, "e4", 403),
            (self.mgr2_user, "e1", 403),
            (self.mgr1_user, "support", 403),
            (self.mgr1_user, "unassigned", 403),
        ):
            with self.subTest(user=user.username, call=key):
                self._assert_http_error(
                    status_code,
                    get_call_log_details,
                    call_id=str(self.calls[key].id),
                    response=Response(),
                    db=self.db,
                    current_user=user,
                )

        # Employee monitoring: Sales Lead/Executive are strict, Sales Manager
        # keeps own branch plus unassigned call rows.
        monitoring_mgr1 = self._ids(self._monitoring_calls(self.mgr1_user))
        self.assertEqual(
            monitoring_mgr1,
            {
                id_by_call["e1"],
                id_by_call["e2"],
                id_by_call["e3"],
                id_by_call["unassigned"],
            },
        )
        self.assertEqual(
            self._ids(self._monitoring_calls(self.mgr2_user)),
            {id_by_call["e4"], id_by_call["unassigned"]},
        )
        self.assertEqual(
            self._ids(self._monitoring_calls(self.lead1_user)),
            {id_by_call["e1"], id_by_call["e2"]},
        )
        self.assertEqual(
            self._ids(self._monitoring_calls(self.exec1_user)),
            {id_by_call["e1"]},
        )
        self.assertEqual(
            self._ids(self._monitoring_calls(self.mgr1_user, employee_id=self.exec1.id)),
            {id_by_call["e1"]},
        )
        self._assert_http_error(
            403, self._monitoring_calls, self.mgr1_user, employee_id=self.exec4.id
        )
        self._assert_http_error(
            403, self._monitoring_calls, self.lead1_user, employee_id=self.exec3.id
        )

    def test_call_logs_dropdown_and_selected_employee_calls_notes_followups(self):
        # Add an INBOUND call for exec3 so a selected employee covers both
        # incoming and outgoing calls.
        incoming_e3 = self._call(
            "e3_in",
            self.exec3,
            self.leads["e3"],
            status="ANSWERED",
            direction="INBOUND",
        )
        self.db.commit()

        # Sales Manager dropdown roster: /employees?status_filter=ACTIVE returns
        # Sales Leads, direct reports, everyone under each Lead, and active
        # employees who have no call history. It never leaks another branch or
        # non-Sales departments.
        mgr_roster = self._listed_employees(self.mgr1_user, status_filter="ACTIVE")
        mgr_roster_ids = {emp.id for emp in mgr_roster}
        self.assertEqual(mgr_roster_ids, self.mgr1_ids)
        self.assertEqual(len(mgr_roster), len(mgr_roster_ids))
        self.assertEqual(len({emp.name for emp in mgr_roster}), len(mgr_roster))
        self.assertEqual(len({emp.phone for emp in mgr_roster}), len(mgr_roster))
        for key in (
            "mgr1", "lead1", "lead2", "exec1", "exec2", "exec3",
            "exec5", "generic_sales",
        ):
            self.assertIn(self.emps[key].id, mgr_roster_ids)
        # exec5/generic_sales/Leads have no call history yet still stay visible.
        called_employee_ids = {
            call.employee_id for call in self.calls.values() if call.employee_id
        }
        for key in ("mgr1", "lead1", "lead2", "exec5", "generic_sales"):
            self.assertNotIn(self.emps[key].id, called_employee_ids)
        for hidden in (
            self.emps["mgr2"], self.emps["lead3"], self.emps["exec4"],
            self.emps["support"], self.emps["bd"], self.emps["admin"],
        ):
            self.assertNotIn(hidden.id, mgr_roster_ids)

        # Sales Lead dropdown: own profile + employees assigned under them only.
        lead_roster = self._listed_employees(self.lead1_user, status_filter="ACTIVE")
        self.assertEqual({emp.id for emp in lead_roster}, self.lead1_ids)
        self.assertEqual(len(lead_roster), len(self.lead1_ids))
        self.assertEqual(
            {emp.id for emp in self._listed_employees(self.mgr2_user, status_filter="ACTIVE")},
            self.mgr2_ids,
        )
        admin_roster_ids = {
            emp.id for emp in self._listed_employees(self.admin_user, status_filter="ACTIVE")
        }
        self.assertTrue(self.sales_all_ids.issubset(admin_roster_ids))
        self.assertIn(self.support.id, admin_roster_ids)
        self.assertNotIn(self.bd.id, admin_roster_ids)

        # Login payload used by the frontend carries the team call scope and
        # authenticated employee id for both Sales accounts.
        mgr_out = build_user_out(self.mgr1_user, self.db)
        self.assertEqual(mgr_out.role, "SALES_MANAGER")
        self.assertEqual(mgr_out.employee_id, self.mgr1.id)
        self.assertEqual(mgr_out.permissions["calls"]["view_scope"], "team")
        lead_out = build_user_out(self.lead1_user, self.db)
        self.assertEqual(lead_out.role, "SALES_LEAD")
        self.assertEqual(lead_out.employee_id, self.lead1.id)
        self.assertEqual(lead_out.permissions["calls"]["view_scope"], "team")

        # "All Team Members" includes the whole branch (plus legacy unassigned
        # INBOUND) and never crosses into mgr2/Support/BD.
        manager_all = self._ids(self._call_rows(self.mgr1_user).items)
        self.assertEqual(
            manager_all,
            {
                self.calls["e1"].id,
                self.calls["e2"].id,
                self.calls["e3"].id,
                incoming_e3.id,
                self.calls["unassigned"].id,
            },
        )
        manager2_all = self._ids(self._call_rows(self.mgr2_user).items)
        self.assertEqual(
            manager2_all,
            {self.calls["e4"].id, self.calls["unassigned"].id},
        )

        # Selecting an employee returns only that employee's INBOUND/OUTBOUND
        # calls; employees with no calls return an empty list.
        self.assertEqual(
            self._ids(self._call_rows(self.mgr1_user, employee_id=self.exec3.id).items),
            {self.calls["e3"].id, incoming_e3.id},
        )
        self.assertEqual(
            self._ids(self._call_rows(self.mgr1_user, employee_id=self.exec1.id).items),
            {self.calls["e1"].id},
        )
        self.assertEqual(
            self._ids(self._call_rows(self.mgr1_user, employee_id=self.exec2.id).items),
            {self.calls["e2"].id},
        )
        for key in ("mgr1", "lead1", "exec5", "generic_sales"):
            self.assertEqual(
                self._ids(
                    self._call_rows(
                        self.mgr1_user, employee_id=self.emps[key].id
                    ).items
                ),
                set(),
            )
        self._assert_http_error(
            403, self._call_rows, self.mgr1_user, employee_id=self.exec4.id
        )

        # Sales Lead "All Team Members" and employee selection stay inside the
        # Lead branch; selecting an out-of-branch employee is rejected.
        lead_all = self._ids(self._call_rows(self.lead1_user).items)
        self.assertTrue({self.calls["e1"].id, self.calls["e2"].id}.issubset(lead_all))
        self.assertTrue(
            {
                self.calls["e3"].id,
                incoming_e3.id,
                self.calls["e4"].id,
                self.calls["support"].id,
            }.isdisjoint(lead_all)
        )
        self.assertEqual(
            self._ids(self._call_rows(self.lead1_user, employee_id=self.exec1.id).items),
            {self.calls["e1"].id},
        )
        self.assertEqual(
            self._ids(self._call_rows(self.lead1_user, employee_id=self.lead1.id).items),
            set(),
        )
        self._assert_http_error(
            403, self._call_rows, self.lead1_user, employee_id=self.exec3.id
        )

        # Selected call details, notes, and follow-ups follow the same branch.
        detail = get_call_log_details(
            call_id=str(incoming_e3.id),
            response=Response(),
            db=self.db,
            current_user=self.mgr1_user,
        )
        self.assertEqual(detail.id, incoming_e3.id)
        self.assertEqual(detail.call_direction, "INBOUND")
        self._assert_http_error(
            403,
            get_call_log_details,
            call_id=str(incoming_e3.id),
            response=Response(),
            db=self.db,
            current_user=self.lead1_user,
        )

        note_e1 = self._call_note("e1", self.calls["e1"], self.exec1)
        note_e3 = self._call_note("e3", self.calls["e3"], self.exec3)
        note_in_e3 = self._call_note("e3_in", incoming_e3, self.exec3)
        e3_followup = self._followup(
            "e3_call", self.leads["e3"], self.exec3, self.exec3
        )
        e3_followup.call_id = self.calls["e3"].id
        self.followups["e1"].call_id = self.calls["e1"].id
        self.db.commit()

        self.assertEqual(
            {row.id for row in list_call_notes(
                call_id=self.calls["e3"].id, db=self.db, current_user=self.mgr1_user
            ).items},
            {note_e3.id},
        )
        self.assertEqual(
            {row.id for row in list_call_notes(
                call_id=incoming_e3.id, db=self.db, current_user=self.mgr1_user
            ).items},
            {note_in_e3.id},
        )
        self.assertEqual(
            {row.id for row in list_call_notes(
                call_id=self.calls["e1"].id, db=self.db, current_user=self.lead1_user
            ).items},
            {note_e1.id},
        )
        self._assert_http_error(
            403,
            list_call_notes,
            call_id=self.calls["e3"].id,
            db=self.db,
            current_user=self.lead1_user,
        )
        self._assert_http_error(
            403,
            list_call_notes,
            call_id=self.calls["e4"].id,
            db=self.db,
            current_user=self.mgr1_user,
        )

        self.assertEqual(
            self._ids(self._followups(self.mgr1_user, call_id=self.calls["e3"].id)),
            {e3_followup.id},
        )
        self.assertEqual(
            self._followups(self.lead1_user, call_id=self.calls["e3"].id),
            [],
        )
        self.assertEqual(
            self._ids(self._followups(self.lead1_user, call_id=self.calls["e1"].id)),
            {self.followups["e1"].id},
        )

    def test_http_login_cookie_scopes_call_logs_for_sales_manager_and_lead(self):
        """Exercise the real login cookie + HTTP endpoints used by Call Logs.

        The UI reads the employee dropdown from GET /employees and calls from
        GET /ivr/calls. Verify those routes through the real auth router so the
        JWT cookie, build_user_out payload and hierarchy scope are all covered.
        """
        incoming_e3 = self._call(
            "e3_http_in",
            self.exec3,
            self.leads["e3"],
            status="ANSWERED",
            direction="INBOUND",
        )
        e3_followup = self._followup(
            "e3_http_call", self.leads["e3"], self.exec3, self.exec3
        )
        e3_followup.call_id = self.calls["e3"].id
        note_e3 = self._call_note("e3_http", self.calls["e3"], self.exec3)
        password = "SalesHierarchy!2026#Test"
        self.mgr1_user.hashed_password = hash_password(password)
        self.lead1_user.hashed_password = hash_password(password)
        self.db.commit()

        app = FastAPI()
        app.include_router(auth_router.router, prefix="/api")
        app.include_router(employees_router.router, prefix="/api")
        app.include_router(ivr_router.router, prefix="/api")
        app.include_router(call_notes_router.router, prefix="/api")
        app.include_router(followups_router.router, prefix="/api")

        def override_get_db():
            yield self.db

        app.dependency_overrides[get_db] = override_get_db

        with TestClient(app) as client:
            mgr_login = client.post(
                "/api/auth/login",
                json={"username": self.mgr1_user.username, "password": password},
            )
            self.assertEqual(mgr_login.status_code, 200, mgr_login.text)
            cookie = mgr_login.headers.get("set-cookie", "")
            self.assertIn("crm_token=", cookie)
            self.assertIn("HttpOnly", cookie)
            mgr_payload = mgr_login.json()["user"]
            self.assertEqual(mgr_payload["role"], "SALES_MANAGER")
            self.assertEqual(mgr_payload["employee_id"], self.mgr1.id)
            self.assertEqual(mgr_payload["department"], "SALES")
            self.assertEqual(mgr_payload["permissions"]["calls"]["view_scope"], "team")

            employees_res = client.get("/api/employees/?status_filter=ACTIVE")
            self.assertEqual(employees_res.status_code, 200, employees_res.text)
            self.assertEqual(
                {emp["id"] for emp in employees_res.json()},
                self.mgr1_ids,
            )

            calls_res = client.get("/api/ivr/calls")
            self.assertEqual(calls_res.status_code, 200, calls_res.text)
            self.assertEqual(
                {row["id"] for row in calls_res.json()["items"]},
                {
                    self.calls["e1"].id,
                    self.calls["e2"].id,
                    self.calls["e3"].id,
                    incoming_e3.id,
                    self.calls["unassigned"].id,
                },
            )

            selected_res = client.get(
                "/api/ivr/calls", params={"employee_id": self.exec3.id}
            )
            self.assertEqual(selected_res.status_code, 200, selected_res.text)
            self.assertEqual(
                {row["id"] for row in selected_res.json()["items"]},
                {self.calls["e3"].id, incoming_e3.id},
            )
            cross_branch = client.get(
                "/api/ivr/calls", params={"employee_id": self.exec4.id}
            )
            self.assertEqual(cross_branch.status_code, 403, cross_branch.text)

            notes_res = client.get(f"/api/call-notes/call/{self.calls['e3'].id}")
            self.assertEqual(notes_res.status_code, 200, notes_res.text)
            self.assertEqual(
                {row["id"] for row in notes_res.json()["items"]},
                {note_e3.id},
            )
            followups_res = client.get(
                "/api/followups/", params={"call_id": self.calls["e3"].id}
            )
            self.assertEqual(followups_res.status_code, 200, followups_res.text)
            self.assertEqual(
                {row["id"] for row in followups_res.json()},
                {e3_followup.id},
            )

            client.post("/api/auth/logout")
            lead_login = client.post(
                "/api/auth/login",
                json={"username": self.lead1_user.username, "password": password},
            )
            self.assertEqual(lead_login.status_code, 200, lead_login.text)
            lead_payload = lead_login.json()["user"]
            self.assertEqual(lead_payload["role"], "SALES_LEAD")
            self.assertEqual(lead_payload["employee_id"], self.lead1.id)
            self.assertEqual(lead_payload["permissions"]["calls"]["view_scope"], "team")

            lead_employees = client.get("/api/employees/?status_filter=ACTIVE")
            self.assertEqual(lead_employees.status_code, 200, lead_employees.text)
            self.assertEqual(
                {emp["id"] for emp in lead_employees.json()},
                self.lead1_ids,
            )

            lead_calls = client.get("/api/ivr/calls")
            self.assertEqual(lead_calls.status_code, 200, lead_calls.text)
            self.assertEqual(
                {row["id"] for row in lead_calls.json()["items"]},
                {
                    self.calls["e1"].id,
                    self.calls["e2"].id,
                    self.calls["unassigned"].id,
                },
            )
            lead_selected = client.get(
                "/api/ivr/calls", params={"employee_id": self.exec1.id}
            )
            self.assertEqual(lead_selected.status_code, 200, lead_selected.text)
            self.assertEqual(
                {row["id"] for row in lead_selected.json()["items"]},
                {self.calls["e1"].id},
            )
            lead_cross = client.get(
                "/api/ivr/calls", params={"employee_id": self.exec3.id}
            )
            self.assertEqual(lead_cross.status_code, 403, lead_cross.text)
            lead_cross_note = client.get(
                f"/api/call-notes/call/{self.calls['e3'].id}"
            )
            self.assertEqual(lead_cross_note.status_code, 403, lead_cross_note.text)

    # ------------------------------------------------------------------
    # Activities + Customers + Follow-ups
    # ------------------------------------------------------------------
    def test_activities_customers_and_followups_follow_hierarchy(self):
        act_ids = {key: row.id for key, row in self.activities.items()}
        cust_ids = {key: row.id for key, row in self.customers.items()}
        fup_ids = {key: row.id for key, row in self.followups.items()}

        # Activities: strict for Lead/Exec, manager keeps unassigned Sales lead,
        # Support/BD activities never leak into Sales.
        self.assertEqual(
            self._ids(self._activities(self.mgr1_user)),
            {act_ids[k] for k in ("e1", "e2", "lead1", "e3", "unassigned")},
        )
        self.assertEqual(
            self._ids(self._activities(self.mgr2_user)),
            {act_ids["e4"], act_ids["unassigned"]},
        )
        self.assertEqual(
            self._ids(self._activities(self.lead1_user)),
            {act_ids["e1"], act_ids["e2"], act_ids["lead1"]},
        )
        self.assertEqual(
            self._ids(self._activities(self.exec1_user)),
            {act_ids["e1"]},
        )
        self.assertEqual(
            self._ids(self._activities(self.admin_user)),
            {
                act_ids[k]
                for k in ("e1", "e2", "lead1", "e3", "e4", "unassigned", "support")
            },
        )
        self.assertNotIn(act_ids["bd"], self._ids(self._activities(self.admin_user)))

        # Customers follow the same branch-derived lead visibility.
        self.assertEqual(
            self._ids(self._customers(self.mgr1_user)),
            {cust_ids[k] for k in ("unattached", "e1", "e2", "e3", "unassigned")},
        )
        self.assertEqual(
            self._ids(self._customers(self.mgr2_user)),
            {cust_ids[k] for k in ("unattached", "e4", "unassigned")},
        )
        self.assertEqual(
            self._ids(self._customers(self.lead1_user)),
            {cust_ids[k] for k in ("unattached", "e1", "e2")},
        )
        self.assertEqual(
            self._ids(self._customers(self.exec1_user)),
            {cust_ids[k] for k in ("unattached", "e1")},
        )
        self.assertEqual(
            self._ids(self._customers(self.admin_user)),
            {
                cust_ids[k]
                for k in ("unattached", "e1", "e2", "e3", "e4", "unassigned", "support")
            },
        )

        # Direct customer access blocks cross-branch and BD records.
        self.assertEqual(
            get_customer(
                customer_id=cust_ids["e1"],
                db=self.db,
                current_user=self.exec1_user,
            )["id"],
            cust_ids["e1"],
        )
        self.assertEqual(
            get_customer(
                customer_id=cust_ids["unassigned"],
                db=self.db,
                current_user=self.mgr1_user,
            )["id"],
            cust_ids["unassigned"],
        )
        for user, key in (
            (self.exec1_user, "e2"),
            (self.lead1_user, "e3"),
            (self.lead1_user, "unassigned"),
            (self.mgr1_user, "e4"),
            (self.mgr2_user, "e1"),
            (self.admin_user, "bd"),
        ):
            with self.subTest(customer=key, user=user.username):
                self._assert_http_error(
                    403,
                    get_customer,
                    customer_id=cust_ids[key],
                    db=self.db,
                    current_user=user,
                )

        # Follow-ups follow the authorized employee IDs and department ownership.
        self.assertEqual(
            self._ids(self._followups(self.mgr1_user)),
            {fup_ids[k] for k in ("e1", "e2", "lead1", "e3", "mgr1_unassigned")},
        )
        self.assertEqual(self._ids(self._followups(self.mgr2_user)), {fup_ids["e4"]})
        self.assertEqual(
            self._ids(self._followups(self.lead1_user)),
            {fup_ids["e1"], fup_ids["e2"], fup_ids["lead1"]},
        )
        self.assertEqual(self._ids(self._followups(self.exec1_user)), {fup_ids["e1"]})
        self.assertEqual(
            self._ids(self._followups(self.admin_user)),
            {
                fup_ids[k]
                for k in (
                    "e1", "e2", "lead1", "e3", "e4", "mgr1_unassigned", "support",
                )
            },
        )
        self.assertNotIn(fup_ids["bd"], self._ids(self._followups(self.admin_user)))

        # Direct follow-up lookup returns 403 for another branch's existing row.
        visible = get_visible_followup(fup_ids["e1"], self.db, self.lead1_user)
        self.assertEqual(visible.id, fup_ids["e1"])
        visible_mgr = get_visible_followup(
            fup_ids["mgr1_unassigned"], self.db, self.mgr1_user
        )
        self.assertEqual(visible_mgr.id, fup_ids["mgr1_unassigned"])
        for user, key in (
            (self.lead1_user, "e3"),
            (self.mgr1_user, "e4"),
            (self.exec1_user, "e2"),
            (self.lead1_user, "support"),
            (self.admin_user, "bd"),
        ):
            with self.subTest(followup=key, user=user.username):
                self._assert_http_error(
                    403,
                    get_visible_followup,
                    fup_ids[key],
                    self.db,
                    user,
                )


if __name__ == "__main__":
    unittest.main()
