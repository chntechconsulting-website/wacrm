"""Company registry, CRUD and onboarding endpoints.

Phase 1 exposed a read-only registry. Phase 4 adds company creation, profile and
status updates, soft deactivation, subscription assignment and the first company
Admin login. No CRM row is deleted: deactivation keeps every record and simply
blocks CRM access until the company is reactivated.
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from database import get_db
from models.platform import (
    COMPANY_STATUS_ACTIVE,
    COMPANY_STATUS_DEACTIVATED,
    COMPANY_STATUS_TRIAL,
    COMPANY_STATUSES,
    PLAN_STATUS_ACTIVE,
    PLAN_STATUS_ARCHIVED,
    PlatformCompany,
    PlatformPlan,
    PlatformSubscription,
)
from schemas.superadmin import (
    CompanyAdminOut,
    CompanyCreateRequest,
    CompanyListResponse,
    CompanyOnboardingResponse,
    CompanyOut,
    CompanyStatusUpdateRequest,
    CompanyUpdateRequest,
)
from services.platform_onboarding import (
    create_initial_admin,
    create_subscription_record,
    generate_tenant_id,
    replace_company_module_overrides,
    unique_slug,
    validate_company_status,
)
from services.platform_presenters import (
    company_modules_payload,
    company_payload,
    subscription_payload,
)
from services.superadmin_audit import log_superadmin_action
from services.superadmin_auth import client_ip, get_current_superadmin
from services.tenant_entitlements import (
    CURRENT_SUBSCRIPTION_STATUSES,
    get_current_subscription,
    invalidate_entitlement_cache,
)

router = APIRouter(prefix="/companies", tags=["Super Admin Companies"])


def _company_or_404(db: Session, company_id: int) -> PlatformCompany:
    row = (
        db.query(PlatformCompany)
        .filter(PlatformCompany.id == company_id)
        .first()
    )
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Company not found."
        )
    return row


def _ensure_domain_available(
    db: Session,
    domain: Optional[str],
    subdomain: Optional[str],
    exclude_id: Optional[int] = None,
) -> None:
    for field_name, value in (("domain", domain), ("subdomain", subdomain)):
        clean = (value or "").strip()
        if not clean:
            continue
        query = db.query(PlatformCompany).filter(
            func.lower(getattr(PlatformCompany, field_name)) == clean.lower()
        )
        if exclude_id is not None:
            query = query.filter(PlatformCompany.id != exclude_id)
        if query.first() is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"{field_name.title()} '{clean}' is already assigned.",
            )


@router.get("", response_model=CompanyListResponse)
@router.get("/", response_model=CompanyListResponse)
def list_companies(
    search: Optional[str] = Query(default=None, max_length=200),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    plan_id: Optional[int] = Query(default=None, ge=1),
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

    if plan_id:
        current_company_ids = (
            select(PlatformSubscription.company_id)
            .where(
                PlatformSubscription.plan_id == plan_id,
                PlatformSubscription.status.in_(CURRENT_SUBSCRIPTION_STATUSES),
            )
            .scalar_subquery()
        )
        query = query.filter(PlatformCompany.id.in_(current_company_ids))

    if search and search.strip():
        pattern = f"%{search.strip()}%"
        query = query.filter(
            or_(
                PlatformCompany.name.ilike(pattern),
                PlatformCompany.legal_name.ilike(pattern),
                PlatformCompany.slug.ilike(pattern),
                PlatformCompany.tenant_id.ilike(pattern),
                PlatformCompany.email.ilike(pattern),
                PlatformCompany.domain.ilike(pattern),
                PlatformCompany.subdomain.ilike(pattern),
            )
        )

    total = query.count()
    rows = (
        query.order_by(PlatformCompany.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return CompanyListResponse(
        items=[company_payload(db, row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
        statuses=list(COMPANY_STATUSES),
    )


@router.get("/summary")
def company_summary(
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    rows = (
        db.query(PlatformCompany.status, func.count(PlatformCompany.id))
        .group_by(PlatformCompany.status)
        .all()
    )
    by_status = {str(status): int(count) for status, count in rows}
    return {
        "total": sum(by_status.values()),
        "by_status": by_status,
    }


@router.post(
    "", response_model=CompanyOnboardingResponse, status_code=status.HTTP_201_CREATED
)
@router.post(
    "/", response_model=CompanyOnboardingResponse, status_code=status.HTTP_201_CREATED
)
def create_company(
    payload: CompanyCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    try:
        requested_status = validate_company_status(payload.status)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )

    plan = None
    if payload.plan_id:
        plan = (
            db.query(PlatformPlan)
            .filter(PlatformPlan.id == payload.plan_id)
            .first()
        )
        if plan is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Plan not found."
            )
        if plan.status != PLAN_STATUS_ACTIVE:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Only active plans can be assigned during onboarding.",
            )

    _ensure_domain_available(db, payload.domain, payload.subdomain)

    if requested_status is None:
        has_trial = bool(plan and plan.trial_days and plan.trial_days > 0)
        company_status = COMPANY_STATUS_TRIAL if has_trial else COMPANY_STATUS_ACTIVE
    else:
        company_status = requested_status

    company = PlatformCompany(
        tenant_id=generate_tenant_id(db),
        name=payload.name.strip(),
        legal_name=payload.legal_name,
        slug=unique_slug(db, payload.name, payload.slug),
        logo_url=payload.logo_url,
        email=payload.email,
        contact_person=payload.contact_person,
        contact_number=payload.contact_number,
        address=payload.address,
        city=payload.city,
        state=payload.state,
        country=payload.country or "India",
        gstin=payload.gstin,
        website=payload.website,
        domain=payload.domain,
        subdomain=payload.subdomain,
        timezone=payload.timezone or "Asia/Kolkata",
        currency=(payload.currency or "INR").strip().upper()[:10],
        date_format=payload.date_format or "DD/MM/YYYY",
        status=company_status,
        is_active=company_status in (COMPANY_STATUS_TRIAL, COMPANY_STATUS_ACTIVE),
    )
    db.add(company)
    db.flush()

    subscription = None
    if plan is not None:
        subscription = create_subscription_record(db, company, plan)
        if requested_status is not None:
            company.status = requested_status
            company.is_active = requested_status in (
                COMPANY_STATUS_TRIAL,
                COMPANY_STATUS_ACTIVE,
            )

    if payload.module_overrides is not None:
        try:
            replace_company_module_overrides(
                db,
                company,
                [
                    (item.module_key, item.is_enabled)
                    for item in payload.module_overrides
                ],
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            )

    admin_out = None
    if payload.admin is not None:
        user, employee, generated_password = create_initial_admin(
            db,
            company,
            name=payload.admin.name,
            username=payload.admin.username,
            email=payload.admin.email,
            password=payload.admin.password,
            phone=payload.admin.phone,
        )
        admin_out = CompanyAdminOut(
            user_id=user.id,
            employee_id=employee.id,
            username=user.username,
            email=employee.email,
            name=employee.name,
            role=user.role,
            initial_password=generated_password,
        )

    db.commit()
    db.refresh(company)
    if subscription is not None:
        db.refresh(subscription)
    invalidate_entitlement_cache(db)

    log_superadmin_action(
        db,
        "COMPANY_CREATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="COMPANY",
        target_id=company.id,
        target_tenant_id=company.tenant_id,
        details={
            "name": company.name,
            "slug": company.slug,
            "status": company.status,
            "plan_id": plan.id if plan else None,
            "admin_username": admin_out.username if admin_out else None,
        },
        ip_address=client_ip(request),
    )

    return CompanyOnboardingResponse(
        company=CompanyOut.model_validate(company_payload(db, company)),
        subscription=(
            subscription_payload(subscription) if subscription is not None else None
        ),
        modules=company_modules_payload(db, company),
        admin=admin_out,
    )


@router.get("/{company_id}", response_model=CompanyOut)
def get_company(
    company_id: int,
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    row = _company_or_404(db, company_id)
    return CompanyOut.model_validate(company_payload(db, row))


@router.patch("/{company_id}", response_model=CompanyOut)
def update_company(
    company_id: int,
    payload: CompanyUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    company = _company_or_404(db, company_id)
    changes = payload.model_dump(exclude_unset=True)

    if "status" in changes and changes["status"] is not None:
        try:
            new_status = validate_company_status(changes["status"])
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            )
        company.status = new_status
        company.is_active = new_status in (
            COMPANY_STATUS_TRIAL,
            COMPANY_STATUS_ACTIVE,
        )

    _ensure_domain_available(
        db,
        changes.get("domain", company.domain),
        changes.get("subdomain", company.subdomain),
        exclude_id=company.id,
    )

    for field_name in (
        "name",
        "legal_name",
        "logo_url",
        "email",
        "contact_person",
        "contact_number",
        "address",
        "city",
        "state",
        "country",
        "gstin",
        "website",
        "domain",
        "subdomain",
        "timezone",
        "currency",
        "date_format",
    ):
        if field_name in changes and changes[field_name] is not None:
            value = changes[field_name]
            if field_name == "name":
                value = str(value).strip()
            elif field_name == "currency":
                value = str(value).strip().upper()[:10]
            setattr(company, field_name, value)

    db.commit()
    db.refresh(company)
    invalidate_entitlement_cache(db)

    log_superadmin_action(
        db,
        "COMPANY_UPDATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="COMPANY",
        target_id=company.id,
        target_tenant_id=company.tenant_id,
        details={"changed_fields": sorted(changes.keys()), "status": company.status},
        ip_address=client_ip(request),
    )
    return CompanyOut.model_validate(company_payload(db, company))


@router.post("/{company_id}/status", response_model=CompanyOut)
def update_company_status(
    company_id: int,
    payload: CompanyStatusUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    company = _company_or_404(db, company_id)
    try:
        new_status = validate_company_status(payload.status)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )
    company.status = new_status
    company.is_active = new_status in (
        COMPANY_STATUS_TRIAL,
        COMPANY_STATUS_ACTIVE,
    )
    db.commit()
    db.refresh(company)
    invalidate_entitlement_cache(db)

    log_superadmin_action(
        db,
        "COMPANY_STATUS_CHANGE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="COMPANY",
        target_id=company.id,
        target_tenant_id=company.tenant_id,
        details={"status": company.status, "reason": payload.reason},
        ip_address=client_ip(request),
    )
    return CompanyOut.model_validate(company_payload(db, company))


@router.get("/{company_id}/subscription")
def get_company_subscription(
    company_id: int,
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    company = _company_or_404(db, company_id)
    subscription = get_current_subscription(db, company.id)
    return {
        "subscription": (
            subscription_payload(subscription) if subscription else None
        )
    }


@router.delete("/{company_id}", response_model=CompanyOut)
def deactivate_company(
    company_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    """Soft-deactivate a company. No tenant data is deleted."""
    company = _company_or_404(db, company_id)
    company.status = COMPANY_STATUS_DEACTIVATED
    company.is_active = False
    db.commit()
    db.refresh(company)
    invalidate_entitlement_cache(db)

    log_superadmin_action(
        db,
        "COMPANY_DEACTIVATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="COMPANY",
        target_id=company.id,
        target_tenant_id=company.tenant_id,
        details={"name": company.name, "slug": company.slug},
        ip_address=client_ip(request),
    )
    return CompanyOut.model_validate(company_payload(db, company))
