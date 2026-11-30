"""Aggregate queries for the Super Admin dashboard and system-health page.

Every number is read from the database or the filesystem. Phase 2 adds the
plan/subscription base tables, but billing metrics, invoices and payments are
not implemented yet. Those modules keep reporting ``available: false`` instead
of invented values.
"""

import json
import logging
import os
import platform as py_platform
import shutil
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy import func, text
from sqlalchemy.orm import Session

from config import settings
from models.call_log import CallLog
from models.customer import Customer
from models.employee import Employee
from models.excel_import import ExcelImportBatch
from models.followup import Followup
from models.lead import Lead
from models.platform import (
    COMPANY_STATUS_ACTIVE,
    COMPANY_STATUS_DEACTIVATED,
    COMPANY_STATUS_EXPIRED,
    COMPANY_STATUS_SUSPENDED,
    COMPANY_STATUS_TRIAL,
    PlatformCompany,
    PlatformSubscription,
    SuperAdminAuditLog,
)
from models.quotation import Quotation
from models.user import User
from services.platform_billing import billing_metrics, recent_payments
from services.platform_notifications import notification_metrics
from services.platform_presenters import subscription_metrics
from services.platform_support import support_metrics
from services.platform_usage import usage_overview
from services.tenant_entitlements import CURRENT_SUBSCRIPTION_STATUSES

logger = logging.getLogger("wacrm.superadmin.dashboard")

PROCESS_STARTED_AT = datetime.utcnow()


def human_bytes(value: int) -> str:
    size = float(max(0, value))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.1f} TB"


def _resolve_upload_dir() -> Path:
    candidates = [
        Path(settings.UPLOAD_DIR),
        Path(__file__).resolve().parents[1] / settings.UPLOAD_DIR,
    ]
    for candidate in candidates:
        try:
            if candidate.exists() and candidate.is_dir():
                return candidate.resolve()
        except OSError:
            continue
    return candidates[0].resolve()


def get_storage_stats() -> Dict[str, Any]:
    root = _resolve_upload_dir()
    total_bytes = 0
    files = 0
    try:
        if root.exists():
            for dirpath, _dirnames, filenames in os.walk(root):
                for filename in filenames:
                    try:
                        total_bytes += os.path.getsize(os.path.join(dirpath, filename))
                        files += 1
                    except OSError:
                        continue
    except OSError:
        logger.exception("Failed to read uploads directory %s", root)

    disk_total = disk_used = disk_free = None
    try:
        usage = shutil.disk_usage(root if root.exists() else Path.cwd())
        disk_total, disk_used, disk_free = usage.total, usage.used, usage.free
    except OSError:
        logger.exception("Failed to read disk usage")

    return {
        "path": str(root),
        "bytes": total_bytes,
        "human": human_bytes(total_bytes),
        "files": files,
        "disk_total_bytes": disk_total,
        "disk_used_bytes": disk_used,
        "disk_free_bytes": disk_free,
        "disk_used_percent": (
            round((disk_used / disk_total) * 100, 1)
            if disk_total and disk_used is not None
            else None
        ),
        "writable": os.access(root if root.exists() else Path.cwd(), os.W_OK),
    }


def _company_counts(db: Session) -> Dict[str, int]:
    rows = (
        db.query(PlatformCompany.status, func.count(PlatformCompany.id))
        .group_by(PlatformCompany.status)
        .all()
    )
    by_status = {str(status): int(count) for status, count in rows}
    total = sum(by_status.values())
    return {
        "total": total,
        "active": by_status.get(COMPANY_STATUS_ACTIVE, 0),
        "trial": by_status.get(COMPANY_STATUS_TRIAL, 0),
        "suspended": by_status.get(COMPANY_STATUS_SUSPENDED, 0),
        "expired": by_status.get(COMPANY_STATUS_EXPIRED, 0),
        "deactivated": by_status.get(COMPANY_STATUS_DEACTIVATED, 0),
    }


def _scalar_count(db: Session, model) -> int:
    return int(db.query(func.count(model.id)).scalar() or 0)


def _crm_counts(db: Session) -> Dict[str, Any]:
    total_leads = _scalar_count(db, Lead)
    total_customers = _scalar_count(db, Customer)
    total_quotations = _scalar_count(db, Quotation)
    total_followups = _scalar_count(db, Followup)
    total_call_logs = _scalar_count(db, CallLog)
    total_imports = _scalar_count(db, ExcelImportBatch)
    return {
        "leads": total_leads,
        "customers": total_customers,
        "quotations": total_quotations,
        "followups": total_followups,
        "call_logs": total_call_logs,
        "excel_imports": total_imports,
    }


def _recent_companies(db: Session, limit: int = 5) -> List[Dict[str, Any]]:
    rows = (
        db.query(PlatformCompany)
        .order_by(PlatformCompany.created_at.desc())
        .limit(limit)
        .all()
    )
    result: List[Dict[str, Any]] = []
    for row in rows:
        subscription = (
            db.query(PlatformSubscription)
            .filter(
                PlatformSubscription.company_id == row.id,
                PlatformSubscription.status.in_(CURRENT_SUBSCRIPTION_STATUSES),
            )
            .order_by(
                PlatformSubscription.created_at.desc(),
                PlatformSubscription.id.desc(),
            )
            .first()
        )
        result.append(
            {
                "id": row.id,
                "tenant_id": row.tenant_id,
                "name": row.name,
                "slug": row.slug,
                "email": row.email,
                "contact_person": row.contact_person,
                "status": row.status,
                "is_active": row.is_active,
                "plan_name": (
                    subscription.plan.name
                    if subscription is not None and subscription.plan is not None
                    else None
                ),
                "subscription_status": (
                    subscription.status if subscription is not None else None
                ),
                "created_at": (
                    row.created_at.isoformat() if row.created_at else None
                ),
            }
        )
    return result


def _parse_details(raw: Optional[str]) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return raw


def _recent_activities(db: Session, limit: int = 10) -> List[Dict[str, Any]]:
    rows = (
        db.query(SuperAdminAuditLog)
        .order_by(SuperAdminAuditLog.created_at.desc())
        .limit(limit)
        .all()
    )
    return [
        {
            "id": row.id,
            "actor_username": row.actor_username,
            "action": row.action,
            "target_type": row.target_type,
            "target_id": row.target_id,
            "target_tenant_id": row.target_tenant_id,
            "details": _parse_details(row.details),
            "ip_address": row.ip_address,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in rows
    ]


def _integration_status() -> List[Dict[str, Any]]:
    def configured(*values: str) -> bool:
        return all(bool((value or "").strip()) for value in values)

    return [
        {
            "key": "meta_ads",
            "name": "Meta Lead Ads",
            "configured": configured(settings.META_APP_ID, settings.META_APP_SECRET),
        },
        {
            "key": "whatsapp",
            "name": "WhatsApp Cloud API",
            "configured": configured(
                settings.WHATSAPP_API_TOKEN,
                settings.WHATSAPP_PHONE_NUMBER_ID,
            ),
        },
        {
            "key": "ivr",
            "name": "IVR / DooCTI",
            "configured": configured(settings.IVR_BASE_URL, settings.IVR_API_KEY),
        },
        {
            "key": "channel_partner",
            "name": "Channel Partner (WA HRMS)",
            "configured": configured(settings.WAHRMS_CHANNEL_PARTNER_API_KEY),
        },
        {
            "key": "smtp",
            "name": "Platform email (SMTP)",
            "configured": configured(settings.SUPERADMIN_SMTP_HOST),
        },
    ]


def get_system_health(db: Session) -> Dict[str, Any]:
    started = time.perf_counter()
    database_ok = True
    database_error = None
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:  # pragma: no cover - only on a broken DB
        database_ok = False
        database_error = str(exc)
        logger.exception("Database health check failed")
    latency_ms = round((time.perf_counter() - started) * 1000, 2)

    storage = get_storage_stats()
    integrations = _integration_status()
    unconfigured = [item["name"] for item in integrations if not item["configured"]]
    status_value = "ok"
    if not database_ok:
        status_value = "critical"
    elif not storage["writable"] or unconfigured:
        status_value = "warning"

    uptime_seconds = max(
        0, int((datetime.utcnow() - PROCESS_STARTED_AT).total_seconds())
    )
    return {
        "status": status_value,
        "checked_at": datetime.utcnow().isoformat(),
        "database": {
            "connected": database_ok,
            "latency_ms": latency_ms,
            "error": database_error,
        },
        "storage": storage,
        "process": {
            "uptime_seconds": uptime_seconds,
            "python_version": sys.version.split()[0],
            "platform": py_platform.platform(),
            "environment": settings.ENVIRONMENT,
            "api_version": "1.0.0",
        },
        "integrations": integrations,
        "unconfigured_integrations": unconfigured,
    }


def get_dashboard(db: Session) -> Dict[str, Any]:
    users_total = _scalar_count(db, User)
    users_active = int(
        db.query(func.count(User.id)).filter(User.is_active.is_(True)).scalar() or 0
    )
    employees_total = _scalar_count(db, Employee)
    employees_active = int(
        db.query(func.count(Employee.id))
        .filter(Employee.status == "ACTIVE")
        .scalar()
        or 0
    )

    subscriptions = subscription_metrics(db)
    billing = billing_metrics(db)
    now = datetime.utcnow()

    expiring = int(
        db.query(func.count(PlatformSubscription.id))
        .filter(
            PlatformSubscription.status.in_(CURRENT_SUBSCRIPTION_STATUSES),
            PlatformSubscription.current_period_end.isnot(None),
            PlatformSubscription.current_period_end >= now,
            PlatformSubscription.current_period_end <= now + timedelta(days=30),
        )
        .scalar()
        or 0
    )
    billing.update(
        {
            "module_status": "phase_5",
            "active_subscriptions": subscriptions["active"],
            "expiring_subscriptions": expiring,
            "expired_subscriptions": subscriptions["expired"],
            "pending_payments": billing["payments"]["pending_count"],
            "mrr": subscriptions["mrr"],
            "arr": subscriptions["arr"],
            "currency": subscriptions["currency"],
        }
    )

    companies = (
        db.query(PlatformCompany).order_by(PlatformCompany.name.asc()).all()
    )
    usage = usage_overview(db, companies)
    usage_summary = {
        "generated_at": usage["generated_at"],
        "totals": usage["totals"],
        "alerts": usage["alerts"],
    }

    return {
        "generated_at": datetime.utcnow().isoformat(),
        "companies": _company_counts(db),
        "users": {"total": users_total, "active": users_active},
        "employees": {"total": employees_total, "active": employees_active},
        "crm": _crm_counts(db),
        "billing": billing,
        "usage": usage_summary,
        "notifications": notification_metrics(db),
        "support": support_metrics(db),
        "storage": get_storage_stats(),
        "subscriptions": subscriptions,
        "recent_companies": _recent_companies(db),
        "recent_payments": list(recent_payments(db, 5)),
        "recent_activities": _recent_activities(db),
        "health": get_system_health(db),
    }
