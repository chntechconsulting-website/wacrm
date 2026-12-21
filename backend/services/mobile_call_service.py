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
from models.mobile_call import MobileCallRequest, MobileDevice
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


def _run_expiry_sweep_once() -> int:
    from database import SessionLocal

    db = SessionLocal()
    try:
        expired = expire_due_requests(db)
        return len(expired)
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
