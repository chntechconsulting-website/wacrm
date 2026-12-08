"""Per-user two-factor authentication and login throttle state.

These tables are additive. They are created by ``Base.metadata.create_all`` on
startup, so deploying the feature does not require altering the existing
``users`` table on a live database.
"""

from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text

from database import Base


class UserTwoFactor(Base):
    __tablename__ = "user_two_factor"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        unique=True,
        index=True,
        nullable=False,
    )
    # Fernet ciphertext derived from SECRET_KEY. Never store the base32 secret.
    secret_encrypted = Column(String(512), nullable=False)
    enabled = Column(Boolean, nullable=False, default=False)
    # JSON array of SHA-256 hashes for one-time recovery codes. The codes are
    # 64-bit random values, so a fast hash is appropriate.
    recovery_codes = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )
    confirmed_at = Column(DateTime, nullable=True)


class LoginThrottle(Base):
    __tablename__ = "login_throttle"

    id = Column(Integer, primary_key=True, index=True)
    # ``user:<lowercased login>`` or ``ip:<client address>``.
    identifier = Column(String(255), unique=True, index=True, nullable=False)
    failed_attempts = Column(Integer, nullable=False, default=0)
    locked_until = Column(DateTime, nullable=True)
    last_attempt_at = Column(DateTime, nullable=True)
    updated_at = Column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )
