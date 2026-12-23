from pydantic import BaseModel, EmailStr, field_serializer
from typing import Optional, List
from datetime import datetime

from utils.timezone import iso_utc

class UserCreateRequest(BaseModel):
    name: str
    phone: Optional[str] = None
    username: str
    email: str
    password: str
    department: str  # NEW REQUIRED FIELD: Department before Role
    role: str = "SALES_EXECUTIVE"
    reporting_manager_id: Optional[int] = None
    manager_id: Optional[int] = None  # Backward-compatibility alias
    status: str = "ACTIVE"

class UserUpdateRequest(BaseModel):
    name: Optional[str] = None
    username: Optional[str] = None
    email: Optional[str] = None
    role: Optional[str] = None
    department: Optional[str] = None
    reporting_manager_id: Optional[int] = None
    manager_id: Optional[int] = None  # Backward-compatibility alias
    status: Optional[str] = None  # ACTIVE, INACTIVE
    phone: Optional[str] = None
    password: Optional[str] = None

class ReassignReportsRequest(BaseModel):
    new_manager_id: int

class PasswordResetRequest(BaseModel):
    new_password: str

class UserDetailOut(BaseModel):
    id: int
    employee_id: Optional[int] = None
    name: str
    email: str
    username: str
    role: str
    department: Optional[str] = None
    reporting_manager_id: Optional[int] = None
    reporting_manager_name: Optional[str] = None
    reporting_manager_role: Optional[str] = None
    manager_id: Optional[int] = None
    manager_name: Optional[str] = None
    reporting_to_employee_id: Optional[int] = None
    reporting_to_name: Optional[str] = None
    reporting_to_role: Optional[str] = None
    sales_lead_id: Optional[int] = None
    sales_lead_name: Optional[str] = None
    direct_reports_count: int = 0
    status: str
    is_active: bool
    phone: Optional[str] = None
    created_at: datetime
    last_login: Optional[datetime] = None

    class Config:
        from_attributes = True

class AuditLogOut(BaseModel):
    id: int
    user_id: Optional[int] = None
    username: Optional[str] = None
    action: str
    entity_type: Optional[str] = None
    entity_id: Optional[str] = None
    ip_address: Optional[str] = None
    details: Optional[str] = None
    created_at: datetime

    @field_serializer("created_at")
    def serialize_created_at(self, value: datetime) -> str:
        # AuditLog.created_at is naive UTC. Make that explicit so browsers do
        # not parse it as local time.
        return iso_utc(value) or ""

    class Config:
        from_attributes = True
