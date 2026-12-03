"""Access tests for the WhatsApp Business Inbox.

The inbox is a Sales/Admin surface. Support, Finance and Business Development
keep their existing send/ticket behaviour but must not browse conversations.
"""

import os
import sys
import unittest
from types import SimpleNamespace

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from fastapi import HTTPException
from fastapi.testclient import TestClient

from database import get_db
from main import app
from routers.whatsapp import require_whatsapp_inbox_access
from services.auth import get_current_user
from services.whatsapp_access import can_access_whatsapp_inbox


class WhatsAppInboxPolicyTests(unittest.TestCase):
    def _user(self, role, department):
        return SimpleNamespace(
            id=1, role=role, department=department, username="test", tenant_id=None
        )

    def test_admin_keeps_access(self):
        self.assertTrue(can_access_whatsapp_inbox(self._user("ADMIN", "ADMIN")))
        self.assertTrue(
            can_access_whatsapp_inbox(self._user("ADMIN", "ADMINISTRATION"))
        )
        self.assertTrue(can_access_whatsapp_inbox(self._user("admin", None)))

    def test_sales_department_keeps_access(self):
        for role in (
            "SALES_MANAGER",
            "MANAGER",
            "SALES_EXECUTIVE",
            "SALES",
            "EMPLOYEE",
        ):
            self.assertTrue(
                can_access_whatsapp_inbox(self._user(role, "SALES")),
                role,
            )
        self.assertTrue(
            can_access_whatsapp_inbox(self._user("SALES_EXECUTIVE", "sales"))
        )
        self.assertTrue(
            can_access_whatsapp_inbox(self._user("SALES_EXECUTIVE", "Sale"))
        )

    def test_other_departments_are_denied(self):
        denied = [
            ("SUPPORT_MANAGER", "SUPPORT"),
            ("SUPPORT_EXECUTIVE", "SUPPORT"),
            ("SUPPORT", "SUPPORT"),
            ("BD_MANAGER", "BUSINESS_DEVELOPMENT"),
            ("BD_EXECUTIVE", "BUSINESS_DEVELOPMENT"),
            ("BD", "BD"),
            ("FINANCE", "FINANCE"),
            ("EMPLOYEE", "SUPPORT"),
        ]
        for role, department in denied:
            self.assertFalse(
                can_access_whatsapp_inbox(self._user(role, department)),
                f"{role}/{department}",
            )

    def test_meta_reviewer_keeps_scoped_access(self):
        self.assertTrue(
            can_access_whatsapp_inbox(
                self._user("META_REVIEWER", "ADMINISTRATION")
            )
        )

    def test_missing_user_is_denied(self):
        self.assertFalse(can_access_whatsapp_inbox(None))

    def test_role_is_used_only_when_department_is_absent(self):
        self.assertTrue(can_access_whatsapp_inbox(self._user("EMPLOYEE", None)))
        self.assertTrue(can_access_whatsapp_inbox(self._user("MANAGER", None)))
        self.assertFalse(
            can_access_whatsapp_inbox(self._user("SUPPORT_EXECUTIVE", None))
        )
        self.assertFalse(
            can_access_whatsapp_inbox(self._user("BD_EXECUTIVE", None))
        )
        self.assertFalse(can_access_whatsapp_inbox(self._user("FINANCE", None)))
        # An explicit department always wins over the role fallback.
        self.assertFalse(
            can_access_whatsapp_inbox(self._user("EMPLOYEE", "SUPPORT"))
        )

    def test_employee_department_is_used_as_fallback(self):
        class FakeQuery:
            def filter(self, *args, **kwargs):
                return self

            def first(self):
                return SimpleNamespace(department="SALES")

        class FakeDb:
            def query(self, *args, **kwargs):
                return FakeQuery()

        user = self._user("EMPLOYEE", None)
        self.assertTrue(can_access_whatsapp_inbox(user, db=FakeDb()))

    def test_dependency_allows_sales_and_denies_support(self):
        sales = self._user("SALES_EXECUTIVE", "SALES")
        self.assertIs(
            require_whatsapp_inbox_access(db=None, current_user=sales), sales
        )

        with self.assertRaises(HTTPException) as ctx:
            require_whatsapp_inbox_access(
                db=None,
                current_user=self._user("SUPPORT_EXECUTIVE", "SUPPORT"),
            )
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertIn("Sales team", ctx.exception.detail)


class WhatsAppInboxEndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        app.dependency_overrides.clear()

    def tearDown(self):
        app.dependency_overrides.clear()

    def _as(self, role, department):
        app.dependency_overrides[get_db] = lambda: None
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
            id=1,
            role=role,
            department=department,
            username="test",
            tenant_id=None,
        )

    def _assert_inbox_denied(self):
        response = self.client.get("/api/whatsapp/conversations")
        self.assertEqual(response.status_code, 403, response.text)
        self.assertIn("Sales team", response.json()["detail"])

    def test_support_cannot_list_inbox_conversations(self):
        self._as("SUPPORT_EXECUTIVE", "SUPPORT")
        self._assert_inbox_denied()

    def test_business_development_cannot_list_inbox_conversations(self):
        self._as("BD_EXECUTIVE", "BUSINESS_DEVELOPMENT")
        self._assert_inbox_denied()

    def test_finance_cannot_list_inbox_conversations(self):
        self._as("FINANCE", "FINANCE")
        self._assert_inbox_denied()


if __name__ == "__main__":
    unittest.main()
