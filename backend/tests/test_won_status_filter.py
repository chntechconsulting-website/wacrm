"""The Won filter must count converted-to-support deals as won.

A deal handed to Support keeps its commercial outcome. The Leads Won tab shows
``wonLeads`` from ``/leads/stats``, so the Won list filter must return the same
population: WON, legacy CONVERTED and CONVERTED_TO_SUPPORT.
"""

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
    Base as _Base,
    Employee,
    Lead,
)
from services.auth import get_current_user


class WonStatusFilterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        db_path = os.path.join(cls.temp_dir.name, "won_status_filter_test.db")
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
        db.add_all([
            Lead(name="Plain Won", phone="+919000000001", status="WON", assigned_to=1),
            Lead(
                name="Converted To Support",
                phone="+919000000002",
                status="CONVERTED_TO_SUPPORT",
                assigned_to=1,
            ),
            Lead(
                name="Legacy Converted",
                phone="+919000000003",
                status="CONVERTED",
                assigned_to=1,
            ),
            Lead(name="Lost Deal", phone="+919000000004", status="LOST", assigned_to=1),
        ])
        db.commit()
        db.close()

    @classmethod
    def tearDownClass(cls):
        app.dependency_overrides.clear()
        cls.engine.dispose()
        cls.temp_dir.cleanup()

    def _get(self, path, **params):
        response = self.client.get(path, params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_won_filter_includes_converted_to_support(self):
        body = self._get("/api/leads", status_filter="WON", page_size=100)
        statuses = {item["status"] for item in body["items"]}
        self.assertEqual(body["total"], 3)
        self.assertEqual(statuses, {"WON", "CONVERTED", "CONVERTED_TO_SUPPORT"})

    def test_won_filter_status_alias_matches_status_filter(self):
        by_status = self._get("/api/leads", status="WON", page_size=100)
        by_filter = self._get("/api/leads", status_filter="WON", page_size=100)
        self.assertEqual(by_status["total"], by_filter["total"])
        self.assertEqual(
            {item["id"] for item in by_status["items"]},
            {item["id"] for item in by_filter["items"]},
        )

    def test_my_leads_won_filter_matches_stats_counter(self):
        stats = self._get("/api/leads/stats")
        my_won = self._get("/api/leads/my", status_filter="WON", page_size=100)
        self.assertEqual(stats["wonLeads"], 3)
        self.assertEqual(stats["convertedToSupportLeads"], 1)
        self.assertEqual(my_won["total"], stats["wonLeads"])

    def test_explicit_converted_to_support_filter_stays_narrow(self):
        body = self._get(
            "/api/leads", status_filter="CONVERTED_TO_SUPPORT", page_size=100
        )
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["items"][0]["name"], "Converted To Support")


if __name__ == "__main__":
    unittest.main()
