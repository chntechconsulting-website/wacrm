import io
import csv
import logging
from datetime import datetime, date, timedelta
from typing import Dict, Any, List, Optional, Tuple
from sqlalchemy.orm import Session
from sqlalchemy import func, desc, or_, and_, select

from models.finance import Payment, CustomerSubscription, SubscriptionHistory, RefundRequest
from models.quotation import Quotation
from models.customer import Customer
from models.lead import Lead
from models.employee import Employee
from models.user import User
from models.workflow import FinanceHandoff
from services.tax_invoice_builder import build_tax_invoice_model_pdf, CHN_COMPANY_INFO
from services.upsell_service import is_upsell_document, upsell_added_licences
from utils.document_status import invoice_document_status
from utils.payment_status import (
    FINANCE_STATUS_PAID,
    FINANCE_STATUS_PENDING,
    PAYMENT_STATUS_PAID,
    PAYMENT_STATUS_PARTIALLY_PAID,
    normalize_finance_status,
    normalize_payment_status,
)

logger = logging.getLogger("finance_service")


def _exclude_bd_quotations(query):
    """Keep Business Development invoices out of the normal Finance module.

    BD is a separate department. Its quotations and invoices are only handled
    from the BD section, so Finance dashboards, invoice lists, PDFs and payment
    lookups can never expose BD financial data.
    """
    bd_lead_ids = select(Lead.id).where(
        Lead.department_id == "BUSINESS_DEVELOPMENT"
    )
    return query.filter(
        or_(
            Quotation.lead_id.is_(None),
            ~Quotation.lead_id.in_(bd_lead_ids),
        )
    )


def _exclude_bd_handoffs(query):
    """Keep Finance handoffs that belong to a BD lead out of normal Finance."""
    bd_lead_ids = _bd_lead_ids()
    return query.filter(
        or_(
            FinanceHandoff.lead_id.is_(None),
            ~FinanceHandoff.lead_id.in_(bd_lead_ids),
        )
    )


def _bd_lead_ids():
    return select(Lead.id).where(Lead.department_id == "BUSINESS_DEVELOPMENT")


def _exclude_bd_customers(query):
    """Keep BD-converted customers out of normal Finance customer lists."""
    bd_lead_ids = _bd_lead_ids()
    return query.filter(
        or_(
            Customer.converted_from_lead.is_(None),
            ~Customer.converted_from_lead.in_(bd_lead_ids),
        )
    )


def _exclude_bd_payments(query):
    """Keep every payment tied to a BD record out of normal Finance views."""
    bd_lead_ids = _bd_lead_ids()
    bd_invoice_ids = select(Quotation.id).where(Quotation.lead_id.in_(bd_lead_ids))
    bd_handoff_ids = select(FinanceHandoff.id).where(
        FinanceHandoff.lead_id.in_(bd_lead_ids)
    )
    bd_customer_ids = select(Customer.id).where(
        Customer.converted_from_lead.in_(bd_lead_ids)
    )
    return query.filter(
        or_(Payment.invoice_id.is_(None), ~Payment.invoice_id.in_(bd_invoice_ids)),
        or_(Payment.lead_id.is_(None), ~Payment.lead_id.in_(bd_lead_ids)),
        or_(
            Payment.finance_handoff_id.is_(None),
            ~Payment.finance_handoff_id.in_(bd_handoff_ids),
        ),
        or_(
            Payment.customer_id.is_(None),
            ~Payment.customer_id.in_(bd_customer_ids),
        ),
    )


def _exclude_bd_refunds(query):
    bd_lead_ids = _bd_lead_ids()
    bd_customer_ids = select(Customer.id).where(
        Customer.converted_from_lead.in_(bd_lead_ids)
    )
    bd_invoice_ids = select(Quotation.id).where(Quotation.lead_id.in_(bd_lead_ids))
    bd_payment_ids = select(Payment.id).where(
        or_(
            Payment.lead_id.in_(bd_lead_ids),
            Payment.invoice_id.in_(bd_invoice_ids),
        )
    )
    return query.filter(
        or_(
            RefundRequest.customer_id.is_(None),
            ~RefundRequest.customer_id.in_(bd_customer_ids),
        ),
        or_(
            RefundRequest.invoice_id.is_(None),
            ~RefundRequest.invoice_id.in_(bd_invoice_ids),
        ),
        or_(
            RefundRequest.payment_id.is_(None),
            ~RefundRequest.payment_id.in_(bd_payment_ids),
        ),
    )


def _exclude_bd_subscriptions(query):
    bd_customer_ids = select(Customer.id).where(
        Customer.converted_from_lead.in_(_bd_lead_ids())
    )
    return query.filter(
        or_(
            CustomerSubscription.customer_id.is_(None),
            ~CustomerSubscription.customer_id.in_(bd_customer_ids),
        )
    )


def _naive_datetime(value):
    """Return a naive UTC datetime; SQLite/MySQL return naive values already."""
    if value is None:
        return None
    return value.replace(tzinfo=None) if getattr(value, "tzinfo", None) else value


def _invoice_is_paid(inv: Quotation) -> bool:
    if normalize_payment_status(inv.payment_status) == PAYMENT_STATUS_PAID:
        return True
    grand_total = float(inv.grand_total or 0.0)
    return grand_total > 0 and float(inv.amount_paid or 0.0) >= grand_total


def _paid_workflow_entries(db: Session) -> List[Dict[str, Any]]:
    """Paid invoices/handoffs that have no Payment ledger row.

    Before payment confirmation started writing ledger rows, Finance was
    verified directly on the handoff and only the invoice/handoff snapshot
    existed. The Payments page and revenue reports must still see that money.
    The logic mirrors the Finance dashboard so every page counts the same
    receipt once and excludes Business Development.
    """
    payments = _exclude_bd_payments(
        db.query(Payment).filter(Payment.status == "PAID")
    ).all()
    paid_payment_invoice_ids = {
        doc_id
        for payment in payments
        for doc_id in (payment.invoice_id, payment.proforma_id)
        if doc_id
    }
    paid_payment_handoff_ids = {
        payment.finance_handoff_id
        for payment in payments
        if payment.finance_handoff_id
    }

    invoices = _exclude_bd_quotations(db.query(Quotation)).filter(
        Quotation.doc_type == "invoice",
        Quotation.status != "cancelled",
    ).all()
    invoice_numbers = {
        str(invoice.doc_number).strip()
        for invoice in invoices
        if invoice.doc_number
    }
    lead_ids_with_invoice = {
        invoice.lead_id for invoice in invoices if invoice.lead_id
    }

    handoffs = _exclude_bd_handoffs(db.query(FinanceHandoff)).all()
    handoff_by_invoice_number = {}
    for handoff in handoffs:
        number = str(handoff.invoice_number or "").strip()
        if number:
            handoff_by_invoice_number.setdefault(number, handoff)
    invoiced_handoff_ids = {
        handoff.id
        for number, handoff in handoff_by_invoice_number.items()
        if number in invoice_numbers
    }

    entries: List[Dict[str, Any]] = []

    for invoice in invoices:
        if not _invoice_is_paid(invoice):
            continue
        if invoice.id in paid_payment_invoice_ids:
            continue
        handoff = handoff_by_invoice_number.get(
            str(invoice.doc_number or "").strip()
        )
        if handoff and handoff.id in paid_payment_handoff_ids:
            continue
        amount_paid = float(invoice.amount_paid or 0.0)
        amount = amount_paid if amount_paid > 0 else float(invoice.grand_total or 0.0)
        if amount <= 0:
            continue
        entries.append({
            "id": f"workflow-invoice-{invoice.id}",
            "source": "WORKFLOW_INVOICE",
            "payment_number": invoice.doc_number,
            "customer_id": invoice.customer_id,
            "customer_name": (
                invoice.company_name
                or invoice.customer_name
                or (handoff.customer_name if handoff else None)
                or "Direct Customer"
            ),
            "invoice_id": invoice.id,
            "invoice_number": invoice.doc_number,
            "finance_handoff_id": handoff.id if handoff else None,
            "lead_id": invoice.lead_id,
            "amount": round(amount, 2),
            "currency": "INR",
            "payment_method": (
                normalize_payment_mode_label(handoff.payment_mode)
                if handoff and handoff.payment_mode
                else "OTHER"
            ),
            "payment_type": "WORKFLOW",
            "status": "PAID",
            "transaction_reference": (
                (handoff.bank_reference if handoff else None)
                or invoice.doc_number
            ),
            "bank_name": handoff.bank_name if handoff else None,
            "razorpay_order_id": None,
            "razorpay_payment_id": None,
            "payment_date": _naive_datetime(
                (handoff.payment_date or handoff.confirmed_at)
                if handoff
                else (invoice.issue_date or invoice.created_at)
            ),
            "notes": "Payment verified through the Finance workflow.",
            "created_at": _naive_datetime(
                invoice.issue_date or invoice.created_at
            ),
        })

    for handoff in handoffs:
        if handoff.id in paid_payment_handoff_ids:
            continue
        if normalize_finance_status(handoff.status) != FINANCE_STATUS_PAID:
            continue
        if handoff.id in invoiced_handoff_ids:
            continue
        if (
            handoff.invoice_number
            and str(handoff.invoice_number).strip() in invoice_numbers
        ):
            continue
        if not handoff.invoice_number and handoff.lead_id in lead_ids_with_invoice:
            continue
        amount = float(handoff.paid_amount or 0.0) or float(
            handoff.final_amount or 0.0
        )
        if amount <= 0:
            continue
        entries.append({
            "id": f"workflow-handoff-{handoff.id}",
            "source": "WORKFLOW_HANDOFF",
            "payment_number": (
                handoff.invoice_number or f"FH-{handoff.id:04d}"
            ),
            "customer_id": handoff.customer_id,
            "customer_name": (
                handoff.company_name
                or handoff.customer_name
                or "Direct Customer"
            ),
            "invoice_id": None,
            "invoice_number": handoff.invoice_number,
            "finance_handoff_id": handoff.id,
            "lead_id": handoff.lead_id,
            "amount": round(amount, 2),
            "currency": "INR",
            "payment_method": normalize_payment_mode_label(
                handoff.payment_mode
            ),
            "payment_type": "WORKFLOW",
            "status": "PAID",
            "transaction_reference": (
                handoff.bank_reference
                or handoff.payment_reference
                or handoff.invoice_number
            ),
            "bank_name": handoff.bank_name,
            "razorpay_order_id": None,
            "razorpay_payment_id": None,
            "payment_date": _naive_datetime(
                handoff.payment_date
                or handoff.confirmed_at
                or handoff.created_at
            ),
            "notes": "Payment verified through the Finance workflow.",
            "created_at": _naive_datetime(handoff.created_at),
        })

    return entries


def normalize_payment_mode_label(value) -> str:
    """Map workflow payment modes onto the ledger's method vocabulary."""
    label = str(value or "").strip().upper().replace("-", "_").replace(" ", "_")
    if "RAZORPAY" in label:
        return "RAZORPAY"
    if "UPI" in label:
        return "UPI"
    if "CHEQUE" in label or "CHECK" in label:
        return "CHEQUE"
    if "CASH" in label:
        return "CASH"
    if "CARD" in label:
        return "CARD"
    if "BANK" in label or "NEFT" in label or "RTGS" in label or "IMPS" in label:
        return "BANK_TRANSFER"
    if "ONLINE" in label:
        return "RAZORPAY"
    return label or "OTHER"


def _payment_ledger_entry(payment: Payment) -> Dict[str, Any]:
    customer_name = (
        payment.customer.company_name or payment.customer.contact_name
        if payment.customer
        else "Direct Customer"
    )
    return {
        "id": payment.id,
        "source": "LEDGER",
        "payment_number": payment.payment_number,
        "customer_id": payment.customer_id,
        "customer_name": customer_name,
        "invoice_id": payment.invoice_id,
        "invoice_number": payment.invoice.doc_number if payment.invoice else None,
        "finance_handoff_id": payment.finance_handoff_id,
        "lead_id": payment.lead_id,
        "amount": float(payment.amount or 0.0),
        "currency": payment.currency,
        "payment_method": payment.payment_method,
        "payment_type": payment.payment_type,
        "status": payment.status,
        "transaction_reference": payment.transaction_reference,
        "bank_name": payment.bank_name,
        "razorpay_order_id": payment.razorpay_order_id,
        "razorpay_payment_id": payment.razorpay_payment_id,
        "payment_date": _naive_datetime(payment.payment_date),
        "notes": payment.notes,
        "created_at": _naive_datetime(payment.created_at),
    }


def _all_payment_entries(db: Session) -> List[Dict[str, Any]]:
    """Every Finance receipt: ledger rows plus legacy workflow confirmations."""
    entries = [
        _payment_ledger_entry(payment)
        for payment in _exclude_bd_payments(db.query(Payment)).all()
    ]
    entries.extend(_paid_workflow_entries(db))
    return entries


def _is_bd_lead_id(db: Session, lead_id) -> bool:
    if not lead_id:
        return False
    department = (
        db.query(Lead.department_id).filter(Lead.id == lead_id).scalar()
    )
    return str(department or "").strip().upper() in (
        "BUSINESS_DEVELOPMENT",
        "BD",
    )


def _assert_not_bd_finance_refs(
    db: Session,
    *,
    customer_id=None,
    invoice_id=None,
    handoff_id=None,
    lead_id=None,
    payment_id=None,
) -> None:
    """Block Finance from attaching or mutating BD financial records.

    The BD section owns its quotations, invoices, handoffs and payments. A
    guessed id from the normal Finance screens must not reach them.
    """
    message = "Business Development records are managed in the BD section."
    if _is_bd_lead_id(db, lead_id):
        raise ValueError(message)
    if invoice_id:
        invoice_lead = (
            db.query(Quotation.lead_id)
            .filter(Quotation.id == invoice_id)
            .scalar()
        )
        if _is_bd_lead_id(db, invoice_lead):
            raise ValueError(message)
    if handoff_id:
        handoff_lead = (
            db.query(FinanceHandoff.lead_id)
            .filter(FinanceHandoff.id == handoff_id)
            .scalar()
        )
        if _is_bd_lead_id(db, handoff_lead):
            raise ValueError(message)
    if customer_id:
        customer_lead = (
            db.query(Customer.converted_from_lead)
            .filter(Customer.id == customer_id)
            .scalar()
        )
        if _is_bd_lead_id(db, customer_lead):
            raise ValueError(message)
    if payment_id:
        payment = db.query(Payment).filter(Payment.id == payment_id).first()
        if payment:
            if _is_bd_lead_id(db, payment.lead_id):
                raise ValueError(message)
            if payment.invoice_id:
                invoice_lead = (
                    db.query(Quotation.lead_id)
                    .filter(Quotation.id == payment.invoice_id)
                    .scalar()
                )
                if _is_bd_lead_id(db, invoice_lead):
                    raise ValueError(message)
            if payment.finance_handoff_id:
                handoff_lead = (
                    db.query(FinanceHandoff.lead_id)
                    .filter(FinanceHandoff.id == payment.finance_handoff_id)
                    .scalar()
                )
                if _is_bd_lead_id(db, handoff_lead):
                    raise ValueError(message)
            if payment.customer_id:
                customer_lead = (
                    db.query(Customer.converted_from_lead)
                    .filter(Customer.id == payment.customer_id)
                    .scalar()
                )
                if _is_bd_lead_id(db, customer_lead):
                    raise ValueError(message)


def _require_scoped_row(db: Session, model, row_id, label: str):
    """Resolve a tenant-owned reference inside the current tenant scope.

    ORM scoping makes a foreign-tenant row invisible, so a caller cannot use a
    guessed ID to attach a payment or refund to another tenant's invoice,
    customer, handoff or lead.
    """
    if row_id in (None, ""):
        return None
    row = db.query(model).filter(model.id == row_id).first()
    if row is None:
        raise ValueError(f"{label} not found.")
    return row


class FinanceService:

    @staticmethod
    def get_dashboard_kpis(db: Session, period: str = "month") -> Dict[str, Any]:
        """
        Calculates production financial KPIs from actual database records:
        - Total Revenue (PAID ledger payments + workflow-confirmed invoices/handoffs)
        - Current Month Revenue
        - Pending Payments (unpaid/partial invoices + pending Finance handoffs)
        - Paid Invoices
        - Overdue Payments
        - Total Refunds
        """
        now = datetime.utcnow()
        current_year = now.year
        current_month = now.month
        first_day_current_month = datetime(current_year, current_month, 1)
        first_day_prev_month = (first_day_current_month - timedelta(days=1)).replace(day=1)

        def _naive(value):
            """SQLite/MySQL return naive datetimes; normalise any aware value."""
            if value is None:
                return None
            return value.replace(tzinfo=None) if getattr(value, "tzinfo", None) else value

        def _canonical_payment_method(value):
            label = str(value or "").strip().upper().replace("-", "_")
            if "RAZORPAY" in label:
                return "RAZORPAY"
            if "UPI" in label:
                return "UPI"
            if "CHEQUE" in label or "CHECK" in label:
                return "CHEQUE"
            if "CASH" in label:
                return "CASH"
            if "CARD" in label:
                return "CARD"
            if "BANK" in label or "NEFT" in label or "RTGS" in label or "IMPS" in label:
                return "BANK_TRANSFER"
            return label or "OTHER"

        # 1. Revenue explicitly recorded in the Finance payments ledger.
        # Excludes FAILED, PENDING, and REFUNDED payments.
        paid_payments = db.query(Payment).filter(Payment.status == "PAID").all()
        total_paid_payments = sum(float(p.amount or 0.0) for p in paid_payments)
        current_month_revenue = sum(
            float(p.amount or 0.0)
            for p in paid_payments
            if _naive(p.payment_date) and _naive(p.payment_date) >= first_day_current_month
        )
        prev_month_revenue = sum(
            float(p.amount or 0.0)
            for p in paid_payments
            if _naive(p.payment_date)
            and first_day_prev_month <= _naive(p.payment_date) < first_day_current_month
        )

        paid_payment_invoice_ids = {
            doc_id
            for p in paid_payments
            for doc_id in (p.invoice_id, p.proforma_id)
            if doc_id
        }
        paid_payment_handoff_ids = {
            p.finance_handoff_id for p in paid_payments if p.finance_handoff_id
        }

        # 2. Total Refunds (PROCESSED)
        total_refunds_amount = db.query(
            func.coalesce(func.sum(RefundRequest.amount), 0.0)
        ).filter(RefundRequest.status == "PROCESSED").scalar() or 0.0
        
        total_refunds_count = db.query(RefundRequest).filter(
            RefundRequest.status == "PROCESSED"
        ).count()

        pending_refunds_count = db.query(RefundRequest).filter(
            RefundRequest.status.in_(["REQUESTED", "UNDER_REVIEW", "APPROVED"])
        ).count()

        # 3. Invoice Metrics
        invoices = _exclude_bd_quotations(db.query(Quotation)).filter(
            Quotation.doc_type == "invoice",
            Quotation.status != "cancelled"
        ).all()
        total_invoices_count = len(invoices)

        invoice_numbers = {
            str(inv.doc_number).strip() for inv in invoices if inv.doc_number
        }
        lead_ids_with_invoice = {inv.lead_id for inv in invoices if inv.lead_id}

        finance_handoffs = _exclude_bd_handoffs(
            db.query(FinanceHandoff)
        ).all()
        handoff_by_invoice_number = {}
        for handoff in finance_handoffs:
            number = str(handoff.invoice_number or "").strip()
            if number:
                handoff_by_invoice_number.setdefault(number, handoff)

        invoiced_handoff_ids = {
            handoff.id
            for number, handoff in handoff_by_invoice_number.items()
            if number in invoice_numbers
        }

        def _invoice_is_paid(inv):
            if normalize_payment_status(inv.payment_status) == PAYMENT_STATUS_PAID:
                return True
            grand_total = float(inv.grand_total or 0.0)
            return grand_total > 0 and float(inv.amount_paid or 0.0) >= grand_total

        # Paid Invoices
        paid_invoices = [inv for inv in invoices if _invoice_is_paid(inv)]
        paid_invoices_count = len(paid_invoices)
        paid_invoices_amount = sum(float(inv.grand_total or 0.0) for inv in paid_invoices)

        # Workflow-confirmed payments do not create Payment ledger rows; the
        # Finance handoff/invoice is the source of truth. Include them in
        # revenue without double-counting invoices that already have a payment.
        workflow_revenue = []

        def _add_workflow_revenue(
            amount, revenue_date, method, customer_name, reference, payment_number, source_id
        ):
            amount = float(amount or 0.0)
            if amount <= 0:
                return
            workflow_revenue.append({
                "amount": amount,
                "date": _naive(revenue_date),
                "method": _canonical_payment_method(method),
                "customer_name": customer_name or "Direct Client",
                "reference": reference,
                "payment_number": payment_number,
                "source_id": source_id,
            })

        for inv in paid_invoices:
            if inv.id in paid_payment_invoice_ids:
                continue
            handoff = handoff_by_invoice_number.get(str(inv.doc_number or "").strip())
            if handoff and handoff.id in paid_payment_handoff_ids:
                continue
            amount_paid = float(inv.amount_paid or 0.0)
            _add_workflow_revenue(
                amount=amount_paid if amount_paid > 0 else float(inv.grand_total or 0.0),
                revenue_date=(
                    (handoff.payment_date or handoff.confirmed_at) if handoff else None
                ) or inv.issue_date or inv.created_at,
                method=(handoff.payment_mode if handoff else None) or "OTHER",
                customer_name=inv.customer_name or (handoff.customer_name if handoff else None),
                reference=(handoff.bank_reference if handoff else None) or inv.doc_number,
                payment_number=inv.doc_number,
                source_id=inv.id,
            )

        # Paid handoffs that never produced an invoice row (legacy records).
        for handoff in finance_handoffs:
            if handoff.id in paid_payment_handoff_ids:
                continue
            if normalize_finance_status(handoff.status) != FINANCE_STATUS_PAID:
                continue
            if handoff.id in invoiced_handoff_ids:
                continue
            if handoff.invoice_number and str(handoff.invoice_number).strip() in invoice_numbers:
                continue
            if not handoff.invoice_number and handoff.lead_id in lead_ids_with_invoice:
                # A paid invoice already represents this deal.
                continue
            _add_workflow_revenue(
                amount=float(handoff.paid_amount or 0.0) or float(handoff.final_amount or 0.0),
                revenue_date=handoff.payment_date or handoff.confirmed_at or handoff.created_at,
                method=handoff.payment_mode or "OTHER",
                customer_name=handoff.customer_name,
                reference=handoff.bank_reference or handoff.invoice_number,
                payment_number=handoff.invoice_number or f"FH-{handoff.id:04d}",
                source_id=handoff.id,
            )

        workflow_revenue_total = sum(item["amount"] for item in workflow_revenue)
        total_revenue = total_paid_payments + workflow_revenue_total
        current_month_revenue += sum(
            item["amount"]
            for item in workflow_revenue
            if item["date"] and item["date"] >= first_day_current_month
        )
        prev_month_revenue += sum(
            item["amount"]
            for item in workflow_revenue
            if item["date"]
            and first_day_prev_month <= item["date"] < first_day_current_month
        )

        # Pending Invoices
        pending_invoices = []
        for inv in invoices:
            if _invoice_is_paid(inv):
                continue
            remaining = max(
                0.0,
                float(inv.grand_total or 0.0) - float(inv.amount_paid or 0.0)
            )
            if remaining > 0:
                pending_invoices.append(inv)

        pending_payments_count = len(pending_invoices)
        pending_payments_amount = sum(
            max(0.0, float(inv.grand_total or 0.0) - float(inv.amount_paid or 0.0))
            for inv in pending_invoices
        )

        # Pending Finance handoffs (deals waiting for payment verification).
        # Skip any handoff already represented by an invoice so the same deal
        # is never counted twice.
        pending_handoffs = []
        for handoff in finance_handoffs:
            if normalize_finance_status(handoff.status) != FINANCE_STATUS_PENDING:
                continue
            if handoff.id in invoiced_handoff_ids:
                continue
            if handoff.invoice_number and str(handoff.invoice_number).strip() in invoice_numbers:
                continue
            if handoff.lead_id in lead_ids_with_invoice:
                continue
            remaining = max(
                0.0,
                float(handoff.final_amount or 0.0) - float(handoff.paid_amount or 0.0)
            )
            if remaining > 0:
                pending_handoffs.append(handoff)

        pending_payments_count += len(pending_handoffs)
        pending_payments_amount += sum(
            max(
                0.0,
                float(handoff.final_amount or 0.0) - float(handoff.paid_amount or 0.0)
            )
            for handoff in pending_handoffs
        )

        # Overdue Payments (due_date past now and unpaid)
        overdue_invoices = []
        for inv in pending_invoices:
            due = inv.due_date
            if not due and inv.issue_date:
                due = inv.issue_date + timedelta(days=15)
            elif not due and inv.created_at:
                due = inv.created_at + timedelta(days=15)
            
            if due and _naive(due) < now:
                overdue_invoices.append(inv)
        
        overdue_payments_count = len(overdue_invoices)
        overdue_payments_amount = sum(
            max(0.0, float(inv.grand_total or 0.0) - float(inv.amount_paid or 0.0))
            for inv in overdue_invoices
        )

        # Net Revenue (Total Collected Revenue - Processed Refunds)
        net_revenue = max(0.0, total_revenue - total_refunds_amount)

        # 4. Subscription Overview
        active_subs_count = db.query(CustomerSubscription).filter(
            CustomerSubscription.status == "ACTIVE"
        ).count()

        upcoming_renewals_30_days = db.query(CustomerSubscription).filter(
            CustomerSubscription.status.in_(["ACTIVE", "UPCOMING_RENEWAL"]),
            CustomerSubscription.renewal_date >= now,
            CustomerSubscription.renewal_date <= (now + timedelta(days=30))
        ).count()

        expired_subs_count = db.query(CustomerSubscription).filter(
            or_(
                CustomerSubscription.status == "EXPIRED",
                and_(CustomerSubscription.renewal_date < now, CustomerSubscription.status != "CANCELLED")
            )
        ).count()

        # 5. Monthly Revenue Trend (Past 6 Months)
        monthly_trend = []
        for i in range(5, -1, -1):
            m_date = (now - timedelta(days=i * 30)).replace(day=1)
            next_m_date = (m_date + timedelta(days=32)).replace(day=1)
            
            m_rev = sum(
                float(p.amount or 0.0)
                for p in paid_payments
                if _naive(p.payment_date)
                and m_date <= _naive(p.payment_date) < next_m_date
            )
            m_rev += sum(
                item["amount"]
                for item in workflow_revenue
                if item["date"] and m_date <= item["date"] < next_m_date
            )
            
            m_inv_cnt = sum(
                1 for inv in invoices
                if inv.created_at
                and m_date <= _naive(inv.created_at) < next_m_date
            )

            monthly_trend.append({
                "month": m_date.strftime("%b %Y"),
                "month_short": m_date.strftime("%b"),
                "revenue": round(float(m_rev), 2),
                "invoices": m_inv_cnt
            })

        # 6. Payment Modes Breakdown
        method_totals = {}
        for payment in paid_payments:
            method = payment.payment_method or "OTHER"
            bucket = method_totals.setdefault(method, {"count": 0, "amount": 0.0})
            bucket["count"] += 1
            bucket["amount"] += float(payment.amount or 0.0)
        for item in workflow_revenue:
            method = item["method"]
            bucket = method_totals.setdefault(method, {"count": 0, "amount": 0.0})
            bucket["count"] += 1
            bucket["amount"] += item["amount"]

        payment_methods_data = [
            {
                "method": method,
                "label": method.replace("_", " ").title(),
                "count": values["count"],
                "amount": round(float(values["amount"]), 2)
            }
            for method, values in sorted(
                method_totals.items(), key=lambda pair: pair[1]["amount"], reverse=True
            )
        ]

        # 7. Recent Transactions & Invoices
        recent_payments_data = []
        for payment in paid_payments:
            recent_payments_data.append({
                "id": payment.id,
                "payment_number": payment.payment_number,
                "customer_name": (
                    payment.customer.company_name if payment.customer else "Direct Client"
                ),
                "amount": float(payment.amount or 0.0),
                "payment_method": payment.payment_method,
                "payment_type": payment.payment_type,
                "status": payment.status,
                "transaction_reference": payment.transaction_reference,
                "payment_date": (
                    payment.payment_date.isoformat() if payment.payment_date else None
                )
            })

        for item in workflow_revenue:
            recent_payments_data.append({
                "id": f"workflow-{item['source_id']}",
                "payment_number": item["payment_number"],
                "customer_name": item["customer_name"],
                "amount": round(float(item["amount"]), 2),
                "payment_method": item["method"],
                "payment_type": "WORKFLOW",
                "status": "PAID",
                "transaction_reference": item["reference"],
                "payment_date": item["date"].isoformat() if item["date"] else None
            })

        recent_payments_data.sort(
            key=lambda entry: entry["payment_date"] or "", reverse=True
        )
        recent_payments_data = recent_payments_data[:5]

        return {
            "total_revenue": round(float(total_revenue), 2),
            "net_revenue": round(float(net_revenue), 2),
            "current_month_revenue": round(float(current_month_revenue), 2),
            "prev_month_revenue": round(float(prev_month_revenue), 2),
            "revenue_growth_pct": round(
                ((current_month_revenue - prev_month_revenue) / prev_month_revenue * 100)
                if prev_month_revenue > 0 else 0.0, 1
            ),
            "pending_payments_count": pending_payments_count,
            "pending_payments_amount": round(float(pending_payments_amount), 2),
            "pending_handoffs_count": len(pending_handoffs),
            "pending_handoffs_amount": round(
                sum(
                    max(
                        0.0,
                        float(handoff.final_amount or 0.0) - float(handoff.paid_amount or 0.0)
                    )
                    for handoff in pending_handoffs
                ),
                2
            ),
            "paid_invoices_count": paid_invoices_count,
            "paid_invoices_amount": round(float(paid_invoices_amount), 2),
            "total_invoices_count": total_invoices_count,
            "overdue_payments_count": overdue_payments_count,
            "overdue_payments_amount": round(float(overdue_payments_amount), 2),
            "total_refunds_count": total_refunds_count,
            "total_refunds_amount": round(float(total_refunds_amount), 2),
            "pending_refunds_count": pending_refunds_count,
            "active_subscriptions_count": active_subs_count,
            "upcoming_renewals_count": upcoming_renewals_30_days,
            "expired_subscriptions_count": expired_subs_count,
            "monthly_trend": monthly_trend,
            "payment_methods": payment_methods_data,
            "recent_payments": recent_payments_data
        }

    # =========================================================================
    # INVOICE MANAGEMENT
    # =========================================================================
    @staticmethod
    def list_invoices(
        db: Session,
        status_filter: Optional[str] = "all",
        search: Optional[str] = None,
        limit: int = 50,
        page: int = 1
    ) -> Dict[str, Any]:
        """List invoices with server-side filters, search and pagination."""
        q = _exclude_bd_quotations(db.query(Quotation)).filter(
            Quotation.doc_type == "invoice"
        )

        now = datetime.utcnow()
        if status_filter == "paid":
            q = q.filter(Quotation.payment_status == "paid")
        elif status_filter == "unpaid":
            q = q.filter(Quotation.payment_status.in_(["unpaid", "draft"]))
        elif status_filter == "partial":
            q = q.filter(Quotation.payment_status == "partial")
        elif status_filter == "overdue":
            q = q.filter(
                Quotation.payment_status != "paid",
                or_(
                    Quotation.due_date < now,
                    and_(Quotation.due_date.is_(None), Quotation.created_at < (now - timedelta(days=15)))
                )
            )

        if search and search.strip():
            term = f"%{search.strip()}%"
            q = q.filter(
                or_(
                    Quotation.doc_number.ilike(term),
                    Quotation.customer_name.ilike(term),
                    Quotation.company_name.ilike(term),
                    Quotation.phone.ilike(term),
                    Quotation.email.ilike(term)
                )
            )

        total = q.count()
        records = q.order_by(desc(Quotation.issue_date), desc(Quotation.id)).offset((page - 1) * limit).limit(limit).all()

        items = []
        for doc in records:
            # Check overdue
            is_overdue = False
            effective_due = doc.due_date or (doc.issue_date + timedelta(days=15) if doc.issue_date else None)
            if doc.payment_status != "paid" and effective_due and effective_due < now:
                is_overdue = True

            items.append({
                "id": doc.id,
                "invoice_number": doc.doc_number,
                "customer_id": doc.customer_id,
                "customer_name": doc.customer_name,
                "company_name": doc.company_name,
                "phone": doc.phone,
                "email": doc.email,
                "subtotal": float(doc.subtotal or 0.0),
                "cgst": float(doc.cgst or 0.0),
                "sgst": float(doc.sgst or 0.0),
                "igst": float(doc.igst or 0.0),
                "tax_total": float(doc.tax_total or 0.0),
                "grand_total": float(doc.grand_total or 0.0),
                "amount_paid": float(doc.amount_paid or 0.0),
                "pending_amount": max(0.0, float(doc.grand_total or 0.0) - float(doc.amount_paid or 0.0)),
                "tax_mode": doc.tax_mode or "intra",
                "status": invoice_document_status(doc),
                "payment_status": doc.payment_status,
                "is_overdue": is_overdue,
                "issue_date": doc.issue_date.isoformat() if doc.issue_date else None,
                "due_date": effective_due.isoformat() if effective_due else None,
                "created_at": doc.created_at.isoformat() if doc.created_at else None
            })

        return {
            "items": items,
            "total": total,
            "page": page,
            "limit": limit
        }

    @staticmethod
    def get_invoice_detail(db: Session, invoice_id: int) -> Optional[Dict[str, Any]]:
        """Retrieve full details of an invoice including line items and payment logs."""
        inv = _exclude_bd_quotations(db.query(Quotation)).filter(
            Quotation.id == invoice_id,
            Quotation.doc_type == "invoice"
        ).first()
        if not inv:
            return None

        payments = (
            db.query(Payment)
            .filter(
                or_(
                    Payment.invoice_id == inv.id,
                    Payment.proforma_id == inv.id,
                )
            )
            .order_by(desc(Payment.payment_date))
            .all()
        )
        payment_list = [
            {
                "id": p.id,
                "payment_number": p.payment_number,
                "amount": float(p.amount),
                "payment_method": p.payment_method,
                "payment_type": p.payment_type,
                "status": p.status,
                "transaction_reference": p.transaction_reference,
                "bank_name": p.bank_name,
                "payment_date": p.payment_date.isoformat() if p.payment_date else None,
                "notes": p.notes
            }
            for p in payments
        ]

        now = datetime.utcnow()
        effective_due = inv.due_date or (inv.issue_date + timedelta(days=15) if inv.issue_date else None)

        return {
            "id": inv.id,
            "invoice_number": inv.doc_number,
            "customer_id": inv.customer_id,
            "customer_name": inv.customer_name,
            "company_name": inv.company_name,
            "phone": inv.phone,
            "email": inv.email,
            "address": inv.address,
            "state": inv.state,
            "state_code": inv.state_code,
            "gstin": inv.gstin,
            "tax_mode": inv.tax_mode,
            "subtotal": float(inv.subtotal or 0.0),
            "cgst": float(inv.cgst or 0.0),
            "sgst": float(inv.sgst or 0.0),
            "igst": float(inv.igst or 0.0),
            "tax_total": float(inv.tax_total or 0.0),
            "round_off": float(inv.round_off or 0.0),
            "grand_total": float(inv.grand_total or 0.0),
            "amount_paid": float(inv.amount_paid or 0.0),
            "pending_amount": max(0.0, float(inv.grand_total or 0.0) - float(inv.amount_paid or 0.0)),
            "payment_status": inv.payment_status,
            "status": invoice_document_status(inv),
            "is_overdue": inv.payment_status != "paid" and effective_due and effective_due < now,
            "line_items": inv.line_items or [],
            "terms_and_conditions": inv.terms_and_conditions,
            "notes": inv.notes,
            "prepared_by": inv.prepared_by,
            "issue_date": inv.issue_date.isoformat() if inv.issue_date else None,
            "due_date": effective_due.isoformat() if effective_due else None,
            "payments": payment_list
        }

    @staticmethod
    def next_invoice_number(db: Session) -> str:
        """Return the next ``CHN/INV/YY/NNNN`` number for the current year.

        Numbering is derived from existing invoice document numbers, never from
        row ids: quotation/proforma rows used to push the first invoice to
        0002. Any collision is skipped so the statutory series stays
        continuous.
        """
        year_suffix = datetime.utcnow().strftime("%y")
        invoice_prefix = f"CHN/INV/{year_suffix}/"
        existing_numbers = [
            number
            for (number,) in db.query(Quotation.doc_number)
            .filter(
                Quotation.doc_type == "invoice",
                Quotation.doc_number.like(f"{invoice_prefix}%"),
            )
            .all()
            if number
        ]
        max_seq = 0
        for number in existing_numbers:
            tail = str(number).rsplit("/", 1)[-1]
            if tail.isdigit():
                max_seq = max(max_seq, int(tail))
        seq = max_seq + 1
        invoice_number = f"{invoice_prefix}{seq:04d}"
        while (
            db.query(Quotation.id)
            .filter(Quotation.doc_number == invoice_number)
            .first()
        ):
            seq += 1
            invoice_number = f"{invoice_prefix}{seq:04d}"
        return invoice_number

    @staticmethod
    def generate_invoice(
        db: Session,
        data: Dict[str, Any],
        creator_user: Optional[User] = None
    ) -> Quotation:
        """
        Generates and saves a statutory Tax Invoice in the CRM database.
        Calculates CGST, SGST, IGST, subtotal, and round off.
        """
        invoice_number = data.get("invoice_number")
        if not invoice_number:
            invoice_number = FinanceService.next_invoice_number(db)

        # Subtotal calculation from line items
        line_items = data.get("line_items") or []
        subtotal = 0.0
        for item in line_items:
            qty = float(item.get("qty") or 1.0)
            rate = float(item.get("rate") or 0.0)
            amt = float(item.get("amount") or (qty * rate))
            item["amount"] = amt
            subtotal += amt

        # Tax calculations
        state_code = str(data.get("state_code") or "33").strip()
        tax_mode = "intra" if state_code == "33" else "inter"
        
        if tax_mode == "intra":
            cgst = round(subtotal * 0.09, 2)
            sgst = round(subtotal * 0.09, 2)
            igst = 0.0
        else:
            cgst = 0.0
            sgst = 0.0
            igst = round(subtotal * 0.18, 2)
        
        tax_total = cgst + sgst + igst
        exact_grand = subtotal + tax_total
        grand_total = round(exact_grand)
        round_off = round(grand_total - exact_grand, 2)

        # Issue date & Due date
        issue_date = datetime.utcnow()
        if data.get("issue_date"):
            try:
                issue_date = datetime.fromisoformat(str(data["issue_date"]).replace("Z", ""))
            except Exception:
                pass
        
        due_date = issue_date + timedelta(days=15)
        if data.get("due_date"):
            try:
                due_date = datetime.fromisoformat(str(data["due_date"]).replace("Z", ""))
            except Exception:
                pass

        prepared_by = (
            getattr(creator_user, "name", None) or
            getattr(creator_user, "username", None) or
            "Finance Department"
        )

        customer_id = data.get("customer_id")
        cust = db.query(Customer).filter(Customer.id == customer_id).first() if customer_id else None

        doc = Quotation(
            doc_type="invoice",
            doc_number=invoice_number,
            status="issued",
            payment_status=data.get("payment_status", "unpaid"),
            customer_id=customer_id,
            lead_id=data.get("lead_id") or (cust.converted_from_lead if cust else None),
            customer_name=data.get("customer_name") or (cust.contact_name if cust else "Valued Client"),
            company_name=data.get("company_name") or (cust.company_name if cust else ""),
            phone=data.get("phone") or (cust.phone if cust else ""),
            email=data.get("email") or (cust.email if cust else ""),
            address=data.get("address") or (cust.location if cust else "Chennai, Tamil Nadu"),
            state=data.get("state", "Tamil Nadu"),
            state_code=state_code,
            gstin=data.get("gstin", ""),
            tax_mode=tax_mode,
            subtotal=round(subtotal, 2),
            cgst=cgst,
            sgst=sgst,
            igst=igst,
            tax_total=round(tax_total, 2),
            round_off=round_off,
            grand_total=grand_total,
            amount_paid=float(data.get("amount_paid") or 0.0),
            line_items=line_items,
            terms_and_conditions=data.get("terms_and_conditions") or (
                "1. Payment due within 15 days of invoice date.\n"
                "2. Goods/Services supplied as per signed proposal.\n"
                "3. Subject to Chennai jurisdiction."
            ),
            notes=data.get("notes", ""),
            prepared_by=prepared_by,
            issue_date=issue_date,
            due_date=due_date,
            created_by_user_id=creator_user.id if creator_user else None,
            created_at=datetime.utcnow()
        )
        db.add(doc)
        db.commit()
        db.refresh(doc)

        # If payment is marked as paid on invoice creation, record Payment automatically
        if doc.amount_paid > 0:
            pay_num = f"PAY-2026-{doc.id:04d}"
            pay = Payment(
                payment_number=pay_num,
                customer_id=doc.customer_id,
                invoice_id=doc.id,
                lead_id=doc.lead_id,
                amount=doc.amount_paid,
                currency="INR",
                payment_method=data.get("payment_method", "BANK_TRANSFER"),
                payment_type="MANUAL",
                status="PAID" if doc.amount_paid >= doc.grand_total else "PARTIAL",
                transaction_reference=data.get("transaction_reference") or f"INIT-PAY-{doc.id}",
                bank_name=data.get("bank_name", "Axis Bank"),
                payment_date=issue_date,
                notes=f"Payment recorded at invoice creation for {doc.doc_number}",
                recorded_by_id=creator_user.id if creator_user else None,
                created_at=datetime.utcnow()
            )
            db.add(pay)
            db.commit()

        return doc

    @staticmethod
    def render_invoice_pdf(db: Session, invoice_id: int) -> bytes:
        """Renders statutory Tax Invoice PDF matching CHN standard layout."""
        inv = _exclude_bd_quotations(db.query(Quotation)).filter(
            Quotation.id == invoice_id,
            Quotation.doc_type == "invoice"
        ).first()
        if not inv:
            raise ValueError("Invoice not found")

        # Map to tax invoice builder format
        doc_data = {
            "doc_number": inv.doc_number,
            "issue_date": inv.issue_date,
            "due_date": inv.due_date,
            "customer_name": inv.customer_name,
            "company_name": inv.company_name,
            "phone": inv.phone,
            "email": inv.email,
            "address": inv.address,
            "state": inv.state or "Tamil Nadu",
            "state_code": inv.state_code or "33",
            "gstin": inv.gstin or "",
            "line_items": inv.line_items or [],
            "subtotal": inv.subtotal,
            "cgst": inv.cgst,
            "sgst": inv.sgst,
            "igst": inv.igst,
            "tax_total": inv.tax_total,
            "round_off": inv.round_off,
            "grand_total": inv.grand_total,
            "amount_paid": inv.amount_paid,
            "payment_status": inv.payment_status,
            "tax_mode": inv.tax_mode,
            "terms_and_conditions": inv.terms_and_conditions
        }
        return build_tax_invoice_model_pdf(doc_data)

    # =========================================================================
    # PAYMENT MANAGEMENT
    # =========================================================================
    @staticmethod
    def list_payments(
        db: Session,
        status_filter: Optional[str] = None,
        payment_type: Optional[str] = None,
        payment_method: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 50,
        page: int = 1
    ) -> Dict[str, Any]:
        """List Finance receipts, including legacy workflow confirmations.

        The Payment ledger is the primary source. Historic handoffs/invoices
        confirmed before ledger writes existed are merged in (and marked as
        ``WORKFLOW``) so the page can never show an empty ledger while the
        dashboard shows collected revenue.
        """
        entries = _all_payment_entries(db)

        def _status_key(value) -> str:
            key = str(value or "").strip().upper().replace("-", "_")
            if key in {"PARTIAL", "PARTIALLY_PAID", "PART_PAYMENT"}:
                return "PARTIALLY_PAID"
            if key in {"CONFIRMED", "RECEIVED", "SUCCESS", "SETTLED"}:
                return "PAID"
            return key

        requested_status = _status_key(status_filter) if status_filter else "ALL"
        requested_type = str(payment_type or "").strip().upper()
        requested_method = str(payment_method or "").strip().upper()
        needle = str(search or "").strip().lower()

        filtered = []
        for entry in entries:
            if requested_status not in ("", "ALL"):
                if _status_key(entry.get("status")) != requested_status:
                    continue
            if requested_type not in ("", "ALL"):
                if str(entry.get("payment_type") or "").upper() != requested_type:
                    continue
            if requested_method not in ("", "ALL"):
                if (
                    str(entry.get("payment_method") or "").upper()
                    != requested_method
                ):
                    continue
            if needle:
                haystack = " ".join(
                    str(entry.get(key) or "")
                    for key in (
                        "payment_number",
                        "customer_name",
                        "invoice_number",
                        "transaction_reference",
                        "bank_name",
                        "razorpay_payment_id",
                    )
                ).lower()
                if needle not in haystack:
                    continue
            filtered.append(entry)

        filtered.sort(
            key=lambda entry: (
                entry.get("payment_date")
                or entry.get("created_at")
                or datetime.min
            ),
            reverse=True,
        )
        total = len(filtered)
        start = max(0, (page - 1) * limit)
        records = filtered[start:start + limit]

        items = []
        for entry in records:
            payment_date = entry.get("payment_date")
            created_at = entry.get("created_at")
            items.append({
                "id": entry["id"],
                "payment_number": entry["payment_number"],
                "customer_id": entry.get("customer_id"),
                "customer_name": entry.get("customer_name"),
                "invoice_id": entry.get("invoice_id"),
                "invoice_number": entry.get("invoice_number"),
                "finance_handoff_id": entry.get("finance_handoff_id"),
                "lead_id": entry.get("lead_id"),
                "amount": float(entry.get("amount") or 0.0),
                "currency": entry.get("currency") or "INR",
                "payment_method": entry.get("payment_method") or "OTHER",
                "payment_type": entry.get("payment_type") or "WORKFLOW",
                "status": entry.get("status") or "PAID",
                "transaction_reference": entry.get("transaction_reference"),
                "bank_name": entry.get("bank_name"),
                "razorpay_order_id": entry.get("razorpay_order_id"),
                "razorpay_payment_id": entry.get("razorpay_payment_id"),
                "payment_date": (
                    payment_date.isoformat() if payment_date else None
                ),
                "notes": entry.get("notes"),
                "created_at": created_at.isoformat() if created_at else None,
                "source": entry.get("source"),
            })

        return {
            "items": items,
            "total": total,
            "page": page,
            "limit": limit
        }

    @staticmethod
    def record_manual_payment(
        db: Session,
        data: Dict[str, Any],
        user: Optional[User] = None
    ) -> Payment:
        """
        Record a manual payment (Bank Transfer / NEFT / UPI / Cheque / Cash).
        Automatically updates linked invoice status and handoff status.
        """
        amount = float(data.get("amount") or 0.0)
        if amount <= 0:
            raise ValueError("Payment amount must be greater than zero.")

        _require_scoped_row(db, Customer, data.get("customer_id"), "Customer")
        _require_scoped_row(db, Quotation, data.get("invoice_id"), "Invoice")
        _require_scoped_row(
            db, FinanceHandoff, data.get("finance_handoff_id"), "Finance handoff"
        )
        _require_scoped_row(db, Lead, data.get("lead_id"), "Lead")
        _assert_not_bd_finance_refs(
            db,
            customer_id=data.get("customer_id"),
            invoice_id=data.get("invoice_id"),
            handoff_id=data.get("finance_handoff_id"),
            lead_id=data.get("lead_id"),
        )

        # Payment sequence
        last_pay = db.query(Payment).order_by(desc(Payment.id)).first()
        seq = (last_pay.id + 1) if last_pay else 1
        pay_number = f"PAY-2026-{seq:04d}"

        # Payment date
        pay_date = datetime.utcnow()
        if data.get("payment_date"):
            try:
                pay_date = datetime.fromisoformat(str(data["payment_date"]).replace("Z", ""))
            except Exception:
                pass

        payment = Payment(
            payment_number=pay_number,
            customer_id=data.get("customer_id"),
            invoice_id=data.get("invoice_id"),
            finance_handoff_id=data.get("finance_handoff_id"),
            lead_id=data.get("lead_id"),
            amount=amount,
            currency="INR",
            payment_method=data.get("payment_method", "BANK_TRANSFER"),
            payment_type="MANUAL",
            status=data.get("status", "PAID"),
            transaction_reference=data.get("transaction_reference"),
            bank_name=data.get("bank_name"),
            payment_date=pay_date,
            notes=data.get("notes"),
            recorded_by_id=user.id if user else None,
            created_at=datetime.utcnow()
        )
        db.add(payment)

        # Update linked invoice if provided
        if payment.invoice_id and payment.status == "PAID":
            inv = db.query(Quotation).filter(Quotation.id == payment.invoice_id).first()
            if inv:
                inv.amount_paid = float(inv.amount_paid or 0.0) + amount
                if inv.amount_paid >= inv.grand_total:
                    inv.payment_status = "paid"
                else:
                    inv.payment_status = "partial"

        # Update linked finance handoff if provided
        if payment.finance_handoff_id and payment.status == "PAID":
            fh = db.query(FinanceHandoff).filter(FinanceHandoff.id == payment.finance_handoff_id).first()
            if fh:
                fh.paid_amount = float(fh.paid_amount or 0.0) + amount
                if fh.paid_amount >= fh.final_amount:
                    fh.status = "PAID"
                    fh.payment_status = "PAID"
                else:
                    fh.payment_status = "PARTIALLY_PAID"
                fh.payment_date = pay_date
                fh.payment_mode = payment.payment_method
                fh.bank_reference = payment.transaction_reference
                fh.bank_name = payment.bank_name
                fh.confirmed_by_user_id = user.id if user else None
                fh.confirmed_at = datetime.utcnow()

        db.commit()
        db.refresh(payment)
        return payment

    @staticmethod
    def process_razorpay_payment(
        db: Session,
        data: Dict[str, Any],
        user: Optional[User] = None
    ) -> Payment:
        """
        Record online payment via Razorpay reference verification.
        """
        amount = float(data.get("amount") or 0.0)
        razorpay_payment_id = data.get("razorpay_payment_id")
        if not razorpay_payment_id:
            raise ValueError("Razorpay payment reference ID is required.")

        _require_scoped_row(db, Customer, data.get("customer_id"), "Customer")
        _require_scoped_row(db, Quotation, data.get("invoice_id"), "Invoice")
        _require_scoped_row(
            db, FinanceHandoff, data.get("finance_handoff_id"), "Finance handoff"
        )
        _assert_not_bd_finance_refs(
            db,
            customer_id=data.get("customer_id"),
            invoice_id=data.get("invoice_id"),
            handoff_id=data.get("finance_handoff_id"),
            lead_id=data.get("lead_id"),
        )

        last_pay = db.query(Payment).order_by(desc(Payment.id)).first()
        seq = (last_pay.id + 1) if last_pay else 1
        pay_number = f"PAY-2026-{seq:04d}"

        payment = Payment(
            payment_number=pay_number,
            customer_id=data.get("customer_id"),
            invoice_id=data.get("invoice_id"),
            finance_handoff_id=data.get("finance_handoff_id"),
            lead_id=data.get("lead_id"),
            amount=amount,
            currency="INR",
            payment_method="RAZORPAY",
            payment_type="ONLINE",
            status="PAID",
            transaction_reference=razorpay_payment_id,
            razorpay_order_id=data.get("razorpay_order_id"),
            razorpay_payment_id=razorpay_payment_id,
            razorpay_signature=data.get("razorpay_signature"),
            bank_name="Razorpay PG",
            payment_date=datetime.utcnow(),
            notes=data.get("notes") or f"Online Payment verified via Razorpay ({razorpay_payment_id})",
            recorded_by_id=user.id if user else None,
            created_at=datetime.utcnow()
        )
        db.add(payment)

        # Update linked invoice
        if payment.invoice_id:
            inv = db.query(Quotation).filter(Quotation.id == payment.invoice_id).first()
            if inv:
                inv.amount_paid = float(inv.amount_paid or 0.0) + amount
                if inv.amount_paid >= inv.grand_total:
                    inv.payment_status = "paid"
                else:
                    inv.payment_status = "partial"

        # Update linked handoff
        if payment.finance_handoff_id:
            fh = db.query(FinanceHandoff).filter(FinanceHandoff.id == payment.finance_handoff_id).first()
            if fh:
                fh.status = "PAID"
                fh.payment_status = "PAID"
                fh.paid_amount = amount
                fh.payment_date = datetime.utcnow()
                fh.payment_mode = "Razorpay"
                fh.bank_reference = razorpay_payment_id
                fh.confirmed_by_user_id = user.id if user else None
                fh.confirmed_at = datetime.utcnow()

        db.commit()
        db.refresh(payment)
        return payment

    # =========================================================================
    # CUSTOMER PURCHASE DETAILS
    # =========================================================================
    @staticmethod
    def get_customer_purchases(
        db: Session,
        search: Optional[str] = None,
        limit: int = 50,
        page: int = 1
    ) -> Dict[str, Any]:
        """
        When Sales converts a lead into a customer, Finance sees:
        - Customer name and company
        - Sales employee name
        - Purchased subscription plan (Business / Pro)
        - Add-on products
        - Subscription amount
        - GST and final amount
        - Payment status
        - Purchase date and renewal date
        """
        q = _exclude_bd_customers(db.query(Customer))
        if search and search.strip():
            term = f"%{search.strip()}%"
            q = q.filter(
                or_(
                    Customer.company_name.ilike(term),
                    Customer.contact_name.ilike(term),
                    Customer.phone.ilike(term),
                    Customer.email.ilike(term)
                )
            )

        total = q.count()
        customers = q.order_by(desc(Customer.created_at)).offset((page - 1) * limit).limit(limit).all()

        items = []
        for c in customers:
            # 1. Fetch Subscription
            sub = db.query(CustomerSubscription).filter(
                CustomerSubscription.customer_id == c.id
            ).order_by(desc(CustomerSubscription.id)).first()

            # 2. Fetch Latest Invoice
            inv = _exclude_bd_quotations(db.query(Quotation)).filter(
                Quotation.customer_id == c.id,
                Quotation.doc_type == "invoice"
            ).order_by(desc(Quotation.id)).first()

            # 3. Fetch Sales Rep
            sales_name = "Unassigned"
            if sub and sub.sales_employee:
                sales_name = sub.sales_employee.name
            elif c.lead and c.lead.assigned_employee:
                sales_name = c.lead.assigned_employee.name
            elif inv and inv.creator_employee:
                sales_name = inv.creator_employee.name

            # Financial figures
            plan_name = sub.plan_name if sub else "WAHRMS Business"
            plan_code = sub.plan_code if sub else "business"
            sub_amount = float(sub.subscription_amount) if sub else (float(inv.subtotal) if inv else 35000.0)
            gst_amount = float(sub.tax_amount) if sub else (float(inv.tax_total) if inv else (sub_amount * 0.18))
            final_amount = float(sub.total_amount) if sub else (float(inv.grand_total) if inv else (sub_amount + gst_amount))
            
            # Payment status
            pay_status = "PAID"
            if inv:
                pay_status = (inv.payment_status or "PAID").upper()
            elif sub:
                pay_status = "PAID" if sub.status in ["ACTIVE", "UPCOMING_RENEWAL"] else "PENDING"

            purchase_date = sub.start_date if sub else (c.created_at)
            renewal_date = sub.renewal_date if sub else (purchase_date + timedelta(days=365))
            addons = sub.addons_data if (sub and sub.addons_data) else []

            items.append({
                "customer_id": c.id,
                "customer_name": c.contact_name,
                "company_name": c.company_name,
                "phone": c.phone,
                "email": c.email,
                "location": c.location,
                "sales_employee_name": sales_name,
                "plan_code": plan_code,
                "plan_name": plan_name,
                "licence_count": sub.licence_count if sub else 50,
                "addons": addons,
                "subscription_amount": round(sub_amount, 2),
                "gst_amount": round(gst_amount, 2),
                "final_amount": round(final_amount, 2),
                "payment_status": pay_status,
                "purchase_date": purchase_date.isoformat() if purchase_date else None,
                "renewal_date": renewal_date.isoformat() if renewal_date else None,
                "subscription_status": sub.status if sub else "ACTIVE",
                "invoice_number": inv.doc_number if inv else None
            })

        return {
            "items": items,
            "total": total,
            "page": page,
            "limit": limit
        }

    # =========================================================================
    # SUBSCRIPTION & RENEWAL MANAGEMENT
    # =========================================================================
    @staticmethod
    def next_subscription_number(
        db: Session, start_date: Optional[datetime] = None
    ) -> str:
        """Return the next ``SUB-YYYY-NNNN`` contract number."""
        year = (start_date or datetime.utcnow()).year
        prefix = f"SUB-{year}-"
        existing_numbers = [
            number
            for (number,) in db.query(CustomerSubscription.subscription_number)
            .filter(CustomerSubscription.subscription_number.like(f"{prefix}%"))
            .all()
            if number
        ]
        max_seq = 0
        for number in existing_numbers:
            tail = str(number).rsplit("-", 1)[-1]
            if tail.isdigit():
                max_seq = max(max_seq, int(tail))
        seq = max_seq + 1
        candidate = f"{prefix}{seq:04d}"
        while (
            db.query(CustomerSubscription.id)
            .filter(CustomerSubscription.subscription_number == candidate)
            .first()
        ):
            seq += 1
            candidate = f"{prefix}{seq:04d}"
        return candidate

    @staticmethod
    def ensure_subscription_for_handoff(
        db: Session,
        handoff: FinanceHandoff,
        *,
        performed_by_id: Optional[int] = None,
        commit: bool = False,
    ) -> Optional[CustomerSubscription]:
        """Create the customer's subscription once a deal is fully paid.

        Called from both Finance payment confirmation and the Deal WON flow so
        a converted contract always appears on the Subscriptions page. The
        finance handoff is the idempotency key: retries and a later Won update
        reuse the existing contract instead of creating a second one. Partial
        payments deliberately do not create an active subscription.
        """
        if handoff is None or not handoff.id or not handoff.customer_id:
            return None
        payment_status = normalize_payment_status(handoff.payment_status)
        finance_status = normalize_finance_status(handoff.status)
        if payment_status == PAYMENT_STATUS_PARTIALLY_PAID:
            return None
        if (
            payment_status != PAYMENT_STATUS_PAID
            and finance_status != FINANCE_STATUS_PAID
        ):
            return None

        proforma = None
        if handoff.proforma_id:
            proforma = (
                db.query(Quotation)
                .filter(Quotation.id == handoff.proforma_id)
                .first()
            )
        if proforma is not None and is_upsell_document(proforma):
            return FinanceService._ensure_upsell_subscription(
                db,
                handoff,
                proforma,
                performed_by_id=performed_by_id,
                commit=commit,
            )

        existing = (
            db.query(CustomerSubscription)
            .filter(CustomerSubscription.finance_handoff_id == handoff.id)
            .first()
        )
        if existing is None and handoff.lead_id:
            # Legacy rows were created without the handoff link. Adopt the
            # matching lead/customer contract rather than duplicating it.
            existing = (
                db.query(CustomerSubscription)
                .filter(
                    CustomerSubscription.customer_id == handoff.customer_id,
                    CustomerSubscription.lead_id == handoff.lead_id,
                    CustomerSubscription.finance_handoff_id.is_(None),
                )
                .order_by(CustomerSubscription.id.asc())
                .first()
            )
            if existing is not None:
                existing.finance_handoff_id = handoff.id
        if existing is not None:
            return existing

        total_amount = float(handoff.paid_amount or 0.0)
        if total_amount <= 0:
            total_amount = float(handoff.final_amount or 0.0)
        if total_amount <= 0:
            return None
        # Handoff amounts already include GST. Split them for the contract
        # summary without inventing extra money.
        subscription_amount = round(total_amount / 1.18, 2)
        tax_amount = round(total_amount - subscription_amount, 2)

        start_date = _naive_datetime(
            handoff.payment_date
            or handoff.confirmed_at
            or handoff.created_at
            or datetime.utcnow()
        )
        bundle_code = str(handoff.selected_bundle or "").strip() or None
        category = str(handoff.product_category or "").strip().upper() or "WAHRMS"
        plan_code = "business"
        plan_name = "WAHRMS Business"
        if category == "BIOMETRIC":
            plan_code = "biometric"
            plan_name = "WAHRMS Biometric"
        elif category == "COMBINED":
            plan_name = "WAHRMS + Biometric"
        elif bundle_code:
            plan_name = f"WAHRMS {bundle_code.replace('_', ' ').title()}"

        subscription = CustomerSubscription(
            subscription_number=FinanceService.next_subscription_number(
                db, start_date
            ),
            customer_id=handoff.customer_id,
            lead_id=handoff.lead_id,
            finance_handoff_id=handoff.id,
            plan_code=plan_code,
            plan_name=plan_name,
            bundle_code=bundle_code,
            product_category=category,
            billing_cycle="yearly",
            licence_count=int(handoff.licence_count or 1),
            subscription_amount=subscription_amount,
            tax_amount=tax_amount,
            total_amount=total_amount,
            status="ACTIVE",
            start_date=start_date,
            renewal_date=start_date + timedelta(days=365),
            addons_data=handoff.addons_summary or [],
            sales_employee_id=handoff.sales_employee_id,
            notes=(
                f"Created from Finance handoff #{handoff.id}"
                + (
                    f" / invoice {handoff.invoice_number}"
                    if handoff.invoice_number
                    else ""
                )
            ),
            created_at=start_date,
        )
        db.add(subscription)
        db.flush()
        subscription._crm_created = True
        db.add(
            SubscriptionHistory(
                subscription_id=subscription.id,
                customer_id=handoff.customer_id,
                action_type="CREATE",
                new_plan=plan_name,
                new_amount=total_amount,
                details={
                    "source": "FINANCE_HANDOFF",
                    "finance_handoff_id": handoff.id,
                    "invoice_number": handoff.invoice_number,
                },
                performed_by_id=performed_by_id,
                created_at=start_date,
            )
        )
        if commit:
            db.commit()
            db.refresh(subscription)
        return subscription

    @staticmethod
    def _ensure_upsell_subscription(
        db: Session,
        handoff: FinanceHandoff,
        proforma: Quotation,
        *,
        performed_by_id: Optional[int] = None,
        commit: bool = False,
    ) -> Optional[CustomerSubscription]:
        """Increment (or create) the active contract for an Additional Purchase.

        Idempotent per Finance handoff: the SubscriptionHistory details record
        the upsell handoff/proforma so retries, webhook replays and the
        Subscription page backfill never add the same licences twice.
        """
        added = upsell_added_licences(proforma)
        if added <= 0:
            added = int(handoff.licence_count or 0)
        if added <= 0:
            return None

        now = _naive_datetime(
            handoff.payment_date
            or handoff.confirmed_at
            or datetime.utcnow()
        )

        direct = (
            db.query(CustomerSubscription)
            .filter(CustomerSubscription.finance_handoff_id == handoff.id)
            .first()
        )
        if direct is not None:
            return direct

        # Idempotency marker across all contracts for this customer.
        histories = (
            db.query(SubscriptionHistory)
            .filter(SubscriptionHistory.customer_id == handoff.customer_id)
            .all()
        )
        for history in histories:
            details = history.details if isinstance(history.details, dict) else {}
            if details.get("source") != "UPSELL_ADDITIONAL_PURCHASE":
                continue
            if (
                details.get("upsell_finance_handoff_id") == handoff.id
                or details.get("finance_handoff_id") == handoff.id
            ):
                linked = (
                    db.query(CustomerSubscription)
                    .filter(CustomerSubscription.id == history.subscription_id)
                    .first()
                )
                if linked is not None:
                    return linked

        subscription = (
            db.query(CustomerSubscription)
            .filter(
                CustomerSubscription.customer_id == handoff.customer_id,
                CustomerSubscription.status.in_(["ACTIVE", "UPCOMING_RENEWAL"]),
            )
            .order_by(CustomerSubscription.id.asc())
            .first()
        )

        total_amount = float(handoff.paid_amount or 0.0)
        if total_amount <= 0:
            total_amount = float(handoff.final_amount or 0.0)
        if total_amount <= 0:
            total_amount = float(proforma.grand_total or 0.0)
        total_amount = round(total_amount, 2)
        subscription_amount = round(total_amount / 1.18, 2)
        tax_amount = round(total_amount - subscription_amount, 2)

        if subscription is None:
            bundle_code = str(
                proforma.selected_bundle or handoff.selected_bundle or ""
            ).strip() or None
            category = str(
                proforma.product_category
                or handoff.product_category
                or ""
            ).strip().upper() or "WAHRMS"
            plan_code = "business"
            plan_name = "WAHRMS Business"
            if category == "BIOMETRIC":
                plan_code = "biometric"
                plan_name = "WAHRMS Biometric"
            elif category == "COMBINED":
                plan_name = "WAHRMS + Biometric"
            elif bundle_code:
                plan_name = f"WAHRMS {bundle_code.replace('_', ' ').title()}"

            subscription = CustomerSubscription(
                subscription_number=FinanceService.next_subscription_number(
                    db, now
                ),
                customer_id=handoff.customer_id,
                lead_id=handoff.lead_id,
                finance_handoff_id=handoff.id,
                plan_code=plan_code,
                plan_name=plan_name,
                bundle_code=bundle_code,
                product_category=category,
                billing_cycle="yearly",
                licence_count=added,
                subscription_amount=subscription_amount,
                tax_amount=tax_amount,
                total_amount=total_amount,
                status="ACTIVE",
                start_date=now,
                renewal_date=now + timedelta(days=365),
                addons_data=handoff.addons_summary or [],
                sales_employee_id=handoff.sales_employee_id,
                notes=(
                    f"Created from Additional Purchase Finance handoff "
                    f"#{handoff.id} (Proforma #{proforma.doc_number})"
                ),
                created_at=now,
            )
            db.add(subscription)
            db.flush()
            subscription._crm_created = True
            db.add(
                SubscriptionHistory(
                    subscription_id=subscription.id,
                    customer_id=handoff.customer_id,
                    action_type="CREATE",
                    new_plan=plan_name,
                    new_amount=total_amount,
                    details={
                        "source": "UPSELL_ADDITIONAL_PURCHASE",
                        "finance_handoff_id": handoff.id,
                        "upsell_finance_handoff_id": handoff.id,
                        "proforma_id": proforma.id,
                        "proforma_number": proforma.doc_number,
                        "parent_quotation_id": getattr(
                            proforma, "parent_quotation_id", None
                        ),
                        "added_licences": added,
                        "licence_count": added,
                    },
                    performed_by_id=performed_by_id,
                    created_at=now,
                )
            )
            if commit:
                db.commit()
                db.refresh(subscription)
            return subscription

        old_licences = int(subscription.licence_count or 0)
        new_licences = old_licences + added
        old_total = float(subscription.total_amount or 0.0)
        new_total = round(old_total + total_amount, 2)
        subscription.licence_count = new_licences
        subscription.subscription_amount = round(
            float(subscription.subscription_amount or 0.0) + subscription_amount,
            2,
        )
        subscription.tax_amount = round(
            float(subscription.tax_amount or 0.0) + tax_amount, 2
        )
        subscription.total_amount = new_total
        subscription.updated_at = now
        db.add(
            SubscriptionHistory(
                subscription_id=subscription.id,
                customer_id=subscription.customer_id,
                action_type="UPGRADE",
                old_plan=subscription.plan_name,
                new_plan=subscription.plan_name,
                old_amount=old_total,
                new_amount=new_total,
                details={
                    "source": "UPSELL_ADDITIONAL_PURCHASE",
                    "reason": (
                        f"Additional purchase: +{added} employee licences "
                        f"(Proforma #{proforma.doc_number})"
                    ),
                    "finance_handoff_id": handoff.id,
                    "upsell_finance_handoff_id": handoff.id,
                    "proforma_id": proforma.id,
                    "proforma_number": proforma.doc_number,
                    "parent_quotation_id": getattr(
                        proforma, "parent_quotation_id", None
                    ),
                    "added_licences": added,
                    "old_licence_count": old_licences,
                    "new_licence_count": new_licences,
                    "licence_count": new_licences,
                },
                performed_by_id=performed_by_id,
                created_at=now,
            )
        )
        if commit:
            db.commit()
            db.refresh(subscription)
        return subscription

    @staticmethod
    def backfill_subscriptions_from_paid_handoffs(db: Session) -> int:
        """Idempotently create contracts for paid handoffs that predate them.

        This is the read-time reconciliation used by the Subscriptions page so
        a deployment never shows an empty contract list while Finance already
        has verified payments. Each handoff is attempted in a savepoint; one
        malformed historical row cannot block the rest of the page.
        """
        created = 0
        handoffs = _exclude_bd_handoffs(db.query(FinanceHandoff)).all()
        for handoff in handoffs:
            try:
                with db.begin_nested():
                    subscription = FinanceService.ensure_subscription_for_handoff(
                        db, handoff, commit=False
                    )
                    if subscription is not None and getattr(
                        subscription, "_crm_created", False
                    ):
                        created += 1
            except Exception:  # pragma: no cover - defensive for legacy data
                logger.exception(
                    "Could not create subscription for Finance handoff %s",
                    handoff.id,
                )
        if created:
            db.commit()
        return created

    @staticmethod
    def list_subscriptions(
        db: Session,
        status_filter: Optional[str] = "all",
        search: Optional[str] = None,
        limit: int = 50,
        page: int = 1
    ) -> Dict[str, Any]:
        """List subscriptions with status and renewal filters."""
        try:
            FinanceService.backfill_subscriptions_from_paid_handoffs(db)
        except Exception:  # pragma: no cover - never block the listing page
            logger.exception("Subscription backfill failed")
            db.rollback()
        q = _exclude_bd_subscriptions(db.query(CustomerSubscription))
        now = datetime.utcnow()

        if status_filter == "ACTIVE":
            q = q.filter(CustomerSubscription.status == "ACTIVE")
        elif status_filter == "UPCOMING_RENEWAL":
            q = q.filter(
                CustomerSubscription.status.in_(["ACTIVE", "UPCOMING_RENEWAL"]),
                CustomerSubscription.renewal_date >= now,
                CustomerSubscription.renewal_date <= (now + timedelta(days=30))
            )
        elif status_filter == "EXPIRED":
            q = q.filter(
                or_(
                    CustomerSubscription.status == "EXPIRED",
                    and_(CustomerSubscription.renewal_date < now, CustomerSubscription.status != "CANCELLED")
                )
            )

        if search and search.strip():
            term = f"%{search.strip()}%"
            q = q.join(Customer, CustomerSubscription.customer_id == Customer.id).filter(
                or_(
                    CustomerSubscription.subscription_number.ilike(term),
                    CustomerSubscription.plan_name.ilike(term),
                    Customer.company_name.ilike(term),
                    Customer.contact_name.ilike(term)
                )
            )

        total = q.count()
        records = q.order_by(CustomerSubscription.renewal_date).offset((page - 1) * limit).limit(limit).all()

        items = []
        for s in records:
            cust = s.customer
            days_to_renew = (s.renewal_date - now).days if s.renewal_date else 0
            
            items.append({
                "id": s.id,
                "subscription_number": s.subscription_number,
                "customer_id": s.customer_id,
                "customer_name": cust.contact_name if cust else "Valued Client",
                "company_name": cust.company_name if cust else "",
                "phone": cust.phone if cust else "",
                "plan_code": s.plan_code,
                "plan_name": s.plan_name,
                "bundle_code": s.bundle_code,
                "licence_count": s.licence_count,
                "billing_cycle": s.billing_cycle,
                "subscription_amount": float(s.subscription_amount),
                "tax_amount": float(s.tax_amount),
                "total_amount": float(s.total_amount),
                "status": s.status,
                "start_date": s.start_date.isoformat() if s.start_date else None,
                "renewal_date": s.renewal_date.isoformat() if s.renewal_date else None,
                "days_to_renew": days_to_renew,
                "is_urgent_renewal": 0 <= days_to_renew <= 15,
                "addons": s.addons_data or []
            })

        return {
            "items": items,
            "total": total,
            "page": page,
            "limit": limit
        }

    @staticmethod
    def change_subscription_plan(
        db: Session,
        subscription_id: int,
        new_plan_code: str,
        new_licence_count: int,
        user: Optional[User] = None
    ) -> CustomerSubscription:
        """Upgrade or downgrade subscription plan."""
        sub = db.query(CustomerSubscription).filter(CustomerSubscription.id == subscription_id).first()
        if not sub:
            raise ValueError("Subscription not found")
        _assert_not_bd_finance_refs(
            db, customer_id=sub.customer_id, lead_id=sub.lead_id
        )

        old_plan = sub.plan_name
        old_amt = sub.total_amount

        # Calculate new price
        is_pro = new_plan_code.lower() == "pro"
        new_plan_name = "WAHRMS Pro" if is_pro else "WAHRMS Business"
        rate_per_user = 800.0 if is_pro else 700.0
        base_amt = round(new_licence_count * rate_per_user, 2)
        tax_amt = round(base_amt * 0.18, 2)
        total_amt = base_amt + tax_amt

        action = "UPGRADE" if total_amt > old_amt else "DOWNGRADE"

        sub.plan_code = new_plan_code.lower()
        sub.plan_name = new_plan_name
        sub.licence_count = new_licence_count
        sub.subscription_amount = base_amt
        sub.tax_amount = tax_amt
        sub.total_amount = total_amt
        sub.status = action + "D" # UPGRADED / DOWNGRADED -> stays active in practice
        sub.status = "ACTIVE"
        sub.updated_at = datetime.utcnow()

        hist = SubscriptionHistory(
            subscription_id=sub.id,
            customer_id=sub.customer_id,
            action_type=action,
            old_plan=old_plan,
            new_plan=new_plan_name,
            old_amount=old_amt,
            new_amount=total_amt,
            details={
                "licence_count": new_licence_count,
                "reason": f"Plan modified to {new_plan_name} with {new_licence_count} licences"
            },
            performed_by_id=user.id if user else None,
            created_at=datetime.utcnow()
        )
        db.add(hist)
        db.commit()
        db.refresh(sub)
        return sub

    @staticmethod
    def add_addon_to_subscription(
        db: Session,
        subscription_id: int,
        addon_name: str,
        addon_code: str,
        addon_amount: float,
        qty: int = 1,
        user: Optional[User] = None
    ) -> CustomerSubscription:
        """Add add-on product to an existing subscription."""
        sub = db.query(CustomerSubscription).filter(CustomerSubscription.id == subscription_id).first()
        if not sub:
            raise ValueError("Subscription not found")
        _assert_not_bd_finance_refs(
            db, customer_id=sub.customer_id, lead_id=sub.lead_id
        )

        current_addons = list(sub.addons_data or [])
        addon_total = float(addon_amount) * int(qty)
        current_addons.append({
            "name": addon_name,
            "code": addon_code,
            "amount": addon_amount,
            "qty": qty,
            "total": addon_total
        })

        sub.addons_data = current_addons
        sub.subscription_amount = float(sub.subscription_amount or 0.0) + addon_total
        sub.tax_amount = round(sub.subscription_amount * 0.18, 2)
        sub.total_amount = sub.subscription_amount + sub.tax_amount
        sub.updated_at = datetime.utcnow()

        hist = SubscriptionHistory(
            subscription_id=sub.id,
            customer_id=sub.customer_id,
            action_type="ADDON_PURCHASE",
            new_plan=sub.plan_name,
            new_amount=sub.total_amount,
            details={"addon_added": addon_name, "addon_amount": addon_total, "qty": qty},
            performed_by_id=user.id if user else None,
            created_at=datetime.utcnow()
        )
        db.add(hist)
        db.commit()
        db.refresh(sub)
        return sub

    @staticmethod
    def process_renewal(
        db: Session,
        subscription_id: int,
        payment_method: str = "BANK_TRANSFER",
        transaction_reference: Optional[str] = None,
        user: Optional[User] = None
    ) -> CustomerSubscription:
        """
        Processes annual renewal: extends renewal date by 1 year, records payment, and logs renewal history.
        """
        sub = db.query(CustomerSubscription).filter(CustomerSubscription.id == subscription_id).first()
        if not sub:
            raise ValueError("Subscription not found")
        _assert_not_bd_finance_refs(
            db, customer_id=sub.customer_id, lead_id=sub.lead_id
        )

        # Extend renewal date
        old_renewal = sub.renewal_date or datetime.utcnow()
        new_renewal = old_renewal + timedelta(days=365)
        
        sub.renewal_date = new_renewal
        sub.status = "ACTIVE"
        sub.updated_at = datetime.utcnow()

        # Record renewal payment
        last_pay = db.query(Payment).order_by(desc(Payment.id)).first()
        seq = (last_pay.id + 1) if last_pay else 1
        pay_number = f"PAY-2026-{seq:04d}"

        renewal_pay = Payment(
            payment_number=pay_number,
            customer_id=sub.customer_id,
            lead_id=sub.lead_id,
            amount=sub.total_amount,
            currency="INR",
            payment_method=payment_method,
            payment_type="MANUAL",
            status="PAID",
            transaction_reference=transaction_reference or f"REN-UTR-{sub.id:04d}-2026",
            bank_name="Axis Bank",
            payment_date=datetime.utcnow(),
            notes=f"Renewal payment collected for Subscription {sub.subscription_number}",
            recorded_by_id=user.id if user else None,
            created_at=datetime.utcnow()
        )
        db.add(renewal_pay)

        # Log history
        hist = SubscriptionHistory(
            subscription_id=sub.id,
            customer_id=sub.customer_id,
            action_type="RENEWAL",
            old_plan=sub.plan_name,
            new_plan=sub.plan_name,
            new_amount=sub.total_amount,
            details={
                "previous_renewal_date": old_renewal.isoformat(),
                "new_renewal_date": new_renewal.isoformat(),
                "payment_number": pay_number
            },
            performed_by_id=user.id if user else None,
            created_at=datetime.utcnow()
        )
        db.add(hist)
        db.commit()
        db.refresh(sub)
        return sub

    # =========================================================================
    # REFUND MANAGEMENT
    # =========================================================================
    @staticmethod
    def list_refunds(
        db: Session,
        status_filter: Optional[str] = "all",
        search: Optional[str] = None,
        limit: int = 50,
        page: int = 1
    ) -> Dict[str, Any]:
        """List refund requests with status filter."""
        q = _exclude_bd_refunds(db.query(RefundRequest))
        if status_filter and status_filter.upper() != "ALL":
            q = q.filter(RefundRequest.status == status_filter.upper())

        if search and search.strip():
            term = f"%{search.strip()}%"
            q = q.join(Customer, RefundRequest.customer_id == Customer.id).filter(
                or_(
                    RefundRequest.refund_number.ilike(term),
                    RefundRequest.reason.ilike(term),
                    Customer.company_name.ilike(term),
                    Customer.contact_name.ilike(term)
                )
            )

        total = q.count()
        records = q.order_by(desc(RefundRequest.created_at)).offset((page - 1) * limit).limit(limit).all()

        items = []
        for r in records:
            cust = r.customer
            items.append({
                "id": r.id,
                "refund_number": r.refund_number,
                "customer_id": r.customer_id,
                "customer_name": cust.contact_name if cust else "Valued Client",
                "company_name": cust.company_name if cust else "",
                "amount": float(r.amount),
                "reason": r.reason,
                "status": r.status,
                "transaction_reference": r.transaction_reference,
                "rejection_reason": r.rejection_reason,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "approved_at": r.approved_at.isoformat() if r.approved_at else None,
                "processed_at": r.processed_at.isoformat() if r.processed_at else None
            })

        return {
            "items": items,
            "total": total,
            "page": page,
            "limit": limit
        }

    @staticmethod
    def create_refund_request(
        db: Session,
        customer_id: int,
        amount: float,
        reason: str,
        payment_id: Optional[int] = None,
        invoice_id: Optional[int] = None,
        user: Optional[User] = None
    ) -> RefundRequest:
        """Create a new refund request."""
        if amount <= 0:
            raise ValueError("Refund amount must be greater than zero.")

        _require_scoped_row(db, Customer, customer_id, "Customer")
        _require_scoped_row(db, Payment, payment_id, "Payment")
        _require_scoped_row(db, Quotation, invoice_id, "Invoice")
        _assert_not_bd_finance_refs(
            db,
            customer_id=customer_id,
            invoice_id=invoice_id,
            payment_id=payment_id,
        )

        last_ref = db.query(RefundRequest).order_by(desc(RefundRequest.id)).first()
        seq = (last_ref.id + 1) if last_ref else 1
        ref_number = f"REF-2026-{seq:04d}"

        ref = RefundRequest(
            refund_number=ref_number,
            customer_id=customer_id,
            payment_id=payment_id,
            invoice_id=invoice_id,
            amount=amount,
            reason=reason,
            status="REQUESTED",
            requested_by_id=user.id if user else None,
            created_at=datetime.utcnow()
        )
        db.add(ref)
        db.commit()
        db.refresh(ref)
        return ref

    @staticmethod
    def update_refund_status(
        db: Session,
        refund_id: int,
        new_status: str,
        transaction_reference: Optional[str] = None,
        rejection_reason: Optional[str] = None,
        user: Optional[User] = None
    ) -> RefundRequest:
        """
        Workflow transitions: REQUESTED -> UNDER_REVIEW -> APPROVED -> PROCESSED (or REJECTED).
        When PROCESSED, adjusts linked payment so revenue calculations reflect net accurate figures.
        """
        ref = db.query(RefundRequest).filter(RefundRequest.id == refund_id).first()
        if not ref:
            raise ValueError("Refund request not found")
        _assert_not_bd_finance_refs(
            db,
            customer_id=ref.customer_id,
            invoice_id=ref.invoice_id,
            payment_id=ref.payment_id,
        )

        norm_status = new_status.upper()
        ref.status = norm_status
        ref.updated_at = datetime.utcnow()

        if norm_status == "APPROVED":
            ref.approved_by_id = user.id if user else None
            ref.approved_at = datetime.utcnow()
        elif norm_status == "REJECTED":
            ref.rejection_reason = rejection_reason or "Rejected by Finance Authorizer"
        elif norm_status == "PROCESSED":
            ref.processed_at = datetime.utcnow()
            ref.processed_by_id = user.id if user else None
            ref.transaction_reference = transaction_reference or f"REF-BANK-UTR-{ref.id:04d}"

            # Update linked payment status to REFUNDED if payment exists
            if ref.payment_id:
                pay = db.query(Payment).filter(Payment.id == ref.payment_id).first()
                if pay:
                    if ref.amount >= pay.amount:
                        pay.status = "REFUNDED"
                    else:
                        pay.status = "PARTIAL"
                        pay.notes = f"{pay.notes or ''} [Partial refund processed: INR {ref.amount}]"

        db.commit()
        db.refresh(ref)
        return ref

    # =========================================================================
    # FINANCIAL REPORTS & EXPORT
    # =========================================================================
    @staticmethod
    def get_revenue_report(
        db: Session,
        report_type: str = "monthly",
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None
    ) -> Dict[str, Any]:
        """
        Generates daily, monthly, yearly, collection, GST, or refund report.
        """
        now = datetime.utcnow()
        explicit_start = start_date is not None
        explicit_end = end_date is not None
        if not start_date:
            start_date = datetime(now.year, 1, 1)
        if not end_date:
            end_date = now

        # Payments recorded through the Finance workflow may predate the ledger
        # table. Aggregate the same merged receipt set the Payments page and
        # dashboard use, so a report can never show ₹0 while the dashboard
        # shows collected revenue. Ledger statuses other than PAID are ignored.
        paid_entries = [
            entry
            for entry in _all_payment_entries(db)
            if str(entry.get("status") or "").upper() == "PAID"
        ]

        def _entry_date(entry):
            return entry.get("payment_date") or entry.get("created_at")

        def _in_range(entry, start, end):
            value = _entry_date(entry)
            if not value:
                return False
            if start and value < start:
                return False
            if end and value > end:
                return False
            return True

        if report_type == "daily":
            # Last 30 days by default; an explicit range is honoured as well.
            window_start = start_date
            window_end = end_date
            if not explicit_start and not explicit_end:
                window_start = now - timedelta(days=30)
                window_end = now
            grouped = {}
            for entry in paid_entries:
                value = _entry_date(entry)
                if not value:
                    continue
                if window_start and value < window_start:
                    continue
                if window_end and value > window_end:
                    continue
                key = value.strftime("%Y-%m-%d")
                bucket = grouped.setdefault(
                    key, {"date": key, "transaction_count": 0, "revenue": 0.0}
                )
                bucket["transaction_count"] += 1
                bucket["revenue"] += float(entry.get("amount") or 0.0)
            rows = sorted(grouped.values(), key=lambda row: row["date"], reverse=True)
            for row in rows:
                row["revenue"] = round(row["revenue"], 2)
            total_rev = sum(r["revenue"] for r in rows)
            return {"title": "Daily Revenue Report", "rows": rows, "total_revenue": round(total_rev, 2)}

        elif report_type == "monthly":
            grouped = {}
            for entry in paid_entries:
                value = _entry_date(entry)
                if not value:
                    continue
                if start_date and value < start_date:
                    continue
                if end_date and value > end_date:
                    continue
                key = value.strftime("%Y-%m")
                bucket = grouped.setdefault(
                    key, {"month": key, "transaction_count": 0, "revenue": 0.0}
                )
                bucket["transaction_count"] += 1
                bucket["revenue"] += float(entry.get("amount") or 0.0)
            rows = sorted(grouped.values(), key=lambda row: row["month"], reverse=True)
            for row in rows:
                row["revenue"] = round(row["revenue"], 2)
            total_rev = sum(r["revenue"] for r in rows)
            return {"title": "Monthly Revenue Report", "rows": rows, "total_revenue": round(total_rev, 2)}

        elif report_type == "yearly":
            grouped = {}
            for entry in paid_entries:
                value = _entry_date(entry)
                if not value:
                    continue
                key = value.strftime("%Y")
                bucket = grouped.setdefault(
                    key, {"year": key, "transaction_count": 0, "revenue": 0.0}
                )
                bucket["transaction_count"] += 1
                bucket["revenue"] += float(entry.get("amount") or 0.0)
            rows = sorted(grouped.values(), key=lambda row: row["year"], reverse=True)
            for row in rows:
                row["revenue"] = round(row["revenue"], 2)
            total_rev = sum(r["revenue"] for r in rows)
            return {"title": "Yearly Revenue Report", "rows": rows, "total_revenue": round(total_rev, 2)}

        elif report_type == "collections":
            grouped = {}
            for entry in paid_entries:
                if not _in_range(entry, start_date, end_date):
                    continue
                method = entry.get("payment_method") or "OTHER"
                bucket = grouped.setdefault(
                    method, {"method": method, "transaction_count": 0, "revenue": 0.0}
                )
                bucket["transaction_count"] += 1
                bucket["revenue"] += float(entry.get("amount") or 0.0)
            rows = sorted(grouped.values(), key=lambda row: row["revenue"], reverse=True)
            for row in rows:
                row["revenue"] = round(row["revenue"], 2)
            total_rev = sum(r["revenue"] for r in rows)
            return {"title": "Payment Collection Report", "rows": rows, "total_revenue": round(total_rev, 2)}

        elif report_type == "gst":
            # Statutory GST breakdown of issued invoices
            invoices = _exclude_bd_quotations(db.query(Quotation)).filter(
                Quotation.doc_type == "invoice",
                Quotation.status != "cancelled",
                Quotation.issue_date >= start_date,
                Quotation.issue_date <= end_date
            ).order_by(desc(Quotation.issue_date)).all()

            rows = []
            for inv in invoices:
                rows.append({
                    "invoice_number": inv.doc_number,
                    "customer_name": inv.customer_name,
                    "company_name": inv.company_name,
                    "gstin": inv.gstin or "Unregistered",
                    "tax_mode": inv.tax_mode,
                    "subtotal": round(float(inv.subtotal or 0.0), 2),
                    "cgst": round(float(inv.cgst or 0.0), 2),
                    "sgst": round(float(inv.sgst or 0.0), 2),
                    "igst": round(float(inv.igst or 0.0), 2),
                    "tax_total": round(float(inv.tax_total or 0.0), 2),
                    "grand_total": round(float(inv.grand_total or 0.0), 2),
                    "issue_date": inv.issue_date.strftime("%Y-%m-%d") if inv.issue_date else ""
                })

            total_taxable = sum(r["subtotal"] for r in rows)
            total_cgst = sum(r["cgst"] for r in rows)
            total_sgst = sum(r["sgst"] for r in rows)
            total_igst = sum(r["igst"] for r in rows)
            total_tax = sum(r["tax_total"] for r in rows)
            total_amount = sum(r["grand_total"] for r in rows)

            return {
                "title": "Statutory GST Report",
                "rows": rows,
                "total_taxable": round(total_taxable, 2),
                "total_cgst": round(total_cgst, 2),
                "total_sgst": round(total_sgst, 2),
                "total_igst": round(total_igst, 2),
                "total_tax": round(total_tax, 2),
                "total_amount": round(total_amount, 2)
            }

        elif report_type == "refunds":
            refunds = _exclude_bd_refunds(db.query(RefundRequest)).filter(
                RefundRequest.created_at >= start_date,
                RefundRequest.created_at <= end_date
            ).order_by(desc(RefundRequest.created_at)).all()

            rows = []
            for ref in refunds:
                cust = ref.customer
                rows.append({
                    "refund_number": ref.refund_number,
                    "customer_name": cust.contact_name if cust else "",
                    "company_name": cust.company_name if cust else "",
                    "amount": round(float(ref.amount), 2),
                    "reason": ref.reason,
                    "status": ref.status,
                    "transaction_reference": ref.transaction_reference or "N/A",
                    "created_at": ref.created_at.strftime("%Y-%m-%d") if ref.created_at else ""
                })

            total_refund_amount = sum(r["amount"] for r in rows)
            return {"title": "Refund Report", "rows": rows, "total_refund_amount": round(total_refund_amount, 2)}

        # Default fallback
        return {"title": "Financial Report", "rows": []}

    @staticmethod
    def export_report_csv(report_data: Dict[str, Any]) -> str:
        """Converts report data to CSV string for direct download."""
        output = io.StringIO()
        rows = report_data.get("rows") or []
        if not rows:
            return "No data available for export.\n"

        fieldnames = list(rows[0].keys())
        writer = csv.DictWriter(output, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            writer.writerow(r)

        return output.getvalue()
