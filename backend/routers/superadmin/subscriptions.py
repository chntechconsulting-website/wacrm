"""Super Admin subscription lifecycle endpoints (Phase 4)."""

from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import or_
from sqlalchemy.orm import Session

from database import get_db
from models.platform import (
    BILLING_CYCLES,
    PLAN_STATUS_ARCHIVED,
    SUBSCRIPTION_STATUS_ACTIVE,
    SUBSCRIPTION_STATUS_CANCELLED,
    SUBSCRIPTION_STATUS_EXPIRED,
    SUBSCRIPTION_STATUS_TRIAL,
    SUBSCRIPTION_STATUSES,
    PlatformCompany,
    PlatformPlan,
    PlatformSubscription,
)
from schemas.superadmin import (
    SubscriptionCancelRequest,
    SubscriptionCreateRequest,
    SubscriptionListResponse,
    SubscriptionOut,
    SubscriptionUpdateRequest,
)
from services.platform_onboarding import (
    create_subscription_record,
    period_end,
    sync_company_status,
    validate_billing_cycle,
    validate_subscription_status,
)
from services.platform_presenters import subscription_metrics, subscription_payload
from services.superadmin_audit import log_superadmin_action
from services.superadmin_auth import client_ip, get_current_superadmin
from services.tenant_entitlements import (
    get_current_subscription,
    invalidate_entitlement_cache,
)

router = APIRouter(
    prefix="/subscriptions", tags=["Super Admin Subscriptions"]
)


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


def _plan_or_404(db: Session, plan_id: int) -> PlatformPlan:
    plan = db.query(PlatformPlan).filter(PlatformPlan.id == plan_id).first()
    if plan is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Plan not found."
        )
    if plan.status == PLAN_STATUS_ARCHIVED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Archived plans cannot be assigned to a subscription.",
        )
    return plan


def _subscription_or_404(db: Session, subscription_id: int) -> PlatformSubscription:
    subscription = (
        db.query(PlatformSubscription)
        .filter(PlatformSubscription.id == subscription_id)
        .first()
    )
    if subscription is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Subscription not found.",
        )
    return subscription


@router.get("", response_model=SubscriptionListResponse)
@router.get("/", response_model=SubscriptionListResponse)
def list_subscriptions(
    search: Optional[str] = Query(default=None, max_length=200),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    billing_cycle: Optional[str] = Query(default=None, max_length=30),
    company_id: Optional[int] = Query(default=None, ge=1),
    plan_id: Optional[int] = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    query = (
        db.query(PlatformSubscription)
        .join(
            PlatformCompany,
            PlatformCompany.id == PlatformSubscription.company_id,
        )
        .outerjoin(PlatformPlan, PlatformPlan.id == PlatformSubscription.plan_id)
    )
    if status_filter:
        normalized = validate_subscription_status(status_filter)
        query = query.filter(PlatformSubscription.status == normalized)
    if billing_cycle:
        normalized_cycle = validate_billing_cycle(billing_cycle)
        query = query.filter(
            PlatformSubscription.billing_cycle == normalized_cycle
        )
    if company_id:
        query = query.filter(PlatformSubscription.company_id == company_id)
    if plan_id:
        query = query.filter(PlatformSubscription.plan_id == plan_id)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        query = query.filter(
            or_(
                PlatformSubscription.subscription_number.ilike(pattern),
                PlatformCompany.name.ilike(pattern),
                PlatformCompany.tenant_id.ilike(pattern),
                PlatformCompany.slug.ilike(pattern),
                PlatformPlan.code.ilike(pattern),
                PlatformPlan.name.ilike(pattern),
            )
        )

    total = query.count()
    rows = (
        query.order_by(
            PlatformSubscription.created_at.desc(),
            PlatformSubscription.id.desc(),
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return SubscriptionListResponse(
        items=[subscription_payload(row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
        statuses=list(SUBSCRIPTION_STATUSES),
        billing_cycles=list(BILLING_CYCLES),
    )


@router.post(
    "", response_model=SubscriptionOut, status_code=status.HTTP_201_CREATED
)
@router.post(
    "/", response_model=SubscriptionOut, status_code=status.HTTP_201_CREATED
)
def create_subscription(
    payload: SubscriptionCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    company = _company_or_404(db, payload.company_id)
    existing = get_current_subscription(db, company.id)
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "This company already has a current subscription "
                f"({existing.subscription_number}). Update or cancel it first."
            ),
        )

    plan = _plan_or_404(db, payload.plan_id) if payload.plan_id else None
    try:
        subscription = create_subscription_record(
            db,
            company,
            plan,
            subscription_status=payload.status,
            billing_cycle=payload.billing_cycle,
            currency=payload.currency,
            amount=payload.amount,
            trial_start=payload.trial_start,
            trial_end=payload.trial_end,
            start_date=payload.start_date,
            current_period_start=payload.current_period_start,
            current_period_end=payload.current_period_end,
            notes=payload.notes,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )

    db.commit()
    db.refresh(subscription)
    invalidate_entitlement_cache(db)
    log_superadmin_action(
        db,
        "SUBSCRIPTION_CREATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="SUBSCRIPTION",
        target_id=subscription.id,
        target_tenant_id=company.tenant_id,
        details={
            "company_id": company.id,
            "plan_id": subscription.plan_id,
            "status": subscription.status,
            "number": subscription.subscription_number,
        },
        ip_address=client_ip(request),
    )
    return subscription_payload(subscription)


@router.get("/summary")
def subscription_summary(
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    """Real subscription counts and monthly run rate for dashboard cards."""
    return subscription_metrics(db)


@router.get("/{subscription_id}", response_model=SubscriptionOut)
def get_subscription(
    subscription_id: int,
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    subscription = _subscription_or_404(db, subscription_id)
    return subscription_payload(subscription)


@router.patch("/{subscription_id}", response_model=SubscriptionOut)
def update_subscription(
    subscription_id: int,
    payload: SubscriptionUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    subscription = _subscription_or_404(db, subscription_id)
    company = subscription.company
    changes = payload.model_dump(exclude_unset=True)
    now = datetime.utcnow()

    if "plan_id" in changes:
        plan = _plan_or_404(db, changes["plan_id"]) if changes["plan_id"] else None
        subscription.plan_id = plan.id if plan else None
        if plan is not None:
            if "billing_cycle" not in changes:
                subscription.billing_cycle = plan.billing_cycle
            if "currency" not in changes:
                subscription.currency = plan.currency
            if (
                "amount" not in changes
                and plan.base_price is not None
            ):
                subscription.amount = plan.base_price

    if "status" in changes and changes["status"] is not None:
        new_status = validate_subscription_status(changes["status"])
        subscription.status = new_status
        if new_status == SUBSCRIPTION_STATUS_CANCELLED:
            subscription.cancelled_at = subscription.cancelled_at or now
        elif new_status != SUBSCRIPTION_STATUS_EXPIRED:
            subscription.cancelled_at = None
        if (
            new_status == SUBSCRIPTION_STATUS_ACTIVE
            and subscription.current_period_start is None
        ):
            subscription.current_period_start = now
            subscription.start_date = subscription.start_date or now
            if subscription.current_period_end is None:
                subscription.current_period_end = period_end(
                    subscription.current_period_start,
                    changes.get("billing_cycle")
                    or subscription.billing_cycle,
                )
        if (
            new_status == SUBSCRIPTION_STATUS_TRIAL
            and subscription.trial_start is None
        ):
            subscription.trial_start = now
            plan = subscription.plan
            if subscription.trial_end is None and plan and plan.trial_days:
                subscription.trial_end = now + timedelta(
                    days=int(plan.trial_days)
                )

    if "billing_cycle" in changes and changes["billing_cycle"] is not None:
        subscription.billing_cycle = validate_billing_cycle(
            changes["billing_cycle"]
        )
    if "currency" in changes and changes["currency"] is not None:
        subscription.currency = str(changes["currency"]).strip().upper()[:10]
    for field_name in (
        "amount",
        "trial_start",
        "trial_end",
        "start_date",
        "current_period_start",
        "current_period_end",
        "cancelled_at",
        "notes",
    ):
        if field_name in changes:
            setattr(subscription, field_name, changes[field_name])

    sync_company_status(company, subscription)
    db.commit()
    db.refresh(subscription)
    invalidate_entitlement_cache(db)

    log_superadmin_action(
        db,
        "SUBSCRIPTION_UPDATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="SUBSCRIPTION",
        target_id=subscription.id,
        target_tenant_id=company.tenant_id,
        details={
            "changed_fields": sorted(changes.keys()),
            "status": subscription.status,
            "plan_id": subscription.plan_id,
        },
        ip_address=client_ip(request),
    )
    return subscription_payload(subscription)


@router.post("/{subscription_id}/cancel", response_model=SubscriptionOut)
def cancel_subscription(
    subscription_id: int,
    payload: SubscriptionCancelRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    subscription = _subscription_or_404(db, subscription_id)
    company = subscription.company
    if subscription.status != SUBSCRIPTION_STATUS_CANCELLED:
        subscription.status = SUBSCRIPTION_STATUS_CANCELLED
        subscription.cancelled_at = datetime.utcnow()
        if payload.reason:
            reason_line = f"Cancelled: {payload.reason.strip()}"
            subscription.notes = (
                f"{subscription.notes}\n{reason_line}"
                if subscription.notes
                else reason_line
            )
        sync_company_status(company, subscription)
        db.commit()
        db.refresh(subscription)
        invalidate_entitlement_cache(db)

    log_superadmin_action(
        db,
        "SUBSCRIPTION_CANCEL",
        actor_id=current.id,
        actor_username=current.username,
        target_type="SUBSCRIPTION",
        target_id=subscription.id,
        target_tenant_id=company.tenant_id,
        details={
            "number": subscription.subscription_number,
            "reason": payload.reason,
        },
        ip_address=client_ip(request),
    )
    return subscription_payload(subscription)
