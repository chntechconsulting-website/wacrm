"""Pydantic schemas for the Super Admin platform API."""

from datetime import datetime
from typing import Any, List, Optional

from pydantic import BaseModel, ConfigDict, Field


class SuperAdminLoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=1, max_length=1024)


class TwoFactorVerifyRequest(BaseModel):
    challenge_token: str = Field(min_length=10)
    code: str = Field(min_length=4, max_length=10)


class TwoFactorCodeRequest(BaseModel):
    code: str = Field(min_length=4, max_length=10)


class TwoFactorDisableRequest(BaseModel):
    password: str = Field(min_length=1, max_length=1024)
    code: str = Field(min_length=4, max_length=10)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=1, max_length=1024)


class ForgotPasswordRequest(BaseModel):
    login: str = Field(min_length=1, max_length=255)


class ResetPasswordRequest(BaseModel):
    token: str = Field(min_length=10, max_length=512)
    new_password: str = Field(min_length=1, max_length=1024)


class SuperAdminOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    email: str
    full_name: Optional[str] = None
    is_active: bool = True
    totp_enabled: bool = False
    must_change_password: bool = False
    last_login: Optional[datetime] = None
    password_changed_at: Optional[datetime] = None
    created_at: Optional[datetime] = None


class SuperAdminLoginResponse(BaseModel):
    two_factor_required: bool = False
    challenge_token: Optional[str] = None
    challenge_expires_in: Optional[int] = None
    access_token: Optional[str] = None
    token_type: str = "bearer"
    expires_at: Optional[datetime] = None
    user: Optional[SuperAdminOut] = None


class SuperAdminMeResponse(SuperAdminOut):
    session_id: Optional[int] = None
    session_expires_at: Optional[datetime] = None
    server_time: Optional[datetime] = None


class SessionOut(BaseModel):
    id: int
    ip_address: Optional[str] = None
    user_agent: Optional[str] = None
    created_at: Optional[datetime] = None
    last_seen_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None
    revoked_reason: Optional[str] = None
    is_current: bool = False


class LoginAttemptOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    success: bool
    failure_reason: Optional[str] = None
    ip_address: Optional[str] = None
    created_at: Optional[datetime] = None


class AuditLogOut(BaseModel):
    id: int
    actor_id: Optional[int] = None
    actor_username: Optional[str] = None
    action: str
    target_type: Optional[str] = None
    target_id: Optional[str] = None
    target_tenant_id: Optional[str] = None
    details: Optional[Any] = None
    ip_address: Optional[str] = None
    created_at: Optional[datetime] = None


class CompanyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    tenant_id: str
    name: str
    legal_name: Optional[str] = None
    slug: str
    logo_url: Optional[str] = None
    email: Optional[str] = None
    contact_person: Optional[str] = None
    contact_number: Optional[str] = None
    address: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    country: Optional[str] = None
    gstin: Optional[str] = None
    website: Optional[str] = None
    domain: Optional[str] = None
    subdomain: Optional[str] = None
    timezone: str
    currency: str
    date_format: str
    status: str
    is_active: bool
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    # Phase 4 registry enrichment. All fields are optional so the Phase 1
    # response contract remains valid for any older caller.
    plan_id: Optional[int] = None
    plan_code: Optional[str] = None
    plan_name: Optional[str] = None
    subscription_id: Optional[int] = None
    subscription_status: Optional[str] = None
    max_users: Optional[int] = None
    max_leads: Optional[int] = None
    max_storage_gb: Optional[int] = None
    user_count: int = 0
    lead_count: int = 0


class CompanyModuleOverrideIn(BaseModel):
    module_key: str = Field(min_length=1, max_length=50)
    is_enabled: bool


class CompanyAdminCreate(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    username: str = Field(min_length=3, max_length=100)
    email: str = Field(min_length=3, max_length=255)
    password: Optional[str] = Field(default=None, min_length=8, max_length=128)
    phone: Optional[str] = Field(default=None, max_length=30)


class CompanyCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    legal_name: Optional[str] = Field(default=None, max_length=250)
    slug: Optional[str] = Field(default=None, max_length=100)
    logo_url: Optional[str] = Field(default=None, max_length=500)

    email: Optional[str] = Field(default=None, max_length=255)
    contact_person: Optional[str] = Field(default=None, max_length=150)
    contact_number: Optional[str] = Field(default=None, max_length=50)

    address: Optional[str] = Field(default=None, max_length=500)
    city: Optional[str] = Field(default=None, max_length=100)
    state: Optional[str] = Field(default=None, max_length=100)
    country: Optional[str] = Field(default=None, max_length=100)
    gstin: Optional[str] = Field(default=None, max_length=30)
    website: Optional[str] = Field(default=None, max_length=255)

    domain: Optional[str] = Field(default=None, max_length=255)
    subdomain: Optional[str] = Field(default=None, max_length=100)

    timezone: str = Field(default="Asia/Kolkata", max_length=64)
    currency: str = Field(default="INR", max_length=10)
    date_format: str = Field(default="DD/MM/YYYY", max_length=30)
    status: Optional[str] = Field(default=None, max_length=30)

    plan_id: Optional[int] = None
    module_overrides: Optional[List[CompanyModuleOverrideIn]] = None
    admin: Optional[CompanyAdminCreate] = None


class CompanyUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    legal_name: Optional[str] = Field(default=None, max_length=250)
    logo_url: Optional[str] = Field(default=None, max_length=500)

    email: Optional[str] = Field(default=None, max_length=255)
    contact_person: Optional[str] = Field(default=None, max_length=150)
    contact_number: Optional[str] = Field(default=None, max_length=50)

    address: Optional[str] = Field(default=None, max_length=500)
    city: Optional[str] = Field(default=None, max_length=100)
    state: Optional[str] = Field(default=None, max_length=100)
    country: Optional[str] = Field(default=None, max_length=100)
    gstin: Optional[str] = Field(default=None, max_length=30)
    website: Optional[str] = Field(default=None, max_length=255)

    domain: Optional[str] = Field(default=None, max_length=255)
    subdomain: Optional[str] = Field(default=None, max_length=100)

    timezone: Optional[str] = Field(default=None, max_length=64)
    currency: Optional[str] = Field(default=None, max_length=10)
    date_format: Optional[str] = Field(default=None, max_length=30)
    status: Optional[str] = Field(default=None, max_length=30)


class CompanyStatusUpdateRequest(BaseModel):
    status: str = Field(min_length=1, max_length=30)
    reason: Optional[str] = Field(default=None, max_length=500)


class CompanyAdminOut(BaseModel):
    user_id: int
    employee_id: int
    username: str
    email: str
    name: str
    role: str
    initial_password: Optional[str] = None


class PlanCreateRequest(BaseModel):
    code: str = Field(min_length=1, max_length=50)
    name: str = Field(min_length=1, max_length=150)
    description: Optional[str] = None
    status: str = Field(default="ACTIVE", max_length=30)
    billing_cycle: str = Field(default="MONTHLY", max_length=30)
    currency: str = Field(default="INR", max_length=10)
    base_price: Optional[float] = Field(default=None, ge=0)
    per_user_price: Optional[float] = Field(default=None, ge=0)
    trial_days: Optional[int] = Field(default=None, ge=0)
    max_users: Optional[int] = Field(default=None, ge=0)
    max_leads: Optional[int] = Field(default=None, ge=0)
    max_storage_gb: Optional[int] = Field(default=None, ge=0)
    features: Optional[List[str]] = None
    module_keys: Optional[List[str]] = None
    is_public: bool = True
    sort_order: int = 0


class PlanUpdateRequest(BaseModel):
    code: Optional[str] = Field(default=None, min_length=1, max_length=50)
    name: Optional[str] = Field(default=None, min_length=1, max_length=150)
    description: Optional[str] = None
    status: Optional[str] = Field(default=None, max_length=30)
    billing_cycle: Optional[str] = Field(default=None, max_length=30)
    currency: Optional[str] = Field(default=None, max_length=10)
    base_price: Optional[float] = Field(default=None, ge=0)
    per_user_price: Optional[float] = Field(default=None, ge=0)
    trial_days: Optional[int] = Field(default=None, ge=0)
    max_users: Optional[int] = Field(default=None, ge=0)
    max_leads: Optional[int] = Field(default=None, ge=0)
    max_storage_gb: Optional[int] = Field(default=None, ge=0)
    features: Optional[List[str]] = None
    module_keys: Optional[List[str]] = None
    is_public: Optional[bool] = None
    sort_order: Optional[int] = None


class PlanOut(BaseModel):
    id: int
    code: str
    name: str
    description: Optional[str] = None
    status: str
    billing_cycle: str
    currency: str
    base_price: Optional[float] = None
    per_user_price: Optional[float] = None
    trial_days: Optional[int] = None
    max_users: Optional[int] = None
    max_leads: Optional[int] = None
    max_storage_gb: Optional[int] = None
    features: List[str] = []
    module_keys: List[str] = []
    is_public: bool
    sort_order: int
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    active_subscriptions: Optional[int] = None


class PlanListResponse(BaseModel):
    items: List[PlanOut]
    total: int
    statuses: List[str]
    billing_cycles: List[str]


class SubscriptionCreateRequest(BaseModel):
    company_id: int
    plan_id: Optional[int] = None
    status: Optional[str] = Field(default=None, max_length=30)
    billing_cycle: Optional[str] = Field(default=None, max_length=30)
    currency: Optional[str] = Field(default=None, max_length=10)
    amount: Optional[float] = Field(default=None, ge=0)
    trial_start: Optional[datetime] = None
    trial_end: Optional[datetime] = None
    start_date: Optional[datetime] = None
    current_period_start: Optional[datetime] = None
    current_period_end: Optional[datetime] = None
    notes: Optional[str] = None


class SubscriptionUpdateRequest(BaseModel):
    plan_id: Optional[int] = None
    status: Optional[str] = Field(default=None, max_length=30)
    billing_cycle: Optional[str] = Field(default=None, max_length=30)
    currency: Optional[str] = Field(default=None, max_length=10)
    amount: Optional[float] = Field(default=None, ge=0)
    trial_start: Optional[datetime] = None
    trial_end: Optional[datetime] = None
    start_date: Optional[datetime] = None
    current_period_start: Optional[datetime] = None
    current_period_end: Optional[datetime] = None
    cancelled_at: Optional[datetime] = None
    notes: Optional[str] = None


class SubscriptionCancelRequest(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=500)


class SubscriptionOut(BaseModel):
    id: int
    company_id: int
    company_name: Optional[str] = None
    company_tenant_id: Optional[str] = None
    plan_id: Optional[int] = None
    plan_code: Optional[str] = None
    plan_name: Optional[str] = None
    subscription_number: str
    status: str
    billing_cycle: str
    currency: str
    amount: Optional[float] = None
    trial_start: Optional[datetime] = None
    trial_end: Optional[datetime] = None
    start_date: Optional[datetime] = None
    current_period_start: Optional[datetime] = None
    current_period_end: Optional[datetime] = None
    cancelled_at: Optional[datetime] = None
    notes: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class SubscriptionListResponse(BaseModel):
    items: List[SubscriptionOut]
    total: int
    page: int
    page_size: int
    statuses: List[str]
    billing_cycles: List[str]


class ModuleOut(BaseModel):
    key: str
    label: str
    name: str
    category: Optional[str] = None
    description: Optional[str] = None
    is_active: bool = True
    sort_order: int = 0
    source: Optional[str] = None


class ModuleCatalogResponse(BaseModel):
    items: List[ModuleOut]
    total: int


class CompanyModuleOut(BaseModel):
    key: str
    label: str
    name: str
    category: Optional[str] = None
    description: Optional[str] = None
    catalog_active: bool = True
    plan_enabled: bool
    override: Optional[bool] = None
    enabled: bool
    source: str
    sort_order: int = 0


class CompanyModulesResponse(BaseModel):
    company_id: int
    tenant_id: str
    company_status: str
    restricted: bool
    plan_id: Optional[int] = None
    plan_code: Optional[str] = None
    plan_name: Optional[str] = None
    subscription_id: Optional[int] = None
    subscription_status: Optional[str] = None
    items: List[CompanyModuleOut]
    total: int


class CompanyModulesUpdateRequest(BaseModel):
    modules: List[CompanyModuleOverrideIn] = []


class CompanyModuleToggleRequest(BaseModel):
    is_enabled: bool


class CompanyOnboardingResponse(BaseModel):
    company: CompanyOut
    subscription: Optional[SubscriptionOut] = None
    modules: CompanyModulesResponse
    admin: Optional[CompanyAdminOut] = None


class CompanyListResponse(BaseModel):
    items: List[CompanyOut]
    total: int
    page: int
    page_size: int
    statuses: List[str]


class AuditLogListResponse(BaseModel):
    items: List[AuditLogOut]
    total: int
    page: int
    page_size: int


class SessionListResponse(BaseModel):
    items: List[SessionOut]
    total: int


class LoginHistoryResponse(BaseModel):
    items: List[LoginAttemptOut]
    total: int


# ---------------------------------------------------------------------------
# Phase 5 platform billing
# ---------------------------------------------------------------------------


class InvoiceCreateRequest(BaseModel):
    company_id: int
    subscription_id: Optional[int] = None
    description: Optional[str] = Field(default=None, max_length=255)
    subtotal: float = Field(ge=0)
    tax_amount: float = Field(default=0, ge=0)
    currency: Optional[str] = Field(default=None, max_length=10)
    status: Optional[str] = Field(default=None, max_length=30)
    issue_date: Optional[datetime] = None
    due_date: Optional[datetime] = None
    period_start: Optional[datetime] = None
    period_end: Optional[datetime] = None
    notes: Optional[str] = None


class InvoiceUpdateRequest(BaseModel):
    description: Optional[str] = Field(default=None, max_length=255)
    subtotal: Optional[float] = Field(default=None, ge=0)
    tax_amount: Optional[float] = Field(default=None, ge=0)
    currency: Optional[str] = Field(default=None, max_length=10)
    status: Optional[str] = Field(default=None, max_length=30)
    issue_date: Optional[datetime] = None
    due_date: Optional[datetime] = None
    period_start: Optional[datetime] = None
    period_end: Optional[datetime] = None
    notes: Optional[str] = None


class InvoiceOut(BaseModel):
    id: int
    company_id: int
    company_name: Optional[str] = None
    company_tenant_id: Optional[str] = None
    subscription_id: Optional[int] = None
    invoice_number: str
    status: str
    currency: str
    description: Optional[str] = None
    subtotal: float
    tax_amount: float
    total_amount: float
    amount_paid: float
    outstanding: float
    issue_date: Optional[datetime] = None
    due_date: Optional[datetime] = None
    period_start: Optional[datetime] = None
    period_end: Optional[datetime] = None
    paid_at: Optional[datetime] = None
    voided_at: Optional[datetime] = None
    notes: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class InvoiceListResponse(BaseModel):
    items: List[InvoiceOut]
    total: int
    page: int
    page_size: int
    statuses: List[str]


class PaymentCreateRequest(BaseModel):
    company_id: int
    invoice_id: Optional[int] = None
    amount: float = Field(gt=0)
    currency: Optional[str] = Field(default=None, max_length=10)
    gateway: Optional[str] = Field(default=None, max_length=30)
    reference: Optional[str] = Field(default=None, max_length=255)
    method: Optional[str] = Field(default=None, max_length=50)
    status: Optional[str] = Field(default=None, max_length=30)
    paid_at: Optional[datetime] = None
    notes: Optional[str] = None
    failure_reason: Optional[str] = Field(default=None, max_length=500)


class PaymentStatusUpdateRequest(BaseModel):
    status: str = Field(min_length=1, max_length=30)
    failure_reason: Optional[str] = Field(default=None, max_length=500)


class PaymentOut(BaseModel):
    id: int
    company_id: int
    company_name: Optional[str] = None
    invoice_id: Optional[int] = None
    invoice_number: Optional[str] = None
    payment_number: str
    gateway: str
    reference: Optional[str] = None
    status: str
    currency: str
    amount: float
    method: Optional[str] = None
    paid_at: Optional[datetime] = None
    failure_reason: Optional[str] = None
    refunded_at: Optional[datetime] = None
    notes: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class PaymentListResponse(BaseModel):
    items: List[PaymentOut]
    total: int
    page: int
    page_size: int
    statuses: List[str]
    gateways: List[str]


class SubscriptionHistoryOut(BaseModel):
    id: int
    subscription_id: int
    company_id: int
    plan_id: Optional[int] = None
    event: str
    from_status: Optional[str] = None
    to_status: Optional[str] = None
    from_plan_id: Optional[int] = None
    to_plan_id: Optional[int] = None
    amount: Optional[float] = None
    currency: Optional[str] = None
    effective_at: Optional[datetime] = None
    details: Optional[Any] = None
    actor_id: Optional[int] = None
    actor_username: Optional[str] = None
    created_at: Optional[datetime] = None


# ---------------------------------------------------------------------------
# Phase 5 branding and domains
# ---------------------------------------------------------------------------


class BrandingUpdateRequest(BaseModel):
    brand_primary_color: Optional[str] = Field(default=None, max_length=20)
    brand_accent_color: Optional[str] = Field(default=None, max_length=20)
    login_header: Optional[str] = Field(default=None, max_length=255)
    logo_url: Optional[str] = Field(default=None, max_length=500)
    domain: Optional[str] = Field(default=None, max_length=255)
    subdomain: Optional[str] = Field(default=None, max_length=100)


class BrandingOut(BaseModel):
    company_id: int
    tenant_id: str
    company_name: str
    company_status: str
    logo_url: Optional[str] = None
    brand_primary_color: Optional[str] = None
    brand_accent_color: Optional[str] = None
    login_header: Optional[str] = None
    domain: Optional[str] = None
    subdomain: Optional[str] = None
    domain_status: str
    domain_verified_at: Optional[datetime] = None
    domain_last_checked_at: Optional[datetime] = None
    expected_url: Optional[str] = None
    verification: dict = {}
    updated_at: Optional[datetime] = None


class DomainCheckResponse(BaseModel):
    domain: Optional[str] = None
    status: str
    addresses: List[str] = []
    txt_records: List[str] = []
    expected_txt: Optional[str] = None
    verification_record: Optional[str] = None
    verified: bool = False
    checked_at: Optional[datetime] = None


# ---------------------------------------------------------------------------
# Phase 6 notifications
# ---------------------------------------------------------------------------


class NotificationCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    body: str = Field(min_length=1)
    audience: str = Field(default="ALL", max_length=30)
    priority: str = Field(default="INFO", max_length=20)
    plan_id: Optional[int] = None
    company_id: Optional[int] = None
    publish_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    status: str = Field(default="DRAFT", max_length=30)


class NotificationUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=255)
    body: Optional[str] = Field(default=None, min_length=1)
    audience: Optional[str] = Field(default=None, max_length=30)
    priority: Optional[str] = Field(default=None, max_length=20)
    plan_id: Optional[int] = None
    company_id: Optional[int] = None
    publish_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    status: Optional[str] = Field(default=None, max_length=30)


class NotificationOut(BaseModel):
    id: int
    title: str
    body: str
    audience: str
    priority: str
    status: str
    plan_id: Optional[int] = None
    plan_name: Optional[str] = None
    company_id: Optional[int] = None
    company_name: Optional[str] = None
    publish_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    published_at: Optional[datetime] = None
    created_by: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    delivery_count: int = 0
    delivery_counts: dict = {}
    read_count: int = 0
    dismissed_count: int = 0
    deliveries: Optional[List[dict]] = None


class NotificationListResponse(BaseModel):
    items: List[NotificationOut]
    total: int
    page: int
    page_size: int
    statuses: List[str]
    audiences: List[str]


class NotificationPreviewResponse(BaseModel):
    audience: str
    plan_id: Optional[int] = None
    company_id: Optional[int] = None
    total: int
    items: List[dict]


class DeliveryStatusRequest(BaseModel):
    status: str = Field(min_length=1, max_length=30)


# ---------------------------------------------------------------------------
# Phase 6 support and support access
# ---------------------------------------------------------------------------


class SupportRequestCreate(BaseModel):
    company_id: int
    subject: str = Field(min_length=1, max_length=255)
    description: str = Field(min_length=1)
    requester_name: Optional[str] = Field(default=None, max_length=150)
    requester_email: Optional[str] = Field(default=None, max_length=255)
    category: Optional[str] = Field(default=None, max_length=50)
    priority: str = Field(default="MEDIUM", max_length=20)
    assigned_to: Optional[str] = Field(default=None, max_length=100)


class SupportRequestUpdate(BaseModel):
    subject: Optional[str] = Field(default=None, min_length=1, max_length=255)
    description: Optional[str] = Field(default=None, min_length=1)
    category: Optional[str] = Field(default=None, max_length=50)
    priority: Optional[str] = Field(default=None, max_length=20)
    assigned_to: Optional[str] = Field(default=None, max_length=100)
    status: Optional[str] = Field(default=None, max_length=30)
    resolution_notes: Optional[str] = None


class SupportMessageCreate(BaseModel):
    body: str = Field(min_length=1)
    author_type: str = Field(default="SUPERADMIN", max_length=20)
    author_name: Optional[str] = Field(default=None, max_length=150)


class SupportAccessGrantRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=500)
    hours: int = Field(default=1, ge=1, le=168)
    scope: str = Field(default="READ_ONLY", max_length=20)
    request_id: Optional[int] = None


class SupportAccessRevokeRequest(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=500)


class SupportAccessOut(BaseModel):
    id: int
    request_id: Optional[int] = None
    company_id: int
    company_name: Optional[str] = None
    company_tenant_id: Optional[str] = None
    superadmin_id: Optional[int] = None
    superadmin_username: Optional[str] = None
    reason: str
    scope: str
    status: str
    granted_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None
    revoked_reason: Optional[str] = None


class SupportRequestOut(BaseModel):
    id: int
    ticket_number: str
    company_id: int
    company_name: Optional[str] = None
    company_tenant_id: Optional[str] = None
    requester_name: Optional[str] = None
    requester_email: Optional[str] = None
    subject: str
    description: str
    category: Optional[str] = None
    priority: str
    status: str
    assigned_to: Optional[str] = None
    resolution_notes: Optional[str] = None
    resolved_at: Optional[datetime] = None
    closed_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    message_count: int = 0
    messages: List[dict] = []
    access_grants: List[SupportAccessOut] = []
    active_access: bool = False


class SupportRequestListResponse(BaseModel):
    items: List[SupportRequestOut]
    total: int
    page: int
    page_size: int
    statuses: List[str]
    priorities: List[str]


# ---------------------------------------------------------------------------
# Phase 6 platform settings and integrations
# ---------------------------------------------------------------------------


class SettingUpdateRequest(BaseModel):
    value: Any


class PlatformSettingOut(BaseModel):
    key: str
    category: str
    type: str
    value: Any
    default: Any
    description: Optional[str] = None
    is_default: bool
    minimum: Optional[int] = None
    maximum: Optional[int] = None
    updated_by: Optional[str] = None
    updated_at: Optional[datetime] = None


class PlatformSettingsResponse(BaseModel):
    items: List[PlatformSettingOut]
    total: int
    categories: List[str]


class IntegrationConfigUpdateRequest(BaseModel):
    status: Optional[str] = Field(default=None, max_length=30)
    config_data: Optional[dict] = None


class PlatformIntegrationOut(BaseModel):
    integration_type: str
    status: str
    configured: bool
    last_tested_at: Optional[datetime] = None
    masked_config: dict = {}
    updated_at: Optional[datetime] = None


class PlatformIntegrationListResponse(BaseModel):
    company_id: int
    tenant_id: str
    company_name: str
    items: List[PlatformIntegrationOut]
    total: int


# ---------------------------------------------------------------------------
# Phase 5 platform users (Super Admin identities)
# ---------------------------------------------------------------------------


class PlatformUserCreateRequest(BaseModel):
    username: str = Field(min_length=3, max_length=100)
    email: str = Field(min_length=3, max_length=255)
    full_name: Optional[str] = Field(default=None, max_length=200)
    password: Optional[str] = Field(default=None, min_length=8, max_length=128)
    must_change_password: bool = True


class PlatformUserUpdateRequest(BaseModel):
    email: Optional[str] = Field(default=None, min_length=3, max_length=255)
    full_name: Optional[str] = Field(default=None, max_length=200)
    is_active: Optional[bool] = None
    is_locked: Optional[bool] = None


class PlatformUserPasswordResetRequest(BaseModel):
    new_password: Optional[str] = Field(default=None, min_length=8, max_length=128)
    must_change_password: bool = True


class PlatformUserOut(BaseModel):
    id: int
    username: str
    email: str
    full_name: Optional[str] = None
    is_active: bool
    is_locked: bool
    totp_enabled: bool
    must_change_password: bool
    last_login: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    # Returned exactly once when the platform generates an initial password.
    initial_password: Optional[str] = None


class PlatformUserListResponse(BaseModel):
    items: List[PlatformUserOut]
    total: int

