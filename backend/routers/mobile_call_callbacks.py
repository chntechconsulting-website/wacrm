"""Device-confirmed callbacks for remote Mobile SIM call requests.

Every transition here is driven by an authenticated mobile client and backed by
real device/Android evidence. Backend never marks a call connected from FCM
acceptance alone; CONNECTED requires Android call-log evidence (positive talk
duration), and final history is written through the existing
``IVRService.log_manual_call`` dedupe path.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from database import get_db
from integrations.ivr.service import IVRService, mobile_call_ingestion_lock
from models.employee import Employee
from models.followup import Followup
from models.mobile_call import MobileCallRequest, MobileDevice
from models.user import User
from routers.office_sim import (
    STATUS_VERIFIED,
    get_office_sim_mapping,
    sim_identity_matches,
)
from schemas.mobile_call import (
    MobileCallDeviceCallbackResponse,
    MobileCallReceivedRequest,
    MobileCallResultRequest,
    MobileCallStatusEventRequest,
)
from services.auth import get_current_user
from services.mobile_call_flow import (
    expires_in_seconds,
    get_callback_request,
    get_owned_device,
    has_active_request_conflict,
    mapping_matches_request_snapshot,
    result_sim_matches_request,
)
from services.mobile_call_service import (
    CALL_ORIGIN_WEB_TO_MOBILE_SIM,
    DIAL_ACTIVE_STATUSES,
    PRE_DIAL_STATUSES,
    STATUS_CALL_ENDED,
    STATUS_CALL_FAILED,
    STATUS_CONNECTED,
    STATUS_DIALLING,
    STATUS_REQUEST_EXPIRED,
    STATUS_REQUEST_RECEIVED,
    STATUS_SENDING,
    STATUS_WAITING_CONFIRMATION,
    audit_mobile_call,
    expire_request_if_needed,
    publish_request,
    record_status,
    serialize_request,
)
from utils.timezone import IST_TIMEZONE, get_ist_now

router = APIRouter()

_RESULT_OUTCOMES = {
    "COMPLETED",
    "CONNECTED",
    "ANSWERED",
    "MISSED",
    "REJECTED",
    "NO_ANSWER",
    "BUSY",
    "FAILED",
    "CANCELLED",
}

_FAILURE_MESSAGES = {
    "MISSED": "Call was not answered.",
    "REJECTED": "Call was rejected.",
    "NO_ANSWER": "Customer did not answer the call.",
    "BUSY": "Customer's number was busy.",
    "FAILED": "The call could not be completed.",
    "CANCELLED": "Call was cancelled on the device.",
}


def _require_employee(user: User, db: Session) -> Employee:
    employee = db.query(Employee).filter(Employee.user_id == user.id).first()
    if employee is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No employee profile is linked to this account.",
        )
    return employee


def _naive_ist(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(IST_TIMEZONE).replace(tzinfo=None)
    return value


def _touch_device(device: MobileDevice, now: datetime) -> None:
    device.last_seen_at = now
    device.updated_at = now


def _callback_payload(
    request: MobileCallRequest,
    *,
    accepted: bool,
    reason: Optional[str] = None,
    message: Optional[str] = None,
    should_dial: bool = False,
    now: Optional[datetime] = None,
) -> dict:
    now = now or get_ist_now()
    return {
        "accepted": accepted,
        "reason": reason,
        "message": message,
        "should_dial": bool(should_dial),
        "request": serialize_request(request),
        "server_time": now,
        "expires_in_seconds": expires_in_seconds(request, now),
    }


def _sim_failure(
    db: Session,
    request: MobileCallRequest,
    device: MobileDevice,
    *,
    employee: Employee,
    current_user: User,
    code: str,
    message: str,
    now: datetime,
) -> dict:
    record_status(
        request,
        STATUS_CALL_FAILED,
        failure_code=code,
        failure_message=message,
        now=now,
        extra={"ended_at": now, "duration_seconds": 0},
    )
    _touch_device(device, now)
    db.commit()
    db.refresh(request)
    publish_request(request, "failed")
    audit_mobile_call(
        db,
        request,
        "MOBILE_CALL_FAILED",
        f"Remote call request {request.request_id} failed: {code} - {message}",
        user_id=current_user.id,
        username=current_user.username,
    )
    return _callback_payload(
        request,
        accepted=False,
        reason=code,
        message=message,
        should_dial=False,
        now=now,
    )


def _link_followup(db: Session, request: MobileCallRequest, call_log_id: Optional[int]) -> None:
    if not request.followup_id or not call_log_id:
        return
    followup = db.query(Followup).filter(Followup.id == request.followup_id).first()
    if followup is not None and followup.call_id is None:
        followup.call_id = call_log_id
        db.commit()


def _reload_request(db: Session, request_id: str) -> MobileCallRequest:
    db.expire_all()
    request = (
        db.query(MobileCallRequest)
        .filter(MobileCallRequest.request_id == request_id)
        .first()
    )
    if request is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Call request not found."
        )
    return request


@router.post(
    "/requests/{request_id}/received",
    response_model=MobileCallDeviceCallbackResponse,
)
def mobile_call_received(
    request_id: str,
    body: MobileCallReceivedRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Mobile acknowledges FCM receipt; optionally reports Tap-to-Call fallback."""
    employee = _require_employee(current_user, db)
    device = get_owned_device(db, employee.id, body.device_id, require_active=True)
    request = get_callback_request(db, device, request_id)
    now = get_ist_now()

    if str(request.status or "").upper() in PRE_DIAL_STATUSES:
        expire_request_if_needed(db, request, now=now)
        db.refresh(request)
    current_status = str(request.status or "").upper()

    if current_status == STATUS_SENDING:
        if body.waiting_confirmation:
            record_status(
                request,
                STATUS_WAITING_CONFIRMATION,
                now=now,
                extra={
                    "received_at": now,
                    "waiting_confirmation_at": now,
                    "failure_code": None,
                    "failure_message": None,
                },
            )
            event_name = "MOBILE_CALL_WAITING_CONFIRMATION"
            reason = "WAITING_CONFIRMATION"
            message = (
                "Android blocked automatic dialling. The device is showing a "
                "Tap to Call notification for employee confirmation."
            )
        else:
            record_status(
                request,
                STATUS_REQUEST_RECEIVED,
                now=now,
                extra={
                    "received_at": now,
                    "failure_code": None,
                    "failure_message": None,
                },
            )
            event_name = "MOBILE_CALL_RECEIVED"
            reason = "REQUEST_RECEIVED"
            message = "The mobile app received the call request."
        _touch_device(device, now)
        db.commit()
        db.refresh(request)
        publish_request(request, reason.lower())
        audit_mobile_call(
            db,
            request,
            event_name,
            f"Device {device.device_id} acknowledged request {request.request_id}"
            + (f" (fallback: {body.fallback_reason})." if body.fallback_reason else "."),
            user_id=current_user.id,
            username=current_user.username,
        )
        return _callback_payload(
            request,
            accepted=True,
            reason=reason,
            message=message,
            should_dial=(current_status == STATUS_SENDING and not body.waiting_confirmation),
            now=now,
        )

    if current_status == STATUS_REQUEST_RECEIVED:
        if body.waiting_confirmation:
            record_status(
                request,
                STATUS_WAITING_CONFIRMATION,
                now=now,
                extra={"waiting_confirmation_at": now},
            )
            _touch_device(device, now)
            db.commit()
            db.refresh(request)
            publish_request(request, "waiting_confirmation")
            audit_mobile_call(
                db,
                request,
                "MOBILE_CALL_WAITING_CONFIRMATION",
                f"Device {device.device_id} requires Tap to Call confirmation for request {request.request_id}.",
                user_id=current_user.id,
                username=current_user.username,
            )
            return _callback_payload(
                request,
                accepted=True,
                reason="WAITING_CONFIRMATION",
                message="Waiting for employee confirmation on the phone.",
                should_dial=False,
                now=now,
            )
        _touch_device(device, now)
        db.commit()
        return _callback_payload(
            request,
            accepted=True,
            reason="REQUEST_RECEIVED",
            message="Call request was already received by the device.",
            should_dial=True,
            now=now,
        )

    if current_status == STATUS_WAITING_CONFIRMATION:
        _touch_device(device, now)
        db.commit()
        return _callback_payload(
            request,
            accepted=True,
            reason="WAITING_CONFIRMATION",
            message="Waiting for employee confirmation on the phone.",
            should_dial=False,
            now=now,
        )

    if current_status in DIAL_ACTIVE_STATUSES:
        _touch_device(device, now)
        db.commit()
        return _callback_payload(
            request,
            accepted=True,
            reason=f"ALREADY_{current_status}",
            message="This call request is already active.",
            should_dial=False,
            now=now,
        )

    return _callback_payload(
        request,
        accepted=False,
        reason=current_status,
        message=request.failure_message
        or "This call request is no longer active and must not be dialled.",
        should_dial=False,
        now=now,
    )


@router.post(
    "/requests/{request_id}/status",
    response_model=MobileCallDeviceCallbackResponse,
)
def mobile_call_status_event(
    request_id: str,
    body: MobileCallStatusEventRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Authorize DIALLING or record evidence-confirmed CONNECTED state."""
    employee = _require_employee(current_user, db)
    device = get_owned_device(db, employee.id, body.device_id, require_active=True)
    request = get_callback_request(db, device, request_id)
    now = get_ist_now()
    event = str(body.status or "").strip().upper()
    if event == "DIALING":
        event = STATUS_DIALLING

    if str(request.status or "").upper() in PRE_DIAL_STATUSES:
        expire_request_if_needed(db, request, now=now)
        db.refresh(request)
    current_status = str(request.status or "").upper()

    if event == STATUS_DIALLING:
        if current_status == STATUS_DIALLING:
            attempt_id = (body.attempt_id or "").strip() or None
            if attempt_id and request.dial_attempt_id and attempt_id == request.dial_attempt_id:
                _touch_device(device, now)
                db.commit()
                return _callback_payload(
                    request,
                    accepted=True,
                    reason="IDEMPOTENT_RETRY",
                    message="Dialling already authorised for this attempt.",
                    should_dial=True,
                    now=now,
                )
            return _callback_payload(
                request,
                accepted=False,
                reason="ALREADY_DIALLING",
                message="This call request was already authorised for another dial attempt.",
                should_dial=False,
                now=now,
            )
        if current_status == STATUS_CONNECTED:
            return _callback_payload(
                request,
                accepted=False,
                reason="ALREADY_CONNECTED",
                message="This call request is already connected.",
                should_dial=False,
                now=now,
            )
        if current_status == STATUS_SENDING:
            return _callback_payload(
                request,
                accepted=False,
                reason="REQUEST_NOT_RECEIVED",
                message="Acknowledge the call request before dialling.",
                should_dial=False,
                now=now,
            )
        if current_status not in (STATUS_REQUEST_RECEIVED, STATUS_WAITING_CONFIRMATION):
            return _callback_payload(
                request,
                accepted=False,
                reason=current_status,
                message=request.failure_message
                or "This call request is expired, cancelled, failed or already finished; it must not be dialled.",
                should_dial=False,
                now=now,
            )

        mapping = get_office_sim_mapping(db, employee.id)
        if mapping is None or str(mapping.status or "").upper() != STATUS_VERIFIED:
            code = (
                "OFFICE_SIM_NOT_CONFIGURED"
                if mapping is None
                else "OFFICE_SIM_UNVERIFIED"
            )
            message = (
                "No Office SIM is configured. Call was not allowed."
                if mapping is None
                else "The Office SIM requires verification on this device. Call was not allowed."
            )
            return _sim_failure(
                db,
                request,
                device,
                employee=employee,
                current_user=current_user,
                code=code,
                message=message,
                now=now,
            )
        if not mapping_matches_request_snapshot(request, mapping):
            return _sim_failure(
                db,
                request,
                device,
                employee=employee,
                current_user=current_user,
                code="OFFICE_SIM_CHANGED",
                message=(
                    "The configured Office SIM changed after this request was "
                    "created. Start a new call request."
                ),
                now=now,
            )

        sim_account = (body.sim_account_id or "").strip() or None
        sim_sub = body.sim_subscription_id
        if not sim_account and sim_sub is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    "Dialling confirmation must include the actual Android SIM "
                    "identity (subscription id or phone-account token)."
                ),
            )
        if not sim_identity_matches(mapping, sim_account, sim_sub):
            return _sim_failure(
                db,
                request,
                device,
                employee=employee,
                current_user=current_user,
                code="OFFICE_SIM_MISMATCH",
                message=(
                    "The SIM selected on the phone is not the registered Office "
                    "SIM. The call was blocked and was not placed."
                ),
                now=now,
            )

        conflict = has_active_request_conflict(
            db,
            employee.id,
            device.device_id,
            exclude_request_id=request.request_id,
            now=now,
        )
        if conflict is not None:
            return _sim_failure(
                db,
                request,
                device,
                employee=employee,
                current_user=current_user,
                code="DEVICE_BUSY",
                message=(
                    "The registered Android device is already handling another "
                    "call or call request. The call was not placed."
                ),
                now=now,
            )
        if str(device.call_state or "").upper() in ("RINGING", "OFFHOOK"):
            return _sim_failure(
                db,
                request,
                device,
                employee=employee,
                current_user=current_user,
                code="DEVICE_BUSY",
                message=(
                    "The registered Android device is already on a call. "
                    "The call was not placed."
                ),
                now=now,
            )

        attempt_id = (body.attempt_id or "").strip() or f"att_{uuid.uuid4().hex[:16]}"
        native_ref = (body.native_call_reference or "").strip() or None
        actual_account = sim_account or (
            f"subId:{sim_sub}" if sim_sub is not None else None
        )
        sim_label = (
            (body.sim_label or "").strip()
            or mapping.display_name
            or mapping.carrier_name
        )
        sim_slot = body.sim_slot if body.sim_slot is not None else mapping.sim_slot
        sim_phone = (body.sim_phone_number or "").strip() or mapping.phone_number

        device_pk = device.id
        try:
            with mobile_call_ingestion_lock(db, employee.id):
                call_log = IVRService.log_manual_call(
                    db=db,
                    lead_id=request.lead_id,
                    customer_poc_id=request.customer_poc_id,
                    current_employee_id=employee.id,
                    customer_phone=request.customer_phone,
                    employee_phone=employee.phone,
                    # Existing mobile-call attempt status spelling in CallLog.
                    call_status="DIALING",
                    duration_seconds=0,
                    notes=request.notes,
                    client_call_id=request.request_id,
                    call_direction="OUTBOUND",
                    started_at=now,
                    call_source="MOBILE_SIM",
                    sim_account_id=actual_account,
                    sim_subscription_id=sim_sub,
                    sim_label=sim_label,
                    sim_slot=sim_slot,
                    sim_phone_number=sim_phone,
                    native_call_reference=native_ref,
                    call_origin=CALL_ORIGIN_WEB_TO_MOBILE_SIM,
                    remote_call_request_id=request.request_id,
                )
        except ValueError as exc:
            db.rollback()
            request = _reload_request(db, request_id)
            error_device = db.get(MobileDevice, device_pk) or device
            return _sim_failure(
                db,
                request,
                error_device,
                employee=employee,
                current_user=current_user,
                code="CALL_LOG_CONFLICT",
                message=f"Could not create the call history record: {exc}",
                now=now,
            )

        call_log_id = call_log.id
        request = _reload_request(db, request_id)
        device = db.get(MobileDevice, device_pk) or device
        record_status(
            request,
            STATUS_DIALLING,
            now=now,
            extra={
                "dialing_at": now,
                "dial_attempt_id": attempt_id,
                "received_at": request.received_at or now,
                "native_call_reference": native_ref or request.native_call_reference,
                "sim_account_id": actual_account,
                "sim_subscription_id": sim_sub,
                "sim_label": sim_label,
                "sim_slot": sim_slot,
                "sim_phone_number": sim_phone,
                "call_log_id": call_log_id,
                "failure_code": None,
                "failure_message": None,
            },
        )
        _touch_device(device, now)
        db.commit()
        db.refresh(request)
        publish_request(request, "dialling")
        audit_mobile_call(
            db,
            request,
            "MOBILE_CALL_DIALLING",
            (
                f"Device {device.device_id} authorised to dial request "
                f"{request.request_id} using Office SIM {sim_label or '-'} "
                f"({actual_account or '-'}, subId={sim_sub if sim_sub is not None else '-'})."
            ),
            user_id=current_user.id,
            username=current_user.username,
        )
        return _callback_payload(
            request,
            accepted=True,
            reason="DIALLING_AUTHORIZED",
            message="Dialling authorised using the registered Office SIM.",
            should_dial=True,
            now=now,
        )

    if event == STATUS_CONNECTED:
        if current_status == STATUS_CONNECTED:
            return _callback_payload(
                request,
                accepted=True,
                reason="ALREADY_CONNECTED",
                message="Connected state was already confirmed.",
                should_dial=False,
                now=now,
            )
        if current_status != STATUS_DIALLING:
            return _callback_payload(
                request,
                accepted=False,
                reason=current_status,
                message="Connected state can only be confirmed for a dialling call.",
                should_dial=False,
                now=now,
            )
        duration = max(0, int(body.duration_seconds or 0))
        evidence = str(body.connected_evidence or "").strip().upper()
        if evidence != "ANDROID_CALL_LOG" or duration <= 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    "CONNECTED requires Android call-log evidence with positive "
                    "talk duration. Ringing/OFFHOOK state is never treated as connected."
                ),
            )
        mapping = get_office_sim_mapping(db, employee.id)
        if not result_sim_matches_request(
            request, mapping, body.sim_account_id, body.sim_subscription_id
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="SIM identity does not match the Office SIM authorised for this call.",
            )
        connected_at = _naive_ist(body.connected_at) or request.connected_at or now
        if connected_at > now:
            connected_at = now
        native_ref = (body.native_call_reference or "").strip() or request.native_call_reference
        sim_account = (body.sim_account_id or "").strip() or request.sim_account_id
        sim_sub = (
            body.sim_subscription_id
            if body.sim_subscription_id is not None
            else request.sim_subscription_id
        )
        sim_label = (body.sim_label or "").strip() or request.sim_label
        sim_slot = body.sim_slot if body.sim_slot is not None else request.sim_slot
        sim_phone = (body.sim_phone_number or "").strip() or request.sim_phone_number
        try:
            with mobile_call_ingestion_lock(db, employee.id):
                call_log = IVRService.log_manual_call(
                    db=db,
                    lead_id=request.lead_id,
                    customer_poc_id=request.customer_poc_id,
                    current_employee_id=employee.id,
                    customer_phone=request.customer_phone,
                    employee_phone=employee.phone,
                    call_status="COMPLETED",
                    duration_seconds=duration,
                    notes=request.notes,
                    client_call_id=request.request_id,
                    call_direction="OUTBOUND",
                    started_at=request.dialing_at or now,
                    answered_at=connected_at,
                    ended_at=now,
                    call_source="MOBILE_SIM",
                    sim_account_id=sim_account,
                    sim_subscription_id=sim_sub,
                    sim_label=sim_label,
                    sim_slot=sim_slot,
                    sim_phone_number=sim_phone,
                    native_call_reference=native_ref,
                    call_origin=CALL_ORIGIN_WEB_TO_MOBILE_SIM,
                    remote_call_request_id=request.request_id,
                )
        except ValueError as exc:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Could not update call history for CONNECTED state: {exc}",
            )
        call_log_id = call_log.id
        device_pk = device.id
        request = _reload_request(db, request_id)
        device = db.get(MobileDevice, device_pk) or device
        record_status(
            request,
            STATUS_CONNECTED,
            now=now,
            extra={
                "connected_at": connected_at,
                "duration_seconds": duration,
                "connected_evidence": "ANDROID_CALL_LOG",
                "native_call_reference": native_ref,
                "sim_account_id": sim_account,
                "sim_subscription_id": sim_sub,
                "sim_label": sim_label,
                "sim_slot": sim_slot,
                "sim_phone_number": sim_phone,
                "call_log_id": call_log_id,
                "failure_code": None,
                "failure_message": None,
            },
        )
        _touch_device(device, now)
        db.commit()
        db.refresh(request)
        publish_request(request, "connected")
        audit_mobile_call(
            db,
            request,
            "MOBILE_CALL_CONNECTED",
            (
                f"Device {device.device_id} confirmed Android call-log talk "
                f"duration {duration}s for request {request.request_id}."
            ),
            user_id=current_user.id,
            username=current_user.username,
        )
        return _callback_payload(
            request,
            accepted=True,
            reason="CONNECTED",
            message="Call connected (confirmed by Android call log).",
            should_dial=False,
            now=now,
        )

    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail="Unsupported status event. Use DIALLING or CONNECTED.",
    )


@router.post(
    "/requests/{request_id}/result",
    response_model=MobileCallDeviceCallbackResponse,
)
def mobile_call_result(
    request_id: str,
    body: MobileCallResultRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Finalize a remote call from Android-confirmed outcome/duration/timestamps.

    Native Android and Flutter both report the same result idempotently and may
    arrive concurrently. Hold the per-employee ingestion lock around the whole
    check+finalize and re-read inside it so only one report writes history,
    audit entries and WebSocket events.
    """
    employee = _require_employee(current_user, db)
    with mobile_call_ingestion_lock(db, employee.id):
        # End the transaction opened while loading the employee; MySQL
        # REPEATABLE READ would otherwise keep a stale pre-lock snapshot.
        db.rollback()
        return _finalize_mobile_call_result(request_id, body, db, current_user)


def _finalize_mobile_call_result(
    request_id: str,
    body: MobileCallResultRequest,
    db: Session,
    current_user: User,
):
    employee = _require_employee(current_user, db)
    device = get_owned_device(db, employee.id, body.device_id, require_active=True)
    request = get_callback_request(db, device, request_id)
    now = get_ist_now()
    outcome = str(body.call_status or "").strip().upper()
    if outcome not in _RESULT_OUTCOMES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "Unsupported call result status. Use COMPLETED, MISSED, "
                "NO_ANSWER, BUSY, REJECTED, FAILED or CANCELLED."
            ),
        )

    if str(request.status or "").upper() in PRE_DIAL_STATUSES:
        expire_request_if_needed(db, request, now=now)
        db.refresh(request)
    current_status = str(request.status or "").upper()
    duration = max(0, int(body.duration_seconds or 0))
    connected_outcome = outcome in ("COMPLETED", "CONNECTED", "ANSWERED") and duration > 0

    if current_status not in (STATUS_DIALLING, STATUS_CONNECTED):
        if current_status == STATUS_REQUEST_EXPIRED and connected_outcome:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "This call request expired before dialling was authorised. "
                    "A connected call result cannot be recorded."
                ),
            )
        if current_status in PRE_DIAL_STATUSES:
            if connected_outcome:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        "A connected call result cannot be recorded because "
                        "this request was never authorised for dialling."
                    ),
                )
            # Dialling failed before the call was authorized/placed. Record the
            # request failure, but do not create a fake call-history row.
            failure_code = (
                (body.failure_code or "").strip().upper()
                or (outcome if outcome not in ("COMPLETED", "CONNECTED", "ANSWERED") else "DIAL_FAILED")
            )[:60]
            failure_message = (
                (body.failure_message or "").strip()
                or _FAILURE_MESSAGES.get(outcome)
                or "The call could not be placed on the device."
            )
            record_status(
                request,
                STATUS_CALL_FAILED,
                failure_code=failure_code,
                failure_message=failure_message,
                now=now,
                extra={"ended_at": now, "duration_seconds": 0},
            )
            _touch_device(device, now)
            db.commit()
            db.refresh(request)
            publish_request(request, "failed")
            audit_mobile_call(
                db,
                request,
                "MOBILE_CALL_FAILED",
                f"Remote call request {request.request_id} failed before dialling: {failure_code}",
                user_id=current_user.id,
                username=current_user.username,
            )
            return _callback_payload(
                request,
                accepted=True,
                reason="CALL_FAILED",
                message=failure_message,
                should_dial=False,
                now=now,
            )
        # Already finalized (call ended/failed/cancelled/offline/expired).
        return _callback_payload(
            request,
            accepted=True,
            reason="ALREADY_FINALIZED",
            message=request.failure_message or "This call request was already finalized.",
            should_dial=False,
            now=now,
        )

    mapping = get_office_sim_mapping(db, employee.id)
    if not result_sim_matches_request(
        request, mapping, body.sim_account_id, body.sim_subscription_id
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "SIM metadata in the call result does not match the Office SIM "
                "authorised for this call."
            ),
        )

    started_at = _naive_ist(body.started_at) or request.dialing_at or now
    ended_at = _naive_ist(body.ended_at) or now
    if ended_at < started_at:
        ended_at = started_at
    native_ref = (body.native_call_reference or "").strip() or request.native_call_reference
    sim_account = (body.sim_account_id or "").strip() or request.sim_account_id
    sim_sub = (
        body.sim_subscription_id
        if body.sim_subscription_id is not None
        else request.sim_subscription_id
    )
    sim_label = (body.sim_label or "").strip() or request.sim_label
    sim_slot = body.sim_slot if body.sim_slot is not None else request.sim_slot
    sim_phone = (body.sim_phone_number or "").strip() or request.sim_phone_number

    if connected_outcome:
        answered_at = _naive_ist(body.answered_at) or request.connected_at
        if answered_at is None:
            answered_at = ended_at - timedelta(seconds=duration)
        if answered_at > ended_at:
            answered_at = ended_at
        if request.status == STATUS_DIALLING:
            record_status(
                request,
                STATUS_CONNECTED,
                now=now,
                extra={
                    "connected_at": answered_at,
                    "duration_seconds": duration,
                    "connected_evidence": "ANDROID_CALL_LOG",
                    "native_call_reference": native_ref,
                    "sim_account_id": sim_account,
                    "sim_subscription_id": sim_sub,
                    "sim_label": sim_label,
                    "sim_slot": sim_slot,
                    "sim_phone_number": sim_phone,
                    "failure_code": None,
                    "failure_message": None,
                },
            )
            _touch_device(device, now)
            db.commit()
            db.refresh(request)
            publish_request(request, "connected")
            audit_mobile_call(
                db,
                request,
                "MOBILE_CALL_CONNECTED",
                (
                    f"Device {device.device_id} reported positive Android talk "
                    f"duration {duration}s for request {request.request_id}."
                ),
                user_id=current_user.id,
                username=current_user.username,
            )
            device = db.get(MobileDevice, device.id) or device

        try:
            call_log = IVRService.log_manual_call(
                db=db,
                lead_id=request.lead_id,
                customer_poc_id=request.customer_poc_id,
                current_employee_id=employee.id,
                customer_phone=request.customer_phone,
                employee_phone=employee.phone,
                call_status="COMPLETED",
                duration_seconds=duration,
                notes=request.notes,
                client_call_id=request.request_id,
                call_direction="OUTBOUND",
                started_at=started_at,
                answered_at=answered_at,
                ended_at=ended_at,
                call_source="MOBILE_SIM",
                sim_account_id=sim_account,
                sim_subscription_id=sim_sub,
                sim_label=sim_label,
                sim_slot=sim_slot,
                sim_phone_number=sim_phone,
                native_call_reference=native_ref,
                call_origin=CALL_ORIGIN_WEB_TO_MOBILE_SIM,
                remote_call_request_id=request.request_id,
            )
        except ValueError as exc:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Could not finalize call history: {exc}",
            )

        call_log_id = call_log.id
        device_pk = device.id
        request = _reload_request(db, request_id)
        device = db.get(MobileDevice, device_pk) or device
        record_status(
            request,
            STATUS_CALL_ENDED,
            now=now,
            extra={
                "connected_at": request.connected_at or answered_at,
                "ended_at": ended_at,
                "duration_seconds": duration,
                "connected_evidence": "ANDROID_CALL_LOG",
                "native_call_reference": native_ref,
                "sim_account_id": sim_account,
                "sim_subscription_id": sim_sub,
                "sim_label": sim_label,
                "sim_slot": sim_slot,
                "sim_phone_number": sim_phone,
                "call_log_id": call_log_id,
                "failure_code": None,
                "failure_message": None,
            },
        )
        _touch_device(device, now)
        db.commit()
        _link_followup(db, request, call_log_id)
        db.refresh(request)
        publish_request(request, "call_ended")
        audit_mobile_call(
            db,
            request,
            "MOBILE_CALL_ENDED",
            (
                f"Remote call request {request.request_id} ended; call log "
                f"{call_log_id}, duration {duration}s, status COMPLETED."
            ),
            user_id=current_user.id,
            username=current_user.username,
        )
        return _callback_payload(
            request,
            accepted=True,
            reason="CALL_ENDED",
            message="Call ended and saved to call history.",
            should_dial=False,
            now=now,
        )

    # Negative / unanswered outcome with call-log evidence for a dialled call.
    log_status = (
        "COMPLETED"
        if outcome in ("COMPLETED", "CONNECTED", "ANSWERED") and duration > 0
        else outcome
    )
    if log_status in ("COMPLETED", "CONNECTED", "ANSWERED"):
        log_status = "NO_ANSWER"
    failure_code = (
        (body.failure_code or "").strip().upper()
        or (outcome if outcome not in ("COMPLETED", "CONNECTED", "ANSWERED") else "NO_ANSWER")
    )[:60]
    failure_message = (
        (body.failure_message or "").strip()
        or _FAILURE_MESSAGES.get(outcome)
        or _FAILURE_MESSAGES.get(log_status)
        or "The call was not connected."
    )
    try:
        call_log = IVRService.log_manual_call(
            db=db,
            lead_id=request.lead_id,
            customer_poc_id=request.customer_poc_id,
            current_employee_id=employee.id,
            customer_phone=request.customer_phone,
            employee_phone=employee.phone,
            call_status=log_status,
            duration_seconds=0,
            notes=request.notes,
            client_call_id=request.request_id,
            call_direction="OUTBOUND",
            started_at=started_at,
            answered_at=None,
            ended_at=ended_at,
            call_source="MOBILE_SIM",
            sim_account_id=sim_account,
            sim_subscription_id=sim_sub,
            sim_label=sim_label,
            sim_slot=sim_slot,
            sim_phone_number=sim_phone,
            native_call_reference=native_ref,
            call_origin=CALL_ORIGIN_WEB_TO_MOBILE_SIM,
            remote_call_request_id=request.request_id,
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Could not finalize call history: {exc}",
        )

    call_log_id = call_log.id
    device_pk = device.id
    request = _reload_request(db, request_id)
    device = db.get(MobileDevice, device_pk) or device
    record_status(
        request,
        STATUS_CALL_FAILED,
        failure_code=failure_code,
        failure_message=failure_message,
        now=now,
        extra={
            "ended_at": ended_at,
            "duration_seconds": 0,
            "native_call_reference": native_ref,
            "sim_account_id": sim_account,
            "sim_subscription_id": sim_sub,
            "sim_label": sim_label,
            "sim_slot": sim_slot,
            "sim_phone_number": sim_phone,
            "call_log_id": call_log_id,
            "failure_code": failure_code,
            "failure_message": failure_message,
        },
    )
    _touch_device(device, now)
    db.commit()
    _link_followup(db, request, call_log_id)
    db.refresh(request)
    publish_request(request, "failed")
    audit_mobile_call(
        db,
        request,
        "MOBILE_CALL_FAILED",
        (
            f"Remote call request {request.request_id} finalized in call log "
            f"{call_log_id} as {log_status}: {failure_code}."
        ),
        user_id=current_user.id,
        username=current_user.username,
    )
    return _callback_payload(
        request,
        accepted=True,
        reason="CALL_FAILED",
        message=failure_message,
        should_dial=False,
        now=now,
    )
