"""
Idempotent migration for the Meta Conversions API outbox.

Creates only the additive ``meta_capi_events`` table (with its indexes). It
never alters existing CRM tables and intentionally adds no foreign-key
constraints so Meta event history never interferes with lead/attribution
deletion flows. Tenant CAPI settings are stored inside the existing
tenant-owned ``integration_configs`` META row (JSON), so no credential table
is added or modified.

Run from the backend directory:
    venv\\Scripts\\python.exe migrations\\apply_meta_capi_migration.py
"""

import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import models  # noqa: F401 - register every model on Base.metadata
from database import Base, engine
from models.meta_capi_event import MetaCapiEvent


def run_migration():
    print("=== Meta Conversions API migration (additive) ===")

    tables = [MetaCapiEvent.__table__]
    Base.metadata.create_all(bind=engine, tables=tables, checkfirst=True)

    from sqlalchemy import inspect

    inspector = inspect(engine)
    existing = set(inspector.get_table_names())
    if "meta_capi_events" in existing:
        columns = {
            col["name"] for col in inspector.get_columns("meta_capi_events")
        }
        required = {
            "id",
            "tenant_id",
            "lead_id",
            "attribution_id",
            "event_id",
            "event_name",
            "event_stage",
            "channel",
            "action_source",
            "status",
            "attempts",
            "next_attempt_at",
            "payload_json",
            "last_error",
            "response_json",
            "occurred_at",
            "created_at",
            "updated_at",
            "sent_at",
        }
        missing = sorted(required - columns)
        if missing:
            raise RuntimeError(
                "Table 'meta_capi_events' is missing column(s): "
                + ", ".join(missing)
            )
        print("OK: table 'meta_capi_events' exists.")
    else:
        raise RuntimeError("Expected table 'meta_capi_events' was not created.")

    print(
        "=== Migration finished. Existing CRM data was not modified. "
        "Configure the Dataset ID, CAPI token and test code in "
        "Settings > Meta Integration. ==="
    )


if __name__ == "__main__":
    run_migration()
