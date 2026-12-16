"""Create the Internal Team Chat schema and seed channel memberships.

Idempotent and additive:

* Creates only the ``chat_*`` tables (via SQLAlchemy metadata) and their
  indexes. Existing CRM tables are never altered, dropped or recreated.
* Derives department/team channel memberships from the existing Employee and
  Team rows for every tenant. No employee, team or message row is deleted.
* Records completion in ``wacrm_schema_migrations`` so repeated deploy runs
  are cheap.

Usage (from the ``backend`` directory):

    python -m migrations.apply_internal_chat_migration
"""

from __future__ import annotations

import os
import sys
from datetime import datetime

from sqlalchemy import inspect, text

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import models  # noqa: F401 - registers every ORM table on Base.metadata
from database import Base, SessionLocal, engine
from models.chat import (  # noqa: F401 - explicit table registration
    ChatChannel,
    ChatChannelMember,
    ChatMessage,
    ChatMessageAttachment,
    ChatMessageMention,
    ChatNotification,
    ChatPinnedMessage,
    ChatReadReceipt,
)
from models.employee import Employee
from models.team import Team
from services.chat_service import sync_chat_channels
from services.tenant_context import distinct_tenant_ids, tenant_scope

MIGRATION_KEY = "2026_internal_team_chat_v1"

CHAT_TABLES = (
    "chat_channels",
    "chat_channel_members",
    "chat_messages",
    "chat_message_attachments",
    "chat_pinned_messages",
    "chat_read_receipts",
    "chat_message_mentions",
    "chat_notifications",
)


def _ensure_migration_tracking(db) -> None:
    db.execute(
        text(
            "CREATE TABLE IF NOT EXISTS wacrm_schema_migrations ("
            "migration_key VARCHAR(191) NOT NULL PRIMARY KEY, "
            "applied_at DATETIME NOT NULL)"
        )
    )
    db.commit()


def _is_applied(db) -> bool:
    _ensure_migration_tracking(db)
    row = db.execute(
        text("SELECT 1 FROM wacrm_schema_migrations WHERE migration_key = :key"),
        {"key": MIGRATION_KEY},
    ).first()
    return row is not None


def _mark_applied(db) -> None:
    db.execute(
        text(
            "INSERT INTO wacrm_schema_migrations (migration_key, applied_at) "
            "VALUES (:key, :applied_at)"
        ),
        {"key": MIGRATION_KEY, "applied_at": datetime.utcnow()},
    )
    db.commit()


def _verify_tables() -> None:
    inspector = inspect(engine)
    existing = set(inspector.get_table_names())
    missing = [table for table in CHAT_TABLES if table not in existing]
    if missing:
        raise RuntimeError(
            "Internal Chat migration did not create: " + ", ".join(missing)
        )


def apply_migration() -> None:
    print("Applying Internal Team Chat schema migration...")

    # create_all is additive and idempotent: it creates only missing tables and
    # never alters an existing CRM table.
    Base.metadata.create_all(bind=engine)
    _verify_tables()

    db = SessionLocal()
    try:
        if _is_applied(db):
            print(f"Migration {MIGRATION_KEY} already applied. Nothing to do.")
            return

        tenants = distinct_tenant_ids(db, Employee, Team)
        total_created = 0
        total_added = 0
        total_removed = 0
        for tenant_id in tenants:
            with tenant_scope(db, tenant_id, enforce=True):
                stats = sync_chat_channels(db)
            total_created += stats.get("channels_created", 0)
            total_added += stats.get("members_added", 0)
            total_removed += stats.get("members_removed", 0)
            print(
                f"  tenant {tenant_id}: "
                f"{stats.get('channels_created', 0)} channel(s) created, "
                f"{stats.get('members_added', 0)} member(s) added, "
                f"{stats.get('members_removed', 0)} stale member(s) removed"
            )

        _mark_applied(db)
        print(
            "Internal Team Chat migration complete: "
            f"{len(tenants)} tenant(s), {total_created} channel(s) created, "
            f"{total_added} member(s) added, "
            f"{total_removed} stale member(s) removed."
        )
    finally:
        db.close()


if __name__ == "__main__":
    apply_migration()
