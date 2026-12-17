"""Phase 2 additive tenancy migration for the existing CHN CRM.

What this script does
---------------------
1. Adds a nullable ``tenant_id VARCHAR(64)`` column to every tenant-owned CRM
   table (the same width as ``platform_companies.tenant_id``).
2. Creates a plain ``tenant_id`` index on each table plus composite
   tenant-first indexes for the hottest query paths.
3. Backfills every existing row with ``tnt_chn`` because CHN is the only
   tenant in the database.
4. Validates zero NULL tenant ids, allowed tenant values only, index presence
   and parent/child tenant consistency.
5. Records ``2026_phase2_tenancy_v1`` in ``wacrm_schema_migrations``.

What this script deliberately does NOT do
-----------------------------------------
- It does not create platform tables. Deploy the Phase 1/2 backend first so
  ``Base.metadata.create_all()`` creates them, then seed CHN with
  ``backend/migrations/seed_platform_company_chn.py --apply``.
- It does not add ``NOT NULL`` constraints.
- It does not replace global unique constraints with tenant-scoped ones.
- It does not move uploads, recordings or other files.
- It does not seed plans, prices or subscriptions.

Safety model
------------
- Dry-run is the default and performs read-only queries only.
- Apply refuses to run if a tenant-owned table already contains a non-CHN
  ``tenant_id`` value.
- Apply refuses to run without the CHN row in ``platform_companies`` unless
  ``--skip-registry-check`` is explicitly supplied for a dev/test database.
- Rollback drops only the Phase 2 indexes by default. Dropping the
  ``tenant_id`` columns requires ``--drop-columns --confirm-destructive`` and
  is refused when any non-CHN tenant value exists.

Examples
--------
Dry-run the production database (no writes)::

    backend\\venv\\Scripts\\python.exe backend\\migrations\\phase2_tenancy.py --plan

Dry-run a scratch copy by overriding only the database name::

    backend\\venv\\Scripts\\python.exe backend\\migrations\\phase2_tenancy.py ^
        --plan --database wa_crm_phase2_dryrun

Apply on the scratch copy after Phase 1 tables and the CHN registry row exist::

    backend\\venv\\Scripts\\python.exe backend\\migrations\\phase2_tenancy.py ^
        --apply --database wa_crm_phase2_dryrun

Verify::

    backend\\venv\\Scripts\\python.exe backend\\migrations\\phase2_tenancy.py ^
        --verify --database wa_crm_phase2_dryrun

Rollback indexes only (columns and data stay)::

    backend\\venv\\Scripts\\python.exe backend\\migrations\\phase2_tenancy.py ^
        --rollback --database wa_crm_phase2_dryrun
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Connection, Engine, make_url

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from config import settings  # noqa: E402


CHN_TENANT_ID = "tnt_chn"
MIGRATION_KEY = "2026_phase2_tenancy_v1"
TENANT_COLUMN = "tenant_id"
TENANT_COLUMN_TYPE = "VARCHAR(64)"

GLOBAL_TABLES = frozenset(
    {
        "wahrms_bundles",
        "wacrm_schema_migrations",
        # Global CRM authentication state. These tables deliberately have no
        # tenant_id: login throttling and per-user TOTP are keyed by user id.
        "login_throttle",
        "user_two_factor",
        # Permanent lead serial sequence. Numbers are CRM-wide and must never
        # be reissued, so this mapping is intentionally not tenant-scoped.
        "lead_numbers",
    }
)
PLATFORM_TABLE_PREFIXES = ("platform_", "superadmin")

# Explicit expected inventory. A new CRM table must be added here deliberately,
# otherwise apply stops instead of silently leaving a table without tenant_id.
TENANT_OWNED_TABLES: Tuple[str, ...] = (
    "audit_logs",
    "auto_assign_configs",
    "bd_access_grants",
    "bd_document_sign_events",
    "bd_document_signs",
    "brochure_enquiries",
    "call_logs",
    "call_note_history",
    "call_notes",
    "channel_partner_applications",
    "channel_partner_client_attributions",
    "channel_partner_commissions",
    "channel_partner_coupons",
    "channel_partner_integration",
    "channel_partner_leads",
    "channel_partner_logins",
    "channel_partner_payouts",
    "channel_partner_sync_checkpoints",
    "channel_partner_sync_runs",
    "channel_partner_webhook_events",
    "channel_partner_webhook_rejections",
    "channel_partners",
    "chat_channel_members",
    "chat_channels",
    "chat_message_attachments",
    "chat_message_mentions",
    "chat_messages",
    "chat_notifications",
    "chat_pinned_messages",
    "chat_read_receipts",
    "conversations",
    "crm_settings",
    "customer_pocs",
    "customer_subscriptions",
    "customers",
    "deletion_requests",
    "employee_activity_logs",
    "employee_leaves",
    "employee_office_sim",
    "employee_presence",
    "employees",
    "excel_import_batches",
    "field_visits",
    "finance_handoffs",
    "followup_history",
    "followups",
    "integration_configs",
    "integration_logs",
    "lead_activities",
    "lead_assignments",
    "lead_enquiries",
    "lead_status_history",
    "leads",
    "messages",
    "meta_connections",
    "meta_import_jobs",
    "meta_lead_events",
    "meta_lead_forms",
    "meta_pages",
    "monitoring_settings",
    "notifications",
    "payments",
    "proforma_payment_events",
    "quotations",
    "refund_requests",
    "role_permissions",
    "roles",
    "sales_targets",
    "subscription_history",
    "support_client_assignments",
    "support_coverage_assignments",
    "support_handoffs",
    "support_interactions",
    "teams",
    "trial_reminder_deliveries",
    "users",
    "whatsapp_ad_attributions",
    "whatsapp_coexistence_connections",
    "whatsapp_coexistence_events",
    "whatsapp_smb_contacts",
    "whatsapp_webhook_events",
    "workflow_timeline_events",
)

# Tenant-first composite indexes for genuinely hot query paths. Keep this list
# focused; every table already gets a plain tenant_id index.
TENANT_COMPOSITE_INDEXES: Dict[str, Tuple[Tuple[str, Tuple[str, ...]], ...]] = {
    "audit_logs": (("ix_audit_logs_tenant_created", ("tenant_id", "created_at")),),
    "call_logs": (
        ("ix_call_logs_tenant_lead", ("tenant_id", "lead_id")),
        ("ix_call_logs_tenant_started", ("tenant_id", "started_at")),
    ),
    "conversations": (
        ("ix_conversations_tenant_phone", ("tenant_id", "phone")),
        ("ix_conversations_tenant_assigned", ("tenant_id", "assigned_to")),
    ),
    "customer_subscriptions": (
        ("ix_cust_subs_tenant_customer", ("tenant_id", "customer_id")),
        ("ix_cust_subs_tenant_status", ("tenant_id", "status")),
    ),
    "customers": (("ix_customers_tenant_phone", ("tenant_id", "phone")),),
    "employee_activity_logs": (
        ("ix_emp_activity_tenant_emp", ("tenant_id", "employee_id")),
        ("ix_emp_activity_tenant_ts", ("tenant_id", "timestamp")),
    ),
    "employees": (
        ("ix_employees_tenant_email", ("tenant_id", "email")),
        ("ix_employees_tenant_status", ("tenant_id", "status")),
    ),
    "finance_handoffs": (
        ("ix_fin_handoffs_tenant_lead", ("tenant_id", "lead_id")),
        ("ix_fin_handoffs_tenant_status", ("tenant_id", "status")),
    ),
    "followups": (
        ("ix_followups_tenant_lead", ("tenant_id", "lead_id")),
        ("ix_followups_tenant_date", ("tenant_id", "followup_date")),
    ),
    "integration_configs": (
        ("ix_int_configs_tenant_type", ("tenant_id", "integration_type")),
    ),
    "integration_logs": (
        ("ix_int_logs_tenant_type", ("tenant_id", "integration_type")),
        ("ix_int_logs_tenant_created", ("tenant_id", "created_at")),
    ),
    "lead_activities": (
        ("ix_lead_activities_tenant_lead", ("tenant_id", "lead_id")),
        ("ix_lead_activities_tenant_created", ("tenant_id", "created_at")),
    ),
    "lead_assignments": (
        ("ix_lead_assignments_tenant_lead", ("tenant_id", "lead_id")),
    ),
    "lead_status_history": (
        ("ix_lead_status_tenant_lead", ("tenant_id", "lead_id")),
    ),
    "leads": (
        ("ix_leads_tenant_status", ("tenant_id", "status")),
        ("ix_leads_tenant_assigned", ("tenant_id", "assigned_to")),
        ("ix_leads_tenant_created", ("tenant_id", "created_at")),
    ),
    "messages": (
        ("ix_messages_tenant_conversation", ("tenant_id", "conversation_id")),
    ),
    "meta_lead_events": (
        ("ix_meta_events_tenant_leadgen", ("tenant_id", "leadgen_id")),
        ("ix_meta_events_tenant_status", ("tenant_id", "status")),
    ),
    "meta_lead_forms": (
        ("ix_meta_forms_tenant_form", ("tenant_id", "form_id")),
    ),
    "meta_pages": (("ix_meta_pages_tenant_page", ("tenant_id", "page_id")),),
    "notifications": (
        ("ix_notifications_tenant_user", ("tenant_id", "user_id")),
        ("ix_notifications_tenant_read", ("tenant_id", "is_read")),
    ),
    "payments": (
        ("ix_payments_tenant_lead", ("tenant_id", "lead_id")),
        ("ix_payments_tenant_status", ("tenant_id", "status")),
    ),
    "quotations": (
        ("ix_quotations_tenant_status", ("tenant_id", "status")),
        ("ix_quotations_tenant_customer", ("tenant_id", "customer_id")),
        ("ix_quotations_tenant_doc", ("tenant_id", "doc_number")),
    ),
    "role_permissions": (
        ("ix_role_perms_tenant_role", ("tenant_id", "role_id")),
    ),
    "roles": (("ix_roles_tenant_name", ("tenant_id", "name")),),
    "subscription_history": (
        ("ix_sub_history_tenant_sub", ("tenant_id", "subscription_id")),
    ),
    "support_handoffs": (
        ("ix_support_handoffs_tenant_lead", ("tenant_id", "lead_id")),
        ("ix_support_handoffs_tenant_status", ("tenant_id", "onboarding_status")),
    ),
    "users": (
        ("ix_users_tenant_username", ("tenant_id", "username")),
        ("ix_users_tenant_role", ("tenant_id", "role")),
    ),
    "workflow_timeline_events": (
        ("ix_workflow_events_tenant_lead", ("tenant_id", "lead_id")),
    ),
}

# Parent/child tenant consistency checks. A mismatch means a child row was
# assigned to a different tenant than its parent. Existing orphan rows are not
# counted here: only rows where both sides exist and disagree.
CONSISTENCY_CHECKS: Tuple[Tuple[str, str, str], ...] = (
    ("employees", "user_id", "users"),
    ("role_permissions", "role_id", "roles"),
    ("leads", "assigned_to", "employees"),
    ("lead_activities", "lead_id", "leads"),
    ("lead_assignments", "lead_id", "leads"),
    ("lead_assignments", "assigned_to", "employees"),
    ("lead_status_history", "lead_id", "leads"),
    ("followups", "lead_id", "leads"),
    ("followups", "assigned_to", "employees"),
    ("customers", "converted_from_lead", "leads"),
    ("customer_pocs", "customer_id", "customers"),
    ("quotations", "lead_id", "leads"),
    ("quotations", "customer_id", "customers"),
    ("payments", "lead_id", "leads"),
    ("payments", "customer_id", "customers"),
    ("payments", "invoice_id", "quotations"),
    ("customer_subscriptions", "customer_id", "customers"),
    ("subscription_history", "subscription_id", "customer_subscriptions"),
    ("conversations", "lead_id", "leads"),
    ("messages", "conversation_id", "conversations"),
    ("notifications", "user_id", "users"),
    ("finance_handoffs", "lead_id", "leads"),
    ("support_handoffs", "lead_id", "leads"),
    ("support_interactions", "lead_id", "leads"),
    ("workflow_timeline_events", "lead_id", "leads"),
    ("call_logs", "lead_id", "leads"),
    ("field_visits", "lead_id", "leads"),
    ("meta_lead_events", "lead_id", "leads"),
)


class MigrationError(RuntimeError):
    """Raised when a safety guard or verification check fails."""


@dataclass
class RegistryStatus:
    ready: bool
    message: str


@dataclass
class TableState:
    table: str
    rows: int
    has_tenant_column: bool
    tenant_nullable: Optional[bool]
    tenant_type: Optional[str]
    null_rows: int
    tenant_values: Dict[str, int] = field(default_factory=dict)
    index_columns: Dict[str, List[str]] = field(default_factory=dict)


@dataclass
class MigrationPlan:
    database: str
    tenant_id: str
    existing_tables: int
    target_tables: List[str]
    missing_tables: List[str]
    unexpected_tables: List[str]
    global_tables_present: List[str]
    platform_tables_present: List[str]
    table_states: List[TableState]
    columns_to_add: List[str]
    simple_indexes_to_create: List[Tuple[str, str]]
    composite_indexes_to_create: List[Tuple[str, str, List[str]]]
    unsupported_composite_indexes: List[Tuple[str, str, str]]
    rows_to_backfill: int
    registry: RegistryStatus
    migration_applied: bool

    @property
    def total_rows(self) -> int:
        return sum(state.rows for state in self.table_states)


@dataclass
class VerificationResult:
    ok: bool
    errors: List[str]
    warnings: List[str]
    checked_tables: int
    total_rows: int
    null_rows: int
    mismatches: Dict[str, int]
    migration_key_present: bool


@dataclass
class ApplyResult:
    tables_processed: int
    columns_added: int
    simple_indexes_created: int
    composite_indexes_created: int
    rows_backfilled: int
    rows_before: int
    rows_after: int
    migration_key_recorded: bool
    already_applied: bool


@dataclass
class RollbackResult:
    indexes_dropped: int
    columns_dropped: int
    migration_key_removed: bool
    rows_before: int
    rows_after: int
    columns_retained: bool


def _is_platform_table(table: str) -> bool:
    return any(table.startswith(prefix) for prefix in PLATFORM_TABLE_PREFIXES)


def _quote(connection: Connection, identifier: str) -> str:
    return connection.dialect.identifier_preparer.quote(identifier)


def _utcnow_naive() -> datetime:
    """UTC timestamp without tzinfo, matching the existing MySQL DATETIME data."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _safe_database_label(url) -> str:
    return f"{url.drivername}://{url.host or '-'}:{url.port or '-'}/{url.database or '-'}"


def _get_table_names(inspector) -> Set[str]:
    return set(inspector.get_table_names())


def _get_column_map(inspector, table: str) -> Dict[str, dict]:
    return {column["name"]: column for column in inspector.get_columns(table)}


def _get_index_columns(inspector, table: str) -> Dict[str, List[str]]:
    indexes: Dict[str, List[str]] = {}
    for index in inspector.get_indexes(table):
        name = index.get("name")
        columns = index.get("column_names") or []
        if name and columns:
            indexes[str(name)] = [str(column) for column in columns]
    for unique in inspector.get_unique_constraints(table):
        name = unique.get("name")
        columns = unique.get("column_names") or []
        if name and columns:
            indexes.setdefault(str(name), [str(column) for column in columns])
    return indexes


def _has_index_on_columns(index_columns: Dict[str, List[str]], columns: Sequence[str]) -> bool:
    wanted = list(columns)
    return any(existing == wanted for existing in index_columns.values())


def _table_exists(inspector, table: str) -> bool:
    return table in _get_table_names(inspector)


def _migration_key_present(connection: Connection, inspector) -> bool:
    if "wacrm_schema_migrations" not in _get_table_names(inspector):
        return False
    row = connection.execute(
        text(
            "SELECT 1 FROM wacrm_schema_migrations "
            "WHERE migration_key = :key"
        ),
        {"key": MIGRATION_KEY},
    ).first()
    return row is not None


def _registry_status(connection: Connection, inspector) -> RegistryStatus:
    if "platform_companies" not in _get_table_names(inspector):
        return RegistryStatus(
            ready=False,
            message=(
                "platform_companies is missing. Deploy the Phase 1/2 backend "
                "(create_all) before applying the tenancy migration."
            ),
        )

    row = connection.execute(
        text(
            "SELECT tenant_id, status, is_active FROM platform_companies "
            "WHERE tenant_id = :tenant"
        ),
        {"tenant": CHN_TENANT_ID},
    ).first()
    if row is None:
        return RegistryStatus(
            ready=False,
            message=(
                "CHN registry row is missing. Run "
                "backend/migrations/seed_platform_company_chn.py --apply first."
            ),
        )

    mapping = row._mapping
    status = mapping.get("status")
    is_active = mapping.get("is_active")
    state = "active" if is_active else "inactive"
    return RegistryStatus(
        ready=True,
        message=(
            f"CHN registry row present (tenant_id={CHN_TENANT_ID}, "
            f"status={status}, {state})."
        ),
    )


def _collect_table_state(
    connection: Connection,
    inspector,
    table: str,
    tenant_id: str,
) -> TableState:
    quoted = _quote(connection, table)
    rows = int(
        connection.execute(text(f"SELECT COUNT(*) FROM {quoted}")).scalar() or 0
    )
    columns = _get_column_map(inspector, table)
    tenant_column = columns.get(TENANT_COLUMN)

    null_rows = 0
    tenant_values: Dict[str, int] = {}
    if tenant_column is not None:
        null_rows = int(
            connection.execute(
                text(
                    f"SELECT COUNT(*) FROM {quoted} "
                    f"WHERE {_quote(connection, TENANT_COLUMN)} IS NULL"
                )
            ).scalar()
            or 0
        )
        rows_by_tenant = connection.execute(
            text(
                f"SELECT {_quote(connection, TENANT_COLUMN)} AS tenant_value, "
                f"COUNT(*) AS row_count FROM {quoted} "
                f"WHERE {_quote(connection, TENANT_COLUMN)} IS NOT NULL "
                f"GROUP BY {_quote(connection, TENANT_COLUMN)}"
            )
        ).all()
        tenant_values = {
            str(row.tenant_value): int(row.row_count) for row in rows_by_tenant
        }

    return TableState(
        table=table,
        rows=rows,
        has_tenant_column=tenant_column is not None,
        tenant_nullable=(
            bool(tenant_column.get("nullable")) if tenant_column else None
        ),
        tenant_type=(
            str(tenant_column.get("type")) if tenant_column else None
        ),
        null_rows=null_rows,
        tenant_values=tenant_values,
        index_columns=_get_index_columns(inspector, table),
    )


def build_plan(
    engine: Engine,
    tenant_id: str = CHN_TENANT_ID,
    allow_schema_drift: bool = False,
) -> MigrationPlan:
    """Build a read-only plan. No DDL or DML is executed."""
    with engine.connect() as connection:
        inspector = inspect(connection)
        existing = _get_table_names(inspector)
        expected = set(TENANT_OWNED_TABLES)
        missing = sorted(expected - existing)
        actual_tenant_tables = {
            table
            for table in existing
            if table not in GLOBAL_TABLES and not _is_platform_table(table)
        }
        unexpected = sorted(actual_tenant_tables - expected)

        if (missing or unexpected) and not allow_schema_drift:
            details = []
            if missing:
                details.append(f"missing tables: {', '.join(missing)}")
            if unexpected:
                details.append(
                    "unexpected non-platform tables: "
                    + ", ".join(unexpected)
                )
            raise MigrationError(
                "Schema drift detected (refusing to guess). " + "; ".join(details)
            )

        target_tables = sorted(expected & existing)
        states = [
            _collect_table_state(connection, inspector, table, tenant_id)
            for table in target_tables
        ]

        columns_to_add = [
            state.table for state in states if not state.has_tenant_column
        ]

        simple_indexes_to_create: List[Tuple[str, str]] = []
        for state in states:
            # A planned tenant_id column will exist before indexes are created,
            # so absence of the column is not a reason to skip its index.
            if not _has_index_on_columns(
                state.index_columns, (TENANT_COLUMN,)
            ):
                simple_indexes_to_create.append(
                    (state.table, f"ix_{state.table}_tenant_id")
                )

        composite_indexes_to_create: List[Tuple[str, str, List[str]]] = []
        unsupported_composite_indexes: List[Tuple[str, str, str]] = []
        for table in sorted(TENANT_COMPOSITE_INDEXES):
            if table not in target_tables:
                continue
            columns = _get_column_map(inspector, table)
            state = next(state for state in states if state.table == table)
            # tenant_id is added earlier in the apply phase, so treat it as
            # available when deciding whether a composite index can be built.
            available_columns = set(columns)
            available_columns.add(TENANT_COLUMN)
            for index_name, index_columns in TENANT_COMPOSITE_INDEXES[table]:
                missing_columns = [
                    column
                    for column in index_columns
                    if column not in available_columns
                ]
                if missing_columns:
                    unsupported_composite_indexes.append(
                        (table, index_name, ", ".join(missing_columns))
                    )
                    continue
                if not _has_index_on_columns(
                    state.index_columns, index_columns
                ):
                    composite_indexes_to_create.append(
                        (table, index_name, list(index_columns))
                    )

        # When the column does not exist yet, every row becomes a NULL row
        # immediately after the ALTER TABLE and must be backfilled.
        rows_to_backfill = sum(
            state.null_rows if state.has_tenant_column else state.rows
            for state in states
        )
        registry = _registry_status(connection, inspector)
        migration_applied = _migration_key_present(connection, inspector)

        return MigrationPlan(
            database=_safe_database_label(engine.url),
            tenant_id=tenant_id,
            existing_tables=len(existing),
            target_tables=target_tables,
            missing_tables=missing,
            unexpected_tables=unexpected,
            global_tables_present=sorted(existing & GLOBAL_TABLES),
            platform_tables_present=sorted(
                table for table in existing if _is_platform_table(table)
            ),
            table_states=states,
            columns_to_add=columns_to_add,
            simple_indexes_to_create=simple_indexes_to_create,
            composite_indexes_to_create=composite_indexes_to_create,
            unsupported_composite_indexes=unsupported_composite_indexes,
            rows_to_backfill=rows_to_backfill,
            registry=registry,
            migration_applied=migration_applied,
        )


def _foreign_tenant_rows(
    connection: Connection,
    inspector,
    tables: Iterable[str],
    tenant_id: str,
) -> Dict[str, int]:
    foreign: Dict[str, int] = {}
    for table in tables:
        columns = _get_column_map(inspector, table)
        if TENANT_COLUMN not in columns:
            continue
        quoted = _quote(connection, table)
        tenant = _quote(connection, TENANT_COLUMN)
        count = int(
            connection.execute(
                text(
                    f"SELECT COUNT(*) FROM {quoted} "
                    f"WHERE {tenant} IS NOT NULL AND {tenant} <> :tenant"
                ),
                {"tenant": tenant_id},
            ).scalar()
            or 0
        )
        if count:
            foreign[table] = count
    return foreign


def _ensure_migration_table(connection: Connection) -> None:
    connection.execute(
        text(
            "CREATE TABLE IF NOT EXISTS wacrm_schema_migrations ("
            "migration_key VARCHAR(191) NOT NULL PRIMARY KEY, "
            "applied_at DATETIME NOT NULL)"
        )
    )


def _record_migration_key(connection: Connection) -> None:
    _ensure_migration_table(connection)
    existing = connection.execute(
        text(
            "SELECT 1 FROM wacrm_schema_migrations "
            "WHERE migration_key = :key"
        ),
        {"key": MIGRATION_KEY},
    ).first()
    if existing is None:
        connection.execute(
            text(
                "INSERT INTO wacrm_schema_migrations "
                "(migration_key, applied_at) VALUES (:key, :applied_at)"
            ),
            {"key": MIGRATION_KEY, "applied_at": _utcnow_naive()},
        )


def _remove_migration_key(connection: Connection, inspector) -> bool:
    if "wacrm_schema_migrations" not in _get_table_names(inspector):
        return False
    result = connection.execute(
        text(
            "DELETE FROM wacrm_schema_migrations "
            "WHERE migration_key = :key"
        ),
        {"key": MIGRATION_KEY},
    )
    return bool(result.rowcount)


def _add_tenant_column(connection: Connection, table: str) -> None:
    quoted_table = _quote(connection, table)
    quoted_column = _quote(connection, TENANT_COLUMN)
    connection.execute(
        text(
            f"ALTER TABLE {quoted_table} ADD COLUMN "
            f"{quoted_column} {TENANT_COLUMN_TYPE} NULL"
        )
    )


def _create_index(
    connection: Connection,
    table: str,
    index_name: str,
    columns: Sequence[str],
) -> None:
    quoted_table = _quote(connection, table)
    quoted_index = _quote(connection, index_name)
    quoted_columns = ", ".join(_quote(connection, column) for column in columns)
    connection.execute(
        text(f"CREATE INDEX {quoted_index} ON {quoted_table} ({quoted_columns})")
    )


def _backfill_table(connection: Connection, table: str, tenant_id: str) -> int:
    quoted_table = _quote(connection, table)
    quoted_column = _quote(connection, TENANT_COLUMN)
    result = connection.execute(
        text(
            f"UPDATE {quoted_table} SET {quoted_column} = :tenant "
            f"WHERE {quoted_column} IS NULL"
        ),
        {"tenant": tenant_id},
    )
    return max(0, int(result.rowcount or 0))


def _assert_column_compatible(state: TableState) -> None:
    if not state.has_tenant_column:
        return
    if not state.tenant_nullable:
        raise MigrationError(
            f"{state.table}.tenant_id is NOT NULL. Phase 2 requires a nullable "
            "column; repair it manually before applying."
        )
    if state.tenant_type is None or "VARCHAR(64)" not in state.tenant_type.upper():
        raise MigrationError(
            f"{state.table}.tenant_id has type {state.tenant_type!r}; expected "
            "VARCHAR(64). Repair it manually before applying."
        )


def verify_migration(
    engine: Engine,
    tenant_id: str = CHN_TENANT_ID,
    require_key: bool = True,
    allow_schema_drift: bool = False,
) -> VerificationResult:
    """Verify the applied schema and data. Read-only."""
    errors: List[str] = []
    warnings: List[str] = []

    plan = build_plan(
        engine,
        tenant_id=tenant_id,
        allow_schema_drift=allow_schema_drift,
    )

    if require_key and not plan.migration_applied:
        errors.append(
            f"Migration key {MIGRATION_KEY!r} is not recorded in "
            "wacrm_schema_migrations."
        )
    if plan.missing_tables:
        errors.append(
            "Expected tenant tables missing: " + ", ".join(plan.missing_tables)
        )
    if plan.unexpected_tables:
        warnings.append(
            "Non-platform tables outside the expected inventory were not "
            "modified: " + ", ".join(plan.unexpected_tables)
        )

    for state in plan.table_states:
        if not state.has_tenant_column:
            errors.append(f"{state.table}: tenant_id column is missing.")
            continue
        if not state.tenant_nullable:
            errors.append(
                f"{state.table}: tenant_id must remain nullable in Phase 2."
            )
        if state.tenant_type is None or "VARCHAR(64)" not in state.tenant_type.upper():
            errors.append(
                f"{state.table}: tenant_id type is {state.tenant_type!r}, "
                "expected VARCHAR(64)."
            )
        if state.null_rows:
            errors.append(
                f"{state.table}: {state.null_rows} row(s) have tenant_id IS NULL."
            )
        for value, count in sorted(state.tenant_values.items()):
            if value != tenant_id:
                errors.append(
                    f"{state.table}: {count} row(s) use tenant_id={value!r}; "
                    f"expected only {tenant_id!r}."
                )

    for table, index_name in plan.simple_indexes_to_create:
        errors.append(
            f"{table}: missing tenant index (planned name {index_name})."
        )
    for table, index_name, columns in plan.composite_indexes_to_create:
        errors.append(
            f"{table}: missing composite index {index_name} "
            f"({', '.join(columns)})."
        )
    for table, index_name, missing_columns in plan.unsupported_composite_indexes:
        warnings.append(
            f"{table}: composite index {index_name} skipped because columns are "
            f"missing: {missing_columns}."
        )

    mismatches: Dict[str, int] = {}
    with engine.connect() as connection:
        inspector = inspect(connection)
        known = _get_table_names(inspector)
        for child_table, child_column, parent_table in CONSISTENCY_CHECKS:
            if child_table not in known or parent_table not in known:
                continue
            child_columns = _get_column_map(inspector, child_table)
            parent_columns = _get_column_map(inspector, parent_table)
            if (
                TENANT_COLUMN not in child_columns
                or TENANT_COLUMN not in parent_columns
                or child_column not in child_columns
                or "id" not in parent_columns
            ):
                continue
            child_quoted = _quote(connection, child_table)
            parent_quoted = _quote(connection, parent_table)
            child_tenant = _quote(connection, TENANT_COLUMN)
            parent_tenant = _quote(connection, TENANT_COLUMN)
            child_key = _quote(connection, child_column)
            parent_key = _quote(connection, "id")
            count = int(
                connection.execute(
                    text(
                        f"SELECT COUNT(*) FROM {child_quoted} c "
                        f"JOIN {parent_quoted} p ON c.{child_key} = p.{parent_key} "
                        f"WHERE c.{child_tenant} IS NOT NULL "
                        f"AND p.{parent_tenant} IS NOT NULL "
                        f"AND c.{child_tenant} <> p.{parent_tenant}"
                    )
                ).scalar()
                or 0
            )
            if count:
                label = f"{child_table}.{child_column} -> {parent_table}.id"
                mismatches[label] = count
                errors.append(
                    f"{label}: {count} parent/child tenant mismatch(es)."
                )

    return VerificationResult(
        ok=not errors,
        errors=errors,
        warnings=warnings,
        checked_tables=len(plan.table_states),
        total_rows=plan.total_rows,
        null_rows=plan.rows_to_backfill,
        mismatches=mismatches,
        migration_key_present=plan.migration_applied,
    )


def apply_migration(
    engine: Engine,
    tenant_id: str = CHN_TENANT_ID,
    skip_registry_check: bool = False,
    allow_schema_drift: bool = False,
) -> ApplyResult:
    """Apply or repair the Phase 2 tenancy schema.

    Idempotent: existing columns/indexes are left alone. Re-running repairs a
    partial apply and backfills rows created after the first apply.
    """
    plan = build_plan(
        engine,
        tenant_id=tenant_id,
        allow_schema_drift=allow_schema_drift,
    )

    if not plan.registry.ready and not skip_registry_check:
        raise MigrationError(
            "CHN registry check failed: " + plan.registry.message
        )
    if plan.missing_tables:
        raise MigrationError(
            "Expected tenant tables missing: " + ", ".join(plan.missing_tables)
        )

    for state in plan.table_states:
        _assert_column_compatible(state)

    with engine.connect() as connection:
        inspector = inspect(connection)
        foreign = _foreign_tenant_rows(
            connection, inspector, plan.target_tables, tenant_id
        )
    if foreign:
        details = ", ".join(f"{table}={count}" for table, count in foreign.items())
        raise MigrationError(
            "Refusing to apply the CHN backfill because non-CHN tenant values "
            f"already exist: {details}"
        )

    rows_before = plan.total_rows
    columns_added = 0
    simple_indexes_created = 0
    composite_indexes_created = 0
    rows_backfilled = 0

    with engine.begin() as connection:
        for state in plan.table_states:
            if not state.has_tenant_column:
                _add_tenant_column(connection, state.table)
                columns_added += 1

        # Refresh the inspector after DDL so index decisions use current state.
        connection_inspector = inspect(connection)
        for state in plan.table_states:
            if not _has_index_on_columns(
                _get_index_columns(connection_inspector, state.table),
                (TENANT_COLUMN,),
            ):
                _create_index(
                    connection,
                    state.table,
                    f"ix_{state.table}_tenant_id",
                    (TENANT_COLUMN,),
                )
                simple_indexes_created += 1

        for table, index_name, columns in plan.composite_indexes_to_create:
            _create_index(connection, table, index_name, columns)
            composite_indexes_created += 1

        for state in plan.table_states:
            rows_backfilled += _backfill_table(connection, state.table, tenant_id)

        _record_migration_key(connection)

    verification = verify_migration(
        engine,
        tenant_id=tenant_id,
        require_key=True,
        allow_schema_drift=allow_schema_drift,
    )
    if not verification.ok:
        raise MigrationError(
            "Post-apply verification failed:\n- "
            + "\n- ".join(verification.errors)
        )

    rows_after = verification.total_rows
    if rows_after != rows_before:
        raise MigrationError(
            f"Row-count parity failed after apply: before={rows_before}, "
            f"after={rows_after}."
        )

    return ApplyResult(
        tables_processed=len(plan.table_states),
        columns_added=columns_added,
        simple_indexes_created=simple_indexes_created,
        composite_indexes_created=composite_indexes_created,
        rows_backfilled=rows_backfilled,
        rows_before=rows_before,
        rows_after=rows_after,
        migration_key_recorded=True,
        already_applied=plan.migration_applied,
    )


def _phase2_index_names(table: str) -> Set[str]:
    names = {f"ix_{table}_tenant_id"}
    for index_name, _columns in TENANT_COMPOSITE_INDEXES.get(table, ()):
        names.add(index_name)
    return names


def rollback_migration(
    engine: Engine,
    tenant_id: str = CHN_TENANT_ID,
    drop_columns: bool = False,
    confirm_destructive: bool = False,
    allow_schema_drift: bool = False,
) -> RollbackResult:
    """Remove Phase 2 indexes, optionally drop the nullable columns.

    Default rollback is non-destructive: it removes only indexes and the
    migration key. ``tenant_id`` columns and their backfilled values remain,
    so the application keeps working and re-apply is fast.

    Dropping columns requires ``drop_columns=True`` and
    ``confirm_destructive=True``. It is refused if any non-CHN tenant value is
    present. Row counts are checked before and after.
    """
    if drop_columns and not confirm_destructive:
        raise MigrationError(
            "Refusing to drop tenant_id columns without "
            "--confirm-destructive."
        )

    plan = build_plan(
        engine,
        tenant_id=tenant_id,
        allow_schema_drift=allow_schema_drift,
    )
    rows_before = plan.total_rows

    with engine.connect() as connection:
        inspector = inspect(connection)
        if drop_columns:
            foreign = _foreign_tenant_rows(
                connection, inspector, plan.target_tables, tenant_id
            )
            if foreign:
                details = ", ".join(
                    f"{table}={count}" for table, count in foreign.items()
                )
                raise MigrationError(
                    "Refusing to drop tenant_id columns because non-CHN tenant "
                    f"values exist: {details}"
                )

            unmanaged_indexes: List[str] = []
            for table in plan.target_tables:
                columns = _get_column_map(inspector, table)
                if TENANT_COLUMN not in columns:
                    continue
                managed = _phase2_index_names(table)
                for index_name, index_columns in _get_index_columns(
                    inspector, table
                ).items():
                    if (
                        TENANT_COLUMN in index_columns
                        and index_name not in managed
                    ):
                        unmanaged_indexes.append(f"{table}.{index_name}")
            if unmanaged_indexes:
                raise MigrationError(
                    "Refusing to drop columns while unmanaged indexes reference "
                    "tenant_id: " + ", ".join(unmanaged_indexes)
                )

    indexes_dropped = 0
    columns_dropped = 0
    with engine.begin() as connection:
        inspector = inspect(connection)
        for table in plan.target_tables:
            existing_indexes = _get_index_columns(inspector, table)
            for index_name in sorted(_phase2_index_names(table)):
                if index_name not in existing_indexes:
                    continue
                quoted_table = _quote(connection, table)
                quoted_index = _quote(connection, index_name)
                if connection.dialect.name == "mysql":
                    connection.execute(
                        text(
                            f"ALTER TABLE {quoted_table} "
                            f"DROP INDEX {quoted_index}"
                        )
                    )
                else:
                    connection.execute(
                        text(f"DROP INDEX {quoted_index}")
                    )
                indexes_dropped += 1

        if drop_columns:
            for table in plan.target_tables:
                columns = _get_column_map(inspector, table)
                if TENANT_COLUMN not in columns:
                    continue
                quoted_table = _quote(connection, table)
                quoted_column = _quote(connection, TENANT_COLUMN)
                connection.execute(
                    text(
                        f"ALTER TABLE {quoted_table} "
                        f"DROP COLUMN {quoted_column}"
                    )
                )
                columns_dropped += 1

        key_removed = _remove_migration_key(connection, inspector)

    with engine.connect() as connection:
        rows_after = 0
        inspector = inspect(connection)
        for table in plan.target_tables:
            quoted_table = _quote(connection, table)
            rows_after += int(
                connection.execute(
                    text(f"SELECT COUNT(*) FROM {quoted_table}")
                ).scalar()
                or 0
            )

    if rows_after != rows_before:
        raise MigrationError(
            f"Row-count parity failed after rollback: before={rows_before}, "
            f"after={rows_after}."
        )

    return RollbackResult(
        indexes_dropped=indexes_dropped,
        columns_dropped=columns_dropped,
        migration_key_removed=key_removed,
        rows_before=rows_before,
        rows_after=rows_after,
        columns_retained=not drop_columns,
    )


def _print_header(action: str, plan_or_label) -> None:
    print("=" * 72)
    print(f"PHASE 2 TENANCY - {action}")
    print("=" * 72)
    if isinstance(plan_or_label, MigrationPlan):
        print(f"Database: {plan_or_label.database}")
    else:
        print(f"Database: {plan_or_label}")


def print_plan(plan: MigrationPlan, verbose: bool = False) -> None:
    _print_header("DRY RUN (read-only, no writes)", plan)
    print(f"Tenant: {plan.tenant_id}")
    print(
        f"Tables: existing={plan.existing_tables}, "
        f"tenant-owned targets={len(plan.target_tables)}, "
        f"rows={plan.total_rows}"
    )
    print(f"Global tables present: {', '.join(plan.global_tables_present) or '-'}")
    print(
        "Platform tables present: "
        f"{', '.join(plan.platform_tables_present) or '-'}"
    )
    if plan.missing_tables:
        print(f"MISSING expected tables: {', '.join(plan.missing_tables)}")
    if plan.unexpected_tables:
        print(
            "UNEXPECTED non-platform tables (would be skipped): "
            f"{', '.join(plan.unexpected_tables)}"
        )

    print("-" * 72)
    print(f"Registry: {'READY' if plan.registry.ready else 'NOT READY'}")
    print(f"  {plan.registry.message}")
    print(
        "Migration key: "
        f"{'recorded' if plan.migration_applied else 'not recorded'}"
    )
    print("-" * 72)
    print(
        f"Planned: add {len(plan.columns_to_add)} column(s), "
        f"create {len(plan.simple_indexes_to_create)} tenant index(es), "
        f"create {len(plan.composite_indexes_to_create)} composite index(es), "
        f"backfill {plan.rows_to_backfill} row(s)."
    )

    if plan.columns_to_add:
        print(
            f"Columns to add ({len(plan.columns_to_add)}): "
            + ", ".join(plan.columns_to_add)
        )
    if plan.unsupported_composite_indexes:
        print("Composite indexes skipped (missing columns):")
        for table, index_name, missing_columns in plan.unsupported_composite_indexes:
            print(f"  - {table}.{index_name}: missing {missing_columns}")

    if verbose:
        print("-" * 72)
        print("Per-table state:")
        for state in plan.table_states:
            if state.has_tenant_column:
                column_state = (
                    f"column={'nullable' if state.tenant_nullable else 'NOT NULL'}, "
                    f"nulls={state.null_rows}, "
                    f"tenants={state.tenant_values or '{}'}"
                )
            else:
                column_state = "column=MISSING"
            print(f"  {state.table}: rows={state.rows}, {column_state}")
    else:
        pending = [
            state
            for state in plan.table_states
            if not state.has_tenant_column or state.null_rows
        ]
        if pending:
            print("-" * 72)
            print("Tables with pending work:")
            for state in pending:
                print(
                    f"  {state.table}: rows={state.rows}, "
                    f"column={'present' if state.has_tenant_column else 'missing'}, "
                    f"nulls={state.null_rows}"
                )

    print("-" * 72)
    if not plan.registry.ready:
        print("Dry-run result: NOT READY to apply (registry check failed).")
    elif plan.missing_tables:
        print("Dry-run result: NOT READY to apply (schema drift).")
    else:
        print("Dry-run result: plan is executable on this database.")
    print("No database change was made.")


def _write_json_report(path: str, payload: dict) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=True, default=str)
    print(f"JSON report written to {path}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Additive Phase 2 tenancy migration for the CHN CRM. "
            "Dry-run is the default."
        )
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help=(
            "Full SQLAlchemy database URL. Defaults to settings.DATABASE_URL. "
            "Never printed with its password."
        ),
    )
    parser.add_argument(
        "--database",
        default=None,
        help=(
            "Override only the database name on the default DATABASE_URL. "
            "Useful for a scratch dry-run copy without exposing credentials."
        ),
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--plan",
        action="store_true",
        help="Read-only plan (default).",
    )
    action.add_argument(
        "--apply",
        action="store_true",
        help="Apply or repair the additive schema and CHN backfill.",
    )
    action.add_argument(
        "--verify",
        action="store_true",
        help="Read-only verification of the applied schema and data.",
    )
    action.add_argument(
        "--rollback",
        action="store_true",
        help="Drop Phase 2 indexes (and optionally columns).",
    )
    parser.add_argument(
        "--drop-columns",
        action="store_true",
        help="With --rollback, also drop the nullable tenant_id columns.",
    )
    parser.add_argument(
        "--confirm-destructive",
        action="store_true",
        help="Required together with --drop-columns.",
    )
    parser.add_argument(
        "--skip-registry-check",
        action="store_true",
        help=(
            "DEV/TEST ONLY: apply without the CHN platform_companies row. "
            "Never use this for the production apply."
        ),
    )
    parser.add_argument(
        "--allow-schema-drift",
        action="store_true",
        help=(
            "DEV/TEST ONLY: do not abort when the table inventory differs. "
            "Unknown tables are still never modified."
        ),
    )
    parser.add_argument(
        "--json-report",
        default=None,
        help="Optional path for a machine-readable JSON report.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print every table in the plan.",
    )
    args = parser.parse_args(argv)

    raw_url = args.database_url or settings.DATABASE_URL
    url = make_url(raw_url)
    if args.database:
        url = url.set(database=args.database)

    engine = create_engine(url, pool_pre_ping=True)
    try:
        if args.apply:
            print(f"Target: {_safe_database_label(url)}")
            result = apply_migration(
                engine,
                skip_registry_check=args.skip_registry_check,
                allow_schema_drift=args.allow_schema_drift,
            )
            print(
                "APPLY OK: "
                f"tables={result.tables_processed}, "
                f"columns_added={result.columns_added}, "
                f"simple_indexes={result.simple_indexes_created}, "
                f"composite_indexes={result.composite_indexes_created}, "
                f"rows_backfilled={result.rows_backfilled}, "
                f"row_parity={result.rows_before}->{result.rows_after}, "
                f"already_applied={result.already_applied}"
            )
            verification = verify_migration(
                engine,
                require_key=True,
                allow_schema_drift=args.allow_schema_drift,
            )
            print(
                "VERIFY OK: "
                f"tables={verification.checked_tables}, "
                f"rows={verification.total_rows}, "
                f"null_tenants={verification.null_rows}, "
                f"mismatches={len(verification.mismatches)}"
            )
            if args.json_report:
                _write_json_report(
                    args.json_report,
                    {
                        "action": "apply",
                        "database": _safe_database_label(url),
                        "tenant_id": CHN_TENANT_ID,
                        "applied_at": _utcnow_naive().isoformat(),
                        "apply": asdict(result),
                        "verification": asdict(verification),
                    },
                )
            return 0

        if args.verify:
            print(f"Target: {_safe_database_label(url)}")
            result = verify_migration(
                engine,
                require_key=True,
                allow_schema_drift=args.allow_schema_drift,
            )
            print(
                f"VERIFY {'OK' if result.ok else 'FAILED'}: "
                f"tables={result.checked_tables}, "
                f"rows={result.total_rows}, "
                f"null_tenants={result.null_rows}, "
                f"mismatches={len(result.mismatches)}, "
                f"migration_key={result.migration_key_present}"
            )
            for warning in result.warnings:
                print(f"WARNING: {warning}")
            for error in result.errors:
                print(f"ERROR: {error}")
            if args.json_report:
                _write_json_report(
                    args.json_report,
                    {
                        "action": "verify",
                        "database": _safe_database_label(url),
                        "tenant_id": CHN_TENANT_ID,
                        "checked_at": _utcnow_naive().isoformat(),
                        "verification": asdict(result),
                    },
                )
            return 0 if result.ok else 1

        if args.rollback:
            print(f"Target: {_safe_database_label(url)}")
            result = rollback_migration(
                engine,
                drop_columns=args.drop_columns,
                confirm_destructive=args.confirm_destructive,
                allow_schema_drift=args.allow_schema_drift,
            )
            print(
                "ROLLBACK OK: "
                f"indexes_dropped={result.indexes_dropped}, "
                f"columns_dropped={result.columns_dropped}, "
                f"migration_key_removed={result.migration_key_removed}, "
                f"columns_retained={result.columns_retained}, "
                f"row_parity={result.rows_before}->{result.rows_after}"
            )
            if args.json_report:
                _write_json_report(
                    args.json_report,
                    {
                        "action": "rollback",
                        "database": _safe_database_label(url),
                        "tenant_id": CHN_TENANT_ID,
                        "rolled_back_at": _utcnow_naive().isoformat(),
                        "rollback": asdict(result),
                    },
                )
            return 0

        plan = build_plan(
            engine,
            allow_schema_drift=args.allow_schema_drift,
        )
        print_plan(plan, verbose=args.verbose)
        if args.json_report:
            _write_json_report(
                args.json_report,
                {
                    "action": "plan",
                    "database": plan.database,
                    "tenant_id": plan.tenant_id,
                    "generated_at": _utcnow_naive().isoformat(),
                    "plan": asdict(plan),
                },
            )
        return 0
    except MigrationError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
