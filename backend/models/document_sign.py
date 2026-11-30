"""Business Development (BD) document signing.

This is a deliberately independent entity. A BD document request is never a
quotation and never touches the Sales/Finance quotation workflow. Each record
belongs to exactly one BD employee, and a BD employee can only ever see the
rows assigned to them. BD Managers see their BD team; a BD-granted Admin and
any company Admin manage the whole BD department.

Authorization always uses the numeric owner columns; the status string is only
a workflow label.
"""

from datetime import datetime

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import relationship

from database import Base
from models.tenant import TenantMixin

DOC_STATUS_PENDING = "PENDING"
DOC_STATUS_SENT = "SENT"
DOC_STATUS_SIGNED = "SIGNED"
DOC_STATUS_REJECTED = "REJECTED"

DOC_STATUSES = (
    DOC_STATUS_PENDING,
    DOC_STATUS_SENT,
    DOC_STATUS_SIGNED,
    DOC_STATUS_REJECTED,
)

# Human-facing labels for the signing-status tracker.
DOC_STATUS_LABELS = {
    DOC_STATUS_PENDING: "Pending",
    DOC_STATUS_SENT: "Sent for Signature",
    DOC_STATUS_SIGNED: "Signed",
    DOC_STATUS_REJECTED: "Rejected",
}


class BdDocumentSign(TenantMixin, Base):
    __tablename__ = "bd_document_signs"
    __table_args__ = (
        # Listing is always "my / my team's documents, newest first, by status".
        Index(
            "ix_bd_document_signs_assigned_status",
            "assigned_employee_id",
            "status",
        ),
        Index("ix_bd_document_signs_created_at", "created_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(255), nullable=False)
    document_type = Column(String(80), nullable=True)

    # Customer snapshot captured when the document request is created.
    customer_name = Column(String(200), nullable=True)
    company_name = Column(String(200), nullable=True)
    phone = Column(String(50), nullable=True)
    email = Column(String(150), nullable=True)
    notes = Column(Text, nullable=True)

    # Stored upload paths. Only the assigned BD employee and an Admin may write
    # these, and every read is re-checked against the row owner.
    source_file_url = Column(String(500), nullable=True)
    source_file_name = Column(String(255), nullable=True)
    signed_file_url = Column(String(500), nullable=True)
    signed_file_name = Column(String(255), nullable=True)

    # In-app digital signature (data URL) captured by the signer.
    signature_data = Column(Text, nullable=True)
    signed_by_name = Column(String(200), nullable=True)

    status = Column(
        String(30), default=DOC_STATUS_PENDING, nullable=False, index=True
    )
    rejection_reason = Column(Text, nullable=True)

    # Ownership. ``assigned_employee_id`` is the security-relevant owner;
    # ``assigned_user_id`` is kept for direct user-id checks and audit.
    assigned_employee_id = Column(
        Integer, ForeignKey("employees.id"), index=True, nullable=True
    )
    assigned_user_id = Column(
        Integer, ForeignKey("users.id"), index=True, nullable=True
    )
    created_by_user_id = Column(
        Integer, ForeignKey("users.id"), index=True, nullable=True
    )

    sent_at = Column(DateTime, nullable=True)
    signed_at = Column(DateTime, nullable=True)
    rejected_at = Column(DateTime, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    assigned_employee = relationship(
        "Employee", foreign_keys=[assigned_employee_id]
    )
    assigned_user = relationship("User", foreign_keys=[assigned_user_id])
    created_by_user = relationship("User", foreign_keys=[created_by_user_id])
    events = relationship(
        "BdDocumentSignEvent",
        back_populates="document",
        cascade="all, delete-orphan",
        order_by="BdDocumentSignEvent.id",
    )


class BdDocumentSignEvent(TenantMixin, Base):
    """Immutable signing history for one document request."""

    __tablename__ = "bd_document_sign_events"
    __table_args__ = (
        Index("ix_bd_document_sign_events_document", "document_id", "created_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    document_id = Column(
        Integer,
        ForeignKey("bd_document_signs.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    action = Column(String(50), nullable=False)
    from_status = Column(String(30), nullable=True)
    to_status = Column(String(30), nullable=True)
    actor_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    actor_name = Column(String(200), nullable=True)
    note = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    document = relationship("BdDocumentSign", back_populates="events")
