"""Encryption/hashing helpers for mobile device FCM registration tokens.

Uses a dedicated Fernet key derived from ``settings.SECRET_KEY`` with domain
separation, matching the pattern already used for other encrypted integration
secrets. Raw FCM tokens are never stored or returned.
"""

import base64
import hashlib
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

from config import settings


def _fernet() -> Fernet:
    digest = hashlib.sha256(
        f"{settings.SECRET_KEY}:mobile-device-fcm-token".encode("utf-8")
    ).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_fcm_token(token: str) -> str:
    cleaned = str(token or "").strip()
    if not cleaned:
        raise ValueError("FCM token must not be empty.")
    return _fernet().encrypt(cleaned.encode("utf-8")).decode("ascii")


def decrypt_fcm_token(encrypted: Optional[str]) -> Optional[str]:
    if not encrypted:
        return None
    try:
        return _fernet().decrypt(encrypted.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError):
        return None


def hash_fcm_token(token: Optional[str]) -> Optional[str]:
    cleaned = str(token or "").strip()
    if not cleaned:
        return None
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()
