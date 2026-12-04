"""Create a scratch MySQL copy of the CRM database for Phase 2 dry-runs.

This helper reads ``DATABASE_URL``, takes a consistent read-only dump of the
source database and restores it into a separate scratch database. It never
writes to the source database.

Safety guards:
- the target database name must end with ``_dryrun``, ``_restore_check`` or
  ``_rehearsal``;
- the target may not equal the source database;
- an existing target is replaced only with ``--confirm-replace``;
- credentials are passed through ``MYSQL_PWD`` and are never printed.

Example::

    backend\\venv\\Scripts\\python.exe backend\\migrations\\phase2_scratch_copy.py ^
        --target-database wa_crm_phase2_dryrun

Then run the tenancy plan/apply/verify against the copy::

    backend\\venv\\Scripts\\python.exe backend\\migrations\\phase2_tenancy.py ^
        --plan --database wa_crm_phase2_dryrun
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote_plus

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from config import settings  # noqa: E402

SAFE_SUFFIXES = ("_dryrun", "_restore_check", "_rehearsal")
FORBIDDEN_TARGETS = {
    "mysql",
    "information_schema",
    "performance_schema",
    "sys",
}


class ScratchCopyError(RuntimeError):
    pass


def _find_binary(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    candidates = [
        rf"C:\Program Files\MySQL\MySQL Server 8.0\bin\{name}.exe",
        rf"C:\Program Files\MySQL\MySQL Server 8.4\bin\{name}.exe",
    ]
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    raise ScratchCopyError(
        f"{name} was not found on PATH. Install the MySQL client tools or add "
        "the MySQL bin directory to PATH."
    )


def _server_url(url, database: Optional[str]):
    # make_url(...).set(database=None) is not portable for a server-level
    # connection, so render a URL with an empty path instead.
    credentials = ""
    if url.username:
        credentials = quote_plus(str(url.username))
        if url.password is not None:
            credentials += ":" + quote_plus(str(url.password))
        credentials += "@"
    host = url.host or "localhost"
    port = url.port or 3306
    database_part = f"/{database}" if database else "/"
    return f"{url.drivername}://{credentials}{host}:{port}{database_part}"


def _masked(url) -> str:
    return (
        f"{url.drivername}://{url.host or '-'}:{url.port or '-'}/"
        f"{url.database or '-'}"
    )


def _validate_target(source_database: str, target_database: str) -> None:
    if target_database == source_database:
        raise ScratchCopyError(
            "Target database equals the source database. Refusing to overwrite "
            "the source."
        )
    if target_database.lower() in FORBIDDEN_TARGETS:
        raise ScratchCopyError(
            f"{target_database!r} is a system database. Refusing."
        )
    if not target_database.endswith(SAFE_SUFFIXES):
        raise ScratchCopyError(
            "Target database must end with one of "
            f"{', '.join(SAFE_SUFFIXES)}. Got {target_database!r}."
        )


def _run_checked(
    command: Sequence[str],
    env: Dict[str, str],
    stdin_path: Optional[str] = None,
) -> None:
    stdin_handle = None
    try:
        if stdin_path:
            stdin_handle = open(stdin_path, "rb")
        result = subprocess.run(
            list(command),
            stdin=stdin_handle,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            check=False,
        )
    finally:
        if stdin_handle is not None:
            stdin_handle.close()

    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise ScratchCopyError(
            f"Command failed with exit code {result.returncode}: {command[0]}\n"
            f"{stderr}"
        )


def _dump_source(
    mysqldump: str,
    url,
    source_database: str,
    dump_path: str,
    env: Dict[str, str],
) -> None:
    command = [
        mysqldump,
        "--single-transaction",
        "--quick",
        "--routines",
        "--triggers",
        "--events",
        "--default-character-set=utf8mb4",
        "--no-tablespaces",
        "--set-gtid-purged=OFF",
        "--host",
        url.host or "localhost",
        "--port",
        str(url.port or 3306),
        "--user",
        url.username or "root",
        source_database,
    ]
    with open(dump_path, "wb") as handle:
        result = subprocess.run(
            command,
            stdout=handle,
            stderr=subprocess.PIPE,
            env=env,
            check=False,
        )
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise ScratchCopyError(
            f"mysqldump failed with exit code {result.returncode}:\n{stderr}"
        )


def _restore_target(
    mysql: str,
    url,
    target_database: str,
    dump_path: str,
    env: Dict[str, str],
) -> None:
    command = [
        mysql,
        "--default-character-set=utf8mb4",
        "--host",
        url.host or "localhost",
        "--port",
        str(url.port or 3306),
        "--user",
        url.username or "root",
        target_database,
    ]
    _run_checked(command, env, stdin_path=dump_path)


def _create_target(
    url, source_database: str, target_database: str, replace: bool
) -> None:
    engine = create_engine(_server_url(url, None), pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            source_defaults = connection.execute(
                text(
                    "SELECT DEFAULT_CHARACTER_SET_NAME, "
                    "DEFAULT_COLLATION_NAME FROM information_schema.SCHEMATA "
                    "WHERE SCHEMA_NAME = :name"
                ),
                {"name": source_database},
            ).first()
            if source_defaults is None:
                raise ScratchCopyError(
                    f"Source database {source_database!r} was not found."
                )
            charset = str(source_defaults[0])
            collation = str(source_defaults[1])
            if not re.fullmatch(r"[A-Za-z0-9_]+", charset):
                raise ScratchCopyError(f"Unexpected source charset {charset!r}.")
            if not re.fullmatch(r"[A-Za-z0-9_]+", collation):
                raise ScratchCopyError(
                    f"Unexpected source collation {collation!r}."
                )

            existing = connection.execute(
                text(
                    "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA "
                    "WHERE SCHEMA_NAME = :name"
                ),
                {"name": target_database},
            ).first()
            if existing and not replace:
                raise ScratchCopyError(
                    f"Scratch database {target_database!r} already exists. "
                    "Re-run with --confirm-replace to recreate it."
                )
            if existing:
                connection.execute(
                    text(f"DROP DATABASE `{target_database}`")
                )
            connection.execute(
                text(
                    f"CREATE DATABASE `{target_database}` "
                    f"CHARACTER SET {charset} COLLATE {collation}"
                )
            )
    finally:
        engine.dispose()


def _table_counts(engine) -> Tuple[List[str], Dict[str, int]]:
    inspector = inspect(engine)
    tables = sorted(inspector.get_table_names())
    counts: Dict[str, int] = {}
    with engine.connect() as connection:
        for table in tables:
            counts[table] = int(
                connection.execute(
                    text(f"SELECT COUNT(*) FROM `{table}`")
                ).scalar()
                or 0
            )
    return tables, counts


SCHEMA_SIGNATURES = (
    (
        "tables",
        "SELECT TABLE_NAME, ENGINE, TABLE_COLLATION "
        "FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA = :schema AND TABLE_TYPE = 'BASE TABLE' "
        "ORDER BY TABLE_NAME",
    ),
    (
        "columns",
        "SELECT TABLE_NAME, COLUMN_NAME, ORDINAL_POSITION, COLUMN_DEFAULT, "
        "IS_NULLABLE, COLUMN_TYPE, CHARACTER_SET_NAME, COLLATION_NAME, EXTRA "
        "FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = :schema ORDER BY TABLE_NAME, ORDINAL_POSITION",
    ),
    (
        "indexes",
        "SELECT TABLE_NAME, INDEX_NAME, NON_UNIQUE, SEQ_IN_INDEX, "
        "COLUMN_NAME, SUB_PART, INDEX_TYPE "
        "FROM information_schema.STATISTICS "
        "WHERE TABLE_SCHEMA = :schema "
        "ORDER BY TABLE_NAME, INDEX_NAME, SEQ_IN_INDEX",
    ),
    (
        "foreign_keys",
        "SELECT TABLE_NAME, CONSTRAINT_NAME, COLUMN_NAME, ORDINAL_POSITION, "
        "REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME "
        "FROM information_schema.KEY_COLUMN_USAGE "
        "WHERE TABLE_SCHEMA = :schema AND REFERENCED_TABLE_NAME IS NOT NULL "
        "ORDER BY TABLE_NAME, CONSTRAINT_NAME, ORDINAL_POSITION",
    ),
)


def _schema_signatures(engine, schema: str) -> Dict[str, List[tuple]]:
    signatures: Dict[str, List[tuple]] = {}
    with engine.connect() as connection:
        for label, sql in SCHEMA_SIGNATURES:
            signatures[label] = [
                tuple(row) for row in connection.execute(
                    text(sql), {"schema": schema}
                ).all()
            ]
    return signatures


def _compare(source_engine, target_engine, source_schema, target_schema) -> Tuple[bool, List[str]]:
    source_tables, source_counts = _table_counts(source_engine)
    target_tables, target_counts = _table_counts(target_engine)
    problems: List[str] = []

    missing = sorted(set(source_tables) - set(target_tables))
    extra = sorted(set(target_tables) - set(source_tables))
    if missing:
        problems.append("Missing in scratch: " + ", ".join(missing))
    if extra:
        problems.append("Extra in scratch: " + ", ".join(extra))

    for table in sorted(set(source_tables) & set(target_tables)):
        if source_counts[table] != target_counts[table]:
            problems.append(
                f"{table}: source={source_counts[table]}, "
                f"scratch={target_counts[table]}"
            )

    source_signatures = _schema_signatures(source_engine, source_schema)
    target_signatures = _schema_signatures(target_engine, target_schema)
    for label in source_signatures:
        if source_signatures[label] != target_signatures[label]:
            problems.append(f"{label}: information_schema metadata differs")

    return not problems, problems


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Create a read-only scratch copy of the CRM MySQL database for "
            "Phase 2 dry-runs."
        )
    )
    parser.add_argument(
        "--target-database",
        required=True,
        help=(
            "Scratch database name. Must end with _dryrun, _restore_check or "
            "_rehearsal."
        ),
    )
    parser.add_argument(
        "--confirm-replace",
        action="store_true",
        help="Drop and recreate the scratch database if it already exists.",
    )
    parser.add_argument(
        "--keep-dump",
        default=None,
        help="Optional path to keep the SQL dump (for inspection).",
    )
    args = parser.parse_args(argv)

    url = make_url(settings.DATABASE_URL)
    if not url.drivername.startswith("mysql"):
        raise ScratchCopyError(
            "Scratch copies require a MySQL DATABASE_URL; got "
            f"{url.drivername}."
        )
    source_database = url.database
    if not source_database:
        raise ScratchCopyError("DATABASE_URL does not name a database.")

    _validate_target(source_database, args.target_database)
    mysqldump = _find_binary("mysqldump")
    mysql = _find_binary("mysql")

    env = dict(os.environ)
    if url.password is not None:
        env["MYSQL_PWD"] = str(url.password)
    # Do not let the client read a different option file than intended.
    env.pop("MYSQL_HOST", None)

    print("Phase 2 scratch copy")
    print(f"  Source: {_masked(url)}")
    print(
        "  Target: "
        f"{url.drivername}://{url.host or '-'}:{url.port or '-'}/"
        f"{args.target_database}"
    )
    print("  Source access: read-only dump (--single-transaction --quick)")
    print("  Credentials: MYSQL_PWD (not printed)")

    temp_dir = tempfile.mkdtemp(prefix="phase2_copy_")
    dump_path = args.keep_dump or os.path.join(temp_dir, "phase2_source.sql")
    try:
        print("Creating scratch database...")
        _create_target(
            url, source_database, args.target_database, args.confirm_replace
        )

        print("Dumping source database...")
        _dump_source(
            mysqldump, url, source_database, dump_path, env
        )
        dump_size = os.path.getsize(dump_path)
        print(f"  Dump bytes: {dump_size}")

        print("Restoring into scratch database...")
        _restore_target(mysql, url, args.target_database, dump_path, env)

        source_engine = create_engine(settings.DATABASE_URL, pool_pre_ping=True)
        target_engine = create_engine(
            _server_url(url, args.target_database), pool_pre_ping=True
        )
        try:
            print("Comparing table inventory, row counts and schema metadata...")
            ok, problems = _compare(
                source_engine,
                target_engine,
                source_database,
                args.target_database,
            )
        finally:
            source_engine.dispose()
            target_engine.dispose()

        if not ok:
            print("PARITY FAILED:")
            for problem in problems:
                print(f"  - {problem}")
            return 1

        print(
            "PARITY OK: table names, row counts, columns, indexes, foreign "
            "keys and table options match."
        )
        print(
            "The source database was not modified. Run the tenancy plan with "
            f"--database {args.target_database}."
        )
        return 0
    finally:
        if args.keep_dump:
            print(f"Dump kept at {args.keep_dump}")
        else:
            shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ScratchCopyError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
