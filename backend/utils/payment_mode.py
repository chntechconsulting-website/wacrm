"""Canonical Proforma payment-mode and verification statuses.

The Sales team chooses how a customer will pay a Proforma. The choice drives
two different verification paths:

* ``ONLINE_LINK``  - a gateway payment link is sent; only a verified payment
  webhook may mark the Lead ``WON``.
* ``BANK_TRANSFER`` - the request is submitted to Finance; only an authorized
  Finance user may confirm the payment and mark the Lead ``WON``.

This module is the single source of truth for those values so the API, the
Finance queue, the Support handoff and reporting cannot drift apart.
"""

from typing import Dict, Optional, Set


PAYMENT_MODE_ONLINE_LINK = "ONLINE_LINK"
PAYMENT_MODE_BANK_TRANSFER = "BANK_TRANSFER"

PAYMENT_MODE_VALUES: Set[str] = {
    PAYMENT_MODE_ONLINE_LINK,
    PAYMENT_MODE_BANK_TRANSFER,
}

PAYMENT_MODE_LABELS: Dict[str, str] = {
    PAYMENT_MODE_ONLINE_LINK: "Online Payment - Payment Link",
    PAYMENT_MODE_BANK_TRANSFER: "Bank Transfer - Direct Account Payment",
}

# Finance verification lifecycle for a Proforma payment.
FINANCE_VERIFICATION_AWAITING_PAYMENT = "AWAITING_PAYMENT"
FINANCE_VERIFICATION_PENDING = "PENDING_VERIFICATION"
FINANCE_VERIFICATION_VERIFIED = "VERIFIED"
FINANCE_VERIFICATION_CLARIFICATION = "CLARIFICATION_REQUESTED"
FINANCE_VERIFICATION_REJECTED = "REJECTED"

FINANCE_VERIFICATION_VALUES: Set[str] = {
    FINANCE_VERIFICATION_AWAITING_PAYMENT,
    FINANCE_VERIFICATION_PENDING,
    FINANCE_VERIFICATION_VERIFIED,
    FINANCE_VERIFICATION_CLARIFICATION,
    FINANCE_VERIFICATION_REJECTED,
}

FINANCE_VERIFICATION_LABELS: Dict[str, str] = {
    FINANCE_VERIFICATION_AWAITING_PAYMENT: "Awaiting Online Payment",
    FINANCE_VERIFICATION_PENDING: "Awaiting Finance Verification",
    FINANCE_VERIFICATION_VERIFIED: "Payment Verified",
    FINANCE_VERIFICATION_CLARIFICATION: "Clarification Requested",
    FINANCE_VERIFICATION_REJECTED: "Payment Rejected",
}

# Support conversion lifecycle attached to the Finance handoff.
SUPPORT_CONVERSION_PENDING = "PENDING"
SUPPORT_CONVERSION_READY = "READY"
SUPPORT_CONVERSION_CONVERTED = "CONVERTED"

SUPPORT_CONVERSION_VALUES: Set[str] = {
    SUPPORT_CONVERSION_PENDING,
    SUPPORT_CONVERSION_READY,
    SUPPORT_CONVERSION_CONVERTED,
}

SUPPORT_CONVERSION_LABELS: Dict[str, str] = {
    SUPPORT_CONVERSION_PENDING: "Support Conversion Pending",
    SUPPORT_CONVERSION_READY: "Ready for Support Conversion",
    SUPPORT_CONVERSION_CONVERTED: "Converted to Support",
}

# Payment link delivery state.
PAYMENT_LINK_NOT_SENT = "NOT_SENT"
PAYMENT_LINK_SENT = "SENT"
PAYMENT_LINK_FAILED = "FAILED"
PAYMENT_LINK_PAID = "PAID"

PAYMENT_LINK_STATUS_VALUES: Set[str] = {
    PAYMENT_LINK_NOT_SENT,
    PAYMENT_LINK_SENT,
    PAYMENT_LINK_FAILED,
    PAYMENT_LINK_PAID,
}

_ALIASES = {
    "ONLINE": PAYMENT_MODE_ONLINE_LINK,
    "ONLINE_PAYMENT": PAYMENT_MODE_ONLINE_LINK,
    "PAYMENT_LINK": PAYMENT_MODE_ONLINE_LINK,
    "LINK": PAYMENT_MODE_ONLINE_LINK,
    "BANK": PAYMENT_MODE_BANK_TRANSFER,
    "BANKTRANSFER": PAYMENT_MODE_BANK_TRANSFER,
    "NEFT": PAYMENT_MODE_BANK_TRANSFER,
    "RTGS": PAYMENT_MODE_BANK_TRANSFER,
    "IMPS": PAYMENT_MODE_BANK_TRANSFER,
    "DIRECT_ACCOUNT_PAYMENT": PAYMENT_MODE_BANK_TRANSFER,
}


def _key(value: Optional[str]) -> str:
    return (
        str(value or "")
        .strip()
        .upper()
        .replace("-", "_")
        .replace(" ", "_")
    )


def normalize_payment_mode(value: Optional[str]) -> Optional[str]:
    """Return the canonical payment mode, or ``None`` for an unknown value."""
    key = _key(value)
    if not key:
        return None
    key = _ALIASES.get(key, key)
    return key if key in PAYMENT_MODE_VALUES else None


def require_payment_mode(value: Optional[str]) -> str:
    mode = normalize_payment_mode(value)
    if not mode:
        raise ValueError(
            "Payment mode must be ONLINE_LINK or BANK_TRANSFER."
        )
    return mode


def payment_mode_label(value: Optional[str]) -> str:
    mode = normalize_payment_mode(value)
    return PAYMENT_MODE_LABELS.get(mode, "Not Selected")


def normalize_finance_verification_status(value: Optional[str]) -> str:
    key = _key(value)
    return (
        key
        if key in FINANCE_VERIFICATION_VALUES
        else FINANCE_VERIFICATION_AWAITING_PAYMENT
    )


def finance_verification_label(value: Optional[str]) -> str:
    return FINANCE_VERIFICATION_LABELS.get(
        normalize_finance_verification_status(value),
        FINANCE_VERIFICATION_LABELS[FINANCE_VERIFICATION_AWAITING_PAYMENT],
    )


def normalize_support_conversion_status(value: Optional[str]) -> str:
    key = _key(value)
    return (
        key if key in SUPPORT_CONVERSION_VALUES else SUPPORT_CONVERSION_PENDING
    )


def support_conversion_label(value: Optional[str]) -> str:
    return SUPPORT_CONVERSION_LABELS.get(
        normalize_support_conversion_status(value),
        SUPPORT_CONVERSION_LABELS[SUPPORT_CONVERSION_PENDING],
    )
