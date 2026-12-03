from fastapi import APIRouter, Depends, Query, HTTPException, status
from sqlalchemy.orm import Session
from typing import List, Optional

from database import get_db
from models.user import User
from models.employee import Employee
from models.lead import Lead
from models.whatsapp import Conversation, WhatsAppMessage

from integrations.whatsapp.schemas import (
    SendMessageRequest,
    ConversationOut,
    ConversationDetailOut,
    WhatsAppMessageOut
)
from integrations.whatsapp.service import WhatsAppService
from integrations.whatsapp.contacts import sanitize_contact_name
from integrations.whatsapp.config import WhatsAppConfig
from services.auth import get_current_user
from services.audit import log_audit
from services.whatsapp_access import (
    INBOX_DENIED_DETAIL,
    can_access_whatsapp_inbox,
)
from services.business_development_service import (
    can_access_lead_department,
    ensure_lead_department_access,
    is_bd_special_admin,
    user_is_bd,
)
from utils.phone import find_existing_lead_by_phone

router = APIRouter(prefix="/whatsapp", tags=["WhatsApp Module"])

def get_employee_for_user(user: User, db: Session) -> Optional[Employee]:
    return db.query(Employee).filter(Employee.user_id == user.id).first()


def require_whatsapp_inbox_access(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> User:
    """Gate the inbox itself, not the shared send/lead-chat endpoints.

    Support tickets and lead drawers still use ``/whatsapp/send-message`` and
    the per-lead conversation endpoint under their normal department scope.
    Browsing the conversation list is reserved for Sales and administrators.
    """
    if not can_access_whatsapp_inbox(current_user, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=INBOX_DENIED_DETAIL,
        )
    return current_user


def conversation_is_visible_to_user(
    conv: Conversation,
    current_user: User,
    db: Session,
) -> bool:
    """Department/scope gate for a WhatsApp conversation.

    A conversation linked to a lead inherits the lead's department. BD users
    only see BD leads in their scope, and every other user is excluded from BD
    conversations. Unattached legacy conversations are normal CRM records.
    """
    if not conv or not current_user:
        return False
    if conv.lead_id:
        lead = conv.lead or db.query(Lead).filter(Lead.id == conv.lead_id).first()
        return can_access_lead_department(lead, current_user, db)
    return not user_is_bd(current_user, db)


def ensure_conversation_department_access(
    conv: Conversation,
    current_user: User,
    db: Session,
) -> None:
    if not conversation_is_visible_to_user(conv, current_user, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: this conversation belongs to a department you cannot access.",
        )


def ensure_send_department_access(
    req: SendMessageRequest,
    current_user: User,
    db: Session,
) -> None:
    """Block cross-department WhatsApp sends before a conversation is created.

    BD users must send from a BD lead in their scope. Non-BD users can never
    send to a BD lead, even when they only supply the phone number.
    """
    if req.lead_id:
        lead = db.query(Lead).filter(Lead.id == req.lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        ensure_lead_department_access(lead, current_user, db)
        return

    if user_is_bd(current_user, db) and not is_bd_special_admin(current_user, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Business Development messages must be sent from a BD lead.",
        )

    if req.phone:
        matched_lead = find_existing_lead_by_phone(db, req.phone)
        if matched_lead is not None:
            ensure_lead_department_access(matched_lead, current_user, db)


def enforce_reviewer_send_scope(
    current_user: User,
    current_emp: Optional[Employee],
    req: SendMessageRequest,
    db: Session,
) -> None:
    """Prevent the Meta reviewer from messaging anyone outside the test chat.

    The reviewer may provide a lead ID or a phone number. Either way the target
    must resolve to a conversation (or lead) assigned to the reviewer's linked
    employee. The request phone is then replaced with the stored conversation
    phone so a forged payload cannot redirect the message.
    """
    if current_user.role != "META_REVIEWER":
        return

    if req.lead_id:
        lead = db.query(Lead).filter(Lead.id == req.lead_id).first()
        if not lead or not current_emp or lead.assigned_to != current_emp.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Reviewer access is limited to the assigned test conversation.",
            )
        conv = db.query(Conversation).filter(Conversation.lead_id == lead.id).first()
        if conv:
            if conv.assigned_to not in (None, current_emp.id) and (
                not conv.lead or conv.lead.assigned_to != current_emp.id
            ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Reviewer access is limited to the assigned test conversation.",
                )
            req.phone = conv.phone
        else:
            # A new test lead may not have a conversation row yet. Force the
            # stored lead phone so a forged request cannot redirect the send.
            if not lead.phone:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Reviewer access is limited to the assigned test conversation.",
                )
            req.phone = lead.phone
        return

    digits = "".join(filter(str.isdigit, req.phone or ""))
    if not digits or not current_emp:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Reviewer access is limited to the assigned test conversation.",
        )

    suffix = digits[-10:] if len(digits) >= 10 else digits
    conv = (
        db.query(Conversation)
        .filter(Conversation.phone.like(f"%{suffix}"))
        .first()
    )
    if not conv or (
        conv.assigned_to != current_emp.id
        and (not conv.lead or conv.lead.assigned_to != current_emp.id)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Reviewer access is limited to the assigned test conversation.",
        )
    req.phone = conv.phone

def build_message_out(msg: WhatsAppMessage) -> WhatsAppMessageOut:
    sender_name = msg.sender_employee.name if msg.sender_employee else None
    return WhatsAppMessageOut(
        id=msg.id,
        conversation_id=msg.conversation_id,
        lead_id=msg.lead_id,
        sender_employee_id=msg.sender_employee_id,
        sender_employee_name=sender_name,
        direction=msg.direction,
        message_type=msg.message_type,
        body=msg.body,
        media_url=msg.media_url,
        caption=msg.caption,
        template_name=msg.template_name,
        provider_message_id=msg.provider_message_id,
        status=msg.status,
        sent_at=msg.sent_at,
        delivered_at=msg.delivered_at,
        read_at=msg.read_at,
        created_at=msg.created_at
    )

def build_conversation_out(conv: Conversation) -> ConversationOut:
    lead_name = (
        sanitize_contact_name(conv.lead.name, conv.phone) if conv.lead else None
    )
    contact_name = (
        sanitize_contact_name(conv.contact_name, conv.phone)
        or lead_name
        or conv.phone
    )
    emp_name = conv.assigned_employee.name if conv.assigned_employee else None
    return ConversationOut(
        id=conv.id,
        lead_id=conv.lead_id,
        lead_name=lead_name,
        phone=conv.phone,
        contact_name=contact_name,
        assigned_to=conv.assigned_to,
        assigned_employee_name=emp_name,
        unread_count=conv.unread_count,
        is_archived=conv.is_archived,
        last_message_text=conv.last_message_text,
        last_message_at=conv.last_message_at,
        created_at=conv.created_at,
        updated_at=conv.updated_at
    )

@router.get("/config-status")
def get_whatsapp_config_status():
    """
    Returns whether WhatsApp Business API credentials are configured.
    """
    configured = WhatsAppConfig.is_configured()
    return {
        "configured": configured,
        "message": "WhatsApp integration configured" if configured else "WhatsApp integration not configured"
    }

@router.post("/send-message")
def send_whatsapp_message(
    req: SendMessageRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Sends an outbound WhatsApp message (Text, Template, or Media) to a customer/lead.

    Intentionally not gated by ``require_whatsapp_inbox_access``: support
    tickets and lead drawers send one-off messages through this endpoint.
    """
    current_emp = get_employee_for_user(current_user, db)

    # Department isolation applies to every WhatsApp send, regardless of role.
    ensure_send_department_access(req, current_user, db)

    # BACKEND RBAC SECURITY CHECK
    if current_user.role == "EMPLOYEE":
        if req.lead_id:
            lead = db.query(Lead).filter(Lead.id == req.lead_id).first()
            if lead and current_emp and lead.assigned_to != current_emp.id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Access denied. You can only send WhatsApp messages to leads assigned to you."
                )

    enforce_reviewer_send_scope(current_user, current_emp, req, db)

    res = WhatsAppService.send_outbound_message(db=db, req=req, sender_employee=current_emp)
    if not res.get("success") and "not configured" in str(res.get("error", "")).lower():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="WhatsApp integration not configured"
        )

    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="WHATSAPP_MESSAGE_SENT",
        entity_type="WHATSAPP",
        entity_id=req.lead_id,
        details=f"WhatsApp message sent to lead #{req.lead_id}."
    )

    return res

@router.get("/conversations", response_model=List[ConversationOut])
def list_whatsapp_conversations(
    tab: str = Query("all", description="all, unread, my, archived"),
    search: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_whatsapp_inbox_access)
):
    """
    Lists WhatsApp conversations filtered by tab (All, Unread, My Conversations, Archived) and search text.
    Enforces employee lead visibility.
    """
    current_emp = get_employee_for_user(current_user, db)
    emp_id = current_emp.id if current_emp else None

    # Employees and reviewers are scoped to their own conversations. The
    # reviewer role must never see production customer chats.
    effective_tab = tab
    if current_user.role == "EMPLOYEE":
        effective_tab = "my"
    elif current_user.role == "META_REVIEWER":
        effective_tab = "all"

    convs = WhatsAppService.list_conversations(
        db=db, 
        filter_tab=effective_tab, 
        search=search, 
        current_emp_id=emp_id
    )

    # Further filter out any conversations not assigned to the employee or
    # reviewer. A reviewer without a linked employee sees nothing.
    if current_user.role in ("EMPLOYEE", "META_REVIEWER"):
        if not emp_id:
            convs = []
        else:
            convs = [
                c for c in convs
                if c.assigned_to == emp_id
                or (c.lead and c.lead.assigned_to == emp_id)
            ]

    # Department isolation is applied last so no role shortcut can leak BD or
    # Sales conversations across departments.
    convs = [c for c in convs if conversation_is_visible_to_user(c, current_user, db)]

    return [build_conversation_out(c) for c in convs]

@router.post("/conversations/backfill-leads")
def backfill_whatsapp_conversation_leads(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """One-time repair for inbox conversations created before lead linking."""
    if current_user.role != "ADMIN":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required.",
        )

    result = WhatsAppService.backfill_conversation_links(db)
    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="WHATSAPP_CONVERSATIONS_BACKFILLED",
        entity_type="WHATSAPP",
        details=(
            "Linked WhatsApp inbox conversations to leads: "
            f"scanned={result['scanned']}, linked={result['linked']}, "
            f"created={result['created']}, skipped={result['skipped']}."
        ),
    )
    return result

@router.get("/conversations/by-lead/{lead_id}", response_model=ConversationDetailOut)
def get_conversation_by_lead_id(
    lead_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_whatsapp_inbox_access)
):
    """
    Gets or initializes the WhatsApp conversation associated with a specific lead_id.
    Enforces 403 Forbidden for unauthorized employees.
    """
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    ensure_lead_department_access(lead, current_user, db)

    current_emp = get_employee_for_user(current_user, db)
    if current_user.role in ("EMPLOYEE", "META_REVIEWER"):
        if not current_emp or lead.assigned_to != current_emp.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied. You can only view WhatsApp conversations for leads assigned to you."
            )

    conv = WhatsAppService.get_or_create_conversation(db=db, phone=lead.phone, lead_id=lead.id)
    conv.unread_count = 0
    db.commit()

    conv_out = build_conversation_out(conv)
    msgs_out = [build_message_out(m) for m in conv.messages]
    return ConversationDetailOut(**conv_out.dict(), messages=msgs_out)

@router.get("/conversations/{conversation_id}", response_model=ConversationDetailOut)
def get_whatsapp_conversation_detail(
    conversation_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_whatsapp_inbox_access)
):
    """
    Retrieves full details and message history for a specific WhatsApp conversation.
    Enforces 403 Forbidden for unauthorized employees.
    """
    conv = db.query(Conversation).filter(Conversation.id == conversation_id).first()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    ensure_conversation_department_access(conv, current_user, db)

    current_emp = get_employee_for_user(current_user, db)
    if current_user.role in ("EMPLOYEE", "META_REVIEWER"):
        if not current_emp or (conv.assigned_to != current_emp.id and (conv.lead and conv.lead.assigned_to != current_emp.id)):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied. You can only view WhatsApp conversations for leads assigned to you."
            )

    conv.unread_count = 0
    db.commit()

    conv_out = build_conversation_out(conv)
    msgs_out = [build_message_out(m) for m in conv.messages]
    return ConversationDetailOut(**conv_out.dict(), messages=msgs_out)

@router.put("/conversations/{conversation_id}/read")
def mark_whatsapp_conversation_read(
    conversation_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_whatsapp_inbox_access)
):
    conv = db.query(Conversation).filter(Conversation.id == conversation_id).first()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    ensure_conversation_department_access(conv, current_user, db)

    current_emp = get_employee_for_user(current_user, db)
    if current_user.role in ("EMPLOYEE", "META_REVIEWER"):
        if not current_emp or (conv.assigned_to != current_emp.id and (conv.lead and conv.lead.assigned_to != current_emp.id)):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied. You can only access conversations for leads assigned to you."
            )

    conv.unread_count = 0
    db.commit()
    return {"message": "Conversation marked as read"}

@router.put("/conversations/{conversation_id}/archive")
def archive_whatsapp_conversation(
    conversation_id: int,
    archive: bool = Query(True),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_whatsapp_inbox_access)
):
    conv = db.query(Conversation).filter(Conversation.id == conversation_id).first()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    ensure_conversation_department_access(conv, current_user, db)

    current_emp = get_employee_for_user(current_user, db)
    if current_user.role in ("EMPLOYEE", "META_REVIEWER"):
        if not current_emp or (conv.assigned_to != current_emp.id and (conv.lead and conv.lead.assigned_to != current_emp.id)):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied. You can only access conversations for leads assigned to you."
            )

    conv.is_archived = archive
    db.commit()
    return {"message": f"Conversation {'archived' if archive else 'unarchived'} successfully"}
