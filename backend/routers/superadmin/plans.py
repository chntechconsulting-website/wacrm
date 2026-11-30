"""Super Admin plan catalogue endpoints (Phase 4)."""

import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from database import get_db
from models.platform import (
    BILLING_CYCLES,
    PLAN_STATUS_ACTIVE,
    PLAN_STATUS_ARCHIVED,
    PLAN_STATUSES,
    PlatformPlan,
    PlatformSubscription,
)
from schemas.superadmin import (
    PlanCreateRequest,
    PlanListResponse,
    PlanOut,
    PlanUpdateRequest,
)
from services.platform_onboarding import (
    validate_billing_cycle,
    validate_module_keys,
    validate_plan_status,
)
from services.platform_presenters import plan_payload
from services.superadmin_audit import log_superadmin_action
from services.superadmin_auth import (
    client_ip,
    get_current_superadmin,
)
from services.tenant_entitlements import (
    CURRENT_SUBSCRIPTION_STATUSES,
    invalidate_entitlement_cache,
)

router = APIRouter(prefix="/plans", tags=["Super Admin Plans"])


def _plan_or_404(db: Session, plan_id: int) -> PlatformPlan:
    plan = db.query(PlatformPlan).filter(PlatformPlan.id == plan_id).first()
    if plan is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Plan not found."
        )
    return plan


def _active_counts(db: Session) -> dict:
    rows = (
        db.query(PlatformSubscription.plan_id, func.count(PlatformSubscription.id))
        .filter(PlatformSubscription.status.in_(CURRENT_SUBSCRIPTION_STATUSES))
        .group_by(PlatformSubscription.plan_id)
        .all()
    )
    return {
        int(plan_id): int(count)
        for plan_id, count in rows
        if plan_id is not None
    }


def _active_count(db: Session, plan_id: int) -> int:
    return int(
        db.query(func.count(PlatformSubscription.id))
        .filter(
            PlatformSubscription.plan_id == plan_id,
            PlatformSubscription.status.in_(CURRENT_SUBSCRIPTION_STATUSES),
        )
        .scalar()
        or 0
    )


@router.get("", response_model=PlanListResponse)
@router.get("/", response_model=PlanListResponse)
def list_plans(
    search: Optional[str] = Query(default=None, max_length=200),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    billing_cycle: Optional[str] = Query(default=None, max_length=30),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    query = db.query(PlatformPlan)
    if status_filter:
        normalized = validate_plan_status(status_filter)
        query = query.filter(PlatformPlan.status == normalized)
    if billing_cycle:
        normalized_cycle = validate_billing_cycle(billing_cycle)
        query = query.filter(PlatformPlan.billing_cycle == normalized_cycle)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        query = query.filter(
            or_(
                PlatformPlan.code.ilike(pattern),
                PlatformPlan.name.ilike(pattern),
                PlatformPlan.description.ilike(pattern),
            )
        )

    total = query.count()
    rows = (
        query.order_by(PlatformPlan.sort_order.asc(), PlatformPlan.id.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    counts = _active_counts(db)
    return PlanListResponse(
        items=[plan_payload(row, counts.get(row.id, 0)) for row in rows],
        total=total,
        statuses=list(PLAN_STATUSES),
        billing_cycles=list(BILLING_CYCLES),
    )


@router.post("", response_model=PlanOut, status_code=status.HTTP_201_CREATED)
@router.post("/", response_model=PlanOut, status_code=status.HTTP_201_CREATED)
def create_plan(
    payload: PlanCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    code = payload.code.strip().upper()
    if (
        db.query(PlatformPlan.id)
        .filter(func.lower(PlatformPlan.code) == code.lower())
        .first()
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Plan code '{code}' already exists.",
        )

    try:
        plan_status = validate_plan_status(payload.status) or PLAN_STATUS_ACTIVE
        billing_cycle = validate_billing_cycle(payload.billing_cycle) or "MONTHLY"
        module_keys = validate_module_keys(db, payload.module_keys or [])
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )

    plan = PlatformPlan(
        code=code,
        name=payload.name.strip(),
        description=payload.description,
        status=plan_status,
        billing_cycle=billing_cycle,
        currency=(payload.currency or "INR").strip().upper()[:10],
        base_price=payload.base_price,
        per_user_price=payload.per_user_price,
        trial_days=payload.trial_days,
        max_users=payload.max_users,
        max_leads=payload.max_leads,
        max_storage_gb=payload.max_storage_gb,
        features_json=(
            json.dumps(payload.features or [], separators=(",", ":"))
            if payload.features is not None
            else None
        ),
        module_keys_json=(
            json.dumps(module_keys, separators=(",", ":"))
            if payload.module_keys is not None
            else None
        ),
        is_public=payload.is_public,
        sort_order=payload.sort_order,
    )
    db.add(plan)
    db.commit()
    db.refresh(plan)
    invalidate_entitlement_cache(db)

    log_superadmin_action(
        db,
        "PLAN_CREATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="PLAN",
        target_id=plan.id,
        details={
            "code": plan.code,
            "name": plan.name,
            "status": plan.status,
            "module_keys": module_keys,
        },
        ip_address=client_ip(request),
    )
    return plan_payload(plan, 0)


@router.get("/{plan_id}", response_model=PlanOut)
def get_plan(
    plan_id: int,
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    plan = _plan_or_404(db, plan_id)
    return plan_payload(plan, _active_count(db, plan.id))


@router.patch("/{plan_id}", response_model=PlanOut)
def update_plan(
    plan_id: int,
    payload: PlanUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    plan = _plan_or_404(db, plan_id)
    changes = payload.model_dump(exclude_unset=True)

    if "code" in changes and changes["code"] is not None:
        code = str(changes["code"]).strip().upper()
        duplicate = (
            db.query(PlatformPlan.id)
            .filter(
                func.lower(PlatformPlan.code) == code.lower(),
                PlatformPlan.id != plan.id,
            )
            .first()
        )
        if duplicate:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Plan code '{code}' already exists.",
            )
        plan.code = code

    if "name" in changes and changes["name"] is not None:
        plan.name = str(changes["name"]).strip()
    if "description" in changes:
        plan.description = changes["description"]
    if "status" in changes and changes["status"] is not None:
        plan.status = validate_plan_status(changes["status"])
    if "billing_cycle" in changes and changes["billing_cycle"] is not None:
        plan.billing_cycle = validate_billing_cycle(changes["billing_cycle"])
    if "currency" in changes and changes["currency"] is not None:
        plan.currency = str(changes["currency"]).strip().upper()[:10]
    for field_name in (
        "base_price",
        "per_user_price",
        "trial_days",
        "max_users",
        "max_leads",
        "max_storage_gb",
        "is_public",
        "sort_order",
    ):
        if field_name in changes:
            setattr(plan, field_name, changes[field_name])

    if "features" in changes:
        plan.features_json = (
            json.dumps(changes["features"] or [], separators=(",", ":"))
            if changes["features"] is not None
            else None
        )
    if "module_keys" in changes:
        if changes["module_keys"] is None:
            plan.module_keys_json = None
        else:
            try:
                module_keys = validate_module_keys(db, changes["module_keys"])
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
                )
            plan.module_keys_json = json.dumps(module_keys, separators=(",", ":"))

    db.commit()
    db.refresh(plan)
    invalidate_entitlement_cache(db)

    log_superadmin_action(
        db,
        "PLAN_UPDATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="PLAN",
        target_id=plan.id,
        details={"changed_fields": sorted(changes.keys()), "code": plan.code},
        ip_address=client_ip(request),
    )
    return plan_payload(plan, _active_count(db, plan.id))


@router.delete("/{plan_id}", response_model=PlanOut)
def archive_plan(
    plan_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    """Archive a plan instead of deleting commercial history.

    Existing subscriptions keep their plan reference; archived plans are not
    offered to new companies.
    """
    plan = _plan_or_404(db, plan_id)
    plan.status = PLAN_STATUS_ARCHIVED
    plan.is_public = False
    db.commit()
    db.refresh(plan)
    invalidate_entitlement_cache(db)

    log_superadmin_action(
        db,
        "PLAN_ARCHIVE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="PLAN",
        target_id=plan.id,
        details={"code": plan.code, "name": plan.name},
        ip_address=client_ip(request),
    )
    return plan_payload(plan, _active_count(db, plan.id))
