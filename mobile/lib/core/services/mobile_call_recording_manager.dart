import 'dart:io';
import 'dart:math' as math;

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../../features/calls/providers/calls_provider.dart';
import '../constants/api_endpoints.dart';
import '../network/api_client.dart';
import '../network/api_exceptions.dart';
import 'mobile_recording_service.dart';
import 'office_sim_service.dart';

/// Canonical recording lifecycle shared with the backend.
enum RecordingSyncStatus {
  available,
  pendingSync,
  recordingUnavailable,
  uploadFailed,
  verificationFailed;

  static RecordingSyncStatus fromApi(String? raw) {
    switch ((raw ?? '').trim().toUpperCase()) {
      case 'AVAILABLE':
      case 'RECORDING_AVAILABLE':
      case 'SYNCED':
        return RecordingSyncStatus.available;
      case 'PENDING_SYNC':
      case 'RECORDING_PROCESSING':
      case 'PROCESSING':
      case 'PENDING':
        return RecordingSyncStatus.pendingSync;
      case 'UPLOAD_FAILED':
        return RecordingSyncStatus.uploadFailed;
      case 'VERIFICATION_FAILED':
        return RecordingSyncStatus.verificationFailed;
      default:
        return RecordingSyncStatus.recordingUnavailable;
    }
  }

  String get apiValue {
    switch (this) {
      case RecordingSyncStatus.available:
        return 'AVAILABLE';
      case RecordingSyncStatus.pendingSync:
        return 'PENDING_SYNC';
      case RecordingSyncStatus.uploadFailed:
        return 'UPLOAD_FAILED';
      case RecordingSyncStatus.verificationFailed:
        return 'VERIFICATION_FAILED';
      case RecordingSyncStatus.recordingUnavailable:
        return 'RECORDING_UNAVAILABLE';
    }
  }

  String get label {
    switch (this) {
      case RecordingSyncStatus.available:
        return 'Available';
      case RecordingSyncStatus.pendingSync:
        return 'Pending Sync';
      case RecordingSyncStatus.uploadFailed:
        return 'Upload Failed';
      case RecordingSyncStatus.verificationFailed:
        return 'Verification Failed';
      case RecordingSyncStatus.recordingUnavailable:
        return 'Recording Unavailable';
    }
  }

  bool get canRetry =>
      this == RecordingSyncStatus.uploadFailed ||
      this == RecordingSyncStatus.verificationFailed ||
      this == RecordingSyncStatus.pendingSync;
}

/// Shown wherever automatic retrieval cannot work because Google Phone keeps
/// its recordings in app-private storage. Manual sharing is the supported path.
const String googlePhoneRecordingRestrictionMessage =
    'Google Phone is the default dialer and stores call recordings in '
    'app-private storage that Android does not expose to other apps. WACRM '
    'cannot retrieve them automatically. In Google Phone, open the recorded '
    'call and use Share to send it to WACRM, or use Import recording to choose '
    'the file.';

/// Clear device-level compatibility labels requested for diagnostics.
enum RecordingCompatibilityStatus {
  automaticRecordingSupported(
    'Automatic Recording Supported',
    'AUTOMATIC_RECORDING_SUPPORTED',
  ),
  recordingDetected('Recording Detected', 'RECORDING_DETECTED'),
  uploadPending('Upload Pending', 'UPLOAD_PENDING'),
  recordingSynchronized('Recording Synchronized', 'RECORDING_SYNCHRONIZED'),
  googlePhoneStorageRestricted(
    'Google Phone Storage Restricted',
    'GOOGLE_PHONE_STORAGE_RESTRICTED',
  ),
  automaticRecordingNotSupported(
    'Automatic Recording Not Supported',
    'AUTOMATIC_RECORDING_NOT_SUPPORTED',
  );

  final String label;
  final String code;

  const RecordingCompatibilityStatus(this.label, this.code);

  static RecordingCompatibilityStatus? tryParse(String? raw) {
    final normalized = (raw ?? '').trim().toUpperCase();
    if (normalized.isEmpty) return null;
    for (final value in values) {
      if (value.code == normalized) return value;
    }
    return null;
  }
}

/// One manufacturer folder hint returned by the native capability probe.
@immutable
class RecordingFolderSuggestion {
  final String path;
  final String label;

  const RecordingFolderSuggestion({required this.path, this.label = ''});

  factory RecordingFolderSuggestion.fromMap(Map<String, dynamic> map) {
    return RecordingFolderSuggestion(
      path: (map['path'] ?? '').toString().trim(),
      label: (map['label'] ?? '').toString().trim(),
    );
  }
}

/// Runtime Android/OEM recording capability reported by the native module.
@immutable
class RecordingCapability {
  final String manufacturer;
  final String brand;
  final String model;
  final String androidVersion;
  final int androidSdk;
  final String oemFamily;
  final String? nativeDialerPackage;
  final String? defaultDialerPackage;
  final bool defaultDialerIsGooglePhone;
  final bool googlePhoneInstalled;
  final bool googlePhoneStorageRestricted;
  final String recordingCompatibilityStatus;
  final List<String> oemRecorderPackages;
  final bool callLogPermission;
  final bool audioPermission;
  final bool safSupported;
  final bool mediaStoreAccessible;
  final bool oemRecordingMayExist;
  final String oemRecordingSupport;
  final String recordingCapability;
  final bool automaticSyncSupported;
  final bool recordingsFolderConfigured;
  final String? recordingsFolderName;
  final bool manualImportSupported;
  final int mediaStoreRecordingCount;
  final int folderRecordingCount;
  final List<String> recordingFolderHints;
  final List<Map<String, dynamic>> recentMediaStoreRecordings;
  final List<Map<String, dynamic>> recentFolderRecordings;
  final List<RecordingFolderSuggestion> recordingFolderSuggestions;
  final List<String> notes;

  const RecordingCapability({
    this.manufacturer = '',
    this.brand = '',
    this.model = '',
    this.androidVersion = '',
    this.androidSdk = 0,
    this.oemFamily = 'OTHER',
    this.nativeDialerPackage,
    this.defaultDialerPackage,
    this.defaultDialerIsGooglePhone = false,
    this.googlePhoneInstalled = false,
    this.googlePhoneStorageRestricted = false,
    this.recordingCompatibilityStatus = '',
    this.oemRecorderPackages = const [],
    this.callLogPermission = false,
    this.audioPermission = false,
    this.safSupported = true,
    this.mediaStoreAccessible = false,
    this.oemRecordingMayExist = false,
    this.oemRecordingSupport = 'NO_KNOWN_OEM_RECORDING',
    this.recordingCapability = 'MANUAL_IMPORT_ONLY',
    this.automaticSyncSupported = false,
    this.recordingsFolderConfigured = false,
    this.recordingsFolderName,
    this.manualImportSupported = true,
    this.mediaStoreRecordingCount = 0,
    this.folderRecordingCount = 0,
    this.recordingFolderHints = const [],
    this.recentMediaStoreRecordings = const [],
    this.recentFolderRecordings = const [],
    this.recordingFolderSuggestions = const [],
    this.notes = const [],
  });

  factory RecordingCapability.fromMap(Map<String, dynamic> map) {
    final recents = (map['recentMediaStoreRecordings'] as List? ?? const [])
        .whereType<Map>()
        .map((item) => Map<String, dynamic>.from(item))
        .toList();
    final folderRecents = (map['recentFolderRecordings'] as List? ?? const [])
        .whereType<Map>()
        .map((item) => Map<String, dynamic>.from(item))
        .toList();
    final folderSuggestions =
        (map['recordingFolderSuggestions'] as List? ?? const [])
            .whereType<Map>()
            .map(
              (item) => RecordingFolderSuggestion.fromMap(
                Map<String, dynamic>.from(item),
              ),
            )
            .where((item) => item.path.isNotEmpty)
            .toList();
    return RecordingCapability(
      manufacturer: (map['manufacturer'] ?? '').toString(),
      brand: (map['brand'] ?? '').toString(),
      model: (map['model'] ?? '').toString(),
      androidVersion: (map['androidVersion'] ?? '').toString(),
      androidSdk: (map['androidSdk'] as num?)?.toInt() ?? 0,
      oemFamily: (map['oemFamily'] ?? 'OTHER').toString(),
      nativeDialerPackage: map['nativeDialerPackage']?.toString(),
      defaultDialerPackage:
          (map['defaultDialerPackage'] ?? map['nativeDialerPackage'])
              ?.toString(),
      defaultDialerIsGooglePhone: map['defaultDialerIsGooglePhone'] == true,
      googlePhoneInstalled: map['googlePhoneInstalled'] == true,
      googlePhoneStorageRestricted: map['googlePhoneStorageRestricted'] == true,
      recordingCompatibilityStatus: (map['recordingCompatibilityStatus'] ?? '')
          .toString(),
      oemRecorderPackages: (map['oemRecorderPackages'] as List? ?? const [])
          .map((item) => item.toString())
          .toList(),
      callLogPermission: map['callLogPermission'] == true,
      audioPermission: map['audioPermission'] == true,
      safSupported: map['safSupported'] != false,
      mediaStoreAccessible: map['mediaStoreAccessible'] == true,
      oemRecordingMayExist: map['oemRecordingMayExist'] == true,
      oemRecordingSupport: (map['oemRecordingSupport'] ?? '').toString(),
      recordingCapability: (map['recordingCapability'] ?? 'MANUAL_IMPORT_ONLY')
          .toString(),
      automaticSyncSupported: map['automaticSyncSupported'] == true,
      recordingsFolderConfigured: map['recordingsFolderConfigured'] == true,
      recordingsFolderName: map['recordingsFolderName']?.toString(),
      manualImportSupported: map['manualImportSupported'] != false,
      mediaStoreRecordingCount:
          (map['mediaStoreRecordingCount'] as num?)?.toInt() ?? 0,
      folderRecordingCount: (map['folderRecordingCount'] as num?)?.toInt() ?? 0,
      recordingFolderHints: (map['recordingFolderHints'] as List? ?? const [])
          .map((item) => item.toString())
          .toList(),
      recentMediaStoreRecordings: recents,
      recentFolderRecordings: folderRecents,
      recordingFolderSuggestions: folderSuggestions,
      notes: (map['notes'] as List? ?? const [])
          .map((item) => item.toString())
          .toList(),
    );
  }

  int get detectedRecordingCount =>
      mediaStoreRecordingCount + folderRecordingCount;

  /// Device-level compatibility, with Google Phone's private storage taking
  /// precedence over a MediaStore permission that cannot reach its recordings.
  RecordingCompatibilityStatus get compatibilityStatus {
    final nativeStatus = RecordingCompatibilityStatus.tryParse(
      recordingCompatibilityStatus,
    );
    if (googlePhoneStorageRestricted ||
        nativeStatus ==
            RecordingCompatibilityStatus.googlePhoneStorageRestricted) {
      return RecordingCompatibilityStatus.googlePhoneStorageRestricted;
    }
    if (detectedRecordingCount > 0 ||
        nativeStatus == RecordingCompatibilityStatus.recordingDetected) {
      return RecordingCompatibilityStatus.recordingDetected;
    }
    if (nativeStatus ==
        RecordingCompatibilityStatus.automaticRecordingNotSupported) {
      return RecordingCompatibilityStatus.automaticRecordingNotSupported;
    }
    if (nativeStatus ==
            RecordingCompatibilityStatus.automaticRecordingSupported ||
        automaticSyncSupported) {
      return RecordingCompatibilityStatus.automaticRecordingSupported;
    }
    return RecordingCompatibilityStatus.automaticRecordingNotSupported;
  }

  bool get hasAutomaticDiscovery =>
      automaticSyncSupported &&
      !googlePhoneStorageRestricted &&
      (recordingCapability == 'AUTOMATIC_MEDIASTORE' ||
          recordingCapability == 'AUTOMATIC_FOLDER' ||
          recordingsFolderConfigured);
}

/// A recording that passed native metadata/integrity checks.
@immutable
class ImportedCallRecording {
  final String path;
  final String name;
  final int size;
  final String mimeType;
  final int durationMs;
  final String checksum;
  final String source;
  final bool verified;
  final String? matchedBy;

  const ImportedCallRecording({
    required this.path,
    required this.name,
    required this.size,
    required this.mimeType,
    required this.durationMs,
    required this.checksum,
    required this.source,
    required this.verified,
    this.matchedBy,
  });

  factory ImportedCallRecording.fromMap(Map<String, dynamic> map) {
    return ImportedCallRecording(
      path: (map['path'] ?? '').toString(),
      name: (map['name'] ?? 'call-recording').toString(),
      size: (map['size'] as num?)?.toInt() ?? 0,
      mimeType: (map['mimeType'] ?? 'audio/*').toString(),
      durationMs: (map['durationMs'] as num?)?.toInt() ?? 0,
      checksum: (map['checksum'] ?? '').toString(),
      source: (map['source'] ?? 'SAF_IMPORT').toString(),
      verified: map['verified'] == true,
      matchedBy: map['matchedBy']?.toString(),
    );
  }

  int get durationSeconds => (durationMs / 1000).round();

  PickedRecording toPickedRecording() => PickedRecording(
    path: path,
    name: name,
    size: size,
    mimeType: mimeType,
    durationSeconds: durationSeconds > 0 ? durationSeconds : null,
  );
}

enum RecordingUploadOutcome {
  uploaded,
  duplicate,
  consentRequired,
  verificationFailed,
  uploadFailed,
}

/// Result of an explicit SAF import attempt. Cancellation is deliberately
/// separate from “no match” so backing out of the picker is silent.
class RecordingPickResult {
  final ImportedCallRecording? recording;
  final bool cancelled;

  const RecordingPickResult({this.recording, this.cancelled = false});

  static const RecordingPickResult empty = RecordingPickResult();
}

/// Result of choosing the folder where the OEM dialer stores recordings.
class RecordingFolderPickResult {
  final String? folderName;
  final bool cancelled;
  final String? error;

  const RecordingFolderPickResult({
    this.folderName,
    this.cancelled = false,
    this.error,
  });

  static const RecordingFolderPickResult empty = RecordingFolderPickResult();

  bool get selected => folderName != null && folderName!.isNotEmpty;
}

/// Separate Flutter module for Mobile SIM call recording import and sync.
///
/// This module never records audio. It only asks Android for capability data,
/// opens the user-authorised document picker, performs a strict read-only
/// MediaStore lookup for an exact call, and uploads verified files to the
/// existing CRM recording endpoint.
class MobileCallRecordingManager {
  static const MethodChannel _channel = MethodChannel(
    'wacrm/mobile_call_recording',
  );
  static final ApiClient _client = ApiClient();

  static bool get isSupported => !kIsWeb && Platform.isAndroid;

  static Future<RecordingCapability> capability() async {
    if (!isSupported) return const RecordingCapability();
    try {
      final map = await _channel.invokeMethod<Map<dynamic, dynamic>>(
        'getCapability',
      );
      if (map == null) return const RecordingCapability();
      return RecordingCapability.fromMap(Map<String, dynamic>.from(map));
    } on PlatformException {
      return const RecordingCapability();
    } on MissingPluginException {
      return const RecordingCapability();
    }
  }

  /// Opens SAF. The employee explicitly chooses a file; persistent read access
  /// is requested but a verified cache copy is used for the upload.
  static Future<RecordingPickResult> pickRecordingFile() async {
    if (!isSupported) return RecordingPickResult.empty;
    final map = await _channel.invokeMethod<Map<dynamic, dynamic>>(
      'pickRecordingFile',
    );
    if (map == null) return RecordingPickResult.empty;
    final decoded = Map<String, dynamic>.from(map);
    if (decoded['cancelled'] == true) {
      return const RecordingPickResult(cancelled: true);
    }
    if (decoded['path'] == null) return RecordingPickResult.empty;
    return RecordingPickResult(
      recording: ImportedCallRecording.fromMap(decoded),
    );
  }

  /// Lets the employee choose the OEM recorder folder once. The native side
  /// keeps persistent read access, so later calls are matched automatically even
  /// when Android does not index that folder in MediaStore.
  static Future<RecordingFolderPickResult> pickRecordingsFolder() async {
    if (!isSupported) return RecordingFolderPickResult.empty;
    try {
      final map = await _channel.invokeMethod<Map<dynamic, dynamic>>(
        'pickRecordingsFolder',
      );
      if (map == null) return RecordingFolderPickResult.empty;
      final decoded = Map<String, dynamic>.from(map);
      if (decoded['cancelled'] == true) {
        return const RecordingFolderPickResult(cancelled: true);
      }
      final name = (decoded['folderName'] ?? '').toString().trim();
      return RecordingFolderPickResult(
        folderName: name.isEmpty ? 'Selected folder' : name,
      );
    } on PlatformException catch (error) {
      return RecordingFolderPickResult(
        error: (error.message ?? '').trim().isEmpty
            ? 'Android did not grant access to that folder.'
            : error.message,
      );
    } on MissingPluginException {
      return const RecordingFolderPickResult(
        error: 'Folder access is not available on this device.',
      );
    }
  }

  static Future<bool> clearRecordingsFolder() async {
    if (!isSupported) return false;
    try {
      return await _channel.invokeMethod<bool>('clearRecordingsFolder') ??
          false;
    } on PlatformException {
      return false;
    } on MissingPluginException {
      return false;
    }
  }

  /// Strict automatic lookup. Returns null unless exactly one file matches the
  /// call by phone, direction-independent duration and time window.
  static Future<ImportedCallRecording?> findRecordingForCall({
    required String phone,
    required DateTime startedAt,
    DateTime? endedAt,
    required int durationSeconds,
  }) async {
    if (!isSupported || durationSeconds <= 0) return null;
    try {
      final map = await _channel.invokeMethod<Map<dynamic, dynamic>>(
        'findRecordingForCall',
        {
          'phone': phone,
          'startedAtMillis': startedAt.toUtc().millisecondsSinceEpoch,
          'endedAtMillis': endedAt?.toUtc().millisecondsSinceEpoch,
          'durationSeconds': durationSeconds,
        },
      );
      if (map == null || map.isEmpty) return null;
      return ImportedCallRecording.fromMap(Map<String, dynamic>.from(map));
    } on PlatformException {
      return null;
    } on MissingPluginException {
      return null;
    }
  }

  /// Mirrors the backend's duration check so a valid OEM file is not rejected
  /// by the app first. A dialer may include ring time in the recording, which
  /// is why short calls get a 20-second tolerance.
  static bool recordingDurationMatches({
    required int recordingSeconds,
    required int callSeconds,
  }) {
    if (callSeconds <= 0 || recordingSeconds <= 0) return true;
    final tolerance = math.max(20, (callSeconds * 0.30).round());
    return (recordingSeconds - callSeconds).abs() <= tolerance;
  }

  /// Uploads a verified file and mirrors the resulting status to the backend.
  static Future<RecordingUploadOutcome> upload({
    required int callId,
    required ImportedCallRecording recording,
    required bool consent,
    required int callDurationSeconds,
    String? simAccountId,
    int? simSubscriptionId,
    bool enforceSimIdentity = true,
  }) async {
    if (!consent) {
      await reportStatus(
        callId: callId,
        status: RecordingSyncStatus.pendingSync,
        detail: 'Awaiting employee consent for device recording import.',
      );
      return RecordingUploadOutcome.consentRequired;
    }

    // The recording must belong to the registered Office SIM. This mirrors the
    // native call gate and the backend check; personal-SIM audio never leaves
    // the device.
    final mapping = await OfficeSimService.fetch();
    if (enforceSimIdentity && mapping != null) {
      if (!mapping.isVerified ||
          !OfficeSimService.callMatches(
            mapping,
            subscriptionId: simSubscriptionId,
            simAccountId: simAccountId,
          )) {
        await reportStatus(
          callId: callId,
          status: RecordingSyncStatus.verificationFailed,
          detail:
              'The recording cannot be linked because the call does not '
              'belong to the verified Office SIM.',
        );
        return RecordingUploadOutcome.verificationFailed;
      }
    }

    if (!recording.verified || recording.durationMs <= 0) {
      await reportStatus(
        callId: callId,
        status: RecordingSyncStatus.verificationFailed,
        detail: 'Recording metadata could not be verified on the device.',
      );
      return RecordingUploadOutcome.verificationFailed;
    }
    final recordingFile = File(recording.path);
    if (!recordingFile.existsSync() || recordingFile.lengthSync() <= 0) {
      await reportStatus(
        callId: callId,
        status: RecordingSyncStatus.uploadFailed,
        detail: 'The imported recording file is no longer available.',
      );
      return RecordingUploadOutcome.uploadFailed;
    }
    if (!recordingDurationMatches(
      recordingSeconds: recording.durationSeconds,
      callSeconds: callDurationSeconds,
    )) {
      await reportStatus(
        callId: callId,
        status: RecordingSyncStatus.verificationFailed,
        detail:
            'Recording duration ${recording.durationSeconds}s does not match '
            'call duration ${callDurationSeconds}s.',
      );
      return RecordingUploadOutcome.verificationFailed;
    }
    try {
      await _client.postMultipart(
        ApiEndpoints.ivrCallRecording(callId),
        file: File(recording.path),
        fields: {
          'source': 'DEVICE',
          'consent': 'true',
          'duration_seconds': '${recording.durationSeconds}',
          'checksum': recording.checksum,
        },
      );
      await reportStatus(
        callId: callId,
        status: RecordingSyncStatus.available,
        detail: 'Device recording verified and uploaded.',
      );
      return RecordingUploadOutcome.uploaded;
    } on ApiException catch (error) {
      final status = (error.statusCode ?? 0) == 422
          ? RecordingSyncStatus.verificationFailed
          : RecordingSyncStatus.uploadFailed;
      await reportStatus(callId: callId, status: status, detail: error.message);
      return status == RecordingSyncStatus.verificationFailed
          ? RecordingUploadOutcome.verificationFailed
          : RecordingUploadOutcome.uploadFailed;
    } catch (error) {
      await reportStatus(
        callId: callId,
        status: RecordingSyncStatus.uploadFailed,
        detail: error.toString(),
      );
      return RecordingUploadOutcome.uploadFailed;
    }
  }

  static Future<void> reportStatus({
    required int callId,
    required RecordingSyncStatus status,
    String? detail,
  }) async {
    try {
      await _channel.invokeMethod<bool>('setUploadStatus', {
        'callId': '$callId',
        'status': status.apiValue,
        'detail': detail ?? '',
      });
    } catch (_) {
      // Local diagnostics are best-effort.
    }
    try {
      if (status != RecordingSyncStatus.available) {
        await _client.post(
          ApiEndpoints.ivrCallRecordingStatus(callId),
          body: {'status': status.apiValue, 'detail': detail},
        );
      }
    } catch (_) {
      // The call log still reflects the last known backend status.
    }
  }

  static Future<Map<String, dynamic>?> lastUploadStatus(int callId) async {
    if (!isSupported) return null;
    try {
      final map = await _channel.invokeMethod<Map<dynamic, dynamic>>(
        'getUploadStatus',
        {'callId': '$callId'},
      );
      return map == null ? null : Map<String, dynamic>.from(map);
    } catch (_) {
      return null;
    }
  }

  /// Applies the same consent check to every automatic history sync.
  static Future<bool> automaticSyncAllowed(String employeeKey) =>
      RecordingConsentService.hasConsent(employeeKey);

  /// Refreshes call logs after an upload changed recording availability.
  static Future<void> refresh(CallsProvider provider) =>
      provider.fetchCalls(showLoading: false);
}

/// Explicit, revocable recording-import disclosure. Stored per employee; no
/// device recording is read or uploaded until this is accepted.
class RecordingConsentService {
  static const String _consentKey = 'wacrm_recording_consent';
  static const String disclosureText =
      'WACRM does not record calls. It can import a recording that your '
      'phone\'s dialer or recorder has already created, and attach it to the '
      'matching CRM call log. By continuing you confirm that you are '
      'authorised to store and share this recording, and that all parties '
      'have been informed as required by your organisation and local law. '
      'You can revoke this permission at any time.';

  static Future<bool> hasConsent(String employeeKey) async {
    final prefs = await SharedPreferences.getInstance();
    return prefs.getBool(_key(employeeKey)) ?? false;
  }

  static Future<DateTime?> consentAt(String employeeKey) async {
    final prefs = await SharedPreferences.getInstance();
    final ms = prefs.getInt('${_key(employeeKey)}_at');
    return ms == null
        ? null
        : DateTime.fromMillisecondsSinceEpoch(ms, isUtc: true);
  }

  static Future<void> grant(String employeeKey) async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setBool(_key(employeeKey), true);
    await prefs.setInt(
      '${_key(employeeKey)}_at',
      DateTime.now().toUtc().millisecondsSinceEpoch,
    );
  }

  static Future<void> revoke(String employeeKey) async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.remove(_key(employeeKey));
    await prefs.remove('${_key(employeeKey)}_at');
  }

  /// Shows the disclosure once. Returns true when consent is available.
  static Future<bool> ensureConsent(
    BuildContext context, {
    required String employeeKey,
  }) async {
    if (await hasConsent(employeeKey)) return true;
    if (!context.mounted) return false;
    final accepted = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text(
          'Recording import consent',
          style: TextStyle(fontWeight: FontWeight.w700),
        ),
        content: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Text(
                'Please read before importing a Mobile SIM recording.',
                style: TextStyle(fontWeight: FontWeight.w600),
              ),
              const SizedBox(height: 10),
              const Text(
                disclosureText,
                style: TextStyle(fontSize: 13, height: 1.45),
              ),
              const SizedBox(height: 12),
              const Text(
                'No Accessibility API, hidden microphone, root or security '
                'bypass is used. Files are read only through Android\'s system '
                'picker or media access that you authorise.',
                style: TextStyle(fontSize: 12, height: 1.4),
              ),
            ],
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: const Text('Not now'),
          ),
          ElevatedButton(
            onPressed: () => Navigator.pop(ctx, true),
            child: const Text('I agree'),
          ),
        ],
      ),
    );
    if (accepted == true) {
      await grant(employeeKey);
      return true;
    }
    return false;
  }

  static String _key(String employeeKey) {
    final scope = employeeKey.trim().isEmpty ? 'default' : employeeKey.trim();
    return '${_consentKey}_$scope';
  }
}

/// Diagnostics for the employee-facing capability sheet.
extension RecordingCapabilitySummary on RecordingCapability {
  String get platformLabel => [
    manufacturer.trim(),
    model.trim(),
  ].where((part) => part.isNotEmpty).join(' ');

  String get dialerLabel {
    final package = (defaultDialerPackage ?? nativeDialerPackage ?? '').trim();
    if (package.isEmpty) return 'Not reported';
    return defaultDialerIsGooglePhone ? '$package (Google Phone)' : package;
  }

  String get automaticSyncLabel {
    if (googlePhoneStorageRestricted) {
      return 'Google Phone Storage Restricted — automatic retrieval is not '
          'possible for Google Phone recordings';
    }
    if (recordingCapability == 'AUTOMATIC_FOLDER') {
      return 'Automatic scan of ${recordingsFolderName ?? 'selected folder'}';
    }
    if (automaticSyncSupported) {
      return 'Automatic MediaStore discovery available';
    }
    return 'Manual import only (no audio access or folder selected)';
  }

  String get oemSupportLabel {
    if (googlePhoneStorageRestricted) {
      return 'Google Phone (app-private recording storage; no public export API)';
    }
    switch (oemRecordingSupport) {
      case 'GOOGLE_PHONE_PRIVATE_STORAGE':
        return 'Google Phone (app-private recording storage)';
      case 'OEM_DIALER_RECORDING_MAY_EXIST_NO_PUBLIC_API':
        return 'OEM dialer may offer call recording (no public Android API)';
      case 'NO_KNOWN_OEM_RECORDING':
        return 'No known OEM recording capability detected';
      default:
        return 'Recording support not verified on this device';
    }
  }
}
