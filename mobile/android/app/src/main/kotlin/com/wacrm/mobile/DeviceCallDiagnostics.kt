package com.wacrm.mobile

import android.app.ActivityManager
import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.Build
import android.os.PowerManager
import android.telephony.TelephonyManager
import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone

/**
 * Compact on-device diagnostics for live device-call reporting.
 *
 * Background call delivery depends on broadcast delivery, network availability
 * and OEM battery handling, none of which are visible from the server. This
 * keeps a small bounded ring buffer of local events plus the latest polling
 * service heartbeat/network/power snapshot so the failure point can be
 * inspected remotely from the device capabilities payload.
 *
 * Diagnostics are strictly best-effort: every method swallows its own errors.
 */
object DeviceCallDiagnostics {
    private const val PREFS_NAME = "wacrm_device_call_diag"
    private const val KEY_LOG = "events"
    private const val KEY_POLL_STARTED_AT = "poll_started_at"
    private const val KEY_POLL_STOPPED_AT = "poll_stopped_at"
    private const val KEY_POLL_TICK_AT = "poll_tick_at"
    private const val KEY_POLL_HB_AT = "poll_hb_at"
    private const val KEY_POLL_HB_CODE = "poll_hb_code"
    private const val MAX_STORED_EVENTS = 32
    private const val MAX_SUMMARY_EVENTS = 16
    private const val RETENTION_MS = 48 * 60 * 60 * 1000L

    private val lock = Any()

    private fun prefs(context: Context) = context.applicationContext
        .getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    fun record(context: Context, kind: String, detail: String) {
        try {
            val app = context.applicationContext
            val now = System.currentTimeMillis()
            synchronized(lock) {
                val p = prefs(app)
                val array = readLog(p)
                val next = JSONArray()
                for (i in 0 until array.length()) {
                    val entry = array.optJSONObject(i) ?: continue
                    val at = entry.optLong("t", 0L)
                    if (at > 0L && now - at <= RETENTION_MS) {
                        next.put(entry)
                    }
                }
                next.put(
                    JSONObject()
                        .put("t", now)
                        .put("k", kind.take(40))
                        .put("d", detail.take(200)),
                )
                val trimmed = JSONArray()
                val start = (next.length() - MAX_STORED_EVENTS).coerceAtLeast(0)
                for (i in start until next.length()) {
                    trimmed.put(next.opt(i))
                }
                p.edit().putString(KEY_LOG, trimmed.toString()).commit()
            }
        } catch (_: Exception) {
        }
    }

    fun markPollingStarted(context: Context) {
        try {
            val p = prefs(context)
            p.edit()
                .putLong(KEY_POLL_STARTED_AT, System.currentTimeMillis())
                .putLong(KEY_POLL_TICK_AT, 0L)
                .putLong(KEY_POLL_HB_AT, 0L)
                .putInt(KEY_POLL_HB_CODE, -1)
                .apply()
        } catch (_: Exception) {
        }
        record(context, "poll_start", networkDetailShort(context))
    }

    fun markPollingStopped(context: Context) {
        try {
            prefs(context).edit()
                .putLong(KEY_POLL_STOPPED_AT, System.currentTimeMillis())
                .apply()
        } catch (_: Exception) {
        }
        record(context, "poll_stop", networkDetailShort(context))
    }

    fun recordPollingTick(context: Context) {
        try {
            prefs(context).edit()
                .putLong(KEY_POLL_TICK_AT, System.currentTimeMillis())
                .apply()
        } catch (_: Exception) {
        }
    }

    fun recordPollingHeartbeat(context: Context, statusCode: Int) {
        // Log only status transitions so a long offline period does not fill
        // the bounded log and evict the call receiver/post trace. Freshness of
        // the last attempt is still visible via polling_heartbeat_at/code.
        val changed = try {
            val p = prefs(context)
            val previous = p.getInt(KEY_POLL_HB_CODE, -1)
            p.edit()
                .putLong(KEY_POLL_HB_AT, System.currentTimeMillis())
                .putInt(KEY_POLL_HB_CODE, statusCode)
                .apply()
            previous != statusCode
        } catch (_: Exception) {
            false
        }
        if (changed) {
            record(context, "poll_hb", "$statusCode net=${networkDetailShort(context)}")
        }
    }

    fun markPollingStartFailed(context: Context, error: Throwable) {
        record(
            context,
            "poll_start_fail",
            "${error.javaClass.simpleName}:${error.message.orEmpty().take(120)}",
        )
    }

    fun networkSummary(context: Context): Map<String, Any?> {
        val result = mutableMapOf<String, Any?>()
        try {
            val cm = context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
            var transport = "none"
            var validated = false
            var internet = false
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                val active = cm?.activeNetwork
                val caps = if (active != null) cm?.getNetworkCapabilities(active) else null
                if (caps != null) {
                    transport = when {
                        caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) -> "wifi"
                        caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) -> "cellular"
                        caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) -> "ethernet"
                        caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN) -> "vpn"
                        else -> "other"
                    }
                    internet = caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                    validated = caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)
                }
            } else {
                @Suppress("DEPRECATION")
                val info = cm?.activeNetworkInfo
                if (info != null && info.isConnected) {
                    transport = when (info.type) {
                        ConnectivityManager.TYPE_WIFI -> "wifi"
                        ConnectivityManager.TYPE_MOBILE -> "cellular"
                        ConnectivityManager.TYPE_ETHERNET -> "ethernet"
                        else -> "other"
                    }
                    internet = true
                    validated = info.isConnected
                }
            }
            val dataState = try {
                val tm = context.getSystemService(Context.TELEPHONY_SERVICE) as? TelephonyManager
                when (tm?.dataState) {
                    TelephonyManager.DATA_CONNECTED -> "connected"
                    TelephonyManager.DATA_CONNECTING -> "connecting"
                    TelephonyManager.DATA_SUSPENDED -> "suspended"
                    TelephonyManager.DATA_DISCONNECTED -> "disconnected"
                    else -> "unknown"
                }
            } catch (_: Exception) {
                "unknown"
            }
            result["type"] = transport
            result["internet"] = internet
            result["validated"] = validated
            result["cellular_data"] = dataState
        } catch (_: Exception) {
            result["type"] = "unknown"
        }
        return result
    }

    fun networkDetailShort(context: Context): String {
        val summary = networkSummary(context)
        return "${summary["type"] ?: "unknown"}/v=${if (summary["validated"] == true) 1 else 0}" +
            "/d=${summary["cellular_data"] ?: "unknown"}"
    }

    fun pendingEventCount(context: Context): Int = try {
        RemoteCallRuntime.getStore(context).listPendingDeviceCallEvents().size
    } catch (_: Exception) {
        0
    }

    fun summary(context: Context): Map<String, Any?> {
        val result = mutableMapOf<String, Any?>()
        try {
            val app = context.applicationContext
            val packageInfo = try {
                app.packageManager.getPackageInfo(app.packageName, 0)
            } catch (_: Exception) {
                null
            }
            val versionName = packageInfo?.versionName?.trim().orEmpty()
            val versionCode = when {
                packageInfo == null -> 0L
                Build.VERSION.SDK_INT >= Build.VERSION_CODES.P -> packageInfo.longVersionCode
                else -> {
                    @Suppress("DEPRECATION")
                    packageInfo.versionCode.toLong()
                }
            }
            result["app_version"] = versionName
            result["version_code"] = versionCode
            packageInfo?.lastUpdateTime?.let { result["updated_at"] = isoUtc(it) }

            val power = app.getSystemService(Context.POWER_SERVICE) as? PowerManager
            result["battery_opt_ignored"] = try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M && power != null) {
                    power.isIgnoringBatteryOptimizations(app.packageName)
                } else {
                    true
                }
            } catch (_: Exception) {
                null
            }
            result["power_save"] = try {
                power?.isPowerSaveMode
            } catch (_: Exception) {
                null
            }
            result["interactive"] = try {
                power?.isInteractive
            } catch (_: Exception) {
                null
            }
            result["background_restricted"] = try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                    val am = app.getSystemService(Context.ACTIVITY_SERVICE) as? ActivityManager
                    am?.isBackgroundRestricted
                } else {
                    null
                }
            } catch (_: Exception) {
                null
            }
            result["polling_running"] = RemoteCallPollingService.isRunning
            result["network"] = networkSummary(app)
            result["pending_events"] = pendingEventCount(app)

            val p = prefs(app)
            result["polling_started_at"] = isoUtc(p.getLong(KEY_POLL_STARTED_AT, 0L))
            result["polling_stopped_at"] = isoUtc(p.getLong(KEY_POLL_STOPPED_AT, 0L))
            result["polling_tick_at"] = isoUtc(p.getLong(KEY_POLL_TICK_AT, 0L))
            result["polling_heartbeat_at"] = isoUtc(p.getLong(KEY_POLL_HB_AT, 0L))
            val hbCode = p.getInt(KEY_POLL_HB_CODE, -1)
            if (hbCode >= 0) result["polling_heartbeat_code"] = hbCode

            val array = readLog(p)
            val log = mutableListOf<String>()
            val start = (array.length() - MAX_SUMMARY_EVENTS).coerceAtLeast(0)
            for (i in start until array.length()) {
                val entry = array.optJSONObject(i) ?: continue
                val at = isoUtc(entry.optLong("t", 0L)) ?: continue
                val kind = entry.optString("k", "").trim()
                val detail = entry.optString("d", "").trim()
                log.add(listOf(at, kind, detail).filter { it.isNotEmpty() }.joinToString(" "))
            }
            result["log"] = log
        } catch (_: Exception) {
        }
        return result
    }

    private fun readLog(prefs: android.content.SharedPreferences): JSONArray {
        val raw = prefs.getString(KEY_LOG, null)
        if (raw.isNullOrBlank()) return JSONArray()
        return try {
            val parsed = org.json.JSONTokener(raw).nextValue()
            if (parsed is JSONArray) parsed else JSONArray()
        } catch (_: Exception) {
            JSONArray()
        }
    }

    private fun isoUtc(millis: Long): String? {
        if (millis <= 0L) return null
        return try {
            val formatter = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'", Locale.US)
            formatter.timeZone = TimeZone.getTimeZone("UTC")
            formatter.format(Date(millis))
        } catch (_: Exception) {
            null
        }
    }
}
