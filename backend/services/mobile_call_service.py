"""Shared state/serialization helpers for Call via Mobile SIM."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

from fastapi.encoders import jsonable_encoder
from sqlalchemy.orm import Session

from config import settings
from models.employee import Employee
from models.mobile_call import MobileCallRequest, MobileDevice, MobileDeviceCall
from services.audit import log_audit
from services.notification_ws_manager import notification_ws_manager
from utils.timezone import IST_TIMEZONE, get_ist_now

logger = logging.getLogger("mobile_call_service")

STATUS_SENDING = "SENDING"
STATUS_REQUEST_RECEIVED = "REQUEST_RECEIVED"
STATUS_WAITING_CONFIRMATION = "WAITING_CONFIRMATION"
STATUS_DIALLING = "DIALLING"
STATUS_CONNECTED = "CONNECTED"
STATUS_CALL_ENDED = "CALL_ENDED"
STATUS_CALL_FAILED = "CALL_FAILED"
STATUS_DEVICE_OFFLINE = "DEVICE_OFFLINE"
STATUS_REQUEST_EXPIRED = "REQUEST_EXPIRED"
STATUS_CANCELLED = "CANCELLED"

PRE_DIAL_STATUSES = (
    STATUS_SENDING,
    STATUS_REQUEST_RECEIVED,
    STATUS_WAITING_CONFIRMATION,
)
DIAL_ACTIVE_STATUSES = (STATUS_DIALLING, STATUS_CONNECTED)
ACTIVE_STATUSES = PRE_DIAL_STATUSES + DIAL_ACTIVE_STATUSES
TERMINAL_STATUSES = (
    STATUS_CALL_ENDED,
    STATUS_CALL_FAILED,
    STATUS_DEVICE_OFFLINE,
    STATUS_REQUEST_EXPIRED,
    STATUS_CANCELLED,
)

STATUS_LABELS = {
    STATUS_SENDING: "Sending call request",
    STATUS_REQUEST_RECEIVED: "Request received",
    STATUS_WAITING_CONFIRMATION: "Waiting for mobile confirmation",
    STATUS_DIALLING: "Dialling",
    STATUS_CONNECTED: "Call connected",
    STATUS_CALL_ENDED: "Call ended",
    STATUS_CALL_FAILED: "Call failed",
    STATUS_DEVICE_OFFLINE: "Device offline",
    STATUS_REQUEST_EXPIRED: "Request expired",
    STATUS_CANCELLED: "Call cancelled",
}

CALL_ORIGIN_WEB_TO_MOBILE_SIM = "Web to Mobile SIM"
CALL_METHOD_MOBILE_SIM = "MOBILE_SIM"

# ---------------------------------------------------------------------------
# Device-originated live calls (incoming calls, native-dialer and mobile-app
# dialled calls). These are live-only: no CRM call-log history is written here.
# ---------------------------------------------------------------------------

DEVICE_ORIGIN_INCOMING = "DEVICE_INCOMING"
DEVICE_ORIGIN_OUTGOING = "DEVICE_OUTGOING"
DEVICE_ORIGIN_MOBILE_APP = "MOBILE_APP"
DEVICE_CALL_ORIGINS = (
    DEVICE_ORIGIN_INCOMING,
    DEVICE_ORIGIN_OUTGOING,
    DEVICE_ORIGIN_MOBILE_APP,
)
DEVICE_ORIGIN_LABELS = {
    DEVICE_ORIGIN_INCOMING: "Incoming mobile call",
    DEVICE_ORIGIN_OUTGOING: "Dialled on mobile",
    DEVICE_ORIGIN_MOBILE_APP: "Mobile app call",
}
DEVICE_ORIGIN_CALL_ORIGIN = {
    DEVICE_ORIGIN_INCOMING: "Incoming call on mobile",
    DEVICE_ORIGIN_OUTGOING: "Dialled from mobile",
    DEVICE_ORIGIN_MOBILE_APP: "Mobile app to Mobile SIM",
}

DEVICE_CALL_DIRECTIONS = ("INCOMING", "OUTGOING", "UNKNOWN")
DEVICE_DIRECTION_LABELS = {
    "INCOMING": "Incoming",
    "OUTGOING": "Outgoing",
    "UNKNOWN": "Unknown",
}

DEVICE_STATUS_RINGING = "RINGING"
DEVICE_STATUS_OFFHOOK = "OFFHOOK"
DEVICE_STATUS_IN_CALL = "IN_CALL"
DEVICE_LIVE_STATUSES = (
    DEVICE_STATUS_RINGING,
    STATUS_DIALLING,
    DEVICE_STATUS_OFFHOOK,
    DEVICE_STATUS_IN_CALL,
)
DEVICE_TERMINAL_STATUSES = (STATUS_CALL_ENDED, STATUS_CALL_FAILED)
DEVICE_ALL_STATUSES = DEVICE_LIVE_STATUSES + DEVICE_TERMINAL_STATUSES
DEVICE_STATUS_RANK = {
    DEVICE_STATUS_RINGING: 1,
    STATUS_DIALLING: 2,
    DEVICE_STATUS_OFFHOOK: 3,
    DEVICE_STATUS_IN_CALL: 4,
}
DEVICE_STATUS_LABELS = {
    DEVICE_STATUS_RINGING: "Incoming call",
    STATUS_DIALLING: "Dialling on mobile",
    DEVICE_STATUS_OFFHOOK: "Call in progress",
    DEVICE_STATUS_IN_CALL: "In call",
    STATUS_CALL_ENDED: "Call ended",
    STATUS_CALL_FAILED: "Call failed",
}

DEVICE_ENDED_OUTCOMES = (
    "COMPLETED",
    "MISSED",
    "REJECTED",
    "NO_ANSWER",
    "BUSY",
    "CANCELLED",
)
DEVICE_ALL_OUTCOMES = DEVICE_ENDED_OUTCOMES + ("FAILED",)
DEVICE_OUTCOME_LABELS = {
    "COMPLETED": "Completed",
    "MISSED": "Missed",
    "REJECTED": "Rejected",
    "NO_ANSWER": "No answer",
    "BUSY": "Busy",
    "CANCELLED": "Cancelled",
    "FAILED": "Failed",
}

SIM_MATCH_VERIFIED = "VERIFIED"
SIM_MATCH_NOT_OFFICE_SIM = "NOT_OFFICE_SIM"
SIM_MATCH_NOT_CONFIGURED = "OFFICE_SIM_NOT_CONFIGURED"
SIM_MATCH_UNVERIFIED = "OFFICE_SIM_UNVERIFIED"
SIM_MATCH_UNKNOWN = "UNKNOWN"
SIM_MATCH_LABELS = {
    SIM_MATCH_VERIFIED: "Office SIM verified",
    SIM_MATCH_NOT_OFFICE_SIM: "Not the Office SIM",
    SIM_MATCH_NOT_CONFIGURED: "No Office SIM configured",
    SIM_MATCH_UNVERIFIED: "Office SIM not verified",
    SIM_MATCH_UNKNOWN: "SIM not reported",
}

# Server-side reconciliation for live device sessions whose final terminal
# event was lost (for example when the Android IDLE broadcast was dropped by
# OEM battery restrictions or the app process was killed).
DEVICE_IDLE_FAILURE_CODE = "DEVICE_IDLE"
DEVICE_IDLE_CONFIRM_SECONDS = 10
DEVICE_IDLE_FAILURE_MESSAGE = (
    "The Android phone is idle, but its final call result was not received. "
    "The live call session was closed; check the synced Call Logs for the "
    "final result."
)
DEVICE_OFFLINE_FAILURE_MESSAGE = (
    "The Android phone stopped checking in, so this live call session "
    "expired. Check the synced Call Logs for the final result."
)


def safe_json_loads(raw: Optional[str], default: Any) -> Any:
    if not raw:
        return default
    try:
        value = json.loads(raw)
        return value
    except Exception:
        return default


def safe_json_dumps(value: Any) -> Optional[str]:
    if value is None:
        return None
    try:
        return json.dumps(value, default=str, separators=(",", ":"))
    except Exception:
        return None


def normalize_status_history(raw: Optional[str]) -> List[Dict[str, Any]]:
    value = safe_json_loads(raw, [])
    return value if isinstance(value, list) else []


def device_is_online(device: Optional[MobileDevice], now: Optional[datetime] = None) -> bool:
    if device is None or not device.is_active:
        return False
    seen = device.last_seen_at or device.last_heartbeat_at
    if seen is None:
        return False
    now = now or get_ist_now()
    threshold = max(5, int(settings.MOBILE_CALL_DEVICE_OFFLINE_SECONDS or 120))
    try:
        return (now - seen).total_seconds() <= threshold
    except Exception:
        return False


def device_capabilities(device: Optional[MobileDevice]) -> Dict[str, Any]:
    if device is None:
        return {}
    caps = safe_json_loads(device.capabilities_json, {})
    return caps if isinstance(caps, dict) else {}


def device_supports_polling(device: Optional[MobileDevice]) -> bool:
    """Whether the device can safely receive requests through heartbeat polling.

    Used only as a fallback when FCM delivery is unavailable (no token, push
    disabled or Firebase not configured). FCM remains preferred when ready.
    """
    if device is None or not device.is_active:
        return False
    if str(device.platform or "android").strip().lower() != "android":
        return False
    return bool(device_capabilities(device).get("background_polling"))


def device_supports_web_end_call(device: Optional[MobileDevice]) -> bool:
    """Whether this app build can execute a web-triggered end-call command.

    `can_end_call` reports the native Telecom capability/permission, which older
    app builds advertised without handling `MOBILE_CALL_END` pushes or the
    polling heartbeat `end_requested` signal. Web End Call therefore also
    requires the explicit `web_end_call` capability added by app builds that
    implement those paths.
    """
    caps = device_capabilities(device)
    return bool(caps.get("can_end_call")) and bool(caps.get("web_end_call"))


def device_supports_web_answer_call(device: Optional[MobileDevice]) -> bool:
    """Whether this app build can execute a web-triggered incoming-call answer.

    Answering an incoming call from the web uses Android TelecomManager on the
    phone. The explicit `web_answer_call` flag ensures older builds that only
    reported notification/ringing state never receive an unsupported command.
    """
    caps = device_capabilities(device)
    return bool(caps.get("can_answer_call")) and bool(caps.get("web_answer_call"))


def serialize_device(
    device: MobileDevice,
    *,
    fcm_configured: Optional[bool] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    if fcm_configured is None:
        from services.fcm_sender import get_fcm_sender

        fcm_configured = bool(get_fcm_sender().is_configured)
    return {
        "id": device.id,
        "employee_id": device.employee_id,
        "device_id": device.device_id,
        "device_name": device.device_name,
        "manufacturer": device.manufacturer,
        "model": device.model,
        "platform": device.platform or "android",
        "os_version": device.os_version,
        "app_version": device.app_version,
        "is_active": bool(device.is_active),
        "online": device_is_online(device, now),
        "fcm_registered": bool(device.fcm_token_encrypted and device.fcm_token_valid),
        "push_enabled": bool(device.push_enabled),
        "push_configured": bool(fcm_configured),
        "background_polling": device_supports_polling(device),
        "consent_granted": bool(device.consent_granted),
        "consent_version": device.consent_version,
        "consent_at": device.consent_at,
        "capabilities": device_capabilities(device),
        "permissions": safe_json_loads(device.permissions_json, {}) or {},
        "sim_state": safe_json_loads(device.sim_state_json, None),
        "call_state": device.call_state,
        "call_state_updated_at": device.call_state_updated_at,
        "last_seen_at": device.last_seen_at,
        "last_heartbeat_at": device.last_heartbeat_at,
        "revoked_at": device.revoked_at,
        "revocation_reason": device.revocation_reason,
        "fcm_error": device.last_fcm_error,
        "created_at": device.created_at,
        "updated_at": device.updated_at,
    }


def serialize_request(request: MobileCallRequest) -> Dict[str, Any]:
    status = str(request.status or "").upper()
    can_cancel = status in PRE_DIAL_STATUSES
    can_end = bool(request.device_can_end_call) and status in DIAL_ACTIVE_STATUSES
    end_requested = request.end_requested_at is not None
    return {
        "id": request.id,
        "request_id": request.request_id,
        "employee_id": request.employee_id,
        "user_id": request.user_id,
        "lead_id": request.lead_id,
        "customer_poc_id": request.customer_poc_id,
        "lead_name": request.lead_name,
        "customer_name": request.customer_name,
        "customer_phone": request.customer_phone,
        "employee_name": request.employee_name,
        "calling_method": request.calling_method or CALL_METHOD_MOBILE_SIM,
        "calling_method_label": "Call via Mobile SIM",
        "call_origin": request.call_origin or CALL_ORIGIN_WEB_TO_MOBILE_SIM,
        "device_id": request.device_id,
        "device_label": request.device_label,
        "device_can_end_call": bool(request.device_can_end_call),
        "office_sim": {
            "configured": bool(
                request.office_sim_subscription_id is not None
                or request.office_sim_account_id
                or request.office_sim_fingerprint
            ),
            "status": "VERIFIED" if request.office_sim_fingerprint else None,
            "subscription_id": request.office_sim_subscription_id,
            "sim_slot": request.office_sim_slot,
            "carrier_name": request.office_sim_carrier,
            "display_name": request.office_sim_label,
            "phone_number": request.office_sim_phone_number,
            "phone_account_id": request.office_sim_account_id,
            "phone_account_component": request.office_sim_account_component,
            "sim_fingerprint": request.office_sim_fingerprint,
            "verified_at": None,
            "verification_reason": None,
        },
        "sim_account_id": request.sim_account_id,
        "sim_subscription_id": request.sim_subscription_id,
        "sim_label": request.sim_label,
        "sim_slot": request.sim_slot,
        "sim_phone_number": request.sim_phone_number,
        "status": status,
        "status_label": STATUS_LABELS.get(status, status.replace("_", " ").title()),
        "status_history": normalize_status_history(request.status_history_json),
        "failure_code": request.failure_code,
        "failure_message": request.failure_message,
        "notes": request.notes,
        "followup_id": request.followup_id,
        "followup_scheduled": bool(request.followup_id),
        "call_log_id": request.call_log_id,
        "native_call_reference": request.native_call_reference,
        "can_cancel": can_cancel,
        "can_end_call": can_end,
        "end_requested": end_requested,
        "end_requested_at": request.end_requested_at,
        "end_command_dispatched": end_requested,
        "expires_at": request.expires_at,
        "expires_at_ms": (
            int(
                request.expires_at.replace(tzinfo=IST_TIMEZONE).timestamp() * 1000
            )
            if request.expires_at is not None
            else None
        ),
        "received_at": request.received_at,
        "waiting_confirmation_at": request.waiting_confirmation_at,
        "dialing_at": request.dialing_at,
        "connected_at": request.connected_at,
        "ended_at": request.ended_at,
        "cancelled_at": request.cancelled_at,
        "duration_seconds": request.duration_seconds or 0,
        "fcm_message_id": request.fcm_message_id,
        "fcm_sent_at": request.fcm_sent_at,
        "created_at": request.created_at,
        "updated_at": request.updated_at,
    }


def record_status(
    request: MobileCallRequest,
    status: str,
    *,
    failure_code: Optional[str] = None,
    failure_message: Optional[str] = None,
    now: Optional[datetime] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    now = now or get_ist_now()
    status = str(status or "").upper()
    history = normalize_status_history(request.status_history_json)
    entry: Dict[str, Any] = {
        "status": status,
        "label": STATUS_LABELS.get(status, status),
        "at": now.isoformat(),
    }
    if failure_code:
        entry["failure_code"] = failure_code
    history.append(entry)
    # Keep the newest 40 transitions; state transitions are low-volume.
    request.status_history_json = safe_json_dumps(history[-40:])
    request.status = status
    request.updated_at = now
    if failure_code is not None:
        request.failure_code = failure_code
    if failure_message is not None:
        request.failure_message = failure_message
    for key, value in (extra or {}).items():
        setattr(request, key, value)


def publish_request(request: MobileCallRequest, event: Optional[str] = None) -> None:
    user_id = request.user_id
    if user_id is None:
        # Requests created before user_id capture fall back via employee; most
        # callers always set user_id on creation.
        return
    try:
        notification_ws_manager.publish_to_user(
            int(user_id),
            {
                "type": "mobile_call_status",
                "event": event or request.status,
                # Starlette's send_json uses plain json.dumps; encode datetimes
                # here so live status hints never fail WebSocket delivery.
                "request": jsonable_encoder(serialize_request(request)),
            },
        )
    except Exception as exc:  # pragma: no cover - best-effort transport
        logger.debug("Mobile call WS publish failed: %s", exc)


def audit_mobile_call(
    db: Session,
    request: MobileCallRequest,
    action: str,
    details: str,
    *,
    user_id: Optional[int] = None,
    username: Optional[str] = None,
    ip_address: Optional[str] = None,
) -> None:
    log_audit(
        db=db,
        user_id=user_id if user_id is not None else request.user_id,
        username=username or "system",
        action=action,
        entity_type="MOBILE_CALL_REQUEST",
        entity_id=request.request_id,
        details=details,
        ip_address=ip_address,
    )


def expire_request_if_needed(
    db: Session,
    request: MobileCallRequest,
    *,
    now: Optional[datetime] = None,
    publish: bool = True,
) -> bool:
    """Move an un-dialled request past its expiry to REQUEST_EXPIRED.

    A request that has already reached DIALLING/CONNECTED is never expired:
    the call is in progress/complete and must be finalised by device evidence.
    """
    now = now or get_ist_now()
    status = str(request.status or "").upper()
    if status not in PRE_DIAL_STATUSES:
        return False
    if request.expires_at is None or request.expires_at > now:
        return False
    record_status(
        request,
        STATUS_REQUEST_EXPIRED,
        failure_code="REQUEST_EXPIRED",
        failure_message=(
            "The call request expired before the device confirmed dialling. "
            "No call was placed."
        ),
        now=now,
    )
    db.commit()
    db.refresh(request)
    if publish:
        publish_request(request, "expired")
        audit_mobile_call(
            db,
            request,
            "MOBILE_CALL_REQUEST_EXPIRED",
            f"Remote call request {request.request_id} expired before dialling.",
            username="system",
        )
    return True


def expire_due_requests(
    db: Session,
    *,
    employee_id: Optional[int] = None,
    now: Optional[datetime] = None,
) -> List[MobileCallRequest]:
    now = now or get_ist_now()
    query = db.query(MobileCallRequest).filter(
        MobileCallRequest.status.in_(list(PRE_DIAL_STATUSES)),
        MobileCallRequest.expires_at <= now,
    )
    if employee_id is not None:
        query = query.filter(MobileCallRequest.employee_id == employee_id)
    expired: List[MobileCallRequest] = []
    for request in query.all():
        if expire_request_if_needed(db, request, now=now, publish=True):
            expired.append(request)
    return expired


def revoke_devices(
    db: Session,
    devices: Iterable[MobileDevice],
    *,
    actor_user_id: Optional[int],
    reason: str,
    username: Optional[str] = None,
    ip_address: Optional[str] = None,
) -> Dict[str, int]:
    """Revoke devices/tokens and fail any pending un-dialled requests."""
    now = get_ist_now()
    device_list = [device for device in devices if device is not None]
    device_ids = [device.device_id for device in device_list]
    revoked_devices = 0
    for device in device_list:
        if device.is_active:
            revoked_devices += 1
        device.is_active = False
        device.revoked_at = now
        device.revoked_by_user_id = actor_user_id
        device.revocation_reason = (reason or "REVOKED")[:255]
        device.fcm_token_encrypted = None
        device.fcm_token_hash = None
        device.fcm_token_valid = False
        device.push_enabled = False
        device.updated_at = now

    cancelled_requests: List[MobileCallRequest] = []
    if device_ids:
        pending = (
            db.query(MobileCallRequest)
            .filter(
                MobileCallRequest.device_id.in_(device_ids),
                MobileCallRequest.status.in_(list(PRE_DIAL_STATUSES)),
            )
            .all()
        )
        for request in pending:
            record_status(
                request,
                STATUS_CANCELLED,
                failure_code="DEVICE_REVOKED",
                failure_message=(
                    "The registered device was revoked before the call "
                    "started. No call was placed."
                ),
                now=now,
                extra={"cancelled_at": now},
            )
            cancelled_requests.append(request)
    db.commit()
    for device in device_list:
        db.refresh(device)
    for request in cancelled_requests:
        db.refresh(request)
        publish_request(request, "cancelled")
        audit_mobile_call(
            db,
            request,
            "MOBILE_CALL_CANCELLED_DEVICE_REVOKED",
            f"Remote call request {request.request_id} cancelled because device "
            f"access was revoked ({reason}).",
            user_id=actor_user_id,
            username=username or "system",
            ip_address=ip_address,
        )
    if device_list:
        log_audit(
            db=db,
            user_id=actor_user_id,
            username=username or "system",
            action="MOBILE_DEVICE_REVOKED",
            entity_type="MOBILE_DEVICE",
            entity_id=",".join(device_ids)[:100],
            details=(
                f"Revoked {len(device_list)} mobile device(s), reason={reason}. "
                f"Cancelled {len(cancelled_requests)} pending call request(s)."
            ),
            ip_address=ip_address,
        )
    return {
        "devices": len(device_list),
        "revoked_devices": revoked_devices,
        "cancelled_requests": len(cancelled_requests),
    }


def revoke_employee_devices(
    db: Session,
    employee_id: int,
    *,
    actor_user_id: Optional[int],
    reason: str,
    username: Optional[str] = None,
    ip_address: Optional[str] = None,
) -> Dict[str, int]:
    devices = (
        db.query(MobileDevice)
        .filter(MobileDevice.employee_id == employee_id, MobileDevice.is_active == True)  # noqa: E712
        .all()
    )
    return revoke_devices(
        db,
        devices,
        actor_user_id=actor_user_id,
        reason=reason,
        username=username,
        ip_address=ip_address,
    )


def device_sim_match_status(
    mapping,
    sim_account_id: Optional[str],
    sim_subscription_id: Optional[int],
) -> str:
    account = str(sim_account_id or "").strip()
    if not account and sim_subscription_id is None:
        return SIM_MATCH_UNKNOWN
    if mapping is None:
        return SIM_MATCH_NOT_CONFIGURED
    if str(mapping.status or "").upper() != "VERIFIED":
        return SIM_MATCH_UNVERIFIED
    from routers.office_sim import sim_identity_matches

    if sim_identity_matches(mapping, account or None, sim_subscription_id):
        return SIM_MATCH_VERIFIED
    return SIM_MATCH_NOT_OFFICE_SIM


def append_device_call_history(
    call: MobileDeviceCall,
    status: str,
    *,
    failure_code: Optional[str] = None,
    now: Optional[datetime] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    now = now or get_ist_now()
    status = str(status or "").upper()
    history = normalize_status_history(call.status_history_json)
    entry: Dict[str, Any] = {
        "status": status,
        "label": DEVICE_STATUS_LABELS.get(status, status.replace("_", " ").title()),
        "at": now.isoformat(),
    }
    if failure_code:
        entry["failure_code"] = failure_code
    history.append(entry)
    call.status_history_json = safe_json_dumps(history[-40:])
    call.status = status
    call.last_event_at = now
    call.updated_at = now
    if failure_code is not None:
        call.failure_code = failure_code
    for key, value in (extra or {}).items():
        setattr(call, key, value)


def serialize_device_call(
    call: MobileDeviceCall, device: Optional[MobileDevice] = None
) -> Dict[str, Any]:
    status = str(call.status or "").upper()
    origin = str(call.origin or DEVICE_ORIGIN_INCOMING).upper()
    direction = str(call.direction or "UNKNOWN").upper()
    outcome = str(call.outcome).upper() if call.outcome else None
    duration_seconds = max(0, int(call.duration_seconds or 0))
    evidence = call.evidence
    duration_accuracy = call.duration_accuracy
    duration_confirmed = bool(
        status == STATUS_CALL_ENDED
        and outcome == "COMPLETED"
        and str(evidence or "").upper() == "ANDROID_CALL_LOG"
        and str(duration_accuracy or "").lower() == "exact"
        and duration_seconds > 0
    )
    resolved_device = device
    if resolved_device is None:
        try:
            resolved_device = call.device
        except Exception:
            # Detached ORM instances must not break serialization.
            resolved_device = None
    can_answer = bool(
        status == DEVICE_STATUS_RINGING
        and origin == DEVICE_ORIGIN_INCOMING
        and resolved_device is not None
        and bool(resolved_device.is_active)
        and bool(resolved_device.consent_granted)
        and device_supports_web_answer_call(resolved_device)
    )
    answer_requested = call.answer_requested_at is not None
    return {
        "id": call.id,
        "is_device_call": True,
        "session_id": call.session_id,
        "employee_id": call.employee_id,
        "user_id": call.user_id,
        "device_id": call.device_id,
        "device_label": call.device_label,
        "origin": origin,
        "origin_label": DEVICE_ORIGIN_LABELS.get(
            origin, origin.replace("_", " ").title()
        ),
        "direction": direction,
        "direction_label": DEVICE_DIRECTION_LABELS.get(
            direction, direction.replace("_", " ").title()
        ),
        "call_origin": call.call_origin
        or DEVICE_ORIGIN_CALL_ORIGIN.get(origin, "Mobile call"),
        "calling_method": call.calling_method or CALL_METHOD_MOBILE_SIM,
        "calling_method_label": "Call via Mobile SIM",
        "lead_id": call.lead_id,
        "customer_poc_id": call.customer_poc_id,
        "lead_name": call.lead_name,
        "customer_name": call.customer_name,
        "contact_name": call.customer_name or call.lead_name,
        "customer_phone": call.customer_phone,
        "phone": call.customer_phone,
        "employee_name": call.employee_name,
        "office_sim": {
            "configured": bool(
                call.office_sim_subscription_id is not None
                or call.office_sim_account_id
                or call.office_sim_fingerprint
            ),
            "status": "VERIFIED" if call.office_sim_fingerprint else None,
            "subscription_id": call.office_sim_subscription_id,
            "sim_slot": call.office_sim_slot,
            "carrier_name": call.office_sim_carrier,
            "display_name": call.office_sim_label,
            "phone_number": call.office_sim_phone_number,
            "phone_account_id": call.office_sim_account_id,
            "phone_account_component": call.office_sim_account_component,
            "sim_fingerprint": call.office_sim_fingerprint,
            "verified_at": None,
            "verification_reason": None,
        },
        "sim_account_id": call.sim_account_id,
        "sim_subscription_id": call.sim_subscription_id,
        "sim_label": call.sim_label,
        "sim_slot": call.sim_slot,
        "sim_phone_number": call.sim_phone_number,
        "sim_match_status": call.sim_match_status or SIM_MATCH_UNKNOWN,
        "status": status,
        "status_label": DEVICE_STATUS_LABELS.get(
            status, status.replace("_", " ").title()
        ),
        "is_terminal": status in DEVICE_TERMINAL_STATUSES,
        "status_history": normalize_status_history(call.status_history_json),
        "outcome": outcome,
        "outcome_label": DEVICE_OUTCOME_LABELS.get(outcome) if outcome else None,
        "failure_code": call.failure_code,
        "failure_message": call.failure_message,
        "duration_seconds": duration_seconds,
        "duration_accuracy": duration_accuracy,
        "duration_confirmed": duration_confirmed,
        "evidence": evidence,
        "native_call_reference": call.native_call_reference,
        "started_at": call.started_at,
        "ringing_at": call.ringing_at,
        "dialing_at": call.dialing_at,
        "offhook_at": call.offhook_at,
        "answered_at": call.answered_at,
        "ended_at": call.ended_at,
        "last_event_at": call.last_event_at or call.updated_at,
        "created_at": call.created_at,
        "updated_at": call.updated_at,
        "can_cancel": False,
        "can_end_call": False,
        "end_requested": False,
        "can_answer_call": can_answer,
        "answer_requested": answer_requested,
        "answer_requested_at": call.answer_requested_at,
    }


def publish_device_call(
    call: MobileDeviceCall, event: Optional[str] = None
) -> None:
    user_id = call.user_id
    if user_id is None:
        return
    try:
        notification_ws_manager.publish_to_user(
            int(user_id),
            {
                "type": "mobile_device_call",
                "event": event or call.status,
                # Starlette's send_json uses plain json.dumps; encode datetimes
                # here so live device-call pushes never fail WebSocket delivery.
                "call": jsonable_encoder(serialize_device_call(call)),
            },
        )
    except Exception as exc:  # pragma: no cover - best-effort transport
        logger.debug("Mobile device call WS publish failed: %s", exc)


def audit_mobile_device_call(
    db: Session,
    call: MobileDeviceCall,
    action: str,
    details: str,
    *,
    user_id: Optional[int] = None,
    username: Optional[str] = None,
    ip_address: Optional[str] = None,
) -> None:
    log_audit(
        db=db,
        user_id=user_id if user_id is not None else call.user_id,
        username=username or "system",
        action=action,
        entity_type="MOBILE_DEVICE_CALL",
        entity_id=call.session_id,
        details=details,
        ip_address=ip_address,
    )


def _mark_live_device_call_failed(
    call: MobileDeviceCall,
    *,
    now: datetime,
    failure_code: str,
    failure_message: str,
) -> None:
    append_device_call_history(
        call,
        STATUS_CALL_FAILED,
        failure_code=failure_code,
        now=now,
        extra={
            "outcome": "FAILED",
            "outcome_label": "Failed",
            "failure_message": failure_message,
            "duration_seconds": 0,
            "duration_accuracy": None,
            "evidence": None,
            "ended_at": now,
        },
    )


def reconcile_idle_device_calls(
    db: Session,
    device: MobileDevice,
    *,
    confirmed_idle_at: Optional[datetime],
    now: Optional[datetime] = None,
) -> List[MobileDeviceCall]:
    """Close live device calls that outlived a confirmed device IDLE state.

    The Android app flushes pending call events before every heartbeat and
    reports the native telephony state in ``device.call_state``. When two
    consecutive IDLE heartbeats (at least ``DEVICE_IDLE_CONFIRM_SECONDS`` apart)
    arrive, any live session on the device whose last accepted event predates
    the first IDLE heartbeat has lost its terminal event (for example due to
    OEM battery restrictions or a killed process). Those sessions are finalized
    as ``CALL_FAILED`` / ``DEVICE_IDLE`` so the web popup clears.

    If a live session has activity newer than the confirmed idle timestamp, the
    confirmation window is restarted instead of closing it, giving the late
    terminal event another heartbeat interval to arrive.
    """
    if confirmed_idle_at is None:
        return []
    now = now or get_ist_now()
    calls = (
        db.query(MobileDeviceCall)
        .filter(
            MobileDeviceCall.employee_id == device.employee_id,
            MobileDeviceCall.device_id == device.device_id,
            MobileDeviceCall.status.in_(list(DEVICE_LIVE_STATUSES)),
        )
        .all()
    )
    if not calls:
        return []
    closed: List[MobileDeviceCall] = []
    has_newer_activity = False
    for call in calls:
        last_activity = call.last_event_at or call.updated_at
        if last_activity is not None and last_activity > confirmed_idle_at:
            has_newer_activity = True
            continue
        _mark_live_device_call_failed(
            call,
            now=now,
            failure_code=DEVICE_IDLE_FAILURE_CODE,
            failure_message=DEVICE_IDLE_FAILURE_MESSAGE,
        )
        closed.append(call)
    if not closed:
        if has_newer_activity:
            device.call_state_updated_at = now
            db.commit()
        return []
    if has_newer_activity:
        # Restart the idle observation window for the remaining newer session.
        device.call_state_updated_at = now
    db.commit()
    if has_newer_activity:
        db.refresh(device)
    for call in closed:
        db.refresh(call)
        publish_device_call(call, "failed")
        audit_mobile_device_call(
            db,
            call,
            "MOBILE_DEVICE_CALL_FAILED",
            (
                f"Live device call session {call.session_id} closed because "
                f"device {device.device_id} reported IDLE on consecutive "
                f"heartbeats without a final call event "
                f"(failure_code={DEVICE_IDLE_FAILURE_CODE})."
            ),
            username="system",
        )
    return closed


def expire_stale_device_calls(
    db: Session,
    *,
    employee_id: Optional[int] = None,
    now: Optional[datetime] = None,
) -> List[MobileDeviceCall]:
    now = now or get_ist_now()
    try:
        stale_seconds = max(60, int(settings.MOBILE_DEVICE_CALL_STALE_SECONDS or 14400))
    except Exception:
        stale_seconds = 14400
    try:
        offline_seconds = max(
            120, int(settings.MOBILE_DEVICE_CALL_OFFLINE_EXPIRY_SECONDS or 600)
        )
    except Exception:
        offline_seconds = 600
    stale_cutoff = now - timedelta(seconds=stale_seconds)
    offline_cutoff = now - timedelta(seconds=offline_seconds)
    query = db.query(MobileDeviceCall).filter(
        MobileDeviceCall.status.in_(list(DEVICE_LIVE_STATUSES)),
    )
    if employee_id is not None:
        query = query.filter(MobileDeviceCall.employee_id == employee_id)
    candidates = query.all()
    if not candidates:
        return []
    device_ids = {call.device_id for call in candidates if call.device_id}
    devices_by_key: Dict[tuple, MobileDevice] = {}
    if device_ids:
        devices = (
            db.query(MobileDevice)
            .filter(MobileDevice.device_id.in_(list(device_ids)))
            .all()
        )
        devices_by_key = {(d.employee_id, d.device_id): d for d in devices}
    expired: List[MobileDeviceCall] = []
    details: List[str] = []
    for call in candidates:
        if call.last_event_at is not None:
            stale = call.last_event_at <= stale_cutoff
        else:
            stale = (
                call.updated_at is not None and call.updated_at <= stale_cutoff
            )
        device = devices_by_key.get((call.employee_id, call.device_id))
        offline = False
        if not stale:
            if device is None or not device.is_active:
                offline = True
            else:
                seen = device.last_seen_at or device.last_heartbeat_at
                offline = seen is None or seen <= offline_cutoff
        if not stale and not offline:
            continue
        if stale:
            failure_message = (
                "No update was received from the device; the live call "
                "session expired."
            )
            detail = (
                f"Live device call session {call.session_id} expired after "
                f"{stale_seconds}s without a device update."
            )
        else:
            failure_message = DEVICE_OFFLINE_FAILURE_MESSAGE
            if device is None:
                reason_text = "its device registration is missing"
            elif not device.is_active:
                reason_text = "its device is inactive or revoked"
            else:
                reason_text = (
                    f"its device stopped checking in for more than "
                    f"{offline_seconds}s"
                )
            detail = (
                f"Live device call session {call.session_id} expired because "
                f"{reason_text}."
            )
        _mark_live_device_call_failed(
            call,
            now=now,
            failure_code="SESSION_EXPIRED",
            failure_message=failure_message,
        )
        expired.append(call)
        details.append(detail)
    if not expired:
        return []
    db.commit()
    for call, detail in zip(expired, details):
        db.refresh(call)
        publish_device_call(call, "expired")
        audit_mobile_device_call(
            db,
            call,
            "MOBILE_DEVICE_CALL_FAILED",
            detail,
            username="system",
        )
    return expired


def _run_expiry_sweep_once() -> int:
    from database import SessionLocal

    db = SessionLocal()
    try:
        expired = expire_due_requests(db)
        expired_device_calls = expire_stale_device_calls(db)
        return len(expired) + len(expired_device_calls)
    finally:
        db.close()


async def start_mobile_call_expiry_scheduler(interval_seconds: Optional[int] = None):
    interval = max(
        1,
        int(
            interval_seconds
            or settings.MOBILE_CALL_EXPIRY_SWEEP_SECONDS
            or 5
        ),
    )
    logger.info("Mobile call expiry scheduler started (every %ss).", interval)
    while True:
        try:
            await asyncio.to_thread(_run_expiry_sweep_once)
        except Exception as exc:
            logger.error("Mobile call expiry sweep failed: %s", exc)
        await asyncio.sleep(interval)
