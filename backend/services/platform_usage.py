"""Per-tenant usage accounting for the Super Admin console and quota checks.

Users and leads are counted directly from tenant-owned CRM tables. Storage is
measured from the files that tenant rows actually reference (profile photos,
field-visit photos, support attachments, Finance payment proofs and call
recordings), plus any files already present under the tenant's own upload tree.

Only files that exist on disk are counted. A missing file is not charged to a
tenant, and a shared legacy file is only counted when a tenant row references
it. This is deliberately conservative: the platform never invents storage use.
"""

import logging
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from config import settings
from models.call_log import CallLog
from models.employee import Employee
from models.lead import Lead
from models.monitoring import FieldVisit
from models.platform import PlatformCompany
from models.support import SupportInteraction
from models.user import User
from models.workflow import FinanceHandoff
from services.media_signing import canonical_upload_path
from services.tenant_entitlements import get_entitlement_snapshot, get_plan_limits
from services.tenant_storage import (
    TENANT_UPLOAD_ROOT,
    resolve_stored_upload,
    validate_tenant_id,
)

logger = logging.getLogger("wacrm.platform.usage")

WARNING_PERCENT = 80.0
GIB = 1024 ** 3


def human_bytes(value: int) -> str:
    size = float(max(0, value))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.1f} TB"


def _tenant_filter(model, tenant_id: str):
    return func.coalesce(model.tenant_id, settings.LEGACY_TENANT_ID) == tenant_id


def _tenant_query(db: Session, model, tenant_id: str):
    return db.query(model).filter(_tenant_filter(model, tenant_id))


def _count(db: Session, model, tenant_id: str) -> int:
    return int(
        db.query(func.count(model.id))
        .filter(_tenant_filter(model, tenant_id))
        .scalar()
        or 0
    )


def user_usage(db: Session, tenant_id: str) -> Dict[str, Any]:
    total = _count(db, User, tenant_id)
    active = int(
        db.query(func.count(User.id))
        .filter(
            _tenant_filter(User, tenant_id),
            User.is_active.is_(True),
        )
        .scalar()
        or 0
    )
    return {"total": total, "active": active, "inactive": max(0, total - active)}


def lead_usage(db: Session, tenant_id: str) -> Dict[str, Any]:
    total = _count(db, Lead, tenant_id)
    since = datetime.utcnow() - timedelta(days=30)
    new_last_30 = int(
        db.query(func.count(Lead.id))
        .filter(
            _tenant_filter(Lead, tenant_id),
            Lead.created_at >= since,
        )
        .scalar()
        or 0
    )
    return {"total": total, "new_last_30_days": new_last_30}


def _relative_upload_path(value: Any) -> Optional[str]:
    """Return a stored relative upload path, or ``None`` for external URLs."""
    if not value:
        return None
    raw = str(value).strip()
    if not raw.startswith("/uploads/"):
        return None
    return raw.split("?", 1)[0].split("#", 1)[0]


def _split_recording_path(path: str) -> Optional[Tuple[str, int, str]]:
    if not path.startswith("/uploads/recordings/"):
        return None
    parts = path.strip("/").split("/")
    if len(parts) != 4:
        return None
    category, owner, filename = parts[1], parts[2], parts[3]
    if category != "recordings" or not owner.isdigit():
        return None
    if not filename or filename in (".", ".."):
        return None
    return category, int(owner), filename


def _split_upload_path(path: str) -> Optional[Tuple[str, int, str]]:
    canonical = canonical_upload_path(path)
    if canonical:
        parts = canonical.strip("/").split("/")
        return parts[1], int(parts[2]), parts[3]
    return _split_recording_path(path)


def _resolve_upload_file(
    path: str, tenant_id: str
) -> Optional[Path]:
    split = _split_upload_path(path)
    if split is None:
        return None
    category, owner_id, filename = split
    try:
        resolved = resolve_stored_upload(
            category, owner_id, filename, tenant_id
        )
    except (OSError, ValueError):
        return None
    if resolved is None:
        return None
    try:
        return resolved if resolved.is_file() else None
    except OSError:
        return None


def _support_attachment_urls(raw: Any) -> Iterable[str]:
    if not raw:
        return []
    items = raw
    if isinstance(raw, str):
        try:
            import json

            items = json.loads(raw)
        except (TypeError, ValueError):
            return []
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, (list, tuple)):
        return []
    urls: List[str] = []
    for item in items:
        if isinstance(item, dict):
            url = item.get("url") or item.get("file_url")
        else:
            url = item
        if url:
            urls.append(str(url))
    return urls


def _referenced_upload_paths(db: Session, tenant_id: str) -> Iterable[str]:
    for (photo_url,) in (
        _tenant_query(db, Employee, tenant_id)
        .with_entities(Employee.photo_url)
        .filter(Employee.photo_url.isnot(None))
        .all()
    ):
        path = _relative_upload_path(photo_url)
        if path:
            yield path

    for photo_url, visiting_card_url in (
        _tenant_query(db, FieldVisit, tenant_id)
        .with_entities(FieldVisit.photo_url, FieldVisit.visiting_card_url)
        .filter(
            (FieldVisit.photo_url.isnot(None))
            | (FieldVisit.visiting_card_url.isnot(None))
        )
        .all()
    ):
        for value in (photo_url, visiting_card_url):
            path = _relative_upload_path(value)
            if path:
                yield path

    for (attachments,) in (
        _tenant_query(db, SupportInteraction, tenant_id)
        .with_entities(SupportInteraction.attachments)
        .filter(SupportInteraction.attachments.isnot(None))
        .all()
    ):
        for value in _support_attachment_urls(attachments):
            path = _relative_upload_path(value)
            if path:
                yield path

    for (proof_url,) in (
        _tenant_query(db, FinanceHandoff, tenant_id)
        .with_entities(FinanceHandoff.payment_proof_url)
        .filter(FinanceHandoff.payment_proof_url.isnot(None))
        .all()
    ):
        path = _relative_upload_path(proof_url)
        if path:
            yield path

    for (recording_url,) in (
        _tenant_query(db, CallLog, tenant_id)
        .with_entities(CallLog.recording_url)
        .filter(CallLog.recording_url.isnot(None))
        .all()
    ):
        path = _relative_upload_path(recording_url)
        if path:
            yield path


def _tenant_tree_files(tenant_id: str) -> Iterable[Path]:
    try:
        safe_tenant = validate_tenant_id(tenant_id)
    except ValueError:
        return []
    root = Path(settings.UPLOAD_DIR) / TENANT_UPLOAD_ROOT / safe_tenant
    if not root.is_dir():
        return []
    found: List[Path] = []
    try:
        for dirpath, _dirnames, filenames in os.walk(root):
            for filename in filenames:
                candidate = Path(dirpath) / filename
                try:
                    if candidate.is_file() and not candidate.is_symlink():
                        found.append(candidate)
                except OSError:
                    continue
    except OSError:
        logger.exception("Could not inspect tenant upload tree %s", root)
        return []
    return found


def storage_usage(db: Session, tenant_id: str) -> Dict[str, Any]:
    """Return real bytes and file counts attributable to one tenant."""
    seen: Set[str] = set()
    by_category: Dict[str, int] = {}
    total_bytes = 0
    files = 0
    missing_references = 0

    for path in _referenced_upload_paths(db, tenant_id):
        split = _split_upload_path(path)
        if split is None:
            missing_references += 1
            continue
        resolved = _resolve_upload_file(path, tenant_id)
        if resolved is None:
            missing_references += 1
            continue
        key = str(resolved)
        if key in seen:
            continue
        try:
            size = int(resolved.stat().st_size)
        except OSError:
            missing_references += 1
            continue
        seen.add(key)
        files += 1
        total_bytes += size
        by_category[split[0]] = by_category.get(split[0], 0) + size

    for candidate in _tenant_tree_files(tenant_id):
        key = str(candidate)
        if key in seen:
            continue
        try:
            size = int(candidate.stat().st_size)
        except OSError:
            continue
        seen.add(key)
        files += 1
        total_bytes += size
        relative = candidate.relative_to(
            Path(settings.UPLOAD_DIR) / TENANT_UPLOAD_ROOT / tenant_id
        )
        category = relative.parts[0] if len(relative.parts) > 1 else "tenant"
        by_category[category] = by_category.get(category, 0) + size

    return {
        "bytes": total_bytes,
        "human": human_bytes(total_bytes),
        "files": files,
        "by_category_bytes": by_category,
        "missing_references": missing_references,
    }


def _state(used: int, limit: Optional[int]) -> Dict[str, Any]:
    if limit is None:
        return {"percent": None, "state": "unlimited"}
    percent = 0.0 if limit <= 0 else round((used / limit) * 100, 1)
    if limit <= 0:
        state = "exceeded" if used > 0 else "ok"
    elif used >= limit:
        state = "exceeded"
    elif percent >= WARNING_PERCENT:
        state = "warning"
    else:
        state = "ok"
    return {"percent": percent, "state": state}


def company_usage_payload(
    db: Session, company: PlatformCompany
) -> Dict[str, Any]:
    tenant_id = company.tenant_id
    limits = get_plan_limits(db, tenant_id)
    snapshot = get_entitlement_snapshot(db, tenant_id)
    users = user_usage(db, tenant_id)
    leads = lead_usage(db, tenant_id)
    storage = storage_usage(db, tenant_id)

    user_limit = limits["max_users"]
    lead_limit = limits["max_leads"]
    storage_gb = limits["max_storage_gb"]
    storage_limit_bytes = storage_gb * GIB if storage_gb is not None else None
    remaining_bytes = (
        max(0, storage_limit_bytes - storage["bytes"])
        if storage_limit_bytes is not None
        else None
    )

    return {
        "company_id": company.id,
        "tenant_id": tenant_id,
        "company_name": company.name,
        "company_slug": company.slug,
        "company_status": company.status,
        "plan_id": snapshot.plan.id if snapshot.plan else None,
        "plan_name": snapshot.plan.name if snapshot.plan else None,
        "users": {
            "used": users["total"],
            "active": users["active"],
            "inactive": users["inactive"],
            "limit": user_limit,
            **_state(users["total"], user_limit),
        },
        "leads": {
            "used": leads["total"],
            "new_last_30_days": leads["new_last_30_days"],
            "limit": lead_limit,
            **_state(leads["total"], lead_limit),
        },
        "storage": {
            "used_bytes": storage["bytes"],
            "used_human": storage["human"],
            "files": storage["files"],
            "by_category_bytes": storage["by_category_bytes"],
            "limit_gb": storage_gb,
            "limit_bytes": storage_limit_bytes,
            "remaining_bytes": remaining_bytes,
            "missing_references": storage["missing_references"],
            **_state(storage["bytes"], storage_limit_bytes),
        },
        "generated_at": datetime.utcnow(),
    }


def usage_overview(db: Session, companies: List[PlatformCompany]) -> Dict[str, Any]:
    items = [company_usage_payload(db, company) for company in companies]
    totals = {
        "companies": len(items),
        "users": sum(item["users"]["used"] for item in items),
        "leads": sum(item["leads"]["used"] for item in items),
        "storage_bytes": sum(item["storage"]["used_bytes"] for item in items),
        "storage_files": sum(item["storage"]["files"] for item in items),
    }
    totals["storage_human"] = human_bytes(totals["storage_bytes"])
    alerts = {
        "users_warning": sum(
            1 for item in items if item["users"]["state"] == "warning"
        ),
        "users_exceeded": sum(
            1 for item in items if item["users"]["state"] == "exceeded"
        ),
        "leads_warning": sum(
            1 for item in items if item["leads"]["state"] == "warning"
        ),
        "leads_exceeded": sum(
            1 for item in items if item["leads"]["state"] == "exceeded"
        ),
        "storage_warning": sum(
            1 for item in items if item["storage"]["state"] == "warning"
        ),
        "storage_exceeded": sum(
            1 for item in items if item["storage"]["state"] == "exceeded"
        ),
    }
    return {
        "generated_at": datetime.utcnow(),
        "totals": totals,
        "alerts": alerts,
        "items": items,
    }


def storage_quota_state(db: Session, tenant_id: str) -> Dict[str, Any]:
    effective_tenant = tenant_id or settings.LEGACY_TENANT_ID
    limit_gb = get_plan_limits(db, effective_tenant)["max_storage_gb"]
    if limit_gb is None:
        return {
            "enforced": False,
            "used_bytes": None,
            "limit_bytes": None,
            "remaining_bytes": None,
        }
    used = storage_usage(db, effective_tenant)["bytes"]
    limit_bytes = limit_gb * GIB
    return {
        "enforced": True,
        "used_bytes": used,
        "limit_bytes": limit_bytes,
        "remaining_bytes": max(0, limit_bytes - used),
        "used_human": human_bytes(used),
        "limit_human": human_bytes(limit_bytes),
    }


def assert_storage_quota(
    db: Session, tenant_id: Optional[str], additional_bytes: int = 0
) -> None:
    """Raise HTTP 402 when a new upload would exceed the plan storage limit."""
    effective_tenant = tenant_id or settings.LEGACY_TENANT_ID
    state = storage_quota_state(db, effective_tenant)
    if not state["enforced"]:
        return
    used = int(state["used_bytes"] or 0)
    limit_bytes = int(state["limit_bytes"] or 0)
    if used + max(0, int(additional_bytes)) > limit_bytes:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=(
                "Storage limit reached for this company "
                f"({human_bytes(used)} used of {human_bytes(limit_bytes)}). "
                "Upgrade the subscription or remove files to upload more."
            ),
        )
