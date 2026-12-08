"""Company CRM login lockout and TOTP two-factor authentication tests.

Isolated in-memory SQLite. No live CRM record is read or written.
"""

import os
import sys
import unittest

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models  # noqa: F401 - registers every model on Base.metadata
from database import Base, get_db
from main import app as fastapi_app
from models.user import User
from services.auth import hash_password
from utils.totp import totp_at

PASSWORD = "TestCrm!2026#Secure"


class CrmAuthSecurityTests(unittest.TestCase):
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

        self.user = User(
            username="security.tester",
            hashed_password=hash_password(PASSWORD),
            role="ADMIN",
            department="ADMINISTRATION",
            is_active=True,
        )
        self.db.add(self.user)
        self.db.commit()
        self.db.refresh(self.user)

    def tearDown(self):
        fastapi_app.dependency_overrides.pop(get_db, None)
        self.db.close()
        Base.metadata.drop_all(bind=self.engine)
        self.engine.dispose()

    def login(self, password=PASSWORD, username=None):
        return self.client.post(
            "/api/auth/login",
            json={
                "username": username or self.user.username,
                "password": password,
            },
        )

    def test_login_sets_httponly_session_cookie(self):
        response = self.login()
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertFalse(body.get("two_factor_required"))
        self.assertTrue(body.get("access_token"))
        self.assertEqual(body["user"]["username"], self.user.username)
        cookie = response.headers.get("set-cookie", "")
        self.assertIn("crm_token=", cookie)
        self.assertIn("HttpOnly", cookie)

    def test_five_failures_lock_the_account_even_with_correct_password(self):
        for _ in range(5):
            response = self.login(password="wrong-password")
            self.assertEqual(response.status_code, 401, response.text)

        locked = self.login()
        self.assertEqual(locked.status_code, 429, locked.text)
        self.assertIn("Too many failed", locked.json()["detail"])
        self.assertIn("retry-after", {k.lower() for k in locked.headers})

    def test_two_factor_enable_login_and_recovery_code(self):
        self.assertEqual(self.login().status_code, 200)

        # Authenticated enrollment.
        status = self.client.get("/api/auth/2fa/status")
        self.assertEqual(status.status_code, 200, status.text)
        self.assertFalse(status.json()["enabled"])

        setup = self.client.post("/api/auth/2fa/setup")
        self.assertEqual(setup.status_code, 200, setup.text)
        secret = setup.json()["secret"]
        self.assertIn("otpauth://totp/", setup.json()["otpauth_uri"])

        enable = self.client.post(
            "/api/auth/2fa/enable", json={"code": totp_at(secret)}
        )
        self.assertEqual(enable.status_code, 200, enable.text)
        recovery_codes = enable.json()["recovery_codes"]
        self.assertEqual(len(recovery_codes), 10)
        self.assertRegex(recovery_codes[0], r"^[0-9A-F]{4}(-[0-9A-F]{4}){3}$")

        self.client.post("/api/auth/logout")
        self.db.expire_all()

        # Password alone no longer creates a session.
        challenge = self.login()
        self.assertEqual(challenge.status_code, 200, challenge.text)
        challenge_body = challenge.json()
        self.assertTrue(challenge_body["two_factor_required"])
        self.assertFalse(challenge_body.get("access_token"))
        self.assertTrue(challenge_body["challenge_token"])

        bad = self.client.post(
            "/api/auth/2fa/verify",
            json={
                "challenge_token": challenge_body["challenge_token"],
                "code": "000000",
            },
        )
        self.assertEqual(bad.status_code, 401, bad.text)

        good = self.client.post(
            "/api/auth/2fa/verify",
            json={
                "challenge_token": challenge_body["challenge_token"],
                "code": totp_at(secret),
            },
        )
        self.assertEqual(good.status_code, 200, good.text)
        self.assertTrue(good.json().get("access_token"))

        # A recovery code works once, then is consumed.
        self.client.post("/api/auth/logout")
        challenge_two = self.login().json()
        recovery = self.client.post(
            "/api/auth/2fa/verify",
            json={
                "challenge_token": challenge_two["challenge_token"],
                "code": recovery_codes[0],
            },
        )
        self.assertEqual(recovery.status_code, 200, recovery.text)

        self.client.post("/api/auth/logout")
        challenge_three = self.login().json()
        reused = self.client.post(
            "/api/auth/2fa/verify",
            json={
                "challenge_token": challenge_three["challenge_token"],
                "code": recovery_codes[0],
            },
        )
        self.assertEqual(reused.status_code, 401, reused.text)

    def test_disable_requires_password_and_valid_code(self):
        self.assertEqual(self.login().status_code, 200)
        setup = self.client.post("/api/auth/2fa/setup")
        secret = setup.json()["secret"]
        self.assertEqual(
            self.client.post(
                "/api/auth/2fa/enable", json={"code": totp_at(secret)}
            ).status_code,
            200,
        )

        wrong_password = self.client.post(
            "/api/auth/2fa/disable",
            json={"password": "not-the-password", "code": totp_at(secret)},
        )
        self.assertEqual(wrong_password.status_code, 401, wrong_password.text)

        disabled = self.client.post(
            "/api/auth/2fa/disable",
            json={"password": PASSWORD, "code": totp_at(secret)},
        )
        self.assertEqual(disabled.status_code, 200, disabled.text)
        self.assertFalse(
            self.client.get("/api/auth/2fa/status").json()["enabled"]
        )


if __name__ == "__main__":
    unittest.main()
