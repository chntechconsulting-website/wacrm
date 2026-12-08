"""Call note APIs.

Notes are individual, additive records attached to a call (and its lead).
Editing is append-only in ``CallNoteHistory``; the working note text is never
silently overwritten without an audit row.
"""

from datetime import datetime
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from database import get_db
from models.activity import LeadActivity
from models.call_log import CallLog
from models.call_note import CallNote, CallNoteHistory
from models.employee import Employee
from models.lead import Lead
from models.user import User
from schemas.call_note import (
    CallNoteCreate,
    CallNoteHistoryOut,
    CallNoteOut,
    CallNotesResponse,
    CallNoteUpdate,
    LeadCallNotesResponse,
)
from services.auth import get_current_user
from services.business_development_service import ensure_lead_department_access
from services.call_interaction_service import (
    can_edit_call_note,
    get_authorized_call,
    get_employee_for_user,
)
from services.hierarchy_service import (
    ROLE_SALES_MANAGER,
    ROLE_SALES_EXECUTIVE,
    ROLE_SUPPORT_EXECUTIVE,
    ROLE_SUPPORT_MANAGER,
    get_team_employee_ids_from_user,
    normalize_role,
)
from services.permission_service import is_support_lead_authorized, user_has_permission
from services.permission_service import get_user_view_scope

router = APIRouter(prefix="/call-notes", tags=["Call Notes"])


def _get_authorized_lead(lead_id: int, db: Session, current_user: User) -> Lead:
    """Mirror ``GET /leads/{lead_id}`` access checks for lead note history."""
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")

    ensure_lead_department_access(lead, current_user, db)
    norm_role = normalize_role(current_user.role)

    if norm_role in [ROLE_SUPPORT_MANAGER, ROLE_SUPPORT_EXECUTIVE]:
        if not is_support_lead_authorized(lead, current_user, db):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access forbidden: Support team cannot access this Sales lead.",
            )
        return lead

    if not user_has_permission(current_user, "leads", "view", db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: You do not have permission to view leads.",
        )

    current_emp = get_employee_for_user(current_user, db)
    scope = get_user_view_scope(current_user, "leads", db)
    if scope == "own":
        if not current_emp or lead.assigned_to != current_emp.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied. You can only view leads assigned to you.",
            )
    elif scope == "team":
        team_ids = get_team_employee_ids_from_user(current_user, db)
        if (
            lead.assigned_to is not None
            and lead.assigned_to not in team_ids
            and (current_emp and lead.assigned_by != current_emp.id)
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied. You can only view leads assigned to your team or unassigned leads.",
            )
    return lead


def _note_context(
    notes: List[CallNote], db: Session, current_user: User
) -> Dict[int, Dict[str, object]]:
    """Batch-resolve employee names and edit counts for a note list."""
    employee_ids = set()
    note_ids = []
    for note in notes:
        note_ids.append(note.id)
        if note.created_by:
            employee_ids.add(note.created_by)
        if note.last_edited_by:
            employee_ids.add(note.last_edited_by)

    names: Dict[int, str] = {}
    if employee_ids:
        names = {
            emp_id: name
            for emp_id, name in db.query(Employee.id, Employee.name)
            .filter(Employee.id.in_(employee_ids))
            .all()
        }

    edit_counts: Dict[int, int] = {}
    if note_ids:
        edit_counts = dict(
            db.query(CallNoteHistory.note_id, func.count(CallNoteHistory.id))
            .filter(CallNoteHistory.note_id.in_(note_ids))
            .group_by(CallNoteHistory.note_id)
            .all()
        )

    return {
        note.id: {
            "creator_name": names.get(note.created_by) or "System",
            "editor_name": names.get(note.last_edited_by) if note.last_edited_by else None,
            "edit_count": max(int(edit_counts.get(note.id, 0)) - 1, 0),
        }
        for note in notes
    }


def build_note_out(
    note: CallNote,
    context: Dict[str, object],
    current_user: User,
    db: Session,
) -> CallNoteOut:
    call = note.call
    lead = note.lead or (call.lead if call else None)
    return CallNoteOut(
        id=note.id,
        call_id=note.call_id,
        lead_id=note.lead_id or (call.lead_id if call else None),
        lead_name=lead.name if lead else None,
        lead_phone=lead.phone if lead else None,
        call_date=(
            (call.started_at or call.created_at) if call else None
        ),
        call_direction=call.call_direction if call else None,
        call_type=call.product_category if call else None,
        call_status=call.call_status if call else None,
        provider_call_id=call.provider_call_id if call else None,
        note=note.note,
        created_by=note.created_by,
        created_by_name=context.get("creator_name") or "System",
        created_at=note.created_at,
        updated_at=note.updated_at,
        last_edited_by=note.last_edited_by,
        last_edited_by_name=context.get("editor_name"),
        edit_count=context.get("edit_count") or 0,
        can_edit=can_edit_call_note(note, current_user, db),
    )


@router.get("/call/{call_id}", response_model=CallNotesResponse)
def list_call_notes(
    call_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    call = get_authorized_call(call_id, db, current_user)
    notes = (
        db.query(CallNote)
        .filter(CallNote.call_id == call.id)
        .order_by(CallNote.created_at.desc(), CallNote.id.desc())
        .all()
    )
    context = _note_context(notes, db, current_user)
    items = [build_note_out(note, context[note.id], current_user, db) for note in notes]
    lead = call.lead
    return CallNotesResponse(
        call_id=call.id,
        lead_id=call.lead_id,
        lead_name=lead.name if lead else None,
        lead_phone=lead.phone if lead else None,
        call_date=call.started_at or call.created_at,
        call_direction=call.call_direction,
        call_type=call.product_category,
        total=len(items),
        items=items,
    )


@router.post(
    "/call/{call_id}", response_model=CallNoteOut, status_code=status.HTTP_201_CREATED
)
def create_call_note(
    call_id: int,
    payload: CallNoteCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    call = get_authorized_call(call_id, db, current_user)
    current_emp = get_employee_for_user(current_user, db)
    creator_id = current_emp.id if current_emp else None

    note = CallNote(
        call_id=call.id,
        lead_id=call.lead_id,
        note=payload.note,
        created_by=creator_id,
        last_edited_by=None,
    )
    db.add(note)
    db.flush()

    db.add(
        CallNoteHistory(
            note_id=note.id,
            call_id=call.id,
            lead_id=call.lead_id,
            action="CREATED",
            previous_note=None,
            new_note=payload.note,
            edited_by=creator_id,
        )
    )

    if call.lead_id:
        db.add(
            LeadActivity(
                lead_id=call.lead_id,
                performed_by=creator_id,
                activity_type="CALL_NOTE_ADDED",
                description=(
                    f"Call note added by {current_emp.name if current_emp else current_user.username}: "
                    f"{payload.note[:300]}"
                ),
                created_at=datetime.utcnow(),
            )
        )

    db.commit()
    db.refresh(note)
    context = _note_context([note], db, current_user)
    return build_note_out(note, context[note.id], current_user, db)


@router.put("/{note_id}", response_model=CallNoteOut)
def update_call_note(
    note_id: int,
    payload: CallNoteUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    note = db.query(CallNote).filter(CallNote.id == note_id).first()
    if not note:
        raise HTTPException(status_code=404, detail="Call note not found")

    # Authorize against the parent call first: an inaccessible note must look
    # exactly like an inaccessible call (403, never a content leak).
    get_authorized_call(note.call_id, db, current_user)

    if not can_edit_call_note(note, current_user, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied. Only the note author, their manager, or an Admin can edit this note.",
        )

    current_emp = get_employee_for_user(current_user, db)
    editor_id = current_emp.id if current_emp else None
    previous = note.note or ""

    if previous.strip() == payload.note.strip():
        context = _note_context([note], db, current_user)
        return build_note_out(note, context[note.id], current_user, db)

    note.note = payload.note
    note.last_edited_by = editor_id
    note.updated_at = datetime.utcnow()

    db.add(
        CallNoteHistory(
            note_id=note.id,
            call_id=note.call_id,
            lead_id=note.lead_id,
            action="UPDATED",
            previous_note=previous,
            new_note=payload.note,
            edited_by=editor_id,
        )
    )

    if note.lead_id:
        db.add(
            LeadActivity(
                lead_id=note.lead_id,
                performed_by=editor_id,
                activity_type="CALL_NOTE_UPDATED",
                description=(
                    f"Call note edited by {current_emp.name if current_emp else current_user.username}: "
                    f"{payload.note[:300]}"
                ),
                created_at=datetime.utcnow(),
            )
        )

    db.commit()
    db.refresh(note)
    context = _note_context([note], db, current_user)
    return build_note_out(note, context[note.id], current_user, db)


@router.get("/{note_id}/history", response_model=List[CallNoteHistoryOut])
def get_call_note_history(
    note_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    note = db.query(CallNote).filter(CallNote.id == note_id).first()
    if not note:
        raise HTTPException(status_code=404, detail="Call note not found")
    get_authorized_call(note.call_id, db, current_user)

    history = (
        db.query(CallNoteHistory)
        .filter(CallNoteHistory.note_id == note.id)
        .order_by(CallNoteHistory.edited_at.asc(), CallNoteHistory.id.asc())
        .all()
    )
    editor_ids = {row.edited_by for row in history if row.edited_by}
    names: Dict[int, str] = {}
    if editor_ids:
        names = {
            emp_id: name
            for emp_id, name in db.query(Employee.id, Employee.name)
            .filter(Employee.id.in_(editor_ids))
            .all()
        }

    return [
        CallNoteHistoryOut(
            id=row.id,
            note_id=row.note_id,
            call_id=row.call_id,
            lead_id=row.lead_id,
            action=row.action,
            previous_note=row.previous_note,
            new_note=row.new_note,
            edited_by=row.edited_by,
            edited_by_name=names.get(row.edited_by) or "System",
            edited_at=row.edited_at,
        )
        for row in history
    ]


@router.get("/lead/{lead_id}", response_model=LeadCallNotesResponse)
def list_lead_call_notes(
    lead_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    lead = _get_authorized_lead(lead_id, db, current_user)
    notes = (
        db.query(CallNote)
        .outerjoin(CallLog, CallNote.call_id == CallLog.id)
        .filter(
            or_(CallNote.lead_id == lead.id, CallLog.lead_id == lead.id)
        )
        .order_by(CallNote.created_at.desc(), CallNote.id.desc())
        .all()
    )
    context = _note_context(notes, db, current_user)
    items = [build_note_out(note, context[note.id], current_user, db) for note in notes]
    return LeadCallNotesResponse(
        lead_id=lead.id,
        lead_name=lead.name,
        lead_phone=lead.phone,
        total=len(items),
        items=items,
    )
