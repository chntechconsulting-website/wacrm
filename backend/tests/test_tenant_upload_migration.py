"""Tests for the tenant upload inventory, dry-run copy and verifier.

No production path is touched. Every test uses temporary directories and a
stub owner mapping; the database loader is only exercised by the operator.
"""

import json
import os
import sys
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, os.path.abspath("backend"))

from scripts.tenant_upload_migration import (
    ManifestEntry,
    UnsafeUploadPath,
    _canonical_parts,
    _load_owner_tenants,
    _target_path,
    build_inventory,
    copy_entries,
    read_manifest,
    sha256_file,
    verify_manifest,
    write_manifest,
)


class TenantUploadMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name) / "uploads"
        self.root.mkdir(parents=True)

        self._write("profiles/101/avatar.png", b"avatar-a")
        self._write("support_interactions/301/note.txt", b"support-note")
        self._write("profiles/999/orphan.png", b"orphan")

        self.owners = {
            ("profiles", 101): "tnt_a",
            ("support_interactions", 301): "tnt_a",
        }

    def tearDown(self):
        self.temp_dir.cleanup()

    def _write(self, relative: str, content: bytes) -> Path:
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return target

    def test_inventory_resolves_tenants_and_quarantines_orphans(self):
        entries = build_inventory(self.root, self.owners)
        self.assertEqual(len(entries), 3)

        planned = {
            entry.legacy_relpath: entry
            for entry in entries
            if entry.status == "planned"
        }
        self.assertEqual(
            set(planned),
            {"profiles/101/avatar.png", "support_interactions/301/note.txt"},
        )
        self.assertEqual(
            planned["profiles/101/avatar.png"].target_relpath,
            "tenants/tnt_a/profiles/101/avatar.png",
        )
        self.assertEqual(
            planned["profiles/101/avatar.png"].canonical_path,
            "/uploads/profiles/101/avatar.png",
        )
        self.assertEqual(
            planned["support_interactions/301/note.txt"].target_relpath,
            "tenants/tnt_a/support_interactions/301/note.txt",
        )

        quarantined = [
            entry for entry in entries if entry.status == "quarantined"
        ]
        self.assertEqual(len(quarantined), 1)
        self.assertEqual(quarantined[0].legacy_relpath, "profiles/999/orphan.png")
        self.assertIn("owner row not found", quarantined[0].error)

    def test_dry_run_copy_leaves_source_and_verifies_target(self):
        entries = build_inventory(self.root, self.owners)
        scratch = Path(self.temp_dir.name) / "scratch"
        manifest = Path(self.temp_dir.name) / "manifest.jsonl"
        write_manifest(entries, manifest)

        stats = copy_entries(self.root, scratch, entries, dry_run=True)
        self.assertEqual(stats["copied"], 2)
        self.assertEqual(stats["quarantined"], 1)
        self.assertEqual(stats["failed"], 0)

        self.assertTrue((self.root / "profiles/101/avatar.png").is_file())
        self.assertEqual(
            (scratch / "tenants/tnt_a/profiles/101/avatar.png").read_bytes(),
            b"avatar-a",
        )
        self.assertEqual(
            (
                scratch
                / "tenants/tnt_a/support_interactions/301/note.txt"
            ).read_bytes(),
            b"support-note",
        )

        result = verify_manifest(manifest, scratch)
        self.assertEqual(result["checked"], 2)
        self.assertEqual(result["errors"], [])

    def test_verifier_detects_tampering_and_missing_files(self):
        entries = build_inventory(self.root, self.owners)
        scratch = Path(self.temp_dir.name) / "scratch"
        manifest = Path(self.temp_dir.name) / "manifest.jsonl"
        write_manifest(entries, manifest)
        copy_entries(self.root, scratch, entries, dry_run=True)

        target = scratch / "tenants/tnt_a/profiles/101/avatar.png"
        target.write_bytes(b"tampered")
        missing = scratch / "tenants/tnt_a/support_interactions/301/note.txt"
        missing.unlink()

        result = verify_manifest(manifest, scratch)
        self.assertEqual(result["checked"], 2)
        joined = "\n".join(result["errors"])
        self.assertIn("sha256 mismatch", joined)
        self.assertIn("missing", joined)

    def test_existing_conflicting_target_is_not_overwritten(self):
        entries = build_inventory(self.root, self.owners)
        scratch = Path(self.temp_dir.name) / "scratch"
        conflict = scratch / "tenants/tnt_a/profiles/101/avatar.png"
        conflict.parent.mkdir(parents=True, exist_ok=True)
        conflict.write_bytes(b"different")

        with self.assertRaises(RuntimeError):
            copy_entries(self.root, scratch, entries, dry_run=True)
        self.assertEqual(conflict.read_bytes(), b"different")

    def test_manifest_target_must_stay_inside_the_target_root(self):
        crafted = ManifestEntry(
            canonical_path="/uploads/profiles/101/avatar.png",
            legacy_relpath="profiles/101/avatar.png",
            target_relpath="../../outside.png",
            category="profiles",
            owner_id=101,
            tenant_id="tnt_a",
            size=8,
            sha256="0" * 64,
            mtime_utc="",
            status="planned",
        )
        with self.assertRaises(UnsafeUploadPath):
            _target_path(self.root, asdict(crafted))

    def test_non_canonical_paths_are_rejected(self):
        self.assertIsNone(_canonical_parts("profiles/101/../avatar.png"))
        self.assertIsNone(_canonical_parts("profiles/not-a-number/avatar.png"))
        self.assertIsNone(_canonical_parts("unknown/101/avatar.png"))
        self.assertIsNone(_canonical_parts("profiles/101/avatar.png/extra"))
        self.assertEqual(
            _canonical_parts("profiles/101/avatar.png"),
            ("profiles", 101, "avatar.png"),
        )

    def test_manifest_round_trip_is_jsonl(self):
        entries = build_inventory(self.root, self.owners)
        manifest = Path(self.temp_dir.name) / "manifest.jsonl"
        count = write_manifest(entries, manifest)
        self.assertEqual(count, 3)

        records = read_manifest(manifest)
        self.assertEqual(len(records), 3)
        self.assertEqual(records[0]["status"], "planned")
        for record in records:
            data = json.loads(json.dumps(record))
            self.assertIn("sha256", data)
            self.assertIn("tenant_id", data)


class TenantUploadOwnerLookupTests(unittest.TestCase):
    def test_owner_lookup_reads_tenant_ids_and_legacy_null(self):
        from sqlalchemy import create_engine, text

        engine = create_engine("sqlite://")
        with engine.begin() as connection:
            connection.execute(
                text("CREATE TABLE employees (id INTEGER PRIMARY KEY, tenant_id VARCHAR(64))")
            )
            connection.execute(
                text(
                    "CREATE TABLE support_interactions "
                    "(id INTEGER PRIMARY KEY, tenant_id VARCHAR(64))"
                )
            )
            connection.execute(
                text(
                    "CREATE TABLE finance_handoffs "
                    "(id INTEGER PRIMARY KEY, tenant_id VARCHAR(64))"
                )
            )
            connection.execute(
                text(
                    "CREATE TABLE call_logs "
                    "(id INTEGER PRIMARY KEY, tenant_id VARCHAR(64))"
                )
            )
            connection.execute(
                text("INSERT INTO employees (id, tenant_id) VALUES (101, 'tnt_a')")
            )
            connection.execute(
                text("INSERT INTO employees (id, tenant_id) VALUES (102, NULL)")
            )
            connection.execute(
                text(
                    "INSERT INTO call_logs (id, tenant_id) VALUES (501, 'tnt_b')"
                )
            )
        try:
            owners = _load_owner_tenants(engine)
        finally:
            engine.dispose()

        self.assertEqual(owners[("profiles", 101)], "tnt_a")
        self.assertEqual(owners[("field_visits", 101)], "tnt_a")
        self.assertEqual(owners[("profiles", 102)], "tnt_chn")
        self.assertEqual(owners[("recordings", 501)], "tnt_b")

    def test_owner_lookup_fails_closed_without_phase2_columns(self):
        from sqlalchemy import create_engine, text

        engine = create_engine("sqlite://")
        with engine.begin() as connection:
            connection.execute(
                text("CREATE TABLE employees (id INTEGER PRIMARY KEY)")
            )
        try:
            with self.assertRaises(RuntimeError):
                _load_owner_tenants(engine)
        finally:
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
