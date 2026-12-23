from fastapi import APIRouter, Depends, HTTPException, status, Query
from fastapi import status as http_status
from sqlalchemy.orm import Session
from sqlalchemy import desc, or_
from typing import List, Optional
from datetime import datetime, date, timedelta

from database import get_db
from models.user import User
from models.employee import Employee
from models.lead import Lead
from models.call_log import CallLog
from models.followup import Followup, FollowupHistory
from models.activity import LeadActivity

from schemas.followup import (
    FollowupCreate, 
    FollowupUpdate, 
    FollowupOut, 
    FollowupHistoryOut,
    FollowupSnoozeRequest, 
    FollowupReminderOut,
    FollowupCancelRequest,
    FollowupCompleteRequest,
    normalize_followup_type,
)
from services.auth import get_current_user
from services.call_interaction_service import get_authorized_call
from services.permission_service import (
    get_authorized_followup_employee_ids,
    is_support_lead_authorized,
)
from services.department_service import (
    apply_followup_department_filter,
    employee_department,
    parse_admin_department,
)
from services.followup_visibility_service import (
    FOLLOWUP_DEPARTMENTS,
    apply_followup_visibility_filter,
    build_followup_ownership,
)
from services.followup_reminder_owner_service import (
    apply_reminder_owner_filter,
    ensure_followup_reminder_notification,
    format_display_time,
    parse_followup_datetime,
    reminder_owner_employee_id,
    user_owns_followup_reminder,
)
from services.business_development_service import (
    apply_followup_department_scope,
    ensure_lead_department_access,
)
from services.hierarchy_service import (
    normalize_role,
    ROLE_ADMIN,
    ROLE_SALES_MANAGER,
    ROLE_SALES_LEAD,
    ROLE_SALES_EXECUTIVE,
    ROLE_SUPPORT_MANAGER,
    ROLE_SUPPORT_EXECUTIVE,
    DEPT_SUPPORT,
)

router = APIRouter(prefix="/followups", tags=["Followups"])

def get_employee_for_user(user: User, db: Session) -> Optional[Employee]:
    return db.query(Employee).filter(Employee.user_id == user.id).first()

def get_visible_followup(followup_id: int, db: Session, current_user: User) -> Followup:
    """
    Fetch a follow-up through the authenticated department/employee scope.

    A record outside the caller's scope is reported as 403 (not 404) when it
    exists, so URL tampering cannot be used to probe or access another
    department's follow-ups.
    """
    visible = apply_followup_visibility_filter(
        db.query(Followup).filter(Followup.id == followup_id),
        current_user,
        db,
    ).first()
    if visible:
        return visible

    exists = db.query(Followup.id).filter(Followup.id == followup_id).first()
    if exists:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied. This follow-up belongs to another department or team.",
        )
    raise HTTPException(status_code=404, detail="Follow-up not found")

def build_followup_out(f: Followup) -> FollowupOut:
    return FollowupOut(
        id=f.id,
        lead_id=f.lead_id,
        call_id=getattr(f, "call_id", None),
        lead_name=f.lead.name if f.lead else f"Lead #{f.lead_id}",
        lead_phone=f.lead.phone if f.lead else "-",
        assigned_to=f.assigned_to,
        assigned_employee_name=f.assigned_employee.name if f.assigned_employee else "-",
        followup_date=f.followup_date,
        followup_time=f.followup_time,
        notes=f.notes,
        priority=f.priority,
        followup_type=getattr(f, "followup_type", None) or "CALL",
        status=f.status,
        created_by=f.created_by,
        created_by_name=(
            f.creator_employee.name if f.creator_employee else None
        ),
        reminder_owner_id=reminder_owner_employee_id(f),
        reminder_owner_name=(
            f.reminder_owner_employee.name
            if getattr(f, "reminder_owner_employee", None)
            else f.creator_employee.name
            if getattr(f, "creator_employee", None)
            else f.assigned_employee.name
            if getattr(f, "assigned_employee", None)
            else None
        ),
        effective_status=(
            "Overdue"
            if f.status == "Pending" and f.followup_date < date.today()
            else f.status
        ),
        creator_department=f.creator_department,
        assigned_department=f.assigned_department,
        owner_department=f.owner_department,
        completed_at=getattr(f, "completed_at", None),
        completed_by=getattr(f, "completed_by", None),
        completed_by_name=(
            f.completed_by_employee.name
            if getattr(f, "completed_by_employee", None)
            else None
        ),
        cancelled_at=getattr(f, "cancelled_at", None),
        cancelled_by=getattr(f, "cancelled_by", None),
        cancelled_by_name=(
            f.cancelled_by_employee.name
            if getattr(f, "cancelled_by_employee", None)
            else None
        ),
        cancel_reason=getattr(f, "cancel_reason", None),
        created_at=f.created_at,
        reminder_sent=getattr(f, 'reminder_sent', False),
        reminder_dismissed=getattr(f, 'reminder_dismissed', False)
    )

def get_team_employee_ids(manager_emp_id: int, db: Session) -> List[int]:
    team = db.query(Employee).filter(Employee.manager_id == manager_emp_id).all()
    return [e.id for e in team] + [manager_emp_id]


def record_followup_history(
    db: Session,
    followup: Followup,
    action: str,
    changed_by: Optional[int],
    previous: Optional[dict] = None,
) -> FollowupHistory:
    """Append an audit row for every scheduling/status mutation."""
    previous = previous or {}
    history = FollowupHistory(
        followup_id=followup.id,
        action=action,
        previous_date=previous.get("followup_date"),
        new_date=followup.followup_date,
        previous_time=previous.get("followup_time"),
        new_time=followup.followup_time,
        previous_status=previous.get("status"),
        new_status=followup.status,
        previous_priority=previous.get("priority"),
        new_priority=followup.priority,
        previous_notes=previous.get("notes"),
        new_notes=followup.notes,
        changed_by=changed_by,
    )
    db.add(history)
    return history

# ==============================================================================
# REMINDER ENDPOINTS (1-Hour Automatic Reminder with Snooze and Dismiss)
# ==============================================================================

@router.get("/reminders/active", response_model=List[FollowupReminderOut])
@router.get("/active-reminders", response_model=List[FollowupReminderOut])
def get_active_reminders(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Fetch active 1-hour reminders created by the authenticated employee.

    Reminder delivery is creator-only. A manager or Admin monitoring the
    Follow-ups module never consumes, snoozes, or dismisses another employee's
    reminder, and simply viewing team records does not mark reminders as sent.
    """
    current_emp = get_employee_for_user(current_user, db)
    if not current_emp:
        return []

    query = db.query(Followup).join(Lead, Followup.lead_id == Lead.id).filter(
        Followup.status == "Pending",
        Followup.reminder_dismissed == False
    )
    query = apply_reminder_owner_filter(query, current_emp.id)
    query = apply_followup_department_scope(query, current_user, db)

    pending_followups = query.all()
    active_reminders: List[FollowupReminderOut] = []
    now = datetime.now()
    changed = False

    for f in pending_followups:
        scheduled_dt = parse_followup_datetime(f.followup_date, f.followup_time)
        if not scheduled_dt:
            continue

        # Check if currently snoozed
        if f.snoozed_until and now < f.snoozed_until:
            continue

        # Trigger exactly 1 hour before scheduled time:
        # reminder_window_start = scheduled_dt - 1 hour
        reminder_window_start = scheduled_dt - timedelta(hours=1)

        # Active if now >= 1 hour before scheduled time, up to 24 hours past scheduled time
        if reminder_window_start <= now <= (scheduled_dt + timedelta(hours=24)):
            # Only the creator reaches this queue, so arming the reminder here
            # can never suppress another employee's notification.
            if not f.reminder_sent:
                f.reminder_sent = True
                f.reminder_sent_at = now
                if f.reminder_owner_id is None:
                    f.reminder_owner_id = current_emp.id
                ensure_followup_reminder_notification(db, f, current_user, now=now)
                changed = True

            active_reminders.append(
                FollowupReminderOut(
                    id=f.id,
                    lead_id=f.lead_id,
                    lead_name=f.lead.name if f.lead else f"Lead #{f.lead_id}",
                    lead_phone=f.lead.phone if f.lead else "-",
                    followup_date=str(f.followup_date),
                    followup_time=f.followup_time,
                    scheduled_datetime=scheduled_dt.isoformat(),
                    display_time=format_display_time(f.followup_date, f.followup_time),
                    notes=f.notes,
                    priority=f.priority,
                    followup_type=getattr(f, "followup_type", None) or "CALL",
                    status=f.status,
                    call_id=getattr(f, "call_id", None),
                    assigned_to=f.assigned_to,
                    assigned_employee_name=f.assigned_employee.name if f.assigned_employee else "-",
                    created_by=f.created_by,
                    created_by_name=(
                        f.creator_employee.name if f.creator_employee else None
                    ),
                    reminder_owner_id=reminder_owner_employee_id(f),
                    reminder_owner_name=(
                        f.reminder_owner_employee.name
                        if getattr(f, "reminder_owner_employee", None)
                        else f.creator_employee.name
                        if getattr(f, "creator_employee", None)
                        else None
                    ),
                    reminder_sent=f.reminder_sent,
                    snoozed_until=f.snoozed_until,
                    reminder_dismissed=f.reminder_dismissed
                )
            )

    if changed:
        db.commit()

    return active_reminders


@router.post("/{followup_id}/snooze")
def snooze_followup_reminder(
    followup_id: int,
    snooze_req: FollowupSnoozeRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Snooze an active reminder for 10, 15, or 30 minutes without modifying the actual follow-up.
    Only the employee who created the follow-up owns its reminder controls.
    """
    f = get_visible_followup(followup_id, db, current_user)
    if not user_owns_followup_reminder(db, f, current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the follow-up creator can snooze this reminder.",
        )

    mins = snooze_req.minutes if snooze_req.minutes > 0 else 15
    f.snoozed_until = datetime.now() + timedelta(minutes=mins)
    f.reminder_dismissed = False
    db.commit()

    return {
        "success": True,
        "message": f"Reminder snoozed for {mins} minutes",
        "snoozed_until": f.snoozed_until.isoformat()
    }


@router.post("/{followup_id}/dismiss-reminder")
def dismiss_followup_reminder(
    followup_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Dismiss the reminder popup without modifying or deleting the underlying follow-up.
    Only the creator can dismiss its reminder; manager/admin views never suppress
    the creator's notification.
    """
    f = get_visible_followup(followup_id, db, current_user)
    if not user_owns_followup_reminder(db, f, current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the follow-up creator can dismiss this reminder.",
        )

    f.reminder_dismissed = True
    db.commit()

    return {
        "success": True,
        "message": "Follow-up reminder dismissed successfully"
    }


# ==============================================================================
# STANDARD CRUD ENDPOINTS
# ==============================================================================

@router.get("")
@router.get("/", response_model=List[FollowupOut])
def list_followups(
    status_filter: Optional[str] = None,
    status: Optional[str] = None,
    priority_filter: Optional[str] = None,
    priority: Optional[str] = None,
    date_filter: Optional[str] = None,
    search: Optional[str] = None,
    lead_id: Optional[int] = None,
    call_id: Optional[int] = None,
    followup_type: Optional[str] = None,
    type_filter: Optional[str] = None,
    assigned_to_filter: Optional[int] = None,
    assigned_to: Optional[int] = None,
    department: Optional[str] = None,
    upcoming_only: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    query = db.query(Followup).join(Lead, Followup.lead_id == Lead.id)
    query = apply_followup_visibility_filter(query, current_user, db)

    # Admin-only department filter. Non-admins are already locked to their own
    # department by the visibility helper above and cannot opt into other data.
    if department is not None and str(department).strip():
        if normalize_role(current_user.role) != ROLE_ADMIN:
            raise HTTPException(
                status_code=http_status.HTTP_403_FORBIDDEN,
                detail="Access denied: Department filtering is available to Administrators only.",
            )
        try:
            department_scope = parse_admin_department(department)
        except ValueError as exc:
            raise HTTPException(
                status_code=http_status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
        if department_scope:
            query = apply_followup_department_filter(query, db, department_scope)

    eff_assigned_to = assigned_to_filter if assigned_to_filter is not None else assigned_to
    if eff_assigned_to:
        query = query.filter(Followup.assigned_to == eff_assigned_to)

    if lead_id:
        query = query.filter(Followup.lead_id == lead_id)
    if call_id:
        query = query.filter(Followup.call_id == call_id)

    eff_type = type_filter or followup_type
    if eff_type and str(eff_type).strip().upper() != "ALL":
        try:
            query = query.filter(
                Followup.followup_type == normalize_followup_type(eff_type)
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=http_status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc

    eff_status = status_filter or status
    if eff_status and eff_status.upper() != "ALL":
        query = query.filter(Followup.status == eff_status)

    eff_priority = priority_filter or priority
    if eff_priority and eff_priority.upper() != "ALL":
        query = query.filter(Followup.priority == eff_priority)

    if upcoming_only:
        today = date.today()
        query = query.filter(Followup.followup_date >= today, Followup.status == "Pending")

    if date_filter and date_filter.upper() != "ALL":
        today = date.today()
        df = date_filter.strip().lower()
        if df == "today":
            # "Due today" means work that is still open. Completed/cancelled
            # rows are available through the status filter or date picker.
            query = query.filter(
                Followup.followup_date == today,
                Followup.status == "Pending",
            )
        elif df == "upcoming":
            query = query.filter(Followup.followup_date >= today, Followup.status == "Pending")
        elif df == "overdue":
            query = query.filter(Followup.followup_date < today, Followup.status == "Pending")
        elif df == "completed":
            query = query.filter(Followup.status == "Completed")
        else:
            try:
                target_d = datetime.strptime(date_filter.strip(), "%Y-%m-%d").date()
                query = query.filter(Followup.followup_date == target_d)
            except Exception:
                pass

    if search:
        search_fmt = f"%{search.strip()}%"
        query = query.filter(
            or_(
                Lead.name.ilike(search_fmt),
                Lead.phone.ilike(search_fmt),
                Lead.company.ilike(search_fmt),
                Followup.notes.ilike(search_fmt)
            )
        )

    followups = query.order_by(Followup.followup_date.asc()).all()
    return [build_followup_out(f) for f in followups]


@router.get("/{followup_id}", response_model=FollowupOut)
def get_followup(
    followup_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    f = get_visible_followup(followup_id, db, current_user)

    return build_followup_out(f)


@router.get("/{followup_id}/history", response_model=List[FollowupHistoryOut])
def get_followup_history(
    followup_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    f = get_visible_followup(followup_id, db, current_user)
    rows = (
        db.query(FollowupHistory)
        .filter(FollowupHistory.followup_id == f.id)
        .order_by(FollowupHistory.changed_at.asc(), FollowupHistory.id.asc())
        .all()
    )
    employee_ids = {row.changed_by for row in rows if row.changed_by}
    names = {}
    if employee_ids:
        names = {
            emp_id: name
            for emp_id, name in db.query(Employee.id, Employee.name)
            .filter(Employee.id.in_(employee_ids))
            .all()
        }
    return [
        FollowupHistoryOut(
            id=row.id,
            followup_id=row.followup_id,
            action=row.action,
            previous_date=row.previous_date,
            new_date=row.new_date,
            previous_time=row.previous_time,
            new_time=row.new_time,
            previous_status=row.previous_status,
            new_status=row.new_status,
            previous_priority=row.previous_priority,
            new_priority=row.new_priority,
            previous_notes=row.previous_notes,
            new_notes=row.new_notes,
            changed_by=row.changed_by,
            changed_by_name=names.get(row.changed_by) or "System",
            changed_at=row.changed_at,
        )
        for row in rows
    ]


def _followup_snapshot(f: Followup) -> dict:
    return {
        "followup_date": f.followup_date,
        "followup_time": f.followup_time,
        "status": f.status,
        "priority": f.priority,
        "notes": f.notes,
    }


@router.post("/{followup_id}/complete", response_model=FollowupOut)
def complete_followup(
    followup_id: int,
    payload: Optional[FollowupCompleteRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    f = get_visible_followup(followup_id, db, current_user)
    if f.status == "Completed":
        return build_followup_out(f)
    if f.status == "Cancelled":
        raise HTTPException(
            status_code=http_status.HTTP_400_BAD_REQUEST,
            detail="A cancelled follow-up cannot be completed. Reschedule it first.",
        )

    current_emp = get_employee_for_user(current_user, db)
    emp_id = current_emp.id if current_emp else None
    previous = _followup_snapshot(f)

    f.status = "Completed"
    f.completed_at = datetime.utcnow()
    f.completed_by = emp_id
    f.cancelled_at = None
    f.cancelled_by = None
    f.cancel_reason = None
    f.reminder_dismissed = True
    if payload and payload.notes:
        f.notes = payload.notes

    record_followup_history(db, f, "COMPLETED", emp_id, previous=previous)
    db.add(LeadActivity(
        lead_id=f.lead_id,
        performed_by=emp_id,
        activity_type="FOLLOW_UP_COMPLETED",
        description=f"Follow-up completed by {current_emp.name if current_emp else current_user.username}.",
        created_at=datetime.utcnow(),
    ))
    db.commit()
    db.refresh(f)
    return build_followup_out(f)


@router.post("/{followup_id}/cancel", response_model=FollowupOut)
def cancel_followup(
    followup_id: int,
    payload: Optional[FollowupCancelRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    f = get_visible_followup(followup_id, db, current_user)
    if f.status == "Cancelled":
        return build_followup_out(f)
    if f.status == "Completed":
        raise HTTPException(
            status_code=http_status.HTTP_400_BAD_REQUEST,
            detail="A completed follow-up cannot be cancelled.",
        )

    current_emp = get_employee_for_user(current_user, db)
    emp_id = current_emp.id if current_emp else None
    previous = _followup_snapshot(f)
    reason = (payload.reason if payload and payload.reason else "").strip() or None

    f.status = "Cancelled"
    f.cancelled_at = datetime.utcnow()
    f.cancelled_by = emp_id
    f.cancel_reason = reason
    f.completed_at = None
    f.completed_by = None
    f.reminder_dismissed = True

    record_followup_history(db, f, "CANCELLED", emp_id, previous=previous)
    db.add(LeadActivity(
        lead_id=f.lead_id,
        performed_by=emp_id,
        activity_type="FOLLOW_UP_CANCELLED",
        description=(
            f"Follow-up cancelled by {current_emp.name if current_emp else current_user.username}"
            + (f". Reason: {reason}" if reason else ".")
        ),
        created_at=datetime.utcnow(),
    ))
    db.commit()
    db.refresh(f)
    return build_followup_out(f)


@router.post("/{followup_id}/reschedule", response_model=FollowupOut)
def reschedule_followup(
    followup_id: int,
    f_in: FollowupUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    if f_in.followup_date is None:
        raise HTTPException(
            status_code=http_status.HTTP_400_BAD_REQUEST,
            detail="A new follow-up date is required to reschedule.",
        )
    # The standard update path already enforces visibility/assignment rules and
    # records RESCHEDULED history when the date/time changes.
    f_in.status = "Pending"
    return update_followup(followup_id, f_in, db, current_user)


@router.post("", response_model=FollowupOut, status_code=status.HTTP_201_CREATED)
@router.post("/", response_model=FollowupOut, status_code=status.HTTP_201_CREATED)
def create_followup(
    f_in: FollowupCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    lead = db.query(Lead).filter(Lead.id == f_in.lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    ensure_lead_department_access(lead, current_user, db)

    linked_call = None
    if f_in.call_id is not None:
        linked_call = get_authorized_call(f_in.call_id, db, current_user)
        if linked_call.lead_id is not None and linked_call.lead_id != lead.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The selected call belongs to a different lead.",
            )
        if linked_call.lead_id is None:
            # Persist the explicit link so lead notes/follow-ups remain
            # discoverable from the call history after this request.
            linked_call.lead_id = lead.id

    current_emp = get_employee_for_user(current_user, db)
    creator_id = current_emp.id if current_emp else None
    creator_name = current_emp.name if current_emp else current_user.username

    norm_role = normalize_role(current_user.role)
    authorized_emp_ids = get_authorized_followup_employee_ids(current_user, db)
    actor_department = employee_department(current_emp)

    if norm_role != ROLE_ADMIN and not current_emp:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied. No employee profile found for user."
        )

    # 1. Executive role authorization check
    if norm_role in [ROLE_SALES_EXECUTIVE, ROLE_SUPPORT_EXECUTIVE]:
        if norm_role == ROLE_SUPPORT_EXECUTIVE:
            # Support ownership is the Support handover/team scope, not the
            # Sales lead owner. A won deal can still carry the Sales employee in
            # ``lead.assigned_to`` while Support owns the customer.
            if not is_support_lead_authorized(lead, current_user, db):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Access denied. You can only schedule followups for Support customers assigned to you."
                )
        elif lead.assigned_to and lead.assigned_to != current_emp.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied. You can only schedule followups for leads assigned to you."
            )
        target_assigned_to = current_emp.id
    # 2. Manager role authorization check
    elif norm_role in [ROLE_SALES_MANAGER, ROLE_SALES_LEAD, ROLE_SUPPORT_MANAGER, "MANAGER"]:
        if norm_role == ROLE_SUPPORT_MANAGER and not is_support_lead_authorized(
            lead, current_user, db
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied. You can only schedule followups for customers in your Support team."
            )
        if (
            norm_role != ROLE_SUPPORT_MANAGER
            and authorized_emp_ids is not None
            and lead.assigned_to
            and lead.assigned_to not in authorized_emp_ids
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied. You can only schedule followups for leads in your department/team."
            )
        # Never default a Support manager's new follow-up to a Sales lead owner
        # (or vice versa). Only inherit the lead owner when they are already in
        # the creator's authorised department/team; otherwise own it as self.
        default_assignee = f_in.assigned_to
        if default_assignee is None:
            if (
                lead.assigned_to
                and authorized_emp_ids is not None
                and lead.assigned_to in authorized_emp_ids
            ):
                default_assignee = lead.assigned_to
            else:
                default_assignee = current_emp.id
        target_assigned_to = default_assignee
        if authorized_emp_ids is not None and target_assigned_to not in authorized_emp_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Cannot assign follow-up to an employee outside your authorized department/team."
            )
    else:  # ADMIN
        target_assigned_to = f_in.assigned_to or lead.assigned_to or creator_id
        if not target_assigned_to:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="An assigned employee is required to create a follow-up."
            )

    target_employee = (
        db.query(Employee).filter(Employee.id == target_assigned_to).first()
        if target_assigned_to
        else None
    )
    if not target_employee:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Assigned employee was not found.",
        )

    # Non-Admin follow-ups cannot cross department boundaries, regardless of
    # what the frontend submits in assigned_to.
    target_department = employee_department(target_employee)
    if norm_role != ROLE_ADMIN and target_department != actor_department:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Follow-ups cannot be assigned across Sales and Support departments.",
        )

    ownership = build_followup_ownership(current_emp, target_employee)

    # Always create a new record. Reusing or deleting another pending follow-up
    # would overwrite historical ownership (especially during Sales -> Support
    # handover) and would delete existing customer follow-ups.
    followup_record = Followup(
        lead_id=f_in.lead_id,
        call_id=f_in.call_id,
        assigned_to=target_assigned_to,
        followup_date=f_in.followup_date,
        followup_time=f_in.followup_time or "10:00 AM",
        notes=f_in.notes,
        priority=f_in.priority or "MEDIUM",
        followup_type=f_in.followup_type or "CALL",
        status=f_in.status or "Pending",
        created_by=creator_id,
        # Reminder ownership is resolved once, from the authenticated creator.
        # Later views, assignments or manager monitoring never change it.
        reminder_owner_id=creator_id,
        creator_department=ownership["creator_department"],
        assigned_department=ownership["assigned_department"],
        owner_department=ownership["owner_department"],
        reminder_sent=False,
        reminder_dismissed=False
    )
    db.add(followup_record)
    db.flush()
    record_followup_history(
        db,
        followup_record,
        "CREATED",
        creator_id,
        previous={
            "followup_date": None,
            "followup_time": None,
            "status": None,
            "priority": None,
            "notes": None,
        },
    )

    # Support follow-ups must never rewrite the Sales-owned lead status,
    # follow-up date or time. A converted/WON deal's Sales record stays intact
    # while Support schedules and completes its own follow-up record.
    if actor_department != DEPT_SUPPORT:
        lead.status = "FOLLOW-UP"
        lead.followup_date = f_in.followup_date
        lead.followup_time = f_in.followup_time or "10:00 AM"

    db.commit()
    db.refresh(followup_record)

    # Log Activity in lead timeline
    activity = LeadActivity(
        lead_id=lead.id,
        performed_by=creator_id,
        activity_type="FOLLOW_UP_SCHEDULED",
        description=f"Follow-up scheduled for {f_in.followup_date} ({f_in.priority} Priority) by {creator_name}. Notes: {f_in.notes or 'None'}",
        created_at=datetime.utcnow()
    )
    db.add(activity)
    db.commit()

    return build_followup_out(followup_record)

@router.put("/{followup_id}", response_model=FollowupOut)
def update_followup(
    followup_id: int,
    f_in: FollowupUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    f = get_visible_followup(followup_id, db, current_user)

    current_emp = get_employee_for_user(current_user, db)
    emp_id = current_emp.id if current_emp else None
    emp_name = current_emp.name if current_emp else current_user.username
    norm_role = normalize_role(current_user.role)
    authorized_emp_ids = get_authorized_followup_employee_ids(current_user, db)
    actor_department = employee_department(current_emp)

    # ROLE-BASED ACCESS CONTROL FOR UPDATE
    target_assigned_to = None
    target_employee = None
    if f_in.assigned_to is not None:
        if norm_role in [ROLE_SALES_EXECUTIVE, ROLE_SUPPORT_EXECUTIVE]:
            # Executives cannot reassign follow-ups.
            target_assigned_to = None
        elif norm_role == ROLE_ADMIN:
            target_assigned_to = f_in.assigned_to
        else:
            if authorized_emp_ids is not None and f_in.assigned_to not in authorized_emp_ids:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Cannot assign follow-up to an employee outside your authorized department/team."
                )
            target_assigned_to = f_in.assigned_to

        if target_assigned_to is not None:
            target_employee = (
                db.query(Employee)
                .filter(Employee.id == target_assigned_to)
                .first()
            )
            if not target_employee:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Assigned employee was not found.",
                )
            target_department = employee_department(target_employee)
            if norm_role != ROLE_ADMIN and target_department != actor_department:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Follow-ups cannot be assigned across Sales and Support departments.",
                )
            # Ownership is immutable after creation. Reassigning across
            # functional departments would leave the record owned by one
            # department while being assigned to another, making it invisible
            # to its assignee.
            if f.owner_department and target_department != f.owner_department:
                if (
                    f.owner_department in FOLLOWUP_DEPARTMENTS
                    or norm_role != ROLE_ADMIN
                ):
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Follow-up ownership cannot be transferred across departments. Create a new follow-up in the target department.",
                    )
            # Records without a functional department owner (for example,
            # Administration-created records) can be adopted into Sales/Support
            # explicitly. Any existing Sales/Support ownership is never moved.
            if (
                target_department in FOLLOWUP_DEPARTMENTS
                and f.owner_department not in FOLLOWUP_DEPARTMENTS
            ):
                f.owner_department = target_department

    old_status = f.status
    previous_snapshot = {
        "followup_date": f.followup_date,
        "followup_time": f.followup_time,
        "status": f.status,
        "priority": f.priority,
        "notes": f.notes,
    }
    date_changed = (f_in.followup_date is not None and f_in.followup_date != f.followup_date) or \
                   (f_in.followup_time is not None and f_in.followup_time != f.followup_time)

    if f_in.followup_date is not None: f.followup_date = f_in.followup_date
    if f_in.followup_time is not None: f.followup_time = f_in.followup_time
    if f_in.notes is not None: f.notes = f_in.notes
    if f_in.priority is not None: f.priority = f_in.priority
    if f_in.followup_type is not None: f.followup_type = f_in.followup_type
    if f_in.status is not None: f.status = f_in.status
    if target_assigned_to is not None:
        f.assigned_to = target_assigned_to
        # Assignment snapshot moves with the assignment, but owner_department
        # and creator_department remain immutable historical ownership.
        f.assigned_department = employee_department(target_employee)

    # If scheduled date/time changed, reset reminder state for the new schedule
    if date_changed:
        f.reminder_sent = False
        f.reminder_sent_at = None
        f.snoozed_until = None
        f.reminder_dismissed = False

    # Completion / cancellation audit columns follow the status transition.
    if f.status == "Completed" and old_status != "Completed":
        f.completed_at = datetime.utcnow()
        f.completed_by = emp_id
        f.cancelled_at = None
        f.cancelled_by = None
        f.cancel_reason = None
    elif f.status == "Cancelled" and old_status != "Cancelled":
        f.cancelled_at = datetime.utcnow()
        f.cancelled_by = emp_id
        f.cancel_reason = f_in.cancel_reason or f.cancel_reason
        f.completed_at = None
        f.completed_by = None
    elif f.status == "Pending" and old_status in ("Completed", "Cancelled"):
        f.completed_at = None
        f.completed_by = None
        f.cancelled_at = None
        f.cancelled_by = None
        f.cancel_reason = None

    # If completed or cancelled, dismiss reminder
    if f.status in ["Completed", "Cancelled"]:
        f.reminder_dismissed = True

    history_action = "UPDATED"
    if f.status != old_status:
        if f.status == "Completed":
            history_action = "COMPLETED"
        elif f.status == "Cancelled":
            history_action = "CANCELLED"
        else:
            history_action = "REOPENED"
    elif date_changed:
        history_action = "RESCHEDULED"

    record_followup_history(
        db, f, history_action, emp_id, previous=previous_snapshot
    )

    if f_in.status and f_in.status != old_status:
        activity = LeadActivity(
            lead_id=f.lead_id,
            performed_by=emp_id,
            activity_type="FOLLOW_UP_UPDATED",
            description=f"Follow-up status changed {old_status} → {f_in.status} by {emp_name}",
            created_at=datetime.utcnow()
        )
        db.add(activity)

    db.commit()
    db.refresh(f)
    return build_followup_out(f)

@router.delete("/{followup_id}")
def delete_followup(
    followup_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    from services.delete_request_service import handle_entity_deletion
    f = get_visible_followup(followup_id, db, current_user)

    lead_title = f.lead.name if f.lead else f"Lead #{f.lead_id}"

    def do_delete():
        db.delete(f)
        db.commit()

    return handle_entity_deletion(
        db=db,
        current_user=current_user,
        entity_type="FOLLOWUP",
        entity_id=f.id,
        entity_name=f"Followup for {lead_title} ({f.followup_date})",
        delete_fn=do_delete
    )
