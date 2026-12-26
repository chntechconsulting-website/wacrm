"""Additive migration for Voice Gateway + SIP/WebRTC calling (Option B).

Run from the backend directory:
    python migrations/apply_voice_gateway_migration.py

Creates only the four new tenant-scoped tables:
- voice_gateways
- voice_gateway_channels
- employee_voice_assignments
- voice_call_sessions

Existing leads, customers, call logs, recordings, Office SIM mappings and
DooCTI settings are never altered or deleted. The FastAPI startup hook also
creates missing tables via ``Base.metadata.create_all``; this standalone script
is for deployments where startup schema sync is disabled or the service
account cannot run DDL during boot.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import inspect

from database import Base, engine
from models.voice_gateway import (
    EmployeeVoiceAssignment,
    VoiceCallSession,
    VoiceGateway,
    VoiceGatewayChannel,
)


VOICE_GATEWAY_TABLES = [
    VoiceGateway.__table__,
    VoiceGatewayChannel.__table__,
    EmployeeVoiceAssignment.__table__,
    VoiceCallSession.__table__,
]


def run_migration():
    print("=== Starting Voice Gateway DB Migration (additive) ===")
    existing_tables = set(inspect(engine).get_table_names())
    for table in VOICE_GATEWAY_TABLES:
        if table.name in existing_tables:
            print(f"Table {table.name} already exists; skipping.")
        else:
            print(f"Creating table {table.name}.")
    Base.metadata.create_all(
        bind=engine,
        tables=VOICE_GATEWAY_TABLES,
        checkfirst=True,
    )
    print("=== Voice Gateway DB Migration Completed ===")


if __name__ == "__main__":
    run_migration()
