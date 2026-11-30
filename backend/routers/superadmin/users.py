"""Super Admin identity management.

Only platform identities are managed here. A CRM user or employee can never be
promoted through this router, and a Super Admin can never be granted a CRM role.
Passwords are hashed immediately and a generated initial password is returned
once, never stored in the audit trail.
"""

import secrets
import string
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from database import get_db
from models.platform import SuperAdmin, SuperAdminSession
from schemas.superadmin import (
    PlatformUserCreateRequest,
    PlatformUserListResponse,
    PlatformUserOut,
    PlatformUserPasswordResetRequest,
    PlatformUserUpdateRequest,
)
from services.auth import hash_password
from services.superadmin_audit import log_superadmin_action
from services.superadmin_auth import (
    SuperAdminContext,
    client_ip,
    get_current_superadmin,
    get_current_superadmin_context,
    revoke_all_sessions,
    validate_password_strength,
)

router = APIRouter(prefix="/users", tags=["Super Admin Users"])

_PASSWORD_ALPHABET = string.ascii_letters + string.digits + "!@#$%&*"


def _generate_password(length: int = 16) -> str:
    while True:
        candidate = "".join(secrets.choice(_PASSWORD_ALPHABET) for _ in range(length))
        try:
            validate_password_strength(candidate)
        except ValueError:
            continue
        return candidate


def _user_or_404(db: Session, user_id: int) -> SuperAdmin:
    row = db.query(SuperAdmin).filter(SuperAdmin.id == user_id).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Super Admin not found."
        )
    return row


def _payload(row: SuperAdmin) -> PlatformUserOut:
    return PlatformUserOut(
        id=row.id,
        username=row.username,
        email=row.email,
        full_name=row.full_name,
        is_active=row.is_active,
        is_locked=row.is_locked,
        totp_enabled=row.totp_enabled,
        must_change_password=row.must_change_password,
        last_login=row.last_login,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _ensure_unique(
    db: Session,
    *,
    username: Optional[str] = None,
    email: Optional[str] = None,
    exclude_id: Optional[int] = None,
) -> None:
    if username:
        query = db.query(SuperAdmin.id).filter(
            func.lower(SuperAdmin.username) == username.strip().lower()
        )
        if exclude_id is not None:
            query = query.filter(SuperAdmin.id != exclude_id)
        if query.first() is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="That username is already in use.",
            )
    if email:
        query = db.query(SuperAdmin.id).filter(
            func.lower(SuperAdmin.email) == email.strip().lower()
        )
        if exclude_id is not None:
            query = query.filter(SuperAdmin.id != exclude_id)
        if query.first() is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="That email address is already in use.",
            )


def _active_admin_count(db: Session) -> int:
    return int(
        db.query(func.count(SuperAdmin.id))
        .filter(SuperAdmin.is_active.is_(True), SuperAdmin.is_locked.is_(False))
        .scalar()
        or 0
    )


@router.get("", response_model=PlatformUserListResponse)
@router.get("/", response_model=PlatformUserListResponse)
def list_platform_users(
    search: Optional[str] = Query(default=None, max_length=200),
    active_only: bool = Query(default=False),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    query = db.query(SuperAdmin)
    if active_only:
        query = query.filter(SuperAdmin.is_active.is_(True))
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        query = query.filter(
            or_(
                SuperAdmin.username.ilike(pattern),
                SuperAdmin.email.ilike(pattern),
                SuperAdmin.full_name.ilike(pattern),
            )
        )
    total = query.count()
    rows = (
        query.order_by(SuperAdmin.created_at.asc(), SuperAdmin.id.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return PlatformUserListResponse(
        items=[_payload(row) for row in rows], total=total
    )


@router.post(
    "", response_model=PlatformUserOut, status_code=status.HTTP_201_CREATED
)
@router.post(
    "/", response_model=PlatformUserOut, status_code=status.HTTP_201_CREATED
)
def create_platform_user(
    payload: PlatformUserCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    username = payload.username.strip()
    email = payload.email.strip().lower()
    if not username or not email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Username and email are required.",
        )
    _ensure_unique(db, username=username, email=email)

    generated = payload.password is None
    password = payload.password or _generate_password()
    try:
        validate_password_strength(password)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )

    row = SuperAdmin(
        username=username[:100],
        email=email[:255],
        hashed_password=hash_password(password),
        full_name=(payload.full_name or "").strip()[:200] or None,
        is_active=True,
        is_locked=False,
        must_change_password=bool(payload.must_change_password),
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    log_superadmin_action(
        db,
        "SUPERADMIN_USER_CREATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="SUPERADMIN_USER",
        target_id=row.id,
        details={
            "username": row.username,
            "email": row.email,
            "must_change_password": row.must_change_password,
            "password_generated": generated,
        },
        ip_address=client_ip(request),
    )

    response = _payload(row)
    if generated:
        # Returned once in this response only. The plain password is never
        # persisted and never written to the audit trail.
        response = response.model_copy(update={"initial_password": password})
    return response


@router.get("/{user_id}", response_model=PlatformUserOut)
def get_platform_user(
    user_id: int,
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    return _payload(_user_or_404(db, user_id))


@router.patch("/{user_id}", response_model=PlatformUserOut)
def update_platform_user(
    user_id: int,
    payload: PlatformUserUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    row = _user_or_404(db, user_id)
    changes = payload.model_dump(exclude_unset=True)

    if changes.get("email") is not None:
        email = str(changes["email"]).strip().lower()
        if not email:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email cannot be empty.",
            )
        _ensure_unique(db, email=email, exclude_id=row.id)
        row.email = email[:255]
    if "full_name" in changes:
        value = changes["full_name"]
        row.full_name = (str(value).strip()[:200] or None) if value is not None else None

    if changes.get("is_active") is False and row.id == current.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot deactivate your own Super Admin account.",
        )
    if changes.get("is_locked") is True and row.id == current.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot lock your own Super Admin account.",
        )

    if changes.get("is_active") is not None:
        row.is_active = bool(changes["is_active"])
    if changes.get("is_locked") is not None:
        row.is_locked = bool(changes["is_locked"])
        if row.is_locked:
            row.locked_until = None

    if (row.is_active is False or row.is_locked is True) and _active_admin_count(db) == 0:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one active Super Admin must remain.",
        )

    db.commit()
    db.refresh(row)
    log_superadmin_action(
        db,
        "SUPERADMIN_USER_UPDATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="SUPERADMIN_USER",
        target_id=row.id,
        details={"username": row.username, "changed_fields": sorted(changes.keys())},
        ip_address=client_ip(request),
    )
    return _payload(row)


@router.post("/{user_id}/reset-password")
def reset_platform_user_password(
    user_id: int,
    payload: PlatformUserPasswordResetRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    row = _user_or_404(db, user_id)
    generated = payload.new_password is None
    password = payload.new_password or _generate_password()
    try:
        validate_password_strength(password)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )

    row.hashed_password = hash_password(password)
    row.must_change_password = bool(payload.must_change_password)
    row.failed_login_attempts = 0
    row.locked_until = None
    row.is_locked = False
    db.commit()
    revoke_all_sessions(db, row.id, "PASSWORD_RESET_BY_ADMIN")

    log_superadmin_action(
        db,
        "SUPERADMIN_USER_PASSWORD_RESET",
        actor_id=current.id,
        actor_username=current.username,
        target_type="SUPERADMIN_USER",
        target_id=row.id,
        details={
            "username": row.username,
            "password_generated": generated,
            "must_change_password": row.must_change_password,
        },
        ip_address=client_ip(request),
    )
    return {
        "id": row.id,
        "username": row.username,
        "initial_password": password if generated else None,
        "must_change_password": row.must_change_password,
        "sessions_revoked": True,
    }


@router.post("/{user_id}/unlock", response_model=PlatformUserOut)
def unlock_platform_user(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    row = _user_or_404(db, user_id)
    row.is_locked = False
    row.locked_until = None
    row.failed_login_attempts = 0
    db.commit()
    db.refresh(row)
    log_superadmin_action(
        db,
        "SUPERADMIN_USER_UNLOCK",
        actor_id=current.id,
        actor_username=current.username,
        target_type="SUPERADMIN_USER",
        target_id=row.id,
        details={"username": row.username},
        ip_address=client_ip(request),
    )
    return _payload(row)


@router.get("/{user_id}/sessions")
def list_platform_user_sessions(
    user_id: int,
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    _user_or_404(db, user_id)
    rows = (
        db.query(SuperAdminSession)
        .filter(SuperAdminSession.superadmin_id == user_id)
        .order_by(SuperAdminSession.created_at.desc())
        .all()
    )
    return {
        "user_id": user_id,
        "items": [
            {
                "id": row.id,
                "ip_address": row.ip_address,
                "user_agent": row.user_agent,
                "created_at": row.created_at,
                "last_seen_at": row.last_seen_at,
                "expires_at": row.expires_at,
                "revoked_at": row.revoked_at,
                "revoked_reason": row.revoked_reason,
            }
            for row in rows
        ],
        "total": len(rows),
    }


@router.post("/{user_id}/sessions/revoke")
def revoke_platform_user_sessions(
    user_id: int,
    request: Request,
    context: SuperAdminContext = Depends(get_current_superadmin_context),
    db: Session = Depends(get_db),
):
    row = _user_or_404(db, user_id)
    count = revoke_all_sessions(
        db,
        row.id,
        "REVOKED_BY_SUPERADMIN",
        except_jti=(
            context.session.jti if context.admin.id == row.id else None
        ),
    )
    log_superadmin_action(
        db,
        "SUPERADMIN_USER_SESSIONS_REVOKE",
        actor_id=context.admin.id,
        actor_username=context.admin.username,
        target_type="SUPERADMIN_USER",
        target_id=row.id,
        details={"username": row.username, "revoked_sessions": count},
        ip_address=client_ip(request),
    )
    return {"user_id": row.id, "revoked_sessions": count}
