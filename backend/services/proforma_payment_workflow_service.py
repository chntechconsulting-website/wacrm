"""Proforma payment-mode selection and Finance verification workflow.

Sales chooses how a customer will pay a Proforma:

* ``ONLINE_LINK`` - a payment link is generated and the Lead becomes ``WON``
  only after the payment gateway webhook verifies a successful payment.
* ``BANK_TRANSFER`` - the request is submitted to Finance. Only an authorized
  Finance user may confirm the payment and move the Lead to ``WON``.

The existing ``FinanceHandoff``, ``SupportHandoff``, ``Payment``,
``WorkflowTimelineEvent``, ``LeadActivity`` and ``AuditLog`` tables are reused.
Nothing is committed until the whole operation succeeds.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from sqlalchemy import desc, or_
from sqlalchemy.orm import Session

from config import settings
from models.activity import LeadActivity
from models.audit_log import AuditLog
from models.customer import Customer
from models.employee import Employee
from models.lead import Lead
from models.notification import Notification
from models.quotation import Quotation
from models.user import User
from models.workflow import FinanceHandoff, SupportHandoff, WorkflowTimelineEvent
from services.permission_service import user_has_permission
from services.upsell_service import (
    is_sales_roster_employee,
    is_upsell_document,
    resolve_upsell_sales_employee,
    upsell_added_licences,
)
from utils.payment_mode import (
    FINANCE_VERIFICATION_AWAITING_PAYMENT,
    FINANCE_VERIFICATION_CLARIFICATION,
    FINANCE_VERIFICATION_PENDING,
    FINANCE_VERIFICATION_REJECTED,
    FINANCE_VERIFICATION_VERIFIED,
    PAYMENT_LINK_FAILED,
    PAYMENT_LINK_NOT_SENT,
    PAYMENT_LINK_SENT,
    PAYMENT_MODE_BANK_TRANSFER,
    PAYMENT_MODE_ONLINE_LINK,
    SUPPORT_CONVERSION_CONVERTED,
    SUPPORT_CONVERSION_PENDING,
    SUPPORT_CONVERSION_READY,
    finance_verification_label,
    normalize_finance_verification_status,
    normalize_payment_mode,
    normalize_support_conversion_status,
    payment_mode_label,
    require_payment_mode,
    support_conversion_label,
)
from utils.payment_status import (
    PAYMENT_STATUS_PAID,
    PAYMENT_STATUS_PENDING,
    normalize_payment_status,
)

logger = logging.getLogger("proforma_payment_workflow_service")

_ONLINE_MODE = PAYMENT_MODE_ONLINE_LINK
_BANK_MODE = PAYMENT_MODE_BANK_TRANSFER


class ProformaPaymentWorkflowError(ValueError):
    """Raised when the payment-mode workflow cannot proceed."""


class ProformaPaymentPermissionError(PermissionError):
    """Raised when the user is not allowed to perform the action."""


def _role(user: User) -> str:
    return str(getattr(user, "role", "") or "").strip().upper()


def _department(user: User) -> str:
    return str(getattr(user, "department", "") or "").strip().upper()


def is_support_actor(user: User) -> bool:
    role = _role(user)
    return (
        _department(user) == "SUPPORT"
        or role.startswith("SUPPORT")
        or role == "SUPPORT"
    )


def can_select_payment_mode(user: User, db: Session) -> bool:
    if not user or is_support_actor(user):
        return False
    role = _role(user)
    if role in {"ADMIN", "MANAGER", "SALES_MANAGER", "SALES_LEAD", "SALES_EXECUTIVE", "SALES", "EMPLOYEE"}:
        return True
    return user_has_permission(user, "leads", "edit", db)


def can_view_payment_details(user: User, db: Session) -> bool:
    if not user:
        return False
    if _role(user) == "META_REVIEWER":
        return False
    return (
        user_has_permission(user, "leads", "view", db)
        or user_has_permission(user, "payments", "view", db)
        or user_has_permission(user, "invoices", "view", db)
        or _role(user) in {"ADMIN", "FINANCE", "FINANCE_MANAGER", "FINANCE_EXECUTIVE"}
    )


def can_confirm_finance(user: User, db: Session) -> bool:
    if not user:
        return False
    return user_has_permission(user, "payments", "approve", db)


class ProformaPaymentWorkflowService:
    # ------------------------------------------------------------------
    # Resolution helpers
    # ------------------------------------------------------------------
    @staticmethod
    def resolve_lead(db: Session, lead_id: int) -> Lead:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise ProformaPaymentWorkflowError(f"Lead #{lead_id} not found.")
        return lead

    @staticmethod
    def find_customer(db: Session, lead: Lead) -> Optional[Customer]:
        customer = (
            db.query(Customer)
            .filter(Customer.converted_from_lead == lead.id)
            .first()
        )
        if not customer and lead.phone:
            customer = db.query(Customer).filter(Customer.phone == lead.phone).first()
        return customer

    @staticmethod
    def resolve_customer(db: Session, lead: Lead) -> Customer:
        customer = ProformaPaymentWorkflowService.find_customer(db, lead)
        if not customer:
            customer = Customer(
                company_name=lead.company or lead.name,
                contact_name=lead.name,
                phone=lead.phone or "",
                email=lead.email,
                location=lead.location or lead.city,
                converted_from_lead=lead.id,
                created_at=datetime.utcnow(),
            )
            db.add(customer)
            db.flush()
        return customer

    @staticmethod
    def resolve_proforma(
        db: Session,
        lead: Lead,
        customer: Optional[Customer] = None,
        proforma_id: Optional[int] = None,
    ) -> Quotation:
        if proforma_id is not None:
            try:
                proforma_id = int(proforma_id)
            except (TypeError, ValueError):
                raise ProformaPaymentWorkflowError("Invalid Proforma ID.")
            proforma = (
                db.query(Quotation)
                .filter(
                    Quotation.id == proforma_id,
                    Quotation.doc_type == "proforma",
                )
                .first()
            )
            if not proforma:
                raise ProformaPaymentWorkflowError(
                    f"Proforma #{proforma_id} not found."
                )
            owns = proforma.lead_id == lead.id or (
                customer is not None and proforma.customer_id == customer.id
            )
            if not owns:
                raise ProformaPaymentWorkflowError(
                    f"Proforma #{proforma.doc_number} does not belong to Lead #{lead.id}."
                )
            return proforma

        conditions = [Quotation.lead_id == lead.id]
        if customer is not None:
            conditions.append(Quotation.customer_id == customer.id)
        proforma = (
            db.query(Quotation)
            .filter(
                Quotation.doc_type == "proforma",
                Quotation.status != "cancelled",
                or_(*conditions),
            )
            .order_by(desc(Quotation.created_at), desc(Quotation.id))
            .first()
        )
        if not proforma:
            raise ProformaPaymentWorkflowError(
                "No Proforma Invoice exists for this lead. Create a Proforma first."
            )
        return proforma

    @staticmethod
    def find_handoff(
        db: Session, lead: Lead, proforma: Quotation
    ) -> Optional[FinanceHandoff]:
        handoff = (
            db.query(FinanceHandoff)
            .filter(FinanceHandoff.proforma_id == proforma.id)
            .order_by(desc(FinanceHandoff.id))
            .first()
        )
        if handoff:
            return handoff
        # Legacy lead-level handoffs belong to the original purchase. An upsell
        # Proforma must always get its own independent handoff so Finance
        # activation, invoices and ERP sync never touch the parent purchase.
        if is_upsell_document(proforma):
            return None
        handoff = (
            db.query(FinanceHandoff)
            .filter(
                FinanceHandoff.lead_id == lead.id,
                FinanceHandoff.proforma_id.is_(None),
            )
            .order_by(desc(FinanceHandoff.id))
            .first()
        )
        if handoff:
            return handoff
        # Never reuse a handoff that belongs to a different Proforma.
        return None

    @staticmethod
    def has_submitted_payment_details(handoff: Optional[FinanceHandoff]) -> bool:
        """True when Sales already submitted a mode/link/reference.

        Legacy handoffs may have ``payment_mode`` populated without a recorded
        submission. Only a submitted link or reference locks the form, so those
        older records can still complete the new payment flow.
        """
        if not handoff:
            return False
        return bool(
            handoff.submitted_at
            or handoff.bank_reference
            or handoff.payment_reference
            or handoff.payment_link
        )

    @classmethod
    def _ensure_handoff(
        cls,
        db: Session,
        lead: Lead,
        customer: Customer,
        proforma: Quotation,
    ) -> FinanceHandoff:
        is_upsell = is_upsell_document(proforma)
        handoff = cls.find_handoff(db, lead, proforma)
        if handoff:
            if not handoff.proforma_id:
                # This legacy handoff was created before the Proforma was
                # linked. The selected Proforma is the financial source of
                # truth, so sync the amount Finance will verify against it.
                handoff.proforma_id = proforma.id
                handoff.proforma_number = proforma.doc_number
                handoff.final_amount = float(proforma.grand_total or 0.0)
                handoff.paid_amount = float(proforma.amount_paid or 0.0)
            if is_upsell:
                # Upsells always reference their own Proforma, never the
                # parent/source quotation, and carry only the added licences.
                handoff.quotation_id = proforma.id
                handoff.quotation_number = proforma.doc_number
                handoff.proforma_id = proforma.id
                handoff.proforma_number = proforma.doc_number
                handoff.licence_count = upsell_added_licences(proforma)
                handoff.customer_id = customer.id
                if (
                    not handoff.sales_employee_id
                    or not is_sales_roster_employee(
                        db, handoff.sales_employee_id
                    )
                ):
                    resolved_sales = resolve_upsell_sales_employee(
                        db, proforma, lead=lead
                    )
                    if resolved_sales is not None:
                        handoff.sales_employee_id = resolved_sales.id
                        handoff.sales_employee_name = resolved_sales.name
            if not handoff.customer_id:
                handoff.customer_id = customer.id
            return handoff

        if is_upsell:
            resolved_sales = resolve_upsell_sales_employee(
                db, proforma, lead=lead
            )
            sales_employee_id = (
                resolved_sales.id if resolved_sales is not None else None
            )
            sales_employee_name = (
                resolved_sales.name if resolved_sales is not None else None
            )
            # Prefer the linked customer's/Proforma's snapshot over lead data
            # so the upsell handoff matches the existing customer record.
            handoff_customer_name = (
                proforma.customer_name
                or customer.contact_name
                or lead.name
                or customer.company_name
            )
            handoff_company_name = (
                proforma.company_name
                or customer.company_name
                or lead.company
            )
            handoff_phone = proforma.phone or customer.phone or lead.phone
            handoff_email = proforma.email or customer.email or lead.email
            handoff_address = (
                proforma.address
                or customer.location
                or lead.location
                or lead.city
            )
        else:
            sales_emp = (
                db.query(Employee)
                .filter(Employee.id == lead.assigned_to)
                .first()
                if lead.assigned_to
                else None
            )
            sales_employee_id = lead.assigned_to
            sales_employee_name = sales_emp.name if sales_emp else None
            handoff_customer_name = lead.name
            handoff_company_name = lead.company or customer.company_name
            handoff_phone = lead.phone
            handoff_email = lead.email
            handoff_address = lead.location or lead.city
        handoff = FinanceHandoff(
            lead_id=lead.id,
            customer_id=customer.id,
            quotation_id=(
                proforma.id
                if is_upsell
                else (proforma.source_quotation_id or proforma.id)
            ),
            quotation_number=proforma.doc_number,
            quotation_url=proforma.pdf_url,
            proforma_id=proforma.id,
            proforma_number=proforma.doc_number,
            selected_bundle=proforma.selected_bundle,
            product_category=proforma.product_category,
            licence_count=(
                upsell_added_licences(proforma) if is_upsell else None
            ),
            customer_name=handoff_customer_name,
            company_name=handoff_company_name,
            phone=handoff_phone,
            email=handoff_email,
            address=handoff_address,
            sales_employee_id=sales_employee_id,
            sales_employee_name=sales_employee_name,
            products_services=proforma.line_items or [],
            final_amount=float(proforma.grand_total or 0.0),
            paid_amount=float(proforma.amount_paid or 0.0),
            status="PAYMENT_PENDING",
            payment_status=PAYMENT_STATUS_PENDING,
            customer_requirements=lead.requirement_notes,
            finance_verification_status=FINANCE_VERIFICATION_AWAITING_PAYMENT,
            support_conversion_status=SUPPORT_CONVERSION_PENDING,
            created_at=datetime.utcnow(),
        )
        db.add(handoff)
        db.flush()
        return handoff

    # ------------------------------------------------------------------
    # Notification helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _add_notification(
        db: Session,
        user_id: Optional[int],
        *,
        title: str,
        message: str,
        notification_type: str,
        link_url: Optional[str],
        now: datetime,
    ) -> None:
        if not user_id:
            return
        exists = (
            db.query(Notification.id)
            .filter(
                Notification.user_id == user_id,
                Notification.title == title[:150],
                Notification.message == message,
                Notification.notification_type == notification_type,
            )
            .first()
        )
        if exists:
            return
        db.add(
            Notification(
                user_id=user_id,
                title=title[:150],
                message=message,
                notification_type=notification_type,
                link_url=(link_url or "")[:255] or None,
                is_read=False,
                created_at=now,
            )
        )

    @staticmethod
    def _users_for_roles(
        db: Session, roles: List[str], department: Optional[str] = None
    ) -> List[User]:
        query = db.query(User).filter(
            User.is_active == True,  # noqa: E712 - SQLAlchemy expression
        )
        if department:
            from sqlalchemy import or_ as _or

            query = query.filter(
                _or(
                    User.role.in_(roles),
                    User.department == department,
                )
            )
        else:
            query = query.filter(User.role.in_(roles))
        return query.all()

    @staticmethod
    def _sales_user_id(db: Session, lead: Lead) -> Optional[int]:
        if not lead.assigned_to:
            return None
        employee = db.query(Employee).filter(Employee.id == lead.assigned_to).first()
        return employee.user_id if employee else None

    @classmethod
    def _notify_sales(
        cls,
        db: Session,
        lead: Lead,
        *,
        title: str,
        message: str,
        notification_type: str,
        now: datetime,
    ) -> None:
        cls._add_notification(
            db,
            cls._sales_user_id(db, lead),
            title=title,
            message=message,
            notification_type=notification_type,
            link_url=f"/leads?openLeadId={lead.id}",
            now=now,
        )

    @classmethod
    def _notify_finance(
        cls,
        db: Session,
        *,
        title: str,
        message: str,
        notification_type: str,
        link_url: str,
        now: datetime,
    ) -> None:
        for user in cls._users_for_roles(
            db,
            ["FINANCE", "FINANCE_MANAGER", "FINANCE_EXECUTIVE", "ACCOUNTS"],
            "FINANCE",
        ):
            cls._add_notification(
                db,
                user.id,
                title=title,
                message=message,
                notification_type=notification_type,
                link_url=link_url,
                now=now,
            )

    # ------------------------------------------------------------------
    # Audit helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _add_activity(
        db: Session,
        lead: Lead,
        customer: Customer,
        *,
        activity_type: str,
        description: str,
        user: User,
        now: datetime,
        related_type: str = "PROFORMA",
        related_id: Optional[int] = None,
    ) -> None:
        employee = db.query(Employee).filter(Employee.user_id == user.id).first()
        db.add(
            LeadActivity(
                lead_id=lead.id,
                customer_id=customer.id,
                employee_id=employee.id if employee else None,
                performed_by=employee.id if employee else None,
                activity_type=activity_type,
                related_entity_type=related_type,
                related_entity_id=related_id,
                department="SALES",
                description=description,
                created_at=now,
            )
        )

    @staticmethod
    def _add_timeline(
        db: Session,
        lead: Lead,
        customer: Customer,
        *,
        stage: str,
        previous_status: Optional[str],
        new_status: str,
        title: str,
        description: str,
        user: Optional[User],
        now: datetime,
    ) -> None:
        db.add(
            WorkflowTimelineEvent(
                lead_id=lead.id,
                customer_id=customer.id,
                stage=stage,
                previous_status=previous_status,
                new_status=new_status,
                performed_by_id=user.id if user else None,
                performed_by_name=user.username if user else "SYSTEM",
                role=user.role if user else "SYSTEM",
                title=title[:150],
                description=description,
                created_at=now,
            )
        )

    @staticmethod
    def _add_audit(
        db: Session,
        user: User,
        *,
        action: str,
        entity_type: str,
        entity_id: str,
        details: str,
        now: datetime,
    ) -> None:
        db.add(
            AuditLog(
                user_id=user.id if user else None,
                username=user.username if user else "SYSTEM",
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                details=details,
                created_at=now,
            )
        )

    # ------------------------------------------------------------------
    # Payment link
    # ------------------------------------------------------------------
    @staticmethod
    def build_payment_link(proforma: Quotation) -> str:
        """Build the customer-facing payment link.

        ``PROFORMA_PAYMENT_LINK_BASE`` can point at the gateway's hosted payment
        page. When it is not configured the public Proforma download page is
        used so the Sales team always has a usable document link to send.
        """
        configured_base = (os.getenv("PROFORMA_PAYMENT_LINK_BASE") or "").strip()
        identifier = (
            proforma.external_proforma_id
            or proforma.doc_number
            or str(proforma.id)
        )
        if configured_base:
            return (
                f"{configured_base.rstrip('/')}/"
                f"{quote(str(identifier), safe='')}"
            )

        public_base = (settings.PUBLIC_BASE_URL or "").rstrip("/")
        if proforma.pdf_url:
            path = proforma.pdf_url if proforma.pdf_url.startswith("/") else f"/{proforma.pdf_url}"
            return f"{public_base}{path}"
        return f"{public_base}/api/integrations/waquote/proforma/{proforma.id}/download"

    @staticmethod
    def _try_send_payment_link(
        db: Session,
        lead: Lead,
        proforma: Quotation,
        payment_link: str,
        user: User,
    ) -> Tuple[bool, Optional[str]]:
        """Send the link through the existing WhatsApp integration if configured.

        A messaging failure never blocks the CRM workflow. The link remains
        visible in the Sales drawer and can be copied and sent manually.
        """
        try:
            from integrations.whatsapp.config import WhatsAppConfig

            if not WhatsAppConfig.is_configured():
                return False, "WhatsApp integration is not configured."

            from integrations.whatsapp.schemas import SendMessageRequest
            from integrations.whatsapp.service import WhatsAppService

            body = (
                f"Hello {lead.name}, your Proforma Invoice "
                f"#{proforma.doc_number} for Rs. "
                f"{float(proforma.grand_total or 0.0):,.2f} is ready. "
                f"Pay securely here: {payment_link}"
            )
            request = SendMessageRequest(
                phone=lead.phone,
                lead_id=lead.id,
                message_type="TEXT",
                body=body,
            )
            employee = (
                db.query(Employee).filter(Employee.user_id == user.id).first()
                if user
                else None
            )
            result = WhatsAppService.send_outbound_message(
                db=db, req=request, sender_employee=employee
            )
            return bool(result.get("success")), result.get("error")
        except Exception as exc:  # pragma: no cover - integration guard
            logger.warning("Could not send Proforma payment link: %s", exc)
            return False, str(exc)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    @classmethod
    def notify_proforma_created(
        cls,
        db: Session,
        proforma: Quotation,
        current_user: Optional[User] = None,
    ) -> None:
        """Notify the Sales owner that a Proforma is ready for payment mode.

        The notification is deduplicated by title/message/type, so re-sending
        the same Proforma cannot spam the Sales team.
        """
        if not proforma or proforma.doc_type != "proforma":
            return
        lead = (
            db.query(Lead).filter(Lead.id == proforma.lead_id).first()
            if proforma.lead_id
            else None
        )
        if not lead:
            return
        now = datetime.utcnow()
        cls._notify_sales(
            db,
            lead,
            title=f"Proforma ready for payment: #{proforma.doc_number}",
            message=(
                f"Proforma #{proforma.doc_number} for Rs. "
                f"{float(proforma.grand_total or 0.0):,.2f} is ready. "
                "Open Proforma Payment Details to choose Online Payment Link "
                "or Bank Transfer."
            ),
            notification_type="PROFORMA_CREATED",
            now=now,
        )
        db.commit()

    @classmethod
    def get_payment_details(
        cls,
        db: Session,
        lead_id: int,
        current_user: User,
        proforma_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        if not can_view_payment_details(current_user, db):
            raise ProformaPaymentPermissionError(
                "You do not have permission to view this Proforma payment."
            )

        lead = cls.resolve_lead(db, lead_id)
        # Reading the payment details must never create or mutate records.
        customer = cls.find_customer(db, lead)
        proforma = cls.resolve_proforma(db, lead, customer, proforma_id)
        if is_upsell_document(proforma) and proforma.customer_id:
            linked_customer = (
                db.query(Customer)
                .filter(Customer.id == proforma.customer_id)
                .first()
            )
            if linked_customer:
                customer = linked_customer
        handoff = cls.find_handoff(db, lead, proforma)

        finance_verified_by_name = None
        if handoff and handoff.finance_verified_by_id:
            verifier = (
                db.query(User)
                .filter(User.id == handoff.finance_verified_by_id)
                .first()
            )
            finance_verified_by_name = verifier.username if verifier else None

        payment_status = normalize_payment_status(
            handoff.payment_status if handoff else proforma.payment_status
        )
        verification_status = normalize_finance_verification_status(
            handoff.finance_verification_status
            if handoff and handoff.finance_verification_status
            else (
                FINANCE_VERIFICATION_VERIFIED
                if payment_status == PAYMENT_STATUS_PAID
                else FINANCE_VERIFICATION_AWAITING_PAYMENT
            )
        )
        support_status = normalize_support_conversion_status(
            handoff.support_conversion_status if handoff else SUPPORT_CONVERSION_PENDING
        )
        payment_mode = normalize_payment_mode(handoff.payment_mode) if handoff else None

        sales_employee_name = None
        if lead.assigned_to:
            sales_employee = (
                db.query(Employee).filter(Employee.id == lead.assigned_to).first()
            )
            sales_employee_name = sales_employee.name if sales_employee else None

        support_handoff = (
            db.query(SupportHandoff)
            .filter(SupportHandoff.lead_id == lead.id)
            .order_by(desc(SupportHandoff.id))
            .first()
        )

        products = None
        if handoff and handoff.products_services:
            products = handoff.products_services
        elif proforma.line_items:
            products = proforma.line_items

        is_upsell = is_upsell_document(proforma)
        client_name = (
            proforma.customer_name
            or (customer.contact_name if customer else None)
            or lead.name
        ) if is_upsell else lead.name
        company_name = (
            proforma.company_name
            or (customer.company_name if customer else None)
            or lead.company
            or (handoff.company_name if handoff else None)
        ) if is_upsell else (
            lead.company
            or (customer.company_name if customer else None)
            or (handoff.company_name if handoff else None)
        )
        phone = (proforma.phone or (customer.phone if customer else None) or lead.phone) if is_upsell else lead.phone
        email = (proforma.email or (customer.email if customer else None) or lead.email) if is_upsell else lead.email
        return {
            "lead_id": lead.id,
            "customer_id": (
                customer.id
                if customer
                else (proforma.customer_id or (handoff.customer_id if handoff else None))
            ),
            "client_name": client_name,
            "company_name": company_name,
            "phone": phone,
            "email": email,
            "proforma_id": proforma.id,
            "proforma_number": proforma.doc_number,
            "is_upsell": is_upsell,
            "parent_quotation_id": getattr(proforma, "parent_quotation_id", None),
            "licence_count": (
                upsell_added_licences(proforma)
                if is_upsell
                else getattr(handoff, "licence_count", None)
            ),
            "proforma_amount": float(proforma.grand_total or 0.0),
            "amount_paid": float(proforma.amount_paid or 0.0),
            "proforma_url": proforma.pdf_url,
            "finance_handoff_id": handoff.id if handoff else None,
            "payment_mode": payment_mode,
            "payment_mode_label": payment_mode_label(payment_mode),
            "payment_status": payment_status,
            "finance_verification_status": verification_status,
            "finance_verification_label": finance_verification_label(verification_status),
            "finance_verified_by_id": handoff.finance_verified_by_id if handoff else None,
            "finance_verified_by_name": finance_verified_by_name,
            "finance_verified_at": handoff.finance_verified_at if handoff else None,
            "payment_reference": (
                None
                if is_support_actor(current_user)
                else (
                    (handoff.payment_reference or handoff.bank_reference)
                    if handoff
                    else None
                )
            ),
            "bank_reference": (
                None
                if is_support_actor(current_user)
                else (handoff.bank_reference if handoff else None)
            ),
            "payment_link": handoff.payment_link if handoff else None,
            "payment_link_status": handoff.payment_link_status if handoff else None,
            "payment_link_sent_at": handoff.payment_link_sent_at if handoff else None,
            "payment_link_error": handoff.payment_link_error if handoff else None,
            "support_conversion_status": support_status,
            "support_conversion_label": support_conversion_label(support_status),
            "clarification_reason": handoff.clarification_reason if handoff else None,
            "rejection_reason": handoff.rejection_reason if handoff else None,
            "submitted_at": handoff.submitted_at if handoff else None,
            "payment_date": handoff.payment_date if handoff else None,
            "payment_proof_url": (
                handoff.payment_proof_url
                if handoff and can_confirm_finance(current_user, db)
                else None
            ),
            "notes": (
                None
                if is_support_actor(current_user)
                else (handoff.internal_finance_notes if handoff else None)
            ),
            "sales_employee_id": lead.assigned_to,
            "sales_employee_name": sales_employee_name,
            "products": products,
            "support_handoff_id": support_handoff.id if support_handoff else None,
            "support_assigned_to_id": (
                support_handoff.assigned_agent_id if support_handoff else None
            ),
            "support_assigned_to_name": (
                support_handoff.assigned_agent_name if support_handoff else None
            ),
            "can_select_payment_mode": (
                can_select_payment_mode(current_user, db)
                and verification_status != FINANCE_VERIFICATION_VERIFIED
                and payment_status != PAYMENT_STATUS_PAID
                and (
                    # Once a mode has been submitted, the payment details are
                    # read-only while Finance reviews them. Sales may edit only
                    # after Finance requests clarification or rejects payment.
                    not payment_mode
                    or not cls.has_submitted_payment_details(handoff)
                    or verification_status
                    in {
                        FINANCE_VERIFICATION_CLARIFICATION,
                        FINANCE_VERIFICATION_REJECTED,
                    }
                )
            ),
            "can_confirm_payment": (
                can_confirm_finance(current_user, db)
                and payment_mode == _BANK_MODE
                and verification_status == FINANCE_VERIFICATION_PENDING
            ),
            "payment_modes": [
                {
                    "value": PAYMENT_MODE_ONLINE_LINK,
                    "label": payment_mode_label(PAYMENT_MODE_ONLINE_LINK),
                },
                {
                    "value": PAYMENT_MODE_BANK_TRANSFER,
                    "label": payment_mode_label(PAYMENT_MODE_BANK_TRANSFER),
                },
            ],
        }

    @classmethod
    def select_payment_mode(
        cls,
        db: Session,
        lead_id: int,
        *,
        payment_mode: str,
        current_user: User,
        proforma_id: Optional[int] = None,
        bank_reference: Optional[str] = None,
        payment_date: Optional[datetime] = None,
        notes: Optional[str] = None,
        send_link: bool = True,
    ) -> Dict[str, Any]:
        if not can_select_payment_mode(current_user, db):
            raise ProformaPaymentPermissionError(
                "Only Sales and Admin users can select a Proforma payment mode."
            )

        mode = require_payment_mode(payment_mode)
        lead = cls.resolve_lead(db, lead_id)
        customer = cls.find_customer(db, lead)
        proforma = cls.resolve_proforma(db, lead, customer, proforma_id)
        if is_upsell_document(proforma):
            if proforma.customer_id:
                linked_customer = (
                    db.query(Customer)
                    .filter(Customer.id == proforma.customer_id)
                    .first()
                )
                if linked_customer:
                    customer = linked_customer
            if not customer:
                raise ProformaPaymentWorkflowError(
                    "The existing customer for this Additional Purchase Proforma was not found."
                )
        else:
            customer = cls.resolve_customer(db, lead)

        if str(proforma.status or "").strip().lower() == "cancelled":
            raise ProformaPaymentWorkflowError(
                "A cancelled Proforma cannot be sent for payment."
            )

        handoff = cls._ensure_handoff(db, lead, customer, proforma)

        existing_verification = normalize_finance_verification_status(
            handoff.finance_verification_status
        )
        existing_payment_status = normalize_payment_status(handoff.payment_status)
        if (
            existing_verification == FINANCE_VERIFICATION_VERIFIED
            or existing_payment_status == PAYMENT_STATUS_PAID
            or str(handoff.status or "").strip().upper() == "PAID"
        ):
            raise ProformaPaymentWorkflowError(
                "This Proforma payment has already been verified. "
                "A duplicate payment request is not allowed."
            )

        # A submitted request is locked while Finance reviews it. Allowing a
        # second submit here would overwrite the UTR/date and create duplicate
        # Finance notifications for the same handoff. Sales may resubmit only
        # when Finance asks for clarification or rejects the payment.
        if (
            normalize_payment_mode(handoff.payment_mode)
            and cls.has_submitted_payment_details(handoff)
            and existing_verification
            not in {
                FINANCE_VERIFICATION_CLARIFICATION,
                FINANCE_VERIFICATION_REJECTED,
            }
        ):
            raise ProformaPaymentWorkflowError(
                "Payment details have already been submitted for this Proforma. "
                "Wait for Finance verification or clarification before changing them."
            )

        now = datetime.utcnow()
        previous_status = handoff.finance_verification_status
        notes = (notes or "").strip() or None

        # Sales no longer collects the UTR or the actual payment date. Both are
        # entered by Finance in the confirmation modal. The service still
        # accepts the old parameters so older clients do not break, but they are
        # intentionally ignored for new submissions.
        _ = bank_reference, payment_date

        # A resubmission after clarification/rejection starts a fresh review.
        handoff.clarification_reason = None
        handoff.rejection_reason = None
        handoff.payment_status = PAYMENT_STATUS_PENDING
        handoff.status = "PAYMENT_PENDING"
        handoff.submitted_at = now
        handoff.support_conversion_status = SUPPORT_CONVERSION_PENDING
        handoff.payment_mode = mode
        handoff.payment_proof_url = None

        if mode == _ONLINE_MODE:
            payment_link = handoff.payment_link or cls.build_payment_link(proforma)
            handoff.payment_link = payment_link
            handoff.payment_link_status = PAYMENT_LINK_NOT_SENT
            handoff.payment_link_error = None
            handoff.finance_verification_status = FINANCE_VERIFICATION_AWAITING_PAYMENT
            handoff.bank_reference = None
            handoff.payment_reference = None
            handoff.payment_date = None
            if notes:
                handoff.internal_finance_notes = notes
        else:
            handoff.finance_verification_status = FINANCE_VERIFICATION_PENDING
            handoff.bank_reference = None
            handoff.payment_reference = None
            handoff.payment_date = None
            if notes:
                handoff.internal_finance_notes = notes

        cls._add_activity(
            db,
            lead,
            customer,
            activity_type=(
                "PROFORMA_PAYMENT_LINK_GENERATED"
                if mode == _ONLINE_MODE
                else "BANK_TRANSFER_SUBMITTED"
            ),
            description=(
                f"Payment mode {payment_mode_label(mode)} selected for "
                f"Proforma #{proforma.doc_number} by {current_user.username}."
            ),
            user=current_user,
            now=now,
            related_id=proforma.id,
        )
        cls._add_timeline(
            db,
            lead,
            customer,
            stage="FINANCE",
            previous_status=previous_status,
            new_status=handoff.finance_verification_status,
            title=(
                "Online Payment Link Generated"
                if mode == _ONLINE_MODE
                else "Bank Transfer Submitted to Finance"
            ),
            description=(
                f"{payment_mode_label(mode)} selected for Proforma "
                f"#{proforma.doc_number} (Rs. "
                f"{float(proforma.grand_total or 0.0):,.2f}). "
                + (
                    "The Lead will become WON only after the gateway verifies "
                    "the payment."
                    if mode == _ONLINE_MODE
                    else "Finance verification is required before the Lead "
                    "can become WON."
                )
            ),
            user=current_user,
            now=now,
        )
        cls._add_audit(
            db,
            current_user,
            action=(
                "PROFORMA_PAYMENT_LINK_GENERATED"
                if mode == _ONLINE_MODE
                else "BANK_TRANSFER_SUBMITTED"
            ),
            entity_type="PROFORMA",
            entity_id=str(proforma.id),
            details=(
                f"Lead #{lead.id}: {payment_mode_label(mode)} selected for "
                f"Proforma #{proforma.doc_number}. Awaiting Finance verification."
            ),
            now=now,
        )

        if mode == _ONLINE_MODE:
            cls._notify_sales(
                db,
                lead,
                title=f"Payment link generated for Proforma #{proforma.doc_number}",
                message=(
                    f"A payment link was generated for {lead.name} "
                    f"(Proforma #{proforma.doc_number}, Rs. "
                    f"{float(proforma.grand_total or 0.0):,.2f}). "
                    "The deal will move to WON only after the gateway verifies "
                    "the payment."
                ),
                notification_type="PROFORMA_PAYMENT_LINK",
                now=now,
            )
        else:
            cls._notify_finance(
                db,
                title=f"New bank transfer request: {lead.name}",
                message=(
                    f"Bank transfer submitted for Proforma "
                    f"#{proforma.doc_number} (Rs. "
                    f"{float(proforma.grand_total or 0.0):,.2f}). "
                    "Awaiting Finance verification. Enter the UTR, actual "
                    "payment date and confirmed amount to complete the review."
                ),
                notification_type="FINANCE_VERIFICATION_PENDING",
                link_url=f"/finance/queue?handoff_id={handoff.id}",
                now=now,
            )
            cls._notify_sales(
                db,
                lead,
                title=f"Bank transfer submitted to Finance: Deal #{lead.id}",
                message=(
                    f"Payment details for Proforma #{proforma.doc_number} were "
                    "submitted to Finance. The deal will move to WON after "
                    "Finance confirms the payment."
                ),
                notification_type="BANK_TRANSFER_SUBMITTED",
                now=now,
            )

        db.commit()
        db.refresh(handoff)

        if mode == _ONLINE_MODE and send_link:
            sent, error = cls._try_send_payment_link(
                db, lead, proforma, handoff.payment_link, current_user
            )
            handoff.payment_link_status = PAYMENT_LINK_SENT if sent else PAYMENT_LINK_FAILED
            handoff.payment_link_sent_at = now if sent else None
            handoff.payment_link_error = None if sent else error
            db.commit()
            db.refresh(handoff)

        return cls.get_payment_details(db, lead_id, current_user, proforma.id)

    @classmethod
    def _get_handoff(cls, db: Session, handoff_id: int) -> FinanceHandoff:
        handoff = (
            db.query(FinanceHandoff)
            .filter(FinanceHandoff.id == handoff_id)
            .first()
        )
        if not handoff:
            raise ProformaPaymentWorkflowError("Finance handoff record not found.")
        return handoff

    @classmethod
    def _notify_sales_of_review(
        cls,
        db: Session,
        handoff: FinanceHandoff,
        *,
        title: str,
        message: str,
        notification_type: str,
        now: datetime,
    ) -> None:
        lead = db.query(Lead).filter(Lead.id == handoff.lead_id).first()
        if lead:
            cls._notify_sales(
                db,
                lead,
                title=title,
                message=message,
                notification_type=notification_type,
                now=now,
            )
        elif handoff.sales_employee_id:
            employee = (
                db.query(Employee)
                .filter(Employee.id == handoff.sales_employee_id)
                .first()
            )
            if employee and employee.user_id:
                cls._add_notification(
                    db,
                    employee.user_id,
                    title=title,
                    message=message,
                    notification_type=notification_type,
                    link_url=f"/leads?openLeadId={handoff.lead_id}",
                    now=now,
                )

    @classmethod
    def request_clarification(
        cls,
        db: Session,
        handoff_id: int,
        *,
        reason: str,
        current_user: User,
    ) -> FinanceHandoff:
        if not can_confirm_finance(current_user, db):
            raise ProformaPaymentPermissionError(
                "Only authorized Finance users can review a payment."
            )
        reason = (reason or "").strip()
        if not reason:
            raise ProformaPaymentWorkflowError(
                "A clarification reason is required."
            )

        handoff = cls._get_handoff(db, handoff_id)
        verification = normalize_finance_verification_status(
            handoff.finance_verification_status
        )
        if verification == FINANCE_VERIFICATION_VERIFIED or str(
            handoff.status or ""
        ).strip().upper() == "PAID":
            raise ProformaPaymentWorkflowError(
                "A verified payment cannot be sent back for clarification."
            )

        now = datetime.utcnow()
        previous = handoff.finance_verification_status
        handoff.finance_verification_status = FINANCE_VERIFICATION_CLARIFICATION
        handoff.clarification_reason = reason
        handoff.rejection_reason = None
        handoff.status = "PAYMENT_PENDING"
        handoff.payment_status = PAYMENT_STATUS_PENDING
        handoff.support_conversion_status = SUPPORT_CONVERSION_PENDING

        cls._add_timeline(
            db,
            db.query(Lead).filter(Lead.id == handoff.lead_id).first(),
            db.query(Customer).filter(Customer.id == handoff.customer_id).first(),
            stage="FINANCE",
            previous_status=previous,
            new_status=FINANCE_VERIFICATION_CLARIFICATION,
            title="Finance Requested Clarification",
            description=(
                f"Finance ({current_user.username}) requested clarification for "
                f"Proforma #{handoff.proforma_number or handoff.quotation_number}: "
                f"{reason}"
            ),
            user=current_user,
            now=now,
        )
        cls._add_activity(
            db,
            db.query(Lead).filter(Lead.id == handoff.lead_id).first(),
            db.query(Customer).filter(Customer.id == handoff.customer_id).first(),
            activity_type="FINANCE_CLARIFICATION_REQUESTED",
            description=(
                f"Finance requested clarification for Proforma "
                f"#{handoff.proforma_number or handoff.quotation_number}: {reason}"
            ),
            user=current_user,
            now=now,
        )
        cls._add_audit(
            db,
            current_user,
            action="FINANCE_CLARIFICATION_REQUESTED",
            entity_type="FINANCE_HANDOFF",
            entity_id=str(handoff.id),
            details=(
                f"Lead #{handoff.lead_id}: clarification requested for Proforma "
                f"#{handoff.proforma_number or handoff.quotation_number}. Reason: {reason}"
            ),
            now=now,
        )
        cls._notify_sales_of_review(
            db,
            handoff,
            title=f"Finance requested clarification: Deal #{handoff.lead_id}",
            message=(
                f"Finance needs more information for Proforma "
                f"#{handoff.proforma_number or handoff.quotation_number}. "
                f"Reason: {reason}. Update the payment details and resubmit."
            ),
            notification_type="FINANCE_CLARIFICATION_REQUESTED",
            now=now,
        )
        db.commit()
        db.refresh(handoff)
        return handoff

    @classmethod
    def reject_payment(
        cls,
        db: Session,
        handoff_id: int,
        *,
        reason: str,
        current_user: User,
    ) -> FinanceHandoff:
        if not can_confirm_finance(current_user, db):
            raise ProformaPaymentPermissionError(
                "Only authorized Finance users can reject a payment."
            )
        reason = (reason or "").strip()
        if not reason:
            raise ProformaPaymentWorkflowError("A rejection reason is required.")

        handoff = cls._get_handoff(db, handoff_id)
        verification = normalize_finance_verification_status(
            handoff.finance_verification_status
        )
        if verification == FINANCE_VERIFICATION_VERIFIED or str(
            handoff.status or ""
        ).strip().upper() == "PAID":
            raise ProformaPaymentWorkflowError(
                "A verified payment cannot be rejected."
            )

        now = datetime.utcnow()
        previous = handoff.finance_verification_status
        handoff.finance_verification_status = FINANCE_VERIFICATION_REJECTED
        handoff.rejection_reason = reason
        handoff.clarification_reason = None
        handoff.status = "REJECTED"
        handoff.payment_status = PAYMENT_STATUS_PENDING
        handoff.support_conversion_status = SUPPORT_CONVERSION_PENDING

        lead = db.query(Lead).filter(Lead.id == handoff.lead_id).first()
        customer = db.query(Customer).filter(Customer.id == handoff.customer_id).first()
        cls._add_timeline(
            db,
            lead,
            customer,
            stage="FINANCE",
            previous_status=previous,
            new_status=FINANCE_VERIFICATION_REJECTED,
            title="Finance Rejected Payment",
            description=(
                f"Finance ({current_user.username}) rejected the payment for "
                f"Proforma #{handoff.proforma_number or handoff.quotation_number}: "
                f"{reason}"
            ),
            user=current_user,
            now=now,
        )
        cls._add_activity(
            db,
            lead,
            customer,
            activity_type="FINANCE_PAYMENT_REJECTED",
            description=(
                f"Finance rejected the payment for Proforma "
                f"#{handoff.proforma_number or handoff.quotation_number}: {reason}"
            ),
            user=current_user,
            now=now,
        )
        cls._add_audit(
            db,
            current_user,
            action="FINANCE_PAYMENT_REJECTED",
            entity_type="FINANCE_HANDOFF",
            entity_id=str(handoff.id),
            details=(
                f"Lead #{handoff.lead_id}: payment rejected for Proforma "
                f"#{handoff.proforma_number or handoff.quotation_number}. Reason: {reason}"
            ),
            now=now,
        )
        cls._notify_sales_of_review(
            db,
            handoff,
            title=f"Finance rejected payment: Deal #{handoff.lead_id}",
            message=(
                f"Finance rejected the payment for Proforma "
                f"#{handoff.proforma_number or handoff.quotation_number}. "
                f"Reason: {reason}. Please correct the details and resubmit."
            ),
            notification_type="FINANCE_PAYMENT_REJECTED",
            now=now,
        )
        db.commit()
        db.refresh(handoff)
        return handoff

    @classmethod
    def mark_support_converted(
        cls,
        db: Session,
        handoff: Optional[FinanceHandoff],
        *,
        now: Optional[datetime] = None,
    ) -> None:
        """Mark the Finance handoff as converted to Support (idempotent)."""
        if not handoff:
            return
        handoff.support_conversion_status = SUPPORT_CONVERSION_CONVERTED
        handoff.updated_at = now or datetime.utcnow()

    @classmethod
    def mark_support_ready(
        cls,
        db: Session,
        handoff: Optional[FinanceHandoff],
        *,
        now: Optional[datetime] = None,
    ) -> None:
        if not handoff:
            return
        if normalize_support_conversion_status(
            handoff.support_conversion_status
        ) != SUPPORT_CONVERSION_CONVERTED:
            handoff.support_conversion_status = SUPPORT_CONVERSION_READY
            handoff.updated_at = now or datetime.utcnow()
