"""Super Admin module catalogue and company entitlement endpoints (Phase 4)."""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from database import get_db
from models.platform import PlatformCompany
from schemas.superadmin import (
    CompanyModuleToggleRequest,
    CompanyModulesResponse,
    CompanyModulesUpdateRequest,
    ModuleCatalogResponse,
)
from services.platform_onboarding import (
    delete_company_module_override,
    replace_company_module_overrides,
    set_company_module_override,
)
from services.platform_presenters import (
    company_modules_payload,
    module_catalog_payload,
)
from services.superadmin_audit import log_superadmin_action
from services.superadmin_auth import client_ip, get_current_superadmin

router = APIRouter(tags=["Super Admin Modules"])


def _company_or_404(db: Session, company_id: int) -> PlatformCompany:
    company = (
        db.query(PlatformCompany)
        .filter(PlatformCompany.id == company_id)
        .first()
    )
    if company is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Company not found."
        )
    return company


@router.get("/modules", response_model=ModuleCatalogResponse)
def list_modules(
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    return module_catalog_payload(db)


@router.get(
    "/companies/{company_id}/modules", response_model=CompanyModulesResponse
)
def get_company_modules(
    company_id: int,
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    company = _company_or_404(db, company_id)
    return company_modules_payload(db, company)


@router.put(
    "/companies/{company_id}/modules", response_model=CompanyModulesResponse
)
def update_company_modules(
    company_id: int,
    payload: CompanyModulesUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    company = _company_or_404(db, company_id)
    try:
        replace_company_module_overrides(
            db,
            company,
            [(item.module_key, item.is_enabled) for item in payload.modules],
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )
    db.commit()

    log_superadmin_action(
        db,
        "COMPANY_MODULES_UPDATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="COMPANY",
        target_id=company.id,
        target_tenant_id=company.tenant_id,
        details={
            "modules": {
                item.module_key.strip().lower(): item.is_enabled
                for item in payload.modules
            }
        },
        ip_address=client_ip(request),
    )
    return company_modules_payload(db, company)


@router.patch(
    "/companies/{company_id}/modules/{module_key}",
    response_model=CompanyModulesResponse,
)
def toggle_company_module(
    company_id: int,
    module_key: str,
    payload: CompanyModuleToggleRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    company = _company_or_404(db, company_id)
    key = module_key.strip().lower()
    try:
        set_company_module_override(db, company, key, payload.is_enabled)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )
    db.commit()

    log_superadmin_action(
        db,
        "COMPANY_MODULE_TOGGLE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="COMPANY",
        target_id=company.id,
        target_tenant_id=company.tenant_id,
        details={"module_key": key, "is_enabled": payload.is_enabled},
        ip_address=client_ip(request),
    )
    return company_modules_payload(db, company)


@router.delete(
    "/companies/{company_id}/modules/{module_key}",
    response_model=CompanyModulesResponse,
)
def reset_company_module(
    company_id: int,
    module_key: str,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    """Remove one explicit override so the company inherits its plan again."""
    company = _company_or_404(db, company_id)
    key = module_key.strip().lower()
    removed = delete_company_module_override(db, company, key)
    if not removed:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No override exists for module '{key}'.",
        )
    db.commit()

    log_superadmin_action(
        db,
        "COMPANY_MODULE_RESET",
        actor_id=current.id,
        actor_username=current.username,
        target_type="COMPANY",
        target_id=company.id,
        target_tenant_id=company.tenant_id,
        details={"module_key": key},
        ip_address=client_ip(request),
    )
    return company_modules_payload(db, company)
