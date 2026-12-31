"""Local mirror and integration state for the WA HRMS Onboarding API.

WA HRMS remains the system of record for onboardings. These tables keep the
CRM-side integration credentials (encrypted), an additive mirror of onboardings
so lists and details are fast and webhook/poll events converge on one row per
WA HRMS UUID, and the webhook/event log used for idempotency and audit.
"""

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.types import JSON

from database import Base
from models.tenant import TenantMixin
from utils.timezone import get_ist_now

LongText = Text().with_variant(LONGTEXT(), "mysql")


class WahrmsOnboardingIntegration(TenantMixin, Base):
    """Singleton onboarding integration configuration and health."""

    __tablename__ = "wahrms_onboarding_integration"

    id = Column(Integer, primary_key=True, default=1)

    # Admin override. Secrets themselves are only ever stored encrypted.
    base_url = Column(String(500), nullable=True)
    api_key_encrypted = Column(Text, nullable=True)
    api_key_last4 = Column(String(8), nullable=True)
    webhook_secret_encrypted = Column(Text, nullable=True)
    webhook_secret_last4 = Column(String(8), nullable=True)

    # Cached upstream GET/PUT /settings response.
    settings_json = Column(JSON, nullable=True)
    settings_synced_at = Column(DateTime, nullable=True)

    last_event_poll_at = Column(DateTime, nullable=True)
    last_event_poll_error = Column(Text, nullable=True)

    webhook_last_received_at = Column(DateTime, nullable=True)
    webhook_last_event_type = Column(String(80), nullable=True)

    created_at = Column(DateTime, default=get_ist_now, nullable=False)
    updated_at = Column(DateTime, default=get_ist_now, onupdate=get_ist_now, nullable=False)


class WahrmsOnboardingCase(TenantMixin, Base):
    """Additive local mirror of a WA HRMS onboarding case."""

    __tablename__ = "wahrms_onboarding_cases"

    id = Column(Integer, primary_key=True, index=True)
    external_id = Column(String(64), nullable=False, unique=True, index=True)

    stage = Column(String(30), nullable=True, index=True)
    payment_status = Column(String(20), nullable=True, index=True)
    on_hold = Column(Boolean, default=False, nullable=False, index=True)
    source = Column(String(20), nullable=True, index=True)  # sales / self_serve

    company_name = Column(String(255), nullable=True, index=True)
    contact_name = Column(String(255), nullable=True)
    contact_email = Column(String(255), nullable=True, index=True)
    contact_phone = Column(String(40), nullable=True)
    requested_subdomain = Column(String(120), nullable=True)
    workspace_url = Column(String(500), nullable=True)

    plan_id = Column(String(60), nullable=True)
    billing_cycle = Column(String(30), nullable=True)
    employee_count = Column(Integer, nullable=True)
    service_type = Column(String(40), nullable=True)
    sales_agent_name = Column(String(255), nullable=True, index=True)
    lead_ref = Column(String(150), nullable=True)

    coupon_code = Column(String(80), nullable=True)
    gstin = Column(String(30), nullable=True)
    state_code = Column(String(10), nullable=True)
    city = Column(String(120), nullable=True)
    state = Column(String(120), nullable=True)
    pincode = Column(String(20), nullable=True)
    address_line1 = Column(String(255), nullable=True)
    address_line2 = Column(String(255), nullable=True)

    status = Column(String(30), nullable=True)
    subtotal_paise = Column(BigInteger, nullable=True)
    discount_paise = Column(BigInteger, nullable=True)
    total_paise = Column(BigInteger, nullable=True)
    trial_days = Column(Integer, nullable=True)
    invoice_number = Column(String(120), nullable=True)

    trial_started_at = Column(DateTime, nullable=True)
    trial_ends_at = Column(DateTime, nullable=True)
    payment_link_sent_at = Column(DateTime, nullable=True)
    payment_link_expires_at = Column(DateTime, nullable=True)
    form_sent_at = Column(DateTime, nullable=True)
    form_uploaded_at = Column(DateTime, nullable=True)
    paid_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    cancelled_at = Column(DateTime, nullable=True)

    organization_id = Column(String(64), nullable=True, index=True)
    slug = Column(String(120), nullable=True)

    approvals_json = Column(JSON, nullable=True)
    timeline_json = Column(JSON, nullable=True)
    raw_data = Column(JSON, nullable=True)

    source_created_at = Column(DateTime, nullable=True, index=True)
    source_updated_at = Column(DateTime, nullable=True, index=True)
    last_event_at = Column(DateTime, nullable=True, index=True)
    synced_at = Column(DateTime, default=get_ist_now, nullable=False)
    created_at = Column(DateTime, default=get_ist_now, nullable=False)
    updated_at = Column(DateTime, default=get_ist_now, onupdate=get_ist_now, nullable=False)

    __table_args__ = (
        Index("ix_wahrms_onboarding_cases_stage_updated", "stage", "source_updated_at"),
        Index("ix_wahrms_onboarding_cases_agent_updated", "sales_agent_name", "source_updated_at"),
    )


class WahrmsOnboardingWebhookEvent(TenantMixin, Base):
    """Stored webhook/poll event, idempotent by WAHRMS-Event-Id."""

    __tablename__ = "wahrms_onboarding_webhook_events"

    id = Column(Integer, primary_key=True, index=True)
    event_id = Column(String(191), nullable=False, unique=True, index=True)
    delivery_id = Column(String(191), nullable=True, index=True)
    event_type = Column(String(80), nullable=False, index=True)
    event_created_at = Column(DateTime, nullable=True, index=True)
    sequence = Column(BigInteger, nullable=True, index=True)

    source = Column(String(20), nullable=False, default="webhook", index=True)
    status = Column(String(30), nullable=False, default="pending", index=True)
    error = Column(Text, nullable=True)

    onboarding_external_id = Column(String(64), nullable=True, index=True)

    payload = Column(LongText, nullable=True)
    headers_json = Column(JSON, nullable=True)

    received_at = Column(DateTime, default=get_ist_now, nullable=False, index=True)
    processed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=get_ist_now, nullable=False)
    updated_at = Column(DateTime, default=get_ist_now, onupdate=get_ist_now, nullable=False)


class WahrmsOnboardingWebhookRejection(TenantMixin, Base):
    """Invalid onboarding webhook attempts, kept without trusting their contents."""

    __tablename__ = "wahrms_onboarding_webhook_rejections"

    id = Column(Integer, primary_key=True, index=True)
    reason = Column(String(120), nullable=False, index=True)
    remote_ip = Column(String(80), nullable=True)
    signature_header = Column(String(500), nullable=True)
    body_sha256 = Column(String(64), nullable=True)
    received_at = Column(DateTime, default=get_ist_now, nullable=False, index=True)


class WahrmsOnboardingSyncCheckpoint(TenantMixin, Base):
    """Durable polling cursor (nextAfter) for the onboarding event stream."""

    __tablename__ = "wahrms_onboarding_sync_checkpoints"

    id = Column(Integer, primary_key=True, index=True)
    checkpoint_key = Column(String(80), nullable=False, unique=True, index=True)
    last_after = Column(BigInteger, nullable=False, default=0)
    last_success_at = Column(DateTime, nullable=True)
    last_attempt_at = Column(DateTime, nullable=True)
    last_error = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=get_ist_now, onupdate=get_ist_now, nullable=False)
