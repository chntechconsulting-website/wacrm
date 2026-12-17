import asyncio
import logging
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from database import SessionLocal
from models.followup import Followup
from models.lead import Lead
from services.business_development_service import (
    can_access_bd,
    lead_belongs_to_bd,
    user_is_bd,
)
from services.followup_reminder_owner_service import (
    ensure_followup_reminder_notification,
    get_reminder_owner_employee,
    get_reminder_owner_user,
    parse_followup_datetime,
)
from services.tenant_context import (
    distinct_tenant_ids,
    get_session_tenant,
    tenant_scope,
)

logger = logging.getLogger("followup_reminder_service")


def check_and_trigger_followup_reminders(db: Session) -> int:
    """
    Evaluates pending follow-ups and dispatches reminder notifications 1 hour before scheduled time.
    Guarantees no duplicate notifications even when called repeatedly or across app restarts.
    """
    current_tenant = get_session_tenant(db)
    if current_tenant:
        return _check_and_trigger_for_tenant(db)

    triggered_count = 0
    for tenant_id in distinct_tenant_ids(db, Followup):
        with tenant_scope(db, tenant_id):
            triggered_count += _check_and_trigger_for_tenant(db)
    return triggered_count


def _check_and_trigger_for_tenant(db: Session) -> int:
    now = datetime.now()
    pending_followups = db.query(Followup).filter(
        Followup.status == "Pending",
        Followup.reminder_dismissed == False,
        Followup.reminder_sent == False
    ).all()

    triggered_count = 0

    for f in pending_followups:
        scheduled_dt = parse_followup_datetime(f.followup_date, f.followup_time)
        if not scheduled_dt:
            continue

        # Check if snoozed
        if f.snoozed_until and now < f.snoozed_until:
            continue

        # 1-hour window: scheduled_dt - 1 hour <= now <= scheduled_dt + 24 hours
        reminder_window_start = scheduled_dt - timedelta(hours=1)
        if reminder_window_start <= now <= (scheduled_dt + timedelta(hours=24)):
            lead = db.query(Lead).filter(Lead.id == f.lead_id).first() if f.lead_id else None
            is_bd_followup = lead_belongs_to_bd(lead)

            # Reminder recipients are creator-only. Managers, Admins and the
            # current lead assignee are never added here.
            owner_employee = get_reminder_owner_employee(db, f)
            owner_user = get_reminder_owner_user(db, f)
            if not owner_employee or not owner_user:
                # No login is mapped to the creator yet. Leave the reminder
                # armed so it can still fire once the employee account exists.
                continue

            if is_bd_followup:
                if not can_access_bd(owner_user, db):
                    continue
            elif user_is_bd(owner_user, db):
                continue

            if f.reminder_owner_id is None:
                f.reminder_owner_id = owner_employee.id

            ensure_followup_reminder_notification(db, f, owner_user, now=now)
            f.reminder_sent = True
            f.reminder_sent_at = now
            triggered_count += 1

    if triggered_count > 0:
        db.commit()

    return triggered_count


def _run_followup_reminder_once() -> None:
    db = SessionLocal()
    try:
        check_and_trigger_followup_reminders(db)
    finally:
        db.close()


async def start_followup_reminder_scheduler(interval_seconds: int = 60):
    """
    Background scheduler loop checking and arming 1-hour follow-up reminders.
    """
    logger.info("Follow-up 1-Hour Reminder background scheduler started.")
    while True:
        try:
            # Synchronous DB work runs in a worker thread so a saturated pool
            # cannot block the asyncio event loop (and with it every request).
            await asyncio.to_thread(_run_followup_reminder_once)
        except Exception as e:
            logger.error(f"Error in followup reminder scheduler loop: {e}")
        await asyncio.sleep(interval_seconds)
