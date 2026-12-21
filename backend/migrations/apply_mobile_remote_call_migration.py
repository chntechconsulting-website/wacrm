"""Additive migration for Call via Mobile SIM (Web -> FCM -> Android Office SIM).

Run from the backend directory:
    python migrations/apply_mobile_remote_call_migration.py

The FastAPI startup hook creates the new tables via ``Base.metadata.create_all``
and adds the two call_logs columns automatically. This standalone script is for
deployments where startup schema sync is disabled or the service account cannot
run ALTER statements during boot.

Only new tables/columns/indexes are added. Existing leads, customers, call logs,
recordings and Office SIM mappings are never modified or deleted.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import inspect, text

from database import Base, engine
from models.call_log import CallLog  # noqa: F401 - ensure metadata is loaded
from models.mobile_call import MobileCallRequest, MobileDevice, MobileDeviceCall


CALLLOG_COLUMNS = {
    "call_origin": "VARCHAR(50) NULL",
    "remote_call_request_id": "VARCHAR(80) NULL",
}


def run_migration():
    print("=== Starting Mobile Remote Call DB Migration (additive) ===")
    Base.metadata.create_all(
        bind=engine,
        tables=[
            MobileDevice.__table__,
            MobileCallRequest.__table__,
            MobileDeviceCall.__table__,
        ],
        checkfirst=True,
    )
    inspector = inspect(engine)
    if "call_logs" not in inspector.get_table_names():
        print("call_logs table does not exist yet; nothing else to alter.")
        return
    existing = {column["name"] for column in inspector.get_columns("call_logs")}
    is_mysql = engine.dialect.name == "mysql"
    with engine.begin() as connection:
        for name, definition in CALLLOG_COLUMNS.items():
            if name in existing:
                print(f"Column call_logs.{name} already exists; skipping.")
                continue
            connection.execute(
                text(f"ALTER TABLE call_logs ADD COLUMN {name} {definition}")
            )
            print(f"Added call_logs.{name}.")
        indexes = {index["name"] for index in inspector.get_indexes("call_logs")}
        if "ix_call_logs_remote_call_request_id" not in indexes:
            if is_mysql:
                connection.execute(
                    text(
                        "ALTER TABLE call_logs ADD INDEX "
                        "ix_call_logs_remote_call_request_id "
                        "(remote_call_request_id)"
                    )
                )
            else:
                connection.execute(
                    text(
                        "CREATE INDEX IF NOT EXISTS "
                        "ix_call_logs_remote_call_request_id "
                        "ON call_logs (remote_call_request_id)"
                    )
                )
            print("Added call_logs remote_call_request_id index.")
    print("=== Mobile Remote Call DB Migration Completed ===")


if __name__ == "__main__":
    run_migration()
