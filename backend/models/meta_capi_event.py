"""Meta Conversions API (CAPI) tenant-scoped outbox model.

Meta Graph API delivery is deliberately decoupled from lead ingestion:

* Lead writes only append a hashed payload to ``meta_capi_events`` inside the
  same transaction. No network call is made while a lead transaction is open.
* A background sender (and the admin "Flush pending" action) delivers pending
  events one at a time and records safe diagnostics, retries and failures.
* ``event_id`` is unique, making hooks, re-inquiries and backfills idempotent.

The outbox deliberately has no foreign-key constraints to ``leads`` or
``whatsapp_ad_attributions`` so Meta event rows never block existing lead or
attribution deletion flows.
"""

import logging
from datetime import datetime

from sqlalchemy import (
    Column,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    event,
    inspect,
)

from database import Base
from models.lead import Lead
from models.tenant import TenantMixin

logger = logging.getLogger("meta_capi.model")

STATUS_PENDING = "PENDING"
STATUS_SENT = "SENT"
STATUS_FAILED = "FAILED"
STATUS_SKIPPED = "SKIPPED"
EVENT_STATUSES = (STATUS_PENDING, STATUS_SENT, STATUS_FAILED, STATUS_SKIPPED)

CHANNEL_LEAD_ADS = "LEAD_ADS"
CHANNEL_CTWA = "CTWA"


class MetaCapiEvent(TenantMixin, Base):
    """One queued Meta Conversions API event (hashed payload, no raw PII)."""

    __tablename__ = "meta_capi_events"
    __table_args__ = (
        Index("ix_meta_capi_events_status_next", "status", "next_attempt_at"),
        Index("ix_meta_capi_events_tenant_status", "tenant_id", "status"),
    )

    id = Column(Integer, primary_key=True, index=True)
    # Plain integers (no FK) so deleting a lead/attribution never fails or
    # cascades historical CAPI delivery diagnostics.
    lead_id = Column(Integer, nullable=True, index=True)
    attribution_id = Column(Integer, nullable=True, index=True)

    event_id = Column(String(191), unique=True, index=True, nullable=False)
    event_name = Column(String(100), nullable=False)
    event_stage = Column(String(50), nullable=False, index=True)
    channel = Column(String(30), nullable=False, index=True)
    action_source = Column(String(50), nullable=False, default="system_generated")

    status = Column(String(20), nullable=False, default=STATUS_PENDING, index=True)
    attempts = Column(Integer, nullable=False, default=0)
    next_attempt_at = Column(DateTime, nullable=True, index=True)
    payload_json = Column(Text, nullable=True)
    last_error = Column(Text, nullable=True)
    response_json = Column(Text, nullable=True)

    occurred_at = Column(DateTime, nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    updated_at = Column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )
    sent_at = Column(DateTime, nullable=True)


@event.listens_for(Lead, "after_insert")
def _lead_after_insert_capi(mapper, connection, target):
    try:
        from integrations.meta.capi_service import handle_lead_inserted_on_connection

        handle_lead_inserted_on_connection(connection, target)
    except Exception as exc:  # never break lead ingestion
        logger.debug("Meta CAPI insert hook skipped: %s", type(exc).__name__)


@event.listens_for(Lead, "before_update")
def _lead_before_update_capi(mapper, connection, target):
    try:
        state = inspect(target)
        history = state.attrs.status.history
        if not history.has_changes():
            return
        old_status = history.deleted[0] if history.deleted else None
        new_status = history.added[0] if history.added else target.status
        if (old_status or "") == (new_status or ""):
            return
        from integrations.meta.capi_service import (
            handle_lead_status_changed_on_connection,
        )

        handle_lead_status_changed_on_connection(
            connection, target, old_status, new_status
        )
    except Exception as exc:  # never break lead updates
        logger.debug("Meta CAPI update hook skipped: %s", type(exc).__name__)
