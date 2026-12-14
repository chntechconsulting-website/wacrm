# Android Mobile SIM Call Recording – Device Compatibility Report

> **Status: implementation updated for Redmi/Vivo diagnostics; Google Phone
> restriction and manual Share import verified on one Redmi unit. Automatic
> vendor recording verification pending.**
> A Xiaomi Redmi M2101K7AI (Android 11 / MIUI 12) was connected over USB on
> 2026-12-14. WACRM reported `Google Phone Storage Restricted`, identified the
> default dialer as `com.google.android.dialer`, and found no accessible
> recordings. Google Phone's own in-call recording was then imported through
> **Share → WACRM** and played back in the app. Automatic retrieval remains
> impossible for Google Phone by design.
>
> No Samsung or Vivo hardware, and no Redmi unit using the MIUI dialer, has been
> verified. Nothing in this report should be read as a claim that automatic
> SIM-call recording is universally available. The matrix below records what the
> implementation can detect and what must still be verified on physical devices.
>
> Redmi and Vivo devices that use **Google Phone** as the default dialer are a
> special case: Google Phone keeps recordings in app-private storage, so WACRM
> cannot retrieve them automatically. The app reports
> **Google Phone Storage Restricted** and directs the employee to Google Phone's
> Share action or the file picker. This is a platform limitation, not an upload
> failure.

## 1. Scope and compliance position

- Android has **no public API** that allows a third-party app to record cellular
  call audio. WACRM therefore never records calls.
- WACRM imports files that the manufacturer's own dialer/recorder has already
  produced. Import is always user-authorised:
  - Storage Access Framework (SAF) document picker (`ACTION_OPEN_DOCUMENT`), or
  - a recordings folder chosen once through `ACTION_OPEN_DOCUMENT_TREE`; the
    read permission is persisted so later calls are discovered automatically, or
  - read-only MediaStore audio access granted at runtime, or
  - Android share sheet ("Share → WACRM") from the OEM recorder or Google Phone.
- The implementation does **not** use AccessibilityService, hidden microphone
  capture, root/privileged permissions, security bypasses, or silent recording.
- WACRM does **not** implement its own call recorder. Android 10+ has no public
  API that lets an ordinary third-party app capture both sides of a cellular
  call. Microphone-only capture is one-sided, so it is not presented as call
  recording.
- Google Phone (`com.google.android.dialer`) stores its recordings in
  app-private storage. They are not exposed through MediaStore or SAF, and
  Google does not provide a public export API. Google Phone's own **Share**
  action is the supported manual path into WACRM.
- Where a manufacturer keeps its recordings in a private directory that
  Android's media scan does not index, the employee can point WACRM at that
  folder once. WACRM then scans it through SAF for exact matches; it does not
  guess or attach another call's audio.
- Consent is explicit and revocable. The backend also rejects `DEVICE` uploads
  without a consent flag.
- Background synchronization is **opportunistic**: the sync coordinator runs
  when the app starts or resumes, and only reads files Android exposes via
  MediaStore or files the employee selected through SAF. It does not run a
  hidden background recorder, a foreground microphone service, or bypass Android
  background-execution limits.

## 2. Capability model exposed to Flutter

`MobileCallRecordingManager` (Kotlin) reports:

| Field | Meaning |
| --- | --- |
| `manufacturer`, `brand`, `model`, `device` | Build identity |
| `androidVersion`, `androidSdk` | Runtime OS level |
| `oemFamily` | SAMSUNG, VIVO, OPPO, REALME, ONEPLUS, XIAOMI, HUAWEI, HONOR, GOOGLE, MOTOROLA, OTHER |
| `defaultDialerPackage`, `nativeDialerPackage` | Actual default dialer from `TelecomManager`, falling back to `ACTION_DIAL` resolution |
| `defaultDialerIsGooglePhone` | Default dialer is Google Phone (`com.google.android.dialer` or a Google dialer package) |
| `googlePhoneInstalled` | Google Phone package is present (default or installed) |
| `googlePhoneStorageRestricted` | Google Phone is the default dialer; its recordings are in app-private storage |
| `recordingCompatibilityStatus` | `AUTOMATIC_RECORDING_SUPPORTED`, `RECORDING_DETECTED`, `GOOGLE_PHONE_STORAGE_RESTRICTED`, or `AUTOMATIC_RECORDING_NOT_SUPPORTED` |
| `oemRecorderPackages` | Known OEM recorder packages actually installed (package-visibility `<queries>` declared) |
| `callLogPermission` | `READ_CALL_LOG` granted |
| `audioPermission` | `READ_MEDIA_AUDIO` (Android 13+) or `READ_EXTERNAL_STORAGE` (≤ Android 12) granted |
| `safSupported` | Always true on supported Android versions |
| `mediaStoreAccessible` | Audio permission present |
| `mediaStoreRecordingCount` | Readable non-music audio rows in the last 30 days (diagnostics only) |
| `folderRecordingCount` | Audio files in the selected SAF folder in the last 30 days (diagnostics only) |
| `recordingsFolderConfigured` | Employee selected a recordings folder through SAF; access is persisted |
| `recordingsFolderName` | Display name of the selected folder (e.g. `Call`, `call_rec`) |
| `recordingFolderHints` | `RELATIVE_PATH` values seen for MediaStore rows, e.g. `Recordings/Call/` |
| `recordingFolderSuggestions` | Manufacturer-specific folder hints, e.g. `MIUI/sound_recorder/call_rec`, `Recordings/Record/Call` |
| `oemRecordingMayExist` | OEM is known to ship dialer recording on some models/regions |
| `oemRecordingSupport` | Honest label; `GOOGLE_PHONE_PRIVATE_STORAGE` is reported for Google Phone |
| `recordingCapability` | `AUTOMATIC_MEDIASTORE` (audio access), `AUTOMATIC_FOLDER` (selected folder, no audio access), or `MANUAL_IMPORT_ONLY` |
| `automaticSyncSupported` | True when audio media access **or** a recordings folder is available **and** Google Phone is not the default dialer; an individual call may still have no matching file |
| `manualImportSupported` | Always true |
| `recentMediaStoreRecordings` | Up to 5 recently modified, non-music audio rows (diagnostics only) |
| `recentFolderRecordings` | Up to 5 recently modified files from the selected SAF folder (diagnostics only) |
| `notes` | Human-readable limitations, including Google Phone and OEM-folder guidance |

## 3. Android version behaviour

| Android | Media permission | Recording import path | Automatic MediaStore discovery |
| --- | --- | --- | --- |
| 10 (API 29) | `READ_EXTERNAL_STORAGE` | SAF + share sheet | Only if files are MediaStore-visible |
| 11 (API 30) | `READ_EXTERNAL_STORAGE` | SAF + share sheet | Only if files are MediaStore-visible |
| 12 / 12L (31–32) | `READ_EXTERNAL_STORAGE` | SAF + share sheet | Only if files are MediaStore-visible |
| 13 (33) | `READ_MEDIA_AUDIO` | SAF + share sheet | Yes for audio exposed in MediaStore |
| 14 (34) | `READ_MEDIA_AUDIO` | SAF + share sheet | Yes for audio exposed in MediaStore |
| 15 (35) | `READ_MEDIA_AUDIO` | SAF + share sheet | Yes for audio exposed in MediaStore |
| 16+ | `READ_MEDIA_AUDIO` (as published) | SAF + share sheet | Depends on OEM/OS scoping; re-verify |

Notes:

- Android 13+ separates audio media access from call logs. Both permissions are
  optional; denial degrades gracefully to manual import / “Recording
  Unavailable”. A selected recordings folder still enables automatic folder
  scanning without audio media permission.
- Android scoped storage may hide OEM folders (`/Android/data`, private app
  directories, some vendor directories). SAF folder selection or the file
  picker remains available because the employee chooses the location.
- **Google Phone private storage cannot be opened with SAF or MediaStore.**
  `READ_MEDIA_AUDIO` does not expose `/data/user/0/com.google.android.dialer`;
  the system document picker cannot browse it either. Google Phone's
  **Share** action is the supported manual export path.
- **Third-party inbuilt recording is not supported on Android 10+.** There is
  no public API for two-way cellular call audio. `VOICE_CALL` capture is
  privileged, and microphone-only capture is one-sided. WACRM does not request
  `CAPTURE_AUDIO_OUTPUT`, does not use Accessibility automation, and does not
  present one-sided audio as a call recording.
- Work-profile / MDM policies, carrier firmware and region can remove the OEM
  recording feature entirely.
- Matching rules: a file whose name contains the called number is accepted when
  its duration is within `max(20 s, 30% of call duration)` — the same tolerance
  the backend applies — because some dialers include ring time. Without a
  filename match the app requires a close duration (≤ 8 s or 20%) **and** a
  modification time near the call. When several recordings match the same
  number and duration (for example two calls to the same person), the file whose
  modification time is closest to that call's end is used only if it is a
  single unambiguous winner; ties are never guessed.
- MediaStore lookup no longer excludes audio rows classified as music, and
  probes duration for filename-matched rows whose `DURATION` metadata is empty.
  The search window is 10 minutes before the call through 30 minutes after it
  ends, to allow for late indexing.

## 4. OEM compatibility matrix (to be verified on hardware)

Legend: **TBD** = not yet verified; **Impl** = implementation path available.

| OEM | Typical OEM dialer recording | Typical folder / access | Automatic discovery expected | Manual import | Status |
| --- | --- | --- | --- | --- | --- |
| Samsung (One UI) | Available on selected models/regions; may be disabled by firmware/carrier | Internal storage, Recordings/Call; often not MediaStore-indexed | MediaStore if indexed; otherwise selected folder | Impl | **TBD** |
| Vivo (Funtouch / OriginOS) with Vivo dialer | Available on many models/regions | `Recordings/Record/Call` (reported on V2204, Android 12); older builds may use `Record/CallRecord` | MediaStore if indexed; otherwise selected folder | Impl | Folder path reported; end-to-end sync **TBD** |
| Redmi / Xiaomi / POCO (MIUI/HyperOS) with MIUI dialer | Available on many models/regions | `MIUI/sound_recorder/call_rec`; often not MediaStore-visible | Selected folder (usually required) | Impl | **TBD** |
| **Redmi / Vivo with Google Phone as default dialer** | Google Phone may record, but files are app-private | Not browsable through SAF, MediaStore or file managers | **None** (Google Phone Storage Restricted) | Google Phone Share → WACRM, or file picker | **Restricted by design; manual Share verified on Redmi M2101K7AI (Android 11 / MIUI 12)** |
| Oppo (ColorOS) | Available on many models/regions | `Recordings/Call`, `Music/Recordings`; may be visible via MediaStore | MediaStore if indexed; otherwise selected folder | Impl | **TBD** |
| Realme (realme UI) | Same family as ColorOS | Same as ColorOS | MediaStore if indexed; otherwise selected folder | Impl | **TBD** |
| OnePlus (OxygenOS) | Selected models/regions | `Recordings/Call` | MediaStore if indexed; otherwise selected folder | Impl | **TBD** |
| Huawei / Honor | Available on some models/regions | `Recordings`, `Sounds` | MediaStore if indexed; otherwise selected folder | Impl | **TBD** |
| Google Pixel / Google Phone | Google Phone records in supported regions; files stay private | App-private storage; no public export API | **None** (Google Phone Storage Restricted) | Google Phone Share → WACRM, or file picker | **Restricted by design** |
| Other Android | Depends on OEM/carrier | Unknown | MediaStore or selected folder | Impl | **TBD** |

> Do not mark an OEM as “automatic sync supported” until the capability sheet on
> that exact device reports `AUTOMATIC_MEDIASTORE` or `AUTOMATIC_FOLDER` and a
> real recording was uploaded and played back from both the selected folder and,
> where applicable, MediaStore.

## 5. Per-device verification template

Record one row per tested device:

| Field | Value |
| --- | --- |
| Manufacturer / model | |
| Android version / API level | |
| Build fingerprint | |
| Default dialer package | |
| Is Google Phone the default dialer? | |
| OEM recording feature present and enabled? | |
| Recording folder / accessibility | |
| Capability reported by WACRM | `AUTOMATIC_MEDIASTORE` / `AUTOMATIC_FOLDER` / `MANUAL_IMPORT_ONLY` |
| Compatibility status shown | `Automatic Recording Supported` / `Recording Detected` / `Google Phone Storage Restricted` / `Automatic Recording Not Supported` |
| Recordings folder selected in WACRM? | |
| Recording file accessible via SAF? | |
| Recording file discoverable via MediaStore? | |
| Upload pending at time of check? | |
| Recording synchronized in Call History? | |
| Automatic sync succeeded? | |
| Manual import succeeded? | |
| Playback verified in mobile app? | |
| Playback verified in web CRM? | |
| Notes / region / carrier | |

## 6. On-device diagnostics

Open the shield icon in the Calls app bar. The dialog now shows a compatibility
banner plus device/OS identity, default dialer, Google Phone state, recorders,
audio permission, MediaStore and selected-folder counts, suggested OEM folders,
pending uploads, synchronized calls, the last failure reason and OEM warnings.
**Copy diagnostics** includes all of these fields. Use it to fill the per-device
template and to report a failed import.

Status meanings:

- **Automatic Recording Supported** — MediaStore or a selected folder is
  readable; no matching file has been observed yet.
- **Recording Detected** — at least one accessible recording is present in
  MediaStore or the selected folder. This is not a guarantee that a particular
  call has a match.
- **Upload Pending** — a recording task is queued for discovery/upload.
- **Recording Synchronized** — a loaded Mobile SIM call has a playback URL.
- **Google Phone Storage Restricted** — Google Phone is the default dialer and
  its recordings are app-private. Use Google Phone's Share action or the file
  picker; automatic retrieval is not possible.
- **Automatic Recording Not Supported** — no audio access or selected folder is
  available, so WACRM cannot search for device recordings.

If `Recording Detected` reports 0 while the Samsung/Vivo/Xiaomi dialer has
produced files, the recording folder is not indexed by Android media scan. Use
**Import recording → Choose recordings folder** once (for example
`Internal storage/Recordings/Call` for Samsung,
`Internal storage/Recordings/Record/Call` for Vivo, or
`Internal storage/MIUI/sound_recorder/call_rec` for Xiaomi/Redmi/POCO) so WACRM
can scan it automatically for this and later calls. **Choose a recording file**
(SAF) and the OEM recorder's share action remain available as one-off paths.
This is a device limitation, not an upload failure.

Vivo Funtouch/OriginOS writes call recordings to
`Internal storage/Recordings/Record/Call` on V2204 (Android 12); older builds
may use `Record/CallRecord`. Selecting either the `Call` folder or its parent
`Record` works because the scanner includes one subfolder level.

On Redmi/POCO, MIUI/HyperOS commonly uses
`Internal storage/MIUI/sound_recorder/call_rec`. Select that folder or its
parent `sound_recorder`. If Google Phone is the default dialer, Google Phone
recordings do not appear in that folder; use Google Phone's Share action
instead.

Backing out of the system file picker or folder picker is treated as a
cancellation and does not show a “no recording found” error.

**Deployment requirement:** recordings are served from
`/api/ivr/media/recordings/{call_id}/{filename}`. Reverse proxies must forward
`/api/*` to FastAPI (the generic `/uploads/*` mount is not publicly routed in
production). The mobile app rewrites legacy `/uploads/recordings/...` links to
this route automatically.

## 7. Expected limitations

- **No universal automatic SIM recording.** The app can only see files Android
  exposes; some OEMs keep recordings private. Folder selection covers most of
  those cases but must be repeated if the OS revokes the grant or the folder
  moves.
- **Matching is deliberately strict.** If the dialer writes no phone number into
  the filename and the duration/time metadata is not close to the call, the app
  will not attach a file automatically; manual import remains available.
- **No recording when the OEM feature is off.** WACRM does not enable or bypass
  the dialer's recording setting.
- **No audio when the file is protected/encrypted** by the OEM or MDM.
- **Google Phone recordings cannot be read automatically.** Google Phone keeps
  them in `/data/user/0/com.google.android.dialer/...`, which is app-private.
  MediaStore, SAF, the file picker and `READ_MEDIA_AUDIO` do not expose that
  directory, and Google publishes no export API. The app reports **Google
  Phone Storage Restricted** instead of pretending a background sync will
  eventually succeed.
- **No inbuilt third-party call recorder.** Android 10+ blocks two-way cellular
  capture for ordinary apps. WACRM does not request `CAPTURE_AUDIO_OUTPUT`, does
  not use Accessibility automation, and does not upload microphone-only audio
  as a call recording.
- **DooCTI/PBX calls remain unchanged**; their recordings come from the PBX and
  are not handled by this module.
- **Consent is mandatory** for `DEVICE` uploads; the backend rejects them
  otherwise.

## 8. Why Google Phone cannot be supported automatically

The default dialer can use a private recording directory because it is a system
role holder. The recordings are files inside the Google Phone app's private
sandbox. Android's security model gives that sandbox to the app that created it;
other apps cannot enumerate or open those files, regardless of runtime media
permissions:

| Access path | Reaches Google Phone recordings? | Why |
| --- | --- | --- |
| `READ_MEDIA_AUDIO` / MediaStore | No | Private app files are not indexed as shared media |
| `ACTION_OPEN_DOCUMENT` / file picker | No | The system picker cannot browse `Android/data` or `/data/user/0` |
| `ACTION_OPEN_DOCUMENT_TREE` / SAF folder | No | The folder is not offered by DocumentsUI |
| Direct file path | No | Scoped storage and Linux UID isolation deny access |
| `READ_CALL_LOG` | No | It exposes call metadata, not recording files |
| Root / privileged permission | Not used | Out of scope and disallowed |
| Accessibility automation | Not used | Disallowed and unreliable |
| Google Phone **Share** action | **Yes, manual** | Google Phone itself exports the file to the chosen target |

Therefore the only supported path on a Google Phone device is:

1. Open the recorded call in Google Phone → **Share** → WACRM, or
2. Save/export the file to shared storage and use **Import recording → Choose a
   recording file**.

The queue still records the call as `RECORDING_UNAVAILABLE` with the reason
`Google Phone Storage Restricted…` so Call History never shows a misleading
`Pending Sync` for a file the app can never reach.

## 9. Alternatives considered

| Alternative | Decision | Reason |
| --- | --- | --- |
| Implement own two-way recorder | Rejected | Android 10+ has no public two-way cellular audio API; `VOICE_CALL` is privileged. Microphone-only audio is one-sided and would misrepresent the call. |
| Request `CAPTURE_AUDIO_OUTPUT` | Rejected | Signature/privileged permission; not grantable to a normal Play app. |
| AccessibilityService to drive Google Phone UI | Rejected | Google Play policy risk, fragile across OEM updates, not a supported API. |
| Root / system app / custom ROM | Rejected | Outside the product's security and support model. |
| Scrape Google Phone private database | Rejected | Not readable without root; would break app isolation and consent boundaries. |
| Cloud call-recording service | Not selected | Adds cost/telecom integration (DooCTI/IVR) outside the requested scope; no paid services. |
| Ask employee to enable OEM recording and select its folder | **Accepted** | Official OEM capability, user-authorised SAF access, no bypass. Covers Samsung/Redmi/Vivo with the vendor dialer. |
| Google Phone Share or file picker | **Accepted fallback** | Official export path; still links the file to the correct call through the existing matcher/upload API. |

## 10. Verification status

One physical device has been checked:

| Field | Observed value |
| --- | --- |
| Manufacturer / model | Xiaomi Redmi M2101K7AI (`sunny`) |
| Android version / API | Android 11 / API 30, MIUI 12 |
| Default dialer | `com.google.android.dialer` (Google Phone) |
| Google Phone default? | Yes |
| Audio permission | Granted |
| Compatibility banner | **Google Phone Storage Restricted** |
| Recording Detected | None accessible in the last 30 days |
| Selected folder | Not selected |
| Suggested folder | `MIUI/sound_recorder/call_rec` |
| Upload Pending / Synchronized | None |
| Last failure | None |

This verifies that the diagnostic correctly identifies Google Phone private
storage and does not falsely advertise automatic retrieval on that unit.

### 10.1 Call test on the same Redmi (Google Phone)

Three outbound calls were placed on 2026-12-14:

| Time | SIM | Call duration | Google Phone recording | WACRM result |
| --- | --- | --- | --- | --- |
| 12:08 | 2 WAHRMS (Office SIM) | 62s | 19s (started mid-call) | Manual Share uploaded; **Verification Failed** — 19s vs 62s, beyond tolerance |
| 12:30 | 1 airtel (personal SIM) | 87s | 100s | Not synced to CRM (personal SIM gate) |
| 12:41 | 2 WAHRMS (Office SIM) | 21s | 9s (started at answer) | Manual Share uploaded; **Available**, playback verified |

Observed behaviour:

- Google Phone's in-call **Record** control is disabled while the call is
  `DIALING` and enabled once the call becomes `ACTIVE`.
- Google Phone stored all three recordings in app-private storage.
  `MIUI/sound_recorder/call_rec` stayed empty and no MediaStore audio row
  appeared, so WACRM's automatic discovery cannot see them.
- The synced calls initially showed **Pending Sync** with
  **Google Phone Storage Restricted**, as designed.
- Google Phone **Share → WACRM** imported the WAV through the existing recording
  API. The backend duration rule (`abs(recording - call) > max(20s, 30%)`)
  rejected the partial 19s clip attached to a 62s call and accepted the 9s clip
  attached to a 21s call.
- The accepted recording is playable in WACRM via **Play**.

The manual fallback is therefore verified end-to-end on this unit. Automatic
retrieval remains impossible by design whenever Google Phone is the default
dialer.

Still unverified:

- Samsung vendor-dialer recording/import.
- Redmi/Xiaomi with the MIUI/HyperOS dialer and `MIUI/sound_recorder/call_rec`.
- Vivo Funtouch/OriginOS recording/import.
- End-to-end automatic upload, playback, offline retry and duplicate handling
  on any of those vendor-dialer devices.

The Flutter unit tests cover status mapping, compatibility labels, Google Phone
precedence, folder detection and duration matching; Kotlin compilation verifies
the native module builds. Real-device sign-off must follow section 5 before any
claim of automatic recording support is made for a specific model.
