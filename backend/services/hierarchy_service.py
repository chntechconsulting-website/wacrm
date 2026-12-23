import logging
from typing import List, Optional, Tuple, Set, Dict, Any
from sqlalchemy.orm import Session
from sqlalchemy import or_
from fastapi import HTTPException, status

from models.user import User
from models.employee import Employee

logger = logging.getLogger("hierarchy_service")

ROLE_ADMIN = "ADMIN"
ROLE_SALES_MANAGER = "SALES_MANAGER"
ROLE_SALES_LEAD = "SALES_LEAD"
ROLE_SALES_EXECUTIVE = "SALES_EXECUTIVE"
ROLE_SUPPORT_MANAGER = "SUPPORT_MANAGER"
ROLE_SUPPORT_EXECUTIVE = "SUPPORT_EXECUTIVE"
ROLE_META_REVIEWER = "META_REVIEWER"
ROLE_BD_MANAGER = "BD_MANAGER"
ROLE_BD_EXECUTIVE = "BD_EXECUTIVE"

DEPT_ADMINISTRATION = "ADMINISTRATION"
DEPT_ADMIN = "ADMIN"
DEPT_SALES = "SALES"
DEPT_SUPPORT = "SUPPORT"
DEPT_FINANCE = "FINANCE"
DEPT_BUSINESS_DEVELOPMENT = "BUSINESS_DEVELOPMENT"

VALID_DEPARTMENTS = [
    DEPT_ADMINISTRATION,
    DEPT_SALES,
    DEPT_SUPPORT,
    DEPT_FINANCE,
    DEPT_BUSINESS_DEVELOPMENT,
]

ADMIN_ROLES = {"ADMIN"}
SALES_MANAGER_ROLES = {"SALES_MANAGER", "MANAGER"}
SALES_LEAD_ROLES = {"SALES_LEAD"}
SALES_EXECUTIVE_ROLES = {"SALES_EXECUTIVE", "SALES", "EMPLOYEE"}
SUPPORT_MANAGER_ROLES = {"SUPPORT_MANAGER"}
SUPPORT_EXECUTIVE_ROLES = {"SUPPORT_EXECUTIVE", "SUPPORT"}
BD_MANAGER_ROLES = {"BD_MANAGER"}
BD_EXECUTIVE_ROLES = {"BD_EXECUTIVE", "BD"}

DEPARTMENT_ROLES_MAP = {
    DEPT_ADMINISTRATION: [ROLE_ADMIN, ROLE_META_REVIEWER],
    "ADMIN": [ROLE_ADMIN, ROLE_META_REVIEWER],
    DEPT_SALES: [ROLE_SALES_MANAGER, ROLE_SALES_LEAD, ROLE_SALES_EXECUTIVE, "MANAGER", "SALES", "EMPLOYEE"],
    DEPT_SUPPORT: [ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE, "SUPPORT"],
    DEPT_FINANCE: ["FINANCE"],
    DEPT_BUSINESS_DEVELOPMENT: [ROLE_BD_MANAGER, ROLE_BD_EXECUTIVE],
}

def normalize_role(role_name: Optional[str]) -> str:
    r = (role_name or "").strip().upper()
    if r in ADMIN_ROLES:
        return ROLE_ADMIN
    if r in SALES_MANAGER_ROLES:
        return ROLE_SALES_MANAGER
    if r in SALES_LEAD_ROLES:
        return ROLE_SALES_LEAD
    if r in SALES_EXECUTIVE_ROLES:
        return ROLE_SALES_EXECUTIVE
    if r in SUPPORT_MANAGER_ROLES:
        return ROLE_SUPPORT_MANAGER
    if r in SUPPORT_EXECUTIVE_ROLES:
        return ROLE_SUPPORT_EXECUTIVE
    if r in BD_MANAGER_ROLES:
        return ROLE_BD_MANAGER
    if r in BD_EXECUTIVE_ROLES:
        return ROLE_BD_EXECUTIVE
    return r

def normalize_department(dept: Optional[str]) -> Optional[str]:
    if not dept:
        return None
    d = dept.strip().upper().replace("-", "_").replace(" ", "_")
    if d in ["ADMIN", "ADMINISTRATION"]:
        return DEPT_ADMINISTRATION
    if d in ["SALES", "SALE"]:
        return DEPT_SALES
    if d in ["SUPPORT"]:
        return DEPT_SUPPORT
    if d in ["FINANCE", "ACCOUNTS"]:
        return DEPT_FINANCE
    if d in ["BD", "BUSINESS_DEVELOPMENT", "BUSINESS_DEV", "BUSINESSDEV"]:
        return DEPT_BUSINESS_DEVELOPMENT
    return d

def get_department_for_role(role_name: Optional[str]) -> str:
    norm = normalize_role(role_name)
    if norm in [ROLE_ADMIN, ROLE_META_REVIEWER]:
        return DEPT_ADMINISTRATION
    if norm in [ROLE_SALES_MANAGER, ROLE_SALES_LEAD, ROLE_SALES_EXECUTIVE]:
        return DEPT_SALES
    if norm in [ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE]:
        return DEPT_SUPPORT
    if norm in [ROLE_BD_MANAGER, ROLE_BD_EXECUTIVE]:
        return DEPT_BUSINESS_DEVELOPMENT
    if norm == "FINANCE":
        return DEPT_FINANCE
    return DEPT_SALES

def validate_department_and_role(
    department: Optional[str],
    role: Optional[str],
    current_user: Optional[User] = None
) -> Tuple[bool, Optional[str]]:
    """
    Validates department and role consistency:
    - Department is a required field.
    - Department must be valid (Administration, Sales, Support, Finance).
    - Role must belong to the selected department.
    - Non-admin users cannot assign Administration department or Admin role.
    """
    if not department or not department.strip():
        return False, "Department is a required field."

    norm_dept = normalize_department(department)
    if norm_dept not in VALID_DEPARTMENTS:
        return False, f"Invalid department '{department}'. Must be one of: Administration, Sales, Support, Finance, Business Development."

    norm_role = normalize_role(role)
    allowed_roles = DEPARTMENT_ROLES_MAP.get(norm_dept, [])
    if norm_role not in allowed_roles:
        return False, f"Role '{role}' is not valid for department '{department}'. Compatible roles: {', '.join(allowed_roles)}."

    # Authorization enforcement: only Admin can assign Administration or Admin role
    if norm_dept == DEPT_ADMINISTRATION or norm_role == ROLE_ADMIN:
        if current_user and current_user.role != ROLE_ADMIN:
            return False, "Forbidden: Only Administrators can assign the Administration department or Admin role."

    return True, None

class _HierarchyGraph:
    """Cycle-safe reporting graph spanning both User and Employee links.

    Older rows store the reporting link in ``User.reporting_manager_id`` (a
    user id), while newer/employee-only rows use ``Employee.manager_id``
    (employee id) and ``Employee.reporting_manager_id`` (user id, or a legacy
    employee id).  Linking the two identities through equivalence edges lets
    every existing assignment style participate in one hierarchy traversal,
    including employees that don't have a linked User account.
    """

    def __init__(self, db: Session):
        self.users = {u.id: u for u in db.query(User).all()}
        self.employees = {e.id: e for e in db.query(Employee).all()}
        self.employee_by_user = {
            e.user_id: e for e in self.employees.values() if getattr(e, "user_id", None)
        }
        self.children: Dict[Any, Set[Any]] = {}

    def _add_edge(self, parent: Any, child: Any) -> None:
        if parent and child and parent != child:
            self.children.setdefault(parent, set()).add(child)

    def _resolve_ref(self, value: Optional[int], prefer: str) -> Any:
        if not value:
            return None
        if prefer == "user":
            if value in self.users:
                return ("user", value)
            if value in self.employees:
                return ("emp", value)
            return None
        if value in self.employees:
            return ("emp", value)
        if value in self.users:
            return ("user", value)
        return None

    def build(self) -> "_HierarchyGraph":
        for user in self.users.values():
            user_node = ("user", user.id)
            emp = self.employee_by_user.get(user.id)
            if emp is not None:
                emp_node = ("emp", emp.id)
                # Same person: moving between the account and employee record
                # is free in both directions.
                self._add_edge(user_node, emp_node)
                self._add_edge(emp_node, user_node)
            parent = self._resolve_ref(user.reporting_manager_id, prefer="user")
            if parent:
                self._add_edge(parent, user_node)

        for emp in self.employees.values():
            emp_node = ("emp", emp.id)
            user_node = ("user", emp.user_id) if emp.user_id in self.users else None
            if user_node:
                self._add_edge(user_node, emp_node)
                self._add_edge(emp_node, user_node)
            parent = self._resolve_ref(emp.manager_id, prefer="employee")
            if parent:
                self._add_edge(parent, emp_node)
            parent = self._resolve_ref(
                getattr(emp, "reporting_manager_id", None), prefer="user"
            )
            if parent:
                self._add_edge(parent, emp_node)
        return self

    def descendants(self, start_node: Any) -> Set[Any]:
        visited: Set[Any] = set()
        queue = [start_node]
        while queue:
            node = queue.pop(0)
            for child in self.children.get(node, ()):
                if child in visited:
                    continue
                visited.add(child)
                queue.append(child)
        return visited

    def path_to(self, start_node: Any, target_nodes: Set[Any]) -> Optional[List[Any]]:
        parents: Dict[Any, Any] = {start_node: None}
        queue = [start_node]
        while queue:
            node = queue.pop(0)
            if node in target_nodes:
                path = []
                curr = node
                while curr is not None:
                    path.append(curr)
                    curr = parents.get(curr)
                path.reverse()
                return path
            for child in self.children.get(node, ()):
                if child not in parents:
                    parents[child] = node
                    queue.append(child)
        return None

    def label(self, node: Any) -> str:
        kind, node_id = node
        if kind == "user":
            user = self.users.get(node_id)
            if user:
                return user.username
            return f"User#{node_id}"
        emp = self.employees.get(node_id)
        if emp:
            return emp.name or emp.username or f"Employee#{node_id}"
        return f"Employee#{node_id}"


def _user_for_employee(graph: _HierarchyGraph, employee: Optional[Employee]) -> Optional[User]:
    if not employee:
        return None
    if employee.user_id and employee.user_id in graph.users:
        return graph.users[employee.user_id]
    return None


def detect_circular_hierarchy(user_id: int, proposed_manager_id: int, db: Session) -> Tuple[bool, List[str]]:
    """
    Reject self-management and any proposed manager that is already a direct
    or indirect report of ``user_id``.

    Traversal covers all three legacy/current links across Users and Employees
    so a loop cannot be hidden by combining Employee and User relationships.
    """
    if user_id == proposed_manager_id:
        u = db.query(User).filter(User.id == user_id).first()
        name = u.username if u else f"User#{user_id}"
        return True, [name, name]

    graph = _HierarchyGraph(db).build()
    start_node = ("user", user_id)
    target_node = ("user", proposed_manager_id)
    if target_node in graph.descendants(start_node):
        path = graph.path_to(start_node, {target_node}) or [start_node, target_node]
        return True, [graph.label(node) for node in path]
    return False, []

def validate_reporting_manager(
    user_id: Optional[int],
    role: str,
    department: Optional[str],
    reporting_manager_id: Optional[int],
    db: Session
) -> Tuple[bool, Optional[str]]:
    """
    Strictly validates reporting manager rules:
    - Sales Lead: requires selecting an active Sales Manager.
    - Sales Executive: requires selecting an active Sales Lead or Sales Manager.
    - Support Executive: requires selecting an active Support Manager.
    - BD Executive: requires selecting an active BD Manager or Admin.
    - Sales Manager, Support Manager or BD Manager: requires selecting an active Admin.
    - Admin: does not require a reporting manager (should be None).
    - Prevents self-assignment.
    - Prevents inactive manager assignment.
    - Prevents circular reporting hierarchies.
    """
    norm_role = normalize_role(role)

    # Rule 4: Admin users do not require a reporting manager
    if norm_role == ROLE_ADMIN:
        return True, None

    # All non-admin roles MUST have a reporting manager
    if not reporting_manager_id:
        if norm_role == ROLE_SALES_LEAD:
            return False, "Sales Lead requires selecting an active Sales Manager as reporting manager."
        if norm_role == ROLE_SALES_EXECUTIVE:
            return False, "Sales Executive requires selecting an active Sales Lead or Sales Manager as reporting manager."
        elif norm_role == ROLE_SUPPORT_EXECUTIVE:
            return False, "Support Executive requires selecting an active Support Manager as reporting manager."
        elif norm_role == ROLE_BD_EXECUTIVE:
            return False, "BD Executive requires selecting an active BD Manager or Admin as reporting manager."
        elif norm_role in [ROLE_SALES_MANAGER, ROLE_SUPPORT_MANAGER, ROLE_BD_MANAGER]:
            display_title = {
                ROLE_SALES_MANAGER: "Sales Manager",
                ROLE_SUPPORT_MANAGER: "Support Manager",
                ROLE_BD_MANAGER: "BD Manager",
            }[norm_role]
            return False, f"{display_title} requires selecting an active Admin as reporting manager."
        else:
            return False, "Reporting manager is required for this role."

    # Prevent self-assignment
    if user_id and reporting_manager_id == user_id:
        return False, "A user cannot be their own reporting manager."

    # Check manager exists
    manager = db.query(User).filter(User.id == reporting_manager_id).first()
    if not manager:
        return False, f"Reporting manager user #{reporting_manager_id} not found."

    # Rule: Manager must be active
    if not manager.is_active:
        return False, f"Selected manager '{manager.username}' is inactive. Inactive managers cannot be assigned."

    mgr_norm_role = normalize_role(manager.role)

    # Rule 0: Sales Lead reports to an active Sales Manager
    if norm_role == ROLE_SALES_LEAD:
        if mgr_norm_role != ROLE_SALES_MANAGER:
            return False, f"Sales Lead must report to an active Sales Manager. User '{manager.username}' has role '{manager.role}'."
        if manager.department and normalize_department(manager.department) not in [DEPT_SALES, DEPT_ADMINISTRATION]:
            return False, f"Sales Lead reporting manager must be in Sales department. User '{manager.username}' is in '{manager.department}'."

    # Rule 1: Sales Executive reports to an active Sales Lead or Sales Manager
    elif norm_role == ROLE_SALES_EXECUTIVE:
        if mgr_norm_role not in (ROLE_SALES_LEAD, ROLE_SALES_MANAGER):
            return False, f"Sales Executive must report to an active Sales Lead or Sales Manager. User '{manager.username}' has role '{manager.role}'."
        if manager.department and normalize_department(manager.department) not in [DEPT_SALES, DEPT_ADMINISTRATION]:
            return False, f"Sales Executive reporting manager must be in Sales department. User '{manager.username}' is in '{manager.department}'."

    # Rule 2: Support Executive requires selecting an active Support Manager
    elif norm_role == ROLE_SUPPORT_EXECUTIVE:
        if mgr_norm_role != ROLE_SUPPORT_MANAGER:
            return False, f"Support Executive must report to an active Support Manager. User '{manager.username}' has role '{manager.role}'."
        if manager.department and normalize_department(manager.department) not in [DEPT_SUPPORT, DEPT_ADMINISTRATION]:
            return False, f"Support Executive reporting manager must be in Support department. User '{manager.username}' is in '{manager.department}'."

    # Rule 3: Sales Manager, Support Manager or BD Manager requires selecting an Admin
    elif norm_role in [ROLE_SALES_MANAGER, ROLE_SUPPORT_MANAGER, ROLE_BD_MANAGER]:
        if mgr_norm_role != ROLE_ADMIN:
            display_title = {
                ROLE_SALES_MANAGER: "Sales Manager",
                ROLE_SUPPORT_MANAGER: "Support Manager",
                ROLE_BD_MANAGER: "BD Manager",
            }[norm_role]
            return False, f"{display_title} must report to an active Admin. User '{manager.username}' has role '{manager.role}'."

    # Rule 2b: BD Executive reports to an active BD Manager or Admin.
    # Allowing an Admin here lets a BD Executive sit directly under the BD
    # owner without requiring a separate BD Manager layer.
    elif norm_role == ROLE_BD_EXECUTIVE:
        if mgr_norm_role not in (ROLE_BD_MANAGER, ROLE_ADMIN):
            return False, f"BD Executive must report to an active BD Manager or Admin. User '{manager.username}' has role '{manager.role}'."
        if manager.department and normalize_department(manager.department) not in [DEPT_BUSINESS_DEVELOPMENT, DEPT_ADMINISTRATION]:
            return False, f"BD Executive reporting manager must be in Business Development or Administration. User '{manager.username}' is in '{manager.department}'."

    # Rule 4: Finance and Meta reviewer users report to an active Admin
    elif norm_role in ["FINANCE", ROLE_META_REVIEWER]:
        if mgr_norm_role != ROLE_ADMIN:
            display_title = "Finance employees" if norm_role == "FINANCE" else "Meta reviewer accounts"
            return False, f"{display_title} must report to an active Admin. User '{manager.username}' has role '{manager.role}'."

    # Rule 7: Prevent circular reporting hierarchy
    if user_id:
        is_circular, cycle_path = detect_circular_hierarchy(user_id, reporting_manager_id, db)
        if is_circular:
            return False, f"Circular reporting hierarchy detected: {' -> '.join(cycle_path)}."

    return True, None

def get_all_subordinate_user_ids(manager_user_id: int, db: Session) -> List[int]:
    """Return every user ID reporting directly or indirectly to a user."""
    graph = _HierarchyGraph(db).build()
    descendants = graph.descendants(("user", manager_user_id))
    return sorted(
        node_id
        for kind, node_id in descendants
        if kind == "user" and node_id != manager_user_id
    )

def get_team_user_ids(user: User, db: Session) -> List[int]:
    """
    Returns user.id + all subordinate user IDs across both User and Employee
    reporting links. For an Admin, returns all user IDs.
    """
    norm_role = normalize_role(user.role)
    if norm_role == ROLE_ADMIN:
        return [u.id for u in db.query(User.id).all()]
    graph = _HierarchyGraph(db).build()
    descendants = graph.descendants(("user", user.id))
    team_ids = {user.id}
    team_ids.update(node_id for kind, node_id in descendants if kind == "user")
    return sorted(team_ids)

def get_team_employee_ids_from_user(user: User, db: Session) -> List[int]:
    """
    Returns employee IDs belonging to the user and all their subordinates
    through all supported reporting links, including employee-only records.
    For Admin, returns all employee IDs.
    """
    norm_role = normalize_role(user.role)
    if norm_role == ROLE_ADMIN:
        return [e.id for e in db.query(Employee.id).all()]
    graph = _HierarchyGraph(db).build()
    descendants = graph.descendants(("user", user.id))
    emp_ids = {node_id for kind, node_id in descendants if kind == "emp"}
    own_emp = graph.employee_by_user.get(user.id)
    if own_emp is not None:
        emp_ids.add(own_emp.id)
    return sorted(emp_ids)

def get_employee_team_ids(employee_id: int, db: Session) -> List[int]:
    """Return an employee plus every direct/indirect subordinate employee.

    Uses the same cycle-safe graph as the User-based team traversal so an
    employee-only Sales Lead (without a linked login User) still has a team.
    """
    if not employee_id:
        return []
    graph = _HierarchyGraph(db).build()
    start = ("emp", employee_id)
    emp_ids = {employee_id}
    for kind, node_id in graph.descendants(start):
        if kind == "emp":
            emp_ids.add(node_id)
    return sorted(emp_ids)


# ---------------------------------------------------------------------------
# Shared Sales hierarchy resolution
# ---------------------------------------------------------------------------
_SALES_HIERARCHY_ROLES = (ROLE_SALES_MANAGER, ROLE_SALES_LEAD, ROLE_SALES_EXECUTIVE)
_SALES_HIERARCHY_PRIORITY = {
    ROLE_SALES_MANAGER: 3,
    ROLE_SALES_LEAD: 2,
    ROLE_SALES_EXECUTIVE: 1,
}
_ADMIN_RAW_ROLES = {"ADMIN", "SUPERADMIN", "SUPER_ADMIN", "SUPER ADMIN"}
_NON_SALES_RAW_ROLES = {
    "SUPPORT_MANAGER",
    "SUPPORT_EXECUTIVE",
    "SUPPORT",
    "FINANCE",
    "FINANCE_MANAGER",
    "FINANCE_EXECUTIVE",
    "ACCOUNTS",
    ROLE_BD_MANAGER,
    ROLE_BD_EXECUTIVE,
    "BD",
    ROLE_META_REVIEWER,
    "ADMINISTRATION",
}
_NON_SALES_CANONICAL_ROLES = {
    ROLE_ADMIN,
    ROLE_SUPPORT_MANAGER,
    ROLE_SUPPORT_EXECUTIVE,
    ROLE_BD_MANAGER,
    ROLE_BD_EXECUTIVE,
    ROLE_META_REVIEWER,
    "SUPPORT",
    "FINANCE",
    "FINANCE_MANAGER",
    "FINANCE_EXECUTIVE",
    "ACCOUNTS",
    "BD",
    "ADMINISTRATION",
}


def resolve_sales_hierarchy_role(
    user: User,
    employee: Optional[Employee] = None,
    db: Optional[Session] = None,
) -> Optional[str]:
    """Resolve the canonical Sales hierarchy role for a login user.

    Returns ``SALES_MANAGER``, ``SALES_LEAD`` or ``SALES_EXECUTIVE`` only when
    every raw role on the linked User/Employee record is a valid Sales role
    and the effective department is Sales. Admin/Superadmin and any non-Sales
    role resolve to ``None``.
    """
    if user is None:
        return None
    if employee is None and db is not None:
        employee = (
            db.query(Employee).filter(Employee.user_id == user.id).first()
        )

    raw_roles = []
    for candidate in (
        getattr(user, "role", None),
        getattr(employee, "role", None) if employee is not None else None,
    ):
        token = (candidate or "").strip().upper()
        if token and token not in raw_roles:
            raw_roles.append(token)
    if not raw_roles:
        return None
    if any(raw in _ADMIN_RAW_ROLES for raw in raw_roles):
        return None

    canonical_roles: Set[str] = set()
    for raw in raw_roles:
        if raw in _NON_SALES_RAW_ROLES:
            return None
        norm = normalize_role(raw)
        if norm in _NON_SALES_CANONICAL_ROLES:
            return None
        if norm not in _SALES_HIERARCHY_ROLES:
            return None
        canonical_roles.add(norm)
    if not canonical_roles:
        return None

    explicit_emp_dept = (
        normalize_department(getattr(employee, "department", None))
        if employee is not None
        else None
    )
    explicit_user_dept = normalize_department(getattr(user, "department", None))
    if explicit_emp_dept:
        effective_department = explicit_emp_dept
    elif explicit_user_dept:
        effective_department = explicit_user_dept
    else:
        fallback_role = (
            getattr(employee, "role", None) if employee is not None else None
        ) or getattr(user, "role", None)
        effective_department = (
            normalize_department(get_department_for_role(fallback_role)) or DEPT_SALES
        )
    if effective_department != DEPT_SALES:
        return None

    return max(
        canonical_roles,
        key=lambda role_name: _SALES_HIERARCHY_PRIORITY.get(role_name, 0),
    )


def get_sales_roster_employee_ids(db: Session) -> List[int]:
    """Return Employee IDs in the Sales roster (excluding BD and Admin)."""
    # Imported lazily because department_service imports hierarchy_service.
    from services.business_development_service import employee_is_bd
    from services.department_service import employee_department

    roster_ids: List[int] = []
    for employee in db.query(Employee).order_by(Employee.id.asc()).all():
        if employee_is_bd(employee):
            continue
        raw_role = (employee.role or "").strip().upper()
        if raw_role in _ADMIN_RAW_ROLES:
            continue
        if normalize_role(employee.role) == ROLE_ADMIN:
            continue
        if employee_department(employee) != DEPT_SALES:
            continue
        roster_ids.append(employee.id)
    return roster_ids


def get_sales_hierarchy_team_employee_ids(user: User, db: Session) -> List[int]:
    """Return the Sales roster employees visible to a Sales actor.

    Sales Managers and Sales Leads see their full reporting hierarchy branch;
    Sales Executives see only their own employee record.  Non-Sales users and
    Admins get an empty list here (Admins use the shared roster helper).
    """
    if not user:
        return []
    sales_role = resolve_sales_hierarchy_role(user, db=db)
    if sales_role is None:
        return []
    roster_ids = set(get_sales_roster_employee_ids(db))
    own_emp = db.query(Employee).filter(Employee.user_id == user.id).first()
    if sales_role == ROLE_SALES_EXECUTIVE:
        if own_emp is not None and own_emp.id in roster_ids:
            return [own_emp.id]
        return []
    team_ids = set(get_team_employee_ids_from_user(user, db))
    if own_emp is not None:
        team_ids.add(own_emp.id)
    return sorted(team_ids & roster_ids)


def resolve_sales_lead_filter_scope(
    user: User,
    sales_lead_id: Optional[int],
    db: Session,
) -> Tuple[Employee, List[int]]:
    """Validate a Sales Lead filter and return its authorized employee scope."""
    try:
        lead_id = int(sales_lead_id)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sales Lead not found.",
        )

    lead = db.query(Employee).filter(Employee.id == lead_id).first()
    roster_ids = set(get_sales_roster_employee_ids(db))
    if (
        not lead
        or lead_id not in roster_ids
        or normalize_role(lead.role) != ROLE_SALES_LEAD
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sales Lead not found.",
        )

    raw_role = (getattr(user, "role", None) or "").strip().upper()
    if raw_role in _ADMIN_RAW_ROLES:
        authorized_ids = set(roster_ids)
    elif resolve_sales_hierarchy_role(user, db=db) is not None:
        authorized_ids = set(get_sales_hierarchy_team_employee_ids(user, db))
    else:
        authorized_ids = set()

    if lead_id not in authorized_ids:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Access forbidden: Sales Lead is outside your authorized "
                "Sales scope."
            ),
        )

    team_ids = (set(get_employee_team_ids(lead_id, db)) & authorized_ids) | {lead_id}
    return lead, sorted(team_ids)


def get_sales_lead_scope_employee_ids(
    user: User, db: Session
) -> Optional[List[int]]:
    """Return the Sales employee scope for the caller's effective Sales role.

    ``None`` means the caller is not an effective Sales hierarchy actor.
    """
    sales_role = resolve_sales_hierarchy_role(user, db=db)
    if sales_role is None:
        return None
    return get_sales_hierarchy_team_employee_ids(user, db)

def get_eligible_managers(
    role: str,
    department: Optional[str] = None,
    exclude_user_id: Optional[int] = None,
    db: Session = None
) -> List[Dict[str, Any]]:
    """
    Returns active users eligible to be reporting managers for a specified role:
    - Sales Lead -> active Sales Managers
    - Sales Executive -> active Sales Leads or Sales Managers
    - Support Executive -> active Support Managers
    - BD Executive -> active BD Managers or Admins
    - Sales Manager, Support Manager or BD Manager -> active Admins
    - Admin -> []
    Filters out exclude_user_id and all its subordinates to prevent circular hierarchies.
    """
    norm_role = normalize_role(role)
    if norm_role == ROLE_ADMIN:
        return []

    target_roles = []
    target_depts = []

    if norm_role == ROLE_SALES_LEAD:
        target_roles = list(SALES_MANAGER_ROLES)
        target_depts = [DEPT_SALES, "SALES"]
    elif norm_role == ROLE_SALES_EXECUTIVE:
        target_roles = list(SALES_LEAD_ROLES | SALES_MANAGER_ROLES)
        target_depts = [DEPT_SALES, "SALES"]
    elif norm_role == ROLE_SUPPORT_EXECUTIVE:
        target_roles = list(SUPPORT_MANAGER_ROLES)
        target_depts = [DEPT_SUPPORT, "SUPPORT"]
    elif norm_role == ROLE_BD_EXECUTIVE:
        target_roles = list(BD_MANAGER_ROLES | ADMIN_ROLES)
        target_depts = [
            DEPT_BUSINESS_DEVELOPMENT,
            "BD",
            DEPT_ADMINISTRATION,
            "ADMIN",
        ]
    elif norm_role in [
        ROLE_SALES_MANAGER,
        ROLE_SUPPORT_MANAGER,
        ROLE_BD_MANAGER,
        "FINANCE",
        ROLE_META_REVIEWER,
    ]:
        target_roles = list(ADMIN_ROLES)
        target_depts = [DEPT_ADMINISTRATION, "ADMIN"]
    else:
        target_roles = list(
            ADMIN_ROLES | SALES_MANAGER_ROLES | SALES_LEAD_ROLES | SUPPORT_MANAGER_ROLES | BD_MANAGER_ROLES
        )

    # Exclude user and all subordinates
    excluded_ids = set()
    if exclude_user_id:
        excluded_ids.add(exclude_user_id)
        subordinates = get_all_subordinate_user_ids(exclude_user_id, db)
        excluded_ids.update(subordinates)

    q = db.query(User).filter(
        User.role.in_(target_roles),
        User.is_active == True
    )
    if target_depts:
        q = q.filter(or_(User.department.in_(target_depts), User.department.is_(None)))
    if excluded_ids:
        q = q.filter(~User.id.in_(list(excluded_ids)))

    managers = q.order_by(User.username).all()
    results = []
    for m in managers:
        emp = db.query(Employee).filter(Employee.user_id == m.id).first()
        results.append({
            "id": m.id,
            "username": m.username,
            "name": emp.name if emp else m.username,
            "role": m.role,
            "department": m.department or get_department_for_role(m.role),
            "email": emp.email if emp else f"{m.username}@company.com"
        })
    return results

def reassign_manager_reports(old_manager_id: int, new_manager_id: int, db: Session) -> int:
    """
    Reassigns all direct reports of old_manager_id to new_manager_id.
    """
    new_mgr = db.query(User).filter(User.id == new_manager_id).first()
    if not new_mgr:
        raise HTTPException(status_code=404, detail="New reporting manager not found.")
    if not new_mgr.is_active:
        raise HTTPException(status_code=400, detail="Cannot reassign to an inactive manager.")

    reports = db.query(User).filter(User.reporting_manager_id == old_manager_id).all()
    count = 0
    new_mgr_emp = db.query(Employee).filter(Employee.user_id == new_manager_id).first()

    for r in reports:
        # Validate that new manager is suitable for r's role
        ok, err = validate_reporting_manager(r.id, r.role, r.department, new_manager_id, db)
        if not ok:
            raise HTTPException(status_code=400, detail=f"Cannot reassign user '{r.username}': {err}")

        r.reporting_manager_id = new_manager_id
        emp = db.query(Employee).filter(Employee.user_id == r.id).first()
        if emp:
            emp.reporting_manager_id = new_manager_id
            if new_mgr_emp:
                emp.manager_id = new_mgr_emp.id
        count += 1

    db.commit()
    return count


def get_authorized_performance_employee_ids(user: User, db: Session) -> Optional[List[int]]:
    """
    Returns authorized employee IDs for Employee Performance & Monitoring:
    - Admin: None (company-wide access across all departments).
    - Sales Manager: strictly their assigned Sales team and reporting hierarchy (manager + subordinates).
    - Sales Executive: strictly their own performance metrics ([current_user_emp.id]).
    - Support Manager: strictly their assigned Support team and reporting hierarchy (manager + subordinates).
    - Support Executive: strictly their own performance metrics ([current_user_emp.id]).
    - Finance: follows configured role permissions on employees module; does not grant company-wide unless explicitly configured.
    """
    norm_role = normalize_role(user.role)

    # 1. Admin has company-wide access to all employees across all departments,
    # except the independent BD department. Only a BD-granted Admin sees BD
    # employees here; every other Admin must not receive BD performance data.
    if norm_role == ROLE_ADMIN:
        from services.business_development_service import (
            get_bd_employee_ids,
            is_bd_special_admin,
        )

        if is_bd_special_admin(user, db):
            return None
        bd_employee_ids = set(get_bd_employee_ids(db))
        if not bd_employee_ids:
            return None
        all_ids = [employee_id for (employee_id,) in db.query(Employee.id).all()]
        return [employee_id for employee_id in all_ids if employee_id not in bd_employee_ids]

    emp = db.query(Employee).filter(Employee.user_id == user.id).first()
    if not emp:
        return []

    from services.permission_service import get_user_view_scope
    scope = get_user_view_scope(user, "employees", db)

    # 1b. Effective Sales hierarchy roles are always restricted to the shared
    # Sales reporting branch, even if role permissions were widened.
    sales_role = resolve_sales_hierarchy_role(user, employee=emp, db=db)
    if sales_role in (ROLE_SALES_MANAGER, ROLE_SALES_LEAD):
        return get_sales_hierarchy_team_employee_ids(user, db)
    if sales_role == ROLE_SALES_EXECUTIVE:
        roster_ids = set(get_sales_roster_employee_ids(db))
        if scope == "team":
            team_ids = set(get_team_employee_ids_from_user(user, db))
            team_ids.add(emp.id)
            return sorted(team_ids & roster_ids)
        return [emp.id] if emp.id in roster_ids else []

    if scope == "company":
        return None

    # 4. Support Manager: can view only employees in their assigned Support team and reporting hierarchy
    if norm_role == ROLE_SUPPORT_MANAGER:
        team_emp_ids = get_team_employee_ids_from_user(user, db)
        if emp.id not in team_emp_ids:
            team_emp_ids.append(emp.id)
        # Strictly ensure employees belong to Support department/roles
        valid_support_emps = db.query(Employee.id).filter(
            Employee.id.in_(team_emp_ids),
            Employee.role.in_(list(SUPPORT_MANAGER_ROLES | SUPPORT_EXECUTIVE_ROLES))
        ).all()
        return [e[0] for e in valid_support_emps]

    # 5. Support Executive: can view only their own performance metrics unless explicitly authorized otherwise
    if norm_role == ROLE_SUPPORT_EXECUTIVE:
        if scope == "team":
            return get_team_employee_ids_from_user(user, db)
        return [emp.id]

    # 5b. Business Development: manager sees only the BD team; executive only self.
    if norm_role == ROLE_BD_MANAGER:
        team_emp_ids = get_team_employee_ids_from_user(user, db)
        if emp.id not in team_emp_ids:
            team_emp_ids.append(emp.id)
        from services.business_development_service import get_bd_employee_ids

        bd_ids = set(get_bd_employee_ids(db))
        return [employee_id for employee_id in team_emp_ids if employee_id in bd_ids]

    if norm_role == ROLE_BD_EXECUTIVE:
        return [emp.id]

    # 6. Finance: must follow its configured role permissions. Do not automatically grant company-wide employee performance access
    if norm_role == "FINANCE":
        if scope == "team":
            return get_team_employee_ids_from_user(user, db)
        return [emp.id]

    # Other roles / default fallback
    if scope == "team":
        return get_team_employee_ids_from_user(user, db)
    return [emp.id]

