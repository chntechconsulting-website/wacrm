package com.wacrm.mobile

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.telecom.TelecomManager
import android.telephony.TelephonyManager
import io.flutter.plugin.common.BinaryMessenger
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import java.security.MessageDigest
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Flutter bridge for remote (web -> mobile SIM) calling.
 *
 * Keeps the existing `com.wacrm.mobile/sim_call` channel untouched for ordinary
 * mobile calls. This channel exposes device identity/capabilities, notification
 * and end-call permissions, Firebase token management, native pending-request
 * draining, and events forwarded from [RemoteCallRuntime].
 */
class RemoteCallManager(
    private val activity: Activity,
    messenger: BinaryMessenger,
) : MethodChannel.MethodCallHandler, RemoteCallRuntime.Emitter {

    companion object {
        private const val CHANNEL = "com.wacrm.mobile/remote_call"
        private const val PERMISSION_REQUEST_CODE = 4920
    }

    private val channel = MethodChannel(messenger, CHANNEL)
    private val handler = Handler(Looper.getMainLooper())
    private var pendingPermissionResult: MethodChannel.Result? = null

    init {
        channel.setMethodCallHandler(this)
    }

    override fun emit(method: String, arguments: Any?) {
        try {
            channel.invokeMethod(method, arguments)
        } catch (_: Throwable) {
            // Flutter engine may be detaching; native state survives.
        }
    }

    override fun onMethodCall(call: MethodCall, result: MethodChannel.Result) {
        when (call.method) {
            "syncConfig" -> {
                val args = mutableMapOf<String, Any?>()
                (call.arguments as? Map<*, *>)?.forEach { (key, value) ->
                    if (key != null) args[key.toString()] = value
                }
                RemoteCallRuntime.saveConfig(activity, args)
                result.success(true)
            }
            "clearConfig" -> {
                RemoteCallRuntime.clearConfig(activity)
                result.success(true)
            }
            "getDeviceInfo" -> result.success(deviceInfo())
            "getRemotePermissionStatus" -> result.success(permissionMap())
            "requestRemotePermissions" -> requestRemotePermissions(result)
            "fetchFcmToken" -> fetchFcmToken(result)
            "getCachedFcmToken" -> {
                val token = RemoteCallRuntime.getStore(activity)
                    .getCachedFcmToken()
                    .trim()
                    .takeIf { it.isNotEmpty() }
                result.success(token)
            }
            "deleteFcmToken" -> deleteFcmToken(result)
            "setListenerReady" -> {
                val ready = call.argument<Boolean>("ready") == true
                RemoteCallRuntime.setListenerReady(ready)
                result.success(true)
            }
            "getPendingLaunchRequestIds" -> {
                result.success(RemoteCallRuntime.pendingLaunchRequestIds(activity))
            }
            "clearPendingLaunchRequest" -> {
                val requestId = call.argument<String>("requestId")?.trim().orEmpty()
                if (requestId.isNotEmpty()) {
                    RemoteCallRuntime.clearPendingLaunchRequest(activity, requestId)
                }
                result.success(true)
            }
            "consumePendingRequests" -> {
                result.success(RemoteCallRuntime.consumePendingRequests(activity))
            }
            "acknowledgeRemoteRequest" -> {
                val requestId = call.argument<String>("requestId")?.trim().orEmpty()
                if (requestId.isNotEmpty()) {
                    RemoteCallRuntime.acknowledgeRemoteRequest(activity, requestId)
                }
                result.success(true)
            }
            "clearRemoteNotification" -> {
                val requestId = call.argument<String>("requestId")?.trim().orEmpty()
                if (requestId.isNotEmpty()) {
                    RemoteCallRuntime.clearNotification(activity, requestId)
                }
                result.success(true)
            }
            "clearAllRemoteNotifications" -> {
                RemoteCallRuntime.clearAllNotifications(activity)
                result.success(true)
            }
            "endRemoteCall" -> {
                val requestId = call.argument<String>("requestId")?.trim().orEmpty()
                if (requestId.isEmpty()) {
                    result.success(false)
                } else {
                    result.success(RemoteCallRuntime.handleEndRequest(activity, requestId))
                }
            }
            "answerDeviceCall" -> {
                val sessionId = call.argument<String>("sessionId")?.trim().orEmpty()
                if (sessionId.isEmpty()) {
                    result.success(false)
                } else {
                    DeviceCallLiveReporter.answerRingingCall(
                        activity.applicationContext,
                        sessionId,
                    ) { outcome ->
                        result.success(outcome.accepted)
                    }
                }
            }
            "flushPendingDeviceCallEvents" -> {
                DeviceCallLiveReporter.flushPending(activity.applicationContext)
                result.success(true)
            }
            "openNotificationSettings" -> openNotificationSettings(result)
            "isIgnoringBatteryOptimizations" -> result.success(isIgnoringBatteryOptimizations())
            "openBatteryOptimizationSettings" -> openBatteryOptimizationSettings(result)
            else -> result.notImplemented()
        }
    }

    fun onRequestPermissionsResult(
        requestCode: Int,
        @Suppress("UNUSED_PARAMETER") permissions: Array<out String>,
        @Suppress("UNUSED_PARAMETER") grantResults: IntArray,
    ) {
        if (requestCode != PERMISSION_REQUEST_CODE) return
        val pending = pendingPermissionResult ?: return
        pendingPermissionResult = null
        pending.success(permissionMap())
    }

    fun dispose() {
        handler.removeCallbacksAndMessages(null)
        channel.setMethodCallHandler(null)
        pendingPermissionResult = null
    }

    // ------------------------------------------------------------------
    // Device info / capabilities
    // ------------------------------------------------------------------

    private fun deviceInfo(): Map<String, Any?> {
        val manufacturer = Build.MANUFACTURER.orEmpty().trim()
        val model = Build.MODEL.orEmpty().trim()
        val label = listOf(manufacturer, model)
            .filter { it.isNotEmpty() }
            .joinToString(" ")
            .ifBlank { "Android device" }
        val appVersion = try {
            val info = activity.packageManager.getPackageInfo(activity.packageName, 0)
            info.versionName.orEmpty().trim()
        } catch (_: Exception) {
            ""
        }
        val pushPermission = RemoteCallNotifications.hasNotificationPermission(activity)
        val store = RemoteCallRuntime.getStore(activity)
        return mapOf(
            "deviceId" to stableDeviceId(),
            "deviceName" to label,
            "manufacturer" to manufacturer,
            "model" to model,
            "platform" to "android",
            "osVersion" to Build.VERSION.RELEASE.orEmpty(),
            "sdkInt" to Build.VERSION.SDK_INT,
            "appVersion" to appVersion,
            "versionCode" to versionCode(),
            "callState" to telephonyCallState(),
            "callActive" to isDeviceOnCall(),
            "canEndCall" to canEndCall(),
            "canAnswerCall" to canAnswerCall(),
            "fcmAvailable" to RemoteCallFirebaseBridge.isAvailable(),
            "cachedFcmTokenPresent" to store.getCachedFcmToken().isNotBlank(),
            "backgroundPollingAvailable" to true,
            "backgroundPollingActive" to RemoteCallPollingService.isRunning,
            "pollingEnabled" to store.loadConfig().pollingEnabled,
            "pushPermission" to pushPermission,
            "notificationPermission" to pushPermission,
            "batteryOptimizationIgnored" to isIgnoringBatteryOptimizations(),
            "diagnostics" to DeviceCallDiagnostics.summary(activity),
            "permissions" to permissionMap(),
        )
    }

    private fun versionCode(): Long = try {
        val info = activity.packageManager.getPackageInfo(activity.packageName, 0)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            info.longVersionCode
        } else {
            @Suppress("DEPRECATION")
            info.versionCode.toLong()
        }
    } catch (_: Exception) {
        0L
    }

    private fun stableDeviceId(): String {
        val store = RemoteCallRuntime.getStore(activity)
        val existing = store.getFallbackDeviceId().trim()
        if (existing.isNotEmpty()) return existing
        val androidId = try {
            Settings.Secure.getString(
                activity.contentResolver,
                Settings.Secure.ANDROID_ID,
            ).orEmpty()
        } catch (_: Exception) {
            ""
        }
        val seed = "$androidId|${activity.packageName}|${Build.MANUFACTURER}|${Build.MODEL}"
        val value = try {
            val digest = MessageDigest.getInstance("SHA-256").digest(seed.toByteArray())
            "android-" + digest.joinToString("") { "%02x".format(it) }.take(32)
        } catch (_: Exception) {
            "android-" + seed.hashCode().toUInt().toString(16)
        }
        store.saveFallbackDeviceId(value)
        return value
    }

    private fun telephonyCallState(): String {
        if (!hasPermission(Manifest.permission.READ_PHONE_STATE)) return "UNKNOWN"
        return try {
            val telephony = activity.getSystemService(Context.TELEPHONY_SERVICE) as? TelephonyManager
            when (telephony?.callState) {
                TelephonyManager.CALL_STATE_RINGING -> "RINGING"
                TelephonyManager.CALL_STATE_OFFHOOK -> "OFFHOOK"
                TelephonyManager.CALL_STATE_IDLE -> "IDLE"
                else -> "UNKNOWN"
            }
        } catch (_: Exception) {
            "UNKNOWN"
        }
    }

    private fun isDeviceOnCall(): Boolean {
        val state = telephonyCallState()
        if (state == "RINGING" || state == "OFFHOOK") return true
        return try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                val telecom = activity.getSystemService(Context.TELECOM_SERVICE) as? TelecomManager
                telecom?.isInCall == true
            } else {
                false
            }
        } catch (_: Exception) {
            false
        }
    }

    private fun canEndCall(): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.P) return false
        return hasPermission(Manifest.permission.ANSWER_PHONE_CALLS)
    }

    private fun canAnswerCall(): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return false
        return hasPermission(Manifest.permission.ANSWER_PHONE_CALLS) &&
            hasPermission(Manifest.permission.READ_PHONE_STATE)
    }

    // ------------------------------------------------------------------
    // Permissions
    // ------------------------------------------------------------------

    private fun hasPermission(permission: String): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) return true
        return activity.checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED
    }

    private fun remotePermissionList(): List<String> = buildList {
        add(Manifest.permission.CALL_PHONE)
        add(Manifest.permission.READ_PHONE_STATE)
        add(Manifest.permission.READ_CALL_LOG)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            add(Manifest.permission.READ_PHONE_NUMBERS)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            add(Manifest.permission.READ_MEDIA_AUDIO)
            add(Manifest.permission.POST_NOTIFICATIONS)
        } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            add(Manifest.permission.READ_EXTERNAL_STORAGE)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            add(Manifest.permission.ANSWER_PHONE_CALLS)
        }
    }

    private fun hasMediaAudioPermission(): Boolean = when {
        Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU ->
            hasPermission(Manifest.permission.READ_MEDIA_AUDIO)
        Build.VERSION.SDK_INT >= Build.VERSION_CODES.M ->
            hasPermission(Manifest.permission.READ_EXTERNAL_STORAGE)
        else -> true
    }

    private fun permissionMap(): Map<String, Boolean> = mapOf(
        "callPhone" to hasPermission(Manifest.permission.CALL_PHONE),
        "readPhoneState" to hasPermission(Manifest.permission.READ_PHONE_STATE),
        "readCallLog" to hasPermission(Manifest.permission.READ_CALL_LOG),
        "readMediaAudio" to hasMediaAudioPermission(),
        "readPhoneNumbers" to if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            hasPermission(Manifest.permission.READ_PHONE_NUMBERS)
        } else {
            true
        },
        "postNotifications" to RemoteCallNotifications.hasNotificationPermission(activity),
        "answerPhoneCalls" to (
            Build.VERSION.SDK_INT >= Build.VERSION_CODES.O &&
                hasPermission(Manifest.permission.ANSWER_PHONE_CALLS)
            ),
    )

    private fun requestRemotePermissions(result: MethodChannel.Result) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) {
            result.success(permissionMap())
            return
        }
        val missing = remotePermissionList()
            .distinct()
            .filter { !hasPermission(it) }
        if (missing.isEmpty()) {
            result.success(permissionMap())
            return
        }
        if (pendingPermissionResult != null) {
            result.error("REQUEST_IN_PROGRESS", "A permission request is already open.", null)
            return
        }
        pendingPermissionResult = result
        activity.requestPermissions(missing.toTypedArray(), PERMISSION_REQUEST_CODE)
    }

    private fun openNotificationSettings(result: MethodChannel.Result) {
        try {
            val intent = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).apply {
                    putExtra(Settings.EXTRA_APP_PACKAGE, activity.packageName)
                }
            } else {
                Intent(
                    Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                    Uri.fromParts("package", activity.packageName, null),
                )
            }
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            activity.startActivity(intent)
            result.success(true)
        } catch (_: Exception) {
            try {
                val fallback = Intent(
                    Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                    Uri.fromParts("package", activity.packageName, null),
                ).apply { addFlags(Intent.FLAG_ACTIVITY_NEW_TASK) }
                activity.startActivity(fallback)
                result.success(true)
            } catch (_: Exception) {
                result.success(false)
            }
        }
    }

    private fun isIgnoringBatteryOptimizations(): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) return true
        return try {
            val power = activity.getSystemService(Context.POWER_SERVICE) as? android.os.PowerManager
            power?.isIgnoringBatteryOptimizations(activity.packageName) == true
        } catch (_: Exception) {
            true
        }
    }

    private fun openBatteryOptimizationSettings(result: MethodChannel.Result) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M && !isIgnoringBatteryOptimizations()) {
            // Direct system prompt to allow unrestricted background activity
            // instead of only opening the settings list for manual navigation.
            try {
                val request = Intent(
                    Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                    Uri.parse("package:${activity.packageName}"),
                ).apply { addFlags(Intent.FLAG_ACTIVITY_NEW_TASK) }
                activity.startActivity(request)
                result.success(true)
                return
            } catch (_: Exception) {
                // Fall through to the battery optimization list.
            }
        }
        try {
            val intent = Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS).apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            activity.startActivity(intent)
            result.success(true)
            return
        } catch (_: Exception) {
            // Fall through to the app details screen.
        }
        try {
            val fallback = Intent(
                Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                Uri.fromParts("package", activity.packageName, null),
            ).apply { addFlags(Intent.FLAG_ACTIVITY_NEW_TASK) }
            activity.startActivity(fallback)
            result.success(true)
        } catch (_: Exception) {
            result.success(false)
        }
    }

    // ------------------------------------------------------------------
    // Firebase token management
    // ------------------------------------------------------------------

    private fun fetchFcmToken(result: MethodChannel.Result) {
        if (!RemoteCallFirebaseBridge.isAvailable()) {
            result.success(null)
            return
        }
        val replied = AtomicBoolean(false)
        RemoteCallFirebaseBridge.fetchToken(activity, object : RemoteCallFirebaseBridge.TokenCallback {
            override fun onToken(token: String?) {
                if (!replied.compareAndSet(false, true)) return
                handler.post {
                    RemoteCallRuntime.cacheFcmToken(activity, token)
                    result.success(token)
                }
            }
        })
    }

    private fun deleteFcmToken(result: MethodChannel.Result) {
        if (!RemoteCallFirebaseBridge.isAvailable()) {
            RemoteCallRuntime.cacheFcmToken(activity, null)
            result.success(false)
            return
        }
        val replied = AtomicBoolean(false)
        RemoteCallFirebaseBridge.deleteToken(activity, object : RemoteCallFirebaseBridge.DeleteCallback {
            override fun onComplete(success: Boolean) {
                if (!replied.compareAndSet(false, true)) return
                handler.post {
                    if (success) {
                        RemoteCallRuntime.cacheFcmToken(activity, null)
                    }
                    result.success(success)
                }
            }
        })
    }
}
