"""Internal team chat persistence.

Every table is tenant-owned through ``TenantMixin``. Chat authorization is
derived from the existing Employee department/reporting hierarchy and the
``teams`` registry; no employee or team record is duplicated here.

The tables are additive: they never alter leads, sales, support, finance,
telephony or channel-partner data.
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)

from database import Base
from models.tenant import TenantMixin


class ChatChannel(TenantMixin, Base):
    """A private department, registered team or one-to-one conversation."""

    __tablename__ = "chat_channels"
    __table_args__ = (
        # The generated key is stable across restarts so the startup sync can
        # find a channel instead of creating a duplicate.
        UniqueConstraint(
            "tenant_id",
            "auto_key",
            name="uq_chat_channels_tenant_auto_key",
        ),
        Index(
            "ix_chat_channels_tenant_type",
            "tenant_id",
            "channel_type",
        ),
        Index(
            "ix_chat_channels_tenant_department",
            "tenant_id",
            "department",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(150), nullable=False)
    auto_key = Column(String(160), nullable=False)
    # DEPARTMENT, TEAM, DIRECT
    channel_type = Column(String(20), default="TEAM", nullable=False)
    department = Column(String(50), nullable=True, index=True)
    team_id = Column(
        Integer,
        ForeignKey("teams.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    manager_employee_id = Column(
        Integer,
        ForeignKey("employees.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    description = Column(Text, nullable=True)
    is_private = Column(Boolean, default=True, nullable=False)
    is_archived = Column(Boolean, default=False, nullable=False)
    created_by_employee_id = Column(
        Integer,
        ForeignKey("employees.id", ondelete="SET NULL"),
        nullable=True,
    )
    last_message_at = Column(DateTime, nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )


class ChatChannelMember(TenantMixin, Base):
    """Authoritative membership row for one employee in one channel."""

    __tablename__ = "chat_channel_members"
    __table_args__ = (
        UniqueConstraint(
            "channel_id",
            "employee_id",
            name="uq_chat_channel_members_channel_employee",
        ),
        Index(
            "ix_chat_channel_members_employee_channel",
            "employee_id",
            "channel_id",
        ),
        Index(
            "ix_chat_channel_members_tenant_employee",
            "tenant_id",
            "employee_id",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    channel_id = Column(
        Integer,
        ForeignKey("chat_channels.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    employee_id = Column(
        Integer,
        ForeignKey("employees.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    member_role = Column(String(20), default="MEMBER", nullable=False)
    # AUTO membership is re-derived from the CRM hierarchy. MANUAL is reserved
    # for an explicit future invite and is never created automatically.
    source = Column(String(20), default="AUTO", nullable=False)
    is_muted = Column(Boolean, default=False, nullable=False)
    last_read_message_id = Column(Integer, nullable=True)
    last_seen_at = Column(DateTime, nullable=True)
    joined_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )


class ChatMessage(TenantMixin, Base):
    __tablename__ = "chat_messages"
    __table_args__ = (
        Index(
            "ix_chat_messages_channel_created",
            "channel_id",
            "created_at",
        ),
        Index(
            "ix_chat_messages_tenant_channel_created",
            "tenant_id",
            "channel_id",
            "created_at",
        ),
        Index(
            "ix_chat_messages_tenant_sender",
            "tenant_id",
            "sender_employee_id",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    channel_id = Column(
        Integer,
        ForeignKey("chat_channels.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sender_employee_id = Column(
        Integer,
        ForeignKey("employees.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    sender_user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    # TEXT, IMAGE, FILE, SYSTEM
    message_type = Column(String(20), default="TEXT", nullable=False)
    body = Column(Text, nullable=True)
    reply_to_message_id = Column(Integer, nullable=True, index=True)
    is_edited = Column(Boolean, default=False, nullable=False)
    edited_at = Column(DateTime, nullable=True)
    is_deleted = Column(Boolean, default=False, nullable=False)
    deleted_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )


class ChatMessageAttachment(TenantMixin, Base):
    __tablename__ = "chat_message_attachments"
    __table_args__ = (
        Index(
            "ix_chat_attachments_channel_message",
            "channel_id",
            "message_id",
        ),
        Index(
            "ix_chat_attachments_tenant_uploader",
            "tenant_id",
            "uploaded_by_employee_id",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    channel_id = Column(
        Integer,
        ForeignKey("chat_channels.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    message_id = Column(
        Integer,
        ForeignKey("chat_messages.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    uploaded_by_employee_id = Column(
        Integer,
        ForeignKey("employees.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    original_name = Column(String(255), nullable=False)
    stored_path = Column(String(500), nullable=False)
    mime_type = Column(String(150), nullable=True)
    file_size = Column(BigInteger, default=0, nullable=False)
    attachment_type = Column(String(20), default="FILE", nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class ChatPinnedMessage(TenantMixin, Base):
    __tablename__ = "chat_pinned_messages"
    __table_args__ = (
        UniqueConstraint(
            "channel_id",
            "message_id",
            name="uq_chat_pinned_channel_message",
        ),
        Index(
            "ix_chat_pinned_tenant_channel",
            "tenant_id",
            "channel_id",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    channel_id = Column(
        Integer,
        ForeignKey("chat_channels.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    message_id = Column(
        Integer,
        ForeignKey("chat_messages.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    pinned_by_employee_id = Column(
        Integer,
        ForeignKey("employees.id", ondelete="SET NULL"),
        nullable=True,
    )
    pinned_by_user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    note = Column(String(255), nullable=True)
    pinned_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class ChatReadReceipt(TenantMixin, Base):
    """One row per employee/channel with the highest message they have read.

    This is the read-receipt source of truth and also powers unread counts
    without writing a row for every message every employee has ever read.
    """

    __tablename__ = "chat_read_receipts"
    __table_args__ = (
        UniqueConstraint(
            "channel_id",
            "employee_id",
            name="uq_chat_read_receipts_channel_employee",
        ),
        Index(
            "ix_chat_read_receipts_tenant_channel",
            "tenant_id",
            "channel_id",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    channel_id = Column(
        Integer,
        ForeignKey("chat_channels.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    employee_id = Column(
        Integer,
        ForeignKey("employees.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    last_read_message_id = Column(Integer, nullable=True)
    read_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class ChatMessageMention(TenantMixin, Base):
    __tablename__ = "chat_message_mentions"
    __table_args__ = (
        UniqueConstraint(
            "message_id",
            "mentioned_employee_id",
            name="uq_chat_mentions_message_employee",
        ),
        Index(
            "ix_chat_mentions_tenant_employee",
            "tenant_id",
            "mentioned_employee_id",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    message_id = Column(
        Integer,
        ForeignKey("chat_messages.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    channel_id = Column(
        Integer,
        ForeignKey("chat_channels.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    mentioned_employee_id = Column(
        Integer,
        ForeignKey("employees.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class ChatNotification(TenantMixin, Base):
    """Internal-chat notification, intentionally separate from CRM alerts."""

    __tablename__ = "chat_notifications"
    __table_args__ = (
        Index(
            "ix_chat_notifications_user_unread",
            "user_id",
            "is_read",
            "created_at",
        ),
        Index(
            "ix_chat_notifications_tenant_user",
            "tenant_id",
            "user_id",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    employee_id = Column(
        Integer,
        ForeignKey("employees.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    channel_id = Column(
        Integer,
        ForeignKey("chat_channels.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    message_id = Column(
        Integer,
        ForeignKey("chat_messages.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    notification_type = Column(String(20), default="MESSAGE", nullable=False)
    sender_employee_id = Column(Integer, nullable=True)
    sender_name = Column(String(120), nullable=False)
    team_name = Column(String(150), nullable=False)
    preview = Column(String(300), nullable=False)
    is_read = Column(Boolean, default=False, nullable=False)
    popup_delivered_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
