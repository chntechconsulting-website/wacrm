package com.wacrm.mobile

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat

/**
 * High-priority Tap-to-Call notification and its Cancel action. Used whenever
 * Android blocks automatic background dialling (locked screen, background
 * restrictions or OEM dialer restrictions).
 */
object RemoteCallNotifications {
    const val CHANNEL_ID = "wacrm_remote_calls_v1"
    const val EXTRA_REMOTE_CALL_REQUEST_ID = "com.wacrm.mobile.extra.REMOTE_CALL_REQUEST_ID"
    const val ACTION_LAUNCH = "com.wacrm.mobile.action.REMOTE_CALL_LAUNCH"
    const val ACTION_CANCEL = "com.wacrm.mobile.action.REMOTE_CALL_CANCEL"

    fun ensureChannel(context: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            ?: return
        if (manager.getNotificationChannel(CHANNEL_ID) != null) return
        val channel = NotificationChannel(
            CHANNEL_ID,
            "Remote CRM calls",
            NotificationManager.IMPORTANCE_HIGH,
        ).apply {
            description = "Call requests sent from the web CRM to this phone's Office SIM."
            enableVibration(true)
            lockscreenVisibility = android.app.Notification.VISIBILITY_PUBLIC
            setSound(
                Settings.System.DEFAULT_NOTIFICATION_URI,
                android.media.AudioAttributes.Builder()
                    .setUsage(android.media.AudioAttributes.USAGE_NOTIFICATION_RINGTONE)
                    .setContentType(android.media.AudioAttributes.CONTENT_TYPE_SONIFICATION)
                    .build(),
            )
        }
        manager.createNotificationChannel(channel)
    }

    fun hasNotificationPermission(context: Context): Boolean {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            return false
        }
        return try {
            NotificationManagerCompat.from(context).areNotificationsEnabled()
        } catch (_: Exception) {
            true
        }
    }

    fun notificationIdFor(requestId: String): Int = requestId.hashCode() and 0x7fffffff

    fun showTapToCall(context: Context, requestId: String, data: Map<String, String>) {
        if (!hasNotificationPermission(context)) return
        ensureChannel(context)
        val customerName = data["customer_name"].orEmpty().trim().ifEmpty { "Customer" }
        val customerPhone = data["customer_phone"].orEmpty().trim()
        val employeeName = data["employee_name"].orEmpty().trim()
        val title = if (employeeName.isNotEmpty()) {
            "Call via Mobile SIM - $employeeName"
        } else {
            "Call via Mobile SIM"
        }
        val text = buildString {
            append(customerName)
            if (customerPhone.isNotEmpty()) append(" • $customerPhone")
            append("\nTap to Call using the Office SIM.")
        }

        val launchIntent = Intent(context, MainActivity::class.java).apply {
            action = ACTION_LAUNCH
            putExtra(EXTRA_REMOTE_CALL_REQUEST_ID, requestId)
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        val launchPendingIntent = PendingIntent.getActivity(
            context,
            notificationIdFor(requestId),
            launchIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or immutableFlag(),
        )

        val cancelIntent = Intent(context, RemoteCallActionReceiver::class.java).apply {
            action = ACTION_CANCEL
            this.data = Uri.parse("wacrm://remote-call/cancel/$requestId")
            putExtra(EXTRA_REMOTE_CALL_REQUEST_ID, requestId)
        }
        val cancelPendingIntent = PendingIntent.getBroadcast(
            context,
            notificationIdFor(requestId) xor 0x5a5a,
            cancelIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or immutableFlag(),
        )

        val builder = NotificationCompat.Builder(context, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.sym_action_call)
            .setContentTitle(title)
            .setContentText(
                if (customerPhone.isNotEmpty()) "$customerName • $customerPhone" else customerName,
            )
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setCategory(NotificationCompat.CATEGORY_CALL)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setAutoCancel(true)
            .setOngoing(false)
            .setContentIntent(launchPendingIntent)
            .setWhen(System.currentTimeMillis())
            .setShowWhen(true)
            .addAction(
                android.R.drawable.sym_action_call,
                "Tap to Call",
                launchPendingIntent,
            )
            .addAction(
                android.R.drawable.ic_menu_close_clear_cancel,
                "Cancel",
                cancelPendingIntent,
            )

        val expiresAtMs = data["expires_at_ms"]?.toLongOrNull()
        if (expiresAtMs != null && expiresAtMs > System.currentTimeMillis()) {
            builder.setTimeoutAfter(expiresAtMs - System.currentTimeMillis())
        }

        try {
            NotificationManagerCompat.from(context).notify(
                notificationIdFor(requestId),
                builder.build(),
            )
        } catch (_: SecurityException) {
            // Permission can be revoked between the check and notify().
        }
    }

    fun cancel(context: Context, requestId: String) {
        try {
            NotificationManagerCompat.from(context).cancel(notificationIdFor(requestId))
        } catch (_: Exception) {
        }
    }

    fun cancelAll(context: Context) {
        try {
            NotificationManagerCompat.from(context).cancelAll()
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
