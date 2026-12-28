"""Tenant-scoped configuration helpers for Meta Conversions API (CAPI).

All CAPI settings live inside the tenant's own ``IntegrationConfig`` row for
``integration_type == "META"`` under ``capi_*`` keys. Existing Meta Lead Ads
keys in the same JSON document (app secret, verify token, page id, ...) are
preserved untouched.

Secrets are never returned to callers of the admin API: the raw access token
is encrypted at rest with the existing Meta integration crypto helper and the
public view only exposes ``has_access_token`` / ``masked_access_token``.
"""

import json
import os
import re
from typing import Any, Dict, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from config import settings
from models.integration import IntegrationConfig
from services.tenant_integrations import (
    get_or_create_tenant_config,
    get_tenant_config,
    parse_config_data,
)
from .crypto import decrypt_token, encrypt_token, mask_token

CAPI_ENABLED_KEY = "capi_enabled"
CAPI_DATASET_ID_KEY = "capi_dataset_id"
CAPI_ACCESS_TOKEN_KEY = "capi_access_token"
CAPI_TEST_EVENT_CODE_KEY = "capi_test_event_code"
CAPI_LEAD_EVENT_SOURCE_KEY = "capi_lead_event_source"
CAPI_API_VERSION_KEY = "capi_api_version"
CAPI_EVENT_NAMES_KEY = "capi_event_names"

DEFAULT_LEAD_EVENT_SOURCE = "WA CRM"
DEFAULT_API_VERSION = "v26.0"

DEFAULT_NATIVE_EVENTS: Dict[str, str] = {
    "LEAD_CREATED": "Lead",
    "QUALIFIED": "QualifiedLead",
    "TRIAL": "SalesOpportunity",
    "WON": "Converted",
}

DEFAULT_CTWA_EVENTS: Dict[str, str] = {
    "LEAD_CREATED": "LeadSubmitted",
    "QUALIFIED": "QualifiedLead",
    "TRIAL": "QualifiedLead",
    "WON": "Purchase",
}

DATASET_ID_RE = re.compile(r"^\d{5,30}$")
API_VERSION_RE = re.compile(r"^v\d+\.\d+$")
TEST_EVENT_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
STAGE_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,49}$")
EVENT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _-]{1,99}$")


def effective_tenant_id(tenant_id: Optional[str]) -> str:
    return tenant_id or settings.LEGACY_TENANT_ID


def resolve_api_version() -> str:
    """Return the configured default Graph API version for CAPI.

    Deliberately does not read ``MetaConfig.get_api_version()`` because that
    helper consults the first META row in the database and is not tenant-safe.
    """
    value = (os.getenv("META_API_VERSION") or settings.META_API_VERSION or "").strip()
    return value if API_VERSION_RE.match(value) else DEFAULT_API_VERSION


def load_meta_config_data(db: Session, tenant_id: Optional[str]) -> Dict[str, Any]:
    effective = effective_tenant_id(tenant_id)
    row = get_tenant_config(
        db,
        effective,
        "META",
        allow_legacy_fallback=(effective == settings.LEGACY_TENANT_ID),
    )
    return parse_config_data(row.config_data) if row else {}


def load_meta_config_data_from_connection(connection, tenant_id: Optional[str]) -> Dict[str, Any]:
    """Raw-connection variant safe to call from SQLAlchemy mapper events."""
    effective = effective_tenant_id(tenant_id)
    try:
        row = connection.execute(
            text(
                "SELECT config_data FROM integration_configs "
                "WHERE integration_type = :integration_type "
                "AND COALESCE(tenant_id, :legacy_tenant) = :tenant_id "
                "ORDER BY id ASC LIMIT 1"
            ),
            {
                "integration_type": "META",
                "legacy_tenant": settings.LEGACY_TENANT_ID,
                "tenant_id": effective,
            },
        ).first()
    except Exception:
        return {}
    if not row:
        return {}
    return parse_config_data(row[0])


def normalize_stage_key(value: Any) -> str:
    # Normalize case/whitespace only; punctuation is rejected by STAGE_KEY_RE
    # instead of being silently rewritten into a different stage name.
    return str(value or "").strip().upper()


def is_valid_event_name(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    return bool(EVENT_NAME_RE.match(value.strip()))


def effective_event_names(raw: Any) -> Dict[str, Dict[str, str]]:
    """Merge tenant overrides over the built-in native/CTWA stage maps."""
    result = {
        "native": dict(DEFAULT_NATIVE_EVENTS),
        "ctwa": dict(DEFAULT_CTWA_EVENTS),
    }
    if not isinstance(raw, dict):
        return result
    for channel in ("native", "ctwa"):
        mapping = raw.get(channel)
        if not isinstance(mapping, dict):
            continue
        for key, value in mapping.items():
            stage = normalize_stage_key(key)
            if not stage or not STAGE_KEY_RE.match(stage):
                continue
            if not is_valid_event_name(value):
                continue
            result[channel][stage] = str(value).strip()
    return result


def normalize_event_names_update(raw: Any) -> Dict[str, Dict[str, str]]:
    """Validate and normalize a client-provided ``event_names`` update."""
    if not isinstance(raw, dict):
        raise ValueError("event_names must be an object with native and ctwa maps.")
    normalized: Dict[str, Dict[str, str]] = {}
    unknown = set(raw.keys()) - {"native", "ctwa"}
    if unknown:
        raise ValueError(
            "event_names only supports the 'native' and 'ctwa' channels."
        )
    for channel in ("native", "ctwa"):
        if channel not in raw or raw[channel] is None:
            continue
        mapping = raw[channel]
        if not isinstance(mapping, dict):
            raise ValueError(f"event_names.{channel} must be an object.")
        channel_map: Dict[str, str] = {}
        for key, value in mapping.items():
            stage = normalize_stage_key(key)
            if not stage or not STAGE_KEY_RE.match(stage):
                raise ValueError(
                    f"Invalid event stage key '{key}'. Use uppercase letters, "
                    "digits and underscores (e.g. QUALIFIED)."
                )
            if not isinstance(value, str) or not EVENT_NAME_RE.match(value.strip()):
                raise ValueError(
                    f"Invalid Meta event name for stage '{stage}'. Event names "
                    "must be 2-100 characters (letters, numbers, spaces, _ or -)."
                )
            channel_map[stage] = value.strip()
        normalized[channel] = channel_map
    return normalized


def parse_capi_config(meta_data: Dict[str, Any]) -> Dict[str, Any]:
    data = meta_data or {}
    enabled = bool(data.get(CAPI_ENABLED_KEY, False))
    dataset_id = str(data.get(CAPI_DATASET_ID_KEY) or "").strip()
    encrypted_token = str(data.get(CAPI_ACCESS_TOKEN_KEY) or "").strip()
    access_token = decrypt_token(encrypted_token) if encrypted_token else ""
    test_event_code = str(data.get(CAPI_TEST_EVENT_CODE_KEY) or "").strip()
    lead_event_source = (
        str(data.get(CAPI_LEAD_EVENT_SOURCE_KEY) or "").strip()
        or DEFAULT_LEAD_EVENT_SOURCE
    )[:100]
    api_version = str(data.get(CAPI_API_VERSION_KEY) or "").strip()
    if not API_VERSION_RE.match(api_version):
        api_version = resolve_api_version()
    return {
        "enabled": enabled,
        "dataset_id": dataset_id,
        "access_token": access_token,
        "has_access_token": bool(access_token),
        "test_event_code": test_event_code,
        "lead_event_source": lead_event_source,
        "api_version": api_version,
        "event_names": effective_event_names(data.get(CAPI_EVENT_NAMES_KEY)),
    }


def get_capi_config(db: Session, tenant_id: Optional[str]) -> Dict[str, Any]:
    return parse_capi_config(load_meta_config_data(db, tenant_id))


def mask_capi_token(token: str) -> str:
    if not token:
        return ""
    try:
        return mask_token(token)
    except Exception:
        return "••••••••"


def _stored_overrides(
    event_names: Dict[str, Dict[str, str]]
) -> Dict[str, Dict[str, str]]:
    """Store only non-default overrides so future default changes propagate."""
    overrides: Dict[str, Dict[str, str]] = {}
    defaults = {
        "native": DEFAULT_NATIVE_EVENTS,
        "ctwa": DEFAULT_CTWA_EVENTS,
    }
    for channel in ("native", "ctwa"):
        channel_overrides: Dict[str, str] = {}
        for stage, event_name in event_names.get(channel, {}).items():
            if defaults[channel].get(stage) != event_name:
                channel_overrides[stage] = event_name
        if channel_overrides:
            overrides[channel] = channel_overrides
    return overrides


def save_capi_config(
    db: Session,
    tenant_id: Optional[str],
    update: Dict[str, Any],
) -> Dict[str, Any]:
    """Merge and validate a tenant CAPI configuration update.

    Raises ``ValueError`` for invalid configuration. Commits on success.
    """
    effective = effective_tenant_id(tenant_id)
    row = get_tenant_config(
        db,
        effective,
        "META",
        allow_legacy_fallback=(effective == settings.LEGACY_TENANT_ID),
    )
    existing_data = parse_config_data(row.config_data) if row else {}
    current = parse_capi_config(existing_data)

    enabled = (
        bool(update.get("enabled"))
        if update.get("enabled") is not None
        else current["enabled"]
    )
    if update.get("dataset_id") is None:
        dataset_id = str(existing_data.get(CAPI_DATASET_ID_KEY) or "").strip()
    else:
        dataset_id = str(update.get("dataset_id") or "").strip()
    if dataset_id and not DATASET_ID_RE.match(dataset_id):
        raise ValueError(
            "Dataset/Pixel ID must be numeric (the ID from Meta Events Manager)."
        )

    encrypted_token = str(existing_data.get(CAPI_ACCESS_TOKEN_KEY) or "").strip()
    new_token = str(update.get("access_token") or "").strip()
    if update.get("clear_access_token"):
        encrypted_token = ""
    elif new_token:
        encrypted_token = encrypt_token(new_token)
    has_token = bool(encrypted_token and decrypt_token(encrypted_token))

    if update.get("test_event_code") is None:
        test_event_code = str(
            existing_data.get(CAPI_TEST_EVENT_CODE_KEY) or ""
        ).strip()
    else:
        test_event_code = str(update.get("test_event_code") or "").strip()
    if test_event_code and not TEST_EVENT_CODE_RE.match(test_event_code):
        raise ValueError(
            "Test Event Code may only contain letters, numbers, underscores "
            "and hyphens (max 64 characters)."
        )

    if update.get("lead_event_source") is None:
        lead_event_source = current["lead_event_source"]
    else:
        lead_event_source = str(update.get("lead_event_source") or "").strip()
    if not lead_event_source:
        lead_event_source = DEFAULT_LEAD_EVENT_SOURCE
    if len(lead_event_source) > 100:
        raise ValueError("CRM source name must be 100 characters or fewer.")

    if update.get("api_version") is None:
        api_version = str(existing_data.get(CAPI_API_VERSION_KEY) or "").strip()
        if not API_VERSION_RE.match(api_version):
            api_version = resolve_api_version()
    else:
        api_version = str(update.get("api_version") or "").strip()
        if not api_version:
            api_version = resolve_api_version()
        elif not API_VERSION_RE.match(api_version):
            raise ValueError("API version must look like 'v26.0'.")

    if enabled:
        if not dataset_id:
            raise ValueError(
                "Dataset/Pixel ID is required before enabling the Conversions API."
            )
        if not has_token:
            raise ValueError(
                "CAPI Access Token is required before enabling the Conversions API."
            )

    # Merge event-name overrides over the existing effective map.
    effective_names = {
        "native": dict(current["event_names"]["native"]),
        "ctwa": dict(current["event_names"]["ctwa"]),
    }
    if update.get("event_names") is not None:
        provided = normalize_event_names_update(update.get("event_names"))
        for channel in ("native", "ctwa"):
            if channel in provided:
                effective_names[channel].update(provided[channel])

    merged = dict(existing_data)
    merged[CAPI_ENABLED_KEY] = enabled
    merged[CAPI_DATASET_ID_KEY] = dataset_id
    if encrypted_token:
        merged[CAPI_ACCESS_TOKEN_KEY] = encrypted_token
    else:
        merged.pop(CAPI_ACCESS_TOKEN_KEY, None)
    merged[CAPI_TEST_EVENT_CODE_KEY] = test_event_code
    merged[CAPI_LEAD_EVENT_SOURCE_KEY] = lead_event_source
    merged[CAPI_API_VERSION_KEY] = api_version
    overrides = _stored_overrides(effective_names)
    if overrides:
        merged[CAPI_EVENT_NAMES_KEY] = overrides
    else:
        merged.pop(CAPI_EVENT_NAMES_KEY, None)

    try:
        if row is None:
            row = get_or_create_tenant_config(
                db,
                effective,
                "META",
                default_data={},
                default_status="CONNECTED" if enabled else "NOT_CONNECTED",
            )
            row.config_data = json.dumps(merged)
            if enabled and row.status in (None, "", "NOT_CONNECTED"):
                row.status = "CONNECTED"
        else:
            row.config_data = json.dumps(merged)
            if enabled and row.status in (None, "", "NOT_CONNECTED"):
                row.status = "CONNECTED"
        db.commit()
    except Exception:
        db.rollback()
        raise

    return get_capi_config(db, effective)
