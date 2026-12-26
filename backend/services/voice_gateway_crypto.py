"""Cryptographic helpers for Voice Gateway + SIP/WebRTC calling.

Every stored credential is either hashed (never recoverable) or encrypted with
a dedicated Fernet key derived from ``settings.SECRET_KEY`` using domain
separation, matching the pattern used for FCM tokens and other integration
secrets in this codebase.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import string
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

from config import settings

_PAIRING_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_TOKEN_ALPHABET = string.ascii_letters + string.digits
_SIP_TARGET_RE = re.compile(r"^[A-Za-z0-9_.@+*#:\-;=]+$")


def _fernet() -> Fernet:
    digest = hashlib.sha256(
        f"{settings.SECRET_KEY}:voice-gateway-credentials".encode("utf-8")
    ).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_voice_secret(value: str) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        raise ValueError("Secret must not be empty.")
    return _fernet().encrypt(cleaned.encode("utf-8")).decode("ascii")


def decrypt_voice_secret(encrypted: Optional[str]) -> Optional[str]:
    if not encrypted:
        return None
    try:
        return _fernet().decrypt(encrypted.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError):
        return None


def sha256_hex(value: Optional[str]) -> Optional[str]:
    cleaned = str(value or "").strip()
    if not cleaned:
        return None
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()


def generate_gateway_token() -> str:
    return "vgw_" + secrets.token_urlsafe(36)


def generate_webhook_secret() -> str:
    return "whsec_" + secrets.token_urlsafe(36)


def generate_sip_password() -> str:
    return "sip_" + "".join(
        secrets.choice(_TOKEN_ALPHABET) for _ in range(24)
    )


def normalize_pairing_code(raw: Optional[str]) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]", "", str(raw or "")).upper()
    return cleaned


def generate_pairing_code() -> str:
    chunk = "".join(secrets.choice(_PAIRING_ALPHABET) for _ in range(8))
    return f"{chunk[:4]}-{chunk[4:]}"


def secret_last4(value: Optional[str]) -> Optional[str]:
    cleaned = str(value or "")
    return cleaned[-4:] if len(cleaned) >= 4 else None


def webhook_signature(secret: str, timestamp: str, raw_body: bytes) -> str:
    message = str(timestamp).encode("utf-8") + b"." + (raw_body or b"")
    return hmac.new(
        str(secret).encode("utf-8"), message, hashlib.sha256
    ).hexdigest()


def verify_webhook_signature(
    secret: Optional[str],
    timestamp: Optional[str],
    raw_body: bytes,
    signature: Optional[str],
) -> bool:
    if not secret or not timestamp or not signature:
        return False
    try:
        expected = webhook_signature(str(secret), str(timestamp), raw_body)
    except Exception:
        return False
    provided = str(signature).strip().lower()
    if provided.startswith("sha256="):
        provided = provided[len("sha256="):]
    return hmac.compare_digest(expected, provided)


def validate_sip_ws_url(raw_url: Optional[str]) -> str:
    """Validate and normalize the browser SIP WebSocket URL."""
    value = str(raw_url or "").strip()
    if not value:
        raise ValueError("SIP WebSocket URL is required.")
    if len(value) > 300:
        raise ValueError("SIP WebSocket URL is too long.")
    lower = value.lower()
    if lower.startswith("wss://"):
        pass
    elif lower.startswith("ws://"):
        if not bool(settings.VOICE_GATEWAY_SIP_ALLOW_INSECURE_WS):
            raise ValueError(
                "SIP WebSocket URL must use wss:// (TLS). Plain ws:// is only "
                "allowed when explicitly enabled for local development."
            )
    else:
        raise ValueError("SIP WebSocket URL must start with wss:// or ws://.")
    if "@" in value.split("://", 1)[1].split("/", 1)[0]:
        raise ValueError("SIP WebSocket URL must not embed credentials.")
    return value


def validate_sip_domain(raw_domain: Optional[str]) -> str:
    value = str(raw_domain or "").strip().lower()
    if not value:
        raise ValueError("SIP domain/realm is required.")
    if len(value) > 180:
        raise ValueError("SIP domain is too long.")
    if not re.match(r"^[A-Za-z0-9.\-:\[\]]+$", value):
        raise ValueError("SIP domain contains unsupported characters.")
    return value


def validate_sip_username(raw_username: Optional[str]) -> str:
    value = str(raw_username or "").strip()
    if not value:
        raise ValueError("SIP username is required.")
    if len(value) > 100:
        raise ValueError("SIP username is too long.")
    if not re.match(r"^[A-Za-z0-9_.@+\-]+$", value):
        raise ValueError("SIP username contains unsupported characters.")
    return value


def validate_sip_target(raw_target: Optional[str]) -> str:
    value = str(raw_target or "").strip()
    if not value:
        raise ValueError("SIP dial target is required.")
    if len(value) > 200:
        raise ValueError("SIP dial target is too long.")
    if not _SIP_TARGET_RE.match(value):
        raise ValueError("SIP dial target contains unsupported characters.")
    return value


def build_sip_dial_uri(
    target: Optional[str],
    *,
    domain: Optional[str] = None,
    default_domain: Optional[str] = None,
) -> str:
    """Resolve a configured channel target into a full SIP URI.

    Accepts already-qualified ``sip:user@host`` / ``sips:user@host`` values or
    a bare extension/user that is qualified with the assignment's SIP domain
    (falling back to the configured default domain or the WS host).
    """
    raw = validate_sip_target(target)
    lower = raw.lower()
    if lower.startswith("sip:") or lower.startswith("sips:"):
        return raw
    realm = str(domain or default_domain or "").strip()
    if not realm:
        raise ValueError(
            "A SIP domain is required to qualify the channel dial target."
        )
    return f"sip:{raw}@{realm}"


def phone_digits(raw: Optional[str]) -> str:
    return "".join(ch for ch in str(raw or "") if ch.isdigit())
