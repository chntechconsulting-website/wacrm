"""Platform announcements and per-company delivery tracking."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import or_
from sqlalchemy.orm import Session

from database import get_db
from models.platform import (
    NOTIFICATION_AUDIENCES,
    NOTIFICATION_STATUSES,
    PlatformNotification,
    PlatformNotificationDelivery,
)
from schemas.superadmin import (
    DeliveryStatusRequest,
    NotificationCreateRequest,
    NotificationListResponse,
    NotificationOut,
    NotificationPreviewResponse,
    NotificationUpdateRequest,
)
from services.platform_notifications import (
    archive_notification,
    create_notification,
    delivery_payload,
    mark_delivery,
    notification_metrics,
    notification_payload,
    preview_targets,
    publish_notification,
    update_notification,
)
from services.superadmin_audit import log_superadmin_action
from services.superadmin_auth import client_ip, get_current_superadmin

router = APIRouter(prefix="/notifications", tags=["Super Admin Notifications"])


def _notification_or_404(db: Session, notification_id: int) -> PlatformNotification:
    row = (
        db.query(PlatformNotification)
        .filter(PlatformNotification.id == notification_id)
        .first()
    )
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Notification not found.",
        )
    return row


@router.get("/metrics")
def get_notification_metrics(
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    return notification_metrics(db)


@router.post("/preview", response_model=NotificationPreviewResponse)
def preview_notification_targets(
    payload: NotificationCreateRequest,
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    try:
        return preview_targets(
            db, payload.audience, payload.plan_id, payload.company_id
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )


@router.patch("/deliveries/{delivery_id}")
def update_delivery_status(
    delivery_id: int,
    payload: DeliveryStatusRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    delivery = (
        db.query(PlatformNotificationDelivery)
        .filter(PlatformNotificationDelivery.id == delivery_id)
        .first()
    )
    if delivery is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Delivery not found."
        )
    try:
        mark_delivery(db, delivery, payload.status)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )
    db.commit()
    db.refresh(delivery)
    log_superadmin_action(
        db,
        "PLATFORM_NOTIFICATION_DELIVERY_UPDATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="PLATFORM_NOTIFICATION",
        target_id=delivery.notification_id,
        details={"delivery_id": delivery.id, "status": delivery.status},
        ip_address=client_ip(request),
    )
    return delivery_payload(delivery)


@router.get("", response_model=NotificationListResponse)
@router.get("/", response_model=NotificationListResponse)
def list_notifications(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    audience: Optional[str] = Query(default=None),
    search: Optional[str] = Query(default=None, max_length=200),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    query = db.query(PlatformNotification)
    if status_filter:
        normalized = status_filter.strip().upper()
        if normalized not in NOTIFICATION_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unknown notification status: {status_filter}",
            )
        query = query.filter(PlatformNotification.status == normalized)
    if audience:
        normalized_audience = audience.strip().upper()
        if normalized_audience not in NOTIFICATION_AUDIENCES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unknown notification audience: {audience}",
            )
        query = query.filter(PlatformNotification.audience == normalized_audience)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        query = query.filter(
            or_(
                PlatformNotification.title.ilike(pattern),
                PlatformNotification.body.ilike(pattern),
            )
        )
    total = query.count()
    rows = (
        query.order_by(
            PlatformNotification.created_at.desc(), PlatformNotification.id.desc()
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return NotificationListResponse(
        items=[notification_payload(db, row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
        statuses=list(NOTIFICATION_STATUSES),
        audiences=list(NOTIFICATION_AUDIENCES),
    )


@router.post(
    "", response_model=NotificationOut, status_code=status.HTTP_201_CREATED
)
@router.post(
    "/", response_model=NotificationOut, status_code=status.HTTP_201_CREATED
)
def create_platform_notification(
    payload: NotificationCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    try:
        notification = create_notification(
            db,
            title=payload.title,
            body=payload.body,
            audience=payload.audience,
            priority=payload.priority,
            plan_id=payload.plan_id,
            company_id=payload.company_id,
            publish_at=payload.publish_at,
            expires_at=payload.expires_at,
            status_value=payload.status,
            created_by=current.username,
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )
    db.commit()
    db.refresh(notification)
    log_superadmin_action(
        db,
        "PLATFORM_NOTIFICATION_CREATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="PLATFORM_NOTIFICATION",
        target_id=notification.id,
        details={
            "title": notification.title,
            "audience": notification.audience,
            "status": notification.status,
        },
        ip_address=client_ip(request),
    )
    return notification_payload(db, notification)


@router.get("/{notification_id}", response_model=NotificationOut)
def get_notification(
    notification_id: int,
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    notification = _notification_or_404(db, notification_id)
    return notification_payload(db, notification, include_deliveries=True)


@router.patch("/{notification_id}", response_model=NotificationOut)
def edit_notification(
    notification_id: int,
    payload: NotificationUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    notification = _notification_or_404(db, notification_id)
    changes = payload.model_dump(exclude_unset=True)
    try:
        update_notification(db, notification, changes)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )
    db.commit()
    db.refresh(notification)
    log_superadmin_action(
        db,
        "PLATFORM_NOTIFICATION_UPDATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="PLATFORM_NOTIFICATION",
        target_id=notification.id,
        details={
            "changed_fields": sorted(changes.keys()),
            "status": notification.status,
        },
        ip_address=client_ip(request),
    )
    return notification_payload(db, notification)


@router.post("/{notification_id}/publish", response_model=NotificationOut)
def publish_platform_notification(
    notification_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    notification = _notification_or_404(db, notification_id)
    try:
        publish_notification(db, notification, force=True)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )
    db.commit()
    db.refresh(notification)
    log_superadmin_action(
        db,
        "PLATFORM_NOTIFICATION_PUBLISH",
        actor_id=current.id,
        actor_username=current.username,
        target_type="PLATFORM_NOTIFICATION",
        target_id=notification.id,
        details={
            "title": notification.title,
            "audience": notification.audience,
        },
        ip_address=client_ip(request),
    )
    return notification_payload(db, notification, include_deliveries=True)


@router.post("/{notification_id}/archive", response_model=NotificationOut)
def archive_platform_notification(
    notification_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    notification = _notification_or_404(db, notification_id)
    archive_notification(notification)
    db.commit()
    db.refresh(notification)
    log_superadmin_action(
        db,
        "PLATFORM_NOTIFICATION_ARCHIVE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="PLATFORM_NOTIFICATION",
        target_id=notification.id,
        details={"title": notification.title},
        ip_address=client_ip(request),
    )
    return notification_payload(db, notification)


@router.get("/{notification_id}/deliveries")
def list_notification_deliveries(
    notification_id: int,
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    _notification_or_404(db, notification_id)
    rows = (
        db.query(PlatformNotificationDelivery)
        .filter(PlatformNotificationDelivery.notification_id == notification_id)
        .order_by(PlatformNotificationDelivery.id.asc())
        .all()
    )
    return {
        "notification_id": notification_id,
        "total": len(rows),
        "items": [delivery_payload(row) for row in rows],
    }
