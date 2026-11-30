"""Tenant-owned integration credentials and public-webhook tenant resolution.

Phase 6 moves provider credentials onto the existing tenant-owned
``integration_configs`` table. No platform credentials table is introduced.

The legacy CHN tenant keeps working with rows whose ``tenant_id`` is NULL or
``tnt_chn``. Any other tenant only ever receives its own row; a missing row is
reported as not configured instead of falling back to CHN credentials.
"""

import json
import logging
import re
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from config import settings
from models.integration import IntegrationConfig
from models.meta_page import MetaPage
from models.platform import PlatformCompany
from models.whatsapp_coexistence import WhatsAppCoexistenceConnection
from services.tenant_context import tenant_of

logger = logging.getLogger("wacrm.platform.tenant_integrations")

SUPPORTED_INTEGRATION_TYPES = ("META", "WHATSAPP", "IVR", "WEBSITE")
MASKED_SECRET_MARKERS = ("secret", "token", "key", "password")


def _effective_tenant(tenant_id: Optional[str]) -> str:
    return tenant_id or settings.LEGACY_TENANT_ID


def parse_config_data(raw: Any) -> Dict[str, Any]:
    if not raw:
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def mask_secret(value: Any) -> str:
    text = str(value or "")
    if not text:
        return ""
    if len(text) <= 6:
        return "••••••••••••"
    return f"{text[:2]}••••••••••••{text[-2:]}"


def mask_config_data(data: Dict[str, Any]) -> Dict[str, Any]:
    masked: Dict[str, Any] = {}
    for key, value in (data or {}).items():
        if any(marker in str(key).lower() for marker in MASKED_SECRET_MARKERS):
            masked[key] = mask_secret(value)
        else:
            masked[key] = value
    return masked


def get_tenant_config(
    db: Session,
    tenant_id: Optional[str],
    integration_type: str,
    *,
    allow_legacy_fallback: bool = True,
) -> Optional[IntegrationConfig]:
    """Return only the named tenant's configuration row."""
    effective = _effective_tenant(tenant_id)
    normalized_type = str(integration_type or "").strip().upper()
    if not normalized_type:
        return None
    row = (
        db.query(IntegrationConfig)
        .filter(
            IntegrationConfig.integration_type == normalized_type,
            func.coalesce(
                IntegrationConfig.tenant_id, settings.LEGACY_TENANT_ID
            )
            == effective,
        )
        .first()
    )
    if row is not None:
        return row
    if effective == settings.LEGACY_TENANT_ID and allow_legacy_fallback:
        # A pre-Phase-2 CHN row can still be NULL. The coalesce above already
        # treats NULL as CHN, so this branch exists only for older databases
        # whose column was added after the row was created.
        return (
            db.query(IntegrationConfig)
            .filter(
                IntegrationConfig.integration_type == normalized_type,
                IntegrationConfig.tenant_id.is_(None),
            )
            .first()
        )
    return None


def get_or_create_tenant_config(
    db: Session,
    tenant_id: Optional[str],
    integration_type: str,
    *,
    default_data: Optional[Dict[str, Any]] = None,
    default_status: str = "NOT_CONNECTED",
) -> IntegrationConfig:
    effective = _effective_tenant(tenant_id)
    normalized_type = str(integration_type or "").strip().upper()
    row = get_tenant_config(db, effective, normalized_type)
    if row is not None:
        return row
    row = IntegrationConfig(
        tenant_id=effective,
        integration_type=normalized_type,
        status=default_status,
        config_data=json.dumps(default_data or {}),
    )
    db.add(row)
    db.flush()
    return row


def upsert_tenant_config(
    db: Session,
    tenant_id: Optional[str],
    integration_type: str,
    config_data: Dict[str, Any],
    *,
    status_value: Optional[str] = None,
) -> IntegrationConfig:
    row = get_or_create_tenant_config(db, tenant_id, integration_type)
    row.config_data = json.dumps(config_data or {})
    if status_value is not None:
        row.status = str(status_value).strip().upper()[:30]
    db.flush()
    return row


def list_tenant_integrations(
    db: Session, tenant_id: Optional[str]
) -> List[Dict[str, Any]]:
    effective = _effective_tenant(tenant_id)
    rows = {
        row.integration_type: row
        for row in db.query(IntegrationConfig)
        .filter(
            func.coalesce(
                IntegrationConfig.tenant_id, settings.LEGACY_TENANT_ID
            )
            == effective
        )
        .all()
    }
    result: List[Dict[str, Any]] = []
    for integration_type in SUPPORTED_INTEGRATION_TYPES:
        row = rows.get(integration_type)
        data = parse_config_data(row.config_data) if row else {}
        result.append(
            {
                "integration_type": integration_type,
                "status": row.status if row else "NOT_CONNECTED",
                "configured": bool(row and row.status == "CONNECTED"),
                "last_tested_at": row.last_tested_at if row else None,
                "masked_config": mask_config_data(data),
                "updated_at": row.updated_at if row else None,
            }
        )
    return result


def _tenant_for_config_row(row: IntegrationConfig) -> str:
    return tenant_of(row)


def _config_rows(
    db: Session, integration_type: str
) -> Iterable[IntegrationConfig]:
    return (
        db.query(IntegrationConfig)
        .filter(IntegrationConfig.integration_type == integration_type)
        .all()
    )


def resolve_tenant_by_meta_page(
    db: Session, page_id: Optional[str]
) -> Optional[str]:
    clean = str(page_id or "").strip()
    if not clean:
        return None
    page = (
        db.query(MetaPage)
        .filter(MetaPage.page_id == clean)
        .first()
    )
    if page is not None:
        return tenant_of(page)
    for row in _config_rows(db, "META"):
        data = parse_config_data(row.config_data)
        if str(data.get("page_id") or "").strip() == clean:
            return _tenant_for_config_row(row)
    return None


def resolve_tenant_by_whatsapp_phone(
    db: Session, phone_number_id: Optional[str]
) -> Optional[str]:
    clean = str(phone_number_id or "").strip()
    if not clean:
        return None
    connection = (
        db.query(WhatsAppCoexistenceConnection)
        .filter(WhatsAppCoexistenceConnection.phone_number_id == clean)
        .first()
    )
    if connection is not None:
        return tenant_of(connection)
    for row in _config_rows(db, "WHATSAPP"):
        data = parse_config_data(row.config_data)
        if str(data.get("phone_number_id") or "").strip() == clean:
            return _tenant_for_config_row(row)
    return None


def _normalize_digits(value: Any) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def _candidate_numbers(values: Iterable[Any]) -> List[str]:
    found: List[str] = []
    for value in values:
        if value is None:
            continue
        if isinstance(value, (list, tuple, set)):
            for item in value:
                found.extend(_candidate_numbers([item]))
            continue
        if isinstance(value, dict):
            for item in value.values():
                found.extend(_candidate_numbers([item]))
            continue
        text = str(value).strip()
        if not text:
            continue
        found.extend(
            part.strip()
            for part in re.split(r"[,;|]", text)
            if part.strip()
        )
    return found


def resolve_tenant_by_ivr_number(
    db: Session, payload: Optional[Dict[str, Any]]
) -> Optional[str]:
    payload = payload or {}
    payload_numbers = {
        _normalize_digits(value)
        for value in _candidate_numbers(
            [
                payload.get("did"),
                payload.get("to"),
                payload.get("called"),
                payload.get("called_number"),
                payload.get("dialed_number"),
                payload.get("virtual_number"),
                payload.get("phone_number"),
                payload.get("caller_id"),
                payload.get("customer_no_with_prefix"),
                payload.get("customer_number_with_prefix"),
            ]
        )
        if _normalize_digits(value)
    }
    if not payload_numbers:
        return None
    for row in _config_rows(db, "IVR"):
        data = parse_config_data(row.config_data)
        config_numbers = {
            _normalize_digits(value)
            for value in _candidate_numbers(
                [
                    data.get("phone_number"),
                    data.get("caller_id"),
                    data.get("did_numbers"),
                    data.get("did"),
                    data.get("virtual_number"),
                ]
            )
            if _normalize_digits(value)
        }
        if payload_numbers & config_numbers:
            return _tenant_for_config_row(row)
    return None


def resolve_tenant_by_website_key(
    db: Session, api_key: Optional[str]
) -> Optional[str]:
    clean = str(api_key or "").strip()
    if not clean:
        return None
    for row in _config_rows(db, "WEBSITE"):
        data = parse_config_data(row.config_data)
        expected = str(data.get("api_key") or "").strip()
        if expected and expected == clean:
            return _tenant_for_config_row(row)
    return None


def resolve_tenant_for_webhook(
    db: Session,
    integration_type: str,
    payload: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    normalized = str(integration_type or "").strip().upper()
    payload = payload or {}
    if normalized == "META":
        return resolve_tenant_by_meta_page(db, payload.get("page_id"))
    if normalized == "WHATSAPP":
        return resolve_tenant_by_whatsapp_phone(
            db, payload.get("phone_number_id")
        )
    if normalized == "IVR":
        return resolve_tenant_by_ivr_number(db, payload)
    if normalized == "WEBSITE":
        return resolve_tenant_by_website_key(db, payload.get("api_key"))
    return None


def tenant_company(db: Session, tenant_id: str) -> Optional[PlatformCompany]:
    return (
        db.query(PlatformCompany)
        .filter(PlatformCompany.tenant_id == tenant_id)
        .first()
    )
