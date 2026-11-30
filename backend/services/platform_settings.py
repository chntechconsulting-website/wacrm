"""Platform operational settings: code defaults plus database overrides.

Commercial values are never seeded here. Defaults are operational only
(currency label, support-access duration, retention windows, maintenance mode)
and an empty ``platform_settings`` table always returns the documented default.

Values are stored as JSON text so booleans, integers, lists and strings keep
their type across a round-trip.
"""

import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from models.platform import PlatformSetting

CATEGORY_GENERAL = "general"
CATEGORY_BILLING = "billing"
CATEGORY_SUPPORT = "support"
CATEGORY_SECURITY = "security"
CATEGORY_NOTIFICATIONS = "notifications"
CATEGORY_MAINTENANCE = "maintenance"

# Every supported key is declared in code. Unknown keys are rejected so a typo
# cannot silently create an unused setting row.
SETTING_DEFINITIONS: Dict[str, Dict[str, Any]] = {
    "platform.name": {
        "category": CATEGORY_GENERAL,
        "type": "string",
        "default": "WA!CRM Platform",
        "description": "Display name used on platform screens and emails.",
    },
    "platform.support_email": {
        "category": CATEGORY_SUPPORT,
        "type": "string",
        "default": "",
        "description": "Reply-to address shown to companies contacting support.",
    },
    "platform.default_currency": {
        "category": CATEGORY_BILLING,
        "type": "string",
        "default": "INR",
        "description": "Currency label used by the platform billing ledger.",
    },
    "platform.invoice_due_days": {
        "category": CATEGORY_BILLING,
        "type": "integer",
        "default": 7,
        "minimum": 0,
        "maximum": 365,
        "description": "Default number of days before a sent invoice is due.",
    },
    "platform.support_access_max_hours": {
        "category": CATEGORY_SUPPORT,
        "type": "integer",
        "default": 24,
        "minimum": 1,
        "maximum": 168,
        "description": "Maximum lifetime of a time-limited support access grant.",
    },
    "platform.notification_retention_days": {
        "category": CATEGORY_NOTIFICATIONS,
        "type": "integer",
        "default": 365,
        "minimum": 1,
        "maximum": 3650,
        "description": "How long published notifications remain available.",
    },
    "platform.audit_retention_days": {
        "category": CATEGORY_SECURITY,
        "type": "integer",
        "default": 730,
        "minimum": 30,
        "maximum": 3650,
        "description": "Audit-log retention target. Purging is an explicit job.",
    },
    "platform.maintenance_mode": {
        "category": CATEGORY_MAINTENANCE,
        "type": "boolean",
        "default": False,
        "description": "Shows a platform maintenance notice; never disables auth.",
    },
    "platform.maintenance_message": {
        "category": CATEGORY_MAINTENANCE,
        "type": "string",
        "default": "",
        "description": "Optional message shown while maintenance mode is on.",
    },
    "platform.allow_company_self_signup": {
        "category": CATEGORY_GENERAL,
        "type": "boolean",
        "default": False,
        "description": "Reserved for a future public signup flow.",
    },
    "platform.health_check_interval_seconds": {
        "category": CATEGORY_GENERAL,
        "type": "integer",
        "default": 60,
        "minimum": 10,
        "maximum": 3600,
        "description": "Suggested polling interval for the health dashboard.",
    },
}


def known_setting_keys() -> List[str]:
    return sorted(SETTING_DEFINITIONS)


def _decode(raw: Optional[str], fallback: Any) -> Any:
    if raw is None or raw == "":
        return fallback
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return raw


def _encode(value: Any) -> str:
    return json.dumps(value, default=str, separators=(",", ":"))


def _coerce(definition: Dict[str, Any], value: Any) -> Any:
    value_type = definition.get("type")
    if value_type == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in ("true", "1", "yes", "on"):
                return True
            if lowered in ("false", "0", "no", "off", ""):
                return False
        if isinstance(value, (int, float)):
            return bool(value)
        raise ValueError("Expected a boolean value.")

    if value_type == "integer":
        if isinstance(value, bool):
            raise ValueError("Expected an integer value.")
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            raise ValueError("Expected an integer value.")
        minimum = definition.get("minimum")
        maximum = definition.get("maximum")
        if minimum is not None and parsed < minimum:
            raise ValueError(f"Value must be at least {minimum}.")
        if maximum is not None and parsed > maximum:
            raise ValueError(f"Value must be at most {maximum}.")
        return parsed

    if value_type == "string":
        if value is None:
            return ""
        return str(value).strip()

    if value_type == "list":
        if isinstance(value, list):
            return value
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        raise ValueError("Expected a list value.")

    return value


def get_setting(db: Session, key: str, default: Any = None) -> Any:
    definition = SETTING_DEFINITIONS.get(key)
    fallback = definition["default"] if definition is not None else default
    row = (
        db.query(PlatformSetting)
        .filter(PlatformSetting.key == key)
        .first()
    )
    if row is None:
        return fallback
    return _decode(row.value_json, fallback)


def get_settings_map(db: Session) -> Dict[str, Any]:
    rows = db.query(PlatformSetting).all()
    overrides = {row.key: _decode(row.value_json, None) for row in rows}
    result: Dict[str, Any] = {}
    for key, definition in SETTING_DEFINITIONS.items():
        result[key] = overrides.get(key, definition["default"])
    return result


def settings_payload(db: Session) -> Dict[str, Any]:
    rows = {row.key: row for row in db.query(PlatformSetting).all()}
    items: List[Dict[str, Any]] = []
    for key in sorted(SETTING_DEFINITIONS):
        definition = SETTING_DEFINITIONS[key]
        row = rows.get(key)
        items.append(
            {
                "key": key,
                "category": definition.get("category") or CATEGORY_GENERAL,
                "type": definition.get("type") or "string",
                "value": (
                    _decode(row.value_json, definition["default"])
                    if row is not None
                    else definition["default"]
                ),
                "default": definition["default"],
                "description": definition.get("description"),
                "is_default": row is None,
                "minimum": definition.get("minimum"),
                "maximum": definition.get("maximum"),
                "updated_by": row.updated_by if row is not None else None,
                "updated_at": row.updated_at if row is not None else None,
            }
        )
    return {
        "items": items,
        "total": len(items),
        "categories": sorted({item["category"] for item in items}),
    }


def update_setting(
    db: Session, key: str, value: Any, updated_by: Optional[str] = None
) -> PlatformSetting:
    definition = SETTING_DEFINITIONS.get(key)
    if definition is None:
        raise ValueError(f"Unknown platform setting '{key}'.")
    coerced = _coerce(definition, value)
    row = (
        db.query(PlatformSetting)
        .filter(PlatformSetting.key == key)
        .first()
    )
    if row is None:
        row = PlatformSetting(
            key=key,
            category=definition.get("category") or CATEGORY_GENERAL,
            description=definition.get("description"),
        )
        db.add(row)
    row.category = definition.get("category") or CATEGORY_GENERAL
    row.description = definition.get("description")
    row.value_json = _encode(coerced)
    row.updated_by = (updated_by or "")[:100] or None
    row.updated_at = datetime.utcnow()
    db.flush()
    return row


def reset_setting(db: Session, key: str) -> bool:
    if key not in SETTING_DEFINITIONS:
        raise ValueError(f"Unknown platform setting '{key}'.")
    row = (
        db.query(PlatformSetting)
        .filter(PlatformSetting.key == key)
        .first()
    )
    if row is None:
        return False
    db.delete(row)
    db.flush()
    return True
