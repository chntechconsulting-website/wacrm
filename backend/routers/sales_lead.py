"""Sales Lead workspace, My Team and Sales hierarchy endpoints."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from database import get_db
from models.user import User
from services.auth import get_current_user
from services import sales_lead_service as svc

router = APIRouter(prefix="/sales-lead", tags=["Sales Lead"])


class HierarchyAssignmentPayload(BaseModel):
    employee_id: int = Field(..., gt=0)
    manager_employee_id: Optional[int] = Field(None, gt=0)
    reporting_manager_id: Optional[int] = Field(None, gt=0)

    @model_validator(mode="after")
    def _require_manager(self):
        if self.manager_employee_id is None and self.reporting_manager_id is None:
            raise ValueError("manager_employee_id is required")
        return self


def _optional_int(value) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


@router.get("/dashboard")
def sales_lead_dashboard(
    period_type: Optional[str] = Query(None, description="monthly, quarterly or yearly"),
    period_year: Optional[int] = Query(None),
    period_month: Optional[int] = Query(None, description="Month 1-12 or quarter 1-4"),
    start_date: Optional[str] = Query(None, description="Operational range start (YYYY-MM-DD)"),
    end_date: Optional[str] = Query(None, description="Operational range end (YYYY-MM-DD)"),
    activity_limit: int = Query(10, ge=1, le=50),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return svc.get_sales_lead_dashboard(
        current_user,
        db,
        period_type=period_type,
        period_year=period_year,
        period_month=period_month,
        start_date=start_date,
        end_date=end_date,
        activity_limit=activity_limit,
    )


@router.get("/team")
def sales_lead_team(
    period_type: Optional[str] = Query(None),
    period_year: Optional[int] = Query(None),
    period_month: Optional[int] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    role: Optional[str] = Query(None),
    sales_lead_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return svc.get_my_team(
        current_user,
        db,
        period_type=period_type,
        period_year=period_year,
        period_month=period_month,
        start_date=start_date,
        end_date=end_date,
        search=search,
        status_filter=status,
        role_filter=role,
        sales_lead_id=_optional_int(sales_lead_id),
    )


@router.get("/team/{employee_id}")
def sales_lead_team_employee_detail(
    employee_id: int,
    period_type: Optional[str] = Query(None),
    period_year: Optional[int] = Query(None),
    period_month: Optional[int] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return svc.get_employee_detail(
        current_user,
        db,
        employee_id,
        period_type=period_type,
        period_year=period_year,
        period_month=period_month,
        start_date=start_date,
        end_date=end_date,
        hierarchy_mode=False,
        limit=limit,
    )


@router.get("/hierarchy/overview")
def sales_hierarchy_overview(
    period_type: Optional[str] = Query(None),
    period_year: Optional[int] = Query(None),
    period_month: Optional[int] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return svc.get_sales_hierarchy_overview(
        current_user,
        db,
        period_type=period_type,
        period_year=period_year,
        period_month=period_month,
        start_date=start_date,
        end_date=end_date,
    )


@router.get("/hierarchy/leads")
def sales_hierarchy_leads(
    employee_id: Optional[int] = Query(None),
    sales_lead_id: Optional[int] = Query(None),
    manager_employee_id: Optional[int] = Query(None),
    lead_status: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=200),
    period_type: Optional[str] = Query(None),
    period_year: Optional[int] = Query(None),
    period_month: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return svc.get_sales_hierarchy_leads(
        current_user,
        db,
        employee_id=employee_id,
        sales_lead_id=sales_lead_id,
        manager_employee_id=manager_employee_id,
        lead_status=lead_status,
        search=search,
        start_date=start_date,
        end_date=end_date,
        page=page,
        page_size=page_size,
        period_type=period_type,
        period_year=period_year,
        period_month=period_month,
    )


@router.get("/hierarchy/activities")
def sales_hierarchy_activities(
    activity_type: Optional[str] = Query(None),
    employee_id: Optional[int] = Query(None),
    lead_id: Optional[int] = Query(None),
    lead_status: Optional[str] = Query(None),
    sales_lead_id: Optional[int] = Query(None),
    manager_employee_id: Optional[int] = Query(None),
    search: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=200),
    order: str = Query("desc"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return svc.get_sales_hierarchy_activities(
        current_user,
        db,
        activity_type=activity_type,
        employee_id=employee_id,
        lead_id=lead_id,
        lead_status=lead_status,
        sales_lead_id=sales_lead_id,
        manager_employee_id=manager_employee_id,
        search=search,
        start_date=start_date,
        end_date=end_date,
        page=page,
        page_size=page_size,
        order=order,
    )


@router.get("/hierarchy/leads/{lead_id}/timeline")
def sales_hierarchy_lead_timeline(
    lead_id: int,
    order: str = Query("desc"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return svc.get_sales_lead_timeline(
        current_user, db, lead_id, order=order
    )


@router.get("/hierarchy/employees/{employee_id}")
def sales_hierarchy_employee_detail(
    employee_id: int,
    period_type: Optional[str] = Query(None),
    period_year: Optional[int] = Query(None),
    period_month: Optional[int] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return svc.get_employee_detail(
        current_user,
        db,
        employee_id,
        period_type=period_type,
        period_year=period_year,
        period_month=period_month,
        start_date=start_date,
        end_date=end_date,
        hierarchy_mode=True,
        limit=limit,
    )


@router.get("/hierarchy/options")
def sales_hierarchy_options(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return svc.get_sales_hierarchy_options(current_user, db)


@router.post("/hierarchy/assign")
def sales_hierarchy_assign(
    payload: HierarchyAssignmentPayload,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return svc.assign_sales_hierarchy(
        current_user,
        db,
        employee_id=payload.employee_id,
        manager_employee_id=payload.manager_employee_id,
        reporting_manager_id=payload.reporting_manager_id,
    )
