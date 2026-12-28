import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:mobile/core/services/mobile_call_recording_manager.dart';
import 'package:mobile/features/calls/models/call_log_model.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('Recording status mapping', () {
    test('maps legacy and canonical backend values', () {
      expect(
        RecordingSyncStatus.fromApi('RECORDING_AVAILABLE'),
        RecordingSyncStatus.available,
      );
      expect(
        RecordingSyncStatus.fromApi('RECORDING_PROCESSING'),
        RecordingSyncStatus.pendingSync,
      );
      expect(
        RecordingSyncStatus.fromApi('PENDING_SYNC'),
        RecordingSyncStatus.pendingSync,
      );
      expect(
        RecordingSyncStatus.fromApi('UPLOAD_FAILED'),
        RecordingSyncStatus.uploadFailed,
      );
      expect(
        RecordingSyncStatus.fromApi('VERIFICATION_FAILED'),
        RecordingSyncStatus.verificationFailed,
      );
      expect(
        RecordingSyncStatus.fromApi('WHATEVER'),
        RecordingSyncStatus.recordingUnavailable,
      );
    });

    test('exposes API values and retry flags', () {
      expect(RecordingSyncStatus.available.apiValue, 'AVAILABLE');
      expect(RecordingSyncStatus.pendingSync.label, 'Pending Sync');
      expect(RecordingSyncStatus.uploadFailed.canRetry, isTrue);
      expect(RecordingSyncStatus.recordingUnavailable.canRetry, isFalse);
    });

    test('exposes the required compatibility labels', () {
      expect(
        RecordingCompatibilityStatus.automaticRecordingSupported.label,
        'Automatic Recording Supported',
      );
      expect(
        RecordingCompatibilityStatus.recordingDetected.label,
        'Recording Detected',
      );
      expect(
        RecordingCompatibilityStatus.uploadPending.label,
        'Upload Pending',
      );
      expect(
        RecordingCompatibilityStatus.recordingSynchronized.label,
        'Recording Synchronized',
      );
      expect(
        RecordingCompatibilityStatus.googlePhoneStorageRestricted.label,
        'Google Phone Storage Restricted',
      );
      expect(
        RecordingCompatibilityStatus.automaticRecordingNotSupported.label,
        'Automatic Recording Not Supported',
      );
    });

    test('call log model prefers a real URL over a stale status', () {
      final call = CallLogModel.fromJson(<String, dynamic>{
        'id': 5,
        'customer_phone': '9999999999',
        'call_status': 'COMPLETED',
        'provider': 'MOBILE_SIM',
        'recording_status': 'UPLOAD_FAILED',
        'recording_url': 'https://cdn.example/call.mp3',
      });

      expect(call.recordingSyncStatus, RecordingSyncStatus.available);
      expect(call.isRecordingAvailable, isTrue);
    });
  });

  group('Recording capability parsing', () {
    test('parses native capability and diagnostics', () {
      final capability = RecordingCapability.fromMap(<String, dynamic>{
        'manufacturer': 'vivo',
        'model': 'V2310',
        'androidVersion': '14',
        'androidSdk': 34,
        'oemFamily': 'VIVO',
        'nativeDialerPackage': 'com.vivo.dialer',
        'callLogPermission': true,
        'audioPermission': true,
        'safSupported': true,
        'mediaStoreAccessible': true,
        'oemRecordingMayExist': true,
        'recordingCapability': 'AUTOMATIC_MEDIASTORE',
        'automaticSyncSupported': true,
        'recordingsFolderConfigured': true,
        'recordingsFolderName': 'Call',
        'manualImportSupported': true,
        'mediaStoreRecordingCount': 12,
        'recordingFolderHints': ['Recordings/Call/'],
        'recentMediaStoreRecordings': [
          {'name': 'CallRecord_9999999999.m4a', 'durationMs': 30000},
        ],
        'notes': ['Recording files are provided by the OEM dialer.'],
      });

      expect(capability.hasAutomaticDiscovery, isTrue);
      expect(capability.platformLabel, 'vivo V2310');
      expect(capability.mediaStoreRecordingCount, 12);
      expect(capability.recordingFolderHints, ['Recordings/Call/']);
      expect(capability.recordingsFolderConfigured, isTrue);
      expect(capability.recordingsFolderName, 'Call');
      expect(capability.recentMediaStoreRecordings, hasLength(1));
      expect(capability.notes.single, contains('OEM'));
    });

    test('treats unverified devices as manual-import only', () {
      final capability = RecordingCapability.fromMap(<String, dynamic>{
        'manufacturer': 'Unknown',
        'androidSdk': 29,
        'recordingCapability': 'MANUAL_IMPORT_ONLY',
        'automaticSyncSupported': false,
        'manualImportSupported': true,
      });

      expect(capability.hasAutomaticDiscovery, isFalse);
      expect(capability.manualImportSupported, isTrue);
    });

    test('supports a selected recordings folder without audio access', () {
      final capability = RecordingCapability.fromMap(<String, dynamic>{
        'manufacturer': 'Xiaomi',
        'androidSdk': 34,
        'audioPermission': false,
        'recordingCapability': 'AUTOMATIC_FOLDER',
        'automaticSyncSupported': true,
        'recordingsFolderConfigured': true,
        'recordingsFolderName': 'call_rec',
      });

      expect(capability.hasAutomaticDiscovery, isTrue);
      expect(capability.automaticSyncLabel, contains('call_rec'));
      expect(capability.audioPermission, isFalse);
    });

    test('flags Google Phone private storage before claiming support', () {
      final capability = RecordingCapability.fromMap(<String, dynamic>{
        'manufacturer': 'Xiaomi',
        'model': 'Redmi Note 13',
        'androidVersion': '14',
        'androidSdk': 34,
        'oemFamily': 'XIAOMI',
        'defaultDialerPackage': 'com.google.android.dialer',
        'nativeDialerPackage': 'com.google.android.dialer',
        'defaultDialerIsGooglePhone': true,
        'googlePhoneInstalled': true,
        'googlePhoneStorageRestricted': true,
        'recordingCompatibilityStatus': 'GOOGLE_PHONE_STORAGE_RESTRICTED',
        'audioPermission': true,
        'automaticSyncSupported': true,
        'recordingCapability': 'AUTOMATIC_MEDIASTORE',
        'mediaStoreRecordingCount': 0,
        'folderRecordingCount': 0,
        'recordingFolderSuggestions': [
          {
            'path': 'MIUI/sound_recorder/call_rec',
            'label': 'Xiaomi / Redmi / POCO call recordings',
          },
        ],
      });

      expect(
        capability.compatibilityStatus,
        RecordingCompatibilityStatus.googlePhoneStorageRestricted,
      );
      expect(
        capability.compatibilityStatus.label,
        'Google Phone Storage Restricted',
      );
      expect(capability.hasAutomaticDiscovery, isFalse);
      expect(capability.automaticSyncLabel, contains('Google Phone'));
      expect(capability.dialerLabel, contains('Google Phone'));
      expect(
        capability.recordingFolderSuggestions.single.path,
        'MIUI/sound_recorder/call_rec',
      );
    });

    test('reports folder-detected recordings and manufacturer hints', () {
      final capability = RecordingCapability.fromMap(<String, dynamic>{
        'manufacturer': 'vivo',
        'model': 'V2310',
        'oemFamily': 'VIVO',
        'defaultDialerPackage': 'com.vivo.dialer',
        'audioPermission': false,
        'automaticSyncSupported': true,
        'recordingCapability': 'AUTOMATIC_FOLDER',
        'recordingsFolderConfigured': true,
        'recordingsFolderName': 'Call',
        'recordingCompatibilityStatus': 'RECORDING_DETECTED',
        'mediaStoreRecordingCount': 2,
        'folderRecordingCount': 3,
        'recordingFolderSuggestions': [
          {
            'path': 'Recordings/Record/Call',
            'label': 'Vivo Funtouch / OriginOS call recordings',
          },
        ],
      });

      expect(capability.detectedRecordingCount, 5);
      expect(
        capability.compatibilityStatus,
        RecordingCompatibilityStatus.recordingDetected,
      );
      expect(capability.compatibilityStatus.label, 'Recording Detected');
      expect(capability.recordingFolderSuggestions, hasLength(1));
    });

    test('reports not supported when no media access or folder exists', () {
      final capability = RecordingCapability.fromMap(<String, dynamic>{
        'manufacturer': 'Unknown',
        'oemFamily': 'OTHER',
        'audioPermission': false,
        'automaticSyncSupported': false,
        'recordingCapability': 'MANUAL_IMPORT_ONLY',
        'recordingCompatibilityStatus': 'AUTOMATIC_RECORDING_NOT_SUPPORTED',
      });

      expect(
        capability.compatibilityStatus,
        RecordingCompatibilityStatus.automaticRecordingNotSupported,
      );
      expect(
        capability.compatibilityStatus.label,
        'Automatic Recording Not Supported',
      );
      expect(capability.hasAutomaticDiscovery, isFalse);
    });

    test('defaults a configured folder without state fields to accessible', () {
      final capability = RecordingCapability.fromMap(<String, dynamic>{
        'manufacturer': 'Samsung',
        'oemFamily': 'SAMSUNG',
        'audioPermission': false,
        'automaticSyncSupported': true,
        'recordingCapability': 'AUTOMATIC_FOLDER',
        'recordingsFolderConfigured': true,
        'recordingsFolderName': 'Call',
      });

      expect(capability.recordingsFolderAccessible, isTrue);
      expect(capability.recordingsFolderNeedsReselection, isFalse);
      expect(capability.recordingsFolderPersisted, isTrue);
      expect(capability.recordingsFolderPermissionState, 'VALID');
      expect(capability.hasAutomaticDiscovery, isTrue);
    });

    test('detects a revoked recordings folder and asks for reselection', () {
      final capability = RecordingCapability.fromMap(<String, dynamic>{
        'manufacturer': 'vivo',
        'oemFamily': 'VIVO',
        'audioPermission': false,
        'automaticSyncSupported': false,
        'recordingCapability': 'MANUAL_IMPORT_ONLY',
        'recordingsFolderConfigured': true,
        'recordingsFolderName': 'Call',
        'recordingsFolderPermissionState': 'REVOKED',
        'recordingsFolderPersisted': false,
        'recordingsFolderAccessible': false,
        'recordingsFolderNeedsReselection': true,
        'recordingsFolderError':
            'Android revoked access to the recordings folder. Choose the '
            'folder again once.',
      });

      expect(capability.recordingsFolderConfigured, isTrue);
      expect(capability.recordingsFolderAccessible, isFalse);
      expect(capability.recordingsFolderNeedsReselection, isTrue);
      expect(capability.hasAutomaticDiscovery, isFalse);
      expect(capability.automaticSyncLabel, contains('re-authorization'));
      expect(capability.recordingsFolderPermissionLabel, contains('Revoked'));
      expect(capability.recordingsFolderStatusLabel, contains('Call'));
      expect(capability.recordingsFolderStatusLabel, contains('revoked'));
    });

    test(
      'flags session-only folder access when Android did not persist it',
      () {
        final capability = RecordingCapability.fromMap(<String, dynamic>{
          'manufacturer': 'Samsung',
          'oemFamily': 'SAMSUNG',
          'audioPermission': false,
          'automaticSyncSupported': true,
          'recordingCapability': 'AUTOMATIC_FOLDER',
          'recordingsFolderConfigured': true,
          'recordingsFolderName': 'Call',
          'recordingsFolderPermissionState': 'VALID_TRANSIENT',
          'recordingsFolderPersisted': false,
          'recordingsFolderAccessible': true,
          'recordingsFolderNeedsReselection': false,
        });

        expect(capability.recordingsFolderAccessible, isTrue);
        expect(capability.hasAutomaticDiscovery, isTrue);
        expect(capability.recordingsFolderPermissionLabel, contains('session'));
        expect(
          capability.recordingsFolderStatusLabel,
          contains('session only'),
        );
      },
    );

    test(
      'parses battery optimization and last background sync diagnostics',
      () {
        final capability = RecordingCapability.fromMap(<String, dynamic>{
          'manufacturer': 'Xiaomi',
          'oemFamily': 'XIAOMI',
          'batteryOptimizationIgnored': false,
          'backgroundRestrictionGuidance':
              'Battery optimization is active for WACRM. Enable Autostart.',
          'lastBackgroundSyncAt': 1780300000000,
          'lastBackgroundSyncSuccess': false,
          'lastBackgroundSyncRetry': true,
          'lastBackgroundSyncError': 'PENDING_QUEUE',
          'lastBackgroundSyncSynced': 2,
          'lastBackgroundSyncRecordingsPending': 1,
          'lastBackgroundSyncFolderState': 'VALID',
        });

        expect(capability.batteryOptimizationIgnored, isFalse);
        expect(
          capability.batteryOptimizationStatusLabel,
          contains('Restricted'),
        );
        expect(capability.backgroundRestrictionGuidance, contains('Autostart'));
        expect(capability.lastBackgroundSyncLabel, contains('failed'));
        expect(capability.lastBackgroundSyncLabel, contains('synced 2'));
        expect(
          capability.lastBackgroundSyncLabel,
          contains('recordings pending 1'),
        );
        expect(capability.lastBackgroundSyncLabel, contains('retry scheduled'));
        expect(capability.lastBackgroundSyncFolderState, 'VALID');

        final never = RecordingCapability.fromMap(<String, dynamic>{});
        expect(never.batteryOptimizationIgnored, isTrue);
        expect(never.lastBackgroundSyncLabel, 'Never run');
      },
    );
  });

  group('Recording duration matching', () {
    test('allows ring-inclusive audio on short calls', () {
      expect(
        MobileCallRecordingManager.recordingDurationMatches(
          recordingSeconds: 33,
          callSeconds: 13,
        ),
        isTrue,
      );
      expect(
        MobileCallRecordingManager.recordingDurationMatches(
          recordingSeconds: 41,
          callSeconds: 21,
        ),
        isTrue,
      );
      expect(
        MobileCallRecordingManager.recordingDurationMatches(
          recordingSeconds: 55,
          callSeconds: 13,
        ),
        isFalse,
      );
    });

    test('uses the same 30 percent tolerance as the server', () {
      expect(
        MobileCallRecordingManager.recordingDurationMatches(
          recordingSeconds: 55,
          callSeconds: 60,
        ),
        isTrue,
      );
      expect(
        MobileCallRecordingManager.recordingDurationMatches(
          recordingSeconds: 85,
          callSeconds: 60,
        ),
        isFalse,
      );
    });

    test('ignores missing durations so verification can decide', () {
      expect(
        MobileCallRecordingManager.recordingDurationMatches(
          recordingSeconds: 0,
          callSeconds: 30,
        ),
        isTrue,
      );
      expect(
        MobileCallRecordingManager.recordingDurationMatches(
          recordingSeconds: 30,
          callSeconds: 0,
        ),
        isTrue,
      );
    });
  });

  group('Recording consent', () {
    test('is per employee and can be revoked', () async {
      SharedPreferences.setMockInitialValues(<String, Object>{});

      expect(await RecordingConsentService.hasConsent('7'), isFalse);
      await RecordingConsentService.grant('7');
      expect(await RecordingConsentService.hasConsent('7'), isTrue);
      expect(await RecordingConsentService.hasConsent('8'), isFalse);
      expect(await RecordingConsentService.consentAt('7'), isNotNull);

      await RecordingConsentService.revoke('7');
      expect(await RecordingConsentService.hasConsent('7'), isFalse);
    });
  });
}
