from fastapi import APIRouter, Depends, Request, Response, Query, HTTPException, status
from sqlalchemy.orm import Session
from database import get_db
from config import settings
from services.tenant_context import tenant_scope
from services.tenant_integrations import resolve_tenant_by_whatsapp_phone
from .service import WhatsAppService

webhook_router = APIRouter(prefix="/whatsapp", tags=["WhatsApp Webhook"])


def _extract_phone_number_id(payload) -> str:
    if not isinstance(payload, dict):
        return ""
    for entry in payload.get("entry", []) or []:
        if not isinstance(entry, dict):
            continue
        for change in entry.get("changes", []) or []:
            if not isinstance(change, dict):
                continue
            value = change.get("value") or {}
            metadata = value.get("metadata") if isinstance(value, dict) else {}
            phone_id = (metadata or {}).get("phone_number_id")
            if phone_id:
                return str(phone_id)
        phone_id = entry.get("phone_number_id")
        if phone_id:
            return str(phone_id)
    return ""

@webhook_router.get("/webhook")
def verify_whatsapp_webhook(
    hub_mode: str = Query(None, alias="hub.mode"),
    hub_token: str = Query(None, alias="hub.verify_token"),
    hub_challenge: str = Query(None, alias="hub.challenge")
):
    """
    Webhook verification endpoint for Meta WhatsApp Cloud API.
    Responds with hub.challenge if hub.verify_token matches configured WHATSAPP_VERIFY_TOKEN.
    """
    challenge = WhatsAppService.provider.verify_webhook(hub_mode, hub_token, hub_challenge)
    if challenge:
        return Response(content=challenge, media_type="text/plain", status_code=200)
    raise HTTPException(status_code=403, detail="Webhook verification failed. Token mismatch.")

@webhook_router.post("/webhook")
async def receive_whatsapp_webhook(
    request: Request,
    db: Session = Depends(get_db)
):
    """
    Inbound webhook receiver for Meta WhatsApp Cloud API events.
    Receives incoming customer messages & delivery/read status updates.
    """
    try:
        payload = await request.json()
        phone_number_id = _extract_phone_number_id(payload)
        tenant_id = (
            resolve_tenant_by_whatsapp_phone(db, phone_number_id)
            or settings.LEGACY_TENANT_ID
        )
        with tenant_scope(db, tenant_id, enforce=True):
            WhatsAppService.process_inbound_webhook_payload(db, payload)
        return {"status": "success"}
    except Exception as e:
        return {"status": "error", "detail": str(e)}
