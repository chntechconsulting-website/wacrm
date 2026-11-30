"""Append-only platform subscription history helpers.

The current ``platform_subscriptions`` row is mutable. Every commercial event
is also written here so plan changes, cancellations and payment linkage survive
later edits. Callers commit the surrounding transaction; this module only
flushes.
"""

import json
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from models.platform import PlatformSubscription, PlatformSubscriptionHistory


def log_subscription_history(
    db: Session,
    subscription: PlatformSubscription,
    event: str,
    *,
    from_status: Optional[str] = None,
    to_status: Optional[str] = None,
    from_plan_id: Optional[int] = None,
    to_plan_id: Optional[int] = None,
    amount: Optional[float] = None,
    currency: Optional[str] = None,
    effective_at: Optional[datetime] = None,
    details: Optional[Dict[str, Any]] = None,
    actor_id: Optional[int] = None,
    actor_username: Optional[str] = None,
) -> PlatformSubscriptionHistory:
    row = PlatformSubscriptionHistory(
        subscription_id=subscription.id,
        company_id=subscription.company_id,
        plan_id=subscription.plan_id,
        event=(event or "UPDATED").strip().upper()[:50],
        from_status=from_status,
        to_status=to_status if to_status is not None else subscription.status,
        from_plan_id=from_plan_id,
        to_plan_id=to_plan_id if to_plan_id is not None else subscription.plan_id,
        amount=amount,
        currency=currency or subscription.currency,
        effective_at=effective_at or datetime.utcnow(),
        details=json.dumps(details, default=str) if details else None,
        actor_id=actor_id,
        actor_username=(actor_username or "")[:100] or None,
    )
    db.add(row)
    db.flush()
    return row
