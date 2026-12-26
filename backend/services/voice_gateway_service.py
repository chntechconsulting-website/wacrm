"""Voice Gateway + SIP/WebRTC control-plane service (Option B).

Architecture::

    Browser WebRTC softphone (SIP.js over WSS)
        <-> FreeSWITCH/Asterisk SIP/WebRTC
        <-> GSM/VoLTE gateway (paired, authenticated)
        <-> customer cellular call

Truthfulness / isolation rules enforced in this module:
- Online state is derived only from authenticated gateway heartbeats/webhooks
  and freshness windows, never from an admin toggle or browser optimism.
- Pairing codes and gateway tokens are stored hashed; webhook secrets and SIP
  passwords are encrypted at rest. Secrets are never serialized in listings.
- Call lifecycle status comes from authenticated gateway webhooks only.
  Browser SIP/WebRTC/audio observations are stored separately.
- Browser-only failed/unconfirmed sessions never create call logs.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

from fastapi import HTTPException, status as http_status
from fastapi.encoders import jsonable_encoder
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from config import settings
from models.employee import Employee
from models.lead import Lead
from models.user import User
from models.voice_gateway import (
    EmployeeVoiceAssignment,
    VoiceCallSession,
    VoiceGateway,
    VoiceGatewayChannel,
)
from services.audit import log_audit
from services.mobile_call_flow import (
    get_authorized_lead,
    resolve_customer_context,
    validate_customer_phone,
)
from services.notification_ws_manager import notification_ws_manager
from services.voice_gateway_crypto import (
    build_sip_dial_uri,
    decrypt_voice_secret,
    encrypt_voice_secret,
    generate_gateway_token,
    generate_pairing_code,
    generate_sip_password,
    generate_webhook_secret,
    normalize_pairing_code,
    phone_digits,
    secret_last4,
    sha256_hex,
    validate_sip_domain,
    validate_sip_target,
    validate_sip_username,
    validate_sip_ws_url,
    verify_webhook_signature,
)
from utils.timezone import get_ist_now

logger = logging.getLogger("voice_gateway_service")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
GATEWAY_STATUS_PENDING_PAIRING = "PENDING_PAIRING"
GATEWAY_STATUS_OFFLINE = "OFFLINE"
GATEWAY_STATUS_ONLINE = "ONLINE"
GATEWAY_STATUS_DISABLED = "DISABLED"

CHANNEL_STATUS_OFFLINE = "OFFLINE"
CHANNEL_STATUS_ONLINE = "ONLINE"
CHANNEL_STATUS_DISABLED = "DISABLED"

SOFTPHONE_STATUS_OFFLINE = "OFFLINE"
SOFTPHONE_STATUS_ONLINE = "ONLINE"

SESSION_STATUS_CREATED = "CREATED"
SESSION_STATUS_RINGING = "RINGING"
SESSION_STATUS_CONNECTED = "CONNECTED"
SESSION_STATUS_ENDED = "ENDED"
SESSION_STATUS_FAILED = "FAILED"
SESSION_STATUS_CANCELLED = "CANCELLED"
SESSION_ACTIVE_STATUSES = (
    SESSION_STATUS_CREATED,
    SESSION_STATUS_RINGING,
    SESSION_STATUS_CONNECTED,
)
SESSION_TERMINAL_STATUSES = (
    SESSION_STATUS_ENDED,
    SESSION_STATUS_FAILED,
    SESSION_STATUS_CANCELLED,
)
SESSION_STATUS_LABELS = {
    SESSION_STATUS_CREATED: "Starting call",
    SESSION_STATUS_RINGING: "Ringing",
    SESSION_STATUS_CONNECTED: "Connected",
    SESSION_STATUS_ENDED: "Call ended",
    SESSION_STATUS_FAILED: "Call failed",
    SESSION_STATUS_CANCELLED: "Call cancelled",
}

SESSION_OUTCOMES = (
    "COMPLETED",
    "MISSED",
    "REJECTED",
    "NO_ANSWER",
    "BUSY",
    "CANCELLED",
    "FAILED",
)

CALL_ORIGIN_OUTBOUND = "Web to Voice Gateway SIM"
CALL_ORIGIN_INBOUND = "Incoming via Voice Gateway"
CALLING_METHOD_VOICE_GATEWAY = "VOICE_GATEWAY"

GATEWAY_EVIDENCE_WEBHOOK = "GATEWAY_WEBHOOK"
GATEWAY_EVIDENCE_TIMEOUT = "CRM_GATEWAY_TIMEOUT"

_FINAL_CALL_STATUS_BY_OUTCOME = {
    "COMPLETED": "COMPLETED",
    "MISSED": "MISSED",
    "REJECTED": "REJECTED",
    "NO_ANSWER": "NO_ANSWER",
    "BUSY": "BUSY",
    "CANCELLED": "CANCELLED",
    "FAILED": "FAILED",
}

_ONLINE_PRESENCE_STATES = {"ONLINE", "REGISTERED", "CONNECTED", "READY"}
_OFFLINE_PRESENCE_STATES = {
    "OFFLINE",
    "DISCONNECTED",
    "UNREGISTERED",
    "SIP_ERROR",
    "ERROR",
    "FAILED",
    "UNREGISTERING",
}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def safe_json_loads(raw: Optional[str], default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def safe_json_dumps(value: Any) -> Optional[str]:
    if value is None:
        return None
    try:
        return json.dumps(value, default=str, separators=(",", ":"))
    except Exception:
        return None


def is_terminal_session(session: VoiceCallSession) -> bool:
    return str(session.status or "").upper() in SESSION_TERMINAL_STATUSES


def _setting_seconds(name: str, default: int, minimum: int = 1) -> int:
    try:
        value = int(getattr(settings, name, default) or default)
    except Exception:
        value = default
    return max(minimum, value)


def gateway_offline_seconds() -> int:
    return _setting_seconds("VOICE_GATEWAY_OFFLINE_SECONDS", 90, 5)


def session_start_timeout_seconds() -> int:
    return _setting_seconds("VOICE_GATEWAY_SESSION_START_TIMEOUT_SECONDS", 90, 5)


def session_stale_seconds() -> int:
    return _setting_seconds("VOICE_GATEWAY_SESSION_STALE_SECONDS", 14400, 30)


def ringing_timeout_seconds() -> int:
    return _setting_seconds("VOICE_GATEWAY_RINGING_TIMEOUT_SECONDS", 180, 10)


def softphone_offline_seconds() -> int:
    return _setting_seconds("VOICE_GATEWAY_SOFTPHONE_OFFLINE_SECONDS", 90, 5)


def webhook_max_skew_seconds() -> int:
    return _setting_seconds("VOICE_GATEWAY_WEBHOOK_MAX_SKEW_SECONDS", 300, 5)


def _fresh(value: Optional[datetime], seconds: int, now: datetime) -> bool:
    if value is None:
        return False
    try:
        return (now - value).total_seconds() <= max(1, int(seconds))
    except Exception:
        return False


def gateway_is_online(gateway: Optional[VoiceGateway], now: Optional[datetime] = None) -> bool:
    if gateway is None or not gateway.admin_enabled:
        return False
    if str(gateway.status or "").upper() != GATEWAY_STATUS_ONLINE:
        return False
    now = now or get_ist_now()
    return _fresh(gateway.last_heartbeat_at, gateway_offline_seconds(), now)


def gateway_effective_status(
    gateway: Optional[VoiceGateway], now: Optional[datetime] = None
) -> str:
    if gateway is None:
        return GATEWAY_STATUS_OFFLINE
    if not gateway.admin_enabled:
        return GATEWAY_STATUS_DISABLED
    stored = str(gateway.status or "").upper()
    if stored == GATEWAY_STATUS_PENDING_PAIRING:
        return GATEWAY_STATUS_PENDING_PAIRING
    if stored == GATEWAY_STATUS_ONLINE and gateway_is_online(gateway, now):
        return GATEWAY_STATUS_ONLINE
    return GATEWAY_STATUS_OFFLINE


def channel_effective_status(
    channel: Optional[VoiceGatewayChannel],
    gateway: Optional[VoiceGateway] = None,
    now: Optional[datetime] = None,
) -> str:
    if channel is None:
        return CHANNEL_STATUS_OFFLINE
    if not channel.is_active:
        return CHANNEL_STATUS_DISABLED
    if gateway is not None:
        if not gateway.admin_enabled:
            return CHANNEL_STATUS_DISABLED
        if not gateway_is_online(gateway, now):
            return CHANNEL_STATUS_OFFLINE
    if str(channel.status or "").upper() == CHANNEL_STATUS_DISABLED:
        return CHANNEL_STATUS_DISABLED
    now = now or get_ist_now()
    if str(channel.status or "").upper() == CHANNEL_STATUS_ONLINE and _fresh(
        channel.last_heartbeat_at or channel.last_seen_at,
        gateway_offline_seconds(),
        now,
    ):
        return CHANNEL_STATUS_ONLINE
    return CHANNEL_STATUS_OFFLINE


def softphone_is_online(
    assignment: Optional[EmployeeVoiceAssignment], now: Optional[datetime] = None
) -> bool:
    if assignment is None or not assignment.is_active:
        return False
    if str(assignment.softphone_status or "").upper() != SOFTPHONE_STATUS_ONLINE:
        return False
    now = now or get_ist_now()
    return _fresh(
        assignment.softphone_last_seen_at, softphone_offline_seconds(), now
    )


def get_employee_for_user(db: Session, current_user: User) -> Employee:
    employee = (
        db.query(Employee).filter(Employee.user_id == current_user.id).first()
    )
    if employee is None:
        raise HTTPException(
            status_code=http_status.HTTP_400_BAD_REQUEST,
            detail="No employee profile is linked to this account.",
        )
    return employee


def _configured_sip_domain(assignment: EmployeeVoiceAssignment) -> str:
    return str(
        assignment.sip_domain or settings.VOICE_GATEWAY_SIP_DOMAIN or ""
    ).strip().lower()


def _configured_sip_ws_url(assignment: EmployeeVoiceAssignment) -> str:
    return str(
        assignment.sip_ws_url or settings.VOICE_GATEWAY_SIP_WS_URL or ""
    ).strip()


# ---------------------------------------------------------------------------
# Serialization (never includes raw tokens, webhook secrets or SIP passwords)
# ---------------------------------------------------------------------------
def serialize_gateway(
    gateway: VoiceGateway, now: Optional[datetime] = None
) -> Dict[str, Any]:
    now = now or get_ist_now()
    effective = gateway_effective_status(gateway, now)
    caps = safe_json_loads(gateway.capabilities_json, {})
    return {
        "gateway_id": gateway.gateway_id,
        "name": gateway.name,
        "description": gateway.description,
        "admin_enabled": bool(gateway.admin_enabled),
        "status": effective,
        "stored_status": str(gateway.status or "").upper(),
        "online": effective == GATEWAY_STATUS_ONLINE,
        "last_status_reason": gateway.last_status_reason,
        "firmware_version": gateway.firmware_version,
        "software_version": gateway.software_version,
        "capabilities": caps if isinstance(caps, dict) else {},
        "paired": bool(gateway.token_hash),
        "webhook_secret_configured": bool(gateway.webhook_secret_encrypted),
        "webhook_secret_last4": gateway.webhook_secret_last4,
        "pairing_pending": bool(
            gateway.pairing_code_hash
            and gateway.pairing_code_used_at is None
            and gateway.pairing_code_expires_at is not None
            and gateway.pairing_code_expires_at > now
        ),
        "pairing_code_expires_at": gateway.pairing_code_expires_at,
        "last_heartbeat_at": gateway.last_heartbeat_at,
        "last_connected_at": gateway.last_connected_at,
        "last_disconnected_at": gateway.last_disconnected_at,
        "created_at": gateway.created_at,
        "updated_at": gateway.updated_at,
    }


def serialize_channel(
    channel: VoiceGatewayChannel,
    gateway: Optional[VoiceGateway] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    now = now or get_ist_now()
    stored_gateway = gateway if gateway is not None else getattr(channel, "gateway", None)
    effective = channel_effective_status(channel, stored_gateway, now)
    caps = safe_json_loads(channel.capabilities_json, {})
    return {
        "channel_id": channel.channel_id,
        "gateway_id": stored_gateway.gateway_id if stored_gateway is not None else None,
        "label": channel.label,
        "sim_slot": channel.sim_slot,
        "sim_phone_number": channel.sim_phone_number,
        "sim_iccid": channel.sim_iccid,
        "sim_carrier": channel.sim_carrier,
        "sip_dial_target": channel.sip_dial_target,
        "status": effective,
        "stored_status": str(channel.status or "").upper(),
        "online": effective == CHANNEL_STATUS_ONLINE,
        "is_active": bool(channel.is_active),
        "last_status_reason": channel.last_status_reason,
        "capabilities": caps if isinstance(caps, dict) else {},
        "last_heartbeat_at": channel.last_heartbeat_at,
        "last_seen_at": channel.last_seen_at,
        "last_call_at": channel.last_call_at,
        "created_at": channel.created_at,
        "updated_at": channel.updated_at,
    }


def serialize_assignment(
    assignment: EmployeeVoiceAssignment,
    gateway: Optional[VoiceGateway] = None,
    channel: Optional[VoiceGatewayChannel] = None,
    now: Optional[datetime] = None,
    include_credentials_metadata: bool = True,
) -> Dict[str, Any]:
    now = now or get_ist_now()
    resolved_gateway = gateway or getattr(assignment, "gateway", None)
    resolved_channel = channel or getattr(assignment, "channel", None)
    employee = getattr(assignment, "employee", None)
    return {
        "id": assignment.id,
        "employee_id": assignment.employee_id,
        "employee_name": getattr(employee, "name", None),
        "user_id": assignment.user_id,
        "gateway_id": resolved_gateway.gateway_id if resolved_gateway else None,
        "channel_id": resolved_channel.channel_id if resolved_channel else None,
        "sip_username": assignment.sip_username,
        "sip_domain": _configured_sip_domain(assignment) or None,
        "sip_ws_url": _configured_sip_ws_url(assignment) or None,
        "sip_credentials_configured": bool(
            assignment.sip_username
            and assignment.sip_password_encrypted
            and _configured_sip_domain(assignment)
            and _configured_sip_ws_url(assignment)
        ),
        "has_sip_password": bool(assignment.sip_password_encrypted),
        "sip_password_last4": (
            assignment.sip_password_last4 if include_credentials_metadata else None
        ),
        "is_active": bool(assignment.is_active),
        "softphone_status": (
            SOFTPHONE_STATUS_ONLINE
            if softphone_is_online(assignment, now)
            else SOFTPHONE_STATUS_OFFLINE
        ),
        "softphone_online": softphone_is_online(assignment, now),
        "softphone_state": assignment.softphone_state,
        "softphone_last_seen_at": assignment.softphone_last_seen_at,
        "softphone_last_connected_at": assignment.softphone_last_connected_at,
        "softphone_last_disconnected_at": assignment.softphone_last_disconnected_at,
        "softphone_last_error": assignment.softphone_last_error,
        "softphone_audio_supported": assignment.softphone_audio_supported,
        "gateway": serialize_gateway(resolved_gateway, now) if resolved_gateway else None,
        "channel": (
            serialize_channel(resolved_channel, resolved_gateway, now)
            if resolved_channel
            else None
        ),
        "created_at": assignment.created_at,
        "updated_at": assignment.updated_at,
    }


def serialize_session(
    session: VoiceCallSession, now: Optional[datetime] = None
) -> Dict[str, Any]:
    now = now or get_ist_now()
    status = str(session.status or "").upper()
    terminal = status in SESSION_TERMINAL_STATUSES
    browser_evidence = safe_json_loads(session.browser_audio_evidence_json, {})
    browser_events = safe_json_loads(session.browser_events_json, [])
    if not isinstance(browser_evidence, dict):
        browser_evidence = {}
    if not isinstance(browser_events, list):
        browser_events = []
    history = safe_json_loads(session.status_history_json, [])
    if not isinstance(history, list):
        history = []
    can_cancel = (not terminal) and session.gateway_confirmed_at is None
    can_end = status in (SESSION_STATUS_RINGING, SESSION_STATUS_CONNECTED)
    is_inbound = str(session.direction or "").upper() == "INBOUND"
    can_answer = status == SESSION_STATUS_RINGING and is_inbound
    can_reject = status == SESSION_STATUS_RINGING and is_inbound
    return {
        "id": session.id,
        "session_id": session.session_id,
        "idempotency_key": session.idempotency_key,
        "employee_id": session.employee_id,
        "user_id": session.user_id,
        "direction": str(session.direction or "OUTBOUND").upper(),
        "calling_method": session.calling_method or CALLING_METHOD_VOICE_GATEWAY,
        "calling_method_label": "Call via Voice Gateway",
        "call_origin": session.call_origin,
        "gateway": {
            "gateway_id": session.gateway_id,
            "name": session.gateway_name,
        },
        "channel": {
            "channel_id": session.channel_id,
            "label": session.channel_label,
            "sim_phone_number": session.sim_phone_number,
            "sim_slot": session.sim_slot,
            "sim_iccid": session.sim_iccid,
            "sim_carrier": session.sim_carrier,
        },
        "sim": {
            "phone_number": session.sim_phone_number,
            "slot": session.sim_slot,
            "iccid": session.sim_iccid,
            "carrier": session.sim_carrier,
            "label": session.channel_label,
        },
        "sip_username": session.sip_username,
        "sip_dial_target": session.sip_dial_target,
        "lead_id": session.lead_id,
        "customer_poc_id": session.customer_poc_id,
        "lead_name": session.lead_name,
        "customer_name": session.customer_name,
        "customer_phone": session.customer_phone,
        "employee_name": session.employee_name,
        "notes": session.notes,
        "status": status,
        "status_label": SESSION_STATUS_LABELS.get(
            status, status.replace("_", " ").title()
        ),
        "is_terminal": terminal,
        "outcome": session.outcome,
        "failure_code": session.failure_code,
        "failure_message": session.failure_message,
        "status_history": history,
        "sip_call_id": session.sip_call_id,
        "gateway_call_id": session.gateway_call_id,
        "gateway_confirmed": session.gateway_confirmed_at is not None,
        "gateway_confirmed_at": session.gateway_confirmed_at,
        "gateway_last_event_at": session.gateway_last_event_at,
        "gateway_evidence": session.gateway_evidence,
        "started_at": session.started_at,
        "ringing_at": session.ringing_at,
        "answered_at": session.answered_at,
        "ended_at": session.ended_at,
        "duration_seconds": max(0, int(session.duration_seconds or 0)),
        "browser": {
            "state": session.browser_state,
            "audio_status": session.browser_audio_status,
            "peer_connection_state": session.browser_peer_connection_state,
            "ice_connection_state": session.browser_ice_connection_state,
            "muted": session.browser_muted,
            "last_event_at": session.browser_last_event_at,
            "audio_evidence": browser_evidence,
            "events": browser_events[-20:],
            "authoritative": False,
        },
        "call_log_id": session.call_log_id,
        "log_finalized_at": session.log_finalized_at,
        "can_cancel": can_cancel,
        "can_end_call": can_end,
        "can_answer_call": can_answer,
        "can_reject_call": can_reject,
        "expires_at": session.expires_at,
        "last_event_at": session.last_event_at,
        "created_at": session.created_at,
        "updated_at": session.updated_at,
        "server_time": now,
    }


# ---------------------------------------------------------------------------
# Audit + WebSocket publishing
# ---------------------------------------------------------------------------
def audit_voice(
    db: Session,
    action: str,
    details: str,
    *,
    user_id: Optional[int] = None,
    username: Optional[str] = "system",
    entity_type: str = "VOICE_GATEWAY",
    entity_id: Optional[str] = None,
    ip_address: Optional[str] = None,
) -> None:
    try:
        log_audit(
            db=db,
            user_id=user_id,
            username=username or "system",
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id) if entity_id is not None else None,
            details=details,
            ip_address=ip_address,
        )
    except Exception as exc:  # pragma: no cover - audit must not break flow
        logger.debug("Voice gateway audit failed: %s", exc)


def publish_voice_call(
    session: VoiceCallSession,
    event: Optional[str] = None,
    *,
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    if session is None or session.user_id is None:
        return
    try:
        payload: Dict[str, Any] = {
            "type": "voice_call_status",
            "event": event or str(session.status or "").lower(),
            "session": serialize_session(session),
        }
        if extra:
            payload.update(extra)
        notification_ws_manager.publish_to_user(
            int(session.user_id), jsonable_encoder(payload)
        )
    except Exception as exc:  # pragma: no cover - best-effort transport
        logger.debug("Voice call WS publish failed: %s", exc)


def publish_gateway_status(
    db: Session,
    gateway: VoiceGateway,
    event: str,
    *,
    assignment: Optional[EmployeeVoiceAssignment] = None,
    channel: Optional[VoiceGatewayChannel] = None,
) -> None:
    """Notify assigned employees about gateway/channel/softphone state changes."""
    try:
        if assignment is not None:
            assignments = [assignment]
        else:
            assignments = (
                db.query(EmployeeVoiceAssignment)
                .filter(EmployeeVoiceAssignment.gateway_pk == gateway.id)
                .all()
            )
    except Exception:
        assignments = [assignment] if assignment is not None else []
    gateway_payload = serialize_gateway(gateway)
    notified = set()
    for item in assignments:
        user_id = item.user_id
        if user_id is None and item.employee is not None:
            user_id = item.employee.user_id
        if user_id is None or int(user_id) in notified:
            continue
        notified.add(int(user_id))
        item_channel = channel or getattr(item, "channel", None)
        try:
            notification_ws_manager.publish_to_user(
                int(user_id),
                jsonable_encoder(
                    {
                        "type": "voice_gateway_status",
                        "event": event,
                        "gateway": gateway_payload,
                        "channel": (
                            serialize_channel(item_channel, gateway)
                            if item_channel is not None
                            else None
                        ),
                        "assignment": serialize_assignment(
                            item, gateway, item_channel
                        ),
                    }
                ),
            )
        except Exception as exc:  # pragma: no cover
            logger.debug("Voice gateway WS publish failed: %s", exc)


# ---------------------------------------------------------------------------
# History helpers
# ---------------------------------------------------------------------------
def append_session_history(
    session: VoiceCallSession,
    status: str,
    *,
    label: Optional[str] = None,
    now: Optional[datetime] = None,
    failure_code: Optional[str] = None,
    event: Optional[str] = None,
) -> None:
    now = now or get_ist_now()
    history = safe_json_loads(session.status_history_json, [])
    if not isinstance(history, list):
        history = []
    entry: Dict[str, Any] = {
        "status": status,
        "label": label or SESSION_STATUS_LABELS.get(status, status.title()),
        "at": now.isoformat(),
    }
    if failure_code:
        entry["failure_code"] = failure_code
    if event:
        entry["event"] = event
    history.append(entry)
    session.status_history_json = safe_json_dumps(history[-40:])


def _set_session_status(
    session: VoiceCallSession,
    status: str,
    *,
    now: datetime,
    event: Optional[str] = None,
    count_event: bool = True,
) -> None:
    session.status = status
    session.updated_at = now
    if count_event:
        session.last_event_at = now
        append_session_history(session, status, now=now, event=event)
    if status in SESSION_TERMINAL_STATUSES:
        # Free unique active call slots so the employee/channel can call again.
        session.active_employee_key = None
        session.active_channel_key = None


def _clear_active_keys(session: VoiceCallSession) -> None:
    session.active_employee_key = None
    session.active_channel_key = None


# ---------------------------------------------------------------------------
# Eligibility + ownership lookups
# ---------------------------------------------------------------------------
def get_active_assignment_for_employee(
    db: Session, employee_id: int
) -> Optional[EmployeeVoiceAssignment]:
    return (
        db.query(EmployeeVoiceAssignment)
        .filter(
            EmployeeVoiceAssignment.employee_id == employee_id,
            EmployeeVoiceAssignment.is_active == True,  # noqa: E712
        )
        .order_by(EmployeeVoiceAssignment.id.desc())
        .first()
    )


def get_latest_assignment_for_employee(
    db: Session, employee_id: int
) -> Optional[EmployeeVoiceAssignment]:
    return (
        db.query(EmployeeVoiceAssignment)
        .filter(EmployeeVoiceAssignment.employee_id == employee_id)
        .order_by(EmployeeVoiceAssignment.id.desc())
        .first()
    )


def evaluate_voice_eligibility(
    db: Session,
    *,
    employee: Employee,
    assignment: Optional[EmployeeVoiceAssignment],
    now: Optional[datetime] = None,
    require_softphone: bool = False,
    check_active_session: bool = True,
) -> Optional[Tuple[str, str]]:
    """Return (failure_code, message) when a gateway call cannot be placed."""
    now = now or get_ist_now()
    if assignment is None or not assignment.is_active:
        return (
            "VOICE_GATEWAY_NOT_ASSIGNED",
            "No Voice Gateway SIM channel is assigned to your account. Ask an administrator to assign one.",
        )
    gateway = assignment.gateway
    channel = assignment.channel
    if gateway is None:
        return (
            "VOICE_GATEWAY_NOT_FOUND",
            "The assigned Voice Gateway no longer exists.",
        )
    if not gateway.admin_enabled:
        return (
            "VOICE_GATEWAY_DISABLED",
            "The assigned Voice Gateway is disabled by an administrator.",
        )
    if channel is None or not channel.is_active:
        return (
            "VOICE_GATEWAY_CHANNEL_DISABLED",
            "The assigned Voice Gateway SIM channel is disabled.",
        )
    if str(gateway.status or "").upper() == GATEWAY_STATUS_PENDING_PAIRING:
        return (
            "VOICE_GATEWAY_NOT_PAIRED",
            "The Voice Gateway has not completed pairing yet.",
        )
    if not gateway_is_online(gateway, now):
        return (
            "VOICE_GATEWAY_OFFLINE",
            "The Voice Gateway is offline. Check its power and network connection.",
        )
    if channel_effective_status(channel, gateway, now) != CHANNEL_STATUS_ONLINE:
        reason = channel.last_status_reason or str(channel.status or "").lower()
        return (
            "VOICE_GATEWAY_CHANNEL_OFFLINE",
            f"The assigned gateway SIM channel is not available ({reason or 'offline'}).",
        )
    if not _configured_sip_ws_url(assignment) or not _configured_sip_domain(assignment):
        return (
            "VOICE_GATEWAY_SIP_NOT_CONFIGURED",
            "SIP/WebRTC settings are incomplete for this assignment. Ask an administrator to configure the SIP domain and WSS URL.",
        )
    if require_softphone and not softphone_is_online(assignment, now):
        return (
            "SOFTPHONE_OFFLINE",
            "Your browser softphone is not connected. Connect the softphone before placing a call.",
        )
    if check_active_session:
        active = find_active_session(
            db, employee_id=employee.id, channel_pk=channel.id, now=now
        )
        if active is not None:
            return (
                "VOICE_GATEWAY_BUSY",
                "Another gateway call is already active. End it before placing a new call.",
            )
    return None


def find_active_session(
    db: Session,
    *,
    employee_id: Optional[int] = None,
    channel_pk: Optional[int] = None,
    exclude_session_id: Optional[str] = None,
    now: Optional[datetime] = None,
    expire: bool = True,
) -> Optional[VoiceCallSession]:
    now = now or get_ist_now()
    query = db.query(VoiceCallSession).filter(
        VoiceCallSession.status.in_(list(SESSION_ACTIVE_STATUSES))
    )
    if employee_id is not None:
        query = query.filter(VoiceCallSession.employee_id == employee_id)
    if channel_pk is not None:
        query = query.filter(VoiceCallSession.channel_pk == channel_pk)
    if exclude_session_id:
        query = query.filter(VoiceCallSession.session_id != exclude_session_id)
    rows = query.order_by(VoiceCallSession.id.desc()).all()
    for row in rows:
        if expire and expire_session_if_due(db, row, now=now):
            continue
        if str(row.status or "").upper() in SESSION_ACTIVE_STATUSES:
            return row
    return None


def get_owned_session(
    db: Session,
    current_user: User,
    employee: Employee,
    session_id: str,
) -> VoiceCallSession:
    session = (
        db.query(VoiceCallSession)
        .filter(VoiceCallSession.session_id == str(session_id or "").strip())
        .first()
    )
    if session is None:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail="Voice gateway call session not found.",
        )
    if int(session.employee_id) != int(employee.id) or (
        session.user_id is not None and int(session.user_id) != int(current_user.id)
    ):
        raise HTTPException(
            status_code=http_status.HTTP_403_FORBIDDEN,
            detail="Access denied: this gateway call session belongs to another employee.",
        )
    return session


def get_owned_assignment(
    db: Session,
    current_user: User,
    employee: Employee,
    *,
    require_active: bool = True,
) -> EmployeeVoiceAssignment:
    assignment = get_latest_assignment_for_employee(db, employee.id)
    if assignment is None:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail="No Voice Gateway channel is assigned to your account.",
        )
    if require_active and not assignment.is_active:
        raise HTTPException(
            status_code=http_status.HTTP_403_FORBIDDEN,
            detail="Your Voice Gateway assignment is disabled.",
        )
    return assignment


# ---------------------------------------------------------------------------
# Admin: gateways
# ---------------------------------------------------------------------------
def get_gateway_or_404(db: Session, gateway_id: str) -> VoiceGateway:
    gateway = (
        db.query(VoiceGateway)
        .filter(VoiceGateway.gateway_id == str(gateway_id or "").strip())
        .first()
    )
    if gateway is None:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail="Voice Gateway not found.",
        )
    return gateway


def create_gateway(
    db: Session,
    current_user: User,
    *,
    name: str,
    description: Optional[str] = None,
    ip_address: Optional[str] = None,
) -> VoiceGateway:
    clean_name = str(name or "").strip()
    if not clean_name:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Gateway name is required.",
        )
    gateway_id = f"gw_{uuid.uuid4().hex[:16]}"
    now = get_ist_now()
    gateway = VoiceGateway(
        gateway_id=gateway_id,
        name=clean_name[:150],
        description=(str(description).strip()[:1000] if description else None),
        admin_enabled=True,
        status=GATEWAY_STATUS_PENDING_PAIRING,
        last_status_reason="AWAITING_PAIRING",
        created_by_user_id=current_user.id,
        created_at=now,
        updated_at=now,
    )
    db.add(gateway)
    db.commit()
    db.refresh(gateway)
    audit_voice(
        db,
        "VOICE_GATEWAY_CREATED",
        f"Created Voice Gateway '{gateway.name}' ({gateway.gateway_id}).",
        user_id=current_user.id,
        username=current_user.username,
        entity_type="VOICE_GATEWAY",
        entity_id=gateway.gateway_id,
        ip_address=ip_address,
    )
    return gateway


def issue_pairing_code(
    db: Session,
    current_user: User,
    gateway: VoiceGateway,
    *,
    ip_address: Optional[str] = None,
) -> Tuple[VoiceGateway, str, datetime]:
    now = get_ist_now()
    ttl = _setting_seconds("VOICE_GATEWAY_PAIRING_CODE_TTL_SECONDS", 900, 30)
    code = generate_pairing_code()
    expires = now + timedelta(seconds=ttl)
    gateway.pairing_code_hash = sha256_hex(normalize_pairing_code(code))
    gateway.pairing_code_expires_at = expires
    gateway.pairing_code_used_at = None
    gateway.updated_at = now
    db.commit()
    db.refresh(gateway)
    audit_voice(
        db,
        "VOICE_GATEWAY_PAIRING_CODE_ISSUED",
        f"Issued a one-time pairing code for gateway {gateway.gateway_id} (expires {expires.isoformat()}).",
        user_id=current_user.id,
        username=current_user.username,
        entity_type="VOICE_GATEWAY",
        entity_id=gateway.gateway_id,
        ip_address=ip_address,
    )
    return gateway, code, expires


def set_gateway_enabled(
    db: Session,
    current_user: User,
    gateway: VoiceGateway,
    *,
    enabled: bool,
    reason: Optional[str] = None,
    ip_address: Optional[str] = None,
) -> VoiceGateway:
    now = get_ist_now()
    if not enabled:
        # Only consider sessions belonging to this gateway.
        active = (
            db.query(VoiceCallSession)
            .filter(
                VoiceCallSession.gateway_pk == gateway.id,
                VoiceCallSession.status.in_(list(SESSION_ACTIVE_STATUSES)),
            )
            .first()
        )
        if active is not None:
            raise HTTPException(
                status_code=http_status.HTTP_409_CONFLICT,
                detail="End the active gateway call before disabling the gateway.",
            )
        if gateway.admin_enabled or gateway.status != GATEWAY_STATUS_DISABLED:
            gateway.admin_enabled = False
            gateway.status = GATEWAY_STATUS_DISABLED
            gateway.last_status_reason = (
                str(reason or "DISABLED_BY_ADMIN").strip()[:255] or "DISABLED_BY_ADMIN"
            )
            gateway.last_disconnected_at = now
            gateway.updated_at = now
            channels = (
                db.query(VoiceGatewayChannel)
                .filter(VoiceGatewayChannel.gateway_pk == gateway.id)
                .all()
            )
            for channel in channels:
                if channel.status != CHANNEL_STATUS_DISABLED:
                    channel.status = CHANNEL_STATUS_DISABLED
                    channel.last_status_reason = "GATEWAY_DISABLED"
                    channel.updated_at = now
            db.commit()
            db.refresh(gateway)
            publish_gateway_status(db, gateway, "gateway_disabled")
            audit_voice(
                db,
                "VOICE_GATEWAY_DISABLED",
                f"Disabled gateway {gateway.gateway_id} ({gateway.last_status_reason}).",
                user_id=current_user.id,
                username=current_user.username,
                entity_type="VOICE_GATEWAY",
                entity_id=gateway.gateway_id,
                ip_address=ip_address,
            )
        return gateway

    # Re-enabling never claims ONLINE. It goes OFFLINE until an authenticated
    # heartbeat proves the gateway is connected.
    if not gateway.admin_enabled or gateway.status == GATEWAY_STATUS_DISABLED:
        gateway.admin_enabled = True
        gateway.status = (
            GATEWAY_STATUS_OFFLINE
            if gateway.token_hash
            else GATEWAY_STATUS_PENDING_PAIRING
        )
        gateway.last_status_reason = "ENABLED_AWAITING_HEARTBEAT"
        gateway.updated_at = now
        channels = (
            db.query(VoiceGatewayChannel)
            .filter(VoiceGatewayChannel.gateway_pk == gateway.id)
            .all()
        )
        for channel in channels:
            if channel.is_active and channel.status == CHANNEL_STATUS_DISABLED:
                channel.status = CHANNEL_STATUS_OFFLINE
                channel.last_status_reason = "ENABLED_AWAITING_HEARTBEAT"
                channel.updated_at = now
        db.commit()
        db.refresh(gateway)
        publish_gateway_status(db, gateway, "gateway_enabled")
        audit_voice(
            db,
            "VOICE_GATEWAY_ENABLED",
            f"Enabled gateway {gateway.gateway_id}; waiting for authenticated heartbeat.",
            user_id=current_user.id,
            username=current_user.username,
            entity_type="VOICE_GATEWAY",
            entity_id=gateway.gateway_id,
            ip_address=ip_address,
        )
    return gateway


def serialize_gateway_detail(db: Session, gateway: VoiceGateway) -> Dict[str, Any]:
    now = get_ist_now()
    channels = (
        db.query(VoiceGatewayChannel)
        .filter(VoiceGatewayChannel.gateway_pk == gateway.id)
        .order_by(VoiceGatewayChannel.id.asc())
        .all()
    )
    channel_map = {channel.id: channel for channel in channels}
    assignments = (
        db.query(EmployeeVoiceAssignment)
        .filter(EmployeeVoiceAssignment.gateway_pk == gateway.id)
        .order_by(EmployeeVoiceAssignment.id.asc())
        .all()
    )
    payload = serialize_gateway(gateway, now)
    payload["channels"] = [
        serialize_channel(channel, gateway, now) for channel in channels
    ]
    payload["assignments"] = [
        serialize_assignment(
            assignment,
            gateway,
            channel_map.get(assignment.channel_pk),
            now,
        )
        for assignment in assignments
    ]
    return payload


def list_gateways(db: Session) -> List[Dict[str, Any]]:
    gateways = db.query(VoiceGateway).order_by(VoiceGateway.id.asc()).all()
    return [serialize_gateway_detail(db, gateway) for gateway in gateways]


# ---------------------------------------------------------------------------
# Admin: channels
# ---------------------------------------------------------------------------
def create_channel(
    db: Session,
    current_user: User,
    gateway: VoiceGateway,
    *,
    label: str,
    sim_phone_number: str,
    sip_dial_target: str,
    sim_slot: Optional[int] = None,
    sim_iccid: Optional[str] = None,
    sim_carrier: Optional[str] = None,
    ip_address: Optional[str] = None,
) -> VoiceGatewayChannel:
    cleaned_phone = validate_customer_phone(sim_phone_number)
    if not cleaned_phone:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Enter a valid SIM phone number (7-15 digits, optional +).",
        )
    try:
        cleaned_target = validate_sip_target(sip_dial_target)
    except ValueError as exc:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        )
    clean_label = str(label or "").strip()
    if not clean_label:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Channel label is required.",
        )
    now = get_ist_now()
    channel = VoiceGatewayChannel(
        gateway_pk=gateway.id,
        channel_id=f"vch_{uuid.uuid4().hex[:16]}",
        label=clean_label[:120],
        sim_slot=sim_slot,
        sim_phone_number=cleaned_phone,
        sim_iccid=(str(sim_iccid).strip().upper()[:40] if sim_iccid else None),
        sim_carrier=(str(sim_carrier).strip()[:100] if sim_carrier else None),
        sip_dial_target=cleaned_target,
        status=CHANNEL_STATUS_OFFLINE,
        is_active=True,
        last_status_reason="AWAITING_HEARTBEAT",
        created_at=now,
        updated_at=now,
    )
    if gateway.tenant_id:
        channel.tenant_id = gateway.tenant_id
    db.add(channel)
    db.commit()
    db.refresh(channel)
    audit_voice(
        db,
        "VOICE_GATEWAY_CHANNEL_CREATED",
        f"Added channel '{channel.label}' ({channel.channel_id}) with SIM {channel.sim_phone_number} to gateway {gateway.gateway_id}.",
        user_id=current_user.id,
        username=current_user.username,
        entity_type="VOICE_GATEWAY_CHANNEL",
        entity_id=channel.channel_id,
        ip_address=ip_address,
    )
    return channel


def get_channel_or_404(db: Session, channel_id: str) -> VoiceGatewayChannel:
    channel = (
        db.query(VoiceGatewayChannel)
        .filter(
            VoiceGatewayChannel.channel_id == str(channel_id or "").strip()
        )
        .first()
    )
    if channel is None:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail="Voice Gateway channel not found.",
        )
    return channel


def update_channel(
    db: Session,
    current_user: User,
    channel: VoiceGatewayChannel,
    *,
    label: Optional[str] = None,
    sim_slot: Optional[int] = None,
    sim_phone_number: Optional[str] = None,
    sim_iccid: Optional[str] = None,
    sim_carrier: Optional[str] = None,
    sip_dial_target: Optional[str] = None,
    is_active: Optional[bool] = None,
    ip_address: Optional[str] = None,
) -> VoiceGatewayChannel:
    gateway = channel.gateway
    now = get_ist_now()
    identity_changed = False
    if label is not None:
        clean = str(label).strip()
        if not clean:
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Channel label must not be empty.",
            )
        channel.label = clean[:120]
    if sim_phone_number is not None:
        cleaned_phone = validate_customer_phone(sim_phone_number)
        if not cleaned_phone:
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Enter a valid SIM phone number (7-15 digits, optional +).",
            )
        if cleaned_phone != channel.sim_phone_number:
            identity_changed = True
        channel.sim_phone_number = cleaned_phone
    if sim_slot is not None:
        if sim_slot != channel.sim_slot:
            identity_changed = True
        channel.sim_slot = sim_slot
    if sim_iccid is not None:
        cleaned_iccid = str(sim_iccid).strip().upper()[:40] or None
        if cleaned_iccid != channel.sim_iccid:
            identity_changed = True
        channel.sim_iccid = cleaned_iccid
    if sim_carrier is not None:
        channel.sim_carrier = str(sim_carrier).strip()[:100] or None
    if sip_dial_target is not None:
        try:
            channel.sip_dial_target = validate_sip_target(sip_dial_target)
        except ValueError as exc:
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            )
    if is_active is not None:
        if bool(is_active) != bool(channel.is_active):
            if not is_active:
                active = (
                    db.query(VoiceCallSession)
                    .filter(
                        VoiceCallSession.channel_pk == channel.id,
                        VoiceCallSession.status.in_(list(SESSION_ACTIVE_STATUSES)),
                    )
                    .first()
                )
                if active is not None:
                    raise HTTPException(
                        status_code=http_status.HTTP_409_CONFLICT,
                        detail="End the active call on this channel before disabling it.",
                    )
        channel.is_active = bool(is_active)
        if not channel.is_active:
            channel.status = CHANNEL_STATUS_DISABLED
            channel.last_status_reason = "DISABLED_BY_ADMIN"
        elif channel.status == CHANNEL_STATUS_DISABLED:
            # Cannot become ONLINE from admin input; wait for a heartbeat that
            # proves the configured SIM/channel is actually registered.
            channel.status = CHANNEL_STATUS_OFFLINE
            channel.last_status_reason = "ENABLED_AWAITING_HEARTBEAT"
    if identity_changed and channel.is_active:
        # A changed SIM identity invalidates previous online proof.
        channel.status = CHANNEL_STATUS_OFFLINE
        channel.last_status_reason = "CONFIGURATION_CHANGED"
    channel.updated_at = now
    db.commit()
    db.refresh(channel)
    publish_gateway_status(db, gateway, "channel_updated", channel=channel)
    audit_voice(
        db,
        "VOICE_GATEWAY_CHANNEL_UPDATED",
        f"Updated channel {channel.channel_id} (active={channel.is_active}, sim={channel.sim_phone_number}).",
        user_id=current_user.id,
        username=current_user.username,
        entity_type="VOICE_GATEWAY_CHANNEL",
        entity_id=channel.channel_id,
        ip_address=ip_address,
    )
    return channel


# ---------------------------------------------------------------------------
# Gateway pairing + authentication + heartbeat
# ---------------------------------------------------------------------------
def pair_gateway(
    db: Session,
    *,
    pairing_code: str,
    firmware_version: Optional[str] = None,
    software_version: Optional[str] = None,
    capabilities: Optional[Dict[str, Any]] = None,
    ip_address: Optional[str] = None,
) -> Dict[str, Any]:
    normalized = normalize_pairing_code(pairing_code)
    if len(normalized) < 4:
        raise HTTPException(
            status_code=http_status.HTTP_401_UNAUTHORIZED,
            detail="Pairing code is invalid or expired.",
        )
    code_hash = sha256_hex(normalized)
    now = get_ist_now()
    gateway = (
        db.query(VoiceGateway)
        .filter(VoiceGateway.pairing_code_hash == code_hash)
        .first()
    )
    if gateway is None:
        raise HTTPException(
            status_code=http_status.HTTP_401_UNAUTHORIZED,
            detail="Pairing code is invalid or expired.",
        )
    if (
        gateway.pairing_code_used_at is not None
        or gateway.pairing_code_expires_at is None
        or gateway.pairing_code_expires_at <= now
    ):
        raise HTTPException(
            status_code=http_status.HTTP_401_UNAUTHORIZED,
            detail="Pairing code is invalid or expired.",
        )
    if not gateway.admin_enabled:
        raise HTTPException(
            status_code=http_status.HTTP_403_FORBIDDEN,
            detail="This Voice Gateway is disabled by an administrator.",
        )
    if gateway.tenant_id:
        try:
            from services.tenant_context import set_session_tenant

            set_session_tenant(db, gateway.tenant_id)
        except Exception:
            pass

    token = generate_gateway_token()
    webhook_secret = generate_webhook_secret()
    was_online = gateway_is_online(gateway, now)
    gateway.token_hash = sha256_hex(token)
    gateway.webhook_secret_encrypted = encrypt_voice_secret(webhook_secret)
    gateway.webhook_secret_last4 = secret_last4(webhook_secret)
    gateway.pairing_code_hash = None
    gateway.pairing_code_expires_at = None
    gateway.pairing_code_used_at = now
    # Pairing (or re-pairing, which rotates credentials) never claims online.
    gateway.status = GATEWAY_STATUS_OFFLINE
    gateway.last_status_reason = "PAIRED_AWAITING_HEARTBEAT"
    if was_online or gateway.last_connected_at is not None:
        gateway.last_disconnected_at = now
    if firmware_version:
        gateway.firmware_version = str(firmware_version).strip()[:80] or None
    if software_version:
        gateway.software_version = str(software_version).strip()[:80] or None
    if capabilities:
        gateway.capabilities_json = safe_json_dumps(capabilities)
    gateway.updated_at = now
    db.commit()
    db.refresh(gateway)
    audit_voice(
        db,
        "VOICE_GATEWAY_PAIRED",
        f"Gateway {gateway.gateway_id} completed pairing; token and webhook secret rotated.",
        username="gateway",
        entity_type="VOICE_GATEWAY",
        entity_id=gateway.gateway_id,
        ip_address=ip_address,
    )
    channels = (
        db.query(VoiceGatewayChannel)
        .filter(VoiceGatewayChannel.gateway_pk == gateway.id)
        .order_by(VoiceGatewayChannel.id.asc())
        .all()
    )
    publish_gateway_status(db, gateway, "gateway_paired")
    return {
        "gateway_id": gateway.gateway_id,
        "gateway_token": token,
        "webhook_secret": webhook_secret,
        "webhook_headers": {
            "X-Voice-Gateway-Id": gateway.gateway_id,
            "X-Voice-Timestamp": "<unix_seconds>",
            "X-Voice-Signature": "hex(HMAC_SHA256(webhook_secret, timestamp + '.' + raw_body))",
        },
        "webhook_path": f"{settings.API_V1_STR}/voice-gateway/webhooks/calls",
        "heartbeat_interval_seconds": _setting_seconds(
            "VOICE_GATEWAY_HEARTBEAT_INTERVAL_SECONDS", 30, 5
        ),
        "offline_seconds": gateway_offline_seconds(),
        "channels": [
            serialize_channel(channel, gateway, now) for channel in channels
        ],
    }


def authenticate_gateway_request(
    db: Session, authorization: Optional[str]
) -> VoiceGateway:
    raw = str(authorization or "").strip()
    if not raw.lower().startswith("bearer "):
        raise HTTPException(
            status_code=http_status.HTTP_401_UNAUTHORIZED,
            detail="Gateway bearer token is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = raw[7:].strip()
    if not token:
        raise HTTPException(
            status_code=http_status.HTTP_401_UNAUTHORIZED,
            detail="Gateway bearer token is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token_hash = sha256_hex(token)
    gateway = (
        db.query(VoiceGateway)
        .filter(VoiceGateway.token_hash == token_hash)
        .first()
    )
    if gateway is None:
        raise HTTPException(
            status_code=http_status.HTTP_401_UNAUTHORIZED,
            detail="Invalid gateway token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if gateway.tenant_id:
        try:
            from services.tenant_context import set_session_tenant

            set_session_tenant(db, gateway.tenant_id)
        except Exception:
            pass
    return gateway


def _sim_phone_matches(configured: Optional[str], reported: Optional[str]) -> bool:
    if not reported:
        return True
    configured_digits = phone_digits(configured)
    reported_digits = phone_digits(reported)
    if not configured_digits or not reported_digits:
        return True
    if configured_digits == reported_digits:
        return True
    if len(configured_digits) >= 10 and len(reported_digits) >= 10:
        return configured_digits[-10:] == reported_digits[-10:]
    return False


def process_gateway_heartbeat(
    db: Session,
    gateway: VoiceGateway,
    *,
    firmware_version: Optional[str] = None,
    software_version: Optional[str] = None,
    capabilities: Optional[Dict[str, Any]] = None,
    channel_reports: Optional[List[Dict[str, Any]]] = None,
    ip_address: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    now = now or get_ist_now()
    if not gateway.admin_enabled:
        raise HTTPException(
            status_code=http_status.HTTP_403_FORBIDDEN,
            detail="This Voice Gateway is disabled by an administrator.",
        )
    prior_online = gateway_is_online(gateway, now)
    prior_stored_status = str(gateway.status or "").upper()
    state_changed = (not prior_online) or prior_stored_status != GATEWAY_STATUS_ONLINE

    gateway.last_heartbeat_at = now
    gateway.last_seen_ip = (str(ip_address).strip()[:64] if ip_address else None)
    gateway.firmware_version = (
        str(firmware_version).strip()[:80]
        if firmware_version
        else gateway.firmware_version
    )
    gateway.software_version = (
        str(software_version).strip()[:80]
        if software_version
        else gateway.software_version
    )
    if capabilities:
        gateway.capabilities_json = safe_json_dumps(capabilities)
    if not prior_online:
        gateway.last_connected_at = now
    gateway.status = GATEWAY_STATUS_ONLINE
    gateway.last_status_reason = None
    gateway.updated_at = now

    channels = (
        db.query(VoiceGatewayChannel)
        .filter(VoiceGatewayChannel.gateway_pk == gateway.id)
        .order_by(VoiceGatewayChannel.id.asc())
        .all()
    )
    channel_map = {channel.channel_id: channel for channel in channels}
    reports_by_id: Dict[str, Dict[str, Any]] = {}
    for report in channel_reports or []:
        cid = str(report.get("channel_id") or "").strip()
        if cid:
            reports_by_id[cid] = report
    ignored_channels: List[str] = []

    for channel in channels:
        prior_effective = channel_effective_status(channel, gateway, now)
        report = reports_by_id.get(channel.channel_id)
        if not channel.is_active:
            if report is not None:
                ignored_channels.append(channel.channel_id)
            if channel.status != CHANNEL_STATUS_DISABLED:
                channel.status = CHANNEL_STATUS_DISABLED
                channel.last_status_reason = "DISABLED_BY_ADMIN"
                channel.updated_at = now
            if channel_effective_status(channel, gateway, now) != prior_effective:
                state_changed = True
            continue
        if report is None:
            # Not reported in this heartbeat: it cannot be marked online.
            if (
                channel.status != CHANNEL_STATUS_OFFLINE
                or channel.last_status_reason != "NOT_REPORTED_IN_HEARTBEAT"
            ):
                channel.status = CHANNEL_STATUS_OFFLINE
                channel.last_status_reason = "NOT_REPORTED_IN_HEARTBEAT"
                channel.updated_at = now
            if channel_effective_status(channel, gateway, now) != prior_effective:
                state_changed = True
            continue

        channel.last_heartbeat_at = now
        channel.last_seen_at = now
        channel.updated_at = now
        details = report.get("details")
        if isinstance(details, dict) and details:
            existing_caps = safe_json_loads(channel.capabilities_json, {})
            if not isinstance(existing_caps, dict):
                existing_caps = {}
            existing_caps.update(details)
            channel.capabilities_json = safe_json_dumps(existing_caps)

        reason: Optional[str] = None
        if not bool(report.get("registered")):
            reason = "CHANNEL_NOT_REGISTERED"
        elif report.get("sim_phone_number") is not None and not _sim_phone_matches(
            channel.sim_phone_number, report.get("sim_phone_number")
        ):
            reason = "SIM_PHONE_MISMATCH"
        elif (
            report.get("sim_iccid")
            and channel.sim_iccid
            and str(report.get("sim_iccid")).strip().upper()
            != str(channel.sim_iccid).strip().upper()
        ):
            reason = "SIM_ICCID_MISMATCH"
        elif (
            report.get("sim_slot") is not None
            and channel.sim_slot is not None
            and int(report.get("sim_slot")) != int(channel.sim_slot)
        ):
            reason = "SIM_SLOT_MISMATCH"

        if reason is None:
            channel.status = CHANNEL_STATUS_ONLINE
            channel.last_status_reason = None
        else:
            channel.status = CHANNEL_STATUS_OFFLINE
            channel.last_status_reason = reason
        if channel_effective_status(channel, gateway, now) != prior_effective:
            state_changed = True

    for cid in reports_by_id:
        if cid not in channel_map:
            ignored_channels.append(cid)

    db.commit()
    db.refresh(gateway)
    for channel in channels:
        try:
            db.refresh(channel)
        except Exception:
            pass

    if state_changed:
        publish_gateway_status(db, gateway, "heartbeat")
    if not prior_online:
        audit_voice(
            db,
            "VOICE_GATEWAY_ONLINE",
            f"Gateway {gateway.gateway_id} authenticated heartbeat; now online.",
            username="gateway",
            entity_type="VOICE_GATEWAY",
            entity_id=gateway.gateway_id,
            ip_address=ip_address,
        )

    active_sessions = (
        db.query(VoiceCallSession)
        .filter(
            VoiceCallSession.gateway_pk == gateway.id,
            VoiceCallSession.status.in_(list(SESSION_ACTIVE_STATUSES)),
        )
        .order_by(VoiceCallSession.id.asc())
        .all()
    )
    return {
        "accepted": True,
        "gateway": serialize_gateway(gateway, now),
        "channels": [serialize_channel(channel, gateway, now) for channel in channels],
        "active_sessions": [
            serialize_session(session, now) for session in active_sessions
        ],
        "ignored_channels": ignored_channels,
        "server_time": now,
        "heartbeat_interval_seconds": _setting_seconds(
            "VOICE_GATEWAY_HEARTBEAT_INTERVAL_SECONDS", 30, 5
        ),
        "offline_seconds": gateway_offline_seconds(),
    }


# ---------------------------------------------------------------------------
# Admin: employee assignments (SIP credentials encrypted at rest)
# ---------------------------------------------------------------------------
def _resolve_assignment_sip_settings(
    *,
    sip_domain: Optional[str],
    sip_ws_url: Optional[str],
) -> Tuple[str, str]:
    raw_domain = sip_domain or settings.VOICE_GATEWAY_SIP_DOMAIN
    raw_ws = sip_ws_url or settings.VOICE_GATEWAY_SIP_WS_URL
    try:
        domain = validate_sip_domain(raw_domain)
    except ValueError as exc:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"{exc} Set the assignment SIP domain or VOICE_GATEWAY_SIP_DOMAIN.",
        )
    try:
        ws_url = validate_sip_ws_url(raw_ws)
    except ValueError as exc:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"{exc} Set the assignment SIP WebSocket URL or VOICE_GATEWAY_SIP_WS_URL.",
        )
    return domain, ws_url


def create_assignment(
    db: Session,
    current_user: User,
    *,
    employee_id: int,
    channel_id: str,
    sip_username: Optional[str] = None,
    sip_password: Optional[str] = None,
    sip_domain: Optional[str] = None,
    sip_ws_url: Optional[str] = None,
    rotate_sip_password: bool = False,
    ip_address: Optional[str] = None,
) -> EmployeeVoiceAssignment:
    employee = db.query(Employee).filter(Employee.id == int(employee_id)).first()
    if employee is None:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail="Employee not found.",
        )
    channel = get_channel_or_404(db, channel_id)
    gateway = channel.gateway
    if gateway is None:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail="Voice Gateway for this channel no longer exists.",
        )
    existing_emp = (
        db.query(EmployeeVoiceAssignment)
        .filter(EmployeeVoiceAssignment.employee_id == employee.id)
        .first()
    )
    if existing_emp is not None:
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail="This employee already has a Voice Gateway assignment. Revoke it before assigning another channel.",
        )
    existing_channel = (
        db.query(EmployeeVoiceAssignment)
        .filter(EmployeeVoiceAssignment.channel_pk == channel.id)
        .first()
    )
    if existing_channel is not None:
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail="This gateway SIM channel is already assigned to another employee.",
        )
    default_username = f"emp{employee.id}.{channel.channel_id[-6:]}"
    try:
        username = validate_sip_username(sip_username or default_username)
    except ValueError as exc:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        )
    dup_username = (
        db.query(EmployeeVoiceAssignment)
        .filter(EmployeeVoiceAssignment.sip_username == username)
        .first()
    )
    if dup_username is not None:
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail="That SIP username is already used by another assignment.",
        )
    domain, ws_url = _resolve_assignment_sip_settings(
        sip_domain=sip_domain, sip_ws_url=sip_ws_url
    )
    if rotate_sip_password or not sip_password:
        plain_password = generate_sip_password()
    else:
        plain_password = str(sip_password)
        if len(plain_password) < 8 or len(plain_password) > 128:
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="SIP password must be between 8 and 128 characters.",
            )
    now = get_ist_now()
    assignment = EmployeeVoiceAssignment(
        employee_id=employee.id,
        user_id=employee.user_id,
        gateway_pk=gateway.id,
        channel_pk=channel.id,
        sip_username=username,
        sip_password_encrypted=encrypt_voice_secret(plain_password),
        sip_password_last4=secret_last4(plain_password),
        sip_domain=domain,
        sip_ws_url=ws_url,
        is_active=True,
        softphone_status=SOFTPHONE_STATUS_OFFLINE,
        created_by_user_id=current_user.id,
        created_at=now,
        updated_at=now,
    )
    tenant_id = gateway.tenant_id or channel.tenant_id
    if tenant_id:
        assignment.tenant_id = tenant_id
    db.add(assignment)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail="The assignment conflicts with an existing employee, channel or SIP username.",
        )
    db.refresh(assignment)
    audit_voice(
        db,
        "VOICE_GATEWAY_ASSIGNMENT_CREATED",
        f"Assigned employee {employee.id} to gateway {gateway.gateway_id} channel {channel.channel_id} (SIP user {username}).",
        user_id=current_user.id,
        username=current_user.username,
        entity_type="VOICE_GATEWAY_ASSIGNMENT",
        entity_id=str(assignment.id),
        ip_address=ip_address,
    )
    return assignment


def get_assignment_or_404(db: Session, assignment_id: int) -> EmployeeVoiceAssignment:
    assignment = (
        db.query(EmployeeVoiceAssignment)
        .filter(EmployeeVoiceAssignment.id == int(assignment_id))
        .first()
    )
    if assignment is None:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail="Voice Gateway assignment not found.",
        )
    return assignment


def update_assignment(
    db: Session,
    current_user: User,
    assignment: EmployeeVoiceAssignment,
    *,
    sip_username: Optional[str] = None,
    sip_password: Optional[str] = None,
    sip_domain: Optional[str] = None,
    sip_ws_url: Optional[str] = None,
    rotate_sip_password: bool = False,
    ip_address: Optional[str] = None,
) -> EmployeeVoiceAssignment:
    active = find_active_session(
        db, employee_id=assignment.employee_id, now=get_ist_now()
    )
    if active is not None:
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail="End the active gateway call before changing SIP credentials.",
        )
    changed = False
    if sip_username is not None:
        try:
            username = validate_sip_username(sip_username)
        except ValueError as exc:
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            )
        dup = (
            db.query(EmployeeVoiceAssignment)
            .filter(
                EmployeeVoiceAssignment.sip_username == username,
                EmployeeVoiceAssignment.id != assignment.id,
            )
            .first()
        )
        if dup is not None:
            raise HTTPException(
                status_code=http_status.HTTP_409_CONFLICT,
                detail="That SIP username is already used by another assignment.",
            )
        if username != assignment.sip_username:
            assignment.sip_username = username
            changed = True
    new_password: Optional[str] = None
    if rotate_sip_password:
        new_password = generate_sip_password()
    elif sip_password:
        if len(sip_password) < 8 or len(sip_password) > 128:
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="SIP password must be between 8 and 128 characters.",
            )
        new_password = str(sip_password)
    if new_password is not None:
        assignment.sip_password_encrypted = encrypt_voice_secret(new_password)
        assignment.sip_password_last4 = secret_last4(new_password)
        changed = True
    if sip_domain is not None or sip_ws_url is not None:
        domain, ws_url = _resolve_assignment_sip_settings(
            sip_domain=sip_domain if sip_domain is not None else assignment.sip_domain,
            sip_ws_url=sip_ws_url if sip_ws_url is not None else assignment.sip_ws_url,
        )
        if domain != assignment.sip_domain or ws_url != assignment.sip_ws_url:
            assignment.sip_domain = domain
            assignment.sip_ws_url = ws_url
            changed = True
    now = get_ist_now()
    if changed:
        # Credential/config changes require the browser to register again.
        assignment.softphone_status = SOFTPHONE_STATUS_OFFLINE
        assignment.softphone_state = "CREDENTIALS_CHANGED"
        assignment.softphone_last_disconnected_at = now
        assignment.softphone_last_error = None
        assignment.updated_at = now
        db.commit()
        db.refresh(assignment)
        publish_gateway_status(
            db,
            assignment.gateway,
            "assignment_updated",
            assignment=assignment,
            channel=assignment.channel,
        )
        audit_voice(
            db,
            "VOICE_GATEWAY_ASSIGNMENT_UPDATED",
            f"Updated assignment {assignment.id} for employee {assignment.employee_id} (SIP user {assignment.sip_username}).",
            user_id=current_user.id,
            username=current_user.username,
            entity_type="VOICE_GATEWAY_ASSIGNMENT",
            entity_id=str(assignment.id),
            ip_address=ip_address,
        )
    return assignment


def delete_assignment(
    db: Session,
    current_user: User,
    assignment: EmployeeVoiceAssignment,
    *,
    ip_address: Optional[str] = None,
) -> None:
    active = find_active_session(
        db, employee_id=assignment.employee_id, now=get_ist_now()
    )
    if active is not None:
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail="End the active gateway call before revoking this assignment.",
        )
    assignment_id = assignment.id
    employee_id = assignment.employee_id
    user_id = assignment.user_id
    gateway = assignment.gateway
    channel = assignment.channel
    gateway_payload = serialize_gateway(gateway) if gateway is not None else None
    channel_payload = (
        serialize_channel(channel, gateway) if channel is not None else None
    )
    db.delete(assignment)
    db.commit()
    if gateway is not None:
        publish_gateway_status(db, gateway, "assignment_revoked")
    if user_id is not None and gateway_payload is not None:
        try:
            notification_ws_manager.publish_to_user(
                int(user_id),
                jsonable_encoder(
                    {
                        "type": "voice_gateway_status",
                        "event": "assignment_revoked",
                        "gateway": gateway_payload,
                        "channel": channel_payload,
                        "assignment": {
                            "id": assignment_id,
                            "employee_id": employee_id,
                            "is_active": False,
                        },
                    }
                ),
            )
        except Exception:
            pass
    audit_voice(
        db,
        "VOICE_GATEWAY_ASSIGNMENT_REVOKED",
        f"Revoked Voice Gateway assignment {assignment_id} for employee {employee_id}; freed employee and channel slots.",
        user_id=current_user.id,
        username=current_user.username,
        entity_type="VOICE_GATEWAY_ASSIGNMENT",
        entity_id=str(assignment_id),
        ip_address=ip_address,
    )


# ---------------------------------------------------------------------------
# Owner: context, credentials, presence
# ---------------------------------------------------------------------------
def get_sip_credentials(
    db: Session,
    current_user: User,
    employee: Employee,
    *,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    now = now or get_ist_now()
    assignment = get_owned_assignment(db, current_user, employee, require_active=True)
    gateway = assignment.gateway
    channel = assignment.channel
    if gateway is None or not gateway.admin_enabled:
        raise HTTPException(
            status_code=http_status.HTTP_403_FORBIDDEN,
            detail="The assigned Voice Gateway is disabled.",
        )
    if channel is None or not channel.is_active:
        raise HTTPException(
            status_code=http_status.HTTP_403_FORBIDDEN,
            detail="The assigned Voice Gateway channel is disabled.",
        )
    password = decrypt_voice_secret(assignment.sip_password_encrypted)
    if not password:
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Stored SIP credentials could not be decrypted.",
        )
    domain = _configured_sip_domain(assignment)
    ws_url = _configured_sip_ws_url(assignment)
    if not domain or not ws_url:
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail="SIP/WebRTC settings are not fully configured for this assignment.",
        )
    return {
        "assignment_id": assignment.id,
        "employee_id": employee.id,
        "sip_username": assignment.sip_username,
        "sip_password": password,
        "sip_domain": domain,
        "sip_ws_url": ws_url,
        "gateway_id": gateway.gateway_id,
        "gateway_name": gateway.name,
        "channel_id": channel.channel_id,
        "channel_label": channel.label,
        "sim_phone_number": channel.sim_phone_number,
        "sim_slot": channel.sim_slot,
        "sim_carrier": channel.sim_carrier,
        "gateway_status": gateway_effective_status(gateway, now),
        "channel_status": channel_effective_status(channel, gateway, now),
        "server_time": now,
    }


def build_voice_context(
    db: Session,
    current_user: User,
    employee: Employee,
    *,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    now = now or get_ist_now()
    assignment = get_latest_assignment_for_employee(db, employee.id)
    active = find_active_session(db, employee_id=employee.id, now=now, expire=True)
    active_payload = serialize_session(active, now) if active is not None else None
    gateway_ready = False
    failure_code: Optional[str] = None
    failure_message: Optional[str] = None
    softphone_online = False

    if assignment is None:
        failure_code = "VOICE_GATEWAY_NOT_ASSIGNED"
        failure_message = (
            "No Voice Gateway SIM channel is assigned to your account. "
            "Ask an administrator to assign one."
        )
    else:
        gateway = assignment.gateway
        channel = assignment.channel
        softphone_online = softphone_is_online(assignment, now)
        gateway_failure = evaluate_voice_eligibility(
            db,
            employee=employee,
            assignment=assignment,
            now=now,
            require_softphone=False,
            check_active_session=False,
        )
        if gateway_failure is not None:
            failure_code, failure_message = gateway_failure
        else:
            gateway_ready = True
            if active_payload is not None:
                failure_code = "VOICE_GATEWAY_BUSY"
                failure_message = (
                    "A gateway call is already active. End it before placing a new call."
                )
            elif not softphone_online:
                failure_code = "SOFTPHONE_OFFLINE"
                failure_message = (
                    "Connect the browser softphone before placing a call."
                )

    eligible = bool(gateway_ready and softphone_online and active_payload is None)
    gateway_obj = assignment.gateway if assignment is not None else None
    channel_obj = assignment.channel if assignment is not None else None
    assignment_payload = (
        serialize_assignment(assignment, gateway_obj, channel_obj, now)
        if assignment is not None
        else None
    )
    return {
        "assigned": assignment is not None and bool(assignment.is_active),
        "assignment": assignment_payload,
        "gateway": (
            serialize_gateway(gateway_obj, now) if gateway_obj is not None else None
        ),
        "channel": (
            serialize_channel(channel_obj, gateway_obj, now)
            if channel_obj is not None
            else None
        ),
        "office_sim": (
            {
                "configured": True,
                "status": (
                    "ONLINE"
                    if channel_obj is not None
                    and channel_effective_status(channel_obj, gateway_obj, now)
                    == CHANNEL_STATUS_ONLINE
                    else "OFFLINE"
                ),
                "phone_number": channel_obj.sim_phone_number,
                "sim_slot": channel_obj.sim_slot,
                "carrier": channel_obj.sim_carrier,
                "label": channel_obj.label,
                "channel_id": channel_obj.channel_id,
                "gateway_id": gateway_obj.gateway_id if gateway_obj else None,
            }
            if channel_obj is not None
            else {"configured": False}
        ),
        "calling_method": CALLING_METHOD_VOICE_GATEWAY,
        "calling_method_label": "Call via Voice Gateway",
        "gateway_ready": gateway_ready,
        "softphone_online": softphone_online,
        "eligible": eligible,
        "can_place_call": eligible,
        "failure_code": failure_code,
        "failure_message": failure_message,
        "active_session": active_payload,
        "server_time": now,
        "heartbeat_interval_seconds": _setting_seconds(
            "VOICE_GATEWAY_BROWSER_HEARTBEAT_INTERVAL_SECONDS", 20, 5
        ),
        "softphone_offline_seconds": softphone_offline_seconds(),
        "offline_seconds": gateway_offline_seconds(),
    }


def record_softphone_presence(
    db: Session,
    current_user: User,
    employee: Employee,
    assignment: EmployeeVoiceAssignment,
    *,
    state: str,
    audio_supported: Optional[bool] = None,
    error: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    now = now or get_ist_now()
    normalized = str(state or "").strip().upper()
    if normalized in _ONLINE_PRESENCE_STATES:
        online = True
    elif normalized in _OFFLINE_PRESENCE_STATES:
        online = False
    else:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unsupported softphone presence state.",
        )
    if not assignment.is_active:
        raise HTTPException(
            status_code=http_status.HTTP_403_FORBIDDEN,
            detail="Your Voice Gateway assignment is disabled.",
        )
    gateway = assignment.gateway
    if gateway is None or not gateway.admin_enabled:
        raise HTTPException(
            status_code=http_status.HTTP_403_FORBIDDEN,
            detail="The assigned Voice Gateway is disabled.",
        )
    prior_effective_online = softphone_is_online(assignment, now)
    prior_stored_status = str(assignment.softphone_status or "").upper()
    prior_state = str(assignment.softphone_state or "").upper()
    now = now or get_ist_now()
    changed = False
    if online:
        assignment.softphone_status = SOFTPHONE_STATUS_ONLINE
        assignment.softphone_last_seen_at = now
        assignment.softphone_last_error = None
        if not prior_effective_online:
            assignment.softphone_last_connected_at = now
            changed = True
    else:
        assignment.softphone_status = SOFTPHONE_STATUS_OFFLINE
        assignment.softphone_last_seen_at = now
        assignment.softphone_last_disconnected_at = now
        clean_error = str(error or "").strip()[:255]
        assignment.softphone_last_error = clean_error or (
            "Softphone is disconnected." if normalized == "DISCONNECTED" else None
        )
        if prior_stored_status == SOFTPHONE_STATUS_ONLINE or prior_effective_online:
            changed = True
    if audio_supported is not None:
        if bool(audio_supported) != bool(assignment.softphone_audio_supported):
            changed = True
        assignment.softphone_audio_supported = bool(audio_supported)
    assignment.softphone_state = normalized[:40]
    if prior_state != normalized:
        changed = True
    assignment.updated_at = now
    db.commit()
    db.refresh(assignment)
    if changed:
        publish_gateway_status(
            db,
            gateway,
            "softphone_online" if online else "softphone_offline",
            assignment=assignment,
            channel=assignment.channel,
        )
        if prior_stored_status != (SOFTPHONE_STATUS_ONLINE if online else SOFTPHONE_STATUS_OFFLINE):
            audit_voice(
                db,
                (
                    "VOICE_SOFTPHONE_CONNECTED"
                    if online
                    else "VOICE_SOFTPHONE_DISCONNECTED"
                ),
                f"Browser softphone for employee {employee.id} reported {normalized}.",
                user_id=current_user.id,
                username=current_user.username,
                entity_type="VOICE_GATEWAY_ASSIGNMENT",
                entity_id=str(assignment.id),
            )
    active = find_active_session(db, employee_id=employee.id, now=now, expire=True)
    return {
        "accepted": True,
        "assignment": serialize_assignment(
            assignment, gateway, assignment.channel, now
        ),
        "softphone_online": online,
        "active_session": serialize_session(active, now) if active else None,
        "server_time": now,
        "heartbeat_interval_seconds": _setting_seconds(
            "VOICE_GATEWAY_BROWSER_HEARTBEAT_INTERVAL_SECONDS", 20, 5
        ),
        "offline_seconds": softphone_offline_seconds(),
    }


# ---------------------------------------------------------------------------
# Owner: outbound sessions
# ---------------------------------------------------------------------------
def _raise_ineligible(failure: Tuple[str, str]) -> None:
    code, message = failure
    raise HTTPException(
        status_code=http_status.HTTP_409_CONFLICT,
        detail={"code": code, "message": message},
    )


def create_voice_session(
    db: Session,
    current_user: User,
    employee: Employee,
    *,
    idempotency_key: Optional[str] = None,
    lead_id: Optional[int] = None,
    customer_poc_id: Optional[int] = None,
    customer_phone: Optional[str] = None,
    customer_name: Optional[str] = None,
    notes: Optional[str] = None,
    ip_address: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Tuple[VoiceCallSession, bool]:
    """Create an idempotent outbound gateway call session.

    Returns ``(session, created)``. A retry with the same idempotency key for
    the same employee returns the original session even after it is terminal.
    """
    now = now or get_ist_now()
    key = str(idempotency_key or "").strip()[:120] or f"idem_{uuid.uuid4().hex}"
    existing = (
        db.query(VoiceCallSession)
        .filter(
            VoiceCallSession.employee_id == employee.id,
            VoiceCallSession.idempotency_key == key,
        )
        .first()
    )
    if existing is not None:
        return existing, False

    ctx = resolve_customer_context(
        db,
        current_user,
        lead_id=lead_id,
        customer_poc_id=customer_poc_id,
        customer_phone=customer_phone,
        customer_name=customer_name,
    )
    phone = ctx.get("customer_phone")
    if not phone:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="A valid customer phone number (7-15 digits) is required.",
        )

    assignment = get_latest_assignment_for_employee(db, employee.id)
    failure = evaluate_voice_eligibility(
        db,
        employee=employee,
        assignment=assignment,
        now=now,
        require_softphone=True,
        check_active_session=True,
    )
    if failure is not None or assignment is None:
        _raise_ineligible(
            failure
            or (
                "VOICE_GATEWAY_NOT_ASSIGNED",
                "No Voice Gateway SIM channel is assigned to your account.",
            )
        )
    gateway = assignment.gateway
    channel = assignment.channel
    if gateway is None or channel is None:
        _raise_ineligible(
            ("VOICE_GATEWAY_NOT_FOUND", "The assigned gateway channel is missing.")
        )
    channel_busy = find_active_session(
        db, channel_pk=channel.id, now=now, expire=True
    )
    if channel_busy is not None:
        _raise_ineligible(
            (
                "VOICE_GATEWAY_CHANNEL_BUSY",
                "The assigned gateway SIM channel is already handling another call.",
            )
        )
    try:
        dial_uri = build_sip_dial_uri(
            channel.sip_dial_target,
            domain=_configured_sip_domain(assignment),
            default_domain=settings.VOICE_GATEWAY_SIP_DOMAIN,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail={"code": "VOICE_GATEWAY_SIP_NOT_CONFIGURED", "message": str(exc)},
        )
    clean_notes = str(notes).strip()[:2000] if notes else None
    session_id = f"vgs_{uuid.uuid4().hex}"
    history = [
        {
            "status": SESSION_STATUS_CREATED,
            "label": SESSION_STATUS_LABELS[SESSION_STATUS_CREATED],
            "at": now.isoformat(),
            "event": "session_created",
        }
    ]
    session = VoiceCallSession(
        session_id=session_id,
        idempotency_key=key,
        employee_id=employee.id,
        user_id=current_user.id,
        gateway_pk=gateway.id,
        channel_pk=channel.id,
        assignment_pk=assignment.id,
        gateway_id=gateway.gateway_id,
        channel_id=channel.channel_id,
        gateway_name=(gateway.name or "")[:150] or None,
        channel_label=(channel.label or "")[:120] or None,
        sim_slot=channel.sim_slot,
        sim_phone_number=channel.sim_phone_number,
        sim_iccid=channel.sim_iccid,
        sim_carrier=channel.sim_carrier,
        sip_username=assignment.sip_username,
        sip_dial_target=dial_uri[:200],
        direction="OUTBOUND",
        calling_method=CALLING_METHOD_VOICE_GATEWAY,
        call_origin=CALL_ORIGIN_OUTBOUND,
        lead_id=ctx.get("lead_id"),
        customer_poc_id=ctx.get("customer_poc_id"),
        lead_name=(ctx.get("lead_name") or None),
        customer_name=(ctx.get("customer_name") or "Customer")[:180],
        customer_phone=phone,
        employee_name=(employee.name or "")[:150] or None,
        notes=clean_notes,
        status=SESSION_STATUS_CREATED,
        status_history_json=safe_json_dumps(history),
        active_employee_key=f"emp:{employee.id}",
        active_channel_key=f"ch:{channel.id}",
        browser_state="SESSION_CREATED",
        browser_events_json="[]",
        browser_audio_evidence_json="{}",
        last_event_at=now,
        expires_at=now + timedelta(seconds=session_start_timeout_seconds()),
        created_at=now,
        updated_at=now,
    )
    tenant_id = assignment.tenant_id or channel.tenant_id or gateway.tenant_id
    if tenant_id:
        session.tenant_id = tenant_id
    db.add(session)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = (
            db.query(VoiceCallSession)
            .filter(
                VoiceCallSession.employee_id == employee.id,
                VoiceCallSession.idempotency_key == key,
            )
            .first()
        )
        if existing is not None:
            return existing, False
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail={
                "code": "VOICE_GATEWAY_BUSY",
                "message": "Another gateway call is already active. End it before placing a new call.",
            },
        )
    db.refresh(session)
    publish_voice_call(session, "created")
    audit_voice(
        db,
        "VOICE_GATEWAY_CALL_CREATED",
        f"Created outbound gateway call session {session.session_id} through channel {channel.channel_id} (SIM {channel.sim_phone_number}) to {phone}.",
        user_id=current_user.id,
        username=current_user.username,
        entity_type="VOICE_CALL_SESSION",
        entity_id=session.session_id,
        ip_address=ip_address,
    )
    return session, True


def cancel_voice_session(
    db: Session,
    current_user: User,
    employee: Employee,
    session: VoiceCallSession,
    *,
    reason: Optional[str] = None,
    now: Optional[datetime] = None,
) -> VoiceCallSession:
    now = now or get_ist_now()
    if is_terminal_session(session):
        return session
    if (
        session.gateway_confirmed_at is not None
        or str(session.status or "").upper()
        in (SESSION_STATUS_RINGING, SESSION_STATUS_CONNECTED)
    ):
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail={
                "code": "VOICE_GATEWAY_CALL_CONFIRMED",
                "message": "The gateway already confirmed this call. End it from the SIP softphone or gateway.",
            },
        )
    clean_reason = str(reason or "").strip()[:200]
    _set_session_status(
        session,
        SESSION_STATUS_CANCELLED,
        now=now,
        event="session_cancelled",
    )
    session.outcome = "CANCELLED"
    session.failure_code = "CANCELLED_BY_USER"
    session.failure_message = (
        "Cancelled before the gateway confirmed the call. No call was logged."
        + (f" Reason: {clean_reason}" if clean_reason else "")
    )
    session.ended_at = now
    session.expires_at = now
    db.commit()
    db.refresh(session)
    publish_voice_call(session, "cancelled")
    audit_voice(
        db,
        "VOICE_GATEWAY_CALL_CANCELLED",
        f"Cancelled unconfirmed gateway session {session.session_id} before the gateway reported the call.",
        user_id=current_user.id,
        username=current_user.username,
        entity_type="VOICE_CALL_SESSION",
        entity_id=session.session_id,
    )
    return session


def list_owned_sessions(
    db: Session,
    current_user: User,
    employee: Employee,
    *,
    limit: int = 20,
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    now = now or get_ist_now()
    capped = max(1, min(int(limit or 20), 100))
    rows = (
        db.query(VoiceCallSession)
        .filter(VoiceCallSession.employee_id == employee.id)
        .order_by(VoiceCallSession.id.desc())
        .limit(capped)
        .all()
    )
    return [serialize_session(row, now) for row in rows]


# ---------------------------------------------------------------------------
# Owner: browser SIP/WebRTC/audio observations (never authoritative)
# ---------------------------------------------------------------------------
_BROWSER_FAILURE_EVENTS = {
    "sip.invite_failed",
    "sip.failed",
    "webrtc.failed",
    "call.failed",
    "invite_failed",
}
_BROWSER_EVENT_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,60}$")


def record_browser_event(
    db: Session,
    current_user: User,
    employee: Employee,
    session: VoiceCallSession,
    *,
    event: str,
    peer_connection_state: Optional[str] = None,
    ice_connection_state: Optional[str] = None,
    audio_status: Optional[str] = None,
    muted: Optional[bool] = None,
    sip_call_id: Optional[str] = None,
    error: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
    now: Optional[datetime] = None,
) -> VoiceCallSession:
    now = now or get_ist_now()
    normalized_event = str(event or "").strip().lower()
    if not _BROWSER_EVENT_RE.match(normalized_event):
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unsupported browser event name.",
        )
    clean_details = details if isinstance(details, dict) else {}
    details_json = safe_json_dumps(clean_details) or "{}"
    if len(details_json) > 4000:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Browser event details are too large.",
        )
    clean_peer = (
        str(peer_connection_state).strip().lower()[:40]
        if peer_connection_state
        else None
    )
    clean_ice = (
        str(ice_connection_state).strip().lower()[:40]
        if ice_connection_state
        else None
    )
    clean_audio = (
        str(audio_status).strip().upper()[:30] if audio_status else None
    )
    clean_error = str(error).strip()[:500] if error else None
    clean_sip_call_id = str(sip_call_id).strip()[:200] if sip_call_id else None

    if clean_sip_call_id:
        if session.sip_call_id and session.sip_call_id != clean_sip_call_id:
            raise HTTPException(
                status_code=http_status.HTTP_409_CONFLICT,
                detail="SIP Call-ID does not match this gateway call session.",
            )
        session.sip_call_id = session.sip_call_id or clean_sip_call_id

    events = safe_json_loads(session.browser_events_json, [])
    if not isinstance(events, list):
        events = []
    entry: Dict[str, Any] = {"event": normalized_event, "at": now.isoformat()}
    if clean_peer:
        entry["peer_connection_state"] = clean_peer
    if clean_ice:
        entry["ice_connection_state"] = clean_ice
    if clean_audio:
        entry["audio_status"] = clean_audio
    if muted is not None:
        entry["muted"] = bool(muted)
    if clean_error:
        entry["error"] = clean_error
    if clean_details:
        entry["details"] = clean_details
    events.append(entry)
    session.browser_events_json = safe_json_dumps(events[-50:])
    session.browser_state = normalized_event
    session.browser_last_event_at = now
    session.last_event_at = now
    session.updated_at = now
    if clean_peer is not None:
        session.browser_peer_connection_state = clean_peer
    if clean_ice is not None:
        session.browser_ice_connection_state = clean_ice
    if clean_audio is not None:
        session.browser_audio_status = clean_audio
    if muted is not None:
        session.browser_muted = bool(muted)
    evidence = {
        "event": normalized_event,
        "at": now.isoformat(),
        "peer_connection_state": session.browser_peer_connection_state,
        "ice_connection_state": session.browser_ice_connection_state,
        "audio_status": session.browser_audio_status,
        "muted": session.browser_muted,
        "error": clean_error,
        "details": clean_details,
        "authoritative": False,
    }
    session.browser_audio_evidence_json = safe_json_dumps(evidence)

    auto_cancelled = False
    if (
        normalized_event in _BROWSER_FAILURE_EVENTS
        and str(session.status or "").upper() == SESSION_STATUS_CREATED
        and session.gateway_confirmed_at is None
    ):
        # The browser never reached a gateway-confirmed call. Mark the slot
        # cancelled/failed without creating any misleading call log.
        _set_session_status(
            session,
            SESSION_STATUS_CANCELLED,
            now=now,
            event=normalized_event,
        )
        session.outcome = "CANCELLED"
        session.failure_code = "BROWSER_INVITE_FAILED"
        session.failure_message = (
            clean_error
            or "The browser could not place the SIP call before the gateway confirmed it. No call was logged."
        )[:1000]
        session.ended_at = now
        session.expires_at = now
        auto_cancelled = True

    db.commit()
    db.refresh(session)
    publish_voice_call(
        session, "browser_cancelled" if auto_cancelled else normalized_event
    )
    if auto_cancelled:
        audit_voice(
            db,
            "VOICE_GATEWAY_BROWSER_CALL_FAILED",
            f"Browser SIP invite failed before gateway confirmation for session {session.session_id}; session cancelled with no call log.",
            user_id=current_user.id,
            username=current_user.username,
            entity_type="VOICE_CALL_SESSION",
            entity_id=session.session_id,
        )
    return session


# ---------------------------------------------------------------------------
# Call-log finalization (gateway-confirmed terminal calls only)
# ---------------------------------------------------------------------------
def finalize_session_call_log(
    db: Session, session: VoiceCallSession, *, now: Optional[datetime] = None
) -> Optional[int]:
    if session.call_log_id:
        return int(session.call_log_id)
    if not is_terminal_session(session):
        return None
    now = now or get_ist_now()
    outcome = str(session.outcome or "FAILED").strip().upper()
    call_status = _FINAL_CALL_STATUS_BY_OUTCOME.get(outcome, "FAILED")
    direction = str(session.direction or "").strip().upper()
    if direction not in ("INBOUND", "OUTBOUND"):
        logger.error(
            "Cannot finalize gateway session %s without a direction.",
            session.session_id,
        )
        return None
    duration = max(0, int(session.duration_seconds or 0))
    started_at = session.started_at or session.ringing_at or session.created_at
    ended_at = session.ended_at or now
    try:
        from integrations.ivr.service import IVRService

        call_log = IVRService.log_manual_call(
            db=db,
            lead_id=session.lead_id,
            customer_poc_id=session.customer_poc_id,
            current_employee_id=session.employee_id,
            customer_phone=session.customer_phone,
            employee_phone=session.sim_phone_number,
            call_status=call_status,
            duration_seconds=duration,
            notes=session.notes,
            client_call_id=session.session_id,
            call_direction=direction,
            started_at=started_at,
            answered_at=session.answered_at,
            ended_at=ended_at,
            sim_account_id=(session.channel_id or session.gateway_id or "VOICE_GATEWAY")[:100],
            sim_label=(
                session.channel_label
                or session.gateway_name
                or "Voice Gateway SIM"
            )[:100],
            sim_slot=session.sim_slot,
            sim_phone_number=session.sim_phone_number,
            call_source="VOICE_GATEWAY",
            call_origin=(session.call_origin or CALL_ORIGIN_OUTBOUND)[:50],
            tenant_id=session.tenant_id,
        )
        session.call_log_id = call_log.id
        session.log_finalized_at = now
        session.updated_at = now
        db.commit()
        db.refresh(session)
        return int(call_log.id)
    except Exception as exc:
        logger.exception(
            "Failed to finalize call log for gateway session %s: %s",
            session.session_id,
            exc,
        )
        try:
            db.rollback()
        except Exception:
            pass
        return None


def _finalize_if_needed(
    db: Session, session: VoiceCallSession, now: datetime
) -> None:
    if is_terminal_session(session) and not session.call_log_id:
        finalize_session_call_log(db, session, now=now)


# ---------------------------------------------------------------------------
# Signed gateway webhooks
# ---------------------------------------------------------------------------
def _pget(body: Any, key: str, default: Any = None) -> Any:
    if isinstance(body, dict):
        return body.get(key, default)
    return getattr(body, key, default)


def _clean_short(value: Any, limit: int) -> Optional[str]:
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned[:limit] if cleaned else None


def _classify_webhook_event(event_raw: str) -> str:
    ev = str(event_raw or "").strip().lower()
    compact = re.sub(r"[^a-z0-9]", "", ev)
    if "inbound" in compact or "incoming" in compact:
        return "inbound_ringing"
    if "ring" in compact:
        return "ringing"
    if "answer" in compact or "connect" in compact:
        return "connected"
    if "cancel" in compact or "reject" in compact or "busy" in compact or "noanswer" in compact:
        return "ended"
    if "end" in compact or "hangup" in compact or "complete" in compact:
        return "ended"
    if "fail" in compact or "error" in compact:
        return "failed"
    raise HTTPException(
        status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail="Unsupported gateway webhook event.",
    )


def _outcome_hint(event_raw: str, body: Any) -> Optional[str]:
    haystack = re.sub(r"[^a-z0-9]", "", f"{event_raw} {_pget(body, 'cause') or ''}".lower())
    raw_outcome = str(_pget(body, "outcome") or "").strip().upper().replace(" ", "_")
    if raw_outcome in SESSION_OUTCOMES:
        return raw_outcome
    if "noanswer" in haystack:
        return "NO_ANSWER"
    if "missed" in haystack:
        return "MISSED"
    if "busy" in haystack:
        return "BUSY"
    if "reject" in haystack:
        return "REJECTED"
    if "cancel" in haystack:
        return "CANCELLED"
    if "complete" in haystack:
        return "COMPLETED"
    if "fail" in haystack or "error" in haystack:
        return "FAILED"
    return None


def _gateway_events(session: VoiceCallSession) -> List[Dict[str, Any]]:
    events = safe_json_loads(session.gateway_events_json, [])
    return events if isinstance(events, list) else []


def _event_id_seen(session: VoiceCallSession, event_id: Optional[str]) -> bool:
    if not event_id:
        return False
    return any(
        isinstance(item, dict) and str(item.get("event_id") or "") == event_id
        for item in _gateway_events(session)
    )


def _remember_gateway_event(
    session: VoiceCallSession, event_id: Optional[str], event_raw: str, now: datetime
) -> None:
    events = _gateway_events(session)
    events.append(
        {
            "event_id": event_id,
            "event": event_raw[:80],
            "at": now.isoformat(),
        }
    )
    session.gateway_events_json = safe_json_dumps(events[-100:])
    session.gateway_last_event_at = now
    if event_id:
        session.gateway_last_event_id = event_id[:140]


def _create_inbound_session_from_webhook(
    db: Session,
    gateway: VoiceGateway,
    body: Any,
    *,
    channel_id: Optional[str],
    event_raw: str,
    event_id: Optional[str],
    sip_call_id: Optional[str],
    gateway_call_id: Optional[str],
    now: datetime,
) -> Dict[str, Any]:
    if not channel_id:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="channel_id is required for inbound call events.",
        )
    channel = (
        db.query(VoiceGatewayChannel)
        .filter(
            VoiceGatewayChannel.channel_id == channel_id,
            VoiceGatewayChannel.gateway_pk == gateway.id,
        )
        .first()
    )
    if channel is None:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="channel_id does not belong to this gateway.",
        )
    if not channel.is_active:
        return {
            "accepted": False,
            "duplicate": False,
            "detail": "The gateway channel is disabled.",
            "session": {},
        }
    reported_phone = _pget(body, "sim_phone_number")
    if reported_phone and not _sim_phone_matches(
        channel.sim_phone_number, reported_phone
    ):
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Reported SIM phone number does not match the configured channel SIM.",
        )
    reported_iccid = _clean_short(_pget(body, "sim_iccid"), 40)
    if (
        reported_iccid
        and channel.sim_iccid
        and reported_iccid.upper() != str(channel.sim_iccid).upper()
    ):
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Reported SIM ICCID does not match the configured channel SIM.",
        )
    assignment = (
        db.query(EmployeeVoiceAssignment)
        .filter(
            EmployeeVoiceAssignment.channel_pk == channel.id,
            EmployeeVoiceAssignment.gateway_pk == gateway.id,
            EmployeeVoiceAssignment.is_active == True,  # noqa: E712
        )
        .first()
    )
    if assignment is None:
        return {
            "accepted": False,
            "duplicate": False,
            "detail": "No employee is assigned to this gateway channel.",
            "session": {},
        }

    # Duplicate delivery of the same inbound call id.
    if gateway_call_id:
        existing = (
            db.query(VoiceCallSession)
            .filter(
                VoiceCallSession.gateway_pk == gateway.id,
                VoiceCallSession.gateway_call_id == gateway_call_id,
            )
            .first()
        )
        if existing is not None:
            return {
                "accepted": True,
                "duplicate": True,
                "detail": "Duplicate inbound call event.",
                "session": serialize_session(existing, now),
            }
    if sip_call_id:
        existing = (
            db.query(VoiceCallSession)
            .filter(
                VoiceCallSession.gateway_pk == gateway.id,
                VoiceCallSession.sip_call_id == sip_call_id,
            )
            .first()
        )
        if existing is not None:
            return {
                "accepted": True,
                "duplicate": True,
                "detail": "Duplicate inbound call event.",
                "session": serialize_session(existing, now),
            }

    busy = find_active_session(
        db, employee_id=assignment.employee_id, now=now, expire=True
    ) or find_active_session(db, channel_pk=channel.id, now=now, expire=True)
    if busy is not None:
        return {
            "accepted": False,
            "duplicate": False,
            "detail": "The assigned employee or channel is already handling another call.",
            "session": {},
        }

    raw_phone = (
        _pget(body, "from_number")
        or _pget(body, "customer_phone")
        or _pget(body, "to_number")
    )
    phone = validate_customer_phone(raw_phone)
    if not phone:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="A valid customer phone number is required for inbound calls.",
        )
    lead = None
    try:
        from utils.phone import find_existing_lead_by_phone

        lead = find_existing_lead_by_phone(db, phone)
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        lead = None
    employee = assignment.employee or (
        db.query(Employee).filter(Employee.id == assignment.employee_id).first()
    )
    user_id = assignment.user_id or (employee.user_id if employee is not None else None)
    if user_id is None:
        return {
            "accepted": False,
            "duplicate": False,
            "detail": "The assigned employee has no CRM user login to notify.",
            "session": {},
        }
    history = [
        {
            "status": SESSION_STATUS_RINGING,
            "label": SESSION_STATUS_LABELS[SESSION_STATUS_RINGING],
            "at": now.isoformat(),
            "event": event_raw[:80],
        }
    ]
    idem = f"inbound:{gateway_call_id or sip_call_id or uuid.uuid4().hex}"[:140]
    session = VoiceCallSession(
        session_id=f"vgs_{uuid.uuid4().hex}",
        idempotency_key=idem,
        employee_id=employee.id if employee is not None else assignment.employee_id,
        user_id=int(user_id),
        gateway_pk=gateway.id,
        channel_pk=channel.id,
        assignment_pk=assignment.id,
        gateway_id=gateway.gateway_id,
        channel_id=channel.channel_id,
        gateway_name=(gateway.name or "")[:150] or None,
        channel_label=(channel.label or "")[:120] or None,
        sim_slot=channel.sim_slot,
        sim_phone_number=channel.sim_phone_number,
        sim_iccid=channel.sim_iccid,
        sim_carrier=channel.sim_carrier,
        sip_username=assignment.sip_username,
        sip_dial_target=channel.sip_dial_target,
        direction="INBOUND",
        calling_method=CALLING_METHOD_VOICE_GATEWAY,
        call_origin=CALL_ORIGIN_INBOUND,
        lead_id=lead.id if lead is not None else None,
        customer_poc_id=None,
        lead_name=lead.name if lead is not None else None,
        customer_name=(
            (lead.name if lead is not None else None)
            or (_clean_short(_pget(body, "customer_name"), 180))
            or phone
        )[:180],
        customer_phone=phone,
        employee_name=(employee.name if employee is not None else "")[:150] or None,
        notes=_clean_short(_pget(body, "notes"), 2000),
        status=SESSION_STATUS_RINGING,
        status_history_json=safe_json_dumps(history),
        active_employee_key=f"emp:{employee.id if employee is not None else assignment.employee_id}",
        active_channel_key=f"ch:{channel.id}",
        sip_call_id=sip_call_id,
        gateway_call_id=gateway_call_id,
        gateway_confirmed_at=now,
        gateway_last_event_at=now,
        gateway_last_event_id=event_id,
        gateway_evidence=GATEWAY_EVIDENCE_WEBHOOK,
        gateway_events_json=safe_json_dumps(
            [{"event_id": event_id, "event": event_raw[:80], "at": now.isoformat()}]
        ),
        started_at=now,
        ringing_at=now,
        browser_state="INBOUND_RINGING",
        browser_events_json="[]",
        browser_audio_evidence_json="{}",
        last_event_at=now,
        created_at=now,
        updated_at=now,
    )
    tenant_id = gateway.tenant_id or channel.tenant_id or assignment.tenant_id
    if tenant_id:
        session.tenant_id = tenant_id
    db.add(session)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = None
        if gateway_call_id:
            existing = (
                db.query(VoiceCallSession)
                .filter(
                    VoiceCallSession.gateway_pk == gateway.id,
                    VoiceCallSession.gateway_call_id == gateway_call_id,
                )
                .first()
            )
        if existing is not None:
            return {
                "accepted": True,
                "duplicate": True,
                "detail": "Duplicate inbound call event.",
                "session": serialize_session(existing, now),
            }
        return {
            "accepted": False,
            "duplicate": False,
            "detail": "The assigned employee or channel is already handling another call.",
            "session": {},
        }
    db.refresh(session)
    channel.last_seen_at = now
    channel.updated_at = now
    try:
        db.commit()
    except Exception:
        db.rollback()
    publish_voice_call(session, "inbound_ringing")
    audit_voice(
        db,
        "VOICE_GATEWAY_INBOUND_RINGING",
        f"Inbound gateway call {session.session_id} on channel {channel.channel_id} (SIM {channel.sim_phone_number}) from {phone}; routed to employee {session.employee_id}.",
        username="gateway",
        entity_type="VOICE_CALL_SESSION",
        entity_id=session.session_id,
    )
    return {
        "accepted": True,
        "duplicate": False,
        "detail": None,
        "session": serialize_session(session, now),
    }


def process_gateway_webhook(
    db: Session,
    gateway: VoiceGateway,
    body: Any,
    *,
    ip_address: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    now = now or get_ist_now()
    if not gateway.admin_enabled:
        raise HTTPException(
            status_code=http_status.HTTP_403_FORBIDDEN,
            detail="This Voice Gateway is disabled by an administrator.",
        )
    event_raw = str(_pget(body, "event") or "").strip().lower()[:80]
    if not event_raw:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Webhook event name is required.",
        )
    kind = _classify_webhook_event(event_raw)
    event_id = _clean_short(_pget(body, "event_id"), 140)
    channel_id = _clean_short(_pget(body, "channel_id"), 80)
    crm_session_id = _clean_short(_pget(body, "crm_session_id"), 100)
    sip_call_id = _clean_short(_pget(body, "sip_call_id"), 200)
    gateway_call_id = _clean_short(_pget(body, "gateway_call_id"), 180)
    payload_direction = str(_pget(body, "direction") or "").strip().upper() or None
    if payload_direction and payload_direction not in ("INBOUND", "OUTBOUND"):
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="direction must be INBOUND or OUTBOUND.",
        )
    direction_hint = (
        "INBOUND"
        if ("inbound" in event_raw or "incoming" in event_raw)
        else None
    )

    session: Optional[VoiceCallSession] = None
    if crm_session_id:
        session = (
            db.query(VoiceCallSession)
            .filter(VoiceCallSession.session_id == crm_session_id)
            .first()
        )
        if session is None:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail="Voice gateway call session not found.",
            )
    elif gateway_call_id or sip_call_id:
        query = db.query(VoiceCallSession).filter(
            VoiceCallSession.gateway_pk == gateway.id
        )
        if gateway_call_id:
            query = query.filter(
                VoiceCallSession.gateway_call_id == gateway_call_id
            )
        else:
            query = query.filter(VoiceCallSession.sip_call_id == sip_call_id)
        session = query.first()

    if session is None:
        if kind == "inbound_ringing":
            result = _create_inbound_session_from_webhook(
                db,
                gateway,
                body,
                channel_id=channel_id,
                event_raw=event_raw,
                event_id=event_id,
                sip_call_id=sip_call_id,
                gateway_call_id=gateway_call_id,
                now=now,
            )
            return result
        if crm_session_id:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail="Voice gateway call session not found.",
            )
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="crm_session_id is required for outbound gateway call events.",
        )

    if int(session.gateway_pk or 0) != int(gateway.id):
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail="This call session belongs to another gateway.",
        )
    if channel_id and session.channel_id and session.channel_id != channel_id:
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail="channel_id does not match the channel configured for this session.",
        )
    reported_phone = _pget(body, "sim_phone_number")
    if reported_phone and session.sim_phone_number and not _sim_phone_matches(
        session.sim_phone_number, reported_phone
    ):
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Reported SIM phone number does not match the channel SIM for this session.",
        )
    reported_iccid = _clean_short(_pget(body, "sim_iccid"), 40)
    if (
        reported_iccid
        and session.sim_iccid
        and reported_iccid.upper() != str(session.sim_iccid).upper()
    ):
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Reported SIM ICCID does not match the channel SIM for this session.",
        )
    if sip_call_id and session.sip_call_id and session.sip_call_id != sip_call_id:
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail="sip_call_id does not match this call session.",
        )
    if (
        gateway_call_id
        and session.gateway_call_id
        and session.gateway_call_id != gateway_call_id
    ):
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail="gateway_call_id does not match this call session.",
        )
    effective_direction = payload_direction or direction_hint
    if (
        effective_direction
        and str(session.direction or "").upper() != effective_direction
    ):
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Webhook direction does not match this call session.",
        )
    if sip_call_id and not session.sip_call_id:
        session.sip_call_id = sip_call_id
    if gateway_call_id and not session.gateway_call_id:
        session.gateway_call_id = gateway_call_id

    if _event_id_seen(session, event_id):
        _finalize_if_needed(db, session, now)
        return {
            "accepted": True,
            "duplicate": True,
            "detail": "Duplicate webhook event.",
            "session": serialize_session(session, now),
        }

    prior_status = str(session.status or "").upper()
    if prior_status in SESSION_TERMINAL_STATUSES:
        _finalize_if_needed(db, session, now)
        return {
            "accepted": True,
            "duplicate": True,
            "detail": "Session is already terminal.",
            "session": serialize_session(session, now),
        }

    if kind == "inbound_ringing":
        if prior_status == SESSION_STATUS_CREATED and str(
            session.direction or ""
        ).upper() == "INBOUND":
            kind = "ringing"
        else:
            _remember_gateway_event(session, event_id, event_raw, now)
            db.commit()
            db.refresh(session)
            return {
                "accepted": True,
                "duplicate": True,
                "detail": "Inbound ringing already received for this session.",
                "session": serialize_session(session, now),
            }

    transitioned = False
    duplicate = False
    if kind == "ringing":
        if prior_status == SESSION_STATUS_CREATED:
            session.status = SESSION_STATUS_RINGING
            session.ringing_at = session.ringing_at or now
            session.started_at = session.started_at or now
            session.gateway_confirmed_at = session.gateway_confirmed_at or now
            session.gateway_evidence = GATEWAY_EVIDENCE_WEBHOOK
            session.outcome = None
            session.failure_code = None
            session.failure_message = None
            _remember_gateway_event(session, event_id, event_raw, now)
            _set_session_status(
                session, SESSION_STATUS_RINGING, now=now, event=event_raw
            )
            transitioned = True
        else:
            duplicate = True
    elif kind == "connected":
        if prior_status in (SESSION_STATUS_CREATED, SESSION_STATUS_RINGING):
            session.status = SESSION_STATUS_CONNECTED
            session.answered_at = session.answered_at or now
            session.gateway_confirmed_at = session.gateway_confirmed_at or now
            session.gateway_evidence = GATEWAY_EVIDENCE_WEBHOOK
            session.started_at = session.started_at or session.ringing_at or now
            session.outcome = None
            session.failure_code = None
            session.failure_message = None
            _remember_gateway_event(session, event_id, event_raw, now)
            _set_session_status(
                session, SESSION_STATUS_CONNECTED, now=now, event=event_raw
            )
            transitioned = True
        else:
            duplicate = True
    elif kind in ("ended", "failed"):
        duration_raw = _pget(body, "duration_seconds")
        parsed_duration: Optional[int] = None
        if duration_raw is not None:
            try:
                parsed_duration = max(0, int(duration_raw))
            except (TypeError, ValueError):
                parsed_duration = None
        raw_outcome = str(_pget(body, "outcome") or "").strip().upper().replace(
            " ", "_"
        )
        outcome = raw_outcome if raw_outcome in SESSION_OUTCOMES else None
        hint = _outcome_hint(event_raw, body)
        if kind == "failed":
            outcome = (
                outcome
                if outcome in ("FAILED", "CANCELLED", "REJECTED", "BUSY", "NO_ANSWER", "MISSED")
                else (hint if hint in ("CANCELLED", "REJECTED", "BUSY", "NO_ANSWER", "MISSED") else "FAILED")
            )
            if outcome == "COMPLETED":
                outcome = "FAILED"
            new_status = SESSION_STATUS_FAILED
        else:
            outcome = outcome or hint or (
                "COMPLETED"
                if prior_status == SESSION_STATUS_CONNECTED
                else ("NO_ANSWER" if prior_status == SESSION_STATUS_RINGING else "CANCELLED")
            )
            new_status = (
                SESSION_STATUS_ENDED
                if outcome == "COMPLETED"
                else SESSION_STATUS_FAILED
            )
        duration = 0
        if parsed_duration is not None:
            duration = parsed_duration
        elif (
            prior_status == SESSION_STATUS_CONNECTED and session.answered_at
        ) or (
            outcome == "COMPLETED" and session.answered_at
        ):
            try:
                duration = max(0, int((now - session.answered_at).total_seconds()))
            except Exception:
                duration = 0
        elif outcome == "COMPLETED" and parsed_duration is None:
            duration = 0
        session.duration_seconds = duration
        session.outcome = outcome
        session.failure_code = None
        session.failure_message = None
        session.ended_at = now
        session.expires_at = now
        session.gateway_confirmed_at = session.gateway_confirmed_at or now
        session.gateway_evidence = GATEWAY_EVIDENCE_WEBHOOK
        if outcome == "COMPLETED":
            if session.answered_at is None:
                session.answered_at = now - timedelta(seconds=duration)
            if session.started_at is None:
                session.started_at = session.ringing_at or session.answered_at
        else:
            failure_code_in = _clean_short(_pget(body, "failure_code"), 60)
            cause = _clean_short(_pget(body, "cause"), 80)
            failure_msg_in = _clean_short(_pget(body, "failure_message"), 1000)
            session.failure_code = (
                failure_code_in
                or cause
                or event_raw.replace(".", "_").upper()[:60]
            )
            session.failure_message = (
                failure_msg_in
                or (
                    f"Call ended with outcome {outcome}."
                    if kind == "ended"
                    else "The gateway reported that the call failed."
                )
            )
        _remember_gateway_event(session, event_id, event_raw, now)
        _set_session_status(
            session, new_status, now=now, event=event_raw
        )
        transitioned = True

    if duplicate:
        _remember_gateway_event(session, event_id, event_raw, now)
        db.commit()
        db.refresh(session)
        _finalize_if_needed(db, session, now)
        return {
            "accepted": True,
            "duplicate": True,
            "detail": "Event does not advance the session state.",
            "session": serialize_session(session, now),
        }

    if not transitioned:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unsupported gateway webhook event.",
        )

    db.commit()
    db.refresh(session)
    if kind in ("ended", "failed"):
        finalize_session_call_log(db, session, now=now)
    publish_voice_call(session, event_raw or kind)
    action = {
        "ringing": "VOICE_GATEWAY_CALL_RINGING",
        "connected": "VOICE_GATEWAY_CALL_CONNECTED",
        "ended": "VOICE_GATEWAY_CALL_ENDED",
        "failed": "VOICE_GATEWAY_CALL_FAILED",
    }.get(kind, "VOICE_GATEWAY_CALL_UPDATED")
    audit_voice(
        db,
        action,
        (
            f"Gateway webhook '{event_raw}' moved session {session.session_id} to "
            f"{session.status} (outcome={session.outcome}, duration={session.duration_seconds}s)."
        ),
        username="gateway",
        entity_type="VOICE_CALL_SESSION",
        entity_id=session.session_id,
        ip_address=ip_address,
    )
    return {
        "accepted": True,
        "duplicate": False,
        "detail": None,
        "session": serialize_session(session, now),
    }


# ---------------------------------------------------------------------------
# Stale state sweeps + background scheduler
# ---------------------------------------------------------------------------
def _close_due_session(
    db: Session,
    session: VoiceCallSession,
    *,
    new_status: str,
    outcome: str,
    failure_code: str,
    failure_message: str,
    duration_seconds: int,
    event: str,
    now: datetime,
    finalize: bool,
) -> None:
    session.status = new_status
    session.outcome = outcome
    session.failure_code = failure_code
    session.failure_message = failure_message
    session.duration_seconds = max(0, int(duration_seconds or 0))
    session.ended_at = now
    session.expires_at = now
    if session.gateway_confirmed_at is None:
        session.gateway_evidence = GATEWAY_EVIDENCE_TIMEOUT
    _set_session_status(session, new_status, now=now, event=event)
    db.commit()
    db.refresh(session)
    if finalize and session.gateway_confirmed_at is not None:
        finalize_session_call_log(db, session, now=now)
    publish_voice_call(session, event)
    audit_voice(
        db,
        "VOICE_GATEWAY_SESSION_TIMEOUT",
        f"Session {session.session_id} closed ({failure_code}): {failure_message}",
        user_id=session.user_id,
        username="system",
        entity_type="VOICE_CALL_SESSION",
        entity_id=session.session_id,
    )


def expire_session_if_due(
    db: Session,
    session: VoiceCallSession,
    *,
    now: Optional[datetime] = None,
) -> bool:
    """Close a stale session if its timeout elapsed. Returns True if closed."""
    if session is None:
        return False
    now = now or get_ist_now()
    status = str(session.status or "").upper()
    if status in SESSION_TERMINAL_STATUSES:
        return True
    if status == SESSION_STATUS_CREATED:
        if session.gateway_confirmed_at is not None:
            return False
        ref = session.created_at or session.updated_at
        if ref is not None and (
            now - ref
        ).total_seconds() > session_start_timeout_seconds():
            _close_due_session(
                db,
                session,
                new_status=SESSION_STATUS_CANCELLED,
                outcome="CANCELLED",
                failure_code="SESSION_START_TIMEOUT",
                failure_message=(
                    "The call was not confirmed by the gateway in time. "
                    "No call was logged."
                ),
                duration_seconds=0,
                event="session_start_timeout",
                now=now,
                finalize=False,
            )
            return True
        return False
    if status == SESSION_STATUS_RINGING:
        ref = session.ringing_at or session.created_at or session.updated_at
        if ref is not None and (
            now - ref
        ).total_seconds() > ringing_timeout_seconds():
            _close_due_session(
                db,
                session,
                new_status=SESSION_STATUS_FAILED,
                outcome="NO_ANSWER",
                failure_code="RINGING_TIMEOUT",
                failure_message=(
                    "No answer before the ringing timeout; the session was "
                    "closed because no terminal gateway event arrived."
                ),
                duration_seconds=0,
                event="ringing_timeout",
                now=now,
                finalize=True,
            )
            return True
        return False
    if status == SESSION_STATUS_CONNECTED:
        ref = session.last_event_at or session.updated_at or session.answered_at
        if ref is not None and (
            now - ref
        ).total_seconds() > session_stale_seconds():
            _close_due_session(
                db,
                session,
                new_status=SESSION_STATUS_FAILED,
                outcome="FAILED",
                failure_code="GATEWAY_EVENT_TIMEOUT",
                failure_message=(
                    "The gateway did not report the end of the call; the "
                    "session was closed after the stale timeout."
                ),
                duration_seconds=session.duration_seconds or 0,
                event="session_stale_timeout",
                now=now,
                finalize=True,
            )
            return True
        return False
    return False


def expire_due_sessions(
    db: Session, *, now: Optional[datetime] = None
) -> List[VoiceCallSession]:
    now = now or get_ist_now()
    rows = (
        db.query(VoiceCallSession)
        .filter(VoiceCallSession.status.in_(list(SESSION_ACTIVE_STATUSES)))
        .order_by(VoiceCallSession.id.asc())
        .all()
    )
    expired: List[VoiceCallSession] = []
    for row in rows:
        if expire_session_if_due(db, row, now=now):
            expired.append(row)
    return expired


def expire_stale_gateways_and_channels(
    db: Session, *, now: Optional[datetime] = None
) -> Tuple[int, int]:
    now = now or get_ist_now()
    offline_seconds = gateway_offline_seconds()
    cutoff = now - timedelta(seconds=offline_seconds)
    gateways = (
        db.query(VoiceGateway)
        .filter(
            VoiceGateway.status == GATEWAY_STATUS_ONLINE,
            or_(
                VoiceGateway.last_heartbeat_at.is_(None),
                VoiceGateway.last_heartbeat_at <= cutoff,
            ),
        )
        .order_by(VoiceGateway.id.asc())
        .all()
    )
    offline_gateways: List[VoiceGateway] = []
    for gateway in gateways:
        gateway.status = GATEWAY_STATUS_OFFLINE
        gateway.last_status_reason = "HEARTBEAT_TIMEOUT"
        gateway.last_disconnected_at = now
        gateway.updated_at = now
        channels = (
            db.query(VoiceGatewayChannel)
            .filter(VoiceGatewayChannel.gateway_pk == gateway.id)
            .all()
        )
        for channel in channels:
            if channel.status == CHANNEL_STATUS_ONLINE:
                channel.status = CHANNEL_STATUS_OFFLINE
                channel.last_status_reason = "GATEWAY_OFFLINE"
                channel.updated_at = now
        offline_gateways.append(gateway)

    # Also normalize any channel still marked ONLINE whose gateway or channel
    # heartbeat proof is stale/disabled.
    channel_offline_gateway_ids = set()
    online_channels = (
        db.query(VoiceGatewayChannel)
        .filter(VoiceGatewayChannel.status == CHANNEL_STATUS_ONLINE)
        .order_by(VoiceGatewayChannel.id.asc())
        .all()
    )
    offline_channel_count = 0
    for channel in online_channels:
        gateway = channel.gateway
        reason = None
        if gateway is None or not gateway.admin_enabled:
            reason = "GATEWAY_DISABLED"
            channel.status = CHANNEL_STATUS_DISABLED
        elif gateway.status != GATEWAY_STATUS_ONLINE or not gateway_is_online(
            gateway, now
        ):
            reason = "GATEWAY_OFFLINE"
            channel.status = CHANNEL_STATUS_OFFLINE
        elif not _fresh(
            channel.last_heartbeat_at or channel.last_seen_at,
            offline_seconds,
            now,
        ):
            reason = "CHANNEL_HEARTBEAT_TIMEOUT"
            channel.status = CHANNEL_STATUS_OFFLINE
        if reason is not None:
            channel.last_status_reason = reason
            channel.updated_at = now
            offline_channel_count += 1
            if gateway is not None and channel.gateway_pk not in {
                g.id for g in offline_gateways
            }:
                channel_offline_gateway_ids.add(gateway.id)
    for gateway in offline_gateways:
        for channel in (
            db.query(VoiceGatewayChannel)
            .filter(
                VoiceGatewayChannel.gateway_pk == gateway.id,
                VoiceGatewayChannel.status == CHANNEL_STATUS_ONLINE,
            )
            .all()
        ):
            channel.status = CHANNEL_STATUS_OFFLINE
            channel.last_status_reason = "GATEWAY_OFFLINE"
            channel.updated_at = now
            offline_channel_count += 1
    db.commit()
    for gateway in offline_gateways:
        db.refresh(gateway)
        publish_gateway_status(db, gateway, "gateway_offline")
        audit_voice(
            db,
            "VOICE_GATEWAY_OFFLINE",
            f"Gateway {gateway.gateway_id} marked offline after heartbeat timeout ({offline_seconds}s).",
            username="system",
            entity_type="VOICE_GATEWAY",
            entity_id=gateway.gateway_id,
        )
    for gateway_id in channel_offline_gateway_ids:
        gateway = db.query(VoiceGateway).filter(VoiceGateway.id == gateway_id).first()
        if gateway is not None:
            publish_gateway_status(db, gateway, "channel_offline")
    return len(offline_gateways), offline_channel_count


def expire_stale_softphones(
    db: Session, *, now: Optional[datetime] = None
) -> int:
    now = now or get_ist_now()
    cutoff = now - timedelta(seconds=softphone_offline_seconds())
    assignments = (
        db.query(EmployeeVoiceAssignment)
        .filter(
            EmployeeVoiceAssignment.softphone_status == SOFTPHONE_STATUS_ONLINE,
            or_(
                EmployeeVoiceAssignment.softphone_last_seen_at.is_(None),
                EmployeeVoiceAssignment.softphone_last_seen_at <= cutoff,
            ),
        )
        .order_by(EmployeeVoiceAssignment.id.asc())
        .all()
    )
    for assignment in assignments:
        assignment.softphone_status = SOFTPHONE_STATUS_OFFLINE
        assignment.softphone_state = "HEARTBEAT_TIMEOUT"
        assignment.softphone_last_disconnected_at = now
        assignment.softphone_last_error = "Softphone heartbeat timed out."
        assignment.updated_at = now
    if not assignments:
        return 0
    db.commit()
    for assignment in assignments:
        db.refresh(assignment)
        gateway = assignment.gateway
        if gateway is not None:
            publish_gateway_status(
                db,
                gateway,
                "softphone_offline",
                assignment=assignment,
                channel=assignment.channel,
            )
        audit_voice(
            db,
            "VOICE_SOFTPHONE_TIMEOUT",
            f"Browser softphone for employee {assignment.employee_id} marked offline after heartbeat timeout.",
            user_id=assignment.user_id,
            username="system",
            entity_type="VOICE_GATEWAY_ASSIGNMENT",
            entity_id=str(assignment.id),
        )
    return len(assignments)


def sweep_voice_state(
    db: Session, *, now: Optional[datetime] = None
) -> Dict[str, int]:
    now = now or get_ist_now()
    gateways_offline, channels_offline = expire_stale_gateways_and_channels(
        db, now=now
    )
    softphones_offline = expire_stale_softphones(db, now=now)
    sessions_expired = len(expire_due_sessions(db, now=now))
    return {
        "gateways_offline": gateways_offline,
        "channels_offline": channels_offline,
        "softphones_offline": softphones_offline,
        "sessions_expired": sessions_expired,
    }


def _run_voice_gateway_sweep_once() -> int:
    from database import SessionLocal

    db = SessionLocal()
    try:
        result = sweep_voice_state(db)
        return sum(int(value or 0) for value in result.values())
    finally:
        db.close()


async def start_voice_gateway_scheduler(interval_seconds: Optional[int] = None):
    interval = max(
        2,
        int(
            interval_seconds
            or getattr(settings, "VOICE_GATEWAY_SWEEP_SECONDS", 10)
            or 10
        ),
    )
    logger.info("Voice gateway sweep scheduler started (every %ss).", interval)
    while True:
        try:
            await asyncio.to_thread(_run_voice_gateway_sweep_once)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("Voice gateway sweep failed: %s", exc)
        await asyncio.sleep(interval)
