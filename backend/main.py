import asyncio
import mimetypes
import os
import logging
import datetime
import jwt
from pathlib import Path
from typing import Optional, Dict, Any
from fastapi import FastAPI, APIRouter, Request, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import text

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("wacrm")

from config import settings
from database import engine, Base, SessionLocal, get_db
from models import User, Employee, CallLog
from sqlalchemy.orm import Session
import models
from services.auth import hash_password
from services.media_signing import (
    SignedUploadURLMiddleware,
    canonical_upload_path,
    decode_media_signature,
    split_canonical_path,
)
from services.tenant_storage import resolve_stored_upload
from services.tenant_context import (
    TenantIsolationError,
    ensure_tenant_scope,
    set_session_tenant,
    tenant_of,
)
from models.support import SupportInteraction
from models.document_sign import BdDocumentSign
from models.workflow import FinanceHandoff

from routers import (
    auth,
    profile,
    users,
    employees,
    leads,
    customers,
    brochure_enquiries,
    followups,
    call_notes,
    reports,
    crm_settings,
    integrations,
    ivr,
    whatsapp,
    employee_monitoring,
    delete_requests,
    activities,
    notifications,
    notification_ws,
    internal_chat,
    workflow,
    roles,
    doocti,
    field_visits,
    export,
    sales_targets,
    office_sim,
    mobile_calls,
    voice_gateway,
    team_insights,
    admin,
    finance,
    support,
    channel_partners,
    wahrms_onboarding,
    business_development,
    bd_document_sign,
    sales_lead,
    superadmin as superadmin_platform,
)

# Ensure upload directory exists
os.makedirs(settings.UPLOAD_DIR, exist_ok=True)

app = FastAPI(
    title="WaCRM API",
    description="Production-structured WaCRM API",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc"
)

# Optional error monitoring. Enabled only when SENTRY_DSN is configured.
if settings.SENTRY_DSN:
    try:
        import sentry_sdk

        sentry_sdk.init(
            dsn=settings.SENTRY_DSN,
            environment=settings.ENVIRONMENT,
            traces_sample_rate=0.1,
        )
        logger.info("Sentry error monitoring enabled")
    except ImportError:
        logger.warning(
            "SENTRY_DSN is set but sentry-sdk is not installed; monitoring disabled"
        )
    except Exception:
        logger.exception("Sentry initialization failed; monitoring disabled")


@app.get("/health", include_in_schema=False)
@app.get(f"{settings.API_V1_STR}/health", tags=["Health"])
def health_check():
    """Unauthenticated liveness/readiness probe for uptime monitoring."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return {
            "status": "ok",
            "service": "wacrm-api",
            "database": "ok",
            "time": datetime.datetime.utcnow().isoformat() + "Z",
        }
    except Exception:
        logger.exception("Health check failed")
        return JSONResponse(
            status_code=503,
            content={
                "status": "error",
                "service": "wacrm-api",
                "database": "unavailable",
            },
        )


@app.exception_handler(TenantIsolationError)
async def tenant_isolation_exception_handler(request: Request, exc: TenantIsolationError):
    # Do not reveal the other tenant's id or row existence.
    return JSONResponse(
        status_code=403,
        content={"detail": "Tenant isolation violation"},
    )

@app.middleware("http")
async def restrict_meta_reviewer(request: Request, call_next):
    """Keep the Meta App Review account inside its WhatsApp-only surface.

    This runs before the route handlers, so hiding navigation in the frontend
    is not the security boundary. A reviewer token can only call the WhatsApp
    inbox and read-only connection diagnostics, even if the role's permission
    matrix is edited by mistake later.
    """
    from services.reviewer_access import (
        is_meta_reviewer_role,
        reviewer_request_allowed,
    )

    path = request.url.path
    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        role = None
        try:
            payload = jwt.decode(
                token,
                settings.SECRET_KEY,
                algorithms=[settings.ALGORITHM],
            )
            role = payload.get("role")
        except jwt.PyJWTError:
            role = None

        if is_meta_reviewer_role(role) and not reviewer_request_allowed(
            request.method, path
        ):
            return JSONResponse(
                status_code=403,
                content={
                    "detail": (
                        "Meta reviewer access is limited to the WhatsApp "
                        "inbox and WhatsApp Connection status."
                    )
                },
            )

    return await call_next(request)


origins = [
    "http://www.wapluscrm.in",
    "https://www.wapluscrm.in",
    "http://wapluscrm.in",
    "https://wapluscrm.in",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost",
    "http://127.0.0.1",
]

origins = [
    origin.strip()
    for origin in (settings.CORS_ALLOW_ORIGINS or "").split(",")
    if origin.strip()
]

# Sign protected upload URLs in authenticated JSON responses. Added before
# CORS so CORS remains the outer middleware.
app.add_middleware(SignedUploadURLMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_origin_regex=settings.CORS_ALLOW_ORIGIN_REGEX or None,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Superadmin-Password-Change"],
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    """Apply browser hardening headers to every FastAPI response.

    The reverse proxy should add the same headers to static frontend assets;
    this middleware guarantees API, documentation and error responses cannot
    silently regress when a proxy config changes.
    """
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Permissions-Policy",
        "camera=(), microphone=(self), geolocation=(self), payment=()",
    )
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")

    forwarded = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if request.url.scheme == "https" or forwarded == "https":
        response.headers.setdefault(
            "Strict-Transport-Security",
            "max-age=31536000; includeSubDomains",
        )

    path = request.url.path
    if path in ("/docs", "/redoc", "/openapi.json"):
        # Swagger UI loads its own scripts; keep framing locked without
        # breaking the interactive documentation page.
        response.headers.setdefault("Content-Security-Policy", "frame-ancestors 'none'")
    else:
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
    return response

# Only tenant-bound signed URLs may read tenant-owned files. The old static
# mount is gone; stale public links fail closed instead of exposing files.
_MEDIA_OWNER_MODELS = {
    "profiles": Employee,
    "field_visits": Employee,
    "support_interactions": SupportInteraction,
    "finance_payment_proofs": FinanceHandoff,
    "bd_documents": BdDocumentSign,
}


@app.get("/uploads/{path:path}", include_in_schema=False)
async def block_unsigned_upload(path: str):
    return JSONResponse(status_code=404, content={"detail": "Not Found"})


@app.get("/api/media/{path:path}", include_in_schema=False)
def serve_signed_media(
    path: str,
    sig: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """Serve a tenant-owned upload for a valid, path-bound signature.

    The capability token is minted only while serialising an authenticated
    response. It binds the exact file path and tenant, and expires. The owner
    row is re-checked under the signed tenant so a token cannot be replayed for
    another tenant's employee, support interaction or finance handoff.
    """
    canonical = canonical_upload_path(f"/uploads/{path.lstrip('/')}")
    payload = decode_media_signature(sig)
    if not canonical or not payload or payload.get("path") != canonical:
        return JSONResponse(status_code=404, content={"detail": "Not Found"})

    tenant_id = str(payload["tenant_id"])
    category, owner_id, filename = split_canonical_path(canonical)
    owner_model = _MEDIA_OWNER_MODELS.get(category)
    if owner_model is None:
        return JSONResponse(status_code=404, content={"detail": "Not Found"})

    set_session_tenant(db, tenant_id, enforce=True)
    owner = db.query(owner_model).filter(owner_model.id == owner_id).first()
    if owner is None or tenant_of(owner) != tenant_id:
        return JSONResponse(status_code=404, content={"detail": "Not Found"})

    target = resolve_stored_upload(
        category, owner_id, filename, tenant_id
    )
    if target is None:
        return JSONResponse(status_code=404, content={"detail": "Not Found"})

    media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    # Return the pooled connection before streaming the file. The request-scoped
    # yield dependency keeps a session open until the entire response finishes,
    # so range/aborted media downloads would otherwise pin pool connections.
    db.close()
    return FileResponse(
        target,
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=300"},
    )

from integrations.meta.webhook import router as meta_webhook_router
from integrations.meta.capi_router import router as meta_capi_router
from integrations.website.router import router as website_lead_router
from integrations.whatsapp.webhook import webhook_router as whatsapp_webhook_router
from integrations.whatsapp_ads.webhook import router as whatsapp_ad_webhook_router
from integrations.whatsapp_ads.router import router as whatsapp_ad_leads_router
from integrations.whatsapp_coexistence.router import router as whatsapp_coexistence_router
from integrations.quotetask.router import router as quotetask_router
from integrations.waquote.router import router as waquote_router
from integrations.proforma.router import router as proforma_integration_router
from integrations.wahrms_channel_partner.webhook import webhook_router as wahrms_webhook_router
from integrations.wahrms_onboarding.webhook import webhook_router as wahrms_onboarding_webhook_router

# Register Routers
app.include_router(auth.router, prefix=settings.API_V1_STR)
app.include_router(profile.router, prefix=settings.API_V1_STR)
app.include_router(users.router, prefix=settings.API_V1_STR)
app.include_router(employees.router, prefix=settings.API_V1_STR)
app.include_router(leads.router, prefix=settings.API_V1_STR)
app.include_router(business_development.router, prefix=settings.API_V1_STR)
app.include_router(bd_document_sign.router, prefix=settings.API_V1_STR)
app.include_router(customers.router, prefix=settings.API_V1_STR)
app.include_router(brochure_enquiries.router, prefix=settings.API_V1_STR)
app.include_router(followups.router, prefix=settings.API_V1_STR)
app.include_router(call_notes.router, prefix=settings.API_V1_STR)
app.include_router(reports.router, prefix=settings.API_V1_STR)
app.include_router(crm_settings.router, prefix=settings.API_V1_STR)
app.include_router(export.router, prefix=settings.API_V1_STR)
app.include_router(integrations.router, prefix=settings.API_V1_STR)
app.include_router(ivr.router, prefix=settings.API_V1_STR)
app.include_router(whatsapp.router, prefix=settings.API_V1_STR)
app.include_router(employee_monitoring.router, prefix=settings.API_V1_STR)
app.include_router(team_insights.router, prefix=settings.API_V1_STR)
app.include_router(admin.router, prefix=settings.API_V1_STR)
app.include_router(field_visits.router, prefix=settings.API_V1_STR)
app.include_router(field_visits.router)  # Allow direct /api/field-visits endpoint
app.include_router(delete_requests.router, prefix=settings.API_V1_STR)
app.include_router(activities.router, prefix=settings.API_V1_STR)
app.include_router(activities.router)  # Allow direct /api/activities endpoint
app.include_router(notifications.router, prefix=settings.API_V1_STR)
# Browser notification sockets live at /ws/notifications (no /api prefix, so
# existing nginx/Vite /ws proxies work unchanged).
app.include_router(notification_ws.router)
# Internal Team Chat: private team conversations, DMs, pins and notifications.
app.include_router(internal_chat.router, prefix=settings.API_V1_STR)
app.include_router(internal_chat.ws_router)
app.include_router(meta_webhook_router, prefix=settings.API_V1_STR)
app.include_router(meta_capi_router, prefix=settings.API_V1_STR)
app.include_router(website_lead_router, prefix=settings.API_V1_STR)
app.include_router(whatsapp_webhook_router, prefix=settings.API_V1_STR)
app.include_router(whatsapp_ad_webhook_router, prefix=settings.API_V1_STR)
app.include_router(whatsapp_ad_webhook_router)  # Direct /webhook/whatsapp for non-/api proxies
app.include_router(whatsapp_ad_leads_router, prefix=settings.API_V1_STR)
app.include_router(whatsapp_coexistence_router, prefix=settings.API_V1_STR)
app.include_router(quotetask_router, prefix=settings.API_V1_STR)
app.include_router(waquote_router, prefix=settings.API_V1_STR)
app.include_router(proforma_integration_router, prefix=settings.API_V1_STR)
app.include_router(channel_partners.router, prefix=settings.API_V1_STR)
app.include_router(wahrms_onboarding.router, prefix=settings.API_V1_STR)
# WA HRMS calls this exact path. Also expose the /api alias so both the root
# nginx proxy and the API proxy work without changing the configured URL.
app.include_router(wahrms_webhook_router)
app.include_router(wahrms_webhook_router, prefix=settings.API_V1_STR)
app.include_router(wahrms_onboarding_webhook_router)
app.include_router(wahrms_onboarding_webhook_router, prefix=settings.API_V1_STR)
app.include_router(workflow.router, prefix=settings.API_V1_STR)
app.include_router(finance.router, prefix=settings.API_V1_STR)
app.include_router(finance.router, prefix="/api")
app.include_router(roles.router, prefix=settings.API_V1_STR)
app.include_router(sales_targets.router, prefix=settings.API_V1_STR)
app.include_router(sales_lead.router, prefix=settings.API_V1_STR)
app.include_router(office_sim.router, prefix=settings.API_V1_STR)
app.include_router(mobile_calls.router, prefix=settings.API_V1_STR)
app.include_router(voice_gateway.router, prefix=settings.API_V1_STR)
app.include_router(doocti.router, prefix=settings.API_V1_STR)
app.include_router(support.router, prefix=settings.API_V1_STR)
app.include_router(doocti.router, prefix="/api") # Allow /api/doocti/... paths
app.include_router(doocti.router, prefix="/api/v1") # Allow /api/v1/doocti/... paths
app.include_router(doocti.router)  # Also allow direct /doocti/... paths

# SaaS platform Super Admin API. Deliberately a separate namespace and a
# separate identity/session system from the company CRM routers above.
app.include_router(
    superadmin_platform.router,
    prefix=f"{settings.API_V1_STR}/superadmin",
)

crm_proxy_router = APIRouter(prefix="/crm", tags=["Doocti Direct CRM Proxy"])

@crm_proxy_router.get("/dispostion")
@crm_proxy_router.get("/disposition")
def crm_proxy_disposition(module: Optional[str] = None):
    from routers.doocti import get_call_statuses
    return get_call_statuses(module)

@crm_proxy_router.get("/get/leadstatus")
@crm_proxy_router.get("/leadstatus")
def crm_proxy_lead_status(module: Optional[str] = None):
    from routers.doocti import get_lead_statuses
    return get_lead_statuses(module)

def _save_provisional_webphone_call(
    db: Session,
    *,
    station: str,
    cust_phone: str,
    lead_id: Any,
    cli_number: str,
    provider_call_id: str,
) -> None:
    from routers.doocti import get_doocti_config
    from utils.timezone import get_ist_now

    ensure_tenant_scope(db)
    try:
        cfg = get_doocti_config(db)
        ext_map = cfg.get("extension_mapping") or {}
        emp_id = None
        if station and station in ext_map:
            emp_id = ext_map[station].get("employee_id")

        existing = db.query(CallLog).filter(CallLog.provider_call_id == provider_call_id).first()
        if not existing:
            new_log = CallLog(
                provider_call_id=provider_call_id,
                from_number=cli_number or station,
                to_number=cust_phone,
                call_direction="OUTBOUND",
                call_status="CONNECTING",
                provider="DOOCTI",
                employee_id=emp_id,
                lead_id=int(lead_id) if lead_id and str(lead_id).isdigit() else None,
                started_at=get_ist_now()
            )
            db.add(new_log)
            db.commit()
    except Exception as e:
        logger.warning(f"[Doocti Proxy] Error saving provisional call log: {e}")


@crm_proxy_router.post("/call")
async def crm_proxy_call(
    request: Request,
    db: Session = Depends(get_db)
):
    """
    Handles C2C Call Origination requests dispatched from DooCTI WebPhone iframe
    (POST /crm/call, POST /api/crm/call, POST /api/v1/crm/call).
    Returns 200 OK with uid so DooCTI WebPhone successfully starts call session without pausing agent.
    Also creates/updates active CallLog session in CRM DB.
    """
    try:
        body = await request.json()
    except Exception:
        body = {}

    station = str(body.get("station") or body.get("user_number") or "").strip()
    cust_phone = str(body.get("phone_number") or body.get("customer_number") or body.get("phone") or "").strip()
    cust_data = body.get("custdata") or {}
    lead_id = cust_data.get("lead_id") or body.get("entity_id") or body.get("lead_id")
    cli_number = str(body.get("cli_number") or body.get("caller_id") or "").strip()
    crm_uid = cust_data.get("crm_unique_id") or body.get("crm_unique_id")
    ts = int(datetime.datetime.now().timestamp() * 1000)
    provider_call_id = crm_uid or f"doocti_{station}_{cust_phone}_{ts}"

    # Record provisional CallLog if customer phone is provided. The sync DB
    # work runs in a worker thread so pool waits cannot freeze the event loop.
    if cust_phone:
        await asyncio.to_thread(
            _save_provisional_webphone_call,
            db,
            station=station,
            cust_phone=cust_phone,
            lead_id=lead_id,
            cli_number=cli_number,
            provider_call_id=provider_call_id,
        )

    return {
        "status": 200,
        "statusCode": 200,
        "success": True,
        "message": "Call initiated successfully",
        "uid": provider_call_id,
        "data": {
            "uid": provider_call_id,
            "station": station,
            "status": "INITIATED"
        }
    }

app.include_router(crm_proxy_router)
app.include_router(crm_proxy_router, prefix="/api")
app.include_router(crm_proxy_router, prefix="/api/v1")
app.include_router(crm_proxy_router, prefix=settings.API_V1_STR)

@app.on_event("startup")
async def startup_db_client():
    # This MUST stay async: Starlette runs sync startup handlers in a worker
    # thread, where asyncio.create_task() raises "no running event loop" and
    # silently skips every background scheduler (recording sync included).
    # Sync request handlers publish notification hints onto this loop.
    try:
        import asyncio
        from services.notification_ws_manager import notification_ws_manager
        from services.chat_ws_manager import internal_chat_ws_manager

        notification_ws_manager.bind_loop(asyncio.get_running_loop())
        internal_chat_ws_manager.bind_loop(asyncio.get_running_loop())
    except Exception as ex:
        print(f"Notification WebSocket manager bind skipped: {ex}")

    # Initialize Database Tables
    try:
        Base.metadata.create_all(bind=engine)
        print("Database tables created/verified successfully.")

        # The tenant-aware models require tenant_id columns on tables that
        # already existed before Phase 2. create_all() only creates missing
        # tables, so apply the additive tenancy migration before the first ORM
        # query. This is a no-op once the migration has been recorded.
        try:
            from services.tenancy_bootstrap import ensure_tenancy_schema

            tenancy_status = ensure_tenancy_schema(engine)
            if tenancy_status.get("error"):
                print(
                    "Tenancy bootstrap failed: "
                    f"{tenancy_status['error']} "
                    f"(see {tenancy_status['status_path']})"
                )
            elif tenancy_status.get("migration"):
                print(
                    "Tenancy bootstrap applied Phase 2 migration: "
                    f"{tenancy_status['migration']}"
                )
            else:
                print("Tenancy schema already present.")
        except Exception as tenancy_ex:
            print(f"Tenancy bootstrap check failed: {tenancy_ex}")

        # Ensure column schema synchronization for leads and call_logs tables
        from sqlalchemy import text

        # Additive WA HRMS Channel Partner settings columns. create_all() only
        # creates missing tables, so an existing singleton table needs ALTER.
        try:
            from sqlalchemy import inspect as sa_inspect

            inspector = sa_inspect(engine)
            if "channel_partner_integration" in inspector.get_table_names():
                existing_columns = {
                    column["name"]
                    for column in inspector.get_columns(
                        "channel_partner_integration"
                    )
                }
                missing_columns = {
                    "webhook_secret_encrypted": "TEXT NULL",
                    "webhook_secret_last4": "VARCHAR(8) NULL",
                }
                with engine.connect() as conn:
                    for column_name, column_type in missing_columns.items():
                        if column_name not in existing_columns:
                            conn.execute(
                                text(
                                    "ALTER TABLE channel_partner_integration "
                                    f"ADD COLUMN {column_name} {column_type}"
                                )
                            )
                            conn.commit()
                            print(
                                "Auto-added missing column "
                                f"'{column_name}' to 'channel_partner_integration'."
                            )
        except Exception as ex:
            print(f"Channel Partner settings schema check: {ex}")

        # Additive CRM review columns for channel partner applications.
        # Existing installations predate CRM-side approve/reject decisions.
        try:
            from sqlalchemy import inspect as sa_inspect

            inspector = sa_inspect(engine)
            if "channel_partner_applications" in inspector.get_table_names():
                existing_columns = {
                    column["name"]
                    for column in inspector.get_columns(
                        "channel_partner_applications"
                    )
                }
                missing_columns = {
                    "crm_review_status": "VARCHAR(30) NULL",
                    "crm_reviewed_by_id": "INT NULL",
                    "crm_reviewed_by_name": "VARCHAR(255) NULL",
                }
                with engine.connect() as conn:
                    for column_name, column_type in missing_columns.items():
                        if column_name not in existing_columns:
                            conn.execute(
                                text(
                                    "ALTER TABLE channel_partner_applications "
                                    f"ADD COLUMN {column_name} {column_type}"
                                )
                            )
                            conn.commit()
                            print(
                                "Auto-added missing column "
                                f"'{column_name}' to 'channel_partner_applications'."
                            )
        except Exception as ex:
            print(f"Channel Partner applications schema check: {ex}")

        # Additive white-label/domain metadata for installations whose
        # platform_companies table predates the tenant branding columns.
        try:
            from sqlalchemy import inspect as sa_inspect

            inspector = sa_inspect(engine)
            if "platform_companies" in inspector.get_table_names():
                existing_columns = {
                    column["name"]
                    for column in inspector.get_columns("platform_companies")
                }
                missing_columns = {
                    "brand_primary_color": "VARCHAR(20) NULL",
                    "brand_accent_color": "VARCHAR(20) NULL",
                    "login_header": "VARCHAR(255) NULL",
                    "domain_status": "VARCHAR(30) NOT NULL DEFAULT 'NOT_CONFIGURED'",
                    "domain_verified_at": "DATETIME NULL",
                    "domain_last_checked_at": "DATETIME NULL",
                }
                with engine.connect() as conn:
                    for column_name, column_type in missing_columns.items():
                        if column_name not in existing_columns:
                            conn.execute(
                                text(
                                    "ALTER TABLE platform_companies "
                                    f"ADD COLUMN {column_name} {column_type}"
                                )
                            )
                            conn.commit()
                            print(
                                "Auto-added missing column "
                                f"'{column_name}' to 'platform_companies'."
                            )
        except Exception as ex:
            print(f"Platform company schema check: {ex}")

        # Additive live device-call answer tracking for deployments whose
        # mobile_device_calls table was created by an earlier release.
        try:
            from sqlalchemy import inspect as sa_inspect

            inspector = sa_inspect(engine)
            if "mobile_device_calls" in inspector.get_table_names():
                existing_columns = {
                    column["name"]
                    for column in inspector.get_columns("mobile_device_calls")
                }
                if "answer_requested_at" not in existing_columns:
                    with engine.connect() as conn:
                        conn.execute(
                            text(
                                "ALTER TABLE mobile_device_calls "
                                "ADD COLUMN answer_requested_at DATETIME NULL"
                            )
                        )
                        conn.execute(
                            text(
                                "CREATE INDEX "
                                "ix_mobile_device_calls_answer_requested_at "
                                "ON mobile_device_calls (answer_requested_at)"
                            )
                        )
                        conn.commit()
                        print(
                            "Auto-added missing column "
                            "'answer_requested_at' to 'mobile_device_calls'."
                        )
        except Exception as ex:
            print(f"Mobile device call schema check: {ex}")

        with engine.connect() as conn:
            try:
                result = conn.execute(text("SHOW COLUMNS FROM leads"))
                columns = [row[0] for row in result.fetchall()]
                missing_cols = {
                    "country": "VARCHAR(100) DEFAULT 'India'",
                    "website_id": "VARCHAR(50) NULL",
                    "website_name": "VARCHAR(100) NULL",
                    "landing_page": "VARCHAR(255) NULL",
                    "quotetask_quotation_id": "VARCHAR(100) NULL",
                    "quotetask_quotation_number": "VARCHAR(100) NULL",
                    "quotetask_quotation_status": "VARCHAR(50) NULL",
                    "quotetask_quotation_amount": "FLOAT NULL",
                    "quotetask_quotation_url": "VARCHAR(255) NULL",
                    "quotetask_po_id": "VARCHAR(100) NULL",
                    "quotetask_po_number": "VARCHAR(100) NULL",
                    "quotetask_po_status": "VARCHAR(50) NULL",
                    "quotetask_synced_at": "DATETIME NULL",
                    "is_reinquiry": "BOOLEAN DEFAULT FALSE",
                    "reinquiry_count": "INT DEFAULT 0",
                    "total_enquiries": "INT DEFAULT 1",
                    "first_enquiry_date": "DATETIME NULL",
                    "latest_enquiry_date": "DATETIME NULL",
                    "previous_sources": "VARCHAR(255) NULL",
                    "latest_source": "VARCHAR(50) NULL",
                    "import_batch_id": "INT NULL",
                    "product_category": "VARCHAR(50) NULL",
                    "product_category_confirmed": "TINYINT(1) DEFAULT 0 NOT NULL",
                    "trial_start_date": "DATE NULL",
                    "trial_end_date": "DATE NULL",
                    "trial_support_employee_id": "INT NULL",
                    "support_employee_id": "INT NULL",
                    "channel_partner_lead_id": "VARCHAR(100) NULL",
                    "channel_partner_id": "VARCHAR(100) NULL",
                    "channel_partner_name": "VARCHAR(255) NULL",
                    "channel_partner_code": "VARCHAR(120) NULL",
                    "channel_partner_status": "VARCHAR(50) NULL",
                    "channel_partner_details_json": "JSON NULL",
                    "channel_partner_sync_status": "VARCHAR(20) NULL",
                    "channel_partner_last_synced_at": "DATETIME NULL",
                    "channel_partner_last_sync_error": "TEXT NULL",
                    "channel_partner_pending_status": "VARCHAR(50) NULL",
                    "channel_partner_pending_review_note": "TEXT NULL",
                    "channel_partner_status_updated_at": "DATETIME NULL",
                    "department_id": "VARCHAR(50) NULL"
                }
                for col_name, col_type in missing_cols.items():
                    if col_name not in columns:
                        conn.execute(text(f"ALTER TABLE leads ADD COLUMN {col_name} {col_type}"))
                        conn.commit()
                        print(f"Auto-added missing column '{col_name}' to 'leads' table.")
                try:
                    has_trial_index = bool(conn.execute(text(
                        "SELECT COUNT(*) FROM information_schema.statistics "
                        "WHERE table_schema = DATABASE() "
                        "AND table_name = 'leads' "
                        "AND index_name = 'ix_leads_trial_end_date'"
                    )).scalar())
                    if not has_trial_index:
                        conn.execute(text(
                            "ALTER TABLE leads ADD INDEX ix_leads_trial_end_date (trial_end_date)"
                        ))
                        conn.commit()
                        print("Added leads.trial_end_date index.")
                except Exception as ex:
                    print(f"Leads trial_end_date index check: {ex}")
                try:
                    has_trial_support_index = bool(conn.execute(text(
                        "SELECT COUNT(*) FROM information_schema.statistics "
                        "WHERE table_schema = DATABASE() "
                        "AND table_name = 'leads' "
                        "AND index_name = 'ix_leads_trial_support_employee_id'"
                    )).scalar())
                    if not has_trial_support_index:
                        conn.execute(text(
                            "ALTER TABLE leads ADD INDEX ix_leads_trial_support_employee_id (trial_support_employee_id)"
                        ))
                        conn.commit()
                        print("Added leads.trial_support_employee_id index.")
                except Exception as ex:
                    print(f"Leads trial_support_employee_id index check: {ex}")
                try:
                    has_support_index = bool(conn.execute(text(
                        "SELECT COUNT(*) FROM information_schema.statistics "
                        "WHERE table_schema = DATABASE() "
                        "AND table_name = 'leads' "
                        "AND index_name = 'ix_leads_support_employee_id'"
                    )).scalar())
                    if not has_support_index:
                        conn.execute(text(
                            "ALTER TABLE leads ADD INDEX ix_leads_support_employee_id (support_employee_id)"
                        ))
                        conn.commit()
                        print("Added leads.support_employee_id index.")
                except Exception as ex:
                    print(f"Leads support_employee_id index check: {ex}")
                try:
                    has_import_batch_index = bool(conn.execute(text(
                        "SELECT COUNT(*) FROM information_schema.statistics "
                        "WHERE table_schema = DATABASE() "
                        "AND table_name = 'leads' "
                        "AND index_name = 'ix_leads_import_batch_id'"
                    )).scalar())
                    if not has_import_batch_index:
                        conn.execute(text(
                            "ALTER TABLE leads ADD INDEX ix_leads_import_batch_id (import_batch_id)"
                        ))
                        conn.commit()
                        print("Added leads.import_batch_id index.")
                except Exception as ex:
                    print(f"Leads import_batch_id index check: {ex}")
                try:
                    has_cp_lead_index = bool(conn.execute(text(
                        "SELECT COUNT(*) FROM information_schema.statistics "
                        "WHERE table_schema = DATABASE() "
                        "AND table_name = 'leads' "
                        "AND index_name = 'ix_leads_channel_partner_lead_id'"
                    )).scalar())
                    if not has_cp_lead_index:
                        conn.execute(text(
                            "ALTER TABLE leads ADD UNIQUE INDEX ix_leads_channel_partner_lead_id (channel_partner_lead_id)"
                        ))
                        conn.commit()
                        print("Added leads.channel_partner_lead_id unique index.")
                except Exception as ex:
                    print(f"Leads channel_partner_lead_id index check: {ex}")
                try:
                    has_cp_partner_index = bool(conn.execute(text(
                        "SELECT COUNT(*) FROM information_schema.statistics "
                        "WHERE table_schema = DATABASE() "
                        "AND table_name = 'leads' "
                        "AND index_name = 'ix_leads_channel_partner_id'"
                    )).scalar())
                    if not has_cp_partner_index:
                        conn.execute(text(
                            "ALTER TABLE leads ADD INDEX ix_leads_channel_partner_id (channel_partner_id)"
                        ))
                        conn.commit()
                        print("Added leads.channel_partner_id index.")
                except Exception as ex:
                    print(f"Leads channel_partner_id index check: {ex}")
                try:
                    has_cp_sync_index = bool(conn.execute(text(
                        "SELECT COUNT(*) FROM information_schema.statistics "
                        "WHERE table_schema = DATABASE() "
                        "AND table_name = 'leads' "
                        "AND index_name = 'ix_leads_channel_partner_sync_status'"
                    )).scalar())
                    if not has_cp_sync_index:
                        conn.execute(text(
                            "ALTER TABLE leads ADD INDEX ix_leads_channel_partner_sync_status (channel_partner_sync_status)"
                        ))
                        conn.commit()
                        print("Added leads.channel_partner_sync_status index.")
                except Exception as ex:
                    print(f"Leads channel_partner_sync_status index check: {ex}")
                try:
                    has_dept_index = bool(conn.execute(text(
                        "SELECT COUNT(*) FROM information_schema.statistics "
                        "WHERE table_schema = DATABASE() "
                        "AND table_name = 'leads' "
                        "AND index_name = 'ix_leads_department_id'"
                    )).scalar())
                    if not has_dept_index:
                        conn.execute(text(
                            "ALTER TABLE leads ADD INDEX ix_leads_department_id (department_id)"
                        ))
                        conn.commit()
                        print("Added leads.department_id index.")
                except Exception as ex:
                    print(f"Leads department_id index check: {ex}")

                # One-time, idempotent Support ownership backfill. Existing
                # converted customers keep their current handoff owner, but the
                # dedicated owner column and active assignment mapping are
                # populated so reassignment/history work without breaking the
                # assignment that is already in production.
                try:
                    conn.execute(text(
                        "UPDATE leads l "
                        "JOIN ( "
                        "  SELECT sh.lead_id, sh.assigned_agent_id "
                        "  FROM support_handoffs sh "
                        "  JOIN ( "
                        "    SELECT lead_id, MAX(id) AS max_id "
                        "    FROM support_handoffs GROUP BY lead_id "
                        "  ) latest ON latest.max_id = sh.id "
                        ") h ON h.lead_id = l.id "
                        "SET l.support_employee_id = h.assigned_agent_id "
                        "WHERE l.support_employee_id IS NULL "
                        "  AND h.assigned_agent_id IS NOT NULL "
                        "  AND UPPER(l.status) IN ('CONVERTED_TO_SUPPORT','CONVERTED TO SUPPORT')"
                    ))
                    conn.execute(text(
                        "INSERT INTO support_client_assignments "
                        "(lead_id, customer_id, support_handoff_id, employee_id, "
                        " previous_employee_id, assigned_by_employee_id, assigned_by_user_id, "
                        " source, reason, status, assigned_at, ended_at, end_reason, "
                        " created_at, updated_at) "
                        "SELECT l.id, sh.customer_id, sh.id, sh.assigned_agent_id, "
                        "       NULL, sh.support_manager_id, NULL, "
                        "       'MIGRATION', 'Backfilled existing Support assignment', "
                        "       'ACTIVE', COALESCE(sh.updated_at, sh.created_at), NULL, NULL, "
                        "       COALESCE(sh.created_at, sh.updated_at), COALESCE(sh.updated_at, sh.created_at) "
                        "FROM leads l "
                        "JOIN support_handoffs sh ON sh.id = ( "
                        "  SELECT MAX(sh2.id) FROM support_handoffs sh2 WHERE sh2.lead_id = l.id "
                        ") "
                        "WHERE l.support_employee_id = sh.assigned_agent_id "
                        "  AND sh.assigned_agent_id IS NOT NULL "
                        "  AND NOT EXISTS ( "
                        "    SELECT 1 FROM support_client_assignments sca "
                        "    WHERE sca.lead_id = l.id AND sca.status = 'ACTIVE' "
                        "  )"
                    ))
                    conn.commit()
                except Exception as ex:
                    print(f"Support assignment backfill skipped: {ex}")
            except Exception as ex:
                print(f"Leads column sync check: {ex}")

            # Call logs table schema sync
            try:
                for col_sql in [
                    "ALTER TABLE call_logs ADD COLUMN transcript TEXT NULL",
                    "ALTER TABLE call_logs ADD COLUMN ai_summary TEXT NULL",
                    "ALTER TABLE call_logs ADD COLUMN sentiment VARCHAR(50) NULL",
                    "ALTER TABLE call_logs ADD COLUMN product_category VARCHAR(50) NULL",
                    "ALTER TABLE call_logs ADD COLUMN sim_account_id VARCHAR(100) NULL",
                    "ALTER TABLE call_logs ADD COLUMN sim_label VARCHAR(100) NULL",
                    "ALTER TABLE call_logs ADD COLUMN sim_slot INT NULL",
                    "ALTER TABLE call_logs ADD COLUMN recording_id VARCHAR(150) NULL",
                    "ALTER TABLE call_logs ADD COLUMN recording_duration_seconds INT NULL",
                    "ALTER TABLE call_logs ADD COLUMN recording_source VARCHAR(30) NULL",
                    "ALTER TABLE call_logs ADD COLUMN recording_attached_at DATETIME NULL",
                    "ALTER TABLE call_logs ADD COLUMN recording_status VARCHAR(40) NULL",
                    "ALTER TABLE call_logs ADD COLUMN recording_status_detail VARCHAR(255) NULL",
                    "ALTER TABLE call_logs ADD COLUMN recording_checksum VARCHAR(64) NULL",
                    "ALTER TABLE call_logs ADD COLUMN recording_file_size_bytes INT NULL",
                    "ALTER TABLE call_logs ADD COLUMN recording_version VARCHAR(100) NULL",
                    "ALTER TABLE call_logs ADD COLUMN recording_verified_at DATETIME NULL",
                    "ALTER TABLE call_logs ADD COLUMN recording_consent_at DATETIME NULL",
                    "ALTER TABLE call_logs ADD COLUMN native_call_reference VARCHAR(100) NULL",
                    "ALTER TABLE call_logs ADD COLUMN customer_poc_id INT NULL",
                    "ALTER TABLE call_logs ADD COLUMN call_origin VARCHAR(50) NULL",
                    "ALTER TABLE call_logs ADD COLUMN remote_call_request_id VARCHAR(80) NULL",
                    "ALTER TABLE call_logs ADD INDEX ix_call_logs_recording_id (recording_id)",
                    "ALTER TABLE call_logs ADD INDEX ix_call_logs_customer_poc_id (customer_poc_id)",
                    "ALTER TABLE call_logs ADD INDEX ix_call_logs_remote_call_request_id (remote_call_request_id)"
                ]:
                    try:
                        conn.execute(text(col_sql))
                        conn.commit()
                    except Exception:
                        pass

                # Native Android call-log identity. Legacy history rows stored
                # the reference in provider_call_id; backfill only those provable
                # rows, then add the unique index that makes concurrent live and
                # history ingestion idempotent.
                try:
                    conn.execute(text(
                        "UPDATE call_logs SET native_call_reference = provider_call_id "
                        "WHERE native_call_reference IS NULL "
                        "AND provider IN ('MOBILE_SIM', 'DIRECT_DIAL') "
                        "AND provider_call_id LIKE 'MOBILE\\_%'"
                    ))
                    conn.commit()
                except Exception as ex:
                    print(f"Call logs native-reference backfill skipped: {ex}")
                try:
                    has_native_index = bool(conn.execute(text(
                        "SELECT COUNT(*) FROM information_schema.statistics "
                        "WHERE table_schema = DATABASE() "
                        "AND table_name = 'call_logs' "
                        "AND index_name = 'ix_call_logs_native_call_reference'"
                    )).scalar())
                    if not has_native_index:
                        conn.execute(text(
                            "ALTER TABLE call_logs ADD UNIQUE INDEX "
                            "ix_call_logs_native_call_reference "
                            "(native_call_reference)"
                        ))
                        conn.commit()
                        print("Added unique call_logs.native_call_reference index.")
                except Exception as ex:
                    # Loud on purpose: without this index concurrent live and
                    # history requests lose the database-level dedupe guard.
                    print(f"Call logs native-reference unique index NOT created: {ex}")
            except Exception as ex:
                print(f"Call logs column sync check: {ex}")

            # Support interaction -> customer POC link (additive). The
            # customer_pocs table itself is created by create_all above.
            try:
                result = conn.execute(text("SHOW COLUMNS FROM support_interactions"))
                si_cols = [row[0] for row in result.fetchall()]
                if "customer_poc_id" not in si_cols:
                    conn.execute(text(
                        "ALTER TABLE support_interactions "
                        "ADD COLUMN customer_poc_id INT NULL"
                    ))
                    conn.commit()
                    print(
                        "Auto-added missing column 'customer_poc_id' "
                        "to 'support_interactions' table."
                    )
                try:
                    conn.execute(text(
                        "ALTER TABLE support_interactions ADD INDEX "
                        "ix_support_interactions_customer_poc_id (customer_poc_id)"
                    ))
                    conn.commit()
                except Exception:
                    pass
            except Exception as ex:
                print(f"Support interactions column sync check: {ex}")

            # employees table schema sync for additive self-service profile fields
            try:
                result = conn.execute(text("SHOW COLUMNS FROM employees"))
                emp_cols = [row[0] for row in result.fetchall()]
                missing_emp_cols = {
                    "photo_url": "VARCHAR(500) NULL",
                    "date_of_birth": "DATE NULL",
                    "gender": "VARCHAR(30) NULL",
                    "address": "TEXT NULL",
                    "date_of_joining": "DATE NULL",
                }
                for col_name, col_type in missing_emp_cols.items():
                    if col_name not in emp_cols:
                        conn.execute(
                            text(
                                f"ALTER TABLE employees "
                                f"ADD COLUMN {col_name} {col_type}"
                            )
                        )
                        conn.commit()
                        print(
                            "Auto-added missing column "
                            f"'{col_name}' to 'employees' table."
                        )
            except Exception as ex:
                print(f"Employees column sync check: {ex}")

            # employee_office_sim table schema sync (incremental call-log sync)
            try:
                result = conn.execute(text("SHOW COLUMNS FROM employee_office_sim"))
                sim_cols = [row[0] for row in result.fetchall()]
                if sim_cols:
                    missing_sim_cols = {
                        "sync_status": (
                            "VARCHAR(30) NOT NULL DEFAULT 'NOT_CONFIGURED'"
                        ),
                        "sync_activated_at": "DATETIME NULL",
                        "sync_baseline_date_ms": "BIGINT NULL",
                        "sync_baseline_id": "BIGINT NULL",
                        "sync_watermark_date_ms": "BIGINT NULL",
                        "sync_watermark_id": "BIGINT NULL",
                        "last_successful_sync_at": "DATETIME NULL",
                    }
                    for col_name, col_type in missing_sim_cols.items():
                        if col_name not in sim_cols:
                            conn.execute(
                                text(
                                    f"ALTER TABLE employee_office_sim "
                                    f"ADD COLUMN {col_name} {col_type}"
                                )
                            )
                            conn.commit()
                            print(
                                "Auto-added missing column "
                                f"'{col_name}' to 'employee_office_sim'."
                            )
            except Exception as ex:
                print(f"Office SIM column sync check: {ex}")

            # lead_assignments table schema sync
            try:
                result = conn.execute(text("SHOW COLUMNS FROM lead_assignments"))
                la_cols = [row[0] for row in result.fetchall()]
                if "assignment_method" not in la_cols:
                    conn.execute(text("ALTER TABLE lead_assignments ADD COLUMN assignment_method VARCHAR(50) DEFAULT 'MANUAL'"))
                    conn.commit()
                if "notes" not in la_cols:
                    conn.execute(text("ALTER TABLE lead_assignments ADD COLUMN notes TEXT NULL"))
                    conn.commit()
                conn.execute(text("ALTER TABLE lead_assignments MODIFY COLUMN assigned_by INT NULL"))
                conn.commit()
                print("Lead assignments table schema synchronized successfully.")
            except Exception as ex:
                print(f"Lead assignments column sync check: {ex}")

            # auto_assign_configs dedicated WhatsApp lead owner. create_all()
            # does not add columns to an existing table, so older databases
            # need this explicit, idempotent migration.
            try:
                result = conn.execute(text("SHOW COLUMNS FROM auto_assign_configs"))
                aac_cols = [row[0] for row in result.fetchall()]
                if "whatsapp_assignee_id" not in aac_cols:
                    conn.execute(text(
                        "ALTER TABLE auto_assign_configs "
                        "ADD COLUMN whatsapp_assignee_id INT NULL"
                    ))
                    conn.commit()
                    print(
                        "Auto-added missing column 'whatsapp_assignee_id' "
                        "to 'auto_assign_configs'."
                    )
                if "whatsapp_ads_assignee_id" not in aac_cols:
                    conn.execute(text(
                        "ALTER TABLE auto_assign_configs "
                        "ADD COLUMN whatsapp_ads_assignee_id INT NULL"
                    ))
                    conn.commit()
                    print(
                        "Auto-added missing column 'whatsapp_ads_assignee_id' "
                        "to 'auto_assign_configs'."
                    )
            except Exception as ex:
                print(f"Auto-assign config column sync check: {ex}")

            # excel_import_batches table schema sync for importer audit fields.
            # create_all() does not add columns to an existing table, so these
            # must be added explicitly for databases created before importer
            # tracking existed.
            try:
                result = conn.execute(
                    text("SHOW COLUMNS FROM excel_import_batches")
                )
                eib_cols = [row[0] for row in result.fetchall()]
                missing_eib_cols = {
                    "imported_by": "INT NULL",
                    "imported_by_name": "VARCHAR(100) NULL",
                    "department_id": "VARCHAR(50) NULL",
                }
                for col_name, col_type in missing_eib_cols.items():
                    if col_name not in eib_cols:
                        conn.execute(text(
                            f"ALTER TABLE excel_import_batches "
                            f"ADD COLUMN {col_name} {col_type}"
                        ))
                        conn.commit()
                        print(
                            "Auto-added missing column "
                            f"'{col_name}' to 'excel_import_batches'."
                        )
                eib_index_result = conn.execute(
                    text("SHOW INDEX FROM excel_import_batches")
                )
                eib_indexes = {
                    row[2] for row in eib_index_result.fetchall()
                }
                if "ix_excel_import_batches_imported_by" not in eib_indexes:
                    conn.execute(text(
                        "ALTER TABLE excel_import_batches ADD INDEX "
                        "ix_excel_import_batches_imported_by (imported_by)"
                    ))
                    conn.commit()
                    print(
                        "Auto-added missing index "
                        "'ix_excel_import_batches_imported_by'."
                    )
                if "ix_excel_import_batches_department_id" not in eib_indexes:
                    conn.execute(text(
                        "ALTER TABLE excel_import_batches ADD INDEX "
                        "ix_excel_import_batches_department_id (department_id)"
                    ))
                    conn.commit()
                    print(
                        "Auto-added missing index "
                        "'ix_excel_import_batches_department_id'."
                    )
                print("Excel import batches table schema synchronized successfully.")
            except Exception as ex:
                print(f"Excel import batches column sync check: {ex}")

            # Payment / Finance handoff schema sync for the proforma payment
            # workflow. RevenueService reads these models on every Sales
            # dashboard request, so a missing additive column would break the
            # dashboard even when the underlying data is intact.
            try:
                result = conn.execute(text("SHOW COLUMNS FROM payments"))
                payment_cols = [row[0] for row in result.fetchall()]
                if "proforma_id" not in payment_cols:
                    conn.execute(
                        text("ALTER TABLE payments ADD COLUMN proforma_id INT NULL")
                    )
                    conn.commit()
                    print(
                        "Auto-added missing column 'proforma_id' to 'payments'."
                    )
                payment_indexes = {
                    row[2]
                    for row in conn.execute(
                        text("SHOW INDEX FROM payments")
                    ).fetchall()
                }
                if "ix_payments_proforma_id" not in payment_indexes:
                    conn.execute(
                        text(
                            "ALTER TABLE payments ADD INDEX "
                            "ix_payments_proforma_id (proforma_id)"
                        )
                    )
                    conn.commit()
                    print(
                        "Auto-added missing index 'ix_payments_proforma_id'."
                    )
            except Exception as ex:
                print(f"Payments column sync check: {ex}")

            try:
                result = conn.execute(text("SHOW COLUMNS FROM finance_handoffs"))
                fh_cols = [row[0] for row in result.fetchall()]
                missing_fh_cols = {
                    "finance_verification_status": "VARCHAR(50) NULL",
                    "finance_verified_by_id": "INT NULL",
                    "finance_verified_at": "DATETIME NULL",
                    "payment_reference": "VARCHAR(150) NULL",
                    "payment_link": "VARCHAR(500) NULL",
                    "payment_link_status": "VARCHAR(30) NULL",
                    "payment_link_sent_at": "DATETIME NULL",
                    "payment_link_error": "TEXT NULL",
                    "support_conversion_status": "VARCHAR(50) NULL",
                    "clarification_reason": "TEXT NULL",
                    "rejection_reason": "TEXT NULL",
                    "submitted_at": "DATETIME NULL",
                    "payment_proof_url": "VARCHAR(500) NULL",
                }
                for col_name, col_type in missing_fh_cols.items():
                    if col_name not in fh_cols:
                        conn.execute(
                            text(
                                f"ALTER TABLE finance_handoffs "
                                f"ADD COLUMN {col_name} {col_type}"
                            )
                        )
                        conn.commit()
                        print(
                            "Auto-added missing column "
                            f"'{col_name}' to 'finance_handoffs'."
                        )
            except Exception as ex:
                print(f"Finance handoff column sync check: {ex}")

            # lead_activities table schema sync
            try:
                result = conn.execute(text("SHOW COLUMNS FROM lead_activities"))
                act_cols = [row[0] for row in result.fetchall()]
                missing_act_cols = {
                    "customer_id": "INT NULL",
                    "employee_id": "INT NULL",
                    "related_entity_type": "VARCHAR(50) NULL",
                    "related_entity_id": "INT NULL",
                    "department": "VARCHAR(30) NULL"
                }
                for col_name, col_type in missing_act_cols.items():
                    if col_name not in act_cols:
                        conn.execute(text(f"ALTER TABLE lead_activities ADD COLUMN {col_name} {col_type}"))
                        conn.commit()
                conn.execute(text("ALTER TABLE lead_activities MODIFY COLUMN lead_id INT NULL"))
                conn.commit()
                act_idx_result = conn.execute(text("SHOW INDEX FROM lead_activities"))
                act_indexes = {row[2] for row in act_idx_result.fetchall()}
                if "ix_lead_activities_department" not in act_indexes:
                    conn.execute(text(
                        "ALTER TABLE lead_activities ADD INDEX "
                        "ix_lead_activities_department (department)"
                    ))
                    conn.commit()
                    print("Auto-added missing index 'ix_lead_activities_department'.")
                print("Lead activities table schema synchronized successfully.")
            except Exception as ex:
                print(f"Lead activities column sync check: {ex}")

            # followups table schema sync for automatic reminders and
            # immutable department ownership snapshots.
            try:
                result = conn.execute(text("SHOW COLUMNS FROM followups"))
                fu_cols = [row[0] for row in result.fetchall()]
                missing_fu_cols = {
                    "reminder_sent": "BOOLEAN DEFAULT FALSE NOT NULL",
                    "reminder_sent_at": "DATETIME NULL",
                    "snoozed_until": "DATETIME NULL",
                    "reminder_dismissed": "BOOLEAN DEFAULT FALSE NOT NULL",
                    "creator_department": "VARCHAR(30) NULL",
                    "assigned_department": "VARCHAR(30) NULL",
                    "owner_department": "VARCHAR(30) NULL",
                    # Call-linked follow-ups and completion/cancellation audit.
                    "call_id": "INT NULL",
                    "followup_type": "VARCHAR(20) NOT NULL DEFAULT 'CALL'",
                    "completed_at": "DATETIME NULL",
                    "completed_by": "INT NULL",
                    "cancelled_at": "DATETIME NULL",
                    "cancelled_by": "INT NULL",
                    "cancel_reason": "TEXT NULL",
                    # Creator-based reminder ownership snapshot.
                    "reminder_owner_id": "INT NULL",
                }
                for col_name, col_type in missing_fu_cols.items():
                    if col_name not in fu_cols:
                        conn.execute(text(f"ALTER TABLE followups ADD COLUMN {col_name} {col_type}"))
                        conn.commit()
                        print(f"Auto-added missing column '{col_name}' to 'followups' table.")
                idx_result = conn.execute(text("SHOW INDEX FROM followups"))
                fu_indexes = {row[2] for row in idx_result.fetchall()}
                for index_name, index_sql in [
                    (
                        "ix_followups_creator_department",
                        "ALTER TABLE followups ADD INDEX ix_followups_creator_department (creator_department)",
                    ),
                    (
                        "ix_followups_assigned_department",
                        "ALTER TABLE followups ADD INDEX ix_followups_assigned_department (assigned_department)",
                    ),
                    (
                        "ix_followups_owner_department",
                        "ALTER TABLE followups ADD INDEX ix_followups_owner_department (owner_department)",
                    ),
                    (
                        "ix_followups_call_id",
                        "ALTER TABLE followups ADD INDEX ix_followups_call_id (call_id)",
                    ),
                    (
                        "ix_followups_call_status_date",
                        "ALTER TABLE followups ADD INDEX ix_followups_call_status_date (call_id, status, followup_date)",
                    ),
                    (
                        "ix_followups_reminder_owner_id",
                        "ALTER TABLE followups ADD INDEX ix_followups_reminder_owner_id (reminder_owner_id)",
                    ),
                    (
                        "ix_followups_reminder_owner_status_date",
                        "ALTER TABLE followups ADD INDEX ix_followups_reminder_owner_status_date (reminder_owner_id, status, followup_date)",
                    ),
                ]:
                    if index_name not in fu_indexes:
                        conn.execute(text(index_sql))
                        conn.commit()
                        print(f"Auto-added missing index '{index_name}' to 'followups' table.")
            except Exception as ex:
                print(f"Followups column sync check: {ex}")

            # notifications entity attribution for precise, duplicate-free
            # follow-up reminder dedupe.
            try:
                result = conn.execute(text("SHOW COLUMNS FROM notifications"))
                notif_cols = [row[0] for row in result.fetchall()]
                missing_notif_cols = {
                    "entity_type": "VARCHAR(50) NULL",
                    "entity_id": "INT NULL",
                    "event_data": "JSON NULL",
                    "popup_delivered_at": "DATETIME NULL",
                }
                for col_name, col_type in missing_notif_cols.items():
                    if col_name not in notif_cols:
                        conn.execute(text(
                            f"ALTER TABLE notifications ADD COLUMN {col_name} {col_type}"
                        ))
                        conn.commit()
                        print(f"Auto-added missing column '{col_name}' to 'notifications' table.")
                notif_idx_result = conn.execute(text("SHOW INDEX FROM notifications"))
                notif_indexes = {row[2] for row in notif_idx_result.fetchall()}
                if "ix_notifications_user_type_entity" not in notif_indexes:
                    conn.execute(text(
                        "ALTER TABLE notifications ADD INDEX "
                        "ix_notifications_user_type_entity "
                        "(user_id, notification_type, entity_type, entity_id)"
                    ))
                    conn.commit()
                    print(
                        "Auto-added missing index "
                        "'ix_notifications_user_type_entity' to 'notifications' table."
                    )
            except Exception as ex:
                print(f"Notifications column sync check: {ex}")

            # History tables must cascade at the database level as well as via
            # the ORM. Existing installations may have been created before the
            # ON DELETE CASCADE rule was added, and bulk deletes bypass ORM
            # cascades.
            try:
                for history_table, parent_table in (
                    ("followup_history", "followups"),
                    ("call_note_history", "call_notes"),
                ):
                    fk_row = conn.execute(text(
                        "SELECT CONSTRAINT_NAME, DELETE_RULE "
                        "FROM information_schema.REFERENTIAL_CONSTRAINTS "
                        "WHERE CONSTRAINT_SCHEMA = DATABASE() "
                        "AND TABLE_NAME = :history_table "
                        "AND REFERENCED_TABLE_NAME = :parent_table"
                    ), {"history_table": history_table, "parent_table": parent_table}).fetchone()
                    if fk_row and str(fk_row[1]).upper() != "CASCADE":
                        fk_name = fk_row[0]
                        column_name = "followup_id" if history_table == "followup_history" else "note_id"
                        conn.execute(text(
                            f"ALTER TABLE {history_table} DROP FOREIGN KEY {fk_name}"
                        ))
                        conn.execute(text(
                            f"ALTER TABLE {history_table} ADD CONSTRAINT {fk_name} "
                            f"FOREIGN KEY ({column_name}) REFERENCES {parent_table}(id) "
                            "ON DELETE CASCADE"
                        ))
                        conn.commit()
                        print(
                            f"Updated {history_table} history FK to ON DELETE CASCADE."
                        )
            except Exception as ex:
                print(f"History cascade schema check: {ex}")

            # field_visits table schema sync
            try:
                result = conn.execute(text("SHOW COLUMNS FROM field_visits"))
                fv_cols = [row[0] for row in result.fetchall()]
                missing_fv_cols = {
                    "customer_id": "INT NULL",
                    "checkin_address": "VARCHAR(255) NULL",
                    "visiting_card_url": "TEXT NULL",
                    "customer_requirements": "TEXT NULL",
                    "visit_outcome": "VARCHAR(100) NULL",
                    "followup_id": "INT NULL",
                    "client_token": "VARCHAR(100) NULL",
                    "checkin_accuracy_m": "FLOAT NULL",
                    "gps_captured_at": "DATETIME NULL"
                }
                for col_name, col_type in missing_fv_cols.items():
                    if col_name not in fv_cols:
                        conn.execute(text(f"ALTER TABLE field_visits ADD COLUMN {col_name} {col_type}"))
                        conn.commit()
                        print(f"Auto-added missing column '{col_name}' to 'field_visits' table.")
            except Exception as ex:
                print(f"Field visits column sync check: {ex}")
            # support_handoffs schema sync for the immutable purchase snapshot.
            try:
                result = conn.execute(text("SHOW COLUMNS FROM support_handoffs"))
                sh_cols = [row[0] for row in result.fetchall()]
                if "purchase_snapshot" not in sh_cols:
                    conn.execute(text(
                        "ALTER TABLE support_handoffs ADD COLUMN purchase_snapshot JSON NULL"
                    ))
                    conn.commit()
                    print("Auto-added 'purchase_snapshot' to 'support_handoffs' table.")
            except Exception as ex:
                print(f"Support handoffs column sync check: {ex}")
            # quotations table schema sync
            try:
                result = conn.execute(text("SHOW COLUMNS FROM quotations"))
                q_cols = [row[0] for row in result.fetchall()]
                missing_q_cols = {
                    "created_by": "INT NULL",
                    "created_by_user_id": "INT NULL",
                    "assigned_to": "INT NULL",
                    "company_id": "VARCHAR(50) NULL",
                    "logo_ref": "VARCHAR(100) NULL",
                    "issuer_gstin": "VARCHAR(50) NULL",
                    "issuer_pan": "VARCHAR(50) NULL",
                    "document_prefix": "VARCHAR(50) NULL",
                    "is_upsell": "TINYINT(1) NOT NULL DEFAULT 0",
                    "parent_quotation_id": "INT NULL",
                    "upsell_original_licences": "INT NULL",
                    "upsell_added_licences": "INT NULL"
                }
                for col_name, col_type in missing_q_cols.items():
                    if col_name not in q_cols:
                        conn.execute(text(f"ALTER TABLE quotations ADD COLUMN {col_name} {col_type}"))
                        conn.commit()
                        print(f"Auto-added missing column '{col_name}' to 'quotations' table.")
            except Exception as ex:
                print(f"Quotations column sync check: {ex}")
            # sales_targets table schema sync
            try:
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS sales_targets (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        employee_id INT NOT NULL,
                        target_amount FLOAT NOT NULL DEFAULT 0.0,
                        period_type VARCHAR(20) NOT NULL DEFAULT 'monthly',
                        period_month INT NULL,
                        period_year INT NOT NULL,
                        created_by INT NULL,
                        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                        INDEX ix_sales_targets_id (id),
                        INDEX ix_sales_targets_employee_id (employee_id),
                        CONSTRAINT uq_employee_target_period UNIQUE (employee_id, period_type, period_month, period_year),
                        CONSTRAINT fk_sales_targets_employee FOREIGN KEY (employee_id) REFERENCES employees(id) ON DELETE CASCADE,
                        CONSTRAINT fk_sales_targets_creator FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE SET NULL
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
                """))
                conn.commit()
                print("Sales targets table verified / synchronized.")
            except Exception as ex:
                print(f"Sales targets schema check: {ex}")

            # Performance indexes for the hot CRM read paths. These are
            # additive, created once, and skip any index that already exists so
            # repeated startups do not touch the schema.
            hot_indexes = [
                (
                    "leads",
                    "ix_leads_status_created_at",
                    "ALTER TABLE leads ADD INDEX ix_leads_status_created_at (status, created_at)",
                ),
                (
                    "leads",
                    "ix_leads_source_created_at",
                    "ALTER TABLE leads ADD INDEX ix_leads_source_created_at (source, created_at)",
                ),
                (
                    "leads",
                    "ix_leads_assigned_created_at",
                    "ALTER TABLE leads ADD INDEX ix_leads_assigned_created_at (assigned_to, created_at)",
                ),
                (
                    "leads",
                    "ix_leads_updated_at",
                    "ALTER TABLE leads ADD INDEX ix_leads_updated_at (updated_at)",
                ),
                (
                    "leads",
                    "ix_leads_followup_date",
                    "ALTER TABLE leads ADD INDEX ix_leads_followup_date (followup_date)",
                ),
                (
                    "lead_activities",
                    "ix_lead_activities_lead_created",
                    "ALTER TABLE lead_activities ADD INDEX ix_lead_activities_lead_created (lead_id, created_at)",
                ),
                (
                    "followups",
                    "ix_followups_lead_status_date",
                    "ALTER TABLE followups ADD INDEX ix_followups_lead_status_date (lead_id, status, followup_date)",
                ),
                (
                    "followups",
                    "ix_followups_status_date",
                    "ALTER TABLE followups ADD INDEX ix_followups_status_date (status, followup_date)",
                ),
                (
                    "followups",
                    "ix_followups_assigned_status_date",
                    "ALTER TABLE followups ADD INDEX ix_followups_assigned_status_date (assigned_to, status, followup_date)",
                ),
                (
                    "support_handoffs",
                    "ix_support_handoffs_onboarding_status",
                    "ALTER TABLE support_handoffs ADD INDEX ix_support_handoffs_onboarding_status (onboarding_status)",
                ),
                (
                    "call_logs",
                    "ix_call_logs_lead_created",
                    "ALTER TABLE call_logs ADD INDEX ix_call_logs_lead_created (lead_id, created_at)",
                ),
                (
                    "quotations",
                    "ix_quotations_lead_type_status",
                    "ALTER TABLE quotations ADD INDEX ix_quotations_lead_type_status (lead_id, doc_type, status)",
                ),
                (
                    "quotations",
                    "ix_quotations_parent_quotation_id",
                    "ALTER TABLE quotations ADD INDEX ix_quotations_parent_quotation_id (parent_quotation_id)",
                ),
            ]
            try:
                existing_indexes = {}
                for table_name, index_name, index_sql in hot_indexes:
                    if table_name not in existing_indexes:
                        rows = conn.execute(
                            text(f"SHOW INDEX FROM {table_name}")
                        ).fetchall()
                        existing_indexes[table_name] = {row[2] for row in rows}
                    if index_name in existing_indexes[table_name]:
                        continue
                    try:
                        conn.execute(text(index_sql))
                        conn.commit()
                        existing_indexes[table_name].add(index_name)
                        print(f"Auto-added performance index '{index_name}' on '{table_name}'.")
                    except Exception as ex:
                        print(f"Performance index '{index_name}' skipped: {ex}")
            except Exception as ex:
                print(f"Performance index sync check: {ex}")

    except Exception as e:
        print(f"Error creating/synchronizing database tables: {e}")

    # Seed the permanent lead serial sequence exactly once for the leads that
    # already exist. This is additive: lead rows, ids and all other fields are
    # left untouched. The oldest lead receives 1 and the next new lead receives
    # N + 1. Re-running it only fills genuinely missing mappings.
    try:
        from services.lead_number_service import ensure_lead_numbers

        db_serials = SessionLocal()
        try:
            assigned = ensure_lead_numbers(db_serials)
            if assigned:
                print(f"Assigned permanent serial numbers to {assigned} lead(s).")
        finally:
            db_serials.close()
    except Exception as ex:
        print(f"Lead serial number backfill check: {ex}")

    # Backfill immutable follow-up department ownership for existing records.
    # Additive only: no follow-up is deleted, reassigned or transferred.
    try:
        from services.followup_visibility_service import backfill_followup_departments

        db_backfill = SessionLocal()
        try:
            updated = backfill_followup_departments(db_backfill)
            if updated:
                print(f"Backfilled department ownership for {updated} follow-up(s).")
        finally:
            db_backfill.close()
    except Exception as ex:
        print(f"Follow-up department ownership backfill check: {ex}")

    # Capture creator-based reminder ownership for existing follow-ups. Rows
    # with a creator keep the creator; only creator-less legacy rows fall back
    # to the assignee.
    try:
        from services.followup_reminder_owner_service import (
            backfill_followup_reminder_owners,
        )

        db_backfill = SessionLocal()
        try:
            updated = backfill_followup_reminder_owners(db_backfill)
            if updated:
                print(f"Backfilled reminder ownership for {updated} follow-up(s).")
        finally:
            db_backfill.close()
    except Exception as ex:
        print(f"Follow-up reminder ownership backfill check: {ex}")

    # Backfill immutable activity department snapshots for legacy rows. Rows
    # with no attributable employee remain Admin-only rather than being guessed
    # into Sales or Support.
    try:
        from services.activity_visibility_service import backfill_activity_departments

        db_backfill = SessionLocal()
        try:
            updated = backfill_activity_departments(db_backfill)
            if updated:
                print(f"Backfilled department ownership for {updated} lead activity row(s).")
        finally:
            db_backfill.close()
    except Exception as ex:
        print(f"Lead activity department backfill check: {ex}")

    # Capture immutable purchase snapshots for handovers that pre-date the
    # additive column. Additive only: customers, quotations and prices are
    # never modified.
    try:
        from services.purchase_details_service import backfill_support_purchase_snapshots

        db_backfill = SessionLocal()
        try:
            updated = backfill_support_purchase_snapshots(db_backfill)
            if updated:
                print(f"Captured purchase snapshots for {updated} Support handover(s).")
        finally:
            db_backfill.close()
    except Exception as ex:
        print(f"Support purchase snapshot backfill check: {ex}")

    # Launch Dynamic Lead Auto-Assignment Background Scheduler
    try:
        import asyncio
        from services.lead_assignment_service import start_auto_assignment_scheduler, get_or_create_auto_assign_config
        
        # Ensure default configuration row exists
        db_init = SessionLocal()
        try:
            get_or_create_auto_assign_config(db_init)
        finally:
            db_init.close()

        asyncio.create_task(start_auto_assignment_scheduler(interval_seconds=60))
        print("Dynamic Lead Auto-Assignment background scheduler launched.")
    except Exception as ex:
        print(f"Failed to start lead auto-assignment scheduler: {ex}")

    # Launch WhatsApp Ad attribution resolver (campaign/ad names via Marketing API)
    try:
        import asyncio
        from integrations.whatsapp_ads.service import start_attribution_resolver
        asyncio.create_task(start_attribution_resolver(interval_seconds=300))
        print("WhatsApp Ad attribution resolver launched.")
    except Exception as ex:
        print(f"Failed to start WhatsApp Ad attribution resolver: {ex}")

    # Launch Meta Conversions API (CAPI) outbox sender. Each event is sent
    # individually with the tenant's own Dataset ID and CAPI token.
    try:
        import asyncio
        from integrations.meta.capi_service import start_capi_sender
        asyncio.create_task(start_capi_sender(interval_seconds=30))
        print("Meta Conversions API sender launched.")
    except Exception as ex:
        print(f"Failed to start Meta Conversions API sender: {ex}")

    # Launch Follow-up 1-Hour Reminder Background Scheduler
    try:
        import asyncio
        from services.followup_reminder_service import start_followup_reminder_scheduler
        asyncio.create_task(start_followup_reminder_scheduler(interval_seconds=60))
        print("Follow-up 1-Hour Reminder background scheduler launched.")
    except Exception as ex:
        print(f"Failed to start follow-up reminder scheduler: {ex}")

    # Launch Trial Expiry Reminder Background Scheduler. This is independent of
    # page activity and re-checks periodically so a newly created trial is
    # picked up on the same IST day. Delivery rows make each reminder idempotent.
    try:
        import asyncio
        from services.trial_reminder_service import start_trial_reminder_scheduler
        asyncio.create_task(start_trial_reminder_scheduler(interval_seconds=900))
        print("Trial Expiry Reminder background scheduler launched.")
    except Exception as ex:
        print(f"Failed to start trial reminder scheduler: {ex}")

    # Launch remote Mobile SIM call request expiry worker. It transitions
    # unconfirmed requests past expires_at to REQUEST_EXPIRED and publishes a
    # WebSocket update so web popups never keep waiting on stale requests.
    try:
        import asyncio
        from services.mobile_call_service import start_mobile_call_expiry_scheduler

        asyncio.create_task(start_mobile_call_expiry_scheduler())
        print("Remote Mobile SIM call expiry scheduler launched.")
    except Exception as ex:
        print(f"Failed to start mobile call expiry scheduler: {ex}")

    # Launch Voice Gateway state sweep (stale gateway/channel heartbeats,
    # browser softphone presence and unconfirmed/stale call sessions).
    try:
        import asyncio
        from services.voice_gateway_service import start_voice_gateway_scheduler

        asyncio.create_task(start_voice_gateway_scheduler())
        print("Voice Gateway state sweep scheduler launched.")
    except Exception as ex:
        print(f"Failed to start Voice Gateway scheduler: {ex}")

    # Launch DooCTI recording auto-link scheduler (links freshly uploaded recordings)
    try:
        import asyncio
        from services.doocti_recording_service import start_recording_sync_scheduler
        asyncio.create_task(start_recording_sync_scheduler(interval_seconds=20, minutes_back=60))
        print("Call recording auto-link scheduler launched.")
    except Exception as ex:
        print(f"Failed to start call recording auto-link scheduler: {ex}")

    # Launch DooCTI call-session reconciler (closes sessions that never received a CDR)
    try:
        import asyncio
        from services.call_sync_service import start_call_reconciler
        asyncio.create_task(start_call_reconciler(interval_seconds=60, stale_after_minutes=30))
        print("Call session reconciler launched.")
    except Exception as ex:
        print(f"Failed to start call session reconciler: {ex}")

    # Launch DooCTI CDR reconciliation (corrects ring-time shown as talk time)
    try:
        import asyncio
        from services.call_sync_service import start_cdr_reconcile_scheduler
        asyncio.create_task(start_cdr_reconcile_scheduler(interval_seconds=1800, days_back=7))
        print("CDR reconciliation scheduler launched.")
    except Exception as ex:
        print(f"Failed to start CDR reconciliation scheduler: {ex}")

    # Launch WA HRMS Channel Partner recovery polling. Webhooks remain the
    # primary update path; this poll closes gaps using GET /events nextAfter.
    # The same task performs a one-time full sync on first start when
    # credentials are configured and the local mirror is still empty.
    try:
        import asyncio
        from services.channel_partner_sync import start_channel_partner_scheduler
        asyncio.create_task(
            start_channel_partner_scheduler(
                interval_seconds=settings.WAHRMS_CHANNEL_PARTNER_POLL_INTERVAL_SECONDS
            )
        )
        print("WA HRMS Channel Partner sync scheduler launched.")
    except Exception as ex:
        print(f"Failed to start WA HRMS Channel Partner scheduler: {ex}")

    # Launch WA HRMS Onboarding API recovery polling using GET /events nextAfter.
    try:
        import asyncio
        from services.wahrms_onboarding_sync import start_wahrms_onboarding_scheduler
        asyncio.create_task(
            start_wahrms_onboarding_scheduler(
                interval_seconds=settings.WAHRMS_ONBOARDING_POLL_INTERVAL_SECONDS
            )
        )
        print("WA HRMS Onboarding event scheduler launched.")
    except Exception as ex:
        print(f"Failed to start WA HRMS Onboarding scheduler: {ex}")

    # Seed initial Admin, Manager, and Employee users if not existing
    db = SessionLocal()
    try:
        # 1. Admin User
        admin_user = db.query(User).filter(User.username == "admin").first()
        if not admin_user:
            admin_user = User(
                username="admin",
                hashed_password=hash_password("admin123"),
                role="ADMIN",
                is_active=True
            )
            db.add(admin_user)
            db.commit()
            db.refresh(admin_user)

            admin_employee = Employee(
                user_id=admin_user.id,
                name="System Administrator",
                email="admin@company.com",
                phone="1234567890",
                username="admin",
                role="ADMIN",
                status="ACTIVE"
            )
            db.add(admin_employee)
            db.commit()

        # Seed default roles & permission matrix if not yet created
        from services.permission_service import seed_default_roles_if_needed
        seed_default_roles_if_needed(db)

        # Provision the BD special-admin grant from configuration. The grant is
        # stored against the numeric user ID; the username is only used here for
        # the one-time lookup.
        try:
            from services.business_development_service import seed_bd_access_grants

            seeded = seed_bd_access_grants(db)
            if seeded:
                print(f"Provisioned {seeded} Business Development access grant(s).")
        except Exception as bd_ex:
            print(f"Business Development access grant seed check: {bd_ex}")

        print("Default admin and roles initialized.")
    except Exception as e:
        print(f"Error initializing admin user: {e}")
        db.rollback()
    finally:
        db.close()

    # Apply one-time billing catalog data migrations. This runs as the backend
    # service user so it can read the deployment's .env file. The migration
    # itself is idempotent and guarded by wacrm_schema_migrations, so restarts
    # and multiple workers are safe.
    try:
        from migrations.apply_biometric_price_list_2026_migration import (
            apply_migration as apply_biometric_price_migration,
        )
        apply_biometric_price_migration()
    except Exception as ex:
        print(f"Biometric price migration failed: {ex}")

    # Seed the SALES_LEAD system role and its permission rows (idempotent,
    # non-destructive). Runs after the default role/permission bootstrap.
    try:
        from migrations.apply_sales_lead_role_migration import (
            apply_migration as apply_sales_lead_role_migration,
        )
        apply_sales_lead_role_migration()
    except Exception as ex:
        print(f"Sales Lead role migration failed: {ex}")

@app.get("/")
def root():
    return {
        "message": "Welcome to Internal Company CRM API",
        "docs": "/docs",
        "health": "OK"
    }
