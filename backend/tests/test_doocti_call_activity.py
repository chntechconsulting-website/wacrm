"""Regression tests for the DooCTI call timeline.

The audit found duplicate "call logged" activities: ringing, answer, CDR and a
delayed recording delivery each appended a new row for the same call. The call
log id is now the stable identity, and disposition notes must survive later CDR
refreshes.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models  # noqa: F401  (registers every table on Base.metadata)
from database import Base
from models.activity import LeadActivity
from models.lead import Lead
from routers.doocti import CALL_ACTIVITY_PREFIX, _upsert_call_activity


class TestDooctiCallActivity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(cls.engine)
        cls.Session = sessionmaker(bind=cls.engine)

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def setUp(self):
        db = self.Session()
        db.query(LeadActivity).delete()
        db.query(Lead).delete()
        lead = Lead(name="Caller", phone="9876543210", source="Manual", status="NEW LEAD")
        db.add(lead)
        db.commit()
        self.lead_id = lead.id
        db.close()

    def activities(self, call_log_id):
        db = self.Session()
        try:
            return (
                db.query(LeadActivity)
                .filter(
                    LeadActivity.related_entity_type == "CALL",
                    LeadActivity.related_entity_id == call_log_id,
                )
                .order_by(LeadActivity.id.asc())
                .all()
            )
        finally:
            db.close()

    def upsert(self, call_log_id, description, append=False, activity_type="CALL_COMPLETED"):
        db = self.Session()
        try:
            _upsert_call_activity(
                db,
                lead_id=self.lead_id,
                call_log_id=call_log_id,
                performed_by=None,
                activity_type=activity_type,
                description=description,
                append=append,
            )
            db.commit()
        finally:
            db.close()

    def test_repeated_cdr_events_keep_one_timeline_row(self):
        status_line = (
            f"{CALL_ACTIVITY_PREFIX} Status=ANSWERED (COMPLETED), "
            "Duration=95s, Agent=Agent. Recording: N/A"
        )
        self.upsert(501, status_line)

        refreshed = (
            f"{CALL_ACTIVITY_PREFIX} Status=COMPLETED (COMPLETED), "
            "Duration=95s, Agent=Agent. Recording: attached"
        )
        self.upsert(501, refreshed)

        rows = self.activities(501)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].description, refreshed)

    def test_disposition_note_survives_a_later_cdr_refresh(self):
        self.upsert(
            502,
            (
                f"{CALL_ACTIVITY_PREFIX} Status=ANSWERED (COMPLETED), "
                "Duration=60s, Agent=Agent. Recording: N/A"
            ),
        )
        self.upsert(
            502,
            (
                "Call completed (OUTBOUND). Lead status: CONTACTED. "
                "Category: CRM. Notes: Customer wants a callback tomorrow."
            ),
            append=True,
            activity_type="CALL",
        )

        self.upsert(
            502,
            (
                f"{CALL_ACTIVITY_PREFIX} Status=COMPLETED (COMPLETED), "
                "Duration=60s, Agent=Agent. Recording: attached"
            ),
        )

        rows = self.activities(502)
        self.assertEqual(len(rows), 1)
        description = rows[0].description
        self.assertTrue(description.startswith(CALL_ACTIVITY_PREFIX))
        self.assertIn("Recording: attached", description)
        self.assertIn("Customer wants a callback tomorrow.", description)

    def test_different_calls_get_separate_timeline_rows(self):
        self.upsert(503, f"{CALL_ACTIVITY_PREFIX} Status=COMPLETED. Recording: N/A")
        self.upsert(504, f"{CALL_ACTIVITY_PREFIX} Status=COMPLETED. Recording: N/A")

        self.assertEqual(len(self.activities(503)), 1)
        self.assertEqual(len(self.activities(504)), 1)

    def test_legacy_loopback_recording_is_hidden_when_serialized(self):
        db = self.Session()
        try:
            activity = LeadActivity(
                lead_id=self.lead_id,
                activity_type="CALL_COMPLETED",
                related_entity_type="CALL",
                related_entity_id=505,
                description=(
                    f"{CALL_ACTIVITY_PREFIX} Status=COMPLETED. "
                    "Recording: http://127.0.0.1/audio/2026-10-31/call-505.wav"
                ),
            )
            db.add(activity)
            db.commit()
            db.refresh(activity)
            payload = activity.to_dict()
        finally:
            db.close()

        self.assertNotIn("127.0.0.1", payload["description"])
        self.assertNotIn("localhost", payload["description"])
        self.assertIn("recording (legacy storage path)", payload["description"])

    def test_normal_activity_descriptions_are_not_rewritten(self):
        db = self.Session()
        try:
            activity = LeadActivity(
                lead_id=self.lead_id,
                activity_type="NOTE_ADDED",
                description="Customer prefers email over phone.",
            )
            db.add(activity)
            db.commit()
            db.refresh(activity)
            self.assertEqual(
                activity.to_dict()["description"],
                "Customer prefers email over phone.",
            )
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
