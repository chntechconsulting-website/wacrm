import hashlib
import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker

from database import Base, get_db
from main import app
from models import (  # noqa: F401 - imported so create_all sees every table
    Employee,
    Lead,
    LeadNumber,
    SupportHandoff,
    User,
)
from services.auth import get_current_user
from services.lead_number_service import (
    detach_lead_numbers,
    ensure_lead_numbers,
    get_lead_numbers,
)

# Deliberately non-contiguous primary keys, mirroring a table where leads have
# been deleted over time. Existing serials must still be 1..6 (oldest first).
LEAD_IDS = [98, 104, 117, 250, 314, 25014]
BASE_TIME = datetime(2026, 1, 1, 9, 0, 0)


def _lead_row(lead_id, index):
    return {
        "id": lead_id,
        "name": f"Serial Lead {index + 1}",
        "phone": f"+9190000{lead_id:06d}",
        "source": "WEBSITE" if index % 2 == 0 else "META",
        "status": "NEW LEAD",
        "assigned_to": 1,
        "created_at": BASE_TIME + timedelta(minutes=index),
        "updated_at": BASE_TIME + timedelta(minutes=index),
        "is_reinquiry": False,
        "reinquiry_count": 0,
        "total_enquiries": 1,
        "first_enquiry_date": BASE_TIME + timedelta(minutes=index),
        "latest_enquiry_date": BASE_TIME + timedelta(minutes=index),
    }


class LeadSerialNumberingTest(unittest.TestCase):
    """Permanent serials must continue, never restart and never be reused."""

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        db_path = os.path.join(cls.temp_dir.name, "lead_serial_numbering.db")
        cls.engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False, "timeout": 60},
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

    @classmethod
    def tearDownClass(cls):
        app.dependency_overrides.clear()
        cls.engine.dispose()
        cls.temp_dir.cleanup()

    def setUp(self):
        db = self.Session()
        try:
            # Remove data from the previous test. User/employee are seeded
            # once below and reused by every test.
            db.query(SupportHandoff).delete()
            db.query(LeadNumber).delete()
            db.query(Lead).delete()
            db.query(Employee).delete()
            db.query(User).delete()
            db.commit()

            # A fresh AUTOINCREMENT high-water mark makes the expected values
            # deterministic across tests.
            try:
                db.execute(text("DELETE FROM sqlite_sequence WHERE name = 'lead_numbers'"))
                db.commit()
            except Exception:
                db.rollback()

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
            db.commit()

            # Insert the existing leads below the ORM unit of work so the
            # after-insert hook does not run: this is exactly the state of a
            # database before the lead_numbers table is introduced.
            db.execute(
                Lead.__table__.insert(),
                [_lead_row(lead_id, index) for index, lead_id in enumerate(LEAD_IDS)],
            )
            db.commit()
        finally:
            db.close()

        # The backfill is what production runs at startup.
        db = self.Session()
        try:
            ensure_lead_numbers(db)

            # Support handovers for the last three leads. Updated_at controls
            # the Support queue's newest-first order.
            for offset, lead_id in enumerate(LEAD_IDS[-3:]):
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
        finally:
            db.close()

        self.before_snapshot = self._lead_snapshot()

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

    def _serial_numbers(self, body):
        return [item["lead_number"] for item in body["items"]]

    def assert_rows_untouched(self):
        self.assertEqual(self._lead_snapshot(), self.before_snapshot)

    # ------------------------------------------------------------------
    # Backfill / existing data
    # ------------------------------------------------------------------
    def test_backfill_assigns_one_to_n_by_oldest_lead(self):
        db = self.Session()
        try:
            numbers = get_lead_numbers(db, LEAD_IDS)
        finally:
            db.close()
        self.assertEqual(numbers, {lead_id: index + 1 for index, lead_id in enumerate(LEAD_IDS)})
        self.assert_rows_untouched()

    def test_backfill_is_idempotent_and_never_renumbers(self):
        db = self.Session()
        try:
            before = get_lead_numbers(db, LEAD_IDS)
            self.assertEqual(ensure_lead_numbers(db), 0)
            after = get_lead_numbers(db, LEAD_IDS)
        finally:
            db.close()
        self.assertEqual(before, after)
        self.assertEqual(after, {lead_id: index + 1 for index, lead_id in enumerate(LEAD_IDS)})

        # A newly created lead takes N+1; a later backfill leaves it alone.
        db = self.Session()
        try:
            new_lead = Lead(
                name="After Backfill",
                phone="+919111111111",
                source="MANUAL",
                status="NEW LEAD",
            )
            db.add(new_lead)
            db.commit()
            db.refresh(new_lead)
            self.assertEqual(get_lead_numbers(db, [new_lead.id]), {new_lead.id: 7})
            self.assertEqual(ensure_lead_numbers(db), 0)
            self.assertEqual(get_lead_numbers(db, [new_lead.id]), {new_lead.id: 7})
        finally:
            db.close()

    def test_serial_is_not_a_lead_column_and_ids_are_untouched(self):
        self.assertNotIn("lead_number", Lead.__table__.columns)
        self.assertIn("lead_number", LeadNumber.__table__.columns)
        body = self._get("/api/leads", page=1, page_size=100)
        self.assertEqual(sorted(item["id"] for item in body["items"]), LEAD_IDS)
        self.assertEqual(self._serial_numbers(body), [6, 5, 4, 3, 2, 1])
        self.assert_rows_untouched()

    # ------------------------------------------------------------------
    # List pages, filters and sort order
    # ------------------------------------------------------------------
    def test_all_leads_pages_keep_the_same_serials(self):
        page1 = self._get("/api/leads", page=1, page_size=2)
        page2 = self._get("/api/leads", page=2, page_size=2)
        page3 = self._get("/api/leads", page=3, page_size=2)

        self.assertEqual(page1["total"], len(LEAD_IDS))
        self.assertEqual(self._serial_numbers(page1), [6, 5])
        self.assertEqual(self._serial_numbers(page2), [4, 3])
        self.assertEqual(self._serial_numbers(page3), [2, 1])
        self.assertEqual(
            [item["id"] for item in page1["items"] + page2["items"] + page3["items"]],
            [25014, 314, 250, 117, 104, 98],
        )
        for item in page1["items"] + page2["items"] + page3["items"]:
            self.assertEqual(item["lead_number"], item["display_number"])
        self.assert_rows_untouched()

    def test_ascending_sort_uses_the_same_serials_without_renumbering(self):
        body = self._get("/api/leads", page=1, page_size=100, sort_order="asc")
        self.assertEqual([item["id"] for item in body["items"]], LEAD_IDS)
        self.assertEqual(self._serial_numbers(body), [1, 2, 3, 4, 5, 6])
        self.assert_rows_untouched()

    def test_filtered_list_preserves_gaps_instead_of_renumbering(self):
        body = self._get(
            "/api/leads", page=1, page_size=100, source_filter="WEBSITE"
        )
        self.assertEqual([item["id"] for item in body["items"]], [314, 117, 98])
        # 5, 3, 1 are the original serials. A position-based list would show
        # 1, 2, 3 and silently change the existing numbers.
        self.assertEqual(self._serial_numbers(body), [5, 3, 1])
        self.assert_rows_untouched()

    def test_assigned_and_sales_lists_keep_the_same_serials(self):
        page1 = self._get("/api/leads/my", page=1, page_size=4)
        page2 = self._get("/api/leads/my", page=2, page_size=4)
        self.assertEqual(self._serial_numbers(page1), [6, 5, 4, 3])
        self.assertEqual(self._serial_numbers(page2), [2, 1])

        sales = self._get("/api/leads", page=1, page_size=100, sales_only=True)
        self.assertEqual(sales["total"], len(LEAD_IDS))
        self.assertEqual(self._serial_numbers(sales), [6, 5, 4, 3, 2, 1])
        self.assert_rows_untouched()

    def test_support_queue_keeps_the_same_serials(self):
        page1 = self._get("/api/leads/support/assigned", skip=0, limit=2)
        page2 = self._get("/api/leads/support/assigned", skip=2, limit=2)
        self.assertEqual(page1["total"], 3)
        self.assertEqual(self._serial_numbers(page1), [6, 5])
        self.assertEqual(self._serial_numbers(page2), [4])
        self.assert_rows_untouched()

    # ------------------------------------------------------------------
    # New leads, every source, deletion / no reuse
    # ------------------------------------------------------------------
    def test_every_source_uses_the_same_sequence(self):
        db = self.Session()
        try:
            sources = ["Manual", "Website", "Meta Ads", "CHANNEL_PARTNER", "EXCEL", "DOOCTI"]
            created = []
            for index, source in enumerate(sources, start=1):
                lead = Lead(
                    name=f"Source Lead {index}",
                    phone=f"+91922222{index:04d}",
                    source=source,
                    status="NEW LEAD",
                )
                db.add(lead)
                db.commit()
                db.refresh(lead)
                created.append(lead.id)

            numbers = get_lead_numbers(db, created)
            self.assertEqual(
                [numbers[lead_id] for lead_id in created],
                [7, 8, 9, 10, 11, 12],
            )
        finally:
            db.close()

    def test_deleting_a_lead_never_reuses_its_serial(self):
        db = self.Session()
        try:
            lead = db.query(Lead).filter(Lead.id == 250).first()
            self.assertIsNotNone(lead)
            detach_lead_numbers(db, [lead.id])
            db.delete(lead)
            db.commit()

            preserved = (
                db.query(LeadNumber)
                .filter(LeadNumber.lead_number == 4)
                .first()
            )
            self.assertIsNotNone(preserved)
            self.assertIsNone(preserved.lead_id)
        finally:
            db.close()

        # The remaining rows still show 6,5,3,2,1 - they are not renumbered
        # to 1..5 after the deletion.
        body = self._get("/api/leads", page=1, page_size=100)
        self.assertEqual(body["total"], 5)
        self.assertEqual(self._serial_numbers(body), [6, 5, 3, 2, 1])

        # The next two leads receive 7 and 8, never 4 and never a reset to 1.
        db = self.Session()
        try:
            created = []
            for index in (1, 2):
                lead = Lead(
                    name=f"After Delete {index}",
                    phone=f"+91933333{index:04d}",
                    source="MANUAL",
                    status="NEW LEAD",
                )
                db.add(lead)
                db.commit()
                db.refresh(lead)
                created.append(lead.id)
            numbers = get_lead_numbers(db, created)
            self.assertEqual([numbers[lead_id] for lead_id in created], [7, 8])
            self.assertEqual(
                db.query(LeadNumber).filter(LeadNumber.lead_number == 4).count(),
                1,
            )
        finally:
            db.close()


class ConcurrentLeadSerialTest(unittest.TestCase):
    """Concurrent writers must not receive the same serial."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_path = os.path.join(self.temp_dir.name, "lead_serial_concurrent.db")
        self.engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False, "timeout": 60},
        )

        @event.listens_for(self.engine, "connect")
        def _sqlite_pragmas(dbapi_connection, connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=60000")
            cursor.close()

        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)

    def tearDown(self):
        self.engine.dispose()
        self.temp_dir.cleanup()

    def test_concurrent_leads_get_unique_sequential_serials(self):
        count = 10
        barrier = threading.Barrier(count)
        errors = []

        def create(index):
            db = self.Session()
            try:
                barrier.wait(timeout=30)
                db.add(
                    Lead(
                        name=f"Concurrent Lead {index}",
                        phone=f"+91944444{index:04d}",
                        source="MANUAL",
                        status="NEW LEAD",
                    )
                )
                db.commit()
            except Exception as exc:  # noqa: BLE001 - reported below
                errors.append(exc)
            finally:
                db.close()

        threads = [
            threading.Thread(target=create, args=(index,))
            for index in range(count)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=120)

        self.assertEqual(errors, [])

        db = self.Session()
        try:
            rows = db.query(LeadNumber.lead_number, LeadNumber.lead_id).all()
        finally:
            db.close()

        numbers = sorted(row[0] for row in rows)
        self.assertEqual(len(rows), count)
        self.assertEqual(numbers, list(range(1, count + 1)))
        self.assertEqual(len({row[1] for row in rows}), count)
        self.assertNotIn(None, {row[1] for row in rows})


if __name__ == "__main__":
    unittest.main()
