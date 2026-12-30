# Call via Mobile SIM (Web -> FCM / Polling -> Android Office SIM)

This document describes the **Call via Mobile SIM** feature in WA Plus CRM, its
Firebase/Android setup, tokenless polling fallback, database changes, API
surface, permissions, known Android limits, and the physical-device test
checklist.

The feature lets an employee start a customer call from the web CRM on their
registered Android phone through the configured **Office SIM**:

```
Web CRM (chooser + live popup)
  -> FastAPI backend (auth, ownership, Office SIM snapshot, idempotency, audit)
  -> Firebase Cloud Messaging (preferred) OR tokenless background polling fallback
  -> Flutter app (foreground) / native Kotlin service (background/locked)
  -> Android Telecom + Office SIM
  -> Customer
```

**Delivery modes**

- **FCM mode (preferred):** when the backend has a Firebase service account and
  the installed Android build includes `google-services.json`, the backend sends
  data-only, high-priority FCM messages and the device uses a 30-second Flutter
  heartbeat.
- **Polling fallback mode:** builds without Firebase configuration cannot obtain
  an FCM token. They advertise the `background_polling` capability and run a
  low-priority foreground `dataSync` service that sends an authenticated
  heartbeat about every 5 seconds while the app is backgrounded or the screen is
  locked. The backend queues requests for the device's next heartbeat and the
  native coordinator applies the same foreground auto-dial / background
  Tap-to-Call routing and dedupe claims as FCM. Requests include `expires_at_ms`
  in the heartbeat response. Web **End Call** also works in polling mode: the
  backend marks the active request with `end_requested` and the polling
  heartbeat delivers it to the phone once; the call is marked ended only after
  the phone confirms it. Builds must report both `can_end_call` and the explicit
  `web_end_call` capability before the backend shows or accepts web End Call;
  older builds that ignore remote end commands stay eligible for calls but
  keep End Call hidden and receive HTTP 409 from `/end`.

**Device-originated live calls:** calls that start directly on the Android
phone — incoming calls, calls dialled in the native dialer, and in-app Mobile
SIM calls — are also reported live by the registered Android app and shown in
the same dark web live-call popup. This live channel is separate from web call
requests, is gated by device registration/consent/auth configuration, and never
writes CRM call-log history rows; the existing Android call-log sync remains
the single source of history.

Existing **Call via DooCTI** calling, ordinary mobile SIM calling, incoming call
tracking, call logs, notes/follow-ups, and the existing recording import
mechanism are unchanged. The web call icon now opens a two-option chooser:
**Call via DooCTI** and **Call via Mobile SIM**. Explicit DooCTI buttons still
dial DooCTI directly.

---

## 1. Prerequisites

- Backend running with its existing authentication, `SECRET_KEY`, Office SIM
  configuration (`employee_office_sim`) and call-log/recording modules.
- A Firebase project with an Android app registered for package
  `com.wacrm.mobile`.
- A Firebase service account authorised to send FCM HTTP v1 messages.
- Android devices signed into the CRM mobile app with an Office SIM configured.
- The backend host must be able to reach `https://fcm.googleapis.com` and the
  configured OAuth token endpoint.

Do **not** put service-account credentials or FCM tokens in the browser bundle,
source control, or mobile Dart/Flutter code.

---

## 2. Firebase configuration

### 2.1 Backend (FCM HTTP v1 sender)

Set these environment variables for the FastAPI backend:

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `FIREBASE_PROJECT_ID` | Recommended | derived from service account JSON when omitted | Firebase project ID used for the HTTP v1 endpoint. |
| `FIREBASE_SERVICE_ACCOUNT_JSON` | One of JSON/file required | empty | Full service-account JSON inline (single line or base64). |
| `FIREBASE_SERVICE_ACCOUNT_FILE` | One of JSON/file required | empty | Path to the downloaded service-account JSON file. |
| `FIREBASE_TOKEN_URI` | No | `https://oauth2.googleapis.com/token` | OAuth token endpoint for the service account. |
| `FIREBASE_HTTP_TIMEOUT_SECONDS` | No | `10` | Timeout for FCM HTTP calls. |
| `MOBILE_CALL_REQUEST_TTL_SECONDS` | No | `60` | A request is dial-able only within this window. Late FCM deliveries/reconnects are rejected. |
| `MOBILE_CALL_DEVICE_OFFLINE_SECONDS` | No | `120` | Device is treated as offline after this long without heartbeat/receipt (mobile heartbeats every ~30s). |
| `MOBILE_CALL_EXPIRY_SWEEP_SECONDS` | No | `5` | Background expiry sweep interval. |
| `MOBILE_DEVICE_CALL_STALE_SECONDS` | No | `14400` | Abandoned live device-originated call sessions older than this are finalized as `CALL_FAILED` / `SESSION_EXPIRED` by the lazy expiry check and background sweep. |
| `MOBILE_DEVICE_CALL_OFFLINE_EXPIRY_SECONDS` | No | `600` | Live device-originated call sessions are also finalized as `CALL_FAILED` / `SESSION_EXPIRED` when their device is missing, inactive/revoked, or has not checked in for this long (even before the stale timeout). |

Setup steps:

1. In the Firebase console create/select the project and add an Android app
   with package name `com.wacrm.mobile`.
2. In Google Cloud, enable the **Firebase Cloud Messaging API (V1)** for the
   project if it is not already enabled.
3. Create/download a service-account JSON key for a service account that can
   send Cloud Messaging messages (for example the Firebase Admin SDK service
   account or a role with `cloudmessaging.messages.create`, plus token creation
   permission if your organization requires impersonation).
4. Place the JSON file on the backend server (outside the web root) and point
   `FIREBASE_SERVICE_ACCOUNT_FILE` at it, or provide the single-line/base64 JSON
   in `FIREBASE_SERVICE_ACCOUNT_JSON`.
5. Keep the existing `SECRET_KEY` stable. Stored FCM tokens are encrypted with a
   key derived from `SECRET_KEY`; rotating it requires affected employees to
   re-register their device.

If Firebase is not configured, the backend still creates the request row and
shows a clear `FCM_NOT_CONFIGURED` failure in the web popup; no call is dialled.

### 2.2 Android app (`google-services.json`)

1. Download `google-services.json` for `com.wacrm.mobile` from the Firebase
   project settings.
2. Place it at:

   ```
   mobile/android/app/google-services.json
   ```

3. The Gradle build is guarded by that file:
   - When present, `com.google.gms.google-services` is applied, the Firebase
     BOM/dependency (`firebase-bom:33.7.0`, `firebase-messaging`) is added, the
     optional Kotlin source set `src/firebase/kotlin` is compiled, and
     `.firebase.RemoteCallFirebaseService` is enabled in the manifest.
   - When absent, the app still compiles/runs, the service stays disabled,
     Firebase is reported unavailable, and remote calling uses the tokenless
     background polling fallback (see section 8.8).
4. No Flutter `firebase_core` or `firebase_messaging` package is required.
   The Flutter layer talks to the native Kotlin bridge over the
   `com.wacrm.mobile/remote_call` MethodChannel.

FCM messages are **data-only, high priority** and expire at the request
deadline. Types:

- `MOBILE_CALL_REQUEST` — new remote call request with customer, employee,
  Office SIM snapshot, request status and `expires_at_ms`.
- `MOBILE_CALL_CANCEL` — sent only while the request is still pre-dial.
- `MOBILE_CALL_END` - sent only when the registered device advertised
  `can_end_call` and `web_end_call` and the request is `DIALLING`/`CONNECTED`.
  When FCM delivery is not usable (no token, push disabled, server FCM
  unconfigured or send failure), a polling-capable device receives End Call
  through the heartbeat's `active_request` instead.

FCM acceptance never marks a call as received, connected, ended, or failed on
its own; those states require authenticated mobile/Android callbacks.

If Firebase is not configured (or the device has no usable FCM token),
requests for polling-capable Android devices are queued with audit action
`MOBILE_CALL_REQUEST_QUEUED_POLLING`. A queued request stays `SENDING` until
the device confirms receipt through an authenticated heartbeat or callback.
No call is ever reported as delivered just because it was queued.

---

## 3. Database changes (additive, backward compatible)

No existing tables/rows are overwritten or deleted and no database reset is
required. FastAPI startup schema sync creates the new tables and adds the new
`call_logs` columns. For deployments where startup DDL is disabled, run from
`backend/`:

```bash
python migrations/apply_mobile_remote_call_migration.py
```

Additive objects:

- New table `employee_mobile_devices` — one active device per employee,
  device identity, encrypted FCM token + SHA-256 hash/diagnostics, consent,
  capabilities/permissions/SIM/call-state JSON, heartbeat, revocation fields.
- New table `mobile_call_requests` — idempotent `request_id`, device/employee/
  user linkage, lead/customer snapshot, Office SIM snapshot, status + history,
  failure fields, timestamps, end/cancel/FCM tracking, notes/follow-up link,
  resulting `call_log_id`.
- New table `mobile_device_calls` — live-only sessions for calls that start on
  the Android device itself, keyed by the device-generated `session_id`
  (idempotent upsert across the call lifecycle), with origin/direction,
  lead/customer snapshot, phone/contact name, timestamps, duration/outcome/
  failure fields, native call reference, Office SIM snapshot and informational
  `sim_match_status`; never linked to `call_logs` by the live endpoint.
- New nullable columns on `call_logs`:
  - `call_origin` — remote calls from the web are written as
    `Web to Mobile SIM`.
  - `remote_call_request_id` — unique request linkage (indexed) used for
    idempotent finalization.

Remote call history is written through the existing
`IVRService.log_manual_call` path using the request ID as the dedupe key, so web
and mobile history are not duplicated and recordings are attached only through
the existing recording endpoints/queue.

---

## 4. API surface

All endpoints are under `/api/mobile-calls` and require the normal CRM
authentication. Device callback endpoints additionally verify that the active
device belongs to the authenticated employee.

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/devices/register` | Register/replace the employee's active Android device. Requires `consent_granted=true`; cancels pending requests on the replaced device. |
| `POST` | `/devices/token` | Update/clear the encrypted FCM token and push-enabled flag. |
| `POST` | `/devices/heartbeat` | Report online state/call state/capabilities/permissions/SIM and return only unexpired pending work (`pending_requests` + `active_request`). Also the polling fallback transport. |
| `POST` | `/devices/unregister` | Revoke this device and cancel pending requests. |
| `POST` | `/devices/revoke` | Revoke/deactivate a device. |
| `GET` | `/devices` | List the employee's devices (tokens never returned). |
| `GET` | `/context` | Web pre-flight: lead/contact access, Office SIM readiness, registered device online/push/consent state, capability info. |
| `POST` | `/requests` | Create an idempotent call request (unique `request_id`), run pre-flight, send FCM if viable. |
| `GET` | `/requests` | List requests (filters include active-only) for recovery after refresh. |
| `GET` | `/requests/{request_id}` | Fetch one owned request (polling fallback). |
| `POST` | `/requests/{request_id}/cancel` | Cancel only while pre-dial; sends best-effort `MOBILE_CALL_CANCEL`. |
| `POST` | `/requests/{request_id}/end` | Request end of a live call only when the device supports it; dispatches `MOBILE_CALL_END` or, for polling-capable devices, queues `end_requested` on the active request. Idempotent while waiting for phone confirmation; never marks the call ended itself. |
| `GET` | `/team-targets` | List in-scope teammates with an eligible online registered Android device for callback handoff. Excludes self, inactive employees/users, missing/offline/ineligible devices, conflicts and busy devices. Admin → all active employees; managers (`SALES_MANAGER`, `SUPPORT_MANAGER`, `BD_MANAGER`) → own reporting team; other roles → same normalized department. |
| `POST` | `/requests/{request_id}/forward` | Create a **callback handoff** for a teammate (`handoff_mode=CALLBACK_HANDOFF`, `live_audio_transfer=false`) as a new request; copies customer/context and handoff note, audits `MOBILE_CALL_FORWARDED` on the source and `MOBILE_CALL_REQUESTED` on the new request. Optional `new_request_id` makes retries idempotent. Validates ownership, lead access, target scope/active/device/eligibility (403 out-of-scope, 409 self/unavailable, 404 missing). |
| `POST` | `/requests/{request_id}/interaction` | Save call notes and/or schedule a follow-up on the resulting/lead context. |
| `POST` | `/requests/{request_id}/received` | Active device acknowledges receipt or reports Tap-to-Call fallback (`WAITING_CONFIRMATION`). |
| `POST` | `/requests/{request_id}/status` | Authorise `DIALLING` (validated Office SIM + attempt ID) or record Android-call-log-evidenced `CONNECTED`. |
| `POST` | `/requests/{request_id}/result` | Finalize with Android-confirmed outcome, duration, timestamps and SIM snapshot; writes the call log idempotently. |
| `POST` | `/device-calls/events` | Live state report from the employee's active, consented Android device for a call that started on the phone itself (incoming, native dialer, or mobile app). Idempotent upsert by device-generated `session_id`; never creates call-log history. |
| `GET` | `/device-calls/active` | Active live device-originated calls for the signed-in employee (`{calls, server_time}`), used for recovery/polling. Only live calls are returned. |

Team forwarding is a **callback handoff**, not live audio transfer: Android/GSM
does not expose an API to move an active cellular call's audio to another
phone. `/forward` creates a new request for the teammate, whose own registered
phone dials the customer from its Office SIM.

Real-time web statuses are published over the existing authenticated
`/ws/notifications` socket as:

```json
{
  "type": "mobile_call_status",
  "event": "...",
  "request": { "...serialized request..." }
}
```

Canonical statuses:

`SENDING`, `REQUEST_RECEIVED`, `WAITING_CONFIRMATION`, `DIALLING`, `CONNECTED`,
`CALL_ENDED`, `CALL_FAILED`, `DEVICE_OFFLINE`, `REQUEST_EXPIRED`, `CANCELLED`.

Only states confirmed by mobile/Android callbacks are persisted and broadcast.
DIALLING authorization requires an active, unexpired request, matching Office
SIM snapshot/identity, and no active conflicting call. Expired requests, stale
reconnects, and duplicate/unauthorised callbacks are rejected and never dial.
Requests with a new `request_id` while the device is already on a call fail
with `DEVICE_BUSY` (or are blocked at dial time) without placing a second call.

Audit actions include device registration/token updates/revocations, invalid
FCM token handling, request creation/preflight results, callbacks, cancel/end,
and finalization. Device-originated call terminal transitions are audited once
as `MOBILE_DEVICE_CALL_ENDED` or `MOBILE_DEVICE_CALL_FAILED` (supersede and
stale expiry also audit and publish).

### 4.1 Device-originated live calls (incoming / native dialer / mobile app)

`POST /device-calls/events` accepts an authenticated report from the owning
employee's **active, consented** device; revoked/inactive devices and devices
without recorded consent are rejected (403/404), as are cross-employee or
cross-device `session_id` reuse and `session_id` values colliding with an
existing `MobileCallRequest.request_id` (409). Request body fields:

- `session_id` (required, device-generated lifecycle idempotency key),
  optional `event_id` (echoed in the response so the Android retry queue can
  discard only the acknowledged payload), `device_id`.
- `origin`: `DEVICE_INCOMING`, `DEVICE_OUTGOING` or `MOBILE_APP`.
  `direction`: `INCOMING`, `OUTGOING` or `UNKNOWN`.
- `status`: live `RINGING` -> `DIALLING` -> `OFFHOOK` -> `IN_CALL` (ranked in
  that order), or terminal `CALL_ENDED` / `CALL_FAILED`. `CONNECTED` is never
  accepted or inferred.
- Phone/contact fields (`phone`, `customer_phone`, `contact_name`,
  `customer_name`), timestamps (`started_at`, `ringing_at`, `dialing_at`,
  `offhook_at`, `answered_at`, `ended_at`), terminal `outcome` /
  `failure_code` / `failure_message`, `duration_seconds`,
  `duration_accuracy`, `evidence`, optional `native_call_reference`, and a
  reported SIM snapshot (`sim_account_id`, `sim_subscription_id`, `sim_label`,
  `sim_slot`, `sim_phone_number`).

Validation and state rules:

- Unsupported status/origin/direction/outcome values return 422.
- `COMPLETED` requires `duration_seconds > 0`,
  `duration_accuracy = "exact"` and `evidence = "ANDROID_CALL_LOG"` (otherwise
  422). Non-`COMPLETED` durations are forced to 0.
- `CALL_ENDED` requires `outcome` in `COMPLETED`, `MISSED`, `REJECTED`,
  `NO_ANSWER`, `BUSY` or `CANCELLED`. `CALL_FAILED` defaults to outcome
  `FAILED` and failure code `CALL_FAILED_ON_DEVICE`, and rejects `COMPLETED`.
- Events are idempotent upserts by `session_id`. Terminal states are final;
  stale/regressive transitions are ignored with HTTP 200 `accepted=false` and
  reason `STALE_EVENT` or `ALREADY_TERMINAL` (no state or history change).
- Only a **new live session** supersedes older active device sessions on the
  same device (the old session becomes `CALL_FAILED` with failure code
  `SUPERSEDED`, audited and broadcast). A terminal event for an unknown or older
  session never supersedes a newer live session.
- Live sessions with no accepted event for `MOBILE_DEVICE_CALL_STALE_SECONDS`
  (default 14400s = 4h) expire to `CALL_FAILED` / outcome `FAILED` / failure
  code `SESSION_EXPIRED` (lazily on endpoint access and in the background
  expiry sweep, audited and broadcast).
- Live sessions also expire to `CALL_FAILED` / `SESSION_EXPIRED` when their
  device is missing, inactive/revoked, or has not checked in for
  `MOBILE_DEVICE_CALL_OFFLINE_EXPIRY_SECONDS` (default 600s).
- Heartbeat reconciliation: heartbeats own `device.call_state`. When two
  consecutive IDLE heartbeats at least 10s apart arrive, any live session on
  that device whose last accepted event predates the first IDLE heartbeat is
  finalized as `CALL_FAILED` / outcome `FAILED` / failure code `DEVICE_IDLE`
  (audited and broadcast). This clears the live web popup when the final
  terminal event was lost (for example OEM battery restrictions or a killed
  process). A live session with activity newer than the confirmed IDLE
  timestamp is left open and restarts the confirmation window, so a late
  terminal event still wins.
- An accepted event touches only `device.last_seen_at` / `updated_at`; it does
  not overwrite the heartbeat-owned `device.call_state`.

Server-side resolution and privacy rules:

- Lead/customer resolution uses **only the reported phone number** on the
  server: it is validated, matched to an existing lead via
  `find_existing_lead_by_phone`, authorized for the current user, and optionally
  matched to an accessible customer. Client-supplied `lead_id` is ignored. The
  client-provided name is used only as a fallback when no lead/customer name is
  resolved.
- The current `OfficeSimMapping` is snapshotted on a new session and used to
  compute informational `sim_match_status` (`VERIFIED`, `NOT_OFFICE_SIM`,
  `OFFICE_SIM_NOT_CONFIGURED`, `OFFICE_SIM_UNVERIFIED`, `UNKNOWN`). Mapping
  values are never copied into the reported `sim_*` fields, so the web shows
  what the phone actually reported alongside the verification result.

Real-time updates are published over the same authenticated
`/ws/notifications` socket to the owning user:

```json
{
  "type": "mobile_device_call",
  "event": "DIALLING",
  "call": { "...serialized device call..." }
}
```

`POST /device-calls/events` responds with
`{accepted, reason, message, event_id, call, server_time}`. Device-originated
sessions are live-only: the endpoint **never** creates or updates CRM
`call_logs` rows; the existing Android call-log sync remains responsible for
call history. Web-only request actions (`can_cancel`, `can_end_call`,
`end_requested`) are always false for these sessions.

---

## 5. Web employee experience

- Clicking a call icon opens the chooser with **Call via DooCTI** (when the
  DooCTI softphone is available) and **Call via Mobile SIM**. Explicit DooCTI
  buttons bypass the chooser.
- Before creating a request, the widget checks `/context` and clearly explains
  blockers such as no registered device, revoked device, missing consent, push
  disabled, offline device, missing/unverified Office SIM, or an FCM problem.
- While a request/call is active, the popup switches to a dark in-call layout
  matching the Android app (SIM pill, contact initials/name/number, real status
  and duration, actual controls). It shows customer name/number, employee name,
  calling method, registered device, Office SIM, current confirmed status,
  status history, confirmed duration when available, and clear failure
  guidance.
- **Cancel** is available only while the request is pre-dial.
- **End Call** is shown only when the request has `can_end_call=true` (the
  device reported both `can_end_call` and `web_end_call`, and FCM delivery is
  ready or polling is supported) and the call is `DIALLING`/`CONNECTED`.
  Dispatching the command shows "End Call requested - waiting for phone" and
  does not locally fake `CALL_ENDED`; the screen updates only after the Android
  phone confirms the real result. This includes tokenless polling devices
  (request queued via heartbeat) and falls back to polling when FCM delivery
  fails. Devices or older app builds that do not support remote End Call show
  an honest note to end the call on the phone; `/end` returns HTTP 409.
- **Team callback handoff** is available while `DIALLING`/`CONNECTED`. The user
  picks an eligible in-scope teammate and optional note; the UI explicitly
  states that live call audio is not transferred and that the teammate will
  place a new callback from their own registered Android phone. Network retries
  reuse the same `new_request_id` so a handoff is not duplicated.
- Notes and follow-up scheduling reuse existing call-note/follow-up APIs. A
  **View Call Logs** link opens the existing call history page, where the
  remote call appears once with source `Web to Mobile SIM`.
- WebSocket updates are primary; polling/recovery runs as a fallback while a
  request is active or after refresh. The popup never invents status changes.
- **Device-originated live calls** (incoming calls, calls dialled in the native
  dialler, and in-app Mobile SIM calls that do not belong to a web request) open
  the same dark live-call popup and are clearly labelled
  **Incoming mobile call**, **Dialled on mobile** or **Mobile app call**. The
  popup shows direction, registered device, the reported SIM snapshot,
  informational SIM verification (`VERIFIED`, `NOT_OFFICE_SIM`,
  `OFFICE_SIM_NOT_CONFIGURED`, `OFFICE_SIM_UNVERIFIED`, `UNKNOWN`), live
  status, status history, outcome/failure guidance, and duration. Elapsed time
  runs only during `OFFHOOK`/`IN_CALL` (measured from `offhook_at`); a terminal
  duration is shown only when `duration_confirmed=true` (exact positive Android
  Call Log evidence), otherwise it is labelled **Not confirmed**. Web-only
  request actions (cancel, end, handoff, notes, follow-up) are hidden; the
  popup tells the employee to control the call on the phone.
- Device-call updates are delivered as WebSocket `mobile_device_call` events,
  with recovery from `GET /device-calls/active` on mount/focus, a 10-second idle
  poll, and a 2.5-second poll while a live device call is displayed. A live web
  call request keeps display priority over a device call. Terminal device-call
  cards are auto-dismissed after 10 seconds and can also be dismissed with the
  X/Dismiss button; terminal events for unknown/old sessions never open or
  replace a newer live call. Device calls never write call-log rows from the
  live channel — use **View Call Logs** after the normal Android sync.

---

## 6. Mobile setup and consent

1. Sign in to the CRM on the Android phone and configure the Office SIM
   (existing Office SIM setup flow). Dual-SIM devices are supported; the
   configured Office SIM is always used and the app never auto-switches to a
   personal SIM.
2. Open **Settings -> Remote Calling**.
3. Review and accept the explicit remote-calling consent. Registration is
   rejected without consent.
4. Grant the requested Android permissions and verify the Office SIM, device,
   notification, battery and Firebase status shown on the screen.
5. Tap **Enable remote calling**. The app registers the device ID, employee,
   capabilities, permissions and SIM state (plus an encrypted FCM token when
   Firebase is available), then sends heartbeats while signed in.
   - With usable FCM, heartbeats run every 30 seconds.
   - In polling fallback mode (no FCM token / Firebase unavailable), the app
     registers with `background_polling=true`, starts the persistent
     low-priority **"Remote calling is on"** foreground notification, and sends
     a heartbeat about every 5 seconds (Flutter while the app is open; the
     native foreground service while backgrounded or locked).
6. Keep WACRM installed, signed in and allowed to run in the background. Set
   battery usage to **Unrestricted** so Android does not stop the polling
   service. If the device is replaced, re-register; the previous active device
   is revoked and its pending requests are cancelled. With a synced auth
   config, consent recorded and the device registered, the app also reports
   live calls that start directly on the phone (incoming, native dialler and
   in-app Mobile SIM) to the web popup; see sections 4.1 and 8.10.
7. Logging out, disabling remote calling, or revoking the device clears local
   remote-call config/notifications and any queued live device-call events,
   stops the polling service and invalidates the device server-side on a
   best-effort basis. Stale FCM messages/heartbeat responses received after
   logout/revocation are discarded and cannot dial; the server also rejects
   live device-call reports from revoked devices.

---

## 7. Android permissions

Declared in `mobile/android/app/src/main/AndroidManifest.xml`:

| Permission | Why it is needed |
| --- | --- |
| `CALL_PHONE` | Place the outbound call directly on the Office SIM. |
| `READ_PHONE_STATE` | Detect SIM slots/subscriptions and observe call state/busy state. Required for remote calling. |
| `READ_CALL_LOG` | Obtain Android-confirmed call state and exact talk duration after the call. This is a Google Play restricted permission; declare/request it only if the app's Play use case qualifies, otherwise the store submission may be rejected. |
| `READ_PHONE_NUMBERS` | Optional display/verification of SIM numbers on Android 8+. |
| `READ_MEDIA_AUDIO` (Android 13+) / `READ_EXTERNAL_STORAGE` (≤ Android 12) | Optional: import recordings already produced by the OEM dialer/recorder through the existing recording pipeline. WACRM never records calls itself. |
| `POST_NOTIFICATIONS` (Android 13+) | High-priority Tap-to-Call fallback notification and cancellation action. |
| `ANSWER_PHONE_CALLS` (Android 9+) | Optional: enables the web **End Call** command via `TelecomManager.endCall()` where the OS/OEM allows it. Without it the app reports `can_end_call=false`. App builds that execute web-triggered end commands also advertise the explicit `web_end_call=true` capability; older builds without it keep web End Call hidden and receive HTTP 409 from `/end`. |
| `FOREGROUND_SERVICE` | Required for the tokenless background polling fallback foreground service (Android 9+). |
| `FOREGROUND_SERVICE_DATA_SYNC` | Required on Android 14+ for the polling fallback's `dataSync` foreground service type. |
| `WAKE_LOCK` | Lets the polling service hold a partial wake lock so heartbeats continue briefly while the screen is off/locked. |

Existing permissions (internet, network state, location, boot-completed) are
unchanged. Runtime permission requests and status are reported back to the
settings screen; denied required permissions prevent enabling/dialling with an
explicit `PERMISSION_DENIED`-style error. On Android 13+ the persistent
polling notification can still be posted without `POST_NOTIFICATIONS` on some
builds, but the Tap-to-Call fallback notification requires notification
permission (and an enabled channel). Android 15+ limits `dataSync` foreground
services to a cumulative daily runtime; if the system stops the service, the
settings screen shows background polling as not running until the app is
reopened/full charge resets the allowance.

### Battery / OEM background settings

The settings screen links to Android notification settings and battery
optimization settings. On OEM skins, also allow autostart/background activity
where available (see the matrix below). Even with these settings, Android and
OEM policies may still block automatic background dialling; the app then uses
the **Tap to Call** notification fallback rather than silently failing or
switching SIMs.

---

## 8. Android-limited functionality and honest limitations

1. **Automatic dialing in foreground vs background/locked**
   - Foreground (app open, engine attached, device unlocked): the FCM data
     message is forwarded to Flutter, which performs local pre-flight checks,
     calls `/received`, requests `DIALLING` authorization from the backend, and
     only then dials on the Office SIM.
   - Background or locked: Android/OEM restrictions may prevent automatic
     dialling. The native service posts a high-priority notification
     **"Call via Mobile SIM — Tap to Call"** with the customer name/number and
     a Cancel action. Tapping it opens the app with the request ID; the app
     performs the same authorization and dials only if the request is still
     valid and unexpired. Notifications time out at the request expiry.
   - If notification permission is denied or the channel is disabled, the
     fallback cannot be shown; the web side reports device/push problems
     clearly. `WAITING_CONFIRMATION` is never auto-dialled by heartbeat or
     foreground reconnect; only an explicit notification tap triggers it.

2. **No reliable live answer detection**
   - Android's public APIs only expose dialing/off-hook states (`OFFHOOK`),
     which do not prove the customer answered. The CRM therefore never emits a
     fake `CONNECTED` state from `OFFHOOK` alone.
   - `CONNECTED` is emitted only when the mobile reports positive call evidence:
     Android call-log evidence (`connected_evidence = ANDROID_CALL_LOG`) with a
     positive duration/timestamps, or an exact-duration positive native result.
     If Android cannot provide call-log evidence, the result is finalized as
     `CALL_FAILED` (`CALL_LOG_UNAVAILABLE`) rather than inventing a connected
     duration.

3. **End Call availability**
   - Web End Call is available only when the device reported `can_end_call`
     (API 28+ and `ANSWER_PHONE_CALLS` granted) **and** the explicit
     `web_end_call=true` capability from an app build that handles remote end
     commands, and the request is `DIALLING`/`CONNECTED`. The backend
     dispatches `MOBILE_CALL_END` over FCM when delivery is ready. For
     polling-capable devices (including when the FCM token/push is invalid,
     the server FCM sender is unconfigured, or the FCM send fails) the backend
     marks the request `end_requested` and the next authenticated heartbeat
     carries the active request with `end_requested=true` (audited
     `MOBILE_CALL_END_REQUESTED`; repeat `/end` calls are idempotent). Invalid
     tokens are cleared and audited as `MOBILE_DEVICE_TOKEN_INVALID`.
   - Older app builds still report native `can_end_call` (preserved in raw
     device capabilities) and `background_polling`, but omit `web_end_call`.
     They stay eligible for call requests; those requests are stored with
     `device_can_end_call=false` / `can_end_call=false`, and `/end` returns
     HTTP 409 ("This Android device/version does not allow the web to end the
     call. End the call on the phone."). This prevents the web from queuing end
     commands an older APK would silently ignore.
   - The Android runtime calls `TelecomManager.endCall()` only for the tracked
     live call and persists a one-time claim (`end_requests_claimed`) only after
     Telecom accepts the end; polling/heartbeat retries until then so a
     background poll while the UI manager is detached is not swallowed. Some
     OEMs still reject it; the UI/backend never fake `CALL_ENDED` and wait for
     the real Android result. Foreground Flutter also handles the heartbeat
     `active_request.end_requested` via `endRemoteCall` once per request id.
     Non-polling devices keep the existing HTTP error behavior.

4. **Office SIM enforcement**
   - The backend snapshots the configured Office SIM at request time; the app
     verifies the mapping, installed SIM and SIM identity before `/received` and
     `/status DIALLING`. Mismatch/unavailable/missing mapping returns explicit
     errors (`OFFICE_SIM_UNAVAILABLE`, `OFFICE_SIM_MISMATCH`,
     `OFFICE_SIM_CHANGED`) and never falls back to a personal SIM.
   - Calls are blocked when the device already has an active/ringing/off-hook
     call (`DEVICE_BUSY`/`CALL_IN_PROGRESS`), when the request is expired, or
     when the request was cancelled/revoked.

5. **Expiry and stale messages**
   - Requests expire after `MOBILE_CALL_REQUEST_TTL_SECONDS` (default 60s)
     before `DIALLING`. The backend lazily and periodically sweeps expired
     requests, and rejects late/stale callbacks even if an FCM message arrives
     after expiry or after reconnect. `expired`/`cancelled` requests never
     return `should_dial=true`.

6. **Recordings**
   - The feature only enqueues recording uploads through the existing
     `RecordingUploadService`/recording API using the returned `call_log_id`
     when the confirmed call had positive duration. There is no fake recording
     or direct audio capture. On devices where the dialer is Google Phone,
     recordings remain in app-private storage and require the existing manual
     Share/file-picker import path (see
     `docs/ANDROID_CALL_RECORDING_DEVICE_COMPATIBILITY.md`).

7. **Invalid numbers / no network / token issues**
   - Invalid phone numbers are rejected before creating a request (HTTP 400,
     no request row).
   - Missing/invalid FCM tokens clear the stored token, disable push for that
     device, audit `MOBILE_DEVICE_TOKEN_INVALID`, and surface a clear failure;
     the employee must re-enable/re-register after fixing Firebase.
   - Offline device/no internet shows `DEVICE_OFFLINE` or failed delivery with
     clear web guidance; no status is guessed.

8. **Tokenless background polling fallback (no Firebase config)**
   - When the backend has no FCM sender configured or the device has no usable
     FCM token, a device that advertises `background_polling=true` remains
     eligible. The backend queues the request and returns it in the device's
     next authenticated `/devices/heartbeat` response (about 5 seconds).
   - The native `RemoteCallPollingService` is an ongoing `dataSync` foreground
     service with a low-importance persistent notification. It acquires a
     partial wake lock, polls while the app is backgrounded or the screen is
     locked, skips network polls while Flutter's foreground heartbeat is active,
     and stops on logout/disable/401/403/404 or inactive config.
   - Polled requests go through the same `RemoteCallRuntime` route as FCM:
     unlocked foreground requests auto-dial after backend `DIALLING`
     authorization; background or locked requests post the high-priority
     **Tap to Call** notification and dial only after the user taps it while the
     request is still valid.
   - FCM remains preferred: when a usable FCM token and backend sender are both
     available, the backend uses FCM and ignores polling fallback. Enabling
     polling uses more battery than FCM; battery optimization/autostart settings
     must be relaxed, and OEMs may still stop the service under extreme battery
     savers. The device is treated offline after
     `MOBILE_CALL_DEVICE_OFFLINE_SECONDS` without heartbeat.
   - Polling-capable devices report `can_end_call=true` only when the app
     supports `TelecomManager.endCall()` **and** advertises `web_end_call`;
     raw device `capabilities.can_end_call` remains the native capability for
     diagnostics. A web `/end` marks `end_requested` on the active request;
     `RemoteCallPollingService` handles `active_request.end_requested` before
     pending requests, and `RemoteCallRuntime` invokes
     `TelecomManager.endCall()` once per request id. The web shows "End Call
     requested - waiting for phone" until the phone confirms the real call
     result.

9. **Team callback-handoff forwarding (not live audio transfer)**
   - Android/GSM does not allow a live cellular call's audio to be transferred
     between devices. "Forwarding" therefore creates a **callback handoff**: the
     teammate receives a new `MobileCallRequest` for the same customer with the
     source notes plus a `[CALLBACK_HANDOFF ...]` marker and explicit
     "live audio not transferred" text. The teammate's own registered Android
     phone dials the customer as a new outbound call from its Office SIM.
   - The calling employee's current call is not transferred, muted, merged or
     ended by a handoff. The response carries `handoff_mode=CALLBACK_HANDOFF`,
     `live_audio_transfer=false`, `handoff_queued` and an honest message. If
     dispatch fails, the new request is persisted as `CALL_FAILED` with
     `handoff_queued=false` rather than claiming success.
   - Target scope: Admin can hand off to all active employees; `SALES_MANAGER`,
     `SUPPORT_MANAGER` and `BD_MANAGER` to their reporting team; other roles to
     same normalized department peers. The caller themselves, inactive
     employees/users, missing/offline/ineligible devices, conflicting active
     calls and targets failing eligibility checks are excluded. Out-of-scope
     targets return 403.
   - Retrying with the same optional `new_request_id` returns the existing
     handoff request without re-dispatching. Lead/customer access and source
     request ownership are validated on every call.

10. **Device-originated live call reporting (incoming / native dialler / mobile app)**
    - The existing `CallStateReceiver` keeps its `wacrm_call_state` saw-call
      tracking and 8-second one-off history sync scheduling, and additionally
      dispatches live reporting through `goAsync()` only when the native config
      has auth config, `consent=true` and `registered=true`
      (`RemoteCallStore.Config.canReportDeviceCalls`). IDLE still reaches live
      reporting even when the saw-call flag is false, so a session whose
      earlier broadcast was missed can still be finalized. Logged-out,
      consent-less or unregistered devices do not report; the server
      independently rejects revoked, inactive or consent-less devices
      (403/404).
    - `DeviceCallLiveReporter` uses a persistent coalescing queue keyed by
      device-generated `session_id` with an `event_id`, prunes entries older
      than 24 hours, and replaces an older queued state for the same session
      with the latest state (a terminal event still supersedes everything), so
      reconnecting after an offline period sends the most useful state. Flushes
      run from native/Flutter lifecycle hooks (config save, app resume,
      settings, registration and heartbeat/polling).
    - Phone-state receiver events serialize processing and keep the `goAsync()`
      `PendingResult` open until a short bounded POST attempt (2s connect / 3s
      read, 5s per-broadcast budget, 9s safety finish) completes or gives up.
      This ensures RINGING / IN_CALL normally reach the server while the
      broadcast still holds foreground process priority instead of being
      frozen/killed after only a local queue write; a failed attempt remains
      queued for the next flush. Receiver sessions older than the 15s duplicate
      window are not treated as the same ringing call, and a managed-call
      marker only suppresses receiver reporting while the live
      `MobileSimCallManager` actually tracks that exact session.
    - Flush retry rules: HTTP 2xx (accepted, stale or already terminal) removes
      only that exact `event_id` from the queue; non-retryable 4xx rejections
      (except 401, 408 and 429) drop that event; HTTP 0/network, 401, 408, 429
      and 5xx stay queued for retry. Flushing requires a valid auth/consent/
      registered config, and logout/disable/revoke clears the local queue.
    - Outgoing calls dialled in the native dialler report `DEVICE_OUTGOING`,
      incoming calls report `DEVICE_INCOMING`, and non-remote calls placed by
      the in-app dialler report `MOBILE_APP`. For in-app calls the manager
      synchronously writes a managed-call marker before starting the call,
      emits `DIALLING`, emits `OFFHOOK` on the first off-hook transition, and
      clears the marker plus emits the terminal event from the result map; the
      receiver suppresses duplicate reporting for the marked session. Calls
      that belong to a web request (`isRemoteCall`) skip this channel and stay
      on the existing request flow.
    - Terminal reporting looks up the matching Android CallLog row up to 4
      attempts (~800 ms apart, with `CallLog` timestamp skew tolerance).
      `COMPLETED` is sent only with a positive `duration_seconds`,
      `duration_accuracy="exact"` and `evidence="ANDROID_CALL_LOG"`; if the call
      connected but CallLog evidence is missing/unavailable the result is
      reported conservatively as `CALL_FAILED` (`CALL_LOG_UNAVAILABLE`) or a
      non-completed outcome rather than inventing connected duration. There is
      never a live `CONNECTED` state for device calls: live statuses are
      `RINGING`/`DIALLING`/`OFFHOOK`/`IN_CALL`, terminal statuses are
      `CALL_ENDED`/`CALL_FAILED`.
    - This channel is best-effort: OEM battery/background restrictions, process
      death or missing `READ_CALL_LOG` can delay or drop live updates. The web
      recovers from `/device-calls/active`; abandoned sessions expire
      server-side to `CALL_FAILED` / `SESSION_EXPIRED` after
      `MOBILE_DEVICE_CALL_STALE_SECONDS` (and earlier when the device is
      inactive/revoked or offline for `MOBILE_DEVICE_CALL_OFFLINE_EXPIRY_SECONDS`),
      while consecutive confirmed IDLE heartbeats close sessions whose terminal
      event was lost as `CALL_FAILED` / `DEVICE_IDLE` without requiring an app
      update. The existing Android call-log sync remains the only writer of CRM
      call-log history.

---

## 9. Device compatibility matrix

> **Status: implementation targets all listed OEMs, but no physical-device
> tests for this remote-call feature were run in the local development
> environment. Treat the table as configuration guidance and verification
> checklist, not as a claim of device testing.**

| OEM / skin | Expected automatic dial | Background/locked expectation | Recommended settings / notes |
| --- | --- | --- | --- |
| Samsung (One UI) | Yes in foreground with permissions + Office SIM | Often requires notification tap if screen locked/background restricted | Settings -> Apps -> WACRM -> Battery -> **Unrestricted**; ensure "Remote CRM calls" notification channel is enabled; disable "Put unused apps to sleep". |
| Redmi / Xiaomi (MIUI / HyperOS) | Yes in foreground; background may be blocked by MIUI | High chance of Tap-to-Call fallback when locked/background | Enable **Autostart**, Battery saver -> **No restrictions**, lock WACRM in recents; allow notifications; Google Phone vs MIUI dialer affects recording import only. |
| Vivo (Funtouch OS / OriginOS) | Yes in foreground with permissions | May require Tap-to-Call if background power policy is strict | Settings -> Battery -> Background power consumption management -> allow WACRM; enable Autostart; allow notifications/lockscreen notifications. |
| Oppo (ColorOS) | Yes in foreground with permissions | May require Tap-to-Call under battery optimization | Enable Auto-launch / Allow background activity; Battery optimization -> Don't optimize; enable notification channel. |
| Realme (realme UI) | Yes in foreground with permissions | May require Tap-to-Call under battery optimization | Allow Auto-launch and background activity; disable battery optimization for WACRM; allow notifications. |
| OnePlus (OxygenOS) | Yes in foreground with permissions | Generally works in background; battery optimization can still delay FCM | Battery -> Don't optimize; allow background activity/notifications; check notification channel importance. |

General checks for every OEM:

- Android 13+: grant **Notifications** (`POST_NOTIFICATIONS`) and verify the
  "Remote CRM calls" channel is high importance and not silenced.
- Verify **Phone** (`CALL_PHONE`, `READ_PHONE_STATE`), call-log access
  (`READ_CALL_LOG`), and optionally `ANSWER_PHONE_CALLS` in the Remote Calling
  settings screen.
- Disable per-app data restriction / data saver for WACRM so FCM, callbacks and
  live device-call reports reach the app.
- Keep WACRM installed and signed in with remote-calling consent granted and
  the device registered; live device-call reporting stops when logged out,
  consent is removed or the device is revoked, and queued events are cleared
  locally on logout/revoke. Phone-state reporting also relies on Android
  background delivery, so OEM battery/autostart settings affect incoming-call
  popup timing.
- Keep the Office SIM enabled and the configured SIM identity unchanged; if
  the SIM/mapping changes, re-verify in the app to obtain a fresh snapshot.
- Recording automatic import depends on the OEM dialer/recorder exposing files
  to MediaStore/SAF; Google Phone always requires manual Share import.

---

## 10. Verification performed (2026-12-21)

Verification ran against an **isolated local backend and SQLite database**
(`http://127.0.0.1:8000`, reachable from the phone via
`adb reverse tcp:8000 tcp:8000`), never against production data. Device:
Samsung SM-E135F (`RZ8W904AJHV`), Android 14, app version 1.0.3
(versionCode 4), Office SIM Airtel FastLane (`subId:1`, slot 1). Test account:
`support@chnindia.com`; only test number: `9344640682`. Firebase/FCM was not
configured locally, so the live runs exercised the **tokenless background
polling fallback**.

### Automated checks

- Backend (re-run after the final concurrency fix):
  `python -m unittest tests.test_mobile_remote_calls
  tests.test_mobile_call_attempt tests.test_mobile_call_dedupe
  tests.test_mobile_recording tests.test_lead_assignment_notifications
  tests.test_office_sim tests.test_support_team_call_logs
  tests.test_support_history_coverage` — **157 tests passed** (39
  remote-calling tests + 118 related regression tests).
- Earlier implementation checks: `flutter analyze` on the modified
  remote-calling files, `flutter test` (113 tests), frontend `npm run build`
  and scoped `oxlint` for the remote-calling files. A release APK
  (1.0.3 / versionCode 4) was built and installed on the test device.
- `src/firebase/kotlin/RemoteCallFirebaseService.kt` was not compiled or
  exercised locally because `google-services.json` / Google Maven were not
  available.

### Live end-to-end results

**PASS**

- **Foreground auto-dial through Office SIM** (`e2e-fg-1`, `e2e-fg-2`):
  app open and foregrounded; request delivered, Android confirmed dialling,
  connected and ended, and the app posted results automatically. `e2e-fg-2`:
  create 10:50:28.862 -> received 10:50:33.830 -> dialling 10:50:33.911 ->
  connected 10:50:45.506 -> ended 10:50:49.506 -> `CALL_ENDED` 10:50:51.296,
  duration 4 s, call log 2 `COMPLETED`. Office SIM used:
  `subId:1` / slot 1 / Airtel FastLane. Live WebSocket events for user 7:
  `sending -> request_received -> dialling -> connected -> call_ended`; no
  events for user 8.
- **Background fallback while unlocked** (`e2e-bg-2`): app backgrounded on the
  launcher. Request stayed `WAITING_CONFIRMATION`
  (`ANDROID_BACKGROUND_OR_LOCKED`) with no dial and no call log for ~39 s until
  the ADB tap on the notification. Tap at 10:57:21.605 -> `DIALLING`
  10:57:22.302 -> connected 10:57:27.186 -> ended 10:57:29.186 (2 s) ->
  `CALL_ENDED` 10:57:30.968, call log 4 `COMPLETED`. Exactly one WebSocket
  event per transition and one audit entry per transition; both native and Dart
  `/result` posts returned 200 but produced one finalisation.
- **Locked-screen fallback** (`e2e-lock-2`): device dozing with
  `mDreamingLockscreen=true` and a secure keyguard (`secure=true`). Request was
  created while locked, reached `WAITING_CONFIRMATION`, and did **not**
  auto-dial. The lock-screen notification showed "Call via Mobile SIM -
  Chandra Mohan", "E2E Test Customer - 9344640682", and **Tap to Call** /
  **Cancel** actions. Because the keyguard is secure, ADB-injected input was
  ignored; a physical finger tap on the lock-screen notification triggered
  `REMOTE_CALL_LAUNCH` -> dialling 11:01:33.346 -> connected 11:01:37.442 ->
  ended 11:01:44.442 (7 s) -> `CALL_ENDED`, call log 6 `COMPLETED`, Office SIM
  `subId:1`. The device was not unlocked and did not auto-dial on its own. An
  earlier run (`e2e-lock-1`) confirmed the same distinction: its dial was
  preceded by a kernel `Btn_touch` physical tap, not ADB input.
- **Tokenless polling fallback delivery**: foreground service
  `RemoteCallPollingService` kept a low-priority notification and polled about
  every 5 s while paused/backgrounded/locked. `/context` reported
  `push_configured=false`, `background_polling=true`, `online=true`,
  `eligible=true`, `can_place_call=true`. Request delivery took about 3-5 s.
- **Duplicate `request_id` idempotency**: creating the same `request_id` again
  returned **200** (not 201) with the same row id and `created_at`, regardless
  of whether the request was still `SENDING`, `WAITING_CONFIRMATION`,
  `CANCELLED`, or terminal. No duplicate audit rows, requests, or dials were
  created.
- **Web cancel before dial** (`e2e-cancel-2`): first create 201 / duplicate
  200, device reached `WAITING_CONFIRMATION` at 11:04:39.565; web `/cancel`
  returned 200 at 11:04:39.608 -> `CANCELLED`, failure code
  `CANCELLED_BY_EMPLOYEE`, `can_cancel=false`. Repeat cancel and re-create
  both returned 200 `CANCELLED`; DB had one request row, zero call logs, and
  exactly one each of `REQUESTED`, `QUEUED_POLLING`, `WAITING_CONFIRMATION`,
  and `CANCELLED` audits. A later physical tap on the stale notification at
  11:04:43.956 made the app fetch the request, see `CANCELLED`, clear the
  notification, and **not dial**. Only that stale notification remains until
  tapped or its expiry timeout fires; polling mode does not proactively remove
  it on web cancel.
- **End Call / cancel gating**: polling mode advertises
  `device_can_end_call=false` and the settings UI shows "End Call from web:
  Unavailable in polling mode - end on phone". `/end` on a live or completed
  request returned **409** with "Push notifications are unavailable on the
  device, so the end command cannot be delivered. End the call on the phone."
  (or "Only a call that is currently dialling or connected can be ended from
  the web." for completed/cancelled requests). `/cancel` on an in-progress call
  returned **409**; `/cancel` on an already finished request returned **409**;
  `/cancel` on a cancelled request is idempotent **200**.
- **Request expiry and late callbacks** (`e2e-expire-1`, run with temporary
  local settings `MOBILE_CALL_REQUEST_TTL_SECONDS=10`,
  `MOBILE_CALL_DEVICE_OFFLINE_SECONDS=12`): created while locked at
  11:06:37.706 -> `WAITING_CONFIRMATION` 11:06:42.498 -> `REQUEST_EXPIRED`
  11:06:50.034, no dial, no call log. Device notification auto-timed out at
  11:06:47.800 and the lock-screen shade contained no remote-call card. Late
  `/received` and `/status` calls returned 200 `accepted=false`,
  `reason=REQUEST_EXPIRED`, `should_dial=false`; late `/result` returned
  **409**; DB remained `REQUEST_EXPIRED` with zero call logs.
- **Device offline** (temporary 12 s threshold): app force-stopped at
  11:07:29.683 (last heartbeat 11:07:27.903); create at 11:07:49.952 returned
  201 `DEVICE_OFFLINE` with `failure_code=DEVICE_OFFLINE`, message "The
  registered Android device is offline. Open the mobile app and check its
  internet connection.", `can_cancel=false`, no dial/call log, and single
  `MOBILE_CALL_REQUESTED` / `MOBILE_CALL_REQUEST_BLOCKED` audits. The app was
  then reopened and came back online with a fresh heartbeat; backend was
  restored to defaults (TTL 60 s, offline threshold 120 s).
- **Cross-employee isolation**: second employee (`crosscheck@example.test`,
  user 8) received 403 for every access/cancel/end/interaction attempt on
  support's requests and context, 403 for using support's device in heartbeat,
  token, revoke, unregister, `received`, `status`, `result`, and create
  attempts, 403 creating a request against support's lead, 409 reusing
  support's `request_id`, and empty lists for their own requests/devices.
  Zero requests/audits were created for user 8 and support's device row was
  unchanged.
- **Status sync, duration and call history**: request status history and
  real-time WebSocket events matched device callbacks; call logs recorded
  `MOBILE_SIM` / `Web to Mobile SIM`, Office SIM `subId:1` / slot 1, native
  call references, `COMPLETED`/`NO_ANSWER`, and durations. **Limitation:** a
  later device call-history sync can overwrite the call log's `started_at`,
  `answered_at`, `ended_at`, and notes with the device's own timestamps/text;
  the duration is preserved and the corresponding call request timestamps
  remain accurate.
- **Bugs fixed after live testing**:
  - WebSocket `mobile_call_status` payloads containing `datetime` values could
    fail serialization; payloads are now JSON-encoded with `jsonable_encoder`
    and the WS sender drops non-JSON messages without detaching sockets.
  - Native `/result` posts omitted `device_id` and returned 422; native payloads
    now include `device_id`.
  - Concurrent native + Dart `/result` posts could race through finalisation;
    admin/IVR finalisation now runs under a per-employee ingestion lock
    (`mobile_call_ingestion_lock`: RLock for SQLite/non-MySQL, MySQL
    `GET_LOCK`). Subsequent dual-post runs returned 200 on both posts with one
    finalisation, one audit sequence, and one call log.

**NOT VERIFIED**

- **Live FCM delivery, FCM cancel/end, and End Call via FCM** — requires a real
  Firebase project, live service account, and `google-services.json`. The
  polling End Call fallback and team callback handoff added later are covered
  by automated tests; live on-device polling End Call requires installing the
  new APK (see the follow-up note below).
- **Call recording import** — the app reported `recordingUrl=null` /
  `RECORDING_UNAVAILABLE` on this build/device and the UI showed pending /
  unavailable. Samsung's "Call recorded / Recording saved in internal storage"
  notification comes from the OEM dialer recorder and was not imported by the
  app.
- **True long-conversation / customer-answer semantics** — the only allowed
  test number (`9344640682`) is the Office SIM's own caller ID, so test calls
  were self-calls that ended after 2-7 s or `NO_ANSWER`. These verify dial
  routing and native result/status callbacks, not a sustained answered call
  with another party.
- **Other OEMs and device-restriction scenarios** — Redmi/Xiaomi, Vivo, Oppo,
  Realme, OnePlus, Google Phone; reboot persistence; battery saver/autostart
  kills; revoked/unverified/mismatched Office SIM; busy device; permission
  denied at runtime; token expiry. Several are unit-covered only.
- **Production rollout** — production database, endpoints, and deployment were
  not touched; no commit, push, or deploy was performed. The working tree
  includes pre-existing Support Manager changes and `.tmp_ops_inspect.yml` and
  all new changes remain uncommitted.

### Physical test checklist

1. Register device with consent and all required permissions; confirm settings
   screen shows device, Office SIM, Firebase availability, token present,
   notifications, battery optimization status, and delivery mode.
2. Start a web call with the phone unlocked and app foregrounded: expect
   `Sending -> Request received -> Dialling -> Connected (only when Android
   confirms) -> Call ended`, one call-log row with source `Web to Mobile SIM`.
3. Repeat with app backgrounded, then locked: confirm Tap-to-Call notification,
   no automatic dial until tapped, notification expiry/cancel works.
4. Repeat after applying OEM battery/autostart settings and after reboot.
5. Test cancel while pending, End Call (only when capability shown — in polling
   mode this uses queued heartbeat `end_requested`), team callback handoff,
   notes/follow-up, call log link, and recording availability.
6. Test failure cases: device offline/airplane mode, revoked/logged-out device,
   unconfigured/mismatched Office SIM, device on another call, denied
   permissions, notification channel disabled, expired request (wait past TTL),
   invalid number.
7. Verify logout/revoke invalidates the device and stale pushes do not dial.

### Follow-up implementation: dark in-call UI, polling End Call, callback handoff

Changes added after the verification run above:

- **Backend** (`backend/routers/mobile_call_requests.py`,
  `backend/services/mobile_call_service.py`, `backend/schemas/mobile_call.py`):
  polling-capable devices advertise `can_end_call` only when the app reports
  `can_end_call` and the explicit `web_end_call` flag (older builds omit it and
  get `device_can_end_call=false` plus HTTP 409 from `/end`, while raw native
  capability reporting is preserved); `/end` queues `end_requested_at` on the
  active request when FCM is unavailable or fails (invalid tokens cleared +
  audited) and returns `end_command_dispatched=true` without faking a terminal
  status; repeat `/end` is idempotent. Added `/team-targets` and
  `/requests/{request_id}/forward` for scoped callback handoff with optional
  `new_request_id` idempotency. Team-target `device.can_end_call` and forwarded
  requests use the same `can_end_call` + `web_end_call` gating.
- **Android/Flutter**: `_buildCapabilities()` advertises `web_end_call=true`
  for builds that execute remote end commands; `RemoteCallRuntime.handleEndRequest`
  runs on the main thread, calls `MobileSimCallManager.endActiveCall`, and
  persists `RemoteCallStore.claimEndRequest` only after Telecom accepts the end
  (so failed/detached attempts retry); `RemoteCallPollingService` inspects
  `active_request.end_requested` before pending requests,
  `RemoteCallManager.endRemoteCall`, and `MobileRemoteCallService.heartbeatNow`
  handles `end_requested` once per id (removing the Dart memo when native
  reports not accepted).
- **Web**: `MobileSimCallWidget` dark in-call screen (Flutter palette), honest
  End Call pending state, team callback-handoff panel with retry-safe request
  id reuse, and dark styling for notes/follow-up/details/history.
- **Automated checks**: backend mobile-call test suite (49 tests, including
  polling End Call, FCM-invalid-token fallback, team targets/forwarding, and
  old-build `web_end_call` gating for polling/FCM/forwarding), Flutter analyze
  + `mobile_active_call_test.dart` + `in_call_screen_test.dart`,
  `flutter build apk --debug`, frontend `npm run build`, scoped `oxlint`, and
  53 frontend utility node tests passed.
- **Deployed**: commits `9c0c98a` (dark in-call UI, polling End Call,
  callback handoff) and `213f173` (`web_end_call` capability gating) were pushed
  to `origin/main`; GitHub Actions "Deploy WaCRM to Bluehost" run 349 completed
  successfully at `2026-12-21T09:15:16Z`.
- **Production read-only smoke after deploy** (`2026-12-21T09:16Z`):
  `/api/health` returned 200 (`status=ok`, `database=ok`); authenticated
  `/api/mobile-calls/devices` and `/context` showed device
  `and_1797829674636_8e5f390c` (`RZ8W904AJHV`, app 1.0.3) online with raw
  `capabilities.can_end_call=true`, `background_polling=true`, and no
  `web_end_call`; `/api/mobile-calls/team-targets` returned
  `handoff_mode=CALLBACK_HANDOFF`, `live_audio_transfer=false`, `targets=[]`
  with the honest handoff message; the active requests list was empty.
  `/communication/calls` loaded the Mobile SIM Dialer pill (manual dialer opened)
  with no console errors; production JS/CSS assets contained the dark in-call
  styles (`#080d18`, `.msc-window.is-in-call`) and honest End Call /
  callback-handoff strings. No live call request was created, so production
  request-time gating was not exercised live; the 49 backend tests cover it.
- **NOT VERIFIED yet**:
  - Live polling End Call on `RZ8W904AJHV` requires installing the rebuilt debug
    APK (`mobile/build/app/outputs/flutter-apk/app-debug.apk`, built after
    `web_end_call`; not installed pending approval).
  - Live callback handoff between two employees: only one eligible registered
    Android device exists, so `/team-targets` is empty.
  - Live FCM delivery/cancel/end: the live device has no Firebase token,
    `push_enabled=false`, `push_configured=false`, and polling fallback is
    active.
  - Standard Android/GSM APIs cannot transfer live cellular call audio; handoff
    remains a new callback placed by the teammate's phone.

### Follow-up implementation: device-originated live calls (incoming / mobile-dialled)

Changes added after the verification run above to surface calls that start
directly on the Android phone in the web CRM:

- **Backend**: new `mobile_device_calls` table/model and migration export,
  `POST /api/mobile-calls/device-calls/events` and
  `GET /api/mobile-calls/device-calls/active`, WebSocket
  `mobile_device_call` broadcasts to the owning user, server-side lead/customer
  resolution from the reported phone only, informational Office SIM match,
  idempotent session upserts with stale/terminal guards, single-session
  supersede, `MOBILE_DEVICE_CALL_STALE_SECONDS` expiry (default 4h) and
  `MOBILE_DEVICE_CALL_OFFLINE_EXPIRY_SECONDS` offline/inactive expiry wired
  into the existing expiry sweep, heartbeat-owned `call_state` IDLE
  reconciliation (`DEVICE_IDLE`) for lost terminal events,
  consent/revocation enforcement, and `MOBILE_DEVICE_CALL_ENDED` /
  `MOBILE_DEVICE_CALL_FAILED` auditing. No CRM call-log history rows are
  created by the live endpoints.
- **Android/Flutter**: new `DeviceCallLiveReporter.kt` with a persistent
  coalescing queue (24h prune, CallLog lookup up to 4 attempts / ~800ms, exact
  positive CallLog evidence for `COMPLETED`, retry rules for network/401/408/
  429/5xx, drop non-retryable 4xx), consent/auth/registration gating in
  `CallStateReceiver` via `goAsync()` while preserving the existing call-log
  sync behavior, managed-call marker hooks in `MobileSimCallManager` for
  non-remote in-app calls (skipping `isRemoteCall`), and Flutter lifecycle
  flush hooks in `MobileRemoteCallService` plus the
  `flushPendingDeviceCallEvents` MethodChannel method.
- **Live incoming-call visibility fix**: the receiver's `goAsync()`
  `PendingResult` now stays open until the queued device-call event has had a
  short bounded POST attempt, receiver state handling and queue flushing are
  serialized per broadcast (so RINGING is not overwritten by a later
  OFFHOOK/IDLE before it is sent), IDLE live reporting no longer depends on
  the saw-call flag, stale ringing receiver sessions and untracked managed
  markers no longer suppress a new incoming call, and receiver socket timeouts
  are bounded so the broadcast completes inside the Android ~10s limit. This
  fixes the case where the live call only appeared on the web after the call
  ended, because the earlier RINGING/OFFHOOK POST had been dropped when the
  process was background-frozen and only the terminal event (ignored for an
  unknown session) or later call-log sync arrived.
- **Web**: `MobileSimCallWidget` tracks device-originated calls separately from
  web requests, listens for `mobile_device_call` WebSocket events, recovers from
  `/device-calls/active` on mount/focus and idle/live polling, shows the dark
  live-call popup with origin/direction/SIM snapshot/SIM match/status history,
  hides web-only request actions, auto-dismisses terminal calls after 10
  seconds, and keeps a live web request in display priority.
- **Automated checks run**: backend
  `python -m unittest tests.test_mobile_remote_calls -v` (54 tests passed,
  including device-call lifecycle, auth/revocation/consent, validation,
  stale/supersede/expiry, SIM-match and lead-isolation coverage); Android
  `:app:compileDebugKotlin` (`BUILD SUCCESSFUL`); Flutter
  `flutter analyze lib/core/services/mobile_remote_call_service.dart` (no
  issues); frontend `npm run build` and scoped `npm run lint` on
  `MobileSimCallWidget.jsx` passed.
- **NOT VERIFIED yet**: live on-device incoming/native-dialer/mobile-app live
  reporting and the web popup against a physical phone were not exercised in
  the local environment; automated coverage is unit/compile/build-level only.
  Live reporting requires installing a rebuilt APK with the new reporter. The
  existing doc note that production was not touched by this follow-up still
  applies.
