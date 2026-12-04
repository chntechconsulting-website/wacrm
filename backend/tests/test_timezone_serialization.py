"""Trust tests for UTC activity and audit timestamps.

``LeadActivity`` and ``AuditLog`` store ``datetime.utcnow`` values without a
timezone. Serialising them that way makes JavaScript parse them as local time,
which moved every activity and audit event by the browser's UTC offset. The API
now emits an explicit UTC designator; the frontend renders it in IST with a
label.
"""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from models.activity import LeadActivity  # noqa: E402
from schemas.user import AuditLogOut  # noqa: E402
from utils.timezone import iso_utc  # noqa: E402


class UtcTimestampSerializationTests(unittest.TestCase):
    def test_naive_utc_is_serialised_with_an_explicit_designator(self):
        self.assertEqual(
            iso_utc(datetime(2026, 12, 3, 6, 45)),
            "2026-12-03T06:45:00Z",
        )

    def test_aware_timestamps_are_converted_to_utc(self):
        ist = timezone(timedelta(hours=5, minutes=30))
        self.assertEqual(
            iso_utc(datetime(2026, 12, 3, 12, 15, tzinfo=ist)),
            "2026-12-03T06:45:00Z",
        )

    def test_none_stays_none(self):
        self.assertIsNone(iso_utc(None))

    def test_activity_payload_carries_utc(self):
        activity = LeadActivity(
            activity_type="NOTE_ADDED",
            description="Timezone fixture",
            created_at=datetime(2026, 12, 3, 6, 45),
        )
        self.assertEqual(
            activity.to_dict()["created_at"],
            "2026-12-03T06:45:00Z",
        )

    def test_audit_log_payload_carries_utc(self):
        log = AuditLogOut(
            id=1,
            action="LOGIN",
            created_at=datetime(2026, 12, 3, 6, 45),
        )
        self.assertEqual(
            log.model_dump(mode="json")["created_at"],
            "2026-12-03T06:45:00Z",
        )


if __name__ == "__main__":
    unittest.main()
