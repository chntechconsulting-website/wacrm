"""Business Development (BD) access grants.

BD is an independent department. A BD employee or BD Manager is identified by
their normal ``User``/``Employee`` role and department. The one exception is a
company Admin who is explicitly granted access to the BD department (for
example the BD head who also holds the Admin role).

The grant is stored against the numeric ``users.id``. Usernames are only kept
as an audit snapshot and for one-time provisioning from configuration; every
runtime authorization decision uses the user ID.
"""

from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import relationship

from database import Base
from models.tenant import TenantMixin


class BdAccessGrant(TenantMixin, Base):
    __tablename__ = "bd_access_grants"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        unique=True,
        index=True,
        nullable=False,
    )
    # Snapshot only. Authorization never compares this value.
    username = Column(String(100), nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    granted_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    note = Column(String(255), nullable=True)

    user = relationship("User")
