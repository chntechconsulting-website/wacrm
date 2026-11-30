"""Unit tests for the tenant upload storage resolver.

These tests do not move production files. They only prove the read/write path
selection, tenant validation and traversal rejection used by the upload routes.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.abspath("backend"))

from config import settings
from services.tenant_storage import (
    UnsafeUploadPath,
    canonical_upload_url,
    read_candidates,
    resolve_stored_upload,
    storage_directory_for_write,
    tenant_file_path,
    validate_tenant_id,
)


class TenantStorageResolverTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.previous_upload_dir = settings.UPLOAD_DIR
        self.previous_write = settings.TENANT_STORAGE_WRITE
        self.previous_dual = settings.TENANT_STORAGE_DUAL_READ
        settings.UPLOAD_DIR = self.temp_dir.name
        settings.TENANT_STORAGE_WRITE = "legacy"
        settings.TENANT_STORAGE_DUAL_READ = False
        self.root = Path(self.temp_dir.name)

    def tearDown(self):
        settings.UPLOAD_DIR = self.previous_upload_dir
        settings.TENANT_STORAGE_WRITE = self.previous_write
        settings.TENANT_STORAGE_DUAL_READ = self.previous_dual
        self.temp_dir.cleanup()

    def _write(self, relative: str, content: bytes) -> Path:
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return target

    def test_default_mode_keeps_the_legacy_tree(self):
        self.assertEqual(settings.TENANT_STORAGE_WRITE, "legacy")
        directory = storage_directory_for_write("profiles", 101, "tnt_a")
        self.assertEqual(directory, (self.root / "profiles" / "101").resolve())

        path = resolve_stored_upload(
            "profiles", 101, "avatar.png", "tnt_a"
        )
        self.assertIsNone(path)
        self._write("profiles/101/avatar.png", b"legacy")
        self.assertEqual(
            resolve_stored_upload("profiles", 101, "avatar.png", "tnt_a"),
            (self.root / "profiles" / "101" / "avatar.png").resolve(),
        )

    def test_tenant_write_uses_the_registered_tenant_tree(self):
        settings.TENANT_STORAGE_WRITE = "tenant"
        directory = storage_directory_for_write("field_visits", 55, "tnt_a")
        self.assertEqual(
            directory,
            (self.root / "tenants" / "tnt_a" / "field_visits" / "55").resolve(),
        )
        self.assertEqual(
            canonical_upload_url("field_visits", 55, "board.jpg"),
            "/uploads/field_visits/55/board.jpg",
        )

    def test_dual_read_prefers_the_tenant_copy(self):
        settings.TENANT_STORAGE_DUAL_READ = True
        self._write("profiles/101/avatar.png", b"legacy")
        self._write("tenants/tnt_a/profiles/101/avatar.png", b"tenant")

        candidates = read_candidates("profiles", 101, "avatar.png", "tnt_a")
        self.assertEqual(
            candidates,
            (
                (self.root / "tenants" / "tnt_a" / "profiles" / "101" / "avatar.png").resolve(),
                (self.root / "profiles" / "101" / "avatar.png").resolve(),
            ),
        )
        resolved = resolve_stored_upload("profiles", 101, "avatar.png", "tnt_a")
        self.assertEqual(resolved.read_bytes(), b"tenant")

    def test_dual_read_falls_back_to_legacy(self):
        settings.TENANT_STORAGE_DUAL_READ = True
        self._write("profiles/101/avatar.png", b"legacy")
        resolved = resolve_stored_upload("profiles", 101, "avatar.png", "tnt_a")
        self.assertEqual(resolved.read_bytes(), b"legacy")

    def test_tenant_mode_without_dual_read_ignores_legacy(self):
        settings.TENANT_STORAGE_WRITE = "tenant"
        settings.TENANT_STORAGE_DUAL_READ = False
        self._write("profiles/101/avatar.png", b"legacy")
        self.assertIsNone(
            resolve_stored_upload("profiles", 101, "avatar.png", "tnt_a")
        )

        tenant_path = tenant_file_path(
            "tnt_a", "profiles", 101, "avatar.png"
        )
        tenant_path.parent.mkdir(parents=True, exist_ok=True)
        tenant_path.write_bytes(b"tenant")
        self.assertEqual(
            resolve_stored_upload("profiles", 101, "avatar.png", "tnt_a"),
            tenant_path,
        )

    def test_unsafe_tenant_ids_and_paths_are_rejected(self):
        for tenant_id in ("", "../tnt_a", "tnt/a", "tnt\\a", ".", "x" * 65):
            with self.assertRaises(UnsafeUploadPath):
                validate_tenant_id(tenant_id)

        for filename in ("", "..", "../secret", "a/b", "a\\b", "a\x00b"):
            with self.assertRaises(UnsafeUploadPath):
                resolve_stored_upload("profiles", 101, filename, "tnt_a")

        with self.assertRaises(UnsafeUploadPath):
            storage_directory_for_write("profiles", 0, "tnt_a")
        with self.assertRaises(UnsafeUploadPath):
            storage_directory_for_write("unknown_category", 101, "tnt_a")

    def test_tenant_path_stays_under_the_upload_root(self):
        path = tenant_file_path(
            "tnt_a", "support_interactions", 301, "note.txt"
        )
        self.assertEqual(
            path,
            (
                self.root
                / "tenants"
                / "tnt_a"
                / "support_interactions"
                / "301"
                / "note.txt"
            ).resolve(),
        )


if __name__ == "__main__":
    unittest.main()
