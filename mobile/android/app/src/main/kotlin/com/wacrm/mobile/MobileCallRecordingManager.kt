package com.wacrm.mobile

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.MediaMetadataRetriever
import android.net.Uri
import android.os.Build
import android.provider.DocumentsContract
import android.provider.MediaStore
import android.provider.OpenableColumns
import android.telecom.TelecomManager
import io.flutter.plugin.common.BinaryMessenger
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest
import java.util.UUID

/**
 * Dedicated Android module for Mobile SIM call recordings.
 *
 * Design and compliance boundaries:
 * - WACRM never records cellular audio. It only imports files that the OEM
 *   dialer/recorder has already produced, and only after the employee grants
 *   access through the Storage Access Framework (SAF) or an explicit runtime
 *   media permission.
 * - No AccessibilityService, hidden microphone capture, privileged permission
 *   escalation, root/Jailbreak bypass or silent background recording is used.
 * - Automatic discovery is limited to MediaStore audio that Android exposes to
 *   ordinary apps. When a manufacturer does not expose its recordings, the
 *   module reports MANUAL_IMPORT_ONLY instead of pretending to support it.
 *
 * Channel: wacrm/mobile_call_recording
 */
class MobileCallRecordingManager(
    private val context: Context,
    private val activity: Activity?,
    messenger: BinaryMessenger,
) : MethodChannel.MethodCallHandler {
    companion object {
        private const val CHANNEL = "wacrm/mobile_call_recording"
        private const val PICK_REQUEST_CODE = 0x5243
        private const val PICK_FOLDER_REQUEST_CODE = 0x5244
        private const val PREFS = "wacrm_call_recording"
        private const val KEY_UPLOAD_STATUS_PREFIX = "upload_status_"
        private const val KEY_RECORDINGS_FOLDER_URI = "recordings_folder_uri"
        private const val MAX_RECORDING_BYTES = 25L * 1024 * 1024
        private const val MIN_RECORDING_BYTES = 1024L
        private const val RECENT_WINDOW_DAYS = 30
        private const val GOOGLE_PHONE_PACKAGE = "com.google.android.dialer"
        private const val STATUS_GOOGLE_PHONE_RESTRICTED =
            "GOOGLE_PHONE_STORAGE_RESTRICTED"
        private const val STATUS_RECORDING_DETECTED = "RECORDING_DETECTED"
        private const val STATUS_AUTOMATIC_RECORDING_SUPPORTED =
            "AUTOMATIC_RECORDING_SUPPORTED"
        private const val STATUS_AUTOMATIC_RECORDING_NOT_SUPPORTED =
            "AUTOMATIC_RECORDING_NOT_SUPPORTED"
        private val RECORDING_EXTENSIONS = setOf(
            "mp3", "m4a", "aac", "wav", "ogg", "opus", "amr", "3gp", "3gpp",
            "caf", "webm", "mp4",
        )
        private val OEM_RECORDER_PACKAGES = mapOf(
            "SAMSUNG" to listOf(
                "com.sec.android.app.voicenote",
                "com.samsung.android.app.voicenote",
            ),
            "VIVO" to listOf("com.vivo.recorder", "com.vivo.soundrecorder"),
            "OPPO" to listOf("com.coloros.recorder", "com.oplus.recorder"),
            "REALME" to listOf("com.coloros.recorder", "com.realme.recorder"),
            "ONEPLUS" to listOf("com.oplus.recorder", "com.oneplus.soundrecorder"),
            "XIAOMI" to listOf("com.miui.recorder", "com.android.soundrecorder"),
            "HUAWEI" to listOf("com.huawei.soundrecorder"),
            "HONOR" to listOf("com.hihonor.soundrecorder"),
            "GOOGLE" to listOf("com.google.android.soundrecorder"),
        )
    }

    private val channel = MethodChannel(messenger, CHANNEL)
    private val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    private var pendingPickResult: MethodChannel.Result? = null
    private var pendingFolderResult: MethodChannel.Result? = null

    init {
        channel.setMethodCallHandler(this)
    }

    fun dispose() {
        channel.setMethodCallHandler(null)
        pendingPickResult = null
        pendingFolderResult = null
    }

    override fun onMethodCall(call: MethodCall, result: MethodChannel.Result) {
        when (call.method) {
            "getCapability" -> result.success(buildCapability())
            "pickRecordingFile" -> pickRecordingFile(result)
            "pickRecordingsFolder" -> pickRecordingsFolder(result)
            "clearRecordingsFolder" -> result.success(clearRecordingsFolder())
            "findRecordingForCall" -> findRecordingForCall(call, result)
            "setUploadStatus" -> setUploadStatus(call, result)
            "getUploadStatus" -> result.success(getUploadStatus(call))
            "clearUploadStatus" -> result.success(clearUploadStatus(call))
            else -> result.notImplemented()
        }
    }

    // ------------------------------------------------------------------
    // Runtime capability detection
    // ------------------------------------------------------------------

    private fun oemFamily(): String {
        val marker = "${Build.MANUFACTURER} ${Build.BRAND}".uppercase()
        return when {
            marker.contains("SAMSUNG") -> "SAMSUNG"
            marker.contains("VIVO") -> "VIVO"
            marker.contains("OPPO") -> "OPPO"
            marker.contains("REALME") -> "REALME"
            marker.contains("ONEPLUS") || marker.contains("ONE PLUS") -> "ONEPLUS"
            marker.contains("XIAOMI") || marker.contains("REDMI") ||
                marker.contains("POCO") -> "XIAOMI"
            marker.contains("HONOR") -> "HONOR"
            marker.contains("HUAWEI") -> "HUAWEI"
            marker.contains("GOOGLE") -> "GOOGLE"
            marker.contains("MOTOROLA") -> "MOTOROLA"
            else -> "OTHER"
        }
    }

    private fun hasCallLogPermission(): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) return true
        return context.checkSelfPermission(Manifest.permission.READ_CALL_LOG) ==
            PackageManager.PERMISSION_GRANTED
    }

    private fun hasAudioPermission(): Boolean {
        return when {
            Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU ->
                context.checkSelfPermission(Manifest.permission.READ_MEDIA_AUDIO) ==
                    PackageManager.PERMISSION_GRANTED
            Build.VERSION.SDK_INT >= Build.VERSION_CODES.M ->
                context.checkSelfPermission(Manifest.permission.READ_EXTERNAL_STORAGE) ==
                    PackageManager.PERMISSION_GRANTED
            else -> true
        }
    }

    /**
     * The actual default dialer, not merely the app that resolves ACTION_DIAL.
     * TelecomManager is authoritative and works on Android 6+; the intent
     * resolution remains as a fallback for unusual builds.
     */
    private fun defaultDialerPackage(): String? {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            try {
                val telecom = context.getSystemService(Context.TELECOM_SERVICE) as? TelecomManager
                val packageName = telecom?.defaultDialerPackage
                if (!packageName.isNullOrBlank()) return packageName
            } catch (_: Exception) {
                // Fall through to intent resolution.
            }
        }
        return try {
            val intent = Intent(Intent.ACTION_DIAL, Uri.parse("tel:"))
            context.packageManager.resolveActivity(intent, PackageManager.MATCH_DEFAULT_ONLY)
                ?.activityInfo?.packageName
        } catch (_: Exception) {
            null
        }
    }

    private fun isGooglePhonePackage(packageName: String?): Boolean {
        val normalized = packageName?.trim()?.lowercase() ?: return false
        return normalized == GOOGLE_PHONE_PACKAGE ||
            (normalized.contains("google") && normalized.contains("dialer"))
    }

    private fun isPackageInstalled(packageName: String): Boolean {
        return try {
            context.packageManager.getPackageInfo(packageName, 0)
            true
        } catch (_: PackageManager.NameNotFoundException) {
            false
        }
    }

    private fun installedRecorderPackages(): List<String> {
        val known = OEM_RECORDER_PACKAGES[oemFamily()] ?: emptyList()
        return known.filter { pkg -> isPackageInstalled(pkg) }
    }

    /**
     * MediaStore audio row, read across every readable external volume.
     * Only metadata is read; file contents are opened later, after a unique
     * match and after the employee has consented.
     */
    private data class AudioRow(
        val uri: Uri,
        val name: String,
        val durationMs: Long,
        val modifiedMs: Long,
        val size: Long,
        val mimeType: String,
        val relativePath: String,
    )

    private fun audioVolumes(): List<String> {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) {
            return listOf(MediaStore.VOLUME_EXTERNAL)
        }
        return try {
            MediaStore.getExternalVolumeNames(context).toList().ifEmpty {
                listOf(MediaStore.VOLUME_EXTERNAL)
            }
        } catch (_: Exception) {
            listOf(MediaStore.VOLUME_EXTERNAL)
        }
    }

    private fun volumeUri(volume: String): Uri {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            MediaStore.Audio.Media.getContentUri(volume)
        } else {
            MediaStore.Audio.Media.EXTERNAL_CONTENT_URI
        }
    }

    private fun queryAudioRows(
        sinceSec: Long,
        untilSec: Long,
        limit: Int = 200,
        excludeMusic: Boolean = true,
    ): List<AudioRow> {
        if (!hasAudioPermission()) return emptyList()
        val projection = buildList {
            add(MediaStore.Audio.Media._ID)
            add(MediaStore.Audio.Media.DISPLAY_NAME)
            add(MediaStore.Audio.Media.DURATION)
            add(MediaStore.Audio.Media.DATE_MODIFIED)
            add(MediaStore.Audio.Media.SIZE)
            add(MediaStore.Audio.Media.MIME_TYPE)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                add(MediaStore.Audio.Media.RELATIVE_PATH)
            }
        }.toTypedArray()
        val selection = buildString {
            if (excludeMusic) {
                append(MediaStore.Audio.Media.IS_MUSIC).append(" = 0")
                append(" AND ")
            }
            append(MediaStore.Audio.Media.DATE_MODIFIED)
            append(" >= ? AND ").append(MediaStore.Audio.Media.DATE_MODIFIED).append(" <= ?")
        }
        val rows = mutableListOf<AudioRow>()
        val seen = mutableSetOf<String>()
        for (volume in audioVolumes()) {
            try {
                context.contentResolver.query(
                    volumeUri(volume),
                    projection,
                    selection,
                    arrayOf(sinceSec.toString(), untilSec.toString()),
                    "${MediaStore.Audio.Media.DATE_MODIFIED} DESC",
                )?.use { cursor ->
                    val idIndex = cursor.getColumnIndex(MediaStore.Audio.Media._ID)
                    val nameIndex = cursor.getColumnIndex(MediaStore.Audio.Media.DISPLAY_NAME)
                    val durationIndex = cursor.getColumnIndex(MediaStore.Audio.Media.DURATION)
                    val modifiedIndex = cursor.getColumnIndex(MediaStore.Audio.Media.DATE_MODIFIED)
                    val sizeIndex = cursor.getColumnIndex(MediaStore.Audio.Media.SIZE)
                    val mimeIndex = cursor.getColumnIndex(MediaStore.Audio.Media.MIME_TYPE)
                    val pathIndex = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                        cursor.getColumnIndex(MediaStore.Audio.Media.RELATIVE_PATH)
                    } else {
                        -1
                    }
                    while (cursor.moveToNext() && rows.size < limit) {
                        val id = if (idIndex >= 0) cursor.getLong(idIndex) else 0L
                        if (id <= 0L) continue
                        val uri = Uri.withAppendedPath(volumeUri(volume), id.toString())
                        if (!seen.add(uri.toString())) continue
                        rows.add(
                            AudioRow(
                                uri = uri,
                                name = (if (nameIndex >= 0) {
                                    cursor.getString(nameIndex)
                                } else {
                                    null
                                }).orEmpty(),
                                durationMs = if (durationIndex >= 0) {
                                    cursor.getLong(durationIndex)
                                } else {
                                    0L
                                },
                                modifiedMs =
                                    (if (modifiedIndex >= 0) {
                                        cursor.getLong(modifiedIndex)
                                    } else {
                                        0L
                                    }) * 1000L,
                                size = if (sizeIndex >= 0) cursor.getLong(sizeIndex) else 0L,
                                mimeType = (if (mimeIndex >= 0) {
                                    cursor.getString(mimeIndex)
                                } else {
                                    null
                                }).orEmpty(),
                                relativePath = if (pathIndex >= 0) {
                                    cursor.getString(pathIndex).orEmpty()
                                } else {
                                    ""
                                },
                            ),
                        )
                    }
                }
            } catch (_: Exception) {
                // A volume can be unmounted, ejected or policy-protected; keep
                // querying the remaining volumes rather than failing entirely.
            }
        }
        return rows.sortedByDescending { it.modifiedMs }
    }

    /**
     * Human-readable folder hints for the OEM recorder. These are only hints:
     * the employee still has to grant SAF access through the folder picker.
     * Google Phone is handled separately because its recordings never appear in
     * these shared-storage folders.
     */
    private fun recordingFolderSuggestions(family: String): List<Map<String, String>> {
        fun hint(path: String, label: String) = mapOf("path" to path, "label" to label)
        return when (family) {
            "SAMSUNG" -> listOf(
                hint("Recordings/Call", "Samsung One UI call recordings"),
            )
            "XIAOMI" -> listOf(
                hint(
                    "MIUI/sound_recorder/call_rec",
                    "Xiaomi / Redmi / POCO call recordings",
                ),
                hint("Recordings/Call", "Generic call recordings"),
            )
            "VIVO" -> listOf(
                hint(
                    "Recordings/Record/Call",
                    "Vivo Funtouch / OriginOS call recordings",
                ),
                hint(
                    "Recordings/Record/CallRecord",
                    "Older Vivo Funtouch call recordings",
                ),
            )
            "OPPO", "REALME", "ONEPLUS" -> listOf(
                hint("Recordings/Call", "ColorOS / OxygenOS call recordings"),
                hint("Music/Recordings/Call", "Legacy ColorOS call recordings"),
            )
            "HUAWEI", "HONOR" -> listOf(
                hint("Recordings", "Huawei / Honor recordings"),
                hint("Sounds", "Huawei / Honor sounds"),
            )
            "GOOGLE" -> emptyList()
            else -> listOf(
                hint("Recordings/Call", "Generic call recordings"),
            )
        }
    }

    private fun buildCapability(): Map<String, Any?> {
        val family = oemFamily()
        val audioPermission = hasAudioPermission()
        val folderUri = recordingsFolderUri()
        val folderName = folderUri?.let { recordingsFolderName(it) }
        val dialerPackage = defaultDialerPackage()
        val googlePhoneDefault = isGooglePhonePackage(dialerPackage)
        val googlePhoneInstalled = googlePhoneDefault ||
            isPackageInstalled(GOOGLE_PHONE_PACKAGE)
        val nowSec = System.currentTimeMillis() / 1000L
        val sinceSec = nowSec - RECENT_WINDOW_DAYS * 24L * 60L * 60L
        val readableRows = if (audioPermission) {
            queryAudioRows(sinceSec, nowSec + 60L, limit = 200)
        } else {
            emptyList()
        }
        val folderRows = folderUri?.let { treeUri ->
            try {
                listFolderAudioRows(treeUri, sinceSec, nowSec + 60L, limit = 50)
            } catch (_: Exception) {
                emptyList()
            }
        } ?: emptyList()
        val recents = readableRows.take(5).map { row ->
            mapOf(
                "id" to row.uri.lastPathSegment,
                "name" to row.name,
                "durationMs" to row.durationMs,
                "modifiedMs" to row.modifiedMs,
                "size" to row.size,
                "mimeType" to row.mimeType,
                "relativePath" to row.relativePath,
            )
        }
        val folderRecents = folderRows.take(5).map { row ->
            mapOf(
                "name" to row.name,
                "modifiedMs" to row.modifiedMs,
                "size" to row.size,
                "mimeType" to row.mimeType,
            )
        }
        val folderHints = readableRows
            .map { it.relativePath.trim() }
            .filter { it.isNotEmpty() }
            .distinct()
            .take(8)
        val detectedRecordingCount = readableRows.size + folderRows.size
        // "Automatic discovery" is an ability, not a promise: it means the app
        // can query MediaStore and/or a user-selected recordings folder. Whether
        // a matching recording exists is decided per call by the strict matcher.
        // Google Phone is excluded because its recordings live in app-private
        // storage that no ordinary app can read, even with audio permission.
        val automaticSync = !googlePhoneDefault && (audioPermission || folderUri != null)
        val recorderPackages = installedRecorderPackages()
        val oemRecordingMayExist = family in setOf(
            "SAMSUNG", "VIVO", "OPPO", "REALME", "ONEPLUS", "XIAOMI", "HUAWEI",
            "HONOR", "MOTOROLA", "OTHER",
        )
        val capability = when {
            audioPermission -> "AUTOMATIC_MEDIASTORE"
            folderUri != null -> "AUTOMATIC_FOLDER"
            else -> "MANUAL_IMPORT_ONLY"
        }
        val compatibilityStatus = when {
            googlePhoneDefault -> STATUS_GOOGLE_PHONE_RESTRICTED
            !audioPermission && folderUri == null ->
                STATUS_AUTOMATIC_RECORDING_NOT_SUPPORTED
            detectedRecordingCount > 0 -> STATUS_RECORDING_DETECTED
            else -> STATUS_AUTOMATIC_RECORDING_SUPPORTED
        }
        val folderSuggestions = recordingFolderSuggestions(family)
        val notes = buildList {
            add(
                "Android has no public API that lets a third-party app record " +
                    "cellular call audio. WACRM only imports files created by the " +
                    "device's own dialer/recorder after the employee grants access."
            )
            add(
                "WACRM cannot implement its own two-way call recorder on " +
                    "Android 10+. Microphone-only capture is one-sided and is not " +
                    "offered as call recording."
            )
            if (googlePhoneDefault) {
                add(
                    "Google Phone is the default dialer. Google Phone stores " +
                        "recordings in app-private storage that Android does not " +
                        "expose to other apps, so WACRM cannot retrieve them " +
                        "automatically. Open the recorded call in Google Phone and " +
                        "use Share to send it to WACRM, or use Choose a recording " +
                        "file. Choosing a folder cannot expose Google Phone's " +
                        "private directory."
                )
            }
            if (folderUri != null) {
                add(
                    "Recordings folder access is authorised for \"" +
                        (folderName ?: "Selected folder") +
                        "\". WACRM also scans this folder for matching call audio."
                )
                if (!audioPermission) {
                    add(
                        "Android audio media access is not granted, so only the " +
                            "selected recordings folder is scanned."
                    )
                }
            } else if (!audioPermission) {
                add(
                    "Audio media permission is not granted, so automatic file " +
                        "discovery is disabled. You can choose the recorder folder " +
                        "or use the system file picker."
                )
            }
            if (audioPermission && readableRows.isEmpty() && folderUri == null &&
                !googlePhoneDefault
            ) {
                add(
                    "No recent readable MediaStore recordings were found. If the " +
                        "OEM dialer records calls, its folder may not be indexed by " +
                        "Android media scan; choose the recorder folder or use " +
                        "Choose a file instead."
                )
            }
            if (family == "SAMSUNG") {
                add(
                    "Samsung One UI typically stores call recordings in " +
                        "Recordings/Call. Choose that folder once through " +
                        "Import recording, or use Choose a file / Samsung's " +
                        "recorder share action."
                )
            }
            if (family == "XIAOMI") {
                add(
                    "Xiaomi/Redmi/POCO MIUI/HyperOS commonly writes OEM call " +
                        "recordings to MIUI/sound_recorder/call_rec. That folder " +
                        "is often not indexed by Android media scan; choose it (or " +
                        "its parent sound_recorder) through Import recording → " +
                        "Choose recordings folder. Google Phone recordings do not " +
                        "appear there."
                )
            }
            if (family == "VIVO") {
                add(
                    "Vivo Funtouch/OriginOS stores call recordings in " +
                        "Recordings/Record/Call on V2204 (Android 12); older " +
                        "builds may use Record/CallRecord. Choose that folder (or " +
                        "its parent Record) through Import recording → Choose " +
                        "recordings folder so later calls are scanned " +
                        "automatically. Google Phone recordings remain private even " +
                        "when this OEM folder exists."
                )
            }
            if (recorderPackages.isEmpty()) {
                add("No known OEM recorder app was detected on this device.")
            }
            add(
                "Manufacturer call-recording availability can depend on region, " +
                    "model, carrier firmware and whether the user enabled it in " +
                    "the native dialer. This app never enables or bypasses it."
            )
        }
        return mapOf(
            "manufacturer" to Build.MANUFACTURER,
            "brand" to Build.BRAND,
            "model" to Build.MODEL,
            "device" to Build.DEVICE,
            "androidVersion" to Build.VERSION.RELEASE,
            "androidSdk" to Build.VERSION.SDK_INT,
            "oemFamily" to family,
            "defaultDialerPackage" to dialerPackage,
            "nativeDialerPackage" to dialerPackage,
            "defaultDialerIsGooglePhone" to googlePhoneDefault,
            "googlePhoneInstalled" to googlePhoneInstalled,
            "googlePhoneStorageRestricted" to googlePhoneDefault,
            "recordingCompatibilityStatus" to compatibilityStatus,
            "oemRecorderPackages" to recorderPackages,
            "callLogPermission" to hasCallLogPermission(),
            "audioPermission" to audioPermission,
            "safSupported" to true,
            "mediaStoreAccessible" to audioPermission,
            "oemRecordingMayExist" to oemRecordingMayExist,
            "oemRecordingSupport" to when {
                googlePhoneDefault -> "GOOGLE_PHONE_PRIVATE_STORAGE"
                oemRecordingMayExist ->
                    "OEM_DIALER_RECORDING_MAY_EXIST_NO_PUBLIC_API"
                else -> "NO_KNOWN_OEM_RECORDING"
            },
            "recordingCapability" to capability,
            "automaticSyncSupported" to automaticSync,
            "recordingsFolderConfigured" to (folderUri != null),
            "recordingsFolderName" to folderName,
            "manualImportSupported" to true,
            "mediaStoreRecordingCount" to readableRows.size,
            "folderRecordingCount" to folderRows.size,
            "recordingFolderHints" to folderHints,
            "recentMediaStoreRecordings" to recents,
            "recentFolderRecordings" to folderRecents,
            "recordingFolderSuggestions" to folderSuggestions,
            "notes" to notes,
        )
    }

    // ------------------------------------------------------------------
    // User-authorized import through the Storage Access Framework
    // ------------------------------------------------------------------

    private fun pickRecordingFile(result: MethodChannel.Result) {
        if (pendingPickResult != null) {
            result.error("PICK_IN_PROGRESS", "A recording picker is already open.", null)
            return
        }
        // The picker needs the foreground activity. The headless WorkManager
        // engine registers this module without one, so it must fail closed
        // instead of attempting to start an activity from the background.
        val host = activity
        if (host == null) {
            result.error(
                "PICKER_UNAVAILABLE",
                "A recording can only be chosen while the app is open.",
                null,
            )
            return
        }
        pendingPickResult = result
        val intent = Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            // Some OEM recorders save .3gp/.m4a under video or generic types;
            // listing audio plus the common call-recording containers keeps the
            // file visible without requesting broad storage access.
            type = "*/*"
            putExtra(
                Intent.EXTRA_MIME_TYPES,
                arrayOf("audio/*", "video/3gpp", "application/ogg"),
            )
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            addFlags(Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION)
        }
        try {
            host.startActivityForResult(
                Intent.createChooser(intent, "Select call recording"),
                PICK_REQUEST_CODE,
            )
        } catch (error: Exception) {
            pendingPickResult = null
            result.error("PICKER_UNAVAILABLE", error.message, null)
        }
    }

    fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?): Boolean {
        if (requestCode == PICK_FOLDER_REQUEST_CODE) {
            handleRecordingsFolderResult(resultCode, data)
            return true
        }
        if (requestCode != PICK_REQUEST_CODE) return false
        val pending = pendingPickResult ?: return true
        pendingPickResult = null
        val uri = data?.data
        if (resultCode != Activity.RESULT_OK || uri == null) {
            // Distinct from "no match": the employee simply backed out of the
            // system picker and nothing should be reported as a failure.
            pending.success(mapOf("cancelled" to true))
            return true
        }
        try {
            activity?.contentResolver?.takePersistableUriPermission(
                uri,
                Intent.FLAG_GRANT_READ_URI_PERMISSION,
            )
        } catch (_: Exception) {
            // Not all providers grant persistable access; the copied file
            // created below is still sufficient for this upload.
        }
        try {
            pending.success(copyRecordingToStorage(uri, "SAF_IMPORT"))
        } catch (error: RecordingVerificationException) {
            pending.error("VERIFICATION_FAILED", error.message, null)
        } catch (error: Exception) {
            pending.error("IMPORT_FAILED", error.message, null)
        }
        return true
    }

    // ------------------------------------------------------------------
    // User-authorised recordings folder (for OEM folders Android does not index)
    // ------------------------------------------------------------------

    /**
     * Lets the employee point WACRM at the folder where the OEM dialer writes
     * call recordings. The permission is persistable, so later calls can be
     * matched automatically without another picker.
     */
    private fun pickRecordingsFolder(result: MethodChannel.Result) {
        if (pendingFolderResult != null) {
            result.error("PICK_IN_PROGRESS", "A folder picker is already open.", null)
            return
        }
        val host = activity
        if (host == null) {
            result.error(
                "PICKER_UNAVAILABLE",
                "A recordings folder can only be chosen while the app is open.",
                null,
            )
            return
        }
        pendingFolderResult = result
        val intent = Intent(Intent.ACTION_OPEN_DOCUMENT_TREE).apply {
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            addFlags(Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION)
        }
        try {
            host.startActivityForResult(intent, PICK_FOLDER_REQUEST_CODE)
        } catch (error: Exception) {
            pendingFolderResult = null
            result.error("PICKER_UNAVAILABLE", error.message, null)
        }
    }

    private fun handleRecordingsFolderResult(resultCode: Int, data: Intent?) {
        val pending = pendingFolderResult ?: return
        pendingFolderResult = null
        val uri = data?.data
        if (resultCode != Activity.RESULT_OK || uri == null) {
            pending.success(mapOf("cancelled" to true))
            return
        }
        try {
            context.contentResolver.takePersistableUriPermission(
                uri,
                Intent.FLAG_GRANT_READ_URI_PERMISSION,
            )
        } catch (error: Exception) {
            pending.error(
                "FOLDER_ACCESS_FAILED",
                error.message ?: "Android did not grant access to this folder.",
                null,
            )
            return
        }
        prefs.edit().putString(KEY_RECORDINGS_FOLDER_URI, uri.toString()).apply()
        pending.success(
            mapOf(
                "cancelled" to false,
                "folderName" to recordingsFolderName(uri),
                "uri" to uri.toString(),
            ),
        )
    }

    private fun recordingsFolderUri(): Uri? {
        val raw = prefs.getString(KEY_RECORDINGS_FOLDER_URI, null) ?: return null
        val uri = try {
            Uri.parse(raw)
        } catch (_: Exception) {
            return null
        }
        return if (hasFolderReadPermission(uri)) uri else null
    }

    private fun hasFolderReadPermission(uri: Uri): Boolean {
        return try {
            context.contentResolver.persistedUriPermissions.any { permission ->
                permission.isReadPermission && (
                    permission.uri == uri ||
                        permission.uri.toString().trimEnd('/') ==
                        uri.toString().trimEnd('/')
                    )
            }
        } catch (_: Exception) {
            false
        }
    }

    private fun recordingsFolderName(uri: Uri): String {
        try {
            val documentId = DocumentsContract.getTreeDocumentId(uri)
            val documentUri = DocumentsContract.buildDocumentUriUsingTree(uri, documentId)
            context.contentResolver.query(
                documentUri,
                arrayOf(DocumentsContract.Document.COLUMN_DISPLAY_NAME),
                null,
                null,
                null,
            )?.use { cursor ->
                if (cursor.moveToFirst()) {
                    val index = cursor.getColumnIndex(
                        DocumentsContract.Document.COLUMN_DISPLAY_NAME,
                    )
                    if (index >= 0) {
                        cursor.getString(index)
                            ?.takeIf { it.isNotBlank() }
                            ?.let { return it }
                    }
                }
            }
        } catch (_: Exception) {
            // Fall back to the tree URI's last segment.
        }
        return uri.lastPathSegment
            ?.substringAfterLast(':')
            ?.substringAfterLast('/')
            ?.takeIf { it.isNotBlank() }
            ?: "Selected folder"
    }

    private fun clearRecordingsFolder(): Boolean {
        val raw = prefs.getString(KEY_RECORDINGS_FOLDER_URI, null)
        if (raw != null) {
            try {
                context.contentResolver.releasePersistableUriPermission(
                    Uri.parse(raw),
                    Intent.FLAG_GRANT_READ_URI_PERMISSION,
                )
            } catch (_: Exception) {
                // The provider may already have revoked access.
            }
        }
        prefs.edit().remove(KEY_RECORDINGS_FOLDER_URI).apply()
        return true
    }

    private data class FolderAudioRow(
        val uri: Uri,
        val name: String,
        val size: Long,
        val modifiedMs: Long,
        val mimeType: String,
    )

    /**
     * Lists audio files from the employee-selected tree. It looks at the tree's
     * direct children and one level of subfolders, which covers layouts such as
     * Recordings/Call, Recordings/Record/Call, Record/CallRecord and
     * MIUI/sound_recorder/call_rec.
     */
    private fun listFolderAudioRows(
        treeUri: Uri,
        sinceSec: Long,
        untilSec: Long,
        limit: Int = 200,
    ): List<FolderAudioRow> {
        val rows = mutableListOf<FolderAudioRow>()
        val seen = mutableSetOf<String>()
        fun visit(parentUri: Uri, documentId: String, depth: Int) {
            if (rows.size >= limit) return
            val childrenUri = DocumentsContract.buildChildDocumentsUriUsingTree(
                parentUri,
                documentId,
            )
            try {
                context.contentResolver.query(
                    childrenUri,
                    arrayOf(
                        DocumentsContract.Document.COLUMN_DOCUMENT_ID,
                        DocumentsContract.Document.COLUMN_DISPLAY_NAME,
                        DocumentsContract.Document.COLUMN_MIME_TYPE,
                        DocumentsContract.Document.COLUMN_LAST_MODIFIED,
                        DocumentsContract.Document.COLUMN_SIZE,
                    ),
                    null,
                    null,
                    null,
                )?.use { cursor ->
                    val idIndex = cursor.getColumnIndex(
                        DocumentsContract.Document.COLUMN_DOCUMENT_ID,
                    )
                    val nameIndex = cursor.getColumnIndex(
                        DocumentsContract.Document.COLUMN_DISPLAY_NAME,
                    )
                    val mimeIndex = cursor.getColumnIndex(
                        DocumentsContract.Document.COLUMN_MIME_TYPE,
                    )
                    val modifiedIndex = cursor.getColumnIndex(
                        DocumentsContract.Document.COLUMN_LAST_MODIFIED,
                    )
                    val sizeIndex = cursor.getColumnIndex(
                        DocumentsContract.Document.COLUMN_SIZE,
                    )
                    while (cursor.moveToNext() && rows.size < limit) {
                        if (idIndex < 0) continue
                        val documentIdValue = cursor.getString(idIndex).orEmpty()
                        if (documentIdValue.isBlank() || !seen.add(documentIdValue)) {
                            continue
                        }
                        val mime = if (mimeIndex >= 0) {
                            cursor.getString(mimeIndex).orEmpty()
                        } else {
                            ""
                        }
                        if (mime == DocumentsContract.Document.MIME_TYPE_DIR) {
                            if (depth > 0) {
                                visit(parentUri, documentIdValue, depth - 1)
                            }
                            continue
                        }
                        val name = if (nameIndex >= 0) {
                            cursor.getString(nameIndex).orEmpty()
                        } else {
                            ""
                        }
                        val extension = name.substringAfterLast('.', "").lowercase()
                        if (extension !in RECORDING_EXTENSIONS) continue
                        if (mime.isNotBlank() &&
                            !mime.startsWith("audio/") &&
                            !mime.startsWith("video/3gpp")
                        ) {
                            continue
                        }
                        val size = if (sizeIndex >= 0 && !cursor.isNull(sizeIndex)) {
                            cursor.getLong(sizeIndex)
                        } else {
                            0L
                        }
                        if (size > MAX_RECORDING_BYTES) continue
                        if (size in 1 until MIN_RECORDING_BYTES) continue
                        val modifiedMs = if (
                            modifiedIndex >= 0 && !cursor.isNull(modifiedIndex)
                        ) {
                            cursor.getLong(modifiedIndex)
                        } else {
                            0L
                        }
                        if (modifiedMs <= 0L) continue
                        val modifiedSec = modifiedMs / 1000L
                        if (modifiedSec < sinceSec || modifiedSec > untilSec) {
                            continue
                        }
                        rows.add(
                            FolderAudioRow(
                                uri = DocumentsContract.buildDocumentUriUsingTree(
                                    parentUri,
                                    documentIdValue,
                                ),
                                name = name,
                                size = size,
                                modifiedMs = modifiedMs,
                                mimeType = mime,
                            ),
                        )
                    }
                }
            } catch (_: Exception) {
                // A provider can deny one branch; keep scanning the rest.
            }
        }
        try {
            visit(treeUri, DocumentsContract.getTreeDocumentId(treeUri), 1)
        } catch (_: Exception) {
            // The persisted tree is no longer usable.
        }
        return rows
    }

    private fun nameContainsPhone(name: String, phoneKey: String): Boolean {
        if (phoneKey.isBlank()) return false
        return name.replace(Regex("[^0-9]"), "").contains(phoneKey)
    }

    private fun findRecordingInFolder(
        phone: String,
        startedAt: Long,
        endedAt: Long,
        durationSeconds: Int,
    ): Map<String, Any?>? {
        val treeUri = recordingsFolderUri() ?: return null
        val callDurationMs = durationSeconds * 1000L
        val callEnd = if (endedAt > 0L) endedAt else startedAt + callDurationMs
        val phoneKey = phone.replace(Regex("[^0-9]"), "").takeLast(10)
        val namedToleranceMs = maxOf(20_000L, (callDurationMs * 0.30).toLong())
        val strictToleranceMs = maxOf(8_000L, (callDurationMs * 0.20).toLong())
        val minModifiedSec = (startedAt - 600_000L) / 1000L
        val maxModifiedSec = (callEnd + 1_800_000L) / 1000L
        val ordered = listFolderAudioRows(
            treeUri,
            minModifiedSec,
            maxModifiedSec,
        ).sortedWith(
            compareByDescending<FolderAudioRow> {
                nameContainsPhone(it.name, phoneKey)
            }.thenByDescending { it.modifiedMs },
        )

        val candidates = mutableListOf<Pair<FolderAudioRow, Boolean>>()
        var durationProbes = 0
        for (row in ordered) {
            val nameMatches = nameContainsPhone(row.name, phoneKey)
            // Filename matches are checked first. The cap keeps a large music
            // folder from making one call block for minutes.
            if (!nameMatches && durationProbes >= 40) continue
            durationProbes += 1
            val durationMs = (readMetadata(row.uri)["durationMs"] as? Long) ?: 0L
            if (durationMs <= 0L) continue
            val durationDelta = kotlin.math.abs(durationMs - callDurationMs)
            val toleranceMs = if (nameMatches) namedToleranceMs else strictToleranceMs
            if (durationDelta > toleranceMs) continue
            val timeClose = kotlin.math.abs(row.modifiedMs - callEnd) <= 600_000L
            if (!nameMatches && !(durationDelta <= 5_000L && timeClose)) continue
            candidates.add(row to timeClose)
        }

        val chosen = chooseUniqueCandidate(candidates) ?: return null
        val copied = copyRecordingToStorage(chosen.uri, "FOLDER_MATCH")
        return copied + mapOf(
            "matchedBy" to if (nameContainsPhone(chosen.name, phoneKey)) {
                "folder_filename_and_duration"
            } else {
                "folder_duration_and_time"
            },
        )
    }

    /**
     * Read-only MediaStore lookup for the exact call. Returns null unless one
     * candidate is uniquely identified. When several recordings share the
     * number/duration window (two calls to the same person), the file written
     * closest to this call's end wins; a tie is never guessed.
     */
    private fun findRecordingForCall(call: MethodCall, result: MethodChannel.Result) {
        val phone = call.argument<String>("phone").orEmpty()
        val startedAt = call.argument<Number>("startedAtMillis")?.toLong() ?: 0L
        val endedAt = call.argument<Number>("endedAtMillis")?.toLong() ?: 0L
        val durationSeconds = call.argument<Number>("durationSeconds")?.toInt() ?: 0
        if (phone.isBlank() || startedAt <= 0L || durationSeconds <= 0) {
            result.success(null)
            return
        }
        try {
            val mediaStoreMatch = if (hasAudioPermission()) {
                findMediaStoreRecording(phone, startedAt, endedAt, durationSeconds)
            } else {
                null
            }
            if (mediaStoreMatch != null) {
                result.success(mediaStoreMatch)
                return
            }
            // Some OEMs keep call recordings outside Android's media index.
            // If the employee selected that folder once, use it as a fallback.
            result.success(
                findRecordingInFolder(phone, startedAt, endedAt, durationSeconds),
            )
        } catch (error: RecordingVerificationException) {
            result.error("VERIFICATION_FAILED", error.message, null)
        } catch (_: Exception) {
            result.success(null)
        }
    }

    /**
     * Prefers the single candidate whose file time is close to this call. That
     * separates consecutive calls to the same number whose recordings can both
     * fall inside the duration tolerance. When no file exposes usable time
     * metadata, a single name/duration match is still accepted; anything else
     * is ambiguous and must not be attached.
     */
    private fun <T> chooseUniqueCandidate(candidates: List<Pair<T, Boolean>>): T? {
        val timeClose = candidates.filter { it.second }
        return when {
            timeClose.size == 1 -> timeClose.first().first
            timeClose.isEmpty() && candidates.size == 1 -> candidates.first().first
            else -> null
        }
    }

    private fun findMediaStoreRecording(
        phone: String,
        startedAt: Long,
        endedAt: Long,
        durationSeconds: Int,
    ): Map<String, Any?>? {
        val callDurationMs = durationSeconds * 1000L
        val callEnd = if (endedAt > 0L) endedAt else startedAt + callDurationMs
        val phoneKey = phone.replace(Regex("[^0-9]"), "").takeLast(10)
        // A dialer may start writing when the call connects, so the file can be
        // shorter than the call. Others include ring time, so it can also be
        // longer. Match the backend's tolerance (max 20 seconds or 30%) when
        // the filename contains the phone number; keep the stricter duration
        // and time rule when the filename has no phone number.
        val namedToleranceMs = maxOf(20_000L, (callDurationMs * 0.30).toLong())
        val strictToleranceMs = maxOf(8_000L, (callDurationMs * 0.20).toLong())
        // Some dialers finalise/scan the file shortly after the call ends, and
        // some change the file time while indexing it.
        val minModifiedSec = (startedAt - 600_000L) / 1000L
        val maxModifiedSec = (callEnd + 1_800_000L) / 1000L

        // Read-only metadata lookup across every accessible volume. The file
        // itself is opened only after the match is proven unique. Music is not
        // excluded here because some OEMs classify call recordings as music;
        // the strict name/duration/time matcher below decides.
        val candidates = mutableListOf<Pair<AudioRow, Boolean>>()
        var durationProbes = 0
        for (row in queryAudioRows(
            minModifiedSec,
            maxModifiedSec,
            limit = 200,
            excludeMusic = false,
        )) {
            if (row.size !in MIN_RECORDING_BYTES..MAX_RECORDING_BYTES) continue
            val nameMatches = nameContainsPhone(row.name, phoneKey)
            var durationMs = row.durationMs
            if (durationMs <= 0L) {
                // Some OEM recorders leave DURATION empty until (or even after)
                // the media scan. Read the real duration only for files whose
                // name already identifies the called number.
                if (!nameMatches || durationProbes >= 12) continue
                durationProbes += 1
                durationMs = (readMetadata(row.uri)["durationMs"] as? Long) ?: 0L
            }
            if (durationMs <= 0L) continue
            val durationDelta = kotlin.math.abs(durationMs - callDurationMs)
            val toleranceMs = if (nameMatches) namedToleranceMs else strictToleranceMs
            val exactDuration = durationDelta <= 5_000L
            val timeClose = kotlin.math.abs(row.modifiedMs - callEnd) <= 600_000L
            if (durationDelta > toleranceMs) continue
            if (!nameMatches && !(exactDuration && timeClose)) continue
            candidates.add(row.copy(durationMs = durationMs) to timeClose)
        }

        val chosen = chooseUniqueCandidate(candidates) ?: return null
        if (chosen.mimeType.isNotBlank() &&
            !chosen.mimeType.startsWith("audio/") &&
            !chosen.mimeType.startsWith("video/3gpp")
        ) {
            return null
        }
        val copied = copyRecordingToStorage(chosen.uri, "MEDIASTORE_MATCH")
        return copied + mapOf(
            "matchedBy" to if (nameContainsPhone(chosen.name, phoneKey)) {
                "filename_and_duration"
            } else {
                "duration_and_time"
            },
        )
    }

    // ------------------------------------------------------------------
    // Verified copy + metadata extraction
    // ------------------------------------------------------------------

    class RecordingVerificationException(message: String) : Exception(message)

    private fun copyRecordingToStorage(uri: Uri, importSource: String): Map<String, Any?> {
        val resolver = context.contentResolver
        var displayName = "call-recording"
        var reportedSize = -1L
        try {
            resolver.query(
                uri,
                arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE),
                null,
                null,
                null,
            )?.use { cursor ->
                if (cursor.moveToFirst()) {
                    val nameIndex = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                    val sizeIndex = cursor.getColumnIndex(OpenableColumns.SIZE)
                    if (nameIndex >= 0) {
                        displayName = cursor.getString(nameIndex) ?: displayName
                    }
                    if (sizeIndex >= 0 && !cursor.isNull(sizeIndex)) {
                        reportedSize = cursor.getLong(sizeIndex)
                    }
                }
            }
        } catch (_: Exception) {
            // Fall back to a generic name; the copy below still validates bytes.
        }

        val extension = displayName.substringAfterLast('.', "").lowercase()
        if (extension !in RECORDING_EXTENSIONS) {
            throw RecordingVerificationException(
                "The selected file type is not a supported call recording format.",
            )
        }
        if (reportedSize > MAX_RECORDING_BYTES) {
            throw RecordingVerificationException(
                "The recording is larger than the 25 MB limit.",
            )
        }

        // Persist the verified copy in app storage, not the cache: the durable
        // recording queue may retry the upload after a process death or an
        // offline period. Only this app-owned copy is deleted after the backend
        // confirms the upload; the OEM/MediaStore original is never touched.
        val targetDir = File(context.filesDir, "call_recordings").apply { mkdirs() }
        val target = File(targetDir, "${UUID.randomUUID()}.$extension")
        val digest = MessageDigest.getInstance("SHA-256")
        var total = 0L
        try {
            resolver.openInputStream(uri)?.use { input ->
                target.outputStream().use { output ->
                    val buffer = ByteArray(1024 * 1024)
                    while (true) {
                        val read = input.read(buffer)
                        if (read <= 0) break
                        total += read
                        if (total > MAX_RECORDING_BYTES) {
                            throw RecordingVerificationException(
                                "The recording is larger than the 25 MB limit.",
                            )
                        }
                        digest.update(buffer, 0, read)
                        output.write(buffer, 0, read)
                    }
                }
            } ?: throw RecordingVerificationException("Could not open the selected file.")
            if (total < MIN_RECORDING_BYTES) {
                throw RecordingVerificationException(
                    "The selected file is empty or too small to be a call recording.",
                )
            }

            val metadata = readMetadata(uri)
            val durationMs = (metadata["durationMs"] as? Long) ?: 0L
            if (durationMs <= 0L) {
                throw RecordingVerificationException(
                    "The selected file has no readable audio duration and was not imported.",
                )
            }
            val mime = (metadata["mimeType"] as? String).orEmpty().ifBlank {
                resolver.getType(uri).orEmpty().ifBlank { "audio/*" }
            }
            if (!mime.startsWith("audio/") && !mime.startsWith("video/3gpp")) {
                throw RecordingVerificationException(
                    "The selected file is not recognised as audio.",
                )
            }

            return mapOf(
                "path" to target.absolutePath,
                "name" to displayName,
                "size" to total,
                "mimeType" to mime,
                "durationMs" to durationMs,
                "checksum" to digest.digest().joinToString("") { "%02x".format(it) },
                "source" to importSource,
                "verified" to true,
                "originUri" to uri.toString(),
            )
        } catch (error: RecordingVerificationException) {
            target.delete()
            throw error
        } catch (error: Exception) {
            target.delete()
            throw RecordingVerificationException(
                "The recording could not be verified: ${error.message ?: "unknown error"}",
            )
        }
    }

    private fun readMetadata(uri: Uri): Map<String, Any?> {
        val retriever = MediaMetadataRetriever()
        return try {
            retriever.setDataSource(context, uri)
            val duration = retriever
                .extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)
                ?.toLongOrNull() ?: 0L
            val mime = retriever
                .extractMetadata(MediaMetadataRetriever.METADATA_KEY_MIMETYPE)
                .orEmpty()
            mapOf("durationMs" to duration, "mimeType" to mime)
        } catch (_: Exception) {
            mapOf("durationMs" to 0L, "mimeType" to "")
        } finally {
            try {
                retriever.release()
            } catch (_: Exception) {
            }
        }
    }

    // ------------------------------------------------------------------
    // Last upload status (mirrors the backend status for diagnostics)
    // ------------------------------------------------------------------

    private fun statusKey(call: MethodCall): String? {
        val callId = call.argument<String>("callId")
            ?: call.argument<Number>("callId")?.toString()
        return callId?.trim()?.takeIf { it.isNotEmpty() }
            ?.let { "$KEY_UPLOAD_STATUS_PREFIX$it" }
    }

    private fun setUploadStatus(call: MethodCall, result: MethodChannel.Result) {
        val key = statusKey(call)
        val status = call.argument<String>("status").orEmpty().uppercase()
        if (key == null || status.isBlank()) {
            result.success(false)
            return
        }
        val payload = JSONObject().apply {
            put("status", status)
            put("detail", call.argument<String>("detail").orEmpty())
            put("updatedAt", System.currentTimeMillis())
        }
        prefs.edit().putString(key, payload.toString()).apply()
        result.success(true)
    }

    private fun getUploadStatus(call: MethodCall): Map<String, Any?>? {
        val key = statusKey(call) ?: return null
        val raw = prefs.getString(key, null) ?: return null
        return try {
            val json = JSONObject(raw)
            mapOf(
                "status" to json.optString("status"),
                "detail" to json.optString("detail"),
                "updatedAt" to json.optLong("updatedAt"),
            )
        } catch (_: Exception) {
            null
        }
    }

    private fun clearUploadStatus(call: MethodCall): Boolean {
        val key = statusKey(call) ?: return false
        prefs.edit().remove(key).apply()
        return true
    }
}
