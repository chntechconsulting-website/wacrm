# Call via Mobile SIM (Web -> FCM -> Android Office SIM)

This document describes the **Call via Mobile SIM** feature in WA Plus CRM, its
Firebase/Android setup, database changes, API surface, permissions, known
Android limits, and the physical-device test checklist.

The feature lets an employee start a customer call from the web CRM on their
registered Android phone through the configured **Office SIM**:

```
Web CRM (chooser + live popup)
  -> FastAPI backend (auth, ownership, Office SIM snapshot, idempotency, audit)
  -> Firebase Cloud Messaging (data-only, high priority)
  -> Flutter app (foreground) / native Kotlin service (background/locked)
  -> Android Telecom + Office SIM
  -> Customer
```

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
     Firebase is reported unavailable, and remote calling cannot be enabled.
4. No Flutter `firebase_core` or `firebase_messaging` package is required.
   The Flutter layer talks to the native Kotlin bridge over the
   `com.wacrm.mobile/remote_call` MethodChannel.

FCM messages are **data-only, high priority** and expire at the request
deadline. Types:

- `MOBILE_CALL_REQUEST` — new remote call request with customer, employee,
  Office SIM snapshot and `expires_at_ms`.
- `MOBILE_CALL_CANCEL` — sent only while the request is still pre-dial.
- `MOBILE_CALL_END` — sent only when the registered device advertised
  `can_end_call` and the request is `DIALLING`/`CONNECTED`.

FCM acceptance never marks a call as received, connected, ended, or failed on
its own; those states require authenticated mobile/Android callbacks.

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
| `POST` | `/devices/heartbeat` | Report online state/call state/capabilities/permissions/SIM and return only unexpired pending work. |
| `POST` | `/devices/unregister` | Revoke this device and cancel pending requests. |
| `POST` | `/devices/revoke` | Revoke/deactivate a device. |
| `GET` | `/devices` | List the employee's devices (tokens never returned). |
| `GET` | `/context` | Web pre-flight: lead/contact access, Office SIM readiness, registered device online/push/consent state, capability info. |
| `POST` | `/requests` | Create an idempotent call request (unique `request_id`), run pre-flight, send FCM if viable. |
| `GET` | `/requests` | List requests (filters include active-only) for recovery after refresh. |
| `GET` | `/requests/{request_id}` | Fetch one owned request (polling fallback). |
| `POST` | `/requests/{request_id}/cancel` | Cancel only while pre-dial; sends best-effort `MOBILE_CALL_CANCEL`. |
| `POST` | `/requests/{request_id}/end` | Request end of a live call only when device supports it; dispatches `MOBILE_CALL_END`, never marks the call ended itself. |
| `POST` | `/requests/{request_id}/interaction` | Save call notes and/or schedule a follow-up on the resulting/lead context. |
| `POST` | `/requests/{request_id}/received` | Active device acknowledges receipt or reports Tap-to-Call fallback (`WAITING_CONFIRMATION`). |
| `POST` | `/requests/{request_id}/status` | Authorise `DIALLING` (validated Office SIM + attempt ID) or record Android-call-log-evidenced `CONNECTED`. |
| `POST` | `/requests/{request_id}/result` | Finalize with Android-confirmed outcome, duration, timestamps and SIM snapshot; writes the call log idempotently. |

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
and finalization.

---

## 5. Web employee experience

- Clicking a call icon opens the chooser with **Call via DooCTI** (when the
  DooCTI softphone is available) and **Call via Mobile SIM**. Explicit DooCTI
  buttons bypass the chooser.
- Before creating a request, the widget checks `/context` and clearly explains
  blockers such as no registered device, revoked device, missing consent, push
  disabled, offline device, missing/unverified Office SIM, or an FCM problem.
- The live popup shows customer name/number, employee name, calling method,
  registered device, Office SIM, current confirmed status, status history,
  confirmed duration when available, and clear failure guidance.
- **Cancel** is available only while the request is pre-dial.
- **End Call** is shown only when the device reported `can_end_call` and the
  call is `DIALLING`/`CONNECTED`; dispatching the command shows a notice and
  does not locally fake `CALL_ENDED`.
- Notes and follow-up scheduling reuse existing call-note/follow-up APIs. A
  **View Call Logs** link opens the existing call history page, where the
  remote call appears once with source `Web to Mobile SIM`.
- WebSocket updates are primary; polling/recovery runs as a fallback while a
  request is active or after refresh. The popup never invents status changes.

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
   FCM token (encrypted on the server), capabilities, permissions and SIM state,
   then sends heartbeats while signed in.
6. Keep WACRM installed, signed in and allowed to run in the background. If
   the device is replaced, re-register; the previous active device is revoked
   and its pending requests are cancelled.
7. Logging out, disabling remote calling, or revoking the device clears local
   remote-call config/notifications and invalidates the device server-side on a
   best-effort basis. Stale FCM messages received after logout/revocation are
   discarded and cannot dial.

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
| `ANSWER_PHONE_CALLS` (Android 9+) | Optional: enables the web **End Call** command via `TelecomManager.endCall()` where the OS/OEM allows it. Without it the app reports `can_end_call=false` and hides End Call. |

Existing permissions (internet, network state, location, boot-completed) are
unchanged. Runtime permission requests and status are reported back to the
settings screen; denied required permissions prevent enabling/dialling with an
explicit `PERMISSION_DENIED`-style error.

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
   - Web End Call is sent only when the device reported `can_end_call` (API 28+
     and `ANSWER_PHONE_CALLS` granted) and the request is `DIALLING`/`CONNECTED`.
     Some OEMs still reject `TelecomManager.endCall()`; the UI only dispatches
     the command and waits for the real mobile result. The final status is
     never faked from FCM acceptance.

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
- Disable per-app data restriction / data saver for WACRM so FCM and callbacks
  reach the app.
- Keep the Office SIM enabled and the configured SIM identity unchanged; if
  the SIM/mapping changes, re-verify in the app to obtain a fresh snapshot.
- Recording automatic import depends on the OEM dialer/recorder exposing files
  to MediaStore/SAF; Google Phone always requires manual Share import.

---

## 10. Local verification performed

- Backend: `python -m unittest tests.test_mobile_remote_calls ...` (new remote
  call suite plus existing office-sim, mobile-call, recording, notes,
  interaction, auth security suites) — **141 tests passed**.
- Mobile: `flutter analyze` on the new/modified remote-calling files — **no
  issues**; `flutter test` — **113 tests passed**.
- Frontend: `npm run build` succeeded; scoped `oxlint` shows no new warnings
  from the new remote-calling files/registry (existing pre-existing warnings in
  `CRMDialer.jsx` and other legacy files remain untouched); `dialHandlerRegistry`
  behavior test passed.
- Android Kotlin: `gradlew :app:compileDebugKotlin --offline` succeeded without
  `google-services.json` (main source set compiled). The optional
  `src/firebase/kotlin/RemoteCallFirebaseService.kt` and live Firebase
  dependencies were **not compiled** locally because `google-services.json` and
  Google Maven access were not available in this environment. No APK was built
  or released.

### Not yet verified (requires Firebase + physical devices)

- Real FCM HTTP v1 send/receive with a live service account and
  `google-services.json`, including token refresh and invalid-token handling.
- Physical-device tests on Samsung, Redmi/Xiaomi, Vivo, Oppo, Realme and
  OnePlus for:
  - foreground auto-dial through the Office SIM;
  - background app and locked screen (automatic vs Tap-to-Call fallback);
  - battery optimization / autostart / MIUI-Vivo-Oppo-Realme background policies;
  - dual-SIM selection, Office SIM unavailable/replaced mismatch, busy device;
  - Android-confirmed call-log result, duration, failed/unanswered outcome and
    End Call capability;
  - notifications permission denied, FCM token expired, no network, invalid
    number, expired request, stale reconnect;
  - recording import through the existing OEM/Google Phone path.

### Physical test checklist

1. Register device with consent and all required permissions; confirm settings
   screen shows device, Office SIM, Firebase available, token present,
   notifications, battery optimization status.
2. Start a web call with the phone unlocked and app foregrounded: expect
   `Sending -> Request received -> Dialling -> Connected (only when Android
   confirms) -> Call ended`, one call-log row with source `Web to Mobile SIM`.
3. Repeat with app backgrounded, then locked: confirm Tap-to-Call notification,
   no automatic dial until tapped, notification expiry/cancel works.
4. Repeat after applying OEM battery/autostart settings and after reboot.
5. Test cancel while pending, End Call (if capability shown), notes/follow-up,
   call log link, and recording availability.
6. Test failure cases: device offline/airplane mode, revoked/logged-out device,
   unconfigured/mismatched Office SIM, device on another call, denied
   permissions, notification channel disabled, expired request (wait past TTL),
   invalid number.
7. Verify logout/revoke invalidates the device and stale pushes do not dial.
