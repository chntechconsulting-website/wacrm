package com.wacrm.mobile

import android.Manifest
import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.telephony.TelephonyManager
import androidx.core.app.NotificationCompat
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Tokenless background-polling fallback for Call via Mobile SIM.
 *
 * Some builds do not include Firebase configuration, so FCM tokens cannot be
 * obtained. While the employee has enabled remote calling and the device is in
 * polling mode, this foreground service sends an authenticated heartbeat every
 * few seconds. Pending requests are routed through the same
 * [RemoteCallRuntime] coordinator used by FCM: foreground/interactive requests
 * auto-dial through Flutter, while background or locked requests post the
 * high-priority Tap-to-Call notification.
 *
 * The service is started only after explicit consent and registration, skips
 * network polls while Flutter's foreground heartbeat is active, and stops on
 * logout/disable or when the backend rejects the device session.
 */
class RemoteCallPollingService : Service() {
    companion object {
        const val CHANNEL_ID = "wacrm_remote_calling_service_v1"
        const val ACTION_START = "com.wacrm.mobile.action.REMOTE_CALL_POLL_START"
        private const val NOTIFICATION_ID = 5743003
        private const val POLL_INTERVAL_MS = 5_000L

        @Volatile
        var isRunning: Boolean = false
            private set

        fun start(context: Context) {
            val app = context.applicationContext
            if (isRunning) return
            try {
                val intent = Intent(app, RemoteCallPollingService::class.java).apply {
                    action = ACTION_START
                }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    app.startForegroundService(intent)
                } else {
                    app.startService(intent)
                }
            } catch (error: Exception) {
                // Background foreground-service start can be rejected on newer
                // Android versions; retried from foreground lifecycle hooks.
                DeviceCallDiagnostics.markPollingStartFailed(app, error)
            }
        }

        fun stop(context: Context) {
            val app = context.applicationContext
            try {
                app.stopService(Intent(app, RemoteCallPollingService::class.java))
            } catch (_: Exception) {
            }
        }
    }

    private val mainHandler = Handler(Looper.getMainLooper())
    private val pollInFlight = AtomicBoolean(false)
    private val scheduled = AtomicBoolean(false)

    @Volatile
    private var executor: ScheduledExecutorService? = null

    @Volatile
    private var wakeLock: PowerManager.WakeLock? = null

    override fun onCreate() {
        super.onCreate()
        isRunning = true
        try {
            ensureChannel()
            startForeground(NOTIFICATION_ID, buildNotification())
        } catch (error: Exception) {
            DeviceCallDiagnostics.record(
                this,
                "poll_fgs_err",
                "${error.javaClass.simpleName}:${error.message.orEmpty().take(120)}",
            )
        }
        acquireWakeLock()
        executor = Executors.newSingleThreadScheduledExecutor { runnable ->
            Thread(runnable, "wacrm-remote-poll").apply { isDaemon = true }
        }
        DeviceCallDiagnostics.markPollingStarted(this)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val config = RemoteCallRuntime.getStore(this).loadConfig()
        if (!config.shouldPoll) {
            stopSelf()
            return START_NOT_STICKY
        }
        schedulePolling()
        return START_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        isRunning = false
        DeviceCallDiagnostics.markPollingStopped(this)
        scheduled.set(false)
        try {
            executor?.shutdownNow()
        } catch (_: Exception) {
        }
        executor = null
        mainHandler.removeCallbacksAndMessages(null)
        try {
            wakeLock?.let { lock ->
                if (lock.isHeld) lock.release()
            }
        } catch (_: Exception) {
        }
        wakeLock = null
        super.onDestroy()
    }

    private fun schedulePolling() {
        if (!scheduled.compareAndSet(false, true)) return
        val exec = executor
        if (exec == null) {
            scheduled.set(false)
            return
        }
        try {
            exec.scheduleWithFixedDelay(
                { safePollOnce() },
                0L,
                POLL_INTERVAL_MS,
                TimeUnit.MILLISECONDS,
            )
        } catch (_: Exception) {
            scheduled.set(false)
        }
    }

    private fun safePollOnce() {
        try {
            pollOnce()
        } catch (_: Throwable) {
            // Transient failures are retried on the next scheduled tick.
        }
    }

    private fun pollOnce() {
        if (!isRunning) return
        val app = applicationContext
        DeviceCallDiagnostics.recordPollingTick(app)
        // Device-originated live events can be queued while the app is closed;
        // flush them on every polling tick, even while Flutter is foregrounded.
        try {
            DeviceCallLiveReporter.flushPending(app)
        } catch (_: Exception) {
        }
        val config = RemoteCallRuntime.getStore(app).loadConfig()
        if (!config.shouldPoll) {
            requestStop()
            return
        }
        // Flutter's own foreground heartbeat handles requests while the app is
        // open, unlocked and listening. Stay ready for pause/lock instead.
        if (RemoteCallRuntime.isForegroundForPolling(app)) return
        if (!pollInFlight.compareAndSet(false, true)) return
        try {
            val response = RemoteCallApi.postHeartbeat(
                config = config,
                appVersion = appVersion(),
                callState = currentCallState(),
                diagnostics = DeviceCallDiagnostics.summary(app),
            )
            val code = response.statusCode
            DeviceCallDiagnostics.recordPollingHeartbeat(app, code)
            if (code == 401 || code == 403 || code == 404) {
                RemoteCallRuntime.onPollingStopped(app, code)
                requestStop()
                return
            }
            if (!response.isSuccessful) return
            val json = response.json ?: return
            if (!json.optBoolean("accepted", false)) {
                requestStop()
                return
            }
            val pending = json.optJSONArray("pending_requests")
            // An end request queued from the web while the app is backgrounded
            // arrives on the active request of this heartbeat, not as a pending
            // pre-dial request. Handle it before pending requests so a terminal
            // active request is never confused with a dialable item.
            try {
                RemoteCallRuntime.handlePolledActiveRequest(
                    app,
                    json.optJSONObject("active_request"),
                )
            } catch (_: Exception) {
            }
            val deviceCallActions = json.optJSONArray("device_call_actions")
            if (deviceCallActions != null) {
                for (index in 0 until deviceCallActions.length()) {
                    if (!isRunning) break
                    val action = deviceCallActions.optJSONObject(index) ?: continue
                    try {
                        RemoteCallRuntime.handlePolledDeviceCallAction(app, action)
                    } catch (_: Exception) {
                        // A malformed action must never crash the poll loop.
                    }
                }
            }
            if (pending == null) return
            for (index in 0 until pending.length()) {
                if (!isRunning) break
                val request = pending.optJSONObject(index) ?: continue
                try {
                    RemoteCallRuntime.handlePolledRequest(app, request)
                } catch (_: Exception) {
                    // A malformed request must never crash the poll loop.
                }
            }
        } finally {
            pollInFlight.set(false)
        }
    }

    private fun requestStop() {
        mainHandler.post {
            try {
                stopSelf()
            } catch (_: Exception) {
            }
        }
    }

    private fun appVersion(): String? = try {
        val info = packageManager.getPackageInfo(packageName, 0)
        info.versionName?.trim()?.takeIf { it.isNotEmpty() }
    } catch (_: Exception) {
        null
    }

    private fun currentCallState(): String? {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M &&
            checkSelfPermission(Manifest.permission.READ_PHONE_STATE) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            return null
        }
        return try {
            val telephony = getSystemService(Context.TELEPHONY_SERVICE) as? TelephonyManager
            when (telephony?.callState) {
                TelephonyManager.CALL_STATE_RINGING -> "RINGING"
                TelephonyManager.CALL_STATE_OFFHOOK -> "OFFHOOK"
                TelephonyManager.CALL_STATE_IDLE -> "IDLE"
                else -> null
            }
        } catch (_: Exception) {
            null
        }
    }

    private fun ensureChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val manager = getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            ?: return
        if (manager.getNotificationChannel(CHANNEL_ID) != null) return
        val channel = NotificationChannel(
            CHANNEL_ID,
            "Remote calling background service",
            NotificationManager.IMPORTANCE_LOW,
        ).apply {
            description = "Keeps this phone reachable for web CRM call requests when push notifications are unavailable."
            setShowBadge(false)
            enableVibration(false)
            setSound(null, null)
            lockscreenVisibility = Notification.VISIBILITY_PRIVATE
        }
        manager.createNotificationChannel(channel)
    }

    private fun buildNotification(): Notification {
        val launchIntent = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        val launchPendingIntent = PendingIntent.getActivity(
            this,
            0,
            launchIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or immutableFlag(),
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.sym_action_call)
            .setContentTitle("Remote calling is on")
            .setContentText("Listening for web CRM call requests on this phone.")
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setCategory(NotificationCompat.CATEGORY_SERVICE)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setShowWhen(false)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .setContentIntent(launchPendingIntent)
            .build()
    }

    @SuppressLint("WakelockTimeout")
    private fun acquireWakeLock() {
        try {
            val power = getSystemService(Context.POWER_SERVICE) as? PowerManager ?: return
            val lock = power.newWakeLock(
                PowerManager.PARTIAL_WAKE_LOCK,
                "wacrm:remote-call-polling",
            )
            lock.setReferenceCounted(false)
            lock.acquire()
            wakeLock = lock
        } catch (_: Exception) {
        }
    }

    private fun immutableFlag(): Int =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            PendingIntent.FLAG_IMMUTABLE
        } else {
            0
        }
}
