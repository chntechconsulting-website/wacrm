"""Live device-originated call events (incoming / native dialer / mobile app).

These endpoints power the live web popup for calls that start directly on the
employee's Android phone. They never create CRM call-log history rows: the
existing Android call-log sync remains the single source of history.

Every event is authenticated as the registered employee device and must come
from an active, consented device. Live states are RINGING, DIALLING, OFFHOOK
and IN_CALL; terminal states are CALL_ENDED and CALL_FAILED. CONNECTED is never
reported or inferred here, and a completed duration is only marked confirmed
when Android CallLog evidence with an exact positive talk duration is present.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from database import get_db
from models.employee import Employee
from models.mobile_call import MobileCallRequest, MobileDevice, MobileDeviceCall
from models.user import User
from routers.office_sim import get_office_sim_mapping
from schemas.mobile_call import (
    MobileDeviceCallActiveResponse,
    MobileDeviceCallAnswerResponse,
    MobileDeviceCallEventRequest,
    MobileDeviceCallEventResponse,
)
from services.audit import log_audit
from services.auth import get_current_user
from services.business_development_service import can_access_customer_department
from services.fcm_sender import BaseFCMSender, FCMResult, get_fcm_sender
from services.mobile_call_flow import (
    clear_device_fcm_token,
    device_label,
    get_authorized_lead,
    get_owned_device,
    validate_customer_phone,
)
from services.mobile_call_service import (
    CALL_METHOD_MOBILE_SIM,
    DEVICE_ALL_OUTCOMES,
    DEVICE_ALL_STATUSES,
    DEVICE_CALL_DIRECTIONS,
    DEVICE_CALL_ORIGINS,
    DEVICE_ENDED_OUTCOMES,
    DEVICE_LIVE_STATUSES,
    DEVICE_ORIGIN_CALL_ORIGIN,
    DEVICE_ORIGIN_INCOMING,
    DEVICE_STATUS_IN_CALL,
    DEVICE_STATUS_OFFHOOK,
    DEVICE_STATUS_RANK,
    DEVICE_STATUS_RINGING,
    DEVICE_TERMINAL_STATUSES,
    SIM_MATCH_UNKNOWN,
    STATUS_CALL_ENDED,
    STATUS_CALL_FAILED,
    STATUS_DIALLING,
    append_device_call_history,
    audit_mobile_device_call,
    device_sim_match_status,
    device_supports_polling,
    device_supports_web_answer_call,
    expire_stale_device_calls,
    publish_device_call,
    serialize_device_call,
)
from services.mobile_device_tokens import decrypt_fcm_token
from utils.phone import (
    find_existing_customer_by_phone,
    find_existing_lead_by_phone,
)
from utils.timezone import IST_TIMEZONE, get_ist_now

router = APIRouter()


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


def _clamped_ist(value: Optional[datetime], now: datetime) -> Optional[datetime]:
    parsed = _naive_ist(value)
    if parsed is None:
        return None
    return min(parsed, now)


def _touch_device(device: MobileDevice, now: datetime) -> None:
    # Deliberately only last_seen/updated_at: heartbeat owns call_state and
    # call_state_updated_at.
    device.last_seen_at = now
    device.updated_at = now


def _clean(value: Optional[str], limit: int) -> Optional[str]:
    text = str(value or "").strip()
    if not text:
        return None
    return text[:limit]


def _event_response(
    call: MobileDeviceCall,
    *,
    accepted: bool,
    reason: Optional[str] = None,
    message: Optional[str] = None,
    event_id: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    return {
        "accepted": accepted,
        "reason": reason,
        "message": message,
        "event_id": event_id,
        "call": serialize_device_call(call),
        "server_time": now or get_ist_now(),
    }


def _resolve_customer(
    db: Session,
    current_user: User,
    *,
    raw_phone: Optional[str],
    fallback_name: Optional[str],
) -> Dict[str, Any]:
    """Conservatively resolve a lead/customer from a device-reported number.

    Client-supplied lead/customer ids are never trusted for authorization. Only
    the reported phone number is used, and a matched lead/customer is linked
    only when the current user is allowed to access it.
    """
    phone = validate_customer_phone(raw_phone)
    lead_id: Optional[int] = None
    lead_name: Optional[str] = None
    customer_name: Optional[str] = None
    if phone:
        matched_lead = find_existing_lead_by_phone(db, phone)
        if matched_lead is not None:
            try:
                authorized = get_authorized_lead(matched_lead.id, db, current_user)
            except HTTPException:
                authorized = None
            if authorized is not None:
                lead_id = authorized.id
                lead_name = authorized.name
                customer_name = authorized.name
        if not customer_name:
            matched_customer = find_existing_customer_by_phone(db, phone)
            if matched_customer is not None:
                try:
                    accessible = can_access_customer_department(
                        matched_customer, current_user, db
                    )
                except Exception:
                    accessible = False
                if accessible:
                    customer_name = (
                        getattr(matched_customer, "contact_name", None)
                        or getattr(matched_customer, "company_name", None)
                    )
    if not customer_name and fallback_name:
        customer_name = fallback_name
    return {
        "valid_phone": phone,
        "lead_id": lead_id,
        "lead_name": lead_name,
        "customer_name": customer_name,
    }


def _apply_sim_snapshot(
    call: MobileDeviceCall, mapping, now: datetime
) -> None:
    if mapping is not None:
        call.office_sim_subscription_id = mapping.subscription_id
        call.office_sim_account_id = mapping.phone_account_id
        call.office_sim_account_component = mapping.phone_account_component
        call.office_sim_slot = mapping.sim_slot
        call.office_sim_carrier = mapping.carrier_name
        call.office_sim_label = mapping.display_name
        call.office_sim_phone_number = mapping.phone_number
        call.office_sim_fingerprint = mapping.sim_fingerprint


def _apply_reported_sim(call: MobileDeviceCall, body: MobileDeviceCallEventRequest) -> None:
    """Capture only SIM identity actually reported by Android."""
    account = _clean(body.sim_account_id, 150)
    if account is not None:
        call.sim_account_id = account
    if body.sim_subscription_id is not None:
        call.sim_subscription_id = int(body.sim_subscription_id)
    label = _clean(body.sim_label, 100)
    if label is not None:
        call.sim_label = label
    if body.sim_slot is not None:
        call.sim_slot = int(body.sim_slot)
    phone = _clean(body.sim_phone_number, 30)
    if phone is not None:
        call.sim_phone_number = phone


def _validate_terminal_payload(
    body: MobileDeviceCallEventRequest, status_value: str
) -> Dict[str, Any]:
    outcome = _clean(body.outcome, 30)
    outcome = outcome.upper() if outcome else None
    duration = max(0, int(body.duration_seconds or 0))
    accuracy = _clean(body.duration_accuracy, 20)
    accuracy = accuracy.lower() if accuracy else None
    evidence = _clean(body.evidence, 80)
    evidence = evidence.upper() if evidence else None
    failure_code = _clean(body.failure_code, 60)
    failure_message = _clean(body.failure_message, 1000)

    if status_value == STATUS_CALL_ENDED:
        if outcome not in DEVICE_ENDED_OUTCOMES:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    "CALL_ENDED requires an outcome of COMPLETED, MISSED, "
                    "REJECTED, NO_ANSWER, BUSY or CANCELLED."
                ),
            )
        if outcome == "COMPLETED":
            if duration <= 0 or accuracy != "exact" or evidence != "ANDROID_CALL_LOG":
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=(
                        "COMPLETED requires Android CallLog evidence with an "
                        "exact positive talk duration."
                    ),
                )
        else:
            duration = 0
        return {
            "outcome": outcome,
            "duration_seconds": duration,
            "duration_accuracy": accuracy,
            "evidence": evidence,
            "failure_code": failure_code,
            "failure_message": failure_message,
        }

    # CALL_FAILED
    if outcome is None:
        outcome = "FAILED"
    if outcome not in DEVICE_ALL_OUTCOMES or outcome == "COMPLETED":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "CALL_FAILED requires a non-completed outcome (defaults to "
                "FAILED)."
            ),
        )
    return {
        "outcome": outcome,
        "duration_seconds": 0,
        "duration_accuracy": None,
        "evidence": None,
        "failure_code": failure_code,
        "failure_message": failure_message,
    }


def _supersede_other_active_calls(
    db: Session,
    device: MobileDevice,
    *,
    keep_session_id: Optional[str],
    now: datetime,
    skip_call: Optional[MobileDeviceCall] = None,
) -> list:
    query = db.query(MobileDeviceCall).filter(
        MobileDeviceCall.employee_id == device.employee_id,
        MobileDeviceCall.device_id == device.device_id,
        MobileDeviceCall.status.in_(list(DEVICE_LIVE_STATUSES)),
    )
    if keep_session_id:
        query = query.filter(MobileDeviceCall.session_id != keep_session_id)
    superseded = []
    for other in query.all():
        if skip_call is not None and other is skip_call:
            continue
        append_device_call_history(
            other,
            STATUS_CALL_FAILED,
            failure_code="SUPERSEDED",
            now=now,
            extra={
                "outcome": "FAILED",
                "outcome_label": "Failed",
                "failure_message": (
                    "A newer call started on this device; this live session "
                    "was closed."
                ),
                "duration_seconds": 0,
                "duration_accuracy": None,
                "evidence": None,
                "ended_at": now,
            },
        )
        superseded.append(other)
    return superseded


@router.post(
    "/device-calls/events",
    response_model=MobileDeviceCallEventResponse,
)
def report_mobile_device_call_event(
    body: MobileDeviceCallEventRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Accept an authenticated live call state report from an Android device."""
    employee = _require_employee(current_user, db)
    device = get_owned_device(db, employee.id, body.device_id, require_active=True)
    if not device.consent_granted:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Employee consent for remote calling is not recorded on this "
                "device. Accept the consent prompt in the mobile app."
            ),
        )

    session_id = _clean(body.session_id, 100)
    if not session_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="A call session id is required.",
        )
    origin = str(body.origin or "").strip().upper()
    if origin not in DEVICE_CALL_ORIGINS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "Unsupported call origin. Use DEVICE_INCOMING, "
                "DEVICE_OUTGOING or MOBILE_APP."
            ),
        )
    direction = str(body.direction or "").strip().upper()
    if direction not in DEVICE_CALL_DIRECTIONS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unsupported call direction. Use INCOMING, OUTGOING or UNKNOWN.",
        )
    status_value = str(body.status or "").strip().upper()
    if status_value not in DEVICE_ALL_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "Unsupported device call status. Use RINGING, DIALLING, "
                "OFFHOOK, IN_CALL, CALL_ENDED or CALL_FAILED."
            ),
        )

    now = get_ist_now()
    event_id = _clean(body.event_id, 80)

    request_collision = (
        db.query(MobileCallRequest)
        .filter(MobileCallRequest.request_id == session_id)
        .first()
    )
    if request_collision is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "This session id collides with an existing remote call request. "
                "Use a device-generated session id that is not a request id."
            ),
        )

    call = (
        db.query(MobileDeviceCall)
        .filter(MobileDeviceCall.session_id == session_id)
        .first()
    )

    if call is not None:
        if (
            int(call.employee_id) != int(employee.id)
            or str(call.device_id) != str(device.device_id)
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: this call session belongs to another device.",
            )

    reported_phone = _clean(body.customer_phone, 40) or _clean(body.phone, 40)
    fallback_name = _clean(body.customer_name, 180) or _clean(body.contact_name, 180)
    mapping = get_office_sim_mapping(db, employee.id)

    # ------------------------------------------------------------------
    # Existing session updates
    # ------------------------------------------------------------------
    if call is not None:
        current_status = str(call.status or "").upper()
        if current_status in DEVICE_TERMINAL_STATUSES:
            return _event_response(
                call,
                accepted=False,
                reason="ALREADY_TERMINAL",
                message="This call session is already finalised.",
                event_id=event_id,
                now=now,
            )
        incoming_rank = DEVICE_STATUS_RANK.get(status_value, 0)
        current_rank = DEVICE_STATUS_RANK.get(current_status, 0)
        if status_value not in DEVICE_TERMINAL_STATUSES and incoming_rank < current_rank:
            return _event_response(
                call,
                accepted=False,
                reason="STALE_EVENT",
                message=(
                    f"Event status {status_value} is older than the current "
                    f"status {current_status}."
                ),
                event_id=event_id,
                now=now,
            )

        terminal_info: Optional[Dict[str, Any]] = None
        if status_value in DEVICE_TERMINAL_STATUSES:
            terminal_info = _validate_terminal_payload(body, status_value)
        else:
            # Out-of-order late fatal/outcome fields are ignored for live states.
            terminal_info = {
                "outcome": None,
                "duration_seconds": 0,
                "duration_accuracy": None,
                "evidence": None,
                "failure_code": None,
                "failure_message": None,
            }

        # Merge reported metadata conservatively (never blank existing values).
        if reported_phone:
            call.customer_phone = reported_phone
            if call.customer_name is None or call.lead_id is None:
                resolved = _resolve_customer(
                    db,
                    current_user,
                    raw_phone=reported_phone,
                    fallback_name=fallback_name,
                )
                call.lead_id = resolved["lead_id"]
                call.lead_name = resolved["lead_name"]
                call.customer_name = resolved["customer_name"]
        elif fallback_name and not call.customer_name:
            call.customer_name = fallback_name
        _apply_reported_sim(call, body)
        call.sim_match_status = device_sim_match_status(
            mapping, call.sim_account_id, call.sim_subscription_id
        )
        native_ref = _clean(body.native_call_reference, 100)
        if native_ref:
            call.native_call_reference = native_ref

        # Timestamps (server-clamped, never in the future).
        if call.started_at is None:
            call.started_at = _clamped_ist(body.started_at, now) or call.created_at or now
        if body.started_at is not None and call.started_at is None:
            call.started_at = _clamped_ist(body.started_at, now)
        ringing_at = _clamped_ist(body.ringing_at, now)
        if ringing_at is not None:
            call.ringing_at = ringing_at
        elif status_value == DEVICE_STATUS_RINGING and call.ringing_at is None:
            call.ringing_at = now
        dialing_at = _clamped_ist(body.dialing_at, now)
        if dialing_at is not None:
            call.dialing_at = dialing_at
        elif status_value == STATUS_DIALLING and call.dialing_at is None:
            call.dialing_at = now
        offhook_at = _clamped_ist(body.offhook_at, now)
        if offhook_at is not None:
            call.offhook_at = offhook_at
        elif status_value in (DEVICE_STATUS_OFFHOOK, DEVICE_STATUS_IN_CALL) and call.offhook_at is None:
            call.offhook_at = now
        answered_at = _clamped_ist(body.answered_at, now)
        if answered_at is not None:
            call.answered_at = answered_at
        elif status_value == DEVICE_STATUS_IN_CALL and call.answered_at is None:
            call.answered_at = call.offhook_at or now

        status_changed = current_status != status_value
        if status_value in DEVICE_TERMINAL_STATUSES:
            ended_at = _clamped_ist(body.ended_at, now) or now
            if (
                terminal_info["outcome"] == "COMPLETED"
                and call.answered_at is None
                and call.offhook_at is not None
            ):
                call.answered_at = call.offhook_at
            extra = {
                "outcome": terminal_info["outcome"],
                "duration_seconds": terminal_info["duration_seconds"],
                "duration_accuracy": terminal_info["duration_accuracy"],
                "evidence": terminal_info["evidence"],
                "failure_message": terminal_info["failure_message"],
                "ended_at": ended_at,
            }
            append_device_call_history(
                call,
                status_value,
                failure_code=terminal_info["failure_code"],
                now=now,
                extra=extra,
            )
            if terminal_info["failure_message"] is None and status_value == STATUS_CALL_FAILED:
                call.failure_message = "The call could not be completed on the device."
            if terminal_info["failure_code"] is None and status_value == STATUS_CALL_FAILED:
                call.failure_code = "CALL_FAILED_ON_DEVICE"
        else:
            call.outcome = None
            call.duration_seconds = 0
            call.duration_accuracy = None
            call.evidence = None
            call.failure_code = None
            call.failure_message = None
            if status_changed:
                append_device_call_history(call, status_value, now=now)
            else:
                call.last_event_at = now
                call.updated_at = now
        call.last_event_id = event_id or call.last_event_id

        _touch_device(device, now)
        db.commit()
        db.refresh(call)

        publish_device_call(call, status_value.lower())
        if status_value in DEVICE_TERMINAL_STATUSES:
            action = (
                "MOBILE_DEVICE_CALL_ENDED"
                if status_value == STATUS_CALL_ENDED
                else "MOBILE_DEVICE_CALL_FAILED"
            )
            detail = (
                f"Device {device.device_id} live call session {call.session_id} "
                f"({origin}) ended with status {status_value}, outcome "
                f"{call.outcome}, duration {call.duration_seconds}s."
            )
            if call.failure_code:
                detail += f" failure_code={call.failure_code}."
            audit_mobile_device_call(
                db,
                call,
                action,
                detail,
                user_id=current_user.id,
                username=current_user.username,
            )
        return _event_response(
            call,
            accepted=True,
            reason=status_value,
            message="Device call state recorded.",
            event_id=event_id,
            now=now,
        )

    # ------------------------------------------------------------------
    # New session
    # ------------------------------------------------------------------
    if status_value in DEVICE_TERMINAL_STATUSES:
        terminal_info = _validate_terminal_payload(body, status_value)
    else:
        terminal_info = {
            "outcome": None,
            "duration_seconds": 0,
            "duration_accuracy": None,
            "evidence": None,
            "failure_code": None,
            "failure_message": None,
        }

    resolved = _resolve_customer(
        db,
        current_user,
        raw_phone=reported_phone,
        fallback_name=fallback_name,
    )

    call = MobileDeviceCall(
        session_id=session_id,
        employee_id=employee.id,
        user_id=current_user.id,
        device_id=device.device_id,
        mobile_device_pk=device.id,
        device_label=device_label(device),
        origin=origin,
        direction=direction,
        call_origin=DEVICE_ORIGIN_CALL_ORIGIN.get(origin, "Mobile call"),
        calling_method=CALL_METHOD_MOBILE_SIM,
        employee_name=employee.name,
        lead_id=resolved["lead_id"],
        lead_name=resolved["lead_name"],
        customer_name=resolved["customer_name"],
        customer_phone=reported_phone,
        started_at=_clamped_ist(body.started_at, now) or now,
        ringing_at=None,
        dialing_at=None,
        offhook_at=None,
        answered_at=None,
        ended_at=None,
        outcome=None,
        duration_seconds=0,
        duration_accuracy=None,
        evidence=None,
        failure_code=None,
        failure_message=None,
        sim_match_status=SIM_MATCH_UNKNOWN,
        last_event_at=now,
        last_event_id=event_id,
    )
    _apply_sim_snapshot(call, mapping, now)
    _apply_reported_sim(call, body)
    call.sim_match_status = device_sim_match_status(
        mapping, call.sim_account_id, call.sim_subscription_id
    )
    native_ref = _clean(body.native_call_reference, 100)
    if native_ref:
        call.native_call_reference = native_ref

    ringing_at = _clamped_ist(body.ringing_at, now)
    if ringing_at is not None:
        call.ringing_at = ringing_at
    elif status_value == DEVICE_STATUS_RINGING:
        call.ringing_at = now
    dialing_at = _clamped_ist(body.dialing_at, now)
    if dialing_at is not None:
        call.dialing_at = dialing_at
    elif status_value == STATUS_DIALLING or (
        origin in ("DEVICE_OUTGOING", "MOBILE_APP")
        and call.started_at is not None
        and status_value in (DEVICE_STATUS_OFFHOOK, DEVICE_STATUS_IN_CALL)
    ):
        call.dialing_at = call.started_at or now
    offhook_at = _clamped_ist(body.offhook_at, now)
    if offhook_at is not None:
        call.offhook_at = offhook_at
    elif status_value in (DEVICE_STATUS_OFFHOOK, DEVICE_STATUS_IN_CALL):
        call.offhook_at = now
    answered_at = _clamped_ist(body.answered_at, now)
    if answered_at is not None:
        call.answered_at = answered_at
    elif status_value == DEVICE_STATUS_IN_CALL:
        call.answered_at = call.offhook_at or now

    if status_value in DEVICE_TERMINAL_STATUSES:
        ended_at = _clamped_ist(body.ended_at, now) or now
        call.ended_at = ended_at
        call.outcome = terminal_info["outcome"]
        call.duration_seconds = terminal_info["duration_seconds"]
        call.duration_accuracy = terminal_info["duration_accuracy"]
        call.evidence = terminal_info["evidence"]
        call.failure_code = terminal_info["failure_code"]
        call.failure_message = terminal_info["failure_message"]
        if status_value == STATUS_CALL_FAILED:
            if not call.failure_code:
                call.failure_code = "CALL_FAILED_ON_DEVICE"
            if not call.failure_message:
                call.failure_message = "The call could not be completed on the device."
        if (
            terminal_info["outcome"] == "COMPLETED"
            and call.answered_at is None
            and call.offhook_at is not None
        ):
            call.answered_at = call.offhook_at
        db.add(call)
        append_device_call_history(
            call,
            status_value,
            failure_code=call.failure_code,
            now=now,
        )
        superseded = []
    else:
        db.add(call)
        append_device_call_history(call, status_value, now=now)
        # A new live session supersedes abandoned live sessions on this device.
        superseded = _supersede_other_active_calls(
            db,
            device,
            keep_session_id=call.session_id,
            now=now,
            skip_call=call,
        )

    _touch_device(device, now)
    db.commit()
    db.refresh(call)
    for other in superseded:
        db.refresh(other)
        publish_device_call(other, "failed")
        audit_mobile_device_call(
            db,
            other,
            "MOBILE_DEVICE_CALL_FAILED",
            (
                f"Live device call session {other.session_id} superseded by "
                f"newer session {call.session_id} on device {device.device_id}."
            ),
            user_id=current_user.id,
            username=current_user.username,
        )
    publish_device_call(call, status_value.lower())
    if status_value in DEVICE_TERMINAL_STATUSES:
        action = (
            "MOBILE_DEVICE_CALL_ENDED"
            if status_value == STATUS_CALL_ENDED
            else "MOBILE_DEVICE_CALL_FAILED"
        )
        detail = (
            f"Device {device.device_id} reported terminal call session "
            f"{call.session_id} ({origin}) with status {status_value}, "
            f"outcome {call.outcome}, duration {call.duration_seconds}s."
        )
        if call.failure_code:
            detail += f" failure_code={call.failure_code}."
        audit_mobile_device_call(
            db,
            call,
            action,
            detail,
            user_id=current_user.id,
            username=current_user.username,
        )
    return _event_response(
        call,
        accepted=True,
        reason=status_value,
        message="Device call state recorded.",
        event_id=event_id,
        now=now,
    )


@router.get(
    "/device-calls/active",
    response_model=MobileDeviceCallActiveResponse,
)
def list_active_device_calls(
    device_id: Optional[str] = Query(default=None, max_length=128),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return live device-originated calls for the signed-in employee."""
    employee = _require_employee(current_user, db)
    now = get_ist_now()
    expire_stale_device_calls(db, employee_id=employee.id, now=now)
    query = db.query(MobileDeviceCall).filter(
        MobileDeviceCall.employee_id == employee.id,
        MobileDeviceCall.status.in_(list(DEVICE_LIVE_STATUSES)),
    )
    clean_device_id = (device_id or "").strip()
    if clean_device_id:
        query = query.filter(MobileDeviceCall.device_id == clean_device_id)
    calls = query.order_by(
        MobileDeviceCall.last_event_at.desc(), MobileDeviceCall.id.desc()
    ).all()
    return {
        "calls": [serialize_device_call(call) for call in calls],
        "server_time": now,
    }


def _mark_device_call_answer_requested(
    db: Session,
    call: MobileDeviceCall,
    device: MobileDevice,
    current_user: User,
    now: datetime,
    *,
    detail: str,
    message: str,
) -> Dict[str, Any]:
    """Persist a web answer request without changing the live call status.

    Only Android can confirm that the call was actually answered (OFFHOOK /
    IN_CALL). Setting answer_requested_at merely marks that the command was
    handed to FCM or queued for the next authenticated heartbeat.
    """
    call.answer_requested_at = now
    call.updated_at = now
    db.commit()
    db.refresh(call)
    payload = serialize_device_call(call, device=device)
    audit_mobile_device_call(
        db,
        call,
        "MOBILE_DEVICE_CALL_ANSWER_REQUESTED",
        detail,
        user_id=current_user.id,
        username=current_user.username,
    )
    publish_device_call(call, "answer_requested")
    return {
        "call": payload,
        "answer_command_dispatched": True,
        "message": message,
    }


@router.post(
    "/device-calls/{session_id}/answer",
    response_model=MobileDeviceCallAnswerResponse,
)
def answer_incoming_device_call(
    session_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    sender: BaseFCMSender = Depends(get_fcm_sender),
):
    """Ask the employee's Android phone to answer a ringing incoming call.

    The request is delivered through FCM when available, with the polling
    heartbeat ``device_call_actions`` list as fallback. The call status stays
    RINGING until the device reports OFFHOOK/IN_CALL from Android telephony.
    """
    employee = _require_employee(current_user, db)
    now = get_ist_now()
    expire_stale_device_calls(db, employee_id=employee.id, now=now)

    clean_session_id = str(session_id or "").strip()
    call = (
        db.query(MobileDeviceCall)
        .filter(MobileDeviceCall.session_id == clean_session_id)
        .first()
    )
    if call is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Live device call session not found.",
        )
    if int(call.employee_id) != int(employee.id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: this call session belongs to another employee.",
        )

    device = (
        db.query(MobileDevice)
        .filter(
            MobileDevice.employee_id == employee.id,
            MobileDevice.device_id == call.device_id,
        )
        .first()
    )
    if device is None or not device.is_active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "The registered device for this call is no longer active. "
                "Answer the call on the phone."
            ),
        )
    if not device.consent_granted:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Employee consent for remote calling is not recorded on this "
                "device. Accept the consent prompt in the mobile app."
            ),
        )

    status_value = str(call.status or "").upper()
    origin = str(call.origin or "").upper()
    if status_value != DEVICE_STATUS_RINGING or origin != DEVICE_ORIGIN_INCOMING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Only an incoming call that is still ringing can be answered "
                "from the web."
            ),
        )
    if not device_supports_web_answer_call(device):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "This Android device/version does not allow the web to answer "
                "calls. Answer the call on the phone."
            ),
        )

    polling_supported = device_supports_polling(device)
    if call.answer_requested_at is not None:
        message = (
            "Answer request was already queued for the device. Waiting for the "
            "phone to confirm the call was answered."
            if polling_supported
            else "Answer command was already sent to the device. Waiting for the "
            "phone to confirm the call was answered."
        )
        return {
            "call": serialize_device_call(call, device=device),
            "answer_command_dispatched": True,
            "message": message,
        }

    token = decrypt_fcm_token(device.fcm_token_encrypted)
    fcm_ready = bool(
        token
        and device.push_enabled
        and device.fcm_token_valid
        and sender.is_configured
    )
    if not fcm_ready:
        if polling_supported:
            reason = (
                "FCM is not configured on the server"
                if not sender.is_configured
                else "push token or notifications unavailable"
            )
            return _mark_device_call_answer_requested(
                db,
                call,
                device,
                current_user,
                now,
                detail=(
                    f"Answer request queued for background polling on device "
                    f"{device.device_id} for incoming call session "
                    f"{call.session_id} by {current_user.username} ({reason}). "
                    "Waiting for device confirmation."
                ),
                message=(
                    "Answer request queued for the device's next background "
                    "poll. The phone will try to answer the call. If it does "
                    "not, answer on the phone."
                ),
            )
        if not token or not device.push_enabled or not device.fcm_token_valid:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "Push notifications are unavailable on the device, so the "
                    "answer command cannot be delivered. Answer the call on "
                    "the phone."
                ),
            )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Firebase Cloud Messaging is not configured on the server; the "
                "answer command cannot be delivered. Answer the call on the "
                "phone."
            ),
        )

    try:
        result = sender.send_data_message(
            token=token,
            data={
                "type": "MOBILE_DEVICE_CALL_ANSWER",
                "session_id": call.session_id,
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
                error=result.error_message
                or "FCM rejected token during device-call answer",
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
                details=(
                    "FCM rejected the stored token while sending "
                    "DEVICE_CALL_ANSWER; token cleared."
                ),
            )
        if polling_supported:
            return _mark_device_call_answer_requested(
                db,
                call,
                device,
                current_user,
                now,
                detail=(
                    f"Answer request for incoming call session {call.session_id} "
                    f"queued for background polling on device {device.device_id} "
                    f"by {current_user.username} after FCM delivery failed: "
                    f"{result.error_code or 'FCM_SEND_FAILED'}."
                ),
                message=(
                    "Answer request queued for the device's next background "
                    "poll because push delivery failed. If it does not answer, "
                    "answer on the phone."
                ),
            )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                "Could not deliver the answer command to the device. "
                "Answer the call on the phone."
            ),
        )

    return _mark_device_call_answer_requested(
        db,
        call,
        device,
        current_user,
        now,
        detail=(
            f"Answer command sent to device {device.device_id} for incoming "
            f"call session {call.session_id} by {current_user.username}. "
            "Waiting for device confirmation."
        ),
        message=(
            "Answer command sent to the device. Waiting for the phone to "
            "confirm the call was answered."
        ),
    )
