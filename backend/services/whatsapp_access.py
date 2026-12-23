"""Access policy for the WhatsApp Business Inbox.

The WhatsApp API is shared by three surfaces:

* the Business Inbox (browse every conversation),
* the chat panel inside a lead's detail drawer,
* the one-off "send WhatsApp" action on support tickets.

Only the inbox is an internal sales workspace. Support, Finance and Business
Development may still send a message where their existing lead/department scope
allows it, but they must not browse the inbox.

``META_REVIEWER`` remains an explicit exception because the account exists only
for Meta App Review and ``services/reviewer_access.py`` already limits it to its
own assigned test conversation.
"""

from typing import Optional

from sqlalchemy.orm import Session

from models.employee import Employee
from models.user import User
from services.hierarchy_service import (
    DEPT_SALES,
    ROLE_ADMIN,
    ROLE_META_REVIEWER,
    ROLE_SALES_EXECUTIVE,
    ROLE_SALES_LEAD,
    ROLE_SALES_MANAGER,
    normalize_department,
    normalize_role,
)

_SALES_ROLES = {ROLE_SALES_MANAGER, ROLE_SALES_LEAD, ROLE_SALES_EXECUTIVE}

INBOX_DENIED_DETAIL = (
    "The WhatsApp Business Inbox is available only to the Sales team and "
    "administrators."
)


def _department_for_user(user: User, db: Optional[Session]) -> Optional[str]:
    department = normalize_department(getattr(user, "department", None))
    if department or db is None:
        return department

    # Legacy accounts occasionally have no department on the user row. The
    # linked employee record is the canonical fallback used elsewhere.
    employee = db.query(Employee).filter(Employee.user_id == user.id).first()
    if employee is None:
        return None
    return normalize_department(getattr(employee, "department", None))


def can_access_whatsapp_inbox(
    user: Optional[User], db: Optional[Session] = None
) -> bool:
    """Return True only for administrators, sales staff and the reviewer."""
    if user is None:
        return False

    role = normalize_role(getattr(user, "role", None))
    if role in (ROLE_ADMIN, ROLE_META_REVIEWER):
        return True

    department = _department_for_user(user, db)
    if department is not None:
        return department == DEPT_SALES

    # A legacy account with no department at all falls back to its sales role.
    # Support/Finance/BD roles are never in this set, so they stay excluded.
    return role in _SALES_ROLES
