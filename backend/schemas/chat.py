"""Request bodies for the Internal Team Chat API.

Responses are built as plain dictionaries by ``services.chat_service`` because
message/channel payloads are viewer-specific (direct-message names, unread
counts, "is mine", read receipts).
"""

from typing import List, Optional

from pydantic import BaseModel, Field


class DirectChannelRequest(BaseModel):
    employee_id: int = Field(..., gt=0)


class MessageCreateRequest(BaseModel):
    body: Optional[str] = None
    reply_to_message_id: Optional[int] = Field(None, gt=0)
    attachment_ids: List[int] = Field(default_factory=list, max_length=10)
    client_nonce: Optional[str] = Field(None, max_length=80)


class MessageEditRequest(BaseModel):
    body: str


class ChannelReadRequest(BaseModel):
    message_id: Optional[int] = Field(None, gt=0)


class ChannelMuteRequest(BaseModel):
    muted: bool
