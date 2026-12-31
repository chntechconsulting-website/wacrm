import logging
import re
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, Optional, List
from sqlalchemy.orm import Session
from sqlalchemy import desc, or_

from models.user import User
from models.employee import Employee
from models.lead import Lead, LeadStatusHistory
from models.customer import Customer
from models.quotation import Quotation
from models.notification import Notification
from models.activity import LeadActivity
from models.workflow import FinanceHandoff, SupportHandoff, WorkflowTimelineEvent
from models.finance import Payment
from models.audit_log import AuditLog
from services.billing_catalog import get_default_bundle
from services.billing_terms import default_terms_for_category
from services.finance_service import FinanceService
from services.media_signing import canonical_upload_path
from services.purchase_details_service import build_purchase_snapshot
from services.upsell_service import (
    apply_upsell_metadata_to_invoice,
    is_upsell_document,
    upsell_added_licences,
)
from services.sales_conversion_notifications import (
    add_payment_confirmed_notifications,
    mark_sales_conversion_notifications_completed,
)
from utils.payment_status import (
    FINANCE_STATUS_PAID,
    FINANCE_STATUS_PENDING,
    PAYMENT_STATUS_PAID,
    PAYMENT_STATUS_PARTIALLY_PAID,
    normalize_finance_status,
    normalize_payment_status,
)
from utils.payment_proof import is_valid_finance_payment_proof_url
from utils.payment_mode import (
    FINANCE_VERIFICATION_AWAITING_PAYMENT,
    FINANCE_VERIFICATION_REJECTED,
    FINANCE_VERIFICATION_VERIFIED,
    PAYMENT_MODE_BANK_TRANSFER,
    PAYMENT_MODE_ONLINE_LINK,
    SUPPORT_CONVERSION_CONVERTED,
    SUPPORT_CONVERSION_PENDING,
    SUPPORT_CONVERSION_READY,
    normalize_finance_verification_status,
    normalize_payment_mode,
    payment_mode_label,
)
from utils.support_status import (
    SUPPORT_STATUS_NEW,
    SUPPORT_STATUS_RESOLVED,
    normalize_support_status,
    require_support_status,
    support_status_label,
)
from utils.lead_status import (
    STATUS_CONVERTED_TO_SUPPORT,
    canonical_new_status,
    is_converted_to_support_status,
    is_won_status,
)


logger = logging.getLogger("workflow_service")

# Saved bundle subscription lines keep structured values as explicit keys.
# Legacy lines may only contain the human-readable block produced by the
# quotation editor, so the same labels are parsed as a fallback.
_DURATION_RE = re.compile(r"Duration\s*:?\s*(\d+(?:\.\d+)?)", re.I)
_ONBOARDING_RE = re.compile(r"No\.?\s*Of\s*Onboardings?\s*:?\s*(\d+(?:\.\d+)?)", re.I)
_PLAN_NAME_RE = re.compile(r"(?:^|\n)\s*Plan\s*:?\s*([^\n]+)", re.I)


def _positive_int(value) -> Optional[int]:
    """Return a positive integer or None without inventing a default."""
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 0 or not number.is_integer():
        return None
    return int(number)


def _coerce_payment_datetime(value) -> Optional[datetime]:
    """Accept a datetime or ISO string and return a naive UTC-compatible value."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _parse_bundle_line_details(item: Dict[str, Any]) -> Dict[str, Any]:
    """Read plan/duration/onboarding values from explicit keys or description."""
    description = str(item.get("description") or item.get("name") or "")
    plan_code = str(
        item.get("planCode") or item.get("plan_code") or ""
    ).strip().lower()
    plan_name = str(
        item.get("planName") or item.get("plan_name") or ""
    ).strip()

    if not plan_code:
        try:
            from services.billing_catalog import extract_plan_code

            plan_code = extract_plan_code(item) or ""
        except Exception:
            plan_code = ""
    if not plan_name:
        plan_match = _PLAN_NAME_RE.search(description)
        if plan_match:
            plan_name = plan_match.group(1).strip()

    duration = _positive_int(
        item.get("durationMonths")
        if item.get("durationMonths") is not None
        else item.get("duration_months")
    )
    if duration is None:
        match = _DURATION_RE.search(description)
        if match:
            duration = _positive_int(match.group(1))

    onboarding_count = _positive_int(
        item.get("onboardingCount")
        if item.get("onboardingCount") is not None
        else item.get("onboarding_count")
    )
    if onboarding_count is None:
        match = _ONBOARDING_RE.search(description)
        if match:
            onboarding_count = _positive_int(match.group(1))

    return {
        "plan_code": plan_code,
        "plan_name": plan_name,
        "duration_months": duration,
        "onboarding_count": onboarding_count,
    }

class WorkflowService:
    """
    Automates the cross-team Sales -> Finance -> Support lifecycle in WaCRM.
    1. Deal WON -> Automatically creates Finance Handoff (status: PAYMENT_PENDING) & notifies Finance.
    2. Finance PAID -> Confirms payment, syncs to Deal & Customer, marks WON
       and notifies the responsible Sales owner/manager. The customer stays
       with Sales until an explicit Convert to Support action.
    3. Support status is independent: NEW -> ONBOARDING -> INSTALLATION_PENDING
       -> INSTALLATION_COMPLETED -> TRAINING -> ACTIVE -> ISSUE_RAISED -> RESOLVED.
    """

    @staticmethod
    def notify_roles(
        db: Session,
        roles: List[str],
        title: str,
        message: str,
        notification_type: str = "WORKFLOW",
        link_url: Optional[str] = None
    ):
        """
        Creates in-app notifications for all users with specified roles.
        """
        try:
            users = db.query(User).filter(User.role.in_(roles), User.is_active == True).all()
            for u in users:
                notif = Notification(
                    user_id=u.id,
                    title=title,
                    message=message,
                    notification_type=notification_type,
                    link_url=link_url,
                    created_at=datetime.utcnow()
                )
                db.add(notif)
            db.commit()
        except Exception as e:
            logger.error(f"Error sending role notification: {e}")
            db.rollback()

    @staticmethod
    def notify_user(
        db: Session,
        user_id: int,
        title: str,
        message: str,
        notification_type: str = "WORKFLOW",
        link_url: Optional[str] = None
    ):
        """
        Sends an in-app notification to a specific user.
        """
        try:
            notif = Notification(
                user_id=user_id,
                title=title,
                message=message,
                notification_type=notification_type,
                link_url=link_url,
                created_at=datetime.utcnow()
            )
            db.add(notif)
            db.commit()
        except Exception as e:
            logger.error(f"Error sending user notification: {e}")
            db.rollback()

    @staticmethod
    def trigger_finance_handoff_on_won(
        db: Session,
        lead: Lead,
        performed_by_user: Optional[User] = None
    ) -> FinanceHandoff:
        """
        Triggered when a Deal/Lead status transitions to WON (or CONVERTED).
        Ensures customer record exists (preserving same Customer ID & Deal ID),
        extracts quotation details & items, and creates a Finance handoff record.
        """
        # 1. Ensure Customer record exists with converted_from_lead = lead.id (Same Customer ID)
        customer = db.query(Customer).filter(Customer.converted_from_lead == lead.id).first()
        if not customer:
            customer = Customer(
                company_name=lead.company or lead.name,
                contact_name=lead.name,
                phone=lead.phone,
                email=lead.email,
                location=lead.location or lead.city,
                converted_from_lead=lead.id,
                created_at=datetime.utcnow()
            )
            db.add(customer)
            db.commit()
            db.refresh(customer)

        # 2. Extract quotation details. Additional Purchase Proformas must
        # never be mistaken for the original deal's quotation here.
        quotation = (
            db.query(Quotation)
            .filter(
                Quotation.lead_id == lead.id,
                Quotation.is_upsell.isnot(True),
            )
            .order_by(desc(Quotation.created_at))
            .first()
        )
        if not quotation and lead.quotetask_quotation_number:
            quotation = db.query(Quotation).filter(Quotation.doc_number == lead.quotetask_quotation_number).first()

        quote_number = quotation.doc_number if quotation else (lead.quotetask_quotation_number or f"QT-DEAL-{lead.id}")
        quote_url = quotation.pdf_url if quotation else lead.quotetask_quotation_url
        final_amount = float(quotation.grand_total if quotation else (lead.quotetask_quotation_amount or 0.0))

        # Products / services payload
        if quotation and quotation.line_items:
            products_services = quotation.line_items
        else:
            products_services = [
                {
                    "description": lead.requirement_notes or "Custom Solutions & Services Package",
                    "qty": 1,
                    "rate": final_amount,
                    "amount": final_amount
                }
            ]

        # 3. Sales Employee attribution
        sales_emp = lead.assigned_employee
        sales_emp_id = sales_emp.id if sales_emp else lead.assigned_to
        sales_emp_name = sales_emp.name if sales_emp else "Unassigned Sales"

        # 4. Create or update Finance Handoff. Never adopt an Additional
        # Purchase handoff for the original deal.
        handoff = None
        for candidate in (
            db.query(FinanceHandoff)
            .filter(FinanceHandoff.lead_id == lead.id)
            .order_by(FinanceHandoff.id.asc())
            .all()
        ):
            if candidate.proforma_id:
                candidate_proforma = (
                    db.query(Quotation)
                    .filter(Quotation.id == candidate.proforma_id)
                    .first()
                )
                if candidate_proforma and is_upsell_document(candidate_proforma):
                    continue
            handoff = candidate
            break
        is_new = False
        if not handoff:
            is_new = True
            handoff = FinanceHandoff(
                lead_id=lead.id,
                customer_id=customer.id,
                quotation_id=quotation.id if quotation else None,
                quotation_number=quote_number,
                quotation_url=quote_url,
                customer_name=lead.name,
                company_name=lead.company or customer.company_name,
                phone=lead.phone,
                email=lead.email,
                address=lead.location or lead.city,
                sales_employee_id=sales_emp_id,
                sales_employee_name=sales_emp_name,
                products_services=products_services,
                final_amount=final_amount,
                paid_amount=0.0,
                status="PAYMENT_PENDING",
                payment_status="PAYMENT_PENDING",
                customer_requirements=lead.requirement_notes,
                created_at=datetime.utcnow()
            )
            db.add(handoff)
        else:
            # Refresh details if not already paid
            if handoff.status != "PAID":
                handoff.customer_id = customer.id
                handoff.quotation_id = quotation.id if quotation else handoff.quotation_id
                handoff.quotation_number = quote_number
                handoff.quotation_url = quote_url or handoff.quotation_url
                handoff.final_amount = final_amount
                handoff.products_services = products_services
                handoff.sales_employee_id = sales_emp_id
                handoff.sales_employee_name = sales_emp_name
                handoff.status = "PAYMENT_PENDING"
                handoff.payment_status = "PAYMENT_PENDING"

        db.commit()
        db.refresh(handoff)

        # 5. Record in Activity Timeline
        emp_name = performed_by_user.username if performed_by_user else "Sales Team"
        emp_id = None
        if performed_by_user:
            cur_emp = db.query(Employee).filter(Employee.user_id == performed_by_user.id).first()
            if cur_emp:
                emp_id = cur_emp.id

        activity = LeadActivity(
            lead_id=lead.id,
            customer_id=customer.id,
            employee_id=emp_id or sales_emp_id,
            performed_by=emp_id,
            activity_type="FINANCE_HANDOFF_CREATED",
            description=f"Deal marked WON by {emp_name}. Created Finance handoff with status PAYMENT_PENDING for Rs. {final_amount:,.2f}."
        )
        db.add(activity)

        timeline_event = WorkflowTimelineEvent(
            lead_id=lead.id,
            customer_id=customer.id,
            stage="SALES",
            previous_status=lead.status,
            new_status="WON",
            performed_by_id=performed_by_user.id if performed_by_user else None,
            performed_by_name=emp_name,
            role=performed_by_user.role if performed_by_user else "SALES",
            title="Deal Closed (WON) -> Finance Handoff Created",
            description=f"Sales closed deal #{lead.id} ({customer.company_name}). Created Finance handoff for Rs. {final_amount:,.2f} with status PAYMENT_PENDING."
        )
        db.add(timeline_event)
        db.commit()

        # 6. Notify Finance team
        WorkflowService.notify_roles(
            db=db,
            roles=["FINANCE", "ADMIN", "MANAGER"],
            title=f"New Finance Handoff: Deal WON for {customer.company_name or lead.name}",
            message=f"Sales rep {sales_emp_name} closed Deal #{lead.id}. Amount: Rs. {final_amount:,.2f}. Pending payment processing.",
            notification_type="FINANCE_HANDOFF",
            link_url=f"/finance/queue?handoff_id={handoff.id}"
        )

        return handoff

    @staticmethod
    def confirm_finance_payment(
        db: Session,
        handoff_id: int,
        payment_data: Dict[str, Any],
        current_user: User
    ) -> FinanceHandoff:
        """
        Finance confirms customer payment (status -> PAID).

        The Lead/Customer/Invoice records are synchronised and the deal becomes
        WON. The customer remains with its existing Sales owner/team: no
        Support handoff, Support assignment or Support onboarding notification
        is created here. The responsible Sales owner and their Sales Manager
        receive the persistent "Payment Confirmed – Lead Won!" action instead.
        """
        handoff = db.query(FinanceHandoff).filter(FinanceHandoff.id == handoff_id).first()
        if not handoff:
            raise ValueError("Finance handoff record not found")

        now = datetime.utcnow()
        old_status = handoff.status
        existing_verification = normalize_finance_verification_status(
            handoff.finance_verification_status
        )
        existing_payment_status = normalize_payment_status(handoff.payment_status)
        existing_finance_status = normalize_finance_status(handoff.status)
        existing_mode = normalize_payment_mode(handoff.payment_mode)
        requested_mode = normalize_payment_mode(payment_data.get("payment_mode"))

        if (
            existing_finance_status == FINANCE_STATUS_PAID
            or existing_payment_status == PAYMENT_STATUS_PAID
            or existing_verification == FINANCE_VERIFICATION_VERIFIED
        ):
            raise ValueError(
                "This payment has already been confirmed. "
                "Duplicate payment confirmation is not allowed."
            )
        if existing_verification == FINANCE_VERIFICATION_REJECTED:
            raise ValueError(
                "This payment was rejected by Finance. Sales must resubmit the "
                "payment details before it can be confirmed."
            )
        if (
            existing_mode == PAYMENT_MODE_ONLINE_LINK
            and existing_verification != FINANCE_VERIFICATION_VERIFIED
        ):
            raise ValueError(
                "An Online Payment Link can only be confirmed by a verified "
                "payment gateway webhook."
            )

        # The linked Proforma is the financial source of truth for the amount
        # Finance verifies. Fall back to the handoff snapshot only for legacy
        # handoffs that have no Proforma link at all.
        proforma_for_handoff = None
        if handoff.proforma_id:
            proforma_for_handoff = (
                db.query(Quotation)
                .filter(Quotation.id == handoff.proforma_id)
                .first()
            )
        is_upsell_handoff = bool(
            proforma_for_handoff
            and is_upsell_document(proforma_for_handoff)
        )
        expected_amount = 0.0
        if proforma_for_handoff:
            expected_amount = float(proforma_for_handoff.grand_total or 0.0)
        if expected_amount <= 0:
            expected_amount = float(handoff.final_amount or 0.0)

        bank_reference = (payment_data.get("bank_reference") or "").strip() or None
        supplied_payment_date = _coerce_payment_datetime(
            payment_data.get("payment_date")
        )

        # The Bank Transfer flow collects the UTR and actual payment date from
        # Finance, not Sales. Both are mandatory before the payment is verified.
        if existing_mode == PAYMENT_MODE_BANK_TRANSFER:
            if not bank_reference:
                raise ValueError(
                    "Bank Reference / UTR is required before confirming a Bank Transfer."
                )
            if len(bank_reference) > 150:
                raise ValueError(
                    "Bank Reference / UTR must be 150 characters or fewer."
                )
            if not supplied_payment_date:
                raise ValueError(
                    "Actual Payment Date is required before confirming a Bank Transfer."
                )

        raw_paid_amount = payment_data.get("paid_amount")
        paid_amount = (
            float(raw_paid_amount)
            if raw_paid_amount not in (None, "")
            else expected_amount
        )
        if paid_amount <= 0:
            raise ValueError("Confirmed Payment Amount must be greater than zero.")
        if expected_amount > 0 and paid_amount > expected_amount + 0.01:
            raise ValueError(
                "Confirmed Payment Amount cannot exceed the Proforma amount of "
                f"Rs. {expected_amount:,.2f}."
            )
        is_partial_payment = (
            expected_amount > 0 and paid_amount < expected_amount - 0.01
        )

        payment_mode = requested_mode or existing_mode or PAYMENT_MODE_BANK_TRANSFER
        requested_invoice_number = str(
            payment_data.get("invoice_number") or ""
        ).strip()
        existing_handoff_invoice_number = str(
            handoff.invoice_number or ""
        ).strip()
        existing_invoice_for_lead = None
        if handoff.proforma_id:
            # Only reuse a tax invoice already created from this exact
            # Proforma. A later Proforma for the same lead is a separate
            # purchase and must never overwrite the original invoice.
            existing_invoice_for_lead = (
                db.query(Quotation)
                .filter(
                    Quotation.source_quotation_id == handoff.proforma_id,
                    Quotation.doc_type == "invoice",
                )
                .order_by(Quotation.id.asc())
                .first()
            )
        elif handoff.lead_id and not is_upsell_handoff:
            # Legacy handoffs predate Proforma linkage and may share the
            # lead's existing invoice.
            existing_invoice_for_lead = (
                db.query(Quotation)
                .filter(
                    Quotation.lead_id == handoff.lead_id,
                    Quotation.doc_type == "invoice",
                )
                .order_by(Quotation.id.asc())
                .first()
            )
        invoice_number = (
            requested_invoice_number
            or existing_handoff_invoice_number
            or (
                existing_invoice_for_lead.doc_number
                if existing_invoice_for_lead
                else FinanceService.next_invoice_number(db)
            )
        )
        invoice_url = payment_data.get("invoice_url") or handoff.invoice_url
        if not bank_reference:
            bank_reference = handoff.bank_reference
        payment_reference = (
            payment_data.get("payment_reference")
            or bank_reference
            or handoff.payment_reference
        )
        bank_name = payment_data.get("bank_name")
        raw_proof_url = (
            payment_data.get("payment_proof_url") or ""
        ).strip() or None
        # The upload response carries a signed, expiring URL. Persist only the
        # canonical proof path so later confirmations and audit rows stay valid.
        payment_proof_url = (
            canonical_upload_path(raw_proof_url) if raw_proof_url else None
        )
        if raw_proof_url and (
            not payment_proof_url
            or not is_valid_finance_payment_proof_url(payment_proof_url)
        ):
            raise ValueError(
                "Invalid payment proof attachment. Upload the proof through the "
                "Finance payment confirmation form."
            )
        internal_finance_notes = (payment_data.get("internal_finance_notes") or "").strip()
        if not internal_finance_notes:
            # Finance may confirm without re-typing the Sales note. Preserve
            # the original "Notes for Finance" instead of wiping it.
            internal_finance_notes = handoff.internal_finance_notes
        payment_credentials = payment_data.get("payment_credentials")
        payment_date = supplied_payment_date or handoff.payment_date or now
        cur_emp = db.query(Employee).filter(Employee.user_id == current_user.id).first()
        performed_emp_id = cur_emp.id if cur_emp else None

        if is_upsell_handoff and proforma_for_handoff:
            handoff.quotation_id = proforma_for_handoff.id
            handoff.quotation_number = proforma_for_handoff.doc_number
            handoff.proforma_id = proforma_for_handoff.id
            handoff.proforma_number = proforma_for_handoff.doc_number
            handoff.licence_count = upsell_added_licences(proforma_for_handoff)
            if proforma_for_handoff.customer_id:
                handoff.customer_id = proforma_for_handoff.customer_id

        # Update Finance Handoff
        handoff.status = "PAID"
        handoff.payment_status = (
            PAYMENT_STATUS_PARTIALLY_PAID
            if is_partial_payment
            else PAYMENT_STATUS_PAID
        )
        handoff.paid_amount = paid_amount
        handoff.payment_mode = payment_mode
        handoff.invoice_number = invoice_number
        handoff.invoice_url = invoice_url
        handoff.bank_reference = bank_reference
        handoff.bank_name = bank_name
        handoff.payment_proof_url = payment_proof_url or handoff.payment_proof_url
        handoff.internal_finance_notes = internal_finance_notes
        handoff.payment_credentials = payment_credentials
        handoff.payment_date = payment_date
        handoff.confirmed_by_user_id = current_user.id
        handoff.confirmed_at = now
        handoff.finance_verification_status = FINANCE_VERIFICATION_VERIFIED
        handoff.finance_verified_by_id = current_user.id
        handoff.finance_verified_at = now
        handoff.payment_reference = payment_reference
        handoff.submitted_at = handoff.submitted_at or now
        # Finance confirmation only makes the deal ready for Sales to convert.
        # A partial payment is never treated as ready for Support onboarding.
        handoff.support_conversion_status = (
            SUPPORT_CONVERSION_PENDING
            if is_partial_payment
            else SUPPORT_CONVERSION_READY
        )
        handoff.clarification_reason = None
        handoff.rejection_reason = None

        # 1. Synchronize to Deal/Lead. A deal that has already advanced to
        # Converted to Support keeps that later lifecycle state.
        lead = db.query(Lead).filter(Lead.id == handoff.lead_id).first()
        if lead and not is_upsell_handoff:
            previous_lead_status = lead.status
            lead.quotetask_quotation_status = "PAID"
            lead.quotetask_po_status = "PAID"
            lead.quotetask_po_number = invoice_number
            if not is_converted_to_support_status(lead.status):
                if not is_won_status(lead.status):
                    lead.status = "WON"
                    db.add(LeadStatusHistory(
                        lead_id=lead.id,
                        old_status=previous_lead_status,
                        new_status="WON",
                        changed_by=performed_emp_id,
                        changed_at=now,
                    ))
                lead.updated_at = now

        # 2. Synchronize / Create Official Tax Invoice in Quotation repository
        invoice_doc = None
        # Check if an official Tax Invoice already exists with this number or for this lead
        if invoice_number:
            invoice_doc = db.query(Quotation).filter(Quotation.doc_number == invoice_number).first()
        if invoice_doc is not None and handoff.proforma_id:
            invoice_proforma_matches = (
                invoice_doc.doc_type == "invoice"
                and invoice_doc.source_quotation_id == handoff.proforma_id
            )
            if is_upsell_handoff and not invoice_proforma_matches:
                # Never mutate an unrelated/original purchase invoice via a
                # colliding invoice number.
                raise ValueError(
                    "Invoice number already belongs to another billing document. "
                    "Use a new Tax Invoice number for this Additional Purchase."
                )
            if (
                not is_upsell_handoff
                and invoice_doc.source_quotation_id
                and invoice_doc.source_quotation_id != handoff.proforma_id
            ):
                raise ValueError(
                    "Invoice number already belongs to another billing document. "
                    "Use a new Tax Invoice number for this Proforma."
                )
            if (
                handoff.lead_id
                and invoice_doc.lead_id
                and invoice_doc.lead_id != handoff.lead_id
            ):
                raise ValueError(
                    "Invoice number already belongs to another billing document. "
                    "Use a new Tax Invoice number for this payment."
                )
        if not invoice_doc:
            if handoff.proforma_id:
                invoice_doc = (
                    db.query(Quotation)
                    .filter(
                        Quotation.source_quotation_id == handoff.proforma_id,
                        Quotation.doc_type == "invoice",
                    )
                    .order_by(Quotation.id.asc())
                    .first()
                )
            elif handoff.lead_id and not is_upsell_handoff:
                invoice_doc = (
                    db.query(Quotation)
                    .filter(
                        Quotation.lead_id == handoff.lead_id,
                        Quotation.doc_type == "invoice",
                    )
                    .order_by(Quotation.id.asc())
                    .first()
                )

        lead_obj = db.query(Lead).filter(Lead.id == handoff.lead_id).first() if handoff.lead_id else None
        cust_obj = db.query(Customer).filter(Customer.id == handoff.customer_id).first() if handoff.customer_id else None

        source_quote = None
        if is_upsell_handoff and proforma_for_handoff:
            source_quote = proforma_for_handoff
        elif handoff.quotation_id:
            source_quote = db.query(Quotation).filter(Quotation.id == handoff.quotation_id).first()
        if source_quote:
            source_quote.payment_status = (
                "partial" if is_partial_payment else "paid"
            )
            source_quote.amount_paid = paid_amount

        # Resolve the proforma/PO that this invoice bills so billing summaries
        # can count the deal once instead of adding invoice and proforma twice.
        source_proforma = None
        if handoff.proforma_id:
            source_proforma = db.query(Quotation).filter(
                Quotation.id == handoff.proforma_id,
                Quotation.doc_type == "proforma"
            ).first()
        if not source_proforma and handoff.proforma_number:
            source_proforma = db.query(Quotation).filter(
                Quotation.doc_number == handoff.proforma_number,
                Quotation.doc_type == "proforma"
            ).first()
        if not source_proforma and source_quote and source_quote.doc_type == "proforma":
            source_proforma = source_quote

        if source_proforma:
            source_proforma.payment_status = (
                "partial" if is_partial_payment else "paid"
            )
            source_proforma.amount_paid = paid_amount

        if invoice_doc:
            invoice_doc.doc_number = invoice_number
            invoice_doc.payment_status = (
                "partial" if is_partial_payment else "paid"
            )
            invoice_doc.amount_paid = paid_amount
            invoice_doc.status = "issued"
            if source_proforma:
                if not invoice_doc.source_quotation_id:
                    invoice_doc.source_quotation_id = source_proforma.id
                if not invoice_doc.source_quotation_number:
                    invoice_doc.source_quotation_number = source_proforma.doc_number
            invoice_doc.prepared_by = (
                (current_user.employee.name if getattr(current_user, "employee", None) else None)
                or current_user.username
                or "Finance Department"
            )
        else:
            # Create distinct official statutory Tax Invoice record. A partial
            # confirmation still invoices the full Proforma value and records
            # only the amount actually received.
            line_items_data = source_quote.line_items if source_quote and source_quote.line_items else (handoff.products_services or [])
            billing_total = expected_amount or paid_amount
            sub_val = source_quote.subtotal if source_quote else round(billing_total / 1.18, 2)
            tax_val = source_quote.tax_total if source_quote else round(billing_total - sub_val, 2)
            cgst_val = source_quote.cgst if source_quote else round(tax_val / 2.0, 2)
            sgst_val = source_quote.sgst if source_quote else round(tax_val / 2.0, 2)

            invoice_doc = Quotation(
                doc_type="invoice",
                doc_number=invoice_number,
                status="issued",
                payment_status="partial" if is_partial_payment else "paid",
                source_quotation_id=source_proforma.id if source_proforma else None,
                source_quotation_number=source_proforma.doc_number if source_proforma else None,
                lead_id=handoff.lead_id,
                customer_id=handoff.customer_id,
                customer_name=handoff.customer_name or (lead_obj.name if lead_obj else "Valued Client"),
                company_name=handoff.company_name or (lead_obj.company if lead_obj else ""),
                phone=handoff.phone or (lead_obj.phone if lead_obj else ""),
                email=handoff.email or (lead_obj.email if lead_obj else ""),
                # Customer stores the billing city in ``location``; Lead also
                # exposes ``location`` rather than ``address``. Prefer the
                # handoff's captured billing address, then fall back safely.
                address=(
                    handoff.address
                    or (getattr(lead_obj, "location", None) if lead_obj else None)
                    or (getattr(cust_obj, "location", None) if cust_obj else None)
                    or ""
                ),
                state="Tamil Nadu",
                state_code="33",
                gstin=cust_obj.gstin if cust_obj and hasattr(cust_obj, 'gstin') else "",
                tax_mode="intra",
                subtotal=sub_val,
                cgst=cgst_val,
                sgst=sgst_val,
                igst=0.0,
                tax_total=tax_val,
                grand_total=billing_total,
                amount_paid=paid_amount,
                line_items=line_items_data,
                terms_and_conditions="1. Payment received and verified by Finance.\n2. Goods/Services supplied as per Purchase Order.\n3. Subject to Chennai jurisdiction.",
                prepared_by=getattr(current_user, 'full_name', None) or getattr(current_user, 'name', None) or current_user.username or "Finance Department",
                issue_date=datetime.utcnow()
            )
            db.add(invoice_doc)
            db.flush()

        if is_upsell_handoff:
            apply_upsell_metadata_to_invoice(invoice_doc, source_proforma)

        handoff.quotation_number = (
            source_proforma.doc_number
            if is_upsell_handoff and source_proforma
            else invoice_doc.doc_number
        )
        handoff.invoice_url = f"/api/integrations/waquote/invoices/{invoice_doc.id}/download"

        # Record the verified receipt in the Finance payment ledger. The
        # dashboard treats a linked Payment as the canonical receipt and skips
        # the invoice/handoff it represents, so the same money is counted once.
        # The handoff link is the idempotency key; a retry never inserts a
        # second ledger row.
        existing_payment = (
            db.query(Payment)
            .filter(Payment.finance_handoff_id == handoff.id)
            .first()
        )
        if existing_payment is None:
            ledger_method = (
                "RAZORPAY"
                if payment_mode == PAYMENT_MODE_ONLINE_LINK
                else "BANK_TRANSFER"
            )
            base_payment_number = f"PAY-{now.year}-FH{handoff.id:05d}"
            payment_number = base_payment_number
            suffix = 2
            while (
                db.query(Payment.id)
                .filter(Payment.payment_number == payment_number)
                .first()
            ):
                payment_number = f"{base_payment_number}-{suffix:02d}"
                suffix += 1

            db.add(
                Payment(
                    payment_number=payment_number,
                    customer_id=handoff.customer_id,
                    invoice_id=invoice_doc.id,
                    proforma_id=handoff.proforma_id or (
                        source_proforma.id if source_proforma else None
                    ),
                    finance_handoff_id=handoff.id,
                    lead_id=handoff.lead_id,
                    amount=paid_amount,
                    currency="INR",
                    payment_method=ledger_method,
                    payment_type=(
                        "ONLINE"
                        if payment_mode == PAYMENT_MODE_ONLINE_LINK
                        else "MANUAL"
                    ),
                    status="PAID",
                    transaction_reference=payment_reference or bank_reference,
                    bank_name=bank_name,
                    payment_date=payment_date,
                    notes=internal_finance_notes,
                    recorded_by_id=current_user.id,
                    created_at=now,
                )
            )

        # A fully paid deal becomes an active customer contract. Partial
        # payments are skipped inside the helper; the Finance handoff is the
        # idempotency key so a retry cannot create a second subscription.
        FinanceService.ensure_subscription_for_handoff(
            db,
            handoff,
            performed_by_id=current_user.id,
            commit=False,
        )

        # Record AuditLog for Tax Invoice issuance
        audit_log = AuditLog(
            user_id=current_user.id,
            username=current_user.username,
            action="INVOICE_ISSUED",
            entity_type="INVOICE",
            entity_id=str(invoice_doc.id),
            details=(
                f"Finance issued Tax Invoice #{invoice_number} for "
                f"{'Additional Purchase ' if is_upsell_handoff else ''}Deal #{handoff.lead_id} "
                f"({handoff.customer_name}). Paid: Rs. {paid_amount:,.2f} via "
                f"{payment_mode_label(payment_mode)}."
            )
        )
        db.add(audit_log)

        # Audit the Finance verification itself. This records exactly who
        # verified the payment and when, independently of the invoice audit.
        db.add(AuditLog(
            user_id=current_user.id,
            username=current_user.username,
            action="FINANCE_PAYMENT_VERIFIED",
            entity_type="FINANCE_HANDOFF",
            entity_id=str(handoff.id),
            details=(
                f"Lead #{handoff.lead_id}: payment of Rs. {paid_amount:,.2f} "
                f"verified by {current_user.username} via "
                f"{payment_mode_label(payment_mode)}. "
                f"Reference: {payment_reference or 'not provided'}. "
                f"Proforma #{handoff.proforma_number or handoff.quotation_number or 'n/a'}."
            ),
            created_at=now,
        ))

        # 3. Add 'PAYMENT_RECEIVED' to the activity timeline
        activity = LeadActivity(
            lead_id=handoff.lead_id,
            customer_id=handoff.customer_id,
            employee_id=performed_emp_id or handoff.sales_employee_id,
            performed_by=performed_emp_id,
            activity_type="PAYMENT_RECEIVED",
            description=f"Payment Received: Rs. {paid_amount:,.2f} confirmed by Finance ({current_user.username}). Invoice: #{invoice_number}, Mode: {payment_mode_label(payment_mode)}."
        )
        db.add(activity)

        timeline_event = WorkflowTimelineEvent(
            lead_id=handoff.lead_id,
            customer_id=handoff.customer_id,
            stage="FINANCE",
            previous_status=old_status,
            new_status="PAID",
            performed_by_id=current_user.id,
            performed_by_name=current_user.username,
            role=current_user.role,
            title="Payment Received & Verified",
            description=f"Finance confirmed payment of Rs. {paid_amount:,.2f} via {payment_mode_label(payment_mode)}. Invoice: #{invoice_number}."
        )
        db.add(timeline_event)

        # 4. Finance confirmation does NOT hand the customer to Support. The
        # deal stays with its existing Sales owner/team. If a Support handoff
        # already exists from an earlier lifecycle, only its payment snapshot is
        # refreshed; no new handoff, assignment or onboarding ticket is created.
        support_handoff = (
            db.query(SupportHandoff)
            .filter(SupportHandoff.finance_handoff_id == handoff.id)
            .first()
        )
        if support_handoff:
            support_handoff.invoice_number = handoff.invoice_number
            support_handoff.paid_amount = handoff.paid_amount
            support_handoff.payment_status = handoff.payment_status
            support_handoff.payment_date = payment_date
            support_handoff.total_deal_amount = (
                support_handoff.total_deal_amount
                or handoff.final_amount
                or paid_amount
            )
            if not support_handoff.proforma_id:
                support_handoff.proforma_id = handoff.proforma_id
            if not support_handoff.proforma_number:
                support_handoff.proforma_number = handoff.proforma_number
            if not support_handoff.selected_bundle:
                support_handoff.selected_bundle = handoff.selected_bundle
            if not support_handoff.product_category:
                support_handoff.product_category = handoff.product_category
            if not support_handoff.addons_summary:
                support_handoff.addons_summary = handoff.addons_summary

        # 5. Notify only the responsible Sales employee and their authorised
        # Sales Manager. Support is deliberately not notified until Sales
        # explicitly converts the WON deal.
        add_payment_confirmed_notifications(
            db,
            lead=lead,
            finance_handoff=handoff,
            amount=paid_amount,
            fully_paid=not is_partial_payment,
            now=now,
        )

        db.commit()
        db.refresh(handoff)
        if support_handoff:
            db.refresh(support_handoff)
        return handoff

    @staticmethod
    def update_support_status(
        db: Session,
        support_id: int,
        update_data: Dict[str, Any],
        current_user: User
    ) -> SupportHandoff:
        """
        Update the independent Support lifecycle status.

        The ``support_handoffs.onboarding_status`` column is retained as the
        backing field for compatibility, but only the Support workflow writes
        it. ``Lead.status`` (Sales status) is never read or modified here.

        Canonical statuses: NEW, ONBOARDING, INSTALLATION_PENDING,
        INSTALLATION_COMPLETED, TRAINING, ACTIVE, ISSUE_RAISED, RESOLVED.
        Legacy/mobile values are normalised on input.
        """
        support = db.query(SupportHandoff).filter(SupportHandoff.id == support_id).first()
        if not support:
            raise ValueError("Support onboarding record not found")

        old_status = normalize_support_status(support.onboarding_status) or SUPPORT_STATUS_NEW
        requested_status = (
            update_data.get("support_status")
            or update_data.get("onboarding_status")
            or update_data.get("status")
        )
        if requested_status:
            new_status = require_support_status(requested_status)
            support.onboarding_status = new_status
        else:
            # Notes/assignment-only updates must not rewrite a legacy stored
            # value; expose the canonical status without mutating history.
            new_status = old_status

        assigned_agent_id = update_data.get("assigned_agent_id")
        support_notes = update_data.get("support_notes")

        if support_notes is not None:
            support.support_notes = support_notes

        if assigned_agent_id is not None:
            agent = db.query(Employee).filter(Employee.id == assigned_agent_id).first()
            support.assigned_agent_id = assigned_agent_id
            support.assigned_agent_name = agent.name if agent else "Support Agent"

        now = datetime.utcnow()
        if new_status != SUPPORT_STATUS_NEW and not support.contacted_at:
            support.contacted_at = now

        if new_status == SUPPORT_STATUS_RESOLVED and not support.completed_at:
            support.completed_at = now

        # Log timeline. These records are Support-only; LeadStatusHistory and
        # Lead.status remain untouched.
        cur_emp = db.query(Employee).filter(Employee.user_id == current_user.id).first()
        performed_emp_id = cur_emp.id if cur_emp else None
        old_label = support_status_label(old_status)
        new_label = support_status_label(new_status)

        activity = LeadActivity(
            lead_id=support.lead_id,
            customer_id=support.customer_id,
            employee_id=performed_emp_id,
            performed_by=performed_emp_id,
            activity_type="SUPPORT_STATUS_CHANGED",
            description=(
                f"Support status changed: {old_label} -> {new_label} by "
                f"{current_user.username}. Notes: {support_notes or 'Updated'}."
            )
        )
        db.add(activity)

        timeline_event = WorkflowTimelineEvent(
            lead_id=support.lead_id,
            customer_id=support.customer_id,
            stage="SUPPORT",
            previous_status=old_status,
            new_status=new_status,
            performed_by_id=current_user.id,
            performed_by_name=current_user.username,
            role=current_user.role,
            title=f"Support Status: {new_label}",
            description=(
                f"Support status transitioned from {old_label} to {new_label}. "
                f"Assigned Agent: {support.assigned_agent_name or 'Unassigned'}."
            )
        )
        db.add(timeline_event)

        # Notify Sales employee & Admin when the Support lifecycle resolves.
        if new_status == SUPPORT_STATUS_RESOLVED and old_status != SUPPORT_STATUS_RESOLVED:
            if support.sales_employee_id:
                sales_emp = db.query(Employee).filter(Employee.id == support.sales_employee_id).first()
                if sales_emp and sales_emp.user_id:
                    WorkflowService.notify_user(
                        db=db,
                        user_id=sales_emp.user_id,
                        title=f"Support Resolved: {support.customer_name}",
                        message=f"Customer {support.customer_name} has completed support onboarding and the Support status is now Resolved.",
                        notification_type="SUPPORT_RESOLVED",
                        link_url=f"/leads/{support.lead_id}"
                    )

            WorkflowService.notify_roles(
                db=db,
                roles=["ADMIN"],
                title=f"Support Resolved: {support.customer_name}",
                message=f"Support ticket #{support.id} for {support.customer_name} ({support.company_name}) was marked RESOLVED.",
                notification_type="SUPPORT_RESOLVED",
                link_url=f"/support?onboarding_id={support.id}"
            )

        db.commit()
        db.refresh(support)
        return support

    @staticmethod
    def get_active_support_managers(db: Session) -> List[Dict[str, Any]]:
        """
        Returns active users who have the Support Manager role (or SUPPORT role).
        """
        users = db.query(User).filter(
            User.is_active == True,
            or_(
                User.role == "SUPPORT_MANAGER",
                User.role == "SUPPORT",
                User.role.ilike("%support%")
            )
        ).all()
        
        result = []
        for u in users:
            emp = db.query(Employee).filter(Employee.user_id == u.id).first()
            result.append({
                "id": emp.id if emp else u.id,
                "user_id": u.id,
                "name": emp.name if emp else u.username,
                "username": u.username,
                "email": emp.email if emp else f"{u.username}@company.com",
                "role": u.role
            })
        return result

    @staticmethod
    def parse_proforma_purchased_products(proforma_doc_or_obj: Any) -> Dict[str, Any]:
        """
        Extracts structured product, bundle, licence, and device data from a Proforma Quotation.
        Distinguishes software user licence count from physical biometric device counts.
        Identifies add-ons separately.
        """
        if hasattr(proforma_doc_or_obj, "line_items"):
            line_items = proforma_doc_or_obj.line_items or []
            selected_bundle = getattr(proforma_doc_or_obj, "selected_bundle", None)
            product_category = (getattr(proforma_doc_or_obj, "product_category", None) or "WAHRMS").upper()
        elif isinstance(proforma_doc_or_obj, dict):
            line_items = proforma_doc_or_obj.get("line_items") or proforma_doc_or_obj.get("lineItems") or []
            selected_bundle = proforma_doc_or_obj.get("selected_bundle") or proforma_doc_or_obj.get("selectedBundle")
            product_category = (proforma_doc_or_obj.get("product_category") or proforma_doc_or_obj.get("productCategory") or "WAHRMS").upper()
        else:
            line_items = []
            selected_bundle = None
            product_category = "WAHRMS"

        bundle_names = {
            "hr_atm": "HR + ATM",
            "hr_payroll": "HR + Payroll",
            "hr_atm_payroll": "HR + ATM + Payroll",
            "bio_payroll": "Biometric + Payroll",
            "bio_standard": "Biometric Standard (MB160)",
            "bio_atm": "WA ATM Biometric Hardware",
            "bio_enterprise": "Biometric Multi-Location Suite"
        }

        # If selected_bundle is not explicitly set on quotation level, detect from line items
        if not selected_bundle:
            for itm in line_items:
                b = itm.get("bundle") or itm.get("bundleId") or itm.get("bundle_name") or itm.get("bundle_code")
                if b:
                    selected_bundle = b
                    break
                name_and_desc = f"{itm.get('name', '')} {itm.get('description', '')}"
                if "biometric + payroll" in name_and_desc.lower() or "bio_payroll" in name_and_desc.lower():
                    selected_bundle = "Biometric + Payroll"
                    break
                if "hr + atm + payroll" in name_and_desc.lower() or "hr_atm_payroll" in name_and_desc.lower():
                    selected_bundle = "HR + ATM + Payroll"
                    break
                elif "hr + payroll" in name_and_desc.lower() or "hr_payroll" in name_and_desc.lower():
                    selected_bundle = "HR + Payroll"
                    break
                elif "hr + atm" in name_and_desc.lower() or "hr_atm" in name_and_desc.lower():
                    selected_bundle = "HR + ATM"
                    break

        if selected_bundle in bundle_names:
            selected_bundle = bundle_names[selected_bundle]
        elif selected_bundle:
            # Biometric device bundles are catalogued by their stable code.
            # Resolve them to the customer-facing model name.
            catalog_bundle = get_default_bundle(selected_bundle)
            if catalog_bundle:
                selected_bundle = catalog_bundle.get("name") or selected_bundle

        parsed_items = []
        addons = []
        extracted_licences = None
        biometric_devices = 0
        has_wahrms = False
        has_biometric = False

        for idx, itm in enumerate(line_items):
            desc = itm.get("description") or itm.get("name") or ""
            item_code = (itm.get("item_code") or itm.get("itemCode") or "").upper()
            hsn = str(itm.get("hsn") or itm.get("hsn_code") or itm.get("hsnCode") or "")
            qty = int(itm.get("qty") or itm.get("quantity") or 1)
            rate = float(itm.get("rate") or itm.get("price") or itm.get("unitPrice") or 0.0)
            gst_rate = float(itm.get("gstRate") or itm.get("gst_rate") or 0.18)
            discount = float(itm.get("discount") or 0.0)
            line_details = _parse_bundle_line_details(itm)
            addon_code = str(
                itm.get("addonCode") or itm.get("addon_code") or ""
            ).strip().lower()
            pricing_type = str(
                itm.get("pricingType") or itm.get("pricing_type") or ""
            ).strip().lower()
            billing_unit = str(
                itm.get("billingUnit") or itm.get("billing_unit") or ""
            ).strip().lower()

            taxable_rate = rate * (1 - (discount / 100.0 if discount > 0 else 0))
            item_subtotal = round(taxable_rate * qty, 2)
            item_tax = round(item_subtotal * gst_rate, 2)
            item_total = round(item_subtotal + item_tax, 2)

            is_hardware_service = any(w in desc.lower() for w in [
                "device installation", "terminal hardware", "mounting",
                "hardware installation", "technician support", "onsite hardware"
            ]) or "BIO_INSTALL" in item_code or "BIO_SETUP" in item_code

            is_bio_item = (
                hsn.startswith("8543") or
                "BIO" in item_code or
                "MB160" in item_code or
                is_hardware_service or
                any(w in desc.lower() for w in ["biometric", "terminal", "mb160", "fingerprint", "face scanner", "hardware device"])
            )
            is_wahrms_item = (
                not is_hardware_service and (
                    "HR" in item_code or
                    "PAYROLL" in item_code or
                    "ATM" in item_code or
                    hsn.startswith("9983") or
                    any(w in desc.lower() for w in ["wahrms", "payroll", "attendance", "workforce", "subscription", "core hr"])
                )
            )

            if is_bio_item:
                has_biometric = True
            if is_wahrms_item:
                has_wahrms = True

            is_service = (
                is_hardware_service or
                hsn.startswith("9983") or
                any(w in desc.lower() for w in ["installation", "setup", "mounting", "training", "support", "bridge", "integration"])
            )

            # Track physical biometric hardware terminals (distinguished from employee count and services)
            if is_bio_item and not is_service and any(w in desc.lower() for w in ["terminal", "device", "face", "fingerprint", "machine", "hardware terminal", "mb160"]):
                biometric_devices += qty

            # Look for explicit employee / onboarding counts first. These are
            # written by the quotation editor and are authoritative. Only fall
            # back to the description text for legacy documents.
            if line_details["onboarding_count"]:
                if extracted_licences is None or line_details["onboarding_count"] > extracted_licences:
                    extracted_licences = line_details["onboarding_count"]

            user_match = re.search(r'(?:No\s+Of\s+onboardings?|onboardings?|licen[cs]es?|users?|employees?|staff)[:\s]+(\d+)', desc, re.I)
            if not user_match:
                user_match = re.search(r'(\d+)\s*(?:users?|employees?|onboardings?|licen[cs]es?)', desc, re.I)
            if user_match:
                lic_num = int(user_match.group(1))
                if extracted_licences is None or lic_num > extracted_licences:
                    extracted_licences = lic_num

            # Check if item is an add-on
            is_bundle_item = bool(itm.get("isBundleItem") or itm.get("is_bundle_item") or itm.get("bundleId") or itm.get("bundle"))
            explicit_addon = bool(itm.get("is_addon") or itm.get("isAddon") or addon_code)
            keyword_addon = (
                any(w in item_code for w in ["SETUP", "INSTALL", "INTEGRATION", "TRAINING", "CUSTOM", "BRIDGE", "ADDON", "SIM"]) or
                any(w in desc.lower() for w in ["setup", "deployment", "integration", "training", "customization", "cloud bridge", "sim card"])
            )
            is_addon = explicit_addon or keyword_addon

            item_dict = {
                "id": itm.get("id") or idx + 1,
                "item_code": item_code,
                "addon_code": addon_code,
                "name": itm.get("name") or desc.split("\n")[0],
                "description": desc,
                "hsn": hsn,
                "qty": qty,
                "rate": rate,
                "discount": discount,
                "gst_rate": gst_rate,
                "subtotal": item_subtotal,
                "tax": item_tax,
                "total": item_total,
                "is_bundle_item": is_bundle_item,
                "is_addon": is_addon,
                "pricing_type": pricing_type,
                "billing_unit": billing_unit,
                "plan_code": line_details["plan_code"],
                "plan_name": line_details["plan_name"],
                "duration_months": line_details["duration_months"],
                "onboarding_count": line_details["onboarding_count"],
                "category": "BIOMETRIC" if is_bio_item else "WAHRMS"
            }
            parsed_items.append(item_dict)
            if is_addon:
                addons.append(item_dict)

        if has_wahrms and has_biometric:
            resolved_category = "COMBINED"
        elif has_biometric:
            resolved_category = "BIOMETRIC"
        elif has_wahrms:
            resolved_category = "WAHRMS"
        else:
            resolved_category = product_category

        b_name = bundle_names.get(selected_bundle, selected_bundle)
        if b_name:
            product_summary = f"{resolved_category} Suite — {b_name}"
        elif len(parsed_items) > 0:
            product_summary = parsed_items[0]["name"]
            if len(parsed_items) > 1:
                product_summary += f" + {len(parsed_items) - 1} item(s)"
        else:
            product_summary = f"{resolved_category} Solution Package"

        return {
            "product_summary": product_summary,
            "product_category": resolved_category,
            "selected_bundle": selected_bundle,
            "bundle_name": b_name,
            "licence_count": extracted_licences,
            "biometric_device_count": biometric_devices,
            "purchased_products": parsed_items,
            "addons": addons,
            "has_wahrms": has_wahrms,
            "has_biometric": has_biometric
        }

    @staticmethod
    def get_lead_proforma_invoices(db: Session, lead_id: int) -> List[Dict[str, Any]]:
        """
        Fetches all valid Proforma Invoices belonging to a specific lead or linked customer.
        Returns parsed products, bundles, taxes, and licence data.
        """
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise ValueError(f"Lead #{lead_id} not found.")

        customer = db.query(Customer).filter(Customer.converted_from_lead == lead.id).first()
        if not customer and lead.phone:
            customer = db.query(Customer).filter(Customer.phone == lead.phone).first()

        cust_id = customer.id if customer else None

        proformas = db.query(Quotation).filter(
            Quotation.doc_type == "proforma",
            or_(
                Quotation.lead_id == lead.id,
                (Quotation.customer_id == cust_id) if cust_id else False
            ),
            Quotation.status != "cancelled"
        ).order_by(desc(Quotation.created_at)).all()

        results = []
        for p in proformas:
            parsed = WorkflowService.parse_proforma_purchased_products(p)
            issue_formatted = p.issue_date.strftime("%d/%m/%Y") if p.issue_date else p.created_at.strftime("%d/%m/%Y")
            results.append({
                "id": p.id,
                "doc_number": p.doc_number,
                "issue_date": p.issue_date.isoformat() if p.issue_date else p.created_at.isoformat(),
                "issue_date_formatted": issue_formatted,
                "customer_name": p.customer_name or lead.name,
                "company_name": p.company_name or lead.company or "",
                "phone": p.phone or lead.phone or "",
                "email": p.email or lead.email or "",
                "status": p.status,
                "payment_status": normalize_payment_status(p.payment_status),
                "amount_paid": float(p.amount_paid or 0.0),
                "subtotal": float(p.subtotal or 0.0),
                "tax_total": float(p.tax_total or 0.0),
                "grand_total": float(p.grand_total or 0.0),
                "product_summary": parsed["product_summary"],
                "product_category": parsed["product_category"],
                "selected_bundle": parsed["selected_bundle"],
                "bundle_name": parsed["bundle_name"],
                "licence_count": parsed["licence_count"],
                "biometric_device_count": parsed["biometric_device_count"],
                "purchased_products": parsed["purchased_products"],
                "addons": parsed["addons"],
                "line_items": p.line_items or [],
                "pdf_url": p.pdf_url
            })
        return results

    @staticmethod
    def complete_deal_won_workflow(
        db: Session,
        lead_id: int,
        won_data: Dict[str, Any],
        current_user: User
    ) -> Dict[str, Any]:
        """
        Executes the Proforma-Driven Deal WON Handoff workflow:
        1. Validates that a Proforma Invoice is selected and belongs to the customer/deal.
        2. Parses purchased products, bundle, add-ons, and licence count from the proforma.
        3. Preserves exact Customer ID, Lead ID, Deal ID without creating duplicates.
        4. Sets default deal amount from proforma, recording any adjustments and reasons.
        5. Preserves payment status and payment records.
        6. Creates or updates the Finance handoff snapshot only. The Support
           handoff is created later by the explicit Convert to Support action.
        7. Records timeline & audit events with IST timestamp.

        Won is a Sales-only milestone. It deliberately leaves the Support handoff
        unassigned and does not notify Support. A Support Manager/Executive can
        only be assigned after an explicit Converted to Support transition.
        """
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise ValueError(f"Lead #{lead_id} not found.")

        old_status = lead.status

        # Won never auto-assigns Support. Existing handoff assignment (if any)
        # is preserved; a new handoff is created unassigned.
        manager_emp_id = None
        manager_name = None
        manager_user_id = None

        # 1. Ensure Customer record exists with converted_from_lead = lead.id (Same Customer ID)
        customer = db.query(Customer).filter(Customer.converted_from_lead == lead.id).first()
        if not customer and lead.phone:
            customer = db.query(Customer).filter(Customer.phone == lead.phone).first()

        if not customer:
            customer = Customer(
                company_name=lead.company or lead.name,
                contact_name=lead.name,
                phone=lead.phone or "",
                email=lead.email,
                location=lead.location or lead.city,
                converted_from_lead=lead.id,
                created_at=datetime.utcnow()
            )
            db.add(customer)
            db.commit()
            db.refresh(customer)

        # 2. Validate Proforma Invoice selection
        proforma_id = won_data.get("proforma_id")
        proforma = None
        if proforma_id:
            try:
                proforma = db.query(Quotation).filter(
                    Quotation.id == int(proforma_id),
                    Quotation.doc_type == "proforma"
                ).first()
            except (ValueError, TypeError):
                proforma = None

        if not proforma:
            # Check if an existing proforma exists for this lead
            proforma = db.query(Quotation).filter(
                Quotation.lead_id == lead.id,
                Quotation.doc_type == "proforma"
            ).order_by(desc(Quotation.created_at)).first()

        if not proforma and customer:
            proforma = db.query(Quotation).filter(
                Quotation.customer_id == customer.id,
                Quotation.doc_type == "proforma"
            ).order_by(desc(Quotation.created_at)).first()

        if not proforma:
            # Auto-generate a standard Proforma Invoice for this lead so deal close succeeds seamlessly
            deal_amt = float(won_data.get("total_deal_amount") or lead.quotetask_quotation_amount or 0.0)
            if deal_amt <= 0:
                deal_amt = 50000.0
            prod_summary = won_data.get("product_service") or lead.requirement_notes or "WAHRMS Business Solution"
            proforma = Quotation(
                lead_id=lead.id,
                customer_id=customer.id if customer else None,
                doc_type="proforma",
                doc_number=f"PI-{datetime.utcnow().strftime('%y%m')}-{lead.id:04d}",
                status="issued",
                payment_status=normalize_payment_status(won_data.get("payment_status")),
                customer_name=lead.name,
                company_name=lead.company,
                phone=lead.phone,
                email=lead.email,
                grand_total=deal_amt,
                notes=prod_summary,
                product_category=won_data.get("product_category") or "WAHRMS",
                line_items=[
                    {
                        "description": prod_summary,
                        "qty": int(won_data.get("customer_users_count") or 1),
                        "rate": deal_amt,
                        "amount": deal_amt
                    }
                ],
                # Proforma Invoices do not carry Terms & Conditions.
                terms_and_conditions="",
                created_at=datetime.utcnow()
            )
            db.add(proforma)
            db.commit()
            db.refresh(proforma)

        # Ensure proforma belongs to this deal / customer
        is_owner = (proforma.lead_id == lead.id) or (customer and proforma.customer_id == customer.id)
        if not is_owner:
            raise ValueError(f"Selected Proforma Invoice #{proforma.doc_number} does not belong to Lead #{lead.id} or Customer #{customer.id}.")

        # 3. Parse proforma products, bundles, licences & add-ons
        parsed_proforma = WorkflowService.parse_proforma_purchased_products(proforma)

        proforma_amount = float(proforma.grand_total or 0.0)
        total_deal_amount = won_data.get("total_deal_amount")
        if total_deal_amount is None:
            total_deal_amount = proforma_amount
        else:
            total_deal_amount = float(total_deal_amount)

        deal_adjustment_reason = won_data.get("deal_adjustment_reason")
        if abs(total_deal_amount - proforma_amount) > 0.01 and not deal_adjustment_reason:
            deal_adjustment_reason = f"Adjusted from proforma total of Rs. {proforma_amount:,.2f}"

        # Payment status preservation. Proformas store lower-case values such
        # as "unpaid", so normalise before it reaches the Finance workflow.
        payment_status = normalize_payment_status(
            won_data.get("payment_status") or proforma.payment_status
        )
        payment_amount = won_data.get("payment_amount")
        paid_amount = float(payment_amount if payment_amount is not None else (proforma.amount_paid if proforma.amount_paid is not None else (total_deal_amount if payment_status == PAYMENT_STATUS_PAID else 0.0)))

        # Employee user licence count
        customer_users_count = int(won_data.get("customer_users_count") or parsed_proforma.get("licence_count") or 1)
        biometric_device_count = int(won_data.get("biometric_device_count") or parsed_proforma.get("biometric_device_count") or 0)
        product_service = won_data.get("product_service") or parsed_proforma.get("product_summary") or "WAHRMS Business Solution"
        selected_bundle = won_data.get("selected_bundle") or parsed_proforma.get("selected_bundle")
        product_category = won_data.get("product_category") or parsed_proforma.get("product_category") or "WAHRMS"
        purchased_products = won_data.get("purchased_products") or parsed_proforma.get("purchased_products") or proforma.line_items or []
        addons_summary = won_data.get("addons_summary") or parsed_proforma.get("addons") or []

        proforma_number = proforma.doc_number
        proforma_url = proforma.pdf_url

        # Ensure proforma is linked to lead and customer
        if not proforma.customer_id:
            proforma.customer_id = customer.id
        if not proforma.lead_id:
            proforma.lead_id = lead.id
        db.commit()

        # Sales employee attribution
        sales_emp = lead.assigned_employee
        sales_emp_id = sales_emp.id if sales_emp else lead.assigned_to
        sales_emp_name = sales_emp.name if sales_emp else (current_user.username or "Sales Rep")

        # IST Date & Time
        ist_tz = timezone(timedelta(hours=5, minutes=30))
        now_utc = datetime.utcnow()
        now_ist = datetime.now(ist_tz)
        ist_str = now_ist.strftime("%d %b %Y, %I:%M %p")

        # 4. Update Lead status to WON
        lead.status = "WON"
        lead.quotetask_quotation_status = payment_status
        lead.quotetask_quotation_number = proforma_number
        lead.quotetask_quotation_amount = total_deal_amount

        # 5. Trigger / update Finance Handoff with Proforma snapshot
        finance_handoff = db.query(FinanceHandoff).filter(FinanceHandoff.lead_id == lead.id).first()
        if not finance_handoff:
            finance_handoff = FinanceHandoff(
                lead_id=lead.id,
                customer_id=customer.id,
                quotation_id=proforma.id,
                quotation_number=proforma_number,
                quotation_url=proforma_url,
                proforma_id=proforma.id,
                proforma_number=proforma_number,
                selected_bundle=selected_bundle,
                product_category=product_category,
                licence_count=customer_users_count,
                addons_summary=addons_summary,
                biometric_device_count=biometric_device_count,
                deal_adjustment_reason=deal_adjustment_reason,
                customer_name=lead.name,
                company_name=lead.company or customer.company_name,
                phone=lead.phone,
                email=lead.email,
                address=lead.location or lead.city,
                sales_employee_id=sales_emp_id,
                sales_employee_name=sales_emp_name,
                products_services=purchased_products,
                final_amount=total_deal_amount,
                paid_amount=paid_amount,
                status=FINANCE_STATUS_PAID if payment_status == PAYMENT_STATUS_PAID else FINANCE_STATUS_PENDING,
                payment_status=payment_status,
                finance_verification_status=(
                    FINANCE_VERIFICATION_VERIFIED
                    if payment_status == PAYMENT_STATUS_PAID
                    else FINANCE_VERIFICATION_AWAITING_PAYMENT
                ),
                support_conversion_status=(
                    SUPPORT_CONVERSION_READY
                    if payment_status == PAYMENT_STATUS_PAID
                    else SUPPORT_CONVERSION_PENDING
                ),
                submitted_at=now_utc,
                customer_requirements=won_data.get("customer_requirements") or lead.requirement_notes,
                created_at=now_utc
            )
            db.add(finance_handoff)
        else:
            finance_handoff.quotation_id = proforma.id
            finance_handoff.quotation_number = proforma_number
            finance_handoff.quotation_url = proforma_url
            finance_handoff.proforma_id = proforma.id
            finance_handoff.proforma_number = proforma_number
            finance_handoff.selected_bundle = selected_bundle
            finance_handoff.product_category = product_category
            finance_handoff.licence_count = customer_users_count
            finance_handoff.addons_summary = addons_summary
            finance_handoff.biometric_device_count = biometric_device_count
            finance_handoff.deal_adjustment_reason = deal_adjustment_reason
            finance_handoff.products_services = purchased_products
            finance_handoff.final_amount = total_deal_amount
            if normalize_finance_status(finance_handoff.status) == FINANCE_STATUS_PAID:
                finance_handoff.status = FINANCE_STATUS_PAID
                finance_handoff.payment_status = PAYMENT_STATUS_PAID
            elif payment_status == PAYMENT_STATUS_PAID:
                finance_handoff.status = FINANCE_STATUS_PAID
                finance_handoff.payment_status = PAYMENT_STATUS_PAID
                finance_handoff.paid_amount = paid_amount
            else:
                finance_handoff.status = FINANCE_STATUS_PENDING
                finance_handoff.payment_status = payment_status
            if (
                normalize_finance_status(finance_handoff.status)
                == FINANCE_STATUS_PAID
            ):
                finance_handoff.finance_verification_status = (
                    FINANCE_VERIFICATION_VERIFIED
                )
                finance_handoff.support_conversion_status = SUPPORT_CONVERSION_READY
            elif not finance_handoff.finance_verification_status:
                finance_handoff.finance_verification_status = (
                    FINANCE_VERIFICATION_AWAITING_PAYMENT
                )
            if not finance_handoff.support_conversion_status:
                finance_handoff.support_conversion_status = SUPPORT_CONVERSION_PENDING
            if not finance_handoff.submitted_at:
                finance_handoff.submitted_at = now_utc
        db.commit()
        db.refresh(finance_handoff)

        # A WON deal marked paid creates the active customer contract. When
        # the payment is still pending, Finance confirmation creates it later.
        FinanceService.ensure_subscription_for_handoff(
            db,
            finance_handoff,
            performed_by_id=current_user.id,
            commit=False,
        )
        db.commit()

        # 6. Won is a Sales milestone. No Support handoff is created here: the
        # customer enters the Support queue only when Sales explicitly performs
        # Convert to Support. An existing legacy handoff is left untouched so a
        # repeated Won update cannot erase a later Support lifecycle.
        support_handoff = (
            db.query(SupportHandoff)
            .filter(
                or_(
                    SupportHandoff.lead_id == lead.id,
                    SupportHandoff.finance_handoff_id == finance_handoff.id,
                )
            )
            .order_by(desc(SupportHandoff.id))
            .first()
        )
        support_handoff_id = support_handoff.id if support_handoff else None

        db.commit()

        # 7. Audit and Timeline events
        cur_emp = db.query(Employee).filter(Employee.user_id == current_user.id).first()
        cur_emp_id = cur_emp.id if cur_emp else None

        # Activity log
        activity = LeadActivity(
            lead_id=lead.id,
            customer_id=customer.id,
            employee_id=cur_emp_id or sales_emp_id,
            performed_by=cur_emp_id,
            activity_type="DEAL_WON",
            description=f"Deal WON from Proforma #{proforma_number} on {ist_str}. Awaiting explicit conversion to Support."
        )
        db.add(activity)

        # Timeline event
        timeline_event = WorkflowTimelineEvent(
            lead_id=lead.id,
            customer_id=customer.id,
            stage="SALES",
            previous_status=old_status,
            new_status="WON",
            performed_by_id=current_user.id,
            performed_by_name=current_user.username,
            role=current_user.role,
            title=f"Deal WON from Proforma #{proforma_number}",
            description=f"Deal #{lead.id} closed WON using Proforma #{proforma_number}. Product: {product_service}, Licences: {customer_users_count} users, Amount: ₹{total_deal_amount:,.2f}, Payment: {payment_status}. Support remains unassigned until conversion."
        )
        db.add(timeline_event)

        # System Audit Log
        from models.audit_log import AuditLog
        audit = AuditLog(
            user_id=current_user.id,
            username=current_user.username,
            action="DEAL_WON",
            entity_type="LEAD",
            entity_id=str(lead.id),
            details=f"Deal WON from Proforma #{proforma_number} on {ist_str}. Support assignment pending explicit conversion."
        )
        db.add(audit)
        db.commit()

        return {
            "success": True,
            "lead_id": lead.id,
            "customer_id": customer.id,
            "deal_id": lead.id,
            "support_handoff_id": support_handoff_id,
            "support_manager_name": None,
            "converted_to_support": False,
            "proforma_number": proforma_number,
            "total_deal_amount": total_deal_amount,
            "customer_users_count": customer_users_count,
            "payment_status": payment_status,
            "won_at": ist_str
        }

    @staticmethod
    def convert_to_support(
        db: Session,
        lead_id: int,
        current_user: User,
        note: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Explicitly converts a WON Sales deal into the Support onboarding queue.

        This is the only transition that enables post-conversion Support
        assignment. It never creates a new Support Manager/Executive
        assignment; a Support Executive pre-allocated during the trial is
        carried into the handoff so the customer keeps its owner. Duplicate
        conversions are rejected and the converter is recorded on
        LeadStatusHistory, the workflow timeline and the audit log.
        """
        from services.hierarchy_service import (
            normalize_role,
            ROLE_ADMIN,
            ROLE_SALES_MANAGER,
            ROLE_SALES_LEAD,
            ROLE_SALES_EXECUTIVE,
            get_team_employee_ids_from_user,
        )

        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise ValueError(f"Lead #{lead_id} not found.")

        if is_converted_to_support_status(lead.status):
            raise ValueError("This deal has already been converted to Support.")

        if not is_won_status(lead.status):
            raise ValueError(
                "Only a WON deal can be converted to Support. Mark the deal WON first."
            )

        finance_handoff = (
            db.query(FinanceHandoff)
            .filter(FinanceHandoff.lead_id == lead.id)
            .order_by(desc(FinanceHandoff.id))
            .first()
        )
        if not finance_handoff:
            raise ValueError(
                "Payment has not been confirmed by Finance. "
                "Convert to Support is blocked until Finance confirms the payment."
            )

        verification = normalize_finance_verification_status(
            finance_handoff.finance_verification_status
        )
        payment_status = normalize_payment_status(finance_handoff.payment_status)
        if (
            verification != FINANCE_VERIFICATION_VERIFIED
            or payment_status != PAYMENT_STATUS_PAID
        ):
            raise ValueError(
                "Payment has not been fully confirmed by Finance. "
                "Convert to Support is blocked until the full payment is verified."
            )

        proforma = None
        if finance_handoff.proforma_id:
            proforma = (
                db.query(Quotation)
                .filter(Quotation.id == finance_handoff.proforma_id)
                .first()
            )
        if not proforma and finance_handoff.proforma_number:
            proforma = (
                db.query(Quotation)
                .filter(
                    Quotation.doc_number == finance_handoff.proforma_number,
                    Quotation.doc_type == "proforma",
                )
                .first()
            )

        final_amount = float(finance_handoff.final_amount or 0.0)
        if proforma and float(proforma.grand_total or 0.0) > 0:
            final_amount = float(proforma.grand_total or 0.0)
        paid_amount = float(finance_handoff.paid_amount or 0.0)
        if final_amount > 0 and paid_amount < final_amount - 0.01:
            raise ValueError(
                "Only a fully paid deal can be converted to Support. "
                f"Outstanding balance: Rs. {final_amount - paid_amount:,.2f}."
            )

        role = normalize_role(current_user.role)
        emp = db.query(Employee).filter(Employee.user_id == current_user.id).first()
        if role == ROLE_ADMIN:
            pass
        elif role in (ROLE_SALES_MANAGER, ROLE_SALES_LEAD):
            team_ids = get_team_employee_ids_from_user(current_user, db)
            if role == ROLE_SALES_LEAD:
                # A Sales Lead is strictly limited to leads assigned to their
                # own team; unassigned Sales leads stay with Admin/Manager.
                if not lead.assigned_to or lead.assigned_to not in team_ids:
                    raise PermissionError(
                        "Only the responsible Sales team or an Admin can convert "
                        "this WON deal to Support."
                    )
            elif lead.assigned_to and lead.assigned_to not in team_ids:
                raise PermissionError(
                    "Only the responsible Sales team or an Admin can convert "
                    "this WON deal to Support."
                )
        elif role == ROLE_SALES_EXECUTIVE:
            if not emp or lead.assigned_to != emp.id:
                raise PermissionError(
                    "Only the responsible Sales owner or an authorised Sales "
                    "Manager can convert this WON deal to Support."
                )
        else:
            raise PermissionError(
                "Only authorised Sales users and Sales Managers can convert a "
                "won deal to Support."
            )

        old_status = lead.status
        now_utc = datetime.utcnow()
        emp_id = emp.id if emp else None

        customer = None
        if finance_handoff.customer_id:
            customer = (
                db.query(Customer)
                .filter(Customer.id == finance_handoff.customer_id)
                .first()
            )
        if not customer:
            customer = (
                db.query(Customer)
                .filter(Customer.converted_from_lead == lead.id)
                .first()
            )
        if not customer and lead.phone:
            customer = db.query(Customer).filter(Customer.phone == lead.phone).first()
        if not customer:
            customer = Customer(
                company_name=lead.company or lead.name,
                contact_name=lead.name,
                phone=lead.phone or "",
                email=lead.email,
                location=lead.location or lead.city,
                converted_from_lead=lead.id,
                created_at=now_utc,
            )
            db.add(customer)
            db.flush()

        support_handoff = (
            db.query(SupportHandoff)
            .filter(SupportHandoff.lead_id == lead.id)
            .order_by(desc(SupportHandoff.id))
            .first()
        )

        total_deal_amount = float(
            finance_handoff.final_amount
            or (proforma.grand_total if proforma else 0.0)
            or paid_amount
        )
        product_service = (
            finance_handoff.selected_bundle
            or finance_handoff.product_category
            or lead.requirement_notes
            or "Support & Services"
        )
        purchased_products = (
            finance_handoff.products_services
            or (proforma.line_items if proforma else None)
        )
        quotation_number = (
            (proforma.source_quotation_number if proforma else None)
            or finance_handoff.quotation_number
            or (proforma.doc_number if proforma else None)
        )
        quotation_url = finance_handoff.quotation_url or (
            proforma.pdf_url if proforma else None
        )
        sales_employee_id = finance_handoff.sales_employee_id or lead.assigned_to
        sales_employee_name = finance_handoff.sales_employee_name or (
            lead.assigned_employee.name if lead.assigned_employee else None
        )
        won_at = lead.updated_at or finance_handoff.confirmed_at or now_utc

        if not support_handoff:
            support_handoff = SupportHandoff(
                finance_handoff_id=finance_handoff.id,
                lead_id=lead.id,
                customer_id=customer.id,
                deal_id=lead.id,
                customer_name=finance_handoff.customer_name or lead.name,
                company_name=(
                    finance_handoff.company_name
                    or lead.company
                    or customer.company_name
                ),
                phone=finance_handoff.phone or lead.phone,
                email=finance_handoff.email or lead.email,
                product_service=product_service,
                total_deal_amount=total_deal_amount,
                purchased_products=purchased_products,
                quotation_number=quotation_number,
                quotation_url=quotation_url,
                proforma_id=finance_handoff.proforma_id,
                proforma_number=finance_handoff.proforma_number,
                selected_bundle=finance_handoff.selected_bundle,
                product_category=finance_handoff.product_category,
                addons_summary=finance_handoff.addons_summary,
                biometric_device_count=finance_handoff.biometric_device_count or 0,
                deal_adjustment_reason=finance_handoff.deal_adjustment_reason,
                invoice_number=finance_handoff.invoice_number,
                paid_amount=paid_amount,
                payment_status=PAYMENT_STATUS_PAID,
                payment_date=finance_handoff.payment_date,
                sales_employee_id=sales_employee_id,
                sales_employee_name=sales_employee_name,
                customer_requirements=(
                    finance_handoff.customer_requirements
                    or lead.requirement_notes
                ),
                won_at=won_at,
                onboarding_status=SUPPORT_STATUS_NEW,
                created_at=now_utc,
            )
            db.add(support_handoff)
            db.flush()
        else:
            # Legacy rows may already exist from the old automatic handover.
            # Reuse them instead of creating a duplicate, and fill any missing
            # Finance/Proforma snapshot fields from the confirmed payment.
            if not support_handoff.finance_handoff_id:
                support_handoff.finance_handoff_id = finance_handoff.id
            support_handoff.customer_id = support_handoff.customer_id or customer.id
            support_handoff.deal_id = support_handoff.deal_id or lead.id
            support_handoff.customer_name = (
                support_handoff.customer_name
                or finance_handoff.customer_name
                or lead.name
            )
            support_handoff.company_name = (
                support_handoff.company_name
                or finance_handoff.company_name
                or lead.company
            )
            support_handoff.phone = support_handoff.phone or finance_handoff.phone or lead.phone
            support_handoff.email = support_handoff.email or finance_handoff.email or lead.email
            support_handoff.product_service = (
                support_handoff.product_service or product_service
            )
            support_handoff.total_deal_amount = (
                support_handoff.total_deal_amount or total_deal_amount
            )
            support_handoff.purchased_products = (
                support_handoff.purchased_products or purchased_products
            )
            support_handoff.quotation_number = (
                support_handoff.quotation_number or quotation_number
            )
            support_handoff.quotation_url = (
                support_handoff.quotation_url or quotation_url
            )
            support_handoff.proforma_id = (
                support_handoff.proforma_id or finance_handoff.proforma_id
            )
            support_handoff.proforma_number = (
                support_handoff.proforma_number or finance_handoff.proforma_number
            )
            support_handoff.selected_bundle = (
                support_handoff.selected_bundle or finance_handoff.selected_bundle
            )
            support_handoff.product_category = (
                support_handoff.product_category or finance_handoff.product_category
            )
            support_handoff.addons_summary = (
                support_handoff.addons_summary or finance_handoff.addons_summary
            )
            support_handoff.biometric_device_count = (
                support_handoff.biometric_device_count
                or finance_handoff.biometric_device_count
                or 0
            )
            support_handoff.deal_adjustment_reason = (
                support_handoff.deal_adjustment_reason
                or finance_handoff.deal_adjustment_reason
            )
            support_handoff.invoice_number = (
                support_handoff.invoice_number or finance_handoff.invoice_number
            )
            support_handoff.paid_amount = paid_amount
            support_handoff.payment_status = PAYMENT_STATUS_PAID
            support_handoff.payment_date = (
                support_handoff.payment_date or finance_handoff.payment_date
            )
            support_handoff.sales_employee_id = (
                support_handoff.sales_employee_id or sales_employee_id
            )
            support_handoff.sales_employee_name = (
                support_handoff.sales_employee_name or sales_employee_name
            )
            support_handoff.customer_requirements = (
                support_handoff.customer_requirements
                or finance_handoff.customer_requirements
                or lead.requirement_notes
            )
            support_handoff.won_at = support_handoff.won_at or won_at
            if not support_handoff.onboarding_status:
                support_handoff.onboarding_status = SUPPORT_STATUS_NEW

        if not support_handoff.purchase_snapshot:
            support_handoff.purchase_snapshot = build_purchase_snapshot(
                support_handoff, proforma, finance_handoff
            )

        # Keep the Support queue clean, but preserve a Support Executive that
        # was explicitly allocated during the trial. The active trial
        # assignment row is attached to the real handoff/customer and becomes
        # the authoritative post-conversion owner. A newer handoff assignment
        # made after Won always wins over the trial allocation.
        from services.hierarchy_service import (
            normalize_role,
            ROLE_SUPPORT_MANAGER,
        )
        from services.support_assignment_service import (
            get_active_assignment,
            resolve_employee_manager,
            resolve_trial_manager,
        )

        trial_assignment = get_active_assignment(db, lead.id)
        trial_exec = None
        if trial_assignment and trial_assignment.support_handoff_id is None:
            trial_exec = (
                db.query(Employee)
                .filter(Employee.id == trial_assignment.employee_id)
                .first()
            )
            if not trial_exec:
                trial_assignment.status = "ENDED"
                trial_assignment.ended_at = now_utc
                trial_assignment.end_reason = "EMPLOYEE_MISSING"
            elif (
                not support_handoff.assigned_agent_id
                or support_handoff.assigned_agent_id == trial_exec.id
            ):
                support_handoff.assigned_agent_id = trial_exec.id
                support_handoff.assigned_agent_name = trial_exec.name
                lead.support_employee_id = trial_exec.id
                trial_assignment.support_handoff_id = support_handoff.id
                trial_assignment.customer_id = customer.id
            else:
                # A Support Manager explicitly reassigned the handoff after
                # Won; that newer assignment supersedes the trial allocation.
                trial_assignment.status = "ENDED"
                trial_assignment.ended_at = now_utc
                trial_assignment.end_reason = "SUPERSEDED_BY_HANDOFF"
                lead.support_employee_id = support_handoff.assigned_agent_id
                trial_exec = None

        if not support_handoff.support_manager_id:
            trial_manager = resolve_trial_manager(db, lead)
            if (
                trial_manager
                and normalize_role(trial_manager.role) == ROLE_SUPPORT_MANAGER
            ):
                support_handoff.support_manager_id = trial_manager.id
                support_handoff.support_manager_name = trial_manager.name
            elif support_handoff.assigned_agent_id:
                owner_emp = (
                    db.query(Employee)
                    .filter(Employee.id == support_handoff.assigned_agent_id)
                    .first()
                )
                owner_manager = resolve_employee_manager(db, owner_emp)
                if owner_manager:
                    support_handoff.support_manager_id = owner_manager.id
                    support_handoff.support_manager_name = owner_manager.name

        lead.status = STATUS_CONVERTED_TO_SUPPORT
        lead.updated_at = now_utc

        if finance_handoff:
            finance_handoff.support_conversion_status = SUPPORT_CONVERSION_CONVERTED
            finance_handoff.updated_at = now_utc

        db.add(LeadStatusHistory(
            lead_id=lead.id,
            old_status=old_status,
            new_status=STATUS_CONVERTED_TO_SUPPORT,
            changed_by=emp_id,
            changed_at=now_utc,
        ))

        db.add(LeadActivity(
            lead_id=lead.id,
            customer_id=customer.id,
            employee_id=emp_id,
            performed_by=emp_id,
            activity_type="CONVERTED_TO_SUPPORT",
            description=(
                f"Deal converted from {old_status} to Converted to Support by "
                f"{current_user.username}."
                + (f" Note: {note}" if note else "")
            ),
        ))

        db.add(WorkflowTimelineEvent(
            lead_id=lead.id,
            customer_id=customer.id,
            stage="SALES",
            previous_status=old_status,
            new_status=STATUS_CONVERTED_TO_SUPPORT,
            performed_by_id=current_user.id,
            performed_by_name=current_user.username,
            role=current_user.role,
            title="Deal Converted to Support",
            description=(
                f"Deal #{lead.id} was explicitly converted to Support by "
                f"{current_user.username}. Support assignment is now enabled."
                + (f" Note: {note}" if note else "")
            ),
        ))

        db.add(AuditLog(
            user_id=current_user.id,
            username=current_user.username,
            action="CONVERT_TO_SUPPORT",
            entity_type="LEAD",
            entity_id=str(lead.id),
            details=(
                f"Lead #{lead.id} converted from {old_status} to "
                f"{STATUS_CONVERTED_TO_SUPPORT} by {current_user.username}."
                + (f" Note: {note}" if note else "")
            ),
        ))

        # The Sales action is complete: clear the persistent popup/notification
        # only after the handoff is committed with the rest of the transaction.
        mark_sales_conversion_notifications_completed(db, lead_id=lead.id)

        db.commit()
        db.refresh(lead)
        db.refresh(support_handoff)

        # Notify Sales and Support only after the conversion is committed.
        # The explicit owner/manager is notified once; role-wide fan-out is
        # used only when no Support owner exists yet, so nobody is notified
        # twice for the same conversion.
        if lead.assigned_to:
            sales_emp = (
                db.query(Employee).filter(Employee.id == lead.assigned_to).first()
            )
            if sales_emp and sales_emp.user_id:
                WorkflowService.notify_user(
                    db=db,
                    user_id=sales_emp.user_id,
                    title=f"Deal Converted to Support: {lead.name}",
                    message=(
                        f"Deal #{lead.id} ({lead.company or lead.name}) was "
                        f"converted to Support by {current_user.username}. "
                        "Support assignment is now enabled."
                    ),
                    notification_type="CONVERTED_TO_SUPPORT",
                    link_url=f"/leads?openLeadId={lead.id}",
                )

        support_recipients = set()
        for employee_id in (
            support_handoff.assigned_agent_id,
            support_handoff.support_manager_id,
        ):
            if not employee_id:
                continue
            support_emp = (
                db.query(Employee).filter(Employee.id == employee_id).first()
            )
            if support_emp and support_emp.user_id:
                support_recipients.add(support_emp.user_id)
                WorkflowService.notify_user(
                    db=db,
                    user_id=support_emp.user_id,
                    title=f"New Customer Converted to Support: {support_handoff.customer_name}",
                    message=(
                        f"{support_handoff.company_name or support_handoff.customer_name} "
                        f"(Deal #{lead.id}) is ready for onboarding. "
                        f"Proforma: {support_handoff.proforma_number or 'n/a'}."
                    ),
                    notification_type="SUPPORT_CONVERSION",
                    link_url=f"/support?onboarding_id={support_handoff.id}",
                )

        if not support_recipients:
            WorkflowService.notify_roles(
                db=db,
                roles=[
                    "SUPPORT",
                    "SUPPORT_MANAGER",
                    "SUPPORT_EXECUTIVE",
                    "ADMIN",
                ],
                title=f"New Customer Converted to Support: {support_handoff.customer_name}",
                message=(
                    f"{support_handoff.company_name or support_handoff.customer_name} "
                    f"(Deal #{lead.id}) is ready for onboarding. "
                    f"Proforma: {support_handoff.proforma_number or 'n/a'}."
                ),
                notification_type="SUPPORT_CONVERSION",
                link_url=f"/support?onboarding_id={support_handoff.id}",
            )

        return {
            "success": True,
            "lead_id": lead.id,
            "status": canonical_new_status(lead.status),
            "sales_status": canonical_new_status(lead.status),
            "support_handoff_id": support_handoff.id,
            "support_conversion_status": SUPPORT_CONVERSION_CONVERTED,
            "converted_to_support_at": now_utc.isoformat(),
            "converted_by": emp_id,
            "converted_by_name": emp.name if emp else current_user.username,
            "support_assigned": bool(support_handoff.assigned_agent_id),
            "support_assigned_to": support_handoff.assigned_agent_id,
            "support_assigned_to_name": support_handoff.assigned_agent_name,
        }

    @staticmethod
    def reassign_support_manager(
        db: Session,
        support_id: int,
        new_manager_id: int,
        current_user: User
    ) -> SupportHandoff:
        """
        Admin reassigns Support Manager for an onboarding ticket.
        """
        support = db.query(SupportHandoff).filter(SupportHandoff.id == support_id).first()
        if not support:
            raise ValueError("Support onboarding record not found.")

        new_emp = db.query(Employee).filter(Employee.id == new_manager_id, Employee.status == "ACTIVE").first()
        new_user = None
        if new_emp and new_emp.user_id:
            new_user = db.query(User).filter(User.id == new_emp.user_id).first()
        elif not new_emp:
            new_user = db.query(User).filter(User.id == new_manager_id, User.is_active == True).first()
            if new_user:
                new_emp = db.query(Employee).filter(Employee.user_id == new_user.id).first()

        if not new_emp and not new_user:
            raise ValueError("Invalid Support Manager selected.")

        new_manager_name = new_emp.name if new_emp else new_user.username
        new_manager_emp_id = new_emp.id if new_emp else None
        new_manager_user_id = new_user.id if new_user else (new_emp.user_id if new_emp else None)
        old_manager_name = support.support_manager_name or "Unassigned"

        support.support_manager_id = new_manager_emp_id
        support.support_manager_name = new_manager_name

        ist_tz = timezone(timedelta(hours=5, minutes=30))
        ist_str = datetime.now(ist_tz).strftime("%d %b %Y, %I:%M %p")

        # Timeline event
        timeline_event = WorkflowTimelineEvent(
            lead_id=support.lead_id,
            customer_id=support.customer_id,
            stage="SUPPORT",
            previous_status=old_manager_name,
            new_status=new_manager_name,
            performed_by_id=current_user.id,
            performed_by_name=current_user.username,
            role=current_user.role,
            title=f"Support Manager Reassigned – {new_manager_name}",
            description=f"Admin reassigned Support Manager from {old_manager_name} to {new_manager_name} on {ist_str}."
        )
        db.add(timeline_event)

        from models.audit_log import AuditLog
        audit = AuditLog(
            user_id=current_user.id,
            username=current_user.username,
            action="SUPPORT_MANAGER_REASSIGNED",
            entity_type="SUPPORT_HANDOFF",
            entity_id=str(support.id),
            details=f"Support Manager reassigned from {old_manager_name} to {new_manager_name} on {ist_str}."
        )
        db.add(audit)
        db.commit()
        db.refresh(support)

        if new_manager_user_id:
            WorkflowService.notify_user(
                db=db,
                user_id=new_manager_user_id,
                title=f"Onboarding Reassigned to You: {support.company_name or support.customer_name}",
                message=f"Deal #{support.deal_id or support.lead_id} ({support.product_service or 'Subscription'}) reassigned to you by {current_user.username}.",
                notification_type="SUPPORT_ASSIGNMENT",
                link_url=f"/support?onboarding_id={support.id}"
            )

        return support
