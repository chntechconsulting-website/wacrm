from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session
from sqlalchemy import func, or_, desc
from typing import List, Optional, Dict, Any
from datetime import datetime

from database import get_db
from models.user import User
from models.employee import Employee
from models.customer import Customer
from models.quotation import Quotation
from models.sales_target import SalesTarget
from schemas.sales_target import (
    SalesTargetCreate,
    SalesTargetUpdate,
    SalesTargetOut,
    EmployeeAchievementRow,
    EmployeeMyTargetSummary,
    CompanyRevenueSummary,
    CompanyRevenueItem
)
from services.auth import get_current_user
from services.hierarchy_service import (
    normalize_role,
    normalize_department,
    ROLE_ADMIN,
    ROLE_SALES_MANAGER,
    ROLE_SALES_LEAD,
    ROLE_SALES_EXECUTIVE,
    ROLE_SUPPORT_MANAGER,
    ROLE_SUPPORT_EXECUTIVE,
    DEPT_SALES,
    DEPT_SUPPORT,
)
from services.department_service import (
    employee_department,
    get_department_performance_employee_ids,
)

router = APIRouter(prefix="/sales-targets", tags=["Sales Targets & Revenue"])

ADMIN_ROLE_NAMES = {"ADMIN", "SUPERADMIN"}
SUPPORT_ROLES = {ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE}
SALES_ROLES = {ROLE_SALES_MANAGER, ROLE_SALES_LEAD, ROLE_SALES_EXECUTIVE}

def check_admin_access(current_user: User):
    role = (current_user.role or "").upper()
    if role not in ["ADMIN", "SUPERADMIN"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only administrators are authorized to manage sales targets."
        )

def ensure_sales_target_access(current_user: User, db: Session):
    """
    Sales target data is available only to the Sales team and Admin.

    Both role and department are checked so a support or finance account with a
    legacy/generic role label cannot read Sales Target & Achievement data.
    """
    employee = db.query(Employee).filter(Employee.user_id == current_user.id).first()
    raw_roles = {
        (current_user.role or "").strip().upper(),
        (employee.role or "").strip().upper() if employee else "",
    }
    raw_roles.discard("")

    if raw_roles & ADMIN_ROLE_NAMES:
        return

    department = normalize_department(
        current_user.department or (employee.department if employee else None)
    )
    normalized_roles = {normalize_role(role) for role in raw_roles}

    if department == DEPT_SUPPORT or normalized_roles & SUPPORT_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Sales targets and achievement are available only to the Sales team."
        )

    if not (normalized_roles & SALES_ROLES):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Sales targets and achievement are available only to the Sales team."
        )


def _is_admin_user(current_user: User, db: Session) -> bool:
    employee = db.query(Employee).filter(Employee.user_id == current_user.id).first()
    roles = {
        (current_user.role or "").strip().upper(),
        (employee.role or "").strip().upper() if employee else "",
    }
    roles.discard("")
    return bool(roles & ADMIN_ROLE_NAMES)


def _authorized_sales_employee_ids(current_user: User, db: Session) -> List[int]:
    """Sales roster the authenticated user may see for targets/achievements."""
    return get_department_performance_employee_ids(db, current_user, DEPT_SALES)


def _parse_department_filter(department: Optional[str]) -> Optional[str]:
    """
    Return SALES/SUPPORT for an explicit filter, or None for explicit ALL.

    A missing filter is NOT all departments: Sales targets default to Sales so
    Support performance can only appear when "All Departments" is selected.
    """
    cleaned = (department or "").strip()
    if not cleaned:
        return DEPT_SALES
    if cleaned.lower() in {"all", "all departments", "all_departments", "company"}:
        return None
    normalized = normalize_department(cleaned)
    if normalized not in {DEPT_SALES, DEPT_SUPPORT}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Department must be one of: ALL, SALES, SUPPORT.",
        )
    return normalized


@router.post("", response_model=SalesTargetOut, status_code=status.HTTP_201_CREATED)
def create_or_update_target(
    payload: SalesTargetCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Admin: Assign or update sales target for an employee.
    Enforces uniqueness constraint per (employee_id, period_type, period_month, period_year).
    """
    check_admin_access(current_user)

    emp = db.query(Employee).filter(Employee.id == payload.employee_id).first()
    if not emp:
        raise HTTPException(status_code=404, detail="Employee not found")
    if employee_department(emp) != DEPT_SALES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Sales targets can only be assigned to Sales department employees.",
        )

    p_type = payload.period_type.lower()
    if p_type not in ["monthly", "quarterly", "yearly"]:
        raise HTTPException(status_code=400, detail="Invalid period_type. Must be monthly, quarterly, or yearly.")

    p_month = payload.period_month if p_type in ["monthly", "quarterly"] else None

    # Check for existing target
    existing = db.query(SalesTarget).filter(
        SalesTarget.employee_id == payload.employee_id,
        SalesTarget.period_type == p_type,
        SalesTarget.period_month == p_month,
        SalesTarget.period_year == payload.period_year
    ).first()

    if existing:
        existing.target_amount = float(payload.target_amount)
        existing.created_by = current_user.id
        existing.updated_at = datetime.utcnow()
        db.commit()
        db.refresh(existing)
        target = existing
    else:
        target = SalesTarget(
            employee_id=payload.employee_id,
            target_amount=float(payload.target_amount),
            period_type=p_type,
            period_month=p_month,
            period_year=payload.period_year,
            created_by=current_user.id
        )
        db.add(target)
        db.commit()
        db.refresh(target)

    out = SalesTargetOut.from_orm(target)
    out.employee_name = emp.name
    out.employee_department = emp.department
    out.photo_url = emp.photo_url
    return out

@router.get("", response_model=List[SalesTargetOut])
def get_targets(
    period_year: Optional[int] = None,
    period_month: Optional[int] = None,
    period_type: Optional[str] = None,
    employee_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Fetch assigned sales targets with optional period and employee filtering.
    """
    ensure_sales_target_access(current_user, db)
    allowed_ids = _authorized_sales_employee_ids(current_user, db)
    query = db.query(SalesTarget).filter(
        SalesTarget.employee_id.in_(allowed_ids)
    )
    if period_year:
        query = query.filter(SalesTarget.period_year == period_year)
    if period_month is not None:
        query = query.filter(SalesTarget.period_month == period_month)
    if period_type:
        query = query.filter(SalesTarget.period_type == period_type.lower())
    if employee_id:
        if employee_id not in set(allowed_ids):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access forbidden: Employee is outside your authorized Sales scope.",
            )
        query = query.filter(SalesTarget.employee_id == employee_id)

    results = query.order_by(desc(SalesTarget.period_year), desc(SalesTarget.period_month)).all()
    
    emp_ids = [t.employee_id for t in results]
    emps = {e.id: e for e in db.query(Employee).filter(Employee.id.in_(emp_ids)).all()} if emp_ids else {}

    output = []
    for t in results:
        dto = SalesTargetOut.from_orm(t)
        if t.employee_id in emps:
            dto.employee_name = emps[t.employee_id].name
            dto.employee_department = emps[t.employee_id].department
            dto.photo_url = emps[t.employee_id].photo_url
        output.append(dto)
    return output

@router.put("/{target_id}", response_model=SalesTargetOut)
def update_target(
    target_id: int,
    payload: SalesTargetUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Admin: Update target amount for an existing target record.
    """
    check_admin_access(current_user)
    target = db.query(SalesTarget).filter(SalesTarget.id == target_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target not found")

    target_employee = db.query(Employee).filter(Employee.id == target.employee_id).first()
    if target_employee and employee_department(target_employee) != DEPT_SALES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Sales targets can only be assigned to Sales department employees.",
        )

    target.target_amount = float(payload.target_amount)
    target.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(target)

    emp = db.query(Employee).filter(Employee.id == target.employee_id).first()
    dto = SalesTargetOut.from_orm(target)
    if emp:
        dto.employee_name = emp.name
        dto.employee_department = emp.department
        dto.photo_url = emp.photo_url
    return dto

@router.delete("/{target_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_target(
    target_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Admin: Delete a target record.
    """
    check_admin_access(current_user)
    target = db.query(SalesTarget).filter(SalesTarget.id == target_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target not found")
    db.delete(target)
    db.commit()
    return None

@router.get("/achievement", response_model=List[EmployeeAchievementRow])
def get_employee_achievements(
    period_year: Optional[int] = None,
    period_month: Optional[int] = None,
    period_type: str = "monthly",
    department: Optional[str] = None,
    employee_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Calculate:
    - Assigned Target
    - Actual Revenue: Confirmed Won Sales Revenue attributed to that salesperson (Deduplicated)
    - Remaining Target: MAX(Assigned Target - Actual Revenue, 0)
    - Achievement %: (Actual Revenue / Assigned Target) * 100
    - Role Scoping: Managers see their authorized team, executives themselves.
    - Admin: Sales is the default; ALL is an explicit combined view.
    """
    ensure_sales_target_access(current_user, db)
    now = datetime.now()
    year = period_year or now.year
    month = period_month if period_month is not None else now.month
    p_type = period_type.lower()

    is_admin = _is_admin_user(current_user, db)
    selected_department = _parse_department_filter(department)

    if not is_admin:
        # Sales managers/executives can never request the Support slice here.
        if selected_department == DEPT_SUPPORT:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access forbidden: Support performance is not available on the Sales dashboard.",
            )
        allowed_ids = _authorized_sales_employee_ids(current_user, db)
    elif selected_department is None:
        # Explicit "All Departments" view only.
        allowed_ids = get_department_performance_employee_ids(
            db, current_user, DEPT_SALES
        ) + get_department_performance_employee_ids(
            db, current_user, DEPT_SUPPORT
        )
    else:
        allowed_ids = get_department_performance_employee_ids(
            db, current_user, selected_department
        )

    if employee_id:
        if employee_id not in set(allowed_ids):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access forbidden: Employee is outside your authorized department scope.",
            )
        allowed_ids = [employee_id]

    # Active employees query, constrained to the authorized department roster.
    active_emps = (
        db.query(Employee)
        .filter(
            Employee.status == "ACTIVE",
            Employee.id.in_(allowed_ids),
        )
        .all()
        if allowed_ids
        else []
    )
    if not active_emps:
        return []
    emp_ids = [e.id for e in active_emps]

    # Query targets
    target_q = db.query(SalesTarget).filter(
        SalesTarget.employee_id.in_(emp_ids),
        SalesTarget.period_type == p_type,
        SalesTarget.period_year == year
    )
    if p_type in ["monthly", "quarterly"] and month is not None:
        target_q = target_q.filter(SalesTarget.period_month == month)

    targets_map = {t.employee_id: t.target_amount for t in target_q.all()}

    # Use Unified RevenueService to compute won sales transactions
    from services.revenue_service import RevenueService
    sales_summary = RevenueService.get_sales_summary(
        db=db,
        period_year=year,
        period_month=month,
        period_type=p_type,
        employee_ids_filter=emp_ids
    )

    # Attribute revenue per employee
    emp_revenue = {e.id: {"revenue": 0.0, "count": 0} for e in active_emps}
    for t in sales_summary["revenue_transactions"]:
        eid = t.get("salesperson_id")
        if eid and eid in emp_revenue:
            emp_revenue[eid]["revenue"] += t["amount"]
            emp_revenue[eid]["count"] += 1

    rows = []
    for emp in active_emps:
        tgt = float(targets_map.get(emp.id, 0.0))
        rev = float(emp_revenue[emp.id]["revenue"])
        rem = max(0.0, tgt - rev)
        ach_pct = round((rev / tgt * 100), 1) if tgt > 0 else 0.0

        rows.append(EmployeeAchievementRow(
            employee_id=emp.id,
            employee_name=emp.name,
            department=employee_department(emp),
            photo_url=emp.photo_url,
            assigned_target=tgt,
            actual_revenue=rev,
            remaining_target=rem,
            achievement_percentage=ach_pct,
            confirmed_invoices_count=emp_revenue[emp.id]["count"]
        ))

    # Sort by actual revenue desc, achievement_percentage desc
    rows.sort(key=lambda r: (r.actual_revenue, r.achievement_percentage), reverse=True)
    return rows

@router.get("/my-target", response_model=EmployeeMyTargetSummary)
def get_my_target(
    period_year: Optional[int] = None,
    period_month: Optional[int] = None,
    period_type: str = "monthly",
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Authenticated endpoint for the logged-in employee to retrieve their own assigned sales target,
    actual confirmed revenue, remaining target, and achievement percentage.
    Resolves the authenticated employee from user.id.
    """
    ensure_sales_target_access(current_user, db)
    emp = db.query(Employee).filter(Employee.user_id == current_user.id).first()
    if not emp:
        emp = db.query(Employee).filter(
            or_(
                Employee.email == current_user.email,
                Employee.username == current_user.username
            )
        ).first()

    now = datetime.now()
    year = period_year or now.year
    month = period_month if period_month is not None else now.month
    p_type = period_type.lower()

    if not emp:
        return EmployeeMyTargetSummary(
            has_target=False,
            employee_id=0,
            employee_name=current_user.username,
            photo_url=None,
            period_type=p_type,
            period_month=month,
            period_year=year,
            assigned_target=0.0,
            actual_revenue=0.0,
            remaining_target=0.0,
            achievement_percentage=0.0,
            confirmed_invoices_count=0
        )

    # Find target in database
    target_q = db.query(SalesTarget).filter(
        SalesTarget.employee_id == emp.id,
        SalesTarget.period_type == p_type,
        SalesTarget.period_year == year
    )
    if p_type in ["monthly", "quarterly"] and month is not None:
        target_q = target_q.filter(SalesTarget.period_month == month)

    target_obj = target_q.first()
    target_amt = float(target_obj.target_amount) if target_obj else 0.0

    # Calculate actual revenue using Unified RevenueService
    from services.revenue_service import RevenueService
    my_sales = RevenueService.get_sales_summary(
        db=db,
        period_year=year,
        period_month=month,
        period_type=p_type,
        employee_ids_filter=[emp.id]
    )

    actual_rev = my_sales["total_revenue"]
    remaining = max(0.0, target_amt - actual_rev)
    ach_pct = round((actual_rev / target_amt * 100), 1) if target_amt > 0 else 0.0

    return EmployeeMyTargetSummary(
        has_target=bool(target_obj and target_amt > 0),
        employee_id=emp.id,
        employee_name=emp.name,
        photo_url=emp.photo_url,
        period_type=p_type,
        period_month=month if p_type != "yearly" else None,
        period_year=year,
        assigned_target=target_amt,
        actual_revenue=actual_rev,
        remaining_target=remaining,
        achievement_percentage=ach_pct,
        confirmed_invoices_count=my_sales["sales_transactions_count"]
    )

@router.get("/companies-revenue", response_model=List[CompanyRevenueSummary])
def get_companies_revenue(
    search: Optional[str] = None,
    customer_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Company-wise confirmed revenue and associated sales records.
    Uses Unified RevenueService to reflect confirmed won sales and invoices accurately without duplicates.
    """
    ensure_sales_target_access(current_user, db)
    from services.revenue_service import RevenueService
    allowed_ids = _authorized_sales_employee_ids(current_user, db)
    include_company_scope = (
        _is_admin_user(current_user, db)
        or normalize_role(current_user.role) == ROLE_SALES_MANAGER
    )
    sales_summary = RevenueService.get_sales_summary(
        db=db,
        employee_ids_filter=allowed_ids,
        # Company/team views include confirmed invoices that were recorded
        # without a Sales attribution. An individual's own scope never borrows
        # unassigned company revenue.
        include_unassigned=include_company_scope,
    )
    # Company listings include won leads that have no invoice yet, so a real
    # conversion is still discoverable. Zero-value invoices are excluded by the
    # shared summary because they are not sales or payments.
    won_transactions = sales_summary["converted_transactions"]

    active_emps = {
        e.id: e.name
        for e in db.query(Employee).filter(Employee.id.in_(allowed_ids)).all()
    }
    customers_map = {c.id: c for c in db.query(Customer).all()}

    summary_map: Dict[str, Dict[str, Any]] = {}

    for t in won_transactions:
        c_id = t.get("customer_id") or 0
        comp_name = (t.get("company_name") or t.get("customer_name") or "Unknown Company").strip()
        key = f"{c_id}_{comp_name.lower()}"

        cust = customers_map.get(c_id)

        if key not in summary_map:
            summary_map[key] = {
                "customer_id": c_id,
                "company_name": comp_name,
                "contact_name": (cust.contact_name if cust else t.get("customer_name")) or "",
                "phone": (cust.phone if cust else "") or "",
                "email": (cust.email if cust else "") or "",
                "total_confirmed_revenue": 0.0,
                "total_collected_revenue": 0.0,
                "invoices": []
            }

        billed_amt = float(t.get("amount") or 0.0)
        collected_amt = float(t.get("collected_amount") or 0.0)
        summary_map[key]["total_confirmed_revenue"] += billed_amt
        summary_map[key]["total_collected_revenue"] += collected_amt

        summary_map[key]["invoices"].append(CompanyRevenueItem(
            invoice_id=t.get("invoice_id") or t.get("lead_id") or 0,
            invoice_number=t.get("deal_name") or f"WON-{t.get('lead_id')}",
            invoice_date=t["date"].strftime("%b %d, %Y") if t.get("date") and t["date"] != datetime.min else "-",
            status=t.get("document_status") or t.get("status") or "Won",
            payment_status="PAID" if collected_amt >= billed_amt and billed_amt > 0 else "PARTIAL",
            subtotal=billed_amt,
            tax_total=0.0,
            grand_total=billed_amt,
            amount_paid=collected_amt,
            salesperson_name=t.get("salesperson_name") or "Sales Executive",
            doc_type=t.get("doc_type") or "deal"
        ))

    results = []
    for item in summary_map.values():
        if customer_id and item["customer_id"] != customer_id:
            continue
        if search and search.strip():
            s = search.strip().lower()
            if s not in item["company_name"].lower() and s not in (item["contact_name"] or "").lower():
                continue

        results.append(CompanyRevenueSummary(
            customer_id=item["customer_id"],
            company_name=item["company_name"],
            contact_name=item["contact_name"],
            phone=item["phone"],
            email=item["email"],
            total_confirmed_revenue=item["total_confirmed_revenue"],
            total_collected_revenue=item["total_collected_revenue"],
            invoices_count=len(item["invoices"]),
            invoices=item["invoices"]
        ))

    results.sort(key=lambda x: x.total_confirmed_revenue, reverse=True)
    return results
