from sqlalchemy import Column, Integer, String, Text, Date, DateTime, ForeignKey, Boolean, Float, Index, JSON, event
from sqlalchemy.orm import relationship
from datetime import datetime
from typing import Optional
from database import Base
from models.tenant import TenantMixin

from utils.timezone import get_ist_now

class Lead(TenantMixin, Base):
    __tablename__ = "leads"
    __table_args__ = (
        Index("ix_leads_status_created_at", "status", "created_at"),
        Index("ix_leads_source_created_at", "source", "created_at"),
        Index("ix_leads_assigned_created_at", "assigned_to", "created_at"),
        Index("ix_leads_updated_at", "updated_at"),
        Index("ix_leads_followup_date", "followup_date"),
        Index("ix_leads_trial_end_date", "trial_end_date"),
    )

    id = Column(Integer, primary_key=True, index=True)
    first_name = Column(String(50), nullable=True)
    last_name = Column(String(50), nullable=True)
    name = Column(String(100), nullable=False)
    phone = Column(String(30), index=True, nullable=False)
    whatsapp_number = Column(String(30), nullable=True)
    email = Column(String(100), index=True, nullable=True)
    designation = Column(String(100), nullable=True)

    company = Column(String(100), nullable=True)
    industry = Column(String(100), nullable=True)
    website = Column(String(150), nullable=True)
    company_size = Column(String(50), nullable=True)
    city = Column(String(100), nullable=True)
    state = Column(String(100), nullable=True)
    country = Column(String(100), nullable=True, default="India")
    location = Column(String(150), nullable=True)

    meta_lead_id = Column(String(100), unique=True, index=True, nullable=True)
    meta_form_id = Column(String(100), nullable=True)

    # WA HRMS Channel Partner mapping. ``channel_partner_lead_id`` is the unique
    # external lead UUID and the only key used to match an existing CRM lead, so
    # webhook retries, polling and historical sync can never duplicate a lead.
    # ``channel_partner_status`` keeps the WA HRMS status separate from the CRM
    # workflow status stored in ``Lead.status``.
    channel_partner_lead_id = Column(String(100), unique=True, index=True, nullable=True)
    channel_partner_id = Column(String(100), nullable=True, index=True)
    channel_partner_name = Column(String(255), nullable=True)
    channel_partner_code = Column(String(120), nullable=True)
    channel_partner_status = Column(String(50), nullable=True)
    channel_partner_details_json = Column(JSON, nullable=True)

    # Two-way status synchronisation state. CRM status changes are pushed to
    # WA HRMS with PATCH /leads/{id}; the last confirmed external state is kept
    # in ``channel_partner_status`` while these columns record whether CRM and
    # WA HRMS are currently in sync. A pending status/review note is retained
    # so a failed push can be retried without re-entering the data.
    channel_partner_sync_status = Column(String(20), nullable=True, index=True)  # SYNCED, PENDING, FAILED, NOT_SYNCED
    channel_partner_last_synced_at = Column(DateTime, nullable=True)
    channel_partner_last_sync_error = Column(Text, nullable=True)
    channel_partner_pending_status = Column(String(50), nullable=True)
    channel_partner_pending_review_note = Column(Text, nullable=True)
    channel_partner_status_updated_at = Column(DateTime, nullable=True)

    website_id = Column(String(50), nullable=True, index=True)
    website_name = Column(String(100), nullable=True)
    landing_page = Column(String(255), nullable=True)

    source = Column(String(50), index=True, default="Manual", nullable=False)  # META, EXCEL, MANUAL, WEBSITE, REFERRAL

    # Department ownership. NULL means a normal Sales/Support lead (all
    # pre-existing rows). Business Development leads are stamped with the
    # canonical BUSINESS_DEVELOPMENT key by the backend and are excluded from
    # every non-BD list, dashboard, report, export and search.
    department_id = Column(String(50), nullable=True, index=True)

    # The Excel/CSV bulk-import batch that created this lead. Null for every
    # lead created through another source. It is intentionally independent of
    # ``source`` so a revoke can target exactly one upload even when the
    # spreadsheet supplied an explicit Source column.
    import_batch_id = Column(
        Integer,
        ForeignKey("excel_import_batches.id"),
        nullable=True,
        index=True,
    )

    status = Column(String(50), index=True, default="NEW LEAD", nullable=False)     # NEW LEAD, ASSIGNED, CONTACTED, INTERESTED, FOLLOW_UP, QUALIFIED, TRIAL, WON, CONVERTED_TO_SUPPORT, CONVERTED, NOT_INTERESTED, LOST
    campaign_name = Column(String(100), nullable=True)
    rating = Column(String(50), default="Warm", nullable=True)                  # Hot, Warm, Cold
    priority = Column(String(20), default="MEDIUM", nullable=True)              # High, Medium, Low
    requirement_notes = Column(Text, nullable=True)
    product_category = Column(String(50), nullable=True, index=True)             # BIOMETRIC, WAHRMS, UNCLASSIFIED
    product_category_confirmed = Column(Boolean, default=False, nullable=False)   # True if manually confirmed by user

    followup_date = Column(Date, nullable=True)
    followup_time = Column(String(20), nullable=True)

    # Trial lifecycle dates. Both columns are additive and nullable so existing
    # production leads are untouched. Reminders are only generated for leads in
    # TRIAL status that have a trial_end_date.
    trial_start_date = Column(Date, nullable=True)
    trial_end_date = Column(Date, nullable=True)

    # Support employee who owns the trial customer. Nullable and additive so
    # existing rows are untouched. It is written only by the Set Trial Period
    # modal and never overwrites Lead.assigned_to (the Sales owner) or any
    # Support-handoff ownership.
    trial_support_employee_id = Column(Integer, ForeignKey("employees.id"), nullable=True, index=True)

    # Authoritative permanent Support owner for a converted customer. It is a
    # separate column so reassigning Support never overwrites the Sales owner
    # (``assigned_to``). The transactional support assignment service keeps
    # this column, the latest Support handoff and the active
    # ``SupportClientAssignment`` row in sync.
    support_employee_id = Column(Integer, ForeignKey("employees.id"), nullable=True, index=True)

    assigned_to = Column(Integer, ForeignKey("employees.id"), index=True, nullable=True)
    assigned_by = Column(Integer, ForeignKey("employees.id"), nullable=True)
    assigned_at = Column(DateTime, nullable=True)

    # QuoteTask Integration Mapping Fields
    quotetask_quotation_id = Column(String(100), index=True, nullable=True)
    quotetask_quotation_number = Column(String(100), nullable=True)
    quotetask_quotation_status = Column(String(50), nullable=True)
    quotetask_quotation_amount = Column(Float, nullable=True)
    quotetask_quotation_url = Column(String(255), nullable=True)
    quotetask_po_id = Column(String(100), nullable=True)
    quotetask_po_number = Column(String(100), nullable=True)
    quotetask_po_status = Column(String(50), nullable=True)
    quotetask_synced_at = Column(DateTime, nullable=True)

    # Re-Inquiry Tracking Fields
    is_reinquiry = Column(Boolean, default=False, nullable=False, index=True)
    reinquiry_count = Column(Integer, default=0, nullable=False)
    total_enquiries = Column(Integer, default=1, nullable=False)
    first_enquiry_date = Column(DateTime, default=get_ist_now, nullable=False)
    latest_enquiry_date = Column(DateTime, default=get_ist_now, nullable=False)
    previous_sources = Column(String(255), nullable=True)
    latest_source = Column(String(50), nullable=True)

    created_at = Column(DateTime, default=get_ist_now, index=True, nullable=False)
    updated_at = Column(DateTime, default=get_ist_now, onupdate=get_ist_now, nullable=False)

    assigned_employee = relationship("Employee", foreign_keys=[assigned_to])
    assigned_by_employee = relationship("Employee", foreign_keys=[assigned_by])
    trial_support_employee = relationship("Employee", foreign_keys=[trial_support_employee_id])
    support_employee = relationship("Employee", foreign_keys=[support_employee_id])
    activities = relationship("LeadActivity", back_populates="lead", cascade="all, delete-orphan")
    assignments = relationship("LeadAssignment", back_populates="lead", cascade="all, delete-orphan")
    status_history = relationship("LeadStatusHistory", back_populates="lead", cascade="all, delete-orphan")
    followups = relationship("Followup", back_populates="lead", cascade="all, delete-orphan")
    customer = relationship("Customer", back_populates="lead", uselist=False)
    enquiries = relationship("LeadEnquiry", back_populates="lead", cascade="all, delete-orphan", order_by="LeadEnquiry.created_at.desc()")


class LeadNumber(Base):
    """Permanent, never-reused serial number for a lead.

    ``lead_number`` is the sequence value. It is independent of ``leads.id``
    and of the order in which a list is displayed. The mapping row is kept
    when its lead is deleted (``lead_id`` becomes NULL) so the sequence never
    goes backwards and a deleted lead's number is never handed out again.
    """

    __tablename__ = "lead_numbers"
    # Keep the high-water mark even if every mapping row is ever removed in a
    # test database. MySQL/InnoDB persists AUTO_INCREMENT across restarts.
    __table_args__ = {"sqlite_autoincrement": True}

    lead_number = Column(Integer, primary_key=True, autoincrement=True)
    lead_id = Column(
        Integer,
        ForeignKey("leads.id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
        index=True,
    )


# Every current lead-creation path (Manual, Website, Meta, Excel import,
# Channel Partner, DooCTI, IVR, WhatsApp and field visits) inserts a Lead
# through the ORM, so this single hook covers all of them. The database
# allocates ``lead_number`` atomically, which makes concurrent inserts safe.
@event.listens_for(Lead, "after_insert")
def _assign_lead_serial(mapper, connection, target):
    table = LeadNumber.__table__
    # A deleted lead's mapping is normally detached by the application or by
    # the FK's ON DELETE SET NULL. SQLite test runs without foreign-key
    # enforcement can reuse a deleted id, so detach any stale mapping first.
    # MySQL never reuses ids and the extra UPDATE takes gap locks that can
    # deadlock concurrent lead inserts, so skip it there.
    if connection.dialect.name == "sqlite":
        connection.execute(
            table.update()
            .where(table.c.lead_id == target.id)
            .values(lead_id=None)
        )
    connection.execute(table.insert().values(lead_id=target.id))


class LeadEnquiry(TenantMixin, Base):
    __tablename__ = "lead_enquiries"

    id = Column(Integer, primary_key=True, index=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=False, index=True)
    enquiry_number = Column(Integer, default=1, nullable=False)
    enquiry_type = Column(String(50), default="INITIAL", nullable=False)  # INITIAL or RE-INQUIRY
    source = Column(String(50), nullable=False)  # META, WEBSITE, EXCEL, MANUAL
    campaign_name = Column(String(100), nullable=True)
    website_name = Column(String(100), nullable=True)
    landing_page = Column(String(255), nullable=True)
    requirement_notes = Column(Text, nullable=True)
    created_at = Column(DateTime, default=get_ist_now, nullable=False)

    lead = relationship("Lead", back_populates="enquiries")

class LeadAssignment(TenantMixin, Base):
    __tablename__ = "lead_assignments"

    id = Column(Integer, primary_key=True, index=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=False)
    assigned_to = Column(Integer, ForeignKey("employees.id"), nullable=False)
    assigned_by = Column(Integer, ForeignKey("employees.id"), nullable=True)
    assigned_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    assignment_method = Column(String(50), default="MANUAL", nullable=False)  # MANUAL or AUTOMATIC
    notes = Column(Text, nullable=True)

    lead = relationship("Lead", back_populates="assignments")
    assigned_to_employee = relationship("Employee", foreign_keys=[assigned_to])
    assigned_by_employee = relationship("Employee", foreign_keys=[assigned_by])

class LeadStatusHistory(TenantMixin, Base):
    __tablename__ = "lead_status_history"

    id = Column(Integer, primary_key=True, index=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=False)
    old_status = Column(String(50), nullable=True)
    new_status = Column(String(50), nullable=False)
    changed_by = Column(Integer, ForeignKey("employees.id"), nullable=True)
    changed_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    lead = relationship("Lead", back_populates="status_history")
    changed_by_employee = relationship("Employee", foreign_keys=[changed_by])

class AutoAssignConfig(TenantMixin, Base):
    __tablename__ = "auto_assign_configs"

    id = Column(Integer, primary_key=True, index=True)
    enabled = Column(Boolean, default=True, nullable=False)
    waiting_time_minutes = Column(Integer, default=60, nullable=False)  # Configurable: 15, 30, 60, 120, etc.
    assignment_method = Column(String(50), default="LEAST_ASSIGNED", nullable=False)  # LEAST_ASSIGNED, ROUND_ROBIN, HIERARCHICAL
    eligible_roles = Column(String(100), default="SALES_EXECUTIVE,SALES_MANAGER", nullable=False)
    # When set, every new WhatsApp / WhatsApp Ads lead is routed to this
    # employee instead of the auto-assignment strategy above.
    whatsapp_assignee_id = Column(Integer, ForeignKey("employees.id"), nullable=True)
    # Click-to-WhatsApp ad leads are never auto-distributed to sales
    # executives. When set, they go only to this manager. When empty, they stay
    # unassigned until a manager assigns them manually.
    whatsapp_ads_assignee_id = Column(
        Integer, ForeignKey("employees.id"), nullable=True
    )
    working_hours_enabled = Column(Boolean, default=False, nullable=False)
    working_hours_start = Column(String(10), default="09:00", nullable=False)
    working_hours_end = Column(String(10), default="18:00", nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    whatsapp_assignee = relationship(
        "Employee", foreign_keys=[whatsapp_assignee_id]
    )
    whatsapp_ads_assignee = relationship(
        "Employee", foreign_keys=[whatsapp_ads_assignee_id]
    )

    @property
    def whatsapp_assignee_name(self) -> Optional[str]:
        return self.whatsapp_assignee.name if self.whatsapp_assignee else None

    @property
    def whatsapp_ads_assignee_name(self) -> Optional[str]:
        return (
            self.whatsapp_ads_assignee.name
            if self.whatsapp_ads_assignee
            else None
        )
