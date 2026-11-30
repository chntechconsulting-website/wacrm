"""Tenant branding and custom-domain management."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import or_
from sqlalchemy.orm import Session

from database import get_db
from models.platform import COMPANY_STATUSES, PlatformCompany
from routers.superadmin.common import company_or_404
from schemas.superadmin import (
    BrandingOut,
    BrandingUpdateRequest,
    DomainCheckResponse,
)
from services.platform_branding import (
    branding_payload,
    check_domain_dns,
    update_branding,
)
from services.superadmin_audit import log_superadmin_action
from services.superadmin_auth import client_ip, get_current_superadmin

router = APIRouter(prefix="/branding", tags=["Super Admin Branding"])


@router.get("")
@router.get("/")
def list_branding(
    search: Optional[str] = Query(default=None, max_length=200),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    domain_only: bool = Query(default=False),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    query = db.query(PlatformCompany)
    if status_filter:
        normalized = status_filter.strip().upper()
        if normalized not in COMPANY_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unknown company status: {status_filter}",
            )
        query = query.filter(PlatformCompany.status == normalized)
    if domain_only:
        query = query.filter(PlatformCompany.domain.isnot(None))
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        query = query.filter(
            or_(
                PlatformCompany.name.ilike(pattern),
                PlatformCompany.domain.ilike(pattern),
                PlatformCompany.subdomain.ilike(pattern),
                PlatformCompany.tenant_id.ilike(pattern),
            )
        )
    total = query.count()
    rows = (
        query.order_by(PlatformCompany.name.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return {
        "items": [branding_payload(row) for row in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/companies/{company_id}", response_model=BrandingOut)
def get_company_branding(
    company_id: int,
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    return branding_payload(company_or_404(db, company_id))


@router.patch("/companies/{company_id}", response_model=BrandingOut)
def edit_company_branding(
    company_id: int,
    payload: BrandingUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    company = company_or_404(db, company_id)
    changes = payload.model_dump(exclude_unset=True)
    try:
        update_branding(db, company, changes)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )
    db.commit()
    db.refresh(company)
    log_superadmin_action(
        db,
        "COMPANY_BRANDING_UPDATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="COMPANY",
        target_id=company.id,
        target_tenant_id=company.tenant_id,
        details={"changed_fields": sorted(changes.keys()), "domain": company.domain},
        ip_address=client_ip(request),
    )
    return branding_payload(company)


@router.post("/companies/{company_id}/check-domain", response_model=DomainCheckResponse)
def check_company_domain(
    company_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    company = company_or_404(db, company_id)
    if not company.domain:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Set a custom domain before checking DNS.",
        )
    result = check_domain_dns(company)
    db.commit()
    db.refresh(company)
    log_superadmin_action(
        db,
        "COMPANY_DOMAIN_CHECK",
        actor_id=current.id,
        actor_username=current.username,
        target_type="COMPANY",
        target_id=company.id,
        target_tenant_id=company.tenant_id,
        details={
            "domain": company.domain,
            "status": company.domain_status,
            "verified": bool(result.get("verified")),
        },
        ip_address=client_ip(request),
    )
    return result
