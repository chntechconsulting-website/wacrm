"""Temp inspection: Support employees/managers currently in the live DB."""
from database import SessionLocal
from models.employee import Employee
from models.user import User

db = SessionLocal()
try:
    emps = (
        db.query(Employee)
        .filter(Employee.department == "SUPPORT")
        .order_by(Employee.id)
        .all()
    )
    print(f"support employees: {len(emps)}")
    for e in emps:
        u = db.query(User).filter(User.id == e.user_id).first() if e.user_id else None
        print(
            f"  emp_id={e.id} name={e.name!r} role={e.role!r} status={e.status!r} "
            f"user_id={e.user_id} user_role={getattr(u, 'role', None)!r} "
            f"user_active={getattr(u, 'is_active', None)!r} manager_id={e.manager_id}"
        )

    other = (
        db.query(Employee)
        .filter(Employee.department != "SUPPORT")
        .filter(Employee.role.ilike("%SUPPORT%"))
        .order_by(Employee.id)
        .all()
    )
    print(f"non-SUPPORT dept rows with SUPPORT-ish role: {len(other)}")
    for e in other:
        print(f"  emp_id={e.id} name={e.name!r} dept={e.department!r} role={e.role!r} status={e.status!r}")

    users = db.query(User).filter(User.role.ilike("%SUPPORT%")).all()
    print(f"users with SUPPORT-ish role: {len(users)}")
    for u in users:
        print(f"  user_id={u.id} username={u.username!r} role={u.role!r} dept={u.department!r} active={u.is_active}")
finally:
    db.close()
