"""API router for Voice Gateway + SIP/WebRTC calling (Option B).

Route groups:
- ``/voice-gateway/pair``, ``/heartbeat``, ``/webhooks/calls`` are used by the
  paired GSM/VoLTE gateway. Webhooks require an HMAC signature + timestamp.
- ``/voice-gateway/admin/*`` are tenant-admin only and never return secrets.
- ``/voice-gateway/me/*`` are authenticated employee (owner) scoped.
"""

from __future__ import annotations

import time
from typing import Any, Dict, Optional

from fastapi import (
    APIRouter,
    Body,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from pydantic import ValidationError
from sqlalchemy.orm import Session

from database import get_db
from models.employee import Employee
from models.user import User
from schemas.voice_gateway import (
    VoiceGatewayAssignRequest,
    VoiceGatewayAssignmentUpdateRequest,
    VoiceGatewayBrowserEventRequest,
    VoiceGatewayChannelCreateRequest,
    VoiceGatewayChannelUpdateRequest,
    VoiceGatewayCreateRequest,
    VoiceGatewayEnableRequest,
    VoiceGatewayHeartbeatRequest,
    VoiceGatewayHeartbeatResponse,
    VoiceGatewayPairRequest,
    VoiceGatewayPairResponse,
    VoiceGatewayPairingCodeResponse,
    VoiceGatewayPresenceRequest,
    VoiceGatewayPresenceResponse,
    VoiceGatewaySessionCancelRequest,
    VoiceGatewaySessionCreateRequest,
    VoiceGatewayWebhookRequest,
    VoiceGatewayWebhookResponse,
)
from services.auth import get_current_user, require_admin
from services.tenant_context import set_session_tenant
from services.voice_gateway_crypto import (
    decrypt_voice_secret,
    verify_webhook_signature,
)
from services.voice_gateway_service import (
    authenticate_gateway_request,
    build_voice_context,
    cancel_voice_session,
    create_assignment,
    create_channel,
    create_gateway,
    create_voice_session,
    delete_assignment,
    get_assignment_or_404,
    get_channel_or_404,
    get_employee_for_user,
    get_gateway_or_404,
    get_owned_assignment,
    get_owned_session,
    get_sip_credentials,
    issue_pairing_code,
    list_gateways,
    list_owned_sessions,
    pair_gateway,
    process_gateway_heartbeat,
    process_gateway_webhook,
    record_browser_event,
    record_softphone_presence,
    serialize_assignment,
    serialize_channel,
    serialize_gateway,
    serialize_gateway_detail,
    serialize_session,
    set_gateway_enabled,
    update_assignment,
    update_channel,
    webhook_max_skew_seconds,
)
from utils.timezone import get_ist_now

router = APIRouter(prefix="/voice-gateway", tags=["Voice Gateway"])


def _client_ip(request: Request) -> Optional[str]:
    forwarded = str(request.headers.get("x-forwarded-for") or "").strip()
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    return request.client.host[:64] if request.client else None


def _activate_tenant_if_present(db: Session, gateway) -> None:
    tenant_id = getattr(gateway, "tenant_id", None)
    if tenant_id:
        try:
            set_session_tenant(db, tenant_id)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Gateway device endpoints (token / HMAC authenticated)
# ---------------------------------------------------------------------------
@router.post("/pair", response_model=VoiceGatewayPairResponse)
def pair_voice_gateway(
    request: Request,
    body: VoiceGatewayPairRequest,
    db: Session = Depends(get_db),
):
    return pair_gateway(
        db,
        pairing_code=body.pairing_code,
        firmware_version=body.firmware_version,
        software_version=body.software_version,
        capabilities=body.capabilities,
        ip_address=_client_ip(request),
    )


@router.post("/heartbeat", response_model=VoiceGatewayHeartbeatResponse)
def voice_gateway_heartbeat(
    request: Request,
    body: VoiceGatewayHeartbeatRequest,
    authorization: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    gateway = authenticate_gateway_request(db, authorization)
    return process_gateway_heartbeat(
        db,
        gateway,
        firmware_version=body.firmware_version,
        software_version=body.software_version,
        capabilities=body.capabilities or None,
        channel_reports=[report.model_dump() for report in body.channels],
        ip_address=_client_ip(request),
    )


@router.post("/webhooks/calls", response_model=VoiceGatewayWebhookResponse)
async def voice_gateway_call_webhook(
    request: Request,
    x_voice_gateway_id: Optional[str] = Header(default=None, alias="X-Voice-Gateway-Id"),
    x_voice_timestamp: Optional[str] = Header(default=None, alias="X-Voice-Timestamp"),
    x_voice_signature: Optional[str] = Header(default=None, alias="X-Voice-Signature"),
    db: Session = Depends(get_db),
):
    raw_body = await request.body()
    gateway_id = str(x_voice_gateway_id or "").strip()
    timestamp_raw = str(x_voice_timestamp or "").strip()
    signature = str(x_voice_signature or "").strip()
    if not gateway_id or not timestamp_raw or not signature:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Signed gateway webhook headers are required.",
        )
    try:
        timestamp_value = int(timestamp_raw)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid webhook timestamp.",
        )
    now_epoch = int(time.time())
    if abs(now_epoch - timestamp_value) > webhook_max_skew_seconds():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Webhook timestamp is outside the accepted window.",
        )
    gateway = (
        db.query(__import__("models.voice_gateway", fromlist=["VoiceGateway"]).VoiceGateway)
        .filter(
            __import__("models.voice_gateway", fromlist=["VoiceGateway"]).VoiceGateway.gateway_id
            == gateway_id
        )
        .first()
    )
    if gateway is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unknown gateway.",
        )
    secret = decrypt_voice_secret(gateway.webhook_secret_encrypted)
    if not verify_webhook_signature(secret, timestamp_raw, raw_body, signature):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid webhook signature.",
        )
    if not gateway.admin_enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This Voice Gateway is disabled by an administrator.",
        )
    _activate_tenant_if_present(db, gateway)
    try:
        body = VoiceGatewayWebhookRequest.model_validate_json(raw_body or b"{}")
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid webhook payload: {exc.errors()[:2]}",
        )
    return process_gateway_webhook(
        db,
        gateway,
        body,
        ip_address=_client_ip(request),
    )


# ---------------------------------------------------------------------------
# Admin endpoints (tenant admin only; no secrets in responses)
# ---------------------------------------------------------------------------
@router.get("/admin/gateways")
def admin_list_voice_gateways(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    return {"gateways": list_gateways(db)}


@router.post("/admin/gateways", status_code=status.HTTP_201_CREATED)
def admin_create_voice_gateway(
    request: Request,
    body: VoiceGatewayCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    gateway = create_gateway(
        db,
        current_user,
        name=body.name,
        description=body.description,
        ip_address=_client_ip(request),
    )
    return {"gateway": serialize_gateway_detail(db, gateway)}


@router.get("/admin/gateways/{gateway_id}")
def admin_get_voice_gateway(
    gateway_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    gateway = get_gateway_or_404(db, gateway_id)
    return {"gateway": serialize_gateway_detail(db, gateway)}


@router.post(
    "/admin/gateways/{gateway_id}/pairing-code",
    response_model=VoiceGatewayPairingCodeResponse,
)
def admin_issue_gateway_pairing_code(
    request: Request,
    gateway_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    gateway = get_gateway_or_404(db, gateway_id)
    updated, code, expires = issue_pairing_code(
        db, current_user, gateway, ip_address=_client_ip(request)
    )
    return {
        "gateway": serialize_gateway(updated),
        "pairing_code": code,
        "pairing_code_expires_at": expires,
    }


@router.post("/admin/gateways/{gateway_id}/enable")
def admin_enable_voice_gateway(
    request: Request,
    gateway_id: str,
    body: VoiceGatewayEnableRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    gateway = get_gateway_or_404(db, gateway_id)
    updated = set_gateway_enabled(
        db,
        current_user,
        gateway,
        enabled=body.enabled,
        reason=body.reason,
        ip_address=_client_ip(request),
    )
    return {"gateway": serialize_gateway_detail(db, updated)}


@router.post(
    "/admin/gateways/{gateway_id}/channels",
    status_code=status.HTTP_201_CREATED,
)
def admin_create_voice_gateway_channel(
    request: Request,
    gateway_id: str,
    body: VoiceGatewayChannelCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    gateway = get_gateway_or_404(db, gateway_id)
    channel = create_channel(
        db,
        current_user,
        gateway,
        label=body.label,
        sim_phone_number=body.sim_phone_number,
        sip_dial_target=body.sip_dial_target,
        sim_slot=body.sim_slot,
        sim_iccid=body.sim_iccid,
        sim_carrier=body.sim_carrier,
        ip_address=_client_ip(request),
    )
    return {"channel": serialize_channel(channel, gateway)}


@router.patch("/admin/channels/{channel_id}")
def admin_update_voice_gateway_channel(
    request: Request,
    channel_id: str,
    body: VoiceGatewayChannelUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    channel = get_channel_or_404(db, channel_id)
    payload = body.model_dump(exclude_unset=True)
    updated = update_channel(
        db,
        current_user,
        channel,
        label=payload.get("label"),
        sim_slot=payload.get("sim_slot"),
        sim_phone_number=payload.get("sim_phone_number"),
        sim_iccid=payload.get("sim_iccid"),
        sim_carrier=payload.get("sim_carrier"),
        sip_dial_target=payload.get("sip_dial_target"),
        is_active=payload.get("is_active"),
        ip_address=_client_ip(request),
    )
    return {"channel": serialize_channel(updated, updated.gateway)}


@router.post("/admin/assignments", status_code=status.HTTP_201_CREATED)
def admin_create_voice_assignment(
    request: Request,
    body: VoiceGatewayAssignRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    assignment = create_assignment(
        db,
        current_user,
        employee_id=body.employee_id,
        channel_id=body.channel_id,
        sip_username=body.sip_username,
        sip_password=body.sip_password,
        sip_domain=body.sip_domain,
        sip_ws_url=body.sip_ws_url,
        rotate_sip_password=body.rotate_sip_password,
        ip_address=_client_ip(request),
    )
    return {
        "assignment": serialize_assignment(
            assignment, assignment.gateway, assignment.channel
        )
    }


@router.put("/admin/assignments/{assignment_id}")
def admin_update_voice_assignment(
    request: Request,
    assignment_id: int,
    body: VoiceGatewayAssignmentUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    assignment = get_assignment_or_404(db, assignment_id)
    updated = update_assignment(
        db,
        current_user,
        assignment,
        sip_username=body.sip_username,
        sip_password=body.sip_password,
        sip_domain=body.sip_domain,
        sip_ws_url=body.sip_ws_url,
        rotate_sip_password=body.rotate_sip_password,
        ip_address=_client_ip(request),
    )
    return {
        "assignment": serialize_assignment(
            updated, updated.gateway, updated.channel
        )
    }


@router.delete("/admin/assignments/{assignment_id}")
def admin_revoke_voice_assignment(
    request: Request,
    assignment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    assignment = get_assignment_or_404(db, assignment_id)
    delete_assignment(
        db, current_user, assignment, ip_address=_client_ip(request)
    )
    return {"revoked": True, "assignment_id": assignment_id}


# ---------------------------------------------------------------------------
# Owner (authenticated employee) endpoints
# ---------------------------------------------------------------------------
@router.get("/me/context")
def get_my_voice_context(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    employee = get_employee_for_user(db, current_user)
    return build_voice_context(db, current_user, employee)


@router.get("/me/sip-credentials")
def get_my_voice_sip_credentials(
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    employee = get_employee_for_user(db, current_user)
    payload = get_sip_credentials(db, current_user, employee)
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return payload


@router.post("/me/presence", response_model=VoiceGatewayPresenceResponse)
def post_my_voice_presence(
    body: VoiceGatewayPresenceRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    employee = get_employee_for_user(db, current_user)
    assignment = get_owned_assignment(
        db, current_user, employee, require_active=True
    )
    return record_softphone_presence(
        db,
        current_user,
        employee,
        assignment,
        state=body.state,
        audio_supported=body.audio_supported,
        error=body.error,
    )


@router.post("/me/sessions", status_code=status.HTTP_201_CREATED)
def post_my_voice_session(
    request: Request,
    body: VoiceGatewaySessionCreateRequest,
    x_idempotency_key: Optional[str] = Header(default=None, alias="X-Idempotency-Key"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    employee = get_employee_for_user(db, current_user)
    session, created = create_voice_session(
        db,
        current_user,
        employee,
        idempotency_key=x_idempotency_key or body.idempotency_key,
        lead_id=body.lead_id,
        customer_poc_id=body.customer_poc_id,
        customer_phone=body.customer_phone,
        customer_name=body.customer_name,
        notes=body.notes,
        ip_address=_client_ip(request),
    )
    payload = serialize_session(session)
    return {
        "session": payload,
        "created": created,
        "idempotent": not created,
    }


@router.get("/me/sessions")
def get_my_voice_sessions(
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    employee = get_employee_for_user(db, current_user)
    return {"sessions": list_owned_sessions(db, current_user, employee, limit=limit)}


@router.get("/me/sessions/{session_id}")
def get_my_voice_session(
    session_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    employee = get_employee_for_user(db, current_user)
    session = get_owned_session(db, current_user, employee, session_id)
    return {"session": serialize_session(session)}


@router.post("/me/sessions/{session_id}/browser-events")
def post_my_voice_session_browser_event(
    session_id: str,
    body: VoiceGatewayBrowserEventRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    employee = get_employee_for_user(db, current_user)
    session = get_owned_session(db, current_user, employee, session_id)
    updated = record_browser_event(
        db,
        current_user,
        employee,
        session,
        event=body.event,
        peer_connection_state=body.peer_connection_state,
        ice_connection_state=body.ice_connection_state,
        audio_status=body.audio_status,
        muted=body.muted,
        sip_call_id=body.sip_call_id,
        error=body.error,
        details=body.details,
    )
    return {"session": serialize_session(updated)}


@router.post("/me/sessions/{session_id}/cancel")
def post_my_voice_session_cancel(
    session_id: str,
    body: Optional[VoiceGatewaySessionCancelRequest] = Body(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    employee = get_employee_for_user(db, current_user)
    session = get_owned_session(db, current_user, employee, session_id)
    updated = cancel_voice_session(
        db,
        current_user,
        employee,
        session,
        reason=body.reason if body is not None else None,
    )
    return {"session": serialize_session(updated)}
