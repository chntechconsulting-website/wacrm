from sqlalchemy import Column, Integer, String, Text, Boolean, DateTime, ForeignKey, Index, JSON
from sqlalchemy.orm import relationship
from datetime import datetime
from database import Base
from models.tenant import TenantMixin

class Notification(TenantMixin, Base):
    __tablename__ = "notifications"
    __table_args__ = (
        Index(
            "ix_notifications_user_type_entity",
            "user_id",
            "notification_type",
            "entity_type",
            "entity_id",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    title = Column(String(150), nullable=False)
    message = Column(Text, nullable=False)
    notification_type = Column(String(50), default="GENERAL", nullable=False)
    link_url = Column(String(255), nullable=True)
    # Optional CRM entity attribution. Follow-up reminders use this to guarantee
    # one notification per follow-up per recipient, even when two follow-ups
    # share the same lead/title.
    entity_type = Column(String(50), nullable=True)
    entity_id = Column(Integer, nullable=True)
    # Immutable snapshot for popup-style notifications. Lead assignment
    # popups read the lead/assigner details captured at assignment time so a
    # later lead edit cannot change what the assignee was told.
    event_data = Column(JSON, nullable=True)
    # One-time popup delivery. This is intentionally separate from is_read:
    # dismissing a popup must not mark the notification read in the centre.
    popup_delivered_at = Column(DateTime, nullable=True)
    is_read = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    user = relationship("User")
