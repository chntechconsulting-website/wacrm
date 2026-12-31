import json
import logging
import re
from typing import Dict, Any, Optional, List
from datetime import datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.orm import Session, load_only
from sqlalchemy import and_, desc, func, or_
from pydantic import BaseModel

from database import get_db
from models.user import User
from models.employee import Employee
from models.lead import Lead
from models.customer import Customer
from models.activity import LeadActivity
from models.quotation import Quotation, WAHRMSBundle
from models.audit_log import AuditLog
from models.finance import Payment
from models.workflow import FinanceHandoff
from services.auth import get_current_user, require_roles
from services.business_development_service import (
    apply_lead_department_scope,
    bd_lead_id_subquery,
    ensure_customer_department_access,
    ensure_lead_department_access,
    lead_belongs_to_bd,
    user_is_bd,
)
from services.permission_service import (
    is_finance_or_admin, 
    is_finance_team,
    user_has_permission,
    apply_billing_scope_filter,
    is_user_authorized_for_billing_doc,
    get_user_view_scope,
)
from services.hierarchy_service import (
    normalize_role,
    get_team_employee_ids_from_user,
    get_team_user_ids,
    ROLE_ADMIN,
    ROLE_SALES_MANAGER,
    ROLE_SALES_LEAD,
    ROLE_SALES_EXECUTIVE,
    ROLE_SUPPORT_MANAGER,
    ROLE_SUPPORT_EXECUTIVE
)
from services.billing_catalog import (
    DEFAULT_BIOMETRIC_BUNDLES,
    DEFAULT_WAHRMS_BUNDLES,
    enrich_bundle_items_with_plans,
    get_bundle_plans,
    get_default_bundle,
    reconcile_wahrms_bundle_items,
    validate_custom_plan_items,
    WAHRMS_PACKAGE_CODES
)
from services.billing_terms import default_terms_for_category
from services.quotation_lead_link_service import (
    find_matching_leads,
    link_quotation_to_lead,
    serialize_lead_brief,
)
from services.upsell_service import (
    extract_line_item_licences,
    get_document_licence_count,
    is_upsell_document,
    resolve_base_document,
    resolve_linked_lead,
)
from utils.document_status import (
    invoice_document_status,
    normalize_invoice_document_status,
)
from utils.payment_status import FINANCE_STATUS_PAID, normalize_finance_status

logger = logging.getLogger("waquote_router")

router = APIRouter(prefix="/integrations/waquote", tags=["WA Quote ERP Integration"])

class LineItemInput(BaseModel):
    description: str
    hsn: Optional[str] = ""
    qty: float = 1.0
    rate: float = 0.0
    gstRate: float = 0.18
    discount: float = 0.0
    amount: Optional[float] = 0.0

class LinkLeadRequest(BaseModel):
    lead_id: int


class CreateDocumentRequest(BaseModel):
    doc_type: str = "quotation" # quotation, proforma, invoice, po
    selected_bundle: Optional[str] = None # hr_atm, hr_payroll, hr_atm_payroll, bio_standard...
    product_category: Optional[str] = "wahrms" # wahrms, biometric
    allow_duplicate: Optional[bool] = False
    doc_number: Optional[str] = None
    status: str = "issued"
    payment_status: str = "unpaid"
    
    lead_id: Optional[int] = None
    customer_id: Optional[int] = None
    source_quotation_id: Optional[int] = None
    source_quotation_number: Optional[str] = None

    # Existing-customer additional purchase (upsell) metadata. An upsell is
    # always a new Proforma linked to the same customer and parent purchase.
    is_upsell: Optional[bool] = False
    parent_quotation_id: Optional[int] = None
    upsell_original_licences: Optional[int] = None
    upsell_added_licences: Optional[int] = None

    
    customer_name: str
    company_name: Optional[str] = ""
    phone: Optional[str] = ""
    email: Optional[str] = ""
    address: Optional[str] = ""
    state: Optional[str] = "Tamil Nadu"
    state_code: Optional[str] = "33"
    gstin: Optional[str] = ""
    
    tax_mode: Optional[str] = "intra"
    subtotal: float = 0.0
    cgst: float = 0.0
    sgst: float = 0.0
    igst: float = 0.0
    tax_total: float = 0.0
    round_off: float = 0.0
    grand_total: float = 0.0
    amount_paid: float = 0.0
    
    line_items: List[Dict[str, Any]] = []
    terms_and_conditions: Optional[str] = ""
    notes: Optional[str] = ""
    prepared_by: Optional[str] = ""
    pdf_url: Optional[str] = ""
    company_id: Optional[str] = None
    company: Optional[Dict[str, Any]] = None
    logo_ref: Optional[str] = None
    issuer_gstin: Optional[str] = None
    issuer_pan: Optional[str] = None
    document_prefix: Optional[str] = None


ISSUER_COMPANY_IDS = {"wahrms", "chn-tech"}


def _normalize_company_id(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    return normalized if normalized in ISSUER_COMPANY_IDS else None


def _default_company_id(product_category: Any) -> str:
    category = str(product_category or "").strip().lower()
    return "chn-tech" if category == "biometric" else "wahrms"


def _company_payload_value(company: Any, *keys: str) -> Optional[str]:
    if not isinstance(company, dict):
        return None
    for key in keys:
        value = company.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _resolved_issuer_values(
    payload: CreateDocumentRequest,
    product_category: Any,
    existing: Optional[Quotation] = None,
    default_prefix: Optional[str] = None,
) -> Dict[str, Optional[str]]:
    """Resolve the issuer snapshot without inventing a new company for edits.

    Existing rows keep their saved issuer unless the caller explicitly sends a
    different company. Historical rows without an issuer fall back to the
    category-derived issuer at read time, never by rewriting the row.
    """
    company = payload.company if isinstance(payload.company, dict) else {}
    company_payload_id = _company_payload_value(
        company, "companyId", "company_id", "id"
    )
    requested_company_id = _normalize_company_id(
        payload.company_id or company_payload_id
    )
    existing_company_id = (
        _normalize_company_id(getattr(existing, "company_id", None))
        if existing else None
    )
    company_id = (
        requested_company_id
        or existing_company_id
        or _default_company_id(product_category)
    )
    company_changed = bool(
        requested_company_id and requested_company_id != existing_company_id
    )

    payload_logo = (payload.logo_ref or "").strip() or _company_payload_value(
        company, "logoType", "logoRef", "logo_ref"
    )
    if payload_logo:
        logo_ref = payload_logo
    elif company_changed:
        logo_ref = company_id
    else:
        logo_ref = (getattr(existing, "logo_ref", None) if existing else None) or company_id

    def _resolve_field(
        attr_name: str,
        payload_value: Optional[str],
        *company_keys: str,
    ) -> Optional[str]:
        value = payload_value.strip() if isinstance(payload_value, str) else ""
        if value:
            return value
        company_value = _company_payload_value(company, *company_keys)
        if company_value:
            return company_value
        if company_changed:
            return None
        return getattr(existing, attr_name, None) if existing else None

    return {
        "company_id": company_id,
        "logo_ref": logo_ref,
        "issuer_gstin": _resolve_field("issuer_gstin", payload.issuer_gstin, "gstin"),
        "issuer_pan": _resolve_field("issuer_pan", payload.issuer_pan, "pan"),
        "document_prefix": (
            _resolve_field(
                "document_prefix",
                payload.document_prefix,
                "documentPrefix",
                "document_prefix",
            )
            or default_prefix
        ),
    }


def _issuer_snapshot_for_record(record: Quotation) -> Dict[str, Any]:
    category = getattr(record, "product_category", None) or "wahrms"
    company_id = (
        _normalize_company_id(getattr(record, "company_id", None))
        or _default_company_id(category)
    )
    return {
        "companyId": company_id,
        "logoRef": getattr(record, "logo_ref", None) or company_id,
        "gstin": getattr(record, "issuer_gstin", None),
        "pan": getattr(record, "issuer_pan", None),
        "documentPrefix": getattr(record, "document_prefix", None),
    }


def _serialize_issuer_fields(record: Quotation) -> Dict[str, Any]:
    issuer = _issuer_snapshot_for_record(record)
    return {
        "companyId": issuer["companyId"],
        "logoRef": issuer["logoRef"],
        "issuerGstin": issuer["gstin"],
        "issuerPan": issuer["pan"],
        "documentPrefix": issuer["documentPrefix"],
        "issuer": issuer,
    }


def _serialize_upsell_fields(
    record: Quotation,
    db: Optional[Session] = None,
    *,
    parent_numbers: Optional[Dict[int, str]] = None,
) -> Dict[str, Any]:
    is_upsell = bool(getattr(record, "is_upsell", False))
    parent_id = getattr(record, "parent_quotation_id", None)
    parent_number = None
    if parent_id:
        if parent_numbers is not None:
            parent_number = parent_numbers.get(parent_id)
        elif db is not None:
            parent = (
                db.query(Quotation.id, Quotation.doc_number)
                .filter(Quotation.id == parent_id)
                .first()
            )
            parent_number = parent[1] if parent else None
    return {
        "isUpsell": is_upsell,
        "parentQuotationId": parent_id,
        "parentQuotationNumber": parent_number,
        "upsellOriginalLicences": getattr(record, "upsell_original_licences", None),
        "upsellAddedLicences": getattr(record, "upsell_added_licences", None),
    }


def _resolve_quotation_document(doc_id: str, db: Session) -> Quotation:
    clean_id = str(doc_id or "").replace("local_", "").strip()
    record = None
    if clean_id.isdigit():
        record = db.query(Quotation).filter(Quotation.id == int(clean_id)).first()
    if not record:
        record = db.query(Quotation).filter(Quotation.doc_number == str(doc_id).strip()).first()
    if not record:
        raise HTTPException(status_code=404, detail="Document not found.")
    return record


def _sales_lead_scope_query(db: Session, current_user: User, bd_only: bool = False):
    """Apply the same Sales lead visibility rules used by GET /leads."""
    norm_role = normalize_role(current_user.role)
    if norm_role in [ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Support team cannot search or link Sales leads.",
        )
    if is_finance_team(current_user, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Finance team cannot link Sales quotations to leads.",
        )
    if not user_has_permission(current_user, "leads", "view", db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: You do not have permission to view leads.",
        )

    query = apply_lead_department_scope(
        db.query(Lead), current_user, db, bd_only=bd_only
    )
    scope = get_user_view_scope(current_user, "leads", db)
    if scope == "none":
        return query.filter(Lead.id == -1)
    if scope == "own":
        employee = db.query(Employee).filter(Employee.user_id == current_user.id).first()
        if not employee:
            return query.filter(Lead.id == -1)
        return query.filter(Lead.assigned_to == employee.id)
    if scope == "team":
        team_ids = get_team_employee_ids_from_user(current_user, db)
        if norm_role == ROLE_SALES_LEAD:
            employee = db.query(Employee).filter(Employee.user_id == current_user.id).first()
            if employee and employee.id not in team_ids:
                team_ids.append(employee.id)
            # A Sales Lead never sees unassigned Sales leads.
            return query.filter(Lead.assigned_to.in_(team_ids))
        return query.filter(or_(Lead.assigned_to.in_(team_ids), Lead.assigned_to == None))
    return query


def _document_is_bd(document, db: Session) -> bool:
    if not getattr(document, "lead_id", None):
        return False
    lead = db.query(Lead).filter(Lead.id == document.lead_id).first()
    return lead_belongs_to_bd(lead)


def _reject_bd_quotation_access(current_user: User, db: Session) -> None:
    """Business Development is a separate department with no quotation access.

    BD employees never reach the quotation workflow, not even through a direct
    URL or API call. This is enforced here in the backend; hiding the menu in
    the UI is only a convenience.
    """
    if user_is_bd(current_user, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Access denied: the Quotation module is not available to the "
                "Business Development department. Use Document Sign instead."
            ),
        )


def _serialize_document_payments(db: Session, r: Quotation, limit: int = 100) -> List[Dict[str, Any]]:
    """Payment history for the Proforma/Invoice detail modal."""
    if r.doc_type not in ("proforma", "invoice"):
        return []

    rows = (
        db.query(Payment)
        .filter(or_(Payment.invoice_id == r.id, Payment.proforma_id == r.id))
        .order_by(desc(Payment.payment_date), desc(Payment.id))
        .limit(limit)
        .all()
    )
    return [
        {
            "id": payment.id,
            "paymentNumber": payment.payment_number,
            "amount": float(payment.amount or 0.0),
            "currency": payment.currency,
            "method": payment.payment_method,
            "type": payment.payment_type,
            "status": payment.status,
            "transactionId": payment.transaction_reference,
            "bankName": payment.bank_name,
            "paymentDate": (
                payment.payment_date.isoformat() if payment.payment_date else None
            ),
            "notes": payment.notes,
        }
        for payment in rows
    ]


def _serialize_document_detail(r: Quotation, db: Session) -> Dict[str, Any]:
    issue_formatted = r.issue_date.strftime("%d/%m/%Y") if r.issue_date else "—"
    due_formatted = r.due_date.strftime("%d/%m/%Y") if r.due_date else "—"
    total_val = float(r.grand_total or 0.0)
    paid_val = float(r.amount_paid or 0.0)
    balance_val = max(0.0, total_val - paid_val)
    linked_lead = None
    if r.lead_id:
        linked_lead = db.query(Lead).filter(Lead.id == r.lead_id).first()

    return {
        "id": f"local_{r.id}",
        "rawId": r.id,
        "number": r.doc_number,
        "docType": r.doc_type,
        "status": invoice_document_status(r),
        "paymentStatus": r.payment_status,
        "issueDate": int(r.issue_date.timestamp() * 1000) if r.issue_date else None,
        "issueDateFormatted": issue_formatted,
        "dueDateFormatted": due_formatted,
        "grandTotal": total_val,
        "taxTotal": float(r.tax_total or 0.0),
        "subtotal": float(r.subtotal or 0.0),
        "financials": {
            "grandTotal": total_val,
            "subtotal": float(r.subtotal or 0.0),
            "taxAmount": float(r.tax_total or 0.0),
            "totalPaid": paid_val,
            "balance": balance_val,
        },
        "payments": _serialize_document_payments(db, r),
        "customer": {
            "name": r.customer_name,
            "companyName": r.company_name,
            "phone": r.phone,
            "email": r.email,
            "address": {
                "line1": r.address or "",
                "state": r.state or "Tamil Nadu",
                "stateCode": r.state_code or "33",
            },
            "gstin": r.gstin or "",
        },
        "lineItems": r.line_items or [],
        "selectedBundle": r.selected_bundle,
        "productCategory": getattr(r, "product_category", "wahrms") or "wahrms",
        **_serialize_issuer_fields(r),
        "sourceQuotationId": r.source_quotation_id,
        "sourceQuotationNumber": r.source_quotation_number,
        **_serialize_upsell_fields(r, db),
        "termsAndConditions": (
            "" if r.doc_type == "proforma" else (r.terms_and_conditions or "")
        ),
        "notes": r.notes or "",
        "preparedBy": r.prepared_by or "",
        "pdfUrl": r.pdf_url,
        "leadId": r.lead_id,
        "lead": serialize_lead_brief(linked_lead),
        "isLinkedToLead": bool(r.lead_id),
        "customerId": r.customer_id,
        "destinationSyncStatus": getattr(r, "destination_sync_status", "PENDING") or "PENDING",
        "externalClientId": getattr(r, "external_client_id", None),
        "externalProformaId": getattr(r, "external_proforma_id", None),
        "destinationSyncedAt": r.destination_synced_at.strftime("%d/%m/%Y %H:%M") if getattr(r, "destination_synced_at", None) else None,
        "destinationSyncError": getattr(r, "destination_sync_error", None),
        "destinationSyncAttempts": getattr(r, "destination_sync_attempts", 0) or 0,
        "source": "Local CRM",
    }


@router.post("/test")
def test_waquote_connection(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN", "MANAGER"]))
):
    """
    Test native CRM Quotations Engine.
    """
    count = db.query(Quotation).count()
    return {
        "success": True,
        "message": f"Connected to native CRM Quotes engine. {count} billing documents in database.",
        "error_details": None
    }

@router.get("/bundles")

def get_wahrms_bundles(
    category: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Fetches the manageable WAHRMS & Biometric product bundle master.
    Optional category filter: 'WAHRMS', 'BIOMETRIC', or 'all'.
    Seeds default configuration if not present.
    """
    try:
        category_filter = (category or "").strip()
        is_all = not category_filter or category_filter.lower() == "all"
        include_wahrms = is_all or category_filter.upper() == "WAHRMS"

        include_biometric = is_all or category_filter.upper() == "BIOMETRIC"
        existing_codes = {
            row.bundle_code
            for row in db.query(WAHRMSBundle.bundle_code).all()
        }

        if include_wahrms:
            # Seed any newly introduced package without disturbing existing rows.
            for code in WAHRMS_PACKAGE_CODES:
                if code in existing_codes:
                    continue
                default_bundle = get_default_bundle(code)
                if default_bundle:
                    db.add(WAHRMSBundle(**default_bundle))
            db.commit()

            # Legacy bundle rows predate plan metadata. Enrich them in place so
            # the package cards can offer Pro/Business/Custom without a
            # database migration.
            changed = False
            legacy_rows = (
                db.query(WAHRMSBundle)
                .filter(WAHRMSBundle.bundle_code.in_(WAHRMS_PACKAGE_CODES))
                .all()
            )
            for row in legacy_rows:
                reconciled_items = reconcile_wahrms_bundle_items(
                    row.bundle_code, row.items or []
                )
                enriched_items = enrich_bundle_items_with_plans(
                    row.bundle_code, reconciled_items
                )
                if enriched_items != (row.items or []):
                    row.items = enriched_items
                    changed = True
            if changed:
                db.commit()

        if include_biometric:
            # Seed the full 2026 biometric device price list. Existing rows
            # (including admin-edited bundles) are never overwritten.
            for bundle in DEFAULT_BIOMETRIC_BUNDLES:
                if bundle["bundle_code"] in existing_codes:
                    continue
                db.add(WAHRMSBundle(**bundle))
            db.commit()

        q = db.query(WAHRMSBundle).filter(WAHRMSBundle.is_active == 1)
        if not is_all:
            q = q.filter(WAHRMSBundle.category.ilike(category_filter))
        bundles = q.order_by(WAHRMSBundle.sort_order).all()

        formatted = []
        for b in bundles:
            raw_items = b.items or []
            if b.bundle_code in WAHRMS_PACKAGE_CODES:
                raw_items = reconcile_wahrms_bundle_items(b.bundle_code, raw_items)
            items = enrich_bundle_items_with_plans(b.bundle_code, raw_items)
            formatted.append({
                "id": b.id,
                "bundleCode": b.bundle_code,
                "category": getattr(b, "category", "WAHRMS") or "WAHRMS",
                "name": b.name,
                "tagline": b.tagline,
                "description": b.description,
                "badge": b.badge,
                "features": b.features or [],
                "items": items,
                "plans": get_bundle_plans(b.bundle_code, items),
                "isActive": bool(b.is_active),
                "sortOrder": b.sort_order
            })
        return {
            "ok": True,
            "bundles": formatted
        }
    except Exception as e:
        logger.error(f"Error fetching product bundles: {e}")
        all_fallbacks = [
            get_default_bundle(code) for code in WAHRMS_PACKAGE_CODES
        ]
        all_fallbacks = [b for b in all_fallbacks if b]
        if category and category.strip().upper() == "BIOMETRIC":
            active_fallback = DEFAULT_BIOMETRIC_BUNDLES
        elif category and category.strip().upper() == "WAHRMS":
            active_fallback = all_fallbacks
        else:
            active_fallback = all_fallbacks + DEFAULT_BIOMETRIC_BUNDLES

        fallback_bundles = []
        for idx, b in enumerate(active_fallback):
            raw_items = b["items"]
            if b["bundle_code"] in WAHRMS_PACKAGE_CODES:
                raw_items = reconcile_wahrms_bundle_items(b["bundle_code"], raw_items)
            items = enrich_bundle_items_with_plans(b["bundle_code"], raw_items)
            fallback_bundles.append({
                "id": idx + 1,
                "bundleCode": b["bundle_code"],
                "category": b.get("category", "WAHRMS"),
                "name": b["name"],
                "tagline": b["tagline"],
                "description": b["description"],
                "badge": b["badge"],
                "features": b["features"],
                "items": items,
                "plans": get_bundle_plans(b["bundle_code"], items),
                "isActive": True,
                "sortOrder": b["sort_order"]
            })
        return {
            "ok": True,
            "fallback": True,
            "bundles": fallback_bundles
        }


@router.post("/bundles")
def create_or_update_wahrms_bundle(
    bundle_data: Dict[str, Any],
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN", "MANAGER"]))
):
    """
    Manageable bundle master: Create or update a bundle configuration.
    """
    code = bundle_data.get("bundleCode") or bundle_data.get("bundle_code")
    if not code:
        raise HTTPException(status_code=400, detail="bundleCode is required.")
    
    b = db.query(WAHRMSBundle).filter(WAHRMSBundle.bundle_code == code).first()
    if not b:
        b = WAHRMSBundle(bundle_code=code)
        db.add(b)
    
    if "name" in bundle_data: b.name = bundle_data["name"]
    if "tagline" in bundle_data: b.tagline = bundle_data["tagline"]
    if "description" in bundle_data: b.description = bundle_data.get("description")
    if "badge" in bundle_data: b.badge = bundle_data.get("badge")
    if "features" in bundle_data: b.features = bundle_data.get("features", [])
    if "items" in bundle_data:
        items = bundle_data.get("items", [])
        if code in WAHRMS_PACKAGE_CODES:
            items = reconcile_wahrms_bundle_items(code, items)
        b.items = items
    if "sortOrder" in bundle_data: b.sort_order = int(bundle_data["sortOrder"])
    if "isActive" in bundle_data: b.is_active = 1 if bundle_data["isActive"] else 0
    b.updated_at = datetime.utcnow()

    db.commit()
    db.refresh(b)
    return {
        "ok": True,
        "message": f"Bundle '{b.name}' saved successfully.",
        "bundle": {
            "id": b.id,
            "bundleCode": b.bundle_code,
            "name": b.name,
            "tagline": b.tagline,
            "items": b.items
        }
    }

@router.get("/summary")
def get_waquote_summary(
    company_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Fetches real-time financial metrics and billing summaries directly from local database,
    strictly scoped to the authenticated user's role, department, and team authorization.
    Avoids double-counting when a quotation becomes a proforma or tax invoice.
    """
    _reject_bd_quotation_access(current_user, db)

    norm_role = normalize_role(current_user.role)
    if norm_role in [ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE]:
        if not user_has_permission(current_user, "quotations", "view", db) and not user_has_permission(current_user, "invoices", "view", db):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access forbidden: Support team cannot access Sales billing documents."
            )

    authorized_query = apply_billing_scope_filter(db.query(Quotation), current_user, db)
    # The summary only aggregates scalar columns. Avoid fetching JSON line
    # items, terms and other large text fields just to sum amounts.
    local_docs = authorized_query.options(
        load_only(
            Quotation.id,
            Quotation.doc_type,
            Quotation.status,
            Quotation.payment_status,
            Quotation.doc_number,
            Quotation.source_quotation_id,
            Quotation.source_quotation_number,
            Quotation.lead_id,
            Quotation.product_category,
            Quotation.customer_name,
            Quotation.company_name,
            Quotation.phone,
            Quotation.grand_total,
            Quotation.amount_paid,
            Quotation.is_upsell,
        )
    ).all()

    # Partition documents by type (excluding cancelled records)
    all_active_invoices = [d for d in local_docs if d.doc_type == "invoice" and d.status != "cancelled"]
    all_active_proformas = [d for d in local_docs if d.doc_type == "proforma" and d.status != "cancelled"]
    all_active_quotes = [d for d in local_docs if d.doc_type == "quotation" and d.status != "cancelled"]

    # Prevent double-counting when a deal has both a proforma/PO and a final
    # Tax Invoice. The invoice is authoritative for billed and paid amounts, so
    # its source proforma must not be added again.
    proforma_by_id = {pf.id: pf for pf in all_active_proformas}
    proforma_by_number = {
        pf.doc_number: pf for pf in all_active_proformas if pf.doc_number
    }
    superseded_proforma_ids = set()

    def _mark_proforma_superseded(source_id=None, source_number=None):
        if source_id and source_id in proforma_by_id:
            superseded_proforma_ids.add(source_id)
        if source_number and source_number in proforma_by_number:
            superseded_proforma_ids.add(proforma_by_number[source_number].id)

    # 1. Explicit source link stored on the invoice.
    for inv in all_active_invoices:
        _mark_proforma_superseded(
            inv.source_quotation_id, inv.source_quotation_number
        )

    # 2. Finance handoffs record which proforma/PO was paid and which invoice
    #    was issued for it. Older invoices may not have source_quotation_* set.
    active_invoice_numbers = {
        inv.doc_number for inv in all_active_invoices if inv.doc_number
    }
    if active_invoice_numbers:
        handoff_rows = db.query(FinanceHandoff).options(
            load_only(
                FinanceHandoff.invoice_number,
                FinanceHandoff.proforma_id,
                FinanceHandoff.proforma_number,
                FinanceHandoff.quotation_id,
                FinanceHandoff.quotation_number,
            )
        ).all()
        for handoff in handoff_rows:
            handoff_invoice = (handoff.invoice_number or "").strip()
            if handoff_invoice not in active_invoice_numbers:
                continue
            _mark_proforma_superseded(handoff.proforma_id, handoff.proforma_number)
            _mark_proforma_superseded(handoff.quotation_id, handoff.quotation_number)

    # 3. Legacy fallback for records without any stored link: one deal (lead)
    #    per product category is billed once. A proforma is superseded when an
    #    invoice exists for the same lead and category.
    invoice_categories_by_lead = {}
    for inv in all_active_invoices:
        if not inv.lead_id or getattr(inv, "is_upsell", False):
            continue
        categories = invoice_categories_by_lead.setdefault(inv.lead_id, set())
        categories.add((inv.product_category or "").strip().lower())

    for pf in all_active_proformas:
        if getattr(pf, "is_upsell", False):
            continue
        categories = invoice_categories_by_lead.get(pf.lead_id)
        if categories is None:
            continue
        category = (pf.product_category or "").strip().lower()
        if not category or "" in categories or category in categories:
            superseded_proforma_ids.add(pf.id)

    # 4. Last-resort legacy match for invoices created manually without a
    #    lead/customer link: same party, phone, amount and product category.
    def _party_names(doc):
        names = set()
        for value in (doc.company_name, doc.customer_name):
            normalized = " ".join(str(value or "").lower().split())
            if normalized:
                names.add(normalized)
        return names

    def _party_phone(doc):
        digits = re.sub(r"\D", "", str(doc.phone or ""))
        return digits[-10:] if len(digits) >= 10 else digits

    invoice_categories_by_identity = {}
    for inv in all_active_invoices:
        if getattr(inv, "is_upsell", False):
            continue
        amount = round(float(inv.grand_total or 0.0), 2)
        if amount <= 0:
            continue
        phone = _party_phone(inv)
        category = (inv.product_category or "").strip().lower()
        for name in _party_names(inv):
            dependent = invoice_categories_by_identity.setdefault(
                (name, phone, amount), set()
            )
            dependent.add(category)

    for pf in all_active_proformas:
        if pf.id in superseded_proforma_ids or getattr(pf, "is_upsell", False):
            continue
        amount = round(float(pf.grand_total or 0.0), 2)
        if amount <= 0:
            continue
        phone = _party_phone(pf)
        category = (pf.product_category or "").strip().lower()
        for name in _party_names(pf):
            categories = invoice_categories_by_identity.get((name, phone, amount))
            if categories is None:
                continue
            if not category or "" in categories or category in categories:
                superseded_proforma_ids.add(pf.id)
                break

    # Billing pool consists of authoritative issued Tax Invoices and independent/pending Proformas
    billing_pool = list(all_active_invoices) + [pf for pf in all_active_proformas if pf.id not in superseded_proforma_ids]

    local_total_billed = sum(float(d.grand_total or 0.0) for d in billing_pool)
    local_paid = sum(float(d.amount_paid or (d.grand_total if d.payment_status == 'paid' else 0.0)) for d in billing_pool)
    local_unpaid = sum(max(0.0, float(d.grand_total or 0.0) - float(d.amount_paid or (d.grand_total if d.payment_status == 'paid' else 0.0))) for d in billing_pool)
    collection_rate = round((local_paid / local_total_billed * 100), 1) if local_total_billed > 0 else 0.0

    # Quotations summary (proposals/estimates - not counted as billed or collected payments)
    quotes_count = len(all_active_quotes)
    quotes_val = sum(float(d.grand_total or 0.0) for d in all_active_quotes)

    # Proformas summary
    proformas_count = len(all_active_proformas)
    proformas_val = sum(float(d.grand_total or 0.0) for d in all_active_proformas)
    proformas_unpaid_val = sum(max(0.0, float(d.grand_total or 0.0) - float(d.amount_paid or (d.grand_total if d.payment_status == 'paid' else 0.0))) for d in all_active_proformas)
    proformas_unpaid_count = sum(1 for d in all_active_proformas if float(d.grand_total or 0.0) > float(d.amount_paid or (d.grand_total if d.payment_status == 'paid' else 0.0)))

    # Invoices summary
    invoices_count = len(all_active_invoices)
    invoices_val = sum(float(d.grand_total or 0.0) for d in all_active_invoices)
    invoices_unpaid_val = sum(max(0.0, float(d.grand_total or 0.0) - float(d.amount_paid or (d.grand_total if d.payment_status == 'paid' else 0.0))) for d in all_active_invoices)
    invoices_unpaid_count = sum(1 for d in all_active_invoices if float(d.grand_total or 0.0) > float(d.amount_paid or (d.grand_total if d.payment_status == 'paid' else 0.0)))

    return {
        "ok": True,
        "metrics": {
            "financials": {
                "totalBilled": local_total_billed,
                "totalPaid": local_paid,
                "totalUnpaid": local_unpaid,
                "totalOutstanding": local_unpaid,
                "collectionRatePercent": collection_rate
            },
            "quotations": {
                "total": quotes_count,
                "totalCount": quotes_count,
                "totalAmount": quotes_val
            },
            "proformas": {
                "total": proformas_count,
                "totalCount": proformas_count,
                "totalAmount": proformas_val,
                "unpaid": {
                    "count": proformas_unpaid_count,
                    "amount": proformas_unpaid_val
                }
            },
            "invoices": {
                "total": invoices_count,
                "totalCount": invoices_count,
                "totalAmount": invoices_val,
                "unpaid": {
                    "count": invoices_unpaid_count,
                    "amount": invoices_unpaid_val
                }
            }
        }
    }

@router.get("/documents")
def list_waquote_documents(
    doc_type: Optional[str] = Query(None),
    docType: Optional[str] = Query(None),
    product_category: Optional[str] = Query(None),
    productCategory: Optional[str] = Query(None),
    customer_id: Optional[int] = Query(None),
    customerId: Optional[int] = Query(None),
    lead_id: Optional[int] = Query(None),
    leadId: Optional[int] = Query(None),
    payment_status: Optional[str] = Query(None),
    paymentStatus: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None, alias="status"),
    search: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    page: int = Query(1, ge=1),
    compact: bool = Query(False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Search and list quotations, proformas, invoices, and POs directly from local CRM database,
    strictly filtered by authenticated role and department scope.
    """
    _reject_bd_quotation_access(current_user, db)

    norm_role = normalize_role(current_user.role)
    if norm_role in [ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE]:
        if not user_has_permission(current_user, "quotations", "view", db) and not user_has_permission(current_user, "invoices", "view", db):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access forbidden: Support team cannot access Sales billing documents."
            )

    q = apply_billing_scope_filter(db.query(Quotation), current_user, db)

    def _clean_str(val):
        return val.strip().lower() if isinstance(val, str) else None

    # Resolve camelCase and snake_case query params uniformly
    doc_type_val = _clean_str(docType) or _clean_str(doc_type) or "all"
    cat_val = _clean_str(productCategory) or _clean_str(product_category) or "all"
    pay_val = _clean_str(paymentStatus) or _clean_str(payment_status) or "all"
    search_val = search.strip() if isinstance(search, str) else ""
    cust_id_val = customerId if isinstance(customerId, int) else (customer_id if isinstance(customer_id, int) else None)
    lead_id_val = leadId if isinstance(leadId, int) else (lead_id if isinstance(lead_id, int) else None)
    stat_val = _clean_str(status_filter) or "all"

    if doc_type_val and doc_type_val != "all":
        if doc_type_val in ["po", "purchase_order"]:
            q = q.filter(Quotation.doc_type.in_(["po", "purchase_order"]))
        else:
            q = q.filter(Quotation.doc_type == doc_type_val)

    if cat_val and cat_val != "all":
        if cat_val == "wahrms":
            q = q.filter(or_(Quotation.product_category == "wahrms", Quotation.product_category == None, Quotation.product_category == ""))
        else:
            q = q.filter(Quotation.product_category == cat_val)

    if cust_id_val:
        q = q.filter(Quotation.customer_id == cust_id_val)
    if lead_id_val:
        q = q.filter(Quotation.lead_id == lead_id_val)

    if pay_val and pay_val != "all":
        if pay_val == "unpaid":
            q = q.filter(or_(Quotation.payment_status == None, Quotation.payment_status == "", Quotation.payment_status == "unpaid"))
        else:
            q = q.filter(Quotation.payment_status == pay_val)

    if stat_val and stat_val != "all":
        q = q.filter(Quotation.status == stat_val)

    if search_val:
        term = f"%{search_val}%"
        q = q.filter(
            or_(
                Quotation.doc_number.ilike(term),
                Quotation.customer_name.ilike(term),
                Quotation.company_name.ilike(term),
                Quotation.phone.ilike(term),
                Quotation.email.ilike(term),
                Quotation.source_quotation_number.ilike(term)
            )
        )
    
    page_val = page if isinstance(page, int) else 1
    limit_val = limit if isinstance(limit, int) else 50
    total_count = q.count()
    record_query = q
    if compact:
        # List rows only need the columns the table renders. Line items,
        # terms, notes and address fields stay in the database until the user
        # opens a specific document.
        record_query = q.options(
            load_only(
                Quotation.id,
                Quotation.doc_number,
                Quotation.doc_type,
                Quotation.status,
                Quotation.payment_status,
                Quotation.issue_date,
                Quotation.due_date,
                Quotation.grand_total,
                Quotation.tax_total,
                Quotation.subtotal,
                Quotation.amount_paid,
                Quotation.customer_name,
                Quotation.company_name,
                Quotation.phone,
                Quotation.email,
                Quotation.selected_bundle,
                Quotation.product_category,
                Quotation.company_id,
                Quotation.logo_ref,
                Quotation.issuer_gstin,
                Quotation.issuer_pan,
                Quotation.document_prefix,
                Quotation.source_quotation_id,
                Quotation.source_quotation_number,
                Quotation.pdf_url,
                Quotation.lead_id,
                Quotation.customer_id,
                Quotation.destination_sync_status,
                Quotation.external_client_id,
                Quotation.external_proforma_id,
                Quotation.destination_synced_at,
                Quotation.destination_sync_error,
                Quotation.destination_sync_attempts,
                Quotation.is_upsell,
                Quotation.parent_quotation_id,
                Quotation.upsell_original_licences,
                Quotation.upsell_added_licences,
                Quotation.created_at,
            )
        )
    local_records = record_query.order_by(desc(Quotation.created_at)).offset((page_val - 1) * limit_val).limit(limit_val).all()
    linked_lead_ids = {r.lead_id for r in local_records if r.lead_id}
    linked_leads = {}
    if linked_lead_ids:
        linked_leads = {
            lead.id: lead
            for lead in db.query(Lead).filter(Lead.id.in_(linked_lead_ids)).all()
        }
    linked_parent_ids = {
        r.parent_quotation_id for r in local_records if getattr(r, "parent_quotation_id", None)
    }
    linked_parent_numbers = {}
    if linked_parent_ids:
        linked_parent_numbers = {
            row.id: row.doc_number
            for row in db.query(Quotation.id, Quotation.doc_number)
            .filter(Quotation.id.in_(linked_parent_ids))
            .all()
        }
    local_formatted = []
    for r in local_records:
        issue_formatted = r.issue_date.strftime("%d/%m/%Y") if r.issue_date else "—"
        due_formatted = r.due_date.strftime("%d/%m/%Y") if r.due_date else "—"
        total_val = float(r.grand_total or 0.0)
        paid_val = float(r.amount_paid or 0.0)
        balance_val = max(0.0, total_val - paid_val)
        customer_payload = {
            "name": r.customer_name,
            "companyName": r.company_name,
            "phone": r.phone,
            "email": r.email,
        }
        document_payload = {
            "id": f"local_{r.id}",
            "rawId": r.id,
            "number": r.doc_number,
            "docType": r.doc_type,
            "status": invoice_document_status(r),
            "paymentStatus": r.payment_status,
            "issueDate": int(r.issue_date.timestamp() * 1000) if r.issue_date else None,
            "issueDateFormatted": issue_formatted,
            "dueDateFormatted": due_formatted,
            "grandTotal": total_val,
            "taxTotal": float(r.tax_total or 0.0),
            "subtotal": float(r.subtotal or 0.0),
            "financials": {
                "grandTotal": total_val,
                "subtotal": float(r.subtotal or 0.0),
                "taxAmount": float(r.tax_total or 0.0),
                "totalPaid": paid_val,
                "balance": balance_val
            },
            "selectedBundle": r.selected_bundle,
            "productCategory": getattr(r, "product_category", "wahrms") or "wahrms",
            **_serialize_issuer_fields(r),
            "sourceQuotationId": r.source_quotation_id,
            "sourceQuotationNumber": r.source_quotation_number,
            **_serialize_upsell_fields(r, parent_numbers=linked_parent_numbers),
            "pdfUrl": r.pdf_url,
            "leadId": r.lead_id,
            "lead": serialize_lead_brief(linked_leads.get(r.lead_id)),
            "isLinkedToLead": bool(r.lead_id),
            "customerId": r.customer_id,
            "destinationSyncStatus": getattr(r, "destination_sync_status", "PENDING") or "PENDING",
            "externalClientId": getattr(r, "external_client_id", None),
            "externalProformaId": getattr(r, "external_proforma_id", None),
            "destinationSyncedAt": r.destination_synced_at.strftime("%d/%m/%Y %H:%M") if getattr(r, "destination_synced_at", None) else None,
            "destinationSyncError": getattr(r, "destination_sync_error", None),
            "destinationSyncAttempts": getattr(r, "destination_sync_attempts", 0) or 0,
            "source": "Local CRM"
        }
        if compact:
            document_payload["compact"] = True
        else:
            customer_payload["address"] = {
                "line1": r.address or "",
                "state": r.state or "Tamil Nadu",
                "stateCode": r.state_code or "33"
            }
            customer_payload["gstin"] = r.gstin or ""
            document_payload.update({
                "lineItems": r.line_items or [],
                "termsAndConditions": (
                    "" if r.doc_type == "proforma" else (r.terms_and_conditions or "")
                ),
                "notes": r.notes or "",
                "preparedBy": r.prepared_by or "",
            })
        document_payload["customer"] = customer_payload
        local_formatted.append(document_payload)

    return {
        "ok": True,
        "documents": local_formatted,
        "pagination": {
            "total": total_count,
            "limit": limit,
            "page": page
        }
    }

@router.get("/lead-context/{lead_id}")
def get_lead_context_for_quotation(
    lead_id: int,
    category: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Fetches authoritative CRM client details and existing quotation history for a lead.
    Used for automatically populating the quotation creation modal and category-scoped duplicate prevention.
    """
    _reject_bd_quotation_access(current_user, db)

    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail=f"Lead #{lead_id} not found.")
    ensure_lead_department_access(lead, current_user, db)

    lead_is_bd = lead_belongs_to_bd(lead)
    bd_lead_ids = bd_lead_id_subquery(db)

    norm_role = normalize_role(current_user.role)
    if norm_role in [ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Support team cannot access Sales quotations."
        )

    emp = db.query(Employee).filter(Employee.user_id == current_user.id).first()
    if norm_role == ROLE_SALES_EXECUTIVE:
        if emp and lead.assigned_to != emp.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: You can only create or view quotations for leads assigned to you."
            )
    elif norm_role in (ROLE_SALES_MANAGER, ROLE_SALES_LEAD):
        team_emp_ids = get_team_employee_ids_from_user(current_user, db)
        if norm_role == ROLE_SALES_LEAD:
            if emp and emp.id not in team_emp_ids:
                team_emp_ids.append(emp.id)
            if not lead.assigned_to or lead.assigned_to not in team_emp_ids:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Access denied: You can only create or view quotations for your sales team."
                )
        elif lead.assigned_to and lead.assigned_to not in team_emp_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: You can only create or view quotations for your sales team."
            )

    # Check for linked customer. The lead's own department wins over a phone
    # match so a BD lead can never borrow a Sales customer's billing details
    # (and vice versa).
    customer = None
    if hasattr(lead, "customer") and lead.customer:
        customer = lead.customer
    else:
        customer = db.query(Customer).filter(Customer.converted_from_lead == lead.id).first()
        if not customer and lead.phone:
            phone_customer = db.query(Customer).filter(Customer.phone == lead.phone)
            if lead_is_bd:
                phone_customer = phone_customer.filter(
                    Customer.converted_from_lead.in_(bd_lead_ids)
                )
            else:
                phone_customer = phone_customer.filter(
                    or_(
                        Customer.converted_from_lead.is_(None),
                        ~Customer.converted_from_lead.in_(bd_lead_ids),
                    )
                )
            customer = phone_customer.first()

    # Look for previous quotations/invoices for tax and address details (e.g. GSTIN, state_code)
    if lead_is_bd:
        prev_quote = db.query(Quotation).filter(
            Quotation.lead_id == lead.id
        ).order_by(desc(Quotation.created_at)).first()
    else:
        prev_quote = db.query(Quotation).filter(
            or_(
                Quotation.lead_id == lead.id,
                and_(
                    Quotation.phone == lead.phone,
                    or_(
                        Quotation.lead_id.is_(None),
                        ~Quotation.lead_id.in_(bd_lead_ids),
                    ),
                ),
            )
        ).order_by(desc(Quotation.created_at)).first()

    contact_name = (lead.name or f"{lead.first_name or ''} {lead.last_name or ''}").strip()
    if not contact_name and customer:
        contact_name = customer.contact_name or ""

    company_name = lead.company or (customer.company_name if customer else "") or contact_name
    phone = lead.phone or (customer.phone if customer else "")
    email = lead.email or (customer.email if customer else "")

    address = lead.location or ""
    if not address and (lead.city or lead.state):
        address = ", ".join(filter(None, [lead.city, lead.state]))
    if not address and customer:
        address = customer.location or ""
    if not address and prev_quote:
        address = prev_quote.address or ""

    state = lead.state or (prev_quote.state if prev_quote else "Tamil Nadu")
    state_code = prev_quote.state_code if prev_quote else ("33" if (state or "").lower() == "tamil nadu" else "33")
    gstin = prev_quote.gstin if prev_quote else ""
    notes = lead.requirement_notes or ""

    # Fetch existing quotations for this lead
    existing_quotes = db.query(Quotation).filter(
        Quotation.lead_id == lead.id,
        Quotation.doc_type == "quotation"
    ).order_by(desc(Quotation.created_at)).all()

    formatted_quotes = []
    for q in existing_quotes:
        formatted_quotes.append({
            "id": f"local_{q.id}",
            "rawId": q.id,
            "number": q.doc_number,
            "docType": q.doc_type,
            "status": q.status,
            "paymentStatus": q.payment_status,
            "selectedBundle": q.selected_bundle,
            "productCategory": getattr(q, 'product_category', 'wahrms') or 'wahrms',
            "sourceQuotationId": q.source_quotation_id,
            "sourceQuotationNumber": q.source_quotation_number,
            "grandTotal": q.grand_total,
            "subtotal": q.subtotal,
            "taxTotal": q.tax_total,
            "issueDate": q.issue_date.strftime("%d/%m/%Y") if q.issue_date else "—",
            "createdAt": q.created_at.strftime("%d/%m/%Y %H:%M") if q.created_at else "—",
            "pdfUrl": q.pdf_url
        })

    target_category = category.lower().strip() if category and category.strip().lower() != "all" else None
    cat_quotes = [q for q in formatted_quotes if (q.get("productCategory") or "").lower() == target_category] if target_category else formatted_quotes

    client_details = {
        "leadId": lead.id,
        "customerId": customer.id if customer else None,
        "customerName": contact_name,
        "companyName": company_name,
        "phone": phone,
        "email": email,
        "address": address,
        "state": state,
        "stateCode": state_code,
        "gstin": gstin,
        "notes": notes,
        "status": lead.status
    }

    return {
        "ok": True,
        "client": client_details,
        "hasExistingQuote": len(cat_quotes) > 0,
        "existingQuotations": cat_quotes,
        "allQuotations": formatted_quotes,
        "latestQuotation": cat_quotes[0] if cat_quotes else None
    }

@router.post("/documents")
def create_document(
    payload: CreateDocumentRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Creates a new quotation, proforma, or invoice directly in MySQL,
    links it to the Lead / Customer, and creates a lead activity timeline event.
    Supports separate WAHRMS and Biometric document creation.
    """
    _reject_bd_quotation_access(current_user, db)

    doc_type_norm = (payload.doc_type or "quotation").lower().strip()
    cat_norm = (payload.product_category or "wahrms").lower().strip()
    doc_status = (payload.status or "issued").lower().strip()
    if doc_type_norm == "invoice":
        # Invoices are always issued documents; payment state belongs in payment_status.
        doc_status = normalize_invoice_document_status(doc_status)

    plan_error = validate_custom_plan_items(payload.line_items)
    if plan_error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=plan_error)

    current_emp = db.query(Employee).filter(Employee.user_id == current_user.id).first()
    creator_emp_id = current_emp.id if current_emp else None
    norm_role = normalize_role(current_user.role)

    # STRICT PERMISSION: Only Finance Team can create or issue Tax Invoices
    if doc_type_norm == "invoice":
        if not is_finance_team(current_user, db):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access Denied: Only the Finance Team can create or issue Tax Invoices. Sales and other teams may create Quotations and Proforma Invoices."
            )

    # Support roles cannot create Sales quotations/proformas unless explicitly authorized
    if norm_role in [ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE]:
        if not user_has_permission(current_user, "quotations", "create", db) and not user_has_permission(current_user, "invoices", "create", db):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access Denied: Support team members cannot create Sales quotations or billing documents."
            )

    # Lead authorization check: Reps can only create billing docs for authorized leads
    target_assigned_to = creator_emp_id
    lead = None
    if payload.lead_id:
        lead = db.query(Lead).filter(Lead.id == payload.lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail=f"Lead #{payload.lead_id} not found.")
        ensure_lead_department_access(lead, current_user, db)

        if norm_role == ROLE_SALES_EXECUTIVE:
            if current_emp and lead.assigned_to and lead.assigned_to != current_emp.id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Access Denied: You can only create billing documents for leads assigned to you."
                )
            target_assigned_to = current_emp.id if current_emp else None
        elif norm_role in (ROLE_SALES_MANAGER, ROLE_SALES_LEAD):
            team_emp_ids = get_team_employee_ids_from_user(current_user, db)
            if current_emp and current_emp.id not in team_emp_ids:
                team_emp_ids.append(current_emp.id)
            if norm_role == ROLE_SALES_LEAD:
                if not lead.assigned_to or lead.assigned_to not in team_emp_ids:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Access Denied: You can only create billing documents for leads in your sales team."
                    )
            elif lead.assigned_to and lead.assigned_to not in team_emp_ids:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Access Denied: You can only create billing documents for leads in your sales team."
                )
            target_assigned_to = lead.assigned_to or creator_emp_id
        else:
            target_assigned_to = lead.assigned_to or creator_emp_id

    customer = None
    if payload.customer_id:
        customer = db.query(Customer).filter(Customer.id == payload.customer_id).first()
        if customer:
            ensure_customer_department_access(customer, current_user, db)

    # Existing-customer Additional Purchase (upsell): must be a new Proforma
    # linked to the same customer and an existing base purchase document.
    upsell_mode = bool(payload.is_upsell)
    upsell_base = None
    upsell_original = None
    upsell_added = None
    if upsell_mode:
        if doc_type_norm != "proforma":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Additional purchases must be created as a Proforma Invoice.",
            )
        if not payload.customer_id or not customer:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="An existing customer is required for an additional purchase.",
            )
        requested_added = 0
        try:
            requested_added = int(payload.upsell_added_licences or 0)
        except (TypeError, ValueError):
            requested_added = 0
        line_added = extract_line_item_licences(payload.line_items)
        added_from_request = requested_added if requested_added > 0 else line_added
        if not added_from_request:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Additional employee licence count must be greater than zero.",
            )
        try:
            upsell_base = resolve_base_document(
                db,
                customer,
                parent_quotation_id=payload.parent_quotation_id,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
        if not upsell_base:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No previous purchase document was found for this customer.",
            )
        resolved_original = get_document_licence_count(
            db, upsell_base, customer_id=customer.id
        )
        upsell_original = resolved_original or int(
            payload.upsell_original_licences or 0
        )
        upsell_added = int(added_from_request)

        linked_lead = resolve_linked_lead(
            db,
            customer,
            requested_lead_id=payload.lead_id,
            base_document=upsell_base,
        )
        if linked_lead:
            lead = linked_lead
            payload.lead_id = linked_lead.id
            target_assigned_to = linked_lead.assigned_to or creator_emp_id
        else:
            lead = None
            payload.lead_id = None
        # An upsell never links to a quotation/proforma that could make the
        # legacy same-lead dedupe reuse or hide the separate purchase.
        payload.source_quotation_id = None
        payload.source_quotation_number = None

    # DUPLICATE QUOTATION PREVENTION (Per Product Category)
    if doc_type_norm == "quotation" and not payload.allow_duplicate:
        q_dup = db.query(Quotation).filter(
            Quotation.doc_type == "quotation",
            Quotation.product_category == cat_norm,
            Quotation.status != "cancelled"
        )
        if payload.lead_id:
            q_dup = q_dup.filter(Quotation.lead_id == payload.lead_id)
        elif payload.customer_id:
            q_dup = q_dup.filter(Quotation.customer_id == payload.customer_id)
        else:
            q_dup = None

        if q_dup:
            existing_dup = q_dup.order_by(desc(Quotation.created_at)).first()
            if existing_dup:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"An existing {cat_norm.upper()} quotation #{existing_dup.doc_number} (Rs. {existing_dup.grand_total:,.2f}) already exists for this client. Please open the existing quotation or set allow_duplicate=true."
                )

    # DUPLICATE PROFORMA PREVENTION (Per Source Quotation)
    if doc_type_norm == "proforma" and payload.source_quotation_id and not payload.allow_duplicate:
        existing_pf = db.query(Quotation).filter(
            Quotation.doc_type == "proforma",
            Quotation.source_quotation_id == payload.source_quotation_id,
            Quotation.status != "cancelled"
        ).first()
        if existing_pf:
            return {
                "ok": True,
                "already_exists": True,
                "message": f"Proforma Invoice #{existing_pf.doc_number} already exists for Quotation #{existing_pf.source_quotation_number or payload.source_quotation_id}.",
                "document": {
                    "id": f"local_{existing_pf.id}",
                    "rawId": existing_pf.id,
                    "number": existing_pf.doc_number,
                    "docType": existing_pf.doc_type,
                    "selectedBundle": existing_pf.selected_bundle,
                    "productCategory": existing_pf.product_category,
                    "sourceQuotationId": existing_pf.source_quotation_id,
                    "sourceQuotationNumber": existing_pf.source_quotation_number,
                    "status": existing_pf.status,
                    "grandTotal": existing_pf.grand_total,
                    "pdfUrl": existing_pf.pdf_url
                }
            }

    # Generate document number if not provided or DRAFT
    now = datetime.utcnow()
    yr = now.year % 100
    fy_str = f"{yr}{yr+1}"
    prefix_map = {
        "quotation": "CHN/QT",
        "proforma": "CHN/PI",
        "invoice": "CHN/INV",
        "po": "CHN/PO"
    }
    prefix = prefix_map.get(doc_type_norm, "CHN/DOC")

    doc_num = payload.doc_number
    if not doc_num or doc_num == "DRAFT":
        count = db.query(Quotation).filter(Quotation.doc_type == doc_type_norm).count() + 1
        doc_num = f"{prefix}/{fy_str}/{count:04d}"
        while db.query(Quotation).filter(Quotation.doc_number == doc_num).first():
            count += 1
            doc_num = f"{prefix}/{fy_str}/{count:04d}"
    else:
        # Ensure document number uniqueness
        existing_with_num = db.query(Quotation).filter(Quotation.doc_number == doc_num).first()
        if existing_with_num:
            if doc_type_norm == "invoice":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Tax Invoice number '{doc_num}' already exists in records. Invoice numbers must be strictly unique."
                )
            # For quotation/proforma auto numbering conflicts, increment sequence to next free slot
            count = db.query(Quotation).filter(Quotation.doc_type == doc_type_norm).count() + 1
            doc_num = f"{prefix}/{fy_str}/{count:04d}"
            while db.query(Quotation).filter(Quotation.doc_number == doc_num).first():
                count += 1
                doc_num = f"{prefix}/{fy_str}/{count:04d}"

    issuer_values = _resolved_issuer_values(payload, cat_norm, default_prefix=prefix)

    doc_customer_name = payload.customer_name
    doc_company_name = payload.company_name
    doc_phone = payload.phone
    doc_email = payload.email
    doc_address = payload.address
    doc_state = payload.state
    doc_state_code = payload.state_code
    doc_gstin = payload.gstin
    if upsell_mode and customer:
        base_doc = upsell_base
        doc_customer_name = payload.customer_name or customer.contact_name
        doc_company_name = payload.company_name or customer.company_name or ""
        doc_phone = payload.phone or customer.phone or ""
        doc_email = payload.email or customer.email or ""
        doc_address = (
            payload.address
            or (base_doc.address if base_doc and base_doc.address else "")
            or customer.location
            or ""
        )
        doc_state = (
            payload.state
            or (base_doc.state if base_doc and base_doc.state else None)
            or "Tamil Nadu"
        )
        doc_state_code = (
            payload.state_code
            or (base_doc.state_code if base_doc and base_doc.state_code else None)
            or "33"
        )
        doc_gstin = payload.gstin or (
            base_doc.gstin if base_doc and base_doc.gstin else ""
        )

    new_doc = Quotation(
        doc_type=doc_type_norm,
        selected_bundle=payload.selected_bundle,
        product_category=cat_norm,
        company_id=issuer_values["company_id"],
        logo_ref=issuer_values["logo_ref"],
        issuer_gstin=issuer_values["issuer_gstin"],
        issuer_pan=issuer_values["issuer_pan"],
        document_prefix=issuer_values["document_prefix"],
        source_quotation_id=payload.source_quotation_id,
        source_quotation_number=payload.source_quotation_number,
        is_upsell=upsell_mode,
        parent_quotation_id=upsell_base.id if upsell_mode and upsell_base else None,
        upsell_original_licences=upsell_original if upsell_mode else None,
        upsell_added_licences=upsell_added if upsell_mode else None,
        doc_number=doc_num,
        status=doc_status,
        payment_status=payload.payment_status,
        lead_id=payload.lead_id,
        customer_id=payload.customer_id,
        customer_name=doc_customer_name,
        company_name=doc_company_name,
        phone=doc_phone,
        email=doc_email,
        address=doc_address,
        state=doc_state,
        state_code=doc_state_code,
        gstin=doc_gstin,
        tax_mode=payload.tax_mode,
        subtotal=payload.subtotal,
        cgst=payload.cgst,
        sgst=payload.sgst,
        igst=payload.igst,
        tax_total=payload.tax_total,
        round_off=payload.round_off,
        grand_total=payload.grand_total,
        amount_paid=payload.amount_paid,
        line_items=payload.line_items,
        terms_and_conditions=(
            ""
            if doc_type_norm == "proforma"
            else (payload.terms_and_conditions or default_terms_for_category(cat_norm))
        ),
        created_by=creator_emp_id,
        created_by_user_id=current_user.id,
        assigned_to=target_assigned_to,
        notes=payload.notes,
        prepared_by=payload.prepared_by or (current_user.employee.name if (current_user and current_user.employee) else (current_user.username if current_user else "")),
        pdf_url=payload.pdf_url,
        issue_date=datetime.utcnow()
    )
    db.add(new_doc)
    db.commit()
    db.refresh(new_doc)

    # Only issued documents update the lead's official quotation reference and
    # sales timeline. Drafts must stay isolated until they are actually issued.
    # Upsell proformas must never overwrite the lead's original quotation
    # reference or move a WON customer back to PROPOSAL SENT.
    if new_doc.lead_id and doc_status == "issued":
        lead = db.query(Lead).filter(Lead.id == new_doc.lead_id).first()
        if lead:
            emp_id = current_user.employee.id if (current_user and current_user.employee) else None
            if upsell_mode:
                activity = LeadActivity(
                    lead_id=lead.id,
                    customer_id=new_doc.customer_id,
                    employee_id=emp_id,
                    performed_by=emp_id,
                    activity_type="PROPOSAL_CREATED",
                    related_entity_type="LEAD",
                    related_entity_id=lead.id,
                    description=(
                        f"Issued Additional Purchase Proforma #{new_doc.doc_number} "
                        f"({new_doc.product_category.upper()}) for "
                        f"{new_doc.upsell_added_licences or 0} additional employee licences"
                        + (
                            f" (base purchase #{upsell_base.doc_number})"
                            if upsell_base
                            else ""
                        )
                        + f", Total: Rs. {new_doc.grand_total:,.2f}"
                    ),
                )
                db.add(activity)
                db.commit()
            else:
                lead.quotetask_quotation_id = str(new_doc.id)
                lead.quotetask_quotation_number = new_doc.doc_number
                lead.quotetask_quotation_status = new_doc.status
                lead.quotetask_quotation_amount = new_doc.grand_total
                if lead.status not in ["PROPOSAL SENT", "NEGOTIATION", "WON", "CONVERTED", "CONVERTED_TO_SUPPORT", "CONVERTED TO SUPPORT"]:
                    lead.status = "PROPOSAL SENT"

                activity = LeadActivity(
                    lead_id=lead.id,
                    employee_id=emp_id,
                    performed_by=emp_id,
                    activity_type="PROPOSAL_CREATED",
                    description=f"Issued {new_doc.doc_type.capitalize()} #{new_doc.doc_number} ({new_doc.product_category.upper()}) for Rs. {new_doc.grand_total:,.2f}"
                )
                db.add(activity)
                db.commit()

    # Record AuditLog for document creation / invoice issuance
    if upsell_mode:
        audit_action = "UPSELL_PROFORMA_CREATED"
        audit_details = (
            f"Created Additional Purchase Proforma #{new_doc.doc_number} "
            f"({new_doc.product_category.upper()}) for customer #{new_doc.customer_id} "
            f"({new_doc.customer_name} / {new_doc.company_name or 'N/A'}), "
            f"Parent: #{upsell_base.doc_number if upsell_base else 'N/A'}, "
            f"Original licences: {upsell_original or 0}, Added licences: {upsell_added or 0}, "
            f"Total: Rs. {new_doc.grand_total:,.2f}, Status: {new_doc.status}"
        )
    else:
        audit_action = "INVOICE_ISSUED" if new_doc.doc_type == "invoice" else f"{new_doc.doc_type.upper()}_CREATED"
        audit_details = f"Created {new_doc.doc_type} #{new_doc.doc_number} ({new_doc.product_category.upper()}) for {new_doc.customer_name} ({new_doc.company_name or 'N/A'}), Total: Rs. {new_doc.grand_total:,.2f}, Status: {new_doc.status}"
    audit_entry = AuditLog(
        user_id=current_user.id if current_user else None,
        username=current_user.username if current_user else "SYSTEM",
        action=audit_action,
        entity_type="INVOICE" if new_doc.doc_type == "invoice" else "QUOTATION",
        entity_id=str(new_doc.id),
        details=audit_details,
    )
    db.add(audit_entry)
    db.commit()

    # Notify the Sales owner that the Proforma is ready for payment mode
    # selection. Notification failures must never block document creation.
    if new_doc.doc_type == "proforma":
        try:
            from services.proforma_payment_workflow_service import (
                ProformaPaymentWorkflowService,
            )
            ProformaPaymentWorkflowService.notify_proforma_created(
                db, new_doc, current_user
            )
        except Exception as notify_err:
            logger.warning(
                "Could not notify Sales about Proforma #%s: %s",
                new_doc.doc_number,
                notify_err,
            )

    # Automatically synchronize WAHRMS Proforma Invoice to Destination ERP / External Website
    sync_result = None
    if doc_type_norm == "proforma" and doc_status != "draft":
        try:
            from services.destination_sync_service import DestinationSyncService
            from services.product_validation_service import ProductValidationService
            is_eligible, reason, val = ProductValidationService.is_eligible_for_external_sync(new_doc, db)
            if not is_eligible:
                new_doc.destination_sync_status = "NOT_APPLICABLE"
                new_doc.destination_sync_error = None
                new_doc.destination_sync_response = {
                    "eligible": False,
                    "status": "NOT_APPLICABLE",
                    "reason": reason,
                    "category": val.resolved_category
                }
                db.commit()
                sync_result = {
                    "ok": True,
                    "status": "NOT_APPLICABLE",
                    "sync_status": "NOT_APPLICABLE",
                    "eligible": False,
                    "message": "Biometric document remains internal to CRM (external sync Not Applicable)."
                }
            else:
                new_doc.destination_sync_status = "PENDING"
                db.commit()
                sync_result = DestinationSyncService.sync_proforma_to_destination(db, new_doc.id)
                db.refresh(new_doc)
        except Exception as e:
            logger.error(f"Error executing destination ERP sync for Proforma #{new_doc.doc_number}: {e}")

    return {
        "ok": True,
        "message": f"{payload.doc_type.capitalize()} #{new_doc.doc_number} created successfully!",
        "destinationSync": sync_result,
        "document": {
            "id": f"local_{new_doc.id}",
            "rawId": new_doc.id,
            "number": new_doc.doc_number,
            "docType": new_doc.doc_type,
            "leadId": new_doc.lead_id,
            "customerId": new_doc.customer_id,
            "selectedBundle": new_doc.selected_bundle,
            "productCategory": new_doc.product_category,
            **_serialize_issuer_fields(new_doc),
            "sourceQuotationId": new_doc.source_quotation_id,
            "sourceQuotationNumber": new_doc.source_quotation_number,
            **_serialize_upsell_fields(new_doc, db),
            "status": invoice_document_status(new_doc),
            "grandTotal": new_doc.grand_total,
            "pdfUrl": new_doc.pdf_url,
            "destinationSyncStatus": getattr(new_doc, "destination_sync_status", "PENDING") or "PENDING",
            "externalClientId": getattr(new_doc, "external_client_id", None),
            "externalProformaId": getattr(new_doc, "external_proforma_id", None),
            "destinationSyncedAt": new_doc.destination_synced_at.strftime("%d/%m/%Y %H:%M") if getattr(new_doc, "destination_synced_at", None) else None,
            "destinationSyncError": getattr(new_doc, "destination_sync_error", None),
            "destinationSyncAttempts": getattr(new_doc, "destination_sync_attempts", 0) or 0
        }
    }


@router.get("/documents/{doc_id}")
def get_waquote_document(
    doc_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Fetches a single document's itemized lines, installments, and PDF links from local CRM database.
    """
    _reject_bd_quotation_access(current_user, db)

    r = _resolve_quotation_document(doc_id, db)

    if not is_user_authorized_for_billing_doc(current_user, r, db, "view"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You are not authorized to view this billing document."
        )

    return {"ok": True, "document": _serialize_document_detail(r, db)}

@router.get("/documents/{doc_id}/lead-matches")
def get_document_lead_matches(
    doc_id: str,
    search: Optional[str] = Query(None),
    limit: int = Query(20, ge=1, le=50),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Suggest CRM leads for an existing quotation.

    The response is advisory only. It never links a document; the caller must
    choose a lead and confirm through the link endpoint.
    """
    _reject_bd_quotation_access(current_user, db)

    document = _resolve_quotation_document(doc_id, db)
    if not is_user_authorized_for_billing_doc(current_user, document, db, "view"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You are not authorized to view this billing document.",
        )

    base_query = _sales_lead_scope_query(
        db, current_user, bd_only=_document_is_bd(document, db)
    )
    matches = find_matching_leads(
        db,
        document,
        base_query,
        search=search,
        limit=limit,
    )
    linked_lead = None
    if document.lead_id:
        linked_lead = db.query(Lead).filter(Lead.id == document.lead_id).first()
    for item in matches:
        item["isCurrentLead"] = bool(
            linked_lead and item.get("lead", {}).get("id") == linked_lead.id
        )

    suggested_lead_id = None
    if not document.lead_id and len(matches) == 1 and matches[0]["matchScore"] >= 80:
        suggested_lead_id = matches[0]["lead"]["id"]

    return {
        "ok": True,
        "document": {
            "id": f"local_{document.id}",
            "rawId": document.id,
            "number": document.doc_number,
            "docType": document.doc_type,
        },
        "linkedLead": serialize_lead_brief(linked_lead),
        "suggestions": matches,
        "matchCount": len(matches),
        "suggestedLeadId": suggested_lead_id,
        "requiresConfirmation": True,
    }


@router.post("/documents/{doc_id}/link-lead")
def link_document_to_lead(
    doc_id: str,
    payload: LinkLeadRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Link an existing billing document to a visible CRM lead.

    Idempotent for the same lead. A document already linked to a different lead
    is rejected until it is explicitly handled, preventing silent rewrites.
    """
    _reject_bd_quotation_access(current_user, db)

    document = _resolve_quotation_document(doc_id, db)
    if not is_user_authorized_for_billing_doc(current_user, document, db, "edit"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You are not authorized to link this billing document.",
        )
    if int(payload.lead_id or 0) <= 0:
        raise HTTPException(status_code=400, detail="A valid lead_id is required.")
    if document.lead_id and document.lead_id != payload.lead_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"This document is already linked to Lead #{document.lead_id}. "
                "Unlink it through the existing record before linking another lead."
            ),
        )

    lead = (
        _sales_lead_scope_query(
            db, current_user, bd_only=_document_is_bd(document, db)
        )
        .filter(Lead.id == payload.lead_id)
        .first()
    )
    if not lead:
        raise HTTPException(
            status_code=404,
            detail="Lead not found or you do not have access to it.",
        )

    employee = db.query(Employee).filter(Employee.user_id == current_user.id).first()
    try:
        result = link_quotation_to_lead(
            db,
            document,
            lead,
            actor_user=current_user,
            actor_employee=employee,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    updated_document = _serialize_document_detail(result["quotation"], db)
    message = (
        f"Quotation #{document.doc_number} is already linked to Lead #{lead.id}."
        if result["alreadyLinked"]
        else f"Quotation #{document.doc_number} linked to {lead.name} successfully."
    )
    return {
        "ok": True,
        "alreadyLinked": result["alreadyLinked"],
        "changedFields": result["changedFields"],
        "message": message,
        "lead": serialize_lead_brief(result["lead"]),
        "document": updated_document,
    }


@router.put("/documents/{doc_id}")
def update_waquote_document(
    doc_id: str,
    payload: CreateDocumentRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Updates an existing quotation, proforma, or invoice in MySQL.
    """
    _reject_bd_quotation_access(current_user, db)

    clean_id = doc_id.replace("local_", "").strip()
    r = None
    if clean_id.isdigit():
        r = db.query(Quotation).filter(Quotation.id == int(clean_id)).first()
    if not r:
        r = db.query(Quotation).filter(Quotation.doc_number == doc_id.strip()).first()
    if not r:
        raise HTTPException(status_code=404, detail="Document not found.")

    if not is_user_authorized_for_billing_doc(current_user, r, db, "edit"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You are not authorized to update this billing document."
        )

    target_type = (payload.doc_type or r.doc_type).lower().strip()
    previous_status = (r.status or "").lower().strip()
    new_status = (payload.status or r.status or "issued").lower().strip()
    if target_type == "invoice":
        # Payment values must never be written into the invoice lifecycle status.
        new_status = normalize_invoice_document_status(new_status)
    # STRICT PERMISSION: If modifying an invoice or attempting to change a doc to an invoice
    if r.doc_type == "invoice" or target_type == "invoice":
        if not is_finance_team(current_user, db):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access Denied: Only authorized Finance Team members can edit, issue, or finalize Tax Invoices."
            )

    is_upsell_edit = is_upsell_document(r)
    has_upsell_children = (
        db.query(Quotation.id)
        .filter(Quotation.parent_quotation_id == r.id)
        .first()
        is not None
    )
    if has_upsell_children:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "This original purchase document is linked to an Additional "
                "Purchase and cannot be modified. Edit the additional purchase "
                "Proforma instead."
            ),
        )
    if payload.is_upsell and not is_upsell_edit:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Additional purchase metadata can only be set when creating a new Proforma Invoice.",
        )
    if is_upsell_edit and target_type != r.doc_type:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="An Additional Purchase Proforma cannot be converted into another document type directly.",
        )

    plan_error = validate_custom_plan_items(payload.line_items)
    if plan_error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=plan_error)

    target_product_category = (
        payload.product_category.lower()
        if payload.product_category is not None
        else (r.product_category or "wahrms")
    )
    issuer_values = _resolved_issuer_values(
        payload, target_product_category, existing=r
    )

    r.doc_type = target_type
    r.company_id = issuer_values["company_id"]
    r.logo_ref = issuer_values["logo_ref"]
    r.issuer_gstin = issuer_values["issuer_gstin"]
    r.issuer_pan = issuer_values["issuer_pan"]
    r.document_prefix = issuer_values["document_prefix"]
    if payload.customer_name:
        r.customer_name = payload.customer_name
    r.company_name = payload.company_name
    r.phone = payload.phone
    r.email = payload.email
    r.address = payload.address
    r.state = payload.state
    r.state_code = payload.state_code
    r.gstin = payload.gstin
    r.tax_mode = payload.tax_mode
    r.subtotal = payload.subtotal
    r.cgst = payload.cgst
    r.sgst = payload.sgst
    r.igst = payload.igst
    r.tax_total = payload.tax_total
    r.round_off = payload.round_off
    r.grand_total = payload.grand_total
    r.line_items = payload.line_items
    if is_upsell_edit:
        # Additional-purchase metadata stays linked to the same customer and
        # parent purchase. Only the added employee count follows the edited
        # Proforma line items.
        updated_added = None
        try:
            requested_added = int(payload.upsell_added_licences or 0)
            if requested_added > 0:
                updated_added = requested_added
        except (TypeError, ValueError):
            updated_added = None
        if updated_added is None:
            updated_added = extract_line_item_licences(payload.line_items)
        if updated_added:
            r.upsell_added_licences = updated_added
    if payload.selected_bundle is not None:
        r.selected_bundle = payload.selected_bundle
    if payload.product_category is not None:
        r.product_category = target_product_category
    if not is_upsell_edit:
        if payload.source_quotation_id is not None:
            r.source_quotation_id = payload.source_quotation_id
        if payload.source_quotation_number is not None:
            r.source_quotation_number = payload.source_quotation_number
    if target_type == "proforma":
        # Proforma Invoices do not carry Terms & Conditions.
        r.terms_and_conditions = ""
    else:
        r.terms_and_conditions = payload.terms_and_conditions or default_terms_for_category(r.product_category)
    r.notes = payload.notes
    if payload.prepared_by is not None:
        r.prepared_by = payload.prepared_by
    if payload.payment_status:
        r.payment_status = payload.payment_status
    if payload.status:
        r.status = new_status

    db.commit()
    db.refresh(r)

    # Only issued documents update the lead's official quotation reference.
    # Saving or editing a draft must not overwrite an issued quotation record.
    # Upsell proformas never replace the lead's original quotation reference.
    if r.lead_id and new_status == "issued" and not is_upsell_edit:
        lead = db.query(Lead).filter(Lead.id == r.lead_id).first()
        if lead:
            lead.quotetask_quotation_id = str(r.id)
            lead.quotetask_quotation_number = r.doc_number
            lead.quotetask_quotation_status = r.status
            lead.quotetask_quotation_amount = r.grand_total
            if previous_status != "issued" and lead.status not in ["PROPOSAL SENT", "NEGOTIATION", "WON", "CONVERTED", "CONVERTED_TO_SUPPORT", "CONVERTED TO SUPPORT"]:
                lead.status = "PROPOSAL SENT"
            db.commit()

    # Record AuditLog for document modification
    if is_upsell_edit:
        audit_action = f"UPSELL_{r.doc_type.upper()}_UPDATED"
    else:
        audit_action = "INVOICE_UPDATED" if r.doc_type == "invoice" else f"{r.doc_type.upper()}_UPDATED"
    audit_entry = AuditLog(
        user_id=current_user.id if current_user else None,
        username=current_user.username if current_user else "SYSTEM",
        action=audit_action,
        entity_type="INVOICE" if r.doc_type == "invoice" else "QUOTATION",
        entity_id=str(r.id),
        details=f"Updated {r.doc_type} #{r.doc_number}. Grand Total: Rs. {r.grand_total:,.2f}, Payment Status: {r.payment_status}, Status: {r.status}"
    )
    db.add(audit_entry)
    db.commit()

    return {
        "ok": True,
        "message": f"{r.doc_type.capitalize()} #{r.doc_number} updated successfully!",
        "document": {
            "id": f"local_{r.id}",
            "number": r.doc_number,
            "docType": r.doc_type,
            "selectedBundle": r.selected_bundle,
            "productCategory": getattr(r, 'product_category', 'wahrms') or 'wahrms',
            **_serialize_issuer_fields(r),
            "sourceQuotationId": r.source_quotation_id,
            "sourceQuotationNumber": r.source_quotation_number,
            **_serialize_upsell_fields(r, db),
            "status": invoice_document_status(r),
            "grandTotal": r.grand_total,
            "pdfUrl": r.pdf_url
        }
    }


@router.post("/webhook")
async def waquote_webhook_receiver(
    request: Request,
    db: Session = Depends(get_db)
):
    """Receive WA Quote document / payment notifications.

    Document-created and document-sent events are acknowledged but ignored.
    A verified successful payment is routed through the shared Proforma
    payment service, which records the payment, marks the Lead WON and updates
    the Finance/Support handoffs.
    """
    from integrations.proforma.auth import authenticate_proforma_webhook
    from services.proforma_payment_service import ProformaPaymentService

    # Public WA Quote callback of the legacy global integration.
    from services.tenant_context import ensure_tenant_scope

    ensure_tenant_scope(db)
    raw_body = await request.body()
    auth_mode = authenticate_proforma_webhook(request, raw_body, db)

    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        logger.error(f"Invalid JSON in WA Quote webhook: {e}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid JSON payload.",
        )

    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook payload must be a JSON object.",
        )

    try:
        return ProformaPaymentService.process_webhook(
            db=db,
            payload=payload,
            headers=dict(request.headers),
            source="WAQUOTE",
            auth_mode=auth_mode,
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to process WA Quote webhook.")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to process webhook.",
        )

@router.post("/quotations/{quote_id}/generate-proforma")
def generate_proforma_from_quotation(
    quote_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Generates an independent Proforma Invoice from an existing Quotation.
    Links the new Proforma Invoice via source_quotation_id and source_quotation_number.
    Prevents duplicate proforma creation for the same quotation unless previous was cancelled.
    """
    _reject_bd_quotation_access(current_user, db)

    clean_id = quote_id.replace("local_", "").strip()
    q = None
    if clean_id.isdigit():
        q = db.query(Quotation).filter(Quotation.id == int(clean_id)).first()
    if not q:
        q = db.query(Quotation).filter(Quotation.doc_number == quote_id.strip()).first()
    if not q:
        raise HTTPException(status_code=404, detail="Source Quotation not found.")

    if not is_user_authorized_for_billing_doc(current_user, q, db, "view"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You are not authorized to generate a proforma from this quotation."
        )

    # Check if a non-cancelled Proforma already exists for this quotation
    existing_pf = db.query(Quotation).filter(
        Quotation.doc_type == "proforma",
        Quotation.source_quotation_id == q.id,
        Quotation.status != "cancelled"
    ).first()

    if existing_pf:
        return {
            "ok": True,
            "already_exists": True,
            "message": f"Proforma Invoice #{existing_pf.doc_number} already exists for Quotation #{q.doc_number}.",
            "document": {
                "id": f"local_{existing_pf.id}",
                "rawId": existing_pf.id,
                "number": existing_pf.doc_number,
                "docType": "proforma",
                "selectedBundle": existing_pf.selected_bundle,
                "productCategory": getattr(existing_pf, 'product_category', 'wahrms') or 'wahrms',
                **_serialize_issuer_fields(existing_pf),
                "sourceQuotationId": existing_pf.source_quotation_id,
                "sourceQuotationNumber": existing_pf.source_quotation_number,
                "status": existing_pf.status,
                "grandTotal": existing_pf.grand_total,
                "pdfUrl": existing_pf.pdf_url
            }
        }

    now = datetime.utcnow()
    fy_start = now.year if now.month >= 4 else now.year - 1
    fy_str = f"{str(fy_start)[2:]}-{str(fy_start + 1)[2:]}"
    prefix = "CHN/PI"

    count = db.query(Quotation).filter(Quotation.doc_type == "proforma").count() + 1
    doc_num = f"{prefix}/{fy_str}/{count:04d}"
    while db.query(Quotation).filter(Quotation.doc_number == doc_num).first():
        count += 1
        doc_num = f"{prefix}/{fy_str}/{count:04d}"

    cat_val = getattr(q, 'product_category', 'wahrms') or 'wahrms'
    issuer_snapshot = _issuer_snapshot_for_record(q)
    current_emp = db.query(Employee).filter(Employee.user_id == current_user.id).first()
    creator_emp_id = current_emp.id if current_emp else None

    new_pf = Quotation(
        doc_type="proforma",
        selected_bundle=q.selected_bundle,
        product_category=cat_val,
        company_id=issuer_snapshot["companyId"],
        logo_ref=issuer_snapshot["logoRef"],
        issuer_gstin=issuer_snapshot["gstin"],
        issuer_pan=issuer_snapshot["pan"],
        document_prefix=prefix,
        source_quotation_id=q.id,
        source_quotation_number=q.doc_number,
        created_by=creator_emp_id,
        created_by_user_id=current_user.id,
        assigned_to=creator_emp_id or q.assigned_to,
        doc_number=doc_num,
        status="sent",
        payment_status="unpaid",
        lead_id=q.lead_id,
        customer_id=q.customer_id,
        customer_name=q.customer_name,
        company_name=q.company_name,
        phone=q.phone,
        email=q.email,
        address=q.address,
        state=q.state or "Tamil Nadu",
        state_code=q.state_code or "33",
        gstin=q.gstin,
        tax_mode=q.tax_mode or "exclusive",
        subtotal=q.subtotal,
        cgst=q.cgst,
        sgst=q.sgst,
        igst=q.igst,
        tax_total=q.tax_total,
        round_off=q.round_off,
        grand_total=q.grand_total,
        amount_paid=0.0,
        line_items=q.line_items or [],
        # Proforma Invoices never inherit quotation Terms & Conditions.
        terms_and_conditions="",
        notes=q.notes or f"Generated from Quotation #{q.doc_number}",
        prepared_by=getattr(current_user, 'full_name', None) or getattr(current_user, 'name', None) or (current_user.username if current_user else q.prepared_by),
        issue_date=now,
        due_date=now + timedelta(days=15),
        created_at=now,
        pdf_url=f"/api/v1/integrations/waquote/proforma/{doc_num.replace('/', '-')}/download"
    )

    db.add(new_pf)
    db.commit()
    db.refresh(new_pf)

    new_pf.pdf_url = f"/api/v1/integrations/waquote/proforma/{new_pf.id}/download"
    if q.status in ["draft", "sent"]:
        q.status = "approved"
    db.commit()

    if new_pf.lead_id:
        act = LeadActivity(
            lead_id=new_pf.lead_id,
            employee_id=creator_emp_id,
            performed_by=creator_emp_id,
            activity_type="PROFORMA_GENERATED",
            description=f"Generated {cat_val.upper()} Proforma Invoice #{new_pf.doc_number} (Rs. {new_pf.grand_total:,.2f}) from Quotation #{q.doc_number}."
        )
        db.add(act)
        db.commit()

    audit_entry = AuditLog(
        user_id=current_user.id if current_user else None,
        username=current_user.username if current_user else "SYSTEM",
        action="PROFORMA_GENERATED",
        entity_type="PROFORMA",
        entity_id=str(new_pf.id),
        details=f"Generated {cat_val.upper()} Proforma #{new_pf.doc_number} from Quotation #{q.doc_number}. Total: Rs. {new_pf.grand_total:,.2f}"
    )
    db.add(audit_entry)
    db.commit()

    # Notify the Sales owner that the generated Proforma is ready for payment
    # mode selection. This is best-effort and never blocks generation.
    try:
        from services.proforma_payment_workflow_service import (
            ProformaPaymentWorkflowService,
        )
        ProformaPaymentWorkflowService.notify_proforma_created(
            db, new_pf, current_user
        )
    except Exception as notify_err:
        logger.warning(
            "Could not notify Sales about generated Proforma #%s: %s",
            new_pf.doc_number,
            notify_err,
        )

    # Automatically synchronize Client and WAHRMS Proforma Invoice to Destination ERP / External Website
    sync_result = None
    try:
        from services.destination_sync_service import DestinationSyncService
        from services.product_validation_service import ProductValidationService
        is_eligible, reason, val = ProductValidationService.is_eligible_for_external_sync(new_pf, db)
        if not is_eligible:
            new_pf.destination_sync_status = "NOT_APPLICABLE"
            new_pf.destination_sync_error = None
            new_pf.destination_sync_response = {
                "eligible": False,
                "status": "NOT_APPLICABLE",
                "reason": reason,
                "category": val.resolved_category
            }
            db.commit()
            sync_result = {
                "ok": True,
                "status": "NOT_APPLICABLE",
                "sync_status": "NOT_APPLICABLE",
                "eligible": False,
                "message": "Biometric document remains internal to CRM (external sync Not Applicable)."
            }
        else:
            new_pf.destination_sync_status = "PENDING"
            db.commit()
            sync_result = DestinationSyncService.sync_proforma_to_destination(db, new_pf.id)
            db.refresh(new_pf)
    except Exception as e:
        logger.error(f"Error executing automatic destination ERP sync for Proforma #{new_pf.doc_number}: {e}")

    return {
        "ok": True,
        "message": f"Proforma Invoice #{new_pf.doc_number} successfully generated from Quotation #{q.doc_number}!",
        "destinationSync": sync_result,
        "document": {
            "id": f"local_{new_pf.id}",
            "rawId": new_pf.id,
            "number": new_pf.doc_number,
            "docType": "proforma",
            "selectedBundle": new_pf.selected_bundle,
            "productCategory": new_pf.product_category,
            **_serialize_issuer_fields(new_pf),
            "sourceQuotationId": new_pf.source_quotation_id,
            "sourceQuotationNumber": new_pf.source_quotation_number,
            "status": new_pf.status,
            "grandTotal": new_pf.grand_total,
            "pdfUrl": new_pf.pdf_url,
            "destinationSyncStatus": getattr(new_pf, "destination_sync_status", "PENDING") or "PENDING",
            "externalClientId": getattr(new_pf, "external_client_id", None),
            "externalProformaId": getattr(new_pf, "external_proforma_id", None),
            "destinationSyncedAt": new_pf.destination_synced_at.strftime("%d/%m/%Y %H:%M") if getattr(new_pf, "destination_synced_at", None) else None,
            "destinationSyncError": getattr(new_pf, "destination_sync_error", None),
            "destinationSyncAttempts": getattr(new_pf, "destination_sync_attempts", 0) or 0
        }
    }


@router.post("/proformas/{doc_id}/sync-destination")
@router.post("/documents/{doc_id}/sync-destination")
def sync_proforma_destination_manual(
    doc_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Manually retries synchronizing a Proforma Invoice to the destination ERP.
    """
    _reject_bd_quotation_access(current_user, db)

    clean_id = doc_id.replace("local_", "").strip()
    pf = None
    if clean_id.isdigit():
        pf = db.query(Quotation).filter(Quotation.id == int(clean_id)).first()
    if not pf:
        pf = db.query(Quotation).filter(Quotation.doc_number == doc_id.strip()).first()
    if not pf:
        raise HTTPException(status_code=404, detail="Proforma document not found.")

    if pf.doc_type != "proforma":
        raise HTTPException(status_code=400, detail="Only Proforma Invoices can be synchronized to the destination ERP.")

    # Strict Product Category check: Block any biometric or mixed documents from external synchronization
    from services.product_validation_service import ProductValidationService
    is_eligible, block_reason, val_result = ProductValidationService.is_eligible_for_external_sync(pf, db)
    if not is_eligible:
        pf.destination_sync_status = "NOT_APPLICABLE"
        pf.destination_sync_error = None
        db.commit()
        return {
            "ok": False,
            "status": "NOT_APPLICABLE",
            "eligible": False,
            "message": f"Synchronization Not Applicable: {block_reason}",
            "document": {
                "id": f"local_{pf.id}",
                "number": pf.doc_number,
                "docType": pf.doc_type,
                "destinationSyncStatus": "NOT_APPLICABLE",
                "externalClientId": getattr(pf, "external_client_id", None),
                "externalProformaId": getattr(pf, "external_proforma_id", None),
                "destinationSyncedAt": None,
                "destinationSyncError": None,
                "destinationSyncAttempts": getattr(pf, "destination_sync_attempts", 0) or 0
            }
        }

    from services.destination_sync_service import DestinationSyncService
    sync_result = DestinationSyncService.sync_proforma_to_destination(db, pf.id, force_retry=True)
    db.refresh(pf)

    return {
        "ok": sync_result.get("success", False),
        "syncResult": sync_result,
        "message": sync_result.get("message") or sync_result.get("error"),
        "document": {
            "id": f"local_{pf.id}",
            "number": pf.doc_number,
            "docType": pf.doc_type,
            "destinationSyncStatus": getattr(pf, "destination_sync_status", "PENDING") or "PENDING",
            "externalClientId": getattr(pf, "external_client_id", None),
            "externalProformaId": getattr(pf, "external_proforma_id", None),
            "destinationSyncedAt": pf.destination_synced_at.strftime("%d/%m/%Y %H:%M") if getattr(pf, "destination_synced_at", None) else None,
            "destinationSyncError": getattr(pf, "destination_sync_error", None),
            "destinationSyncAttempts": getattr(pf, "destination_sync_attempts", 0) or 0
        }
    }


@router.get("/quotations/{doc_id}/download")
@router.get("/quotation/{doc_id}/download")
def download_quotation_pdf(
    doc_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Dedicated endpoint to generate and download official Quotation PDF.
    """
    _reject_bd_quotation_access(current_user, db)

    clean_id = doc_id.replace("local_", "").strip()
    r = None
    if clean_id.isdigit():
        r = db.query(Quotation).filter(Quotation.id == int(clean_id)).first()
    if not r:
        r = db.query(Quotation).filter(Quotation.doc_number == doc_id.strip()).first()
    if not r:
        r = db.query(Quotation).filter(Quotation.doc_number == doc_id.replace("-", "/").strip()).first()
    if not r:
        raise HTTPException(status_code=404, detail="Quotation document not found.")

    if not is_user_authorized_for_billing_doc(current_user, r, db, "view"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You are not authorized to download this quotation."
        )

    from services.pdf_service import generate_quotation_pdf, quotation_filename
    pdf_bytes = generate_quotation_pdf(r)
    clean_num = (r.doc_number or f"QT-{r.id}").replace("/", "-").replace("\\", "-")
    filename = quotation_filename(
        getattr(r, "company_id", None),
        getattr(r, "product_category", None),
        getattr(r, "logo_ref", None),
        f"Quotation_{clean_num}.pdf",
    )

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Access-Control-Expose-Headers": "Content-Disposition",
            "X-Document-Type": "quotation"
        }
    )


@router.get("/proformas/{doc_id}/download")
@router.get("/proforma/{doc_id}/download")
def download_proforma_pdf(
    doc_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Dedicated endpoint to generate and download official Proforma Invoice PDF.
    """
    _reject_bd_quotation_access(current_user, db)

    clean_id = doc_id.replace("local_", "").strip()
    r = None
    if clean_id.isdigit():
        r = db.query(Quotation).filter(Quotation.id == int(clean_id)).first()
    if not r:
        r = db.query(Quotation).filter(Quotation.doc_number == doc_id.strip()).first()
    if not r:
        r = db.query(Quotation).filter(Quotation.doc_number == doc_id.replace("-", "/").strip()).first()
    if not r:
        raise HTTPException(status_code=404, detail="Proforma Invoice document not found.")

    if not is_user_authorized_for_billing_doc(current_user, r, db, "view"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You are not authorized to download this proforma invoice."
        )

    from services.pdf_service import generate_proforma_pdf
    pdf_bytes = generate_proforma_pdf(r)
    clean_num = (r.doc_number or f"PI-{r.id}").replace("/", "-").replace("\\", "-")
    filename = f"Proforma_Invoice_{clean_num}.pdf"

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Document-Type": "proforma"
        }
    )


@router.get("/invoices/{doc_id:path}/download")
@router.get("/invoice/{doc_id:path}/download")
def download_tax_invoice_pdf(
    doc_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Dedicated endpoint to generate and download official statutory Tax Invoice PDF.
    Accessible to authorized users (Finance, Admin, and Sales viewing issued invoices).
    """
    _reject_bd_quotation_access(current_user, db)

    clean_id = doc_id.replace("local_", "").strip()
    r = None
    if clean_id.isdigit():
        r = db.query(Quotation).filter(Quotation.id == int(clean_id)).first()
    if not r:
        r = db.query(Quotation).filter(Quotation.doc_number == doc_id.strip()).first()
    if not r:
        r = db.query(Quotation).filter(Quotation.doc_number == doc_id.replace("-", "/").strip()).first()
    if not r:
        from models.workflow import FinanceHandoff
        handoff = db.query(FinanceHandoff).filter(
            or_(
                FinanceHandoff.invoice_number == doc_id.strip(),
                FinanceHandoff.id == (int(clean_id) if clean_id.isdigit() else -1)
            )
        ).first()
        if handoff:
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

            r = Quotation(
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
            db.add(r)
            handoff.invoice_number = invoice_num
            handoff.invoice_url = f"/api/integrations/waquote/invoices/{invoice_num}/download"
            db.commit()
            db.refresh(r)

    if not r:
        raise HTTPException(status_code=404, detail="Tax Invoice document not found.")

    if not is_user_authorized_for_billing_doc(current_user, r, db, "view"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You are not authorized to download this tax invoice."
        )

    from services.pdf_service import generate_tax_invoice_pdf
    pdf_bytes = generate_tax_invoice_pdf(r)
    clean_num = (r.doc_number or f"INV-{r.id}").replace("/", "-").replace("\\", "-")
    filename = f"Tax_Invoice_{clean_num}.pdf"

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Document-Type": "invoice"
        }
    )
