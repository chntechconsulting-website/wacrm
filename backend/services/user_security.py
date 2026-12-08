"""Company CRM login throttling and per-user TOTP two-factor authentication.

The implementation deliberately mirrors the proven Super Admin TOTP flow but
keeps its own encryption salt and challenge token type so a CRM session can
never be confused with a platform session.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from datetime import datetime, timedelta
from typing import Optional

import jwt
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException, Request, status
from sqlalchemy.orm import Session

from config import settings
from models.user import User
from models.user_security import LoginThrottle, UserTwoFactor
from services.auth import create_access_token, verify_password
from utils.totp import (
    generate_totp_secret,
    provisioning_uri,
    verify_totp,
)

CHALLENGE_TOKEN_TYPE = "crm_2fa"
RECOVERY_CODE_COUNT = 10


# ---------------------------------------------------------------------------
# Secret encryption
# ---------------------------------------------------------------------------

def _fernet() -> Fernet:
    digest = hashlib.sha256(
        f"wa-crm-user-totp|{settings.SECRET_KEY}".encode("utf-8")
    ).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(secret: str) -> str:
    return _fernet().encrypt(secret.encode("utf-8")).decode("ascii")


def decrypt_secret(ciphertext: Optional[str]) -> Optional[str]:
    if not ciphertext:
        return None
    try:
        return _fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return None


# ---------------------------------------------------------------------------
# Client address helpers
# ---------------------------------------------------------------------------

def client_ip(request: Optional[Request]) -> str:
    if request is None:
        return "unknown"
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64] or "unknown"
    return request.client.host[:64] if request.client and request.client.host else "unknown"


def _login_identifier(login: str) -> str:
    return f"user:{(login or '').strip().lower()[:200]}"


def _ip_identifier(request: Optional[Request]) -> str:
    return f"ip:{client_ip(request)}"


# ---------------------------------------------------------------------------
# Login lockout
# ---------------------------------------------------------------------------

def _get_throttle_row(db: Session, identifier: str) -> LoginThrottle:
    row = (
        db.query(LoginThrottle)
        .filter(LoginThrottle.identifier == identifier)
        .first()
    )
    if row is None:
        row = LoginThrottle(identifier=identifier, failed_attempts=0)
        db.add(row)
        db.flush()
    return row


def _check_row(row: LoginThrottle, now: datetime) -> None:
    if row.locked_until and row.locked_until > now:
        remaining = max(1, int((row.locked_until - now).total_seconds() // 60) + 1)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                "Too many failed sign-in attempts. "
                f"Please try again in about {remaining} minute(s)."
            ),
            headers={"Retry-After": str(remaining * 60)},
        )
    if row.locked_until and row.locked_until <= now:
        row.locked_until = None
        row.failed_attempts = 0


def assert_login_allowed(
    db: Session, login: str, request: Optional[Request] = None
) -> None:
    now = datetime.utcnow()
    identifiers = [_login_identifier(login), _ip_identifier(request)]
    rows = (
        db.query(LoginThrottle)
        .filter(LoginThrottle.identifier.in_(identifiers))
        .all()
    )
    for row in rows:
        _check_row(row, now)
    db.commit()


def register_login_failure(
    db: Session, login: str, request: Optional[Request] = None
) -> None:
    """Increment both the account and IP counters, locking when thresholds hit."""
    now = datetime.utcnow()
    specs = (
        (_login_identifier(login), max(1, settings.LOGIN_MAX_FAILED_ATTEMPTS)),
        (_ip_identifier(request), max(1, settings.LOGIN_IP_MAX_FAILED_ATTEMPTS)),
    )
    for identifier, threshold in specs:
        row = _get_throttle_row(db, identifier)
        # A quiet day resets an expired counter so occasional typos never
        # accumulate into a permanent lock.
        if (
            row.last_attempt_at
            and row.last_attempt_at < now - timedelta(hours=24)
            and not row.locked_until
        ):
            row.failed_attempts = 0
        _check_row(row, now)
        row.failed_attempts = (row.failed_attempts or 0) + 1
        row.last_attempt_at = now
        if row.failed_attempts >= threshold:
            row.locked_until = now + timedelta(
                minutes=max(1, settings.LOGIN_LOCKOUT_MINUTES)
            )
            row.failed_attempts = 0
    db.commit()


def clear_login_failures(
    db: Session, login: str, request: Optional[Request] = None
) -> None:
    identifiers = [_login_identifier(login), _ip_identifier(request)]
    db.query(LoginThrottle).filter(
        LoginThrottle.identifier.in_(identifiers)
    ).delete(synchronize_session=False)
    db.commit()


# ---------------------------------------------------------------------------
# TOTP state
# ---------------------------------------------------------------------------

def get_two_factor(db: Session, user_id: int) -> Optional[UserTwoFactor]:
    return (
        db.query(UserTwoFactor)
        .filter(UserTwoFactor.user_id == user_id)
        .first()
    )


def is_two_factor_enabled(db: Session, user_id: int) -> bool:
    row = get_two_factor(db, user_id)
    return bool(row and row.enabled)


def two_factor_status(db: Session, user_id: int) -> dict:
    row = get_two_factor(db, user_id)
    return {
        "enabled": bool(row and row.enabled),
        "confirmed_at": row.confirmed_at if row and row.enabled else None,
    }


def begin_setup(db: Session, user: User) -> dict:
    row = get_two_factor(db, user.id)
    if row and row.enabled:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Two-factor authentication is already enabled. Disable it first.",
        )
    secret = generate_totp_secret()
    if row is None:
        row = UserTwoFactor(user_id=user.id)
        db.add(row)
    row.secret_encrypted = encrypt_secret(secret)
    row.enabled = False
    row.recovery_codes = None
    row.confirmed_at = None
    db.commit()
    account = user.username
    return {
        "secret": secret,
        "otpauth_uri": provisioning_uri(
            secret,
            account_name=account,
            issuer=settings.USER_2FA_ISSUER,
        ),
    }


def _hash_recovery_code(code: str) -> str:
    normalized = "".join((code or "").split()).replace("-", "").upper()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _generate_recovery_codes() -> tuple[list[str], list[str]]:
    plain: list[str] = []
    hashed: list[str] = []
    for _ in range(RECOVERY_CODE_COUNT):
        # 8 random bytes -> 16 hex characters (64 bits). Enough entropy that a
        # fast SHA-256 lookup hash is safe even if the database leaks.
        raw = secrets.token_hex(8).upper()
        code = f"{raw[:4]}-{raw[4:8]}-{raw[8:12]}-{raw[12:]}"
        plain.append(code)
        hashed.append(_hash_recovery_code(code))
    return plain, hashed


def confirm_setup(db: Session, user: User, code: str) -> list[str]:
    row = get_two_factor(db, user.id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Start two-factor setup before confirming it.",
        )
    if row.enabled:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Two-factor authentication is already enabled.",
        )
    secret = decrypt_secret(row.secret_encrypted)
    if not secret or not verify_totp(secret, code):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="That authentication code is not valid. Try the current code.",
        )
    codes, hashed = _generate_recovery_codes()
    row.enabled = True
    row.recovery_codes = json.dumps(hashed)
    row.confirmed_at = datetime.utcnow()
    db.commit()
    return codes


def verify_user_code(db: Session, user_id: int, code: str) -> bool:
    row = get_two_factor(db, user_id)
    if row is None or not row.enabled:
        return False
    secret = decrypt_secret(row.secret_encrypted)
    if secret and verify_totp(secret, code):
        return True
    # One-time recovery code. Consume it immediately on a match.
    candidate = _hash_recovery_code(code)
    try:
        hashes = json.loads(row.recovery_codes or "[]")
    except (TypeError, ValueError):
        hashes = []
    if candidate in hashes:
        hashes.remove(candidate)
        row.recovery_codes = json.dumps(hashes)
        db.commit()
        return True
    return False


def disable_two_factor(db: Session, user: User, password: str, code: str) -> None:
    if not verify_password(password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Current password is incorrect.",
        )
    if not verify_user_code(db, user.id, code):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A valid authenticator or recovery code is required.",
        )
    row = get_two_factor(db, user.id)
    if row is not None:
        db.delete(row)
        db.commit()


def reset_two_factor(db: Session, user_id: int) -> bool:
    row = get_two_factor(db, user_id)
    if row is None:
        return False
    db.delete(row)
    db.commit()
    return True


# ---------------------------------------------------------------------------
# Two-factor challenge tokens
# ---------------------------------------------------------------------------

def create_challenge_token(user: User) -> str:
    return create_access_token(
        {
            "sub": user.username,
            "user_id": user.id,
            "token_type": CHALLENGE_TOKEN_TYPE,
        },
        expires_delta=timedelta(
            minutes=max(1, settings.USER_2FA_CHALLENGE_EXPIRE_MINUTES)
        ),
    )


def user_from_challenge_token(token: str, db: Session) -> User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="The two-factor challenge expired. Sign in again.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(
            token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM]
        )
    except jwt.PyJWTError:
        raise credentials_exception
    if payload.get("token_type") != CHALLENGE_TOKEN_TYPE:
        raise credentials_exception
    user_id = payload.get("user_id")
    try:
        user = db.query(User).filter(User.id == int(user_id)).first()
    except (TypeError, ValueError):
        user = None
    if user is None or not user.is_active:
        raise credentials_exception
    return user
