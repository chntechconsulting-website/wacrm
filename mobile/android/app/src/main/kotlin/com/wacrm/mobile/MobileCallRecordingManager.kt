package com.wacrm.mobile

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.MediaMetadataRetriever
import android.net.Uri
import android.os.Build
import android.os.PowerManager
import android.provider.DocumentsContract
import android.provider.MediaStore
import android.provider.OpenableColumns
import android.telecom.TelecomManager
import android.util.Log
import io.flutter.plugin.common.BinaryMessenger
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest
import java.util.Calendar
import java.util.GregorianCalendar
import java.util.Locale
import java.util.TimeZone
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
        private const val TAG = "WACRM_Recording"
        private const val CHANNEL = "wacrm/mobile_call_recording"
        private const val PICK_REQUEST_CODE = 0x5243
        private const val PICK_FOLDER_REQUEST_CODE = 0x5244
        private const val PREFS = "wacrm_call_recording"
        private const val KEY_UPLOAD_STATUS_PREFIX = "upload_status_"
        private const val KEY_RECORDINGS_FOLDER_URI = "recordings_folder_uri"
        private const val KEY_RECORDINGS_FOLDER_NAME = "recordings_folder_name"
        private const val KEY_RECORDINGS_FOLDER_SELECTED_AT =
            "recordings_folder_selected_at"
        private const val KEY_RECORDINGS_FOLDER_LAST_STATE =
            "recordings_folder_last_state"
        private const val KEY_LAST_BG_AT = "last_bg_sync_at"
        private const val KEY_LAST_BG_SUCCESS = "last_bg_sync_success"
        private const val KEY_LAST_BG_RETRY = "last_bg_sync_retry"
        private const val KEY_LAST_BG_ERROR = "last_bg_sync_error"
        private const val KEY_LAST_BG_SYNCED = "last_bg_sync_synced"
        private const val KEY_LAST_BG_RECORDINGS_PENDING =
            "last_bg_sync_recordings_pending"
        private const val KEY_LAST_BG_FOLDER_STATE = "last_bg_sync_folder_state"
        private const val FOLDER_STATE_NOT_SELECTED = "NOT_SELECTED"
        private const val FOLDER_STATE_VALID = "VALID"
        private const val FOLDER_STATE_VALID_TRANSIENT = "VALID_TRANSIENT"
        private const val FOLDER_STATE_REVOKED = "REVOKED"
        private const val FOLDER_STATE_INVALID = "INVALID"
        private const val MAX_FOLDER_SCAN_DEPTH = 4
        private const val MAX_FOLDER_SCAN_NODES = 4000
        private const val MAX_FOLDER_LISTING_ROWS = 1000
        private const val MAX_MEDIASTORE_LISTING_ROWS = 400
        private const val MAX_MEDIASTORE_FILENAME_ROWS = 400
        private const val MAX_FOLDER_DURATION_PROBES = 160
        private const val MAX_MEDIASTORE_DURATION_PROBES = 80
        private const val RECORDING_ANCHOR_SLACK_MS = 10 * 60 * 1000L
        private const val MAX_RECORDING_BYTES = 25L * 1024 * 1024
        private const val MIN_RECORDING_BYTES = 1024L
        private const val RECENT_WINDOW_DAYS = 30

        private val FOUR_DIGIT_FILENAME_TIMESTAMP = Regex(
            """(?<!\d)(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])[_\- ]?([01]\d|2[0-3])([0-5]\d)([0-5]\d)(?!\d)""",
        )
        private val TWO_DIGIT_FILENAME_TIMESTAMP = Regex(
            """(?<!\d)(\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])[_\- ]?([01]\d|2[0-3])([0-5]\d)([0-5]\d)(?!\d)""",
        )

        /**
         * Parses OEM call-recorder timestamps embedded in filenames such as
         * `_231015_143022` or `_20231015_143022` as device-local wall time.
         * Returns null when no valid recent timestamp is present.
         */
        internal fun parseFilenameTimestampMillis(
            name: String,
            timeZone: TimeZone = TimeZone.getDefault(),
        ): Long? {
            if (name.isBlank()) return null
            for (pattern in listOf(
                FOUR_DIGIT_FILENAME_TIMESTAMP,
                TWO_DIGIT_FILENAME_TIMESTAMP,
            )) {
                for (match in pattern.findAll(name)) {
                    val values = match.groupValues
                    val rawYear = values[1].toIntOrNull() ?: continue
                    val year = if (values[1].length == 2) 2000 + rawYear else rawYear
                    if (year !in 2020..2039) continue
                    val month = values[2].toIntOrNull() ?: continue
                    val day = values[3].toIntOrNull() ?: continue
                    val hour = values[4].toIntOrNull() ?: continue
                    val minute = values[5].toIntOrNull() ?: continue
                    val second = values[6].toIntOrNull() ?: continue
                    try {
                        val calendar = GregorianCalendar(timeZone, Locale.US).apply {
                            isLenient = false
                            clear()
                            set(year, month - 1, day, hour, minute, second)
                        }
                        val millis = calendar.timeInMillis
                        val verify = GregorianCalendar(timeZone, Locale.US).apply {
                            timeInMillis = millis
                        }
                        if (verify.get(Calendar.YEAR) == year &&
                            verify.get(Calendar.MONTH) == month - 1 &&
                            verify.get(Calendar.DAY_OF_MONTH) == day &&
                            verify.get(Calendar.HOUR_OF_DAY) == hour &&
                            verify.get(Calendar.MINUTE) == minute &&
                            verify.get(Calendar.SECOND) == second
                        ) {
                            return millis
                        }
                    } catch (_: Exception) {
                        // Try another candidate match.
                    }
                }
            }
            return null
        }

        private fun filenameDatePatterns(
            startedAt: Long,
            callEnd: Long,
            timeZone: TimeZone = TimeZone.getDefault(),
        ): List<String> {
            val startDay = Calendar.getInstance(timeZone, Locale.US).apply {
                timeInMillis = startedAt - RECORDING_ANCHOR_SLACK_MS
                set(Calendar.HOUR_OF_DAY, 0)
                set(Calendar.MINUTE, 0)
                set(Calendar.SECOND, 0)
                set(Calendar.MILLISECOND, 0)
            }
            val endDay = Calendar.getInstance(timeZone, Locale.US).apply {
                timeInMillis = callEnd + RECORDING_ANCHOR_SLACK_MS
                set(Calendar.HOUR_OF_DAY, 0)
                set(Calendar.MINUTE, 0)
                set(Calendar.SECOND, 0)
                set(Calendar.MILLISECOND, 0)
            }
            val patterns = linkedSetOf<String>()
            var guard = 0
            while (!startDay.after(endDay) && guard < 16) {
                val year = startDay.get(Calendar.YEAR)
                val month = startDay.get(Calendar.MONTH) + 1
                val day = startDay.get(Calendar.DAY_OF_MONTH)
                patterns.add(
                    String.format(Locale.US, "%%%04d%02d%02d%%", year, month, day),
                )
                patterns.add(
                    String.format(
                        Locale.US,
                        "%%%02d%02d%02d%%",
                        year % 100,
                        month,
                        day,
                    ),
                )
                startDay.add(Calendar.DAY_OF_MONTH, 1)
                guard += 1
            }
            return patterns.toList()
        }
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

        private fun sharedPrefs(context: Context) =
            context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

        private fun safeDecode(value: String): String {
            return try {
                Uri.decode(value)
            } catch (_: Exception) {
                value
            }
        }

        private fun normalizedTreePath(uri: Uri): String {
            val raw = uri.encodedPath ?: uri.path ?: ""
            return safeDecode(raw).trimEnd('/').lowercase()
        }

        /**
         * Tolerant comparison of two SAF tree URIs. Providers differ in
         * trailing slashes, percent-encoding and scheme/authority casing, so
         * exact string equality can wrongly discard a still-valid persisted
         * folder grant after a restart or OEM update.
         */
        private fun sameTreeUri(a: Uri, b: Uri): Boolean {
            if (a.scheme?.lowercase() != b.scheme?.lowercase()) return false
            if (a.authority?.lowercase() != b.authority?.lowercase()) return false
            if (normalizedTreePath(a) != normalizedTreePath(b)) return false
            val treeA = try {
                DocumentsContract.getTreeDocumentId(a)
            } catch (_: Exception) {
                null
            }
            val treeB = try {
                DocumentsContract.getTreeDocumentId(b)
            } catch (_: Exception) {
                null
            }
            if (treeA != null && treeB != null) {
                return safeDecode(treeA).trimEnd('/').lowercase() ==
                    safeDecode(treeB).trimEnd('/').lowercase()
            }
            return true
        }

        private fun hasPersistedReadPermission(context: Context, uri: Uri): Boolean {
            return try {
                context.contentResolver.persistedUriPermissions.any { permission ->
                    permission.isReadPermission && sameTreeUri(permission.uri, uri)
                }
            } catch (error: Exception) {
                Log.w(
                    TAG,
                    "Could not inspect persisted folder permissions: ${error.message}",
                )
                false
            }
        }

        private fun releasePersistedGrant(context: Context, uri: Uri) {
            try {
                val resolver = context.contentResolver
                val flags = resolver.persistedUriPermissions
                    .filter { sameTreeUri(it.uri, uri) }
                    .fold(0) { accumulated, permission ->
                        var next = accumulated
                        if (permission.isReadPermission) {
                            next = next or Intent.FLAG_GRANT_READ_URI_PERMISSION
                        }
                        if (permission.isWritePermission) {
                            next = next or Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                        }
                        next
                    }
                if (flags != 0) {
                    resolver.releasePersistableUriPermission(uri, flags)
                } else {
                    try {
                        resolver.releasePersistableUriPermission(
                            uri,
                            Intent.FLAG_GRANT_READ_URI_PERMISSION,
                        )
                    } catch (_: Exception) {
                        // The provider may already have revoked access.
                    }
                }
            } catch (error: Exception) {
                Log.w(
                    TAG,
                    "Could not release previous folder permission: ${error.message}",
                )
            }
        }

        /**
         * Directly queries the tree root to prove the grant actually still
         * works, instead of trusting a URI string comparison alone.
         */
        private fun probeTreeAccess(context: Context, uri: Uri): Boolean {
            return try {
                val documentId = DocumentsContract.getTreeDocumentId(uri)
                val childrenUri = DocumentsContract.buildChildDocumentsUriUsingTree(
                    uri,
                    documentId,
                )
                context.contentResolver.query(
                    childrenUri,
                    arrayOf(DocumentsContract.Document.COLUMN_DOCUMENT_ID),
                    null,
                    null,
                    null,
                )?.use { true } ?: false
            } catch (error: Exception) {
                Log.w(
                    TAG,
                    "Recordings folder access probe failed for $uri: ${error.message}",
                )
                false
            }
        }

        private fun folderDisplayName(
            context: Context,
            uri: Uri,
            preferred: String? = null,
        ): String {
            if (!preferred.isNullOrBlank()) return preferred
            try {
                val documentId = DocumentsContract.getTreeDocumentId(uri)
                val documentUri = DocumentsContract.buildDocumentUriUsingTree(
                    uri,
                    documentId,
                )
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
            } catch (error: Exception) {
                Log.d(TAG, "Could not query folder display name: ${error.message}")
            }
            val decoded = safeDecode(uri.lastPathSegment ?: "")
            return decoded
                .substringAfterLast(':')
                .substringAfterLast('/')
                .takeIf { it.isNotBlank() }
                ?: "Selected folder"
        }

        private fun logFolderStateTransition(
            prefs: android.content.SharedPreferences,
            state: String,
            persistedGrant: Boolean,
            probeSucceeded: Boolean,
            error: String?,
            uri: String?,
        ) {
            val previous = prefs.getString(KEY_RECORDINGS_FOLDER_LAST_STATE, null)
            if (previous == state) return
            Log.i(
                TAG,
                "Recordings folder state: ${previous ?: "UNKNOWN"} -> $state " +
                    "(persisted=$persistedGrant probe=$probeSucceeded " +
                    "uri=${uri ?: "-"} error=${error ?: "-"})",
            )
            prefs.edit().putString(KEY_RECORDINGS_FOLDER_LAST_STATE, state).apply()
        }

        private fun inspectFolderAccess(context: Context): FolderAccess {
            val prefs = sharedPrefs(context)
            val raw = prefs.getString(KEY_RECORDINGS_FOLDER_URI, null)
                ?.trim()
                .orEmpty()
            val selectedAt = prefs.getLong(KEY_RECORDINGS_FOLDER_SELECTED_AT, 0L)
            val savedName = prefs.getString(KEY_RECORDINGS_FOLDER_NAME, null)
                ?.takeIf { it.isNotBlank() }
            if (raw.isEmpty()) {
                logFolderStateTransition(
                    prefs,
                    FOLDER_STATE_NOT_SELECTED,
                    persistedGrant = false,
                    probeSucceeded = false,
                    error = null,
                    uri = null,
                )
                return FolderAccess(
                    state = FOLDER_STATE_NOT_SELECTED,
                    uri = null,
                    storedUri = null,
                    name = null,
                    persistedGrant = false,
                    probeSucceeded = false,
                    error = null,
                    selectedAt = 0L,
                )
            }
            val uri = try {
                Uri.parse(raw)
            } catch (_: Exception) {
                val error = "Saved folder URI is invalid."
                logFolderStateTransition(
                    prefs,
                    FOLDER_STATE_INVALID,
                    persistedGrant = false,
                    probeSucceeded = false,
                    error = error,
                    uri = raw,
                )
                return FolderAccess(
                    state = FOLDER_STATE_INVALID,
                    uri = null,
                    storedUri = raw,
                    name = savedName,
                    persistedGrant = false,
                    probeSucceeded = false,
                    error = error,
                    selectedAt = selectedAt,
                )
            }
            val persisted = hasPersistedReadPermission(context, uri)
            val probe = probeTreeAccess(context, uri)
            val name = savedName ?: folderDisplayName(context, uri, null)
            val state: String
            val error: String?
            when {
                probe -> {
                    state = if (persisted) {
                        FOLDER_STATE_VALID
                    } else {
                        FOLDER_STATE_VALID_TRANSIENT
                    }
                    error = null
                }
                !persisted -> {
                    state = FOLDER_STATE_REVOKED
                    error =
                        "Android revoked access to the recordings folder. " +
                            "Choose the folder again once."
                }
                else -> {
                    state = FOLDER_STATE_INVALID
                    error =
                        "The recordings folder is no longer readable. " +
                            "Choose the folder again once."
                }
            }
            logFolderStateTransition(
                prefs,
                state,
                persistedGrant = persisted,
                probeSucceeded = probe,
                error = error,
                uri = raw,
            )
            return FolderAccess(
                state = state,
                uri = uri,
                storedUri = raw,
                name = name,
                persistedGrant = persisted,
                probeSucceeded = probe,
                error = error,
                selectedAt = selectedAt,
            )
        }

        fun folderStateCode(context: Context): String =
            inspectFolderAccess(context).state

        fun folderAccessSummary(context: Context): String {
            val access = inspectFolderAccess(context)
            return "state=${access.state} configured=${access.storedUri != null} " +
                "persistedGrant=${access.persistedGrant} " +
                "probe=${access.probeSucceeded} " +
                "batteryOptimizationIgnored=" +
                "${isIgnoringBatteryOptimizations(context)}"
        }

        fun isIgnoringBatteryOptimizations(context: Context): Boolean {
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) return true
            return try {
                val power = context.getSystemService(
                    Context.POWER_SERVICE,
                ) as? PowerManager
                power?.isIgnoringBatteryOptimizations(context.packageName) == true
            } catch (_: Exception) {
                // Do not nag when an OEM hides the battery state.
                true
            }
        }

        private fun oemBackgroundHint(family: String): String {
            return when (family) {
                "SAMSUNG" ->
                    "On Samsung One UI open Settings -> Battery -> Background " +
                        "usage limits and add WACRM to Never sleeping apps; also " +
                        "allow background activity for WACRM."
                "XIAOMI" ->
                    "On Xiaomi/Redmi/POCO open Settings -> Apps -> Manage apps " +
                        "-> WACRM, set Battery saver to No restrictions, and " +
                        "enable Autostart."
                "VIVO" ->
                    "On Vivo open Settings -> Battery -> Background power " +
                        "consumption management -> WACRM and allow background " +
                        "power consumption; enable Autostart."
                "OPPO", "REALME", "ONEPLUS" ->
                    "On ColorOS/OxygenOS open Settings -> Battery -> App battery " +
                        "management -> WACRM and allow background activity; " +
                        "enable Auto launch."
                "HUAWEI", "HONOR" ->
                    "On Huawei/Honor open Settings -> Battery -> Launch -> WACRM " +
                        "and allow automatic management or all background activity."
                else ->
                    "Open Android Settings -> Apps -> WACRM -> Battery and allow " +
                        "unrestricted background activity."
            }
        }

        private fun backgroundRestrictionGuidance(
            family: String,
            ignoringBatteryOptimizations: Boolean,
        ): String {
            val hint = oemBackgroundHint(family)
            return if (ignoringBatteryOptimizations) {
                "Battery optimization is already disabled for WACRM. If " +
                    "background sync is still delayed, check the manufacturer " +
                    "setting: $hint"
            } else {
                "Battery optimization is active for WACRM and can delay automatic " +
                    "recording uploads. Tap Battery settings and allow unrestricted " +
                    "background usage. $hint"
            }
        }

        /**
         * Persists the outcome of the last WorkManager pass so the diagnostics
         * sheet can show whether background sync actually ran and whether the
         * recordings folder was accessible.
         */
        fun recordBackgroundSyncResult(
            context: Context,
            success: Boolean,
            retry: Boolean,
            error: String?,
            synced: Int,
            recordingsPending: Int,
            folderState: String?,
        ) {
            try {
                val prefs = sharedPrefs(context)
                val committed = prefs.edit()
                    .putLong(KEY_LAST_BG_AT, System.currentTimeMillis())
                    .putBoolean(KEY_LAST_BG_SUCCESS, success)
                    .putBoolean(KEY_LAST_BG_RETRY, retry)
                    .putString(KEY_LAST_BG_ERROR, error)
                    .putInt(KEY_LAST_BG_SYNCED, synced)
                    .putInt(KEY_LAST_BG_RECORDINGS_PENDING, recordingsPending)
                    .putString(KEY_LAST_BG_FOLDER_STATE, folderState)
                    .commit()
                Log.i(
                    TAG,
                    "Background sync result persisted (commit=$committed): " +
                        "success=$success retry=$retry synced=$synced " +
                        "recordingsPending=$recordingsPending " +
                        "folderState=${folderState ?: "-"} " +
                        "error=${error ?: "-"}",
                )
            } catch (error: Exception) {
                Log.w(
                    TAG,
                    "Could not persist background sync result: ${error.message}",
                )
            }
        }
    }

    private data class FolderAccess(
        val state: String,
        val uri: Uri?,
        val storedUri: String?,
        val name: String?,
        val persistedGrant: Boolean,
        val probeSucceeded: Boolean,
        val error: String?,
        val selectedAt: Long,
    ) {
        val accessible: Boolean
            get() = state == FOLDER_STATE_VALID ||
                state == FOLDER_STATE_VALID_TRANSIENT
        val needsReselection: Boolean
            get() = state == FOLDER_STATE_REVOKED ||
                state == FOLDER_STATE_INVALID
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
        val filenameTimestampMs: Long? = null,
    )

    private data class RecordingAnchor(
        val timeMs: Long?,
        val fromFilename: Boolean,
    ) {
        val hasTime: Boolean get() = timeMs != null && timeMs > 0L
    }

    private data class RecordingCandidate<T>(
        val row: T,
        val nameMatches: Boolean,
        val anchorMs: Long?,
        val anchorDistanceMs: Long?,
    )

    /**
     * The filename timestamp is the primary anchor because Android's modified
     * time can be reset by a copy, backup restore or media scan. Modified time
     * is only a fallback when the filename has no timestamp.
     */
    private fun resolveRecordingAnchor(
        name: String,
        modifiedMs: Long,
        filenameTimestampMs: Long? = null,
    ): RecordingAnchor {
        val filenameTime =
            filenameTimestampMs ?: parseFilenameTimestampMillis(name)
        if (filenameTime != null && filenameTime > 0L) {
            return RecordingAnchor(filenameTime, true)
        }
        if (modifiedMs > 0L) {
            return RecordingAnchor(modifiedMs, false)
        }
        return RecordingAnchor(null, false)
    }

    private fun anchorDistanceMs(
        anchorMs: Long,
        startedAt: Long,
        callEnd: Long,
    ): Long {
        return when {
            anchorMs < startedAt -> startedAt - anchorMs
            anchorMs > callEnd -> anchorMs - callEnd
            else -> 0L
        }
    }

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
        sinceSec: Long?,
        untilSec: Long?,
        limit: Int = 200,
        excludeMusic: Boolean = true,
        namePatterns: List<String> = emptyList(),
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
        val selectionParts = mutableListOf<String>()
        val selectionArgs = mutableListOf<String>()
        if (sinceSec != null && untilSec != null) {
            selectionParts.add(
                "(${MediaStore.Audio.Media.DATE_MODIFIED} >= ? AND " +
                    "${MediaStore.Audio.Media.DATE_MODIFIED} <= ?)",
            )
            selectionArgs.add(sinceSec.toString())
            selectionArgs.add(untilSec.toString())
        }
        for (pattern in namePatterns) {
            selectionParts.add(
                "${MediaStore.Audio.Media.DISPLAY_NAME} LIKE ?",
            )
            selectionArgs.add(pattern)
        }
        if (selectionParts.isEmpty()) return emptyList()
        var selection = selectionParts.joinToString(" OR ")
        if (selectionParts.size > 1) selection = "($selection)"
        if (excludeMusic) {
            selection = "${MediaStore.Audio.Media.IS_MUSIC} = 0 AND $selection"
        }
        val selectionArgsArray = selectionArgs.toTypedArray()
        val rows = mutableListOf<AudioRow>()
        val seen = mutableSetOf<String>()
        for (volume in audioVolumes()) {
            try {
                context.contentResolver.query(
                    volumeUri(volume),
                    projection,
                    selection,
                    selectionArgsArray,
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
                        val name = (if (nameIndex >= 0) {
                            cursor.getString(nameIndex)
                        } else {
                            null
                        }).orEmpty()
                        rows.add(
                            AudioRow(
                                uri = uri,
                                name = name,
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
                                filenameTimestampMs =
                                    parseFilenameTimestampMillis(name),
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
        val folderAccess = inspectFolderAccess(context)
        val folderUri = if (folderAccess.accessible) folderAccess.uri else null
        val folderName = if (folderAccess.storedUri != null) {
            folderAccess.name
        } else {
            null
        }
        val dialerPackage = defaultDialerPackage()
        val googlePhoneDefault = isGooglePhonePackage(dialerPackage)
        val googlePhoneInstalled = googlePhoneDefault ||
            isPackageInstalled(GOOGLE_PHONE_PACKAGE)
        val nowSec = System.currentTimeMillis() / 1000L
        val sinceSec = nowSec - RECENT_WINDOW_DAYS * 24L * 60L * 60L
        val readableRows = if (audioPermission) {
            queryAudioRows(
                sinceSec,
                nowSec + 60L,
                limit = MAX_MEDIASTORE_LISTING_ROWS,
            )
        } else {
            emptyList()
        }
        val folderRows = folderUri?.let { treeUri ->
            try {
                listFolderAudioRows(
                    treeUri,
                    sinceSec,
                    nowSec + 60L,
                    limit = MAX_FOLDER_LISTING_ROWS,
                )
            } catch (error: Exception) {
                Log.w(
                    TAG,
                    "Could not scan recordings folder for capability: ${error.message}",
                )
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
        val automaticSync = !googlePhoneDefault &&
            (audioPermission || folderAccess.accessible)
        val recorderPackages = installedRecorderPackages()
        val oemRecordingMayExist = family in setOf(
            "SAMSUNG", "VIVO", "OPPO", "REALME", "ONEPLUS", "XIAOMI", "HUAWEI",
            "HONOR", "MOTOROLA", "OTHER",
        )
        val capability = when {
            audioPermission -> "AUTOMATIC_MEDIASTORE"
            folderAccess.accessible -> "AUTOMATIC_FOLDER"
            else -> "MANUAL_IMPORT_ONLY"
        }
        val compatibilityStatus = when {
            googlePhoneDefault -> STATUS_GOOGLE_PHONE_RESTRICTED
            !audioPermission && !folderAccess.accessible ->
                STATUS_AUTOMATIC_RECORDING_NOT_SUPPORTED
            detectedRecordingCount > 0 -> STATUS_RECORDING_DETECTED
            else -> STATUS_AUTOMATIC_RECORDING_SUPPORTED
        }
        val folderSuggestions = recordingFolderSuggestions(family)
        val ignoringBatteryOptimizations =
            isIgnoringBatteryOptimizations(context)
        val restrictionGuidance = backgroundRestrictionGuidance(
            family,
            ignoringBatteryOptimizations,
        )
        val lastBackgroundSyncAt = prefs.getLong(KEY_LAST_BG_AT, 0L)
        val lastBackgroundSyncSuccess =
            prefs.getBoolean(KEY_LAST_BG_SUCCESS, false)
        val lastBackgroundSyncRetry =
            prefs.getBoolean(KEY_LAST_BG_RETRY, false)
        val lastBackgroundSyncError =
            prefs.getString(KEY_LAST_BG_ERROR, null)
        val lastBackgroundSyncSynced = prefs.getInt(KEY_LAST_BG_SYNCED, 0)
        val lastBackgroundSyncRecordingsPending =
            prefs.getInt(KEY_LAST_BG_RECORDINGS_PENDING, 0)
        val lastBackgroundSyncFolderState =
            prefs.getString(KEY_LAST_BG_FOLDER_STATE, null)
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
            if (folderAccess.accessible) {
                add(
                    "Recordings folder access is authorised for \"" +
                        (folderName ?: "Selected folder") +
                        "\". WACRM also scans this folder for matching call audio."
                )
                if (!folderAccess.persistedGrant) {
                    add(
                        "Android did not persist folder access across restarts. " +
                            "If access is lost after restarting the phone, choose " +
                            "the recordings folder again once."
                    )
                }
                if (!audioPermission) {
                    add(
                        "Android audio media access is not granted, so only the " +
                            "selected recordings folder is scanned."
                    )
                }
            } else if (folderAccess.needsReselection) {
                add(
                    "The previously selected recordings folder \"" +
                        (folderName ?: "Selected folder") +
                        "\" is no longer accessible. " +
                        (folderAccess.error ?: "Choose the folder again once.") +
                        " Automatic uploads resume after you re-select it once."
                )
                if (!audioPermission) {
                    add(
                        "Android audio media access is not granted, so only a " +
                            "valid recordings folder can be scanned."
                    )
                }
            } else if (!audioPermission) {
                add(
                    "Audio media permission is not granted, so automatic file " +
                        "discovery is disabled. You can choose the recorder folder " +
                        "or use the system file picker."
                )
            }
            if (audioPermission && readableRows.isEmpty() &&
                !folderAccess.accessible && !googlePhoneDefault
            ) {
                add(
                    "No recent readable MediaStore recordings were found. If the " +
                        "OEM dialer records calls, its folder may not be indexed by " +
                        "Android media scan; choose the recorder folder or use " +
                        "Choose a file instead."
                )
            }
            if (!ignoringBatteryOptimizations) {
                add("Background sync reliability: $restrictionGuidance")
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
            "recordingsFolderConfigured" to (folderAccess.storedUri != null),
            "recordingsFolderName" to folderName,
            "recordingsFolderPermissionState" to folderAccess.state,
            "recordingsFolderPersisted" to folderAccess.persistedGrant,
            "recordingsFolderAccessible" to folderAccess.accessible,
            "recordingsFolderNeedsReselection" to folderAccess.needsReselection,
            "recordingsFolderError" to folderAccess.error,
            "recordingsFolderSelectedAt" to folderAccess.selectedAt,
            "batteryOptimizationIgnored" to ignoringBatteryOptimizations,
            "backgroundRestrictionGuidance" to restrictionGuidance,
            "lastBackgroundSyncAt" to lastBackgroundSyncAt,
            "lastBackgroundSyncSuccess" to lastBackgroundSyncSuccess,
            "lastBackgroundSyncRetry" to lastBackgroundSyncRetry,
            "lastBackgroundSyncError" to lastBackgroundSyncError,
            "lastBackgroundSyncSynced" to lastBackgroundSyncSynced,
            "lastBackgroundSyncRecordingsPending" to
                lastBackgroundSyncRecordingsPending,
            "lastBackgroundSyncFolderState" to lastBackgroundSyncFolderState,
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
            // All four SAF flags are requested so descendant documents remain
            // readable after process death/restart on OEM document providers.
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION)
            addFlags(Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION)
            addFlags(Intent.FLAG_GRANT_PREFIX_URI_PERMISSION)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                val existing = recordingsFolderUri()
                if (existing != null) {
                    try {
                        putExtra(DocumentsContract.EXTRA_INITIAL_URI, existing)
                    } catch (_: Exception) {
                        // The picker still opens at its default location.
                    }
                }
            }
        }
        try {
            host.startActivityForResult(intent, PICK_FOLDER_REQUEST_CODE)
            Log.i(
                TAG,
                "Opened recordings folder picker with persistent " +
                    "read/write/prefix flags.",
            )
        } catch (error: Exception) {
            pendingFolderResult = null
            Log.e(TAG, "Could not open recordings folder picker: ${error.message}")
            result.error("PICKER_UNAVAILABLE", error.message, null)
        }
    }

    private fun handleRecordingsFolderResult(resultCode: Int, data: Intent?) {
        // The Dart callback may be gone after activity recreation/process death;
        // the persisted grant and folder metadata must still be saved.
        val pending = pendingFolderResult
        pendingFolderResult = null
        val uri = data?.data
        if (resultCode != Activity.RESULT_OK || uri == null) {
            Log.i(
                TAG,
                "Recordings folder picker cancelled or returned no URI " +
                    "(resultCode=$resultCode).",
            )
            pending?.success(mapOf("cancelled" to true))
            return
        }
        val returnedFlags = data.flags
        val readFlag = Intent.FLAG_GRANT_READ_URI_PERMISSION
        val writeFlag = Intent.FLAG_GRANT_WRITE_URI_PERMISSION
        var takeFlags = returnedFlags and (readFlag or writeFlag)
        if (takeFlags == 0) takeFlags = readFlag
        Log.i(
            TAG,
            "Folder picker result: uri=$uri returnedFlags=" +
                "0x${Integer.toHexString(returnedFlags)} takeFlags=" +
                "0x${Integer.toHexString(takeFlags)}",
        )
        var persistError: Exception? = null
        fun tryTakePersistable(flags: Int): Boolean {
            return try {
                context.contentResolver.takePersistableUriPermission(uri, flags)
                true
            } catch (error: Exception) {
                persistError = error
                false
            }
        }
        var persisted = tryTakePersistable(takeFlags)
        if (!persisted && takeFlags != readFlag) {
            Log.w(
                TAG,
                "Persisting folder grant with flags " +
                    "0x${Integer.toHexString(takeFlags)} failed " +
                    "(${persistError?.message}); retrying read-only.",
            )
            persisted = tryTakePersistable(readFlag)
        }
        val probe = probeTreeAccess(context, uri)
        if (!probe) {
            val message = persistError?.message
                ?: "Android did not grant access to this folder."
            Log.e(
                TAG,
                "Folder selection failed: persisted=$persisted probe=false " +
                    "error=$message",
            )
            if (persisted) releasePersistedGrant(context, uri)
            pending?.error("FOLDER_ACCESS_FAILED", message, null)
            return
        }
        if (!persisted) {
            Log.w(
                TAG,
                "Folder access works for this session but Android did not " +
                    "persist it: ${persistError?.message ?: "unknown reason"}",
            )
        }
        val name = folderDisplayName(context, uri, null)
        val previousRaw = prefs.getString(KEY_RECORDINGS_FOLDER_URI, null)
        val committed = prefs.edit()
            .putString(KEY_RECORDINGS_FOLDER_URI, uri.toString())
            .putString(KEY_RECORDINGS_FOLDER_NAME, name)
            .putLong(KEY_RECORDINGS_FOLDER_SELECTED_AT, System.currentTimeMillis())
            .commit()
        if (!committed) {
            Log.e(TAG, "Failed to save recordings folder metadata synchronously.")
            if (persisted) releasePersistedGrant(context, uri)
            pending?.error(
                "FOLDER_SAVE_FAILED",
                "The folder selection could not be saved on this device.",
                null,
            )
            return
        }
        if (!previousRaw.isNullOrBlank()) {
            try {
                val previous = Uri.parse(previousRaw)
                if (!sameTreeUri(previous, uri)) {
                    releasePersistedGrant(context, previous)
                    Log.i(TAG, "Released previous recordings folder grant.")
                }
            } catch (_: Exception) {
                // The old URI was malformed; nothing to release.
            }
        }
        Log.i(
            TAG,
            "Recordings folder saved: name=$name persisted=$persisted " +
                "probe=$probe commit=true",
        )
        val access = inspectFolderAccess(context)
        val payload = mapOf(
            "cancelled" to false,
            "folderName" to (access.name ?: name),
            "uri" to uri.toString(),
            "persisted" to persisted,
            "permissionState" to access.state,
        )
        if (pending != null) {
            pending.success(payload)
        } else {
            Log.i(
                TAG,
                "Recordings folder saved without a pending Dart callback " +
                    "(activity was recreated).",
            )
        }
    }

    private fun recordingsFolderUri(): Uri? {
        val access = inspectFolderAccess(context)
        return if (access.accessible) access.uri else null
    }

    private fun clearRecordingsFolder(): Boolean {
        val raw = prefs.getString(KEY_RECORDINGS_FOLDER_URI, null)
        if (!raw.isNullOrBlank()) {
            try {
                releasePersistedGrant(context, Uri.parse(raw))
            } catch (_: Exception) {
                // The provider may already have revoked access.
            }
        }
        val committed = prefs.edit()
            .remove(KEY_RECORDINGS_FOLDER_URI)
            .remove(KEY_RECORDINGS_FOLDER_NAME)
            .remove(KEY_RECORDINGS_FOLDER_SELECTED_AT)
            .remove(KEY_RECORDINGS_FOLDER_LAST_STATE)
            .commit()
        Log.i(TAG, "Cleared recordings folder (commit=$committed).")
        return committed
    }

    private data class FolderAudioRow(
        val uri: Uri,
        val name: String,
        val size: Long,
        val modifiedMs: Long,
        val mimeType: String,
        val filenameTimestampMs: Long? = null,
    )

    /**
     * Lists audio files from the employee-selected tree. It scans up to
     * [MAX_FOLDER_SCAN_DEPTH] folder levels (capped at [MAX_FOLDER_SCAN_NODES]
     * nodes), covering layouts such as Recordings/Call, Recordings/Record/Call,
     * Record/CallRecord and MIUI/sound_recorder/call_rec even when the employee
     * selects a parent folder.
     */
    private fun listFolderAudioRows(
        treeUri: Uri,
        sinceSec: Long,
        untilSec: Long,
        limit: Int = MAX_FOLDER_LISTING_ROWS,
        includeUnknownModified: Boolean = false,
    ): List<FolderAudioRow> {
        val rows = mutableListOf<FolderAudioRow>()
        val seen = mutableSetOf<String>()
        var visitedNodes = 0
        var queryErrors = 0
        fun visit(parentUri: Uri, documentId: String, depth: Int) {
            if (rows.size >= limit || visitedNodes >= MAX_FOLDER_SCAN_NODES) return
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
                        if (visitedNodes >= MAX_FOLDER_SCAN_NODES) break
                        visitedNodes += 1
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
                        val filenameTimestampMs =
                            parseFilenameTimestampMillis(name)
                        val modifiedInWindow = modifiedMs > 0L &&
                            modifiedMs / 1000L >= sinceSec &&
                            modifiedMs / 1000L <= untilSec
                        val filenameInWindow = filenameTimestampMs != null &&
                            filenameTimestampMs / 1000L >= sinceSec &&
                            filenameTimestampMs / 1000L <= untilSec
                        val unknownTime =
                            modifiedMs <= 0L && filenameTimestampMs == null
                        if (!modifiedInWindow &&
                            !filenameInWindow &&
                            !(unknownTime && includeUnknownModified)
                        ) {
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
                                filenameTimestampMs = filenameTimestampMs,
                            ),
                        )
                    }
                }
            } catch (error: Exception) {
                queryErrors += 1
                // A provider can deny one branch; keep scanning the rest.
                Log.w(
                    TAG,
                    "Folder scan query failed for document $documentId: " +
                        "${error.message}",
                )
            }
        }
        try {
            visit(
                treeUri,
                DocumentsContract.getTreeDocumentId(treeUri),
                MAX_FOLDER_SCAN_DEPTH,
            )
        } catch (error: Exception) {
            Log.w(TAG, "Folder scan failed for $treeUri: ${error.message}")
        }
        Log.d(
            TAG,
            "Folder scan found ${rows.size} audio row(s) " +
                "(visited=$visitedNodes errors=$queryErrors " +
                "maxDepth=$MAX_FOLDER_SCAN_DEPTH limit=$limit).",
        )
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
        val treeUri = recordingsFolderUri()
        if (treeUri == null) {
            val access = inspectFolderAccess(context)
            if (access.storedUri != null) {
                Log.w(
                    TAG,
                    "Folder recording lookup skipped: state=${access.state} " +
                        "error=${access.error ?: "no access"}",
                )
            }
            return null
        }
        val callDurationMs = durationSeconds * 1000L
        val callEnd = if (endedAt > 0L) endedAt else startedAt + callDurationMs
        val phoneKey = phone.replace(Regex("[^0-9]"), "").takeLast(10)
        val durationToleranceMs = maxOf(20_000L, (callDurationMs * 0.30).toLong())
        val minModifiedSec = (startedAt - RECORDING_ANCHOR_SLACK_MS) / 1000L
        val maxModifiedSec = (callEnd + RECORDING_ANCHOR_SLACK_MS) / 1000L
        val scanned = listFolderAudioRows(
            treeUri,
            minModifiedSec,
            maxModifiedSec,
            includeUnknownModified = true,
        )
        val ordered = scanned.mapNotNull { row ->
            val nameMatches = nameContainsPhone(row.name, phoneKey)
            val anchor = resolveRecordingAnchor(
                row.name,
                row.modifiedMs,
                row.filenameTimestampMs,
            )
            val distance = anchor.timeMs?.let {
                anchorDistanceMs(it, startedAt, callEnd)
            }
            when {
                distance != null -> {
                    if (distance > RECORDING_ANCHOR_SLACK_MS) {
                        null
                    } else {
                        RecordingCandidate(row, nameMatches, anchor.timeMs, distance)
                    }
                }
                // A file with no timestamp metadata is only considered when
                // the filename itself names the called number; anything else
                // cannot be proven to belong to this call.
                nameMatches -> RecordingCandidate(row, nameMatches, null, null)
                else -> null
            }
        }.sortedWith(
            compareBy<RecordingCandidate<FolderAudioRow>> {
                it.anchorDistanceMs == null
            }
                .thenBy { it.anchorDistanceMs ?: Long.MAX_VALUE }
                .thenByDescending { it.nameMatches }
                .thenByDescending { it.row.modifiedMs },
        )

        val candidates = mutableListOf<RecordingCandidate<FolderAudioRow>>()
        var durationProbes = 0
        for (entry in ordered) {
            // Closest anchors are probed first. The cap keeps a large music
            // folder from making one call block for minutes.
            if (durationProbes >= MAX_FOLDER_DURATION_PROBES) break
            durationProbes += 1
            val durationMs = (readMetadata(entry.row.uri)["durationMs"] as? Long) ?: 0L
            if (durationMs <= 0L) continue
            val durationDelta = kotlin.math.abs(durationMs - callDurationMs)
            if (durationDelta > durationToleranceMs) continue
            candidates.add(entry)
        }

        val chosen = chooseUniqueCandidate(candidates)
        if (chosen == null) {
            Log.d(
                TAG,
                "Folder lookup found no unique match " +
                    "(scanned=${scanned.size} ordered=${ordered.size} " +
                    "candidates=${candidates.size} phoneSuffix=${phoneKey.takeLast(4)}).",
            )
            return null
        }
        Log.i(
            TAG,
            "Folder lookup matched ${chosen.row.name} " +
                "(anchorMs=${chosen.anchorMs} distanceMs=${chosen.anchorDistanceMs} " +
                "scanned=${scanned.size} candidates=${candidates.size}).",
        )
        val copied = copyRecordingToStorage(chosen.row.uri, "FOLDER_MATCH")
        return copied + mapOf(
            "matchedBy" to if (chosen.nameMatches) {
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
                Log.i(
                    TAG,
                    "MediaStore recording matched " +
                        "(${mediaStoreMatch["matchedBy"]}).",
                )
                result.success(mediaStoreMatch)
                return
            }
            // Some OEMs keep call recordings outside Android's media index.
            // If the employee selected that folder once, use it as a fallback.
            val folderMatch =
                findRecordingInFolder(phone, startedAt, endedAt, durationSeconds)
            if (folderMatch == null) {
                Log.d(
                    TAG,
                    "No device recording matched call " +
                        "(audioPermission=${hasAudioPermission()}).",
                )
            }
            result.success(folderMatch)
        } catch (error: RecordingVerificationException) {
            result.error("VERIFICATION_FAILED", error.message, null)
        } catch (error: Exception) {
            Log.w(TAG, "Recording lookup failed: ${error.message}")
            result.success(null)
        }
    }

    /**
     * Prefers the single candidate whose anchor (filename timestamp, or file
     * time when no filename timestamp exists) is closest to this call's
     * interval. That separates consecutive calls to the same number whose
     * recordings can both fall inside the duration tolerance. A tie is
     * ambiguous and is rejected. When no candidate exposes usable time
     * metadata, a single filename/duration match is still accepted; anything
     * else must not be attached.
     */
    private fun <T> chooseUniqueCandidate(
        candidates: List<RecordingCandidate<T>>,
    ): RecordingCandidate<T>? {
        val anchored = candidates.filter {
            it.anchorMs != null && it.anchorDistanceMs != null
        }
        if (anchored.isNotEmpty()) {
            val closest = anchored.minOf { it.anchorDistanceMs!! }
            val nearest = anchored.filter { it.anchorDistanceMs == closest }
            return nearest.singleOrNull()
        }
        val unanchored = candidates.filter { it.anchorMs == null }
        return unanchored.singleOrNull()?.takeIf { it.nameMatches }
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
        // longer. Match the backend's tolerance (max 20 seconds or 30%) once
        // the filename timestamp / file time anchors the recording to the call.
        val toleranceMs = maxOf(20_000L, (callDurationMs * 0.30).toLong())
        val minModifiedSec = (startedAt - RECORDING_ANCHOR_SLACK_MS) / 1000L
        val maxModifiedSec = (callEnd + RECORDING_ANCHOR_SLACK_MS) / 1000L

        // Read-only metadata lookup across every accessible volume. The file
        // itself is opened only after the match is proven unique. Music is not
        // excluded here because some OEMs classify call recordings as music;
        // the anchor/duration matcher below decides. A second lookup by
        // filename date catches rows whose modified time was reset by a copy
        // or media scan while the filename still identifies the call date.
        val rowsByUri = linkedMapOf<String, AudioRow>()
        for (row in queryAudioRows(
            minModifiedSec,
            maxModifiedSec,
            limit = MAX_MEDIASTORE_LISTING_ROWS,
            excludeMusic = false,
        )) {
            rowsByUri[row.uri.toString()] = row
        }
        val datePatterns = filenameDatePatterns(startedAt, callEnd)
        if (datePatterns.isNotEmpty()) {
            for (row in queryAudioRows(
                null,
                null,
                limit = MAX_MEDIASTORE_FILENAME_ROWS,
                excludeMusic = false,
                namePatterns = datePatterns,
            )) {
                rowsByUri.putIfAbsent(row.uri.toString(), row)
            }
        }

        val ordered = rowsByUri.values.mapNotNull { row ->
            if (row.size !in MIN_RECORDING_BYTES..MAX_RECORDING_BYTES) {
                return@mapNotNull null
            }
            val nameMatches = nameContainsPhone(row.name, phoneKey)
            val anchor = resolveRecordingAnchor(
                row.name,
                row.modifiedMs,
                row.filenameTimestampMs,
            )
            val distance = anchor.timeMs?.let {
                anchorDistanceMs(it, startedAt, callEnd)
            }
            when {
                distance != null -> {
                    if (distance > RECORDING_ANCHOR_SLACK_MS) {
                        null
                    } else {
                        RecordingCandidate(row, nameMatches, anchor.timeMs, distance)
                    }
                }
                nameMatches -> RecordingCandidate(row, nameMatches, null, null)
                else -> null
            }
        }.sortedWith(
            compareBy<RecordingCandidate<AudioRow>> {
                it.anchorDistanceMs == null
            }
                .thenBy { it.anchorDistanceMs ?: Long.MAX_VALUE }
                .thenByDescending { it.nameMatches }
                .thenByDescending { it.row.modifiedMs },
        )

        val candidates = mutableListOf<RecordingCandidate<AudioRow>>()
        var durationProbes = 0
        for (entry in ordered) {
            val row = entry.row
            var durationMs = row.durationMs
            if (durationMs <= 0L) {
                // Some OEM recorders leave DURATION empty until (or even after)
                // the media scan. Probe real metadata only within a bounded
                // number of the best anchored candidates.
                if (durationProbes >= MAX_MEDIASTORE_DURATION_PROBES) continue
                durationProbes += 1
                durationMs = (readMetadata(row.uri)["durationMs"] as? Long) ?: 0L
            }
            if (durationMs <= 0L) continue
            val durationDelta = kotlin.math.abs(durationMs - callDurationMs)
            if (durationDelta > toleranceMs) continue
            candidates.add(
                entry.copy(row = row.copy(durationMs = durationMs)),
            )
        }

        val chosen = chooseUniqueCandidate(candidates) ?: return null
        val chosenRow = chosen.row
        if (chosenRow.mimeType.isNotBlank() &&
            !chosenRow.mimeType.startsWith("audio/") &&
            !chosenRow.mimeType.startsWith("video/3gpp")
        ) {
            return null
        }
        val copied = copyRecordingToStorage(chosenRow.uri, "MEDIASTORE_MATCH")
        return copied + mapOf(
            "matchedBy" to if (chosen.nameMatches) {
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
            Log.w(TAG, "Recording verification failed for $uri: ${error.message}")
            throw error
        } catch (error: Exception) {
            target.delete()
            Log.w(
                TAG,
                "Recording copy failed for $uri: ${error.message ?: "unknown error"}",
            )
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
