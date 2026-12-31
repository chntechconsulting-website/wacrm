"""HTTP client for the WA HRMS Onboarding API.

Base URL: https://api.wahrms.com/api/v1/integrations/onboarding
Authentication: Onboarding API key (woa_...) as ``Authorization: Bearer``.

Retry policy follows the API contract:
* GET, POST /quote and POST /{id}/payment-link/preview change nothing and may
  be retried on 429/5xx/transport errors.
* Writes are retried only on 429 (honouring Retry-After); 5xx and transport
  failures are surfaced so the operator can check the current state first.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, Optional

import httpx

from integrations.wahrms_onboarding.config import (
    CHANNEL_PARTNER_KEY_MESSAGE,
    EffectiveConfig,
)

logger = logging.getLogger("wacrm.wahrms_onboarding")


class OnboardingNotConfigured(Exception):
    pass


class OnboardingAPIError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        errors: Optional[Dict[str, Any]] = None,
        payload: Any = None,
        retry_after: Optional[float] = None,
    ):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.errors = errors
        self.payload = payload
        self.retry_after = retry_after


class OnboardingClient:
    def __init__(
        self,
        config: EffectiveConfig,
        *,
        transport: Optional[httpx.BaseTransport] = None,
        timeout: float = 25.0,
        max_retries: int = 2,
        sleep_func=time.sleep,
    ):
        if not config.configured:
            raise OnboardingNotConfigured(
                "WA HRMS Onboarding API credentials are not configured."
            )
        if config.is_channel_partner_key:
            raise OnboardingNotConfigured(CHANNEL_PARTNER_KEY_MESSAGE)
        self.config = config
        self.timeout = timeout
        self.max_retries = max_retries
        self._sleep = sleep_func
        self._client = httpx.Client(
            timeout=timeout,
            transport=transport,
            follow_redirects=False,
        )

    # -- lifecycle ---------------------------------------------------------
    def close(self):
        try:
            self._client.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    # -- request helpers ---------------------------------------------------
    def _url(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        base = self.config.base_url.rstrip("/")
        if not path or path == "/":
            return base
        return f"{base}/{path.lstrip('/')}"

    @staticmethod
    def _error_from_response(response: httpx.Response) -> OnboardingAPIError:
        payload: Any = None
        message = f"WA HRMS returned HTTP {response.status_code}."
        errors = None
        try:
            payload = response.json()
            if isinstance(payload, dict):
                message = (
                    payload.get("message")
                    or payload.get("error")
                    or payload.get("detail")
                    or message
                )
                if isinstance(payload.get("errors"), dict):
                    errors = payload["errors"]
        except Exception:
            text = (response.text or "").strip()
            if text:
                message = text[:400]
        retry_after = None
        header = response.headers.get("Retry-After")
        if header:
            try:
                retry_after = float(header)
            except ValueError:
                retry_after = None
        return OnboardingAPIError(
            str(message),
            status_code=response.status_code,
            errors=errors,
            payload=payload,
            retry_after=retry_after,
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        max_retries: Optional[int] = None,
        retry_5xx_transport: bool = True,
        rate_limit_retries: Optional[int] = None,
    ) -> Any:
        url = self._url(path)
        retries = self.max_retries if max_retries is None else max(0, int(max_retries))
        if rate_limit_retries is None:
            rate_limit_retries = retries
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Accept": "application/json",
            "User-Agent": "WaCRM-Onboarding/1.0",
        }
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        clean_params = {
            key: value for key, value in (params or {}).items() if value not in (None, "")
        }

        attempt_transient = 0
        attempt_rate_limit = 0
        while True:
            try:
                response = self._client.request(
                    method,
                    url,
                    headers=headers,
                    params=clean_params or None,
                    json=json_body,
                )
            except httpx.HTTPError as exc:
                error = OnboardingAPIError(
                    f"Could not reach WA HRMS: {exc.__class__.__name__}."
                )
                if not retry_5xx_transport or attempt_transient >= retries:
                    raise error
                delay = min(2 ** attempt_transient, 4)
                attempt_transient += 1
                self._sleep(delay)
                continue

            if 200 <= response.status_code < 300:
                if response.status_code == 204 or not response.content:
                    return {}
                try:
                    return response.json()
                except ValueError:
                    raise OnboardingAPIError(
                        "WA HRMS returned a non-JSON response.",
                        status_code=response.status_code,
                        payload=(response.text or "")[:1000],
                    )

            error = self._error_from_response(response)
            if response.status_code == 429 and attempt_rate_limit < rate_limit_retries:
                delay = error.retry_after if error.retry_after is not None else 2 ** attempt_rate_limit
                attempt_rate_limit += 1
                self._sleep(min(max(delay, 0.25), 5.0))
                continue
            if (
                response.status_code >= 500
                and retry_5xx_transport
                and attempt_transient < retries
            ):
                delay = 2 ** attempt_transient
                attempt_transient += 1
                self._sleep(min(delay, 4))
                continue
            raise error

    def get(
        self,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        max_retries: Optional[int] = None,
    ) -> Any:
        return self._request(
            "GET",
            path,
            params=params,
            max_retries=max_retries,
            retry_5xx_transport=True,
        )

    def _read_post(
        self, path: str, json_body: Optional[Dict[str, Any]] = None
    ) -> Any:
        """POST endpoint that changes nothing (quote / payment-link preview)."""
        return self._request(
            "POST",
            path,
            json_body=json_body if json_body is not None else {},
            max_retries=self.max_retries,
            retry_5xx_transport=True,
        )

    def _write(
        self,
        method: str,
        path: str,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """Write request: 429 is retried after Retry-After, 5xx/transport never."""
        body = json_body if json_body is not None else {}
        return self._request(
            method,
            path,
            json_body=body,
            max_retries=0,
            retry_5xx_transport=False,
            rate_limit_retries=2,
        )

    def _post_write(self, path: str, json_body: Optional[Dict[str, Any]] = None) -> Any:
        return self._write("POST", path, json_body)

    # -- onboardings -------------------------------------------------------
    def list_onboardings(
        self,
        *,
        stage: Optional[str] = None,
        agent: Optional[str] = None,
        search: Optional[str] = None,
        hold: Optional[bool] = None,
    ) -> Any:
        params: Dict[str, Any] = {
            "stage": stage,
            "agent": agent,
            "search": search,
        }
        if hold:
            params["hold"] = "true"
        return self.get("/", params=params)

    def quote_onboarding(self, payload: Dict[str, Any]) -> Any:
        """``POST /quote`` — price a client; nothing is saved."""
        return self._read_post("/quote", payload)

    def create_onboarding(self, payload: Dict[str, Any]) -> Any:
        """``POST /`` — create the client's onboarding (201)."""
        return self._post_write("/", payload)

    def get_onboarding(self, onboarding_id: str) -> Any:
        """``GET /{id}`` — stage, price, payment link, trial, workspace."""
        return self.get(f"/{onboarding_id}")

    def update_onboarding(self, onboarding_id: str, payload: Dict[str, Any]) -> Any:
        """``PATCH /{id}`` — edit details or price."""
        return self._write("PATCH", f"/{onboarding_id}", payload)

    def preview_payment_link(
        self, onboarding_id: str, payload: Optional[Dict[str, Any]] = None
    ) -> Any:
        """``POST /{id}/payment-link/preview`` — read scope, changes nothing."""
        return self._read_post(
            f"/{onboarding_id}/payment-link/preview", payload or {}
        )

    def send_link(
        self, onboarding_id: str, payload: Optional[Dict[str, Any]] = None
    ) -> Any:
        return self._post_write(f"/{onboarding_id}/send-link", payload or {})

    def resend_link(
        self, onboarding_id: str, payload: Optional[Dict[str, Any]] = None
    ) -> Any:
        return self._post_write(f"/{onboarding_id}/resend-link", payload or {})

    def revoke_link(self, onboarding_id: str) -> Any:
        return self._post_write(f"/{onboarding_id}/revoke-link", {})

    def update_link_expiry(self, onboarding_id: str, days: int) -> Any:
        return self._post_write(
            f"/{onboarding_id}/link-expiry", {"days": days}
        )

    def start_trial(self, onboarding_id: str) -> Any:
        return self._post_write(f"/{onboarding_id}/start-trial", {})

    def extend_trial(self, onboarding_id: str, days: int, reason: str) -> Any:
        return self._post_write(
            f"/{onboarding_id}/extend-trial",
            {"days": days, "reason": reason},
        )

    def set_hold(
        self, onboarding_id: str, on_hold: bool, reason: Optional[str] = None
    ) -> Any:
        body: Dict[str, Any] = {"onHold": bool(on_hold)}
        if reason is not None:
            body["reason"] = reason
        return self._post_write(f"/{onboarding_id}/hold", body)

    def cancel_onboarding(
        self, onboarding_id: str, reason: Optional[str] = None
    ) -> Any:
        body: Dict[str, Any] = {}
        if reason is not None:
            body["reason"] = reason
        return self._post_write(f"/{onboarding_id}/cancel", body)

    def add_note(self, onboarding_id: str, note: str, channel: str) -> Any:
        return self._post_write(
            f"/{onboarding_id}/notes", {"note": note, "channel": channel}
        )

    def send_form(self, onboarding_id: str) -> Any:
        return self._post_write(f"/{onboarding_id}/send-form", {})

    def provision(self, onboarding_id: str) -> Any:
        return self._post_write(f"/{onboarding_id}/provision", {})

    def complete(self, onboarding_id: str) -> Any:
        return self._post_write(f"/{onboarding_id}/complete", {})

    # -- settings / events -------------------------------------------------
    def get_settings(self, *, max_retries: Optional[int] = None) -> Any:
        return self.get("/settings", max_retries=max_retries)

    def update_settings(self, payload: Dict[str, Any]) -> Any:
        return self._write("PUT", "/settings", payload)

    def list_events(
        self,
        after: int = 0,
        limit: int = 100,
        event_type: Optional[str] = None,
    ) -> Any:
        capped = max(1, min(int(limit or 100), 500))
        return self.get(
            "/events",
            params={
                "after": max(0, int(after or 0)),
                "limit": capped,
                "type": event_type,
            },
        )

    def test_connection(self) -> Dict[str, Any]:
        started = time.time()
        try:
            payload = self.get_settings(max_retries=0)
            elapsed = int((time.time() - started) * 1000)
            return {
                "ok": True,
                "status_code": 200,
                "message": "Connected to WA HRMS Onboarding API.",
                "latency_ms": elapsed,
                "endpoint": "/settings",
                "response": payload,
                "tested_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
        except OnboardingAPIError as exc:
            elapsed = int((time.time() - started) * 1000)
            message = exc.message
            if exc.status_code in (401, 403):
                message = (
                    f"{message} Verify that the configured Onboarding API key "
                    "(woa_...) is valid and has the required scope (read/write); "
                    "channel partner keys (wak_...) are refused."
                )
            return {
                "ok": False,
                "status_code": exc.status_code,
                "message": message,
                "errors": exc.errors,
                "latency_ms": elapsed,
                "endpoint": "/settings",
                "tested_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
