from datetime import datetime
from typing import Optional

from sqlalchemy import desc, func, or_
from sqlalchemy.orm import Session

from models.call_log import CallLog
from models.employee import Employee
from models.followup import Followup
from models.lead import Lead
from models.notification import Notification
from models.user import User
from services.followup_reminder_owner_service import get_reminder_owner_user
from services.business_development_service import (
    DEPT_BD,
    bd_lead_clause,
    can_access_bd,
    get_bd_employee_ids,
    non_bd_lead_clause,
    user_is_bd,
)


def create_notification(
    db: Session,
    user_id: int,
    title: str,
    message: str,
    notification_type: str = "GENERAL",
    link_url: Optional[str] = None
) -> Notification:
    """
    Creates and persists a real notification for a user.
    """
    notif = Notification(
        user_id=user_id,
        title=title,
        message=message,
        notification_type=notification_type,
        link_url=link_url,
        is_read=False,
        created_at=datetime.utcnow()
    )
    db.add(notif)
    db.commit()
    db.refresh(notif)
    return notif


def _can_receive_event(db: Session, user: Optional[User], is_bd_event: bool) -> bool:
    """Department check for one notification recipient.

    BD events reach only BD users and the explicitly granted BD admin. Normal
    events reach everyone except pure BD users, so a BD employee can never
    receive Sales/Support names and vice versa.
    """
    if not user:
        return False
    if is_bd_event:
        return can_access_bd(user, db)
    return not user_is_bd(user, db)


def _admin_user_ids(db: Session, is_bd_event: bool = False):
    admins = (
        db.query(User)
        .filter(
            func.upper(User.role) == "ADMIN",
            User.is_active == True,
        )
        .all()
    )
    return {
        user.id for user in admins if _can_receive_event(db, user, is_bd_event)
    }


def _scoped_targets(
    db: Session,
    requested_user_id: Optional[int],
    is_bd_event: bool,
    *user_ids,
    admin_ids=None,
):
    """Return only targets relevant to this event and request.

    ``user_id`` is supplied by the notification endpoint so one user's page load
    must never create notifications for somebody else. Admin users remain the
    fallback owner for events that have no directly assigned employee, but only
    admins allowed to see that department are included.
    """
    targets = set(admin_ids) if admin_ids is not None else _admin_user_ids(
        db, is_bd_event
    )
    for user_id in user_ids:
        if not user_id:
            continue
        target_user = db.query(User).filter(User.id == int(user_id)).first()
        if target_user and _can_receive_event(db, target_user, is_bd_event):
            targets.add(target_user.id)
    if requested_user_id is not None:
        targets = {uid for uid in targets if uid == requested_user_id}
    return targets


def _notification_exists(db: Session, user_id: int, title: str, message: str) -> bool:
    return bool(
        db.query(Notification.id).filter(
            Notification.user_id == user_id,
            Notification.title == title,
            Notification.message == message,
        ).first()
    )


def _event_scopes(db: Session, requesting_user: Optional[User]):
    """Department pools this requester may receive notifications from."""
    if requesting_user is None:
        return (False, True)
    scopes = []
    if not user_is_bd(requesting_user, db):
        scopes.append(False)
    if can_access_bd(requesting_user, db):
        scopes.append(True)
    return tuple(scopes)


def _recent_leads(db: Session, is_bd_event: bool):
    query = db.query(Lead)
    query = query.filter(bd_lead_clause() if is_bd_event else non_bd_lead_clause())
    return query.order_by(desc(Lead.id)).limit(15).all()


def _recent_converted_leads(db: Session, is_bd_event: bool):
    query = db.query(Lead).filter(
        Lead.status.in_([
            "CONVERTED", "WON", "CONVERTED_TO_SUPPORT", "CONVERTED TO SUPPORT"
        ])
    )
    query = query.filter(bd_lead_clause() if is_bd_event else non_bd_lead_clause())
    return query.order_by(desc(Lead.id)).limit(5).all()


def sync_notifications_from_real_data(db: Session, user_id: Optional[int] = None):
    """
    Synchronizes real CRM database events (leads, followups, calls, conversions)
    into the notifications table for all users or a specific user.

    Recipients are scoped to the employee who owns the event (plus Admins as the
    fallback). A Sales user never receives another Sales owner's lead, a Support
    employee only receives notifications for their own assignments, and BD
    records are never rendered into a normal Admin/user notification.
    """
    requesting_user = (
        db.query(User).filter(User.id == user_id).first()
        if user_id is not None
        else None
    )
    scopes = _event_scopes(db, requesting_user)
    admin_targets = {scope: _admin_user_ids(db, scope) for scope in scopes}
    bd_employee_ids = get_bd_employee_ids(db)

    # 1. Sync from Real Leads (Most recent 15 leads per department pool)
    for is_bd_event in scopes:
        for lead in _recent_leads(db, is_bd_event):
            lead_name = lead.name or f"Lead #{lead.id}"
            source = lead.source or "Manual"
            title = f"New {source.capitalize()} Lead: {lead_name}"
            msg = f"{lead_name} was captured via {source}."
            if lead.phone:
                msg += f" Phone: {lead.phone}."
            if lead.company:
                msg += f" Company: {lead.company}."

            assigned_user_id = None
            if lead.assigned_employee and lead.assigned_employee.user_id:
                assigned_user_id = lead.assigned_employee.user_id

            for target_id in _scoped_targets(
                db,
                user_id,
                is_bd_event,
                assigned_user_id,
                admin_ids=admin_targets[is_bd_event],
            ):
                if _notification_exists(db, target_id, title, msg):
                    continue
                db.add(Notification(
                    user_id=target_id,
                    title=title,
                    message=msg,
                    notification_type="LEAD",
                    link_url="/leads",
                    is_read=False,
                    created_at=lead.created_at or datetime.utcnow(),
                ))

    # 2. Sync from Real Scheduled Follow-ups
    for is_bd_event in scopes:
        followup_query = db.query(Followup).join(Lead, Lead.id == Followup.lead_id)
        followup_query = followup_query.filter(
            bd_lead_clause() if is_bd_event else non_bd_lead_clause()
        )
        recent_followups = (
            followup_query.order_by(desc(Followup.id)).limit(10).all()
        )
        for f in recent_followups:
            lead = f.lead
            lead_name = lead.name if lead else f"Lead #{f.lead_id}"
            date_str = str(f.followup_date or "")
            time_str = str(f.followup_time or "")

            title = f"Follow-up Scheduled: {lead_name}"
            msg = f"Follow-up call with {lead_name} scheduled for {date_str} at {time_str}."
            if f.notes:
                msg += f" Notes: {f.notes[:80]}"

            # Follow-up notifications belong only to the employee who created
            # the follow-up. Managers, Admins and the assignee are not fallback
            # recipients; they keep read-only monitoring visibility instead.
            owner_user = get_reminder_owner_user(db, f)
            if not owner_user or not _can_receive_event(db, owner_user, is_bd_event):
                continue

            for target_id in _scoped_targets(
                db,
                user_id,
                is_bd_event,
                owner_user.id,
                admin_ids=set(),
            ):
                existing = db.query(Notification.id).filter(
                    Notification.user_id == target_id,
                    Notification.notification_type == "FOLLOWUP",
                    Notification.entity_type == "FOLLOWUP_SCHEDULED",
                    Notification.entity_id == f.id,
                ).first()
                if existing:
                    continue
                db.add(Notification(
                    user_id=target_id,
                    title=title,
                    message=msg,
                    notification_type="FOLLOWUP",
                    link_url="/communication/followups",
                    entity_type="FOLLOWUP_SCHEDULED",
                    entity_id=f.id,
                    is_read=False,
                    created_at=f.created_at or datetime.utcnow(),
                ))

    # 3. Sync from Real Calls (Call Logs)
    for is_bd_event in scopes:
        call_query = (
            db.query(CallLog)
            .outerjoin(Lead, Lead.id == CallLog.lead_id)
            .outerjoin(Employee, Employee.id == CallLog.employee_id)
        )
        if is_bd_event:
            call_query = call_query.filter(
                or_(
                    Lead.department_id == DEPT_BD,
                    CallLog.employee_id.in_(bd_employee_ids),
                )
            )
        else:
            call_query = call_query.filter(
                or_(
                    CallLog.lead_id.is_(None),
                    Lead.department_id.is_(None),
                    Lead.department_id != DEPT_BD,
                ),
                or_(
                    CallLog.employee_id.is_(None),
                    ~CallLog.employee_id.in_(bd_employee_ids),
                ),
            )
        recent_calls = call_query.order_by(desc(CallLog.id)).limit(10).all()
        for call in recent_calls:
            lead = call.lead
            contact_name = (lead.name if lead else None) or call.to_number or call.from_number or f"Call #{call.id}"
            direction = (call.call_direction or "Outbound").capitalize()
            status = (call.call_status or "Initiated").capitalize()

            title = f"{direction} Call: {contact_name} ({status})"
            msg = f"{direction} call with {contact_name} ended with status '{status}'."
            if call.duration_seconds:
                msg += f" Duration: {call.duration_seconds}s."
            if call.notes:
                msg += f" Notes: {call.notes[:80]}"

            employee_user_id = None
            if call.employee and call.employee.user_id:
                employee_user_id = call.employee.user_id

            for target_id in _scoped_targets(
                db,
                user_id,
                is_bd_event,
                employee_user_id,
                admin_ids=admin_targets[is_bd_event],
            ):
                if _notification_exists(db, target_id, title, msg):
                    continue
                db.add(Notification(
                    user_id=target_id,
                    title=title,
                    message=msg,
                    notification_type="CALL",
                    link_url="/communication/calls",
                    is_read=False,
                    created_at=call.created_at or datetime.utcnow(),
                ))

    # 4. Sync from Real Conversions (Leads with CONVERTED / WON)
    for is_bd_event in scopes:
        for lead in _recent_converted_leads(db, is_bd_event):
            lead_name = lead.name or f"Lead #{lead.id}"
            title = f"Lead Converted: {lead_name}"
            msg = f"{lead_name} was successfully converted to customer status ({lead.status})."

            assigned_user_id = None
            if lead.assigned_employee and lead.assigned_employee.user_id:
                assigned_user_id = lead.assigned_employee.user_id

            for target_id in _scoped_targets(
                db,
                user_id,
                is_bd_event,
                assigned_user_id,
                admin_ids=admin_targets[is_bd_event],
            ):
                if _notification_exists(db, target_id, title, msg):
                    continue
                db.add(Notification(
                    user_id=target_id,
                    title=title,
                    message=msg,
                    notification_type="CONVERSION",
                    link_url="/customers",
                    is_read=False,
                    created_at=lead.updated_at or lead.created_at or datetime.utcnow(),
                ))

    db.commit()
