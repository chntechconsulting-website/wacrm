import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../../features/auth/models/user_model.dart';
import '../constants/api_endpoints.dart';
import '../network/api_client.dart';
import '../network/api_exceptions.dart';
import '../network/token_storage.dart';
import 'mobile_sim_call_service.dart';
import 'office_sim_service.dart';
import 'recording_upload_service.dart';

enum RemoteCallConsent { none, granted, declined }

/// Outcome of finalizing a native remote-call result with the backend.
class RemoteCallResultOutcome {
  final bool synced;
  final bool alreadyFinalized;
  final int? callLogId;
  final int durationSeconds;
  final String? contactName;
  final bool recordingQueued;
  final String? message;

  const RemoteCallResultOutcome({
    required this.synced,
    this.alreadyFinalized = false,
    this.callLogId,
    this.durationSeconds = 0,
    this.contactName,
    this.recordingQueued = false,
    this.message,
  });
}

class _PreflightFailure {
  final String code;
  final String message;

  const _PreflightFailure(this.code, this.message);
}

class _PreflightResult {
  final SimAccount? sim;
  final OfficeSimMapping? mapping;
  final _PreflightFailure? failure;

  const _PreflightResult.success(this.sim, this.mapping) : failure = null;
  const _PreflightResult.failure(this.failure)
      : sim = null,
        mapping = null;
}

class _ResultSendOutcome {
  final bool ok;
  final bool retryable;
  final int? statusCode;
  final String? message;
  final Map<String, dynamic>? response;
  final Map<String, dynamic>? request;

  const _ResultSendOutcome({
    required this.ok,
    this.retryable = false,
    this.statusCode,
    this.message,
    this.response,
    this.request,
  });
}

/// Coordinates Web CRM -> Mobile SIM call requests on the Android device.
///
/// Foreground calls are authorized and dialled through the existing native
/// `MobileSimCallManager` using the registered Office SIM only. Background or
/// locked requests are handled natively with a Tap-to-Call notification and
/// confirmed here after the employee taps it. Only Android-confirmed outcomes
/// are reported; the service never simulates a connected state.
class MobileRemoteCallService extends ChangeNotifier {
  MobileRemoteCallService._();

  static final MobileRemoteCallService instance = MobileRemoteCallService._();

  static const MethodChannel _channel = MethodChannel(
    'com.wacrm.mobile/remote_call',
  );
  static const String _consentKeyPrefix = 'wacrm_remote_call_consent_v1_';
  static const String _deviceIdKeyPrefix = 'wacrm_remote_device_id_v1_';
  static const String _registeredKeyPrefix = 'wacrm_remote_registered_v1_';
  static const String _pendingResultsKeyPrefix =
      'wacrm_remote_pending_results_v1_';
  static const String _consentVersion = 'v1';
  static const Duration _fcmHeartbeatInterval = Duration(seconds: 30);
  static const Duration _pollingHeartbeatInterval = Duration(seconds: 5);

  UserModel? _user;
  String? _userId;
  String? _deviceId;
  RemoteCallConsent _consent = RemoteCallConsent.none;
  bool _registered = false;
  bool _busy = false;
  bool _nativeHandlerInstalled = false;
  bool _listenerReady = false;
  bool _authInvalid = false;

  MobileSimPermissionStatus? _permissions;
  Map<String, dynamic>? _deviceInfo;
  OfficeSimMapping? _officeSimMapping;
  Map<String, dynamic>? _lastDevice;
  Map<String, dynamic>? _activeRequest;

  String? _lastError;
  String? _statusMessage;
  Timer? _heartbeatTimer;
  Duration? _activeHeartbeatInterval;
  bool _heartbeatInFlight = false;
  bool _processingPending = false;
  bool? _lastSyncedPollingEnabled;

  final Set<String> _handledRequestIds = <String>{};
  final Set<String> _cancelledRequestIds = <String>{};
  final Set<String> _inflightRequestIds = <String>{};
  final Set<String> _handledEndRequestIds = <String>{};
  final Set<String> _handledAnswerRequestSessionIds = <String>{};

  // ------------------------------------------------------------------
  // Public getters (settings / status UI)
  // ------------------------------------------------------------------

  bool get isSupported => !kIsWeb && Platform.isAndroid;
  bool get isBusy => _busy;
  bool get isAttached => _user != null;
  String? get boundUserId => _userId;
  String? get deviceId => _deviceId;
  RemoteCallConsent get consent => _consent;
  bool get consentGranted => _consent == RemoteCallConsent.granted;
  bool get isRegistered => _registered;
  bool get isEnabled => consentGranted && _registered;
  bool get authInvalid => _authInvalid;
  String? get lastError => _lastError;
  String? get statusMessage => _statusMessage;
  Map<String, dynamic>? get lastDevice => _lastDevice;
  Map<String, dynamic>? get activeRequest => _activeRequest;
  OfficeSimMapping? get officeSimMapping => _officeSimMapping;
  MobileSimPermissionStatus? get permissions => _permissions;

  bool get fcmAvailable => _deviceInfo?['fcmAvailable'] == true;
  bool get tokenPresent =>
      _deviceInfo?['cachedFcmTokenPresent'] == true ||
      ((_deviceInfo?['fcmTokenPresent'] ?? false) == true);
  bool get backgroundPollingSupported =>
      isSupported && _deviceInfo?['backgroundPollingAvailable'] == true;
  bool get backgroundPollingActive =>
      backgroundPollingSupported && _deviceInfo?['backgroundPollingActive'] == true;
  bool get _fcmDeliveryReady {
    final device = _lastDevice;
    if (device == null) return false;
    return device['fcm_registered'] == true &&
        device['push_enabled'] == true &&
        device['push_configured'] == true;
  }

  /// True when this registered device relies on the tokenless polling
  /// fallback instead of usable Firebase Cloud Messaging delivery.
  bool get pollingDeliveryMode => _desiredPollingServiceEnabled;

  bool get _desiredPollingServiceEnabled {
    if (!backgroundPollingSupported || !_registered || _authInvalid) return false;
    if (_consent != RemoteCallConsent.granted) return false;
    final device = _lastDevice;
    if (device == null) return !tokenPresent;
    return device['background_polling'] == true && !_fcmDeliveryReady;
  }

  bool get notificationsEnabled => _permissions?.postNotifications == true;
  bool get batteryOptimizationIgnored =>
      _deviceInfo?['batteryOptimizationIgnored'] != false;
  bool get canEndCall =>
      _deviceInfo?['canEndCall'] == true &&
      _permissions?.answerPhoneCalls == true;
  bool get canAnswerCall =>
      _deviceInfo?['canAnswerCall'] == true &&
      _permissions?.answerPhoneCalls == true;
  bool get callActive => _deviceInfo?['callActive'] == true;
  String get callState =>
      (_deviceInfo?['callState'] ?? 'UNKNOWN').toString().toUpperCase();
  String get deviceName =>
      (_deviceInfo?['deviceName'] ?? _user?.name ?? 'Android device').toString();
  String get manufacturer => (_deviceInfo?['manufacturer'] ?? '').toString();
  String get model => (_deviceInfo?['model'] ?? '').toString();
  String get osVersion => (_deviceInfo?['osVersion'] ?? '').toString();
  String get appVersion => (_deviceInfo?['appVersion'] ?? '').toString();
  bool get permissionReady => _permissions?.hasRemoteRequired == true;

  // ------------------------------------------------------------------
  // Lifecycle: attach / resume / pause / detach
  // ------------------------------------------------------------------

  Future<RemoteCallConsent> attach(UserModel user) async {
    _installNativeHandler();
    _user = user;
    _userId = user.id.toString();
    _authInvalid = false;
    _handledRequestIds.clear();
    _cancelledRequestIds.clear();
    _inflightRequestIds.clear();
    _handledEndRequestIds.clear();
    _handledAnswerRequestSessionIds.clear();
    await _loadLocalState();
    await _setListenerReady(true);
    notifyListeners();
    return _consent;
  }

  Future<void> detach() async {
    _stopHeartbeatTimer();
    if (_nativeHandlerInstalled) {
      _nativeHandlerInstalled = false;
      try {
        _channel.setMethodCallHandler(null);
      } catch (_) {}
    }
    await _setListenerReady(false);
  }

  Future<void> resume() async {
    if (!isSupported) return;
    if (_user == null || _userId == null) return;
    await _setListenerReady(true);
    if (_consent != RemoteCallConsent.granted) {
      notifyListeners();
      return;
    }
    if (_authInvalid) return;
    try {
      await _refreshDeviceInfo();
      await _refreshOfficeSimMapping();
      await syncNativeConfig();
      if (!_registered) {
        await _ensureRegistered();
      }
      await _flushPendingDeviceCallEvents();
      await _flushPendingResults();
      if (_registered) {
        await heartbeatNow();
      }
      await _drainPendingLaunches();
      await _drainNativePendingRequests();
      _startHeartbeatTimer();
    } catch (error) {
      debugPrint('[RemoteCall] resume failed: $error');
    }
    notifyListeners();
  }

  Future<void> pause() async {
    _stopHeartbeatTimer();
    await _setListenerReady(false);
  }

  Future<void> refreshForSettings() async {
    if (!isSupported) {
      notifyListeners();
      return;
    }
    await _refreshDeviceInfo();
    await _refreshOfficeSimMapping();
    if (_user != null) {
      await syncNativeConfig();
    }
    if (_registered && consentGranted && !_authInvalid) {
      await _flushPendingDeviceCallEvents();
      await _flushPendingResults();
      await heartbeatNow(processPending: false);
    }
    await _refreshDeviceInfo();
    notifyListeners();
  }

  // ------------------------------------------------------------------
  // Consent / enable / disable / logout
  // ------------------------------------------------------------------

  Future<void> declineConsent() async {
    if (_userId == null) return;
    await _saveConsent(RemoteCallConsent.declined);
    await _setListenerReady(true);
    notifyListeners();
  }

  Future<bool> enableRemoteCalling() async {
    if (!isSupported) {
      _lastError = 'Remote calling is available on the Android app only.';
      notifyListeners();
      return false;
    }
    final user = _user;
    final userId = _userId;
    if (user == null || userId == null) {
      _lastError = 'Sign in to enable remote calling.';
      notifyListeners();
      return false;
    }
    if (_busy) return false;
    _busy = true;
    _lastError = null;
    _authInvalid = false;
    _statusMessage = 'Recording your consent...';
    notifyListeners();
    try {
      await _saveConsent(RemoteCallConsent.granted);
      _statusMessage = 'Requesting Android permissions...';
      notifyListeners();
      await _requestPermissionsSequential();
      await _refreshDeviceInfo();
      final missing = _permissions?.missingRemoteRequired ?? const <String>[];
      if (_permissions?.hasRemoteRequired != true) {
        _lastError =
            'Required Android permissions were not granted: ${missing.join(', ')}. '
            'Allow them in Android settings and try again.';
        _statusMessage = null;
        return false;
      }
      await _refreshOfficeSimMapping();
      final token = await _fetchFcmToken();
      final hasToken = token != null && token.isNotEmpty;
      if (!hasToken && !backgroundPollingSupported) {
        _lastError = _fcmUnavailableMessage;
        _statusMessage = null;
        return false;
      }
      _statusMessage = hasToken
          ? 'Registering this device...'
          : 'Registering for background polling...';
      notifyListeners();
      final ok = await _registerDevice(token: hasToken ? token : null);
      if (!ok) {
        return false;
      }
      await syncNativeConfig(registered: true);
      await syncNativeConfig();
      _statusMessage = pollingDeliveryMode
          ? 'Remote calling is enabled using background polling. Keep the '
                'WACRM notification visible and allow background activity.'
          : 'Remote calling is enabled on this device.';
      _startHeartbeatTimer();
      await _flushPendingDeviceCallEvents();
      await _flushPendingResults();
      await heartbeatNow(processPending: false);
      await _drainPendingLaunches();
      return true;
    } catch (error) {
      _lastError = _describeError(error);
      return false;
    } finally {
      _busy = false;
      notifyListeners();
    }
  }

  /// Requests the Android permissions required for remote calling without
  /// clearing consent, then refreshes the backend device state.
  Future<void> requestRequiredPermissions() async {
    if (!isSupported) return;
    if (_busy) return;
    _busy = true;
    _lastError = null;
    notifyListeners();
    try {
      await _requestPermissionsSequential();
      if (_user != null) {
        await _refreshOfficeSimMapping();
        await syncNativeConfig();
      }
      if (_registered && consentGranted && !_authInvalid) {
        await _flushPendingDeviceCallEvents();
        await heartbeatNow(processPending: false);
      }
    } catch (error) {
      _lastError = _describeError(error);
    } finally {
      _busy = false;
      notifyListeners();
    }
  }

  /// Re-registers this device (new FCM token, permissions or Office SIM state)
  /// while keeping the employee's existing consent.
  Future<bool> reRegisterDevice() async {
    if (!isSupported || _user == null || _userId == null) return false;
    if (!consentGranted) {
      _lastError = 'Enable remote calling and grant consent first.';
      notifyListeners();
      return false;
    }
    if (_busy) return false;
    _busy = true;
    _lastError = null;
    _statusMessage = 'Refreshing device registration...';
    notifyListeners();
    try {
      await _refreshDeviceInfo();
      await _refreshOfficeSimMapping();
      final token = await _fetchFcmToken();
      final hasToken = token != null && token.isNotEmpty;
      if (!hasToken && !backgroundPollingSupported) {
        _lastError = _fcmUnavailableMessage;
        _statusMessage = null;
        return false;
      }
      final ok = await _registerDevice(token: hasToken ? token : null);
      if (!ok) return false;
      await syncNativeConfig(registered: true);
      await syncNativeConfig();
      _startHeartbeatTimer();
      await _flushPendingDeviceCallEvents();
      await _flushPendingResults();
      await heartbeatNow(processPending: false);
      _statusMessage = 'Device registration refreshed.';
      return true;
    } catch (error) {
      _lastError = _describeError(error);
      return false;
    } finally {
      _busy = false;
      notifyListeners();
    }
  }

  String get _fcmUnavailableMessage =>
      'Firebase Cloud Messaging is not available on this build or device. '
      'The app must include Firebase configuration (google-services.json) and '
      'Google Play services must be available to receive web call requests.';

  Future<void> disableRemoteCalling() async {
    if (_busy) return;
    _busy = true;
    _lastError = null;
    _statusMessage = 'Disabling remote calling...';
    notifyListeners();
    try {
      final userId = _userId;
      final currentDeviceId = _deviceId;
      if (currentDeviceId != null && _registered) {
        try {
          await ApiClient()
              .post(
                ApiEndpoints.mobileCallDeviceUnregister,
                body: {'device_id': currentDeviceId},
              )
              .timeout(const Duration(seconds: 8));
        } catch (_) {
          // Local disabling still invalidates the device configuration.
        }
      }
      if (userId != null) {
        await _clearConsent(userId);
      }
      _consent = RemoteCallConsent.none;
      await _clearLocalDeviceState(deleteFcmToken: true, clearPendingResults: true);
      _registered = false;
      await _persistRegistered(false);
      _statusMessage = 'Remote calling is disabled on this device.';
    } catch (error) {
      _lastError = _describeError(error);
    } finally {
      _busy = false;
      notifyListeners();
    }
  }

  /// Best-effort server unregister followed by local cleanup on explicit logout.
  Future<void> handleLogout() async {
    final userId = _userId;
    final currentDeviceId = _deviceId;
    _stopHeartbeatTimer();
    if (currentDeviceId != null && _registered) {
      try {
        await ApiClient()
            .post(
              ApiEndpoints.mobileCallDeviceUnregister,
              body: {'device_id': currentDeviceId},
            )
            .timeout(const Duration(seconds: 6));
      } catch (_) {
        // Logout must still complete when the server is unreachable.
      }
    }
    await _clearLocalDeviceState(
      deleteFcmToken: true,
      clearPendingResults: true,
    );
    _registered = false;
    if (userId != null) {
      await _persistRegistered(false);
      await _clearPendingResults(userId);
    }
    await _setListenerReady(false);
    _resetMemory(keepUser: false);
    notifyListeners();
  }

  /// Local-only cleanup used when the session expires (401). No API calls.
  Future<void> clearLocalSession() async {
    final userId = _userId;
    _stopHeartbeatTimer();
    await _clearLocalDeviceState(
      deleteFcmToken: true,
      clearPendingResults: true,
    );
    _registered = false;
    if (userId != null) {
      await _persistRegistered(false);
      await _clearPendingResults(userId);
    }
    await _setListenerReady(false);
    _resetMemory(keepUser: false);
    notifyListeners();
  }

  // ------------------------------------------------------------------
  // Native channel events
  // ------------------------------------------------------------------

  void _installNativeHandler() {
    if (!isSupported) return;
    if (_nativeHandlerInstalled) return;
    _nativeHandlerInstalled = true;
    _channel.setMethodCallHandler(_handleNativeMethod);
  }

  Future<dynamic> _handleNativeMethod(MethodCall call) async {
    try {
      switch (call.method) {
        case 'onRemoteCallRequest':
          if (call.arguments is Map) {
            final payload = _stringKeyedMap(call.arguments);
            if (payload != null) {
              unawaited(_processForegroundPayload(payload));
            }
          }
          break;
        case 'onRemoteCallCancel':
          final args = _stringKeyedMap(call.arguments);
          final id = (args?['request_id'] ?? '').toString().trim();
          if (id.isNotEmpty) {
            _cancelledRequestIds.add(id);
            _handledRequestIds.add(id);
            await _clearNotification(id);
          }
          break;
        case 'onRemoteCallEnd':
          final args = _stringKeyedMap(call.arguments);
          final id = (args?['request_id'] ?? '').toString().trim();
          if (id.isNotEmpty) {
            await _clearNotification(id);
          }
          break;
        case 'onRemoteCallLaunch':
          final args = _stringKeyedMap(call.arguments);
          final id = (args?['request_id'] ?? '').toString().trim();
          if (id.isNotEmpty) {
            unawaited(_handleLaunchRequestId(id));
          }
          break;
        case 'onRemoteTokenRefresh':
          final args = _stringKeyedMap(call.arguments);
          final token = (args?['token'] ?? '').toString().trim();
          if (token.isNotEmpty) {
            unawaited(_pushRefreshedToken(token));
          }
          break;
        case 'onRemotePollingStopped':
          final args = _stringKeyedMap(call.arguments);
          final code = _asInt(args?['status_code']);
          if (code == 401) {
            _authInvalid = true;
            _lastError =
                'Session expired. Sign in again to enable remote calling.';
            _stopHeartbeatTimer();
          } else if (code == 403 || code == 404) {
            await _markUnregistered();
            if (_consent == RemoteCallConsent.granted && !_authInvalid) {
              unawaited(_ensureRegistered());
            }
          }
          notifyListeners();
          break;
      }
    } catch (error) {
      debugPrint('[RemoteCall] native event failed: $error');
    }
    return null;
  }

  Future<void> _pushRefreshedToken(String token) async {
    if (!isSupported || _user == null || _userId == null) return;
    if (!_registered || _consent != RemoteCallConsent.granted || _authInvalid) {
      return;
    }
    try {
      final pushEnabled = _permissions?.postNotifications == true;
      await ApiClient().post(
        ApiEndpoints.mobileCallDeviceToken,
        body: {
          'device_id': _deviceId,
          'fcm_token': token,
          'push_enabled': pushEnabled,
        },
      );
      await _refreshDeviceInfo();
      notifyListeners();
    } on ApiException catch (error) {
      if (error.statusCode == 403 || error.statusCode == 404) {
        await _markUnregistered();
        notifyListeners();
      }
    } catch (_) {}
  }

  // ------------------------------------------------------------------
  // Device registration / heartbeat / native config
  // ------------------------------------------------------------------

  Future<void> syncNativeConfig({bool? registered}) async {
    if (!isSupported || _user == null || _userId == null) return;
    try {
      final token = await TokenStorage.getToken() ?? '';
      final mapping = _officeSimMapping ?? await OfficeSimService.cached();
      final pollingEnabled = _desiredPollingServiceEnabled;
      await _channel.invokeMethod('syncConfig', {
        'apiPrefix': ApiEndpoints.apiPrefix,
        'authToken': token,
        'employeeId': (_user?.employeeId ?? _user?.id ?? '').toString(),
        'employeeName': _user?.name ?? '',
        'consent': _consent == RemoteCallConsent.granted,
        'consentVersion': _consentVersion,
        'officeSim': mapping == null ? '' : jsonEncode(mapping.toJson()),
        'deviceId': _deviceId ?? '',
        'registered': registered ?? _registered,
        'pollingEnabled': pollingEnabled,
      });
      _lastSyncedPollingEnabled = pollingEnabled;
    } catch (_) {
      // Native channel may be unavailable during hot restart; retried on resume.
    }
  }

  Future<bool> _ensureRegistered() async {
    if (!isSupported || !consentGranted) return false;
    final token = await _fetchFcmToken();
    final hasToken = token != null && token.isNotEmpty;
    if (!hasToken && !backgroundPollingSupported) {
      _lastError = _fcmUnavailableMessage;
      return false;
    }
    final ok = await _registerDevice(token: hasToken ? token : null);
    if (ok) {
      await syncNativeConfig(registered: true);
      await syncNativeConfig();
    }
    return ok;
  }

  Future<bool> _registerDevice({String? token}) async {
    if (_userId == null || _deviceId == null) return false;
    if (!consentGranted) {
      _lastError = 'Explicit employee consent is required before registering.';
      return false;
    }
    try {
      await _refreshDeviceInfo();
      await _refreshOfficeSimMapping();
      final fcmToken = token ?? await _fetchFcmToken();
      final pushEnabled =
          fcmToken != null && fcmToken.isNotEmpty && notificationsEnabled;
      final simState = await _buildSimState(_officeSimMapping);
      final body = <String, dynamic>{
        'device_id': _deviceId,
        'device_name': deviceName,
        'manufacturer': manufacturer,
        'model': model,
        'platform': 'android',
        'os_version': osVersion,
        'app_version': appVersion,
        if (fcmToken != null && fcmToken.isNotEmpty) 'fcm_token': fcmToken,
        'push_enabled': pushEnabled,
        'consent_granted': true,
        'consent_version': _consentVersion,
        'capabilities': _buildCapabilities(),
        'permissions': _buildPermissionsPayload(),
        'call_state': callState,
        'sim_state': ?simState,
      };
      final response = await ApiClient().post(
        ApiEndpoints.mobileCallDeviceRegister,
        body: body,
      );
      if (response is Map) {
        _lastDevice = Map<String, dynamic>.from(response);
        _registered = true;
        await _persistRegistered(true);
        _lastError = null;
        notifyListeners();
        return true;
      }
      _lastError = 'The server did not register this device.';
      return false;
    } on ApiException catch (error) {
      _lastError = error.message;
      if (error.statusCode == 403 || error.statusCode == 404) {
        await _markUnregistered();
      }
      return false;
    } catch (error) {
      _lastError = _describeError(error);
      return false;
    }
  }

  Future<void> heartbeatNow({bool processPending = true}) async {
    if (!isSupported || _user == null || _userId == null) return;
    if (!_registered || _consent != RemoteCallConsent.granted) return;
    if (_authInvalid || _heartbeatInFlight) return;
    _heartbeatInFlight = true;
    try {
      await _flushPendingDeviceCallEvents();
      await _refreshDeviceInfo();
      final token = await _fetchFcmToken();
      final mapping = _officeSimMapping ?? await OfficeSimService.cached();
      final simState = await _buildSimState(mapping);
      final body = <String, dynamic>{
        'device_id': _deviceId,
        'push_enabled':
            (_permissions?.postNotifications == true) &&
            token != null &&
            token.isNotEmpty,
        if (token != null && token.isNotEmpty) 'fcm_token': token,
        'capabilities': _buildCapabilities(),
        'permissions': _buildPermissionsPayload(),
        'call_state': callState,
        'sim_state': simState,
        'app_version': appVersion,
        'device_name': deviceName,
      };
      final response = await ApiClient().post(
        ApiEndpoints.mobileCallDeviceHeartbeat,
        body: body,
      );
      if (response is Map) {
        final map = Map<String, dynamic>.from(response);
        if (map['device'] is Map) {
          _lastDevice = Map<String, dynamic>.from(map['device'] as Map);
        }
        _lastError = null;
        if (_lastSyncedPollingEnabled != _desiredPollingServiceEnabled) {
          await syncNativeConfig();
        }
        _startHeartbeatTimer();
        _activeRequest = map['active_request'] is Map
            ? Map<String, dynamic>.from(map['active_request'] as Map)
            : null;
        final activeRequest = _activeRequest;
        if (activeRequest != null) {
          await _handleActiveRequestEnd(activeRequest);
        }
        final deviceCallActions = map['device_call_actions'];
        if (_listenerReady &&
            deviceCallActions is List &&
            deviceCallActions.isNotEmpty) {
          for (final item in deviceCallActions) {
            if (item is! Map) continue;
            final action = Map<String, dynamic>.from(item);
            await _handleDeviceCallAnswerAction(action);
          }
        }
        final pending = map['pending_requests'];
        if (processPending &&
            _listenerReady &&
            pending is List &&
            pending.isNotEmpty) {
          for (final item in pending) {
            if (item is! Map) continue;
            final request = Map<String, dynamic>.from(item);
            final id = (request['request_id'] ?? '').toString().trim();
            if (id.isEmpty) continue;
            final status = (request['status'] ?? '').toString().toUpperCase();
            // Tap-to-Call fallback requires explicit employee confirmation.
            if (status == 'WAITING_CONFIRMATION') continue;
            if (_handledRequestIds.contains(id) ||
                _cancelledRequestIds.contains(id) ||
                _inflightRequestIds.contains(id)) {
              continue;
            }
            await _handleRequestFromServerSnapshot(request);
          }
        }
      }
    } on ApiException catch (error) {
      final code = error.statusCode;
      if (code == 401) {
        _authInvalid = true;
        _lastError = 'Session expired. Sign in again to enable remote calling.';
        _stopHeartbeatTimer();
      } else if (code == 403 || code == 404) {
        _lastError = error.message;
        await _markUnregistered();
        if (_consent == RemoteCallConsent.granted && !_authInvalid) {
          await _ensureRegistered();
        }
      } else if (code != null) {
        _lastError = error.message;
      }
      // Network errors (statusCode == null) are expected while offline and are
      // retried on the next heartbeat.
    } catch (error) {
      debugPrint('[RemoteCall] heartbeat failed: $error');
    } finally {
      _heartbeatInFlight = false;
      notifyListeners();
    }
  }

  /// Honors a web-requested End Call carried on the heartbeat's active request.
  ///
  /// Native TelecomManager.endCall() requires the Android permission and the
  /// actual call state; the service only forwards the request once per id and
  /// never marks the call ended locally.
  Future<void> _handleActiveRequestEnd(
    Map<String, dynamic> activeRequest,
  ) async {
    final requestId = (activeRequest['request_id'] ?? '').toString().trim();
    if (requestId.isEmpty) return;
    final endRequested =
        activeRequest['end_requested'] == true ||
        activeRequest['end_command_dispatched'] == true;
    if (!endRequested) return;
    final status = (activeRequest['status'] ?? '').toString().toUpperCase();
    if (_isTerminalStatus(status)) return;
    if (!_handledEndRequestIds.add(requestId)) return;
    try {
      final handled = await _channel.invokeMethod<bool>('endRemoteCall', {
        'requestId': requestId,
      });
      if (handled != true) {
        _handledEndRequestIds.remove(requestId);
      }
    } on MissingPluginException {
      _handledEndRequestIds.remove(requestId);
    } on PlatformException {
      _handledEndRequestIds.remove(requestId);
    } catch (_) {
      _handledEndRequestIds.remove(requestId);
    }
  }

  /// Honors a web-requested answer for a ringing incoming device-originated
  /// call returned on the heartbeat's `device_call_actions` list.
  ///
  /// Native code validates the active receiver session and Android telephony
  /// state before calling TelecomManager.acceptRingingCall(). The service only
  /// forwards the request once per session and never marks the call answered
  /// locally; the phone-state broadcast reports OFFHOOK/IN_CALL to the server.
  Future<void> _handleDeviceCallAnswerAction(
    Map<String, dynamic> action,
  ) async {
    final type = (action['action'] ?? 'ANSWER').toString().trim().toUpperCase();
    if (type != 'ANSWER') return;
    final sessionId = (action['session_id'] ?? '').toString().trim();
    if (sessionId.isEmpty) return;
    if (!_handledAnswerRequestSessionIds.add(sessionId)) return;
    try {
      final handled = await _channel.invokeMethod<bool>(
        'answerDeviceCall',
        {'sessionId': sessionId},
      );
      if (handled != true) {
        _handledAnswerRequestSessionIds.remove(sessionId);
      }
    } on MissingPluginException {
      _handledAnswerRequestSessionIds.remove(sessionId);
    } on PlatformException {
      _handledAnswerRequestSessionIds.remove(sessionId);
    } catch (_) {
      _handledAnswerRequestSessionIds.remove(sessionId);
    }
  }

  void _startHeartbeatTimer() {
    final interval = _desiredPollingServiceEnabled
        ? _pollingHeartbeatInterval
        : _fcmHeartbeatInterval;
    if (_heartbeatTimer != null && _activeHeartbeatInterval == interval) {
      return;
    }
    _heartbeatTimer?.cancel();
    _activeHeartbeatInterval = interval;
    _heartbeatTimer = Timer.periodic(interval, (_) {
      if (!_listenerReady || _user == null) return;
      unawaited(_flushPendingDeviceCallEvents());
      unawaited(_flushPendingResults());
      unawaited(heartbeatNow());
    });
  }

  void _stopHeartbeatTimer() {
    _heartbeatTimer?.cancel();
    _heartbeatTimer = null;
    _activeHeartbeatInterval = null;
  }

  Future<void> _markUnregistered() async {
    _registered = false;
    await _persistRegistered(false);
    await syncNativeConfig(registered: false);
  }

  // ------------------------------------------------------------------
  // Foreground request handling
  // ------------------------------------------------------------------

  Future<void> _processForegroundPayload(Map<String, dynamic> payload) async {
    final requestId = (payload['request_id'] ?? '').toString().trim();
    if (requestId.isEmpty) return;
    if (_handledRequestIds.contains(requestId) ||
        _cancelledRequestIds.contains(requestId)) {
      await _finishNativeRequest(requestId);
      return;
    }
    if (_isPayloadExpired(payload)) {
      _handledRequestIds.add(requestId);
      await _finishNativeRequest(requestId);
      return;
    }
    await _withRequestLock(requestId, () async {
      if (_user == null || _userId == null) return;
      if (_consent != RemoteCallConsent.granted || _authInvalid) {
        await _finishNativeRequest(requestId);
        return;
      }
      final request = await _fetchRequest(requestId);
      if (request == null) {
        // Terminal ownership/not-found errors are handled inside _fetchRequest;
        // transient network errors leave the request pending for a retry.
        return;
      }
      await _handleAuthoritativeRequest(
        request,
        deliveryId: (payload['message_id'] ?? '').toString().trim().isEmpty
            ? null
            : payload['message_id'].toString().trim(),
      );
    });
  }

  Future<void> _handleRequestFromServerSnapshot(
    Map<String, dynamic> request,
  ) async {
    final requestId = (request['request_id'] ?? '').toString().trim();
    if (requestId.isEmpty) return;
    if (_handledRequestIds.contains(requestId) ||
        _cancelledRequestIds.contains(requestId)) {
      return;
    }
    await _withRequestLock(requestId, () async {
      if (_user == null || _userId == null) return;
      if (_consent != RemoteCallConsent.granted || _authInvalid) return;
      await _handleAuthoritativeRequest(request);
    });
  }

  Future<void> _handleLaunchRequestId(String requestId) async {
    if (!isSupported || _user == null) return;
    if (_handledRequestIds.contains(requestId) ||
        _cancelledRequestIds.contains(requestId)) {
      await _clearPendingLaunch(requestId);
      await _clearNotification(requestId);
      return;
    }
    if (_consent != RemoteCallConsent.granted || _authInvalid) return;
    await _withRequestLock(requestId, () async {
      final request = await _fetchRequest(requestId);
      if (request == null) return;
      final status = (request['status'] ?? '').toString().toUpperCase();
      if (_isTerminalStatus(status)) {
        _handledRequestIds.add(requestId);
        await _finishNativeRequest(requestId);
        return;
      }
      if (_isRequestExpired(request)) {
        _handledRequestIds.add(requestId);
        await _finishNativeRequest(requestId);
        return;
      }
      // Tap-to-Call starts from WAITING_CONFIRMATION (already acknowledged by
      // the native background service), so it must skip /received.
      final skipReceived = status == 'WAITING_CONFIRMATION';
      await _handleAuthoritativeRequest(request, skipReceived: skipReceived);
    });
  }

  Future<Map<String, dynamic>?> _fetchRequest(String requestId) async {
    try {
      final response = await ApiClient().get(
        ApiEndpoints.mobileCallRequest(requestId),
      );
      if (response is Map) {
        return Map<String, dynamic>.from(response);
      }
      return null;
    } on ApiException catch (error) {
      final code = error.statusCode;
      if (code == 401) {
        _authInvalid = true;
        _lastError = 'Session expired. Sign in again to enable remote calling.';
        _stopHeartbeatTimer();
        return null;
      }
      if (code == 403 || code == 404) {
        _handledRequestIds.add(requestId);
        await _finishNativeRequest(requestId);
        return null;
      }
      // Network/5xx: transient, allow heartbeat/notification retry.
      return null;
    } catch (_) {
      return null;
    }
  }

  Future<void> _handleAuthoritativeRequest(
    Map<String, dynamic> initialRequest, {
    bool skipReceived = false,
    String? deliveryId,
  }) async {
    final requestId = (initialRequest['request_id'] ?? '').toString().trim();
    if (requestId.isEmpty) return;
    if (_handledRequestIds.contains(requestId) ||
        _cancelledRequestIds.contains(requestId)) {
      await _finishNativeRequest(requestId);
      return;
    }
    var request = Map<String, dynamic>.from(initialRequest);
    final status = (request['status'] ?? '').toString().toUpperCase();
    if (_isTerminalStatus(status)) {
      _handledRequestIds.add(requestId);
      await _finishNativeRequest(requestId);
      return;
    }
    if (status == 'WAITING_CONFIRMATION' && !skipReceived) {
      // Employee must tap the native notification; never auto-dial here and
      // never clear the notification.
      return;
    }
    if (!skipReceived &&
        status != 'SENDING' &&
        status != 'REQUEST_RECEIVED') {
      return;
    }
    if (_isRequestExpired(request)) {
      _handledRequestIds.add(requestId);
      await _finishNativeRequest(requestId);
      return;
    }

    final preflight = await _runLocalPreflight(request);
    if (preflight.failure != null) {
      final failure = preflight.failure!;
      await _reportPreDialFailure(
        requestId,
        failure.code,
        failure.message,
      );
      _handledRequestIds.add(requestId);
      await _finishNativeRequest(requestId);
      return;
    }
    if (_cancelledRequestIds.contains(requestId)) {
      await _finishNativeRequest(requestId);
      return;
    }

    var expiresInSeconds = _remainingSecondsFromServer(request);
    if (!skipReceived) {
      final receivedOutcome = await _postReceived(
        requestId,
        deliveryId: deliveryId,
      );
      if (receivedOutcome == null) {
        // Transient network failure: do not dial; leave pending for retry.
        return;
      }
      if (!receivedOutcome.accepted) {
        _handledRequestIds.add(requestId);
        await _finishNativeRequest(requestId);
        return;
      }
      if (receivedOutcome.request != null) {
        request = receivedOutcome.request!;
      }
      expiresInSeconds = receivedOutcome.expiresInSeconds;
      final updatedStatus =
          (request['status'] ?? '').toString().toUpperCase();
      if (updatedStatus == 'WAITING_CONFIRMATION') {
        // Android blocked/blocks automatic flow; wait for Tap to Call.
        return;
      }
      if (receivedOutcome.reason == 'WAITING_CONFIRMATION' ||
          !receivedOutcome.shouldDial) {
        if (_isTerminalStatus(updatedStatus) ||
            receivedOutcome.reason == 'ALREADY_DIALLING' ||
            receivedOutcome.reason == 'ALREADY_CONNECTED') {
          _handledRequestIds.add(requestId);
          await _finishNativeRequest(requestId);
        }
        return;
      }
      if (expiresInSeconds != null && expiresInSeconds <= 0) {
        _handledRequestIds.add(requestId);
        await _finishNativeRequest(requestId);
        return;
      }
    }

    if (_isRequestExpired(request) ||
        (expiresInSeconds != null && expiresInSeconds <= 0)) {
      _handledRequestIds.add(requestId);
      await _finishNativeRequest(requestId);
      return;
    }
    if (_cancelledRequestIds.contains(requestId)) {
      await _finishNativeRequest(requestId);
      return;
    }

    final sim = preflight.sim!;
    final mapping = preflight.mapping!;
    final attemptId = _newAttemptId();
    final simAccountId =
        sim.identityToken ?? _canonicalMappingAccount(mapping);
    final simSubscriptionId =
        sim.subscriptionId >= 0 ? sim.subscriptionId : null;
    final simLabel = sim.label.isNotEmpty ? sim.label : mapping.label;
    final simSlot = sim.slotIndex;
    final simPhoneNumber = (sim.phoneNumber ?? mapping.phoneNumber);

    Map<String, dynamic>? dialResponse;
    try {
      final response = await ApiClient().post(
        ApiEndpoints.mobileCallRequestStatus(requestId),
        body: {
          'device_id': _deviceId,
          'status': 'DIALLING',
          'attempt_id': attemptId,
          if (simAccountId != null && simAccountId.trim().isNotEmpty)
            'sim_account_id': simAccountId.trim(),
          'sim_subscription_id': ?simSubscriptionId,
          if (simLabel.trim().isNotEmpty) 'sim_label': simLabel.trim(),
          'sim_slot': simSlot,
          if (simPhoneNumber != null && simPhoneNumber.trim().isNotEmpty)
            'sim_phone_number': simPhoneNumber.trim(),
        },
      );
      if (response is Map) {
        dialResponse = Map<String, dynamic>.from(response);
      }
    } on ApiException catch (error) {
      if (error.statusCode == 401) {
        _authInvalid = true;
        _lastError =
            'Session expired. Sign in again to enable remote calling.';
        _handledRequestIds.add(requestId);
        await _finishNativeRequest(requestId);
        return;
      }
      if (error.statusCode == 403 || error.statusCode == 404) {
        _handledRequestIds.add(requestId);
        await _finishNativeRequest(requestId);
        return;
      }
      // Ambiguous or failed authorization: never dial. Report the failure
      // best-effort; the server will finalize or expire the request honestly.
      await _reportPreDialFailure(
        requestId,
        error.statusCode == null
            ? 'DIAL_AUTHORIZATION_FAILED'
            : 'DIAL_AUTHORIZATION_FAILED',
        error.statusCode == null
            ? 'Could not confirm dial authorization with the server. The call was not placed.'
            : 'The server did not authorize dialling: ${error.message}',
      );
      _handledRequestIds.add(requestId);
      await _finishNativeRequest(requestId);
      return;
    } catch (_) {
      await _reportPreDialFailure(
        requestId,
        'DIAL_AUTHORIZATION_FAILED',
        'Could not confirm dial authorization with the server. The call was not placed.',
      );
      _handledRequestIds.add(requestId);
      await _finishNativeRequest(requestId);
      return;
    }

    final accepted = dialResponse?['accepted'] == true;
    final shouldDial = dialResponse?['should_dial'] == true;
    final responseRequest = dialResponse?['request'] is Map
        ? Map<String, dynamic>.from(dialResponse!['request'] as Map)
        : null;
    if (responseRequest != null) {
      request = responseRequest;
    }
    final reason = (dialResponse?['reason'] ?? '').toString().toUpperCase();
    final dialExpiresIn = _asInt(dialResponse?['expires_in_seconds']);
    if (!accepted || !shouldDial) {
      // The backend records SIM/busy/terminal failures itself; just stop.
      _handledRequestIds.add(requestId);
      await _finishNativeRequest(requestId);
      return;
    }
    if (_isRequestExpired(request) ||
        (dialExpiresIn != null && dialExpiresIn <= 0)) {
      await _reportPreDialFailure(
        requestId,
        'REQUEST_EXPIRED',
        'The call request expired before the call could be placed.',
      );
      _handledRequestIds.add(requestId);
      await _finishNativeRequest(requestId);
      return;
    }
    if (_cancelledRequestIds.contains(requestId)) {
      await _reportResultPayload(requestId, {
        'device_id': _deviceId,
        'call_status': 'CANCELLED',
        'duration_seconds': 0,
        'failure_code': 'CANCELLED_ON_DEVICE',
        'failure_message': 'Call request was cancelled before dialling.',
      });
      _handledRequestIds.add(requestId);
      await _finishNativeRequest(requestId);
      return;
    }

    final phone = (request['customer_phone'] ?? '').toString();
    try {
      final callResult = await MobileSimCallService.startCall(
        phone: phone,
        callId: requestId,
        leadId: _asInt(request['lead_id']),
        contactName: (request['customer_name'] ?? request['lead_name'])
            ?.toString(),
        customerPocId: _asInt(request['customer_poc_id']),
        sim: sim,
        isRemoteCall: true,
        remoteRequestId: requestId,
        attemptId: attemptId,
        officeSimSubscriptionId: mapping.subscriptionId,
        officeSimAccountId: mapping.phoneAccountId,
        officeSimAccountComponent: mapping.phoneAccountComponent,
        officeSimSlot: mapping.simSlot,
        officeSimFingerprint: mapping.simFingerprint.trim().isEmpty
            ? null
            : mapping.simFingerprint.trim(),
        officeSimLabel: mapping.label,
        officeSimPhoneNumber: mapping.phoneNumber,
      );
      if (callResult['success'] != true) {
        await _reportPreDialFailure(
          requestId,
          'DIAL_START_FAILED',
          'The Android dialer did not start the call.',
        );
      } else {
        _statusMessage = 'Dialling through the Office SIM...';
      }
    } on PlatformException catch (error) {
      final code = error.code.trim().isEmpty
          ? 'DIAL_START_FAILED'
          : error.code.trim();
      final message = (error.message ?? '').trim().isNotEmpty
          ? error.message!.trim()
          : _messageForNativeError(code);
      await _reportPreDialFailure(requestId, code, message);
    } catch (_) {
      await _reportPreDialFailure(
        requestId,
        'DIAL_START_FAILED',
        'The call could not be started on this Android device.',
      );
    }

    _handledRequestIds.add(requestId);
    await _finishNativeRequest(requestId);
    notifyListeners();
    debugPrint(
      '[RemoteCall] request=$requestId attempt=$attemptId reason=$reason',
    );
  }

  // ------------------------------------------------------------------
  // Local preflight (permissions, Office SIM, call state, expiry)
  // ------------------------------------------------------------------

  Future<_PreflightResult> _runLocalPreflight(
    Map<String, dynamic> request,
  ) async {
    await _refreshDeviceInfo();
    final permissions = _permissions;
    if (permissions == null || !permissions.hasRemoteRequired) {
      final missing = permissions?.missingRemoteRequired ?? const [
        'Phone calling',
        'Phone state / SIM info',
        'Call log (to confirm call duration)',
        'Notifications',
      ];
      return _PreflightResult.failure(
        _PreflightFailure(
          'PERMISSION_DENIED',
          'Required Android permissions are missing: ${missing.join(', ')}. '
              'Enable them in WACRM Remote Calling settings and try again.',
        ),
      );
    }
    if (callActive || callState == 'RINGING' || callState == 'OFFHOOK') {
      return const _PreflightResult.failure(
        _PreflightFailure(
          'DEVICE_BUSY',
          'The registered Android device is already on a call. The call was not placed.',
        ),
      );
    }
    final mapping = await OfficeSimService.fetch(force: true);
    _officeSimMapping = mapping;
    if (mapping == null) {
      return const _PreflightResult.failure(
        _PreflightFailure(
          'OFFICE_SIM_NOT_CONFIGURED',
          'No Office SIM is configured for this employee. Select and verify the Office SIM in the mobile app.',
        ),
      );
    }
    if (!mapping.isVerified) {
      return const _PreflightResult.failure(
        _PreflightFailure(
          'OFFICE_SIM_UNVERIFIED',
          'The configured Office SIM requires verification on this device. Re-verify it in the mobile app.',
        ),
      );
    }
    final snapshot = request['office_sim'] is Map
        ? Map<String, dynamic>.from(request['office_sim'] as Map)
        : const <String, dynamic>{};
    final snapshotSub = _asInt(snapshot['subscription_id']);
    final snapshotAccount =
        (snapshot['phone_account_id'] ?? '').toString().trim();
    final snapshotFingerprint =
        (snapshot['sim_fingerprint'] ?? '').toString().trim();
    if (snapshotSub != null &&
        mapping.subscriptionId != null &&
        snapshotSub != mapping.subscriptionId) {
      return const _PreflightResult.failure(
        _PreflightFailure(
          'OFFICE_SIM_CHANGED',
          'The configured Office SIM changed after this call request was created. Start a new call request.',
        ),
      );
    }
    if (snapshotAccount.isNotEmpty &&
        (mapping.phoneAccountId ?? '').trim().isNotEmpty &&
        snapshotAccount != mapping.phoneAccountId!.trim()) {
      return const _PreflightResult.failure(
        _PreflightFailure(
          'OFFICE_SIM_CHANGED',
          'The configured Office SIM changed after this call request was created. Start a new call request.',
        ),
      );
    }
    if (snapshotFingerprint.isNotEmpty &&
        mapping.simFingerprint.trim().isNotEmpty &&
        snapshotFingerprint != mapping.simFingerprint.trim()) {
      return const _PreflightResult.failure(
        _PreflightFailure(
          'OFFICE_SIM_CHANGED',
          'The configured Office SIM changed after this call request was created. Start a new call request.',
        ),
      );
    }
    List<SimAccount> sims = const [];
    try {
      sims = await MobileSimCallService.getSimAccounts();
    } catch (_) {
      return const _PreflightResult.failure(
        _PreflightFailure(
          'OFFICE_SIM_UNAVAILABLE',
          'Could not read the SIM cards installed on this device.',
        ),
      );
    }
    final matched = OfficeSimService.matchSim(mapping, sims);
    if (matched == null) {
      return const _PreflightResult.failure(
        _PreflightFailure(
          'OFFICE_SIM_UNAVAILABLE',
          'The registered Office SIM is not available on this device. Insert the Office SIM and try again.',
        ),
      );
    }
    final identityOk = OfficeSimService.callMatches(
      mapping,
      subscriptionId: matched.subscriptionId >= 0
          ? matched.subscriptionId
          : null,
      simAccountId: matched.identityToken,
    );
    if (!identityOk) {
      return const _PreflightResult.failure(
        _PreflightFailure(
          'OFFICE_SIM_MISMATCH',
          'The SIM selected on the phone is not the registered Office SIM. The call was blocked and was not placed.',
        ),
      );
    }
    final storedFingerprint = mapping.simFingerprint.trim();
    final currentFingerprint = (matched.simFingerprint ?? '').trim();
    if (storedFingerprint.isNotEmpty &&
        currentFingerprint.isNotEmpty &&
        storedFingerprint != currentFingerprint) {
      return const _PreflightResult.failure(
        _PreflightFailure(
          'OFFICE_SIM_MISMATCH',
          'The installed SIM does not match the registered Office SIM fingerprint. The call was blocked and was not placed.',
        ),
      );
    }
    return _PreflightResult.success(matched, mapping);
  }

  // ------------------------------------------------------------------
  // Backend callbacks (/received, /status already sent above, /result)
  // ------------------------------------------------------------------

  Future<_ReceivedOutcome?> _postReceived(
    String requestId, {
    String? deliveryId,
  }) async {
    try {
      final response = await ApiClient().post(
        ApiEndpoints.mobileCallRequestReceived(requestId),
        body: {
          'device_id': _deviceId,
          'waiting_confirmation': false,
          if (deliveryId != null && deliveryId.trim().isNotEmpty)
            'delivery_id': deliveryId.trim(),
        },
      );
      if (response is Map) {
        final map = Map<String, dynamic>.from(response);
        return _ReceivedOutcome(
          accepted: map['accepted'] == true,
          shouldDial: map['should_dial'] == true,
          reason: (map['reason'] ?? '').toString().toUpperCase(),
          request: map['request'] is Map
              ? Map<String, dynamic>.from(map['request'] as Map)
              : null,
          expiresInSeconds: _asInt(map['expires_in_seconds']),
        );
      }
      return null;
    } on ApiException catch (error) {
      final code = error.statusCode;
      if (code == 401) {
        _authInvalid = true;
        _lastError =
            'Session expired. Sign in again to enable remote calling.';
        _stopHeartbeatTimer();
        return null;
      }
      if (code == 403 || code == 404) {
        _handledRequestIds.add(requestId);
        await _finishNativeRequest(requestId);
        return const _ReceivedOutcome(
          accepted: false,
          shouldDial: false,
          reason: 'NOT_OWNED',
        );
      }
      return null;
    } catch (_) {
      return null;
    }
  }

  Future<void> _reportPreDialFailure(
    String requestId,
    String failureCode,
    String failureMessage,
  ) async {
    await _reportResultPayload(requestId, {
      'device_id': _deviceId,
      'call_status': 'FAILED',
      'duration_seconds': 0,
      'failure_code': failureCode.trim().toUpperCase().take60,
      'failure_message': failureMessage,
    });
  }

  Future<void> _reportResultPayload(
    String requestId,
    Map<String, dynamic> payload,
  ) async {
    final outcome = await _sendCallResult(requestId, payload);
    if (!outcome.ok && outcome.retryable) {
      await _enqueuePendingResult(requestId, payload);
    }
  }

  Future<_ResultSendOutcome> _sendCallResult(
    String requestId,
    Map<String, dynamic> payload,
  ) async {
    try {
      final response = await ApiClient().post(
        ApiEndpoints.mobileCallRequestResult(requestId),
        body: payload,
      );
      final map = response is Map
          ? Map<String, dynamic>.from(response)
          : <String, dynamic>{};
      return _ResultSendOutcome(
        ok: true,
        statusCode: 200,
        response: map,
        request: map['request'] is Map
            ? Map<String, dynamic>.from(map['request'] as Map)
            : null,
        message: map['message']?.toString(),
      );
    } on ApiException catch (error) {
      final code = error.statusCode;
      final retryable =
          code == null || code == 401 || code == 408 || code == 429 || code >= 500;
      return _ResultSendOutcome(
        ok: false,
        retryable: retryable,
        statusCode: code,
        message: error.message,
      );
    } catch (error) {
      return _ResultSendOutcome(
        ok: false,
        retryable: true,
        message: _describeError(error),
      );
    }
  }

  /// Finalizes a native Android call result for a remote request.
  ///
  /// CONNECTED is only ever reported from positive exact Android call-log
  /// evidence. Native also posts this result in the background; the backend
  /// dedupes by request id / call log so this idempotent call is safe.
  Future<RemoteCallResultOutcome> handleNativeCallResult(
    MobileSimCallResult result, {
    String? employeeKey,
  }) async {
    final requestId = (result.remoteRequestId ?? '').trim();
    if (requestId.isEmpty) {
      return const RemoteCallResultOutcome(
        synced: false,
        message: 'Missing remote request id on the native call result.',
      );
    }
    if (_userId == null) {
      return const RemoteCallResultOutcome(
        synced: false,
        message: 'No signed-in user to sync the remote call result.',
      );
    }
    await _refreshDeviceInfo();
    final payload = _nativeResultPayload(result);
    final outcome = await _sendCallResult(requestId, payload);
    final contactName = (result.contactName?.trim().isNotEmpty ?? false)
        ? result.contactName!.trim()
        : result.customerPhone;

    if (!outcome.ok) {
      if (!outcome.retryable) {
        // Permanent/terminal rejection: do not keep retrying forever.
        await MobileSimCallService.clearPendingResult(result.callId);
        _handledRequestIds.add(requestId);
        await _finishNativeRequest(requestId);
        return RemoteCallResultOutcome(
          synced: false,
          contactName: contactName,
          message: outcome.message,
        );
      }
      // Transient/network failure: keep the native pending result so resume
      // retries it. Never duplicate through manual-call sync.
      return RemoteCallResultOutcome(
        synced: false,
        contactName: contactName,
        message: outcome.message,
      );
    }

    final request = outcome.request;
    final callLogId = request == null ? null : _asInt(request['call_log_id']);
    final requestDuration = request == null
        ? 0
        : (_asInt(request['duration_seconds']) ?? 0);
    final effectiveDuration = requestDuration > 0
        ? requestDuration
        : (payload['call_status'] == 'COMPLETED' ? result.durationSeconds : 0);
    var recordingQueued = false;
    if (callLogId != null && callLogId > 0 && effectiveDuration > 0) {
      final started = _parseServerTime(
            result.startedAt ??
                (request?['dialing_at'] ?? request?['created_at']),
          ) ??
          DateTime.now().toUtc().subtract(Duration(seconds: effectiveDuration));
      final ended = _parseServerTime(
            result.endedAt ?? request?['ended_at'],
          ) ??
          DateTime.now().toUtc();
      try {
        final entry = await RecordingUploadService.enqueueForCall(
          callId: callLogId,
          employeeKey: employeeKey ?? _userId ?? 'default',
          phone: result.customerPhone,
          startedAt: started,
          endedAt: ended,
          durationSeconds: effectiveDuration,
          direction: 'OUTBOUND',
          nativeReference: result.nativeCallReference,
          simAccountId: result.simIdentity ?? result.simAccountId,
          simSubscriptionId: result.simSubscriptionId,
        );
        recordingQueued = entry != null;
      } catch (error) {
        debugPrint('[RemoteCall] recording enqueue failed: $error');
      }
    }

    _handledRequestIds.add(requestId);
    _cancelledRequestIds.remove(requestId);
    await MobileSimCallService.clearPendingResult(result.callId);
    await _finishNativeRequest(requestId);
    await _removePendingResultEntry(requestId);
    _activeRequest = null;
    _statusMessage = effectiveDuration > 0
        ? 'Call saved to CRM Call Logs.'
        : 'Call ended.';
    notifyListeners();
    return RemoteCallResultOutcome(
      synced: true,
      alreadyFinalized: (outcome.response?['reason'] ?? '').toString() ==
          'ALREADY_FINALIZED',
      callLogId: callLogId,
      durationSeconds: effectiveDuration,
      contactName: contactName,
      recordingQueued: recordingQueued,
      message: outcome.message,
    );
  }

  Map<String, dynamic> _nativeResultPayload(MobileSimCallResult result) {
    final nativeStatus = result.callStatus.trim().toUpperCase();
    final accuracy = result.durationAccuracy.trim().toLowerCase();
    final duration = result.durationSeconds < 0 ? 0 : result.durationSeconds;
    final exactPositive =
        accuracy == 'exact' &&
        duration > 0 &&
        const {'COMPLETED', 'ANSWERED', 'CONNECTED'}.contains(nativeStatus);
    String outcome;
    int payloadDuration;
    String? failureCode;
    String? failureMessage;
    if (exactPositive) {
      outcome = 'COMPLETED';
      payloadDuration = duration;
    } else if (const {'COMPLETED', 'ANSWERED', 'CONNECTED'}
        .contains(nativeStatus)) {
      // Ringing/OFFHOOK/estimated duration never proves the customer answered.
      outcome = 'FAILED';
      payloadDuration = 0;
      failureCode = 'CALL_LOG_UNAVAILABLE';
      failureMessage =
          'Call ended, but Android call-log evidence was unavailable, so the '
          'connected state could not be confirmed.';
    } else if (const {'MISSED', 'REJECTED', 'NO_ANSWER', 'BUSY', 'CANCELLED'}
        .contains(nativeStatus)) {
      outcome = nativeStatus;
      payloadDuration = 0;
    } else {
      outcome = 'FAILED';
      payloadDuration = 0;
      failureCode = (result.failureCode?.trim().isNotEmpty ?? false)
          ? result.failureCode!.trim()
          : 'CALL_FAILED_ON_DEVICE';
      failureMessage = (result.failureMessage?.trim().isNotEmpty ?? false)
          ? result.failureMessage!.trim()
          : 'The call could not be completed on the device.';
    }
    final simAccount = (result.simIdentity ?? '').trim().isNotEmpty
        ? result.simIdentity!.trim()
        : (result.simAccountId ?? '').trim();
    final payload = <String, dynamic>{
      'device_id': _deviceId,
      'call_status': outcome,
      'duration_seconds': payloadDuration,
      if ((result.startedAt ?? '').trim().isNotEmpty)
        'started_at': result.startedAt,
      if (exactPositive && (result.answeredAt ?? '').trim().isNotEmpty)
        'answered_at': result.answeredAt,
      if ((result.endedAt ?? '').trim().isNotEmpty) 'ended_at': result.endedAt,
      if ((result.nativeCallReference ?? '').trim().isNotEmpty)
        'native_call_reference': result.nativeCallReference,
      if (simAccount.isNotEmpty) 'sim_account_id': simAccount,
      if (result.simSubscriptionId != null)
        'sim_subscription_id': result.simSubscriptionId,
      if ((result.simLabel ?? '').trim().isNotEmpty)
        'sim_label': result.simLabel,
      if (result.simSlot != null) 'sim_slot': result.simSlot,
      if ((result.simPhoneNumber ?? '').trim().isNotEmpty)
        'sim_phone_number': result.simPhoneNumber,
      if (failureCode != null) 'failure_code': failureCode.take60,
      'failure_message': ?failureMessage,
    };
    return payload;
  }

  // ------------------------------------------------------------------
  // Dart-persisted pending results (pre-dial failures, etc.)
  // ------------------------------------------------------------------

  Future<void> _enqueuePendingResult(
    String requestId,
    Map<String, dynamic> payload,
  ) async {
    final userId = _userId;
    if (userId == null) return;
    final entries = await _loadPendingResultEntries(userId);
    entries.removeWhere(
      (item) => (item['request_id'] ?? '').toString() == requestId,
    );
    entries.add({
      'request_id': requestId,
      'payload': payload,
      'created_at': DateTime.now().toUtc().toIso8601String(),
    });
    await _savePendingResultEntries(userId, entries);
  }

  Future<void> _flushPendingDeviceCallEvents() async {
    if (!isSupported) return;
    try {
      await _channel.invokeMethod('flushPendingDeviceCallEvents');
    } catch (_) {
      // Native channel may be unavailable during hot restart; retried on the
      // next heartbeat/resume triggers.
    }
  }

  Future<void> _flushPendingResults() async {
    final userId = _userId;
    if (userId == null || _authInvalid) return;
    final entries = await _loadPendingResultEntries(userId);
    if (entries.isEmpty) return;
    final remaining = <Map<String, dynamic>>[];
    for (final entry in entries) {
      final requestId = (entry['request_id'] ?? '').toString().trim();
      final rawPayload = entry['payload'];
      if (requestId.isEmpty || rawPayload is! Map) continue;
      final payload = Map<String, dynamic>.from(rawPayload);
      final outcome = await _sendCallResult(requestId, payload);
      if (outcome.ok) {
        continue;
      }
      if (outcome.statusCode == 401) {
        _authInvalid = true;
        remaining.add(entry);
        for (final rest in entries.skip(entries.indexOf(entry) + 1)) {
          remaining.add(rest);
        }
        break;
      }
      if (outcome.retryable) {
        remaining.add(entry);
      }
      // Non-retryable errors drop the stale entry.
    }
    await _savePendingResultEntries(userId, remaining);
  }

  Future<void> _removePendingResultEntry(String requestId) async {
    final userId = _userId;
    if (userId == null) return;
    final entries = await _loadPendingResultEntries(userId);
    if (entries.isEmpty) return;
    final before = entries.length;
    entries.removeWhere(
      (item) => (item['request_id'] ?? '').toString() == requestId,
    );
    if (entries.length != before) {
      await _savePendingResultEntries(userId, entries);
    }
  }

  Future<List<Map<String, dynamic>>> _loadPendingResultEntries(
    String userId,
  ) async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final raw = prefs.getString('$_pendingResultsKeyPrefix$userId');
      if (raw == null || raw.isEmpty) return <Map<String, dynamic>>[];
      final decoded = jsonDecode(raw);
      if (decoded is! List) return <Map<String, dynamic>>[];
      return decoded
          .whereType<Map>()
          .map((item) => Map<String, dynamic>.from(item))
          .toList();
    } catch (_) {
      return <Map<String, dynamic>>[];
    }
  }

  Future<void> _savePendingResultEntries(
    String userId,
    List<Map<String, dynamic>> entries,
  ) async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final key = '$_pendingResultsKeyPrefix$userId';
      if (entries.isEmpty) {
        await prefs.remove(key);
      } else {
        await prefs.setString(key, jsonEncode(entries));
      }
    } catch (_) {}
  }

  Future<void> _clearPendingResults(String userId) async {
    await _savePendingResultEntries(userId, <Map<String, dynamic>>[]);
  }

  // ------------------------------------------------------------------
  // Native request draining
  // ------------------------------------------------------------------

  Future<void> _drainNativePendingRequests() async {
    if (!isSupported || _processingPending) return;
    _processingPending = true;
    try {
      final pending = await _channel.invokeMethod<List<dynamic>>(
        'consumePendingRequests',
      );
      if (pending == null) return;
      for (final item in pending) {
        if (item is! Map) continue;
        final payload = Map<String, dynamic>.from(item);
        await _processForegroundPayload(payload);
      }
    } catch (_) {
      // Native channel unavailable; retried on next resume.
    } finally {
      _processingPending = false;
    }
  }

  Future<void> _drainPendingLaunches() async {
    if (!isSupported) return;
    try {
      final ids = await _channel.invokeMethod<List<dynamic>>(
        'getPendingLaunchRequestIds',
      );
      if (ids == null) return;
      for (final raw in ids) {
        final id = raw.toString().trim();
        if (id.isEmpty) continue;
        await _handleLaunchRequestId(id);
      }
    } catch (_) {}
  }

  Future<void> _finishNativeRequest(String requestId) async {
    await _clearPendingLaunch(requestId);
    try {
      await _channel.invokeMethod('acknowledgeRemoteRequest', {
        'requestId': requestId,
      });
    } catch (_) {}
  }

  Future<void> _clearPendingLaunch(String requestId) async {
    try {
      await _channel.invokeMethod('clearPendingLaunchRequest', {
        'requestId': requestId,
      });
    } catch (_) {}
  }

  Future<void> _clearNotification(String requestId) async {
    try {
      await _channel.invokeMethod('clearRemoteNotification', {
        'requestId': requestId,
      });
    } catch (_) {}
  }

  // ------------------------------------------------------------------
  // Helpers: device info / permissions / FCM / prefs
  // ------------------------------------------------------------------

  Future<void> _loadLocalState() async {
    final userId = _userId;
    if (userId == null) return;
    final prefs = await SharedPreferences.getInstance();
    _consent = _parseConsent(
      prefs.getString('$_consentKeyPrefix$userId'),
    );
    _registered = prefs.getBool('$_registeredKeyPrefix$userId') ?? false;
    _deviceId = await _loadOrCreateDeviceId(userId);
    await _refreshDeviceInfo();
  }

  Future<void> _refreshDeviceInfo() async {
    if (!isSupported) return;
    try {
      final info = await _channel.invokeMethod<Map<dynamic, dynamic>>(
        'getDeviceInfo',
      );
      if (info != null) {
        _deviceInfo = Map<String, dynamic>.from(info);
      }
      final rawPermissions =
          (_deviceInfo?['permissions'] is Map)
              ? Map<dynamic, dynamic>.from(_deviceInfo!['permissions'] as Map)
              : await _channel.invokeMethod<Map<dynamic, dynamic>>(
                  'getRemotePermissionStatus',
                );
      if (rawPermissions != null) {
        _permissions = MobileSimPermissionStatus.fromMap(rawPermissions);
      }
    } catch (_) {
      // Keep last known state; channel unavailable during hot restart.
    }
  }

  Future<void> _refreshOfficeSimMapping() async {
    try {
      final mapping = await OfficeSimService.fetch(force: true);
      _officeSimMapping = mapping;
    } catch (_) {
      _officeSimMapping ??= await OfficeSimService.cached();
    }
  }

  Future<MobileSimPermissionStatus> _requestPermissionsSequential() async {
    try {
      await MobileSimCallService.requestPermissions();
    } catch (_) {}
    try {
      final result = await _channel.invokeMethod<Map<dynamic, dynamic>>(
        'requestRemotePermissions',
      );
      if (result != null) {
        _permissions = MobileSimPermissionStatus.fromMap(result);
      }
    } catch (_) {
      await _refreshDeviceInfo();
    }
    await _refreshDeviceInfo();
    return _permissions ??
        const MobileSimPermissionStatus(
          callPhone: false,
          readPhoneState: false,
          readCallLog: false,
          readPhoneNumbers: false,
          readMediaAudio: false,
        );
  }

  Future<String?> _fetchFcmToken() async {
    if (!isSupported) return null;
    try {
      final token = await _channel
          .invokeMethod<String>('fetchFcmToken')
          .timeout(const Duration(seconds: 12));
      if (token != null && token.trim().isNotEmpty) {
        return token.trim();
      }
    } catch (_) {}
    try {
      final cached = await _channel.invokeMethod<String>('getCachedFcmToken');
      if (cached != null && cached.trim().isNotEmpty) {
        return cached.trim();
      }
    } catch (_) {}
    return null;
  }

  Future<Map<String, dynamic>?> _buildSimState(
    OfficeSimMapping? mapping,
  ) async {
    if (mapping == null) {
      return const {'configured': false, 'available': false};
    }
    var available = false;
    var matched = false;
    String? installedSubscription;
    int? installedSlot;
    try {
      final sims = await MobileSimCallService.getSimAccounts();
      final sim = OfficeSimService.matchSim(mapping, sims);
      available = sim != null;
      matched = sim != null &&
          OfficeSimService.callMatches(
            mapping,
            subscriptionId: sim.subscriptionId >= 0 ? sim.subscriptionId : null,
            simAccountId: sim.identityToken,
          );
      installedSubscription = sim == null || sim.subscriptionId < 0
          ? null
          : sim.subscriptionId.toString();
      installedSlot = sim?.slotIndex;
    } catch (_) {}
    return {
      'configured': true,
      'status': mapping.status,
      'available': available,
      'matched': matched,
      'label': mapping.label,
      'subscription_id': mapping.subscriptionId,
      'sim_slot': mapping.simSlot,
      'installed_subscription_id': installedSubscription,
      'installed_slot': installedSlot,
      'fingerprint': mapping.simFingerprint,
    };
  }

  Map<String, dynamic> _buildCapabilities() {
    return {
      'can_end_call': canEndCall,
      // Older app builds advertised can_end_call for local in-app ending but
      // did not execute web-triggered end commands. The backend requires this
      // explicit flag (in addition to can_end_call) before showing/allowing
      // web End Call on this build.
      'web_end_call': true,
      'can_answer_call': canAnswerCall,
      // Explicit capability flag for builds that execute web-triggered answer
      // commands through Android TelecomManager on API 26+.
      'web_answer_call': true,
      'tap_to_call_fallback': true,
      'background_fcm': fcmAvailable,
      'background_polling': backgroundPollingSupported,
      'call_log_evidence': true,
      'platform': 'android',
      if (_deviceInfo?['sdkInt'] != null) 'sdk_int': _deviceInfo!['sdkInt'],
      if (_deviceInfo?['versionCode'] != null)
        'version_code': _deviceInfo!['versionCode'],
      if (_deviceInfo?['batteryOptimizationIgnored'] != null)
        'battery_optimization_ignored':
            _deviceInfo!['batteryOptimizationIgnored'] == true,
      if (_deviceInfo?['backgroundPollingActive'] != null)
        'polling_service_running':
            _deviceInfo!['backgroundPollingActive'] == true,
      if (_deviceInfo?['diagnostics'] is Map)
        'diagnostics': Map<String, dynamic>.from(
          _deviceInfo!['diagnostics'] as Map,
        ),
    };
  }

  Map<String, dynamic> _buildPermissionsPayload() {
    final p = _permissions;
    if (p == null) return const {};
    return {
      'callPhone': p.callPhone,
      'readPhoneState': p.readPhoneState,
      'readCallLog': p.readCallLog,
      'readPhoneNumbers': p.readPhoneNumbers,
      'readMediaAudio': p.readMediaAudio,
      'postNotifications': p.postNotifications,
      'answerPhoneCalls': p.answerPhoneCalls,
    };
  }

  Future<void> _saveConsent(RemoteCallConsent value) async {
    final userId = _userId;
    if (userId == null) return;
    _consent = value;
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString('$_consentKeyPrefix$userId', value.name);
    } catch (_) {}
  }

  Future<void> _clearConsent(String userId) async {
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.remove('$_consentKeyPrefix$userId');
    } catch (_) {}
  }

  Future<void> _persistRegistered(bool value) async {
    final userId = _userId;
    if (userId == null) return;
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setBool('$_registeredKeyPrefix$userId', value);
    } catch (_) {}
  }

  Future<String> _loadOrCreateDeviceId(String userId) async {
    final prefs = await SharedPreferences.getInstance();
    final key = '$_deviceIdKeyPrefix$userId';
    final existing = prefs.getString(key);
    if (existing != null && existing.trim().length >= 4) {
      return existing.trim();
    }
    final random = Random.secure();
    final suffix = random.nextInt(1 << 32).toRadixString(16).padLeft(8, '0');
    final id = 'and_${DateTime.now().toUtc().millisecondsSinceEpoch}_$suffix';
    await prefs.setString(key, id);
    return id;
  }

  Future<void> _setListenerReady(bool ready) async {
    _listenerReady = ready;
    if (!isSupported) return;
    try {
      await _channel.invokeMethod('setListenerReady', {'ready': ready});
    } catch (_) {}
  }

  Future<void> _clearLocalDeviceState({
    required bool deleteFcmToken,
    required bool clearPendingResults,
  }) async {
    if (!isSupported) return;
    if (deleteFcmToken) {
      try {
        await _channel
            .invokeMethod<bool>('deleteFcmToken')
            .timeout(const Duration(seconds: 8));
      } catch (_) {}
    }
    try {
      await MobileSimCallService.consumePendingResult().then((result) async {
        if (result != null && result.isRemote) {
          await MobileSimCallService.clearPendingResult(result.callId);
        }
      });
    } catch (_) {}
    try {
      await _channel.invokeMethod('clearConfig');
    } catch (_) {}
    _lastSyncedPollingEnabled = null;
    try {
      await _channel.invokeMethod('clearAllRemoteNotifications');
    } catch (_) {}
    if (clearPendingResults) {
      _activeRequest = null;
    }
  }

  void _resetMemory({required bool keepUser}) {
    _permissions = null;
    _deviceInfo = null;
    _officeSimMapping = null;
    _lastDevice = null;
    _activeRequest = null;
    _lastError = null;
    _statusMessage = null;
    _busy = false;
    _authInvalid = false;
    _handledRequestIds.clear();
    _cancelledRequestIds.clear();
    _inflightRequestIds.clear();
    _handledEndRequestIds.clear();
    _lastSyncedPollingEnabled = null;
    if (!keepUser) {
      _user = null;
      _userId = null;
      _deviceId = null;
      _consent = RemoteCallConsent.none;
    }
  }

  Future<void> openNotificationSettings() async {
    if (!isSupported) return;
    try {
      await _channel.invokeMethod<bool>('openNotificationSettings');
    } catch (_) {}
  }

  Future<void> openBatteryOptimizationSettings() async {
    if (!isSupported) return;
    try {
      await _channel.invokeMethod<bool>('openBatteryOptimizationSettings');
    } catch (_) {}
  }

  Future<void> _withRequestLock(
    String requestId,
    Future<void> Function() action,
  ) async {
    if (!_inflightRequestIds.add(requestId)) return;
    try {
      await action();
    } catch (error) {
      debugPrint('[RemoteCall] request $requestId failed: $error');
    } finally {
      _inflightRequestIds.remove(requestId);
    }
  }

  bool _isPayloadExpired(Map<String, dynamic> payload) {
    final expiresAtMs = _asInt(payload['expires_at_ms']);
    if (expiresAtMs != null) {
      return DateTime.now().toUtc().millisecondsSinceEpoch >= expiresAtMs;
    }
    final expiresIn = _asInt(payload['expires_in_seconds']);
    if (expiresIn != null) return expiresIn <= 0;
    return false;
  }

  bool _isRequestExpired(Map<String, dynamic> request) {
    final expiresAt = _parseServerTime(request['expires_at']);
    if (expiresAt == null) return false;
    return !DateTime.now().toUtc().isBefore(expiresAt);
  }

  int? _remainingSecondsFromServer(Map<String, dynamic> request) {
    final expiresAt = _parseServerTime(request['expires_at']);
    if (expiresAt == null) return null;
    return expiresAt.difference(DateTime.now().toUtc()).inSeconds;
  }

  bool _isTerminalStatus(String status) {
    return const {
      'CALL_ENDED',
      'CALL_FAILED',
      'DEVICE_OFFLINE',
      'REQUEST_EXPIRED',
      'CANCELLED',
    }.contains(status);
  }

  String _newAttemptId() {
    final random = Random.secure();
    final suffix = random.nextInt(1 << 32).toRadixString(16).padLeft(8, '0');
    return 'att_${DateTime.now().toUtc().millisecondsSinceEpoch}_$suffix';
  }

  String? _canonicalMappingAccount(OfficeSimMapping mapping) {
    final account = (mapping.phoneAccountId ?? '').trim();
    if (account.isEmpty) return null;
    final component = (mapping.phoneAccountComponent ?? '').trim();
    return component.isEmpty
        ? 'phoneAccount:$account'
        : 'phoneAccount:$component#$account';
  }

  String _messageForNativeError(String code) {
    switch (code) {
      case 'OFFICE_SIM_UNAVAILABLE':
        return 'The registered Office SIM is not available on this device. The call was not placed.';
      case 'OFFICE_SIM_MISMATCH':
        return 'The SIM selected on the phone is not the registered Office SIM. The call was blocked and was not placed.';
      case 'DEVICE_BUSY':
        return 'The registered Android device is already on a call. The call was not placed.';
      case 'PERMISSION_DENIED':
        return 'Call permission has not been granted. Enable it in Android settings and try again.';
      case 'CALL_IN_PROGRESS':
        return 'A device call is already being tracked. Finish it and try again.';
      case 'INVALID_NUMBER':
        return 'The customer phone number is invalid.';
      default:
        return 'The call could not be started on this Android device.';
    }
  }

  String _describeError(Object error) {
    if (error is ApiException) return error.message;
    if (error is PlatformException) {
      return (error.message?.trim().isNotEmpty ?? false)
          ? error.message!.trim()
          : error.code;
    }
    return error.toString();
  }

  static Map<String, dynamic>? _stringKeyedMap(Object? raw) {
    if (raw is! Map) return null;
    return raw.map((key, value) => MapEntry(key.toString(), value));
  }

  static RemoteCallConsent _parseConsent(String? raw) {
    switch ((raw ?? '').trim().toLowerCase()) {
      case 'granted':
        return RemoteCallConsent.granted;
      case 'declined':
        return RemoteCallConsent.declined;
      default:
        return RemoteCallConsent.none;
    }
  }

  static int? _asInt(Object? value) {
    if (value == null) return null;
    if (value is int) return value;
    if (value is num) return value.toInt();
    return int.tryParse(value.toString().trim());
  }

  static DateTime? _parseServerTime(Object? raw) {
    if (raw == null) return null;
    final text = raw.toString().trim();
    if (text.isEmpty) return null;
    var normalized = text;
    final hasZone =
        normalized.endsWith('Z') ||
        normalized.endsWith('z') ||
        RegExp(r'[+-]\d{2}:?\d{2}$').hasMatch(normalized);
    if (!hasZone) {
      // Backend timestamps are naive IST.
      normalized = '$normalized+05:30';
    }
    return DateTime.tryParse(normalized)?.toUtc();
  }
}

class _ReceivedOutcome {
  final bool accepted;
  final bool shouldDial;
  final String reason;
  final Map<String, dynamic>? request;
  final int? expiresInSeconds;

  const _ReceivedOutcome({
    required this.accepted,
    required this.shouldDial,
    required this.reason,
    this.request,
    this.expiresInSeconds,
  });
}

extension _Take60 on String {
  String get take60 => length <= 60 ? this : substring(0, 60);
}
