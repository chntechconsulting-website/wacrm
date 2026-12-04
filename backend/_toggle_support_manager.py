"""Temp: toggle Support Manager employee status for the empty-state UI check."""
import sys

from database import SessionLocal
from models.employee import Employee

status = sys.argv[1].upper()
db = SessionLocal()
try:
    emp = db.query(Employee).filter(Employee.id == 11).first()
    emp.status = status
    db.commit()
    print(f"employee {emp.id} {emp.name!r} status -> {emp.status}")
finally:
    db.close()
