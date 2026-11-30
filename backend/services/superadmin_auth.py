"""Super Admin authentication, session and password-reset primitives.

Security invariants enforced here:

* Super Admin tokens use a separate signing key and ``token_type`` claim, so a
  company CRM token can never authenticate a platform API (and vice versa).
* Every request validates the server-side session row, not just the JWT.
* Password resets are single-use, hashed at rest and revoke all sessions.
* TOTP secrets are encrypted at rest and never returned after setup.
"""

import base64
import hashlib
import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

import jwt
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from config import settings
from database import get_db
from models.platform import (
    SuperAdmin,
    SuperAdminPasswordReset,
    SuperAdminSession,
)
from services.auth import hash_password, verify_password
from utils.totp import verify_totp

logger = logging.getLogger("wacrm.superadmin.auth")

TOKEN_TYPE = "superadmin_access"
TWO_FACTOR_TOKEN_TYPE = "superadmin_2fa"

MIN_PASSWORD_LENGTH = 12

bearer_scheme = HTTPBearer(auto_error=False)

# Paths that remain usable while a freshly bootstrapped/reset account must
# choose a new password. Everything else is blocked server-side.
_PASSWORD_CHANGE_ALLOWED_SUFFIXES = (
    "/auth/me",
    "/auth/change-password",
    "/auth/logout",
    "/auth/logout-all",
    "/auth/sessions",
    "/auth/2fa/setup",
    "/auth/2fa/enable",
    "/auth/2fa/disable",
)


def signing_key() -> str:
    """Return the dedicated Super Admin signing key.

    A derived key keeps development tokens separate from CRM tokens. A
    production deployment must set an independent ``SUPERADMIN_SECRET_KEY``.
    """
    configured = (settings.SUPERADMIN_SECRET_KEY or "").strip()
    if configured:
        return configured
    return hashlib.sha256(
        f"wa-crm-superadmin|{settings.SECRET_KEY}".encode("utf-8")
    ).hexdigest()


def _totp_fernet() -> Fernet:
    digest = hashlib.sha256(
        f"wa-crm-superadmin-totp|{signing_key()}".encode("utf-8")
    ).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_totp_secret(secret: str) -> str:
    return _totp_fernet().encrypt(secret.encode("utf-8")).decode("ascii")


def decrypt_totp_secret(ciphertext: Optional[str]) -> Optional[str]:
    if not ciphertext:
        return None
    try:
        return _totp_fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        logger.error("Stored Super Admin TOTP secret could not be decrypted")
        return None


def validate_password_strength(password: str) -> None:
    """Raise ValueError with a user-safe message when the password is weak."""
    if not password or len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(
            f"Password must be at least {MIN_PASSWORD_LENGTH} characters long."
        )
    classes = sum(
        (
            any(ch.islower() for ch in password),
            any(ch.isupper() for ch in password),
            any(ch.isdigit() for ch in password),
            any(not ch.isalnum() for ch in password),
        )
    )
    if classes < 3:
        raise ValueError(
            "Password must include at least three of: lowercase letters, "
            "uppercase letters, numbers, special characters."
        )


def client_ip(request: Optional[Request]) -> Optional[str]:
    if request is None:
        return None
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    return request.client.host[:64] if request.client else None


def client_user_agent(request: Optional[Request]) -> Optional[str]:
    if request is None:
        return None
    return (request.headers.get("user-agent") or "")[:500] or None


def find_superadmin_by_login(login_input: str, db: Session) -> Optional[SuperAdmin]:
    value = (login_input or "").strip().lower()
    if not value:
        return None
    return (
        db.query(SuperAdmin)
        .filter(
            or_(
                func.lower(SuperAdmin.username) == value,
                func.lower(SuperAdmin.email) == value,
            )
        )
        .first()
    )


def is_superadmin_locked(admin: Optional[SuperAdmin]) -> bool:
    if admin is None:
        return False
    if admin.is_locked:
        return True
    return bool(admin.locked_until and admin.locked_until > datetime.utcnow())


def reset_login_counters(admin: SuperAdmin) -> None:
    admin.failed_login_attempts = 0
    admin.locked_until = None


def register_login_failure(
    db: Session,
    admin: Optional[SuperAdmin],
    attempted_username: str,
    reason: str,
) -> None:
    """Increment the lockout counter and persist the failed attempt."""
    from models.platform import SuperAdminLoginAttempt

    if admin is not None:
        admin.failed_login_attempts = (admin.failed_login_attempts or 0) + 1
        max_attempts = max(1, int(settings.SUPERADMIN_MAX_FAILED_LOGINS))
        if admin.failed_login_attempts >= max_attempts:
            admin.locked_until = datetime.utcnow() + timedelta(
                minutes=max(1, int(settings.SUPERADMIN_LOCKOUT_MINUTES))
            )
            admin.failed_login_attempts = 0
            reason = f"{reason}_LOCKED"

    db.add(
        SuperAdminLoginAttempt(
            superadmin_id=admin.id if admin else None,
            username=(attempted_username or "")[:255],
            success=False,
            failure_reason=reason[:100],
        )
    )
    db.commit()


def record_login_success(
    db: Session, admin: SuperAdmin, attempted_username: str
) -> None:
    from models.platform import SuperAdminLoginAttempt

    reset_login_counters(admin)
    admin.last_login = datetime.utcnow()
    db.add(
        SuperAdminLoginAttempt(
            superadmin_id=admin.id,
            username=(attempted_username or "")[:255],
            success=True,
            failure_reason=None,
        )
    )
    db.commit()


def create_session(
    db: Session, admin: SuperAdmin, request: Optional[Request]
) -> SuperAdminSession:
    now = datetime.utcnow()
    session = SuperAdminSession(
        superadmin_id=admin.id,
        jti=uuid.uuid4().hex,
        ip_address=client_ip(request),
        user_agent=client_user_agent(request),
        created_at=now,
        last_seen_at=now,
        expires_at=now
        + timedelta(
            minutes=max(5, int(settings.SUPERADMIN_ACCESS_TOKEN_EXPIRE_MINUTES))
        ),
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    return session


def create_session_token(
    admin: SuperAdmin, session: SuperAdminSession, expires_delta: Optional[timedelta] = None
) -> str:
    now = datetime.utcnow()
    expires = now + (
        expires_delta
        or timedelta(
            minutes=max(5, int(settings.SUPERADMIN_ACCESS_TOKEN_EXPIRE_MINUTES))
        )
    )
    payload = {
        "sub": admin.username,
        "sa_id": admin.id,
        "sid": session.jti,
        "token_type": TOKEN_TYPE,
        "iat": now,
        "exp": expires,
    }
    return jwt.encode(payload, signing_key(), algorithm=settings.ALGORITHM)


def create_two_factor_challenge(admin: SuperAdmin) -> str:
    now = datetime.utcnow()
    payload = {
        "sub": admin.username,
        "sa_id": admin.id,
        "token_type": TWO_FACTOR_TOKEN_TYPE,
        "iat": now,
        "exp": now
        + timedelta(
            minutes=max(1, int(settings.SUPERADMIN_2FA_CHALLENGE_EXPIRE_MINUTES))
        ),
    }
    return jwt.encode(payload, signing_key(), algorithm=settings.ALGORITHM)


def decode_token(token: str, expected_type: str) -> dict:
    error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired Super Admin session.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(
            token, signing_key(), algorithms=[settings.ALGORITHM]
        )
    except jwt.PyJWTError:
        raise error
    if payload.get("token_type") != expected_type:
        raise error
    return payload


@dataclass
class SuperAdminContext:
    admin: SuperAdmin
    session: SuperAdminSession


def get_current_superadmin_context(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> SuperAdminContext:
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired Super Admin session.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise unauthorized

    payload = decode_token(credentials.credentials, TOKEN_TYPE)
    sa_id = payload.get("sa_id")
    jti = payload.get("sid")
    if not sa_id or not jti:
        raise unauthorized

    session = (
        db.query(SuperAdminSession)
        .filter(
            SuperAdminSession.jti == jti,
            SuperAdminSession.superadmin_id == sa_id,
        )
        .first()
    )
    now = datetime.utcnow()
    if (
        session is None
        or session.revoked_at is not None
        or session.expires_at <= now
    ):
        raise unauthorized

    admin = db.query(SuperAdmin).filter(SuperAdmin.id == sa_id).first()
    if admin is None or not admin.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Super Admin account is disabled.",
        )
    if is_superadmin_locked(admin):
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail="Super Admin account is temporarily locked.",
        )

    # Throttle last-seen writes to at most once every five minutes.
    if session.last_seen_at is None or now - session.last_seen_at > timedelta(minutes=5):
        session.last_seen_at = now
        db.commit()

    if admin.must_change_password:
        path = (request.url.path or "").rstrip("/")
        if not any(path.endswith(suffix) for suffix in _PASSWORD_CHANGE_ALLOWED_SUFFIXES):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    "Password change required before accessing the platform."
                ),
                headers={"X-Superadmin-Password-Change": "required"},
            )

    return SuperAdminContext(admin=admin, session=session)


def get_current_superadmin(
    context: SuperAdminContext = Depends(get_current_superadmin_context),
) -> SuperAdmin:
    return context.admin


def revoke_session(db: Session, session: SuperAdminSession, reason: str) -> None:
    if session.revoked_at is None:
        session.revoked_at = datetime.utcnow()
        session.revoked_reason = (reason or "LOGOUT")[:100]
        db.commit()


def revoke_all_sessions(
    db: Session,
    superadmin_id: int,
    reason: str,
    except_jti: Optional[str] = None,
) -> int:
    query = db.query(SuperAdminSession).filter(
        SuperAdminSession.superadmin_id == superadmin_id,
        SuperAdminSession.revoked_at.is_(None),
    )
    if except_jti:
        query = query.filter(SuperAdminSession.jti != except_jti)
    count = 0
    now = datetime.utcnow()
    for session in query.all():
        session.revoked_at = now
        session.revoked_reason = (reason or "REVOKED")[:100]
        count += 1
    db.commit()
    return count


def issue_password_reset(
    db: Session, admin: SuperAdmin, requested_ip: Optional[str] = None
) -> str:
    """Create a single-use reset token and return the plain token.

    The plain token is handed to the mailer exactly once; only its SHA-256
    hash is persisted.
    """
    now = datetime.utcnow()
    # Invalidate any older unused link.
    db.query(SuperAdminPasswordReset).filter(
        SuperAdminPasswordReset.superadmin_id == admin.id,
        SuperAdminPasswordReset.used_at.is_(None),
    ).update({SuperAdminPasswordReset.used_at: now})

    raw_token = secrets.token_urlsafe(48)
    db.add(
        SuperAdminPasswordReset(
            superadmin_id=admin.id,
            token_hash=hashlib.sha256(raw_token.encode("utf-8")).hexdigest(),
            requested_ip=requested_ip,
            expires_at=now
            + timedelta(
                minutes=max(
                    5, int(settings.SUPERADMIN_RESET_TOKEN_EXPIRE_MINUTES)
                )
            ),
        )
    )
    db.commit()
    return raw_token


def hash_reset_token(raw_token: str) -> str:
    return hashlib.sha256((raw_token or "").encode("utf-8")).hexdigest()


def get_valid_password_reset(
    db: Session, raw_token: str
) -> Optional[SuperAdminPasswordReset]:
    row = (
        db.query(SuperAdminPasswordReset)
        .filter(
            SuperAdminPasswordReset.token_hash == hash_reset_token(raw_token),
            SuperAdminPasswordReset.used_at.is_(None),
        )
        .first()
    )
    if row is None or row.expires_at <= datetime.utcnow():
        return None
    return row


def consume_password_reset(
    db: Session, reset: SuperAdminPasswordReset, new_password: str
) -> SuperAdmin:
    admin = (
        db.query(SuperAdmin)
        .filter(SuperAdmin.id == reset.superadmin_id)
        .first()
    )
    if admin is None:
        raise ValueError("Super Admin account no longer exists.")
    if not admin.is_active:
        raise ValueError("Super Admin account is disabled.")

    now = datetime.utcnow()
    admin.hashed_password = hash_password(new_password)
    admin.password_changed_at = now
    admin.must_change_password = False
    reset_login_counters(admin)
    reset.used_at = now

    db.query(SuperAdminSession).filter(
        SuperAdminSession.superadmin_id == admin.id,
        SuperAdminSession.revoked_at.is_(None),
    ).update(
        {
            SuperAdminSession.revoked_at: now,
            SuperAdminSession.revoked_reason: "PASSWORD_RESET",
        }
    )
    db.commit()
    return admin


def verify_admin_totp(admin: SuperAdmin, code: str) -> bool:
    secret = decrypt_totp_secret(admin.totp_secret)
    if not secret:
        return False
    return verify_totp(secret, code)


def set_pending_totp_secret(db: Session, admin: SuperAdmin, secret: str) -> None:
    admin.totp_secret = encrypt_totp_secret(secret)
    admin.totp_enabled = False
    db.commit()


def enable_admin_totp(db: Session, admin: SuperAdmin, code: str) -> bool:
    if not verify_admin_totp(admin, code):
        return False
    admin.totp_enabled = True
    db.commit()
    return True


def disable_admin_totp(db: Session, admin: SuperAdmin) -> None:
    admin.totp_enabled = False
    admin.totp_secret = None
    db.commit()
