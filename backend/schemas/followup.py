from pydantic import BaseModel, field_validator
from typing import Optional
from datetime import date, datetime

FOLLOWUP_TYPES = ("CALL", "WHATSAPP", "EMAIL", "MEETING")
FOLLOWUP_PRIORITIES = ("LOW", "MEDIUM", "HIGH")
FOLLOWUP_STATUSES = ("Pending", "Completed", "Cancelled")


def normalize_followup_type(value: Optional[str]) -> str:
    """Normalize UI/provider labels to the four supported interaction types."""
    cleaned = str(value or "").strip().upper().replace("_", " ").replace("-", " ")
    aliases = {
        "CALL": "CALL",
        "PHONE": "CALL",
        "PHONE CALL": "CALL",
        "CALL BACK": "CALL",
        "CALLBACK": "CALL",
        "WHATSAPP": "WHATSAPP",
        "WHATTSAPP": "WHATSAPP",
        "WHATS APP": "WHATSAPP",
        "WA": "WHATSAPP",
        "EMAIL": "EMAIL",
        "E MAIL": "EMAIL",
        "MAIL": "EMAIL",
        "MEETING": "MEETING",
        "MEET": "MEETING",
        "VISIT": "MEETING",
    }
    if cleaned in aliases:
        return aliases[cleaned]
    raise ValueError(
        "Follow-up type must be one of: CALL, WHATSAPP, EMAIL, MEETING."
    )


class FollowupBase(BaseModel):
    lead_id: int
    call_id: Optional[int] = None
    assigned_to: Optional[int] = None
    followup_date: date
    followup_time: Optional[str] = "10:00 AM"
    notes: Optional[str] = None
    priority: str = "MEDIUM"  # LOW, MEDIUM, HIGH
    followup_type: str = "CALL"  # CALL, WHATSAPP, EMAIL, MEETING
    status: str = "Pending"   # Pending, Completed, Cancelled

    @field_validator("followup_type", mode="before")
    @classmethod
    def validate_followup_type(cls, value):
        return normalize_followup_type(value)

    @field_validator("priority", mode="before")
    @classmethod
    def validate_priority(cls, value):
        cleaned = str(value or "MEDIUM").strip().upper()
        if cleaned not in FOLLOWUP_PRIORITIES:
            raise ValueError("Priority must be one of: LOW, MEDIUM, HIGH.")
        return cleaned

    @field_validator("status", mode="before")
    @classmethod
    def validate_status(cls, value):
        cleaned = str(value or "Pending").strip().title()
        if cleaned not in FOLLOWUP_STATUSES:
            raise ValueError("Status must be one of: Pending, Completed, Cancelled.")
        return cleaned


class FollowupCreate(FollowupBase):
    pass


class FollowupUpdate(BaseModel):
    followup_date: Optional[date] = None
    followup_time: Optional[str] = None
    notes: Optional[str] = None
    priority: Optional[str] = None
    followup_type: Optional[str] = None
    status: Optional[str] = None
    assigned_to: Optional[int] = None
    cancel_reason: Optional[str] = None

    @field_validator("followup_type", mode="before")
    @classmethod
    def validate_followup_type(cls, value):
        if value is None:
            return None
        return normalize_followup_type(value)

    @field_validator("priority", mode="before")
    @classmethod
    def validate_priority(cls, value):
        if value is None:
            return None
        cleaned = str(value).strip().upper()
        if cleaned not in FOLLOWUP_PRIORITIES:
            raise ValueError("Priority must be one of: LOW, MEDIUM, HIGH.")
        return cleaned

    @field_validator("status", mode="before")
    @classmethod
    def validate_status(cls, value):
        if value is None:
            return None
        cleaned = str(value).strip().title()
        if cleaned not in FOLLOWUP_STATUSES:
            raise ValueError("Status must be one of: Pending, Completed, Cancelled.")
        return cleaned


class FollowupOut(FollowupBase):
    id: int
    lead_name: str
    lead_phone: str
    assigned_employee_name: str
    created_by: Optional[int] = None
    created_by_name: Optional[str] = None
    reminder_owner_id: Optional[int] = None
    reminder_owner_name: Optional[str] = None
    effective_status: Optional[str] = None
    creator_department: Optional[str] = None
    assigned_department: Optional[str] = None
    owner_department: Optional[str] = None
    completed_at: Optional[datetime] = None
    completed_by: Optional[int] = None
    completed_by_name: Optional[str] = None
    cancelled_at: Optional[datetime] = None
    cancelled_by: Optional[int] = None
    cancelled_by_name: Optional[str] = None
    cancel_reason: Optional[str] = None
    created_at: datetime
    reminder_sent: Optional[bool] = False
    reminder_dismissed: Optional[bool] = False

    class Config:
        from_attributes = True


class FollowupHistoryOut(BaseModel):
    id: int
    followup_id: int
    action: str
    previous_date: Optional[date] = None
    new_date: Optional[date] = None
    previous_time: Optional[str] = None
    new_time: Optional[str] = None
    previous_status: Optional[str] = None
    new_status: Optional[str] = None
    previous_priority: Optional[str] = None
    new_priority: Optional[str] = None
    previous_notes: Optional[str] = None
    new_notes: Optional[str] = None
    changed_by: Optional[int] = None
    changed_by_name: str
    changed_at: datetime

    class Config:
        from_attributes = True


class FollowupSnoozeRequest(BaseModel):
    minutes: int = 15


class FollowupCancelRequest(BaseModel):
    reason: Optional[str] = None


class FollowupCompleteRequest(BaseModel):
    notes: Optional[str] = None


class FollowupReminderOut(BaseModel):
    id: int
    lead_id: int
    lead_name: str
    lead_phone: str
    followup_date: str
    followup_time: Optional[str] = None
    scheduled_datetime: str
    display_time: str
    notes: Optional[str] = None
    priority: str = "MEDIUM"
    followup_type: str = "CALL"
    status: str
    call_id: Optional[int] = None
    assigned_to: int
    assigned_employee_name: str
    created_by: Optional[int] = None
    created_by_name: Optional[str] = None
    reminder_owner_id: Optional[int] = None
    reminder_owner_name: Optional[str] = None
    reminder_sent: bool
    snoozed_until: Optional[datetime] = None
    reminder_dismissed: bool
