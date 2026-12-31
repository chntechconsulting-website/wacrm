"""Synchronisation, webhook processing and event polling for WA HRMS Onboarding.

Design rules
------------
* WA HRMS is the system of record for onboardings.
* Every local case stores the WA HRMS UUID plus a sanitised raw payload.
* Webhooks provide timely updates; polling recovers missed events using the
  documented ``nextAfter`` checkpoint.
* Webhook event IDs are unique in the database, so retries are idempotent.
* Out-of-order events never overwrite newer local state.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Tuple

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import SessionLocal
from integrations.wahrms_channel_partner.normalizers import (
    as_bool,
    as_int,
    as_json,
    as_text,
    extract_list,
    first_present,
    ist_iso,
    parse_datetime_ist,
    sanitise_payload,
    status_value,
)
from integrations.wahrms_onboarding.client import (
    OnboardingClient,
    OnboardingNotConfigured,
)
from integrations.wahrms_onboarding.config import (
    get_integration_row,
    load_effective_config,
)
from models.wahrms_onboarding import (
    WahrmsOnboardingCase,
    WahrmsOnboardingSyncCheckpoint,
    WahrmsOnboardingWebhookEvent,
    WahrmsOnboardingWebhookRejection,
)
from services.tenant_context import (
    ensure_tenant_scope,
    tenant_of,
    tenant_scope,
)
from utils.timezone import get_ist_now

logger = logging.getLogger("wacrm.wahrms_onboarding")

ONBOARDING_EVENTS = (
    "onboarding.created",
    "onboarding.updated",
    "onboarding.stage_changed",
    "onboarding.hold_changed",
    "ping",
)


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------
def _put(values: Dict[str, Any], key: str, value: Any) -> None:
    if value is None:
        return
    if isinstance(value, str) and not value.strip():
        return
    values[key] = value


def _first(raw: Dict[str, Any], *keys: str, default: Any = None) -> Any:
    return first_present(raw, list(keys), default=default)


def _sanitised(raw: Any) -> Any:
    return as_json(sanitise_payload(raw))


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _is_stale(
    existing_source_time: Optional[datetime], incoming_time: Optional[datetime]
) -> bool:
    return bool(
        existing_source_time
        and incoming_time
        and incoming_time < existing_source_time - timedelta(seconds=1)
    )


def _source_timestamp(
    raw: Dict[str, Any], fallback: Optional[datetime] = None
) -> Optional[datetime]:
    return (
        parse_datetime_ist(
            _first(raw, "updatedAt", "updated_at", "modifiedAt", "lastUpdatedAt")
        )
        or fallback
        or parse_datetime_ist(_first(raw, "createdAt", "created_at"))
    )


def _onboarding_id_of(raw: Any) -> Optional[str]:
    if not isinstance(raw, dict):
        return None
    return as_text(first_present(raw, ["id", "onboardingId", "onboarding_id"]))


def _event_onboarding_id(payload: Any) -> Optional[str]:
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if isinstance(data, dict):
        onboarding = data.get("onboarding")
        if isinstance(onboarding, dict):
            found = _onboarding_id_of(onboarding)
            if found:
                return found
        for key in ("onboardingId", "onboarding_id", "id"):
            found = as_text(data.get(key))
            if found:
                return found
    return None


# ---------------------------------------------------------------------------
# Mapping: onboardings
# ---------------------------------------------------------------------------
def _onboarding_values(raw: Dict[str, Any]) -> Dict[str, Any]:
    values: Dict[str, Any] = {}
    _put(values, "stage", status_value(_first(raw, "stage")))
    _put(
        values,
        "payment_status",
        status_value(_first(raw, "paymentStatus", "payment_status")),
    )
    hold_value = _first(raw, "onHold", "on_hold")
    if hold_value is not None:
        _put(values, "on_hold", as_bool(hold_value))
    _put(values, "source", status_value(_first(raw, "source")))
    _put(values, "company_name", as_text(_first(raw, "companyName", "company_name")))
    _put(values, "contact_name", as_text(_first(raw, "contactName", "contact_name")))
    _put(values, "contact_email", as_text(_first(raw, "contactEmail", "contact_email")))
    _put(values, "contact_phone", as_text(_first(raw, "contactPhone", "contact_phone")))
    _put(
        values,
        "requested_subdomain",
        as_text(_first(raw, "requestedSubdomain", "requested_subdomain", "subdomain")),
    )
    _put(values, "workspace_url", as_text(_first(raw, "workspaceUrl", "workspace_url")))
    _put(values, "plan_id", as_text(_first(raw, "planId", "plan_id")))
    _put(values, "billing_cycle", as_text(_first(raw, "billingCycle", "billing_cycle")))
    _put(values, "employee_count", as_int(_first(raw, "employeeCount", "employee_count")))
    _put(values, "service_type", as_text(_first(raw, "serviceType", "service_type")))
    _put(
        values,
        "sales_agent_name",
        as_text(_first(raw, "salesAgentName", "sales_agent_name")),
    )
    _put(values, "lead_ref", as_text(_first(raw, "leadRef", "lead_ref")))
    _put(values, "coupon_code", as_text(_first(raw, "couponCode", "coupon_code")))
    _put(values, "gstin", as_text(_first(raw, "gstin")))
    _put(values, "state_code", as_text(_first(raw, "stateCode", "state_code")))
    _put(values, "city", as_text(_first(raw, "city")))
    _put(values, "state", as_text(_first(raw, "state")))
    _put(values, "pincode", as_text(_first(raw, "pincode")))
    _put(values, "address_line1", as_text(_first(raw, "addressLine1", "address_line1")))
    _put(values, "address_line2", as_text(_first(raw, "addressLine2", "address_line2")))
    _put(values, "status", status_value(_first(raw, "status")))
    _put(values, "subtotal_paise", as_int(_first(raw, "subtotalPaise", "subtotal_paise")))
    _put(values, "discount_paise", as_int(_first(raw, "discountPaise", "discount_paise")))
    _put(values, "total_paise", as_int(_first(raw, "totalPaise", "total_paise")))
    _put(values, "trial_days", as_int(_first(raw, "trialDays", "trial_days")))
    _put(values, "invoice_number", as_text(_first(raw, "invoiceNumber", "invoice_number")))
    _put(
        values,
        "trial_started_at",
        parse_datetime_ist(_first(raw, "trialStartedAt", "trial_started_at")),
    )
    _put(
        values,
        "trial_ends_at",
        parse_datetime_ist(_first(raw, "trialEndsAt", "trial_ends_at")),
    )
    _put(
        values,
        "payment_link_sent_at",
        parse_datetime_ist(_first(raw, "paymentLinkSentAt", "payment_link_sent_at")),
    )
    _put(
        values,
        "payment_link_expires_at",
        parse_datetime_ist(
            _first(raw, "paymentLinkExpiresAt", "payment_link_expires_at")
        ),
    )
    _put(
        values,
        "form_sent_at",
        parse_datetime_ist(_first(raw, "formSentAt", "form_sent_at")),
    )
    _put(
        values,
        "form_uploaded_at",
        parse_datetime_ist(_first(raw, "formUploadedAt", "form_uploaded_at")),
    )
    _put(values, "paid_at", parse_datetime_ist(_first(raw, "paidAt", "paid_at")))
    _put(
        values,
        "completed_at",
        parse_datetime_ist(_first(raw, "completedAt", "completed_at")),
    )
    _put(
        values,
        "cancelled_at",
        parse_datetime_ist(_first(raw, "cancelledAt", "cancelled_at")),
    )
    _put(
        values,
        "organization_id",
        as_text(_first(raw, "organizationId", "organization_id")),
    )
    _put(values, "slug", as_text(_first(raw, "slug")))
    approvals = _first(raw, "approvals")
    if approvals is not None:
        values["approvals_json"] = _sanitised(approvals)
    timeline = _first(raw, "timeline")
    if timeline is not None:
        values["timeline_json"] = _sanitised(timeline)
    return values


def upsert_onboarding(
    db: Session,
    raw: Dict[str, Any],
    *,
    source_time: Optional[datetime] = None,
    commit: bool = False,
) -> Optional[WahrmsOnboardingCase]:
    if not isinstance(raw, dict):
        return None
    external_id = _onboarding_id_of(raw)
    if not external_id:
        return None

    values = _onboarding_values(raw)
    incoming_time = _source_timestamp(raw, fallback=source_time)
    row = (
        db.query(WahrmsOnboardingCase)
        .filter(WahrmsOnboardingCase.external_id == external_id)
        .first()
    )
    if row is None:
        row = WahrmsOnboardingCase(external_id=external_id, on_hold=False)
        db.add(row)
        db.flush()

    stale = _is_stale(row.source_updated_at, incoming_time)
    if not stale:
        for key, value in values.items():
            setattr(row, key, value)
        created_at = parse_datetime_ist(_first(raw, "createdAt", "created_at"))
        if created_at:
            row.source_created_at = created_at
        if incoming_time and (
            row.source_updated_at is None
            or incoming_time >= row.source_updated_at
        ):
            row.source_updated_at = incoming_time
            row.last_event_at = incoming_time
        existing_raw = row.raw_data if isinstance(row.raw_data, dict) else {}
        incoming_raw = _sanitised(raw)
        if isinstance(incoming_raw, dict):
            merged = dict(existing_raw)
            merged.update(incoming_raw)
            row.raw_data = merged
        else:
            row.raw_data = incoming_raw
    row.synced_at = get_ist_now()
    if commit:
        db.commit()
        db.refresh(row)
    return row


def sync_onboarding_list(db: Session, payload: Any) -> int:
    """Upsert every case from a GET / list payload into the local mirror."""
    cases = extract_list(payload, ["cases"])
    synced = 0
    for raw in cases:
        if isinstance(raw, dict) and upsert_onboarding(db, raw) is not None:
            synced += 1
    if synced or cases:
        db.commit()
    return synced


# ---------------------------------------------------------------------------
# Webhook verification / ingestion
# ---------------------------------------------------------------------------
def verify_webhook_signature(
    raw_body: bytes,
    signature_header: Optional[str],
    secret: Optional[str],
    *,
    tolerance_seconds: int = 300,
    now: Optional[float] = None,
) -> Tuple[bool, str]:
    """Verify ``WAHRMS-Signature: t=...,v1=...`` over the raw request bytes."""
    if not secret:
        return False, "webhook_secret_not_configured"
    if not signature_header:
        return False, "missing_signature"
    parts: Dict[str, str] = {}
    for piece in signature_header.split(","):
        if "=" not in piece:
            continue
        key, value = piece.split("=", 1)
        parts[key.strip()] = value.strip()
    try:
        timestamp = int(parts.get("t", "0"))
    except (TypeError, ValueError):
        return False, "invalid_timestamp"
    signature = parts.get("v1", "")
    if not timestamp or not signature:
        return False, "invalid_signature_header"
    current = now if now is not None else time.time()
    if abs(current - timestamp) > tolerance_seconds:
        return False, "timestamp_out_of_tolerance"

    expected = hmac.new(
        secret.encode("utf-8"),
        f"{timestamp}.".encode("utf-8") + raw_body,
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected, signature):
        return False, "signature_mismatch"
    return True, "ok"


def record_webhook_rejection(
    db: Session,
    *,
    reason: str,
    remote_ip: Optional[str] = None,
    signature_header: Optional[str] = None,
    raw_body: bytes = b"",
) -> None:
    try:
        ensure_tenant_scope(db)
        db.add(
            WahrmsOnboardingWebhookRejection(
                reason=reason[:120],
                remote_ip=(remote_ip or "")[:80] or None,
                signature_header=(signature_header or "")[:500] or None,
                body_sha256=hashlib.sha256(raw_body).hexdigest() if raw_body else None,
            )
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Could not record rejected WAHRMS onboarding webhook")


def _event_headers(headers: Dict[str, str]) -> Dict[str, str]:
    allowed = {
        "wahrms-event",
        "wahrms-event-id",
        "wahrms-delivery",
        "wahrms-signature",
        "content-type",
        "user-agent",
    }
    return {
        key: value
        for key, value in headers.items()
        if key.lower() in allowed
    }


def store_webhook_event(
    db: Session,
    *,
    event_id: str,
    event_type: str,
    payload: Dict[str, Any],
    headers: Dict[str, str],
    created_at: Optional[datetime] = None,
    source: str = "webhook",
    sequence: Optional[int] = None,
) -> Tuple[Optional[WahrmsOnboardingWebhookEvent], bool]:
    """Store once. Returns (row, duplicate)."""
    ensure_tenant_scope(db)
    existing = (
        db.query(WahrmsOnboardingWebhookEvent)
        .filter(WahrmsOnboardingWebhookEvent.event_id == event_id)
        .first()
    )
    if existing:
        return existing, True

    event = WahrmsOnboardingWebhookEvent(
        event_id=event_id[:191],
        delivery_id=(
            (headers.get("WAHRMS-Delivery") or headers.get("wahrms-delivery") or "")[:191]
            or None
        ),
        event_type=(event_type or "unknown")[:80],
        event_created_at=created_at or get_ist_now(),
        sequence=sequence,
        source=source,
        status="pending",
        onboarding_external_id=_event_onboarding_id(payload),
        payload=_json_dumps(_sanitised(payload)),
        headers_json=as_json(_event_headers(headers or {})),
    )
    db.add(event)
    try:
        db.commit()
        db.refresh(event)
        return event, False
    except IntegrityError:
        db.rollback()
        existing = (
            db.query(WahrmsOnboardingWebhookEvent)
            .filter(WahrmsOnboardingWebhookEvent.event_id == event_id)
            .first()
        )
        return existing, True


def mark_event(
    db: Session,
    event: WahrmsOnboardingWebhookEvent,
    status: str,
    error: Optional[str] = None,
) -> None:
    event.status = status
    event.error = (error or "")[:4000] or None
    event.processed_at = get_ist_now()
    db.commit()


def process_webhook_event(event_db_id: int) -> None:
    """Background processor for a stored webhook/poll event."""
    db = SessionLocal()
    try:
        event = (
            db.query(WahrmsOnboardingWebhookEvent)
            .filter(WahrmsOnboardingWebhookEvent.id == event_db_id)
            .first()
        )
        if not event or event.status == "processed":
            return
        with tenant_scope(db, tenant_of(event)):
            try:
                payload = json.loads(event.payload or "{}")
                status = apply_event(
                    db,
                    event_type=event.event_type,
                    payload=payload,
                    source_time=event.event_created_at,
                )
                mark_event(db, event, status)
            except Exception as exc:
                db.rollback()
                logger.exception("WAHRMS onboarding event processing failed")
                mark_event(db, event, "failed", str(exc))
    finally:
        db.close()


def apply_event(
    db: Session,
    *,
    event_type: str,
    payload: Dict[str, Any],
    source_time: Optional[datetime] = None,
) -> str:
    """Apply one event to the local onboarding mirror. Returns final status."""
    event_type = (event_type or "").lower()
    data = payload.get("data") if isinstance(payload, dict) else {}
    if not isinstance(data, dict):
        data = {}
    source_time = source_time or parse_datetime_ist(
        payload.get("createdAt") if isinstance(payload, dict) else None
    )

    if event_type == "ping":
        return "processed"

    if event_type not in {
        "onboarding.created",
        "onboarding.updated",
        "onboarding.stage_changed",
        "onboarding.hold_changed",
    }:
        return "ignored"

    onboarding_raw = first_present(data, ["onboarding"], default=None)
    row: Optional[WahrmsOnboardingCase] = None
    if isinstance(onboarding_raw, dict):
        raw_copy = dict(onboarding_raw)
        if event_type == "onboarding.stage_changed":
            stage = status_value(first_present(data, ["stage"]))
            if stage:
                raw_copy["stage"] = stage
        if event_type == "onboarding.hold_changed":
            hold = first_present(data, ["onHold", "on_hold"], default=None)
            if hold is not None:
                raw_copy["onHold"] = hold
        row = upsert_onboarding(db, raw_copy, source_time=source_time)
    else:
        onboarding_id = _event_onboarding_id(payload)
        if not onboarding_id:
            return "ignored"
        row = (
            db.query(WahrmsOnboardingCase)
            .filter(WahrmsOnboardingCase.external_id == onboarding_id)
            .first()
        )
        if row is None:
            return "ignored"
        if not _is_stale(row.source_updated_at, source_time):
            if event_type == "onboarding.stage_changed":
                stage = status_value(first_present(data, ["stage"]))
                if stage:
                    row.stage = stage
            if event_type == "onboarding.hold_changed":
                hold = first_present(data, ["onHold", "on_hold"], default=None)
                if hold is not None:
                    row.on_hold = bool(as_bool(hold))
            if source_time and (
                row.source_updated_at is None
                or source_time >= row.source_updated_at
            ):
                row.source_updated_at = source_time
                row.last_event_at = source_time
            row.synced_at = get_ist_now()

    if row is None:
        return "ignored"
    db.commit()
    return "processed"


# ---------------------------------------------------------------------------
# Polling
# ---------------------------------------------------------------------------
def get_checkpoint(
    db: Session, key: str = "events"
) -> WahrmsOnboardingSyncCheckpoint:
    checkpoint = (
        db.query(WahrmsOnboardingSyncCheckpoint)
        .filter(WahrmsOnboardingSyncCheckpoint.checkpoint_key == key)
        .first()
    )
    if checkpoint is None:
        checkpoint = WahrmsOnboardingSyncCheckpoint(checkpoint_key=key, last_after=0)
        db.add(checkpoint)
        try:
            db.commit()
            db.refresh(checkpoint)
        except IntegrityError:
            db.rollback()
            checkpoint = (
                db.query(WahrmsOnboardingSyncCheckpoint)
                .filter(WahrmsOnboardingSyncCheckpoint.checkpoint_key == key)
                .first()
            )
    return checkpoint


def poll_events_once(
    db: Session,
    client: OnboardingClient,
    *,
    batch_size: int = 500,
    max_batches: int = 10,
) -> Dict[str, Any]:
    ensure_tenant_scope(db)
    checkpoint = get_checkpoint(db, "events")
    checkpoint.last_attempt_at = get_ist_now()
    db.commit()

    after = int(checkpoint.last_after or 0)
    processed = 0
    duplicates = 0
    ignored = 0
    failed = 0
    batches = 0
    last_next = after

    try:
        for _ in range(max_batches):
            batches += 1
            payload = client.list_events(after=after, limit=min(batch_size, 500))
            events = extract_list(payload, ["events"])
            next_after = first_present(payload, ["nextAfter", "next_after"], default=None)
            has_more = as_bool(first_present(payload, ["hasMore", "has_more"], default=None))

            for raw in events:
                if not isinstance(raw, dict):
                    continue
                event_id = as_text(first_present(raw, ["id", "eventId"]))
                if not event_id:
                    continue
                event_type = as_text(first_present(raw, ["type"])) or "unknown"
                created_at = parse_datetime_ist(
                    first_present(raw, ["createdAt", "created_at"])
                )
                sequence = as_int(first_present(raw, ["seq", "sequence"]))
                event, duplicate = store_webhook_event(
                    db,
                    event_id=event_id,
                    event_type=event_type,
                    payload=raw,
                    headers={},
                    created_at=created_at,
                    source="poll",
                    sequence=sequence,
                )
                if duplicate:
                    duplicates += 1
                    if event and event.status == "pending":
                        try:
                            status = apply_event(
                                db,
                                event_type=event.event_type,
                                payload=json.loads(event.payload or "{}"),
                                source_time=event.event_created_at,
                            )
                            mark_event(db, event, status)
                            processed += 1
                        except Exception:
                            db.rollback()
                            failed += 1
                    continue
                if not event:
                    continue
                try:
                    status = apply_event(
                        db,
                        event_type=event.event_type,
                        payload=raw,
                        source_time=event.event_created_at,
                    )
                    mark_event(db, event, status)
                    processed += 1
                    if status == "ignored":
                        ignored += 1
                except Exception as exc:
                    db.rollback()
                    mark_event(db, event, "failed", str(exc))
                    failed += 1

            if next_after is not None:
                try:
                    after = int(next_after)
                    last_next = after
                except (TypeError, ValueError):
                    pass
            elif events:
                seq_values = [
                    as_int(first_present(raw, ["seq"]))
                    for raw in events
                    if isinstance(raw, dict)
                ]
                seq_values = [value for value in seq_values if value is not None]
                if seq_values:
                    after = max(seq_values)
                    last_next = after

            if not events or not has_more:
                break

        checkpoint = get_checkpoint(db, "events")
        checkpoint.last_after = last_next
        checkpoint.last_success_at = get_ist_now()
        checkpoint.last_error = None
        integration = get_integration_row(db)
        integration.last_event_poll_at = get_ist_now()
        integration.last_event_poll_error = None
        db.commit()
    except Exception as exc:
        db.rollback()
        checkpoint = get_checkpoint(db, "events")
        checkpoint.last_error = str(exc)[:4000]
        checkpoint.last_attempt_at = get_ist_now()
        integration = get_integration_row(db)
        integration.last_event_poll_at = get_ist_now()
        integration.last_event_poll_error = str(exc)[:4000]
        db.commit()
        raise

    return {
        "after": last_next,
        "batches": batches,
        "processed": processed,
        "duplicates": duplicates,
        "ignored": ignored,
        "failed": failed,
    }


# ---------------------------------------------------------------------------
# Scheduler / status
# ---------------------------------------------------------------------------
def run_event_poll() -> Optional[Dict[str, Any]]:
    db = SessionLocal()
    try:
        ensure_tenant_scope(db)
        config = load_effective_config(db)
        if not config.configured:
            return None
        with OnboardingClient(config) as client:
            return poll_events_once(db, client)
    except OnboardingNotConfigured:
        return None
    except Exception as exc:
        logger.warning("WAHRMS Onboarding event poll failed: %s", exc)
        return None
    finally:
        db.close()


async def start_wahrms_onboarding_scheduler(interval_seconds: int = 300) -> None:
    """Poll the onboarding event log for recovery; webhooks stay primary."""
    if interval_seconds <= 0:
        return
    await asyncio.sleep(20)
    while True:
        await asyncio.sleep(max(60, interval_seconds))
        try:
            await asyncio.to_thread(run_event_poll)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("WAHRMS Onboarding scheduled event poll failed: %s", exc)


def checkpoint_snapshot(db: Session) -> Dict[str, Any]:
    checkpoint = get_checkpoint(db, "events")
    return {
        "lastProcessedCheckpoint": int(checkpoint.last_after or 0),
        "lastSuccessfulPollAt": ist_iso(checkpoint.last_success_at),
        "lastPollAttemptAt": ist_iso(checkpoint.last_attempt_at),
        "lastPollError": checkpoint.last_error,
    }
