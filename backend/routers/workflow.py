import logging
import uuid
from pathlib import Path
from typing import List, Optional
from datetime import datetime
from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.orm import Session
from sqlalchemy import desc, func, or_

from config import settings
from database import get_db
from models.user import User
from models.employee import Employee
from models.lead import Lead
from models.customer import Customer
from models.quotation import Quotation
from models.workflow import FinanceHandoff, SupportHandoff, WorkflowTimelineEvent
from schemas.workflow import (
    FinanceHandoffOut,
    SupportHandoffOut,
    WorkflowTimelineEventOut,
    FinancePaymentConfirmRequest,
    ProformaPaymentModeRequest,
    ProformaPaymentDetailsOut,
    FinanceClarificationRequest,
    FinanceRejectionRequest,
    SupportStatusUpdateRequest,
    SupportManagerOut,
    DealWonRequest,
    SupportReassignRequest
)
from services.auth import get_current_user, require_permission
from services.permission_service import user_has_permission, get_user_view_scope
from services.workflow_service import WorkflowService
from services.proforma_payment_workflow_service import (
    ProformaPaymentWorkflowService,
    ProformaPaymentPermissionError,
    ProformaPaymentWorkflowError,
)
from services.channel_partner_sync import sync_channel_partner_status_for_lead
from services.business_development_service import (
    apply_related_lead_department_scope,
    ensure_lead_department_access,
    is_bd_special_admin,
    user_is_bd,
)
from services.purchase_details_service import build_support_purchase_details
from services.tenant_context import tenant_of
from services.tenant_storage import storage_directory_for_write
from services.platform_usage import assert_storage_quota
from services.hierarchy_service import (
    normalize_role,
    get_team_employee_ids_from_user,
    ROLE_ADMIN,
    ROLE_SALES_MANAGER,
    ROLE_SALES_LEAD,
    ROLE_SALES_EXECUTIVE,
    ROLE_SUPPORT_MANAGER,
    ROLE_SUPPORT_EXECUTIVE
)
from utils.payment_mode import (
    FINANCE_VERIFICATION_VERIFIED,
    finance_verification_label,
    normalize_finance_verification_status,
    normalize_payment_mode,
    normalize_support_conversion_status,
    payment_mode_label,
    support_conversion_label,
)
from utils.payment_status import (
    FINANCE_STATUS_CANCELLED,
    FINANCE_STATUS_PAID,
    FINANCE_STATUS_REJECTED,
    PAYMENT_STATUS_PAID,
    finance_status_filter_values,
    normalize_finance_status,
    normalize_payment_status,
)
from utils.payment_proof import (
    FINANCE_PAYMENT_PROOF_DIR,
    FINANCE_PAYMENT_PROOF_URL_PREFIX,
)
from utils.support_status import (
    InvalidSupportStatusError,
    require_support_status,
    support_status_storage_values,
)
from utils.lead_status import (
    CONVERTED_TO_SUPPORT_STATUSES,
    is_converted_to_support_status,
)

logger = logging.getLogger("workflow_router")

router = APIRouter(prefix="/workflow", tags=["Sales -> Finance -> Support Workflow"])


def _ensure_handoff_department_access(handoff, user: User, db: Session) -> None:
    """Block cross-department access to Finance/Support handoff records."""
    lead = None
    if getattr(handoff, "lead_id", None):
        lead = db.query(Lead).filter(Lead.id == handoff.lead_id).first()
    if lead is not None:
        ensure_lead_department_access(lead, user, db)
        return
    if user_is_bd(user, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: this handoff does not belong to Business Development.",
        )

def get_employee_for_user(user: User, db: Session) -> Optional[Employee]:
    return db.query(Employee).filter(Employee.user_id == user.id).first()

def get_team_employee_ids(manager_emp_id: int, db: Session) -> List[int]:
    subordinates = db.query(Employee.id).filter(Employee.manager_id == manager_emp_id).all()
    sub_ids = [s[0] for s in subordinates]
    return [manager_emp_id] + sub_ids


def support_handoff_out(record: SupportHandoff, db: Session) -> SupportHandoffOut:
    """Serialize a Support handover with its read-only purchase projection."""
    output = SupportHandoffOut.model_validate(record)
    return output.model_copy(
        update={"purchase_details": build_support_purchase_details(db, record)}
    )


def finance_handoff_out(
    record: FinanceHandoff,
    db: Session,
    *,
    can_manage_finance: bool,
) -> FinanceHandoffOut:
    """Serialize a Finance handoff with the Proforma payment-mode workflow.

    Sensitive bank details and internal notes stay redacted for Sales/Support
    users. The payment mode, verification status and support-conversion status
    are always projected so every team sees the same lifecycle.
    """
    output = FinanceHandoffOut.model_validate(record)
    output.status = normalize_finance_status(output.status)
    output.payment_status = normalize_payment_status(output.payment_status)

    payment_mode = normalize_payment_mode(record.payment_mode)
    verification = normalize_finance_verification_status(
        record.finance_verification_status
    )

    # Legacy paid handoffs can still carry PAID + AWAITING_PAYMENT (or PENDING)
    # because verification was introduced after the first payments were
    # recorded. A confirmed payment is authoritative: project one coherent
    # lifecycle instead of showing two contradictory statuses in the queue.
    if (
        output.status == FINANCE_STATUS_PAID
        or output.payment_status == PAYMENT_STATUS_PAID
    ):
        if output.status not in (FINANCE_STATUS_CANCELLED, FINANCE_STATUS_REJECTED):
            output.status = FINANCE_STATUS_PAID
        output.payment_status = PAYMENT_STATUS_PAID
        verification = FINANCE_VERIFICATION_VERIFIED
    support_conversion = normalize_support_conversion_status(
        record.support_conversion_status
    )
    verifier_name = None
    if record.finance_verified_by_id:
        verifier = (
            db.query(User).filter(User.id == record.finance_verified_by_id).first()
        )
        verifier_name = verifier.username if verifier else None

    output.payment_mode = payment_mode
    output.payment_mode_label = payment_mode_label(payment_mode)
    output.finance_verification_status = verification
    output.finance_verification_label = finance_verification_label(verification)
    output.finance_verified_by_name = verifier_name
    output.support_conversion_status = support_conversion
    output.support_conversion_label = support_conversion_label(support_conversion)

    # Complete customer / lead / Proforma snapshot for the Finance team. These
    # values are resolved from the existing relationships instead of being
    # duplicated onto the handoff row, so legacy records are enriched too.
    quotation = None
    if record.proforma_id:
        quotation = (
            db.query(Quotation).filter(Quotation.id == record.proforma_id).first()
        )
    if not quotation and record.quotation_id:
        quotation = (
            db.query(Quotation).filter(Quotation.id == record.quotation_id).first()
        )
    customer = (
        db.query(Customer).filter(Customer.id == record.customer_id).first()
        if record.customer_id
        else None
    )

    output.contact_person = (
        (customer.contact_name if customer else None) or record.customer_name
    )
    output.customer_gstin = (quotation.gstin if quotation else None) or None
    output.company_address = (
        (quotation.address if quotation else None)
        or record.address
        or (customer.location if customer else None)
    )
    output.proforma_url = (
        (quotation.pdf_url if quotation else None) or record.quotation_url
    )
    output.lead_url = f"/leads?openLeadId={record.lead_id}"
    output.customer_url = f"/customers?customerId={record.customer_id}"
    output.notes_for_finance = (
        record.internal_finance_notes if can_manage_finance else None
    )

    if not can_manage_finance:
        output.bank_reference = None
        output.bank_name = None
        output.payment_proof_url = None
        output.internal_finance_notes = None
    return output

# ============================================================================
# FINANCE WORKFLOW ENDPOINTS
# ============================================================================

@router.get("/finance/handoffs", response_model=List[FinanceHandoffOut])
def list_finance_handoffs(
    status_filter: Optional[str] = Query("all", alias="status"),
    search: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    page: int = Query(1, ge=1),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    List Finance handoffs based on dynamic database permissions.
    - Users with payments/invoices view permission access the queue.
    - Scoped users (own/team) see their own/team deals with sensitive financial data redacted.
    - Users lacking permission receive HTTP 403.
    """
    can_view_payments = user_has_permission(current_user, "payments", "view", db)
    can_view_invoices = user_has_permission(current_user, "invoices", "view", db)
    can_view_leads = user_has_permission(current_user, "leads", "view", db)

    if not (can_view_payments or can_view_invoices or can_view_leads):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: You do not have permission to access the Finance queue."
        )

    q = db.query(FinanceHandoff)
    q = apply_related_lead_department_scope(
        q, FinanceHandoff, current_user, db
    )

    scope = get_user_view_scope(current_user, "payments", db)
    if scope == "none":
        scope = get_user_view_scope(current_user, "invoices", db)
    if scope == "none":
        scope = get_user_view_scope(current_user, "leads", db)

    current_emp = get_employee_for_user(current_user, db)
    if scope == "own":
        if not current_emp:
            return []
        q = q.filter(FinanceHandoff.sales_employee_id == current_emp.id)
    elif scope == "team":
        if current_emp:
            team_ids = get_team_employee_ids(current_emp.id, db)
            q = q.filter(FinanceHandoff.sales_employee_id.in_(team_ids))
        else:
            return []
    elif scope == "none":
        return []

    if status_filter and status_filter != "all":
        # Older handoffs may store lower-case proforma values such as
        # "unpaid". Match every alias of the requested canonical status.
        status_expr = func.upper(
            func.replace(func.replace(FinanceHandoff.status, " ", "_"), "-", "_")
        )
        q = q.filter(status_expr.in_(finance_status_filter_values(status_filter)))

    if search and search.strip():
        term = f"%{search.strip()}%"
        q = q.filter(
            or_(
                FinanceHandoff.customer_name.ilike(term),
                FinanceHandoff.company_name.ilike(term),
                FinanceHandoff.phone.ilike(term),
                FinanceHandoff.email.ilike(term),
                FinanceHandoff.quotation_number.ilike(term),
                FinanceHandoff.invoice_number.ilike(term)
            )
        )

    records = q.order_by(desc(FinanceHandoff.created_at)).offset((page - 1) * limit).limit(limit).all()

    # Sensitive finance data redacted for users without approval or edit rights on payments
    can_manage_finance = (
        user_has_permission(current_user, "payments", "approve", db) or
        user_has_permission(current_user, "payments", "edit", db) or
        user_has_permission(current_user, "invoices", "approve", db)
    )

    output = []
    for r in records:
        output.append(
            finance_handoff_out(r, db, can_manage_finance=can_manage_finance)
        )

    return output

@router.get("/sales/pending-support-conversions")
def list_pending_support_conversions(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """WON deals with a fully confirmed Finance payment awaiting Sales action.

    This is the Sales pending-action queue. It intentionally excludes anything
    already handed to Support, and is scoped to the responsible Sales owner and
    their Sales Manager (Admins see the company-wide queue). Support roles are
    rejected because this is a Sales-only action queue.
    """
    norm_role = normalize_role(current_user.role)
    current_emp = get_employee_for_user(current_user, db)

    latest_handoffs = (
        db.query(func.max(FinanceHandoff.id).label("id"))
        .group_by(FinanceHandoff.lead_id)
        .subquery()
    )
    q = (
        db.query(FinanceHandoff, Lead)
        .join(latest_handoffs, FinanceHandoff.id == latest_handoffs.c.id)
        .join(Lead, Lead.id == FinanceHandoff.lead_id)
        .filter(
            func.upper(func.trim(Lead.status)) == "WON",
            FinanceHandoff.payment_status == PAYMENT_STATUS_PAID,
            FinanceHandoff.finance_verification_status
            == FINANCE_VERIFICATION_VERIFIED,
            or_(
                FinanceHandoff.final_amount <= 0,
                FinanceHandoff.paid_amount
                >= FinanceHandoff.final_amount - 0.01,
            ),
            ~db.query(SupportHandoff.id)
            .filter(SupportHandoff.lead_id == Lead.id)
            .exists(),
        )
    )

    q = apply_related_lead_department_scope(
        q, FinanceHandoff, current_user, db
    )

    if norm_role == ROLE_ADMIN:
        pass
    elif norm_role == ROLE_SALES_MANAGER:
        team_ids = get_team_employee_ids_from_user(current_user, db)
        q = q.filter(
            or_(Lead.assigned_to.in_(team_ids), Lead.assigned_to.is_(None))
        )
    elif norm_role == ROLE_SALES_LEAD:
        team_ids = get_team_employee_ids_from_user(current_user, db)
        q = q.filter(Lead.assigned_to.in_(team_ids))
    elif norm_role == ROLE_SALES_EXECUTIVE:
        if not current_emp:
            return []
        q = q.filter(Lead.assigned_to == current_emp.id)
    else:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Sales users and Sales Managers can view pending Support conversions.",
        )

    rows = q.order_by(
        desc(FinanceHandoff.finance_verified_at), desc(FinanceHandoff.id)
    ).all()

    return [
        {
            "lead_id": lead.id,
            "customer_id": handoff.customer_id,
            "customer_name": handoff.customer_name or lead.name,
            "company_name": handoff.company_name or lead.company,
            "amount": float(handoff.paid_amount or 0.0),
            "proforma_amount": float(handoff.final_amount or 0.0),
            "payment_confirmed_at": (
                handoff.finance_verified_at
                or handoff.confirmed_at
                or handoff.payment_date
            ),
            "payment_date": handoff.payment_date,
            "payment_mode": handoff.payment_mode,
            "payment_mode_label": payment_mode_label(handoff.payment_mode),
            "proforma_number": handoff.proforma_number,
            "invoice_number": handoff.invoice_number,
            "sales_employee_id": (
                handoff.sales_employee_id or lead.assigned_to
            ),
            "sales_employee_name": (
                handoff.sales_employee_name
                or (
                    lead.assigned_employee.name
                    if lead.assigned_employee
                    else None
                )
            ),
            "lead_url": f"/leads?openLeadId={lead.id}",
        }
        for handoff, lead in rows
    ]


@router.get("/finance/handoffs/{handoff_id}", response_model=FinanceHandoffOut)
def get_finance_handoff_detail(
    handoff_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Get details of a specific finance handoff.
    Sensitive financial notes and bank details are redacted for non-finance managers.
    """
    can_view_payments = user_has_permission(current_user, "payments", "view", db)
    can_view_invoices = user_has_permission(current_user, "invoices", "view", db)
    can_view_leads = user_has_permission(current_user, "leads", "view", db)

    if not (can_view_payments or can_view_invoices or can_view_leads):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")

    handoff = db.query(FinanceHandoff).filter(FinanceHandoff.id == handoff_id).first()
    if not handoff:
        raise HTTPException(status_code=404, detail="Finance handoff not found.")
    _ensure_handoff_department_access(handoff, current_user, db)

    scope = get_user_view_scope(current_user, "payments", db)
    if scope == "none":
        scope = get_user_view_scope(current_user, "invoices", db)
    if scope == "none":
        scope = get_user_view_scope(current_user, "leads", db)

    current_emp = get_employee_for_user(current_user, db)
    if scope == "own":
        if not current_emp or handoff.sales_employee_id != current_emp.id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied to this deal.")
    elif scope == "team":
        if not current_emp:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied to this deal.")
        team_ids = get_team_employee_ids(current_emp.id, db)
        if handoff.sales_employee_id not in team_ids:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied to this deal.")

    can_manage_finance = (
        user_has_permission(current_user, "payments", "approve", db) or
        user_has_permission(current_user, "payments", "edit", db) or
        user_has_permission(current_user, "invoices", "approve", db)
    )

    out = finance_handoff_out(handoff, db, can_manage_finance=can_manage_finance)
    return out

@router.post("/finance/handoffs/{handoff_id}/confirm-payment", response_model=FinanceHandoffOut)
def confirm_finance_payment(
    handoff_id: int,
    payload: FinancePaymentConfirmRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("payments", "approve"))
):
    """
    Finance confirms customer payment (status -> PAID).
    Requires 'approve' permission on 'payments' module.
    """
    handoff = (
        db.query(FinanceHandoff)
        .filter(FinanceHandoff.id == handoff_id)
        .first()
    )
    if handoff:
        # Enforce department isolation before the workflow mutates anything.
        # A missing handoff is reported by the workflow service below, which
        # keeps the existing 404 contract for callers.
        _ensure_handoff_department_access(handoff, current_user, db)

    try:
        updated_handoff = WorkflowService.confirm_finance_payment(
            db=db,
            handoff_id=handoff_id,
            payment_data=payload.dict(),
            current_user=current_user
        )
        # Payment confirmation also moves the deal to WON. A mapped partner
        # lead must reflect that conversion in WA HRMS even when the deal was
        # not marked WON through the Leads WON endpoint. The duplicate guard in
        # the sync service makes this a no-op when converted is already synced.
        if updated_handoff and updated_handoff.lead_id:
            lead = db.query(Lead).filter(Lead.id == updated_handoff.lead_id).first()
            if lead and lead.channel_partner_lead_id:
                sync_channel_partner_status_for_lead(
                    db, lead, crm_status=lead.status, review_note=None
                )
        if isinstance(updated_handoff, FinanceHandoff):
            return finance_handoff_out(
                updated_handoff, db, can_manage_finance=True
            )
        return updated_handoff
    except PermissionError as pe:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(pe))
    except ValueError as ve:
        message = str(ve)
        code = (
            status.HTTP_404_NOT_FOUND
            if "not found" in message.lower()
            else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(status_code=code, detail=message)
    except Exception as e:
        logger.error(f"Error confirming payment: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to confirm payment: {str(e)}")

_FINANCE_PROOF_ALLOWED_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "application/pdf": ".pdf",
}
_FINANCE_PROOF_MAX_BYTES = 10 * 1024 * 1024


def _looks_like_payment_proof(first_chunk: bytes, extension: str) -> bool:
    """Basic signature check so a renamed executable is not stored as proof."""
    if extension == ".pdf":
        return first_chunk.startswith(b"%PDF")
    if extension == ".png":
        return first_chunk.startswith(b"\x89PNG\r\n\x1a\n")
    if extension == ".jpg":
        return first_chunk.startswith(b"\xff\xd8\xff")
    if extension == ".webp":
        return (
            first_chunk[:4] == b"RIFF" and first_chunk[8:12] == b"WEBP"
        )
    return False


@router.post("/finance/handoffs/{handoff_id}/payment-proof")
async def upload_finance_payment_proof(
    handoff_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("payments", "approve")),
):
    """Store an optional bank-transaction proof for Finance confirmation.

    The proof is served from the existing ``/uploads`` static mount and only an
    authorized Finance approver can upload it for a pending handoff.
    """
    handoff = (
        db.query(FinanceHandoff)
        .filter(FinanceHandoff.id == handoff_id)
        .first()
    )
    if not handoff:
        raise HTTPException(status_code=404, detail="Finance handoff not found.")
    _ensure_handoff_department_access(handoff, current_user, db)
    if (
        normalize_finance_verification_status(
            handoff.finance_verification_status
        )
        == "VERIFIED"
        or normalize_payment_status(handoff.payment_status) == "PAID"
    ):
        raise HTTPException(
            status_code=400,
            detail="This payment is already verified; a new proof cannot be uploaded.",
        )

    content_type = (file.content_type or "").split(";")[0].strip().lower()
    extension = _FINANCE_PROOF_ALLOWED_TYPES.get(content_type)
    if not extension:
        filename_ext = Path(file.filename or "").suffix.lower()
        if filename_ext in {".jpg", ".jpeg", ".png", ".webp", ".pdf"}:
            extension = ".jpg" if filename_ext == ".jpeg" else filename_ext
        else:
            raise HTTPException(
                status_code=422,
                detail="Only JPG, PNG, WEBP images or PDF files can be uploaded.",
            )

    assert_storage_quota(db, tenant_of(handoff))
    target_dir = storage_directory_for_write(
        FINANCE_PAYMENT_PROOF_DIR, handoff.id, tenant_of(handoff)
    )
    target_name = f"proof_{uuid.uuid4().hex}{extension}"
    target_path = target_dir / target_name

    total = 0
    try:
        with target_path.open("wb") as out:
            first_chunk = await file.read(1024 * 1024)
            if not first_chunk:
                raise HTTPException(
                    status_code=422, detail="The uploaded payment proof is empty."
                )
            if not _looks_like_payment_proof(first_chunk, extension):
                raise HTTPException(
                    status_code=422,
                    detail="The uploaded file is not a valid image or PDF of the declared type.",
                )
            total += len(first_chunk)
            if total > _FINANCE_PROOF_MAX_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail="Payment proof must be 10 MB or smaller.",
                )
            out.write(first_chunk)
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > _FINANCE_PROOF_MAX_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail="Payment proof must be 10 MB or smaller.",
                    )
                out.write(chunk)
    except HTTPException:
        target_path.unlink(missing_ok=True)
        raise
    except Exception as exc:
        target_path.unlink(missing_ok=True)
        logger.exception("Finance payment proof upload failed")
        raise HTTPException(
            status_code=500,
            detail=f"Could not store the payment proof: {exc}",
        )

    return {
        "url": f"{FINANCE_PAYMENT_PROOF_URL_PREFIX}{handoff.id}/{target_name}",
        "filename": file.filename,
        "content_type": content_type,
        "size_bytes": total,
    }


# ============================================================================
# PROFORMA PAYMENT MODE ENDPOINTS
# ============================================================================

@router.get(
    "/leads/{lead_id}/proforma-payment",
    response_model=ProformaPaymentDetailsOut,
)
def get_proforma_payment_details(
    lead_id: int,
    proforma_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return the Proforma Payment Details modal payload for a lead.

    The latest Proforma is used unless an explicit ``proforma_id`` is passed.
    No Lead status is changed by reading this endpoint.
    """
    try:
        return ProformaPaymentWorkflowService.get_payment_details(
            db, lead_id, current_user, proforma_id
        )
    except ProformaPaymentPermissionError as pe:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(pe))
    except ProformaPaymentWorkflowError as we:
        message = str(we)
        code = (
            status.HTTP_404_NOT_FOUND
            if "not found" in message.lower() or "no proforma" in message.lower()
            else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(status_code=code, detail=message)
    except Exception as e:
        logger.error(
            f"Error loading Proforma payment details for lead {lead_id}: {e}",
            exc_info=True,
        )
        raise HTTPException(
            status_code=500,
            detail=f"Failed to load Proforma payment details: {str(e)}",
        )


@router.post(
    "/leads/{lead_id}/proforma-payment-mode",
    response_model=ProformaPaymentDetailsOut,
)
def select_proforma_payment_mode(
    lead_id: int,
    payload: ProformaPaymentModeRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Sales selects Online Payment Link or Bank Transfer for a Proforma.

    * Online: a payment link is generated and the Lead is **not** marked WON.
    * Bank Transfer: a Finance verification request is created. The Lead is
      marked WON only after an authorized Finance user confirms the payment.
    """
    try:
        return ProformaPaymentWorkflowService.select_payment_mode(
            db,
            lead_id,
            payment_mode=payload.payment_mode,
            current_user=current_user,
            proforma_id=payload.proforma_id,
            bank_reference=payload.bank_reference,
            payment_date=payload.payment_date,
            notes=payload.notes,
            send_link=payload.send_link,
        )
    except ProformaPaymentPermissionError as pe:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(pe))
    except ProformaPaymentWorkflowError as we:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(we)
        )
    except Exception as e:
        logger.error(
            f"Error selecting Proforma payment mode for lead {lead_id}: {e}",
            exc_info=True,
        )
        raise HTTPException(
            status_code=500,
            detail=f"Failed to select the Proforma payment mode: {str(e)}",
        )


@router.post(
    "/finance/handoffs/{handoff_id}/request-clarification",
    response_model=FinanceHandoffOut,
)
def request_finance_clarification(
    handoff_id: int,
    payload: FinanceClarificationRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("payments", "approve")),
):
    """Finance requests clarification. Sales is notified and may resubmit."""
    try:
        handoff = ProformaPaymentWorkflowService.request_clarification(
            db, handoff_id, reason=payload.reason, current_user=current_user
        )
        return finance_handoff_out(handoff, db, can_manage_finance=True)
    except ProformaPaymentPermissionError as pe:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(pe))
    except ProformaPaymentWorkflowError as we:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(we)
        )
    except Exception as e:
        logger.error(
            f"Error requesting clarification for handoff {handoff_id}: {e}",
            exc_info=True,
        )
        raise HTTPException(
            status_code=500,
            detail=f"Failed to request clarification: {str(e)}",
        )


@router.post(
    "/finance/handoffs/{handoff_id}/reject-payment",
    response_model=FinanceHandoffOut,
)
def reject_finance_payment(
    handoff_id: int,
    payload: FinanceRejectionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("payments", "approve")),
):
    """Finance rejects a bank-transfer payment. Sales is notified to resubmit."""
    try:
        handoff = ProformaPaymentWorkflowService.reject_payment(
            db, handoff_id, reason=payload.reason, current_user=current_user
        )
        return finance_handoff_out(handoff, db, can_manage_finance=True)
    except ProformaPaymentPermissionError as pe:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(pe))
    except ProformaPaymentWorkflowError as we:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(we)
        )
    except Exception as e:
        logger.error(
            f"Error rejecting payment for handoff {handoff_id}: {e}",
            exc_info=True,
        )
        raise HTTPException(
            status_code=500, detail=f"Failed to reject payment: {str(e)}"
        )


@router.get("/finance/handoffs/{handoff_id}/download-invoice")
def download_finance_handoff_invoice(
    handoff_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Downloads official statutory Tax Invoice PDF for a finance handoff record.
    Accessible to authorized users (Finance, Admin, Managers).
    If an official Quotation record is missing, it dynamically synthesizes and records it.
    """
    can_view = (
        user_has_permission(current_user, "invoices", "view", db) or
        user_has_permission(current_user, "payments", "view", db) or
        user_has_permission(current_user, "leads", "view", db)
    )
    if not can_view:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")

    handoff = db.query(FinanceHandoff).filter(FinanceHandoff.id == handoff_id).first()
    if not handoff:
        raise HTTPException(status_code=404, detail="Finance handoff not found.")
    _ensure_handoff_department_access(handoff, current_user, db)

    from models.quotation import Quotation
    doc = None
    if handoff.invoice_number:
        doc = db.query(Quotation).filter(Quotation.doc_number == handoff.invoice_number.strip()).first()
    if not doc and handoff.lead_id:
        doc = db.query(Quotation).filter(
            Quotation.lead_id == handoff.lead_id,
            Quotation.doc_type == "invoice"
        ).order_by(desc(Quotation.created_at)).first()

    if not doc:
        # Reconstruct and persist the statutory Tax Invoice from handoff
        invoice_num = handoff.invoice_number or f"CHN/INV/26/{handoff.id:04d}"
        paid_amt = float(handoff.paid_amount or handoff.final_amount or 0.0)
        sub_val = round(paid_amt / 1.18, 2)
        tax_val = round(paid_amt - sub_val, 2)
        cgst_val = round(tax_val / 2.0, 2)
        sgst_val = round(tax_val / 2.0, 2)

        line_items_data = handoff.products_services or [
            {
                "description": handoff.customer_requirements or "WAHRMS Business Solution Subscription",
                "qty": 1,
                "rate": paid_amt,
                "amount": paid_amt
            }
        ]

        handoff_is_paid = normalize_finance_status(handoff.status) == FINANCE_STATUS_PAID

        doc = Quotation(
            doc_type="invoice",
            doc_number=invoice_num,
            status="issued",
            payment_status="paid" if handoff_is_paid else "unpaid",
            lead_id=handoff.lead_id,
            customer_id=handoff.customer_id,
            customer_name=handoff.customer_name or "Valued Client",
            company_name=handoff.company_name or "",
            phone=handoff.phone or "",
            email=handoff.email or "",
            address=handoff.address or "Chennai, Tamil Nadu",
            state="Tamil Nadu",
            state_code="33",
            tax_mode="intra",
            subtotal=sub_val,
            cgst=cgst_val,
            sgst=sgst_val,
            igst=0.0,
            tax_total=tax_val,
            grand_total=paid_amt,
            amount_paid=paid_amt if handoff_is_paid else 0.0,
            line_items=line_items_data,
            terms_and_conditions="1. Payment received and verified by Finance.\n2. Goods/Services supplied as per Purchase Order.\n3. Subject to Chennai jurisdiction.",
            prepared_by=getattr(current_user, 'full_name', None) or getattr(current_user, 'name', None) or current_user.username or "Finance Department",
            issue_date=handoff.payment_date or handoff.confirmed_at or handoff.created_at or datetime.utcnow()
        )
        db.add(doc)
        handoff.invoice_number = invoice_num
        handoff.invoice_url = f"/api/integrations/waquote/invoices/{invoice_num}/download"
        db.commit()
        db.refresh(doc)

    from services.pdf_service import generate_tax_invoice_pdf
    pdf_bytes = generate_tax_invoice_pdf(doc)
    clean_num = (doc.doc_number or f"INV-{doc.id}").replace("/", "-").replace("\\", "-")
    filename = f"Tax_Invoice_{clean_num}.pdf"

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Document-Type": "invoice"
        }
    )

# ============================================================================
# SUPPORT ONBOARDING ENDPOINTS
# ============================================================================

# ============================================================================
# SUPPORT WORKFLOW & ASSIGNMENT ENDPOINTS
# ============================================================================

@router.get("/support-managers", response_model=List[SupportManagerOut])
def list_support_managers(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Returns list of active users who have the Support Manager role.
    Used for the required 'Assign to Support Manager' dropdown in Sales Deal WON workflow.
    """
    managers = WorkflowService.get_active_support_managers(db)
    return managers

@router.get("/support/handoffs", response_model=List[SupportHandoffOut])
def list_support_handoffs(
    status_filter: Optional[str] = Query("all", alias="status"),
    search: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    page: int = Query(1, ge=1),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    List Support onboarding queue.
    - Support Managers see their own and their Support Executives' onboarding assignments.
    - Support Executives see ONLY assignments assigned to them.
    - Admins see company-wide records.
    - Sales roles are strictly forbidden from internal support tickets.
    """
    norm_role = normalize_role(current_user.role)
    if norm_role in [ROLE_SALES_MANAGER, ROLE_SALES_LEAD, ROLE_SALES_EXECUTIVE]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Sales team cannot access internal Support onboarding and tickets."
        )

    if not user_has_permission(current_user, "support_tickets", "view", db):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied to Support onboarding queue.")

    q = db.query(SupportHandoff)
    q = apply_related_lead_department_scope(
        q, SupportHandoff, current_user, db
    )
    current_emp = get_employee_for_user(current_user, db)

    if norm_role == ROLE_SUPPORT_EXECUTIVE:
        if not current_emp:
            return []
        q = q.filter(SupportHandoff.assigned_agent_id == current_emp.id)
    elif norm_role == ROLE_SUPPORT_MANAGER:
        if not current_emp:
            return []
        team_emp_ids = get_team_employee_ids_from_user(current_user, db)
        converted_lead_ids = (
            db.query(Lead.id)
            .filter(
                func.upper(func.trim(Lead.status)).in_(
                    sorted(CONVERTED_TO_SUPPORT_STATUSES)
                )
            )
        )
        q = q.filter(
            or_(
                SupportHandoff.support_manager_id == current_emp.id,
                SupportHandoff.assigned_agent_id.in_(team_emp_ids),
                # Converted-but-unassigned handoffs must be visible so the
                # Support Manager can perform the explicit Support assignment.
                (
                    SupportHandoff.assigned_agent_id.is_(None)
                    & SupportHandoff.lead_id.in_(converted_lead_ids)
                ),
            )
        )
    elif norm_role != ROLE_ADMIN:
        scope = get_user_view_scope(current_user, "support_tickets", db)
        if scope == "own":
            if not current_emp:
                return []
            q = q.filter(SupportHandoff.assigned_agent_id == current_emp.id)
        elif scope == "team":
            if not current_emp:
                return []
            team_ids = get_team_employee_ids_from_user(current_user, db)
            q = q.filter(
                or_(
                    SupportHandoff.support_manager_id.in_(team_ids),
                    SupportHandoff.assigned_agent_id.in_(team_ids)
                )
            )
        elif scope == "none":
            return []

    if status_filter and status_filter.strip().lower() != "all":
        try:
            canonical_status = require_support_status(status_filter)
        except InvalidSupportStatusError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        storage_values = support_status_storage_values(canonical_status)
        q = q.filter(func.upper(SupportHandoff.onboarding_status).in_(storage_values))

    if search and search.strip():
        term = f"%{search.strip()}%"
        q = q.filter(
            or_(
                SupportHandoff.customer_name.ilike(term),
                SupportHandoff.company_name.ilike(term),
                SupportHandoff.product_service.ilike(term),
                SupportHandoff.support_manager_name.ilike(term),
                SupportHandoff.phone.ilike(term),
                SupportHandoff.email.ilike(term),
                SupportHandoff.invoice_number.ilike(term),
                SupportHandoff.quotation_number.ilike(term)
            )
        )

    records = q.order_by(desc(SupportHandoff.created_at)).offset((page - 1) * limit).limit(limit).all()
    return [support_handoff_out(record, db) for record in records]

@router.get("/support/handoffs/{support_id}", response_model=SupportHandoffOut)
def get_support_handoff_detail(
    support_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Get Support onboarding record details.
    """
    norm_role = normalize_role(current_user.role)
    if norm_role in [ROLE_SALES_MANAGER, ROLE_SALES_LEAD, ROLE_SALES_EXECUTIVE]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Sales team cannot access internal Support onboarding and tickets."
        )

    if not user_has_permission(current_user, "support_tickets", "view", db):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")

    record = db.query(SupportHandoff).filter(SupportHandoff.id == support_id).first()
    if not record:
        raise HTTPException(status_code=404, detail="Support onboarding record not found.")
    _ensure_handoff_department_access(record, current_user, db)

    current_emp = get_employee_for_user(current_user, db)

    if norm_role == ROLE_SUPPORT_EXECUTIVE:
        if not current_emp or record.assigned_agent_id != current_emp.id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: You can only view assignments given to you.")
    elif norm_role == ROLE_SUPPORT_MANAGER:
        team_emp_ids = get_team_employee_ids_from_user(current_user, db)
        converted_unassigned = (
            record.assigned_agent_id is None
            and record.lead is not None
            and is_converted_to_support_status(record.lead.status)
        )
        if not current_emp or (
            record.support_manager_id != current_emp.id
            and record.assigned_agent_id not in team_emp_ids
            and not converted_unassigned
        ):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: You can only view assignments for your support team.")
    elif norm_role != ROLE_ADMIN:
        scope = get_user_view_scope(current_user, "support_tickets", db)
        if scope == "own":
            if not current_emp or record.assigned_agent_id != current_emp.id:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")
        elif scope == "team":
            team_ids = get_team_employee_ids_from_user(current_user, db)
            if not current_emp or (record.support_manager_id not in team_ids and record.assigned_agent_id not in team_ids):
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")

    return support_handoff_out(record, db)

@router.put("/support/handoffs/{support_id}/status", response_model=SupportHandoffOut)
def update_support_onboarding_status(
    support_id: int,
    payload: SupportStatusUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("support_tickets", "edit"))
):
    """
    Support team updates onboarding lifecycle.
    Support Managers can only manage assignments given to them.
    """
    record = db.query(SupportHandoff).filter(SupportHandoff.id == support_id).first()
    if not record:
        raise HTTPException(status_code=404, detail="Support onboarding record not found.")
    _ensure_handoff_department_access(record, current_user, db)

    requested_status = (
        payload.support_status or payload.onboarding_status or payload.status
    )
    if requested_status is not None:
        try:
            require_support_status(requested_status)
        except InvalidSupportStatusError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    norm_role = normalize_role(current_user.role)
    current_emp = get_employee_for_user(current_user, db)
    if norm_role == ROLE_SUPPORT_EXECUTIVE:
        if not current_emp or record.assigned_agent_id != current_emp.id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: You can only manage assignments given to you.")
    elif norm_role == ROLE_SUPPORT_MANAGER:
        team_ids = get_team_employee_ids_from_user(current_user, db)
        if not current_emp or (
            record.support_manager_id != current_emp.id
            and record.assigned_agent_id not in team_ids
        ):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: You can only manage assignments for your support team.")
    elif norm_role != ROLE_ADMIN:
        scope = get_user_view_scope(current_user, "support_tickets", db)
        if scope == "own":
            if not current_emp or record.assigned_agent_id != current_emp.id:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")
        elif scope == "team":
            team_ids = get_team_employee_ids_from_user(current_user, db)
            if not current_emp or (
                record.support_manager_id not in team_ids
                and record.assigned_agent_id not in team_ids
            ):
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")
        elif scope == "none":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")

    try:
        updated = WorkflowService.update_support_status(
            db=db,
            support_id=support_id,
            update_data=payload.dict(exclude_unset=True),
            current_user=current_user
        )
        return support_handoff_out(updated, db)
    except InvalidSupportStatusError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except ValueError as ve:
        raise HTTPException(status_code=404, detail=str(ve))
    except Exception as e:
        logger.error(f"Error updating support status: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to update support status: {str(e)}")

@router.put("/support/handoffs/{support_id}/reassign", response_model=SupportHandoffOut)
def reassign_support_manager(
    support_id: int,
    payload: SupportReassignRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Admin reassigns Support Manager for an onboarding handoff.
    Restricted to Admin.
    """
    norm_role = (current_user.role or "").strip().upper()
    can_reassign = norm_role == "ADMIN" or user_has_permission(current_user, "support_tickets", "assign", db)
    if not can_reassign:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: Only Admin can reassign the Support Manager.")

    # Enforce department isolation before the workflow mutates anything. A
    # missing/out-of-scope record is reported by the workflow service below,
    # which keeps the existing 400 contract for callers.
    record = db.query(SupportHandoff).filter(SupportHandoff.id == support_id).first()
    if record is not None:
        _ensure_handoff_department_access(record, current_user, db)

    try:
        updated = WorkflowService.reassign_support_manager(
            db=db,
            support_id=support_id,
            new_manager_id=payload.support_manager_id,
            current_user=current_user
        )
        return support_handoff_out(updated, db)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        logger.error(f"Error reassigning support manager: {e}", exc_info=True)
@router.get("/deal/{lead_id}/proformas")
@router.get("/leads/{lead_id}/proformas")
def get_deal_proformas(
    lead_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Fetches all authoritative Proforma Invoices belonging to a lead/customer.
    Returns product details, line items, user counts, bundles, and add-ons.
    """
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail=f"Lead #{lead_id} not found.")
    ensure_lead_department_access(lead, current_user, db)

    try:
        return WorkflowService.get_lead_proforma_invoices(db=db, lead_id=lead_id)
    except ValueError as ve:
        raise HTTPException(status_code=404, detail=str(ve))
    except Exception as e:
        logger.error(f"Error fetching proformas for lead {lead_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to fetch proforma invoices: {str(e)}")

@router.post("/deal/{lead_id}/won")
def mark_deal_won_workflow(
    lead_id: int,
    payload: DealWonRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Sales marks a deal as WON. Won is a Sales-only milestone; Support is not
    assigned or notified here. Support assignment becomes available only after
    an explicit Converted to Support transition.
    """
    if (
        normalize_role(current_user.role)
        in [ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE]
        or (current_user.department or "").strip().upper() == "SUPPORT"
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Support team cannot modify the Sales lead status.",
        )

    can_edit = user_has_permission(current_user, "leads", "edit", db) or current_user.role in ["ADMIN", "MANAGER", "SALES"]
    if not can_edit:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You do not have permission to close deals as WON.")

    # Enforce department isolation before the workflow mutates anything. A
    # missing/out-of-scope lead is reported by the workflow service below,
    # which keeps the existing 400 contract for callers.
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if lead is not None:
        ensure_lead_department_access(lead, current_user, db)

    try:
        result = WorkflowService.complete_deal_won_workflow(
            db=db,
            lead_id=lead_id,
            won_data=payload.dict(exclude_unset=True),
            current_user=current_user
        )
        # This legacy WON endpoint is used by the mobile app. It must push the
        # same converted status as POST /leads/{id}/won.
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if lead and lead.channel_partner_lead_id:
            sync_result = sync_channel_partner_status_for_lead(
                db, lead, crm_status="WON", review_note=None
            )
            if isinstance(result, dict):
                result["channelPartnerSync"] = sync_result
        return result
    except ValueError as ve:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(ve))
    except Exception as e:
        logger.error(f"Error marking deal won: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to process deal WON workflow: {str(e)}")

# ============================================================================
# AUDIT & TIMELINE ENDPOINTS
# ============================================================================

@router.get("/deal/{lead_id}/summary")
def get_deal_workflow_summary(
    lead_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Provides an integrated cross-team summary (Sales -> Finance -> Support) for a specific deal.
    """
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Deal/Lead not found.")
    ensure_lead_department_access(lead, current_user, db)

    finance = db.query(FinanceHandoff).filter(FinanceHandoff.lead_id == lead_id).first()
    support = db.query(SupportHandoff).filter(SupportHandoff.lead_id == lead_id).first()

    can_manage_finance = (
        user_has_permission(current_user, "payments", "approve", db) or
        user_has_permission(current_user, "payments", "edit", db) or
        user_has_permission(current_user, "invoices", "approve", db)
    )

    finance_dict = None
    if finance:
        finance_dict = FinanceHandoffOut.model_validate(finance).model_dump()
        if not can_manage_finance:
            finance_dict["bank_reference"] = None
            finance_dict["bank_name"] = None
            finance_dict["internal_finance_notes"] = None

    support_dict = support_handoff_out(support, db).model_dump() if support else None

    return {
        "ok": True,
        "lead_id": lead.id,
        "customer_id": lead.customer.id if lead.customer else (finance.customer_id if finance else None),
        "sales_stage": lead.status,
        "finance_stage": finance.status if finance else "NOT_INITIATED",
        "support_stage": support.onboarding_status if support else "NOT_INITIATED",
        "finance": finance_dict,
        "support": support_dict
    }

@router.get("/deal/{lead_id}/timeline", response_model=List[WorkflowTimelineEventOut])
def get_deal_workflow_timeline(
    lead_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Returns auditable timeline events across Sales, Finance, and Support for a deal.
    """
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Deal/Lead not found.")
    ensure_lead_department_access(lead, current_user, db)

    events = db.query(WorkflowTimelineEvent).filter(
        WorkflowTimelineEvent.lead_id == lead_id
    ).order_by(desc(WorkflowTimelineEvent.created_at)).all()
    return events

@router.post("/deal/{lead_id}/handoff-to-finance")
def trigger_manual_finance_handoff(
    lead_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Explicitly trigger or re-sync Finance handoff for a Deal.
    Requires edit permission on leads.
    """
    if not user_has_permission(current_user, "leads", "edit", db):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")

    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found.")
    ensure_lead_department_access(lead, current_user, db)

    scope = get_user_view_scope(current_user, "leads", db)
    if scope == "own":
        current_emp = get_employee_for_user(current_user, db)
        if not current_emp or lead.assigned_to != current_emp.id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")

    handoff = WorkflowService.trigger_finance_handoff_on_won(db=db, lead=lead, performed_by_user=current_user)
    return {
        "ok": True,
        "message": f"Finance handoff created for deal #{lead.id}",
        "handoff_id": handoff.id,
        "status": handoff.status
    }
