package com.wacrm.mobile

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.Log
import androidx.work.Worker
import androidx.work.WorkerParameters
import io.flutter.FlutterInjector
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.embedding.engine.dart.DartExecutor
import io.flutter.plugin.common.MethodChannel
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

/**
 * Headless WorkManager worker that runs the exact Dart pipeline used by the
 * manual Sync button.
 *
 * The worker never uploads call logs or recordings itself: it starts a Flutter
 * engine, registers [BackgroundCallLogBridge] and [MobileCallRecordingManager]
 * on the same channels as the UI, and waits for the Dart entrypoint to report
 * its outcome. WorkManager then retries transient failures with backoff while
 * the Dart queues keep unsynced calls and recordings.
 */
class AutomaticCallSyncWorker(
    appContext: Context,
    params: WorkerParameters,
) : Worker(appContext, params) {

    companion object {
        private const val TAG = "WACRM_AutoSync"
        private const val BACKGROUND_CHANNEL =
            "com.wacrm.mobile/background_call_sync"
        private const val DART_ENTRYPOINT = "backgroundCallSyncMain"
        private const val TIMEOUT_SECONDS = 480L
    }

    private data class SyncOutcome(
        val success: Boolean,
        val retry: Boolean,
        val error: String?,
        val synced: Int = 0,
        val recordingsPending: Int = 0,
        val reason: String? = null,
    )

    private fun Map<*, *>.intValue(key: String): Int =
        (this[key] as? Number)?.toInt() ?: 0

    override fun doWork(): Result {
        val context = applicationContext
        val folderState = MobileCallRecordingManager.folderStateCode(context)
        if (!hasCallLogPermission(context)) {
            Log.i(TAG, "Skipping background sync: READ_CALL_LOG is not granted.")
            MobileCallRecordingManager.recordBackgroundSyncResult(
                context,
                success = false,
                retry = false,
                error = "READ_CALL_LOG_NOT_GRANTED",
                synced = 0,
                recordingsPending = 0,
                folderState = folderState,
            )
            return Result.success()
        }
        if (!hasStoredSession(context)) {
            Log.i(TAG, "Skipping background sync: no authenticated session.")
            MobileCallRecordingManager.recordBackgroundSyncResult(
                context,
                success = false,
                retry = false,
                error = "NOT_AUTHENTICATED",
                synced = 0,
                recordingsPending = 0,
                folderState = folderState,
            )
            return Result.success()
        }
        Log.i(
            TAG,
            "Starting background sync " +
                "(${MobileCallRecordingManager.folderAccessSummary(context)}).",
        )
        if (!MobileCallRecordingManager.isIgnoringBatteryOptimizations(context)) {
            Log.w(
                TAG,
                "Android battery optimization is active; OEM battery " +
                    "restrictions may delay background sync. Allow unrestricted " +
                    "battery use for WACRM.",
            )
        }

        val completion = CountDownLatch(1)
        val destroyed = CountDownLatch(1)
        val mainHandler = Handler(Looper.getMainLooper())
        val engineRef = AtomicReference<FlutterEngine?>(null)
        val outcomeRef = AtomicReference(
            SyncOutcome(success = false, retry = true, error = "NO_RESULT"),
        )

        mainHandler.post {
            try {
                val engine = FlutterEngine(context)
                engineRef.set(engine)
                BackgroundCallLogBridge(context, engine.dartExecutor.binaryMessenger)
                // Headless recording bridge: same read-only MediaStore lookup
                // and app-storage import as the foreground module, but without
                // an Activity (the SAF picker stays foreground-only).
                MobileCallRecordingManager(
                    context,
                    null,
                    engine.dartExecutor.binaryMessenger,
                )
                MethodChannel(
                    engine.dartExecutor.binaryMessenger,
                    BACKGROUND_CHANNEL,
                ).setMethodCallHandler { call, result ->
                    if (call.method == "syncFinished") {
                        val arguments = call.arguments
                        val map = arguments as? Map<*, *>
                        outcomeRef.set(
                            SyncOutcome(
                                success = map?.get("success") == true,
                                retry = map?.get("retry") == true,
                                error = map?.get("error")?.toString(),
                                synced = map?.intValue("synced") ?: 0,
                                recordingsPending =
                                    map?.intValue("recordingsPending") ?: 0,
                                reason = map?.get("reason")?.toString(),
                            ),
                        )
                        result.success(null)
                        completion.countDown()
                    } else {
                        result.notImplemented()
                    }
                }

                val loader = FlutterInjector.instance().flutterLoader()
                val bundlePath = loader.findAppBundlePath()
                engine.dartExecutor.executeDartEntrypoint(
                    DartExecutor.DartEntrypoint(bundlePath, DART_ENTRYPOINT),
                )
            } catch (error: Throwable) {
                Log.e(TAG, "Unable to start the background sync engine.", error)
                outcomeRef.set(
                    SyncOutcome(
                        success = false,
                        retry = true,
                        error = error.message,
                    ),
                )
                completion.countDown()
            }
        }

        val finished = try {
            completion.await(TIMEOUT_SECONDS, TimeUnit.SECONDS)
        } catch (_: InterruptedException) {
            Thread.currentThread().interrupt()
            false
        }

        mainHandler.post {
            try {
                engineRef.get()?.destroy()
            } catch (error: Throwable) {
                Log.w(TAG, "Background engine did not shut down cleanly.", error)
            }
            destroyed.countDown()
        }
        destroyed.await(5, TimeUnit.SECONDS)

        val outcome = outcomeRef.get()
        val finishedFolderState =
            MobileCallRecordingManager.folderStateCode(context)
        if (!finished) {
            Log.w(
                TAG,
                "Background sync timed out after ${TIMEOUT_SECONDS}s; " +
                    "WorkManager will retry.",
            )
            MobileCallRecordingManager.recordBackgroundSyncResult(
                context,
                success = false,
                retry = true,
                error = "TIMEOUT",
                synced = outcome.synced,
                recordingsPending = outcome.recordingsPending,
                folderState = finishedFolderState,
            )
            return Result.retry()
        }
        MobileCallRecordingManager.recordBackgroundSyncResult(
            context,
            success = outcome.success,
            retry = outcome.retry,
            error = outcome.error
                ?: if (outcome.retry) "PENDING_QUEUE" else outcome.reason,
            synced = outcome.synced,
            recordingsPending = outcome.recordingsPending,
            folderState = finishedFolderState,
        )
        if (outcome.retry) {
            Log.i(
                TAG,
                "Background sync needs retry: ${outcome.error ?: "pending queue"} " +
                    "(synced=${outcome.synced}, " +
                    "recordingsPending=${outcome.recordingsPending}, " +
                    "folderState=$finishedFolderState).",
            )
            return Result.retry()
        }
        Log.i(
            TAG,
            "Background sync finished (success=${outcome.success}, " +
                "synced=${outcome.synced}, " +
                "recordingsPending=${outcome.recordingsPending}, " +
                "folderState=$finishedFolderState, " +
                "error=${outcome.error ?: "-"}).",
        )
        return Result.success()
    }

    private fun hasCallLogPermission(context: Context): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) return true
        return context.checkSelfPermission(Manifest.permission.READ_CALL_LOG) ==
            PackageManager.PERMISSION_GRANTED
    }

    /**
     * Reads the same legacy SharedPreferences store used by TokenStorage.
     * This avoids booting a Flutter engine every 15 minutes while logged out.
     */
    private fun hasStoredSession(context: Context): Boolean {
        val prefs = context.getSharedPreferences(
            "FlutterSharedPreferences",
            Context.MODE_PRIVATE,
        )
        val token = prefs.getString("flutter.crm_token", null)
        val user = prefs.getString("flutter.crm_user", null)
        return !token.isNullOrBlank() && !user.isNullOrBlank()
    }
}
