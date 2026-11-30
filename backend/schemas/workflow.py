from typing import Optional, List, Any, Dict
from datetime import datetime
from pydantic import BaseModel, Field

class FinanceHandoffOut(BaseModel):
    id: int
    lead_id: int
    customer_id: int
    quotation_id: Optional[int] = None
    quotation_number: Optional[str] = None
    quotation_url: Optional[str] = None
    customer_name: str
    company_name: Optional[str] = None
    contact_person: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None
    company_address: Optional[str] = None
    customer_gstin: Optional[str] = None
    lead_url: Optional[str] = None
    customer_url: Optional[str] = None
    notes_for_finance: Optional[str] = None
    
    sales_employee_id: Optional[int] = None
    sales_employee_name: Optional[str] = None
    
    products_services: Optional[Any] = None
    final_amount: float
    paid_amount: float
    
    proforma_id: Optional[int] = None
    proforma_number: Optional[str] = None
    proforma_url: Optional[str] = None
    selected_bundle: Optional[str] = None
    product_category: Optional[str] = None
    licence_count: Optional[int] = None
    addons_summary: Optional[Any] = None
    biometric_device_count: Optional[int] = 0
    deal_adjustment_reason: Optional[str] = None

    status: str
    payment_status: str
    payment_mode: Optional[str] = None
    payment_mode_label: Optional[str] = None
    invoice_number: Optional[str] = None
    invoice_url: Optional[str] = None
    payment_date: Optional[datetime] = None
    customer_requirements: Optional[str] = None

    # Proforma payment-mode workflow (additive, Finance queue projection)
    finance_verification_status: Optional[str] = None
    finance_verification_label: Optional[str] = None
    finance_verified_by_id: Optional[int] = None
    finance_verified_by_name: Optional[str] = None
    finance_verified_at: Optional[datetime] = None
    payment_reference: Optional[str] = None
    payment_link: Optional[str] = None
    payment_link_status: Optional[str] = None
    payment_link_sent_at: Optional[datetime] = None
    payment_link_error: Optional[str] = None
    support_conversion_status: Optional[str] = None
    support_conversion_label: Optional[str] = None
    clarification_reason: Optional[str] = None
    rejection_reason: Optional[str] = None
    submitted_at: Optional[datetime] = None

    # Sensitive Finance fields (Omitted for non-Finance roles)
    bank_reference: Optional[str] = None
    bank_name: Optional[str] = None
    payment_proof_url: Optional[str] = None
    internal_finance_notes: Optional[str] = None
    
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True

class SupportHandoffOut(BaseModel):
    """
    Support View: strictly scoped to onboarding requirements.
    DOES NOT expose bank references, payment credentials, or internal finance notes.
    """
    id: int
    finance_handoff_id: Optional[int] = None
    lead_id: int
    deal_id: Optional[int] = None
    customer_id: int
    customer_name: str
    company_name: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    
    product_service: Optional[str] = None
    customer_users_count: Optional[int] = 1
    total_deal_amount: Optional[float] = 0.0
    purchased_products: Optional[Any] = None
    quotation_number: Optional[str] = None
    quotation_url: Optional[str] = None
    invoice_number: Optional[str] = None
    
    proforma_id: Optional[int] = None
    proforma_number: Optional[str] = None
    selected_bundle: Optional[str] = None
    product_category: Optional[str] = None
    addons_summary: Optional[Any] = None
    biometric_device_count: Optional[int] = 0
    deal_adjustment_reason: Optional[str] = None

    # Read-only Support-facing purchase projection. It is built from the
    # immutable handover snapshot plus the linked quotation/proforma/invoice.
    purchase_details: Optional[Dict[str, Any]] = None

    paid_amount: float
    payment_status: str
    payment_date: Optional[datetime] = None
    
    sales_employee_id: Optional[int] = None
    sales_employee_name: Optional[str] = None
    customer_requirements: Optional[str] = None
    
    support_manager_id: Optional[int] = None
    support_manager_name: Optional[str] = None
    won_at: Optional[datetime] = None
    
    onboarding_status: str
    # Independent status pair: Sales status is read-only here.
    sales_status: Optional[str] = None
    support_status: Optional[str] = None
    assigned_agent_id: Optional[int] = None
    assigned_agent_name: Optional[str] = None
    support_notes: Optional[str] = None
    
    contacted_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True

class WorkflowTimelineEventOut(BaseModel):
    id: int
    lead_id: int
    customer_id: Optional[int] = None
    stage: str
    previous_status: Optional[str] = None
    new_status: str
    performed_by_id: Optional[int] = None
    performed_by_name: Optional[str] = None
    role: Optional[str] = None
    title: str
    description: str
    created_at: datetime

    class Config:
        from_attributes = True

class FinancePaymentConfirmRequest(BaseModel):
    paid_amount: Optional[float] = None
    payment_mode: Optional[str] = "Bank Transfer"
    invoice_number: Optional[str] = None
    invoice_url: Optional[str] = None
    bank_reference: Optional[str] = None
    payment_reference: Optional[str] = None
    bank_name: Optional[str] = None
    payment_proof_url: Optional[str] = None
    internal_finance_notes: Optional[str] = None
    payment_credentials: Optional[str] = None
    payment_date: Optional[datetime] = None


class ProformaPaymentModeRequest(BaseModel):
    """Sales selects how the client will pay a Proforma."""

    payment_mode: str
    proforma_id: Optional[int] = None
    bank_reference: Optional[str] = None
    payment_date: Optional[datetime] = None
    notes: Optional[str] = None
    send_link: bool = True


class FinanceClarificationRequest(BaseModel):
    reason: str


class FinanceRejectionRequest(BaseModel):
    reason: str


class ProformaPaymentDetailsOut(BaseModel):
    """Professional Proforma Payment Details modal payload."""

    lead_id: int
    customer_id: Optional[int] = None
    client_name: str
    company_name: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    proforma_id: int
    proforma_number: Optional[str] = None
    proforma_amount: float
    amount_paid: float = 0.0
    proforma_url: Optional[str] = None
    finance_handoff_id: Optional[int] = None

    payment_mode: Optional[str] = None
    payment_mode_label: Optional[str] = None
    payment_status: str
    finance_verification_status: str
    finance_verification_label: Optional[str] = None
    finance_verified_by_id: Optional[int] = None
    finance_verified_by_name: Optional[str] = None
    finance_verified_at: Optional[datetime] = None
    payment_reference: Optional[str] = None
    bank_reference: Optional[str] = None
    payment_proof_url: Optional[str] = None
    payment_link: Optional[str] = None
    payment_link_status: Optional[str] = None
    payment_link_sent_at: Optional[datetime] = None
    payment_link_error: Optional[str] = None
    support_conversion_status: Optional[str] = None
    support_conversion_label: Optional[str] = None
    clarification_reason: Optional[str] = None
    rejection_reason: Optional[str] = None
    submitted_at: Optional[datetime] = None
    payment_date: Optional[datetime] = None
    notes: Optional[str] = None

    sales_employee_id: Optional[int] = None
    sales_employee_name: Optional[str] = None
    products: Optional[Any] = None
    support_handoff_id: Optional[int] = None
    support_assigned_to_id: Optional[int] = None
    support_assigned_to_name: Optional[str] = None

    can_select_payment_mode: bool = False
    can_confirm_payment: bool = False
    payment_modes: List[Dict[str, str]] = Field(default_factory=list)

class SupportStatusUpdateRequest(BaseModel):
    # `support_status` is the canonical field. The two legacy input names are
    # accepted so existing web/mobile clients keep working during rollout.
    support_status: Optional[str] = None
    onboarding_status: Optional[str] = None
    status: Optional[str] = None
    assigned_agent_id: Optional[int] = None
    support_notes: Optional[str] = None

class SupportManagerOut(BaseModel):
    id: int
    user_id: Optional[int] = None
    name: str
    username: str
    email: Optional[str] = None
    role: str

    class Config:
        from_attributes = True

class DealWonRequest(BaseModel):
    support_manager_id: Optional[int] = None
    proforma_id: Optional[int] = None
    proforma_number: Optional[str] = None
    product_service: Optional[str] = None
    selected_bundle: Optional[str] = None
    product_category: Optional[str] = None
    customer_users_count: Optional[int] = 1
    total_deal_amount: Optional[float] = None
    payment_status: Optional[str] = "PAYMENT_PENDING"
    payment_amount: Optional[float] = None
    quotation_number: Optional[str] = None
    customer_requirements: Optional[str] = None
    purchased_products: Optional[List[Dict[str, Any]]] = None
    addons_summary: Optional[List[Dict[str, Any]]] = None
    biometric_device_count: Optional[int] = 0
    deal_adjustment_reason: Optional[str] = None

class SupportReassignRequest(BaseModel):
    support_manager_id: int
