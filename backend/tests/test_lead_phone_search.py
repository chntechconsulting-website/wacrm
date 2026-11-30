import os
import sys
import tempfile
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base, get_db
from main import app
from models import (  # noqa: F401 - imported so create_all sees every table
    CallLog,
    Customer,
    Employee,
    Lead,
    LeadActivity,
    LeadAssignment,
    LeadEnquiry,
    LeadStatusHistory,
)
from services.auth import get_current_user


class LeadPhoneSearchTest(unittest.TestCase):
    """Phone search must ignore spaces, dashes and country-code formatting."""

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        db_path = os.path.join(cls.temp_dir.name, "lead_phone_search_test.db")
        cls.engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False},
        )
        Base.metadata.create_all(cls.engine)
        cls.Session = sessionmaker(bind=cls.engine)

        def override_db():
            db = cls.Session()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
            id=1, role="ADMIN", username="admin", employee_id=1, tenant_id=None
        )
        cls.client = TestClient(app)

        db = cls.Session()
        db.add(
            Employee(
                id=1,
                user_id=1,
                name="Admin Employee",
                email="admin@example.com",
                username="admin",
                phone="+919876500000",
            )
        )
        # The production record: the phone was stored with a space.
        db.add(
            Lead(
                id=8024,
                name="LOGESH",
                phone="89394 31115",
                whatsapp_number="+91 89394-31115",
                email="selectengineering@yahoo.com",
                source="EXCEL",
                status="ASSIGNED",
                assigned_to=1,
            )
        )
        # Same prefix but a different number: must never be returned by the
        # exact number search.
        db.add(
            Lead(
                id=8025,
                name="OTHER",
                phone="89394 31116",
                whatsapp_number="8939431116",
                source="MANUAL",
                status="NEW",
                assigned_to=1,
            )
        )
        db.add(
            Lead(
                id=8026,
                name="UNRELATED",
                phone="98765 43210",
                source="MANUAL",
                status="NEW",
                assigned_to=1,
            )
        )
        db.commit()
        db.close()

    @classmethod
    def tearDownClass(cls):
        app.dependency_overrides.clear()
        cls.engine.dispose()
        cls.temp_dir.cleanup()

    def _get(self, path="/api/leads", **params):
        response = self.client.get(path, params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _ids(self, body):
        return [item["id"] for item in body["items"]]

    # --------------------------------------------------------------- tests
    def test_compact_number_matches_space_formatted_phone(self):
        body = self._get(page=1, page_size=50, search="8939431115")
        self.assertEqual(body["total"], 1)
        self.assertEqual(self._ids(body), [8024])

    def test_space_formatted_search_still_matches(self):
        body = self._get(page=1, page_size=50, search="89394 31115")
        self.assertEqual(self._ids(body), [8024])

    def test_country_code_and_dash_formatting_matches(self):
        body = self._get(page=1, page_size=50, search="+91 89394-31115")
        self.assertEqual(self._ids(body), [8024])

    def test_partial_number_still_matches(self):
        body = self._get(page=1, page_size=50, search="31115")
        self.assertEqual(self._ids(body), [8024])

    def test_exact_search_does_not_return_a_nearby_number(self):
        body = self._get(page=1, page_size=50, search="8939431116")
        self.assertEqual(body["total"], 1)
        self.assertEqual(self._ids(body), [8025])

    def test_my_leads_phone_search_is_normalized(self):
        body = self._get(
            "/api/leads/my", page=1, page_size=50, search="8939431115"
        )
        self.assertEqual(body["total"], 1)
        self.assertEqual(self._ids(body), [8024])


if __name__ == "__main__":
    unittest.main(verbosity=2)
