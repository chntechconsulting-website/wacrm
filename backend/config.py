from test_isolation import install_test_isolation, verify_not_live_during_tests

# Must run before Settings reads DATABASE_URL. This protects unittest discover
# runs that never import backend/tests/__init__.py.
install_test_isolation()

import os
from pydantic_settings import BaseSettings
from dotenv import load_dotenv

load_dotenv()

class Settings(BaseSettings):
    PROJECT_NAME: str = os.getenv("PROJECT_NAME", "WaCRM")
    API_V1_STR: str = os.getenv("API_V1_STR", "/api")
    SECRET_KEY: str = os.getenv("SECRET_KEY", "wa-crm-super-secret-key-change-in-production-2026")
    ALGORITHM: str = os.getenv("ALGORITHM", "HS256")
    ACCESS_TOKEN_EXPIRE_MINUTES: int = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "10080"))

    # ------------------------------------------------------------------
    # Company CRM login hardening and optional per-user 2FA
    # ------------------------------------------------------------------
    LOGIN_MAX_FAILED_ATTEMPTS: int = int(
        os.getenv("LOGIN_MAX_FAILED_ATTEMPTS", "5")
    )
    LOGIN_IP_MAX_FAILED_ATTEMPTS: int = int(
        os.getenv("LOGIN_IP_MAX_FAILED_ATTEMPTS", "20")
    )
    LOGIN_LOCKOUT_MINUTES: int = int(os.getenv("LOGIN_LOCKOUT_MINUTES", "15"))
    USER_2FA_CHALLENGE_EXPIRE_MINUTES: int = int(
        os.getenv("USER_2FA_CHALLENGE_EXPIRE_MINUTES", "5")
    )
    USER_2FA_ISSUER: str = os.getenv("USER_2FA_ISSUER", "WA!CRM")

    # Optional error monitoring. Leave empty to disable.
    SENTRY_DSN: str = os.getenv("SENTRY_DSN", "")

    # ------------------------------------------------------------------
    # SaaS platform / Super Admin portal
    # ------------------------------------------------------------------
    ENVIRONMENT: str = os.getenv("ENVIRONMENT", "development")
    # Explicit opt-in for the employee-monitoring demo data endpoint. Leave
    # false everywhere except disposable demo environments.
    ENABLE_DEMO_SEED: bool = (
        os.getenv("ENABLE_DEMO_SEED", "false").lower() == "true"
    )
    # Separate signing key so a company CRM token can never authenticate a
    # Super Admin request (and vice versa). When empty, a key is derived from
    # SECRET_KEY; production deployments must set an independent value.
    SUPERADMIN_SECRET_KEY: str = os.getenv("SUPERADMIN_SECRET_KEY", "")
    SUPERADMIN_ACCESS_TOKEN_EXPIRE_MINUTES: int = int(
        os.getenv("SUPERADMIN_ACCESS_TOKEN_EXPIRE_MINUTES", "480")
    )
    SUPERADMIN_2FA_CHALLENGE_EXPIRE_MINUTES: int = int(
        os.getenv("SUPERADMIN_2FA_CHALLENGE_EXPIRE_MINUTES", "5")
    )
    SUPERADMIN_MAX_FAILED_LOGINS: int = int(
        os.getenv("SUPERADMIN_MAX_FAILED_LOGINS", "5")
    )
    SUPERADMIN_LOCKOUT_MINUTES: int = int(
        os.getenv("SUPERADMIN_LOCKOUT_MINUTES", "15")
    )
    SUPERADMIN_RESET_TOKEN_EXPIRE_MINUTES: int = int(
        os.getenv("SUPERADMIN_RESET_TOKEN_EXPIRE_MINUTES", "30")
    )
    SUPERADMIN_2FA_ISSUER: str = os.getenv(
        "SUPERADMIN_2FA_ISSUER", "WA!CRM Platform"
    )
    # Development convenience only. Keep false in production: the reset link
    # is otherwise delivered only through the configured SMTP server (or log).
    SUPERADMIN_EXPOSE_RESET_LINK_IN_RESPONSE: bool = (
        os.getenv("SUPERADMIN_EXPOSE_RESET_LINK_IN_RESPONSE", "false").lower()
        == "true"
    )
    SUPERADMIN_BOOTSTRAP_USERNAME: str = os.getenv(
        "SUPERADMIN_BOOTSTRAP_USERNAME", "superadmin"
    )
    SUPERADMIN_BOOTSTRAP_EMAIL: str = os.getenv("SUPERADMIN_BOOTSTRAP_EMAIL", "")

    ADMIN_APP_URL: str = os.getenv(
        "ADMIN_APP_URL", "https://admin.wapluscrm.in"
    )
    CRM_APP_URL: str = os.getenv("CRM_APP_URL", "https://wapluscrm.in")
    PLATFORM_BASE_DOMAIN: str = os.getenv(
        "PLATFORM_BASE_DOMAIN", "wapluscrm.in"
    )

    # Password-reset email delivery. When SMTP is not configured the reset
    # link is written to the backend log instead (never to the browser).
    SUPERADMIN_SMTP_HOST: str = os.getenv("SUPERADMIN_SMTP_HOST", "")
    SUPERADMIN_SMTP_PORT: int = int(os.getenv("SUPERADMIN_SMTP_PORT", "587"))
    SUPERADMIN_SMTP_USERNAME: str = os.getenv("SUPERADMIN_SMTP_USERNAME", "")
    SUPERADMIN_SMTP_PASSWORD: str = os.getenv("SUPERADMIN_SMTP_PASSWORD", "")
    SUPERADMIN_SMTP_FROM_EMAIL: str = os.getenv(
        "SUPERADMIN_SMTP_FROM_EMAIL", "no-reply@wapluscrm.in"
    )
    SUPERADMIN_SMTP_FROM_NAME: str = os.getenv(
        "SUPERADMIN_SMTP_FROM_NAME", "WA!CRM Platform"
    )
    SUPERADMIN_SMTP_USE_TLS: bool = (
        os.getenv("SUPERADMIN_SMTP_USE_TLS", "true").lower() == "true"
    )
    SUPERADMIN_SMTP_USE_SSL: bool = (
        os.getenv("SUPERADMIN_SMTP_USE_SSL", "false").lower() == "true"
    )

    # Browser origins allowed to call the API. Comma-separated. The Super
    # Admin portal origin must be listed explicitly; do not use a wildcard.
    CORS_ALLOW_ORIGINS: str = os.getenv(
        "CORS_ALLOW_ORIGINS",
        (
            "https://wapluscrm.in,https://www.wapluscrm.in,"
            "https://admin.wapluscrm.in,"
            "http://localhost:5173,http://127.0.0.1:5173,"
            "http://localhost:3000,http://127.0.0.1:3000,"
            "http://localhost,http://127.0.0.1"
        ),
    )
    CORS_ALLOW_ORIGIN_REGEX: str = os.getenv(
        "CORS_ALLOW_ORIGIN_REGEX",
        r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
    )

    DATABASE_URL: str = os.getenv("DATABASE_URL", "mysql+pymysql://root:root@localhost:3306/wa_crm")

    # ------------------------------------------------------------------
    # Business Development (BD) department
    # ------------------------------------------------------------------
    # One-time provisioning allow-list for the Admin account that also owns
    # the independent BD department. Usernames are used only to create the
    # numeric-ID grant row; every runtime check uses users.id.
    # Defaults target the local BD owner account so Business Development works
    # without an extra .env entry. Deployments with a different account can
    # override either value through the environment.
    BD_SPECIAL_ADMIN_USERNAMES: str = os.getenv(
        "BD_SPECIAL_ADMIN_USERNAMES", "muthukumar,muthukumar@chnindia.com"
    )
    # Comma-separated numeric users.id values. This is the explicit
    # deployment-safe fallback when the username is not known yet.
    BD_SPECIAL_ADMIN_USER_IDS: str = os.getenv("BD_SPECIAL_ADMIN_USER_IDS", "202")

    # SaaS tenancy. Read filtering stays off during the Phase 2 -> Phase 3
    # transition; writes are still stamped with the session tenant. Turn
    # TENANT_ENFORCEMENT on only after the Phase 3 deploy and isolation tests.
    TENANT_ENFORCEMENT: bool = (
        os.getenv("TENANT_ENFORCEMENT", "false").lower() == "true"
    )
    LEGACY_TENANT_ID: str = os.getenv("LEGACY_TENANT_ID", "tnt_chn")

    # Tenant upload storage. Both values default to the current shared tree so
    # Phase 3 deployment changes nothing until the upload migration is approved.
    # TENANT_STORAGE_WRITE: "legacy" or "tenant".
    # TENANT_STORAGE_DUAL_READ: read tenants/<id>/... first, then /uploads/...
    TENANT_STORAGE_WRITE: str = os.getenv("TENANT_STORAGE_WRITE", "legacy")
    TENANT_STORAGE_DUAL_READ: bool = (
        os.getenv("TENANT_STORAGE_DUAL_READ", "false").lower() == "true"
    )

    # Meta Lead Ads Integration
    META_APP_ID: str = os.getenv("META_APP_ID", "")
    META_APP_SECRET: str = os.getenv("META_APP_SECRET", "")
    META_ACCESS_TOKEN: str = os.getenv("META_ACCESS_TOKEN", "")
    META_VERIFY_TOKEN: str = os.getenv("META_VERIFY_TOKEN", "")
    META_PAGE_ID: str = os.getenv("META_PAGE_ID", "")
    META_API_VERSION: str = os.getenv("META_API_VERSION", "v26.0")

    # WhatsApp Integration
    WHATSAPP_API_TOKEN: str = os.getenv("WHATSAPP_API_TOKEN", "")
    WHATSAPP_PHONE_NUMBER_ID: str = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
    WHATSAPP_BUSINESS_ACCOUNT_ID: str = os.getenv("WHATSAPP_BUSINESS_ACCOUNT_ID", "")

    # IVR Integration
    IVR_API_KEY: str = os.getenv("IVR_API_KEY", "")
    IVR_API_SECRET: str = os.getenv("IVR_API_SECRET", "")
    IVR_BASE_URL: str = os.getenv("IVR_BASE_URL", "")

    # ------------------------------------------------------------------
    # Call via Mobile SIM (Web -> Backend -> FCM -> Android -> Office SIM)
    # ------------------------------------------------------------------
    # Firebase HTTP v1 server credentials. Supply either the service-account
    # JSON inline (single line or base64) or a path to the JSON file. Never
    # expose these values to the browser or mobile app.
    FIREBASE_PROJECT_ID: str = os.getenv("FIREBASE_PROJECT_ID", "")
    FIREBASE_SERVICE_ACCOUNT_JSON: str = os.getenv(
        "FIREBASE_SERVICE_ACCOUNT_JSON", ""
    )
    FIREBASE_SERVICE_ACCOUNT_FILE: str = os.getenv(
        "FIREBASE_SERVICE_ACCOUNT_FILE", ""
    )
    FIREBASE_TOKEN_URI: str = os.getenv(
        "FIREBASE_TOKEN_URI", "https://oauth2.googleapis.com/token"
    )
    FIREBASE_HTTP_TIMEOUT_SECONDS: int = int(
        os.getenv("FIREBASE_HTTP_TIMEOUT_SECONDS", "10")
    )
    # A remote call request is valid only for this many seconds before the
    # device is allowed to dial. Late FCM deliveries/reconnects are rejected.
    MOBILE_CALL_REQUEST_TTL_SECONDS: int = int(
        os.getenv("MOBILE_CALL_REQUEST_TTL_SECONDS", "60")
    )
    # A device is treated as offline when no heartbeat/receipt has been seen
    # for this many seconds. Keep this comfortably larger than the mobile
    # heartbeat interval (30 seconds in the Android app).
    MOBILE_CALL_DEVICE_OFFLINE_SECONDS: int = int(
        os.getenv("MOBILE_CALL_DEVICE_OFFLINE_SECONDS", "120")
    )
    MOBILE_CALL_EXPIRY_SWEEP_SECONDS: int = int(
        os.getenv("MOBILE_CALL_EXPIRY_SWEEP_SECONDS", "5")
    )
    # Abandoned live device-call sessions older than this are closed as
    # CALL_FAILED / SESSION_EXPIRED by the expiry sweep.
    MOBILE_DEVICE_CALL_STALE_SECONDS: int = int(
        os.getenv("MOBILE_DEVICE_CALL_STALE_SECONDS", "14400")
    )
    # A live device-call session is also closed as SESSION_EXPIRED when its
    # device stops checking in (no heartbeat/receipt) for this long, even if
    # the final terminal event was lost.
    MOBILE_DEVICE_CALL_OFFLINE_EXPIRY_SECONDS: int = int(
        os.getenv("MOBILE_DEVICE_CALL_OFFLINE_EXPIRY_SECONDS", "600")
    )

    # ------------------------------------------------------------------
    # Voice Gateway + SIP/WebRTC calling (Option B)
    # ------------------------------------------------------------------
    # A GSM/VoLTE gateway (registered as an authenticated CRM device) and a
    # SIP/WebRTC PBX carry the cellular leg. The browser softphone talks SIP
    # over WSS to the PBX. Raw gateway tokens, webhook secrets and SIP
    # passwords are never returned in admin listings or stored in plaintext.
    VOICE_GATEWAY_PAIRING_CODE_TTL_SECONDS: int = int(
        os.getenv("VOICE_GATEWAY_PAIRING_CODE_TTL_SECONDS", "900")
    )
    VOICE_GATEWAY_HEARTBEAT_INTERVAL_SECONDS: int = int(
        os.getenv("VOICE_GATEWAY_HEARTBEAT_INTERVAL_SECONDS", "30")
    )
    # A gateway is treated as offline when no authenticated heartbeat/webhook
    # has been seen for this many seconds.
    VOICE_GATEWAY_OFFLINE_SECONDS: int = int(
        os.getenv("VOICE_GATEWAY_OFFLINE_SECONDS", "90")
    )
    VOICE_GATEWAY_SWEEP_SECONDS: int = int(
        os.getenv("VOICE_GATEWAY_SWEEP_SECONDS", "10")
    )
    # Signed webhook timestamps outside this window are rejected (replay guard).
    VOICE_GATEWAY_WEBHOOK_MAX_SKEW_SECONDS: int = int(
        os.getenv("VOICE_GATEWAY_WEBHOOK_MAX_SKEW_SECONDS", "300")
    )
    # A browser-created session that never reaches the gateway is cancelled
    # after this many seconds and never creates a call log.
    VOICE_GATEWAY_SESSION_START_TIMEOUT_SECONDS: int = int(
        os.getenv("VOICE_GATEWAY_SESSION_START_TIMEOUT_SECONDS", "90")
    )
    # Active gateway sessions with no terminal webhook are closed by the sweep.
    VOICE_GATEWAY_SESSION_STALE_SECONDS: int = int(
        os.getenv("VOICE_GATEWAY_SESSION_STALE_SECONDS", "14400")
    )
    # Gateway-confirmed ringing with no answer/end webhook after this long is
    # closed as NO_ANSWER so inbound/outbound ringing sessions cannot hang.
    VOICE_GATEWAY_RINGING_TIMEOUT_SECONDS: int = int(
        os.getenv("VOICE_GATEWAY_RINGING_TIMEOUT_SECONDS", "180")
    )
    # Browser softphone presence heartbeat; older presence is shown offline.
    VOICE_GATEWAY_SOFTPHONE_OFFLINE_SECONDS: int = int(
        os.getenv("VOICE_GATEWAY_SOFTPHONE_OFFLINE_SECONDS", "90")
    )
    VOICE_GATEWAY_BROWSER_HEARTBEAT_INTERVAL_SECONDS: int = int(
        os.getenv("VOICE_GATEWAY_BROWSER_HEARTBEAT_INTERVAL_SECONDS", "20")
    )
    # SIP/WebRTC endpoint. VOICE_GATEWAY_SIP_WS_URL must be wss:// in
    # non-development environments; plain ws:// is only allowed when
    # VOICE_GATEWAY_SIP_ALLOW_INSECURE_WS is explicitly enabled for local
    # development/testing.
    VOICE_GATEWAY_SIP_WS_URL: str = os.getenv("VOICE_GATEWAY_SIP_WS_URL", "")
    VOICE_GATEWAY_SIP_DOMAIN: str = os.getenv("VOICE_GATEWAY_SIP_DOMAIN", "")
    VOICE_GATEWAY_SIP_ALLOW_INSECURE_WS: bool = (
        os.getenv("VOICE_GATEWAY_SIP_ALLOW_INSECURE_WS", "false").lower()
        == "true"
    )

    # WA HRMS Channel Partner Integration (server-to-server only).
    # The API key and webhook signing secret must never reach the browser.
    WAHRMS_CHANNEL_PARTNER_BASE_URL: str = os.getenv(
        "WAHRMS_CHANNEL_PARTNER_BASE_URL",
        "https://api.wahrms.com/api/v1/integrations/channel-partners",
    )
    WAHRMS_CHANNEL_PARTNER_API_KEY: str = os.getenv(
        "WAHRMS_CHANNEL_PARTNER_API_KEY", ""
    )
    WAHRMS_CHANNEL_PARTNER_WEBHOOK_SECRET: str = os.getenv(
        "WAHRMS_CHANNEL_PARTNER_WEBHOOK_SECRET", ""
    )
    # Optional public URL used only for display in Integration Settings.
    WAHRMS_CHANNEL_PARTNER_WEBHOOK_URL: str = os.getenv(
        "WAHRMS_CHANNEL_PARTNER_WEBHOOK_URL", ""
    )
    # Recovery polling. Webhooks remain the primary update path.
    WAHRMS_CHANNEL_PARTNER_POLL_INTERVAL_SECONDS: int = int(
        os.getenv("WAHRMS_CHANNEL_PARTNER_POLL_INTERVAL_SECONDS", "300")
    )

    # WA HRMS Onboarding API (standalone integration, server-to-server only).
    # Uses an Onboarding API key (woa_...) created in Super Admin -> Onboarding
    # -> API & webhooks. Channel partner keys (wak_...) are not accepted.
    WAHRMS_ONBOARDING_BASE_URL: str = os.getenv(
        "WAHRMS_ONBOARDING_BASE_URL",
        "https://api.wahrms.com/api/v1/integrations/onboarding",
    )
    WAHRMS_ONBOARDING_API_KEY: str = os.getenv("WAHRMS_ONBOARDING_API_KEY", "")
    WAHRMS_ONBOARDING_WEBHOOK_SECRET: str = os.getenv(
        "WAHRMS_ONBOARDING_WEBHOOK_SECRET", ""
    )
    # Optional public URL used only for display in Integration Settings.
    WAHRMS_ONBOARDING_WEBHOOK_URL: str = os.getenv(
        "WAHRMS_ONBOARDING_WEBHOOK_URL", ""
    )
    # Event-log recovery polling interval (default 300; set 0 to disable).
    WAHRMS_ONBOARDING_POLL_INTERVAL_SECONDS: int = int(
        os.getenv("WAHRMS_ONBOARDING_POLL_INTERVAL_SECONDS", "300")
    )

    UPLOAD_DIR: str = "uploads"
    # Public origin used to turn stored media paths such as
    # /uploads/recordings/... into absolute URLs for the web and mobile apps.
    PUBLIC_BASE_URL: str = os.getenv("PUBLIC_BASE_URL", "https://www.wapluscrm.in")

    class Config:
        case_sensitive = True

settings = Settings()

# Defense in depth: even if some import ordered settings before isolation was
# installed, a test process must never receive a live database engine.
verify_not_live_during_tests(settings.DATABASE_URL)
