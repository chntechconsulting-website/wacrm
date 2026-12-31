from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy import and_, func, desc, or_, case, select
from typing import List, Optional, Dict, Any
from datetime import date, datetime, timedelta

from database import get_db
from models.user import User
from models.employee import Employee
from models.lead import Lead
from models.customer import Customer
from models.followup import Followup
from models.call_log import CallLog
from models.activity import LeadActivity
from models.quotation import Quotation
from models.workflow import SupportHandoff
from models.team import Team
from services.auth import get_current_user
from services.hierarchy_service import (
    normalize_role,
    normalize_department,
    get_department_for_role,
    get_team_employee_ids_from_user,
    ROLE_ADMIN,
    ROLE_SALES_MANAGER,
    ROLE_SALES_LEAD,
    ROLE_SALES_EXECUTIVE,
    resolve_sales_hierarchy_role,
    ROLE_SUPPORT_MANAGER,
    ROLE_SUPPORT_EXECUTIVE,
    ROLE_BD_MANAGER,
    ROLE_BD_EXECUTIVE,
    DEPT_ADMINISTRATION,
    DEPT_SALES,
    DEPT_SUPPORT,
    DEPT_FINANCE,
    DEPT_BUSINESS_DEVELOPMENT,
)
from services.business_development_service import (
    apply_customer_department_scope,
    apply_lead_department_scope,
    apply_quotation_department_scope,
    apply_related_lead_department_scope,
    build_bd_dashboard,
    is_bd_special_admin,
    non_bd_lead_clause,
    user_is_bd,
)
from services.finance_service import FinanceService
from services.lead_metrics import contacted_lead_condition
from services.revenue_service import RevenueService
from services.deal_grouping import (
    STAGE_NEGOTIATION,
    STAGE_PROPOSAL,
    build_deal_groups,
    document_stage,
    open_pipeline_groups,
)
from services.permission_service import (
    user_has_permission, 
    get_user_view_scope, 
    get_authorized_call_employee_ids
)
from services.activity_visibility_service import (
    apply_activity_visibility_filter,
    apply_admin_activity_department_filter,
)
from services.followup_reminder_owner_service import apply_reminder_owner_filter
from services.followup_visibility_service import (
    apply_admin_followup_department_filter,
    apply_followup_visibility_filter,
)
from services.department_service import (
    employee_department,
    get_department_employee_ids,
    get_department_performance_employee_ids,
)
from utils.support_status import (
    SUPPORT_STATUS_META,
    SUPPORT_STATUS_NEW,
    SUPPORT_STATUS_ORDER,
    SUPPORT_STATUS_RESOLVED,
    SUPPORT_OPEN_STATUSES,
    normalize_support_status,
    support_status_storage_values,
)
from utils.lead_status import (
    CONVERTED_TO_SUPPORT_STATUSES,
    canonical_new_status,
    is_trial_status,
)
from utils.timezone import get_ist_now

router = APIRouter(prefix="/reports", tags=["Reports"])

ADMIN_ROLE_NAMES = {"ADMIN", "SUPERADMIN"}


def serialize_dashboard_followup(followup: Followup) -> Dict[str, Any]:
    """Stable dashboard projection shared by Sales and Support panels."""
    return {
        "id": followup.id,
        "lead_id": followup.lead_id,
        "call_id": getattr(followup, "call_id", None),
        "lead_name": followup.lead.name if followup.lead else "-",
        "lead_phone": followup.lead.phone if followup.lead else "-",
        "followup_date": str(followup.followup_date),
        "followup_time": followup.followup_time or "10:00 AM",
        "priority": followup.priority or "MEDIUM",
        "followup_type": getattr(followup, "followup_type", None) or "CALL",
        "status": followup.status,
        "notes": followup.notes,
        "assigned_to": followup.assigned_to,
        "assigned_employee_name": (
            followup.assigned_employee.name
            if followup.assigned_employee
            else "-"
        ),
        "created_by": followup.created_by,
        "created_by_name": (
            followup.creator_employee.name
            if followup.creator_employee
            else None
        ),
        "reminder_owner_id": (
            followup.reminder_owner_id
            or followup.created_by
            or followup.assigned_to
        ),
        "reminder_owner_name": (
            followup.reminder_owner_employee.name
            if getattr(followup, "reminder_owner_employee", None)
            else followup.creator_employee.name
            if getattr(followup, "creator_employee", None)
            else followup.assigned_employee.name
            if getattr(followup, "assigned_employee", None)
            else None
        ),
        "effective_status": (
            "Overdue"
            if followup.status == "Pending"
            and followup.followup_date < get_ist_now().date()
            else followup.status
        ),
    }


def build_dashboard_followup_sections(
    pending_query,
    today: Optional[date] = None,
    upcoming_limit: int = 5,
    overdue_limit: int = 10,
    today_limit: int = 20,
) -> Dict[str, Any]:
    """Split pending follow-ups into overdue / today / upcoming buckets.

    ``upcoming_followups`` intentionally keeps today's rows (the existing
    dashboard contract and reminder tests expect today/future entries), but
    overdue rows are excluded and surfaced separately so they are never
    mistaken for upcoming work.
    """
    today = today or get_ist_now().date()
    order_by = (Followup.followup_date.asc(), Followup.id.asc())

    overdue_q = pending_query.filter(Followup.followup_date < today)
    today_q = pending_query.filter(Followup.followup_date == today)
    upcoming_q = pending_query.filter(Followup.followup_date >= today)

    overdue_count = overdue_q.count()
    today_count = today_q.count()
    upcoming_count = upcoming_q.count()

    overdue_rows = overdue_q.order_by(*order_by).limit(overdue_limit).all()
    today_rows = today_q.order_by(*order_by).limit(today_limit).all()
    upcoming_rows = upcoming_q.order_by(*order_by).limit(upcoming_limit).all()

    return {
        "overdue_count": overdue_count,
        "today_count": today_count,
        "upcoming_count": upcoming_count,
        "overdue_followups": [
            serialize_dashboard_followup(row) for row in overdue_rows
        ],
        "today_followup_items": [
            serialize_dashboard_followup(row) for row in today_rows
        ],
        "upcoming_followups": [
            serialize_dashboard_followup(row) for row in upcoming_rows
        ],
        "followup_summary": {
            "today": today_count,
            "overdue": overdue_count,
            "upcoming": upcoming_count,
        },
    }


def build_creator_reminder_sections(
    pending_query,
    employee_id: Optional[int],
) -> Dict[str, Any]:
    """Creator-only reminder buckets for the dashboard reminder panel.

    The existing dashboard follow-up fields remain team/department scoped for
    monitoring. These additive fields are what the reminder panel renders, so
    a manager or Admin only sees reminders for follow-ups they created.
    """
    sections = build_dashboard_followup_sections(
        apply_reminder_owner_filter(pending_query, employee_id)
    )
    return {
        "reminder_followup_summary": sections["followup_summary"],
        "reminder_today_followups": sections["today_count"],
        "reminder_overdue_follow_ups": sections["overdue_count"],
        "reminder_overdue_followups": sections["overdue_followups"],
        "reminder_today_followup_items": sections["today_followup_items"],
        "reminder_upcoming_followups": sections["upcoming_followups"],
    }


def _deal_group_index(deal_groups):
    """Map document ids and lead ids to their deal group."""
    by_doc_id = {}
    by_lead_id = {}
    for group in deal_groups:
        for doc_id in group.doc_ids:
            by_doc_id[doc_id] = group
        if group.lead_id is not None:
            by_lead_id.setdefault(group.lead_id, group)
    return by_doc_id, by_lead_id


def _deal_key_for_transaction(transaction, by_doc_id, by_lead_id):
    """Stable deal identity for a won revenue transaction."""
    lead_id = transaction.get("lead_id")
    if lead_id:
        group = by_lead_id.get(lead_id)
        if group is not None:
            return group.key
    invoice_id = transaction.get("invoice_id")
    if invoice_id:
        group = by_doc_id.get(invoice_id)
        if group is not None:
            return group.key
    if lead_id:
        return f"lead_{lead_id}"
    return f"invoice_{invoice_id}"


def _parse_report_period(
    start_date: Optional[str], end_date: Optional[str]
) -> Dict[str, Any]:
    """Parse the optional report period once, including its comparison window.

    Both endpoints use the same half-open interval ``[start, end)`` so the
    displayed date range, the row filters and the previous-period deltas can
    never drift apart. Missing or invalid dates deliberately fall back to the
    all-time view instead of silently applying a partial filter.
    """
    now = datetime.now()
    if not start_date or not end_date:
        return {
            "start": None,
            "end": None,
            "previous_start": None,
            "previous_end": None,
            "label": f"All Time ({now.year})",
            "has_period": False,
        }
    try:
        start = datetime.strptime(str(start_date), "%Y-%m-%d")
        end = datetime.strptime(str(end_date), "%Y-%m-%d") + timedelta(days=1)
    except (TypeError, ValueError):
        return {
            "start": None,
            "end": None,
            "previous_start": None,
            "previous_end": None,
            "label": f"All Time ({now.year})",
            "has_period": False,
        }
    if end <= start:
        return {
            "start": None,
            "end": None,
            "previous_start": None,
            "previous_end": None,
            "label": f"All Time ({now.year})",
            "has_period": False,
        }
    span = end - start
    return {
        "start": start,
        "end": end,
        "previous_start": start - span,
        "previous_end": start,
        "label": (
            f"{start.strftime('%b %d, %Y')} - "
            f"{(end - timedelta(days=1)).strftime('%b %d, %Y')}"
        ),
        "has_period": True,
    }


def _delta_meta(
    current: float,
    previous: Optional[float],
    previous_display: str,
    has_period: bool,
) -> Dict[str, Any]:
    """Build an honest period-over-period delta, never a placeholder."""
    if not has_period or previous is None:
        return {
            "change": None,
            "is_increase": None,
            "vs_label": "All-time view (select a date range to compare)",
        }
    if previous == 0:
        change = "New" if current > 0 else "0.0%"
        is_increase = current > 0
    else:
        percent = ((current - previous) / previous) * 100
        change = f"{percent:+.1f}%"
        is_increase = percent >= 0
    return {
        "change": change,
        "is_increase": is_increase,
        "vs_label": f"vs previous period ({previous_display})",
    }


def _team_member_ids(db: Session, manager_id: int) -> set:
    """Manager plus every direct/indirect reportee."""
    members = {manager_id}
    queue = [manager_id]
    while queue:
        current = queue.pop(0)
        for (reportee_id,) in (
            db.query(Employee.id).filter(Employee.manager_id == current).all()
        ):
            if reportee_id in members:
                continue
            members.add(reportee_id)
            queue.append(reportee_id)
    return members


def _narrow_scope_to_team(
    db: Session, team: Optional[str], employee_ids: List[int]
) -> List[int]:
    """Resolve a Sales team name to the manager-led employee hierarchy.

    The requested team is always intersected with the caller's authorised Sales
    roster, so a crafted ``team`` query parameter can never widen visibility.
    """
    if not team or team.strip().lower() in {"", "all", "all teams"}:
        return list(employee_ids)

    team_row = (
        db.query(Team)
        .filter(
            func.lower(Team.name) == team.strip().lower(),
            func.upper(Team.department) == DEPT_SALES,
            Team.status == "ACTIVE",
        )
        .first()
    )
    if not team_row:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unknown or inactive Sales team.",
        )

    members = _team_member_ids(db, team_row.manager_id)
    narrowed = [employee_id for employee_id in employee_ids if employee_id in members]
    if not narrowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Team is outside your authorized Sales scope.",
        )
    return narrowed


def _sales_team_options(db: Session, employee_ids: List[int]) -> List[str]:
    """Registered Sales teams visible to the caller, never a hardcoded list."""
    options = ["All Teams"]
    if not employee_ids:
        return options
    rows = (
        db.query(Team.name)
        .filter(
            func.upper(Team.department) == DEPT_SALES,
            Team.status == "ACTIVE",
            Team.manager_id.in_(employee_ids),
        )
        .order_by(Team.name.asc())
        .all()
    )
    for (name,) in rows:
        if name and name not in options:
            options.append(name)
    return options


def _lead_source_filters(lead_query) -> List[str]:
    """Distinct lead sources actually present in the filtered dataset."""
    rows = (
        lead_query.with_entities(Lead.source)
        .filter(Lead.source.isnot(None), Lead.source != "")
        .distinct()
        .order_by(Lead.source.asc())
        .all()
    )
    return ["All Lead Sources"] + [source for (source,) in rows if source]



def get_employee_for_user(user: User, db: Session) -> Optional[Employee]:
    return db.query(Employee).filter(Employee.user_id == user.id).first()

def _user_is_admin(user: User, employee: Optional[Employee] = None) -> bool:
    roles = {(user.role or "").strip().upper()}
    if employee and employee.role:
        roles.add(employee.role.strip().upper())
    return bool(roles & ADMIN_ROLE_NAMES)

def _effective_dashboard_department(
    user: User,
    employee: Optional[Employee],
    raw_roles: List[str],
) -> Optional[str]:
    """Explicit Employee -> User -> role-derived department.

    Explicit department ownership always wins so generic EMPLOYEE/SALES/
    MANAGER labels in Support, Finance or BD can never fall through to Sales.
    """
    if employee is not None and getattr(employee, "department", None):
        explicit_employee = normalize_department(employee.department)
        if explicit_employee:
            return explicit_employee
    if user is not None and getattr(user, "department", None):
        explicit_user = normalize_department(user.department)
        if explicit_user:
            return explicit_user
    for role in raw_roles:
        if role in ADMIN_ROLE_NAMES:
            continue
        derived = normalize_department(get_department_for_role(role))
        if derived:
            return derived
    return None


def get_dashboard_context(user: User, employee: Optional[Employee], db: Session) -> Dict[str, str]:
    """
    Resolve the dashboard from the authenticated backend identity.

    Role is authoritative. Department is used as a safety net for legacy
    accounts whose role label is generic (for example MANAGER in SUPPORT).
    """
    raw_roles = []
    for role in (user.role, employee.role if employee else None):
        normalized = (role or "").strip().upper()
        if normalized and normalized not in raw_roles:
            raw_roles.append(normalized)

    department = _effective_dashboard_department(user, employee, raw_roles)
    generic_roles = {"EMPLOYEE", "SALES", "MANAGER"}

    if _user_is_admin(user, employee):
        return {
            "dashboard_type": "both",
            "available_dashboards": ["sales", "support", "finance"],
            "role": ROLE_ADMIN,
            "department": department or DEPT_ADMINISTRATION,
        }

    canonical_roles = [normalize_role(role) for role in raw_roles]

    # Business Development is an independent department with its own
    # dashboard. BD users never fall through to the Sales dashboard.
    if (
        department == DEPT_BUSINESS_DEVELOPMENT
        or any(
            role in {ROLE_BD_MANAGER, ROLE_BD_EXECUTIVE}
            for role in canonical_roles
        )
    ):
        canonical_role = next(
            (
                role
                for role in canonical_roles
                if role in {ROLE_BD_MANAGER, ROLE_BD_EXECUTIVE}
            ),
            ROLE_BD_EXECUTIVE,
        )
        return {
            "dashboard_type": "bd",
            "role": canonical_role,
            "department": DEPT_BUSINESS_DEVELOPMENT,
        }
    is_finance = (
        department == DEPT_FINANCE or
        any(role == "FINANCE" for role in raw_roles) or
        any(role == "FINANCE" for role in canonical_roles)
    )
    if is_finance:
        return {
            "dashboard_type": "finance",
            "role": "FINANCE",
            "department": department or DEPT_FINANCE,
        }

    is_support = any(role in {ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE} for role in canonical_roles)
    is_sales_lead = (
        ROLE_SALES_LEAD in canonical_roles
        and department in (None, DEPT_SALES)
    )
    is_sales = any(role in {ROLE_SALES_MANAGER, ROLE_SALES_EXECUTIVE} for role in canonical_roles)

    # Legacy "MANAGER" accounts placed in the Support department are support
    # managers, not sales managers. Generic labels in Support never become Sales.
    if department == DEPT_SUPPORT and any(role in generic_roles for role in raw_roles):
        is_support = True
        is_sales = False
        is_sales_lead = False
        if "MANAGER" in raw_roles and ROLE_SUPPORT_MANAGER not in canonical_roles:
            canonical_roles.append(ROLE_SUPPORT_MANAGER)

    if is_support:
        canonical_role = next(
            (role for role in canonical_roles if role in {ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE}),
            ROLE_SUPPORT_EXECUTIVE,
        )
        return {
            "dashboard_type": "support",
            "role": canonical_role,
            "department": department or DEPT_SUPPORT,
        }

    if is_sales_lead:
        return {
            "dashboard_type": "sales",
            "role": ROLE_SALES_LEAD,
            "department": DEPT_SALES,
        }

    if is_sales:
        canonical_role = next(
            (role for role in canonical_roles if role in {ROLE_SALES_MANAGER, ROLE_SALES_LEAD, ROLE_SALES_EXECUTIVE}),
            ROLE_SALES_EXECUTIVE,
        )
        return {
            "dashboard_type": "sales",
            "role": canonical_role,
            "department": department or DEPT_SALES,
        }

    # Unknown/legacy roles: department decides, with Sales as the safe default
    # because the Sales dashboard is the historical dashboard experience.
    dashboard_type = "support" if department == DEPT_SUPPORT else "sales"
    canonical_role = canonical_roles[0] if canonical_roles else ""
    return {
        "dashboard_type": dashboard_type,
        "role": canonical_role,
        "department": department or (DEPT_SUPPORT if dashboard_type == "support" else DEPT_SALES),
    }

def ensure_sales_report_access(user: User, employee: Optional[Employee], db: Session):
    """Block Support, Finance and BD users from Sales-only report/dashboard APIs."""
    context = get_dashboard_context(user, employee, db)
    if context["dashboard_type"] in ["support", "finance", "bd"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Sales reports are available only to the Sales team.",
        )

def _scoped_support_handoff_query(
    user: User,
    employee: Optional[Employee],
    db: Session,
    resolved_role: Optional[str] = None,
):
    """
    Return SupportHandoff rows the authenticated user is allowed to see.

    Admin: company-wide.
    Support Manager: own manager queue plus assigned support team members.
    Support Executive: only assignments given to them.
    Everyone else: no rows.
    """
    query = apply_related_lead_department_scope(
        db.query(SupportHandoff), SupportHandoff, user, db
    )

    if _user_is_admin(user, employee):
        return query

    norm_role = resolved_role or normalize_role(user.role or (employee.role if employee else None))

    if norm_role == ROLE_SUPPORT_MANAGER:
        if not employee:
            return query.filter(SupportHandoff.id == -1)
        team_ids = get_team_employee_ids_from_user(user, db)
        if employee.id not in team_ids:
            team_ids.append(employee.id)
        converted_lead_ids = (
            db.query(Lead.id)
            .filter(
                func.upper(func.trim(Lead.status)).in_(
                    sorted(CONVERTED_TO_SUPPORT_STATUSES)
                )
            )
        )
        return query.filter(
            or_(
                SupportHandoff.support_manager_id == employee.id,
                SupportHandoff.assigned_agent_id.in_(team_ids),
                # Converted-but-unassigned handoffs are visible so the
                # Support Manager can complete the explicit assignment.
                (
                    SupportHandoff.assigned_agent_id.is_(None)
                    & SupportHandoff.lead_id.in_(converted_lead_ids)
                ),
            )
        )

    if norm_role == ROLE_SUPPORT_EXECUTIVE:
        if not employee:
            return query.filter(SupportHandoff.id == -1)
        return query.filter(SupportHandoff.assigned_agent_id == employee.id)

    # Generic support-capable roles follow the configured permission scope.
    scope = get_user_view_scope(user, "support_tickets", db)
    if scope == "company":
        return query
    if scope == "team":
        if not employee:
            return query.filter(SupportHandoff.id == -1)
        team_ids = get_team_employee_ids_from_user(user, db)
        return query.filter(
            or_(
                SupportHandoff.support_manager_id.in_(team_ids),
                SupportHandoff.assigned_agent_id.in_(team_ids),
            )
        )
    if scope == "own":
        if not employee:
            return query.filter(SupportHandoff.id == -1)
        return query.filter(SupportHandoff.assigned_agent_id == employee.id)

    return query.filter(SupportHandoff.id == -1)

def _format_resolution_time(hours: Optional[float]) -> str:
    if hours is None:
        return "—"
    total_minutes = int(round(hours * 60))
    if total_minutes < 60:
        return f"{total_minutes}m"
    days, remaining_minutes = divmod(total_minutes, 24 * 60)
    display_hours, minutes = divmod(remaining_minutes, 60)
    if days:
        return f"{days}d {display_hours}h"
    return f"{display_hours}h {minutes}m"

def build_support_dashboard_payload(
    user: User,
    employee: Optional[Employee],
    db: Session,
    resolved_role: Optional[str] = None,
) -> Dict[str, Any]:
    """Build scoped Support Dashboard KPIs and recent activity."""
    ticket_query = _scoped_support_handoff_query(user, employee, db, resolved_role)

    raw_status_counts = (
        ticket_query.with_entities(SupportHandoff.onboarding_status, func.count(SupportHandoff.id))
        .group_by(SupportHandoff.onboarding_status)
        .all()
    )
    canonical_counts: Dict[str, int] = {}
    for status, count in raw_status_counts:
        canonical = normalize_support_status(status) or SUPPORT_STATUS_NEW
        canonical_counts[canonical] = canonical_counts.get(canonical, 0) + int(count or 0)

    total_tickets = sum(canonical_counts.values())
    pending_tickets = canonical_counts.get(SUPPORT_STATUS_NEW, 0)
    open_tickets = sum(
        canonical_counts.get(status, 0) for status in SUPPORT_OPEN_STATUSES
    )
    resolved_tickets = canonical_counts.get(SUPPORT_STATUS_RESOLVED, 0)

    # Average first resolution time for resolved Support tickets.
    completed_records = ticket_query.filter(
        func.upper(SupportHandoff.onboarding_status).in_(
            support_status_storage_values(SUPPORT_STATUS_RESOLVED)
        ),
        SupportHandoff.completed_at.isnot(None),
        SupportHandoff.created_at.isnot(None),
    ).all()
    resolution_hours = []
    for record in completed_records:
        delta = record.completed_at - record.created_at
        hours = delta.total_seconds() / 3600.0
        if hours >= 0:
            resolution_hours.append(hours)
    average_resolution_hours = (
        round(sum(resolution_hours) / len(resolution_hours), 1)
        if resolution_hours else None
    )

    status_breakdown = []
    for status in SUPPORT_STATUS_ORDER:
        meta = SUPPORT_STATUS_META[status]
        count = canonical_counts.get(status, 0)
        status_breakdown.append({
            "status": status,
            "label": meta["label"],
            "count": count,
            "percentage": round((count / total_tickets) * 100, 1) if total_tickets else 0.0,
            "color": meta["color"],
            "bucket": meta["bucket"],
        })

    # Support rankings may only contain Support employees. Legacy handoffs can
    # still carry a Sales/Finance agent name, so resolve the assignment against
    # the Support department roster instead of trusting free-text names.
    support_employee_id_list = get_department_employee_ids(db, DEPT_SUPPORT)
    support_employees = (
        db.query(Employee)
        .filter(Employee.id.in_(support_employee_id_list))
        .all()
        if support_employee_id_list
        else []
    )
    support_employee_ids = {employee.id for employee in support_employees}
    support_employee_name_by_id = {
        employee.id: (employee.name or "").strip()
        for employee in support_employees
        if (employee.name or "").strip()
    }
    support_employee_name_by_lower = {
        name.lower(): name for name in support_employee_name_by_id.values()
    }

    def safe_support_employee_name(
        employee_id: Optional[int], raw_name: Optional[str], fallback: str
    ) -> str:
        """Return a Support roster name only; never expose a non-Support label."""
        if employee_id is not None:
            return support_employee_name_by_id.get(employee_id, fallback)
        clean_name = (raw_name or "").strip()
        if clean_name:
            canonical = support_employee_name_by_lower.get(clean_name.lower())
            if canonical:
                return canonical
        return fallback

    agent_rows = (
        ticket_query.with_entities(
            SupportHandoff.assigned_agent_id,
            SupportHandoff.assigned_agent_name,
            func.count(SupportHandoff.id),
        )
        .group_by(SupportHandoff.assigned_agent_id, SupportHandoff.assigned_agent_name)
        .all()
    )
    agent_workload_counts: Dict[str, int] = {}
    for agent_id, agent_name, count in agent_rows:
        clean_name = (agent_name or "").strip()
        if agent_id is not None and agent_id not in support_employee_ids:
            continue
        if agent_id is None and clean_name and clean_name.lower() not in support_employee_name_by_lower:
            continue
        label = safe_support_employee_name(agent_id, clean_name, "Unassigned")
        agent_workload_counts[label] = agent_workload_counts.get(label, 0) + int(count or 0)

    agent_workload = []
    for agent_name, count in agent_workload_counts.items():
        agent_workload.append({
            "name": agent_name or "Unassigned",
            "count": int(count or 0),
            "percentage": round((count / total_tickets) * 100, 1) if total_tickets else 0.0,
        })
    agent_workload.sort(key=lambda item: item["count"], reverse=True)

    recent_records = (
        ticket_query.order_by(desc(SupportHandoff.created_at), desc(SupportHandoff.id))
        .limit(6)
        .all()
    )
    recent_lead_ids = [r.lead_id for r in recent_records if r.lead_id]
    recent_leads_by_id = {}
    if recent_lead_ids:
        recent_leads_by_id = {
            ld.id: ld
            for ld in db.query(Lead).filter(Lead.id.in_(recent_lead_ids)).all()
        }
    recent_tickets = []
    for record in recent_records:
        linked_lead = recent_leads_by_id.get(record.lead_id)
        lead_trial_end = getattr(linked_lead, "trial_end_date", None) if linked_lead else None
        is_trial_exp = bool(
            linked_lead
            and is_trial_status(linked_lead.status)
            and lead_trial_end
            and lead_trial_end < get_ist_now().date()
        )
        trial_days_rem = (lead_trial_end - get_ist_now().date()).days if lead_trial_end else None
        raw_status = (record.onboarding_status or "PENDING_ONBOARDING").strip().upper()
        support_status = normalize_support_status(raw_status) or SUPPORT_STATUS_NEW
        meta = SUPPORT_STATUS_META[support_status]
        recent_tickets.append({
            "id": record.id,
            "lead_id": record.lead_id,
            "customer_id": record.customer_id,
            "customer_name": record.customer_name,
            "company_name": record.company_name,
            "phone": record.phone,
            "email": record.email,
            "product_service": record.product_service,
            "support_status": support_status,
            # Legacy key retained for existing clients.
            "onboarding_status": raw_status,
            "status_label": meta["label"],
            "status_color": meta["color"],
            "is_trial_expired": is_trial_exp,
            "trial_days_remaining": trial_days_rem,
            # Never display a non-Support employee label on the Support
            # dashboard, even when a legacy handoff row still names one.
            "assigned_agent_name": (
                safe_support_employee_name(
                    record.assigned_agent_id,
                    record.assigned_agent_name,
                    "Unassigned",
                )
                if record.assigned_agent_id is not None or record.assigned_agent_name
                else None
            ),
            "support_manager_name": (
                safe_support_employee_name(
                    record.support_manager_id,
                    record.support_manager_name,
                    "Support Manager",
                )
                if record.support_manager_id is not None or record.support_manager_name
                else None
            ),
            "created_at": record.created_at.isoformat() if record.created_at else None,
            "completed_at": record.completed_at.isoformat() if record.completed_at else None,
            # The customer drawer lazy-loads this projection from
            # /leads/{id}/purchase-details. Building it for six dashboard rows
            # issued roughly 30 extra queries on every dashboard refresh.
            "purchase_details": None,
        })

    # Customer follow-ups use the same authorized follow-up scope as the
    # existing Follow-up Management module, so the dashboard cannot leak
    # another team's follow-ups.
    followup_query = (
        db.query(Followup)
        .join(Lead, Followup.lead_id == Lead.id)
        .filter(Followup.status == "Pending")
    )
    followup_query = apply_followup_visibility_filter(followup_query, user, db)
    # Support dashboard follow-ups are Support-owned only. Without this an
    # Admin sees every department here, which mixes Sales follow-ups into the
    # Support queue.
    followup_query = apply_admin_followup_department_filter(
        followup_query, db, DEPT_SUPPORT
    )

    customer_followups = followup_query.count()
    followup_sections = build_dashboard_followup_sections(followup_query)
    reminder_sections = build_creator_reminder_sections(
        followup_query, employee.id if employee else None
    )
    overdue_follow_ups = followup_sections["overdue_count"]
    upcoming_followups = followup_sections["upcoming_followups"]

    # Support-scoped call activity for today. Call logs are linked to the
    # customer lead, so the same authorized lead scope used for tickets and
    # follow-ups also protects the call count.
    from services.permission_service import get_support_authorized_lead_ids

    support_lead_ids = get_support_authorized_lead_ids(user, db)
    if support_lead_ids is None:
        support_lead_ids = [
            row[0]
            for row in db.query(SupportHandoff.lead_id)
            .filter(SupportHandoff.lead_id.isnot(None))
            .distinct()
            .all()
        ]
    today = get_ist_now().date()
    today_support_calls = 0
    if support_lead_ids:
        today_support_calls = (
            db.query(func.count(CallLog.id))
            .filter(
                CallLog.lead_id.in_(support_lead_ids),
                or_(
                    func.date(CallLog.created_at) == today,
                    func.date(CallLog.started_at) == today,
                ),
            )
            .scalar()
            or 0
        )

    return {
        "total_tickets": total_tickets,
        "open_tickets": open_tickets,
        "resolved_tickets": resolved_tickets,
        "pending_tickets": pending_tickets,
        "customer_followups": customer_followups,
        # Additive mobile Support KPIs. These keys do not change the existing
        # web payload and are derived from the same authorized scope above.
        "assigned_customers": total_tickets,
        "active_customers": max(total_tickets - resolved_tickets, 0),
        "overdue_follow_ups": overdue_follow_ups,
        "today_followups": followup_sections["today_count"],
        "followup_summary": followup_sections["followup_summary"],
        "overdue_followups": followup_sections["overdue_followups"],
        "today_followup_items": followup_sections["today_followup_items"],
        **reminder_sections,
        "completed_support_activities": resolved_tickets,
        "today_support_calls": int(today_support_calls),
        "average_resolution_hours": average_resolution_hours,
        "average_resolution_display": _format_resolution_time(average_resolution_hours),
        "status_breakdown": status_breakdown,
        "agent_workload": agent_workload,
        "recent_tickets": recent_tickets,
        "upcoming_followups": upcoming_followups,
    }

@router.get("/dashboard")
def dashboard_stats(
    period_type: Optional[str] = None,
    period_year: Optional[int] = None,
    period_month: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    lead_query = db.query(Lead)
    call_query = db.query(CallLog)
    current_emp = get_employee_for_user(current_user, db)
    dashboard_context = get_dashboard_context(current_user, current_emp, db)

    # Business Development has its own dashboard payload. BD users never
    # receive Sales, Support or Finance metrics from this endpoint.
    if dashboard_context["dashboard_type"] == "bd":
        bd_payload = build_bd_dashboard(current_user, db)
        return {
            "dashboard_type": "bd",
            "role": dashboard_context["role"],
            "department": dashboard_context["department"],
            "bd": bd_payload,
            "upcoming_followups": bd_payload.get("upcoming_followups", []),
        }

    # Finance-only users must never receive Sales dashboard data from this API.
    if dashboard_context["dashboard_type"] == "finance":
        finance_payload = FinanceService.get_dashboard_kpis(db=db)
        return {
            "dashboard_type": "finance",
            "role": dashboard_context["role"],
            "department": dashboard_context["department"],
            "finance": finance_payload,
            "upcoming_followups": [],
        }

    # Support-only users must never receive Sales dashboard data from this API.
    if dashboard_context["dashboard_type"] == "support":
        support_payload = build_support_dashboard_payload(
            current_user, current_emp, db, dashboard_context["role"]
        )
        return {
            "dashboard_type": "support",
            "role": dashboard_context["role"],
            "department": dashboard_context["department"],
            "support": support_payload,
            # Kept at top level for backwards compatibility with the
            # follow-up panel/test helpers. No Sales metrics are exposed.
            "upcoming_followups": support_payload["upcoming_followups"],
            "reminder_upcoming_followups": support_payload[
                "reminder_upcoming_followups"
            ],
            "reminder_overdue_followups": support_payload[
                "reminder_overdue_followups"
            ],
            "reminder_today_followup_items": support_payload[
                "reminder_today_followup_items"
            ],
            "reminder_followup_summary": support_payload[
                "reminder_followup_summary"
            ],
        }

    scope = get_user_view_scope(current_user, "dashboard", db)
    if scope == "none":
        scope = get_user_view_scope(current_user, "leads", db)

    # Effective Sales hierarchy roles always use their reporting branch
    # regardless of a custom role permission scope.
    sales_hierarchy_role = resolve_sales_hierarchy_role(current_user, db=db)
    if sales_hierarchy_role in (ROLE_SALES_MANAGER, ROLE_SALES_LEAD):
        scope = "team"
    elif sales_hierarchy_role == ROLE_SALES_EXECUTIVE:
        scope = "own"

    # Use the same department half of lead visibility as the default Leads
    # list so a BD lead can never enter the Sales total through the unassigned
    # bucket or a stale Sales assignment.
    lead_query = apply_lead_department_scope(lead_query, current_user, db)

    # The Sales dashboard is Sales-only even for Admins. Admin department
    # switching happens by rendering the separate support/finance payloads.
    sales_employee_ids = get_department_performance_employee_ids(
        db, current_user, DEPT_SALES
    )
    sales_employee_id_set = set(sales_employee_ids)
    strict_sales_team_scope = sales_hierarchy_role in (
        ROLE_SALES_LEAD,
        ROLE_SALES_EXECUTIVE,
    )

    def scope_sales_followups(query):
        query = apply_followup_visibility_filter(query, current_user, db)
        query = apply_admin_followup_department_filter(query, db, DEPT_SALES)
        if sales_hierarchy_role in (
            ROLE_SALES_MANAGER,
            ROLE_SALES_LEAD,
            ROLE_SALES_EXECUTIVE,
        ):
            if not sales_employee_ids:
                return query.filter(Followup.id == -1)
            lead_scope = [Lead.assigned_to.in_(sales_employee_ids)]
            if sales_hierarchy_role == ROLE_SALES_MANAGER:
                lead_scope.append(Lead.assigned_to.is_(None))
            query = query.filter(
                Followup.assigned_to.in_(sales_employee_ids),
                or_(*lead_scope),
            )
        return query

    if scope == "own" and current_emp:
        lead_query = lead_query.filter(Lead.assigned_to == current_emp.id)
    elif sales_employee_ids:
        if strict_sales_team_scope:
            lead_query = lead_query.filter(
                Lead.assigned_to.in_(sales_employee_ids)
            )
        else:
            lead_query = lead_query.filter(
                or_(
                    Lead.assigned_to.in_(sales_employee_ids),
                    Lead.assigned_to.is_(None),
                )
            )
    elif strict_sales_team_scope:
        lead_query = lead_query.filter(Lead.id == -1)
    else:
        lead_query = lead_query.filter(Lead.assigned_to.is_(None))

    # Shared Sales truth for converted/won counts and revenue. Invoices and
    # won leads are deduplicated by lead, and zero-value documents are ignored.
    if scope == "own" and current_emp:
        won_employee_ids = [current_emp.id]
        won_include_unassigned = False
    else:
        won_employee_ids = list(sales_employee_ids)
        won_include_unassigned = not strict_sales_team_scope
    dashboard_sales = RevenueService.get_sales_summary(
        db=db,
        employee_ids_filter=won_employee_ids,
        include_unassigned=won_include_unassigned,
    )

    # Apply strict permission scope for calls, then intersect with the Sales
    # roster so Support/Finance call logs can never appear here.
    authorized_call_emps = get_authorized_call_employee_ids(current_user, db)
    call_scope_ids = set(sales_employee_id_set)
    if authorized_call_emps is not None:
        call_scope_ids &= set(authorized_call_emps)
    if call_scope_ids:
        call_query = call_query.filter(
            CallLog.employee_id.in_(sorted(call_scope_ids))
        )
    else:
        call_query = call_query.filter(CallLog.id == -1)

    # One conditional aggregate replaces eight sequential COUNT(*) round-trips.
    lead_metrics = lead_query.with_entities(
        func.count(Lead.id).label("total_leads"),
        func.coalesce(func.sum(case((or_(
            Lead.status == "NEW",
            Lead.status == "NEW LEAD",
            Lead.status == "New",
            Lead.status.ilike("NEW%"),
        ), 1), else_=0)), 0).label("new_leads"),
        func.coalesce(func.sum(case((or_(
            Lead.status == "ASSIGNED", Lead.status.ilike("%ASSIGN%")
        ), 1), else_=0)), 0).label("assigned_leads"),
        func.coalesce(func.sum(case((
            contacted_lead_condition(db), 1
        ), else_=0)), 0).label("contacted_leads"),
        func.coalesce(func.sum(case((or_(
            Lead.status == "FOLLOW_UP",
            Lead.status == "FOLLOW-UP",
            Lead.status.ilike("%FOLLOW%"),
        ), 1), else_=0)), 0).label("followup_leads"),
        func.coalesce(func.sum(case((or_(
            Lead.status == "TRIAL",
            Lead.status == "Trial",
            Lead.status == "TRIAL LEAD",
            Lead.status == "TRIAL_LEAD",
        ), 1), else_=0)), 0).label("trial_leads"),
        func.coalesce(func.sum(case((or_(
            Lead.status == "QUALIFIED",
            Lead.status == "INTERESTED",
            Lead.status == "TRIAL",
        ), 1), else_=0)), 0).label("qualified_leads"),
        func.coalesce(func.sum(case((or_(
            Lead.status == "LOST",
            Lead.status == "NOT_INTERESTED",
            Lead.status == "LOST_LEAD",
            Lead.status.ilike("%LOST%"),
        ), 1), else_=0)), 0).label("lost_leads"),
        func.coalesce(func.sum(case((or_(
            Lead.status == "PROPOSAL SENT",
            Lead.status == "DEMO / MEETING",
            Lead.status.ilike("%PROPOSAL%"),
        ), 1), else_=0)), 0).label("proposal_leads"),
    ).one()

    total_leads = int(lead_metrics.total_leads or 0)
    new_leads = int(lead_metrics.new_leads or 0)
    assigned_leads = int(lead_metrics.assigned_leads or 0)
    contacted_leads = int(lead_metrics.contacted_leads or 0)
    followup_leads = int(lead_metrics.followup_leads or 0)
    trial_leads = int(lead_metrics.trial_leads or 0)
    qualified_leads = int(lead_metrics.qualified_leads or 0)
    converted_leads = dashboard_sales["converted_count"]
    lost_leads = int(lead_metrics.lost_leads or 0)
    proposal_leads = int(lead_metrics.proposal_leads or 0)

    # Customers follow the same department/hierarchy scope as leads: legacy
    # unattached customers remain visible, BD-converted customers never enter
    # a non-BD dashboard, and Sales roles only count their authorised branch.
    total_customers = apply_customer_department_scope(
        db.query(Customer), current_user, db
    ).count()

    call_metrics = call_query.with_entities(
        func.count(CallLog.id).label("total_calls"),
        func.coalesce(func.sum(case((CallLog.call_status.in_([
            "ANSWERED", "COMPLETED",
        ]), 1), else_=0)), 0).label("connected_calls"),
    ).one()
    connected_calls = int(call_metrics.connected_calls or 0)
    total_calls = int(call_metrics.total_calls or 0)

    # Real Top Performing Team (calculated live from DB and scoped)
    if call_scope_ids:
        active_employees = (
            db.query(Employee)
            .filter(
                Employee.status == "ACTIVE",
                Employee.id.in_(sorted(call_scope_ids)),
            )
            .all()
        )
    else:
        active_employees = []
    team_performance = []
    emp_sales_stats = {}
    for transaction in dashboard_sales["converted_transactions"]:
        transaction_emp_id = transaction.get("salesperson_id")
        if transaction_emp_id:
            bucket = emp_sales_stats.setdefault(
                transaction_emp_id, {"converted": 0, "revenue": 0.0}
            )
            bucket["converted"] += 1
    for transaction in dashboard_sales["revenue_transactions"]:
        transaction_emp_id = transaction.get("salesperson_id")
        if transaction_emp_id:
            bucket = emp_sales_stats.setdefault(
                transaction_emp_id, {"converted": 0, "revenue": 0.0}
            )
            bucket["revenue"] += float(transaction.get("amount") or 0.0)

    for emp in active_employees:
        emp_stats = emp_sales_stats.get(emp.id, {})
        emp_converted = emp_stats.get("converted", 0)
        emp_revenue = emp_stats.get("revenue", 0.0)
        team_performance.append({
            "id": emp.id,
            "name": emp.name,
            "avatar": emp.name[0].upper() if emp.name else "E",
            "leads": 0,
            "calls": 0,
            "followups": 0,
            "converted": emp_converted,
            "revenue": emp_revenue,
            "revenue_formatted": f"₹{int(emp_revenue):,}" if emp_revenue < 100000 else f"₹{round(emp_revenue/100000.0, 2)} L"
        })

    # Batch the per-employee counts. The previous loop issued three COUNT(*)
    # queries per employee, which dominated dashboard latency on large teams.
    active_employee_ids = [emp.id for emp in active_employees]
    if active_employee_ids:
        lead_counts = dict(
            db.query(Lead.assigned_to, func.count(Lead.id))
            .filter(
                Lead.assigned_to.in_(active_employee_ids),
                non_bd_lead_clause(),
            )
            .group_by(Lead.assigned_to)
            .all()
        )
        call_counts = dict(
            call_query.with_entities(CallLog.employee_id, func.count(CallLog.id))
            .filter(CallLog.employee_id.in_(active_employee_ids))
            .group_by(CallLog.employee_id)
            .all()
        )
        followup_counts = dict(
            scope_sales_followups(
                db.query(Followup.assigned_to, func.count(Followup.id))
                .join(Lead, Followup.lead_id == Lead.id)
                .filter(Followup.assigned_to.in_(active_employee_ids))
            )
            .group_by(Followup.assigned_to)
            .all()
        )
        for row in team_performance:
            row["leads"] = int(lead_counts.get(row["id"], 0))
            row["calls"] = int(call_counts.get(row["id"], 0))
            row["followups"] = int(followup_counts.get(row["id"], 0))
    # Sort by revenue desc, converted desc, assigned leads desc
    team_performance.sort(key=lambda x: (x["revenue"], x["converted"], x["leads"]), reverse=True)

    # Real Recent Meta Leads (same authorized Sales lead scope as the KPIs)
    raw_meta_leads = lead_query.filter(
        or_(Lead.source.ilike("%META%"), Lead.source == "Meta Ads")
    ).order_by(desc(Lead.id)).limit(5).all()

    recent_meta_leads = []
    for ml in raw_meta_leads:
        recent_meta_leads.append({
            "id": ml.id,
            "name": ml.name,
            "phone": ml.phone,
            "form": ml.campaign_name or ml.source or "Meta Form",
            "created_at": str(ml.created_at)
        })

    # Real Today Activities (Role & Scope Enforced)
    act_query = db.query(LeadActivity).outerjoin(Lead, LeadActivity.lead_id == Lead.id)
    act_query = apply_activity_visibility_filter(act_query, current_user, db)
    act_query = apply_admin_activity_department_filter(act_query, db, DEPT_SALES)
    if scope == "own" and current_emp:
        act_query = act_query.filter(
            or_(
                LeadActivity.performed_by == current_emp.id,
                LeadActivity.employee_id == current_emp.id,
                Lead.assigned_to == current_emp.id
            )
        )
    elif strict_sales_team_scope:
        if sales_employee_ids:
            act_query = act_query.filter(
                or_(
                    LeadActivity.performed_by.in_(sales_employee_ids),
                    LeadActivity.employee_id.in_(sales_employee_ids),
                    Lead.assigned_to.in_(sales_employee_ids),
                )
            )
        else:
            act_query = act_query.filter(LeadActivity.id == -1)
    elif sales_employee_ids:
        act_query = act_query.filter(
            or_(
                LeadActivity.performed_by.in_(sales_employee_ids),
                LeadActivity.employee_id.in_(sales_employee_ids),
                Lead.assigned_to.in_(sales_employee_ids),
                Lead.assigned_to.is_(None)
            )
        )
    else:
        act_query = act_query.filter(LeadActivity.id == -1)
    raw_activities = act_query.order_by(desc(LeadActivity.created_at)).limit(5).all()
    today_activities = []
    for act in raw_activities:
        today_activities.append({
            "id": act.id,
            "title": act.description or "Lead Activity",
            "created_at": str(act.created_at),
            "status": act.activity_type or "UPDATED",
            "icon": "call" if "CALL" in (act.activity_type or "") else "followup"
        })

    # Employee-wise counts (Sales roster only, self for own-scope users)
    if scope == "own" and current_emp:
        employee_lead_counts = [{
            "employee_name": current_emp.name,
            "department": employee_department(current_emp) or DEPT_SALES,
            "count": total_leads,
        }]
    else:
        emp_counts = (
            db.query(Employee, func.count(Lead.id))
            .outerjoin(
                Lead,
                and_(
                    Lead.assigned_to == Employee.id,
                    non_bd_lead_clause(),
                ),
            )
            .filter(Employee.id.in_(sales_employee_ids))
            .group_by(Employee.id)
            .all()
        )
        employee_lead_counts = [{
            "employee_name": emp.name,
            "department": employee_department(emp) or DEPT_SALES,
            "count": count,
        } for emp, count in emp_counts]

    # Source-wise counts
    source_counts = (
        lead_query.with_entities(Lead.source, func.count(Lead.id))
        .group_by(Lead.source)
        .all()
    )
    source_lead_counts = [{"source": src or "Unknown", "count": count} for src, count in source_counts]

    # Status-wise counts (All Leads). Legacy NEW/NEW_LEAD rows are folded into
    # the canonical NEW LEAD bucket so the dashboard never shows duplicates.
    raw_status_counts = (
        lead_query.with_entities(Lead.status, func.count(Lead.id))
        .group_by(Lead.status)
        .all()
    )
    status_totals = {}
    for st, count in raw_status_counts:
        canonical = canonical_new_status(st) or "NEW LEAD"
        status_totals[canonical] = status_totals.get(canonical, 0) + count
    status_lead_counts = [
        {"status": st, "count": count} for st, count in status_totals.items()
    ]

    # Status-wise counts (Meta Leads filter). The Contacted stage uses the same
    # canonical rule as the all-leads KPI, so switching the funnel filter does
    # not silently change what "Contacted" means.
    meta_source_filter = or_(
        Lead.source == "META",
        Lead.source == "Meta Ads",
        Lead.source.ilike("%meta%"),
    )
    raw_meta_status_counts = (
        lead_query.filter(meta_source_filter)
        .with_entities(Lead.status, func.count(Lead.id))
        .group_by(Lead.status)
        .all()
    )
    meta_status_totals = {}
    for st, count in raw_meta_status_counts:
        canonical = canonical_new_status(st) or "NEW LEAD"
        meta_status_totals[canonical] = meta_status_totals.get(canonical, 0) + count
    meta_status_lead_counts = [
        {"status": st, "count": count} for st, count in meta_status_totals.items()
    ]
    meta_contacted_leads = (
        lead_query.filter(
            meta_source_filter,
            contacted_lead_condition(db),
        ).count()
    )

    # Upcoming Follow-ups (top 5) strictly scoped by department and team.
    # Overdue rows are separated so an old follow-up is never presented as
    # upcoming work; today's rows remain in the upcoming list.
    f_query = db.query(Followup).join(Lead, Followup.lead_id == Lead.id).filter(Followup.status == "Pending")
    # Sales dashboard must not borrow Support follow-ups when an Admin or a
    # company-scope permission would otherwise expose every department.
    f_query = scope_sales_followups(f_query)

    followup_sections = build_dashboard_followup_sections(f_query)
    reminder_sections = build_creator_reminder_sections(
        f_query, current_emp.id if current_emp else None
    )
    upcoming_followups = followup_sections["upcoming_followups"]

    response = {
        "dashboard_type": dashboard_context["dashboard_type"],
        "role": dashboard_context["role"],
        "department": dashboard_context["department"],
        "upsell_revenue": {
            "total_revenue": dashboard_sales["upsell_revenue"],
            "collected_revenue": dashboard_sales["upsell_collected_revenue"],
            "transactions_count": dashboard_sales["upsell_transactions_count"],
            "deals_count": dashboard_sales["upsell_deals_count"],
            "payments_count": dashboard_sales["upsell_payments_count"],
            "transactions": dashboard_sales["upsell_transactions"],
        },
        "total_leads": total_leads,
        "new_leads": new_leads,
        "assigned_leads": assigned_leads,
        "contacted_leads": contacted_leads,
        "followup_leads": followup_leads,
        "trial_leads": trial_leads,
        "qualified_leads": qualified_leads,
        "proposal_leads": proposal_leads,
        "converted_leads": converted_leads,
        "lost_leads": lost_leads,
        "connected_calls": connected_calls,
        "total_customers": total_customers,
        "employee_lead_counts": employee_lead_counts,
        "source_lead_counts": source_lead_counts,
        "status_lead_counts": status_lead_counts,
        "meta_status_lead_counts": meta_status_lead_counts,
        "meta_contacted_leads": meta_contacted_leads,
        "upcoming_followups": upcoming_followups,
        "today_followups": followup_sections["today_count"],
        "overdue_follow_ups": followup_sections["overdue_count"],
        "followup_summary": followup_sections["followup_summary"],
        "overdue_followups": followup_sections["overdue_followups"],
        "today_followup_items": followup_sections["today_followup_items"],
        **reminder_sections,
        "team_performance": team_performance,
        "recent_meta_leads": recent_meta_leads,
        "today_activities": today_activities
    }

    # Admins can switch between Sales, Support, and Finance dashboards without a second
    # API call, while each non-admin response remains strictly single-purpose.
    if dashboard_context["dashboard_type"] == "both":
        support_payload = build_support_dashboard_payload(
            current_user, current_emp, db, dashboard_context["role"]
        )
        finance_payload = FinanceService.get_dashboard_kpis(db=db)
        response["support"] = support_payload
        response["finance"] = finance_payload
        response["available_dashboards"] = ["sales", "support", "finance"]

    return response


@router.get("/sales-overview")
def sales_overview_report(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    team: Optional[str] = None,
    salesperson_id: Optional[int] = None,
    source: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Returns rich data for the Sales Overview Executive Dashboard:
    - 6 KPI metric cards with period-over-period delta comparisons
    - Multi-line Lead Trend series across time intervals
    - 7-Stage Sales Funnel with conversion percentages
    - Donut breakdowns: Leads by Source & Leads by Status
    - Horizontal breakdown: Leads by Location / City
    - Top Salespersons leaderboard with revenue
    - Recent Deals table
    - Upcoming Follow-ups schedule
    """
    current_emp = get_employee_for_user(current_user, db)
    ensure_sales_report_access(current_user, current_emp, db)
    period = _parse_report_period(start_date, end_date)
    lead_query = apply_lead_department_scope(
        db.query(Lead), current_user, db
    )

    # Permission Scoping
    scope = get_user_view_scope(current_user, "reports", db)
    if scope == "none":
        scope = get_user_view_scope(current_user, "leads", db)

    sales_employee_ids = get_department_performance_employee_ids(
        db, current_user, DEPT_SALES
    )
    # Narrow the authorised Sales roster to the requested registered team.
    # This happens before every count, quote lookup and revenue summary, so the
    # team filter can never leak another team's leads, documents or revenue.
    sales_employee_ids = _narrow_scope_to_team(db, team, sales_employee_ids)
    sales_employee_names = (
        [
            name
            for (name,) in db.query(Employee.name)
            .filter(Employee.id.in_(sales_employee_ids))
            .all()
            if name
        ]
        if sales_employee_ids
        else []
    )

    sales_hierarchy_role = resolve_sales_hierarchy_role(
        current_user, employee=current_emp, db=db
    )
    strict_sales_team_scope = sales_hierarchy_role in (
        ROLE_SALES_LEAD,
        ROLE_SALES_EXECUTIVE,
    )
    own_scope = (scope == "own") or (
        sales_hierarchy_role == ROLE_SALES_EXECUTIVE
    )

    if own_scope:
        if current_emp:
            lead_query = lead_query.filter(Lead.assigned_to == current_emp.id)
        else:
            lead_query = lead_query.filter(Lead.id == -1)
    elif strict_sales_team_scope:
        if sales_employee_ids:
            lead_query = lead_query.filter(
                Lead.assigned_to.in_(sales_employee_ids)
            )
        else:
            lead_query = lead_query.filter(Lead.id == -1)
    elif sales_employee_ids:
        lead_query = lead_query.filter(
            or_(
                Lead.assigned_to.in_(sales_employee_ids),
                Lead.assigned_to.is_(None),
            )
        )
    else:
        lead_query = lead_query.filter(Lead.assigned_to.is_(None))

    if own_scope:
        quote_scope_employee_ids = [current_emp.id] if current_emp else []
        quote_scope_employee_names = (
            [current_emp.name] if current_emp and current_emp.name else []
        )
    else:
        quote_scope_employee_ids = list(sales_employee_ids)
        quote_scope_employee_names = sales_employee_names

    def _scoped_quote_query():
        quote_q = apply_quotation_department_scope(
            db.query(Quotation), current_user, db
        )
        lead_ids = lead_query.with_entities(Lead.id)
        conditions = [
            Quotation.assigned_to.in_(quote_scope_employee_ids),
            Quotation.created_by.in_(quote_scope_employee_ids),
            Quotation.lead_id.in_(lead_ids),
        ]
        if quote_scope_employee_names:
            conditions.append(
                or_(*(
                    Quotation.prepared_by.ilike(f"%{name}%")
                    for name in quote_scope_employee_names
                ))
            )
        return quote_q.filter(or_(*conditions))

    # Optional Filters
    if salesperson_id and salesperson_id > 0:
        if salesperson_id not in set(sales_employee_ids):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access forbidden: Salesperson is outside your authorized Sales scope.",
            )
        lead_query = lead_query.filter(Lead.assigned_to == salesperson_id)

    # The full team/salesperson scope before the report period. Keeping this
    # query lets the previous-period KPIs use exactly the same permissions and
    # filters instead of a looser company-wide count.
    scoped_lead_query = lead_query
    if period["start"] and period["end"]:
        lead_query = lead_query.filter(
            Lead.created_at >= period["start"],
            Lead.created_at < period["end"],
        )

    # Filter options come from the same filtered dataset the report shows.
    lead_source_filters = _lead_source_filters(lead_query)
    _source_needle = (
        source.strip().lower()
        if source and source.strip() and source.lower() not in ["all", "all lead sources"]
        else None
    )
    if _source_needle:
        lead_query = lead_query.filter(Lead.source.ilike(f"%{source.strip()}%"))

    # Shared won-sales summary. This includes confirmed paid invoices even when
    # they are not linked to a lead, while still deduplicating invoices against
    # their won lead. Zero-value documents never inflate the counters.
    if own_scope:
        overview_employee_ids = [current_emp.id] if current_emp else []
        overview_include_unassigned = False
    else:
        overview_employee_ids = list(sales_employee_ids)
        overview_include_unassigned = not strict_sales_team_scope

    def _summary_for(period_start=None, period_end=None):
        summary = RevenueService.get_sales_summary(
            db=db,
            start_date=period_start,
            end_date=period_end,
            salesperson_id=salesperson_id if salesperson_id and salesperson_id > 0 else None,
            employee_ids_filter=overview_employee_ids,
            include_unassigned=overview_include_unassigned,
        )
        converted = summary["converted_transactions"]
        revenue = summary["revenue_transactions"]
        if _source_needle:
            converted = [
                transaction
                for transaction in converted
                if _source_needle in (transaction.get("source") or "").lower()
            ]
            revenue = [
                transaction
                for transaction in revenue
                if _source_needle in (transaction.get("source") or "").lower()
            ]
        return summary, converted, revenue

    overview_sales, overview_converted_transactions, overview_revenue_transactions = (
        _summary_for(period["start"], period["end"])
    )
    previous_converted_transactions = []
    previous_revenue_transactions = []
    if period["has_period"]:
        (
            _previous_sales,
            previous_converted_transactions,
            previous_revenue_transactions,
        ) = _summary_for(period["previous_start"], period["previous_end"])

    # Active DB Counts
    db_total_leads = lead_query.count()
    db_contacted = lead_query.filter(contacted_lead_condition(db)).count()
    db_interested = lead_query.filter(Lead.status.in_(["INTERESTED", "QUALIFIED", "TRIAL", "CONVERTED", "WON", "CONVERTED_TO_SUPPORT", "CONVERTED TO SUPPORT"])).count()
    db_qualified = lead_query.filter(Lead.status.in_(["QUALIFIED", "TRIAL", "CONVERTED", "WON", "CONVERTED_TO_SUPPORT", "CONVERTED TO SUPPORT"])).count()
    db_won = len(overview_converted_transactions)
    db_lost = lead_query.filter(Lead.status.in_(["LOST", "NOT_INTERESTED", "LOST_LEAD"])).count()

    previous_counts = {
        "total": 0,
        "contacted": 0,
        "interested": 0,
        "qualified": 0,
        "lost": 0,
    }
    if period["has_period"]:
        previous_lead_query = scoped_lead_query.filter(
            Lead.created_at >= period["previous_start"],
            Lead.created_at < period["previous_end"],
        )
        if _source_needle:
            previous_lead_query = previous_lead_query.filter(
                Lead.source.ilike(f"%{source.strip()}%")
            )
        previous_counts = {
            "total": previous_lead_query.count(),
            "contacted": previous_lead_query.filter(
                contacted_lead_condition(db)
            ).count(),
            "interested": previous_lead_query.filter(Lead.status.in_(["INTERESTED", "QUALIFIED", "TRIAL", "CONVERTED", "WON", "CONVERTED_TO_SUPPORT", "CONVERTED TO SUPPORT"])).count(),
            "qualified": previous_lead_query.filter(Lead.status.in_(["QUALIFIED", "TRIAL", "CONVERTED", "WON", "CONVERTED_TO_SUPPORT", "CONVERTED TO SUPPORT"])).count(),
            "lost": previous_lead_query.filter(Lead.status.in_(["LOST", "NOT_INTERESTED", "LOST_LEAD"])).count(),
        }

    # 1. Real KPIs from Database
    total_leads_val = db_total_leads
    contacted_val = db_contacted
    interested_val = db_interested
    qualified_val = db_qualified
    won_val = db_won
    lost_val = db_lost
    overview_revenue_val = sum(
        float(transaction.get("amount") or 0.0)
        for transaction in overview_revenue_transactions
    )
    overview_payments_val = sum(
        1
        for transaction in overview_revenue_transactions
        if float(transaction.get("collected_amount") or 0.0) > 0
    )
    overview_conversion_rate = (
        round((won_val / total_leads_val) * 100, 1) if total_leads_val else 0.0
    )

    previous_revenue_val = sum(
        float(transaction.get("amount") or 0.0)
        for transaction in previous_revenue_transactions
    )
    previous_won_val = len(previous_converted_transactions)
    previous_total_leads = previous_counts["total"]
    previous_conversion_rate = (
        round((previous_won_val / previous_total_leads) * 100, 1)
        if previous_total_leads
        else 0.0
    )

    kpis = {
        "total_leads": {
            "value": total_leads_val,
            **_delta_meta(
                total_leads_val,
                previous_total_leads,
                f"{previous_total_leads:,}",
                period["has_period"],
            ),
        },
        "contacted": {
            "value": contacted_val,
            **_delta_meta(
                contacted_val,
                previous_counts["contacted"],
                f"{previous_counts['contacted']:,}",
                period["has_period"],
            ),
        },
        "interested": {
            "value": interested_val,
            **_delta_meta(
                interested_val,
                previous_counts["interested"],
                f"{previous_counts['interested']:,}",
                period["has_period"],
            ),
        },
        "qualified": {
            "value": qualified_val,
            **_delta_meta(
                qualified_val,
                previous_counts["qualified"],
                f"{previous_counts['qualified']:,}",
                period["has_period"],
            ),
        },
        "won_deals": {
            "value": won_val,
            **_delta_meta(
                won_val,
                previous_won_val,
                f"{previous_won_val:,}",
                period["has_period"],
            ),
        },
        "total_revenue": {
            "value": overview_revenue_val,
            **_delta_meta(
                overview_revenue_val,
                previous_revenue_val,
                f"₹{previous_revenue_val:,.0f}",
                period["has_period"],
            ),
        },
        "conversion_rate": {
            "value": overview_conversion_rate,
            **_delta_meta(
                overview_conversion_rate,
                previous_conversion_rate,
                f"{previous_conversion_rate:.1f}%",
                period["has_period"],
            ),
        },
        "lost_deals": {
            "value": lost_val,
            **_delta_meta(
                lost_val,
                previous_counts["lost"],
                f"{previous_counts['lost']:,}",
                period["has_period"],
            ),
        },
    }


    # 2. Lead Trend Multi-series. Each point is a real bucket in the selected
    # period; the old implementation plotted a running all-time total, which
    # made every later point look larger regardless of actual activity.
    now = datetime.now()
    trend_end = period["end"] or now
    trend_start = period["start"] or (trend_end - timedelta(days=35))
    trend_span = trend_end - trend_start
    trend_labels = []
    nl_series = []
    int_series = []
    qual_series = []
    won_series = []
    for i in range(7):
        bucket_start = trend_start + (trend_span * i / 7)
        bucket_end = trend_start + (trend_span * (i + 1) / 7)
        trend_labels.append(bucket_start.strftime("%b %d"))
        c_nl = lead_query.filter(
            Lead.created_at >= bucket_start,
            Lead.created_at < bucket_end,
        ).count()
        c_int = lead_query.filter(
            Lead.created_at >= bucket_start,
            Lead.created_at < bucket_end,
            Lead.status.in_(["INTERESTED", "QUALIFIED", "TRIAL", "CONVERTED", "WON", "CONVERTED_TO_SUPPORT", "CONVERTED TO SUPPORT"]),
        ).count()
        c_qual = lead_query.filter(
            Lead.created_at >= bucket_start,
            Lead.created_at < bucket_end,
            Lead.status.in_(["QUALIFIED", "TRIAL", "CONVERTED", "WON", "CONVERTED_TO_SUPPORT", "CONVERTED TO SUPPORT"]),
        ).count()
        c_won = sum(
            1
            for transaction in overview_converted_transactions
            if transaction.get("date")
            and transaction.get("date") != datetime.min
            and bucket_start <= transaction.get("date") < bucket_end
        )
        nl_series.append(c_nl)
        int_series.append(c_int)
        qual_series.append(c_qual)
        won_series.append(c_won)

    lead_trend = {
        "labels": trend_labels,
        "series": {
            "new_leads": nl_series,
            "interested": int_series,
            "qualified": qual_series,
            "won": won_series
        }
    }

    # 3. Real Sales Funnel
    pct = lambda num, denom: round((num / denom * 100), 1) if denom > 0 else 0.0
    scoped_quote_query = _scoped_quote_query()
    scoped_quote_docs = scoped_quote_query.all()
    overview_deal_groups = build_deal_groups(scoped_quote_docs)
    (
        overview_group_by_doc_id,
        overview_group_by_lead_id,
    ) = _deal_group_index(overview_deal_groups)
    overview_closed_lead_ids = {
        transaction["lead_id"]
        for transaction in overview_sales["transactions"]
        if transaction.get("lead_id")
    }
    overview_closed_invoice_ids = {
        transaction["invoice_id"]
        for transaction in overview_sales["transactions"]
        if transaction.get("invoice_id")
    }
    overview_pipeline_documents = [
        group.best_pipeline_document()
        for group in open_pipeline_groups(
            overview_deal_groups,
            overview_closed_lead_ids,
            overview_closed_invoice_ids,
        )
    ]
    quotes_count = sum(
        1
        for doc in overview_pipeline_documents
        if document_stage(doc) == STAGE_PROPOSAL
    )
    proforma_count = sum(
        1
        for doc in overview_pipeline_documents
        if document_stage(doc) == STAGE_NEGOTIATION
    )
    funnel = [
        {"stage": "All Leads", "count": total_leads_val, "percentage": 100.0, "color": "#2563eb"},
        {"stage": "Contacted (or later)", "count": contacted_val, "percentage": pct(contacted_val, total_leads_val), "color": "#06b6d4"},
        {"stage": "Interested (or later)", "count": interested_val, "percentage": pct(interested_val, total_leads_val), "color": "#10b981"},
        {"stage": "Qualified (or later)", "count": qualified_val, "percentage": pct(qualified_val, total_leads_val), "color": "#f59e0b"},
        {"stage": "Proposal Sent", "count": quotes_count, "percentage": pct(quotes_count, total_leads_val), "color": "#f97316"},
        {"stage": "Negotiation", "count": proforma_count, "percentage": pct(proforma_count, total_leads_val), "color": "#f43f5e"},
        {"stage": "Won", "count": won_val, "percentage": pct(won_val, total_leads_val), "color": "#8b5cf6"}
    ]

    # 4. Real Leads by Source
    source_counts_db = (
        lead_query.with_entities(Lead.source, func.count(Lead.id))
        .group_by(Lead.source)
        .all()
    )
    source_colors_palette = ["#3b82f6", "#06b6d4", "#10b981", "#f59e0b", "#8b5cf6", "#f43f5e", "#94a3b8"]
    leads_by_source = []
    for idx, (src_name, cnt) in enumerate(source_counts_db):
        leads_by_source.append({
            "name": src_name or "Direct",
            "count": cnt,
            "percentage": pct(cnt, total_leads_val),
            "color": source_colors_palette[idx % len(source_colors_palette)]
        })
    if not leads_by_source:
        leads_by_source.append({"name": "Direct", "count": total_leads_val, "percentage": 100.0, "color": "#3b82f6"})

    # 5. Real Leads by Status
    status_counts_db = (
        lead_query.with_entities(Lead.status, func.count(Lead.id))
        .group_by(Lead.status)
        .all()
    )
    status_colors_palette = {
        "NEW": "#3b82f6",
        "NEW LEAD": "#3b82f6",
        "NEW_LEAD": "#3b82f6",
        "ASSIGNED": "#06b6d4",
        "CONTACTED": "#0284c7",
        "INTERESTED": "#10b981",
        "QUALIFIED": "#f59e0b",
        "TRIAL": "#0ea5e9",
        "FOLLOW_UP": "#8b5cf6",
        "FOLLOW-UP": "#8b5cf6",
        "NOT_INTERESTED": "#475569",
        "LOST": "#ef4444",
        "WON": "#10b981",
        "CONVERTED": "#059669",
        "CONVERTED_TO_SUPPORT": "#0f766e"
    }
    leads_by_status = []
    status_totals_db = {}
    for s_name, cnt in status_counts_db:
        canonical_name = canonical_new_status(s_name) or "NEW LEAD"
        status_totals_db[canonical_name] = status_totals_db.get(canonical_name, 0) + cnt
    for s_name, cnt in status_totals_db.items():
        clean_status = s_name.replace("_", " ").title()
        leads_by_status.append({
            "name": clean_status,
            "count": cnt,
            "percentage": pct(cnt, total_leads_val),
            "color": status_colors_palette.get(s_name.upper(), "#64748b")
        })

    # 6. Real Leads by Location
    city_counts_db = (
        lead_query.filter(Lead.city.isnot(None), Lead.city != "")
        .with_entities(Lead.city, func.count(Lead.id))
        .group_by(Lead.city)
        .all()
    )
    leads_by_location = []
    for idx, (c_name, cnt) in enumerate(city_counts_db):
        leads_by_location.append({
            "city": c_name,
            "count": cnt,
            "percentage": pct(cnt, total_leads_val),
            "color": source_colors_palette[idx % len(source_colors_palette)]
        })
    if not leads_by_location:
        # No city data is a valid result. Never fabricate a Chennai/Coimbatore
        # split just to make the card look populated.
        leads_by_location = []

    # 7. Real Top Salespersons (Leaderboard with authentic revenue)
    active_emps = (
        db.query(Employee)
        .filter(
            Employee.status == "ACTIVE",
            Employee.id.in_(overview_employee_ids),
        )
        .all()
        if overview_employee_ids
        else []
    )
    emp_rev_calc = {}
    overview_emp_sales = {}
    for transaction in overview_converted_transactions:
        transaction_emp_id = transaction.get("salesperson_id")
        if transaction_emp_id:
            overview_emp_sales.setdefault(
                transaction_emp_id, {"won_deals": 0, "revenue": 0.0}
            )["won_deals"] += 1
    for transaction in overview_revenue_transactions:
        transaction_emp_id = transaction.get("salesperson_id")
        if transaction_emp_id:
            overview_emp_sales.setdefault(
                transaction_emp_id, {"won_deals": 0, "revenue": 0.0}
            )["revenue"] += float(transaction.get("amount") or 0.0)

    for emp in active_emps:
        emp_lead_query = scoped_lead_query.filter(Lead.assigned_to == emp.id)
        if period["has_period"]:
            emp_lead_query = emp_lead_query.filter(
                Lead.created_at >= period["start"],
                Lead.created_at < period["end"],
            )
        if _source_needle:
            emp_lead_query = emp_lead_query.filter(
                Lead.source.ilike(f"%{source.strip()}%")
            )
        emp_leads = emp_lead_query.count()
        emp_stats = overview_emp_sales.get(emp.id, {})
        emp_won = emp_stats.get("won_deals", 0)
        emp_qual = emp_lead_query.filter(Lead.status.in_(["QUALIFIED", "TRIAL", "WON", "CONVERTED", "CONVERTED_TO_SUPPORT", "CONVERTED TO SUPPORT"])).count()
        emp_contacted = emp_lead_query.filter(contacted_lead_condition(db)).count()
        emp_rev = emp_stats.get("revenue", 0.0)

        rate = f"{round((emp_won / emp_leads * 100), 1)}%" if emp_leads > 0 else "0.0%"
        rev_str = f"₹{int(emp_rev):,}" if emp_rev < 100000 else f"₹{round(emp_rev/100000.0, 2)} L"

        emp_rev_calc[emp.id] = {
            "emp": emp,
            "name": emp.name,
            "total_leads": emp_leads,
            "contacted": emp_contacted,
            "qualified": emp_qual,
            "won_deals": emp_won,
            "conversion_rate": rate,
            "revenue": rev_str,
            "raw_rev": emp_rev
        }

    sorted_salespersons = sorted(emp_rev_calc.values(), key=lambda x: (x["raw_rev"], x["won_deals"], x["total_leads"]), reverse=True)
    top_salespersons = []
    for rank, sp in enumerate(sorted_salespersons, 1):
        top_salespersons.append({
            "rank": rank,
            "name": sp["name"],
            "total_leads": sp["total_leads"],
            "contacted": sp["contacted"],
            "qualified": sp["qualified"],
            "won_deals": sp["won_deals"],
            "conversion_rate": sp["conversion_rate"],
            "revenue": sp["revenue"]
        })

    # 8. Real Recent Deals (one row per deal, latest stage wins)
    def _format_amount(amount):
        return f"₹{int(float(amount or 0)):,}"

    recent_deal_candidates = []

    won_deals_recent = {}
    for t in sorted(
        overview_converted_transactions,
        key=lambda item: item.get("date") or datetime.min,
        reverse=True,
    ):
        deal_key = _deal_key_for_transaction(
            t, overview_group_by_doc_id, overview_group_by_lead_id
        )
        if deal_key not in won_deals_recent:
            won_deals_recent[deal_key] = {
                "customer": t["company_name"] or t["customer_name"] or "Customer",
                "deal_name": t["deal_name"],
                "raw_amount": float(t["amount"] or 0.0),
                "date": t["date"],
            }
        else:
            # Multiple invoices for one deal stay a single recent-deal row.
            won_deals_recent[deal_key]["raw_amount"] += float(t["amount"] or 0.0)

    for deal in won_deals_recent.values():
        recent_deal_candidates.append((
            deal["date"],
            {
                "customer": deal["customer"],
                "deal_name": deal["deal_name"],
                "amount": _format_amount(deal["raw_amount"]),
                "stage": "Won",
                "color": "#10b981",
            },
        ))

    for q in overview_pipeline_documents:
        stage = document_stage(q)
        display_stage = (
            "Proposal" if stage == STAGE_PROPOSAL else "Negotiation"
        )
        recent_deal_candidates.append((
            q.issue_date or q.created_at,
            {
                "customer": q.customer_name or q.company_name or "Customer",
                "deal_name": f"{q.doc_number or 'Quotation'} ({q.doc_type.capitalize()})",
                "amount": _format_amount(q.grand_total),
                "stage": display_stage,
                "color": "#06b6d4" if display_stage == "Proposal" else "#f59e0b",
            },
        ))

    recent_deal_candidates.sort(
        key=lambda item: item[0] or datetime.min, reverse=True
    )
    recent_deals = [row for _, row in recent_deal_candidates[:5]]

    # 9. Real Upcoming Follow-ups (strictly scoped, excluding overdue)
    real_f_query = db.query(Followup).join(Lead, Followup.lead_id == Lead.id, isouter=True).filter(
        Followup.status == "Pending",
        Followup.followup_date >= get_ist_now().date(),
    )
    real_f_query = apply_followup_visibility_filter(real_f_query, current_user, db)
    real_f_query = apply_admin_followup_department_filter(
        real_f_query, db, DEPT_SALES
    )
    real_f = real_f_query.order_by(Followup.followup_date.asc()).limit(5).all()
    upcoming_followups = []
    for f in real_f:
        c_name = f.lead.name if f.lead else "Customer"
        emp_name = f.assigned_employee.name if f.assigned_employee else "Sales Rep"
        structured_type = (getattr(f, "followup_type", None) or "").strip().title()
        if structured_type in ("Call", "Whatsapp", "Email", "Meeting"):
            f_type = "WhatsApp" if structured_type == "Whatsapp" else structured_type
        else:
            f_type = "Meeting" if "meet" in (f.notes or "").lower() else ("WhatsApp" if "wa" in (f.notes or "").lower() or "whatsapp" in (f.notes or "").lower() else "Call")
        upcoming_followups.append({
            "time": f.followup_time or "10:00 AM",
            "customer": c_name,
            "salesperson": emp_name,
            "type": f_type
        })
    if not upcoming_followups:
        # An empty queue is an honest result; do not invent a fake follow-up.
        upcoming_followups = []

    # Filter Options
    salespersons_list = [{"id": 0, "name": "All Salespersons"}]
    for emp in active_emps:
        salespersons_list.append({"id": emp.id, "name": emp.name})

    return {
        "date_range": period["label"],
        "kpis": kpis,
        "lead_trend": lead_trend,
        "sales_funnel": funnel,
        "leads_by_source": leads_by_source,
        "leads_by_status": leads_by_status,
        "leads_by_location": leads_by_location,
        "top_salespersons": top_salespersons,
        "recent_deals": recent_deals,
        "upcoming_followups": upcoming_followups,
        "filter_options": {
            "teams": _sales_team_options(db, sales_employee_ids),
            "salespersons": salespersons_list,
            "lead_sources": lead_source_filters,
        }
    }


@router.get("/sales-revenue")
def sales_revenue_report(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    team: Optional[str] = None,
    salesperson_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Returns authentic, real-time data for the Sales Revenue Executive Report
    calculated directly from Quotations, Invoices, Leads, and Employees in MySQL.
    """
    current_emp = get_employee_for_user(current_user, db)
    ensure_sales_report_access(current_user, current_emp, db)
    period = _parse_report_period(start_date, end_date)

    # Permission scoping
    scope = get_user_view_scope(current_user, "reports", db)
    if scope == "none":
        scope = get_user_view_scope(current_user, "leads", db)

    sales_hierarchy_role = resolve_sales_hierarchy_role(
        current_user, employee=current_emp, db=db
    )
    strict_sales_team_scope = sales_hierarchy_role in (
        ROLE_SALES_LEAD,
        ROLE_SALES_EXECUTIVE,
    )
    own_scope = (scope == "own") or (
        sales_hierarchy_role == ROLE_SALES_EXECUTIVE
    )

    sales_employee_ids = get_department_performance_employee_ids(
        db, current_user, DEPT_SALES
    )
    # Narrow the authorised Sales roster before any quote/lead/revenue query,
    # so a crafted team name can never widen visibility.
    sales_employee_ids = _narrow_scope_to_team(db, team, sales_employee_ids)

    # Base queries - Confirmed billing/invoice revenue
    quote_query = db.query(Quotation)
    lead_query = db.query(Lead)

    if own_scope:
        scoped_emp_ids = [current_emp.id] if current_emp else []
    else:
        # Team, department and Admin/company views all stay inside the Sales
        # roster resolved from the authenticated user's permissions.
        scoped_emp_ids = list(sales_employee_ids)

    active_emps = (
        db.query(Employee)
        .filter(
            Employee.status == "ACTIVE",
            Employee.id.in_(scoped_emp_ids),
        )
        .all()
        if scoped_emp_ids
        else []
    )

    scoped_employee_names = (
        [
            name
            for (name,) in db.query(Employee.name)
            .filter(Employee.id.in_(scoped_emp_ids))
            .all()
            if name
        ]
        if scoped_emp_ids
        else []
    )

    if own_scope:
        if current_emp:
            lead_scope_clause = Lead.assigned_to == current_emp.id
        else:
            lead_scope_clause = Lead.id == -1
    elif strict_sales_team_scope:
        if scoped_emp_ids:
            lead_scope_clause = Lead.assigned_to.in_(scoped_emp_ids)
        else:
            lead_scope_clause = Lead.id == -1
    else:
        lead_scope_clause = or_(
            Lead.assigned_to.in_(scoped_emp_ids),
            Lead.assigned_to.is_(None),
        )

    scoped_lead_ids = db.query(Lead.id).filter(lead_scope_clause)
    quote_conditions = [
        Quotation.assigned_to.in_(scoped_emp_ids),
        Quotation.created_by.in_(scoped_emp_ids),
        Quotation.lead_id.in_(scoped_lead_ids),
    ]
    if scoped_employee_names:
        quote_conditions.append(
            or_(*(
                Quotation.prepared_by.ilike(f"%{name}%")
                for name in scoped_employee_names
            ))
        )
    quote_query = quote_query.filter(or_(*quote_conditions))
    lead_query = lead_query.filter(lead_scope_clause)

    # Salesperson Filter
    if salesperson_id and salesperson_id > 0:
        if salesperson_id not in set(scoped_emp_ids):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access forbidden: Salesperson is outside your authorized Sales scope.",
            )
        target_emp = db.query(Employee).filter(Employee.id == salesperson_id).first()
        if target_emp:
            quote_query = quote_query.filter(or_(
                Quotation.assigned_to == target_emp.id,
                Quotation.created_by == target_emp.id,
                Quotation.prepared_by.ilike(f"%{target_emp.name}%"),
                Quotation.lead_id.in_(db.query(Lead.id).filter(Lead.assigned_to == target_emp.id))
            ))
            lead_query = lead_query.filter(Lead.assigned_to == target_emp.id)

    # Date Range Filter (shared half-open parser used by Sales Overview too)
    now = datetime.now()
    s_dt = period["start"]
    e_dt = period["end"]
    date_label = period["label"]
    scoped_quote_query = quote_query
    if s_dt and e_dt:
        quote_query = quote_query.filter(
            func.coalesce(Quotation.issue_date, Quotation.created_at) >= s_dt,
            func.coalesce(Quotation.issue_date, Quotation.created_at) < e_dt,
        )
        lead_query = lead_query.filter(
            Lead.created_at >= s_dt, Lead.created_at < e_dt
        )

    # Active salesperson / scope IDs filter for unified revenue computation.
    # Always a concrete Sales roster, never None (which would include every
    # department for an Admin).
    allowed_emp_ids = list(scoped_emp_ids)

    # Use Unified RevenueService for won transactions deduplication
    sales_summary = RevenueService.get_sales_summary(
        db=db,
        start_date=s_dt,
        end_date=e_dt,
        salesperson_id=salesperson_id,
        employee_ids_filter=allowed_emp_ids,
        # Company/team/department reports must include confirmed invoices that
        # were recorded without a salesperson (for example by Finance). Own-scope
        # and strict Sales Lead/Executive reports exclude unattributed revenue.
        include_unassigned=(not own_scope and not strict_sales_team_scope),
    )
    revenue_transactions = sales_summary["revenue_transactions"]

    # Previous-period summary uses the exact same permission and salesperson
    # filters, so deltas compare like with like instead of a looser count.
    previous_sales_summary = None
    previous_quote_query = None
    if period["has_period"]:
        previous_sales_summary = RevenueService.get_sales_summary(
            db=db,
            start_date=period["previous_start"],
            end_date=period["previous_end"],
            salesperson_id=salesperson_id,
            employee_ids_filter=allowed_emp_ids,
            include_unassigned=(not own_scope and not strict_sales_team_scope),
        )
        previous_quote_query = scoped_quote_query.filter(
            func.coalesce(Quotation.issue_date, Quotation.created_at)
            >= period["previous_start"],
            func.coalesce(Quotation.issue_date, Quotation.created_at)
            < period["previous_end"],
        )

    all_docs = quote_query.all()
    all_leads = lead_query.all()

    # A deal may have a quotation, a proforma and an invoice. Link those
    # documents back into one deal so every report counts the deal once, at
    # its latest stage. Documents without a lead/source-quotation link stay
    # standalone, keeping genuine separate deals for the same customer apart.
    deal_groups = build_deal_groups(all_docs)
    group_by_doc_id, group_by_lead_id = _deal_group_index(deal_groups)

    # Deals that already have a confirmed invoice (or a won lead) are closed.
    # Their earlier quotations/proformas must not linger in the open pipeline.
    closed_lead_ids = {
        transaction["lead_id"]
        for transaction in sales_summary["transactions"]
        if transaction.get("lead_id")
    }
    closed_invoice_ids = {
        transaction["invoice_id"]
        for transaction in sales_summary["transactions"]
        if transaction.get("invoice_id")
    }

    # One representative document per open deal: the latest document in the
    # highest pipeline stage reached by that deal.
    open_pipeline_deals = [
        (group, group.best_pipeline_document())
        for group in open_pipeline_groups(
            deal_groups, closed_lead_ids, closed_invoice_ids
        )
    ]

    pipeline_quotes = [representative for _, representative in open_pipeline_deals]

    # 1. Calculate Real Totals strictly from Won Sales Transactions (Deduplicated).
    # Zero-value documents are not revenue and must not inflate the payment count.
    total_rev_val = sales_summary["total_revenue"]
    paid_rev_val = sales_summary["collected_revenue"]
    payments_count = sales_summary["successful_payments_count"]

    # Monthly targets come from the SalesTarget table, falling back to the
    # employee's configured monthly target. When neither exists the target is
    # genuinely zero, not an invented ₹1,50,000 placeholder.
    from models.sales_target import SalesTarget

    def _months_in_window(window_start, window_end):
        months = []
        cursor = datetime(window_start.year, window_start.month, 1)
        while cursor < window_end:
            months.append((cursor.year, cursor.month))
            cursor = (cursor + timedelta(days=32)).replace(day=1)
        return months

    def _target_for_months(months):
        total = 0.0
        for year, month in months:
            records = (
                db.query(SalesTarget)
                .filter(
                    SalesTarget.employee_id.in_(allowed_emp_ids),
                    SalesTarget.period_type == "monthly",
                    SalesTarget.period_month == month,
                    SalesTarget.period_year == year,
                )
                .all()
            )
            if records:
                total += sum(float(t.target_amount or 0.0) for t in records)
            else:
                total += sum(
                    float(getattr(e, "monthly_target", 0) or 0.0)
                    for e in active_emps
                )
        return total

    target_months = (
        _months_in_window(period["start"], period["end"])
        if period["has_period"]
        else [(now.year, now.month)]
    )
    team_target = _target_for_months(target_months)

    previous_team_target = 0.0
    if period["has_period"]:
        previous_team_target = _target_for_months(
            _months_in_window(period["previous_start"], period["previous_end"])
        )

    # Pipeline: sum of quotations / proformas in pipeline - strictly separate from actual revenue
    pipeline_val = sum(float(q.grand_total or 0.0) for q in pipeline_quotes)

    achieved_pct = round((total_rev_val / team_target) * 100, 1) if team_target > 0 else 0.0
    previous_revenue_val = (
        previous_sales_summary["total_revenue"]
        if previous_sales_summary is not None
        else None
    )
    previous_achieved_pct = None
    if previous_team_target > 0 and previous_revenue_val is not None:
        previous_achieved_pct = round(
            (previous_revenue_val / previous_team_target) * 100, 1
        )

    # Previous open pipeline, grouped exactly like the current pipeline so a
    # quote and its later proforma are only counted once.
    previous_pipeline_val = None
    if previous_sales_summary is not None:
        previous_docs = previous_quote_query.all()
        previous_groups = build_deal_groups(previous_docs)
        previous_closed_lead_ids = {
            transaction["lead_id"]
            for transaction in previous_sales_summary["transactions"]
            if transaction.get("lead_id")
        }
        previous_closed_invoice_ids = {
            transaction["invoice_id"]
            for transaction in previous_sales_summary["transactions"]
            if transaction.get("invoice_id")
        }
        previous_pipeline_val = sum(
            float(group.best_pipeline_document().grand_total or 0.0)
            for group in open_pipeline_groups(
                previous_groups,
                previous_closed_lead_ids,
                previous_closed_invoice_ids,
            )
            if group.best_pipeline_document() is not None
        )

    def format_inr(amt):
        amt = float(amt or 0)
        lakhs = amt / 100000.0
        if lakhs >= 1.0:
            return f"₹{lakhs:.2f} L"
        return f"₹{int(amt):,}"

    revenue_delta = _delta_meta(
        total_rev_val,
        previous_revenue_val,
        format_inr(previous_revenue_val),
        period["has_period"],
    )
    # Keep the payment basis alongside the honest period comparison. The old
    # label said only "collected: ... · N payments", which hid whether any
    # comparable previous period existed.
    revenue_delta["vs_label"] = (
        f"{revenue_delta['vs_label']} · collected: {format_inr(paid_rev_val)} · "
        f"{payments_count} payment{'s' if payments_count != 1 else ''}"
    )
    pipeline_delta = _delta_meta(
        pipeline_val,
        previous_pipeline_val,
        format_inr(previous_pipeline_val),
        period["has_period"],
    )
    achievement_delta = _delta_meta(
        achieved_pct,
        previous_achieved_pct,
        f"{previous_achieved_pct:.1f}%" if previous_achieved_pct is not None else "-",
        period["has_period"],
    )

    kpis = {
        "total_revenue": {
            "value": format_inr(total_rev_val),
            **revenue_delta,
            "raw_val": round(total_rev_val / 100000.0, 2),
            "collected_revenue": format_inr(paid_rev_val),
            "collected_raw": round(paid_rev_val / 100000.0, 2),
            "payments_count": payments_count,
            "transactions_count": len(revenue_transactions),
        },
        "upsell_revenue": {
            "value": format_inr(sales_summary["upsell_revenue"]),
            "raw_val": round(sales_summary["upsell_revenue"] / 100000.0, 2),
            "collected_revenue": format_inr(
                sales_summary["upsell_collected_revenue"]
            ),
            "collected_raw": round(
                sales_summary["upsell_collected_revenue"] / 100000.0, 2
            ),
            "payments_count": sales_summary["upsell_payments_count"],
            "deals_count": sales_summary["upsell_deals_count"],
            "transactions_count": sales_summary["upsell_transactions_count"],
        },
        "target": {
            "value": format_inr(team_target),
            "achieved_pct": min(100.0, achieved_pct),
            "vs_label": (
                f"{achieved_pct}% achieved"
                if team_target > 0
                else "No target assigned for this period"
            ),
            "raw_val": round(team_target / 100000.0, 2)
        },
        "pipeline_value": {
            "value": format_inr(pipeline_val),
            **pipeline_delta,
            "vs_label": (
                pipeline_delta["vs_label"]
                if pipeline_delta["change"] is not None
                else "in active pipeline & proposals (select a date range to compare)"
            ),
            "raw_val": round(pipeline_val / 100000.0, 2)
        },
        "achievement": {
            "value": f"{achieved_pct}%",
            **achievement_delta,
            "vs_label": (
                achievement_delta["vs_label"]
                if achievement_delta["change"] is not None
                else f"target: {format_inr(team_target)}"
            ),
            "raw_val": achieved_pct
        }
    }

    # 2. Monthly Trend (Past 6 Months) from the same revenue transactions as
    # the headline KPI. Missing history shows zero; no synthetic target curve.
    trend_months = []
    trend_rev = []
    trend_tgt = []
    current_month_index = now.year * 12 + (now.month - 1)
    for offset in range(-5, 1):
        month_index = current_month_index + offset
        cursor_year, cursor_month_zero = divmod(month_index, 12)
        cursor = datetime(cursor_year, cursor_month_zero + 1, 1)
        next_year, next_month_zero = divmod(month_index + 1, 12)
        next_cursor = datetime(next_year, next_month_zero + 1, 1)
        trend_months.append(cursor.strftime("%b %Y"))

        m_sum = sum(
            float(t["amount"] or 0.0)
            for t in revenue_transactions
            if t.get("date")
            and t["date"] != datetime.min
            and cursor <= t["date"] < next_cursor
        )
        trend_rev.append(round(m_sum / 100000.0, 2))
        m_tgt_val = _target_for_months([(cursor.year, cursor.month)])
        trend_tgt.append(round(m_tgt_val / 100000.0, 2))

    monthly_trend = {
        "months": trend_months,
        "revenue": trend_rev,
        "target": trend_tgt
    }

    # 3. Revenue by Salesperson (Calculated strictly from won sales transactions)
    colors = ["#3b82f6", "#10b981", "#f59e0b", "#8b5cf6", "#06b6d4", "#ec4899", "#6366f1"]
    revenue_by_salesperson = []
    
    emp_map = {e.id: {"emp": e, "revenue": 0.0, "won_count": 0} for e in active_emps}
    for t in revenue_transactions:
        eid = t.get("salesperson_id")
        # RevenueService is already filtered to the authorized Sales roster.
        # Never fall back to the first employee: that would attribute another
        # department's deal to a Salesperson and corrupt the ranking.
        if eid and eid in emp_map:
            emp_map[eid]["revenue"] += t["amount"]
            emp_map[eid]["won_count"] += 1

    sorted_emps = sorted(emp_map.values(), key=lambda x: x["revenue"], reverse=True)
    for idx, item in enumerate(sorted_emps):
        e = item["emp"]
        rev_amt = item["revenue"]
        rev_lakhs = round(rev_amt / 100000.0, 2)
        color = colors[idx % len(colors)]
        
        raw_name = (e.name or "").strip()
        if raw_name.lower() in ["system administrator", "admin user", "administrator"]:
            short_name = "Admin"
        else:
            parts = raw_name.split()
            if len(parts) > 1:
                short_name = f"{parts[0]} {parts[1][0]}."
            elif len(raw_name) > 9:
                short_name = f"{raw_name[:8]}…"
            else:
                short_name = raw_name.capitalize() if raw_name else f"User {e.id}"

        revenue_by_salesperson.append({
            "name": raw_name.capitalize() if raw_name.islower() else raw_name,
            "short_name": short_name,
            "revenue": rev_lakhs,
            "formatted": format_inr(rev_amt),
            "color": color
        })

    # 4. Revenue by Lead Source (strictly from Won Sales Transactions)
    source_stats = {}
    for l in all_leads:
        src = (l.source or "Direct").strip()
        if src.lower() in ["website", "website forms"]:
            src = "Website"
        elif src.lower() in ["excel", "excel uploads"]:
            src = "Excel"
        elif src.lower() in ["ivr", "doocti", "doocti_inbound"]:
            src = "IVR / Phone"
        elif "meta" in src.lower():
            src = "Meta Ads"
        elif "google" in src.lower():
            src = "Google Ads"
        else:
            src = "Direct"

        if src not in source_stats:
            source_stats[src] = {"leads": 0, "won": 0, "revenue": 0.0}
        source_stats[src]["leads"] += 1

    for t in revenue_transactions:
        src_raw = (t.get("source") or "Direct").lower()
        if "website" in src_raw:
            src = "Website"
        elif "meta" in src_raw:
            src = "Meta Ads"
        elif "ivr" in src_raw or "doocti" in src_raw:
            src = "IVR / Phone"
        elif "excel" in src_raw:
            src = "Excel"
        elif "google" in src_raw:
            src = "Google Ads"
        else:
            src = "Direct"

        if src not in source_stats:
            source_stats[src] = {"leads": 0, "won": 0, "revenue": 0.0}
        source_stats[src]["won"] += 1
        source_stats[src]["revenue"] += t["amount"]

    revenue_by_source = []
    source_colors = {
        "Direct": "#3b82f6",
        "Website": "#10b981",
        "Excel": "#f59e0b",
        "IVR / Phone": "#8b5cf6",
        "Meta Ads": "#06b6d4",
        "Google Ads": "#f43f5e"
    }
    for src_name, s_data in sorted(source_stats.items(), key=lambda x: x[1]["revenue"], reverse=True):
        rev = s_data["revenue"]
        pct = round((rev / total_rev_val * 100), 1) if total_rev_val > 0 else 0.0
        revenue_by_source.append({
            "source": src_name,
            "leads": s_data["leads"],
            "won": s_data["won"],
            "revenue": format_inr(rev),
            "percentage": pct,
            "color": source_colors.get(src_name, "#64748b")
        })

    # 5. Deal Status by Revenue. Only stages with real monetary documents are
    # reported; earlier placeholder percentages fabricated Demo/Qualification
    # amounts that did not exist in the database.
    won_sum = total_rev_val
    proposal_sum = sum(
        float(q.grand_total or 0.0)
        for q in pipeline_quotes
        if document_stage(q) == STAGE_PROPOSAL
    )
    negotiation_sum = sum(
        float(q.grand_total or 0.0)
        for q in pipeline_quotes
        if document_stage(q) == STAGE_NEGOTIATION
    )

    deal_status_by_revenue = [
        {"stage": "Won (Billed)", "amount": format_inr(won_sum), "val": round(won_sum / 100000.0, 2), "color": "#10b981"},
        {"stage": "Proposal Sent", "amount": format_inr(proposal_sum), "val": round(proposal_sum / 100000.0, 2), "color": "#3b82f6"},
        {"stage": "Negotiation", "amount": format_inr(negotiation_sum), "val": round(negotiation_sum / 100000.0, 2), "color": "#f59e0b"},
    ]

    # 6. Deal / Revenue Details Table (one row per deal, Won deals first)
    won_rows_by_key = {}
    for t in sorted(revenue_transactions, key=lambda x: x["date"], reverse=True):
        deal_key = _deal_key_for_transaction(t, group_by_doc_id, group_by_lead_id)

        row = won_rows_by_key.get(deal_key)
        if row is None:
            b_date = (
                t["date"].strftime("%b %d, %Y")
                if t["date"] and t["date"] != datetime.min
                else "-"
            )
            won_rows_by_key[deal_key] = {
                "id": t["lead_id"] or t["invoice_id"] or 0,
                "lead_id": t["lead_id"],
                "invoice_id": t["invoice_id"],
                "invoice_ids": [t["invoice_id"]] if t["invoice_id"] else [],
                "customer": t["company_name"] or t["customer_name"],
                "deal_name": t["deal_name"],
                "salesperson": t["salesperson_name"],
                "amount": f"₹{int(t['amount']):,}",
                "raw_amount": float(t["amount"] or 0.0),
                "status": "Won",
                "expected_close": b_date,
                "won_date": b_date,
                "doc_type": t["doc_type"],
                "origin": t["origin"],
            }
        else:
            # Multiple invoices for the same deal stay one won row. Their
            # amounts are added together so reported revenue is unchanged.
            row["raw_amount"] += float(t["amount"] or 0.0)
            row["amount"] = f"₹{int(row['raw_amount']):,}"
            if t["invoice_id"] and t["invoice_id"] not in row["invoice_ids"]:
                row["invoice_ids"].append(t["invoice_id"])
                row["invoice_id"] = t["invoice_id"]

    deals_details = list(won_rows_by_key.values())

    # Pipeline Quotations / Proformas under negotiation/proposals, one row per
    # open deal. Documents belonging to a won deal were already filtered out.
    for q in sorted(
        pipeline_quotes, key=lambda x: x.created_at or datetime.min, reverse=True
    ):
        st = document_stage(q)
        c_name = q.customer_name or q.company_name or "Valued Customer"
        sp_name = q.prepared_by or (active_emps[0].name if active_emps else "Sales Rep")

        if not q.prepared_by and q.lead_id:
            lead_obj = next((l for l in all_leads if l.id == q.lead_id), None)
            if lead_obj and lead_obj.assigned_to:
                emp_obj = next((e for e in active_emps if e.id == lead_obj.assigned_to), None)
                if emp_obj:
                    sp_name = emp_obj.name

        exp_date = q.valid_till.strftime("%b %d, %Y") if q.valid_till else (
            (q.created_at + timedelta(days=15)).strftime("%b %d, %Y") if q.created_at else "-"
        )

        deals_details.append({
            "id": q.id,
            "lead_id": q.lead_id,
            "invoice_id": None,
            "invoice_ids": [],
            "customer": c_name,
            "deal_name": f"{q.doc_number or 'Quotation'} ({q.doc_type.capitalize()})",
            "salesperson": sp_name,
            "amount": f"₹{int(q.grand_total or 0):,}",
            "raw_amount": float(q.grand_total or 0),
            "status": st,
            "expected_close": exp_date,
            "won_date": "-",
            "doc_type": q.doc_type,
            "origin": "PIPELINE"
        })

    salespersons_list = [{"id": 0, "name": "All Salespersons"}]
    for emp in active_emps:
        salespersons_list.append({"id": emp.id, "name": emp.name})

    return {
        "date_range": date_label,
        "kpis": kpis,
        "monthly_trend": monthly_trend,
        "revenue_by_salesperson": revenue_by_salesperson,
        "revenue_by_source": revenue_by_source,
        "deal_status_by_revenue": deal_status_by_revenue,
        "deals_details": deals_details,
        "filter_options": {
            "teams": _sales_team_options(db, sales_employee_ids),
            "salespersons": salespersons_list
        }
    }
