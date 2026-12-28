"""Meta Conversions API outbox, delivery, retry, test, flush and backfill logic.

Design constraints:

* No network call is ever made inside a lead write transaction. Lead hooks
  append a hashed event to ``meta_capi_events`` on the same DB connection.
* Each event is sent individually (Meta discards an entire batch on one bad
  event) using the tenant's own Dataset/Pixel ID and access token. The token is
  never written to logs, outbox rows or API responses.
* Events older than Meta's 7-day window are marked SKIPPED and are never sent
  with a falsified timestamp.
* A non-legacy tenant never reads another tenant's Meta configuration or the
  legacy environment credentials.
"""

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, Dict, Optional, Tuple

import httpx
from sqlalchemy import func, or_, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from config import settings
from database import SessionLocal
from models.lead import Lead
from models.meta_capi_event import (
    CHANNEL_CTWA,
    CHANNEL_LEAD_ADS,
    EVENT_STATUSES,
    MetaCapiEvent,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_SENT,
    STATUS_SKIPPED,
)
from models.meta_page import MetaPage
from models.whatsapp_ad_lead import WhatsAppAdAttribution
from services.tenant_context import (
    distinct_tenant_ids,
    get_session_tenant,
    tenant_scope,
)
from utils.timezone import get_ist_now

from .capi_config import (
    DEFAULT_CTWA_EVENTS,
    DEFAULT_NATIVE_EVENTS,
    effective_tenant_id,
    get_capi_config,
    load_meta_config_data,
    load_meta_config_data_from_connection,
    mask_capi_token,
    parse_capi_config,
)
from .capi_payload import (
    INITIAL_EVENT_STAGE,
    as_utc_naive,
    build_ctwa_payload,
    build_native_payload,
    ctwa_event_id,
    epoch_from_utc_naive,
    fit_event_id,
    is_valid_leadgen_id,
    ist_to_utc_naive,
    native_initial_event_id,
    native_status_event_id,
    normalize_channel_source,
    normalize_stage_for_status,
    resolve_event_name,
    test_event_id,
    utc_naive_to_ist_naive,
    utc_now,
)

logger = logging.getLogger("meta_capi")

WINDOW_DAYS = 7
MAX_ATTEMPTS = 5
SCHEDULER_INTERVAL_SECONDS = 30
DEFAULT_FLUSH_LIMIT = 20
MAX_FLUSH_LIMIT = 100
DEFAULT_BACKFILL_LIMIT = 200
MAX_BACKFILL_LIMIT = 1000
MAX_BACKFILL_SCAN = 5000

NATIVE_SOURCE_VALUES = ("META", "META ADS", "META_ADS")
CTWA_SOURCE_VALUES = ("WHATSAPP_ADS", "WHATSAPP ADS", "WHATSAPP AD", "CTWA")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _tenant_clause(model, tenant_id: str):
    return func.coalesce(model.tenant_id, settings.LEGACY_TENANT_ID) == tenant_id


def _tenant_for_lead(lead: Any, db: Optional[Session] = None) -> str:
    tenant_id = getattr(lead, "tenant_id", None)
    if tenant_id:
        return str(tenant_id)
    if db is not None:
        session_tenant = get_session_tenant(db)
        if session_tenant:
            return session_tenant
    return settings.LEGACY_TENANT_ID


def _json_dumps_safe(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _json_loads_safe(raw: Any) -> Any:
    if not raw:
        return None
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _sanitize_text(value: Any, token: Optional[str] = None) -> str:
    """Remove tokens and query-string credentials from diagnostic text."""
    result = str(value or "")
    if token:
        result = result.replace(str(token), "[redacted]")
    result = re.sub(
        r"(?i)access_token\s*=\s*[^&\s\"'<>]+",
        "access_token=[redacted]",
        result,
    )
    result = re.sub(
        r"(?i)(\"access_token\"\s*:\s*\")[^\"]*(\")",
        r"\1[redacted]\2",
        result,
    )
    return result


def _truncate(value: Any, limit: int = 1000) -> str:
    return str(value or "")[:limit]


def _retry_delay_seconds(attempts: int) -> int:
    attempts = max(1, int(attempts or 1))
    return min(3600, 60 * (2 ** (attempts - 1)))


def _event_row_values(
    *,
    tenant_id: str,
    lead_id: Optional[int],
    attribution_id: Optional[int],
    event_id: str,
    event_name: str,
    event_stage: str,
    channel: str,
    action_source: str,
    payload: Dict[str, Any],
    occurred_at_utc: datetime,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    now = now_utc or utc_now()
    occurred = as_utc_naive(occurred_at_utc) or now
    return {
        "tenant_id": tenant_id,
        "lead_id": lead_id,
        "attribution_id": attribution_id,
        "event_id": fit_event_id(event_id),
        "event_name": event_name,
        "event_stage": event_stage,
        "channel": channel,
        "action_source": action_source,
        "status": STATUS_PENDING,
        "attempts": 0,
        "next_attempt_at": now,
        "payload_json": _json_dumps_safe(payload),
        "last_error": None,
        "response_json": None,
        "occurred_at": occurred,
        "created_at": now,
        "updated_at": now,
        "sent_at": None,
    }


def _insert_event_row_connection(connection, values: Dict[str, Any]) -> bool:
    """Insert an outbox row on a raw connection using the DB's ignore-duplicate syntax."""
    table = MetaCapiEvent.__table__
    dialect = connection.dialect.name
    try:
        if dialect == "sqlite":
            from sqlalchemy.dialects.sqlite import insert as sqlite_insert

            stmt = (
                sqlite_insert(table)
                .values(**values)
                .on_conflict_do_nothing(index_elements=["event_id"])
            )
        elif dialect in ("mysql", "mariadb"):
            stmt = table.insert().prefix_with("IGNORE").values(**values)
        else:
            exists = connection.execute(
                table.select().with_only_columns(table.c.id).where(
                    table.c.event_id == values["event_id"]
                )
            ).first()
            if exists:
                return False
            stmt = table.insert().values(**values)
        result = connection.execute(stmt)
        return bool(getattr(result, "rowcount", 1))
    except Exception as exc:
        logger.debug("Meta CAPI outbox insert skipped: %s", type(exc).__name__)
        return False


def _enqueue_event_orm(
    db: Session,
    values: Dict[str, Any],
    *,
    commit: bool = False,
) -> Tuple[Optional[MetaCapiEvent], bool]:
    """Persist an outbox row through the ORM, deduplicating by event_id."""
    event_id = values["event_id"]
    existing = (
        db.query(MetaCapiEvent)
        .filter(MetaCapiEvent.event_id == event_id)
        .first()
    )
    if existing is not None:
        return existing, False

    event = MetaCapiEvent(**values)
    if commit:
        try:
            db.add(event)
            db.flush()
            db.commit()
            return event, True
        except IntegrityError:
            db.rollback()
            existing = (
                db.query(MetaCapiEvent)
                .filter(MetaCapiEvent.event_id == event_id)
                .first()
            )
            return existing, False
        except Exception as exc:
            db.rollback()
            logger.warning("Meta CAPI event enqueue failed: %s", type(exc).__name__)
            return None, False

    try:
        with db.begin_nested():
            db.add(event)
            db.flush()
        return event, True
    except IntegrityError:
        existing = (
            db.query(MetaCapiEvent)
            .filter(MetaCapiEvent.event_id == event_id)
            .first()
        )
        return existing, False
    except Exception as exc:
        logger.warning("Meta CAPI event enqueue failed: %s", type(exc).__name__)
        try:
            existing = (
                db.query(MetaCapiEvent)
                .filter(MetaCapiEvent.event_id == event_id)
                .first()
            )
        except Exception:
            existing = None
        return existing, False


def _resolve_meta_page_id(db: Session, tenant_id: str) -> Optional[str]:
    try:
        data = load_meta_config_data(db, tenant_id)
        configured = str(data.get("page_id") or "").strip()
        if configured:
            return configured
        row = (
            db.query(MetaPage)
            .filter(_tenant_clause(MetaPage, tenant_id))
            .order_by(MetaPage.id.asc())
            .first()
        )
        if row and row.page_id:
            return str(row.page_id).strip()
    except Exception:
        return None
    return None


def _resolve_meta_page_id_on_connection(
    connection, tenant_id: str, meta_data: Optional[Dict[str, Any]] = None
) -> Optional[str]:
    configured = str((meta_data or {}).get("page_id") or "").strip()
    if configured:
        return configured
    try:
        row = connection.execute(
            text(
                "SELECT page_id FROM meta_pages "
                "WHERE COALESCE(tenant_id, :legacy_tenant) = :tenant_id "
                "AND page_id IS NOT NULL AND page_id != '' "
                "ORDER BY id ASC LIMIT 1"
            ),
            {
                "legacy_tenant": settings.LEGACY_TENANT_ID,
                "tenant_id": tenant_id,
            },
        ).first()
        if row and row[0]:
            return str(row[0]).strip()
    except Exception:
        return None
    return None


# ---------------------------------------------------------------------------
# Explicit enqueue hooks (called from ingestion services with a DB session)
# ---------------------------------------------------------------------------


def enqueue_native_initial_for_lead(
    db: Session,
    lead: Lead,
    *,
    leadgen_id: Optional[str] = None,
    occurred_at: Optional[datetime] = None,
    commit: bool = False,
) -> Optional[MetaCapiEvent]:
    """Queue the initial native Lead Ads event for a lead.

    ``leadgen_id`` lets MetaLeadService enqueue an incoming re-inquiry using
    the new leadgen ID even when the existing lead keeps its older
    ``meta_lead_id``. Event IDs are keyed by leadgen ID so the insert hook and
    this explicit call always dedupe to one row.
    """
    try:
        tenant_id = _tenant_for_lead(lead, db)
        cfg = get_capi_config(db, tenant_id)
        if not cfg["enabled"]:
            return None
        raw_leadgen = str(
            leadgen_id
            if leadgen_id is not None
            else (getattr(lead, "meta_lead_id", None) or "")
        ).strip()
        if not is_valid_leadgen_id(raw_leadgen):
            return None
        event_name = resolve_event_name(
            cfg["event_names"], "native", INITIAL_EVENT_STAGE
        )
        if not event_name:
            return None
        source_ist = (
            occurred_at
            or getattr(lead, "latest_enquiry_date", None)
            or getattr(lead, "created_at", None)
            or get_ist_now()
        )
        occurred_utc = ist_to_utc_naive(source_ist)
        event_time = epoch_from_utc_naive(occurred_utc)
        event_id = native_initial_event_id(tenant_id, raw_leadgen, lead.id)
        payload = build_native_payload(
            lead,
            event_name=event_name,
            event_id=event_id,
            event_time=event_time,
            lead_event_source=cfg["lead_event_source"],
            leadgen_id=raw_leadgen,
        )
        if not payload:
            return None
        values = _event_row_values(
            tenant_id=tenant_id,
            lead_id=getattr(lead, "id", None),
            attribution_id=None,
            event_id=event_id,
            event_name=event_name,
            event_stage=INITIAL_EVENT_STAGE,
            channel=CHANNEL_LEAD_ADS,
            action_source="system_generated",
            payload=payload,
            occurred_at_utc=occurred_utc,
        )
        event, _created = _enqueue_event_orm(db, values, commit=commit)
        return event
    except Exception as exc:
        logger.warning("Meta CAPI native enqueue skipped: %s", type(exc).__name__)
        return None


def enqueue_ctwa_initial_for_attribution(
    db: Session,
    lead: Lead,
    attribution: WhatsAppAdAttribution,
    *,
    occurred_at: Optional[datetime] = None,
    commit: bool = False,
) -> Optional[MetaCapiEvent]:
    """Queue the initial Click-to-WhatsApp event after attribution exists."""
    try:
        if attribution is None or getattr(attribution, "id", None) is None:
            return None
        tenant_id = _tenant_for_lead(lead, db)
        cfg = get_capi_config(db, tenant_id)
        if not cfg["enabled"]:
            return None
        event_name = resolve_event_name(
            cfg["event_names"], "ctwa", INITIAL_EVENT_STAGE
        )
        if not event_name:
            return None
        source_ist = (
            occurred_at
            or getattr(attribution, "message_timestamp", None)
            or getattr(attribution, "created_at", None)
            or getattr(lead, "created_at", None)
            or get_ist_now()
        )
        occurred_utc = ist_to_utc_naive(source_ist)
        event_time = epoch_from_utc_naive(occurred_utc)
        event_id = ctwa_event_id(tenant_id, attribution.id, INITIAL_EVENT_STAGE)
        page_id = None
        if not str(getattr(attribution, "ctwa_clid", None) or "").strip():
            page_id = _resolve_meta_page_id(db, tenant_id)
        payload = build_ctwa_payload(
            lead,
            attribution,
            event_name=event_name,
            event_id=event_id,
            event_time=event_time,
            page_id=page_id,
        )
        if not payload:
            return None
        values = _event_row_values(
            tenant_id=tenant_id,
            lead_id=getattr(lead, "id", None),
            attribution_id=getattr(attribution, "id", None),
            event_id=event_id,
            event_name=event_name,
            event_stage=INITIAL_EVENT_STAGE,
            channel=CHANNEL_CTWA,
            action_source="business_messaging",
            payload=payload,
            occurred_at_utc=occurred_utc,
        )
        event, _created = _enqueue_event_orm(db, values, commit=commit)
        return event
    except Exception as exc:
        logger.warning("Meta CAPI CTWA enqueue skipped: %s", type(exc).__name__)
        return None


# ---------------------------------------------------------------------------
# SQLAlchemy mapper-event hooks (raw connection, same transaction)
# ---------------------------------------------------------------------------


def handle_lead_inserted_on_connection(connection, lead: Lead) -> bool:
    """After INSERT on Lead: queue the initial native Lead Ads event."""
    source = normalize_channel_source(getattr(lead, "source", None))
    if source != "META":
        # CTWA attribution is created after the Lead row, so it is handled by
        # the explicit service hook. Other sources are not Meta conversions.
        return False
    raw_leadgen = str(getattr(lead, "meta_lead_id", None) or "").strip()
    if not is_valid_leadgen_id(raw_leadgen):
        return False
    tenant_id = _tenant_for_lead(lead)
    meta_data = load_meta_config_data_from_connection(connection, tenant_id)
    cfg = parse_capi_config(meta_data)
    if not cfg["enabled"]:
        return False
    event_name = resolve_event_name(
        cfg["event_names"], "native", INITIAL_EVENT_STAGE
    )
    if not event_name:
        return False
    occurred_utc = ist_to_utc_naive(getattr(lead, "created_at", None))
    event_time = epoch_from_utc_naive(occurred_utc)
    event_id = native_initial_event_id(tenant_id, raw_leadgen, getattr(lead, "id", None))
    payload = build_native_payload(
        lead,
        event_name=event_name,
        event_id=event_id,
        event_time=event_time,
        lead_event_source=cfg["lead_event_source"],
        leadgen_id=raw_leadgen,
    )
    if not payload:
        return False
    values = _event_row_values(
        tenant_id=tenant_id,
        lead_id=getattr(lead, "id", None),
        attribution_id=None,
        event_id=event_id,
        event_name=event_name,
        event_stage=INITIAL_EVENT_STAGE,
        channel=CHANNEL_LEAD_ADS,
        action_source="system_generated",
        payload=payload,
        occurred_at_utc=occurred_utc,
    )
    return _insert_event_row_connection(connection, values)


def handle_lead_status_changed_on_connection(
    connection,
    lead: Lead,
    old_status: Optional[str],
    new_status: Optional[str],
) -> bool:
    """Before UPDATE on Lead: queue a configured stage event for the transition."""
    stage = normalize_stage_for_status(new_status)
    if not stage:
        return False
    source = normalize_channel_source(getattr(lead, "source", None))
    if source not in ("META", "WHATSAPP_ADS"):
        return False
    tenant_id = _tenant_for_lead(lead)
    meta_data = load_meta_config_data_from_connection(connection, tenant_id)
    cfg = parse_capi_config(meta_data)
    if not cfg["enabled"]:
        return False
    now_utc = utc_now()
    event_time = epoch_from_utc_naive(now_utc)

    if source == "META":
        raw_leadgen = str(getattr(lead, "meta_lead_id", None) or "").strip()
        if not is_valid_leadgen_id(raw_leadgen):
            return False
        event_name = resolve_event_name(cfg["event_names"], "native", stage)
        if not event_name:
            return False
        event_id = native_status_event_id(tenant_id, getattr(lead, "id", None), stage)
        payload = build_native_payload(
            lead,
            event_name=event_name,
            event_id=event_id,
            event_time=event_time,
            lead_event_source=cfg["lead_event_source"],
            leadgen_id=raw_leadgen,
        )
        if not payload:
            return False
        values = _event_row_values(
            tenant_id=tenant_id,
            lead_id=getattr(lead, "id", None),
            attribution_id=None,
            event_id=event_id,
            event_name=event_name,
            event_stage=stage,
            channel=CHANNEL_LEAD_ADS,
            action_source="system_generated",
            payload=payload,
            occurred_at_utc=now_utc,
        )
        return _insert_event_row_connection(connection, values)

    # Click-to-WhatsApp status transitions attach to the latest attribution
    # for that lead (or none when attribution row is missing).
    try:
        row = connection.execute(
            text(
                "SELECT id, business_account_id, ctwa_clid "
                "FROM whatsapp_ad_attributions "
                "WHERE lead_id = :lead_id "
                "AND COALESCE(tenant_id, :legacy_tenant) = :tenant_id "
                "ORDER BY id DESC LIMIT 1"
            ),
            {
                "lead_id": getattr(lead, "id", None),
                "legacy_tenant": settings.LEGACY_TENANT_ID,
                "tenant_id": tenant_id,
            },
        ).mappings().first()
    except Exception:
        return False
    if not row:
        return False
    attribution = SimpleNamespace(
        id=row.get("id"),
        business_account_id=row.get("business_account_id"),
        ctwa_clid=row.get("ctwa_clid"),
    )
    event_name = resolve_event_name(cfg["event_names"], "ctwa", stage)
    if not event_name:
        return False
    event_id = ctwa_event_id(tenant_id, attribution.id, stage)
    page_id = None
    if not str(attribution.ctwa_clid or "").strip():
        page_id = _resolve_meta_page_id_on_connection(
            connection, tenant_id, meta_data
        )
    payload = build_ctwa_payload(
        lead,
        attribution,
        event_name=event_name,
        event_id=event_id,
        event_time=event_time,
        page_id=page_id,
    )
    if not payload:
        return False
    values = _event_row_values(
        tenant_id=tenant_id,
        lead_id=getattr(lead, "id", None),
        attribution_id=attribution.id,
        event_id=event_id,
        event_name=event_name,
        event_stage=stage,
        channel=CHANNEL_CTWA,
        action_source="business_messaging",
        payload=payload,
        occurred_at_utc=now_utc,
    )
    return _insert_event_row_connection(connection, values)


# ---------------------------------------------------------------------------
# Meta Graph API delivery
# ---------------------------------------------------------------------------


def dataset_events_url(api_version: str, dataset_id: str) -> str:
    return f"https://graph.facebook.com/{api_version}/{dataset_id}/events"


def post_graph_event(
    *,
    api_version: str,
    dataset_id: str,
    access_token: str,
    body: Dict[str, Any],
    timeout: float = 10.0,
) -> Tuple[int, Any, Dict[str, Any]]:
    """POST one event batch to Meta. Callers must never log the request URL."""
    url = dataset_events_url(api_version, dataset_id)
    with httpx.Client(timeout=timeout) as client:
        response = client.post(
            url,
            params={"access_token": access_token},
            json=body,
        )
    try:
        data = response.json()
    except Exception:
        data = {"raw": _truncate(response.text, 1000)}
    try:
        headers = dict(response.headers or {})
    except Exception:
        headers = {}
    return response.status_code, data, headers


def _extract_error_message(
    status_code: int, data: Any, access_token: Optional[str]
) -> str:
    message = ""
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            parts = []
            if error.get("message"):
                parts.append(str(error.get("message")))
            if error.get("code") is not None:
                parts.append(f"code {error.get('code')}")
            if error.get("error_subcode") is not None:
                parts.append(f"subcode {error.get('error_subcode')}")
            if error.get("fbtrace_id"):
                parts.append(f"fbtrace_id {error.get('fbtrace_id')}")
            message = "; ".join(parts)
        elif data.get("raw"):
            message = str(data.get("raw"))
        elif data.get("message"):
            message = str(data.get("message"))
    if not message:
        message = f"Meta Graph API returned HTTP {status_code}."
    return _truncate(_sanitize_text(message, access_token), 1000)


def _safe_response_diagnostics(
    status_code: int, data: Any, access_token: Optional[str]
) -> str:
    safe: Dict[str, Any] = {}
    if isinstance(data, dict):
        for key in ("events_received", "messages", "fbtrace_id", "message"):
            if key in data and data.get(key) is not None:
                value = data.get(key)
                if isinstance(value, (str, int, float, bool, list, dict)):
                    safe[key] = value
        error = data.get("error")
        if isinstance(error, dict):
            safe["error"] = {
                key: error.get(key)
                for key in ("message", "type", "code", "error_subcode", "fbtrace_id")
                if error.get(key) is not None
            }
        elif status_code >= 400 and data.get("raw"):
            safe["raw"] = _truncate(data.get("raw"), 500)
    if status_code >= 400 and not safe.get("error") and not safe.get("raw"):
        safe["error"] = {"message": f"Meta Graph API returned HTTP {status_code}."}
    return _truncate(
        _sanitize_text(_json_dumps_safe(safe), access_token),
        4000,
    )


def _is_retryable_status(status_code: int) -> bool:
    return status_code == 429 or status_code >= 500


def _deliver_event(
    db: Session,
    event: MetaCapiEvent,
    cfg: Dict[str, Any],
    now_utc: datetime,
) -> str:
    if event.status != STATUS_PENDING:
        return "ignored"
    now_utc = as_utc_naive(now_utc) or utc_now()
    base_time = as_utc_naive(event.occurred_at) or as_utc_naive(event.created_at)
    if base_time is not None and base_time < now_utc - timedelta(days=WINDOW_DAYS):
        event.status = STATUS_SKIPPED
        event.next_attempt_at = None
        event.last_error = "Event is older than Meta's 7-day window."
        event.updated_at = now_utc
        return "skipped"

    if not cfg.get("enabled") or not cfg.get("dataset_id") or not cfg.get("access_token"):
        event.status = STATUS_FAILED
        event.attempts = (event.attempts or 0) + 1
        event.next_attempt_at = None
        event.last_error = "Meta Conversions API is not fully configured."
        event.updated_at = now_utc
        return "failed"

    payload = _json_loads_safe(event.payload_json)
    if not isinstance(payload, dict) or not payload:
        event.status = STATUS_FAILED
        event.attempts = (event.attempts or 0) + 1
        event.next_attempt_at = None
        event.last_error = "Stored Meta CAPI event payload is invalid."
        event.updated_at = now_utc
        return "failed"

    body: Dict[str, Any] = {"data": [payload]}
    if cfg.get("test_event_code"):
        body["test_event_code"] = cfg["test_event_code"]

    token = str(cfg.get("access_token") or "")
    attempts = (event.attempts or 0) + 1
    event.attempts = attempts
    event.updated_at = now_utc
    try:
        status_code, data, _headers = post_graph_event(
            api_version=cfg.get("api_version") or "v26.0",
            dataset_id=str(cfg.get("dataset_id")),
            access_token=token,
            body=body,
        )
    except Exception as exc:
        error_text = _sanitize_text(
            f"Meta Conversions API request failed: {type(exc).__name__}: {exc}",
            token,
        )
        event.last_error = _truncate(error_text, 1000)
        event.response_json = None
        if attempts >= MAX_ATTEMPTS:
            event.status = STATUS_FAILED
            event.next_attempt_at = None
            return "failed"
        event.status = STATUS_PENDING
        event.next_attempt_at = now_utc + timedelta(
            seconds=_retry_delay_seconds(attempts)
        )
        return "retried"

    if 200 <= int(status_code) < 300:
        event.status = STATUS_SENT
        event.sent_at = now_utc
        event.next_attempt_at = None
        event.last_error = None
        event.response_json = _safe_response_diagnostics(
            int(status_code), data, token
        )
        return "sent"

    event.last_error = _extract_error_message(int(status_code), data, token)
    event.response_json = _safe_response_diagnostics(
        int(status_code), data, token
    )
    if _is_retryable_status(int(status_code)) and attempts < MAX_ATTEMPTS:
        event.status = STATUS_PENDING
        event.next_attempt_at = now_utc + timedelta(
            seconds=_retry_delay_seconds(attempts)
        )
        return "retried"

    event.status = STATUS_FAILED
    event.next_attempt_at = None
    return "failed"


def flush_pending_for_tenant(
    db: Session,
    tenant_id: Optional[str],
    *,
    limit: int = DEFAULT_FLUSH_LIMIT,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    effective = effective_tenant_id(tenant_id)
    try:
        limit_int = int(limit)
    except (TypeError, ValueError):
        limit_int = DEFAULT_FLUSH_LIMIT
    limit_int = max(1, min(limit_int, MAX_FLUSH_LIMIT))
    cfg = get_capi_config(db, effective)
    result: Dict[str, Any] = {
        "enabled": bool(cfg["enabled"]),
        "configured": bool(cfg["dataset_id"] and cfg["has_access_token"]),
        "processed": 0,
        "sent": 0,
        "retried": 0,
        "failed": 0,
        "skipped": 0,
    }
    if not cfg["enabled"] or not result["configured"]:
        return result

    now_utc = as_utc_naive(now) or utc_now()
    rows = (
        db.query(MetaCapiEvent)
        .filter(
            _tenant_clause(MetaCapiEvent, effective),
            MetaCapiEvent.status == STATUS_PENDING,
            or_(
                MetaCapiEvent.next_attempt_at.is_(None),
                MetaCapiEvent.next_attempt_at <= now_utc,
            ),
        )
        .order_by(MetaCapiEvent.created_at.asc(), MetaCapiEvent.id.asc())
        .limit(limit_int)
        .all()
    )
    for event in rows:
        event_pk = event.id
        try:
            outcome = _deliver_event(db, event, cfg, now_utc)
            db.commit()
            result["processed"] += 1
            if outcome in ("sent", "retried", "failed", "skipped"):
                result[outcome] += 1
        except Exception as exc:
            db.rollback()
            logger.warning(
                "Meta CAPI delivery error for event id %s: %s",
                event_pk,
                type(exc).__name__,
            )
    return result


# ---------------------------------------------------------------------------
# Status / event log / retry / test / backfill
# ---------------------------------------------------------------------------


def _serialize_event(event: MetaCapiEvent) -> Dict[str, Any]:
    response = _json_loads_safe(event.response_json)
    if not isinstance(response, dict):
        response = None
    return {
        "id": event.id,
        "lead_id": event.lead_id,
        "attribution_id": event.attribution_id,
        "event_id": event.event_id,
        "event_name": event.event_name,
        "event_stage": event.event_stage,
        "channel": event.channel,
        "action_source": event.action_source,
        "status": event.status,
        "attempts": event.attempts or 0,
        "next_attempt_at": event.next_attempt_at,
        "occurred_at": event.occurred_at,
        "created_at": event.created_at,
        "updated_at": event.updated_at,
        "sent_at": event.sent_at,
        "last_error": _truncate(event.last_error, 500) if event.last_error else None,
        "response": response,
    }


def get_capi_status(db: Session, tenant_id: Optional[str]) -> Dict[str, Any]:
    effective = effective_tenant_id(tenant_id)
    cfg = get_capi_config(db, effective)
    counts = {status: 0 for status in EVENT_STATUSES}
    rows = (
        db.query(MetaCapiEvent.status, func.count(MetaCapiEvent.id))
        .filter(_tenant_clause(MetaCapiEvent, effective))
        .group_by(MetaCapiEvent.status)
        .all()
    )
    for status_value, count in rows:
        if status_value in counts:
            counts[status_value] = int(count or 0)
    configured = bool(cfg["dataset_id"] and cfg["has_access_token"])
    last_sent = (
        db.query(func.max(MetaCapiEvent.sent_at))
        .filter(_tenant_clause(MetaCapiEvent, effective))
        .scalar()
    )
    last_error_row = (
        db.query(MetaCapiEvent)
        .filter(
            _tenant_clause(MetaCapiEvent, effective),
            MetaCapiEvent.last_error.isnot(None),
        )
        .order_by(MetaCapiEvent.updated_at.desc(), MetaCapiEvent.id.desc())
        .first()
    )
    missing = []
    if not cfg["dataset_id"]:
        missing.append("dataset_id")
    if not cfg["has_access_token"]:
        missing.append("access_token")
    return {
        "enabled": bool(cfg["enabled"]),
        "configured": configured,
        "active": bool(cfg["enabled"] and configured),
        "dataset_id": cfg["dataset_id"],
        "has_access_token": cfg["has_access_token"],
        "masked_access_token": (
            mask_capi_token(cfg["access_token"]) if cfg["has_access_token"] else ""
        ),
        "test_event_code": cfg["test_event_code"],
        "test_mode": bool(cfg["test_event_code"]),
        "lead_event_source": cfg["lead_event_source"],
        "api_version": cfg["api_version"],
        "event_names": cfg["event_names"],
        "default_event_names": {
            "native": dict(DEFAULT_NATIVE_EVENTS),
            "ctwa": dict(DEFAULT_CTWA_EVENTS),
        },
        "stats": {
            "pending": counts[STATUS_PENDING],
            "sent": counts[STATUS_SENT],
            "failed": counts[STATUS_FAILED],
            "skipped": counts[STATUS_SKIPPED],
            "total": sum(counts.values()),
            "last_sent_at": last_sent,
            "last_error": (
                _truncate(last_error_row.last_error, 500)
                if last_error_row is not None and last_error_row.last_error
                else None
            ),
            "last_error_at": (
                last_error_row.updated_at if last_error_row is not None else None
            ),
            "last_error_event_id": (
                last_error_row.event_id if last_error_row is not None else None
            ),
        },
        "missing": missing,
        "window_days": WINDOW_DAYS,
        "scheduler_interval_seconds": SCHEDULER_INTERVAL_SECONDS,
    }


def list_capi_events(
    db: Session,
    tenant_id: Optional[str],
    *,
    status: Optional[str] = None,
    limit: int = 50,
) -> list[Dict[str, Any]]:
    effective = effective_tenant_id(tenant_id)
    try:
        limit_int = max(1, min(int(limit), 200))
    except (TypeError, ValueError):
        limit_int = 50
    query = db.query(MetaCapiEvent).filter(
        _tenant_clause(MetaCapiEvent, effective)
    )
    if status:
        normalized = str(status).strip().upper()
        if normalized not in EVENT_STATUSES:
            raise ValueError(
                "Invalid status filter. Use PENDING, SENT, FAILED or SKIPPED."
            )
        query = query.filter(MetaCapiEvent.status == normalized)
    rows = (
        query.order_by(MetaCapiEvent.id.desc())
        .limit(limit_int)
        .all()
    )
    return [_serialize_event(event) for event in rows]


def retry_capi_event(
    db: Session,
    tenant_id: Optional[str],
    event_pk: int,
) -> Dict[str, Any]:
    effective = effective_tenant_id(tenant_id)
    event = (
        db.query(MetaCapiEvent)
        .filter(
            _tenant_clause(MetaCapiEvent, effective),
            MetaCapiEvent.id == event_pk,
        )
        .first()
    )
    if event is None:
        raise LookupError("Meta CAPI event not found.")
    if event.status not in (STATUS_FAILED, STATUS_SKIPPED):
        raise ValueError("Only FAILED or SKIPPED events can be retried.")
    now_utc = utc_now()
    event.status = STATUS_PENDING
    event.attempts = 0
    event.next_attempt_at = now_utc
    event.last_error = None
    event.response_json = None
    event.sent_at = None
    event.updated_at = now_utc
    db.commit()
    db.refresh(event)
    return _serialize_event(event)


def _source_filter_values() -> Tuple[str, ...]:
    return NATIVE_SOURCE_VALUES + CTWA_SOURCE_VALUES


def _find_latest_attribution(
    db: Session, tenant_id: str, lead_id: int
) -> Optional[WhatsAppAdAttribution]:
    return (
        db.query(WhatsAppAdAttribution)
        .filter(
            _tenant_clause(WhatsAppAdAttribution, tenant_id),
            WhatsAppAdAttribution.lead_id == lead_id,
        )
        .order_by(WhatsAppAdAttribution.id.desc())
        .first()
    )


def _build_test_payload_for_lead(
    db: Session,
    tenant_id: str,
    cfg: Dict[str, Any],
    lead: Lead,
    *,
    now_utc: datetime,
) -> Optional[Tuple[str, Dict[str, Any], Optional[int]]]:
    """Return (channel, payload, attribution_id) or None for ineligible lead."""
    source = normalize_channel_source(lead.source)
    event_time = epoch_from_utc_naive(now_utc)
    event_id = test_event_id(tenant_id)
    if source == "META":
        raw_leadgen = str(lead.meta_lead_id or "").strip()
        if not is_valid_leadgen_id(raw_leadgen):
            return None
        event_name = resolve_event_name(
            cfg["event_names"], "native", INITIAL_EVENT_STAGE
        )
        if not event_name:
            return None
        payload = build_native_payload(
            lead,
            event_name=event_name,
            event_id=event_id,
            event_time=event_time,
            lead_event_source=cfg["lead_event_source"],
            leadgen_id=raw_leadgen,
        )
        if not payload:
            return None
        return "native", payload, None

    if source == "WHATSAPP_ADS":
        attribution = _find_latest_attribution(db, tenant_id, lead.id)
        if attribution is None:
            return None
        event_name = resolve_event_name(
            cfg["event_names"], "ctwa", INITIAL_EVENT_STAGE
        )
        if not event_name:
            return None
        page_id = None
        if not str(attribution.ctwa_clid or "").strip():
            page_id = _resolve_meta_page_id(db, tenant_id)
        payload = build_ctwa_payload(
            lead,
            attribution,
            event_name=event_name,
            event_id=event_id,
            event_time=event_time,
            page_id=page_id,
        )
        if not payload:
            return None
        return "ctwa", payload, attribution.id
    return None


def send_test_event(
    db: Session,
    tenant_id: Optional[str],
    *,
    lead_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Send one test event directly to Meta without creating an outbox row."""
    effective = effective_tenant_id(tenant_id)
    cfg = get_capi_config(db, effective)
    if not cfg["dataset_id"] or not cfg["has_access_token"]:
        raise ValueError(
            "Configure the Dataset/Pixel ID and CAPI Access Token before sending a test event."
        )
    if not cfg["test_event_code"]:
        raise ValueError(
            "Add a Test Event Code in the configuration to send a test event."
        )
    now_utc = utc_now()

    chosen: Optional[Tuple[str, Dict[str, Any], Optional[int], Lead]] = None
    if lead_id is not None:
        try:
            lead_pk = int(lead_id)
        except (TypeError, ValueError):
            raise ValueError("lead_id must be an integer.")
        lead = (
            db.query(Lead)
            .filter(
                _tenant_clause(Lead, effective),
                Lead.id == lead_pk,
            )
            .first()
        )
        if lead is None:
            raise LookupError("Lead not found for this tenant.")
        built = _build_test_payload_for_lead(
            db, effective, cfg, lead, now_utc=now_utc
        )
        if built is None:
            raise ValueError(
                "The selected lead cannot produce a valid Meta CAPI test event "
                "(it must be a Meta Instant Form lead with a numeric leadgen ID, "
                "or a Click-to-WhatsApp lead with attribution)."
            )
        chosen = (built[0], built[1], built[2], lead)
    else:
        cutoff_ist = utc_naive_to_ist_naive(now_utc - timedelta(days=WINDOW_DAYS))
        candidates = (
            db.query(Lead)
            .filter(
                _tenant_clause(Lead, effective),
                Lead.created_at >= cutoff_ist,
                func.upper(func.trim(Lead.source)).in_(_source_filter_values()),
            )
            .order_by(Lead.created_at.desc(), Lead.id.desc())
            .limit(50)
            .all()
        )
        for lead in candidates:
            built = _build_test_payload_for_lead(
                db, effective, cfg, lead, now_utc=now_utc
            )
            if built is not None:
                chosen = (built[0], built[1], built[2], lead)
                break
        if chosen is None:
            raise ValueError(
                "No eligible Meta lead with a valid payload was found in the last "
                "7 days. Create a fresh Meta lead first or pass a lead_id."
            )

    channel, payload, attribution_id, lead = chosen
    token = cfg["access_token"]
    body = {"data": [payload], "test_event_code": cfg["test_event_code"]}
    result: Dict[str, Any] = {
        "success": False,
        "event_name": payload.get("event_name"),
        "event_id": payload.get("event_id"),
        "channel": channel,
        "event_time": payload.get("event_time"),
        "lead_id": lead.id,
        "attribution_id": attribution_id,
        "test_event_code": cfg["test_event_code"],
        "status_code": None,
        "events_received": None,
        "messages": None,
        "fbtrace_id": None,
        "error": None,
    }
    try:
        status_code, data, _headers = post_graph_event(
            api_version=cfg["api_version"],
            dataset_id=cfg["dataset_id"],
            access_token=token,
            body=body,
        )
    except Exception as exc:
        result["error"] = _truncate(
            _sanitize_text(
                f"Meta Conversions API request failed: {type(exc).__name__}: {exc}",
                token,
            ),
            1000,
        )
        return result

    result["status_code"] = int(status_code)
    if 200 <= int(status_code) < 300:
        result["success"] = True
        if isinstance(data, dict):
            result["events_received"] = data.get("events_received")
            result["messages"] = data.get("messages")
            result["fbtrace_id"] = data.get("fbtrace_id")
        return result

    result["error"] = _extract_error_message(int(status_code), data, token)
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        error = data["error"]
        result["fbtrace_id"] = error.get("fbtrace_id")
    return result


def backfill_initial_events(
    db: Session,
    tenant_id: Optional[str],
    *,
    days: int = 7,
    limit: int = DEFAULT_BACKFILL_LIMIT,
) -> Dict[str, Any]:
    """Queue initial events for recent eligible Meta leads/CTWA attributions.

    ``event_time`` always uses the truthful lead/attribution timestamp; events
    outside the requested (max 7-day) window are skipped rather than falsified.
    """
    try:
        days_int = int(days)
    except (TypeError, ValueError):
        raise ValueError("days must be an integer between 1 and 7.")
    if days_int < 1 or days_int > WINDOW_DAYS:
        raise ValueError("days must be between 1 and 7.")
    try:
        limit_int = int(limit)
    except (TypeError, ValueError):
        raise ValueError("limit must be an integer.")
    if limit_int < 1 or limit_int > MAX_BACKFILL_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_BACKFILL_LIMIT}.")

    effective = effective_tenant_id(tenant_id)
    cfg = get_capi_config(db, effective)
    if not cfg["enabled"]:
        raise ValueError("Enable the Conversions API before running a backfill.")
    if not cfg["dataset_id"] or not cfg["has_access_token"]:
        raise ValueError(
            "Configure the Dataset/Pixel ID and CAPI Access Token before backfilling."
        )

    now_utc = utc_now()
    cutoff_utc = now_utc - timedelta(days=days_int)
    cutoff_ist = utc_naive_to_ist_naive(cutoff_utc)
    enqueued = 0
    existing = 0
    skipped = 0
    scanned = 0
    truncated = False

    # ---- Native Lead Ads leads in the window ----
    offset = 0
    batch_size = 200
    while enqueued < limit_int and scanned < MAX_BACKFILL_SCAN:
        leads = (
            db.query(Lead)
            .filter(
                _tenant_clause(Lead, effective),
                Lead.created_at >= cutoff_ist,
                func.upper(func.trim(Lead.source)).in_(NATIVE_SOURCE_VALUES),
            )
            .order_by(Lead.created_at.asc(), Lead.id.asc())
            .offset(offset)
            .limit(batch_size)
            .all()
        )
        if not leads:
            break
        offset += len(leads)
        scanned += len(leads)
        for lead in leads:
            if enqueued >= limit_int:
                truncated = True
                break
            raw_leadgen = str(lead.meta_lead_id or "").strip()
            if not is_valid_leadgen_id(raw_leadgen):
                skipped += 1
                continue
            occurred_utc = ist_to_utc_naive(lead.created_at)
            if occurred_utc < cutoff_utc - timedelta(seconds=1):
                skipped += 1
                continue
            if occurred_utc > now_utc + timedelta(minutes=5):
                skipped += 1
                continue
            event_id = native_initial_event_id(effective, raw_leadgen, lead.id)
            if (
                db.query(MetaCapiEvent.id)
                .filter(MetaCapiEvent.event_id == event_id)
                .first()
                is not None
            ):
                existing += 1
                continue
            event_name = resolve_event_name(
                cfg["event_names"], "native", INITIAL_EVENT_STAGE
            )
            if not event_name:
                skipped += 1
                continue
            event_time = epoch_from_utc_naive(occurred_utc)
            payload = build_native_payload(
                lead,
                event_name=event_name,
                event_id=event_id,
                event_time=event_time,
                lead_event_source=cfg["lead_event_source"],
                leadgen_id=raw_leadgen,
            )
            if not payload:
                skipped += 1
                continue
            values = _event_row_values(
                tenant_id=effective,
                lead_id=lead.id,
                attribution_id=None,
                event_id=event_id,
                event_name=event_name,
                event_stage=INITIAL_EVENT_STAGE,
                channel=CHANNEL_LEAD_ADS,
                action_source="system_generated",
                payload=payload,
                occurred_at_utc=occurred_utc,
            )
            _event, created = _enqueue_event_orm(db, values, commit=False)
            if created:
                enqueued += 1
            else:
                existing += 1
        if len(leads) < batch_size:
            break

    # ---- Click-to-WhatsApp attributions in the window ----
    offset = 0
    while enqueued < limit_int and scanned < MAX_BACKFILL_SCAN:
        attributions = (
            db.query(WhatsAppAdAttribution)
            .filter(
                _tenant_clause(WhatsAppAdAttribution, effective),
                or_(
                    WhatsAppAdAttribution.created_at >= cutoff_ist,
                    WhatsAppAdAttribution.message_timestamp >= cutoff_ist,
                ),
            )
            .order_by(
                WhatsAppAdAttribution.created_at.asc(),
                WhatsAppAdAttribution.id.asc(),
            )
            .offset(offset)
            .limit(batch_size)
            .all()
        )
        if not attributions:
            break
        offset += len(attributions)
        scanned += len(attributions)
        for attribution in attributions:
            if enqueued >= limit_int:
                truncated = True
                break
            occurred_ist = (
                attribution.message_timestamp or attribution.created_at
            )
            if occurred_ist is None:
                skipped += 1
                continue
            occurred_utc = ist_to_utc_naive(occurred_ist)
            if occurred_utc < cutoff_utc - timedelta(seconds=1):
                skipped += 1
                continue
            if occurred_utc > now_utc + timedelta(minutes=5):
                skipped += 1
                continue
            lead = (
                db.query(Lead)
                .filter(
                    _tenant_clause(Lead, effective),
                    Lead.id == attribution.lead_id,
                )
                .first()
            )
            if lead is None:
                skipped += 1
                continue
            event_id = ctwa_event_id(
                effective, attribution.id, INITIAL_EVENT_STAGE
            )
            if (
                db.query(MetaCapiEvent.id)
                .filter(MetaCapiEvent.event_id == event_id)
                .first()
                is not None
            ):
                existing += 1
                continue
            event_name = resolve_event_name(
                cfg["event_names"], "ctwa", INITIAL_EVENT_STAGE
            )
            if not event_name:
                skipped += 1
                continue
            page_id = None
            if not str(attribution.ctwa_clid or "").strip():
                page_id = _resolve_meta_page_id(db, effective)
            event_time = epoch_from_utc_naive(occurred_utc)
            payload = build_ctwa_payload(
                lead,
                attribution,
                event_name=event_name,
                event_id=event_id,
                event_time=event_time,
                page_id=page_id,
            )
            if not payload:
                skipped += 1
                continue
            values = _event_row_values(
                tenant_id=effective,
                lead_id=lead.id,
                attribution_id=attribution.id,
                event_id=event_id,
                event_name=event_name,
                event_stage=INITIAL_EVENT_STAGE,
                channel=CHANNEL_CTWA,
                action_source="business_messaging",
                payload=payload,
                occurred_at_utc=occurred_utc,
            )
            _event, created = _enqueue_event_orm(db, values, commit=False)
            if created:
                enqueued += 1
            else:
                existing += 1
        if len(attributions) < batch_size:
            break

    if scanned >= MAX_BACKFILL_SCAN and enqueued < limit_int:
        truncated = True
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {
        "days": days_int,
        "limit": limit_int,
        "window_start": cutoff_utc,
        "scanned": scanned,
        "enqueued": enqueued,
        "existing": existing,
        "skipped": skipped,
        "truncated": truncated,
    }


# ---------------------------------------------------------------------------
# Background scheduler
# ---------------------------------------------------------------------------


def _run_capi_flush_once(limit_per_tenant: int = DEFAULT_FLUSH_LIMIT) -> Dict[str, Any]:
    db = SessionLocal()
    summary = {
        "tenants": 0,
        "processed": 0,
        "sent": 0,
        "retried": 0,
        "failed": 0,
        "skipped": 0,
    }
    try:
        tenant_ids = distinct_tenant_ids(db, MetaCapiEvent)
        for tenant_id in tenant_ids:
            summary["tenants"] += 1
            try:
                with tenant_scope(db, tenant_id, enforce=True):
                    result = flush_pending_for_tenant(
                        db, tenant_id, limit=limit_per_tenant
                    )
                    for key in ("processed", "sent", "retried", "failed", "skipped"):
                        summary[key] += int(result.get(key, 0) or 0)
            except Exception as exc:
                db.rollback()
                logger.error(
                    "Meta CAPI flush failed for tenant %s: %s",
                    tenant_id,
                    type(exc).__name__,
                )
    finally:
        db.close()
    return summary


async def start_capi_sender(interval_seconds: int = SCHEDULER_INTERVAL_SECONDS):
    """Background loop delivering due Meta CAPI outbox events per tenant."""
    logger.info(
        "Starting Meta Conversions API sender (interval: %ss).",
        interval_seconds,
    )
    await asyncio.sleep(min(10, max(2, interval_seconds)))
    while True:
        try:
            summary = await asyncio.to_thread(_run_capi_flush_once)
            if summary.get("processed"):
                logger.info(
                    "Meta Conversions API flush delivered/processed %s event(s).",
                    summary.get("processed"),
                )
            await asyncio.sleep(interval_seconds)
        except asyncio.CancelledError:
            logger.info("Meta Conversions API sender cancelled.")
            break
        except Exception as exc:
            logger.error(
                "Error in Meta Conversions API sender: %s", type(exc).__name__, exc_info=True
            )
            await asyncio.sleep(interval_seconds)
