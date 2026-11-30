"""Append-only audit trail for platform (Super Admin) actions.

The helper never raises into the caller's request path: a failed audit write
is logged as an error, but it cannot roll back a successfully completed
platform action. Callers must still pass only non-sensitive details; the
sanitizer drops keys that look like credentials as defense in depth.
"""

import json
import logging
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from models.platform import SuperAdminAuditLog

logger = logging.getLogger("wacrm.superadmin.audit")

_SENSITIVE_MARKERS = (
    "password",
    "passwd",
    "token",
    "secret",
    "api_key",
    "apikey",
    "authorization",
    "hashed",
    "totp",
    "cookie",
)


def _is_sensitive_key(key: str) -> bool:
    lowered = (key or "").lower()
    return any(marker in lowered for marker in _SENSITIVE_MARKERS)


def sanitize_details(value: Any) -> Any:
    """Recursively remove credential-shaped fields from audit details."""
    if isinstance(value, dict):
        return {
            key: sanitize_details(item)
            for key, item in value.items()
            if not _is_sensitive_key(str(key))
        }
    if isinstance(value, (list, tuple)):
        return [sanitize_details(item) for item in value]
    return value


def log_superadmin_action(
    db: Session,
    action: str,
    *,
    actor_id: Optional[int] = None,
    actor_username: Optional[str] = None,
    target_type: Optional[str] = None,
    target_id: Optional[Any] = None,
    target_tenant_id: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
    ip_address: Optional[str] = None,
) -> None:
    try:
        serialized = None
        if details:
            serialized = json.dumps(
                sanitize_details(details), default=str, separators=(",", ":")
            )
        entry = SuperAdminAuditLog(
            actor_id=actor_id,
            actor_username=actor_username,
            action=action,
            target_type=target_type,
            target_id=str(target_id) if target_id is not None else None,
            target_tenant_id=target_tenant_id,
            details=serialized,
            ip_address=ip_address,
        )
        db.add(entry)
        db.commit()
    except Exception:
        logger.exception("Failed to write Super Admin audit log for action %s", action)
        try:
            db.rollback()
        except Exception:
            logger.exception("Failed to roll back after audit write failure")
