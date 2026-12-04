"""Cleanup after the temp reminder e2e check.

The earlier cleanup deleted notifications before their dependent
trial_reminder_deliveries rows, so the FK blocked it and the lead's temporary
sales owner was never restored. This removes the two test deliveries and
notifications and restores lead #1698 to its original unassigned state.
"""
from database import SessionLocal
from models.lead import Lead
from models.notification import Notification
from models.trial_reminder import TrialReminderDelivery

TEST_NOTIFICATION_IDS = [98, 99]

db = SessionLocal()
try:
    lead = db.query(Lead).filter(Lead.id == 1698).first()
    print(f"BEFORE: lead #1698 assigned_to={lead.assigned_to}")

    notes = (
        db.query(Notification)
        .filter(Notification.id.in_(TEST_NOTIFICATION_IDS))
        .all()
    )
    for n in notes:
        print(f"  notification {n.id}: user_id={n.user_id} type={n.notification_type} "
              f"title={n.title!r}")

    deliveries = (
        db.query(TrialReminderDelivery)
        .filter(TrialReminderDelivery.notification_id.in_(TEST_NOTIFICATION_IDS))
        .all()
    )
    for d in deliveries:
        print(f"  delivery {d.id}: lead={d.lead_id} user={d.user_id} "
              f"milestone={d.milestone} end={d.trial_end_date} "
              f"notification={d.notification_id}")

    deleted_deliveries = 0
    if deliveries:
        deleted_deliveries = (
            db.query(TrialReminderDelivery)
            .filter(TrialReminderDelivery.notification_id.in_(TEST_NOTIFICATION_IDS))
            .delete(synchronize_session=False)
        )
    deleted_notes = 0
    if notes:
        deleted_notes = (
            db.query(Notification)
            .filter(Notification.id.in_(TEST_NOTIFICATION_IDS))
            .delete(synchronize_session=False)
        )

    lead = db.query(Lead).filter(Lead.id == 1698).first()
    if lead.assigned_to is not None:
        lead.assigned_to = None

    db.commit()

    lead = db.query(Lead).filter(Lead.id == 1698).first()
    remaining_notes = (
        db.query(Notification)
        .filter(Notification.notification_type == "TRIAL_EXPIRY")
        .count()
    )
    remaining_deliveries = db.query(TrialReminderDelivery).count()
    print(f"deleted: {deleted_deliveries} delivery row(s), {deleted_notes} notification(s)")
    print(f"AFTER: lead #1698 assigned_to={lead.assigned_to}, "
          f"trial_support_employee_id={lead.trial_support_employee_id}, "
          f"status={lead.status}")
    print(f"remaining TRIAL_EXPIRY notifications={remaining_notes}, "
          f"total trial deliveries={remaining_deliveries}")
finally:
    db.close()
