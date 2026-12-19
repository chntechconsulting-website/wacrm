package com.wacrm.mobile

import android.content.Context

/**
 * Reflection bridge to the Firebase-dependent source set. The main source set
 * must compile and run even when `google-services.json` is absent, so Firebase
 * classes are only touched through this bridge when they were compiled in.
 */
object RemoteCallFirebaseBridge {
    private const val IMPL_CLASS = "com.wacrm.mobile.firebase.RemoteCallFirebaseService"

    interface TokenCallback {
        fun onToken(token: String?)
    }

    interface DeleteCallback {
        fun onComplete(success: Boolean)
    }

    fun isAvailable(): Boolean {
        return try {
            Class.forName(IMPL_CLASS, false, javaClass.classLoader)
            true
        } catch (_: Throwable) {
            false
        }
    }

    fun fetchToken(context: Context, callback: TokenCallback) {
        invokeTokenMethod("fetchToken", context, callback)
    }

    fun deleteToken(context: Context, callback: DeleteCallback) {
        val clazz = loadImpl() ?: run {
            callback.onComplete(false)
            return
        }
        try {
            val method = clazz.getMethod(
                "deleteToken",
                Context::class.java,
                DeleteCallback::class.java,
            )
            method.invoke(null, context.applicationContext, callback)
        } catch (_: Throwable) {
            callback.onComplete(false)
        }
    }

    private fun invokeTokenMethod(
        name: String,
        context: Context,
        callback: TokenCallback,
    ) {
        try {
            val clazz = loadImpl()
            if (clazz == null) {
                callback.onToken(null)
                return
            }
            val method = clazz.getMethod(
                name,
                Context::class.java,
                TokenCallback::class.java,
            )
            method.invoke(null, context.applicationContext, callback)
        } catch (_: Throwable) {
            callback.onToken(null)
        }
    }

    private fun loadImpl(): Class<*>? = try {
        Class.forName(IMPL_CLASS)
    } catch (_: Throwable) {
        null
    }
}
