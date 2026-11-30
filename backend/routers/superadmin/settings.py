"""Platform operational settings endpoints.

Defaults are defined in code. A database row only exists after an operator
changes a value, so the response always shows both the effective value and the
documented default.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from database import get_db
from schemas.superadmin import PlatformSettingsResponse, SettingUpdateRequest
from services.platform_settings import (
    SETTING_DEFINITIONS,
    reset_setting,
    settings_payload,
    update_setting,
)
from services.superadmin_audit import log_superadmin_action
from services.superadmin_auth import client_ip, get_current_superadmin

router = APIRouter(prefix="/settings", tags=["Super Admin Settings"])


@router.get("", response_model=PlatformSettingsResponse)
@router.get("/", response_model=PlatformSettingsResponse)
def list_settings(
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    return settings_payload(db)


@router.patch("/{key}")
def edit_setting(
    key: str,
    payload: SettingUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    if key not in SETTING_DEFINITIONS:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown platform setting '{key}'.",
        )
    try:
        row = update_setting(db, key, payload.value, updated_by=current.username)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )
    db.commit()
    db.refresh(row)
    log_superadmin_action(
        db,
        "PLATFORM_SETTING_UPDATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="PLATFORM_SETTING",
        target_id=row.id,
        details={
            "key": row.key,
            "category": row.category,
            "value": row.value_json,
        },
        ip_address=client_ip(request),
    )
    return next(
        item for item in settings_payload(db)["items"] if item["key"] == key
    )


@router.post("/{key}/reset")
def reset_platform_setting(
    key: str,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    if key not in SETTING_DEFINITIONS:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown platform setting '{key}'.",
        )
    removed = reset_setting(db, key)
    db.commit()
    log_superadmin_action(
        db,
        "PLATFORM_SETTING_RESET",
        actor_id=current.id,
        actor_username=current.username,
        target_type="PLATFORM_SETTING",
        target_id=key,
        details={"key": key, "override_removed": removed},
        ip_address=client_ip(request),
    )
    return next(
        item for item in settings_payload(db)["items"] if item["key"] == key
    )
