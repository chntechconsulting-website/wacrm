"""Lead-assignment popup notifications.

A notification row is created in the same transaction as the manual Sales
assignment. The popup details are stored as an immutable JSON snapshot so a
later edit to the lead cannot rewrite the information the assignee saw. The
receiving employee is the only recipient; managers and admins are not copied.

``popup_delivered_at`` is claimed atomically and independently of ``is_read``.
That keeps the popup one-time while the notification itself stays unread in
the Notification Centre until the employee acts on it there.
"""

import re
from datetime import datetime
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from models.employee import Employee
from models.lead import Lead, LeadAssignment
from models.notification import Notification
from models.user import User
from services.notification_ws_manager import notification_ws_manager
from utils.timezone import iso_utc

LEAD_ASSIGNMENT_NOTIFICATION_TYPE = "LEAD_ASSIGNMENT"
LEAD_ASSIGNMENT_ENTITY_TYPE = "LEAD_ASSIGNMENT"
LEAD_ASSIGNMENT_TITLE = "New Lead Assigned!"


def _display_source(source: Optional[str]) -> str:
    value = (source or "Manual").strip()
    if not value:
        return "Manual"
    normalized = value.replace("_", " ").replace("-", " ").strip()
    if normalized.isupper():
        return normalized.title()
    return normalized


def _lead_id_from_link(link_url: Optional[str]) -> Optional[int]:
    match = re.search(r"openLeadId=(\d+)", link_url or "", re.IGNORECASE)
    return int(match.group(1)) if match else None


def build_assignment_event_data(
    lead: Lead,
    assignment: LeadAssignment,
    assigner_name: Optional[str],
    is_bulk: bool = False,
) -> dict:
    """Capture the popup payload at assignment time."""
    assigned_at = assignment.assigned_at or datetime.utcnow()
    lead_name = (lead.name or f"Lead #{lead.id}").strip()
    return {
        "lead_id": int(lead.id),
        "lead_name": lead_name,
        "company_name": (lead.company or "").strip(),
        "phone_number": (lead.phone or "").strip(),
        "lead_source": _display_source(lead.source),
        "assigned_by": (assigner_name or "").strip() or "System",
        "assigned_at": iso_utc(assigned_at),
        "assignment_id": int(assignment.id),
        "lead_status": lead.status or "",
        "is_bulk": bool(is_bulk),
    }


def _notification_exists(
    db: Session,
    user_id: int,
    entity_id: int,
) -> bool:
    return bool(
        db.query(Notification.id)
        .filter(
            Notification.user_id == user_id,
            Notification.notification_type == LEAD_ASSIGNMENT_NOTIFICATION_TYPE,
            Notification.entity_type == LEAD_ASSIGNMENT_ENTITY_TYPE,
            Notification.entity_id == entity_id,
        )
        .first()
    )


def create_lead_assignment_notification(
    db: Session,
    *,
    lead: Lead,
    assignment: LeadAssignment,
    assigner_name: Optional[str],
    previous_assignee_id: Optional[int] = None,
    is_bulk: bool = False,
) -> Optional[Notification]:
    """Create the assignee's notification, or return None when it is skipped.

    The caller owns the transaction and must publish the WebSocket hint only
    after committing. Returning ``None`` also covers a duplicate delivery for
    the same assignment event, so a retry cannot create a second popup.
    """
    if lead is None or assignment is None or not assignment.id:
        return None

    # Re-selecting the current owner is not a new assignment event.
    if (
        previous_assignee_id is not None
        and int(previous_assignee_id) == int(assignment.assigned_to)
    ):
        return None

    target_employee = (
        db.query(Employee).filter(Employee.id == assignment.assigned_to).first()
    )
    if target_employee is None or not target_employee.user_id:
        return None

    target_user = (
        db.query(User).filter(User.id == target_employee.user_id).first()
    )
    if target_user is None or not target_user.is_active:
        return None

    if _notification_exists(db, target_user.id, assignment.id):
        return None

    event_data = build_assignment_event_data(
        lead, assignment, assigner_name, is_bulk=is_bulk
    )
    lead_name = event_data["lead_name"]
    company = event_data["company_name"]
    phone = event_data["phone_number"]
    source = event_data["lead_source"]
    assigner = event_data["assigned_by"]

    message = f"{lead_name}"
    if company:
        message += f" ({company})"
    message += f" was assigned to you by {assigner}."
    message += f" Source: {source}."
    if phone:
        message += f" Phone: {phone}."

    notification = Notification(
        user_id=target_user.id,
        title=LEAD_ASSIGNMENT_TITLE,
        message=message,
        notification_type=LEAD_ASSIGNMENT_NOTIFICATION_TYPE,
        link_url=f"/leads?openLeadId={lead.id}",
        entity_type=LEAD_ASSIGNMENT_ENTITY_TYPE,
        entity_id=assignment.id,
        event_data=event_data,
        is_read=False,
        created_at=datetime.utcnow(),
    )
    db.add(notification)
    # Assignment/notification ids are needed by the caller before commit.
    db.flush()
    return notification


def suppress_pending_assignment_popups(
    db: Session,
    *,
    lead_id: int,
    user_id: Optional[int],
) -> int:
    """Retire undelivered popups from a previous owner after reassignment.

    The old notification stays in the Notification Centre, but it must not
    pop up as "New Lead Assigned!" after the lead now belongs to somebody
    else. Only that previous user's still-undelivered rows for this lead are
    touched.
    """
    if not user_id:
        return 0
    assignment_ids = select(LeadAssignment.id).where(
        LeadAssignment.lead_id == lead_id
    )
    updated = (
        db.query(Notification)
        .filter(
            Notification.user_id == int(user_id),
            Notification.notification_type == LEAD_ASSIGNMENT_NOTIFICATION_TYPE,
            Notification.entity_type == LEAD_ASSIGNMENT_ENTITY_TYPE,
            Notification.popup_delivered_at.is_(None),
            Notification.entity_id.in_(assignment_ids),
        )
        .update(
            {"popup_delivered_at": datetime.utcnow()},
            synchronize_session=False,
        )
    )
    return int(updated or 0)


def serialize_lead_assignment_popup(notification: Notification) -> dict:
    """Return the flat payload consumed by the web and Flutter popups."""
    event_data = dict(notification.event_data or {})
    lead_id = event_data.get("lead_id") or _lead_id_from_link(
        notification.link_url
    )
    lead_name = event_data.get("lead_name") or notification.title
    return {
        "notification_id": int(notification.id),
        "title": notification.title or LEAD_ASSIGNMENT_TITLE,
        "message": notification.message or "",
        "link_url": notification.link_url
        or (f"/leads?openLeadId={lead_id}" if lead_id else None),
        "created_at": iso_utc(notification.created_at),
        "lead_id": lead_id,
        "lead_name": lead_name,
        "company_name": event_data.get("company_name") or "",
        "phone_number": event_data.get("phone_number") or "",
        "lead_source": event_data.get("lead_source") or "",
        "assigned_by": event_data.get("assigned_by") or "",
        "assigned_at": event_data.get("assigned_at"),
        "assignment_id": event_data.get("assignment_id"),
        "lead_status": event_data.get("lead_status") or "",
        "is_bulk": bool(event_data.get("is_bulk")),
    }


def _claim_row(db: Session, *, user_id: int, notification_id: int) -> bool:
    """Set ``popup_delivered_at`` only if the row is still unclaimed.

    A conditional bulk UPDATE is used instead of relying on
    ``SELECT ... FOR UPDATE`` alone, which SQLite ignores. Exactly one
    concurrent caller can observe ``rowcount == 1`` for a notification, so
    the same assignment popup can never be delivered twice.
    """
    claimed = (
        db.query(Notification)
        .filter(
            Notification.id == int(notification_id),
            Notification.user_id == int(user_id),
            Notification.notification_type == LEAD_ASSIGNMENT_NOTIFICATION_TYPE,
            Notification.entity_type == LEAD_ASSIGNMENT_ENTITY_TYPE,
            Notification.popup_delivered_at.is_(None),
        )
        .update(
            {"popup_delivered_at": datetime.utcnow()},
            synchronize_session=False,
        )
    )
    db.commit()
    return bool(claimed)


def _claimed_notification(
    db: Session, *, user_id: int, notification_id: int
) -> Optional[Notification]:
    return (
        db.query(Notification)
        .filter(
            Notification.id == int(notification_id),
            Notification.user_id == int(user_id),
        )
        .first()
    )


def claim_next_lead_assignment_popup(
    db: Session,
    user_id: int,
) -> Optional[dict]:
    """Atomically claim the oldest undelivered assignment popup for a user."""
    while True:
        candidate_id = (
            db.query(Notification.id)
            .filter(
                Notification.user_id == int(user_id),
                Notification.notification_type == LEAD_ASSIGNMENT_NOTIFICATION_TYPE,
                Notification.entity_type == LEAD_ASSIGNMENT_ENTITY_TYPE,
                Notification.popup_delivered_at.is_(None),
            )
            .order_by(Notification.created_at.asc(), Notification.id.asc())
            .limit(1)
            .scalar()
        )
        if candidate_id is None:
            return None

        if not _claim_row(db, user_id=user_id, notification_id=candidate_id):
            # Another tab/worker claimed this row first. Try the next oldest.
            continue

        notification = _claimed_notification(
            db, user_id=user_id, notification_id=candidate_id
        )
        if notification is None:
            return None
        return serialize_lead_assignment_popup(notification)


def claim_lead_assignment_popup_by_id(
    db: Session,
    *,
    user_id: int,
    notification_id: int,
) -> Optional[dict]:
    """Claim one specific popup for a user.

    Returns ``None`` when the notification does not belong to the user or was
    already claimed. Both outcomes are normal when two browser tabs receive
    the same WebSocket hint.
    """
    if not _claim_row(db, user_id=user_id, notification_id=notification_id):
        return None

    notification = _claimed_notification(
        db, user_id=user_id, notification_id=notification_id
    )
    if notification is None:
        return None
    return serialize_lead_assignment_popup(notification)


def publish_lead_assignment_signal(user_id: int, notification_id: int) -> None:
    """Send a lightweight hint; the client claims the persisted row."""
    notification_ws_manager.publish_to_user(
        user_id,
        {
            "type": "lead_assignment",
            "notification_id": int(notification_id),
        },
    )
