import logging
from datetime import datetime
from typing import Dict, Any, List, Optional
from sqlalchemy.orm import Session
from sqlalchemy import or_, desc

from models.lead import Lead
from models.employee import Employee
from models.activity import LeadActivity
from models.whatsapp import Conversation, WhatsAppMessage
from utils.phone import find_existing_lead_by_phone
from .contacts import sanitize_contact_name
from .schemas import SendMessageRequest
from .config import WhatsAppConfig
from .providers.cloud_api import MetaWhatsAppCloudProvider

logger = logging.getLogger("whatsapp_service")

class WhatsAppService:
    provider = MetaWhatsAppCloudProvider()

    @staticmethod
    def clean_phone(phone: str) -> str:
        if not phone:
            return ""
        digits = "".join(filter(str.isdigit, phone))
        return digits

    @classmethod
    def get_or_create_conversation(
        cls, 
        db: Session, 
        phone: str, 
        lead_id: Optional[int] = None, 
        assigned_to: Optional[int] = None
    ) -> Conversation:
        clean_p = cls.clean_phone(phone)
        
        # 1. Try to find by lead_id first if given
        conv = None
        if lead_id:
            conv = db.query(Conversation).filter(Conversation.lead_id == lead_id).first()
        
        # 2. If not found by lead_id, search by phone
        if not conv and clean_p:
            conv = db.query(Conversation).filter(Conversation.phone.like(f"%{clean_p[-10:]}")).first()

        # 3. Match a Lead if lead_id is missing. Phone numbers imported from
        # Excel are often stored with spaces or a country code, so compare the
        # normalized digits instead of relying on a plain LIKE query.
        matched_lead = None
        if lead_id:
            matched_lead = db.query(Lead).filter(Lead.id == lead_id).first()
        elif clean_p:
            matched_lead = find_existing_lead_by_phone(db, clean_p)

        effective_lead_id = matched_lead.id if matched_lead else lead_id
        effective_assigned = matched_lead.assigned_to if (matched_lead and matched_lead.assigned_to) else assigned_to

        lead_name = sanitize_contact_name(matched_lead.name if matched_lead else None, clean_p)
        existing_name = sanitize_contact_name(conv.contact_name if conv else None, clean_p)
        contact_name = lead_name or existing_name or clean_p

        if conv:
            # Sync metadata
            if not conv.lead_id and effective_lead_id:
                conv.lead_id = effective_lead_id
            if contact_name:
                conv.contact_name = contact_name
            if not conv.assigned_to and effective_assigned:
                conv.assigned_to = effective_assigned
            db.commit()
            return conv

        # Create new conversation
        conv = Conversation(
            lead_id=effective_lead_id,
            phone=clean_p or phone,
            contact_name=contact_name,
            assigned_to=effective_assigned,
            unread_count=0,
            is_archived=False,
            last_message_text="Conversation started",
            last_message_at=datetime.utcnow(),
            created_at=datetime.utcnow()
        )
        db.add(conv)
        db.commit()
        db.refresh(conv)
        return conv

    @staticmethod
    def _backfill_message_links(
        db: Session, conversation_id: int, lead_id: int
    ) -> None:
        """Attach messages stored before the conversation had a lead."""
        (
            db.query(WhatsAppMessage)
            .filter(
                WhatsAppMessage.conversation_id == conversation_id,
                WhatsAppMessage.lead_id.is_(None),
            )
            .update({WhatsAppMessage.lead_id: lead_id}, synchronize_session=False)
        )

    @classmethod
    def ensure_lead_for_conversation(
        cls,
        db: Session,
        conversation: Conversation,
        contact_name: Optional[str] = None,
        message_text: Optional[str] = None,
    ) -> Optional[int]:
        """Link an inbox conversation to a CRM lead, creating one if needed.

        Only inbound messages call this. The first message from a new WhatsApp
        contact creates a normal CRM lead (source ``WHATSAPP``); later messages
        reuse the link, so the inbox never creates one lead per message.
        """
        if conversation is None:
            return None
        if conversation.lead_id:
            return conversation.lead_id

        phone = cls.clean_phone(conversation.phone)
        if not phone:
            return None

        lead = find_existing_lead_by_phone(db, phone)

        if lead is None:
            from services.reinquiry_service import ReInquiryService

            display_name = sanitize_contact_name(
                contact_name or conversation.contact_name, phone
            )
            try:
                # Savepoint: a quota/permission error must not roll back the
                # inbound message that was already persisted by the caller.
                with db.begin_nested():
                    lead, _, _ = ReInquiryService.register_enquiry(
                        db=db,
                        enquiry_data={
                            "phone": phone,
                            "name": display_name or f"WhatsApp {phone[-6:]}",
                            "source": "WHATSAPP",
                            "requirement_notes": (
                                message_text or "Inbound WhatsApp message"
                            ).strip()[:500],
                        },
                        creator_name="WhatsApp Inbox",
                        commit=False,
                    )
                    db.flush()
                logger.info(
                    "Created WhatsApp inbox lead #%s for conversation #%s",
                    lead.id,
                    conversation.id,
                )
            except Exception as exc:
                logger.error(
                    "Could not create a lead for WhatsApp conversation #%s: %s",
                    conversation.id,
                    exc,
                    exc_info=True,
                )
                return None

        # Route a new WhatsApp enquiry to the dedicated WhatsApp lead owner.
        # This intentionally also covers an existing-but-unassigned lead that
        # first reaches the CRM through the WhatsApp inbox. Already owned leads
        # are never reassigned here.
        from services.lead_assignment_service import assign_whatsapp_lead_owner

        try:
            with db.begin_nested():
                assign_whatsapp_lead_owner(
                    db,
                    lead,
                    notes=(
                        "Assigned to the dedicated WhatsApp lead owner on "
                        "inbound WhatsApp conversation."
                    ),
                )
                db.flush()
        except Exception as exc:
            logger.error(
                "Could not apply WhatsApp lead ownership to lead #%s: %s",
                lead.id,
                exc,
                exc_info=True,
            )

        conversation.lead_id = lead.id
        if not conversation.assigned_to and lead.assigned_to:
            conversation.assigned_to = lead.assigned_to

        lead_name = sanitize_contact_name(lead.name, phone)
        if lead_name and not sanitize_contact_name(conversation.contact_name, phone):
            conversation.contact_name = lead_name

        # Backfill the link on messages that were stored before the lead existed
        # (including the message that triggered this call).
        cls._backfill_message_links(db, conversation.id, lead.id)
        db.commit()
        return lead.id

    @classmethod
    def backfill_conversation_links(cls, db: Session) -> Dict[str, int]:
        """Link existing inbox conversations to leads by normalized phone.

        Existing leads are always preferred. A new WHATSAPP lead is created
        only when the conversation already has an inbound message, matching the
        live webhook behavior. Outbound-only chats without a matching lead stay
        unlinked until the customer replies.
        """
        linked = 0
        created = 0
        skipped = 0
        conversations = (
            db.query(Conversation)
            .filter(Conversation.lead_id.is_(None))
            .order_by(Conversation.id.asc())
            .all()
        )

        for conversation in conversations:
            lead = find_existing_lead_by_phone(db, conversation.phone)
            if lead is not None:
                conversation.lead_id = lead.id
                if not conversation.assigned_to and lead.assigned_to:
                    conversation.assigned_to = lead.assigned_to

                lead_name = sanitize_contact_name(lead.name, conversation.phone)
                if lead_name and not sanitize_contact_name(
                    conversation.contact_name, conversation.phone
                ):
                    conversation.contact_name = lead_name

                cls._backfill_message_links(db, conversation.id, lead.id)
                linked += 1
                continue

            first_inbound = (
                db.query(WhatsAppMessage)
                .filter(
                    WhatsAppMessage.conversation_id == conversation.id,
                    WhatsAppMessage.direction == "INBOUND",
                )
                .order_by(WhatsAppMessage.id.asc())
                .first()
            )
            if first_inbound is None:
                skipped += 1
                continue

            lead_id = cls.ensure_lead_for_conversation(
                db,
                conversation,
                contact_name=conversation.contact_name,
                message_text=first_inbound.body,
            )
            if lead_id:
                created += 1
            else:
                skipped += 1

        db.commit()
        return {
            "scanned": len(conversations),
            "linked": linked,
            "created": created,
            "skipped": skipped,
        }

    @classmethod
    def send_outbound_message(
        cls, 
        db: Session, 
        req: SendMessageRequest, 
        sender_employee: Optional[Employee] = None
    ) -> Dict[str, Any]:
        target_phone = req.phone
        if not target_phone and req.lead_id:
            lead = db.query(Lead).filter(Lead.id == req.lead_id).first()
            if lead and lead.phone:
                target_phone = lead.phone

        if not target_phone:
            return {"success": False, "error": "Target phone number or lead ID required"}

        conv = cls.get_or_create_conversation(
            db=db, 
            phone=target_phone, 
            lead_id=req.lead_id, 
            assigned_to=sender_employee.id if sender_employee else None
        )

        # Call provider API
        msg_type = (req.message_type or "TEXT").upper()
        res = {}
        
        if not WhatsAppConfig.is_configured():
            logger.warning("WhatsApp API credentials not configured in .env")
            res = {"success": False, "error": "WhatsApp integration not configured in .env", "status": "FAILED"}
        elif msg_type == "TEXT":
            res = cls.provider.send_text_message(conv.phone, req.body or "")
        elif msg_type == "TEMPLATE":
            res = cls.provider.send_template_message(conv.phone, req.template_name or "hello_world", req.language_code or "en_US")
        elif msg_type in ["IMAGE", "DOCUMENT"]:
            res = cls.provider.send_media_message(conv.phone, msg_type, req.media_url or "", req.caption or req.body)
        else:
            res = cls.provider.send_text_message(conv.phone, req.body or "")

        msg_body = req.body or (f"Template: {req.template_name}" if req.template_name else "Media attachment")
        status_val = "SENT" if res.get("success") else "FAILED"

        # Save Message record
        msg = WhatsAppMessage(
            conversation_id=conv.id,
            lead_id=conv.lead_id,
            sender_employee_id=sender_employee.id if sender_employee else None,
            direction="OUTBOUND",
            message_type=msg_type,
            body=msg_body,
            media_url=req.media_url,
            caption=req.caption,
            template_name=req.template_name,
            provider_message_id=res.get("message_id"),
            status=status_val,
            sent_at=datetime.utcnow(),
            created_at=datetime.utcnow()
        )
        db.add(msg)

        # Update Conversation
        conv.last_message_text = f"You: {msg_body[:80]}"
        conv.last_message_at = datetime.utcnow()
        conv.updated_at = datetime.utcnow()
        db.commit()
        db.refresh(msg)

        # Record LeadActivity timeline if linked to lead
        if conv.lead_id:
            sender_name = sender_employee.name if sender_employee else "System"
            activity = LeadActivity(
                lead_id=conv.lead_id,
                performed_by=sender_employee.id if sender_employee else None,
                activity_type="WHATSAPP_SENT",
                description=f"{sender_name} sent WhatsApp ({msg_type}): {msg_body[:100]}",
                created_at=datetime.utcnow()
            )
            db.add(activity)
            db.commit()

        return {
            "success": res.get("success", False),
            "error": res.get("error"),
            "message_id": msg.id,
            "provider_message_id": res.get("message_id"),
            "status": status_val
        }

    @staticmethod
    def _extract_inbound_content(
        message: Dict[str, Any], msg_type: str
    ) -> tuple[str, Optional[str]]:
        """Return (body, media_url) for any Meta message type."""
        msg_type = (msg_type or "").upper()
        media_url = None

        if msg_type == "TEXT":
            return (message.get("text", {}).get("body") or ""), None

        if msg_type in ["IMAGE", "DOCUMENT", "AUDIO", "VIDEO", "STICKER"]:
            media_obj = message.get(msg_type.lower(), {})
            media_url = media_obj.get("id") or media_obj.get("link")
            body = media_obj.get("caption") or f"[{msg_type.title()} attachment]"
            return body, media_url

        if msg_type == "BUTTON":
            return (message.get("button") or {}).get("text") or "[Button reply]", None

        if msg_type == "INTERACTIVE":
            interactive = message.get("interactive") or {}
            reply = interactive.get("button_reply") or interactive.get("list_reply") or {}
            return reply.get("title") or "[Interactive reply]", None

        if msg_type == "REACTION":
            emoji = (message.get("reaction") or {}).get("emoji") or ""
            return f"[Reaction] {emoji}".strip(), None

        if msg_type == "LOCATION":
            location = message.get("location") or {}
            label = location.get("name") or location.get("address") or ""
            return f"[Location] {label}".strip(), None

        if msg_type == "CONTACTS":
            names = [
                ((contact.get("name") or {}).get("formatted_name") or "")
                for contact in (message.get("contacts") or [])
            ]
            return f"[Contact] {', '.join(name for name in names if name)}".strip(), None

        if msg_type == "UNSUPPORTED":
            # Meta sends error 131060 for the very first message from some
            # Click-to-WhatsApp users. The text is visible in the business app,
            # not in the webhook, so show a useful placeholder instead of the
            # raw "UNSUPPORTED" type.
            return "[Message not available in the CRM — open the WhatsApp Business app]", None

        return f"[{msg_type.title()} message]", None

    @classmethod
    def process_inbound_webhook_payload(cls, db: Session, payload: Dict[str, Any]):
        """Process Meta WhatsApp webhook payloads (messages & status receipts)."""
        try:
            entries = payload.get("entry", [])
            for entry in entries:
                changes = entry.get("changes", [])
                for change in changes:
                    value = change.get("value", {})
                    
                    # 1. Process Messages
                    messages = value.get("messages", [])
                    contacts = value.get("contacts", [])
                    sender_name = contacts[0].get("profile", {}).get("name") if contacts else None

                    for m in messages:
                        wamid = m.get("id")
                        from_phone = m.get("from")
                        msg_type_raw = m.get("type", "text").upper()

                        body_text, media_url = cls._extract_inbound_content(
                            m, msg_type_raw
                        )

                        # Get/Create conversation
                        conv = cls.get_or_create_conversation(db=db, phone=from_phone)
                        clean_sender_name = sanitize_contact_name(
                            sender_name, conv.phone
                        )
                        if clean_sender_name:
                            conv.contact_name = clean_sender_name

                        # Check if message already processed by provider_message_id
                        existing_msg = db.query(WhatsAppMessage).filter(WhatsAppMessage.provider_message_id == wamid).first()
                        if existing_msg:
                            continue

                        # Create inbound message record
                        msg = WhatsAppMessage(
                            conversation_id=conv.id,
                            lead_id=conv.lead_id,
                            direction="INBOUND",
                            message_type=msg_type_raw if msg_type_raw in ["TEXT", "IMAGE", "DOCUMENT", "TEMPLATE"] else "TEXT",
                            body=body_text,
                            media_url=media_url,
                            provider_message_id=wamid,
                            status="DELIVERED",
                            sent_at=datetime.utcnow(),
                            delivered_at=datetime.utcnow(),
                            created_at=datetime.utcnow()
                        )
                        db.add(msg)

                        conv.unread_count += 1
                        conv.last_message_text = body_text[:80]
                        conv.last_message_at = datetime.utcnow()
                        conv.updated_at = datetime.utcnow()
                        db.commit()

                        # Link the conversation to a CRM lead on the first
                        # inbound message. This creates the lead once and never
                        # duplicates it for subsequent messages.
                        if not conv.lead_id:
                            cls.ensure_lead_for_conversation(
                                db,
                                conv,
                                contact_name=clean_sender_name,
                                message_text=body_text,
                            )
                            if conv.lead_id:
                                msg.lead_id = conv.lead_id
                                db.commit()

                        # Log Lead Activity history
                        if conv.lead_id:
                            activity = LeadActivity(
                                lead_id=conv.lead_id,
                                performed_by=None,
                                activity_type="WHATSAPP_RECEIVED",
                                description=f"Received WhatsApp message from {conv.contact_name or from_phone}: {body_text[:100]}",
                                created_at=datetime.utcnow()
                            )
                            db.add(activity)
                            db.commit()

                    # 2. Process Status Updates (sent, delivered, read, failed)
                    statuses = value.get("statuses", [])
                    for st in statuses:
                        wamid = st.get("id")
                        st_name = st.get("status", "").upper() # SENT, DELIVERED, READ, FAILED
                        
                        target_msg = db.query(WhatsAppMessage).filter(WhatsAppMessage.provider_message_id == wamid).first()
                        if target_msg:
                            target_msg.status = st_name
                            if st_name == "DELIVERED":
                                target_msg.delivered_at = datetime.utcnow()
                            elif st_name == "READ":
                                target_msg.read_at = datetime.utcnow()
                            db.commit()
        except Exception as e:
            logger.error(f"Error processing WhatsApp webhook payload: {e}")

    @staticmethod
    def list_conversations(
        db: Session, 
        filter_tab: str = "all", 
        search: Optional[str] = None, 
        current_emp_id: Optional[int] = None
    ) -> List[Conversation]:
        query = db.query(Conversation)

        if filter_tab == "unread":
            query = query.filter(Conversation.unread_count > 0)
        elif filter_tab == "my" and current_emp_id:
            query = query.filter(Conversation.assigned_to == current_emp_id)
        elif filter_tab == "archived":
            query = query.filter(Conversation.is_archived == True)
        else:
            query = query.filter(Conversation.is_archived == False)

        if search:
            fmt = f"%{search}%"
            query = query.filter(
                or_(
                    Conversation.contact_name.ilike(fmt),
                    Conversation.phone.ilike(fmt),
                    Conversation.last_message_text.ilike(fmt)
                )
            )

        return query.order_by(desc(Conversation.last_message_at)).all()
