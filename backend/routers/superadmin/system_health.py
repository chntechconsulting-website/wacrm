"""System health, storage and integration diagnostics for the platform."""

from datetime import datetime

from fastapi import APIRouter, Depends
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from database import get_db
from models.platform import (
    PlatformCompany,
    PlatformInvoice,
    PlatformPayment,
    PlatformSupportAccess,
    PlatformSupportRequest,
)
from services.platform_dashboard import (
    get_storage_stats,
    get_system_health,
)
from services.superadmin_auth import get_current_superadmin

router = APIRouter(prefix="/system-health", tags=["Super Admin System Health"])


@router.get("")
@router.get("/")
def system_health(
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    return get_system_health(db)


@router.get("/storage")
def storage_health(
    _current=Depends(get_current_superadmin),
):
    return get_storage_stats()


@router.get("/database")
def database_health(
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    started = datetime.utcnow()
    connected = True
    error = None
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:  # pragma: no cover - broken database only
        connected = False
        error = str(exc)
    latency_ms = round(
        (datetime.utcnow() - started).total_seconds() * 1000, 2
    )
    bind = db.get_bind()
    return {
        "connected": connected,
        "dialect": getattr(getattr(bind, "dialect", None), "name", None),
        "latency_ms": latency_ms,
        "error": error,
    }


@router.get("/platform-data")
def platform_data_health(
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    """Counts of real platform rows used by the console."""
    now = datetime.utcnow()

    def count(model) -> int:
        return int(db.query(func.count(model.id)).scalar() or 0)

    return {
        "companies": count(PlatformCompany),
        "active_companies": int(
            db.query(func.count(PlatformCompany.id))
            .filter(PlatformCompany.is_active.is_(True))
            .scalar()
            or 0
        ),
        "invoices": count(PlatformInvoice),
        "payments": count(PlatformPayment),
        "support_requests": count(PlatformSupportRequest),
        "active_support_access": int(
            db.query(func.count(PlatformSupportAccess.id))
            .filter(
                PlatformSupportAccess.revoked_at.is_(None),
                PlatformSupportAccess.expires_at > now,
            )
            .scalar()
            or 0
        ),
        "generated_at": now,
    }


@router.get("/integrations")
def integration_health(
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    """Combine environment-level integration status with tenant credentials."""
    from services.platform_dashboard import _integration_status
    from services.tenant_integrations import list_tenant_integrations

    companies = db.query(PlatformCompany).order_by(PlatformCompany.name.asc()).all()
    tenant_rows = []
    for company in companies:
        items = list_tenant_integrations(db, company.tenant_id)
        tenant_rows.append(
            {
                "company_id": company.id,
                "tenant_id": company.tenant_id,
                "company_name": company.name,
                "status": company.status,
                "integrations": items,
                "connected": sum(
                    1 for item in items if item["status"] == "CONNECTED"
                ),
                "total": len(items),
            }
        )
    return {
        "environment": _integration_status(),
        "tenants": tenant_rows,
        "tenant_count": len(tenant_rows),
        "generated_at": datetime.utcnow(),
    }
