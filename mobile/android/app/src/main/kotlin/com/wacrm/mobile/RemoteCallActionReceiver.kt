package com.wacrm.mobile

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/**
 * Handles the Cancel action on a Tap-to-Call notification. This only exists
 * before the call is dialled, so it reports a pre-dial CANCELLED result.
 */
class RemoteCallActionReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent?) {
        if (intent == null) return
        if (intent.action != RemoteCallNotifications.ACTION_CANCEL) return
        val requestId = intent
            .getStringExtra(RemoteCallNotifications.EXTRA_REMOTE_CALL_REQUEST_ID)
            ?.trim()
            .orEmpty()
        if (requestId.isEmpty()) return
        RemoteCallRuntime.cancelFromNotification(context.applicationContext, requestId)
    }
}
