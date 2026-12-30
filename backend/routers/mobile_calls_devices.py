"""Mobile device registration, heartbeat, revocation and call context APIs."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from config import settings
from database import get_db
from models.employee import Employee
from models.mobile_call import MobileCallRequest, MobileDevice, MobileDeviceCall
from models.office_sim import OfficeSimMapping
from models.user import User
from routers.office_sim import get_office_sim_mapping
from schemas.mobile_call import (
    MobileCallContextOut,
    MobileCallHeartbeatOut,
    MobileDeviceActionRequest,
    MobileDeviceHeartbeatRequest,
    MobileDeviceOut,
    MobileDeviceRegisterRequest,
    MobileDeviceTokenRequest,
)
from services.audit import log_audit
from services.auth import get_current_user
from services.fcm_sender import BaseFCMSender, get_fcm_sender
from services.mobile_call_flow import (
    active_device_for_employee,
    evaluate_eligibility,
    get_owned_device,
    request_ttl_seconds,
    resolve_customer_context,
    validate_customer_phone,
)
from services.mobile_call_service import (
    DEVICE_IDLE_CONFIRM_SECONDS,
    DEVICE_ORIGIN_INCOMING,
    DEVICE_STATUS_RINGING,
    DIAL_ACTIVE_STATUSES,
    PRE_DIAL_STATUSES,
    device_capabilities,
    expire_due_requests,
    expire_stale_device_calls,
    reconcile_idle_device_calls,
    revoke_devices,
    safe_json_dumps,
    serialize_device,
    serialize_request,
)
from services.mobile_device_tokens import encrypt_fcm_token, hash_fcm_token
from utils.timezone import get_ist_now

router = APIRouter()

VALID_CALL_STATES = {"IDLE", "RINGING", "OFFHOOK", "UNKNOWN"}


def _require_employee(user: User, db: Session) -> Employee:
    employee = (
        db.query(Employee).filter(Employee.user_id == user.id).first()
    )
    if employee is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No employee profile is linked to this account.",
        )
    return employee


def _normalize_call_state(value: Optional[str], fallback: Optional[str] = None) -> Optional[str]:
    if value is None:
        return fallback
    cleaned = str(value).strip().upper()
    return cleaned if cleaned in VALID_CALL_STATES else "UNKNOWN"


def _apply_fcm_token(
    device: MobileDevice,
    token: Optional[str],
    *,
    now: datetime,
) -> None:
    if token is None:
        return
    cleaned = str(token).strip()
    if not cleaned:
        # Explicit empty string clears the existing token.
        device.fcm_token_encrypted = None
        device.fcm_token_hash = None
        device.fcm_token_valid = False
        device.fcm_token_updated_at = now
        device.last_fcm_error = None
        return
    if len(cleaned) > 4096:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="FCM registration token is too long.",
        )
    device.fcm_token_encrypted = encrypt_fcm_token(cleaned)
    device.fcm_token_hash = hash_fcm_token(cleaned)
    device.fcm_token_updated_at = now
    device.fcm_token_valid = True
    device.last_fcm_error = None


def _serialize(device: MobileDevice, sender: BaseFCMSender) -> dict:
    return serialize_device(
        device,
        fcm_configured=bool(sender.is_configured),
        now=get_ist_now(),
    )


@router.post(
    "/devices/register",
    response_model=MobileDeviceOut,
    status_code=status.HTTP_201_CREATED,
)
def register_mobile_device(
    body: MobileDeviceRegisterRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    sender: BaseFCMSender = Depends(get_fcm_sender),
):
    """Register the logged-in employee's Android device for remote calling.

    Requires explicit employee consent. Registering a new device revokes any
    previously active device for this employee so calls never go to a stale
    phone. The FCM token is optional at registration; calls remain blocked until
    a token is registered and notifications are enabled.
    """
    employee = _require_employee(current_user, db)
    device_id = str(body.device_id or "").strip()
    if len(device_id) < 4 or len(device_id) > 128:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="device_id must be between 4 and 128 characters.",
        )
    if not body.consent_granted:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Explicit employee consent is required before registering a "
                "device for remote calls."
            ),
        )

    now = get_ist_now()
    existing = (
        db.query(MobileDevice).filter(MobileDevice.device_id == device_id).first()
    )
    if existing is not None and int(existing.employee_id) != int(employee.id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This device ID is already registered to another employee.",
        )

    # One active device per employee: revoke other active devices first.
    other_active = (
        db.query(MobileDevice)
        .filter(
            MobileDevice.employee_id == employee.id,
            MobileDevice.is_active == True,  # noqa: E712
            MobileDevice.device_id != device_id,
        )
        .all()
    )
    if other_active:
        revoke_devices(
            db,
            other_active,
            actor_user_id=current_user.id,
            reason="REPLACED_BY_NEW_DEVICE",
            username=current_user.username,
        )

    if existing is None:
        device = MobileDevice(
            employee_id=employee.id,
            device_id=device_id,
            is_active=True,
            consent_granted=True,
            created_at=now,
            updated_at=now,
        )
        db.add(device)
    else:
        device = existing
        device.is_active = True
        device.revoked_at = None
        device.revoked_by_user_id = None
        device.revocation_reason = None
        device.updated_at = now

    device.device_name = (body.device_name or "").strip() or device.device_name
    device.manufacturer = (body.manufacturer or "").strip() or device.manufacturer
    device.model = (body.model or "").strip() or device.model
    device.platform = (body.platform or "android").strip().lower() or "android"
    device.os_version = (body.os_version or "").strip() or device.os_version
    device.app_version = (body.app_version or "").strip() or device.app_version
    device.consent_granted = True
    device.consent_version = (body.consent_version or "v1").strip() or "v1"
    device.consent_at = now
    device.push_enabled = bool(body.push_enabled)
    _apply_fcm_token(device, body.fcm_token, now=now)
    device.capabilities_json = safe_json_dumps(body.capabilities or {})
    device.permissions_json = safe_json_dumps(body.permissions or {})
    if body.sim_state is not None:
        device.sim_state_json = safe_json_dumps(body.sim_state)
    previous_call_state = str(device.call_state or "").strip().upper()
    previous_call_state_at = device.call_state_updated_at
    normalized_call_state = _normalize_call_state(body.call_state, "IDLE")
    device.call_state = normalized_call_state
    if (
        normalized_call_state != previous_call_state
        or previous_call_state_at is None
    ):
        device.call_state_updated_at = now
    confirmed_idle_at = None
    if (
        body.call_state is not None
        and normalized_call_state == "IDLE"
        and previous_call_state == "IDLE"
        and previous_call_state_at is not None
        and (now - previous_call_state_at).total_seconds()
        >= DEVICE_IDLE_CONFIRM_SECONDS
    ):
        confirmed_idle_at = previous_call_state_at
    device.last_seen_at = now
    device.last_heartbeat_at = now

    db.commit()
    db.refresh(device)
    reconcile_idle_device_calls(
        db, device, confirmed_idle_at=confirmed_idle_at, now=now
    )
    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="MOBILE_DEVICE_REGISTERED",
        entity_type="MOBILE_DEVICE",
        entity_id=device.device_id,
        details=(
            f"Registered Android device {device.device_id} for employee "
            f"{employee.id} (consent {device.consent_version})."
        ),
    )
    return _serialize(device, sender)


@router.get("/devices", response_model=list[MobileDeviceOut])
def list_mobile_devices(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    sender: BaseFCMSender = Depends(get_fcm_sender),
):
    employee = _require_employee(current_user, db)
    devices = (
        db.query(MobileDevice)
        .filter(MobileDevice.employee_id == employee.id)
        .order_by(MobileDevice.is_active.desc(), MobileDevice.id.desc())
        .all()
    )
    return [_serialize(d, sender) for d in devices]


@router.post("/devices/token", response_model=MobileDeviceOut)
def update_mobile_device_token(
    body: MobileDeviceTokenRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    sender: BaseFCMSender = Depends(get_fcm_sender),
):
    employee = _require_employee(current_user, db)
    device = get_owned_device(db, employee.id, body.device_id, require_active=True)
    token = str(body.fcm_token or "").strip()
    if not token or len(token) > 4096:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="A valid FCM registration token is required.",
        )
    now = get_ist_now()
    _apply_fcm_token(device, token, now=now)
    device.push_enabled = bool(body.push_enabled)
    device.last_seen_at = now
    device.updated_at = now
    db.commit()
    db.refresh(device)
    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="MOBILE_DEVICE_TOKEN_UPDATED",
        entity_type="MOBILE_DEVICE",
        entity_id=device.device_id,
        details=f"Updated FCM registration state for device {device.device_id}.",
    )
    return _serialize(device, sender)


@router.post("/devices/heartbeat", response_model=MobileCallHeartbeatOut)
def heartbeat_mobile_device(
    body: MobileDeviceHeartbeatRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    sender: BaseFCMSender = Depends(get_fcm_sender),
):
    """Record device liveness/capabilities and return recoverable requests.

    Only unexpired, un-dialled requests are returned. Expired requests are
    transitioned to REQUEST_EXPIRED and never returned for dialling.
    """
    employee = _require_employee(current_user, db)
    device = get_owned_device(db, employee.id, body.device_id, require_active=True)
    now = get_ist_now()
    previous_call_state = str(device.call_state or "").strip().upper()
    previous_call_state_at = device.call_state_updated_at
    reported_call_state: Optional[str] = None

    device.last_seen_at = now
    device.last_heartbeat_at = now
    device.updated_at = now
    if body.fcm_token is not None:
        cleaned_token = str(body.fcm_token).strip()
        if cleaned_token:
            _apply_fcm_token(device, cleaned_token, now=now)
    if body.push_enabled is not None:
        device.push_enabled = bool(body.push_enabled)
    if body.capabilities is not None:
        capabilities = dict(body.capabilities)
        if body.diagnostics is not None:
            capabilities["native_diagnostics"] = body.diagnostics
        device.capabilities_json = safe_json_dumps(capabilities)
    elif body.diagnostics is not None:
        capabilities = dict(device_capabilities(device))
        capabilities["native_diagnostics"] = body.diagnostics
        device.capabilities_json = safe_json_dumps(capabilities)
    if body.permissions is not None:
        device.permissions_json = safe_json_dumps(body.permissions)
    if body.sim_state is not None:
        device.sim_state_json = safe_json_dumps(body.sim_state)
    if body.call_state is not None:
        reported_call_state = _normalize_call_state(body.call_state, "UNKNOWN")
        device.call_state = reported_call_state
        if (
            reported_call_state != previous_call_state
            or previous_call_state_at is None
        ):
            device.call_state_updated_at = now
    if body.app_version:
        device.app_version = body.app_version.strip()[:60]
    if body.device_name:
        device.device_name = body.device_name.strip()[:150]
    db.commit()
    db.refresh(device)

    confirmed_idle_at = None
    if (
        reported_call_state == "IDLE"
        and previous_call_state == "IDLE"
        and previous_call_state_at is not None
        and (now - previous_call_state_at).total_seconds()
        >= DEVICE_IDLE_CONFIRM_SECONDS
    ):
        confirmed_idle_at = previous_call_state_at
    reconcile_idle_device_calls(
        db, device, confirmed_idle_at=confirmed_idle_at, now=now
    )

    expire_due_requests(db, employee_id=employee.id, now=now)
    expire_stale_device_calls(db, employee_id=employee.id, now=now)
    pending = (
        db.query(MobileCallRequest)
        .filter(
            MobileCallRequest.employee_id == employee.id,
            MobileCallRequest.device_id == device.device_id,
            MobileCallRequest.status.in_(list(PRE_DIAL_STATUSES)),
            MobileCallRequest.expires_at > now,
        )
        .order_by(MobileCallRequest.id.asc())
        .all()
    )
    active = (
        db.query(MobileCallRequest)
        .filter(
            MobileCallRequest.employee_id == employee.id,
            MobileCallRequest.device_id == device.device_id,
            MobileCallRequest.status.in_(list(DIAL_ACTIVE_STATUSES)),
        )
        .order_by(MobileCallRequest.updated_at.desc(), MobileCallRequest.id.desc())
        .first()
    )
    pending_device_actions = (
        db.query(MobileDeviceCall)
        .filter(
            MobileDeviceCall.employee_id == employee.id,
            MobileDeviceCall.device_id == device.device_id,
            MobileDeviceCall.origin == DEVICE_ORIGIN_INCOMING,
            MobileDeviceCall.status == DEVICE_STATUS_RINGING,
            MobileDeviceCall.answer_requested_at.isnot(None),
        )
        .order_by(MobileDeviceCall.answer_requested_at.asc(), MobileDeviceCall.id.asc())
        .all()
    )
    return {
        "accepted": True,
        "device": _serialize(device, sender),
        "pending_requests": [serialize_request(r) for r in pending],
        "active_request": serialize_request(active) if active else None,
        "device_call_actions": [
            {
                "session_id": row.session_id,
                "action": "ANSWER",
                "requested_at": row.answer_requested_at,
            }
            for row in pending_device_actions
        ],
        "server_time": now,
    }


@router.post("/devices/unregister")
def unregister_mobile_device(
    body: MobileDeviceActionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    sender: BaseFCMSender = Depends(get_fcm_sender),
):
    employee = _require_employee(current_user, db)
    device = get_owned_device(db, employee.id, body.device_id, require_active=False)
    summary = revoke_devices(
        db,
        [device],
        actor_user_id=current_user.id,
        reason="UNREGISTERED",
        username=current_user.username,
    )
    db.refresh(device)
    return {
        "message": "Device unregistered. Pending call requests were cancelled.",
        "summary": summary,
        "device": _serialize(device, sender),
    }


@router.post("/devices/revoke")
def revoke_mobile_device(
    body: MobileDeviceActionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    sender: BaseFCMSender = Depends(get_fcm_sender),
):
    employee = _require_employee(current_user, db)
    device = get_owned_device(db, employee.id, body.device_id, require_active=False)
    summary = revoke_devices(
        db,
        [device],
        actor_user_id=current_user.id,
        reason="REVOKED_BY_EMPLOYEE",
        username=current_user.username,
    )
    db.refresh(device)
    return {
        "message": "Device access revoked. Pending call requests were cancelled.",
        "summary": summary,
        "device": _serialize(device, sender),
    }


@router.get("/context", response_model=MobileCallContextOut)
def get_mobile_call_context(
    lead_id: Optional[int] = Query(default=None),
    customer_poc_id: Optional[int] = Query(default=None),
    customer_phone: Optional[str] = Query(default=None),
    device_id: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    sender: BaseFCMSender = Depends(get_fcm_sender),
):
    """Return everything the web chooser/popup needs before placing a call."""
    employee = _require_employee(current_user, db)
    now = get_ist_now()
    customer = resolve_customer_context(
        db,
        current_user,
        lead_id=lead_id,
        customer_poc_id=customer_poc_id,
        customer_phone=customer_phone,
    )
    if device_id:
        clean_device_id = str(device_id).strip()
        device = get_owned_device(
            db, employee.id, clean_device_id, require_active=False
        )
    else:
        device = active_device_for_employee(db, employee.id)
    mapping = get_office_sim_mapping(db, employee.id)
    expire_due_requests(db, employee_id=employee.id, now=now)

    failure = None
    if customer["customer_phone"] is None:
        failure = (
            "CALL_FAILED",
            "INVALID_PHONE",
            "Customer phone number is missing or invalid. Check the number and try again.",
        )
    else:
        failure = evaluate_eligibility(
            db,
            employee_id=employee.id,
            device=device,
            mapping=mapping,
            fcm_configured=bool(sender.is_configured),
            now=now,
        )

    eligible = failure is None
    office_sim = {
        "configured": mapping is not None,
        "status": (
            (mapping.status or "REQUIRES_VERIFICATION") if mapping else "NOT_CONFIGURED"
        ),
        "subscription_id": mapping.subscription_id if mapping else None,
        "sim_slot": mapping.sim_slot if mapping else None,
        "carrier_name": mapping.carrier_name if mapping else None,
        "display_name": mapping.display_name if mapping else None,
        "phone_number": mapping.phone_number if mapping else None,
        "phone_account_id": mapping.phone_account_id if mapping else None,
        "phone_account_component": (
            mapping.phone_account_component if mapping else None
        ),
        "sim_fingerprint": mapping.sim_fingerprint if mapping else None,
        "verified_at": mapping.verified_at if mapping else None,
        "verification_reason": mapping.verification_reason if mapping else None,
    }
    return {
        "eligible": eligible,
        "can_place_call": eligible,
        "calling_method": "MOBILE_SIM",
        "calling_method_label": "Call via Mobile SIM",
        "call_origin": "Web to Mobile SIM",
        "employee_id": employee.id,
        "employee_name": employee.name,
        "lead_id": customer["lead_id"],
        "customer_poc_id": customer["customer_poc_id"],
        "customer_name": customer["customer_name"],
        "customer_phone": customer["customer_phone"] or customer["raw_customer_phone"],
        "device": _serialize(device, sender) if device else None,
        "office_sim": office_sim,
        "failure_code": failure[1] if failure else None,
        "failure_message": failure[2] if failure else None,
        "request_ttl_seconds": request_ttl_seconds(),
    }
