"""Sales Lead workspace, Sales hierarchy and unified Sales activity service.

Everything in this module is scoped from the authenticated database identity,
never from client-supplied role labels.  The supported hierarchy is:

    Admin -> Sales Manager -> Sales Lead -> Sales Executive

Sales Leads are strictly limited to themselves and the Sales employees that
report to them.  Sales Managers see their own branch (including unassigned
non-BD Sales leads).  Admin-level callers of the Sales workspace see the full
Sales roster.  Support, Finance, Business Development and Administration
departments never enter these scopes.
"""

from __future__ import annotations

import calendar
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from fastapi import HTTPException, status
from sqlalchemy import and_, false, func, or_, select
from sqlalchemy.orm import Session

from models.activity import LeadActivity, _sanitize_activity_description
from models.audit_log import AuditLog
from models.call_log import CallLog
from models.call_note import CallNote
from models.employee import Employee
from models.followup import Followup
from models.lead import Lead, LeadAssignment, LeadStatusHistory
from models.quotation import Quotation
from models.sales_target import SalesTarget
from models.user import User
from services.activity_visibility_service import (
    apply_activity_visibility_filter,
    apply_admin_activity_department_filter,
)
from services.business_development_service import (
    apply_lead_department_scope,
    employee_is_bd,
)
from services.department_service import (
    employee_department,
    get_department_employee_ids,
)
from services.followup_visibility_service import (
    apply_admin_followup_department_filter,
    apply_followup_visibility_filter,
)
from services.hierarchy_service import (
    DEPT_SALES,
    ROLE_ADMIN,
    ROLE_BD_EXECUTIVE,
    ROLE_BD_MANAGER,
    ROLE_SALES_EXECUTIVE,
    ROLE_SALES_LEAD,
    ROLE_SALES_MANAGER,
    ROLE_SUPPORT_EXECUTIVE,
    ROLE_SUPPORT_MANAGER,
    _HierarchyGraph,
    get_department_for_role,
    get_employee_team_ids,
    get_sales_hierarchy_team_employee_ids,
    get_team_employee_ids_from_user,
    normalize_department,
    normalize_role,
    resolve_sales_hierarchy_role,
    resolve_sales_lead_filter_scope,
)
from services.revenue_service import RevenueService
from utils.lead_status import (
    CONTACTED_LEAD_STATUSES,
    CONTACTED_LEAD_STATUS_TOKENS,
    is_contacted_lead_status,
    normalize_lead_status,
)
from utils.timezone import get_ist_now, iso_utc

IST = timezone(timedelta(hours=5, minutes=30))

SALES_DEPARTMENT = DEPT_SALES
HIERARCHY_ROLE_RANK = {
    ROLE_ADMIN: 4,
    ROLE_SALES_MANAGER: 3,
    ROLE_SALES_LEAD: 2,
    ROLE_SALES_EXECUTIVE: 1,
}
ROLE_LABELS = {
    ROLE_ADMIN: "Administrator",
    ROLE_SALES_MANAGER: "Sales Manager",
    ROLE_SALES_LEAD: "Sales Lead",
    ROLE_SALES_EXECUTIVE: "Sales Executive",
}
_ADMIN_RAW_ROLES = {"ADMIN", "SUPERADMIN"}
_ALLOWED_SALES_CANONICAL_ROLES = {
    ROLE_SALES_MANAGER,
    ROLE_SALES_LEAD,
    ROLE_SALES_EXECUTIVE,
}
_NON_SALES_CANONICAL_ROLES = {
    ROLE_SUPPORT_MANAGER,
    ROLE_SUPPORT_EXECUTIVE,
    "SUPPORT",
    "FINANCE",
    "FINANCE_MANAGER",
    "FINANCE_EXECUTIVE",
    "ACCOUNTS",
    ROLE_BD_MANAGER,
    ROLE_BD_EXECUTIVE,
    "BD",
    "META_REVIEWER",
    "ADMINISTRATION",
}

# Lead status token groups (punctuation/spacing folded to underscores).
NEW_LEAD_STATUS_TOKENS = {"NEW", "NEW_LEAD"}
WON_LEAD_STATUS_TOKENS = {
    "WON",
    "CONVERTED",
    "CLOSED_WON",
    "CONVERTED_TO_SUPPORT",
    "PENDING_ONBOARDING",
    "ONBOARDING_IN_PROGRESS",
    "COMPLETED_ONBOARDING",
}
CONVERTED_LEAD_STATUS_TOKENS = set(WON_LEAD_STATUS_TOKENS)
INTERESTED_LEAD_STATUS_TOKENS = {
    "INTERESTED",
    "QUALIFIED",
    "TRIAL",
    "TRIAL_LEAD",
    "DEMO",
    "DEMO_MEETING",
    "PROPOSAL_SENT",
    "NEGOTIATION",
    "PENDING_ONBOARDING",
    "ONBOARDING_IN_PROGRESS",
    "COMPLETED_ONBOARDING",
    "WON",
    "CONVERTED",
    "CLOSED_WON",
    "CONVERTED_TO_SUPPORT",
}
LOST_LEAD_STATUS_TOKENS = {
    "LOST",
    "LOST_LEAD",
    "NOT_INTERESTED",
    "JUNK",
    "SPAM",
    "INVALID",
    "DEAD",
    "DROPPED",
}

CONNECTED_CALL_STATUSES = {"ANSWERED", "COMPLETED", "CONNECTED"}
MISSED_CALL_STATUSES = {
    "MISSED",
    "NO_ANSWER",
    "NOANSWER",
    "NO_ANSWERED",
    "UNANSWERED",
    "MISSED_CALL",
}
FAILED_CALL_STATUSES = {
    "FAILED",
    "BUSY",
    "CANCEL",
    "CANCELLED",
    "ERROR",
    "REJECTED",
    "ABORTED",
}

ACTIVITY_PROXIMITY_SECONDS = 300
_STATUS_ARROW_RE = re.compile(r"\s*(?:->|→|=>)\s*")


# ---------------------------------------------------------------------------
# Dataclasses and small helpers
# ---------------------------------------------------------------------------
@dataclass
class SalesActor:
    user: User
    employee: Optional[Employee]
    role: str
    department: str
    raw_roles: List[str] = field(default_factory=list)
    own_employee_id: Optional[int] = None
    name: str = ""
    username: str = ""


@dataclass
class SalesScope:
    actor: SalesActor
    scope_ids: List[int]
    member_ids: List[int]
    include_unassigned: bool
    roster_ids: List[int]
    role: str
    department: str = SALES_DEPARTMENT

    @property
    def own_employee_id(self) -> Optional[int]:
        return self.actor.own_employee_id


def _token(value: Optional[str]) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", str(value or "").strip().upper()).strip("_")


def status_token(value: Optional[str]) -> str:
    """Canonical status token shared with Team Insights style comparisons."""
    return _token(value)


def canonical_role_label(role: Optional[str]) -> str:
    norm = normalize_role(role)
    return ROLE_LABELS.get(norm, (role or "Employee").replace("_", " ").title())


def employee_code(employee_id: Optional[int]) -> Optional[str]:
    if not employee_id:
        return None
    return f"EMP-{int(employee_id):04d}"


def _iso_ist(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    if getattr(value, "tzinfo", None) is not None:
        return value.astimezone(IST).isoformat()
    return value.replace(tzinfo=IST).isoformat()


def _as_naive(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if getattr(value, "tzinfo", None) is not None:
        return value.replace(tzinfo=None)
    return value


def _http_error(status_code: int, detail: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail=detail)


def _deny(detail: str = "Access forbidden: Sales Lead workspace is available only to authorized Sales roles.") -> None:
    raise _http_error(status.HTTP_403_FORBIDDEN, detail)


def _sales_employee_ids(db: Session) -> List[int]:
    return [emp.id for emp in _sales_roster(db)]


def _sales_roster(db: Session) -> List[Employee]:
    """All active/non-active Sales Department employees, excluding Admin/BD.

    Sales roster membership is determined from the immutable Employee record:
    effective department must be SALES and the canonical role must not be
    Admin.  Business Development is always excluded even if a stale
    department label says SALES.
    """
    roster: List[Employee] = []
    for employee in db.query(Employee).order_by(Employee.id.asc()).all():
        if employee_is_bd(employee):
            continue
        raw_role = (employee.role or "").strip().upper()
        if raw_role in _ADMIN_RAW_ROLES:
            continue
        if normalize_role(employee.role) == ROLE_ADMIN:
            continue
        if employee_department(employee) != SALES_DEPARTMENT:
            continue
        roster.append(employee)
    return roster


def _resolve_effective_department(user: User, employee: Optional[Employee]) -> str:
    """Explicit Employee.department -> User.department -> role-derived."""
    if employee is not None:
        explicit_emp_dept = normalize_department(getattr(employee, "department", None))
        if explicit_emp_dept:
            return explicit_emp_dept
    explicit_user_dept = normalize_department(getattr(user, "department", None))
    if explicit_user_dept:
        return explicit_user_dept
    role_for_fallback = (
        getattr(employee, "role", None) if employee is not None else None
    ) or getattr(user, "role", None)
    return normalize_department(get_department_for_role(role_for_fallback)) or DEPT_SALES


def _canonical_role_priority(raw_roles: Iterable[str]) -> Tuple[str, List[str]]:
    canonical: List[str] = []
    for role in raw_roles:
        norm = normalize_role(role)
        if norm in (ROLE_ADMIN, ROLE_SALES_MANAGER, ROLE_SALES_LEAD, ROLE_SALES_EXECUTIVE):
            if norm not in canonical:
                canonical.append(norm)
    best = max(canonical, key=lambda r: HIERARCHY_ROLE_RANK.get(r, 0), default="")
    return best, canonical


def resolve_sales_actor(user: User, db: Session) -> SalesActor:
    """Resolve and authorize the Sales workspace actor from DB identity."""
    if user is None:
        _deny("Authentication required.")
    employee = db.query(Employee).filter(Employee.user_id == user.id).first()

    user_role = (getattr(user, "role", None) or "").strip().upper()
    emp_role = (getattr(employee, "role", None) or "").strip().upper() if employee else ""
    raw_roles = [r for r in (user_role, emp_role) if r]

    # Admin always wins role priority and is allowed regardless of department.
    if any(role in _ADMIN_RAW_ROLES for role in raw_roles):
        return SalesActor(
            user=user,
            employee=employee,
            role=ROLE_ADMIN,
            department=normalize_department(getattr(user, "department", None))
            or _resolve_effective_department(user, employee)
            or "ADMINISTRATION",
            raw_roles=raw_roles,
            own_employee_id=employee.id if employee else None,
            name=(employee.name if employee else None) or getattr(user, "username", ""),
            username=getattr(user, "username", ""),
        )

    effective_department = _resolve_effective_department(user, employee)
    if effective_department != SALES_DEPARTMENT:
        _deny(
            "Access forbidden: only the Sales department can use the Sales Lead workspace."
        )

    canonical_roles: List[str] = []
    for role in raw_roles:
        raw_token = (role or "").strip().upper()
        if raw_token in _NON_SALES_CANONICAL_ROLES or raw_token in _ADMIN_RAW_ROLES:
            _deny(
                "Access forbidden: this account role is not part of the Sales hierarchy."
            )
        norm = normalize_role(role)
        if norm == ROLE_ADMIN:
            _deny(
                "Access forbidden: this account role is not part of the Sales hierarchy."
            )
        if norm not in _ALLOWED_SALES_CANONICAL_ROLES:
            _deny(
                "Access forbidden: this account role is not part of the Sales hierarchy."
            )
        if norm not in canonical_roles:
            canonical_roles.append(norm)

    if not canonical_roles:
        _deny("Access forbidden: a Sales role is required.")

    best_role = max(
        canonical_roles, key=lambda r: HIERARCHY_ROLE_RANK.get(r, 0), default=""
    )
    if best_role not in _ALLOWED_SALES_CANONICAL_ROLES:
        _deny("Access forbidden: a Sales role is required.")

    return SalesActor(
        user=user,
        employee=employee,
        role=best_role,
        department=SALES_DEPARTMENT,
        raw_roles=raw_roles,
        own_employee_id=employee.id if employee else None,
        name=(employee.name if employee else None) or getattr(user, "username", ""),
        username=getattr(user, "username", ""),
    )


def _team_employee_ids_for_actor(actor: SalesActor, db: Session) -> Set[int]:
    if actor.role == ROLE_ADMIN:
        return {emp.id for emp in _sales_roster(db)}
    team_ids = set(get_team_employee_ids_from_user(actor.user, db))
    if actor.own_employee_id:
        team_ids.add(actor.own_employee_id)
    if actor.employee is not None:
        team_ids.add(actor.employee.id)
    return team_ids


def resolve_sales_scope(actor: SalesActor, db: Session) -> SalesScope:
    roster = _sales_roster(db)
    roster_ids = [emp.id for emp in roster]
    roster_set = set(roster_ids)
    own_emp_id = actor.own_employee_id

    if actor.role == ROLE_ADMIN:
        scope_ids = list(roster_ids)
        include_unassigned = True
    elif actor.role == ROLE_SALES_MANAGER:
        scope_ids = sorted(_team_employee_ids_for_actor(actor, db) & roster_set)
        include_unassigned = True
    elif actor.role == ROLE_SALES_LEAD:
        scope_ids = sorted(_team_employee_ids_for_actor(actor, db) & roster_set)
        include_unassigned = False
    else:  # Sales Executive
        scope_ids = [own_emp_id] if own_emp_id in roster_set else []
        include_unassigned = False

    member_ids = [emp_id for emp_id in scope_ids if emp_id != own_emp_id]
    return SalesScope(
        actor=actor,
        scope_ids=scope_ids,
        member_ids=member_ids,
        include_unassigned=include_unassigned,
        roster_ids=roster_ids,
        role=actor.role,
        department=SALES_DEPARTMENT,
    )


def get_sales_scope(user: User, db: Session) -> SalesScope:
    actor = resolve_sales_actor(user, db)
    return resolve_sales_scope(actor, db)


def require_dashboard_access(actor: SalesActor) -> None:
    if actor.role not in (ROLE_ADMIN, ROLE_SALES_MANAGER, ROLE_SALES_LEAD):
        _deny(
            "Access forbidden: the Sales Lead dashboard is available to Admins, Sales Managers and Sales Leads."
        )


def require_hierarchy_access(actor: SalesActor) -> None:
    if actor.role not in (ROLE_ADMIN, ROLE_SALES_MANAGER):
        _deny(
            "Access forbidden: Sales hierarchy views are available only to Admins and Sales Managers."
        )


# ---------------------------------------------------------------------------
# Period parser
# ---------------------------------------------------------------------------
def _parse_date_strict(value: Optional[str], label: str) -> Optional[date]:
    if value is None:
        return None
    cleaned = str(value).strip()
    if not cleaned:
        return None
    try:
        return datetime.strptime(cleaned, "%Y-%m-%d").date()
    except ValueError:
        raise _http_error(
            status.HTTP_400_BAD_REQUEST,
            f"Invalid {label}. Expected YYYY-MM-DD.",
        )


def _add_months(dt: datetime, months: int) -> datetime:
    total = dt.year * 12 + (dt.month - 1) + months
    year = total // 12
    month = total % 12 + 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def resolve_period(
    period_type: Optional[str] = None,
    period_year: Optional[int] = None,
    period_month: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> Dict[str, Any]:
    """Resolve revenue/target period bounds and optional operational range.

    Revenue and target achievement use the half-open period bounds
    ``[period_start, period_end)``.  Optional explicit ``start_date`` /
    ``end_date`` (inclusive calendar dates) drive operational counts and the
    activity stream; when omitted, operational counts are all-time.
    """
    now_ist = get_ist_now()
    p_type = str(period_type or "monthly").strip().lower()
    if p_type not in ("monthly", "quarterly", "yearly"):
        raise _http_error(
            status.HTTP_400_BAD_REQUEST,
            "Invalid period_type. Must be monthly, quarterly, or yearly.",
        )

    year = int(period_year) if period_year is not None else now_ist.year
    if year < 1970 or year > 9999:
        raise _http_error(status.HTTP_400_BAD_REQUEST, "Invalid period_year.")

    if p_type == "monthly":
        month = int(period_month) if period_month is not None else now_ist.month
        if month < 1 or month > 12:
            raise _http_error(
                status.HTTP_400_BAD_REQUEST,
                "Invalid period_month for monthly period (1-12).",
            )
        period_start = datetime(year, month, 1)
        period_end = _add_months(period_start, 1)
        effective_period_month: Optional[int] = month
    elif p_type == "quarterly":
        quarter = int(period_month) if period_month is not None else ((now_ist.month - 1) // 3 + 1)
        if quarter < 1 or quarter > 4:
            raise _http_error(
                status.HTTP_400_BAD_REQUEST,
                "Invalid period_month for quarterly period (quarter 1-4).",
            )
        start_month = (quarter - 1) * 3 + 1
        period_start = datetime(year, start_month, 1)
        period_end = _add_months(period_start, 3)
        effective_period_month = quarter
    else:
        period_start = datetime(year, 1, 1)
        period_end = datetime(year + 1, 1, 1)
        effective_period_month = None

    start_dt = _parse_date_strict(start_date, "start_date")
    end_dt = _parse_date_strict(end_date, "end_date")
    if start_dt and end_dt and start_dt > end_dt:
        raise _http_error(
            status.HTTP_400_BAD_REQUEST,
            "start_date cannot be after end_date.",
        )

    operational_start = datetime.combine(start_dt, time.min) if start_dt else None
    operational_end = (
        datetime.combine(end_dt + timedelta(days=1), time.min) if end_dt else None
    )

    return {
        "period_type": p_type,
        "period_year": year,
        "period_month": effective_period_month,
        "period_start": period_start,
        "period_end": period_end,
        "start_date": start_dt.isoformat() if start_dt else None,
        "end_date": end_dt.isoformat() if end_dt else None,
        "start_dt": operational_start,
        "end_dt": operational_end,
        "operational_start": operational_start,
        "operational_end": operational_end,
        "label": _period_label(p_type, year, effective_period_month),
    }


def _period_label(period_type: str, year: int, period_month: Optional[int]) -> str:
    months = [
        "Jan", "Feb", "Mar", "Apr", "May", "Jun",
        "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
    ]
    if period_type == "monthly" and period_month:
        return f"{months[period_month - 1]} {year}"
    if period_type == "quarterly" and period_month:
        return f"Q{period_month} {year}"
    return str(year)


def public_period(period: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "period_type": period["period_type"],
        "period_year": period["period_year"],
        "period_month": period["period_month"],
        "start_date": period["period_start"].date().isoformat(),
        "end_date": (period["period_end"] - timedelta(days=1)).date().isoformat(),
        "period_start": period["period_start"].isoformat(),
        "period_end": period["period_end"].isoformat(),
        "operational_start_date": period.get("start_date"),
        "operational_end_date": period.get("end_date"),
        "label": period.get("label"),
    }


# ---------------------------------------------------------------------------
# Scoped query helpers
# ---------------------------------------------------------------------------
def _apply_lead_assignment_scope(query, scope: SalesScope):
    assigned_conditions = []
    if scope.scope_ids:
        assigned_conditions.append(Lead.assigned_to.in_(scope.scope_ids))
    if scope.include_unassigned:
        assigned_conditions.append(Lead.assigned_to.is_(None))
    if not assigned_conditions:
        return query.filter(false())
    return query.filter(or_(*assigned_conditions))


def scoped_lead_query(db: Session, scope: SalesScope):
    """Lead query restricted to the actor's Sales scope (never BD)."""
    query = apply_lead_department_scope(db.query(Lead), scope.actor.user, db)
    return _apply_lead_assignment_scope(query, scope)


def _scoped_lead_id_subquery(db: Session, scope: SalesScope):
    base = apply_lead_department_scope(
        select(Lead.id).select_from(Lead), scope.actor.user, db
    )
    conditions = []
    if scope.scope_ids:
        conditions.append(Lead.assigned_to.in_(scope.scope_ids))
    if scope.include_unassigned:
        conditions.append(Lead.assigned_to.is_(None))
    if not conditions:
        return base.where(false())
    return base.where(or_(*conditions))


def _apply_lead_operational_dates(query, period: Optional[Dict[str, Any]]):
    if not period:
        return query
    start_dt = period.get("start_dt")
    end_dt = period.get("end_dt")
    if start_dt is not None:
        query = query.filter(Lead.created_at >= start_dt)
    if end_dt is not None:
        query = query.filter(Lead.created_at < end_dt)
    return query


def _non_bd_call_clause():
    bd_lead_ids = select(Lead.id).where(
        Lead.department_id == "BUSINESS_DEVELOPMENT"
    )
    return or_(
        CallLog.lead_id.is_(None),
        ~CallLog.lead_id.in_(bd_lead_ids),
    )


def scoped_call_query(
    db: Session,
    scope: SalesScope,
    period: Optional[Dict[str, Any]] = None,
    apply_dates: bool = True,
):
    query = db.query(CallLog).filter(_non_bd_call_clause())
    if scope.scope_ids:
        query = query.filter(CallLog.employee_id.in_(scope.scope_ids))
    else:
        return query.filter(false())
    if apply_dates and period:
        start_dt = period.get("start_dt")
        end_dt = period.get("end_dt")
        if start_dt is not None:
            query = query.filter(CallLog.created_at >= start_dt)
        if end_dt is not None:
            query = query.filter(CallLog.created_at < end_dt)
    return query


def scoped_followup_query(
    db: Session,
    scope: SalesScope,
    period: Optional[Dict[str, Any]] = None,
    *,
    apply_followup_date_filter: bool = False,
    pending_only: bool = False,
):
    query = (
        db.query(Followup)
        .join(Lead, Followup.lead_id == Lead.id)
        .filter(
            Followup.lead_id.in_(_scoped_lead_id_subquery(db, scope)),
        )
    )
    if scope.scope_ids:
        query = query.filter(Followup.assigned_to.in_(scope.scope_ids))
    else:
        return query.filter(false())

    query = apply_followup_visibility_filter(query, scope.actor.user, db)
    query = apply_admin_followup_department_filter(query, db, SALES_DEPARTMENT)

    if pending_only:
        query = query.filter(func.lower(Followup.status) == "pending")

    if apply_followup_date_filter and period:
        start_date = period.get("start_date")
        end_date = period.get("end_date")
        if start_date:
            query = query.filter(Followup.followup_date >= date.fromisoformat(start_date))
        if end_date:
            query = query.filter(Followup.followup_date <= date.fromisoformat(end_date))
    return query


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------
ADDITIVE_METRIC_KEYS = (
    "assigned_leads",
    "total_leads",
    "new_leads",
    "contacted_leads",
    "interested_leads",
    "won_leads",
    "lost_leads",
    "total_calls",
    "connected_calls",
    "answered_calls",
    "missed_calls",
    "failed_calls",
    "total_call_duration_seconds",
    "connected_call_duration_seconds",
    "pending_followups",
    "overdue_followups",
    "today_followups",
    "completed_followups",
    "total_followups",
    "converted_deals",
    "revenue",
    "collected_revenue",
    "target_amount",
)
INTEGER_METRIC_KEYS = {
    "assigned_leads",
    "total_leads",
    "new_leads",
    "contacted_leads",
    "interested_leads",
    "won_leads",
    "lost_leads",
    "total_calls",
    "connected_calls",
    "answered_calls",
    "missed_calls",
    "failed_calls",
    "total_call_duration_seconds",
    "connected_call_duration_seconds",
    "pending_followups",
    "overdue_followups",
    "today_followups",
    "completed_followups",
    "total_followups",
    "converted_deals",
}


def _empty_metrics() -> Dict[str, Any]:
    metrics: Dict[str, Any] = {}
    for key in ADDITIVE_METRIC_KEYS:
        metrics[key] = 0 if key in INTEGER_METRIC_KEYS else 0.0
    metrics.update(
        {
            "remaining_target": 0.0,
            "achievement_percentage": 0.0,
            "conversion_rate": 0.0,
        }
    )
    return metrics


def _finalize_metrics(metrics: Dict[str, Any]) -> Dict[str, Any]:
    target = float(metrics.get("target_amount") or 0.0)
    revenue = float(metrics.get("revenue") or 0.0)
    collected = float(metrics.get("collected_revenue") or 0.0)
    total_leads = int(metrics.get("total_leads") or 0)
    converted = int(metrics.get("converted_deals") or 0)
    metrics["revenue"] = round(revenue, 2)
    metrics["collected_revenue"] = round(collected, 2)
    metrics["target_amount"] = round(target, 2)
    metrics["remaining_target"] = round(max(0.0, target - revenue), 2)
    metrics["achievement_percentage"] = (
        round((revenue / target) * 100.0, 1) if target > 0 else 0.0
    )
    metrics["conversion_rate"] = (
        round((converted / total_leads) * 100.0, 1) if total_leads > 0 else 0.0
    )
    metrics["completed_calls"] = int(metrics.get("connected_calls") or 0)
    metrics["assigned_leads"] = int(metrics.get("total_leads") or 0)
    return metrics


def combine_metrics(items: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    total = _empty_metrics()
    for item in items:
        if not item:
            continue
        for key in ADDITIVE_METRIC_KEYS:
            if key in INTEGER_METRIC_KEYS:
                total[key] = int(total.get(key) or 0) + int(item.get(key) or 0)
            else:
                total[key] = float(total.get(key) or 0.0) + float(item.get(key) or 0.0)
    total["assigned_leads"] = int(total.get("total_leads") or 0)
    return _finalize_metrics(total)


def _load_period_targets(
    db: Session, employee_ids: Sequence[int], period: Dict[str, Any]
) -> Dict[int, float]:
    ids = list({int(eid) for eid in employee_ids if eid})
    if not ids:
        return {}
    query = db.query(SalesTarget).filter(
        SalesTarget.employee_id.in_(ids),
        SalesTarget.period_type == period["period_type"],
        SalesTarget.period_year == period["period_year"],
    )
    if period.get("period_month") is None:
        query = query.filter(SalesTarget.period_month.is_(None))
    else:
        query = query.filter(SalesTarget.period_month == period["period_month"])
    rows = query.order_by(SalesTarget.id.desc()).all()
    targets: Dict[int, float] = {}
    for row in rows:
        if row.employee_id not in targets:
            targets[row.employee_id] = float(row.target_amount or 0.0)
    return targets


def _collect_metrics_buckets(
    db: Session, scope: SalesScope, period: Dict[str, Any]
) -> Dict[str, Any]:
    """Compute per-employee, unassigned and overall metrics for a scope."""
    scope_ids = list(scope.scope_ids)
    facts: Dict[int, Dict[str, Any]] = {
        emp_id: _empty_metrics() for emp_id in scope_ids
    }
    unassigned = _empty_metrics()
    member_set = set(scope_ids)

    # Leads -------------------------------------------------------------
    lead_query = _apply_lead_operational_dates(
        scoped_lead_query(db, scope), period
    )
    lead_rows = (
        lead_query.with_entities(Lead.id, Lead.status, Lead.assigned_to).all()
    )
    lead_ids = [row[0] for row in lead_rows]
    called_lead_ids: Set[int] = set()
    if lead_ids:
        called_lead_ids = {
            row[0]
            for row in db.query(CallLog.lead_id)
            .filter(CallLog.lead_id.in_(lead_ids))
            .distinct()
            .all()
            if row[0] is not None
        }
    for lead_id, status, assigned_to in lead_rows:
        if assigned_to is None:
            bucket = unassigned if scope.include_unassigned else None
        else:
            bucket = facts.get(assigned_to)
        if bucket is None:
            continue
        token = status_token(status)
        bucket["total_leads"] += 1
        if token in NEW_LEAD_STATUS_TOKENS:
            bucket["new_leads"] += 1
        if (
            token in CONTACTED_LEAD_STATUS_TOKENS
            or is_contacted_lead_status(status)
            or lead_id in called_lead_ids
        ):
            bucket["contacted_leads"] += 1
        if token in INTERESTED_LEAD_STATUS_TOKENS:
            bucket["interested_leads"] += 1
        if token in WON_LEAD_STATUS_TOKENS:
            bucket["won_leads"] += 1
        if token in LOST_LEAD_STATUS_TOKENS:
            bucket["lost_leads"] += 1

    # Calls -------------------------------------------------------------
    call_query = scoped_call_query(db, scope, period, apply_dates=True)
    for emp_id, call_status, duration in call_query.with_entities(
        CallLog.employee_id, CallLog.call_status, CallLog.duration_seconds
    ).all():
        bucket = facts.get(emp_id)
        if bucket is None:
            continue
        duration_int = int(duration or 0)
        token = status_token(call_status)
        bucket["total_calls"] += 1
        bucket["total_call_duration_seconds"] += duration_int
        if token in CONNECTED_CALL_STATUSES:
            bucket["answered_calls"] += 1
            if duration_int > 0:
                bucket["connected_calls"] += 1
                bucket["connected_call_duration_seconds"] += duration_int
        if token in MISSED_CALL_STATUSES:
            bucket["missed_calls"] += 1
        if token in FAILED_CALL_STATUSES:
            bucket["failed_calls"] += 1

    # Follow-ups --------------------------------------------------------
    followup_query = scoped_followup_query(
        db, scope, period, apply_followup_date_filter=True
    )
    today = get_ist_now().date()
    for assigned_to, f_status, f_date in followup_query.with_entities(
        Followup.assigned_to, Followup.status, Followup.followup_date
    ).all():
        bucket = facts.get(assigned_to)
        if bucket is None:
            continue
        status_lower = (f_status or "").strip().lower()
        bucket["total_followups"] += 1
        if status_lower == "completed":
            bucket["completed_followups"] += 1
            continue
        if status_lower != "pending":
            continue
        bucket["pending_followups"] += 1
        if f_date is not None and f_date < today:
            bucket["overdue_followups"] += 1
        if f_date is not None and f_date == today:
            bucket["today_followups"] += 1

    # Revenue & targets -------------------------------------------------
    revenue_summary = RevenueService.get_sales_summary(
        db=db,
        start_date=period["period_start"],
        end_date=period["period_end"],
        employee_ids_filter=scope_ids,
        include_unassigned=scope.include_unassigned,
    )
    revenue_buckets: Dict[int, Dict[str, float]] = {
        emp_id: {"revenue": 0.0, "collected": 0.0, "converted": 0} for emp_id in scope_ids
    }
    for tx in revenue_summary.get("revenue_transactions", []):
        sp_id = tx.get("salesperson_id")
        if sp_id in revenue_buckets:
            revenue_buckets[sp_id]["revenue"] += float(tx.get("amount") or 0.0)
            revenue_buckets[sp_id]["collected"] += float(
                tx.get("collected_amount") or 0.0
            )
    for tx in revenue_summary.get("converted_transactions", []):
        sp_id = tx.get("salesperson_id")
        if sp_id in revenue_buckets:
            revenue_buckets[sp_id]["converted"] += 1

    targets = _load_period_targets(db, scope_ids, period)
    for emp_id in scope_ids:
        bucket = facts[emp_id]
        bucket["revenue"] = revenue_buckets[emp_id]["revenue"]
        bucket["collected_revenue"] = revenue_buckets[emp_id]["collected"]
        bucket["converted_deals"] = revenue_buckets[emp_id]["converted"]
        bucket["target_amount"] = targets.get(emp_id, 0.0)
        _finalize_metrics(bucket)

    included_metrics = list(facts.values())
    if scope.include_unassigned:
        included_metrics.append(unassigned)
    overall = combine_metrics(included_metrics)
    overall["revenue"] = round(float(revenue_summary.get("total_revenue") or 0.0), 2)
    overall["collected_revenue"] = round(
        float(revenue_summary.get("collected_revenue") or 0.0), 2
    )
    overall["converted_deals"] = int(revenue_summary.get("converted_count") or 0)
    overall["target_amount"] = round(
        sum(float(item.get("target_amount") or 0.0) for item in facts.values()), 2
    )
    _finalize_metrics(overall)

    return {
        "facts": facts,
        "unassigned": unassigned,
        "overall": overall,
        "revenue_summary": revenue_summary,
        "targets": targets,
    }


def _last_activity_map(
    db: Session, scope: SalesScope, employee_ids: Sequence[int]
) -> Dict[int, Optional[datetime]]:
    ids = [int(eid) for eid in employee_ids if eid]
    result: Dict[int, Optional[datetime]] = {emp_id: None for emp_id in ids}
    if not ids:
        return result

    def _bump(emp_id: Optional[int], value: Optional[datetime]) -> None:
        if emp_id in result and value is not None:
            current = result[emp_id]
            if current is None or value > current:
                result[emp_id] = value

    for actor_col, created_col in (
        (LeadActivity.performed_by, LeadActivity.created_at),
        (LeadActivity.employee_id, LeadActivity.created_at),
    ):
        rows = (
            db.query(actor_col, func.max(created_col))
            .filter(actor_col.in_(ids))
            .group_by(actor_col)
            .all()
        )
        for emp_id, max_dt in rows:
            _bump(emp_id, max_dt)

    for model_col, created_col in (
        (CallLog.employee_id, CallLog.created_at),
        (Lead.assigned_to, Lead.updated_at),
        (Followup.assigned_to, Followup.updated_at),
    ):
        rows = (
            db.query(model_col, func.max(created_col))
            .filter(model_col.in_(ids))
            .group_by(model_col)
            .all()
        )
        for emp_id, max_dt in rows:
            _bump(emp_id, max_dt)
    return result


def _active_employee_ids(db: Session, employee_ids: Sequence[int]) -> Set[int]:
    ids = [int(eid) for eid in employee_ids if eid]
    if not ids:
        return set()
    rows = (
        db.query(Employee.id)
        .filter(
            Employee.id.in_(ids),
            func.upper(func.trim(func.coalesce(Employee.status, "ACTIVE"))) == "ACTIVE",
        )
        .all()
    )
    return {row[0] for row in rows}


def _employee_role_label(employee: Employee) -> str:
    return canonical_role_label(employee.role)


def _employee_designation(employee: Employee) -> str:
    explicit = (getattr(employee, "designation", None) or "").strip()
    return explicit or _employee_role_label(employee)


def normalize_employee_metrics(metrics: Dict[str, Any]) -> Dict[str, Any]:
    """Public per-employee metric projection with the shared aliases."""
    out = dict(metrics or {})
    out["completed_calls"] = int(out.get("connected_calls") or 0)
    out["assigned_leads"] = int(out.get("total_leads") or 0)
    out["won_lost"] = {
        "won": int(out.get("won_leads") or 0),
        "lost": int(out.get("lost_leads") or 0),
    }
    out["sales_achievement"] = float(out.get("achievement_percentage") or 0.0)
    out["achieved_revenue"] = float(out.get("revenue") or 0.0)
    out["achieved_target"] = float(out.get("revenue") or 0.0)
    return out


def serialize_employee_profile(
    employee: Employee,
    *,
    manager_employee_id: Optional[int] = None,
    manager_name: Optional[str] = None,
    manager_role: Optional[str] = None,
    reporting_to_employee_id: Optional[int] = None,
    reporting_to_name: Optional[str] = None,
    reporting_to_role: Optional[str] = None,
    sales_lead_id: Optional[int] = None,
    sales_lead_name: Optional[str] = None,
) -> Dict[str, Any]:
    if reporting_to_employee_id is None:
        reporting_to_employee_id = manager_employee_id
    if reporting_to_name is None:
        reporting_to_name = manager_name
    if reporting_to_role is None:
        reporting_to_role = manager_role
    return {
        "employee_id": employee.id,
        "id": employee.id,
        "employee_code": employee_code(employee.id),
        "name": employee.name,
        "email": employee.email,
        "phone": employee.phone,
        "contact": employee.phone,
        "designation": _employee_designation(employee),
        "role": normalize_role(employee.role),
        "role_label": _employee_role_label(employee),
        "department": employee_department(employee),
        "status": (employee.status or "ACTIVE").upper(),
        "photo_url": getattr(employee, "photo_url", None),
        "user_id": employee.user_id,
        "username": employee.username,
        "manager_employee_id": manager_employee_id,
        "manager_name": manager_name,
        "manager_role": manager_role,
        "reporting_to_employee_id": reporting_to_employee_id,
        "reporting_to_name": reporting_to_name,
        "reporting_to_role": reporting_to_role,
        "sales_lead_id": sales_lead_id,
        "sales_lead_name": sales_lead_name,
    }


def serialize_employee_row(
    employee: Employee,
    metrics: Dict[str, Any],
    *,
    last_activity_at: Optional[datetime] = None,
    manager_employee_id: Optional[int] = None,
    manager_name: Optional[str] = None,
    manager_role: Optional[str] = None,
    reporting_to_employee_id: Optional[int] = None,
    reporting_to_name: Optional[str] = None,
    reporting_to_role: Optional[str] = None,
    sales_lead_id: Optional[int] = None,
    sales_lead_name: Optional[str] = None,
) -> Dict[str, Any]:
    base = serialize_employee_profile(
        employee,
        manager_employee_id=manager_employee_id,
        manager_name=manager_name,
        manager_role=manager_role,
        reporting_to_employee_id=reporting_to_employee_id,
        reporting_to_name=reporting_to_name,
        reporting_to_role=reporting_to_role,
        sales_lead_id=sales_lead_id,
        sales_lead_name=sales_lead_name,
    )
    clean_metrics = normalize_employee_metrics(metrics)
    base.update(
        {
            "metrics": clean_metrics,
            "assigned_leads": clean_metrics["assigned_leads"],
            "total_leads": clean_metrics["total_leads"],
            "completed_calls": clean_metrics["completed_calls"],
            "connected_calls": clean_metrics["connected_calls"],
            "total_calls": clean_metrics["total_calls"],
            "pending_followups": clean_metrics["pending_followups"],
            "overdue_followups": clean_metrics["overdue_followups"],
            "won_leads": clean_metrics["won_leads"],
            "lost_leads": clean_metrics["lost_leads"],
            "won_lost": clean_metrics["won_lost"],
            "revenue": clean_metrics["revenue"],
            "collected_revenue": clean_metrics["collected_revenue"],
            "target_amount": clean_metrics["target_amount"],
            "achievement_percentage": clean_metrics["achievement_percentage"],
            "sales_achievement": clean_metrics["sales_achievement"],
            "conversion_rate": clean_metrics["conversion_rate"],
            "last_activity_at": iso_utc(last_activity_at),
        }
    )
    return base


def serialize_actor(actor: SalesActor) -> Dict[str, Any]:
    employee = actor.employee
    return {
        "user_id": actor.user.id,
        "employee_id": actor.own_employee_id,
        "name": actor.name,
        "username": actor.username,
        "email": employee.email if employee else getattr(actor.user, "email", None),
        "phone": employee.phone if employee else None,
        "role": actor.role,
        "role_label": canonical_role_label(actor.role),
        "department": actor.department,
        "designation": _employee_designation(employee) if employee else canonical_role_label(actor.role),
        "photo_url": getattr(employee, "photo_url", None) if employee else None,
    }


def _manager_lookup(db: Session, employees: Sequence[Employee]) -> Dict[int, Dict[str, Any]]:
    """Map employee id -> reporting metadata (best effort, cycle-safe)."""
    all_employees = {e.id: e for e in db.query(Employee).all()}
    users = {u.id: u for u in db.query(User).all()}
    employee_by_user = {
        e.user_id: e for e in all_employees.values() if getattr(e, "user_id", None)
    }

    def _canonical_role(emp: Optional[Employee]) -> Optional[str]:
        if emp is None:
            return None
        role = normalize_role(getattr(emp, "role", None))
        if not role and emp.user_id and emp.user_id in users:
            role = normalize_role(getattr(users[emp.user_id], "role", None))
        return role or None

    def _direct_manager_id(emp: Employee) -> Optional[int]:
        manager_id: Optional[int] = None
        if emp.manager_id and emp.manager_id in all_employees:
            manager_id = emp.manager_id
        elif emp.reporting_manager_id:
            if emp.reporting_manager_id in employee_by_user:
                manager_id = employee_by_user[emp.reporting_manager_id].id
            elif emp.reporting_manager_id in all_employees:
                manager_id = emp.reporting_manager_id
        elif emp.user_id and emp.user_id in users:
            linked_user = users[emp.user_id]
            ref = getattr(linked_user, "reporting_manager_id", None)
            if ref and ref in employee_by_user:
                manager_id = employee_by_user[ref].id
            elif ref and ref in all_employees:
                manager_id = ref
        if manager_id == emp.id:
            return None
        return manager_id

    parent_map = {
        emp.id: _direct_manager_id(emp) for emp in all_employees.values()
    }

    def _nearest_sales_lead(emp: Employee) -> Tuple[Optional[int], Optional[str]]:
        if _canonical_role(emp) == ROLE_SALES_LEAD:
            return emp.id, emp.name
        visited = {emp.id}
        cursor = parent_map.get(emp.id)
        while cursor and cursor not in visited:
            visited.add(cursor)
            ancestor = all_employees.get(cursor)
            if ancestor is None:
                break
            if _canonical_role(ancestor) == ROLE_SALES_LEAD:
                return ancestor.id, ancestor.name
            cursor = parent_map.get(cursor)
        return None, None

    result: Dict[int, Dict[str, Any]] = {}
    for emp in employees:
        manager_id = parent_map.get(emp.id)
        manager_emp = all_employees.get(manager_id) if manager_id else None
        manager_name = manager_emp.name if manager_emp else None
        manager_role = _canonical_role(manager_emp) if manager_emp else None
        sales_lead_id, sales_lead_name = _nearest_sales_lead(emp)
        result[emp.id] = {
            "employee_id": manager_emp.id if manager_emp else None,
            "name": manager_name,
            "role": manager_role,
            "reporting_to_employee_id": manager_emp.id if manager_emp else None,
            "reporting_to_name": manager_name,
            "reporting_to_role": manager_role,
            "sales_lead_id": sales_lead_id,
            "sales_lead_name": sales_lead_name,
        }
    return result


def _summary_from_overall(
    overall: Dict[str, Any],
    *,
    employees: Sequence[Employee],
    active_ids: Set[int],
) -> Dict[str, Any]:
    summary = normalize_employee_metrics(overall)
    summary.update(
        {
            "total_employees": len(employees),
            "active_employees": len(active_ids),
            "team_size": len(employees),
            "total_calls": int(summary.get("total_calls") or 0),
            "connected_calls": int(summary.get("connected_calls") or 0),
            "completed_calls": int(summary.get("connected_calls") or 0),
            "missed_calls": int(summary.get("missed_calls") or 0),
        }
    )
    return summary


# ---------------------------------------------------------------------------
# Dashboard / My Team / Employee detail
# ---------------------------------------------------------------------------
def _team_entries(
    db: Session,
    scope: SalesScope,
    metrics_bundle: Dict[str, Any],
    employee_ids: Sequence[int],
) -> List[Dict[str, Any]]:
    ids = [
        eid
        for eid in dict.fromkeys(employee_ids)
        if eid in metrics_bundle["facts"]
    ]
    if not ids:
        return []
    employees = (
        db.query(Employee).filter(Employee.id.in_(ids)).order_by(Employee.name.asc()).all()
    )
    emp_map = {e.id: e for e in employees}
    ordered = [emp_map[eid] for eid in ids if eid in emp_map]
    last_map = _last_activity_map(db, scope, ids)
    manager_map = _manager_lookup(db, ordered)
    rows: List[Dict[str, Any]] = []
    for emp in ordered:
        mgr = manager_map.get(emp.id) or {}
        row = serialize_employee_row(
            emp,
            metrics_bundle["facts"][emp.id],
            last_activity_at=last_map.get(emp.id),
            manager_employee_id=mgr.get("employee_id"),
            manager_name=mgr.get("name"),
            manager_role=mgr.get("role"),
            sales_lead_id=mgr.get("sales_lead_id"),
            sales_lead_name=mgr.get("sales_lead_name"),
        )
        rows.append(row)
    return rows


def _followup_payloads(
    db: Session, scope: SalesScope
) -> Dict[str, Any]:
    """Pending follow-up sections + creator-only reminders for dashboards."""
    from routers.reports import (
        build_creator_reminder_sections,
        build_dashboard_followup_sections,
    )

    pending_query = scoped_followup_query(
        db, scope, None, apply_followup_date_filter=False, pending_only=True
    )
    sections = build_dashboard_followup_sections(pending_query)
    reminders = build_creator_reminder_sections(pending_query, scope.own_employee_id)
    # Team insight is additive: the reminder keys are always creator-only.
    sections.update(reminders)
    return sections


def get_sales_lead_dashboard(
    user: User,
    db: Session,
    *,
    period_type: Optional[str] = None,
    period_year: Optional[int] = None,
    period_month: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    activity_limit: int = 10,
) -> Dict[str, Any]:
    actor = resolve_sales_actor(user, db)
    require_dashboard_access(actor)
    scope = resolve_sales_scope(actor, db)
    period = resolve_period(
        period_type=period_type,
        period_year=period_year,
        period_month=period_month,
        start_date=start_date,
        end_date=end_date,
    )
    metrics_bundle = _collect_metrics_buckets(db, scope, period)

    member_ids = [
        emp_id for emp_id in scope.member_ids if emp_id in metrics_bundle["facts"]
    ]
    team_rows = _team_entries(db, scope, metrics_bundle, member_ids)
    team_rows.sort(
        key=lambda row: (
            -float(row.get("revenue") or 0.0),
            -int(row.get("won_leads") or 0),
            (row.get("name") or "").lower(),
        )
    )

    team_employees = (
        db.query(Employee).filter(Employee.id.in_(member_ids)).all()
        if member_ids
        else []
    )
    active_ids = _active_employee_ids(db, member_ids)
    summary = _summary_from_overall(
        metrics_bundle["overall"],
        employees=team_employees,
        active_ids=active_ids,
    )

    own_metrics = None
    if scope.own_employee_id and scope.own_employee_id in metrics_bundle["facts"]:
        own_metrics = normalize_employee_metrics(
            metrics_bundle["facts"][scope.own_employee_id]
        )

    recent_activities = build_sales_activities(
        db,
        scope,
        limit=activity_limit,
        include_summary=False,
    )["activities"]

    followups = _followup_payloads(db, scope)

    return {
        "role": actor.role,
        "department": SALES_DEPARTMENT,
        "lead": serialize_actor(actor),
        "user": serialize_actor(actor),
        "period": public_period(period),
        "scope": {
            "role": actor.role,
            "employee_id": scope.own_employee_id,
            "scope_ids": list(scope.scope_ids),
            "member_ids": list(scope.member_ids),
            "include_unassigned": scope.include_unassigned,
            "team_size": len(member_ids),
        },
        "summary": summary,
        "metrics": summary,
        "my_performance": own_metrics,
        "team_performance": team_rows,
        "recent_activities": recent_activities,
        "upcoming_followups": followups.get("upcoming_followups", []),
        "overdue_followups": followups.get("overdue_followups", []),
        "today_followup_items": followups.get("today_followup_items", []),
        "followup_summary": followups.get("followup_summary", {}),
        "overdue_count": followups.get("overdue_count", 0),
        "today_count": followups.get("today_count", 0),
        "upcoming_count": followups.get("upcoming_count", 0),
        "reminder_followup_summary": followups.get("reminder_followup_summary", {}),
        "reminder_today_followups": followups.get("reminder_today_followups", 0),
        "reminder_overdue_follow_ups": followups.get("reminder_overdue_follow_ups", 0),
        "reminder_overdue_followups": followups.get("reminder_overdue_followups", []),
        "reminder_today_followup_items": followups.get("reminder_today_followup_items", []),
        "reminder_upcoming_followups": followups.get("reminder_upcoming_followups", []),
    }


def get_my_team(
    user: User,
    db: Session,
    *,
    period_type: Optional[str] = None,
    period_year: Optional[int] = None,
    period_month: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    search: Optional[str] = None,
    status_filter: Optional[str] = None,
    role_filter: Optional[str] = None,
    sales_lead_id: Optional[int] = None,
) -> Dict[str, Any]:
    actor = resolve_sales_actor(user, db)
    require_dashboard_access(actor)
    scope = resolve_sales_scope(actor, db)
    period = resolve_period(
        period_type=period_type,
        period_year=period_year,
        period_month=period_month,
        start_date=start_date,
        end_date=end_date,
    )
    metrics_bundle = _collect_metrics_buckets(db, scope, period)

    filtered_lead_ids: Optional[Set[int]] = None
    if sales_lead_id is not None:
        selected_lead, _ = resolve_sales_lead_filter_scope(user, sales_lead_id, db)
        filtered_lead_ids = (
            set(get_employee_team_ids(selected_lead.id, db)) & set(scope.scope_ids)
        ) | {selected_lead.id}

    member_ids = [
        emp_id
        for emp_id in scope.member_ids
        if emp_id in metrics_bundle["facts"]
        and (filtered_lead_ids is None or emp_id in filtered_lead_ids)
    ]
    rows = _team_entries(db, scope, metrics_bundle, member_ids)

    if search:
        needle = search.strip().lower()
        rows = [
            row
            for row in rows
            if needle in (row.get("name") or "").lower()
            or needle in (row.get("email") or "").lower()
            or needle in (row.get("employee_code") or "").lower()
            or needle in (row.get("phone") or "").lower()
            or needle in (row.get("username") or "").lower()
        ]
    if status_filter and status_filter.strip().lower() not in ("all", ""):
        wanted = status_filter.strip().upper()
        rows = [row for row in rows if (row.get("status") or "").upper() == wanted]
    if role_filter and role_filter.strip().lower() not in ("all", ""):
        wanted_role = normalize_role(role_filter)
        rows = [row for row in rows if row.get("role") == wanted_role]

    rows.sort(
        key=lambda row: (
            -float(row.get("revenue") or 0.0),
            -int(row.get("won_leads") or 0),
            (row.get("name") or "").lower(),
        )
    )

    team_employees = (
        db.query(Employee).filter(Employee.id.in_(member_ids)).all()
        if member_ids
        else []
    )
    active_ids = _active_employee_ids(db, member_ids)
    if sales_lead_id is not None:
        filtered_overall = combine_metrics(
            [metrics_bundle["facts"][eid] for eid in member_ids]
        )
        summary = _summary_from_overall(
            filtered_overall,
            employees=team_employees,
            active_ids=active_ids,
        )
    else:
        summary = _summary_from_overall(
            metrics_bundle["overall"],
            employees=team_employees,
            active_ids=active_ids,
        )

    scope_employees = (
        db.query(Employee).filter(Employee.id.in_(scope.scope_ids)).all()
        if scope.scope_ids
        else []
    )
    sales_leads = [
        {
            "employee_id": emp.id,
            "id": emp.id,
            "code": employee_code(emp.id),
            "name": emp.name,
            "role": normalize_role(emp.role),
            "role_label": _employee_role_label(emp),
            "status": (emp.status or "ACTIVE").upper(),
        }
        for emp in sorted(
            scope_employees, key=lambda e: ((e.name or "").lower(), e.id)
        )
        if normalize_role(emp.role) == ROLE_SALES_LEAD
    ]

    return {
        "role": actor.role,
        "department": SALES_DEPARTMENT,
        "lead": serialize_actor(actor),
        "period": public_period(period),
        "summary": summary,
        "metrics": summary,
        "employees": rows,
        "team": rows,
        "total": len(rows),
        "sales_leads": sales_leads,
        "filters": {
            "search": search,
            "status": status_filter,
            "role": role_filter,
            "sales_lead_id": sales_lead_id,
        },
    }


def _resolve_scoped_employee(
    db: Session, scope: SalesScope, employee_id: int
) -> Employee:
    employee = db.query(Employee).filter(Employee.id == employee_id).first()
    if not employee:
        raise _http_error(status.HTTP_404_NOT_FOUND, "Employee not found.")
    if employee.id not in set(scope.scope_ids):
        _deny("Access forbidden: employee is outside your Sales scope.")
    return employee


def get_employee_detail(
    user: User,
    db: Session,
    employee_id: int,
    *,
    period_type: Optional[str] = None,
    period_year: Optional[int] = None,
    period_month: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    hierarchy_mode: bool = False,
    limit: int = 100,
) -> Dict[str, Any]:
    actor = resolve_sales_actor(user, db)
    if hierarchy_mode:
        require_hierarchy_access(actor)
    else:
        require_dashboard_access(actor)
    scope = resolve_sales_scope(actor, db)
    period = resolve_period(
        period_type=period_type,
        period_year=period_year,
        period_month=period_month,
        start_date=start_date,
        end_date=end_date,
    )
    employee = _resolve_scoped_employee(db, scope, employee_id)
    metrics_bundle = _collect_metrics_buckets(db, scope, period)
    metrics = normalize_employee_metrics(
        metrics_bundle["facts"].get(
            employee.id, _finalize_metrics(_empty_metrics())
        )
    )
    manager_map = _manager_lookup(db, [employee])
    mgr = manager_map.get(employee.id) or {}
    last_map = _last_activity_map(db, scope, [employee.id])
    profile = serialize_employee_row(
        employee,
        metrics,
        last_activity_at=last_map.get(employee.id),
        manager_employee_id=mgr.get("employee_id"),
        manager_name=mgr.get("name"),
        manager_role=mgr.get("role"),
        sales_lead_id=mgr.get("sales_lead_id"),
        sales_lead_name=mgr.get("sales_lead_name"),
    )

    safe_limit = max(1, min(int(limit or 100), 500))

    # Leads -------------------------------------------------------------
    lead_query = _apply_lead_operational_dates(
        scoped_lead_query(db, scope), period
    ).filter(Lead.assigned_to == employee.id)
    leads_total = lead_query.count()
    lead_rows = (
        lead_query.order_by(Lead.created_at.desc(), Lead.id.desc())
        .limit(safe_limit)
        .all()
    )
    leads = [serialize_lead_row(lead) for lead in lead_rows]

    # Calls -------------------------------------------------------------
    call_query = scoped_call_query(db, scope, period, apply_dates=True).filter(
        CallLog.employee_id == employee.id
    )
    calls_total = call_query.count()
    call_rows = (
        call_query.order_by(CallLog.created_at.desc(), CallLog.id.desc())
        .limit(safe_limit)
        .all()
    )
    recording_cache: Dict[int, Optional[str]] = {}
    calls = [
        serialize_call_row(call, db, recording_cache, lead_lookup=None)
        for call in call_rows
    ]

    # Notes -------------------------------------------------------------
    scoped_lead_ids = _scoped_lead_ids(db, scope)
    employee_lead_ids_subq = (
        scoped_lead_query(db, scope)
        .filter(Lead.assigned_to == employee.id)
        .with_entities(Lead.id)
        .subquery()
    )
    if scoped_lead_ids:
        note_rows = (
            db.query(CallNote)
            .filter(
                CallNote.lead_id.in_(scoped_lead_ids),
                or_(
                    CallNote.created_by == employee.id,
                    CallNote.lead_id.in_(select(employee_lead_ids_subq.c.id)),
                ),
            )
            .order_by(CallNote.created_at.desc(), CallNote.id.desc())
            .limit(safe_limit)
            .all()
        )
    else:
        note_rows = []
    employee_names = {
        e.id: e.name for e in db.query(Employee).filter(Employee.id.in_(scope.scope_ids)).all()
    } if scope.scope_ids else {}
    lead_names = dict(
        db.query(Lead.id, Lead.name).filter(Lead.id.in_(scoped_lead_ids)).all()
    ) if scoped_lead_ids else {}
    notes = [
        serialize_call_note_row(note, lead_names, employee_names, db)
        for note in note_rows
    ]

    # Follow-ups --------------------------------------------------------
    followup_query = scoped_followup_query(
        db, scope, period, apply_followup_date_filter=True
    ).filter(Followup.assigned_to == employee.id)
    followup_rows = (
        followup_query.order_by(
            Followup.followup_date.desc(), Followup.id.desc()
        )
        .limit(safe_limit)
        .all()
    )
    from routers.reports import serialize_dashboard_followup

    followups = [serialize_dashboard_followup(row) for row in followup_rows]
    pending_followups = [
        row
        for row in followups
        if (row.get("status") or "").strip().lower() == "pending"
    ]

    # Activity timeline -------------------------------------------------
    timeline_payload = build_sales_activities(
        db,
        scope,
        filters={"employee_id": employee.id},
        limit=safe_limit,
        include_summary=False,
    )

    return {
        "role": actor.role,
        "department": SALES_DEPARTMENT,
        "period": public_period(period),
        "employee": profile,
        "metrics": metrics,
        "performance": metrics,
        "leads": leads,
        "leads_total": leads_total,
        "calls": calls,
        "calls_total": calls_total,
        "notes": notes,
        "followups": followups,
        "followups_total": len(followups),
        "pending_followups": pending_followups,
        "timeline": timeline_payload["activities"],
        "activities": timeline_payload["activities"],
        "timeline_total": timeline_payload["total"],
    }


def _scoped_lead_ids(db: Session, scope: SalesScope) -> List[int]:
    stmt = _scoped_lead_id_subquery(db, scope)
    return [int(row[0]) for row in db.execute(stmt).all()]


# ---------------------------------------------------------------------------
# Lead / call / note serializers
# ---------------------------------------------------------------------------
def serialize_lead_row(
    lead: Lead,
    *,
    assigned_employee_name: Optional[str] = None,
    assigned_role: Optional[str] = None,
) -> Dict[str, Any]:
    assigned_name = assigned_employee_name
    if assigned_name is None and getattr(lead, "assigned_employee", None) is not None:
        assigned_name = lead.assigned_employee.name
    return {
        "id": lead.id,
        "lead_id": lead.id,
        "name": lead.name,
        "lead_name": lead.name,
        "phone": lead.phone,
        "whatsapp_number": getattr(lead, "whatsapp_number", None),
        "email": lead.email,
        "company": getattr(lead, "company", None),
        "company_name": getattr(lead, "company", None),
        "city": getattr(lead, "city", None),
        "status": lead.status,
        "lead_status": lead.status,
        "source": lead.source,
        "rating": getattr(lead, "rating", None),
        "priority": getattr(lead, "priority", None),
        "assigned_to": lead.assigned_to,
        "assigned_to_id": lead.assigned_to,
        "assigned_employee_name": assigned_name,
        "assigned_to_name": assigned_name,
        "assigned_role": assigned_role,
        "followup_date": lead.followup_date.isoformat() if lead.followup_date else None,
        "followup_time": getattr(lead, "followup_time", None),
        "trial_start_date": (
            lead.trial_start_date.isoformat() if getattr(lead, "trial_start_date", None) else None
        ),
        "trial_end_date": (
            lead.trial_end_date.isoformat() if getattr(lead, "trial_end_date", None) else None
        ),
        "is_reinquiry": bool(getattr(lead, "is_reinquiry", False)),
        "created_at": _iso_ist(lead.created_at),
        "updated_at": _iso_ist(lead.updated_at),
    }


def _resolve_call_recording_url(
    call: CallLog, db: Session, cache: Dict[int, Optional[str]]
) -> Optional[str]:
    if call.id in cache:
        return cache[call.id]
    raw = getattr(call, "recording_url", None)
    resolved: Optional[str] = None
    if raw:
        try:
            from routers.ivr import _absolute_media_url, resolve_recording_url

            candidate = resolve_recording_url(raw, db)
            resolved = _absolute_media_url(candidate) if candidate else None
        except Exception:
            resolved = None
    cache[call.id] = resolved
    return resolved


def serialize_call_row(
    call: CallLog,
    db: Session,
    recording_cache: Dict[int, Optional[str]],
    *,
    lead_lookup: Optional[Dict[int, Dict[str, Any]]] = None,
    employee_names: Optional[Dict[int, str]] = None,
) -> Dict[str, Any]:
    lead_id = getattr(call, "lead_id", None)
    lead_name = None
    lead_phone = None
    if lead_lookup and lead_id in lead_lookup:
        lead_name = lead_lookup[lead_id].get("name")
        lead_phone = lead_lookup[lead_id].get("phone")
    lead_rel = getattr(call, "lead", None)
    if lead_name is None and lead_rel is not None:
        lead_name = lead_rel.name
        lead_phone = lead_rel.phone
    emp_id = getattr(call, "employee_id", None)
    emp_name = employee_names.get(emp_id) if employee_names else None
    if emp_name is None and getattr(call, "employee", None) is not None:
        emp_name = call.employee.name
    recording_url = _resolve_call_recording_url(call, db, recording_cache)
    duration = int(getattr(call, "duration_seconds", 0) or 0)
    return {
        "id": call.id,
        "call_id": call.id,
        "lead_id": lead_id,
        "lead_name": lead_name,
        "lead_phone": lead_phone,
        "employee_id": emp_id,
        "employee_name": emp_name,
        "provider": getattr(call, "provider", None),
        "provider_call_id": getattr(call, "provider_call_id", None),
        "from_number": getattr(call, "from_number", None),
        "to_number": getattr(call, "to_number", None),
        "call_status": getattr(call, "call_status", None),
        "call_direction": getattr(call, "call_direction", None),
        "duration_seconds": duration,
        "started_at": _iso_ist(getattr(call, "started_at", None)),
        "answered_at": _iso_ist(getattr(call, "answered_at", None)),
        "ended_at": _iso_ist(getattr(call, "ended_at", None)),
        "created_at": _iso_ist(getattr(call, "created_at", None)),
        "recording_url": recording_url,
        "has_recording": bool(recording_url),
        "recording_id": getattr(call, "recording_id", None),
        "recording_status": getattr(call, "recording_status", None),
        "recording_status_detail": getattr(call, "recording_status_detail", None),
        "recording_source": getattr(call, "recording_source", None),
        "transcript": getattr(call, "transcript", None),
        "ai_summary": getattr(call, "ai_summary", None),
        "sentiment": getattr(call, "sentiment", None),
        "notes": getattr(call, "notes", None),
    }


def call_note_description(note: CallNote, employee_name: Optional[str]) -> str:
    created_at = getattr(note, "created_at", None)
    updated_at = getattr(note, "updated_at", None)
    edited = bool(
        (updated_at and created_at and (updated_at - created_at).total_seconds() > 5)
        or (
            getattr(note, "last_edited_by", None)
            and getattr(note, "created_by", None)
            and note.last_edited_by != note.created_by
        )
    )
    editor_name = employee_name or "Unknown"
    if edited and getattr(note, "last_edited_by", None):
        prefix = f"Call note edited by {editor_name}"
    elif edited:
        prefix = f"Call note edited by {editor_name}"
    else:
        prefix = f"Call note added by {employee_name or 'Unknown'}"
    body = (note.note or "").strip()
    return f"{prefix}: {body}" if body else prefix


def serialize_call_note_row(
    note: CallNote,
    lead_names: Dict[int, str],
    employee_names: Dict[int, str],
    db: Optional[Session] = None,
) -> Dict[str, Any]:
    lead_id = getattr(note, "lead_id", None)
    creator_id = getattr(note, "created_by", None)
    editor_id = getattr(note, "last_edited_by", None)
    creator_name = employee_names.get(creator_id) if creator_id else None
    employee_id = creator_id
    employee_name = creator_name
    description = call_note_description(note, creator_name)
    if description.startswith("Call note edited"):
        employee_id = editor_id or creator_id
        employee_name = employee_names.get(employee_id) if employee_id else creator_name
    return {
        "id": note.id,
        "note_id": note.id,
        "call_id": getattr(note, "call_id", None),
        "lead_id": lead_id,
        "lead_name": lead_names.get(lead_id) if lead_id else None,
        "note": note.note,
        "description": description,
        "created_by": creator_id,
        "created_by_name": creator_name,
        "last_edited_by": editor_id,
        "last_edited_by_name": employee_names.get(editor_id) if editor_id else None,
        "employee_id": employee_id,
        "employee_name": employee_name,
        "created_at": iso_utc(getattr(note, "created_at", None)),
        "updated_at": iso_utc(getattr(note, "updated_at", None)),
    }


# ---------------------------------------------------------------------------
# Unified Sales activity stream
# ---------------------------------------------------------------------------
_STATUS_ARROW_RE = re.compile(r"\s*(?:->|→|=>)\s*")
_STATUS_PREFIX_RE = re.compile(
    r"^\s*(?:lead\s+)?status(?:\s+changed)?(?:\s+from)?\s*[:\-]?\s*", re.IGNORECASE
)
_FROM_PREFIX_RE = re.compile(r"^\s*from\s+[:\-]?\s*", re.IGNORECASE)


def _clean_status_side(value: str) -> Optional[str]:
    text = str(value or "").strip().strip(".,;:- ")
    text = _STATUS_PREFIX_RE.sub("", text, count=1)
    text = _FROM_PREFIX_RE.sub("", text, count=1)
    text = text.strip(".,;:- ")
    return text or None


def parse_status_change(description: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    text = str(description or "")
    parts = _STATUS_ARROW_RE.split(text, maxsplit=1)
    if len(parts) != 2:
        return None, None
    old_status = _clean_status_side(parts[0])
    new_status = parts[1].strip().strip(".,;:- ")
    # Some legacy descriptions append " by <name>" after the destination status.
    new_status = re.split(r"\s+by\s+", new_status, maxsplit=1, flags=re.IGNORECASE)[0].strip()
    return old_status, (new_status or None)


def _canonical_for_status_destination(new_status: Optional[str], source_raw: str) -> str:
    token = status_token(new_status)
    if token in {"WON", "CONVERTED", "CLOSED_WON"}:
        return "WON"
    if token in {
        "CONVERTED_TO_SUPPORT",
        "PENDING_ONBOARDING",
        "ONBOARDING_IN_PROGRESS",
        "COMPLETED_ONBOARDING",
    }:
        return "CONVERSION"
    if token in {"LOST", "NOT_INTERESTED", "LOST_LEAD", "JUNK", "INVALID"}:
        return "LOST"
    if token in {"TRIAL", "TRIAL_LEAD"}:
        return "TRIAL"
    if source_raw == "STATUS_CHANGED":
        return "STATUS_CHANGED"
    return "STATUS_CHANGED"


def map_canonical_activity(
    raw_activity_type: Optional[str], description: Optional[str]
) -> Dict[str, Any]:
    raw = _token(raw_activity_type)
    meta: Dict[str, Any] = {"old_status": None, "new_status": None}

    if raw in ("CREATED", "LEAD_CREATED"):
        return {"activity_type": "LEAD_CREATED", **meta}
    if raw in ("ASSIGNED", "LEAD_ASSIGNED", "AUTO_ASSIGNED"):
        return {"activity_type": "LEAD_ASSIGNED", **meta}
    if raw in ("ASSIGNMENT_CHANGED", "LEAD_REASSIGNED", "REASSIGNED", "REASSIGN"):
        return {"activity_type": "LEAD_REASSIGNED", **meta}
    if raw == "CALL" or (raw.startswith("CALL_") and not raw.startswith("CALL_NOTE_")):
        return {"activity_type": "CALL", **meta}
    if raw in (
        "NOTE_ADDED",
        "NOTE_CREATED",
        "NOTE",
        "CALL_NOTE_ADDED",
        "CALL_NOTE_UPDATED",
    ):
        return {"activity_type": "NOTE", **meta}
    if raw in ("STATUS_CHANGED", "UPDATED", "DEAL_AMOUNT_UPDATED") or raw.startswith(
        "STATUS_"
    ):
        old_status, new_status = parse_status_change(description)
        if new_status is not None:
            meta["old_status"] = old_status
            meta["new_status"] = new_status
            return {
                "activity_type": _canonical_for_status_destination(new_status, raw),
                **meta,
            }
        if raw in ("UPDATED", "DEAL_AMOUNT_UPDATED"):
            return {"activity_type": "LEAD_UPDATED", **meta}
        return {"activity_type": "STATUS_CHANGED", **meta}
    if raw.startswith("FOLLOW_UP_") or raw.startswith("FOLLOWUP_"):
        suffix = raw[len("FOLLOW_UP_"):] if raw.startswith("FOLLOW_UP_") else raw[len("FOLLOWUP_"):]
        if suffix in ("SCHEDULED", "CREATED", "CREATE", "SCHEDULE"):
            canonical = "FOLLOWUP_CREATED"
        elif suffix in ("COMPLETED", "COMPLETE"):
            canonical = "FOLLOWUP_COMPLETED"
        elif suffix in ("CANCELLED", "CANCELED", "CANCEL"):
            canonical = "FOLLOWUP_CANCELLED"
        elif suffix in ("UPDATED", "RESCHEDULED", "RESCHEDULE", "UPDATE"):
            canonical = "FOLLOWUP_UPDATED"
        else:
            canonical = "FOLLOWUP_UPDATED"
        return {"activity_type": canonical, **meta}
    if (
        raw.startswith("QUOTATION")
        or raw.startswith("PROPOSAL")
        or raw.startswith("PROFORMA")
        or raw == "WAQUOTE_SYNCED"
    ):
        return {"activity_type": "QUOTATION", **meta}
    if raw in ("DEAL_WON", "WON", "CONVERTED"):
        return {"activity_type": "WON", **meta}
    if raw in ("CONVERTED_TO_SUPPORT", "CONVERSION", "CONVERT_TO_SUPPORT"):
        return {"activity_type": "CONVERSION", **meta}
    if raw == "LOST":
        return {"activity_type": "LOST", **meta}
    if raw == "TRIAL" or raw.startswith("TRIAL_"):
        return {"activity_type": "TRIAL", **meta}
    if raw.startswith("PAYMENT_"):
        return {"activity_type": "PAYMENT", **meta}
    if raw.startswith("WHATSAPP_"):
        return {"activity_type": "WHATSAPP", **meta}
    if raw.startswith("SUPPORT_"):
        return {"activity_type": "SUPPORT", **meta}
    if raw.startswith("FINANCE_"):
        return {"activity_type": "FINANCE", **meta}
    if raw == "FIELD_VISIT":
        return {"activity_type": "FIELD_VISIT", **meta}
    return {"activity_type": raw or "ACTIVITY", **meta}


def _status_change_canonical(old_status: Optional[str], new_status: Optional[str]) -> str:
    dest = _canonical_for_status_destination(new_status, "STATUS_CHANGED")
    if dest != "STATUS_CHANGED":
        return dest
    norm = normalize_lead_status(new_status)
    if norm == "TRIAL":
        return "TRIAL"
    if norm in ("LOST", "NOT_INTERESTED"):
        return "LOST"
    if norm in ("WON", "CONVERTED"):
        return "WON"
    return "STATUS_CHANGED"


def _event_base(
    *,
    event_id: str,
    source: str,
    raw_type: Optional[str],
    description: Optional[str],
    created_at: Optional[datetime],
    lead: Optional[Dict[str, Any]] = None,
    employee_id: Optional[int] = None,
    employee_names: Optional[Dict[int, str]] = None,
    department: str = SALES_DEPARTMENT,
    related_entity_type: Optional[str] = None,
    related_entity_id: Optional[int] = None,
) -> Dict[str, Any]:
    raw_dt = _as_naive(created_at)
    lead = lead or {}
    return {
        "id": event_id,
        "source": source,
        "activity_type": None,  # populated by caller
        "type": None,
        "raw_type": raw_type,
        "description": _sanitize_activity_description(description or ""),
        "lead_id": lead.get("id"),
        "lead_name": lead.get("name"),
        "lead_phone": lead.get("phone"),
        "lead_status": lead.get("status"),
        "employee_id": employee_id,
        "employee_name": (employee_names or {}).get(employee_id) if employee_id else None,
        "department": department,
        "created_at": iso_utc(raw_dt),
        "related_entity_type": related_entity_type,
        "related_entity_id": related_entity_id,
        "_ts": raw_dt,
    }


def _finalize_event(event: Dict[str, Any], canonical: str, meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    event["activity_type"] = canonical
    event["type"] = canonical
    if meta:
        for key, value in meta.items():
            if value is not None and key not in ("activity_type",):
                event[key] = value
        if event.get("old_status") is not None or meta.get("new_status") is not None:
            event["old_status"] = meta.get("old_status")
            event["new_status"] = meta.get("new_status")
    return event


def _strip_event_internals(event: Dict[str, Any]) -> Dict[str, Any]:
    event.pop("_ts", None)
    return event


def _proximity_match_event(
    events: Sequence[Dict[str, Any]],
    *,
    lead_id: Optional[int],
    created_at: Optional[datetime],
    canonical: Optional[str] = None,
    raw_canonicals: Optional[Set[str]] = None,
    related_entity_type: Optional[str] = None,
    related_entity_id: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    ts = _as_naive(created_at)
    allowed = set(raw_canonicals or set())
    if canonical:
        allowed.add(canonical)
    has_entity = bool(related_entity_type and related_entity_id is not None)
    for event in events:
        if lead_id is not None and event.get("lead_id") != lead_id:
            continue
        # A related entity only proves duplication for the same canonical
        # activity type. One follow-up produces both a creation and a
        # completion event, so an id-only match would drop the completion.
        if allowed and event.get("activity_type") not in allowed:
            continue
        event_entity_type = event.get("related_entity_type")
        event_entity_id = event.get("related_entity_id")
        if has_entity:
            if (
                event_entity_type == related_entity_type
                and event_entity_id == related_entity_id
            ):
                return event
            # An event explicitly linked to a different entity of the same
            # type is never a duplicate of this record, even when close in
            # time (for example two follow-ups completed on the same lead).
            if event_entity_type == related_entity_type and event_entity_id is not None:
                continue
        event_ts = event.get("_ts")
        if ts is not None and event_ts is not None:
            if abs((ts - event_ts).total_seconds()) <= ACTIVITY_PROXIMITY_SECONDS:
                return event
    return None


def _proximity_match(
    events: Sequence[Dict[str, Any]],
    *,
    lead_id: Optional[int],
    created_at: Optional[datetime],
    canonical: Optional[str] = None,
    raw_canonicals: Optional[Set[str]] = None,
    related_entity_type: Optional[str] = None,
    related_entity_id: Optional[int] = None,
) -> bool:
    return (
        _proximity_match_event(
            events,
            lead_id=lead_id,
            created_at=created_at,
            canonical=canonical,
            raw_canonicals=raw_canonicals,
            related_entity_type=related_entity_type,
            related_entity_id=related_entity_id,
        )
        is not None
    )


def _employee_map_in_scope(db: Session, scope: SalesScope) -> Dict[int, Dict[str, Any]]:
    if not scope.scope_ids:
        return {}
    rows = (
        db.query(Employee)
        .filter(Employee.id.in_(scope.scope_ids))
        .order_by(Employee.id.asc())
        .all()
    )
    return {
        emp.id: {
            "id": emp.id,
            "name": emp.name,
            "role": normalize_role(emp.role),
            "role_label": _employee_role_label(emp),
            "status": emp.status,
            "phone": emp.phone,
            "email": emp.email,
            "photo_url": getattr(emp, "photo_url", None),
        }
        for emp in rows
    }


def _lead_event_info(lead: Lead) -> Dict[str, Any]:
    return {
        "id": lead.id,
        "name": lead.name,
        "phone": lead.phone,
        "status": lead.status,
        "assigned_to": lead.assigned_to,
        "created_at": lead.created_at,
        "updated_at": lead.updated_at,
        "source": lead.source,
    }


def build_sales_activities(
    db: Session,
    scope: SalesScope,
    *,
    filters: Optional[Dict[str, Any]] = None,
    limit: Optional[int] = None,
    offset: int = 0,
    order: str = "desc",
    include_summary: bool = True,
) -> Dict[str, Any]:
    """Build the de-duplicated unified Sales activity stream for a scope.

    Base ``LeadActivity`` rows keep their stored identity.  Related tables
    (calls, call notes, follow-ups, quotations, assignments, status history,
    lead creation) only supplement events that are missing from the base log,
    using entity ids or a five-minute timestamp proximity window to prevent
    duplicates.
    """
    filters = dict(filters or {})
    scope_ids = list(scope.scope_ids)
    if not scope_ids and not scope.include_unassigned:
        return {
            "activities": [],
            "events": [],
            "total": 0,
            "limit": limit,
            "offset": offset,
            "include_summary": include_summary,
        }
    employee_info = _employee_map_in_scope(db, scope)
    employee_names = {eid: info["name"] for eid, info in employee_info.items()}

    allowed_employee_ids: Optional[Set[int]] = None
    if filters.get("allowed_employee_ids") is not None:
        try:
            allowed_employee_ids = {
                int(eid) for eid in filters.get("allowed_employee_ids") or []
            }
        except (TypeError, ValueError):
            allowed_employee_ids = set()
    employee_filter = filters.get("employee_id")
    if employee_filter is not None:
        try:
            employee_filter = int(employee_filter)
        except (TypeError, ValueError):
            employee_filter = None
    lead_filter = filters.get("lead_id")
    if lead_filter is not None:
        try:
            lead_filter = int(lead_filter)
        except (TypeError, ValueError):
            lead_filter = None
    lead_status_filter = filters.get("lead_status")

    start_dt = filters.get("start_dt")
    end_dt = filters.get("end_dt")
    if "start_date" in filters or "end_date" in filters:
        try:
            period_for_dates = resolve_period(
                start_date=filters.get("start_date"), end_date=filters.get("end_date")
            )
            start_dt = period_for_dates.get("start_dt")
            end_dt = period_for_dates.get("end_dt")
        except HTTPException:
            raise
    start_dt = _as_naive(start_dt)
    end_dt = _as_naive(end_dt)

    # 1. Scoped leads (map + creation fallback) -------------------------
    lead_query = scoped_lead_query(db, scope)
    if lead_filter is not None:
        lead_query = lead_query.filter(Lead.id == lead_filter)
    if lead_status_filter and str(lead_status_filter).strip().lower() not in ("all", ""):
        from routers.leads import apply_lead_status_filter

        lead_query = apply_lead_status_filter(lead_query, str(lead_status_filter))
    if allowed_employee_ids is not None:
        # Restrict the visible lead population for branch-level activity filters.
        lead_query = lead_query.filter(
            or_(
                Lead.assigned_to.in_(sorted(allowed_employee_ids)),
                Lead.assigned_to.is_(None),
            )
        )
    lead_rows = lead_query.order_by(Lead.id.asc()).all()
    lead_map: Dict[int, Dict[str, Any]] = {
        lead.id: _lead_event_info(lead) for lead in lead_rows
    }
    scoped_lead_id_list = list(lead_map.keys())
    scoped_lead_id_subq = (
        scoped_lead_query(db, scope)
        .with_entities(Lead.id)
        .subquery()
    ) if not scoped_lead_id_list else None
    event_lead_ids = set(scoped_lead_id_list)

    events: List[Dict[str, Any]] = []

    # 2. Base LeadActivity rows -----------------------------------------
    if scoped_lead_id_list:
        activity_query = db.query(LeadActivity).filter(
            LeadActivity.lead_id.in_(event_lead_ids)
        )
        activity_query = apply_activity_visibility_filter(
            activity_query, scope.actor.user, db
        )
        activity_query = apply_admin_activity_department_filter(
            activity_query, db, SALES_DEPARTMENT
        )
        # Non-admin Sales workspaces must never receive activities performed
        # by employees outside their authorized scope (admin-created rows with
        # no employee actor remain visible through department filtering).
        if scope.actor.role != ROLE_ADMIN:
            activity_query = activity_query.filter(
                or_(
                    LeadActivity.employee_id.in_(scope_ids),
                    LeadActivity.performed_by.in_(scope_ids),
                    and_(
                        LeadActivity.employee_id.is_(None),
                        LeadActivity.performed_by.is_(None),
                    ),
                )
            )
        base_activities = activity_query.order_by(
            LeadActivity.created_at.desc(), LeadActivity.id.desc()
        ).all()
        for activity in base_activities:
            lead_info = lead_map.get(activity.lead_id) or {}
            employee_id = activity.performed_by or activity.employee_id or lead_info.get("assigned_to")
            mapping = map_canonical_activity(activity.activity_type, activity.description)
            event = _event_base(
                event_id=f"activity-{activity.id}",
                source="activity",
                raw_type=activity.activity_type,
                description=activity.description,
                created_at=activity.created_at,
                lead={"id": lead_info.get("id"), "name": lead_info.get("name"), "phone": lead_info.get("phone"), "status": lead_info.get("status")},
                employee_id=employee_id,
                employee_names=employee_names,
                department=normalize_department(activity.department) or SALES_DEPARTMENT,
                related_entity_type=activity.related_entity_type,
                related_entity_id=activity.related_entity_id,
            )
            _finalize_event(event, mapping["activity_type"], mapping)
            events.append(event)

    def _lead_info(lead_id: Optional[int]) -> Dict[str, Any]:
        info = lead_map.get(lead_id) if lead_id is not None else None
        if not info:
            return {}
        return {
            "id": info.get("id"),
            "name": info.get("name"),
            "phone": info.get("phone"),
            "status": info.get("status"),
        }

    # 3. Call supplements + grouping of CALL activities -----------------
    call_filter_query = scoped_call_query(db, scope, None, apply_dates=False)
    if scoped_lead_id_list:
        call_filter_query = call_filter_query.filter(
            or_(
                CallLog.lead_id.in_(scoped_lead_id_list),
                CallLog.lead_id.is_(None),
            )
        )
    else:
        call_filter_query = call_filter_query.filter(CallLog.lead_id.is_(None))
    call_rows = call_filter_query.order_by(CallLog.created_at.desc(), CallLog.id.desc()).all()
    calls_by_id = {call.id: call for call in call_rows}
    recording_cache: Dict[int, Optional[str]] = {}

    def _enrich_call_event(event: Dict[str, Any], call: CallLog) -> None:
        lead_info = _lead_info(getattr(call, "lead_id", None))
        rec_url = _resolve_call_recording_url(call, db, recording_cache)
        event.update(
            {
                "lead_id": event.get("lead_id") or getattr(call, "lead_id", None),
                "lead_name": event.get("lead_name") or lead_info.get("name"),
                "lead_phone": event.get("lead_phone") or lead_info.get("phone"),
                "lead_status": event.get("lead_status") or lead_info.get("status"),
                "call_id": call.id,
                "duration_seconds": int(getattr(call, "duration_seconds", 0) or 0),
                "call_status": getattr(call, "call_status", None),
                "call_direction": getattr(call, "call_direction", None),
                "recording_url": rec_url,
                "has_recording": bool(rec_url),
                "recording_id": getattr(call, "recording_id", None),
                "recording_status": getattr(call, "recording_status", None),
                "recording_status_detail": getattr(call, "recording_status_detail", None),
                "recording_source": getattr(call, "recording_source", None),
                "related_entity_type": "CALL",
                "related_entity_id": call.id,
            }
        )
        if not event.get("employee_id"):
            event["employee_id"] = getattr(call, "employee_id", None)
            event["employee_name"] = employee_names.get(event["employee_id"]) if event.get("employee_id") else event.get("employee_name")

    # Enrich base CALL events and group by related call id.
    base_call_groups: Dict[int, List[Dict[str, Any]]] = {}
    standalone_events: List[Dict[str, Any]] = []
    for event in events:
        if event.get("activity_type") == "CALL":
            call_id = None
            if (
                (event.get("related_entity_type") or "").upper() == "CALL"
                and event.get("related_entity_id")
            ):
                call_id = int(event["related_entity_id"])
            elif event.get("call_id"):
                call_id = int(event["call_id"])
            if call_id is not None:
                event["call_id"] = call_id
                if call_id in calls_by_id:
                    _enrich_call_event(event, calls_by_id[call_id])
                base_call_groups.setdefault(call_id, []).append(event)
            else:
                standalone_events.append(event)
        else:
            standalone_events.append(event)
    # Choose one base event per call: prefer CALL_COMPLETED or latest.
    def _call_event_rank(event: Dict[str, Any]) -> Tuple[int, datetime, int]:
        raw = _token(event.get("raw_type"))
        priority = 1 if raw == "CALL_COMPLETED" else 0
        ts = event.get("_ts") or datetime.min
        return (priority, ts, int(str(event.get("id", "0")).split("-")[-1] or 0) if str(event.get("id", "")).split("-")[-1].isdigit() else 0)
    events = standalone_events
    represented_call_ids: Set[int] = set()
    for call_id, group in base_call_groups.items():
        chosen = max(group, key=_call_event_rank)
        if call_id in calls_by_id:
            _enrich_call_event(chosen, calls_by_id[call_id])
        events.append(chosen)
        represented_call_ids.add(call_id)

    # Supplement CallLogs that have no base LeadActivity event.
    for call in call_rows:
        if call.id in represented_call_ids:
            continue
        if call.employee_id not in set(scope_ids):
            continue
        if employee_filter is not None and call.employee_id != employee_filter:
            continue
        if allowed_employee_ids is not None and call.employee_id not in allowed_employee_ids:
            continue
        if call.lead_id is not None and call.lead_id not in event_lead_ids:
            if lead_filter is not None:
                continue
            if lead_status_filter and str(lead_status_filter).strip().lower() not in ("all", ""):
                continue
        call_lead = _lead_info(getattr(call, "lead_id", None))
        status_text = getattr(call, "call_status", None) or "completed"
        direction_text = (getattr(call, "call_direction", None) or "call").lower()
        duration = int(getattr(call, "duration_seconds", 0) or 0)
        desc = f"{direction_text.title()} call {status_text}"
        if duration:
            desc += f" · {duration}s"
        if call_lead.get("name"):
            desc += f" with {call_lead.get('name')}"
        event = _event_base(
            event_id=f"call-{call.id}",
            source="call",
            raw_type="CALL",
            description=desc,
            created_at=getattr(call, "created_at", None),
            lead=call_lead,
            employee_id=getattr(call, "employee_id", None),
            employee_names=employee_names,
            related_entity_type="CALL",
            related_entity_id=call.id,
        )
        _finalize_event(event, "CALL")
        _enrich_call_event(event, call)
        events.append(event)

    # 4. CallNote supplements -------------------------------------------
    note_rows = (
        db.query(CallNote)
        .filter(CallNote.lead_id.in_(scoped_lead_id_list))
        .order_by(CallNote.created_at.desc(), CallNote.id.desc())
        .all()
    ) if scoped_lead_id_list else []
    for note in note_rows:
        if note.lead_id not in event_lead_ids:
            continue
        if note.created_by is not None and note.created_by not in set(scope_ids):
            continue
        if employee_filter is not None and note.created_by != employee_filter:
            continue
        if allowed_employee_ids is not None and (note.created_by is None or note.created_by not in allowed_employee_ids):
            continue
        existing_note_event = _proximity_match_event(
            events,
            lead_id=note.lead_id,
            created_at=getattr(note, "created_at", None),
            canonical="NOTE",
            raw_canonicals={"NOTE"},
        )
        if existing_note_event is not None:
            # The base activity log often stores only a generic label (for
            # example "Call note added"). Enrich that same event with the real
            # note content instead of creating a duplicate row.
            creator_name = employee_names.get(note.created_by) if note.created_by else None
            desc = call_note_description(note, creator_name)
            existing_note_event["description"] = _sanitize_activity_description(desc)
            existing_note_event["note_id"] = note.id
            existing_note_event["note"] = note.note
            existing_note_event["call_id"] = (
                existing_note_event.get("call_id") or getattr(note, "call_id", None)
            )
            if existing_note_event.get("source") == "activity":
                existing_note_event["raw_type"] = (
                    "CALL_NOTE_EDITED"
                    if desc.startswith("Call note edited")
                    else "CALL_NOTE_ADDED"
                )
            continue
        creator_name = employee_names.get(note.created_by) if note.created_by else None
        desc = call_note_description(note, creator_name)
        event = _event_base(
            event_id=f"note-{note.id}",
            source="note",
            raw_type="CALL_NOTE_EDITED" if desc.startswith("Call note edited") else "CALL_NOTE_ADDED",
            description=desc,
            created_at=getattr(note, "created_at", None),
            lead=_lead_info(note.lead_id),
            employee_id=note.created_by,
            employee_names=employee_names,
            related_entity_type="CALL",
            related_entity_id=getattr(note, "call_id", None),
        )
        event.update(
            {
                "call_id": getattr(note, "call_id", None),
                "note_id": note.id,
                "note": note.note,
            }
        )
        _finalize_event(event, "NOTE")
        events.append(event)

    # 5. Follow-up supplements ------------------------------------------
    if scoped_lead_id_list:
        followup_rows = (
            db.query(Followup)
            .filter(
                Followup.lead_id.in_(scoped_lead_id_list),
                Followup.assigned_to.in_(scope_ids),
            )
            .order_by(Followup.id.asc())
            .all()
        ) if scope_ids else []
    else:
        followup_rows = []
    today = get_ist_now().date()
    for followup in followup_rows:
        if followup.lead_id not in event_lead_ids:
            continue
        if allowed_employee_ids is not None and followup.assigned_to not in allowed_employee_ids:
            continue
        if employee_filter is not None and followup.assigned_to != employee_filter:
            continue
        base_followup_fields = {
            "followup_id": followup.id,
            "followup_date": followup.followup_date.isoformat() if followup.followup_date else None,
            "followup_time": followup.followup_time,
            "followup_status": followup.status,
            "followup_priority": followup.priority,
            "followup_type": followup.followup_type,
            "assigned_to_id": followup.assigned_to,
            "assigned_to_name": employee_names.get(followup.assigned_to),
            "notes": followup.notes,
        }
        creator_id = followup.created_by or followup.assigned_to
        created_ts = getattr(followup, "created_at", None)
        existing_created = _proximity_match_event(
            events,
            lead_id=followup.lead_id,
            created_at=created_ts,
            canonical="FOLLOWUP_CREATED",
            raw_canonicals={"FOLLOWUP_CREATED"},
            related_entity_type="FOLLOWUP",
            related_entity_id=followup.id,
        )
        if existing_created is not None:
            # Reuse the existing activity row but expose the structured
            # follow-up fields expected by the timeline UI.
            existing_created.update(base_followup_fields)
        if existing_created is None:
            desc = (
                f"Follow-up scheduled for {followup.followup_date.isoformat()}"
                + (f" at {followup.followup_time}" if followup.followup_time else "")
                + (f" · {followup.notes}" if followup.notes else "")
            )
            event = _event_base(
                event_id=f"followup-{followup.id}-created",
                source="followup",
                raw_type="FOLLOWUP_CREATED",
                description=desc,
                created_at=created_ts,
                lead=_lead_info(followup.lead_id),
                employee_id=creator_id,
                employee_names=employee_names,
                related_entity_type="FOLLOWUP",
                related_entity_id=followup.id,
            )
            event.update(base_followup_fields)
            _finalize_event(event, "FOLLOWUP_CREATED")
            events.append(event)
        status_lower = (followup.status or "").strip().lower()
        if status_lower == "completed" or getattr(followup, "completed_at", None):
            completed_ts = getattr(followup, "completed_at", None) or getattr(followup, "updated_at", None)
            existing_completed = _proximity_match_event(
                events,
                lead_id=followup.lead_id,
                created_at=completed_ts,
                canonical="FOLLOWUP_COMPLETED",
                raw_canonicals={"FOLLOWUP_COMPLETED"},
                related_entity_type="FOLLOWUP",
                related_entity_id=followup.id,
            )
            if existing_completed is not None:
                existing_completed.update(base_followup_fields)
            if existing_completed is None:
                completed_by = getattr(followup, "completed_by", None) or followup.assigned_to
                event = _event_base(
                    event_id=f"followup-{followup.id}-completed",
                    source="followup",
                    raw_type="FOLLOWUP_COMPLETED",
                    description=f"Follow-up completed for {followup.followup_date.isoformat()}",
                    created_at=completed_ts,
                    lead=_lead_info(followup.lead_id),
                    employee_id=completed_by,
                    employee_names=employee_names,
                    related_entity_type="FOLLOWUP",
                    related_entity_id=followup.id,
                )
                event.update(base_followup_fields)
                _finalize_event(event, "FOLLOWUP_COMPLETED")
                events.append(event)
        if status_lower in ("cancelled", "canceled") or getattr(followup, "cancelled_at", None):
            cancelled_ts = getattr(followup, "cancelled_at", None) or getattr(followup, "updated_at", None)
            existing_cancelled = _proximity_match_event(
                events,
                lead_id=followup.lead_id,
                created_at=cancelled_ts,
                canonical="FOLLOWUP_CANCELLED",
                raw_canonicals={"FOLLOWUP_CANCELLED"},
                related_entity_type="FOLLOWUP",
                related_entity_id=followup.id,
            )
            if existing_cancelled is not None:
                existing_cancelled.update(base_followup_fields)
            if existing_cancelled is None:
                cancelled_by = getattr(followup, "cancelled_by", None) or followup.assigned_to
                event = _event_base(
                    event_id=f"followup-{followup.id}-cancelled",
                    source="followup",
                    raw_type="FOLLOWUP_CANCELLED",
                    description=f"Follow-up cancelled for {followup.followup_date.isoformat()}",
                    created_at=cancelled_ts,
                    lead=_lead_info(followup.lead_id),
                    employee_id=cancelled_by,
                    employee_names=employee_names,
                    related_entity_type="FOLLOWUP",
                    related_entity_id=followup.id,
                )
                event.update(base_followup_fields)
                _finalize_event(event, "FOLLOWUP_CANCELLED")
                events.append(event)

    # 6. Quotation supplements ------------------------------------------
    if scoped_lead_id_list:
        quotation_query = db.query(Quotation).filter(
            Quotation.lead_id.in_(scoped_lead_id_list)
        )
        scope_id_set = set(scope_ids)
        quotation_rows = quotation_query.order_by(Quotation.created_at.desc(), Quotation.id.desc()).all()
    else:
        quotation_rows = []
    for quotation in quotation_rows:
        if quotation.lead_id not in event_lead_ids:
            continue
        if quotation.created_by is not None and quotation.created_by not in set(scope_ids):
            continue
        if quotation.assigned_to is not None and quotation.assigned_to not in set(scope_ids):
            continue
        if employee_filter is not None and (quotation.created_by or quotation.assigned_to) != employee_filter:
            continue
        doc_number = getattr(quotation, "doc_number", None)
        if employee_filter is not None or allowed_employee_ids is not None:
            if allowed_employee_ids is not None and (quotation.created_by or quotation.assigned_to) not in allowed_employee_ids:
                continue
        # Dedupe by document number anywhere in an existing QUOTATION event or proximity.
        deduped = False
        doc_needle = str(doc_number or "").strip().lower()
        for event in events:
            if event.get("lead_id") != quotation.lead_id:
                continue
            if event.get("activity_type") != "QUOTATION":
                continue
            if doc_needle and doc_needle in (event.get("description") or "").lower():
                deduped = True
                break
        if deduped or _proximity_match(
            events,
            lead_id=quotation.lead_id,
            created_at=getattr(quotation, "created_at", None),
            canonical="QUOTATION",
            raw_canonicals={"QUOTATION"},
        ):
            continue
        employee_id = quotation.created_by or quotation.assigned_to
        doc_type = (getattr(quotation, "doc_type", None) or "quotation").replace("_", " ").title()
        desc = f"{doc_type} {doc_number or ''} created"
        if getattr(quotation, "grand_total", None) is not None:
            desc += f" · ₹{float(quotation.grand_total or 0):,.2f}"
        event = _event_base(
            event_id=f"quotation-{quotation.id}",
            source="quotation",
            raw_type=f"QUOTATION_{_token(getattr(quotation, 'doc_type', None) or 'CREATED')}",
            description=desc.strip(),
            created_at=getattr(quotation, "created_at", None),
            lead=_lead_info(quotation.lead_id),
            employee_id=employee_id,
            employee_names=employee_names,
            related_entity_type="QUOTATION",
            related_entity_id=quotation.id,
        )
        event.update(
            {
                "quotation_id": quotation.id,
                "doc_type": getattr(quotation, "doc_type", None),
                "doc_number": doc_number,
                "quotation_status": getattr(quotation, "status", None),
                "payment_status": getattr(quotation, "payment_status", None),
                "grand_total": float(getattr(quotation, "grand_total", 0) or 0),
                "customer_name": getattr(quotation, "customer_name", None),
                "company_name": getattr(quotation, "company_name", None),
            }
        )
        _finalize_event(event, "QUOTATION")
        events.append(event)

    # 7. LeadAssignment supplements -------------------------------------
    assignment_rows = (
        db.query(LeadAssignment)
        .filter(LeadAssignment.lead_id.in_(scoped_lead_id_list))
        .order_by(LeadAssignment.assigned_at.asc(), LeadAssignment.id.asc())
        .all()
    ) if scoped_lead_id_list else []
    seen_assignment_leads: Set[int] = set()
    for assignment in assignment_rows:
        if assignment.lead_id not in event_lead_ids:
            continue
        if (getattr(assignment, "assignment_method", "") or "").upper() == "TRIAL_SUPPORT":
            continue
        if assignment.assigned_to not in set(scope_ids):
            continue
        if assignment.assigned_by is not None and assignment.assigned_by not in set(scope_ids):
            continue
        if employee_filter is not None and assignment.assigned_to != employee_filter:
            continue
        if allowed_employee_ids is not None and assignment.assigned_to not in allowed_employee_ids:
            continue
        first_assignment = assignment.lead_id not in seen_assignment_leads
        seen_assignment_leads.add(assignment.lead_id)
        canonical = "LEAD_ASSIGNED" if first_assignment else "LEAD_REASSIGNED"
        if _proximity_match(
            events,
            lead_id=assignment.lead_id,
            created_at=getattr(assignment, "assigned_at", None),
            canonical=canonical,
            raw_canonicals={canonical},
            related_entity_type="ASSIGNMENT",
            related_entity_id=assignment.id,
        ):
            continue
        assignee_name = employee_names.get(assignment.assigned_to)
        assigner_name = employee_names.get(assignment.assigned_by) if assignment.assigned_by else None
        verb = "assigned to" if first_assignment else "reassigned to"
        desc = f"Lead {verb} {assignee_name or 'employee'}"
        if assigner_name:
            desc += f" by {assigner_name}"
        event = _event_base(
            event_id=f"assignment-{assignment.id}",
            source="assignment",
            raw_type="ASSIGNED" if first_assignment else "ASSIGNMENT_CHANGED",
            description=desc,
            created_at=getattr(assignment, "assigned_at", None),
            lead=_lead_info(assignment.lead_id),
            employee_id=assignment.assigned_to,
            employee_names=employee_names,
            related_entity_type="ASSIGNMENT",
            related_entity_id=assignment.id,
        )
        event.update(
            {
                "assigned_to_id": assignment.assigned_to,
                "assigned_to_name": assignee_name,
                "assigned_by_id": assignment.assigned_by,
                "assigned_by_name": assigner_name,
                "assignment_method": getattr(assignment, "assignment_method", None),
                "notes": getattr(assignment, "notes", None),
            }
        )
        _finalize_event(event, canonical)
        events.append(event)

    # 8. LeadStatusHistory supplements ----------------------------------
    history_rows = (
        db.query(LeadStatusHistory)
        .filter(LeadStatusHistory.lead_id.in_(scoped_lead_id_list))
        .order_by(LeadStatusHistory.changed_at.asc(), LeadStatusHistory.id.asc())
        .all()
    ) if scoped_lead_id_list else []
    for history in history_rows:
        if history.lead_id not in event_lead_ids:
            continue
        if history.changed_by is not None and history.changed_by not in set(scope_ids):
            continue
        if employee_filter is not None and history.changed_by != employee_filter:
            continue
        if allowed_employee_ids is not None and (history.changed_by is None or history.changed_by not in allowed_employee_ids):
            continue
        canonical = _status_change_canonical(
            getattr(history, "old_status", None), getattr(history, "new_status", None)
        )
        old_tok = status_token(getattr(history, "old_status", None))
        new_tok = status_token(getattr(history, "new_status", None))
        matched = False
        ts = _as_naive(getattr(history, "changed_at", None))
        for event in events:
            if event.get("lead_id") != history.lead_id:
                continue
            if event.get("activity_type") != canonical:
                continue
            ev_new = status_token(event.get("new_status") or event.get("lead_status"))
            ev_old = status_token(event.get("old_status"))
            if event.get("new_status") or event.get("old_status"):
                if ev_new == new_tok and (not ev_old or not old_tok or ev_old == old_tok):
                    matched = True
                    break
            elif ts is not None and event.get("_ts") is not None:
                if abs((ts - event["_ts"]).total_seconds()) <= ACTIVITY_PROXIMITY_SECONDS:
                    matched = True
                    break
        if matched:
            continue
        old_label = getattr(history, "old_status", None) or "—"
        new_label = getattr(history, "new_status", None) or "—"
        event = _event_base(
            event_id=f"status-history-{history.id}",
            source="status_history",
            raw_type="STATUS_CHANGED",
            description=f"Status changed from {old_label} to {new_label}",
            created_at=getattr(history, "changed_at", None),
            lead=_lead_info(history.lead_id),
            employee_id=getattr(history, "changed_by", None),
            employee_names=employee_names,
            related_entity_type="LEAD",
            related_entity_id=history.lead_id,
        )
        event.update(
            {
                "old_status": getattr(history, "old_status", None),
                "new_status": getattr(history, "new_status", None),
            }
        )
        _finalize_event(event, canonical, {"old_status": getattr(history, "old_status", None), "new_status": getattr(history, "new_status", None)})
        events.append(event)

    # 9. Lead creation fallback -----------------------------------------
    created_leads_with_events = {
        event.get("lead_id")
        for event in events
        if event.get("activity_type") == "LEAD_CREATED"
    }
    for lead_id in scoped_lead_id_list:
        if lead_id in created_leads_with_events:
            continue
        info = lead_map[lead_id]
        if employee_filter is not None and info.get("assigned_to") != employee_filter:
            continue
        if allowed_employee_ids is not None and info.get("assigned_to") not in allowed_employee_ids:
            continue
        event = _event_base(
            event_id=f"lead-created-{lead_id}",
            source="lead",
            raw_type="CREATED",
            description="Lead created",
            created_at=info.get("created_at"),
            lead=_lead_info(lead_id),
            employee_id=info.get("assigned_to"),
            employee_names=employee_names,
            related_entity_type="LEAD",
            related_entity_id=lead_id,
        )
        _finalize_event(event, "LEAD_CREATED")
        events.append(event)

    # 10. Filters at event level ----------------------------------------
    raw_type_filter = filters.get("activity_type")
    if raw_type_filter and str(raw_type_filter).strip().lower() not in ("all", ""):
        wanted = str(raw_type_filter).strip()
        wanted_token = _token(wanted)
        allowed_types = {
            wanted.upper(),
            _token(wanted),
        }
        mapped = map_canonical_activity(wanted, None).get("activity_type")
        if mapped:
            allowed_types.add(mapped)
        events = [
            event
            for event in events
            if (event.get("activity_type") or "").upper() in allowed_types
            or (event.get("raw_type") or "").upper() == wanted.upper()
            or _token(event.get("raw_type")) == wanted_token
        ]
    if employee_filter is not None:
        events = [event for event in events if event.get("employee_id") == employee_filter]
    if allowed_employee_ids is not None:
        events = [
            event
            for event in events
            if event.get("employee_id") in allowed_employee_ids
            or event.get("assigned_to_id") in allowed_employee_ids
        ]
    if lead_filter is not None:
        events = [event for event in events if event.get("lead_id") == lead_filter]
    if lead_status_filter and str(lead_status_filter).strip().lower() not in ("all", ""):
        allowed_lead_ids = set(lead_map.keys())
        events = [event for event in events if event.get("lead_id") in allowed_lead_ids]
    if start_dt is not None or end_dt is not None:
        range_events = []
        for event in events:
            ts = event.get("_ts")
            if ts is None:
                continue
            if start_dt is not None and ts < start_dt:
                continue
            if end_dt is not None and ts >= end_dt:
                continue
            range_events.append(event)
        events = range_events
    search = filters.get("search")
    if search and str(search).strip():
        needle = str(search).strip().lower()
        events = [
            event
            for event in events
            if needle in (event.get("description") or "").lower()
            or needle in (event.get("lead_name") or "").lower()
            or needle in (event.get("employee_name") or "").lower()
            or needle in (event.get("lead_phone") or "").lower()
            or needle in (event.get("activity_type") or "").lower()
        ]

    # Sort and paginate -------------------------------------------------
    descending = str(order or "desc").lower() != "asc"
    events.sort(
        key=lambda event: (
            event.get("_ts") or datetime.min,
            str(event.get("id") or ""),
        ),
        reverse=descending,
    )
    total = len(events)
    page_events = events
    if offset and offset > 0:
        page_events = page_events[int(offset):]
    if limit is not None:
        page_events = page_events[: int(limit)]
    cleaned = [_strip_event_internals(event) for event in page_events]

    result: Dict[str, Any] = {
        "activities": cleaned,
        "events": cleaned,
        "total": total,
        "limit": limit,
        "offset": int(offset or 0),
        "order": "desc" if descending else "asc",
    }
    if include_summary:
        counts: Dict[str, int] = {}
        for event in events:
            key = event.get("activity_type") or "ACTIVITY"
            counts[key] = counts.get(key, 0) + 1
        result["summary"] = {
            "total": total,
            "by_type": counts,
        }
    return result


# ---------------------------------------------------------------------------
# Hierarchy overview / options / assignment
# ---------------------------------------------------------------------------
def _role_rank(employee: Employee) -> int:
    return HIERARCHY_ROLE_RANK.get(normalize_role(employee.role), 0)


def _build_parent_map(
    db: Session,
    scope: SalesScope,
    employees: Sequence[Employee],
) -> Dict[int, Optional[int]]:
    node_ids = {emp.id for emp in employees}
    user_ids = [emp.user_id for emp in employees if emp.user_id]
    users: Dict[int, User] = {}
    if user_ids:
        users = {
            user.id: user
            for user in db.query(User).filter(User.id.in_(user_ids)).all()
        }
    employee_by_user = {
        emp.user_id: emp.id for emp in employees if getattr(emp, "user_id", None)
    }
    parent_map: Dict[int, Optional[int]] = {}
    for emp in employees:
        parent: Optional[int] = None
        if emp.manager_id and emp.manager_id in node_ids and emp.manager_id != emp.id:
            parent = emp.manager_id
        elif emp.reporting_manager_id:
            ref = emp.reporting_manager_id
            if ref in employee_by_user and employee_by_user[ref] != emp.id:
                parent = employee_by_user[ref]
            elif ref in node_ids and ref != emp.id:
                parent = ref
        elif emp.user_id:
            linked_user = users.get(emp.user_id)
            ref = getattr(linked_user, "reporting_manager_id", None) if linked_user else None
            if ref:
                if ref in employee_by_user and employee_by_user[ref] != emp.id:
                    parent = employee_by_user[ref]
                elif ref in node_ids and ref != emp.id:
                    parent = ref
        parent_map[emp.id] = parent

    # The signed-in manager/lead root must always sit at the top of the view.
    if scope.actor.own_employee_id and scope.actor.own_employee_id in node_ids:
        parent_map[scope.actor.own_employee_id] = None

    # Break any pre-existing cycles deterministically: highest role rank wins,
    # then the lowest employee id.
    employee_map = {emp.id: emp for emp in employees}

    def _find_cycle() -> Optional[List[int]]:
        for start in parent_map:
            seen: Dict[int, int] = {}
            path: List[int] = []
            node: Optional[int] = start
            while node is not None:
                if node in seen:
                    return path[seen[node]:]
                seen[node] = len(path)
                path.append(node)
                node = parent_map.get(node)
        return None

    for _ in range(len(parent_map) + 1):
        cycle = _find_cycle()
        if not cycle:
            break
        leader = max(
            cycle,
            key=lambda eid: (_role_rank(employee_map[eid]), -eid),
        )
        parent_map[leader] = None
    return parent_map


def _hierarchy_relationship_metadata(
    emp: Employee,
    parent_map: Dict[int, Optional[int]],
    employees_by_id: Dict[int, Employee],
) -> Dict[str, Any]:
    parent_id = parent_map.get(emp.id)
    parent_emp = employees_by_id.get(parent_id) if parent_id else None
    manager_role = normalize_role(parent_emp.role) if parent_emp else None
    sales_lead_id: Optional[int] = None
    sales_lead_name: Optional[str] = None
    if normalize_role(emp.role) == ROLE_SALES_LEAD:
        sales_lead_id, sales_lead_name = emp.id, emp.name
    else:
        visited: Set[int] = {emp.id}
        cursor = parent_id
        while cursor and cursor in employees_by_id:
            if cursor in visited:
                break
            visited.add(cursor)
            ancestor = employees_by_id[cursor]
            if normalize_role(ancestor.role) == ROLE_SALES_LEAD:
                sales_lead_id, sales_lead_name = ancestor.id, ancestor.name
                break
            cursor = parent_map.get(cursor)
    return {
        "manager_employee_id": parent_emp.id if parent_emp else None,
        "manager_name": parent_emp.name if parent_emp else None,
        "manager_role": manager_role,
        "reporting_to_employee_id": parent_emp.id if parent_emp else None,
        "reporting_to_name": parent_emp.name if parent_emp else None,
        "reporting_to_role": manager_role,
        "sales_lead_id": sales_lead_id,
        "sales_lead_name": sales_lead_name,
    }


def get_sales_hierarchy_overview(
    user: User,
    db: Session,
    *,
    period_type: Optional[str] = None,
    period_year: Optional[int] = None,
    period_month: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> Dict[str, Any]:
    actor = resolve_sales_actor(user, db)
    require_hierarchy_access(actor)
    scope = resolve_sales_scope(actor, db)
    period = resolve_period(
        period_type=period_type,
        period_year=period_year,
        period_month=period_month,
        start_date=start_date,
        end_date=end_date,
    )
    metrics_bundle = _collect_metrics_buckets(db, scope, period)

    employees = (
        db.query(Employee)
        .filter(Employee.id.in_(scope.scope_ids))
        .order_by(Employee.id.asc())
        .all()
        if scope.scope_ids
        else []
    )
    employee_map = {emp.id: emp for emp in employees}
    active_ids = _active_employee_ids(db, [e.id for e in employees])
    last_map = _last_activity_map(db, scope, [e.id for e in employees])
    parent_map = _build_parent_map(db, scope, employees)

    children_map: Dict[int, List[int]] = {eid: [] for eid in employee_map}
    roots: List[int] = []
    for emp in employees:
        parent = parent_map.get(emp.id)
        if parent and parent in employee_map and parent != emp.id:
            children_map[parent].append(emp.id)
        else:
            roots.append(emp.id)

    def _node_sort_key(eid: int) -> Tuple[int, str, int]:
        emp = employee_map[eid]
        return (-_role_rank(emp), (emp.name or "").lower(), emp.id)

    for eid in children_map:
        children_map[eid].sort(key=_node_sort_key)
    roots.sort(key=_node_sort_key)

    flat_nodes: List[Dict[str, Any]] = []
    built: Set[int] = set()

    def _build_node(eid: int) -> Optional[Dict[str, Any]]:
        if eid in built or eid not in employee_map:
            return None
        built.add(eid)
        emp = employee_map[eid]
        own_metrics = normalize_employee_metrics(
            metrics_bundle["facts"].get(eid, _finalize_metrics(_empty_metrics()))
        )
        meta = _hierarchy_relationship_metadata(emp, parent_map, employee_map)
        node = serialize_employee_row(
            emp,
            own_metrics,
            last_activity_at=last_map.get(eid),
            manager_employee_id=meta["manager_employee_id"],
            manager_name=meta["manager_name"],
            manager_role=meta["manager_role"],
            sales_lead_id=meta["sales_lead_id"],
            sales_lead_name=meta["sales_lead_name"],
        )
        node["parent_employee_id"] = meta["manager_employee_id"]
        node["manager_employee_id"] = meta["manager_employee_id"]
        node["manager_name"] = meta["manager_name"]
        node["manager_role"] = meta["manager_role"]
        node["reporting_to_employee_id"] = meta["reporting_to_employee_id"]
        node["reporting_to_name"] = meta["reporting_to_name"]
        node["reporting_to_role"] = meta["reporting_to_role"]
        node["sales_lead_id"] = meta["sales_lead_id"]
        node["sales_lead_name"] = meta["sales_lead_name"]
        node["metrics"] = own_metrics
        child_nodes = []
        for child_id in children_map.get(eid, []):
            child_node = _build_node(child_id)
            if child_node is not None:
                child_nodes.append(child_node)
        subtree_metrics = combine_metrics(
            [own_metrics] + [child["totals"] for child in child_nodes]
        )
        node["totals"] = subtree_metrics
        node["branch"] = subtree_metrics
        node["team_size"] = sum(1 + int(child.get("team_size") or 0) for child in child_nodes)
        node["child_count"] = len(child_nodes)
        node["children"] = child_nodes
        flat = {key: value for key, value in node.items() if key != "children"}
        flat["parent_employee_id"] = meta["manager_employee_id"]
        flat_nodes.append(flat)
        return node

    root_nodes: List[Dict[str, Any]] = []
    for root_id in roots:
        node = _build_node(root_id)
        if node is not None:
            root_nodes.append(node)
    # Defensive: include any node not reachable from a root (should not happen
    # after cycle breaking, but keeps the flat index complete).
    for eid in employee_map:
        if eid not in built:
            node = _build_node(eid)
            if node is not None:
                root_nodes.append(node)

    summary = _summary_from_overall(
        metrics_bundle["overall"],
        employees=employees,
        active_ids=active_ids,
    )
    role_counts = {"SALES_MANAGER": 0, "SALES_LEAD": 0, "SALES_EXECUTIVE": 0}
    for emp in employees:
        role = normalize_role(emp.role)
        if role in role_counts:
            role_counts[role] += 1

    return {
        "role": actor.role,
        "department": SALES_DEPARTMENT,
        "lead": serialize_actor(actor),
        "period": public_period(period),
        "root_employee_id": (
            root_nodes[0]["employee_id"] if len(root_nodes) == 1 else None
        ),
        "roots": root_nodes,
        "tree": root_nodes,
        "nodes": flat_nodes,
        "totals": summary,
        "summary": summary,
        "metrics": summary,
        "employee_count": len(employees),
        "role_counts": role_counts,
        "scope": {
            "scope_ids": list(scope.scope_ids),
            "include_unassigned": scope.include_unassigned,
            "own_employee_id": scope.own_employee_id,
        },
    }


def _hierarchy_option(emp: Employee, parent_map: Dict[int, Optional[int]], employees_by_id: Dict[int, Employee]) -> Dict[str, Any]:
    meta = _hierarchy_relationship_metadata(emp, parent_map, employees_by_id)
    return {
        "employee_id": emp.id,
        "id": emp.id,
        "employee_code": employee_code(emp.id),
        "name": emp.name,
        "email": emp.email,
        "phone": emp.phone,
        "contact": emp.phone,
        "role": normalize_role(emp.role),
        "role_label": canonical_role_label(emp.role),
        "designation": _employee_designation(emp),
        "status": (emp.status or "ACTIVE").upper(),
        "manager_employee_id": meta["manager_employee_id"],
        "manager_name": meta["manager_name"],
        "manager_role": meta["manager_role"],
        "reporting_to_employee_id": meta["reporting_to_employee_id"],
        "reporting_to_name": meta["reporting_to_name"],
        "reporting_to_role": meta["reporting_to_role"],
        "sales_lead_id": meta["sales_lead_id"],
        "sales_lead_name": meta["sales_lead_name"],
    }


def get_sales_hierarchy_options(user: User, db: Session) -> Dict[str, Any]:
    actor = resolve_sales_actor(user, db)
    require_hierarchy_access(actor)
    scope = resolve_sales_scope(actor, db)
    employees = (
        db.query(Employee)
        .filter(Employee.id.in_(scope.scope_ids))
        .order_by(Employee.name.asc())
        .all()
        if scope.scope_ids
        else []
    )
    employees_by_id = {emp.id: emp for emp in employees}
    parent_map = _build_parent_map(db, scope, employees)

    def _active(emp: Employee) -> bool:
        return (emp.status or "ACTIVE").upper() == "ACTIVE"

    options: Dict[int, Dict[str, Any]] = {
        emp.id: _hierarchy_option(emp, parent_map, employees_by_id) for emp in employees
    }
    active_employees = [emp for emp in employees if _active(emp)]

    sales_managers = [
        options[e.id] for e in active_employees if normalize_role(e.role) == ROLE_SALES_MANAGER
    ]
    sales_leads = [
        options[e.id] for e in active_employees if normalize_role(e.role) == ROLE_SALES_LEAD
    ]
    sales_executives = [
        options[e.id] for e in active_employees if normalize_role(e.role) == ROLE_SALES_EXECUTIVE
    ]

    if actor.role == ROLE_ADMIN:
        assignable_employees = [
            options[e.id]
            for e in active_employees
            if normalize_role(e.role) in (ROLE_SALES_LEAD, ROLE_SALES_EXECUTIVE)
        ]
        manager_options_by_role = {
            ROLE_SALES_LEAD: sales_managers,
            ROLE_SALES_EXECUTIVE: [*sales_managers, *sales_leads],
        }
        managers = [*sales_managers, *sales_leads]
        can_assign_leads = True
    else:
        # Sales Manager: only their branch's Sales Executives, under a Sales
        # Lead or Sales Manager (including themselves) inside the same branch.
        scope_set = set(scope.scope_ids)
        assignable_employees = [
            options[e.id]
            for e in active_employees
            if normalize_role(e.role) == ROLE_SALES_EXECUTIVE and e.id in scope_set
        ]
        manager_options = [
            options[e.id]
            for e in active_employees
            if e.id in scope_set
            and normalize_role(e.role) in (ROLE_SALES_LEAD, ROLE_SALES_MANAGER)
        ]
        manager_options_by_role = {
            ROLE_SALES_LEAD: [],
            ROLE_SALES_EXECUTIVE: manager_options,
        }
        managers = manager_options
        can_assign_leads = False

    return {
        "role": actor.role,
        "department": SALES_DEPARTMENT,
        "lead": serialize_actor(actor),
        "can_assign": True,
        "can_assign_sales_leads": can_assign_leads,
        "can_assign_sales_executives": True,
        "employees": list(options.values()),
        "sales_managers": sales_managers,
        "sales_leads": sales_leads,
        "sales_executives": sales_executives,
        "managers": managers,
        "assignable_employees": assignable_employees,
        "manager_options_by_employee_role": manager_options_by_role,
        "rules": {
            "SALES_LEAD": "Sales Lead reports to a Sales Manager.",
            "SALES_EXECUTIVE": "Sales Executive reports to a Sales Lead or Sales Manager.",
        },
    }


def _resolve_manager_employee(
    db: Session,
    manager_employee_id: Optional[int],
    reporting_manager_id: Optional[int],
) -> Employee:
    if manager_employee_id is not None:
        manager = db.query(Employee).filter(Employee.id == int(manager_employee_id)).first()
        if not manager:
            raise _http_error(status.HTTP_404_NOT_FOUND, "Manager employee not found.")
        return manager
    if reporting_manager_id is not None:
        ref = int(reporting_manager_id)
        manager = db.query(Employee).filter(Employee.id == ref).first()
        if manager:
            return manager
        manager = db.query(Employee).filter(Employee.user_id == ref).first()
        if manager:
            return manager
        raise _http_error(status.HTTP_404_NOT_FOUND, "Reporting manager not found.")
    raise _http_error(
        status.HTTP_400_BAD_REQUEST, "manager_employee_id is required."
    )


def assign_sales_hierarchy(
    user: User,
    db: Session,
    *,
    employee_id: int,
    manager_employee_id: Optional[int] = None,
    reporting_manager_id: Optional[int] = None,
) -> Dict[str, Any]:
    actor = resolve_sales_actor(user, db)
    require_hierarchy_access(actor)
    scope = resolve_sales_scope(actor, db)

    employee = db.query(Employee).filter(Employee.id == int(employee_id)).first()
    if not employee:
        raise _http_error(status.HTTP_404_NOT_FOUND, "Employee not found.")
    manager = _resolve_manager_employee(db, manager_employee_id, reporting_manager_id)

    if (employee.status or "ACTIVE").upper() != "ACTIVE":
        raise _http_error(status.HTTP_400_BAD_REQUEST, "Cannot reassign an inactive employee.")
    if (manager.status or "ACTIVE").upper() != "ACTIVE":
        raise _http_error(status.HTTP_400_BAD_REQUEST, "Cannot assign to an inactive manager.")

    roster_ids = {emp.id for emp in _sales_roster(db)}
    if employee.id not in roster_ids:
        raise _http_error(
            status.HTTP_400_BAD_REQUEST,
            "Only Sales department employees can be assigned in the Sales hierarchy.",
        )
    if manager.id not in roster_ids:
        raise _http_error(
            status.HTTP_400_BAD_REQUEST,
            "The reporting manager must be a Sales department employee.",
        )

    target_role = normalize_role(employee.role)
    manager_role = normalize_role(manager.role)
    if target_role not in (ROLE_SALES_LEAD, ROLE_SALES_EXECUTIVE):
        raise _http_error(
            status.HTTP_400_BAD_REQUEST,
            "Only Sales Leads and Sales Executives can be reassigned through the Sales hierarchy.",
        )
    if manager_role not in (ROLE_SALES_MANAGER, ROLE_SALES_LEAD):
        raise _http_error(
            status.HTTP_400_BAD_REQUEST,
            "The reporting manager must be an active Sales Manager or Sales Lead.",
        )
    if target_role == ROLE_SALES_LEAD and manager_role != ROLE_SALES_MANAGER:
        raise _http_error(
            status.HTTP_400_BAD_REQUEST,
            "A Sales Lead must report to a Sales Manager.",
        )

    same_person = employee.id == manager.id or (
        employee.user_id and manager.user_id and employee.user_id == manager.user_id
    )
    if same_person:
        raise _http_error(
            status.HTTP_400_BAD_REQUEST,
            "An employee cannot be their own reporting manager.",
        )

    if actor.role == ROLE_SALES_MANAGER:
        if target_role != ROLE_SALES_EXECUTIVE:
            raise _http_error(
                status.HTTP_403_FORBIDDEN,
                "Sales Managers can only reassign Sales Executives in their team.",
            )
        if employee.id not in set(scope.scope_ids):
            raise _http_error(
                status.HTTP_403_FORBIDDEN,
                "Employee is outside your authorized Sales branch.",
            )
        if manager.id not in set(scope.scope_ids):
            raise _http_error(
                status.HTTP_403_FORBIDDEN,
                "Reporting manager is outside your authorized Sales branch.",
            )
    elif actor.role != ROLE_ADMIN:
        raise _http_error(
            status.HTTP_403_FORBIDDEN,
            "Only Admins and Sales Managers can change the Sales hierarchy.",
        )

    # Circular reporting check across both User and Employee links.
    graph = _HierarchyGraph(db).build()
    target_starts: List[Tuple[str, int]] = [("emp", employee.id)]
    if employee.user_id:
        target_starts.append(("user", employee.user_id))
    manager_nodes: Set[Tuple[str, int]] = {("emp", manager.id)}
    if manager.user_id:
        manager_nodes.add(("user", manager.user_id))
    for start_node in target_starts:
        descendants = graph.descendants(start_node)
        if descendants & manager_nodes:
            raise _http_error(
                status.HTTP_400_BAD_REQUEST,
                "Circular reporting hierarchy detected. The selected manager already reports to this employee.",
            )

    previous_manager_info = _manager_lookup(db, [employee]).get(employee.id) or {}
    previous_manager_name = previous_manager_info.get("name")
    previous_manager_id = previous_manager_info.get("employee_id")
    previous_snapshot = {
        "manager_employee_id": employee.manager_id,
        "employee_reporting_manager_id": employee.reporting_manager_id,
        "user_reporting_manager_id": None,
        "resolved_manager_employee_id": previous_manager_id,
        "resolved_manager_name": previous_manager_name,
    }

    target_user = (
        db.query(User).filter(User.id == employee.user_id).first()
        if employee.user_id
        else None
    )
    manager_user = (
        db.query(User).filter(User.id == manager.user_id).first()
        if manager.user_id
        else None
    )
    if target_user is not None:
        previous_snapshot["user_reporting_manager_id"] = target_user.reporting_manager_id

    if manager_user is not None:
        employee.manager_id = manager.id
        employee.reporting_manager_id = manager_user.id
        if target_user is not None:
            target_user.reporting_manager_id = manager_user.id
    else:
        employee.manager_id = manager.id
        employee.reporting_manager_id = manager.id
        if target_user is not None:
            target_user.reporting_manager_id = None

    audit_details = {
        "actor_user_id": actor.user.id,
        "actor_employee_id": actor.own_employee_id,
        "actor_role": actor.role,
        "employee_id": employee.id,
        "employee_name": employee.name,
        "employee_role": target_role,
        "new_manager_employee_id": manager.id,
        "new_manager_name": manager.name,
        "new_manager_role": manager_role,
        "new_manager_user_id": manager_user.id if manager_user else None,
        "previous": previous_snapshot,
        "target_user_id": target_user.id if target_user else None,
    }
    audit = AuditLog(
        user_id=actor.user.id,
        username=getattr(actor.user, "username", None),
        action="SALES_HIERARCHY_ASSIGNMENT",
        entity_type="EMPLOYEE",
        entity_id=str(employee.id),
        details=json.dumps(audit_details, default=str),
        created_at=datetime.utcnow(),
    )
    db.add(audit)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(employee)
    db.refresh(audit)

    updated_parent_map = _build_parent_map(
        db, scope, [employee, manager]
    ) if employee.id in scope.scope_ids or manager.id in scope.scope_ids else {}
    updated_option = _hierarchy_option(
        employee,
        {employee.id: manager.id},
        {employee.id: employee, manager.id: manager},
    )
    updated_option["manager_employee_id"] = manager.id
    updated_option["manager_name"] = manager.name
    return {
        "success": True,
        "message": f"{employee.name} now reports to {manager.name}.",
        "employee": updated_option,
        "manager": _hierarchy_option(
            manager,
            {manager.id: None},
            {manager.id: manager},
        ),
        "previous_manager": {
            "employee_id": previous_manager_id,
            "name": previous_manager_name,
        },
        "previous": previous_snapshot,
        "new": {
            "manager_employee_id": manager.id,
            "manager_name": manager.name,
            "manager_user_id": manager_user.id if manager_user else None,
            "employee_reporting_manager_id": employee.reporting_manager_id,
            "manager_id": employee.manager_id,
            "user_reporting_manager_id": (
                target_user.reporting_manager_id if target_user is not None else None
            ),
        },
        "audit_id": audit.id,
        "audit_log_id": audit.id,
    }


# ---------------------------------------------------------------------------
# Hierarchy filtered lists & lead timeline
# ---------------------------------------------------------------------------
def _resolve_team_employee_ids(
    db: Session,
    scope: SalesScope,
    employee_id: int,
    *,
    label: str = "Employee",
) -> List[int]:
    employee = db.query(Employee).filter(Employee.id == int(employee_id)).first()
    if not employee:
        raise _http_error(status.HTTP_404_NOT_FOUND, f"{label} not found.")
    if employee.id not in set(scope.scope_ids):
        raise _http_error(
            status.HTTP_403_FORBIDDEN,
            f"Access forbidden: {label.lower()} is outside your authorized Sales scope.",
        )
    team_ids = set(get_employee_team_ids(employee.id, db)) & set(scope.scope_ids)
    team_ids.add(employee.id)
    return sorted(team_ids)


def _page_params(page: Optional[int], page_size: Optional[int]) -> Tuple[int, int]:
    try:
        safe_page = int(page or 1)
    except (TypeError, ValueError):
        safe_page = 1
    try:
        safe_size = int(page_size or 25)
    except (TypeError, ValueError):
        safe_size = 25
    safe_page = max(1, safe_page)
    safe_size = max(1, min(safe_size, 200))
    return safe_page, safe_size


def get_sales_hierarchy_leads(
    user: User,
    db: Session,
    *,
    employee_id: Optional[int] = None,
    sales_lead_id: Optional[int] = None,
    manager_employee_id: Optional[int] = None,
    lead_status: Optional[str] = None,
    search: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    page: Optional[int] = None,
    page_size: Optional[int] = None,
    period_type: Optional[str] = None,
    period_year: Optional[int] = None,
    period_month: Optional[int] = None,
) -> Dict[str, Any]:
    actor = resolve_sales_actor(user, db)
    require_hierarchy_access(actor)
    scope = resolve_sales_scope(actor, db)
    period = resolve_period(
        period_type=period_type,
        period_year=period_year,
        period_month=period_month,
        start_date=start_date,
        end_date=end_date,
    )

    query = scoped_lead_query(db, scope)
    period_dt_start = period.get("start_dt")
    period_dt_end = period.get("end_dt")
    if period_dt_start is not None:
        query = query.filter(Lead.created_at >= period_dt_start)
    if period_dt_end is not None:
        query = query.filter(Lead.created_at < period_dt_end)

    if sales_lead_id is not None:
        lead_employee = db.query(Employee).filter(Employee.id == int(sales_lead_id)).first()
        if not lead_employee:
            raise _http_error(status.HTTP_404_NOT_FOUND, "Sales Lead not found.")
        if lead_employee.id not in set(scope.scope_ids):
            raise _http_error(
                status.HTTP_403_FORBIDDEN,
                "Access forbidden: Sales Lead is outside your authorized Sales scope.",
            )
        team_ids = sorted(
            (set(get_employee_team_ids(lead_employee.id, db)) & set(scope.scope_ids))
            | {lead_employee.id}
        )
        query = query.filter(Lead.assigned_to.in_(team_ids))

    if employee_id is not None:
        emp = db.query(Employee).filter(Employee.id == int(employee_id)).first()
        if not emp:
            raise _http_error(status.HTTP_404_NOT_FOUND, "Employee not found.")
        if emp.id not in set(scope.scope_ids):
            raise _http_error(
                status.HTTP_403_FORBIDDEN,
                "Access forbidden: employee is outside your authorized Sales scope.",
            )
        query = query.filter(Lead.assigned_to == emp.id)

    if manager_employee_id is not None:
        team_ids = _resolve_team_employee_ids(
            db, scope, manager_employee_id, label="Manager"
        )
        query = query.filter(Lead.assigned_to.in_(team_ids))

    if lead_status and str(lead_status).strip().lower() not in ("all", ""):
        from routers.leads import apply_lead_status_filter

        query = apply_lead_status_filter(query, str(lead_status))

    if search and str(search).strip():
        needle = f"%{str(search).strip()}%"
        query = query.filter(
            or_(
                Lead.name.ilike(needle),
                Lead.phone.ilike(needle),
                Lead.email.ilike(needle),
                Lead.company.ilike(needle),
            )
        )

    safe_page, safe_size = _page_params(page, page_size)
    total = query.count()
    rows = (
        query.order_by(Lead.updated_at.desc(), Lead.id.desc())
        .offset((safe_page - 1) * safe_size)
        .limit(safe_size)
        .all()
    )
    employee_info = _employee_map_in_scope(db, scope)
    items = []
    for lead in rows:
        assigned_info = employee_info.get(lead.assigned_to) or {}
        items.append(
            serialize_lead_row(
                lead,
                assigned_employee_name=assigned_info.get("name"),
                assigned_role=assigned_info.get("role"),
            )
        )
    return {
        "role": actor.role,
        "department": SALES_DEPARTMENT,
        "period": public_period(period),
        "items": items,
        "leads": items,
        "total": total,
        "page": safe_page,
        "page_size": safe_size,
        "pages": (total + safe_size - 1) // safe_size if safe_size else 0,
        "filters": {
            "employee_id": employee_id,
            "sales_lead_id": sales_lead_id,
            "manager_employee_id": manager_employee_id,
            "lead_status": lead_status,
            "search": search,
            "start_date": period.get("start_date"),
            "end_date": period.get("end_date"),
        },
    }


def get_sales_hierarchy_activities(
    user: User,
    db: Session,
    *,
    activity_type: Optional[str] = None,
    employee_id: Optional[int] = None,
    lead_id: Optional[int] = None,
    lead_status: Optional[str] = None,
    sales_lead_id: Optional[int] = None,
    manager_employee_id: Optional[int] = None,
    search: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    page: Optional[int] = None,
    page_size: Optional[int] = None,
    order: str = "desc",
) -> Dict[str, Any]:
    actor = resolve_sales_actor(user, db)
    require_hierarchy_access(actor)
    scope = resolve_sales_scope(actor, db)
    period = resolve_period(start_date=start_date, end_date=end_date)

    allowed_employee_ids: Optional[Set[int]] = None
    if sales_lead_id is not None:
        lead_emp = db.query(Employee).filter(Employee.id == int(sales_lead_id)).first()
        if not lead_emp:
            raise _http_error(status.HTTP_404_NOT_FOUND, "Sales Lead not found.")
        if lead_emp.id not in set(scope.scope_ids):
            raise _http_error(
                status.HTTP_403_FORBIDDEN,
                "Access forbidden: Sales Lead is outside your authorized Sales scope.",
            )
        allowed_employee_ids = set(
            (set(get_employee_team_ids(lead_emp.id, db)) & set(scope.scope_ids))
            | {lead_emp.id}
        )
    if manager_employee_id is not None:
        team_ids = set(
            _resolve_team_employee_ids(db, scope, manager_employee_id, label="Manager")
        )
        allowed_employee_ids = (
            team_ids if allowed_employee_ids is None else allowed_employee_ids & team_ids
        )

    if employee_id is not None:
        emp = db.query(Employee).filter(Employee.id == int(employee_id)).first()
        if not emp:
            raise _http_error(status.HTTP_404_NOT_FOUND, "Employee not found.")
        if emp.id not in set(scope.scope_ids):
            raise _http_error(
                status.HTTP_403_FORBIDDEN,
                "Access forbidden: employee is outside your authorized Sales scope.",
            )

    if lead_id is not None:
        lead = (
            scoped_lead_query(db, scope)
            .filter(Lead.id == int(lead_id))
            .first()
        )
        if not lead:
            raise _http_error(
                status.HTTP_404_NOT_FOUND,
                "Lead not found or outside your authorized Sales hierarchy.",
            )

    safe_page, safe_size = _page_params(page, page_size)
    offset = (safe_page - 1) * safe_size
    builder_filters: Dict[str, Any] = {
        "activity_type": activity_type,
        "employee_id": employee_id,
        "lead_id": lead_id,
        "lead_status": lead_status,
        "search": search,
        "allowed_employee_ids": sorted(allowed_employee_ids) if allowed_employee_ids is not None else None,
        "start_dt": period.get("start_dt"),
        "end_dt": period.get("end_dt"),
    }
    result = build_sales_activities(
        db,
        scope,
        filters=builder_filters,
        limit=safe_size,
        offset=offset,
        order=order,
        include_summary=True,
    )
    total = result["total"]
    return {
        "role": actor.role,
        "department": SALES_DEPARTMENT,
        "period": public_period(period),
        "activities": result["activities"],
        "events": result["events"],
        "total": total,
        "page": safe_page,
        "page_size": safe_size,
        "pages": (total + safe_size - 1) // safe_size if safe_size else 0,
        "order": result.get("order", order),
        "summary": result.get("summary", {}),
        "filters": {
            "activity_type": activity_type,
            "employee_id": employee_id,
            "lead_id": lead_id,
            "lead_status": lead_status,
            "sales_lead_id": sales_lead_id,
            "manager_employee_id": manager_employee_id,
            "search": search,
            "start_date": period.get("start_date"),
            "end_date": period.get("end_date"),
        },
    }


def get_sales_lead_timeline(
    user: User,
    db: Session,
    lead_id: int,
    *,
    order: str = "desc",
) -> Dict[str, Any]:
    actor = resolve_sales_actor(user, db)
    require_hierarchy_access(actor)
    scope = resolve_sales_scope(actor, db)
    lead = (
        scoped_lead_query(db, scope)
        .filter(Lead.id == int(lead_id))
        .first()
    )
    if not lead:
        raise _http_error(
            status.HTTP_404_NOT_FOUND,
            "Lead not found or outside your authorized Sales hierarchy.",
        )
    employee_info = _employee_map_in_scope(db, scope)
    assigned_info = employee_info.get(lead.assigned_to) or {}
    lead_payload = serialize_lead_row(
        lead,
        assigned_employee_name=assigned_info.get("name"),
        assigned_role=assigned_info.get("role"),
    )
    lead_payload["assigned_employee"] = assigned_info or None
    result = build_sales_activities(
        db,
        scope,
        filters={"lead_id": lead.id},
        limit=None,
        offset=0,
        order=order,
        include_summary=True,
    )
    return {
        "role": actor.role,
        "department": SALES_DEPARTMENT,
        "lead": lead_payload,
        "lead_id": lead.id,
        "timeline": result["activities"],
        "activities": result["activities"],
        "total": result["total"],
        "order": result.get("order", order),
        "summary": result.get("summary", {}),
    }
