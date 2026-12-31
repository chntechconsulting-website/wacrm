"""Existing-customer Additional Purchase (Upsell) helpers.

This module centralises the additive upsell logic: employee-licence extraction,
customer purchase-history aggregation, base document resolution and the safe
context payload used by the Sales/Finance "Additional Purchase" flow.

Nothing here mutates historical paid documents. An upsell is always a new
independent Proforma Invoice linked to the same customer.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Set

from sqlalchemy import desc, or_
from sqlalchemy.orm import Session

from models.customer import Customer
from models.employee import Employee
from models.finance import CustomerSubscription, Payment
from models.lead import Lead
from models.quotation import Quotation
from models.workflow import FinanceHandoff
from utils.document_status import invoice_document_status

_ACTIVE_SUBSCRIPTION_STATUSES = ("ACTIVE", "UPCOMING_RENEWAL")
_DESC_ONBOARDING_RE = re.compile(
    r"No\.?\s*Of\s*Onboardings?\s*[:\-]?\s*(\d+)", re.I
)
_DESC_GENERIC_RE = re.compile(
    r"(?:onboardings?|licen[cs]es?|users?|employees?|staff)\s*[:\-]?\s*(\d+)",
    re.I,
)
_DESC_TRAILING_RE = re.compile(
    r"(\d+)\s*(?:users?|employees?|onboardings?|licen[cs]es?)", re.I
)


def _positive_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = int(value)
        return number if number > 0 else None
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    match = re.search(r"-?\d+", text)
    if not match:
        return None
    number = int(match.group(0))
    return number if number > 0 else None


def is_upsell_document(document: Any) -> bool:
    return bool(getattr(document, "is_upsell", False))


def _sales_roster_ids(db: Session) -> Set[int]:
    # Imported lazily to avoid a module-level cycle with hierarchy_service.
    from services.hierarchy_service import get_sales_roster_employee_ids

    return set(get_sales_roster_employee_ids(db))


def is_sales_roster_employee(db: Session, employee_id: Optional[int]) -> bool:
    if not employee_id:
        return False
    return int(employee_id) in _sales_roster_ids(db)


def _resolve_parent_deal_document(
    db: Session, proforma: Optional[Quotation]
) -> Optional[Quotation]:
    parent_id = getattr(proforma, "parent_quotation_id", None)
    if not parent_id:
        return None
    parent = db.query(Quotation).filter(Quotation.id == parent_id).first()
    seen: Set[int] = set()
    while (
        parent is not None
        and is_upsell_document(parent)
        and getattr(parent, "parent_quotation_id", None)
        and parent.id not in seen
    ):
        seen.add(parent.id)
        parent = (
            db.query(Quotation)
            .filter(Quotation.id == parent.parent_quotation_id)
            .first()
        )
    return parent


def find_parent_finance_handoff(
    db: Session, proforma: Optional[Quotation]
) -> Optional[FinanceHandoff]:
    """Return the original purchase's Finance handoff for an upsell document."""
    parent = _resolve_parent_deal_document(db, proforma)
    if parent is None:
        return None
    conditions = [
        FinanceHandoff.proforma_id == parent.id,
        FinanceHandoff.quotation_id == parent.id,
    ]
    if parent.doc_number:
        conditions.append(FinanceHandoff.invoice_number == parent.doc_number)
        conditions.append(FinanceHandoff.quotation_number == parent.doc_number)
    return (
        db.query(FinanceHandoff)
        .filter(
            or_(*conditions),
            FinanceHandoff.status != "CANCELLED",
            FinanceHandoff.status != "REJECTED",
        )
        .order_by(desc(FinanceHandoff.id))
        .first()
    )


def resolve_upsell_sales_employee(
    db: Session,
    proforma: Optional[Quotation],
    *,
    lead: Optional[Lead] = None,
) -> Optional[Employee]:
    """Resolve the Sales owner to credit for an additional purchase.

    Prefer an actively assigned Sales employee on the lead, then inherit from
    the original purchase's Sales handoff. This keeps upsells created for
    converted or unassigned leads (for example by Admin/Finance) attributed to
    the account's Sales owner instead of Admin/Finance or nobody.
    """
    if proforma is None:
        return None
    if lead is None and getattr(proforma, "lead_id", None):
        lead = db.query(Lead).filter(Lead.id == proforma.lead_id).first()
    roster_ids = _sales_roster_ids(db)
    parent = _resolve_parent_deal_document(db, proforma)
    parent_handoff = find_parent_finance_handoff(db, proforma)
    candidate_ids: List[int] = []
    if lead is not None and lead.assigned_to:
        candidate_ids.append(int(lead.assigned_to))
    if parent_handoff is not None and parent_handoff.sales_employee_id:
        candidate_ids.append(int(parent_handoff.sales_employee_id))
    if parent is not None and getattr(parent, "assigned_to", None):
        candidate_ids.append(int(parent.assigned_to))
    for emp_id in candidate_ids:
        if emp_id in roster_ids:
            employee = db.query(Employee).filter(Employee.id == emp_id).first()
            if employee is not None:
                return employee
    return None


def extract_line_item_licences(line_items: Any) -> Optional[int]:
    """Extract employee licence count from line items only.

    Priority:
      1. Explicit line-item onboarding_count/onboardingCount field.
      2. Description text matching ``No. of Onboardings: N`` (and legacy
         licence/user/employee phrases).

    Bundle quantity (for example qty=480 for 40 employees x 12 months) is
    deliberately never used as an employee licence count.
    """
    if not isinstance(line_items, list):
        return None

    explicit_values: List[int] = []
    for item in line_items:
        if not isinstance(item, dict):
            continue
        for key in (
            "onboardingCount",
            "onboarding_count",
            "employeeCount",
            "employee_count",
            "licenceCount",
            "licence_count",
            "licenseCount",
            "license_count",
        ):
            value = _positive_int(item.get(key))
            if value:
                explicit_values.append(value)
                break
    if explicit_values:
        return max(explicit_values)

    for pattern in (_DESC_ONBOARDING_RE, _DESC_GENERIC_RE, _DESC_TRAILING_RE):
        found: List[int] = []
        for item in line_items:
            if not isinstance(item, dict):
                continue
            description = " ".join(
                str(item.get(key) or "")
                for key in ("description", "name", "item_name")
            )
            for match in pattern.finditer(description):
                value = _positive_int(match.group(1))
                if value:
                    found.append(value)
        if found:
            return max(found)
    return None


def _handoff_licence_count(db: Session, document: Quotation) -> Optional[int]:
    conditions = [
        FinanceHandoff.proforma_id == document.id,
        FinanceHandoff.quotation_id == document.id,
    ]
    if getattr(document, "doc_number", None):
        conditions.append(
            FinanceHandoff.invoice_number == document.doc_number
        )
    if getattr(document, "source_quotation_id", None):
        conditions.append(
            FinanceHandoff.proforma_id == document.source_quotation_id
        )
    rows = (
        db.query(FinanceHandoff)
        .filter(or_(*conditions))
        .order_by(desc(FinanceHandoff.id))
        .all()
    )
    for handoff in rows:
        value = _positive_int(handoff.licence_count)
        if value:
            return value
    return None


def _active_subscription_for_customer(
    db: Session, customer_id: Optional[int]
) -> Optional[CustomerSubscription]:
    if not customer_id:
        return None
    return (
        db.query(CustomerSubscription)
        .filter(
            CustomerSubscription.customer_id == customer_id,
            CustomerSubscription.status.in_(_ACTIVE_SUBSCRIPTION_STATUSES),
        )
        .order_by(desc(CustomerSubscription.id))
        .first()
    )


def _customer_id_for_document(db: Session, document: Quotation) -> Optional[int]:
    if getattr(document, "customer_id", None):
        return document.customer_id
    lead_id = getattr(document, "lead_id", None)
    if lead_id:
        customer = (
            db.query(Customer)
            .filter(Customer.converted_from_lead == lead_id)
            .first()
        )
        if customer:
            return customer.id
    return None


def get_document_licence_count(
    db: Session,
    document: Optional[Quotation],
    *,
    customer_id: Optional[int] = None,
) -> int:
    """Resolve the employee licence count for a document.

    Priority follows the product rule: line-item onboarding count, description
    text, Finance handoff licence_count, then the active customer subscription.
    """
    if document is None:
        return 0
    line_count = extract_line_item_licences(getattr(document, "line_items", None))
    if line_count:
        return line_count
    handoff_count = _handoff_licence_count(db, document)
    if handoff_count:
        return handoff_count
    resolved_customer_id = customer_id or _customer_id_for_document(db, document)
    subscription = _active_subscription_for_customer(db, resolved_customer_id)
    if subscription:
        value = _positive_int(subscription.licence_count)
        if value:
            return value
    return 0


def upsell_added_licences(document: Optional[Quotation]) -> int:
    if document is None or not is_upsell_document(document):
        return 0
    explicit = _positive_int(getattr(document, "upsell_added_licences", None))
    if explicit:
        return explicit
    line_count = extract_line_item_licences(getattr(document, "line_items", None))
    return line_count or 0


def document_belongs_to_customer(
    document: Optional[Quotation], customer: Customer
) -> bool:
    if document is None or customer is None:
        return False
    if document.customer_id and document.customer_id == customer.id:
        return True
    if (
        document.customer_id is None
        and customer.converted_from_lead
        and document.lead_id == customer.converted_from_lead
    ):
        return True
    return False


def resolve_linked_lead(
    db: Session,
    customer: Customer,
    *,
    requested_lead_id: Optional[int] = None,
    base_document: Optional[Quotation] = None,
) -> Optional[Lead]:
    """Resolve an existing linked lead; never creates or duplicates a lead."""
    candidates: List[int] = []
    if requested_lead_id:
        candidates.append(int(requested_lead_id))
    if customer and customer.converted_from_lead:
        candidates.append(int(customer.converted_from_lead))
    if base_document and base_document.lead_id:
        candidates.append(int(base_document.lead_id))
    for lead_id in candidates:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if lead:
            return lead

    if customer is not None:
        # Legacy customers may not store converted_from_lead even though their
        # billing history already carries the Sales lead id.
        doc_with_lead = (
            db.query(Quotation)
            .filter(
                Quotation.customer_id == customer.id,
                Quotation.lead_id.isnot(None),
            )
            .order_by(desc(Quotation.created_at), desc(Quotation.id))
            .first()
        )
        if doc_with_lead and doc_with_lead.lead_id:
            lead = (
                db.query(Lead)
                .filter(Lead.id == doc_with_lead.lead_id)
                .first()
            )
            if lead:
                return lead
        if customer.phone:
            lead = (
                db.query(Lead)
                .filter(Lead.phone == customer.phone)
                .order_by(desc(Lead.id))
                .first()
            )
            if lead:
                return lead
    return None


def get_customer_documents(
    db: Session, customer: Customer
) -> List[Quotation]:
    conditions = [Quotation.customer_id == customer.id]
    if customer.converted_from_lead:
        conditions.append(
            (
                Quotation.lead_id == customer.converted_from_lead
            )
            & (
                (Quotation.customer_id.is_(None))
                | (Quotation.customer_id == customer.id)
            )
        )
    return (
        db.query(Quotation)
        .filter(or_(*conditions))
        .order_by(desc(Quotation.created_at), desc(Quotation.id))
        .all()
    )


def _superseded_proforma_ids(
    db: Session, documents: Iterable[Quotation]
) -> Set[int]:
    docs = list(documents)
    proformas = [d for d in docs if d.doc_type == "proforma"]
    proforma_by_id = {p.id: p for p in proformas}
    proforma_by_number = {
        p.doc_number: p for p in proformas if p.doc_number
    }
    superseded: Set[int] = set()

    def mark(source_id=None, source_number=None):
        if source_id and source_id in proforma_by_id:
            superseded.add(source_id)
        if source_number and source_number in proforma_by_number:
            superseded.add(proforma_by_number[source_number].id)

    invoices = [d for d in docs if d.doc_type == "invoice"]
    invoice_numbers = {i.doc_number for i in invoices if i.doc_number}
    for invoice in invoices:
        mark(invoice.source_quotation_id, invoice.source_quotation_number)
    if invoice_numbers:
        handoffs = (
            db.query(FinanceHandoff)
            .filter(FinanceHandoff.invoice_number.in_(invoice_numbers))
            .all()
        )
        for handoff in handoffs:
            mark(handoff.proforma_id, handoff.proforma_number)
            mark(handoff.quotation_id, handoff.quotation_number)
    return superseded


def resolve_base_document(
    db: Session,
    customer: Customer,
    *,
    parent_quotation_id: Optional[int] = None,
    documents: Optional[List[Quotation]] = None,
) -> Optional[Quotation]:
    """Resolve the customer's original purchase document.

    When ``parent_quotation_id`` is supplied it must belong to this customer.
    If the supplied document is itself an upsell, its root parent is returned.
    """
    docs = documents if documents is not None else get_customer_documents(db, customer)
    if parent_quotation_id:
        candidate = (
            db.query(Quotation)
            .filter(Quotation.id == int(parent_quotation_id))
            .first()
        )
        if not candidate or not document_belongs_to_customer(candidate, customer):
            raise ValueError(
                "Selected base document does not belong to this customer."
            )
        seen: Set[int] = set()
        while (
            candidate
            and is_upsell_document(candidate)
            and getattr(candidate, "parent_quotation_id", None)
            and candidate.id not in seen
        ):
            seen.add(candidate.id)
            parent = (
                db.query(Quotation)
                .filter(Quotation.id == candidate.parent_quotation_id)
                .first()
            )
            if not parent or not document_belongs_to_customer(parent, customer):
                break
            candidate = parent
        return candidate

    active_docs = [
        d
        for d in docs
        if (getattr(d, "status", "") or "").lower() != "cancelled"
        and not is_upsell_document(d)
        and d.doc_type in ("invoice", "proforma", "quotation", "po")
    ]
    # Prefer the original paid purchase document in this order: paid invoice,
    # paid proforma, earliest billing document, earliest any document.
    def paid(doc: Quotation) -> bool:
        return (doc.payment_status or "").strip().lower() == "paid" or (
            float(doc.grand_total or 0.0) > 0
            and float(doc.amount_paid or 0.0) >= float(doc.grand_total or 0.0) - 0.01
        )

    def oldest(items):
        return sorted(
            items,
            key=lambda d: (
                d.issue_date or d.created_at or datetime.min,
                d.id or 0,
            ),
        )[0] if items else None

    for predicate in (
        lambda d: d.doc_type == "invoice" and paid(d),
        lambda d: d.doc_type == "proforma" and paid(d),
        lambda d: d.doc_type == "invoice",
        lambda d: d.doc_type == "proforma",
        lambda d: True,
    ):
        found = oldest([d for d in active_docs if predicate(d)])
        if found:
            return found
    return None


def _serialize_payment_row(
    payment: Payment, *, include_notes: bool = True
) -> Dict[str, Any]:
    payload = {
        "id": payment.id,
        "paymentNumber": payment.payment_number,
        "amount": float(payment.amount or 0.0),
        "currency": payment.currency or "INR",
        "method": payment.payment_method,
        "type": payment.payment_type,
        "status": payment.status,
        "transactionReference": payment.transaction_reference,
        "bankName": payment.bank_name if include_notes else None,
        "paymentDate": (
            payment.payment_date.isoformat() if payment.payment_date else None
        ),
        "invoiceId": payment.invoice_id,
        "proformaId": payment.proforma_id,
    }
    if include_notes:
        payload["notes"] = payment.notes
    return payload


def _serialize_document_brief(
    doc: Quotation, *, parent_numbers: Dict[int, str]
) -> Dict[str, Any]:
    total = float(doc.grand_total or 0.0)
    paid = float(doc.amount_paid or 0.0)
    issue = doc.issue_date or doc.created_at
    parent_id = getattr(doc, "parent_quotation_id", None)
    return {
        "id": f"local_{doc.id}",
        "rawId": doc.id,
        "number": doc.doc_number,
        "docType": doc.doc_type,
        "status": invoice_document_status(doc),
        "paymentStatus": doc.payment_status,
        "grandTotal": total,
        "subtotal": float(doc.subtotal or 0.0),
        "taxTotal": float(doc.tax_total or 0.0),
        "amountPaid": paid,
        "balance": max(0.0, total - paid),
        "issueDate": int(issue.timestamp() * 1000) if issue else None,
        "issueDateFormatted": issue.strftime("%d/%m/%Y") if issue else "—",
        "selectedBundle": doc.selected_bundle,
        "productCategory": getattr(doc, "product_category", "wahrms") or "wahrms",
        "customerId": doc.customer_id,
        "leadId": doc.lead_id,
        "sourceQuotationId": doc.source_quotation_id,
        "sourceQuotationNumber": doc.source_quotation_number,
        "isUpsell": is_upsell_document(doc),
        "parentQuotationId": parent_id,
        "parentQuotationNumber": parent_numbers.get(parent_id) if parent_id else None,
        "upsellOriginalLicences": getattr(doc, "upsell_original_licences", None),
        "upsellAddedLicences": getattr(doc, "upsell_added_licences", None),
        "destinationSyncStatus": getattr(doc, "destination_sync_status", "PENDING")
        or "PENDING",
        "externalProformaId": getattr(doc, "external_proforma_id", None),
        "destinationSyncError": getattr(doc, "destination_sync_error", None),
        "pdfUrl": getattr(doc, "pdf_url", None),
    }


def build_customer_upsell_context(
    db: Session,
    customer: Customer,
    *,
    parent_quotation_id: Optional[int] = None,
    include_payment_notes: bool = False,
) -> Dict[str, Any]:
    documents = get_customer_documents(db, customer)
    base_document = None
    base_error = None
    try:
        base_document = resolve_base_document(
            db,
            customer,
            parent_quotation_id=parent_quotation_id,
            documents=documents,
        )
    except ValueError as exc:
        base_error = str(exc)
        if parent_quotation_id:
            raise

    parent_ids = {
        d.parent_quotation_id
        for d in documents
        if getattr(d, "parent_quotation_id", None)
    }
    if base_document:
        parent_ids.add(base_document.id)
    parent_numbers: Dict[int, str] = {}
    if parent_ids:
        parent_numbers = {
            row.id: row.doc_number
            for row in db.query(Quotation)
            .filter(Quotation.id.in_(parent_ids))
            .all()
        }

    active_subscription = _active_subscription_for_customer(db, customer.id)
    active_docs = [
        d
        for d in documents
        if (getattr(d, "status", "") or "").lower() != "cancelled"
    ]
    superseded_ids = _superseded_proforma_ids(db, active_docs)
    billing_pool = [
        d
        for d in active_docs
        if d.doc_type == "invoice"
        or (d.doc_type == "proforma" and d.id not in superseded_ids)
    ]

    # A confirmed upsell Proforma is superseded by its own tax invoice. Count
    # each additional purchase once (never once for the Proforma and again for
    # the generated invoice) while keeping both rows in the transaction history.
    upsell_docs = [
        d
        for d in active_docs
        if is_upsell_document(d)
        and not (d.doc_type == "proforma" and d.id in superseded_ids)
    ]

    def _doc_paid(doc: Quotation) -> bool:
        return (doc.payment_status or "").strip().lower() == "paid" or (
            float(doc.grand_total or 0.0) > 0
            and float(doc.amount_paid or 0.0)
            >= float(doc.grand_total or 0.0) - 0.01
        )

    original_licences = (
        get_document_licence_count(db, base_document, customer_id=customer.id)
        if base_document
        else 0
    )
    if original_licences <= 0 and active_subscription:
        original_licences = int(active_subscription.licence_count or 0)
    additional_licences = sum(upsell_added_licences(d) for d in upsell_docs)
    confirmed_additional = sum(
        upsell_added_licences(d) for d in upsell_docs if _doc_paid(d)
    )
    total_purchased = original_licences + additional_licences
    if active_subscription and active_subscription.status in _ACTIVE_SUBSCRIPTION_STATUSES:
        active_licences = int(active_subscription.licence_count or 0)
    else:
        active_licences = original_licences + confirmed_additional

    total_value = sum(float(d.grand_total or 0.0) for d in billing_pool)
    total_paid = sum(
        (
            float(d.amount_paid or 0.0)
            if float(d.amount_paid or 0.0) > 0
            else (float(d.grand_total or 0.0) if _doc_paid(d) else 0.0)
        )
        for d in billing_pool
    )
    outstanding = sum(
        max(
            0.0,
            float(d.grand_total or 0.0)
            - (
                float(d.amount_paid or 0.0)
                if float(d.amount_paid or 0.0) > 0
                else (float(d.grand_total or 0.0) if _doc_paid(d) else 0.0)
            ),
        )
        for d in billing_pool
    )

    doc_ids = [d.id for d in documents]
    payment_rows: List[Payment] = []
    if doc_ids:
        payment_rows = (
            db.query(Payment)
            .filter(
                or_(
                    Payment.customer_id == customer.id,
                    Payment.invoice_id.in_(doc_ids),
                    Payment.proforma_id.in_(doc_ids),
                )
            )
            .order_by(desc(Payment.payment_date), desc(Payment.id))
            .all()
        )
    # De-duplicate rows joined by both customer and document predicates.
    seen_payment_ids: Set[int] = set()
    unique_payments: List[Payment] = []
    for payment in payment_rows:
        if payment.id in seen_payment_ids:
            continue
        seen_payment_ids.add(payment.id)
        unique_payments.append(payment)

    payments_by_doc: Dict[int, List[Dict[str, Any]]] = {}
    for payment in unique_payments:
        row = _serialize_payment_row(
            payment, include_notes=include_payment_notes
        )
        for linked_id in {payment.invoice_id, payment.proforma_id}:
            if linked_id:
                payments_by_doc.setdefault(linked_id, []).append(row)

    history = []
    for doc in documents:
        brief = _serialize_document_brief(doc, parent_numbers=parent_numbers)
        brief["licenceCount"] = get_document_licence_count(
            db, doc, customer_id=customer.id
        )
        brief["payments"] = payments_by_doc.get(doc.id, [])
        brief["lineItems"] = getattr(doc, "line_items", None) or []
        history.append(brief)

    base_brief = None
    if base_document:
        base_brief = _serialize_document_brief(
            base_document, parent_numbers=parent_numbers
        )
        base_brief["licenceCount"] = original_licences
        base_brief["lineItems"] = getattr(base_document, "line_items", None) or []

    # Resolve base subscription line pricing/duration from the original
    # purchase when available so the upsell editor starts from the customer's
    # actual plan instead of a generic catalogue default.
    base_subscription_item: Optional[Dict[str, Any]] = None
    base_duration_months: Optional[int] = None
    base_plan_code: Optional[str] = None
    base_plan_name: Optional[str] = None
    base_item_rate: Optional[float] = None
    base_item_description: Optional[str] = None
    if base_document:
        for item in getattr(base_document, "line_items", None) or []:
            if not isinstance(item, dict):
                continue
            item_duration = _positive_int(
                item.get("durationMonths", item.get("duration_months"))
            )
            item_onboardings = _positive_int(
                item.get("onboardingCount", item.get("onboarding_count"))
            )
            description = str(
                item.get("description") or item.get("name") or ""
            )
            desc_duration = re.search(r"Duration\s*:?\s*(\d+)", description, re.I)
            desc_onboardings = _DESC_ONBOARDING_RE.search(description)
            plan_match = re.search(r"(?:^|\n)\s*Plan\s*:?\s*([^\n]+)", description, re.I)
            structured = bool(
                item.get("isBundleDetail")
                or item.get("is_bundle_detail")
                or item_onboardings
                or desc_onboardings
                or item_duration
                or desc_duration
                or plan_match
                or item.get("planCode")
                or item.get("plan_code")
            )
            if not structured:
                continue
            base_subscription_item = item
            base_duration_months = item_duration or (
                _positive_int(desc_duration.group(1)) if desc_duration else None
            )
            raw_plan_code = str(
                item.get("planCode") or item.get("plan_code") or ""
            ).strip().lower()
            if not raw_plan_code and plan_match:
                raw_plan_code = plan_match.group(1).strip().lower()
            base_plan_code = raw_plan_code or None
            base_plan_name = (
                str(item.get("planName") or item.get("plan_name") or "").strip()
                or (plan_match.group(1).strip() if plan_match else None)
                or None
            )
            try:
                rate_value = float(item.get("rate", item.get("unitPrice")))
                base_item_rate = rate_value if rate_value >= 0 else None
            except (TypeError, ValueError):
                base_item_rate = None
            base_item_description = (
                str(
                    item.get("baseDescription")
                    or item.get("base_description")
                    or item.get("name")
                    or ""
                )
                .split("\n")[0]
                .strip()
                or None
            )
            break

    subscription_payload = None
    pricing: Dict[str, Any] = {
        "bundleCode": getattr(base_document, "selected_bundle", None)
        if base_document
        else None,
        "productCategory": getattr(base_document, "product_category", None)
        if base_document
        else "wahrms",
        "planCode": base_plan_code or "business",
        "planName": base_plan_name or "WAHRMS Business",
        "billingCycle": "yearly",
        "durationMonths": base_duration_months or 12,
        "unitPrice": base_item_rate,
        "baseDescription": base_item_description,
        "activeLicences": active_licences,
    }
    if active_subscription:
        sub_amount = float(active_subscription.subscription_amount or 0.0)
        sub_licences = int(active_subscription.licence_count or 0)
        subscription_payload = {
            "id": active_subscription.id,
            "subscriptionNumber": active_subscription.subscription_number,
            "planCode": active_subscription.plan_code,
            "planName": active_subscription.plan_name,
            "bundleCode": active_subscription.bundle_code,
            "productCategory": active_subscription.product_category,
            "billingCycle": active_subscription.billing_cycle,
            "licenceCount": sub_licences,
            "subscriptionAmount": sub_amount,
            "taxAmount": float(active_subscription.tax_amount or 0.0),
            "totalAmount": float(active_subscription.total_amount or 0.0),
            "status": active_subscription.status,
            "startDate": active_subscription.start_date.isoformat()
            if active_subscription.start_date
            else None,
            "renewalDate": active_subscription.renewal_date.isoformat()
            if active_subscription.renewal_date
            else None,
        }
        pricing.update(
            {
                "bundleCode": active_subscription.bundle_code
                or pricing.get("bundleCode"),
                "productCategory": active_subscription.product_category
                or pricing.get("productCategory"),
                "planCode": active_subscription.plan_code
                or pricing.get("planCode"),
                "planName": active_subscription.plan_name
                or pricing.get("planName"),
                "billingCycle": active_subscription.billing_cycle
                or pricing.get("billingCycle"),
                "unitPrice": round(sub_amount / sub_licences, 2)
                if sub_licences > 0
                else pricing.get("unitPrice"),
            }
        )
    elif base_document:
        base_licences = original_licences or 0
        base_subtotal = float(base_document.subtotal or 0.0)
        if pricing.get("unitPrice") is None:
            pricing["unitPrice"] = (
                round(base_subtotal / base_licences, 2)
                if base_licences > 0 and base_subtotal > 0
                else None
            )

    return {
        "ok": True,
        "customer": {
            "id": customer.id,
            "companyName": customer.company_name,
            "contactName": customer.contact_name,
            "phone": customer.phone,
            "email": customer.email,
            "location": customer.location,
            "convertedFromLead": customer.converted_from_lead,
        },
        "baseDocument": base_brief,
        "originalPurchase": base_brief,
        "baseDocumentError": base_error,
        "subscription": subscription_payload,
        "pricing": pricing,
        "summary": {
            "originalEmployeeCount": original_licences,
            "additionalEmployeeCount": additional_licences,
            "confirmedAdditionalEmployeeCount": confirmed_additional,
            "totalPurchasedEmployees": total_purchased,
            "activeEmployeeLicences": active_licences,
            "totalPurchaseValue": round(total_value, 2),
            "totalPaidAmount": round(total_paid, 2),
            "outstandingBalance": round(outstanding, 2),
        },
        "history": history,
        "payments": [
            _serialize_payment_row(
                payment, include_notes=include_payment_notes
            )
            for payment in unique_payments
        ],
        "parentQuotationId": base_document.id if base_document else None,
        "parentQuotationNumber": base_document.doc_number
        if base_document
        else None,
    }


def apply_upsell_metadata_to_invoice(
    invoice_doc: Quotation, proforma: Optional[Quotation]
) -> None:
    """Propagate upsell classification from a Proforma to its Tax Invoice."""
    if proforma is None or not is_upsell_document(proforma):
        return
    invoice_doc.is_upsell = True
    invoice_doc.parent_quotation_id = getattr(
        proforma, "parent_quotation_id", None
    )
    invoice_doc.upsell_original_licences = getattr(
        proforma, "upsell_original_licences", None
    )
    invoice_doc.upsell_added_licences = getattr(
        proforma, "upsell_added_licences", None
    )
