"""Lead-assignment popup notification coverage.

Only the employee who receives a manual Sales assignment gets a popup. The
notification row is created in the same transaction as the assignment, carries
an immutable lead snapshot, and is delivered once through an atomic claim.
Reassignment retires the previous owner's undelivered popup and notifies only
the new owner. Bulk assignment produces one event per lead.

Isolated in-memory SQLite only. No live CRM record is read or written.

Run from the repository root:
    backend\\venv\\Scripts\\python.exe -m unittest backend.tests.test_lead_assignment_notifications -v
"""

import os
import sys
import unittest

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
from models.notification import Notification
from models.user import User
from routers.leads import assign_lead, bulk_assign_leads
from schemas.lead import LeadAssignRequest, LeadBulkAssignRequest
from services.auth import get_current_user
from services.lead_assignment_notification_service import (
    LEAD_ASSIGNMENT_ENTITY_TYPE,
    LEAD_ASSIGNMENT_NOTIFICATION_TYPE,
    LEAD_ASSIGNMENT_TITLE,
    claim_lead_assignment_popup_by_id,
    claim_next_lead_assignment_popup,
    create_lead_assignment_notification,
)


class LeadAssignmentNotificationTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        Session = sessionmaker(
            bind=self.engine, autoflush=False, autocommit=False
        )
        self.db = Session()
        self._phone_counter = 9555500000

        self.admin_user, self.admin_emp = self._make_person(
            "notify_admin", "ADMIN", "ADMINISTRATION"
        )
        self.manager_user, self.manager_emp = self._make_person(
            "notify_sales_manager", "SALES_MANAGER", "SALES"
        )
        self.exec_a_user, self.exec_a_emp = self._make_person(
            "notify_sales_exec_a",
            "SALES_EXECUTIVE",
            "SALES",
            manager_emp=self.manager_emp,
        )
        self.exec_b_user, self.exec_b_emp = self._make_person(
            "notify_sales_exec_b",
            "SALES_EXECUTIVE",
            "SALES",
            manager_emp=self.manager_emp,
        )

    def tearDown(self):
        fastapi_app.dependency_overrides.pop(get_db, None)
        fastapi_app.dependency_overrides.pop(get_current_user, None)
        self.db.close()
        Base.metadata.drop_all(bind=self.engine)
        self.engine.dispose()

    # ------------------------------------------------------------------
    # Fixtures / helpers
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
        *,
        name="Assignment Lead",
        company="Acme Industries",
        source="META",
        assigned_to=None,
    ):
        lead = Lead(
            name=name,
            phone=self._next_phone(),
            company=company,
            source=source,
            status="NEW LEAD",
            assigned_to=assigned_to,
        )
        self.db.add(lead)
        self.db.commit()
        self.db.refresh(lead)
        return lead

    def _assign(self, user, lead, target_emp):
        return assign_lead(
            lead_id=lead.id,
            assign_req=LeadAssignRequest(assigned_to=target_emp.id),
            db=self.db,
            current_user=user,
        )

    def _bulk_assign(self, user, lead_ids, target_emp):
        return bulk_assign_leads(
            assign_req=LeadBulkAssignRequest(
                lead_ids=lead_ids,
                assigned_to=target_emp.id,
            ),
            db=self.db,
            current_user=user,
        )

    def _notifications(self, user):
        return (
            self.db.query(Notification)
            .filter(
                Notification.user_id == user.id,
                Notification.notification_type
                == LEAD_ASSIGNMENT_NOTIFICATION_TYPE,
            )
            .order_by(Notification.id.asc())
            .all()
        )

    def _latest_assignment(self, lead_id):
        return (
            self.db.query(LeadAssignment)
            .filter(LeadAssignment.lead_id == lead_id)
            .order_by(LeadAssignment.id.desc())
            .first()
        )

    def _client(self, user):
        fastapi_app.dependency_overrides[get_db] = lambda: self.db
        fastapi_app.dependency_overrides[get_current_user] = lambda: user
        return TestClient(fastapi_app)

    # ------------------------------------------------------------------
    # Creation and targeting
    # ------------------------------------------------------------------
    def test_admin_assignment_creates_snapshot_popup_for_target_only(self):
        lead = self._make_lead(
            name="Priya Sharma", company="Sharma Traders", source="META"
        )

        self._assign(self.admin_user, lead, self.exec_a_emp)

        notifications = self._notifications(self.exec_a_user)
        self.assertEqual(len(notifications), 1)
        notification = notifications[0]
        assignment = self._latest_assignment(lead.id)

        self.assertEqual(notification.title, LEAD_ASSIGNMENT_TITLE)
        self.assertEqual(
            notification.notification_type, LEAD_ASSIGNMENT_NOTIFICATION_TYPE
        )
        self.assertEqual(
            notification.entity_type, LEAD_ASSIGNMENT_ENTITY_TYPE
        )
        self.assertEqual(notification.entity_id, assignment.id)
        self.assertEqual(
            notification.link_url, f"/leads?openLeadId={lead.id}"
        )
        self.assertFalse(notification.is_read)
        self.assertIsNone(notification.popup_delivered_at)

        event = notification.event_data
        self.assertEqual(event["lead_id"], lead.id)
        self.assertEqual(event["lead_name"], "Priya Sharma")
        self.assertEqual(event["company_name"], "Sharma Traders")
        self.assertEqual(event["phone_number"], lead.phone)
        self.assertEqual(event["lead_source"], "Meta")
        self.assertEqual(event["assigned_by"], self.admin_emp.name)
        self.assertEqual(event["assignment_id"], assignment.id)
        self.assertFalse(event["is_bulk"])
        self.assertRegex(event["assigned_at"], r"^\d{4}-\d{2}-\d{2}T.*Z$")
        self.assertIn("Priya Sharma", notification.message)
        self.assertIn(self.admin_emp.name, notification.message)

        # Managers and the assigning admin are never copied on somebody
        # else's assignment.
        self.assertEqual(self._notifications(self.manager_user), [])
        self.assertEqual(self._notifications(self.admin_user), [])

    def test_manager_assignment_creates_popup_for_team_member(self):
        lead = self._make_lead()

        self._assign(self.manager_user, lead, self.exec_a_emp)

        notifications = self._notifications(self.exec_a_user)
        self.assertEqual(len(notifications), 1)
        self.assertEqual(
            notifications[0].event_data["assigned_by"], self.manager_emp.name
        )
        self.assertEqual(self._notifications(self.manager_user), [])

    def test_reassignment_notifies_only_new_assignee_and_retires_old_popup(self):
        lead = self._make_lead(name="Reassigned Lead")

        self._assign(self.admin_user, lead, self.exec_a_emp)
        old_notification = self._notifications(self.exec_a_user)[0]

        self._assign(self.admin_user, lead, self.exec_b_emp)

        # The old owner keeps the notification in the centre but its popup is
        # retired and cannot be claimed after the lead moved away.
        self.db.refresh(old_notification)
        self.assertIsNotNone(old_notification.popup_delivered_at)
        self.assertIsNone(claim_next_lead_assignment_popup(
            self.db, self.exec_a_user.id
        ))

        new_notifications = self._notifications(self.exec_b_user)
        self.assertEqual(len(new_notifications), 1)
        popup = claim_next_lead_assignment_popup(
            self.db, self.exec_b_user.id
        )
        self.assertIsNotNone(popup)
        self.assertEqual(popup["lead_id"], lead.id)
        self.assertEqual(popup["lead_name"], "Reassigned Lead")
        self.assertFalse(new_notifications[0].is_read)

    def test_bulk_assignment_creates_one_popup_per_lead_for_target(self):
        first = self._make_lead(name="Bulk One")
        second = self._make_lead(name="Bulk Two")
        third = self._make_lead(
            name="Bulk Three", assigned_to=self.exec_b_emp.id
        )

        self._bulk_assign(
            self.admin_user, [first.id, second.id, third.id], self.exec_a_emp
        )

        notifications = self._notifications(self.exec_a_user)
        self.assertEqual(len(notifications), 3)
        self.assertEqual(
            {n.event_data["lead_id"] for n in notifications},
            {first.id, second.id, third.id},
        )
        self.assertTrue(all(n.event_data["is_bulk"] for n in notifications))
        self.assertEqual(
            {n.event_data["assigned_by"] for n in notifications},
            {self.admin_emp.name},
        )
        self.assertEqual(self._notifications(self.exec_b_user), [])

        seen = []
        while True:
            popup = claim_next_lead_assignment_popup(
                self.db, self.exec_a_user.id
            )
            if popup is None:
                break
            seen.append(popup["lead_id"])
        self.assertEqual(seen, [first.id, second.id, third.id])

    def test_assigning_same_owner_does_not_repeat_popup(self):
        lead = self._make_lead()

        self._assign(self.admin_user, lead, self.exec_a_emp)
        self._assign(self.admin_user, lead, self.exec_a_emp)

        notifications = self._notifications(self.exec_a_user)
        self.assertEqual(len(notifications), 1)
        self.assertEqual(
            self.db.query(LeadAssignment)
            .filter(LeadAssignment.lead_id == lead.id)
            .count(),
            2,
        )

    def test_employee_without_login_is_assigned_but_gets_no_popup(self):
        no_login_emp = Employee(
            user_id=None,
            department="SALES",
            name="No Login Employee",
            email="no_login_employee@example.test",
            phone="9800000001",
            username="no_login_employee",
            role="SALES_EXECUTIVE",
            status="ACTIVE",
        )
        self.db.add(no_login_emp)
        self.db.commit()
        self.db.refresh(no_login_emp)

        lead = self._make_lead()
        self._assign(self.admin_user, lead, no_login_emp)

        self.db.refresh(lead)
        self.assertEqual(lead.assigned_to, no_login_emp.id)
        self.assertEqual(
            self.db.query(Notification)
            .filter(
                Notification.notification_type
                == LEAD_ASSIGNMENT_NOTIFICATION_TYPE
            )
            .count(),
            0,
        )

    def test_notification_creation_is_duplicate_safe_for_same_assignment(self):
        lead = self._make_lead()
        assignment = LeadAssignment(
            lead_id=lead.id,
            assigned_to=self.exec_a_emp.id,
            assigned_by=self.admin_emp.id,
            assignment_method="MANUAL",
        )
        self.db.add(assignment)
        self.db.commit()
        self.db.refresh(assignment)

        first = create_lead_assignment_notification(
            self.db,
            lead=lead,
            assignment=assignment,
            assigner_name=self.admin_emp.name,
        )
        self.assertIsNotNone(first)
        self.db.commit()

        second = create_lead_assignment_notification(
            self.db,
            lead=lead,
            assignment=assignment,
            assigner_name=self.admin_emp.name,
        )
        self.assertIsNone(second)
        self.assertEqual(len(self._notifications(self.exec_a_user)), 1)

    # ------------------------------------------------------------------
    # One-time claim and unread state
    # ------------------------------------------------------------------
    def test_claim_next_is_one_time_and_keeps_notification_unread(self):
        lead = self._make_lead(name="Offline Lead")
        self._assign(self.admin_user, lead, self.exec_a_emp)

        first = claim_next_lead_assignment_popup(
            self.db, self.exec_a_user.id
        )
        self.assertIsNotNone(first)
        self.assertEqual(first["lead_id"], lead.id)
        self.assertEqual(first["title"], LEAD_ASSIGNMENT_TITLE)
        self.assertTrue(first["link_url"].endswith(f"openLeadId={lead.id}"))

        notification = self._notifications(self.exec_a_user)[0]
        self.db.refresh(notification)
        self.assertIsNotNone(notification.popup_delivered_at)
        self.assertFalse(notification.is_read)

        self.assertIsNone(
            claim_next_lead_assignment_popup(self.db, self.exec_a_user.id)
        )

    def test_claim_by_id_rejects_another_user_and_double_claim(self):
        lead = self._make_lead()
        self._assign(self.admin_user, lead, self.exec_a_emp)
        notification = self._notifications(self.exec_a_user)[0]

        self.assertIsNone(
            claim_lead_assignment_popup_by_id(
                self.db,
                user_id=self.exec_b_user.id,
                notification_id=notification.id,
            )
        )

        claimed = claim_lead_assignment_popup_by_id(
            self.db,
            user_id=self.exec_a_user.id,
            notification_id=notification.id,
        )
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["notification_id"], notification.id)
        self.assertIsNone(
            claim_lead_assignment_popup_by_id(
                self.db,
                user_id=self.exec_a_user.id,
                notification_id=notification.id,
            )
        )

    # ------------------------------------------------------------------
    # HTTP contract
    # ------------------------------------------------------------------
    def test_claim_endpoints_return_popup_then_null_and_keep_unread_count(self):
        lead = self._make_lead(name="HTTP Popup Lead")
        self._assign(self.admin_user, lead, self.exec_a_emp)
        client = self._client(self.exec_a_user)

        response = client.post("/api/notifications/lead-assignment/claim-next")
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertIsNotNone(payload)
        self.assertEqual(payload["lead_id"], lead.id)
        self.assertEqual(payload["lead_name"], "HTTP Popup Lead")
        self.assertEqual(payload["notification_id"], self._notifications(
            self.exec_a_user
        )[0].id)

        second = client.post("/api/notifications/lead-assignment/claim-next")
        self.assertEqual(second.status_code, 200, second.text)
        self.assertIsNone(second.json())

        unread = client.get("/api/notifications/unread-count")
        self.assertEqual(unread.status_code, 200, unread.text)
        self.assertEqual(unread.json()["unread_count"], 1)

        # A different employee cannot claim the already-delivered row by id.
        other_client = self._client(self.exec_b_user)
        other = other_client.post(
            f"/api/notifications/lead-assignment/{payload['notification_id']}/claim"
        )
        self.assertEqual(other.status_code, 200, other.text)
        self.assertIsNone(other.json())


if __name__ == "__main__":
    unittest.main()
