"""Phase 1 Super Admin platform tests.

Covers the security boundary between the company CRM and the platform portal,
Super Admin login/lockout/session/password-reset/2FA flows, real dashboard
aggregates, company-registry reads, CORS allowlisting and audit sanitization.

Isolated in-memory SQLite only. No live CRM record is read or written.

Run from the repository root:
    backend\\venv\\Scripts\\python.exe -m unittest backend.tests.test_superadmin_phase1 -v
"""

import json
import os
import sys
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models  # noqa: F401 - registers every model on Base.metadata
from config import settings
from database import Base, get_db
from main import app as fastapi_app
from models.call_log import CallLog
from models.customer import Customer
from models.employee import Employee
from models.followup import Followup
from models.lead import Lead
from models.platform import (
    COMPANY_STATUS_ACTIVE,
    COMPANY_STATUS_EXPIRED,
    COMPANY_STATUS_SUSPENDED,
    COMPANY_STATUS_TRIAL,
    PlatformCompany,
    SuperAdmin,
    SuperAdminAuditLog,
    SuperAdminLoginAttempt,
    SuperAdminPasswordReset,
    SuperAdminSession,
)
from models.quotation import Quotation
from models.user import User
from services.superadmin_audit import log_superadmin_action
from services.superadmin_auth import (
    create_session,
    issue_password_reset,
    signing_key,
)
from utils.totp import totp_at

# Test-only bcrypt hashes. The plain passwords are never used outside tests.
PLATFORM_PASSWORD = "TestPlatform!2026#Admin"
PLATFORM_PASSWORD_HASH = (
    "$2b$12$dzXEI1UYr9M8JxKTvxuoY.z0efHJ3Ue/U.PrpUJpnpuL8NohqK2M2"
)
CRM_ADMIN_PASSWORD = "TestCrmAdmin!2026#"
CRM_ADMIN_PASSWORD_HASH = (
    "$2b$12$QlCPQEd2R37fEQAEA11kxu5K19q6O6zBG4V5zMWiG6POGHZNOn6tO"
)


class PlatformTestBase(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        Session = sessionmaker(
            bind=self.engine, autoflush=False, autocommit=False
        )
        self.db = Session()
        fastapi_app.dependency_overrides[get_db] = lambda: self.db
        self.client = TestClient(fastapi_app)

        self.admin = SuperAdmin(
            username="platform.admin",
            email="platform.admin@example.test",
            hashed_password=PLATFORM_PASSWORD_HASH,
            full_name="Platform Admin",
            is_active=True,
            must_change_password=False,
        )
        self.db.add(self.admin)

        self.crm_admin = User(
            username="crm.admin",
            hashed_password=CRM_ADMIN_PASSWORD_HASH,
            role="ADMIN",
            department="ADMINISTRATION",
            is_active=True,
        )
        self.db.add(self.crm_admin)
        self.db.commit()
        self.db.refresh(self.admin)
        self.db.refresh(self.crm_admin)

    def tearDown(self):
        fastapi_app.dependency_overrides.pop(get_db, None)
        self.db.close()
        Base.metadata.drop_all(bind=self.engine)
        self.engine.dispose()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def login_platform(self, password=PLATFORM_PASSWORD, username=None):
        return self.client.post(
            "/api/superadmin/auth/login",
            json={
                "username": username or self.admin.username,
                "password": password,
            },
        )

    def platform_token(self, password=PLATFORM_PASSWORD):
        response = self.login_platform(password=password)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertFalse(body.get("two_factor_required"))
        return body["access_token"]

    def auth_headers(self, token):
        return {"Authorization": f"Bearer {token}"}

    def login_crm(self):
        return self.client.post(
            "/api/auth/login",
            json={
                "username": self.crm_admin.username,
                "password": CRM_ADMIN_PASSWORD,
            },
        )

    def make_company(self, tenant_id, name, slug, status=COMPANY_STATUS_ACTIVE):
        company = PlatformCompany(
            tenant_id=tenant_id,
            name=name,
            slug=slug,
            status=status,
            is_active=status == COMPANY_STATUS_ACTIVE,
            country="India",
            timezone="Asia/Kolkata",
            currency="INR",
            date_format="DD/MM/YYYY",
        )
        self.db.add(company)
        self.db.commit()
        self.db.refresh(company)
        return company


class SuperAdminAuthTests(PlatformTestBase):
    def test_login_success_me_and_audit(self):
        response = self.login_platform()
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertIn("access_token", body)
        self.assertEqual(body["user"]["username"], self.admin.username)
        self.assertFalse(body["user"]["must_change_password"])

        me = self.client.get(
            "/api/superadmin/auth/me", headers=self.auth_headers(body["access_token"])
        )
        self.assertEqual(me.status_code, 200, me.text)
        self.assertEqual(me.json()["id"], self.admin.id)
        self.assertIsNotNone(me.json()["session_id"])

        self.assertEqual(
            self.db.query(SuperAdminSession)
            .filter(SuperAdminSession.superadmin_id == self.admin.id)
            .count(),
            1,
        )
        self.assertIsNotNone(self.admin.last_login)
        self.assertEqual(
            self.db.query(SuperAdminAuditLog)
            .filter(SuperAdminAuditLog.action == "SUPERADMIN_LOGIN")
            .count(),
            1,
        )

    def test_wrong_password_and_lockout(self):
        with patch.object(settings, "SUPERADMIN_MAX_FAILED_LOGINS", 3):
            for attempt in (1, 2):
                response = self.login_platform(password="WrongPassword!123")
                self.assertEqual(response.status_code, 401, response.text)
                self.db.refresh(self.admin)
                self.assertEqual(self.admin.failed_login_attempts, attempt)
                self.assertIsNone(self.admin.locked_until)

            response = self.login_platform(password="WrongPassword!123")
            self.assertEqual(response.status_code, 401, response.text)
            self.db.refresh(self.admin)
            self.assertIsNotNone(self.admin.locked_until)
            self.assertGreater(self.admin.locked_until, datetime.utcnow())

            locked = self.login_platform()
            self.assertEqual(locked.status_code, 423, locked.text)

        attempts = (
            self.db.query(SuperAdminLoginAttempt)
            .filter(SuperAdminLoginAttempt.superadmin_id == self.admin.id)
            .all()
        )
        self.assertEqual(len(attempts), 4)
        self.assertTrue(all(not attempt.success for attempt in attempts))
        reasons = {attempt.failure_reason for attempt in attempts}
        self.assertIn("INVALID_CREDENTIALS_LOCKED", reasons)
        self.assertIn("ACCOUNT_LOCKED", reasons)

    def test_inactive_account_cannot_login(self):
        self.admin.is_active = False
        self.db.commit()
        response = self.login_platform()
        self.assertEqual(response.status_code, 403, response.text)

    def test_crm_token_is_rejected_by_superadmin_api(self):
        crm_login = self.login_crm()
        self.assertEqual(crm_login.status_code, 200, crm_login.text)
        crm_token = crm_login.json()["access_token"]

        response = self.client.get(
            "/api/superadmin/auth/me", headers=self.auth_headers(crm_token)
        )
        self.assertEqual(response.status_code, 401, response.text)
        self.assertEqual(
            self.client.get(
                "/api/superadmin/dashboard", headers=self.auth_headers(crm_token)
            ).status_code,
            401,
        )

    def test_superadmin_token_is_rejected_by_crm_api(self):
        token = self.platform_token()
        response = self.client.get(
            "/api/auth/me", headers=self.auth_headers(token)
        )
        self.assertEqual(response.status_code, 401, response.text)

    def test_tokens_use_separate_signing_keys(self):
        crm_token = self.login_crm().json()["access_token"]
        platform_token = self.platform_token()
        import jwt

        crm_payload = jwt.decode(
            crm_token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM]
        )
        self.assertNotIn("token_type", crm_payload)
        with self.assertRaises(jwt.PyJWTError):
            jwt.decode(
                crm_token, signing_key(), algorithms=[settings.ALGORITHM]
            )
        with self.assertRaises(jwt.PyJWTError):
            jwt.decode(
                platform_token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM]
            )

    def test_logout_revokes_only_current_session(self):
        first = self.platform_token()
        second = self.platform_token()

        response = self.client.post(
            "/api/superadmin/auth/logout", headers=self.auth_headers(first)
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            self.client.get(
                "/api/superadmin/auth/me", headers=self.auth_headers(first)
            ).status_code,
            401,
        )
        self.assertEqual(
            self.client.get(
                "/api/superadmin/auth/me", headers=self.auth_headers(second)
            ).status_code,
            200,
        )

    def test_session_list_and_logout_all(self):
        first = self.platform_token()
        second = self.platform_token()

        sessions = self.client.get(
            "/api/superadmin/auth/sessions", headers=self.auth_headers(first)
        )
        self.assertEqual(sessions.status_code, 200, sessions.text)
        self.assertEqual(sessions.json()["total"], 2)
        self.assertEqual(
            sum(1 for item in sessions.json()["items"] if item["is_current"]), 1
        )

        logout_all = self.client.post(
            "/api/superadmin/auth/logout-all", headers=self.auth_headers(first)
        )
        self.assertEqual(logout_all.status_code, 200, logout_all.text)
        self.assertEqual(logout_all.json()["revoked_sessions"], 2)
        for token in (first, second):
            self.assertEqual(
                self.client.get(
                    "/api/superadmin/auth/me", headers=self.auth_headers(token)
                ).status_code,
                401,
            )

    def test_cannot_revoke_another_admins_session(self):
        other = SuperAdmin(
            username="platform.other",
            email="platform.other@example.test",
            hashed_password=PLATFORM_PASSWORD_HASH,
            is_active=True,
        )
        self.db.add(other)
        self.db.commit()
        self.db.refresh(other)
        other_session = create_session(self.db, other, None)

        token = self.platform_token()
        response = self.client.delete(
            f"/api/superadmin/auth/sessions/{other_session.id}",
            headers=self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 404, response.text)
        self.db.refresh(other_session)
        self.assertIsNone(other_session.revoked_at)

    def test_expired_server_session_rejects_token(self):
        token = self.platform_token()
        session = self.db.query(SuperAdminSession).first()
        session.expires_at = datetime.utcnow() - timedelta(seconds=1)
        self.db.commit()
        response = self.client.get(
            "/api/superadmin/auth/me", headers=self.auth_headers(token)
        )
        self.assertEqual(response.status_code, 401, response.text)

    def test_deactivated_admin_rejects_existing_token(self):
        token = self.platform_token()
        self.admin.is_active = False
        self.db.commit()
        response = self.client.get(
            "/api/superadmin/auth/me", headers=self.auth_headers(token)
        )
        self.assertEqual(response.status_code, 403, response.text)

    def test_password_change_policy_and_other_session_revocation(self):
        first = self.platform_token()
        second = self.platform_token()

        weak = self.client.post(
            "/api/superadmin/auth/change-password",
            headers=self.auth_headers(first),
            json={
                "current_password": PLATFORM_PASSWORD,
                "new_password": "short",
            },
        )
        self.assertEqual(weak.status_code, 400, weak.text)

        new_password = "NewPlatform!2026#Secure"
        changed = self.client.post(
            "/api/superadmin/auth/change-password",
            headers=self.auth_headers(first),
            json={
                "current_password": PLATFORM_PASSWORD,
                "new_password": new_password,
            },
        )
        self.assertEqual(changed.status_code, 200, changed.text)

        self.assertEqual(
            self.client.get(
                "/api/superadmin/auth/me", headers=self.auth_headers(second)
            ).status_code,
            401,
        )
        self.assertEqual(
            self.client.get(
                "/api/superadmin/auth/me", headers=self.auth_headers(first)
            ).status_code,
            200,
        )
        self.assertEqual(
            self.login_platform(password=PLATFORM_PASSWORD).status_code, 401
        )
        self.assertEqual(
            self.login_platform(password=new_password).status_code, 200
        )

    def test_password_reset_flow_single_use_and_session_revocation(self):
        token = self.platform_token()
        raw_token = issue_password_reset(self.db, self.admin, "127.0.0.1")
        new_password = "ResetPlatform!2026#Strong"

        reset = self.client.post(
            "/api/superadmin/auth/reset-password",
            json={"token": raw_token, "new_password": new_password},
        )
        self.assertEqual(reset.status_code, 200, reset.text)

        self.assertEqual(
            self.client.get(
                "/api/superadmin/auth/me", headers=self.auth_headers(token)
            ).status_code,
            401,
        )
        self.assertEqual(
            self.login_platform(password=PLATFORM_PASSWORD).status_code, 401
        )
        self.assertEqual(
            self.login_platform(password=new_password).status_code, 200
        )
        self.assertEqual(
            self.client.post(
                "/api/superadmin/auth/reset-password",
                json={"token": raw_token, "new_password": new_password},
            ).status_code,
            400,
        )

    def test_password_reset_rejects_weak_password(self):
        raw_token = issue_password_reset(self.db, self.admin, "127.0.0.1")
        response = self.client.post(
            "/api/superadmin/auth/reset-password",
            json={"token": raw_token, "new_password": "weakpass"},
        )
        self.assertEqual(response.status_code, 400, response.text)

    def test_forgot_password_is_generic_and_never_leaks_token(self):
        unknown = self.client.post(
            "/api/superadmin/auth/forgot-password",
            json={"login": "nobody@example.test"},
        )
        self.assertEqual(unknown.status_code, 200, unknown.text)
        self.assertNotIn("reset_url", unknown.json())
        self.assertEqual(self.db.query(SuperAdminPasswordReset).count(), 0)

        known = self.client.post(
            "/api/superadmin/auth/forgot-password",
            json={"login": self.admin.email},
        )
        self.assertEqual(known.status_code, 200, known.text)
        self.assertNotIn("reset_url", known.json())
        self.assertNotIn("token", known.text.lower())
        self.assertEqual(self.db.query(SuperAdminPasswordReset).count(), 1)
        row = self.db.query(SuperAdminPasswordReset).first()
        self.assertNotEqual(row.token_hash, "")
        self.assertIsNone(row.used_at)

    def test_two_factor_setup_enable_login_and_disable(self):
        token = self.platform_token()
        headers = self.auth_headers(token)

        setup = self.client.post("/api/superadmin/auth/2fa/setup", headers=headers)
        self.assertEqual(setup.status_code, 200, setup.text)
        secret = setup.json()["secret"]
        self.assertIn("otpauth://totp/", setup.json()["otpauth_uri"])

        code = totp_at(secret)
        enabled = self.client.post(
            "/api/superadmin/auth/2fa/enable",
            headers=headers,
            json={"code": code},
        )
        self.assertEqual(enabled.status_code, 200, enabled.text)

        login = self.login_platform()
        self.assertEqual(login.status_code, 200, login.text)
        body = login.json()
        self.assertTrue(body["two_factor_required"])
        self.assertIsNone(body["access_token"])
        self.assertTrue(body["challenge_token"])

        # A challenge token is not an access token.
        self.assertEqual(
            self.client.get(
                "/api/superadmin/auth/me",
                headers=self.auth_headers(body["challenge_token"]),
            ).status_code,
            401,
        )

        wrong_code = "000001" if code != "000001" else "000002"
        rejected = self.client.post(
            "/api/superadmin/auth/2fa/verify",
            json={
                "challenge_token": body["challenge_token"],
                "code": wrong_code,
            },
        )
        self.assertEqual(rejected.status_code, 401, rejected.text)

        verified = self.client.post(
            "/api/superadmin/auth/2fa/verify",
            json={"challenge_token": body["challenge_token"], "code": code},
        )
        self.assertEqual(verified.status_code, 200, verified.text)
        new_token = verified.json()["access_token"]
        self.assertEqual(
            self.client.get(
                "/api/superadmin/auth/me", headers=self.auth_headers(new_token)
            ).status_code,
            200,
        )

        disabled = self.client.post(
            "/api/superadmin/auth/2fa/disable",
            headers=self.auth_headers(new_token),
            json={"password": PLATFORM_PASSWORD, "code": code},
        )
        self.assertEqual(disabled.status_code, 200, disabled.text)
        self.assertEqual(
            self.login_platform().json().get("two_factor_required"), False
        )

    def test_password_change_required_blocks_platform_data(self):
        self.admin.must_change_password = True
        self.db.commit()

        login = self.login_platform()
        self.assertEqual(login.status_code, 200, login.text)
        self.assertTrue(login.json()["user"]["must_change_password"])
        token = login.json()["access_token"]

        blocked = self.client.get(
            "/api/superadmin/dashboard", headers=self.auth_headers(token)
        )
        self.assertEqual(blocked.status_code, 403, blocked.text)

        me = self.client.get(
            "/api/superadmin/auth/me", headers=self.auth_headers(token)
        )
        self.assertEqual(me.status_code, 200, me.text)

        changed = self.client.post(
            "/api/superadmin/auth/change-password",
            headers=self.auth_headers(token),
            json={
                "current_password": PLATFORM_PASSWORD,
                "new_password": "FirstLogin!2026#Secure",
            },
        )
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(
            self.client.get(
                "/api/superadmin/dashboard", headers=self.auth_headers(token)
            ).status_code,
            200,
        )

    def test_login_history_is_own_and_contains_no_password(self):
        self.platform_token()
        self.login_platform(password="WrongPassword!123")

        response = self.client.get(
            "/api/superadmin/auth/login-history",
            headers=self.auth_headers(self.platform_token()),
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertGreaterEqual(response.json()["total"], 3)
        self.assertNotIn("password", response.text.lower())
        successes = [item["success"] for item in response.json()["items"]]
        self.assertIn(True, successes)
        self.assertIn(False, successes)

    def test_audit_details_are_sanitized(self):
        log_superadmin_action(
            self.db,
            "TEST_SANITIZE",
            actor_username="tester",
            details={
                "password": "should-not-appear",
                "nested": {"api_key": "secret", "ok": 1},
                "token": "abc",
                "safe": "visible",
            },
        )
        row = (
            self.db.query(SuperAdminAuditLog)
            .filter(SuperAdminAuditLog.action == "TEST_SANITIZE")
            .one()
        )
        payload = json.loads(row.details)
        self.assertNotIn("password", payload)
        self.assertNotIn("token", payload)
        self.assertNotIn("api_key", payload["nested"])
        self.assertEqual(payload["safe"], "visible")
        self.assertEqual(payload["nested"]["ok"], 1)

    def test_cors_allows_admin_origin_and_rejects_unknown_origin(self):
        allowed = self.client.options(
            "/api/superadmin/auth/login",
            headers={
                "Origin": "https://admin.wapluscrm.in",
                "Access-Control-Request-Method": "POST",
            },
        )
        self.assertEqual(allowed.status_code, 200, allowed.text)
        self.assertEqual(
            allowed.headers.get("access-control-allow-origin"),
            "https://admin.wapluscrm.in",
        )

        rejected = self.client.options(
            "/api/superadmin/auth/login",
            headers={
                "Origin": "https://evil.example.test",
                "Access-Control-Request-Method": "POST",
            },
        )
        self.assertNotEqual(
            rejected.headers.get("access-control-allow-origin"),
            "https://evil.example.test",
        )


class SuperAdminDashboardTests(PlatformTestBase):
    def setUp(self):
        super().setUp()
        self.active_company = self.make_company(
            "tnt_alpha", "Alpha Corp", "alpha", COMPANY_STATUS_ACTIVE
        )
        self.trial_company = self.make_company(
            "tnt_beta", "Beta Trial", "beta", COMPANY_STATUS_TRIAL
        )
        self.suspended_company = self.make_company(
            "tnt_gamma", "Gamma Corp", "gamma", COMPANY_STATUS_SUSPENDED
        )
        self.expired_company = self.make_company(
            "tnt_delta", "Delta Corp", "delta", COMPANY_STATUS_EXPIRED
        )

        self.employee = Employee(
            user_id=self.crm_admin.id,
            name="CRM Employee",
            email="crm.employee@example.test",
            username="crm.employee",
            role="ADMIN",
            department="ADMINISTRATION",
            status="ACTIVE",
        )
        inactive_user = User(
            username="crm.inactive",
            hashed_password="unused",
            role="SALES_EXECUTIVE",
            is_active=False,
        )
        self.db.add_all([self.employee, inactive_user])
        self.db.commit()

        self.lead = Lead(
            name="Dashboard Lead",
            phone="9555500001",
            source="MANUAL",
            status="NEW LEAD",
        )
        self.customer = Customer(
            company_name="Dashboard Customer",
            contact_name="Contact",
            phone="9555500002",
        )
        self.db.add_all([self.lead, self.customer])
        self.db.commit()
        self.db.refresh(self.lead)
        self.db.refresh(self.employee)

        self.quotation = Quotation(
            doc_number="QUO-TEST-0001",
            customer_name="Dashboard Customer",
            grand_total=1000.0,
        )
        self.followup = Followup(
            lead_id=self.lead.id,
            assigned_to=self.employee.id,
            followup_date=datetime.utcnow().date(),
            status="Pending",
        )
        self.call_log = CallLog(
            lead_id=self.lead.id,
            employee_id=self.employee.id,
            provider="TEST",
            provider_call_id="test-call-0001",
            from_number="9555500001",
            to_number="9555500002",
            call_status="COMPLETED",
        )
        self.db.add_all([self.quotation, self.followup, self.call_log])
        self.db.commit()

    def test_dashboard_returns_real_aggregates(self):
        token = self.platform_token()
        response = self.client.get(
            "/api/superadmin/dashboard", headers=self.auth_headers(token)
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()

        self.assertEqual(body["companies"]["total"], 4)
        self.assertEqual(body["companies"]["active"], 1)
        self.assertEqual(body["companies"]["trial"], 1)
        self.assertEqual(body["companies"]["suspended"], 1)
        self.assertEqual(body["companies"]["expired"], 1)
        self.assertEqual(body["users"]["total"], 2)
        self.assertEqual(body["users"]["active"], 1)
        self.assertEqual(body["employees"]["total"], 1)
        self.assertEqual(body["employees"]["active"], 1)
        self.assertEqual(body["crm"]["leads"], 1)
        self.assertEqual(body["crm"]["customers"], 1)
        self.assertEqual(body["crm"]["quotations"], 1)
        self.assertEqual(body["crm"]["followups"], 1)
        self.assertEqual(body["crm"]["call_logs"], 1)
        self.assertEqual(body["crm"]["excel_imports"], 0)
        # Platform billing is a first-class module; availability no longer
        # depends on legacy CRM Finance rows.
        self.assertTrue(body["billing"]["available"])
        self.assertEqual(body["billing"]["active_subscriptions"], 0)
        self.assertGreaterEqual(body["storage"]["bytes"], 0)
        self.assertEqual(len(body["recent_companies"]), 4)
        self.assertTrue(body["recent_activities"])

    def test_companies_list_search_status_and_detail(self):
        token = self.platform_token()
        headers = self.auth_headers(token)

        listing = self.client.get("/api/superadmin/companies", headers=headers)
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual(listing.json()["total"], 4)
        self.assertEqual(len(listing.json()["statuses"]), 5)

        search = self.client.get(
            "/api/superadmin/companies?search=alpha", headers=headers
        )
        self.assertEqual(search.status_code, 200, search.text)
        self.assertEqual(search.json()["total"], 1)
        self.assertEqual(search.json()["items"][0]["tenant_id"], "tnt_alpha")

        filtered = self.client.get(
            "/api/superadmin/companies?status=TRIAL", headers=headers
        )
        self.assertEqual(filtered.status_code, 200, filtered.text)
        self.assertEqual(filtered.json()["total"], 1)
        self.assertEqual(filtered.json()["items"][0]["slug"], "beta")

        bad_status = self.client.get(
            "/api/superadmin/companies?status=WHATEVER", headers=headers
        )
        self.assertEqual(bad_status.status_code, 400, bad_status.text)

        detail = self.client.get(
            f"/api/superadmin/companies/{self.active_company.id}", headers=headers
        )
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()["name"], "Alpha Corp")
        self.assertEqual(
            self.client.get(
                "/api/superadmin/companies/999999", headers=headers
            ).status_code,
            404,
        )

    def test_audit_log_listing_and_filter(self):
        token = self.platform_token()
        headers = self.auth_headers(token)

        listing = self.client.get("/api/superadmin/audit-logs", headers=headers)
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertGreaterEqual(listing.json()["total"], 1)
        self.assertTrue(
            any(
                item["action"] == "SUPERADMIN_LOGIN"
                for item in listing.json()["items"]
            )
        )

        filtered = self.client.get(
            "/api/superadmin/audit-logs?action=SUPERADMIN_LOGIN", headers=headers
        )
        self.assertEqual(filtered.status_code, 200, filtered.text)
        self.assertTrue(
            all(
                item["action"] == "SUPERADMIN_LOGIN"
                for item in filtered.json()["items"]
            )
        )

        actions = self.client.get(
            "/api/superadmin/audit-logs/actions", headers=headers
        )
        self.assertEqual(actions.status_code, 200, actions.text)
        self.assertIn("SUPERADMIN_LOGIN", actions.json()["actions"])

    def test_health_reports_database_and_storage(self):
        token = self.platform_token()
        response = self.client.get(
            "/api/superadmin/health", headers=self.auth_headers(token)
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["database"]["connected"])
        self.assertIn(body["status"], ("ok", "warning"))
        self.assertIn("storage", body)
        self.assertGreaterEqual(body["process"]["uptime_seconds"], 0)


if __name__ == "__main__":
    unittest.main()
