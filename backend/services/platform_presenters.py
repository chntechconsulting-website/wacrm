"""Serializers shared by the Super Admin Phase 4 endpoints."""

from typing import Any, Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from config import settings
from models.lead import Lead
from models.platform import (
    BILLING_CYCLE_MONTHLY,
    BILLING_CYCLE_YEARLY,
    SUBSCRIPTION_STATUS_ACTIVE,
    SUBSCRIPTION_STATUS_CANCELLED,
    SUBSCRIPTION_STATUS_EXPIRED,
    SUBSCRIPTION_STATUS_PAST_DUE,
    SUBSCRIPTION_STATUS_SUSPENDED,
    SUBSCRIPTION_STATUS_TRIAL,
    SUBSCRIPTION_STATUSES,
    PlatformCompany,
    PlatformPlan,
    PlatformSubscription,
)
from models.user import User
from services.tenant_entitlements import (
    CURRENT_SUBSCRIPTION_STATUSES,
    MODULE_SOURCE_UNRESTRICTED,
    get_effective_modules,
    get_entitlement_snapshot,
    module_metadata,
    parse_json_list,
)


def _tenant_count(db: Session, model, tenant_id: str) -> int:
    return int(
        db.query(func.count(model.id))
        .filter(
            func.coalesce(model.tenant_id, settings.LEGACY_TENANT_ID) == tenant_id
        )
        .scalar()
        or 0
    )


def company_payload(db: Session, company: PlatformCompany) -> Dict[str, Any]:
    snapshot = get_entitlement_snapshot(db, company.tenant_id)
    return {
        "id": company.id,
        "tenant_id": company.tenant_id,
        "name": company.name,
        "legal_name": company.legal_name,
        "slug": company.slug,
        "logo_url": company.logo_url,
        "email": company.email,
        "contact_person": company.contact_person,
        "contact_number": company.contact_number,
        "address": company.address,
        "city": company.city,
        "state": company.state,
        "country": company.country,
        "gstin": company.gstin,
        "website": company.website,
        "domain": company.domain,
        "subdomain": company.subdomain,
        "timezone": company.timezone,
        "currency": company.currency,
        "date_format": company.date_format,
        "status": company.status,
        "is_active": company.is_active,
        "created_at": company.created_at,
        "updated_at": company.updated_at,
        "plan_id": snapshot.plan.id if snapshot.plan else None,
        "plan_code": snapshot.plan.code if snapshot.plan else None,
        "plan_name": snapshot.plan.name if snapshot.plan else None,
        "subscription_id": (
            snapshot.subscription.id if snapshot.subscription else None
        ),
        "subscription_status": (
            snapshot.subscription.status if snapshot.subscription else None
        ),
        "max_users": snapshot.plan.max_users if snapshot.plan else None,
        "max_leads": snapshot.plan.max_leads if snapshot.plan else None,
        "max_storage_gb": (
            snapshot.plan.max_storage_gb if snapshot.plan else None
        ),
        "user_count": _tenant_count(db, User, company.tenant_id),
        "lead_count": _tenant_count(db, Lead, company.tenant_id),
    }


def plan_payload(
    plan: PlatformPlan, active_subscriptions: Optional[int] = None
) -> Dict[str, Any]:
    return {
        "id": plan.id,
        "code": plan.code,
        "name": plan.name,
        "description": plan.description,
        "status": plan.status,
        "billing_cycle": plan.billing_cycle,
        "currency": plan.currency,
        "base_price": float(plan.base_price) if plan.base_price is not None else None,
        "per_user_price": (
            float(plan.per_user_price) if plan.per_user_price is not None else None
        ),
        "trial_days": plan.trial_days,
        "max_users": plan.max_users,
        "max_leads": plan.max_leads,
        "max_storage_gb": plan.max_storage_gb,
        "features": parse_json_list(plan.features_json),
        "module_keys": parse_json_list(plan.module_keys_json),
        "is_public": plan.is_public,
        "sort_order": plan.sort_order,
        "created_at": plan.created_at,
        "updated_at": plan.updated_at,
        "active_subscriptions": active_subscriptions,
    }


def subscription_payload(sub: PlatformSubscription) -> Dict[str, Any]:
    company = sub.company
    plan = sub.plan
    return {
        "id": sub.id,
        "company_id": sub.company_id,
        "company_name": company.name if company else None,
        "company_tenant_id": company.tenant_id if company else None,
        "plan_id": sub.plan_id,
        "plan_code": plan.code if plan else None,
        "plan_name": plan.name if plan else None,
        "subscription_number": sub.subscription_number,
        "status": sub.status,
        "billing_cycle": sub.billing_cycle,
        "currency": sub.currency,
        "amount": float(sub.amount) if sub.amount is not None else None,
        "trial_start": sub.trial_start,
        "trial_end": sub.trial_end,
        "start_date": sub.start_date,
        "current_period_start": sub.current_period_start,
        "current_period_end": sub.current_period_end,
        "cancelled_at": sub.cancelled_at,
        "notes": sub.notes,
        "created_at": sub.created_at,
        "updated_at": sub.updated_at,
    }


def subscription_metrics(db: Session) -> Dict[str, Any]:
    """Return real subscription counts and a normalized monthly run rate.

    ``MRR`` is derived only from explicit subscription amounts. Monthly plans
    count at face value, yearly plans at one twelfth, and custom cycles are not
    annualised because no conversion rule has been agreed for them. A missing
    amount is never replaced with a guessed price.
    """
    rows = (
        db.query(PlatformSubscription.status, func.count(PlatformSubscription.id))
        .group_by(PlatformSubscription.status)
        .all()
    )
    counts = {
        status: int(count)
        for status, count in rows
        if status is not None
    }
    for status in SUBSCRIPTION_STATUSES:
        counts.setdefault(status, 0)

    current = sum(
        counts.get(status, 0) for status in CURRENT_SUBSCRIPTION_STATUSES
    )
    active = counts.get(SUBSCRIPTION_STATUS_ACTIVE, 0)
    trial = counts.get(SUBSCRIPTION_STATUS_TRIAL, 0)
    past_due = counts.get(SUBSCRIPTION_STATUS_PAST_DUE, 0)
    suspended = counts.get(SUBSCRIPTION_STATUS_SUSPENDED, 0)
    cancelled = counts.get(SUBSCRIPTION_STATUS_CANCELLED, 0)
    expired = counts.get(SUBSCRIPTION_STATUS_EXPIRED, 0)

    mrr = 0.0
    current_rows = (
        db.query(PlatformSubscription)
        .filter(PlatformSubscription.status.in_(CURRENT_SUBSCRIPTION_STATUSES))
        .all()
    )
    for subscription in current_rows:
        if subscription.amount is None:
            continue
        amount = float(subscription.amount)
        if subscription.billing_cycle == BILLING_CYCLE_MONTHLY:
            mrr += amount
        elif subscription.billing_cycle == BILLING_CYCLE_YEARLY:
            mrr += amount / 12

    return {
        "total": sum(counts.values()),
        "current": current,
        "active": active,
        "trial": trial,
        "past_due": past_due,
        "suspended": suspended,
        "cancelled": cancelled,
        "expired": expired,
        "by_status": counts,
        "mrr": round(mrr, 2),
        "arr": round(mrr * 12, 2),
        "currency": "INR",
        "amounts_configured": any(
            subscription.amount is not None for subscription in current_rows
        ),
    }


def module_catalog_payload(db: Session) -> Dict[str, Any]:
    metadata = module_metadata(db)
    items: List[Dict[str, Any]] = sorted(
        metadata.values(),
        key=lambda item: (item.get("sort_order") or 0, item.get("key") or ""),
    )
    return {"items": items, "total": len(items)}


def company_modules_payload(
    db: Session, company: PlatformCompany
) -> Dict[str, Any]:
    enabled, sources, snapshot = get_effective_modules(db, company.tenant_id)
    metadata = module_metadata(db)

    keys = set(enabled) | set(metadata)
    items: List[Dict[str, Any]] = []
    for key in keys:
        meta = metadata.get(key) or {
            "key": key,
            "label": key.replace("_", " ").title(),
            "name": key.replace("_", " ").title(),
            "category": None,
            "description": None,
            "is_active": True,
            "sort_order": 10_000,
            "source": "UNKNOWN",
        }
        plan_enabled = (
            True
            if snapshot.plan_module_keys is None
            else key in snapshot.plan_module_keys
        )
        override = snapshot.overrides.get(key)
        items.append(
            {
                "key": key,
                "label": meta.get("label") or key,
                "name": meta.get("name") or meta.get("label") or key,
                "category": meta.get("category"),
                "description": meta.get("description"),
                "catalog_active": bool(meta.get("is_active", True)),
                "plan_enabled": plan_enabled,
                "override": override,
                "enabled": enabled.get(
                    key, plan_enabled if override is None else override
                ),
                "source": sources.get(key, MODULE_SOURCE_UNRESTRICTED),
                "sort_order": meta.get("sort_order") or 0,
            }
        )

    items.sort(key=lambda item: (item["sort_order"], item["key"]))
    return {
        "company_id": company.id,
        "tenant_id": company.tenant_id,
        "company_status": company.status,
        "restricted": snapshot.restricted,
        "plan_id": snapshot.plan.id if snapshot.plan else None,
        "plan_code": snapshot.plan.code if snapshot.plan else None,
        "plan_name": snapshot.plan.name if snapshot.plan else None,
        "subscription_id": (
            snapshot.subscription.id if snapshot.subscription else None
        ),
        "subscription_status": (
            snapshot.subscription.status if snapshot.subscription else None
        ),
        "items": items,
        "total": len(items),
    }
