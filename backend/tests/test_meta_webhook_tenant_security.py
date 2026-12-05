"""Tenant-owned Meta webhook verification and signature checks.

Isolated in-memory SQLite tests. The Meta Graph API is never called.
"""

import hashlib
import hmac
import json
import os
import sys
import unittest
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

import models  # noqa: F401 - registers every model on Base.metadata
from database import Base, get_db
from integrations.meta.service import MetaLeadService
from integrations.meta.webhook import router as meta_webhook_router
from models.integration import IntegrationConfig


TENANT_A = "tnt_meta_a"
TENANT_B = "tnt_meta_b"
LEGACY_TENANT = "tnt_chn"
PAGE_A = "111111111111111"
PAGE_B = "222222222222222"
PAGE_CHN = "333333333333333"
SECRET_A = "meta-app-secret-a"
SECRET_B = "meta-app-secret-b"
VERIFY_A = "meta-verify-a"
VERIFY_B = "meta-verify-b"
VERIFY_CHN = "meta-verify-chn"


def sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(
        secret.encode("utf-8"), body, hashlib.sha256
    ).hexdigest()


class MetaWebhookTenantSecurityTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        Session = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)
        self.db = Session()

        self.app = FastAPI()
        self.app.include_router(meta_webhook_router, prefix="/api")

        def override_db():
            yield self.db

        self.app.dependency_overrides[get_db] = override_db
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close()
        self.app.dependency_overrides.clear()
        self.db.close()
        Base.metadata.drop_all(bind=self.engine)
        self.engine.dispose()

    def _config(
        self,
        tenant_id,
        page_id,
        *,
        app_secret=None,
        verify_token=None,
    ):
        data = {"page_id": page_id}
        if app_secret:
            data["app_secret"] = app_secret
        if verify_token:
            data["verify_token"] = verify_token
        row = IntegrationConfig(
            tenant_id=tenant_id,
            integration_type="META",
            status="CONNECTED",
            config_data=json.dumps(data),
        )
        self.db.add(row)
        self.db.commit()

    def _payload(self, *page_ids):
        entries = []
        for index, page_id in enumerate(page_ids):
            entries.append(
                {
                    "id": page_id,
                    "changes": [
                        {
                            "field": "leadgen",
                            "value": {
                                "leadgen_id": f"lead-{index + 1}",
                                "form_id": "form-1",
                                "page_id": page_id,
                            },
                        }
                    ],
                }
            )
        return {"object": "page", "entry": entries}

    def _post(self, payload, secret=None, signature=None):
        body = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if signature is None and secret is not None:
            signature = sign(body, secret)
        if signature is not None:
            headers["X-Hub-Signature-256"] = signature
        return self.client.post(
            "/api/integrations/meta/webhook", content=body, headers=headers
        )

    def test_get_accepts_each_tenants_verify_token(self):
        self._config(TENANT_A, PAGE_A, verify_token=VERIFY_A)
        self._config(TENANT_B, PAGE_B, verify_token=VERIFY_B)

        for token in (VERIFY_A, VERIFY_B):
            with self.subTest(token=token):
                response = self.client.get(
                    "/api/integrations/meta/webhook",
                    params={
                        "hub.mode": "subscribe",
                        "hub.verify_token": token,
                        "hub.challenge": "challenge-ok",
                    },
                )
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.text, "challenge-ok")

    def test_get_rejects_unknown_verify_token(self):
        self._config(TENANT_A, PAGE_A, verify_token=VERIFY_A)

        response = self.client.get(
            "/api/integrations/meta/webhook",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "not-the-token",
                "hub.challenge": "challenge",
            },
        )
        self.assertEqual(response.status_code, 403, response.text)

    def test_post_accepts_signature_from_page_owner(self):
        self._config(
            TENANT_A, PAGE_A, app_secret=SECRET_A, verify_token=VERIFY_A
        )
        self._config(
            TENANT_B, PAGE_B, app_secret=SECRET_B, verify_token=VERIFY_B
        )

        with patch.object(
            MetaLeadService,
            "process_and_save_meta_lead",
            return_value=SimpleNamespace(id=77),
        ) as process:
            response = self._post(self._payload(PAGE_A), secret=SECRET_A)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["processed_count"], 1)
        self.assertEqual(process.call_count, 1)
        self.assertEqual(process.call_args.kwargs["page_id"], PAGE_A)

    def test_post_rejects_another_tenants_signature(self):
        self._config(TENANT_A, PAGE_A, app_secret=SECRET_A)
        self._config(TENANT_B, PAGE_B, app_secret=SECRET_B)

        with patch.object(
            MetaLeadService,
            "process_and_save_meta_lead",
            return_value=SimpleNamespace(id=77),
        ) as process:
            response = self._post(self._payload(PAGE_A), secret=SECRET_B)

        self.assertEqual(response.status_code, 403, response.text)
        process.assert_not_called()

    def test_post_rejects_unknown_page(self):
        self._config(TENANT_A, PAGE_A, app_secret=SECRET_A)

        with patch.object(
            MetaLeadService,
            "process_and_save_meta_lead",
            return_value=SimpleNamespace(id=77),
        ) as process:
            response = self._post(
                self._payload("999999999999999"), secret=SECRET_A
            )

        self.assertEqual(response.status_code, 403, response.text)
        process.assert_not_called()

    def test_post_rejects_mixed_tenant_pages(self):
        self._config(TENANT_A, PAGE_A, app_secret=SECRET_A)
        self._config(TENANT_B, PAGE_B, app_secret=SECRET_B)

        with patch.object(
            MetaLeadService,
            "process_and_save_meta_lead",
            return_value=SimpleNamespace(id=77),
        ) as process:
            response = self._post(
                self._payload(PAGE_A, PAGE_B), secret=SECRET_A
            )

        self.assertEqual(response.status_code, 403, response.text)
        process.assert_not_called()

    def test_non_legacy_tenant_never_uses_legacy_env_secret(self):
        self._config(TENANT_A, PAGE_A, verify_token=VERIFY_A)

        with patch.dict(
            os.environ,
            {"META_APP_SECRET": "legacy-env-secret"},
            clear=False,
        ):
            with patch.object(
                MetaLeadService,
                "process_and_save_meta_lead",
                return_value=SimpleNamespace(id=77),
            ) as process:
                response = self._post(
                    self._payload(PAGE_A), secret="legacy-env-secret"
                )

        self.assertEqual(response.status_code, 403, response.text)
        process.assert_not_called()

    def test_legacy_tenant_can_use_legacy_env_secret(self):
        self._config(LEGACY_TENANT, PAGE_CHN, verify_token=VERIFY_CHN)

        with patch.dict(
            os.environ,
            {"META_APP_SECRET": "legacy-env-secret"},
            clear=False,
        ):
            with patch.object(
                MetaLeadService,
                "process_and_save_meta_lead",
                return_value=SimpleNamespace(id=77),
            ) as process:
                response = self._post(
                    self._payload(PAGE_CHN), secret="legacy-env-secret"
                )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["processed_count"], 1)
        process.assert_called_once()

    def test_missing_signature_is_rejected(self):
        self._config(TENANT_A, PAGE_A, app_secret=SECRET_A)

        with patch.object(
            MetaLeadService,
            "process_and_save_meta_lead",
            return_value=SimpleNamespace(id=77),
        ) as process:
            response = self._post(self._payload(PAGE_A))

        self.assertEqual(response.status_code, 403, response.text)
        process.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
