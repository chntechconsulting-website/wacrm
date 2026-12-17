import asyncio
import logging
from datetime import datetime, timedelta
from typing import List, Optional, Tuple
from sqlalchemy.orm import Session
from sqlalchemy import or_, func, desc

from database import SessionLocal
from models.employee import Employee
from models.user import User
from models.lead import Lead, LeadAssignment, AutoAssignConfig
from models.activity import LeadActivity
from services.hierarchy_service import (
    ROLE_SALES_EXECUTIVE,
    ROLE_SALES_MANAGER,
    normalize_role,
)
from services.tenant_context import (
    distinct_tenant_ids,
    get_session_tenant,
    tenant_scope,
)
from utils.lead_status import STATUS_NEW, normalize_lead_status
from utils.timezone import get_ist_now

logger = logging.getLogger("lead_assignment")

# Employee.role stores the real system roles (SALES_EXECUTIVE, SALES_MANAGER),
# not the legacy EMPLOYEE/MANAGER labels used by the first Settings UI.
DEFAULT_ELIGIBLE_ROLES = f"{ROLE_SALES_EXECUTIVE},{ROLE_SALES_MANAGER}"

# Lead sources that belong to the WhatsApp channel. Ad enquiries are stored as
# WHATSAPP_ADS; normal inbox conversations as WHATSAPP.
WHATSAPP_LEAD_SOURCES = {"WHATSAPP", "WHATSAPP_ADS"}
WHATSAPP_AD_LEAD_SOURCE = "WHATSAPP_ADS"

# Sales statuses that must never receive a new owner. Lead.status is free-form,
# so historical spellings are listed for the SQL workload filter as well.
TERMINAL_STATUSES = [
    "CONVERTED",
    "CONVERTED_TO_SUPPORT",
    "CONVERTED TO SUPPORT",
    "CONVERTED-TO-SUPPORT",
    "WON",
    "CLOSED_WON",
    "CLOSED_LOST",
    "LOST",
    "NOT_INTERESTED",
    "NOT INTERESTED",
    "CANCELLED",
    "CANCELED",
    "REJECTED",
    "RNR",
    "JUNK",
    "PENDING_ONBOARDING",
    "ONBOARDING_IN_PROGRESS",
    "COMPLETED_ONBOARDING",
]
NON_ASSIGNABLE_STATUSES = {
    normalize_lead_status(status) for status in TERMINAL_STATUSES
}


def normalize_eligible_roles(raw_roles: Optional[str]) -> List[str]:
    """Return canonical Employee.role values from a comma-separated setting.

    Older configurations and the first Settings UI used ``EMPLOYEE`` and
    ``MANAGER``. ``normalize_role`` maps those aliases to the actual
    ``SALES_EXECUTIVE`` and ``SALES_MANAGER`` values stored on Employee, so a
    saved legacy configuration keeps working instead of silently matching
    nobody.
    """
    roles: List[str] = []
    for raw_role in (raw_roles or "").split(","):
        role = normalize_role(raw_role)
        if role and role not in roles:
            roles.append(role)
    if not roles:
        roles = [ROLE_SALES_EXECUTIVE, ROLE_SALES_MANAGER]
    return roles

def _new_auto_assign_config(db: Session) -> AutoAssignConfig:
    """Build a default config for the current tenant.

    The row id is left to the database so tenant configs can coexist. Existing
    installations keep their legacy id=1 CHN row, which the query still finds
    first because ``id`` is ordered ascending.
    """
    return AutoAssignConfig(
        enabled=True,
        waiting_time_minutes=60,
        assignment_method="LEAST_ASSIGNED",
        eligible_roles=DEFAULT_ELIGIBLE_ROLES,
        working_hours_enabled=False,
        working_hours_start="09:00",
        working_hours_end="18:00",
    )


def get_or_create_auto_assign_config(db: Session) -> AutoAssignConfig:
    """
    Retrieves or initializes the Auto Assignment Configuration from the database.
    """
    cfg = db.query(AutoAssignConfig).order_by(AutoAssignConfig.id.asc()).first()
    if not cfg:
        cfg = _new_auto_assign_config(db)
        db.add(cfg)
        db.commit()
        db.refresh(cfg)
        return cfg

    # Upgrade a legacy EMPLOYEE/MANAGER value once so the Settings UI and the
    # scheduler agree on the same real roles. Unknown custom roles are kept.
    normalized_roles = ",".join(normalize_eligible_roles(cfg.eligible_roles))
    if (cfg.eligible_roles or "") != normalized_roles:
        cfg.eligible_roles = normalized_roles
        db.commit()
        db.refresh(cfg)
    return cfg


def _get_auto_assign_config_without_commit(db: Session) -> AutoAssignConfig:
    """Load (or stage) the tenant config without ending the caller's transaction."""
    config = db.query(AutoAssignConfig).order_by(AutoAssignConfig.id.asc()).first()
    if not config:
        config = _new_auto_assign_config(db)
        db.add(config)
        db.flush()
    return config


def is_whatsapp_lead_source(source: Optional[str]) -> bool:
    """Return True for normal WhatsApp chats and Click-to-WhatsApp ad leads."""
    normalized = (source or "").strip().upper().replace(" ", "_")
    return normalized in WHATSAPP_LEAD_SOURCES


def is_whatsapp_ad_lead_source(source: Optional[str]) -> bool:
    """Return True only for Click-to-WhatsApp advertisement enquiries."""
    normalized = (source or "").strip().upper().replace(" ", "_")
    return normalized == WHATSAPP_AD_LEAD_SOURCE


def is_whatsapp_ad_lead(lead: Optional[Lead]) -> bool:
    """Return True when the lead's current or original source is an ad enquiry.

    A re-inquiry keeps the original ``source`` for provenance and records the
    new channel in ``latest_source``. Both are checked so an unassigned lead
    that re-enters through an ad is still restricted to manager-only routing.
    """
    return lead is not None and (
        is_whatsapp_ad_lead_source(lead.source)
        or is_whatsapp_ad_lead_source(getattr(lead, "latest_source", None))
    )


def is_manager_employee(employee: Optional[Employee]) -> bool:
    """Return True when the employee holds a Sales Manager role."""
    return (
        employee is not None
        and normalize_role(employee.role) == ROLE_SALES_MANAGER
    )


def get_whatsapp_lead_owner(
    db: Session, config: AutoAssignConfig
) -> Optional[Employee]:
    """Return the configured dedicated WhatsApp lead owner when usable.

    The owner is ignored when the employee is missing, inactive, or linked to a
    disabled user. Callers then fall back to the normal assignment strategy.
    """
    assignee_id = getattr(config, "whatsapp_assignee_id", None)
    if not assignee_id:
        return None

    employee = (
        db.query(Employee)
        .outerjoin(User, Employee.user_id == User.id)
        .filter(
            Employee.id == assignee_id,
            Employee.status == "ACTIVE",
            or_(Employee.user_id == None, User.is_active == True),
        )
        .first()
    )
    if employee is None:
        logger.warning(
            "Configured WhatsApp lead owner #%s is missing or inactive; "
            "falling back to the normal assignment strategy.",
            assignee_id,
        )
    return employee


def get_whatsapp_ads_lead_owner(
    db: Session, config: AutoAssignConfig
) -> Optional[Employee]:
    """Return the manager dedicated to Click-to-WhatsApp ad leads.

    Ad leads must never be auto-distributed to sales executives. The configured
    employee is therefore only used when they are an active Sales Manager; any
    other configuration leaves ad leads unassigned for manual assignment.
    """
    assignee_id = getattr(config, "whatsapp_ads_assignee_id", None)
    if not assignee_id:
        return None

    employee = (
        db.query(Employee)
        .outerjoin(User, Employee.user_id == User.id)
        .filter(
            Employee.id == assignee_id,
            Employee.status == "ACTIVE",
            or_(Employee.user_id == None, User.is_active == True),
        )
        .first()
    )
    if employee is None:
        logger.warning(
            "Configured WhatsApp Ads lead owner #%s is missing or inactive; "
            "ad leads will remain unassigned.",
            assignee_id,
        )
        return None
    if not is_manager_employee(employee):
        logger.warning(
            "Configured WhatsApp Ads lead owner #%s is not a Sales Manager; "
            "ad leads will remain unassigned.",
            assignee_id,
        )
        return None
    return employee


def get_eligible_employees(db: Session, config: AutoAssignConfig) -> List[Employee]:
    """
    Returns list of active, eligible employees who can receive auto-assigned leads.
    Filters by employee active status, linked user active status, and configured roles.
    """
    roles = set(normalize_eligible_roles(config.eligible_roles))

    employees = db.query(Employee).outerjoin(User, Employee.user_id == User.id)\
        .filter(Employee.status == "ACTIVE")\
        .filter(or_(Employee.user_id == None, User.is_active == True))\
        .all()

    # Compare canonical roles rather than raw strings so legacy aliases such as
    # EMPLOYEE/MANAGER and any mixed casing behave identically.
    return [
        employee for employee in employees
        if normalize_role(employee.role) in roles
    ]

def get_employee_workload(db: Session, employee_id: int) -> int:
    return db.query(Lead).filter(
        Lead.assigned_to == employee_id,
        ~Lead.status.in_(TERMINAL_STATUSES)
    ).count()

def get_last_assignment_time(db: Session, employee_id: int) -> datetime:
    last_assignment = db.query(LeadAssignment.assigned_at)\
        .filter(LeadAssignment.assigned_to == employee_id)\
        .order_by(desc(LeadAssignment.assigned_at))\
        .first()
    
    if last_assignment and last_assignment[0]:
        return last_assignment[0]
    return datetime.min

def select_eligible_assignee(db: Session, config: AutoAssignConfig) -> Optional[Employee]:
    """
    Selects the best eligible employee according to the configured assignment method:
    - LEAST_ASSIGNED: Workload balancing (lowest active lead count)
    - ROUND_ROBIN: Sequential order (least recently assigned)
    - HIERARCHICAL: Employee role priority first, then workload balancing
    """
    eligible = get_eligible_employees(db, config)
    if not eligible:
        logger.warning("No eligible active employees found for lead auto-assignment.")
        return None

    method = (config.assignment_method or "LEAST_ASSIGNED").upper()

    if method == "ROUND_ROBIN":
        # Primary: last_assigned_at ascending, Secondary: workload ascending
        eligible.sort(key=lambda emp: (get_last_assignment_time(db, emp.id), get_employee_workload(db, emp.id), emp.id))
    elif method == "HIERARCHICAL":
        # Role rank: Sales Executive (1), Manager/other (2), then workload
        role_rank = lambda emp: (
            1 if normalize_role(emp.role) == ROLE_SALES_EXECUTIVE else 2
        )
        eligible.sort(key=lambda emp: (role_rank(emp), get_employee_workload(db, emp.id), get_last_assignment_time(db, emp.id), emp.id))
    else:  # LEAST_ASSIGNED
        # Primary: workload ascending, Secondary: last_assigned_at ascending
        eligible.sort(key=lambda emp: (get_employee_workload(db, emp.id), get_last_assignment_time(db, emp.id), emp.id))

    return eligible[0]

def is_within_working_hours(config: AutoAssignConfig) -> bool:
    """
    Checks if current local time is within configured working hours.
    """
    if not config.working_hours_enabled:
        return True

    try:
        now_time = datetime.now().time()
        start_t = datetime.strptime(config.working_hours_start or "09:00", "%H:%M").time()
        end_t = datetime.strptime(config.working_hours_end or "18:00", "%H:%M").time()
        
        if start_t <= end_t:
            return start_t <= now_time <= end_t
        else: # Overnight shift (e.g. 22:00 to 06:00)
            return now_time >= start_t or now_time <= end_t
    except Exception as e:
        logger.error(f"Error evaluating working hours: {e}")
        return True

def _apply_assignment(
    db: Session,
    lead: Lead,
    assignee: Employee,
    notes: str,
    activity_description: str,
    assigned_by: Optional[int] = None,
) -> Employee:
    """Persist an automatic assignment and its timeline entries.

    The caller owns the transaction; this helper flushes but never commits.
    """
    now = datetime.utcnow()
    lead.assigned_to = assignee.id
    lead.assigned_by = assigned_by
    lead.assigned_at = now
    if normalize_lead_status(lead.status) in {"", STATUS_NEW}:
        lead.status = "ASSIGNED"

    db.add(
        LeadAssignment(
            lead_id=lead.id,
            assigned_to=assignee.id,
            assigned_by=assigned_by,
            assigned_at=now,
            assignment_method="AUTOMATIC",
            notes=notes,
        )
    )
    db.add(
        LeadActivity(
            lead_id=lead.id,
            performed_by=None,
            activity_type="AUTO_ASSIGNED",
            description=activity_description,
            created_at=now,
        )
    )
    db.flush()
    logger.info(
        "Immediately assigned Lead #%s (%s) to Employee #%s (%s).",
        lead.id,
        lead.name,
        assignee.id,
        assignee.name,
    )
    return assignee


def assign_whatsapp_lead_owner(
    db: Session,
    lead: Lead,
    notes: Optional[str] = None,
    assigned_by: Optional[int] = None,
) -> Optional[Employee]:
    """Assign a lead only when a dedicated WhatsApp lead owner is configured.

    Used by the real-time WhatsApp inbox. Unlike ``assign_lead_immediately``,
    this never falls back to the generic strategy, so existing inbox behaviour
    is unchanged when no dedicated owner has been selected.
    """
    if lead is None or lead.assigned_to or lead.import_batch_id:
        return None
    if is_whatsapp_ad_lead(lead):
        # Ad leads have their own manager-only routing rule. They must never
        # inherit the general WhatsApp owner, which may be an executive.
        return None

    config = _get_auto_assign_config_without_commit(db)
    owner = get_whatsapp_lead_owner(db, config)
    if owner is None:
        return None

    return _apply_assignment(
        db,
        lead,
        owner,
        notes=notes or (
            "Assigned immediately to the dedicated WhatsApp lead owner."
        ),
        activity_description=(
            f"System automatically assigned WhatsApp lead to {owner.name} "
            "(dedicated WhatsApp lead owner)"
        ),
        assigned_by=assigned_by,
    )


def assign_lead_immediately(
    db: Session,
    lead: Lead,
    notes: Optional[str] = None,
    assigned_by: Optional[int] = None,
) -> Optional[Employee]:
    """
    Assign one unassigned lead right away using the existing auto-assignment
    configuration (enabled flag, working hours, eligible roles and method).

    WhatsApp leads honour the dedicated WhatsApp lead owner first. That routing
    is intentional and therefore not blocked by the generic enabled flag or
    working-hours window. Click-to-WhatsApp ad leads are stricter: they are
    routed only to a manager (the dedicated Ads owner or a manager configured
    as the general WhatsApp owner). They are never auto-distributed to sales
    executives; without a manager owner they stay unassigned for manual
    assignment. Everything else uses the normal strategy.

    This exists so a real-time webhook (e.g. a Click-to-WhatsApp ad enquiry)
    can be routed without running the global pending-lead scheduler, which
    would touch every unassigned lead in the database.

    The caller owns the transaction: this helper flushes but never commits.
    Returns the selected employee, or None when assignment did not apply.
    """
    if lead is None or lead.assigned_to or lead.import_batch_id:
        # Bulk Excel imports are owned by the importing employee. They are
        # never eligible for automatic/round-robin assignment, even if a
        # legacy or corrupted row is missing its owner.
        return None

    config = _get_auto_assign_config_without_commit(db)

    if is_whatsapp_ad_lead(lead):
        ads_owner = get_whatsapp_ads_lead_owner(db, config)
        if ads_owner:
            return _apply_assignment(
                db,
                lead,
                ads_owner,
                notes=notes or (
                    "Assigned immediately to the dedicated WhatsApp Ads lead "
                    "manager on capture."
                ),
                activity_description=(
                    f"System automatically assigned WhatsApp Ad lead to "
                    f"{ads_owner.name} (dedicated WhatsApp Ads lead manager)"
                ),
                assigned_by=assigned_by,
            )

        # Backward compatibility: an installation that already routes all
        # WhatsApp leads to a manager can keep doing so for ad leads. If that
        # owner is not a manager, ad leads stay unassigned instead of being
        # handed to an executive.
        whatsapp_owner = get_whatsapp_lead_owner(db, config)
        if whatsapp_owner and is_manager_employee(whatsapp_owner):
            return _apply_assignment(
                db,
                lead,
                whatsapp_owner,
                notes=notes or (
                    "Assigned immediately to the dedicated WhatsApp lead owner "
                    "(manager) on capture."
                ),
                activity_description=(
                    f"System automatically assigned WhatsApp Ad lead to "
                    f"{whatsapp_owner.name} (dedicated WhatsApp lead owner)"
                ),
                assigned_by=assigned_by,
            )

        logger.info(
            "WhatsApp Ad Lead #%s left unassigned: no manager owner configured.",
            lead.id,
        )
        return None

    whatsapp_owner = (
        get_whatsapp_lead_owner(db, config)
        if is_whatsapp_lead_source(lead.source)
        else None
    )

    if whatsapp_owner:
        return _apply_assignment(
            db,
            lead,
            whatsapp_owner,
            notes=notes or (
                "Assigned immediately to the dedicated WhatsApp lead owner "
                "on capture."
            ),
            activity_description=(
                f"System automatically assigned WhatsApp lead to "
                f"{whatsapp_owner.name} (dedicated WhatsApp lead owner)"
            ),
            assigned_by=assigned_by,
        )

    if not config.enabled or not is_within_working_hours(config):
        return None

    assignee = select_eligible_assignee(db, config)
    if not assignee:
        logger.warning(
            "Could not immediately assign Lead #%s: no eligible employees.",
            lead.id,
        )
        return None

    return _apply_assignment(
        db,
        lead,
        assignee,
        notes=notes or (
            f"Auto-assigned immediately using {config.assignment_method} strategy."
        ),
        activity_description=(
            f"System automatically assigned lead to {assignee.name} "
            "on capture using the configured assignment strategy"
        ),
        assigned_by=assigned_by,
    )


def auto_assign_pending_leads(db: Session, override_timeout_minutes: Optional[int] = None) -> int:
    """
    Run auto-assignment for the current tenant, or for every tenant when called
    by the system scheduler.

    Per-tenant scoping is forced even while ``TENANT_ENFORCEMENT`` is rolling
    out, so one tenant's scheduler pass can never assign another tenant's leads
    or select another tenant's employees.
    """
    current_tenant = get_session_tenant(db)
    if current_tenant:
        return _auto_assign_pending_leads_for_tenant(
            db, override_timeout_minutes=override_timeout_minutes
        )

    assigned_count = 0
    tenant_ids = distinct_tenant_ids(db, Lead, AutoAssignConfig)
    for tenant_id in tenant_ids:
        with tenant_scope(db, tenant_id):
            assigned_count += _auto_assign_pending_leads_for_tenant(
                db, override_timeout_minutes=override_timeout_minutes
            )
    return assigned_count


def _auto_assign_pending_leads_for_tenant(
    db: Session,
    override_timeout_minutes: Optional[int] = None,
) -> int:
    """Assign pending leads belonging to the session's current tenant."""
    config = get_or_create_auto_assign_config(db)

    if not config.enabled:
        logger.debug("Auto lead assignment is currently disabled in Admin settings.")
        return 0

    if not is_within_working_hours(config):
        logger.debug("Current time is outside configured Working Hours. Skipping auto-assignment.")
        return 0

    waiting_mins = override_timeout_minutes if override_timeout_minutes is not None else config.waiting_time_minutes
    # Lead.created_at is written with get_ist_now(), so the waiting-time cutoff
    # must use the same clock. Using UTC here delayed every fresh lead by 5.5h.
    cutoff = get_ist_now() - timedelta(minutes=waiting_mins)

    unassigned_leads = db.query(Lead).filter(
        Lead.assigned_to == None,
        # Excel-imported leads belong to their importer for life. They must
        # never be auto-assigned, even if an old batch row lost its owner.
        Lead.import_batch_id == None,
        # Business Development leads are owned by the BD department only. A
        # Sales auto-assignment pass must never claim one, even if a legacy or
        # manually inserted row is missing its owner.
        or_(
            Lead.department_id.is_(None),
            Lead.department_id != "BUSINESS_DEVELOPMENT",
        ),
        Lead.created_at <= cutoff,
        ~Lead.status.in_(TERMINAL_STATUSES)
    ).order_by(Lead.created_at.asc()).all()

    # The SQL filter above cannot cover every historical spelling/casing; the
    # canonical check below makes sure closed leads are never re-opened by an
    # automatic assignment.
    unassigned_leads = [
        lead for lead in unassigned_leads
        if normalize_lead_status(lead.status) not in NON_ASSIGNABLE_STATUSES
    ]

    if not unassigned_leads:
        return 0

    assigned_count = 0
    now = datetime.utcnow()
    # Legacy WhatsApp leads may still be waiting in the unassigned queue. Route
    # those to the dedicated owner as well, so the rule also covers leads that
    # pre-date the setting or were inserted by another integration. Ad leads
    # are handled separately and never through the generic strategy.
    whatsapp_owner = get_whatsapp_lead_owner(db, config)
    whatsapp_ads_owner = get_whatsapp_ads_lead_owner(db, config)

    for lead in unassigned_leads:
        # Atomic lock/re-check: ensure lead is still unassigned
        target_lead = db.query(Lead).filter(
            Lead.id == lead.id,
            Lead.assigned_to == None,
            Lead.import_batch_id == None,
        ).first()
        if not target_lead:
            logger.info(f"Lead #{lead.id} was assigned manually or concurrently. Skipping auto-assignment.")
            continue

        use_whatsapp_owner = False
        use_whatsapp_ads_owner = False

        if is_whatsapp_ad_lead(target_lead):
            # Click-to-WhatsApp ad leads may only go to a manager. If none is
            # configured, keep them unassigned for manual manager assignment
            # rather than falling through to the executive round-robin.
            if whatsapp_ads_owner:
                assignee = whatsapp_ads_owner
                use_whatsapp_ads_owner = True
            elif whatsapp_owner and is_manager_employee(whatsapp_owner):
                assignee = whatsapp_owner
                use_whatsapp_owner = True
            else:
                logger.debug(
                    "WhatsApp Ad Lead #%s left unassigned: no manager owner configured.",
                    target_lead.id,
                )
                continue
        else:
            use_whatsapp_owner = bool(
                whatsapp_owner and is_whatsapp_lead_source(target_lead.source)
            )
            assignee = (
                whatsapp_owner
                if use_whatsapp_owner
                else select_eligible_assignee(db, config)
            )

        if not assignee:
            logger.warning(f"Could not auto-assign Lead #{lead.id}: No eligible employees available.")
            continue

        # Execute Auto-Assignment
        target_lead.assigned_to = assignee.id
        target_lead.assigned_by = None  # System auto-assignment
        target_lead.assigned_at = now

        if normalize_lead_status(target_lead.status) in {"", STATUS_NEW}:
            target_lead.status = "ASSIGNED"

        # Format waiting time label
        wait_label = f"{waiting_mins} mins" if waiting_mins < 60 else f"{waiting_mins // 60} hour(s)"

        assignment_notes = (
            "Auto-assigned to the dedicated WhatsApp Ads lead manager."
            if use_whatsapp_ads_owner
            else "Auto-assigned to the dedicated WhatsApp lead owner."
            if use_whatsapp_owner
            else f"Auto-assigned after {wait_label} timeout using {config.assignment_method} strategy."
        )
        activity_description = (
            f"System automatically assigned WhatsApp Ad lead to {assignee.name} "
            "(dedicated WhatsApp Ads lead manager)"
            if use_whatsapp_ads_owner
            else f"System automatically assigned WhatsApp lead to {assignee.name} "
            "(dedicated WhatsApp lead owner)"
            if use_whatsapp_owner
            else f"System automatically assigned lead to {assignee.name} after {wait_label} unassigned timeout"
        )

        # Log Assignment Record with AUTOMATIC method
        assignment_history = LeadAssignment(
            lead_id=target_lead.id,
            assigned_to=assignee.id,
            assigned_by=None,
            assigned_at=now,
            assignment_method="AUTOMATIC",
            notes=assignment_notes
        )
        db.add(assignment_history)

        # Log Activity Timeline
        activity = LeadActivity(
            lead_id=target_lead.id,
            performed_by=None,
            activity_type="AUTO_ASSIGNED",
            description=activity_description,
            created_at=now
        )
        db.add(activity)

        db.commit()
        assigned_count += 1
        logger.info(f"Auto-assigned Lead #{target_lead.id} ({target_lead.name}) to Employee #{assignee.id} ({assignee.name}).")

    return assigned_count

def _run_auto_assignment_once() -> int:
    db = SessionLocal()
    try:
        return auto_assign_pending_leads(db)
    finally:
        db.close()


async def start_auto_assignment_scheduler(interval_seconds: int = 60):
    """
    Async background task running in backend process.
    Periodically checks DB configuration and executes auto-assignment.
    """
    logger.info(f"Starting Dynamic Lead Auto-Assignment Background Scheduler (Check Interval: {interval_seconds}s).")
    while True:
        try:
            await asyncio.sleep(interval_seconds)
            # Keep the synchronous DB work off the event loop so a saturated
            # connection pool cannot freeze unrelated requests.
            assigned = await asyncio.to_thread(_run_auto_assignment_once)
            if assigned > 0:
                logger.info(f"Auto-assignment run complete. Assigned {assigned} leads.")
        except asyncio.CancelledError:
            logger.info("Lead Auto-Assignment background task cancelled.")
            break
        except Exception as e:
            logger.error(f"Error in lead auto-assignment background scheduler: {e}", exc_info=True)
