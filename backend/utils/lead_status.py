"""Canonical Sales lead status helpers.

The CRM stores Sales status as a free-form string for backwards compatibility.
These helpers centralise the status aliases used by the new Trial and
Converted to Support workflow without changing the database column or any
legacy status value already stored in production.
"""

import re
from typing import Optional

# "NEW LEAD" is the single canonical status for a fresh Sales lead. The
# historical "NEW" and "NEW_LEAD" spellings are kept as aliases so existing
# rows and integrations continue to work without a destructive migration.
STATUS_NEW = "NEW LEAD"
STATUS_TRIAL = "TRIAL"
STATUS_WON = "WON"
STATUS_CONVERTED = "CONVERTED"
STATUS_CONVERTED_TO_SUPPORT = "CONVERTED_TO_SUPPORT"

# Statuses that mean the deal has been won commercially. CONVERTED is a
# legacy spelling of WON and must continue to count as a win.
WON_LEAD_STATUSES = {
    STATUS_WON,
    STATUS_CONVERTED,
}

# A lead that has been explicitly handed over to Support. It is still a won
# deal for Sales reporting, but it is a distinct lifecycle status.
CONVERTED_TO_SUPPORT_STATUSES = {
    STATUS_CONVERTED_TO_SUPPORT,
    "CONVERTED TO SUPPORT",
    "CONVERTED-TO-SUPPORT",
    "CONVERTED TO SUPPORT STATUS",
}

# All statuses that represent a closed/won deal for reporting purposes.
WON_OR_CONVERTED_STATUSES = WON_LEAD_STATUSES | {
    STATUS_CONVERTED_TO_SUPPORT,
    "CONVERTED TO SUPPORT",
    "CONVERTED-TO-SUPPORT",
}

# Closed outcomes and the Trial workflow do not need a next follow-up prompt.
# Trial captures its own start/end dates in the Trial modal, and a closed deal
# has no next Sales action. Legacy spellings stay in the set so imported rows
# are treated the same as canonical ones.
FOLLOWUP_EXEMPT_STATUSES = WON_OR_CONVERTED_STATUSES | {
    "LOST",
    "NOT_INTERESTED",
    "NOT INTERESTED",
    "CANCELLED",
    "CANCELED",
    "JUNK",
    "REJECTED",
    STATUS_TRIAL,
}

# A lead counts as "contacted" when it has reached the Contacted stage or any
# later stage of the Sales funnel. ASSIGNED and NEW are deliberately excluded:
# assignment alone is not contact. A lead is also contacted when it has at least
# one call log, even if its status was never advanced; that rule is applied by
# ``services.lead_metrics.contacted_lead_condition`` so every report agrees.
CONTACTED_LEAD_STATUSES = {
    "CONTACTED",
    "IN_PROGRESS",
    "IN PROGRESS",
    "FOLLOW_UP",
    "FOLLOW-UP",
    "RNR",
    "INTERESTED",
    "QUALIFIED",
    "TRIAL",
    "TRIAL LEAD",
    "TRIAL_LEAD",
    "DEMO",
    "DEMO / MEETING",
    "DEMO/MEETING",
    "DEMO_MEETING",
    "PROPOSAL SENT",
    "PROPOSAL_SENT",
    "NEGOTIATION",
    "PENDING_ONBOARDING",
    "ONBOARDING_IN_PROGRESS",
    "COMPLETED_ONBOARDING",
    "WON",
    "CONVERTED",
    "CLOSED_WON",
    "CLOSED WON",
    *CONVERTED_TO_SUPPORT_STATUSES,
}

# The same statuses normalised the way Team Insights compares free-form values
# (punctuation and spacing folded to underscores).
CONTACTED_LEAD_STATUS_TOKENS = frozenset(
    re.sub(r"[^A-Z0-9]+", "_", value).strip("_")
    for value in CONTACTED_LEAD_STATUSES
)


def is_contacted_lead_status(value: Optional[str]) -> bool:
    """True when a stored status is at or beyond the Contacted funnel stage."""
    token = re.sub(r"[^A-Z0-9]+", "_", str(value or "").strip().upper()).strip("_")
    return token in CONTACTED_LEAD_STATUS_TOKENS

_ALIASES = {
    "NEW": STATUS_NEW,
    "NEW LEAD": STATUS_NEW,
    "NEW_LEAD": STATUS_NEW,
    "TRIAL LEAD": STATUS_TRIAL,
    "TRIAL_LEAD": STATUS_TRIAL,
    "FOLLOW-UP": "FOLLOW_UP",
    "DEMO / MEETING": "DEMO / MEETING",
    "DEMO/MEETING": "DEMO / MEETING",
    "CONVERTED TO SUPPORT": STATUS_CONVERTED_TO_SUPPORT,
    "CONVERTED-TO-SUPPORT": STATUS_CONVERTED_TO_SUPPORT,
}


def normalize_lead_status(value: Optional[str]) -> str:
    """Return the canonical upper-case Sales status for comparisons."""
    status = (value or "").strip().upper()
    return _ALIASES.get(status, status)


def canonical_new_status(value: Optional[str]) -> Optional[str]:
    """Return NEW LEAD for the legacy NEW/NEW_LEAD spellings.

    Every other status is returned unchanged, so this helper is safe to use
    when exposing or accepting a Sales status without normalising unrelated
    values such as ``FOLLOW-UP``.
    """
    if value is None:
        return None
    return STATUS_NEW if normalize_lead_status(value) == STATUS_NEW else value


def is_trial_status(value: Optional[str]) -> bool:
    return normalize_lead_status(value) == STATUS_TRIAL


def is_won_status(value: Optional[str]) -> bool:
    """True for WON and the legacy CONVERTED status."""
    return normalize_lead_status(value) in WON_LEAD_STATUSES


def is_converted_to_support_status(value: Optional[str]) -> bool:
    return normalize_lead_status(value) == STATUS_CONVERTED_TO_SUPPORT


def is_won_or_converted_status(value: Optional[str]) -> bool:
    return normalize_lead_status(value) in WON_OR_CONVERTED_STATUSES


def status_requires_followup(value: Optional[str]) -> bool:
    """True when a Sales status change must capture a next follow-up date.

    Every open Sales status requires a next action so a lead can never be left
    without a next step. Terminal outcomes and Trial are exempt: a closed deal
    has no next action, and the Trial modal collects its own dates.
    """
    return normalize_lead_status(value) not in FOLLOWUP_EXEMPT_STATUSES


# ---------------------------------------------------------------------------
# Trial lifecycle projection
# ---------------------------------------------------------------------------
# These statuses are *derived* from the Sales status plus the calculated trial
# end date. They are never written back to `Lead.status`, so the Sales WON
# status and every Support-specific status stay exactly as they are.
TRIAL_STATUS_ACTIVE = "TRIAL_ACTIVE"
TRIAL_STATUS_EXPIRING_SOON = "TRIAL_EXPIRING_SOON"
TRIAL_STATUS_EXPIRED = "TRIAL_EXPIRED"
TRIAL_STATUS_CONVERTED = "TRIAL_CONVERTED"
TRIAL_STATUS_CANCELLED = "TRIAL_CANCELLED"

# A trial with this many days (or fewer) left is reported as "expiring soon".
TRIAL_EXPIRING_SOON_DAYS = 3

# Sales statuses that mean the trial was abandoned before conversion.
CANCELLED_LEAD_STATUSES = {
    "NOT_INTERESTED",
    "NOT INTERESTED",
    "LOST",
    "CANCELLED",
    "CANCELED",
    "REJECTED",
    "RNR",
}


def trial_status_for(
    value: Optional[str],
    trial_end_date,
    today=None,
) -> Optional[str]:
    """Return the Trial status for a lead, or ``None`` when there is no trial.

    * ``TRIAL_CONVERTED``   - the trial lead was Won/Converted (or handed to Support)
    * ``TRIAL_CANCELLED``   - the trial lead was lost / not interested
    * ``TRIAL_EXPIRED``     - trial end date is in the past
    * ``TRIAL_EXPIRING_SOON`` - trial ends within ``TRIAL_EXPIRING_SOON_DAYS``
    * ``TRIAL_ACTIVE``      - trial running (or no end date recorded yet)

    Only a lead that carries trial dates (or is in a Trial status) gets a
    status, so ordinary leads are unaffected.
    """
    canonical = normalize_lead_status(value)
    has_trial = bool(trial_end_date) or canonical == STATUS_TRIAL
    if not has_trial:
        return None

    if canonical in WON_OR_CONVERTED_STATUSES:
        return TRIAL_STATUS_CONVERTED
    if canonical in CANCELLED_LEAD_STATUSES:
        return TRIAL_STATUS_CANCELLED

    if canonical != STATUS_TRIAL:
        # The lead left the Trial workflow (e.g. moved to FOLLOW-UP) while the
        # historical trial dates are preserved on the row.
        return None
    if not trial_end_date:
        return TRIAL_STATUS_ACTIVE

    if today is None:
        from utils.timezone import get_ist_now

        today = get_ist_now().date()

    days_left = (trial_end_date - today).days
    if days_left < 0:
        return TRIAL_STATUS_EXPIRED
    if days_left <= TRIAL_EXPIRING_SOON_DAYS:
        return TRIAL_STATUS_EXPIRING_SOON
    return TRIAL_STATUS_ACTIVE
