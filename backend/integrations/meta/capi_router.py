"""Admin API for the tenant-scoped Meta Conversions API (CAPI) integration.

Every route resolves the authenticated user's tenant, enforces tenant scope on
the session and passes that tenant explicitly to the service layer. CAPI
credentials are tenant-owned ``IntegrationConfig`` keys; raw tokens are never
returned (only ``has_access_token`` / ``masked_access_token``).
"""

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from database import get_db
from models.user import User
from services.auth import require_roles
from services.tenant_context import tenant_of, tenant_scope

from .capi_config import save_capi_config
from .capi_schemas import (
    MetaCapiBackfillRequest,
    MetaCapiConfigUpdate,
    MetaCapiTestRequest,
)
from .capi_service import (
    backfill_initial_events,
    flush_pending_for_tenant,
    get_capi_status,
    list_capi_events,
    retry_capi_event,
    send_test_event,
)

router = APIRouter(prefix="/integrations/meta/capi", tags=["Meta Conversions API"])


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, LookupError):
        return HTTPException(status_code=404, detail=str(exc))
    return HTTPException(status_code=400, detail=str(exc))


@router.get("/status")
def get_meta_capi_status(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN", "MANAGER"])),
) -> Dict[str, Any]:
    tenant_id = tenant_of(current_user)
    with tenant_scope(db, tenant_id, enforce=True):
        return get_capi_status(db, tenant_id)


@router.put("/config")
def update_meta_capi_config(
    payload: MetaCapiConfigUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN"])),
) -> Dict[str, Any]:
    tenant_id = tenant_of(current_user)
    update = payload.model_dump(exclude_unset=True)
    with tenant_scope(db, tenant_id, enforce=True):
        try:
            save_capi_config(db, tenant_id, update)
        except ValueError as exc:
            raise _http_error(exc)
        return get_capi_status(db, tenant_id)


@router.post("/test")
def send_meta_capi_test_event(
    payload: Optional[MetaCapiTestRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN"])),
) -> Dict[str, Any]:
    tenant_id = tenant_of(current_user)
    lead_id = getattr(payload, "lead_id", None)
    with tenant_scope(db, tenant_id, enforce=True):
        try:
            return send_test_event(db, tenant_id, lead_id=lead_id)
        except (ValueError, LookupError) as exc:
            raise _http_error(exc)


@router.get("/events")
def list_meta_capi_events(
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN", "MANAGER"])),
) -> Dict[str, Any]:
    tenant_id = tenant_of(current_user)
    with tenant_scope(db, tenant_id, enforce=True):
        try:
            events = list_capi_events(db, tenant_id, status=status, limit=limit)
        except ValueError as exc:
            raise _http_error(exc)
    return {"events": events, "count": len(events)}


@router.post("/events/{event_id}/retry")
def retry_meta_capi_event(
    event_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN"])),
) -> Dict[str, Any]:
    tenant_id = tenant_of(current_user)
    with tenant_scope(db, tenant_id, enforce=True):
        try:
            event = retry_capi_event(db, tenant_id, event_id)
        except (ValueError, LookupError) as exc:
            raise _http_error(exc)
    return {"success": True, "event": event}


@router.post("/flush")
def flush_meta_capi_events(
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN"])),
) -> Dict[str, Any]:
    tenant_id = tenant_of(current_user)
    with tenant_scope(db, tenant_id, enforce=True):
        return flush_pending_for_tenant(db, tenant_id, limit=limit)


@router.post("/backfill")
def backfill_meta_capi_events(
    payload: Optional[MetaCapiBackfillRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN"])),
) -> Dict[str, Any]:
    tenant_id = tenant_of(current_user)
    days = getattr(payload, "days", 7)
    limit = getattr(payload, "limit", 200)
    with tenant_scope(db, tenant_id, enforce=True):
        try:
            return backfill_initial_events(db, tenant_id, days=days, limit=limit)
        except (ValueError, LookupError) as exc:
            raise _http_error(exc)
