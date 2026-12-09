from sqlalchemy import Column, Integer, String, Text, Date, DateTime, Boolean, ForeignKey, Index
from sqlalchemy.orm import relationship
from datetime import datetime
from database import Base
from models.tenant import TenantMixin


class Followup(TenantMixin, Base):
    __tablename__ = "followups"
    __table_args__ = (
        Index("ix_followups_lead_status_date", "lead_id", "status", "followup_date"),
        Index("ix_followups_status_date", "status", "followup_date"),
        Index("ix_followups_assigned_status_date", "assigned_to", "status", "followup_date"),
        Index("ix_followups_call_status_date", "call_id", "status", "followup_date"),
        Index(
            "ix_followups_reminder_owner_status_date",
            "reminder_owner_id",
            "status",
            "followup_date",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=False)
    # Optional link to the call that triggered/owns this follow-up. Existing
    # follow-ups remain valid with a NULL call_id.
    call_id = Column(Integer, ForeignKey("call_logs.id"), nullable=True, index=True)
    assigned_to = Column(Integer, ForeignKey("employees.id"), nullable=False)
    followup_date = Column(Date, nullable=False)
    followup_time = Column(String(20), nullable=True)
    notes = Column(Text, nullable=True)
    priority = Column(String(20), default="MEDIUM", nullable=False)  # LOW, MEDIUM, HIGH
    # CALL, WHATSAPP, EMAIL, MEETING
    followup_type = Column(String(20), default="CALL", nullable=False)
    status = Column(String(20), default="Pending", nullable=False)  # Pending, Completed, Cancelled
    created_by = Column(Integer, ForeignKey("employees.id"), nullable=True)
    # Reminder ownership is captured at creation and is never inferred from the
    # current viewer or assignee. Only this employee receives automatic
    # due/upcoming/overdue reminders for the record.
    reminder_owner_id = Column(
        Integer, ForeignKey("employees.id"), nullable=True, index=True
    )

    # Immutable ownership snapshots. These are written from authenticated
    # employee relationships at creation time and are never inferred from the
    # lead's current assignee. owner_department is the department that owns the
    # follow-up and is preserved for the lifetime of the record.
    creator_department = Column(String(30), nullable=True, index=True)
    assigned_department = Column(String(30), nullable=True, index=True)
    owner_department = Column(String(30), nullable=True, index=True)

    # Completion / cancellation audit. Status remains the single source of
    # truth for queue filtering; these columns record who acted and when.
    completed_at = Column(DateTime, nullable=True)
    completed_by = Column(Integer, ForeignKey("employees.id"), nullable=True)
    cancelled_at = Column(DateTime, nullable=True)
    cancelled_by = Column(Integer, ForeignKey("employees.id"), nullable=True)
    cancel_reason = Column(Text, nullable=True)

    # 1-Hour Reminder tracking
    reminder_sent = Column(Boolean, default=False, nullable=False)
    reminder_sent_at = Column(DateTime, nullable=True)
    snoozed_until = Column(DateTime, nullable=True)
    reminder_dismissed = Column(Boolean, default=False, nullable=False)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    lead = relationship("Lead", back_populates="followups")
    call_log = relationship("CallLog", back_populates="followups", foreign_keys=[call_id])
    assigned_employee = relationship("Employee", foreign_keys=[assigned_to])
    creator_employee = relationship("Employee", foreign_keys=[created_by])
    reminder_owner_employee = relationship("Employee", foreign_keys=[reminder_owner_id])
    completed_by_employee = relationship("Employee", foreign_keys=[completed_by])
    cancelled_by_employee = relationship("Employee", foreign_keys=[cancelled_by])
    history = relationship(
        "FollowupHistory",
        back_populates="followup",
        cascade="all, delete-orphan",
        order_by="FollowupHistory.changed_at",
    )


class FollowupHistory(TenantMixin, Base):
    """Append-only history for follow-up scheduling and status changes."""

    __tablename__ = "followup_history"
    __table_args__ = (
        Index("ix_followup_history_followup_changed", "followup_id", "changed_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    followup_id = Column(
        Integer,
        ForeignKey("followups.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    action = Column(String(30), nullable=False)  # CREATED, RESCHEDULED, COMPLETED, CANCELLED, UPDATED

    previous_date = Column(Date, nullable=True)
    new_date = Column(Date, nullable=True)
    previous_time = Column(String(20), nullable=True)
    new_time = Column(String(20), nullable=True)
    previous_status = Column(String(20), nullable=True)
    new_status = Column(String(20), nullable=True)
    previous_priority = Column(String(20), nullable=True)
    new_priority = Column(String(20), nullable=True)
    previous_notes = Column(Text, nullable=True)
    new_notes = Column(Text, nullable=True)

    changed_by = Column(Integer, ForeignKey("employees.id"), nullable=True)
    changed_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    followup = relationship("Followup", back_populates="history")
    changed_by_employee = relationship("Employee", foreign_keys=[changed_by])
