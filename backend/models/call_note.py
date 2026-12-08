from datetime import datetime

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import relationship

from database import Base
from models.tenant import TenantMixin


class CallNote(TenantMixin, Base):
    """An individual note attached to one call record.

    Notes are additive records: a call can have many notes, and a note is
    permanently linked to both the call and the lead the call belongs to.
    Editing never overwrites history; every change is appended to
    ``CallNoteHistory``.
    """

    __tablename__ = "call_notes"
    __table_args__ = (
        Index("ix_call_notes_call_created", "call_id", "created_at"),
        Index("ix_call_notes_lead_created", "lead_id", "created_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    call_id = Column(
        Integer, ForeignKey("call_logs.id"), nullable=False, index=True
    )
    # Kept after the call is linked to a lead. A direct/unlinked call has no
    # lead; once linked, the lead id is copied here so lead history never
    # depends on re-resolving the call.
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=True, index=True)

    note = Column(Text, nullable=False)
    created_by = Column(Integer, ForeignKey("employees.id"), nullable=True)
    last_edited_by = Column(Integer, ForeignKey("employees.id"), nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    call = relationship("CallLog", back_populates="call_notes")
    lead = relationship("Lead")
    creator = relationship("Employee", foreign_keys=[created_by])
    last_editor = relationship("Employee", foreign_keys=[last_edited_by])
    histories = relationship(
        "CallNoteHistory",
        back_populates="note",
        cascade="all, delete-orphan",
        order_by="CallNoteHistory.edited_at",
    )


class CallNoteHistory(TenantMixin, Base):
    """Append-only edit history for a call note."""

    __tablename__ = "call_note_history"
    __table_args__ = (
        Index("ix_call_note_history_note_edited", "note_id", "edited_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    note_id = Column(
        Integer,
        ForeignKey("call_notes.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    call_id = Column(Integer, ForeignKey("call_logs.id"), nullable=True, index=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=True, index=True)

    action = Column(String(20), nullable=False)  # CREATED, UPDATED
    previous_note = Column(Text, nullable=True)
    new_note = Column(Text, nullable=True)

    edited_by = Column(Integer, ForeignKey("employees.id"), nullable=True)
    edited_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    note = relationship("CallNote", back_populates="histories")
    editor = relationship("Employee", foreign_keys=[edited_by])
