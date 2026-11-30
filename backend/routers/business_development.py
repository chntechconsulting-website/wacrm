"""Business Development (BD) department API.

All endpoints are department-scoped in the backend. The frontend uses the
``/bd/access`` flags only to decide what to render; it is never the security
boundary.
"""

from typing import List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from database import get_db
from models.business_development import BdAccessGrant
from models.employee import Employee
from models.user import User
from services.auth import get_current_user
from services.business_development_service import (
    build_bd_dashboard,
    can_access_bd,
    get_bd_scope_employee_ids,
    is_bd_special_admin,
    user_is_bd,
)
from services.hierarchy_service import normalize_department, normalize_role

router = APIRouter(prefix="/bd", tags=["Business Development"])


def require_bd_access(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    if not can_access_bd(current_user, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: Business Development access is required.",
        )
    return current_user


def require_bd_special_admin(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    if not is_bd_special_admin(current_user, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: BD special-admin access is required.",
        )
    return current_user


def _employee_out(employee: Employee) -> dict:
    return {
        "id": employee.id,
        "user_id": employee.user_id,
        "name": employee.name,
        "username": employee.username,
        "email": employee.email,
        "phone": employee.phone,
        "role": normalize_role(employee.role),
        "department": normalize_department(employee.department),
        "status": employee.status,
        "manager_id": employee.manager_id,
    }


@router.get("/access")
def get_bd_access(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return the authenticated user's BD capabilities.

    This endpoint is intentionally available to every authenticated user so
    the frontend can hide BD navigation without a second round-trip. It never
    exposes BD data.
    """
    is_bd = user_is_bd(current_user, db)
    is_special = is_bd_special_admin(current_user, db)
    employee = db.query(Employee).filter(Employee.user_id == current_user.id).first()
    return {
        "has_bd_access": is_bd or is_special,
        "is_bd": is_bd,
        "is_bd_manager": normalize_role(current_user.role) == "BD_MANAGER"
        or bool(employee and normalize_role(employee.role) == "BD_MANAGER"),
        "is_bd_special_admin": is_special,
        "department": "BUSINESS_DEVELOPMENT" if (is_bd or is_special) else None,
        "employee_id": employee.id if employee else None,
        "user_id": current_user.id,
    }


@router.get("/dashboard")
def bd_dashboard(
    current_user: User = Depends(require_bd_access),
    db: Session = Depends(get_db),
):
    return build_bd_dashboard(current_user, db)


@router.get("/employees")
def list_bd_employees(
    current_user: User = Depends(require_bd_access),
    db: Session = Depends(get_db),
):
    scope_ids = get_bd_scope_employee_ids(current_user, db)
    if not scope_ids:
        return []
    employees = (
        db.query(Employee)
        .filter(Employee.id.in_(scope_ids))
        .order_by(Employee.name.asc())
        .all()
    )
    return [_employee_out(employee) for employee in employees]


@router.get("/access/grants")
def list_bd_access_grants(
    current_user: User = Depends(require_bd_special_admin),
    db: Session = Depends(get_db),
):
    """List explicit BD grants. Restricted to the BD special admin."""
    grants = db.query(BdAccessGrant).order_by(BdAccessGrant.granted_at.desc()).all()
    return [
        {
            "id": grant.id,
            "user_id": grant.user_id,
            "username": grant.username,
            "is_active": grant.is_active,
            "granted_at": grant.granted_at.isoformat() if grant.granted_at else None,
            "note": grant.note,
        }
        for grant in grants
    ]


@router.post("/access/grants/{user_id}")
def grant_bd_access(
    user_id: int,
    current_user: User = Depends(require_bd_special_admin),
    db: Session = Depends(get_db),
):
    """Grant BD access to an Admin by numeric user ID.

    Only an existing BD special admin can grant this. Usernames are never used
    for the authorization decision.
    """
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")
    if normalize_role(target.role) != "ADMIN":
        raise HTTPException(
            status_code=400,
            detail="BD special access can only be granted to an Admin account.",
        )

    grant = db.query(BdAccessGrant).filter(BdAccessGrant.user_id == user_id).first()
    if grant:
        grant.is_active = True
        grant.username = target.username
        grant.note = f"Granted by user {current_user.id}."
    else:
        db.add(
            BdAccessGrant(
                user_id=target.id,
                username=target.username,
                is_active=True,
                note=f"Granted by user {current_user.id}.",
            )
        )
    db.commit()
    return {"user_id": user_id, "has_bd_access": True}


@router.delete("/access/grants/{user_id}")
def revoke_bd_access(
    user_id: int,
    current_user: User = Depends(require_bd_special_admin),
    db: Session = Depends(get_db),
):
    if user_id == current_user.id:
        raise HTTPException(
            status_code=400,
            detail="You cannot revoke your own BD special-admin access.",
        )
    grant = db.query(BdAccessGrant).filter(BdAccessGrant.user_id == user_id).first()
    if not grant:
        raise HTTPException(status_code=404, detail="BD access grant not found.")
    grant.is_active = False
    db.commit()
    return {"user_id": user_id, "has_bd_access": False}
