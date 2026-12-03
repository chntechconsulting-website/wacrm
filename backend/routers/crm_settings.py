"""CRM organisation preferences.

Only non-secret, tenant-wide display settings live here. Provider credentials
remain in the Integration Hub so this endpoint can never become a second,
weaker secret store. Every key is declared in code and unknown keys are
ignored, which keeps a typo from creating an unused row.
"""

import json
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from config import settings
from database import get_db
from models.audit_log import AuditLog
from models.crm_setting import CrmSetting
from models.user import User
from services.auth import get_current_user, require_roles
from services.tenant_context import get_session_tenant

router = APIRouter(prefix="/crm-settings", tags=["CRM Settings"])

GENERAL_KEYS = (
    "company_name",
    "currency",
    "timezone",
    "date_format",
    "email_sender",
)

GENERAL_DEFAULTS: Dict[str, Any] = {
    "company_name": "WaCRM Solutions Ltd",
    "currency": "INR",
    "timezone": "Asia/Kolkata",
    "date_format": "DD/MM/YYYY",
    "email_sender": "support@wacrm.com",
}

ALLOWED_CURRENCIES = {"INR", "USD", "EUR"}
ALLOWED_DATE_FORMATS = {"DD/MM/YYYY", "MM/DD/YYYY", "YYYY-MM-DD"}


class GeneralSettingsPayload(BaseModel):
    company_name: str = Field(default=GENERAL_DEFAULTS["company_name"], max_length=200)
    currency: str = Field(default=GENERAL_DEFAULTS["currency"], max_length=10)
    timezone: str = Field(default=GENERAL_DEFAULTS["timezone"], max_length=64)
    date_format: str = Field(default=GENERAL_DEFAULTS["date_format"], max_length=20)
    email_sender: str = Field(default=GENERAL_DEFAULTS["email_sender"], max_length=254)


def _tenant_scope_filter(db: Session, tenant: str):
    # Legacy NULL rows belong to the CHN tenant only. Any other tenant must
    # never see them, otherwise pre-migration rows leak across companies.
    if tenant == settings.LEGACY_TENANT_ID:
        return or_(
            CrmSetting.tenant_id == tenant,
            CrmSetting.tenant_id.is_(None),
        )
    return CrmSetting.tenant_id == tenant


def _decode(raw, fallback):
    if raw in (None, ""):
        return fallback
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return raw


def _general_payload(db: Session) -> Dict[str, Any]:
    tenant = get_session_tenant(db) or settings.LEGACY_TENANT_ID
    rows = (
        db.query(CrmSetting)
        .filter(CrmSetting.key.in_(GENERAL_KEYS), _tenant_scope_filter(db, tenant))
        .order_by(CrmSetting.tenant_id.is_(None))
        .all()
    )
    values = dict(GENERAL_DEFAULTS)
    # Legacy NULL rows first, tenant-owned rows last: a tenant-specific value
    # must always win over a pre-migration default.
    for row in sorted(rows, key=lambda row: row.tenant_id is not None):
        values[row.key] = _decode(row.value_json, GENERAL_DEFAULTS.get(row.key, ""))
    return values


def _validate(payload: GeneralSettingsPayload) -> GeneralSettingsPayload:
    company = payload.company_name.strip()
    if not company:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Organization / company title is required.",
        )

    currency = payload.currency.strip().upper()
    if currency not in ALLOWED_CURRENCIES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Currency must be one of INR, USD or EUR.",
        )

    timezone = payload.timezone.strip()
    if not timezone:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="System timezone is required.",
        )

    date_format = payload.date_format.strip()
    if date_format not in ALLOWED_DATE_FORMATS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported date format.",
        )

    email_sender = payload.email_sender.strip()
    if email_sender and ("@" not in email_sender or email_sender.startswith("@")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Default email sender must be a valid email address.",
        )

    return GeneralSettingsPayload(
        company_name=company,
        currency=currency,
        timezone=timezone,
        date_format=date_format,
        email_sender=email_sender,
    )


@router.get("/general")
def get_general_settings(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return _general_payload(db)


@router.put("/general")
def update_general_settings(
    payload: GeneralSettingsPayload,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN"])),
):
    validated = _validate(payload)
    tenant = get_session_tenant(db) or settings.LEGACY_TENANT_ID
    values = validated.model_dump()

    existing_rows = (
        db.query(CrmSetting)
        .filter(CrmSetting.key.in_(GENERAL_KEYS), _tenant_scope_filter(db, tenant))
        .all()
    )
    existing_by_key = {}
    for row in existing_rows:
        current = existing_by_key.get(row.key)
        # Prefer a tenant-owned row over a legacy NULL row.
        if current is None or (current.tenant_id is None and row.tenant_id is not None):
            existing_by_key[row.key] = row

    changed = []
    for key, value in values.items():
        row = existing_by_key.get(key)
        if row is None:
            row = CrmSetting(
                key=key,
                value_json=json.dumps(value),
                updated_by_id=current_user.id,
                tenant_id=tenant,
            )
            db.add(row)
            changed.append(key)
            continue

        previous = _decode(row.value_json, GENERAL_DEFAULTS.get(key))
        if previous != value:
            row.value_json = json.dumps(value)
            row.updated_by_id = current_user.id
            changed.append(key)

    if changed:
        db.add(
            AuditLog(
                user_id=current_user.id,
                username=current_user.username,
                action="CRM_SETTINGS_UPDATED",
                entity_type="CRM_SETTING",
                entity_id="general",
                details="Updated organisation preferences: " + ", ".join(sorted(changed)),
            )
        )
        db.commit()

    return _general_payload(db)
