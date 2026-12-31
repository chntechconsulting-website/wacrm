"""Regression tests for serializing legacy leads with malformed email data.

Production can contain imported/legacy email strings that do not satisfy
strict EmailStr validation (for example extra ``@`` signs or commas). The
Leads list must still render those rows instead of failing the whole page
with a response-validation 500.
"""

import os
import sys
import tempfile
import unittest
from types import SimpleNamespace

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base, get_db
from main import app
from models import Employee, Lead  # noqa: F401 - ensure model tables are loaded
from services.auth import get_current_user


LEGACY_EMAIL = "legacy@@example.com, team"


class LeadsLegacyEmailSerializationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        db_path = os.path.join(cls.temp_dir.name, "leads_legacy_email_test.db")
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
        legacy_lead = Lead(
            name="Legacy Email Lead",
            phone="+919000000001",
            email=LEGACY_EMAIL,
            source="WEBSITE",
            status="NEW",
            assigned_to=1,
        )
        db.add(legacy_lead)
        db.commit()
        cls.legacy_lead_id = legacy_lead.id
        db.close()

    @classmethod
    def tearDownClass(cls):
        app.dependency_overrides.clear()
        cls.engine.dispose()
        cls.temp_dir.cleanup()

    def test_leads_list_returns_legacy_invalid_email_without_500(self):
        response = self.client.get("/api/leads/", params={"page": 1, "page_size": 150})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        item = next(
            (row for row in body["items"] if row["id"] == self.legacy_lead_id),
            None,
        )
        self.assertIsNotNone(item)
        self.assertEqual(item["email"], LEGACY_EMAIL)

    def test_lead_detail_returns_legacy_invalid_email_without_500(self):
        response = self.client.get(f"/api/leads/{self.legacy_lead_id}")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["email"], LEGACY_EMAIL)


if __name__ == "__main__":
    unittest.main()
