"""Authorization, customer resolution and eligibility helpers for Mobile SIM calls."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Tuple

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from config import settings
from models.lead import Lead
from models.mobile_call import MobileCallRequest, MobileDevice
from models.office_sim import OfficeSimMapping
from models.user import User
from routers.office_sim import (
    STATUS_VERIFIED,
    canonical_identity_tokens,
    get_office_sim_mapping,
    sim_identity_matches,
)
from services.mobile_call_service import (
    ACTIVE_STATUSES,
    CALL_ORIGIN_WEB_TO_MOBILE_SIM,
    DIAL_ACTIVE_STATUSES,
    PRE_DIAL_STATUSES,
    STATUS_CALL_FAILED,
    STATUS_DEVICE_OFFLINE,
    device_capabilities,
    device_is_online,
    device_supports_polling,
    expire_due_requests,
    expire_request_if_needed,
)
from utils.timezone import get_ist_now

_PHONE_ALLOWED = re.compile(r"^[0-9+\-().\s]+$")


def validate_customer_phone(raw: Optional[Any]) -> Optional[str]:
    text = str(raw or "").strip()
    if not text or len(text) > 40:
        return None
    if not _PHONE_ALLOWED.match(text):
        return None
    if text.count("+") > 1 or ("+" in text and not text.startswith("+")):
        return None
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) < 7 or len(digits) > 15:
        return None
    return text


def get_authorized_lead(lead_id: int, db: Session, current_user: User) -> Lead:
    from routers.call_notes import _get_authorized_lead

    return _get_authorized_lead(lead_id, db, current_user)


def resolve_customer_context(
    db: Session,
    current_user: User,
    *,
    lead_id: Optional[int] = None,
    customer_poc_id: Optional[int] = None,
    customer_phone: Optional[str] = None,
    customer_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Resolve and authorize the lead/POC/number for a call or context preview."""
    lead: Optional[Lead] = None
    poc = None
    if customer_poc_id is not None:
        from services.support_service import find_poc_by_id

        poc = find_poc_by_id(db, customer_poc_id)
        if poc is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Selected customer POC not found.",
            )
        if lead_id is not None and poc.lead_id != lead_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Selected POC does not belong to this lead.",
            )
        lead_id = poc.lead_id
    if lead_id is not None:
        lead = get_authorized_lead(int(lead_id), db, current_user)

    raw_phone = customer_phone
    if not raw_phone and poc is not None:
        raw_phone = poc.mobile
    if not raw_phone and lead is not None:
        raw_phone = lead.phone or lead.whatsapp_number
    phone = validate_customer_phone(raw_phone)

    name = (customer_name or "").strip() or None
    if not name and poc is not None:
        name = poc.name
    if not name and lead is not None:
        name = lead.name
    if not name:
        name = phone or "Customer"

    return {
        "lead": lead,
        "lead_id": lead.id if lead is not None else lead_id,
        "poc": poc,
        "customer_poc_id": poc.id if poc is not None else customer_poc_id,
        "lead_name": lead.name if lead is not None else None,
        "customer_name": name,
        "customer_phone": phone,
        "raw_customer_phone": str(raw_phone or "").strip(),
    }


def get_owned_device(
    db: Session,
    employee_id: int,
    device_id: str,
    *,
    require_active: bool = True,
) -> MobileDevice:
    clean_id = str(device_id or "").strip()
    device = (
        db.query(MobileDevice).filter(MobileDevice.device_id == clean_id).first()
    )
    if device is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="This Android device is not registered.",
        )
    if int(device.employee_id) != int(employee_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: this device belongs to another employee.",
        )
    if require_active and not device.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Device access was revoked. Sign in again on the mobile app.",
        )
    return device


def active_device_for_employee(
    db: Session, employee_id: int, device_id: Optional[str] = None
) -> Optional[MobileDevice]:
    if device_id:
        return (
            db.query(MobileDevice)
            .filter(
                MobileDevice.employee_id == employee_id,
                MobileDevice.device_id == str(device_id).strip(),
            )
            .first()
        )
    return (
        db.query(MobileDevice)
        .filter(
            MobileDevice.employee_id == employee_id,
            MobileDevice.is_active == True,  # noqa: E712
        )
        .order_by(MobileDevice.last_seen_at.desc(), MobileDevice.id.desc())
        .first()
    )


def device_label(device: Optional[MobileDevice]) -> Optional[str]:
    if device is None:
        return None
    parts = [p for p in [device.device_name, device.manufacturer, device.model] if p]
    # De-duplicate simple labels such as "Pixel 8" + "Google" + "Pixel 8".
    label = ""
    for part in parts:
        text = str(part).strip()
        if not text:
            continue
        if text.lower() in label.lower():
            continue
        label = f"{label} {text}".strip()
    return label or f"Android device ({device.device_id[-6:]})"


def has_active_request_conflict(
    db: Session,
    employee_id: int,
    device_id: Optional[str],
    *,
    exclude_request_id: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Optional[MobileCallRequest]:
    now = now or get_ist_now()
    # Lazy expiry keeps stale pre-dial requests from falsely marking a device busy.
    expire_due_requests(db, employee_id=employee_id, now=now)
    query = db.query(MobileCallRequest).filter(
        MobileCallRequest.employee_id == employee_id,
        MobileCallRequest.status.in_(list(ACTIVE_STATUSES)),
    )
    if exclude_request_id:
        query = query.filter(MobileCallRequest.request_id != exclude_request_id)
    rows = query.order_by(MobileCallRequest.id.desc()).all()
    for row in rows:
        if device_id and row.device_id and row.device_id != device_id:
            continue
        if row.status in DIAL_ACTIVE_STATUSES or row.status in PRE_DIAL_STATUSES:
            if row.expires_at and row.expires_at <= now and row.status in PRE_DIAL_STATUSES:
                continue
            return row
    return None


def evaluate_eligibility(
    db: Session,
    *,
    employee_id: int,
    device: Optional[MobileDevice],
    mapping: Optional[OfficeSimMapping],
    fcm_configured: bool,
    now: Optional[datetime] = None,
    check_conflict: bool = True,
) -> Optional[Tuple[str, str, str]]:
    """Return (status, failure_code, message) when a call cannot be placed."""
    now = now or get_ist_now()
    if device is None:
        latest_any = (
            db.query(MobileDevice)
            .filter(MobileDevice.employee_id == employee_id)
            .order_by(MobileDevice.id.desc())
            .first()
        )
        if latest_any is not None and not latest_any.is_active:
            return (
                STATUS_DEVICE_OFFLINE,
                "DEVICE_REVOKED",
                "Your registered Android device was revoked. Sign in again on the mobile app to register it.",
            )
        return (
            STATUS_DEVICE_OFFLINE,
            "NO_REGISTERED_DEVICE",
            "No Android device is registered. Sign in on the mobile app, accept the call consent prompt and allow permissions.",
        )
    if not device.is_active:
        return (
            STATUS_DEVICE_OFFLINE,
            "DEVICE_REVOKED",
            "Your registered Android device was revoked. Sign in again on the mobile app to register it.",
        )
    if not device.consent_granted:
        return (
            STATUS_DEVICE_OFFLINE,
            "CONSENT_REQUIRED",
            "Employee consent for remote calling is not recorded. Accept the consent prompt in the mobile app.",
        )
    if check_conflict:
        conflict = has_active_request_conflict(
            db, employee_id, device.device_id, now=now
        )
        if conflict is not None:
            return (
                STATUS_CALL_FAILED,
                "DEVICE_BUSY",
                "Another call request or call is already active. Finish or cancel it before starting a new call.",
            )
    polling = device_supports_polling(device)
    if not polling:
        if not (device.fcm_token_encrypted and device.fcm_token_valid):
            return (
                STATUS_DEVICE_OFFLINE,
                "FCM_TOKEN_MISSING",
                "Push notifications are not registered on the device. Open the mobile app, allow notifications and try again.",
            )
        if not device.push_enabled:
            return (
                STATUS_DEVICE_OFFLINE,
                "PUSH_DISABLED",
                "Notifications are disabled on the registered device. Enable CRM notifications and battery unrestricted access in Android settings.",
            )
    if not device_is_online(device, now):
        return (
            STATUS_DEVICE_OFFLINE,
            "DEVICE_OFFLINE",
            "The registered Android device is offline. Open the mobile app and check its internet connection.",
        )
    call_state = str(device.call_state or "").upper()
    if call_state in ("RINGING", "OFFHOOK"):
        return (
            STATUS_CALL_FAILED,
            "DEVICE_BUSY",
            "The registered Android device is already on a call.",
        )
    if mapping is None:
        return (
            STATUS_CALL_FAILED,
            "OFFICE_SIM_NOT_CONFIGURED",
            "No Office SIM is configured for this employee. Register and verify the Office SIM in the mobile app before calling.",
        )
    if str(mapping.status or "").upper() != STATUS_VERIFIED:
        return (
            STATUS_CALL_FAILED,
            "OFFICE_SIM_UNVERIFIED",
            "The configured Office SIM requires verification on the registered Android device. Re-verify it in the mobile app.",
        )
    if not polling and not fcm_configured:
        return (
            STATUS_CALL_FAILED,
            "FCM_NOT_CONFIGURED",
            "Remote calling is not configured on the server (Firebase Cloud Messaging credentials missing).",
        )
    return None


def fcm_delivery_ready(device: Optional[MobileDevice], fcm_configured: bool) -> bool:
    """True when the device has a usable FCM token and Firebase is configured."""
    if device is None or not device.is_active:
        return False
    return bool(
        fcm_configured
        and device.fcm_token_encrypted
        and device.fcm_token_valid
        and device.push_enabled
    )


def should_deliver_via_polling(
    device: Optional[MobileDevice], fcm_configured: bool
) -> bool:
    """Choose polling fallback only for polling-capable devices without FCM."""
    if not device_supports_polling(device):
        return False
    return not fcm_delivery_ready(device, fcm_configured)


def mapping_matches_request_snapshot(
    request: MobileCallRequest, mapping: Optional[OfficeSimMapping]
) -> bool:
    if mapping is None:
        return False
    if str(mapping.status or "").upper() != STATUS_VERIFIED:
        return False
    if request.office_sim_fingerprint and mapping.sim_fingerprint:
        if str(request.office_sim_fingerprint) != str(mapping.sim_fingerprint):
            return False
    if (
        request.office_sim_subscription_id is not None
        and mapping.subscription_id is not None
        and int(request.office_sim_subscription_id) != int(mapping.subscription_id)
    ):
        return False
    return True


def result_sim_matches_request(
    request: MobileCallRequest,
    mapping: Optional[OfficeSimMapping],
    sim_account_id: Optional[str],
    sim_subscription_id: Optional[int],
) -> bool:
    """Validate SIM metadata supplied with a final result.

    Missing SIM fields are allowed (the DIALLING callback already proved the
    Office SIM); supplied fields must match the SIM authorised for this request.
    """
    account = str(sim_account_id or "").strip()
    has_sub = sim_subscription_id is not None
    if not account and not has_sub:
        return True
    if (
        has_sub
        and request.sim_subscription_id is not None
        and int(sim_subscription_id) == int(request.sim_subscription_id)
    ):
        return True
    if account and request.sim_account_id and account == str(request.sim_account_id).strip():
        return True
    # Canonical phone-account token variants from the request snapshot.
    snapshot_tokens = set()
    if request.sim_subscription_id is not None:
        snapshot_tokens.add(f"subId:{request.sim_subscription_id}")
    if request.sim_account_id:
        snapshot_tokens.add(str(request.sim_account_id).strip())
    if request.office_sim_subscription_id is not None:
        snapshot_tokens.add(f"subId:{request.office_sim_subscription_id}")
    if request.office_sim_account_id:
        snapshot_tokens.add(str(request.office_sim_account_id).strip())
        snapshot_tokens.add(f"phoneAccount:{request.office_sim_account_id}")
    if account and account in snapshot_tokens:
        return True
    if has_sub and f"subId:{int(sim_subscription_id)}" in snapshot_tokens:
        return True
    if mapping is not None and mapping_matches_request_snapshot(request, mapping):
        return sim_identity_matches(mapping, account or None, sim_subscription_id)
    return False


def get_owned_request(
    db: Session,
    request_id: str,
    employee_id: int,
    user_id: int,
    *,
    expire: bool = True,
) -> MobileCallRequest:
    request = (
        db.query(MobileCallRequest)
        .filter(MobileCallRequest.request_id == str(request_id or "").strip())
        .first()
    )
    if request is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Call request not found.",
        )
    if int(request.employee_id) != int(employee_id) or (
        request.user_id is not None and int(request.user_id) != int(user_id)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: this call request belongs to another employee.",
        )
    if expire:
        expire_request_if_needed(db, request)
    return request


def get_callback_request(
    db: Session, device: MobileDevice, request_id: str
) -> MobileCallRequest:
    request = (
        db.query(MobileCallRequest)
        .filter(MobileCallRequest.request_id == str(request_id or "").strip())
        .first()
    )
    if request is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Call request not found.",
        )
    if int(request.employee_id) != int(device.employee_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: this call request belongs to another employee.",
        )
    if request.device_id and request.device_id != device.device_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: this call request was sent to another device.",
        )
    return request


def request_ttl_seconds() -> int:
    try:
        return max(1, int(settings.MOBILE_CALL_REQUEST_TTL_SECONDS or 60))
    except Exception:
        return 60


def expires_at_ms(expires_at: datetime) -> int:
    from utils.timezone import IST_TIMEZONE

    aware = expires_at.replace(tzinfo=IST_TIMEZONE)
    return int(aware.timestamp() * 1000)


def expires_in_seconds(request: MobileCallRequest, now: Optional[datetime] = None) -> int:
    now = now or get_ist_now()
    if request.expires_at is None:
        return 0
    return max(0, int((request.expires_at - now).total_seconds()))


def fcm_request_data(request: MobileCallRequest, now: Optional[datetime] = None) -> Dict[str, str]:
    now = now or get_ist_now()
    ttl = expires_in_seconds(request, now)
    return {
        "type": "MOBILE_CALL_REQUEST",
        "request_id": request.request_id,
        "lead_id": str(request.lead_id or ""),
        "customer_poc_id": str(request.customer_poc_id or ""),
        "customer_name": str(request.customer_name or ""),
        "customer_phone": str(request.customer_phone or ""),
        "employee_name": str(request.employee_name or ""),
        "office_sim_subscription_id": str(request.office_sim_subscription_id or ""),
        "office_sim_account_id": str(request.office_sim_account_id or ""),
        "office_sim_account_component": str(request.office_sim_account_component or ""),
        "office_sim_slot": str(request.office_sim_slot if request.office_sim_slot is not None else ""),
        "office_sim_carrier": str(request.office_sim_carrier or ""),
        "office_sim_label": str(request.office_sim_label or ""),
        "office_sim_phone_number": str(request.office_sim_phone_number or ""),
        "office_sim_fingerprint": str(request.office_sim_fingerprint or ""),
        "expires_at_ms": str(expires_at_ms(request.expires_at)),
        "expires_in_seconds": str(ttl),
        "call_origin": CALL_ORIGIN_WEB_TO_MOBILE_SIM,
    }


def clear_device_fcm_token(
    device: Optional[MobileDevice], *, error: Optional[str] = None, now: Optional[datetime] = None
) -> None:
    if device is None:
        return
    now = now or get_ist_now()
    device.fcm_token_encrypted = None
    device.fcm_token_hash = None
    device.fcm_token_valid = False
    device.push_enabled = False
    device.last_fcm_error = (error or "")[:1000] or None
    device.fcm_token_updated_at = now
    device.updated_at = now
