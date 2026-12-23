"""Shared authorization and aggregation helpers for call notes/follow-ups.

Call notes and call-linked follow-ups must obey exactly the same access rules
as the call log itself. The existing call-log endpoints enforce those rules
inline; this module centralises them so the new interaction endpoints cannot
drift from the call log's permission model.
"""

from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from models.call_log import CallLog
from models.call_note import CallNote
from models.employee import Employee
from models.followup import Followup
from models.user import User
from services.business_development_service import can_access_call_log
from services.permission_service import get_authorized_call_employee_ids


MANAGER_ROLES = {
    "ADMIN",
    "MANAGER",
    "SALES_MANAGER",
    "SALES_LEAD",
    "SUPPORT_MANAGER",
    "BD_MANAGER",
}


def get_employee_for_user(user: User, db: Session) -> Optional[Employee]:
    if not user:
        return None
    return db.query(Employee).filter(Employee.user_id == user.id).first()


def get_authorized_call(call_id: int, db: Session, current_user: User) -> CallLog:
    """Fetch a call log through the same scope used by ``/ivr/calls/{id}``.

    Existence is reported as 404, while an existing call outside the caller's
    team/department is reported as 403 so call IDs cannot be probed.
    """
    call = db.query(CallLog).filter(CallLog.id == call_id).first()
    if not call:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Call log record '{call_id}' not found.",
        )

    if not can_access_call_log(current_user, call, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: this call log belongs to a department you cannot access.",
        )

    authorized_emp_ids = get_authorized_call_employee_ids(current_user, db)
    if authorized_emp_ids is not None:
        if call.employee_id is None or call.employee_id not in authorized_emp_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: You do not have permission to access this call log.",
            )
    return call


def can_edit_call_note(note: CallNote, user: User, db: Session) -> bool:
    """A note is editable by its author, their managers, or an Admin.

    The call access check is performed separately. This only answers "may this
    caller modify the note text", so a Sales Executive can never rewrite a
    colleague's note even when both can read the same call.
    """
    if not note or not user:
        return False

    role = (user.role or "").strip().upper()
    if role == "ADMIN":
        return True

    emp = get_employee_for_user(user, db)
    if not emp:
        return False

    if note.created_by and note.created_by == emp.id:
        return True

    if role in MANAGER_ROLES and note.created_by:
        authorized = get_authorized_call_employee_ids(user, db)
        if authorized is None:
            return True
        return note.created_by in authorized

    return False


def _empty_indicator() -> Dict[str, Any]:
    return {
        "notes_count": 0,
        "latest_note": None,
        "latest_note_at": None,
        "latest_note_by": None,
        "followup_count": 0,
        "pending_followup_count": 0,
        "next_followup_id": None,
        "next_followup_date": None,
        "next_followup_time": None,
        "next_followup_type": None,
        "next_followup_priority": None,
    }


def load_call_interaction_indicators(
    db: Session, call_ids: Iterable[Optional[int]]
) -> Dict[int, Dict[str, Any]]:
    """Batch-load note/follow-up indicators for call-log rows.

    One query for note counts, one for the latest note text and one for linked
    follow-ups keeps the call-log list at a constant query count instead of
    issuing two extra queries per row. Unknown/missing call IDs are simply
    omitted; callers should use :func:`indicator_for` for defaults.
    """
    ids = sorted({int(cid) for cid in call_ids if cid is not None})
    result: Dict[int, Dict[str, Any]] = {}
    if not ids:
        return result

    try:
        note_counts = dict(
            db.query(CallNote.call_id, func.count(CallNote.id))
            .filter(CallNote.call_id.in_(ids))
            .group_by(CallNote.call_id)
            .all()
        )

        # Latest note per call. MAX(id) is monotonic with creation order and
        # avoids a correlated subquery per call.
        latest_ids = [
            row[0]
            for row in db.query(func.max(CallNote.id))
            .filter(CallNote.call_id.in_(ids))
            .group_by(CallNote.call_id)
            .all()
            if row[0] is not None
        ]
        latest_notes: Dict[int, CallNote] = {}
        if latest_ids:
            for note in db.query(CallNote).filter(CallNote.id.in_(latest_ids)).all():
                if note.call_id is not None:
                    latest_notes[note.call_id] = note
        latest_employee_ids = {
            note.created_by for note in latest_notes.values() if note.created_by
        }
        employee_names: Dict[int, str] = {}
        if latest_employee_ids:
            employee_names = {
                emp_id: name
                for emp_id, name in db.query(Employee.id, Employee.name)
                .filter(Employee.id.in_(latest_employee_ids))
                .all()
            }

        followup_rows = (
            db.query(
                Followup.id,
                Followup.call_id,
                Followup.status,
                Followup.followup_date,
                Followup.followup_time,
                Followup.followup_type,
                Followup.priority,
            )
            .filter(Followup.call_id.in_(ids))
            .all()
        )
        followups_by_call: Dict[int, List[Any]] = {}
        for row in followup_rows:
            if row.call_id is not None:
                followups_by_call.setdefault(row.call_id, []).append(row)

        for call_id in ids:
            indicator = _empty_indicator()
            count = int(note_counts.get(call_id) or 0)
            indicator["notes_count"] = count

            latest = latest_notes.get(call_id)
            if latest is not None:
                indicator["latest_note"] = latest.note
                indicator["latest_note_at"] = latest.created_at
                indicator["latest_note_by"] = employee_names.get(latest.created_by)

            linked = followups_by_call.get(call_id, [])
            indicator["followup_count"] = len(linked)
            pending = [row for row in linked if (row.status or "") == "Pending"]
            indicator["pending_followup_count"] = len(pending)
            if pending:
                pending.sort(
                    key=lambda row: (
                        row.followup_date or datetime.max.date(),
                        str(row.followup_time or ""),
                        row.id,
                    )
                )
                nxt = pending[0]
                indicator["next_followup_id"] = nxt.id
                indicator["next_followup_date"] = (
                    str(nxt.followup_date) if nxt.followup_date else None
                )
                indicator["next_followup_time"] = nxt.followup_time
                indicator["next_followup_type"] = nxt.followup_type or "CALL"
                indicator["next_followup_priority"] = nxt.priority or "MEDIUM"

            result[call_id] = indicator
    except Exception as exc:  # pragma: no cover - defensive read path
        # Call-log responses must never fail because the additive interaction
        # tables are missing/mid-migration. Defaults are safer than a 500.
        print(f"Call interaction indicator load skipped: {exc}")
        return result

    return result


def indicator_for(
    indicators: Optional[Dict[int, Dict[str, Any]]], call_id: Optional[int]
) -> Dict[str, Any]:
    if indicators and call_id in indicators:
        merged = _empty_indicator()
        merged.update(indicators[call_id])
        return merged
    return _empty_indicator()
