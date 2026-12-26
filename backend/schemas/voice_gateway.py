"""Pydantic request/response schemas for Voice Gateway + SIP/WebRTC APIs."""

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Gateway public endpoints (gateway device authentication)
# ---------------------------------------------------------------------------
class VoiceGatewayPairRequest(BaseModel):
    pairing_code: str = Field(min_length=4, max_length=64)
    firmware_version: Optional[str] = Field(default=None, max_length=80)
    software_version: Optional[str] = Field(default=None, max_length=80)
    capabilities: Dict[str, Any] = Field(default_factory=dict)


class VoiceGatewayHeartbeatChannel(BaseModel):
    channel_id: str = Field(min_length=1, max_length=80)
    registered: bool = False
    status: Optional[str] = Field(default=None, max_length=40)
    sim_slot: Optional[int] = None
    sim_iccid: Optional[str] = Field(default=None, max_length=40)
    sim_phone_number: Optional[str] = Field(default=None, max_length=30)
    signal_strength: Optional[int] = None
    details: Dict[str, Any] = Field(default_factory=dict)


class VoiceGatewayHeartbeatRequest(BaseModel):
    firmware_version: Optional[str] = Field(default=None, max_length=80)
    software_version: Optional[str] = Field(default=None, max_length=80)
    capabilities: Dict[str, Any] = Field(default_factory=dict)
    channels: List[VoiceGatewayHeartbeatChannel] = Field(default_factory=list)


class VoiceGatewayWebhookRequest(BaseModel):
    event_id: Optional[str] = Field(default=None, max_length=140)
    event: str = Field(min_length=1, max_length=80)
    channel_id: Optional[str] = Field(default=None, max_length=80)
    crm_session_id: Optional[str] = Field(default=None, max_length=100)
    sip_call_id: Optional[str] = Field(default=None, max_length=200)
    gateway_call_id: Optional[str] = Field(default=None, max_length=180)
    direction: Optional[str] = Field(default=None, max_length=20)
    customer_phone: Optional[str] = Field(default=None, max_length=40)
    customer_name: Optional[str] = Field(default=None, max_length=180)
    from_number: Optional[str] = Field(default=None, max_length=40)
    to_number: Optional[str] = Field(default=None, max_length=40)
    sim_phone_number: Optional[str] = Field(default=None, max_length=30)
    sim_iccid: Optional[str] = Field(default=None, max_length=40)
    sim_slot: Optional[int] = Field(default=None, ge=0, le=16)
    duration_seconds: Optional[int] = Field(default=None, ge=0)
    outcome: Optional[str] = Field(default=None, max_length=40)
    cause: Optional[str] = Field(default=None, max_length=80)
    failure_code: Optional[str] = Field(default=None, max_length=60)
    failure_message: Optional[str] = Field(default=None, max_length=1000)
    notes: Optional[str] = Field(default=None, max_length=2000)


# ---------------------------------------------------------------------------
# Admin endpoints
# ---------------------------------------------------------------------------
class VoiceGatewayCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    description: Optional[str] = Field(default=None, max_length=1000)


class VoiceGatewayEnableRequest(BaseModel):
    enabled: bool
    reason: Optional[str] = Field(default=None, max_length=255)


class VoiceGatewayChannelCreateRequest(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    sim_slot: Optional[int] = Field(default=None, ge=0, le=16)
    sim_phone_number: str = Field(min_length=7, max_length=30)
    sim_iccid: Optional[str] = Field(default=None, max_length=40)
    sim_carrier: Optional[str] = Field(default=None, max_length=100)
    sip_dial_target: str = Field(min_length=1, max_length=200)


class VoiceGatewayChannelUpdateRequest(BaseModel):
    label: Optional[str] = Field(default=None, min_length=1, max_length=120)
    sim_slot: Optional[int] = Field(default=None, ge=0, le=16)
    sim_phone_number: Optional[str] = Field(default=None, min_length=7, max_length=30)
    sim_iccid: Optional[str] = Field(default=None, max_length=40)
    sim_carrier: Optional[str] = Field(default=None, max_length=100)
    sip_dial_target: Optional[str] = Field(default=None, min_length=1, max_length=200)
    is_active: Optional[bool] = None


class VoiceGatewayAssignRequest(BaseModel):
    employee_id: int
    channel_id: str = Field(min_length=1, max_length=80)
    sip_username: Optional[str] = Field(default=None, max_length=100)
    sip_password: Optional[str] = Field(default=None, min_length=8, max_length=128)
    sip_domain: Optional[str] = Field(default=None, max_length=180)
    sip_ws_url: Optional[str] = Field(default=None, max_length=300)
    rotate_sip_password: bool = False


class VoiceGatewayAssignmentUpdateRequest(BaseModel):
    sip_username: Optional[str] = Field(default=None, max_length=100)
    sip_password: Optional[str] = Field(default=None, min_length=8, max_length=128)
    sip_domain: Optional[str] = Field(default=None, max_length=180)
    sip_ws_url: Optional[str] = Field(default=None, max_length=300)
    rotate_sip_password: bool = False


class VoiceGatewaySessionCancelRequest(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=255)


# ---------------------------------------------------------------------------
# Owner / employee endpoints
# ---------------------------------------------------------------------------
class VoiceGatewayPresenceRequest(BaseModel):
    state: str = Field(min_length=1, max_length=40)
    audio_supported: Optional[bool] = None
    error: Optional[str] = Field(default=None, max_length=255)


class VoiceGatewaySessionCreateRequest(BaseModel):
    idempotency_key: Optional[str] = Field(default=None, max_length=120)
    lead_id: Optional[int] = None
    customer_poc_id: Optional[int] = None
    customer_phone: Optional[str] = Field(default=None, max_length=40)
    customer_name: Optional[str] = Field(default=None, max_length=180)
    notes: Optional[str] = Field(default=None, max_length=2000)


class VoiceGatewayBrowserEventRequest(BaseModel):
    event: str = Field(min_length=1, max_length=60)
    peer_connection_state: Optional[str] = Field(default=None, max_length=40)
    ice_connection_state: Optional[str] = Field(default=None, max_length=40)
    audio_status: Optional[str] = Field(default=None, max_length=30)
    muted: Optional[bool] = None
    sip_call_id: Optional[str] = Field(default=None, max_length=200)
    error: Optional[str] = Field(default=None, max_length=500)
    details: Dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Lightweight response schemas (nested structures are returned as JSON dicts
# because they are shared across REST responses and WebSocket events).
# ---------------------------------------------------------------------------
class VoiceGatewayPairResponse(BaseModel):
    gateway_id: str
    gateway_token: str
    webhook_secret: str
    webhook_headers: Dict[str, str]
    webhook_path: str
    heartbeat_interval_seconds: int
    offline_seconds: int
    channels: List[Dict[str, Any]] = Field(default_factory=list)


class VoiceGatewayHeartbeatResponse(BaseModel):
    accepted: bool
    gateway: Dict[str, Any]
    channels: List[Dict[str, Any]]
    active_sessions: List[Dict[str, Any]]
    ignored_channels: List[str]
    server_time: datetime
    heartbeat_interval_seconds: int
    offline_seconds: int


class VoiceGatewayWebhookResponse(BaseModel):
    accepted: bool
    duplicate: bool = False
    detail: Optional[str] = None
    session: Dict[str, Any] = Field(default_factory=dict)


class VoiceGatewayPairingCodeResponse(BaseModel):
    gateway: Dict[str, Any]
    pairing_code: str
    pairing_code_expires_at: datetime


class VoiceGatewayPresenceResponse(BaseModel):
    accepted: bool
    assignment: Optional[Dict[str, Any]] = None
    softphone_online: bool
    active_session: Optional[Dict[str, Any]] = None
    server_time: datetime
    heartbeat_interval_seconds: int
    offline_seconds: int
