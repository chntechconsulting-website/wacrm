from sqlalchemy import Column, Integer, String, Text, Float, DateTime, ForeignKey, JSON, Boolean, Index
from sqlalchemy.orm import relationship
from datetime import datetime
from database import Base
from models.tenant import TenantMixin
from utils.lead_status import canonical_new_status
from utils.support_status import normalize_support_status, SUPPORT_STATUS_NEW

class FinanceHandoff(TenantMixin, Base):
    __tablename__ = "finance_handoffs"

    id = Column(Integer, primary_key=True, index=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), index=True, nullable=False)
    customer_id = Column(Integer, ForeignKey("customers.id"), index=True, nullable=False)
    quotation_id = Column(Integer, ForeignKey("quotations.id"), nullable=True)
    
    # Customer and quotation/proforma references
    quotation_number = Column(String(100), nullable=True)
    quotation_url = Column(String(500), nullable=True)
    proforma_id = Column(Integer, ForeignKey("quotations.id"), nullable=True)
    proforma_number = Column(String(100), nullable=True)
    selected_bundle = Column(String(100), nullable=True)
    product_category = Column(String(50), nullable=True)
    licence_count = Column(Integer, nullable=True)
    addons_summary = Column(JSON, nullable=True)
    biometric_device_count = Column(Integer, default=0, nullable=True)
    deal_adjustment_reason = Column(Text, nullable=True)
    customer_name = Column(String(150), nullable=False)
    company_name = Column(String(150), nullable=True)
    phone = Column(String(50), nullable=True)
    email = Column(String(100), nullable=True)
    address = Column(String(255), nullable=True)
    
    # Sales info
    sales_employee_id = Column(Integer, ForeignKey("employees.id"), nullable=True)
    sales_employee_name = Column(String(100), nullable=True)
    
    # Items & Amounts
    products_services = Column(JSON, nullable=True)
    final_amount = Column(Float, default=0.0, nullable=False)
    paid_amount = Column(Float, default=0.0, nullable=False)
    
    # Finance Processing Status
    status = Column(String(50), default="PAYMENT_PENDING", nullable=False) # PAYMENT_PENDING, PAID, REJECTED, CANCELLED
    payment_status = Column(String(50), default="PAYMENT_PENDING", nullable=False) # PAYMENT_PENDING, PARTIALLY_PAID, PAID
    payment_mode = Column(String(50), nullable=True) # ONLINE_LINK, BANK_TRANSFER, UPI, Cheque, Card, Cash
    invoice_number = Column(String(100), nullable=True)
    invoice_url = Column(String(500), nullable=True)
    payment_date = Column(DateTime, nullable=True)
    customer_requirements = Column(Text, nullable=True)

    # Proforma payment-mode workflow. These columns are additive and keep the
    # existing Finance handoff as the single source of truth.
    finance_verification_status = Column(
        String(50), default="AWAITING_PAYMENT", nullable=True
    )  # AWAITING_PAYMENT, PENDING_VERIFICATION, VERIFIED, CLARIFICATION_REQUESTED, REJECTED
    finance_verified_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    finance_verified_at = Column(DateTime, nullable=True)
    payment_reference = Column(String(150), nullable=True)  # UTR / gateway payment id
    payment_link = Column(String(500), nullable=True)
    payment_link_status = Column(String(30), nullable=True)  # NOT_SENT, SENT, FAILED, PAID
    payment_link_sent_at = Column(DateTime, nullable=True)
    payment_link_error = Column(Text, nullable=True)
    support_conversion_status = Column(
        String(50), default="PENDING", nullable=True
    )  # PENDING, READY, CONVERTED
    clarification_reason = Column(Text, nullable=True)
    rejection_reason = Column(Text, nullable=True)
    submitted_at = Column(DateTime, nullable=True)
    
    # SENSITIVE Finance fields (Protected from Support and unauthorized roles)
    bank_reference = Column(String(150), nullable=True) # UTR / Transaction Ref / Cheque No
    bank_name = Column(String(100), nullable=True)
    payment_proof_url = Column(String(500), nullable=True) # Finance-uploaded bank proof
    internal_finance_notes = Column(Text, nullable=True)
    payment_credentials = Column(Text, nullable=True) # Sensitive internal payment data
    
    # Audit info
    confirmed_by_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    confirmed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    # Relationships
    lead = relationship("Lead", foreign_keys=[lead_id])
    customer = relationship("Customer", foreign_keys=[customer_id])
    sales_employee = relationship("Employee", foreign_keys=[sales_employee_id])
    confirmed_by_user = relationship("User", foreign_keys=[confirmed_by_user_id])
    finance_verified_by = relationship("User", foreign_keys=[finance_verified_by_id])
    support_handoff = relationship("SupportHandoff", back_populates="finance_handoff", uselist=False, cascade="all, delete-orphan")


class SupportHandoff(TenantMixin, Base):
    __tablename__ = "support_handoffs"
    __table_args__ = (
        Index("ix_support_handoffs_onboarding_status", "onboarding_status"),
    )

    id = Column(Integer, primary_key=True, index=True)
    finance_handoff_id = Column(Integer, ForeignKey("finance_handoffs.id"), unique=True, index=True, nullable=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), index=True, nullable=False)
    customer_id = Column(Integer, ForeignKey("customers.id"), index=True, nullable=False)
    deal_id = Column(Integer, nullable=True, index=True)

    # Support / Onboarding scoped customer information
    customer_name = Column(String(150), nullable=False)
    company_name = Column(String(150), nullable=True)
    phone = Column(String(50), nullable=True)
    email = Column(String(100), nullable=True)
    
    # Purchased products / services (sanitized for onboarding)
    product_service = Column(String(255), nullable=True) # Specific deal product/service e.g. "CRM Subscription"
    customer_users_count = Column(Integer, default=1, nullable=True) # Number of Customer Employees/Users
    total_deal_amount = Column(Float, default=0.0, nullable=False) # Deal Amount e.g. 500000.0
    purchased_products = Column(JSON, nullable=True) # [{name, qty, package, amount}]
    quotation_number = Column(String(100), nullable=True)
    quotation_url = Column(String(500), nullable=True)
    proforma_id = Column(Integer, ForeignKey("quotations.id"), nullable=True)
    proforma_number = Column(String(100), nullable=True)
    selected_bundle = Column(String(100), nullable=True)
    product_category = Column(String(50), nullable=True)
    addons_summary = Column(JSON, nullable=True)
    # Immutable purchase snapshot captured at the Sales -> Support handover.
    # It preserves the package, plan, duration and purchased add-on prices even
    # if the linked quotation/proforma is revised later.
    purchase_snapshot = Column(JSON, nullable=True)
    biometric_device_count = Column(Integer, default=0, nullable=True)
    deal_adjustment_reason = Column(Text, nullable=True)
    invoice_number = Column(String(100), nullable=True)
    
    # Payment status snapshot
    paid_amount = Column(Float, default=0.0, nullable=False)
    payment_status = Column(String(50), default="PAID", nullable=False)
    payment_date = Column(DateTime, nullable=True)
    
    # Sales attribution
    sales_employee_id = Column(Integer, ForeignKey("employees.id"), nullable=True)
    sales_employee_name = Column(String(100), nullable=True)
    customer_requirements = Column(Text, nullable=True)
    
    # Assigned Support Manager (set only by the explicit Support assignment step)
    support_manager_id = Column(Integer, ForeignKey("employees.id"), nullable=True, index=True)
    support_manager_name = Column(String(100), nullable=True)
    won_at = Column(DateTime, nullable=True)

    # Independent Support lifecycle status. This is deliberately separate from
    # Lead.status (Sales status). The column keeps its historical name so that
    # no data migration or duplicate field is required; new Support updates
    # store canonical values from utils.support_status.
    onboarding_status = Column(String(50), default=SUPPORT_STATUS_NEW, nullable=False)
    assigned_agent_id = Column(Integer, ForeignKey("employees.id"), nullable=True)
    assigned_agent_name = Column(String(100), nullable=True)
    support_notes = Column(Text, nullable=True)
    
    # Timestamps
    contacted_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    # Relationships
    finance_handoff = relationship("FinanceHandoff", back_populates="support_handoff")
    lead = relationship("Lead", foreign_keys=[lead_id])
    customer = relationship("Customer", foreign_keys=[customer_id])
    support_manager = relationship("Employee", foreign_keys=[support_manager_id])
    assigned_agent = relationship("Employee", foreign_keys=[assigned_agent_id])

    @property
    def support_status(self) -> str:
        """Canonical Support status exposed to the API.

        Existing rows may still contain legacy values (for example
        ``PENDING_ONBOARDING``); they are normalised on read without changing
        the stored row.
        """
        return (
            normalize_support_status(self.onboarding_status)
            or SUPPORT_STATUS_NEW
        )

    @property
    def sales_status(self):
        """Read-only Sales status for the same customer (never written here)."""
        return canonical_new_status(self.lead.status) if self.lead else None


class WorkflowTimelineEvent(TenantMixin, Base):
    __tablename__ = "workflow_timeline_events"

    id = Column(Integer, primary_key=True, index=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), index=True, nullable=False)
    customer_id = Column(Integer, ForeignKey("customers.id"), index=True, nullable=True)
    
    stage = Column(String(50), nullable=False) # SALES, FINANCE, SUPPORT
    previous_status = Column(String(50), nullable=True)
    new_status = Column(String(50), nullable=False)
    
    performed_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    performed_by_name = Column(String(100), nullable=True)
    role = Column(String(50), nullable=True)
    
    title = Column(String(150), nullable=False)
    description = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    lead = relationship("Lead", foreign_keys=[lead_id])
    customer = relationship("Customer", foreign_keys=[customer_id])
    performed_by_user = relationship("User", foreign_keys=[performed_by_id])
