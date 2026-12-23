from fastapi import APIRouter, Depends, HTTPException, status, Request, Query
from sqlalchemy.orm import Session
from sqlalchemy import desc, or_, select
from typing import List, Optional
from datetime import datetime

from database import get_db
from models.user import User
from models.employee import Employee
from models.audit_log import AuditLog
from schemas.user import (
    UserCreateRequest,
    UserUpdateRequest,
    PasswordResetRequest,
    UserDetailOut,
    AuditLogOut,
    ReassignReportsRequest
)
from services.auth import get_current_user, require_roles, require_admin, hash_password
from services.user_security import reset_two_factor
from services.audit import log_audit
from services.tenant_entitlements import assert_user_quota
from services.hierarchy_service import (
    validate_reporting_manager,
    get_eligible_managers,
    reassign_manager_reports,
    get_department_for_role,
    normalize_role,
    normalize_department,
    validate_department_and_role,
    resolve_sales_hierarchy_role,
    get_sales_hierarchy_team_employee_ids,
    resolve_sales_lead_filter_scope,
    ROLE_ADMIN,
    DEPT_ADMINISTRATION
)
from services.business_development_service import (
    employee_is_bd,
    get_bd_employee_ids,
    get_bd_scope_employee_ids,
    is_bd_special_admin,
    user_is_bd,
)

router = APIRouter(prefix="/users", tags=["User Management"])


def _sync_internal_chat(db: Session) -> None:
    """Keep chat memberships aligned after team/role/status changes.

    A failure here must never roll back the CRM change that already committed.
    """
    from services.chat_service import sync_chat_channels_safe

    sync_chat_channels_safe(db)


class _UserDirectory:
    """Request-scoped cache for user + employee hierarchy metadata."""

    def __init__(self, db: Session):
        self.db = db
        self.users = {user.id: user for user in db.query(User).all()}
        self.employees = {emp.id: emp for emp in db.query(Employee).all()}
        self.employee_by_user = {}
        for emp in sorted(self.employees.values(), key=lambda item: item.id):
            if getattr(emp, "user_id", None) and emp.user_id not in self.employee_by_user:
                self.employee_by_user[emp.user_id] = emp
        self.direct_reports_count = {}
        for user in self.users.values():
            manager_ref = getattr(user, "reporting_manager_id", None)
            if manager_ref is not None and getattr(user, "is_active", False):
                self.direct_reports_count[manager_ref] = (
                    self.direct_reports_count.get(manager_ref, 0) + 1
                )
        self.parent_by_employee = {
            emp_id: self._direct_manager_id(emp)
            for emp_id, emp in self.employees.items()
        }

    def _canonical_role(self, emp, fallback_user=None):
        role = ""
        if emp is not None:
            role = normalize_role(getattr(emp, "role", None)) or ""
            if not role and getattr(emp, "user_id", None):
                linked = self.users.get(emp.user_id)
                if linked is not None:
                    role = normalize_role(getattr(linked, "role", None)) or ""
        if not role and fallback_user is not None:
            role = normalize_role(getattr(fallback_user, "role", None)) or ""
        return role or None

    def _direct_manager_id(self, emp):
        manager_id = None
        if emp.manager_id and emp.manager_id in self.employees:
            manager_id = emp.manager_id
        elif emp.reporting_manager_id:
            ref = emp.reporting_manager_id
            if ref in self.employee_by_user:
                manager_id = self.employee_by_user[ref].id
            elif ref in self.employees:
                manager_id = ref
        elif emp.user_id and emp.user_id in self.users:
            linked_user = self.users[emp.user_id]
            ref = getattr(linked_user, "reporting_manager_id", None)
            if ref:
                if ref in self.employee_by_user:
                    manager_id = self.employee_by_user[ref].id
                elif ref in self.employees:
                    manager_id = ref
        if manager_id == emp.id:
            return None
        return manager_id

    def _reporting_to(self, user, emp):
        mgr_emp = None
        if emp is not None:
            parent_id = self.parent_by_employee.get(emp.id)
            if parent_id:
                mgr_emp = self.employees.get(parent_id)
        if mgr_emp is not None:
            return mgr_emp.id, mgr_emp.name, self._canonical_role(mgr_emp)

        refs = []
        if emp is not None:
            if emp.manager_id:
                refs.append((emp.manager_id, "emp"))
            if emp.reporting_manager_id:
                refs.append((emp.reporting_manager_id, "user"))
        if getattr(user, "reporting_manager_id", None):
            refs.append((user.reporting_manager_id, "user"))
        for ref, prefer in refs:
            order = (
                (("emp", self.employees), ("user", self.employee_by_user))
                if prefer == "emp"
                else (("user", self.employee_by_user), ("emp", self.employees))
            )
            for kind, mapping in order:
                if ref in mapping:
                    candidate = mapping[ref]
                    return candidate.id, candidate.name, self._canonical_role(candidate)
            if ref in self.users:
                candidate_user = self.users[ref]
                return (
                    None,
                    candidate_user.username,
                    self._canonical_role(None, candidate_user),
                )
        return None, None, None

    def _sales_lead_ancestor(self, user, emp):
        if emp is not None:
            if self._canonical_role(emp) == "SALES_LEAD":
                return emp.id, emp.name
            visited = {emp.id}
            cursor = self.parent_by_employee.get(emp.id)
            while cursor and cursor in self.employees:
                if cursor in visited:
                    break
                visited.add(cursor)
                ancestor = self.employees[cursor]
                if self._canonical_role(ancestor) == "SALES_LEAD":
                    return ancestor.id, ancestor.name
                cursor = self.parent_by_employee.get(cursor)
            return None, None

        ref = getattr(user, "reporting_manager_id", None)
        cursor_emp = None
        if ref:
            if ref in self.employee_by_user:
                cursor_emp = self.employee_by_user[ref]
            elif ref in self.employees:
                cursor_emp = self.employees[ref]
        visited = set()
        while cursor_emp is not None and cursor_emp.id not in visited:
            visited.add(cursor_emp.id)
            if self._canonical_role(cursor_emp) == "SALES_LEAD":
                return cursor_emp.id, cursor_emp.name
            next_id = self.parent_by_employee.get(cursor_emp.id)
            cursor_emp = self.employees.get(next_id) if next_id else None
        return None, None

    def build(self, user: User) -> UserDetailOut:
        emp = self.employee_by_user.get(user.id)

        # Preserve the original reporting-manager fields.
        reporting_mgr_id = user.reporting_manager_id or (emp.reporting_manager_id if emp else None)
        reporting_mgr_name = None
        reporting_mgr_role = None

        if reporting_mgr_id:
            mgr_user = self.users.get(reporting_mgr_id)
            if mgr_user:
                reporting_mgr_role = mgr_user.role
                mgr_emp = self.employee_by_user.get(mgr_user.id)
                reporting_mgr_name = mgr_emp.name if mgr_emp and mgr_emp.name else mgr_user.username

        # Legacy manager resolution
        manager_name = reporting_mgr_name
        manager_id = reporting_mgr_id
        if emp and emp.manager_id and not manager_name:
            mgr = self.employees.get(emp.manager_id)
            if mgr:
                manager_name = mgr.name
                manager_id = mgr.id

        reporting_to_employee_id, reporting_to_name, reporting_to_role = self._reporting_to(
            user, emp
        )
        sales_lead_id, sales_lead_name = self._sales_lead_ancestor(user, emp)
        direct_reports_count = self.direct_reports_count.get(user.id, 0)

        dept = user.department or (emp.department if emp else None) or get_department_for_role(user.role)

        return UserDetailOut(
            id=user.id,
            employee_id=emp.id if emp else None,
            name=emp.name if emp and emp.name else user.username,
            email=emp.email if emp and emp.email else f"{user.username}@company.com",
            username=user.username,
            role=user.role,
            department=dept,
            reporting_manager_id=reporting_mgr_id,
            reporting_manager_name=reporting_mgr_name,
            reporting_manager_role=reporting_mgr_role,
            manager_id=manager_id,
            manager_name=manager_name,
            reporting_to_employee_id=reporting_to_employee_id,
            reporting_to_name=reporting_to_name,
            reporting_to_role=reporting_to_role,
            sales_lead_id=sales_lead_id,
            sales_lead_name=sales_lead_name,
            direct_reports_count=direct_reports_count,
            status="ACTIVE" if user.is_active else "INACTIVE",
            is_active=user.is_active,
            phone=emp.phone if emp else None,
            created_at=user.created_at,
            last_login=user.last_login
        )


def build_user_detail(user: User, db: Session) -> UserDetailOut:
    return _UserDirectory(db).build(user)


def assert_can_manage_bd_user(user: User, current_user: User, db: Session) -> None:
    """Block non-special admins from modifying Business Development accounts."""
    emp = db.query(Employee).filter(Employee.user_id == user.id).first()
    is_bd_user = bool(
        (emp and employee_is_bd(emp))
        or normalize_department(user.department) == "BUSINESS_DEVELOPMENT"
        or normalize_role(user.role) in {"BD_MANAGER", "BD_EXECUTIVE", "BD"}
    )
    if is_bd_user and not is_bd_special_admin(current_user, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: only the BD special admin can manage BD users.",
        )


@router.get("/eligible-managers")
def list_eligible_managers(
    role: str = Query(..., description="Role to find eligible managers for"),
    department: Optional[str] = Query(None),
    exclude_user_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN", "SALES_MANAGER", "SUPPORT_MANAGER", "MANAGER"]))
):
    """
    Returns active managers eligible for the given role, preventing circular loops and self-assignment.

    BD manager lookups are restricted to the BD special admin so a normal
    Admin cannot enumerate BD employees through this endpoint.
    """
    bd_role_request = normalize_role(role) in {"BD_MANAGER", "BD_EXECUTIVE", "BD"}
    bd_department_request = (
        normalize_department(department) == "BUSINESS_DEVELOPMENT"
        if department
        else False
    )
    if (bd_role_request or bd_department_request) and not is_bd_special_admin(
        current_user, db
    ):
        return []
    return get_eligible_managers(role=role, department=department, exclude_user_id=exclude_user_id, db=db)

@router.get("", response_model=List[UserDetailOut])
@router.get("/", response_model=List[UserDetailOut])
def list_users(
    department: Optional[str] = Query(None, description="Filter users by department"),
    role: Optional[str] = Query(None, description="Filter users by role"),
    status: Optional[str] = Query(None, description="Filter users by status"),
    search: Optional[str] = Query(None, description="Search by name, email, or username"),
    sales_lead_id: Optional[int] = Query(None, description="Filter users under a Sales Lead hierarchy"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN", "SALES_MANAGER", "SALES_LEAD", "SUPPORT_MANAGER", "MANAGER"]))
):
    """
    Lists all CRM users with linked Employee profile, role, department, status, and last login.

    Business Development users are isolated exactly like BD leads: a BD user
    only sees their BD team, every other user (including a normal Admin) never
    sees BD users, and the BD special admin can audit both.
    """
    query = db.query(User)

    if user_is_bd(current_user, db):
        scope_emp_ids = get_bd_scope_employee_ids(current_user, db)
        scope_user_ids = (
            select(Employee.user_id).where(Employee.id.in_(scope_emp_ids))
            if scope_emp_ids
            else None
        )
        if scope_user_ids is None:
            return []
        query = query.filter(User.id.in_(scope_user_ids))
    elif not is_bd_special_admin(current_user, db):
        bd_employee_ids = get_bd_employee_ids(db)
        if bd_employee_ids:
            query = query.filter(
                ~User.id.in_(
                    select(Employee.user_id).where(
                        Employee.id.in_(bd_employee_ids),
                        Employee.user_id.isnot(None),
                    )
                )
            )
        query = query.filter(
            or_(
                User.role.notin_(["BD_MANAGER", "BD_EXECUTIVE", "BD"]),
                User.role.is_(None),
            )
        )

    # Effective Sales hierarchy roles (Manager, Lead, Executive) always see
    # only the accounts linked to their authorized Sales branch plus self.
    sales_role = resolve_sales_hierarchy_role(current_user, db=db)
    if sales_role is not None:
        team_employee_ids = get_sales_hierarchy_team_employee_ids(current_user, db)
        team_user_ids = {current_user.id}
        if team_employee_ids:
            team_user_ids.update(
                user_id
                for (user_id,) in db.query(Employee.user_id)
                .filter(
                    Employee.id.in_(team_employee_ids),
                    Employee.user_id.isnot(None),
                )
                .all()
            )
        query = query.filter(User.id.in_(team_user_ids))

    if not isinstance(sales_lead_id, int) or isinstance(sales_lead_id, bool):
        # Unresolved FastAPI Query defaults appear when handlers are invoked
        # directly in backend tests instead of through request validation.
        sales_lead_id = None

    if sales_lead_id is not None:
        _, lead_scope_employee_ids = resolve_sales_lead_filter_scope(
            current_user, sales_lead_id, db
        )
        lead_user_ids = set()
        if lead_scope_employee_ids:
            lead_user_ids.update(
                user_id
                for (user_id,) in db.query(Employee.user_id)
                .filter(
                    Employee.id.in_(lead_scope_employee_ids),
                    Employee.user_id.isnot(None),
                )
                .all()
            )
        if lead_user_ids:
            query = query.filter(User.id.in_(lead_user_ids))
        else:
            query = query.filter(User.id == -1)

    if department and department.upper() != "ALL":
        norm_dept = normalize_department(department)
        if norm_dept == DEPT_ADMINISTRATION:
            query = query.filter(User.department.in_([DEPT_ADMINISTRATION, "ADMIN"]))
        else:
            query = query.filter(User.department == norm_dept)
    if role and role.upper() != "ALL":
        query = query.filter(User.role == normalize_role(role))
    if status and status.upper() != "ALL":
        is_active = (status.upper() == "ACTIVE")
        query = query.filter(User.is_active == is_active)
    if search:
        s = f"%{search.strip()}%"
        query = query.outerjoin(Employee, Employee.user_id == User.id).filter(
            or_(
                User.username.ilike(s),
                Employee.name.ilike(s),
                Employee.email.ilike(s)
            )
        )
    users = query.order_by(desc(User.created_at)).all()
    directory = _UserDirectory(db)
    rows = []
    seen_user_ids = set()
    for user in users:
        if user.id in seen_user_ids:
            continue
        seen_user_ids.add(user.id)
        rows.append(directory.build(user))
    return rows

@router.post("", response_model=UserDetailOut, status_code=status.HTTP_201_CREATED)
@router.post("/", response_model=UserDetailOut, status_code=status.HTTP_201_CREATED)
def create_user(
    req_data: UserCreateRequest,
    req: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin)
):
    """
    Admin Endpoint: Creates a new Employee login credential.
    Performs secure password hashing, strict department/role & manager validation, and links User to Employee record.
    """
    username = req_data.username.strip().lower()
    email = req_data.email.strip().lower()

    # Check duplicates
    if db.query(User).filter(User.username == username).first():
        raise HTTPException(status_code=400, detail=f"Username '{username}' is already taken.")
    if db.query(Employee).filter(Employee.email == email).first():
        raise HTTPException(status_code=400, detail=f"Email '{email}' is already registered to another employee.")

    assert_user_quota(db, current_user.tenant_id)

    role = normalize_role(req_data.role)
    department = normalize_department(req_data.department) or get_department_for_role(role)

    if (
        department == "BUSINESS_DEVELOPMENT"
        or role in {"BD_MANAGER", "BD_EXECUTIVE", "BD"}
    ) and not is_bd_special_admin(current_user, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: only the BD special admin can create BD users.",
        )

    # 1. Validate department and role combination
    dept_ok, dept_err = validate_department_and_role(department, role, current_user)
    if not dept_ok:
        raise HTTPException(status_code=400, detail=dept_err)

    reporting_mgr_id = req_data.reporting_manager_id or req_data.manager_id
    if role == ROLE_ADMIN:
        reporting_mgr_id = None

    # 2. Strict reporting manager validation
    valid, err_msg = validate_reporting_manager(
        user_id=None,
        role=role,
        department=department,
        reporting_manager_id=reporting_mgr_id,
        db=db
    )
    if not valid:
        raise HTTPException(status_code=400, detail=err_msg)

    is_active = (req_data.status.upper() == "ACTIVE")
    hashed_pwd = hash_password(req_data.password)

    # Resolve manager's employee record if any
    mgr_emp = None
    if reporting_mgr_id:
        mgr_emp = db.query(Employee).filter(Employee.user_id == reporting_mgr_id).first()

    # 1. Create User
    new_user = User(
        username=username,
        hashed_password=hashed_pwd,
        role=role,
        department=department,
        reporting_manager_id=reporting_mgr_id,
        is_active=is_active,
        created_at=datetime.utcnow()
    )
    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    # 2. Create Linked Employee
    new_employee = Employee(
        user_id=new_user.id,
        manager_id=mgr_emp.id if mgr_emp else reporting_mgr_id,
        reporting_manager_id=reporting_mgr_id,
        department=department,
        name=req_data.name.strip(),
        email=email,
        phone=req_data.phone,
        username=username,
        role=role,
        status="ACTIVE" if is_active else "INACTIVE",
        created_at=datetime.utcnow()
    )
    db.add(new_employee)
    db.commit()
    db.refresh(new_employee)

    _sync_internal_chat(db)

    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="USER_CREATE",
        entity_type="USER",
        entity_id=new_user.id,
        details=f"Admin {current_user.username} created login for {req_data.name} (Role: {new_user.role}, Dept: {department}, Manager ID: {reporting_mgr_id}).",
        ip_address=req.client.host if req.client else None
    )

    return build_user_detail(new_user, db)

@router.put("/{user_id}", response_model=UserDetailOut)
def update_user(
    user_id: int,
    req_data: UserUpdateRequest,
    req: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin)
):
    """
    Admin Endpoint: Updates user profile, role, status, or linked manager with strict RBAC rules.
    """
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")

    emp = db.query(Employee).filter(Employee.user_id == user.id).first()

    # Username change (login credential) — must stay unique across the platform
    target_username = user.username
    if req_data.username is not None:
        target_username = req_data.username.strip().lower()
        if not target_username:
            raise HTTPException(status_code=400, detail="Username cannot be empty.")
        duplicate = db.query(User).filter(
            User.username == target_username,
            User.id != user.id
        ).first()
        if duplicate:
            raise HTTPException(
                status_code=400,
                detail=f"Username '{target_username}' is already taken."
            )

    target_role = normalize_role(req_data.role) if req_data.role else user.role
    target_dept = normalize_department(req_data.department) if req_data.department is not None else (normalize_department(user.department) or get_department_for_role(target_role))

    current_is_bd = bool(
        (emp and employee_is_bd(emp))
        or normalize_department(user.department) == "BUSINESS_DEVELOPMENT"
        or normalize_role(user.role) in {"BD_MANAGER", "BD_EXECUTIVE", "BD"}
    )
    target_is_bd = bool(
        target_dept == "BUSINESS_DEVELOPMENT"
        or target_role in {"BD_MANAGER", "BD_EXECUTIVE", "BD"}
    )
    if (current_is_bd or target_is_bd) and not is_bd_special_admin(
        current_user, db
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: only the BD special admin can manage BD users.",
        )

    # Validate department and role combination
    dept_ok, dept_err = validate_department_and_role(target_dept, target_role, current_user)
    if not dept_ok:
        raise HTTPException(status_code=400, detail=dept_err)

    # Manager id resolution
    target_manager_id = user.reporting_manager_id
    if req_data.reporting_manager_id is not None:
        target_manager_id = req_data.reporting_manager_id
    elif req_data.manager_id is not None:
        target_manager_id = req_data.manager_id

    if target_role == ROLE_ADMIN:
        target_manager_id = None

    # Status check
    new_status = req_data.status.upper() if req_data.status else None
    if new_status == "INACTIVE" and user.is_active:
        active_reports = db.query(User).filter(
            User.reporting_manager_id == user.id,
            User.is_active == True
        ).count()
        if active_reports > 0:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot deactivate user '{user.username}' because they have {active_reports} active direct report(s). Please reassign their reports to another active manager first."
            )

    # Validate reporting manager
    valid, err_msg = validate_reporting_manager(
        user_id=user.id,
        role=target_role,
        department=target_dept,
        reporting_manager_id=target_manager_id,
        db=db
    )
    if not valid:
        raise HTTPException(status_code=400, detail=err_msg)

    # Apply updates
    user.username = target_username
    user.role = target_role
    user.department = target_dept
    user.reporting_manager_id = target_manager_id
    if emp:
        emp.username = target_username
        emp.role = target_role
        emp.department = target_dept
        emp.reporting_manager_id = target_manager_id
        if target_manager_id:
            mgr_emp = db.query(Employee).filter(Employee.user_id == target_manager_id).first()
            emp.manager_id = mgr_emp.id if mgr_emp else target_manager_id
        else:
            emp.manager_id = None

    if new_status:
        user.is_active = (new_status == "ACTIVE")
        if emp:
            emp.status = "ACTIVE" if user.is_active else "INACTIVE"

    if req_data.password:
        user.hashed_password = hash_password(req_data.password)

    if emp:
        if req_data.name: emp.name = req_data.name.strip()
        if req_data.email: emp.email = req_data.email.strip().lower()
        if req_data.phone is not None: emp.phone = req_data.phone

    db.commit()
    db.refresh(user)

    _sync_internal_chat(db)

    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="USER_UPDATE",
        entity_type="USER",
        entity_id=user.id,
        details=f"Admin {current_user.username} updated user #{user.id} ({user.username}). Role: {user.role}, Dept: {user.department}, Manager: {user.reporting_manager_id}, Active: {user.is_active}.",
        ip_address=req.client.host if req.client else None
    )

    return build_user_detail(user, db)

@router.post("/{user_id}/reassign-reports")
def reassign_user_reports(
    user_id: int,
    body: ReassignReportsRequest,
    req: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin)
):
    """
    Admin Endpoint: Safely reassigns all direct reports of user_id to new_manager_id.
    """
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")

    assert_can_manage_bd_user(user, current_user, db)

    count = reassign_manager_reports(old_manager_id=user_id, new_manager_id=body.new_manager_id, db=db)
    _sync_internal_chat(db)

    new_mgr = db.query(User).filter(User.id == body.new_manager_id).first()
    new_mgr_name = new_mgr.username if new_mgr else f"#{body.new_manager_id}"

    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="REASSIGN_REPORTS",
        entity_type="USER",
        entity_id=user.id,
        details=f"Admin {current_user.username} reassigned {count} direct reports of {user.username} to {new_mgr_name}.",
        ip_address=req.client.host if req.client else None
    )

    return {
        "message": f"Successfully reassigned {count} direct report(s) to {new_mgr_name}.",
        "reassigned_count": count
    }

@router.post("/{user_id}/toggle-status", response_model=UserDetailOut)
def toggle_user_status(
    user_id: int,
    req: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin)
):
    """
    Admin Endpoint: Activates or Deactivates a user account.
    """
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")

    assert_can_manage_bd_user(user, current_user, db)

    if user.id == current_user.id:
        raise HTTPException(status_code=400, detail="Cannot deactivate your own logged-in admin account.")

    # If deactivating, check if user has active reports
    if user.is_active:
        active_reports = db.query(User).filter(
            User.reporting_manager_id == user.id,
            User.is_active == True
        ).count()
        if active_reports > 0:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot deactivate user '{user.username}' because they have {active_reports} active direct report(s). Please reassign their reports to another active manager first."
            )

    user.is_active = not user.is_active
    emp = db.query(Employee).filter(Employee.user_id == user.id).first()
    if emp:
        emp.status = "ACTIVE" if user.is_active else "INACTIVE"

    db.commit()

    _sync_internal_chat(db)

    action_label = "ACTIVATED" if user.is_active else "DEACTIVATED"
    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="USER_STATUS_TOGGLE",
        entity_type="USER",
        entity_id=user.id,
        details=f"Admin {current_user.username} {action_label} user account #{user.id} ({user.username}).",
        ip_address=req.client.host if req.client else None
    )

    return build_user_detail(user, db)

@router.post("/{user_id}/reset-password", response_model=UserDetailOut)
def reset_password(
    user_id: int,
    body: PasswordResetRequest,
    req: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin)
):
    """
    Admin Endpoint: Resets password for a user.
    """
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")

    assert_can_manage_bd_user(user, current_user, db)

    user.hashed_password = hash_password(body.new_password)
    db.commit()

    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="PASSWORD_RESET",
        entity_type="USER",
        entity_id=user.id,
        details=f"Admin {current_user.username} reset password for user #{user.id} ({user.username}).",
        ip_address=req.client.host if req.client else None
    )

    return build_user_detail(user, db)


@router.post("/{user_id}/reset-2fa")
def reset_user_two_factor(
    user_id: int,
    req: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Admin recovery path when a user loses their authenticator and codes."""
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")

    assert_can_manage_bd_user(user, current_user, db)
    removed = reset_two_factor(db, user.id)

    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="TWO_FACTOR_RESET",
        entity_type="USER",
        entity_id=user.id,
        details=(
            f"Admin {current_user.username} reset two-factor authentication "
            f"for user #{user.id} ({user.username})."
        ),
        ip_address=req.client.host if req.client else None,
    )
    return {
        "message": "Two-factor authentication reset." if removed else "Two-factor authentication was not configured.",
        "was_enabled": removed,
    }


@router.get("/audit-logs", response_model=List[AuditLogOut])
def get_audit_logs(
    limit: int = 100,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN", "MANAGER"]))
):
    """
    Admin/Manager Endpoint: Retrieves system audit logs.
    """
    logs = db.query(AuditLog).order_by(desc(AuditLog.created_at)).limit(limit).all()
    return logs

@router.delete("/{user_id}")
def delete_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    from services.delete_request_service import handle_entity_deletion
    u = db.query(User).filter(User.id == user_id).first()
    if not u:
        raise HTTPException(status_code=404, detail="User not found.")

    assert_can_manage_bd_user(u, current_user, db)

    if u.id == current_user.id:
        raise HTTPException(status_code=400, detail="Cannot delete your own logged-in user account.")

    def do_delete():
        emp = db.query(Employee).filter(Employee.user_id == u.id).first()
        if emp:
            db.delete(emp)
        db.delete(u)
        db.commit()
        _sync_internal_chat(db)

    return handle_entity_deletion(
        db=db,
        current_user=current_user,
        entity_type="USER",
        entity_id=u.id,
        entity_name=u.username,
        delete_fn=do_delete
    )
