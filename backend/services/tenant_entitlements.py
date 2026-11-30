"""Tenant-facing plan, module and quota entitlements.

The platform tables are the source of truth for what a company bought. The CRM
never trusts a module list or a quota sent by the browser: every check in this
module reads the company's current subscription and plan from the database.

Legacy behaviour is preserved deliberately:

* A tenant with no ``platform_companies`` row (for example a database created
  before Phase 1) has no restrictions.
* A company with no current subscription, or a subscription without a plan,
  has no restrictions.
* A plan with an empty module list has no restrictions.
* A quota column set to ``NULL`` means "not configured / unlimited".

Only an explicit plan module list or an explicit company override restricts
access, so the existing CHN workspace keeps working unchanged until real
commercial packaging is configured by the Super Admin.
"""

import json
import logging
from dataclasses import dataclass, field
from typing import Dict, Optional, Set

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from config import settings
from models.lead import Lead
from models.platform import (
    COMPANY_STATUS_ACTIVE,
    COMPANY_STATUS_TRIAL,
    PlatformCompany,
    PlatformCompanyModule,
    PlatformModule,
    PlatformPlan,
    PlatformSubscription,
    SUBSCRIPTION_STATUS_ACTIVE,
    SUBSCRIPTION_STATUS_PAST_DUE,
    SUBSCRIPTION_STATUS_TRIAL,
)
from models.user import User
from services.permission_catalog import MODULE_KEYS, SYSTEM_MODULES

logger = logging.getLogger("wacrm.platform.entitlements")

CURRENT_SUBSCRIPTION_STATUSES = (
    SUBSCRIPTION_STATUS_TRIAL,
    SUBSCRIPTION_STATUS_ACTIVE,
    SUBSCRIPTION_STATUS_PAST_DUE,
)

ACTIVE_COMPANY_STATUSES = (COMPANY_STATUS_TRIAL, COMPANY_STATUS_ACTIVE)

MODULE_SOURCE_PLAN = "PLAN"
MODULE_SOURCE_OVERRIDE = "OVERRIDE"
MODULE_SOURCE_UNRESTRICTED = "UNRESTRICTED"

# CRM route prefix -> permission module key. The mapping is used by the
# authenticated request path so a disabled module returns 403 before any
# router code runs, even for routers that do not call ``require_permission``.
_PATH_MODULE_PREFIXES = (
    ("/integrations/waquote", "quotations"),
    ("/integrations/quotetask", "quotations"),
    ("/integrations/proforma", "quotations"),
    ("/integrations", "integrations"),
    ("/whatsapp-ad-leads", "whatsapp"),
    ("/whatsapp/coexistence", "whatsapp"),
    ("/whatsapp", "whatsapp"),
    ("/leads", "leads"),
    ("/customers", "customers"),
    ("/brochure-enquiries", "brochure_downloads"),
    ("/followups", "followups"),
    ("/reports", "reports"),
    ("/ivr", "calls"),
    ("/doocti", "calls"),
    ("/calls", "calls"),
    ("/employee-monitoring", "employees"),
    ("/employees", "employees"),
    ("/team-insights", "analytics"),
    ("/sales-targets", "analytics"),
    ("/admin", "settings"),
    ("/delete-requests", "settings"),
    ("/office-sim", "settings"),
    ("/field-visits", "activities"),
    ("/activities", "activities"),
    ("/finance", "payments"),
    ("/roles", "roles"),
    ("/users", "users"),
    ("/support", "support_tickets"),
)


def parse_json_list(raw) -> list:
    """Return a clean string list from a JSON text column or a list value."""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        return [str(item).strip() for item in raw if str(item).strip()]
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item).strip() for item in parsed if str(item).strip()]


def known_module_keys(db: Optional[Session] = None) -> Set[str]:
    keys = set(MODULE_KEYS)
    if db is not None:
        try:
            rows = (
                db.query(PlatformModule.key)
                .filter(PlatformModule.is_active.is_(True))
                .all()
            )
        except Exception:  # pragma: no cover - only before Phase 1 schema
            logger.exception("Could not read the platform module catalog")
            rows = []
        keys.update(str(key).strip() for (key,) in rows if key)
    return {key for key in keys if key}


def module_metadata(db: Session) -> Dict[str, dict]:
    """Return display metadata for system modules plus DB-defined modules."""
    metadata: Dict[str, dict] = {}
    order = 0
    for module in SYSTEM_MODULES:
        metadata[module["key"]] = {
            "key": module["key"],
            "label": module.get("label") or module["key"],
            "name": module.get("label") or module["key"],
            "category": module.get("category"),
            "description": module.get("description"),
            "is_active": True,
            "sort_order": order,
            "source": "SYSTEM",
        }
        order += 1
    try:
        rows = db.query(PlatformModule).order_by(
            PlatformModule.sort_order.asc(), PlatformModule.key.asc()
        )
    except Exception:  # pragma: no cover - only before Phase 1 schema
        logger.exception("Could not read the platform module catalog")
        rows = []
    for row in rows:
        if row.key in metadata:
            metadata[row.key].update(
                {
                    "label": row.name or metadata[row.key]["label"],
                    "name": row.name or metadata[row.key]["name"],
                    "description": row.description
                    or metadata[row.key]["description"],
                    "category": row.category
                    or metadata[row.key]["category"],
                    "is_active": bool(row.is_active),
                    "sort_order": row.sort_order,
                }
            )
            continue
        metadata[row.key] = {
            "key": row.key,
            "label": row.name or row.key,
            "name": row.name or row.key,
            "category": row.category,
            "description": row.description,
            "is_active": bool(row.is_active),
            "sort_order": row.sort_order,
            "source": "CUSTOM",
        }
    return metadata


@dataclass
class EntitlementSnapshot:
    company: Optional[PlatformCompany] = None
    subscription: Optional[PlatformSubscription] = None
    plan: Optional[PlatformPlan] = None
    plan_module_keys: Optional[Set[str]] = None
    overrides: Dict[str, bool] = field(default_factory=dict)

    @property
    def restricted(self) -> bool:
        return self.plan_module_keys is not None or bool(self.overrides)


def get_company_for_tenant(
    db: Session, tenant_id: Optional[str]
) -> Optional[PlatformCompany]:
    if not tenant_id:
        return None
    try:
        return (
            db.query(PlatformCompany)
            .filter(PlatformCompany.tenant_id == tenant_id)
            .first()
        )
    except SQLAlchemyError:  # pragma: no cover - only before the platform schema
        # A database created before the platform tables existed has no
        # restrictions, which matches the module contract above.
        logger.warning(
            "platform_companies is unavailable; continuing without plan restrictions"
        )
        return None


_ENTITLEMENT_CACHE_KEY = "tenant_entitlement_snapshots"


def invalidate_entitlement_cache(db: Session) -> None:
    db.info.pop(_ENTITLEMENT_CACHE_KEY, None)


def get_current_subscription(
    db: Session, company_id: int
) -> Optional[PlatformSubscription]:
    return (
        db.query(PlatformSubscription)
        .filter(
            PlatformSubscription.company_id == company_id,
            PlatformSubscription.status.in_(CURRENT_SUBSCRIPTION_STATUSES),
        )
        .order_by(
            PlatformSubscription.created_at.desc(),
            PlatformSubscription.id.desc(),
        )
        .first()
    )


def get_entitlement_snapshot(
    db: Session, tenant_id: Optional[str]
) -> EntitlementSnapshot:
    cache = db.info.setdefault(_ENTITLEMENT_CACHE_KEY, {})
    cache_key = tenant_id or ""
    if cache_key in cache:
        return cache[cache_key]

    company = get_company_for_tenant(db, tenant_id)
    if company is None:
        snapshot = EntitlementSnapshot()
        cache[cache_key] = snapshot
        return snapshot

    subscription = get_current_subscription(db, company.id)
    plan = subscription.plan if subscription and subscription.plan_id else None

    plan_module_keys: Optional[Set[str]] = None
    if plan is not None:
        keys = parse_json_list(plan.module_keys_json)
        if keys:
            plan_module_keys = set(keys)

    overrides = {
        row.module_key: bool(row.is_enabled)
        for row in db.query(PlatformCompanyModule)
        .filter(PlatformCompanyModule.company_id == company.id)
        .all()
    }

    snapshot = EntitlementSnapshot(
        company=company,
        subscription=subscription,
        plan=plan,
        plan_module_keys=plan_module_keys,
        overrides=overrides,
    )
    cache[cache_key] = snapshot
    return snapshot


def get_effective_modules(
    db: Session, tenant_id: Optional[str]
) -> tuple[Dict[str, bool], Dict[str, str], EntitlementSnapshot]:
    snapshot = get_entitlement_snapshot(db, tenant_id)
    keys = known_module_keys(db)
    keys.update(snapshot.overrides.keys())

    enabled: Dict[str, bool] = {}
    sources: Dict[str, str] = {}
    if snapshot.plan_module_keys is None:
        for key in keys:
            enabled[key] = True
            sources[key] = MODULE_SOURCE_UNRESTRICTED
    else:
        for key in keys:
            enabled[key] = key in snapshot.plan_module_keys
            sources[key] = MODULE_SOURCE_PLAN

    for key, value in snapshot.overrides.items():
        enabled[key] = value
        sources[key] = MODULE_SOURCE_OVERRIDE

    return enabled, sources, snapshot


def is_module_enabled(
    db: Session, tenant_id: Optional[str], module_key: Optional[str]
) -> bool:
    if not module_key:
        return True
    snapshot = get_entitlement_snapshot(db, tenant_id)
    if snapshot.company is None:
        return True
    if module_key in snapshot.overrides:
        return snapshot.overrides[module_key]
    if snapshot.plan_module_keys is None:
        return True
    return module_key in snapshot.plan_module_keys


def module_for_path(path: Optional[str]) -> Optional[str]:
    """Map an authenticated CRM request path to a permission module key."""
    if not path:
        return None
    clean = path.split("?", 1)[0]
    for api_prefix in ("/api/v1", "/api"):
        if clean == api_prefix or clean.startswith(api_prefix + "/"):
            clean = clean[len(api_prefix):] or "/"
            break
    if not clean.startswith("/"):
        clean = "/" + clean
    clean = clean.rstrip("/") or "/"
    for prefix, module_key in _PATH_MODULE_PREFIXES:
        if clean == prefix or clean.startswith(prefix + "/"):
            return module_key
    return None


def assert_company_active(db: Session, tenant_id: Optional[str]) -> None:
    """Block CRM access for a suspended, expired or deactivated company."""
    snapshot = get_entitlement_snapshot(db, tenant_id)
    company = snapshot.company
    if company is None:
        return
    if company.status in ACTIVE_COMPANY_STATUSES and company.is_active:
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=(
            "This company workspace is not active. "
            "Please contact your platform administrator."
        ),
    )


def assert_module_enabled(
    db: Session, tenant_id: Optional[str], module_key: Optional[str]
) -> None:
    if not is_module_enabled(db, tenant_id, module_key):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Module '{module_key}' is not enabled for this company. "
                "Contact your platform administrator to enable it."
            ),
        )


def get_plan_limits(db: Session, tenant_id: Optional[str]) -> Dict[str, Optional[int]]:
    snapshot = get_entitlement_snapshot(db, tenant_id)
    plan = snapshot.plan
    return {
        "max_users": plan.max_users if plan else None,
        "max_leads": plan.max_leads if plan else None,
        "max_storage_gb": plan.max_storage_gb if plan else None,
    }


def _tenant_count(db: Session, model, tenant_id: str) -> int:
    return int(
        db.query(func.count(model.id))
        .filter(
            func.coalesce(model.tenant_id, settings.LEGACY_TENANT_ID) == tenant_id
        )
        .scalar()
        or 0
    )


def assert_user_quota(db: Session, tenant_id: Optional[str]) -> None:
    effective_tenant = tenant_id or settings.LEGACY_TENANT_ID
    max_users = get_plan_limits(db, effective_tenant)["max_users"]
    if max_users is None:
        return
    used = _tenant_count(db, User, effective_tenant)
    if used >= max_users:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=(
                f"User limit reached for this company ({used}/{max_users}). "
                "Upgrade the subscription to add more users."
            ),
        )


def assert_lead_quota(db: Session, tenant_id: Optional[str]) -> None:
    effective_tenant = tenant_id or settings.LEGACY_TENANT_ID
    max_leads = get_plan_limits(db, effective_tenant)["max_leads"]
    if max_leads is None:
        return
    used = _tenant_count(db, Lead, effective_tenant)
    if used >= max_leads:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=(
                f"Lead limit reached for this company ({used}/{max_leads}). "
                "Upgrade the subscription to add more leads."
            ),
        )


def get_storage_quota_gb(db: Session, tenant_id: Optional[str]) -> Optional[int]:
    return get_plan_limits(db, tenant_id)["max_storage_gb"]
