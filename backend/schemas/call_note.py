from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator


class CallNoteCreate(BaseModel):
    note: str = Field(..., min_length=1, max_length=10000)

    @field_validator("note")
    @classmethod
    def validate_note(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned:
            raise ValueError("Note text is required.")
        if len(cleaned) > 10000:
            raise ValueError("Note text cannot exceed 10000 characters.")
        return cleaned


class CallNoteUpdate(CallNoteCreate):
    pass


class CallNoteOut(BaseModel):
    id: int
    call_id: int
    lead_id: Optional[int] = None
    lead_name: Optional[str] = None
    lead_phone: Optional[str] = None

    # Call context, useful when notes are listed on the lead detail page.
    call_date: Optional[datetime] = None
    call_direction: Optional[str] = None
    call_type: Optional[str] = None
    call_status: Optional[str] = None
    provider_call_id: Optional[str] = None

    note: str
    created_by: Optional[int] = None
    created_by_name: str
    created_at: datetime
    updated_at: datetime
    last_edited_by: Optional[int] = None
    last_edited_by_name: Optional[str] = None
    edit_count: int = 0
    can_edit: bool = False

    class Config:
        from_attributes = True


class CallNotesResponse(BaseModel):
    call_id: int
    lead_id: Optional[int] = None
    lead_name: Optional[str] = None
    lead_phone: Optional[str] = None
    call_date: Optional[datetime] = None
    call_direction: Optional[str] = None
    call_type: Optional[str] = None
    total: int = 0
    items: List[CallNoteOut] = []


class LeadCallNotesResponse(BaseModel):
    lead_id: int
    lead_name: Optional[str] = None
    lead_phone: Optional[str] = None
    total: int = 0
    items: List[CallNoteOut] = []


class CallNoteHistoryOut(BaseModel):
    id: int
    note_id: int
    call_id: Optional[int] = None
    lead_id: Optional[int] = None
    action: str
    previous_note: Optional[str] = None
    new_note: Optional[str] = None
    edited_by: Optional[int] = None
    edited_by_name: str
    edited_at: datetime

    class Config:
        from_attributes = True
