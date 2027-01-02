import csv
import io
import logging
import math
import re
from types import SimpleNamespace

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from fastapi import APIRouter, Depends, Query, UploadFile, File, HTTPException, status
from fastapi.responses import StreamingResponse, Response
from sqlalchemy.orm import Session, selectinload, aliased
from sqlalchemy import and_, or_, desc, asc, func, select, case, text, false
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import DataError, IntegrityError
from typing import List, Optional
from datetime import datetime, timedelta, date, time, timezone

logger = logging.getLogger("leads_router")

from utils.timezone import get_ist_now, format_ist_datetime, format_ist_date, format_ist_time
from utils.phone import sql_strip_phone

from database import get_db
from models.user import User
from models.employee import Employee
from models.lead import Lead, LeadAssignment, LeadStatusHistory, LeadEnquiry
from models.excel_import import ExcelImportBatch
from models.audit_log import AuditLog
from models.activity import LeadActivity
from models.customer import Customer
from models.followup import Followup, FollowupHistory
from models.call_log import CallLog

from schemas.lead import (
    LeadCreate,
    LeadUpdate,
    LeadOut,
    LeadAssignRequest,
    LeadBulkAssignRequest,
    LeadStatusRequest,
    LeadNoteRequest,
    LeadActivityOut,
    LeadAssignmentOut,
    LeadEnquiryOut,
    AutoAssignConfigOut,
    AutoAssignConfigUpdate,
    QuoteTaskQuotationCreateRequest,
    LegacyImportBatchAdoptRequest,
    ExcelImportBatchRevokeRequest,
)
from schemas.workflow import DealWonRequest, SupportHandoffOut, SupportStatusUpdateRequest
from services.auth import get_current_user, require_roles, require_permission
from services.billing_terms import default_terms_for_category
from utils.document_status import invoice_document_status
from utils.payment_status import FINANCE_STATUS_PAID, normalize_finance_status
from services.permission_service import (
    user_has_permission, 
    get_user_view_scope, 
    get_authorized_call_employee_ids,
    is_support_lead_authorized,
    get_support_authorized_lead_ids
)
from services.delete_request_service import handle_entity_deletion
from services.audit import log_audit
from services.reinquiry_service import ReInquiryService, ReInquiryLookupCache
from services.lead_number_service import (
    detach_lead_numbers,
    get_lead_number,
    get_lead_numbers,
)
from services.followup_visibility_service import (
    apply_followup_visibility_filter,
    build_followup_ownership,
)
from services.channel_partner_sync import (
    ChannelPartnerStatusSyncError,
    retry_channel_partner_status_sync,
    sync_channel_partner_status_for_lead,
    validate_channel_partner_status_change,
    validate_channel_partner_transition,
)
from services.lead_assignment_notification_service import (
    create_lead_assignment_notification,
    publish_lead_assignment_signal,
    suppress_pending_assignment_popups,
)
from services.purchase_details_service import build_support_purchase_details
from services.support_service import (
    batch_customer_pocs,
    primary_poc_from_list,
    serialize_poc,
)
from services.hierarchy_service import (
    DEPT_BUSINESS_DEVELOPMENT,
    DEPT_SALES,
    get_employee_team_ids,
    get_team_employee_ids_from_user,
    normalize_role,
    ROLE_ADMIN,
    ROLE_BD_MANAGER,
    ROLE_SALES_MANAGER,
    ROLE_SALES_LEAD,
    ROLE_SALES_EXECUTIVE,
    ROLE_SUPPORT_MANAGER,
    ROLE_SUPPORT_EXECUTIVE,
    SUPPORT_MANAGER_ROLES,
    resolve_sales_hierarchy_role,
    get_sales_hierarchy_team_employee_ids,
)
from services.department_service import get_department_performance_employee_ids
from services.excel_service import (
    generate_excel_template,
    parse_and_validate_excel_leads,
    generate_error_rows_excel
)
from services.activity_visibility_service import can_view_activity
from services.business_development_service import (
    apply_call_log_department_scope,
    apply_followup_department_scope,
    apply_lead_department_scope,
    bd_lead_id_subquery,
    can_access_lead_department,
    employee_is_bd,
    ensure_lead_department_access,
    get_bd_scope_employee_ids,
    is_bd_special_admin,
    lead_belongs_to_bd,
    user_is_bd,
)
from utils.support_status import (
    InvalidSupportStatusError,
    require_support_status,
    support_status_storage_values,
)
from utils.lead_status import (
    STATUS_CONVERTED_TO_SUPPORT,
    STATUS_NEW,
    STATUS_TRIAL,
    canonical_new_status,
    is_converted_to_support_status,
    is_trial_status,
    is_won_or_converted_status,
    is_won_status,
    normalize_lead_status,
    trial_status_for,
)

router = APIRouter(prefix="/leads", tags=["Leads"])

SUPPORT_ROLES = {ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE}


def _is_support_actor(user: User) -> bool:
    """True for Support employees/managers, including legacy SUPPORT labels."""
    if not user:
        return False
    if normalize_role(user.role) in SUPPORT_ROLES:
        return True
    return (user.department or "").strip().upper() == "SUPPORT"

def get_employee_for_user(user: User, db: Session) -> Optional[Employee]:
    return db.query(Employee).filter(Employee.user_id == user.id).first()


def _apply_sales_hierarchy_lead_scope(query, current_user: User, db: Session):
    """Apply the effective Sales hierarchy branch to a lead query.

    Returns ``None`` when the caller is not an effective Sales hierarchy
    actor so legacy Admin/non-Sales behavior can be preserved by callers.
    Sales Managers retain unassigned leads for distribution; Sales Leads and
    Sales Executives never see unassigned leads.
    """
    sales_role = resolve_sales_hierarchy_role(current_user, db=db)
    if sales_role not in (ROLE_SALES_MANAGER, ROLE_SALES_LEAD, ROLE_SALES_EXECUTIVE):
        return None
    team_ids = get_sales_hierarchy_team_employee_ids(current_user, db)
    if sales_role == ROLE_SALES_MANAGER:
        if team_ids:
            return query.filter(
                or_(Lead.assigned_to.in_(team_ids), Lead.assigned_to.is_(None))
            )
        return query.filter(Lead.assigned_to.is_(None))
    if team_ids:
        return query.filter(Lead.assigned_to.in_(team_ids))
    return query.filter(Lead.id == -1)


def _apply_sales_lead_scope(query, current_user: User, db: Session):
    """Restrict a lead query to the Sales dashboard population.

    The dashboard counts leads owned by the caller's authorised Sales roster
    plus unassigned leads. The default Leads list is wider (all non-BD leads),
    so an explicit ``sales_only`` request must intersect the two.
    """
    scoped = _apply_sales_hierarchy_lead_scope(query, current_user, db)
    if scoped is not None:
        return scoped
    sales_employee_ids = get_department_performance_employee_ids(
        db, current_user, DEPT_SALES
    )
    if normalize_role(current_user.role) in (ROLE_SALES_LEAD, ROLE_SALES_EXECUTIVE):
        # Sales Lead/Executive dashboards are strictly self + assigned team
        # leads. Unassigned leads are not part of their scope.
        if sales_employee_ids:
            return query.filter(Lead.assigned_to.in_(sales_employee_ids))
        return query.filter(Lead.id == -1)
    if sales_employee_ids:
        return query.filter(
            or_(
                Lead.assigned_to.in_(sales_employee_ids),
                Lead.assigned_to.is_(None),
            )
        )
    return query.filter(Lead.assigned_to.is_(None))

def get_team_employee_ids(manager_emp_id: int, db: Session) -> List[int]:
    team = db.query(Employee).filter(Employee.manager_id == manager_emp_id).all()
    return [e.id for e in team] + [manager_emp_id]


def _employee_user_is_active(emp: Employee, db: Session) -> bool:
    """Employees without a linked user are allowed only when the employee
    record itself is active. A linked inactive user always disqualifies."""
    if not emp or (emp.status or "").strip().upper() != "ACTIVE":
        return False
    if not emp.user_id:
        return True
    user = db.query(User).filter(User.id == emp.user_id).first()
    return bool(user and user.is_active)


def _query_bool(value, default: bool = False) -> bool:
    """Normalize a FastAPI boolean query parameter for direct function calls.

    FastAPI resolves ``Query(False)`` to a real bool for HTTP requests. Tests
    and internal callers may invoke the function directly, where the default is
    still the ``Query`` object; treating that as truthy would silently enable a
    BD-only scope.
    """
    return value if isinstance(value, bool) else default


def is_active_sales_manager(emp: Optional[Employee], db: Session) -> bool:
    """Fallback target rule for non-Sales-Manager/non-Admin assigners.

    Sales Executives, Support Managers/Executives, Admins and inactive
    employees are not valid Sales owners under this legacy rule. Admin and
    Sales Manager assignment paths use ``can_assign_sales_employee`` instead.
    """
    if not emp:
        return False
    if normalize_role(emp.role) != ROLE_SALES_MANAGER:
        return False
    if not _employee_user_is_active(emp, db):
        return False
    dept = (emp.department or "").strip().upper()
    return dept in ("", "SALES", "SALE")


def is_active_sales_employee(emp: Optional[Employee], db: Session) -> bool:
    """Bulk assignment targets may be any active Sales employee.

    Bulk assignment distributes a batch across the Sales team, so both Sales
    Managers and Sales Executives are valid owners. Support, Finance, Admin
    and inactive employees are still rejected.
    """
    if not emp:
        return False
    if normalize_role(emp.role) not in (ROLE_SALES_MANAGER, ROLE_SALES_LEAD, ROLE_SALES_EXECUTIVE):
        return False
    if not _employee_user_is_active(emp, db):
        return False
    dept = (emp.department or "").strip().upper()
    return dept in ("", "SALES", "SALE")


SUPER_ADMIN_ROLES = {"SUPER_ADMIN", "SUPERADMIN", "SUPER ADMIN"}


def _is_assignment_admin(user: Optional[User]) -> bool:
    """Admins (including a platform Super Admin login) keep company-wide access."""
    if not user:
        return False
    raw_role = (user.role or "").strip().upper()
    return normalize_role(raw_role) == ROLE_ADMIN or raw_role in SUPER_ADMIN_ROLES


def get_sales_team_employee_ids(
    manager_emp: Optional[Employee], db: Session
) -> set:
    """Resolve every direct/indirect reportee under a Sales Manager/Lead.

    Uses the cycle-safe reporting graph shared with the Sales hierarchy so
    ``Employee.manager_id``, ``Employee.reporting_manager_id`` and
    ``User.reporting_manager_id`` links all participate without ambiguous
    numeric id collisions between user and employee tables. The manager is
    never returned as their own reportee.
    """
    if not manager_emp:
        return set()
    team_ids = set(get_employee_team_ids(manager_emp.id, db))
    team_ids.discard(manager_emp.id)
    return team_ids


def get_assignable_sales_employees(
    current_user: User, db: Session
) -> List[Employee]:
    """Active Sales employees the authenticated user may assign leads to.

    Admin/Super Admin keep company-wide access to every active Sales employee.
    A Sales Manager only receives active Sales employees in their own reporting
    team. Other departments use their own assignment endpoints, so they never
    receive the Sales list.
    """
    if _is_assignment_admin(current_user):
        candidates = (
            db.query(Employee)
            .filter(Employee.status == "ACTIVE")
            .order_by(Employee.name.asc())
            .all()
        )
    elif normalize_role(current_user.role) in (ROLE_SALES_MANAGER, ROLE_SALES_LEAD):
        current_emp = get_employee_for_user(current_user, db)
        team_ids = get_sales_team_employee_ids(current_emp, db)
        if not team_ids:
            return []
        candidates = (
            db.query(Employee)
            .filter(
                Employee.id.in_(team_ids),
                Employee.status == "ACTIVE",
            )
            .order_by(Employee.name.asc())
            .all()
        )
    else:
        return []

    result = []
    for emp in candidates:
        if employee_is_bd(emp):
            continue
        if not is_active_sales_employee(emp, db):
            continue
        result.append(emp)
    return result


def can_assign_sales_employee(
    current_user: User,
    target_emp: Optional[Employee],
    db: Session,
    allow_any_sales_for_other_roles: bool = False,
) -> bool:
    """Authorize a Sales lead assignment target for the current user.

    Admin/Super Admin may assign any active Sales employee. A Sales Manager may
    only assign an active Sales employee from their own reporting team. Other
    roles keep the previous target rules so their existing permissions are not
    changed by the Sales hierarchy fix.
    """
    if not target_emp:
        return False

    if _is_assignment_admin(current_user):
        return is_active_sales_employee(target_emp, db)

    if normalize_role(current_user.role) in (ROLE_SALES_MANAGER, ROLE_SALES_LEAD):
        if not is_active_sales_employee(target_emp, db):
            return False
        current_emp = get_employee_for_user(current_user, db)
        return target_emp.id in get_sales_team_employee_ids(current_emp, db)

    if allow_any_sales_for_other_roles:
        return is_active_sales_employee(target_emp, db)
    return is_active_sales_manager(target_emp, db)


def is_active_support_executive(emp: Optional[Employee], db: Session) -> bool:
    """Support assignment targets must be active Support Executives.

    Support Managers, Admins, Sales employees, inactive users and employees
    from other departments are intentionally rejected.
    """
    if not emp:
        return False
    if normalize_role(emp.role) != ROLE_SUPPORT_EXECUTIVE:
        return False
    if not _employee_user_is_active(emp, db):
        return False
    return (emp.department or "").strip().upper() == "SUPPORT"


def is_active_support_manager(emp: Optional[Employee], db: Session) -> bool:
    """Trial Support assignment targets must be active Support Managers.

    The manager is identified through the CRM's canonical role and
    department mapping (``SUPPORT_MANAGER_ROLES`` plus the Support
    department), never by matching a name or designation string. The linked
    login must carry the same manager role so the assignment always points
    at a real Support Manager account. Support Executives, Admins, Sales
    employees, other departments and inactive records are rejected.
    """
    if not emp:
        return False
    if normalize_role(emp.role) != ROLE_SUPPORT_MANAGER:
        return False
    if not _employee_user_is_active(emp, db):
        return False
    if (emp.department or "").strip().upper() != "SUPPORT":
        return False
    if emp.user_id:
        user = db.query(User).filter(User.id == emp.user_id).first()
        if user and normalize_role(user.role) != ROLE_SUPPORT_MANAGER:
            return False
    return True


def _resolve_employee_manager(emp: Employee, db: Session) -> Optional[Employee]:
    """Resolve the reporting manager of an employee without assuming whether
    the manager_id/reporting_manager_id points at employees or users."""
    if not emp:
        return None

    if emp.manager_id:
        manager = db.query(Employee).filter(Employee.id == emp.manager_id).first()
        if manager:
            return manager

    if emp.reporting_manager_id:
        manager = db.query(Employee).filter(Employee.id == emp.reporting_manager_id).first()
        if manager:
            return manager
        manager_user = db.query(User).filter(User.id == emp.reporting_manager_id).first()
        if manager_user:
            manager = db.query(Employee).filter(Employee.user_id == manager_user.id).first()
            if manager:
                return manager
            # Fall back to a synthetic employee-shaped object so the caller can
            # still display the username as the manager name.
            if manager_user.username:
                return Employee(id=manager_user.id, name=manager_user.username,
                                email="", username=manager_user.username,
                                role=manager_user.role or "")

    return None


def resolve_sales_manager(lead: Lead, db: Session) -> Optional[Employee]:
    """Return the Sales Manager responsible for a lead's Sales owner."""
    assigned = lead.assigned_employee
    if assigned:
        if normalize_role(assigned.role) == ROLE_SALES_MANAGER:
            return assigned
        manager = _resolve_employee_manager(assigned, db)
        if manager:
            return manager

    # Preserve attribution when the lead was assigned by a Sales Manager even
    # if the current owner no longer has a reporting manager configured.
    assigner = lead.assigned_by_employee
    if assigner and normalize_role(assigner.role) == ROLE_SALES_MANAGER:
        return assigner
    return None


def get_latest_support_handoff(db: Session, lead_id: int):
    from models.workflow import SupportHandoff
    return (
        db.query(SupportHandoff)
        .filter(SupportHandoff.lead_id == lead_id)
        .order_by(desc(SupportHandoff.id))
        .first()
    )


def build_support_handoff_map(db: Session, lead_ids: List[int]) -> dict:
    """Fetch the latest Support handoff for many leads in one query."""
    if not lead_ids:
        return {}
    from models.workflow import SupportHandoff

    handoffs = (
        db.query(SupportHandoff)
        .filter(SupportHandoff.lead_id.in_(lead_ids))
        .order_by(desc(SupportHandoff.id))
        .all()
    )
    latest = {}
    for handoff in handoffs:
        latest.setdefault(handoff.lead_id, handoff)
    return latest


def build_sales_manager_map(db: Session, leads: List[Lead]) -> dict:
    """Batch-resolve Sales Managers for a page of leads.

    Mirrors ``resolve_sales_manager`` exactly but replaces the per-row
    employee/user lookups with a handful of set-based queries.
    """
    if not leads:
        return {}

    employee_ids = set()
    user_fallback_ids = set()
    for lead in leads:
        assigned = lead.assigned_employee
        if assigned:
            if normalize_role(assigned.role) == ROLE_SALES_MANAGER:
                continue
            if assigned.manager_id:
                employee_ids.add(assigned.manager_id)
            if assigned.reporting_manager_id:
                employee_ids.add(assigned.reporting_manager_id)
                user_fallback_ids.add(assigned.reporting_manager_id)

    employees_by_id = {}
    if employee_ids:
        employees_by_id = {
            emp.id: emp
            for emp in db.query(Employee).filter(Employee.id.in_(employee_ids)).all()
        }

    # reporting_manager_id may point to a User rather than an Employee. Resolve
    # that legacy shape in two set-based queries instead of per lead.
    users_by_id = {}
    if user_fallback_ids:
        from models.user import User

        users_by_id = {
            user.id: user
            for user in db.query(User).filter(User.id.in_(user_fallback_ids)).all()
        }
        unresolved_user_ids = [
            user_id for user_id in user_fallback_ids
            if user_id not in employees_by_id and user_id in users_by_id
        ]
        if unresolved_user_ids:
            for emp in db.query(Employee).filter(Employee.user_id.in_(unresolved_user_ids)).all():
                employees_by_id.setdefault(emp.user_id, emp)

    result = {}
    for lead in leads:
        manager = None
        assigned = lead.assigned_employee
        if assigned:
            if normalize_role(assigned.role) == ROLE_SALES_MANAGER:
                manager = assigned
            else:
                if assigned.manager_id:
                    manager = employees_by_id.get(assigned.manager_id)
                if manager is None and assigned.reporting_manager_id:
                    manager = employees_by_id.get(assigned.reporting_manager_id)
                    if manager is None:
                        manager_user = users_by_id.get(assigned.reporting_manager_id)
                        if manager_user and manager_user.username:
                            manager = SimpleNamespace(
                                id=manager_user.id,
                                name=manager_user.username,
                            )

        if manager is None:
            assigner = lead.assigned_by_employee
            if assigner and normalize_role(assigner.role) == ROLE_SALES_MANAGER:
                manager = assigner

        result[lead.id] = manager
    return result


def log_lead_activity(db: Session, lead_id: int, performed_by_id: Optional[int], activity_type: str, description: str):
    activity = LeadActivity(
        lead_id=lead_id,
        performed_by=performed_by_id,
        activity_type=activity_type,
        description=description,
        created_at=datetime.utcnow()
    )
    db.add(activity)

def build_lead_out(
    lead: Lead,
    current_user: Optional[User] = None,
    db: Optional[Session] = None,
    support_handoff=None,
    sales_manager=None,
    include_timeline: bool = True,
    lead_number: Optional[int] = None
) -> LeadOut:
    """Serialize a lead.

    ``include_timeline=False`` is used by list endpoints. The table only needs
    the lead row fields, so loading every activity, assignment and enquiry for
    each row is pure overhead (and the largest source of N+1 queries on the
    Leads screen). Detail endpoints keep the full timeline.

    ``lead_number`` is the permanent serial from ``lead_numbers``. List
    endpoints pass a pre-fetched map; detail endpoints let this function load
    the single value so every response exposes the same number.
    """
    if lead_number is None and db is not None and lead.id is not None:
        lead_number = get_lead_number(db, lead.id)

    activities_out = []
    for act in (lead.activities if include_timeline else []):
        # Department isolation is enforced on every embedded activity list, not
        # only on the shared /activities feed. Sales users never receive
        # Support onboarding notes and vice versa.
        if not can_view_activity(act, current_user, db):
            continue
        perf_name = act.performed_by_employee.name if act.performed_by_employee else "System"
        activities_out.append(LeadActivityOut(
            id=act.id,
            performed_by=act.performed_by,
            performed_by_name=perf_name,
            activity_type=act.activity_type,
            description=act.description,
            created_at=act.created_at
        ))

    assignments_out = []
    for asgn in (lead.assignments if include_timeline else []):
        to_name = asgn.assigned_to_employee.name if asgn.assigned_to_employee else f"Employee #{asgn.assigned_to}"
        by_name = asgn.assigned_by_employee.name if asgn.assigned_by_employee else "System (Automatic)"
        assignments_out.append(LeadAssignmentOut(
            id=asgn.id,
            lead_id=asgn.lead_id,
            assigned_to=asgn.assigned_to,
            assigned_to_name=to_name,
            assigned_by=asgn.assigned_by,
            assigned_by_name=by_name,
            assigned_at=asgn.assigned_at,
            assignment_method=getattr(asgn, "assignment_method", "MANUAL") or "MANUAL",
            notes=asgn.notes
        ))

    full_name = lead.name
    if not full_name and (lead.first_name or lead.last_name):
        full_name = f"{lead.first_name or ''} {lead.last_name or ''}".strip()

    loc = lead.location
    if not loc and (lead.city or lead.state):
        loc = f"{lead.city or ''}, {lead.state or ''}".strip(', ')

    enquiries_out = []
    for enq in ((lead.enquiries if include_timeline else []) or []):
        enquiries_out.append(LeadEnquiryOut(
            id=enq.id,
            lead_id=enq.lead_id,
            enquiry_number=enq.enquiry_number,
            enquiry_type=enq.enquiry_type,
            source=enq.source,
            campaign_name=enq.campaign_name,
            website_name=enq.website_name,
            landing_page=enq.landing_page,
            requirement_notes=enq.requirement_notes,
            created_at=enq.created_at
        ))

    # ------------------------------------------------------------------
    # Sales Manager / Support assignment / conversion projections
    # ------------------------------------------------------------------
    if include_timeline:
        sales_manager = resolve_sales_manager(lead, db) if db else sales_manager
        if support_handoff is None and db:
            support_handoff = get_latest_support_handoff(db, lead.id)

    support_assigned_to = None
    support_assigned_to_name = None
    support_manager_id = None
    support_manager_name = None
    support_assigned_at = None
    support_handoff_id = None

    if support_handoff:
        support_handoff_id = support_handoff.id
        support_assigned_to = support_handoff.assigned_agent_id
        support_assigned_to_name = support_handoff.assigned_agent_name
        support_manager_id = support_handoff.support_manager_id
        support_manager_name = support_handoff.support_manager_name

    # The dedicated Support owner column is authoritative after a
    # reassignment. It keeps the newest employee visible even on pages that do
    # not load the handoff relation, while `Lead.assigned_to` remains Sales.
    support_owner_id = getattr(lead, "support_employee_id", None)
    if support_owner_id:
        support_owner = (
            db.query(Employee).filter(Employee.id == support_owner_id).first()
            if db else None
        )
        support_assigned_to = support_owner_id
        support_assigned_to_name = support_owner.name if support_owner else None
        if support_owner and not support_manager_id:
            if normalize_role(support_owner.role) == ROLE_SUPPORT_MANAGER:
                # The assigned owner is itself the Support Manager, so it must
                # not be projected as somebody else's (e.g. the Admin's)
                # manager.
                support_manager_id = support_owner.id
                support_manager_name = support_owner.name
            else:
                owner_manager = _resolve_employee_manager(support_owner, db)
                if owner_manager:
                    support_manager_id = owner_manager.id
                    support_manager_name = owner_manager.name

    # Legacy rows assigned a Support employee directly still display correctly
    # in the read-only Sales projection. New assignments never overwrite
    # Lead.assigned_to, so this fallback is strictly backwards compatible.
    if not support_assigned_to and lead.assigned_employee:
        legacy_emp = lead.assigned_employee
        if normalize_role(legacy_emp.role) == ROLE_SUPPORT_EXECUTIVE:
            support_assigned_to = legacy_emp.id
            support_assigned_to_name = legacy_emp.name
            if not support_manager_id:
                legacy_manager = _resolve_employee_manager(legacy_emp, db) if db else None
                if legacy_manager:
                    support_manager_id = legacy_manager.id
                    support_manager_name = legacy_manager.name

    # Support assignment timestamp is recorded on the auditable LeadAssignment
    # row, keeping both Sales and Support attribution intact.
    support_assignment_rows = [
        a for a in ((lead.assignments if include_timeline else []) or [])
        if (getattr(a, "assignment_method", "") or "").upper()
        in ("MANUAL_SUPPORT", "TRIAL_SUPPORT_EXECUTIVE")
    ]
    if support_assignment_rows:
        latest_support_assignment = max(
            support_assignment_rows,
            key=lambda a: a.assigned_at or datetime.min
        )
        support_assigned_at = latest_support_assignment.assigned_at
        if not support_assigned_to:
            support_assigned_to = latest_support_assignment.assigned_to
            support_assigned_to_name = (
                latest_support_assignment.assigned_to_employee.name
                if latest_support_assignment.assigned_to_employee else None
            )
    elif support_handoff and support_assigned_to:
        support_assigned_at = support_handoff.updated_at

    # A trial customer can receive a Support owner before the deal is ever
    # converted. That assignment lives on leads.trial_support_employee_id and
    # is only a display/reminder fallback: a Support handoff, a legacy direct
    # Support owner or a MANUAL_SUPPORT row always win, and no Support status
    # is written from here.
    is_converted = normalize_lead_status(lead.status) == STATUS_CONVERTED_TO_SUPPORT
    trial_support_emp = None
    trial_support_id = getattr(lead, "trial_support_employee_id", None)
    if trial_support_id and db:
        trial_support_emp = (
            db.query(Employee).filter(Employee.id == trial_support_id).first()
        )
    if not trial_support_emp:
        trial_support_id = None
    if trial_support_emp and not support_assigned_to:
        support_assigned_to = trial_support_emp.id
        support_assigned_to_name = trial_support_emp.name
        if normalize_role(trial_support_emp.role) == ROLE_SUPPORT_MANAGER:
            # The trial contact is itself the Support Manager, so it must not
            # be projected as somebody else's (e.g. the Admin's) manager.
            support_manager_id = trial_support_emp.id
            support_manager_name = trial_support_emp.name
        elif not support_manager_id:
            trial_support_manager = _resolve_employee_manager(trial_support_emp, db)
            if trial_support_manager:
                support_manager_id = trial_support_manager.id
                support_manager_name = trial_support_manager.name

    if (
        trial_support_emp
        and not is_converted
        and normalize_role(trial_support_emp.role) == ROLE_SUPPORT_MANAGER
    ):
        # A trial Executive allocation must not move manager attribution away
        # from the Support Manager selected when the trial period was set.
        support_manager_id = trial_support_emp.id
        support_manager_name = trial_support_emp.name

    conversion_event = None
    for history in ((lead.status_history if include_timeline else []) or []):
        if normalize_lead_status(history.new_status) == STATUS_CONVERTED_TO_SUPPORT:
            if conversion_event is None or (history.changed_at or datetime.min) > (conversion_event.changed_at or datetime.min):
                conversion_event = history
    if is_converted:
        support_assignment_status = "ASSIGNED" if support_assigned_to else "NOT_ASSIGNED"
    else:
        support_assignment_status = "AWAITING_CONVERSION"

    trial_end_date = getattr(lead, "trial_end_date", None)
    trial_start_date = getattr(lead, "trial_start_date", None)
    trial_days_remaining = (
        (trial_end_date - get_ist_now().date()).days
        if trial_end_date else None
    )
    is_trial_expired = bool(
        is_trial_status(lead.status)
        and trial_end_date
        and trial_end_date < get_ist_now().date()
    )
    # Derived, never persisted: keeps Sales and Support statuses untouched
    # while still reporting Trial Active / Expiring Soon / Expired / etc.
    trial_duration_days = (
        (trial_end_date - trial_start_date).days
        if trial_end_date and trial_start_date else None
    )
    trial_status = trial_status_for(lead.status, trial_end_date)

    return LeadOut(
        id=lead.id,
        lead_number=lead_number,
        # Compatibility alias for cached frontend bundles. Both fields expose
        # the same permanent serial; neither is a list position any more.
        display_number=lead_number,
        first_name=lead.first_name,
        last_name=lead.last_name,
        name=full_name or "Unnamed Lead",
        phone=lead.phone,
        whatsapp_number=lead.whatsapp_number,
        email=lead.email,
        designation=lead.designation,
        company=lead.company,
        industry=lead.industry,
        website=lead.website,
        company_size=lead.company_size,
        city=lead.city,
        state=lead.state,
        country=getattr(lead, 'country', 'India') or 'India',
        location=loc,
        source=lead.source,
        status=canonical_new_status(lead.status),
        campaign_name=lead.campaign_name,
        website_id=lead.website_id,
        website_name=lead.website_name,
        landing_page=lead.landing_page,
        rating=lead.rating,
        priority=lead.priority,
        requirement_notes=lead.requirement_notes,
        product_category=getattr(lead, 'product_category', None) or 'UNCLASSIFIED',
        product_category_confirmed=bool(getattr(lead, 'product_category_confirmed', False)),
        followup_date=lead.followup_date,
        followup_time=lead.followup_time,
        trial_start_date=getattr(lead, "trial_start_date", None),
        trial_end_date=trial_end_date,
        trial_days_remaining=trial_days_remaining,
        is_trial_expired=is_trial_expired,
        trial_duration_days=trial_duration_days,
        trial_status=trial_status,
        trial_support_employee_id=trial_support_id,
        trial_support_employee_name=(
            trial_support_emp.name if trial_support_emp else None
        ),
        trial_support_employee_role=(
            trial_support_emp.role if trial_support_emp else None
        ),
        assigned_to=lead.assigned_to,
        assigned_employee_name=lead.assigned_employee.name if lead.assigned_employee else None,
        assigned_by=lead.assigned_by,
        assigned_at=lead.assigned_at,
        created_at=lead.created_at,
        updated_at=lead.updated_at,
        lead_received_at=lead.created_at,
        lead_received_formatted=format_ist_datetime(lead.created_at),
        lead_received_date=format_ist_date(lead.created_at),
        lead_received_time=format_ist_time(lead.created_at),
        # Re-Inquiry Tracking Fields
        is_reinquiry=bool(getattr(lead, "is_reinquiry", False)),
        reinquiry_count=getattr(lead, "reinquiry_count", 0) or 0,
        total_enquiries=getattr(lead, "total_enquiries", 1) or 1,
        first_enquiry_date=getattr(lead, "first_enquiry_date", None) or lead.created_at,
        latest_enquiry_date=getattr(lead, "latest_enquiry_date", None) or lead.created_at,
        previous_sources=getattr(lead, "previous_sources", None) or lead.source,
        latest_source=getattr(lead, "latest_source", None) or lead.source,
        # WA HRMS Channel Partner mapping (kept separate from CRM status)
        channel_partner_lead_id=getattr(lead, "channel_partner_lead_id", None),
        channel_partner_id=getattr(lead, "channel_partner_id", None),
        channel_partner_name=getattr(lead, "channel_partner_name", None),
        channel_partner_code=getattr(lead, "channel_partner_code", None),
        channel_partner_status=getattr(lead, "channel_partner_status", None),
        channel_partner_details_json=getattr(lead, "channel_partner_details_json", None),
        channel_partner_sync_status=getattr(lead, "channel_partner_sync_status", None),
        channel_partner_last_synced_at=getattr(lead, "channel_partner_last_synced_at", None),
        channel_partner_last_sync_error=getattr(lead, "channel_partner_last_sync_error", None),
        channel_partner_pending_status=getattr(lead, "channel_partner_pending_status", None),
        channel_partner_status_updated_at=getattr(lead, "channel_partner_status_updated_at", None),
        channel_partner_sync_message=getattr(lead, "_channel_partner_sync_message", None),
        # QuoteTask Integration Mapping Fields
        quotetask_quotation_id=lead.quotetask_quotation_id,
        quotetask_quotation_number=lead.quotetask_quotation_number,
        quotetask_quotation_status=lead.quotetask_quotation_status,
        quotetask_quotation_amount=lead.quotetask_quotation_amount,
        quotetask_quotation_url=lead.quotetask_quotation_url,
        quotetask_po_id=lead.quotetask_po_id,
        quotetask_po_number=lead.quotetask_po_number,
        quotetask_po_status=lead.quotetask_po_status,
        quotetask_synced_at=lead.quotetask_synced_at,
        # Sales Manager / Support assignment / conversion projections
        sales_manager_id=sales_manager.id if sales_manager else None,
        sales_manager_name=sales_manager.name if sales_manager else None,
        support_assigned_to=support_assigned_to,
        support_assigned_to_name=support_assigned_to_name,
        support_assigned_at=support_assigned_at,
        support_manager_id=support_manager_id,
        support_manager_name=support_manager_name,
        support_assignment_status=support_assignment_status,
        is_converted_to_support=is_converted,
        converted_to_support_at=conversion_event.changed_at if conversion_event else None,
        converted_to_support_by=conversion_event.changed_by if conversion_event else None,
        converted_to_support_by_name=(
            conversion_event.changed_by_employee.name
            if conversion_event and conversion_event.changed_by_employee else None
        ),
        support_handoff_id=support_handoff_id,
        department_id=getattr(lead, "department_id", None),
        is_bd=(getattr(lead, "department_id", None) or "").strip().upper()
        in ("BUSINESS_DEVELOPMENT", "BD"),
        activities=activities_out,
        assignments=assignments_out,
        enquiries=enquiries_out
    )

# Server-side pagination defaults for the Leads list
DEFAULT_LEADS_PAGE_SIZE = 150


def resolve_leads_pagination(page: Optional[int], page_size: Optional[int], skip: int, limit: Optional[int]):
    """Resolve the requested page window.

    - `page` + `page_size` (web Leads table) selects the page window directly.
    - `page` + `limit` (mobile app) keeps the caller's page size.
    - Legacy `skip`/`limit` callers keep behaving exactly as before.
    Returns (page, page_size, offset).
    """
    eff_limit = limit if limit is not None and limit > 0 else None

    if page is not None and not (skip and skip > 0):
        # Server-side pagination mode
        eff_page_size = page_size or eff_limit or DEFAULT_LEADS_PAGE_SIZE
        offset = ((page if page > 0 else 1) - 1) * eff_page_size
    else:
        # Legacy offset mode (skip / limit)
        eff_page_size = eff_limit or 100
        offset = skip if skip and skip > 0 else 0

    eff_page = (offset // eff_page_size) + 1
    return eff_page, eff_page_size, offset


def leads_page_response(total: int, items: list, page: int, page_size: int) -> dict:
    """Standard paginated payload: items, total, page, page_size, total_pages."""
    total_pages = math.ceil(total / page_size) if page_size and page_size > 0 else 0
    return {
        "total": total,
        "items": items,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages
    }


def empty_leads_response(page: Optional[int], page_size: Optional[int], skip: int, limit: Optional[int]) -> dict:
    eff_page, eff_page_size, _ = resolve_leads_pagination(page, page_size, skip, limit)
    return leads_page_response(0, [], eff_page, eff_page_size)


def apply_lead_status_filter(query, status_filter: Optional[str]):
    """Apply the canonical status aliases shared by the Leads list endpoints.

    ``WON`` deliberately includes ``CONVERTED_TO_SUPPORT``: a converted deal is
    still a won deal for Sales reporting, so the Won tab/filter must return the
    same population its counter reports. The explicit
    ``CONVERTED_TO_SUPPORT`` filter remains available to narrow the list to
    deals that have already been handed to Support.
    """
    eff_status = (status_filter or "").strip()
    if not eff_status or eff_status.upper() == "ALL":
        return query

    st_clean = eff_status.upper()
    if st_clean in ["RE-INQUIRY", "REINQUIRY"]:
        query = query.filter(or_(Lead.status == "RE-INQUIRY", Lead.is_reinquiry == True))
    elif st_clean in ["NEW", "NEW LEAD", "NEW_LEAD"]:
        query = query.filter(or_(Lead.status == "NEW", Lead.status == "NEW LEAD", Lead.status == "NEW_LEAD"))
    elif st_clean in ["IN_PROGRESS", "IN PROGRESS"]:
        query = query.filter(or_(Lead.status == "IN_PROGRESS", Lead.status == "IN PROGRESS", Lead.status == "CONTACTED", Lead.status == "INTERESTED"))
    elif st_clean in ["TRIAL", "TRIAL_LEAD", "TRIAL LEAD"]:
        query = query.filter(or_(
            Lead.status == "TRIAL",
            Lead.status == "Trial",
            Lead.status == "TRIAL LEAD",
            Lead.status == "TRIAL_LEAD",
        ))
    elif st_clean in ["CONVERTED_TO_SUPPORT", "CONVERTED TO SUPPORT", "CONVERTED-TO-SUPPORT"]:
        query = query.filter(or_(
            Lead.status == "CONVERTED_TO_SUPPORT",
            Lead.status == "CONVERTED TO SUPPORT",
            Lead.status == "CONVERTED-TO-SUPPORT"
        ))
    elif st_clean in ["WON", "CONVERTED"]:
        query = query.filter(or_(
            Lead.status == "WON",
            Lead.status == "CONVERTED",
            Lead.status == "Won",
            Lead.status == "CONVERTED_TO_SUPPORT",
            Lead.status == "CONVERTED TO SUPPORT",
            Lead.status == "CONVERTED-TO-SUPPORT",
        ))
    elif st_clean in ["FOLLOW-UP", "FOLLOW_UP"]:
        query = query.filter(or_(Lead.status == "FOLLOW-UP", Lead.status == "FOLLOW_UP"))
    elif st_clean in ["DEMO", "MEETING", "DEMO / MEETING", "DEMO/MEETING"]:
        query = query.filter(or_(Lead.status == "DEMO / MEETING", Lead.status == "DEMO", Lead.status == "MEETING"))
    elif st_clean in ["RNR", "RINGING_NO_RESPONSE", "RINGING NO RESPONSE"]:
        query = query.filter(or_(Lead.status == "RNR", Lead.status == "RINGING NO RESPONSE", Lead.status == "RINGING_NO_RESPONSE"))
    elif st_clean in ["JUNK", "SPAM", "INVALID"]:
        query = query.filter(or_(Lead.status == "JUNK", Lead.status == "SPAM", Lead.status == "INVALID"))
    else:
        query = query.filter(Lead.status.ilike(eff_status))
    return query


@router.get("")
@router.get("/")
def list_leads(
    search: Optional[str] = None,
    status_filter: Optional[str] = None,
    status_val: Optional[str] = Query(None, alias="status"),
    source_filter: Optional[str] = None,
    source: Optional[str] = None,
    product_category: Optional[str] = None,
    product_category_filter: Optional[str] = None,
    priority_filter: Optional[str] = None,
    priority: Optional[str] = None,
    assigned_to_filter: Optional[int] = None,
    assigned_to: Optional[int] = None,
    is_reinquiry_filter: Optional[bool] = None,
    sort_by: Optional[str] = "created_at",
    sort_order: Optional[str] = "desc",
    date_filter: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    skip: int = 0,
    limit: Optional[int] = Query(None, description="Legacy page size: used with `skip`, or as the page size when `page` is provided"),
    page: Optional[int] = Query(None, ge=1, description="1-based page number (server-side pagination)"),
    page_size: Optional[int] = Query(None, ge=1, le=1000, description="Records per page, used together with `page`"),
    bd_only: Optional[bool] = Query(False, description="Return only Business Development leads (BD users and BD special admins only)"),
    sales_only: Optional[bool] = Query(False, description="Restrict to the Sales dashboard population (Sales-owned plus unassigned)"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    bd_only = _query_bool(bd_only)
    sales_only = _query_bool(sales_only)
    query = db.query(Lead)
    current_emp = get_employee_for_user(current_user, db)

    # BACKEND DYNAMIC RBAC VISIBILITY ENFORCEMENT
    norm_role = normalize_role(current_user.role)
    if norm_role in [ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Support team cannot access Sales leads."
        )

    if not user_has_permission(current_user, "leads", "view", db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: You do not have permission to view leads."
        )

    # Department half of the scope. BD users can only ever see BD leads; every
    # other user is excluded from BD leads unless they are the BD special admin
    # explicitly asking for the BD section.
    query = apply_lead_department_scope(
        query, current_user, db, bd_only=bool(bd_only)
    )

    eff_assigned_to = assigned_to_filter if assigned_to_filter is not None else assigned_to

    scope = get_user_view_scope(current_user, "leads", db)
    if scope == "none":
        return empty_leads_response(page, page_size, skip, limit)
    elif scope == "own":
        if current_emp:
            query = query.filter(Lead.assigned_to == current_emp.id)
        else:
            return empty_leads_response(page, page_size, skip, limit)
    elif scope == "team":
        team_ids = get_team_employee_ids_from_user(current_user, db)
        if eff_assigned_to:
            if eff_assigned_to not in team_ids and current_user.role != "ADMIN":
                return empty_leads_response(page, page_size, skip, limit)
            query = query.filter(Lead.assigned_to == eff_assigned_to)
        elif norm_role == ROLE_SALES_LEAD:
            # Strictly team-assigned leads; never unassigned or cross-team.
            query = query.filter(Lead.assigned_to.in_(team_ids))
        else:
            query = query.filter(or_(Lead.assigned_to.in_(team_ids), Lead.assigned_to == None))
    else:  # "department" or "company"
        if eff_assigned_to:
            query = query.filter(Lead.assigned_to == eff_assigned_to)

    # Effective Sales hierarchy actors are always restricted to their own
    # reporting branch, regardless of the configured generic view scope.
    hierarchy_scoped = _apply_sales_hierarchy_lead_scope(query, current_user, db)
    if hierarchy_scoped is not None:
        query = hierarchy_scoped

    if sales_only:
        # A BD user has no Sales roster; return an empty result rather than
        # accidentally exposing unassigned BD leads through the Sales filter.
        if user_is_bd(current_user, db):
            return empty_leads_response(page, page_size, skip, limit)
        query = _apply_sales_lead_scope(query, current_user, db)

    if search:
        clean_s = search.strip()
        search_fmt = f"%{clean_s}%"
        # If user searches phone with or without spaces/dashes/prefixes, extract digits
        digits_only = "".join(filter(str.isdigit, clean_s))
        conditions = [
            Lead.name.ilike(search_fmt),
            Lead.first_name.ilike(search_fmt),
            Lead.last_name.ilike(search_fmt),
            Lead.phone.ilike(search_fmt),
            Lead.whatsapp_number.ilike(search_fmt),
            Lead.email.ilike(search_fmt),
            Lead.company.ilike(search_fmt)
        ]
        if len(digits_only) >= 4:
            # Compare against a formatting-free copy of the stored number so a
            # search for 8939431115 also finds a lead stored as 89394 31115,
            # +91 89394-31115 or (89394) 31115.
            phone_fmt = f"%{digits_only[-10:]}%"
            conditions.append(sql_strip_phone(Lead.phone).ilike(phone_fmt))
            conditions.append(
                sql_strip_phone(Lead.whatsapp_number).ilike(phone_fmt)
            )
        query = query.filter(or_(*conditions))

    query = apply_lead_status_filter(query, status_filter or status_val)

    if is_reinquiry_filter is not None:
        query = query.filter(Lead.is_reinquiry == is_reinquiry_filter)

    eff_source = source_filter or source
    if eff_source and eff_source.upper() != "ALL":
        src_upper = eff_source.strip().upper()
        if src_upper in ["META", "META ADS", "META_ADS"]:
            query = query.filter(or_(Lead.source == "META", Lead.source == "Meta Ads", Lead.source == "Meta"))
        elif src_upper in ["WEBSITE", "WEB"]:
            query = query.filter(or_(Lead.source == "WEBSITE", Lead.source == "Website"))
        elif src_upper in ["MANUAL"]:
            query = query.filter(or_(Lead.source == "MANUAL", Lead.source == "Manual"))
        elif src_upper in ["EXCEL", "IMPORT"]:
            query = query.filter(or_(Lead.source == "EXCEL", Lead.source == "Excel"))
        elif src_upper in ["CHANNEL_PARTNER", "CHANNEL PARTNER", "CHANNELPARTNER", "CHANNEL-PARTNER"]:
            query = query.filter(or_(
                Lead.source == "CHANNEL_PARTNER",
                Lead.source == "Channel Partner",
                Lead.source == "ChannelPartner",
            ))
        else:
            query = query.filter(Lead.source.ilike(eff_source))

    eff_category = product_category_filter or product_category
    if eff_category and eff_category.upper() != "ALL":
        cat_clean = eff_category.strip().upper()
        if cat_clean == "UNCLASSIFIED":
            query = query.filter(or_(Lead.product_category == None, Lead.product_category == "", Lead.product_category == "UNCLASSIFIED"))
        else:
            query = query.filter(Lead.product_category == cat_clean)

    eff_priority = priority_filter or priority
    if eff_priority and eff_priority.upper() != "ALL":
        p_clean = eff_priority.strip().upper()
        if p_clean in ["HOT", "HIGH"]:
            query = query.filter(or_(Lead.priority.ilike("HOT"), Lead.priority.ilike("HIGH"), Lead.rating.ilike("HOT")))
        elif p_clean in ["WARM", "MEDIUM"]:
            query = query.filter(or_(Lead.priority.ilike("WARM"), Lead.priority.ilike("MEDIUM"), Lead.rating.ilike("WARM")))
        elif p_clean in ["COLD", "LOW"]:
            query = query.filter(or_(Lead.priority.ilike("COLD"), Lead.priority.ilike("LOW"), Lead.rating.ilike("COLD")))
        else:
            query = query.filter(or_(Lead.priority.ilike(eff_priority.strip()), Lead.rating.ilike(eff_priority.strip())))

    # Lead Received Date / Time Filtering (Exact IST Date or Date Range)
    if date_filter:
        try:
            target_date = datetime.strptime(date_filter.strip(), "%Y-%m-%d")
            day_start = target_date.replace(hour=0, minute=0, second=0, microsecond=0)
            day_end = target_date.replace(hour=23, minute=59, second=59, microsecond=999999)
            query = query.filter(Lead.created_at >= day_start, Lead.created_at <= day_end)
        except Exception:
            pass

    if start_date:
        try:
            s_date = datetime.strptime(start_date.strip(), "%Y-%m-%d").replace(hour=0, minute=0, second=0, microsecond=0)
            query = query.filter(Lead.created_at >= s_date)
        except Exception:
            pass

    if end_date:
        try:
            e_date = datetime.strptime(end_date.strip(), "%Y-%m-%d").replace(hour=23, minute=59, second=59, microsecond=999999)
            query = query.filter(Lead.created_at <= e_date)
        except Exception:
            pass

    total = query.count()

    # Server-side pagination window (page/page_size, or legacy skip/limit)
    eff_page, eff_page_size, offset = resolve_leads_pagination(page, page_size, skip, limit)

    # Dynamic Sorting by Lead Received Date/Time (default desc: latest first)
    is_asc = bool(sort_order and sort_order.lower() == "asc")
    order_clause = asc(Lead.created_at) if is_asc else desc(Lead.created_at)
    leads = (
        query
        .options(
            selectinload(Lead.assigned_employee),
            selectinload(Lead.assigned_by_employee),
        )
        .order_by(order_clause, desc(Lead.id) if not is_asc else asc(Lead.id))
        .offset(offset)
        .limit(eff_page_size)
        .all()
    )

    # List rows do not need embedded timelines. Batch the two projections that
    # would otherwise issue per-lead queries, and return a compact payload.
    lead_ids = [lead.id for lead in leads]
    lead_numbers = get_lead_numbers(db, lead_ids)
    support_handoffs = build_support_handoff_map(db, lead_ids)
    sales_managers = build_sales_manager_map(db, leads)
    items = [
        build_lead_out(
            lead,
            current_user,
            db,
            support_handoff=support_handoffs.get(lead.id),
            sales_manager=sales_managers.get(lead.id),
            include_timeline=False,
            # Permanent global serial. It is independent of page, filter and
            # sort order, so it never restarts at 1 on page 1 or after a
            # deletion.
            lead_number=lead_numbers.get(lead.id),
        )
        for lead in leads
    ]
    return leads_page_response(total, items, eff_page, eff_page_size)

@router.get("/stats")
def get_leads_stats(
    only_my: Optional[bool] = Query(False),
    bd_only: Optional[bool] = Query(False),
    sales_only: Optional[bool] = Query(False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    bd_only = _query_bool(bd_only)
    only_my = _query_bool(only_my)
    sales_only = _query_bool(sales_only)
    current_emp = get_employee_for_user(current_user, db)
    
    base_query = apply_lead_department_scope(
        db.query(Lead), current_user, db, bd_only=bd_only
    )
    call_logs_query = apply_call_log_department_scope(
        db.query(CallLog), current_user, db, bd_only=bd_only
    )
    followups_query = apply_followup_department_scope(
        db.query(Followup).join(Lead, Followup.lead_id == Lead.id),
        current_user,
        db,
        bd_only=bd_only,
    )

    scope = get_user_view_scope(current_user, "leads", db)

    # Strictly scope follow-ups to the authenticated department and team
    followups_query = apply_followup_visibility_filter(
        followups_query, current_user, db
    )

    if only_my or scope == "own":
        if current_emp:
            base_query = base_query.filter(Lead.assigned_to == current_emp.id)
        else:
            return {
                "allLeads": 0, "metaLeads": 0, "websiteLeads": 0, "manualLeads": 0,
                "excelLeads": 0, "channelPartnerLeads": 0, "reinquiryLeads": 0,
                "myLeads": 0, "callLogs": 0, "followups": 0
            }
    elif scope == "team":
        team_ids = get_team_employee_ids_from_user(current_user, db)
        if normalize_role(current_user.role) == ROLE_SALES_LEAD:
            base_query = base_query.filter(Lead.assigned_to.in_(team_ids))
        else:
            base_query = base_query.filter(or_(Lead.assigned_to.in_(team_ids), Lead.assigned_to == None))

    hierarchy_scoped = _apply_sales_hierarchy_lead_scope(base_query, current_user, db)
    if hierarchy_scoped is not None:
        base_query = hierarchy_scoped

    if sales_only:
        if user_is_bd(current_user, db):
            base_query = base_query.filter(Lead.id == -1)
        else:
            base_query = _apply_sales_lead_scope(base_query, current_user, db)

    # One aggregate query replaces twelve sequential COUNT(*) round-trips.
    # The Leads screen polls these counters, so keeping this endpoint cheap is
    # important for both the API and the database.
    my_count_case = (
        case((Lead.assigned_to == current_emp.id, 1), else_=0)
        if current_emp else case((False, 1), else_=0)
    )
    metrics = base_query.with_entities(
        func.count(Lead.id).label("all_count"),
        func.coalesce(func.sum(case((or_(
            Lead.source == "META", Lead.source == "Meta Ads", Lead.source == "Meta"
        ), 1), else_=0)), 0).label("meta_count"),
        func.coalesce(func.sum(case((or_(
            Lead.source == "WEBSITE", Lead.source == "Website"
        ), 1), else_=0)), 0).label("website_count"),
        func.coalesce(func.sum(case((or_(
            Lead.source == "MANUAL", Lead.source == "Manual"
        ), 1), else_=0)), 0).label("manual_count"),
        func.coalesce(func.sum(case((or_(
            Lead.source == "EXCEL", Lead.source == "Excel"
        ), 1), else_=0)), 0).label("excel_count"),
        func.coalesce(func.sum(case((or_(
            Lead.source == "CHANNEL_PARTNER",
            Lead.source == "Channel Partner",
            Lead.source == "ChannelPartner",
        ), 1), else_=0)), 0).label("channel_partner_count"),
        func.coalesce(func.sum(case((Lead.is_reinquiry.is_(True), 1), else_=0)), 0).label("reinquiry_count"),
        func.coalesce(func.sum(case((or_(
            Lead.status == "NEW", Lead.status == "NEW LEAD", Lead.status == "NEW_LEAD", Lead.status == "New"
        ), 1), else_=0)), 0).label("new_count"),
        func.coalesce(func.sum(case((or_(
            Lead.status == "IN_PROGRESS",
            Lead.status == "IN PROGRESS",
            Lead.status == "CONTACTED",
            Lead.status == "INTERESTED",
        ), 1), else_=0)), 0).label("in_progress_count"),
        func.coalesce(func.sum(case((or_(
            Lead.rating.ilike("Hot"),
            Lead.priority.ilike("High"),
            Lead.priority.ilike("Hot"),
        ), 1), else_=0)), 0).label("hot_count"),
        func.coalesce(func.sum(case((or_(
            Lead.status == "TRIAL", Lead.status == "Trial", Lead.status == "TRIAL LEAD"
        ), 1), else_=0)), 0).label("trial_count"),
        func.coalesce(func.sum(case((or_(
            Lead.status == "CONVERTED_TO_SUPPORT",
            Lead.status == "CONVERTED TO SUPPORT",
            Lead.status == "CONVERTED-TO-SUPPORT",
        ), 1), else_=0)), 0).label("converted_to_support_count"),
        func.coalesce(func.sum(case((or_(
            Lead.status == "WON", Lead.status == "CONVERTED", Lead.status == "Won",
            Lead.status == "CONVERTED_TO_SUPPORT", Lead.status == "CONVERTED TO SUPPORT",
            Lead.status == "CONVERTED-TO-SUPPORT",
        ), 1), else_=0)), 0).label("won_count"),
        func.coalesce(func.sum(my_count_case), 0).label("my_count"),
    ).one()

    all_count = int(metrics.all_count or 0)
    meta_count = int(metrics.meta_count or 0)
    website_count = int(metrics.website_count or 0)
    manual_count = int(metrics.manual_count or 0)
    excel_count = int(metrics.excel_count or 0)
    channel_partner_count = int(metrics.channel_partner_count or 0)
    reinquiry_count = int(metrics.reinquiry_count or 0)
    new_count = int(metrics.new_count or 0)
    in_progress_count = int(metrics.in_progress_count or 0)
    hot_count = int(metrics.hot_count or 0)
    trial_count = int(metrics.trial_count or 0)
    converted_to_support_count = int(metrics.converted_to_support_count or 0)
    won_count = int(metrics.won_count or 0)
    my_count = int(metrics.my_count or 0)

    # Calculate call logs count strictly scoped by user call permissions and
    # by the BD/non-BD department split already applied above.
    authorized_call_emps = get_authorized_call_employee_ids(current_user, db)
    if authorized_call_emps is not None:
        if len(authorized_call_emps) == 0:
            call_logs_count = 0
        elif len(authorized_call_emps) == 1:
            call_logs_count = call_logs_query.filter(
                CallLog.employee_id == authorized_call_emps[0]
            ).count()
        else:
            call_logs_count = call_logs_query.filter(
                CallLog.employee_id.in_(authorized_call_emps)
            ).count()
    else:
        call_logs_count = call_logs_query.count()

    followups_count = followups_query.filter(Followup.status == "Pending").count()

    support_count = 0
    norm_role = normalize_role(current_user.role)
    if norm_role in [ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE, ROLE_ADMIN]:
        from models.workflow import SupportHandoff

        support_lead_ids = get_support_authorized_lead_ids(current_user, db)
        if support_lead_ids is not None:
            support_query = db.query(Lead.id).filter(
                Lead.id.in_(support_lead_ids)
            )
        else:
            support_query = db.query(Lead.id).join(
                SupportHandoff, SupportHandoff.lead_id == Lead.id
            )
        support_count = apply_lead_department_scope(
            support_query, current_user, db
        ).distinct().count()

    return {
        "allLeads": all_count,
        "metaLeads": meta_count,
        "websiteLeads": website_count,
        "manualLeads": manual_count,
        "excelLeads": excel_count,
        "channelPartnerLeads": channel_partner_count,
        "reinquiryLeads": reinquiry_count,
        "newLeads": new_count,
        "inProgressLeads": in_progress_count,
        "hotLeads": hot_count,
        "trialLeads": trial_count,
        "convertedToSupportLeads": converted_to_support_count,
        "wonLeads": won_count,
        "myLeads": my_count,
        "callLogs": call_logs_count,
        "followups": followups_count,
        "supportLeads": support_count
    }

@router.get("/my")
def list_my_leads(
    search: Optional[str] = None,
    status_filter: Optional[str] = None,
    source_filter: Optional[str] = None,
    skip: int = 0,
    limit: Optional[int] = Query(None, description="Legacy page size: used with `skip`, or as the page size when `page` is provided"),
    page: Optional[int] = Query(None, ge=1, description="1-based page number (server-side pagination)"),
    page_size: Optional[int] = Query(None, ge=1, le=1000, description="Records per page, used together with `page`"),
    bd_only: Optional[bool] = Query(False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    bd_only = _query_bool(bd_only)
    current_emp = get_employee_for_user(current_user, db)
    if not current_emp:
        return empty_leads_response(page, page_size, skip, limit)
    
    query = apply_lead_department_scope(
        db.query(Lead).filter(Lead.assigned_to == current_emp.id),
        current_user,
        db,
        bd_only=bd_only,
    )

    if search:
        clean_s = search.strip()
        search_fmt = f"%{clean_s}%"
        # If user searches phone with or without spaces/dashes/prefixes, extract digits
        digits_only = "".join(filter(str.isdigit, clean_s))
        conditions = [
            Lead.name.ilike(search_fmt),
            Lead.first_name.ilike(search_fmt),
            Lead.last_name.ilike(search_fmt),
            Lead.phone.ilike(search_fmt),
            Lead.whatsapp_number.ilike(search_fmt),
            Lead.email.ilike(search_fmt),
            Lead.company.ilike(search_fmt)
        ]
        if len(digits_only) >= 4:
            # Compare against a formatting-free copy of the stored number so a
            # search for 8939431115 also finds a lead stored as 89394 31115,
            # +91 89394-31115 or (89394) 31115.
            phone_fmt = f"%{digits_only[-10:]}%"
            conditions.append(sql_strip_phone(Lead.phone).ilike(phone_fmt))
            conditions.append(
                sql_strip_phone(Lead.whatsapp_number).ilike(phone_fmt)
            )
        query = query.filter(or_(*conditions))

    query = apply_lead_status_filter(query, status_filter)

    if source_filter:
        src_upper = source_filter.strip().upper()
        if src_upper in ["META", "META ADS", "META_ADS"]:
            query = query.filter(or_(Lead.source == "META", Lead.source == "Meta Ads", Lead.source == "Meta"))
        elif src_upper in ["WEBSITE", "WEB"]:
            query = query.filter(or_(Lead.source == "WEBSITE", Lead.source == "Website"))
        elif src_upper in ["MANUAL"]:
            query = query.filter(or_(Lead.source == "MANUAL", Lead.source == "Manual"))
        elif src_upper in ["EXCEL", "IMPORT"]:
            query = query.filter(or_(Lead.source == "EXCEL", Lead.source == "Excel"))
        elif src_upper in ["CHANNEL_PARTNER", "CHANNEL PARTNER", "CHANNELPARTNER", "CHANNEL-PARTNER"]:
            query = query.filter(or_(
                Lead.source == "CHANNEL_PARTNER",
                Lead.source == "Channel Partner",
                Lead.source == "ChannelPartner",
            ))
        else:
            query = query.filter(Lead.source.ilike(source_filter))

    total = query.count()

    # Server-side pagination window (page/page_size, or legacy skip/limit)
    eff_page, eff_page_size, offset = resolve_leads_pagination(page, page_size, skip, limit)
    leads = (
        query
        .options(
            selectinload(Lead.assigned_employee),
            selectinload(Lead.assigned_by_employee),
        )
        # Stable tie-breaker so the display sequence cannot reorder between
        # pages when two leads share the same created_at timestamp.
        .order_by(desc(Lead.created_at), desc(Lead.id))
        .offset(offset)
        .limit(eff_page_size)
        .all()
    )

    lead_ids = [lead.id for lead in leads]
    lead_numbers = get_lead_numbers(db, lead_ids)
    support_handoffs = build_support_handoff_map(db, lead_ids)
    sales_managers = build_sales_manager_map(db, leads)
    items = [
        build_lead_out(
            lead,
            current_user,
            db,
            support_handoff=support_handoffs.get(lead.id),
            sales_manager=sales_managers.get(lead.id),
            include_timeline=False,
            # Permanent global serial. It is independent of page, filter and
            # sort order, so it never restarts at 1 on page 1 or after a
            # deletion.
            lead_number=lead_numbers.get(lead.id),
        )
        for lead in leads
    ]
    return leads_page_response(total, items, eff_page, eff_page_size)

@router.get("/export/template")
def download_excel_template():
    stream = generate_excel_template()
    return StreamingResponse(
        stream,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=Lead_Import_Template.xlsx"}
    )

# Child tables that are created by the import itself. They are removed together
# with the batch leads; every other table that references a lead blocks a revoke
# so real CRM work (follow-ups, calls, quotations, conversions, ...) is never
# destroyed by undoing an upload.
IMPORT_REVOKE_ALLOWED_CHILD_TABLES = {
    "lead_activities",
    "lead_enquiries",
    "lead_assignments",
    # Serial rows are not deleted by a revoke: only their lead_id is cleared
    # so the numbers stay reserved. They must not block the revoke.
    "lead_numbers",
}


def _lead_fk_blockers(db: Session, lead_ids: List[int], allowed_tables: set) -> List[str]:
    """Return non-empty lead references outside the import-created child tables.

    This is an integrity check, not a tenant-owned row read. The raw SQL stays
    intentionally unscoped: a reference owned by any tenant must block the
    delete so the database can never be left with a dangling foreign key. It
    only returns table/column names and counts, never row contents.
    """
    if not lead_ids:
        return []

    try:
        inspector = sa_inspect(db.get_bind())
        table_names = sorted(inspector.get_table_names())
    except Exception as exc:
        logger.exception("Could not inspect lead dependencies for import revoke")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Could not verify whether these leads are used by other CRM "
                "records. Nothing was deleted; please try again."
            ),
        ) from exc

    id_list = ",".join(str(int(lead_id)) for lead_id in lead_ids)
    blockers: List[str] = []

    for table_name in table_names:
        if table_name in allowed_tables:
            continue
        try:
            foreign_keys = inspector.get_foreign_keys(table_name)
        except Exception:
            continue

        checked_columns = set()
        for foreign_key in foreign_keys:
            if (foreign_key.get("referred_table") or "").lower() != "leads":
                continue
            for column_name in foreign_key.get("constrained_columns") or []:
                if not column_name or column_name in checked_columns:
                    continue
                checked_columns.add(column_name)
                count = db.execute(
                    text(
                        f"SELECT COUNT(*) FROM `{table_name}` "
                        f"WHERE `{column_name}` IN ({id_list})"
                    )
                ).scalar() or 0
                if count:
                    blockers.append(f"{table_name}.{column_name} ({count})")

    return blockers


def _serialize_excel_import_batch(
    batch: ExcelImportBatch,
    remaining_lead_count: int,
    can_revoke: bool,
) -> dict:
    batch_status = (batch.status or "ACTIVE").upper()
    return {
        "id": batch.id,
        "filename": batch.filename,
        "uploaded_by": batch.uploaded_by_username,
        "imported_by": batch.imported_by,
        "imported_by_name": batch.imported_by_name,
        "created_at": batch.created_at.isoformat() if batch.created_at else None,
        "created_at_label": format_ist_datetime(batch.created_at),
        "total_rows": batch.total_rows or 0,
        "successful_rows": batch.successful_rows,
        "failed_rows": batch.failed_rows,
        "imported": batch.imported_count or 0,
        "reinquiries": batch.reinquiry_count or 0,
        "duplicates": batch.duplicate_count or 0,
        "invalid": batch.invalid_count or 0,
        "status": batch_status,
        "remaining_lead_count": remaining_lead_count,
        "can_revoke": bool(
            can_revoke
            and batch_status == "ACTIVE"
            and remaining_lead_count > 0
        ),
        "revoked_at_label": format_ist_datetime(batch.revoked_at),
        "revoked_by": batch.revoked_by_username,
        "revoked_lead_count": batch.revoked_lead_count or 0,
        "revoked_activity_count": batch.revoked_activity_count or 0,
        "revoked_enquiry_count": batch.revoked_enquiry_count or 0,
        "revoked_assignment_count": batch.revoked_assignment_count or 0,
    }


def _parse_import_audit_counts(details: Optional[str]):
    """Read "imported N new leads and M re-inquiries" from an audit entry."""
    if not details:
        return None
    match = re.search(
        r"Imported\s+(\d+)\s+new\s+leads?\s+and\s+(\d+)\s+re-?inquir",
        details,
        re.IGNORECASE,
    )
    if match:
        return int(match.group(1)), int(match.group(2))
    match = re.search(r"Imported\s+(\d+)\s+new\s+leads?", details, re.IGNORECASE)
    if match:
        return int(match.group(1)), 0
    return None


@router.post("/import/excel")
@router.post("/import")
async def import_leads_excel(
    file: UploadFile = File(...),
    bd: Optional[bool] = Query(False, description="Import leads into the Business Development department"),
    assigned_to: Optional[int] = Query(None, description="BD employee who owns new BD import leads (BD special admin only)"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("leads", "create"))
):
    # Bulk import is a bulk lead-create operation, so it uses the same dynamic
    # permission as single lead creation instead of a hardcoded role list. Sales
    # executives (and any custom role granted leads:create) can therefore import.
    bd = _query_bool(bd)
    if not isinstance(assigned_to, int) or isinstance(assigned_to, bool):
        assigned_to = None
    if not (file.filename.endswith('.xlsx') or file.filename.endswith('.xls')):
        raise HTTPException(status_code=400, detail="Invalid file type. Please upload an Excel (.xlsx) file.")

    contents = await file.read()

    # Bulk Excel imports are always owned by the authenticated employee who
    # uploads the file. The identity is resolved from the login token; the
    # frontend and the spreadsheet can never choose a different owner.
    importer = get_employee_for_user(current_user, db)
    if not importer:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Your login is not linked to an employee record, so imported "
                "leads cannot be assigned. Please contact an administrator."
            ),
        )
    importer_id = importer.id
    importer_name = importer.name or current_user.username

    is_bd_importer = user_is_bd(current_user, db)
    is_special_admin = is_bd_special_admin(current_user, db)
    import_as_bd = is_bd_importer or (bool(bd) and is_special_admin)
    if bool(bd) and not import_as_bd:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: you cannot import Business Development leads.",
        )

    import_department = DEPT_BUSINESS_DEVELOPMENT if import_as_bd else None
    owner_id = importer_id
    owner_name = importer_name
    if import_as_bd and not is_bd_importer:
        # A BD special admin is not itself a BD employee. The new BD leads must
        # be owned by an explicit BD employee in the BD scope.
        bd_scope_ids = set(get_bd_scope_employee_ids(current_user, db))
        if not assigned_to or assigned_to not in bd_scope_ids:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Select an active Business Development employee to own the "
                    "imported BD leads."
                ),
            )
        owner = db.query(Employee).filter(Employee.id == assigned_to).first()
        owner_id = owner.id
        owner_name = owner.name or current_user.username

    try:
        results = parse_and_validate_excel_leads(contents, db)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

    valid_leads = results["valid_leads"]
    created_count = 0
    reinquiry_count = 0
    now = get_ist_now()

    # Duplicate/re-inquiry detection used to run several unindexed queries per
    # row. On a large leads table that made bulk uploads exceed the browser
    # request timeout. Build the normalized phone/email index once per file
    # instead; matching rules are unchanged.
    lookup_cache = ReInquiryLookupCache(
        db,
        phones=[lead_data.get("phone") for lead_data in valid_leads],
        emails=[lead_data.get("email") for lead_data in valid_leads],
        department_id=import_department or "SALES",
    )

    # Every lead created by this import. They are excluded from duplicate
    # matching so that a row can never be classified as a re-inquiry of a row
    # created moments earlier in the same file.
    created_lead_ids = set()
    created_leads = []
    import_batch = None
    try:
        for lead_data in valid_leads:
            # The parser defaults the source to EXCEL; an explicit Source column is kept.
            if not lead_data.get("source"):
                lead_data["source"] = "EXCEL"
            # Ignore any "Assigned To" value from the spreadsheet. Re-inquiry
            # detection must run without an assignee so an existing lead's
            # owner is never changed by an import; new leads are assigned to
            # the importer immediately below.
            lead_data["assigned_to"] = None
            lead_data["department_id"] = import_department
            lead, is_reinquiry, enq = ReInquiryService.register_enquiry(
                db=db,
                enquiry_data=lead_data,
                creator_emp_id=importer_id,
                creator_name=importer_name,
                commit=False,
                exclude_lead_ids=created_lead_ids,
                lookup_cache=lookup_cache,
                department_id=import_department,
            )
            if is_reinquiry:
                reinquiry_count += 1
            else:
                # The importer (or the BD employee chosen by a BD special
                # admin) is the only valid owner for a new imported lead.
                # This assignment happens before commit, so no auto-assignment
                # job or retry can ever see it as unassigned.
                lead.assigned_to = owner_id
                lead.assigned_by = owner_id
                lead.assigned_at = now
                if normalize_lead_status(lead.status) in {"", STATUS_NEW}:
                    lead.status = "ASSIGNED"
                db.add(LeadAssignment(
                    lead_id=lead.id,
                    assigned_to=owner_id,
                    assigned_by=owner_id,
                    assigned_at=now,
                    assignment_method="EXCEL_IMPORT",
                    notes="Assigned to the importing employee during Excel import"
                ))
                created_count += 1
                created_lead_ids.add(lead.id)
                created_leads.append(lead)

        # Track this upload as a batch only when it actually created leads.
        # Re-inquiries already existed before the upload and are intentionally
        # not tagged, so a revoke can never delete them.
        if created_leads:
            import_batch = ExcelImportBatch(
                filename=file.filename,
                uploaded_by_id=current_user.id,
                uploaded_by_username=current_user.username,
                imported_by=owner_id,
                imported_by_name=owner_name,
                department_id=import_department,
                total_rows=results["total_rows"],
                imported_count=created_count,
                reinquiry_count=reinquiry_count,
                duplicate_count=results["duplicates"],
                invalid_count=results["invalid"],
            )
            db.add(import_batch)
            db.flush()
            for created_lead in created_leads:
                created_lead.import_batch_id = import_batch.id

        db.commit()
    except (DataError, IntegrityError) as exc:
        # A value the database rejects must not surface as an empty 500. The
        # whole upload is one transaction, so rolling back leaves no partial
        # import behind.
        db.rollback()
        logger.exception("Excel import failed while saving leads from '%s'", file.filename)
        raise HTTPException(
            status_code=400,
            detail=(
                "Import failed because the database rejected one or more rows. "
                "No leads from this upload were saved. Check the file for very "
                "long text values (Company/Name/Notes) and try again."
            )
        ) from exc

    batch_suffix = f" Batch #{import_batch.id}." if import_batch else ""
    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="IMPORT_EXCEL",
        entity_type="LEAD",
        entity_id=None,
        details=(
            f"Imported {created_count} new leads and {reinquiry_count} "
            f"re-inquiries from Excel '{file.filename}'.{batch_suffix}"
        )
    )

    return {
        "filename": file.filename,
        "batch_id": import_batch.id if import_batch else None,
        "imported_by": owner_id,
        "imported_by_name": owner_name,
        "department_id": import_department,
        "total_rows": results["total_rows"],
        "imported": created_count,
        "reinquiries": reinquiry_count,
        "duplicates": results["duplicates"],
        "invalid": results["invalid"],
        "invalid_rows": results["invalid_rows"]
    }

@router.post("/import/download-errors")
def download_import_errors(invalid_rows: List[dict]):
    stream = generate_error_rows_excel(invalid_rows)
    return StreamingResponse(
        stream,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=Import_Errors.xlsx"}
    )


@router.get("/import/batches")
def list_excel_import_batches(
    limit: int = Query(50, ge=1, le=200),
    bd_only: Optional[bool] = Query(False),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("leads", "view"))
):
    """Recent Excel/CSV import batches with live remaining-lead counts."""
    bd_only = _query_bool(bd_only)
    if not isinstance(limit, int):
        limit = 50
    batch_query = db.query(ExcelImportBatch)
    if is_bd_special_admin(current_user, db):
        if bd_only:
            batch_query = batch_query.filter(
                ExcelImportBatch.department_id == DEPT_BUSINESS_DEVELOPMENT
            )
        else:
            batch_query = batch_query.filter(
                or_(
                    ExcelImportBatch.department_id.is_(None),
                    ExcelImportBatch.department_id != DEPT_BUSINESS_DEVELOPMENT,
                )
            )
    elif user_is_bd(current_user, db):
        batch_query = batch_query.filter(
            ExcelImportBatch.department_id == DEPT_BUSINESS_DEVELOPMENT
        )
    else:
        batch_query = batch_query.filter(
            or_(
                ExcelImportBatch.department_id.is_(None),
                ExcelImportBatch.department_id != DEPT_BUSINESS_DEVELOPMENT,
            )
        )

    batches = (
        batch_query
        .order_by(
            ExcelImportBatch.created_at.desc(),
            ExcelImportBatch.id.desc(),
        )
        .limit(limit)
        .all()
    )

    batch_ids = [batch.id for batch in batches]
    remaining_counts = {}
    if batch_ids:
        remaining_counts = dict(
            db.query(Lead.import_batch_id, func.count(Lead.id))
            .filter(Lead.import_batch_id.in_(batch_ids))
            .group_by(Lead.import_batch_id)
            .all()
        )

    can_revoke = (
        current_user.role.upper() == "ADMIN"
        or (
            user_has_permission(current_user, "leads", "delete", db)
            and user_has_permission(current_user, "leads", "approve", db)
        )
    )

    return {
        "can_revoke": bool(can_revoke),
        "batches": [
            _serialize_excel_import_batch(
                batch,
                remaining_counts.get(batch.id, 0),
                can_revoke,
            )
            for batch in batches
        ],
    }


@router.post("/import/batches/adopt-legacy")
def adopt_legacy_excel_import_batch(
    payload: LegacyImportBatchAdoptRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("leads", "delete")),
):
    """Link leads from a pre-tracking Excel upload to a new batch.

    Imports made before batch tracking existed have no ``import_batch_id``.
    This endpoint finds the matching audit-log entry, verifies that the exact
    expected number of Excel leads was created in the requested time window,
    and tags only those leads with a new ACTIVE batch. It never deletes
    anything; the normal revoke endpoint performs the deletion afterwards
    with all of its safety checks.
    """
    is_admin = current_user.role.upper() == "ADMIN"
    can_approve = is_admin or user_has_permission(
        current_user, "leads", "approve", db
    )
    if not can_approve:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Only an administrator or a user with lead approval permission "
                "can adopt a legacy Excel import."
            ),
        )
    if user_is_bd(current_user, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="BD users cannot adopt legacy non-BD import batches.",
        )

    filename = (payload.filename or "").strip()
    if not filename:
        raise HTTPException(status_code=400, detail="filename is required")
    if payload.expected_imported < 1:
        raise HTTPException(
            status_code=400,
            detail="expected_imported must be greater than zero",
        )

    audit_query = db.query(AuditLog).filter(
        AuditLog.action == "IMPORT_EXCEL"
    )
    if payload.audit_log_id is not None:
        audit_query = audit_query.filter(AuditLog.id == payload.audit_log_id)
    else:
        audit_query = audit_query.filter(
            AuditLog.details.like(f"%{filename}%")
        )
    audit = audit_query.order_by(AuditLog.id.desc()).first()
    if not audit:
        raise HTTPException(
            status_code=404,
            detail="No IMPORT_EXCEL audit entry was found for that file.",
        )
    if filename.lower() not in (audit.details or "").lower():
        raise HTTPException(
            status_code=400,
            detail="The audit entry does not belong to the supplied filename.",
        )

    parsed_counts = _parse_import_audit_counts(audit.details)
    if not parsed_counts:
        raise HTTPException(
            status_code=400,
            detail="Could not read the imported lead count from the audit entry.",
        )
    imported_count, reinquiry_count = parsed_counts
    if imported_count != payload.expected_imported:
        raise HTTPException(
            status_code=400,
            detail=(
                f"The audit entry says {imported_count} new lead(s), not "
                f"{payload.expected_imported}. Nothing was changed."
            ),
        )

    if payload.created_from or payload.created_to:
        if not payload.created_from or not payload.created_to:
            raise HTTPException(
                status_code=400,
                detail="created_from and created_to must be supplied together.",
            )
        created_from = payload.created_from
        created_to = payload.created_to
        if created_from > created_to:
            raise HTTPException(
                status_code=400,
                detail="created_from must be earlier than created_to.",
            )
    else:
        if payload.window_minutes < 1 or payload.window_minutes > 1440:
            raise HTTPException(
                status_code=400,
                detail="window_minutes must be between 1 and 1440.",
            )
        # AuditLog.created_at is UTC-naive while Lead.created_at is IST-naive.
        audit_ist = audit.created_at + timedelta(hours=5, minutes=30)
        created_from = audit_ist - timedelta(minutes=payload.window_minutes)
        created_to = audit_ist + timedelta(minutes=2)

    existing_batch = (
        db.query(ExcelImportBatch)
        .filter(
            ExcelImportBatch.filename == filename,
            ExcelImportBatch.imported_count == imported_count,
            ExcelImportBatch.status == "ACTIVE",
        )
        .first()
    )
    if existing_batch:
        raise HTTPException(
            status_code=400,
            detail=(
                f"This import is already tracked as batch "
                f"#{existing_batch.id}."
            ),
        )

    candidates = (
        db.query(Lead)
        .filter(
            Lead.source.in_(["EXCEL", "Excel"]),
            Lead.import_batch_id.is_(None),
            Lead.created_at >= created_from,
            Lead.created_at <= created_to,
            or_(
                Lead.department_id.is_(None),
                Lead.department_id != DEPT_BUSINESS_DEVELOPMENT,
            ),
            or_(Lead.is_reinquiry.is_(False), Lead.is_reinquiry.is_(None)),
        )
        .order_by(Lead.id.asc())
        .all()
    )
    if len(candidates) != imported_count:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Expected {imported_count} untracked Excel lead(s) between "
                f"{created_from.isoformat()} and {created_to.isoformat()}, "
                f"but found {len(candidates)}. Nothing was changed."
            ),
        )

    sample = [
        {
            "id": lead.id,
            "name": lead.name,
            "phone": lead.phone,
            "created_at": lead.created_at.isoformat() if lead.created_at else None,
        }
        for lead in candidates[:5]
    ]
    common = {
        "filename": filename,
        "audit_log_id": audit.id,
        "imported": imported_count,
        "reinquiries": reinquiry_count,
        "created_from": created_from.isoformat(),
        "created_to": created_to.isoformat(),
        "sample": sample,
    }
    if payload.dry_run:
        return {"status": "dry_run", **common}

    if not payload.confirm:
        raise HTTPException(
            status_code=400,
            detail="Set confirm=true to adopt this batch.",
        )

    # Best-effort importer identification for the legacy audit entry. Existing
    # lead assignments are never changed by an adoption.
    legacy_user = (
        db.query(User).filter(User.id == audit.user_id).first()
        if audit.user_id
        else None
    )
    legacy_employee = (
        get_employee_for_user(legacy_user, db) if legacy_user else None
    )

    batch = ExcelImportBatch(
        filename=filename,
        uploaded_by_id=audit.user_id,
        uploaded_by_username=audit.username,
        imported_by=legacy_employee.id if legacy_employee else None,
        imported_by_name=legacy_employee.name if legacy_employee else None,
        created_at=audit.created_at + timedelta(hours=5, minutes=30),
        total_rows=imported_count + reinquiry_count,
        imported_count=imported_count,
        reinquiry_count=reinquiry_count,
        duplicate_count=0,
        invalid_count=0,
        status="ACTIVE",
    )
    db.add(batch)
    db.flush()
    for lead in candidates:
        lead.import_batch_id = batch.id
    db.commit()

    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="IMPORT_EXCEL_BATCH_ADOPTED",
        entity_type="EXCEL_IMPORT_BATCH",
        entity_id=str(batch.id),
        details=(
            f"Adopted legacy Excel import '{filename}' from audit entry "
            f"#{audit.id}: tagged {imported_count} lead(s) created between "
            f"{created_from.isoformat()} and {created_to.isoformat()}. "
            "No leads were deleted."
        ),
    )

    return {"status": "adopted", "batch_id": batch.id, **common}


@router.post("/import/batches/{batch_id}/revoke")
def revoke_excel_import_batch(
    batch_id: int,
    payload: Optional[ExcelImportBatchRevokeRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("leads", "delete"))
):
    """Permanently undo one Excel/CSV import batch.

    Only leads tagged with this batch id are removed. Re-inquiries, older
    imports and every other lead source are untouched. The revoke is blocked
    when a batch lead has since been converted, quoted, called, followed up or
    otherwise used by another CRM module, so real work is never destroyed.

    An administrator may explicitly set ``preserve_call_logs`` and ``confirm``
    in the request body when call logs are the *only* blocker. The call history
    is then detached from the deleted leads (``lead_id`` set to NULL) instead of
    being deleted, so recordings and call details remain available.
    """
    is_admin = current_user.role.upper() == "ADMIN"
    can_approve = is_admin or user_has_permission(
        current_user, "leads", "approve", db
    )
    if not can_approve:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Only an administrator or a user with lead approval permission "
                "can revoke an Excel import batch."
            ),
        )

    batch = (
        db.query(ExcelImportBatch)
        .filter(ExcelImportBatch.id == batch_id)
        .with_for_update()
        .first()
    )
    if not batch:
        raise HTTPException(status_code=404, detail="Excel import batch not found")

    batch_is_bd = (
        (batch.department_id or "").strip().upper()
        == DEPT_BUSINESS_DEVELOPMENT
    )
    if batch_is_bd and not (user_is_bd(current_user, db) or is_bd_special_admin(current_user, db)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: this batch belongs to Business Development.",
        )
    if not batch_is_bd and user_is_bd(current_user, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: BD users cannot revoke non-BD import batches.",
        )

    batch_status = (batch.status or "ACTIVE").upper()
    if batch_status == "REVOKED":
        raise HTTPException(
            status_code=400,
            detail="This Excel import batch has already been revoked.",
        )

    lead_ids = [
        row[0]
        for row in (
            db.query(Lead.id)
            .filter(Lead.import_batch_id == batch.id)
            .order_by(Lead.id.asc())
            .all()
        )
    ]
    if not lead_ids:
        raise HTTPException(
            status_code=400,
            detail=(
                "No leads from this import batch remain, so there is nothing "
                "to revoke."
            ),
        )

    worked_lead_count = (
        db.query(Lead)
        .filter(
            Lead.import_batch_id == batch.id,
            or_(
                Lead.is_reinquiry.is_(True),
                Lead.reinquiry_count > 0,
                Lead.total_enquiries > 1,
                Lead.support_employee_id.isnot(None),
                Lead.trial_support_employee_id.isnot(None),
            ),
        )
        .count()
    )
    if worked_lead_count:
        raise HTTPException(
            status_code=400,
            detail=(
                f"{worked_lead_count} lead(s) in this batch have since been "
                "worked on (re-inquiry, trial or Support ownership). The batch "
                "cannot be revoked without deleting that later work."
            ),
        )

    blockers = _lead_fk_blockers(
        db,
        lead_ids,
        IMPORT_REVOKE_ALLOWED_CHILD_TABLES,
    )
    detached_call_logs = 0
    if blockers:
        preserve_call_logs = bool(
            payload
            and payload.preserve_call_logs
            and payload.confirm
            and is_admin
        )
        only_call_log_blockers = all(
            blocker.startswith("call_logs.lead_id ")
            for blocker in blockers
        )
        if not (preserve_call_logs and only_call_log_blockers):
            detail = (
                "This import batch cannot be revoked because its leads are "
                "used by other CRM records: "
                + ", ".join(blockers)
                + ". Remove or reassign those records first."
            )
            if only_call_log_blockers:
                detail += (
                    " An administrator can send "
                    '{"preserve_call_logs": true, "confirm": true} to keep '
                    "the call history and detach it before deleting the "
                    "leads."
                )
            raise HTTPException(status_code=400, detail=detail)

        # Keep the call history and recordings: detach them from the leads
        # that are about to be deleted. The update is part of the same
        # transaction, so any later failure rolls it back too.
        detached_call_logs = (
            db.query(CallLog)
            .filter(CallLog.lead_id.in_(lead_ids))
            .update({CallLog.lead_id: None}, synchronize_session=False)
        )
        remaining_blockers = _lead_fk_blockers(
            db,
            lead_ids,
            IMPORT_REVOKE_ALLOWED_CHILD_TABLES,
        )
        if remaining_blockers:
            db.rollback()
            raise HTTPException(
                status_code=400,
                detail=(
                    "This import batch still has leads used by other CRM "
                    "records: "
                    + ", ".join(remaining_blockers)
                    + ". Nothing was deleted."
                ),
            )

    batch_filename = batch.filename
    batch_uploaded_by = batch.uploaded_by_username

    try:
        # Keep every assigned serial in the sequence even though the lead rows
        # are removed. The rows become unassigned and are never reused.
        detach_lead_numbers(db, lead_ids)

        deleted_activities = (
            db.query(LeadActivity)
            .filter(LeadActivity.lead_id.in_(lead_ids))
            .delete(synchronize_session=False)
        )
        deleted_enquiries = (
            db.query(LeadEnquiry)
            .filter(LeadEnquiry.lead_id.in_(lead_ids))
            .delete(synchronize_session=False)
        )
        deleted_assignments = (
            db.query(LeadAssignment)
            .filter(LeadAssignment.lead_id.in_(lead_ids))
            .delete(synchronize_session=False)
        )
        deleted_leads = (
            db.query(Lead)
            .filter(
                Lead.id.in_(lead_ids),
                Lead.import_batch_id == batch.id,
            )
            .delete(synchronize_session=False)
        )

        if deleted_leads != len(lead_ids):
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "The import batch changed while it was being revoked. "
                    "Nothing was deleted; refresh the history and try again."
                ),
            )

        batch.status = "REVOKED"
        batch.revoked_at = get_ist_now()
        batch.revoked_by_id = current_user.id
        batch.revoked_by_username = current_user.username
        batch.revoked_lead_count = deleted_leads
        batch.revoked_activity_count = deleted_activities
        batch.revoked_enquiry_count = deleted_enquiries
        batch.revoked_assignment_count = deleted_assignments

        db.commit()
    except IntegrityError as exc:
        db.rollback()
        logger.exception(
            "Excel import revoke failed for batch %s", batch_id
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Revoke failed because one or more batch leads are still "
                "referenced by another CRM record. Nothing was deleted."
            ),
        ) from exc

    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="IMPORT_EXCEL_REVOKED",
        entity_type="EXCEL_IMPORT_BATCH",
        entity_id=str(batch.id),
        details=(
            f"Revoked Excel import batch #{batch.id} '{batch_filename}' "
            f"(uploaded by {batch_uploaded_by or 'unknown'}): deleted "
            f"{deleted_leads} leads, {deleted_activities} lead activities, "
            f"{deleted_enquiries} enquiries and {deleted_assignments} "
            "assignments. Re-inquiries and all other lead sources were "
            "preserved."
            + (
                f" Detached {detached_call_logs} call log(s) from the deleted "
                "leads; their call history and recordings were preserved."
                if detached_call_logs
                else ""
            )
        ),
    )

    return {
        "status": "revoked",
        "batch_id": batch.id,
        "filename": batch_filename,
        "deleted_leads": deleted_leads,
        "deleted_activities": deleted_activities,
        "deleted_enquiries": deleted_enquiries,
        "deleted_assignments": deleted_assignments,
        "detached_call_logs": detached_call_logs,
        "message": (
            f"Excel import '{batch_filename}' was revoked. "
            f"{deleted_leads} lead(s) deleted; other sources are unchanged."
            + (
                f" {detached_call_logs} call log(s) were kept and detached "
                "from the deleted leads."
                if detached_call_logs
                else ""
            )
        ),
    }


@router.post("", response_model=LeadOut, status_code=status.HTTP_201_CREATED)
@router.post("/", response_model=LeadOut, status_code=status.HTTP_201_CREATED)
def create_lead(
    lead_in: LeadCreate,
    bd: Optional[bool] = Query(False, description="Create this lead in the Business Development department"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("leads", "create"))
):
    current_emp = get_employee_for_user(current_user, db)
    creator_emp_id = current_emp.id if current_emp else None
    creator_name = current_emp.name if current_emp else current_user.username

    bd = _query_bool(bd)
    is_bd_creator = user_is_bd(current_user, db)
    is_special_admin = is_bd_special_admin(current_user, db)
    create_as_bd = is_bd_creator or (bool(bd) and is_special_admin)
    if bool(bd) and not create_as_bd:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: you cannot create Business Development leads.",
        )

    lead_data = lead_in.dict()
    # Department ownership is always decided by the backend. A client-supplied
    # value can never move a lead into or out of BD.
    lead_data.pop("department_id", None)
    lead_data["department_id"] = (
        DEPT_BUSINESS_DEVELOPMENT if create_as_bd else None
    )
    trial_start = lead_data.get("trial_start_date")
    trial_end = lead_data.get("trial_end_date")
    if trial_start and trial_end and trial_end < trial_start:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Trial End Date cannot be before Trial Start Date.",
        )
    # Users without assign permission can only assign to themselves on creation
    has_assign_permission = user_has_permission(current_user, "leads", "assign", db)
    target_id = lead_data.get("assigned_to")
    if create_as_bd:
        bd_scope_ids = set(get_bd_scope_employee_ids(current_user, db))
        if not has_assign_permission:
            lead_data["assigned_to"] = creator_emp_id
        elif target_id:
            target_emp = db.query(Employee).filter(Employee.id == target_id).first()
            if not target_emp:
                raise HTTPException(status_code=404, detail="Target employee not found")
            if target_emp.id not in bd_scope_ids:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        "A Business Development lead can only be assigned to a "
                        "BD employee in your scope."
                    ),
                )
        else:
            lead_data["assigned_to"] = creator_emp_id

        if not lead_data.get("assigned_to") or (
            lead_data["assigned_to"] not in bd_scope_ids
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Select an active Business Development employee for this "
                    "BD lead."
                ),
            )
    else:
        if not has_assign_permission:
            lead_data["assigned_to"] = creator_emp_id
        elif target_id:
            # The logged-in creator is always a valid default owner for the lead
            # they are creating. Any other manual Sales assignment follows the
            # same hierarchy rule as the assignment dropdown: Admin/Super Admin
            # may target any active Sales employee, while a Sales Manager may
            # only target an active Sales employee from their own team.
            target_emp = db.query(Employee).filter(Employee.id == target_id).first()
            if not target_emp:
                raise HTTPException(status_code=404, detail="Target employee not found")
            if employee_is_bd(target_emp):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="A normal Sales lead cannot be assigned to a BD employee.",
                )
            is_creator_self_assignment = (
                creator_emp_id is not None and target_emp.id == creator_emp_id
            )
            if not is_creator_self_assignment and not can_assign_sales_employee(
                current_user, target_emp, db
            ):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        "Manual Sales assignment allows only the logged-in "
                        "creator, an Admin/Super Admin, or an active Sales "
                        "employee in the Sales Manager's own team."
                    )
                )
        else:
            # No assignee was sent by the browser. A lead created through this
            # authenticated manual endpoint always belongs to its creator. This is
            # the server-side guarantee that a manual lead is never left in the
            # unassigned 1-hour timeout queue, even when the client omitted the
            # field or the auth profile had not finished loading.
            lead_data["assigned_to"] = creator_emp_id

        if not lead_data.get("assigned_to"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Your login is not linked to an employee record, so this lead "
                    "cannot be assigned. Please contact an administrator."
                )
            )

    lead, is_reinquiry, enq = ReInquiryService.register_enquiry(
        db=db,
        enquiry_data=lead_data,
        creator_emp_id=creator_emp_id,
        creator_name=creator_name,
        commit=True,
        department_id=lead_data.get("department_id"),
    )

    action_str = "RE_INQUIRY_CREATED" if is_reinquiry else "LEAD_CREATE"
    details_str = (
        f"Re-inquiry #{lead.reinquiry_count} registered for #{lead.id} ({lead.name}) via {lead.latest_source or lead.source} by {current_user.username}."
        if is_reinquiry else
        f"Lead #{lead.id} ({lead.name}) created by {current_user.username}."
    )
    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action=action_str,
        entity_type="LEAD",
        entity_id=lead.id,
        details=details_str
    )

    return build_lead_out(lead, current_user, db)


# =========================================================================
# SUPPORT TEAM ASSIGNED LEADS ENDPOINTS
# =========================================================================

@router.get("/support/assigned")
def get_support_assigned_leads(
    search: Optional[str] = Query(None),
    status: Optional[str] = Query(None, alias="status"),
    priority: Optional[str] = Query(None),
    source: Optional[str] = Query(None),
    assigned_agent_id: Optional[int] = Query(None),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Dedicated endpoint for Support Assigned Leads:
    - Support Executive: sees only support leads assigned to them.
    - Support Manager: sees support leads assigned to their authorized support team.
    - Admin: sees all company-wide support leads.
    - Sales users: Strictly 403 Forbidden.
    """
    norm_role = normalize_role(current_user.role)
    if norm_role in [ROLE_SALES_MANAGER, ROLE_SALES_LEAD, ROLE_SALES_EXECUTIVE]:
        raise HTTPException(
            status_code=403,
            detail="Access forbidden: Sales users cannot access Support Assigned Leads."
        )

    if norm_role not in [ROLE_ADMIN, ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE]:
        raise HTTPException(
            status_code=403,
            detail="Access forbidden: Only Support team and Admin can access Support Assigned Leads."
        )

    from models.workflow import SupportHandoff

    authorized_lead_ids = get_support_authorized_lead_ids(current_user, db)

    query = apply_lead_department_scope(db.query(Lead), current_user, db)

    if authorized_lead_ids is not None:
        if not authorized_lead_ids:
            return {"total": 0, "items": [], "page": 1, "limit": limit}
        query = query.filter(Lead.id.in_(authorized_lead_ids))
    else:
        # Admin: Show leads with SupportHandoff OR assigned to a Support department employee
        support_emp_ids = select(Employee.id).where(
            or_(
                Employee.department == 'SUPPORT',
                Employee.role.in_(['SUPPORT_EXECUTIVE', 'SUPPORT_MANAGER', 'SUPPORT']),
            )
        )
        handoff_lead_ids = select(SupportHandoff.lead_id).where(
            SupportHandoff.lead_id.is_not(None)
        )
        query = query.filter(
            or_(
                Lead.id.in_(handoff_lead_ids),
                Lead.support_employee_id.in_(support_emp_ids),
                Lead.assigned_to.in_(support_emp_ids),
                Lead.trial_support_employee_id.is_not(None),
            )
        )

    # Optional filter by assigned_agent_id (for Manager/Admin)
    if assigned_agent_id:
        latest_handoff_ids = (
            db.query(func.max(SupportHandoff.id).label("id"))
            .group_by(SupportHandoff.lead_id)
            .subquery()
        )
        latest_handoff_leads = (
            select(SupportHandoff.lead_id)
            .join(latest_handoff_ids, SupportHandoff.id == latest_handoff_ids.c.id)
            .where(SupportHandoff.assigned_agent_id == assigned_agent_id)
        )
        query = query.filter(
            or_(
                Lead.support_employee_id == assigned_agent_id,
                Lead.trial_support_employee_id == assigned_agent_id,
                Lead.id.in_(latest_handoff_leads),
                (
                    Lead.assigned_to == assigned_agent_id
                    ) & Lead.support_employee_id.is_(None),
            )
        )

    # Status filter applies to the independent Support status only. Sales
    # status (Lead.status) must never be used to filter the Support queue.
    if status and status.strip().upper() != "ALL":
        try:
            canonical_status = require_support_status(status)
        except InvalidSupportStatusError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        storage_values = support_status_storage_values(canonical_status)
        handoffs_with_st = select(SupportHandoff.lead_id).where(
            func.upper(SupportHandoff.onboarding_status).in_(storage_values)
        )
        query = query.filter(Lead.id.in_(handoffs_with_st))

    # Priority filter
    if priority and priority.upper() != "ALL":
        query = query.filter(Lead.priority.ilike(priority.strip()))

    # Source filter
    if source and source.upper() != "ALL":
        query = query.filter(Lead.source.ilike(f"%{source.strip()}%"))

    # Search filter
    if search and search.strip():
        term = f"%{search.strip()}%"
        handoff_matches = select(SupportHandoff.lead_id).where(
            or_(
                SupportHandoff.customer_name.ilike(term),
                SupportHandoff.company_name.ilike(term),
                SupportHandoff.product_service.ilike(term),
                SupportHandoff.customer_requirements.ilike(term),
                SupportHandoff.phone.ilike(term),
                SupportHandoff.email.ilike(term),
            )
        )
        query = query.filter(
            or_(
                Lead.name.ilike(term),
                Lead.first_name.ilike(term),
                Lead.last_name.ilike(term),
                Lead.phone.ilike(term),
                Lead.email.ilike(term),
                Lead.company.ilike(term),
                Lead.city.ilike(term),
                Lead.state.ilike(term),
                Lead.location.ilike(term),
                Lead.requirement_notes.ilike(term),
                Lead.id.in_(handoff_matches)
            )
        )

    total = query.count()
    leads = (
        query
        .options(selectinload(Lead.assigned_employee))
        # Stable tie-breaker so the display sequence cannot reorder between
        # pages when two support records share the same updated_at timestamp.
        .order_by(desc(Lead.updated_at), desc(Lead.id))
        .offset(skip)
        .limit(limit)
        .all()
    )

    lead_ids_list = [l.id for l in leads]

    # Permanent serial for every visible row, in one query.
    lead_numbers = get_lead_numbers(db, lead_ids_list)

    # Latest handoff per lead in one query (a lead can have re-inquiry handovers).
    handoffs_map = build_support_handoff_map(db, lead_ids_list)

    # POCs for the visible page in one query. Read-only projection; never
    # mutates the Sales-owned lead/customer contact fields.
    pocs_map = batch_customer_pocs(db, lead_ids_list)

    # Batch activity counts instead of lazy-loading every activity row per lead.
    activity_counts = {}
    if lead_ids_list:
        activity_counts = dict(
            db.query(LeadActivity.lead_id, func.count(LeadActivity.id))
            .filter(LeadActivity.lead_id.in_(lead_ids_list))
            .group_by(LeadActivity.lead_id)
            .all()
        )

    # Batch-resolve support managers for the visible page.
    exec_ids = set()
    for l in leads:
        # The Trial Support Manager is resolved even when an Executive has
        # already been allocated, so the trial manager attribution stays
        # visible in the queue.
        if getattr(l, "trial_support_employee_id", None):
            exec_ids.add(l.trial_support_employee_id)
        if getattr(l, "support_employee_id", None):
            exec_ids.add(l.support_employee_id)
            continue
        h = handoffs_map.get(l.id)
        if h and h.assigned_agent_id:
            exec_ids.add(h.assigned_agent_id)
        elif l.assigned_employee and (
            l.assigned_employee.department == 'SUPPORT'
            or 'SUPPORT' in (l.assigned_employee.role or '')
        ):
            exec_ids.add(l.assigned_to)

    execs_by_id = {}
    if exec_ids:
        execs_by_id = {
            emp.id: emp
            for emp in db.query(Employee).filter(Employee.id.in_(exec_ids)).all()
        }
    manager_ids = {
        emp.manager_id for emp in execs_by_id.values() if emp and emp.manager_id
    }
    managers_by_id = {}
    if manager_ids:
        managers_by_id = {
            emp.id: emp
            for emp in db.query(Employee).filter(Employee.id.in_(manager_ids)).all()
        }

    items = []
    for l in leads:
        h = handoffs_map.get(l.id)
        
        assigned_exec_id = None
        assigned_exec_name = None
        trial_assignee = (
            execs_by_id.get(l.trial_support_employee_id)
            if getattr(l, "trial_support_employee_id", None)
            else None
        )
        support_owner_id = getattr(l, "support_employee_id", None)
        if support_owner_id:
            assigned_exec_id = support_owner_id
            owner_emp = execs_by_id.get(support_owner_id)
            assigned_exec_name = owner_emp.name if owner_emp else None
        elif h and h.assigned_agent_id:
            assigned_exec_id = h.assigned_agent_id
            assigned_exec_name = h.assigned_agent_name
        elif trial_assignee:
            # A trial customer can be owned by a Support Manager. That person
            # is projected as the assigned manager below, never as a Support
            # Executive, so the queue never reports an executive who is not
            # actually assigned.
            if normalize_role(trial_assignee.role) != ROLE_SUPPORT_MANAGER:
                assigned_exec_id = l.trial_support_employee_id
                assigned_exec_name = trial_assignee.name
        elif l.assigned_employee and (l.assigned_employee.department == 'SUPPORT' or 'SUPPORT' in (l.assigned_employee.role or '')):
            assigned_exec_id = l.assigned_to
            assigned_exec_name = l.assigned_employee.name

        assigned_mgr_id = h.support_manager_id if h else None
        assigned_mgr_name = h.support_manager_name if h else None
        if (
            trial_assignee
            and normalize_role(trial_assignee.role) == ROLE_SUPPORT_MANAGER
            and (h is None or is_trial_status(l.status))
        ):
            assigned_mgr_id = trial_assignee.id
            assigned_mgr_name = trial_assignee.name
        elif not assigned_mgr_name and assigned_exec_id:
            exec_emp = l.assigned_employee or execs_by_id.get(assigned_exec_id)
            if exec_emp and exec_emp.manager_id:
                mgr = managers_by_id.get(exec_emp.manager_id)
                if mgr:
                    assigned_mgr_id = mgr.id
                    assigned_mgr_name = mgr.name

        assignment_date = None
        if l.assigned_at:
            assignment_date = l.assigned_at.isoformat()
        elif h and h.won_at:
            assignment_date = h.won_at.isoformat()
        elif h and h.created_at:
            assignment_date = h.created_at.isoformat()
        elif l.created_at:
            assignment_date = l.created_at.isoformat()

        contact_person = l.name or f"{l.first_name or ''} {l.last_name or ''}".strip() or (h.customer_name if h else "Unknown")
        company_name = l.company or (h.company_name if h else None)
        product_service = (h.product_service if h else None) or l.latest_source or "Support & Services"
        support_requirements = (h.customer_requirements if h else None) or (h.support_notes if h else None) or l.requirement_notes

        trial_end = getattr(l, "trial_end_date", None)
        trial_days_rem = (trial_end - get_ist_now().date()).days if trial_end else None
        is_expired = bool(
            is_trial_status(l.status)
            and trial_end
            and trial_end < get_ist_now().date()
        )
        lead_pocs = pocs_map.get(l.id, [])
        lead_primary_poc = primary_poc_from_list(lead_pocs)
        serialized_pocs = [serialize_poc(row) for row in lead_pocs]

        items.append({
            "id": l.id,
            "lead_id": l.id,
            # Permanent global serial. `id`/`lead_id` remain the unchanged
            # database identifiers. The compatibility alias mirrors the same
            # value for cached frontend bundles.
            "lead_number": lead_numbers.get(l.id),
            "display_number": lead_numbers.get(l.id),
            "support_handoff_id": h.id if h else None,
            "customer_id": h.customer_id if h else None,
            "sales_employee_name": h.sales_employee_name if h else None,
            "won_at": h.won_at.isoformat() if h and h.won_at else None,
            "name": l.name,
            "first_name": l.first_name,
            "last_name": l.last_name,
            "contact_person": contact_person,
            "company_name": company_name,
            "company": company_name,
            "phone": l.phone or (h.phone if h else ""),
            "email": l.email or (h.email if h else ""),
            "city": l.city,
            "state": l.state,
            "location": l.location or (f"{l.city or ''}, {l.state or ''}".strip(', ') if (l.city or l.state) else (h.address if (h and hasattr(h, 'address')) else None)),
            "source": l.source,
            # `status` is retained for existing clients and is always the
            # read-only Sales status. Support UIs must use `support_status`.
            "status": canonical_new_status(l.status),
            "sales_status": canonical_new_status(l.status),
            "support_status": h.support_status if h else "NEW",
            "onboarding_status": h.onboarding_status if h else "PENDING_ONBOARDING",
            "priority": l.priority or "MEDIUM",
            "product_service": product_service,
            "support_requirements": support_requirements,
            "requirement_notes": l.requirement_notes,
            "assigned_support_executive_id": assigned_exec_id,
            "assigned_support_executive_name": assigned_exec_name,
            "support_employee_id": support_owner_id,
            "support_employee_name": assigned_exec_name if support_owner_id else None,
            "assigned_support_manager_id": assigned_mgr_id,
            "assigned_support_manager_name": assigned_mgr_name,
            "assignment_date": assignment_date,
            "trial_start_date": l.trial_start_date.isoformat() if getattr(l, "trial_start_date", None) else None,
            "trial_end_date": l.trial_end_date.isoformat() if getattr(l, "trial_end_date", None) else None,
            "trial_days_remaining": trial_days_rem,
            "is_trial_expired": is_expired,
            "trial_status": trial_status_for(l.status, trial_end),
            "trial_support_employee_id": getattr(l, "trial_support_employee_id", None),
            "trial_support_employee_role": (
                trial_assignee.role if trial_assignee else None
            ),
            "created_at": l.created_at.isoformat() if l.created_at else None,
            "last_updated": l.updated_at.isoformat() if l.updated_at else (l.created_at.isoformat() if l.created_at else None),
            "next_followup_date": l.followup_date.isoformat() if l.followup_date else None,
            "next_followup_time": l.followup_time,
            "pocs": serialized_pocs,
            "primary_poc": serialize_poc(lead_primary_poc),
            "poc_count": len(serialized_pocs),
            "notes": (h.support_notes if h else None) or l.requirement_notes,
            # The drawer lazy-loads the purchase projection from
            # /leads/{id}/purchase-details. Building it for every list row
            # issued up to five extra queries per handover.
            "purchase_details": None,
            "activities_count": int(activity_counts.get(l.id, 0))
        })

    return {
        "total": total,
        "items": items,
        "page": (skip // limit) + 1,
        "limit": limit
    }


# =========================================================================
# SUPPORT ASSIGNED LEADS EXPORT
# =========================================================================

SUPPORT_EXPORT_COLUMNS = [
    "Lead No.",
    "Customer Name",
    "Company",
    "Phone",
    "Email",
    "Primary POC",
    "Location",
    "Product / Service",
    "Support Requirements",
    "Assigned Agent",
    "Support Manager",
    "Sales Status",
    "Support Status",
    "Priority",
    "Next Follow-up Date",
    "Next Follow-up Time",
]

# Display labels mirror the Support queue. Legacy values are mapped to the
# canonical Support status before the label is resolved.
_SUPPORT_EXPORT_STATUS_LABELS = {
    "NEW": "New",
    "ONBOARDING": "Onboarding",
    "INSTALLATION_PENDING": "Onboarding Pending",
    "INSTALLATION_COMPLETED": "Onboarding Completed",
    "TRAINING": "Training",
    "ACTIVE": "Active",
    "ISSUE_RAISED": "Issue Raised",
    "RESOLVED": "Resolved",
}

_SUPPORT_EXPORT_LEGACY_STATUSES = {
    "PENDING_ONBOARDING": "NEW",
    "PENDING_CONTACT": "NEW",
    "CONTACTED": "ONBOARDING",
    "ONBOARDING_IN_PROGRESS": "ONBOARDING",
    "IN_PROGRESS": "ONBOARDING",
    "IN_TRAINING": "TRAINING",
    "LIVE": "ACTIVE",
    "COMPLETED": "RESOLVED",
    "COMPLETE": "RESOLVED",
    "DONE": "RESOLVED",
}

# Strings starting with these characters are interpreted as formulas by
# Excel/Sheets. Export cells are treated as customer-entered text, never code.
_EXPORT_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _support_export_status_label(value) -> str:
    key = re.sub(r"[\s-]+", "_", str(value or "NEW").strip().upper())
    key = _SUPPORT_EXPORT_LEGACY_STATUSES.get(key, key)
    return _SUPPORT_EXPORT_STATUS_LABELS.get(key, key.replace("_", " ").title())


def _support_export_agent_name(item: dict) -> str:
    """Plain-text version of the queue's Assigned Agent cell."""
    name = item.get("assigned_support_executive_name")
    if name:
        return name
    if item.get("trial_status") and not item.get("support_handoff_id"):
        manager = item.get("assigned_support_manager_name")
        return f"Support Manager: {manager}" if manager else "Pending assignment"
    return "Unassigned Agent"


def _support_export_date(value) -> str:
    """Render an ISO date as DD/MM/YYYY (the date format used in the UI)."""
    if not value:
        return ""
    parts = str(value).split("T")[0].split("-")
    if len(parts) == 3:
        return f"{parts[2]}/{parts[1]}/{parts[0]}"
    return str(value)


def _export_cell(value):
    if value is None:
        return ""
    if isinstance(value, str) and value.startswith(_EXPORT_FORMULA_PREFIXES):
        return f"'{value}"
    return value


def _build_support_export_rows(items: List[dict]) -> List[list]:
    rows = []
    for item in items:
        primary_poc = item.get("primary_poc") or {}
        poc_label = " - ".join(
            part for part in (primary_poc.get("name"), primary_poc.get("mobile")) if part
        )
        sales_status = str(
            item.get("sales_status") or item.get("status") or ""
        ).replace("_", " ")
        row = [
            item.get("lead_number")
            if item.get("lead_number") is not None
            else item.get("id"),
            item.get("contact_person") or item.get("name") or "",
            item.get("company_name") or item.get("company") or "",
            item.get("phone") or "",
            item.get("email") or "",
            poc_label,
            item.get("location") or "",
            item.get("product_service") or "",
            item.get("support_requirements") or "",
            _support_export_agent_name(item),
            item.get("assigned_support_manager_name") or "",
            sales_status,
            _support_export_status_label(item.get("support_status")),
            item.get("priority") or "MEDIUM",
            _support_export_date(item.get("next_followup_date")),
            item.get("next_followup_time") or "",
        ]
        rows.append([_export_cell(value) for value in row])
    return rows


@router.get("/support/assigned/export")
def export_support_assigned_leads(
    format: str = Query("xlsx", description="Export format: xlsx or csv"),
    search: Optional[str] = Query(None),
    status: Optional[str] = Query(None, alias="status"),
    priority: Optional[str] = Query(None),
    source: Optional[str] = Query(None),
    assigned_agent_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Export every Support Assigned Lead matching the current filters.

    The export reuses the Support queue endpoint page by page, so the file
    always obeys the exact same role scope and filters as the on-screen list
    (Support Executive -> own leads, Support Manager -> team, Admin -> all).
    """
    export_format = (format or "xlsx").strip().lower()
    if export_format not in ("xlsx", "csv"):
        raise HTTPException(
            status_code=400,
            detail="Unsupported export format. Use 'xlsx' or 'csv'.",
        )

    export_items: List[dict] = []
    page_size = 200
    offset = 0
    while True:
        page = get_support_assigned_leads(
            search=search,
            status=status,
            priority=priority,
            source=source,
            assigned_agent_id=assigned_agent_id,
            skip=offset,
            limit=page_size,
            db=db,
            current_user=current_user,
        )
        page_items = page.get("items") or []
        export_items.extend(page_items)
        offset += len(page_items)
        if (
            not page_items
            or len(page_items) < page_size
            or offset >= (page.get("total") or 0)
        ):
            break

    rows = _build_support_export_rows(export_items)
    today_str = get_ist_now().strftime("%Y-%m-%d")

    if export_format == "csv":
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(SUPPORT_EXPORT_COLUMNS)
        writer.writerows(rows)
        # utf-8-sig keeps Indian names/addresses readable when the CSV is
        # opened directly in Excel on Windows.
        payload = output.getvalue().encode("utf-8-sig")
        return Response(
            content=payload,
            media_type="text/csv",
            headers={
                "Content-Disposition": (
                    "attachment; filename="
                    f"WACRM_Support_Assigned_Leads_{today_str}.csv"
                )
            },
        )

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Support Assigned Leads"
    ws.views.sheetView[0].showGridLines = True

    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill(
        start_color="1E3A8A", end_color="1E3A8A", fill_type="solid"
    )
    align_center = Alignment(horizontal="center", vertical="center")
    align_left = Alignment(horizontal="left", vertical="center")
    thin_border = Border(
        left=Side(style="thin", color="E2E8F0"),
        right=Side(style="thin", color="E2E8F0"),
        top=Side(style="thin", color="E2E8F0"),
        bottom=Side(style="thin", color="E2E8F0"),
    )

    ws.append(SUPPORT_EXPORT_COLUMNS)
    for col_idx in range(1, len(SUPPORT_EXPORT_COLUMNS) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = align_center

    for row_idx, row_data in enumerate(rows, start=2):
        ws.append(row_data)
        fill = PatternFill(
            start_color="F8FAFC" if row_idx % 2 == 0 else "FFFFFF",
            fill_type="solid",
        )
        for col_idx in range(1, len(row_data) + 1):
            cell = ws.cell(row=row_idx, column=col_idx)
            cell.fill = fill
            cell.border = thin_border
            cell.alignment = align_left

    for col in ws.columns:
        max_len = 0
        col_letter = get_column_letter(col[0].column)
        for cell in col:
            value_len = len(str(cell.value or ""))
            if value_len > max_len:
                max_len = value_len
        ws.column_dimensions[col_letter].width = min(max(max_len + 3, 12), 45)

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = (
        f"A1:{get_column_letter(len(SUPPORT_EXPORT_COLUMNS))}"
        f"{max(len(rows) + 1, 1)}"
    )

    stream = io.BytesIO()
    wb.save(stream)
    stream.seek(0)

    return StreamingResponse(
        stream,
        media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
        headers={
            "Content-Disposition": (
                "attachment; filename="
                f"WACRM_Support_Assigned_Leads_{today_str}.xlsx"
            )
        },
    )


@router.get("/{lead_id}/purchase-details")
def get_lead_purchase_details(
    lead_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Read-only customer purchase details for the Support handover.

    Only Admin and Support roles may call this endpoint. Sales roles are
    rejected even when they can otherwise view the lead, so the Support
    purchase view cannot become an API-level leak. The projection reuses the
    immutable handover snapshot and never creates or re-prices records.
    """
    norm_role = normalize_role(current_user.role)
    if norm_role in [ROLE_SALES_MANAGER, ROLE_SALES_LEAD, ROLE_SALES_EXECUTIVE]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Sales users cannot access Support purchase details."
        )
    if norm_role != ROLE_ADMIN and not _is_support_actor(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Only Support team and Admin can access purchase details."
        )

    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    ensure_lead_department_access(lead, current_user, db)

    if norm_role != ROLE_ADMIN and not is_support_lead_authorized(lead, current_user, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: This customer is not assigned to your Support team."
        )

    from models.workflow import SupportHandoff

    handoff = (
        db.query(SupportHandoff)
        .filter(SupportHandoff.lead_id == lead.id)
        .order_by(desc(SupportHandoff.created_at))
        .first()
    )
    if not handoff:
        raise HTTPException(
            status_code=404,
            detail="No Sales handover exists for this lead yet."
        )

    details = build_support_purchase_details(db, handoff)
    if not details:
        raise HTTPException(status_code=404, detail="Purchase details are not available.")
    return details


@router.get("/support/team-members")
def get_support_team_members(
    role: str = "executive",
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Returns the assignable Support team members.

    ``role=executive`` (the default) keeps the historical behaviour: only
    active Support Executives are listed, so the Support queue and its
    dropdown cannot hand a customer to the wrong department.

    ``role=manager`` lists active Support Managers for the Sales page's
    explicit post-conversion Support Assignment modal. Admin can target any
    active Support Manager; a Support Manager may only target themselves,
    which is the only manager inside their own managed-team scope.

    Support Managers, Admins, Sales employees and inactive users are never
    returned by the default executive listing.
    """
    norm_role = normalize_role(current_user.role)
    if norm_role not in [ROLE_ADMIN, ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Only Support team and Admin can view Support team members."
        )

    target_role = (role or "executive").strip().lower()
    if target_role not in ("executive", "manager"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="role must be either 'executive' or 'manager'.",
        )
    if target_role == "manager" and norm_role == ROLE_SUPPORT_EXECUTIVE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Only Support Managers and Admin can view assignable Support Managers."
        )

    current_emp = get_employee_for_user(current_user, db)

    if target_role == "manager":
        support_managers = db.query(Employee).filter(
            Employee.department == "SUPPORT",
            Employee.status == "ACTIVE",
            Employee.role.in_(sorted(SUPPORT_MANAGER_ROLES)),
        )
        if norm_role == ROLE_SUPPORT_MANAGER:
            # A Support Manager's assignment scope is their own managed team,
            # so the only Support Manager they may hand a client to is
            # themselves.
            support_managers = support_managers.filter(
                Employee.id == (current_emp.id if current_emp else -1)
            )
        support_managers = support_managers.order_by(Employee.name.asc()).all()

        return [
            {
                "id": e.id,
                "name": e.name,
                "role": e.role,
                "department": e.department,
                "manager_id": e.manager_id,
                "manager_name": None,
                "status": e.status
            }
            for e in support_managers
            if is_active_support_manager(e, db)
        ]

    team_ids = None
    if norm_role == ROLE_SUPPORT_MANAGER:
        team_ids = set(get_team_employee_ids_from_user(current_user, db))
        if current_emp:
            team_ids.add(current_emp.id)
    elif norm_role == ROLE_SUPPORT_EXECUTIVE and current_emp:
        if current_emp.manager_id:
            team_ids = set(get_team_employee_ids(current_emp.manager_id, db))
        else:
            team_ids = {current_emp.id}

    support_emps = db.query(Employee).filter(
        Employee.department == "SUPPORT",
        Employee.status == "ACTIVE",
        Employee.role.in_(["SUPPORT_EXECUTIVE", "SUPPORT"])
    )
    if team_ids is not None:
        support_emps = support_emps.filter(Employee.id.in_(team_ids))
    support_emps = support_emps.order_by(Employee.name.asc()).all()

    manager_ids = {e.manager_id for e in support_emps if e.manager_id}
    managers_by_id = {}
    if manager_ids:
        managers_by_id = {
            manager.id: manager
            for manager in db.query(Employee).filter(Employee.id.in_(manager_ids)).all()
        }

    return [
        {
            "id": e.id,
            "name": e.name,
            "role": e.role,
            "department": e.department,
            "manager_id": e.manager_id,
            "manager_name": (
                managers_by_id[e.manager_id].name
                if e.manager_id in managers_by_id else None
            ),
            "status": e.status
        }
        for e in support_emps
        if is_active_support_executive(e, db)
    ]


@router.get("/sales-managers")
def get_sales_managers(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Returns the assignable Sales employees for the manual assignment dropdown.

    A Sales Manager sees only the active Sales employees reporting under them in
    the database hierarchy. Admin/Super Admin keep company-wide access. The
    historical route name is retained for frontend/API compatibility.
    """
    return [
        {
            "id": emp.id,
            "name": emp.name,
            "role": emp.role,
            "department": emp.department,
            "manager_id": emp.manager_id,
            "status": emp.status
        }
        for emp in get_assignable_sales_employees(current_user, db)
    ]


@router.get("/assignees")
def get_lead_assignees(
    bd_only: Optional[bool] = Query(False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Return active employees available for lead assignment.

    Normal Sales assignment returns the same hierarchy-scoped Sales list as the
    single-lead dropdown: a Sales Manager gets their own active team, while
    Admin/Super Admin get every active Sales employee. The BD section
    (``bd_only=true``) returns only BD employees in the authenticated user's BD
    scope, so a BD lead can never be assigned to a Sales/Support employee.
    """
    bd_only = _query_bool(bd_only)
    wants_bd = bd_only or user_is_bd(current_user, db)
    if bd_only and not (
        user_is_bd(current_user, db) or is_bd_special_admin(current_user, db)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: Business Development access is required.",
        )

    if wants_bd:
        scope_ids = get_bd_scope_employee_ids(current_user, db)
        if not scope_ids:
            return []
        employees = (
            db.query(Employee)
            .filter(
                Employee.id.in_(scope_ids),
                Employee.status == "ACTIVE",
            )
            .order_by(Employee.name.asc())
            .all()
        )
        return [
            {
                "id": emp.id,
                "name": emp.name,
                "role": emp.role,
                "department": emp.department,
                "manager_id": emp.manager_id,
                "status": emp.status,
            }
            for emp in employees
        ]

    return [
        {
            "id": emp.id,
            "name": emp.name,
            "role": emp.role,
            "department": emp.department,
            "manager_id": emp.manager_id,
            "status": emp.status
        }
        for emp in get_assignable_sales_employees(current_user, db)
    ]


# =========================================================================
# DAILY LEAD ASSIGNMENTS (day-by-day assignment view)
# =========================================================================

IST_OFFSET = timedelta(hours=5, minutes=30)
IST_TIMEZONE = timezone(IST_OFFSET, name="IST")
DAILY_ASSIGNMENT_MAX_DAYS = 92
DAILY_ASSIGNMENT_MAX_ROWS = 3000

# These LeadAssignment flows store ``assigned_at`` as IST-naive.
_IST_STORED_ASSIGNMENT_METHODS = {
    "EXCEL_IMPORT",
    "OUTBOUND_CALL",
    "CALL_DISPOSITION",
    "MANUAL_SUPPORT",
    "TRIAL_SUPPORT_EXECUTIVE",
}
# Support-only assignment events are hidden from the daily Sales assignment
# view unless Support assignments are explicitly requested.
_SUPPORT_ASSIGNMENT_METHODS = {
    "MANUAL_SUPPORT",
    "TRIAL_SUPPORT",
    "TRIAL_SUPPORT_EXECUTIVE",
}
# The trial Support Manager link is written with ``datetime.utcnow``.
_UTC_STORED_ASSIGNMENT_METHODS = {"TRIAL_SUPPORT"}


def _clean_optional_text(value):
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned or None
    return None


def _clean_optional_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def _parse_daily_assignment_date(value, field_label):
    try:
        return datetime.strptime(str(value).strip(), "%Y-%m-%d").date()
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {field_label}. Expected YYYY-MM-DD.",
        )


def _normalize_assignment_ist(assigned_at, method, lead_created_at=None):
    """Return the assignment timestamp as an IST-naive datetime.

    The CRM has two historical storage conventions for ``assigned_at``:
    creation-time, import and telephony rows are IST-naive, while manual and
    automatic assignment events use ``datetime.utcnow``. Normalising here keeps
    day grouping correct around midnight IST.
    """
    if assigned_at is None:
        return None
    method_upper = (method or "").strip().upper()
    if method_upper in ("ASSIGNED", ""):
        # Snapshot fallback sourced from Lead.assigned_at (legacy IST-naive).
        return assigned_at
    if method_upper in _IST_STORED_ASSIGNMENT_METHODS:
        return assigned_at
    if method_upper in _UTC_STORED_ASSIGNMENT_METHODS:
        return assigned_at + IST_OFFSET
    # MANUAL / AUTOMATIC / other event methods. An assignment recorded in the
    # same transaction as lead creation follows the IST-naive Lead.created_at
    # clock; later assignment events (assign endpoints, auto-assignment) use UTC.
    if lead_created_at is not None:
        try:
            if abs((assigned_at - lead_created_at).total_seconds()) <= 120:
                return assigned_at
        except Exception:
            pass
    return assigned_at + IST_OFFSET


def _daily_assignment_method_expression():
    return func.upper(func.coalesce(LeadAssignment.assignment_method, "MANUAL"))


def _apply_daily_assignment_search_filter(query, search_text):
    clean = (search_text or "").strip()
    if not clean:
        return query
    search_fmt = f"%{clean}%"
    conditions = [
        Lead.name.ilike(search_fmt),
        Lead.first_name.ilike(search_fmt),
        Lead.last_name.ilike(search_fmt),
        Lead.phone.ilike(search_fmt),
        Lead.whatsapp_number.ilike(search_fmt),
        Lead.email.ilike(search_fmt),
        Lead.company.ilike(search_fmt),
    ]
    digits_only = "".join(ch for ch in clean if ch.isdigit())
    if len(digits_only) >= 4:
        phone_fmt = f"%{digits_only[-10:]}%"
        conditions.append(sql_strip_phone(Lead.phone).ilike(phone_fmt))
        conditions.append(sql_strip_phone(Lead.whatsapp_number).ilike(phone_fmt))
    return query.filter(or_(*conditions))


def _apply_daily_assignment_source_filter(query, source_value):
    source_clean = (source_value or "").strip()
    if not source_clean or source_clean.upper() == "ALL":
        return query
    src_upper = source_clean.upper()
    if src_upper in ["META", "META ADS", "META_ADS"]:
        return query.filter(or_(Lead.source == "META", Lead.source == "Meta Ads", Lead.source == "Meta"))
    if src_upper in ["WEBSITE", "WEB"]:
        return query.filter(or_(Lead.source == "WEBSITE", Lead.source == "Website"))
    if src_upper in ["MANUAL"]:
        return query.filter(or_(Lead.source == "MANUAL", Lead.source == "Manual"))
    if src_upper in ["EXCEL", "IMPORT"]:
        return query.filter(or_(Lead.source == "EXCEL", Lead.source == "Excel"))
    if src_upper in ["CHANNEL_PARTNER", "CHANNEL PARTNER", "CHANNELPARTNER", "CHANNEL-PARTNER"]:
        return query.filter(or_(
            Lead.source == "CHANNEL_PARTNER",
            Lead.source == "Channel Partner",
            Lead.source == "ChannelPartner",
        ))
    return query.filter(Lead.source.ilike(source_clean))


def _apply_daily_assignment_scope(
    query, current_user, db, bd_only, assignee_column, assigned_to_filter
):
    """Apply the same lead visibility rules as the All Leads list.

    ``assignee_column`` is either ``LeadAssignment.assigned_to`` (assignment
    events) or ``Lead.assigned_to`` (legacy snapshot fallback).
    """
    norm_role = normalize_role(current_user.role)
    if norm_role in [ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Support team cannot access Sales lead assignments.",
        )
    if not user_has_permission(current_user, "leads", "view", db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: You do not have permission to view leads.",
        )

    query = apply_lead_department_scope(query, current_user, db, bd_only=bool(bd_only))
    allowed_ids = None

    sales_role = resolve_sales_hierarchy_role(current_user, db=db)
    if sales_role is not None:
        allowed_ids = set(get_sales_hierarchy_team_employee_ids(current_user, db) or [])
        if not allowed_ids:
            return query.filter(false())
    else:
        scope = get_user_view_scope(current_user, "leads", db)
        if scope == "none":
            return query.filter(false())
        if scope == "own":
            current_emp = get_employee_for_user(current_user, db)
            if not current_emp:
                return query.filter(false())
            allowed_ids = {current_emp.id}
        elif scope == "team":
            allowed_ids = set(get_team_employee_ids_from_user(current_user, db) or [])
            if not allowed_ids:
                return query.filter(false())

    if allowed_ids is not None:
        query = query.filter(assignee_column.in_(allowed_ids))
    if assigned_to_filter is not None:
        if allowed_ids is not None and assigned_to_filter not in allowed_ids:
            return query.filter(false())
        query = query.filter(assignee_column == assigned_to_filter)
    return query


@router.get("/assignments/daily")
def get_daily_lead_assignments(
    date_filter: Optional[str] = Query(None, description="Exact IST date (YYYY-MM-DD)"),
    start_date: Optional[str] = Query(None, description="Range start date (YYYY-MM-DD, IST)"),
    end_date: Optional[str] = Query(None, description="Range end date (YYYY-MM-DD, IST)"),
    assigned_to: Optional[int] = Query(None, description="Filter by assigned employee ID"),
    assigned_by: Optional[int] = Query(None, description="Filter by assigner employee ID"),
    source: Optional[str] = Query(None, description="Filter by lead source"),
    search: Optional[str] = Query(None, description="Search lead name, phone, email or company"),
    method: Optional[str] = Query(None, description="Filter by assignment method"),
    include_support: Optional[bool] = Query(False, description="Include Support assignment events"),
    bd_only: Optional[bool] = Query(False, description="Restrict to Business Development leads"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Day-by-day lead assignment view.

    Returns lead assignment events (manual, bulk, auto, import, telephony and
    legacy leads without a history row) grouped by IST calendar day, together
    with daily totals and per-employee summaries. All results respect the same
    role/department scoping as the All Leads list.
    """
    date_filter = _clean_optional_text(date_filter)
    start_date = _clean_optional_text(start_date)
    end_date = _clean_optional_text(end_date)
    source = _clean_optional_text(source)
    search = _clean_optional_text(search)
    method = _clean_optional_text(method)
    assigned_to = _clean_optional_int(assigned_to)
    assigned_by = _clean_optional_int(assigned_by)
    include_support = _query_bool(include_support)
    bd_only = _query_bool(bd_only)

    today_ist = get_ist_now().date()
    if date_filter:
        exact_date = _parse_daily_assignment_date(date_filter, "date")
        range_start = exact_date
        range_end = exact_date
    else:
        parsed_start = (
            _parse_daily_assignment_date(start_date, "start_date")
            if start_date else None
        )
        parsed_end = (
            _parse_daily_assignment_date(end_date, "end_date")
            if end_date else None
        )
        if parsed_end is not None:
            range_end = parsed_end
        elif parsed_start is not None and parsed_start > today_ist:
            range_end = parsed_start
        else:
            range_end = today_ist
        range_start = (
            parsed_start
            if parsed_start is not None
            else range_end - timedelta(days=6)
        )

    if range_start > range_end:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="start_date cannot be after end_date.",
        )
    range_days = (range_end - range_start).days + 1
    if range_days > DAILY_ASSIGNMENT_MAX_DAYS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Date range cannot exceed {DAILY_ASSIGNMENT_MAX_DAYS} days. "
                "Please narrow the date range."
            ),
        )

    range_start_dt = datetime.combine(range_start, time.min)
    range_end_dt = datetime.combine(range_end, time.max)
    # Event timestamps may be stored up to IST_OFFSET behind IST.
    stored_window_start = range_start_dt - IST_OFFSET

    method_filter = method.upper() if method else None
    if method_filter in ("ALL", "ANY"):
        method_filter = None
    events_allowed = method_filter != "ASSIGNED"
    fallback_allowed = method_filter is None or method_filter == "ASSIGNED"

    assignee_alias = aliased(Employee)
    assigner_alias = aliased(Employee)

    event_rows = []
    if events_allowed:
        event_query = (
            db.query(
                LeadAssignment.id.label("assignment_id"),
                LeadAssignment.lead_id.label("lead_id"),
                LeadAssignment.assigned_to.label("assigned_to"),
                LeadAssignment.assigned_by.label("assigned_by"),
                LeadAssignment.assigned_at.label("assigned_at"),
                LeadAssignment.assignment_method.label("assignment_method"),
                LeadAssignment.notes.label("notes"),
                Lead.name.label("lead_name"),
                Lead.first_name.label("first_name"),
                Lead.last_name.label("last_name"),
                Lead.phone.label("phone"),
                Lead.email.label("email"),
                Lead.company.label("company"),
                Lead.source.label("lead_source"),
                Lead.status.label("lead_status"),
                Lead.created_at.label("lead_created_at"),
                assignee_alias.name.label("assigned_to_name"),
                assigner_alias.name.label("assigned_by_name"),
            )
            .join(Lead, Lead.id == LeadAssignment.lead_id)
            .outerjoin(assignee_alias, assignee_alias.id == LeadAssignment.assigned_to)
            .outerjoin(assigner_alias, assigner_alias.id == LeadAssignment.assigned_by)
        )
        event_query = _apply_daily_assignment_scope(
            event_query, current_user, db, bd_only,
            LeadAssignment.assigned_to, assigned_to,
        )
        if assigned_by is not None:
            event_query = event_query.filter(LeadAssignment.assigned_by == assigned_by)
        if search:
            event_query = _apply_daily_assignment_search_filter(event_query, search)
        if source:
            event_query = _apply_daily_assignment_source_filter(event_query, source)
        if method_filter:
            event_query = event_query.filter(
                _daily_assignment_method_expression() == method_filter
            )
        elif not include_support:
            event_query = event_query.filter(
                ~_daily_assignment_method_expression().in_(
                    sorted(_SUPPORT_ASSIGNMENT_METHODS)
                )
            )
        event_query = event_query.filter(
            LeadAssignment.assigned_at.isnot(None),
            LeadAssignment.assigned_at >= stored_window_start,
            LeadAssignment.assigned_at <= range_end_dt,
        )
        event_rows = (
            event_query
            .order_by(desc(LeadAssignment.assigned_at), desc(LeadAssignment.id))
            .limit(DAILY_ASSIGNMENT_MAX_ROWS + 1)
            .all()
        )

    # Legacy/untracked snapshot fallback: leads whose current owner has no
    # LeadAssignment history row at all. This keeps older assigned leads
    # visible in the day-wise view without duplicating recorded events.
    fallback_rows = []
    if fallback_allowed:
        history_exists = (
            db.query(LeadAssignment.id)
            .filter(
                LeadAssignment.lead_id == Lead.id,
                LeadAssignment.assigned_to == Lead.assigned_to,
            )
            .exists()
        )
        fallback_query = (
            db.query(
                Lead.id.label("lead_id"),
                Lead.assigned_to.label("assigned_to"),
                Lead.assigned_by.label("assigned_by"),
                Lead.assigned_at.label("assigned_at"),
                Lead.name.label("lead_name"),
                Lead.first_name.label("first_name"),
                Lead.last_name.label("last_name"),
                Lead.phone.label("phone"),
                Lead.email.label("email"),
                Lead.company.label("company"),
                Lead.source.label("lead_source"),
                Lead.status.label("lead_status"),
                assignee_alias.name.label("assigned_to_name"),
                assigner_alias.name.label("assigned_by_name"),
            )
            .outerjoin(assignee_alias, assignee_alias.id == Lead.assigned_to)
            .outerjoin(assigner_alias, assigner_alias.id == Lead.assigned_by)
            .filter(
                Lead.assigned_at.isnot(None),
                Lead.assigned_to.isnot(None),
                Lead.assigned_at >= range_start_dt,
                Lead.assigned_at <= range_end_dt,
                ~history_exists,
            )
        )
        fallback_query = _apply_daily_assignment_scope(
            fallback_query, current_user, db, bd_only,
            Lead.assigned_to, assigned_to,
        )
        if assigned_by is not None:
            fallback_query = fallback_query.filter(Lead.assigned_by == assigned_by)
        if search:
            fallback_query = _apply_daily_assignment_search_filter(fallback_query, search)
        if source:
            fallback_query = _apply_daily_assignment_source_filter(fallback_query, source)
        fallback_rows = (
            fallback_query
            .order_by(desc(Lead.assigned_at), desc(Lead.id))
            .limit(DAILY_ASSIGNMENT_MAX_ROWS + 1)
            .all()
        )

    items = []

    def _display_lead_name(row, lead_id):
        composed = " ".join(
            part for part in (getattr(row, "first_name", None), getattr(row, "last_name", None)) if part
        ).strip()
        return (row.lead_name or composed or "").strip() or f"Lead #{lead_id}"

    def _assigned_by_name(row):
        if row.assigned_by is None:
            return "System (Automatic)"
        return row.assigned_by_name or f"Employee #{row.assigned_by}"

    for row in event_rows:
        method_value = (row.assignment_method or "MANUAL").strip().upper()
        ist_dt = _normalize_assignment_ist(
            row.assigned_at, method_value, row.lead_created_at
        )
        if ist_dt is None:
            continue
        if ist_dt.date() < range_start or ist_dt.date() > range_end:
            continue
        items.append({
            "id": f"a-{row.assignment_id}",
            "assignment_id": row.assignment_id,
            "lead_id": row.lead_id,
            "lead_number": None,
            "lead_name": _display_lead_name(row, row.lead_id),
            "phone": row.phone,
            "email": row.email,
            "company": row.company,
            "source": row.lead_source,
            "lead_status": row.lead_status,
            "assigned_to": row.assigned_to,
            "assigned_to_name": row.assigned_to_name or f"Employee #{row.assigned_to}",
            "assigned_by": row.assigned_by,
            "assigned_by_name": _assigned_by_name(row),
            "assigned_at": None,
            "assignment_method": method_value,
            "notes": row.notes,
            "_ist_dt": ist_dt,
        })

    for row in fallback_rows:
        ist_dt = row.assigned_at
        if ist_dt is None:
            continue
        if ist_dt.date() < range_start or ist_dt.date() > range_end:
            continue
        items.append({
            "id": f"l-{row.lead_id}",
            "assignment_id": None,
            "lead_id": row.lead_id,
            "lead_number": None,
            "lead_name": _display_lead_name(row, row.lead_id),
            "phone": row.phone,
            "email": row.email,
            "company": row.company,
            "source": row.lead_source,
            "lead_status": row.lead_status,
            "assigned_to": row.assigned_to,
            "assigned_to_name": row.assigned_to_name or f"Employee #{row.assigned_to}",
            "assigned_by": row.assigned_by,
            "assigned_by_name": _assigned_by_name(row),
            "assigned_at": None,
            "assignment_method": "ASSIGNED",
            "notes": None,
            "_ist_dt": ist_dt,
        })

    items.sort(
        key=lambda item: (
            item["_ist_dt"],
            item["assignment_id"] or 0,
            item["lead_id"],
        ),
        reverse=True,
    )
    truncated = len(items) > DAILY_ASSIGNMENT_MAX_ROWS
    if truncated:
        items = items[:DAILY_ASSIGNMENT_MAX_ROWS]

    lead_numbers = get_lead_numbers(db, {item["lead_id"] for item in items})

    days_map = {}
    employee_map = {}
    method_counts = {}
    unique_lead_ids = set()
    today_count = 0

    for item in items:
        ist_dt = item.pop("_ist_dt")
        item["lead_number"] = lead_numbers.get(item["lead_id"])
        item["assigned_at"] = ist_dt.replace(tzinfo=IST_TIMEZONE).isoformat()
        day_key = ist_dt.date().isoformat()
        item_date = ist_dt.date()

        day = days_map.get(day_key)
        if day is None:
            day = {
                "date": day_key,
                "weekday": item_date.strftime("%A"),
                "is_today": item_date == today_ist,
                "total": 0,
                "unique_leads": 0,
                "_lead_ids": set(),
                "_employee_counts": {},
                "assignments": [],
            }
            days_map[day_key] = day
        day["assignments"].append(item)
        day["total"] += 1
        day["_lead_ids"].add(item["lead_id"])
        day_emp = day["_employee_counts"].setdefault(
            item["assigned_to"],
            {
                "employee_id": item["assigned_to"],
                "name": item["assigned_to_name"],
                "count": 0,
            },
        )
        day_emp["count"] += 1

        emp = employee_map.setdefault(
            item["assigned_to"],
            {
                "employee_id": item["assigned_to"],
                "name": item["assigned_to_name"],
                "total": 0,
                "unique_leads": set(),
                "active_days": set(),
                "today_count": 0,
            },
        )
        emp["total"] += 1
        emp["unique_leads"].add(item["lead_id"])
        emp["active_days"].add(day_key)
        if item_date == today_ist:
            emp["today_count"] += 1
            today_count += 1

        method_counts[item["assignment_method"]] = (
            method_counts.get(item["assignment_method"], 0) + 1
        )
        unique_lead_ids.add(item["lead_id"])

    days = []
    for day_key in sorted(days_map.keys(), reverse=True):
        day = days_map.pop(day_key)
        day["unique_leads"] = len(day.pop("_lead_ids"))
        day_emp_counts = day.pop("_employee_counts")
        day["employee_counts"] = sorted(
            day_emp_counts.values(),
            key=lambda entry: (-entry["count"], entry["name"] or ""),
        )
        days.append(day)

    employee_summary = []
    for entry in employee_map.values():
        employee_summary.append({
            "employee_id": entry["employee_id"],
            "name": entry["name"],
            "total": entry["total"],
            "unique_leads": len(entry["unique_leads"]),
            "active_days": len(entry["active_days"]),
            "today_count": entry["today_count"],
        })
    employee_summary.sort(key=lambda entry: (-entry["total"], entry["name"] or ""))

    method_summary = [
        {"method": method_key, "count": count}
        for method_key, count in sorted(
            method_counts.items(), key=lambda pair: (-pair[1], pair[0])
        )
    ]

    counts_by_date = {day["date"]: day["total"] for day in days}
    daily_totals = []
    cursor = range_start
    while cursor <= range_end:
        cursor_key = cursor.isoformat()
        daily_totals.append({
            "date": cursor_key,
            "count": counts_by_date.get(cursor_key, 0),
            "is_today": cursor == today_ist,
        })
        cursor += timedelta(days=1)

    return {
        "start_date": range_start.isoformat(),
        "end_date": range_end.isoformat(),
        "today": today_ist.isoformat(),
        "days_in_range": range_days,
        "total_assignments": len(items),
        "total_leads": len(unique_lead_ids),
        "total_employees": len(employee_summary),
        "today_count": today_count,
        "truncated": truncated,
        "limit": DAILY_ASSIGNMENT_MAX_ROWS,
        "include_support": include_support,
        "days": days,
        "daily_totals": daily_totals,
        "employee_summary": employee_summary,
        "method_summary": method_summary,
    }


@router.get("/trial/support-options")
def get_trial_support_options(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Active Support Managers available for a trial customer.

    The Set Trial Period modal is used by Sales (the assigned Sales employee
    or an authorised Sales Manager) and by Admin, so this variant of the
    existing Support team-members lookup is reachable for those roles only.
    Employee ids, names and roles always come from the database - nothing is
    hardcoded - and eligibility is decided by the canonical Support Manager
    role + Support department mapping. Regular Support Executives are
    deliberately excluded: they belong to the post-conversion Support
    assignment workflow, which this endpoint does not touch.
    """
    norm_role = normalize_role(current_user.role)
    if norm_role not in [ROLE_ADMIN, ROLE_SALES_MANAGER, ROLE_SALES_LEAD, ROLE_SALES_EXECUTIVE]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Access forbidden: only the Sales team and Admin can fetch "
                "Support options for a trial customer."
            ),
        )

    support_managers = db.query(Employee).filter(
        Employee.department == "SUPPORT",
        Employee.status == "ACTIVE",
        Employee.role.in_(sorted(SUPPORT_MANAGER_ROLES)),
    ).order_by(Employee.name.asc()).all()

    return [
        {
            "id": e.id,
            "name": e.name,
            "role": e.role,
            "department": e.department,
            "manager_id": e.manager_id,
            "status": e.status
        }
        for e in support_managers
        if is_active_support_manager(e, db)
    ]


@router.put("/{lead_id}/support-assign")
def assign_support_lead(
    lead_id: int,
    payload: dict,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Assign or reassign a Support employee to a customer.

    A dedicated ``CONVERTED_TO_SUPPORT`` status or an existing Support handoff
    both qualify; some legitimate handovers keep the Sales status at WON.

    A regular Support Manager/Admin assignment to a **TRIAL** lead is also
    supported before any handoff exists. The deal stays TRIAL, the Sales owner
    is untouched, the Trial Support Manager attribution
    (``trial_support_employee_id``) is preserved and only an active Support
    Executive may be selected.

    * Admin has global reassignment access.
    * Support Manager may only reassign within their managed Support team and,
      during a trial, only the manager recorded on the lead may assign.
    * After conversion the target may be an active Support Executive or
      Support Manager. Assigning a Support Manager makes that manager the
      Support owner and the customer's Support Manager, never their own
      reporting manager.
    * A reassignment (changing the existing owner) requires a reason.

    The whole change is transactional: the previous active assignment is
    closed, the new one is created, ownership is updated, the history and audit
    rows are written and the new employee, previous employee and Support
    Manager are notified in one commit.
    """
    norm_role = normalize_role(current_user.role)
    if norm_role not in [ROLE_ADMIN, ROLE_SUPPORT_MANAGER]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Only Support Managers and Admin can assign support leads."
        )

    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    ensure_lead_department_access(lead, current_user, db)

    new_agent_id = payload.get("assigned_agent_id")
    if not new_agent_id:
        raise HTTPException(status_code=400, detail="assigned_agent_id is required")

    try:
        new_agent_id = int(new_agent_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="assigned_agent_id must be an integer")

    raw_reason = (
        payload.get("reason")
        or payload.get("reassignment_reason")
        or ""
    )
    reason = str(raw_reason).strip()[:2000]
    raw_remarks = payload.get("remarks") or payload.get("conversion_remarks") or ""
    remarks = str(raw_remarks).strip()[:2000]

    agent = db.query(Employee).filter(Employee.id == new_agent_id).first()
    if not agent:
        raise HTTPException(status_code=404, detail="Support employee not found")
    if not (
        is_active_support_executive(agent, db)
        or is_active_support_manager(agent, db)
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                "Only an active Support Manager or Support Executive can be assigned. "
                "Sales employees, Admins, inactive users and other departments are not allowed."
            )
        )

    from models.workflow import SupportHandoff
    from services.support_assignment_service import (
        assign_trial_support_owner,
        reassign_support_owner,
        resolve_current_support_owner,
        resolve_trial_owner_id,
    )

    handoff = (
        db.query(SupportHandoff)
        .filter(SupportHandoff.lead_id == lead.id)
        .order_by(desc(SupportHandoff.id))
        .first()
    )
    is_trial_assignment = handoff is None and is_trial_status(lead.status)

    if is_trial_assignment and not is_active_support_executive(agent, db):
        raise HTTPException(
            status_code=400,
            detail=(
                "During a trial only an active Support Executive can be assigned. "
                "The Trial Support Manager is selected in the Set Trial Period form."
            ),
        )

    # A Support handoff is the real signal that the customer is already in the
    # Support workflow. Some legitimate handovers (for example a paid finance
    # handoff) keep the Sales status at WON instead of rewriting it to
    # CONVERTED_TO_SUPPORT, so gating only on Lead.status locked Support
    # Managers out of customers that are visibly in their onboarding queue.
    if not handoff and not is_trial_assignment:
        if normalize_lead_status(lead.status) != STATUS_CONVERTED_TO_SUPPORT:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "Support assignment is available only during a trial or after "
                    "the deal is marked Won and handed over to Support."
                )
            )
        raise HTTPException(
            status_code=409,
            detail="No Support handoff exists for this lead. Convert the won deal to Support first."
        )

    current_emp = get_employee_for_user(current_user, db)
    if is_trial_assignment:
        current_owner_id = resolve_trial_owner_id(db, lead)
        owner_source = (
            "TRIAL_ASSIGNMENT" if current_owner_id else "TRIAL_UNASSIGNED"
        )
    else:
        current_owner_id, owner_source = resolve_current_support_owner(
            db, lead, handoff
        )

    # A genuine reassignment always needs an auditable reason. The first
    # assignment can still be submitted without one.
    if current_owner_id and current_owner_id != agent.id and not reason:
        raise HTTPException(
            status_code=400,
            detail="A reassignment reason is required when moving a client to another Support employee.",
        )

    if norm_role == ROLE_SUPPORT_MANAGER:
        if not current_emp:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="No employee profile is linked to this Support Manager account.",
            )
        team_ids = set(get_team_employee_ids_from_user(current_user, db))
        team_ids.add(current_emp.id)
        if agent.id not in team_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You can only assign clients to Support team members in your managed team.",
            )
        if current_owner_id and current_owner_id not in team_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This client is outside your managed Support team and cannot be reassigned by you.",
            )
        if is_trial_assignment:
            trial_manager_id = getattr(lead, "trial_support_employee_id", None)
            if trial_manager_id and trial_manager_id != current_emp.id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=(
                        "Only the Trial Support Manager assigned to this customer "
                        "can allocate a Support Executive during the trial."
                    ),
                )
        if not is_support_lead_authorized(lead, current_user, db):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: This customer is not assigned to your Support team.",
            )

    # Preserve the optional conversion remarks from the first assignment. On a
    # reassignment the dedicated reason is stored instead.
    effective_reason = reason or (remarks if not current_owner_id else None)

    if is_trial_assignment:
        result = assign_trial_support_owner(
            db,
            lead=lead,
            new_employee=agent,
            actor_user=current_user,
            actor_employee=current_emp,
            reason=effective_reason or None,
        )
    else:
        result = reassign_support_owner(
            db,
            lead=lead,
            handoff=handoff,
            new_employee=agent,
            actor_user=current_user,
            actor_employee=current_emp,
            reason=effective_reason or None,
            source="MANUAL_REASSIGN" if current_owner_id else "MANUAL_ASSIGN",
        )
    result["conversion_remarks"] = remarks or None
    result["owner_source"] = owner_source
    return result


@router.get("/{lead_id}/support-assignment")
def get_support_assignment(
    lead_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Current Support owner plus the complete reassignment history.

    Admin can inspect any client. Support Managers and Support Executives can
    inspect only customers inside their authorized Support scope.
    """
    norm_role = normalize_role(current_user.role)
    if norm_role in [ROLE_SALES_MANAGER, ROLE_SALES_LEAD, ROLE_SALES_EXECUTIVE]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Sales users cannot access Support assignment data.",
        )
    if norm_role not in [ROLE_ADMIN, ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Only Support team and Admin can view Support assignment data.",
        )

    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    ensure_lead_department_access(lead, current_user, db)

    if norm_role != ROLE_ADMIN and not is_support_lead_authorized(lead, current_user, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: This customer is not assigned to your Support scope.",
        )

    from models.workflow import SupportHandoff
    from services.support_assignment_service import get_assignment_state

    handoff = (
        db.query(SupportHandoff)
        .filter(SupportHandoff.lead_id == lead.id)
        .order_by(desc(SupportHandoff.id))
        .first()
    )
    state = get_assignment_state(db, lead, handoff)

    is_converted = normalize_lead_status(lead.status) == STATUS_CONVERTED_TO_SUPPORT
    is_trial = is_trial_status(lead.status)
    # A handoff is sufficient: it means the customer is already in Support even
    # when the Sales status stayed at WON instead of CONVERTED_TO_SUPPORT.
    # A trial customer can be assigned an Executive before any handoff exists.
    assignment_enabled = handoff is not None or is_trial
    can_reassign = False
    blocked_reason = None
    if norm_role == ROLE_ADMIN:
        can_reassign = assignment_enabled
        if not assignment_enabled:
            blocked_reason = (
                "The deal must be in Trial or handed over to Support before assignment."
                if not is_converted
                else "No Support handoff exists for this lead yet."
            )
    elif norm_role == ROLE_SUPPORT_MANAGER:
        current_emp = get_employee_for_user(current_user, db)
        team_ids = set(get_team_employee_ids_from_user(current_user, db))
        if current_emp:
            team_ids.add(current_emp.id)
        owner_id = state.get("support_employee_id")
        trial_manager_id = getattr(lead, "trial_support_employee_id", None)
        if not current_emp:
            blocked_reason = (
                "No employee profile is linked to this Support Manager account."
            )
        elif (
            is_trial
            and handoff is None
            and trial_manager_id
            and trial_manager_id != current_emp.id
        ):
            blocked_reason = (
                "Only the Trial Support Manager assigned to this customer can "
                "allocate a Support Executive during the trial."
            )
        else:
            can_reassign = bool(
                assignment_enabled and (owner_id is None or owner_id in team_ids)
            )
            if not assignment_enabled:
                blocked_reason = (
                    "The deal must be in Trial or handed over to Support before assignment."
                    if not is_converted
                    else "No Support handoff exists for this lead yet."
                )
            elif owner_id and owner_id not in team_ids:
                blocked_reason = "This client is outside your managed Support team."
    else:
        blocked_reason = "Only Support Managers and Admin can reassign clients."

    state["can_reassign"] = can_reassign
    state["assignment_enabled"] = assignment_enabled
    state["reassign_blocked_reason"] = blocked_reason
    state["is_converted_to_support"] = is_converted
    state["is_trial"] = is_trial
    return state


@router.put("/{lead_id}/support-status", response_model=SupportHandoffOut)
def update_support_lead_status(
    lead_id: int,
    payload: SupportStatusUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Update the independent Support status for a handed-over customer.

    This is the only status endpoint Support roles may use. It never writes to
    ``Lead.status`` (Sales status) or ``LeadStatusHistory``; all Support
    changes are recorded on the workflow timeline.
    """
    norm_role = normalize_role(current_user.role)
    if norm_role not in [ROLE_ADMIN, ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE] and not _is_support_actor(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Only Support team and Admin can update the Support status.",
        )

    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    ensure_lead_department_access(lead, current_user, db)

    from models.workflow import SupportHandoff

    handoff = (
        db.query(SupportHandoff)
        .filter(SupportHandoff.lead_id == lead.id)
        .order_by(desc(SupportHandoff.id))
        .first()
    )
    if not handoff:
        raise HTTPException(
            status_code=404,
            detail="No Support handover exists for this lead.",
        )

    if norm_role != ROLE_ADMIN and not is_support_lead_authorized(lead, current_user, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied. You can only update Support status for customers assigned to you.",
        )

    requested_status = (
        payload.support_status or payload.onboarding_status or payload.status
    )
    if requested_status is not None:
        try:
            require_support_status(requested_status)
        except InvalidSupportStatusError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    try:
        from services.workflow_service import WorkflowService

        return WorkflowService.update_support_status(
            db=db,
            support_id=handoff.id,
            update_data=payload.dict(exclude_unset=True),
            current_user=current_user,
        )
    except InvalidSupportStatusError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/{lead_id}", response_model=LeadOut)
def get_lead(
    lead_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    ensure_lead_department_access(lead, current_user, db)

    norm_role = normalize_role(current_user.role)
    if norm_role in [ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE]:
        if not is_support_lead_authorized(lead, current_user, db):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access forbidden: Support team cannot access this Sales lead."
            )
        return build_lead_out(lead, current_user, db)

    if not user_has_permission(current_user, "leads", "view", db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: You do not have permission to view leads."
        )

    current_emp = get_employee_for_user(current_user, db)
    scope = get_user_view_scope(current_user, "leads", db)

    # DYNAMIC 403 SECURITY ENFORCEMENT
    if scope == "own":
        if not current_emp or lead.assigned_to != current_emp.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied. You can only view leads assigned to you."
            )
    elif scope == "team":
        team_ids = get_team_employee_ids_from_user(current_user, db)
        if lead.assigned_to is not None and lead.assigned_to not in team_ids and (current_emp and lead.assigned_by != current_emp.id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied. You can only view leads assigned to your team or unassigned leads."
            )

    return build_lead_out(lead, current_user, db)

@router.put("/{lead_id}", response_model=LeadOut)
def update_lead(
    lead_id: int,
    lead_in: LeadUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("leads", "edit"))
):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    ensure_lead_department_access(lead, current_user, db)

    norm_role = normalize_role(current_user.role)
    if norm_role in [ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE]:
        if not is_support_lead_authorized(lead, current_user, db):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access forbidden: Support team cannot access this Sales lead."
            )

    if lead_in.status is not None and _is_support_actor(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Support team cannot modify the Sales lead status. "
                "Use the Support status endpoint instead."
            ),
        )

    current_emp = get_employee_for_user(current_user, db)
    emp_id = current_emp.id if current_emp else None
    emp_name = current_emp.name if current_emp else current_user.username

    scope = get_user_view_scope(current_user, "leads", db)
    if norm_role not in [ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE]:
        if scope == "own":
            if not current_emp or lead.assigned_to != current_emp.id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Access denied. You can only update leads assigned to you."
                )
            if not user_has_permission(current_user, "leads", "assign", db):
                lead_in.source = None
        elif scope == "team":
            team_ids = get_team_employee_ids_from_user(current_user, db)
            if lead.assigned_to is not None and lead.assigned_to not in team_ids and (current_emp and lead.assigned_by != current_emp.id):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Access denied. You can only update leads assigned to your team."
                )

    if lead_in.first_name is not None: lead.first_name = lead_in.first_name
    if lead_in.last_name is not None: lead.last_name = lead_in.last_name
    if lead_in.name is not None: lead.name = lead_in.name
    elif lead_in.first_name is not None or lead_in.last_name is not None:
        lead.name = f"{lead.first_name or ''} {lead.last_name or ''}".strip()

    if lead_in.phone is not None: lead.phone = lead_in.phone
    if lead_in.whatsapp_number is not None: lead.whatsapp_number = lead_in.whatsapp_number
    if lead_in.email is not None: lead.email = lead_in.email
    if lead_in.designation is not None: lead.designation = lead_in.designation
    if lead_in.company is not None: lead.company = lead_in.company
    if lead_in.industry is not None: lead.industry = lead_in.industry
    if lead_in.website is not None: lead.website = lead_in.website
    if lead_in.company_size is not None: lead.company_size = lead_in.company_size
    if lead_in.city is not None: lead.city = lead_in.city
    if lead_in.state is not None: lead.state = lead_in.state
    if hasattr(lead_in, 'country') and lead_in.country is not None: lead.country = lead_in.country
    old_status = lead.status
    if lead_in.status is not None:
        lead_in.status = canonical_new_status(lead_in.status)
    conversion_requested = (
        lead_in.status is not None
        and normalize_lead_status(lead_in.status) == STATUS_CONVERTED_TO_SUPPORT
    )
    if (
        lead_in.status is not None
        and not conversion_requested
        and getattr(lead, "channel_partner_lead_id", None)
        and lead_in.status != old_status
    ):
        # Rejections and losses require a partner-visible reason. Clients using
        # this generic update endpoint can supply it as ``review_note``; the
        # dedicated status endpoint remains the preferred path.
        try:
            validate_channel_partner_status_change(
                lead_in.status, lead_in.review_note
            )
            validate_channel_partner_transition(lead, lead_in.status)
        except ChannelPartnerStatusSyncError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=exc.message,
            )
    if lead_in.status is not None and not conversion_requested:
        lead.status = lead_in.status
        if is_trial_status(lead.status) and not getattr(lead, "trial_start_date", None):
            lead.trial_start_date = get_ist_now().date()
        if lead_in.status != old_status:
            db.add(LeadStatusHistory(
                lead_id=lead.id,
                old_status=old_status,
                new_status=lead_in.status,
                changed_by=emp_id,
                changed_at=datetime.utcnow()
            ))
        if normalize_lead_status(lead_in.status) == "WON" or normalize_lead_status(lead_in.status) == "CONVERTED":
            if old_status != lead_in.status:
                from services.workflow_service import WorkflowService
                WorkflowService.trigger_finance_handoff_on_won(
                    db=db,
                    lead=lead,
                    performed_by_user=current_user
                )
    if lead_in.campaign_name is not None: lead.campaign_name = lead_in.campaign_name
    if lead_in.rating is not None: lead.rating = lead_in.rating
    if lead_in.priority is not None: lead.priority = lead_in.priority
    if lead_in.requirement_notes is not None: lead.requirement_notes = lead_in.requirement_notes
    if lead_in.followup_date is not None: lead.followup_date = lead_in.followup_date
    if lead_in.followup_time is not None: lead.followup_time = lead_in.followup_time

    new_trial_start = (
        lead_in.trial_start_date
        if lead_in.trial_start_date is not None
        else getattr(lead, "trial_start_date", None)
    )
    new_trial_end = (
        lead_in.trial_end_date
        if lead_in.trial_end_date is not None
        else getattr(lead, "trial_end_date", None)
    )
    if new_trial_start and new_trial_end and new_trial_end < new_trial_start:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Trial End Date cannot be before Trial Start Date.",
        )

    # Trial duration drives the expiry date. When the client sends it, the
    # server recomputes trial_end_date = trial_start_date + duration so the
    # user never has to calculate (or can never submit a wrong) end date.
    trial_fields = set(getattr(lead_in, "model_fields_set", set()) or ())
    trial_duration_days = None
    if "trial_duration_days" in trial_fields and lead_in.trial_duration_days is not None:
        try:
            trial_duration_days = int(lead_in.trial_duration_days)
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Trial Duration must be a whole number of days.",
            )
        if trial_duration_days < 1 or trial_duration_days > 365:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Trial Duration must be between 1 and 365 days.",
            )

    if trial_duration_days is not None:
        duration_start = (
            lead_in.trial_start_date
            or getattr(lead, "trial_start_date", None)
            or get_ist_now().date()
        )
        lead.trial_start_date = duration_start
        lead.trial_end_date = duration_start + timedelta(days=trial_duration_days)
    else:
        if lead_in.trial_start_date is not None:
            lead.trial_start_date = lead_in.trial_start_date
        if lead_in.trial_end_date is not None:
            lead.trial_end_date = lead_in.trial_end_date

    # ------------------------------------------------------------------
    # Trial Support Manager assignment (Set Trial Period modal).
    # Reuses the same canonical role/department validation and the same
    # auditable LeadAssignment rows as the post-conversion assignment flow.
    # Sales ownership (Lead.assigned_to) and Support statuses are untouched.
    # ------------------------------------------------------------------
    if "trial_support_employee_id" in trial_fields:
        if _is_support_actor(current_user):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    "Support team cannot change the Trial Support assignment. "
                    "The Sales employee or Sales Manager selects the Support "
                    "Manager responsible for a trial customer."
                ),
            )
        requested_support_id = lead_in.trial_support_employee_id
        current_support_id = getattr(lead, "trial_support_employee_id", None)
        if requested_support_id is None:
            if current_support_id:
                lead.trial_support_employee_id = None
                log_lead_activity(
                    db=db,
                    lead_id=lead.id,
                    performed_by_id=emp_id,
                    activity_type="TRIAL_SUPPORT_UNASSIGNED",
                    description=(
                        f"{emp_name} cleared the Trial Support Manager "
                        f"assignment for Lead #{lead.id}."
                    ),
                )
        else:
            support_emp = (
                db.query(Employee).filter(Employee.id == requested_support_id).first()
            )
            if not support_emp:
                raise HTTPException(
                    status_code=404, detail="Support employee not found"
                )
            # A value that is already stored (written before Support Manager
            # selection was introduced) is kept untouched, so existing trial
            # assignments are never lost. Only a *new* selection has to be an
            # active Support Manager.
            if (
                support_emp.id != current_support_id
                and not is_active_support_manager(support_emp, db)
            ):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        "Only an active Support Manager can be assigned to a "
                        "trial customer."
                    ),
                )
            if current_support_id != support_emp.id:
                lead.trial_support_employee_id = support_emp.id
                already_recorded = any(
                    (getattr(a, "assignment_method", "") or "").upper()
                    == "TRIAL_SUPPORT"
                    and a.assigned_to == support_emp.id
                    for a in lead.assignments
                )
                if not already_recorded:
                    db.add(LeadAssignment(
                        lead_id=lead.id,
                        assigned_to=support_emp.id,
                        assigned_by=emp_id,
                        assigned_at=datetime.utcnow(),
                        assignment_method="TRIAL_SUPPORT",
                        notes=(
                            f"Assigned to Support Manager {support_emp.name} "
                            f"for the trial period by {current_user.username}."
                        ),
                    ))
                log_lead_activity(
                    db=db,
                    lead_id=lead.id,
                    performed_by_id=emp_id,
                    activity_type="TRIAL_SUPPORT_ASSIGNED",
                    description=(
                        f"Trial Support Manager assigned to {support_emp.name} "
                        f"by {current_user.username}."
                    ),
                )

    if lead_in.quotetask_quotation_amount is not None:
        new_amt = float(lead_in.quotetask_quotation_amount)
        lead.quotetask_quotation_amount = new_amt
        # Synchronize with Finance and Support Handoffs if present
        from models.workflow import FinanceHandoff, SupportHandoff
        fh = db.query(FinanceHandoff).filter(FinanceHandoff.lead_id == lead.id).first()
        if fh:
            fh.final_amount = new_amt
        sh = db.query(SupportHandoff).filter(SupportHandoff.lead_id == lead.id).first()
        if sh:
            sh.total_deal_amount = new_amt

    if lead_in.product_category is not None:
        cat_val = lead_in.product_category.strip().upper()
        if cat_val in ['BIOMETRIC', 'WAHRMS', 'UNCLASSIFIED']:
            lead.product_category = cat_val
            if cat_val in ['BIOMETRIC', 'WAHRMS']:
                lead.product_category_confirmed = True

    if lead_in.product_category_confirmed is not None:
        lead.product_category_confirmed = lead_in.product_category_confirmed

    if conversion_requested:
        from services.workflow_service import WorkflowService
        try:
            WorkflowService.convert_to_support(
                db=db,
                lead_id=lead.id,
                current_user=current_user
            )
        except PermissionError as exc:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=str(exc)
            )
        except ValueError as exc:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc)
            )
        db.refresh(lead)
        if lead.channel_partner_lead_id:
            result = sync_channel_partner_status_for_lead(
                db, lead, crm_status=lead.status, review_note=None
            )
            db.refresh(lead)
            lead._channel_partner_sync_message = result.get("message")
        return build_lead_out(lead, current_user, db)

    log_lead_activity(
        db=db,
        lead_id=lead.id,
        performed_by_id=emp_id,
        activity_type="UPDATED",
        description=f"{emp_name} updated lead details"
    )

    db.commit()
    db.refresh(lead)

    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="LEAD_UPDATE",
        entity_type="LEAD",
        entity_id=lead.id,
        details=f"Lead #{lead.id} ({lead.name}) updated by {current_user.username}."
    )

    # The edit form can also change the status. Keep the same two-way contract
    # as the dedicated status endpoint for mapped partner leads.
    if (
        lead.channel_partner_lead_id
        and lead_in.status is not None
        and lead_in.status != old_status
    ):
        result = sync_channel_partner_status_for_lead(
            db,
            lead,
            crm_status=lead.status,
            review_note=lead_in.review_note,
        )
        db.refresh(lead)
        lead._channel_partner_sync_message = result.get("message")

    return build_lead_out(lead, current_user, db)

@router.put("/bulk/assign")
def bulk_assign_leads(
    assign_req: LeadBulkAssignRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("leads", "assign"))
):
    """Assign several leads to one active Sales employee in one transaction.

    The route is declared before ``/{lead_id}/assign`` so the literal
    ``/bulk/assign`` path is never captured as a lead id. Validation is
    all-or-nothing: if any selected lead is missing, nothing is changed.
    """
    lead_ids = list(dict.fromkeys(assign_req.lead_ids))
    if not lead_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Select at least one lead to assign."
        )

    target_emp = db.query(Employee).filter(Employee.id == assign_req.assigned_to).first()
    if not target_emp:
        raise HTTPException(status_code=404, detail="Target employee not found")

    leads = (
        db.query(Lead)
        .filter(Lead.id.in_(lead_ids))
        .order_by(Lead.id.asc())
        .all()
    )
    found_ids = {lead.id for lead in leads}
    missing_ids = [lead_id for lead_id in lead_ids if lead_id not in found_ids]
    if missing_ids:
        preview = ", ".join(str(lead_id) for lead_id in missing_ids[:20])
        suffix = "..." if len(missing_ids) > 20 else ""
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"Lead(s) not found: {preview}{suffix}. "
                "No leads were assigned."
            )
        )

    # Department isolation for bulk mutation. Every selected lead must be
    # accessible to the authenticated user, so a normal manager cannot assign
    # a BD lead by guessing its id and a BD user cannot touch Sales/Support
    # leads. Validation is still all-or-nothing.
    for lead in leads:
        ensure_lead_department_access(lead, current_user, db)

    bd_lead_ids = {lead.id for lead in leads if lead_belongs_to_bd(lead)}
    if bd_lead_ids and len(bd_lead_ids) != len(leads):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "A bulk assignment cannot mix Business Development and Sales "
                "leads. No leads were assigned."
            ),
        )

    if bd_lead_ids:
        # BD leads only move inside the actor's BD team. The special admin can
        # assign to any active BD employee; a BD Manager only to their team.
        bd_scope_ids = set(get_bd_scope_employee_ids(current_user, db))
        if (
            not employee_is_bd(target_emp)
            or target_emp.id not in bd_scope_ids
            or not _employee_user_is_active(target_emp, db)
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Business Development leads can only be bulk assigned to "
                    "an active Business Development employee in your team."
                ),
            )
    else:
        if user_is_bd(current_user, db):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    "Access denied: this lead belongs to another department."
                ),
            )
        if not can_assign_sales_employee(
            current_user,
            target_emp,
            db,
            allow_any_sales_for_other_roles=True,
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Bulk assignment allows only active Sales employees. A Sales "
                    "Manager can assign only their own team; Admin/Super Admin "
                    "can assign any active Sales employee."
                )
            )

    current_emp = get_employee_for_user(current_user, db)
    assigner_id = current_emp.id if current_emp else None
    assigner_name = current_emp.name if current_emp else current_user.username
    now = datetime.utcnow()
    popup_signals = []

    for lead in leads:
        previous_employee = lead.assigned_employee
        previous_assignee_id = lead.assigned_to
        prev_emp_name = previous_employee.name if previous_employee else "Unassigned"
        lead.assigned_to = target_emp.id
        lead.assigned_by = assigner_id
        lead.assigned_at = now

        if normalize_lead_status(lead.status) == STATUS_NEW:
            lead.status = "ASSIGNED"

        assignment_record = LeadAssignment(
            lead_id=lead.id,
            assigned_to=target_emp.id,
            assigned_by=assigner_id,
            assigned_at=now,
            assignment_method="MANUAL",
            notes=f"Bulk assigned by {assigner_name}"
        )
        db.add(assignment_record)
        # The assignment id is the duplicate-safe notification event key.
        db.flush()

        notification = create_lead_assignment_notification(
            db,
            lead=lead,
            assignment=assignment_record,
            assigner_name=assigner_name,
            previous_assignee_id=previous_assignee_id,
            is_bulk=True,
        )
        if notification is not None:
            popup_signals.append((notification.user_id, notification.id))

        if (
            previous_assignee_id
            and previous_assignee_id != target_emp.id
            and previous_employee
            and previous_employee.user_id
        ):
            # The previous owner must not receive a popup for a lead that has
            # already moved to somebody else.
            suppress_pending_assignment_popups(
                db,
                lead_id=lead.id,
                user_id=previous_employee.user_id,
            )

        log_lead_activity(
            db=db,
            lead_id=lead.id,
            performed_by_id=assigner_id,
            activity_type="ASSIGNMENT_CHANGED" if prev_emp_name != "Unassigned" else "ASSIGNED",
            description=f"Assigned to {target_emp.name} by {assigner_name} (bulk)"
        )

    db.commit()

    # Persisted first, real-time hint second. A dropped signal is recovered by
    # the client's claim-next polling path.
    for user_id, notification_id in popup_signals:
        publish_lead_assignment_signal(user_id, notification_id)

    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="LEAD_BULK_ASSIGNMENT",
        entity_type="LEAD",
        entity_id=f"BULK:{len(leads)}",
        details=(
            f"Bulk assigned {len(leads)} lead(s) to {target_emp.name} by "
            f"{assigner_name}. Lead IDs: {', '.join(str(lead.id) for lead in leads)}"
        )
    )

    return {
        "assigned_count": len(leads),
        "lead_ids": [lead.id for lead in leads],
        "assigned_to": target_emp.id,
        "assigned_employee_name": target_emp.name,
    }


@router.put("/{lead_id}/assign", response_model=LeadOut)
def assign_lead(
    lead_id: int,
    assign_req: LeadAssignRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("leads", "assign"))
):
    """
    Only ADMIN and MANAGER can assign / reassign leads.
    """
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    ensure_lead_department_access(lead, current_user, db)

    target_emp = db.query(Employee).filter(Employee.id == assign_req.assigned_to).first()
    if not target_emp:
        raise HTTPException(status_code=404, detail="Target employee not found")
    if not can_assign_sales_employee(current_user, target_emp, db):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Manual Sales assignment allows only active Sales employees "
                "in the assigner's scope. A Sales Manager can assign only their "
                "own team; Admin/Super Admin can assign any active Sales employee."
            )
        )

    current_emp = get_employee_for_user(current_user, db)
    assigner_id = current_emp.id if current_emp else None
    assigner_name = current_emp.name if current_emp else current_user.username

    previous_employee = lead.assigned_employee
    previous_assignee_id = lead.assigned_to
    prev_emp_name = previous_employee.name if previous_employee else "Unassigned"
    now = datetime.utcnow()

    lead.assigned_to = target_emp.id
    lead.assigned_by = assigner_id
    lead.assigned_at = now

    if normalize_lead_status(lead.status) == STATUS_NEW:
        lead.status = "ASSIGNED"

    assignment_record = LeadAssignment(
        lead_id=lead.id,
        assigned_to=target_emp.id,
        assigned_by=assigner_id,
        assigned_at=now,
        assignment_method="MANUAL",
        notes=f"Manually assigned by {assigner_name}"
    )
    db.add(assignment_record)
    # The assignment id is the duplicate-safe notification event key.
    db.flush()

    notification = create_lead_assignment_notification(
        db,
        lead=lead,
        assignment=assignment_record,
        assigner_name=assigner_name,
        previous_assignee_id=previous_assignee_id,
        is_bulk=False,
    )
    notification_signal = (
        (notification.user_id, notification.id) if notification is not None else None
    )

    if (
        previous_assignee_id
        and previous_assignee_id != target_emp.id
        and previous_employee
        and previous_employee.user_id
    ):
        # Retire any popup the old owner has not seen yet. The notification
        # stays in their Notification Centre, but it no longer opens as a
        # "New Lead Assigned!" popup for a lead that moved away.
        suppress_pending_assignment_popups(
            db,
            lead_id=lead.id,
            user_id=previous_employee.user_id,
        )

    log_lead_activity(
        db=db,
        lead_id=lead.id,
        performed_by_id=assigner_id,
        activity_type="ASSIGNMENT_CHANGED" if prev_emp_name != "Unassigned" else "ASSIGNED",
        description=f"Assigned to {target_emp.name} by {assigner_name}"
    )

    db.commit()

    if notification_signal is not None:
        publish_lead_assignment_signal(*notification_signal)

    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="LEAD_ASSIGNMENT",
        entity_type="LEAD",
        entity_id=lead.id,
        details=f"Lead #{lead.id} assigned to {target_emp.name} by {assigner_name}."
    )

    db.refresh(lead)
    return build_lead_out(lead, current_user, db)

@router.put("/{lead_id}/status", response_model=LeadOut)
def change_lead_status(
    lead_id: int,
    status_req: LeadStatusRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    ensure_lead_department_access(lead, current_user, db)

    current_emp = get_employee_for_user(current_user, db)
    emp_id = current_emp.id if current_emp else None
    emp_name = current_emp.name if current_emp else current_user.username

    if _is_support_actor(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Support team cannot modify the Sales lead status. "
                "Use the Support status endpoint instead."
            ),
        )

    norm_role = normalize_role(current_user.role)
    if current_user.role == "EMPLOYEE" or norm_role == ROLE_SALES_EXECUTIVE:
        if not current_emp or lead.assigned_to != current_emp.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied. You can only update status for leads assigned to you."
            )

    old_status = lead.status
    new_status = canonical_new_status(status_req.status)
    is_channel_partner_lead = bool(getattr(lead, "channel_partner_lead_id", None))

    # Validate the partner-facing status mapping before committing the CRM
    # change. A missing rejection/lost reason must be corrected by the user,
    # not silently pushed to the partner.
    if is_channel_partner_lead:
        try:
            validate_channel_partner_status_change(new_status, status_req.review_note)
            validate_channel_partner_transition(lead, new_status)
        except ChannelPartnerStatusSyncError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=exc.message,
            )

    # Follow-up scheduling is optional and independent of the status change.
    # A request without follow-up fields only updates the status; existing
    # scheduled follow-ups are left untouched.
    followup_date = status_req.followup_date
    if followup_date and followup_date < get_ist_now().date():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The next follow-up date cannot be in the past.",
        )
    followup_priority = (status_req.followup_priority or "MEDIUM").strip().upper()
    if followup_priority not in {"LOW", "MEDIUM", "HIGH"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Follow-up priority must be LOW, MEDIUM or HIGH.",
        )

    if normalize_lead_status(new_status) == STATUS_CONVERTED_TO_SUPPORT:
        from services.workflow_service import WorkflowService
        try:
            WorkflowService.convert_to_support(
                db=db,
                lead_id=lead.id,
                current_user=current_user
            )
        except PermissionError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=str(exc)
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc)
            )
        db.refresh(lead)
        if lead.channel_partner_lead_id:
            result = sync_channel_partner_status_for_lead(
                db, lead, crm_status=lead.status, review_note=None
            )
            db.refresh(lead)
            lead._channel_partner_sync_message = result.get("message")
        return build_lead_out(lead, current_user, db)

    lead.status = new_status
    if is_trial_status(new_status) and not getattr(lead, "trial_start_date", None):
        # Record the first day of the trial without inventing an end date. The
        # assigned team must set trial_end_date to enable expiry reminders.
        lead.trial_start_date = get_ist_now().date()

    history = LeadStatusHistory(
        lead_id=lead.id,
        old_status=old_status,
        new_status=new_status,
        changed_by=emp_id,
        changed_at=datetime.utcnow()
    )
    db.add(history)

    log_lead_activity(
        db=db,
        lead_id=lead.id,
        performed_by_id=emp_id,
        activity_type="STATUS_CHANGED",
        description=f"{emp_name} changed status {old_status} -> {new_status}"
    )

    # Follow-up fields are only present when the user explicitly schedules a
    # follow-up. A plain status change must not create or modify follow-ups.
    if followup_date:
        followup_assignee = None
        followup_assignee_id = lead.assigned_to or emp_id
        if followup_assignee_id:
            followup_assignee = (
                db.query(Employee)
                .filter(Employee.id == followup_assignee_id)
                .first()
            )
        if followup_assignee is None:
            followup_assignee = current_emp
        if followup_assignee is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Assign this lead to an employee before scheduling the "
                    "next follow-up."
                ),
            )

        followup_time = (status_req.followup_time or "").strip() or "10:00 AM"
        followup_notes = (status_req.followup_notes or "").strip() or (
            f"Scheduled while changing status to {new_status}"
        )
        ownership = build_followup_ownership(current_emp, followup_assignee)

        # A lead has one active "next action" per owning department. Saving a
        # status change again must reschedule that pending follow-up instead of
        # inserting a duplicate row every time. Pending follow-ups owned by the
        # other department (for example Support's own follow-up on a converted
        # customer) are never modified from the Sales status flow.
        owner_department = ownership["owner_department"]
        existing_pending = None
        if owner_department:
            existing_pending = (
                db.query(Followup)
                .filter(
                    Followup.lead_id == lead.id,
                    Followup.status == "Pending",
                    or_(
                        Followup.owner_department == owner_department,
                        and_(
                            Followup.owner_department.is_(None),
                            Followup.assigned_department == owner_department,
                        ),
                    ),
                )
                .order_by(Followup.id.desc())
                .first()
            )

        if existing_pending is not None:
            previous = {
                "followup_date": existing_pending.followup_date,
                "followup_time": existing_pending.followup_time,
                "status": existing_pending.status,
                "priority": existing_pending.priority,
                "notes": existing_pending.notes,
            }
            existing_pending.followup_date = followup_date
            existing_pending.followup_time = followup_time
            existing_pending.priority = followup_priority
            existing_pending.notes = followup_notes
            existing_pending.assigned_to = followup_assignee.id
            existing_pending.assigned_department = ownership["assigned_department"]
            # The schedule moved, so the reminder must fire again for the new
            # date/time.
            existing_pending.reminder_sent = False
            existing_pending.reminder_sent_at = None
            existing_pending.snoozed_until = None
            existing_pending.reminder_dismissed = False
            db.add(
                FollowupHistory(
                    followup_id=existing_pending.id,
                    action="RESCHEDULED",
                    previous_date=previous["followup_date"],
                    new_date=existing_pending.followup_date,
                    previous_time=previous["followup_time"],
                    new_time=existing_pending.followup_time,
                    previous_status=previous["status"],
                    new_status=existing_pending.status,
                    previous_priority=previous["priority"],
                    new_priority=existing_pending.priority,
                    previous_notes=previous["notes"],
                    new_notes=existing_pending.notes,
                    changed_by=emp_id,
                )
            )
        else:
            new_followup = Followup(
                lead_id=lead.id,
                assigned_to=followup_assignee.id,
                followup_date=followup_date,
                followup_time=followup_time,
                notes=followup_notes,
                priority=followup_priority,
                status="Pending",
                created_by=emp_id,
                reminder_owner_id=emp_id,
                creator_department=ownership["creator_department"],
                assigned_department=ownership["assigned_department"],
                owner_department=owner_department,
                reminder_sent=False,
                reminder_dismissed=False,
            )
            db.add(new_followup)
            db.flush()
            db.add(
                FollowupHistory(
                    followup_id=new_followup.id,
                    action="CREATED",
                    new_date=new_followup.followup_date,
                    new_time=new_followup.followup_time,
                    new_status=new_followup.status,
                    new_priority=new_followup.priority,
                    new_notes=new_followup.notes,
                    changed_by=emp_id,
                )
            )

        lead.followup_date = followup_date
        lead.followup_time = followup_time
        log_lead_activity(
            db=db,
            lead_id=lead.id,
            performed_by_id=emp_id,
            activity_type="FOLLOW_UP_SCHEDULED",
            description=(
                f"Follow-up scheduled for {followup_date} at {followup_time} "
                f"({followup_priority} Priority) by {emp_name}. "
                f"Notes: {followup_notes}"
            ),
        )

    if normalize_lead_status(new_status) in {"CONVERTED", "WON"}:
        from services.workflow_service import WorkflowService
        WorkflowService.trigger_finance_handoff_on_won(
            db=db,
            lead=lead,
            performed_by_user=current_user
        )

    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="LEAD_STATUS_CHANGE",
        entity_type="LEAD",
        entity_id=lead.id,
        details=f"Status changed from {old_status} to {new_status} by {emp_name}."
    )

    db.commit()
    db.refresh(lead)

    # Two-way Channel Partner sync: the CRM status is already committed, so an
    # upstream failure is recorded as FAILED/PENDING rather than rolling back
    # the user's CRM change.
    if is_channel_partner_lead:
        result = sync_channel_partner_status_for_lead(
            db,
            lead,
            crm_status=new_status,
            review_note=status_req.review_note,
        )
        db.refresh(lead)
        lead._channel_partner_sync_message = result.get("message")

    return build_lead_out(lead, current_user, db)

@router.post("/{lead_id}/channel-partner/retry-sync", response_model=LeadOut)
def retry_channel_partner_sync(
    lead_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Retry the last failed/pending WA HRMS status push for a partner lead."""
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    ensure_lead_department_access(lead, current_user, db)
    if not lead.channel_partner_lead_id:
        raise HTTPException(
            status_code=400,
            detail="This lead is not mapped to a WA HRMS Channel Partner lead.",
        )

    if _is_support_actor(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Support team cannot modify the Sales lead status.",
        )

    norm_role = normalize_role(current_user.role)
    if current_user.role == "EMPLOYEE" or norm_role == ROLE_SALES_EXECUTIVE:
        current_emp = get_employee_for_user(current_user, db)
        if not current_emp or lead.assigned_to != current_emp.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied. You can only update status for leads assigned to you.",
            )

    try:
        result = retry_channel_partner_status_sync(db, lead)
    except ChannelPartnerStatusSyncError as exc:
        raise HTTPException(status_code=400, detail=exc.message)

    db.refresh(lead)
    lead._channel_partner_sync_message = result.get("message")
    return build_lead_out(lead, current_user, db)

@router.get("/{lead_id}/proformas")
def get_lead_proformas_list(
    lead_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Fetches proforma invoices for this lead/deal for the Proforma-Driven WON handoff workflow.
    """
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    ensure_lead_department_access(lead, current_user, db)

    from services.workflow_service import WorkflowService
    try:
        return WorkflowService.get_lead_proforma_invoices(db=db, lead_id=lead_id)
    except ValueError as ve:
        raise HTTPException(status_code=404, detail=str(ve))
    except Exception as e:
        logger.error(f"Error fetching proformas for lead {lead_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/{lead_id}/won")
def mark_deal_won_with_support_manager(
    lead_id: int,
    payload: DealWonRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Sales closes a Deal as WON.

    Won remains a Sales milestone: the Support handoff snapshot is prepared but
    Support is neither assigned nor notified. Support assignment only becomes
    available after an explicit Converted to Support transition.
    """
    if _is_support_actor(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Support team cannot modify the Sales lead status.",
        )

    can_edit = user_has_permission(current_user, "leads", "edit", db) or current_user.role in ["ADMIN", "MANAGER", "SALES"]
    if not can_edit:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You do not have permission to mark this deal as WON.")

    # Enforce department isolation before the workflow mutates anything. A
    # missing/out-of-scope lead is reported by the workflow service below,
    # which keeps the existing 400 contract for callers.
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if lead is not None:
        ensure_lead_department_access(lead, current_user, db)

    try:
        from services.workflow_service import WorkflowService
        result = WorkflowService.complete_deal_won_workflow(
            db=db,
            lead_id=lead_id,
            won_data=payload.dict(exclude_unset=True),
            current_user=current_user
        )
        # Converted is pushed for every mapped partner lead. WA HRMS validates
        # the transition and any reference requirements; a rejection is
        # returned to the caller as a FAILED sync result instead of being
        # silently skipped.
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if lead and lead.channel_partner_lead_id:
            sync_result = sync_channel_partner_status_for_lead(
                db, lead, crm_status="WON", review_note=None
            )
            if isinstance(result, dict):
                result["channelPartnerSync"] = sync_result
        return result
    except ValueError as ve:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(ve))
    except Exception as e:
        logger.error(f"Error completing deal won workflow: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to process deal WON: {str(e)}")

@router.post("/{lead_id}/convert-to-support")
def convert_deal_to_support(
    lead_id: int,
    payload: Optional[dict] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Explicitly convert a WON deal to the Support onboarding queue.

    Finance payment confirmation is validated first. The responsible Sales
    owner, their Sales Manager, or an Admin may perform the conversion. Support
    is notified only after this action succeeds.
    """
    if _is_support_actor(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Support team cannot modify the Sales lead status.",
        )

    note = (payload or {}).get("note") if isinstance(payload, dict) else None
    # Enforce department isolation before the workflow mutates anything. A
    # missing/out-of-scope lead is reported by the workflow service below,
    # which keeps the existing 400 contract for callers.
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if lead is not None:
        ensure_lead_department_access(lead, current_user, db)

    from services.workflow_service import WorkflowService
    try:
        result = WorkflowService.convert_to_support(
            db=db,
            lead_id=lead_id,
            current_user=current_user,
            note=note
        )
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if lead and lead.channel_partner_lead_id:
            sync_result = sync_channel_partner_status_for_lead(
                db, lead, crm_status=lead.status, review_note=None
            )
            if isinstance(result, dict):
                result["channelPartnerSync"] = sync_result
        return result
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:
        logger.error(f"Error converting deal to Support: {exc}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to convert deal to Support: {str(exc)}")

@router.put("/{lead_id}/won-amount")
def update_won_deal_amount(
    lead_id: int,
    payload: dict,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Edits the won deal amount for a WON or active deal.
    Immediately synchronizes Lead.quotetask_quotation_amount, FinanceHandoff.final_amount,
    and SupportHandoff.total_deal_amount, triggering automatic revenue recalculations.
    """
    can_edit = user_has_permission(current_user, "leads", "edit", db) or current_user.role in ["ADMIN", "MANAGER", "SALES"]
    if not can_edit:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You do not have permission to edit this deal amount.")

    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Deal / Lead not found")
    ensure_lead_department_access(lead, current_user, db)

    new_amount = payload.get("amount")
    if new_amount is None:
        raise HTTPException(status_code=400, detail="Amount is required")
    try:
        new_amount = float(new_amount)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Invalid amount value")

    lead.quotetask_quotation_amount = new_amount

    from models.workflow import FinanceHandoff, SupportHandoff
    fh = db.query(FinanceHandoff).filter(FinanceHandoff.lead_id == lead.id).first()
    if fh:
        fh.final_amount = new_amount

    sh = db.query(SupportHandoff).filter(SupportHandoff.lead_id == lead.id).first()
    if sh:
        sh.total_deal_amount = new_amount

    current_emp = get_employee_for_user(current_user, db)
    emp_id = current_emp.id if current_emp else None
    emp_name = current_emp.name if current_emp else current_user.username

    log_lead_activity(
        db=db,
        lead_id=lead.id,
        performed_by_id=emp_id,
        activity_type="DEAL_AMOUNT_UPDATED",
        description=f"{emp_name} updated deal won amount to Rs. {new_amount:,.2f}"
    )

    db.commit()
    db.refresh(lead)

    return {
        "success": True,
        "lead_id": lead.id,
        "new_amount": new_amount,
        "message": f"Won deal amount updated to ₹{new_amount:,.2f}"
    }

@router.post("/{lead_id}/notes", response_model=LeadOut)
def add_lead_note(
    lead_id: int,
    note_req: LeadNoteRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    ensure_lead_department_access(lead, current_user, db)

    current_emp = get_employee_for_user(current_user, db)
    emp_id = current_emp.id if current_emp else None
    emp_name = current_emp.name if current_emp else current_user.username

    if current_user.role == "EMPLOYEE":
        if not current_emp or lead.assigned_to != current_emp.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied. You can only add notes to leads assigned to you."
            )

    log_lead_activity(
        db=db,
        lead_id=lead.id,
        performed_by_id=emp_id,
        activity_type="NOTE_ADDED",
        description=f"{emp_name}: {note_req.note}"
    )

    db.commit()
    db.refresh(lead)
    return build_lead_out(lead, current_user, db)

@router.delete("/{lead_id}")
def delete_lead(
    lead_id: int,
    reason: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Unified Delete Access & Approval:
    - EMPLOYEE: 403 Forbidden
    - MANAGER: Submits pending DeletionRequest for Admin approval
    - ADMIN: Immediately permanently deletes lead
    """
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    ensure_lead_department_access(lead, current_user, db)

    norm_role = normalize_role(current_user.role)
    if norm_role in [ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Support team cannot delete Sales leads."
        )
    if norm_role == ROLE_SALES_EXECUTIVE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Sales Executives cannot delete lead records."
        )

    def do_delete():
        # Preserve the permanent serial row (lead_id becomes NULL) instead of
        # deleting it, so a later lead can never receive this number again.
        detach_lead_numbers(db, [lead.id])
        db.delete(lead)
        db.commit()

    return handle_entity_deletion(
        db=db,
        current_user=current_user,
        entity_type="LEAD",
        entity_id=lead.id,
        entity_name=lead.name,
        delete_fn=do_delete,
        reason=reason
    )

@router.get("/{lead_id}/assignments", response_model=List[LeadAssignmentOut])
def get_lead_assignments(
    lead_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    ensure_lead_department_access(lead, current_user, db)
    
    assignments = db.query(LeadAssignment).filter(LeadAssignment.lead_id == lead_id).order_by(desc(LeadAssignment.assigned_at)).all()
    out = []
    for asgn in assignments:
        to_name = asgn.assigned_to_employee.name if asgn.assigned_to_employee else f"Employee #{asgn.assigned_to}"
        by_name = asgn.assigned_by_employee.name if asgn.assigned_by_employee else "System (Automatic)"
        out.append(LeadAssignmentOut(
            id=asgn.id,
            lead_id=asgn.lead_id,
            assigned_to=asgn.assigned_to,
            assigned_to_name=to_name,
            assigned_by=asgn.assigned_by,
            assigned_by_name=by_name,
            assigned_at=asgn.assigned_at,
            assignment_method=getattr(asgn, "assignment_method", "MANUAL") or "MANUAL",
            notes=asgn.notes
        ))
    return out

@router.post("/trigger-auto-assign")
def trigger_auto_assignment_manually(
    timeout_minutes: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN", "MANAGER"]))
):
    from services.lead_assignment_service import auto_assign_pending_leads
    count = auto_assign_pending_leads(db, override_timeout_minutes=timeout_minutes)
    return {
        "message": f"Auto-assignment run completed. Assigned {count} unassigned leads.",
        "assigned_count": count,
        "timeout_minutes_override": timeout_minutes
    }

@router.get("/auto-assign/config", response_model=AutoAssignConfigOut)
def get_auto_assign_config(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    from services.lead_assignment_service import get_or_create_auto_assign_config
    return get_or_create_auto_assign_config(db)

@router.put("/auto-assign/config", response_model=AutoAssignConfigOut)
def update_auto_assign_config(
    config_in: AutoAssignConfigUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN"]))
):
    """
    STRICT ADMIN ONLY: Update Lead Auto-Assignment Settings.
    Managers and Employees cannot change auto-assignment rules.
    """
    from services.lead_assignment_service import (
        get_or_create_auto_assign_config,
        normalize_eligible_roles,
    )
    cfg = get_or_create_auto_assign_config(db)

    if config_in.whatsapp_assignee_id is not None:
        whatsapp_owner = (
            db.query(Employee)
            .filter(Employee.id == config_in.whatsapp_assignee_id)
            .first()
        )
        if whatsapp_owner is None:
            raise HTTPException(
                status_code=404,
                detail="The selected WhatsApp lead owner does not exist.",
            )
        if whatsapp_owner.status != "ACTIVE":
            raise HTTPException(
                status_code=400,
                detail="The selected WhatsApp lead owner must be an active employee.",
            )

    if config_in.whatsapp_ads_assignee_id is not None:
        ads_owner = (
            db.query(Employee)
            .filter(Employee.id == config_in.whatsapp_ads_assignee_id)
            .first()
        )
        if ads_owner is None:
            raise HTTPException(
                status_code=404,
                detail="The selected WhatsApp Ads lead owner does not exist.",
            )
        if ads_owner.status != "ACTIVE":
            raise HTTPException(
                status_code=400,
                detail="The selected WhatsApp Ads lead owner must be an active employee.",
            )
        if normalize_role(ads_owner.role) != ROLE_SALES_MANAGER:
            raise HTTPException(
                status_code=400,
                detail=(
                    "The WhatsApp Ads lead owner must be a Sales Manager. "
                    "Ad leads are never auto-assigned to sales executives."
                ),
            )

    cfg.enabled = config_in.enabled
    cfg.waiting_time_minutes = max(1, config_in.waiting_time_minutes)
    cfg.assignment_method = config_in.assignment_method
    cfg.eligible_roles = ",".join(
        normalize_eligible_roles(config_in.eligible_roles)
    )
    cfg.whatsapp_assignee_id = config_in.whatsapp_assignee_id
    cfg.whatsapp_ads_assignee_id = config_in.whatsapp_ads_assignee_id
    cfg.working_hours_enabled = config_in.working_hours_enabled
    cfg.working_hours_start = config_in.working_hours_start
    cfg.working_hours_end = config_in.working_hours_end

    db.commit()
    db.refresh(cfg)

    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="UPDATE_AUTO_ASSIGN_CONFIG",
        entity_type="SYSTEM_SETTINGS",
        entity_id=cfg.id,
        details=(
            f"Admin {current_user.username} updated Auto Lead Assignment config: "
            f"enabled={cfg.enabled}, waiting_time={cfg.waiting_time_minutes}m, "
            f"method={cfg.assignment_method}, "
            f"whatsapp_assignee_id={cfg.whatsapp_assignee_id}, "
            f"whatsapp_ads_assignee_id={cfg.whatsapp_ads_assignee_id}."
        )
    )

    return cfg

@router.get("/{lead_id}/waquote/documents")
def get_lead_waquote_documents(
    lead_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    ensure_lead_department_access(lead, current_user, db)

    from models.quotation import Quotation
    filters = [Quotation.lead_id == lead.id]
    # Phone/email matching recovers quotations created before a lead link was
    # stored. It must never cross the BD boundary, so unattached or
    # other-department documents are excluded from these fallbacks.
    if not lead_belongs_to_bd(lead):
        bd_lead_ids = bd_lead_id_subquery(db)
        if lead.phone and len(lead.phone.strip()) >= 7:
            filters.append(
                and_(
                    Quotation.phone.ilike(f"%{lead.phone.strip()[-10:]}%"),
                    or_(
                        Quotation.lead_id.is_(None),
                        ~Quotation.lead_id.in_(bd_lead_ids),
                    ),
                )
            )
        if lead.email and "@" in lead.email:
            filters.append(
                and_(
                    Quotation.email == lead.email.strip(),
                    or_(
                        Quotation.lead_id.is_(None),
                        ~Quotation.lead_id.in_(bd_lead_ids),
                    ),
                )
            )

    records = db.query(Quotation).filter(or_(*filters)).order_by(desc(Quotation.created_at)).all()
    formatted = []
    for r in records:
        total_val = float(r.grand_total or 0.0)
        paid_val = float(r.amount_paid or 0.0)
        balance_val = max(0.0, total_val - paid_val)
        formatted.append({
            "id": f"local_{r.id}",
            "number": r.doc_number,
            "docType": r.doc_type,
            "status": invoice_document_status(r),
            "paymentStatus": r.payment_status,
            "issueDateFormatted": r.issue_date.strftime("%d/%m/%Y") if r.issue_date else "—",
            "grandTotal": total_val,
            "financials": {
                "grandTotal": total_val,
                "totalPaid": paid_val,
                "balance": balance_val
            },
            "pdfUrl": r.pdf_url
        })
    return {"ok": True, "documents": formatted}

@router.post("/{lead_id}/waquote/sync")
def sync_lead_waquote_status(
    lead_id: int,
    doc_id: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    ensure_lead_department_access(lead, current_user, db)

    from models.quotation import Quotation
    doc = None
    if doc_id:
        clean_id = doc_id.replace("local_", "").strip()
        if clean_id.isdigit():
            doc = db.query(Quotation).filter(Quotation.id == int(clean_id)).first()
        if not doc:
            doc = db.query(Quotation).filter(Quotation.doc_number == doc_id.strip()).first()
    if not doc and lead.quotetask_quotation_id:
        clean_id = str(lead.quotetask_quotation_id).replace("local_", "").strip()
        if clean_id.isdigit():
            doc = db.query(Quotation).filter(Quotation.id == int(clean_id)).first()
    if not doc and lead.quotetask_quotation_number:
        doc = db.query(Quotation).filter(Quotation.doc_number == lead.quotetask_quotation_number).first()
    if not doc:
        doc = db.query(Quotation).filter(Quotation.lead_id == lead.id).order_by(desc(Quotation.created_at)).first()

    if doc:
        # A caller-supplied document id must never bridge departments. BD leads
        # may only sync their own BD documents; normal leads may not adopt a
        # document that belongs to a BD lead.
        doc_lead = (
            db.query(Lead).filter(Lead.id == doc.lead_id).first()
            if getattr(doc, "lead_id", None)
            else None
        )
        if lead_belongs_to_bd(lead):
            if not doc.lead_id or doc.lead_id != lead.id:
                raise HTTPException(
                    status_code=404,
                    detail="Quotation not found for this lead",
                )
        elif doc_lead is not None and lead_belongs_to_bd(doc_lead):
            raise HTTPException(
                status_code=404,
                detail="Quotation not found for this lead",
            )

    if doc:
        lead.quotetask_quotation_id = str(doc.id)
        lead.quotetask_quotation_number = doc.doc_number
        lead.quotetask_quotation_status = doc.status
        lead.quotetask_quotation_amount = doc.grand_total
        db.commit()
        return {"ok": True, "synced": True, "status": doc.status, "doc_number": doc.doc_number, "amount": doc.grand_total}
    return {"ok": True, "synced": False, "message": "No quotation found for lead"}

@router.post("/{lead_id}/quotetask/create-quotation")
def create_lead_quotetask_quotation(
    lead_id: int,
    req: Optional[QuoteTaskQuotationCreateRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    ensure_lead_department_access(lead, current_user, db)

    # Business Development is a separate department with no quotation access.
    if user_is_bd(current_user, db):
        raise HTTPException(
            status_code=403,
            detail=(
                "Access denied: the Quotation module is not available to the "
                "Business Development department. Use Document Sign instead."
            ),
        )
    
    current_emp = get_employee_for_user(current_user, db)
    if current_user.role == "EMPLOYEE" and current_emp and lead.assigned_to != current_emp.id:
        raise HTTPException(status_code=403, detail="Access denied. You can only create quotations for leads assigned to you.")

    return sync_lead_waquote_status(lead_id=lead_id, db=db, current_user=current_user)

@router.post("/{lead_id}/quotetask/sync")
def sync_lead_quotetask_status(
    lead_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    return sync_lead_waquote_status(lead_id=lead_id, db=db, current_user=current_user)


@router.get("/{lead_id}/download-quotation")
def download_lead_quotation(
    lead_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    ensure_lead_department_access(lead, current_user, db)

    # Business Development is a separate department with no quotation access.
    if user_is_bd(current_user, db):
        raise HTTPException(
            status_code=403,
            detail=(
                "Access denied: the Quotation module is not available to the "
                "Business Development department. Use Document Sign instead."
            ),
        )

    current_emp = get_employee_for_user(current_user, db)
    norm_role = (current_user.role or "").strip().upper()
    if norm_role in ["SUPPORT_MANAGER", "SUPPORT_EXECUTIVE", "SUPPORT"]:
        raise HTTPException(status_code=403, detail="Access denied. Support team cannot access sales quotations.")
    if norm_role in ["SALES_EXECUTIVE", "EMPLOYEE", "SALES"]:
        if current_emp and lead.assigned_to and lead.assigned_to != current_emp.id:
            raise HTTPException(status_code=403, detail="Access denied. You can only download quotations for leads assigned to you.")
    elif norm_role in ["SALES_MANAGER", "SALES_LEAD", "MANAGER"]:
        from services.hierarchy_service import get_team_employee_ids_from_user
        team_ids = get_team_employee_ids_from_user(current_user, db)
        if current_emp and current_emp.id not in team_ids:
            team_ids.append(current_emp.id)
        if lead.assigned_to and lead.assigned_to not in team_ids:
            raise HTTPException(status_code=403, detail="Access denied. You can only download quotations for leads in your team.")

    from models.quotation import Quotation
    doc = db.query(Quotation).filter(Quotation.lead_id == lead.id, Quotation.doc_type == "quotation").order_by(desc(Quotation.created_at)).first()
    if not doc:
        doc = db.query(Quotation).filter(Quotation.lead_id == lead.id).order_by(desc(Quotation.created_at)).first()
    
    from services.pdf_service import generate_quotation_pdf, quotation_filename
    if doc:
        pdf_bytes = generate_quotation_pdf(doc)
        clean_num = (doc.doc_number or f"QT-{doc.id}").replace("/", "-").replace("\\", "-")
        issuer_source = doc
    else:
        amt = float(lead.quotetask_quotation_amount or 15000.0)
        sub = round(amt / 1.18, 2)
        snapshot = {
            "doc_number": f"CHN/QT/2627/{lead.id:04d}",
            "customer_name": lead.name,
            "company_name": lead.company,
            "phone": lead.phone,
            "email": lead.email,
            "subtotal": sub,
            "cgst": round((amt - sub) / 2.0, 2),
            "sgst": round((amt - sub) / 2.0, 2),
            "tax_total": round(amt - sub, 2),
            "grand_total": amt,
            "line_items": [{
                "description": lead.requirement_notes or "WAHRMS Business Subscription",
                "hsn": "998314",
                "qty": 1,
                "rate": sub,
                "gstRate": 0.18
            }],
            "terms_and_conditions": default_terms_for_category(getattr(lead, "product_category", None)),
            "prepared_by": (current_user.employee.name if getattr(current_user, 'employee', None) else current_user.username) or "Authorized Signatory"
        }
        pdf_bytes = generate_quotation_pdf(snapshot)
        clean_num = f"CHN-QT-2627-{lead.id:04d}"
        issuer_source = snapshot

    if isinstance(issuer_source, dict):
        issuer_fields = (
            issuer_source.get("company_id"),
            issuer_source.get("product_category"),
            issuer_source.get("logo_ref"),
        )
    else:
        issuer_fields = (
            getattr(issuer_source, "company_id", None),
            getattr(issuer_source, "product_category", None),
            getattr(issuer_source, "logo_ref", None),
        )
    filename = quotation_filename(*issuer_fields, f"Quotation_{clean_num}.pdf")
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Access-Control-Expose-Headers": "Content-Disposition",
            "X-Document-Type": "quotation"
        }
    )


@router.get("/{lead_id}/download-proforma")
def download_lead_proforma(
    lead_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    ensure_lead_department_access(lead, current_user, db)

    current_emp = get_employee_for_user(current_user, db)
    norm_role = (current_user.role or "").strip().upper()
    if norm_role in ["SUPPORT_MANAGER", "SUPPORT_EXECUTIVE", "SUPPORT"]:
        raise HTTPException(status_code=403, detail="Access denied. Support team cannot access sales quotations.")
    if norm_role in ["SALES_EXECUTIVE", "EMPLOYEE", "SALES"]:
        if current_emp and lead.assigned_to and lead.assigned_to != current_emp.id:
            raise HTTPException(status_code=403, detail="Access denied. You can only download quotations for leads assigned to you.")
    elif norm_role in ["SALES_MANAGER", "SALES_LEAD", "MANAGER"]:
        from services.hierarchy_service import get_team_employee_ids_from_user
        team_ids = get_team_employee_ids_from_user(current_user, db)
        if current_emp and current_emp.id not in team_ids:
            team_ids.append(current_emp.id)
        if lead.assigned_to and lead.assigned_to not in team_ids:
            raise HTTPException(status_code=403, detail="Access denied. You can only download quotations for leads in your team.")

    from models.quotation import Quotation
    doc = db.query(Quotation).filter(Quotation.lead_id == lead.id, Quotation.doc_type == "proforma").order_by(desc(Quotation.created_at)).first()
    if not doc:
        doc = db.query(Quotation).filter(Quotation.lead_id == lead.id).order_by(desc(Quotation.created_at)).first()
    
    from services.pdf_service import generate_proforma_pdf
    if doc:
        pdf_bytes = generate_proforma_pdf(doc)
        clean_num = (doc.doc_number or f"PI-{doc.id}").replace("/", "-").replace("\\", "-")
    else:
        amt = float(lead.quotetask_quotation_amount or 15000.0)
        sub = round(amt / 1.18, 2)
        snapshot = {
            "doc_number": f"CHN/PI/2627/{lead.id:04d}",
            "customer_name": lead.name,
            "company_name": lead.company,
            "phone": lead.phone,
            "email": lead.email,
            "subtotal": sub,
            "cgst": round((amt - sub) / 2.0, 2),
            "sgst": round((amt - sub) / 2.0, 2),
            "tax_total": round(amt - sub, 2),
            "grand_total": amt,
            "line_items": [{
                "description": lead.requirement_notes or "WAHRMS Business Subscription",
                "hsn": "998314",
                "qty": 1,
                "rate": sub,
                "gstRate": 0.18
            }],
            "prepared_by": (current_user.employee.name if getattr(current_user, 'employee', None) else current_user.username) or "Authorized Signatory"
        }
        pdf_bytes = generate_proforma_pdf(snapshot)
        clean_num = f"CHN-PI-2627-{lead.id:04d}"

    filename = f"Proforma_Invoice_{clean_num}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Document-Type": "proforma"
        }
    )


@router.get("/{lead_id}/download-invoice")
def download_lead_tax_invoice(
    lead_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Downloads official Tax Invoice PDF for a lead/deal.
    Available to Sales/Finance/Admin once an invoice has been issued.
    """
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    ensure_lead_department_access(lead, current_user, db)

    from models.quotation import Quotation
    doc = db.query(Quotation).filter(Quotation.lead_id == lead.id, Quotation.doc_type == "invoice").order_by(desc(Quotation.created_at)).first()
    if not doc:
        # Check if Finance Handoff has invoice details
        from models.workflow import FinanceHandoff
        handoff = db.query(FinanceHandoff).filter(FinanceHandoff.lead_id == lead.id).first()
        if handoff:
            if handoff.invoice_number:
                doc = db.query(Quotation).filter(Quotation.doc_number == handoff.invoice_number.strip()).first()
            handoff_is_paid = normalize_finance_status(handoff.status) == FINANCE_STATUS_PAID
            if not doc and (handoff_is_paid or handoff.invoice_number):
                invoice_num = handoff.invoice_number or f"CHN/INV/26/{handoff.id:04d}"
                paid_amt = float(handoff.paid_amount or handoff.final_amount or 0.0)
                sub_val = round(paid_amt / 1.18, 2)
                tax_val = round(paid_amt - sub_val, 2)
                cgst_val = round(tax_val / 2.0, 2)
                sgst_val = round(tax_val / 2.0, 2)

                line_items_data = handoff.products_services or [
                    {
                        "description": handoff.customer_requirements or "WAHRMS Business Solution Subscription",
                        "qty": 1,
                        "rate": paid_amt,
                        "amount": paid_amt
                    }
                ]

                doc = Quotation(
                    doc_type="invoice",
                    doc_number=invoice_num,
                    status="issued",
                    payment_status="paid" if handoff_is_paid else "unpaid",
                    lead_id=lead.id,
                    customer_id=handoff.customer_id,
                    customer_name=handoff.customer_name or lead.name or "Valued Client",
                    company_name=handoff.company_name or lead.company or "",
                    phone=handoff.phone or lead.phone or "",
                    email=handoff.email or lead.email or "",
                    address=handoff.address or getattr(lead, 'address', '') or "Chennai, Tamil Nadu",
                    state="Tamil Nadu",
                    state_code="33",
                    tax_mode="intra",
                    subtotal=sub_val,
                    cgst=cgst_val,
                    sgst=sgst_val,
                    igst=0.0,
                    tax_total=tax_val,
                    grand_total=paid_amt,
                    amount_paid=paid_amt if handoff_is_paid else 0.0,
                    line_items=line_items_data,
                    terms_and_conditions="1. Payment received and verified by Finance.\n2. Goods/Services supplied as per Purchase Order.\n3. Subject to Chennai jurisdiction.",
                    prepared_by=getattr(current_user, 'full_name', None) or getattr(current_user, 'name', None) or current_user.username or "Finance Department",
                    issue_date=handoff.payment_date or handoff.confirmed_at or handoff.created_at or datetime.utcnow()
                )
                db.add(doc)
                handoff.invoice_number = invoice_num
                handoff.invoice_url = f"/api/integrations/waquote/invoices/{invoice_num}/download"
                db.commit()
                db.refresh(doc)
    
    if not doc:
        raise HTTPException(
            status_code=404,
            detail="Official Tax Invoice has not yet been issued by Finance for this deal. Please verify with the Finance team."
        )

    from services.pdf_service import generate_tax_invoice_pdf
    pdf_bytes = generate_tax_invoice_pdf(doc)
    clean_num = (doc.doc_number or f"INV-{doc.id}").replace("/", "-").replace("\\", "-")
    filename = f"Tax_Invoice_{clean_num}.pdf"

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Document-Type": "invoice"
        }
    )

