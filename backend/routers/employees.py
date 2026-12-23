from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from typing import List, Optional
from database import get_db
from models.user import User
from models.employee import Employee
from schemas.employee import EmployeeCreate, EmployeeUpdate, EmployeeOut
from services.auth import get_current_user, require_roles, hash_password
from services.hierarchy_service import (
    normalize_department,
    get_department_for_role,
    get_sales_lead_scope_employee_ids,
)
from services.business_development_service import (
    employee_is_bd,
    get_bd_employee_ids,
    get_bd_scope_employee_ids,
    is_bd_special_admin,
    user_is_bd,
)

router = APIRouter(prefix="/employees", tags=["Employees"])


def _sync_internal_chat(db: Session) -> None:
    from services.chat_service import sync_chat_channels_safe

    sync_chat_channels_safe(db)


@router.get("")
@router.get("/", response_model=List[EmployeeOut])
def list_employees(
    status_filter: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    query = db.query(Employee)

    # Business Development isolation. BD users only see BD employees in their
    # own scope; every other user (including a normal Admin) never sees BD
    # employees. The BD special admin can audit both departments.
    if user_is_bd(current_user, db):
        scope_ids = get_bd_scope_employee_ids(current_user, db)
        if not scope_ids:
            return []
        query = query.filter(Employee.id.in_(scope_ids))
    elif not is_bd_special_admin(current_user, db):
        bd_employee_ids = get_bd_employee_ids(db)
        if bd_employee_ids:
            query = query.filter(~Employee.id.in_(bd_employee_ids))

    # Effective Sales hierarchy roles only see employees in their authorized
    # Sales branch. An empty scope returns no rows.
    sales_employee_ids = get_sales_lead_scope_employee_ids(current_user, db)
    if sales_employee_ids is not None:
        if not sales_employee_ids:
            return []
        query = query.filter(Employee.id.in_(sales_employee_ids))

    if status_filter:
        query = query.filter(Employee.status == status_filter)
    rows = query.order_by(Employee.created_at.desc()).all()
    unique_rows = []
    seen_ids = set()
    for row in rows:
        if row.id in seen_ids:
            continue
        seen_ids.add(row.id)
        unique_rows.append(row)
    return unique_rows

@router.post("")
@router.post("/", response_model=EmployeeOut, status_code=status.HTTP_201_CREATED)
def create_employee(
    emp_in: EmployeeCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN", "MANAGER"]))
):
    target_department = normalize_department(emp_in.department) or get_department_for_role(emp_in.role)
    if (
        target_department == "BUSINESS_DEVELOPMENT"
        and not is_bd_special_admin(current_user, db)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: only the BD special admin can create BD employees.",
        )

    # Check if username or email already exists
    existing_user = db.query(User).filter(User.username == emp_in.username).first()
    if existing_user:
        raise HTTPException(status_code=400, detail="Username is already taken.")

    existing_email = db.query(Employee).filter(Employee.email == emp_in.email).first()
    if existing_email:
        raise HTTPException(status_code=400, detail="Email is already registered.")

    dept = normalize_department(emp_in.department) or get_department_for_role(emp_in.role)

    # Create User
    new_user = User(
        username=emp_in.username,
        hashed_password=hash_password(emp_in.password),
        role=emp_in.role,
        department=dept,
        is_active=(emp_in.status == "ACTIVE")
    )
    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    # Create Employee
    new_emp = Employee(
        user_id=new_user.id,
        name=emp_in.name,
        email=emp_in.email,
        phone=emp_in.phone,
        username=emp_in.username,
        department=dept,
        role=emp_in.role,
        status=emp_in.status
    )
    db.add(new_emp)
    db.commit()
    db.refresh(new_emp)

    _sync_internal_chat(db)

    return new_emp

@router.put("/{employee_id}", response_model=EmployeeOut)
def update_employee(
    employee_id: int,
    emp_in: EmployeeUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN", "MANAGER"]))
):
    emp = db.query(Employee).filter(Employee.id == employee_id).first()
    if not emp:
        raise HTTPException(status_code=404, detail="Employee not found.")

    current_is_bd = employee_is_bd(emp)
    requested_department = (
        normalize_department(emp_in.department)
        if emp_in.department is not None
        else None
    )
    requested_role = emp_in.role
    requested_is_bd = bool(
        (requested_department == "BUSINESS_DEVELOPMENT")
        or (
            requested_role
            and normalize_department(get_department_for_role(requested_role))
            == "BUSINESS_DEVELOPMENT"
        )
    )
    if (current_is_bd or requested_is_bd) and not is_bd_special_admin(
        current_user, db
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: only the BD special admin can manage BD employees.",
        )

    user = db.query(User).filter(User.id == emp.user_id).first()

    if emp_in.name is not None:
        emp.name = emp_in.name
    if emp_in.phone is not None:
        emp.phone = emp_in.phone

    if emp_in.email is not None and emp_in.email != emp.email:
        existing = db.query(Employee).filter(Employee.email == emp_in.email, Employee.id != employee_id).first()
        if existing:
            raise HTTPException(status_code=400, detail="Email already taken.")
        emp.email = emp_in.email

    if emp_in.role is not None:
        emp.role = emp_in.role
        if user:
            user.role = emp_in.role

    if emp_in.department is not None:
        norm_dept = normalize_department(emp_in.department)
        emp.department = norm_dept
        if user:
            user.department = norm_dept

    if emp_in.status is not None:
        emp.status = emp_in.status
        if user:
            user.is_active = (emp_in.status == "ACTIVE")

    if emp_in.password and user:
        user.hashed_password = hash_password(emp_in.password)

    db.commit()
    db.refresh(emp)
    _sync_internal_chat(db)
    return emp

@router.delete("/{employee_id}")
def delete_or_deactivate_employee(
    employee_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    from services.delete_request_service import handle_entity_deletion
    emp = db.query(Employee).filter(Employee.id == employee_id).first()
    if not emp:
        raise HTTPException(status_code=404, detail="Employee not found.")
    if employee_is_bd(emp) and not is_bd_special_admin(current_user, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: only the BD special admin can manage BD employees.",
        )

    def do_delete():
        emp.status = "INACTIVE"
        if emp.user:
            emp.user.is_active = False
        db.commit()
        _sync_internal_chat(db)

    return handle_entity_deletion(
        db=db,
        current_user=current_user,
        entity_type="EMPLOYEE",
        entity_id=emp.id,
        entity_name=emp.name or f"Employee #{emp.id}",
        delete_fn=do_delete
    )
