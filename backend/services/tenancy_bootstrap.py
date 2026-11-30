"""Startup safety net for the additive Phase 2 tenancy schema.

The Phase 2 tenancy rollout added a nullable ``tenant_id`` column to every
tenant-owned CRM table. ``Base.metadata.create_all()`` creates missing tables
but never adds columns to existing tables, so a deployment that ships the
tenant-aware models before the Phase 2 migration has been applied will fail
every ORM query with "Unknown column ... tenant_id".

This module keeps that failure mode out of production without changing the
migration's safety model:

* It is a no-op when the columns already exist.
* It only runs the existing, idempotent, additive Phase 2 migration.
* It never drops a column, index or row.
* It records the normal ``2026_phase2_tenancy_v1`` migration key.
* It writes a small JSON status file (``/tmp`` by default) so a failed
  bootstrap can be diagnosed without shell access to the service account.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Dict

from sqlalchemy import inspect
from sqlalchemy.engine import Engine

from database import SessionLocal
from models.platform import PlatformCompany

CHN_TENANT_ID = "tnt_chn"
CHN_SLUG = "chn"
STATUS_PATH = os.getenv(
    "TENANCY_BOOTSTRAP_STATUS_PATH", "/tmp/wacrm-tenancy-bootstrap.json"
)

# A complete Phase 2 apply touches every tenant-owned table. These two are
# enough to distinguish "not applied" from "applied" without a full plan scan.
_SENTINEL_TABLES = ("users", "leads", "employees")


def _write_status(payload: Dict[str, Any]) -> None:
    try:
        with open(STATUS_PATH, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, default=str)
    except Exception:
        # Diagnostics must never take the application down.
        pass


def _table_columns(engine: Engine, table: str) -> set[str]:
    inspector = inspect(engine)
    if table not in inspector.get_table_names():
        return set()
    return {column["name"] for column in inspector.get_columns(table)}


def _tenancy_columns_present(engine: Engine) -> bool:
    for table in _SENTINEL_TABLES:
        columns = _table_columns(engine, table)
        if columns and "tenant_id" not in columns:
            return False
    return True


def _ensure_chn_registry() -> bool:
    """Create the CHN platform registry row when it is missing."""
    db = SessionLocal()
    try:
        existing = (
            db.query(PlatformCompany)
            .filter(
                (PlatformCompany.tenant_id == CHN_TENANT_ID)
                | (PlatformCompany.slug == CHN_SLUG)
            )
            .first()
        )
        if existing is not None:
            return False

        from migrations.seed_platform_company_chn import build_company

        db.add(build_company())
        db.commit()
        return True
    finally:
        db.close()


def ensure_tenancy_schema(engine: Engine) -> Dict[str, Any]:
    """Apply the additive Phase 2 migration when the columns are missing.

    Returns a status dictionary and never raises. Callers can log the result
    and continue starting the application; the status file is the durable
    record for deployments where stdout is not easily accessible.
    """
    status: Dict[str, Any] = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "status_path": STATUS_PATH,
        "already_present": False,
        "registry_created": False,
        "migration": None,
        "error": None,
    }

    try:
        if _tenancy_columns_present(engine):
            status["already_present"] = True
            return status

        status["registry_created"] = _ensure_chn_registry()

        from migrations.phase2_tenancy import apply_migration

        result = apply_migration(engine)
        status["migration"] = {
            "tables_processed": result.tables_processed,
            "columns_added": result.columns_added,
            "simple_indexes_created": result.simple_indexes_created,
            "composite_indexes_created": result.composite_indexes_created,
            "rows_backfilled": result.rows_backfilled,
            "rows_before": result.rows_before,
            "rows_after": result.rows_after,
            "migration_key_recorded": result.migration_key_recorded,
        }
    except Exception as exc:  # pragma: no cover - deployment safety net
        status["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        status["finished_at"] = datetime.now(timezone.utc).isoformat()
        _write_status(status)

    return status
