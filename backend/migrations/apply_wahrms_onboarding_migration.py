"""
Idempotent migration for the WA HRMS Onboarding API integration.

Creates only the five additive onboarding integration/mirror/event tables.
It never alters existing CRM tables.

Run from the backend directory:
    venv\\Scripts\\python.exe migrations\\apply_wahrms_onboarding_migration.py
"""

import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import models  # noqa: F401 - register every model on Base.metadata
from database import Base, engine
from models.wahrms_onboarding import (
    WahrmsOnboardingCase,
    WahrmsOnboardingIntegration,
    WahrmsOnboardingSyncCheckpoint,
    WahrmsOnboardingWebhookEvent,
    WahrmsOnboardingWebhookRejection,
)


def run_migration():
    print("=== WA HRMS onboarding integration migration (additive) ===")

    tables = [
        WahrmsOnboardingIntegration.__table__,
        WahrmsOnboardingCase.__table__,
        WahrmsOnboardingWebhookEvent.__table__,
        WahrmsOnboardingWebhookRejection.__table__,
        WahrmsOnboardingSyncCheckpoint.__table__,
    ]
    Base.metadata.create_all(bind=engine, tables=tables, checkfirst=True)

    from sqlalchemy import inspect

    inspector = inspect(engine)
    existing = set(inspector.get_table_names())
    expected = (
        "wahrms_onboarding_integration",
        "wahrms_onboarding_cases",
        "wahrms_onboarding_webhook_events",
        "wahrms_onboarding_webhook_rejections",
        "wahrms_onboarding_sync_checkpoints",
    )
    for table in expected:
        if table in existing:
            print(f"OK: table '{table}' exists.")
        else:
            raise RuntimeError(f"Expected table '{table}' was not created.")

    print("=== Migration finished. Existing CRM data was not modified. ===")


if __name__ == "__main__":
    run_migration()
