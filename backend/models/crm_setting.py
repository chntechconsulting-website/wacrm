from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from datetime import datetime

from database import Base
from models.tenant import TenantMixin


class CrmSetting(TenantMixin, Base):
    """Tenant-scoped key/value store for CRM organisation preferences.

    Values are stored as JSON text so strings, booleans and numbers round-trip
    without losing their type. Secret provider credentials deliberately do NOT
    live here; those are owned by the Integration Hub and its encrypted/merged
    configuration flow.
    """

    __tablename__ = "crm_settings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "key", name="uq_crm_settings_tenant_key"),
    )

    id = Column(Integer, primary_key=True, index=True)
    key = Column(String(100), nullable=False, index=True)
    value_json = Column(Text, nullable=True)
    updated_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )
