"""Models for Option B voice calling (GSM/VoLTE gateway + SIP/WebRTC).

All four tables are tenant-owned (``TenantMixin``) and additive. They never
alter the existing Mobile SIM (Android) tables, DooCTI settings, call logs or
recordings.

Security notes:
- The one-time pairing code is stored as a SHA-256 hash with an expiry.
- The gateway bearer token is stored as a SHA-256 hash only.
- The webhook signing secret and the SIP password are stored encrypted with a
  dedicated key derived from ``settings.SECRET_KEY``.
- Online/offline state only changes from authenticated gateway heartbeats /
  signed webhooks, never from an admin input field.
"""

from typing import Optional

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from database import Base
from models.tenant import TenantMixin
from utils.timezone import get_ist_now


class VoiceGateway(TenantMixin, Base):
    """A paired GSM/VoLTE gateway registered to one company CRM tenant."""

    __tablename__ = "voice_gateways"
    __table_args__ = (
        Index("ix_voice_gateways_status_seen", "status", "last_heartbeat_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    # Public, opaque identifier exchanged with the gateway device and APIs.
    gateway_id = Column(String(80), nullable=False, unique=True, index=True)
    name = Column(String(150), nullable=False)
    description = Column(Text, nullable=True)

    # Admin control flag. Disabling a gateway sets status DISABLED; re-enabling
    # leaves it OFFLINE until an authenticated gateway heartbeat proves online.
    admin_enabled = Column(Boolean, nullable=False, default=True, index=True)
    # PENDING_PAIRING | OFFLINE | ONLINE | DISABLED
    status = Column(
        String(30), nullable=False, default="PENDING_PAIRING", index=True
    )
    last_status_reason = Column(String(255), nullable=True)

    # One-time pairing code (never stored in plaintext).
    pairing_code_hash = Column(String(128), nullable=True, index=True)
    pairing_code_expires_at = Column(DateTime, nullable=True)
    pairing_code_used_at = Column(DateTime, nullable=True)

    # Server-to-server credentials (stored encrypted/hashed only).
    token_hash = Column(String(128), nullable=True, index=True)
    webhook_secret_encrypted = Column(Text, nullable=True)
    webhook_secret_last4 = Column(String(8), nullable=True)

    # Reported by the gateway during pairing/heartbeat (informational).
    firmware_version = Column(String(80), nullable=True)
    software_version = Column(String(80), nullable=True)
    capabilities_json = Column(Text, nullable=True)

    last_heartbeat_at = Column(DateTime, nullable=True)
    last_connected_at = Column(DateTime, nullable=True)
    last_disconnected_at = Column(DateTime, nullable=True)
    last_seen_ip = Column(String(64), nullable=True)

    created_by_user_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=get_ist_now, nullable=False)
    updated_at = Column(
        DateTime, default=get_ist_now, onupdate=get_ist_now, nullable=False
    )

    channels = relationship(
        "VoiceGatewayChannel",
        back_populates="gateway",
        cascade="all, delete-orphan",
    )


class VoiceGatewayChannel(TenantMixin, Base):
    """One SIM / GSM channel exposed by a gateway.

    The channel's SIM phone number is the caller ID a customer sees. Routing is
    deterministic: one channel can be assigned to at most one employee (enforced
    by the assignment table's unique constraint).
    """

    __tablename__ = "voice_gateway_channels"
    __table_args__ = (
        Index(
            "ix_voice_gateway_channels_gateway_active",
            "gateway_pk",
            "is_active",
        ),
        Index(
            "ix_voice_gateway_channels_status_seen",
            "status",
            "last_seen_at",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    gateway_pk = Column(
        Integer,
        ForeignKey("voice_gateways.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Public opaque channel identifier used by APIs and the gateway heartbeat.
    channel_id = Column(String(80), nullable=False, unique=True, index=True)
    label = Column(String(120), nullable=False)

    # Actual SIM identity. ``sim_iccid`` is optional but strongly recommended.
    sim_slot = Column(Integer, nullable=True)
    sim_phone_number = Column(String(30), nullable=False)
    sim_iccid = Column(String(40), nullable=True)
    sim_carrier = Column(String(100), nullable=True)

    # SIP destination the browser softphone calls to route through this channel
    # (for example ``sip:gsm1@pbx.example`` or ``gsm1``).
    sip_dial_target = Column(String(200), nullable=False)

    # OFFLINE | ONLINE | DISABLED. ONLINE is only set from an authenticated
    # gateway heartbeat reporting the channel registered/available.
    status = Column(String(30), nullable=False, default="OFFLINE", index=True)
    is_active = Column(Boolean, nullable=False, default=True, index=True)
    last_status_reason = Column(String(255), nullable=True)
    capabilities_json = Column(Text, nullable=True)

    last_heartbeat_at = Column(DateTime, nullable=True)
    last_seen_at = Column(DateTime, nullable=True)
    last_call_at = Column(DateTime, nullable=True)

    created_at = Column(DateTime, default=get_ist_now, nullable=False)
    updated_at = Column(
        DateTime, default=get_ist_now, onupdate=get_ist_now, nullable=False
    )

    gateway = relationship("VoiceGateway", back_populates="channels")


class EmployeeVoiceAssignment(TenantMixin, Base):
    """Assigns one employee to one gateway channel (and SIP credentials).

    Unique constraints on ``employee_id`` and ``channel_pk`` guarantee one
    assignment per employee and one employee per channel. Revoking an assignment
    deletes the row (audited), freeing both slots.
    """

    __tablename__ = "employee_voice_assignments"
    __table_args__ = (
        UniqueConstraint(
            "employee_id", name="uq_employee_voice_assignments_employee"
        ),
        UniqueConstraint(
            "channel_pk", name="uq_employee_voice_assignments_channel"
        ),
        Index("ix_employee_voice_assignments_gateway", "gateway_pk"),
        Index(
            "ix_employee_voice_assignments_softphone",
            "softphone_status",
            "softphone_last_seen_at",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    employee_id = Column(
        Integer, ForeignKey("employees.id"), nullable=False, index=True
    )
    # Auth user that owns the employee (cached for owner-scoped WS events).
    user_id = Column(Integer, nullable=True, index=True)
    gateway_pk = Column(
        Integer, ForeignKey("voice_gateways.id"), nullable=False, index=True
    )
    channel_pk = Column(
        Integer, ForeignKey("voice_gateway_channels.id"), nullable=False, index=True
    )

    sip_username = Column(String(100), nullable=False, unique=True, index=True)
    # Stored encrypted; only returned by the owner-only no-store credentials
    # endpoint. Never included in admin listings.
    sip_password_encrypted = Column(Text, nullable=False)
    sip_password_last4 = Column(String(8), nullable=True)
    sip_domain = Column(String(180), nullable=True)
    sip_ws_url = Column(String(300), nullable=True)

    is_active = Column(Boolean, nullable=False, default=True, index=True)
    # ONLINE | OFFLINE. Derived from authenticated owner heartbeats only.
    softphone_status = Column(
        String(30), nullable=False, default="OFFLINE", index=True
    )
    softphone_state = Column(String(40), nullable=True)
    softphone_last_seen_at = Column(DateTime, nullable=True)
    softphone_last_connected_at = Column(DateTime, nullable=True)
    softphone_last_disconnected_at = Column(DateTime, nullable=True)
    softphone_last_error = Column(String(255), nullable=True)
    softphone_audio_supported = Column(Boolean, nullable=True)

    created_by_user_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=get_ist_now, nullable=False)
    updated_at = Column(
        DateTime, default=get_ist_now, onupdate=get_ist_now, nullable=False
    )

    employee = relationship("Employee")
    gateway = relationship("VoiceGateway")
    channel = relationship("VoiceGatewayChannel")


class VoiceCallSession(TenantMixin, Base):
    """One CRM-tracked gateway call session.

    Authoritative lifecycle state comes from the authenticated gateway webhook.
    Browser/SIP/audio observations are stored separately (``browser_*``) and
    never invent connected/ended states.

    ``active_employee_key`` / ``active_channel_key`` are unique while a session
    is active and cleared on terminal status, preventing two concurrent calls
    for the same employee or channel across the DB (SQLite and MySQL allow
    multiple NULLs in a unique index).
    """

    __tablename__ = "voice_call_sessions"
    __table_args__ = (
        UniqueConstraint(
            "employee_id",
            "idempotency_key",
            name="uq_voice_call_sessions_employee_idempotency",
        ),
        Index(
            "ix_voice_call_sessions_employee_status",
            "employee_id",
            "status",
        ),
        Index(
            "ix_voice_call_sessions_gateway_status",
            "gateway_pk",
            "status",
        ),
        Index(
            "ix_voice_call_sessions_channel_created",
            "channel_pk",
            "created_at",
        ),
        Index("ix_voice_call_sessions_status_updated", "status", "updated_at"),
        Index("ix_voice_call_sessions_sip_call", "sip_call_id"),
    )

    id = Column(Integer, primary_key=True, index=True)
    # CRM idempotency key and CallLog.provider_call_id.
    session_id = Column(String(100), nullable=False, unique=True, index=True)
    idempotency_key = Column(String(140), nullable=False)

    employee_id = Column(
        Integer, ForeignKey("employees.id"), nullable=False, index=True
    )
    user_id = Column(Integer, nullable=True, index=True)

    gateway_pk = Column(
        Integer, ForeignKey("voice_gateways.id"), nullable=True, index=True
    )
    channel_pk = Column(
        Integer, ForeignKey("voice_gateway_channels.id"), nullable=True, index=True
    )
    # Optional link; assignment deletions must not erase call history.
    assignment_pk = Column(Integer, nullable=True)

    # Snapshot of routing metadata at creation time.
    gateway_id = Column(String(80), nullable=True)
    channel_id = Column(String(80), nullable=True)
    gateway_name = Column(String(150), nullable=True)
    channel_label = Column(String(120), nullable=True)
    sim_slot = Column(Integer, nullable=True)
    sim_phone_number = Column(String(30), nullable=True)
    sim_iccid = Column(String(40), nullable=True)
    sim_carrier = Column(String(100), nullable=True)
    sip_username = Column(String(100), nullable=True)
    sip_dial_target = Column(String(200), nullable=True)

    direction = Column(String(20), nullable=False, default="OUTBOUND")
    calling_method = Column(
        String(40), nullable=False, default="VOICE_GATEWAY"
    )
    call_origin = Column(String(80), nullable=True)

    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=True, index=True)
    customer_poc_id = Column(Integer, nullable=True)
    lead_name = Column(String(150), nullable=True)
    customer_name = Column(String(180), nullable=True)
    customer_phone = Column(String(40), nullable=True)
    employee_name = Column(String(150), nullable=True)
    notes = Column(Text, nullable=True)

    # CREATED | INVITING | RINGING | CONNECTED | ENDED | FAILED | CANCELLED
    status = Column(String(30), nullable=False, default="CREATED", index=True)
    outcome = Column(String(30), nullable=True)
    failure_code = Column(String(60), nullable=True)
    failure_message = Column(Text, nullable=True)
    status_history_json = Column(Text, nullable=True)

    # Unique active call slots (set while non-terminal, cleared on terminal).
    active_employee_key = Column(String(80), nullable=True, unique=True)
    active_channel_key = Column(String(80), nullable=True, unique=True)

    # Gateway / SIP evidence.
    sip_call_id = Column(String(200), nullable=True)
    gateway_call_id = Column(String(180), nullable=True)
    gateway_confirmed_at = Column(DateTime, nullable=True)
    gateway_last_event_at = Column(DateTime, nullable=True)
    gateway_last_event_id = Column(String(140), nullable=True)
    gateway_events_json = Column(Text, nullable=True)
    gateway_evidence = Column(String(80), nullable=True)

    # Authoritative timing (only from gateway-confirmed events).
    started_at = Column(DateTime, nullable=True)
    ringing_at = Column(DateTime, nullable=True)
    answered_at = Column(DateTime, nullable=True)
    ended_at = Column(DateTime, nullable=True)
    duration_seconds = Column(Integer, nullable=False, default=0)

    # Browser/SIP/WebRTC observations. Never authoritative for call status.
    browser_state = Column(String(40), nullable=True)
    browser_audio_status = Column(String(30), nullable=True)
    browser_peer_connection_state = Column(String(40), nullable=True)
    browser_ice_connection_state = Column(String(40), nullable=True)
    browser_audio_evidence_json = Column(Text, nullable=True)
    browser_events_json = Column(Text, nullable=True)
    browser_last_event_at = Column(DateTime, nullable=True)
    browser_muted = Column(Boolean, nullable=True)

    # Call-log finalisation. One session maps to at most one CallLog row.
    call_log_id = Column(Integer, nullable=True, index=True)
    log_finalized_at = Column(DateTime, nullable=True)

    expires_at = Column(DateTime, nullable=True)
    last_event_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=get_ist_now, nullable=False, index=True)
    updated_at = Column(
        DateTime, default=get_ist_now, onupdate=get_ist_now, nullable=False
    )

    gateway = relationship("VoiceGateway")
    channel = relationship("VoiceGatewayChannel")
    employee = relationship("Employee")
    lead = relationship("Lead")
