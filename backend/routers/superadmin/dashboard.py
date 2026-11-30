"""Super Admin dashboard and system-health endpoints."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from database import get_db
from services.platform_dashboard import get_dashboard, get_system_health
from services.superadmin_auth import get_current_superadmin

router = APIRouter(tags=["Super Admin Dashboard"])


@router.get("/dashboard")
def dashboard(
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    return get_dashboard(db)


@router.get("/health")
def health(
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    return get_system_health(db)
