from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session
from sqlalchemy import desc
from typing import Any, Dict, List, Optional
from pydantic import BaseModel
from datetime import datetime

from database import get_db
from models.user import User
from models.notification import Notification
from services.auth import get_current_user
from services.notification_service import sync_notifications_from_real_data, create_notification
from services.lead_assignment_notification_service import (
    claim_lead_assignment_popup_by_id,
    claim_next_lead_assignment_popup,
)

router = APIRouter(prefix="/notifications", tags=["Notifications"])

class NotificationOut(BaseModel):
    id: int
    user_id: int
    title: str
    message: str
    notification_type: str
    link_url: Optional[str] = None
    event_data: Optional[Dict[str, Any]] = None
    popup_delivered_at: Optional[datetime] = None
    is_read: bool
    created_at: datetime

    class Config:
        from_attributes = True

@router.get("", response_model=List[NotificationOut])
def get_notifications(
    is_read: Optional[bool] = Query(None),
    limit: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Fetch all real CRM notifications for the authenticated user.
    If no notifications exist, automatically syncs from real CRM events (leads, followups, calls, conversions).
    """
    user_count = db.query(Notification).filter(Notification.user_id == current_user.id).count()
    if user_count == 0:
        sync_notifications_from_real_data(db, user_id=current_user.id)

    query = db.query(Notification).filter(Notification.user_id == current_user.id)

    if is_read is not None:
        query = query.filter(Notification.is_read == is_read)

    notifications = query.order_by(desc(Notification.created_at), desc(Notification.id)).limit(limit).all()
    return notifications

@router.get("/unread-count")
def get_unread_notification_count(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Lightweight unread count for the notification bell."""
    count = (
        db.query(Notification)
        .filter(
            Notification.user_id == current_user.id,
            Notification.is_read == False
        )
        .count()
    )
    return {"unread_count": count, "count": count}

@router.post("/lead-assignment/claim-next")
def claim_next_lead_assignment_popup_endpoint(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Claim the next undelivered lead-assignment popup for this user.

    Claiming is deliberately separate from marking the notification read. A
    dismissed popup stays unread in the Notification Centre, while a popup
    that was never delivered (offline user) is returned after the next login.
    """
    return claim_next_lead_assignment_popup(db, current_user.id)


@router.post("/lead-assignment/{notification_id}/claim")
def claim_lead_assignment_popup_endpoint(
    notification_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Claim one specific popup, used after a WebSocket hint.

    A concurrent tab normally wins the claim first. In that case this returns
    ``null`` rather than exposing or duplicating another tab's popup.
    """
    return claim_lead_assignment_popup_by_id(
        db,
        user_id=current_user.id,
        notification_id=notification_id,
    )


@router.put("/{notification_id}/read", response_model=NotificationOut)
def toggle_notification_read(
    notification_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Toggle or mark a specific notification as read/unread.
    """
    notif = db.query(Notification).filter(
        Notification.id == notification_id,
        Notification.user_id == current_user.id
    ).first()

    if not notif:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")

    notif.is_read = not notif.is_read
    db.commit()
    db.refresh(notif)
    return notif

@router.post("/mark-all-read")
def mark_all_notifications_read(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Mark all notifications for the current user as read.
    """
    db.query(Notification).filter(
        Notification.user_id == current_user.id,
        Notification.is_read == False
    ).update({"is_read": True}, synchronize_session=False)

    db.commit()
    return {"message": "All notifications marked as read"}

@router.delete("/clear-all")
def clear_all_notifications(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Delete all notifications for the current user.
    """
    db.query(Notification).filter(Notification.user_id == current_user.id).delete(synchronize_session=False)
    db.commit()
    return {"message": "All notifications cleared"}

@router.delete("/{notification_id}")
def delete_single_notification(
    notification_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Delete a specific notification.
    """
    notif = db.query(Notification).filter(
        Notification.id == notification_id,
        Notification.user_id == current_user.id
    ).first()

    if not notif:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")

    db.delete(notif)
    db.commit()
    return {"message": "Notification deleted"}

@router.post("/sync")
def trigger_sync_notifications(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Manually sync new CRM events into notifications.
    """
    sync_notifications_from_real_data(db, user_id=current_user.id)
    return {"message": "Notifications synced successfully from CRM database"}

@router.post("/trial-reminders/run")
def trigger_trial_reminders_run(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Trigger the Trial Expiry Reminders sweep.
    Idempotent: deliveries are recorded in trial_reminder_deliveries so duplicates are skipped.
    """
    from services.trial_reminder_service import check_and_send_trial_reminders
    res = check_and_send_trial_reminders(db)
    return {
        "message": "Trial reminders processed successfully",
        "result": res
    }
