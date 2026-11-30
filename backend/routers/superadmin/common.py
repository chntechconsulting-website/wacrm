"""Shared helpers for the protected platform routers."""

from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from models.platform import (
    PlatformCompany,
    PlatformInvoice,
    PlatformPlan,
    PlatformSubscription,
    PlatformSupportRequest,
)


def company_or_404(db: Session, company_id: int) -> PlatformCompany:
    row = (
        db.query(PlatformCompany)
        .filter(PlatformCompany.id == company_id)
        .first()
    )
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Company not found."
        )
    return row


def plan_or_404(db: Session, plan_id: int) -> PlatformPlan:
    row = db.query(PlatformPlan).filter(PlatformPlan.id == plan_id).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Plan not found."
        )
    return row


def subscription_or_404(db: Session, subscription_id: int) -> PlatformSubscription:
    row = (
        db.query(PlatformSubscription)
        .filter(PlatformSubscription.id == subscription_id)
        .first()
    )
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Subscription not found.",
        )
    return row


def invoice_or_404(db: Session, invoice_id: int) -> PlatformInvoice:
    row = db.query(PlatformInvoice).filter(PlatformInvoice.id == invoice_id).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found."
        )
    return row


def support_request_or_404(db: Session, request_id: int) -> PlatformSupportRequest:
    row = (
        db.query(PlatformSupportRequest)
        .filter(PlatformSupportRequest.id == request_id)
        .first()
    )
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Support request not found.",
        )
    return row


def clean_optional(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned or None
