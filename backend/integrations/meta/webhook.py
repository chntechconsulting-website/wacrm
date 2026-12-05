import hashlib
import hmac
import json
import logging
import os
from typing import Any, Optional, List
from fastapi import APIRouter, Depends, Query, Request, Response, HTTPException, status
from sqlalchemy.orm import Session
from database import get_db
from config import settings
from models.user import User
from models.meta_page import MetaPage
from models.lead import Lead
from models.integration import IntegrationConfig, IntegrationLog
from services.auth import require_roles
from services.business_development_service import non_bd_lead_clause
from services.tenant_context import ensure_tenant_scope, tenant_of, tenant_scope
from services.tenant_integrations import (
    get_tenant_config,
    parse_config_data,
    resolve_tenant_by_meta_page,
)
from .config import MetaConfig
from .service import MetaLeadService
from .crypto import decrypt_token, mask_token
from .schemas import (
    MetaIntegrationStatusResponse,
    MetaPageCreate,
    MetaPageRefresh,
    MetaPageOut,
    MetaPageActionResponse
)

logger = logging.getLogger("meta_webhook")

router = APIRouter(prefix="/integrations/meta", tags=["Meta Lead Ads Integration"])


def _legacy_env_value(name: str, setting_value: str = "") -> str:
    """Return a legacy CHN env value without reading another tenant's row."""
    return (os.getenv(name) or setting_value or "").strip()


def _tenant_app_secret(db: Session, tenant_id: str) -> str:
    """Return the Meta app secret owned by one tenant.

    A non-CHN tenant never falls back to the legacy environment credentials.
    """
    row = get_tenant_config(
        db,
        tenant_id,
        "META",
        allow_legacy_fallback=(tenant_id == settings.LEGACY_TENANT_ID),
    )
    data = parse_config_data(row.config_data) if row else {}
    secret = str(data.get("app_secret") or "").strip()
    if not secret and tenant_id == settings.LEGACY_TENANT_ID:
        secret = _legacy_env_value("META_APP_SECRET", settings.META_APP_SECRET)
    return secret


def _valid_meta_signature(raw_body: bytes, header: Optional[str], secret: str) -> bool:
    if not secret:
        return False
    signature = str(header or "").strip()
    if not signature.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(
        secret.encode("utf-8"), raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(signature, expected)


def _meta_page_ids(entries: List[Any]) -> List[str]:
    """Collect every page id referenced by the webhook entries."""
    page_ids = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        entry_page_id = str(entry.get("id") or "").strip()
        if entry_page_id:
            page_ids.add(entry_page_id)
        changes = entry.get("changes") or []
        if not isinstance(changes, list):
            continue
        for change in changes:
            if not isinstance(change, dict):
                continue
            value = change.get("value") or {}
            if not isinstance(value, dict):
                continue
            change_page_id = str(value.get("page_id") or "").strip()
            if change_page_id:
                page_ids.add(change_page_id)
    return sorted(page_ids)

def _to_page_out(page: MetaPage) -> MetaPageOut:
    plain = decrypt_token(page.encrypted_access_token)
    return MetaPageOut(
        id=page.id,
        page_id=page.page_id,
        page_name=page.page_name,
        status=page.status,
        masked_token=mask_token(plain),
        category=page.category,
        lead_count=page.lead_count or 0,
        last_synced_at=page.last_synced_at,
        last_webhook_at=page.last_webhook_at,
        error_message=page.error_message,
        created_at=page.created_at,
        updated_at=page.updated_at
    )

def _log_hub_event(db: Session, event_type: str, status_val: str, message: str):
    try:
        from datetime import datetime
        log = IntegrationLog(
            integration_type="META",
            event_type=event_type,
            status=status_val,
            message=message,
            created_at=datetime.utcnow()
        )
        db.add(log)
        db.commit()
    except Exception as e:
        logger.error(f"Failed to write integration log: {e}")

@router.get("/webhook")
def verify_meta_webhook(
    hub_mode: Optional[str] = Query(None, alias="hub.mode"),
    hub_verify_token: Optional[str] = Query(None, alias="hub.verify_token"),
    hub_challenge: Optional[str] = Query(None, alias="hub.challenge"),
    db: Session = Depends(get_db),
):
    """
    Meta Webhook Verification Endpoint (GET).
    Called by Meta Developer platform when configuring Webhook subscriptions.

    Every tenant owns its Meta app and verify token. The GET request does not
    identify a page, so the offered token is matched against the configured
    tokens of all tenants. The legacy CHN environment token is also accepted so
    an older installation can still complete the subscription handshake.
    """
    tokens = set()
    rows = (
        db.query(IntegrationConfig)
        .filter(IntegrationConfig.integration_type == "META")
        .all()
    )
    for row in rows:
        data = parse_config_data(row.config_data)
        token = str(data.get("verify_token") or "").strip()
        if token:
            tokens.add(token)

    legacy_token = _legacy_env_value(
        "META_VERIFY_TOKEN", settings.META_VERIFY_TOKEN
    )
    if legacy_token:
        tokens.add(legacy_token)

    if (
        hub_mode == "subscribe"
        and hub_verify_token
        and any(
            hmac.compare_digest(str(hub_verify_token), token)
            for token in tokens
        )
    ):
        logger.info("Meta webhook challenge verified successfully")
        return Response(content=hub_challenge, media_type="text/plain", status_code=200)

    # Never log the offered or expected token: it is a webhook secret.
    logger.warning("Meta webhook verification failed")
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Verification token mismatch."
    )

@router.post("/webhook")
async def receive_meta_leadgen_webhook(
    request: Request,
    db: Session = Depends(get_db)
):
    """
    Meta Leadgen Webhook Endpoint (POST).
    Receives real-time leadgen event notifications from Facebook Lead Ads.

    The payload is rejected unless every referenced page belongs to exactly one
    tenant and the X-Hub-Signature-256 header matches that tenant's Meta app
    secret. An unknown or mixed page list never reaches lead ingestion.
    """
    raw_body = await request.body()
    try:
        payload = json.loads(raw_body or b"{}")
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid webhook JSON payload.",
        )
    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid webhook JSON payload.",
        )

    entries = payload.get("entry") or []
    if not isinstance(entries, list):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid webhook entry list.",
        )
    # Log only the envelope size; lead payloads contain personal data.
    logger.info("Received Meta webhook with %d entr(ies)", len(entries))

    page_ids = _meta_page_ids(entries)
    if not page_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook payload does not reference a Meta page.",
        )

    resolved_tenants = {}
    for page_id in page_ids:
        tenant_id = resolve_tenant_by_meta_page(db, page_id)
        if not tenant_id:
            logger.warning("Meta webhook rejected unknown page id %s", page_id)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Unknown Meta page.",
            )
        resolved_tenants[page_id] = tenant_id

    tenant_ids = set(resolved_tenants.values())
    if len(tenant_ids) != 1:
        logger.warning(
            "Meta webhook rejected mixed tenant page ids: %s",
            ", ".join(page_ids),
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Webhook entries span multiple tenants.",
        )
    tenant_id = tenant_ids.pop()

    app_secret = _tenant_app_secret(db, tenant_id)
    if not app_secret:
        logger.error(
            "Meta webhook rejected because no app secret is configured for "
            "tenant %s",
            tenant_id,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Webhook signature is not configured for this integration.",
        )

    if not _valid_meta_signature(
        raw_body,
        request.headers.get("X-Hub-Signature-256"),
        app_secret,
    ):
        logger.warning(
            "Meta webhook signature verification failed for tenant %s",
            tenant_id,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid webhook signature.",
        )

    processed_leads = []

    with tenant_scope(db, tenant_id, enforce=True):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            entry_page_id = str(entry.get("id") or "")
            changes = entry.get("changes", [])
            entry_leads = []
            for change in changes:
                if not isinstance(change, dict):
                    continue
                val = change.get("value", {})
                if not isinstance(val, dict):
                    continue
                leadgen_id = str(val.get("leadgen_id") or "")
                form_id = str(val.get("form_id") or "")
                # Page ID can be inside change value or entry level
                page_id = str(val.get("page_id") or entry_page_id or "")

                if leadgen_id:
                    lead = MetaLeadService.process_and_save_meta_lead(
                        db=db,
                        leadgen_id=leadgen_id,
                        form_id=form_id,
                        page_id=page_id
                    )
                    entry_leads.append({
                        "lead_id": lead.id,
                        "meta_lead_id": leadgen_id,
                        "page_id": page_id
                    })
                    processed_leads.append(entry_leads[-1])

            _log_hub_event(
                db=db,
                event_type="WEBHOOK_RECEIVED",
                status_val="SUCCESS" if entry_leads else "INFO",
                message=(
                    f"Meta webhook processed {len(entry_leads)} leads for "
                    f"tenant {tenant_id}."
                )
            )

    return {
        "status": "success",
        "processed_count": len(processed_leads),
        "processed_leads": processed_leads
    }

# ------------------------------------------------------------------------------
# MULTI-PAGE MANAGEMENT ENDPOINTS
# ------------------------------------------------------------------------------

@router.get("/pages", response_model=List[MetaPageOut])
def list_meta_pages(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN", "MANAGER"]))
):
    """
    Retrieves all connected Facebook Pages with masked tokens, status, and lead counters.
    """
    pages = MetaLeadService.get_all_pages(db)
    return [_to_page_out(p) for p in pages]

@router.post("/pages", response_model=MetaPageActionResponse)
def connect_new_meta_page(
    payload: MetaPageCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN"]))
):
    """
    Connects a new Facebook Page, securely storing its encrypted Page Access Token.
    Validates token with Meta Graph API.
    """
    success, msg, page, err_detail = MetaLeadService.connect_or_add_page(
        db=db,
        page_id=payload.page_id,
        access_token=payload.access_token,
        page_name=payload.page_name
    )

    _log_hub_event(
        db=db,
        event_type="PAGE_CONNECTED",
        status_val="SUCCESS" if success else "WARNING",
        message=f"Admin {current_user.username} added Facebook Page ID {payload.page_id}: {msg}"
    )

    return MetaPageActionResponse(
        success=success,
        message=msg,
        page=_to_page_out(page) if page else None,
        error_details=err_detail
    )

@router.post("/pages/{page_id}/sync", response_model=MetaPageActionResponse)
def sync_meta_page(
    page_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN", "MANAGER"]))
):
    """
    Synchronizes / tests connection for a specific connected Page independently.
    """
    success, msg, page, err_detail = MetaLeadService.sync_page(db=db, page_id=page_id)

    _log_hub_event(
        db=db,
        event_type="PAGE_SYNC",
        status_val="SUCCESS" if success else "ERROR",
        message=f"Page sync triggered for {page_id} by {current_user.username}: {msg}"
    )

    return MetaPageActionResponse(
        success=success,
        message=msg,
        page=_to_page_out(page) if page else None,
        error_details=err_detail
    )

@router.post("/pages/{page_id}/connect", response_model=MetaPageActionResponse)
def reconnect_meta_page(
    page_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN"]))
):
    """
    Activates / reconnects a previously disconnected Facebook Page.
    """
    success, msg, page = MetaLeadService.reconnect_page(db=db, page_id=page_id)
    if not success:
        raise HTTPException(status_code=404, detail=msg)

    _log_hub_event(
        db=db,
        event_type="PAGE_CONNECTED",
        status_val="SUCCESS",
        message=f"Page {page_id} reconnected by {current_user.username}."
    )

    return MetaPageActionResponse(
        success=True,
        message=msg,
        page=_to_page_out(page) if page else None
    )

@router.post("/pages/{page_id}/disconnect", response_model=MetaPageActionResponse)
def disconnect_meta_page(
    page_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN"]))
):
    """
    Disconnects a Facebook Page independently (pauses lead retrieval).
    """
    success, msg, page = MetaLeadService.disconnect_page(db=db, page_id=page_id)
    if not success:
        raise HTTPException(status_code=404, detail=msg)

    _log_hub_event(
        db=db,
        event_type="PAGE_DISCONNECTED",
        status_val="WARNING",
        message=f"Page {page_id} disconnected by {current_user.username}."
    )

    return MetaPageActionResponse(
        success=True,
        message=msg,
        page=_to_page_out(page) if page else None
    )

@router.post("/pages/{page_id}/refresh", response_model=MetaPageActionResponse)
def refresh_meta_page(
    page_id: str,
    payload: MetaPageRefresh,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN"]))
):
    """
    Refreshes a Page independently, optionally updating the Page Access Token.
    """
    success, msg, page, err_detail = MetaLeadService.refresh_page(
        db=db,
        page_id=page_id,
        new_access_token=payload.access_token
    )

    _log_hub_event(
        db=db,
        event_type="PAGE_REFRESHED",
        status_val="SUCCESS" if success else "ERROR",
        message=f"Page {page_id} refreshed by {current_user.username}: {msg}"
    )

    return MetaPageActionResponse(
        success=success,
        message=msg,
        page=_to_page_out(page) if page else None,
        error_details=err_detail
    )

@router.delete("/pages/{page_id}")
def delete_meta_page(
    page_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN"]))
):
    """
    Deletes a connected Facebook Page from the CRM.
    """
    deleted = MetaLeadService.delete_page(db=db, page_id=page_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Page ID '{page_id}' not found.")

    _log_hub_event(
        db=db,
        event_type="PAGE_DELETED",
        status_val="WARNING",
        message=f"Admin {current_user.username} deleted Facebook Page ID {page_id}."
    )

    return {"success": True, "message": f"Facebook Page ID '{page_id}' has been removed."}

# ------------------------------------------------------------------------------
# OVERALL STATUS ENDPOINT
# ------------------------------------------------------------------------------

@router.get("/status", response_model=MetaIntegrationStatusResponse)
def get_meta_integration_status(db: Session = Depends(get_db)):
    """
    Returns Meta Integration Status details, including connected pages summary.
    """
    # Legacy global Meta credentials: never count or list another tenant's
    # pages/leads through this public status feed.
    ensure_tenant_scope(db)
    pages = MetaLeadService.get_all_pages(db)
    connected_pages = [p for p in pages if p.status == "CONNECTED"]

    app_id = MetaConfig.get_app_id()
    version = MetaConfig.get_api_version()
    meta_leads_count = (
        db.query(Lead)
        .filter(
            Lead.source.in_(["META", "Meta Ads"]),
            non_bd_lead_clause(),
        )
        .count()
    )

    last_wh = MetaLeadService.get_last_webhook_time()
    last_sync = MetaLeadService.get_last_sync_time()

    is_configured = len(pages) > 0 or MetaConfig.is_configured()

    return MetaIntegrationStatusResponse(
        configured=is_configured,
        status="CONNECTED" if len(connected_pages) > 0 else ("NOT_CONNECTED" if not pages else "DISCONNECTED"),
        page_id=connected_pages[0].page_id if connected_pages else (pages[0].page_id if pages else None),
        app_id=app_id if app_id else None,
        api_version=version,
        total_meta_leads=meta_leads_count,
        total_pages_connected=len(connected_pages),
        pages=[_to_page_out(p) for p in pages],
        last_webhook_received=last_wh,
        last_sync=last_sync,
        message=f"Meta Ads active with {len(connected_pages)} connected Facebook Page(s)." if connected_pages else "No active Facebook Pages connected. Connect your Pages in Integration Hub."
    )
