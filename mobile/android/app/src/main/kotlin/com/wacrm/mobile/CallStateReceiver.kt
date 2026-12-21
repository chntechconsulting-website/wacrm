package com.wacrm.mobile

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.telephony.TelephonyManager
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Call-end trigger that works while the app process is alive or started by the
 * system for the broadcast. Android 8+ may throttle implicit broadcasts on
 * some OEM builds, so this is a latency optimization, not the only scheduler:
 * the periodic WorkManager request and call-log ContentObserver cover it.
 */
class CallStateReceiver : BroadcastReceiver() {

    companion object {
        private const val PREFS = "wacrm_call_state"
        private const val KEY_SAW_CALL = "saw_call"
    }

    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != TelephonyManager.ACTION_PHONE_STATE_CHANGED) return
        val state = intent.getStringExtra(TelephonyManager.EXTRA_STATE) ?: return
        val appContext = context.applicationContext
        val prefs = appContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        when (state) {
            TelephonyManager.EXTRA_STATE_RINGING,
            TelephonyManager.EXTRA_STATE_OFFHOOK -> {
                prefs.edit().putBoolean(KEY_SAW_CALL, true).apply()
            }
            TelephonyManager.EXTRA_STATE_IDLE -> {
                if (!prefs.getBoolean(KEY_SAW_CALL, false)) return
                prefs.edit().putBoolean(KEY_SAW_CALL, false).apply()
                // Android writes the finished CallLog row just after IDLE.
                // A short delay keeps the first read from missing it.
                AutomaticCallSyncScheduler.scheduleOneOff(
                    appContext,
                    delaySeconds = 8L,
                )
            }
        }

        // Live device-call reporting is independent from history sync and is
        // gated by the same consent/registration/auth config as remote calling.
        val config = try {
            RemoteCallRuntime.getStore(appContext).loadConfig()
        } catch (_: Exception) {
            null
        }
        if (config == null || !config.canReportDeviceCalls) return

        val incomingNumber = intent.getStringExtra(TelephonyManager.EXTRA_INCOMING_NUMBER)
        val pendingResult = try {
            goAsync()
        } catch (_: Exception) {
            null
        }
        if (pendingResult == null) {
            try {
                DeviceCallLiveReporter.handlePhoneState(appContext, state, incomingNumber) {}
            } catch (_: Exception) {
            }
            return
        }
        val finished = AtomicBoolean(false)
        val finish = {
            if (finished.compareAndSet(false, true)) {
                try {
                    pendingResult.finish()
                } catch (_: Exception) {
                }
            }
        }
        val scheduled = try {
            DeviceCallLiveReporter.handlePhoneState(appContext, state, incomingNumber) {
                finish()
            }
        } catch (_: Exception) {
            false
        }
        if (!scheduled) finish()
    }
}
