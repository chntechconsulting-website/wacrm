"""Regression tests for Call via Mobile SIM (Web -> FCM -> Android Office SIM).

Runs against an isolated in-memory SQLite database with a fake FCM sender and a
captured WebSocket publisher. No real Firebase, MySQL or phone is contacted.
"""

import hashlib
import json
import os
import sys
import unittest
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models  # noqa: F401 - register every model on Base.metadata
from database import Base, get_db
from models.audit_log import AuditLog
from models.call_log import CallLog
from models.employee import Employee
from models.followup import Followup
from models.lead import Lead
from models.mobile_call import MobileCallRequest, MobileDevice, MobileDeviceCall
from models.office_sim import OfficeSimMapping
from models.user import User
from routers import mobile_calls as mobile_calls_router
from services.auth import get_current_user
from services.fcm_sender import BaseFCMSender, FCMResult, set_fcm_sender
from services.mobile_call_service import (
    expire_due_requests,
    expire_stale_device_calls,
    revoke_employee_devices,
)
from services.mobile_device_tokens import (
    decrypt_fcm_token,
    encrypt_fcm_token,
    hash_fcm_token,
)
from services.notification_ws_manager import (
    NotificationWebSocketManager,
    notification_ws_manager,
)
from utils.timezone import get_ist_now


class FakeFCMSender(BaseFCMSender):
    is_configured = True

    def __init__(self):
        self.sent = []
        self.result = FCMResult(
            accepted=True, message_id="projects/test/messages/msg-1"
        )
        self.raise_exc = None

    def send_data_message(
        self,
        *,
        token,
        data,
        ttl_seconds,
        priority="HIGH",
        collapse_key=None,
    ):
        if self.raise_exc is not None:
            raise self.raise_exc
        self.sent.append(
            {
                "token": token,
                "data": dict(data),
                "ttl_seconds": ttl_seconds,
                "priority": priority,
                "collapse_key": collapse_key,
            }
        )
        return self.result


class MobileRemoteCallTestCase(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        self.Session = sessionmaker(
            bind=self.engine, autoflush=False, autocommit=False
        )
        self.db = self.Session()

        self.admin_user, self.admin_emp = self._make_person(
            "mrc_admin", "ADMIN", "ADMINISTRATION", "+919000000001"
        )
        self.sales_user, self.sales_emp = self._make_person(
            "mrc_sales", "SALES_EXECUTIVE", "SALES", "+919000000002"
        )
        self.other_user, self.other_emp = self._make_person(
            "mrc_other", "SALES_EXECUTIVE", "SALES", "+919000000003"
        )

        self.lead = Lead(
            name="Alice Customer",
            phone="9876543210",
            status="NEW",
            source="Manual",
            assigned_to=self.admin_emp.id,
        )
        self.sales_lead = Lead(
            name="Bob Buyer",
            phone="9876543211",
            status="NEW",
            source="Manual",
            assigned_to=self.sales_emp.id,
        )
        self.db.add_all([self.lead, self.sales_lead])
        self.db.commit()
        self.db.refresh(self.lead)
        self.db.refresh(self.sales_lead)

        self._save_office_sim(self.admin_emp.id)
        self._save_office_sim(self.sales_emp.id)

        self.current_user = self.admin_user
        self.published = []
        self.fake_fcm = FakeFCMSender()
        set_fcm_sender(self.fake_fcm)

        self._ws_patch = patch.object(
            notification_ws_manager,
            "publish_to_user",
            side_effect=lambda uid, msg: self.published.append((uid, msg)),
        )
        self._ws_patch.start()

        def override_db():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        self.app = FastAPI()
        self.app.include_router(mobile_calls_router.router, prefix="/api")
        self.app.dependency_overrides[get_db] = override_db
        self.app.dependency_overrides[get_current_user] = lambda: self.current_user
        self.client = TestClient(self.app)

    def tearDown(self):
        self._ws_patch.stop()
        set_fcm_sender(None)
        self.client.close()
        self.app.dependency_overrides.clear()
        self.db.close()
        Base.metadata.drop_all(bind=self.engine)
        self.engine.dispose()

    # ------------------------------------------------------------------
    # Fixtures / helpers
    # ------------------------------------------------------------------
    def _make_person(self, username, role, department, phone):
        user = User(
            username=username,
            hashed_password="not-used",
            role=role,
            department=department,
            is_active=True,
        )
        self.db.add(user)
        self.db.commit()
        self.db.refresh(user)
        employee = Employee(
            user_id=user.id,
            name=username.replace("_", " ").title(),
            email=f"{username}@example.test",
            phone=phone,
            username=username,
            role=role,
            department=department,
            status="ACTIVE",
        )
        self.db.add(employee)
        self.db.commit()
        self.db.refresh(employee)
        return user, employee

    def _save_office_sim(self, employee_id, **overrides):
        values = dict(
            employee_id=employee_id,
            subscription_id=2,
            sim_slot=1,
            carrier_name="Jio",
            display_name="Office SIM",
            phone_number="+919999900001",
            phone_account_id="office-account-2",
            phone_account_component="com.android.phone/.TelephonyConnectionService",
            sim_fingerprint="a" * 64,
            status="VERIFIED",
            verified_at=get_ist_now(),
        )
        values.update(overrides)
        mapping = (
            self.db.query(OfficeSimMapping)
            .filter(OfficeSimMapping.employee_id == employee_id)
            .first()
        )
        if mapping is None:
            mapping = OfficeSimMapping(**values)
            self.db.add(mapping)
        else:
            for key, value in values.items():
                setattr(mapping, key, value)
        self.db.commit()
        return mapping

    def _as(self, user):
        self.current_user = user

    def _register_device(self, device_id="device-admin-1", **overrides):
        body = {
            "device_id": device_id,
            "device_name": "Pixel 8",
            "manufacturer": "Google",
            "model": "Pixel 8",
            "platform": "android",
            "os_version": "Android 15",
            "app_version": "1.0.0",
            "fcm_token": f"fcm-token-{device_id}",
            "push_enabled": True,
            "consent_granted": True,
            "consent_version": "v1",
            "capabilities": {
                "can_end_call": False,
                "web_end_call": False,
                "auto_call_foreground": True,
                "auto_call_background": False,
            },
            "permissions": {
                "call_phone": True,
                "read_call_log": True,
                "post_notifications": True,
            },
            "call_state": "IDLE",
            "sim_state": {"office_sim_present": True},
        }
        body.update(overrides)
        return self.client.post("/api/mobile-calls/devices/register", json=body)

    def _register_polling_device(self, device_id="device-poll-1", **overrides):
        overrides.setdefault("fcm_token", None)
        overrides.setdefault("push_enabled", False)
        overrides.setdefault(
            "capabilities",
            {
                "can_end_call": True,
                "web_end_call": True,
                "tap_to_call_fallback": True,
                "background_polling": True,
            },
        )
        return self._register_device(device_id, **overrides)

    def _device(self, device_id="device-admin-1"):
        return (
            self.db.query(MobileDevice)
            .filter(MobileDevice.device_id == device_id)
            .first()
        )

    def _request_row(self, request_id):
        self.db.expire_all()
        return (
            self.db.query(MobileCallRequest)
            .filter(MobileCallRequest.request_id == request_id)
            .first()
        )

    def _create_request(self, **overrides):
        body = {
            "lead_id": self.lead.id,
            "customer_phone": "9876543210",
            "customer_name": "Alice Customer",
        }
        body.update(overrides)
        return self.client.post("/api/mobile-calls/requests", json=body)

    def _received(self, request_id, **overrides):
        body = {"device_id": "device-admin-1", "waiting_confirmation": False}
        body.update(overrides)
        return self.client.post(
            f"/api/mobile-calls/requests/{request_id}/received", json=body
        )

    def _status(self, request_id, status, **overrides):
        body = {
            "device_id": "device-admin-1",
            "status": status,
            "attempt_id": "attempt-1",
            "sim_account_id": "subId:2",
            "sim_subscription_id": 2,
            "sim_label": "Office SIM",
            "sim_slot": 1,
            "sim_phone_number": "+919999900001",
        }
        body.update(overrides)
        return self.client.post(
            f"/api/mobile-calls/requests/{request_id}/status", json=body
        )

    def _result(self, request_id, **overrides):
        now = get_ist_now()
        body = {
            "device_id": "device-admin-1",
            "call_status": "COMPLETED",
            "duration_seconds": 42,
            "started_at": (now - timedelta(seconds=55)).isoformat(),
            "answered_at": (now - timedelta(seconds=48)).isoformat(),
            "ended_at": now.isoformat(),
            "native_call_reference": "native-1",
            "sim_account_id": "subId:2",
            "sim_subscription_id": 2,
            "sim_label": "Office SIM",
            "sim_slot": 1,
            "sim_phone_number": "+919999900001",
        }
        body.update(overrides)
        return self.client.post(
            f"/api/mobile-calls/requests/{request_id}/result", json=body
        )

    def _start_dialing_request(self, request_id="req-happy", **overrides):
        self._as(self.admin_user)
        self._register_device()
        created = self._create_request(request_id=request_id, **overrides)
        self.assertEqual(created.status_code, 201, created.text)
        request_id = created.json()["request_id"]
        received = self._received(request_id)
        self.assertEqual(received.status_code, 200, received.text)
        dialing = self._status(request_id, "DIALLING")
        self.assertEqual(dialing.status_code, 200, dialing.text)
        self.assertTrue(dialing.json()["accepted"], dialing.text)
        return request_id

    def _audit_actions(self, request_id):
        self.db.expire_all()
        return [
            row.action
            for row in self.db.query(AuditLog)
            .filter(AuditLog.entity_id == str(request_id))
            .order_by(AuditLog.id.asc())
            .all()
        ]

    def _register_employee_device(
        self,
        user,
        employee,
        device_id,
        *,
        polling=False,
        **overrides,
    ):
        has_mapping = (
            self.db.query(OfficeSimMapping)
            .filter(OfficeSimMapping.employee_id == employee.id)
            .first()
        )
        if has_mapping is None:
            self._save_office_sim(employee.id)
        previous = self.current_user
        self._as(user)
        try:
            if polling:
                response = self._register_polling_device(device_id, **overrides)
            else:
                response = self._register_device(device_id, **overrides)
        finally:
            self._as(previous)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def _link_manager(self, manager_user, manager_emp, report_user, report_emp):
        report_user.reporting_manager_id = manager_user.id
        report_emp.reporting_manager_id = manager_user.id
        report_emp.manager_id = manager_emp.id
        self.db.commit()

    # ------------------------------------------------------------------
    # Device registration / security
    # ------------------------------------------------------------------
    def test_device_registration_requires_explicit_consent(self):
        response = self._register_device(consent_granted=False)
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(self.db.query(MobileDevice).count(), 0)

    def test_device_registration_encrypts_token_and_never_returns_it(self):
        response = self._register_device()
        self.assertEqual(response.status_code, 201, response.text)
        data = response.json()
        self.assertTrue(data["is_active"])
        self.assertTrue(data["online"])
        self.assertTrue(data["fcm_registered"])
        self.assertTrue(data["push_enabled"])
        self.assertTrue(data["push_configured"])
        self.assertTrue(data["consent_granted"])
        self.assertNotIn("fcm-token-device-admin-1", response.text)
        self.assertNotIn("fcm_token", data)

        stored = self._device()
        self.assertNotEqual(stored.fcm_token_encrypted, "fcm-token-device-admin-1")
        self.assertEqual(
            decrypt_fcm_token(stored.fcm_token_encrypted),
            "fcm-token-device-admin-1",
        )
        self.assertEqual(
            stored.fcm_token_hash,
            hashlib.sha256(b"fcm-token-device-admin-1").hexdigest(),
        )
        listing = self.client.get("/api/mobile-calls/devices")
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertNotIn("fcm-token-device-admin-1", listing.text)

    def test_registering_new_device_revokes_previous_and_cancels_pending_request(self):
        self._register_device("device-admin-1")
        created = self._create_request(request_id="req-replace")
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(created.json()["status"], "SENDING")

        replaced = self._register_device(
            "device-admin-2", device_name="Samsung S24", manufacturer="Samsung"
        )
        self.assertEqual(replaced.status_code, 201, replaced.text)

        old = self._device("device-admin-1")
        new = self._device("device-admin-2")
        self.assertFalse(old.is_active)
        self.assertIsNone(old.fcm_token_encrypted)
        self.assertEqual(old.revocation_reason, "REPLACED_BY_NEW_DEVICE")
        self.assertTrue(new.is_active)

        row = self._request_row("req-replace")
        self.assertEqual(row.status, "CANCELLED")
        self.assertEqual(row.failure_code, "DEVICE_REVOKED")
        self.assertEqual(row.failure_message[:16], "The registered d")

        # Revoked device callbacks are rejected outright.
        late = self._received("req-replace")
        self.assertEqual(late.status_code, 403, late.text)

    def test_revoke_and_unregister_cancel_requests_and_clear_token(self):
        self._register_device()
        created = self._create_request(request_id="req-revoke")
        self.assertEqual(created.status_code, 201, created.text)
        revoked = self.client.post(
            "/api/mobile-calls/devices/revoke",
            json={"device_id": "device-admin-1"},
        )
        self.assertEqual(revoked.status_code, 200, revoked.text)
        self.assertFalse(revoked.json()["device"]["is_active"])
        self.assertFalse(revoked.json()["device"]["fcm_registered"])
        self.assertEqual(revoked.json()["summary"]["cancelled_requests"], 1)
        row = self._request_row("req-revoke")
        self.assertEqual(row.status, "CANCELLED")
        self.assertEqual(row.failure_code, "DEVICE_REVOKED")

        # Logout helper revokes the active device too.
        again = self._register_device()
        self.assertEqual(again.status_code, 201, again.text)
        summary = revoke_employee_devices(
            self.db,
            self.admin_emp.id,
            actor_user_id=self.admin_user.id,
            reason="LOGOUT",
            username=self.admin_user.username,
        )
        self.assertEqual(summary["revoked_devices"], 1)
        stored = self._device()
        self.assertFalse(stored.is_active)
        self.assertEqual(stored.revocation_reason, "LOGOUT")
        self.assertIsNone(stored.fcm_token_encrypted)

    def test_device_belongs_to_one_employee_and_cross_employee_access_denied(self):
        self._register_device()
        self._as(self.sales_user)
        stolen = self.client.post(
            "/api/mobile-calls/devices/token",
            json={
                "device_id": "device-admin-1",
                "fcm_token": "attacker-token",
                "push_enabled": True,
            },
        )
        self.assertEqual(stolen.status_code, 403, stolen.text)
        ctx = self.client.get(
            "/api/mobile-calls/context", params={"device_id": "device-admin-1"}
        )
        self.assertEqual(ctx.status_code, 403, ctx.text)

    def test_fcm_token_encryption_round_trip_and_tamper(self):
        encrypted = encrypt_fcm_token("token-value")
        self.assertEqual(decrypt_fcm_token(encrypted), "token-value")
        self.assertIsNone(decrypt_fcm_token(encrypted + "corrupt"))
        self.assertEqual(len(hash_fcm_token("token-value")), 64)

    # ------------------------------------------------------------------
    # Context / eligibility
    # ------------------------------------------------------------------
    def test_context_returns_eligible_mobile_sim_details_without_raw_token(self):
        self._register_device()
        response = self.client.get(
            "/api/mobile-calls/context", params={"lead_id": self.lead.id}
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertTrue(data["eligible"])
        self.assertTrue(data["can_place_call"])
        self.assertEqual(data["calling_method"], "MOBILE_SIM")
        self.assertEqual(data["calling_method_label"], "Call via Mobile SIM")
        self.assertEqual(data["call_origin"], "Web to Mobile SIM")
        self.assertEqual(data["customer_name"], "Alice Customer")
        self.assertEqual(data["customer_phone"], "9876543210")
        self.assertEqual(data["employee_id"], self.admin_emp.id)
        self.assertEqual(data["device"]["device_id"], "device-admin-1")
        self.assertEqual(data["office_sim"]["status"], "VERIFIED")
        self.assertEqual(data["office_sim"]["subscription_id"], 2)
        self.assertNotIn("fcm-token-device-admin-1", response.text)

    def test_context_reports_preflight_failures(self):
        # No device yet.
        response = self.client.get(
            "/api/mobile-calls/context", params={"lead_id": self.lead.id}
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()["eligible"])
        self.assertEqual(response.json()["failure_code"], "NO_REGISTERED_DEVICE")

        self._register_device()
        # Invalid phone.
        bad = self.client.get(
            "/api/mobile-calls/context",
            params={"lead_id": self.lead.id, "customer_phone": "12"},
        )
        self.assertEqual(bad.status_code, 200, bad.text)
        self.assertEqual(bad.json()["failure_code"], "INVALID_PHONE")

        # Device offline.
        device = self._device()
        device.last_seen_at = get_ist_now() - timedelta(minutes=30)
        self.db.commit()
        offline = self.client.get(
            "/api/mobile-calls/context", params={"lead_id": self.lead.id}
        )
        self.assertEqual(offline.json()["failure_code"], "DEVICE_OFFLINE")

        # Device already on a call.
        device.last_seen_at = get_ist_now()
        device.call_state = "OFFHOOK"
        self.db.commit()
        busy = self.client.get(
            "/api/mobile-calls/context", params={"lead_id": self.lead.id}
        )
        self.assertEqual(busy.json()["failure_code"], "DEVICE_BUSY")

        # Office SIM not configured.
        device.call_state = "IDLE"
        self.db.query(OfficeSimMapping).filter(
            OfficeSimMapping.employee_id == self.admin_emp.id
        ).delete()
        self.db.commit()
        sim_missing = self.client.get(
            "/api/mobile-calls/context", params={"lead_id": self.lead.id}
        )
        self.assertEqual(
            sim_missing.json()["failure_code"], "OFFICE_SIM_NOT_CONFIGURED"
        )

        # Unverified Office SIM.
        self._save_office_sim(self.admin_emp.id, status="REQUIRES_VERIFICATION")
        unverified = self.client.get(
            "/api/mobile-calls/context", params={"lead_id": self.lead.id}
        )
        self.assertEqual(
            unverified.json()["failure_code"], "OFFICE_SIM_UNVERIFIED"
        )

    def test_context_enforces_lead_access(self):
        self._as(self.sales_user)
        response = self.client.get(
            "/api/mobile-calls/context", params={"lead_id": self.lead.id}
        )
        self.assertEqual(response.status_code, 403, response.text)

    # ------------------------------------------------------------------
    # Create request / FCM dispatch / idempotency
    # ------------------------------------------------------------------
    def test_create_request_sends_high_priority_data_message_with_expiry(self):
        self._register_device()
        response = self._create_request(request_id="req-send", notes="Call about quote")
        self.assertEqual(response.status_code, 201, response.text)
        data = response.json()
        self.assertEqual(data["request_id"], "req-send")
        self.assertEqual(data["status"], "SENDING")
        self.assertEqual(data["status_label"], "Sending call request")
        self.assertEqual(data["calling_method_label"], "Call via Mobile SIM")
        self.assertEqual(data["call_origin"], "Web to Mobile SIM")
        self.assertTrue(data["can_cancel"])
        self.assertEqual(data["device_id"], "device-admin-1")
        self.assertEqual(data["office_sim"]["subscription_id"], 2)
        self.assertEqual(data["notes"], "Call about quote")
        self.assertEqual(data["fcm_message_id"], "projects/test/messages/msg-1")

        self.assertEqual(len(self.fake_fcm.sent), 1)
        sent = self.fake_fcm.sent[0]
        self.assertEqual(sent["token"], "fcm-token-device-admin-1")
        self.assertEqual(sent["priority"], "HIGH")
        self.assertGreater(sent["ttl_seconds"], 0)
        self.assertLessEqual(sent["ttl_seconds"], 60)
        self.assertEqual(sent["data"]["type"], "MOBILE_CALL_REQUEST")
        self.assertEqual(sent["data"]["request_id"], "req-send")
        self.assertEqual(sent["data"]["customer_phone"], "9876543210")
        self.assertEqual(sent["data"]["office_sim_subscription_id"], "2")
        self.assertEqual(sent["data"]["office_sim_account_id"], "office-account-2")
        self.assertEqual(sent["data"]["call_origin"], "Web to Mobile SIM")
        self.assertTrue(sent["data"]["expires_at_ms"].isdigit())

        self.assertTrue(self.published)
        uid, payload = self.published[-1]
        self.assertEqual(uid, self.admin_user.id)
        self.assertEqual(payload["type"], "mobile_call_status")
        self.assertEqual(payload["request"]["request_id"], "req-send")
        self.assertIn("MOBILE_CALL_REQUESTED", self._audit_actions("req-send"))

    def test_create_request_is_idempotent_and_rejects_foreign_request_id(self):
        self._register_device()
        first = self._create_request(request_id="req-idem")
        self.assertEqual(first.status_code, 201, first.text)
        second = self._create_request(request_id="req-idem")
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.json()["request_id"], "req-idem")
        self.assertEqual(second.json()["status"], "SENDING")
        self.assertEqual(len(self.fake_fcm.sent), 1)
        self.assertEqual(self.db.query(MobileCallRequest).count(), 1)

        self._as(self.sales_user)
        stolen = self._create_request(request_id="req-idem")
        self.assertEqual(stolen.status_code, 409, stolen.text)

    def test_second_request_while_active_is_blocked_as_device_busy(self):
        self._register_device()
        first = self._create_request(request_id="req-first")
        self.assertEqual(first.status_code, 201, first.text)
        second = self._create_request(request_id="req-second")
        self.assertEqual(second.status_code, 201, second.text)
        data = second.json()
        self.assertEqual(data["status"], "CALL_FAILED")
        self.assertEqual(data["failure_code"], "DEVICE_BUSY")
        self.assertFalse(data["can_cancel"])
        self.assertEqual(len(self.fake_fcm.sent), 1)
        self.assertEqual(self._request_row("req-first").status, "SENDING")

    def test_create_request_preflight_failures_are_persisted_not_dialled(self):
        # No registered device.
        no_device = self._create_request(request_id="req-nodev")
        self.assertEqual(no_device.status_code, 201, no_device.text)
        self.assertEqual(no_device.json()["status"], "DEVICE_OFFLINE")
        self.assertEqual(no_device.json()["failure_code"], "NO_REGISTERED_DEVICE")
        self.assertEqual(len(self.fake_fcm.sent), 0)

        self._register_device()
        # Office SIM not configured.
        self.db.query(OfficeSimMapping).filter(
            OfficeSimMapping.employee_id == self.admin_emp.id
        ).delete()
        self.db.commit()
        no_sim = self._create_request(request_id="req-nosim")
        self.assertEqual(no_sim.status_code, 201, no_sim.text)
        self.assertEqual(no_sim.json()["failure_code"], "OFFICE_SIM_NOT_CONFIGURED")
        self.assertEqual(len(self.fake_fcm.sent), 0)

        self._save_office_sim(self.admin_emp.id)
        # Offline device.
        device = self._device()
        device.last_seen_at = get_ist_now() - timedelta(minutes=30)
        self.db.commit()
        offline = self._create_request(request_id="req-offline")
        self.assertEqual(offline.status_code, 201, offline.text)
        self.assertEqual(offline.json()["status"], "DEVICE_OFFLINE")
        self.assertEqual(offline.json()["failure_code"], "DEVICE_OFFLINE")

        # Invalid phone.
        invalid = self._create_request(
            request_id="req-badphone", customer_phone="not-a-number"
        )
        self.assertEqual(invalid.status_code, 400, invalid.text)
        self.assertIsNone(self._request_row("req-badphone"))

    def test_fcm_not_configured_blocks_request(self):
        self._register_device()
        self.fake_fcm.is_configured = False
        response = self._create_request(request_id="req-nofcm")
        self.assertEqual(response.status_code, 201, response.text)
        data = response.json()
        self.assertEqual(data["status"], "CALL_FAILED")
        self.assertEqual(data["failure_code"], "FCM_NOT_CONFIGURED")
        self.assertEqual(len(self.fake_fcm.sent), 0)
        actions = self._audit_actions("req-nofcm")
        self.assertIn("MOBILE_CALL_REQUEST_BLOCKED", actions)

    def test_invalid_fcm_token_is_cleared_and_next_request_reports_missing(self):
        self._register_device()
        self.fake_fcm.result = FCMResult(
            accepted=False,
            error_code="UNREGISTERED",
            error_message="Requested entity was not found.",
            invalid_token=True,
        )
        response = self._create_request(request_id="req-badtoken")
        self.assertEqual(response.status_code, 201, response.text)
        data = response.json()
        self.assertEqual(data["status"], "CALL_FAILED")
        self.assertEqual(data["failure_code"], "FCM_TOKEN_INVALID")
        device = self._device()
        self.assertFalse(device.fcm_token_valid)
        self.assertFalse(device.push_enabled)
        self.assertIsNone(device.fcm_token_encrypted)
        self.assertIn("MOBILE_DEVICE_TOKEN_INVALID", self._audit_actions(device.device_id))

        second = self._create_request(request_id="req-after-badtoken")
        self.assertEqual(second.status_code, 201, second.text)
        self.assertEqual(second.json()["status"], "DEVICE_OFFLINE")
        self.assertEqual(second.json()["failure_code"], "FCM_TOKEN_MISSING")

    def test_fcm_send_exception_is_handled_as_failure(self):
        self._register_device()
        self.fake_fcm.raise_exc = RuntimeError("network down")
        response = self._create_request(request_id="req-fcmexc")
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["status"], "CALL_FAILED")
        self.assertEqual(response.json()["failure_code"], "FCM_SEND_FAILED")

    # ------------------------------------------------------------------
    # Polling fallback delivery (no Firebase required on device/server)
    # ------------------------------------------------------------------
    def test_polling_tokenless_device_registers_context_eligible_and_queued(self):
        registered = self._register_polling_device()
        self.assertEqual(registered.status_code, 201, registered.text)
        device = registered.json()
        self.assertTrue(device["is_active"])
        self.assertTrue(device["background_polling"])
        self.assertFalse(device["fcm_registered"])
        self.assertFalse(device["push_enabled"])

        context = self.client.get(
            "/api/mobile-calls/context", params={"lead_id": self.lead.id}
        )
        self.assertEqual(context.status_code, 200, context.text)
        ctx = context.json()
        self.assertTrue(ctx["eligible"], ctx)
        self.assertTrue(ctx["can_place_call"])
        self.assertIsNone(ctx["failure_code"])
        self.assertTrue(ctx["device"]["background_polling"])
        self.assertEqual(ctx["office_sim"]["status"], "VERIFIED")

        created = self._create_request(request_id="req-poll-1")
        self.assertEqual(created.status_code, 201, created.text)
        payload = created.json()
        self.assertEqual(payload["status"], "SENDING")
        self.assertIsNone(payload["failure_code"])
        self.assertIsNone(payload["fcm_message_id"])
        self.assertTrue(payload["device_can_end_call"])
        self.assertFalse(payload["end_requested"])
        self.assertEqual(len(self.fake_fcm.sent), 0)
        self.assertIn(
            "MOBILE_CALL_REQUEST_QUEUED_POLLING", self._audit_actions("req-poll-1")
        )

        heartbeat = self.client.post(
            "/api/mobile-calls/devices/heartbeat",
            json={
                "device_id": "device-poll-1",
                "call_state": "IDLE",
                "app_version": "1.0.3",
            },
        )
        self.assertEqual(heartbeat.status_code, 200, heartbeat.text)
        hb = heartbeat.json()
        self.assertTrue(hb["accepted"])
        self.assertEqual(
            [row["request_id"] for row in hb["pending_requests"]], ["req-poll-1"]
        )
        pending = hb["pending_requests"][0]
        self.assertEqual(pending["status"], "SENDING")
        self.assertIsInstance(pending["expires_at_ms"], int)
        self.assertEqual(pending["customer_phone"], "9876543210")
        self.assertNotIn("fcm-token", heartbeat.text)

        # Another employee must never poll this device or read its requests.
        self._as(self.sales_user)
        foreign = self.client.post(
            "/api/mobile-calls/devices/heartbeat",
            json={"device_id": "device-poll-1"},
        )
        self.assertEqual(foreign.status_code, 403, foreign.text)
        self._as(self.admin_user)

        # Device confirms receipt and dial authorization; polling stops
        # returning it once it leaves pre-dial state.
        received = self._received("req-poll-1", device_id="device-poll-1")
        self.assertEqual(received.status_code, 200, received.text)
        self.assertTrue(received.json()["accepted"])
        self.assertTrue(received.json()["should_dial"])
        dialing = self._status(
            "req-poll-1", "DIALLING", device_id="device-poll-1"
        )
        self.assertEqual(dialing.status_code, 200, dialing.text)
        self.assertTrue(dialing.json()["accepted"])
        self.assertTrue(dialing.json()["should_dial"])
        hb_active = self.client.post(
            "/api/mobile-calls/devices/heartbeat",
            json={"device_id": "device-poll-1", "call_state": "OFFHOOK"},
        )
        self.assertEqual(hb_active.json()["pending_requests"], [])
        self.assertEqual(
            hb_active.json()["active_request"]["request_id"], "req-poll-1"
        )

        result = self._result("req-poll-1", device_id="device-poll-1")
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["request"]["status"], "CALL_ENDED")
        self.assertEqual(result.json()["request"]["duration_seconds"], 42)
        self.db.expire_all()
        logs = self.db.query(CallLog).all()
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0].call_origin, "Web to Mobile SIM")
        self.assertEqual(logs[0].remote_call_request_id, "req-poll-1")
        self.assertEqual(logs[0].duration_seconds, 42)

        terminal_hb = self.client.post(
            "/api/mobile-calls/devices/heartbeat",
            json={"device_id": "device-poll-1"},
        )
        self.assertEqual(terminal_hb.json()["pending_requests"], [])
        self.assertIsNone(terminal_hb.json()["active_request"])

    def test_polling_fallback_when_fcm_not_configured(self):
        self.fake_fcm.is_configured = False
        registered = self._register_polling_device(
            "device-poll-nofcm",
            fcm_token="stale-but-present-token",
            push_enabled=True,
        )
        self.assertEqual(registered.status_code, 201, registered.text)
        context = self.client.get(
            "/api/mobile-calls/context", params={"lead_id": self.lead.id}
        )
        self.assertEqual(context.status_code, 200, context.text)
        self.assertTrue(context.json()["eligible"], context.text)

        created = self._create_request(
            request_id="req-poll-nofcm", device_id="device-poll-nofcm"
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(created.json()["status"], "SENDING")
        self.assertIsNone(created.json()["failure_code"])
        self.assertEqual(len(self.fake_fcm.sent), 0)
        self.assertIn(
            "MOBILE_CALL_REQUEST_QUEUED_POLLING",
            self._audit_actions("req-poll-nofcm"),
        )
        hb = self.client.post(
            "/api/mobile-calls/devices/heartbeat",
            json={"device_id": "device-poll-nofcm"},
        )
        self.assertEqual(
            [r["request_id"] for r in hb.json()["pending_requests"]],
            ["req-poll-nofcm"],
        )

    def test_polling_fallback_on_fcm_send_failure_and_invalid_token(self):
        self._register_polling_device(
            "device-poll-fail",
            fcm_token="token-poll-ok",
            push_enabled=True,
        )
        self.fake_fcm.raise_exc = RuntimeError("FCM network down")
        failed = self._create_request(request_id="req-poll-fail")
        self.assertEqual(failed.status_code, 201, failed.text)
        self.assertEqual(failed.json()["status"], "SENDING")
        self.assertIsNone(failed.json()["failure_code"])
        self.assertEqual(len(self.fake_fcm.sent), 0)
        self.assertIn(
            "MOBILE_CALL_REQUEST_FCM_FALLBACK_POLLING",
            self._audit_actions("req-poll-fail"),
        )
        hb = self.client.post(
            "/api/mobile-calls/devices/heartbeat",
            json={"device_id": "device-poll-fail"},
        )
        self.assertIn(
            "req-poll-fail",
            [r["request_id"] for r in hb.json()["pending_requests"]],
        )

        # Clear the pending request before testing a second one.
        self.fake_fcm.raise_exc = None
        self.fake_fcm.result = FCMResult(accepted=True, message_id="cancel-ok")
        cancelled = self.client.post(
            "/api/mobile-calls/requests/req-poll-fail/cancel",
            json={"reason": "Retry with invalid token test"},
        )
        self.assertEqual(cancelled.status_code, 200, cancelled.text)

        self.fake_fcm.result = FCMResult(
            accepted=False,
            error_code="UNREGISTERED",
            error_message="Requested entity was not found.",
            invalid_token=True,
        )
        bad = self._create_request(request_id="req-poll-badtoken")
        self.assertEqual(bad.status_code, 201, bad.text)
        self.assertEqual(bad.json()["status"], "SENDING")
        self.assertIsNone(bad.json()["failure_code"])
        stored = (
            self.db.query(MobileDevice)
            .filter(MobileDevice.device_id == "device-poll-fail")
            .first()
        )
        self.assertFalse(stored.fcm_token_valid)
        self.assertIsNone(stored.fcm_token_encrypted)
        self.assertFalse(stored.push_enabled)
        self.assertIn(
            "MOBILE_DEVICE_TOKEN_INVALID",
            self._audit_actions("device-poll-fail"),
        )
        self.assertIn(
            "MOBILE_CALL_REQUEST_FCM_FALLBACK_POLLING",
            self._audit_actions("req-poll-badtoken"),
        )
        # The queued request is returned on the next authenticated heartbeat
        # even after the invalid token was cleared.
        hb2 = self.client.post(
            "/api/mobile-calls/devices/heartbeat",
            json={"device_id": "device-poll-fail"},
        )
        self.assertIn(
            "req-poll-badtoken",
            [r["request_id"] for r in hb2.json()["pending_requests"]],
        )
        # Cancel the pending request so the device is no longer reported busy,
        # then confirm the polling capability alone keeps it eligible.
        cancelled2 = self.client.post(
            "/api/mobile-calls/requests/req-poll-badtoken/cancel",
            json={"reason": "Test cleanup"},
        )
        self.assertEqual(cancelled2.status_code, 200, cancelled2.text)
        context = self.client.get(
            "/api/mobile-calls/context", params={"lead_id": self.lead.id}
        )
        self.assertTrue(context.json()["eligible"], context.text)

    def test_polling_device_end_call_queues_until_device_confirms(self):
        self._register_polling_device("device-poll-end")
        created = self._create_request(
            request_id="req-poll-end", device_id="device-poll-end"
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertTrue(created.json()["device_can_end_call"])
        self.assertFalse(created.json()["end_requested"])
        self._received("req-poll-end", device_id="device-poll-end")
        dialing = self._status(
            "req-poll-end", "DIALLING", device_id="device-poll-end"
        )
        self.assertTrue(dialing.json()["accepted"], dialing.text)
        self.assertTrue(dialing.json()["request"]["can_end_call"])
        self.assertFalse(dialing.json()["request"]["end_requested"])

        sent_before = len(self.fake_fcm.sent)
        ended = self.client.post("/api/mobile-calls/requests/req-poll-end/end")
        self.assertEqual(ended.status_code, 200, ended.text)
        body = ended.json()
        self.assertTrue(body["end_command_dispatched"])
        self.assertTrue(body["request"]["end_requested"])
        self.assertIsNotNone(body["request"]["end_requested_at"])
        self.assertTrue(body["request"]["end_command_dispatched"])
        self.assertEqual(body["request"]["status"], "DIALLING")
        self.assertIn("queued", body["message"].lower())
        self.assertEqual(len(self.fake_fcm.sent), sent_before)
        first_requested_at = body["request"]["end_requested_at"]
        self.assertIn(
            "MOBILE_CALL_END_REQUESTED", self._audit_actions("req-poll-end")
        )

        again = self.client.post("/api/mobile-calls/requests/req-poll-end/end")
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(again.json()["request"]["end_requested_at"], first_requested_at)
        self.assertEqual(again.json()["request"]["status"], "DIALLING")
        self.assertEqual(len(self.fake_fcm.sent), sent_before)

        hb = self.client.post(
            "/api/mobile-calls/devices/heartbeat",
            json={"device_id": "device-poll-end", "call_state": "OFFHOOK"},
        )
        self.assertEqual(hb.status_code, 200, hb.text)
        active = hb.json()["active_request"]
        self.assertEqual(active["request_id"], "req-poll-end")
        self.assertTrue(active["end_requested"])
        self.assertTrue(active["end_command_dispatched"])
        self.assertIsNotNone(active["end_requested_at"])
        self.assertEqual(active["status"], "DIALLING")

        result = self._result("req-poll-end", device_id="device-poll-end")
        self.assertEqual(result.status_code, 200, result.text)
        final = result.json()["request"]
        self.assertEqual(final["status"], "CALL_ENDED")
        self.assertTrue(final["end_requested"])

    def test_polling_device_end_call_fcm_invalid_token_falls_back_to_polling(self):
        self._register_polling_device(
            "device-poll-end-fcm",
            fcm_token="token-poll-end",
            push_enabled=True,
        )
        created = self._create_request(
            request_id="req-poll-end-fcm", device_id="device-poll-end-fcm"
        )
        self.assertEqual(created.status_code, 201, created.text)
        self._received("req-poll-end-fcm", device_id="device-poll-end-fcm")
        dialing = self._status(
            "req-poll-end-fcm", "DIALLING", device_id="device-poll-end-fcm"
        )
        self.assertTrue(dialing.json()["accepted"], dialing.text)
        self.fake_fcm.result = FCMResult(
            accepted=False,
            error_code="UNREGISTERED",
            error_message="not registered",
            invalid_token=True,
        )
        ended = self.client.post(
            "/api/mobile-calls/requests/req-poll-end-fcm/end"
        )
        self.assertEqual(ended.status_code, 200, ended.text)
        body = ended.json()
        self.assertTrue(body["end_command_dispatched"])
        self.assertTrue(body["request"]["end_requested"])
        self.assertEqual(body["request"]["status"], "DIALLING")
        self.assertIn("queued", body["message"].lower())
        self.assertEqual(self.fake_fcm.sent[-1]["data"]["type"], "MOBILE_CALL_END")
        stored = self._device("device-poll-end-fcm")
        self.assertIsNone(stored.fcm_token_encrypted)
        self.assertFalse(stored.fcm_token_valid)
        self.assertFalse(stored.push_enabled)
        actions = self._audit_actions("req-poll-end-fcm")
        self.assertIn("MOBILE_CALL_END_REQUESTED", actions)
        self.assertIn(
            "MOBILE_DEVICE_TOKEN_INVALID",
            self._audit_actions("device-poll-end-fcm"),
        )

    def test_tokenless_device_without_polling_capability_is_still_blocked(self):
        registered = self._register_device(
            "device-no-poll",
            fcm_token=None,
            push_enabled=False,
            capabilities={"can_end_call": False},
        )
        self.assertEqual(registered.status_code, 201, registered.text)
        self.assertFalse(registered.json()["background_polling"])
        context = self.client.get(
            "/api/mobile-calls/context", params={"lead_id": self.lead.id}
        )
        self.assertFalse(context.json()["eligible"])
        self.assertEqual(context.json()["failure_code"], "FCM_TOKEN_MISSING")
        created = self._create_request(request_id="req-no-poll")
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(created.json()["status"], "DEVICE_OFFLINE")
        self.assertEqual(created.json()["failure_code"], "FCM_TOKEN_MISSING")
        self.assertEqual(len(self.fake_fcm.sent), 0)

    # ------------------------------------------------------------------
    # Request lifecycle: received, dialling, connected, ended
    # ------------------------------------------------------------------
    def test_full_call_lifecycle_creates_single_call_log_with_origin(self):
        self._register_device()
        created = self._create_request(request_id="req-happy", notes="Discuss plan")
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(created.json()["status"], "SENDING")

        received = self._received("req-happy")
        self.assertEqual(received.status_code, 200, received.text)
        self.assertEqual(received.json()["request"]["status"], "REQUEST_RECEIVED")
        self.assertEqual(
            received.json()["request"]["status_label"], "Request received"
        )
        self.assertTrue(received.json()["should_dial"])

        dialing = self._status("req-happy", "DIALLING")
        self.assertEqual(dialing.status_code, 200, dialing.text)
        dial_payload = dialing.json()
        self.assertTrue(dial_payload["accepted"])
        self.assertTrue(dial_payload["should_dial"])
        self.assertEqual(dial_payload["request"]["status"], "DIALLING")
        self.assertEqual(dial_payload["request"]["status_label"], "Dialling")
        self.assertFalse(dial_payload["request"]["can_cancel"])
        self.assertFalse(dial_payload["request"]["can_end_call"])
        self.assertEqual(dial_payload["request"]["sim_account_id"], "subId:2")
        self.assertEqual(dial_payload["request"]["sim_slot"], 1)
        self.assertIsNotNone(dial_payload["request"]["dialing_at"])

        # DIALLING creates the pending call-history row through the existing
        # manual-call pipeline with the remote origin metadata.
        self.db.expire_all()
        call_logs = self.db.query(CallLog).all()
        self.assertEqual(len(call_logs), 1)
        attempt = call_logs[0]
        self.assertEqual(attempt.call_status, "DIALING")
        self.assertEqual(attempt.provider_call_id, "req-happy")
        self.assertEqual(attempt.call_origin, "Web to Mobile SIM")
        self.assertEqual(attempt.remote_call_request_id, "req-happy")
        self.assertEqual(attempt.lead_id, self.lead.id)
        self.assertEqual(attempt.employee_id, self.admin_emp.id)
        self.assertEqual(attempt.call_direction, "OUTBOUND")
        self.assertEqual(attempt.to_number, "9876543210")

        result = self._result("req-happy")
        self.assertEqual(result.status_code, 200, result.text)
        final = result.json()
        self.assertTrue(final["accepted"])
        self.assertEqual(final["request"]["status"], "CALL_ENDED")
        self.assertEqual(final["request"]["status_label"], "Call ended")
        self.assertEqual(final["request"]["duration_seconds"], 42)
        self.assertEqual(final["request"]["connected_at"] is not None, True)
        self.assertEqual(final["request"]["call_log_id"], attempt.id)
        statuses = [
            item["status"] for item in final["request"]["status_history"]
        ]
        self.assertEqual(
            statuses,
            [
                "SENDING",
                "REQUEST_RECEIVED",
                "DIALLING",
                "CONNECTED",
                "CALL_ENDED",
            ],
        )

        self.db.expire_all()
        final_logs = self.db.query(CallLog).all()
        self.assertEqual(len(final_logs), 1)
        call = final_logs[0]
        self.assertEqual(call.id, attempt.id)
        self.assertEqual(call.call_status, "COMPLETED")
        self.assertEqual(call.duration_seconds, 42)
        self.assertEqual(call.call_origin, "Web to Mobile SIM")
        self.assertEqual(call.remote_call_request_id, "req-happy")
        self.assertEqual(call.lead_id, self.lead.id)
        self.assertEqual(call.employee_id, self.admin_emp.id)
        self.assertEqual(call.to_number, "9876543210")
        self.assertEqual(call.call_direction, "OUTBOUND")
        self.assertEqual(call.sim_account_id, "subId:2")
        self.assertEqual(call.sim_label, "Office SIM")
        self.assertEqual(call.sim_slot, 1)
        self.assertEqual(call.notes, "Discuss plan")
        self.assertIsNotNone(call.started_at)
        self.assertIsNotNone(call.answered_at)
        self.assertIsNotNone(call.ended_at)
        self.assertIsNone(call.recording_url)

        # Retrying the final result is idempotent and never duplicates history.
        retried = self._result("req-happy")
        self.assertEqual(retried.status_code, 200, retried.text)
        self.assertEqual(retried.json()["reason"], "ALREADY_FINALIZED")
        self.assertEqual(
            [
                item["status"]
                for item in retried.json()["request"]["status_history"]
            ].count("CALL_ENDED"),
            1,
        )
        self.db.expire_all()
        self.assertEqual(self.db.query(CallLog).count(), 1)

        # WebSocket events are scoped to the requesting user and never fake
        # connection before Android/call-log evidence.
        events = [
            payload["event"]
            for uid, payload in self.published
            if uid == self.admin_user.id and payload.get("request", {}).get("request_id") == "req-happy"
        ]
        self.assertIn("sending", events)
        self.assertIn("connected", events)
        self.assertIn("call_ended", events)
        self.assertLess(events.index("connected"), events.index("call_ended"))
        self.assertEqual(events.count("call_ended"), 1)
        for _, payload in self.published:
            self.assertEqual(payload["type"], "mobile_call_status")

        actions = self._audit_actions("req-happy")
        self.assertIn("MOBILE_CALL_REQUESTED", actions)
        self.assertIn("MOBILE_CALL_DIALLING", actions)
        self.assertIn("MOBILE_CALL_CONNECTED", actions)
        self.assertIn("MOBILE_CALL_ENDED", actions)
        self.assertEqual(actions.count("MOBILE_CALL_ENDED"), 1)

    def test_dialing_requires_receipt_and_is_idempotent_per_attempt(self):
        self._register_device()
        created = self._create_request(request_id="req-dial-idem")
        self.assertEqual(created.status_code, 201, created.text)
        early = self._status("req-dial-idem", "DIALLING")
        self.assertEqual(early.status_code, 200, early.text)
        self.assertFalse(early.json()["accepted"])
        self.assertEqual(early.json()["reason"], "REQUEST_NOT_RECEIVED")
        self.assertFalse(early.json()["should_dial"])
        self.assertEqual(self.db.query(CallLog).count(), 0)

        self._received("req-dial-idem")
        first = self._status("req-dial-idem", "DIALLING", attempt_id="att-A")
        self.assertTrue(first.json()["should_dial"])
        retry = self._status("req-dial-idem", "DIALLING", attempt_id="att-A")
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertTrue(retry.json()["accepted"])
        self.assertTrue(retry.json()["should_dial"])
        self.assertEqual(retry.json()["reason"], "IDEMPOTENT_RETRY")
        other_attempt = self._status(
            "req-dial-idem", "DIALLING", attempt_id="att-B"
        )
        self.assertFalse(other_attempt.json()["accepted"])
        self.assertEqual(other_attempt.json()["reason"], "ALREADY_DIALLING")
        self.assertFalse(other_attempt.json()["should_dial"])
        self.assertEqual(self.db.query(CallLog).count(), 1)

    def test_waiting_confirmation_fallback_and_cancel(self):
        self._register_device()
        created = self._create_request(request_id="req-fallback")
        self.assertEqual(created.status_code, 201, created.text)
        waiting = self._received(
            "req-fallback",
            waiting_confirmation=True,
            fallback_reason="BACKGROUND_RESTRICTION",
        )
        self.assertEqual(waiting.status_code, 200, waiting.text)
        self.assertTrue(waiting.json()["accepted"])
        self.assertFalse(waiting.json()["should_dial"])
        self.assertEqual(waiting.json()["reason"], "WAITING_CONFIRMATION")
        self.assertEqual(
            waiting.json()["request"]["status"], "WAITING_CONFIRMATION"
        )
        self.assertEqual(
            waiting.json()["request"]["status_label"],
            "Waiting for mobile confirmation",
        )
        self.assertIsNotNone(waiting.json()["request"]["waiting_confirmation_at"])

        cancelled = self.client.post(
            "/api/mobile-calls/requests/req-fallback/cancel",
            json={"reason": "Customer asked to call later"},
        )
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual(cancelled.json()["status"], "CANCELLED")
        self.assertEqual(cancelled.json()["status_label"], "Call cancelled")
        self.assertFalse(cancelled.json()["can_cancel"])
        self.assertEqual(len(self.fake_fcm.sent), 2)
        self.assertEqual(self.fake_fcm.sent[-1]["data"]["type"], "MOBILE_CALL_CANCEL")
        self.assertEqual(self.fake_fcm.sent[-1]["data"]["request_id"], "req-fallback")

        late = self._status("req-fallback", "DIALLING")
        self.assertEqual(late.status_code, 200, late.text)
        self.assertFalse(late.json()["accepted"])
        self.assertFalse(late.json()["should_dial"])
        self.assertEqual(late.json()["request"]["status"], "CANCELLED")
        self.assertEqual(self.db.query(CallLog).count(), 0)

    def test_cancel_is_not_allowed_after_dialing_and_is_owner_scoped(self):
        request_id = self._start_dialing_request("req-active-cancel")
        cancel = self.client.post(f"/api/mobile-calls/requests/{request_id}/cancel")
        self.assertEqual(cancel.status_code, 409, cancel.text)

        self._as(self.sales_user)
        read = self.client.get(f"/api/mobile-calls/requests/{request_id}")
        self.assertEqual(read.status_code, 403, read.text)

    def test_expiry_blocks_dial_and_publishes_expired_status(self):
        self._register_device()
        created = self._create_request(request_id="req-expire")
        self.assertEqual(created.status_code, 201, created.text)
        self._received("req-expire")
        row = self._request_row("req-expire")
        row.expires_at = get_ist_now() - timedelta(seconds=5)
        self.db.commit()

        late = self._status("req-expire", "DIALLING")
        self.assertEqual(late.status_code, 200, late.text)
        payload = late.json()
        self.assertFalse(payload["accepted"])
        self.assertFalse(payload["should_dial"])
        self.assertEqual(payload["reason"], "REQUEST_EXPIRED")
        self.assertEqual(payload["request"]["status"], "REQUEST_EXPIRED")
        self.assertEqual(payload["request"]["status_label"], "Request expired")
        self.assertEqual(self.db.query(CallLog).count(), 0)

        # A connected result after expiry is rejected, never logged.
        connected = self._result("req-expire")
        self.assertEqual(connected.status_code, 409, connected.text)
        self.assertEqual(self.db.query(CallLog).count(), 0)

        # Received/late FCM also cannot dial an expired request.
        late_receipt = self._received("req-expire")
        self.assertEqual(late_receipt.status_code, 200, late_receipt.text)
        self.assertFalse(late_receipt.json()["should_dial"])
        self.assertFalse(late_receipt.json()["accepted"])

    def test_expiry_sweep_transitions_pending_requests(self):
        self._register_device()
        created = self._create_request(request_id="req-sweep")
        self.assertEqual(created.status_code, 201, created.text)
        row = self._request_row("req-sweep")
        row.expires_at = get_ist_now() - timedelta(seconds=1)
        self.db.commit()
        expired = expire_due_requests(self.db, employee_id=self.admin_emp.id)
        self.assertEqual([r.request_id for r in expired], ["req-sweep"])
        self.assertEqual(self._request_row("req-sweep").status, "REQUEST_EXPIRED")
        self.assertTrue(
            any(
                payload.get("request", {}).get("request_id") == "req-sweep"
                and payload.get("event") == "expired"
                for _, payload in self.published
            )
        )

    def test_heartbeat_returns_only_unexpired_pending_or_active_request(self):
        self._register_device()
        created = self._create_request(request_id="req-heartbeat")
        self.assertEqual(created.status_code, 201, created.text)
        hb = self.client.post(
            "/api/mobile-calls/devices/heartbeat",
            json={
                "device_id": "device-admin-1",
                "call_state": "IDLE",
                "app_version": "1.0.1",
            },
        )
        self.assertEqual(hb.status_code, 200, hb.text)
        data = hb.json()
        self.assertTrue(data["accepted"])
        self.assertEqual(data["device"]["app_version"], "1.0.1")
        self.assertEqual(
            [r["request_id"] for r in data["pending_requests"]], ["req-heartbeat"]
        )
        self.assertIsNone(data["active_request"])
        self.assertNotIn("fcm-token-device-admin-1", hb.text)

        self._received("req-heartbeat")
        self._status("req-heartbeat", "DIALLING")
        hb2 = self.client.post(
            "/api/mobile-calls/devices/heartbeat",
            json={"device_id": "device-admin-1", "call_state": "OFFHOOK"},
        )
        self.assertEqual(hb2.status_code, 200, hb2.text)
        self.assertEqual(hb2.json()["pending_requests"], [])
        self.assertEqual(
            hb2.json()["active_request"]["request_id"], "req-heartbeat"
        )

        row = self._request_row("req-heartbeat")
        row.status = "REQUEST_RECEIVED"
        row.dialing_at = None
        row.expires_at = get_ist_now() - timedelta(seconds=5)
        self.db.commit()
        hb3 = self.client.post(
            "/api/mobile-calls/devices/heartbeat",
            json={"device_id": "device-admin-1"},
        )
        self.assertEqual(hb3.status_code, 200, hb3.text)
        self.assertEqual(hb3.json()["pending_requests"], [])
        self.assertEqual(self._request_row("req-heartbeat").status, "REQUEST_EXPIRED")

    # ------------------------------------------------------------------
    # SIM enforcement and device-confirmed statuses
    # ------------------------------------------------------------------
    def test_dialing_requires_matching_office_sim_identity(self):
        self._register_device()
        self._create_request(request_id="req-sim")
        self._received("req-sim")
        missing_identity = self._status(
            "req-sim", "DIALLING", sim_account_id=None, sim_subscription_id=None
        )
        self.assertEqual(missing_identity.status_code, 422, missing_identity.text)

        wrong = self._status(
            "req-sim",
            "DIALLING",
            sim_account_id="subId:1",
            sim_subscription_id=1,
        )
        self.assertEqual(wrong.status_code, 200, wrong.text)
        self.assertFalse(wrong.json()["accepted"])
        self.assertFalse(wrong.json()["should_dial"])
        self.assertEqual(wrong.json()["reason"], "OFFICE_SIM_MISMATCH")
        self.assertEqual(wrong.json()["request"]["status"], "CALL_FAILED")
        self.assertEqual(self.db.query(CallLog).count(), 0)

    def test_dialing_rejects_changed_unverified_or_missing_sim_and_busy_device(self):
        self._register_device()
        self._create_request(request_id="req-sim2")
        self._received("req-sim2")
        mapping = (
            self.db.query(OfficeSimMapping)
            .filter(OfficeSimMapping.employee_id == self.admin_emp.id)
            .first()
        )
        original_fp = mapping.sim_fingerprint
        mapping.sim_fingerprint = "b" * 64
        self.db.commit()
        changed = self._status("req-sim2", "DIALLING")
        self.assertFalse(changed.json()["accepted"])
        self.assertEqual(changed.json()["reason"], "OFFICE_SIM_CHANGED")

        # Request created while verified, then Office SIM becomes unverified
        # before dialling: the device callback must fail closed.
        mapping.sim_fingerprint = original_fp
        mapping.status = "VERIFIED"
        self.db.commit()
        self._create_request(request_id="req-sim3")
        self._received("req-sim3")
        mapping.status = "REQUIRES_VERIFICATION"
        self.db.commit()
        unverified = self._status("req-sim3", "DIALLING")
        self.assertFalse(unverified.json()["accepted"])
        self.assertEqual(unverified.json()["reason"], "OFFICE_SIM_UNVERIFIED")

        # Fresh request while device reports an active call gets CALL_FAILED
        # DEVICE_BUSY during eligibility (never dialled).
        mapping.status = "VERIFIED"
        self.db.commit()
        device = self._device()
        device.call_state = "RINGING"
        self.db.commit()
        busy = self._create_request(request_id="req-busy")
        self.assertEqual(busy.json()["status"], "CALL_FAILED")
        self.assertEqual(busy.json()["failure_code"], "DEVICE_BUSY")

    def test_connected_status_requires_android_call_log_evidence(self):
        request_id = self._start_dialing_request("req-connected")
        missing = self._status(
            request_id, "CONNECTED", duration_seconds=12
        )
        self.assertEqual(missing.status_code, 422, missing.text)
        zero = self._status(
            request_id,
            "CONNECTED",
            duration_seconds=0,
            connected_evidence="ANDROID_CALL_LOG",
        )
        self.assertEqual(zero.status_code, 422, zero.text)
        wrong_sim = self._status(
            request_id,
            "CONNECTED",
            duration_seconds=12,
            connected_evidence="ANDROID_CALL_LOG",
            sim_account_id="phoneAccount:personal",
            sim_subscription_id=1,
        )
        self.assertEqual(wrong_sim.status_code, 422, wrong_sim.text)
        self.assertEqual(self._request_row(request_id).status, "DIALLING")

        valid = self._status(
            request_id,
            "CONNECTED",
            duration_seconds=12,
            connected_evidence="ANDROID_CALL_LOG",
            connected_at=get_ist_now().isoformat(),
        )
        self.assertEqual(valid.status_code, 200, valid.text)
        self.assertTrue(valid.json()["accepted"])
        self.assertEqual(valid.json()["request"]["status"], "CONNECTED")
        self.assertEqual(valid.json()["request"]["status_label"], "Call connected")
        self.db.expire_all()
        log = self.db.query(CallLog).first()
        self.assertEqual(log.call_status, "COMPLETED")
        self.assertEqual(log.duration_seconds, 12)

        final = self._result(request_id, duration_seconds=15)
        self.assertEqual(final.status_code, 200, final.text)
        self.assertEqual(final.json()["request"]["status"], "CALL_ENDED")
        self.db.expire_all()
        self.assertEqual(self.db.query(CallLog).count(), 1)
        self.assertEqual(self.db.query(CallLog).first().duration_seconds, 15)

    def test_negative_result_before_dialling_fails_without_fake_call_log(self):
        self._register_device()
        created = self._create_request(request_id="req-predial-fail")
        self.assertEqual(created.status_code, 201, created.text)
        self._received("req-predial-fail")
        result = self._result(
            "req-predial-fail",
            call_status="FAILED",
            duration_seconds=0,
            failure_code="NO_NETWORK",
            failure_message="No network on the phone.",
        )
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.json()["accepted"])
        self.assertEqual(result.json()["request"]["status"], "CALL_FAILED")
        self.assertEqual(
            result.json()["request"]["failure_code"], "NO_NETWORK"
        )
        self.assertEqual(self.db.query(CallLog).count(), 0)

        connected = self._result(
            "req-predial-fail", call_status="COMPLETED", duration_seconds=10
        )
        self.assertEqual(connected.status_code, 200, connected.text)
        self.assertEqual(connected.json()["reason"], "ALREADY_FINALIZED")
        self.assertEqual(self.db.query(CallLog).count(), 0)

    def test_connected_result_without_dialling_authorization_is_rejected(self):
        self._register_device()
        self._create_request(request_id="req-noauth")
        self._received("req-noauth")
        result = self._result("req-noauth")
        self.assertEqual(result.status_code, 409, result.text)
        self.assertEqual(self._request_row("req-noauth").status, "REQUEST_RECEIVED")
        self.assertEqual(self.db.query(CallLog).count(), 0)

    def test_dialled_call_negative_outcome_updates_same_call_log(self):
        request_id = self._start_dialing_request("req-noanswer")
        result = self._result(
            request_id,
            call_status="NO_ANSWER",
            duration_seconds=0,
            answered_at=None,
            failure_code="NO_ANSWER",
            failure_message="Customer did not answer.",
        )
        self.assertEqual(result.status_code, 200, result.text)
        payload = result.json()
        self.assertTrue(payload["accepted"])
        self.assertEqual(payload["request"]["status"], "CALL_FAILED")
        self.assertEqual(payload["request"]["failure_code"], "NO_ANSWER")
        self.assertEqual(payload["request"]["status_label"], "Call failed")
        self.db.expire_all()
        logs = self.db.query(CallLog).all()
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0].call_status, "NO_ANSWER")
        self.assertEqual(logs[0].duration_seconds, 0)
        self.assertEqual(logs[0].call_origin, "Web to Mobile SIM")
        self.assertEqual(logs[0].remote_call_request_id, request_id)

    def test_result_with_mismatched_sim_is_rejected(self):
        request_id = self._start_dialing_request("req-sim-result")
        bad = self._result(
            request_id, sim_account_id="phoneAccount:personal", sim_subscription_id=1
        )
        self.assertEqual(bad.status_code, 422, bad.text)
        self.assertEqual(self._request_row(request_id).status, "DIALLING")

    # ------------------------------------------------------------------
    # End-call capability
    # ------------------------------------------------------------------
    def test_end_call_hidden_when_unsupported_and_dispatches_when_supported(self):
        request_id = self._start_dialing_request("req-end")
        unsupported = self.client.post(
            f"/api/mobile-calls/requests/{request_id}/end"
        )
        self.assertEqual(unsupported.status_code, 409, unsupported.text)

        # Newer device advertises can_end_call + web_end_call.
        self._as(self.admin_user)
        self._register_device(
            capabilities={"can_end_call": True, "web_end_call": True}
        )
        received = self._received(request_id, device_id="device-admin-1")
        # Cannot acknowledge/dial again once already dialling; create a fresh
        # request on the capable device instead.
        self.assertTrue(received.json()["accepted"])
        self._result(request_id, call_status="CANCELLED", duration_seconds=0)

        # Simulate the device capability flip for a fresh request.
        device = self._device()
        device.capabilities_json = '{"can_end_call":true,"web_end_call":true}'
        self.db.commit()
        created = self._create_request(request_id="req-end-2")
        self.assertEqual(created.status_code, 201, created.text)
        self.assertTrue(created.json()["device_can_end_call"])
        self._received("req-end-2")
        dialing = self._status("req-end-2", "DIALLING")
        self.assertTrue(dialing.json()["accepted"], dialing.text)
        self.assertTrue(dialing.json()["request"]["can_end_call"])

        ended = self.client.post("/api/mobile-calls/requests/req-end-2/end")
        self.assertEqual(ended.status_code, 200, ended.text)
        body = ended.json()
        self.assertTrue(body["end_command_dispatched"])
        self.assertEqual(
            self.fake_fcm.sent[-1]["data"]["type"], "MOBILE_CALL_END"
        )
        self.assertEqual(
            self.fake_fcm.sent[-1]["data"]["request_id"], "req-end-2"
        )
        self.assertEqual(body["request"]["status"], "DIALLING")
        row = self._request_row("req-end-2")
        self.assertIsNotNone(row.end_requested_at)

        # A callback failure never marks the call ended on FCM acceptance.
        self.assertEqual(row.status, "DIALLING")

    def test_end_call_invalid_token_clears_token(self):
        self._register_device(
            capabilities={"can_end_call": True, "web_end_call": True}
        )
        created = self._create_request(request_id="req-end-badtoken")
        self.assertEqual(created.status_code, 201, created.text)
        self._received("req-end-badtoken")
        self._status("req-end-badtoken", "DIALLING")
        self.fake_fcm.result = FCMResult(
            accepted=False,
            error_code="UNREGISTERED",
            error_message="not registered",
            invalid_token=True,
        )
        response = self.client.post(
            "/api/mobile-calls/requests/req-end-badtoken/end"
        )
        self.assertEqual(response.status_code, 502, response.text)
        device = self._device()
        self.assertIsNone(device.fcm_token_encrypted)
        self.assertFalse(device.fcm_token_valid)
        self.assertFalse(device.push_enabled)

    def test_end_call_requires_web_end_call_on_polling_old_build(self):
        self._register_polling_device(
            "device-old-poll",
            capabilities={
                "can_end_call": True,
                "tap_to_call_fallback": True,
                "background_polling": True,
            },
        )
        created = self._create_request(
            request_id="req-old-poll", device_id="device-old-poll"
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertFalse(created.json()["device_can_end_call"])
        self._received("req-old-poll", device_id="device-old-poll")
        dialing = self._status(
            "req-old-poll", "DIALLING", device_id="device-old-poll"
        )
        self.assertTrue(dialing.json()["accepted"], dialing.text)
        self.assertFalse(dialing.json()["request"]["can_end_call"])

        ended = self.client.post("/api/mobile-calls/requests/req-old-poll/end")
        self.assertEqual(ended.status_code, 409, ended.text)
        self.assertIn("does not allow the web to end the call", ended.text)
        self.assertIsNone(self._request_row("req-old-poll").end_requested_at)
        self.assertNotIn("MOBILE_CALL_END_REQUESTED", self._audit_actions("req-old-poll"))

        # Raw native capability reporting is preserved for diagnostics; only
        # web-triggered end-call support is gated by the new flag.
        stored = self._device("device-old-poll")
        stored_caps = json.loads(stored.capabilities_json)
        self.assertTrue(stored_caps["can_end_call"])
        self.assertNotIn("web_end_call", stored_caps)
        self.assertTrue(stored_caps["background_polling"])
        self.assertFalse(ended.json()["detail"].startswith("Push notifications"))

    def test_end_call_requires_web_end_call_on_fcm_old_build(self):
        self._register_device(capabilities={"can_end_call": True})
        created = self._create_request(request_id="req-old-fcm")
        self.assertEqual(created.status_code, 201, created.text)
        self.assertFalse(created.json()["device_can_end_call"])
        self._received("req-old-fcm")
        dialing = self._status("req-old-fcm", "DIALLING")
        self.assertTrue(dialing.json()["accepted"], dialing.text)
        self.assertFalse(dialing.json()["request"]["can_end_call"])
        sent_before = len(self.fake_fcm.sent)

        ended = self.client.post("/api/mobile-calls/requests/req-old-fcm/end")
        self.assertEqual(ended.status_code, 409, ended.text)
        self.assertIn("does not allow the web to end the call", ended.text)
        self.assertIsNone(self._request_row("req-old-fcm").end_requested_at)
        self.assertEqual(len(self.fake_fcm.sent), sent_before)

    def test_forward_to_web_end_incapable_build_keeps_end_call_hidden(self):
        target_user, target_emp = self._make_person(
            "mrc_old_target", "SUPPORT_EXECUTIVE", "SUPPORT", "+919000000060"
        )
        self._register_employee_device(
            target_user,
            target_emp,
            "device-old-target",
            capabilities={"can_end_call": True},
        )
        self._start_dialing_request("req-old-fwd-src")

        targets = self.client.get("/api/mobile-calls/team-targets")
        self.assertEqual(targets.status_code, 200, targets.text)
        target = next(
            t for t in targets.json()["targets"] if t["employee_id"] == target_emp.id
        )
        self.assertFalse(target["device"]["can_end_call"])

        forwarded = self.client.post(
            "/api/mobile-calls/requests/req-old-fwd-src/forward",
            json={
                "target_employee_id": target_emp.id,
                "new_request_id": "req-old-fwd-new",
            },
        )
        self.assertEqual(forwarded.status_code, 201, forwarded.text)
        body = forwarded.json()
        self.assertTrue(body["handoff_queued"])
        self.assertFalse(body["request"]["device_can_end_call"])
        self.assertFalse(body["request"]["can_end_call"])

    # ------------------------------------------------------------------
    # Team callback handoff (forwarding)
    # ------------------------------------------------------------------
    def test_team_targets_scope_for_admin_manager_and_department_peer(self):
        support_mgr_user, support_mgr_emp = self._make_person(
            "mrc_support_mgr", "SUPPORT_MANAGER", "SUPPORT", "+919000000010"
        )
        self._link_manager(
            self.admin_user, self.admin_emp, support_mgr_user, support_mgr_emp
        )
        support_exec_user, support_exec_emp = self._make_person(
            "mrc_support_exec", "SUPPORT_EXECUTIVE", "SUPPORT", "+919000000011"
        )
        self._link_manager(
            support_mgr_user, support_mgr_emp, support_exec_user, support_exec_emp
        )
        self._register_employee_device(
            support_mgr_user, support_mgr_emp, "device-support-mgr"
        )
        self._register_employee_device(
            support_exec_user, support_exec_emp, "device-support-exec"
        )
        self._register_employee_device(self.sales_user, self.sales_emp, "device-sales")
        self._register_employee_device(
            self.admin_user, self.admin_emp, "device-admin-1"
        )

        admin_resp = self.client.get("/api/mobile-calls/team-targets")
        self.assertEqual(admin_resp.status_code, 200, admin_resp.text)
        admin_body = admin_resp.json()
        self.assertEqual(admin_body["handoff_mode"], "CALLBACK_HANDOFF")
        self.assertFalse(admin_body["live_audio_transfer"])
        self.assertIn("audio", admin_body["message"].lower())
        admin_ids = {t["employee_id"] for t in admin_body["targets"]}
        self.assertEqual(
            admin_ids,
            {support_mgr_emp.id, support_exec_emp.id, self.sales_emp.id},
        )
        target = next(
            t for t in admin_body["targets"] if t["employee_id"] == support_exec_emp.id
        )
        self.assertEqual(target["device"]["device_id"], "device-support-exec")
        self.assertTrue(target["device"]["online"])

        self._as(support_mgr_user)
        mgr_resp = self.client.get("/api/mobile-calls/team-targets")
        self.assertEqual(mgr_resp.status_code, 200, mgr_resp.text)
        self.assertEqual(
            {t["employee_id"] for t in mgr_resp.json()["targets"]},
            {support_exec_emp.id},
        )

        self._as(support_exec_user)
        exec_resp = self.client.get("/api/mobile-calls/team-targets")
        self.assertEqual(exec_resp.status_code, 200, exec_resp.text)
        self.assertEqual(
            {t["employee_id"] for t in exec_resp.json()["targets"]},
            {support_mgr_emp.id},
        )

    def test_team_targets_exclude_offline_inactive_and_unavailable(self):
        support_mgr_user, support_mgr_emp = self._make_person(
            "mrc_mgr_x", "SUPPORT_MANAGER", "SUPPORT", "+919000000020"
        )
        offline_user, offline_emp = self._make_person(
            "mrc_offline", "SUPPORT_EXECUTIVE", "SUPPORT", "+919000000021"
        )
        inactive_user, inactive_emp = self._make_person(
            "mrc_inactive", "SUPPORT_EXECUTIVE", "SUPPORT", "+919000000022"
        )
        disabled_user, disabled_emp = self._make_person(
            "mrc_disabled", "SUPPORT_EXECUTIVE", "SUPPORT", "+919000000023"
        )
        self._register_employee_device(
            support_mgr_user, support_mgr_emp, "device-mgr-x"
        )
        self._register_employee_device(
            offline_user, offline_emp, "device-offline-x"
        )
        self._register_employee_device(
            inactive_user, inactive_emp, "device-inactive-x"
        )
        self._register_employee_device(
            disabled_user, disabled_emp, "device-disabled-x"
        )
        offline_device = self._device("device-offline-x")
        offline_device.last_seen_at = get_ist_now() - timedelta(minutes=30)
        self.db.query(Employee).filter(Employee.id == inactive_emp.id).update(
            {Employee.status: "INACTIVE"}
        )
        self.db.query(User).filter(User.id == disabled_user.id).update(
            {User.is_active: False}
        )
        self.db.commit()
        self._as(self.admin_user)
        response = self.client.get("/api/mobile-calls/team-targets")
        self.assertEqual(response.status_code, 200, response.text)
        ids = {t["employee_id"] for t in response.json()["targets"]}
        self.assertEqual(ids, {support_mgr_emp.id})

    def test_forward_creates_callback_handoff_with_provenance_and_idempotency(self):
        target_user, target_emp = self._make_person(
            "mrc_forward_target", "SUPPORT_EXECUTIVE", "SUPPORT", "+919000000030"
        )
        self._register_employee_device(
            target_user, target_emp, "device-forward-target"
        )
        self._start_dialing_request("req-forward-src", notes="Discuss renewal")

        sent_before = len(self.fake_fcm.sent)
        response = self.client.post(
            "/api/mobile-calls/requests/req-forward-src/forward",
            json={
                "target_employee_id": target_emp.id,
                "new_request_id": "req-forward-new",
                "notes": "Call back after 5 PM",
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        self.assertEqual(body["handoff_mode"], "CALLBACK_HANDOFF")
        self.assertFalse(body["live_audio_transfer"])
        self.assertTrue(body["handoff_queued"])
        self.assertEqual(body["target_employee_id"], target_emp.id)
        self.assertEqual(body["target_employee_name"], target_emp.name)
        self.assertIn("audio is not transferred", body["message"].lower())
        new_req = body["request"]
        self.assertEqual(new_req["request_id"], "req-forward-new")
        self.assertEqual(new_req["employee_id"], target_emp.id)
        self.assertEqual(new_req["user_id"], target_user.id)
        self.assertEqual(new_req["employee_name"], target_emp.name)
        self.assertEqual(new_req["device_id"], "device-forward-target")
        self.assertEqual(new_req["lead_id"], self.lead.id)
        self.assertEqual(new_req["customer_phone"], "9876543210")
        self.assertEqual(new_req["customer_name"], "Alice Customer")
        self.assertEqual(new_req["status"], "SENDING")
        self.assertIn(
            "[CALLBACK_HANDOFF source=req-forward-src from=mrc_admin]",
            new_req["notes"],
        )
        self.assertIn("Discuss renewal", new_req["notes"])
        self.assertIn("Call back after 5 PM", new_req["notes"])
        self.assertEqual(body["source_request"]["request_id"], "req-forward-src")
        self.assertEqual(body["source_request"]["status"], "DIALLING")

        self.assertEqual(len(self.fake_fcm.sent), sent_before + 1)
        forwarded_msg = self.fake_fcm.sent[-1]
        self.assertEqual(forwarded_msg["token"], "fcm-token-device-forward-target")
        self.assertEqual(forwarded_msg["data"]["type"], "MOBILE_CALL_REQUEST")
        self.assertEqual(forwarded_msg["data"]["request_id"], "req-forward-new")
        self.assertEqual(forwarded_msg["data"]["customer_phone"], "9876543210")
        self.assertIn("MOBILE_CALL_FORWARDED", self._audit_actions("req-forward-src"))
        self.assertIn("MOBILE_CALL_REQUESTED", self._audit_actions("req-forward-new"))

        repeat = self.client.post(
            "/api/mobile-calls/requests/req-forward-src/forward",
            json={
                "target_employee_id": target_emp.id,
                "new_request_id": "req-forward-new",
            },
        )
        self.assertEqual(repeat.status_code, 200, repeat.text)
        self.assertEqual(repeat.json()["request"]["request_id"], "req-forward-new")
        self.assertEqual(len(self.fake_fcm.sent), sent_before + 1)
        self.assertEqual(
            self.db.query(MobileCallRequest)
            .filter(MobileCallRequest.request_id == "req-forward-new")
            .count(),
            1,
        )
        self._as(target_user)
        own = self.client.get("/api/mobile-calls/requests/req-forward-new")
        self.assertEqual(own.status_code, 200, own.text)
        self._as(self.admin_user)
        foreign = self.client.get("/api/mobile-calls/requests/req-forward-new")
        self.assertEqual(foreign.status_code, 403, foreign.text)

    def test_forward_enforces_scope_target_eligibility_and_self(self):
        support_mgr_user, support_mgr_emp = self._make_person(
            "mrc_fwd_mgr", "SUPPORT_MANAGER", "SUPPORT", "+919000000040"
        )
        offline_user, offline_emp = self._make_person(
            "mrc_fwd_offline", "SUPPORT_EXECUTIVE", "SUPPORT", "+919000000041"
        )
        self._link_manager(
            support_mgr_user, support_mgr_emp, offline_user, offline_emp
        )
        self._register_employee_device(
            support_mgr_user, support_mgr_emp, "device-fwd-mgr"
        )
        self._register_employee_device(
            offline_user, offline_emp, "device-fwd-offline"
        )
        offline_device = self._device("device-fwd-offline")
        offline_device.last_seen_at = get_ist_now() - timedelta(minutes=30)
        self.db.commit()

        self._as(support_mgr_user)
        created = self.client.post(
            "/api/mobile-calls/requests",
            json={
                "customer_phone": "9876500001",
                "customer_name": "Handoff Customer",
                "notes": "Escalation callback",
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        source_id = created.json()["request_id"]

        out_of_scope = self.client.post(
            f"/api/mobile-calls/requests/{source_id}/forward",
            json={"target_employee_id": self.sales_emp.id},
        )
        self.assertEqual(out_of_scope.status_code, 403, out_of_scope.text)

        to_self = self.client.post(
            f"/api/mobile-calls/requests/{source_id}/forward",
            json={"target_employee_id": support_mgr_emp.id},
        )
        self.assertEqual(to_self.status_code, 409, to_self.text)

        offline = self.client.post(
            f"/api/mobile-calls/requests/{source_id}/forward",
            json={"target_employee_id": offline_emp.id},
        )
        self.assertEqual(offline.status_code, 409, offline.text)
        self.assertIn("DEVICE_OFFLINE", offline.json()["detail"])

        missing = self.client.post(
            f"/api/mobile-calls/requests/{source_id}/forward",
            json={"target_employee_id": 999999},
        )
        self.assertEqual(missing.status_code, 404, missing.text)

        self._as(self.sales_user)
        stolen = self.client.post(
            f"/api/mobile-calls/requests/{source_id}/forward",
            json={"target_employee_id": self.admin_emp.id},
        )
        self.assertEqual(stolen.status_code, 403, stolen.text)

    def test_forward_to_polling_target_queues_and_reports_dispatch_failure(self):
        polling_user, polling_emp = self._make_person(
            "mrc_fwd_poll", "SUPPORT_EXECUTIVE", "SUPPORT", "+919000000050"
        )
        self._register_employee_device(
            polling_user, polling_emp, "device-fwd-poll", polling=True
        )
        self._start_dialing_request("req-fwd-poll-src")
        sent_before = len(self.fake_fcm.sent)
        queued = self.client.post(
            "/api/mobile-calls/requests/req-fwd-poll-src/forward",
            json={
                "target_employee_id": polling_emp.id,
                "new_request_id": "req-fwd-poll-new",
            },
        )
        self.assertEqual(queued.status_code, 201, queued.text)
        body = queued.json()
        self.assertTrue(body["handoff_queued"])
        self.assertFalse(body["live_audio_transfer"])
        self.assertEqual(body["request"]["status"], "SENDING")
        self.assertEqual(body["request"]["device_id"], "device-fwd-poll")
        self.assertTrue(body["request"]["device_can_end_call"])
        self.assertIn("queued", body["message"].lower())
        self.assertEqual(len(self.fake_fcm.sent), sent_before)
        self._as(polling_user)
        hb = self.client.post(
            "/api/mobile-calls/devices/heartbeat",
            json={"device_id": "device-fwd-poll"},
        )
        self.assertEqual(hb.status_code, 200, hb.text)
        self.assertEqual(
            [r["request_id"] for r in hb.json()["pending_requests"]],
            ["req-fwd-poll-new"],
        )
        self._as(self.admin_user)

        failing_user, failing_emp = self._make_person(
            "mrc_fwd_fail", "SUPPORT_EXECUTIVE", "SUPPORT", "+919000000051"
        )
        self._register_employee_device(
            failing_user, failing_emp, "device-fwd-fail"
        )
        self.fake_fcm.raise_exc = RuntimeError("FCM network down")
        failed = self.client.post(
            "/api/mobile-calls/requests/req-fwd-poll-src/forward",
            json={
                "target_employee_id": failing_emp.id,
                "new_request_id": "req-fwd-fail-new",
            },
        )
        self.fake_fcm.raise_exc = None
        self.assertEqual(failed.status_code, 201, failed.text)
        failed_body = failed.json()
        self.assertFalse(failed_body["handoff_queued"])
        self.assertEqual(failed_body["request"]["status"], "CALL_FAILED")
        self.assertEqual(failed_body["request"]["failure_code"], "FCM_SEND_FAILED")
        self.assertIn("not queued", failed_body["message"].lower())
        self.assertIn("not transferred", failed_body["message"].lower())
        self.assertIn("MOBILE_CALL_FORWARDED", self._audit_actions("req-fwd-poll-src"))

    # ------------------------------------------------------------------
    # Notes + follow-up
    # ------------------------------------------------------------------
    def test_notes_and_followup_update_request_and_call_log(self):
        request_id = self._start_dialing_request("req-followup")
        result = self._result(request_id)
        self.assertEqual(result.status_code, 200, result.text)
        call_log_id = result.json()["request"]["call_log_id"]

        interaction = self.client.post(
            f"/api/mobile-calls/requests/{request_id}/interaction",
            json={
                "notes": "Discussed pricing and demo",
                "schedule_followup": True,
                "followup_date": (date.today() + timedelta(days=3)).isoformat(),
                "followup_time": "11:30 AM",
                "followup_type": "CALL",
                "priority": "HIGH",
                "followup_notes": "Send proposal then call",
            },
        )
        self.assertEqual(interaction.status_code, 200, interaction.text)
        data = interaction.json()
        self.assertEqual(data["notes"], "Discussed pricing and demo")
        self.assertTrue(data["followup_scheduled"])
        self.assertIsNotNone(data["followup_id"])

        self.db.expire_all()
        call_log = self.db.query(CallLog).filter(CallLog.id == call_log_id).first()
        self.assertEqual(call_log.notes, "Discussed pricing and demo")
        followup = (
            self.db.query(Followup)
            .filter(Followup.id == data["followup_id"])
            .first()
        )
        self.assertIsNotNone(followup)
        self.assertEqual(followup.lead_id, self.lead.id)
        self.assertEqual(followup.call_id, call_log_id)
        self.assertEqual(followup.assigned_to, self.admin_emp.id)
        self.assertEqual(followup.priority, "HIGH")
        self.assertEqual(followup.notes, "Send proposal then call")

        # Repeating schedule_followup does not create a duplicate follow-up.
        repeat = self.client.post(
            f"/api/mobile-calls/requests/{request_id}/interaction",
            json={
                "notes": "Updated notes",
                "schedule_followup": True,
                "followup_date": (date.today() + timedelta(days=4)).isoformat(),
            },
        )
        self.assertEqual(repeat.status_code, 200, repeat.text)
        self.assertEqual(repeat.json()["followup_id"], data["followup_id"])
        self.assertEqual(self.db.query(Followup).count(), 1)
        self.assertEqual(self._request_row(request_id).notes, "Updated notes")

    # ------------------------------------------------------------------
    # Live device-originated calls (incoming / native dialer / mobile app)
    # ------------------------------------------------------------------
    def _device_event(self, device_id="device-admin-1", **overrides):
        body = {
            "device_id": device_id,
            "session_id": "dev-session-1",
            "event_id": "evt-1",
            "origin": "DEVICE_INCOMING",
            "direction": "INCOMING",
            "status": "RINGING",
            "phone": "9876543210",
            "started_at": get_ist_now().isoformat(),
        }
        body.update(overrides)
        return self.client.post("/api/mobile-calls/device-calls/events", json=body)

    def _device_call_row(self, session_id="dev-session-1"):
        self.db.expire_all()
        return (
            self.db.query(MobileDeviceCall)
            .filter(MobileDeviceCall.session_id == session_id)
            .first()
        )

    def _device_ws_messages(self, session_id=None):
        messages = []
        for uid, msg in self.published:
            if not isinstance(msg, dict) or msg.get("type") != "mobile_device_call":
                continue
            if session_id and (msg.get("call") or {}).get("session_id") != session_id:
                continue
            messages.append((uid, msg))
        return messages

    def _answer_device_call(self, session_id="dev-session-1"):
        return self.client.post(
            f"/api/mobile-calls/device-calls/{session_id}/answer"
        )

    def _device_heartbeat(self, device_id="device-admin-1", **overrides):
        body = {"device_id": device_id}
        body.update(overrides)
        return self.client.post("/api/mobile-calls/devices/heartbeat", json=body)

    def test_device_call_lifecycle_reports_live_and_never_writes_call_log(self):
        self._register_device()
        before_call_logs = self.db.query(CallLog).count()
        before_audit = self.db.query(AuditLog).count()

        ringing = self._device_event(
            session_id="dev-live-1",
            event_id="e-ring",
            phone="9876543210",
            started_at=get_ist_now().isoformat(),
        )
        self.assertEqual(ringing.status_code, 200, ringing.text)
        data = ringing.json()
        self.assertTrue(data["accepted"])
        self.assertEqual(data["event_id"], "e-ring")
        call = data["call"]
        self.assertTrue(call["is_device_call"])
        self.assertEqual(call["session_id"], "dev-live-1")
        self.assertEqual(call["status"], "RINGING")
        self.assertFalse(call["is_terminal"])
        self.assertEqual(call["origin"], "DEVICE_INCOMING")
        self.assertEqual(call["origin_label"], "Incoming mobile call")
        self.assertEqual(call["lead_id"], self.lead.id)
        self.assertEqual(call["customer_phone"], "9876543210")
        self.assertEqual(call["sim_match_status"], "UNKNOWN")
        self.assertFalse(call["can_cancel"])
        self.assertFalse(call["can_end_call"])
        self.assertFalse(call["end_requested"])
        self.assertEqual(call["duration_seconds"], 0)

        active = self.client.get("/api/mobile-calls/device-calls/active")
        self.assertEqual(active.status_code, 200, active.text)
        self.assertEqual(
            [c["session_id"] for c in active.json()["calls"]], ["dev-live-1"]
        )

        # Incoming answer transition: RINGING -> IN_CALL (rank increases).
        in_call = self._device_event(
            session_id="dev-live-1",
            event_id="e-in-call",
            status="IN_CALL",
            offhook_at=get_ist_now().isoformat(),
        )
        self.assertEqual(in_call.status_code, 200, in_call.text)
        self.assertTrue(in_call.json()["accepted"])
        call = in_call.json()["call"]
        self.assertEqual(call["status"], "IN_CALL")
        self.assertEqual(call["status_label"], "In call")
        self.assertIsNotNone(call["answered_at"])
        # A stale regressive event is acknowledged but ignored.
        stale = self._device_event(
            session_id="dev-live-1", event_id="e-stale", status="RINGING"
        )
        self.assertEqual(stale.status_code, 200, stale.text)
        self.assertFalse(stale.json()["accepted"])
        self.assertEqual(stale.json()["reason"], "STALE_EVENT")
        self.assertEqual(stale.json()["call"]["status"], "IN_CALL")

        # COMPLETED without exact Android CallLog evidence is rejected.
        invalid_complete = self._device_event(
            session_id="dev-live-1",
            event_id="e-bad-complete",
            status="CALL_ENDED",
            outcome="COMPLETED",
            duration_seconds=0,
            duration_accuracy="estimated",
            evidence="OFFHOOK",
        )
        self.assertEqual(invalid_complete.status_code, 422, invalid_complete.text)
        self.assertEqual(self._device_call_row("dev-live-1").status, "IN_CALL")

        ended = self._device_event(
            session_id="dev-live-1",
            event_id="e-ended",
            status="CALL_ENDED",
            outcome="COMPLETED",
            duration_seconds=42,
            duration_accuracy="exact",
            evidence="ANDROID_CALL_LOG",
            native_call_reference="MOBILE_android_dev-live-1",
            sim_account_id="office-account-2",
            sim_subscription_id=2,
            sim_label="Office SIM",
            sim_slot=1,
            ended_at=get_ist_now().isoformat(),
        )
        self.assertEqual(ended.status_code, 200, ended.text)
        self.assertTrue(ended.json()["accepted"])
        call = ended.json()["call"]
        self.assertTrue(call["is_terminal"])
        self.assertEqual(call["status"], "CALL_ENDED")
        self.assertEqual(call["outcome"], "COMPLETED")
        self.assertEqual(call["outcome_label"], "Completed")
        self.assertEqual(call["duration_seconds"], 42)
        self.assertTrue(call["duration_confirmed"])
        self.assertEqual(call["sim_match_status"], "VERIFIED")
        self.assertEqual(call["sim_label"], "Office SIM")
        self.assertIsNotNone(call["ended_at"])

        # Repeated terminal event is idempotently ignored.
        duplicate = self._device_event(
            session_id="dev-live-1",
            event_id="e-ended-2",
            status="CALL_ENDED",
            outcome="MISSED",
        )
        self.assertEqual(duplicate.status_code, 200, duplicate.text)
        self.assertFalse(duplicate.json()["accepted"])
        self.assertEqual(duplicate.json()["reason"], "ALREADY_TERMINAL")

        active = self.client.get("/api/mobile-calls/device-calls/active")
        self.assertEqual(active.json()["calls"], [])

        # No CRM call-log history row was created by the live endpoint.
        self.assertEqual(self.db.query(CallLog).count(), before_call_logs)

        # WS messages are JSON-safe and scoped to the owning user.
        ws_messages = self._device_ws_messages("dev-live-1")
        self.assertGreaterEqual(len(ws_messages), 3)
        for uid, msg in ws_messages:
            self.assertEqual(uid, self.admin_user.id)
            json.dumps(msg)
            self.assertIsInstance(msg["call"]["created_at"], str)
        # Terminal transition audited exactly once.
        self.db.expire_all()
        ended_audits = (
            self.db.query(AuditLog)
            .filter(
                AuditLog.action == "MOBILE_DEVICE_CALL_ENDED",
                AuditLog.entity_id == "dev-live-1",
            )
            .all()
        )
        self.assertEqual(len(ended_audits), 1)
        self.assertGreater(self.db.query(AuditLog).count(), before_audit)

        # Heartbeat-owned device.call_state is untouched; last_seen is touched.
        device = self._device()
        self.db.refresh(device)
        self.assertEqual(device.call_state, "IDLE")
        self.assertIsNotNone(device.last_seen_at)

    def test_device_call_auth_guards_session_reuse_and_collision(self):
        self._register_device()
        # Session id collision with an existing remote call request id.
        created = self._create_request(request_id="req-collision")
        self.assertEqual(created.status_code, 201, created.text)
        collided = self._device_event(session_id="req-collision")
        self.assertEqual(collided.status_code, 409, collided.text)

        # Another employee cannot use this device id.
        self._as(self.sales_user)
        foreign_device = self._device_event()
        self.assertEqual(foreign_device.status_code, 403, foreign_device.text)
        self._as(self.admin_user)

        # Consent missing blocks live reporting.
        device = self._device()
        device.consent_granted = False
        self.db.commit()
        no_consent = self._device_event(session_id="dev-no-consent")
        self.assertEqual(no_consent.status_code, 403, no_consent.text)
        device.consent_granted = True
        self.db.commit()

        # First device starts a live session, then is replaced by a new device.
        first = self._device_event(session_id="dev-reuse-1")
        self.assertEqual(first.status_code, 200, first.text)
        replacement = self._register_device(device_id="device-admin-2")
        self.assertEqual(replacement.status_code, 201, replacement.text)
        reused = self._device_event(
            device_id="device-admin-2", session_id="dev-reuse-1"
        )
        self.assertEqual(reused.status_code, 403, reused.text)

        # Revoked device is rejected.
        revoked = self.client.post(
            "/api/mobile-calls/devices/revoke",
            json={"device_id": "device-admin-2", "reason": "TEST"},
        )
        self.assertEqual(revoked.status_code, 200, revoked.text)
        rejected = self._device_event(
            device_id="device-admin-2", session_id="dev-after-revoke"
        )
        self.assertEqual(rejected.status_code, 403, rejected.text)

    def test_device_call_supersede_recovery_and_stale_expiry(self):
        self._register_device()
        first = self._device_event(
            session_id="dev-old", event_id="old-ring", status="RINGING"
        )
        self.assertEqual(first.status_code, 200, first.text)
        second = self._device_event(
            session_id="dev-new",
            event_id="new-ring",
            origin="DEVICE_OUTGOING",
            direction="OUTGOING",
            status="OFFHOOK",
            phone="9876543211",
        )
        self.assertEqual(second.status_code, 200, second.text)

        old_row = self._device_call_row("dev-old")
        self.assertEqual(old_row.status, "CALL_FAILED")
        self.assertEqual(old_row.outcome, "FAILED")
        self.assertEqual(old_row.failure_code, "SUPERSEDED")
        self.assertIsNotNone(old_row.ended_at)

        # Delayed old terminal event must not supersede or modify the new call.
        delayed = self._device_event(
            session_id="dev-old",
            event_id="old-end",
            status="CALL_ENDED",
            outcome="MISSED",
        )
        self.assertEqual(delayed.status_code, 200, delayed.text)
        self.assertFalse(delayed.json()["accepted"])
        self.assertEqual(delayed.json()["reason"], "ALREADY_TERMINAL")
        self.assertEqual(self._device_call_row("dev-new").status, "OFFHOOK")

        # Delayed terminal for an unknown session is stored terminal but must
        # never supersede the active newer session on the device.
        unknown_terminal = self._device_event(
            session_id="dev-unknown-old",
            event_id="unknown-end",
            origin="DEVICE_OUTGOING",
            direction="OUTGOING",
            status="CALL_ENDED",
            outcome="NO_ANSWER",
        )
        self.assertEqual(unknown_terminal.status_code, 200, unknown_terminal.text)
        self.assertTrue(unknown_terminal.json()["accepted"])
        self.assertEqual(self._device_call_row("dev-new").status, "OFFHOOK")

        active = self.client.get("/api/mobile-calls/device-calls/active")
        self.assertEqual(
            [c["session_id"] for c in active.json()["calls"]], ["dev-new"]
        )

        # Stale live session expires to CALL_FAILED/SESSION_EXPIRED.
        new_row = self._device_call_row("dev-new")
        new_row.last_event_at = get_ist_now() - timedelta(hours=5)
        self.db.commit()
        expired = self.client.get("/api/mobile-calls/device-calls/active")
        self.assertEqual(expired.status_code, 200, expired.text)
        self.assertEqual(expired.json()["calls"], [])
        new_row = self._device_call_row("dev-new")
        self.assertEqual(new_row.status, "CALL_FAILED")
        self.assertEqual(new_row.outcome, "FAILED")
        self.assertEqual(new_row.failure_code, "SESSION_EXPIRED")
        self.assertEqual(new_row.duration_seconds, 0)
        # Explicit service call is idempotent once already terminal.
        self.assertEqual(expire_stale_device_calls(self.db), [])

    def test_device_call_heartbeat_idle_closes_lost_terminal_session(self):
        self._register_device()
        before_call_logs = self.db.query(CallLog).count()
        live = self._device_event(
            session_id="dev-idle-lost",
            event_id="idle-offhook",
            origin="DEVICE_OUTGOING",
            direction="OUTGOING",
            status="OFFHOOK",
            phone="9876543212",
        )
        self.assertEqual(live.status_code, 200, live.text)
        row = self._device_call_row("dev-idle-lost")
        row.last_event_at = get_ist_now() - timedelta(minutes=5)
        self.db.commit()

        # One IDLE heartbeat (even directly after registration) never closes.
        first = self._device_heartbeat(call_state="IDLE")
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(self._device_call_row("dev-idle-lost").status, "OFFHOOK")

        # An OFFHOOK heartbeat keeps the live session open.
        busy = self._device_heartbeat(call_state="OFFHOOK")
        self.assertEqual(busy.status_code, 200, busy.text)
        self.assertEqual(self._device_call_row("dev-idle-lost").status, "OFFHOOK")

        # First IDLE heartbeat after OFFHOOK only starts idle confirmation.
        idle_one = self._device_heartbeat(call_state="IDLE")
        self.assertEqual(idle_one.status_code, 200, idle_one.text)
        self.assertEqual(self._device_call_row("dev-idle-lost").status, "OFFHOOK")
        device = self._device()
        self.db.refresh(device)
        self.assertEqual(device.call_state, "IDLE")

        # Next IDLE heartbeat after the confirmation window closes the session.
        device.call_state_updated_at = get_ist_now() - timedelta(seconds=30)
        self.db.commit()
        idle_two = self._device_heartbeat(call_state="IDLE")
        self.assertEqual(idle_two.status_code, 200, idle_two.text)

        row = self._device_call_row("dev-idle-lost")
        self.assertEqual(row.status, "CALL_FAILED")
        self.assertEqual(row.outcome, "FAILED")
        self.assertEqual(row.failure_code, "DEVICE_IDLE")
        self.assertEqual(row.duration_seconds, 0)
        self.assertIsNotNone(row.ended_at)
        active = self.client.get("/api/mobile-calls/device-calls/active")
        self.assertEqual(active.status_code, 200, active.text)
        self.assertEqual(active.json()["calls"], [])
        failed_ws = [
            msg
            for _, msg in self._device_ws_messages("dev-idle-lost")
            if msg.get("event") == "failed"
        ]
        self.assertEqual(len(failed_ws), 1)
        self.assertEqual(failed_ws[0]["call"]["failure_code"], "DEVICE_IDLE")
        self.db.expire_all()
        audits = (
            self.db.query(AuditLog)
            .filter(
                AuditLog.action == "MOBILE_DEVICE_CALL_FAILED",
                AuditLog.entity_id == "dev-idle-lost",
            )
            .all()
        )
        self.assertEqual(len(audits), 1)
        self.assertEqual(self.db.query(CallLog).count(), before_call_logs)

    def test_device_call_idle_reconciliation_waits_for_newer_event(self):
        self._register_device()
        live = self._device_event(
            session_id="dev-idle-late",
            event_id="late-offhook",
            origin="DEVICE_OUTGOING",
            direction="OUTGOING",
            status="OFFHOOK",
            phone="9876543215",
        )
        self.assertEqual(live.status_code, 200, live.text)
        device = self._device()
        device.call_state = "IDLE"
        device.call_state_updated_at = get_ist_now() - timedelta(seconds=30)
        self.db.commit()
        row = self._device_call_row("dev-idle-late")
        row.last_event_at = get_ist_now()
        self.db.commit()

        # A live session with activity newer than the confirmed idle timestamp
        # is kept open and restarts the idle confirmation window.
        hb = self._device_heartbeat(call_state="IDLE")
        self.assertEqual(hb.status_code, 200, hb.text)
        self.assertEqual(self._device_call_row("dev-idle-late").status, "OFFHOOK")
        device = self._device()
        self.db.refresh(device)
        self.assertGreater(
            device.call_state_updated_at,
            get_ist_now() - timedelta(seconds=5),
        )

        # After the idle window passes with no newer activity, the next
        # consecutive IDLE heartbeat closes the session.
        row = self._device_call_row("dev-idle-late")
        row.last_event_at = get_ist_now() - timedelta(minutes=2)
        device.call_state_updated_at = get_ist_now() - timedelta(seconds=30)
        self.db.commit()
        hb2 = self._device_heartbeat(call_state="IDLE")
        self.assertEqual(hb2.status_code, 200, hb2.text)
        row = self._device_call_row("dev-idle-late")
        self.assertEqual(row.status, "CALL_FAILED")
        self.assertEqual(row.failure_code, "DEVICE_IDLE")

    def test_device_call_expires_when_device_goes_offline_or_inactive(self):
        self._register_device()
        live = self._device_event(
            session_id="dev-offline",
            event_id="offline-offhook",
            origin="DEVICE_OUTGOING",
            direction="OUTGOING",
            status="OFFHOOK",
            phone="9876543213",
        )
        self.assertEqual(live.status_code, 200, live.text)
        stale_seen = get_ist_now() - timedelta(minutes=20)
        device = self._device()
        device.last_seen_at = stale_seen
        device.last_heartbeat_at = stale_seen
        self.db.commit()

        active = self.client.get("/api/mobile-calls/device-calls/active")
        self.assertEqual(active.status_code, 200, active.text)
        self.assertEqual(active.json()["calls"], [])
        row = self._device_call_row("dev-offline")
        self.assertEqual(row.status, "CALL_FAILED")
        self.assertEqual(row.outcome, "FAILED")
        self.assertEqual(row.failure_code, "SESSION_EXPIRED")
        self.assertIn("stopped checking in", row.failure_message)
        self.assertEqual(row.duration_seconds, 0)

        # A revoked/inactive device closes its live session immediately even
        # when it checked in recently.
        now = get_ist_now()
        device = self._device()
        device.last_seen_at = now
        device.last_heartbeat_at = now
        self.db.commit()
        second = self._device_event(
            session_id="dev-revoked",
            event_id="revoked-offhook",
            origin="DEVICE_OUTGOING",
            direction="OUTGOING",
            status="OFFHOOK",
            phone="9876543214",
        )
        self.assertEqual(second.status_code, 200, second.text)
        revoked = self.client.post(
            "/api/mobile-calls/devices/revoke",
            json={"device_id": "device-admin-1", "reason": "TEST"},
        )
        self.assertEqual(revoked.status_code, 200, revoked.text)
        active = self.client.get("/api/mobile-calls/device-calls/active")
        self.assertEqual(active.status_code, 200, active.text)
        self.assertEqual(active.json()["calls"], [])
        row = self._device_call_row("dev-revoked")
        self.assertEqual(row.status, "CALL_FAILED")
        self.assertEqual(row.failure_code, "SESSION_EXPIRED")
        self.assertIn("stopped checking in", row.failure_message)
        self.db.expire_all()
        audit = (
            self.db.query(AuditLog)
            .filter(
                AuditLog.action == "MOBILE_DEVICE_CALL_FAILED",
                AuditLog.entity_id == "dev-revoked",
            )
            .first()
        )
        self.assertIsNotNone(audit)
        self.assertIn("inactive or revoked", audit.details)

    def test_device_call_evidence_rules_and_outcome_semantics(self):
        self._register_device()
        self.assertEqual(
            self._device_event(session_id="dev-evidence").status_code, 200
        )
        # Unsupported values are rejected with 422.
        self.assertEqual(
            self._device_event(
                session_id="dev-evidence", status="CONNECTED"
            ).status_code,
            422,
        )
        self.assertEqual(
            self._device_event(
                session_id="dev-evidence", origin="WEB"
            ).status_code,
            422,
        )
        self.assertEqual(
            self._device_event(
                session_id="dev-evidence",
                status="CALL_ENDED",
                outcome="FAILED",
            ).status_code,
            422,
        )
        # Non-COMPLETED terminals force duration to zero and never confirm it.
        missed = self._device_event(
            session_id="dev-evidence",
            status="CALL_ENDED",
            outcome="MISSED",
            duration_seconds=35,
            duration_accuracy="exact",
            evidence="ANDROID_CALL_LOG",
        )
        self.assertEqual(missed.status_code, 200, missed.text)
        call = missed.json()["call"]
        self.assertEqual(call["outcome"], "MISSED")
        self.assertEqual(call["duration_seconds"], 0)
        self.assertFalse(call["duration_confirmed"])
        # SIM match is informational and never blocks the event.
        other_sim = self._device_event(
            session_id="dev-other-sim",
            event_id="sim-1",
            origin="DEVICE_OUTGOING",
            direction="OUTGOING",
            status="OFFHOOK",
            phone="9876543211",
            sim_account_id="personal-account-9",
            sim_subscription_id=9,
        )
        self.assertEqual(other_sim.status_code, 200, other_sim.text)
        self.assertEqual(other_sim.json()["call"]["sim_match_status"], "NOT_OFFICE_SIM")
        self.assertEqual(other_sim.json()["call"]["sim_account_id"], "personal-account-9")
        self.assertEqual(other_sim.json()["call"]["sim_subscription_id"], 9)

        failed = self._device_event(
            session_id="dev-other-sim",
            event_id="sim-2",
            origin="DEVICE_OUTGOING",
            direction="OUTGOING",
            status="CALL_FAILED",
        )
        self.assertEqual(failed.status_code, 200, failed.text)
        call = failed.json()["call"]
        self.assertEqual(call["outcome"], "FAILED")
        self.assertEqual(call["failure_code"], "CALL_FAILED_ON_DEVICE")
        self.assertEqual(call["duration_seconds"], 0)
        self.assertFalse(call["duration_confirmed"])

    def test_device_call_customer_resolution_is_conservative_and_user_scoped(self):
        self._as(self.sales_user)
        self.assertEqual(
            self._register_device(device_id="device-sales-1").status_code, 201
        )
        # Report the admin's lead phone from the sales user's device with a
        # spoofed lead_id. It must not be linked or expose the admin's lead.
        incoming = self._device_event(
            device_id="device-sales-1",
            session_id="dev-sales-1",
            phone="9876543210",
            lead_id=self.lead.id,
            customer_name="Spoofed Name",
        )
        self.assertEqual(incoming.status_code, 200, incoming.text)
        call = incoming.json()["call"]
        self.assertIsNone(call["lead_id"])
        self.assertIsNone(call["lead_name"])
        self.assertEqual(call["customer_phone"], "9876543210")
        self.assertEqual(call["customer_name"], "Spoofed Name")
        # WS went only to the owning sales user.
        for uid, _ in self._device_ws_messages("dev-sales-1"):
            self.assertEqual(uid, self.sales_user.id)

        # The sales user's own assigned lead resolves normally.
        own = self._device_event(
            device_id="device-sales-1",
            session_id="dev-sales-2",
            phone="9876543211",
            event_id="e-own",
        )
        self.assertEqual(own.status_code, 200, own.text)
        self.assertEqual(own.json()["call"]["lead_id"], self.sales_lead.id)
        self.assertEqual(own.json()["call"]["customer_name"], "Bob Buyer")
        # An admin cannot list the sales user's active device calls.
        self._as(self.admin_user)
        admin_active = self.client.get("/api/mobile-calls/device-calls/active")
        self.assertEqual(admin_active.status_code, 200, admin_active.text)
        self.assertEqual(admin_active.json()["calls"], [])

    def test_device_call_answer_dispatches_fcm_marks_requested_and_is_idempotent(self):
        self._register_device(
            capabilities={
                "can_answer_call": True,
                "web_answer_call": True,
            }
        )
        before_call_logs = self.db.query(CallLog).count()
        before_audit = self.db.query(AuditLog).count()
        ringing = self._device_event(session_id="dev-answer-fcm")
        self.assertEqual(ringing.status_code, 200, ringing.text)
        call = ringing.json()["call"]
        self.assertTrue(call["can_answer_call"])
        self.assertFalse(call["answer_requested"])
        self.assertIsNone(call["answer_requested_at"])

        answered = self._answer_device_call("dev-answer-fcm")
        self.assertEqual(answered.status_code, 200, answered.text)
        data = answered.json()
        self.assertTrue(data["answer_command_dispatched"])
        self.assertEqual(data["call"]["status"], "RINGING")
        self.assertTrue(data["call"]["answer_requested"])
        self.assertIsNotNone(data["call"]["answer_requested_at"])
        self.assertEqual(len(self.fake_fcm.sent), 1)
        sent = self.fake_fcm.sent[0]
        self.assertEqual(sent["token"], "fcm-token-device-admin-1")
        self.assertEqual(
            sent["data"],
            {
                "type": "MOBILE_DEVICE_CALL_ANSWER",
                "session_id": "dev-answer-fcm",
            },
        )
        self.assertEqual(sent["ttl_seconds"], 30)
        self.assertEqual(sent["priority"], "HIGH")

        # The endpoint never invents an answered/connected state and never
        # creates CRM call-log history.
        row = self._device_call_row("dev-answer-fcm")
        self.assertEqual(row.status, "RINGING")
        self.assertIsNotNone(row.answer_requested_at)
        self.assertEqual(self.db.query(CallLog).count(), before_call_logs)

        self.db.expire_all()
        answer_audits = (
            self.db.query(AuditLog)
            .filter(
                AuditLog.action == "MOBILE_DEVICE_CALL_ANSWER_REQUESTED",
                AuditLog.entity_id == "dev-answer-fcm",
            )
            .all()
        )
        self.assertEqual(len(answer_audits), 1)
        self.assertGreater(self.db.query(AuditLog).count(), before_audit)
        answer_ws = [
            (uid, msg)
            for uid, msg in self._device_ws_messages("dev-answer-fcm")
            if msg.get("event") == "answer_requested"
        ]
        self.assertEqual(len(answer_ws), 1)
        self.assertEqual(answer_ws[0][0], self.admin_user.id)
        json.dumps(answer_ws[0][1])
        self.assertIsInstance(answer_ws[0][1]["call"]["answer_requested_at"], str)

        # Repeating the request is idempotent: no duplicate push/audit/WS.
        repeated = self._answer_device_call("dev-answer-fcm")
        self.assertEqual(repeated.status_code, 200, repeated.text)
        self.assertTrue(repeated.json()["answer_command_dispatched"])
        self.assertEqual(len(self.fake_fcm.sent), 1)
        self.db.expire_all()
        self.assertEqual(
            self.db.query(AuditLog)
            .filter(
                AuditLog.action == "MOBILE_DEVICE_CALL_ANSWER_REQUESTED",
                AuditLog.entity_id == "dev-answer-fcm",
            )
            .count(),
            1,
        )
        self.assertEqual(
            len(
                [
                    msg
                    for _, msg in self._device_ws_messages("dev-answer-fcm")
                    if msg.get("event") == "answer_requested"
                ]
            ),
            1,
        )

        # Android telephony OFFHOOK/IN_CALL evidence is what advances state.
        offhook = self._device_event(
            session_id="dev-answer-fcm",
            event_id="e-answer-offhook",
            status="OFFHOOK",
            offhook_at=get_ist_now().isoformat(),
        )
        self.assertEqual(offhook.status_code, 200, offhook.text)
        self.assertEqual(offhook.json()["call"]["status"], "OFFHOOK")
        self.assertFalse(offhook.json()["call"]["can_answer_call"])
        self.assertTrue(offhook.json()["call"]["answer_requested"])
        not_ringing = self._answer_device_call("dev-answer-fcm")
        self.assertEqual(not_ringing.status_code, 409, not_ringing.text)

    def test_device_call_answer_polling_fallback_and_heartbeat_actions(self):
        self._register_polling_device(
            "device-answer-poll",
            capabilities={
                "can_answer_call": True,
                "web_answer_call": True,
                "tap_to_call_fallback": True,
                "background_polling": True,
            },
        )
        ringing = self._device_event(
            device_id="device-answer-poll", session_id="dev-answer-poll"
        )
        self.assertEqual(ringing.status_code, 200, ringing.text)
        self.assertTrue(ringing.json()["call"]["can_answer_call"])
        before_hb = self._device_heartbeat("device-answer-poll")
        self.assertEqual(before_hb.status_code, 200, before_hb.text)
        self.assertEqual(before_hb.json()["device_call_actions"], [])

        answered = self._answer_device_call("dev-answer-poll")
        self.assertEqual(answered.status_code, 200, answered.text)
        self.assertTrue(answered.json()["answer_command_dispatched"])
        self.assertTrue(answered.json()["call"]["answer_requested"])
        self.assertEqual(len(self.fake_fcm.sent), 0)
        row = self._device_call_row("dev-answer-poll")
        self.assertEqual(row.status, "RINGING")
        self.assertIsNotNone(row.answer_requested_at)

        hb = self._device_heartbeat("device-answer-poll")
        self.assertEqual(hb.status_code, 200, hb.text)
        actions = hb.json()["device_call_actions"]
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]["session_id"], "dev-answer-poll")
        self.assertEqual(actions[0]["action"], "ANSWER")
        self.assertIsInstance(actions[0]["requested_at"], str)
        # Another device/employee does not receive this action.
        self._as(self.sales_user)
        self._register_employee_device(
            self.sales_user, self.sales_emp, "device-sales-heartbeat"
        )
        other_hb = self._device_heartbeat("device-sales-heartbeat")
        self.assertEqual(other_hb.json()["device_call_actions"], [])
        self._as(self.admin_user)

        # Offhook settles the action; it is no longer returned on heartbeat.
        offhook = self._device_event(
            device_id="device-answer-poll",
            session_id="dev-answer-poll",
            event_id="e-poll-offhook",
            status="OFFHOOK",
            offhook_at=get_ist_now().isoformat(),
        )
        self.assertEqual(offhook.status_code, 200, offhook.text)
        after_hb = self._device_heartbeat("device-answer-poll")
        self.assertEqual(after_hb.status_code, 200, after_hb.text)
        self.assertEqual(after_hb.json()["device_call_actions"], [])

    def test_device_call_answer_guards_capability_ownership_consent_and_state(self):
        # Default older build: no answer capability advertised.
        self._register_device()
        ringing = self._device_event(session_id="dev-answer-old")
        self.assertEqual(ringing.status_code, 200, ringing.text)
        self.assertFalse(ringing.json()["call"]["can_answer_call"])
        unsupported = self._answer_device_call("dev-answer-old")
        self.assertEqual(unsupported.status_code, 409, unsupported.text)
        self.assertEqual(len(self.fake_fcm.sent), 0)
        self.assertIsNone(self._device_call_row("dev-answer-old").answer_requested_at)

        # can_answer_call alone (old build without web_answer_call) is not
        # enough to receive web answer commands.
        hb_caps = self._device_heartbeat(capabilities={"can_answer_call": True})
        self.assertEqual(hb_caps.status_code, 200, hb_caps.text)
        active = self.client.get("/api/mobile-calls/device-calls/active")
        self.assertFalse(active.json()["calls"][0]["can_answer_call"])
        still_unsupported = self._answer_device_call("dev-answer-old")
        self.assertEqual(still_unsupported.status_code, 409, still_unsupported.text)

        self._device_heartbeat(
            capabilities={"can_answer_call": True, "web_answer_call": True}
        )
        active = self.client.get("/api/mobile-calls/device-calls/active")
        self.assertTrue(active.json()["calls"][0]["can_answer_call"])

        # A mobile outgoing call cannot be answered from the web.
        outgoing = self._device_event(
            session_id="dev-answer-out",
            event_id="e-out-ring",
            origin="DEVICE_OUTGOING",
            direction="OUTGOING",
            status="RINGING",
        )
        self.assertEqual(outgoing.status_code, 200, outgoing.text)
        self.assertFalse(outgoing.json()["call"]["can_answer_call"])
        outgoing_answer = self._answer_device_call("dev-answer-out")
        self.assertEqual(outgoing_answer.status_code, 409, outgoing_answer.text)

        # Another employee's live call cannot be answered (403), and unknown
        # sessions return 404.
        self.assertEqual(self._answer_device_call("missing-session").status_code, 404)
        self._register_employee_device(
            self.sales_user, self.sales_emp, "device-sales-answer"
        )
        self._as(self.sales_user)
        sales_ringing = self._device_event(
            device_id="device-sales-answer", session_id="dev-sales-answer"
        )
        self.assertEqual(sales_ringing.status_code, 200, sales_ringing.text)
        self._as(self.admin_user)
        foreign = self._answer_device_call("dev-sales-answer")
        self.assertEqual(foreign.status_code, 403, foreign.text)

        # Incoming call on the admin device for consent/active/state checks.
        self._device_heartbeat(
            capabilities={"can_answer_call": True, "web_answer_call": True}
        )
        incoming = self._device_event(
            session_id="dev-answer-guards",
            event_id="e-guard-ring",
            phone="9876543210",
        )
        self.assertEqual(incoming.status_code, 200, incoming.text)
        self.assertTrue(incoming.json()["call"]["can_answer_call"])

        device = self._device()
        self.db.refresh(device)
        device.consent_granted = False
        self.db.commit()
        no_consent = self._answer_device_call("dev-answer-guards")
        self.assertEqual(no_consent.status_code, 403, no_consent.text)
        device.consent_granted = True
        self.db.commit()

        device.is_active = False
        self.db.commit()
        inactive = self._answer_device_call("dev-answer-guards")
        self.assertEqual(inactive.status_code, 409, inactive.text)
        device.is_active = True
        self.db.commit()

        in_call = self._device_event(
            session_id="dev-answer-guards",
            event_id="e-guard-in-call",
            status="IN_CALL",
            offhook_at=get_ist_now().isoformat(),
        )
        self.assertEqual(in_call.status_code, 200, in_call.text)
        answered = self._answer_device_call("dev-answer-guards")
        self.assertEqual(answered.status_code, 409, answered.text)
        self.assertEqual(len(self.fake_fcm.sent), 0)

    def test_device_call_answer_delivery_failures_without_polling(self):
        self._register_device(
            capabilities={
                "can_answer_call": True,
                "web_answer_call": True,
            }
        )
        ringing = self._device_event(session_id="dev-answer-nopoll")
        self.assertEqual(ringing.status_code, 200, ringing.text)

        # FCM configured on server but device has no token/push => 409.
        device = self._device()
        self.db.refresh(device)
        saved_token = device.fcm_token_encrypted
        device.fcm_token_encrypted = None
        device.fcm_token_valid = False
        device.push_enabled = False
        self.db.commit()
        no_push = self._answer_device_call("dev-answer-nopoll")
        self.assertEqual(no_push.status_code, 409, no_push.text)
        device = self._device()
        device.fcm_token_encrypted = saved_token
        device.fcm_token_valid = True
        device.push_enabled = True
        self.db.commit()

        # Server FCM unconfigured => 503 (no polling fallback).
        self.fake_fcm.is_configured = False
        unconfigured = self._answer_device_call("dev-answer-nopoll")
        self.assertEqual(unconfigured.status_code, 503, unconfigured.text)
        self.fake_fcm.is_configured = True

        # FCM accepted=False and exceptions => 502, never marked requested.
        self.fake_fcm.result = FCMResult(
            accepted=False,
            error_code="INTERNAL",
            error_message="transient failure",
            retryable=True,
        )
        rejected = self._answer_device_call("dev-answer-nopoll")
        self.assertEqual(rejected.status_code, 502, rejected.text)
        self.fake_fcm.result = FCMResult(
            accepted=True, message_id="projects/test/messages/msg-1"
        )
        self.fake_fcm.raise_exc = RuntimeError("FCM network down")
        raised = self._answer_device_call("dev-answer-nopoll")
        self.assertEqual(raised.status_code, 502, raised.text)
        self.fake_fcm.raise_exc = None
        self.assertIsNone(self._device_call_row("dev-answer-nopoll").answer_requested_at)

        # Invalid token clears stored token and returns 502 without polling.
        self.fake_fcm.result = FCMResult(
            accepted=False,
            error_code="UNREGISTERED",
            error_message="Requested entity was not found.",
            invalid_token=True,
        )
        invalid = self._answer_device_call("dev-answer-nopoll")
        self.assertEqual(invalid.status_code, 502, invalid.text)
        device = self._device()
        self.db.refresh(device)
        self.assertIsNone(device.fcm_token_encrypted)
        self.assertFalse(device.fcm_token_valid)
        self.assertFalse(device.push_enabled)
        self.assertIsNone(self._device_call_row("dev-answer-nopoll").answer_requested_at)
        self.assertEqual(
            [r.status for r in self.db.query(MobileDeviceCall).all()], ["RINGING"]
        )
        token_cleared = self._answer_device_call("dev-answer-nopoll")
        self.assertEqual(token_cleared.status_code, 409, token_cleared.text)

    def test_device_call_answer_polling_fallback_on_fcm_failure_and_invalid_token(self):
        self._register_polling_device(
            "device-answer-pf",
            fcm_token="token-answer-pf",
            push_enabled=True,
            capabilities={
                "can_answer_call": True,
                "web_answer_call": True,
                "tap_to_call_fallback": True,
                "background_polling": True,
            },
        )
        ringing = self._device_event(
            device_id="device-answer-pf", session_id="dev-answer-pf1"
        )
        self.assertEqual(ringing.status_code, 200, ringing.text)
        self.fake_fcm.raise_exc = RuntimeError("FCM network down")
        failed = self._answer_device_call("dev-answer-pf1")
        self.assertEqual(failed.status_code, 200, failed.text)
        self.assertTrue(failed.json()["answer_command_dispatched"])
        self.assertEqual(len(self.fake_fcm.sent), 0)
        row = self._device_call_row("dev-answer-pf1")
        self.assertEqual(row.status, "RINGING")
        self.assertIsNotNone(row.answer_requested_at)
        hb = self._device_heartbeat("device-answer-pf")
        self.assertEqual(
            [a["session_id"] for a in hb.json()["device_call_actions"]],
            ["dev-answer-pf1"],
        )

        # Newer incoming session supersedes old, then FCM rejects the token;
        # polling queue still gets the answer action and token is cleared.
        self.fake_fcm.raise_exc = None
        newer = self._device_event(
            device_id="device-answer-pf",
            session_id="dev-answer-pf2",
            event_id="e-pf2-ring",
        )
        self.assertEqual(newer.status_code, 200, newer.text)
        self.fake_fcm.result = FCMResult(
            accepted=False,
            error_code="UNREGISTERED",
            error_message="not registered",
            invalid_token=True,
        )
        fallback = self._answer_device_call("dev-answer-pf2")
        self.assertEqual(fallback.status_code, 200, fallback.text)
        self.assertTrue(fallback.json()["answer_command_dispatched"])
        device = self._device(device_id="device-answer-pf")
        self.db.refresh(device)
        self.assertIsNone(device.fcm_token_encrypted)
        self.assertFalse(device.fcm_token_valid)
        self.assertFalse(device.push_enabled)
        self.db.expire_all()
        self.assertEqual(self._device_call_row("dev-answer-pf1").status, "CALL_FAILED")
        row2 = self._device_call_row("dev-answer-pf2")
        self.assertEqual(row2.status, "RINGING")
        self.assertIsNotNone(row2.answer_requested_at)
        hb2 = self._device_heartbeat("device-answer-pf")
        self.assertEqual(
            [a["session_id"] for a in hb2.json()["device_call_actions"]],
            ["dev-answer-pf2"],
        )
        self.db.expire_all()
        self.assertTrue(
            self.db.query(AuditLog)
            .filter(
                AuditLog.action == "MOBILE_DEVICE_TOKEN_INVALID",
                AuditLog.entity_id == "device-answer-pf",
            )
            .first()
        )

    # ------------------------------------------------------------------
    # WebSocket payload serialization
    # ------------------------------------------------------------------
    def test_published_websocket_events_are_json_serializable(self):
        self._register_device()
        created = self._create_request(request_id="req-ws-json")
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(self._received("req-ws-json").status_code, 200)
        self.assertEqual(self._status("req-ws-json", "DIALLING").status_code, 200)
        result = self._result("req-ws-json")
        self.assertEqual(result.status_code, 200, result.text)

        payloads = [
            msg
            for _, msg in self.published
            if isinstance(msg, dict)
            and msg.get("type") == "mobile_call_status"
            and (msg.get("request") or {}).get("request_id") == "req-ws-json"
        ]
        self.assertGreaterEqual(len(payloads), 4)
        for msg in payloads:
            # Starlette send_json uses plain json.dumps, so the published
            # message must already be JSON-safe (datetimes as ISO strings).
            json.dumps(msg)
            request = msg["request"]
            self.assertIsInstance(request["created_at"], str)
            self.assertIsInstance(request["expires_at"], str)
            self.assertIsInstance(request["updated_at"], str)


class MobileDeviceCallMigrationTests(unittest.TestCase):
    def test_additive_migration_upgrades_existing_device_call_table(self):
        import contextlib
        import io

        from sqlalchemy import create_engine, inspect, text
        from sqlalchemy.pool import StaticPool

        from migrations import apply_mobile_remote_call_migration as migration

        legacy_engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        try:
            with legacy_engine.begin() as conn:
                conn.execute(
                    text(
                        "CREATE TABLE mobile_device_calls ("
                        "id INTEGER NOT NULL PRIMARY KEY, "
                        "session_id VARCHAR(100) NOT NULL)"
                    )
                )
            with patch.object(migration, "engine", legacy_engine):
                with contextlib.redirect_stdout(io.StringIO()):
                    migration.run_migration()
                    # Running again must be a safe no-op.
                    migration.run_migration()
            inspector = inspect(legacy_engine)
            columns = {
                column["name"]
                for column in inspector.get_columns("mobile_device_calls")
            }
            self.assertIn("answer_requested_at", columns)
            indexes = {
                index["name"]
                for index in inspector.get_indexes("mobile_device_calls")
            }
            self.assertIn(
                "ix_mobile_device_calls_answer_requested_at", indexes
            )
        finally:
            legacy_engine.dispose()


class NotificationWebSocketManagerTests(unittest.IsolatedAsyncioTestCase):
    async def test_datetime_payload_is_encoded_and_socket_stays_connected(self):
        class StrictWebSocket:
            def __init__(self):
                self.accepted = False
                self.sent = []

            async def accept(self):
                self.accepted = True

            async def send_json(self, data):
                # Matches Starlette's plain json.dumps behaviour.
                self.sent.append(json.loads(json.dumps(data)))

        manager = NotificationWebSocketManager()
        socket = StrictWebSocket()
        await manager.connect(7, socket)
        now = get_ist_now()
        await manager._send_to_user(
            7,
            {
                "type": "mobile_call_status",
                "event": "dialling",
                "request": {"created_at": now, "expires_at": now},
            },
        )
        await manager._send_to_user(
            7,
            {
                "type": "mobile_call_status",
                "event": "connected",
                "request": {"connected_at": now},
            },
        )
        self.assertEqual(len(socket.sent), 2)
        self.assertEqual(socket.sent[0]["request"]["created_at"], now.isoformat())
        self.assertIn(socket, manager._connections[7])

        # A genuinely non-serializable payload is dropped before touching the
        # socket, so one bad message cannot detach a healthy connection.
        await manager._send_to_user(7, {"type": "bad", "value": object()})
        self.assertEqual(len(socket.sent), 2)
        self.assertIn(socket, manager._connections[7])


if __name__ == "__main__":
    unittest.main()
