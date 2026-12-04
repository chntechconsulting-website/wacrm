"""Shared definitions for Sales lead metrics shown on more than one page.

Reports must not invent their own version of the same label. The helpers here
are the single source of truth for the "Contacted" metric used by the Sales
dashboard, Sales Overview, Team Insights and Employee Monitoring.

A lead is contacted when either:

* its current status is at or beyond the Contacted funnel stage, or
* at least one call log exists for it.

Assignment alone is never contact, so ASSIGNED/NEW leads without a call are
excluded. Call evidence matters because older imports and integrations do not
always advance ``Lead.status`` when a call is logged.
"""

from sqlalchemy import func, or_

from models.call_log import CallLog
from models.lead import Lead
from utils.lead_status import CONTACTED_LEAD_STATUSES


def contacted_status_condition(lead_model=Lead):
    """SQL predicate: current status is at/after the Contacted stage."""
    return func.upper(func.trim(lead_model.status)).in_(
        sorted(CONTACTED_LEAD_STATUSES)
    )


def contacted_lead_condition(db, lead_model=Lead, call_model=CallLog):
    """SQL predicate implementing the canonical "contacted" definition."""
    called_lead_ids = db.query(call_model.lead_id).filter(
        call_model.lead_id.isnot(None)
    )
    return or_(
        contacted_status_condition(lead_model),
        lead_model.id.in_(called_lead_ids),
    )
