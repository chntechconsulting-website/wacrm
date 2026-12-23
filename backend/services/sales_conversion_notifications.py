"""Sales notifications for a Finance-confirmed WON deal.

Finance confirmation makes the deal WON, but it must not hand the customer to
Support.  The responsible Sales owner and their authorised Sales Manager are
notified instead, and the same notification stays unread until Sales performs
the explicit Convert to Support action.

This module is shared by the Finance confirmation endpoint and the verified
gateway-payment webhook so both payment paths behave identically.
"""

from __future__ import annotations

from datetime import datetime
from typing import Iterable, Optional, Set

from sqlalchemy.orm import Session

from models.employee import Employee
from models.lead import Lead
from models.notification import Notification
from models.user import User
from models.workflow import FinanceHandoff
from services.hierarchy_service import (
    normalize_role,
    ROLE_SALES_EXECUTIVE,
    ROLE_SALES_LEAD,
    ROLE_SALES_MANAGER,
)

PAYMENT_CONFIRMED_WON_TYPE = "PAYMENT_CONFIRMED_WON"
PAYMENT_CONFIRMED_WON_TITLE = "Payment Confirmed – Lead Won!"
PAYMENT_CONFIRMED_WON_MESSAGE = (
    "Payment has been confirmed by Finance. This customer is now WON. "
    "Please review and convert the lead to Support for onboarding."
)
PARTIAL_PAYMENT_CONFIRMED_TYPE = "PAYMENT_CONFIRMED"

# Notification types that represent the pending Sales conversion action. The
# older SUPPORT_CONVERSION_PENDING type is included so notifications created by
# the previous implementation are also completed after a manual conversion.
SALES_CONVERSION_NOTIFICATION_TYPES = (
    PAYMENT_CONFIRMED_WON_TYPE,
    "SUPPORT_CONVERSION_PENDING",
)


def _lead_employee(
    db: Session,
    lead: Lead,
    finance_handoff: Optional[FinanceHandoff] = None,
) -> Optional[Employee]:
    employee_id = lead.assigned_to
    if not employee_id and finance_handoff is not None:
        employee_id = finance_handoff.sales_employee_id
    if not employee_id:
        return None
    return db.query(Employee).filter(Employee.id == employee_id).first()


def _manager_employee(db: Session, employee: Employee) -> Optional[Employee]:
    """Resolve the direct reporting manager employee for a Sales employee.

    ``Employee.manager_id`` stores an employee id, while
    ``Employee.reporting_manager_id`` may store either a user id (current
    format) or a legacy employee id.
    """
    if employee.manager_id:
        manager = (
            db.query(Employee).filter(Employee.id == employee.manager_id).first()
        )
        if manager is not None:
            return manager
    if employee.reporting_manager_id:
        manager = (
            db.query(Employee)
            .filter(Employee.user_id == employee.reporting_manager_id)
            .first()
        )
        if manager is not None:
            return manager
        manager = (
            db.query(Employee)
            .filter(Employee.id == employee.reporting_manager_id)
            .first()
        )
        if manager is not None:
            return manager
    return None


def _sales_manager_user_id(db: Session, employee: Optional[Employee]) -> Optional[int]:
    """Resolve the nearest reporting Sales Manager for the responsible employee.

    A Sales Executive can now report to a Sales Lead who reports to a Sales
    Manager. Walk the full reporting chain (cycle-safe) until the first Sales
    Manager is found so payment notifications still reach management instead of
    stopping at the Lead.
    """
    if not employee:
        return None

    seen_employee_ids: Set[int] = set()
    current: Optional[Employee] = employee
    while current is not None and current.id not in seen_employee_ids:
        seen_employee_ids.add(current.id)
        manager = _manager_employee(db, current)
        if manager is not None:
            role = normalize_role(manager.role)
            if role == ROLE_SALES_MANAGER:
                return manager.user_id
            if role in (ROLE_SALES_LEAD, ROLE_SALES_EXECUTIVE):
                current = manager
                continue
            # A non-Sales manager breaks the Sales reporting chain.
            return None

        # Some legacy rows only carry the reporting manager as a User id.
        manager_user = None
        if current.user_id:
            current_user = (
                db.query(User).filter(User.id == current.user_id).first()
            )
            if current_user and current_user.reporting_manager_id:
                manager_user = (
                    db.query(User)
                    .filter(User.id == current_user.reporting_manager_id)
                    .first()
                )
        if manager_user is None and current.reporting_manager_id:
            manager_user = (
                db.query(User)
                .filter(User.id == current.reporting_manager_id)
                .first()
            )
        if manager_user is None:
            return None
        if (
            manager_user.is_active
            and normalize_role(manager_user.role) == ROLE_SALES_MANAGER
        ):
            return manager_user.id
        manager_user_employee = (
            db.query(Employee)
            .filter(Employee.user_id == manager_user.id)
            .first()
        )
        if manager_user_employee is None:
            return None
        current = manager_user_employee
    return None


def sales_recipient_user_ids(
    db: Session,
    lead: Lead,
    finance_handoff: Optional[FinanceHandoff] = None,
) -> Set[int]:
    """Return the responsible Sales owner and their authorised Sales Manager."""
    recipients: Set[int] = set()
    employee = _lead_employee(db, lead, finance_handoff)
    if employee and employee.user_id:
        recipients.add(employee.user_id)
    manager_user_id = _sales_manager_user_id(db, employee)
    if manager_user_id:
        recipients.add(manager_user_id)
    return recipients


def add_payment_confirmed_notifications(
    db: Session,
    *,
    lead: Lead,
    finance_handoff: FinanceHandoff,
    amount: float,
    fully_paid: bool,
    now: Optional[datetime] = None,
) -> Set[int]:
    """Queue the persistent Sales notifications for a confirmed payment.

    The caller owns the transaction and must commit.  A fully paid deal gets the
    exact "Payment Confirmed – Lead Won!" action notification; a partial payment
    gets an informational notification because conversion stays blocked until
    the outstanding balance is settled.
    """
    created_at = now or datetime.utcnow()
    recipients = sales_recipient_user_ids(db, lead, finance_handoff)
    link_url = f"/leads?openLeadId={lead.id}"

    if fully_paid:
        title = PAYMENT_CONFIRMED_WON_TITLE
        message = PAYMENT_CONFIRMED_WON_MESSAGE
        notification_type = PAYMENT_CONFIRMED_WON_TYPE
    else:
        title = "Payment Partially Confirmed – Lead Won"
        message = (
            f"Finance confirmed a partial payment of Rs. {amount:,.2f}. "
            "The lead is WON, but it cannot be converted to Support until the "
            "outstanding balance is confirmed."
        )
        notification_type = PARTIAL_PAYMENT_CONFIRMED_TYPE

    for user_id in recipients:
        db.add(
            Notification(
                user_id=user_id,
                title=title[:150],
                message=message,
                notification_type=notification_type,
                link_url=link_url,
                is_read=False,
                created_at=created_at,
            )
        )
    return recipients


def mark_sales_conversion_notifications_completed(
    db: Session,
    *,
    lead_id: int,
    user_ids: Optional[Iterable[int]] = None,
) -> int:
    """Mark the pending Convert-to-Support notifications as completed."""
    query = db.query(Notification).filter(
        Notification.notification_type.in_(SALES_CONVERSION_NOTIFICATION_TYPES),
        Notification.link_url == f"/leads?openLeadId={lead_id}",
        Notification.is_read == False,  # noqa: E712 - SQLAlchemy expression
    )
    if user_ids:
        ids = list(user_ids)
        if ids:
            query = query.filter(Notification.user_id.in_(ids))
    return query.update({"is_read": True}, synchronize_session=False)
