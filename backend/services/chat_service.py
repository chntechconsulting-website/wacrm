"""Authorization, persistence and serialization for Internal Team Chat.

Access is derived from the existing CRM data, never from a client-supplied
team id:

* Department channels are private to active employees of that department.
* Registered-team channels are private to that manager's reporting hierarchy.
* Direct conversations are allowed only between employees who still share a
  private department/team channel, or between an admin and any chat-eligible
  employee.
* Administrators get oversight membership in every private department/team
  channel and may send messages there. Direct messages between two other
  employees stay private: an admin only sees DMs they participate in.
* Business Development follows the same department isolation as the rest of
  the CRM: only BD employees see the BD channel and BD direct messages.

Every read path calls ``assert_channel_access``. The membership table speeds up
listing/unread counts, while the live Employee/Team check is the security
boundary, so a stale row cannot preserve access after a transfer.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from fastapi import HTTPException, status
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from config import settings
from models.chat import (
    ChatChannel,
    ChatChannelMember,
    ChatMessage,
    ChatMessageAttachment,
    ChatMessageMention,
    ChatNotification,
    ChatPinnedMessage,
    ChatReadReceipt,
)
from models.employee import Employee
from models.team import Team
from models.user import User
from services.chat_ws_manager import internal_chat_ws_manager
from services.hierarchy_service import (
    DEPT_ADMINISTRATION,
    DEPT_BUSINESS_DEVELOPMENT,
    DEPT_FINANCE,
    DEPT_SALES,
    DEPT_SUPPORT,
    ROLE_ADMIN,
    ROLE_BD_MANAGER,
    ROLE_META_REVIEWER,
    ROLE_SALES_MANAGER,
    ROLE_SUPPORT_MANAGER,
    get_department_for_role,
    normalize_department,
    normalize_role,
)
from services.tenant_context import (
    ensure_tenant_scope,
    get_session_tenant,
    set_session_tenant,
    tenant_of,
)

MAX_MESSAGE_LENGTH = 4000
MAX_ATTACHMENTS_PER_MESSAGE = 10
DEFAULT_PAGE_SIZE = 40

MANAGER_ROLES = {
    ROLE_SALES_MANAGER,
    ROLE_SUPPORT_MANAGER,
    ROLE_BD_MANAGER,
    "MANAGER",
}

DEPARTMENT_CHANNEL_DEFINITIONS = (
    (DEPT_SALES, "Sales Team"),
    (DEPT_SUPPORT, "Support Team"),
    (DEPT_FINANCE, "Finance Team"),
    (DEPT_BUSINESS_DEVELOPMENT, "Business Development Team"),
)

ALLOWED_PRIVATE_DEPARTMENTS = {dept for dept, _ in DEPARTMENT_CHANNEL_DEFINITIONS}

_MENTION_USERNAME_RE = re.compile(r"(?<![\w@])@([A-Za-z0-9_.\-]{2,100})")
_MENTION_QUOTED_RE = re.compile(r'@"([^"\n]{1,100})"')
_WHITESPACE_RE = re.compile(r"\s+")

logger = logging.getLogger("internal_chat")


def utcnow() -> datetime:
    return datetime.utcnow()


def serialize_dt(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def employee_department(employee: Optional[Employee]) -> Optional[str]:
    if not employee:
        return None
    explicit = normalize_department(getattr(employee, "department", None))
    if explicit:
        return explicit
    return normalize_department(get_department_for_role(getattr(employee, "role", None)))


def is_chat_admin(employee: Optional[Employee]) -> bool:
    """Admins get oversight access to every department/team channel."""
    return bool(
        employee
        and (employee.status or "ACTIVE").upper() == "ACTIVE"
        and normalize_role(employee.role) == ROLE_ADMIN
    )


def is_chat_eligible(employee: Optional[Employee]) -> bool:
    """True for active operational staff and for oversight admins."""
    if not employee:
        return False
    if (employee.status or "ACTIVE").upper() != "ACTIVE":
        return False
    role = normalize_role(employee.role)
    if role == ROLE_ADMIN:
        return True
    if role == ROLE_META_REVIEWER:
        return False
    department = employee_department(employee)
    return bool(department and department in ALLOWED_PRIVATE_DEPARTMENTS)


def enforce_chat_tenant(db: Session) -> None:
    """Turn on tenant filtering for this chat request/session.

    The CRM deployment still permits ``TENANT_ENFORCEMENT=false`` while the
    Phase 3 rollout completes, so chat must opt in explicitly. Every chat read
    and write then stays inside the authenticated user's tenant even before
    global enforcement is switched on.
    """
    tenant = get_session_tenant(db)
    if tenant:
        set_session_tenant(db, tenant, enforce=True)


def get_employee_for_user(db: Session, user: User) -> Optional[Employee]:
    if not user:
        return None
    enforce_chat_tenant(db)
    return db.query(Employee).filter(Employee.user_id == user.id).first()


def _channel_recipient_rows(
    db: Session,
    channel: ChatChannel,
) -> List[Tuple[ChatChannelMember, Employee, User]]:
    rows = (
        db.query(ChatChannelMember, Employee, User)
        .join(Employee, Employee.id == ChatChannelMember.employee_id)
        .join(User, User.id == Employee.user_id)
        .filter(
            ChatChannelMember.channel_id == channel.id,
            (Employee.status == "ACTIVE"),
            User.is_active.is_(True),
        )
        .all()
    )
    result: List[Tuple[ChatChannelMember, Employee, User]] = []
    for member, employee, user in rows:
        if channel_access_allowed(db, employee, channel):
            result.append((member, employee, user))
    return result


def channel_recipient_users(
    db: Session, channel: ChatChannel
) -> List[Tuple[ChatChannelMember, Employee, User]]:
    return _channel_recipient_rows(db, channel)


def channel_recipient_user_ids(
    db: Session,
    channel: ChatChannel,
    exclude_employee_id: Optional[int] = None,
) -> List[int]:
    return sorted(
        {
            int(user.id)
            for _member, employee, user in _channel_recipient_rows(db, channel)
            if exclude_employee_id is None or int(employee.id) != int(exclude_employee_id)
        }
    )


def channel_name_for_employee(channel: ChatChannel, employee: Employee, db: Session) -> str:
    if channel.channel_type != "DIRECT":
        return channel.name
    others = (
        db.query(Employee)
        .join(ChatChannelMember, ChatChannelMember.employee_id == Employee.id)
        .filter(
            ChatChannelMember.channel_id == channel.id,
            Employee.id != employee.id,
        )
        .all()
    )
    names = [other.name for other in others if other.name]
    return ", ".join(names) if names else "Direct message"


def _team_descendant_ids(db: Session, manager_employee_id: int) -> Set[int]:
    descendants: Set[int] = set()
    queue: List[int] = [int(manager_employee_id)]
    while queue:
        current = queue.pop(0)
        children = (
            db.query(Employee.id)
            .filter(Employee.manager_id == current)
            .all()
        )
        for (child_id,) in children:
            if child_id in descendants:
                continue
            descendants.add(int(child_id))
            queue.append(int(child_id))
    return descendants


def _is_team_member(db: Session, employee: Employee, team: Team) -> bool:
    if not team or (team.status or "ACTIVE").upper() != "ACTIVE":
        return False
    if employee_department(employee) != normalize_department(team.department):
        return False
    if int(employee.id) == int(team.manager_id):
        return True

    visited: Set[int] = set()
    current_id = getattr(employee, "manager_id", None)
    for _ in range(50):
        if not current_id or current_id in visited:
            return False
        visited.add(int(current_id))
        if int(current_id) == int(team.manager_id):
            return True
        manager = db.query(Employee).filter(Employee.id == current_id).first()
        if not manager:
            return False
        current_id = manager.manager_id
    return False


def _registered_team_channel_members(
    db: Session, team: Team
) -> Dict[int, str]:
    manager = db.query(Employee).filter(Employee.id == team.manager_id).first()
    if not manager or not is_chat_eligible(manager):
        return {}
    department = normalize_department(team.department)
    if employee_department(manager) != department:
        return {}

    desired: Dict[int, str] = {int(manager.id): "MANAGER"}
    for descendant_id in _team_descendant_ids(db, manager.id):
        employee = db.query(Employee).filter(Employee.id == descendant_id).first()
        if not employee or not is_chat_eligible(employee):
            continue
        if employee_department(employee) != department:
            continue
        desired[int(employee.id)] = "MEMBER"
    return desired


def sync_chat_channels(db: Session) -> Dict[str, int]:
    """Idempotently create/repair auto channels and memberships.

    Direct-message memberships are removed when the two employees no longer
    share a private department/team, while the message history stays in the
    database for audit. Access cannot be restored without the same check.
    """
    ensure_tenant_scope(db)
    enforce_chat_tenant(db)

    employees = (
        db.query(Employee)
        .filter(Employee.status == "ACTIVE")
        .all()
    )
    eligible = [employee for employee in employees if is_chat_eligible(employee)]
    chat_admins = [
        employee
        for employee in eligible
        if is_chat_admin(employee) and employee.user_id
    ]

    desired: Dict[int, Dict[int, str]] = {}
    channel_specs: List[dict] = []

    for department, channel_name in DEPARTMENT_CHANNEL_DEFINITIONS:
        members = {
            int(employee.id): (
                "MANAGER"
                if normalize_role(employee.role) in MANAGER_ROLES
                else "MEMBER"
            )
            for employee in eligible
            if employee_department(employee) == department
        }
        if not members:
            continue
        members.update({int(admin.id): "ADMIN" for admin in chat_admins})
        channel_specs.append(
            {
                "auto_key": f"department:{department}",
                "name": channel_name,
                "channel_type": "DEPARTMENT",
                "department": department,
                "members": members,
            }
        )

    teams = db.query(Team).filter(Team.status == "ACTIVE").all()
    active_team_ids: Set[int] = set()
    for team in teams:
        department = normalize_department(team.department)
        if department not in (DEPT_SALES, DEPT_SUPPORT):
            continue
        members = _registered_team_channel_members(db, team)
        if not members:
            continue
        members.update({int(admin.id): "ADMIN" for admin in chat_admins})
        active_team_ids.add(int(team.id))
        channel_specs.append(
            {
                "auto_key": f"team:{team.id}",
                "name": (team.name or f"Team {team.id}").strip(),
                "channel_type": "TEAM",
                "department": department,
                "team_id": int(team.id),
                "manager_employee_id": int(team.manager_id),
                "description": team.description,
                "members": members,
            }
        )

    channels = (
        db.query(ChatChannel)
        .filter(ChatChannel.channel_type.in_(("DEPARTMENT", "TEAM")))
        .all()
    )
    channel_by_key = {channel.auto_key: channel for channel in channels}
    created = 0

    for spec in channel_specs:
        channel = channel_by_key.get(spec["auto_key"])
        if channel is None:
            channel = ChatChannel(
                name=spec["name"],
                auto_key=spec["auto_key"],
                channel_type=spec["channel_type"],
                department=spec.get("department"),
                team_id=spec.get("team_id"),
                manager_employee_id=spec.get("manager_employee_id"),
                description=spec.get("description"),
                is_private=True,
                is_archived=False,
            )
            db.add(channel)
            db.flush()
            channel_by_key[spec["auto_key"]] = channel
            created += 1
        else:
            channel.name = spec["name"]
            channel.department = spec.get("department")
            channel.team_id = spec.get("team_id")
            channel.manager_employee_id = spec.get("manager_employee_id")
            channel.description = spec.get("description")
            channel.is_archived = False
        desired[int(channel.id)] = {int(k): v for k, v in spec["members"].items()}

    # Archive team channels whose registered team was deleted/inactivated.
    for channel in channels:
        if channel.channel_type == "TEAM" and channel.team_id not in active_team_ids:
            channel.is_archived = True
            desired.pop(int(channel.id), None)

    removed = 0
    added = 0
    for channel in channel_by_key.values():
        desired_members = desired.get(int(channel.id), {})
        existing_members = (
            db.query(ChatChannelMember)
            .filter(ChatChannelMember.channel_id == channel.id)
            .all()
        )
        existing_by_employee = {int(m.employee_id): m for m in existing_members}

        for employee_id, member_role in desired_members.items():
            member = existing_by_employee.get(employee_id)
            employee = db.query(Employee).filter(Employee.id == employee_id).first()
            if member is None:
                db.add(
                    ChatChannelMember(
                        channel_id=channel.id,
                        employee_id=employee_id,
                        user_id=employee.user_id if employee else None,
                        member_role=member_role,
                        source="AUTO",
                    )
                )
                added += 1
            else:
                member.user_id = employee.user_id if employee else member.user_id
                member.member_role = member_role
                if member.source != "MANUAL":
                    member.source = "AUTO"

        for member in existing_members:
            if int(member.employee_id) not in desired_members:
                db.delete(member)
                removed += 1

    # Direct conversations remain in the database, but membership is removed
    # as soon as the pair no longer shares an authorised department/team.
    direct_channels = (
        db.query(ChatChannel)
        .filter(ChatChannel.channel_type == "DIRECT")
        .all()
    )
    direct_removed = 0
    for channel in direct_channels:
        members = (
            db.query(ChatChannelMember, Employee)
            .join(Employee, Employee.id == ChatChannelMember.employee_id)
            .filter(ChatChannelMember.channel_id == channel.id)
            .all()
        )
        if len(members) != 2:
            for member, _employee in members:
                db.delete(member)
                direct_removed += 1
            continue
        (m1, e1), (m2, e2) = members
        if not employees_share_private_scope(db, e1, e2):
            db.delete(m1)
            db.delete(m2)
            direct_removed += 2
        else:
            m1.user_id = e1.user_id
            m2.user_id = e2.user_id

    db.commit()
    return {
        "channels_created": created,
        "members_added": added,
        "members_removed": removed + direct_removed,
    }


def employees_share_private_scope(
    db: Session,
    employee_a: Optional[Employee],
    employee_b: Optional[Employee],
) -> bool:
    if not employee_a or not employee_b:
        return False
    if int(employee_a.id) == int(employee_b.id):
        return False
    if not is_chat_eligible(employee_a) or not is_chat_eligible(employee_b):
        return False
    if is_chat_admin(employee_a) or is_chat_admin(employee_b):
        # Admins may open a direct conversation with any chat-eligible
        # employee. This does not expose DMs between other employees.
        return True
    if employee_department(employee_a) != employee_department(employee_b):
        return False

    # The shared department channel is itself an authorised private channel.
    # Registered-team membership is a stricter subset of the same department,
    # so the department comparison is sufficient and remains correct when a
    # team is renamed or re-registered.
    return employee_department(employee_a) in ALLOWED_PRIVATE_DEPARTMENTS


def channel_access_allowed(
    db: Session,
    employee: Optional[Employee],
    channel: Optional[ChatChannel],
) -> bool:
    if not employee or not channel or channel.is_archived:
        return False
    if not is_chat_eligible(employee):
        return False
    if tenant_of(channel) != tenant_of(employee):
        return False

    if is_chat_admin(employee) and channel.channel_type in (
        "DEPARTMENT",
        "TEAM",
    ):
        # Admin oversight: view and reply in every private team channel.
        # Direct conversations remain participant-only.
        return True

    if channel.channel_type == "DEPARTMENT":
        return employee_department(employee) == normalize_department(channel.department)

    if channel.channel_type == "TEAM":
        team = (
            db.query(Team)
            .filter(Team.id == channel.team_id)
            .first()
            if channel.team_id
            else None
        )
        return bool(team and _is_team_member(db, employee, team))

    if channel.channel_type == "DIRECT":
        members = (
            db.query(ChatChannelMember, Employee)
            .join(Employee, Employee.id == ChatChannelMember.employee_id)
            .filter(
                ChatChannelMember.channel_id == channel.id,
                ChatChannelMember.employee_id.in_(
                    [
                        int(employee.id),
                    ]
                ),
            )
            .all()
        )
        if not members:
            return False
        other = (
            db.query(ChatChannelMember, Employee)
            .join(Employee, Employee.id == ChatChannelMember.employee_id)
            .filter(
                ChatChannelMember.channel_id == channel.id,
                ChatChannelMember.employee_id != employee.id,
            )
            .first()
        )
        if not other:
            return False
        _other_member, other_employee = other
        return employees_share_private_scope(db, employee, other_employee)

    return False


def assert_channel_access(
    db: Session,
    user: User,
    channel_id: int,
) -> Tuple[ChatChannel, Employee, ChatChannelMember]:
    """Authoritative access check used by every channel/message endpoint."""
    employee = get_employee_for_user(db, user)
    if not employee or (employee.status or "ACTIVE").upper() != "ACTIVE":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not an authorised member of this conversation.",
        )

    channel = db.query(ChatChannel).filter(ChatChannel.id == int(channel_id)).first()
    if not channel or channel.is_archived:
        raise HTTPException(status_code=404, detail="Conversation not found.")

    member = (
        db.query(ChatChannelMember)
        .filter(
            ChatChannelMember.channel_id == channel.id,
            ChatChannelMember.employee_id == employee.id,
        )
        .first()
    )

    allowed = channel_access_allowed(db, employee, channel)
    if not allowed:
        if member is not None:
            db.delete(member)
            db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have access to this conversation.",
        )

    if member is None:
        if channel.channel_type != "DIRECT":
            member = ChatChannelMember(
                channel_id=channel.id,
                employee_id=employee.id,
                user_id=employee.user_id,
                member_role=(
                    "MANAGER"
                    if normalize_role(employee.role) in MANAGER_ROLES
                    else "MEMBER"
                ),
                source="AUTO",
            )
            db.add(member)
            db.commit()
            db.refresh(member)
        else:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You are not a member of this conversation.",
            )

    return channel, employee, member


def list_accessible_channels(
    db: Session, user: User, sync: bool = True
) -> List[Tuple[ChatChannel, ChatChannelMember, Employee]]:
    if sync:
        sync_chat_channels(db)
    employee = get_employee_for_user(db, user)
    if not employee or not is_chat_eligible(employee):
        return []

    rows = (
        db.query(ChatChannel, ChatChannelMember)
        .join(ChatChannelMember, ChatChannelMember.channel_id == ChatChannel.id)
        .filter(
            ChatChannelMember.employee_id == employee.id,
            ChatChannel.is_archived.is_(False),
        )
        .order_by(ChatChannel.last_message_at.desc(), ChatChannel.id.desc())
        .all()
    )
    result = []
    for channel, member in rows:
        if channel_access_allowed(db, employee, channel):
            result.append((channel, member, employee))
    return result


def get_channel_if_accessible_by_user(
    db: Session, user: User, channel_id: int
) -> Tuple[ChatChannel, Employee, ChatChannelMember]:
    return assert_channel_access(db, user, channel_id)


def create_or_get_direct_channel(
    db: Session,
    user: User,
    target_employee_id: int,
) -> ChatChannel:
    employee = get_employee_for_user(db, user)
    target = (
        db.query(Employee)
        .filter(Employee.id == int(target_employee_id))
        .first()
    )
    if not employee or not target:
        raise HTTPException(status_code=404, detail="Employee not found.")
    if not target.user_id:
        raise HTTPException(
            status_code=400,
            detail="This employee does not have an active chat login.",
        )
    if not is_chat_eligible(employee) or not is_chat_eligible(target):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Direct messages are limited to members of private team channels.",
        )
    if not employees_share_private_scope(db, employee, target):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not share an authorised team with this employee.",
        )

    low, high = sorted((int(employee.id), int(target.id)))
    auto_key = f"direct:{low}:{high}"
    channel = (
        db.query(ChatChannel)
        .filter(ChatChannel.auto_key == auto_key)
        .first()
    )
    if channel is None:
        channel = ChatChannel(
            name="Direct message",
            auto_key=auto_key,
            channel_type="DIRECT",
            department=employee_department(employee),
            is_private=True,
            is_archived=False,
            created_by_employee_id=employee.id,
        )
        db.add(channel)
        db.flush()
    else:
        channel.is_archived = False

    for participant in (employee, target):
        member = (
            db.query(ChatChannelMember)
            .filter(
                ChatChannelMember.channel_id == channel.id,
                ChatChannelMember.employee_id == participant.id,
            )
            .first()
        )
        if member is None:
            db.add(
                ChatChannelMember(
                    channel_id=channel.id,
                    employee_id=participant.id,
                    user_id=participant.user_id,
                    member_role="MEMBER",
                    source="AUTO",
                )
            )
        else:
            member.user_id = participant.user_id
    db.commit()
    db.refresh(channel)
    return channel


def _employee_payload(employee: Optional[Employee]) -> Optional[dict]:
    if not employee:
        return None
    return {
        "id": employee.id,
        "user_id": employee.user_id,
        "name": employee.name,
        "username": employee.username,
        "email": employee.email,
        "role": normalize_role(employee.role),
        "department": employee_department(employee),
        "photo_url": employee.photo_url,
        "status": (employee.status or "ACTIVE").upper(),
        "online": internal_chat_ws_manager.is_employee_online(employee.id),
    }


def _member_employee_map(
    db: Session, employee_ids: Iterable[int]
) -> Dict[int, Employee]:
    ids = sorted({int(eid) for eid in employee_ids if eid})
    if not ids:
        return {}
    return {
        int(employee.id): employee
        for employee in db.query(Employee).filter(Employee.id.in_(ids)).all()
    }


def _last_message(
    db: Session, channel: ChatChannel
) -> Optional[ChatMessage]:
    return (
        db.query(ChatMessage)
        .filter(
            ChatMessage.channel_id == channel.id,
            ChatMessage.is_deleted.is_(False),
        )
        .order_by(ChatMessage.id.desc())
        .first()
    )


def unread_count_for_member(
    db: Session,
    member: ChatChannelMember,
    employee: Employee,
) -> int:
    query = db.query(func.count(ChatMessage.id)).filter(
        ChatMessage.channel_id == member.channel_id,
        ChatMessage.sender_employee_id != employee.id,
        ChatMessage.is_deleted.is_(False),
    )
    if member.last_read_message_id:
        query = query.filter(ChatMessage.id > int(member.last_read_message_id))
    return int(query.scalar() or 0)


def channel_payload(
    db: Session,
    channel: ChatChannel,
    member: ChatChannelMember,
    employee: Employee,
    include_last_message: bool = True,
) -> dict:
    member_count = (
        db.query(func.count(ChatChannelMember.id))
        .filter(ChatChannelMember.channel_id == channel.id)
        .scalar()
        or 0
    )
    pinned_count = (
        db.query(func.count(ChatPinnedMessage.id))
        .join(ChatMessage, ChatMessage.id == ChatPinnedMessage.message_id)
        .filter(
            ChatPinnedMessage.channel_id == channel.id,
            ChatMessage.is_deleted.is_(False),
        )
        .scalar()
        or 0
    )
    last_message = _last_message(db, channel) if include_last_message else None
    last_sender = (
        db.query(Employee).filter(Employee.id == last_message.sender_employee_id).first()
        if last_message and last_message.sender_employee_id
        else None
    )
    other_employee = None
    if channel.channel_type == "DIRECT":
        other = (
            db.query(Employee)
            .join(ChatChannelMember, ChatChannelMember.employee_id == Employee.id)
            .filter(
                ChatChannelMember.channel_id == channel.id,
                Employee.id != employee.id,
            )
            .first()
        )
        other_employee = _employee_payload(other)

    return {
        "id": channel.id,
        "name": channel_name_for_employee(channel, employee, db),
        "stored_name": channel.name,
        "type": channel.channel_type,
        "department": channel.department,
        "team_id": channel.team_id,
        "manager_employee_id": channel.manager_employee_id,
        "description": channel.description,
        "is_private": bool(channel.is_private),
        "is_muted": bool(member.is_muted),
        "last_read_message_id": member.last_read_message_id,
        "unread_count": unread_count_for_member(db, member, employee),
        "pinned_count": int(pinned_count),
        "member_count": int(member_count),
        "other_employee": other_employee,
        "last_message": (
            {
                "id": last_message.id,
                "body": "" if last_message.is_deleted else (last_message.body or ""),
                "sender_name": last_sender.name if last_sender else "System",
                "created_at": serialize_dt(last_message.created_at),
                "has_attachment": bool(
                    db.query(ChatMessageAttachment.id)
                    .filter(ChatMessageAttachment.message_id == last_message.id)
                    .first()
                ),
            }
            if last_message
            else None
        ),
        "last_message_at": serialize_dt(channel.last_message_at),
        "created_at": serialize_dt(channel.created_at),
    }


def channel_members_payload(
    db: Session, channel: ChatChannel
) -> List[dict]:
    rows = (
        db.query(ChatChannelMember, Employee)
        .join(Employee, Employee.id == ChatChannelMember.employee_id)
        .filter(ChatChannelMember.channel_id == channel.id)
        .order_by(Employee.name.asc())
        .all()
    )
    result = []
    for member, employee in rows:
        if not channel_access_allowed(db, employee, channel):
            continue
        payload = _employee_payload(employee) or {}
        payload.update(
            {
                "member_role": member.member_role,
                "is_muted": bool(member.is_muted),
                "last_seen_at": serialize_dt(member.last_seen_at),
                "joined_at": serialize_dt(member.joined_at),
            }
        )
        result.append(payload)
    return result


def _attachment_payload(attachment: ChatMessageAttachment) -> dict:
    return {
        "id": attachment.id,
        "file_name": attachment.original_name,
        "mime_type": attachment.mime_type or "application/octet-stream",
        "file_size": int(attachment.file_size or 0),
        "type": attachment.attachment_type,
        "is_image": (attachment.mime_type or "").lower().startswith("image/"),
        "url": f"/api/internal-chat/attachments/{attachment.id}",
        "download_url": f"/api/internal-chat/attachments/{attachment.id}?download=1",
        "created_at": serialize_dt(attachment.created_at),
    }


def _message_batch_metadata(
    db: Session, messages: Sequence[ChatMessage]
) -> dict:
    message_ids = [int(message.id) for message in messages]
    if not message_ids:
        return {
            "attachments": {},
            "mentions": {},
            "pins": {},
            "replies": {},
            "read_receipts": [],
        }

    attachments: Dict[int, List[ChatMessageAttachment]] = {}
    for attachment in (
        db.query(ChatMessageAttachment)
        .filter(ChatMessageAttachment.message_id.in_(message_ids))
        .order_by(ChatMessageAttachment.id.asc())
        .all()
    ):
        attachments.setdefault(int(attachment.message_id), []).append(attachment)

    mentions: Dict[int, List[dict]] = {}
    mention_rows = (
        db.query(ChatMessageMention, Employee)
        .join(Employee, Employee.id == ChatMessageMention.mentioned_employee_id)
        .filter(ChatMessageMention.message_id.in_(message_ids))
        .all()
    )
    for mention, employee in mention_rows:
        mentions.setdefault(int(mention.message_id), []).append(
            {
                "employee_id": employee.id,
                "name": employee.name,
                "username": employee.username,
            }
        )

    pins: Dict[int, ChatPinnedMessage] = {}
    for pin in (
        db.query(ChatPinnedMessage)
        .filter(ChatPinnedMessage.message_id.in_(message_ids))
        .all()
    ):
        pins[int(pin.message_id)] = pin

    reply_ids = sorted(
        {
            int(message.reply_to_message_id)
            for message in messages
            if message.reply_to_message_id
        }
    )
    replies: Dict[int, dict] = {}
    if reply_ids:
        reply_rows = (
            db.query(ChatMessage, Employee)
            .outerjoin(Employee, Employee.id == ChatMessage.sender_employee_id)
            .filter(ChatMessage.id.in_(reply_ids))
            .all()
        )
        for reply_message, sender in reply_rows:
            replies[int(reply_message.id)] = {
                "id": reply_message.id,
                "body": (
                    "This message was deleted"
                    if reply_message.is_deleted
                    else (reply_message.body or "")
                ),
                "sender_name": sender.name if sender else "System",
                "is_deleted": bool(reply_message.is_deleted),
            }

    channel_ids = sorted({int(message.channel_id) for message in messages})
    read_receipts = (
        db.query(ChatReadReceipt, Employee)
        .join(Employee, Employee.id == ChatReadReceipt.employee_id)
        .filter(ChatReadReceipt.channel_id.in_(channel_ids))
        .all()
        if channel_ids
        else []
    )

    return {
        "attachments": attachments,
        "mentions": mentions,
        "pins": pins,
        "replies": replies,
        "read_receipts": read_receipts,
    }


def serialize_messages(
    db: Session,
    channel: ChatChannel,
    messages: Sequence[ChatMessage],
    current_employee: Employee,
) -> List[dict]:
    metadata = _message_batch_metadata(db, messages)
    sender_ids = {
        int(message.sender_employee_id)
        for message in messages
        if message.sender_employee_id
    }
    senders = _member_employee_map(db, sender_ids)
    pinner_ids = {
        int(pin.pinned_by_employee_id)
        for pin in metadata["pins"].values()
        if pin.pinned_by_employee_id
    }
    pinners = _member_employee_map(db, pinner_ids)

    result = []
    for message in messages:
        sender = senders.get(int(message.sender_employee_id)) if message.sender_employee_id else None
        is_mine = bool(
            message.sender_employee_id
            and int(message.sender_employee_id) == int(current_employee.id)
        )
        read_by = []
        for receipt, reader in metadata["read_receipts"]:
            if int(receipt.channel_id) != int(channel.id):
                continue
            if int(receipt.employee_id) == int(message.sender_employee_id or 0):
                continue
            if receipt.last_read_message_id and int(receipt.last_read_message_id) >= int(message.id):
                read_by.append(
                    {
                        "employee_id": reader.id,
                        "name": reader.name,
                        "read_at": serialize_dt(receipt.read_at),
                    }
                )
        pin = metadata["pins"].get(int(message.id))
        pinner = (
            pinners.get(int(pin.pinned_by_employee_id))
            if pin and pin.pinned_by_employee_id
            else None
        )
        result.append(
            {
                "id": message.id,
                "channel_id": message.channel_id,
                "type": message.message_type,
                "body": (
                    ""
                    if message.is_deleted
                    else (message.body or "")
                ),
                "created_at": serialize_dt(message.created_at),
                "updated_at": serialize_dt(message.updated_at),
                "is_edited": bool(message.is_edited),
                "edited_at": serialize_dt(message.edited_at),
                "is_deleted": bool(message.is_deleted),
                "is_mine": is_mine,
                "sender": _employee_payload(sender),
                "reply_to": metadata["replies"].get(int(message.reply_to_message_id or 0)),
                "attachments": [
                    _attachment_payload(attachment)
                    for attachment in metadata["attachments"].get(int(message.id), [])
                ],
                "mentions": metadata["mentions"].get(int(message.id), []),
                "read_by": read_by,
                "read_by_count": len(read_by),
                "is_pinned": pin is not None,
                "pinned_at": serialize_dt(pin.pinned_at) if pin else None,
                "pinned_by": (
                    {
                        "employee_id": pinner.id,
                        "name": pinner.name,
                        "pinned_at": serialize_dt(pin.pinned_at),
                    }
                    if pin and pinner
                    else None
                ),
            }
        )
    return result


def serialize_message(
    db: Session, channel: ChatChannel, message: ChatMessage, current_employee: Employee
) -> dict:
    return serialize_messages(db, channel, [message], current_employee)[0]


def _validate_message_body(body: Optional[str]) -> str:
    text = (body or "").strip()
    if len(text) > MAX_MESSAGE_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=f"Message cannot exceed {MAX_MESSAGE_LENGTH} characters.",
        )
    return text


def _extract_mentions(
    db: Session, channel: ChatChannel, body: str
) -> List[Employee]:
    if not body or "@" not in body:
        return []

    member_employees = [
        employee
        for member, employee in (
            db.query(ChatChannelMember, Employee)
            .join(Employee, Employee.id == ChatChannelMember.employee_id)
            .filter(ChatChannelMember.channel_id == channel.id)
            .all()
        )
        if channel_access_allowed(db, employee, channel)
    ]
    by_username = {
        (employee.username or "").lower(): employee
        for employee in member_employees
        if employee.username
    }
    by_name = {
        (employee.name or "").strip().lower(): employee
        for employee in member_employees
        if employee.name
    }

    found: Dict[int, Employee] = {}
    for token in _MENTION_USERNAME_RE.findall(body):
        employee = by_username.get(token.lower())
        if employee:
            found[int(employee.id)] = employee
    for token in _MENTION_QUOTED_RE.findall(body):
        lowered = token.strip().lower()
        employee = by_name.get(lowered) or by_username.get(lowered)
        if employee:
            found[int(employee.id)] = employee
    return sorted(found.values(), key=lambda item: item.id)


def _notification_preview(message: ChatMessage) -> str:
    if message.body:
        return _WHITESPACE_RE.sub(" ", message.body).strip()[:300]
    if message.message_type == "IMAGE":
        return "Sent an image"
    return "Sent an attachment"


@dataclass
class MessageCreationResult:
    message: ChatMessage
    notifications: List[ChatNotification]
    notification_user_ids: List[int]
    event_user_ids: List[int]
    mentioned_employee_ids: List[int]


def create_message(
    db: Session,
    user: User,
    employee: Employee,
    channel: ChatChannel,
    body: Optional[str],
    reply_to_message_id: Optional[int] = None,
    attachment_ids: Optional[Sequence[int]] = None,
    client_nonce: Optional[str] = None,
) -> MessageCreationResult:
    text = _validate_message_body(body)
    attachment_ids = [int(value) for value in (attachment_ids or [])]

    if len(attachment_ids) > MAX_ATTACHMENTS_PER_MESSAGE:
        raise HTTPException(
            status_code=400,
            detail=f"At most {MAX_ATTACHMENTS_PER_MESSAGE} attachments are allowed.",
        )

    attachments: List[ChatMessageAttachment] = []
    if attachment_ids:
        attachments = (
            db.query(ChatMessageAttachment)
            .filter(
                ChatMessageAttachment.id.in_(attachment_ids),
                ChatMessageAttachment.channel_id == channel.id,
                ChatMessageAttachment.uploaded_by_employee_id == employee.id,
                ChatMessageAttachment.message_id.is_(None),
            )
            .all()
        )
        if len(attachments) != len(set(attachment_ids)):
            raise HTTPException(
                status_code=400,
                detail="One or more attachments are invalid for this conversation.",
            )

    if not text and not attachments:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    reply_to = None
    if reply_to_message_id:
        reply_to = (
            db.query(ChatMessage)
            .filter(
                ChatMessage.id == int(reply_to_message_id),
                ChatMessage.channel_id == channel.id,
                ChatMessage.is_deleted.is_(False),
            )
            .first()
        )
        if reply_to is None:
            raise HTTPException(
                status_code=400,
                detail="The message being replied to is unavailable.",
            )

    if not text:
        message_type = (
            "IMAGE"
            if attachments and all(
                (attachment.mime_type or "").lower().startswith("image/")
                for attachment in attachments
            )
            else "FILE"
        )
    else:
        message_type = "TEXT"

    now = utcnow()
    message = ChatMessage(
        channel_id=channel.id,
        sender_employee_id=employee.id,
        sender_user_id=user.id,
        message_type=message_type,
        body=text or None,
        reply_to_message_id=int(reply_to.id) if reply_to else None,
        is_edited=False,
        is_deleted=False,
        created_at=now,
        updated_at=now,
    )
    db.add(message)
    db.flush()

    for attachment in attachments:
        attachment.message_id = message.id

    mentioned = _extract_mentions(db, channel, text)
    for mentioned_employee in mentioned:
        db.add(
            ChatMessageMention(
                message_id=message.id,
                channel_id=channel.id,
                mentioned_employee_id=mentioned_employee.id,
            )
        )

    channel.last_message_at = now

    # Sending a message counts as reading everything up to your own message.
    sender_member = (
        db.query(ChatChannelMember)
        .filter(
            ChatChannelMember.channel_id == channel.id,
            ChatChannelMember.employee_id == employee.id,
        )
        .first()
    )
    if sender_member:
        sender_member.last_read_message_id = message.id
        sender_member.last_seen_at = now
    receipt = (
        db.query(ChatReadReceipt)
        .filter(
            ChatReadReceipt.channel_id == channel.id,
            ChatReadReceipt.employee_id == employee.id,
        )
        .first()
    )
    if receipt is None:
        db.add(
            ChatReadReceipt(
                channel_id=channel.id,
                employee_id=employee.id,
                last_read_message_id=message.id,
                read_at=now,
            )
        )
    else:
        receipt.last_read_message_id = message.id
        receipt.read_at = now

    recipients = _channel_recipient_rows(db, channel)
    mentioned_ids = {int(item.id) for item in mentioned}
    preview = _notification_preview(message)
    notification_rows: List[ChatNotification] = []
    notification_users: List[int] = []
    for recipient_member, recipient_employee, recipient_user in recipients:
        if int(recipient_employee.id) == int(employee.id):
            continue
        is_mention = int(recipient_employee.id) in mentioned_ids
        if recipient_member.is_muted and not is_mention:
            continue
        notification = ChatNotification(
            user_id=recipient_user.id,
            employee_id=recipient_employee.id,
            channel_id=channel.id,
            message_id=message.id,
            notification_type="MENTION" if is_mention else "MESSAGE",
            sender_employee_id=employee.id,
            sender_name=employee.name or user.username,
            team_name=channel_name_for_employee(channel, recipient_employee, db),
            preview=preview,
            is_read=False,
            created_at=now,
        )
        db.add(notification)
        notification_rows.append(notification)
        notification_users.append(int(recipient_user.id))

    db.commit()
    db.refresh(message)

    event_user_ids = sorted(
        {
            int(recipient_user.id)
            for _member, _employee, recipient_user in recipients
        }
        | {int(user.id)}
    )
    return MessageCreationResult(
        message=message,
        notifications=notification_rows,
        notification_user_ids=sorted(set(notification_users)),
        event_user_ids=event_user_ids,
        mentioned_employee_ids=sorted(mentioned_ids),
    )


def get_message_for_employee(
    db: Session, channel: ChatChannel, message_id: int
) -> ChatMessage:
    message = (
        db.query(ChatMessage)
        .filter(
            ChatMessage.id == int(message_id),
            ChatMessage.channel_id == channel.id,
        )
        .first()
    )
    if message is None:
        raise HTTPException(status_code=404, detail="Message not found.")
    return message


def edit_message(
    db: Session,
    user: User,
    employee: Employee,
    message: ChatMessage,
    new_body: str,
) -> ChatMessage:
    if message.is_deleted:
        raise HTTPException(status_code=400, detail="Deleted messages cannot be edited.")
    if not message.sender_employee_id or int(message.sender_employee_id) != int(employee.id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only edit your own messages.",
        )
    text = _validate_message_body(new_body)
    if not text:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    message.body = text
    message.is_edited = True
    message.edited_at = utcnow()
    message.updated_at = message.edited_at

    db.query(ChatMessageMention).filter(
        ChatMessageMention.message_id == message.id
    ).delete(synchronize_session=False)
    channel = (
        db.query(ChatChannel)
        .filter(ChatChannel.id == message.channel_id)
        .first()
    )
    for mentioned_employee in _extract_mentions(db, channel, text):
        db.add(
            ChatMessageMention(
                message_id=message.id,
                channel_id=message.channel_id,
                mentioned_employee_id=mentioned_employee.id,
            )
        )
    db.commit()
    db.refresh(message)
    return message


def delete_message(
    db: Session,
    employee: Employee,
    message: ChatMessage,
) -> tuple[ChatMessage, List[int]]:
    if message.is_deleted:
        return message, []
    if not message.sender_employee_id or int(message.sender_employee_id) != int(employee.id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only delete your own messages.",
        )
    pinned_rows = (
        db.query(ChatPinnedMessage)
        .filter(ChatPinnedMessage.message_id == message.id)
        .all()
    )
    pinned_ids = [int(row.id) for row in pinned_rows]
    for pin in pinned_rows:
        db.delete(pin)

    message.is_deleted = True
    message.body = None
    message.deleted_at = utcnow()
    message.updated_at = message.deleted_at

    latest = (
        db.query(ChatMessage)
        .filter(
            ChatMessage.channel_id == message.channel_id,
            ChatMessage.is_deleted.is_(False),
        )
        .order_by(ChatMessage.id.desc())
        .first()
    )
    channel = db.query(ChatChannel).filter(ChatChannel.id == message.channel_id).first()
    if channel:
        channel.last_message_at = (
            latest.created_at if latest else channel.last_message_at
        )
    db.commit()
    db.refresh(message)
    return message, pinned_ids


def pin_message(
    db: Session, user: User, employee: Employee, channel: ChatChannel, message: ChatMessage
) -> ChatPinnedMessage:
    if message.is_deleted:
        raise HTTPException(status_code=400, detail="Deleted messages cannot be pinned.")
    existing = (
        db.query(ChatPinnedMessage)
        .filter(
            ChatPinnedMessage.channel_id == channel.id,
            ChatPinnedMessage.message_id == message.id,
        )
        .first()
    )
    if existing:
        return existing
    pin = ChatPinnedMessage(
        channel_id=channel.id,
        message_id=message.id,
        pinned_by_employee_id=employee.id,
        pinned_by_user_id=user.id,
        pinned_at=utcnow(),
    )
    db.add(pin)
    db.commit()
    db.refresh(pin)
    return pin


def unpin_message(
    db: Session, channel: ChatChannel, message_id: int
) -> Optional[ChatPinnedMessage]:
    pin = (
        db.query(ChatPinnedMessage)
        .filter(
            ChatPinnedMessage.channel_id == channel.id,
            ChatPinnedMessage.message_id == int(message_id),
        )
        .first()
    )
    if pin:
        db.delete(pin)
        db.commit()
    return pin


def list_pinned_messages(
    db: Session, channel: ChatChannel, employee: Employee
) -> List[dict]:
    rows = (
        db.query(ChatPinnedMessage, ChatMessage, Employee)
        .join(ChatMessage, ChatMessage.id == ChatPinnedMessage.message_id)
        .outerjoin(Employee, Employee.id == ChatPinnedMessage.pinned_by_employee_id)
        .filter(
            ChatPinnedMessage.channel_id == channel.id,
            ChatMessage.is_deleted.is_(False),
        )
        .order_by(ChatPinnedMessage.pinned_at.desc(), ChatPinnedMessage.id.desc())
        .all()
    )
    if not rows:
        return []
    messages = [message for _pin, message, _pinner in rows]
    serialized = {
        int(item["id"]): item
        for item in serialize_messages(db, channel, messages, employee)
    }
    result = []
    for pin, message, pinner in rows:
        item = serialized.get(int(message.id))
        if not item:
            continue
        item = dict(item)
        item["pin"] = {
            "id": pin.id,
            "pinned_at": serialize_dt(pin.pinned_at),
            "pinned_by": (
                {
                    "employee_id": pinner.id,
                    "name": pinner.name,
                }
                if pinner
                else None
            ),
        }
        result.append(item)
    return result


def mark_channel_read(
    db: Session,
    employee: Employee,
    channel: ChatChannel,
    message_id: Optional[int] = None,
) -> dict:
    if message_id is not None:
        message = (
            db.query(ChatMessage)
            .filter(
                ChatMessage.id == int(message_id),
                ChatMessage.channel_id == channel.id,
            )
            .first()
        )
        if message is None:
            raise HTTPException(status_code=404, detail="Message not found.")
        target_id = int(message.id)
    else:
        target_id = int(
            db.query(func.max(ChatMessage.id))
            .filter(
                ChatMessage.channel_id == channel.id,
                ChatMessage.is_deleted.is_(False),
            )
            .scalar()
            or 0
        )

    now = utcnow()
    member = (
        db.query(ChatChannelMember)
        .filter(
            ChatChannelMember.channel_id == channel.id,
            ChatChannelMember.employee_id == employee.id,
        )
        .first()
    )
    if member:
        if not member.last_read_message_id or target_id > int(member.last_read_message_id):
            member.last_read_message_id = target_id
        member.last_seen_at = now

    receipt = (
        db.query(ChatReadReceipt)
        .filter(
            ChatReadReceipt.channel_id == channel.id,
            ChatReadReceipt.employee_id == employee.id,
        )
        .first()
    )
    if receipt is None:
        receipt = ChatReadReceipt(
            channel_id=channel.id,
            employee_id=employee.id,
            last_read_message_id=target_id,
            read_at=now,
        )
        db.add(receipt)
    else:
        receipt.last_read_message_id = target_id
        receipt.read_at = now

    db.query(ChatNotification).filter(
        ChatNotification.employee_id == employee.id,
        ChatNotification.channel_id == channel.id,
        ChatNotification.message_id <= target_id,
        ChatNotification.is_read.is_(False),
    ).update({ChatNotification.is_read: True}, synchronize_session=False)
    db.commit()
    return {
        "channel_id": channel.id,
        "employee_id": employee.id,
        "last_read_message_id": target_id,
        "read_at": serialize_dt(now),
        "unread_count": unread_count_for_member(db, member, employee) if member else 0,
    }


def unread_summary(db: Session, user: User) -> dict:
    channels = list_accessible_channels(db, user)
    total = 0
    items = []
    for channel, member, employee in channels:
        count = unread_count_for_member(db, member, employee)
        total += count
        items.append(
            {
                "channel_id": channel.id,
                "unread_count": count,
                "is_muted": bool(member.is_muted),
            }
        )
    return {"total_unread": total, "channels": items}


def set_channel_muted(
    db: Session, member: ChatChannelMember, muted: bool
) -> ChatChannelMember:
    member.is_muted = bool(muted)
    db.commit()
    db.refresh(member)
    return member


def serialize_notification(notification: ChatNotification) -> dict:
    return {
        "id": notification.id,
        "user_id": notification.user_id,
        "employee_id": notification.employee_id,
        "channel_id": notification.channel_id,
        "message_id": notification.message_id,
        "type": notification.notification_type,
        "sender_name": notification.sender_name,
        "team_name": notification.team_name,
        "preview": notification.preview,
        "is_read": bool(notification.is_read),
        "created_at": serialize_dt(notification.created_at),
    }


def list_notifications(
    db: Session, user: User, unread_only: bool = False, limit: int = 50
) -> List[dict]:
    employee = get_employee_for_user(db, user)
    if not employee:
        return []
    query = db.query(ChatNotification).filter(
        ChatNotification.user_id == user.id,
    )
    if unread_only:
        query = query.filter(ChatNotification.is_read.is_(False))
    rows = (
        query.order_by(ChatNotification.created_at.desc(), ChatNotification.id.desc())
        .limit(max(1, min(int(limit), 200)))
        .all()
    )
    result = []
    for notification in rows:
        channel = (
            db.query(ChatChannel)
            .filter(ChatChannel.id == notification.channel_id)
            .first()
        )
        if not channel or not channel_access_allowed(db, employee, channel):
            continue
        result.append(serialize_notification(notification))
    return result


def mark_notification_read(
    db: Session, user: User, notification_id: int
) -> ChatNotification:
    notification = (
        db.query(ChatNotification)
        .filter(
            ChatNotification.id == int(notification_id),
            ChatNotification.user_id == user.id,
        )
        .first()
    )
    if notification is None:
        raise HTTPException(status_code=404, detail="Notification not found.")
    employee = get_employee_for_user(db, user)
    channel = (
        db.query(ChatChannel)
        .filter(ChatChannel.id == notification.channel_id)
        .first()
    )
    if not employee or not channel or not channel_access_allowed(db, employee, channel):
        raise HTTPException(status_code=403, detail="Notification is not accessible.")
    notification.is_read = True
    db.commit()
    db.refresh(notification)
    return notification


def mark_all_notifications_read(db: Session, user: User) -> int:
    employee = get_employee_for_user(db, user)
    if not employee:
        return 0
    accessible_ids = {
        channel.id
        for channel, _member, _employee in list_accessible_channels(db, user)
    }
    if not accessible_ids:
        return 0
    count = (
        db.query(ChatNotification)
        .filter(
            ChatNotification.user_id == user.id,
            ChatNotification.channel_id.in_(sorted(accessible_ids)),
            ChatNotification.is_read.is_(False),
        )
        .update({ChatNotification.is_read: True}, synchronize_session=False)
    )
    db.commit()
    return int(count or 0)


def search_messages(
    db: Session,
    user: User,
    query_text: str,
    channel_id: Optional[int] = None,
    limit: int = 50,
) -> List[dict]:
    term = (query_text or "").strip()
    if len(term) < 2:
        raise HTTPException(status_code=400, detail="Search needs at least 2 characters.")

    employee = get_employee_for_user(db, user)
    if not employee:
        return []

    if channel_id is not None:
        channel, _employee, _member = assert_channel_access(db, user, channel_id)
        channel_ids = [channel.id]
    else:
        channel_ids = [
            channel.id
            for channel, _member, _employee in list_accessible_channels(db, user)
        ]
    if not channel_ids:
        return []

    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    rows = (
        db.query(ChatMessage, ChatChannel)
        .join(ChatChannel, ChatChannel.id == ChatMessage.channel_id)
        .filter(
            ChatMessage.channel_id.in_(channel_ids),
            ChatMessage.is_deleted.is_(False),
            ChatMessage.body.ilike(f"%{escaped}%", escape="\\"),
        )
        .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
        .limit(max(1, min(int(limit), 100)))
        .all()
    )
    grouped: Dict[int, List[ChatMessage]] = {}
    channel_map: Dict[int, ChatChannel] = {}
    for message, channel in rows:
        grouped.setdefault(int(channel.id), []).append(message)
        channel_map[int(channel.id)] = channel

    results = []
    for cid, messages in grouped.items():
        channel = channel_map[cid]
        serialized = serialize_messages(db, channel, messages, employee)
        for item in serialized:
            item["channel_name"] = channel_name_for_employee(channel, employee, db)
            item["channel_type"] = channel.channel_type
            results.append(item)
    results.sort(key=lambda item: item.get("created_at") or "", reverse=True)
    return results[: max(1, min(int(limit), 100))]


def list_channel_files(
    db: Session, channel: ChatChannel, employee: Employee
) -> List[dict]:
    rows = (
        db.query(ChatMessageAttachment, ChatMessage)
        .join(ChatMessage, ChatMessage.id == ChatMessageAttachment.message_id)
        .filter(
            ChatMessageAttachment.channel_id == channel.id,
            ChatMessage.is_deleted.is_(False),
        )
        .order_by(ChatMessageAttachment.created_at.desc(), ChatMessageAttachment.id.desc())
        .limit(300)
        .all()
    )
    uploader_ids = {
        int(attachment.uploaded_by_employee_id)
        for attachment, _message in rows
        if attachment.uploaded_by_employee_id
    }
    uploaders = _member_employee_map(db, uploader_ids)
    result = []
    for attachment, message in rows:
        payload = _attachment_payload(attachment)
        uploader = uploaders.get(int(attachment.uploaded_by_employee_id or 0))
        payload.update(
            {
                "message_id": message.id,
                "uploaded_by": (
                    {"employee_id": uploader.id, "name": uploader.name}
                    if uploader
                    else None
                ),
            }
        )
        result.append(payload)
    return result


def contacts_directory(db: Session, user: User) -> List[dict]:
    employee = get_employee_for_user(db, user)
    if not employee or not is_chat_eligible(employee):
        return []
    candidates = (
        db.query(Employee)
        .filter(
            Employee.status == "ACTIVE",
            Employee.id != employee.id,
        )
        .order_by(Employee.name.asc())
        .all()
    )
    result = []
    for candidate in candidates:
        if not employees_share_private_scope(db, employee, candidate):
            continue
        payload = _employee_payload(candidate) or {}
        payload["department_label"] = employee_department(candidate)
        result.append(payload)
    return result


def sync_chat_channels_safe(db: Session) -> Optional[Dict[str, int]]:
    """Run the membership sync without breaking the calling CRM operation.

    Employee/user/team updates must never fail because chat bookkeeping could
    not run. The live access check keeps enforcement correct until the next
    successful sync.
    """
    try:
        return sync_chat_channels(db)
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        logger.exception("Internal chat membership sync failed")
        return None


def presence_recipient_user_ids(
    db: Session, employee: Optional[Employee]
) -> List[int]:
    """Users who share at least one authorised private channel.

    Used only to fan out online/offline hints. It never grants data access:
    the client receives a presence flag, not channel content.
    """
    if not employee or not is_chat_eligible(employee):
        return []
    channel_ids = [
        int(channel_id)
        for (channel_id,) in db.query(ChatChannelMember.channel_id)
        .filter(ChatChannelMember.employee_id == employee.id)
        .all()
    ]
    recipient_ids: Set[int] = set()
    for channel_id in channel_ids:
        channel = (
            db.query(ChatChannel)
            .filter(ChatChannel.id == channel_id)
            .first()
        )
        if not channel or not channel_access_allowed(db, employee, channel):
            continue
        recipient_ids.update(channel_recipient_user_ids(db, channel))
    return sorted(recipient_ids)


def attachment_payload(attachment: ChatMessageAttachment) -> dict:
    """Public wrapper used by the upload/download endpoints."""
    return _attachment_payload(attachment)


def touch_employee_presence(
    db: Session, employee_id: int, when: Optional[datetime] = None
) -> None:
    ChatChannelMember_query = db.query(ChatChannelMember).filter(
        ChatChannelMember.employee_id == int(employee_id)
    )
    ChatChannelMember_query.update(
        {"last_seen_at": when or utcnow()},
        synchronize_session=False,
    )
    db.commit()


def search_attachment_for_download(
    db: Session, user: User, attachment_id: int
) -> ChatMessageAttachment:
    attachment = (
        db.query(ChatMessageAttachment)
        .filter(ChatMessageAttachment.id == int(attachment_id))
        .first()
    )
    if attachment is None:
        raise HTTPException(status_code=404, detail="Attachment not found.")

    _channel, employee, _member = assert_channel_access(
        db, user, attachment.channel_id
    )
    if attachment.message_id:
        message = (
            db.query(ChatMessage)
            .filter(ChatMessage.id == attachment.message_id)
            .first()
        )
        if not message or message.is_deleted:
            raise HTTPException(status_code=404, detail="Attachment not found.")
    else:
        if int(attachment.uploaded_by_employee_id or 0) != int(employee.id):
            raise HTTPException(status_code=403, detail="Attachment is not accessible.")
    return attachment
