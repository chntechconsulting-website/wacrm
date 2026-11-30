"""Tenant upload-tree inventory, dry-run copy and verifier.

Status: local tooling only. The default commands never touch a production path.
``--copy`` requires ``--confirm-production`` and an approved maintenance window.

Canonical URLs never change. The tool builds a checksummed JSONL manifest that
maps each legacy file to ``tenants/<tenant_id>/<category>/<owner>/<filename>``.
See ``docs/TENANT_UPLOAD_MIGRATION_PLAN.md`` for the approval gates.

Examples (run from the backend directory)::

    python -m scripts.tenant_upload_migration --inventory
    python -m scripts.tenant_upload_migration --copy-to D:\\scratch\\uploads
    python -m scripts.tenant_upload_migration --verify D:\\scratch\\uploads

``--inventory`` and ``--copy-to`` are read-only for the source tree.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from config import settings  # noqa: E402
from services.tenant_storage import (  # noqa: E402
    TENANT_ID_RE,
    UPLOAD_CATEGORIES,
    UnsafeUploadPath,
    safe_upload_filename,
    validate_tenant_id,
)

OWNER_TABLES = {
    "profiles": "employees",
    "field_visits": "employees",
    "support_interactions": "support_interactions",
    "finance_payment_proofs": "finance_handoffs",
    "recordings": "call_logs",
}

MAX_BYTES_DEFAULT = 25 * 1024 * 1024


@dataclass
class ManifestEntry:
    canonical_path: str
    legacy_relpath: str
    target_relpath: str
    category: str
    owner_id: int
    tenant_id: str
    size: int
    sha256: str
    mtime_utc: str
    status: str
    error: Optional[str] = None


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _load_owner_tenants(engine) -> Dict[Tuple[str, int], str]:
    """Read owner tenants with plain SQL, without using the ORM tenant hooks."""
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())
    tenants: Dict[Tuple[str, int], str] = {}

    for category, table_name in OWNER_TABLES.items():
        if table_name not in table_names:
            continue
        columns = {
            column["name"] for column in inspector.get_columns(table_name)
        }
        if "tenant_id" not in columns:
            raise RuntimeError(
                f"{table_name} has no tenant_id column. Apply Phase 2 before "
                "running the upload inventory."
            )
        statement = text(f"SELECT id, tenant_id FROM `{table_name}`")
        with engine.connect() as connection:
            for row in connection.execute(statement):
                owner_id = int(row[0])
                tenant_id = str(row[1] or settings.LEGACY_TENANT_ID)
                if not TENANT_ID_RE.match(tenant_id):
                    raise RuntimeError(
                        f"Invalid tenant_id {tenant_id!r} on {table_name} "
                        f"row {owner_id}."
                    )
                tenants[(category, owner_id)] = tenant_id
    return tenants


def _canonical_parts(relative: str) -> Optional[Tuple[str, int, str]]:
    parts = relative.replace("\\", "/").split("/")
    if len(parts) != 3:
        return None
    category, owner_raw, filename = parts
    if category not in UPLOAD_CATEGORIES:
        return None
    if not owner_raw.isdigit() or int(owner_raw) <= 0:
        return None
    try:
        safe_name = safe_upload_filename(filename)
    except UnsafeUploadPath:
        return None
    return category, int(owner_raw), safe_name


def build_inventory(
    upload_root: Path,
    owner_tenants: Dict[Tuple[str, int], str],
    *,
    max_bytes: int = MAX_BYTES_DEFAULT,
) -> List[ManifestEntry]:
    """List every legacy file and resolve its owner tenant. No file is changed."""
    root = Path(upload_root).resolve()
    entries: List[ManifestEntry] = []
    for category in UPLOAD_CATEGORIES:
        category_dir = root / category
        if not category_dir.is_dir():
            continue
        for path in sorted(category_dir.rglob("*")):
            if path.is_symlink():
                entries.append(
                    _quarantine(root, path, "symlink is not followed")
                )
                continue
            if not path.is_file():
                continue
            relative = path.relative_to(root).as_posix()
            parts = _canonical_parts(relative)
            if parts is None:
                entries.append(
                    _quarantine(root, path, "non-canonical path")
                )
                continue
            category_name, owner_id, filename = parts
            tenant_id = owner_tenants.get((category_name, owner_id))
            if not tenant_id:
                entries.append(
                    _quarantine(root, path, "owner row not found")
                )
                continue
            try:
                validate_tenant_id(tenant_id)
            except UnsafeUploadPath as exc:
                entries.append(_quarantine(root, path, str(exc)))
                continue
            size = path.stat().st_size
            error = None
            if size == 0:
                error = "zero-byte file"
            elif size > max_bytes:
                error = f"larger than {max_bytes} bytes"
            entry = ManifestEntry(
                canonical_path=f"/uploads/{category_name}/{owner_id}/{filename}",
                legacy_relpath=relative,
                target_relpath=(
                    f"tenants/{tenant_id}/{category_name}/{owner_id}/{filename}"
                ),
                category=category_name,
                owner_id=owner_id,
                tenant_id=tenant_id,
                size=size,
                sha256=sha256_file(path),
                mtime_utc=datetime.fromtimestamp(
                    path.stat().st_mtime, tz=timezone.utc
                ).isoformat(),
                status="quarantined" if error else "planned",
                error=error,
            )
            entries.append(entry)
    return entries


def _quarantine(root: Path, path: Path, error: str) -> ManifestEntry:
    try:
        relative = path.relative_to(root).as_posix()
        size = path.stat().st_size
        digest = sha256_file(path)
        mtime = datetime.fromtimestamp(
            path.stat().st_mtime, tz=timezone.utc
        ).isoformat()
    except OSError:
        relative = str(path)
        size = 0
        digest = ""
        mtime = ""
    return ManifestEntry(
        canonical_path="",
        legacy_relpath=relative,
        target_relpath="",
        category="",
        owner_id=0,
        tenant_id="",
        size=size,
        sha256=digest,
        mtime_utc=mtime,
        status="quarantined",
        error=error,
    )


def write_manifest(entries: Iterable[ManifestEntry], manifest_path: Path) -> int:
    manifest_path = Path(manifest_path)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with manifest_path.open("w", encoding="utf-8", newline="\n") as handle:
        for entry in entries:
            handle.write(json.dumps(asdict(entry), sort_keys=True) + "\n")
            count += 1
    return count


def read_manifest(manifest_path: Path) -> List[dict]:
    records = []
    with Path(manifest_path).open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


def _target_path(root: Path, entry: dict) -> Path:
    relative = entry.get("target_relpath") or ""
    if not relative:
        raise UnsafeUploadPath("Manifest entry has no target path.")
    candidate = (root / relative).resolve()
    root_resolved = root.resolve()
    if root_resolved != candidate and root_resolved not in candidate.parents:
        raise UnsafeUploadPath("Manifest target escapes the upload root.")
    return candidate


def copy_entries(
    source_root: Path,
    target_root: Path,
    entries: Iterable[ManifestEntry],
    *,
    dry_run: bool,
) -> Dict[str, int]:
    """Copy planned entries without touching the source tree.

    A dry run still writes a scratch copy; it simply requires a separate target
    root so the caller cannot accidentally overwrite the source.
    """
    source_root = Path(source_root).resolve()
    target_root = Path(target_root).resolve()
    if dry_run and source_root == target_root:
        raise RuntimeError(
            "A dry run must copy to a separate scratch root."
        )

    stats = {"copied": 0, "skipped": 0, "quarantined": 0, "failed": 0}
    for entry in entries:
        if entry.status == "quarantined" or entry.error:
            stats["quarantined"] += 1
            continue
        source = (source_root / entry.legacy_relpath).resolve()
        if source_root not in source.parents or not source.is_file():
            stats["failed"] += 1
            continue
        target = _target_path(target_root, asdict(entry))
        if target.exists():
            if sha256_file(target) != entry.sha256:
                raise RuntimeError(
                    f"Target checksum mismatch for {entry.target_relpath}; "
                    "stop and quarantine the batch."
                )
            stats["skipped"] += 1
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix=".upload-", suffix=".tmp", dir=str(target.parent)
        )
        try:
            with os.fdopen(fd, "wb") as out, source.open("rb") as handle:
                shutil.copyfileobj(handle, out, length=1024 * 1024)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temp_name, target)
        except Exception:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
        if sha256_file(target) != entry.sha256:
            raise RuntimeError(
                f"Copied checksum mismatch for {entry.target_relpath}."
            )
        stats["copied"] += 1
    return stats


def verify_manifest(
    manifest_path: Path,
    target_root: Path,
) -> Dict[str, object]:
    records = read_manifest(manifest_path)
    target_root = Path(target_root).resolve()
    errors: List[str] = []
    checked = 0
    for record in records:
        if record.get("status") == "quarantined":
            continue
        checked += 1
        try:
            target = _target_path(target_root, record)
        except UnsafeUploadPath as exc:
            errors.append(f"{record.get('target_relpath')}: {exc}")
            continue
        if not target.is_file():
            errors.append(f"{record.get('target_relpath')}: missing")
            continue
        size = target.stat().st_size
        if size != record.get("size"):
            errors.append(
                f"{record.get('target_relpath')}: size {size} != "
                f"{record.get('size')}"
            )
        digest = sha256_file(target)
        if digest != record.get("sha256"):
            errors.append(f"{record.get('target_relpath')}: sha256 mismatch")
    return {"checked": checked, "errors": errors}


def _default_manifest(upload_root: Path, label: str) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return Path(upload_root) / f"tenant_upload_manifest_{label}_{stamp}.jsonl"


def _summary(entries: List[ManifestEntry]) -> Dict[str, object]:
    planned = [entry for entry in entries if entry.status == "planned"]
    quarantined = [entry for entry in entries if entry.status != "planned"]
    by_tenant: Dict[str, Dict[str, int]] = {}
    for entry in planned:
        bucket = by_tenant.setdefault(
            entry.tenant_id, {"files": 0, "bytes": 0}
        )
        bucket["files"] += 1
        bucket["bytes"] += entry.size
    return {
        "total_files": len(entries),
        "planned": len(planned),
        "quarantined": len(quarantined),
        "planned_bytes": sum(entry.size for entry in planned),
        "by_tenant": by_tenant,
        "quarantine": [
            {"path": entry.legacy_relpath, "error": entry.error}
            for entry in quarantined
        ],
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upload-root", default=settings.UPLOAD_DIR)
    parser.add_argument("--database-url", default=settings.DATABASE_URL)
    parser.add_argument("--manifest")
    parser.add_argument("--inventory", action="store_true")
    parser.add_argument("--copy-to")
    parser.add_argument("--verify", dest="verify_root")
    parser.add_argument("--copy", action="store_true")
    parser.add_argument("--confirm-production", action="store_true")
    args = parser.parse_args(argv)

    upload_root = Path(args.upload_root).resolve()

    if args.verify_root:
        manifest_path = (
            Path(args.manifest)
            if args.manifest
            else _default_manifest(upload_root, "verify")
        )
        if not manifest_path.is_file():
            raise SystemExit(f"Manifest not found: {manifest_path}")
        result = verify_manifest(manifest_path, Path(args.verify_root))
        print(json.dumps(result, indent=2))
        return 0 if not result["errors"] else 1

    if not (args.inventory or args.copy_to or args.copy):
        parser.error("Choose --inventory, --copy-to or --copy.")

    from sqlalchemy import create_engine

    engine = create_engine(args.database_url)
    try:
        owner_tenants = _load_owner_tenants(engine)
        entries = build_inventory(upload_root, owner_tenants)
        summary = _summary(entries)

        manifest_path = (
            Path(args.manifest)
            if args.manifest
            else _default_manifest(
                Path(args.copy_to) if args.copy_to else upload_root,
                "inventory" if args.inventory else "copy",
            )
        )
        write_manifest(entries, manifest_path)
        print(json.dumps({**summary, "manifest": str(manifest_path)}, indent=2))

        if args.inventory:
            return 0

        if args.copy_to:
            stats = copy_entries(
                upload_root,
                Path(args.copy_to),
                entries,
                dry_run=True,
            )
            print(json.dumps({"copy": stats}, indent=2))
            return 0

        if args.copy:
            if not args.confirm_production:
                raise SystemExit(
                    "--copy requires --confirm-production and an approved "
                    "maintenance window."
                )
            stats = copy_entries(
                upload_root,
                upload_root,
                entries,
                dry_run=False,
            )
            print(json.dumps({"copy": stats}, indent=2))
            return 0
    finally:
        engine.dispose()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
