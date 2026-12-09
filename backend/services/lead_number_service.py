"""Permanent lead serial numbers.

The serial is stored in ``lead_numbers`` and allocated by the database, so it
is independent of ``leads.id``, list ordering, filters and pagination. A row is
kept after its lead is deleted, which prevents the number from being reused.

Existing leads are seeded once, oldest first, by :func:`ensure_lead_numbers`.
On a database with N existing leads the newest existing lead therefore owns
serial N and the next lead created receives N + 1.
"""

import logging
from typing import Dict, Iterable, Optional

from sqlalchemy import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.lead import Lead, LeadNumber

logger = logging.getLogger(__name__)


def get_lead_numbers(db: Session, lead_ids: Iterable[int]) -> Dict[int, int]:
    """Return ``{lead_id: lead_number}`` for the supplied lead ids."""
    ids = list(lead_ids)
    if not ids:
        return {}
    rows = (
        db.query(LeadNumber.lead_id, LeadNumber.lead_number)
        .filter(LeadNumber.lead_id.in_(ids))
        .all()
    )
    return {lead_id: lead_number for lead_id, lead_number in rows}


def get_lead_number(db: Session, lead_id: int) -> Optional[int]:
    """Return the permanent serial for one lead, or ``None`` if not assigned."""
    row = (
        db.query(LeadNumber.lead_number)
        .filter(LeadNumber.lead_id == lead_id)
        .first()
    )
    return row[0] if row else None


def detach_lead_numbers(db: Session, lead_ids: Iterable[int]) -> int:
    """Drop the lead association but keep the serial rows.

    Called by every application delete path before the lead rows are removed.
    The foreign key also uses ``ON DELETE SET NULL`` as a database-level safety
    net, but doing this explicitly keeps the behaviour identical on databases
    (notably SQLite test runs) where foreign keys are not enforced.
    """
    ids = list(lead_ids)
    if not ids:
        return 0
    return (
        db.query(LeadNumber)
        .filter(LeadNumber.lead_id.in_(ids))
        .update({LeadNumber.lead_id: None}, synchronize_session=False)
    )


def ensure_lead_numbers(db: Session, attempts: int = 3) -> int:
    """Assign a serial to every lead that does not have one yet.

    The first run on an existing CRM seeds the current leads in ``id`` order:
    the oldest lead gets 1 and the newest gets N. Later runs only fill gaps, so
    an already assigned number is never changed. Each insert is an individual
    ``INSERT`` without an explicit number; the database therefore allocates the
    next value atomically and concurrent lead inserts can never collide.
    """
    for attempt in range(1, attempts + 1):
        try:
            missing_ids = [
                row[0]
                for row in (
                    db.query(Lead.id)
                    .outerjoin(LeadNumber, LeadNumber.lead_id == Lead.id)
                    .filter(LeadNumber.lead_number.is_(None))
                    .order_by(Lead.id.asc())
                    .all()
                )
            ]
            if not missing_ids:
                return 0

            for lead_id in missing_ids:
                db.execute(
                    insert(LeadNumber).values(lead_id=lead_id)
                )
            db.commit()
            logger.info(
                "Assigned permanent lead serials to %s existing lead(s).",
                len(missing_ids),
            )
            return len(missing_ids)
        except IntegrityError:
            # Another worker may have seeded the same lead at the same time.
            # Roll back and re-read the mappings; the unique lead_id index
            # guarantees the retry cannot assign a duplicate.
            db.rollback()
            if attempt >= attempts:
                raise
            logger.warning(
                "Lead serial backfill conflicted with another writer; retrying."
            )
        except Exception:
            db.rollback()
            raise
    return 0
