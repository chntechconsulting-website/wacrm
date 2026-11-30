"""Global platform audit-log endpoints.

The audit table is append-only through the application. Phase 1 exposes
read-only listing; DB-level immutability grants are part of Phase 7.
"""

import json
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from database import get_db
from models.platform import SuperAdminAuditLog
from schemas.superadmin import AuditLogListResponse, AuditLogOut
from services.superadmin_auth import get_current_superadmin

router = APIRouter(prefix="/audit-logs", tags=["Super Admin Audit Logs"])


def _parse_details(raw: Optional[str]):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return raw


@router.get("", response_model=AuditLogListResponse)
@router.get("/", response_model=AuditLogListResponse)
def list_audit_logs(
    action: Optional[str] = Query(default=None, max_length=100),
    actor: Optional[str] = Query(default=None, max_length=100),
    tenant_id: Optional[str] = Query(default=None, max_length=64),
    target_type: Optional[str] = Query(default=None, max_length=50),
    date_from: Optional[datetime] = Query(default=None),
    date_to: Optional[datetime] = Query(default=None),
    search: Optional[str] = Query(default=None, max_length=200),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="date_from must be before or equal to date_to.",
        )
    query = db.query(SuperAdminAuditLog)
    if action:
        query = query.filter(SuperAdminAuditLog.action == action.strip())
    if actor:
        query = query.filter(
            SuperAdminAuditLog.actor_username.ilike(f"%{actor.strip()}%")
        )
    if tenant_id:
        query = query.filter(
            SuperAdminAuditLog.target_tenant_id == tenant_id.strip()
        )
    if target_type:
        query = query.filter(
            SuperAdminAuditLog.target_type == target_type.strip().upper()
        )
    if date_from:
        query = query.filter(SuperAdminAuditLog.created_at >= date_from)
    if date_to:
        query = query.filter(SuperAdminAuditLog.created_at <= date_to)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        query = query.filter(
            or_(
                SuperAdminAuditLog.action.ilike(pattern),
                SuperAdminAuditLog.actor_username.ilike(pattern),
                SuperAdminAuditLog.target_type.ilike(pattern),
                SuperAdminAuditLog.target_id.ilike(pattern),
                SuperAdminAuditLog.details.ilike(pattern),
            )
        )

    total = query.count()
    rows = (
        query.order_by(SuperAdminAuditLog.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return AuditLogListResponse(
        items=[
            AuditLogOut(
                id=row.id,
                actor_id=row.actor_id,
                actor_username=row.actor_username,
                action=row.action,
                target_type=row.target_type,
                target_id=row.target_id,
                target_tenant_id=row.target_tenant_id,
                details=_parse_details(row.details),
                ip_address=row.ip_address,
                created_at=row.created_at,
            )
            for row in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/actions")
def list_actions(
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    rows = (
        db.query(SuperAdminAuditLog.action)
        .distinct()
        .order_by(SuperAdminAuditLog.action.asc())
        .all()
    )
    return {"actions": [row[0] for row in rows if row[0]]}


@router.get("/summary")
def audit_summary(
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    action_rows = (
        db.query(SuperAdminAuditLog.action, func.count(SuperAdminAuditLog.id))
        .group_by(SuperAdminAuditLog.action)
        .order_by(func.count(SuperAdminAuditLog.id).desc())
        .all()
    )
    target_rows = (
        db.query(
            SuperAdminAuditLog.target_type, func.count(SuperAdminAuditLog.id)
        )
        .group_by(SuperAdminAuditLog.target_type)
        .all()
    )
    actor_rows = (
        db.query(
            SuperAdminAuditLog.actor_username, func.count(SuperAdminAuditLog.id)
        )
        .group_by(SuperAdminAuditLog.actor_username)
        .order_by(func.count(SuperAdminAuditLog.id).desc())
        .limit(10)
        .all()
    )
    return {
        "total": int(
            db.query(func.count(SuperAdminAuditLog.id)).scalar() or 0
        ),
        "by_action": [
            {"action": action, "count": int(count)}
            for action, count in action_rows
            if action
        ],
        "by_target_type": [
            {"target_type": target_type, "count": int(count)}
            for target_type, count in target_rows
            if target_type
        ],
        "top_actors": [
            {"actor_username": actor, "count": int(count)}
            for actor, count in actor_rows
            if actor
        ],
    }

