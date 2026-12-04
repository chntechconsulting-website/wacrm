"""Temp end-to-end check: trial reminders reach Sales Manager + Support Manager.

Writes are rolled back / deleted in `finally`, so the live DB is left exactly
as it was: the temporary sales owner is restored and the created notifications
are removed.
"""
from datetime import timedelta

from database import SessionLocal
from models.employee import Employee
from models.lead import Lead
from models.notification import Notification
from models.user import User
from services.hierarchy_service import normalize_role, ROLE_SALES_MANAGER
from services.trial_reminder_service import check_and_send_trial_reminders

db = SessionLocal()
created_ids = []
orig_assigned_to = None
try:
    lead = db.query(Lead).filter(Lead.id == 1698).first()
    orig_assigned_to = lead.assigned_to

    # Pick a real Sales Manager from the DB (no hardcoded ids/names).
    from services.hierarchy_service import SALES_MANAGER_ROLES
    sales_mgr_emp = (
        db.query(Employee)
        .filter(Employee.status == "ACTIVE",
                Employee.department == "SALES",
                Employee.role.in_(sorted(SALES_MANAGER_ROLES)))
        .first()
    )
    if not sales_mgr_emp:
        print("NO active SALES_MANAGER employee found - cannot check sales side")
        raise SystemExit(0)

    lead.assigned_to = sales_mgr_emp.id
    db.commit()
    print(f"temporarily assigned sales owner: emp {sales_mgr_emp.id} "
          f"{sales_mgr_emp.name!r} role={sales_mgr_emp.role}")

    # Fire exactly at the T-3 milestone.
    today = lead.trial_end_date - timedelta(days=3)
    before = set(
        n.id for n in db.query(Notification)
        .filter(Notification.notification_type == "TRIAL_EXPIRY").all()
    )
    result = check_and_send_trial_reminders(db, today=today)
    print("scheduler:", result)

    after = (
        db.query(Notification)
        .filter(Notification.notification_type == "TRIAL_EXPIRY")
        .all()
    )
    created = [n for n in after if n.id not in before]
    created_ids = [n.id for n in created]
    print(f"created {len(created)} notification(s)")
    for n in created:
        user = db.query(User).filter(User.id == n.user_id).first()
        head = n.message.splitlines()[0][:70]
        print(f"  -> user={user.username!r} role={user.role!r} title={n.title!r}")
        print(f"     {head}...")
        print(f"     has 'Assigned Support Manager: Kumar': "
              f"{'Assigned Support Manager: Kumar' in n.message}")
        print(f"     has 'Assigned Sales Manager: {sales_mgr_emp.name}': "
              f"{'Assigned Sales Manager: ' + sales_mgr_emp.name in n.message}")

    users = {n.user_id for n in created}
    sales_user = db.query(User).filter(
        User.id == sales_mgr_emp.user_id).first()
    kumar = db.query(User).filter(User.username == "kumar").first()
    print("sales manager notified:", bool(sales_user and sales_user.id in users))
    print("support manager notified:", bool(kumar and kumar.id in users))
finally:
    # ---- cleanup: never leave test data behind ----
    if created_ids:
        db.query(Notification).filter(Notification.id.in_(created_ids)).delete(
            synchronize_session=False
        )
    lead = db.query(Lead).filter(Lead.id == 1698).first()
    if lead is not None and lead.assigned_to != orig_assigned_to:
        lead.assigned_to = orig_assigned_to
    db.commit()
    print(f"cleanup: removed {len(created_ids)} notification(s); "
          f"lead #1698 assigned_to restored to {orig_assigned_to}")
    db.close()
