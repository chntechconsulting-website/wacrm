"""Temp inspection: trial leads and their reminder recipients (no writes)."""
from database import SessionLocal
from models.lead import Lead
from services.trial_reminder_service import _sales_recipient, _support_recipient

db = SessionLocal()
try:
    leads = (
        db.query(Lead)
        .filter(Lead.status == "TRIAL", Lead.trial_end_date.isnot(None))
        .order_by(Lead.id)
        .all()
    )
    print(f"trial leads: {len(leads)}")
    for lead in leads:
        sales = _sales_recipient(db, lead)
        support = _support_recipient(db, lead)
        print(
            f"  #{lead.id} {lead.name!r} end={lead.trial_end_date} "
            f"assigned_to={lead.assigned_to} "
            f"SALES={'-' if not sales else sales['name']} "
            f"SUPPORT={'-' if not support else support['name'] + '(' + str(support.get('employee_role')) + ')'}"
        )
finally:
    db.close()
