"""Business Development Document Sign isolation tests.

These tests use an in-memory SQLite database and synthetic records only. They
never connect to the live MySQL CRM database and never mutate production data.

Covered guarantees:
  * A BD Executive sees and acts on only the documents assigned to them.
  * A BD Manager sees their BD team's documents, never another BD team's.
  * Sales and Support employees receive 403 from the Document Sign API.
  * An Admin sees every BD document and is the only role that can assign.
  * Documents can only be assigned to a BD employee.
  * Every BD user is rejected (403) by the quotation API, so the Quotation
    module is never reachable from the Business Development department.

Run from the repository root:
    backend\\venv\\Scripts\\python.exe -m unittest backend.tests.test_bd_document_sign -v
"""

import os
import sys
import unittest

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models  # noqa: F401 - registers every model on Base.metadata
from database import Base, get_db
from integrations.waquote.router import _reject_bd_quotation_access
from main import app
from models.business_development import BdAccessGrant
from models.document_sign import (
    DOC_STATUS_PENDING,
    DOC_STATUS_REJECTED,
    DOC_STATUS_SENT,
    DOC_STATUS_SIGNED,
    BdDocumentSign,
)
from models.employee import Employee
from models.user import User
from routers.bd_document_sign import (
    DocumentCreateRequest,
    RejectRequest,
    SignRequest,
    create_document,
    document_summary,
    get_document,
    list_assignable_employees,
    list_documents,
    reject_document,
    require_document_sign_access,
    require_document_sign_manage,
    send_for_signature,
    sign_document,
)
from services.auth import get_current_user
from services.business_development_service import DEPT_BD
from services.permission_service import seed_default_roles_if_needed


class BdDocumentSignTests(unittest.TestCase):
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

        self.admin_user, self.admin_emp = self._make_person(
            "doc_admin", "ADMIN", "ADMINISTRATION", name="Doc Admin"
        )
        self.special_admin_user, self.special_admin_emp = self._make_person(
            "doc_special_admin", "ADMIN", "ADMINISTRATION", name="BD Head"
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

        self.bd_manager_user, self.bd_manager = self._make_person(
            "doc_bd_manager",
            "BD_MANAGER",
            DEPT_BD,
            name="BD Manager",
            manager_user=self.admin_user,
            manager_emp=self.admin_emp,
        )
        self.bd_exec_a_user, self.bd_exec_a = self._make_person(
            "doc_bd_exec_a",
            "BD_EXECUTIVE",
            DEPT_BD,
            name="BD Executive A",
            manager_user=self.bd_manager_user,
            manager_emp=self.bd_manager,
        )
        self.bd_exec_b_user, self.bd_exec_b = self._make_person(
            "doc_bd_exec_b",
            "BD_EXECUTIVE",
            DEPT_BD,
            name="BD Executive B",
            manager_user=self.bd_manager_user,
            manager_emp=self.bd_manager,
        )
        # A second BD team the first manager must never see.
        self.other_bd_manager_user, self.other_bd_manager = self._make_person(
            "doc_bd_manager_b",
            "BD_MANAGER",
            DEPT_BD,
            name="BD Manager B",
            manager_user=self.admin_user,
            manager_emp=self.admin_emp,
        )
        self.other_bd_exec_user, self.other_bd_exec = self._make_person(
            "doc_bd_exec_c",
            "BD_EXECUTIVE",
            DEPT_BD,
            name="BD Executive C",
            manager_user=self.other_bd_manager_user,
            manager_emp=self.other_bd_manager,
        )
        self.sales_exec_user, self.sales_exec = self._make_person(
            "doc_sales_exec", "SALES_EXECUTIVE", "SALES", name="Sales Executive"
        )
        self.support_exec_user, self.support_exec = self._make_person(
            "doc_support_exec",
            "SUPPORT_EXECUTIVE",
            "SUPPORT",
            name="Support Executive",
        )

        self.doc_a = self._make_document("Contract A", self.bd_exec_a.id)
        self.doc_b = self._make_document("Contract B", self.bd_exec_b.id)
        self.doc_c = self._make_document("Contract C", self.other_bd_exec.id)

    def tearDown(self):
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)
        self.db.close()
        Base.metadata.drop_all(bind=self.engine)
        self.engine.dispose()

    # ------------------------------------------------------------------
    # Fixtures
    # ------------------------------------------------------------------
    def _client_for(self, user):
        """A TestClient that acts as ``user`` against the real HTTP stack.

        The Document Sign authorization lives in FastAPI dependencies, so the
        endpoint-level 403/404 checks must go through the router, not a direct
        function call.
        """
        app.dependency_overrides[get_db] = lambda: self.db
        app.dependency_overrides[get_current_user] = lambda: user
        return TestClient(app)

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

    def _make_document(self, title, employee_id):
        payload = DocumentCreateRequest(
            title=title,
            document_type="Agreement",
            customer_name="Acme Buyer",
            company_name="Acme Pvt Ltd",
            assigned_employee_id=employee_id,
        )
        data = create_document(
            payload=payload, current_user=self.admin_user, db=self.db
        )
        document = (
            self.db.query(BdDocumentSign)
            .filter(BdDocumentSign.id == data["id"])
            .one()
        )
        return document

    def _list_ids(self, user, document_status=None, assigned_employee_id=None):
        rows = list_documents(
            document_status=document_status,
            assigned_employee_id=assigned_employee_id,
            search=None,
            current_user=user,
            db=self.db,
        )
        return {row["id"] for row in rows}

    # ------------------------------------------------------------------
    # Visibility
    # ------------------------------------------------------------------
    def test_bd_executive_sees_only_own_documents(self):
        ids = self._list_ids(self.bd_exec_a_user)
        self.assertEqual(ids, {self.doc_a.id})

    def test_bd_manager_sees_only_their_team_documents(self):
        ids = self._list_ids(self.bd_manager_user)
        self.assertEqual(ids, {self.doc_a.id, self.doc_b.id})

    def test_admin_sees_every_document(self):
        ids = self._list_ids(self.admin_user)
        self.assertEqual(ids, {self.doc_a.id, self.doc_b.id, self.doc_c.id})

    def test_special_admin_sees_every_document(self):
        ids = self._list_ids(self.special_admin_user)
        self.assertEqual(ids, {self.doc_a.id, self.doc_b.id, self.doc_c.id})

    def test_sales_employee_is_denied(self):
        # The authorization lives in a FastAPI dependency, so it must be
        # exercised through the HTTP stack rather than a direct call.
        response = self._client_for(self.sales_exec_user).get("/api/bd/documents")
        self.assertEqual(response.status_code, 403, response.text)

    def test_support_employee_is_denied(self):
        response = self._client_for(self.support_exec_user).get("/api/bd/documents")
        self.assertEqual(response.status_code, 403, response.text)

    def test_unknown_status_is_rejected(self):
        with self.assertRaises(HTTPException) as ctx:
            self._list_ids(self.bd_exec_a_user, document_status="BOGUS")
        self.assertEqual(ctx.exception.status_code, 422)

    def test_bd_executive_cannot_open_another_employees_document(self):
        # Out-of-scope rows are reported as 404 so existence is never leaked.
        response = self._client_for(self.bd_exec_a_user).get(
            f"/api/bd/documents/{self.doc_b.id}"
        )
        self.assertEqual(response.status_code, 404, response.text)

    def test_bd_executive_gets_own_document_with_history(self):
        data = get_document(
            doc_id=self.doc_a.id,
            current_user=self.bd_exec_a_user,
            db=self.db,
        )
        self.assertEqual(data["id"], self.doc_a.id)
        self.assertIn("history", data)
        self.assertTrue(
            any(event["action"] == "CREATED" for event in data["history"])
        )

    # ------------------------------------------------------------------
    # Access dependencies
    # ------------------------------------------------------------------
    def test_require_access_dependency_gates_non_bd_roles(self):
        require_document_sign_access(
            current_user=self.bd_exec_a_user, db=self.db
        )
        require_document_sign_access(current_user=self.admin_user, db=self.db)
        with self.assertRaises(HTTPException) as ctx:
            require_document_sign_access(
                current_user=self.sales_exec_user, db=self.db
            )
        self.assertEqual(ctx.exception.status_code, 403)

    def test_only_admin_can_manage(self):
        require_document_sign_manage(
            current_user=self.admin_user, db=self.db
        )
        with self.assertRaises(HTTPException) as ctx:
            require_document_sign_manage(
                current_user=self.bd_exec_a_user, db=self.db
            )
        self.assertEqual(ctx.exception.status_code, 403)

    # ------------------------------------------------------------------
    # Create / assign
    # ------------------------------------------------------------------
    def test_bd_employee_cannot_create_a_document(self):
        # ``require_document_sign_manage`` is a dependency, so the 403 only
        # exists on the real request path.
        response = self._client_for(self.bd_exec_a_user).post(
            "/api/bd/documents",
            json={"title": "Sneaky", "assigned_employee_id": self.bd_exec_a.id},
        )
        self.assertEqual(response.status_code, 403, response.text)

    def test_document_cannot_be_assigned_to_a_non_bd_employee(self):
        with self.assertRaises(HTTPException) as ctx:
            create_document(
                payload=DocumentCreateRequest(
                    title="Wrong owner",
                    assigned_employee_id=self.sales_exec.id,
                ),
                current_user=self.admin_user,
                db=self.db,
            )
        self.assertEqual(ctx.exception.status_code, 400)

    def test_admin_can_assign_document_to_a_bd_employee(self):
        data = create_document(
            payload=DocumentCreateRequest(
                title="New MSA", assigned_employee_id=self.bd_exec_b.id
            ),
            current_user=self.admin_user,
            db=self.db,
        )
        self.assertEqual(data["status"], DOC_STATUS_PENDING)
        self.assertEqual(data["assigned_employee_id"], self.bd_exec_b.id)
        self.assertEqual(data["assigned_user_id"], self.bd_exec_b_user.id)

    def test_assignable_employees_are_bd_only(self):
        employees = list_assignable_employees(
            current_user=self.admin_user, db=self.db
        )
        ids = {row["id"] for row in employees}
        self.assertIn(self.bd_exec_a.id, ids)
        self.assertIn(self.bd_manager.id, ids)
        self.assertNotIn(self.sales_exec.id, ids)
        self.assertNotIn(self.support_exec.id, ids)

    # ------------------------------------------------------------------
    # Signing workflow
    # ------------------------------------------------------------------
    def test_send_then_sign_records_history_and_timestamps(self):
        sent = send_for_signature(
            doc_id=self.doc_a.id,
            current_user=self.bd_exec_a_user,
            db=self.db,
        )
        self.assertEqual(sent["status"], DOC_STATUS_SENT)
        self.assertIsNotNone(sent["sent_at"])

        signed = sign_document(
            doc_id=self.doc_a.id,
            payload=SignRequest(
                signature_data="data:image/png;base64,AAAA",
                signed_by_name="Acme Buyer",
            ),
            current_user=self.bd_exec_a_user,
            db=self.db,
        )
        self.assertEqual(signed["status"], DOC_STATUS_SIGNED)
        self.assertTrue(signed["has_signature"])
        self.assertIsNotNone(signed["signed_at"])
        self.assertEqual(signed["signed_by_name"], "Acme Buyer")

        self.db.refresh(self.doc_a)
        actions = {event.action for event in self.doc_a.events}
        self.assertIn("SENT", actions)
        self.assertIn("SIGNED", actions)

    def test_sign_requires_a_signature_or_signed_file(self):
        with self.assertRaises(HTTPException) as ctx:
            sign_document(
                doc_id=self.doc_a.id,
                payload=SignRequest(),
                current_user=self.bd_exec_a_user,
                db=self.db,
            )
        self.assertEqual(ctx.exception.status_code, 422)

    def test_bd_executive_cannot_sign_another_employees_document(self):
        with self.assertRaises(HTTPException) as ctx:
            sign_document(
                doc_id=self.doc_b.id,
                payload=SignRequest(signature_data="data:image/png;base64,AAAA"),
                current_user=self.bd_exec_a_user,
                db=self.db,
            )
        self.assertEqual(ctx.exception.status_code, 404)
        self.db.refresh(self.doc_b)
        self.assertEqual(self.doc_b.status, DOC_STATUS_PENDING)

    def test_reject_flow(self):
        rejected = reject_document(
            doc_id=self.doc_b.id,
            payload=RejectRequest(reason="Wrong pricing"),
            current_user=self.bd_exec_b_user,
            db=self.db,
        )
        self.assertEqual(rejected["status"], DOC_STATUS_REJECTED)
        self.assertEqual(rejected["rejection_reason"], "Wrong pricing")
        self.assertIsNotNone(rejected["rejected_at"])

    def test_signed_document_cannot_be_sent_again(self):
        sign_document(
            doc_id=self.doc_a.id,
            payload=SignRequest(signature_data="data:image/png;base64,AAAA"),
            current_user=self.bd_exec_a_user,
            db=self.db,
        )
        with self.assertRaises(HTTPException) as ctx:
            send_for_signature(
                doc_id=self.doc_a.id,
                current_user=self.bd_exec_a_user,
                db=self.db,
            )
        self.assertEqual(ctx.exception.status_code, 400)

    # ------------------------------------------------------------------
    # Summary
    # ------------------------------------------------------------------
    def test_summary_is_scoped_to_the_employee(self):
        payload = document_summary(
            current_user=self.bd_exec_a_user, db=self.db
        )
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["pending"], 1)
        self.assertEqual(payload["signed"], 0)

        admin_payload = document_summary(
            current_user=self.admin_user, db=self.db
        )
        self.assertEqual(admin_payload["total"], 3)

    # ------------------------------------------------------------------
    # Quotation workflow is unreachable for BD
    # ------------------------------------------------------------------
    def test_bd_user_is_blocked_from_the_quotation_api(self):
        with self.assertRaises(HTTPException) as ctx:
            _reject_bd_quotation_access(self.bd_exec_a_user, self.db)
        self.assertEqual(ctx.exception.status_code, 403)

        with self.assertRaises(HTTPException) as ctx:
            _reject_bd_quotation_access(self.bd_manager_user, self.db)
        self.assertEqual(ctx.exception.status_code, 403)

    def test_non_bd_users_keep_quotation_access(self):
        # Sales, Support and Admin are unaffected by the BD quotation guard.
        _reject_bd_quotation_access(self.sales_exec_user, self.db)
        _reject_bd_quotation_access(self.support_exec_user, self.db)
        _reject_bd_quotation_access(self.admin_user, self.db)


if __name__ == "__main__":
    unittest.main()
