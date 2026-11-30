"""Platform support tickets, messages and time-limited diagnostic access."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import or_
from sqlalchemy.orm import Session

from database import get_db
from models.platform import (
    SUPPORT_PRIORITIES,
    SUPPORT_STATUSES,
    PlatformSupportAccess,
    PlatformSupportRequest,
)
from routers.superadmin.common import (
    company_or_404,
    support_request_or_404,
)
from schemas.superadmin import (
    SupportAccessGrantRequest,
    SupportAccessRevokeRequest,
    SupportMessageCreate,
    SupportRequestCreate,
    SupportRequestListResponse,
    SupportRequestOut,
    SupportRequestUpdate,
)
from services.platform_support import (
    access_payload,
    add_message,
    create_request,
    grant_support_access,
    has_active_support_access,
    request_payload,
    revoke_support_access,
    support_metrics,
    update_request,
)
from services.platform_usage import company_usage_payload
from services.superadmin_audit import log_superadmin_action
from services.superadmin_auth import client_ip, get_current_superadmin

router = APIRouter(prefix="/support", tags=["Super Admin Support"])


@router.get("/metrics")
def get_support_metrics(
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    return support_metrics(db)


@router.get("/requests", response_model=SupportRequestListResponse)
def list_support_requests(
    company_id: Optional[int] = Query(default=None, ge=1),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    priority: Optional[str] = Query(default=None),
    search: Optional[str] = Query(default=None, max_length=200),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    query = db.query(PlatformSupportRequest)
    if company_id:
        query = query.filter(PlatformSupportRequest.company_id == company_id)
    if status_filter:
        normalized = status_filter.strip().upper()
        if normalized not in SUPPORT_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unknown support status: {status_filter}",
            )
        query = query.filter(PlatformSupportRequest.status == normalized)
    if priority:
        normalized_priority = priority.strip().upper()
        if normalized_priority not in SUPPORT_PRIORITIES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unknown support priority: {priority}",
            )
        query = query.filter(PlatformSupportRequest.priority == normalized_priority)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        query = query.filter(
            or_(
                PlatformSupportRequest.ticket_number.ilike(pattern),
                PlatformSupportRequest.subject.ilike(pattern),
                PlatformSupportRequest.description.ilike(pattern),
                PlatformSupportRequest.requester_name.ilike(pattern),
                PlatformSupportRequest.requester_email.ilike(pattern),
            )
        )
    total = query.count()
    rows = (
        query.order_by(
            PlatformSupportRequest.created_at.desc(), PlatformSupportRequest.id.desc()
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return SupportRequestListResponse(
        items=[request_payload(db, row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
        statuses=list(SUPPORT_STATUSES),
        priorities=list(SUPPORT_PRIORITIES),
    )


@router.post(
    "/requests", response_model=SupportRequestOut, status_code=status.HTTP_201_CREATED
)
def create_support_request(
    payload: SupportRequestCreate,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    company = company_or_404(db, payload.company_id)
    try:
        support_request = create_request(
            db,
            company,
            subject=payload.subject,
            description=payload.description,
            requester_name=payload.requester_name,
            requester_email=payload.requester_email,
            category=payload.category,
            priority=payload.priority,
            assigned_to=payload.assigned_to,
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )
    db.commit()
    db.refresh(support_request)
    log_superadmin_action(
        db,
        "PLATFORM_SUPPORT_REQUEST_CREATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="PLATFORM_SUPPORT_REQUEST",
        target_id=support_request.id,
        target_tenant_id=company.tenant_id,
        details={
            "ticket_number": support_request.ticket_number,
            "company_id": company.id,
            "priority": support_request.priority,
        },
        ip_address=client_ip(request),
    )
    return request_payload(db, support_request)


@router.get("/requests/{request_id}", response_model=SupportRequestOut)
def get_support_request(
    request_id: int,
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    return request_payload(db, support_request_or_404(db, request_id))


@router.patch("/requests/{request_id}", response_model=SupportRequestOut)
def edit_support_request(
    request_id: int,
    payload: SupportRequestUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    support_request = support_request_or_404(db, request_id)
    changes = payload.model_dump(exclude_unset=True)
    try:
        update_request(db, support_request, changes)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )
    db.commit()
    db.refresh(support_request)
    log_superadmin_action(
        db,
        "PLATFORM_SUPPORT_REQUEST_UPDATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="PLATFORM_SUPPORT_REQUEST",
        target_id=support_request.id,
        target_tenant_id=(
            support_request.company.tenant_id if support_request.company else None
        ),
        details={
            "ticket_number": support_request.ticket_number,
            "changed_fields": sorted(changes.keys()),
            "status": support_request.status,
        },
        ip_address=client_ip(request),
    )
    return request_payload(db, support_request)


@router.post("/requests/{request_id}/messages", response_model=SupportRequestOut)
def add_support_message(
    request_id: int,
    payload: SupportMessageCreate,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    support_request = support_request_or_404(db, request_id)
    try:
        add_message(
            db,
            support_request,
            body=payload.body,
            author_type=payload.author_type,
            author_name=payload.author_name or current.full_name or current.username,
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )
    db.commit()
    db.refresh(support_request)
    log_superadmin_action(
        db,
        "PLATFORM_SUPPORT_MESSAGE_CREATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="PLATFORM_SUPPORT_REQUEST",
        target_id=support_request.id,
        details={"ticket_number": support_request.ticket_number},
        ip_address=client_ip(request),
    )
    return request_payload(db, support_request)


def _grant_access(
    db: Session,
    *,
    company,
    payload: SupportAccessGrantRequest,
    support_request: Optional[PlatformSupportRequest],
    current,
    request: Request,
) -> PlatformSupportAccess:
    try:
        access = grant_support_access(
            db,
            company,
            superadmin_id=current.id,
            reason=payload.reason,
            hours=payload.hours,
            scope=payload.scope,
            request=support_request,
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )
    db.commit()
    db.refresh(access)
    log_superadmin_action(
        db,
        "PLATFORM_SUPPORT_ACCESS_GRANT",
        actor_id=current.id,
        actor_username=current.username,
        target_type="COMPANY",
        target_id=company.id,
        target_tenant_id=company.tenant_id,
        details={
            "access_id": access.id,
            "request_id": access.request_id,
            "reason": access.reason,
            "scope": access.scope,
            "expires_at": access.expires_at,
        },
        ip_address=client_ip(request),
    )
    return access


@router.post("/requests/{request_id}/access")
def grant_request_access(
    request_id: int,
    payload: SupportAccessGrantRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    support_request = support_request_or_404(db, request_id)
    company = company_or_404(db, support_request.company_id)
    access = _grant_access(
        db,
        company=company,
        payload=payload,
        support_request=support_request,
        current=current,
        request=request,
    )
    return access_payload(access)


@router.post("/companies/{company_id}/access")
def grant_company_access(
    company_id: int,
    payload: SupportAccessGrantRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    company = company_or_404(db, company_id)
    support_request = None
    if payload.request_id:
        support_request = support_request_or_404(db, payload.request_id)
        if support_request.company_id != company.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The support request does not belong to this company.",
            )
    access = _grant_access(
        db,
        company=company,
        payload=payload,
        support_request=support_request,
        current=current,
        request=request,
    )
    return access_payload(access)


@router.get("/access")
def list_support_access(
    company_id: Optional[int] = Query(default=None, ge=1),
    active_only: bool = Query(default=False),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    query = db.query(PlatformSupportAccess)
    if company_id:
        query = query.filter(PlatformSupportAccess.company_id == company_id)
    if active_only:
        from datetime import datetime

        now = datetime.utcnow()
        query = query.filter(
            PlatformSupportAccess.revoked_at.is_(None),
            PlatformSupportAccess.expires_at > now,
        )
    total = query.count()
    rows = (
        query.order_by(PlatformSupportAccess.granted_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return {
        "items": [access_payload(row) for row in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.post("/access/{access_id}/revoke")
def revoke_platform_support_access(
    access_id: int,
    payload: SupportAccessRevokeRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    access = (
        db.query(PlatformSupportAccess)
        .filter(PlatformSupportAccess.id == access_id)
        .first()
    )
    if access is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Support access grant not found.",
        )
    revoke_support_access(db, access, reason=payload.reason)
    db.commit()
    db.refresh(access)
    log_superadmin_action(
        db,
        "PLATFORM_SUPPORT_ACCESS_REVOKE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="COMPANY",
        target_id=access.company_id,
        target_tenant_id=(
            access.company.tenant_id if access.company else None
        ),
        details={
            "access_id": access.id,
            "reason": payload.reason,
            "revoked_at": access.revoked_at,
        },
        ip_address=client_ip(request),
    )
    return access_payload(access)


@router.get("/companies/{company_id}/diagnostics")
def get_company_diagnostics(
    company_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    company = company_or_404(db, company_id)
    if not has_active_support_access(
        db, superadmin_id=current.id, company_id=company.id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "An active, time-limited support access grant is required for "
                "company diagnostics."
            ),
        )
    usage = company_usage_payload(db, company)
    log_superadmin_action(
        db,
        "PLATFORM_SUPPORT_DIAGNOSTICS_READ",
        actor_id=current.id,
        actor_username=current.username,
        target_type="COMPANY",
        target_id=company.id,
        target_tenant_id=company.tenant_id,
        details={"company_id": company.id},
        ip_address=client_ip(request),
    )
    return {
        "company_id": company.id,
        "tenant_id": company.tenant_id,
        "company_name": company.name,
        "status": company.status,
        "usage": usage,
    }
