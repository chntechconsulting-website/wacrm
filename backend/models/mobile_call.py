from datetime import datetime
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
)
from sqlalchemy.orm import relationship

from database import Base
from models.tenant import TenantMixin
from utils.timezone import get_ist_now


class MobileDevice(TenantMixin, Base):
    """A logged-in Android device registered by an employee.

    The FCM registration token is stored encrypted; only a SHA-256 hash is kept
    in plaintext for diagnostics/rotation. One active device per employee is
    enforced by the API: registering a replacement revokes the previous row.
    """

    __tablename__ = "employee_mobile_devices"
    __table_args__ = (
        Index("ix_mobile_devices_employee_active", "employee_id", "is_active"),
        Index("ix_mobile_devices_employee_seen", "employee_id", "last_seen_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    employee_id = Column(
        Integer, ForeignKey("employees.id"), nullable=False, index=True
    )
    device_id = Column(String(128), nullable=False, unique=True, index=True)

    device_name = Column(String(150), nullable=True)
    manufacturer = Column(String(80), nullable=True)
    model = Column(String(120), nullable=True)
    platform = Column(String(30), nullable=True, default="android")
    os_version = Column(String(60), nullable=True)
    app_version = Column(String(60), nullable=True)

    # Push registration state. Encrypted token is never returned by the API.
    fcm_token_encrypted = Column(Text, nullable=True)
    fcm_token_hash = Column(String(64), nullable=True, index=True)
    fcm_token_updated_at = Column(DateTime, nullable=True)
    fcm_token_valid = Column(Boolean, nullable=False, default=True)
    push_enabled = Column(Boolean, nullable=False, default=True)
    last_fcm_error = Column(Text, nullable=True)

    # Explicit employee consent is mandatory before registration/dialing.
    consent_granted = Column(Boolean, nullable=False, default=False)
    consent_version = Column(String(40), nullable=True)
    consent_at = Column(DateTime, nullable=True)

    # JSON blobs kept as TEXT so the same schema works on SQLite and MySQL.
    capabilities_json = Column(Text, nullable=True)
    permissions_json = Column(Text, nullable=True)
    sim_state_json = Column(Text, nullable=True)

    # Last reported native call state: IDLE, RINGING, OFFHOOK, UNKNOWN.
    call_state = Column(String(20), nullable=True, default="IDLE")
    call_state_updated_at = Column(DateTime, nullable=True)
    last_seen_at = Column(DateTime, nullable=True)
    last_heartbeat_at = Column(DateTime, nullable=True)

    is_active = Column(Boolean, nullable=False, default=True, index=True)
    revoked_at = Column(DateTime, nullable=True)
    revoked_by_user_id = Column(Integer, nullable=True)
    revocation_reason = Column(String(255), nullable=True)

    created_at = Column(DateTime, default=get_ist_now, nullable=False)
    updated_at = Column(
        DateTime, default=get_ist_now, onupdate=get_ist_now, nullable=False
    )

    employee = relationship("Employee")


class MobileCallRequest(TenantMixin, Base):
    """One web-initiated remote call through an employee's Android Office SIM.

    ``request_id`` is the idempotency key shared by the web client, FCM data
    message, Android call tracking and the resulting call log
    (``provider_call_id`` / ``remote_call_request_id``).
    """

    __tablename__ = "mobile_call_requests"
    __table_args__ = (
        Index("ix_mobile_call_requests_employee_status", "employee_id", "status"),
        Index("ix_mobile_call_requests_device_status", "device_id", "status"),
        Index("ix_mobile_call_requests_expiry", "status", "expires_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    request_id = Column(String(80), nullable=False, unique=True, index=True)
    employee_id = Column(
        Integer, ForeignKey("employees.id"), nullable=False, index=True
    )
    # Auth user that initiated the request; used to scope WebSocket events.
    user_id = Column(Integer, nullable=True, index=True)
    device_id = Column(String(128), nullable=True, index=True)
    mobile_device_pk = Column(
        Integer, ForeignKey("employee_mobile_devices.id"), nullable=True
    )
    device_label = Column(String(180), nullable=True)
    device_can_end_call = Column(Boolean, nullable=False, default=False)

    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=True, index=True)
    customer_poc_id = Column(Integer, nullable=True)
    lead_name = Column(String(150), nullable=True)
    customer_name = Column(String(180), nullable=True)
    customer_phone = Column(String(40), nullable=False)
    employee_name = Column(String(150), nullable=True)
    calling_method = Column(
        String(40), nullable=False, default="MOBILE_SIM"
    )
    call_origin = Column(
        String(50), nullable=False, default="Web to Mobile SIM"
    )

    # Snapshot of the configured Office SIM that was active at request time.
    office_sim_subscription_id = Column(Integer, nullable=True)
    office_sim_account_id = Column(String(150), nullable=True)
    office_sim_account_component = Column(String(200), nullable=True)
    office_sim_slot = Column(Integer, nullable=True)
    office_sim_carrier = Column(String(100), nullable=True)
    office_sim_label = Column(String(100), nullable=True)
    office_sim_phone_number = Column(String(30), nullable=True)
    office_sim_fingerprint = Column(String(128), nullable=True)

    # Snapshot of the SIM actually reported by Android at dial/result time.
    sim_account_id = Column(String(150), nullable=True)
    sim_subscription_id = Column(Integer, nullable=True)
    sim_label = Column(String(100), nullable=True)
    sim_slot = Column(Integer, nullable=True)
    sim_phone_number = Column(String(30), nullable=True)

    # SENDING, REQUEST_RECEIVED, WAITING_CONFIRMATION, DIALLING, CONNECTED,
    # CALL_ENDED, CALL_FAILED, DEVICE_OFFLINE, REQUEST_EXPIRED, CANCELLED
    status = Column(String(30), nullable=False, default="SENDING", index=True)
    failure_code = Column(String(60), nullable=True)
    failure_message = Column(Text, nullable=True)
    status_history_json = Column(Text, nullable=True)

    notes = Column(Text, nullable=True)
    followup_id = Column(Integer, nullable=True)
    call_log_id = Column(Integer, nullable=True, index=True)
    native_call_reference = Column(String(100), nullable=True)

    expires_at = Column(DateTime, nullable=False)
    received_at = Column(DateTime, nullable=True)
    waiting_confirmation_at = Column(DateTime, nullable=True)
    dialing_at = Column(DateTime, nullable=True)
    dial_attempt_id = Column(String(80), nullable=True)
    connected_at = Column(DateTime, nullable=True)
    ended_at = Column(DateTime, nullable=True)
    cancelled_at = Column(DateTime, nullable=True)
    duration_seconds = Column(Integer, nullable=True, default=0)
    connected_evidence = Column(String(80), nullable=True)

    end_requested_at = Column(DateTime, nullable=True)
    cancel_fcm_sent_at = Column(DateTime, nullable=True)

    # FCM delivery tracking. Acceptance by FCM never proves the device rang.
    fcm_message_id = Column(String(255), nullable=True)
    fcm_sent_at = Column(DateTime, nullable=True)
    fcm_error_code = Column(String(80), nullable=True)
    fcm_error_message = Column(Text, nullable=True)
    fcm_attempts = Column(Integer, nullable=False, default=0)

    created_at = Column(DateTime, default=get_ist_now, nullable=False, index=True)
    updated_at = Column(
        DateTime, default=get_ist_now, onupdate=get_ist_now, nullable=False
    )

    employee = relationship("Employee")
    device = relationship("MobileDevice")
    lead = relationship("Lead")


class MobileDeviceCall(TenantMixin, Base):
    """Live view of a call originated directly on the Android phone.

    Incoming calls, calls dialled from the native dialer and calls started in the
    mobile app are reported here by the authenticated device while they are in
    progress. This table is intentionally separate from ``MobileCallRequest``
    (web-initiated remote calls) and from ``call_logs`` (CRM history, written by
    the existing device call-log sync). No CRM call-log row is created from
    these live events.

    ``session_id`` is the device-side idempotency key (the mobile app's call id
    for app-dialled calls or a generated id for receiver-detected calls).
    """

    __tablename__ = "mobile_device_calls"
    __table_args__ = (
        Index("ix_mobile_device_calls_employee_status", "employee_id", "status"),
        Index("ix_mobile_device_calls_device_status", "device_id", "status"),
        Index("ix_mobile_device_calls_status_seen", "status", "last_event_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(String(100), nullable=False, unique=True, index=True)
    employee_id = Column(
        Integer, ForeignKey("employees.id"), nullable=False, index=True
    )
    user_id = Column(Integer, nullable=True, index=True)
    device_id = Column(String(128), nullable=False, index=True)
    mobile_device_pk = Column(
        Integer, ForeignKey("employee_mobile_devices.id"), nullable=True
    )
    device_label = Column(String(180), nullable=True)

    origin = Column(String(40), nullable=False, default="DEVICE_INCOMING")
    direction = Column(String(20), nullable=True)
    call_origin = Column(String(60), nullable=True)
    calling_method = Column(String(40), nullable=False, default="MOBILE_SIM")

    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=True, index=True)
    customer_poc_id = Column(Integer, nullable=True)
    lead_name = Column(String(150), nullable=True)
    customer_name = Column(String(180), nullable=True)
    customer_phone = Column(String(40), nullable=True)
    employee_name = Column(String(150), nullable=True)

    # Office SIM snapshot captured when the session was first reported. SIM
    # matching is informational for device-originated calls: it never blocks
    # reporting.
    office_sim_subscription_id = Column(Integer, nullable=True)
    office_sim_account_id = Column(String(150), nullable=True)
    office_sim_account_component = Column(String(200), nullable=True)
    office_sim_slot = Column(Integer, nullable=True)
    office_sim_carrier = Column(String(100), nullable=True)
    office_sim_label = Column(String(100), nullable=True)
    office_sim_phone_number = Column(String(30), nullable=True)
    office_sim_fingerprint = Column(String(128), nullable=True)

    # SIM identity actually reported by Android (never copied from mapping).
    sim_account_id = Column(String(150), nullable=True)
    sim_subscription_id = Column(Integer, nullable=True)
    sim_label = Column(String(100), nullable=True)
    sim_slot = Column(Integer, nullable=True)
    sim_phone_number = Column(String(30), nullable=True)
    sim_match_status = Column(String(40), nullable=True)

    # RINGING, DIALLING, OFFHOOK, IN_CALL, CALL_ENDED, CALL_FAILED
    status = Column(String(30), nullable=False, default="RINGING", index=True)
    outcome = Column(String(30), nullable=True)
    failure_code = Column(String(60), nullable=True)
    failure_message = Column(Text, nullable=True)
    status_history_json = Column(Text, nullable=True)

    duration_seconds = Column(Integer, nullable=False, default=0)
    duration_accuracy = Column(String(20), nullable=True)
    evidence = Column(String(80), nullable=True)
    native_call_reference = Column(String(100), nullable=True)

    started_at = Column(DateTime, nullable=True)
    ringing_at = Column(DateTime, nullable=True)
    dialing_at = Column(DateTime, nullable=True)
    offhook_at = Column(DateTime, nullable=True)
    answered_at = Column(DateTime, nullable=True)
    ended_at = Column(DateTime, nullable=True)
    last_event_at = Column(DateTime, nullable=True, index=True)

    last_event_id = Column(String(80), nullable=True)
    # Set when the web asks the phone to answer a still-ringing incoming call.
    # The device still confirms OFFHOOK/IN_CALL separately; this never invents
    # a connected state.
    answer_requested_at = Column(DateTime, nullable=True, index=True)
    created_at = Column(DateTime, default=get_ist_now, nullable=False)
    updated_at = Column(
        DateTime, default=get_ist_now, onupdate=get_ist_now, nullable=False
    )

    employee = relationship("Employee")
    device = relationship("MobileDevice")
    lead = relationship("Lead")


__all__ = ["MobileDevice", "MobileCallRequest", "MobileDeviceCall"]
