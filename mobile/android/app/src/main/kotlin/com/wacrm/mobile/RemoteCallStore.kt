package com.wacrm.mobile

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import org.json.JSONTokener

/**
 * Persistent native state for remote (web -> mobile SIM) call requests.
 *
 * The foreground Flutter layer owns consent, registration and the API client.
 * This store mirrors the minimum configuration the background Firebase service
 * needs so it can acknowledge a request, show the Tap-to-Call notification and
 * report device-confirmed results without waking Flutter.
 */
class RemoteCallStore(context: Context) {
    private val prefs =
        context.applicationContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
    private val lock = Any()

    data class Config(
        val apiPrefix: String,
        val authToken: String,
        val employeeId: String,
        val employeeName: String,
        val consent: Boolean,
        val consentVersion: String,
        val officeSimJson: String,
        val deviceId: String,
        val registered: Boolean,
        val pollingEnabled: Boolean = false,
    ) {
        val hasAuthConfig: Boolean
            get() = apiPrefix.isNotBlank() && authToken.isNotBlank() && deviceId.isNotBlank()
        val shouldPoll: Boolean
            get() = hasAuthConfig && consent && registered && pollingEnabled
        val canReportDeviceCalls: Boolean
            get() = hasAuthConfig && consent && registered
        val officeSim: JSONObject?
            get() = try {
                if (officeSimJson.isBlank()) null else JSONObject(officeSimJson)
            } catch (_: Exception) {
                null
            }
    }

    fun loadConfig(): Config = synchronized(lock) {
        Config(
            apiPrefix = prefs.getString(KEY_API_PREFIX, "").orEmpty(),
            authToken = prefs.getString(KEY_AUTH_TOKEN, "").orEmpty(),
            employeeId = prefs.getString(KEY_EMPLOYEE_ID, "").orEmpty(),
            employeeName = prefs.getString(KEY_EMPLOYEE_NAME, "").orEmpty(),
            consent = prefs.getBoolean(KEY_CONSENT, false),
            consentVersion = prefs.getString(KEY_CONSENT_VERSION, "v1").orEmpty(),
            officeSimJson = prefs.getString(KEY_OFFICE_SIM, "").orEmpty(),
            deviceId = prefs.getString(KEY_DEVICE_ID, "").orEmpty(),
            registered = prefs.getBoolean(KEY_REGISTERED, false),
            pollingEnabled = prefs.getBoolean(KEY_POLLING_ENABLED, false),
        )
    }

    fun saveConfig(
        apiPrefix: String,
        authToken: String,
        employeeId: String,
        employeeName: String,
        consent: Boolean,
        consentVersion: String,
        officeSimJson: String,
        deviceId: String,
        registered: Boolean,
        pollingEnabled: Boolean,
    ) = synchronized(lock) {
        prefs.edit()
            .putString(KEY_API_PREFIX, apiPrefix)
            .putString(KEY_AUTH_TOKEN, authToken)
            .putString(KEY_EMPLOYEE_ID, employeeId)
            .putString(KEY_EMPLOYEE_NAME, employeeName)
            .putBoolean(KEY_CONSENT, consent)
            .putString(KEY_CONSENT_VERSION, consentVersion)
            .putString(KEY_OFFICE_SIM, officeSimJson)
            .putString(KEY_DEVICE_ID, deviceId)
            .putBoolean(KEY_REGISTERED, registered)
            .putBoolean(KEY_POLLING_ENABLED, pollingEnabled)
            .apply()
    }

    fun setRegistered(registered: Boolean) = synchronized(lock) {
        prefs.edit().putBoolean(KEY_REGISTERED, registered).apply()
    }

    fun setPollingEnabled(enabled: Boolean) = synchronized(lock) {
        prefs.edit().putBoolean(KEY_POLLING_ENABLED, enabled).apply()
    }

    fun clearAll() = synchronized(lock) {
        prefs.edit().clear().apply()
    }

    fun getCachedFcmToken(): String = synchronized(lock) {
        prefs.getString(KEY_CACHED_FCM_TOKEN, "").orEmpty()
    }

    fun saveCachedFcmToken(token: String?) = synchronized(lock) {
        val editor = prefs.edit()
        if (token.isNullOrBlank()) {
            editor.remove(KEY_CACHED_FCM_TOKEN)
        } else {
            editor.putString(KEY_CACHED_FCM_TOKEN, token)
        }
        editor.apply()
    }

    fun getFallbackDeviceId(): String = synchronized(lock) {
        prefs.getString(KEY_FALLBACK_DEVICE_ID, "").orEmpty()
    }

    fun saveFallbackDeviceId(deviceId: String) = synchronized(lock) {
        prefs.edit().putString(KEY_FALLBACK_DEVICE_ID, deviceId).apply()
    }

    // ------------------------------------------------------------------
    // Pending foreground requests (drained by Flutter on attach / resume)
    // ------------------------------------------------------------------

    fun putPendingRequest(requestId: String, payload: Map<String, Any?>) = synchronized(lock) {
        val map = readJsonObject(KEY_PENDING_REQUESTS)
        map.put(requestId, JSONObject(payload))
        writeJsonObject(KEY_PENDING_REQUESTS, map)
    }

    fun removePendingRequest(requestId: String) = synchronized(lock) {
        val map = readJsonObject(KEY_PENDING_REQUESTS)
        if (map.has(requestId)) {
            map.remove(requestId)
            writeJsonObject(KEY_PENDING_REQUESTS, map)
        }
    }

    fun listPendingRequests(): List<Map<String, Any?>> = synchronized(lock) {
        val map = readJsonObject(KEY_PENDING_REQUESTS)
        val result = mutableListOf<Map<String, Any?>>()
        val keys = map.keys()
        while (keys.hasNext()) {
            val key = keys.next()
            val value = map.optJSONObject(key)
            if (value != null) {
                val data = jsonObjectToMap(value)
                if (!data.containsKey("request_id")) {
                    data["request_id"] = key
                }
                result.add(data)
            }
        }
        result
    }

    // ------------------------------------------------------------------
    // Claim / cancellation dedupe (FCM can redeliver a data message)
    // ------------------------------------------------------------------

    fun claimRequest(requestId: String): Boolean = synchronized(lock) {
        val now = System.currentTimeMillis()
        val claims = readJsonObject(KEY_CLAIMED_REQUESTS)
        pruneOldEntries(claims, now)
        if (claims.has(requestId)) return@synchronized false
        claims.put(requestId, now)
        writeJsonObject(KEY_CLAIMED_REQUESTS, claims)
        true
    }

    fun isClaimed(requestId: String): Boolean = synchronized(lock) {
        val now = System.currentTimeMillis()
        val claims = readJsonObject(KEY_CLAIMED_REQUESTS)
        pruneOldEntries(claims, now)
        claims.has(requestId)
    }

    fun markCancelled(requestId: String) = synchronized(lock) {
        val now = System.currentTimeMillis()
        val cancelled = readJsonObject(KEY_CANCELLED_REQUESTS)
        pruneOldEntries(cancelled, now)
        cancelled.put(requestId, now)
        writeJsonObject(KEY_CANCELLED_REQUESTS, cancelled)
    }

    fun isCancelled(requestId: String): Boolean = synchronized(lock) {
        val now = System.currentTimeMillis()
        val cancelled = readJsonObject(KEY_CANCELLED_REQUESTS)
        pruneOldEntries(cancelled, now)
        cancelled.has(requestId)
    }

    /**
     * Claims an end-call request for [requestId] exactly once across polling
     * ticks and app restarts, so TelecomManager.endCall() is not repeated
     * every few seconds while the backend waits for device confirmation.
     */
    fun claimEndRequest(requestId: String): Boolean = synchronized(lock) {
        val now = System.currentTimeMillis()
        val claims = readJsonObject(KEY_ENDED_REQUESTS)
        pruneOldEntries(claims, now)
        if (claims.has(requestId)) return@synchronized false
        claims.put(requestId, now)
        writeJsonObject(KEY_ENDED_REQUESTS, claims)
        true
    }

    /** True only after an end request was successfully handed to Telecom. */
    fun isEndRequestClaimed(requestId: String): Boolean = synchronized(lock) {
        val now = System.currentTimeMillis()
        val claims = readJsonObject(KEY_ENDED_REQUESTS)
        pruneOldEntries(claims, now)
        claims.has(requestId)
    }

    // ------------------------------------------------------------------
    // Notification Tap-to-Call launches
    // ------------------------------------------------------------------

    fun addPendingLaunchId(requestId: String) = synchronized(lock) {
        val list = readJsonArray(KEY_PENDING_LAUNCH_IDS)
        var exists = false
        for (i in 0 until list.length()) {
            if (list.optString(i) == requestId) {
                exists = true
                break
            }
        }
        if (!exists) {
            list.put(requestId)
            writeJsonArray(KEY_PENDING_LAUNCH_IDS, list)
        }
    }

    fun removePendingLaunchId(requestId: String) = synchronized(lock) {
        val list = readJsonArray(KEY_PENDING_LAUNCH_IDS)
        val next = JSONArray()
        for (i in 0 until list.length()) {
            val value = list.optString(i)
            if (value.isNotBlank() && value != requestId) next.put(value)
        }
        writeJsonArray(KEY_PENDING_LAUNCH_IDS, next)
    }

    fun listPendingLaunchIds(): List<String> = synchronized(lock) {
        val list = readJsonArray(KEY_PENDING_LAUNCH_IDS)
        val result = mutableListOf<String>()
        for (i in 0 until list.length()) {
            val value = list.optString(i).trim()
            if (value.isNotEmpty()) result.add(value)
        }
        result
    }

    fun clearPendingLaunchIds() = synchronized(lock) {
        prefs.edit().remove(KEY_PENDING_LAUNCH_IDS).apply()
    }

    // ------------------------------------------------------------------
    // Live device-call event queue (incoming / native dialer / mobile app)
    // ------------------------------------------------------------------

    data class PendingDeviceCallEvent(
        val sessionId: String,
        val eventId: String,
        val payload: JSONObject,
        val queuedAt: Long,
    )

    data class ManagedDeviceCall(
        val sessionId: String,
        val phone: String,
        val contactName: String?,
        val startedAt: Long,
        val subscriptionId: Int?,
        val slotIndex: Int?,
        val simLabel: String?,
        val simPhoneNumber: String?,
        val simAccountId: String?,
        val simAccountComponent: String?,
    )

    /**
     * Appends a pending live event in FIFO order.
     *
     * Events are no longer coalesced per session: when a call goes
     * RINGING -> IN_CALL -> CALL_ENDED while the network or process is
     * unavailable, each state keeps its own event id and is delivered in
     * order on the next flush, so a terminal event can never silently erase
     * the live RINGING / IN_CALL notification that came before it.
     */
    fun putPendingDeviceCallEvent(
        sessionId: String,
        eventId: String,
        payload: JSONObject,
    ) = synchronized(lock) {
        if (sessionId.isBlank() || eventId.isBlank()) return@synchronized
        val now = System.currentTimeMillis()
        val events = readPendingDeviceCallEventsArray(now)
        val copy = JSONObject(payload.toString())
        copy.put("session_id", sessionId)
        copy.put("event_id", eventId)
        val entry = JSONObject().apply {
            put("payload", copy)
            put("queued_at", now)
        }
        var replaced = false
        for (i in 0 until events.length()) {
            val existing = events.optJSONObject(i) ?: continue
            val existingPayload = existing.optJSONObject("payload") ?: existing
            if (existingPayload.optString("event_id", "").trim() == eventId) {
                events.put(i, entry)
                replaced = true
                break
            }
        }
        if (!replaced) events.put(entry)
        val trimmed = JSONArray()
        val start = (events.length() - MAX_PENDING_DEVICE_CALL_EVENTS).coerceAtLeast(0)
        for (i in start until events.length()) {
            trimmed.put(events.opt(i))
        }
        writeJsonArraySync(KEY_PENDING_DEVICE_CALL_EVENTS, trimmed)
    }

    /**
     * Removes a queued event only when it still matches the exact event id.
     * A late acknowledgement of an older payload must never delete a newer
     * event for the same session.
     */
    fun removePendingDeviceCallEvent(sessionId: String, eventId: String) = synchronized(lock) {
        if (sessionId.isBlank() || eventId.isBlank()) return@synchronized
        val now = System.currentTimeMillis()
        val events = readPendingDeviceCallEventsArray(now)
        val next = JSONArray()
        var changed = false
        for (i in 0 until events.length()) {
            val entry = events.optJSONObject(i) ?: continue
            val payload = entry.optJSONObject("payload") ?: entry
            val storedEventId = payload.optString("event_id", "").trim()
            val storedSessionId = payload.optString("session_id", "").trim()
            if (
                storedEventId == eventId &&
                (storedSessionId.isEmpty() || storedSessionId == sessionId)
            ) {
                changed = true
                continue
            }
            next.put(entry)
        }
        if (changed) {
            writeJsonArraySync(KEY_PENDING_DEVICE_CALL_EVENTS, next)
        }
    }

    fun listPendingDeviceCallEvents(): List<PendingDeviceCallEvent> = synchronized(lock) {
        val now = System.currentTimeMillis()
        val events = readPendingDeviceCallEventsArray(now)
        val result = mutableListOf<PendingDeviceCallEvent>()
        val valid = JSONArray()
        var changed = false
        for (i in 0 until events.length()) {
            val entry = events.optJSONObject(i)
            val payload = entry?.optJSONObject("payload") ?: entry
            if (entry == null || payload == null) {
                changed = true
                continue
            }
            val sessionId = payload.optString("session_id", "").trim()
            val eventId = payload.optString("event_id", "").trim()
            if (sessionId.isEmpty() || eventId.isEmpty()) {
                changed = true
                continue
            }
            result.add(
                PendingDeviceCallEvent(
                    sessionId = sessionId,
                    eventId = eventId,
                    payload = payload,
                    queuedAt = entry.optLong("queued_at", now),
                ),
            )
            valid.put(entry)
        }
        if (changed) {
            writeJsonArraySync(KEY_PENDING_DEVICE_CALL_EVENTS, valid)
        }
        result
    }

    /**
     * Reads the FIFO queue. New builds store a JSONArray; older builds stored a
     * JSONObject map keyed by session id (one coalesced event per session) and
     * are migrated transparently in queued-time order.
     */
    private fun readPendingDeviceCallEventsArray(now: Long): JSONArray {
        val raw = prefs.getString(KEY_PENDING_DEVICE_CALL_EVENTS, null)
        val result = JSONArray()
        if (raw.isNullOrBlank()) return result
        try {
            when (val parsed = JSONTokener(raw).nextValue()) {
                is JSONArray -> {
                    for (i in 0 until parsed.length()) {
                        val entry = parsed.optJSONObject(i) ?: continue
                        if (!isExpiredPendingEvent(entry, now)) result.put(entry)
                    }
                }
                is JSONObject -> {
                    val legacy = mutableListOf<JSONObject>()
                    val keys = parsed.keys()
                    while (keys.hasNext()) {
                        val key = keys.next()
                        val entry = parsed.optJSONObject(key) ?: continue
                        val payload = entry.optJSONObject("payload") ?: entry
                        if (payload.optString("session_id", "").trim().isEmpty()) {
                            payload.put("session_id", key)
                        }
                        val migrated = JSONObject().apply {
                            put("payload", payload)
                            put("queued_at", entry.optLong("queued_at", now))
                        }
                        if (!isExpiredPendingEvent(migrated, now)) legacy.add(migrated)
                    }
                    legacy.sortedBy { it.optLong("queued_at", 0L) }.forEach { result.put(it) }
                }
                else -> Unit
            }
        } catch (_: Exception) {
        }
        return result
    }

    private fun isExpiredPendingEvent(entry: JSONObject, now: Long): Boolean {
        val queuedAt = entry.optLong("queued_at", 0L)
        return queuedAt <= 0L || now - queuedAt > DEVICE_CALL_EVENT_RETENTION_MS
    }

    /**
     * Marker for a call started by the in-app dialer. It is written
     * synchronously before ACTION_CALL so the phone-state receiver can tell an
     * app-managed session apart from a native/dialer call even while the
     * manager is alive. It is also the fallback handoff if the process dies.
     */
    fun markManagedDeviceCall(call: ManagedDeviceCall) = synchronized(lock) {
        if (call.sessionId.isBlank()) return@synchronized
        val json = JSONObject().apply {
            put("managed_by_app", true)
            put("session_id", call.sessionId)
            put("phone", call.phone)
            put("contact_name", call.contactName)
            put("started_at", call.startedAt)
            call.subscriptionId?.let { put("subscription_id", it) }
            call.slotIndex?.let { put("slot_index", it) }
            put("sim_label", call.simLabel)
            put("sim_phone_number", call.simPhoneNumber)
            put("sim_account_id", call.simAccountId)
            put("sim_account_component", call.simAccountComponent)
            put("created_at", System.currentTimeMillis())
        }
        prefs.edit().putString(KEY_MANAGED_DEVICE_CALL, json.toString()).commit()
    }

    fun loadManagedDeviceCall(): ManagedDeviceCall? = synchronized(lock) {
        val raw = prefs.getString(KEY_MANAGED_DEVICE_CALL, null)
        if (raw.isNullOrBlank()) return@synchronized null
        try {
            val json = JSONObject(raw)
            val sessionId = json.optString("session_id", "").trim()
            if (sessionId.isEmpty()) return@synchronized null
            ManagedDeviceCall(
                sessionId = sessionId,
                phone = json.optString("phone", "").trim(),
                contactName = optionalString(json, "contact_name"),
                startedAt = json.optLong("started_at", 0L),
                subscriptionId = optionalInt(json, "subscription_id"),
                slotIndex = optionalInt(json, "slot_index"),
                simLabel = optionalString(json, "sim_label"),
                simPhoneNumber = optionalString(json, "sim_phone_number"),
                simAccountId = optionalString(json, "sim_account_id"),
                simAccountComponent = optionalString(json, "sim_account_component"),
            )
        } catch (_: Exception) {
            null
        }
    }

    /**
     * Clears the managed marker. When [sessionId] is provided the marker is
     * only removed if it belongs to that session, so a delayed cleanup from an
     * older call can never clear the marker of a newer call.
     */
    fun clearManagedDeviceCall(sessionId: String? = null) = synchronized(lock) {
        if (sessionId != null) {
            val raw = prefs.getString(KEY_MANAGED_DEVICE_CALL, null)
            if (!raw.isNullOrBlank()) {
                val stored = try {
                    JSONObject(raw).optString("session_id", "").trim()
                } catch (_: Exception) {
                    ""
                }
                if (stored.isNotEmpty() && stored != sessionId) return@synchronized
            }
        }
        prefs.edit().remove(KEY_MANAGED_DEVICE_CALL).commit()
    }

    private fun optionalString(json: JSONObject, key: String): String? {
        if (!json.has(key) || json.isNull(key)) return null
        return json.optString(key, "").trim().takeIf { it.isNotEmpty() }
    }

    private fun optionalInt(json: JSONObject, key: String): Int? {
        if (!json.has(key) || json.isNull(key)) return null
        return json.optInt(key)
    }

    private fun writeJsonObjectSync(key: String, value: JSONObject) {
        prefs.edit().putString(key, value.toString()).commit()
    }

    private fun writeJsonArraySync(key: String, value: JSONArray) {
        prefs.edit().putString(key, value.toString()).commit()
    }

    private fun pruneOldEntries(map: JSONObject, now: Long) {
        val keys = map.keys()
        val remove = mutableListOf<String>()
        while (keys.hasNext()) {
            val key = keys.next()
            if (now - map.optLong(key, 0L) > DEDUPE_RETENTION_MS) {
                remove.add(key)
            }
        }
        remove.forEach { map.remove(it) }
    }

    private fun readJsonObject(key: String): JSONObject {
        val raw = prefs.getString(key, null)
        if (raw.isNullOrBlank()) return JSONObject()
        return try {
            val parsed = JSONTokener(raw).nextValue()
            if (parsed is JSONObject) parsed else JSONObject()
        } catch (_: Exception) {
            JSONObject()
        }
    }

    private fun writeJsonObject(key: String, value: JSONObject) {
        prefs.edit().putString(key, value.toString()).apply()
    }

    private fun readJsonArray(key: String): JSONArray {
        val raw = prefs.getString(key, null)
        if (raw.isNullOrBlank()) return JSONArray()
        return try {
            val parsed = JSONTokener(raw).nextValue()
            if (parsed is JSONArray) parsed else JSONArray()
        } catch (_: Exception) {
            JSONArray()
        }
    }

    private fun writeJsonArray(key: String, value: JSONArray) {
        prefs.edit().putString(key, value.toString()).apply()
    }

    companion object {
        const val PREFS_NAME = "wacrm_remote_call"
        private const val KEY_API_PREFIX = "api_prefix"
        private const val KEY_AUTH_TOKEN = "auth_token"
        private const val KEY_EMPLOYEE_ID = "employee_id"
        private const val KEY_EMPLOYEE_NAME = "employee_name"
        private const val KEY_CONSENT = "consent"
        private const val KEY_CONSENT_VERSION = "consent_version"
        private const val KEY_OFFICE_SIM = "office_sim_json"
        private const val KEY_DEVICE_ID = "device_id"
        private const val KEY_REGISTERED = "registered"
        private const val KEY_POLLING_ENABLED = "polling_enabled"
        private const val KEY_CACHED_FCM_TOKEN = "cached_fcm_token"
        private const val KEY_FALLBACK_DEVICE_ID = "fallback_device_id"
        private const val KEY_PENDING_REQUESTS = "pending_requests"
        private const val KEY_CLAIMED_REQUESTS = "claimed_requests"
        private const val KEY_CANCELLED_REQUESTS = "cancelled_requests"
        private const val KEY_ENDED_REQUESTS = "end_requests_claimed"
        private const val KEY_PENDING_LAUNCH_IDS = "pending_launch_ids"
        private const val KEY_PENDING_DEVICE_CALL_EVENTS = "pending_device_call_events"
        private const val KEY_MANAGED_DEVICE_CALL = "managed_device_call"
        private const val DEDUPE_RETENTION_MS = 24 * 60 * 60 * 1000L
        private const val DEVICE_CALL_EVENT_RETENTION_MS = 24 * 60 * 60 * 1000L
        private const val MAX_PENDING_DEVICE_CALL_EVENTS = 120
    }
}

internal fun jsonObjectToMap(json: JSONObject): MutableMap<String, Any?> {
    val map = mutableMapOf<String, Any?>()
    val keys = json.keys()
    while (keys.hasNext()) {
        val key = keys.next()
        val value = json.opt(key)
        map[key] = when (value) {
            null, JSONObject.NULL -> null
            is JSONObject -> jsonObjectToMap(value)
            is JSONArray -> jsonArrayToList(value)
            else -> value
        }
    }
    return map
}

private fun jsonArrayToList(array: JSONArray): List<Any?> {
    val list = mutableListOf<Any?>()
    for (i in 0 until array.length()) {
        val value = array.opt(i)
        list.add(
            when (value) {
                null, JSONObject.NULL -> null
                is JSONObject -> jsonObjectToMap(value)
                is JSONArray -> jsonArrayToList(value)
                else -> value
            },
        )
    }
    return list
}

internal fun jsonObjectFromMap(map: Map<String, Any?>): JSONObject {
    val json = JSONObject()
    map.forEach { (key, value) ->
        if (value != null) json.put(key, value)
    }
    return json
}
