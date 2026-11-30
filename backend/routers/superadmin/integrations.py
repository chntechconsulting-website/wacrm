"""Per-tenant integration credential management for the Super Admin console.

Credentials live on the tenant-owned ``integration_configs`` table. The API
never returns a full secret: every secret-shaped field is masked, and sending a
masked value back leaves the stored secret unchanged. A non-legacy tenant can
never read or inherit the legacy CHN configuration.
"""

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from database import get_db
from routers.superadmin.common import company_or_404
from schemas.superadmin import (
    IntegrationConfigUpdateRequest,
    PlatformIntegrationListResponse,
    PlatformIntegrationOut,
)
from services.superadmin_audit import log_superadmin_action
from services.superadmin_auth import client_ip, get_current_superadmin
from services.tenant_integrations import (
    SUPPORTED_INTEGRATION_TYPES,
    get_tenant_config,
    list_tenant_integrations,
    mask_config_data,
    parse_config_data,
    upsert_tenant_config,
)

router = APIRouter(prefix="/integrations", tags=["Super Admin Integrations"])

INTEGRATION_STATUSES = (
    "NOT_CONNECTED",
    "CONNECTED",
    "ERROR",
    "DISCONNECTED",
    "TESTING",
)

REQUIRED_FIELDS: Dict[str, tuple] = {
    "META": ("app_id", "app_secret", "access_token", "verify_token"),
    "WHATSAPP": ("phone_number_id", "access_token", "verify_token"),
    "IVR": ("api_key", "api_secret"),
    "WEBSITE": ("api_key",),
}


def _normalize_type(value: str) -> str:
    normalized = str(value or "").strip().upper()
    if normalized not in SUPPORTED_INTEGRATION_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Unknown integration type '{value}'. "
                f"Allowed: {', '.join(SUPPORTED_INTEGRATION_TYPES)}."
            ),
        )
    return normalized


def _normalize_status(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    normalized = str(value).strip().upper()
    if normalized not in INTEGRATION_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Unknown integration status '{value}'. "
                f"Allowed: {', '.join(INTEGRATION_STATUSES)}."
            ),
        )
    return normalized


def _missing_fields(integration_type: str, data: Dict[str, Any]) -> list:
    return [
        field
        for field in REQUIRED_FIELDS.get(integration_type, ())
        if not str(data.get(field) or "").strip()
    ]


def _merge_masked(
    existing: Dict[str, Any], incoming: Dict[str, Any]
) -> Dict[str, Any]:
    """Keep a stored secret when the browser sends back its masked value."""
    merged = dict(existing)
    for key, value in (incoming or {}).items():
        if isinstance(value, str) and "\u2022" in value:
            continue
        merged[key] = value
    return merged


@router.get(
    "/companies/{company_id}",
    response_model=PlatformIntegrationListResponse,
)
def list_company_integrations(
    company_id: int,
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    company = company_or_404(db, company_id)
    items = list_tenant_integrations(db, company.tenant_id)
    return PlatformIntegrationListResponse(
        company_id=company.id,
        tenant_id=company.tenant_id,
        company_name=company.name,
        items=[PlatformIntegrationOut(**item) for item in items],
        total=len(items),
    )


@router.get(
    "/companies/{company_id}/{integration_type}",
    response_model=PlatformIntegrationOut,
)
def get_company_integration(
    company_id: int,
    integration_type: str,
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    company = company_or_404(db, company_id)
    normalized = _normalize_type(integration_type)
    for item in list_tenant_integrations(db, company.tenant_id):
        if item["integration_type"] == normalized:
            return PlatformIntegrationOut(**item)
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Integration configuration not found.",
    )


@router.patch(
    "/companies/{company_id}/{integration_type}",
    response_model=PlatformIntegrationOut,
)
def update_company_integration(
    company_id: int,
    integration_type: str,
    payload: IntegrationConfigUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    company = company_or_404(db, company_id)
    normalized = _normalize_type(integration_type)
    normalized_status = _normalize_status(payload.status)

    existing_row = get_tenant_config(db, company.tenant_id, normalized)
    existing_data = (
        parse_config_data(existing_row.config_data) if existing_row else {}
    )
    if payload.config_data is not None:
        merged = _merge_masked(existing_data, payload.config_data)
    else:
        merged = existing_data

    missing = _missing_fields(normalized, merged)
    if normalized_status == "CONNECTED" and missing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Cannot mark this integration CONNECTED; missing required "
                f"fields: {', '.join(missing)}."
            ),
        )

    row = upsert_tenant_config(
        db,
        company.tenant_id,
        normalized,
        merged,
        status_value=normalized_status or (existing_row.status if existing_row else None),
    )
    db.commit()
    db.refresh(row)

    log_superadmin_action(
        db,
        "TENANT_INTEGRATION_UPDATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="COMPANY",
        target_id=company.id,
        target_tenant_id=company.tenant_id,
        details={
            "integration_type": normalized,
            "status": row.status,
            "changed_fields": (
                sorted(payload.config_data.keys())
                if payload.config_data is not None
                else []
            ),
        },
        ip_address=client_ip(request),
    )
    return PlatformIntegrationOut(
        integration_type=normalized,
        status=row.status,
        configured=row.status == "CONNECTED",
        last_tested_at=row.last_tested_at,
        masked_config=mask_config_data(parse_config_data(row.config_data)),
        updated_at=row.updated_at,
    )


@router.post("/companies/{company_id}/{integration_type}/test")
def test_company_integration(
    company_id: int,
    integration_type: str,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    """Check that the tenant's own credentials are complete.

    This is a configuration check, not a provider API call: no credential is
    sent anywhere from this endpoint.
    """
    company = company_or_404(db, company_id)
    normalized = _normalize_type(integration_type)
    row = get_tenant_config(db, company.tenant_id, normalized)
    data = parse_config_data(row.config_data) if row else {}
    missing = _missing_fields(normalized, data)
    configured = not missing
    if row is not None:
        row.status = "CONNECTED" if configured else "NOT_CONNECTED"
        db.commit()
        db.refresh(row)

    log_superadmin_action(
        db,
        "TENANT_INTEGRATION_CHECK",
        actor_id=current.id,
        actor_username=current.username,
        target_type="COMPANY",
        target_id=company.id,
        target_tenant_id=company.tenant_id,
        details={
            "integration_type": normalized,
            "configured": configured,
            "missing_fields": missing,
        },
        ip_address=client_ip(request),
    )
    return {
        "company_id": company.id,
        "tenant_id": company.tenant_id,
        "integration_type": normalized,
        "mode": "configuration_check",
        "configured": configured,
        "missing_fields": missing,
        "status": row.status if row is not None else "NOT_CONNECTED",
    }
