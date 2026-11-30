"""Platform-owned tables for the SaaS Super Admin portal.

These tables are intentionally separate from the company CRM tables. They are
never exposed through company CRM routers. Phase 1 adds identity, session,
login-history, password-reset, audit and company-registry tables. Phase 2 adds
the plan and subscription base tables only; billing, invoices, payments,
modules and their UI/workflows arrive in later phases.
"""

from datetime import datetime

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from database import Base


# Company lifecycle values used by the registry and dashboard.
COMPANY_STATUS_TRIAL = "TRIAL"
COMPANY_STATUS_ACTIVE = "ACTIVE"
COMPANY_STATUS_SUSPENDED = "SUSPENDED"
COMPANY_STATUS_EXPIRED = "EXPIRED"
COMPANY_STATUS_DEACTIVATED = "DEACTIVATED"

COMPANY_STATUSES = (
    COMPANY_STATUS_TRIAL,
    COMPANY_STATUS_ACTIVE,
    COMPANY_STATUS_SUSPENDED,
    COMPANY_STATUS_EXPIRED,
    COMPANY_STATUS_DEACTIVATED,
)

# Plan and subscription lifecycle values. Phase 2 creates the base tables
# only. No price, trial length, feature or subscription row is seeded because
# the real commercial terms have not been supplied yet.
PLAN_STATUS_ACTIVE = "ACTIVE"
PLAN_STATUS_INACTIVE = "INACTIVE"
PLAN_STATUS_ARCHIVED = "ARCHIVED"

PLAN_STATUSES = (
    PLAN_STATUS_ACTIVE,
    PLAN_STATUS_INACTIVE,
    PLAN_STATUS_ARCHIVED,
)

BILLING_CYCLE_MONTHLY = "MONTHLY"
BILLING_CYCLE_YEARLY = "YEARLY"
BILLING_CYCLE_CUSTOM = "CUSTOM"

BILLING_CYCLES = (
    BILLING_CYCLE_MONTHLY,
    BILLING_CYCLE_YEARLY,
    BILLING_CYCLE_CUSTOM,
)

SUBSCRIPTION_STATUS_TRIAL = "TRIAL"
SUBSCRIPTION_STATUS_ACTIVE = "ACTIVE"
SUBSCRIPTION_STATUS_PAST_DUE = "PAST_DUE"
SUBSCRIPTION_STATUS_SUSPENDED = "SUSPENDED"
SUBSCRIPTION_STATUS_CANCELLED = "CANCELLED"
SUBSCRIPTION_STATUS_EXPIRED = "EXPIRED"

SUBSCRIPTION_STATUSES = (
    SUBSCRIPTION_STATUS_TRIAL,
    SUBSCRIPTION_STATUS_ACTIVE,
    SUBSCRIPTION_STATUS_PAST_DUE,
    SUBSCRIPTION_STATUS_SUSPENDED,
    SUBSCRIPTION_STATUS_CANCELLED,
    SUBSCRIPTION_STATUS_EXPIRED,
)

# Phase 5 platform billing lifecycle. These values belong to the platform
# invoice/payment ledger, never to the CRM Finance tables.
INVOICE_STATUS_DRAFT = "DRAFT"
INVOICE_STATUS_SENT = "SENT"
INVOICE_STATUS_PAID = "PAID"
INVOICE_STATUS_OVERDUE = "OVERDUE"
INVOICE_STATUS_VOID = "VOID"

INVOICE_STATUSES = (
    INVOICE_STATUS_DRAFT,
    INVOICE_STATUS_SENT,
    INVOICE_STATUS_PAID,
    INVOICE_STATUS_OVERDUE,
    INVOICE_STATUS_VOID,
)

PAYMENT_STATUS_PENDING = "PENDING"
PAYMENT_STATUS_SUCCEEDED = "SUCCEEDED"
PAYMENT_STATUS_FAILED = "FAILED"
PAYMENT_STATUS_REFUNDED = "REFUNDED"

PAYMENT_STATUSES = (
    PAYMENT_STATUS_PENDING,
    PAYMENT_STATUS_SUCCEEDED,
    PAYMENT_STATUS_FAILED,
    PAYMENT_STATUS_REFUNDED,
)

PAYMENT_GATEWAYS = (
    "MANUAL",
    "BANK_TRANSFER",
    "UPI",
    "CARD",
    "RAZORPAY",
    "STRIPE",
    "OTHER",
)

# Phase 6 platform notifications.
NOTIFICATION_STATUS_DRAFT = "DRAFT"
NOTIFICATION_STATUS_SCHEDULED = "SCHEDULED"
NOTIFICATION_STATUS_PUBLISHED = "PUBLISHED"
NOTIFICATION_STATUS_ARCHIVED = "ARCHIVED"

NOTIFICATION_STATUSES = (
    NOTIFICATION_STATUS_DRAFT,
    NOTIFICATION_STATUS_SCHEDULED,
    NOTIFICATION_STATUS_PUBLISHED,
    NOTIFICATION_STATUS_ARCHIVED,
)

NOTIFICATION_AUDIENCE_ALL = "ALL"
NOTIFICATION_AUDIENCE_ACTIVE = "ACTIVE"
NOTIFICATION_AUDIENCE_TRIAL = "TRIAL"
NOTIFICATION_AUDIENCE_PLAN = "PLAN"
NOTIFICATION_AUDIENCE_COMPANY = "COMPANY"

NOTIFICATION_AUDIENCES = (
    NOTIFICATION_AUDIENCE_ALL,
    NOTIFICATION_AUDIENCE_ACTIVE,
    NOTIFICATION_AUDIENCE_TRIAL,
    NOTIFICATION_AUDIENCE_PLAN,
    NOTIFICATION_AUDIENCE_COMPANY,
)

NOTIFICATION_PRIORITIES = ("INFO", "WARNING", "CRITICAL")

DELIVERY_STATUS_PENDING = "PENDING"
DELIVERY_STATUS_DELIVERED = "DELIVERED"
DELIVERY_STATUS_READ = "READ"
DELIVERY_STATUS_DISMISSED = "DISMISSED"

DELIVERY_STATUSES = (
    DELIVERY_STATUS_PENDING,
    DELIVERY_STATUS_DELIVERED,
    DELIVERY_STATUS_READ,
    DELIVERY_STATUS_DISMISSED,
)

# Phase 6 support and support-access lifecycle.
SUPPORT_STATUS_OPEN = "OPEN"
SUPPORT_STATUS_IN_PROGRESS = "IN_PROGRESS"
SUPPORT_STATUS_WAITING_CUSTOMER = "WAITING_CUSTOMER"
SUPPORT_STATUS_RESOLVED = "RESOLVED"
SUPPORT_STATUS_CLOSED = "CLOSED"

SUPPORT_STATUSES = (
    SUPPORT_STATUS_OPEN,
    SUPPORT_STATUS_IN_PROGRESS,
    SUPPORT_STATUS_WAITING_CUSTOMER,
    SUPPORT_STATUS_RESOLVED,
    SUPPORT_STATUS_CLOSED,
)

SUPPORT_PRIORITIES = ("LOW", "MEDIUM", "HIGH", "URGENT")

SUPPORT_ACCESS_SCOPE_READ_ONLY = "READ_ONLY"
SUPPORT_ACCESS_SCOPE_READ_WRITE = "READ_WRITE"

SUPPORT_ACCESS_SCOPES = (
    SUPPORT_ACCESS_SCOPE_READ_ONLY,
    SUPPORT_ACCESS_SCOPE_READ_WRITE,
)

# Domain verification is operational metadata only. The application never
# claims a certificate or DNS record is live without a real check.
DOMAIN_STATUS_NOT_CONFIGURED = "NOT_CONFIGURED"
DOMAIN_STATUS_PENDING = "PENDING"
DOMAIN_STATUS_VERIFIED = "VERIFIED"
DOMAIN_STATUS_FAILED = "FAILED"

DOMAIN_STATUSES = (
    DOMAIN_STATUS_NOT_CONFIGURED,
    DOMAIN_STATUS_PENDING,
    DOMAIN_STATUS_VERIFIED,
    DOMAIN_STATUS_FAILED,
)


class PlatformCompany(Base):
    """Tenant registry / company profile.

    Phase 1 stores the tenant profile only. CRM tables are linked to a tenant
    in Phase 2; no user, lead, file or query uses this row for authorization
    yet.
    """

    __tablename__ = "platform_companies"

    id = Column(Integer, primary_key=True, index=True)
    # Opaque, immutable public tenant identifier. Never used as an
    # authorization input from the browser in later phases.
    tenant_id = Column(String(64), unique=True, index=True, nullable=False)

    name = Column(String(200), nullable=False)
    legal_name = Column(String(250), nullable=True)
    slug = Column(String(100), unique=True, index=True, nullable=False)
    logo_url = Column(String(500), nullable=True)

    email = Column(String(255), nullable=True)
    contact_person = Column(String(150), nullable=True)
    contact_number = Column(String(50), nullable=True)

    address = Column(String(500), nullable=True)
    city = Column(String(100), nullable=True)
    state = Column(String(100), nullable=True)
    country = Column(String(100), nullable=True, default="India")
    gstin = Column(String(30), nullable=True)
    website = Column(String(255), nullable=True)

    domain = Column(String(255), nullable=True)
    subdomain = Column(String(100), nullable=True)
    # Phase 5 white-label branding and domain verification metadata. Colours
    # are optional so the platform never invents a tenant brand.
    brand_primary_color = Column(String(20), nullable=True)
    brand_accent_color = Column(String(20), nullable=True)
    login_header = Column(String(255), nullable=True)
    domain_status = Column(
        String(30), nullable=False, default=DOMAIN_STATUS_NOT_CONFIGURED
    )
    domain_verified_at = Column(DateTime, nullable=True)
    domain_last_checked_at = Column(DateTime, nullable=True)

    timezone = Column(String(64), nullable=False, default="Asia/Kolkata")
    currency = Column(String(10), nullable=False, default="INR")
    date_format = Column(String(30), nullable=False, default="DD/MM/YYYY")

    status = Column(
        String(30), nullable=False, default=COMPANY_STATUS_ACTIVE, index=True
    )
    is_active = Column(Boolean, nullable=False, default=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    subscriptions = relationship(
        "PlatformSubscription",
        back_populates="company",
        cascade="all, delete-orphan",
    )


class PlatformPlan(Base):
    """A commercial plan definition owned by the platform.

    Money fields are nullable on purpose. Phase 2 only creates the base table;
    actual prices, trial lengths and feature lists must come from real approved
    commercial terms, never from seed data invented by the application.
    """

    __tablename__ = "platform_plans"

    id = Column(Integer, primary_key=True, index=True)
    code = Column(String(50), unique=True, index=True, nullable=False)
    name = Column(String(150), nullable=False)
    description = Column(Text, nullable=True)

    status = Column(
        String(30), nullable=False, default=PLAN_STATUS_ACTIVE, index=True
    )
    billing_cycle = Column(
        String(30), nullable=False, default=BILLING_CYCLE_MONTHLY
    )
    currency = Column(String(10), nullable=False, default="INR")

    base_price = Column(Numeric(12, 2), nullable=True)
    per_user_price = Column(Numeric(12, 2), nullable=True)
    trial_days = Column(Integer, nullable=True)

    # Nullable quota columns. ``NULL`` means "not configured / unlimited" so
    # the platform never invents a commercial limit for a plan that has not
    # been explicitly priced and packaged.
    max_users = Column(Integer, nullable=True)
    max_leads = Column(Integer, nullable=True)
    max_storage_gb = Column(Integer, nullable=True)

    features_json = Column(Text, nullable=True)
    module_keys_json = Column(Text, nullable=True)

    is_public = Column(Boolean, nullable=False, default=True)
    sort_order = Column(Integer, nullable=False, default=0)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    subscriptions = relationship("PlatformSubscription", back_populates="plan")


class PlatformSubscription(Base):
    """A company's subscription to a platform plan.

    A company may have more than one subscription over its lifetime, so there
    is no unique constraint on ``company_id``. ``plan_id`` is nullable to allow
    a custom/negotiated subscription without inventing a catalogue plan row.
    """

    __tablename__ = "platform_subscriptions"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(
        Integer,
        ForeignKey("platform_companies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    plan_id = Column(
        Integer,
        ForeignKey("platform_plans.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    subscription_number = Column(
        String(64), unique=True, index=True, nullable=False
    )
    status = Column(
        String(30),
        nullable=False,
        default=SUBSCRIPTION_STATUS_TRIAL,
        index=True,
    )
    billing_cycle = Column(
        String(30), nullable=False, default=BILLING_CYCLE_MONTHLY
    )
    currency = Column(String(10), nullable=False, default="INR")
    amount = Column(Numeric(12, 2), nullable=True)

    trial_start = Column(DateTime, nullable=True)
    trial_end = Column(DateTime, nullable=True)
    start_date = Column(DateTime, nullable=True)
    current_period_start = Column(DateTime, nullable=True)
    current_period_end = Column(DateTime, nullable=True, index=True)
    cancelled_at = Column(DateTime, nullable=True)

    notes = Column(Text, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    company = relationship("PlatformCompany", back_populates="subscriptions")
    plan = relationship("PlatformPlan", back_populates="subscriptions")


class PlatformModule(Base):
    """Catalog of platform feature modules.

    The catalog is platform metadata, not commercial packaging. A plan or a
    company references module keys; prices and quotas stay on the plan row and
    are never seeded by the application.
    """

    __tablename__ = "platform_modules"

    id = Column(Integer, primary_key=True, index=True)
    key = Column(String(50), unique=True, index=True, nullable=False)
    name = Column(String(150), nullable=False)
    description = Column(Text, nullable=True)
    category = Column(String(50), nullable=True, index=True)
    is_active = Column(Boolean, nullable=False, default=True, index=True)
    sort_order = Column(Integer, nullable=False, default=0)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )


class PlatformCompanyModule(Base):
    """Effective module entitlement for one company.

    A row is an explicit override of the plan entitlement. When no row exists,
    the company inherits the module keys stored on its current plan. A disabled
    row always wins, which lets the Super Admin turn a module off without
    editing the plan.
    """

    __tablename__ = "platform_company_modules"
    __table_args__ = (
        UniqueConstraint(
            "company_id", "module_key", name="uq_platform_company_module"
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(
        Integer,
        ForeignKey("platform_companies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    module_key = Column(String(50), nullable=False, index=True)
    is_enabled = Column(Boolean, nullable=False, default=True)
    source = Column(String(30), nullable=False, default="OVERRIDE")
    enabled_at = Column(DateTime, nullable=True)
    disabled_at = Column(DateTime, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    company = relationship("PlatformCompany", backref="module_entitlements")


class SuperAdmin(Base):
    """Platform super administrator identity.

    Deliberately not related to ``users`` or ``employees``: a company Admin can
    never become a Super Admin through a CRM role change.
    """

    __tablename__ = "superadmins"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(100), unique=True, index=True, nullable=False)
    email = Column(String(255), unique=True, index=True, nullable=False)
    hashed_password = Column(String(255), nullable=False)
    full_name = Column(String(200), nullable=True)

    is_active = Column(Boolean, nullable=False, default=True)
    is_locked = Column(Boolean, nullable=False, default=False)
    failed_login_attempts = Column(Integer, nullable=False, default=0)
    locked_until = Column(DateTime, nullable=True)

    # TOTP secret is stored encrypted (Fernet derived from the Super Admin
    # signing key). It is returned in plain text only once during setup.
    totp_secret = Column(String(500), nullable=True)
    totp_enabled = Column(Boolean, nullable=False, default=False)

    must_change_password = Column(Boolean, nullable=False, default=False)
    password_changed_at = Column(DateTime, nullable=True)
    last_login = Column(DateTime, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    sessions = relationship(
        "SuperAdminSession",
        back_populates="superadmin",
        cascade="all, delete-orphan",
    )


class SuperAdminSession(Base):
    """A revocable Super Admin login session.

    The JWT carries the session ``jti``. A token is rejected as soon as the
    matching session is revoked or expires, independent of JWT expiry.
    """

    __tablename__ = "superadmin_sessions"

    id = Column(Integer, primary_key=True, index=True)
    superadmin_id = Column(
        Integer,
        ForeignKey("superadmins.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    jti = Column(String(64), unique=True, index=True, nullable=False)

    ip_address = Column(String(64), nullable=True)
    user_agent = Column(String(500), nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    last_seen_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=False, index=True)
    revoked_at = Column(DateTime, nullable=True)
    revoked_reason = Column(String(100), nullable=True)

    superadmin = relationship("SuperAdmin", back_populates="sessions")


class SuperAdminLoginAttempt(Base):
    """Login history, including failed and locked attempts."""

    __tablename__ = "superadmin_login_attempts"

    id = Column(Integer, primary_key=True, index=True)
    superadmin_id = Column(
        Integer,
        ForeignKey("superadmins.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    username = Column(String(255), nullable=False, index=True)
    success = Column(Boolean, nullable=False, default=False)
    failure_reason = Column(String(100), nullable=True)
    ip_address = Column(String(64), nullable=True)
    user_agent = Column(String(500), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)


class SuperAdminPasswordReset(Base):
    """Single-use password reset link state.

    Only a SHA-256 hash of the reset token is stored. The plain token exists
    solely in the email/link handed to the Super Admin.
    """

    __tablename__ = "superadmin_password_resets"

    id = Column(Integer, primary_key=True, index=True)
    superadmin_id = Column(
        Integer,
        ForeignKey("superadmins.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_hash = Column(String(64), unique=True, index=True, nullable=False)
    requested_ip = Column(String(64), nullable=True)
    expires_at = Column(DateTime, nullable=False, index=True)
    used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class SuperAdminAuditLog(Base):
    """Append-only platform audit trail.

    ``details`` is JSON text. Helpers must sanitize it; passwords, tokens,
    API keys and webhook secrets are never written.
    """

    __tablename__ = "superadmin_audit_logs"

    id = Column(Integer, primary_key=True, index=True)
    actor_id = Column(Integer, nullable=True, index=True)
    actor_username = Column(String(100), nullable=True, index=True)
    action = Column(String(100), nullable=False, index=True)
    target_type = Column(String(50), nullable=True)
    target_id = Column(String(64), nullable=True)
    target_tenant_id = Column(String(64), nullable=True, index=True)
    details = Column(Text, nullable=True)
    ip_address = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)


class PlatformSubscriptionHistory(Base):
    """Append-only commercial history for a subscription.

    The current subscription row is mutable. This table preserves every
    lifecycle event (creation, plan change, status change, cancellation and
    payment linkage) so commercial history cannot be rewritten.
    """

    __tablename__ = "platform_subscription_history"

    id = Column(Integer, primary_key=True, index=True)
    subscription_id = Column(
        Integer,
        ForeignKey("platform_subscriptions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    company_id = Column(
        Integer,
        ForeignKey("platform_companies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    plan_id = Column(
        Integer,
        ForeignKey("platform_plans.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    event = Column(String(50), nullable=False, index=True)
    from_status = Column(String(30), nullable=True)
    to_status = Column(String(30), nullable=True)
    from_plan_id = Column(Integer, nullable=True)
    to_plan_id = Column(Integer, nullable=True)
    amount = Column(Numeric(12, 2), nullable=True)
    currency = Column(String(10), nullable=True)
    effective_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    details = Column(Text, nullable=True)
    actor_id = Column(Integer, nullable=True)
    actor_username = Column(String(100), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)


class PlatformInvoice(Base):
    """Platform subscription invoice, separate from CRM Finance invoices.

    No CRM ``Payment``, ``Quotation`` or ``CustomerSubscription`` row is read
    or written by the platform billing service. ``subtotal`` and ``tax_amount``
    are explicit values supplied by the operator; the application never invents
    a tax rate.
    """

    __tablename__ = "platform_invoices"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(
        Integer,
        ForeignKey("platform_companies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    subscription_id = Column(
        Integer,
        ForeignKey("platform_subscriptions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    invoice_number = Column(String(64), unique=True, index=True, nullable=False)
    status = Column(
        String(30), nullable=False, default=INVOICE_STATUS_DRAFT, index=True
    )
    currency = Column(String(10), nullable=False, default="INR")

    description = Column(String(255), nullable=True)
    subtotal = Column(Numeric(12, 2), nullable=False, default=0)
    tax_amount = Column(Numeric(12, 2), nullable=False, default=0)
    total_amount = Column(Numeric(12, 2), nullable=False, default=0)
    amount_paid = Column(Numeric(12, 2), nullable=False, default=0)

    issue_date = Column(DateTime, nullable=True, index=True)
    due_date = Column(DateTime, nullable=True, index=True)
    period_start = Column(DateTime, nullable=True)
    period_end = Column(DateTime, nullable=True)
    paid_at = Column(DateTime, nullable=True)
    voided_at = Column(DateTime, nullable=True)
    notes = Column(Text, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    company = relationship("PlatformCompany", backref="platform_invoices")
    payments = relationship(
        "PlatformPayment",
        back_populates="invoice",
        cascade="all, delete-orphan",
    )


class PlatformPayment(Base):
    """Platform invoice payment. Never a CRM Finance payment."""

    __tablename__ = "platform_payments"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(
        Integer,
        ForeignKey("platform_companies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    invoice_id = Column(
        Integer,
        ForeignKey("platform_invoices.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    payment_number = Column(String(64), unique=True, index=True, nullable=False)
    gateway = Column(String(30), nullable=False, default="MANUAL", index=True)
    reference = Column(String(255), nullable=True, index=True)
    status = Column(
        String(30), nullable=False, default=PAYMENT_STATUS_SUCCEEDED, index=True
    )
    currency = Column(String(10), nullable=False, default="INR")
    amount = Column(Numeric(12, 2), nullable=False, default=0)
    method = Column(String(50), nullable=True)
    paid_at = Column(DateTime, nullable=True, index=True)
    failure_reason = Column(String(500), nullable=True)
    refunded_at = Column(DateTime, nullable=True)
    notes = Column(Text, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    invoice = relationship("PlatformInvoice", back_populates="payments")
    company = relationship("PlatformCompany")


class PlatformNotification(Base):
    """Platform announcement/broadcast targeted at real tenant companies."""

    __tablename__ = "platform_notifications"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(255), nullable=False)
    body = Column(Text, nullable=False)
    audience = Column(
        String(30), nullable=False, default=NOTIFICATION_AUDIENCE_ALL, index=True
    )
    priority = Column(String(20), nullable=False, default="INFO", index=True)
    status = Column(
        String(30), nullable=False, default=NOTIFICATION_STATUS_DRAFT, index=True
    )
    plan_id = Column(
        Integer,
        ForeignKey("platform_plans.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    company_id = Column(
        Integer,
        ForeignKey("platform_companies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    publish_at = Column(DateTime, nullable=True, index=True)
    expires_at = Column(DateTime, nullable=True, index=True)
    published_at = Column(DateTime, nullable=True)
    created_by = Column(String(100), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    deliveries = relationship(
        "PlatformNotificationDelivery",
        back_populates="notification",
        cascade="all, delete-orphan",
    )
    plan = relationship("PlatformPlan")
    company = relationship("PlatformCompany")


class PlatformNotificationDelivery(Base):
    """One delivery row per targeted company, so targeting is auditable."""

    __tablename__ = "platform_notification_deliveries"
    __table_args__ = (
        UniqueConstraint(
            "notification_id",
            "company_id",
            name="uq_platform_notification_company",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    notification_id = Column(
        Integer,
        ForeignKey("platform_notifications.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    company_id = Column(
        Integer,
        ForeignKey("platform_companies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status = Column(
        String(30), nullable=False, default=DELIVERY_STATUS_DELIVERED, index=True
    )
    delivered_at = Column(DateTime, nullable=True)
    read_at = Column(DateTime, nullable=True)
    dismissed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)

    notification = relationship("PlatformNotification", back_populates="deliveries")
    company = relationship("PlatformCompany")


class PlatformSupportRequest(Base):
    """Platform support ticket for a tenant company."""

    __tablename__ = "platform_support_requests"

    id = Column(Integer, primary_key=True, index=True)
    ticket_number = Column(String(64), unique=True, index=True, nullable=False)
    company_id = Column(
        Integer,
        ForeignKey("platform_companies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    requester_name = Column(String(150), nullable=True)
    requester_email = Column(String(255), nullable=True)
    subject = Column(String(255), nullable=False)
    description = Column(Text, nullable=False)
    category = Column(String(50), nullable=True, index=True)
    priority = Column(String(20), nullable=False, default="MEDIUM", index=True)
    status = Column(
        String(30), nullable=False, default=SUPPORT_STATUS_OPEN, index=True
    )
    assigned_to = Column(String(100), nullable=True)
    resolution_notes = Column(Text, nullable=True)
    resolved_at = Column(DateTime, nullable=True)
    closed_at = Column(DateTime, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    company = relationship("PlatformCompany", backref="platform_support_requests")
    messages = relationship(
        "PlatformSupportMessage",
        back_populates="request",
        cascade="all, delete-orphan",
        order_by="PlatformSupportMessage.created_at",
    )
    access_grants = relationship(
        "PlatformSupportAccess",
        back_populates="request",
        cascade="all, delete-orphan",
    )


class PlatformSupportMessage(Base):
    """Conversation entry for a platform support request."""

    __tablename__ = "platform_support_messages"

    id = Column(Integer, primary_key=True, index=True)
    request_id = Column(
        Integer,
        ForeignKey("platform_support_requests.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    author_type = Column(String(20), nullable=False, default="SUPERADMIN")
    author_name = Column(String(150), nullable=True)
    body = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)

    request = relationship("PlatformSupportRequest", back_populates="messages")


class PlatformSupportAccess(Base):
    """Explicit, reason-required, time-limited diagnostic access grant.

    A grant never creates a CRM impersonation token. It only authorises the
    platform diagnostics endpoint for the named company until ``expires_at``.
    Every grant and revocation is written to the platform audit trail.
    """

    __tablename__ = "platform_support_access"

    id = Column(Integer, primary_key=True, index=True)
    request_id = Column(
        Integer,
        ForeignKey("platform_support_requests.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    company_id = Column(
        Integer,
        ForeignKey("platform_companies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    superadmin_id = Column(
        Integer,
        ForeignKey("superadmins.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    reason = Column(String(500), nullable=False)
    scope = Column(
        String(20), nullable=False, default=SUPPORT_ACCESS_SCOPE_READ_ONLY
    )
    granted_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=False, index=True)
    revoked_at = Column(DateTime, nullable=True)
    revoked_reason = Column(String(500), nullable=True)

    request = relationship("PlatformSupportRequest", back_populates="access_grants")
    company = relationship("PlatformCompany")
    superadmin = relationship("SuperAdmin")


class PlatformSetting(Base):
    """Platform operational setting. One row per key.

    Values are stored as JSON text so booleans, numbers and lists round-trip
    without string coercion. Defaults live in code and are not seeded into the
    database, so an empty table always returns the documented defaults.
    """

    __tablename__ = "platform_settings"

    id = Column(Integer, primary_key=True, index=True)
    key = Column(String(100), unique=True, index=True, nullable=False)
    category = Column(String(50), nullable=False, default="general", index=True)
    value_json = Column(Text, nullable=True)
    description = Column(String(500), nullable=True)
    updated_by = Column(String(100), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )
