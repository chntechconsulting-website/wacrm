"""Isolated tests for the Internal Team Chat module.

Uses an in-memory SQLite database, synthetic employees and a temporary upload
directory. Never touches the live MySQL CRM database.
"""

import asyncio
import io
import os
import sys
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.websockets import WebSocketDisconnect

import models  # noqa: F401 - registers every model on Base.metadata
from config import settings
from database import Base, get_db
from models.chat import (
    ChatChannel,
    ChatChannelMember,
    ChatNotification,
    ChatPinnedMessage,
)
from models.employee import Employee
from models.team import Team
from models.user import User
from routers import internal_chat as internal_chat_router
from services.auth import create_access_token
from services.chat_service import sync_chat_channels
from services.chat_ws_manager import internal_chat_ws_manager
from services.tenant_context import tenant_scope


def _user(username, role, department, user_id, tenant_id=None):
    return User(
        id=user_id,
        username=username,
        hashed_password="x",
        role=role,
        department=department,
        is_active=True,
        tenant_id=tenant_id,
    )


def _employee(
    employee_id,
    user_id,
    name,
    role,
    department,
    manager_id=None,
    tenant_id=None,
):
    return Employee(
        id=employee_id,
        user_id=user_id,
        name=name,
        email=f"{name.lower().replace(' ', '.')}@example.com",
        username=name.lower().replace(" ", "."),
        role=role,
        department=department,
        status="ACTIVE",
        manager_id=manager_id,
        tenant_id=tenant_id,
    )


class InternalChatTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.old_upload_dir = settings.UPLOAD_DIR
        settings.UPLOAD_DIR = cls.temp_dir.name

        cls.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=cls.engine)
        cls.Session = sessionmaker(
            bind=cls.engine, autoflush=False, autocommit=False
        )

        def override_db():
            db = cls.Session()
            try:
                yield db
            finally:
                db.close()

        cls.app = FastAPI()
        cls.app.include_router(internal_chat_router.router, prefix="/api")
        cls.app.include_router(internal_chat_router.ws_router)
        cls.app.dependency_overrides[get_db] = override_db

        @cls.app.on_event("startup")
        async def _bind_chat_loop():
            internal_chat_ws_manager.bind_loop(asyncio.get_running_loop())

        cls.client = TestClient(cls.app)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)
        cls.app.dependency_overrides.clear()
        cls.engine.dispose()
        settings.UPLOAD_DIR = cls.old_upload_dir
        cls.temp_dir.cleanup()

    def setUp(self):
        db = self.Session()
        for model in (
            ChatNotification,
            ChatPinnedMessage,
            ChatChannelMember,
            ChatChannel,
            Team,
            Employee,
            User,
        ):
            db.query(model).delete()
        db.commit()

        users = [
            _user("sales.manager", "SALES_MANAGER", "SALES", 2),
            _user("sales.exec", "SALES_EXECUTIVE", "SALES", 1),
            _user("sales.exec2", "SALES_EXECUTIVE", "SALES", 3),
            _user("support.manager", "SUPPORT_MANAGER", "SUPPORT", 4),
            _user("support.exec", "SUPPORT_EXECUTIVE", "SUPPORT", 5),
            _user("admin", "ADMIN", "ADMINISTRATION", 6),
            _user("finance.exec", "FINANCE_EXECUTIVE", "FINANCE", 7),
        ]
        employees = [
            _employee(10, 2, "Morgan Lee", "SALES_MANAGER", "SALES"),
            _employee(20, 1, "Jane Doe", "SALES_EXECUTIVE", "SALES", 10),
            _employee(21, 3, "Sam Ray", "SALES_EXECUTIVE", "SALES", 10),
            _employee(30, 4, "Olga Support", "SUPPORT_MANAGER", "SUPPORT"),
            _employee(31, 5, "Ravi Support", "SUPPORT_EXECUTIVE", "SUPPORT", 30),
            _employee(40, 6, "Ada Admin", "ADMIN", "ADMINISTRATION"),
            _employee(50, 7, "Finn Finance", "FINANCE_EXECUTIVE", "FINANCE"),
        ]
        db.add_all(users + employees)
        db.commit()

        sync_chat_channels(db)
        self.channels = {
            channel.auto_key: channel.id
            for channel in db.query(ChatChannel).all()
        }
        db.close()

    # ------------------------------------------------------------------ helpers
    def auth(self, username, user_id, tenant_id=None):
        data = {"sub": username, "user_id": user_id}
        if tenant_id:
            data["tenant_id"] = tenant_id
        token = create_access_token(data=data)
        return {"Authorization": f"Bearer {token}"}

    def sales_headers(self):
        return self.auth("sales.exec", 1)

    def support_headers(self):
        return self.auth("support.exec", 5)

    def admin_headers(self):
        return self.auth("admin", 6)

    def channel_id(self, key):
        return self.channels[key]

    def post_message(self, headers, channel_key, body, **extra):
        payload = {"body": body}
        payload.update(extra)
        return self.client.post(
            f"/api/internal-chat/channels/{self.channel_id(channel_key)}/messages",
            json=payload,
            headers=headers,
        )

    # ------------------------------------------------------------------- tests
    def test_sync_creates_private_department_channels_with_admin_oversight(self):
        db = self.Session()
        sales = (
            db.query(ChatChannel)
            .filter(ChatChannel.auto_key == "department:SALES")
            .first()
        )
        support = (
            db.query(ChatChannel)
            .filter(ChatChannel.auto_key == "department:SUPPORT")
            .first()
        )
        finance = (
            db.query(ChatChannel)
            .filter(ChatChannel.auto_key == "department:FINANCE")
            .first()
        )
        self.assertIsNotNone(sales)
        self.assertIsNotNone(support)
        self.assertIsNotNone(finance)

        sales_member_ids = {
            member.employee_id
            for member in db.query(ChatChannelMember)
            .filter(ChatChannelMember.channel_id == sales.id)
            .all()
        }
        self.assertEqual(sales_member_ids, {10, 20, 21, 40})

        admin_rows = (
            db.query(ChatChannelMember)
            .filter(ChatChannelMember.employee_id == 40)
            .all()
        )
        self.assertEqual(len(admin_rows), 3)
        self.assertTrue(all(row.member_role == "ADMIN" for row in admin_rows))
        db.close()

    def test_unauthorized_direct_url_and_api_access_is_denied(self):
        support_headers = self.support_headers()
        sales_channel = self.channel_id("department:SALES")

        response = self.client.get(
            f"/api/internal-chat/channels/{sales_channel}",
            headers=support_headers,
        )
        self.assertEqual(response.status_code, 403, response.text)

        response = self.client.get(
            f"/api/internal-chat/channels/{sales_channel}/messages",
            headers=support_headers,
        )
        self.assertEqual(response.status_code, 403, response.text)

        # Admin oversight can open any team channel.
        response = self.client.get(
            f"/api/internal-chat/channels/{sales_channel}",
            headers=self.admin_headers(),
        )
        self.assertEqual(response.status_code, 200, response.text)

        response = self.client.get(
            f"/api/internal-chat/channels/{sales_channel}",
            headers=self.auth("sales.manager", 2),
        )
        self.assertEqual(response.status_code, 200, response.text)

    def test_direct_messages_require_shared_private_scope(self):
        sales_headers = self.sales_headers()
        support_headers = self.support_headers()

        response = self.client.post(
            "/api/internal-chat/channels/direct",
            json={"employee_id": 31},
            headers=sales_headers,
        )
        self.assertEqual(response.status_code, 403, response.text)

        response = self.client.post(
            "/api/internal-chat/channels/direct",
            json={"employee_id": 21},
            headers=sales_headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        channel_id = response.json()["channel"]["id"]

        # Both participants can read the direct conversation.
        response = self.client.get(
            f"/api/internal-chat/channels/{channel_id}",
            headers=self.auth("sales.exec2", 3),
        )
        self.assertEqual(response.status_code, 200, response.text)

        # The Support user cannot open the DM by guessing the id.
        response = self.client.get(
            f"/api/internal-chat/channels/{channel_id}",
            headers=support_headers,
        )
        self.assertEqual(response.status_code, 403, response.text)

    def test_direct_message_to_self_rejected_and_admin_allowed(self):
        headers = self.sales_headers()
        response = self.client.post(
            "/api/internal-chat/channels/direct",
            json={"employee_id": 20},
            headers=headers,
        )
        self.assertEqual(response.status_code, 403, response.text)

        # Employees may open a DM with an admin, and the membership must
        # survive the next sync even though the departments differ.
        response = self.client.post(
            "/api/internal-chat/channels/direct",
            json={"employee_id": 40},
            headers=headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        dm_id = response.json()["channel"]["id"]

        db = self.Session()
        sync_chat_channels(db)
        db.close()

        response = self.client.get(
            f"/api/internal-chat/channels/{dm_id}", headers=headers
        )
        self.assertEqual(response.status_code, 200, response.text)

        response = self.client.get(
            f"/api/internal-chat/channels/{dm_id}",
            headers=self.admin_headers(),
        )
        self.assertEqual(response.status_code, 200, response.text)

    def test_admin_sees_every_team_channel_but_not_other_dms(self):
        admin_headers = self.admin_headers()

        response = self.client.get(
            "/api/internal-chat/channels", headers=admin_headers
        )
        self.assertEqual(response.status_code, 200, response.text)
        names = {
            channel["stored_name"]
            for channel in response.json()["channels"]
        }
        self.assertEqual(names, {"Sales Team", "Support Team", "Finance Team"})

        # Admin can reply in a department they are not part of.
        support_id = self.channel_id("department:SUPPORT")
        response = self.client.post(
            f"/api/internal-chat/channels/{support_id}/messages",
            json={"body": "Admin oversight check"},
            headers=admin_headers,
        )
        self.assertEqual(response.status_code, 201, response.text)

        # A DM between two Sales employees stays private.
        response = self.client.post(
            "/api/internal-chat/channels/direct",
            json={"employee_id": 21},
            headers=self.sales_headers(),
        )
        self.assertEqual(response.status_code, 200, response.text)
        private_dm_id = response.json()["channel"]["id"]

        response = self.client.get(
            f"/api/internal-chat/channels/{private_dm_id}",
            headers=admin_headers,
        )
        self.assertEqual(response.status_code, 403, response.text)

        response = self.client.get(
            "/api/internal-chat/channels", headers=admin_headers
        )
        listed_ids = {
            channel["id"] for channel in response.json()["channels"]
        }
        self.assertNotIn(private_dm_id, listed_ids)

    def test_message_edit_delete_visibility_and_ownership(self):
        headers = self.sales_headers()
        response = self.post_message(headers, "department:SALES", "First update")
        self.assertEqual(response.status_code, 201, response.text)
        message = response.json()["message"]
        message_id = message["id"]
        channel_id = self.channel_id("department:SALES")

        # Another employee cannot edit or delete it.
        other_headers = self.auth("sales.exec2", 3)
        response = self.client.patch(
            f"/api/internal-chat/channels/{channel_id}/messages/{message_id}",
            json={"body": "hijack"},
            headers=other_headers,
        )
        self.assertEqual(response.status_code, 403, response.text)

        response = self.client.delete(
            f"/api/internal-chat/channels/{channel_id}/messages/{message_id}",
            headers=other_headers,
        )
        self.assertEqual(response.status_code, 403, response.text)

        response = self.client.patch(
            f"/api/internal-chat/channels/{channel_id}/messages/{message_id}",
            json={"body": "First update (edited)"},
            headers=headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["message"]["is_edited"])

        response = self.client.delete(
            f"/api/internal-chat/channels/{channel_id}/messages/{message_id}",
            headers=headers,
        )
        self.assertEqual(response.status_code, 200, response.text)

        response = self.client.get(
            f"/api/internal-chat/channels/{channel_id}/messages",
            headers=self.auth("sales.manager", 2),
        )
        self.assertEqual(response.status_code, 200, response.text)
        deleted = [
            item
            for item in response.json()["messages"]
            if item["id"] == message_id
        ][0]
        self.assertTrue(deleted["is_deleted"])
        self.assertEqual(deleted["body"], "")

    def test_pins_are_persistent_idempotent_and_member_only(self):
        headers = self.sales_headers()
        channel_id = self.channel_id("department:SALES")
        response = self.post_message(headers, "department:SALES", "Pin this")
        message_id = response.json()["message"]["id"]

        response = self.client.post(
            f"/api/internal-chat/channels/{channel_id}/messages/{message_id}/pin",
            headers=headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["pin"]["pinned_by"]["name"])

        # Pinning twice is idempotent.
        response = self.client.post(
            f"/api/internal-chat/channels/{channel_id}/messages/{message_id}/pin",
            headers=self.auth("sales.manager", 2),
        )
        self.assertEqual(response.status_code, 200, response.text)

        response = self.client.get(
            f"/api/internal-chat/channels/{channel_id}/pins",
            headers=self.auth("sales.manager", 2),
        )
        pins = response.json()["pins"]
        self.assertEqual(len([p for p in pins if p["id"] == message_id]), 1)
        self.assertTrue(pins[0]["is_pinned"])

        # Support cannot see the pins by URL.
        response = self.client.get(
            f"/api/internal-chat/channels/{channel_id}/pins",
            headers=self.support_headers(),
        )
        self.assertEqual(response.status_code, 403, response.text)

        response = self.client.delete(
            f"/api/internal-chat/channels/{channel_id}/messages/{message_id}/pin",
            headers=headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()["pinned"])

        response = self.client.get(
            f"/api/internal-chat/channels/{channel_id}/pins",
            headers=headers,
        )
        self.assertEqual(response.json()["pins"], [])

    def test_unread_counts_notifications_and_read_receipts(self):
        manager_headers = self.auth("sales.manager", 2)
        exec_headers = self.sales_headers()
        channel_id = self.channel_id("department:SALES")

        response = self.post_message(manager_headers, "department:SALES", "Status?")
        message_id = response.json()["message"]["id"]

        response = self.client.get(
            "/api/internal-chat/unread", headers=exec_headers
        )
        self.assertEqual(response.status_code, 200, response.text)
        counts = {
            item["channel_id"]: item["unread_count"]
            for item in response.json()["channels"]
        }
        self.assertGreaterEqual(counts.get(channel_id, 0), 1)

        response = self.client.get(
            "/api/internal-chat/notifications", headers=exec_headers
        )
        notifications = response.json()["notifications"]
        self.assertTrue(
            any(item["channel_id"] == channel_id for item in notifications)
        )

        response = self.client.post(
            f"/api/internal-chat/channels/{channel_id}/read",
            json={"message_id": message_id},
            headers=exec_headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["unread_count"], 0)

        response = self.client.get(
            "/api/internal-chat/unread", headers=exec_headers
        )
        counts = {
            item["channel_id"]: item["unread_count"]
            for item in response.json()["channels"]
        }
        self.assertEqual(counts.get(channel_id, 0), 0)

    def test_mute_suppresses_notifications_but_mentions_still_notify(self):
        exec_headers = self.sales_headers()
        manager_headers = self.auth("sales.manager", 2)
        channel_id = self.channel_id("department:SALES")

        response = self.client.patch(
            f"/api/internal-chat/channels/{channel_id}/mute",
            json={"muted": True},
            headers=exec_headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["channel"]["is_muted"])

        response = self.post_message(manager_headers, "department:SALES", "Muted hi")
        self.assertEqual(response.status_code, 201, response.text)

        db = self.Session()
        muted_notifications = (
            db.query(ChatNotification)
            .filter(
                ChatNotification.employee_id == 20,
                ChatNotification.message_id == response.json()["message"]["id"],
            )
            .count()
        )
        self.assertEqual(muted_notifications, 0)
        db.close()

        response = self.post_message(
            manager_headers, "department:SALES", "@jane.doe please check"
        )
        self.assertEqual(response.status_code, 201, response.text)

        db = self.Session()
        mention_notifications = (
            db.query(ChatNotification)
            .filter(
                ChatNotification.employee_id == 20,
                ChatNotification.message_id == response.json()["message"]["id"],
                ChatNotification.notification_type == "MENTION",
            )
            .count()
        )
        self.assertEqual(mention_notifications, 1)
        db.close()

    def test_search_is_limited_to_authorized_channels(self):
        headers = self.sales_headers()
        response = self.post_message(
            headers, "department:SALES", "Quarterly revenue review"
        )
        self.assertEqual(response.status_code, 201, response.text)

        response = self.client.get(
            "/api/internal-chat/search?q=revenue", headers=headers
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["total"], 1)

        response = self.client.get(
            "/api/internal-chat/search?q=revenue", headers=self.support_headers()
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["total"], 0)

        # Support cannot search inside the Sales channel explicitly.
        response = self.client.get(
            f"/api/internal-chat/search?q=revenue&channel_id={self.channel_id('department:SALES')}",
            headers=self.support_headers(),
        )
        self.assertEqual(response.status_code, 403, response.text)

    def test_attachment_upload_and_access_control(self):
        headers = self.sales_headers()
        channel_id = self.channel_id("department:SALES")

        response = self.client.post(
            f"/api/internal-chat/channels/{channel_id}/attachments",
            files={"file": ("note.txt", io.BytesIO(b"hello team"), "text/plain")},
            headers=headers,
        )
        self.assertEqual(response.status_code, 201, response.text)
        attachment = response.json()["attachment"]

        # A draft attachment is visible only to its uploader.
        draft_url = attachment["url"]
        response = self.client.get(draft_url, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        response = self.client.get(
            draft_url, headers=self.auth("sales.manager", 2)
        )
        self.assertEqual(response.status_code, 403, response.text)

        response = self.post_message(
            headers,
            "department:SALES",
            "",
            attachment_ids=[attachment["id"]],
        )
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(
            response.json()["message"]["attachments"][0]["file_name"],
            "note.txt",
        )

        # Once attached, every channel member may download it.
        response = self.client.get(
            draft_url, headers=self.auth("sales.manager", 2)
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.content, b"hello team")

        # Support still cannot.
        response = self.client.get(draft_url, headers=self.support_headers())
        self.assertEqual(response.status_code, 403, response.text)

        # Executables are rejected.
        response = self.client.post(
            f"/api/internal-chat/channels/{channel_id}/attachments",
            files={"file": ("virus.exe", io.BytesIO(b"MZ"), "application/octet-stream")},
            headers=headers,
        )
        self.assertEqual(response.status_code, 400, response.text)

    def test_transfer_revokes_channel_and_direct_access(self):
        exec_headers = self.sales_headers()
        channel_id = self.channel_id("department:SALES")

        response = self.client.post(
            "/api/internal-chat/channels/direct",
            json={"employee_id": 21},
            headers=exec_headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        dm_id = response.json()["channel"]["id"]

        # Simulate the admin transferring Jane to Support.
        db = self.Session()
        employee = db.query(Employee).filter(Employee.id == 20).first()
        employee.department = "SUPPORT"
        employee.role = "SUPPORT_EXECUTIVE"
        user = db.query(User).filter(User.id == 1).first()
        user.department = "SUPPORT"
        user.role = "SUPPORT_EXECUTIVE"
        db.commit()
        db.close()

        # The old department channel rejects the request even though the stale
        # membership row still existed before this call.
        response = self.client.get(
            f"/api/internal-chat/channels/{channel_id}", headers=exec_headers
        )
        self.assertEqual(response.status_code, 403, response.text)

        response = self.client.get(
            f"/api/internal-chat/channels/{dm_id}", headers=exec_headers
        )
        self.assertEqual(response.status_code, 403, response.text)

        # The remaining Sales member keeps the channel.
        response = self.client.get(
            f"/api/internal-chat/channels/{channel_id}",
            headers=self.auth("sales.manager", 2),
        )
        self.assertEqual(response.status_code, 200, response.text)

    def test_tenant_channels_are_isolated(self):
        db = self.Session()
        db.add_all(
            [
                _user("a.user", "SALES_EXECUTIVE", "SALES", 101, "tnt_a"),
                _employee(201, 101, "Tenant A", "SALES_EXECUTIVE", "SALES", tenant_id="tnt_a"),
                _user("b.user", "SALES_EXECUTIVE", "SALES", 102, "tnt_b"),
                _employee(202, 102, "Tenant B", "SALES_EXECUTIVE", "SALES", tenant_id="tnt_b"),
            ]
        )
        db.commit()
        for tenant_id in ("tnt_a", "tnt_b"):
            with tenant_scope(db, tenant_id, enforce=True):
                sync_chat_channels(db)
        db.close()

        db = self.Session()
        with tenant_scope(db, "tnt_b", enforce=True):
            foreign_channel = (
                db.query(ChatChannel)
                .filter(ChatChannel.auto_key == "department:SALES")
                .first()
            )
            foreign_channel_id = foreign_channel.id
        db.close()

        b_token = create_access_token(
            data={"sub": "b.user", "user_id": 102, "tenant_id": "tnt_b"}
        )
        response = self.client.get(
            f"/api/internal-chat/channels/{foreign_channel_id}",
            headers={"Authorization": f"Bearer {b_token}"},
        )
        self.assertEqual(response.status_code, 200, response.text)

        a_token = create_access_token(
            data={"sub": "a.user", "user_id": 101, "tenant_id": "tnt_a"}
        )
        response = self.client.get(
            f"/api/internal-chat/channels/{foreign_channel_id}",
            headers={"Authorization": f"Bearer {a_token}"},
        )
        self.assertIn(response.status_code, (403, 404), response.text)

    def test_websocket_requires_authenticated_chat_member(self):
        db = self.Session()
        db.add(_user("meta.reviewer", "META_REVIEWER", "ADMINISTRATION", 8))
        db.add(
            _employee(
                41, 8, "Meta Reviewer", "META_REVIEWER", "ADMINISTRATION"
            )
        )
        db.commit()
        db.close()

        meta_token = create_access_token(
            data={"sub": "meta.reviewer", "user_id": 8}
        )
        admin_token = create_access_token(
            data={"sub": "admin", "user_id": 6}
        )
        with patch.object(internal_chat_router, "SessionLocal", self.Session):
            with self.assertRaises(WebSocketDisconnect) as raised:
                with self.client.websocket_connect(
                    f"/ws/internal-chat?token={meta_token}"
                ):
                    pass
            self.assertEqual(raised.exception.code, 1008)

            with self.client.websocket_connect(
                f"/ws/internal-chat?token={admin_token}"
            ) as admin_ws:
                event = admin_ws.receive_json()
                self.assertEqual(event["type"], "connected")
                self.assertEqual(event["employee_id"], 40)

            sales_token = create_access_token(
                data={"sub": "sales.exec", "user_id": 1}
            )
            with self.client.websocket_connect(
                f"/ws/internal-chat?token={sales_token}"
            ) as websocket:
                event = websocket.receive_json()
                self.assertEqual(event["type"], "connected")
                self.assertEqual(event["employee_id"], 20)
                self.assertTrue(event["online_employee_ids"])

    def test_websocket_typing_and_message_broadcast(self):
        manager_token = create_access_token(
            data={"sub": "sales.manager", "user_id": 2}
        )
        exec_token = create_access_token(data={"sub": "sales.exec", "user_id": 1})
        exec2_token = create_access_token(
            data={"sub": "sales.exec2", "user_id": 3}
        )
        channel_id = self.channel_id("department:SALES")

        with patch.object(internal_chat_router, "SessionLocal", self.Session):
            with self.client.websocket_connect(
                f"/ws/internal-chat?token={manager_token}"
            ) as manager_ws:
                self.assertEqual(manager_ws.receive_json()["type"], "connected")

                with self.client.websocket_connect(
                    f"/ws/internal-chat?token={exec2_token}"
                ) as exec2_ws:
                    self.assertEqual(exec2_ws.receive_json()["type"], "connected")

                    # Drain the presence hint triggered by exec2 connecting.
                    presence = manager_ws.receive_json()
                    self.assertEqual(presence["type"], "presence")

                    manager_ws.send_json(
                        {
                            "type": "typing",
                            "channel_id": channel_id,
                            "is_typing": True,
                        }
                    )
                    typing_event = exec2_ws.receive_json()
                    self.assertEqual(typing_event["type"], "typing")
                    self.assertEqual(typing_event["employee_id"], 10)
                    self.assertTrue(typing_event["is_typing"])

                    # A REST message from the manager arrives live for the
                    # other member (and only that member can see it).
                    response = self.post_message(
                        self.auth("sales.manager", 2),
                        "department:SALES",
                        "Live broadcast",
                    )
                    self.assertEqual(response.status_code, 201, response.text)
                    message_event = exec2_ws.receive_json()
                    self.assertEqual(message_event["type"], "message")
                    self.assertEqual(
                        message_event["message"]["body"], "Live broadcast"
                    )
                    # Payloads are personalized per recipient: the sender's
                    # message must not render as the viewer's own on exec2.
                    self.assertFalse(message_event["message"]["is_mine"])

                    notification_event = exec2_ws.receive_json()
                    self.assertEqual(notification_event["type"], "notification")
                    self.assertEqual(
                        notification_event["notification"]["channel_id"],
                        channel_id,
                    )

                # Give the manager socket a moment to observe the disconnect.
                manager_ws.receive_json()  # presence offline

            # Exec's token is valid but was never connected; sanity check it
            # can still authenticate over REST.
            response = self.client.get(
                "/api/internal-chat/channels", headers=self.auth("sales.exec", 1)
            )
            self.assertEqual(response.status_code, 200, response.text)


if __name__ == "__main__":
    unittest.main()
