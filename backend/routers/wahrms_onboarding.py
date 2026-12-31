"""CRM-facing proxy for the WA HRMS Onboarding API.

The CRM never exposes the Onboarding API key to the browser. Every route
proxies a documented endpoint, mirrors returned onboardings into the local
additive tables, and records mutating actions in the CRM audit log.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Query,
    Request,
)
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from config import settings
from database import get_db
from integrations.wahrms_channel_partner.normalizers import (
    as_json,
    extract_object,
    first_present,
    ist_iso,
)
from integrations.wahrms_onboarding.client import (
    OnboardingAPIError,
    OnboardingClient,
    OnboardingNotConfigured,
)
from integrations.wahrms_onboarding.config import (
    WEBHOOK_PATH,
    effective_webhook_secret,
    get_integration_row,
    get_webhook_url,
    load_effective_config,
    mask_secret,
    save_configuration,
)
from models.user import User
from models.wahrms_onboarding import (
    WahrmsOnboardingCase,
    WahrmsOnboardingWebhookEvent,
)
from schemas.wahrms_onboarding import (
    AddNoteRequest,
    CancelRequest,
    ExtendTrialRequest,
    HoldRequest,
    IntegrationUpdateRequest,
    LinkExpiryRequest,
    OnboardingCreateRequest,
    OnboardingQuoteRequest,
    OnboardingSettingsUpdateRequest,
    OnboardingUpdateRequest,
    PaymentLinkPreviewRequest,
    ResendLinkRequest,
    SendLinkRequest,
)
from services.audit import log_audit
from services.auth import get_current_user, require_admin
from services.permission_service import user_has_permission
from services.tenant_context import get_session_tenant
from services.wahrms_onboarding_sync import (
    checkpoint_snapshot,
    poll_events_once,
    process_webhook_event,
    sync_onboarding_list,
    upsert_onboarding,
)
from utils.timezone import get_ist_now

logger = logging.getLogger("wacrm.wahrms_onboarding")

router = APIRouter(prefix="/wahrms-onboarding", tags=["WA HRMS Onboarding"])


def require_wahrms_onboarding_integration_access(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    """Fail closed for tenants without their own WA HRMS Onboarding credentials."""
    tenant = get_session_tenant(db) or getattr(current_user, "tenant_id", None)
    if tenant and tenant != settings.LEGACY_TENANT_ID:
        raise HTTPException(
            status_code=403,
            detail=(
                "WA HRMS Onboarding integration is centrally managed for the "
                "legacy tenant until per-tenant integrations are enabled."
            ),
        )


router.dependencies.append(Depends(require_wahrms_onboarding_integration_access))


def require_wahrms_onboarding_view(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    if (current_user.role or "").upper() == "ADMIN":
        return current_user
    if user_has_permission(current_user, "channel_partners", "view", db):
        return current_user
    raise HTTPException(
        status_code=403,
        detail="Forbidden: You do not have permission to view Onboarding.",
    )


def require_wahrms_onboarding_edit(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    if (current_user.role or "").upper() == "ADMIN":
        return current_user
    if user_has_permission(current_user, "channel_partners", "edit", db):
        return current_user
    raise HTTPException(
        status_code=403,
        detail="Forbidden: You do not have permission to manage Onboarding.",
    )


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------
def _config(db: Session):
    config = load_effective_config(db)
    if not config.configured:
        raise HTTPException(
            status_code=503,
            detail=(
                "WA HRMS Onboarding API is not configured. Add a woa_... API "
                "key in Onboarding -> Integration Settings."
            ),
        )
    return config


def onboarding_http_error(exc: OnboardingAPIError) -> HTTPException:
    """Translate an upstream Onboarding API error into a CRM response."""
    status = exc.status_code
    if status in (400, 404, 409, 422):
        return HTTPException(status_code=status, detail=exc.message)
    if status == 429:
        headers = (
            {"Retry-After": str(int(exc.retry_after))}
            if exc.retry_after is not None
            else None
        )
        return HTTPException(status_code=429, detail=exc.message, headers=headers)
    if status == 401:
        return HTTPException(
            status_code=502,
            detail=(
                "WA HRMS rejected the Onboarding API key. Update the woa_... "
                "API key in Onboarding -> Integration Settings."
            ),
        )
    if status == 403:
        return HTTPException(
            status_code=502,
            detail=(
                "The WA HRMS Onboarding API key lacks the required scope, its "
                "creator lacks onboarding permission, or a channel partner key "
                "(wak_...) was supplied. Use a woa_... key with read/write scope."
            ),
        )
    if status is None:
        return HTTPException(
            status_code=502,
            detail="Could not reach the WA HRMS onboarding service.",
        )
    return HTTPException(
        status_code=502,
        detail="The WA HRMS onboarding service is temporarily unavailable.",
    )


def _onboarding_id_of(payload: Any) -> Optional[str]:
    if not isinstance(payload, dict):
        return None
    value = first_present(payload, ["id"], default=None)
    if value:
        return str(value)
    obj = extract_object(payload, ["onboarding"])
    value = first_present(obj, ["id"], default=None) if isinstance(obj, dict) else None
    return str(value) if value else None


def _mirror_payload(db: Session, payload: Any, *, commit: bool = True) -> None:
    """Best-effort local mirror upsert; upstream response is always returned."""
    try:
        if isinstance(payload, dict):
            obj = extract_object(payload, ["onboarding"])
            if isinstance(obj, dict):
                upsert_onboarding(db, obj, commit=commit)
    except Exception:
        db.rollback()
        logger.exception("Could not mirror WA HRMS onboarding into local table")


def _audit(
    db: Session,
    current_user: User,
    *,
    action: str,
    entity_id: Optional[str],
    details: str,
    request: Optional[Request] = None,
) -> None:
    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action=action,
        entity_type="WAHRMS_ONBOARDING",
        entity_id=str(entity_id) if entity_id else None,
        details=details,
        ip_address=(
            request.client.host if request is not None and request.client else None
        ),
    )


def _optional_body(model, body):
    return body.model_dump(exclude_none=True) if body is not None else {}


# ---------------------------------------------------------------------------
# Integration configuration (Admin only)
# ---------------------------------------------------------------------------
def _integration_payload(db: Session) -> Dict[str, Any]:
    config = load_effective_config(db)
    integration = get_integration_row(db)
    checkpoint = checkpoint_snapshot(db)
    webhook_secret, webhook_secret_source = effective_webhook_secret(db)
    return {
        "configured": config.configured and not config.is_channel_partner_key,
        "apiKeyIsChannelPartnerKey": config.is_channel_partner_key,
        "baseUrl": config.base_url,
        "baseUrlSource": config.base_url_source,
        "apiKeyConfigured": bool(config.api_key),
        "apiKeyMasked": mask_secret(config.api_key),
        "apiKeySource": config.api_key_source,
        "webhookUrl": get_webhook_url(),
        "webhookPath": WEBHOOK_PATH,
        "webhookSecretConfigured": bool(webhook_secret),
        "webhookSecretMasked": mask_secret(webhook_secret),
        "webhookSecretSource": webhook_secret_source,
        "webhookLastReceivedAt": ist_iso(integration.webhook_last_received_at)
        if integration
        else None,
        "webhookLastEventType": integration.webhook_last_event_type
        if integration
        else None,
        "lastEventPollAt": ist_iso(integration.last_event_poll_at)
        if integration
        else None,
        "lastEventPollError": integration.last_event_poll_error if integration else None,
        "settingsSyncedAt": ist_iso(integration.settings_synced_at)
        if integration
        else None,
        "onboardingSettings": integration.settings_json if integration else None,
        **checkpoint,
        "scopes": ["read", "write"],
        "secretHandling": "API key and webhook secret stay on the server.",
    }


@router.get("/integration")
def get_integration_settings(
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    return _integration_payload(db)


@router.put("/integration")
def update_integration_settings(
    body: IntegrationUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    changed: List[str] = []
    try:
        if body.base_url is not None:
            save_configuration(db, base_url=body.base_url, set_base_url=True)
            changed.append("base_url")
        if body.clear_api_key:
            save_configuration(db, clear_api_key=True)
            changed.append("api_key_cleared")
        elif body.api_key is not None and body.api_key.strip():
            save_configuration(db, api_key=body.api_key)
            changed.append("api_key_updated")
        if body.clear_webhook_secret:
            save_configuration(db, clear_webhook_secret=True)
            changed.append("webhook_secret_cleared")
        elif body.webhook_secret is not None and body.webhook_secret.strip():
            save_configuration(db, webhook_secret=body.webhook_secret)
            changed.append("webhook_secret_updated")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if changed:
        log_audit(
            db=db,
            user_id=current_user.id,
            username=current_user.username,
            action="UPDATE_WAHRMS_ONBOARDING_INTEGRATION",
            entity_type="INTEGRATION",
            details="Updated WA HRMS Onboarding integration settings: "
            + ", ".join(changed),
        )
    return _integration_payload(db)


@router.post("/integration/test-connection")
def test_integration_connection(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    config = load_effective_config(db)
    if not config.configured:
        return {
            "ok": False,
            "status_code": None,
            "message": (
                "API credentials are not configured. Set "
                "WAHRMS_ONBOARDING_API_KEY or save a woa_... key here."
            ),
            "tested_at": get_ist_now().isoformat(),
        }
    try:
        with OnboardingClient(config) as client:
            result = client.test_connection()
    except OnboardingNotConfigured as exc:
        return {
            "ok": False,
            "status_code": None,
            "message": str(exc),
            "tested_at": get_ist_now().isoformat(),
        }
    if result.get("ok") and isinstance(result.get("response"), dict):
        integration = get_integration_row(db)
        integration.settings_json = as_json(result["response"])
        integration.settings_synced_at = get_ist_now()
        db.commit()
    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="TEST_WAHRMS_ONBOARDING_CONNECTION",
        entity_type="INTEGRATION",
        details=(
            "WA HRMS Onboarding connection test: "
            f"{'success' if result.get('ok') else 'failure'}"
        ),
    )
    return result


@router.post("/integration/poll-events")
def poll_events_now(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    config = _config(db)
    try:
        with OnboardingClient(config) as client:
            stats = poll_events_once(db, client)
    except OnboardingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except OnboardingAPIError as exc:
        raise onboarding_http_error(exc)
    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="POLL_WAHRMS_ONBOARDING_EVENTS",
        entity_type="INTEGRATION",
        details=(
            f"Polled WA HRMS Onboarding events: {stats.get('processed', 0)} "
            f"processed, {stats.get('duplicates', 0)} duplicate(s)."
        ),
    )
    return stats


# ---------------------------------------------------------------------------
# Local event log (Admin)
# ---------------------------------------------------------------------------
def _event_payload(row: WahrmsOnboardingWebhookEvent) -> Dict[str, Any]:
    payload: Any = None
    if row.payload:
        try:
            payload = json.loads(row.payload)
        except (TypeError, ValueError):
            payload = row.payload
    return {
        "id": row.id,
        "eventId": row.event_id,
        "deliveryId": row.delivery_id,
        "eventType": row.event_type,
        "eventCreatedAt": ist_iso(row.event_created_at),
        "sequence": row.sequence,
        "source": row.source,
        "status": row.status,
        "error": row.error,
        "onboardingId": row.onboarding_external_id,
        "receivedAt": ist_iso(row.received_at),
        "processedAt": ist_iso(row.processed_at),
        "payload": payload,
    }


@router.get("/events")
def list_events(
    status: Optional[str] = None,
    event_type: Optional[str] = Query(None, alias="type"),
    source: Optional[str] = None,
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_wahrms_onboarding_view),
):
    query = db.query(WahrmsOnboardingWebhookEvent)
    if status:
        query = query.filter(WahrmsOnboardingWebhookEvent.status == status.lower())
    if event_type:
        query = query.filter(WahrmsOnboardingWebhookEvent.event_type == event_type)
    if source:
        query = query.filter(WahrmsOnboardingWebhookEvent.source == source.lower())
    total = query.count()
    rows = query.order_by(WahrmsOnboardingWebhookEvent.id.desc()).limit(limit).all()
    return {
        "items": [_event_payload(row) for row in rows],
        "total": total,
        "limit": limit,
        "checkpoint": checkpoint_snapshot(db),
    }


@router.post("/events/{event_id}/reprocess")
def reprocess_event(
    event_id: str,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    row = (
        db.query(WahrmsOnboardingWebhookEvent)
        .filter(WahrmsOnboardingWebhookEvent.event_id == event_id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Event not found.")
    row.status = "pending"
    row.error = None
    row.processed_at = None
    db.commit()
    background_tasks.add_task(process_webhook_event, row.id)
    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="REPROCESS_WAHRMS_ONBOARDING_EVENT",
        entity_type="WAHRMS_ONBOARDING_EVENT",
        entity_id=event_id,
    )
    return {"status": "queued", "eventId": event_id}


# ---------------------------------------------------------------------------
# Upstream onboarding settings
# ---------------------------------------------------------------------------
@router.get("/settings")
def get_onboarding_settings(
    db: Session = Depends(get_db),
    _: User = Depends(require_wahrms_onboarding_view),
):
    config = _config(db)
    try:
        with OnboardingClient(config) as client:
            payload = client.get_settings()
    except OnboardingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except OnboardingAPIError as exc:
        raise onboarding_http_error(exc)
    if isinstance(payload, dict):
        integration = get_integration_row(db)
        integration.settings_json = as_json(payload)
        integration.settings_synced_at = get_ist_now()
        db.commit()
    return as_json(payload)


@router.put("/settings")
def update_onboarding_settings(
    body: OnboardingSettingsUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_wahrms_onboarding_edit),
):
    config = _config(db)
    payload_body = body.model_dump(exclude_unset=True)
    try:
        with OnboardingClient(config) as client:
            payload = client.update_settings(payload_body)
    except OnboardingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except OnboardingAPIError as exc:
        raise onboarding_http_error(exc)
    if isinstance(payload, dict):
        integration = get_integration_row(db)
        integration.settings_json = as_json(payload)
        integration.settings_synced_at = get_ist_now()
        db.commit()
    _audit(
        db,
        current_user,
        action="UPDATE_WAHRMS_ONBOARDING_SETTINGS",
        entity_id=None,
        details="Updated upstream WA HRMS Onboarding settings: "
        + (", ".join(sorted(payload_body.keys())) or "no changes"),
        request=request,
    )
    return as_json(payload)


# ---------------------------------------------------------------------------
# Onboardings: list, quote, create, get, edit
# ---------------------------------------------------------------------------
@router.get("/onboardings")
def list_onboardings(
    stage: Optional[str] = None,
    agent: Optional[str] = None,
    search: Optional[str] = None,
    hold: Optional[bool] = None,
    db: Session = Depends(get_db),
    _: User = Depends(require_wahrms_onboarding_view),
):
    config = _config(db)
    try:
        with OnboardingClient(config) as client:
            payload = client.list_onboardings(
                stage=stage, agent=agent, search=search, hold=hold
            )
    except OnboardingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except OnboardingAPIError as exc:
        raise onboarding_http_error(exc)
    try:
        sync_onboarding_list(db, payload)
    except Exception:
        db.rollback()
        logger.exception("Could not mirror WA HRMS onboarding list")
    return as_json(payload)


@router.post("/quote")
def quote_onboarding(
    body: OnboardingQuoteRequest,
    db: Session = Depends(get_db),
    _: User = Depends(require_wahrms_onboarding_view),
):
    config = _config(db)
    try:
        with OnboardingClient(config) as client:
            payload = client.quote_onboarding(body.model_dump(exclude_none=True))
    except OnboardingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except OnboardingAPIError as exc:
        raise onboarding_http_error(exc)
    return as_json(payload)


@router.post("/onboardings", status_code=201)
def create_onboarding(
    body: OnboardingCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_wahrms_onboarding_edit),
):
    config = _config(db)
    try:
        with OnboardingClient(config) as client:
            payload = client.create_onboarding(body.model_dump(exclude_none=True))
    except OnboardingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except OnboardingAPIError as exc:
        raise onboarding_http_error(exc)

    onboarding_id = _onboarding_id_of(payload)
    _mirror_payload(db, payload)
    _audit(
        db,
        current_user,
        action="CREATE_WAHRMS_ONBOARDING",
        entity_id=onboarding_id,
        details=f"Created WA HRMS onboarding for {body.companyName}.",
        request=request,
    )
    return JSONResponse(status_code=201, content=as_json(payload))


@router.get("/onboardings/{onboarding_id}")
def get_onboarding(
    onboarding_id: str,
    db: Session = Depends(get_db),
    _: User = Depends(require_wahrms_onboarding_view),
):
    config = _config(db)
    try:
        with OnboardingClient(config) as client:
            payload = client.get_onboarding(onboarding_id)
    except OnboardingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except OnboardingAPIError as exc:
        raise onboarding_http_error(exc)
    _mirror_payload(db, payload)
    return as_json(payload)


@router.patch("/onboardings/{onboarding_id}")
def update_onboarding(
    onboarding_id: str,
    body: OnboardingUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_wahrms_onboarding_edit),
):
    config = _config(db)
    payload_body = body.model_dump(exclude_unset=True)
    try:
        with OnboardingClient(config) as client:
            payload = client.update_onboarding(onboarding_id, payload_body)
    except OnboardingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except OnboardingAPIError as exc:
        raise onboarding_http_error(exc)
    _mirror_payload(db, payload)
    _audit(
        db,
        current_user,
        action="UPDATE_WAHRMS_ONBOARDING",
        entity_id=onboarding_id,
        details="Edited WA HRMS onboarding fields: "
        + (", ".join(sorted(payload_body.keys())) or "none"),
        request=request,
    )
    return as_json(payload)


# ---------------------------------------------------------------------------
# Onboarding actions
# ---------------------------------------------------------------------------
@router.post("/onboardings/{onboarding_id}/payment-link/preview")
def preview_payment_link(
    onboarding_id: str,
    body: Optional[PaymentLinkPreviewRequest] = None,
    db: Session = Depends(get_db),
    _: User = Depends(require_wahrms_onboarding_view),
):
    config = _config(db)
    try:
        with OnboardingClient(config) as client:
            payload = client.preview_payment_link(
                onboarding_id, _optional_body(PaymentLinkPreviewRequest, body)
            )
    except OnboardingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except OnboardingAPIError as exc:
        raise onboarding_http_error(exc)
    return as_json(payload)


@router.post("/onboardings/{onboarding_id}/send-link")
def send_link(
    onboarding_id: str,
    request: Request,
    body: Optional[SendLinkRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_wahrms_onboarding_edit),
):
    config = _config(db)
    payload_body = _optional_body(SendLinkRequest, body)
    try:
        with OnboardingClient(config) as client:
            payload = client.send_link(onboarding_id, payload_body)
    except OnboardingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except OnboardingAPIError as exc:
        raise onboarding_http_error(exc)
    _audit(
        db,
        current_user,
        action="SEND_WAHRMS_ONBOARDING_LINK",
        entity_id=onboarding_id,
        details=f"Requested WA HRMS payment link (result: {payload.get('status') if isinstance(payload, dict) else 'ok'}).",
        request=request,
    )
    return as_json(payload)


@router.post("/onboardings/{onboarding_id}/resend-link")
def resend_link(
    onboarding_id: str,
    request: Request,
    body: Optional[ResendLinkRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_wahrms_onboarding_edit),
):
    config = _config(db)
    try:
        with OnboardingClient(config) as client:
            payload = client.resend_link(
                onboarding_id, _optional_body(ResendLinkRequest, body)
            )
    except OnboardingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except OnboardingAPIError as exc:
        raise onboarding_http_error(exc)
    _audit(
        db,
        current_user,
        action="RESEND_WAHRMS_ONBOARDING_LINK",
        entity_id=onboarding_id,
        details="Resent WA HRMS payment link.",
        request=request,
    )
    return as_json(payload)


@router.post("/onboardings/{onboarding_id}/revoke-link")
def revoke_link(
    onboarding_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_wahrms_onboarding_edit),
):
    config = _config(db)
    try:
        with OnboardingClient(config) as client:
            payload = client.revoke_link(onboarding_id)
    except OnboardingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except OnboardingAPIError as exc:
        raise onboarding_http_error(exc)
    _audit(
        db,
        current_user,
        action="REVOKE_WAHRMS_ONBOARDING_LINK",
        entity_id=onboarding_id,
        details="Revoked WA HRMS payment link.",
        request=request,
    )
    return as_json(payload)


@router.post("/onboardings/{onboarding_id}/link-expiry")
def update_link_expiry(
    onboarding_id: str,
    body: LinkExpiryRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_wahrms_onboarding_edit),
):
    config = _config(db)
    try:
        with OnboardingClient(config) as client:
            payload = client.update_link_expiry(onboarding_id, body.days)
    except OnboardingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except OnboardingAPIError as exc:
        raise onboarding_http_error(exc)
    _audit(
        db,
        current_user,
        action="UPDATE_WAHRMS_ONBOARDING_LINK_EXPIRY",
        entity_id=onboarding_id,
        details=f"Changed WA HRMS payment link expiry to {body.days} day(s).",
        request=request,
    )
    return as_json(payload)


@router.post("/onboardings/{onboarding_id}/start-trial")
def start_trial(
    onboarding_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_wahrms_onboarding_edit),
):
    config = _config(db)
    try:
        with OnboardingClient(config) as client:
            payload = client.start_trial(onboarding_id)
    except OnboardingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except OnboardingAPIError as exc:
        raise onboarding_http_error(exc)
    _audit(
        db,
        current_user,
        action="START_WAHRMS_ONBOARDING_TRIAL",
        entity_id=onboarding_id,
        details="Started WA HRMS free trial.",
        request=request,
    )
    return as_json(payload)


@router.post("/onboardings/{onboarding_id}/extend-trial")
def extend_trial(
    onboarding_id: str,
    body: ExtendTrialRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_wahrms_onboarding_edit),
):
    config = _config(db)
    try:
        with OnboardingClient(config) as client:
            payload = client.extend_trial(onboarding_id, body.days, body.reason)
    except OnboardingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except OnboardingAPIError as exc:
        raise onboarding_http_error(exc)
    _audit(
        db,
        current_user,
        action="EXTEND_WAHRMS_ONBOARDING_TRIAL",
        entity_id=onboarding_id,
        details=f"Requested trial extension of {body.days} day(s).",
        request=request,
    )
    return as_json(payload)


@router.post("/onboardings/{onboarding_id}/hold")
def set_hold(
    onboarding_id: str,
    body: HoldRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_wahrms_onboarding_edit),
):
    config = _config(db)
    try:
        with OnboardingClient(config) as client:
            payload = client.set_hold(onboarding_id, body.onHold, reason=body.reason)
    except OnboardingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except OnboardingAPIError as exc:
        raise onboarding_http_error(exc)
    mirror = (
        db.query(WahrmsOnboardingCase)
        .filter(WahrmsOnboardingCase.external_id == onboarding_id)
        .first()
    )
    if mirror is not None and isinstance(payload, dict) and "onHold" in payload:
        mirror.on_hold = bool(payload.get("onHold"))
        db.commit()
    _audit(
        db,
        current_user,
        action="HOLD_WAHRMS_ONBOARDING",
        entity_id=onboarding_id,
        details=f"Set WA HRMS onboarding hold={body.onHold}.",
        request=request,
    )
    return as_json(payload)


@router.post("/onboardings/{onboarding_id}/cancel")
def cancel_onboarding(
    onboarding_id: str,
    request: Request,
    body: Optional[CancelRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_wahrms_onboarding_edit),
):
    config = _config(db)
    reason = body.reason if body is not None else None
    try:
        with OnboardingClient(config) as client:
            payload = client.cancel_onboarding(onboarding_id, reason=reason)
    except OnboardingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except OnboardingAPIError as exc:
        raise onboarding_http_error(exc)
    _audit(
        db,
        current_user,
        action="CANCEL_WAHRMS_ONBOARDING",
        entity_id=onboarding_id,
        details="Cancelled WA HRMS onboarding.",
        request=request,
    )
    return as_json(payload)


@router.post("/onboardings/{onboarding_id}/notes")
def add_note(
    onboarding_id: str,
    body: AddNoteRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_wahrms_onboarding_edit),
):
    config = _config(db)
    try:
        with OnboardingClient(config) as client:
            payload = client.add_note(onboarding_id, body.note, body.channel)
    except OnboardingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except OnboardingAPIError as exc:
        raise onboarding_http_error(exc)
    _audit(
        db,
        current_user,
        action="ADD_WAHRMS_ONBOARDING_NOTE",
        entity_id=onboarding_id,
        details=f"Added WA HRMS onboarding note ({body.channel}).",
        request=request,
    )
    return as_json(payload)


@router.post("/onboardings/{onboarding_id}/send-form")
def send_form(
    onboarding_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_wahrms_onboarding_edit),
):
    config = _config(db)
    try:
        with OnboardingClient(config) as client:
            payload = client.send_form(onboarding_id)
    except OnboardingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except OnboardingAPIError as exc:
        raise onboarding_http_error(exc)
    _audit(
        db,
        current_user,
        action="SEND_WAHRMS_ONBOARDING_FORM",
        entity_id=onboarding_id,
        details="Sent WA HRMS onboarding form.",
        request=request,
    )
    return as_json(payload)


@router.post("/onboardings/{onboarding_id}/provision")
def provision_onboarding(
    onboarding_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_wahrms_onboarding_edit),
):
    config = _config(db)
    try:
        with OnboardingClient(config) as client:
            payload = client.provision(onboarding_id)
    except OnboardingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except OnboardingAPIError as exc:
        raise onboarding_http_error(exc)
    _audit(
        db,
        current_user,
        action="PROVISION_WAHRMS_ONBOARDING",
        entity_id=onboarding_id,
        details="Provisioned WA HRMS workspace.",
        request=request,
    )
    return as_json(payload)


@router.post("/onboardings/{onboarding_id}/complete")
def complete_onboarding(
    onboarding_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_wahrms_onboarding_edit),
):
    config = _config(db)
    try:
        with OnboardingClient(config) as client:
            payload = client.complete(onboarding_id)
    except OnboardingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except OnboardingAPIError as exc:
        raise onboarding_http_error(exc)
    _audit(
        db,
        current_user,
        action="COMPLETE_WAHRMS_ONBOARDING",
        entity_id=onboarding_id,
        details="Completed WA HRMS onboarding.",
        request=request,
    )
    return as_json(payload)
