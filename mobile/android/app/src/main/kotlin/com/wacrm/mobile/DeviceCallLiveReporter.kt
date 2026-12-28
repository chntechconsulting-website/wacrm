package com.wacrm.mobile

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.provider.CallLog
import android.provider.Settings
import android.telecom.TelecomManager
import android.telephony.TelephonyManager
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone
import java.util.UUID
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.locks.ReentrantLock

/**
 * Reports live calls that start directly on the Android phone (incoming calls,
 * native dialer calls and in-app Mobile SIM calls) to the web CRM.
 *
 * It is strictly best-effort and never creates CRM call-log history: the
 * existing Android call-log sync remains responsible for history rows. Events
 * are persisted in a FIFO queue and retried until acknowledged (or rejected
 * with a non-retryable 4xx), and only ever posted when the native
 * consent/auth/registration config is valid.
 *
 * The receiver path works in a background BroadcastReceiver process:
 * - RINGING starts an incoming session (phone from EXTRA_INCOMING_NUMBER when
 *   available) and posts RINGING.
 * - OFFHOOK on an incoming ringing session posts IN_CALL; an OFFHOOK without a
 *   prior RINGING starts an outgoing/native session and posts OFFHOOK (the dial
 *   number is generally only available from CallLog once the call ends).
 * - IDLE waits briefly for Android's CallLog row (up to ~4 attempts / ~800ms
 *   gaps) and posts CALL_ENDED with exact CallLog evidence when available, or a
 *   conservative CALL_FAILED when the call connected but evidence is missing.
 *
 * Confirmed connected state is never invented: COMPLETED is only reported with
 * positive CallLog duration, accuracy "exact" and evidence "ANDROID_CALL_LOG".
 */
object DeviceCallLiveReporter {
    private const val PREFS_NAME = "wacrm_device_call_live"
    private const val KEY_RECEIVER_SESSION = "receiver_session"
    private const val KEY_ANSWER_CLAIMED_SESSION = "answer_claimed_session"

    private const val ORIGIN_DEVICE_INCOMING = "DEVICE_INCOMING"
    private const val ORIGIN_DEVICE_OUTGOING = "DEVICE_OUTGOING"
    private const val ORIGIN_MOBILE_APP = "MOBILE_APP"

    private const val STATUS_RINGING = "RINGING"
    private const val STATUS_DIALLING = "DIALLING"
    private const val STATUS_OFFHOOK = "OFFHOOK"
    private const val STATUS_IN_CALL = "IN_CALL"
    private const val STATUS_CALL_ENDED = "CALL_ENDED"
    private const val STATUS_CALL_FAILED = "CALL_FAILED"

    private const val CALL_LOG_CLOCK_SKEW_MS = 5_000L
    private const val CALL_LOG_MAX_ATTEMPTS = 4
    private const val CALL_LOG_RETRY_DELAY_MS = 800L
    private const val RECEIVER_SESSION_STALE_MS = 4 * 60 * 60 * 1000L
    private const val MANAGED_MARKER_MAX_AGE_MS = 24 * 60 * 60 * 1000L
    private const val RINGING_DUPLICATE_WINDOW_MS = 15_000L

    // The phone-state receiver keeps its goAsync() PendingResult open until the
    // live event has been POSTed (or the bounded attempt gives up). The budget
    // stays comfortably below the ~10s broadcast limit; CallStateReceiver's own
    // safety timeout is 8.5s and its wake lock timeout is 9.5s.
    private const val RECEIVER_FLUSH_CONNECT_TIMEOUT_MS = 3_000
    private const val RECEIVER_FLUSH_READ_TIMEOUT_MS = 3_000
    private const val RECEIVER_FLUSH_BUDGET_MS = 7_500L
    private const val RECEIVER_RETRY_DELAY_MS = 250L
    private const val RECEIVER_MIN_ATTEMPT_MS = 700L
    private const val RECEIVER_MAX_ATTEMPTS_PER_EVENT = 4

    private const val ASYNC_FLUSH_CONNECT_TIMEOUT_MS = 3_500
    private const val ASYNC_FLUSH_READ_TIMEOUT_MS = 5_000

    private val stateWorker: ExecutorService = Executors.newSingleThreadExecutor { runnable ->
        Thread(runnable, "wacrm-device-call-state").apply { isDaemon = true }
    }
    private val receiverFlushWorker: ExecutorService = Executors.newCachedThreadPool { runnable ->
        Thread(runnable, "wacrm-device-call-rx-flush").apply { isDaemon = true }
    }
    private val flushWorker: ExecutorService = Executors.newSingleThreadExecutor { runnable ->
        Thread(runnable, "wacrm-device-call-flush").apply { isDaemon = true }
    }
    private val asyncFlushRunning = AtomicBoolean(false)
    private val asyncFlushPending = AtomicBoolean(false)
    private val flushLock = ReentrantLock()
    private val mainHandler = Handler(Looper.getMainLooper())
    private val answerGuard = Any()
    private val answerInFlightSessions = mutableSetOf<String>()
    private val answerHandledSessions = mutableSetOf<String>()

    data class AnswerOutcome(
        val accepted: Boolean,
        val alreadyHandled: Boolean = false,
        val message: String? = null,
    )

    private data class ReceiverSession(
        val sessionId: String,
        val origin: String,
        val direction: String,
        val phone: String?,
        val contactName: String?,
        val startedAt: Long,
        val ringingAt: Long?,
        val dialingAt: Long?,
        val offhookAt: Long?,
        val answeredAt: Long?,
        val endedAt: Long?,
        val simAccountId: String?,
        val simAccountComponent: String?,
        val simSubscriptionId: Int?,
        val simLabel: String?,
        val simSlot: Int?,
        val simPhoneNumber: String?,
        val nativeCallReference: String?,
        val lastStatus: String?,
        val sawRinging: Boolean,
        val sawOffhook: Boolean,
    ) {
        fun toJson(): JSONObject = JSONObject().apply {
            put("session_id", sessionId)
            put("origin", origin)
            put("direction", direction)
            phone?.let { put("phone", it) }
            contactName?.let { put("contact_name", it) }
            put("started_at", startedAt)
            ringingAt?.let { put("ringing_at", it) }
            dialingAt?.let { put("dialing_at", it) }
            offhookAt?.let { put("offhook_at", it) }
            answeredAt?.let { put("answered_at", it) }
            endedAt?.let { put("ended_at", it) }
            simAccountId?.let { put("sim_account_id", it) }
            simAccountComponent?.let { put("sim_account_component", it) }
            simSubscriptionId?.let { put("sim_subscription_id", it) }
            simLabel?.let { put("sim_label", it) }
            simSlot?.let { put("sim_slot", it) }
            simPhoneNumber?.let { put("sim_phone_number", it) }
            nativeCallReference?.let { put("native_call_reference", it) }
            lastStatus?.let { put("last_status", it) }
            put("saw_ringing", sawRinging)
            put("saw_offhook", sawOffhook)
        }

        companion object {
            fun fromJson(json: JSONObject): ReceiverSession? {
                val sessionId = json.optString("session_id", "").trim()
                val origin = json.optString("origin", "").trim().uppercase()
                val direction = json.optString("direction", "").trim().uppercase()
                val startedAt = json.optLong("started_at", 0L)
                if (sessionId.isEmpty() || origin.isEmpty() || direction.isEmpty() || startedAt <= 0L) {
                    return null
                }
                return ReceiverSession(
                    sessionId = sessionId,
                    origin = origin,
                    direction = direction,
                    phone = optionalString(json, "phone"),
                    contactName = optionalString(json, "contact_name"),
                    startedAt = startedAt,
                    ringingAt = optionalLong(json, "ringing_at"),
                    dialingAt = optionalLong(json, "dialing_at"),
                    offhookAt = optionalLong(json, "offhook_at"),
                    answeredAt = optionalLong(json, "answered_at"),
                    endedAt = optionalLong(json, "ended_at"),
                    simAccountId = optionalString(json, "sim_account_id"),
                    simAccountComponent = optionalString(json, "sim_account_component"),
                    simSubscriptionId = optionalInt(json, "sim_subscription_id"),
                    simLabel = optionalString(json, "sim_label"),
                    simSlot = optionalInt(json, "sim_slot"),
                    simPhoneNumber = optionalString(json, "sim_phone_number"),
                    nativeCallReference = optionalString(json, "native_call_reference"),
                    lastStatus = optionalString(json, "last_status"),
                    sawRinging = json.optBoolean("saw_ringing", false),
                    sawOffhook = json.optBoolean("saw_offhook", false),
                )
            }
        }
    }

    private data class LiveCallLogRow(
        val id: Long,
        val date: Long,
        val duration: Int,
        val type: Int,
        val number: String?,
        val accountId: String?,
        val component: String?,
        val cachedName: String?,
    )

    private data class TerminalJob(
        val session: ReceiverSession,
        val endedAt: Long,
    )

    private class FinishOnce(private val onFinished: () -> Unit) {
        private val done = AtomicBoolean(false)

        fun invoke() {
            if (done.compareAndSet(false, true)) {
                try {
                    onFinished()
                } catch (_: Exception) {
                }
            }
        }
    }

    // ------------------------------------------------------------------
    // BroadcastReceiver entry point
    // ------------------------------------------------------------------

    /**
     * Handles one phone-state broadcast on the reporter worker. The event is
     * persisted first and then flushed with a short bounded HTTP attempt before
     * [onFinished] is invoked, so the receiver's goAsync() PendingResult stays
     * alive while RINGING / IN_CALL / terminal reaches the web. Without this
     * wait the process could be frozen or killed right after the local enqueue,
     * delaying the update until the next broadcast (often the terminal IDLE).
     *
     * Returns false when reporting is disabled or the work could not be
     * scheduled, in which case the caller should finish immediately.
     */
    fun handlePhoneState(
        context: Context,
        state: String,
        incomingNumber: String?,
        onFinished: () -> Unit,
    ): Boolean {
        val app = context.applicationContext
        try {
            val config = RemoteCallRuntime.getStore(app).loadConfig()
            if (!config.canReportDeviceCalls) {
                DeviceCallDiagnostics.record(app, "rx_skip", "$state reporting_disabled")
                return false
            }
        } catch (_: Exception) {
            return false
        }
        val phone = normalizeIncomingNumber(incomingNumber)
        return try {
            stateWorker.execute {
                val finishOnce = FinishOnce(onFinished)
                try {
                    val deadline = SystemClock.elapsedRealtime() + RECEIVER_FLUSH_BUDGET_MS
                    var terminalJob: TerminalJob? = null
                    try {
                        terminalJob = processReceiverState(app, state, phone)
                    } catch (_: Exception) {
                        // A malformed state must never crash the receiver process.
                    }
                    val job = terminalJob
                    try {
                        receiverFlushWorker.execute {
                            try {
                                if (job != null) {
                                    try {
                                        enqueueTerminal(app, job)
                                    } catch (_: Exception) {
                                    }
                                }
                                val drained = flushPendingInternal(
                                    context = app,
                                    trigger = "rx",
                                    connectTimeoutMs = RECEIVER_FLUSH_CONNECT_TIMEOUT_MS,
                                    readTimeoutMs = RECEIVER_FLUSH_READ_TIMEOUT_MS,
                                    deadlineElapsedMs = deadline,
                                    retriesUntilDeadline = true,
                                )
                                if (!drained) scheduleFlush(app)
                            } catch (_: Exception) {
                                try {
                                    scheduleFlush(app)
                                } catch (_: Exception) {
                                }
                            } finally {
                                finishOnce.invoke()
                            }
                        }
                    } catch (_: Exception) {
                        // Could not hand off to the flush worker: persist the
                        // terminal event and make one bounded inline attempt
                        // before releasing the receiver.
                        if (job != null) {
                            try {
                                enqueueTerminal(app, job)
                            } catch (_: Exception) {
                            }
                        }
                        try {
                            val drained = flushPendingInternal(
                                context = app,
                                trigger = "rx",
                                connectTimeoutMs = RECEIVER_FLUSH_CONNECT_TIMEOUT_MS,
                                readTimeoutMs = RECEIVER_FLUSH_READ_TIMEOUT_MS,
                                deadlineElapsedMs = deadline,
                                retriesUntilDeadline = true,
                            )
                            if (!drained) scheduleFlush(app)
                        } catch (_: Exception) {
                            try {
                                scheduleFlush(app)
                            } catch (_: Exception) {
                            }
                        } finally {
                            finishOnce.invoke()
                        }
                    }
                } catch (_: Exception) {
                    finishOnce.invoke()
                }
            }
            true
        } catch (_: Exception) {
            false
        }
    }

    /**
     * Applies the local state transition on [stateWorker] (fast, persisted
     * synchronously) and returns a deferred terminal job for IDLE so CallLog
     * evidence lookup happens on the receiver flush worker instead of blocking
     * the state worker (which would delay a back-to-back RINGING).
     */
    private fun processReceiverState(
        app: Context,
        state: String,
        phone: String?,
    ): TerminalJob? {
        val store = RemoteCallRuntime.getStore(app)
        val config = store.loadConfig()
        val prefs = app.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        if (!config.canReportDeviceCalls) {
            // Logged out / consent revoked / not registered: never report.
            clearReceiverSession(prefs)
            return null
        }
        val now = System.currentTimeMillis()
        return when (state) {
            TelephonyManager.EXTRA_STATE_RINGING -> {
                handleRinging(app, store, prefs, phone, now)
                null
            }
            TelephonyManager.EXTRA_STATE_OFFHOOK -> {
                handleOffhook(app, store, prefs, phone, now)
                null
            }
            TelephonyManager.EXTRA_STATE_IDLE -> handleIdle(app, store, prefs, now)
            else -> null
        }
    }

    private fun handleRinging(
        app: Context,
        store: RemoteCallStore,
        prefs: SharedPreferences,
        phone: String?,
        now: Long,
    ) {
        val managed = loadValidManagedMarker(store, now)
        // Only an actually tracked in-app call owns the live session. A marker
        // left behind while MainActivity is still alive (without a tracked
        // call) must not suppress a genuine incoming call.
        if (managed != null && isManagedSessionTracked(managed)) return

        val existing = loadReceiverSession(prefs)?.takeUnless { isStaleSession(it, now) }
        if (existing != null) {
            if (isCallActive(existing)) {
                // Call waiting / duplicate RINGING during an active call must
                // not supersede the live session.
                return
            }
            if (
                existing.origin == ORIGIN_DEVICE_INCOMING &&
                existing.lastStatus == STATUS_RINGING &&
                now - existing.startedAt <= RINGING_DUPLICATE_WINDOW_MS
            ) {
                // Duplicate RINGING for the same ringing call (e.g. SIM slot
                // updates): enrich the phone only, never open a second session.
                if (!phone.isNullOrBlank() && existing.phone.isNullOrBlank()) {
                    val updated = existing.copy(phone = phone)
                    saveReceiverSession(prefs, updated)
                    enqueuePayload(
                        app,
                        store,
                        updated.sessionId,
                        buildLivePayload(updated, STATUS_RINGING),
                        scheduleAsyncFlush = false,
                    )
                }
                return
            }
            // A stale non-active receiver session (for example an earlier call
            // whose IDLE broadcast was missed) must not swallow this new call.
        }

        // Any leftover managed marker that is not actively tracked is stale
        // when a new incoming call starts ringing.
        if (managed != null) {
            store.clearManagedDeviceCall(managed.sessionId)
        }

        val session = ReceiverSession(
            sessionId = newDeviceSessionId(),
            origin = ORIGIN_DEVICE_INCOMING,
            direction = "INCOMING",
            phone = phone,
            contactName = null,
            startedAt = now,
            ringingAt = now,
            dialingAt = null,
            offhookAt = null,
            answeredAt = null,
            endedAt = null,
            simAccountId = null,
            simAccountComponent = null,
            simSubscriptionId = null,
            simLabel = null,
            simSlot = null,
            simPhoneNumber = null,
            nativeCallReference = null,
            lastStatus = STATUS_RINGING,
            sawRinging = true,
            sawOffhook = false,
        )
        saveReceiverSession(prefs, session)
        enqueuePayload(
            app,
            store,
            session.sessionId,
            buildLivePayload(session, STATUS_RINGING),
            scheduleAsyncFlush = false,
        )
    }

    private fun handleOffhook(
        app: Context,
        store: RemoteCallStore,
        prefs: SharedPreferences,
        phone: String?,
        now: Long,
    ) {
        val managed = loadValidManagedMarker(store, now)
        if (managed != null && isManagedSessionTracked(managed)) return
        var effectiveManaged: RemoteCallStore.ManagedDeviceCall? = managed
        if (managed != null && MobileSimCallManager.activeInstance != null) {
            // The manager process is alive but no longer tracks this marker:
            // clear the stale marker so it cannot hijack a real call.
            store.clearManagedDeviceCall(managed.sessionId)
            effectiveManaged = null
        }

        var session = loadReceiverSession(prefs)?.takeUnless { isStaleSession(it, now) }
        if (session == null && effectiveManaged != null) {
            // Process restarted/detached while an app-managed call was active:
            // continue its session id from CallLog evidence on IDLE.
            session = receiverSessionFromManaged(effectiveManaged, now)
        } else if (
            session != null &&
            effectiveManaged != null &&
            session.sessionId != effectiveManaged.sessionId &&
            session.origin != ORIGIN_MOBILE_APP
        ) {
            // A leftover managed marker must not hijack an independent call.
            store.clearManagedDeviceCall(effectiveManaged.sessionId)
        }
        if (session == null) {
            // Native dialer / outgoing call. The number is usually only
            // available from Android's CallLog once the call ends.
            session = ReceiverSession(
                sessionId = newDeviceSessionId(),
                origin = ORIGIN_DEVICE_OUTGOING,
                direction = "OUTGOING",
                phone = phone,
                contactName = null,
                startedAt = now,
                ringingAt = null,
                dialingAt = now,
                offhookAt = null,
                answeredAt = null,
                endedAt = null,
                simAccountId = null,
                simAccountComponent = null,
                simSubscriptionId = null,
                simLabel = null,
                simSlot = null,
                simPhoneNumber = null,
                nativeCallReference = null,
                lastStatus = STATUS_DIALLING,
                sawRinging = false,
                sawOffhook = false,
            )
        }
        if (session.sawOffhook || isCallActive(session)) return

        val isIncoming = session.direction == "INCOMING"
        val liveStatus = if (isIncoming) STATUS_IN_CALL else STATUS_OFFHOOK
        val offhookAt = session.offhookAt ?: now
        val updated = session.copy(
            phone = session.phone?.takeIf { it.isNotBlank() } ?: phone,
            dialingAt = session.dialingAt
                ?: if (session.direction == "OUTGOING") session.startedAt else null,
            offhookAt = offhookAt,
            answeredAt = if (isIncoming) (session.answeredAt ?: offhookAt) else session.answeredAt,
            sawOffhook = true,
            lastStatus = liveStatus,
        )
        saveReceiverSession(prefs, updated)
        enqueuePayload(
            app,
            store,
            updated.sessionId,
            buildLivePayload(updated, liveStatus),
            scheduleAsyncFlush = false,
        )
    }

    private fun handleIdle(
        app: Context,
        store: RemoteCallStore,
        prefs: SharedPreferences,
        now: Long,
    ): TerminalJob? {
        val managed = loadValidManagedMarker(store, now)
        val managedTracked = managed != null && isManagedSessionTracked(managed)
        var effectiveManaged: RemoteCallStore.ManagedDeviceCall? = managed
        if (managed != null && MobileSimCallManager.activeInstance != null && !managedTracked) {
            // Manager is alive but not tracking this marker: it is stale and
            // must not block finalizing or clearing the receiver session.
            store.clearManagedDeviceCall(managed.sessionId)
            effectiveManaged = null
        }
        var session = loadReceiverSession(prefs)?.takeUnless { isStaleSession(it, now) }

        if (effectiveManaged != null && managedTracked) {
            // The in-app manager finalizes its own session. Drop only a stray
            // receiver-side copy if one was created while the manager was
            // detached earlier in the same process.
            if (
                session != null &&
                (session.origin == ORIGIN_MOBILE_APP ||
                    session.sessionId == effectiveManaged.sessionId)
            ) {
                clearReceiverSession(prefs)
            }
            return null
        }

        if (session == null && effectiveManaged != null) {
            // Detached managed call that ended before/without an OFFHOOK we saw.
            session = receiverSessionFromManaged(effectiveManaged, now)
        }
        if (session == null) return null

        val matchesManaged =
            effectiveManaged != null && effectiveManaged.sessionId == session.sessionId
        val endedSession = session.copy(endedAt = now)
        clearReceiverSession(prefs)
        if (matchesManaged || endedSession.origin == ORIGIN_MOBILE_APP) {
            store.clearManagedDeviceCall(endedSession.sessionId)
        } else if (effectiveManaged != null) {
            // Stale marker from an older managed call; never leave it behind.
            store.clearManagedDeviceCall(effectiveManaged.sessionId)
        }
        return TerminalJob(endedSession, now)
    }

    private fun enqueueTerminal(app: Context, job: TerminalJob) {
        val store = RemoteCallRuntime.getStore(app)
        val config = store.loadConfig()
        if (!config.canReportDeviceCalls) return
        val row = queryCallLogWithRetry(app, job.session, job.endedAt)
        val payload = buildTerminalPayload(app, job.session, row, job.endedAt)
        enqueuePayload(
            app,
            store,
            job.session.sessionId,
            payload,
            scheduleAsyncFlush = false,
        )
    }

    private fun receiverSessionFromManaged(
        managed: RemoteCallStore.ManagedDeviceCall,
        now: Long,
    ): ReceiverSession {
        val startedAt = managed.startedAt.takeIf { it > 0L } ?: now
        return ReceiverSession(
            sessionId = managed.sessionId,
            origin = ORIGIN_MOBILE_APP,
            direction = "OUTGOING",
            phone = managed.phone.takeIf { it.isNotBlank() },
            contactName = managed.contactName,
            startedAt = startedAt,
            ringingAt = null,
            dialingAt = startedAt,
            offhookAt = null,
            answeredAt = null,
            endedAt = null,
            simAccountId = managed.simAccountId,
            simAccountComponent = managed.simAccountComponent,
            simSubscriptionId = managed.subscriptionId,
            simLabel = managed.simLabel,
            simSlot = managed.slotIndex,
            simPhoneNumber = managed.simPhoneNumber,
            nativeCallReference = null,
            lastStatus = STATUS_DIALLING,
            sawRinging = false,
            sawOffhook = false,
        )
    }

    // ------------------------------------------------------------------
    // In-app manager hooks (non-remote calls only)
    // ------------------------------------------------------------------

    /**
     * Marks a managed outgoing call synchronously (must happen before
     * ACTION_CALL is started) and queues its initial DIALLING event.
     */
    fun onManagedCallStarted(context: Context, call: RemoteCallStore.ManagedDeviceCall) {
        val app = context.applicationContext
        if (call.sessionId.isBlank()) return
        val store = RemoteCallRuntime.getStore(app)
        try {
            store.markManagedDeviceCall(call)
        } catch (_: Exception) {
            return
        }
        try {
            stateWorker.execute {
                try {
                    val config = store.loadConfig()
                    if (!config.canReportDeviceCalls) return@execute
                    val payload = buildManagedLivePayload(call, STATUS_DIALLING, null)
                    enqueuePayload(app, store, call.sessionId, payload)
                } catch (_: Exception) {
                }
            }
        } catch (_: Exception) {
        }
    }

    /** Queues the first OFFHOOK event for an in-app managed call. */
    fun onManagedCallOffhook(context: Context, sessionId: String, offhookAt: Long) {
        val app = context.applicationContext
        if (sessionId.isBlank()) return
        val store = RemoteCallRuntime.getStore(app)
        try {
            stateWorker.execute {
                try {
                    val config = store.loadConfig()
                    if (!config.canReportDeviceCalls) return@execute
                    val marker = loadValidManagedMarker(store, System.currentTimeMillis())
                        ?: return@execute
                    if (marker.sessionId != sessionId) return@execute
                    val payload = buildManagedLivePayload(marker, STATUS_OFFHOOK, offhookAt)
                    enqueuePayload(app, store, sessionId, payload)
                } catch (_: Exception) {
                }
            }
        } catch (_: Exception) {
        }
    }

    /**
     * Clears the managed marker and queues the terminal event derived from the
     * same result map/policy used for remote call results (exact-positive
     * CallLog evidence is required before reporting COMPLETED).
     */
    fun onManagedCallFinished(
        context: Context,
        sessionId: String,
        resultMap: Map<String, Any?>,
    ) {
        val app = context.applicationContext
        if (sessionId.isBlank()) return
        val store = RemoteCallRuntime.getStore(app)
        try {
            store.clearManagedDeviceCall(sessionId)
        } catch (_: Exception) {
        }
        try {
            stateWorker.execute {
                try {
                    val config = store.loadConfig()
                    if (!config.canReportDeviceCalls) return@execute
                    val payload = buildManagedTerminalPayload(sessionId, resultMap)
                    enqueuePayload(app, store, sessionId, payload)
                } catch (_: Exception) {
                }
            }
        } catch (_: Exception) {
        }
    }

    /** Reports that the dialer failed to start ACTION_CALL (non-remote). */
    fun onManagedCallStartFailed(
        context: Context,
        call: RemoteCallStore.ManagedDeviceCall,
        errorMessage: String?,
    ) {
        val app = context.applicationContext
        if (call.sessionId.isBlank()) return
        val store = RemoteCallRuntime.getStore(app)
        try {
            store.clearManagedDeviceCall(call.sessionId)
        } catch (_: Exception) {
        }
        try {
            stateWorker.execute {
                try {
                    val config = store.loadConfig()
                    if (!config.canReportDeviceCalls) return@execute
                    val payload = buildManagedFailurePayload(
                        call,
                        failureCode = "DIAL_START_FAILED",
                        failureMessage = errorMessage?.trim()?.takeIf { it.isNotEmpty() }
                            ?: "The call could not be started on the device.",
                    )
                    enqueuePayload(app, store, call.sessionId, payload)
                } catch (_: Exception) {
                }
            }
        } catch (_: Exception) {
        }
    }

    /** Clears a stale managed marker (e.g. recovery found no active call). */
    fun clearManagedMarker(context: Context) {
        try {
            RemoteCallRuntime.getStore(context.applicationContext).clearManagedDeviceCall()
        } catch (_: Exception) {
        }
    }

    // ------------------------------------------------------------------
    // Web-requested incoming call answer (Android Telecom)
    // ------------------------------------------------------------------

    /**
     * Answers a currently ringing incoming call once per session after the web
     * requests it. The receiver session, native config and telephony state are
     * validated before invoking TelecomManager.acceptRingingCall() on the main
     * thread. A successful handoff is claimed persistently; local call state is
     * never invented here — the normal phone-state broadcast reports OFFHOOK /
     * IN_CALL back to the server.
     */
    fun answerRingingCall(
        context: Context,
        sessionId: String,
        onResult: (AnswerOutcome) -> Unit,
    ) {
        val app = context.applicationContext
        val cleanId = sessionId.trim()
        if (cleanId.isEmpty()) {
            deliverAnswer(
                onResult,
                AnswerOutcome(false, message = "A call session id is required."),
            )
            return
        }
        try {
            stateWorker.execute {
                try {
                    val invalid = validateAnswerableSession(app, cleanId)
                    if (invalid != null) {
                        deliverAnswer(onResult, invalid)
                        return@execute
                    }
                    val prefs = app.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                    val alreadyClaimed = synchronized(answerGuard) {
                        if (
                            cleanId in answerHandledSessions ||
                            cleanId in answerInFlightSessions ||
                            prefs.getString(KEY_ANSWER_CLAIMED_SESSION, "") == cleanId
                        ) {
                            true
                        } else {
                            answerInFlightSessions.add(cleanId)
                            false
                        }
                    }
                    if (alreadyClaimed) {
                        deliverAnswer(
                            onResult,
                            AnswerOutcome(
                                accepted = true,
                                alreadyHandled = true,
                                message = "Answer was already requested for this call.",
                            ),
                        )
                        return@execute
                    }
                    val posted = mainHandler.post {
                        performTelecomAnswer(app, prefs, cleanId, onResult)
                    }
                    if (!posted) {
                        releaseAnswerAttempt(cleanId)
                        deliverAnswer(
                            onResult,
                            AnswerOutcome(
                                false,
                                message = "The answer request could not be handled.",
                            ),
                        )
                    }
                } catch (_: Exception) {
                    releaseAnswerAttempt(cleanId)
                    deliverAnswer(
                        onResult,
                        AnswerOutcome(
                            false,
                            message = "The answer request could not be handled.",
                        ),
                    )
                }
            }
        } catch (_: Exception) {
            releaseAnswerAttempt(cleanId)
            deliverAnswer(
                onResult,
                AnswerOutcome(false, message = "The answer request could not be handled."),
            )
        }
    }

    private fun validateAnswerableSession(app: Context, sessionId: String): AnswerOutcome? {
        val config = RemoteCallRuntime.getStore(app).loadConfig()
        if (!config.canReportDeviceCalls) {
            return AnswerOutcome(
                false,
                message = "Remote calling is not enabled on this device.",
            )
        }
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) {
            return AnswerOutcome(
                false,
                message = "Answering calls from the web requires Android 8.0 or newer.",
            )
        }
        if (!hasAnswerPermission(app)) {
            return AnswerOutcome(
                false,
                message = "Phone call answering permission is not granted on this device.",
            )
        }
        if (!hasReadPhoneStatePermission(app)) {
            return AnswerOutcome(
                false,
                message = "Phone state permission is required to answer calls from the web.",
            )
        }
        val prefs = app.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val now = System.currentTimeMillis()
        val session = loadReceiverSession(prefs)?.takeUnless { isStaleSession(it, now) }
            ?: return AnswerOutcome(
                false,
                message = "There is no active incoming call on this device.",
            )
        if (session.sessionId != sessionId) {
            return AnswerOutcome(
                false,
                message = "This call session is no longer active on the device.",
            )
        }
        if (
            session.origin != ORIGIN_DEVICE_INCOMING ||
            session.direction != "INCOMING" ||
            !session.sawRinging ||
            session.sawOffhook ||
            session.lastStatus != STATUS_RINGING
        ) {
            return AnswerOutcome(
                false,
                message = "Only a ringing incoming call can be answered from the web.",
            )
        }
        return null
    }

    private fun performTelecomAnswer(
        app: Context,
        prefs: SharedPreferences,
        sessionId: String,
        onResult: (AnswerOutcome) -> Unit,
    ) {
        try {
            // Re-validate on the main thread so a call that ended or moved
            // OFFHOOK between scheduling and invocation is never touched.
            val invalid = validateAnswerableSession(app, sessionId)
            if (invalid != null) {
                releaseAnswerAttempt(sessionId)
                deliverAnswer(onResult, invalid)
                return
            }
            val persistedClaim =
                prefs.getString(KEY_ANSWER_CLAIMED_SESSION, "") == sessionId
            val inMemoryClaim = synchronized(answerGuard) {
                sessionId in answerHandledSessions
            }
            if (persistedClaim || inMemoryClaim) {
                finishAnswerAttempt(sessionId, accepted = true)
                deliverAnswer(
                    onResult,
                    AnswerOutcome(
                        accepted = true,
                        alreadyHandled = true,
                        message = "Answer was already requested for this call.",
                    ),
                )
                return
            }
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) {
                releaseAnswerAttempt(sessionId)
                deliverAnswer(
                    onResult,
                    AnswerOutcome(
                        false,
                        message = "Answering calls from the web requires Android 8.0 or newer.",
                    ),
                )
                return
            }
            val telephony =
                app.getSystemService(Context.TELEPHONY_SERVICE) as? TelephonyManager
            @Suppress("DEPRECATION")
            val callState = try {
                telephony?.callState
            } catch (_: Exception) {
                null
            }
            if (callState != TelephonyManager.CALL_STATE_RINGING) {
                releaseAnswerAttempt(sessionId)
                deliverAnswer(
                    onResult,
                    AnswerOutcome(
                        false,
                        message = "The phone is not currently ringing. Answer on the phone instead.",
                    ),
                )
                return
            }
            val telecom = app.getSystemService(Context.TELECOM_SERVICE) as? TelecomManager
            if (telecom == null) {
                releaseAnswerAttempt(sessionId)
                deliverAnswer(
                    onResult,
                    AnswerOutcome(
                        false,
                        message = "Android Telecom is unavailable on this device. Answer on the phone.",
                    ),
                )
                return
            }
            telecom.acceptRingingCall()
            // Persist the per-session claim only after Telecom accepted the
            // handoff. No local OFFHOOK/IN_CALL state is fabricated.
            try {
                prefs.edit().putString(KEY_ANSWER_CLAIMED_SESSION, sessionId).commit()
            } catch (_: Exception) {
            }
            finishAnswerAttempt(sessionId, accepted = true)
            deliverAnswer(
                onResult,
                AnswerOutcome(
                    accepted = true,
                    message = "Answer handed to Android Telecom.",
                ),
            )
        } catch (_: SecurityException) {
            releaseAnswerAttempt(sessionId)
            deliverAnswer(
                onResult,
                AnswerOutcome(
                    false,
                    message = "Android blocked answering this call. Answer on the phone.",
                ),
            )
        } catch (_: Exception) {
            releaseAnswerAttempt(sessionId)
            deliverAnswer(
                onResult,
                AnswerOutcome(
                    false,
                    message = "The call could not be answered from the web. Answer on the phone.",
                ),
            )
        }
    }

    private fun finishAnswerAttempt(sessionId: String, accepted: Boolean) {
        synchronized(answerGuard) {
            answerInFlightSessions.remove(sessionId)
            if (accepted) answerHandledSessions.add(sessionId)
        }
    }

    private fun releaseAnswerAttempt(sessionId: String) {
        synchronized(answerGuard) {
            answerInFlightSessions.remove(sessionId)
        }
    }

    private fun deliverAnswer(
        onResult: (AnswerOutcome) -> Unit,
        outcome: AnswerOutcome,
    ) {
        val action = Runnable {
            try {
                onResult(outcome)
            } catch (_: Exception) {
            }
        }
        if (Looper.myLooper() == Looper.getMainLooper()) {
            action.run()
        } else {
            mainHandler.post(action)
        }
    }

    private fun hasAnswerPermission(context: Context): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return false
        return try {
            context.checkSelfPermission(Manifest.permission.ANSWER_PHONE_CALLS) ==
                PackageManager.PERMISSION_GRANTED
        } catch (_: Exception) {
            false
        }
    }

    private fun hasReadPhoneStatePermission(context: Context): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) return true
        return try {
            context.checkSelfPermission(Manifest.permission.READ_PHONE_STATE) ==
                PackageManager.PERMISSION_GRANTED
        } catch (_: Exception) {
            false
        }
    }

    // ------------------------------------------------------------------
    // Queue flushing
    // ------------------------------------------------------------------

    /**
     * Schedules a best-effort flush of pending device-call events. Safe to call
     * from any thread (Flutter channel, polling service, receiver).
     */
    fun flushPending(context: Context) {
        try {
            scheduleFlush(context.applicationContext)
        } catch (_: Exception) {
        }
    }

    /**
     * Coalesced async flush scheduler. At most one async drain runs at a time;
     * calls while it is running collapse into at most one follow-up pass
     * instead of piling up executor tasks (which previously let stale flushes
     * run long after the broadcast was over).
     */
    private fun scheduleFlush(app: Context) {
        try {
            if (asyncFlushRunning.compareAndSet(false, true)) {
                startAsyncFlushLoop(app)
            } else {
                asyncFlushPending.set(true)
            }
        } catch (_: Exception) {
            asyncFlushRunning.set(false)
        }
    }

    private fun startAsyncFlushLoop(app: Context) {
        try {
            flushWorker.execute {
                var lastDrained = false
                try {
                    while (true) {
                        asyncFlushPending.set(false)
                        lastDrained = try {
                            flushPendingInternal(
                                context = app,
                                trigger = "async",
                                connectTimeoutMs = ASYNC_FLUSH_CONNECT_TIMEOUT_MS,
                                readTimeoutMs = ASYNC_FLUSH_READ_TIMEOUT_MS,
                            )
                        } catch (_: Exception) {
                            false
                        }
                        // Only loop while the previous pass succeeded and
                        // another trigger arrived mid-flight. When offline the
                        // queue stays persisted and the next trigger retries.
                        if (!lastDrained || !asyncFlushPending.get()) break
                    }
                } finally {
                    asyncFlushRunning.set(false)
                    // Lost-wakeup guard: a trigger that arrived between the
                    // loop observing "no pending work" and clearing the running
                    // flag must not be dropped.
                    if (asyncFlushPending.get() && lastDrained) {
                        scheduleFlush(app)
                    }
                }
            }
        } catch (_: Exception) {
            asyncFlushRunning.set(false)
            asyncFlushPending.set(false)
        }
    }

    /**
     * Drains the persistent FIFO event queue oldest-first in a single locked
     * pass, looping until no queued events remain so events appended while an
     * HTTP attempt was in flight are also delivered.
     *
     * The receiver path sets [deadlineElapsedMs] and
     * [retriesUntilDeadline] = true: it waits for a concurrent flush up to the
     * same deadline, retries transient failures with per-attempt timeouts
     * capped to the remaining budget, and gives up without dropping the queue
     * when the broadcast deadline is reached. The async path performs one pass
     * with short timeouts and leaves anything pending for the next trigger.
     *
     * Returns true when the queue was drained (or reporting is disabled),
     * false when events remain pending (network error, deadline, lock busy).
     */
    private fun flushPendingInternal(
        context: Context,
        trigger: String,
        connectTimeoutMs: Int = ASYNC_FLUSH_CONNECT_TIMEOUT_MS,
        readTimeoutMs: Int = ASYNC_FLUSH_READ_TIMEOUT_MS,
        deadlineElapsedMs: Long = Long.MAX_VALUE,
        retriesUntilDeadline: Boolean = false,
    ): Boolean {
        val hasDeadline = deadlineElapsedMs != Long.MAX_VALUE
        var locked = false
        try {
            locked = if (hasDeadline) {
                val remaining = deadlineElapsedMs - SystemClock.elapsedRealtime()
                if (remaining <= 0L) return false
                // Another receiver/async flush may be mid-POST; wait for it up
                // to the same receiver deadline instead of bailing out early.
                flushLock.tryLock(remaining, TimeUnit.MILLISECONDS)
            } else {
                // Never block the single async worker indefinitely behind a
                // receiver broadcast; that flush drains the shared queue itself.
                flushLock.tryLock(2_000L, TimeUnit.MILLISECONDS)
            }
            if (!locked) return false
            val store = RemoteCallRuntime.getStore(context)
            val attemptsPerEvent = mutableMapOf<String, Int>()
            while (true) {
                var config = store.loadConfig()
                if (!config.canReportDeviceCalls) return true
                val events = store.listPendingDeviceCallEvents()
                if (events.isEmpty()) return true
                for (event in events) {
                    if (
                        hasDeadline &&
                        deadlineElapsedMs - SystemClock.elapsedRealtime() <= 0L
                    ) {
                        DeviceCallDiagnostics.record(
                            context,
                            "flush_deadline",
                            "$trigger pending=${store.listPendingDeviceCallEvents().size}",
                        )
                        return false
                    }
                    config = store.loadConfig()
                    if (!config.canReportDeviceCalls) return true
                    val payload = try {
                        JSONObject(event.payload.toString())
                    } catch (_: Exception) {
                        store.removePendingDeviceCallEvent(event.sessionId, event.eventId)
                        continue
                    }
                    if (payload.optString("event_id", "").isBlank()) {
                        payload.put("event_id", event.eventId)
                    }
                    val status = payload.optString("status", "?").ifBlank { "?" }
                    val eventKey = "${event.sessionId}|${event.eventId}"
                    var eventDone = false
                    var lastCode = 0
                    var lastError: String? = null
                    var attempts = 0
                    while (true) {
                        val attempt = (attemptsPerEvent[eventKey] ?: 0) + 1
                        attemptsPerEvent[eventKey] = attempt
                        attempts = attempt
                        var attemptConnect = connectTimeoutMs
                        var attemptRead = readTimeoutMs
                        if (hasDeadline) {
                            val remaining =
                                deadlineElapsedMs - SystemClock.elapsedRealtime()
                            if (remaining < RECEIVER_MIN_ATTEMPT_MS) {
                                lastError = lastError ?: "deadline"
                                break
                            }
                            attemptConnect =
                                minOf(connectTimeoutMs.toLong(), remaining)
                                    .toInt()
                                    .coerceAtLeast(1)
                            attemptRead =
                                minOf(readTimeoutMs.toLong(), remaining)
                                    .toInt()
                                    .coerceAtLeast(1)
                        }
                        val response = RemoteCallApi.postDeviceCallEvent(
                            config = config,
                            payload = payload,
                            connectTimeoutMs = attemptConnect,
                            readTimeoutMs = attemptRead,
                        )
                        val code = response.statusCode
                        lastCode = code
                        lastError = response.error
                        when {
                            code in 200..299 -> {
                                // Accepted, stale or already terminal: the
                                // server processed this exact event id.
                                store.removePendingDeviceCallEvent(
                                    event.sessionId,
                                    event.eventId,
                                )
                                DeviceCallDiagnostics.record(
                                    context,
                                    "post_ok",
                                    "$status $code try=$attempt $trigger",
                                )
                                eventDone = true
                            }
                            code in 400..499 &&
                                code != 401 && code != 408 && code != 429 -> {
                                // Non-retryable rejection (revoked device,
                                // validation): drop only this exact event.
                                store.removePendingDeviceCallEvent(
                                    event.sessionId,
                                    event.eventId,
                                )
                                DeviceCallDiagnostics.record(
                                    context,
                                    "post_drop",
                                    "$status $code try=$attempt $trigger",
                                )
                                eventDone = true
                            }
                            else -> {
                                val retry = retriesUntilDeadline &&
                                    attempt < RECEIVER_MAX_ATTEMPTS_PER_EVENT &&
                                    (
                                        deadlineElapsedMs - SystemClock.elapsedRealtime()
                                        ) > RECEIVER_MIN_ATTEMPT_MS
                                if (retry) {
                                    try {
                                        Thread.sleep(RECEIVER_RETRY_DELAY_MS)
                                    } catch (_: InterruptedException) {
                                        Thread.currentThread().interrupt()
                                        break
                                    }
                                    // Refresh config (token/registration can
                                    // change between attempts).
                                    config = store.loadConfig()
                                    if (!config.canReportDeviceCalls) return true
                                    continue
                                }
                            }
                        }
                        break
                    }
                    if (!eventDone) {
                        val codeText = if (lastCode > 0) {
                            lastCode.toString()
                        } else {
                            lastError ?: "error"
                        }
                        DeviceCallDiagnostics.record(
                            context,
                            "post_err",
                            "$status $codeText try=$attempts $trigger " +
                                "net=${DeviceCallDiagnostics.networkDetailShort(context)}",
                        )
                        // Preserve FIFO order: never skip a failed event and
                        // post later states out of order.
                        return false
                    }
                }
            }
        } catch (_: InterruptedException) {
            Thread.currentThread().interrupt()
            return false
        } catch (_: Exception) {
            return false
        } finally {
            if (locked) flushLock.unlock()
        }
    }

    private fun enqueuePayload(
        app: Context,
        store: RemoteCallStore,
        sessionId: String,
        payload: JSONObject,
        scheduleAsyncFlush: Boolean = true,
    ) {
        val eventId = payload.optString("event_id", "").trim()
        if (eventId.isEmpty()) return
        payload.put("session_id", sessionId)
        store.putPendingDeviceCallEvent(sessionId, eventId, payload)
        DeviceCallDiagnostics.record(
            app,
            "enq",
            "${payload.optString("status", "?").ifBlank { "?" }} sid=${sessionId.takeLast(6)}",
        )
        if (scheduleAsyncFlush) scheduleFlush(app)
    }

    /**
     * True only when the marker belongs to the in-app call the current
     * [MobileSimCallManager] instance is actually tracking. A live manager
     * instance alone is not enough: MainActivity can stay alive in the
     * background with no active call while a stale marker remains on disk.
     */
    private fun isManagedSessionTracked(managed: RemoteCallStore.ManagedDeviceCall): Boolean {
        if (managed.sessionId.isBlank()) return false
        val manager = MobileSimCallManager.activeInstance ?: return false
        return manager.isTrackingManagedCall(managed.sessionId)
    }

    // ------------------------------------------------------------------
    // Managed payload builders
    // ------------------------------------------------------------------

    private fun buildManagedLivePayload(
        call: RemoteCallStore.ManagedDeviceCall,
        status: String,
        offhookAt: Long?,
    ): JSONObject = JSONObject().apply {
        put("session_id", call.sessionId)
        put("event_id", newEventId())
        put("origin", ORIGIN_MOBILE_APP)
        put("direction", "OUTGOING")
        put("status", status)
        putStringIfPresent(this, "phone", call.phone.take(40))
        putStringIfPresent(this, "contact_name", call.contactName?.take(180))
        putStringIfPresent(this, "started_at", isoUtc(call.startedAt))
        putStringIfPresent(this, "dialing_at", isoUtc(call.startedAt))
        if (offhookAt != null) {
            putStringIfPresent(this, "offhook_at", isoUtc(offhookAt))
        }
        val simToken = composeSimAccountToken(
            call.subscriptionId,
            call.simAccountId,
            call.simAccountComponent,
        )
        putStringIfPresent(this, "sim_account_id", simToken?.take(150))
        call.subscriptionId?.let { put("sim_subscription_id", it) }
        putStringIfPresent(this, "sim_label", call.simLabel?.take(100))
        call.slotIndex?.let { put("sim_slot", it) }
        putStringIfPresent(this, "sim_phone_number", call.simPhoneNumber?.take(30))
    }

    private fun buildManagedFailurePayload(
        call: RemoteCallStore.ManagedDeviceCall,
        failureCode: String,
        failureMessage: String,
    ): JSONObject = JSONObject().apply {
        put("session_id", call.sessionId)
        put("event_id", newEventId())
        put("origin", ORIGIN_MOBILE_APP)
        put("direction", "OUTGOING")
        put("status", STATUS_CALL_FAILED)
        put("outcome", "FAILED")
        put("failure_code", failureCode.take(60))
        put("failure_message", failureMessage.take(1000))
        putStringIfPresent(this, "phone", call.phone.take(40))
        putStringIfPresent(this, "contact_name", call.contactName?.take(180))
        putStringIfPresent(this, "started_at", isoUtc(call.startedAt))
        putStringIfPresent(this, "ended_at", isoUtc(System.currentTimeMillis()))
        val simToken = composeSimAccountToken(
            call.subscriptionId,
            call.simAccountId,
            call.simAccountComponent,
        )
        putStringIfPresent(this, "sim_account_id", simToken?.take(150))
        call.subscriptionId?.let { put("sim_subscription_id", it) }
        putStringIfPresent(this, "sim_label", call.simLabel?.take(100))
        call.slotIndex?.let { put("sim_slot", it) }
        putStringIfPresent(this, "sim_phone_number", call.simPhoneNumber?.take(30))
    }

    private fun buildManagedTerminalPayload(
        sessionId: String,
        resultMap: Map<String, Any?>,
    ): JSONObject {
        val now = System.currentTimeMillis()
        val payload = JSONObject().apply {
            put("session_id", sessionId)
            put("event_id", newEventId())
            put("origin", ORIGIN_MOBILE_APP)
            put("direction", "OUTGOING")
            putStringIfPresent(
                this,
                "phone",
                resultMap["customerPhone"]?.toString()?.trim()?.take(40),
            )
            putStringIfPresent(
                this,
                "contact_name",
                resultMap["contactName"]?.toString()?.trim()?.take(180),
            )
            putStringIfPresent(
                this,
                "native_call_reference",
                resultMap["nativeCallReference"]?.toString()?.trim()?.take(100),
            )
            putStringIfPresent(
                this,
                "started_at",
                resultMap["startedAt"]?.toString()?.trim(),
            )
            putStringIfPresent(
                this,
                "answered_at",
                resultMap["answeredAt"]?.toString()?.trim(),
            )
            val endedAt = resultMap["endedAt"]?.toString()?.trim()?.takeIf { it.isNotEmpty() }
                ?: isoUtc(now)
            putStringIfPresent(this, "ended_at", endedAt)

            val simSub = toIntOrNull(resultMap["simSubscriptionId"])
            val simAccountId = resultMap["simAccountId"]?.toString()?.trim()
                ?.takeIf { it.isNotEmpty() }
            val simComponent = resultMap["simAccountComponent"]?.toString()?.trim()
                ?.takeIf { it.isNotEmpty() }
            putStringIfPresent(
                this,
                "sim_account_id",
                composeSimAccountToken(simSub, simAccountId, simComponent)?.take(150),
            )
            simSub?.let { put("sim_subscription_id", it) }
            putStringIfPresent(
                this,
                "sim_label",
                resultMap["simLabel"]?.toString()?.trim()?.take(100),
            )
            toIntOrNull(resultMap["simSlot"])?.let { put("sim_slot", it) }
            putStringIfPresent(
                this,
                "sim_phone_number",
                resultMap["simPhoneNumber"]?.toString()?.trim()?.take(30),
            )
        }

        val nativeStatus = resultMap["callStatus"]?.toString()?.trim()?.uppercase().orEmpty()
        val accuracy = resultMap["durationAccuracy"]?.toString()?.trim()?.lowercase().orEmpty()
        val duration = toIntOrNull(resultMap["durationSeconds"]) ?: 0
        val exactPositive = accuracy == "exact" &&
            duration > 0 &&
            nativeStatus in setOf("COMPLETED", "ANSWERED", "CONNECTED")

        if (exactPositive) {
            payload.put("status", STATUS_CALL_ENDED)
            payload.put("outcome", "COMPLETED")
            payload.put("duration_seconds", duration)
            payload.put("duration_accuracy", "exact")
            payload.put("evidence", "ANDROID_CALL_LOG")
        } else if (nativeStatus in setOf("COMPLETED", "ANSWERED", "CONNECTED")) {
            // Never claim COMPLETED without exact positive CallLog evidence.
            payload.put("status", STATUS_CALL_FAILED)
            payload.put("outcome", "FAILED")
            payload.put("failure_code", "CALL_LOG_UNAVAILABLE")
            payload.put(
                "failure_message",
                "Call ended, but Android call-log evidence was unavailable, so the " +
                    "connected state could not be confirmed.",
            )
        } else {
            val mapped = when (nativeStatus) {
                "MISSED", "REJECTED", "NO_ANSWER", "BUSY", "CANCELLED" -> nativeStatus
                else -> "FAILED"
            }
            if (mapped == "FAILED") {
                payload.put("status", STATUS_CALL_FAILED)
                payload.put("outcome", "FAILED")
                val code = resultMap["failureCode"]?.toString()?.trim()
                    ?.takeIf { it.isNotEmpty() }
                    ?: "CALL_FAILED_ON_DEVICE"
                payload.put("failure_code", code.take(60))
                val message = resultMap["failureMessage"]?.toString()?.trim()
                    ?.takeIf { it.isNotEmpty() }
                    ?: "The call could not be completed on the device."
                payload.put("failure_message", message.take(1000))
            } else {
                payload.put("status", STATUS_CALL_ENDED)
                payload.put("outcome", mapped)
                payload.put("duration_seconds", 0)
            }
        }
        return payload
    }

    // ------------------------------------------------------------------
    // Receiver payload builders / CallLog evidence
    // ------------------------------------------------------------------

    private fun buildLivePayload(session: ReceiverSession, status: String): JSONObject {
        val payload = basePayload(session, status, newEventId())
        return payload
    }

    private fun buildTerminalPayload(
        context: Context,
        session: ReceiverSession,
        row: LiveCallLogRow?,
        endedAt: Long,
    ): JSONObject {
        val nativeRef = row?.id?.takeIf { it > 0L }?.let { nativeReference(context, it) }
            ?: session.nativeCallReference
        val enriched = if (row != null) {
            session.copy(
                phone = session.phone?.takeIf { it.isNotBlank() }
                    ?: row.number?.trim()?.takeIf { it.isNotEmpty() },
                contactName = session.contactName?.takeIf { it.isNotBlank() }
                    ?: row.cachedName?.trim()?.takeIf { it.isNotEmpty() },
                simAccountId = session.simAccountId?.takeIf { it.isNotBlank() }
                    ?: row.accountId?.takeIf { it.isNotBlank() },
                simAccountComponent = session.simAccountComponent?.takeIf { it.isNotBlank() }
                    ?: row.component?.takeIf { it.isNotBlank() },
                startedAt = if (row.date > 0L) row.date else session.startedAt,
                endedAt = endedAt,
                nativeCallReference = nativeRef,
            )
        } else {
            session.copy(endedAt = endedAt)
        }

        val status: String
        val outcome: String
        var durationSeconds = 0
        var failureCode: String? = null
        var failureMessage: String? = null

        if (row != null) {
            status = STATUS_CALL_ENDED
            outcome = when {
                row.type == CallLog.Calls.MISSED_TYPE -> "MISSED"
                row.type == CallLog.Calls.REJECTED_TYPE ||
                    row.type == CallLog.Calls.BLOCKED_TYPE -> "REJECTED"
                row.duration > 0 -> "COMPLETED"
                enriched.direction == "OUTGOING" -> "NO_ANSWER"
                enriched.direction == "INCOMING" -> "MISSED"
                enriched.origin == ORIGIN_DEVICE_INCOMING -> "MISSED"
                else -> "NO_ANSWER"
            }
            if (outcome == "COMPLETED") {
                durationSeconds = row.duration.coerceAtLeast(0)
            }
        } else if (enriched.sawOffhook || isCallActive(enriched)) {
            // The call went OFFHOOK but Android did not expose a CallLog row:
            // connected state cannot be confirmed.
            status = STATUS_CALL_FAILED
            outcome = "FAILED"
            failureCode = "CALL_LOG_UNAVAILABLE"
            failureMessage = (
                "Call ended, but Android call-log evidence was unavailable, so the " +
                    "connected state could not be confirmed."
                )
        } else if (enriched.direction == "INCOMING" && enriched.sawRinging) {
            status = STATUS_CALL_ENDED
            outcome = "MISSED"
        } else {
            status = STATUS_CALL_FAILED
            outcome = "FAILED"
            failureCode = "CALL_FAILED_ON_DEVICE"
            failureMessage = "The call could not be completed on the device."
        }

        val payload = basePayload(enriched, status, newEventId())
        payload.put("outcome", outcome)
        if (status == STATUS_CALL_ENDED) {
            payload.put("duration_seconds", durationSeconds)
            if (outcome == "COMPLETED") {
                payload.put("duration_accuracy", "exact")
                payload.put("evidence", "ANDROID_CALL_LOG")
            }
        } else {
            if (!failureCode.isNullOrBlank()) {
                payload.put("failure_code", failureCode.take(60))
            }
            if (!failureMessage.isNullOrBlank()) {
                payload.put("failure_message", failureMessage.take(1000))
            }
        }
        return payload
    }

    private fun basePayload(
        session: ReceiverSession,
        status: String,
        eventId: String,
    ): JSONObject = JSONObject().apply {
        put("session_id", session.sessionId)
        put("event_id", eventId)
        put("origin", session.origin)
        put("direction", session.direction)
        put("status", status)
        putStringIfPresent(this, "phone", session.phone?.trim()?.take(40))
        putStringIfPresent(this, "contact_name", session.contactName?.trim()?.take(180))
        putStringIfPresent(
            this,
            "native_call_reference",
            session.nativeCallReference?.trim()?.take(100),
        )
        putStringIfPresent(this, "started_at", isoUtc(session.startedAt))
        putStringIfPresent(this, "ringing_at", isoUtc(session.ringingAt))
        putStringIfPresent(this, "dialing_at", isoUtc(session.dialingAt))
        putStringIfPresent(this, "offhook_at", isoUtc(session.offhookAt))
        putStringIfPresent(this, "answered_at", isoUtc(session.answeredAt))
        putStringIfPresent(this, "ended_at", isoUtc(session.endedAt))
        val simToken = composeSimAccountToken(
            session.simSubscriptionId,
            session.simAccountId,
            session.simAccountComponent,
        )
        putStringIfPresent(this, "sim_account_id", simToken?.take(150))
        session.simSubscriptionId?.let { put("sim_subscription_id", it) }
        putStringIfPresent(this, "sim_label", session.simLabel?.trim()?.take(100))
        session.simSlot?.let { put("sim_slot", it) }
        putStringIfPresent(this, "sim_phone_number", session.simPhoneNumber?.trim()?.take(30))
    }

    @SuppressLint("MissingPermission")
    private fun queryCallLogWithRetry(
        context: Context,
        session: ReceiverSession,
        endedAt: Long,
    ): LiveCallLogRow? {
        if (!hasCallLogPermission(context)) return null
        for (attempt in 0 until CALL_LOG_MAX_ATTEMPTS) {
            val row = queryCallLogOnce(context, session, endedAt)
            if (row != null) return row
            if (attempt < CALL_LOG_MAX_ATTEMPTS - 1) {
                try {
                    Thread.sleep(CALL_LOG_RETRY_DELAY_MS)
                } catch (_: InterruptedException) {
                    Thread.currentThread().interrupt()
                    break
                }
            }
        }
        return null
    }

    @SuppressLint("MissingPermission")
    private fun queryCallLogOnce(
        context: Context,
        session: ReceiverSession,
        endedAt: Long,
    ): LiveCallLogRow? {
        val since = (session.startedAt - CALL_LOG_CLOCK_SKEW_MS).coerceAtLeast(0L)
        val projection = arrayOf(
            CallLog.Calls._ID,
            CallLog.Calls.DATE,
            CallLog.Calls.DURATION,
            CallLog.Calls.TYPE,
            CallLog.Calls.NUMBER,
            CallLog.Calls.PHONE_ACCOUNT_ID,
            CallLog.Calls.PHONE_ACCOUNT_COMPONENT_NAME,
            CallLog.Calls.CACHED_NAME,
        )
        return try {
            context.contentResolver.query(
                CallLog.Calls.CONTENT_URI,
                projection,
                "${CallLog.Calls.DATE} >= ?",
                arrayOf(since.toString()),
                "${CallLog.Calls.DATE} DESC",
            )?.use { cursor ->
                val idIndex = cursor.getColumnIndex(CallLog.Calls._ID)
                val dateIndex = cursor.getColumnIndex(CallLog.Calls.DATE)
                val durationIndex = cursor.getColumnIndex(CallLog.Calls.DURATION)
                val typeIndex = cursor.getColumnIndex(CallLog.Calls.TYPE)
                val numberIndex = cursor.getColumnIndex(CallLog.Calls.NUMBER)
                val accountIndex = cursor.getColumnIndex(CallLog.Calls.PHONE_ACCOUNT_ID)
                val componentIndex =
                    cursor.getColumnIndex(CallLog.Calls.PHONE_ACCOUNT_COMPONENT_NAME)
                val nameIndex = cursor.getColumnIndex(CallLog.Calls.CACHED_NAME)

                var inspected = 0
                while (cursor.moveToNext() && inspected < 20) {
                    inspected += 1
                    val type = if (typeIndex >= 0) cursor.getInt(typeIndex) else 0
                    if (callDirectionForType(type) == null) continue
                    val component =
                        if (componentIndex >= 0) cursor.getString(componentIndex) else null
                    val account =
                        if (accountIndex >= 0) cursor.getString(accountIndex) else null
                    if (!isTelephonyCall(component, account)) continue
                    if (!typeMatchesDirection(session, type)) continue

                    val date = if (dateIndex >= 0) cursor.getLong(dateIndex) else 0L
                    val maxDate = endedAt + CALL_LOG_CLOCK_SKEW_MS
                    if (
                        date > 0L &&
                        (
                            date < session.startedAt - CALL_LOG_CLOCK_SKEW_MS ||
                                date > maxDate
                            )
                    ) {
                        continue
                    }

                    val number = if (numberIndex >= 0) cursor.getString(numberIndex) else null
                    val expectedNumber = session.phone?.trim().orEmpty()
                    if (expectedNumber.isNotEmpty()) {
                        if (!numbersMatch(number, expectedNumber)) continue
                    } else if (number.isNullOrBlank()) {
                        continue
                    }

                    val id = if (idIndex >= 0) cursor.getLong(idIndex) else 0L
                    val duration = if (durationIndex >= 0) {
                        cursor.getInt(durationIndex).coerceAtLeast(0)
                    } else {
                        0
                    }
                    val cachedName = if (nameIndex >= 0) cursor.getString(nameIndex) else null
                    return LiveCallLogRow(
                        id = id,
                        date = date,
                        duration = duration,
                        type = type,
                        number = number,
                        accountId = account,
                        component = component,
                        cachedName = cachedName,
                    )
                }
                null
            }
        } catch (_: Exception) {
            null
        }
    }

    private fun hasCallLogPermission(context: Context): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) return true
        return try {
            context.checkSelfPermission(Manifest.permission.READ_CALL_LOG) ==
                PackageManager.PERMISSION_GRANTED
        } catch (_: Exception) {
            false
        }
    }

    private fun typeMatchesDirection(session: ReceiverSession, type: Int): Boolean {
        if (session.direction == "INCOMING") {
            return type in setOf(
                CallLog.Calls.INCOMING_TYPE,
                CallLog.Calls.MISSED_TYPE,
                CallLog.Calls.REJECTED_TYPE,
                CallLog.Calls.BLOCKED_TYPE,
                CallLog.Calls.ANSWERED_EXTERNALLY_TYPE,
            )
        }
        if (session.direction == "OUTGOING") {
            return type == CallLog.Calls.OUTGOING_TYPE
        }
        return true
    }

    private fun callDirectionForType(type: Int): String? = when (type) {
        CallLog.Calls.OUTGOING_TYPE -> "OUTBOUND"
        CallLog.Calls.INCOMING_TYPE,
        CallLog.Calls.MISSED_TYPE,
        CallLog.Calls.REJECTED_TYPE,
        CallLog.Calls.BLOCKED_TYPE,
        CallLog.Calls.ANSWERED_EXTERNALLY_TYPE -> "INBOUND"
        else -> null
    }

    /**
     * Mirrors MobileSimCallManager.isTelephonyCall: VoIP/SIP/WebRTC and
     * WACRM's own connection service rows are not SIM calls.
     */
    private fun isTelephonyCall(component: String?, accountId: String?): Boolean {
        val marker = "${component.orEmpty()} ${accountId.orEmpty()}".lowercase()
        if (marker.isBlank()) return true
        if (marker.contains("com.wacrm.mobile")) return false
        if (marker.contains("sip") || marker.contains("voip")) return false
        if (marker.contains("webrtc")) return false
        return true
    }

    private fun numbersMatch(deviceNumber: String?, expectedNumber: String): Boolean {
        val device = deviceNumber?.replace(Regex("[^0-9]"), "").orEmpty()
        val expected = expectedNumber.replace(Regex("[^0-9]"), "")
        if (device.isEmpty() || expected.isEmpty()) return false
        if (device == expected) return true
        if (device.length < 7 || expected.length < 7) return false
        return device.takeLast(10) == expected.takeLast(10)
    }

    private fun androidId(context: Context): String = try {
        Settings.Secure.getString(
            context.contentResolver,
            Settings.Secure.ANDROID_ID,
        ).orEmpty()
    } catch (_: Exception) {
        ""
    }

    private fun nativeReference(context: Context, callLogId: Long): String? {
        if (callLogId <= 0L) return null
        val device = androidId(context).ifBlank { "device" }
        return "MOBILE_${device}_${callLogId}".take(100)
    }

    // ------------------------------------------------------------------
    // Small helpers
    // ------------------------------------------------------------------

    private fun composeSimAccountToken(
        subscriptionId: Int?,
        accountId: String?,
        component: String?,
    ): String? {
        val account = accountId?.trim().orEmpty()
        val comp = component?.trim().orEmpty()
        if (subscriptionId != null) {
            return "subId:$subscriptionId"
        }
        if (account.isNotEmpty()) {
            if (account.startsWith("subId:") || account.startsWith("phoneAccount:")) {
                return account.take(150)
            }
            if (comp.isNotEmpty()) {
                return "phoneAccount:$comp#$account".take(150)
            }
            return "phoneAccount:$account".take(150)
        }
        return null
    }

    private fun normalizeIncomingNumber(raw: String?): String? {
        val value = raw?.trim().orEmpty()
        if (value.isEmpty()) return null
        if (value.none { it.isDigit() }) return null
        return value.take(40)
    }

    private fun newDeviceSessionId(): String =
        "devcall_" + UUID.randomUUID().toString().replace("-", "")

    private fun newEventId(): String =
        "evt_" + UUID.randomUUID().toString().replace("-", "")

    private fun isStaleSession(session: ReceiverSession, now: Long): Boolean {
        if (session.startedAt <= 0L) return true
        if (now - session.startedAt > RECEIVER_SESSION_STALE_MS) return true
        if (session.startedAt - now > 5 * 60 * 1000L) return true
        return false
    }

    private fun isCallActive(session: ReceiverSession): Boolean =
        session.sawOffhook ||
            session.lastStatus == STATUS_OFFHOOK ||
            session.lastStatus == STATUS_IN_CALL

    private fun loadValidManagedMarker(
        store: RemoteCallStore,
        now: Long,
    ): RemoteCallStore.ManagedDeviceCall? {
        val marker = store.loadManagedDeviceCall() ?: return null
        if (
            marker.sessionId.isBlank() ||
            marker.startedAt <= 0L ||
            now - marker.startedAt > MANAGED_MARKER_MAX_AGE_MS
        ) {
            store.clearManagedDeviceCall(marker.sessionId.takeIf { it.isNotBlank() })
            return null
        }
        return marker
    }

    private fun loadReceiverSession(prefs: SharedPreferences): ReceiverSession? {
        val raw = prefs.getString(KEY_RECEIVER_SESSION, null)
        if (raw.isNullOrBlank()) return null
        return try {
            ReceiverSession.fromJson(JSONObject(raw))
        } catch (_: Exception) {
            null
        }
    }

    private fun saveReceiverSession(prefs: SharedPreferences, session: ReceiverSession) {
        try {
            prefs.edit().putString(KEY_RECEIVER_SESSION, session.toJson().toString()).commit()
        } catch (_: Exception) {
        }
    }

    private fun clearReceiverSession(prefs: SharedPreferences) {
        try {
            prefs.edit().remove(KEY_RECEIVER_SESSION).commit()
        } catch (_: Exception) {
        }
    }

    private fun isoUtc(millis: Long?): String? {
        if (millis == null || millis <= 0L) return null
        return try {
            val formatter = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'", Locale.US)
            formatter.timeZone = TimeZone.getTimeZone("UTC")
            formatter.format(Date(millis))
        } catch (_: Exception) {
            null
        }
    }

    private fun toIntOrNull(value: Any?): Int? = when (value) {
        null -> null
        is Number -> value.toInt()
        else -> value.toString().trim().toIntOrNull()
    }

    private fun putStringIfPresent(json: JSONObject, key: String, value: String?) {
        val text = value?.trim().orEmpty()
        if (text.isNotEmpty()) json.put(key, text)
    }

    private fun optionalString(json: JSONObject, key: String): String? {
        if (!json.has(key) || json.isNull(key)) return null
        return json.optString(key, "").trim().takeIf { it.isNotEmpty() }
    }

    private fun optionalLong(json: JSONObject, key: String): Long? {
        if (!json.has(key) || json.isNull(key)) return null
        return json.optLong(key)
    }

    private fun optionalInt(json: JSONObject, key: String): Int? {
        if (!json.has(key) || json.isNull(key)) return null
        return json.optInt(key)
    }
}
