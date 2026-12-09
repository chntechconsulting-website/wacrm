"""Disposable-database bootstrap for test runs.

This module is imported by ``config.py`` *before* ``Settings`` is constructed,
so it also protects ``python -m unittest discover -s tests``. In that mode
Python imports test modules as top-level modules and never executes
``tests/__init__.py``, which was the previous isolation hook and the reason a
full-suite run could fall through to the live database.

Production imports are a no-op. A test process either uses an explicitly
configured disposable database or clones the configured source database into a
uniquely named ``wa_crm_test_*`` database that is dropped at process exit.

Environment variables:
    WA_CRM_TEST_DATABASE_URL       Use an existing disposable database instead
                                   of cloning. It must not point at the live DB.
    WA_CRM_TEST_SOURCE_DATABASE_URL
                                   Override the database that is cloned.
    WA_CRM_TEST_KEEP_CLONE=1       Keep the clone after the run for debugging.
    WA_CRM_TEST_ALLOW_LIVE=1       Dangerous explicit override. Only use for a
                                   read-only investigation; writing tests must
                                   never set this.
"""

from __future__ import annotations

import atexit
import os
import sys
import time

from dotenv import dotenv_values
from sqlalchemy.engine import make_url

_TEST_ENV = "WA_CRM_TESTING"
_DEFAULT_SOURCE = "mysql+pymysql://root:root@localhost:3306/wa_crm"
_INSTALLED = False


def backend_env_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")


def _env_file_url() -> str | None:
    path = backend_env_path()
    if not os.path.exists(path):
        return None
    return dotenv_values(path).get("DATABASE_URL")


def live_database_name() -> str | None:
    """The database configured for normal (non-test) application use."""
    url = _env_file_url() or _DEFAULT_SOURCE
    return make_url(url).database


def _argv_items() -> list[str]:
    items: list[str] = []
    for source in (getattr(sys, "orig_argv", None) or [], sys.argv):
        items.extend(str(item) for item in source)
    return items


def is_test_process() -> bool:
    """Best-effort detection that works for unittest, discover and pytest."""
    if os.environ.get(_TEST_ENV) == "1":
        return True
    if "pytest" in sys.modules:
        return True
    # ``python -m unittest`` exposes the module name in orig_argv. Keep a
    # fallback for Pythons without orig_argv, where argv[0] is
    # ``.../unittest/__main__.py`` or ``python.exe -m unittest``.
    for item in _argv_items():
        base = os.path.basename(item).lower()
        if base in {
            "unittest",
            "unittest.exe",
            "pytest",
            "pytest.exe",
            "py.test",
            "py.test.exe",
        }:
            return True
    program = os.path.basename(sys.argv[0]).lower() if sys.argv else ""
    if "unittest" in program or "pytest" in program:
        return True
    if program.startswith("test_") and program.endswith(".py"):
        return True
    return program.endswith("_test.py")


def _is_disposable_name(database: str | None) -> bool:
    if not database:
        return False
    name = database.lower()
    return (
        name.startswith("wa_crm_test_")
        or name.startswith("test_")
        or name.endswith("_test")
        or "_test_" in name
    )


def _configured_source_url() -> str:
    explicit = os.environ.get("WA_CRM_TEST_SOURCE_DATABASE_URL")
    if explicit:
        return explicit
    return os.environ.get("DATABASE_URL") or _env_file_url() or _DEFAULT_SOURCE


def _clone_database(source_url: str) -> tuple[str, str]:
    """Clone schema and data into a uniquely named disposable MySQL database."""
    import pymysql

    url = make_url(source_url)
    if url.get_backend_name() != "mysql":
        raise RuntimeError(
            "Tests require a MySQL source database for isolation; got "
            f"{url.get_backend_name()!r}. Set WA_CRM_TEST_DATABASE_URL to an "
            "explicit disposable database."
        )

    source_db = url.database
    if not source_db:
        raise RuntimeError("The test source database URL has no database name.")

    test_db = f"wa_crm_test_{os.getpid()}_{int(time.time())}"
    connect_kwargs = {
        "host": url.host or "localhost",
        "port": url.port or 3306,
        "user": url.username,
        "password": url.password,
        "charset": "utf8mb4",
        "autocommit": True,
    }

    connection = pymysql.connect(**connect_kwargs)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                f"CREATE DATABASE `{test_db}` "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
            cursor.execute(f"USE `{test_db}`")
            cursor.execute("SET FOREIGN_KEY_CHECKS=0")
            cursor.execute(
                "SELECT TABLE_NAME FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = %s AND TABLE_TYPE = 'BASE TABLE' "
                "ORDER BY TABLE_NAME",
                (source_db,),
            )
            tables = [row[0] for row in cursor.fetchall()]
            if not tables:
                raise RuntimeError(f"The source database {source_db!r} has no tables.")

            for table in tables:
                cursor.execute(f"SHOW CREATE TABLE `{source_db}`.`{table}`")
                cursor.execute(cursor.fetchone()[1])
            for table in tables:
                cursor.execute(
                    f"INSERT INTO `{table}` SELECT * FROM `{source_db}`.`{table}`"
                )
            cursor.execute("SET FOREIGN_KEY_CHECKS=1")
    except Exception:
        with connection.cursor() as cursor:
            cursor.execute(f"DROP DATABASE IF EXISTS `{test_db}`")
        raise
    finally:
        connection.close()

    test_url = url.set(database=test_db).render_as_string(hide_password=False)
    return test_db, test_url


def _drop_database(source_url: str, test_db: str) -> None:
    if os.environ.get("WA_CRM_TEST_KEEP_CLONE") == "1":
        return
    try:
        import pymysql

        url = make_url(source_url)
        connection = pymysql.connect(
            host=url.host or "localhost",
            port=url.port or 3306,
            user=url.username,
            password=url.password,
            charset="utf8mb4",
            autocommit=True,
        )
        try:
            with connection.cursor() as cursor:
                cursor.execute(f"DROP DATABASE IF EXISTS `{test_db}`")
        finally:
            connection.close()
    except Exception:
        # A leftover clone is harmless and can be removed manually; never let
        # cleanup mask a test result.
        pass


def _refuse_live(test_url: str, live_db: str | None) -> None:
    test_db = make_url(test_url).database
    if test_db == live_db and os.environ.get("WA_CRM_TEST_ALLOW_LIVE") != "1":
        raise RuntimeError(
            "Refusing to run tests against the live/source database "
            f"{test_db!r}. Use a disposable database or unset "
            "WA_CRM_TEST_DATABASE_URL so a clone can be created."
        )


def install_test_isolation(force: bool = False) -> None:
    """Ensure the current process cannot write to the normal CRM database."""
    global _INSTALLED
    if _INSTALLED:
        return
    if not force and not is_test_process():
        return
    _INSTALLED = True

    live_db = live_database_name()
    explicit_test_url = os.environ.get("WA_CRM_TEST_DATABASE_URL")

    if explicit_test_url:
        _refuse_live(explicit_test_url, live_db)
        os.environ["DATABASE_URL"] = explicit_test_url
        os.environ[_TEST_ENV] = "1"
        return

    current_url = os.environ.get("DATABASE_URL")
    if current_url:
        current_db = make_url(current_url).database
        if os.environ.get(_TEST_ENV) == "1":
            # Explicit test mode must never point at the live database.
            _refuse_live(current_url, live_db)
        if _is_disposable_name(current_db):
            # An outer harness already provided a disposable database.
            os.environ[_TEST_ENV] = "1"
            return

    source_url = _configured_source_url()
    test_db, test_url = _clone_database(source_url)
    os.environ["DATABASE_URL"] = test_url
    os.environ[_TEST_ENV] = "1"
    atexit.register(_drop_database, source_url, test_db)


def verify_not_live_during_tests(database_url: str) -> None:
    """Last-resort guard used after settings are resolved."""
    if is_test_process():
        _refuse_live(database_url, live_database_name())
