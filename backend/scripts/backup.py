#!/usr/bin/env python
"""Create a consistent WA!CRM database and uploads backup.

The script is safe to run from cron / Task Scheduler:

    backend/venv/Scripts/python.exe backend/scripts/backup.py --retention-days 14

It writes two artifacts into ``--output-dir`` (default ``<repo>/backups``):

* ``wacrm-db-YYYYMMDD-HHMMSS.sql.gz``   - logical MySQL dump (or SQLite copy)
* ``wacrm-uploads-YYYYMMDD-HHMMSS.tar.gz`` - the uploads directory

Old files with the same prefixes are pruned after ``--retention-days``.
The MySQL password is passed through ``MYSQL_PWD`` instead of the command
line so it does not appear in the process list.

The backup directory must not live inside the uploads directory (that would
make every archive grow by including the previous one).
"""

from __future__ import annotations

import argparse
import gzip
import os
import shutil
import subprocess
import sys
import tarfile
from datetime import datetime, timedelta
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy.engine import make_url  # noqa: E402

from config import settings  # noqa: E402

DB_PREFIX = "wacrm-db-"
UPLOAD_PREFIX = "wacrm-uploads-"
TIMESTAMP_FORMAT = "%Y%m%d-%H%M%S"


def log(message: str) -> None:
    print(f"[{datetime.now().isoformat(timespec='seconds')}] {message}", flush=True)


def human_size(path: Path) -> str:
    size = path.stat().st_size
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _sqlite_path(url) -> Path:
    database = url.database or ""
    path = Path(database)
    if not path.is_absolute():
        path = (BACKEND_DIR / path).resolve()
    return path


def dump_database(destination: Path) -> None:
    url = make_url(settings.DATABASE_URL)
    backend = url.get_backend_name()

    if backend == "sqlite":
        source = _sqlite_path(url)
        if not source.exists():
            raise FileNotFoundError(f"SQLite database not found: {source}")
        with source.open("rb") as source_file, gzip.open(
            destination, "wb", compresslevel=9
        ) as target_file:
            shutil.copyfileobj(source_file, target_file)
        log(f"SQLite database copied from {source}")
        return

    if backend not in {"mysql", "mariadb"}:
        raise SystemExit(f"Unsupported database backend: {backend}")

    mysqldump = shutil.which("mysqldump")
    if not mysqldump:
        raise SystemExit(
            "mysqldump was not found on PATH. Install the MySQL client tools "
            "or run the backup from the database host."
        )

    env = os.environ.copy()
    if url.password:
        env["MYSQL_PWD"] = url.password

    command = [
        mysqldump,
        "--single-transaction",
        "--quick",
        "--routines",
        "--events",
        "--no-tablespaces",
        "--default-character-set=utf8mb4",
        "--host",
        url.host or "127.0.0.1",
        "--port",
        str(url.port or 3306),
    ]
    if url.username:
        command += ["--user", url.username]
    command.append(url.database or "")

    # subprocess writes straight to the OS handle, bypassing Python's gzip
    # wrapper, so dump to a temporary SQL file and compress it afterwards.
    temp_path = destination.with_name(f"{destination.name}.tmp")
    try:
        with temp_path.open("wb") as raw:
            process = subprocess.run(
                command,
                stdout=raw,
                stderr=subprocess.PIPE,
                env=env,
                check=False,
            )
        if process.returncode != 0:
            message = process.stderr.decode("utf-8", "replace").strip()
            raise SystemExit(f"mysqldump failed ({process.returncode}): {message}")
        with temp_path.open("rb") as raw, gzip.open(
            destination, "wb", compresslevel=9
        ) as compressed:
            shutil.copyfileobj(raw, compressed)
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    finally:
        temp_path.unlink(missing_ok=True)

    log(f"MySQL database dumped from {url.host or '127.0.0.1'}/{url.database}")


def archive_uploads(destination: Path, uploads_dir: Path) -> bool:
    if not uploads_dir.exists() or not uploads_dir.is_dir():
        log(f"Uploads directory not found, skipping: {uploads_dir}")
        return False

    with tarfile.open(destination, "w:gz") as archive:
        archive.add(uploads_dir, arcname=uploads_dir.name)
    log(f"Uploads archived from {uploads_dir}")
    return True


def prune(output_dir: Path, retention_days: int) -> list[Path]:
    if retention_days <= 0:
        return []
    cutoff = datetime.now() - timedelta(days=retention_days)
    removed: list[Path] = []
    for prefix in (DB_PREFIX, UPLOAD_PREFIX):
        for candidate in output_dir.glob(f"{prefix}*"):
            if not candidate.is_file():
                continue
            if datetime.fromtimestamp(candidate.stat().st_mtime) < cutoff:
                candidate.unlink()
                removed.append(candidate)
    return removed


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Back up WA!CRM database and uploads.")
    parser.add_argument(
        "--output-dir",
        default=str(BACKEND_DIR.parent / "backups"),
        help="Directory for backup archives (default: <repo>/backups).",
    )
    parser.add_argument(
        "--uploads-dir",
        default=str((BACKEND_DIR / settings.UPLOAD_DIR).resolve()),
        help="Uploads directory to archive.",
    )
    parser.add_argument(
        "--retention-days",
        type=int,
        default=14,
        help="Delete archives older than this many days (0 disables pruning).",
    )
    parser.add_argument("--skip-db", action="store_true", help="Skip the database dump.")
    parser.add_argument(
        "--skip-uploads", action="store_true", help="Skip the uploads archive."
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    output_dir = Path(args.output_dir).resolve()
    uploads_dir = Path(args.uploads_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    if output_dir == uploads_dir or uploads_dir in output_dir.parents:
        raise SystemExit(
            "The backup output directory must not be inside the uploads directory."
        )

    stamp = datetime.now().strftime(TIMESTAMP_FORMAT)
    created: list[Path] = []

    try:
        if not args.skip_db:
            db_file = output_dir / f"{DB_PREFIX}{stamp}.sql.gz"
            dump_database(db_file)
            created.append(db_file)

        if not args.skip_uploads:
            uploads_file = output_dir / f"{UPLOAD_PREFIX}{stamp}.tar.gz"
            if archive_uploads(uploads_file, uploads_dir):
                created.append(uploads_file)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        log(f"BACKUP FAILED: {exc}")
        return 1

    for path in created:
        try:
            # Backups contain customer data; keep them owner-readable only.
            path.chmod(0o600)
        except OSError:
            pass
        log(f"Created {path} ({human_size(path)})")

    removed = prune(output_dir, args.retention_days)
    for path in removed:
        log(f"Pruned {path}")

    if not created:
        log("Nothing was backed up. Check the --skip-* flags.")
        return 1

    log("Backup completed successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
