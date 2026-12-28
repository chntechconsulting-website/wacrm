package com.wacrm.mobile

import android.app.KeyguardManager
import android.content.Context
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import org.json.JSONObject
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Process-level coordinator for remote call requests.
 *
 * Firebase delivery can happen while the Flutter UI is foregrounded, while the
 * app is in the background, or while the screen is locked. Foreground requests
 * are handed to Flutter for automatic dialling after authorization. Background
 * or locked requests fall back to a high-priority Tap-to-Call notification.
 */
object RemoteCallRuntime {
    interface Emitter {
        fun emit(method: String, arguments: Any?)
    }

    private val mainHandler = Handler(Looper.getMainLooper())
    private val worker = Executors.newSingleThreadExecutor()

    @Volatile
    private var appContext: Context? = null

    @Volatile
    private var store: RemoteCallStore? = null

    @Volatile
    private var foreground: Boolean = false

    @Volatile
    private var listenerReady: Boolean = false

    @Volatile
    private var emitter: Emitter? = null

    @Volatile
    private var pollingAuthFailed: Boolean = false

    private val terminalStatuses = setOf(
        "CALL_ENDED",
        "CALL_FAILED",
        "DEVICE_OFFLINE",
        "REQUEST_EXPIRED",
        "CANCELLED",
    )

    fun init(context: Context) {
        val app = context.applicationContext
        appContext = app
        if (store == null) {
            store = RemoteCallStore(app)
        }
        RemoteCallNotifications.ensureChannel(app)
    }

    fun setEmitter(emitter: Emitter?) {
        this.emitter = emitter
    }

    fun setForeground(value: Boolean) {
        foreground = value
    }

    fun setListenerReady(value: Boolean) {
        listenerReady = value
    }

    fun isListenerReady(): Boolean = listenerReady

    fun getStore(context: Context): RemoteCallStore {
        init(context)
        return store ?: RemoteCallStore(context.applicationContext).also { store = it }
    }

    fun saveConfig(context: Context, args: Map<String, Any?>) {
        init(context)
        val sto = getStore(context)
        val officeSimValue = args["officeSim"]
        val officeSimJson = when (officeSimValue) {
            null -> ""
            is String -> officeSimValue
            is Map<*, *> -> try {
                JSONObject(officeSimValue).toString()
            } catch (_: Exception) {
                ""
            }
            is JSONObject -> officeSimValue.toString()
            else -> ""
        }
        sto.saveConfig(
            apiPrefix = args["apiPrefix"]?.toString()?.trim().orEmpty(),
            authToken = args["authToken"]?.toString()?.trim().orEmpty(),
            employeeId = args["employeeId"]?.toString()?.trim().orEmpty(),
            employeeName = args["employeeName"]?.toString()?.trim().orEmpty(),
            consent = args["consent"] == true,
            consentVersion = args["consentVersion"]?.toString()?.trim().orEmpty().ifEmpty { "v1" },
            officeSimJson = officeSimJson,
            deviceId = args["deviceId"]?.toString()?.trim().orEmpty(),
            registered = args["registered"] == true,
            pollingEnabled = args["pollingEnabled"] == true,
        )
        pollingAuthFailed = false
        syncPollingService(context)
        DeviceCallLiveReporter.flushPending(context.applicationContext)
    }

    fun clearConfig(context: Context) {
        init(context)
        val app = context.applicationContext
        pollingAuthFailed = false
        RemoteCallPollingService.stop(app)
        getStore(app).clearAll()
        RemoteCallNotifications.cancelAll(app)
    }

    fun setRegistered(context: Context, registered: Boolean) {
        init(context)
        getStore(context).setRegistered(registered)
        syncPollingService(context)
    }

    fun setPollingEnabled(context: Context, enabled: Boolean) {
        init(context)
        getStore(context).setPollingEnabled(enabled)
        syncPollingService(context)
    }

    /**
     * Starts or stops the tokenless background polling service to match the
     * currently saved native config. Safe to call repeatedly from foreground
     * lifecycle hooks; never starts without explicit consent, registration and
     * polling mode.
     */
    fun syncPollingService(context: Context) {
        init(context)
        val app = context.applicationContext
        val shouldRun = getStore(app).loadConfig().shouldPoll
        if (shouldRun && !pollingAuthFailed) {
            RemoteCallPollingService.start(app)
        } else {
            RemoteCallPollingService.stop(app)
        }
    }

    /**
     * True while Flutter is resumed, its listener is ready, and the device is
     * unlocked/interactive. In that state Flutter handles pending requests on
     * its shorter foreground heartbeat; the native poll loop skips the network
     * call to avoid duplicate heartbeats while still staying warm for pause.
     */
    fun isForegroundForPolling(context: Context): Boolean =
        foreground && listenerReady && isDeviceInteractive(context.applicationContext)

    fun onPollingStopped(context: Context, statusCode: Int) {
        if (statusCode == 401 || statusCode == 403 || statusCode == 404) {
            pollingAuthFailed = true
        }
        emitOnMain(
            "onRemotePollingStopped",
            mapOf("status_code" to statusCode),
        )
    }

    private fun emitOnMain(method: String, arguments: Any?): Boolean {
        if (!listenerReady) return false
        val target = emitter ?: return false
        val action = Runnable {
            try {
                target.emit(method, arguments)
            } catch (_: Throwable) {
                // Flutter engine may be detaching; pending state survives.
            }
        }
        if (Looper.myLooper() == Looper.getMainLooper()) {
            action.run()
        } else {
            mainHandler.post(action)
        }
        return true
    }

    // ------------------------------------------------------------------
    // Firebase entry points (called from RemoteCallFirebaseService)
    // ------------------------------------------------------------------

    fun handleFcmData(context: Context, rawData: Map<String, String>) {
        init(context)
        val app = context.applicationContext
        val sto = getStore(app)
        val data = rawData.toMutableMap()
        val type = data["type"].orEmpty().trim().uppercase()
        val requestId = data["request_id"].orEmpty().trim()
        val sessionId = data["session_id"].orEmpty().trim()
        when (type) {
            "MOBILE_CALL_REQUEST" -> handleIncomingRequest(app, sto, requestId, data)
            "MOBILE_CALL_CANCEL" -> handleCancelHint(app, sto, requestId)
            "MOBILE_CALL_END" -> handleEndRequest(app, requestId)
            "MOBILE_DEVICE_CALL_ANSWER" -> handleDeviceCallAnswer(app, sessionId)
            else -> Unit
        }
    }

    /**
     * Answers a ringing incoming device-originated call when the web requests
     * it through FCM or the polling heartbeat `device_call_actions` list.
     * [DeviceCallLiveReporter] validates the receiver session and telephony
     * state and claims the session only after Telecom accepted the handoff.
     */
    fun handleDeviceCallAnswer(context: Context, sessionId: String) {
        val cleanId = sessionId.trim()
        if (cleanId.isEmpty()) return
        init(context)
        DeviceCallLiveReporter.answerRingingCall(
            context.applicationContext,
            cleanId,
        ) { _ ->
            // The normal phone-state broadcast reports OFFHOOK/IN_CALL.
        }
    }

    fun handlePolledDeviceCallAction(context: Context, action: JSONObject) {
        val type = action.optString("action").trim().uppercase()
        if (type != "ANSWER") return
        val sessionId = action.optString("session_id").trim()
        if (sessionId.isEmpty()) return
        handleDeviceCallAnswer(context, sessionId)
    }

    /**
     * Delivers a pending request returned by an authenticated polling
     * heartbeat. Uses the same foreground auto-dial / background Tap-to-Call
     * routing and dedupe claims as a Firebase data message.
     */
    fun handlePolledRequest(context: Context, request: JSONObject) {
        init(context)
        val app = context.applicationContext
        val sto = getStore(app)
        val requestId = request.optString("request_id").trim()
        if (requestId.isEmpty()) return
        val data = mutableMapOf<String, String>()
        val keys = request.keys()
        while (keys.hasNext()) {
            val key = keys.next()
            val value = request.opt(key)
            if (value == null || value == JSONObject.NULL) continue
            data[key] = value.toString()
        }
        // Polling has no FCM message id; acknowledgement still references the
        // request id. Preserve only pre-dial requests for safety.
        val status = data["status"].orEmpty().trim().uppercase()
        if (status.isNotEmpty() && status !in setOf("SENDING", "REQUEST_RECEIVED")) {
            return
        }
        handleIncomingRequest(app, sto, requestId, data)
    }

    private fun handleIncomingRequest(
        context: Context,
        sto: RemoteCallStore,
        requestId: String,
        data: Map<String, String>,
    ) {
        if (requestId.isEmpty()) return
        if (sto.isCancelled(requestId)) return
        if (isExpired(data)) return
        if (!sto.claimRequest(requestId)) return
        val config = sto.loadConfig()
        if (!config.consent || config.deviceId.isBlank()) {
            // Logged out / consent revoked; never dial a stale request.
            return
        }
        val payload = data.toMap()
        val foregroundAllowed = foreground && listenerReady && isDeviceInteractive(context)
        if (foregroundAllowed) {
            sto.putPendingRequest(requestId, payload)
            val emitted = emitOnMain("onRemoteCallRequest", payload)
            if (emitted) return
            sto.removePendingRequest(requestId)
        }
        worker.execute {
            runBackgroundTapToCall(context, sto, config, requestId, data)
        }
    }

    private fun runBackgroundTapToCall(
        context: Context,
        sto: RemoteCallStore,
        config: RemoteCallStore.Config,
        requestId: String,
        data: Map<String, String>,
    ) {
        if (sto.isCancelled(requestId) || isExpired(data)) return
        val received = RemoteCallApi.postReceived(
            config = config,
            requestId = requestId,
            deliveryId = data["message_id"],
            waitingConfirmation = true,
            fallbackReason = "ANDROID_BACKGROUND_OR_LOCKED",
        )
        if (!received.isSuccessful) return
        val json = received.json ?: return
        if (!json.optBoolean("accepted", false)) return
        val requestStatus = json.optJSONObject("request")
            ?.optString("status")
            ?.trim()
            ?.uppercase()
            .orEmpty()
        if (requestStatus in terminalStatuses) return
        if (sto.isCancelled(requestId) || isExpired(data)) return

        if (!RemoteCallNotifications.hasNotificationPermission(context)) {
            postPreDialFailure(
                config = config,
                requestId = requestId,
                failureCode = "NOTIFICATION_PERMISSION_DENIED",
                failureMessage = (
                    "Notifications are disabled on the phone, so the call request " +
                        "could not be shown. Enable notifications for WACRM and try again."
                    ),
            )
            return
        }
        RemoteCallNotifications.showTapToCall(context, requestId, data)
    }

    private fun handleCancelHint(context: Context, sto: RemoteCallStore, requestId: String) {
        if (requestId.isEmpty()) return
        sto.markCancelled(requestId)
        sto.removePendingRequest(requestId)
        sto.removePendingLaunchId(requestId)
        RemoteCallNotifications.cancel(context, requestId)
        emitOnMain("onRemoteCallCancel", mapOf("request_id" to requestId))
    }

    /**
     * Inspects the active request from an authenticated polling heartbeat.
     * When the web queued an End Call for this polling-only device, the
     * request's `end_requested` flag instructs the phone to invoke
     * TelecomManager exactly once and confirm the real outcome to the server.
     */
    fun handlePolledActiveRequest(context: Context, activeRequest: JSONObject?) {
        if (activeRequest == null) return
        val requestId = activeRequest.optString("request_id").trim()
        if (requestId.isEmpty()) return
        val status = activeRequest.optString("status").trim().uppercase()
        if (status in terminalStatuses) return
        val endRequested =
            activeRequest.optBoolean("end_requested", false) ||
                activeRequest.optBoolean("end_command_dispatched", false)
        if (!endRequested) return
        handleEndRequest(context, requestId)
    }

    /**
     * Ends the tracked remote call once per request id. The persistent claim
     * prevents repeated TelecomManager.endCall() calls from polling ticks or
     * duplicate FCM/foreground end hints. The claim is only persisted after
     * `endActiveCall` actually accepted the end, so a background poll while
     * the UI/manager is detached does not swallow the request; the next
     * heartbeat or foreground poll retries it. Returns true only when the
     * id was handed to Telecom (now or previously).
     */
    fun handleEndRequest(context: Context, requestId: String): Boolean {
        val cleanId = requestId.trim()
        if (cleanId.isEmpty()) return false
        init(context)
        val sto = getStore(context)
        if (sto.isEndRequestClaimed(cleanId)) return true
        if (Looper.myLooper() == Looper.getMainLooper()) {
            return executeEndRequest(sto, cleanId)
        }
        val latch = CountDownLatch(1)
        val accepted = AtomicBoolean(false)
        mainHandler.post {
            try {
                accepted.set(executeEndRequest(sto, cleanId))
            } finally {
                latch.countDown()
            }
        }
        return try {
            latch.await(3, TimeUnit.SECONDS) && accepted.get()
        } catch (_: InterruptedException) {
            Thread.currentThread().interrupt()
            false
        }
    }

    private fun executeEndRequest(sto: RemoteCallStore, requestId: String): Boolean {
        if (sto.isEndRequestClaimed(requestId)) return true
        val manager = MobileSimCallManager.activeInstance
        val accepted = manager != null && manager.endActiveCall(requestId)
        if (!accepted) return false
        sto.claimEndRequest(requestId)
        emitOnMain("onRemoteCallEnd", mapOf("request_id" to requestId))
        return true
    }

    fun handleTokenRefresh(context: Context, token: String) {
        init(context)
        val app = context.applicationContext
        val trimmed = token.trim()
        if (trimmed.isEmpty()) return
        val sto = getStore(app)
        val previous = sto.getCachedFcmToken()
        sto.saveCachedFcmToken(trimmed)
        if (previous != trimmed) {
            emitOnMain("onRemoteTokenRefresh", mapOf("token" to trimmed))
        }
        worker.execute {
            val config = sto.loadConfig()
            if (!config.registered || !config.hasAuthConfig) return@execute
            val response = RemoteCallApi.postDeviceToken(
                config = config,
                fcmToken = trimmed,
                pushEnabled = RemoteCallNotifications.hasNotificationPermission(app),
            )
            if (response.statusCode == 401 || response.statusCode == 403 || response.statusCode == 404) {
                // Token or device is no longer valid; Dart heartbeat / settings
                // will re-register on the next foreground pass.
            }
        }
    }

    fun cacheFcmToken(context: Context, token: String?) {
        init(context)
        getStore(context).saveCachedFcmToken(token)
    }

    // ------------------------------------------------------------------
    // Tap-to-Call notification actions / launch
    // ------------------------------------------------------------------

    fun cancelFromNotification(context: Context, requestId: String) {
        init(context)
        val app = context.applicationContext
        val sto = getStore(app)
        sto.markCancelled(requestId)
        sto.removePendingRequest(requestId)
        sto.removePendingLaunchId(requestId)
        RemoteCallNotifications.cancel(app, requestId)
        emitOnMain("onRemoteCallCancel", mapOf("request_id" to requestId))
        worker.execute {
            val config = sto.loadConfig()
            if (!config.hasAuthConfig) return@execute
            postPreDialFailure(
                config = config,
                requestId = requestId,
                failureCode = "CANCELLED_ON_DEVICE",
                failureMessage = "Call request cancelled on the phone.",
                callStatus = "CANCELLED",
            )
        }
    }

    fun onNotificationLaunch(context: Context, requestId: String) {
        val cleanId = requestId.trim()
        if (cleanId.isEmpty()) return
        init(context)
        val app = context.applicationContext
        val sto = getStore(app)
        if (sto.isCancelled(cleanId)) return
        sto.addPendingLaunchId(cleanId)
        emitOnMain("onRemoteCallLaunch", mapOf("request_id" to cleanId))
    }

    fun consumePendingRequests(context: Context): List<Map<String, Any?>> {
        init(context)
        return getStore(context).listPendingRequests()
    }

    fun acknowledgeRemoteRequest(context: Context, requestId: String) {
        init(context)
        val app = context.applicationContext
        val sto = getStore(app)
        sto.removePendingRequest(requestId)
        sto.removePendingLaunchId(requestId)
        RemoteCallNotifications.cancel(app, requestId)
    }

    fun pendingLaunchRequestIds(context: Context): List<String> {
        init(context)
        return getStore(context).listPendingLaunchIds()
    }

    fun clearPendingLaunchRequest(context: Context, requestId: String) {
        init(context)
        getStore(context).removePendingLaunchId(requestId)
    }

    fun clearNotification(context: Context, requestId: String) {
        RemoteCallNotifications.cancel(context.applicationContext, requestId)
    }

    fun clearAllNotifications(context: Context) {
        RemoteCallNotifications.cancelAll(context.applicationContext)
    }

    // ------------------------------------------------------------------
    // Native result reporting (best-effort; Flutter also posts idempotently)
    // ------------------------------------------------------------------

    fun reportNativeCallResult(
        context: Context,
        requestId: String,
        resultMap: Map<String, Any?>,
    ) {
        init(context)
        val app = context.applicationContext
        val sto = getStore(app)
        worker.execute {
            val config = sto.loadConfig()
            if (!config.hasAuthConfig) return@execute
            val payload = nativeResultPayload(resultMap, config.deviceId)
            RemoteCallApi.postResult(config, requestId, payload)
        }
    }

    fun nativeResultPayload(
        resultMap: Map<String, Any?>,
        deviceId: String,
    ): JSONObject {
        val nativeStatus = resultMap["callStatus"]?.toString()?.trim()?.uppercase().orEmpty()
        val accuracy = resultMap["durationAccuracy"]?.toString()?.trim()?.lowercase().orEmpty()
        val duration = (resultMap["durationSeconds"] as? Number)?.toInt()
            ?: resultMap["durationSeconds"]?.toString()?.toIntOrNull()
            ?: 0
        val exactPositive = accuracy == "exact" && duration > 0 && nativeStatus in setOf(
            "COMPLETED",
            "ANSWERED",
            "CONNECTED",
        )

        val outcome: String
        val payloadDuration: Int
        var failureCode: String? = null
        var failureMessage: String? = null
        if (exactPositive) {
            outcome = "COMPLETED"
            payloadDuration = duration
        } else if (nativeStatus in setOf("COMPLETED", "ANSWERED", "CONNECTED")) {
            // OFFHOOK / estimated duration never proves the customer answered.
            outcome = "FAILED"
            payloadDuration = 0
            failureCode = "CALL_LOG_UNAVAILABLE"
            failureMessage = (
                "Call ended, but Android call-log evidence was unavailable, so the " +
                    "connected state could not be confirmed."
                )
        } else {
            outcome = when (nativeStatus) {
                "MISSED", "REJECTED", "NO_ANSWER", "BUSY", "CANCELLED" -> nativeStatus
                else -> "FAILED"
            }
            payloadDuration = 0
            if (outcome == "FAILED") {
                failureCode = resultMap["failureCode"]?.toString()?.trim()?.takeIf { it.isNotEmpty() }
                    ?: "CALL_FAILED_ON_DEVICE"
                failureMessage = resultMap["failureMessage"]?.toString()?.trim()?.takeIf { it.isNotEmpty() }
                    ?: "The call could not be completed on the device."
            }
        }

        return JSONObject().apply {
            // Required by MobileCallResultRequest; the Dart retry sends the
            // same field, so omitting it here only produced a wasted 422.
            put("device_id", deviceId)
            put("call_status", outcome)
            put("duration_seconds", payloadDuration)
            putStringIfPresent("started_at", resultMap["startedAt"]?.toString())
            putStringIfPresent("answered_at", resultMap["answeredAt"]?.toString())
            putStringIfPresent("ended_at", resultMap["endedAt"]?.toString())
            putStringIfPresent("native_call_reference", resultMap["nativeCallReference"]?.toString())
            putStringIfPresent("sim_account_id", resultMap["simAccountId"]?.toString())
            val simSub = resultMap["simSubscriptionId"]
            if (simSub is Number) {
                put("sim_subscription_id", simSub.toInt())
            } else if (simSub != null) {
                simSub.toString().toIntOrNull()?.let { put("sim_subscription_id", it) }
            }
            putStringIfPresent("sim_label", resultMap["simLabel"]?.toString())
            val simSlot = resultMap["simSlot"]
            if (simSlot is Number) {
                put("sim_slot", simSlot.toInt())
            } else if (simSlot != null) {
                simSlot.toString().toIntOrNull()?.let { put("sim_slot", it) }
            }
            putStringIfPresent("sim_phone_number", resultMap["simPhoneNumber"]?.toString())
            if (!failureCode.isNullOrBlank()) put("failure_code", failureCode.take(60))
            if (!failureMessage.isNullOrBlank()) put("failure_message", failureMessage)
        }
    }

    private fun JSONObject.putStringIfPresent(key: String, value: String?) {
        val text = value?.trim().orEmpty()
        if (text.isNotEmpty()) put(key, text)
    }

    fun postPreDialFailure(
        config: RemoteCallStore.Config,
        requestId: String,
        failureCode: String,
        failureMessage: String,
        callStatus: String = "FAILED",
    ) {
        val payload = JSONObject().apply {
            put("device_id", config.deviceId)
            put("call_status", callStatus)
            put("duration_seconds", 0)
            put("failure_code", failureCode.take(60))
            put("failure_message", failureMessage)
        }
        RemoteCallApi.postResult(config, requestId, payload)
    }

    private fun isExpired(data: Map<String, String>): Boolean {
        val now = System.currentTimeMillis()
        val expiresAtMs = data["expires_at_ms"]?.trim()?.toLongOrNull()
        if (expiresAtMs != null) {
            return now >= expiresAtMs
        }
        val expiresInSeconds = data["expires_in_seconds"]?.trim()?.toLongOrNull()
        if (expiresInSeconds != null) {
            return expiresInSeconds <= 0
        }
        return false
    }

    private fun isDeviceInteractive(context: Context): Boolean {
        val power = context.getSystemService(Context.POWER_SERVICE) as? PowerManager
        if (power != null && !power.isInteractive) return false
        val keyguard = context.getSystemService(Context.KEYGUARD_SERVICE) as? KeyguardManager
        if (keyguard != null && keyguard.isKeyguardLocked) return false
        return true
    }
}
