"""Automatic tenant scoping for ORM reads and writes.

The rules are intentionally centralized so a new router cannot silently forget
a ``tenant_id`` filter:

* Every model that inherits ``TenantMixin`` is filtered by the session tenant
  on ORM SELECTs, including relationship loads and aliases.
* New tenant-owned objects are stamped with the session tenant on flush.
* A request may never insert, update or delete a row owned by another tenant.
* Sessions with no tenant scope (startup, seed scripts, platform jobs) are not
  filtered; they are system/legacy sessions by design.

Raw ``text()`` SQL bypasses these ORM hooks and must pass an explicit tenant
predicate. Phase 3 audit tests cover the known raw-SQL paths.
"""

from sqlalchemy import event, func, inspect
from sqlalchemy.orm import Session, with_loader_criteria

from config import settings
from models.tenant import TenantMixin
from services.tenant_context import (
    SESSION_TENANT_KEY,
    TenantIsolationError,
    is_session_tenant_enforced,
)

_INSTALLED = False


def _tenant_criteria(cls, tenant: str):
    # Cache-safe: the SQL structure never changes. A NULL tenant_id (a
    # pre-Phase-3 CHN row) is treated as the legacy tenant, so CHN keeps
    # seeing its data while another tenant never sees unassigned rows.
    return func.coalesce(cls.tenant_id, settings.LEGACY_TENANT_ID) == tenant


def tenant_clause(model, tenant: str):
    """Explicit tenant predicate for queries that must not rely on the flag."""
    return func.coalesce(model.tenant_id, settings.LEGACY_TENANT_ID) == tenant


def _scope_select(execute_state, tenant: str) -> None:
    execute_state.statement = execute_state.statement.options(
        with_loader_criteria(
            TenantMixin,
            lambda cls: _tenant_criteria(cls, tenant),
            include_aliases=True,
        )
    )


def _scope_bulk_write(execute_state, tenant: str) -> None:
    statement = execute_state.statement
    table = getattr(statement, "table", None)
    if table is None or "tenant_id" not in table.c:
        return
    criteria = func.coalesce(table.c.tenant_id, settings.LEGACY_TENANT_ID) == tenant
    execute_state.statement = statement.where(criteria)


def _tenant_orm_execute(execute_state) -> None:
    tenant = execute_state.session.info.get(SESSION_TENANT_KEY)
    if not tenant:
        return
    if not is_session_tenant_enforced(execute_state.session):
        return
    if execute_state.is_select:
        _scope_select(execute_state, tenant)
    elif execute_state.is_update or execute_state.is_delete:
        _scope_bulk_write(execute_state, tenant)


def _tenant_before_flush(session, flush_context, instances) -> None:
    tenant = session.info.get(SESSION_TENANT_KEY)
    if not tenant:
        return

    for obj in session.new:
        if not isinstance(obj, TenantMixin):
            continue
        current = obj.tenant_id
        if current is None:
            obj.tenant_id = tenant
        elif current != tenant:
            raise TenantIsolationError(
                f"Cannot insert {type(obj).__name__} for tenant {current!r} "
                f"inside tenant {tenant!r}"
            )

    for obj in session.dirty:
        if not isinstance(obj, TenantMixin):
            continue
        history = inspect(obj).attrs.tenant_id.history
        if not history.has_changes():
            continue
        added = [value for value in history.added if value is not None]
        if any(value != tenant for value in added):
            raise TenantIsolationError(
                f"Cannot move {type(obj).__name__} to another tenant"
            )
        if obj.tenant_id is None and tenant == settings.LEGACY_TENANT_ID:
            obj.tenant_id = tenant

    for obj in session.deleted:
        if not isinstance(obj, TenantMixin):
            continue
        if obj.tenant_id not in (tenant, None):
            raise TenantIsolationError(
                f"Cannot delete {type(obj).__name__} owned by another tenant"
            )


def install_tenant_scoping() -> None:
    global _INSTALLED
    if _INSTALLED:
        return
    _INSTALLED = True
    event.listen(Session, "do_orm_execute", _tenant_orm_execute)
    event.listen(Session, "before_flush", _tenant_before_flush)
