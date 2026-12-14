# Android Mobile SIM Call Recording – Device Compatibility Report

> **Status: implementation complete, real-device verification pending.**
> No Samsung, Vivo or Oppo hardware was attached to the build environment used
> for this change. Nothing in this report should be read as a claim that
> automatic SIM-call recording is universally available. The matrix below
> records what the implementation can detect and what must still be verified on
> physical devices.

## 1. Scope and compliance position

- Android has **no public API** that allows a third-party app to record cellular
  call audio. WACRM therefore never records calls.
- WACRM imports files that the manufacturer's own dialer/recorder has already
  produced. Import is always user-authorised:
  - Storage Access Framework (SAF) document picker (`ACTION_OPEN_DOCUMENT`), or
  - a recordings folder chosen once through `ACTION_OPEN_DOCUMENT_TREE`; the
    read permission is persisted so later calls are discovered automatically, or
  - read-only MediaStore audio access granted at runtime, or
  - Android share sheet ("Share → WACRM") from the OEM recorder.
- The implementation does **not** use AccessibilityService, hidden microphone
  capture, root/privileged permissions, security bypasses, or silent recording.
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
| `nativeDialerPackage` | Package resolved from `ACTION_DIAL` |
| `oemRecorderPackages` | Known OEM recorder packages actually installed |
| `callLogPermission` | `READ_CALL_LOG` granted |
| `audioPermission` | `READ_MEDIA_AUDIO` (Android 13+) or `READ_EXTERNAL_STORAGE` (≤ Android 12) granted |
| `safSupported` | Always true on supported Android versions |
| `mediaStoreAccessible` | Audio permission present |
| `mediaStoreRecordingCount` | Readable non-music audio rows in the last 30 days (diagnostics only) |
| `recordingsFolderConfigured` | Employee selected a recordings folder through SAF; access is persisted |
| `recordingsFolderName` | Display name of the selected folder (e.g. `Call`, `call_rec`) |
| `recordingFolderHints` | `RELATIVE_PATH` values seen for those rows, e.g. `Recordings/Call/` |
| `oemRecordingMayExist` | OEM is known to ship dialer recording on some models/regions |
| `oemRecordingSupport` | Honest label; no public API is claimed |
| `recordingCapability` | `AUTOMATIC_MEDIASTORE` (audio access), `AUTOMATIC_FOLDER` (selected folder, no audio access), or `MANUAL_IMPORT_ONLY` |
| `automaticSyncSupported` | True when audio media access **or** a recordings folder is available; an individual call may still have no matching file |
| `manualImportSupported` | Always true |
| `recentMediaStoreRecordings` | Up to 5 recently modified, non-music audio rows (diagnostics only) |
| `notes` | Human-readable limitations for the capability sheet |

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
| Vivo (Funtouch / OriginOS) | Available on many models/regions | `Recordings/Record/Call` (verified on V2204, Android 12); older builds may use `Record/CallRecord` | MediaStore if indexed; otherwise selected folder | Impl | **Verified on V2204** |
| Oppo (ColorOS) | Available on many models/regions | `Recordings/Call`, `Music/Recordings`; may be visible via MediaStore | MediaStore if indexed; otherwise selected folder | Impl | **TBD** |
| Realme (realme UI) | Same family as ColorOS | Same as ColorOS | MediaStore if indexed; otherwise selected folder | Impl | **TBD** |
| OnePlus (OxygenOS) | Selected models/regions | `Recordings/Call` | MediaStore if indexed; otherwise selected folder | Impl | **TBD** |
| Xiaomi / Redmi / POCO (MIUI/HyperOS) | Available on many models/regions | `MIUI/sound_recorder/call_rec`; often not MediaStore-visible | Selected folder (usually required) | Impl | **TBD** |
| Huawei / Honor | Available on some models/regions | `Recordings`, `Sounds` | MediaStore if indexed; otherwise selected folder | Impl | **TBD** |
| Google Pixel | No native call recording in most regions | Not applicable | No | Impl (external file) | **TBD** |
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
| Native dialer package | |
| OEM recording feature present and enabled? | |
| Recording folder / accessibility | |
| Capability reported by WACRM | `AUTOMATIC_MEDIASTORE` / `AUTOMATIC_FOLDER` / `MANUAL_IMPORT_ONLY` |
| Recordings folder selected in WACRM? | |
| Recording file accessible via SAF? | |
| Recording file discoverable via MediaStore? | |
| Automatic sync succeeded? | |
| Manual import succeeded? | |
| Playback verified in mobile app? | |
| Playback verified in web CRM? | |
| Notes / region / carrier | |

## 6. On-device diagnostics (Samsung first)

Open the shield icon in the Calls app bar → **Copy diagnostics**. It returns the
device/OS identity, OEM family, dialer package, audio-permission state, readable
recording count, selected recordings folder, recording folder hints and any OEM
warnings. Use it to fill the per-device template and to report a failed import.

If `Readable recordings` is 0 while the Samsung dialer has produced files, the
recording folder is not indexed by Android media scan. Use **Import recording →
Choose recordings folder** once (for example `Internal storage/Recordings/Call`)
so WACRM can scan it automatically for this and later calls. **Choose a
recording file** (SAF) and the OEM recorder's share action remain available as
one-off paths. This is a device limitation, not an upload failure.

Vivo Funtouch/OriginOS writes call recordings to
`Internal storage/Recordings/Record/Call` on V2204 (Android 12); older builds
may use `Record/CallRecord`. Selecting either the `Call` folder or its parent
`Record` works because the scanner includes one subfolder level.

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
- **DooCTI/PBX calls remain unchanged**; their recordings come from the PBX and
  are not handled by this module.
- **Consent is mandatory** for `DEVICE` uploads; the backend rejects them
  otherwise.
