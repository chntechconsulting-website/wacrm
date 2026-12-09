"""Creator-based reminder ownership for follow-ups.

A follow-up reminder belongs to the employee who created the follow-up. The
owner snapshot is stored on ``Followup.reminder_owner_id`` and is never derived
from the lead's current assignee, the viewer, or the assignee of the record.
Managers and Admins keep their existing monitoring visibility, but they are not
reminder recipients unless they personally created the follow-up.

Legacy rows can pre-date the owner snapshot. For those rows the creator
(``created_by``) is used first and the assignee is only a last-resort fallback,
matching the historical data model where ``created_by`` could be NULL.
"""

from datetime import date, datetime, time, timedelta
from typing import Optional, Tuple

from sqlalchemy import and_, false, or_
from sqlalchemy.orm import Session

from models.employee import Employee
from models.followup import Followup
from models.lead import Lead
from models.notification import Notification
from models.user import User


def parse_followup_datetime(f_date, f_time_str) -> Optional[datetime]:
    if not f_date:
        return None
    if isinstance(f_date, str):
        try:
            f_date = datetime.strptime(f_date, "%Y-%m-%d").date()
        except Exception:
            return None
    time_str = (f_time_str or "").strip()
    if not time_str:
        return datetime.combine(f_date, time(10, 0))
    for fmt in ("%I:%M %p", "%I:%M%p", "%H:%M", "%H:%M:%S", "%I:%M:%S %p"):
        try:
            t = datetime.strptime(time_str.upper(), fmt).time()
            return datetime.combine(f_date, t)
        except ValueError:
            pass
    return datetime.combine(f_date, time(10, 0))


def format_display_time(f_date, f_time_str) -> str:
    dt = parse_followup_datetime(f_date, f_time_str)
    if not dt:
        return str(f_date)
    today = date.today()
    tomorrow = today + timedelta(days=1)
    time_part = dt.strftime("%I:%M %p").lstrip("0")
    if dt.date() == today:
        return f"Today, {time_part}"
    elif dt.date() == tomorrow:
        return f"Tomorrow, {time_part}"
    else:
        return f"{dt.strftime('%b %d')}, {time_part}"


def reminder_owner_employee_id(followup: Followup) -> Optional[int]:
    """Resolve the reminder owner with a safe legacy fallback chain."""
    return (
        getattr(followup, "reminder_owner_id", None)
        or getattr(followup, "created_by", None)
        or getattr(followup, "assigned_to", None)
    )


def get_reminder_owner_employee(
    db: Session, followup: Followup
) -> Optional[Employee]:
    owner_id = reminder_owner_employee_id(followup)
    if not owner_id:
        return None
    return db.query(Employee).filter(Employee.id == owner_id).first()


def get_reminder_owner_user(db: Session, followup: Followup) -> Optional[User]:
    employee = get_reminder_owner_employee(db, followup)
    if not employee or not employee.user_id:
        return None
    return db.query(User).filter(User.id == employee.user_id).first()


def reminder_owner_clause(employee_id: Optional[int]):
    """SQL clause for one employee's creator-owned reminder queue."""
    if not employee_id:
        return false()
    return or_(
        Followup.reminder_owner_id == employee_id,
        and_(
            Followup.reminder_owner_id.is_(None),
            Followup.created_by == employee_id,
        ),
        and_(
            Followup.reminder_owner_id.is_(None),
            Followup.created_by.is_(None),
            Followup.assigned_to == employee_id,
        ),
    )


def apply_reminder_owner_filter(query, employee_id: Optional[int]):
    return query.filter(reminder_owner_clause(employee_id))


def user_owns_followup_reminder(
    db: Session, followup: Followup, user: Optional[User]
) -> bool:
    if not user:
        return False
    employee = db.query(Employee).filter(Employee.user_id == user.id).first()
    if not employee:
        return False
    return reminder_owner_employee_id(followup) == employee.id


def build_followup_reminder_content(
    db: Session, followup: Followup
) -> Tuple[str, str]:
    lead = (
        db.query(Lead).filter(Lead.id == followup.lead_id).first()
        if followup.lead_id
        else None
    )
    lead_name = lead.name if lead else f"Lead #{followup.lead_id}"
    lead_phone = lead.phone if lead else "-"
    display_time = format_display_time(
        followup.followup_date, followup.followup_time
    )
    title = f"Follow-up Reminder: {lead_name}"
    message = (
        f"Upcoming follow-up with {lead_name} ({lead_phone}) scheduled for "
        f"{display_time}. Priority: {followup.priority}. "
        f"Notes: {followup.notes or 'None'}"
    )
    return title, message


def followup_reminder_link(followup: Followup) -> str:
    return f"/leads?openLeadId={followup.lead_id}"


def ensure_followup_reminder_notification(
    db: Session,
    followup: Followup,
    user: Optional[User],
    now: Optional[datetime] = None,
) -> Optional[Notification]:
    """Create (or reuse) the single reminder notification for one owner.

    The notification carries the follow-up id, so two follow-ups for the same
    lead can never collide in dedupe.
    """
    if not user:
        return None

    existing = (
        db.query(Notification)
        .filter(
            Notification.user_id == user.id,
            Notification.notification_type == "FOLLOWUP",
            Notification.entity_type == "FOLLOWUP_REMINDER",
            Notification.entity_id == followup.id,
        )
        .first()
    )
    if existing:
        return existing

    title, message = build_followup_reminder_content(db, followup)
    link_url = followup_reminder_link(followup)

    # Upgrade path: notifications created before entity attribution existed are
    # reused instead of duplicated, but only when the stored message is exactly
    # this follow-up's reminder. Several follow-ups can share a lead, title and
    # link URL, so a title-only match would steal an older reminder and hide the
    # new follow-up's details.
    legacy = (
        db.query(Notification)
        .filter(
            Notification.user_id == user.id,
            Notification.title == title,
            Notification.message == message,
            Notification.link_url == link_url,
            Notification.notification_type == "FOLLOWUP",
            Notification.entity_type.is_(None),
        )
        .first()
    )
    if legacy:
        legacy.entity_type = "FOLLOWUP_REMINDER"
        legacy.entity_id = followup.id
        return legacy

    notification = Notification(
        user_id=user.id,
        title=title,
        message=message,
        notification_type="FOLLOWUP",
        link_url=link_url,
        entity_type="FOLLOWUP_REMINDER",
        entity_id=followup.id,
        is_read=False,
        created_at=now or datetime.utcnow(),
    )
    db.add(notification)
    return notification


def backfill_followup_reminder_owners(db: Session) -> int:
    """Populate owner snapshots for existing rows without changing creators.

    Additive only. A non-NULL ``reminder_owner_id`` is never changed.
    """
    pending = (
        db.query(Followup)
        .filter(Followup.reminder_owner_id.is_(None))
        .all()
    )
    if not pending:
        return 0

    updated = 0
    for followup in pending:
        owner_id = followup.created_by or followup.assigned_to
        if owner_id:
            followup.reminder_owner_id = owner_id
            updated += 1

    if updated:
        db.commit()
    return updated
