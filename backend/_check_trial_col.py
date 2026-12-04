from sqlalchemy import text

from database import engine

with engine.connect() as conn:
    col = conn.execute(
        text("SHOW COLUMNS FROM leads LIKE 'trial_support_employee_id'")
    ).fetchall()
    print("COLUMN:", col)
    idx = conn.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.statistics "
            "WHERE table_schema = DATABASE() "
            "AND table_name = 'leads' "
            "AND index_name = 'ix_leads_trial_support_employee_id'"
        )
    ).scalar()
    print("INDEX:", idx)
    total = conn.execute(text("SELECT COUNT(*) FROM leads")).scalar()
    print("LEADS:", total)
