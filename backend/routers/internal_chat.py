"""Internal Team Chat REST and WebSocket API.

Security model
--------------
* Every REST endpoint resolves the current ``User`` -> ``Employee`` and asks
  ``services.chat_service`` for a live access decision. The client never sends
  a department, team or recipient list that the server trusts.
* The WebSocket authenticates the same HttpOnly cookie/Bearer token as the
  rest of the CRM, re-checks channel access for every typing event and only
  ever receives events for users resolved from the database.
* Attachments are stored outside the public upload tree and are served only by
  an authenticated, membership-checked endpoint.
"""

from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import os
import re
import uuid
from pathlib import Path
from typing import List, Optional
from urllib.parse import quote

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from config import settings
from database import SessionLocal, get_db
from models.chat import ChatMessageAttachment
from models.user import User
from schemas.chat import (
    ChannelMuteRequest,
    ChannelReadRequest,
    DirectChannelRequest,
    MessageCreateRequest,
    MessageEditRequest,
)
from services.auth import get_current_user, get_user_from_token
from services.chat_service import (
    assert_channel_access,
    attachment_payload,
    channel_members_payload,
    channel_payload,
    channel_recipient_user_ids,
    channel_recipient_users,
    contacts_directory,
    create_message,
    create_or_get_direct_channel,
    delete_message,
    edit_message,
    get_employee_for_user,
    get_message_for_employee,
    is_chat_eligible,
    list_accessible_channels,
    list_channel_files,
    list_notifications,
    list_pinned_messages,
    mark_all_notifications_read,
    mark_channel_read,
    mark_notification_read,
    pin_message,
    presence_recipient_user_ids,
    search_attachment_for_download,
    search_messages,
    serialize_message,
    serialize_messages,
    serialize_notification,
    set_channel_muted,
    sync_chat_channels,
    unread_summary,
    unpin_message,
)
from services.chat_ws_manager import internal_chat_ws_manager
from services.tenant_context import ensure_tenant_scope, get_session_tenant, set_session_tenant, tenant_of
from services.tenant_storage import validate_tenant_id

logger = logging.getLogger("internal_chat_api")

router = APIRouter(prefix="/internal-chat", tags=["Internal Chat"])
ws_router = APIRouter()

MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
ATTACHMENT_SUBDIR = "chat_attachments"
BLOCKED_SUFFIXES = {
    ".exe",
    ".bat",
    ".cmd",
    ".com",
    ".msi",
    ".scr",
    ".ps1",
    ".vbs",
    ".js",
    ".jse",
    ".wsf",
    ".sh",
    ".jar",
    ".pif",
    ".cpl",
    ".lnk",
}
INLINE_IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}


def _require_chat_employee(db: Session, user: User):
    employee = get_employee_for_user(db, user)
    if not employee or not is_chat_eligible(employee):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Internal Chat is available to active members of a private "
                "team channel."
            ),
        )
    return employee


def _upload_root() -> Path:
    return Path(settings.UPLOAD_DIR).resolve()


def _resolve_attachment_path(stored_path: str) -> Optional[Path]:
    root = _upload_root()
    candidate = (root / stored_path).resolve()
    if candidate == root or root not in candidate.parents:
        return None
    return candidate if candidate.is_file() else None


def _broadcast_channel(db: Session, channel, event: dict) -> None:
    internal_chat_ws_manager.publish_to_users_sync(
        channel_recipient_user_ids(db, channel),
        event,
    )


def _sync_notification_popups(notifications) -> None:
    for notification in notifications:
        internal_chat_ws_manager.publish_to_users_sync(
            [int(notification.user_id)],
            {
                "type": "notification",
                "notification": serialize_notification(notification),
            },
        )


def _broadcast_message_event(db: Session, channel, message, event_type: str) -> None:
    """Send each member a payload serialized from their own perspective.

    ``serialize_message`` returns ``is_mine`` and read receipts relative to the
    viewer, so the sender's payload cannot be shared with other members.
    """
    messages_by_user = {}
    for _member, recipient_employee, recipient_user in channel_recipient_users(
        db, channel
    ):
        messages_by_user[int(recipient_user.id)] = {
            "type": event_type,
            "channel_id": int(channel.id),
            "message": serialize_message(db, channel, message, recipient_employee),
        }
    internal_chat_ws_manager.publish_personalized_sync(messages_by_user)


def _broadcast_message_created(db: Session, channel, employee, result) -> dict:
    payload = serialize_message(db, channel, result.message, employee)
    _broadcast_message_event(db, channel, result.message, "message")
    _sync_notification_popups(result.notifications)
    return payload


def _mark_message_notifications_deleted(db: Session, message_id: int) -> None:
    from models.chat import ChatNotification

    db.query(ChatNotification).filter(
        ChatNotification.message_id == int(message_id)
    ).delete(synchronize_session=False)
    db.commit()


@router.get("/overview")
def internal_chat_overview(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Single bootstrap call for the chat page and the global badge."""
    employee = _require_chat_employee(db, current_user)
    sync_chat_channels(db)

    channel_rows = list_accessible_channels(db, current_user, sync=False)
    channels = [
        channel_payload(db, channel, member, emp)
        for channel, member, emp in channel_rows
    ]
    unread = unread_summary(db, current_user)
    return {
        "employee": {
            "id": employee.id,
            "user_id": employee.user_id,
            "name": employee.name,
            "username": employee.username,
            "role": employee.role,
            "department": employee.department,
            "photo_url": employee.photo_url,
        },
        "channels": channels,
        "contacts": contacts_directory(db, current_user),
        "notifications": list_notifications(db, current_user, limit=30),
        "unread": unread,
        "online_employee_ids": sorted(internal_chat_ws_manager.online_employee_ids()),
    }


@router.get("/channels")
def internal_chat_channels(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_chat_employee(db, current_user)
    rows = list_accessible_channels(db, current_user)
    return {
        "channels": [
            channel_payload(db, channel, member, employee)
            for channel, member, employee in rows
        ]
    }


@router.post("/channels/direct")
def internal_chat_open_direct(
    body: DirectChannelRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    employee = _require_chat_employee(db, current_user)
    channel = create_or_get_direct_channel(db, current_user, body.employee_id)

    from models.chat import ChatChannelMember

    participants = (
        db.query(ChatChannelMember, User)
        .join(User, User.id == ChatChannelMember.user_id)
        .filter(ChatChannelMember.channel_id == channel.id)
        .all()
    )
    created_payload = None
    for member, participant_user in participants:
        participant_employee = get_employee_for_user(db, participant_user)
        if not participant_employee:
            continue
        payload = channel_payload(db, channel, member, participant_employee)
        if int(participant_employee.id) == int(employee.id):
            created_payload = payload
        internal_chat_ws_manager.publish_to_users_sync(
            [int(participant_user.id)],
            {"type": "channel_added", "channel": payload},
        )
    if created_payload is None:
        member = (
            db.query(ChatChannelMember)
            .filter(
                ChatChannelMember.channel_id == channel.id,
                ChatChannelMember.employee_id == employee.id,
            )
            .first()
        )
        created_payload = channel_payload(db, channel, member, employee)
    return {"channel": created_payload}


@router.get("/channels/{channel_id}")
def internal_chat_channel_detail(
    channel_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    channel, employee, member = assert_channel_access(db, current_user, channel_id)
    return {
        "channel": channel_payload(db, channel, member, employee),
        "members": channel_members_payload(db, channel),
    }


@router.get("/channels/{channel_id}/messages")
def internal_chat_messages(
    channel_id: int,
    before_id: Optional[int] = Query(None, gt=0),
    after_id: Optional[int] = Query(None, gt=0),
    around_id: Optional[int] = Query(None, gt=0),
    limit: int = Query(40, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from models.chat import ChatMessage

    channel, employee, _member = assert_channel_access(db, current_user, channel_id)
    base = db.query(ChatMessage).filter(ChatMessage.channel_id == channel.id)
    has_more_before = False
    has_more_after = False

    if around_id:
        anchor = (
            base.filter(ChatMessage.id <= int(around_id))
            .order_by(ChatMessage.id.desc())
            .first()
        )
        if anchor is None:
            raise HTTPException(status_code=404, detail="Message not found.")
        half = max(5, int(limit) // 2)
        older = (
            base.filter(ChatMessage.id <= anchor.id)
            .order_by(ChatMessage.id.desc())
            .limit(half + 1)
            .all()
        )
        has_more_before = len(older) > half
        older = list(reversed(older[:half]))
        newer = (
            base.filter(ChatMessage.id > anchor.id)
            .order_by(ChatMessage.id.asc())
            .limit(half + 1)
            .all()
        )
        has_more_after = len(newer) > half
        messages = older + newer[:half]
    elif after_id:
        rows = (
            base.filter(ChatMessage.id > int(after_id))
            .order_by(ChatMessage.id.asc())
            .limit(int(limit) + 1)
            .all()
        )
        has_more_after = len(rows) > int(limit)
        messages = rows[: int(limit)]
        has_more_before = True
    elif before_id:
        rows = (
            base.filter(ChatMessage.id < int(before_id))
            .order_by(ChatMessage.id.desc())
            .limit(int(limit) + 1)
            .all()
        )
        has_more_before = len(rows) > int(limit)
        messages = list(reversed(rows[: int(limit)]))
        has_more_after = True
    else:
        rows = (
            base.order_by(ChatMessage.id.desc())
            .limit(int(limit) + 1)
            .all()
        )
        has_more_before = len(rows) > int(limit)
        messages = list(reversed(rows[: int(limit)]))

    return {
        "messages": serialize_messages(db, channel, messages, employee),
        "has_more_before": has_more_before,
        "has_more_after": has_more_after,
    }


@router.post("/channels/{channel_id}/messages", status_code=status.HTTP_201_CREATED)
def internal_chat_send_message(
    channel_id: int,
    body: MessageCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    channel, employee, _member = assert_channel_access(db, current_user, channel_id)
    result = create_message(
        db,
        current_user,
        employee,
        channel,
        body.body,
        reply_to_message_id=body.reply_to_message_id,
        attachment_ids=body.attachment_ids,
        client_nonce=body.client_nonce,
    )
    payload = _broadcast_message_created(db, channel, employee, result)
    return {"message": payload}


@router.patch("/channels/{channel_id}/messages/{message_id}")
def internal_chat_edit_message(
    channel_id: int,
    message_id: int,
    body: MessageEditRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    channel, employee, _member = assert_channel_access(db, current_user, channel_id)
    message = get_message_for_employee(db, channel, message_id)
    message = edit_message(db, current_user, employee, message, body.body)
    payload = serialize_message(db, channel, message, employee)
    _broadcast_message_event(db, channel, message, "message_updated")
    return {"message": payload}


@router.delete("/channels/{channel_id}/messages/{message_id}")
def internal_chat_delete_message(
    channel_id: int,
    message_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    channel, employee, _member = assert_channel_access(db, current_user, channel_id)
    message = get_message_for_employee(db, channel, message_id)
    message, pinned_ids = delete_message(db, employee, message)
    _mark_message_notifications_deleted(db, message.id)
    _broadcast_channel(
        db,
        channel,
        {
            "type": "message_deleted",
            "channel_id": int(channel.id),
            "message_id": int(message.id),
            "pinned_ids": pinned_ids,
        },
    )
    return {"message_id": int(message.id), "deleted": True}


@router.get("/channels/{channel_id}/pins")
def internal_chat_pins(
    channel_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    channel, employee, _member = assert_channel_access(db, current_user, channel_id)
    return {"pins": list_pinned_messages(db, channel, employee)}


@router.post("/channels/{channel_id}/messages/{message_id}/pin")
def internal_chat_pin_message(
    channel_id: int,
    message_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from models.chat import ChatPinnedMessage
    from sqlalchemy import func

    channel, employee, _member = assert_channel_access(db, current_user, channel_id)
    message = get_message_for_employee(db, channel, message_id)
    pin = pin_message(db, current_user, employee, channel, message)
    pinned_count = (
        db.query(func.count(ChatPinnedMessage.id))
        .filter(ChatPinnedMessage.channel_id == channel.id)
        .scalar()
        or 0
    )
    event = {
        "type": "pin_updated",
        "channel_id": int(channel.id),
        "message_id": int(message.id),
        "pinned": True,
        "pinned_at": pin.pinned_at.isoformat() + "Z" if pin.pinned_at else None,
        "pinned_by": {"employee_id": employee.id, "name": employee.name},
        "pinned_count": int(pinned_count),
    }
    _broadcast_channel(db, channel, event)
    return {
        "pin": {
            "id": pin.id,
            "message_id": message.id,
            "channel_id": channel.id,
            "pinned_at": event["pinned_at"],
            "pinned_by": event["pinned_by"],
            "pinned_count": int(pinned_count),
        }
    }


@router.delete("/channels/{channel_id}/messages/{message_id}/pin")
def internal_chat_unpin_message(
    channel_id: int,
    message_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from models.chat import ChatPinnedMessage
    from sqlalchemy import func

    channel, employee, _member = assert_channel_access(db, current_user, channel_id)
    message = get_message_for_employee(db, channel, message_id)
    unpin_message(db, channel, message.id)
    pinned_count = (
        db.query(func.count(ChatPinnedMessage.id))
        .filter(ChatPinnedMessage.channel_id == channel.id)
        .scalar()
        or 0
    )
    event = {
        "type": "pin_updated",
        "channel_id": int(channel.id),
        "message_id": int(message.id),
        "pinned": False,
        "pinned_by": {"employee_id": employee.id, "name": employee.name},
        "pinned_count": int(pinned_count),
    }
    _broadcast_channel(db, channel, event)
    return {"message_id": int(message.id), "pinned": False, "pinned_count": int(pinned_count)}


@router.post("/channels/{channel_id}/read")
def internal_chat_mark_read(
    channel_id: int,
    body: ChannelReadRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    channel, employee, _member = assert_channel_access(db, current_user, channel_id)
    result = mark_channel_read(db, employee, channel, body.message_id)
    _broadcast_channel(
        db,
        channel,
        {
            "type": "read_updated",
            "channel_id": int(channel.id),
            "employee_id": int(employee.id),
            "employee_name": employee.name,
            "last_read_message_id": result["last_read_message_id"],
            "read_at": result["read_at"],
        },
    )
    return result


@router.patch("/channels/{channel_id}/mute")
def internal_chat_mute(
    channel_id: int,
    body: ChannelMuteRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    channel, employee, member = assert_channel_access(db, current_user, channel_id)
    member = set_channel_muted(db, member, body.muted)
    return {"channel": channel_payload(db, channel, member, employee)}


@router.get("/channels/{channel_id}/files")
def internal_chat_files(
    channel_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    channel, employee, _member = assert_channel_access(db, current_user, channel_id)
    return {"files": list_channel_files(db, channel, employee)}


@router.post("/channels/{channel_id}/attachments", status_code=status.HTTP_201_CREATED)
def internal_chat_upload_attachment(
    channel_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    channel, employee, _member = assert_channel_access(db, current_user, channel_id)

    original_name = os.path.basename(file.filename or "attachment").strip() or "attachment"
    suffix = Path(original_name).suffix.lower()
    if suffix in BLOCKED_SUFFIXES:
        raise HTTPException(
            status_code=400,
            detail="This file type is not allowed in Internal Chat.",
        )
    safe_suffix = re.sub(r"[^.a-z0-9_-]", "", suffix)[:20]
    stored_name = f"{uuid.uuid4().hex}{safe_suffix}"

    relative_dir = (
        Path(ATTACHMENT_SUBDIR)
        / validate_tenant_id(tenant_of(channel))
        / str(channel.id)
    )
    directory = _upload_root() / relative_dir
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / stored_name

    size = 0
    try:
        with target.open("wb") as buffer:
            while True:
                chunk = file.file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_ATTACHMENT_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail="Attachment exceeds the 10 MB limit.",
                    )
                buffer.write(chunk)
    except HTTPException:
        target.unlink(missing_ok=True)
        raise
    except Exception:
        target.unlink(missing_ok=True)
        raise
    finally:
        file.file.close()

    if size == 0:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="Attachment is empty.")

    mime_type = (
        (file.content_type or "").strip()
        or mimetypes.guess_type(original_name)[0]
        or "application/octet-stream"
    )
    attachment = ChatMessageAttachment(
        channel_id=channel.id,
        uploaded_by_employee_id=employee.id,
        original_name=original_name[:255],
        stored_path=str(relative_dir / stored_name).replace("\\", "/"),
        mime_type=mime_type[:150],
        file_size=size,
        attachment_type="IMAGE" if mime_type.startswith("image/") else "FILE",
    )
    db.add(attachment)
    db.commit()
    db.refresh(attachment)
    return {"attachment": attachment_payload(attachment)}


@router.get("/attachments/{attachment_id}")
def internal_chat_download_attachment(
    attachment_id: int,
    download: bool = Query(False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    attachment = search_attachment_for_download(db, current_user, attachment_id)
    target = _resolve_attachment_path(attachment.stored_path)
    if target is None:
        raise HTTPException(status_code=404, detail="Attachment file not found.")

    mime_type = attachment.mime_type or "application/octet-stream"
    inline = (not download) and mime_type in INLINE_IMAGE_TYPES
    encoded_name = quote(attachment.original_name or target.name)
    disposition = "inline" if inline else "attachment"
    headers = {
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{encoded_name}",
        "Cache-Control": "private, max-age=300",
        "X-Content-Type-Options": "nosniff",
    }
    # Release the DB connection before returning the file response; otherwise
    # the request-scoped session stays checked out until the stream finishes.
    db.close()
    return FileResponse(target, media_type=mime_type, headers=headers)


@router.get("/notifications")
def internal_chat_notifications(
    unread_only: bool = Query(False),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_chat_employee(db, current_user)
    return {
        "notifications": list_notifications(
            db, current_user, unread_only=unread_only, limit=limit
        )
    }


@router.post("/notifications/read-all")
def internal_chat_notifications_read_all(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_chat_employee(db, current_user)
    updated = mark_all_notifications_read(db, current_user)
    return {"updated": int(updated)}


@router.post("/notifications/{notification_id}/read")
def internal_chat_notification_read(
    notification_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_chat_employee(db, current_user)
    notification = mark_notification_read(db, current_user, notification_id)
    return {"notification": serialize_notification(notification)}


@router.get("/search")
def internal_chat_search(
    q: str = Query(..., min_length=2, max_length=200),
    channel_id: Optional[int] = Query(None, gt=0),
    limit: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_chat_employee(db, current_user)
    results = search_messages(
        db, current_user, q, channel_id=channel_id, limit=limit
    )
    return {"results": results, "total": len(results)}


@router.get("/contacts")
def internal_chat_contacts(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_chat_employee(db, current_user)
    return {"contacts": contacts_directory(db, current_user)}


@router.get("/unread")
def internal_chat_unread(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    employee = get_employee_for_user(db, current_user)
    if not employee or not is_chat_eligible(employee):
        return {"total_unread": 0, "channels": []}
    return unread_summary(db, current_user)


# ---------------------------------------------------------------------------
# WebSocket
# ---------------------------------------------------------------------------
def _ws_token(websocket: WebSocket) -> Optional[str]:
    token = websocket.query_params.get("token")
    if token:
        return token
    return websocket.cookies.get("crm_token")


def _peer_presence_event(employee, online: bool) -> dict:
    return {
        "type": "presence",
        "employee_id": int(employee.id),
        "employee_name": employee.name,
        "online": bool(online),
    }


def _broadcast_presence(tenant_id: str, employee_id: int, online: bool) -> None:
    """Fan out a presence hint to users sharing an authorised channel."""
    from models.employee import Employee

    db = SessionLocal()
    try:
        set_session_tenant(db, tenant_id, enforce=True)
        employee = db.query(Employee).filter(Employee.id == int(employee_id)).first()
        if not employee:
            return
        recipients = presence_recipient_user_ids(db, employee)
        recipients = [
            uid
            for uid in recipients
            if uid and int(uid) != int(employee.user_id or 0)
        ]
        internal_chat_ws_manager.publish_to_users_sync(
            recipients, _peer_presence_event(employee, online)
        )
    except Exception as exc:  # pragma: no cover - presence is best effort
        logger.debug("Presence broadcast failed: %s", exc)
    finally:
        db.close()


def _resolve_typing_event(
    tenant_id: str,
    user_id: int,
    channel_id: int,
    is_typing: bool,
):
    """Validate a typing hint and resolve recipients off the event loop."""
    event_db = SessionLocal()
    try:
        set_session_tenant(event_db, tenant_id, enforce=True)
        fresh_user = (
            event_db.query(User)
            .filter(User.id == user_id, User.is_active.is_(True))
            .first()
        )
        if not fresh_user:
            return None
        channel, fresh_employee, _member = assert_channel_access(
            event_db, fresh_user, channel_id
        )
        recipients = channel_recipient_user_ids(
            event_db,
            channel,
            exclude_employee_id=fresh_employee.id,
        )
        if not recipients:
            return None
        return recipients, {
            "type": "typing",
            "channel_id": int(channel.id),
            "employee_id": int(fresh_employee.id),
            "employee_name": fresh_employee.name,
            "is_typing": bool(is_typing),
        }
    finally:
        event_db.close()


@ws_router.websocket("/ws/internal-chat")
async def internal_chat_websocket(websocket: WebSocket) -> None:
    token = _ws_token(websocket)
    if not token:
        await websocket.close(code=1008)
        return

    db = SessionLocal()
    try:
        ensure_tenant_scope(db)
        user = get_user_from_token(token, db)
        employee = get_employee_for_user(db, user)
        tenant_id = get_session_tenant(db) or tenant_of(user)
        if not employee or not is_chat_eligible(employee):
            raise PermissionError("not a chat member")
        user_id = int(user.id)
        employee_id = int(employee.id)
        employee_name = employee.name
    except Exception:
        db.close()
        await websocket.close(code=1008)
        return
    finally:
        try:
            db.close()
        except Exception:
            pass

    await internal_chat_ws_manager.connect(user_id, employee_id, websocket)
    _broadcast_presence(tenant_id, employee_id, True)
    try:
        await websocket.send_json(
            {
                "type": "connected",
                "employee_id": employee_id,
                "employee_name": employee_name,
                "online_employee_ids": sorted(
                    internal_chat_ws_manager.online_employee_ids()
                ),
            }
        )
        while True:
            raw = await websocket.receive_text()
            if len(raw) > 4000:
                continue
            try:
                data = json.loads(raw)
            except (ValueError, TypeError):
                continue
            if not isinstance(data, dict):
                continue

            event_type = str(data.get("type") or "").lower()
            if event_type == "ping":
                await websocket.send_json({"type": "pong"})
                continue

            if event_type == "typing":
                channel_id = data.get("channel_id")
                try:
                    channel_id = int(channel_id)
                except (TypeError, ValueError):
                    continue
                try:
                    event = await asyncio.to_thread(
                        _resolve_typing_event,
                        tenant_id,
                        user_id,
                        channel_id,
                        bool(data.get("is_typing")),
                    )
                    if event:
                        recipients, payload = event
                        await internal_chat_ws_manager.send_to_users(
                            recipients, payload
                        )
                except HTTPException:
                    continue
                except Exception as exc:  # pragma: no cover - transport race
                    logger.debug("Typing event failed: %s", exc)
    except WebSocketDisconnect:
        pass
    except Exception as exc:  # pragma: no cover - transport race
        logger.debug("Internal chat socket closed for user %s: %s", user_id, exc)
    finally:
        last_tab = internal_chat_ws_manager.disconnect(
            user_id, employee_id, websocket
        )
        if last_tab:
            _broadcast_presence(tenant_id, employee_id, False)
