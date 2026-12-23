"""Ensure the SALES_LEAD system role and its permission matrix exist.

Non-destructive and idempotent:

1. Creates the ``SALES_LEAD`` Role row only if it is missing.
2. Adds only missing ``RolePermission`` module rows from the canonical
   ``get_default_role_permissions("SALES_LEAD")`` defaults.
3. Never updates or removes permissions that an administrator has already
   customized, and never touches any other role or CRM data.
4. Records completion in ``wacrm_schema_migrations`` so restarts are cheap.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime

from sqlalchemy import text

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from database import SessionLocal
from models.role import Role, RolePermission
from services.permission_catalog import SYSTEM_MODULES
from services.permission_service import get_default_role_permissions

MIGRATION_KEY = "2026_sales_lead_role_v1"
ROLE_NAME = "SALES_LEAD"
ROLE_DISPLAY_NAME = "Sales Lead"
ROLE_DESCRIPTION = (
    "Leads a team of Sales Executives, monitors team leads, calls, "
    "follow-ups, and performance."
)


def _ensure_migration_tracking(db):
    db.execute(
        text(
            "CREATE TABLE IF NOT EXISTS wacrm_schema_migrations ("
            "migration_key VARCHAR(191) NOT NULL PRIMARY KEY, "
            "applied_at DATETIME NOT NULL)"
        )
    )


def _is_applied(db) -> bool:
    _ensure_migration_tracking(db)
    row = db.execute(
        text("SELECT 1 FROM wacrm_schema_migrations WHERE migration_key = :key"),
        {"key": MIGRATION_KEY},
    ).first()
    return row is not None


def apply_migration(db=None):
    """Apply the SALES_LEAD role permission seed. Returns a summary dict."""
    print("Applying SALES_LEAD role migration...")
    own_session = db is None
    session = db or SessionLocal()
    role_created = False
    created_permissions = 0
    existing_permissions = 0
    try:
        if _is_applied(session):
            print(f"Migration {MIGRATION_KEY} already applied. Nothing to do.")
            return {
                "applied": False,
                "role_created": False,
                "permissions_created": 0,
                "permissions_existing": 0,
            }

        role = (
            session.query(Role)
            .filter(Role.name == ROLE_NAME)
            .first()
        )
        if role is None:
            role = Role(
                name=ROLE_NAME,
                display_name=ROLE_DISPLAY_NAME,
                description=ROLE_DESCRIPTION,
                is_system=False,
                is_active=True,
            )
            session.add(role)
            session.flush()
            role_created = True
            print(f"  + created role {ROLE_NAME}")

        existing_modules = {
            (perm.module or "").strip().lower()
            for perm in session.query(RolePermission)
            .filter(RolePermission.role_id == role.id)
            .all()
        }
        defaults = get_default_role_permissions(ROLE_NAME)
        catalog_keys = [str(mod.get("key", "")).lower() for mod in SYSTEM_MODULES if mod.get("key")]
        module_keys = catalog_keys or sorted(defaults.keys())
        for mod_key in module_keys:
            if mod_key in existing_modules:
                existing_permissions += 1
                continue
            d = defaults.get(mod_key, {})
            session.add(
                RolePermission(
                    role_id=role.id,
                    module=mod_key,
                    has_access=bool(d.get("has_access", False)),
                    can_view=bool(d.get("can_view", False)),
                    can_create=bool(d.get("can_create", False)),
                    can_edit=bool(d.get("can_edit", False)),
                    can_delete=bool(d.get("can_delete", False)),
                    can_export=bool(d.get("can_export", False)),
                    can_approve=bool(d.get("can_approve", False)),
                    can_assign=bool(d.get("can_assign", False)),
                    can_call=bool(d.get("can_call", False)),
                    can_whatsapp=bool(d.get("can_whatsapp", False)),
                    view_scope=d.get("view_scope", "none") or "none",
                )
            )
            created_permissions += 1

        session.execute(
            text(
                "INSERT INTO wacrm_schema_migrations (migration_key, applied_at) "
                "VALUES (:key, :applied_at)"
            ),
            {"key": MIGRATION_KEY, "applied_at": datetime.utcnow()},
        )
        if own_session:
            session.commit()
        else:
            session.flush()
        print(
            "Done. "
            f"role_created={role_created}, permissions_created={created_permissions}, "
            f"permissions_existing={existing_permissions}"
        )
        return {
            "applied": True,
            "role_created": role_created,
            "permissions_created": created_permissions,
            "permissions_existing": existing_permissions,
        }
    except Exception:
        session.rollback()
        raise
    finally:
        if own_session:
            session.close()


if __name__ == "__main__":
    apply_migration()
