"""Create, read, cancel, end and update remote Mobile SIM call requests."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from database import get_db
from models.call_log import CallLog
from models.employee import Employee
from models.followup import Followup
from models.mobile_call import MobileCallRequest, MobileDevice
from models.user import User
from routers.office_sim import get_office_sim_mapping
from schemas.followup import FollowupCreate
from schemas.mobile_call import (
    MobileCallCancelRequest,
    MobileCallEndResponse,
    MobileCallInteractionRequest,
    MobileCallRequestCreate,
    MobileCallRequestOut,
)
from services.audit import log_audit
from services.auth import get_current_user
from services.fcm_sender import BaseFCMSender, FCMResult, get_fcm_sender
from services.mobile_call_flow import (
    active_device_for_employee,
    clear_device_fcm_token,
    device_label,
    evaluate_eligibility,
    fcm_delivery_ready,
    fcm_request_data,
    get_authorized_lead,
    get_owned_request,
    request_ttl_seconds,
    resolve_customer_context,
    should_deliver_via_polling,
)
from services.mobile_call_service import (
    ACTIVE_STATUSES,
    CALL_METHOD_MOBILE_SIM,
    CALL_ORIGIN_WEB_TO_MOBILE_SIM,
    DIAL_ACTIVE_STATUSES,
    PRE_DIAL_STATUSES,
    STATUS_CALL_FAILED,
    STATUS_CANCELLED,
    STATUS_CALL_ENDED,
    STATUS_REQUEST_EXPIRED,
    STATUS_SENDING,
    audit_mobile_call,
    device_capabilities,
    device_supports_polling,
    expire_due_requests,
    expire_request_if_needed,
    publish_request,
    record_status,
    serialize_request,
)
from services.mobile_device_tokens import decrypt_fcm_token
from utils.timezone import get_ist_now

router = APIRouter()


def _require_employee(user: User, db: Session) -> Employee:
    employee = db.query(Employee).filter(Employee.user_id == user.id).first()
    if employee is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No employee profile is linked to this account.",
        )
    return employee


def _send_cancel_hint(
    db: Session,
    sender: BaseFCMSender,
    request: MobileCallRequest,
    now: datetime,
) -> bool:
    device = None
    if request.mobile_device_pk:
        device = db.get(MobileDevice, request.mobile_device_pk)
    if device is None and request.device_id:
        device = (
            db.query(MobileDevice)
            .filter(MobileDevice.device_id == request.device_id)
            .first()
        )
    if device is None or not device.is_active:
        return False
    token = decrypt_fcm_token(device.fcm_token_encrypted)
    if not token:
        return False
    if not sender.is_configured:
        return False
    try:
        result = sender.send_data_message(
            token=token,
            data={
                "type": "MOBILE_CALL_CANCEL",
                "request_id": request.request_id,
            },
            ttl_seconds=30,
            priority="HIGH",
        )
    except Exception:
        return False
    if result.accepted:
        return True
    if result.invalid_token:
        clear_device_fcm_token(
            device, error="FCM token rejected while cancelling a call request", now=now
        )
        db.commit()
    return False


@router.post(
    "/requests",
    response_model=MobileCallRequestOut,
    status_code=status.HTTP_201_CREATED,
)
def create_mobile_call_request(
    body: MobileCallRequestCreate,
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    sender: BaseFCMSender = Depends(get_fcm_sender),
):
    """Create an idempotent remote call request and dispatch it via FCM.

    Pre-flight failures (offline device, SIM not configured, device busy,
    missing Firebase config, etc.) are persisted and returned as a request with
    a clear failure code/message so the web popup can explain exactly what
    happened. Only validated/unexpired mobile callbacks can move a request to
    DIALLING/CONNECTED.
    """
    employee = _require_employee(current_user, db)
    now = get_ist_now()
    expire_due_requests(db, employee_id=employee.id, now=now)

    requested_id = (body.request_id or "").strip() or None
    if requested_id is not None and len(requested_id) > 80:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="request_id must be 80 characters or fewer.",
        )
    if requested_id:
        existing = (
            db.query(MobileCallRequest)
            .filter(MobileCallRequest.request_id == requested_id)
            .first()
        )
        if existing is not None:
            if int(existing.employee_id) != int(employee.id) or (
                existing.user_id is not None
                and int(existing.user_id) != int(current_user.id)
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="This request ID is already in use.",
                )
            expire_request_if_needed(db, existing, now=now)
            db.refresh(existing)
            response.status_code = status.HTTP_200_OK
            return serialize_request(existing)

    customer = resolve_customer_context(
        db,
        current_user,
        lead_id=body.lead_id,
        customer_poc_id=body.customer_poc_id,
        customer_phone=body.customer_phone,
        customer_name=body.customer_name,
    )
    if customer["customer_phone"] is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Enter a valid customer phone number (7 to 15 digits, digits "
                "and optional +, spaces, hyphens or brackets)."
            ),
        )

    device: Optional[MobileDevice] = None
    if body.device_id:
        device = (
            db.query(MobileDevice)
            .filter(MobileDevice.device_id == str(body.device_id).strip())
            .first()
        )
        if device is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Selected Android device is not registered.",
            )
        if int(device.employee_id) != int(employee.id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: this device belongs to another employee.",
            )
    else:
        device = active_device_for_employee(db, employee.id)

    mapping = get_office_sim_mapping(db, employee.id)
    failure = evaluate_eligibility(
        db,
        employee_id=employee.id,
        device=device,
        mapping=mapping,
        fcm_configured=bool(sender.is_configured),
        now=now,
        check_conflict=True,
    )

    request_id = requested_id or f"mcr_{uuid.uuid4().hex}"
    expires_at = now + timedelta(seconds=request_ttl_seconds())
    caps = device_capabilities(device)
    request = MobileCallRequest(
        request_id=request_id,
        employee_id=employee.id,
        user_id=current_user.id,
        device_id=device.device_id if device is not None else None,
        mobile_device_pk=device.id if device is not None else None,
        device_label=device_label(device),
        device_can_end_call=(
            bool(caps.get("can_end_call"))
            and fcm_delivery_ready(device, bool(sender.is_configured))
        ),
        lead_id=customer["lead_id"],
        customer_poc_id=customer["customer_poc_id"],
        lead_name=customer["lead_name"],
        customer_name=customer["customer_name"],
        customer_phone=customer["customer_phone"],
        employee_name=employee.name,
        calling_method=CALL_METHOD_MOBILE_SIM,
        call_origin=CALL_ORIGIN_WEB_TO_MOBILE_SIM,
        office_sim_subscription_id=(
            mapping.subscription_id if mapping is not None else None
        ),
        office_sim_account_id=(
            mapping.phone_account_id if mapping is not None else None
        ),
        office_sim_account_component=(
            mapping.phone_account_component if mapping is not None else None
        ),
        office_sim_slot=mapping.sim_slot if mapping is not None else None,
        office_sim_carrier=mapping.carrier_name if mapping is not None else None,
        office_sim_label=mapping.display_name if mapping is not None else None,
        office_sim_phone_number=(
            mapping.phone_number if mapping is not None else None
        ),
        office_sim_fingerprint=(
            mapping.sim_fingerprint if mapping is not None else None
        ),
        notes=(body.notes.strip() or None) if body.notes is not None else None,
        expires_at=expires_at,
        created_at=now,
        updated_at=now,
    )
    record_status(request, STATUS_SENDING, now=now)
    db.add(request)
    db.commit()
    db.refresh(request)

    audit_mobile_call(
        db,
        request,
        "MOBILE_CALL_REQUESTED",
        (
            f"Remote call requested by {current_user.username} to "
            f"{request.customer_phone} via device {request.device_id or '-'} "
            f"and Office SIM {request.office_sim_label or request.office_sim_phone_number or '-'}."
        ),
        user_id=current_user.id,
        username=current_user.username,
    )

    if failure is not None:
        fail_status, failure_code, failure_message = failure
        record_status(
            request,
            fail_status,
            failure_code=failure_code,
            failure_message=failure_message,
            now=now,
        )
        db.commit()
        db.refresh(request)
        publish_request(request)
        audit_mobile_call(
            db,
            request,
            "MOBILE_CALL_REQUEST_BLOCKED",
            f"Remote call request {request_id} blocked: {failure_code} - {failure_message}",
            user_id=current_user.id,
            username=current_user.username,
        )
        return serialize_request(request)

    # Status SENDING is emitted before dispatch so multiple tabs/popup
    # viewers see the request immediately. This is only "Sending call request",
    # never a claim that the device received the push.
    publish_request(request, "sending")

    if should_deliver_via_polling(device, bool(sender.is_configured)):
        # Polling-capable devices without usable FCM receive the request on
        # their next authenticated heartbeat. Keep SENDING until the device
        # confirms receipt; never claim delivery from queueing alone.
        audit_mobile_call(
            db,
            request,
            "MOBILE_CALL_REQUEST_QUEUED_POLLING",
            (
                f"Remote call request {request_id} queued for background "
                f"polling delivery on device {device.device_id if device else '-'} "
                "(FCM unavailable on this device/server)."
            ),
            user_id=current_user.id,
            username=current_user.username,
        )
        return serialize_request(request)

    token = decrypt_fcm_token(device.fcm_token_encrypted)
    if not token:
        if device_supports_polling(device):
            clear_device_fcm_token(
                device, error="Stored FCM token could not be decrypted", now=now
            )
            db.commit()
            db.refresh(request)
            audit_mobile_call(
                db,
                request,
                "MOBILE_CALL_REQUEST_FCM_FALLBACK_POLLING",
                (
                    f"Remote call request {request_id} fell back to background "
                    "polling: stored FCM token could not be decrypted."
                ),
                user_id=current_user.id,
                username=current_user.username,
            )
            return serialize_request(request)
        clear_device_fcm_token(
            device, error="Stored FCM token could not be decrypted", now=now
        )
        request.fcm_attempts = int(request.fcm_attempts or 0) + 1
        request.fcm_error_code = "FCM_TOKEN_INVALID"
        request.fcm_error_message = "Stored FCM token could not be decrypted."
        record_status(
            request,
            STATUS_CALL_FAILED,
            failure_code="FCM_TOKEN_INVALID",
            failure_message=(
                "Push registration on the registered Android device is invalid. "
                "Open the mobile app, sign in again and allow notifications."
            ),
            now=now,
        )
        db.commit()
        db.refresh(request)
        publish_request(request)
        audit_mobile_call(
            db,
            request,
            "MOBILE_CALL_REQUEST_FAILED",
            f"Remote call request {request_id} failed: FCM_TOKEN_INVALID",
            user_id=current_user.id,
            username=current_user.username,
        )
        return serialize_request(request)

    request.fcm_attempts = int(request.fcm_attempts or 0) + 1
    now = get_ist_now()
    remaining = max(1, int((request.expires_at - now).total_seconds()))
    try:
        result = sender.send_data_message(
            token=token,
            data=fcm_request_data(request, now),
            ttl_seconds=remaining,
            priority="HIGH",
        )
    except Exception as exc:
        result = FCMResult(
            accepted=False,
            error_code="FCM_SEND_FAILED",
            error_message=f"Firebase Cloud Messaging send error: {exc}",
            retryable=True,
        )

    if result.accepted:
        request.fcm_message_id = (result.message_id or "")[:255] or None
        request.fcm_sent_at = get_ist_now()
        request.fcm_error_code = None
        request.fcm_error_message = None
        db.commit()
        db.refresh(request)
        publish_request(request, "sending")
        return serialize_request(request)

    request.fcm_error_code = (result.error_code or "FCM_SEND_FAILED")[:80]
    request.fcm_error_message = (result.error_message or "")[:2000] or None
    if device_supports_polling(device):
        if result.invalid_token:
            clear_device_fcm_token(
                device,
                error=result.error_message or "FCM rejected the registration token",
                now=now,
            )
        db.commit()
        db.refresh(request)
        publish_request(request, "sending")
        audit_mobile_call(
            db,
            request,
            "MOBILE_CALL_REQUEST_FCM_FALLBACK_POLLING",
            (
                f"Remote call request {request_id} fell back to background "
                f"polling after FCM failure: {request.fcm_error_code} "
                f"({result.error_code})"
            ),
            user_id=current_user.id,
            username=current_user.username,
        )
        if result.invalid_token:
            log_audit(
                db=db,
                user_id=current_user.id,
                username=current_user.username,
                action="MOBILE_DEVICE_TOKEN_INVALID",
                entity_type="MOBILE_DEVICE",
                entity_id=device.device_id if device else None,
                details="FCM rejected the stored registration token; token cleared. Request queued for polling.",
            )
        return serialize_request(request)

    if (result.error_code or "") == "FCM_NOT_CONFIGURED" or not sender.is_configured:
        failure_code = "FCM_NOT_CONFIGURED"
        failure_message = (
            "Remote calling is not configured on the server (Firebase Cloud "
            "Messaging is unavailable). No call was placed."
        )
    elif result.invalid_token:
        failure_code = "FCM_TOKEN_INVALID"
        failure_message = (
            "Push registration on the registered Android device has expired or "
            "is invalid. Open the mobile app, sign in again and allow notifications."
        )
        clear_device_fcm_token(
            device,
            error=result.error_message or "FCM rejected the registration token",
            now=now,
        )
    else:
        failure_code = "FCM_SEND_FAILED"
        failure_message = (
            "Could not send the call request to Firebase Cloud Messaging. Check "
            "the server's internet connection and Firebase settings, then try again."
        )
    record_status(
        request,
        STATUS_CALL_FAILED,
        failure_code=failure_code,
        failure_message=failure_message,
        now=now,
    )
    db.commit()
    db.refresh(request)
    publish_request(request)
    audit_mobile_call(
        db,
        request,
        "MOBILE_CALL_REQUEST_FAILED",
        f"Remote call request {request_id} failed: {failure_code} ({result.error_code})",
        user_id=current_user.id,
        username=current_user.username,
    )
    if result.invalid_token:
        log_audit(
            db=db,
            user_id=current_user.id,
            username=current_user.username,
            action="MOBILE_DEVICE_TOKEN_INVALID",
            entity_type="MOBILE_DEVICE",
            entity_id=device.device_id if device else None,
            details="FCM rejected the stored registration token; token cleared.",
        )
    return serialize_request(request)


@router.get("/requests", response_model=list[MobileCallRequestOut])
def list_mobile_call_requests(
    limit: int = Query(default=20, ge=1, le=100),
    active_only: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    employee = _require_employee(current_user, db)
    now = get_ist_now()
    expire_due_requests(db, employee_id=employee.id, now=now)
    query = db.query(MobileCallRequest).filter(
        MobileCallRequest.employee_id == employee.id
    )
    if current_user.id is not None:
        query = query.filter(
            (MobileCallRequest.user_id == current_user.id)
            | (MobileCallRequest.user_id.is_(None))
        )
    if active_only:
        query = query.filter(MobileCallRequest.status.in_(list(ACTIVE_STATUSES)))
    rows = (
        query.order_by(MobileCallRequest.created_at.desc(), MobileCallRequest.id.desc())
        .limit(limit)
        .all()
    )
    return [serialize_request(row) for row in rows]


@router.get("/requests/{request_id}", response_model=MobileCallRequestOut)
def get_mobile_call_request(
    request_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    employee = _require_employee(current_user, db)
    request = get_owned_request(
        db, request_id, employee.id, current_user.id, expire=True
    )
    db.refresh(request)
    return serialize_request(request)


@router.post("/requests/{request_id}/cancel", response_model=MobileCallRequestOut)
def cancel_mobile_call_request(
    request_id: str,
    body: Optional[MobileCallCancelRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    sender: BaseFCMSender = Depends(get_fcm_sender),
):
    employee = _require_employee(current_user, db)
    request = get_owned_request(
        db, request_id, employee.id, current_user.id, expire=True
    )
    db.refresh(request)
    current_status = str(request.status or "").upper()
    if current_status == STATUS_CANCELLED:
        return serialize_request(request)
    if current_status == STATUS_REQUEST_EXPIRED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This call request has already expired. No call was placed.",
        )
    if current_status not in PRE_DIAL_STATUSES:
        if current_status in DIAL_ACTIVE_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "The call is already in progress and cannot be cancelled as "
                    "a pending request. End it on the phone, or use End Call if supported."
                ),
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"This call request is already finished ({current_status}).",
        )

    now = get_ist_now()
    reason = ""
    if body is not None and body.reason:
        reason = body.reason.strip()
    message = reason or "Call request cancelled from the web before dialling."
    record_status(
        request,
        STATUS_CANCELLED,
        failure_code="CANCELLED_BY_EMPLOYEE",
        failure_message=message,
        now=now,
        extra={"cancelled_at": now, "ended_at": now},
    )
    request.updated_at = now
    db.commit()
    db.refresh(request)
    publish_request(request, "cancelled")
    audit_mobile_call(
        db,
        request,
        "MOBILE_CALL_CANCELLED",
        f"Remote call request {request.request_id} cancelled by {current_user.username}: {message}",
        user_id=current_user.id,
        username=current_user.username,
    )
    sent = _send_cancel_hint(db, sender, request, now)
    if sent:
        request.cancel_fcm_sent_at = now
        db.commit()
        db.refresh(request)
    return serialize_request(request)


@router.post("/requests/{request_id}/end", response_model=MobileCallEndResponse)
def end_mobile_call_request(
    request_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    sender: BaseFCMSender = Depends(get_fcm_sender),
):
    """Request the Android device to end an active call when it supports it."""
    employee = _require_employee(current_user, db)
    request = get_owned_request(
        db, request_id, employee.id, current_user.id, expire=True
    )
    db.refresh(request)
    current_status = str(request.status or "").upper()
    if current_status not in DIAL_ACTIVE_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only a call that is currently dialling or connected can be ended from the web.",
        )

    device = None
    if request.mobile_device_pk:
        device = db.get(MobileDevice, request.mobile_device_pk)
    if device is None and request.device_id:
        device = (
            db.query(MobileDevice)
            .filter(MobileDevice.device_id == request.device_id)
            .first()
        )
    if device is None or int(device.employee_id) != int(employee.id) or not device.is_active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The registered device is no longer active. End the call on the phone.",
        )
    live_supported = bool(device_capabilities(device).get("can_end_call"))
    if not live_supported:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "This Android device/version does not allow the web to end the "
                "call. End the call on the phone."
            ),
        )
    token = decrypt_fcm_token(device.fcm_token_encrypted)
    if not token or not device.push_enabled or not device.fcm_token_valid:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Push notifications are unavailable on the device, so the end "
                "command cannot be delivered. End the call on the phone."
            ),
        )
    if not sender.is_configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Firebase Cloud Messaging is not configured on the server; the "
                "end command cannot be delivered. End the call on the phone."
            ),
        )
    now = get_ist_now()
    try:
        result = sender.send_data_message(
            token=token,
            data={
                "type": "MOBILE_CALL_END",
                "request_id": request.request_id,
            },
            ttl_seconds=30,
            priority="HIGH",
        )
    except Exception as exc:
        result = FCMResult(
            accepted=False,
            error_code="FCM_SEND_FAILED",
            error_message=str(exc),
            retryable=True,
        )
    if not result.accepted:
        if result.invalid_token:
            clear_device_fcm_token(
                device,
                error=result.error_message or "FCM rejected token during end call",
                now=now,
            )
            db.commit()
            log_audit(
                db=db,
                user_id=current_user.id,
                username=current_user.username,
                action="MOBILE_DEVICE_TOKEN_INVALID",
                entity_type="MOBILE_DEVICE",
                entity_id=device.device_id,
                details="FCM rejected the stored token while sending END_CALL; token cleared.",
            )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                "Could not deliver the end-call command to the device. "
                "End the call on the phone."
            ),
        )
    request.end_requested_at = now
    request.updated_at = now
    db.commit()
    db.refresh(request)
    audit_mobile_call(
        db,
        request,
        "MOBILE_CALL_END_REQUESTED",
        f"End-call command sent to device for request {request.request_id} by {current_user.username}.",
        user_id=current_user.id,
        username=current_user.username,
    )
    payload = serialize_request(request)
    payload["end_command_dispatched"] = True
    return {
        "request": payload,
        "end_command_dispatched": True,
        "message": "End-call command sent to the device.",
    }


@router.post("/requests/{request_id}/interaction", response_model=MobileCallRequestOut)
def update_mobile_call_interaction(
    request_id: str,
    body: MobileCallInteractionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Save call notes and optionally schedule a follow-up for a request/call."""
    employee = _require_employee(current_user, db)
    request = get_owned_request(
        db, request_id, employee.id, current_user.id, expire=True
    )
    db.refresh(request)

    if request.lead_id is not None:
        # Re-validate lead access on every interaction; the lead could have been
        # reassigned since the request was created.
        get_authorized_lead(int(request.lead_id), db, current_user)

    if body.notes is not None:
        clean_notes = body.notes.strip() or None
        request.notes = clean_notes
        if request.call_log_id:
            call_log = db.query(CallLog).filter(CallLog.id == request.call_log_id).first()
            if call_log is not None:
                call_log.notes = clean_notes
        db.commit()
        db.refresh(request)

    followup_id = request.followup_id
    followup_created = False
    if body.schedule_followup:
        existing_followup = (
            db.query(Followup).filter(Followup.id == followup_id).first()
            if followup_id
            else None
        )
        if existing_followup is not None:
            followup_id = existing_followup.id
        else:
            if request.lead_id is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="A linked lead is required to schedule a follow-up.",
                )
            if body.followup_date is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Select a follow-up date.",
                )
            from routers.followups import create_followup

            followup_in = FollowupCreate(
                lead_id=request.lead_id,
                call_id=request.call_log_id,
                followup_date=body.followup_date,
                followup_time=body.followup_time or "10:00 AM",
                notes=(
                    body.followup_notes
                    if body.followup_notes is not None
                    else request.notes
                ),
                priority=body.priority or "MEDIUM",
                followup_type=body.followup_type or "CALL",
            )
            created = create_followup(
                f_in=followup_in, db=db, current_user=current_user
            )
            followup_id = created.id
            followup_created = True
    if followup_id != request.followup_id:
        request.followup_id = followup_id
        request.updated_at = get_ist_now()
        db.commit()
        db.refresh(request)

    publish_request(request, "interaction_updated")
    audit_mobile_call(
        db,
        request,
        "MOBILE_CALL_INTERACTION_UPDATED",
        (
            f"Interaction updated for request {request.request_id}: notes_saved="
            f"{body.notes is not None}, followup_created={followup_created}, "
            f"followup_id={followup_id}."
        ),
        user_id=current_user.id,
        username=current_user.username,
    )
    return serialize_request(request)
