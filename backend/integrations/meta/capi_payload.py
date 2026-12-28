"""Payload construction, normalization/hashing and stage mapping for Meta CAPI.

Official Meta Conversions API rules implemented here:

* Lead Ads / Conversion Leads events (native Instant Forms) use
  ``action_source = "system_generated"``, the numeric ``leadgen_id`` as the
  integer ``user_data.lead_id`` and ``custom_data`` with
  ``lead_event_source`` / ``event_source = "crm"``.
* Click-to-WhatsApp events use ``action_source = "business_messaging"`` and
  ``messaging_channel = "whatsapp"`` with ``whatsapp_business_account_id`` and
  ``ctwa_clid``. If ``ctwa_clid`` is unavailable, a narrower fallback requires
  ``page_id``, the WABA ID and at least one hashed customer field.
* Raw email/phone/name/city/state/country values never leave the CRM. Only
  lowercase SHA-256 hashes of normalized values are placed in ``user_data``.
  Click IDs and Meta ID fields are never hashed.
"""

import hashlib
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from utils.phone import normalize_email
from utils.timezone import IST_TIMEZONE
from .capi_config import DEFAULT_CTWA_EVENTS, DEFAULT_NATIVE_EVENTS, effective_event_names
from utils.lead_status import (
    is_won_or_converted_status,
    normalize_lead_status,
)

INITIAL_EVENT_STAGE = "LEAD_CREATED"

UTC = timezone.utc

COUNTRY_ALIASES = {
    "india": "in",
    "ind": "in",
    "in": "in",
    "united states": "us",
    "united states of america": "us",
    "usa": "us",
    "us": "us",
    "united kingdom": "gb",
    "uk": "gb",
    "great britain": "gb",
    "gb": "gb",
    "canada": "ca",
    "ca": "ca",
    "australia": "au",
    "au": "au",
    "united arab emirates": "ae",
    "uae": "ae",
    "ae": "ae",
    "singapore": "sg",
    "sg": "sg",
    "germany": "de",
    "de": "de",
    "france": "fr",
    "fr": "fr",
    "indonesia": "id",
    "id": "id",
    "pakistan": "pk",
    "pk": "pk",
    "bangladesh": "bd",
    "bd": "bd",
    "nepal": "np",
    "np": "np",
    "sri lanka": "lk",
    "lk": "lk",
    "saudi arabia": "sa",
    "sa": "sa",
    "south africa": "za",
    "za": "za",
    "nigeria": "ng",
    "ng": "ng",
    "kenya": "ke",
    "ke": "ke",
    "philippines": "ph",
    "ph": "ph",
    "malaysia": "my",
    "my": "my",
    "new zealand": "nz",
    "nz": "nz",
    "ireland": "ie",
    "ie": "ie",
    "netherlands": "nl",
    "nl": "nl",
    "spain": "es",
    "es": "es",
    "italy": "it",
    "it": "it",
    "brazil": "br",
    "br": "br",
    "mexico": "mx",
    "mx": "mx",
    "japan": "jp",
    "jp": "jp",
    "china": "cn",
    "cn": "cn",
}

DEFAULT_COUNTRY_CODE_BY_ISO2 = {
    "in": "91",
    "us": "1",
    "ca": "1",
    "gb": "44",
    "au": "61",
    "ae": "971",
    "sg": "65",
    "sa": "966",
    "za": "27",
    "ng": "234",
    "ke": "254",
    "ph": "63",
    "my": "60",
    "nz": "64",
    "ie": "353",
    "de": "49",
    "fr": "33",
    "nl": "31",
    "es": "34",
    "it": "39",
    "id": "62",
    "pk": "92",
    "bd": "880",
    "np": "977",
    "lk": "94",
    "br": "55",
    "mx": "52",
    "jp": "81",
    "cn": "86",
}


# ---------------------------------------------------------------------------
# Time helpers (CRM timestamps are IST-naive; outbox timestamps are UTC-naive)
# ---------------------------------------------------------------------------


def utc_now() -> datetime:
    """Current time as a naive UTC datetime (matches MySQL DATETIME storage)."""
    return datetime.now(UTC).replace(tzinfo=None)


def ist_to_utc_naive(value: Optional[datetime]) -> datetime:
    """Convert a CRM IST-naive (or aware) datetime into naive UTC."""
    if value is None:
        return utc_now()
    if value.tzinfo is None:
        value = value.replace(tzinfo=IST_TIMEZONE)
    return value.astimezone(UTC).replace(tzinfo=None)


def as_utc_naive(value: Optional[datetime]) -> Optional[datetime]:
    """Normalize a stored/naive UTC datetime for comparisons."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def utc_naive_to_ist_naive(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(IST_TIMEZONE).replace(tzinfo=None)


def epoch_from_utc_naive(value: datetime) -> int:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return int(value.astimezone(UTC).timestamp())


def epoch_from_ist_naive(value: Optional[datetime]) -> Tuple[datetime, int]:
    occurred_utc = ist_to_utc_naive(value)
    return occurred_utc, epoch_from_utc_naive(occurred_utc)


# ---------------------------------------------------------------------------
# Normalization + hashing
# ---------------------------------------------------------------------------


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def normalize_country_for_hash(value: Any) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return ""
    compact = re.sub(r"[^a-z]", "", text)
    if len(compact) == 2 and compact.isalpha():
        return compact
    return COUNTRY_ALIASES.get(text) or COUNTRY_ALIASES.get(compact) or ""


def normalize_phone_for_hash(value: Any, country_iso2: str = "") -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    if not digits:
        return ""
    if digits.startswith("00"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10:
        default_code = DEFAULT_COUNTRY_CODE_BY_ISO2.get(country_iso2 or "in", "91")
        digits = default_code + digits
    if len(digits) < 8 or len(digits) > 15:
        return ""
    return digits


def normalize_email_for_hash(value: Any) -> str:
    return normalize_email(value)


def normalize_name_for_hash(value: Any) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return ""
    text = re.sub(r"[^a-z0-9\s]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def normalize_location_for_hash(value: Any) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return ""
    return re.sub(r"[^a-z0-9]", "", text)


def split_lead_name(lead: Any) -> Tuple[str, str]:
    first = str(getattr(lead, "first_name", None) or "").strip()
    last = str(getattr(lead, "last_name", None) or "").strip()
    if first or last:
        return first, last
    full_name = str(getattr(lead, "name", None) or "").strip()
    if not full_name:
        return "", ""
    parts = full_name.split()
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], parts[-1]


def hash_contact_fields(lead: Any, include_external_id: bool = True) -> Dict[str, str]:
    """Return only non-empty SHA-256 hashed customer fields for user_data."""
    hashed: Dict[str, str] = {}
    country_iso2 = normalize_country_for_hash(getattr(lead, "country", None))
    email = normalize_email_for_hash(getattr(lead, "email", None))
    phone_raw = getattr(lead, "phone", None) or getattr(lead, "whatsapp_number", None)
    phone = normalize_phone_for_hash(phone_raw, country_iso2)
    first_name, last_name = split_lead_name(lead)
    first_name = normalize_name_for_hash(first_name)
    last_name = normalize_name_for_hash(last_name)
    city = normalize_location_for_hash(getattr(lead, "city", None))
    state = normalize_location_for_hash(getattr(lead, "state", None))

    if email:
        hashed["em"] = sha256_hex(email)
    if phone:
        hashed["ph"] = sha256_hex(phone)
    if first_name:
        hashed["fn"] = sha256_hex(first_name)
    if last_name:
        hashed["ln"] = sha256_hex(last_name)
    if city:
        hashed["ct"] = sha256_hex(city)
    if state:
        hashed["st"] = sha256_hex(state)
    if country_iso2:
        hashed["country"] = sha256_hex(country_iso2)
    if include_external_id:
        lead_id = getattr(lead, "id", None)
        if lead_id is not None:
            hashed["external_id"] = sha256_hex(str(lead_id))
    return hashed


# ---------------------------------------------------------------------------
# Event identity / stage mapping
# ---------------------------------------------------------------------------


def normalize_channel_source(source: Any) -> str:
    token = str(source or "").strip().upper()
    compact = re.sub(r"[^A-Z0-9]+", "_", token).strip("_")
    if compact in ("META", "META_ADS"):
        return "META"
    if compact in ("WHATSAPP_ADS", "WHATSAPP_AD", "CTWA"):
        return "WHATSAPP_ADS"
    return compact


def is_valid_leadgen_id(value: Any) -> bool:
    text = str(value or "").strip()
    return bool(re.fullmatch(r"\d{15,17}", text))


def normalize_stage_for_status(status: Any) -> Optional[str]:
    canonical = normalize_lead_status(status)
    if not canonical:
        return None
    if is_won_or_converted_status(canonical):
        # WON, CONVERTED and CONVERTED_TO_SUPPORT collapse into one stage so
        # handing a won deal to Support never emits a duplicate conversion.
        return "WON"
    if canonical == "QUALIFIED":
        return "QUALIFIED"
    if canonical == "TRIAL":
        return "TRIAL"
    token = re.sub(r"[^A-Z0-9]+", "_", canonical).strip("_")
    return token or None


def resolve_event_name(
    event_names: Optional[Dict[str, Any]], channel: str, stage: Optional[str]
) -> Optional[str]:
    if not stage:
        return None
    mapping = effective_event_names(event_names)
    value = mapping.get(channel, {}).get(str(stage).strip().upper())
    if not value:
        return None
    return str(value).strip() or None


def fit_event_id(event_id: str) -> str:
    text = str(event_id or "")
    if len(text) <= 191:
        return text
    return f"capi:sha256:{hashlib.sha256(text.encode('utf-8')).hexdigest()[:48]}"


def native_initial_event_id(
    tenant_id: str, leadgen_id: Any = None, lead_id: Any = None
) -> str:
    raw = str(leadgen_id or "").strip()
    key = raw if raw else str(lead_id or "unknown")
    return fit_event_id(f"capi:{tenant_id}:leadgen:{key}:{INITIAL_EVENT_STAGE}")


def native_status_event_id(tenant_id: str, lead_id: Any, stage: str) -> str:
    return fit_event_id(f"capi:{tenant_id}:lead:{lead_id}:{stage}")


def ctwa_event_id(tenant_id: str, attribution_id: Any, stage: str) -> str:
    return fit_event_id(
        f"capi:{tenant_id}:ctwa:{attribution_id}:{stage}"
    )


def test_event_id(tenant_id: str) -> str:
    return fit_event_id(f"capi:{tenant_id}:test:{uuid.uuid4()}")


# ---------------------------------------------------------------------------
# Payload builders
# ---------------------------------------------------------------------------


def build_native_payload(
    lead: Any,
    *,
    event_name: str,
    event_id: str,
    event_time: int,
    lead_event_source: str = "WA CRM",
    leadgen_id: Any = None,
) -> Optional[Dict[str, Any]]:
    raw_leadgen = str(
        leadgen_id
        if leadgen_id is not None
        else (getattr(lead, "meta_lead_id", None) or "")
    ).strip()
    if not is_valid_leadgen_id(raw_leadgen):
        return None
    user_data: Dict[str, Any] = {"lead_id": int(raw_leadgen)}
    user_data.update(hash_contact_fields(lead))
    source_name = str(lead_event_source or "").strip()[:100] or "WA CRM"
    return {
        "event_name": str(event_name),
        "event_time": int(event_time),
        "action_source": "system_generated",
        "event_id": str(event_id),
        "user_data": user_data,
        "custom_data": {
            "lead_event_source": source_name,
            "event_source": "crm",
        },
    }


def build_ctwa_payload(
    lead: Any,
    attribution: Any,
    *,
    event_name: str,
    event_id: str,
    event_time: int,
    page_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    if attribution is None:
        return None
    waba_id = str(getattr(attribution, "business_account_id", None) or "").strip()
    if not waba_id:
        return None
    ctwa_clid = str(getattr(attribution, "ctwa_clid", None) or "").strip()
    hashes = hash_contact_fields(lead, include_external_id=False)
    user_data: Dict[str, Any] = {"whatsapp_business_account_id": waba_id}
    if ctwa_clid:
        user_data["ctwa_clid"] = ctwa_clid
        if hashes:
            user_data.update(hashes)
    else:
        page = str(page_id or "").strip()
        fallback_keys = {
            "em",
            "ph",
            "fn",
            "ln",
            "ct",
            "st",
            "zp",
            "country",
            "ge",
            "db",
        }
        has_contact = any(key in hashes for key in fallback_keys)
        if not page or not has_contact:
            return None
        user_data["page_id"] = page
        user_data.update(
            {key: value for key, value in hashes.items() if key in fallback_keys}
        )
    return {
        "event_name": str(event_name),
        "event_time": int(event_time),
        "action_source": "business_messaging",
        "messaging_channel": "whatsapp",
        "event_id": str(event_id),
        "user_data": user_data,
    }


__all__ = [
    "DEFAULT_CTWA_EVENTS",
    "DEFAULT_NATIVE_EVENTS",
    "INITIAL_EVENT_STAGE",
    "as_utc_naive",
    "build_ctwa_payload",
    "build_native_payload",
    "ctwa_event_id",
    "effective_event_names",
    "epoch_from_ist_naive",
    "epoch_from_utc_naive",
    "fit_event_id",
    "hash_contact_fields",
    "is_valid_leadgen_id",
    "ist_to_utc_naive",
    "native_initial_event_id",
    "native_status_event_id",
    "normalize_channel_source",
    "normalize_country_for_hash",
    "normalize_email_for_hash",
    "normalize_location_for_hash",
    "normalize_name_for_hash",
    "normalize_phone_for_hash",
    "normalize_stage_for_status",
    "resolve_event_name",
    "sha256_hex",
    "test_event_id",
    "utc_naive_to_ist_naive",
    "utc_now",
]
