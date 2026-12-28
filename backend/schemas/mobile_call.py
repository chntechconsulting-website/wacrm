from datetime import date, datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class MobileDeviceRegisterRequest(BaseModel):
    device_id: str = Field(min_length=4, max_length=128)
    device_name: Optional[str] = Field(default=None, max_length=150)
    manufacturer: Optional[str] = Field(default=None, max_length=80)
    model: Optional[str] = Field(default=None, max_length=120)
    platform: str = Field(default="android", max_length=30)
    os_version: Optional[str] = Field(default=None, max_length=60)
    app_version: Optional[str] = Field(default=None, max_length=60)
    # None means "do not change the existing token" on re-registration.
    # An empty string clears it.
    fcm_token: Optional[str] = None
    push_enabled: bool = True
    consent_granted: bool = False
    consent_version: Optional[str] = Field(default=None, max_length=40)
    capabilities: Dict[str, Any] = Field(default_factory=dict)
    permissions: Dict[str, Any] = Field(default_factory=dict)
    call_state: Optional[str] = Field(default=None, max_length=20)
    sim_state: Optional[Dict[str, Any]] = None


class MobileDeviceTokenRequest(BaseModel):
    device_id: str = Field(min_length=4, max_length=128)
    fcm_token: str = Field(min_length=1)
    push_enabled: bool = True


class MobileDeviceHeartbeatRequest(BaseModel):
    device_id: str = Field(min_length=4, max_length=128)
    fcm_token: Optional[str] = None
    push_enabled: Optional[bool] = None
    capabilities: Optional[Dict[str, Any]] = None
    permissions: Optional[Dict[str, Any]] = None
    call_state: Optional[str] = Field(default=None, max_length=20)
    sim_state: Optional[Dict[str, Any]] = None
    app_version: Optional[str] = Field(default=None, max_length=60)
    device_name: Optional[str] = Field(default=None, max_length=150)
    # Bounded native diagnostics snapshot (network/polling/battery/receiver log)
    # sent by tokenless polling heartbeats; merged under capabilities so the
    # support device failure point can be inspected remotely.
    diagnostics: Optional[Dict[str, Any]] = None


class MobileDeviceActionRequest(BaseModel):
    device_id: str = Field(min_length=4, max_length=128)


class MobileDeviceOut(BaseModel):
    id: int
    employee_id: int
    device_id: str
    device_name: Optional[str] = None
    manufacturer: Optional[str] = None
    model: Optional[str] = None
    platform: Optional[str] = None
    os_version: Optional[str] = None
    app_version: Optional[str] = None
    is_active: bool
    online: bool = False
    fcm_registered: bool = False
    push_enabled: bool = False
    push_configured: bool = False
    background_polling: bool = False
    consent_granted: bool = False
    consent_version: Optional[str] = None
    consent_at: Optional[datetime] = None
    capabilities: Dict[str, Any] = Field(default_factory=dict)
    permissions: Dict[str, Any] = Field(default_factory=dict)
    sim_state: Optional[Dict[str, Any]] = None
    call_state: Optional[str] = None
    call_state_updated_at: Optional[datetime] = None
    last_seen_at: Optional[datetime] = None
    last_heartbeat_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None
    revocation_reason: Optional[str] = None
    fcm_error: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class MobileOfficeSimOut(BaseModel):
    configured: bool = False
    status: Optional[str] = None
    subscription_id: Optional[int] = None
    sim_slot: Optional[int] = None
    carrier_name: Optional[str] = None
    display_name: Optional[str] = None
    phone_number: Optional[str] = None
    phone_account_id: Optional[str] = None
    phone_account_component: Optional[str] = None
    sim_fingerprint: Optional[str] = None
    verified_at: Optional[datetime] = None
    verification_reason: Optional[str] = None


class MobileCallContextOut(BaseModel):
    eligible: bool
    can_place_call: bool
    calling_method: str = "MOBILE_SIM"
    calling_method_label: str = "Call via Mobile SIM"
    call_origin: str = "Web to Mobile SIM"
    employee_id: Optional[int] = None
    employee_name: Optional[str] = None
    lead_id: Optional[int] = None
    customer_poc_id: Optional[int] = None
    customer_name: Optional[str] = None
    customer_phone: Optional[str] = None
    device: Optional[MobileDeviceOut] = None
    office_sim: MobileOfficeSimOut = Field(default_factory=MobileOfficeSimOut)
    failure_code: Optional[str] = None
    failure_message: Optional[str] = None
    request_ttl_seconds: int = 60


class MobileCallRequestCreate(BaseModel):
    request_id: Optional[str] = Field(default=None, max_length=80)
    lead_id: Optional[int] = None
    customer_poc_id: Optional[int] = None
    customer_phone: Optional[str] = None
    customer_name: Optional[str] = Field(default=None, max_length=180)
    notes: Optional[str] = None
    device_id: Optional[str] = Field(default=None, max_length=128)


class MobileCallRequestOut(BaseModel):
    id: int
    request_id: str
    employee_id: int
    user_id: Optional[int] = None
    lead_id: Optional[int] = None
    customer_poc_id: Optional[int] = None
    lead_name: Optional[str] = None
    customer_name: Optional[str] = None
    customer_phone: str
    employee_name: Optional[str] = None
    calling_method: str = "MOBILE_SIM"
    calling_method_label: str = "Call via Mobile SIM"
    call_origin: str = "Web to Mobile SIM"
    device_id: Optional[str] = None
    device_label: Optional[str] = None
    device_can_end_call: bool = False
    office_sim: MobileOfficeSimOut = Field(default_factory=MobileOfficeSimOut)
    sim_account_id: Optional[str] = None
    sim_subscription_id: Optional[int] = None
    sim_label: Optional[str] = None
    sim_slot: Optional[int] = None
    sim_phone_number: Optional[str] = None
    status: str
    status_label: str
    status_history: List[Dict[str, Any]] = Field(default_factory=list)
    failure_code: Optional[str] = None
    failure_message: Optional[str] = None
    notes: Optional[str] = None
    followup_id: Optional[int] = None
    followup_scheduled: bool = False
    call_log_id: Optional[int] = None
    native_call_reference: Optional[str] = None
    can_cancel: bool = False
    can_end_call: bool = False
    end_requested: bool = False
    end_requested_at: Optional[datetime] = None
    end_command_dispatched: bool = False
    expires_at: Optional[datetime] = None
    expires_at_ms: Optional[int] = None
    received_at: Optional[datetime] = None
    waiting_confirmation_at: Optional[datetime] = None
    dialing_at: Optional[datetime] = None
    connected_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    cancelled_at: Optional[datetime] = None
    duration_seconds: Optional[int] = 0
    fcm_message_id: Optional[str] = None
    fcm_sent_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class MobileCallDeviceCallbackResponse(BaseModel):
    accepted: bool
    reason: Optional[str] = None
    message: Optional[str] = None
    should_dial: bool = False
    request: MobileCallRequestOut
    server_time: Optional[datetime] = None
    expires_in_seconds: Optional[int] = None


class MobileDeviceCallActionOut(BaseModel):
    """Pending phone-side action returned on heartbeat (polling delivery)."""

    session_id: str
    action: str = "ANSWER"
    requested_at: Optional[datetime] = None


class MobileCallHeartbeatOut(BaseModel):
    accepted: bool
    device: MobileDeviceOut
    pending_requests: List[MobileCallRequestOut] = Field(default_factory=list)
    active_request: Optional[MobileCallRequestOut] = None
    device_call_actions: List[MobileDeviceCallActionOut] = Field(
        default_factory=list
    )
    server_time: datetime


class MobileCallCancelRequest(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=255)


class MobileCallEndResponse(BaseModel):
    request: MobileCallRequestOut
    end_command_dispatched: bool = False
    message: str


class MobileCallReceivedRequest(BaseModel):
    device_id: str = Field(min_length=4, max_length=128)
    delivery_id: Optional[str] = Field(default=None, max_length=120)
    waiting_confirmation: bool = False
    fallback_reason: Optional[str] = Field(default=None, max_length=120)


class MobileCallStatusEventRequest(BaseModel):
    device_id: str = Field(min_length=4, max_length=128)
    status: str = Field(min_length=2, max_length=30)
    attempt_id: Optional[str] = Field(default=None, max_length=80)
    native_call_reference: Optional[str] = Field(default=None, max_length=100)
    sim_account_id: Optional[str] = Field(default=None, max_length=150)
    sim_subscription_id: Optional[int] = None
    sim_label: Optional[str] = Field(default=None, max_length=100)
    sim_slot: Optional[int] = None
    sim_phone_number: Optional[str] = Field(default=None, max_length=30)
    connected_evidence: Optional[str] = Field(default=None, max_length=80)
    connected_at: Optional[datetime] = None
    duration_seconds: Optional[int] = None


class MobileCallResultRequest(BaseModel):
    device_id: str = Field(min_length=4, max_length=128)
    call_status: str = Field(min_length=2, max_length=30)
    duration_seconds: int = 0
    started_at: Optional[datetime] = None
    answered_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    native_call_reference: Optional[str] = Field(default=None, max_length=100)
    sim_account_id: Optional[str] = Field(default=None, max_length=150)
    sim_subscription_id: Optional[int] = None
    sim_label: Optional[str] = Field(default=None, max_length=100)
    sim_slot: Optional[int] = None
    sim_phone_number: Optional[str] = Field(default=None, max_length=30)
    failure_code: Optional[str] = Field(default=None, max_length=60)
    failure_message: Optional[str] = None


class MobileCallInteractionRequest(BaseModel):
    notes: Optional[str] = None
    schedule_followup: bool = False
    followup_date: Optional[date] = None
    followup_time: Optional[str] = Field(default="10:00 AM", max_length=30)
    followup_type: str = Field(default="CALL", max_length=20)
    priority: str = Field(default="MEDIUM", max_length=20)
    followup_notes: Optional[str] = None


class MobileCallTeamTargetDeviceOut(BaseModel):
    device_id: str
    device_label: Optional[str] = None
    model: Optional[str] = None
    online: bool = False
    fcm_registered: bool = False
    push_enabled: bool = False
    background_polling: bool = False
    can_end_call: bool = False
    call_state: Optional[str] = None


class MobileCallTeamTargetOut(BaseModel):
    employee_id: int
    user_id: int
    name: str
    username: str
    role: Optional[str] = None
    department: Optional[str] = None
    device: MobileCallTeamTargetDeviceOut


class MobileCallTeamTargetsOut(BaseModel):
    handoff_mode: str = "CALLBACK_HANDOFF"
    live_audio_transfer: bool = False
    message: str
    targets: List[MobileCallTeamTargetOut] = Field(default_factory=list)


class MobileCallForwardRequest(BaseModel):
    target_employee_id: int
    new_request_id: Optional[str] = Field(default=None, max_length=80)
    notes: Optional[str] = None


class MobileCallForwardResponse(BaseModel):
    source_request: MobileCallRequestOut
    request: MobileCallRequestOut
    target_employee_id: int
    target_employee_name: str
    target_device_id: Optional[str] = None
    handoff_mode: str = "CALLBACK_HANDOFF"
    live_audio_transfer: bool = False
    handoff_queued: bool = False
    message: str


class MobileDeviceCallEventRequest(BaseModel):
    """Live state report for a call originated on the Android device itself.

    ``session_id`` is generated by the device and is the idempotency key for
    the whole call lifecycle. ``event_id`` (optional) identifies one report so a
    retry queue can discard only the acknowledged payload.
    """

    session_id: str = Field(min_length=4, max_length=100)
    event_id: Optional[str] = Field(default=None, max_length=80)
    device_id: str = Field(min_length=4, max_length=128)
    origin: str = Field(min_length=2, max_length=40)
    direction: str = Field(min_length=2, max_length=20)
    status: str = Field(min_length=2, max_length=30)
    phone: Optional[str] = Field(default=None, max_length=40)
    customer_phone: Optional[str] = Field(default=None, max_length=40)
    contact_name: Optional[str] = Field(default=None, max_length=180)
    customer_name: Optional[str] = Field(default=None, max_length=180)
    lead_id: Optional[int] = None
    native_call_reference: Optional[str] = Field(default=None, max_length=100)
    sim_account_id: Optional[str] = Field(default=None, max_length=150)
    sim_subscription_id: Optional[int] = None
    sim_label: Optional[str] = Field(default=None, max_length=100)
    sim_slot: Optional[int] = None
    sim_phone_number: Optional[str] = Field(default=None, max_length=30)
    started_at: Optional[datetime] = None
    ringing_at: Optional[datetime] = None
    dialing_at: Optional[datetime] = None
    offhook_at: Optional[datetime] = None
    answered_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    duration_seconds: Optional[int] = Field(default=None, ge=0)
    duration_accuracy: Optional[str] = Field(default=None, max_length=20)
    evidence: Optional[str] = Field(default=None, max_length=80)
    outcome: Optional[str] = Field(default=None, max_length=30)
    failure_code: Optional[str] = Field(default=None, max_length=60)
    failure_message: Optional[str] = None


class MobileDeviceCallOut(BaseModel):
    id: int
    is_device_call: bool = True
    session_id: str
    employee_id: int
    user_id: Optional[int] = None
    device_id: str
    device_label: Optional[str] = None
    origin: str
    origin_label: str
    direction: Optional[str] = None
    direction_label: Optional[str] = None
    call_origin: str
    calling_method: str = "MOBILE_SIM"
    calling_method_label: str = "Call via Mobile SIM"
    lead_id: Optional[int] = None
    customer_poc_id: Optional[int] = None
    lead_name: Optional[str] = None
    customer_name: Optional[str] = None
    contact_name: Optional[str] = None
    customer_phone: Optional[str] = None
    phone: Optional[str] = None
    employee_name: Optional[str] = None
    office_sim: MobileOfficeSimOut = Field(default_factory=MobileOfficeSimOut)
    sim_account_id: Optional[str] = None
    sim_subscription_id: Optional[int] = None
    sim_label: Optional[str] = None
    sim_slot: Optional[int] = None
    sim_phone_number: Optional[str] = None
    sim_match_status: Optional[str] = None
    status: str
    status_label: str
    is_terminal: bool = False
    status_history: List[Dict[str, Any]] = Field(default_factory=list)
    outcome: Optional[str] = None
    outcome_label: Optional[str] = None
    failure_code: Optional[str] = None
    failure_message: Optional[str] = None
    duration_seconds: int = 0
    duration_accuracy: Optional[str] = None
    duration_confirmed: bool = False
    evidence: Optional[str] = None
    native_call_reference: Optional[str] = None
    started_at: Optional[datetime] = None
    ringing_at: Optional[datetime] = None
    dialing_at: Optional[datetime] = None
    offhook_at: Optional[datetime] = None
    answered_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    last_event_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    can_cancel: bool = False
    can_end_call: bool = False
    end_requested: bool = False
    can_answer_call: bool = False
    answer_requested: bool = False
    answer_requested_at: Optional[datetime] = None


class MobileDeviceCallAnswerResponse(BaseModel):
    call: MobileDeviceCallOut
    answer_command_dispatched: bool = False
    message: str


class MobileDeviceCallEventResponse(BaseModel):
    accepted: bool
    reason: Optional[str] = None
    message: Optional[str] = None
    event_id: Optional[str] = None
    call: Optional[MobileDeviceCallOut] = None
    server_time: Optional[datetime] = None


class MobileDeviceCallActiveResponse(BaseModel):
    calls: List[MobileDeviceCallOut] = Field(default_factory=list)
    server_time: datetime
