# Redmi / Vivo SIM Call-Recording Detection – Investigation & Implementation Report

> **Status: implemented and committed locally; diagnostics and Google Phone
> Share import verified on one Redmi unit, automatic vendor recording pending.**
> A Xiaomi Redmi M2101K7AI (Android 11 / MIUI 12) was connected over USB on
> 2026-12-14. Its WACRM diagnostics correctly reported
> `Google Phone Storage Restricted` because Google Phone is the default dialer.
> A Google Phone in-call recording was imported through **Share → WACRM**,
> attached to the matching call and played back, confirming the manual fallback.
> Automatic recording on vendor dialers is **not** verified.
>
> No Samsung or Vivo device was available, and no Redmi unit using the MIUI
> dialer was available. **No claim is made that automatic recording works
> end-to-end on any Redmi or Vivo model.**
>
> Changes are committed locally only. Nothing was pushed, merged or deployed.
> During the real-device test one call recording was uploaded to the production
> CRM and attached to the test call log; no leads, call logs or recordings were
> deleted.

## 1. Executive summary

WACRM does not record calls. It imports recording files that the phone's own
dialer/recorder has already produced, then uploads them to the existing CRM
recording endpoint.

Samsung devices work today because their vendor recorder usually writes
recordings to a shared-storage folder (`Recordings/Call`) that either MediaStore
indexes or the employee can grant through the Storage Access Framework (SAF).

Redmi and Vivo recordings were not detected for two separate reasons:

1. **Folder visibility.** MIUI/HyperOS commonly writes to
   `MIUI/sound_recorder/call_rec`, and Vivo Funtouch/OriginOS writes to
   `Recordings/Record/Call`. Scoped storage and media indexing do not reliably
   expose these vendor folders, so a MediaStore-only scan sees nothing.
2. **Google Phone private storage.** Many Redmi/Vivo units use Google Phone as
   the default dialer. Google Phone stores recordings in its app-private
   sandbox. No ordinary app can read that directory with MediaStore, SAF, the
   file picker, or `READ_MEDIA_AUDIO`. This cannot be fixed by a permission.

The implementation now:

- Determines the **actual default dialer** via `TelecomManager`.
- Detects **Google Phone** and reports **Google Phone Storage Restricted**
  instead of a misleading `Pending Sync`.
- Reports manufacturer-specific folder suggestions for Xiaomi/Redmi/POCO,
  Vivo, Samsung, Oppo/Realme/OnePlus and Huawei/Honor.
- Counts recordings found in MediaStore and in the selected SAF folder.
- Exposes the required compatibility labels in an on-device diagnostics dialog.
- Stops unreadable Google Phone queue tasks immediately with a clear reason.
- Keeps Samsung's existing discovery path unchanged and keeps manual file
  picking/sharing as the fallback on every device.

**Inbuilt third-party call recording is not implemented and is not feasible**
for a normal Android app on Android 10+: there is no public API for two-way
cellular call audio. Microphone-only capture is one-sided and is deliberately
not presented as call recording.

## 2. Reported problem and scope

Requirements covered by this work:

- Investigate why Samsung recordings are detected but Redmi/Vivo recordings
  are not.
- Support only legitimate detection paths: MediaStore, accessible folders, SAF
  one-time folder access, ContentResolver, OEM locations, and background sync
  after CRM-initiated calls.
- Investigate Google Phone recording export/access without assuming storage
  permissions reach app-private storage.
- Investigate native inbuilt recording for CRM-initiated SIM calls without
  root, hidden APIs, security bypasses or Accessibility automation.
- Keep the employee SIM, call both parties only where officially supported,
  and never claim microphone-only audio is two-way recording.
- Match recordings by call/lead identity and use the existing CRM upload API.
- Show recordings in the existing Call History player with offline queue,
  retries and duplicate prevention.
- Add device diagnostics and the required compatibility statuses.
- Do not alter Samsung recording, web recording, DooCTI/IVR, call routing or
  caller ID. Do not delete recordings, call logs, leads or production data.
- Do not push, merge or deploy until explicit confirmation.

Out of scope by instruction: DooCTI/IVR recording changes, VoIP recording, paid
services, production database changes, root/privileged access, hidden APIs and
Accessibility-driven UI automation.

## 3. Root-cause analysis

### 3.1 How the existing pipeline works

1. The Android module queries MediaStore audio rows (with audio permission) and
   optionally a persisted SAF folder tree selected by the employee.
2. Candidate files are filtered by recency, size, audio metadata and call
   matching (phone number in filename, start/end time proximity, duration
   tolerance).
3. A verified file is queued and uploaded to the existing backend endpoint
   `POST /api/ivr/calls/{call_id}/recording`.
4. The backend validates the audio signature/size, stores the file, updates the
   call row and exposes it to the existing mobile/web player.
5. A durable queue retries discovery for up to 24 hours because OEM dialers can
   finalise/index a file several minutes after the call ends.

### 3.2 Why Samsung worked

Samsung One UI typically writes call recordings to `Recordings/Call` in shared
storage. Depending on firmware, the file is either MediaStore-indexed or can be
reached by selecting that folder once through SAF. Existing scanning therefore
finds a matching file.

### 3.3 Why Redmi did not work

- MIUI/HyperOS commonly stores recordings under
  `MIUI/sound_recorder/call_rec`.
- That vendor directory is frequently absent from MediaStore audio queries.
- Scoped storage prevents arbitrary path reads.
- Without selecting that folder through SAF, the matcher receives no candidates.
- If Google Phone is the default dialer, the recording is not in that folder at
  all; it is in Google Phone's private sandbox.

### 3.4 Why Vivo did not work

- Vivo Funtouch/OriginOS commonly stores recordings under
  `Recordings/Record/Call` (reported on V2204, Android 12); older builds may use
  `Record/RecordCall`-style paths.
- Depending on firmware, the folder is not indexed by MediaStore.
- Without SAF folder access, the matcher receives no candidates.
- On units where Google Phone is the default dialer, recordings are private to
  Google Phone.

### 3.5 Why Google Phone cannot be supported automatically

Google Phone is a dialer role holder and keeps recordings inside its private
app data directory. Android's UID/sandbox model means another app cannot
enumerate or open those files:

- `READ_MEDIA_AUDIO` only covers shared media, not private app files.
- `ACTION_OPEN_DOCUMENT` cannot browse `/data/user/0` or `Android/data`.
- `ACTION_OPEN_DOCUMENT_TREE` does not offer the private directory.
- `READ_CALL_LOG` provides call metadata, not audio files.
- Google publishes no public recording-export API.
- Root, privileged `CAPTURE_AUDIO_OUTPUT`, Accessibility automation and
  database scraping are disallowed and/or unreliable.

The only supported export path is Google Phone's own **Share** action (or
saving/exporting the file and choosing it in WACRM).

### 3.6 Capability-reporting defects found

- The old capability code resolved `ACTION_DIAL`, which can report an app that
  is merely capable of dialing rather than the actual default dialer. It now
  uses `TelecomManager.defaultDialerPackage` with intent resolution as fallback.
- `automaticSyncSupported` could be true solely because audio permission was
  granted, even when Google Phone's recordings were unreachable. Google Phone
  restriction now takes precedence.
- Missing/queued recordings could remain `PENDING_SYNC` for up to 24 hours on a
  device where retrieval is impossible. Google Phone tasks now terminate
  immediately as `RECORDING_UNAVAILABLE` with the real reason.

## 4. Device feasibility

| Device / dialer | Recording location | Automatic retrieval | What WACRM does |
| --- | --- | --- | --- |
| Samsung, vendor dialer | Shared `Recordings/Call` | Yes when MediaStore-indexed or folder selected | Existing MediaStore/SAF discovery; unchanged behaviour |
| Redmi/POCO, MIUI/HyperOS dialer | `MIUI/sound_recorder/call_rec` | Usually requires one-time SAF folder selection | Suggests the folder; scans it after selection |
| Vivo, Funtouch/OriginOS dialer | `Recordings/Record/Call`; older paths vary | Usually requires one-time SAF folder selection | Suggests the folder; scans it after selection |
| Redmi/Vivo/Pixel, Google Phone default | Google Phone app-private storage | **No** | Reports **Google Phone Storage Restricted**; guides to Google Phone Share or file picker. Manual Share import verified on Redmi M2101K7AI |
| Any device, recording exported to shared storage | Chosen folder / media storage | Yes, if readable and matched | Existing discovery or manual import |
| Any device, no OEM recording feature | None | Not applicable | **Automatic Recording Not Supported** / manual import only |

Feasibility conclusions:

- **OEM two-way recording:** feasible only through the manufacturer's own dialer
  feature. WACRM can import the result, not create it.
- **Inbuilt WACRM two-way recording:** not feasible on Android 10+ without
  privileged/system access, which is explicitly excluded.
- **Microphone-only recording:** technically possible but one-sided; rejected as
  a call-recording feature.
- **Google Phone automatic import:** not feasible with public APIs. Manual
  Google Phone Share is the supported fallback.

## 5. Implemented solution

### 5.1 Native capability and diagnostics

`MobileCallRecordingManager.kt` now:

- Resolves the real default dialer with `TelecomManager`, falling back to
  `ACTION_DIAL` resolution.
- Detects Google Phone (`com.google.android.dialer` and Google dialer package
  variants).
- Reports whether Google Phone is installed and whether it is the default
  dialer.
- Reports `GOOGLE_PHONE_STORAGE_RESTRICTED` when Google Phone is the default.
- Reports `RECORDING_DETECTED` when accessible recordings exist.
- Reports `AUTOMATIC_RECORDING_SUPPORTED` when discovery is usable but no
  recent accessible recording has been observed yet.
- Reports `AUTOMATIC_RECORDING_NOT_SUPPORTED` when no audio access or folder is
  available.
- Counts audio files in MediaStore and in the selected SAF folder for the last
  30 days.
- Returns manufacturer folder suggestions:
  - Xiaomi/Redmi/POCO: `MIUI/sound_recorder/call_rec`
  - Vivo: `Recordings/Record/Call`, `Recordings/Record/CallRecord`
  - Samsung: `Recordings/Call`
  - Oppo/Realme/OnePlus: `Recordings/Call`, `Music/Recordings/Call`
  - Huawei/Honor: `Recordings`, `Sounds`
- Keeps existing strict matching, duration verification, size limits, checksum
  calculation and upload-status reporting.

Package visibility is declared for Google Phone and known OEM recorder packages
so the capability probe can report installed recorders. Only package presence is
checked; package contents are never read.

### 5.2 Flutter capability model and statuses

`mobile_call_recording_manager.dart` now exposes:

- `Google Phone Storage Restricted` message text.
- `RecordingCompatibilityStatus` with the required labels:
  - `Automatic Recording Supported`
  - `Recording Detected`
  - `Upload Pending`
  - `Recording Synchronized`
  - `Google Phone Storage Restricted`
  - `Automatic Recording Not Supported`
- `RecordingFolderSuggestion` entries.
- Google Phone fields and selected-folder counts.
- `compatibilityStatus` precedence: Google Phone restriction → detected →
  not supported → supported.
- `hasAutomaticDiscovery` is false when Google Phone is the default dialer, even
  if MediaStore permission is granted.

Per-call `RecordingSyncStatus` labels remain unchanged for backward
compatibility (`Available`, `Pending Sync`, `Recording Unavailable`, etc.).

### 5.3 Matching, automatic sync and queue

The existing matcher and queue are reused; no parallel recording pipeline was
added.

- **Call ID** — the queue task and upload target are keyed by the CRM call id.
- **Lead ID** — the recording is attached to the call row; the backend call row
  carries the lead linkage, so the recording appears in Lead Details → Call
  History / the existing call-history surfaces without a new endpoint.
- **Employee** — the pending queue is scoped per employee, and uploads use the
  authenticated employee session.
- **Customer mobile** — normalized phone comparison is required when the
  filename contains a number; mismatches are rejected.
- **Timestamp** — file modification time must fall near the call start/end
  window.
- **Duration** — duration must match the call within the existing tolerance
  (30%, with a small ring allowance).
- **Call identity** — a `nativeReference` is retained so retries cannot create a
  duplicate CRM call or recording.
- **Duplicate prevention** — the queue key prevents duplicate tasks, the service
  skips calls that already have a recording, and the backend rejects duplicate
  checksums.
- **Offline / background** — the durable queue and WorkManager scheduler retry
  discovery and upload with backoff when the app is backgrounded or offline.

`recording_upload_service.dart` also:

- Treats Google Phone restriction as terminal for discovery tasks.
- Marks the task `RECORDING_UNAVAILABLE` immediately with a detailed reason
  instead of retrying for 24 hours under `PENDING_SYNC`.
- Keeps normal OEM retry/backoff behaviour for accessible devices.
- Keeps checksum-based duplicate prevention and the existing backend API.
- Reuses the existing WorkManager scheduler and pending queue; no new upload
  protocol was introduced.

The existing mobile/web player and `/api/ivr/calls/{call_id}/recording` backend
endpoint are unchanged. No mobile lead-detail UI was added; recordings surface
through the existing Call Logs, Support Call History and web Lead Details call
history where those already render `recording_url`.

### 5.4 User-facing diagnostics

`call_logs_screen.dart` now shows:

- A compatibility banner at the top of the recording-support dialog.
- Device, Android/API level, OEM family and default dialer.
- Google Phone installed/default state.
- Audio permission, selected folder, MediaStore folder hints and suggested OEM
  folders.
- MediaStore and selected-folder recording counts.
- Pending upload count, synchronized loaded Mobile SIM calls and last failure.
- Google Phone-specific guidance in the attach-recording sheet and in the
  no-match snackbar.
- Expanded **Copy diagnostics** output including compatibility code/label,
  detected counts, pending uploads, synchronized count and last failure.

### 5.5 What remains unchanged

- Samsung's MediaStore/SAF discovery logic and matching rules.
- Web CRM recording playback.
- DooCTI/IVR call recording and playback.
- Call routing, caller ID, SIM selection and dialing.
- Backend routes, database schema and production data.
- Manual share/file-picker fallback on every device.

## 6. Modified files

| File | Change |
| --- | --- |
| `mobile/android/app/src/main/kotlin/com/wacrm/mobile/MobileCallRecordingManager.kt` | Default-dialer resolution, Google Phone detection, compatibility statuses, folder suggestions/counts, diagnostics fields, Google Phone notes |
| `mobile/android/app/src/main/AndroidManifest.xml` | Package-visibility `<queries>` for Google Phone and known OEM recorders (diagnostics only) |
| `mobile/lib/core/services/mobile_call_recording_manager.dart` | Compatibility enum/labels, Google Phone message/model fields, folder suggestions, status precedence |
| `mobile/lib/core/services/recording_upload_service.dart` | Immediate terminal handling for Google Phone-restricted discovery tasks |
| `mobile/lib/features/calls/presentation/call_logs_screen.dart` | Compatibility banner, expanded diagnostics, Google Phone guidance, pending/synchronized counts |
| `mobile/test/mobile_call_recording_manager_test.dart` | Tests for required labels, Google Phone precedence, folder detection and not-supported state |
| `docs/ANDROID_CALL_RECORDING_DEVICE_COMPATIBILITY.md` | Updated capability fields, Google Phone limitation, device matrix, diagnostics and status meanings |
| `docs/REDMI_VIVO_CALL_RECORDING_REPORT.md` | This report |

No backend or database files were changed.

## 7. Permissions and security

Existing manifest permissions used by this feature (no new dangerous permission
was added):

- `READ_MEDIA_AUDIO` (Android 13+) and `READ_EXTERNAL_STORAGE` (≤ Android 12,
  `maxSdkVersion=32`) — read-only access to shared audio.
- `READ_CALL_LOG` — optional call metadata; restricted Play permission already
  existed.
- `READ_PHONE_STATE`, `READ_PHONE_NUMBERS`, `CALL_PHONE` — existing SIM/dialing
  functionality.
- `RECEIVE_BOOT_COMPLETED` — existing background-sync restoration.
- `INTERNET`, `ACCESS_NETWORK_STATE` — upload/retry.

New manifest declarations are `<queries>` package-visibility entries only. They
do not grant data access; they allow `PackageManager` to answer whether a known
package is installed.

Security boundaries preserved:

- No `CAPTURE_AUDIO_OUTPUT`, `MODIFY_AUDIO_SETTINGS`-based call capture, root,
  system-app privileges, hidden APIs or Accessibility automation.
- No attempt to read Google Phone's private directory.
- SAF grants are user-initiated and persisted only for the selected folder.
- Recording consent is still required for `DEVICE` uploads and remains
  revocable per employee.

## 8. Test results

### 8.1 Automated tests

Targeted recording tests:

```text
flutter test test\mobile_call_recording_manager_test.dart test\pending_recording_upload_queue_test.dart
All tests passed! (22 tests)
```

Coverage includes:

- Legacy/canonical backend status mapping.
- Required compatibility labels.
- Native capability parsing and diagnostics.
- Manual-import-only fallback.
- Selected SAF folder without audio permission.
- Google Phone restriction precedence over audio permission.
- Folder-detected counts and manufacturer hints.
- Not-supported state.
- Duration matching tolerance.
- Consent per employee and revocation.
- Queue persistence, dedupe, backoff and retry semantics.

Full Flutter suite:

```text
flutter test
102 passed, 2 failed
```

The two failures are in `mobile/test/widget_test.dart` and are unrelated to this
change:

- `LeadDetailScreen renders profile card, 5 quick actions, tabs, basic info, and status`
  (expected a `"Quotes"` tab).
- `LeadsListScreen hamburger menu opens WacrmDrawer with modules and Sign Out`
  (expected `"Customers"` in the drawer).

Neither test, screen nor navigation file was modified by this work. The failures
are pre-existing UI expectation mismatches and should be handled separately.

### 8.2 Kotlin compilation

```text
.\gradlew.bat :app:compileDebugKotlin --offline
BUILD SUCCESSFUL
```

### 8.3 Static analysis

```text
flutter analyze --no-pub <changed Dart files>
5 issues found (info only, no errors/warnings)
```

The five findings are existing style/deprecation notices in
`call_logs_screen.dart` (multi-underscore naming, one async-context guard,
deprecated form-field `value`, and a brace style warning). No new analyzer error
was introduced by the recording changes.

### 8.4 Real-device verification

**Partially performed on one Redmi unit.**

On 2026-12-14 a Xiaomi Redmi M2101K7AI (Android 11 / API 30, MIUI 12) was
connected over USB and the release APK was installed. The phone's own WACRM
diagnostics reported:

- **Google Phone Storage Restricted** banner.
- Device `Xiaomi M2101K7AI`, OEM family `XIAOMI`.
- Default dialer `com.google.android.dialer (Google Phone)`.
- Google Phone marked as the default dialer with app-private recording storage.
- Audio permission granted.
- `None accessible in the last 30 days` for Recording Detected.
- Suggested folder `MIUI/sound_recorder/call_rec`.
- No pending uploads, no synchronized recordings and no last failure.

ADB also confirmed the same device facts independently: Google Phone is the
default dialer, the MIUI `call_rec` folder exists and is empty, and the device
has no other accessible call-recording source.

**Call-recording test.** Three outbound calls to `9344640682` were placed from
the same unit:

| Time | SIM | Call duration | Google Phone recording | WACRM result |
| --- | --- | --- | --- | --- |
| 12:08 | 2 WAHRMS (Office SIM) | 62s | 19s (started mid-call) | Manual Share uploaded; **Verification Failed** — 19s vs 62s |
| 12:30 | 1 airtel (personal SIM) | 87s | 100s | Not synced to CRM (personal SIM) |
| 12:41 | 2 WAHRMS (Office SIM) | 21s | 9s (started at answer) | Manual Share uploaded; **Available**, playback verified |

Verified details:

- In-call **Record** is greyed out during `DIALING` and enabled after the call
  becomes `ACTIVE`.
- Google Phone saved every recording in app-private storage;
  `MIUI/sound_recorder/call_rec` remained empty and no MediaStore row appeared.
- WACRM showed **Pending Sync** / **Google Phone Storage Restricted** for the
  call and did not attempt a false upload.
- Google Phone **Share → WACRM** uploaded the WAV and attached it to the correct
  call. The backend duration rule (`abs(recording - call) > max(20s, 30%)`)
  rejected the 19s partial clip against the 62s call and accepted the 9s clip
  against the 21s call.
- The accepted 9s recording played in WACRM via **Play**.

This verifies Google Phone restriction detection, diagnostics and the manual
Share fallback. It does **not** verify automatic recording on a vendor-dialer
Redmi, nor any Samsung or Vivo device. Those remain pending under section 9.

## 9. Required real-device verification

Run this on at least one Samsung, one Redmi and one Vivo device, across the
Android versions the field team uses.

For each device:

1. Install the debug build and grant call-log/audio permissions where requested.
2. Open Calls → shield icon and record the diagnostics:
   - manufacturer/model, Android version/API, default dialer;
   - whether Google Phone is default;
   - compatibility status;
   - recording folder suggestions and selected folder.
3. Make an outgoing SIM call from a lead through WACRM and enable the OEM
   recorder.
4. Confirm both parties are audible in the OEM recording (two-way audio is the
   manufacturer's capability, not WACRM's).
5. Wait for the dialer to finalise the file, then trigger sync (or wait for the
   WorkManager pass).
6. Verify:
   - status changes from detected/pending to synchronized;
   - the recording appears in the lead's Call History;
   - playback works in the mobile app and web CRM;
   - a second sync does not duplicate the recording;
   - a queued task survives an offline period and uploads when connectivity
     returns.
7. If no automatic match is found, select the OEM folder once through
   **Import recording → Choose recordings folder** and retry. Record whether
   the folder was selectable.
8. On a Google Phone device, verify the app reports
   **Google Phone Storage Restricted**, and test Google Phone **Share → WACRM**
   plus the file picker fallback.
9. Re-test Samsung's existing path to confirm no regression.

Suggested matrix:

| Device | Android | Default dialer | Folder | Automatic sync | Manual import | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| Samsung | | | `Recordings/Call` | | | regression check |
| Redmi/POCO with MIUI dialer | | | `MIUI/sound_recorder/call_rec` | | | still required |
| Vivo | | | `Recordings/Record/Call` | | | still required |
| Redmi M2101K7AI | 11 / MIUI 12 | Google Phone | private | N/A — reported restricted | Not tested | diagnostics verified 2026-12-14 |
| Redmi/Vivo with Google Phone | | Google Phone | private | N/A | Share/file picker | expected restricted |

## 10. Remaining limitations

- **Google Phone cannot be automated.** Its private storage is unreachable by
  design. Share/file-picker remains manual.
- **OEM folder paths vary by model, region and OS version.** The suggestions are
  hints; the employee may need to browse to the actual folder.
- **Folder grants can be revoked** by the OS or the employee; selection may need
  to be repeated.
- **Strict matching can reject ambiguous files.** If the filename has no phone
  number and timestamps/duration do not match closely, the app will not guess.
- **OEM recording must already be enabled.** WACRM cannot enable it.
- **No inbuilt two-way recorder.** Microphone-only audio is not accepted as a
  call recording.
- **No automatic retrieval for encrypted/protected files** or work-profile/MDM
  restrictions.
- **Full automatic-recording verification is still pending.** The Google Phone
  restriction and manual Share import were verified on one Redmi M2101K7AI, but
  Samsung, Vivo and MIUI-dialer Redmi automatic upload/playback are not yet
  verified.
- **Pre-existing widget-test failures** in unrelated lead/drawer UI tests remain.

## 11. Alternatives considered

| Alternative | Decision | Reason |
| --- | --- | --- |
| Build a WACRM two-way recorder | Rejected | Not possible with public APIs on Android 10+; would require privileged access |
| Request `CAPTURE_AUDIO_OUTPUT` | Rejected | Signature/privileged permission; cannot be granted to a normal app |
| Microphone-only recording | Rejected | One-sided audio, misleading as call recording, consent/privacy risk |
| AccessibilityService to automate Google Phone export | Rejected | Policy risk, fragile, not a supported API, outside approved scope |
| Root/system app/private database scraping | Rejected | Security bypass; unsupported and disallowed |
| Paid cloud recording/telecom service | Rejected | Out of scope; adds cost and changes call routing |
| MediaStore-only detection | Insufficient | Misses vendor folders and Google Phone private storage |
| One-time SAF folder selection + OEM recording | **Adopted** | Official, user-authorised, covers Samsung/Redmi/Vivo vendor dialers |
| Google Phone Share / file picker | **Adopted fallback** | Official export path; reuses existing matching/upload pipeline |

## 12. Rollout status

- Code and documentation are committed locally as `91fe6e9` (feature) and
  `b335ca3` (Redmi diagnostics verification).
- The Google Phone restriction path and the manual **Share → WACRM** import were
  verified on a Redmi M2101K7AI, including in-app playback.
- The automatic-sync path correctly reports the restriction and does not upload
  Google Phone private files.
- Nothing has been pushed, merged or deployed.
- No call logs, recordings or leads were deleted. One test call recording was
  uploaded to the production CRM and attached to the test call log.
- Samsung, Vivo and MIUI-dialer Redmi end-to-end sign-off is still required
  before claiming automatic recording support on those devices.
- Await explicit confirmation before any push, merge or deployment.
