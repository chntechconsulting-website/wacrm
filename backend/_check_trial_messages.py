"""Temp inspection: exact reminder bodies that would be delivered for #1698."""
from datetime import date, timedelta

from database import SessionLocal
from models.lead import Lead
from services.trial_reminder_service import (
    _sales_recipient,
    _support_recipient,
    build_trial_reminder_message,
)

db = SessionLocal()
try:
    lead = db.query(Lead).filter(Lead.id == 1698).first()
    end = lead.trial_end_date
    today = end - timedelta(days=3)
    sales = _sales_recipient(db, lead)
    support = _support_recipient(db, lead)

    label = "Assigned Support Manager" if support and support.get(
        "employee_role", ""
    ).upper() == "SUPPORT_MANAGER" else "Assigned Support Employee"

    for role, name in (("SALES_MANAGER", sales and sales["name"]),
                       ("SUPPORT_EMPLOYEE", support and support["name"])):
        msg = build_trial_reminder_message(
            lead=lead,
            recipient_role=role,
            trial_end_date=end,
            today=today,
            sales_manager_name=sales and sales["name"],
            support_employee_name=support and support["name"],
            support_assignee_label=label,
        )
        print(f"--- to {role} (recipient={name}) ---")
        print(msg)
        print()
    print("label used:", label)
finally:
    db.close()
