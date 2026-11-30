"""Helpers for WhatsApp contact/profile names.

Meta returns the name the customer chose in their WhatsApp profile. Some
profiles contain only punctuation, emoji or the phone number itself. Those
values are stored as-is by Meta but are not useful in the CRM, so we treat them
as placeholders and fall back to the phone number in the UI.
"""

from typing import Optional


def _digits(value: Optional[str]) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def sanitize_contact_name(
    value: Optional[str], phone: Optional[str] = None
) -> Optional[str]:
    """Return a human-readable name or ``None`` when the value is a placeholder."""
    name = " ".join(str(value or "").split()).strip()
    if not name:
        return None

    # At least one letter (any language) is required. Names such as
    # ",,,,,^^^,,,,,------^^,,--" or "919384815981" are placeholders.
    if not any(ch.isalpha() for ch in name):
        return None

    phone_digits = _digits(phone)
    if phone_digits:
        name_digits = _digits(name)
        if name_digits and name_digits == phone_digits:
            return None
        if name_digits.endswith(phone_digits[-10:]) and all(
            ch.isdigit() or ch in "+- ()" for ch in name
        ):
            return None

    return name[:100]
