package com.wacrm.mobile

import android.content.Intent
import android.os.Bundle
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine

class MainActivity : FlutterActivity() {
    private var mobileSimCallManager: MobileSimCallManager? = null
    private var remoteCallManager: RemoteCallManager? = null
    private var mobileCallRecordingManager: MobileCallRecordingManager? = null

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        mobileSimCallManager = MobileSimCallManager(this, flutterEngine.dartExecutor.binaryMessenger)
        remoteCallManager = RemoteCallManager(this, flutterEngine.dartExecutor.binaryMessenger)
        RemoteCallRuntime.setEmitter(remoteCallManager)
        mobileCallRecordingManager =
            MobileCallRecordingManager(this, this, flutterEngine.dartExecutor.binaryMessenger)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // Cold start from "Share -> WACRM" while the app was not running.
        mobileSimCallManager?.handleShareIntent(intent)
        handleRemoteCallIntent(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        // Warm start from "Share -> WACRM" while the app is already open.
        mobileSimCallManager?.handleShareIntent(intent)
        handleRemoteCallIntent(intent)
    }

    override fun onResume() {
        super.onResume()
        RemoteCallRuntime.setForeground(true)
        RemoteCallRuntime.syncPollingService(this)
    }

    override fun onPause() {
        RemoteCallRuntime.setForeground(false)
        super.onPause()
    }

    private fun handleRemoteCallIntent(intent: Intent?) {
        val requestId = intent
            ?.getStringExtra(RemoteCallNotifications.EXTRA_REMOTE_CALL_REQUEST_ID)
            ?.trim()
            .orEmpty()
        if (requestId.isEmpty()) return
        intent?.removeExtra(RemoteCallNotifications.EXTRA_REMOTE_CALL_REQUEST_ID)
        RemoteCallRuntime.onNotificationLaunch(applicationContext, requestId)
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        val handledByRecorder =
            mobileCallRecordingManager?.onActivityResult(requestCode, resultCode, data) == true
        if (!handledByRecorder) {
            mobileSimCallManager?.onActivityResult(requestCode, resultCode, data)
        }
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        mobileSimCallManager?.onRequestPermissionsResult(requestCode, permissions, grantResults)
        remoteCallManager?.onRequestPermissionsResult(requestCode, permissions, grantResults)
    }

    override fun onDestroy() {
        RemoteCallRuntime.setListenerReady(false)
        RemoteCallRuntime.setEmitter(null)
        RemoteCallRuntime.setForeground(false)
        remoteCallManager?.dispose()
        remoteCallManager = null
        mobileCallRecordingManager?.dispose()
        mobileCallRecordingManager = null
        mobileSimCallManager?.dispose()
        mobileSimCallManager = null
        super.onDestroy()
    }
}
