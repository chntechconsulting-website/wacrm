"""Effective, server-side-only configuration for the WA HRMS Onboarding API."""

from __future__ import annotations

import base64
import hashlib
import logging
from dataclasses import dataclass
from typing import Optional, Tuple
from urllib.parse import urlparse

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import Session

from config import settings
from models.wahrms_onboarding import WahrmsOnboardingIntegration

logger = logging.getLogger("wacrm.wahrms_onboarding")

INTEGRATION_ROW_ID = 1
DEFAULT_BASE_URL = "https://api.wahrms.com/api/v1/integrations/onboarding"
WEBHOOK_PATH = "/webhooks/wahrms-onboarding"

CHANNEL_PARTNER_KEY_MESSAGE = (
    "Channel Partner API keys (wak_...) are refused by the WA HRMS Onboarding "
    "API. Create an Onboarding API key (woa_...) in Super Admin -> Onboarding "
    "-> API & webhooks."
)


def _fernet() -> Fernet:
    """Derive a stable Fernet key from the application SECRET_KEY."""
    digest = hashlib.sha256(
        f"wahrms-onboarding:{settings.SECRET_KEY}".encode("utf-8")
    ).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(value: str) -> str:
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_secret(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    try:
        return _fernet().decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        logger.warning(
            "Stored WAHRMS Onboarding secret could not be decrypted; "
            "falling back to the environment value."
        )
        return None


def mask_secret(value: Optional[str], visible: int = 4) -> str:
    if not value:
        return ""
    if len(value) <= visible:
        return "•" * len(value)
    return ("•" * max(4, min(12, len(value) - visible))) + value[-visible:]


def normalise_base_url(value: Optional[str]) -> Optional[str]:
    """Validate an admin-provided base URL and remove a trailing slash."""
    if not value:
        return None
    candidate = value.strip().rstrip("/")
    parsed = urlparse(candidate)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("API base URL must be an absolute http(s) URL.")
    return candidate


def validate_api_key(value: str) -> str:
    """Reject channel partner keys, which the Onboarding API refuses with 403."""
    cleaned = (value or "").strip()
    if cleaned.lower().startswith("wak_"):
        raise ValueError(CHANNEL_PARTNER_KEY_MESSAGE)
    return cleaned


@dataclass
class EffectiveConfig:
    base_url: str
    api_key: str
    base_url_source: str
    api_key_source: str

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key)

    @property
    def is_channel_partner_key(self) -> bool:
        return (self.api_key or "").strip().lower().startswith("wak_")


def env_base_url() -> str:
    return (
        (settings.WAHRMS_ONBOARDING_BASE_URL or DEFAULT_BASE_URL)
        .strip()
        .rstrip("/")
    )


def env_api_key() -> str:
    return (settings.WAHRMS_ONBOARDING_API_KEY or "").strip()


def env_webhook_secret() -> str:
    return (settings.WAHRMS_ONBOARDING_WEBHOOK_SECRET or "").strip()


def effective_webhook_secret(db: Session) -> Tuple[str, str]:
    row = get_integration_row(db)
    db_secret = decrypt_secret(row.webhook_secret_encrypted) if row else None
    if db_secret:
        return db_secret, "database"
    env_secret = env_webhook_secret()
    return env_secret, ("environment" if env_secret else "none")


def load_webhook_secret(db: Session) -> str:
    return effective_webhook_secret(db)[0]


def get_integration_row(
    db: Session, create: bool = True
) -> Optional[WahrmsOnboardingIntegration]:
    row = (
        db.query(WahrmsOnboardingIntegration)
        .filter(WahrmsOnboardingIntegration.id == INTEGRATION_ROW_ID)
        .first()
    )
    if row is None and create:
        row = WahrmsOnboardingIntegration(id=INTEGRATION_ROW_ID)
        db.add(row)
        try:
            db.commit()
            db.refresh(row)
        except Exception:
            db.rollback()
            row = (
                db.query(WahrmsOnboardingIntegration)
                .filter(WahrmsOnboardingIntegration.id == INTEGRATION_ROW_ID)
                .first()
            )
    return row


def load_effective_config(db: Session) -> EffectiveConfig:
    row = get_integration_row(db)
    db_api_key = decrypt_secret(row.api_key_encrypted) if row else None
    api_key = db_api_key or env_api_key()
    base_url = (row.base_url if row and row.base_url else env_base_url()).rstrip("/")
    return EffectiveConfig(
        base_url=base_url,
        api_key=api_key,
        base_url_source="database" if row and row.base_url else "environment",
        api_key_source="database" if db_api_key else ("environment" if env_api_key() else "none"),
    )


def get_webhook_url() -> str:
    configured = (settings.WAHRMS_ONBOARDING_WEBHOOK_URL or "").strip()
    if configured:
        return configured
    origin = (settings.PUBLIC_BASE_URL or "").strip().rstrip("/")
    return f"{origin}{WEBHOOK_PATH}" if origin else WEBHOOK_PATH


def save_configuration(
    db: Session,
    *,
    base_url: Optional[str] = None,
    set_base_url: bool = False,
    api_key: Optional[str] = None,
    clear_api_key: bool = False,
    webhook_secret: Optional[str] = None,
    clear_webhook_secret: bool = False,
) -> WahrmsOnboardingIntegration:
    row = get_integration_row(db)
    if set_base_url:
        row.base_url = normalise_base_url(base_url)
    if clear_api_key:
        row.api_key_encrypted = None
        row.api_key_last4 = None
    elif api_key is not None and api_key.strip():
        value = validate_api_key(api_key)
        row.api_key_encrypted = encrypt_secret(value)
        row.api_key_last4 = value[-4:]
    if clear_webhook_secret:
        row.webhook_secret_encrypted = None
        row.webhook_secret_last4 = None
    elif webhook_secret is not None and webhook_secret.strip():
        value = webhook_secret.strip()
        row.webhook_secret_encrypted = encrypt_secret(value)
        row.webhook_secret_last4 = value[-4:]
    db.commit()
    db.refresh(row)
    return row
