"""Isolated tests for Option B: Voice Gateway + SIP/WebRTC calling.

Uses an in-memory SQLite database, FastAPI TestClient, captured WebSocket
publisher and a temporary upload directory. No SIP server, GSM gateway,
Firebase or external network service is contacted.
"""

import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import timedelta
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
from config import settings
from database import Base, get_db
from models.activity import LeadActivity
from models.audit_log import AuditLog
from models.call_log import CallLog
from models.employee import Employee
from models.lead import Lead
from models.user import User
from models.voice_gateway import (
    EmployeeVoiceAssignment,
    VoiceCallSession,
    VoiceGateway,
    VoiceGatewayChannel,
)
from routers import ivr as ivr_router
from routers import voice_gateway as voice_gateway_router
from services.auth import get_current_user
from services.notification_ws_manager import notification_ws_manager
from services.voice_gateway_service import (
    sweep_voice_state,
)
from utils.timezone import get_ist_now


class VoiceGatewayTestCase(unittest.TestCase):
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
            "vgw_admin", "ADMIN", "ADMINISTRATION", "+919000000001"
        )
        self.sales_user, self.sales_emp = self._make_person(
            "vgw_sales", "SALES_EXECUTIVE", "SALES", "+919000000002"
        )
        self.other_user, self.other_emp = self._make_person(
            "vgw_other", "SALES_EXECUTIVE", "SALES", "+919000000003"
        )

        self.lead = Lead(
            name="Alice Customer",
            phone="9876543210",
            status="NEW",
            source="Manual",
            assigned_to=self.sales_emp.id,
        )
        self.db.add(self.lead)
        self.db.commit()
        self.db.refresh(self.lead)

        self.current_user = self.admin_user
        self.published = []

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
        self.app.include_router(voice_gateway_router.router, prefix="/api")
        self.app.include_router(ivr_router.router, prefix="/api")
        self.app.dependency_overrides[get_db] = override_db
        self.app.dependency_overrides[get_current_user] = lambda: self.current_user
        self.client = TestClient(self.app)

    def tearDown(self):
        self._ws_patch.stop()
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

    def _as(self, user):
        self.current_user = user

    def _refresh_db(self):
        self.db.expire_all()

    def _create_gateway(self, name="Office GSM Gateway"):
        self._as(self.admin_user)
        resp = self.client.post(
            "/api/voice-gateway/admin/gateways",
            json={"name": name, "description": "GSM gateway test"},
        )
        self.assertEqual(resp.status_code, 201, resp.text)
        return resp.json()["gateway"]["gateway_id"]

    def _issue_code(self, gateway_id):
        self._as(self.admin_user)
        resp = self.client.post(
            f"/api/voice-gateway/admin/gateways/{gateway_id}/pairing-code"
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()["pairing_code"]

    def _pair(self, gateway_id, code=None):
        code = code or self._issue_code(gateway_id)
        resp = self.client.post(
            "/api/voice-gateway/pair",
            json={
                "pairing_code": code,
                "firmware_version": "1.2.3",
                "software_version": "2.0.0",
                "capabilities": {"gsm_audio": True},
            },
        )
        return resp

    def _paired_gateway(self):
        gateway_id = self._create_gateway()
        pair = self._pair(gateway_id)
        self.assertEqual(pair.status_code, 200, pair.text)
        data = pair.json()
        return gateway_id, data["gateway_token"], data["webhook_secret"]

    def _add_channel(
        self,
        gateway_id,
        *,
        label="Jio SIM 1",
        phone="+919999900001",
        slot=1,
        iccid="8999000000000000001",
        dial_target="gsm1",
    ):
        self._as(self.admin_user)
        resp = self.client.post(
            f"/api/voice-gateway/admin/gateways/{gateway_id}/channels",
            json={
                "label": label,
                "sim_slot": slot,
                "sim_phone_number": phone,
                "sim_iccid": iccid,
                "sim_carrier": "Jio",
                "sip_dial_target": dial_target,
            },
        )
        self.assertEqual(resp.status_code, 201, resp.text)
        return resp.json()["channel"]

    def _heartbeat(self, token, channel_report=None, *, gateway_id=None):
        channels = []
        if channel_report:
            channels = [channel_report]
        headers = {"Authorization": f"Bearer {token}"}
        return self.client.post(
            "/api/voice-gateway/heartbeat",
            json={
                "firmware_version": "1.2.3",
                "software_version": "2.0.0",
                "capabilities": {"gsm_audio": True},
                "channels": channels,
            },
            headers=headers,
        )

    @staticmethod
    def _ok_report(channel):
        return {
            "channel_id": channel["channel_id"],
            "registered": True,
            "sim_slot": channel["sim_slot"],
            "sim_phone_number": channel["sim_phone_number"],
            "sim_iccid": channel.get("sim_iccid"),
            "details": {"signal_strength": 20},
        }

    def _assign(
        self,
        employee_id,
        channel_id,
        *,
        sip_username=None,
        sip_password=None,
        sip_domain="pbx.example.test",
        sip_ws_url="wss://pbx.example.test/ws",
    ):
        self._as(self.admin_user)
        body = {
            "employee_id": employee_id,
            "channel_id": channel_id,
            "sip_domain": sip_domain,
            "sip_ws_url": sip_ws_url,
        }
        if sip_username:
            body["sip_username"] = sip_username
        if sip_password:
            body["sip_password"] = sip_password
        return self.client.post(
            "/api/voice-gateway/admin/assignments", json=body
        )

    def _ready_stack(self, *, presence=True):
        gateway_id, token, secret = self._paired_gateway()
        channel = self._add_channel(gateway_id)
        assigned = self._assign(self.sales_emp.id, channel["channel_id"])
        self.assertEqual(assigned.status_code, 201, assigned.text)
        assignment = assigned.json()["assignment"]
        hb = self._heartbeat(token, self._ok_report(channel))
        self.assertEqual(hb.status_code, 200, hb.text)
        if presence:
            self._as(self.sales_user)
            pres = self.client.post(
                "/api/voice-gateway/me/presence",
                json={"state": "ONLINE", "audio_supported": True},
            )
            self.assertEqual(pres.status_code, 200, pres.text)
        self._refresh_db()
        return {
            "gateway_id": gateway_id,
            "token": token,
            "secret": secret,
            "channel": channel,
            "assignment": assignment,
        }

    def _create_session(self, idempotency_key="idem-test-1", **overrides):
        self._as(self.sales_user)
        body = {"lead_id": self.lead.id, "notes": "Gateway test call"}
        body.update(overrides)
        headers = {"X-Idempotency-Key": idempotency_key}
        return self.client.post(
            "/api/voice-gateway/me/sessions", json=body, headers=headers
        )

    def _presence(self, state="ONLINE", **overrides):
        self._as(self.sales_user)
        body = {"state": state}
        body.update(overrides)
        return self.client.post("/api/voice-gateway/me/presence", json=body)

    def _webhook(
        self,
        gateway_id,
        secret,
        body,
        *,
        ts=None,
        sig=None,
        gateway_header=None,
        headers_extra=None,
    ):
        raw = json.dumps(body, separators=(",", ":")).encode("utf-8")
        ts_str = str(int(time.time())) if ts is None else str(ts)
        if sig is None:
            sig = hmac.new(
                str(secret).encode("utf-8"),
                ts_str.encode("utf-8") + b"." + raw,
                hashlib.sha256,
            ).hexdigest()
        headers = {
            "Content-Type": "application/json",
            "X-Voice-Gateway-Id": gateway_header or gateway_id,
            "X-Voice-Timestamp": ts_str,
            "X-Voice-Signature": sig,
        }
        if headers_extra:
            headers.update(headers_extra)
        return self.client.post(
            "/api/voice-gateway/webhooks/calls", content=raw, headers=headers
        )

    def _base_webhook_body(self, stack, session_id, event, **overrides):
        body = {
            "event_id": f"evt-{event}-{session_id}",
            "event": event,
            "crm_session_id": session_id,
            "sip_call_id": "sip-call-1",
            "gateway_call_id": "gw-call-1",
            "channel_id": stack["channel"]["channel_id"],
            "sim_phone_number": stack["channel"]["sim_phone_number"],
            "sim_iccid": stack["channel"]["sim_iccid"],
            "sim_slot": stack["channel"]["sim_slot"],
        }
        body.update(overrides)
        return body

    def _call_logs(self):
        self._refresh_db()
        return self.db.query(CallLog).all()

    def _find_session(self, session_id):
        self._refresh_db()
        return (
            self.db.query(VoiceCallSession)
            .filter(VoiceCallSession.session_id == session_id)
            .first()
        )

    def _ws_messages(self, msg_type=None):
        out = []
        for uid, msg in self.published:
            if msg_type is None or msg.get("type") == msg_type:
                out.append((uid, msg))
        return out

    # ------------------------------------------------------------------
    # Pairing / authentication / status freshness
    # ------------------------------------------------------------------
    def test_pairing_one_time_and_secret_redaction(self):
        self._as(self.admin_user)
        created = self.client.post(
            "/api/voice-gateway/admin/gateways", json={"name": "HQ GSM"}
        )
        self.assertEqual(created.status_code, 201, created.text)
        gw = created.json()["gateway"]
        self.assertEqual(gw["status"], "PENDING_PAIRING")
        self.assertFalse(gw["paired"])

        code = self._issue_code(gw["gateway_id"])
        self.assertRegex(code, r"^[A-Z0-9]{4}-[A-Z0-9]{4}$")
        wrong = self.client.post(
            "/api/voice-gateway/pair", json={"pairing_code": "AAAA-BBBB"}
        )
        self.assertEqual(wrong.status_code, 401)

        paired = self._pair(gw["gateway_id"], code)
        self.assertEqual(paired.status_code, 200, paired.text)
        data = paired.json()
        self.assertTrue(data["gateway_token"].startswith("vgw_"))
        self.assertTrue(data["webhook_secret"].startswith("whsec_"))
        self.assertIn("webhook_headers", data)
        self.assertEqual(data["gateway_id"], gw["gateway_id"])

        # One-time: the same pairing code cannot be reused.
        reused = self.client.post(
            "/api/voice-gateway/pair", json={"pairing_code": code}
        )
        self.assertEqual(reused.status_code, 401)

        self._refresh_db()
        row = (
            self.db.query(VoiceGateway)
            .filter(VoiceGateway.gateway_id == gw["gateway_id"])
            .first()
        )
        self.assertIsNone(row.pairing_code_hash)
        self.assertNotEqual(row.token_hash, data["gateway_token"])
        self.assertNotIn(data["gateway_token"], row.token_hash)
        self.assertNotIn(
            data["webhook_secret"],
            row.webhook_secret_encrypted or "",
        )
        self.assertEqual(row.status, "OFFLINE")
        self.assertEqual(row.last_status_reason, "PAIRED_AWAITING_HEARTBEAT")

        listing = self.client.get("/api/voice-gateway/admin/gateways")
        self.assertEqual(listing.status_code, 200)
        text = listing.text
        self.assertNotIn(data["gateway_token"], text)
        self.assertNotIn(data["webhook_secret"], text)
        self.assertNotIn("webhook_secret_encrypted", text)
        self.assertNotIn("token_hash", text)
        detail = listing.json()["gateways"][0]
        self.assertEqual(detail["status"], "OFFLINE")
        self.assertFalse(detail["online"])

    def test_pairing_expiry_and_disabled_gateway(self):
        gateway_id = self._create_gateway()
        code = self._issue_code(gateway_id)
        self._refresh_db()
        row = (
            self.db.query(VoiceGateway)
            .filter(VoiceGateway.gateway_id == gateway_id)
            .first()
        )
        row.pairing_code_expires_at = get_ist_now() - timedelta(seconds=5)
        self.db.commit()
        expired = self.client.post(
            "/api/voice-gateway/pair", json={"pairing_code": code}
        )
        self.assertEqual(expired.status_code, 401)

        code2 = self._issue_code(gateway_id)
        self._as(self.admin_user)
        disabled = self.client.post(
            f"/api/voice-gateway/admin/gateways/{gateway_id}/enable",
            json={"enabled": False, "reason": "maintenance"},
        )
        self.assertEqual(disabled.status_code, 200, disabled.text)
        self.assertEqual(disabled.json()["gateway"]["status"], "DISABLED")
        blocked = self.client.post(
            "/api/voice-gateway/pair", json={"pairing_code": code2}
        )
        self.assertEqual(blocked.status_code, 403)

    def test_heartbeat_auth_channel_validation_and_offline_sweep(self):
        gateway_id, token, secret = self._paired_gateway()
        channel = self._add_channel(gateway_id)
        # Assign an employee so gateway/softphone WS state notifications have
        # a recipient (the gateway heartbeat itself does not broadcast globally).
        assigned = self._assign(self.sales_emp.id, channel["channel_id"])
        self.assertEqual(assigned.status_code, 201, assigned.text)
        report = self._ok_report(channel)

        unauth = self.client.post(
            "/api/voice-gateway/heartbeat", json={"channels": []}
        )
        self.assertEqual(unauth.status_code, 401)
        bad = self._heartbeat("vgw_wrongtoken", report)
        self.assertEqual(bad.status_code, 401)

        ok = self._heartbeat(token, report)
        self.assertEqual(ok.status_code, 200, ok.text)
        body = ok.json()
        self.assertTrue(body["accepted"])
        self.assertEqual(body["gateway"]["status"], "ONLINE")
        self.assertTrue(body["gateway"]["online"])
        self.assertEqual(body["channels"][0]["status"], "ONLINE")
        self.assertEqual(
            body["channels"][0]["capabilities"]["signal_strength"], 20
        )

        mismatch = dict(report, sim_phone_number="+919999900099")
        res = self._heartbeat(token, mismatch)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["channels"][0]["status"], "OFFLINE")
        self.assertEqual(
            res.json()["channels"][0]["last_status_reason"], "SIM_PHONE_MISMATCH"
        )

        unregistered = dict(report, registered=False)
        res = self._heartbeat(token, unregistered)
        self.assertEqual(
            res.json()["channels"][0]["last_status_reason"],
            "CHANNEL_NOT_REGISTERED",
        )

        not_reported = self._heartbeat(token, None)
        self.assertEqual(
            not_reported.json()["channels"][0]["last_status_reason"],
            "NOT_REPORTED_IN_HEARTBEAT",
        )
        self.assertEqual(not_reported.json()["channels"][0]["status"], "OFFLINE")

        # Back online, then sweep after the offline window.
        self._heartbeat(token, report)
        self.assertEqual(self._ws_messages("voice_gateway_status")[-1][1]["gateway"]["status"], "ONLINE")
        self._refresh_db()
        future = get_ist_now() + timedelta(seconds=120)
        counts = sweep_voice_state(self.db, now=future)
        self.assertEqual(counts["gateways_offline"], 1)
        self.assertGreaterEqual(counts["channels_offline"], 1)
        self._refresh_db()
        row = (
            self.db.query(VoiceGateway)
            .filter(VoiceGateway.gateway_id == gateway_id)
            .first()
        )
        self.assertEqual(row.status, "OFFLINE")
        self.assertEqual(row.last_status_reason, "HEARTBEAT_TIMEOUT")
        chan = self.db.query(VoiceGatewayChannel).first()
        self.assertEqual(chan.status, "OFFLINE")
        self.assertEqual(chan.last_status_reason, "GATEWAY_OFFLINE")
        event_types = [m[1].get("event") for m in self._ws_messages("voice_gateway_status")]
        self.assertIn("gateway_offline", event_types)

        # Disable + re-enable never fabricates ONLINE.
        self._as(self.admin_user)
        disable = self.client.post(
            f"/api/voice-gateway/admin/gateways/{gateway_id}/enable",
            json={"enabled": False, "reason": "check"},
        )
        self.assertEqual(disable.status_code, 200)
        self.assertEqual(disable.json()["gateway"]["status"], "DISABLED")
        channel_disabled = disable.json()["gateway"]["channels"][0]
        self.assertEqual(channel_disabled["status"], "DISABLED")
        blocked_hb = self._heartbeat(token, report)
        self.assertEqual(blocked_hb.status_code, 403)

        enable = self.client.post(
            f"/api/voice-gateway/admin/gateways/{gateway_id}/enable",
            json={"enabled": True},
        )
        self.assertEqual(enable.status_code, 200)
        self.assertEqual(enable.json()["gateway"]["status"], "OFFLINE")
        self.assertFalse(enable.json()["gateway"]["online"])
        self.assertEqual(
            enable.json()["gateway"]["channels"][0]["status"], "OFFLINE"
        )
        back = self._heartbeat(token, report)
        self.assertEqual(back.status_code, 200)
        self.assertEqual(back.json()["gateway"]["status"], "ONLINE")

    # ------------------------------------------------------------------
    # Admin assignments / RBAC / credentials
    # ------------------------------------------------------------------
    def test_role_restrictions_and_channel_sim_validation(self):
        gateway_id = self._create_gateway()
        self._as(self.sales_user)
        denied = self.client.get("/api/voice-gateway/admin/gateways")
        self.assertEqual(denied.status_code, 403)
        denied_create = self.client.post(
            "/api/voice-gateway/admin/gateways", json={"name": "Nope"}
        )
        self.assertEqual(denied_create.status_code, 403)

        self._as(self.admin_user)
        bad_phone = self.client.post(
            f"/api/voice-gateway/admin/gateways/{gateway_id}/channels",
            json={
                "label": "Bad",
                "sim_phone_number": "123",
                "sip_dial_target": "gsm1",
            },
        )
        self.assertEqual(bad_phone.status_code, 422)
        bad_target = self.client.post(
            f"/api/voice-gateway/admin/gateways/{gateway_id}/channels",
            json={
                "label": "Bad",
                "sim_phone_number": "+919999900001",
                "sip_dial_target": "bad target with spaces",
            },
        )
        self.assertEqual(bad_target.status_code, 422)

        channel = self._add_channel(gateway_id, dial_target="sip:gsm1@pbx.example.test")
        self.assertEqual(channel["status"], "OFFLINE")
        self.assertEqual(channel["sim_phone_number"], "+919999900001")

    def test_assignment_uniqueness_credentials_and_ownership(self):
        gateway_id, token, secret = self._paired_gateway()
        channel = self._add_channel(gateway_id)
        other_channel = self._add_channel(
            gateway_id,
            label="Airtel SIM 2",
            phone="+919999900002",
            slot=0,
            iccid="8999000000000000002",
            dial_target="gsm2",
        )

        # Weak transport rejected unless explicitly enabled.
        bad_ws = self._assign(
            self.sales_emp.id,
            channel["channel_id"],
            sip_ws_url="ws://pbx.example.test/ws",
        )
        self.assertEqual(bad_ws.status_code, 422)

        created = self._assign(
            self.sales_emp.id, channel["channel_id"], sip_password="InitialPass123!"
        )
        self.assertEqual(created.status_code, 201, created.text)
        assignment = created.json()["assignment"]
        self.assertNotIn("sip_password", assignment)
        self.assertNotIn("sip_password_encrypted", assignment)
        self.assertNotIn("InitialPass123!", created.text)
        self.assertTrue(assignment["has_sip_password"])
        self.assertEqual(assignment["sip_password_last4"], "123!")
        self.assertTrue(assignment["sip_credentials_configured"])
        self.assertEqual(assignment["sip_domain"], "pbx.example.test")
        self.assertEqual(assignment["sip_ws_url"], "wss://pbx.example.test/ws")

        # One assignment per employee and one employee per channel.
        dup_emp = self._assign(self.sales_emp.id, other_channel["channel_id"])
        self.assertEqual(dup_emp.status_code, 409)
        dup_chan = self._assign(self.other_emp.id, channel["channel_id"])
        self.assertEqual(dup_chan.status_code, 409)

        # Stored password is encrypted at rest.
        self._refresh_db()
        row = (
            self.db.query(EmployeeVoiceAssignment)
            .filter(
                EmployeeVoiceAssignment.employee_id == self.sales_emp.id
            )
            .first()
        )
        self.assertNotIn("InitialPass123!", row.sip_password_encrypted)

        # Owner-only credentials endpoint with no-store.
        self._as(self.sales_user)
        creds = self.client.get("/api/voice-gateway/me/sip-credentials")
        self.assertEqual(creds.status_code, 200, creds.text)
        cache_control = creds.headers.get("cache-control", "")
        self.assertIn("no-store", cache_control)
        cred_json = creds.json()
        self.assertEqual(cred_json["sip_password"], "InitialPass123!")
        self.assertEqual(cred_json["sim_phone_number"], "+919999900001")
        self.assertEqual(cred_json["sip_username"], assignment["sip_username"])

        # Other employee has no assignment; cannot read owner's credentials.
        self._as(self.other_user)
        other_creds = self.client.get("/api/voice-gateway/me/sip-credentials")
        self.assertEqual(other_creds.status_code, 404)

        # Rotate credentials requires admin; invalidates softphone presence.
        self._as(self.sales_user)
        self._presence("ONLINE", audio_supported=True)
        self._as(self.sales_user)
        rotate_denied = self.client.put(
            f"/api/voice-gateway/admin/assignments/{assignment['id']}",
            json={"rotate_sip_password": True},
        )
        self.assertEqual(rotate_denied.status_code, 403)

        self._as(self.admin_user)
        rotated = self.client.put(
            f"/api/voice-gateway/admin/assignments/{assignment['id']}",
            json={"rotate_sip_password": True},
        )
        self.assertEqual(rotated.status_code, 200, rotated.text)
        self._as(self.sales_user)
        creds2 = self.client.get("/api/voice-gateway/me/sip-credentials").json()
        self.assertNotEqual(creds2["sip_password"], "InitialPass123!")
        self.assertTrue(creds2["sip_password"].startswith("sip_"))

        # Revoke frees both slots and strips the assignment from context.
        self._as(self.admin_user)
        revoked = self.client.delete(
            f"/api/voice-gateway/admin/assignments/{assignment['id']}"
        )
        self.assertEqual(revoked.status_code, 200, revoked.text)
        self.assertEqual(
            self.db.query(EmployeeVoiceAssignment)
            .filter(EmployeeVoiceAssignment.employee_id == self.sales_emp.id)
            .count(),
            0,
        )
        self._as(self.sales_user)
        ctx = self.client.get("/api/voice-gateway/me/context").json()
        self.assertFalse(ctx["assigned"])
        self.assertFalse(ctx["eligible"])
        self.assertEqual(ctx["failure_code"], "VOICE_GATEWAY_NOT_ASSIGNED")

    # ------------------------------------------------------------------
    # Context / presence / softphone freshness
    # ------------------------------------------------------------------
    def test_context_presence_and_availability_gates(self):
        self._as(self.sales_user)
        ctx = self.client.get("/api/voice-gateway/me/context").json()
        self.assertEqual(ctx["failure_code"], "VOICE_GATEWAY_NOT_ASSIGNED")

        gateway_id, token, secret = self._paired_gateway()
        channel = self._add_channel(gateway_id)
        assigned = self._assign(self.sales_emp.id, channel["channel_id"])
        self.assertEqual(assigned.status_code, 201)

        self._as(self.sales_user)
        ctx = self.client.get("/api/voice-gateway/me/context").json()
        self.assertTrue(ctx["assigned"])
        self.assertFalse(ctx["gateway_ready"])
        self.assertEqual(ctx["failure_code"], "VOICE_GATEWAY_OFFLINE")

        hb = self._heartbeat(token, self._ok_report(channel))
        self.assertEqual(hb.status_code, 200)
        self._as(self.sales_user)
        ctx = self.client.get("/api/voice-gateway/me/context").json()
        self.assertTrue(ctx["gateway_ready"])
        self.assertFalse(ctx["softphone_online"])
        self.assertEqual(ctx["failure_code"], "SOFTPHONE_OFFLINE")
        self.assertFalse(ctx["eligible"])

        bad = self._presence("NOT_A_STATE")
        self.assertEqual(bad.status_code, 422)

        online = self._presence("ONLINE", audio_supported=True)
        self.assertEqual(online.status_code, 200, online.text)
        self.assertTrue(online.json()["softphone_online"])
        self.assertTrue(online.json()["assignment"]["softphone_audio_supported"])
        ctx = self.client.get("/api/voice-gateway/me/context").json()
        self.assertTrue(ctx["eligible"])
        self.assertTrue(ctx["can_place_call"])
        self.assertEqual(ctx["office_sim"]["phone_number"], "+919999900001")
        self.assertEqual(ctx["office_sim"]["status"], "ONLINE")

        # Unsupported/offline state clears softphone online immediately.
        offline = self._presence("DISCONNECTED", error="SIP registration failed")
        self.assertEqual(offline.status_code, 200)
        self.assertFalse(offline.json()["softphone_online"])
        ctx = self.client.get("/api/voice-gateway/me/context").json()
        self.assertFalse(ctx["eligible"])
        self.assertEqual(
            ctx["assignment"]["softphone_last_error"], "SIP registration failed"
        )

        # Heartbeat timeout for browser presence via sweep.
        self._presence("ONLINE", audio_supported=True)
        self._refresh_db()
        future = get_ist_now() + timedelta(seconds=120)
        counts = sweep_voice_state(self.db, now=future)
        self.assertGreaterEqual(counts["softphones_offline"], 1)
        self._refresh_db()
        row = (
            self.db.query(EmployeeVoiceAssignment)
            .filter(EmployeeVoiceAssignment.employee_id == self.sales_emp.id)
            .first()
        )
        self.assertEqual(row.softphone_status, "OFFLINE")
        self.assertEqual(row.softphone_state, "HEARTBEAT_TIMEOUT")
        events = [m[1].get("event") for m in self._ws_messages("voice_gateway_status")]
        self.assertIn("softphone_offline", events)

    # ------------------------------------------------------------------
    # Sessions + webhooks + call logs
    # ------------------------------------------------------------------
    def test_outbound_session_creation_idempotency_and_validation(self):
        stack = self._ready_stack()

        # Invalid customer phone is rejected without creating a session.
        bad = self._create_session(customer_phone="123", lead_id=None)
        self.assertEqual(bad.status_code, 422)

        created = self._create_session()
        self.assertEqual(created.status_code, 201, created.text)
        payload = created.json()
        self.assertTrue(payload["created"])
        session = payload["session"]
        self.assertTrue(session["session_id"].startswith("vgs_"))
        self.assertEqual(session["status"], "CREATED")
        self.assertEqual(session["direction"], "OUTBOUND")
        self.assertEqual(session["calling_method"], "VOICE_GATEWAY")
        self.assertEqual(session["sim"]["phone_number"], "+919999900001")
        self.assertEqual(session["customer_phone"], "9876543210")
        self.assertEqual(session["lead_id"], self.lead.id)
        self.assertEqual(session["lead_name"], "Alice Customer")
        self.assertTrue(session["can_cancel"])
        self.assertFalse(session["can_end_call"])
        self.assertEqual(session["sip_dial_target"], "sip:gsm1@pbx.example.test")

        # Idempotent retry returns the same session.
        retry = self._create_session()
        self.assertEqual(retry.status_code, 201)
        self.assertFalse(retry.json()["created"])
        self.assertTrue(retry.json()["idempotent"])
        self.assertEqual(
            retry.json()["session"]["session_id"], session["session_id"]
        )

        # Second concurrent call while busy is blocked.
        self._as(self.sales_user)
        busy = self.client.post(
            "/api/voice-gateway/me/sessions",
            json={"lead_id": self.lead.id},
            headers={"X-Idempotency-Key": "idem-test-2"},
        )
        self.assertEqual(busy.status_code, 409, busy.text)
        detail = busy.json()["detail"]
        self.assertEqual(detail["code"], "VOICE_GATEWAY_BUSY")

        # Unassigned employee cannot place a gateway call.
        self._as(self.other_user)
        no_assign = self.client.post(
            "/api/voice-gateway/me/sessions",
            json={"customer_phone": "9876543210"},
            headers={"X-Idempotency-Key": "idem-other-1"},
        )
        self.assertEqual(no_assign.status_code, 409)
        self.assertEqual(
            no_assign.json()["detail"]["code"], "VOICE_GATEWAY_NOT_ASSIGNED"
        )

        # Another employee cannot see or cancel this owner's session.
        leak = self.client.get(
            f"/api/voice-gateway/me/sessions/{session['session_id']}"
        )
        self.assertEqual(leak.status_code, 403)

        # Session list for owner only.
        self._as(self.sales_user)
        listed = self.client.get("/api/voice-gateway/me/sessions")
        self.assertEqual(listed.status_code, 200)
        ids = [s["session_id"] for s in listed.json()["sessions"]]
        self.assertEqual(ids, [session["session_id"]])
        ws_created = self._ws_messages("voice_call_status")
        self.assertTrue(any(m[1]["event"] == "created" and m[1]["session"]["session_id"] == session["session_id"] for m in ws_created))

        # Cancel before gateway confirmation is instant and logs no call.
        cancel = self.client.post(
            f"/api/voice-gateway/me/sessions/{session['session_id']}/cancel",
            json={"reason": "dialed wrong number"},
        )
        self.assertEqual(cancel.status_code, 200, cancel.text)
        cancelled = cancel.json()["session"]
        self.assertEqual(cancelled["status"], "CANCELLED")
        self.assertEqual(cancelled["outcome"], "CANCELLED")
        self.assertEqual(cancelled["failure_code"], "CANCELLED_BY_USER")
        self.assertFalse(cancelled["can_cancel"])
        self.assertEqual(self._call_logs(), [])

        # The idempotency key still resolves to the original session.
        self._as(self.sales_user)
        after_cancel = self._create_session()
        self.assertEqual(after_cancel.status_code, 201)
        self.assertEqual(
            after_cancel.json()["session"]["session_id"], session["session_id"]
        )
        self.assertFalse(after_cancel.json()["created"])

        # A new call can start once the previous session is terminal.
        fresh = self.client.post(
            "/api/voice-gateway/me/sessions",
            json={"customer_phone": "9876543210", "customer_name": "Alice"},
            headers={"X-Idempotency-Key": "idem-test-3"},
        )
        self.assertEqual(fresh.status_code, 201, fresh.text)
        self.assertTrue(fresh.json()["created"])

    def test_webhook_signature_skew_replay_and_lifecycle_call_log(self):
        stack = self._ready_stack()
        created = self._create_session()
        self.assertEqual(created.status_code, 201, created.text)
        session_id = created.json()["session"]["session_id"]
        gw_id = stack["gateway_id"]
        secret = stack["secret"]

        body = self._base_webhook_body(stack, session_id, "call.ringing")

        no_headers = self.client.post(
            "/api/voice-gateway/webhooks/calls", json=body
        )
        self.assertEqual(no_headers.status_code, 401)

        bad_sig = self._webhook(gw_id, secret, body, sig="0" * 64)
        self.assertEqual(bad_sig.status_code, 401)

        old_ts = int(time.time()) - 3600
        stale = self._webhook(gw_id, secret, body, ts=old_ts)
        self.assertEqual(stale.status_code, 401)

        unknown_gw = self._webhook("gw_unknown", secret, body)
        self.assertEqual(unknown_gw.status_code, 401)

        wrong_channel = self._webhook(
            gw_id,
            secret,
            dict(body, channel_id="vch_other"),
        )
        self.assertEqual(wrong_channel.status_code, 409)

        wrong_phone = self._webhook(
            gw_id,
            secret,
            dict(body, sim_phone_number="+919999900099"),
        )
        self.assertEqual(wrong_phone.status_code, 422)

        wrong_direction = self._webhook(
            gw_id,
            secret,
            dict(body, direction="INBOUND"),
        )
        self.assertEqual(wrong_direction.status_code, 422)

        # Valid ringing.
        ringing = self._webhook(gw_id, secret, body)
        self.assertEqual(ringing.status_code, 200, ringing.text)
        rj = ringing.json()
        self.assertTrue(rj["accepted"])
        self.assertFalse(rj["duplicate"])
        self.assertEqual(rj["session"]["status"], "RINGING")
        self.assertTrue(rj["session"]["gateway_confirmed"])
        self.assertEqual(rj["session"]["gateway_evidence"], "GATEWAY_WEBHOOK")
        self.assertEqual(rj["session"]["sip_call_id"], "sip-call-1")
        self.assertFalse(rj["session"]["can_cancel"])
        self.assertEqual(self._call_logs(), [])

        # Duplicate event id is a no-op.
        dup = self._webhook(gw_id, secret, body)
        self.assertEqual(dup.status_code, 200)
        self.assertTrue(dup.json()["duplicate"])
        self.assertEqual(dup.json()["session"]["status"], "RINGING")

        # Browser audio events never advance the authoritative status.
        self._as(self.sales_user)
        browser = self.client.post(
            f"/api/voice-gateway/me/sessions/{session_id}/browser-events",
            json={
                "event": "webrtc.connected",
                "peer_connection_state": "connected",
                "ice_connection_state": "connected",
                "audio_status": "REMOTE_AUDIO_VERIFIED",
                "sip_call_id": "sip-call-1",
                "details": {"outbound_bytes": 1200},
            },
        )
        self.assertEqual(browser.status_code, 200, browser.text)
        bj = browser.json()["session"]
        self.assertEqual(bj["status"], "RINGING")
        self.assertEqual(bj["browser"]["audio_status"], "REMOTE_AUDIO_VERIFIED")
        self.assertFalse(bj["browser"]["authoritative"])
        self.assertTrue(bj["browser"]["audio_evidence"]["authoritative"] is False)

        # Confirmed session cannot be cancelled through the CRM API.
        cancel_after = self.client.post(
            f"/api/voice-gateway/me/sessions/{session_id}/cancel", json={}
        )
        self.assertEqual(cancel_after.status_code, 409)

        connected = self._webhook(
            gw_id,
            secret,
            self._base_webhook_body(stack, session_id, "call.connected"),
        )
        self.assertEqual(connected.status_code, 200, connected.text)
        self.assertEqual(connected.json()["session"]["status"], "CONNECTED")
        self.assertIsNotNone(connected.json()["session"]["answered_at"])
        self.assertEqual(self._call_logs(), [])

        ended = self._webhook(
            gw_id,
            secret,
            self._base_webhook_body(
                stack,
                session_id,
                "call.ended",
                outcome="COMPLETED",
                duration_seconds=37,
            ),
        )
        self.assertEqual(ended.status_code, 200, ended.text)
        ej = ended.json()["session"]
        self.assertEqual(ej["status"], "ENDED")
        self.assertEqual(ej["outcome"], "COMPLETED")
        self.assertEqual(ej["duration_seconds"], 37)
        self.assertIsNotNone(ej["call_log_id"])
        self.assertIsNotNone(ej["log_finalized_at"])

        logs = self._call_logs()
        self.assertEqual(len(logs), 1)
        log = logs[0]
        self.assertEqual(log.provider, "VOICE_GATEWAY")
        self.assertEqual(log.provider_call_id, session_id)
        self.assertEqual(log.call_status, "COMPLETED")
        self.assertEqual(log.call_direction, "OUTBOUND")
        self.assertEqual(log.duration_seconds, 37)
        self.assertEqual(log.employee_id, self.sales_emp.id)
        self.assertEqual(log.lead_id, self.lead.id)
        self.assertEqual(log.from_number, "+919999900001")
        self.assertEqual(log.to_number, "9876543210")
        self.assertEqual(log.sim_account_id, stack["channel"]["channel_id"])
        self.assertEqual(log.sim_label, "Jio SIM 1")
        self.assertEqual(log.sim_slot, 1)
        self.assertTrue(log.call_origin)
        self.assertEqual(log.id, ej["call_log_id"])

        # Lead activity was logged once.
        self._refresh_db()
        self.assertEqual(
            self.db.query(LeadActivity)
            .filter(LeadActivity.lead_id == self.lead.id)
            .count(),
            1,
        )

        # Any later webhook for a terminal session is a duplicate no-op.
        late = self._webhook(
            gw_id,
            secret,
            self._base_webhook_body(
                stack, session_id, "call.failed", event_id="evt-late"
            ),
        )
        self.assertEqual(late.status_code, 200)
        self.assertTrue(late.json()["duplicate"])
        self.assertEqual(late.json()["session"]["status"], "ENDED")
        self.assertEqual(len(self._call_logs()), 1)

        # A same-body signature for a different body fails.
        tampered = self._webhook(
            gw_id,
            secret,
            self._base_webhook_body(stack, session_id, "call.connected"),
            sig="a" * 64,
        )
        self.assertEqual(tampered.status_code, 401)

        status_events = [m[1]["event"] for m in self._ws_messages("voice_call_status")]
        self.assertIn("created", status_events)
        self.assertIn("call.ringing", status_events)
        self.assertIn("call.connected", status_events)
        self.assertIn("call.ended", status_events)

    def test_webhook_disabled_gateway_rejected(self):
        stack = self._ready_stack()
        self._as(self.admin_user)
        disabled = self.client.post(
            f"/api/voice-gateway/admin/gateways/{stack['gateway_id']}/enable",
            json={"enabled": False},
        )
        self.assertEqual(disabled.status_code, 200, disabled.text)
        resp = self._webhook(
            stack["gateway_id"],
            stack["secret"],
            self._base_webhook_body(stack, "vgs_any", "call.ringing"),
        )
        self.assertEqual(resp.status_code, 403)

    def test_browser_only_failure_no_call_log_and_failed_outcomes(self):
        stack = self._ready_stack()
        created = self._create_session()
        session_id = created.json()["session"]["session_id"]

        self._as(self.sales_user)
        invited = self.client.post(
            f"/api/voice-gateway/me/sessions/{session_id}/browser-events",
            json={
                "event": "sip.invite_sent",
                "sip_call_id": "sip-fail-1",
                "peer_connection_state": "new",
            },
        )
        self.assertEqual(invited.status_code, 200)
        self.assertEqual(invited.json()["session"]["status"], "CREATED")

        mismatch_sip = self.client.post(
            f"/api/voice-gateway/me/sessions/{session_id}/browser-events",
            json={"event": "sip.invite_sent", "sip_call_id": "sip-other"},
        )
        self.assertEqual(mismatch_sip.status_code, 409)

        failed = self.client.post(
            f"/api/voice-gateway/me/sessions/{session_id}/browser-events",
            json={
                "event": "sip.invite_failed",
                "sip_call_id": "sip-fail-1",
                "peer_connection_state": "failed",
                "error": "ICE negotiation timed out",
            },
        )
        self.assertEqual(failed.status_code, 200, failed.text)
        fj = failed.json()["session"]
        self.assertEqual(fj["status"], "CANCELLED")
        self.assertEqual(fj["outcome"], "CANCELLED")
        self.assertEqual(fj["failure_code"], "BROWSER_INVITE_FAILED")
        self.assertEqual(fj["failure_message"], "ICE negotiation timed out")
        self.assertIsNone(fj["call_log_id"])
        self.assertEqual(self._call_logs(), [])

        # New call -> gateway-confirmed ringing -> NO_ANSWER terminal.
        self._as(self.sales_user)
        second = self.client.post(
            "/api/voice-gateway/me/sessions",
            json={"customer_phone": "9876543210"},
            headers={"X-Idempotency-Key": "idem-no-answer"},
        )
        self.assertEqual(second.status_code, 201, second.text)
        sid2 = second.json()["session"]["session_id"]
        ring = self._webhook(
            stack["gateway_id"],
            stack["secret"],
            self._base_webhook_body(stack, sid2, "call.ringing", sip_call_id="sip-2"),
        )
        self.assertEqual(ring.status_code, 200, ring.text)
        ended = self._webhook(
            stack["gateway_id"],
            stack["secret"],
            self._base_webhook_body(
                stack,
                sid2,
                "call.ended",
                sip_call_id="sip-2",
                outcome="NO_ANSWER",
            ),
        )
        self.assertEqual(ended.status_code, 200, ended.text)
        self.assertEqual(ended.json()["session"]["status"], "FAILED")
        self.assertEqual(ended.json()["session"]["outcome"], "NO_ANSWER")
        logs = self._call_logs()
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0].provider_call_id, sid2)
        self.assertEqual(logs[0].call_status, "NO_ANSWER")
        self.assertEqual(logs[0].duration_seconds, 0)

        # Explicit call.failed without ringing is terminal too.
        self._as(self.sales_user)
        third = self.client.post(
            "/api/voice-gateway/me/sessions",
            json={"customer_phone": "9876543210"},
            headers={"X-Idempotency-Key": "idem-failed"},
        )
        sid3 = third.json()["session"]["session_id"]
        gfail = self._webhook(
            stack["gateway_id"],
            stack["secret"],
            self._base_webhook_body(
                stack,
                sid3,
                "call.failed",
                cause="GSM_NO_SERVICE",
                failure_message="SIM is not registered on the cellular network",
            ),
        )
        self.assertEqual(gfail.status_code, 200, gfail.text)
        self.assertEqual(gfail.json()["session"]["status"], "FAILED")
        self.assertEqual(gfail.json()["session"]["outcome"], "FAILED")
        self.assertEqual(
            gfail.json()["session"]["failure_code"], "GSM_NO_SERVICE"
        )
        self.assertEqual(len(self._call_logs()), 2)

    def test_inbound_webhook_routing_lead_match_and_call_log(self):
        stack = self._ready_stack(presence=False)
        gw_id = stack["gateway_id"]
        secret = stack["secret"]
        channel = stack["channel"]

        missing_channel = self._webhook(
            gw_id,
            secret,
            {
                "event_id": "inb-bad-1",
                "event": "call.inbound_ringing",
                "from_number": "9876543210",
            },
        )
        self.assertEqual(missing_channel.status_code, 422)

        invalid_phone = self._webhook(
            gw_id,
            secret,
            {
                "event_id": "inb-bad-2",
                "event": "call.inbound_ringing",
                "channel_id": channel["channel_id"],
                "from_number": "12",
            },
        )
        self.assertEqual(invalid_phone.status_code, 422)

        inbound_body = {
            "event_id": "inb-evt-1",
            "event": "call.inbound_ringing",
            "channel_id": channel["channel_id"],
            "gateway_call_id": "gw-in-1",
            "sip_call_id": "sip-in-1",
            "from_number": "+91 98765 43210",
            "sim_phone_number": channel["sim_phone_number"],
            "sim_iccid": channel["sim_iccid"],
        }
        ring = self._webhook(gw_id, secret, inbound_body)
        self.assertEqual(ring.status_code, 200, ring.text)
        rj = ring.json()
        self.assertTrue(rj["accepted"])
        self.assertFalse(rj["duplicate"])
        session = rj["session"]
        sid = session["session_id"]
        self.assertEqual(session["direction"], "INBOUND")
        self.assertEqual(session["status"], "RINGING")
        self.assertEqual(session["lead_id"], self.lead.id)
        self.assertEqual(session["lead_name"], "Alice Customer")
        self.assertEqual(session["customer_name"], "Alice Customer")
        self.assertEqual(session["employee_id"], self.sales_emp.id)
        self.assertTrue(session["can_answer_call"])
        self.assertTrue(session["can_reject_call"])
        self.assertTrue(session["gateway_confirmed"])

        # WS notification goes to the routed employee's owning user.
        inbound_ws = [
            m
            for m in self._ws_messages("voice_call_status")
            if m[1]["event"] == "inbound_ringing"
            and m[1]["session"]["session_id"] == sid
        ]
        self.assertEqual(inbound_ws[0][0], self.sales_user.id)
        self.assertEqual(inbound_ws[0][1]["session"]["lead_id"], self.lead.id)

        # Duplicate inbound ringing is deduped by gateway_call_id/event id.
        dup = self._webhook(gw_id, secret, inbound_body)
        self.assertEqual(dup.status_code, 200)
        self.assertTrue(dup.json()["duplicate"])
        self.assertEqual(dup.json()["session"]["session_id"], sid)

        # Cannot place outbound while inbound is active.
        self._as(self.sales_user)
        busy = self.client.post(
            "/api/voice-gateway/me/sessions",
            json={"customer_phone": "9876543210"},
            headers={"X-Idempotency-Key": "idem-inbound-busy"},
        )
        self.assertEqual(busy.status_code, 409)

        # Second inbound while busy is rejected without creating a session.
        second = self._webhook(
            gw_id,
            secret,
            dict(
                inbound_body,
                event_id="inb-evt-2",
                gateway_call_id="gw-in-2",
                sip_call_id="sip-in-2",
            ),
        )
        self.assertEqual(second.status_code, 200)
        self.assertFalse(second.json()["accepted"])
        self.assertEqual(second.json()["detail"], "The assigned employee or channel is already handling another call.")

        connected = self._webhook(
            gw_id,
            secret,
            {
                "event_id": "inb-evt-3",
                "event": "call.connected",
                "crm_session_id": sid,
                "gateway_call_id": "gw-in-1",
                "sip_call_id": "sip-in-1",
            },
        )
        self.assertEqual(connected.status_code, 200, connected.text)
        self.assertEqual(connected.json()["session"]["status"], "CONNECTED")

        ended = self._webhook(
            gw_id,
            secret,
            {
                "event_id": "inb-evt-4",
                "event": "call.ended",
                "crm_session_id": sid,
                "outcome": "COMPLETED",
                "duration_seconds": 44,
            },
        )
        self.assertEqual(ended.status_code, 200, ended.text)
        self.assertEqual(ended.json()["session"]["status"], "ENDED")
        logs = self._call_logs()
        self.assertEqual(len(logs), 1)
        log = logs[0]
        self.assertEqual(log.provider, "VOICE_GATEWAY")
        self.assertEqual(log.provider_call_id, sid)
        self.assertEqual(log.call_direction, "INBOUND")
        self.assertEqual(log.call_status, "COMPLETED")
        self.assertEqual(log.duration_seconds, 44)
        self.assertEqual(log.from_number, "+91 98765 43210")
        self.assertEqual(log.to_number, "+919999900001")
        self.assertEqual(log.employee_id, self.sales_emp.id)
        self.assertEqual(log.lead_id, self.lead.id)

    def test_inbound_without_assignment_or_online_gateway(self):
        gateway_id, token, secret = self._paired_gateway()
        channel = self._add_channel(gateway_id)
        # Gateway not online yet (no heartbeat) and no assignment.
        body = {
            "event_id": "inb-no-assign",
            "event": "call.inbound_ringing",
            "channel_id": channel["channel_id"],
            "gateway_call_id": "gw-na-1",
            "from_number": "9876543210",
        }
        resp = self._webhook(gateway_id, secret, body)
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.json()["accepted"])
        self.assertEqual(
            resp.json()["detail"],
            "No employee is assigned to this gateway channel.",
        )

    def test_stale_session_sweeps_and_terminal_call_logs(self):
        stack = self._ready_stack()

        # CREATED session never confirmed -> cancellation, no call log.
        created = self._create_session()
        sid = created.json()["session"]["session_id"]
        self._refresh_db()
        future = get_ist_now() + timedelta(seconds=120)
        counts = sweep_voice_state(self.db, now=future)
        self.assertGreaterEqual(counts["sessions_expired"], 1)
        row = self._find_session(sid)
        self.assertEqual(row.status, "CANCELLED")
        self.assertEqual(row.failure_code, "SESSION_START_TIMEOUT")
        self.assertEqual(self._call_logs(), [])

        # Sweep marked the gateway and browser softphone offline; a fresh
        # heartbeat and presence report prove both back online.
        report = self._ok_report(stack["channel"])
        self.assertEqual(
            self._heartbeat(stack["token"], report).status_code, 200
        )
        self.assertEqual(
            self._presence("ONLINE", audio_supported=True).status_code, 200
        )

        # RINGING session with no terminal event -> NO_ANSWER + call log.
        created2 = self._create_session(idempotency_key="idem-stale-ringing")
        self.assertEqual(created2.status_code, 201, created2.text)
        sid2 = created2.json()["session"]["session_id"]
        ring = self._webhook(
            stack["gateway_id"],
            stack["secret"],
            self._base_webhook_body(stack, sid2, "call.ringing", sip_call_id="sip-t2"),
        )
        self.assertEqual(ring.status_code, 200, ring.text)
        self.assertEqual(ring.json()["session"]["status"], "RINGING")
        self._refresh_db()
        future2 = get_ist_now() + timedelta(seconds=240)
        sweep_voice_state(self.db, now=future2)
        row2 = self._find_session(sid2)
        self.assertEqual(row2.status, "FAILED")
        self.assertEqual(row2.failure_code, "RINGING_TIMEOUT")
        self.assertEqual(row2.outcome, "NO_ANSWER")
        logs = self._call_logs()
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0].provider_call_id, sid2)
        self.assertEqual(logs[0].call_status, "NO_ANSWER")

        # Bring gateway and softphone online again, then a CONNECTED session
        # goes stale.
        self.assertEqual(
            self._heartbeat(stack["token"], report).status_code, 200
        )
        self.assertEqual(
            self._presence("ONLINE", audio_supported=True).status_code, 200
        )
        self._as(self.sales_user)
        created3 = self.client.post(
            "/api/voice-gateway/me/sessions",
            json={"customer_phone": "9876543210"},
            headers={"X-Idempotency-Key": "idem-stale-connected"},
        )
        self.assertEqual(created3.status_code, 201, created3.text)
        sid3 = created3.json()["session"]["session_id"]
        self._webhook(
            stack["gateway_id"],
            stack["secret"],
            self._base_webhook_body(stack, sid3, "call.ringing", sip_call_id="sip-t3"),
        )
        conn = self._webhook(
            stack["gateway_id"],
            stack["secret"],
            self._base_webhook_body(stack, sid3, "call.connected", sip_call_id="sip-t3"),
        )
        self.assertEqual(conn.status_code, 200, conn.text)
        self._refresh_db()
        future3 = get_ist_now() + timedelta(seconds=15000)
        sweep_voice_state(self.db, now=future3)
        row3 = self._find_session(sid3)
        self.assertEqual(row3.status, "FAILED")
        self.assertEqual(row3.failure_code, "GATEWAY_EVENT_TIMEOUT")
        self.assertEqual(len(self._call_logs()), 2)

    # ------------------------------------------------------------------
    # Recording attachment for VOICE_GATEWAY
    # ------------------------------------------------------------------
    def test_gateway_recording_upload_requires_verified_session(self):
        old_upload_dir = settings.UPLOAD_DIR
        temp_dir = tempfile.TemporaryDirectory()
        settings.UPLOAD_DIR = temp_dir.name
        try:
            stack = self._ready_stack()
            created = self._create_session()
            sid = created.json()["session"]["session_id"]

            # Unconfirmed session -> call log does not exist yet.
            unconfirmed_upload = self.client.post(
                "/api/ivr/calls/999999/recording",
                files={"file": ("call.mp3", b"ID3" + b"\x00" * 4096, "audio/mpeg")},
            )
            self.assertEqual(unconfirmed_upload.status_code, 404)

            self._webhook(
                stack["gateway_id"],
                stack["secret"],
                self._base_webhook_body(stack, sid, "call.ringing", sip_call_id="sip-rec"),
            )
            self._webhook(
                stack["gateway_id"],
                stack["secret"],
                self._base_webhook_body(stack, sid, "call.connected", sip_call_id="sip-rec"),
            )
            ended = self._webhook(
                stack["gateway_id"],
                stack["secret"],
                self._base_webhook_body(
                    stack, sid, "call.ended", sip_call_id="sip-rec",
                    outcome="COMPLETED", duration_seconds=30,
                ),
            )
            self.assertEqual(ended.status_code, 200, ended.text)
            call_log_id = ended.json()["session"]["call_log_id"]

            self._as(self.sales_user)
            upload = self.client.post(
                f"/api/ivr/calls/{call_log_id}/recording",
                files={"file": ("call.mp3", b"ID3" + b"\x00" * 4096, "audio/mpeg")},
                data={"duration_seconds": "30", "source": "UPLOAD"},
            )
            self.assertEqual(upload.status_code, 200, upload.text)
            data = upload.json()
            self.assertEqual(data["provider"], "VOICE_GATEWAY")
            self.assertEqual(data["call_source"], "MOBILE")
            self.assertEqual(data["recording_status"], "AVAILABLE")
            self.assertIn("/api/ivr/media/recordings/", data["recording_url"])
            self.assertIn("sig=", data["recording_url"])

            # Recording status endpoint accepts VOICE_GATEWAY rows too.
            other_status = self.client.post(
                f"/api/ivr/calls/{call_log_id}/recording-status",
                json={"status": "AVAILABLE"},
            )
            self.assertEqual(other_status.status_code, 400)

            self._refresh_db()
            log = self.db.query(CallLog).filter(CallLog.id == call_log_id).first()
            self.assertTrue(log.recording_url.startswith(f"/uploads/recordings/{call_log_id}/"))
            self.assertEqual(log.recording_status, "AVAILABLE")
            self.assertIsNotNone(log.recording_verified_at)

            # A call log with no linked gateway session (e.g. manually created
            # VOICE_GATEWAY row) cannot receive recordings.
            orphan = CallLog(
                provider="VOICE_GATEWAY",
                provider_call_id="vgs_orphan_manual",
                from_number="+919999900001",
                to_number="9876543210",
                call_status="COMPLETED",
                call_direction="OUTBOUND",
                duration_seconds=20,
                employee_id=self.sales_emp.id,
            )
            self.db.add(orphan)
            self.db.commit()
            self.db.refresh(orphan)
            orphan_upload = self.client.post(
                f"/api/ivr/calls/{orphan.id}/recording",
                files={"file": ("call.mp3", b"ID3" + b"\x00" * 4096, "audio/mpeg")},
                data={"duration_seconds": "20"},
            )
            self.assertEqual(orphan_upload.status_code, 409)
            self.assertEqual(
                self.db.query(CallLog).filter(CallLog.id == orphan.id).first().recording_url,
                None,
            )
        finally:
            settings.UPLOAD_DIR = old_upload_dir
            temp_dir.cleanup()

    # ------------------------------------------------------------------
    # Schema / migration sanity
    # ------------------------------------------------------------------
    def test_migration_script_is_importable_and_creates_all_tables(self):
        from migrations.apply_voice_gateway_migration import VOICE_GATEWAY_TABLES

        self.assertEqual(
            {t.name for t in VOICE_GATEWAY_TABLES},
            {
                "voice_gateways",
                "voice_gateway_channels",
                "employee_voice_assignments",
                "voice_call_sessions",
            },
        )
        # Creating a gateway writes an audit entry.
        self._create_gateway()
        self._refresh_db()
        self.assertGreater(
            self.db.query(AuditLog)
            .filter(AuditLog.action == "VOICE_GATEWAY_CREATED")
            .count(),
            0,
        )


if __name__ == "__main__":
    unittest.main()
