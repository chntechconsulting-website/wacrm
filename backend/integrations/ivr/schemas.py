from pydantic import BaseModel, Field
from typing import Optional, Dict, Any, List
from datetime import datetime

# Supported call status constants
CALL_STATUS_INITIATED = "INITIATED"
CALL_STATUS_RINGING = "RINGING"
CALL_STATUS_ANSWERED = "ANSWERED"
CALL_STATUS_MISSED = "MISSED"
CALL_STATUS_BUSY = "BUSY"
CALL_STATUS_FAILED = "FAILED"
CALL_STATUS_COMPLETED = "COMPLETED"

class InitiateCallRequest(BaseModel):
    lead_id: Optional[int] = Field(None, description="ID of the lead to call")
    customer_phone: Optional[str] = Field(None, description="Customer phone number")
    phone_number: Optional[str] = Field(None, description="Optional custom phone number")
    notes: Optional[str] = Field(None, description="Initial call notes")

class CallLogResponse(BaseModel):
    id: int
    lead_id: Optional[int] = None
    employee_id: Optional[int] = None
    provider: str
    provider_call_id: str
    # Display-level source. Storage keeps the historic provider values so old
    # filters/integrations keep working, while every client can rely on this
    # field to show exactly MOBILE or DOOCTI.
    call_source: Optional[str] = None
    call_origin: Optional[str] = None
    remote_call_request_id: Optional[str] = None
    native_call_reference: Optional[str] = None
    from_number: str
    to_number: str
    customer_phone: Optional[str] = None
    employee_phone: Optional[str] = None
    call_status: str
    call_direction: str
    duration_seconds: int
    recording_url: Optional[str] = None
    recording_id: Optional[str] = None
    recording_duration_seconds: Optional[int] = None
    recording_source: Optional[str] = None
    recording_checksum: Optional[str] = None
    recording_verified_at: Optional[datetime] = None
    recording_consent_at: Optional[datetime] = None
    recording_status_detail: Optional[str] = None
    transcript: Optional[str] = None
    ai_summary: Optional[str] = None
    sentiment: Optional[str] = None
    started_at: Optional[datetime] = None
    answered_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    notes: Optional[str] = None
    product_category: Optional[str] = None  # BIOMETRIC, WAHRMS, UNCLASSIFIED
    sim_account_id: Optional[str] = None
    sim_label: Optional[str] = None
    sim_slot: Optional[int] = None
    created_at: datetime

    # Additive call-notes / follow-up indicators. These are aggregated in a
    # constant number of queries for the call-log list, so the UI can show
    # counts without loading every note/follow-up row.
    notes_count: int = 0
    latest_note: Optional[str] = None
    latest_note_at: Optional[datetime] = None
    latest_note_by: Optional[str] = None
    followup_count: int = 0
    pending_followup_count: int = 0
    next_followup_id: Optional[int] = None
    next_followup_date: Optional[str] = None
    next_followup_time: Optional[str] = None
    next_followup_type: Optional[str] = None
    next_followup_priority: Optional[str] = None

    # Additional expanded fields for UI
    # Canonical recording lifecycle shared by mobile and web:
    # AVAILABLE | PENDING_SYNC | RECORDING_UNAVAILABLE |
    # UPLOAD_FAILED | VERIFICATION_FAILED
    recording_status: Optional[str] = "RECORDING_UNAVAILABLE"
    # Additive normalized playback metadata for clients. ``recording_status``
    # keeps its historic values for backwards compatibility.
    # recording_state: Pending | Processing | Ready | Failed | Unavailable
    recording_state: Optional[str] = None
    recording_available: bool = False
    recording_file_size_bytes: Optional[int] = None
    recording_version: Optional[str] = None
    lead_name: Optional[str] = None
    employee_name: Optional[str] = None
    employee_extension: Optional[str] = None
    # Support customer Point of Contact actually called/reached.
    customer_poc_id: Optional[int] = None
    poc_name: Optional[str] = None
    poc_phone: Optional[str] = None
    poc_designation: Optional[str] = None
    poc_is_primary: bool = False

    class Config:
        from_attributes = True

class CallLogMetricsSummary(BaseModel):
    total_calls: int = 0
    connected_calls: int = 0
    missed_calls: int = 0
    connect_rate: int = 0
    total_duration_seconds: int = 0
    avg_duration_seconds: int = 0

class CallLogListResponse(BaseModel):
    total: int
    page: int
    limit: int
    items: List[CallLogResponse]
    metrics: Optional[CallLogMetricsSummary] = None

class IVRConfigStatusResponse(BaseModel):
    configured: bool
    provider: str
    from_number: Optional[str] = None
    message: str

class WebhookEventPayload(BaseModel):
    provider_call_id: str
    event_type: str
    call_status: str
    duration_seconds: Optional[int] = 0
    recording_url: Optional[str] = None
    timestamp: Optional[datetime] = None
    raw_payload: Optional[Dict[str, Any]] = None
