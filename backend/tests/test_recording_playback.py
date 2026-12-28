"""Regression tests for provider-hosted call recording playback caching.

Provider recordings must play through the signed first-party media route and be
downloaded once into a server-local persistent cache. Repeated playback,
Call Logs polling, Range requests and conditional GETs must reuse that cached
file without re-downloading the provider object or re-probing the provider.
"""

import hashlib
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import quote, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import jwt
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models  # noqa: F401  (register every table on Base.metadata)
from config import settings
from database import Base, get_db
from main import app
from models.call_log import CallLog
from routers.ivr import (
    _EXTERNAL_CACHE_LOCKS,
    _EXTERNAL_RECORDING_SCOPE,
    _MAX_EXTERNAL_RECORDING_BYTES,
    _RECORDING_CACHE_CONTROL,
)
from services.auth import get_current_user
from services.doocti_recording_service import DooctiRecordingService
from services.recording_metadata import build_recording_version
from utils.timezone import get_ist_now


class FakeAudioResponse:
    def __init__(
        self,
        body,
        *,
        content_type="audio/mpeg",
        status_code=200,
        final_url=None,
        content_length=None,
    ):
        self._body = body
        self._offset = 0
        self.status = status_code
        self._final_url = final_url
        self.headers = {"Content-Type": content_type}
        if content_length is not None:
            self.headers["Content-Length"] = str(content_length)

    def geturl(self):
        return self._final_url

    def read(self, size=-1):
        if size is None or size < 0:
            size = len(self._body) - self._offset
        chunk = self._body[self._offset:self._offset + size]
        self._offset += len(chunk)
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class TestExternalRecordingPlayback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.old_upload_dir = settings.UPLOAD_DIR
        settings.UPLOAD_DIR = cls.temp_dir.name

        db_path = os.path.join(cls.temp_dir.name, "recording_playback_test.db")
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
            id=1,
            role="ADMIN",
            username="admin",
            department="ADMINISTRATION",
            tenant_id=settings.LEGACY_TENANT_ID,
            is_active=True,
        )
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        app.dependency_overrides.clear()
        settings.UPLOAD_DIR = cls.old_upload_dir
        cls.engine.dispose()
        cls.temp_dir.cleanup()

    def setUp(self):
        shutil.rmtree(
            Path(settings.UPLOAD_DIR) / "recording_cache", ignore_errors=True
        )
        _EXTERNAL_CACHE_LOCKS.clear()

        db = self.Session()
        db.query(CallLog).delete()
        db.commit()
        ended_at = get_ist_now()
        self.provider_call_id = "1793333301.131253801"
        self.media_url = (
            f"https://storage.example.com/doocti/{self.provider_call_id}.mp3"
        )
        self.audio = b"ID3" + bytes(range(1, 201)) * 21
        call = CallLog(
            provider="DOOCTI",
            provider_call_id=self.provider_call_id,
            from_number="1282",
            to_number="9876543210",
            call_status="COMPLETED",
            call_direction="OUTBOUND",
            duration_seconds=30,
            started_at=ended_at,
            ended_at=ended_at,
            recording_url=self.media_url,
            recording_id=self.provider_call_id,
            recording_duration_seconds=30,
            recording_source="DOOCTI",
        )
        db.add(call)
        db.commit()
        db.refresh(call)
        self.call_id = call.id
        db.close()

    def _signed_external_path(self):
        response = self.client.get(f"/api/ivr/calls/{self.call_id}")
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["recording_status"], "AVAILABLE")
        self.assertEqual(data["recording_state"], "Ready")
        self.assertTrue(data["recording_available"])
        signed_url = data["recording_url"]
        self.assertTrue(signed_url)
        self.assertNotIn("storage.example.com", signed_url)
        parts = urlparse(signed_url)
        self.assertIn(f"/api/ivr/media/external/{self.call_id}", parts.path)
        self.assertIn("sig=", parts.query)
        return signed_url, parts.path + f"?{parts.query}"

    def _cache_files(self):
        root = Path(settings.UPLOAD_DIR) / "recording_cache"
        if not root.exists():
            return []
        return [path for path in root.rglob("*") if path.is_file()]

    def _db_call(self, db):
        return db.query(CallLog).filter(CallLog.id == self.call_id).one()

    def _assert_call_not_marked_ready(self):
        db = self.Session()
        try:
            call = self._db_call(db)
            self.assertIsNone(call.recording_status)
            self.assertIsNone(call.recording_checksum)
            self.assertIsNone(call.recording_version)
            self.assertIsNone(call.recording_file_size_bytes)
        finally:
            db.close()

    def test_first_playback_caches_once_persists_metadata_and_reuses_cache(self):
        _signed_url, signed_path = self._signed_external_path()
        expected_checksum = hashlib.sha256(self.audio).hexdigest()
        expected_version = build_recording_version(
            self.media_url,
            self.provider_call_id,
            checksum=None,
            duration=30,
        )
        requests = []

        def fake_urlopen(request, timeout=20.0):
            requests.append(request.full_url)
            return FakeAudioResponse(self.audio)

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            first = self.client.get(signed_path)
            self.assertEqual(first.status_code, 200, first.text)
            self.assertEqual(first.content, self.audio)
            self.assertEqual(first.headers.get("content-type"), "audio/mpeg")
            self.assertEqual(
                first.headers.get("cache-control"), _RECORDING_CACHE_CONTROL
            )
            self.assertEqual(first.headers.get("accept-ranges"), "bytes")
            etag = first.headers.get("etag")
            self.assertTrue(etag and etag.startswith('"') and etag.endswith('"'))
            self.assertEqual(requests, [self.media_url])

            db = self.Session()
            try:
                call = self._db_call(db)
                self.assertEqual(call.recording_status, "AVAILABLE")
                self.assertEqual(call.recording_checksum, expected_checksum)
                self.assertEqual(call.recording_file_size_bytes, len(self.audio))
                self.assertEqual(call.recording_version, expected_version)
                self.assertIsNotNone(call.recording_verified_at)
                self.assertIsNone(call.recording_status_detail)
            finally:
                db.close()

            cache_files = self._cache_files()
            self.assertEqual(len(cache_files), 1)
            cached_file = cache_files[0]
            self.assertEqual(cached_file.suffix, ".mp3")
            self.assertEqual(cached_file.stat().st_size, len(self.audio))
            self.assertNotIn(".part", cached_file.name)
            self.assertIn(
                os.path.join("recording_cache", settings.LEGACY_TENANT_ID),
                str(cached_file),
            )

            second = self.client.get(signed_path)
            self.assertEqual(second.status_code, 200, second.text)
            self.assertEqual(second.content, self.audio)
            self.assertEqual(second.headers.get("etag"), etag)

            ranged = self.client.get(
                signed_path, headers={"Range": "bytes=0-9"}
            )
            self.assertEqual(ranged.status_code, 206, ranged.text)
            self.assertEqual(ranged.content, self.audio[:10])
            self.assertEqual(ranged.headers.get("etag"), etag)
            self.assertEqual(
                ranged.headers.get("cache-control"), _RECORDING_CACHE_CONTROL
            )

            conditional = self.client.get(
                signed_path, headers={"If-None-Match": etag}
            )
            self.assertEqual(conditional.status_code, 304, conditional.text)
            self.assertEqual(conditional.content, b"")
            self.assertEqual(conditional.headers.get("etag"), etag)
            self.assertEqual(
                conditional.headers.get("cache-control"),
                _RECORDING_CACHE_CONTROL,
            )
            self.assertEqual(requests, [self.media_url])

            with mock.patch.object(
                DooctiRecordingService,
                "match_recording_for_call",
                side_effect=AssertionError(
                    "verified recording must not be re-probed"
                ),
            ) as probe:
                refreshed_urls = set()
                for _ in range(3):
                    listed = self.client.get("/api/ivr/calls")
                    self.assertEqual(listed.status_code, 200, listed.text)
                    item = next(
                        row
                        for row in listed.json()["items"]
                        if row["id"] == self.call_id
                    )
                    self.assertEqual(item["recording_status"], "AVAILABLE")
                    self.assertEqual(item["recording_state"], "Ready")
                    self.assertTrue(item["recording_available"])
                    self.assertEqual(
                        item["recording_checksum"], expected_checksum
                    )
                    self.assertEqual(
                        item["recording_file_size_bytes"], len(self.audio)
                    )
                    self.assertEqual(
                        item["recording_version"], expected_version
                    )
                    self.assertIn(
                        f"/api/ivr/media/external/{self.call_id}",
                        urlparse(item["recording_url"]).path,
                    )
                    refreshed_urls.add(item["recording_url"])
                probe.assert_not_called()
                self.assertEqual(len(refreshed_urls), 1)

            self.assertEqual(requests, [self.media_url])
            self.assertEqual(self._cache_files(), [cached_file])

    def test_html_provider_response_is_rejected_without_cache_or_ready(self):
        _signed_url, signed_path = self._signed_external_path()
        requests = []

        def fake_urlopen(request, timeout=20.0):
            requests.append(request.full_url)
            return FakeAudioResponse(
                b"<html><body>login required</body></html>" + b"x" * 2048,
                content_type="text/html; charset=utf-8",
            )

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            response = self.client.get(signed_path)

        self.assertEqual(response.status_code, 502, response.text)
        self.assertEqual(requests, [self.media_url])
        self.assertEqual(self._cache_files(), [])
        self._assert_call_not_marked_ready()

    def test_non_audio_provider_payload_is_rejected_without_cache_or_ready(self):
        _signed_url, signed_path = self._signed_external_path()
        requests = []

        def fake_urlopen(request, timeout=20.0):
            requests.append(request.full_url)
            return FakeAudioResponse(
                b"<html>" + b"z" * 4096,
                content_type="audio/mpeg",
            )

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            response = self.client.get(signed_path)

        self.assertEqual(response.status_code, 502, response.text)
        self.assertEqual(requests, [self.media_url])
        self.assertEqual(self._cache_files(), [])
        self._assert_call_not_marked_ready()

    def test_off_origin_or_non_public_redirect_is_rejected_without_cache(self):
        _signed_url, signed_path = self._signed_external_path()
        for final_url in (
            "http://127.0.0.1/internal-secret.mp3",
            "http://169.254.169.254/latest/meta-data",
            "file:///etc/passwd",
        ):
            requests = []

            def fake_urlopen(request, timeout=20.0, _final_url=final_url):
                requests.append(request.full_url)
                return FakeAudioResponse(self.audio, final_url=_final_url)

            with self.subTest(final_url=final_url), mock.patch(
                "urllib.request.urlopen", fake_urlopen
            ):
                response = self.client.get(signed_path)
                self.assertEqual(response.status_code, 502, response.text)
                self.assertEqual(requests, [self.media_url])
                self.assertEqual(self._cache_files(), [])
                self._assert_call_not_marked_ready()

    def test_oversized_provider_content_length_is_rejected_without_cache(self):
        _signed_url, signed_path = self._signed_external_path()
        requests = []

        def fake_urlopen(request, timeout=20.0):
            requests.append(request.full_url)
            return FakeAudioResponse(
                self.audio,
                content_length=_MAX_EXTERNAL_RECORDING_BYTES + 1,
            )

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            response = self.client.get(signed_path)

        self.assertEqual(response.status_code, 502, response.text)
        self.assertEqual(requests, [self.media_url])
        self.assertEqual(self._cache_files(), [])
        self._assert_call_not_marked_ready()

    def test_external_playback_requires_valid_call_bound_signature(self):
        _signed_url, signed_path = self._signed_external_path()
        signed_parts = urlparse(signed_path)
        requests = []

        def fake_urlopen(request, timeout=20.0):
            requests.append(request.full_url)
            return FakeAudioResponse(self.audio)

        def encode_token(scope, call_id, tenant_id):
            return jwt.encode(
                {
                    "scope": scope,
                    "call_id": call_id,
                    "tenant_id": tenant_id,
                    "exp": int(time.time()) + 300,
                },
                settings.SECRET_KEY,
                algorithm=settings.ALGORITHM,
            )

        wrong_scope_token = encode_token(
            "call_recording", self.call_id, settings.LEGACY_TENANT_ID
        )
        wrong_tenant_token = encode_token(
            _EXTERNAL_RECORDING_SCOPE, self.call_id, "tnt_other"
        )
        external_scope_token = encode_token(
            _EXTERNAL_RECORDING_SCOPE, self.call_id, settings.LEGACY_TENANT_ID
        )

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            unsigned = self.client.get(
                f"/api/ivr/media/external/{self.call_id}"
            )
            self.assertEqual(unsigned.status_code, 403, unsigned.text)

            tampered = self.client.get(
                f"/api/ivr/media/external/{self.call_id + 1}"
                f"?{signed_parts.query}"
            )
            self.assertEqual(tampered.status_code, 403, tampered.text)

            wrong_scope = self.client.get(
                f"/api/ivr/media/external/{self.call_id}"
                f"?sig={quote(wrong_scope_token)}"
            )
            self.assertEqual(wrong_scope.status_code, 403, wrong_scope.text)

            wrong_tenant = self.client.get(
                f"/api/ivr/media/external/{self.call_id}"
                f"?sig={quote(wrong_tenant_token)}"
            )
            self.assertIn(wrong_tenant.status_code, (403, 404), wrong_tenant.text)

            managed_with_external_scope = self.client.get(
                f"/api/ivr/media/recordings/{self.call_id}/call.mp3"
                f"?sig={quote(external_scope_token)}"
            )
            self.assertEqual(
                managed_with_external_scope.status_code,
                403,
                managed_with_external_scope.text,
            )

        self.assertEqual(requests, [])
        self.assertEqual(self._cache_files(), [])


if __name__ == "__main__":
    unittest.main()
