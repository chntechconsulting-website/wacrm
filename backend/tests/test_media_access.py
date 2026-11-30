"""Tenant-bound file access matrix for non-recording uploads.

The public static mount is intentionally gone. Every protected upload must be
requested through a signed ``/api/media/...`` URL that binds the exact file path
and tenant to the caller who was authorised to see it.
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath("backend"))

import models  # noqa: F401 - registers every model on Base.metadata
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from config import settings
from database import Base, get_db
from main import app
from models.employee import Employee
from models.support import SupportInteraction
from models.workflow import FinanceHandoff
from services.media_signing import (
    canonical_upload_path,
    sign_media_url,
    sign_media_urls_in_text,
)


class MediaAccessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.old_upload_dir = settings.UPLOAD_DIR
        settings.UPLOAD_DIR = cls.temp_dir.name

        cls.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=cls.engine)
        cls.Session = sessionmaker(
            bind=cls.engine, autoflush=False, autocommit=False
        )

        def override_db():
            db = cls.Session()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_db
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        app.dependency_overrides.pop(get_db, None)
        cls.client.close()
        Base.metadata.drop_all(bind=cls.engine)
        cls.engine.dispose()
        settings.UPLOAD_DIR = cls.old_upload_dir
        cls.temp_dir.cleanup()

    def setUp(self):
        db = self.Session()
        try:
            for model in (
                Employee,
                SupportInteraction,
                FinanceHandoff,
            ):
                db.query(model).delete()
            db.commit()

            db.add_all(
                [
                    Employee(
                        id=101,
                        name="Tenant A employee",
                        email="employee-a@example.com",
                        username="employee-a",
                        role="SALES_EXECUTIVE",
                        tenant_id="tnt_a",
                    ),
                    Employee(
                        id=201,
                        name="Tenant B employee",
                        email="employee-b@example.com",
                        username="employee-b",
                        role="SALES_EXECUTIVE",
                        tenant_id="tnt_b",
                    ),
                    SupportInteraction(
                        id=301,
                        customer_id=1,
                        interaction_type="MANUAL",
                        handling_employee_id=101,
                        created_by_employee_id=101,
                        tenant_id="tnt_a",
                    ),
                    SupportInteraction(
                        id=302,
                        customer_id=2,
                        interaction_type="MANUAL",
                        handling_employee_id=201,
                        created_by_employee_id=201,
                        tenant_id="tnt_b",
                    ),
                    FinanceHandoff(
                        id=401,
                        lead_id=1,
                        customer_id=1,
                        customer_name="Tenant A customer",
                        tenant_id="tnt_a",
                    ),
                    FinanceHandoff(
                        id=402,
                        lead_id=2,
                        customer_id=2,
                        customer_name="Tenant B customer",
                        tenant_id="tnt_b",
                    ),
                ]
            )
            db.commit()
        finally:
            db.close()

        self.files = {
            "/uploads/profiles/101/avatar.png": ("image/png", b"\x89PNG\r\n\x1a\nA"),
            "/uploads/field_visits/101/board.jpg": ("image/jpeg", b"\xff\xd8\xff\xe0B"),
            "/uploads/support_interactions/301/note.txt": ("text/plain", b"support"),
            "/uploads/finance_payment_proofs/401/proof.pdf": (
                "application/pdf",
                b"%PDF-1.4 proof",
            ),
        }
        root = os.path.abspath(settings.UPLOAD_DIR)
        for path, (_media_type, content) in self.files.items():
            target = os.path.join(root, *path.replace("/uploads/", "").split("/"))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as handle:
                handle.write(content)

    def test_unsigned_public_upload_paths_are_blocked(self):
        for path in self.files:
            response = self.client.get(path)
            self.assertEqual(response.status_code, 404, (path, response.text))
            self.assertEqual(response.json(), {"detail": "Not Found"})

    def test_signed_urls_serve_the_same_file_for_each_category(self):
        for path, (media_type, content) in self.files.items():
            signed = sign_media_url(path, "tnt_a")
            self.assertTrue(signed.startswith("/api/media/"), signed)
            self.assertIn("sig=", signed)

            response = self.client.get(signed)
            self.assertEqual(response.status_code, 200, (path, response.text))
            self.assertTrue(
                response.headers["content-type"].startswith(media_type),
                response.headers["content-type"],
            )
            self.assertEqual(response.content, content)

            ranged = self.client.get(signed, headers={"Range": "bytes=0-1"})
            self.assertEqual(ranged.status_code, 206, ranged.text)
            self.assertEqual(ranged.content, content[:2])

    def test_signature_is_bound_to_path_and_tenant(self):
        signed_a = sign_media_url(
            "/uploads/profiles/101/avatar.png", "tnt_a"
        )

        # Same token, different path.
        moved = signed_a.replace("/profiles/101/", "/support_interactions/301/")
        self.assertEqual(self.client.get(moved).status_code, 404)

        # A token minted for tenant B cannot read tenant A's owner row, even
        # when the path itself is unchanged.
        foreign = sign_media_url(
            "/uploads/profiles/101/avatar.png", "tnt_b"
        )
        self.assertEqual(self.client.get(foreign).status_code, 404)

        # Tampered and expired tokens are rejected.
        self.assertEqual(
            self.client.get(signed_a.replace("sig=", "sig=x", 1)).status_code,
            404,
        )
        expired = sign_media_url(
            "/uploads/profiles/101/avatar.png", "tnt_a", ttl_seconds=-1
        )
        self.assertEqual(self.client.get(expired).status_code, 404)

    def test_recordings_and_non_protected_uploads_never_sign(self):
        self.assertEqual(
            sign_media_url("/uploads/recordings/1/call.mp3", "tnt_a"),
            "/uploads/recordings/1/call.mp3",
        )
        self.assertEqual(
            sign_media_url("/uploads/otp-log.txt", "tnt_a"),
            "/uploads/otp-log.txt",
        )
        self.assertEqual(
            self.client.get("/uploads/recordings/1/call.mp3").status_code,
            404,
        )
        self.assertEqual(
            self.client.get("/api/media/recordings/1/call.mp3").status_code,
            404,
        )

    def test_canonical_path_accepts_signed_round_trip_and_rejects_traversal(self):
        signed = sign_media_url(
            "/uploads/finance_payment_proofs/401/proof.pdf", "tnt_a"
        )
        self.assertEqual(
            canonical_upload_path(signed),
            "/uploads/finance_payment_proofs/401/proof.pdf",
        )
        self.assertIsNone(
            canonical_upload_path("/uploads/profiles/101/../../secret.png")
        )
        self.assertIsNone(
            canonical_upload_path("/uploads/recordings/1/call.mp3")
        )
        # Ingest accepts an absolute legacy URL but stores only the path.
        self.assertEqual(
            canonical_upload_path(
                "https://example.com/uploads/profiles/101/a.png"
            ),
            "/uploads/profiles/101/a.png",
        )

    def test_text_helper_signs_only_protected_urls(self):
        text = (
            '{"photo":"/uploads/profiles/101/avatar.png",'
            '"recording":"/uploads/recordings/1/call.mp3",'
            '"external":"https://example.com/uploads/profiles/9/a.png"}'
        )
        signed, changed = sign_media_urls_in_text(text, "tnt_a")
        self.assertTrue(changed)
        self.assertIn("/api/media/profiles/101/avatar.png?sig=", signed)
        self.assertIn("/uploads/recordings/1/call.mp3", signed)
        # External URLs are left untouched: their host is not this CRM.
        self.assertIn("https://example.com/uploads/profiles/9/a.png", signed)


if __name__ == "__main__":
    unittest.main()
