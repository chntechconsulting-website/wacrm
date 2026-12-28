import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models  # noqa: F401  (register every table on Base.metadata)
from config import settings
from database import Base, get_db
from main import app
from models.call_log import CallLog
from models.employee import Employee
from models.integration import IntegrationConfig
from models.user import User
from routers.ivr import (
    MAX_RECORDING_BYTES,
    RECORDING_STATUS_AVAILABLE,
    RECORDING_STATUS_UNAVAILABLE,
    _absolute_media_url,
    _canonical_recording_status,
    _looks_like_audio,
    _safe_recording_extension,
)
from services.auth import get_current_user
from services.doocti_recording_service import DooctiRecordingService
from services.tenant_context import tenant_of
from services.tenant_storage import resolve_stored_upload
from utils.timezone import get_ist_now


class TestMobileRecordingHelpers(unittest.TestCase):
    def test_rejects_text_and_accepts_common_audio_headers(self):
        self.assertFalse(_looks_like_audio(b"<html>not audio</html>"))
        self.assertFalse(_looks_like_audio(b""))

        self.assertTrue(_looks_like_audio(b"ID3" + b"\x00" * 20))
        self.assertTrue(_looks_like_audio(b"RIFF\x24\x00\x00\x00WAVEfmt "))
        self.assertTrue(_looks_like_audio(b"OggS" + b"\x00" * 20))
        self.assertTrue(_looks_like_audio(b"#!AMR\n" + b"\x00" * 20))
        self.assertTrue(_looks_like_audio(b"\x00\x00\x00\x18ftypM4A " + b"\x00" * 8))
        self.assertTrue(_looks_like_audio(b"\xff\xfb\x90\x64" + b"\x00" * 20))

    def test_extension_is_derived_from_name_or_mime(self):
        self.assertEqual(_safe_recording_extension("Call 12.MP3", None), ".mp3")
        self.assertEqual(_safe_recording_extension("recording", "audio/mp4"), ".m4a")
        self.assertEqual(_safe_recording_extension("voice.wav", "audio/wav"), ".wav")
        self.assertIsNone(_safe_recording_extension("notes.txt", "text/plain"))

    def test_synced_is_a_legacy_alias_for_available(self):
        self.assertEqual(
            _canonical_recording_status("SYNCED"),
            RECORDING_STATUS_AVAILABLE,
        )
        self.assertEqual(
            _canonical_recording_status("recording_available"),
            RECORDING_STATUS_AVAILABLE,
        )

    def test_local_media_paths_become_absolute(self):
        url = _absolute_media_url("/uploads/recordings/42/call.mp3")
        self.assertTrue(url.startswith("https://"))
        self.assertTrue(url.endswith("/api/ivr/media/recordings/42/call.mp3"))
        self.assertEqual(
            _absolute_media_url("https://storage.example.com/call.mp3"),
            "https://storage.example.com/call.mp3",
        )
        legacy = _absolute_media_url(
            "https://www.wapluscrm.in/uploads/recordings/42/call.m4a"
        )
        self.assertEqual(
            legacy,
            "https://www.wapluscrm.in/api/ivr/media/recordings/42/call.m4a",
        )

    def test_mobile_calls_never_probe_doocti_storage(self):
        mobile = CallLog(
            provider="MOBILE_SIM",
            provider_call_id="SIM_123",
            call_status="COMPLETED",
            duration_seconds=30,
        )
        direct = CallLog(
            provider="DIRECT_DIAL",
            provider_call_id="SIM_124",
            call_status="COMPLETED",
            duration_seconds=30,
        )
        self.assertIsNone(
            DooctiRecordingService.match_recording_for_call(mobile, db=None)
        )
        self.assertIsNone(
            DooctiRecordingService.match_recording_for_call(direct, db=None)
        )

    def test_upload_limit_is_documented(self):
        self.assertEqual(MAX_RECORDING_BYTES, 25 * 1024 * 1024)

    def test_recording_signature_stays_stable_between_reads(self):
        """A polling page must get the same URL, not a new token every 4s.

        Call Logs refreshes continuously; a new `sig` on every response changed
        the <audio> src and restarted playback (endless "Loading Audio").
        """
        from routers.ivr import _decode_recording_signature, _sign_managed_recording_url

        call = CallLog(id=4242)
        url = "https://www.wapluscrm.in/api/ivr/media/recordings/4242/call.mp3"
        first = _sign_managed_recording_url(url, call)
        second = _sign_managed_recording_url(url, call)
        self.assertEqual(first, second)

        payload = _decode_recording_signature(first.split("sig=", 1)[1])
        self.assertIsNotNone(payload)
        self.assertEqual(payload["call_id"], 4242)
        self.assertEqual(payload["scope"], "call_recording")


class TestMobileRecordingUpload(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.old_upload_dir = settings.UPLOAD_DIR
        settings.UPLOAD_DIR = cls.temp_dir.name

        db_path = os.path.join(cls.temp_dir.name, "recording_test.db")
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
            id=1, role="ADMIN", username="admin", tenant_id=None
        )
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        app.dependency_overrides.clear()
        settings.UPLOAD_DIR = cls.old_upload_dir
        cls.engine.dispose()
        cls.temp_dir.cleanup()

    def setUp(self):
        db = self.Session()
        db.query(CallLog).delete()
        db.commit()
        self.call = CallLog(
            provider="MOBILE_SIM",
            provider_call_id="SIM_TEST_RECORDING",
            from_number="+919876543210",
            to_number="+919876543211",
            call_status="COMPLETED",
            call_direction="OUTBOUND",
            duration_seconds=30,
        )
        db.add(self.call)
        db.commit()
        db.refresh(self.call)
        self.call_id = self.call.id
        db.close()

    def _audio_bytes(self):
        return b"ID3" + b"\x00" * 4096

    def test_upload_links_verified_audio(self):
        from urllib.parse import urlparse

        response = self.client.post(
            f"/api/ivr/calls/{self.call_id}/recording",
            files={"file": ("call.mp3", self._audio_bytes(), "audio/mpeg")},
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        parsed = urlparse(data["recording_url"])
        self.assertTrue(parsed.path.endswith(".mp3"))
        self.assertIn("sig=", parsed.query)
        self.assertEqual(data["recording_status"], "AVAILABLE")
        self.assertEqual(data["call_source"], "MOBILE")
        self.assertIsNone(data["native_call_reference"])
        self.assertEqual(data["recording_source"], "UPLOAD")

        db = self.Session()
        call = db.query(CallLog).filter(CallLog.id == self.call_id).first()
        stored = call.recording_url
        db.close()
        self.assertTrue(stored.startswith(f"/uploads/recordings/{self.call_id}/"))

    def test_uploaded_recording_is_playable_via_api_media_route(self):
        from urllib.parse import urlparse

        response = self.client.post(
            f"/api/ivr/calls/{self.call_id}/recording",
            files={"file": ("call-play.mp3", self._audio_bytes(), "audio/mpeg")},
        )
        self.assertEqual(response.status_code, 200, response.text)
        url = response.json()["recording_url"]
        path = urlparse(url).path
        self.assertIn(f"/api/ivr/media/recordings/{self.call_id}/", path)

        media = self.client.get(url)
        self.assertEqual(media.status_code, 200, media.text)
        self.assertEqual(media.headers["content-type"], "audio/mpeg")
        self.assertEqual(media.content, self._audio_bytes())

        ranged = self.client.get(url, headers={"Range": "bytes=0-9"})
        self.assertEqual(ranged.status_code, 206, ranged.text)
        self.assertEqual(ranged.content, self._audio_bytes()[:10])

    def test_public_uploads_path_cannot_serve_recordings(self):
        """The public /uploads path must never bypass the signed media route.

        The uploaded file exists under the upload root and is returned by the
        signed API route, while the same stored path under /uploads fails
        closed. There is no static mount left to serve it.
        """
        from urllib.parse import urlparse

        response = self.client.post(
            f"/api/ivr/calls/{self.call_id}/recording",
            files={"file": ("mount-check.mp3", self._audio_bytes(), "audio/mpeg")},
        )
        self.assertEqual(response.status_code, 200, response.text)
        signed_url = response.json()["recording_url"]

        db = self.Session()
        try:
            stored_path = urlparse(
                db.query(CallLog)
                .filter(CallLog.id == self.call_id)
                .one()
                .recording_url
            ).path
        finally:
            db.close()
        self.assertTrue(
            stored_path.startswith(f"/uploads/recordings/{self.call_id}/"),
            stored_path,
        )

        public = self.client.get(stored_path)
        self.assertEqual(public.status_code, 404, public.text)
        # The explicit fail-closed route handles the path; no static file
        # response (which would be plain text) is produced.
        self.assertIn("application/json", public.headers["content-type"])

        signed = self.client.get(signed_url)
        self.assertEqual(signed.status_code, 200, signed.text)
        self.assertEqual(signed.content, self._audio_bytes())

    def test_media_route_requires_a_tenant_bound_signature(self):
        response = self.client.post(
            f"/api/ivr/calls/{self.call_id}/recording",
            files={"file": ("signed.mp3", self._audio_bytes(), "audio/mpeg")},
        )
        self.assertEqual(response.status_code, 200, response.text)
        signed_url = response.json()["recording_url"]

        unsigned = self.client.get(
            f"/api/ivr/media/recordings/{self.call_id}/signed.mp3"
        )
        self.assertEqual(unsigned.status_code, 403)

        tampered = self.client.get(
            signed_url.replace(f"/{self.call_id}/", "/999999/")
        )
        self.assertEqual(tampered.status_code, 403)

    def test_media_route_hides_unknown_and_unsafe_paths(self):
        missing = self.client.get(
            f"/api/ivr/media/recordings/{self.call_id}/missing.mp3"
        )
        self.assertEqual(missing.status_code, 403)
        unsafe = self.client.get(
            f"/api/ivr/media/recordings/{self.call_id}/..%2Fsecret.mp3"
        )
        self.assertIn(unsafe.status_code, (403, 404))

    def test_upload_rejects_non_audio(self):
        response = self.client.post(
            f"/api/ivr/calls/{self.call_id}/recording",
            files={"file": ("notes.mp3", b"<html>" + b"x" * 4096, "audio/mpeg")},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("not a supported audio", response.text)

    def test_upload_marks_device_source(self):
        response = self.client.post(
            f"/api/ivr/calls/{self.call_id}/recording",
            data={
                "source": "DEVICE",
                "consent": "true",
                "duration_seconds": "30",
            },
            files={"file": ("call-device.mp3", self._audio_bytes(), "audio/mpeg")},
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["recording_source"], "DEVICE")
        self.assertEqual(data["recording_status"], "AVAILABLE")
        self.assertEqual(data["recording_duration_seconds"], 30)
        self.assertIsNotNone(data["recording_consent_at"])
        self.assertIsNotNone(data["recording_verified_at"])
        self.assertEqual(len(data["recording_checksum"]), 64)

    def test_device_upload_requires_explicit_consent(self):
        response = self.client.post(
            f"/api/ivr/calls/{self.call_id}/recording",
            data={"source": "DEVICE", "duration_seconds": "30"},
            files={"file": ("call-device.mp3", self._audio_bytes(), "audio/mpeg")},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("consent is required", response.text)

    def test_device_upload_requires_actual_duration(self):
        response = self.client.post(
            f"/api/ivr/calls/{self.call_id}/recording",
            data={"source": "DEVICE", "consent": "true"},
            files={"file": ("call-device.mp3", self._audio_bytes(), "audio/mpeg")},
        )
        self.assertEqual(response.status_code, 422)
        self.assertIn("duration is required", response.text)

    def test_device_upload_rejects_wrong_duration(self):
        response = self.client.post(
            f"/api/ivr/calls/{self.call_id}/recording",
            data={
                "source": "DEVICE",
                "consent": "true",
                "duration_seconds": "5",
            },
            files={"file": ("wrong-call.mp3", self._audio_bytes(), "audio/mpeg")},
        )
        self.assertEqual(response.status_code, 422)
        self.assertIn("does not match", response.text)

        db = self.Session()
        call = db.query(CallLog).filter(CallLog.id == self.call_id).first()
        self.assertEqual(call.recording_status, "VERIFICATION_FAILED")
        self.assertIsNone(call.recording_url)
        db.close()

    def test_reuploading_identical_bytes_is_idempotent(self):
        from urllib.parse import urlparse

        first = self.client.post(
            f"/api/ivr/calls/{self.call_id}/recording",
            files={"file": ("call.mp3", self._audio_bytes(), "audio/mpeg")},
        )
        self.assertEqual(first.status_code, 200, first.text)
        second = self.client.post(
            f"/api/ivr/calls/{self.call_id}/recording",
            files={"file": ("call-copy.mp3", self._audio_bytes(), "audio/mpeg")},
        )
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(
            urlparse(first.json()["recording_url"]).path,
            urlparse(second.json()["recording_url"]).path,
        )
        self.assertEqual(second.json()["recording_status"], "AVAILABLE")

    def test_recording_status_can_be_reported_but_not_forced_available(self):
        response = self.client.post(
            f"/api/ivr/calls/{self.call_id}/recording-status",
            json={"status": "PENDING_SYNC", "detail": "Waiting for device file"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["recording_status"], "PENDING_SYNC")

        response = self.client.post(
            f"/api/ivr/calls/{self.call_id}/recording-status",
            json={"status": "UPLOAD_FAILED", "detail": "Network error"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["recording_status"], "UPLOAD_FAILED")

        response = self.client.post(
            f"/api/ivr/calls/{self.call_id}/recording-status",
            json={"status": "AVAILABLE"},
        )
        self.assertEqual(response.status_code, 400)

    def test_verified_recording_cannot_be_marked_failed(self):
        upload = self.client.post(
            f"/api/ivr/calls/{self.call_id}/recording",
            files={"file": ("call.mp3", self._audio_bytes(), "audio/mpeg")},
        )
        self.assertEqual(upload.status_code, 200, upload.text)

        response = self.client.post(
            f"/api/ivr/calls/{self.call_id}/recording-status",
            json={"status": "UPLOAD_FAILED"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["recording_status"], "AVAILABLE")

    def test_ready_upload_persists_metadata_and_survives_repeated_refresh(self):
        audio = self._audio_bytes()
        expected_checksum = hashlib.sha256(audio).hexdigest()
        upload = self.client.post(
            f"/api/ivr/calls/{self.call_id}/recording",
            files={"file": ("call-ready.mp3", audio, "audio/mpeg")},
        )
        self.assertEqual(upload.status_code, 200, upload.text)
        uploaded = upload.json()
        self.assertEqual(uploaded["recording_status"], RECORDING_STATUS_AVAILABLE)
        self.assertEqual(uploaded["recording_state"], "Ready")
        self.assertTrue(uploaded["recording_available"])
        self.assertEqual(uploaded["recording_file_size_bytes"], len(audio))
        self.assertEqual(uploaded["recording_version"], expected_checksum)
        self.assertEqual(uploaded["recording_checksum"], expected_checksum)

        db = self.Session()
        call = db.query(CallLog).filter(CallLog.id == self.call_id).one()
        self.assertEqual(call.recording_status, RECORDING_STATUS_AVAILABLE)
        self.assertEqual(call.recording_file_size_bytes, len(audio))
        self.assertEqual(call.recording_version, expected_checksum)
        self.assertIsNotNone(call.recording_verified_at)
        self.assertIsNotNone(call.recording_checksum)
        db.close()

        with mock.patch.object(
            DooctiRecordingService,
            "match_recording_for_call",
            side_effect=AssertionError("verified recording must not be re-probed"),
        ) as probe:
            for params in (
                None,
                {"page": 1, "limit": 10, "call_status": "COMPLETED", "direction": "OUTBOUND"},
            ):
                listed = self.client.get("/api/ivr/calls", params=params)
                self.assertEqual(listed.status_code, 200, listed.text)
                item = next(
                    row for row in listed.json()["items"] if row["id"] == self.call_id
                )
                self.assertEqual(item["recording_status"], RECORDING_STATUS_AVAILABLE)
                self.assertEqual(item["recording_state"], "Ready")
                self.assertTrue(item["recording_available"])
                self.assertEqual(item["recording_url"], uploaded["recording_url"])
                self.assertEqual(
                    item["recording_version"], uploaded["recording_version"]
                )
                self.assertEqual(
                    item["recording_file_size_bytes"], len(audio)
                )

            detail = self.client.get(f"/api/ivr/calls/{self.call_id}")
            self.assertEqual(detail.status_code, 200, detail.text)
            self.assertEqual(detail.json()["recording_state"], "Ready")
            self.assertTrue(detail.json()["recording_available"])
            self.assertEqual(
                detail.json()["recording_url"], uploaded["recording_url"]
            )
            probe.assert_not_called()

    def test_missing_managed_file_reports_unavailable_and_media_404(self):
        upload = self.client.post(
            f"/api/ivr/calls/{self.call_id}/recording",
            files={"file": ("disappears.mp3", self._audio_bytes(), "audio/mpeg")},
        )
        self.assertEqual(upload.status_code, 200, upload.text)
        signed_url = upload.json()["recording_url"]

        db = self.Session()
        call = db.query(CallLog).filter(CallLog.id == self.call_id).one()
        stored_path = call.recording_url
        tenant = tenant_of(call)
        db.close()
        filename = Path(urlparse(stored_path).path).name
        target = resolve_stored_upload(
            "recordings", self.call_id, filename, tenant
        )
        self.assertIsNotNone(target)
        target.unlink()

        with mock.patch.object(
            DooctiRecordingService,
            "match_recording_for_call",
            side_effect=AssertionError("missing managed file must not probe provider"),
        ) as probe:
            detail = self.client.get(f"/api/ivr/calls/{self.call_id}")
            self.assertEqual(detail.status_code, 200, detail.text)
            data = detail.json()
            self.assertEqual(data["recording_status"], RECORDING_STATUS_UNAVAILABLE)
            self.assertEqual(data["recording_state"], "Unavailable")
            self.assertFalse(data["recording_available"])
            self.assertIsNone(data["recording_url"])

            listed = self.client.get("/api/ivr/calls")
            self.assertEqual(listed.status_code, 200, listed.text)
            item = next(
                row for row in listed.json()["items"] if row["id"] == self.call_id
            )
            self.assertEqual(item["recording_status"], RECORDING_STATUS_UNAVAILABLE)
            self.assertEqual(item["recording_state"], "Unavailable")
            self.assertFalse(item["recording_available"])
            self.assertIsNone(item["recording_url"])

            media = self.client.get(signed_url)
            self.assertEqual(media.status_code, 404, media.text)
            probe.assert_not_called()

    def test_managed_media_supports_private_cache_etag_304_and_range(self):
        audio = b"ID3" + bytes(range(1, 201)) * 32
        upload = self.client.post(
            f"/api/ivr/calls/{self.call_id}/recording",
            files={"file": ("cache-headers.mp3", audio, "audio/mpeg")},
        )
        self.assertEqual(upload.status_code, 200, upload.text)
        parts = urlparse(upload.json()["recording_url"])
        media_url = parts.path + (f"?{parts.query}" if parts.query else "")

        first = self.client.get(media_url)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.content, audio)
        self.assertEqual(first.headers.get("content-type"), "audio/mpeg")
        self.assertEqual(
            first.headers.get("cache-control"), "private, max-age=86400"
        )
        self.assertEqual(first.headers.get("accept-ranges"), "bytes")
        etag = first.headers.get("etag")
        self.assertTrue(etag and etag.startswith('"') and etag.endswith('"'))

        conditional = self.client.get(
            media_url, headers={"If-None-Match": etag}
        )
        self.assertEqual(conditional.status_code, 304, conditional.text)
        self.assertEqual(conditional.content, b"")
        self.assertEqual(conditional.headers.get("etag"), etag)
        self.assertEqual(
            conditional.headers.get("cache-control"), "private, max-age=86400"
        )

        ranged = self.client.get(media_url, headers={"Range": "bytes=10-29"})
        self.assertEqual(ranged.status_code, 206, ranged.text)
        self.assertEqual(ranged.content, audio[10:30])
        self.assertEqual(
            ranged.headers.get("content-range"), f"bytes 10-29/{len(audio)}"
        )
        self.assertEqual(
            ranged.headers.get("cache-control"), "private, max-age=86400"
        )
        self.assertEqual(ranged.headers.get("etag"), etag)

    def test_verified_recording_without_audio_is_unavailable_not_probed(self):
        db = self.Session()
        ended_at = get_ist_now()
        call = CallLog(
            provider="DOOCTI",
            provider_call_id="1793333301.131253899",
            from_number="1282",
            to_number="9876543210",
            call_status="COMPLETED",
            call_direction="OUTBOUND",
            duration_seconds=30,
            started_at=ended_at,
            ended_at=ended_at,
            recording_status=RECORDING_STATUS_AVAILABLE,
            recording_verified_at=ended_at,
        )
        db.add(call)
        db.commit()
        db.refresh(call)
        verified_call_id = call.id
        db.close()

        with mock.patch.object(
            DooctiRecordingService,
            "match_recording_for_call",
            side_effect=AssertionError("verified recording must not be re-probed"),
        ) as probe:
            detail = self.client.get(f"/api/ivr/calls/{verified_call_id}")
            self.assertEqual(detail.status_code, 200, detail.text)
            data = detail.json()
            self.assertEqual(data["recording_status"], RECORDING_STATUS_UNAVAILABLE)
            self.assertEqual(data["recording_state"], "Unavailable")
            self.assertFalse(data["recording_available"])
            self.assertIsNone(data["recording_url"])

            listed = self.client.get("/api/ivr/calls")
            self.assertEqual(listed.status_code, 200, listed.text)
            item = next(
                row
                for row in listed.json()["items"]
                if row["id"] == verified_call_id
            )
            self.assertEqual(item["recording_status"], RECORDING_STATUS_UNAVAILABLE)
            self.assertEqual(item["recording_state"], "Unavailable")
            self.assertFalse(item["recording_available"])
            self.assertIsNone(item["recording_url"])
            probe.assert_not_called()

    def test_upload_rejects_non_mobile_call(self):
        db = self.Session()
        doocti = CallLog(
            provider="DOOCTI",
            provider_call_id="DOOCTI_TEST_RECORDING",
            from_number="1282",
            to_number="+919876543210",
            call_status="COMPLETED",
            duration_seconds=30,
        )
        db.add(doocti)
        db.commit()
        doocti_id = doocti.id
        db.close()

        response = self.client.post(
            f"/api/ivr/calls/{doocti_id}/recording",
            files={"file": ("call.mp3", self._audio_bytes(), "audio/mpeg")},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("only be attached to Mobile SIM", response.text)


if __name__ == "__main__":
    unittest.main()
