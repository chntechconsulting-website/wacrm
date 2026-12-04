from sqlalchemy import Column, Integer, String, Text, DateTime, ForeignKey, Index
from sqlalchemy.orm import relationship
from datetime import datetime
from database import Base
from models.tenant import TenantMixin
from utils.timezone import iso_utc

class LeadActivity(TenantMixin, Base):
    __tablename__ = "lead_activities"
    __table_args__ = (
        Index("ix_lead_activities_lead_created", "lead_id", "created_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=True)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=True)
    employee_id = Column(Integer, ForeignKey("employees.id"), nullable=True)
    performed_by = Column(Integer, ForeignKey("employees.id"), nullable=True)
    activity_type = Column(String(50), nullable=False)  # CREATED, ASSIGNED, ASSIGNMENT_CHANGED, STATUS_CHANGED, NOTE_ADDED, FOLLOW_UP_CREATED, CONVERTED, LOST, CALL, FOLLOWUP, WHATSAPP
    related_entity_type = Column(String(50), nullable=True)  # LEAD, CUSTOMER, CALL, FOLLOWUP, WHATSAPP, EMPLOYEE
    related_entity_id = Column(Integer, nullable=True)
    # Immutable department snapshot written at insert time. It is never
    # re-derived from the lead's current assignee, so a Sales -> Support
    # handover cannot transfer historical Sales notes to Support.
    department = Column(String(30), nullable=True, index=True)
    description = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    lead = relationship("Lead", back_populates="activities", foreign_keys=[lead_id])
    customer = relationship("Customer", foreign_keys=[customer_id])
    employee = relationship("Employee", foreign_keys=[employee_id])
    performed_by_employee = relationship("Employee", foreign_keys=[performed_by])

    def to_dict(self):
        emp_name = None
        if self.performed_by_employee:
            emp_name = self.performed_by_employee.name
        elif self.employee:
            emp_name = self.employee.name

        lead_name_str = None
        if self.lead:
            lead_name_str = self.lead.name

        return {
            "activity_id": self.id,
            "id": self.id,
            "activity_type": self.activity_type,
            "lead_id": self.lead_id,
            "customer_id": self.customer_id,
            "employee_id": self.employee_id or self.performed_by,
            "created_by": self.performed_by,
            "created_by_name": emp_name,
            "lead_name": lead_name_str,
            "related_entity_type": self.related_entity_type or ("LEAD" if self.lead_id else "CUSTOMER" if self.customer_id else "EMPLOYEE" if self.employee_id else "SYSTEM"),
            "related_entity_id": self.related_entity_id or self.lead_id or self.customer_id or self.employee_id,
            "department": self.department,
            "description": self.description,
            "created_at": iso_utc(self.created_at)
        }
