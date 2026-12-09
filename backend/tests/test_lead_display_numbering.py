import hashlib
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base, get_db
from main import app
from models import (  # noqa: F401 - imported so create_all sees every table
    Employee,
    Lead,
    SupportHandoff,
    User,
)
from services.auth import get_current_user

# Deliberately non-contiguous primary keys to mirror a production table where
# leads have been deleted over time. Display numbers must still be 1,2,3...
LEAD_IDS = [98, 104, 117, 250, 314, 25014]
BASE_TIME = datetime(2026, 1, 1, 9, 0, 0)


class LeadDisplayNumberingTest(unittest.TestCase):
    """Display-only numbering must be continuous and must never alter rows."""

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        db_path = os.path.join(cls.temp_dir.name, "lead_display_numbering.db")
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

        cls.admin = SimpleNamespace(
            id=1,
            role="ADMIN",
            username="admin",
            employee_id=1,
            tenant_id=None,
            department="SALES",
        )
        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_current_user] = lambda: cls.admin
        cls.client = TestClient(app)

        db = cls.Session()
        db.add(
            User(
                id=1,
                username="admin",
                hashed_password="not-used-in-tests",
                role="ADMIN",
                is_active=True,
            )
        )
        db.add(
            Employee(
                id=1,
                user_id=1,
                name="Admin Employee",
                email="admin@example.com",
                username="admin",
                phone="+919876500000",
                role="SALES_EXECUTIVE",
                department="SALES",
                status="ACTIVE",
            )
        )
        for index, lead_id in enumerate(LEAD_IDS):
            db.add(
                Lead(
                    id=lead_id,
                    name=f"Display Lead {index + 1}",
                    phone=f"+9190000{lead_id:06d}",
                    source="WEBSITE" if index % 2 else "META",
                    status="NEW",
                    assigned_to=1,
                    created_at=BASE_TIME + timedelta(minutes=index),
                )
            )
        db.commit()

        # Three Support records in a controlled updated_at order. Only these
        # leads belong in the Support Leads queue.
        support_ids = LEAD_IDS[-3:]
        for offset, lead_id in enumerate(support_ids):
            db.add(
                SupportHandoff(
                    lead_id=lead_id,
                    customer_id=offset + 1,
                    customer_name=f"Support Customer {offset + 1}",
                    company_name=f"Support Company {offset + 1}",
                    onboarding_status="PENDING_ONBOARDING",
                    updated_at=BASE_TIME + timedelta(hours=offset),
                )
            )
        db.commit()
        db.close()

        cls.before_snapshot = cls._lead_snapshot()

    @classmethod
    def tearDownClass(cls):
        app.dependency_overrides.clear()
        cls.engine.dispose()
        cls.temp_dir.cleanup()

    @classmethod
    def _lead_snapshot(cls):
        db = cls.Session()
        try:
            rows = db.query(Lead).order_by(Lead.id.asc()).all()
            payload = [
                {
                    "id": row.id,
                    "name": row.name,
                    "phone": row.phone,
                    "status": row.status,
                    "assigned_to": row.assigned_to,
                    "source": row.source,
                    "created_at": row.created_at.isoformat(),
                }
                for row in rows
            ]
            return {
                "ids": [row["id"] for row in payload],
                "sha256": hashlib.sha256(
                    json.dumps(payload, sort_keys=True).encode("utf-8")
                ).hexdigest(),
            }
        finally:
            db.close()

    def _get(self, path, **params):
        response = self.client.get(path, params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _display_numbers(self, body):
        return [item["display_number"] for item in body["items"]]

    def assert_rows_untouched(self):
        self.assertEqual(self._lead_snapshot(), self.before_snapshot)

    # ------------------------------------------------------------------
    # All Leads
    # ------------------------------------------------------------------
    def test_all_leads_display_numbers_are_continuous_across_pages(self):
        page1 = self._get("/api/leads", page=1, page_size=2)
        page2 = self._get("/api/leads", page=2, page_size=2)
        page3 = self._get("/api/leads", page=3, page_size=2)

        self.assertEqual(page1["total"], len(LEAD_IDS))
        self.assertEqual(self._display_numbers(page1), [1, 2])
        self.assertEqual(self._display_numbers(page2), [3, 4])
        self.assertEqual(self._display_numbers(page3), [5, 6])

        returned_ids = [item["id"] for item in page1["items"] + page2["items"] + page3["items"]]
        self.assertEqual(sorted(returned_ids), LEAD_IDS)
        self.assert_rows_untouched()

    def test_all_leads_ascending_sort_renumbers_from_one(self):
        body = self._get("/api/leads", page=1, page_size=100, sort_order="asc")
        self.assertEqual(self._display_numbers(body), [1, 2, 3, 4, 5, 6])
        self.assertEqual([item["id"] for item in body["items"]], LEAD_IDS)

    def test_filtered_list_removes_deleted_gaps(self):
        body = self._get("/api/leads", page=1, page_size=100, source_filter="WEBSITE")
        self.assertGreater(len(body["items"]), 0)
        self.assertEqual(
            self._display_numbers(body),
            list(range(1, len(body["items"]) + 1)),
        )
        for item in body["items"]:
            self.assertEqual(item["source"], "WEBSITE")

    # ------------------------------------------------------------------
    # Assigned Leads (My Leads)
    # ------------------------------------------------------------------
    def test_assigned_leads_numbering_is_continuous_across_pages(self):
        page1 = self._get("/api/leads/my", page=1, page_size=4)
        page2 = self._get("/api/leads/my", page=2, page_size=4)
        self.assertEqual(self._display_numbers(page1), [1, 2, 3, 4])
        self.assertEqual(self._display_numbers(page2), [5, 6])
        self.assertEqual(page1["total"], len(LEAD_IDS))
        self.assert_rows_untouched()

    # ------------------------------------------------------------------
    # Sales Leads
    # ------------------------------------------------------------------
    def test_sales_leads_numbering_is_continuous(self):
        body = self._get("/api/leads", page=1, page_size=100, sales_only=True)
        self.assertEqual(body["total"], len(LEAD_IDS))
        self.assertEqual(
            self._display_numbers(body),
            list(range(1, len(LEAD_IDS) + 1)),
        )
        self.assert_rows_untouched()

    # ------------------------------------------------------------------
    # Support Leads
    # ------------------------------------------------------------------
    def test_support_leads_numbering_is_continuous_across_pages(self):
        page1 = self._get("/api/leads/support/assigned", skip=0, limit=2)
        page2 = self._get("/api/leads/support/assigned", skip=2, limit=2)
        expected_support_count = 3
        self.assertEqual(page1["total"], expected_support_count)
        self.assertEqual(self._display_numbers(page1), [1, 2])
        self.assertEqual(self._display_numbers(page2), [3])
        self.assert_rows_untouched()

    # ------------------------------------------------------------------
    # Safety guarantees
    # ------------------------------------------------------------------
    def test_display_number_is_not_a_persisted_lead_column(self):
        self.assertNotIn("display_number", Lead.__table__.columns)
        self.assertNotIn("display_number", [column.name for column in Lead.__table__.columns])

    def test_actual_ids_are_never_replaced_by_display_numbers(self):
        body = self._get("/api/leads", page=1, page_size=100)
        self.assertEqual(sorted(item["id"] for item in body["items"]), LEAD_IDS)
        self.assertEqual(self._display_numbers(body), list(range(1, len(LEAD_IDS) + 1)))


if __name__ == "__main__":
    unittest.main()
