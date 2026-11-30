"""Request/session tenant context helpers.

Tenant scope travels on the SQLAlchemy ``Session`` rather than a process-wide
or thread-local global. FastAPI routes, dependencies and services share the
same session for a request, so the scope is explicit, resettable and does not
leak across requests or background jobs.

A session with no tenant scope is treated as a system/legacy session and is not
automatically filtered. Authenticated CRM requests always set a scope.
"""

from contextlib import contextmanager
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from config import settings

SESSION_TENANT_KEY = "tenant_id"
SESSION_TENANT_ENFORCE_KEY = "tenant_enforce"


class TenantIsolationError(Exception):
    """Raised when a request or write would cross a tenant boundary."""


def set_session_tenant(
    db: Session,
    tenant_id: str,
    enforce: Optional[bool] = None,
) -> None:
    if not tenant_id:
        raise TenantIsolationError("Tenant id cannot be empty")
    db.info[SESSION_TENANT_KEY] = tenant_id
    if enforce is not None:
        db.info[SESSION_TENANT_ENFORCE_KEY] = bool(enforce)


def get_session_tenant(db: Session) -> Optional[str]:
    return db.info.get(SESSION_TENANT_KEY)


def is_session_tenant_enforced(db: Session) -> bool:
    return bool(
        settings.TENANT_ENFORCEMENT
        or db.info.get(SESSION_TENANT_ENFORCE_KEY)
    )


def clear_session_tenant(db: Session) -> None:
    db.info.pop(SESSION_TENANT_KEY, None)
    db.info.pop(SESSION_TENANT_ENFORCE_KEY, None)


def ensure_tenant_scope(db: Session, tenant_id: Optional[str] = None) -> str:
    """Bind a session that has no tenant context to a tenant.

    Public webhooks and schedulers open system sessions without a tenant. In
    Phase 3 the inbound integrations are still the single legacy (CHN)
    integrations, so their writes must be stamped with the legacy tenant
    instead of NULL. An existing authenticated tenant scope is never overridden.
    """
    existing = get_session_tenant(db)
    if existing:
        return existing
    target = tenant_id or settings.LEGACY_TENANT_ID
    set_session_tenant(db, target, enforce=True)
    return target


def tenant_of(obj) -> str:
    """Return the owning tenant for a row, treating legacy NULL as CHN."""
    value = getattr(obj, "tenant_id", None)
    return value or settings.LEGACY_TENANT_ID


def distinct_tenant_ids(db: Session, *models) -> list[str]:
    """Discover every tenant represented by the given tenant-owned models.

    Used by schedulers that must run once per tenant. The query itself is
    unscoped, so it sees rows for every tenant; callers then process each
    tenant inside ``tenant_scope``.
    """
    found: set[str] = set()
    for model in models:
        column = getattr(model, "tenant_id", None)
        if column is None:
            continue
        for (value,) in db.query(column).distinct():
            found.add(value or settings.LEGACY_TENANT_ID)
    if not found:
        found.add(settings.LEGACY_TENANT_ID)
    return sorted(found)


@contextmanager
def tenant_scope(db: Session, tenant_id: str, enforce: bool = True):
    """Temporarily scope a session for a background job iteration."""
    previous_tenant = db.info.get(SESSION_TENANT_KEY)
    had_previous_enforce = SESSION_TENANT_ENFORCE_KEY in db.info
    previous_enforce = db.info.get(SESSION_TENANT_ENFORCE_KEY)
    set_session_tenant(db, tenant_id, enforce=enforce)
    try:
        yield
    finally:
        if previous_tenant is None:
            db.info.pop(SESSION_TENANT_KEY, None)
        else:
            db.info[SESSION_TENANT_KEY] = previous_tenant
        if had_previous_enforce:
            db.info[SESSION_TENANT_ENFORCE_KEY] = previous_enforce
        else:
            db.info.pop(SESSION_TENANT_ENFORCE_KEY, None)



def resolve_user_tenant(user, token_tenant: Optional[str] = None) -> str:
    """Resolve the effective tenant for a CRM user.

    Phase 2 backfilled every existing CHN row with ``tnt_chn``. Legacy rows
    that still have ``NULL`` are treated as CHN until the next repair/backfill,
    but a signed token may never claim a different tenant than the user row.
    """
    effective = user.tenant_id or settings.LEGACY_TENANT_ID
    if not effective:
        raise TenantIsolationError("User has no tenant assignment")
    if token_tenant and token_tenant != effective:
        raise TenantIsolationError("Token tenant does not match user tenant")
    return effective
