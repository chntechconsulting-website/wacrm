"""Business Development (BD) Document Sign API.

A completely separate entity from quotations. Nothing here reads or writes the
quotation workflow. Access is enforced in the backend:

* A BD employee (``BD_EXECUTIVE``) reads and acts only on documents assigned
  to them.
* A BD Manager reads and acts only on their BD team's documents.
* A company Admin (or the BD-granted special Admin) sees, assigns, and
  downloads every BD document.
* Any other role receives 403; it never sees a BD document through this API.

The frontend only mirrors these rules for navigation; it is never the security
boundary.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from pydantic import BaseModel
from sqlalchemy.orm import Session

from database import get_db
from models.document_sign import (
    DOC_STATUS_LABELS,
    DOC_STATUSES,
    DOC_STATUS_PENDING,
    DOC_STATUS_REJECTED,
    DOC_STATUS_SENT,
    DOC_STATUS_SIGNED,
    BdDocumentSign,
    BdDocumentSignEvent,
)
from models.employee import Employee
from models.user import User
from services.auth import get_current_user
from services.business_development_service import (
    employee_is_bd,
    get_bd_employee_ids,
    get_bd_scope_employee_ids,
    is_bd_special_admin,
    user_is_bd,
)
from services.hierarchy_service import ROLE_ADMIN, normalize_role
from services.tenant_context import tenant_of
from services.tenant_storage import canonical_upload_url, storage_directory_for_write

logger = logging.getLogger("bd_document_sign")

router = APIRouter(prefix="/bd/documents", tags=["Business Development Documents"])

_UPLOAD_CATEGORY = "bd_documents"
_MAX_UPLOAD_BYTES = 20 * 1024 * 1024
_ALLOWED_UPLOAD_TYPES = {
    "application/pdf": ".pdf",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
}
_ALLOWED_UPLOAD_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png", ".webp", ".doc", ".docx"}


# ---------------------------------------------------------------------------
# Request bodies
# ---------------------------------------------------------------------------
class DocumentCreateRequest(BaseModel):
    title: str
    document_type: Optional[str] = None
    customer_name: Optional[str] = None
    company_name: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    notes: Optional[str] = None
    assigned_employee_id: int
    source_file_url: Optional[str] = None
    source_file_name: Optional[str] = None


class DocumentUpdateRequest(BaseModel):
    title: Optional[str] = None
    document_type: Optional[str] = None
    customer_name: Optional[str] = None
    company_name: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    notes: Optional[str] = None


class SignRequest(BaseModel):
    signature_data: Optional[str] = None
    signed_by_name: Optional[str] = None
    signed_file_url: Optional[str] = None
    signed_file_name: Optional[str] = None


class RejectRequest(BaseModel):
    reason: Optional[str] = None


# ---------------------------------------------------------------------------
# Authorization helpers
# ---------------------------------------------------------------------------
def _is_document_admin(user: User, db: Session) -> bool:
    """Admins and the BD-granted Admin manage the whole BD department."""
    if normalize_role(getattr(user, "role", None)) == ROLE_ADMIN:
        return True
    return is_bd_special_admin(user, db)


def _scope_query(db: Session, user: User):
    """Query of documents the user may read, or ``None`` when they have none."""
    if _is_document_admin(user, db):
        return db.query(BdDocumentSign)
    if user_is_bd(user, db):
        scope_ids = get_bd_scope_employee_ids(user, db)
        if not scope_ids:
            return db.query(BdDocumentSign).filter(BdDocumentSign.id == -1)
        return db.query(BdDocumentSign).filter(
            BdDocumentSign.assigned_employee_id.in_(scope_ids)
        )
    return None


def require_document_sign_access(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    if _scope_query(db, current_user) is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: Document Sign is only available to Business Development.",
        )
    return current_user


def require_document_sign_manage(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    if not _is_document_admin(current_user, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: only an Admin can assign Document Sign requests.",
        )
    return current_user


def _current_employee(db: Session, user: User) -> Optional[Employee]:
    return db.query(Employee).filter(Employee.user_id == user.id).first()


def _fetch_for_read(db: Session, user: User, doc_id: int) -> BdDocumentSign:
    query = _scope_query(db, user)
    if query is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: Document Sign is only available to Business Development.",
        )
    document = query.filter(BdDocumentSign.id == doc_id).first()
    if not document:
        # Out-of-scope rows are reported as 404 so existence is never leaked.
        raise HTTPException(status_code=404, detail="Document not found.")
    return document


def _fetch_for_write(db: Session, user: User, doc_id: int) -> BdDocumentSign:
    document = _fetch_for_read(db, user, doc_id)
    if not _is_document_admin(user, db):
        employee = _current_employee(db, user)
        if not employee or document.assigned_employee_id != employee.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You can only act on documents assigned to you.",
            )
    return document


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------
def _iso(value) -> Optional[str]:
    return value.isoformat() if value else None


def _serialize(document: BdDocumentSign) -> dict:
    employee = document.assigned_employee
    return {
        "id": document.id,
        "title": document.title,
        "document_type": document.document_type,
        "customer_name": document.customer_name,
        "company_name": document.company_name,
        "phone": document.phone,
        "email": document.email,
        "notes": document.notes,
        "status": document.status,
        "status_label": DOC_STATUS_LABELS.get(document.status, document.status),
        "source_file_url": document.source_file_url,
        "source_file_name": document.source_file_name,
        "signed_file_url": document.signed_file_url,
        "signed_file_name": document.signed_file_name,
        "has_signature": bool(document.signature_data),
        "signed_by_name": document.signed_by_name,
        "rejection_reason": document.rejection_reason,
        "assigned_employee_id": document.assigned_employee_id,
        "assigned_user_id": document.assigned_user_id,
        "assigned_to_name": employee.name if employee else None,
        "created_by_user_id": document.created_by_user_id,
        "sent_at": _iso(document.sent_at),
        "signed_at": _iso(document.signed_at),
        "rejected_at": _iso(document.rejected_at),
        "created_at": _iso(document.created_at),
        "updated_at": _iso(document.updated_at),
    }


def _serialize_event(event: BdDocumentSignEvent) -> dict:
    return {
        "id": event.id,
        "action": event.action,
        "from_status": event.from_status,
        "to_status": event.to_status,
        "actor_user_id": event.actor_user_id,
        "actor_name": event.actor_name,
        "note": event.note,
        "created_at": _iso(event.created_at),
    }


def _record_event(
    db: Session,
    document: BdDocumentSign,
    action: str,
    actor: User,
    from_status: Optional[str],
    to_status: Optional[str],
    note: Optional[str] = None,
) -> None:
    employee = _current_employee(db, actor)
    db.add(
        BdDocumentSignEvent(
            document_id=document.id,
            action=action,
            from_status=from_status,
            to_status=to_status,
            actor_user_id=actor.id,
            actor_name=(employee.name if employee else actor.username),
            note=note,
        )
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@router.get("")
def list_documents(
    document_status: Optional[str] = Query(default=None, alias="status"),
    assigned_employee_id: Optional[int] = Query(default=None),
    search: Optional[str] = Query(default=None),
    current_user: User = Depends(require_document_sign_access),
    db: Session = Depends(get_db),
) -> List[dict]:
    query = _scope_query(db, current_user)

    if document_status:
        normalized = document_status.strip().upper()
        if normalized not in DOC_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Unknown document status '{document_status}'.",
            )
        query = query.filter(BdDocumentSign.status == normalized)

    # Only an Admin may narrow by assignee; a BD employee's scope already
    # restricts the result set and cannot be widened by a query parameter.
    if assigned_employee_id and _is_document_admin(current_user, db):
        query = query.filter(
            BdDocumentSign.assigned_employee_id == assigned_employee_id
        )

    if search:
        term = f"%{search.strip()}%"
        query = query.filter(
            BdDocumentSign.title.ilike(term)
            | BdDocumentSign.customer_name.ilike(term)
            | BdDocumentSign.company_name.ilike(term)
        )

    documents = query.order_by(BdDocumentSign.created_at.desc()).all()
    return [_serialize(document) for document in documents]


@router.get("/summary")
def document_summary(
    current_user: User = Depends(require_document_sign_access),
    db: Session = Depends(get_db),
) -> dict:
    documents = _scope_query(db, current_user).all()
    counts = {doc_status: 0 for doc_status in DOC_STATUSES}
    for document in documents:
        counts[document.status] = counts.get(document.status, 0) + 1
    return {
        "total": len(documents),
        "pending": counts.get(DOC_STATUS_PENDING, 0),
        "sent": counts.get(DOC_STATUS_SENT, 0),
        "signed": counts.get(DOC_STATUS_SIGNED, 0),
        "rejected": counts.get(DOC_STATUS_REJECTED, 0),
    }


@router.get("/employees")
def list_assignable_employees(
    current_user: User = Depends(require_document_sign_manage),
    db: Session = Depends(get_db),
) -> List[dict]:
    """BD employees an Admin can assign a document to."""
    employee_ids = get_bd_employee_ids(db)
    if not employee_ids:
        return []
    employees = (
        db.query(Employee)
        .filter(Employee.id.in_(employee_ids))
        .order_by(Employee.name.asc())
        .all()
    )
    return [
        {
            "id": employee.id,
            "user_id": employee.user_id,
            "name": employee.name,
            "email": employee.email,
            "phone": employee.phone,
            "role": normalize_role(employee.role),
        }
        for employee in employees
    ]


@router.post("", status_code=status.HTTP_201_CREATED)
def create_document(
    payload: DocumentCreateRequest,
    current_user: User = Depends(require_document_sign_manage),
    db: Session = Depends(get_db),
) -> dict:
    title = (payload.title or "").strip()
    if not title:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="A document title is required.",
        )

    employee = (
        db.query(Employee)
        .filter(Employee.id == payload.assigned_employee_id)
        .first()
    )
    if not employee:
        raise HTTPException(status_code=404, detail="Assigned employee not found.")
    if not employee_is_bd(employee):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Document Sign requests can only be assigned to a BD employee.",
        )

    document = BdDocumentSign(
        title=title,
        document_type=(payload.document_type or "").strip() or None,
        customer_name=(payload.customer_name or "").strip() or None,
        company_name=(payload.company_name or "").strip() or None,
        phone=(payload.phone or "").strip() or None,
        email=(payload.email or "").strip() or None,
        notes=(payload.notes or "").strip() or None,
        source_file_url=payload.source_file_url,
        source_file_name=payload.source_file_name,
        status=DOC_STATUS_PENDING,
        assigned_employee_id=employee.id,
        assigned_user_id=employee.user_id,
        created_by_user_id=current_user.id,
    )
    db.add(document)
    db.flush()
    _record_event(
        db,
        document,
        action="CREATED",
        actor=current_user,
        from_status=None,
        to_status=DOC_STATUS_PENDING,
        note=f"Assigned to {employee.name}.",
    )
    db.commit()
    db.refresh(document)
    return _serialize(document)


@router.get("/{doc_id}")
def get_document(
    doc_id: int,
    current_user: User = Depends(require_document_sign_access),
    db: Session = Depends(get_db),
) -> dict:
    document = _fetch_for_read(db, current_user, doc_id)
    data = _serialize(document)
    data["history"] = [_serialize_event(event) for event in document.events]
    return data


@router.get("/{doc_id}/history")
def get_document_history(
    doc_id: int,
    current_user: User = Depends(require_document_sign_access),
    db: Session = Depends(get_db),
) -> List[dict]:
    document = _fetch_for_read(db, current_user, doc_id)
    return [_serialize_event(event) for event in document.events]


@router.patch("/{doc_id}")
def update_document(
    doc_id: int,
    payload: DocumentUpdateRequest,
    current_user: User = Depends(require_document_sign_access),
    db: Session = Depends(get_db),
) -> dict:
    document = _fetch_for_write(db, current_user, doc_id)
    for field in (
        "title",
        "document_type",
        "customer_name",
        "company_name",
        "phone",
        "email",
        "notes",
    ):
        value = getattr(payload, field)
        if value is not None:
            setattr(document, field, value.strip() or None)
    db.commit()
    db.refresh(document)
    return _serialize(document)


@router.post("/{doc_id}/send")
def send_for_signature(
    doc_id: int,
    current_user: User = Depends(require_document_sign_access),
    db: Session = Depends(get_db),
) -> dict:
    document = _fetch_for_write(db, current_user, doc_id)
    if document.status == DOC_STATUS_SIGNED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A signed document cannot be sent again.",
        )
    previous = document.status
    document.status = DOC_STATUS_SENT
    document.sent_at = datetime.utcnow()
    document.rejection_reason = None
    _record_event(
        db,
        document,
        action="SENT",
        actor=current_user,
        from_status=previous,
        to_status=DOC_STATUS_SENT,
        note="Sent for signature.",
    )
    db.commit()
    db.refresh(document)
    return _serialize(document)


@router.post("/{doc_id}/sign")
def sign_document(
    doc_id: int,
    payload: SignRequest,
    current_user: User = Depends(require_document_sign_access),
    db: Session = Depends(get_db),
) -> dict:
    document = _fetch_for_write(db, current_user, doc_id)
    if document.status == DOC_STATUS_SIGNED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This document has already been signed.",
        )
    if not payload.signature_data and not payload.signed_file_url:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="A signature or a signed document upload is required.",
        )

    previous = document.status
    document.signature_data = payload.signature_data or document.signature_data
    document.signed_by_name = (
        (payload.signed_by_name or "").strip()
        or document.signed_by_name
        or (document.customer_name or "")
    )
    if payload.signed_file_url:
        document.signed_file_url = payload.signed_file_url
        document.signed_file_name = payload.signed_file_name or document.signed_file_name
    document.status = DOC_STATUS_SIGNED
    document.signed_at = datetime.utcnow()
    document.rejection_reason = None
    _record_event(
        db,
        document,
        action="SIGNED",
        actor=current_user,
        from_status=previous,
        to_status=DOC_STATUS_SIGNED,
        note="Document signed.",
    )
    db.commit()
    db.refresh(document)
    return _serialize(document)


@router.post("/{doc_id}/reject")
def reject_document(
    doc_id: int,
    payload: RejectRequest,
    current_user: User = Depends(require_document_sign_access),
    db: Session = Depends(get_db),
) -> dict:
    document = _fetch_for_write(db, current_user, doc_id)
    previous = document.status
    document.status = DOC_STATUS_REJECTED
    document.rejected_at = datetime.utcnow()
    document.rejection_reason = (payload.reason or "").strip() or None
    _record_event(
        db,
        document,
        action="REJECTED",
        actor=current_user,
        from_status=previous,
        to_status=DOC_STATUS_REJECTED,
        note=document.rejection_reason,
    )
    db.commit()
    db.refresh(document)
    return _serialize(document)


@router.post("/{doc_id}/upload")
async def upload_document_file(
    doc_id: int,
    kind: str = Form(...),
    file: UploadFile = File(...),
    current_user: User = Depends(require_document_sign_access),
    db: Session = Depends(get_db),
) -> dict:
    """Attach the source document or the signed copy for a BD document.

    Files are stored under the tenant-owned ``bd_documents`` upload category and
    are only ever served back through a signed, tenant-bound URL.
    """
    document = _fetch_for_write(db, current_user, doc_id)

    kind_value = (kind or "").strip().lower()
    if kind_value not in {"source", "signed"}:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Upload kind must be 'source' or 'signed'.",
        )

    content_type = (file.content_type or "").split(";")[0].strip().lower()
    extension = _ALLOWED_UPLOAD_TYPES.get(content_type)
    if not extension:
        filename_ext = Path(file.filename or "").suffix.lower()
        if filename_ext in _ALLOWED_UPLOAD_EXTENSIONS:
            extension = ".jpg" if filename_ext == ".jpeg" else filename_ext
        else:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Only PDF, image, or Word documents can be uploaded.",
            )

    from services.platform_usage import assert_storage_quota

    assert_storage_quota(db, tenant_of(document))
    target_dir = storage_directory_for_write(
        _UPLOAD_CATEGORY, document.id, tenant_of(document)
    )
    target_name = f"{kind_value}_{uuid.uuid4().hex}{extension}"
    target_path = target_dir / target_name

    total = 0
    try:
        with target_path.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > _MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail="Documents must be 20 MB or smaller.",
                    )
                out.write(chunk)
        if total == 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="The uploaded document is empty.",
            )
    except HTTPException:
        target_path.unlink(missing_ok=True)
        raise
    except Exception as exc:  # pragma: no cover - defensive
        target_path.unlink(missing_ok=True)
        logger.exception("BD document upload failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Could not store the document: {exc}",
        )

    stored_url = canonical_upload_url(_UPLOAD_CATEGORY, document.id, target_name)

    if kind_value == "source":
        document.source_file_url = stored_url
        document.source_file_name = file.filename or target_name
        _record_event(
            db,
            document,
            action="UPLOADED_SOURCE",
            actor=current_user,
            from_status=document.status,
            to_status=document.status,
            note="Source document uploaded.",
        )
    else:
        previous = document.status
        document.signed_file_url = stored_url
        document.signed_file_name = file.filename or target_name
        document.status = DOC_STATUS_SIGNED
        document.signed_at = datetime.utcnow()
        _record_event(
            db,
            document,
            action="UPLOADED_SIGNED",
            actor=current_user,
            from_status=previous,
            to_status=DOC_STATUS_SIGNED,
            note="Signed document uploaded.",
        )

    db.commit()
    db.refresh(document)
    return _serialize(document)
