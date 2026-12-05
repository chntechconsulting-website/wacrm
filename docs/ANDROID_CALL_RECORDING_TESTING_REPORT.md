# Android Mobile SIM Call Recording – Testing Report

> **Environment note:** this report covers automated tests and build
> verification performed in the development workspace. **No Samsung, Vivo,
> Oppo or other physical Android device was connected**, so the on-device test
> cases below are marked **NOT RUN** rather than claimed as passed.

## 1. Build and automated verification

| Check | Command | Result |
| --- | --- | --- |
| Backend unit/integration suite | `backend\venv\Scripts\python.exe -m unittest discover -s backend/tests -q` | **143 tests – OK** |
| Mobile recording/SIM tests | `flutter test test/mobile_call_recording_manager_test.dart test/pending_recording_upload_queue_test.dart test/mobile_sim_call_service_test.dart test/call_log_model_test.dart` | **45 tests – passed** |
| Full mobile test suite | `flutter test` | **97 passed, 2 failed** – both failures are pre-existing LeadDetail/Drawer widget expectations unrelated to recordings |
| Flutter static analysis | `flutter analyze` (changed recording files) | No errors/warnings; existing info-level lint only |
| Kotlin compilation | `gradlew :app:compileDebugKotlin` | **BUILD SUCCESSFUL** (after folder-picker changes) |
| Web production build | `npm run build` | **Built successfully** (existing chunk-size warning only) |
| Database migration | `python backend/migrations/apply_call_recording_management_migration.py` | Applied to local MySQL `wa_crm` |

## 2. What the automated tests prove

### Backend (`backend/tests/test_mobile_recording.py`, `test_mobile_call_attempt.py`)

- Upload stores the file and marks the call `AVAILABLE`.
- Non-audio files are rejected.
- Duplicate byte-identical uploads are idempotent (same URL, no extra file).
- `DEVICE` uploads require explicit consent.
- `DEVICE` uploads require the actual duration.
- A duration mismatch is rejected and recorded as `VERIFICATION_FAILED`.
- Status endpoint accepts `PENDING_SYNC`, `RECORDING_UNAVAILABLE`,
  `UPLOAD_FAILED`, `VERIFICATION_FAILED`; `AVAILABLE` cannot be forced.
- A verified recording cannot be downgraded by a stale failure report.
- Non-device (DooCTI) calls cannot use the device recording endpoint.
- Native history rows remain idempotent and adopt the matching in-app attempt.
- Inbound mobile calls store the customer as `from_number`.

### Flutter (`mobile/test/mobile_call_recording_manager_test.dart`)

- Canonical/legacy status mapping (`RECORDING_AVAILABLE` → `AVAILABLE`,
  `RECORDING_PROCESSING` → `PENDING_SYNC`, etc.).
- A real recording URL always wins over a stale failure status.
- Capability payload parsing, OEM diagnostics and automatic-vs-manual flags.
- A selected recordings folder (`AUTOMATIC_FOLDER`) enables automatic discovery
  even when audio media permission is denied.
- Duration matching mirrors the backend: `max(20 s, 30%)` tolerance, including
  ring-inclusive recordings on short calls, with missing durations left to the
  server-side check.
- Consent is stored per employee, independent between employees, and revocable.
- Playback resolves the stored media URL (never the POST upload endpoint) and
  rebases managed `/uploads/...` links onto the configured backend, while
  leaving external PBX storage URLs untouched.

## 2a. On-device issues found and fixed (Samsung)

| Symptom | Cause | Fix |
| --- | --- | --- |
| `Unable to play this recording (1/-1015)` on a call marked **Available** | The mobile player opened `POST /api/ivr/calls/{id}/recording` (the upload endpoint) instead of the stored `recording_url`. | Play now uses the call's `recording_url`; absolute, rebased or external URLs are resolved before MediaPlayer opens them. |
| `Unable to play this recording (1/-1015); HTTP 206, text/html` | Production Caddy serves the web app for `/uploads/...` (SPA fallback); it only proxies `/api/*` to FastAPI, so uploaded recordings were unreachable at their stored URL. | Added a read-only `GET /api/ivr/media/recordings/{call_id}/{filename}` route that serves the file with an explicit audio content type and HTTP Range support. Stored links are rewritten to it, including legacy rows and old app responses. |
| Picker cancellation showed “No unambiguous device recording was found” | Native picker returned `null` for both cancel and no-match. | Cancellation is a distinct result; backing out is silent. |
| Samsung recordings were not found by automatic search | Discovery was gated on already-readable recordings and only queried one volume. | Discovery uses read-only audio access and queries every external volume; capability sheet reports readable count and folder hints. |
| Completed short SIM calls stayed **Pending Sync** with “no readable recording” although the dialer had recorded them | The native matcher applied a strict duration window and ignored files Android classified as music or had no duration for; some dialers include ring time, so a 13 s call produced a 33 s file. | Filename-matched files now use the backend's `max(20 s, 30%)` tolerance, music-classified rows are included, duration is probed for filename-matched rows, and the modified-time window was widened. The app-side duration check now uses the same tolerance. |
| Recordings kept in an OEM folder not indexed by MediaStore (Samsung `Recordings/Call`, Xiaomi `MIUI/sound_recorder/call_rec`, etc.) could never be found automatically | Android scoped storage/media scan does not index those directories, and manual file picking was required for every call. | **Import recording → Choose recordings folder** persists SAF read access and scans the tree (direct children plus one subfolder level) automatically for current and future calls, even without audio media permission. |
| Incoming mobile SIM calls displayed as **OUTBOUND** | Direction was not consistently sourced from Android's `CallLog.Calls.TYPE`: the live result map hardcoded `OUTBOUND`, and Dart/bridge layers defaulted a missing direction to `OUTBOUND`. | Added one explicit mapping (`1,3,5,6,7 → INBOUND`, `2 → OUTBOUND`, unsupported → skip) in the native bridge, both Flutter parsers and the backend. A retry that omits `call_direction` no longer overwrites a stored INBOUND row. All six types are covered by unit tests. |

Direction mapping is based only on Android's native call type. Employee phone,
lead phone, recording URL and duration are never used to infer direction.

Playback failures now include the HTTP status and content type from a
best-effort probe, making server-side 403/404/405 failures diagnosable without
ADB.

## 3. Physical-device test plan (NOT RUN – hardware unavailable)

For every device, complete the per-device template in
`docs/ANDROID_CALL_RECORDING_DEVICE_COMPATIBILITY.md` and execute:

| # | Test | Expected result | Status |
| --- | --- | --- | --- |
| 1 | Cold start with `READ_CALL_LOG` denied | Call log still logs calls; capability sheet shows no automatic discovery | **NOT RUN** |
| 2 | Grant call-log permission, sync history | Incoming/outgoing/missed rows appear once with correct duration and source `MOBILE` | **NOT RUN** |
| 3 | OEM dialer records an outgoing call, file visible in MediaStore | Status becomes `PENDING_SYNC`, then `AVAILABLE` after sync | **NOT RUN** |
| 4 | Incoming answered call with OEM recording | Exact call matched; playback works | **NOT RUN** |
| 5 | Missed/rejected call | Status `RECORDING_UNAVAILABLE`; no wrong audio attached | **NOT RUN** |
| 6 | Two calls to the same number in quick succession | Matcher refuses ambiguous files; nothing mis-associated | **NOT RUN** |
| 7 | Import a file through SAF | Metadata/duration verified; upload succeeds; backend status `AVAILABLE` | **NOT RUN** |
| 8 | Import a non-audio or wrong file | `VERIFICATION_FAILED`; call stays unattached | **NOT RUN** |
| 9 | Upload with network disabled | `UPLOAD_FAILED`; retry succeeds without duplicate | **NOT RUN** |
| 10 | Revoke consent, retry auto sync | No device file uploaded; status waits for consent | **NOT RUN** |
| 11 | Web CRM playback of a mobile recording | Same audio plays; source badge `MOBILE`; status `Available` | **NOT RUN** |
| 12 | DooCTI WebRTC call | Source `DOOCTI`, PBX recording flow unchanged | **NOT RUN** |
| 13 | Keypad and SIM calling regression | Outgoing/incoming/duration/lead mapping unchanged | **NOT RUN** |
| 14 | App restart with pending sync | No duplicates; one row per native call | **NOT RUN** |
| 15 | Android 10, 12, 13, 14, 15, 16 device coverage | Capability/status behave as documented | **NOT RUN** |
| 16 | Choose an OEM recordings folder while audio media permission is denied | Capability becomes `AUTOMATIC_FOLDER`; a new call's file in that folder is matched and uploaded automatically | **NOT RUN** |
| 17 | Restart the app after choosing the folder | SAF grant persists; no folder re-selection needed; pending calls retry | **NOT RUN** |
| 18 | Remove/change the recordings folder | Old grant released; scanning stops or switches; manual import still works | **NOT RUN** |
| 19 | Two calls to the same number within minutes, both recorded (e.g. 21 s and 13 s) | Each call uses the file written closest to its own end; no cross-attachment; equal-time ties stay unmatched | **NOT RUN** |

## 4. Required devices / OS coverage

Minimum real-device matrix before claiming support:

- Samsung: one One UI device on Android 10–12 and one on Android 13+.
- Vivo: one Funtouch/OriginOS device on Android 11–13 and one on Android 14+.
- Oppo: one ColorOS device on Android 11–13 and one on Android 14+.
- At least one “other” OEM (Xiaomi/Realme/OnePlus/Pixel) as a control.
- Android 16+ when a supported device/emulator is available.

Emulators are useful for permission/SAF flows but **cannot** prove OEM
recording-file availability.

## 5. Regression checklist (unchanged areas)

- [ ] Mobile SIM outgoing call metadata (lead, phone, direction, timestamps)
- [ ] Mobile SIM incoming and missed call rows
- [ ] Call duration accuracy
- [ ] Lead mapping and auto-match
- [ ] DooCTI WebRTC calling and PBX recordings
- [ ] Existing keypad / dialer flow
- [ ] Existing backend call-log filters and admin/employee views
- [ ] No duplicate call rows after repeated syncs

## 6. Sign-off

| Item | State |
| --- | --- |
| Kotlin module implemented | Yes (`MobileCallRecordingManager.kt`) |
| Flutter MethodChannel module implemented | Yes (`mobile_call_recording_manager.dart`) |
| SAF manual import | Yes |
| SAF recordings-folder scan (persisted grant) | Yes (`pickRecordingsFolder` / `clearRecordingsFolder`) |
| Capability/OEM detection | Yes |
| Consent/disclosure | Yes, enforced in app and backend |
| Recording status machine | Yes |
| Background sync scope | Opportunistic on app start/resume using only MediaStore/SAF; no hidden recorder or background-execution bypass |
| Duplicate/incorrect-association guards | Yes (native strict match + backend checksum/duration/idempotency) |
| Real-device verification | **Pending – no hardware attached** |

Do not change the final row to “complete” without attaching the filled
per-device compatibility tables and test evidence.
