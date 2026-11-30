"""Platform subscription billing: invoices, payments and commercial metrics.

This module is deliberately independent of the CRM Finance tables. It imports
only platform models, so a platform invoice or payment can never create, update
or read a CRM ``Payment``/``Quotation``/``CustomerSubscription`` row.
"""

import secrets
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, Iterable, Optional

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from models.platform import (
    INVOICE_STATUS_DRAFT,
    INVOICE_STATUS_OVERDUE,
    INVOICE_STATUS_PAID,
    INVOICE_STATUS_SENT,
    INVOICE_STATUS_VOID,
    INVOICE_STATUSES,
    PAYMENT_GATEWAYS,
    PAYMENT_STATUS_FAILED,
    PAYMENT_STATUS_PENDING,
    PAYMENT_STATUS_REFUNDED,
    PAYMENT_STATUS_SUCCEEDED,
    PAYMENT_STATUSES,
    PlatformCompany,
    PlatformInvoice,
    PlatformPayment,
    PlatformSubscription,
    PlatformSubscriptionHistory,
)
from services.platform_history import log_subscription_history


def _money(value: Any) -> Decimal:
    if value is None:
        return Decimal("0")
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def validate_invoice_status(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    normalized = str(value).strip().upper()
    if normalized not in INVOICE_STATUSES:
        raise ValueError(
            f"Unknown invoice status '{value}'. Allowed: {', '.join(INVOICE_STATUSES)}."
        )
    return normalized


def validate_payment_status(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    normalized = str(value).strip().upper()
    if normalized not in PAYMENT_STATUSES:
        raise ValueError(
            f"Unknown payment status '{value}'. Allowed: {', '.join(PAYMENT_STATUSES)}."
        )
    return normalized


def validate_gateway(value: Optional[str]) -> str:
    normalized = str(value or "MANUAL").strip().upper()
    if normalized not in PAYMENT_GATEWAYS:
        raise ValueError(
            f"Unknown payment gateway '{value}'. Allowed: {', '.join(PAYMENT_GATEWAYS)}."
        )
    return normalized


def next_invoice_number(db: Session) -> str:
    for _ in range(20):
        candidate = (
            f"INV-{datetime.utcnow().strftime('%Y%m%d')}-"
            f"{secrets.token_hex(3).upper()}"
        )
        if (
            db.query(PlatformInvoice.id)
            .filter(PlatformInvoice.invoice_number == candidate)
            .first()
            is None
        ):
            return candidate
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Could not allocate an invoice number.",
    )


def next_payment_number(db: Session) -> str:
    for _ in range(20):
        candidate = (
            f"PAY-{datetime.utcnow().strftime('%Y%m%d')}-"
            f"{secrets.token_hex(3).upper()}"
        )
        if (
            db.query(PlatformPayment.id)
            .filter(PlatformPayment.payment_number == candidate)
            .first()
            is None
        ):
            return candidate
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Could not allocate a payment number.",
    )


def refresh_invoice_status(invoice: PlatformInvoice, now: Optional[datetime] = None) -> None:
    """Derive the invoice settlement status from real payments and due date."""
    if invoice.status == INVOICE_STATUS_VOID:
        return
    now = now or datetime.utcnow()
    total = _money(invoice.total_amount)
    paid = _money(invoice.amount_paid)
    if total > 0 and paid >= total:
        invoice.status = INVOICE_STATUS_PAID
        invoice.paid_at = invoice.paid_at or now
        return
    if invoice.status == INVOICE_STATUS_PAID:
        invoice.status = INVOICE_STATUS_SENT
        invoice.paid_at = None
    if invoice.due_date is not None and invoice.due_date < now:
        invoice.status = INVOICE_STATUS_OVERDUE


def create_invoice(
    db: Session,
    company: PlatformCompany,
    *,
    subscription: Optional[PlatformSubscription] = None,
    description: Optional[str] = None,
    subtotal: Any,
    tax_amount: Any = 0,
    currency: Optional[str] = None,
    status_value: Optional[str] = None,
    issue_date: Optional[datetime] = None,
    due_date: Optional[datetime] = None,
    period_start: Optional[datetime] = None,
    period_end: Optional[datetime] = None,
    notes: Optional[str] = None,
) -> PlatformInvoice:
    subtotal_value = _money(subtotal)
    tax_value = _money(tax_amount)
    if subtotal_value < 0 or tax_value < 0:
        raise ValueError("Invoice amounts cannot be negative.")
    if subscription is not None and subscription.company_id != company.id:
        raise ValueError("The subscription does not belong to this company.")

    normalized_status = validate_invoice_status(status_value) or INVOICE_STATUS_DRAFT
    if normalized_status == INVOICE_STATUS_PAID:
        raise ValueError("A new invoice cannot start as PAID. Record a payment instead.")
    if normalized_status == INVOICE_STATUS_OVERDUE:
        raise ValueError("A new invoice cannot start as OVERDUE.")
    if normalized_status == INVOICE_STATUS_VOID:
        raise ValueError("A new invoice cannot start as VOID.")

    now = datetime.utcnow()
    invoice = PlatformInvoice(
        company_id=company.id,
        subscription_id=subscription.id if subscription is not None else None,
        invoice_number=next_invoice_number(db),
        status=normalized_status,
        currency=(currency or company.currency or "INR").strip().upper()[:10],
        description=(description or "").strip()[:255] or None,
        subtotal=subtotal_value,
        tax_amount=tax_value,
        total_amount=subtotal_value + tax_value,
        amount_paid=Decimal("0"),
        issue_date=issue_date or now,
        due_date=due_date,
        period_start=period_start,
        period_end=period_end,
        notes=notes,
    )
    if invoice.status == INVOICE_STATUS_SENT and due_date is None:
        # Keep the due date explicit in the ledger. This is an operational
        # default only; the operator can change it before sending.
        invoice.due_date = now + timedelta(days=7)
    refresh_invoice_status(invoice, now)
    db.add(invoice)
    db.flush()

    if subscription is not None:
        log_subscription_history(
            db,
            subscription,
            "INVOICE_CREATED",
            amount=float(invoice.total_amount),
            currency=invoice.currency,
            details={
                "invoice_id": invoice.id,
                "invoice_number": invoice.invoice_number,
                "status": invoice.status,
            },
        )
    return invoice


def update_invoice(
    db: Session,
    invoice: PlatformInvoice,
    changes: Dict[str, Any],
) -> PlatformInvoice:
    if invoice.status == INVOICE_STATUS_VOID:
        raise ValueError("A void invoice cannot be edited.")

    if "subtotal" in changes and changes["subtotal"] is not None:
        invoice.subtotal = _money(changes["subtotal"])
    if "tax_amount" in changes and changes["tax_amount"] is not None:
        invoice.tax_amount = _money(changes["tax_amount"])
    if invoice.subtotal < 0 or invoice.tax_amount < 0:
        raise ValueError("Invoice amounts cannot be negative.")
    invoice.total_amount = _money(invoice.subtotal) + _money(invoice.tax_amount)
    if _money(invoice.amount_paid) > invoice.total_amount:
        raise ValueError(
            "The new total is lower than the amount already paid on this invoice."
        )

    if changes.get("description") is not None:
        invoice.description = str(changes["description"]).strip()[:255] or None
    if changes.get("currency") is not None:
        invoice.currency = str(changes["currency"]).strip().upper()[:10]
    if changes.get("issue_date") is not None:
        invoice.issue_date = changes["issue_date"]
    if changes.get("due_date") is not None:
        invoice.due_date = changes["due_date"]
    if changes.get("period_start") is not None:
        invoice.period_start = changes["period_start"]
    if changes.get("period_end") is not None:
        invoice.period_end = changes["period_end"]
    if changes.get("notes") is not None:
        invoice.notes = changes["notes"]

    if changes.get("status") is not None:
        new_status = validate_invoice_status(changes["status"])
        if new_status == INVOICE_STATUS_VOID:
            invoice.status = INVOICE_STATUS_VOID
            invoice.voided_at = datetime.utcnow()
        elif new_status == INVOICE_STATUS_PAID:
            raise ValueError("Invoice status PAID is derived from recorded payments.")
        elif new_status == INVOICE_STATUS_OVERDUE:
            raise ValueError("Invoice status OVERDUE is derived from the due date.")
        else:
            invoice.status = new_status

    refresh_invoice_status(invoice)
    db.flush()
    return invoice


def record_payment(
    db: Session,
    company: PlatformCompany,
    *,
    invoice: Optional[PlatformInvoice] = None,
    amount: Any,
    currency: Optional[str] = None,
    gateway: Optional[str] = None,
    reference: Optional[str] = None,
    method: Optional[str] = None,
    status_value: Optional[str] = None,
    paid_at: Optional[datetime] = None,
    notes: Optional[str] = None,
    failure_reason: Optional[str] = None,
) -> PlatformPayment:
    payment_value = _money(amount)
    if payment_value <= 0:
        raise ValueError("Payment amount must be greater than zero.")
    normalized_status = validate_payment_status(status_value) or PAYMENT_STATUS_SUCCEEDED
    gateway_value = validate_gateway(gateway)

    if invoice is not None:
        if invoice.company_id != company.id:
            raise ValueError("The invoice does not belong to this company.")
        if invoice.status == INVOICE_STATUS_VOID:
            raise ValueError("Payments cannot be recorded against a void invoice.")
        if invoice.status == INVOICE_STATUS_PAID:
            raise ValueError("This invoice is already fully paid.")
        if normalized_status == PAYMENT_STATUS_SUCCEEDED:
            outstanding = _money(invoice.total_amount) - _money(invoice.amount_paid)
            if payment_value > outstanding:
                raise ValueError(
                    f"Payment exceeds the outstanding balance of {outstanding}."
                )
        currency = currency or invoice.currency

    payment = PlatformPayment(
        company_id=company.id,
        invoice_id=invoice.id if invoice is not None else None,
        payment_number=next_payment_number(db),
        gateway=gateway_value,
        reference=(reference or "").strip()[:255] or None,
        status=normalized_status,
        currency=(currency or company.currency or "INR").strip().upper()[:10],
        amount=payment_value,
        method=(method or "").strip()[:50] or None,
        paid_at=paid_at or (
            datetime.utcnow()
            if normalized_status == PAYMENT_STATUS_SUCCEEDED
            else None
        ),
        failure_reason=(failure_reason or "").strip()[:500] or None,
        notes=notes,
    )
    db.add(payment)
    db.flush()

    if invoice is not None and normalized_status == PAYMENT_STATUS_SUCCEEDED:
        invoice.amount_paid = _money(invoice.amount_paid) + payment_value
        refresh_invoice_status(invoice)
        if invoice.subscription_id:
            subscription = (
                db.query(PlatformSubscription)
                .filter(PlatformSubscription.id == invoice.subscription_id)
                .first()
            )
            if subscription is not None:
                log_subscription_history(
                    db,
                    subscription,
                    "PAYMENT_RECORDED",
                    amount=float(payment_value),
                    currency=payment.currency,
                    details={
                        "payment_id": payment.id,
                        "payment_number": payment.payment_number,
                        "invoice_id": invoice.id,
                        "invoice_status": invoice.status,
                    },
                )
    return payment


def update_payment_status(
    db: Session,
    payment: PlatformPayment,
    new_status: str,
    *,
    failure_reason: Optional[str] = None,
) -> PlatformPayment:
    normalized = validate_payment_status(new_status)
    if normalized == payment.status:
        return payment
    invoice = payment.invoice
    was_successful = payment.status == PAYMENT_STATUS_SUCCEEDED
    now = datetime.utcnow()

    if was_successful and invoice is not None:
        invoice.amount_paid = max(
            Decimal("0"), _money(invoice.amount_paid) - _money(payment.amount)
        )
        refresh_invoice_status(invoice)

    payment.status = normalized
    if normalized == PAYMENT_STATUS_SUCCEEDED:
        if invoice is not None:
            outstanding = _money(invoice.total_amount) - _money(invoice.amount_paid)
            if _money(payment.amount) > outstanding:
                payment.status = PAYMENT_STATUS_PENDING
                raise ValueError(
                    f"Payment exceeds the outstanding balance of {outstanding}."
                )
            invoice.amount_paid = _money(invoice.amount_paid) + _money(payment.amount)
            refresh_invoice_status(invoice)
        payment.paid_at = payment.paid_at or now
        payment.failure_reason = None
    elif normalized == PAYMENT_STATUS_REFUNDED:
        payment.refunded_at = now
    elif normalized == PAYMENT_STATUS_FAILED:
        payment.failure_reason = (failure_reason or "").strip()[:500] or None

    db.flush()
    return payment


def void_invoice(invoice: PlatformInvoice, reason: Optional[str] = None) -> None:
    if invoice.status == INVOICE_STATUS_VOID:
        return
    if _money(invoice.amount_paid) > 0:
        raise ValueError("An invoice with recorded payments cannot be voided.")
    invoice.status = INVOICE_STATUS_VOID
    invoice.voided_at = datetime.utcnow()
    if reason:
        line = f"Voided: {reason.strip()}"
        invoice.notes = f"{invoice.notes}\n{line}" if invoice.notes else line


def invoice_payload(invoice: PlatformInvoice) -> Dict[str, Any]:
    company = invoice.company
    outstanding = max(
        Decimal("0"), _money(invoice.total_amount) - _money(invoice.amount_paid)
    )
    return {
        "id": invoice.id,
        "company_id": invoice.company_id,
        "company_name": company.name if company else None,
        "company_tenant_id": company.tenant_id if company else None,
        "subscription_id": invoice.subscription_id,
        "invoice_number": invoice.invoice_number,
        "status": invoice.status,
        "currency": invoice.currency,
        "description": invoice.description,
        "subtotal": float(_money(invoice.subtotal)),
        "tax_amount": float(_money(invoice.tax_amount)),
        "total_amount": float(_money(invoice.total_amount)),
        "amount_paid": float(_money(invoice.amount_paid)),
        "outstanding": float(outstanding),
        "issue_date": invoice.issue_date,
        "due_date": invoice.due_date,
        "period_start": invoice.period_start,
        "period_end": invoice.period_end,
        "paid_at": invoice.paid_at,
        "voided_at": invoice.voided_at,
        "notes": invoice.notes,
        "created_at": invoice.created_at,
        "updated_at": invoice.updated_at,
    }


def payment_payload(payment: PlatformPayment) -> Dict[str, Any]:
    invoice = payment.invoice
    company_row = payment.company or (invoice.company if invoice else None)
    return {
        "id": payment.id,
        "company_id": payment.company_id,
        "company_name": company_row.name if company_row else None,
        "invoice_id": payment.invoice_id,
        "invoice_number": invoice.invoice_number if invoice else None,
        "payment_number": payment.payment_number,
        "gateway": payment.gateway,
        "reference": payment.reference,
        "status": payment.status,
        "currency": payment.currency,
        "amount": float(_money(payment.amount)),
        "method": payment.method,
        "paid_at": payment.paid_at,
        "failure_reason": payment.failure_reason,
        "refunded_at": payment.refunded_at,
        "notes": payment.notes,
        "created_at": payment.created_at,
        "updated_at": payment.updated_at,
    }


def history_payload(row: PlatformSubscriptionHistory) -> Dict[str, Any]:
    import json

    details = None
    if row.details:
        try:
            details = json.loads(row.details)
        except (TypeError, ValueError):
            details = row.details
    return {
        "id": row.id,
        "subscription_id": row.subscription_id,
        "company_id": row.company_id,
        "plan_id": row.plan_id,
        "event": row.event,
        "from_status": row.from_status,
        "to_status": row.to_status,
        "from_plan_id": row.from_plan_id,
        "to_plan_id": row.to_plan_id,
        "amount": float(_money(row.amount)) if row.amount is not None else None,
        "currency": row.currency,
        "effective_at": row.effective_at,
        "details": details,
        "actor_id": row.actor_id,
        "actor_username": row.actor_username,
        "created_at": row.created_at,
    }


def billing_metrics(db: Session) -> Dict[str, Any]:
    """Return real platform billing totals. No CRM Finance row is queried."""
    invoice_rows = (
        db.query(
            PlatformInvoice.status,
            func.count(PlatformInvoice.id),
            func.coalesce(func.sum(PlatformInvoice.total_amount), 0),
            func.coalesce(func.sum(PlatformInvoice.amount_paid), 0),
        )
        .group_by(PlatformInvoice.status)
        .all()
    )
    by_status: Dict[str, int] = {}
    invoiced = Decimal("0")
    collected = Decimal("0")
    for status_value, count, total, paid in invoice_rows:
        by_status[str(status_value)] = int(count or 0)
        invoiced += _money(total)
        collected += _money(paid)

    outstanding = max(Decimal("0"), invoiced - collected)
    overdue = _money(
        db.query(func.coalesce(func.sum(PlatformInvoice.total_amount), 0))
        .filter(PlatformInvoice.status == INVOICE_STATUS_OVERDUE)
        .scalar()
    )
    overdue_outstanding = _money(
        db.query(
            func.coalesce(
                func.sum(PlatformInvoice.total_amount - PlatformInvoice.amount_paid), 0
            )
        )
        .filter(PlatformInvoice.status == INVOICE_STATUS_OVERDUE)
        .scalar()
    )
    failed_count = int(
        db.query(func.count(PlatformPayment.id))
        .filter(PlatformPayment.status == PAYMENT_STATUS_FAILED)
        .scalar()
        or 0
    )
    failed_amount = _money(
        db.query(func.coalesce(func.sum(PlatformPayment.amount), 0))
        .filter(PlatformPayment.status == PAYMENT_STATUS_FAILED)
        .scalar()
    )
    pending_count = int(
        db.query(func.count(PlatformPayment.id))
        .filter(PlatformPayment.status == PAYMENT_STATUS_PENDING)
        .scalar()
        or 0
    )
    payment_rows = (
        db.query(PlatformPayment.status, func.count(PlatformPayment.id))
        .group_by(PlatformPayment.status)
        .all()
    )
    payments_by_status = {
        str(status_value): int(count or 0) for status_value, count in payment_rows
    }
    return {
        "available": True,
        "currency": "INR",
        "invoices": {
            "total": sum(by_status.values()),
            "by_status": by_status,
            "invoiced": float(invoiced),
            "collected": float(collected),
            "outstanding": float(outstanding),
            "overdue_count": by_status.get(INVOICE_STATUS_OVERDUE, 0),
            "overdue_amount": float(overdue),
            "overdue_outstanding": float(overdue_outstanding),
        },
        "payments": {
            "total": sum(payments_by_status.values()),
            "by_status": payments_by_status,
            "failed_count": failed_count,
            "failed_amount": float(failed_amount),
            "pending_count": pending_count,
            "refunded_count": payments_by_status.get(PAYMENT_STATUS_REFUNDED, 0),
        },
    }


def recent_payments(db: Session, limit: int = 5) -> Iterable[Dict[str, Any]]:
    rows = (
        db.query(PlatformPayment)
        .order_by(PlatformPayment.created_at.desc(), PlatformPayment.id.desc())
        .limit(limit)
        .all()
    )
    return [payment_payload(row) for row in rows]
