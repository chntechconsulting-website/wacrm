"""Platform billing: invoices, payments and subscription history.

This router only touches ``platform_invoices`` and ``platform_payments``. CRM
Finance rows are never read or written here.
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import or_
from sqlalchemy.orm import Session

from database import get_db
from models.platform import (
    INVOICE_STATUSES,
    PAYMENT_GATEWAYS,
    PAYMENT_STATUSES,
    PlatformInvoice,
    PlatformPayment,
    PlatformSubscriptionHistory,
)
from routers.superadmin.common import (
    company_or_404,
    invoice_or_404,
    subscription_or_404,
)
from schemas.superadmin import (
    InvoiceCreateRequest,
    InvoiceListResponse,
    InvoiceOut,
    InvoiceUpdateRequest,
    PaymentCreateRequest,
    PaymentListResponse,
    PaymentOut,
    PaymentStatusUpdateRequest,
    SubscriptionHistoryOut,
)
from services.platform_billing import (
    billing_metrics,
    create_invoice,
    history_payload,
    invoice_payload,
    payment_payload,
    recent_payments,
    record_payment,
    update_invoice,
    update_payment_status,
    void_invoice,
)
from services.superadmin_audit import log_superadmin_action
from services.superadmin_auth import client_ip, get_current_superadmin

router = APIRouter(prefix="/billing", tags=["Super Admin Billing"])


@router.get("/metrics")
def get_billing_metrics(
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    return billing_metrics(db)


@router.get("/recent-payments")
def get_recent_payments(
    limit: int = Query(default=10, ge=1, le=50),
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    return {"items": list(recent_payments(db, limit))}


@router.get("/invoices", response_model=InvoiceListResponse)
def list_invoices(
    company_id: Optional[int] = Query(default=None, ge=1),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    search: Optional[str] = Query(default=None, max_length=200),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    query = db.query(PlatformInvoice)
    if company_id:
        query = query.filter(PlatformInvoice.company_id == company_id)
    if status_filter:
        normalized = status_filter.strip().upper()
        if normalized not in INVOICE_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unknown invoice status: {status_filter}",
            )
        query = query.filter(PlatformInvoice.status == normalized)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        query = query.filter(
            or_(
                PlatformInvoice.invoice_number.ilike(pattern),
                PlatformInvoice.description.ilike(pattern),
            )
        )
    total = query.count()
    rows = (
        query.order_by(PlatformInvoice.created_at.desc(), PlatformInvoice.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return InvoiceListResponse(
        items=[invoice_payload(row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
        statuses=list(INVOICE_STATUSES),
    )


@router.post(
    "/invoices", response_model=InvoiceOut, status_code=status.HTTP_201_CREATED
)
def create_platform_invoice(
    payload: InvoiceCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    company = company_or_404(db, payload.company_id)
    subscription = None
    if payload.subscription_id:
        subscription = subscription_or_404(db, payload.subscription_id)
        if subscription.company_id != company.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The subscription does not belong to this company.",
            )
    try:
        invoice = create_invoice(
            db,
            company,
            subscription=subscription,
            description=payload.description,
            subtotal=payload.subtotal,
            tax_amount=payload.tax_amount,
            currency=payload.currency,
            status_value=payload.status,
            issue_date=payload.issue_date,
            due_date=payload.due_date,
            period_start=payload.period_start,
            period_end=payload.period_end,
            notes=payload.notes,
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )
    db.commit()
    db.refresh(invoice)
    log_superadmin_action(
        db,
        "PLATFORM_INVOICE_CREATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="PLATFORM_INVOICE",
        target_id=invoice.id,
        target_tenant_id=company.tenant_id,
        details={
            "invoice_number": invoice.invoice_number,
            "company_id": company.id,
            "total_amount": float(invoice.total_amount),
            "currency": invoice.currency,
        },
        ip_address=client_ip(request),
    )
    return invoice_payload(invoice)


@router.get("/invoices/{invoice_id}", response_model=InvoiceOut)
def get_invoice(
    invoice_id: int,
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    return invoice_payload(invoice_or_404(db, invoice_id))


@router.patch("/invoices/{invoice_id}", response_model=InvoiceOut)
def edit_invoice(
    invoice_id: int,
    payload: InvoiceUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    invoice = invoice_or_404(db, invoice_id)
    changes = payload.model_dump(exclude_unset=True)
    try:
        update_invoice(db, invoice, changes)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )
    db.commit()
    db.refresh(invoice)
    log_superadmin_action(
        db,
        "PLATFORM_INVOICE_UPDATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="PLATFORM_INVOICE",
        target_id=invoice.id,
        target_tenant_id=invoice.company.tenant_id if invoice.company else None,
        details={
            "invoice_number": invoice.invoice_number,
            "changed_fields": sorted(changes.keys()),
            "status": invoice.status,
        },
        ip_address=client_ip(request),
    )
    return invoice_payload(invoice)


@router.post("/invoices/{invoice_id}/void", response_model=InvoiceOut)
def void_platform_invoice(
    invoice_id: int,
    request: Request,
    reason: Optional[str] = Query(default=None, max_length=500),
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    invoice = invoice_or_404(db, invoice_id)
    try:
        void_invoice(invoice, reason)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )
    db.commit()
    db.refresh(invoice)
    log_superadmin_action(
        db,
        "PLATFORM_INVOICE_VOID",
        actor_id=current.id,
        actor_username=current.username,
        target_type="PLATFORM_INVOICE",
        target_id=invoice.id,
        target_tenant_id=invoice.company.tenant_id if invoice.company else None,
        details={"invoice_number": invoice.invoice_number, "reason": reason},
        ip_address=client_ip(request),
    )
    return invoice_payload(invoice)


@router.get("/payments", response_model=PaymentListResponse)
def list_payments(
    company_id: Optional[int] = Query(default=None, ge=1),
    invoice_id: Optional[int] = Query(default=None, ge=1),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    gateway: Optional[str] = Query(default=None, max_length=30),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    query = db.query(PlatformPayment)
    if company_id:
        query = query.filter(PlatformPayment.company_id == company_id)
    if invoice_id:
        query = query.filter(PlatformPayment.invoice_id == invoice_id)
    if status_filter:
        normalized = status_filter.strip().upper()
        if normalized not in PAYMENT_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unknown payment status: {status_filter}",
            )
        query = query.filter(PlatformPayment.status == normalized)
    if gateway:
        normalized_gateway = gateway.strip().upper()
        if normalized_gateway not in PAYMENT_GATEWAYS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unknown payment gateway: {gateway}",
            )
        query = query.filter(PlatformPayment.gateway == normalized_gateway)
    total = query.count()
    rows = (
        query.order_by(PlatformPayment.created_at.desc(), PlatformPayment.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return PaymentListResponse(
        items=[payment_payload(row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
        statuses=list(PAYMENT_STATUSES),
        gateways=list(PAYMENT_GATEWAYS),
    )


@router.post(
    "/payments", response_model=PaymentOut, status_code=status.HTTP_201_CREATED
)
def create_platform_payment(
    payload: PaymentCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    company = company_or_404(db, payload.company_id)
    invoice = None
    if payload.invoice_id:
        invoice = invoice_or_404(db, payload.invoice_id)
        if invoice.company_id != company.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The invoice does not belong to this company.",
            )
    try:
        payment = record_payment(
            db,
            company,
            invoice=invoice,
            amount=payload.amount,
            currency=payload.currency,
            gateway=payload.gateway,
            reference=payload.reference,
            method=payload.method,
            status_value=payload.status,
            paid_at=payload.paid_at,
            notes=payload.notes,
            failure_reason=payload.failure_reason,
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )
    db.commit()
    db.refresh(payment)
    log_superadmin_action(
        db,
        "PLATFORM_PAYMENT_CREATE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="PLATFORM_PAYMENT",
        target_id=payment.id,
        target_tenant_id=company.tenant_id,
        details={
            "payment_number": payment.payment_number,
            "company_id": company.id,
            "invoice_id": payment.invoice_id,
            "amount": float(payment.amount),
            "currency": payment.currency,
            "status": payment.status,
        },
        ip_address=client_ip(request),
    )
    return payment_payload(payment)


@router.get("/payments/{payment_id}", response_model=PaymentOut)
def get_payment(
    payment_id: int,
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    row = db.query(PlatformPayment).filter(PlatformPayment.id == payment_id).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Payment not found."
        )
    return payment_payload(row)


@router.patch("/payments/{payment_id}/status", response_model=PaymentOut)
def change_payment_status(
    payment_id: int,
    payload: PaymentStatusUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current=Depends(get_current_superadmin),
):
    payment = db.query(PlatformPayment).filter(PlatformPayment.id == payment_id).first()
    if payment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Payment not found."
        )
    try:
        update_payment_status(
            db, payment, payload.status, failure_reason=payload.failure_reason
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )
    db.commit()
    db.refresh(payment)
    log_superadmin_action(
        db,
        "PLATFORM_PAYMENT_STATUS_CHANGE",
        actor_id=current.id,
        actor_username=current.username,
        target_type="PLATFORM_PAYMENT",
        target_id=payment.id,
        details={"payment_number": payment.payment_number, "status": payment.status},
        ip_address=client_ip(request),
    )
    return payment_payload(payment)


@router.get(
    "/subscriptions/{subscription_id}/history",
    response_model=list[SubscriptionHistoryOut],
)
def get_subscription_history(
    subscription_id: int,
    db: Session = Depends(get_db),
    _current=Depends(get_current_superadmin),
):
    subscription_or_404(db, subscription_id)
    rows = (
        db.query(PlatformSubscriptionHistory)
        .filter(PlatformSubscriptionHistory.subscription_id == subscription_id)
        .order_by(
            PlatformSubscriptionHistory.effective_at.asc(),
            PlatformSubscriptionHistory.id.asc(),
        )
        .all()
    )
    return [history_payload(row) for row in rows]
