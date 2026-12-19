package com.wacrm.mobile.firebase

import android.content.Context
import com.google.firebase.messaging.FirebaseMessaging
import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage
import com.wacrm.mobile.RemoteCallFirebaseBridge
import com.wacrm.mobile.RemoteCallRuntime

/**
 * Firebase Messaging entry point for remote CRM call requests.
 *
 * This class lives in the optional `src/firebase/kotlin` source set and is only
 * compiled when `app/google-services.json` is present. The main source set talks
 * to it through [RemoteCallFirebaseBridge] so the app still builds and runs
 * without Firebase configured (remote calling simply reports FCM as unavailable).
 */
class RemoteCallFirebaseService : FirebaseMessagingService() {
    override fun onMessageReceived(message: RemoteMessage) {
        try {
            val data = mutableMapOf<String, String>()
            message.data.forEach { (key, value) ->
                data[key] = value
            }
            val messageId = message.messageId
            if (!messageId.isNullOrBlank()) {
                data["message_id"] = messageId
            }
            if (data.isEmpty()) return
            RemoteCallRuntime.handleFcmData(applicationContext, data)
        } catch (_: Throwable) {
            // A malformed push must never crash the messaging service.
        }
    }

    override fun onNewToken(token: String) {
        try {
            RemoteCallRuntime.handleTokenRefresh(applicationContext, token)
        } catch (_: Throwable) {
        }
    }

    companion object {
        @JvmStatic
        fun fetchToken(context: Context, callback: RemoteCallFirebaseBridge.TokenCallback) {
            try {
                FirebaseMessaging.getInstance().token.addOnCompleteListener { task ->
                    val raw = if (task.isSuccessful) task.result else null
                    val token = raw?.trim()?.takeIf { it.isNotEmpty() }
                    callback.onToken(token)
                }
            } catch (_: Throwable) {
                callback.onToken(null)
            }
        }

        @JvmStatic
        fun deleteToken(context: Context, callback: RemoteCallFirebaseBridge.DeleteCallback) {
            try {
                FirebaseMessaging.getInstance().deleteToken().addOnCompleteListener { task ->
                    callback.onComplete(task.isSuccessful)
                }
            } catch (_: Throwable) {
                callback.onComplete(false)
            }
        }
    }
}
