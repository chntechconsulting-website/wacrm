"""Centralized Business Development (BD) authorization and data scoping.

BD is an independent department. Every BD rule is enforced here in the
backend and is applied by every router that can expose lead-derived data. The
frontend only uses the same flags to decide which screens to render; it is
never the security boundary.

Rules implemented by this module
--------------------------------
* BD employees (``BD_EXECUTIVE``) only see their own BD leads.
* BD Managers only see their own BD team's leads.
* A BD-granted Admin (numeric user ID in ``bd_access_grants`` or the explicit
  numeric config allow-list) sees every BD lead and BD employee.
* Every other Admin sees no BD lead, employee, activity, follow-up, call,
  quotation, export, report or search result.
* BD leads are always ``Lead.department_id == BUSINESS_DEVELOPMENT``. All
  pre-existing and normal leads are non-BD (NULL or another value).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Iterable, List, Optional, Sequence, Set
from weakref import WeakKeyDictionary

from sqlalchemy import case, false, func, inspect, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from config import settings
from models.activity import LeadActivity
from models.call_log import CallLog
from models.customer import Customer
from models.employee import Employee
from models.followup import Followup
from models.lead import Lead
from models.user import User
from services.hierarchy_service import (
    BD_EXECUTIVE_ROLES,
    BD_MANAGER_ROLES,
    DEPT_BUSINESS_DEVELOPMENT,
    ROLE_ADMIN,
    ROLE_BD_EXECUTIVE,
    ROLE_BD_MANAGER,
    get_team_employee_ids_from_user,
    get_team_user_ids,
    normalize_department,
    normalize_role,
)

logger = logging.getLogger("business_development")

DEPT_BD = DEPT_BUSINESS_DEVELOPMENT
BD_ROLE_VALUES = set(BD_MANAGER_ROLES) | set(BD_EXECUTIVE_ROLES)
BD_DEPARTMENT_VALUES = {
    DEPT_BD,
    "BD",
    "BUSINESS DEVELOPMENT",
    "BUSINESS-DEVELOPMENT",
    "BUSINESS_DEV",
}

BD_GRANT_TABLE_NAME = "bd_access_grants"
_BD_GRANT_TABLE_STATE: "WeakKeyDictionary" = WeakKeyDictionary()


def _resolve_db_engine(db: Optional[Session]):
    try:
        bind = db.get_bind()
    except Exception:  # pragma: no cover - defensive, session without bind
        return None
    return getattr(bind, "engine", bind)


def bd_grant_table_available(db: Optional[Session]) -> bool:
    """Best-effort check that the ``bd_access_grants`` table exists.

    The grant table is created at application startup. A few isolated backend
    tests intentionally build only the tables they exercise, so the grant
    lookup must degrade to the configured numeric allow-list instead of raising
    ``no such table``. Production always has the table, therefore this never
    relaxes a real authorization decision there. The answer is cached per
    database engine.
    """
    if db is None:
        return False
    engine = _resolve_db_engine(db)
    if engine is None:
        return False
    try:
        cached = _BD_GRANT_TABLE_STATE.get(engine)
    except TypeError:  # pragma: no cover - engine not weak-referenceable
        cached = None
    if cached is not None:
        return cached
    try:
        exists = bool(inspect(engine).has_table(BD_GRANT_TABLE_NAME))
    except SQLAlchemyError:
        exists = False
    try:
        _BD_GRANT_TABLE_STATE[engine] = exists
    except TypeError:  # pragma: no cover
        pass
    return exists

BD_NEW_STATUSES = ("NEW", "NEW LEAD", "NEW_LEAD", "New", "ASSIGNED")
BD_FOLLOWUP_STATUSES = (
    "FOLLOW_UP",
    "FOLLOW-UP",
    "FOLLOW UP",
    "CONTACTED",
    "INTERESTED",
    "QUALIFIED",
    "DEMO / MEETING",
    "DEMO",
    "MEETING",
    "TRIAL",
    "RE-INQUIRY",
)
BD_CONVERTED_STATUSES = ("WON", "CONVERTED", "CONVERTED_TO_SUPPORT", "CONVERTED TO SUPPORT")
BD_LOST_STATUSES = ("LOST", "NOT_INTERESTED", "NOT INTERESTED", "JUNK", "SPAM", "INVALID")


# ---------------------------------------------------------------------------
# Configuration helpers
# ---------------------------------------------------------------------------
def _csv_values(raw: Optional[str]) -> List[str]:
    if not raw:
        return []
    return [item.strip() for item in str(raw).split(",") if item.strip()]


def configured_special_admin_usernames() -> Set[str]:
    return {value.lower() for value in _csv_values(getattr(settings, "BD_SPECIAL_ADMIN_USERNAMES", ""))}


def configured_special_admin_user_ids() -> Set[int]:
    result: Set[int] = set()
    for value in _csv_values(getattr(settings, "BD_SPECIAL_ADMIN_USER_IDS", "")):
        try:
            result.add(int(value))
        except (TypeError, ValueError):
            logger.warning("Ignoring invalid BD_SPECIAL_ADMIN_USER_IDS value: %s", value)
    return result


# ---------------------------------------------------------------------------
# Identity helpers
# ---------------------------------------------------------------------------
def is_bd_department(value: Optional[str]) -> bool:
    if not value:
        return False
    normalized = normalize_department(value)
    return normalized == DEPT_BD


def is_bd_role(role: Optional[str]) -> bool:
    return normalize_role(role) in {ROLE_BD_MANAGER, ROLE_BD_EXECUTIVE}


def employee_is_bd(employee: Optional[Employee]) -> bool:
    if not employee:
        return False
    return is_bd_role(getattr(employee, "role", None)) or is_bd_department(
        getattr(employee, "department", None)
    )


def user_is_bd(user: Optional[User], db: Optional[Session] = None) -> bool:
    if not user:
        return False
    if is_bd_role(getattr(user, "role", None)) or is_bd_department(
        getattr(user, "department", None)
    ):
        return True
    if db is not None:
        employee = db.query(Employee).filter(Employee.user_id == user.id).first()
        return employee_is_bd(employee)
    employee = getattr(user, "employee", None)
    return employee_is_bd(employee)


def get_bd_employee_ids(db: Session) -> List[int]:
    """All employees whose canonical role or department is BD."""
    rows = (
        db.query(Employee.id)
        .filter(
            or_(
                Employee.role.in_(sorted(BD_ROLE_VALUES)),
                func.upper(Employee.department).in_(sorted(BD_DEPARTMENT_VALUES)),
            )
        )
        .all()
    )
    return [row[0] for row in rows]


def get_bd_user_ids(db: Session) -> List[int]:
    rows = (
        db.query(User.id)
        .filter(
            or_(
                User.role.in_(sorted(BD_ROLE_VALUES)),
                func.upper(User.department).in_(sorted(BD_DEPARTMENT_VALUES)),
            )
        )
        .all()
    )
    return [row[0] for row in rows]


def is_bd_special_admin(user: Optional[User], db: Optional[Session] = None) -> bool:
    """True only for an Admin explicitly granted BD access by numeric ID.

    Runtime authorization never matches a display name or username. The grant
    row is the authoritative switch; configured numeric IDs are an explicit
    deployment allow-list and are also seeded into the grant table on startup.
    """
    if not user or normalize_role(getattr(user, "role", None)) != ROLE_ADMIN:
        return False

    if db is not None and bd_grant_table_available(db):
        from models.business_development import BdAccessGrant

        grant = (
            db.query(BdAccessGrant)
            .filter(
                BdAccessGrant.user_id == user.id,
                BdAccessGrant.is_active.is_(True),
            )
            .first()
        )
        if grant:
            return True

    return user.id in configured_special_admin_user_ids()


def can_access_bd(user: Optional[User], db: Session) -> bool:
    return user_is_bd(user, db) or is_bd_special_admin(user, db)


def get_bd_special_admin_user_ids(db: Session) -> List[int]:
    """Active Admin accounts explicitly granted BD access.

    Used only to route BD-only notifications/approval work to the correct
    administrator. A normal Admin must never receive a BD record name or count.
    """
    candidate_ids = set(configured_special_admin_user_ids())
    if bd_grant_table_available(db):
        from models.business_development import BdAccessGrant

        candidate_ids.update(
            int(row[0])
            for row in db.query(BdAccessGrant.user_id)
            .filter(BdAccessGrant.is_active.is_(True))
            .all()
            if row[0] is not None
        )
    if not candidate_ids:
        return []

    rows = (
        db.query(User.id)
        .filter(
            User.id.in_(sorted(candidate_ids)),
            func.upper(User.role) == ROLE_ADMIN,
            User.is_active.is_(True),
        )
        .all()
    )
    return sorted({int(row[0]) for row in rows})


def provision_bd_access_grant(db: Session, user: User) -> bool:
    """Create/reactivate a BD grant when a provisioned username matches.

    Called once when a user account is created. Usernames are only used for
    this one-time provisioning step; all later checks use ``user.id``.
    """
    if not user:
        return False
    if (user.username or "").lower() not in configured_special_admin_usernames() and (
        user.id not in configured_special_admin_user_ids()
    ):
        return False
    if not bd_grant_table_available(db):
        return False

    from models.business_development import BdAccessGrant

    grant = db.query(BdAccessGrant).filter(BdAccessGrant.user_id == user.id).first()
    if grant:
        grant.is_active = True
        grant.username = user.username
    else:
        db.add(
            BdAccessGrant(
                user_id=user.id,
                username=user.username,
                is_active=True,
                note="Provisioned from BD special-admin configuration.",
            )
        )
    return True


def seed_bd_access_grants(db: Session) -> int:
    """Idempotently provision configured BD special-admin grants."""
    usernames = configured_special_admin_usernames()
    user_ids = configured_special_admin_user_ids()
    if not usernames and not user_ids:
        return 0
    if not bd_grant_table_available(db):
        return 0

    from models.business_development import BdAccessGrant

    users: List[User] = []
    if usernames:
        users.extend(db.query(User).filter(func.lower(User.username).in_(list(usernames))).all())
    if user_ids:
        users.extend(db.query(User).filter(User.id.in_(list(user_ids))).all())

    seen: Set[int] = set()
    created = 0
    for user in users:
        if user.id in seen:
            continue
        seen.add(user.id)
        grant = db.query(BdAccessGrant).filter(BdAccessGrant.user_id == user.id).first()
        if grant:
            if not grant.is_active:
                grant.is_active = True
                created += 1
            grant.username = user.username
            continue
        db.add(
            BdAccessGrant(
                user_id=user.id,
                username=user.username,
                is_active=True,
                note="Provisioned from BD special-admin configuration.",
            )
        )
        created += 1
    if created:
        db.commit()
        logger.info("Provisioned %s BD access grant(s).", created)
    return created


def get_bd_scope_employee_ids(user: User, db: Session) -> List[int]:
    """BD employee IDs visible to this user (never non-BD employees)."""
    if not user:
        return []
    bd_ids = set(get_bd_employee_ids(db))
    if not bd_ids:
        return []

    if is_bd_special_admin(user, db):
        return sorted(bd_ids)

    employee = db.query(Employee).filter(Employee.user_id == user.id).first()
    if not employee or not employee_is_bd(employee):
        return []

    role = normalize_role(getattr(user, "role", None) or employee.role)
    if role == ROLE_BD_MANAGER:
        team_ids = set(get_team_employee_ids_from_user(user, db))
        team_ids.add(employee.id)
        return sorted(bd_ids & team_ids)
    if role == ROLE_BD_EXECUTIVE:
        return [employee.id]
    return []


def get_bd_scope_user_ids(user: User, db: Session) -> List[int]:
    if not user:
        return []
    bd_user_ids = set(get_bd_user_ids(db))
    if not bd_user_ids:
        return []
    if is_bd_special_admin(user, db):
        return sorted(bd_user_ids)
    if not user_is_bd(user, db):
        return []
    if normalize_role(user.role) == ROLE_BD_MANAGER:
        return sorted(bd_user_ids & set(get_team_user_ids(user, db)))
    return [user.id]


# ---------------------------------------------------------------------------
# SQL scopes
# ---------------------------------------------------------------------------
def bd_lead_clause():
    return Lead.department_id == DEPT_BD


def non_bd_lead_clause():
    return or_(Lead.department_id.is_(None), Lead.department_id != DEPT_BD)


def bd_lead_id_subquery(db: Session):
    return select(Lead.id).where(Lead.department_id == DEPT_BD)


def apply_lead_department_scope(query, user: User, db: Session, bd_only: bool = False):
    """Apply the department half of lead visibility.

    The normal caller still applies own/team/department scopes afterwards. This
    function only decides whether the result set is BD or non-BD.
    """
    if not user:
        return query.filter(false())

    if user_is_bd(user, db):
        return query.filter(bd_lead_clause())

    if is_bd_special_admin(user, db):
        return query.filter(bd_lead_clause() if bd_only else non_bd_lead_clause())

    if bd_only:
        # An unauthorized client explicitly asking for BD must never receive
        # an empty-but-valid normal result that could be mistaken for BD data.
        return query.filter(false())

    return query.filter(non_bd_lead_clause())


def apply_related_lead_department_scope(
    query, model, user: User, db: Session, bd_only: bool = False
):
    """Scope a lead-linked table (handoffs, quotations, etc.) to BD or non-BD.

    ``model`` must expose a ``lead_id`` column. Rows with no lead are treated as
    normal records so legacy unattached Finance/Support data stays available to
    non-BD users.
    """
    if not user:
        return query.filter(false())

    bd_lead_ids = select(Lead.id).where(Lead.department_id == DEPT_BD)

    if user_is_bd(user, db):
        scope_ids = get_bd_scope_employee_ids(user, db)
        if not scope_ids:
            return query.filter(false())
        return query.filter(
            model.lead_id.in_(
                select(Lead.id).where(
                    Lead.department_id == DEPT_BD,
                    Lead.assigned_to.in_(scope_ids),
                )
            )
        )

    if is_bd_special_admin(user, db):
        if bd_only:
            return query.filter(model.lead_id.in_(bd_lead_ids))
        return query.filter(
            or_(
                model.lead_id.is_(None),
                ~model.lead_id.in_(bd_lead_ids),
            )
        )

    return query.filter(
        or_(
            model.lead_id.is_(None),
            ~model.lead_id.in_(bd_lead_ids),
        )
    )


def lead_belongs_to_bd(lead) -> bool:
    return bool(lead) and normalize_department(getattr(lead, "department_id", None)) == DEPT_BD


def activity_belongs_to_bd(activity, db: Session) -> bool:
    """True when an activity belongs to a BD lead or carries a BD snapshot."""
    if not activity:
        return False
    lead_id = getattr(activity, "lead_id", None)
    if lead_id:
        department = (
            db.query(Lead.department_id).filter(Lead.id == lead_id).scalar()
        )
        if normalize_department(department) == DEPT_BD:
            return True
    return normalize_department(getattr(activity, "department", None)) == DEPT_BD


def entity_belongs_to_bd(db: Session, entity_type: Optional[str], entity_id) -> bool:
    """Department check for generic admin surfaces (delete-request queue).

    ``entity_id`` is deliberately resolved through the canonical tables; a
    client-supplied name or role is never trusted for department membership.
    """
    if not entity_id:
        return False
    kind = (entity_type or "").strip().upper()

    if kind == "LEAD":
        return bool(
            db.query(Lead.id)
            .filter(Lead.id == entity_id, Lead.department_id == DEPT_BD)
            .first()
        )

    if kind == "CUSTOMER":
        lead_id = (
            db.query(Customer.converted_from_lead)
            .filter(Customer.id == entity_id)
            .scalar()
        )
        return bool(
            lead_id
            and db.query(Lead.id)
            .filter(Lead.id == lead_id, Lead.department_id == DEPT_BD)
            .first()
        )

    if kind == "FOLLOWUP":
        row = (
            db.query(
                Followup.lead_id,
                Followup.owner_department,
                Followup.assigned_department,
            )
            .filter(Followup.id == entity_id)
            .first()
        )
        if not row:
            return False
        lead_id, owner_department, assigned_department = row
        if normalize_department(owner_department) == DEPT_BD:
            return True
        if normalize_department(assigned_department) == DEPT_BD:
            return True
        return bool(
            lead_id
            and db.query(Lead.id)
            .filter(Lead.id == lead_id, Lead.department_id == DEPT_BD)
            .first()
        )

    if kind == "EMPLOYEE":
        employee = db.query(Employee).filter(Employee.id == entity_id).first()
        return employee_is_bd(employee)

    if kind == "USER":
        user = db.query(User).filter(User.id == entity_id).first()
        if not user:
            return False
        if user_is_bd(user, db):
            return True
        employee = db.query(Employee).filter(Employee.user_id == entity_id).first()
        return employee_is_bd(employee)

    return False


def can_access_activity_department(activity, user: User, db: Session) -> bool:
    """Department half of activity authorization.

    A BD user can only reach BD activities on BD leads in their scope. Every
    other user is excluded from BD activities, except the BD special admin.
    """
    if not activity or not user:
        return False
    if is_bd_special_admin(user, db):
        return True

    is_bd_activity = activity_belongs_to_bd(activity, db)
    is_bd_user = user_is_bd(user, db)

    if is_bd_activity != is_bd_user:
        return False

    if is_bd_activity:
        lead_id = getattr(activity, "lead_id", None)
        if not lead_id:
            return False
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        return can_access_lead_department(lead, user, db)

    return True


def can_access_lead_department(lead, user: User, db: Session) -> bool:
    if not lead or not user:
        return False
    if lead_belongs_to_bd(lead):
        if is_bd_special_admin(user, db):
            return True
        if not user_is_bd(user, db):
            return False
        scope_ids = set(get_bd_scope_employee_ids(user, db))
        return getattr(lead, "assigned_to", None) in scope_ids
    # A BD user never receives a normal Sales/Support lead.
    if user_is_bd(user, db):
        return False

    from services.hierarchy_service import (
        ROLE_SALES_EXECUTIVE,
        ROLE_SALES_LEAD,
        ROLE_SALES_MANAGER,
        get_sales_hierarchy_team_employee_ids,
        resolve_sales_hierarchy_role,
    )

    sales_role = resolve_sales_hierarchy_role(user, db=db)
    if sales_role in (ROLE_SALES_MANAGER, ROLE_SALES_LEAD, ROLE_SALES_EXECUTIVE):
        team_ids = set(get_sales_hierarchy_team_employee_ids(user, db))
        assigned_to = getattr(lead, "assigned_to", None)
        if assigned_to is not None:
            return assigned_to in team_ids
        # A Sales Manager can still open unassigned Sales leads to distribute
        # them. A Sales Lead/Executive is strictly scoped to their own team.
        return sales_role == ROLE_SALES_MANAGER
    return True


def ensure_lead_department_access(lead, user: User, db: Session) -> None:
    from fastapi import HTTPException, status

    if not can_access_lead_department(lead, user, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: this lead belongs to a department you cannot access.",
        )


def apply_customer_department_scope(query, user: User, db: Session):
    """Scope a Customer query by the department of its converted lead."""
    from models.customer import Customer

    if not user:
        return query.filter(false())

    bd_lead_ids = select(Lead.id).where(Lead.department_id == DEPT_BD)

    if is_bd_special_admin(user, db):
        return query

    if user_is_bd(user, db):
        scope_ids = get_bd_scope_employee_ids(user, db)
        if not scope_ids:
            return query.filter(false())
        return query.filter(
            Customer.converted_from_lead.in_(
                select(Lead.id).where(
                    Lead.department_id == DEPT_BD,
                    Lead.assigned_to.in_(scope_ids),
                )
            )
        )

    from services.hierarchy_service import (
        ROLE_SALES_EXECUTIVE,
        ROLE_SALES_LEAD,
        ROLE_SALES_MANAGER,
        get_sales_hierarchy_team_employee_ids,
        resolve_sales_hierarchy_role,
    )

    sales_role = resolve_sales_hierarchy_role(user, db=db)
    if sales_role in (ROLE_SALES_MANAGER, ROLE_SALES_LEAD, ROLE_SALES_EXECUTIVE):
        team_ids = get_sales_hierarchy_team_employee_ids(user, db)
        assigned_clause = Lead.assigned_to.in_(team_ids)
        if sales_role == ROLE_SALES_MANAGER:
            assigned_clause = or_(assigned_clause, Lead.assigned_to.is_(None))
        authorized_lead_ids = select(Lead.id).where(
            non_bd_lead_clause(),
            assigned_clause,
        )
        return query.filter(
            or_(
                Customer.converted_from_lead.is_(None),
                Customer.converted_from_lead.in_(authorized_lead_ids),
            )
        )

    return query.filter(
        or_(
            Customer.converted_from_lead.is_(None),
            ~Customer.converted_from_lead.in_(bd_lead_ids),
        )
    )


def can_access_customer_department(customer, user: User, db: Session) -> bool:
    if not customer or not user:
        return False
    lead_id = getattr(customer, "converted_from_lead", None)
    if not lead_id:
        # Unattached legacy customers are normal CRM records, never BD records.
        return not user_is_bd(user, db)
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        return not user_is_bd(user, db)
    return can_access_lead_department(lead, user, db)


def ensure_customer_department_access(customer, user: User, db: Session) -> None:
    from fastapi import HTTPException, status

    if not can_access_customer_department(customer, user, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: this customer belongs to a department you cannot access.",
        )


def apply_call_log_department_scope(query, user: User, db: Session, bd_only: bool = False):
    """Scope a CallLog query to BD or non-BD employees."""
    if not user:
        return query.filter(false())

    bd_employee_ids = get_bd_employee_ids(db)

    if is_bd_special_admin(user, db):
        if not bd_only:
            if not bd_employee_ids:
                return query
            return query.filter(
                or_(
                    CallLog.employee_id.is_(None),
                    ~CallLog.employee_id.in_(bd_employee_ids),
                )
            )
        if not bd_employee_ids:
            return query.filter(false())
        return query.filter(CallLog.employee_id.in_(bd_employee_ids))

    if user_is_bd(user, db):
        scope_ids = get_bd_scope_employee_ids(user, db)
        if not scope_ids:
            return query.filter(false())
        return query.filter(CallLog.employee_id.in_(scope_ids))

    if not bd_employee_ids:
        return query
    # Unassigned inbound calls are normal (non-BD) calls.
    return query.filter(
        or_(
            CallLog.employee_id.is_(None),
            ~CallLog.employee_id.in_(bd_employee_ids),
        )
    )


def can_access_call_log(user: User, call, db: Session) -> bool:
    if not user or not call:
        return False
    if is_bd_special_admin(user, db):
        return True
    employee_id = getattr(call, "employee_id", None)
    bd_ids = set(get_bd_employee_ids(db))
    if employee_id in bd_ids:
        if not user_is_bd(user, db):
            return False
        return employee_id in set(get_bd_scope_employee_ids(user, db))
    return not user_is_bd(user, db)


def apply_activity_department_scope(query, user: User, db: Session, bd_only: bool = False):
    """Scope a LeadActivity query to BD or non-BD leads."""
    if not user:
        return query.filter(false())

    lead_ids = bd_lead_id_subquery(db)

    if is_bd_special_admin(user, db):
        if bd_only:
            return query.filter(LeadActivity.lead_id.in_(lead_ids))
        return query.filter(
            or_(
                LeadActivity.lead_id.is_(None),
                ~LeadActivity.lead_id.in_(lead_ids),
            )
        )

    if user_is_bd(user, db):
        scope_ids = get_bd_scope_employee_ids(user, db)
        if not scope_ids:
            return query.filter(false())
        return query.filter(
            LeadActivity.lead_id.in_(
                select(Lead.id).where(
                    Lead.department_id == DEPT_BD,
                    Lead.assigned_to.in_(scope_ids),
                )
            )
        )

    return query.filter(
        or_(
            LeadActivity.lead_id.is_(None),
            ~LeadActivity.lead_id.in_(lead_ids),
        )
    )


def apply_followup_department_scope(query, user: User, db: Session, bd_only: bool = False):
    """Scope a Followup query to BD or non-BD leads."""
    if not user:
        return query.filter(false())

    lead_ids = bd_lead_id_subquery(db)

    if is_bd_special_admin(user, db):
        if bd_only:
            return query.filter(Followup.lead_id.in_(lead_ids))
        return query.filter(
            or_(
                Followup.lead_id.is_(None),
                ~Followup.lead_id.in_(lead_ids),
            )
        )

    if user_is_bd(user, db):
        scope_ids = get_bd_scope_employee_ids(user, db)
        if not scope_ids:
            return query.filter(false())
        return query.filter(
            Followup.lead_id.in_(
                select(Lead.id).where(
                    Lead.department_id == DEPT_BD,
                    Lead.assigned_to.in_(scope_ids),
                )
            )
        )

    return query.filter(
        or_(
            Followup.lead_id.is_(None),
            ~Followup.lead_id.in_(lead_ids),
        )
    )


def apply_field_visit_department_scope(
    query, user: User, db: Session, bd_only: bool = False
):
    """Scope a FieldVisit query by the employee who recorded the visit."""
    from models.monitoring import FieldVisit

    if not user:
        return query.filter(false())

    bd_employee_ids = get_bd_employee_ids(db)

    if is_bd_special_admin(user, db):
        if bd_only:
            if not bd_employee_ids:
                return query.filter(false())
            return query.filter(FieldVisit.employee_id.in_(bd_employee_ids))
        if not bd_employee_ids:
            return query
        return query.filter(~FieldVisit.employee_id.in_(bd_employee_ids))

    if user_is_bd(user, db):
        scope_ids = get_bd_scope_employee_ids(user, db)
        if not scope_ids:
            return query.filter(false())
        return query.filter(FieldVisit.employee_id.in_(scope_ids))

    if not bd_employee_ids:
        return query
    return query.filter(~FieldVisit.employee_id.in_(bd_employee_ids))


def apply_employee_activity_department_scope(
    query, user: User, db: Session, bd_only: bool = False
):
    """Scope an EmployeeActivityLog query by the employee who performed it."""
    from models.monitoring import EmployeeActivityLog

    if not user:
        return query.filter(false())

    bd_employee_ids = get_bd_employee_ids(db)

    if is_bd_special_admin(user, db):
        if bd_only:
            if not bd_employee_ids:
                return query.filter(false())
            return query.filter(EmployeeActivityLog.employee_id.in_(bd_employee_ids))
        if not bd_employee_ids:
            return query
        return query.filter(~EmployeeActivityLog.employee_id.in_(bd_employee_ids))

    if user_is_bd(user, db):
        scope_ids = get_bd_scope_employee_ids(user, db)
        if not scope_ids:
            return query.filter(false())
        return query.filter(EmployeeActivityLog.employee_id.in_(scope_ids))

    if not bd_employee_ids:
        return query
    return query.filter(~EmployeeActivityLog.employee_id.in_(bd_employee_ids))


def apply_quotation_department_scope(query, user: User, db: Session, bd_only: bool = False):
    """Scope a Quotation/billing query to BD or non-BD ownership."""
    from models.quotation import Quotation

    if not user:
        return query.filter(false())

    bd_employee_ids = get_bd_employee_ids(db)
    bd_user_ids = get_bd_user_ids(db)
    lead_ids = bd_lead_id_subquery(db)

    if is_bd_special_admin(user, db):
        if bd_only:
            conditions = [Quotation.lead_id.in_(lead_ids)]
            if bd_employee_ids:
                conditions.append(Quotation.created_by.in_(bd_employee_ids))
            if bd_user_ids:
                conditions.append(Quotation.created_by_user_id.in_(bd_user_ids))
            return query.filter(or_(*conditions))
        conditions = [
            or_(Quotation.lead_id.is_(None), ~Quotation.lead_id.in_(lead_ids)),
        ]
        if bd_employee_ids:
            conditions.append(
                or_(
                    Quotation.created_by.is_(None),
                    ~Quotation.created_by.in_(bd_employee_ids),
                )
            )
        if bd_user_ids:
            conditions.append(
                or_(
                    Quotation.created_by_user_id.is_(None),
                    ~Quotation.created_by_user_id.in_(bd_user_ids),
                )
            )
        return query.filter(*conditions)

    if user_is_bd(user, db):
        scope_employee_ids = get_bd_scope_employee_ids(user, db)
        scope_user_ids = get_bd_scope_user_ids(user, db)
        if not scope_employee_ids and not scope_user_ids:
            return query.filter(false())
        return query.filter(
            or_(
                Quotation.lead_id.in_(
                    select(Lead.id).where(
                        Lead.department_id == DEPT_BD,
                        Lead.assigned_to.in_(scope_employee_ids),
                    )
                ),
                Quotation.created_by.in_(scope_employee_ids),
                Quotation.created_by_user_id.in_(scope_user_ids),
                Quotation.assigned_to.in_(scope_employee_ids),
            )
        )

    conditions = [
        or_(Quotation.lead_id.is_(None), ~Quotation.lead_id.in_(lead_ids)),
    ]
    if bd_employee_ids:
        conditions.append(
            or_(
                Quotation.created_by.is_(None),
                ~Quotation.created_by.in_(bd_employee_ids),
            )
        )
        conditions.append(
            or_(
                Quotation.assigned_to.is_(None),
                ~Quotation.assigned_to.in_(bd_employee_ids),
            )
        )
    if bd_user_ids:
        conditions.append(
            or_(
                Quotation.created_by_user_id.is_(None),
                ~Quotation.created_by_user_id.in_(bd_user_ids),
            )
        )
    return query.filter(*conditions)


def apply_user_department_scope(query, user: User, db: Session):
    """Scope a User query to the BD department or exclude BD from it."""
    if not user:
        return query.filter(false())
    if is_bd_special_admin(user, db):
        return query

    bd_user_ids = get_bd_user_ids(db)
    if user_is_bd(user, db):
        scope_ids = get_bd_scope_user_ids(user, db)
        if not scope_ids:
            return query.filter(false())
        return query.filter(User.id.in_(scope_ids))

    if not bd_user_ids:
        return query
    return query.filter(~User.id.in_(bd_user_ids))


def apply_employee_department_scope(query, user: User, db: Session):
    """Scope an Employee query to the BD department or exclude BD from it."""
    if not user:
        return query.filter(false())
    if is_bd_special_admin(user, db):
        return query

    bd_employee_ids = get_bd_employee_ids(db)
    if user_is_bd(user, db):
        scope_ids = get_bd_scope_employee_ids(user, db)
        if not scope_ids:
            return query.filter(false())
        return query.filter(Employee.id.in_(scope_ids))

    if not bd_employee_ids:
        return query
    return query.filter(~Employee.id.in_(bd_employee_ids))


def can_access_quotation_document(user: User, doc, db: Session) -> bool:
    """Department half of quotation document authorization."""
    if not user or not doc:
        return False
    if is_bd_special_admin(user, db):
        return True

    lead_id = getattr(doc, "lead_id", None)
    is_bd_doc = False
    if lead_id:
        lead_department = (
            db.query(Lead.department_id).filter(Lead.id == lead_id).scalar()
        )
        is_bd_doc = normalize_department(lead_department) == DEPT_BD

    if not is_bd_doc:
        bd_employee_ids = set(get_bd_employee_ids(db))
        bd_user_ids = set(get_bd_user_ids(db))
        is_bd_doc = (
            getattr(doc, "created_by", None) in bd_employee_ids
            or getattr(doc, "assigned_to", None) in bd_employee_ids
            or getattr(doc, "created_by_user_id", None) in bd_user_ids
        )

    if user_is_bd(user, db):
        if not is_bd_doc:
            return False
        lead = (
            db.query(Lead).filter(Lead.id == lead_id).first()
            if lead_id
            else None
        )
        if lead is not None:
            return can_access_lead_department(lead, user, db)
        scope_employee_ids = set(get_bd_scope_employee_ids(user, db))
        scope_user_ids = set(get_bd_scope_user_ids(user, db))
        return (
            getattr(doc, "created_by", None) in scope_employee_ids
            or getattr(doc, "assigned_to", None) in scope_employee_ids
            or getattr(doc, "created_by_user_id", None) in scope_user_ids
        )

    return not is_bd_doc


# ---------------------------------------------------------------------------
# BD dashboard
# ---------------------------------------------------------------------------
def _bd_lead_query(user: User, db: Session):
    query = db.query(Lead).filter(Lead.department_id == DEPT_BD)
    if is_bd_special_admin(user, db):
        return query
    scope_ids = get_bd_scope_employee_ids(user, db)
    if not scope_ids:
        return query.filter(false())
    return query.filter(Lead.assigned_to.in_(scope_ids))


def _count_statuses(query) -> dict:
    row = query.with_entities(
        func.count(Lead.id).label("total"),
        func.coalesce(
            func.sum(case((Lead.status.in_(BD_NEW_STATUSES), 1), else_=0)), 0
        ).label("new_count"),
        func.coalesce(
            func.sum(case((Lead.status.in_(BD_FOLLOWUP_STATUSES), 1), else_=0)), 0
        ).label("followup_count"),
        func.coalesce(
            func.sum(case((Lead.status.in_(BD_CONVERTED_STATUSES), 1), else_=0)), 0
        ).label("converted_count"),
        func.coalesce(
            func.sum(case((Lead.status.in_(BD_LOST_STATUSES), 1), else_=0)), 0
        ).label("lost_count"),
    ).one()
    return {
        "total": int(row.total or 0),
        "new": int(row.new_count or 0),
        "follow_up": int(row.followup_count or 0),
        "converted": int(row.converted_count or 0),
        "lost": int(row.lost_count or 0),
    }


def build_bd_dashboard(user: User, db: Session) -> dict:
    """Dashboard payload for BD users and BD-granted Admins."""
    base_query = _bd_lead_query(user, db)
    totals = _count_statuses(base_query)

    scope_employee_ids = get_bd_scope_employee_ids(user, db)
    employees = (
        db.query(Employee)
        .filter(Employee.id.in_(scope_employee_ids))
        .order_by(Employee.name.asc())
        .all()
        if scope_employee_ids
        else []
    )

    performance = []
    for employee in employees:
        employee_query = base_query.filter(Lead.assigned_to == employee.id)
        counts = _count_statuses(employee_query)
        counts.update(
            {
                "employee_id": employee.id,
                "employee_name": employee.name,
                "username": employee.username,
                "role": normalize_role(employee.role),
                "department": normalize_department(employee.department) or DEPT_BD,
            }
        )
        performance.append(counts)

    activity_query = (
        db.query(LeadActivity)
        .join(Lead, LeadActivity.lead_id == Lead.id)
        .filter(Lead.department_id == DEPT_BD)
    )
    if not is_bd_special_admin(user, db):
        if scope_employee_ids:
            activity_query = activity_query.filter(Lead.assigned_to.in_(scope_employee_ids))
        else:
            activity_query = activity_query.filter(false())

    recent_activities = []
    for activity in activity_query.order_by(LeadActivity.created_at.desc()).limit(50).all():
        performer = getattr(activity, "performed_by_employee", None)
        recent_activities.append(
            {
                "id": activity.id,
                "lead_id": activity.lead_id,
                "lead_name": getattr(activity, "lead", None).name if getattr(activity, "lead", None) else None,
                "performed_by": activity.performed_by,
                "performed_by_name": performer.name if performer else "System",
                "activity_type": activity.activity_type,
                "description": activity.description,
                "created_at": activity.created_at.isoformat() if activity.created_at else None,
            }
        )

    pending_followups = (
        db.query(Followup)
        .join(Lead, Followup.lead_id == Lead.id)
        .filter(
            Lead.department_id == DEPT_BD,
            Followup.status == "Pending",
        )
    )
    if not is_bd_special_admin(user, db):
        if scope_employee_ids:
            pending_followups = pending_followups.filter(
                Lead.assigned_to.in_(scope_employee_ids)
            )
        else:
            pending_followups = pending_followups.filter(false())

    return {
        "generated_at": datetime.utcnow().isoformat(),
        "department_id": DEPT_BD,
        "department_label": "Business Development",
        "scope": (
            "company"
            if is_bd_special_admin(user, db)
            else "team"
            if normalize_role(user.role) == ROLE_BD_MANAGER
            else "own"
        ),
        "totals": totals,
        "employees": performance,
        "employee_count": len(performance),
        "pending_followups": pending_followups.count(),
        "recent_activities": recent_activities,
    }
