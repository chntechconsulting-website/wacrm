"""Firebase Cloud Messaging HTTP v1 sender for remote mobile-SIM calls.

Only data messages with Android high priority are sent. The Android app is
responsible for validating expiry, showing the Tap-to-Call fallback notification
when background auto-dial is blocked, and calling the backend back with
device-confirmed state changes.

The sender is deliberately injectable so unit tests never call Google.
"""

from __future__ import annotations

import base64
import json
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

import httpx
import jwt

from config import settings

logger = logging.getLogger("fcm_sender")

FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
_TOKEN_SKEW_SECONDS = 60
_INVALID_TOKEN_ERRORS = {
    "UNREGISTERED",
    "INVALID_ARGUMENT",
    "SENDER_ID_MISMATCH",
    "REGISTRATION_TOKEN_NOT_REGISTERED",
}


@dataclass
class FCMResult:
    accepted: bool
    message_id: Optional[str] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    invalid_token: bool = False
    retryable: bool = False


class BaseFCMSender:
    is_configured: bool = False

    def send_data_message(
        self,
        *,
        token: str,
        data: Dict[str, str],
        ttl_seconds: int,
        priority: str = "HIGH",
        collapse_key: Optional[str] = None,
    ) -> FCMResult:
        raise NotImplementedError


class UnconfiguredFCMSender(BaseFCMSender):
    is_configured = False

    def send_data_message(self, **_: Any) -> FCMResult:
        return FCMResult(
            accepted=False,
            error_code="FCM_NOT_CONFIGURED",
            error_message=(
                "Firebase Cloud Messaging is not configured on the server. "
                "Set FIREBASE_PROJECT_ID and FIREBASE_SERVICE_ACCOUNT_JSON/FILE."
            ),
        )


class FirebaseHttpV1Sender(BaseFCMSender):
    """Minimal Firebase HTTP v1 sender using a service-account JWT."""

    def __init__(
        self,
        *,
        project_id: str,
        credentials: Optional[Dict[str, Any]],
        token_uri: str = "https://oauth2.googleapis.com/token",
        timeout_seconds: int = 10,
        http_client: Optional[httpx.Client] = None,
    ) -> None:
        self.project_id = str(project_id or "").strip()
        self.credentials = credentials or {}
        self.token_uri = (
            str(self.credentials.get("token_uri") or token_uri).strip()
            or token_uri
        )
        self.timeout_seconds = max(1, int(timeout_seconds or 10))
        self._http_client = http_client
        self._access_token: Optional[str] = None
        self._access_token_expiry = 0.0
        self._lock = threading.Lock()

    @property
    def is_configured(self) -> bool:
        return bool(
            self.project_id
            and self.credentials.get("client_email")
            and self.credentials.get("private_key")
        )

    @classmethod
    def from_settings(cls, cfg: Any = None) -> "FirebaseHttpV1Sender":
        cfg = cfg or settings
        raw = str(getattr(cfg, "FIREBASE_SERVICE_ACCOUNT_JSON", "") or "").strip()
        file_path = str(
            getattr(cfg, "FIREBASE_SERVICE_ACCOUNT_FILE", "") or ""
        ).strip()
        credentials: Optional[Dict[str, Any]] = None
        if raw:
            try:
                if not raw.startswith("{"):
                    # Allow base64-encoded service account JSON for env storage.
                    try:
                        decoded = base64.b64decode(raw).decode("utf-8")
                        if decoded.lstrip().startswith("{"):
                            raw = decoded
                    except Exception:
                        pass
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    credentials = parsed
            except Exception as exc:
                logger.warning("Invalid FIREBASE_SERVICE_ACCOUNT_JSON: %s", exc)
        elif file_path:
            try:
                parsed = json.loads(Path(file_path).read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    credentials = parsed
            except Exception as exc:
                logger.warning(
                    "Unable to read FIREBASE_SERVICE_ACCOUNT_FILE %s: %s",
                    file_path,
                    exc,
                )
        project_id = str(
            getattr(cfg, "FIREBASE_PROJECT_ID", "")
            or (credentials or {}).get("project_id", "")
        ).strip()
        return cls(
            project_id=project_id,
            credentials=credentials,
            token_uri=str(
                getattr(
                    cfg,
                    "FIREBASE_TOKEN_URI",
                    "https://oauth2.googleapis.com/token",
                )
            ),
            timeout_seconds=int(
                getattr(cfg, "FIREBASE_HTTP_TIMEOUT_SECONDS", 10) or 10
            ),
        )

    def _get_access_token(self, client: httpx.Client) -> str:
        now = time.time()
        with self._lock:
            if self._access_token and now < self._access_token_expiry:
                return self._access_token
            iat = int(now)
            assertion_payload = {
                "iss": self.credentials["client_email"],
                "scope": FCM_SCOPE,
                "aud": self.token_uri,
                "iat": iat,
                "exp": iat + 3600,
            }
            assertion = jwt.encode(
                assertion_payload,
                self.credentials["private_key"],
                algorithm="RS256",
            )
            response = client.post(
                self.token_uri,
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": assertion,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=self.timeout_seconds,
            )
            if response.status_code >= 400:
                raise RuntimeError(
                    f"Google OAuth token request failed ({response.status_code})."
                )
            payload = response.json()
            token = str(payload.get("access_token") or "").strip()
            expires_in = int(payload.get("expires_in") or 3600)
            if not token:
                raise RuntimeError("Google OAuth response did not include an access token.")
            self._access_token = token
            self._access_token_expiry = now + max(
                expires_in - _TOKEN_SKEW_SECONDS, 30
            )
            return token

    @staticmethod
    def _error_code(response: httpx.Response) -> tuple[str, str]:
        try:
            payload = response.json()
            error = payload.get("error") or {}
            message = str(error.get("message") or response.text or "")
            status = str(error.get("status") or "").strip()
            details = error.get("details") or []
            for detail in details:
                if isinstance(detail, dict) and detail.get("errorCode"):
                    return str(detail["errorCode"]), message
            # FCM often returns a long message beginning with the canonical code.
            for candidate in _INVALID_TOKEN_ERRORS:
                if candidate in message:
                    return candidate, message
            return status or f"HTTP_{response.status_code}", message
        except Exception:
            return f"HTTP_{response.status_code}", (response.text or "")[:500]

    def send_data_message(
        self,
        *,
        token: str,
        data: Dict[str, str],
        ttl_seconds: int,
        priority: str = "HIGH",
        collapse_key: Optional[str] = None,
    ) -> FCMResult:
        if not self.is_configured:
            return FCMResult(
                accepted=False,
                error_code="FCM_NOT_CONFIGURED",
                error_message="Firebase service account is not fully configured.",
            )
        clean_token = str(token or "").strip()
        if not clean_token:
            return FCMResult(
                accepted=False,
                error_code="FCM_TOKEN_MISSING",
                error_message="Device has no FCM registration token.",
                invalid_token=True,
            )
        ttl = max(1, int(ttl_seconds or 1))
        payload_data = {str(k): str(v) for k, v in (data or {}).items() if v is not None}
        android_config: Dict[str, Any] = {
            "priority": "HIGH" if str(priority).upper() == "HIGH" else "NORMAL",
            "ttl": f"{ttl}s",
        }
        if collapse_key:
            android_config["collapse_key"] = collapse_key
        message = {
            "message": {
                "token": clean_token,
                "data": payload_data,
                "android": android_config,
            }
        }
        url = (
            f"https://fcm.googleapis.com/v1/projects/{self.project_id}"
            "/messages:send"
        )
        try:
            if self._http_client is not None:
                client = self._http_client
                access_token = self._get_access_token(client)
                response = client.post(
                    url,
                    json=message,
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Content-Type": "application/json",
                    },
                    timeout=self.timeout_seconds,
                )
            else:
                with httpx.Client(timeout=self.timeout_seconds) as client:
                    access_token = self._get_access_token(client)
                    response = client.post(
                        url,
                        json=message,
                        headers={
                            "Authorization": f"Bearer {access_token}",
                            "Content-Type": "application/json",
                        },
                        timeout=self.timeout_seconds,
                    )
        except Exception as exc:
            logger.warning("FCM send failed: %s", exc)
            return FCMResult(
                accepted=False,
                error_code="FCM_SEND_FAILED",
                error_message=f"Could not reach Firebase Cloud Messaging: {exc}",
                retryable=True,
            )

        if 200 <= response.status_code < 300:
            message_id = None
            try:
                message_id = response.json().get("name")
            except Exception:
                pass
            return FCMResult(accepted=True, message_id=message_id)

        code, message = self._error_code(response)
        invalid_codes = _INVALID_TOKEN_ERRORS | {
            "NOT_FOUND",
            "UNREGISTERED",
            "INVALID_ARGUMENT",
        }
        invalid_token = response.status_code == 404 or code in invalid_codes
        if code == "INVALID_ARGUMENT" and "token" not in message.lower():
            # INVALID_ARGUMENT can also mean a malformed payload; only treat it
            # as a dead token when FCM points at the registration token.
            invalid_token = response.status_code == 404
        retryable = response.status_code >= 500 or response.status_code == 429
        return FCMResult(
            accepted=False,
            error_code=code or f"HTTP_{response.status_code}",
            error_message=message or f"FCM returned HTTP {response.status_code}.",
            invalid_token=invalid_token,
            retryable=retryable,
        )


_override_sender: Optional[BaseFCMSender] = None


def get_fcm_sender() -> BaseFCMSender:
    """FastAPI dependency; tests can replace it with ``set_fcm_sender``."""
    if _override_sender is not None:
        return _override_sender
    sender = FirebaseHttpV1Sender.from_settings(settings)
    if sender.is_configured:
        return sender
    return UnconfiguredFCMSender()


def set_fcm_sender(sender: Optional[BaseFCMSender]) -> None:
    global _override_sender
    _override_sender = sender
