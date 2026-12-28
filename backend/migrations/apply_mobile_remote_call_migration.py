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

DEVICE_CALL_COLUMNS = {
    "answer_requested_at": "DATETIME NULL",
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
    table_names = set(inspector.get_table_names())
    is_mysql = engine.dialect.name == "mysql"

    # create_all() never ALTERs an existing table. Upgrade tables created by
    # earlier releases additively before touching any data.
    if "mobile_device_calls" in table_names:
        existing = {
            column["name"]
            for column in inspector.get_columns("mobile_device_calls")
        }
        with engine.begin() as connection:
            for name, definition in DEVICE_CALL_COLUMNS.items():
                if name in existing:
                    print(
                        f"Column mobile_device_calls.{name} already exists; skipping."
                    )
                    continue
                connection.execute(
                    text(
                        "ALTER TABLE mobile_device_calls "
                        f"ADD COLUMN {name} {definition}"
                    )
                )
                print(f"Added mobile_device_calls.{name}.")
        inspector = inspect(engine)
        indexes = {
            index["name"]
            for index in inspector.get_indexes("mobile_device_calls")
        }
        if "ix_mobile_device_calls_answer_requested_at" not in indexes:
            with engine.begin() as connection:
                if is_mysql:
                    connection.execute(
                        text(
                            "ALTER TABLE mobile_device_calls ADD INDEX "
                            "ix_mobile_device_calls_answer_requested_at "
                            "(answer_requested_at)"
                        )
                    )
                else:
                    connection.execute(
                        text(
                            "CREATE INDEX IF NOT EXISTS "
                            "ix_mobile_device_calls_answer_requested_at "
                            "ON mobile_device_calls (answer_requested_at)"
                        )
                    )
            print("Added mobile_device_calls answer_requested_at index.")

    if "call_logs" not in table_names:
        print("call_logs table does not exist yet; nothing else to alter.")
        print("=== Mobile Remote Call DB Migration Completed ===")
        return
    existing = {column["name"] for column in inspector.get_columns("call_logs")}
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
