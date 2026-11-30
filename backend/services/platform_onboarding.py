"""Company onboarding, subscription and module-override helpers.

All writes happen in the caller's transaction. The router commits once, so a
failure while creating the first company admin does not leave a half-onboarded
company behind.
"""

import re
import secrets
from datetime import datetime, timedelta
from typing import Iterable, List, Optional, Sequence, Tuple

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from models.employee import Employee
from models.platform import (
    BILLING_CYCLE_CUSTOM,
    BILLING_CYCLE_MONTHLY,
    BILLING_CYCLE_YEARLY,
    BILLING_CYCLES,
    COMPANY_STATUS_ACTIVE,
    COMPANY_STATUS_DEACTIVATED,
    COMPANY_STATUS_EXPIRED,
    COMPANY_STATUS_SUSPENDED,
    COMPANY_STATUS_TRIAL,
    COMPANY_STATUSES,
    PLAN_STATUSES,
    SUBSCRIPTION_STATUS_ACTIVE,
    SUBSCRIPTION_STATUS_CANCELLED,
    SUBSCRIPTION_STATUS_EXPIRED,
    SUBSCRIPTION_STATUS_PAST_DUE,
    SUBSCRIPTION_STATUS_SUSPENDED,
    SUBSCRIPTION_STATUS_TRIAL,
    SUBSCRIPTION_STATUSES,
    PlatformCompany,
    PlatformCompanyModule,
    PlatformPlan,
    PlatformSubscription,
)
from models.user import User
from services.auth import hash_password
from services.tenant_entitlements import (
    invalidate_entitlement_cache,
    known_module_keys,
)


def slugify(value: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", (value or "").strip().lower()).strip("-")
    return (base or "company")[:100]


def unique_slug(db: Session, name: str, requested: Optional[str] = None) -> str:
    base = slugify(requested or name)
    candidate = base
    suffix = 2
    while (
        db.query(PlatformCompany.id)
        .filter(PlatformCompany.slug == candidate)
        .first()
        is not None
    ):
        suffix_text = f"-{suffix}"
        candidate = f"{base[: 100 - len(suffix_text)]}{suffix_text}"
        suffix += 1
    return candidate


def generate_tenant_id(db: Session) -> str:
    for _ in range(20):
        candidate = f"tnt_{secrets.token_hex(8)}"
        exists = (
            db.query(PlatformCompany.id)
            .filter(PlatformCompany.tenant_id == candidate)
            .first()
        )
        if exists is None:
            return candidate
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Could not allocate a tenant identifier.",
    )


def next_subscription_number(db: Session) -> str:
    for _ in range(20):
        candidate = (
            f"SUB-{datetime.utcnow().strftime('%Y%m%d')}-"
            f"{secrets.token_hex(3).upper()}"
        )
        exists = (
            db.query(PlatformSubscription.id)
            .filter(PlatformSubscription.subscription_number == candidate)
            .first()
        )
        if exists is None:
            return candidate
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Could not allocate a subscription number.",
    )


def validate_company_status(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    normalized = str(value).strip().upper()
    if normalized not in COMPANY_STATUSES:
        raise ValueError(
            f"Unknown company status '{value}'. Allowed: {', '.join(COMPANY_STATUSES)}."
        )
    return normalized


def validate_plan_status(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    normalized = str(value).strip().upper()
    if normalized not in PLAN_STATUSES:
        raise ValueError(
            f"Unknown plan status '{value}'. Allowed: {', '.join(PLAN_STATUSES)}."
        )
    return normalized


def validate_billing_cycle(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    normalized = str(value).strip().upper()
    if normalized not in BILLING_CYCLES:
        raise ValueError(
            f"Unknown billing cycle '{value}'. Allowed: {', '.join(BILLING_CYCLES)}."
        )
    return normalized


def validate_subscription_status(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    normalized = str(value).strip().upper()
    if normalized not in SUBSCRIPTION_STATUSES:
        raise ValueError(
            "Unknown subscription status "
            f"'{value}'. Allowed: {', '.join(SUBSCRIPTION_STATUSES)}."
        )
    return normalized


def normalize_module_keys(keys: Optional[Iterable[str]]) -> List[str]:
    result: List[str] = []
    seen = set()
    for raw in keys or []:
        key = str(raw).strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(key)
    return result


def validate_module_keys(db: Session, keys: Sequence[str]) -> List[str]:
    normalized = normalize_module_keys(keys)
    known = known_module_keys(db)
    unknown = [key for key in normalized if key not in known]
    if unknown:
        raise ValueError(
            "Unknown module key(s): " + ", ".join(unknown)
        )
    return normalized


def period_end(start: datetime, billing_cycle: str) -> Optional[datetime]:
    if billing_cycle == BILLING_CYCLE_MONTHLY:
        return start + timedelta(days=30)
    if billing_cycle == BILLING_CYCLE_YEARLY:
        return start + timedelta(days=365)
    return None


def sync_company_status(
    company: PlatformCompany, subscription: PlatformSubscription
) -> None:
    """Mirror the current subscription lifecycle onto the company registry."""
    if company.status == COMPANY_STATUS_DEACTIVATED:
        return
    if subscription.status == SUBSCRIPTION_STATUS_TRIAL:
        company.status = COMPANY_STATUS_TRIAL
    elif subscription.status == SUBSCRIPTION_STATUS_ACTIVE:
        company.status = COMPANY_STATUS_ACTIVE
    elif subscription.status in (
        SUBSCRIPTION_STATUS_PAST_DUE,
        SUBSCRIPTION_STATUS_SUSPENDED,
    ):
        company.status = COMPANY_STATUS_SUSPENDED
    elif subscription.status in (
        SUBSCRIPTION_STATUS_CANCELLED,
        SUBSCRIPTION_STATUS_EXPIRED,
    ):
        company.status = COMPANY_STATUS_EXPIRED
    company.is_active = company.status in (
        COMPANY_STATUS_TRIAL,
        COMPANY_STATUS_ACTIVE,
    )


def create_subscription_record(
    db: Session,
    company: PlatformCompany,
    plan: Optional[PlatformPlan],
    *,
    subscription_status: Optional[str] = None,
    billing_cycle: Optional[str] = None,
    currency: Optional[str] = None,
    amount: Optional[float] = None,
    trial_start: Optional[datetime] = None,
    trial_end: Optional[datetime] = None,
    start_date: Optional[datetime] = None,
    current_period_start: Optional[datetime] = None,
    current_period_end: Optional[datetime] = None,
    notes: Optional[str] = None,
) -> PlatformSubscription:
    now = datetime.utcnow()

    if plan is not None:
        billing_cycle = billing_cycle or plan.billing_cycle
        currency = currency or plan.currency
        if amount is None and plan.base_price is not None:
            amount = float(plan.base_price)
        if subscription_status is None:
            has_trial = bool(plan.trial_days and plan.trial_days > 0)
            subscription_status = (
                SUBSCRIPTION_STATUS_TRIAL
                if has_trial
                else SUBSCRIPTION_STATUS_ACTIVE
            )
    else:
        billing_cycle = billing_cycle or BILLING_CYCLE_MONTHLY
        currency = currency or "INR"
        subscription_status = subscription_status or SUBSCRIPTION_STATUS_ACTIVE

    subscription_status = validate_subscription_status(subscription_status)
    billing_cycle = validate_billing_cycle(billing_cycle)

    if subscription_status == SUBSCRIPTION_STATUS_TRIAL:
        trial_start = trial_start or now
        if trial_end is None and plan is not None and plan.trial_days:
            trial_end = trial_start + timedelta(days=int(plan.trial_days))
        current_period_start = current_period_start or trial_start
        current_period_end = current_period_end or trial_end
    elif subscription_status == SUBSCRIPTION_STATUS_ACTIVE:
        start_date = start_date or now
        current_period_start = current_period_start or start_date
        if current_period_end is None:
            current_period_end = period_end(current_period_start, billing_cycle)

    subscription = PlatformSubscription(
        company_id=company.id,
        plan_id=plan.id if plan is not None else None,
        subscription_number=next_subscription_number(db),
        status=subscription_status,
        billing_cycle=billing_cycle,
        currency=(currency or "INR").strip().upper()[:10],
        amount=amount,
        trial_start=trial_start,
        trial_end=trial_end,
        start_date=start_date,
        current_period_start=current_period_start,
        current_period_end=current_period_end,
        notes=notes,
    )
    db.add(subscription)
    db.flush()
    sync_company_status(company, subscription)
    invalidate_entitlement_cache(db)
    return subscription


def create_initial_admin(
    db: Session,
    company: PlatformCompany,
    *,
    name: str,
    username: str,
    email: str,
    password: Optional[str] = None,
    phone: Optional[str] = None,
) -> Tuple[User, Employee, Optional[str]]:
    """Create the first company Admin login inside the new tenant.

    Returns ``(user, employee, generated_password)``. The generated password is
    returned exactly once so the Super Admin can hand it to the company; it is
    never stored in plaintext or written to the audit log.
    """
    normalized_username = (username or "").strip().lower()
    normalized_email = (email or "").strip().lower()
    if not normalized_username:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Admin username is required.",
        )
    if not normalized_email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Admin email is required.",
        )

    # The platform session is unscoped, so these are global uniqueness checks.
    # The CRM schema still has global unique constraints in Phase 4; failing
    # here with a clear 409 is safer than a raw database error.
    if db.query(User.id).filter(User.username == normalized_username).first():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Username '{normalized_username}' is already in use.",
        )
    if (
        db.query(Employee.id)
        .filter(Employee.email == normalized_email)
        .first()
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Email '{normalized_email}' is already in use.",
        )

    generated_password = None
    if password is None:
        generated_password = f"Wa!{secrets.token_urlsafe(9)}"
        password = generated_password
    if len(password) < 8:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The initial admin password must be at least 8 characters.",
        )

    user = User(
        tenant_id=company.tenant_id,
        username=normalized_username,
        hashed_password=hash_password(password),
        role="ADMIN",
        department="ADMIN",
        reporting_manager_id=None,
        is_active=True,
        created_at=datetime.utcnow(),
    )
    db.add(user)
    db.flush()

    employee = Employee(
        tenant_id=company.tenant_id,
        user_id=user.id,
        manager_id=None,
        reporting_manager_id=None,
        department="ADMIN",
        name=(name or normalized_username).strip()[:100],
        email=normalized_email,
        phone=phone,
        username=normalized_username,
        role="ADMIN",
        status="ACTIVE",
        created_at=datetime.utcnow(),
    )
    db.add(employee)
    db.flush()
    return user, employee, generated_password


def replace_company_module_overrides(
    db: Session,
    company: PlatformCompany,
    modules: Iterable[Tuple[str, bool]],
) -> List[PlatformCompanyModule]:
    """Replace the explicit overrides for one company.

    Passing an empty sequence removes every override, so the company inherits
    its plan again.
    """
    incoming = {}
    for module_key, is_enabled in modules:
        key = str(module_key).strip().lower()
        if key:
            incoming[key] = bool(is_enabled)
    validate_module_keys(db, list(incoming.keys()))

    existing = {
        row.module_key: row
        for row in db.query(PlatformCompanyModule)
        .filter(PlatformCompanyModule.company_id == company.id)
        .all()
    }
    now = datetime.utcnow()

    for key, row in existing.items():
        if key not in incoming:
            db.delete(row)

    result: List[PlatformCompanyModule] = []
    for key, is_enabled in incoming.items():
        row = existing.get(key)
        if row is None:
            row = PlatformCompanyModule(
                company_id=company.id,
                module_key=key,
            )
            db.add(row)
        row.is_enabled = is_enabled
        row.source = "OVERRIDE"
        row.enabled_at = now if is_enabled else row.enabled_at
        row.disabled_at = None if is_enabled else now
        result.append(row)

    db.flush()
    invalidate_entitlement_cache(db)
    return result


def set_company_module_override(
    db: Session, company: PlatformCompany, module_key: str, is_enabled: bool
) -> PlatformCompanyModule:
    """Create or update one explicit module override."""
    key = str(module_key).strip().lower()
    validate_module_keys(db, [key])
    row = (
        db.query(PlatformCompanyModule)
        .filter(
            PlatformCompanyModule.company_id == company.id,
            PlatformCompanyModule.module_key == key,
        )
        .first()
    )
    now = datetime.utcnow()
    if row is None:
        row = PlatformCompanyModule(
            company_id=company.id,
            module_key=key,
        )
        db.add(row)
    row.is_enabled = bool(is_enabled)
    row.source = "OVERRIDE"
    row.enabled_at = now if is_enabled else row.enabled_at
    row.disabled_at = None if is_enabled else now
    db.flush()
    invalidate_entitlement_cache(db)
    return row


def delete_company_module_override(
    db: Session, company: PlatformCompany, module_key: str
) -> bool:
    row = (
        db.query(PlatformCompanyModule)
        .filter(
            PlatformCompanyModule.company_id == company.id,
            PlatformCompanyModule.module_key == module_key.strip().lower(),
        )
        .first()
    )
    if row is None:
        return False
    db.delete(row)
    db.flush()
    invalidate_entitlement_cache(db)
    return True
