"""Platform announcements with explicit, auditable tenant targeting.

A notification is a draft until it is published. Publishing materialises one
``platform_notification_deliveries`` row per targeted company, so the exact
audience of every announcement is recorded and cannot drift when a company later
changes plan or status.
"""

from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from models.platform import (
    DELIVERY_STATUS_DELIVERED,
    DELIVERY_STATUS_DISMISSED,
    DELIVERY_STATUS_PENDING,
    DELIVERY_STATUS_READ,
    DELIVERY_STATUSES,
    NOTIFICATION_AUDIENCE_ACTIVE,
    NOTIFICATION_AUDIENCE_ALL,
    NOTIFICATION_AUDIENCE_COMPANY,
    NOTIFICATION_AUDIENCE_PLAN,
    NOTIFICATION_AUDIENCE_TRIAL,
    NOTIFICATION_AUDIENCES,
    NOTIFICATION_PRIORITIES,
    NOTIFICATION_STATUS_ARCHIVED,
    NOTIFICATION_STATUS_DRAFT,
    NOTIFICATION_STATUS_PUBLISHED,
    NOTIFICATION_STATUS_SCHEDULED,
    NOTIFICATION_STATUSES,
    PlatformCompany,
    PlatformNotification,
    PlatformNotificationDelivery,
    PlatformPlan,
    PlatformSubscription,
)
from services.tenant_entitlements import CURRENT_SUBSCRIPTION_STATUSES


def validate_audience(value: Optional[str]) -> str:
    normalized = str(value or NOTIFICATION_AUDIENCE_ALL).strip().upper()
    if normalized not in NOTIFICATION_AUDIENCES:
        raise ValueError(
            f"Unknown audience '{value}'. Allowed: {', '.join(NOTIFICATION_AUDIENCES)}."
        )
    return normalized


def validate_priority(value: Optional[str]) -> str:
    normalized = str(value or "INFO").strip().upper()
    if normalized not in NOTIFICATION_PRIORITIES:
        raise ValueError(
            f"Unknown priority '{value}'. Allowed: {', '.join(NOTIFICATION_PRIORITIES)}."
        )
    return normalized


def validate_status(value: Optional[str]) -> str:
    normalized = str(value or NOTIFICATION_STATUS_DRAFT).strip().upper()
    if normalized not in NOTIFICATION_STATUSES:
        raise ValueError(
            f"Unknown notification status '{value}'. "
            f"Allowed: {', '.join(NOTIFICATION_STATUSES)}."
        )
    return normalized


def _validate_target(
    db: Session,
    audience: str,
    plan_id: Optional[int],
    company_id: Optional[int],
) -> None:
    if audience == NOTIFICATION_AUDIENCE_PLAN:
        if not plan_id:
            raise ValueError("A PLAN notification requires a plan_id.")
        if db.query(PlatformPlan.id).filter(PlatformPlan.id == plan_id).first() is None:
            raise ValueError("The selected plan does not exist.")
    elif audience == NOTIFICATION_AUDIENCE_COMPANY:
        if not company_id:
            raise ValueError("A COMPANY notification requires a company_id.")
        if (
            db.query(PlatformCompany.id)
            .filter(PlatformCompany.id == company_id)
            .first()
            is None
        ):
            raise ValueError("The selected company does not exist.")


def target_companies(
    db: Session,
    audience: str,
    plan_id: Optional[int] = None,
    company_id: Optional[int] = None,
) -> List[PlatformCompany]:
    query = db.query(PlatformCompany)
    if audience == NOTIFICATION_AUDIENCE_ACTIVE:
        query = query.filter(PlatformCompany.status == "ACTIVE")
    elif audience == NOTIFICATION_AUDIENCE_TRIAL:
        query = query.filter(PlatformCompany.status == "TRIAL")
    elif audience == NOTIFICATION_AUDIENCE_PLAN:
        company_ids = (
            select(PlatformSubscription.company_id)
            .where(
                PlatformSubscription.plan_id == plan_id,
                PlatformSubscription.status.in_(CURRENT_SUBSCRIPTION_STATUSES),
            )
            .scalar_subquery()
        )
        query = query.filter(PlatformCompany.id.in_(company_ids))
    elif audience == NOTIFICATION_AUDIENCE_COMPANY:
        query = query.filter(PlatformCompany.id == company_id)
    return query.order_by(PlatformCompany.name.asc()).all()


def preview_targets(
    db: Session,
    audience: Optional[str],
    plan_id: Optional[int] = None,
    company_id: Optional[int] = None,
) -> Dict[str, Any]:
    normalized = validate_audience(audience)
    _validate_target(db, normalized, plan_id, company_id)
    companies = target_companies(db, normalized, plan_id, company_id)
    return {
        "audience": normalized,
        "plan_id": plan_id,
        "company_id": company_id,
        "total": len(companies),
        "items": [
            {
                "id": company.id,
                "tenant_id": company.tenant_id,
                "name": company.name,
                "status": company.status,
            }
            for company in companies
        ],
    }


def _sync_deliveries(
    db: Session,
    notification: PlatformNotification,
    now: Optional[datetime] = None,
) -> int:
    now = now or datetime.utcnow()
    companies = target_companies(
        db,
        notification.audience,
        notification.plan_id,
        notification.company_id,
    )
    existing = {
        delivery.company_id
        for delivery in db.query(PlatformNotificationDelivery)
        .filter(PlatformNotificationDelivery.notification_id == notification.id)
        .all()
    }
    created = 0
    for company in companies:
        if company.id in existing:
            continue
        db.add(
            PlatformNotificationDelivery(
                notification_id=notification.id,
                company_id=company.id,
                status=DELIVERY_STATUS_DELIVERED,
                delivered_at=now,
            )
        )
        created += 1
    if created:
        db.flush()
    return created


def create_notification(
    db: Session,
    *,
    title: str,
    body: str,
    audience: Optional[str] = None,
    priority: Optional[str] = None,
    plan_id: Optional[int] = None,
    company_id: Optional[int] = None,
    publish_at: Optional[datetime] = None,
    expires_at: Optional[datetime] = None,
    status_value: Optional[str] = None,
    created_by: Optional[str] = None,
) -> PlatformNotification:
    clean_title = (title or "").strip()
    clean_body = (body or "").strip()
    if not clean_title:
        raise ValueError("Notification title is required.")
    if not clean_body:
        raise ValueError("Notification body is required.")

    normalized_audience = validate_audience(audience)
    normalized_priority = validate_priority(priority)
    normalized_status = validate_status(status_value)
    if normalized_status == NOTIFICATION_STATUS_ARCHIVED:
        raise ValueError("A new notification cannot start as ARCHIVED.")
    _validate_target(db, normalized_audience, plan_id, company_id)

    if normalized_status == NOTIFICATION_STATUS_SCHEDULED and publish_at is None:
        raise ValueError("A scheduled notification requires publish_at.")
    if (
        normalized_audience != NOTIFICATION_AUDIENCE_PLAN
        and normalized_audience != NOTIFICATION_AUDIENCE_COMPANY
    ):
        plan_id = None
        company_id = None
    elif normalized_audience == NOTIFICATION_AUDIENCE_PLAN:
        company_id = None
    elif normalized_audience == NOTIFICATION_AUDIENCE_COMPANY:
        plan_id = None

    notification = PlatformNotification(
        title=clean_title[:255],
        body=clean_body,
        audience=normalized_audience,
        priority=normalized_priority,
        status=normalized_status,
        plan_id=plan_id,
        company_id=company_id,
        publish_at=publish_at,
        expires_at=expires_at,
        created_by=(created_by or "")[:100] or None,
    )
    db.add(notification)
    db.flush()

    if normalized_status == NOTIFICATION_STATUS_PUBLISHED:
        publish_notification(db, notification, force=True)
    return notification


def update_notification(
    db: Session,
    notification: PlatformNotification,
    changes: Dict[str, Any],
) -> PlatformNotification:
    if notification.status == NOTIFICATION_STATUS_ARCHIVED:
        raise ValueError("An archived notification cannot be edited.")

    if "title" in changes and changes["title"] is not None:
        title = str(changes["title"]).strip()
        if not title:
            raise ValueError("Notification title is required.")
        notification.title = title[:255]
    if "body" in changes and changes["body"] is not None:
        body = str(changes["body"]).strip()
        if not body:
            raise ValueError("Notification body is required.")
        notification.body = body
    if "priority" in changes and changes["priority"] is not None:
        notification.priority = validate_priority(changes["priority"])
    if "expires_at" in changes:
        notification.expires_at = changes["expires_at"]
    if "publish_at" in changes:
        notification.publish_at = changes["publish_at"]

    audience = notification.audience
    plan_id = notification.plan_id
    company_id = notification.company_id
    if "audience" in changes and changes["audience"] is not None:
        audience = validate_audience(changes["audience"])
    if "plan_id" in changes:
        plan_id = changes["plan_id"]
    if "company_id" in changes:
        company_id = changes["company_id"]

    target_changed = (
        audience != notification.audience
        or plan_id != notification.plan_id
        or company_id != notification.company_id
    )
    if target_changed and notification.status == NOTIFICATION_STATUS_PUBLISHED:
        raise ValueError(
            "The audience of a published notification cannot be changed. "
            "Create a new notification instead."
        )
    _validate_target(db, audience, plan_id, company_id)
    notification.audience = audience
    notification.plan_id = plan_id if audience == NOTIFICATION_AUDIENCE_PLAN else None
    notification.company_id = (
        company_id if audience == NOTIFICATION_AUDIENCE_COMPANY else None
    )

    if "status" in changes and changes["status"] is not None:
        status_value = validate_status(changes["status"])
        if status_value == NOTIFICATION_STATUS_PUBLISHED:
            publish_notification(db, notification, force=True)
        elif status_value == NOTIFICATION_STATUS_ARCHIVED:
            archive_notification(notification)
        else:
            notification.status = status_value

    db.flush()
    return notification


def publish_notification(
    db: Session,
    notification: PlatformNotification,
    *,
    force: bool = False,
    now: Optional[datetime] = None,
) -> PlatformNotification:
    now = now or datetime.utcnow()
    if notification.status == NOTIFICATION_STATUS_ARCHIVED:
        raise ValueError("An archived notification cannot be published.")
    if (
        not force
        and notification.publish_at is not None
        and notification.publish_at > now
    ):
        notification.status = NOTIFICATION_STATUS_SCHEDULED
        db.flush()
        return notification

    _validate_target(
        db, notification.audience, notification.plan_id, notification.company_id
    )
    notification.status = NOTIFICATION_STATUS_PUBLISHED
    notification.published_at = notification.published_at or now
    _sync_deliveries(db, notification, now)
    db.flush()
    return notification


def archive_notification(notification: PlatformNotification) -> None:
    notification.status = NOTIFICATION_STATUS_ARCHIVED


def mark_delivery(
    db: Session,
    delivery: PlatformNotificationDelivery,
    new_status: str,
    *,
    now: Optional[datetime] = None,
) -> PlatformNotificationDelivery:
    normalized = str(new_status or "").strip().upper()
    if normalized not in DELIVERY_STATUSES:
        raise ValueError(
            f"Unknown delivery status '{new_status}'. "
            f"Allowed: {', '.join(DELIVERY_STATUSES)}."
        )
    if normalized == DELIVERY_STATUS_PENDING:
        raise ValueError("A delivery cannot be moved back to PENDING.")
    now = now or datetime.utcnow()
    delivery.status = normalized
    if normalized == DELIVERY_STATUS_DELIVERED:
        delivery.delivered_at = delivery.delivered_at or now
    elif normalized == DELIVERY_STATUS_READ:
        delivery.delivered_at = delivery.delivered_at or now
        delivery.read_at = delivery.read_at or now
    elif normalized == DELIVERY_STATUS_DISMISSED:
        delivery.dismissed_at = delivery.dismissed_at or now
    db.flush()
    return delivery


def delivery_payload(delivery: PlatformNotificationDelivery) -> Dict[str, Any]:
    company = delivery.company
    return {
        "id": delivery.id,
        "notification_id": delivery.notification_id,
        "company_id": delivery.company_id,
        "company_name": company.name if company else None,
        "company_tenant_id": company.tenant_id if company else None,
        "status": delivery.status,
        "delivered_at": delivery.delivered_at,
        "read_at": delivery.read_at,
        "dismissed_at": delivery.dismissed_at,
        "created_at": delivery.created_at,
    }


def notification_payload(
    db: Session,
    notification: PlatformNotification,
    *,
    include_deliveries: bool = False,
) -> Dict[str, Any]:
    counts = dict(
        db.query(
            PlatformNotificationDelivery.status,
            func.count(PlatformNotificationDelivery.id),
        )
        .filter(PlatformNotificationDelivery.notification_id == notification.id)
        .group_by(PlatformNotificationDelivery.status)
        .all()
    )
    total = sum(int(value) for value in counts.values())
    payload: Dict[str, Any] = {
        "id": notification.id,
        "title": notification.title,
        "body": notification.body,
        "audience": notification.audience,
        "priority": notification.priority,
        "status": notification.status,
        "plan_id": notification.plan_id,
        "plan_name": notification.plan.name if notification.plan else None,
        "company_id": notification.company_id,
        "company_name": notification.company.name if notification.company else None,
        "publish_at": notification.publish_at,
        "expires_at": notification.expires_at,
        "published_at": notification.published_at,
        "created_by": notification.created_by,
        "created_at": notification.created_at,
        "updated_at": notification.updated_at,
        "delivery_count": total,
        "delivery_counts": {
            str(status): int(count) for status, count in counts.items()
        },
        "read_count": int(counts.get(DELIVERY_STATUS_READ, 0)),
        "dismissed_count": int(counts.get(DELIVERY_STATUS_DISMISSED, 0)),
    }
    if include_deliveries:
        deliveries = (
            db.query(PlatformNotificationDelivery)
            .filter(PlatformNotificationDelivery.notification_id == notification.id)
            .order_by(PlatformNotificationDelivery.id.asc())
            .all()
        )
        payload["deliveries"] = [
            delivery_payload(delivery) for delivery in deliveries
        ]
    return payload


def notification_metrics(db: Session) -> Dict[str, Any]:
    status_rows = (
        db.query(PlatformNotification.status, func.count(PlatformNotification.id))
        .group_by(PlatformNotification.status)
        .all()
    )
    audience_rows = (
        db.query(
            PlatformNotification.audience, func.count(PlatformNotification.id)
        )
        .group_by(PlatformNotification.audience)
        .all()
    )
    delivery_rows = (
        db.query(
            PlatformNotificationDelivery.status,
            func.count(PlatformNotificationDelivery.id),
        )
        .group_by(PlatformNotificationDelivery.status)
        .all()
    )
    return {
        "total": sum(int(count) for _status, count in status_rows),
        "by_status": {
            str(status): int(count) for status, count in status_rows
        },
        "by_audience": {
            str(audience): int(count) for audience, count in audience_rows
        },
        "deliveries": {
            "total": sum(int(count) for _status, count in delivery_rows),
            "by_status": {
                str(status): int(count) for status, count in delivery_rows
            },
        },
    }
