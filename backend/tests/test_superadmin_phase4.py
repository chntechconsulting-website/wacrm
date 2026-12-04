"""Phase 4 Super Admin company onboarding, plans, subscriptions and modules.

Isolated in-memory SQLite only. No live CRM record is read or written.

Run from the repository root:
    backend\\venv\\Scripts\\python.exe -m unittest backend.tests.test_superadmin_phase4 -v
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
from models.employee import Employee
from models.platform import (
    COMPANY_STATUS_ACTIVE,
    COMPANY_STATUS_DEACTIVATED,
    COMPANY_STATUS_EXPIRED,
    COMPANY_STATUS_SUSPENDED,
    COMPANY_STATUS_TRIAL,
    PlatformCompany,
    PlatformModule,
    PlatformPlan,
    PlatformSubscription,
    SuperAdmin,
    SuperAdminAuditLog,
)
from models.user import User
from services.superadmin_auth import create_session, create_session_token

PLATFORM_PASSWORD = "TestPlatform!2026#Admin"
PLATFORM_PASSWORD_HASH = (
    "$2b$12$dzXEI1UYr9M8JxKTvxuoY.z0efHJ3Ue/U.PrpUJpnpuL8NohqK2M2"
)
CRM_PASSWORD = "CompanyAdmin!2026#"


class Phase4TestBase(unittest.TestCase):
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

        fastapi_app.dependency_overrides[get_db] = self._override_get_db
        self.client = TestClient(fastapi_app)

        self.platform_admin = SuperAdmin(
            username="platform.admin",
            email="platform.admin@example.com",
            hashed_password=PLATFORM_PASSWORD_HASH,
            full_name="Platform Admin",
            is_active=True,
            must_change_password=False,
        )
        self.db.add(self.platform_admin)
        self.db.commit()
        self.db.refresh(self.platform_admin)

        session = create_session(self.db, self.platform_admin, None)
        self.superadmin_token = create_session_token(
            self.platform_admin, session
        )
        self.superadmin_headers = {
            "Authorization": f"Bearer {self.superadmin_token}"
        }

    def tearDown(self):
        fastapi_app.dependency_overrides.pop(get_db, None)
        self.db.close()
        Base.metadata.drop_all(bind=self.engine)
        self.engine.dispose()

    def _override_get_db(self):
        db = self.Session()
        try:
            yield db
        finally:
            db.close()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def create_plan(self, **overrides):
        payload = {
            "code": "GROWTH",
            "name": "Growth",
            "description": "Growth plan",
            "status": "ACTIVE",
            "billing_cycle": "MONTHLY",
            "currency": "INR",
            "base_price": 999.0,
            "trial_days": 14,
            "max_users": 5,
            "max_leads": 50,
            "max_storage_gb": 10,
            "features": ["Leads", "Customers"],
            "module_keys": ["dashboard", "leads", "customers"],
            "is_public": True,
            "sort_order": 10,
        }
        payload.update(overrides)
        response = self.client.post(
            "/api/superadmin/plans",
            json=payload,
            headers=self.superadmin_headers,
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def onboard_company(
        self,
        *,
        name="Acme Corp",
        plan_id=None,
        username="acme.admin",
        email="acme.admin@example.com",
        password=CRM_PASSWORD,
        domain="acme.example.com",
        module_overrides=None,
        include_admin=True,
    ):
        payload = {
            "name": name,
            "legal_name": name,
            "email": email,
            "contact_person": "Acme Admin",
            "contact_number": "+919999900000",
            "address": "1 Test Street",
            "city": "Chennai",
            "state": "Tamil Nadu",
            "country": "India",
            "domain": domain,
            "timezone": "Asia/Kolkata",
            "currency": "INR",
            "date_format": "DD/MM/YYYY",
        }
        if plan_id is not None:
            payload["plan_id"] = plan_id
        if module_overrides is not None:
            payload["module_overrides"] = module_overrides
        if include_admin:
            payload["admin"] = {
                "name": "Acme Admin",
                "username": username,
                "email": email,
                "password": password,
                "phone": "+919999900000",
            }
        response = self.client.post(
            "/api/superadmin/companies",
            json=payload,
            headers=self.superadmin_headers,
        )
        return response

    def onboard_ok(self, **kwargs):
        response = self.onboard_company(**kwargs)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def crm_login(self, username, password=CRM_PASSWORD):
        return self.client.post(
            "/api/auth/login",
            json={"username": username, "password": password},
        )

    def crm_token(self, username, password=CRM_PASSWORD):
        response = self.crm_login(username, password)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["access_token"]

    def crm_headers(self, token):
        return {"Authorization": f"Bearer {token}"}

    def db_company(self, company_id):
        self.db.expire_all()
        return (
            self.db.query(PlatformCompany)
            .filter(PlatformCompany.id == company_id)
            .first()
        )

    # ------------------------------------------------------------------
    # Plans
    # ------------------------------------------------------------------
    def test_plan_crud_and_archive(self):
        plan = self.create_plan()
        self.assertEqual(plan["code"], "GROWTH")
        self.assertEqual(plan["module_keys"], ["dashboard", "leads", "customers"])
        self.assertEqual(plan["max_users"], 5)
        self.assertEqual(plan["active_subscriptions"], 0)

        listed = self.client.get(
            "/api/superadmin/plans?status=ACTIVE",
            headers=self.superadmin_headers,
        )
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.json()["total"], 1)

        updated = self.client.patch(
            f"/api/superadmin/plans/{plan['id']}",
            json={"name": "Growth Plus", "max_leads": 100, "trial_days": 21},
            headers=self.superadmin_headers,
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["name"], "Growth Plus")
        self.assertEqual(updated.json()["max_leads"], 100)
        self.assertEqual(updated.json()["trial_days"], 21)

        archived = self.client.delete(
            f"/api/superadmin/plans/{plan['id']}",
            headers=self.superadmin_headers,
        )
        self.assertEqual(archived.status_code, 200, archived.text)
        self.assertEqual(archived.json()["status"], "ARCHIVED")
        self.assertFalse(archived.json()["is_public"])

        active = self.client.get(
            "/api/superadmin/plans?status=ACTIVE",
            headers=self.superadmin_headers,
        )
        self.assertEqual(active.json()["total"], 0)

        detail = self.client.get(
            f"/api/superadmin/plans/{plan['id']}",
            headers=self.superadmin_headers,
        )
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["status"], "ARCHIVED")

    def test_plan_rejects_unknown_module_and_duplicate_code(self):
        plan = self.create_plan()
        duplicate = self.client.post(
            "/api/superadmin/plans",
            json={"code": plan["code"].lower(), "name": "Duplicate"},
            headers=self.superadmin_headers,
        )
        self.assertEqual(duplicate.status_code, 409, duplicate.text)

        invalid = self.client.post(
            "/api/superadmin/plans",
            json={
                "code": "BADMODULE",
                "name": "Bad Module",
                "module_keys": ["not_a_real_module"],
            },
            headers=self.superadmin_headers,
        )
        self.assertEqual(invalid.status_code, 400, invalid.text)
        self.assertIn("Unknown module key", invalid.json()["detail"])

    def test_module_catalog_includes_system_and_custom_modules(self):
        self.db.add(
            PlatformModule(
                key="custom_reports",
                name="Custom Reports",
                category="Analytics",
                is_active=True,
                sort_order=500,
            )
        )
        self.db.commit()

        response = self.client.get(
            "/api/superadmin/modules", headers=self.superadmin_headers
        )
        self.assertEqual(response.status_code, 200, response.text)
        keys = {item["key"] for item in response.json()["items"]}
        self.assertIn("leads", keys)
        self.assertIn("dashboard", keys)
        self.assertIn("custom_reports", keys)

        plan = self.create_plan(
            code="CUSTOM",
            name="Custom Plan",
            module_keys=["dashboard", "custom_reports"],
        )
        self.assertEqual(plan["module_keys"], ["dashboard", "custom_reports"])

    # ------------------------------------------------------------------
    # Company onboarding
    # ------------------------------------------------------------------
    def test_company_onboarding_creates_tenant_admin_and_trial(self):
        plan = self.create_plan()
        response = self.onboard_company(plan_id=plan["id"])
        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()

        company = body["company"]
        self.assertTrue(company["tenant_id"].startswith("tnt_"))
        self.assertEqual(company["status"], COMPANY_STATUS_TRIAL)
        self.assertEqual(company["plan_id"], plan["id"])
        self.assertEqual(company["plan_name"], "Growth")
        self.assertEqual(company["user_count"], 1)
        self.assertEqual(body["subscription"]["status"], "TRIAL")
        self.assertEqual(body["admin"]["username"], "acme.admin")
        self.assertIsNone(body["admin"]["initial_password"])

        modules = {item["key"]: item for item in body["modules"]["items"]}
        self.assertTrue(modules["leads"]["enabled"])
        self.assertTrue(modules["customers"]["enabled"])
        self.assertFalse(modules["payments"]["enabled"])
        self.assertEqual(modules["payments"]["source"], "PLAN")

        self.db.expire_all()
        user = (
            self.db.query(User)
            .filter(User.username == "acme.admin")
            .first()
        )
        employee = (
            self.db.query(Employee)
            .filter(Employee.user_id == user.id)
            .first()
        )
        self.assertIsNotNone(user)
        self.assertIsNotNone(employee)
        self.assertEqual(user.tenant_id, company["tenant_id"])
        self.assertEqual(employee.tenant_id, company["tenant_id"])
        self.assertEqual(user.role, "ADMIN")
        self.assertEqual(employee.email, "acme.admin@example.com")

        detail = self.client.get(
            f"/api/superadmin/companies/{company['id']}",
            headers=self.superadmin_headers,
        )
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()["user_count"], 1)
        self.assertEqual(detail.json()["plan_code"], "GROWTH")

        subscription = self.client.get(
            f"/api/superadmin/companies/{company['id']}/subscription",
            headers=self.superadmin_headers,
        )
        self.assertEqual(subscription.status_code, 200, subscription.text)
        self.assertEqual(
            subscription.json()["subscription"]["status"], "TRIAL"
        )

        audit = (
            self.db.query(SuperAdminAuditLog)
            .filter(SuperAdminAuditLog.action == "COMPANY_CREATE")
            .first()
        )
        self.assertIsNotNone(audit)
        self.assertNotIn(CRM_PASSWORD, audit.details or "")

    def test_generated_admin_password_is_returned_once_and_works(self):
        plan = self.create_plan(trial_days=0)
        payload = {
            "name": "No Password Corp",
            "email": "owner@example.com",
            "domain": "nopassword.example.com",
            "plan_id": plan["id"],
            "admin": {
                "name": "Owner",
                "username": "owner.admin",
                "email": "owner@example.com",
            },
        }
        response = self.client.post(
            "/api/superadmin/companies",
            json=payload,
            headers=self.superadmin_headers,
        )
        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        self.assertEqual(body["company"]["status"], COMPANY_STATUS_ACTIVE)
        self.assertEqual(body["subscription"]["status"], "ACTIVE")
        initial_password = body["admin"]["initial_password"]
        self.assertIsNotNone(initial_password)
        self.assertGreaterEqual(len(initial_password), 12)

        login = self.crm_login("owner.admin", initial_password)
        self.assertEqual(login.status_code, 200, login.text)

        self.db.expire_all()
        audit = (
            self.db.query(SuperAdminAuditLog)
            .filter(SuperAdminAuditLog.action == "COMPANY_CREATE")
            .first()
        )
        self.assertNotIn(initial_password, audit.details or "")

    def test_company_without_plan_or_admin_keeps_unrestricted_modules(self):
        response = self.onboard_company(
            name="Standalone Co",
            domain="standalone.example.com",
            include_admin=False,
        )
        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        self.assertEqual(body["company"]["status"], COMPANY_STATUS_ACTIVE)
        self.assertIsNone(body["subscription"])
        self.assertFalse(body["modules"]["restricted"])
        self.assertTrue(
            all(item["enabled"] for item in body["modules"]["items"])
        )
        self.assertTrue(
            all(
                item["source"] == "UNRESTRICTED"
                for item in body["modules"]["items"]
            )
        )

    def test_company_rejects_duplicate_admin_and_domain(self):
        first = self.onboard_ok()
        duplicate_admin = self.onboard_company(
            name="Second Co",
            domain="second.example.com",
            username="acme.admin",
            email="second.admin@example.com",
        )
        self.assertEqual(duplicate_admin.status_code, 409, duplicate_admin.text)

        duplicate_domain = self.onboard_company(
            name="Third Co",
            domain=first["company"]["domain"],
            username="third.admin",
            email="third.admin@example.com",
        )
        self.assertEqual(duplicate_domain.status_code, 409, duplicate_domain.text)

        self.db.expire_all()
        self.assertEqual(self.db.query(PlatformCompany).count(), 1)

    def test_company_update_and_soft_deactivation_keep_data(self):
        body = self.onboard_ok()
        company_id = body["company"]["id"]

        updated = self.client.patch(
            f"/api/superadmin/companies/{company_id}",
            json={"name": "Acme Renamed", "city": "Bengaluru"},
            headers=self.superadmin_headers,
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["name"], "Acme Renamed")
        self.assertEqual(updated.json()["city"], "Bengaluru")

        deactivated = self.client.delete(
            f"/api/superadmin/companies/{company_id}",
            headers=self.superadmin_headers,
        )
        self.assertEqual(deactivated.status_code, 200, deactivated.text)
        self.assertEqual(
            deactivated.json()["status"], COMPANY_STATUS_DEACTIVATED
        )
        self.assertFalse(deactivated.json()["is_active"])

        login = self.crm_login("acme.admin")
        self.assertEqual(login.status_code, 403, login.text)

        self.db.expire_all()
        self.assertEqual(self.db.query(User).count(), 1)
        self.assertEqual(self.db.query(Employee).count(), 1)
        company = self.db_company(company_id)
        self.assertEqual(company.status, COMPANY_STATUS_DEACTIVATED)

    # ------------------------------------------------------------------
    # Module gates and overrides
    # ------------------------------------------------------------------
    def test_company_admin_login_and_plan_module_gate(self):
        plan = self.create_plan(
            module_keys=["dashboard", "leads"], max_users=2, max_leads=2
        )
        body = self.onboard_ok(plan_id=plan["id"])
        token = self.crm_token("acme.admin")
        headers = self.crm_headers(token)

        me = self.client.get("/api/auth/me", headers=headers)
        self.assertEqual(me.status_code, 200, me.text)
        permissions = me.json()["permissions"]
        self.assertTrue(permissions["leads"]["has_access"])
        self.assertFalse(permissions["customers"]["has_access"])
        self.assertFalse(permissions["payments"]["has_access"])

        blocked = self.client.get("/api/customers", headers=headers)
        self.assertEqual(blocked.status_code, 403, blocked.text)
        self.assertIn("not enabled", blocked.json()["detail"])

        allowed = self.client.get("/api/leads", headers=headers)
        self.assertEqual(allowed.status_code, 200, allowed.text)

        platform = self.client.get(
            "/api/superadmin/companies", headers=headers
        )
        self.assertEqual(platform.status_code, 401, platform.text)

        self.assertEqual(body["company"]["id"], body["company"]["id"])

    def test_company_module_overrides_disable_restore_and_preserve(self):
        plan = self.create_plan(
            module_keys=["dashboard", "leads", "customers"]
        )
        body = self.onboard_ok(plan_id=plan["id"])
        company_id = body["company"]["id"]
        token = self.crm_token("acme.admin")
        headers = self.crm_headers(token)

        self.assertEqual(
            self.client.get("/api/leads", headers=headers).status_code, 200
        )
        self.assertEqual(
            self.client.get("/api/customers", headers=headers).status_code, 200
        )

        replaced = self.client.put(
            f"/api/superadmin/companies/{company_id}/modules",
            json={
                "modules": [
                    {"module_key": "customers", "is_enabled": False},
                    {"module_key": "leads", "is_enabled": True},
                ]
            },
            headers=self.superadmin_headers,
        )
        self.assertEqual(replaced.status_code, 200, replaced.text)
        items = {item["key"]: item for item in replaced.json()["items"]}
        self.assertFalse(items["customers"]["enabled"])
        self.assertEqual(items["customers"]["source"], "OVERRIDE")
        self.assertTrue(items["leads"]["enabled"])
        self.assertEqual(items["leads"]["source"], "OVERRIDE")

        self.assertEqual(
            self.client.get("/api/customers", headers=headers).status_code, 403
        )
        self.assertEqual(
            self.client.get("/api/leads", headers=headers).status_code, 200
        )

        # Toggling one module must not delete the other explicit override.
        toggled = self.client.patch(
            f"/api/superadmin/companies/{company_id}/modules/leads",
            json={"is_enabled": False},
            headers=self.superadmin_headers,
        )
        self.assertEqual(toggled.status_code, 200, toggled.text)
        items = {item["key"]: item for item in toggled.json()["items"]}
        self.assertFalse(items["leads"]["enabled"])
        self.assertFalse(items["customers"]["enabled"])
        self.assertEqual(
            self.client.get("/api/leads", headers=headers).status_code, 403
        )

        restored = self.client.patch(
            f"/api/superadmin/companies/{company_id}/modules/leads",
            json={"is_enabled": True},
            headers=self.superadmin_headers,
        )
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertEqual(
            self.client.get("/api/leads", headers=headers).status_code, 200
        )

        reset = self.client.delete(
            f"/api/superadmin/companies/{company_id}/modules/customers",
            headers=self.superadmin_headers,
        )
        self.assertEqual(reset.status_code, 200, reset.text)
        items = {item["key"]: item for item in reset.json()["items"]}
        self.assertTrue(items["customers"]["enabled"])
        self.assertEqual(items["customers"]["source"], "PLAN")
        self.assertIsNone(items["customers"]["override"])
        self.assertEqual(
            self.client.get("/api/customers", headers=headers).status_code, 200
        )

        missing = self.client.delete(
            f"/api/superadmin/companies/{company_id}/modules/customers",
            headers=self.superadmin_headers,
        )
        self.assertEqual(missing.status_code, 404, missing.text)

    # ------------------------------------------------------------------
    # Plan limits
    # ------------------------------------------------------------------
    def test_user_limit_enforced_and_lifted_by_plan_update(self):
        plan = self.create_plan(
            module_keys=["dashboard", "users", "leads"], max_users=1
        )
        body = self.onboard_ok(plan_id=plan["id"])
        company_id = body["company"]["id"]
        token = self.crm_token("acme.admin")
        headers = self.crm_headers(token)

        payload = {
            "name": "Second Admin",
            "username": "second.admin",
            "email": "second.admin@example.com",
            "password": CRM_PASSWORD,
            "department": "ADMIN",
            "role": "ADMIN",
            "status": "ACTIVE",
        }
        blocked = self.client.post("/api/users", json=payload, headers=headers)
        self.assertEqual(blocked.status_code, 402, blocked.text)
        self.assertIn("User limit reached", blocked.json()["detail"])

        updated = self.client.patch(
            f"/api/superadmin/plans/{plan['id']}",
            json={"max_users": 2},
            headers=self.superadmin_headers,
        )
        self.assertEqual(updated.status_code, 200, updated.text)

        allowed = self.client.post("/api/users", json=payload, headers=headers)
        self.assertEqual(allowed.status_code, 201, allowed.text)
        self.assertEqual(allowed.json()["username"], "second.admin")

        self.db.expire_all()
        company = self.db_company(company_id)
        second = (
            self.db.query(User)
            .filter(User.username == "second.admin")
            .first()
        )
        self.assertEqual(second.tenant_id, company.tenant_id)

    def test_lead_limit_enforced_and_lifted_by_plan_update(self):
        plan = self.create_plan(
            module_keys=["dashboard", "leads"], max_leads=0, max_users=5
        )
        self.onboard_ok(plan_id=plan["id"])
        token = self.crm_token("acme.admin")
        headers = self.crm_headers(token)

        payload = {
            "name": "Quota Lead",
            "phone": "+919999900123",
            "source": "Manual",
        }
        blocked = self.client.post("/api/leads", json=payload, headers=headers)
        self.assertEqual(blocked.status_code, 402, blocked.text)
        self.assertIn("Lead limit reached", blocked.json()["detail"])

        updated = self.client.patch(
            f"/api/superadmin/plans/{plan['id']}",
            json={"max_leads": 1},
            headers=self.superadmin_headers,
        )
        self.assertEqual(updated.status_code, 200, updated.text)

        allowed = self.client.post("/api/leads", json=payload, headers=headers)
        self.assertEqual(allowed.status_code, 201, allowed.text)

        second = self.client.post(
            "/api/leads",
            json={
                "name": "Second Lead",
                "phone": "+919999900124",
                "source": "Manual",
            },
            headers=headers,
        )
        self.assertEqual(second.status_code, 402, second.text)

    # ------------------------------------------------------------------
    # Company status and subscription lifecycle
    # ------------------------------------------------------------------
    def test_suspend_blocks_login_and_existing_token_until_reactivated(self):
        plan = self.create_plan(trial_days=0, module_keys=["dashboard", "leads"])
        body = self.onboard_ok(plan_id=plan["id"])
        company_id = body["company"]["id"]
        token = self.crm_token("acme.admin")
        headers = self.crm_headers(token)
        self.assertEqual(
            self.client.get("/api/leads", headers=headers).status_code, 200
        )

        suspended = self.client.post(
            f"/api/superadmin/companies/{company_id}/status",
            json={"status": "SUSPENDED", "reason": "Non-payment"},
            headers=self.superadmin_headers,
        )
        self.assertEqual(suspended.status_code, 200, suspended.text)
        self.assertEqual(suspended.json()["status"], COMPANY_STATUS_SUSPENDED)
        self.assertFalse(suspended.json()["is_active"])

        login = self.crm_login("acme.admin")
        self.assertEqual(login.status_code, 403, login.text)
        blocked = self.client.get("/api/leads", headers=headers)
        self.assertEqual(blocked.status_code, 403, blocked.text)

        activated = self.client.post(
            f"/api/superadmin/companies/{company_id}/status",
            json={"status": "ACTIVE"},
            headers=self.superadmin_headers,
        )
        self.assertEqual(activated.status_code, 200, activated.text)
        self.assertEqual(activated.json()["status"], COMPANY_STATUS_ACTIVE)
        self.assertEqual(self.crm_login("acme.admin").status_code, 200)
        self.assertEqual(
            self.client.get("/api/leads", headers=headers).status_code, 200
        )

    def test_subscription_create_update_cancel_and_company_sync(self):
        company = self.onboard_ok(
            name="Subscription Co",
            domain="subscription.example.com",
            include_admin=False,
        )["company"]
        plan = self.create_plan(
            code="STARTER",
            name="Starter",
            trial_days=0,
            module_keys=["dashboard", "leads"],
        )

        created = self.client.post(
            "/api/superadmin/subscriptions",
            json={"company_id": company["id"], "plan_id": plan["id"]},
            headers=self.superadmin_headers,
        )
        self.assertEqual(created.status_code, 201, created.text)
        subscription = created.json()
        self.assertEqual(subscription["status"], "ACTIVE")
        self.assertTrue(subscription["subscription_number"].startswith("SUB-"))
        self.assertEqual(subscription["company_id"], company["id"])
        self.assertEqual(subscription["plan_id"], plan["id"])

        self.db.expire_all()
        self.assertEqual(
            self.db_company(company["id"]).status, COMPANY_STATUS_ACTIVE
        )

        duplicate = self.client.post(
            "/api/superadmin/subscriptions",
            json={"company_id": company["id"], "plan_id": plan["id"]},
            headers=self.superadmin_headers,
        )
        self.assertEqual(duplicate.status_code, 409, duplicate.text)

        listed = self.client.get(
            f"/api/superadmin/subscriptions?company_id={company['id']}",
            headers=self.superadmin_headers,
        )
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.json()["total"], 1)

        suspended = self.client.patch(
            f"/api/superadmin/subscriptions/{subscription['id']}",
            json={"status": "SUSPENDED"},
            headers=self.superadmin_headers,
        )
        self.assertEqual(suspended.status_code, 200, suspended.text)
        self.db.expire_all()
        self.assertEqual(
            self.db_company(company["id"]).status, COMPANY_STATUS_SUSPENDED
        )

        reactivated = self.client.patch(
            f"/api/superadmin/subscriptions/{subscription['id']}",
            json={"status": "ACTIVE"},
            headers=self.superadmin_headers,
        )
        self.assertEqual(reactivated.status_code, 200, reactivated.text)
        self.db.expire_all()
        self.assertEqual(
            self.db_company(company["id"]).status, COMPANY_STATUS_ACTIVE
        )

        cancelled = self.client.post(
            f"/api/superadmin/subscriptions/{subscription['id']}/cancel",
            json={"reason": "Customer churn"},
            headers=self.superadmin_headers,
        )
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual(cancelled.json()["status"], "CANCELLED")
        self.assertIsNotNone(cancelled.json()["cancelled_at"])
        self.assertIn("Customer churn", cancelled.json()["notes"])
        self.db.expire_all()
        self.assertEqual(
            self.db_company(company["id"]).status, COMPANY_STATUS_EXPIRED
        )

        plan_detail = self.client.get(
            f"/api/superadmin/plans/{plan['id']}",
            headers=self.superadmin_headers,
        )
        self.assertEqual(plan_detail.status_code, 200)
        self.assertEqual(plan_detail.json()["active_subscriptions"], 0)

    def test_dashboard_summary_plan_filter_and_company_quota_fields(self):
        plan = self.create_plan(
            code="DASH",
            name="Dashboard Plan",
            base_price=1200.0,
            trial_days=0,
            max_users=5,
            max_leads=50,
        )
        body = self.onboard_ok(
            name="Dashboard Co",
            domain="dashboard.example.com",
            plan_id=plan["id"],
            username="dashboard.admin",
            email="dashboard.admin@example.com",
        )
        company = body["company"]
        self.assertEqual(company["plan_id"], plan["id"])
        self.assertEqual(company["max_users"], 5)
        self.assertEqual(company["max_leads"], 50)
        self.assertEqual(company["user_count"], 1)

        summary = self.client.get(
            "/api/superadmin/subscriptions/summary",
            headers=self.superadmin_headers,
        )
        self.assertEqual(summary.status_code, 200, summary.text)
        metrics = summary.json()
        self.assertEqual(metrics["active"], 1)
        self.assertEqual(metrics["mrr"], 1200.0)
        self.assertEqual(metrics["arr"], 14400.0)
        self.assertTrue(metrics["amounts_configured"])

        dashboard = self.client.get(
            "/api/superadmin/dashboard",
            headers=self.superadmin_headers,
        )
        self.assertEqual(dashboard.status_code, 200, dashboard.text)
        payload = dashboard.json()
        self.assertEqual(payload["companies"]["total"], 1)
        self.assertEqual(payload["companies"]["active"], 1)
        self.assertEqual(payload["subscriptions"]["active"], 1)
        self.assertEqual(payload["subscriptions"]["mrr"], 1200.0)
        # The platform billing module is always available now; invoices and
        # payments are stored in their own tables.
        self.assertTrue(payload["billing"]["available"])
        self.assertEqual(len(payload["recent_companies"]), 1)
        recent = payload["recent_companies"][0]
        self.assertEqual(recent["name"], "Dashboard Co")
        self.assertEqual(recent["plan_name"], "Dashboard Plan")
        self.assertEqual(recent["subscription_status"], "ACTIVE")
        self.assertEqual(recent["email"], "dashboard.admin@example.com")
        self.assertEqual(recent["contact_person"], "Acme Admin")

        filtered = self.client.get(
            f"/api/superadmin/companies?plan_id={plan['id']}",
            headers=self.superadmin_headers,
        )
        self.assertEqual(filtered.status_code, 200, filtered.text)
        self.assertEqual(filtered.json()["total"], 1)

        empty = self.client.get(
            "/api/superadmin/companies?plan_id=99999",
            headers=self.superadmin_headers,
        )
        self.assertEqual(empty.status_code, 200, empty.text)
        self.assertEqual(empty.json()["total"], 0)

    def test_subscription_summary_normalizes_yearly_and_ignores_missing_amounts(self):
        monthly_plan = self.create_plan(
            code="MONTHLY",
            name="Monthly Plan",
            base_price=1200.0,
            trial_days=0,
        )
        yearly_plan = self.create_plan(
            code="YEARLY",
            name="Yearly Plan",
            base_price=1200.0,
            billing_cycle="YEARLY",
            trial_days=0,
        )
        free_plan = self.create_plan(
            code="FREE",
            name="Free Plan",
            base_price=None,
            trial_days=0,
        )

        monthly = self.onboard_ok(
            name="Monthly Co",
            domain="monthly.example.com",
            plan_id=monthly_plan["id"],
            username="monthly.admin",
            email="monthly.admin@example.com",
        )
        self.onboard_ok(
            name="Yearly Co",
            domain="yearly.example.com",
            plan_id=yearly_plan["id"],
            username="yearly.admin",
            email="yearly.admin@example.com",
        )
        self.onboard_ok(
            name="Free Co",
            domain="free.example.com",
            plan_id=free_plan["id"],
            username="free.admin",
            email="free.admin@example.com",
        )

        summary = self.client.get(
            "/api/superadmin/subscriptions/summary",
            headers=self.superadmin_headers,
        )
        self.assertEqual(summary.status_code, 200, summary.text)
        metrics = summary.json()
        self.assertEqual(metrics["active"], 3)
        self.assertEqual(metrics["mrr"], 1300.0)
        self.assertEqual(metrics["arr"], 15600.0)
        self.assertTrue(metrics["amounts_configured"])

        cancelled = self.client.post(
            f"/api/superadmin/subscriptions/{monthly['subscription']['id']}/cancel",
            json={"reason": "Downgrade"},
            headers=self.superadmin_headers,
        )
        self.assertEqual(cancelled.status_code, 200, cancelled.text)

        after_cancel = self.client.get(
            "/api/superadmin/subscriptions/summary",
            headers=self.superadmin_headers,
        )
        self.assertEqual(after_cancel.status_code, 200, after_cancel.text)
        after_metrics = after_cancel.json()
        self.assertEqual(after_metrics["active"], 2)
        self.assertEqual(after_metrics["cancelled"], 1)
        self.assertEqual(after_metrics["mrr"], 100.0)
        self.assertEqual(after_metrics["arr"], 1200.0)

    def test_company_module_update_rejects_unknown_module(self):
        body = self.onboard_ok()
        company_id = body["company"]["id"]
        response = self.client.put(
            f"/api/superadmin/companies/{company_id}/modules",
            json={"modules": [{"module_key": "bogus", "is_enabled": True}]},
            headers=self.superadmin_headers,
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("Unknown module key", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
