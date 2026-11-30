"""Platform support tickets, conversations and time-limited support access.

A support-access grant never creates a CRM impersonation token. It records who
was allowed to run platform diagnostics for which company, why, and until when.
Expiry is enforced on every read by comparing ``expires_at`` with the current
time; revocation is explicit and both actions are written to the platform audit
trail by the router.
"""

import secrets
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from models.platform import (
    SUPPORT_ACCESS_SCOPES,
    SUPPORT_ACCESS_SCOPE_READ_ONLY,
    SUPPORT_PRIORITIES,
    SUPPORT_STATUS_CLOSED,
    SUPPORT_STATUS_IN_PROGRESS,
    SUPPORT_STATUS_OPEN,
    SUPPORT_STATUS_RESOLVED,
    SUPPORT_STATUS_WAITING_CUSTOMER,
    SUPPORT_STATUSES,
    PlatformCompany,
    PlatformSupportAccess,
    PlatformSupportMessage,
    PlatformSupportRequest,
)
from services.platform_settings import get_setting


def validate_status(value: Optional[str]) -> str:
    normalized = str(value or SUPPORT_STATUS_OPEN).strip().upper()
    if normalized not in SUPPORT_STATUSES:
        raise ValueError(
            f"Unknown support status '{value}'. Allowed: {', '.join(SUPPORT_STATUSES)}."
        )
    return normalized


def validate_priority(value: Optional[str]) -> str:
    normalized = str(value or "MEDIUM").strip().upper()
    if normalized not in SUPPORT_PRIORITIES:
        raise ValueError(
            f"Unknown support priority '{value}'. "
            f"Allowed: {', '.join(SUPPORT_PRIORITIES)}."
        )
    return normalized


def validate_scope(value: Optional[str]) -> str:
    normalized = str(value or SUPPORT_ACCESS_SCOPE_READ_ONLY).strip().upper()
    if normalized not in SUPPORT_ACCESS_SCOPES:
        raise ValueError(
            f"Unknown support access scope '{value}'. "
            f"Allowed: {', '.join(SUPPORT_ACCESS_SCOPES)}."
        )
    return normalized


def next_ticket_number(db: Session) -> str:
    for _ in range(20):
        candidate = (
            f"SUP-{datetime.utcnow().strftime('%Y%m%d')}-"
            f"{secrets.token_hex(3).upper()}"
        )
        exists = (
            db.query(PlatformSupportRequest.id)
            .filter(PlatformSupportRequest.ticket_number == candidate)
            .first()
        )
        if exists is None:
            return candidate
    raise ValueError("Could not allocate a support ticket number.")


def create_request(
    db: Session,
    company: PlatformCompany,
    *,
    subject: str,
    description: str,
    requester_name: Optional[str] = None,
    requester_email: Optional[str] = None,
    category: Optional[str] = None,
    priority: Optional[str] = None,
    assigned_to: Optional[str] = None,
) -> PlatformSupportRequest:
    clean_subject = (subject or "").strip()
    clean_description = (description or "").strip()
    if not clean_subject:
        raise ValueError("Support subject is required.")
    if not clean_description:
        raise ValueError("Support description is required.")
    request = PlatformSupportRequest(
        ticket_number=next_ticket_number(db),
        company_id=company.id,
        requester_name=(requester_name or "")[:150] or None,
        requester_email=(requester_email or "")[:255] or None,
        subject=clean_subject[:255],
        description=clean_description,
        category=(category or "")[:50] or None,
        priority=validate_priority(priority),
        status=SUPPORT_STATUS_OPEN,
        assigned_to=(assigned_to or "")[:100] or None,
    )
    db.add(request)
    db.flush()
    return request


def update_request(
    db: Session,
    request: PlatformSupportRequest,
    changes: Dict[str, Any],
) -> PlatformSupportRequest:
    now = datetime.utcnow()
    if "subject" in changes and changes["subject"] is not None:
        subject = str(changes["subject"]).strip()
        if not subject:
            raise ValueError("Support subject is required.")
        request.subject = subject[:255]
    if "description" in changes and changes["description"] is not None:
        description = str(changes["description"]).strip()
        if not description:
            raise ValueError("Support description is required.")
        request.description = description
    if "category" in changes:
        value = changes["category"]
        request.category = (str(value).strip()[:50] or None) if value is not None else None
    if "priority" in changes and changes["priority"] is not None:
        request.priority = validate_priority(changes["priority"])
    if "assigned_to" in changes:
        value = changes["assigned_to"]
        request.assigned_to = (
            (str(value).strip()[:100] or None) if value is not None else None
        )
    if "resolution_notes" in changes:
        value = changes["resolution_notes"]
        request.resolution_notes = str(value) if value is not None else None

    if "status" in changes and changes["status"] is not None:
        status_value = validate_status(changes["status"])
        request.status = status_value
        if status_value == SUPPORT_STATUS_RESOLVED:
            request.resolved_at = request.resolved_at or now
            request.closed_at = None
        elif status_value == SUPPORT_STATUS_CLOSED:
            request.resolved_at = request.resolved_at or now
            request.closed_at = request.closed_at or now
        elif status_value in (
            SUPPORT_STATUS_OPEN,
            SUPPORT_STATUS_IN_PROGRESS,
            SUPPORT_STATUS_WAITING_CUSTOMER,
        ):
            request.resolved_at = None
            request.closed_at = None

    db.flush()
    return request


def add_message(
    db: Session,
    request: PlatformSupportRequest,
    *,
    body: str,
    author_type: str = "SUPERADMIN",
    author_name: Optional[str] = None,
) -> PlatformSupportMessage:
    clean_body = (body or "").strip()
    if not clean_body:
        raise ValueError("Message body is required.")
    if request.status == SUPPORT_STATUS_CLOSED:
        raise ValueError("A closed ticket cannot receive new messages.")
    normalized_author = str(author_type or "SUPERADMIN").strip().upper()
    if normalized_author not in ("SUPERADMIN", "COMPANY", "SYSTEM"):
        raise ValueError("Author type must be SUPERADMIN, COMPANY or SYSTEM.")
    message = PlatformSupportMessage(
        request_id=request.id,
        author_type=normalized_author,
        author_name=(author_name or "")[:150] or None,
        body=clean_body,
    )
    db.add(message)
    db.flush()
    return message


def max_access_hours(db: Session) -> int:
    return int(get_setting(db, "platform.support_access_max_hours", 24) or 24)


def grant_support_access(
    db: Session,
    company: PlatformCompany,
    *,
    superadmin_id: Optional[int],
    reason: str,
    hours: int,
    scope: Optional[str] = None,
    request: Optional[PlatformSupportRequest] = None,
    now: Optional[datetime] = None,
) -> PlatformSupportAccess:
    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise ValueError("A reason is required for support access.")
    if request is not None and request.company_id != company.id:
        raise ValueError("The support request does not belong to this company.")
    try:
        hours_value = int(hours)
    except (TypeError, ValueError):
        raise ValueError("Support access duration must be a whole number of hours.")
    maximum = max_access_hours(db)
    if hours_value < 1 or hours_value > maximum:
        raise ValueError(
            f"Support access duration must be between 1 and {maximum} hours."
        )
    now = now or datetime.utcnow()
    access = PlatformSupportAccess(
        request_id=request.id if request is not None else None,
        company_id=company.id,
        superadmin_id=superadmin_id,
        reason=clean_reason[:500],
        scope=validate_scope(scope),
        granted_at=now,
        expires_at=now + timedelta(hours=hours_value),
    )
    db.add(access)
    db.flush()
    return access


def revoke_support_access(
    db: Session,
    access: PlatformSupportAccess,
    *,
    reason: Optional[str] = None,
    now: Optional[datetime] = None,
) -> PlatformSupportAccess:
    if access.revoked_at is not None:
        return access
    access.revoked_at = now or datetime.utcnow()
    access.revoked_reason = (reason or "").strip()[:500] or None
    db.flush()
    return access


def access_status(
    access: PlatformSupportAccess, now: Optional[datetime] = None
) -> str:
    if access.revoked_at is not None:
        return "REVOKED"
    now = now or datetime.utcnow()
    if access.expires_at <= now:
        return "EXPIRED"
    return "ACTIVE"


def active_support_access(
    db: Session,
    *,
    superadmin_id: Optional[int] = None,
    company_id: Optional[int] = None,
    now: Optional[datetime] = None,
) -> Optional[PlatformSupportAccess]:
    now = now or datetime.utcnow()
    query = db.query(PlatformSupportAccess).filter(
        PlatformSupportAccess.revoked_at.is_(None),
        PlatformSupportAccess.expires_at > now,
    )
    if superadmin_id is not None:
        query = query.filter(PlatformSupportAccess.superadmin_id == superadmin_id)
    if company_id is not None:
        query = query.filter(PlatformSupportAccess.company_id == company_id)
    return query.order_by(PlatformSupportAccess.expires_at.desc()).first()


def has_active_support_access(
    db: Session,
    *,
    superadmin_id: int,
    company_id: int,
    now: Optional[datetime] = None,
) -> bool:
    return (
        active_support_access(
            db,
            superadmin_id=superadmin_id,
            company_id=company_id,
            now=now,
        )
        is not None
    )


def access_payload(
    access: PlatformSupportAccess, now: Optional[datetime] = None
) -> Dict[str, Any]:
    company = access.company
    superadmin = access.superadmin
    return {
        "id": access.id,
        "request_id": access.request_id,
        "company_id": access.company_id,
        "company_name": company.name if company else None,
        "company_tenant_id": company.tenant_id if company else None,
        "superadmin_id": access.superadmin_id,
        "superadmin_username": superadmin.username if superadmin else None,
        "reason": access.reason,
        "scope": access.scope,
        "status": access_status(access, now),
        "granted_at": access.granted_at,
        "expires_at": access.expires_at,
        "revoked_at": access.revoked_at,
        "revoked_reason": access.revoked_reason,
    }


def request_payload(
    db: Session,
    request: PlatformSupportRequest,
    *,
    include_messages: bool = True,
) -> Dict[str, Any]:
    company = request.company
    messages = (
        db.query(PlatformSupportMessage)
        .filter(PlatformSupportMessage.request_id == request.id)
        .order_by(PlatformSupportMessage.created_at.asc(), PlatformSupportMessage.id.asc())
        .all()
        if include_messages
        else []
    )
    accesses = (
        db.query(PlatformSupportAccess)
        .filter(PlatformSupportAccess.request_id == request.id)
        .order_by(PlatformSupportAccess.id.desc())
        .all()
    )
    now = datetime.utcnow()
    return {
        "id": request.id,
        "ticket_number": request.ticket_number,
        "company_id": request.company_id,
        "company_name": company.name if company else None,
        "company_tenant_id": company.tenant_id if company else None,
        "requester_name": request.requester_name,
        "requester_email": request.requester_email,
        "subject": request.subject,
        "description": request.description,
        "category": request.category,
        "priority": request.priority,
        "status": request.status,
        "assigned_to": request.assigned_to,
        "resolution_notes": request.resolution_notes,
        "resolved_at": request.resolved_at,
        "closed_at": request.closed_at,
        "created_at": request.created_at,
        "updated_at": request.updated_at,
        "message_count": len(messages),
        "messages": [
            {
                "id": message.id,
                "author_type": message.author_type,
                "author_name": message.author_name,
                "body": message.body,
                "created_at": message.created_at,
            }
            for message in messages
        ],
        "access_grants": [access_payload(access, now) for access in accesses],
        "active_access": any(
            access_status(access, now) == "ACTIVE" for access in accesses
        ),
    }


def support_metrics(db: Session) -> Dict[str, Any]:
    status_rows = (
        db.query(PlatformSupportRequest.status, func.count(PlatformSupportRequest.id))
        .group_by(PlatformSupportRequest.status)
        .all()
    )
    priority_rows = (
        db.query(
            PlatformSupportRequest.priority, func.count(PlatformSupportRequest.id)
        )
        .group_by(PlatformSupportRequest.priority)
        .all()
    )
    now = datetime.utcnow()
    active_access = int(
        db.query(func.count(PlatformSupportAccess.id))
        .filter(
            PlatformSupportAccess.revoked_at.is_(None),
            PlatformSupportAccess.expires_at > now,
        )
        .scalar()
        or 0
    )
    return {
        "total": sum(int(count) for _status, count in status_rows),
        "by_status": {
            str(status): int(count) for status, count in status_rows
        },
        "by_priority": {
            str(priority): int(count) for priority, count in priority_rows
        },
        "active_support_access": active_access,
    }
