"""Real per-tenant usage monitoring for the Super Admin console."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_
from sqlalchemy.orm import Session

from database import get_db
from models.platform import COMPANY_STATUSES, PlatformCompany
from routers.superadmin.common import company_or_404
from services.platform_usage import (
    company_usage_payload,
    storage_usage,
    usage_overview,
)
from services.superadmin_auth import get_current_superadmin

router = APIRouter(prefix="/usage", tags=["Super Admin Usage"])


@router.get("")
@router.get("/")
def list_usage(
    search: Optional[str] = Query(default=None, max_length=200),
    status_filter: Optional[str] = Query(default=None, alias="status"),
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
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        query = query.filter(
            or_(
                PlatformCompany.name.ilike(pattern),
                PlatformCompany.slug.ilike(pattern),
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
    overview = usage_overview(db, rows)
    return {
        **overview,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/companies/{company_id}")
def get_company_usage(
    company_id: int,
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    company = company_or_404(db, company_id)
    return company_usage_payload(db, company)


@router.get("/companies/{company_id}/storage")
def get_company_storage(
    company_id: int,
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    company = company_or_404(db, company_id)
    return {
        "company_id": company.id,
        "tenant_id": company.tenant_id,
        "company_name": company.name,
        **storage_usage(db, company.tenant_id),
    }
