"""Super Admin authentication endpoints under ``/api/superadmin/auth``."""

from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from config import settings
from database import get_db
from models.platform import (
    SuperAdmin,
    SuperAdminPasswordReset,
    SuperAdminSession,
)
from schemas.superadmin import (
    ChangePasswordRequest,
    ForgotPasswordRequest,
    LoginHistoryResponse,
    ResetPasswordRequest,
    SessionListResponse,
    SessionOut,
    SuperAdminLoginRequest,
    SuperAdminLoginResponse,
    SuperAdminMeResponse,
    SuperAdminOut,
    TwoFactorCodeRequest,
    TwoFactorDisableRequest,
    TwoFactorVerifyRequest,
)
from services.auth import hash_password, verify_password
from services.platform_mail import send_password_reset_email
from services.superadmin_audit import log_superadmin_action
from services.superadmin_auth import (
    TWO_FACTOR_TOKEN_TYPE,
    SuperAdminContext,
    client_ip,
    consume_password_reset,
    create_session,
    create_session_token,
    create_two_factor_challenge,
    decode_token,
    disable_admin_totp,
    enable_admin_totp,
    find_superadmin_by_login,
    get_current_superadmin_context,
    get_valid_password_reset,
    is_superadmin_locked,
    issue_password_reset,
    record_login_success,
    register_login_failure,
    reset_login_counters,
    revoke_all_sessions,
    revoke_session,
    set_pending_totp_secret,
    validate_password_strength,
    verify_admin_totp,
)
from utils.totp import generate_totp_secret, provisioning_uri

router = APIRouter(prefix="/auth", tags=["Super Admin Authentication"])

# A valid bcrypt hash used only to equalize timing for unknown usernames.
_DUMMY_PASSWORD_HASH = (
    "$2b$12$mmoxA2hqdc1Zwy.ha.8PgejpFP0oYELXO1iUlqASli3tez26Q8vYm"
)


def _admin_out(admin: SuperAdmin) -> SuperAdminOut:
    return SuperAdminOut.model_validate(admin)


def _login_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Incorrect username/email or password.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _complete_login(
    db: Session, admin: SuperAdmin, attempt_name: str, request: Request
) -> SuperAdminLoginResponse:
    session = create_session(db, admin, request)
    record_login_success(db, admin, attempt_name)
    token = create_session_token(admin, session)
    log_superadmin_action(
        db,
        "SUPERADMIN_LOGIN",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="SUPERADMIN",
        target_id=admin.id,
        details={"method": "password+2fa" if admin.totp_enabled else "password"},
        ip_address=client_ip(request),
    )
    return SuperAdminLoginResponse(
        access_token=token,
        token_type="bearer",
        expires_at=session.expires_at,
        user=_admin_out(admin),
    )


@router.post("/login", response_model=SuperAdminLoginResponse)
def login(
    payload: SuperAdminLoginRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    attempted = payload.username.strip()
    admin = find_superadmin_by_login(attempted, db)

    if admin is None:
        # Keep the response time comparable to a real bcrypt check.
        verify_password(payload.password, _DUMMY_PASSWORD_HASH)
        register_login_failure(db, None, attempted, "INVALID_CREDENTIALS")
        log_superadmin_action(
            db,
            "SUPERADMIN_LOGIN_FAILED",
            actor_username=attempted[:100],
            details={"reason": "INVALID_CREDENTIALS"},
            ip_address=client_ip(request),
        )
        raise _login_error()

    if is_superadmin_locked(admin):
        register_login_failure(db, admin, attempted, "ACCOUNT_LOCKED")
        log_superadmin_action(
            db,
            "SUPERADMIN_LOGIN_FAILED",
            actor_id=admin.id,
            actor_username=admin.username,
            details={"reason": "ACCOUNT_LOCKED"},
            ip_address=client_ip(request),
        )
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail="Account temporarily locked. Try again later.",
        )

    if not verify_password(payload.password, admin.hashed_password):
        register_login_failure(db, admin, attempted, "INVALID_CREDENTIALS")
        log_superadmin_action(
            db,
            "SUPERADMIN_LOGIN_FAILED",
            actor_id=admin.id,
            actor_username=admin.username,
            details={"reason": "INVALID_CREDENTIALS"},
            ip_address=client_ip(request),
        )
        raise _login_error()

    if not admin.is_active:
        register_login_failure(db, admin, attempted, "ACCOUNT_DISABLED")
        log_superadmin_action(
            db,
            "SUPERADMIN_LOGIN_FAILED",
            actor_id=admin.id,
            actor_username=admin.username,
            details={"reason": "ACCOUNT_DISABLED"},
            ip_address=client_ip(request),
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This Super Admin account is disabled.",
        )

    if admin.totp_enabled:
        reset_login_counters(admin)
        db.commit()
        challenge = create_two_factor_challenge(admin)
        log_superadmin_action(
            db,
            "SUPERADMIN_LOGIN_2FA_REQUIRED",
            actor_id=admin.id,
            actor_username=admin.username,
            details={"step": "password_verified"},
            ip_address=client_ip(request),
        )
        return SuperAdminLoginResponse(
            two_factor_required=True,
            challenge_token=challenge,
            challenge_expires_in=max(
                1, int(settings.SUPERADMIN_2FA_CHALLENGE_EXPIRE_MINUTES)
            ),
        )

    return _complete_login(db, admin, attempted, request)


@router.post("/2fa/verify", response_model=SuperAdminLoginResponse)
def verify_two_factor(
    payload: TwoFactorVerifyRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    data = decode_token(payload.challenge_token, TWO_FACTOR_TOKEN_TYPE)
    admin = db.query(SuperAdmin).filter(SuperAdmin.id == data.get("sa_id")).first()
    if admin is None or not admin.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This Super Admin account is disabled.",
        )
    if is_superadmin_locked(admin):
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail="Account temporarily locked. Try again later.",
        )
    if not verify_admin_totp(admin, payload.code):
        register_login_failure(db, admin, admin.username, "INVALID_2FA_CODE")
        log_superadmin_action(
            db,
            "SUPERADMIN_LOGIN_FAILED",
            actor_id=admin.id,
            actor_username=admin.username,
            details={"reason": "INVALID_2FA_CODE"},
            ip_address=client_ip(request),
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid verification code.",
        )

    return _complete_login(db, admin, admin.username, request)


@router.get("/me", response_model=SuperAdminMeResponse)
def me(context: SuperAdminContext = Depends(get_current_superadmin_context)):
    admin = context.admin
    response = SuperAdminMeResponse.model_validate(admin)
    response.session_id = context.session.id
    response.session_expires_at = context.session.expires_at
    response.server_time = datetime.utcnow()
    return response


@router.post("/logout")
def logout(
    request: Request,
    context: SuperAdminContext = Depends(get_current_superadmin_context),
    db: Session = Depends(get_db),
):
    revoke_session(db, context.session, "LOGOUT")
    log_superadmin_action(
        db,
        "SUPERADMIN_LOGOUT",
        actor_id=context.admin.id,
        actor_username=context.admin.username,
        target_type="SUPERADMIN_SESSION",
        target_id=context.session.id,
        ip_address=client_ip(request),
    )
    return {"message": "Logged out from this session."}


@router.post("/logout-all")
def logout_all(
    request: Request,
    context: SuperAdminContext = Depends(get_current_superadmin_context),
    db: Session = Depends(get_db),
):
    count = revoke_all_sessions(db, context.admin.id, "LOGOUT_ALL")
    log_superadmin_action(
        db,
        "SUPERADMIN_LOGOUT_ALL",
        actor_id=context.admin.id,
        actor_username=context.admin.username,
        details={"revoked_sessions": count},
        ip_address=client_ip(request),
    )
    return {"message": "Logged out from all sessions.", "revoked_sessions": count}


@router.get("/sessions", response_model=SessionListResponse)
def list_sessions(
    include_revoked: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    context: SuperAdminContext = Depends(get_current_superadmin_context),
    db: Session = Depends(get_db),
):
    query = db.query(SuperAdminSession).filter(
        SuperAdminSession.superadmin_id == context.admin.id
    )
    if not include_revoked:
        query = query.filter(SuperAdminSession.revoked_at.is_(None))
    total = query.count()
    rows = (
        query.order_by(SuperAdminSession.created_at.desc()).limit(limit).all()
    )
    items = [
        SessionOut(
            id=row.id,
            ip_address=row.ip_address,
            user_agent=row.user_agent,
            created_at=row.created_at,
            last_seen_at=row.last_seen_at,
            expires_at=row.expires_at,
            revoked_at=row.revoked_at,
            revoked_reason=row.revoked_reason,
            is_current=row.jti == context.session.jti,
        )
        for row in rows
    ]
    return SessionListResponse(items=items, total=total)


@router.delete("/sessions/{session_id}")
def revoke_one_session(
    session_id: int,
    request: Request,
    context: SuperAdminContext = Depends(get_current_superadmin_context),
    db: Session = Depends(get_db),
):
    row = (
        db.query(SuperAdminSession)
        .filter(
            SuperAdminSession.id == session_id,
            SuperAdminSession.superadmin_id == context.admin.id,
        )
        .first()
    )
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Session not found."
        )
    revoke_session(db, row, "REVOKED_BY_ADMIN")
    log_superadmin_action(
        db,
        "SUPERADMIN_SESSION_REVOKED",
        actor_id=context.admin.id,
        actor_username=context.admin.username,
        target_type="SUPERADMIN_SESSION",
        target_id=row.id,
        ip_address=client_ip(request),
    )
    return {"message": "Session revoked.", "session_id": row.id}


@router.post("/change-password")
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    context: SuperAdminContext = Depends(get_current_superadmin_context),
    db: Session = Depends(get_db),
):
    admin = context.admin
    if not verify_password(payload.current_password, admin.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect.",
        )
    try:
        validate_password_strength(payload.new_password)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )
    if verify_password(payload.new_password, admin.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must be different from the current password.",
        )

    admin.hashed_password = hash_password(payload.new_password)
    admin.password_changed_at = datetime.utcnow()
    admin.must_change_password = False
    reset_login_counters(admin)
    db.commit()

    revoked = revoke_all_sessions(
        db, admin.id, "PASSWORD_CHANGED", except_jti=context.session.jti
    )
    log_superadmin_action(
        db,
        "SUPERADMIN_PASSWORD_CHANGED",
        actor_id=admin.id,
        actor_username=admin.username,
        details={"revoked_other_sessions": revoked},
        ip_address=client_ip(request),
    )
    return {"message": "Password changed successfully."}


@router.post("/forgot-password")
def forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    """Start a reset without revealing whether the account exists."""
    generic = {
        "message": (
            "If the account exists, a password reset link has been sent to "
            "the registered email address."
        )
    }
    login_value = payload.login.strip()
    admin = find_superadmin_by_login(login_value, db)
    if admin is None or not admin.is_active:
        return generic

    # One reset request per minute per account.
    recent = (
        db.query(SuperAdminPasswordReset)
        .filter(
            SuperAdminPasswordReset.superadmin_id == admin.id,
            SuperAdminPasswordReset.created_at
            >= datetime.utcnow() - timedelta(minutes=1),
        )
        .order_by(SuperAdminPasswordReset.created_at.desc())
        .first()
    )
    if recent is not None:
        return generic

    raw_token = issue_password_reset(db, admin, client_ip(request))
    reset_url = (
        f"{settings.ADMIN_APP_URL.rstrip('/')}/reset-password?token={raw_token}"
    )
    email_sent = send_password_reset_email(
        admin.email,
        admin.full_name,
        reset_url,
        int(settings.SUPERADMIN_RESET_TOKEN_EXPIRE_MINUTES),
    )
    log_superadmin_action(
        db,
        "SUPERADMIN_PASSWORD_RESET_REQUESTED",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="SUPERADMIN",
        target_id=admin.id,
        details={"email_sent": email_sent},
        ip_address=client_ip(request),
    )

    if settings.SUPERADMIN_EXPOSE_RESET_LINK_IN_RESPONSE:
        # Explicit development opt-in only. Never enable in production.
        return {**generic, "reset_url": reset_url, "email_sent": email_sent}
    return generic


@router.post("/reset-password")
def reset_password(
    payload: ResetPasswordRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    reset = get_valid_password_reset(db, payload.token)
    if reset is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired password reset link.",
        )
    try:
        validate_password_strength(payload.new_password)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )

    admin = consume_password_reset(db, reset, payload.new_password)
    log_superadmin_action(
        db,
        "SUPERADMIN_PASSWORD_RESET_COMPLETED",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="SUPERADMIN",
        target_id=admin.id,
        details={"sessions_revoked": "all"},
        ip_address=client_ip(request),
    )
    return {
        "message": "Password reset successfully. Sign in with your new password."
    }


@router.get("/login-history", response_model=LoginHistoryResponse)
def login_history(
    limit: int = Query(default=50, ge=1, le=200),
    context: SuperAdminContext = Depends(get_current_superadmin_context),
    db: Session = Depends(get_db),
):
    from models.platform import SuperAdminLoginAttempt

    query = db.query(SuperAdminLoginAttempt).filter(
        SuperAdminLoginAttempt.superadmin_id == context.admin.id
    )
    total = query.count()
    rows = (
        query.order_by(SuperAdminLoginAttempt.created_at.desc())
        .limit(limit)
        .all()
    )
    return LoginHistoryResponse(items=rows, total=total)


@router.post("/2fa/setup")
def two_factor_setup(
    request: Request,
    context: SuperAdminContext = Depends(get_current_superadmin_context),
    db: Session = Depends(get_db),
):
    admin = context.admin
    if admin.totp_enabled:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Two-factor authentication is already enabled.",
        )
    secret = generate_totp_secret()
    set_pending_totp_secret(db, admin, secret)
    uri = provisioning_uri(
        secret,
        admin.email,
        settings.SUPERADMIN_2FA_ISSUER,
    )
    log_superadmin_action(
        db,
        "SUPERADMIN_2FA_SETUP_STARTED",
        actor_id=admin.id,
        actor_username=admin.username,
        ip_address=client_ip(request),
    )
    return {
        "secret": secret,
        "otpauth_uri": uri,
        "issuer": settings.SUPERADMIN_2FA_ISSUER,
        "account": admin.email,
        "digits": 6,
        "period": 30,
        "message": "Scan the URI, then confirm with a 6-digit code to enable.",
    }


@router.post("/2fa/enable")
def two_factor_enable(
    payload: TwoFactorCodeRequest,
    request: Request,
    context: SuperAdminContext = Depends(get_current_superadmin_context),
    db: Session = Depends(get_db),
):
    admin = context.admin
    if admin.totp_enabled:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Two-factor authentication is already enabled.",
        )
    if not admin.totp_secret:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Start two-factor setup before enabling it.",
        )
    if not enable_admin_totp(db, admin, payload.code):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid verification code.",
        )
    log_superadmin_action(
        db,
        "SUPERADMIN_2FA_ENABLED",
        actor_id=admin.id,
        actor_username=admin.username,
        ip_address=client_ip(request),
    )
    return {"message": "Two-factor authentication enabled."}


@router.post("/2fa/disable")
def two_factor_disable(
    payload: TwoFactorDisableRequest,
    request: Request,
    context: SuperAdminContext = Depends(get_current_superadmin_context),
    db: Session = Depends(get_db),
):
    admin = context.admin
    if not admin.totp_enabled:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Two-factor authentication is not enabled.",
        )
    if not verify_password(payload.password, admin.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password is incorrect.",
        )
    if not verify_admin_totp(admin, payload.code):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid verification code.",
        )
    disable_admin_totp(db, admin)
    log_superadmin_action(
        db,
        "SUPERADMIN_2FA_DISABLED",
        actor_id=admin.id,
        actor_username=admin.username,
        ip_address=client_ip(request),
    )
    return {"message": "Two-factor authentication disabled."}
