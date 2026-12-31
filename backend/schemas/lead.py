from pydantic import BaseModel, EmailStr, Field, field_validator
from typing import Optional, List, Any
from datetime import date, datetime

class LeadBase(BaseModel):
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    name: Optional[str] = None
    phone: str
    whatsapp_number: Optional[str] = None
    email: Optional[EmailStr] = None
    designation: Optional[str] = None

    company: Optional[str] = None
    industry: Optional[str] = None
    website: Optional[str] = None
    company_size: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    country: Optional[str] = "India"
    location: Optional[str] = None

    source: str = "Manual"  # Meta Ads, Excel, Manual, Website, Referral
    status: str = "NEW LEAD"     # NEW LEAD, ASSIGNED, CONTACTED, INTERESTED, FOLLOW_UP, QUALIFIED, TRIAL, CONVERTED, WON, CONVERTED_TO_SUPPORT, NOT_INTERESTED, LOST
    campaign_name: Optional[str] = None
    website_id: Optional[str] = None
    website_name: Optional[str] = None
    landing_page: Optional[str] = None
    rating: Optional[str] = "Warm"  # Hot, Warm, Cold
    priority: Optional[str] = "MEDIUM"  # High, Medium, Low
    requirement_notes: Optional[str] = None
    product_category: Optional[str] = None  # BIOMETRIC, WAHRMS, UNCLASSIFIED
    product_category_confirmed: Optional[bool] = False

    followup_date: Optional[date] = None
    followup_time: Optional[str] = None

    # Trial lifecycle dates. Reminders use trial_end_date for the Sales and
    # Support Trial expiry schedule.
    trial_start_date: Optional[date] = None
    trial_end_date: Optional[date] = None

    @field_validator(
        "email", "followup_date", "followup_time", "whatsapp_number",
        "first_name", "last_name", "name", "designation", "company",
        "industry", "website", "company_size", "city", "state", "country", "location",
        "campaign_name", "website_id", "website_name", "landing_page",
        "rating", "priority", "requirement_notes",
        "trial_start_date", "trial_end_date",
        mode="before", check_fields=False
    )
    @classmethod
    def empty_str_to_none(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return None
        return v

class LeadCreate(LeadBase):
    assigned_to: Optional[int] = None

    @field_validator("assigned_to", mode="before")
    @classmethod
    def validate_assigned_to(cls, v: Any) -> Any:
        if v is None or v == "" or v == "null" or v == 0:
            return None
        try:
            return int(v)
        except (ValueError, TypeError):
            return None

class LeadUpdate(BaseModel):
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    name: Optional[str] = None
    phone: Optional[str] = None
    whatsapp_number: Optional[str] = None
    email: Optional[EmailStr] = None
    designation: Optional[str] = None

    company: Optional[str] = None
    industry: Optional[str] = None
    website: Optional[str] = None
    company_size: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    country: Optional[str] = "India"
    location: Optional[str] = None

    source: Optional[str] = None
    status: Optional[str] = None
    # Partner-visible reason for a Channel Partner rejection/loss. It is never
    # populated from internal CRM notes.
    review_note: Optional[str] = None
    campaign_name: Optional[str] = None
    rating: Optional[str] = None
    priority: Optional[str] = None
    requirement_notes: Optional[str] = None

    followup_date: Optional[date] = None
    followup_time: Optional[str] = None
    assigned_to: Optional[int] = None
    quotetask_quotation_amount: Optional[float] = None
    product_category: Optional[str] = None
    product_category_confirmed: Optional[bool] = None
    trial_start_date: Optional[date] = None
    trial_end_date: Optional[date] = None
    # Trial duration in days. When supplied the server recalculates
    # trial_end_date = trial_start_date + duration, so clients never have to
    # compute the expiry date themselves.
    trial_duration_days: Optional[int] = None
    # Support employee who will own this trial customer. Null clears the
    # assignment; omitting the field leaves it unchanged.
    trial_support_employee_id: Optional[int] = None

    @field_validator(
        "email", "followup_date", "followup_time", "whatsapp_number",
        "first_name", "last_name", "name", "phone", "designation", "company",
        "industry", "website", "company_size", "city", "state", "country", "location",
        "source", "status", "review_note", "campaign_name", "rating", "priority", "requirement_notes",
        "trial_start_date", "trial_end_date", "trial_duration_days",
        "trial_support_employee_id",
        mode="before", check_fields=False
    )
    @classmethod
    def empty_str_to_none(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @field_validator("assigned_to", mode="before")
    @classmethod
    def validate_assigned_to(cls, v: Any) -> Any:
        if v is None or v == "" or v == "null" or v == 0:
            return None
        try:
            return int(v)
        except (ValueError, TypeError):
            return None

class LeadAssignRequest(BaseModel):
    assigned_to: int

class LeadBulkAssignRequest(BaseModel):
    # A single request is capped so one accidental "select everything" never
    # turns into an unbounded transaction. Duplicate ids are de-duplicated by
    # the endpoint before assignment.
    lead_ids: List[int] = Field(..., min_length=1, max_length=500)
    assigned_to: int

class LeadStatusRequest(BaseModel):
    status: str
    # Optional partner-facing reason. It is only sent to WA HRMS for mapped
    # Channel Partner statuses and is never populated from internal CRM notes.
    review_note: Optional[str] = None
    # Optional follow-up fields for the explicit Follow-up action. A normal
    # status change omits them and leaves existing scheduled follow-ups alone.
    followup_date: Optional[date] = None
    followup_time: Optional[str] = None
    followup_priority: Optional[str] = None
    followup_notes: Optional[str] = None

class LeadNoteRequest(BaseModel):
    note: str

class LeadActivityOut(BaseModel):
    id: int
    performed_by: Optional[int] = None
    performed_by_name: Optional[str] = None
    activity_type: str
    description: str
    created_at: datetime

    class Config:
        from_attributes = True

class LeadAssignmentOut(BaseModel):
    id: int
    lead_id: int
    assigned_to: int
    assigned_to_name: Optional[str] = None
    assigned_by: Optional[int] = None
    assigned_by_name: Optional[str] = None
    assigned_at: datetime
    assignment_method: str = "MANUAL"
    notes: Optional[str] = None

    class Config:
        from_attributes = True

class QuoteTaskQuotationCreateRequest(BaseModel):
    title: Optional[str] = None
    notes: Optional[str] = None
    estimated_amount: Optional[float] = 0.0
    items: Optional[List[dict]] = []

class LeadEnquiryOut(BaseModel):
    id: int
    lead_id: int
    enquiry_number: int
    enquiry_type: str
    source: str
    campaign_name: Optional[str] = None
    website_name: Optional[str] = None
    landing_page: Optional[str] = None
    requirement_notes: Optional[str] = None
    created_at: datetime

    class Config:
        from_attributes = True

class LeadOut(LeadBase):
    id: int
    # Response models must serialize legacy/imported rows even when they contain
    # malformed email strings. Keep strict EmailStr validation on create/update
    # inputs, but do not reject existing database values while reading them.
    email: Optional[str] = None
    # Permanent, globally unique serial number from the lead_numbers sequence.
    # It is independent of list filters, pagination and sort order, and it is
    # never reused after a lead is deleted. The database primary key remains
    # `id`; this value is only the human-facing Lead No.
    lead_number: Optional[int] = None
    # Deprecated compatibility alias for one release. Both fields carry the
    # same permanent serial so cached frontends keep showing the right value.
    display_number: Optional[int] = None
    assigned_to: Optional[int] = None
    assigned_employee_name: Optional[str] = None
    assigned_by: Optional[int] = None
    assigned_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

    # Sales Manager ownership (derived from the assigned Sales employee's
    # reporting manager; no new database column is required).
    sales_manager_id: Optional[int] = None
    sales_manager_name: Optional[str] = None

    # Read-only Support assignment projection. `assigned_to` always remains the
    # Sales owner; Support assignment is stored on the Support handoff and in
    # LeadAssignment rows using the MANUAL_SUPPORT method.
    support_assigned_to: Optional[int] = None
    support_assigned_to_name: Optional[str] = None
    support_assigned_at: Optional[datetime] = None
    support_manager_id: Optional[int] = None
    support_manager_name: Optional[str] = None
    support_assignment_status: Optional[str] = None

    # Explicit Won -> Converted to Support conversion audit fields. These are
    # read from LeadStatusHistory and are therefore preserved without adding
    # columns to the leads table.
    is_converted_to_support: bool = False
    converted_to_support_at: Optional[datetime] = None
    converted_to_support_by: Optional[int] = None
    converted_to_support_by_name: Optional[str] = None
    support_handoff_id: Optional[int] = None

    # Business Development ownership. NULL/False for every normal Sales or
    # Support lead; BD leads are never returned to non-BD users.
    department_id: Optional[str] = None
    is_bd: bool = False

    # Lead Received Time Fields (Strictly backend/database generated)
    lead_received_at: Optional[datetime] = None
    lead_received_formatted: Optional[str] = None
    lead_received_date: Optional[str] = None
    lead_received_time: Optional[str] = None

    # Read-only Trial projections used by dashboards and the Leads table.
    trial_days_remaining: Optional[int] = None
    is_trial_expired: bool = False
    trial_duration_days: Optional[int] = None
    trial_status: Optional[str] = None
    trial_support_employee_id: Optional[int] = None
    trial_support_employee_name: Optional[str] = None
    # Role of the employee stored in trial_support_employee_id so clients can
    # label the assignment as "Support Manager" (or "Support" for a legacy
    # value) without hardcoding role names of their own.
    trial_support_employee_role: Optional[str] = None

    # Re-Inquiry Tracking Fields
    is_reinquiry: bool = False
    reinquiry_count: int = 0
    total_enquiries: int = 1
    first_enquiry_date: Optional[datetime] = None
    latest_enquiry_date: Optional[datetime] = None
    previous_sources: Optional[str] = None
    latest_source: Optional[str] = None

    # WA HRMS Channel Partner mapping. Channel Partner leads keep their
    # external UUID, partner identity and external status separate from the
    # CRM workflow status and assignment fields.
    channel_partner_lead_id: Optional[str] = None
    channel_partner_id: Optional[str] = None
    channel_partner_name: Optional[str] = None
    channel_partner_code: Optional[str] = None
    channel_partner_status: Optional[str] = None
    channel_partner_details_json: Optional[dict] = None
    channel_partner_sync_status: Optional[str] = None
    channel_partner_last_synced_at: Optional[datetime] = None
    channel_partner_last_sync_error: Optional[str] = None
    channel_partner_pending_status: Optional[str] = None
    channel_partner_status_updated_at: Optional[datetime] = None
    channel_partner_sync_message: Optional[str] = None

    # QuoteTask Integration Mapping Fields
    quotetask_quotation_id: Optional[str] = None
    quotetask_quotation_number: Optional[str] = None
    quotetask_quotation_status: Optional[str] = None
    quotetask_quotation_amount: Optional[float] = None
    quotetask_quotation_url: Optional[str] = None
    quotetask_po_id: Optional[str] = None
    quotetask_po_number: Optional[str] = None
    quotetask_po_status: Optional[str] = None
    quotetask_synced_at: Optional[datetime] = None

    activities: List[LeadActivityOut] = []
    assignments: List[LeadAssignmentOut] = []
    enquiries: List[LeadEnquiryOut] = []

    class Config:
        from_attributes = True

class LegacyImportBatchAdoptRequest(BaseModel):
    """Adopt leads from an Excel upload made before batch tracking existed.

    This never deletes anything. It links the exact leads that the audit log
    says were created by the upload to a new ACTIVE batch, after which the
    normal revoke endpoint can remove them with all of its safety checks.
    """

    filename: str
    audit_log_id: Optional[int] = None
    expected_imported: int
    created_from: Optional[datetime] = None
    created_to: Optional[datetime] = None
    window_minutes: int = 60
    dry_run: bool = True
    confirm: bool = False


class ExcelImportBatchRevokeRequest(BaseModel):
    """Optional body for the Excel import revoke endpoint.

    The default remains a strict revoke that refuses to touch leads used by
    later CRM work. An administrator can explicitly preserve call history by
    detaching it from the deleted leads instead of deleting it.
    """

    preserve_call_logs: bool = False
    confirm: bool = False


class AutoAssignConfigBase(BaseModel):
    enabled: bool = True
    waiting_time_minutes: int = 60
    assignment_method: str = "LEAST_ASSIGNED"  # LEAST_ASSIGNED, ROUND_ROBIN, HIERARCHICAL
    eligible_roles: str = "SALES_EXECUTIVE,SALES_MANAGER"
    # Optional dedicated owner for every new WhatsApp / WhatsApp Ads lead.
    whatsapp_assignee_id: Optional[int] = None
    # Manager who receives Click-to-WhatsApp ad leads. Ad leads are never
    # auto-distributed to sales executives, even when this is empty.
    whatsapp_ads_assignee_id: Optional[int] = None
    working_hours_enabled: bool = False
    working_hours_start: str = "09:00"
    working_hours_end: str = "18:00"

class AutoAssignConfigOut(AutoAssignConfigBase):
    id: int
    whatsapp_assignee_name: Optional[str] = None
    whatsapp_ads_assignee_name: Optional[str] = None
    updated_at: datetime

    class Config:
        from_attributes = True

class AutoAssignConfigUpdate(AutoAssignConfigBase):
    pass
