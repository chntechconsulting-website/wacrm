"""Isolated regression tests for call notes and call interaction indicators.

These tests never connect to MySQL. They build an in-memory SQLite database,
override the API dependencies, and exercise the real router/service code so
that note authorization, edit history, lead linkage, and the call-log
indicators stay locked to the call-log permission model.
"""

import os
import sys
import unittest
from datetime import date, datetime, timedelta

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models  # noqa: F401 - registers every model on Base.metadata
from database import Base, get_db
from models.call_log import CallLog
from models.call_note import CallNote
from models.employee import Employee
from models.followup import Followup
from models.lead import Lead
from models.user import User
from routers import call_notes as call_notes_module
from services.auth import get_current_user
from services.call_interaction_service import (
    can_edit_call_note,
    indicator_for,
    load_call_interaction_indicators,
)


class CallNotesInteractionTests(unittest.TestCase):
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

        (
            self.admin_user,
            self.admin_emp,
        ) = self._make_person("note_admin", "ADMIN", "ADMINISTRATION")
        (
            self.sales_manager_user,
            self.sales_manager,
        ) = self._make_person("note_sales_manager", "SALES_MANAGER", "SALES")
        (
            self.sales_exec_a_user,
            self.sales_exec_a,
        ) = self._make_person(
            "note_sales_exec_a",
            "SALES_EXECUTIVE",
            "SALES",
            manager_emp=self.sales_manager,
        )
        (
            self.sales_exec_b_user,
            self.sales_exec_b,
        ) = self._make_person(
            "note_sales_exec_b",
            "SALES_EXECUTIVE",
            "SALES",
            manager_emp=self.sales_manager,
        )
        (
            self.other_manager_user,
            self.other_manager,
        ) = self._make_person("note_other_manager", "SALES_MANAGER", "SALES")
        (
            self.support_exec_user,
            self.support_exec,
        ) = self._make_person("note_support_exec", "SUPPORT_EXECUTIVE", "SUPPORT")

        self.lead = Lead(
            name="Call Note Lead",
            phone="9876500001",
            status="NEW",
            assigned_to=self.sales_exec_a.id,
        )
        self.db.add(self.lead)
        self.db.commit()
        self.db.refresh(self.lead)

        self.call_a = self._make_call(
            lead_id=self.lead.id,
            employee_id=self.sales_exec_a.id,
            provider_call_id="note-call-a",
            direction="OUTBOUND",
            started_at=datetime(2026, 11, 10, 10, 15, 0),
        )
        self.call_b = self._make_call(
            lead_id=self.lead.id,
            employee_id=self.sales_exec_a.id,
            provider_call_id="note-call-b",
            direction="INBOUND",
            started_at=datetime(2026, 11, 11, 15, 30, 0),
        )

        def override_db():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        self.app = FastAPI()
        self.app.include_router(call_notes_module.router, prefix="/api")
        self.app.dependency_overrides[get_db] = override_db
        self.app.dependency_overrides[get_current_user] = lambda: self.admin_user
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close()
        self.app.dependency_overrides.clear()
        self.db.close()
        Base.metadata.drop_all(bind=self.engine)
        self.engine.dispose()

    # ------------------------------------------------------------------
    # Fixtures / helpers
    # ------------------------------------------------------------------
    def _make_person(self, username, role, department, manager_emp=None):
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
            name=username.replace("_", " ").title(),
            email=f"{username}@example.test",
            username=username,
            role=role,
            status="ACTIVE",
        )
        self.db.add(employee)
        self.db.commit()
        self.db.refresh(employee)
        return user, employee

    def _make_call(
        self,
        lead_id=None,
        employee_id=None,
        provider_call_id="note-call",
        direction="OUTBOUND",
        started_at=None,
    ):
        call = CallLog(
            lead_id=lead_id,
            employee_id=employee_id,
            provider="TEST",
            provider_call_id=provider_call_id,
            from_number="9876500001",
            to_number="9000000000",
            call_status="COMPLETED",
            call_direction=direction,
            duration_seconds=60,
            started_at=started_at or datetime(2026, 11, 10, 10, 0, 0),
        )
        self.db.add(call)
        self.db.commit()
        self.db.refresh(call)
        return call

    def _as(self, user):
        self.app.dependency_overrides[get_current_user] = lambda: user

    def _create_note(self, call_id, note, user=None):
        if user is not None:
            self._as(user)
        response = self.client.post(
            f"/api/call-notes/call/{call_id}", json={"note": note}
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    # ------------------------------------------------------------------
    # Create / list
    # ------------------------------------------------------------------
    def test_create_note_autofills_call_and_lead_context(self):
        self._as(self.sales_exec_a_user)
        response = self.client.post(
            f"/api/call-notes/call/{self.call_a.id}",
            json={"note": "  Discussed biometric rollout.\nNext step: send quote.  "},
        )
        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()

        self.assertEqual(body["call_id"], self.call_a.id)
        self.assertEqual(body["lead_id"], self.lead.id)
        self.assertEqual(body["lead_name"], self.lead.name)
        self.assertEqual(body["lead_phone"], self.lead.phone)
        self.assertEqual(body["call_direction"], "OUTBOUND")
        self.assertIsNotNone(body["call_date"])
        self.assertEqual(body["created_by"], self.sales_exec_a.id)
        self.assertTrue(body["created_by_name"])
        # Validation strips surrounding whitespace but keeps newlines.
        self.assertEqual(
            body["note"],
            "Discussed biometric rollout.\nNext step: send quote.",
        )
        self.assertEqual(body["edit_count"], 0)
        self.assertTrue(body["can_edit"])

        listing = self.client.get(f"/api/call-notes/call/{self.call_a.id}")
        self.assertEqual(listing.status_code, 200, listing.text)
        payload = listing.json()
        self.assertEqual(payload["call_id"], self.call_a.id)
        self.assertEqual(payload["lead_id"], self.lead.id)
        self.assertEqual(payload["lead_name"], self.lead.name)
        self.assertEqual(payload["lead_phone"], self.lead.phone)
        self.assertEqual(payload["call_direction"], "OUTBOUND")
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["items"][0]["note"], body["note"])

    def test_blank_note_is_rejected(self):
        self._as(self.sales_exec_a_user)
        response = self.client.post(
            f"/api/call-notes/call/{self.call_a.id}", json={"note": "   \n  "}
        )
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.db.query(CallNote).count(), 0)

    def test_multiple_notes_are_additive_and_listed_newest_first(self):
        first = self._create_note(self.call_a.id, "First observation")
        second = self._create_note(self.call_a.id, "Second observation")

        listing = self.client.get(f"/api/call-notes/call/{self.call_a.id}").json()
        self.assertEqual(listing["total"], 2)
        self.assertEqual(
            [item["id"] for item in listing["items"]],
            [second["id"], first["id"]],
        )

    def test_note_on_unlinked_call_has_no_lead(self):
        direct_call = self._make_call(
            lead_id=None,
            employee_id=self.sales_exec_a.id,
            provider_call_id="note-call-direct",
        )
        note = self._create_note(direct_call.id, "Number verified; no CRM lead.")
        self.assertIsNone(note["lead_id"])
        self.assertIsNone(note["lead_name"])

    # ------------------------------------------------------------------
    # Edit + history
    # ------------------------------------------------------------------
    def test_edit_appends_history_and_preserves_previous_text(self):
        note = self._create_note(self.call_a.id, "Original note")

        response = self.client.put(
            f"/api/call-notes/{note['id']}", json={"note": "Edited note"}
        )
        self.assertEqual(response.status_code, 200, response.text)
        edited = response.json()
        self.assertEqual(edited["note"], "Edited note")
        self.assertEqual(edited["edit_count"], 1)
        self.assertEqual(edited["last_edited_by"], self.admin_emp.id)

        history = self.client.get(
            f"/api/call-notes/{note['id']}/history"
        ).json()
        self.assertEqual([row["action"] for row in history], ["CREATED", "UPDATED"])
        self.assertIsNone(history[0]["previous_note"])
        self.assertEqual(history[0]["new_note"], "Original note")
        self.assertEqual(history[1]["previous_note"], "Original note")
        self.assertEqual(history[1]["new_note"], "Edited note")
        self.assertEqual(history[1]["call_id"], self.call_a.id)
        self.assertEqual(history[1]["lead_id"], self.lead.id)
        self.assertTrue(history[1]["edited_by_name"])

    def test_noop_edit_does_not_create_history_row(self):
        note = self._create_note(self.call_a.id, "Same text")

        response = self.client.put(
            f"/api/call-notes/{note['id']}", json={"note": "  Same text  "}
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["edit_count"], 0)

        history = self.client.get(
            f"/api/call-notes/{note['id']}/history"
        ).json()
        self.assertEqual([row["action"] for row in history], ["CREATED"])

    def test_missing_note_returns_404_for_update_and_history(self):
        update = self.client.put("/api/call-notes/999999", json={"note": "x"})
        self.assertEqual(update.status_code, 404, update.text)
        history = self.client.get("/api/call-notes/999999/history")
        self.assertEqual(history.status_code, 404, history.text)

    # ------------------------------------------------------------------
    # Edit permissions
    # ------------------------------------------------------------------
    def test_author_manager_and_admin_can_edit_but_colleague_cannot(self):
        note = self._create_note(
            self.call_a.id, "Created by exec A", user=self.sales_exec_a_user
        )

        # Different executive cannot even see the call/note.
        self._as(self.sales_exec_b_user)
        denied = self.client.put(
            f"/api/call-notes/{note['id']}", json={"note": "Hijacked"}
        )
        self.assertEqual(denied.status_code, 403, denied.text)
        denied_history = self.client.get(
            f"/api/call-notes/{note['id']}/history"
        )
        self.assertEqual(denied_history.status_code, 403, denied_history.text)

        # Direct service check: same-team colleague cannot rewrite the note
        # even if they somehow can read the call.
        stored = self.db.query(CallNote).filter(CallNote.id == note["id"]).one()
        self.assertTrue(
            can_edit_call_note(stored, self.sales_exec_a_user, self.db)
        )
        self.assertFalse(
            can_edit_call_note(stored, self.sales_exec_b_user, self.db)
        )

        # The author's manager may edit within their team scope.
        self._as(self.sales_manager_user)
        manager_edit = self.client.put(
            f"/api/call-notes/{note['id']}", json={"note": "Manager revision"}
        )
        self.assertEqual(manager_edit.status_code, 200, manager_edit.text)
        self.assertEqual(manager_edit.json()["edit_count"], 1)

        # A manager from another team is out of scope.
        self.assertFalse(
            can_edit_call_note(stored, self.other_manager_user, self.db)
        )

        # Admin has company-wide edit authority.
        self._as(self.admin_user)
        admin_edit = self.client.put(
            f"/api/call-notes/{note['id']}", json={"note": "Admin revision"}
        )
        self.assertEqual(admin_edit.status_code, 200, admin_edit.text)
        self.assertEqual(admin_edit.json()["edit_count"], 2)

        history = self.client.get(
            f"/api/call-notes/{note['id']}/history"
        ).json()
        self.assertEqual(
            [row["action"] for row in history],
            ["CREATED", "UPDATED", "UPDATED"],
        )
        self.assertEqual(history[-1]["new_note"], "Admin revision")

    def test_support_executive_cannot_access_sales_call_notes(self):
        self._as(self.support_exec_user)
        response = self.client.get(f"/api/call-notes/call/{self.call_a.id}")
        self.assertEqual(response.status_code, 403, response.text)
        create = self.client.post(
            f"/api/call-notes/call/{self.call_a.id}", json={"note": "Nope"}
        )
        self.assertEqual(create.status_code, 403, create.text)

    # ------------------------------------------------------------------
    # Lead note history scoping
    # ------------------------------------------------------------------
    def test_lead_notes_include_every_call_and_are_scoped_to_assignee(self):
        first = self._create_note(self.call_a.id, "Note on call A")
        second = self._create_note(self.call_b.id, "Note on call B")

        self._as(self.sales_exec_a_user)
        response = self.client.get(f"/api/call-notes/lead/{self.lead.id}")
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["lead_id"], self.lead.id)
        self.assertEqual(payload["total"], 2)
        self.assertEqual(
            {item["id"] for item in payload["items"]},
            {first["id"], second["id"]},
        )
        for item in payload["items"]:
            self.assertEqual(item["lead_id"], self.lead.id)

        # Another executive in the same team has "own" lead scope and cannot
        # list this lead's note history.
        self._as(self.sales_exec_b_user)
        denied = self.client.get(f"/api/call-notes/lead/{self.lead.id}")
        self.assertEqual(denied.status_code, 403, denied.text)

        # Admin retains company-wide visibility.
        self._as(self.admin_user)
        admin_view = self.client.get(f"/api/call-notes/lead/{self.lead.id}")
        self.assertEqual(admin_view.status_code, 200, admin_view.text)
        self.assertEqual(admin_view.json()["total"], 2)

    def test_lead_notes_unknown_lead_returns_404(self):
        response = self.client.get("/api/call-notes/lead/999999")
        self.assertEqual(response.status_code, 404, response.text)

    # ------------------------------------------------------------------
    # Call-log indicators
    # ------------------------------------------------------------------
    def test_batch_indicators_count_notes_and_next_pending_followup(self):
        self._create_note(self.call_a.id, "First call note")
        self._create_note(self.call_a.id, "Latest call note")

        today = date(2026, 11, 12)
        completed = Followup(
            lead_id=self.lead.id,
            call_id=self.call_a.id,
            assigned_to=self.sales_exec_a.id,
            followup_date=today - timedelta(days=1),
            followup_time="09:00 AM",
            notes="Old follow-up",
            priority="LOW",
            followup_type="EMAIL",
            status="Completed",
        )
        next_pending = Followup(
            lead_id=self.lead.id,
            call_id=self.call_a.id,
            assigned_to=self.sales_exec_a.id,
            followup_date=today + timedelta(days=1),
            followup_time="11:30 AM",
            notes="Nearest pending",
            priority="HIGH",
            followup_type="MEETING",
            status="Pending",
        )
        later_pending = Followup(
            lead_id=self.lead.id,
            call_id=self.call_a.id,
            assigned_to=self.sales_exec_a.id,
            followup_date=today + timedelta(days=5),
            followup_time="04:00 PM",
            notes="Later pending",
            priority="MEDIUM",
            followup_type="CALL",
            status="Pending",
        )
        self.db.add_all([completed, next_pending, later_pending])
        self.db.commit()
        self.db.refresh(next_pending)

        indicators = load_call_interaction_indicators(
            self.db, [self.call_a.id, self.call_b.id, None]
        )

        indicator = indicators[self.call_a.id]
        self.assertEqual(indicator["notes_count"], 2)
        self.assertEqual(indicator["latest_note"], "Latest call note")
        self.assertEqual(indicator["latest_note_by"], self.admin_emp.name)
        self.assertIsNotNone(indicator["latest_note_at"])
        self.assertEqual(indicator["followup_count"], 3)
        self.assertEqual(indicator["pending_followup_count"], 2)
        self.assertEqual(indicator["next_followup_id"], next_pending.id)
        self.assertEqual(
            indicator["next_followup_date"], str(next_pending.followup_date)
        )
        self.assertEqual(indicator["next_followup_time"], "11:30 AM")
        self.assertEqual(indicator["next_followup_type"], "MEETING")
        self.assertEqual(indicator["next_followup_priority"], "HIGH")

        # A call with no interactions still resolves to an empty indicator.
        empty = indicator_for(indicators, self.call_b.id)
        self.assertEqual(empty["notes_count"], 0)
        self.assertEqual(empty["followup_count"], 0)
        self.assertIsNone(empty["next_followup_id"])

        # Unknown / missing ids fall back to defaults rather than raising.
        fallback = indicator_for(indicators, 999999)
        self.assertEqual(fallback["notes_count"], 0)
        self.assertIsNone(fallback["latest_note"])

    def test_indicator_load_handles_empty_input(self):
        self.assertEqual(load_call_interaction_indicators(self.db, []), {})
        self.assertEqual(
            load_call_interaction_indicators(self.db, [None, None]), {}
        )
        defaults = indicator_for({}, None)
        self.assertEqual(defaults["pending_followup_count"], 0)


if __name__ == "__main__":
    unittest.main()
