# Mobile SIM Calling with Computer Audio — Final Feasibility, Implementation, and Verification Report

**Route:** Option B — GSM/VoLTE Voice Gateway + SIP/WebRTC browser softphone
**Date:** 2026-12-26
**Scope:** WA CRM React web app, FastAPI backend, MySQL database schema/migration, and the browser audio bridge. The existing Android Flutter/Kotlin app and the existing DooCTI path are preserved unchanged.
**Status:** **Implemented locally and uncommitted.** Backend, migration, tests, and frontend integration are complete in the working tree. Local automated tests, the frontend production build, and a mocked-browser smoke test passed. **Live SIP registration, live gateway pairing/heartbeat, real cellular calls, and real browser two-way audio have NOT been verified** because no GSM/VoLTE gateway, FreeSWITCH/Asterisk SIP environment, second test phone, or staged CRM login is available in this environment. No production system was contacted or changed; no paid service or hardware was purchased; nothing was staged, committed, pushed, or deployed.

---

## 1. Executive summary

The requested feature is **web-controlled mobile-SIM calling with two-way call audio on the computer**. The existing WA CRM already sends dial/answer/end commands to an employee's Android phone (Office SIM), but it cannot carry cellular call audio to the browser.

Three feasibility findings drove the final design:

1. **Android call-audio capture is not feasible** with supported third-party APIs. `VOICE_CALL`/`VOICE_UPLINK`/`VOICE_DOWNLINK` capture requires the privileged `CAPTURE_AUDIO_OUTPUT` permission reserved for system components. Rooting and privileged/system-app bypasses are prohibited.
2. **A direct Windows HFP Hands-Free companion is not feasible** with supported public APIs. `PhoneLineTransportDevice` is behind the restricted `phoneLineTransportManagement` capability and gated by the OS; public WinRT Bluetooth APIs expose no HFP Hands-Free/SCO audio path for third-party apps; kernel bypass or UI automation is unsupported and prohibited.
3. **Microsoft Phone Link was rejected as a product route** (requires a Microsoft account, provides no programmatic call/audio control, and cannot be used as an integrated bridge). `com.microsoft.appmanager` (Link to Windows) was uninstalled and Phone Link was closed. This route is closed.

**Option B was therefore implemented:** the browser becomes a real SIP/WebRTC softphone using **SIP.js 0.21.2**. The call path is:

```
Browser softphone (React, WebRTC, Opus/SRTP)
    ⇄ WSS SIP + DTLS-SRTP media ⇄
FreeSWITCH / Asterisk (customer-supplied SIP/WebRTC server)
    ⇄ SIP trunk / dialplan ⇄
GSM/VoLTE Voice Gateway channel (configured SIM)
    ⇄ cellular voice ⇄
Customer phone
```

The **gateway SIM** carries the cellular call, so the customer sees the configured gateway SIM number — never a virtual/DooCTI number. Only the configured gateway channel and its SIM phone/ICCID are accepted. The browser receives microphone audio from `getUserMedia` and plays remote audio through a hidden `<audio>` element (with a manual "Enable audio playback" action if autoplay is blocked). Call state, duration, and recording status are never invented by the browser: **call lifecycle is authoritative from the gateway's signed webhooks**, while browser/SIP observations are stored as non-authoritative evidence.

### What passed locally (actual results)

| Check | Result |
| --- | --- |
| New Voice Gateway backend test suite (`tests.test_voice_gateway_calls`) | **15 tests passed** (`Ran 15 tests in 15.351s`, `OK`) |
| Existing backend regression batch (10 modules: Mobile SIM, recordings, dedupe, attempts, Office SIM, recording mapping, DooCTI integration/ownership/activity, call-log date filter) | **251 tests passed** (`Ran 251 tests in 30.904s`, `OK`) |
| Frontend production build (`npm run build`, Vite 8.4.1) | **Passed** (`✓ 2378 modules transformed`, built in 3.20s; only pre-existing Vite `__dirname` config warning and chunk-size warnings) |
| Mocked-browser Playwright/Chromium smoke test of the real `MobileSimCallWidget` | **Passed** with zero page/console errors; verified chooser, setup view, gating, mocked WS live status, cancel flow, and WS context refresh |
| `npm run lint` | **Not verifiable locally** — blocked before linting by Windows Application Control on the `oxlint` native binding (`@oxlint/binding-win32-x64-msvc/...node`: "An Application Control policy has blocked this file") |
| Frontend unit/component test script | **None exists** in `frontend/package.json`; no test runner script was added |
| Live SIP/PBX/gateway/audio call | **Not executed** — blocked by missing external hardware/services/account/staging |

**Bottom line:** The Option B software path is implemented in the CRM repository behind the existing authentication, ownership, and WebSocket infrastructure with additive database changes only. It is ready for staging integration work, but **must not be described as live-verified** until it passes the live validation checklist in section 9.1 with a real gateway, PBX, SIM, second phone, headset, and authenticated CRM session.

---

## 2. Feasibility conclusions retained

| Approach | PC two-way cellular audio with supported APIs? | CRM web control | Verdict |
| --- | --- | --- | --- |
| Android app captures/streams cellular audio to browser | **No** — voice-call capture requires privileged `CAPTURE_AUDIO_OUTPUT`; no public third-party API | Existing Android flow | Rejected |
| Direct Windows HFP Hands-Free companion (custom desktop app as Bluetooth headset) | **No** — HFP Hands-Free/SCO audio not exposed through supported Windows public APIs; `PhoneLineTransportDevice` is restricted and OS-gated; kernel bypass/UI automation prohibited | — | Rejected |
| Windows Phone Link manual audio route | Expected with wired/USB headset only; cannot be scripted or verified here; Microsoft account required | No CRM mute/mic/speaker/DTMF; no API | Rejected and closed (uninstalled/closed) |
| Linux PipeWire/BlueZ HFP companion | Plausible research path, not tested, not Windows | Reduced | Not selected |
| **Option B: GSM/VoLTE gateway + SIP/WebRTC browser softphone** | **Yes** — standard WebRTC browser audio | **Full**: dial, answer/reject, mute/unmute, hold/resume, DTMF, end, duration, gateway-confirmed call logs, gated recordings | **Selected and implemented locally** |

Supporting sources consulted during the feasibility phase are listed in section 12.

---

## 3. Architecture

### 3.1 Components and data flow

```
┌──────────────────────────── Browser (employee PC) ────────────────────────────┐
│ MobileSimCallWidget.jsx (existing widget, extended)                           │
│   ├─ chooser: DooCTI WebRTC │ Mobile SIM (Android) │ Call via Voice Gateway   │
│   ├─ useVoiceGatewaySoftphone.js  (SIP.js 0.21.2 Web.SimpleUser)              │
│   │     • fetches /api/voice-gateway/me/context                               │
│   │     • fetches /api/voice-gateway/me/sip-credentials only on Connect       │
│   │     • registers over WSS, WebRTC mic capture + hidden <audio> playback    │
│   │     • presence heartbeat, browser evidence, WS handlers, control gating   │
│   └─ VoiceGatewayPanel.jsx  (setup view + dark live/incoming/terminal view)   │
│                                                                               │
│  Browser APIs: getUserMedia (mic), RTCPeerConnection, DTMF (RTP RFC 4733 via  │
│  RTCDTMFSender), HTMLAudioElement.setSinkId (speaker selection, Chromium),    │
│  Notification API (optional), autoplay/playback unlock                        │
└───────────────┬──────────────────────────────────────────────┬────────────────┘
                │ HTTPS REST (JWT auth)                        │ WSS SIP + DTLS-SRTP media
                ▼                                              ▼
┌──────────────────────────────────────┐      ┌────────────────────────────────────┐
│ FastAPI backend (/api/voice-gateway) │      │ FreeSWITCH / Asterisk (PBX media)  │
│  • auth/RBAC/ownership/tenant scope  │      │  • employee SIP extensions         │
│  • gateway pairing, heartbeat, HMAC  │      │  • dialplan → gateway channel URI  │
│  • voice_call_sessions lifecycle     │      │  • header capture                  │
│  • idempotent call-log finalization  │      │  • gateway SIP trunk / DTMF bridge │
│  • /ws/notifications publisher       │      └───────────────┬────────────────────┘
│  • state-sweep scheduler (10s)       │                      │ SIP / RTP
└──────────────┬───────────────────────┘                      ▼
               │ signed webhooks (HMAC)        ┌────────────────────────────────────┐
               └───────────────────────────────│ GSM/VoLTE Voice Gateway            │
                   HTTPS POST /api/voice-      │  channels: SIM slot/ICCID/phone    │
                   gateway/webhooks/calls      │  configured SIM carries the call   │
                                               └───────────────┬────────────────────┘
                                                               │ cellular voice
                                                               ▼
                                                         Customer phone
```

### 3.2 The "bridge" in Option B

There is **no Windows companion application and no desktop audio bridge software**. The bridge consists of three network legs:

1. **Browser softphone to PBX:** SIP over secure WebSocket (`wss://`) plus WebRTC media (DTLS-SRTP) carrying microphone/speaker audio. The browser uses SIP.js `Web.SimpleUser` with the employee's assigned SIP username/password/domain and registered WebSocket URL.
2. **PBX to GSM/VoLTE gateway:** the PBX dialplan routes the browser's call to the gateway channel's configured `sip_dial_target` (the CRM backend builds a SIP URI from the channel target and the assignment SIP domain and returns it with the session). The gateway converts SIP media to the cellular call on its configured SIM.
3. **Gateway and PBX events to CRM backend:** the gateway uses the CRM gateway-device API:
   - `POST /api/voice-gateway/pair` (one-time pairing code) → receives `gateway_id`, `gateway_token`, `webhook_secret`, webhook headers, path, heartbeat/offline intervals, and channel list.
   - `POST /api/voice-gateway/heartbeat` with `Authorization: Bearer <gateway_token>` and per-channel status (SIM slot, ICCID, phone, signal, registered, status, capabilities).
   - `POST /api/voice-gateway/webhooks/calls` signed with HMAC-SHA256 over `timestamp.raw_body` and timestamp-checked.

For outbound calls the browser sends the SIP INVITE with custom header **`X-WaCRM-Session-Id: <session_id>`**. The PBX/gateway **must propagate that value** into the signed webhook payload as `crm_session_id`, so the CRM can attach `ringing`/`answered`/terminal events to the correct session. For inbound calls the gateway sends a signed `call.inbound_ringing` webhook with the receiving `channel_id` and customer/SIM identity; the CRM creates and routes the inbound session and the PBX rings the assigned employee's browser extension (the browser attaches the incoming SIP invitation to the CRM session once it appears).

**Deployment gap to close outside this repo:** stock FreeSWITCH/Asterisk do not natively emit this CRM webhook JSON/HMAC format. A small PBX-side adapter (or gateway firmware/agent) is required to translate SIP/ESL/ARI/AMI lifecycle events into the CRM gateway webhook contract, and gateway firmware/agent must implement `/pair` and `/heartbeat`. This software is **not included** in the CRM repository and has **not** been built or tested here; it is listed as pending live integration work in sections 9 and 10.

### 3.3 Outbound call flow (implemented)

1. Employee opens the dialer chooser and selects **"Call via Voice Gateway"**. The hook loads `GET /api/voice-gateway/me/context` (assignment, gateway, channel/SIM, `gateway_ready`, `softphone_online`, `eligible`, failure code/message, active session, heartbeat/offline intervals).
2. Employee clicks **Connect browser softphone**. The hook requests `GET /api/voice-gateway/me/sip-credentials` (only on this explicit action; memory only, never persisted), constructs `new Web.SimpleUser(wsUrl, { aor: sip:user@domain, authorizationUsername, authorizationPassword, media: { constraints, remote: { audio: hiddenAudioEl } }, reconnectionAttempts: 3, reconnectionDelay: 4, ... })`, connects and registers, then starts presence heartbeats (`POST /me/presence`, default every 20s; server expires presence after 90s).
3. **Start** is enabled only when the browser softphone is registered, presence is confirmed by the server, the gateway is structurally configured, and there is no busy call. The backend re-validates eligibility on session creation.
4. Browser generates/reuses an idempotency key for the same payload fingerprint and calls `POST /api/voice-gateway/me/sessions` with body `idempotency_key` **and** header `X-Idempotency-Key`. Network/5xx retries reuse the same key/payload; 4xx errors clear it; success clears it.
5. Backend validates customer phone (7–15 digits), resolves lead/POC/customer context, re-checks assignment/gateway/channel/SIP configuration/softphone online/no active session for employee or channel, builds the dial URI, creates `voice_call_sessions` row `vgs_<uuid>` with status **`CREATED`**, unique `active_employee_key` / `active_channel_key`, publishes WS `voice_call_status`, and returns `{session, created, idempotent}`.
6. Browser sends SIP INVITE via `sip.user.call(dialTarget, { extraHeaders: ['X-WaCRM-Session-Id: <session_id>'] })`. The browser records its SIP Call-ID in non-authoritative browser evidence/details. From here the CRM session stays `CREATED` until a signed gateway webhook arrives.
7. Gateway webhooks drive lifecycle:
   - `ringing` (or any ring event) → `RINGING` (sets `gateway_confirmed_at`, evidence `GATEWAY_WEBHOOK`)
   - `answer` / `connect` → `CONNECTED` (sets `answered_at`, duration starts from gateway-confirmed timeline)
   - `ended` / `cancel` / `reject` / `busy` / `noanswer` / `hangup` / `complete` → terminal status with outcome hint
   - `failed` / error → failed terminal status
8. On terminal gateway-confirmed session, the backend writes **one** call log through the existing `IVRService.log_manual_call` path with `provider="VOICE_GATEWAY"`, `provider_call_id=client_call_id=session_id`, `call_source="VOICE_GATEWAY"`, `call_origin` `Web to Voice Gateway SIM` (outbound) or `Incoming via Voice Gateway` (inbound), SIM/channel details, duration and timestamps, and stores `call_log_id` on the session. The hook dispatches `crm-call-completed` once when a terminal session has `call_log_id`; the existing `CallLogsPage.jsx` listener refreshes call logs (file unmodified).

**Unconfirmed cancellation rule:** while the CRM session is still `CREATED` and not yet confirmed by the gateway, `POST /me/sessions/{id}/cancel` (or browser failure evidence `BROWSER_INVITE_FAILED`) cancels the session (`CANCELLED`, outcome `CANCELLED`, **no call log created**). Once the session is gateway-confirmed (`RINGING`/`CONNECTED` or later), cancelling returns **409** `{code: "VOICE_GATEWAY_CALL_CONFIRMED", message: ...}`; the call must be ended via the SIP leg and finalized only by the gateway's terminal webhook.

### 3.4 Inbound call flow (implemented)

1. Gateway sends a signed `call.inbound_ringing` webhook to `/api/voice-gateway/webhooks/calls` containing `channel_id`, customer phone/from/to numbers and optional SIM identity.
2. Backend validates the gateway is enabled, the channel belongs to the gateway, the channel is active, the reported SIM phone/ICCID matches the channel, an active employee assignment exists for that channel, neither the employee nor the channel is busy, and the customer phone is valid.
3. Backend matches the lead by customer phone, creates an inbound `voice_call_sessions` row (status `RINGING` after transition, `gateway_confirmed_at`, `gateway_evidence="GATEWAY_WEBHOOK"`), stores event/history, publishes `voice_call_status` to the owning employee's WebSocket, and notifies the assigned browser via PBX SIP INVITE. If the browser is open and notification permission is granted, a browser Notification is shown with customer/SIM context.
4. The frontend applies the incoming SIP invitation only once the CRM inbound session exists and is attached (`pendingIncoming`/leg binding); answer uses `sip.user.answer()`; reject/decline uses `sip.user.reject()` (and declines the incoming leg). CRM session state still becomes `CONNECTED`/terminal only from gateway webhooks.
5. Inbound without assignment, disabled gateway/channel, SIM mismatch, offline gateway, or busy channel/employee is rejected by the backend (HTTP 4xx) and never creates a session or call log.

### 3.5 State authority, webhook classification, and timeouts

- **Authoritative evidence:** only authenticated gateway webhooks (and authenticated gateway heartbeats for gateway/channel online state) confirm gateway presence and call lifecycle. Browser/SIP/audio observations are stored separately in `browser_*` fields/events and are never used to invent `CONNECTED`, `ENDED`, duration, or recording availability.
- **Webhook event classification:** raw event is lowercased and normalized (non-alphanumerics removed). Order: contains `inbound`/`incoming` → inbound ringing; contains `ring` → ringing; contains `answer`/`connect` → connected; contains `cancel`/`reject`/`busy`/`noanswer` → ended; contains `end`/`hangup`/`complete` → ended; contains `fail`/`error` → failed. Accepted `outcome` values include `COMPLETED`, `FAILED`, `CANCELLED`, `REJECTED`, `BUSY`, `NO_ANSWER`, `MISSED`; otherwise outcome hints are inferred from event/cause.
- **Webhook integrity:** required headers `X-Voice-Gateway-Id`, `X-Voice-Timestamp` (Unix seconds), `X-Voice-Signature`. Missing/invalid/unknown/expired → 401. Signature = hex HMAC-SHA256 of `f"{timestamp}.".encode + raw_body` using the gateway webhook secret; optional `sha256=` prefix accepted; constant-time comparison. Default allowed skew **300s**. Disabled gateway → 403. `event_id` duplicates for a session and already-terminal sessions are acknowledged as duplicates without re-transition or duplicate log creation. Payload identity mismatches (`gateway_id` ownership, channel, SIM phone/ICCID, SIP Call-ID, gateway call ID, direction) are rejected with 409/422.
- **Sweep scheduler:** background task launched at FastAPI startup (interval `VOICE_GATEWAY_SWEEP_SECONDS`, default 10s) marks gateways/channels offline after 90s without authenticated heartbeat/webhook, expires softphone presence after 90s, and closes stale sessions:
  - `CREATED` unconfirmed past 90s → `CANCELLED` (`SESSION_START_TIMEOUT`, no call log);
  - `RINGING` past 180s → `FAILED` / `NO_ANSWER` (`RINGING_TIMEOUT`, call log finalized);
  - `CONNECTED` with no event past 14400s → `FAILED` (`GATEWAY_EVENT_TIMEOUT`, call log finalized).
- **Online/offline:** gateway/channel/softphone online states are derived only from authenticated device activity within configured freshness windows; an admin enable/disable action never claims a device is online.

---

## 4. Versions and environment

### 4.1 Verified local environment (2026-12-26)

| Component | Version / detail |
| --- | --- |
| OS | Windows 11 (build 26300.10251, DisplayVersion 26H2) |
| Node.js / npm | v24.18.0 / 11.16.0 |
| Vite | 8.4.1 (frontend build tool) |
| React / React DOM | 19.3.0 / 19.3.0 (resolved) |
| react-router-dom | 7.18.7 (resolved) |
| sip.js | **0.21.2** (added dependency) |
| Axios / lucide-react | 1.20.0 / 1.48.0 |
| Playwright / Chromium | @playwright/test 1.65.1; bundled Chromium 159.0.8154.6 used for mocked smoke test |
| oxlint | 1.85.0 installed, native binding blocked by Application Control |
| Python | 3.14.6 (project venv `backend/venv`) |
| FastAPI / Starlette | 0.141.1 / 1.7.0 |
| SQLAlchemy / Pydantic / cryptography | 2.0.54 / 2.13.5 / 50.0.2 |
| Database used in local tests | In-memory SQLite via SQLAlchemy (`StaticPool`); production is MySQL-compatible additive tables; **no production DB touched** |
| Android test phone (prior phase, not used here) | Samsung SM-E135F (`RZ8W904AJHV`), CRM app signed out; not contacted/used for Option B |
| Microsoft Phone Link | Closed/uninstalled (`com.microsoft.appmanager` removed); not used |

### 4.2 Production components required — versions not yet selected/verified

| Component | Requirement / status |
| --- | --- |
| GSM/VoLTE gateway | Customer-supplied; must support SIP trunk/dial target, VoLTE bands for the Indian carriers used by the SIMs, echo cancellation, DTMF, and a bridge/agent implementing CRM pair/heartbeat/webhooks. **No model selected, purchased, or tested.** |
| SIP/WebRTC PBX | FreeSWITCH or Asterisk with WSS (TLS certificate trusted by browser), DTLS-SRTP WebRTC, SIP extensions matching assignments, dialplan to route channel dial targets to the gateway, header pass-through (`X-WaCRM-Session-Id`), and a CRM webhook adapter. **No server built/config installed/tested.** |
| Browser | Current Chrome/Edge/Firefox/Safari with WebRTC; **speaker selection (`setSinkId`) only where supported (Chromium)**. Mocked smoke used Chromium 159; real browsers/certificates not tested. |
| Desktop companion app | **None** — not needed for Option B, not built. |
| Mobile Android app | **No changes**; existing Mobile SIM calling remains separate and unchanged. |

---

## 5. Backend implementation

### 5.1 Database changes (additive only)

Migration: `backend/migrations/apply_voice_gateway_migration.py` (creates **only** the four new tenant-scoped tables; existing tables/data are never altered or deleted). FastAPI startup calls `Base.metadata.create_all(bind=engine)` and launches the sweep scheduler. The standalone migration is for deployments where startup DDL sync is disabled. It has been tested against in-memory SQLite in unit tests; **it has not been run against any production or staging MySQL database**.

| Table | Model | Purpose and key fields/constraints |
| --- | --- | --- |
| `voice_gateways` | `VoiceGateway` (`TenantMixin`) | `gateway_id` unique; name/description; `admin_enabled`; derived `status` (PENDING_PAIRING/ONLINE/OFFLINE/DISABLED), reason; `pairing_code_hash` (SHA-256) + expiry/used timestamps; `token_hash` (SHA-256 bearer) + last4-free metadata; `webhook_secret_encrypted` (Fernet) + last4; firmware/software versions; capabilities JSON; `last_heartbeat_at`, `last_connected_at`, `last_disconnected_at`, `last_seen_ip`; timestamps; index `(status, last_heartbeat_at)` |
| `voice_gateway_channels` | `VoiceGatewayChannel` (`TenantMixin`) | `channel_id` unique; gateway FK; label; `sim_slot`, `sim_phone_number`, `sim_iccid`, `sim_carrier`; `sip_dial_target`; status/`is_active`; capabilities JSON; last heartbeat/seen/call timestamps; index on gateway/status |
| `employee_voice_assignments` | `EmployeeVoiceAssignment` (`TenantMixin`) | One assignment per employee (`uq_employee_voice_assignments_employee`) and per channel (`uq_employee_voice_assignments_channel`); `sip_username` unique; `sip_password_encrypted` (Fernet) + last4; `sip_domain`, `sip_ws_url`; `is_active`; derived softphone presence fields (`softphone_status/state/last_seen_at/last_connected_at/last_disconnected_at/last_error/audio_supported`); timestamps |
| `voice_call_sessions` | `VoiceCallSession` (`TenantMixin`) | `session_id` unique (`vgs_<uuid>`); employee/user/gateway/channel/assignment FKs; duplicated gateway/channel/SIM/SIP metadata at creation; direction/calling_method/call_origin; lead/POC/customer/employee/notes; authoritative status/outcome/failure code/message/status history; unique `active_employee_key` and `active_channel_key` (non-null only while active, cleared on terminal — allows multiple NULLs in MySQL/SQLite) preventing concurrent calls; unique `(employee_id, idempotency_key)`; SIP/gateway call IDs; `gateway_confirmed_at`, `gateway_last_event_at/id`, `gateway_events_json`, `gateway_evidence` (`GATEWAY_WEBHOOK`, `CRM_GATEWAY_TIMEOUT`); started/ringing/answered/ended/duration; non-authoritative `browser_*` evidence fields; `call_log_id`, `log_finalized_at`, `expires_at`, event timestamps |

**Existing call logs/recordings are reused, not redesigned:** terminal gateway calls write standard `CallLog` rows via existing `IVRService.log_manual_call` (`provider="VOICE_GATEWAY"`, `provider_call_id=client_call_id=session_id`, `call_source="VOICE_GATEWAY"`, `call_origin` as above, `sim_account_id=channel_id`, SIM label/slot/phone). No `call_logs` schema change was made. `backend/services/voice_gateway_service.py` finalization is idempotent via `session.call_log_id` and the existing call-log uniqueness; duplicate webhooks/terminal states do not write extra logs.

### 5.2 Configuration and environment defaults

Added to `backend/config.py` and documented in `backend/.env.example`:

| Setting | Default | Meaning |
| --- | --- | --- |
| `VOICE_GATEWAY_PAIRING_CODE_TTL_SECONDS` | 900 | One-time pairing code lifetime |
| `VOICE_GATEWAY_HEARTBEAT_INTERVAL_SECONDS` | 30 | Expected gateway heartbeat interval returned to device |
| `VOICE_GATEWAY_OFFLINE_SECONDS` | 90 | Gateway/channel offline cutoff without authenticated activity |
| `VOICE_GATEWAY_SWEEP_SECONDS` | 10 | Background sweep interval (min 2s in scheduler) |
| `VOICE_GATEWAY_WEBHOOK_MAX_SKEW_SECONDS` | 300 | Allowed webhook timestamp skew |
| `VOICE_GATEWAY_SESSION_START_TIMEOUT_SECONDS` | 90 | Unconfirmed `CREATED` session auto-cancel cutoff (no log) |
| `VOICE_GATEWAY_SESSION_STALE_SECONDS` | 14400 | Stale `CONNECTED` session cutoff |
| `VOICE_GATEWAY_RINGING_TIMEOUT_SECONDS` | 180 | Ringing timeout → `FAILED`/`NO_ANSWER` |
| `VOICE_GATEWAY_SOFTPHONE_OFFLINE_SECONDS` | 90 | Browser softphone presence cutoff |
| `VOICE_GATEWAY_BROWSER_HEARTBEAT_INTERVAL_SECONDS` | 20 | Expected browser heartbeat interval |
| `VOICE_GATEWAY_SIP_WS_URL` | `""` | Default browser SIP WSS URL (assignments may override) |
| `VOICE_GATEWAY_SIP_DOMAIN` | `""` | Default SIP domain/realm (assignments may override) |
| `VOICE_GATEWAY_SIP_ALLOW_INSECURE_WS` | `false` | Explicit dev-only opt-in for plain `ws://`; `wss://` required otherwise |

### 5.3 API surface — 21 routes under `/api/voice-gateway`

All routes are registered in `backend/main.py` at `settings.API_V1_STR` (default `/api`), prefix `/voice-gateway`.

**Gateway device endpoints (3) — token / HMAC authenticated or pairing-code authenticated:**

| Method & path | Auth | Purpose |
| --- | --- | --- |
| `POST /pair` | One-time pairing code | Pair/re-pair gateway; rotates token and webhook secret; returns them once with webhook headers/path, channels, intervals |
| `POST /heartbeat` | `Authorization: Bearer <gateway_token>` | Updates gateway/channel status, versions, capabilities; returns active sessions |
| `POST /webhooks/calls` | HMAC headers + timestamp | Processes signed call lifecycle/inbound events; idempotent; returns accepted/duplicate and session |

**Admin endpoints (10) — existing `require_admin`:

| Method & path | Purpose |
| --- | --- |
| `GET /admin/gateways` | List gateways (redacted) |
| `POST /admin/gateways` | Create gateway (name, description) |
| `GET /admin/gateways/{gateway_id}` | Gateway detail (redacted, includes channels/assignments as implemented) |
| `POST /admin/gateways/{gateway_id}/pairing-code` | Issue one-time pairing code (returns code once + expiry) |
| `POST /admin/gateways/{gateway_id}/enable` | Enable/disable gateway (`{"enabled": bool, "reason": ...}`) |
| `POST /admin/gateways/{gateway_id}/channels` | Create channel (label, SIM phone, optional slot/ICCID/carrier, Sip dial target) |
| `PATCH /admin/channels/{channel_id}` | Update channel fields/active state |
| `POST /admin/assignments` | Assign employee to channel + create/encrypt SIP credentials |
| `PUT /admin/assignments/{assignment_id}` | Update SIP credentials/settings/rotate password |
| `DELETE /admin/assignments/{assignment_id}` | Revoke assignment (audited, frees employee/channel slots) |

**Employee/owner endpoints (8) — existing `get_current_user` plus employee ownership checks:**

| Method & path | Purpose |
| --- | --- |
| `GET /me/context` | Current assignment/gateway/channel/SIM summary, availability flags/failure guidance, active session, intervals, calling method |
| `GET /me/sip-credentials` | Return decrypted SIP credentials only for the employee's active assignment with no-store/private cache headers |
| `POST /me/presence` | Record softphone presence heartbeat (`ONLINE`, `REGISTERED`, `CONNECTED`, `READY` vs `OFFLINE`, `DISCONNECTED`, `UNREGISTERED`, `SIP_ERROR`, `ERROR`, `FAILED`, `UNREGISTERING`); disabled assignment/gateway → 403 |
| `POST /me/sessions` | Create idempotent outbound session (`X-Idempotency-Key` header and/or body `idempotency_key`); returns `{session, created, idempotent}`; 409 structured `{code, message}` when ineligible/busy/invalid |
| `GET /me/sessions` | List employee's sessions (limit 1–100, default 20) |
| `GET /me/sessions/{session_id}` | Get owned session |
| `POST /me/sessions/{session_id}/browser-events` | Store non-authoritative browser/SIP/audio evidence; auto-cancels unconfirmed `CREATED` session on `BROWSER_INVITE_FAILED`; publishes WS |
| `POST /me/sessions/{session_id}/cancel` | Cancel only unconfirmed non-terminal session; 409 `VOICE_GATEWAY_CALL_CONFIRMED` once gateway-confirmed |

No admin frontend screen was added; admin operations are exposed via these authenticated API routes (usable from API docs/client). Employee operations are wired into the CRM dialer widget.

### 5.4 Security, auth, and privacy controls

- **Credentials and secrets:** gateway bearer token (`vgw_...`) stored SHA-256 hash only; pairing code stored SHA-256 hash, one-time, TTL 900s; webhook secret (`whsec_...`) and SIP password encrypted with Fernet using a dedicated key derived from `SHA256(f"{SECRET_KEY}:voice-gateway-credentials")` (domain-separated from other application encryption); admin responses expose only presence/last4 metadata, never raw secrets/passwords/tokens.
- **SIP credentials endpoint:** owner-only, active assignment required, gateway enabled/channel active, complete SIP settings required, and response headers `Cache-Control: no-store, no-cache, must-revalidate, private`, `Pragma: no-cache`, `Expires: 0`. Frontend fetches only on explicit Connect and keeps credentials in memory only; never written to storage or logs.
- **Browser evidence boundaries:** event name validated; details JSON capped (4000 bytes); recorded event history capped (last 50); `sip_call_id` must match if already set; browser events cannot transition a call to connected/ended; only `BROWSER_INVITE_FAILED` auto-cancels an unconfirmed `CREATED` session (no call log). DTMF events record only a count, never the digits.
- **Webhook replay/duplication:** timestamp skew + event ID dedupe + terminal-state idempotence + session identity checks (gateway/channel/SIM/SIP call id/direction) as described in 3.5.
- **Ownership / RBAC / tenant isolation:** admin endpoints require `require_admin`; all `/me/*` endpoints resolve the authenticated employee and verify assignment/session ownership; gateway/admin creators are tied to current user; sessions/gateways/channels/assignments use `TenantMixin.tenant_id`; tenant context is activated from gateway/pairing/admin records where present; new session inherits tenant id from assignment/channel/gateway; audit logs record gateway lifecycle, pairing, enables, channel/assignment changes, session creation/cancellation/finalization and rejections without secrets. Existing auth/RBAC/tenant infrastructure is reused.
- **Permissions:** gateway device access is scoped to its own `gateway_id` via token or HMAC; employees cannot access another employee's assignment/credentials/session; ownership checks return 403/404 as tested; disabled gateway webhooks rejected 403 and pairing rejected; revoked assignment stops context/credentials/start eligibility.
- **Recording access control (additive):** in `backend/routers/ivr.py`, `VOICE_GATEWAY` is accepted as a device-dial provider for recording upload and recording-status sync. Recording upload for a `VOICE_GATEWAY` call verifies a linked `VoiceCallSession` (by `call_log_id` or provider call id), same employee, `gateway_confirmed_at` present, and matching channel/SIM slot identity before storing the file; status updates reject `AVAILABLE` from device sync (only backend-verified stored recordings become available through existing verification). Existing Office SIM / Mobile SIM verification branches are unchanged.

### 5.5 WebSocket events and frontend notification integration

Existing authenticated `/ws/notifications` and `notification_ws_manager.publish_to_user` are reused. New message types published by backend:

- `voice_call_status`: `{type, event, session}` — session lifecycle and browser-evidence updates to the owning user. Frontend `MobileSimCallWidget` forwards `message.session` to `gateway.applyVoiceCallStatus`.
- `voice_gateway_status`: `{type, event, gateway?, channel?, assignment?, ...}` — events: `gateway_disabled`, `gateway_enabled`, `channel_updated`, `gateway_paired`, `heartbeat`, `assignment_updated`, `assignment_revoked`, `softphone_online`, `softphone_offline`, `gateway_offline`, `channel_offline`. The hook merges only ID-matched gateway/channel/assignment payloads and refreshes context.

When a terminal session has a `call_log_id`, the hook dispatches `window` CustomEvent `crm-call-completed` once; the unmodified `CallLogsPage.jsx` already listens for `crm-call-completed` and `crm-doocti-call-logged` to refresh logs.

### 5.6 Backend files changed / added

**New (untracked):**
- `backend/models/voice_gateway.py`
- `backend/schemas/voice_gateway.py`
- `backend/services/voice_gateway_crypto.py`
- `backend/services/voice_gateway_service.py`
- `backend/routers/voice_gateway.py`
- `backend/migrations/apply_voice_gateway_migration.py`
- `backend/tests/test_voice_gateway_calls.py`

**Modified:**
- `backend/config.py` — gateway settings block
- `backend/.env.example` — gateway env documentation
- `backend/models/__init__.py` — registers new models for metadata/startup sync (file also contains pre-existing unrelated working-tree edits)
- `backend/main.py` — includes `voice_gateway.router` under `API_V1_STR`; launches `start_voice_gateway_scheduler()` on startup
- `backend/integrations/ivr/service.py` — additive `VOICE_GATEWAY` support in `log_manual_call` (call source/provider/origin fields, tenant id, manual call logging preserved)
- `backend/routers/ivr.py` — additive `VOICE_GATEWAY` branches in recording upload and recording-status routes with confirmed-session/owner/SIM-channel verification

---

## 6. Frontend implementation

### 6.1 UI integration

- `MobileSimCallWidget.jsx` (existing widget, extended): the call-method chooser now includes a third card **"Call via Voice Gateway"** (existing DooCTI WebRTC and Mobile SIM cards preserved). Selecting it opens the light **setup view** rendered by `VoiceGatewayPanel` (`mode="setup"`); live/incoming/terminal gateway states render in the existing dark call window (`displayMode === 'gateway'` → `VoiceGatewayPanel mode="live"`). The widget remains the global dialer entry (`window.crmDial` registered via existing dial handler registry).
- `VoiceGatewayPanel.jsx` (new): setup summary cards for assignment/gateway/SIM/softphone/audio support; Connect/Reconnect/Disconnect browser softphone buttons; microphone/heatset input and speaker selection controls; explicit disabled reasons; Start dial action; live/incoming/terminal views with status/duration from backend session, Caller/customer info, notes, mute/unmute, hold/resume, DTMF keypad, answer/decline, cancel-before-confirmation, end-call waiting for gateway confirmation, Enable audio playback prompt, notification permission control, action errors/messages and failure guidance.
- `MobileSimCallWidget.css` (modified): `.vgw-*` styles appended after existing Mobile SIM styles; existing `.msc-*` and other call styling preserved.
- `CallLogsPage.jsx`: **not modified**; existing `crm-call-completed` listener refreshes call logs.

### 6.2 Hook behavior (`useVoiceGatewaySoftphone.js`)

- **State architecture:** paired `useRefState` refs are the source of truth; internal functions read refs; `fnRef.current` holds the latest internal functions each render; exported callbacks are stable wrappers; SIP delegate closures capture `attemptId` and stale events are ignored. Presence heartbeat runs only while the tab is open and connected, stops on disconnect/revocation/unload, and server fallback marks softphone offline after 90s (plus client offline beacon via `navigator.sendBeacon` where supported).
- **Connect gating:** structural gateway configuration (active assignment, enabled gateway, active channel, gateway paired, SIP settings complete) is required before Connect/Start; Connect can still be initiated when the gateway is offline/unpaired (so the softphone registers over WSS), but **Start is disabled** until `gateway_ready` + server-confirmed presence + registered + not busy. Context failures surface honest guidance codes/messages (`GATEWAY_FAILURE_GUIDANCE`).
- **SIP connection:** `GET /me/sip-credentials` only on Connect; `Web.SimpleUser(wsUrl, { aor, delegate, media: { constraints, remote: { audio: hiddenAudioEl } }, reconnectionAttempts: 3, reconnectionDelay: 4, userAgentOptions })`; connect/register watchdog; presence states reported from real SIP events; `registered` only on `onRegistered`; disconnect teardown; reconnection tries; revocation handling when 403/404 occurs.
- **Outbound creation:** as in section 3.3; SIP INVITE `X-WaCRM-Session-Id`; same idempotency key/payload fingerprint kept across network/5xx retries, cleared on success/non-retryable 4xx; if disconnected or missing dial target before INVITE, calls unconfirmed cancel and reports clear message.
- **Incoming:** waits for CRM session attach before answer/reject; binds an incoming SIP Invitation to the matching session; `answer()`/`reject()` only when the leg is attached; if browser notification permission granted (optional, requested by user action) shows Notification with customer/SIM/gateway name; notification closed when handled.
- **Controls availability:**
  - **Mute/unmute:** local `sip.user.mute()/unmute()` only while SIP leg attached/established; reflects `sip.user.isMuted()` when available.
  - **Hold/resume:** `sip.user.hold()/unhold()`; requires SIP server hold confirmation (waiter with timeout; UI shows "Updating hold...", reports server rejection/no confirmation instead of faking success); disabled during transitions/terminal states and when no leg attached.
  - **DTMF:** `sip.user.sendDTMF(tone)` after SIP call established and connected (SIP.js sends DTMF via RTP/RFC 4733 `RTCDTMFSender`); accepts only `[0-9A-D#*,]`; disabled while held/muted? Actual UI disables DTMF when muted/held/ending/starting/not attached/sending — as implemented in panel explanations (`DTMF is unavailable while the call is muted/held/...`); browser evidence logs only `tone_count: 1`, never the digit.
  - **Microphone selection:** device list via `enumerateDevices`; selecting a mic updates constraints used for the next call (`buildAudioConstraints(micDeviceId)`); does not claim mid-call switching.
  - **Speaker selection:** uses `HTMLAudioElement.setSinkId` when supported (Chromium); when unsupported, selection is disabled with an explanation; never fakes output routing.
  - **Audio playback:** hidden `<audio autoplay playsinline>` with remote media; if `play()` rejects (autoplay policy), shows **"Enable audio playback"** button calling `play()` on user gesture; audio status reports actual `peerConnectionState`/`iceConnectionState`/audio evidence.
  - **Cancel before confirmation:** shown only for unconfirmed `CREATED` session; POST `/cancel` with `reason: "employee_cancelled_before_gateway_confirmation"`; backend returns 409 `VOICE_GATEWAY_CALL_CONFIRMED` if gateway already confirmed; UI surfaces honest message and refreshes.
  - **End call:** only after gateway-confirmed `RINGING`/`CONNECTED` and attached SIP leg; sends `sip.user.hangup()`, sets "waiting for gateway confirmation", final state/log only from gateway webhook. If not attached, explains and polls/refreshes rather than faking end.
- **Protocol/transport validation:** `ws://` SIP URL rejected in production unless `VOICE_GATEWAY_SIP_ALLOW_INSECURE_WS=true`; credentials never embedded in URL; tokens/passwords not stored in localStorage/sessionStorage.
- **Lifecycle cleanup:** timers/listeners/media tracks/user disposed on unmount/revocation/disconnect; confirmation event dispatched once per terminal session with `call_log_id`; live session reconciliation via context refresh, WS events, and polling (`pollLiveSession`).

### 6.3 Frontend files changed / added

**New (untracked):**
- `frontend/src/components/Dialer/useVoiceGatewaySoftphone.js`
- `frontend/src/components/Dialer/VoiceGatewayPanel.jsx`

**Modified:**
- `frontend/package.json` / `frontend/package-lock.json` — added `sip.js@0.21.2`
- `frontend/src/components/Dialer/MobileSimCallWidget.jsx` — imports hook/panel, chooser third card, WS dispatch for `voice_call_status`/`voice_gateway_status`, setup/live rendering
- `frontend/src/components/Dialer/MobileSimCallWidget.css` — appended `.vgw-*` styles

**Not modified:** `frontend/src/pages/Communication/CallLogsPage.jsx`, existing DooCTI WebRTC implementation, Mobile SIM backend/mobile code, Android app sources, `mobile/` directory.

---

## 7. Permissions, privacy, and compliance summary

| Layer | Permission / control |
| --- | --- |
| CRM admin API | Existing `require_admin` auth on all 10 admin routes; secrets never listed; audit entries for changes |
| CRM employee API | Existing `get_current_user`; employee ownership on context/credentials/presence/sessions/browser-events/cancel; tenant scoping; disabled assignment/gateway denied |
| Gateway device | One-time pairing code + Bearer token (hashed at rest) for heartbeat; HMAC-SHA256 + timestamp for webhooks; disabled gateway rejected |
| Browser microphone | `navigator.mediaDevices.getUserMedia({ audio: ... })` requested only on Connect/call; browser permission prompt and OS microphone permission; device labels available only after permission |
| Browser notifications | Optional Notification API permission requested by user action; never required for calls; graceful unsupported/denied labels |
| Audio playback | Browser autoplay policy handled by hidden audio element + manual "Enable audio playback" button; no fake audio state |
| Headset/speaker/mic | Browser device selection; speaker via `setSinkId` where supported; OS-level selection/volume remains with user; wired/USB headset recommended |
| Credentials privacy | SIP password/webhook secret Fernet-encrypted at rest; gateway token/pairing code SHA-256 hashed; `/me/sip-credentials` no-store/private; memory-only in frontend; no secrets in WS/audit/logs |
| Call/recording data | Call logs only on gateway terminal authority; recordings only attached through existing gated pipeline (verified upload/status rules); DTMF digits never logged; existing consent/retention policies remain applicable |
| Transport | HTTPS/WSS required in production; plain `ws://` SIP refused unless explicit dev flag; PBX must use valid TLS certificates |

**Compliance note:** Recording of calls and retention remain subject to the company's existing consent, retention, and applicable Indian telecom/DPDP requirements. The CRM backend does not claim `AVAILABLE` recording status without a stored/verified recording; gateway call recordings depend on the PBX/gateway configuration and the existing recording upload route.

---

## 8. Actual testing and verification

All tests below were executed locally on 2026-12-26 from the repository working tree. No test contacted production, a real phone, Firebase, a real SIP server, or a real gateway; no test used live audio.

### 8.1 Backend gateway tests

```
cd backend
.\venv\Scripts\python.exe -m unittest tests.test_voice_gateway_calls
```

**Result:** `Ran 15 tests in 15.351s` — **OK**. Non-fatal deprecation warnings printed by SQLAlchemy/Starlette/Pydantic test fixtures did not affect results.

The 15 tests cover:
1. Pairing one-time code, token/webhook secret issuance and secret redaction
2. Pairing expiry and disabled gateway rejection
3. Heartbeat authentication, channel validation, offline sweep
4. Role restrictions and channel SIM validation
5. Assignment uniqueness, encrypted credentials, ownership
6. Context, presence, and availability gates
7. Outbound session creation, idempotency, validation
8. Webhook signature/skew/replay/lifecycle and call-log finalization
9. Disabled gateway webhook rejection
10. Browser-only failure (no call log) and failed outcomes
11. Inbound webhook routing, lead match, call log
12. Inbound without assignment / offline gateway rejected
13. Stale session sweeps and terminal call logs
14. Gateway recording upload requires verified session
15. Migration script importable and creates all four tables

### 8.2 Regression test batch

```
cd backend
.\venv\Scripts\python.exe -m unittest tests.test_mobile_remote_calls tests.test_mobile_recording tests.test_mobile_call_dedupe tests.test_mobile_call_attempt tests.test_office_sim tests.test_recording_mapping tests.test_doocti_integration tests.test_doocti_call_ownership tests.test_doocti_call_activity tests.test_call_logs_date_filter
```

**Result:** `Ran 251 tests in 30.904s` — **OK** (exit code 0). SQLite `call_notes` warning noise was printed by the pre-existing test environment for some tests and is not a failure. This confirms the existing Mobile SIM, recording, dedupe, Office SIM, recording mapping, DooCTI integration/ownership/activity, and call-log date-filter behavior remains intact.

### 8.3 Frontend production build

```
cd frontend
npm run build
```

**Result:** **Passed** — `vite v8.4.1`, `✓ 2378 modules transformed`, built in 3.20s. Only pre-existing warnings appeared (Vite `configLoader: 'native'` `__dirname` warning in `vite.config.js` and chunk-size >500 kB warnings, including large PDF chunk). No build errors.

### 8.4 Mocked-browser smoke test (Playwright/Chromium)

- Temporary Vite server + Chromium harness (`__gw_smoke.html`, `__gw_smoke.jsx`, `__gw_smoke_run.mjs`) mounted the **real** `MobileSimCallWidget` under `MemoryRouter` and mocked all `/api/**` and `/ws/notifications` traffic; temporary harness/server/logs were removed afterward.
- Verified with zero page/console errors:
  - context fetch and `window.crmDial` chooser opening;
  - selecting "Call via Voice Gateway" shows the setup panel/cards with mocked gateway, SIM, employee, carrier, and "Not registered" softphone status;
  - Connect enabled before SIP registration while Start disabled (honest gating);
  - mocked WS `voice_call_status` transitions to the dark live call view;
  - Cancel before confirmation POSTs `/api/voice-gateway/me/sessions/{id}/cancel` with `{"reason":"employee_cancelled_before_gateway_confirmation"}` and renders terminal "Call cancelled"/"No call log created";
  - mocked WS `voice_gateway_status` triggers context refresh.
- Screenshots were saved only in the temp directory (`%TEMP%\gw_smoke_setup.png`, `%TEMP%\gw_smoke_cancelled.png`), not in the repo.
- **Limitation:** This was a mocked-browser UI/state smoke test only. SIP.js was not connected to a real SIP server, no WebRTC media flowed, and no microphone/audio playback or real gateway events occurred.

### 8.5 Lint and frontend test runner

- `npm run lint` (`oxlint`): **fails before linting** with Windows Application Control blocking the native binding file `...\node_modules\@oxlint\binding-win32-x64-msvc\oxlint.win32-x64-msvc.node` ("An Application Control policy has blocked this file"). This is an environment policy block, so lint results are not available locally.
- No frontend test script exists in `frontend/package.json`; no test runner dependency/script was added. Component behavior is covered only by the temporary mocked-browser smoke described above.
- Static code review and successful Vite bundle transformation confirm syntax/import resolution but are not a substitute for lint.

### 8.6 Not tested

- Real SIP WSS registration against FreeSWITCH/Asterisk, TLS certificate validation, SIP reconnection/re-registration, and real gateway heartbeat/offline transitions.
- Real gateway HMAC webhook delivery and PBX header echo of `X-WaCRM-Session-Id` → `crm_session_id`.
- Real cellular outbound/inbound calls, SIM/VoLTE selection, DTMF delivery, hold/resume, mute, echo/audio quality, headset/speaker behavior, browser autoplay unlock, notifications, and full authenticated CRM/WS session behavior.
- MySQL migration execution and production configuration loading.

---

## 9. Compatibility limits, known limitations, and pending work

### 9.1 Compatibility limits

- **No desktop companion:** Option B requires a supported WebRTC browser and network access to the PBX; on the PC only browser/OS mic, speaker, notifications, and audio permissions apply.
- **Browser differences:** speaker selection (`setSinkId`) works only in browsers that implement it (Chromium-based; otherwise selection is disabled with an explanation). Microphone selection applies on the next call, not mid-call. Browser notification support/permission varies; audio playback may require the manual "Enable audio playback" click due to autoplay policies.
- **TURN/NAT:** the CRM frontend does not configure STUN/TURN ICE servers; the PBX's WebRTC configuration/SDP is not managed in this repo. Remote/NAT-restricted employees may need PBX-provided TURN/network paths; this is not configured or verified.
- **Hold/resume/DTMF:** hold/resume requires the SIP server to confirm; if the server does not confirm within timeout, the UI reports failure/no confirmation. DTMF uses SIP.js `sendDTMF` (RTP RFC 4733 via `RTCDTMFSender`) and requires an established/connected SIP call; the PBX/gateway must support transcoding it to the cellular leg (e.g., RFC 2833/4733 or SIP INFO on the gateway side). Not live-tested.
- **Tab closing / presence:** presence heartbeat runs only while the tab is open; server marks softphone offline after 90s. Closing the tab does not itself end an active gateway call — the gateway/SIP server can keep the call active until the gateway terminates it and sends a terminal webhook. Client-side `sendBeacon` presence is best-effort.
- **Gateways/channels:** one active assignment per employee and one per channel; concurrent calls for the same employee or channel are blocked by DB constraints and eligibility checks. Multi-SIM uses only the configured gateway channel/SIM; if the assigned gateway/channel/SIP is unconfigured/offline/disabled, the UI honestly shows unavailable and Start stays disabled. The customer caller ID is the configured gateway SIM number, not the employee's Android phone number.
- **Inbound routing:** requires the gateway to send `call.inbound_ringing` with a valid `channel_id`, matching SIM phone/ICCID, an active assignment, no busy employee/channel, valid customer phone; lead matching is by phone. The PBX must ring the assigned SIP extension; browser answer/reject requires the SIP invitation and CRM session to attach. Inbound routing policy/round-robin is not implemented beyond the configured channel assignment.
- **Timeouts:** unconfirmed session start timeout 90s (auto-cancel, no log); ringing timeout 180s → `FAILED`/`NO_ANSWER`; stale connected session 14400s → `FAILED`; sweeps every 10s; gateway/softphone offline 90s. These defaults are configurable via env.
- **Call log and recording:** one call log only after terminal gateway webhook via existing IVR logging (`provider=VOICE_GATEWAY`); browser-only cancel/failure creates no log. Gateway recordings are not auto-synced from a PBX; they must be attached through the existing recording upload route with a linked gateway-confirmed session, same employee, matching channel/SIM identity, and verified upload rules. Existing Android/Office SIM recording flows are unchanged.
- **No admin UI:** admin configuration is API-only (authenticated tenant admin); there is no admin screen in the React app for gateway/channel/assignment setup.
- **Deployment gap:** gateway firmware/agent and PBX-side webhook adapter are required external components and are not implemented in this repo.
- **Preserved behavior:** existing Android Mobile SIM calling, DooCTI WebRTC calling, call logs UI/APIs, recording mapping, permissions, and unrelated modules are preserved; existing unrelated working-tree modifications were left untouched. `CallLogsPage.jsx` was not modified.

### 9.2 Pending live validation / work before production

1. Procure/configure a compatible GSM/VoLTE gateway and SIMs (carrier VoLTE band compatibility) and a test/staging FreeSWITCH or Asterisk server with valid TLS/WSS/DTLS-SRTP certificates; obtain approval for any paid hardware/service.
2. Implement/verify the gateway CRM agent (pair, heartbeat, signed webhooks) and PBX-side event adapter (ESL/ARI/AMI → CRM webhook schema; pass `X-WaCRM-Session-Id` header → `crm_session_id`, inbound routing to employee extension, `channel_id`/SIM identity reporting). Confirm DTMF/hold support on PBX/gateway and codecs (e.g., Opus ↔ PCMU/PCMA transcoding), echo cancellation, and carrier audio quality.
3. Run migration against staging MySQL (backup first), configure env settings, and execute the live validation checklist below with two real phones/numbers, a wired/USB headset, and a signed-in CRM employee.
4. Review any TURN/network requirements for remote agents; add PBX/TURN configuration or documentation if needed.
5. Optionally add an admin UI, frontend test script, and lint re-run on a machine where Application Control permits the oxlint native binary.
6. Keep staging/production rollout, commits, push, and deployment subject to explicit approval.

### 9.3 Live validation checklist (not yet run)

| Area | Pass criterion |
| --- | --- |
| Admin setup | Create gateway/channel/assignment via API; pairing succeeds; gateway token and webhook secret stored encrypted (only metadata shown); channel heartbeat online |
| Browser registration | Employee Connect fetches credentials with no-store; SIP.js registers over WSS TLS; presence shows online; Disconnect reports honest offline; reconnect works |
| Outbound call | Start creates session; gateway webhook reports ringing → connected → ended; customer phone rings from the configured SIM number; clear two-way audio in headset; duration/call log matches; one log only |
| Inbound call | Second phone calls gateway SIM; CRM shows incoming popup/notification, lead/customer identification from phone; answer/reject works; connected/ended logs match gateway webhooks |
| In-call controls | Mute/unmute silences mic; hold/resume confirmed by SIP server; DTMF reaches IVR/automated menu; end call sends BYE and waits for gateway terminal webhook |
| Failure/honesty | Gateway offline, unpaired, disabled, channel offline, SIP unconfigured, busy, invalid number, browser invite failure all show honest guidance and create no false call logs/audio success |
| Audio devices | Mic selection applies on next call; speaker selection works only in Chromium with explanation elsewhere; autoplay unlock works; notifications permission behaves honestly |
| Security | Non-admin admin calls rejected; cross-employee session/credentials access rejected; invalid HMAC/skew/replayed webhooks rejected; revoked assignment stops access; secrets absent from logs/responses |
| Recording | Completed gateway call with linked confirmed session allows verified recording upload; unconfirmed/wrong-employee/wrong-channel uploads rejected; no fake AVAILABLE |
| Regression | Existing Mobile SIM (Android) and DooCTI calls, logs, and recordings still work unchanged |

---

## 10. Administrator and employee setup

### 10.1 Admin / deployment setup (tenant admin)

1. **Database and env:** back up DB; run `python migrations/apply_voice_gateway_migration.py` from `backend/` (or rely on startup `Base.metadata.create_all` where DDL at boot is permitted). Set env defaults as needed (`VOICE_GATEWAY_*` in section 5.2), including `VOICE_GATEWAY_SIP_WS_URL=wss://...`, `VOICE_GATEWAY_SIP_DOMAIN=...`; keep `VOICE_GATEWAY_SIP_ALLOW_INSECURE_WS=false` in production. Ensure CRM auth/HTTP is HTTPS and `SECRET_KEY` is a secure deployment secret.
2. **PBX preparation:** create an employee SIP extension/credentials for each assigned employee (matching `sip_username`/`sip_password`/`sip_domain`), expose a TLS WSS endpoint reachable by browsers, configure WebRTC/DTLS-SRTP, configure dialplan so the channel `sip_dial_target` routes to the GSM/VoLTE gateway channel/trunk, and configure the PBX adapter to emit signed CRM webhooks and preserve/echo `X-WaCRM-Session-Id` as `crm_session_id`.
3. **Gateway device pairing:** create a gateway record via `POST /api/voice-gateway/admin/gateways` (`{name, description}`), then issue a pairing code via `POST /api/voice-gateway/admin/gateways/{gateway_id}/pairing-code`. On the gateway device/agent call `POST /api/voice-gateway/pair` with `{pairing_code, firmware_version?, software_version?, capabilities?}`. The response returns `gateway_id`, `gateway_token`, `webhook_secret`, `webhook_headers`, `webhook_path` (`/api/voice-gateway/webhooks/calls`), intervals, and channels; store the token/webhook secret securely on the gateway and configure heartbeat every ~30s to `POST /api/voice-gateway/heartbeat` with `Authorization: Bearer <gateway_token>` and channel status reports.
4. **Channels:** create each SIM channel with `POST /api/voice-gateway/admin/gateways/{gateway_id}/channels` (`label`, `sim_phone_number`, optional `sim_slot`, `sim_iccid`, `sim_carrier`, required `sip_dial_target` — full `sip:user@host`/`sips:` URI or bare extension qualified with the assignment SIP domain). Adjust/disable via `PATCH /api/voice-gateway/admin/channels/{channel_id}`.
5. **Enable gateway:** `POST /api/voice-gateway/admin/gateways/{gateway_id}/enable` with `{"enabled": true}` (disabling stops pairing/heartbeat/webhook acceptance and publishes `gateway_disabled`).
6. **Assignments:** `POST /api/voice-gateway/admin/assignments` with `{employee_id, channel_id, sip_username, sip_password, sip_domain?, sip_ws_url?, rotate_sip_password?}`. One assignment per employee and per channel; pass a strong SIP password (8–128 chars) or use rotation. Update with `PUT`; revoke with `DELETE` (audited; frees slots and causes immediate loss of eligibility).
7. **Verify:** gateway/channel appears online only after real authenticated heartbeat; employee context shows `gateway_ready`; pairing/webhook secrets are not exposed in listings.

### 10.2 Employee setup (CRM user)

1. Sign in to the CRM on a supported WebRTC browser (Chrome/Edge recommended for speaker selection) over HTTPS, with an admin-assigned Voice Gateway channel and SIP credentials.
2. Open the dialer widget and choose **"Call via Voice Gateway"** (third card in the call-method chooser). Review the setup panel: assigned gateway, SIM/channel label and Office SIM number, softphone status ("Not registered" initially), audio support, and any honest readiness message.
3. Click **Connect browser softphone**. Allow microphone access when the browser prompts. The browser fetches SIP credentials in memory only and registers over WSS with the PBX. Wait for registered/online presence and gateway ready (if the gateway is offline/unpaired, the panel explains why and Start remains disabled).
4. Select your microphone/headset input and, if supported, speaker output; plug in a wired/USB headset before calling if possible. If prompted, click **Enable audio playback** (browser autoplay policy).
5. **Outbound:** enter a phone number (7–15 digits) or use an existing lead/customer call entry and click **Start** (enabled only when registered + online presence + gateway ready + not busy). The CRM creates the session and the browser sends the SIP INVITE; ringing/connected/duration come from gateway webhooks. Use Mute/Unmute, Hold/Resume (requires server confirmation), DTMF keypad after connected, and End call (SIP hang-up; final state waits for gateway webhook). Use **Cancel before confirmation** only while the call is unconfirmed (not yet confirmed by gateway); after gateway confirmation, cancel is unavailable and End call is used. One call log is written after the gateway terminal webhook; call history refreshes automatically.
6. **Inbound:** when the gateway SIM receives a call for your assignment, the CRM shows the incoming call panel (and a browser notification if you allowed notifications), with lead/customer details matched by phone. Click **Answer** or **Decline** once the SIP invitation and CRM session are attached; audio then uses your headset/mic. If no assignment/busy/offline state applies, the gateway/CRM rejects inbound honestly.
7. Keep the CRM tab open during calls; closing the tab stops browser presence heartbeats (server marks softphone offline after 90s), and the gateway call may remain active until the gateway ends it. Click **Disconnect browser softphone** when finished to stop registration and presence; reconnect as needed.

---

## 11. Preserved behavior, constraints, and repository state

- **No companion app was built** (none is required for Option B); no Microsoft account/Phone Link, rooting, privileged/system-app bypass, hidden API, or UI automation was used or added.
- **No fake audio/status simulation:** no dummy audio, invented connected states, fake recording availability, or simulated success; browser evidence is explicitly non-authoritative and gateway webhooks are authoritative.
- **Existing modules preserved:** Android Mobile SIM calling, DooCTI WebRTC calling, existing call logs/recording sync and permissions, `CallLogsPage.jsx`, and unrelated modules were left unchanged. The only modified shared files are the additive integrations listed in sections 5.6 and 6.3.
- **No git staging/commit/push/deploy:** no `git add`, `commit`, `push`, or deployment was performed. All gateway work is local and uncommitted/untracked as listed; pre-existing unrelated working-tree modifications were left untouched.
- **No paid services/hardware:** no gateway, SIP server/hosting, TURN service, or hardware was purchased or used. Budget/hardware procurement requires explicit approval.
- **Not touched:** production database, production backend/frontend, GitHub remote, Firebase, or the Samsung phone/CRM app (signed out).

---

## 12. Sources (feasibility phase)

- Microsoft Support — Setting up calls in Phone Link: https://support.microsoft.com/en-us/windows/apps/phonelink/setting-up-calls-in-the-phone-link
- Microsoft Support — Troubleshooting calls in Phone Link (no Bluetooth headset relay; dual-SIM limitations): https://support.microsoft.com/en-us/topic/troubleshooting-calls-in-the-phone-link-app-1644add0-a51e-ff32-1b55-82b1ecf6b359
- Microsoft Learn — `PhoneLineTransportDevice`: https://learn.microsoft.com/en-us/uwp/api/windows.applicationmodel.calls.phonelinetransportdevice
- Microsoft Learn — App capability declarations (`phoneLineTransportManagement` restricted capability): https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/app-capability-declarations
- Microsoft Learn — Bluetooth HFP Bypass Audio Streaming: https://learn.microsoft.com/en-us/windows-hardware/drivers/audio/bluetooth-hfp-bypass-audio-streaming
- Android Developers — `MediaRecorder.AudioSource`: https://developer.android.com/reference/android/media/MediaRecorder.AudioSource
- Android Developers — Sharing audio input: https://developer.android.com/media/platform/sharing-audio-input
- MyPhone (BestOwl) README — HFP attempts via Windows Runtime, no SCO audio: https://github.com/BestOwl/MyPhone
- MyPhone issue #26 — `PhoneLineTransportDevice` `DeniedBySystem` on Windows 10/11 22H2+: https://github.com/BestOwl/MyPhone/issues/26
- Saiph research spike — Call audio through the computer: https://github.com/Abelik1/saiph/blob/main/docs/research/CALL_AUDIO_SPIKE.md
- Yeastar TG Series VoIP GSM gateway documentation: https://www.yeastar.com/voip-gsm-gateway/
- Project documents inspected: `docs/MOBILE_SIM_REMOTE_CALLING.md`, `docs/ANDROID_CALL_RECORDING_DEVICE_COMPATIBILITY.md`, `docs/REDMI_VIVO_CALL_RECORDING_REPORT.md`.

---

## Appendix A — Complete changed/added file inventory (this task)

**New/untracked:**
- `backend/models/voice_gateway.py`
- `backend/schemas/voice_gateway.py`
- `backend/services/voice_gateway_crypto.py`
- `backend/services/voice_gateway_service.py`
- `backend/routers/voice_gateway.py`
- `backend/migrations/apply_voice_gateway_migration.py`
- `backend/tests/test_voice_gateway_calls.py`
- `frontend/src/components/Dialer/useVoiceGatewaySoftphone.js`
- `frontend/src/components/Dialer/VoiceGatewayPanel.jsx`
- `docs/MOBILE_SIM_WEB_AUDIO_FEASIBILITY_REPORT.md` (this rewritten report)

**Modified (gateway-related):**
- `backend/.env.example`
- `backend/config.py`
- `backend/models/__init__.py` (registration; also contains pre-existing unrelated edits)
- `backend/main.py`
- `backend/integrations/ivr/service.py`
- `backend/routers/ivr.py`
- `frontend/package.json`
- `frontend/package-lock.json`
- `frontend/src/components/Dialer/MobileSimCallWidget.jsx`
- `frontend/src/components/Dialer/MobileSimCallWidget.css`

**Explicitly not modified by this feature:** `frontend/src/pages/Communication/CallLogsPage.jsx`, mobile Android sources, existing mobile-call backend modules/models, DooCTI modules, and other unrelated working-tree changes.
