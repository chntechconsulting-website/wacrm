package com.wacrm.mobile

import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.net.HttpURLConnection
import java.net.URL
import java.nio.charset.StandardCharsets

/**
 * Small blocking HTTP client used by the background Firebase service and
 * notification actions. Always called from a worker thread, never the main
 * thread. Authenticates with the same employee bearer token as Flutter.
 */
object RemoteCallApi {
    data class Response(
        val statusCode: Int,
        val body: String?,
        val json: JSONObject?,
        val error: String? = null,
    ) {
        val isSuccessful: Boolean
            get() = statusCode in 200..299
    }

    fun postJson(
        config: RemoteCallStore.Config,
        path: String,
        payload: JSONObject,
        connectTimeoutMs: Int = 10_000,
        readTimeoutMs: Int = 15_000,
    ): Response {
        if (!config.hasAuthConfig) {
            return Response(0, null, null)
        }
        val base = config.apiPrefix.trim().trimEnd('/')
        val normalizedPath = if (path.startsWith("/")) path else "/$path"
        var connection: HttpURLConnection? = null
        return try {
            val url = URL("$base$normalizedPath")
            connection = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                connectTimeout = connectTimeoutMs.coerceAtLeast(1)
                readTimeout = readTimeoutMs.coerceAtLeast(1)
                doOutput = true
                setRequestProperty("Accept", "application/json")
                setRequestProperty("Content-Type", "application/json")
                setRequestProperty("Authorization", "Bearer ${config.authToken}")
                setRequestProperty("X-Client", "wacrm-android-native")
            }
            val bytes = payload.toString().toByteArray(StandardCharsets.UTF_8)
            connection.setFixedLengthStreamingMode(bytes.size)
            connection.outputStream.use { it.write(bytes) }
            val code = connection.responseCode
            val stream = if (code in 200..299) {
                connection.inputStream
            } else {
                connection.errorStream
            }
            val body = stream?.bufferedReader(StandardCharsets.UTF_8)?.use(BufferedReader::readText)
            val json = try {
                if (body.isNullOrBlank()) null else JSONObject(body)
            } catch (_: Exception) {
                null
            }
            Response(code, body, json)
        } catch (error: Exception) {
            Response(
                0,
                null,
                null,
                "${error.javaClass.simpleName}:${error.message.orEmpty().take(140)}",
            )
        } finally {
            try {
                connection?.disconnect()
            } catch (_: Exception) {
            }
        }
    }

    fun postReceived(
        config: RemoteCallStore.Config,
        requestId: String,
        deliveryId: String?,
        waitingConfirmation: Boolean,
        fallbackReason: String?,
    ): Response {
        val body = JSONObject().apply {
            put("device_id", config.deviceId)
            if (!deliveryId.isNullOrBlank()) put("delivery_id", deliveryId.take(120))
            put("waiting_confirmation", waitingConfirmation)
            if (!fallbackReason.isNullOrBlank()) put("fallback_reason", fallbackReason.take(120))
        }
        return postJson(config, "/mobile-calls/requests/$requestId/received", body)
    }

    fun postStatusDialling(
        config: RemoteCallStore.Config,
        requestId: String,
        attemptId: String,
        simAccountId: String?,
        simSubscriptionId: Int?,
        simLabel: String?,
        simSlot: Int?,
        simPhoneNumber: String?,
    ): Response {
        val body = JSONObject().apply {
            put("device_id", config.deviceId)
            put("status", "DIALLING")
            put("attempt_id", attemptId)
            if (!simAccountId.isNullOrBlank()) put("sim_account_id", simAccountId.take(150))
            simSubscriptionId?.let { put("sim_subscription_id", it) }
            if (!simLabel.isNullOrBlank()) put("sim_label", simLabel.take(100))
            simSlot?.let { put("sim_slot", it) }
            if (!simPhoneNumber.isNullOrBlank()) put("sim_phone_number", simPhoneNumber.take(30))
        }
        return postJson(config, "/mobile-calls/requests/$requestId/status", body)
    }

    fun postResult(
        config: RemoteCallStore.Config,
        requestId: String,
        payload: JSONObject,
    ): Response = postJson(config, "/mobile-calls/requests/$requestId/result", payload)

    fun postDeviceCallEvent(
        config: RemoteCallStore.Config,
        payload: JSONObject,
        connectTimeoutMs: Int = 10_000,
        readTimeoutMs: Int = 15_000,
    ): Response {
        if (!config.hasAuthConfig) {
            return Response(0, null, null)
        }
        val body = try {
            JSONObject(payload.toString())
        } catch (_: Exception) {
            payload
        }
        // The device id is resolved from the current native config at POST time
        // so a queued event cannot be attributed to an old/removed device.
        body.put("device_id", config.deviceId)
        return postJson(
            config,
            "/mobile-calls/device-calls/events",
            body,
            connectTimeoutMs = connectTimeoutMs,
            readTimeoutMs = readTimeoutMs,
        )
    }

    fun postDeviceToken(
        config: RemoteCallStore.Config,
        fcmToken: String,
        pushEnabled: Boolean,
    ): Response {
        val body = JSONObject().apply {
            put("device_id", config.deviceId)
            put("fcm_token", fcmToken)
            put("push_enabled", pushEnabled)
        }
        return postJson(config, "/mobile-calls/devices/token", body)
    }

    fun postHeartbeat(
        config: RemoteCallStore.Config,
        appVersion: String?,
        callState: String?,
        diagnostics: Map<String, Any?>? = null,
    ): Response {
        val body = JSONObject().apply {
            put("device_id", config.deviceId)
            if (!appVersion.isNullOrBlank()) put("app_version", appVersion.take(60))
            if (!callState.isNullOrBlank()) put("call_state", callState.take(20))
            if (diagnostics != null && diagnostics.isNotEmpty()) {
                val wrapped = wrapJson(diagnostics)
                if (wrapped is JSONObject) put("diagnostics", wrapped)
            }
        }
        return postJson(config, "/mobile-calls/devices/heartbeat", body)
    }

    private fun wrapJson(value: Any?): Any? = when (value) {
        null, JSONObject.NULL -> JSONObject.NULL
        is JSONObject, is JSONArray, is String, is Number, is Boolean -> value
        is Map<*, *> -> JSONObject().apply {
            value.forEach { (key, item) ->
                if (key != null) put(key.toString(), wrapJson(item))
            }
        }
        is Iterable<*> -> JSONArray().apply {
            value.forEach { put(wrapJson(it)) }
        }
        is Array<*> -> JSONArray().apply {
            value.forEach { put(wrapJson(it)) }
        }
        else -> value.toString()
    }
}
