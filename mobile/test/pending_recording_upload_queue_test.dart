import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/features/calls/models/call_log_model.dart';
import 'package:mobile/core/services/mobile_call_recording_manager.dart';
import 'package:mobile/core/services/pending_recording_upload_queue.dart';
import 'package:mobile/core/services/recording_upload_service.dart';
import 'package:shared_preferences/shared_preferences.dart';

Future<PendingRecordingUpload> _enqueue(
  PendingRecordingUploadQueue queue, {
  required String employeeKey,
  int callId = 1,
  DateTime? startedAt,
  int durationSeconds = 30,
  String? simAccountId = 'subId:1',
  int? simSubscriptionId = 1,
  bool reactivateTerminal = false,
}) {
  final start = startedAt ?? DateTime.utc(2026, 1, 1, 10);
  return queue
      .enqueueForCall(
        callId: callId,
        employeeKey: employeeKey,
        phone: '+919999999999',
        startedAt: start,
        endedAt: start.add(Duration(seconds: durationSeconds)),
        durationSeconds: durationSeconds,
        direction: 'OUTBOUND',
        nativeReference: 'MOBILE_device_$callId',
        simAccountId: simAccountId,
        simSubscriptionId: simSubscriptionId,
        reactivateTerminal: reactivateTerminal,
      )
      .then((entry) => entry!);
}

CallLogModel _call({
  required int id,
  required String source,
  required String recordingStatus,
  required DateTime startedAt,
  int durationSeconds = 30,
  String? recordingUrl,
  String? simAccountId = 'subId:1',
  int? simSubscriptionId = 1,
}) {
  return CallLogModel(
    id: id,
    customerNumber: '+919999999999',
    callType: 'OUTBOUND',
    callStatus: 'COMPLETED',
    durationSeconds: durationSeconds,
    recordingStatus: recordingStatus,
    recordingUrl: recordingUrl,
    callSource: source,
    nativeCallReference: 'MOBILE_device_$id',
    simAccountId: simAccountId,
    simSubscriptionId: simSubscriptionId,
    startedAt: startedAt.toIso8601String(),
    endedAt: startedAt
        .add(Duration(seconds: durationSeconds))
        .toIso8601String(),
  );
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() {
    SharedPreferences.setMockInitialValues(<String, Object>{});
  });

  group('PendingRecordingUploadQueue', () {
    test('persists a recording task until the backend confirms it', () async {
      final queue = PendingRecordingUploadQueue('42');
      await queue.reload();
      final entry = await _enqueue(queue, employeeKey: '42');
      expect(queue.count, 1);
      expect(queue.containsCall(1), isTrue);
      expect(entry.phone, '+919999999999');
      expect(entry.simAccountId, 'subId:1');
      expect(entry.nativeReference, 'MOBILE_device_1');

      final reloaded = PendingRecordingUploadQueue('42');
      await reloaded.reload();
      expect(reloaded.count, 1);
      expect(reloaded.entries.single.callId, 1);
      expect(reloaded.entries.single.direction, 'OUTBOUND');

      final withFile = await reloaded.withRecording(
        reloaded.entries.single,
        path: '/data/user/0/com.wacrm.mobile/files/call_recordings/a.m4a',
        name: 'call.m4a',
        size: 2048,
        mimeType: 'audio/mp4',
        checksum: 'abc123',
        recordingDurationSeconds: 30,
      );
      expect(withFile.hasFile, isTrue);
      expect(withFile.lastStatus, 'PENDING_SYNC');

      final afterFile = PendingRecordingUploadQueue('42');
      await afterFile.reload();
      expect(afterFile.entries.single.fileName, 'call.m4a');
      expect(afterFile.entries.single.checksum, 'abc123');
      expect(afterFile.entries.single.recordingDurationSeconds, 30);

      await afterFile.remove(afterFile.entries.single);
      final afterRemoval = PendingRecordingUploadQueue('42');
      await afterRemoval.reload();
      expect(afterRemoval.count, 0);
    });

    test('does not duplicate a call and scopes tasks per employee', () async {
      final first = PendingRecordingUploadQueue('42');
      await first.reload();
      await _enqueue(first, employeeKey: '42');
      await _enqueue(first, employeeKey: '42');
      expect(first.count, 1);

      final second = PendingRecordingUploadQueue('43');
      await second.reload();
      expect(second.count, 0);

      expect(await PendingRecordingUploadQueue.pendingCount('42'), 1);
      expect(await PendingRecordingUploadQueue.pendingCount('43'), 0);
    });

    test('honours retry backoff until the task is forced', () async {
      final queue = PendingRecordingUploadQueue('42');
      await queue.reload();
      final entry = await _enqueue(queue, employeeKey: '42');
      await queue.markFailure(
        entry,
        'Network unavailable',
        retryable: true,
        status: 'UPLOAD_FAILED',
        detail: 'Network unavailable',
        nextAttemptAt: DateTime.now().toUtc().add(const Duration(hours: 1)),
      );

      expect(queue.dueEntries(), isEmpty);
      expect(queue.dueEntries(forceRetry: true), hasLength(1));
      expect(queue.entries.single.attempts, 1);
      expect(queue.entries.single.lastStatus, 'UPLOAD_FAILED');
      expect(queue.retryableCount, 1);
    });

    test('clearRecording keeps the task but drops the missing file', () async {
      final queue = PendingRecordingUploadQueue('42');
      await queue.reload();
      var entry = await _enqueue(queue, employeeKey: '42');
      entry = await queue.withRecording(
        entry,
        path: '/tmp/gone.m4a',
        name: 'gone.m4a',
        size: 2048,
        mimeType: 'audio/mp4',
        checksum: 'abc123',
        recordingDurationSeconds: 30,
      );
      await queue.markAttempt(entry);

      final cleared = await queue.clearRecording(queue.entries.single);
      expect(cleared.hasFile, isFalse);
      expect(cleared.filePath, isNull);
      expect(cleared.attempts, 1);

      final reloaded = PendingRecordingUploadQueue('42');
      await reloaded.reload();
      expect(reloaded.count, 1);
      expect(reloaded.entries.single.hasFile, isFalse);
    });

    test(
      'permission-blocked failures stay retryable without burning attempts',
      () async {
        final queue = PendingRecordingUploadQueue('42');
        await queue.reload();
        final entry = await _enqueue(queue, employeeKey: '42');
        await queue.markFailure(
          entry,
          'Recordings folder needs re-authorization.',
          retryable: true,
          status: 'PENDING_SYNC',
          detail: 'Recordings folder needs re-authorization.',
          nextAttemptAt: DateTime.now().toUtc().add(const Duration(minutes: 1)),
          countAttempt: false,
        );

        final updated = queue.entries.single;
        expect(updated.attempts, 0);
        expect(updated.retryable, isTrue);
        expect(updated.lastStatus, 'PENDING_SYNC');
        expect(updated.lastError, contains('re-authorization'));
        expect(queue.dueEntries(), isEmpty);
        expect(queue.dueEntries(forceRetry: true), hasLength(1));
      },
    );

    test('reactivating a terminal task keeps the cached recording and resets retry state', () async {
      final queue = PendingRecordingUploadQueue('42');
      await queue.reload();
      var entry = await _enqueue(queue, employeeKey: '42');
      entry = await queue.withRecording(
        entry,
        path: '/data/user/0/com.wacrm.mobile/files/call_recordings/a.m4a',
        name: 'call.m4a',
        size: 2048,
        mimeType: 'audio/mp4',
        checksum: 'abc123',
        recordingDurationSeconds: 30,
      );
      await queue.markFailure(
        entry,
        'Upload failed',
        retryable: false,
        status: 'UPLOAD_FAILED',
        detail: 'Upload failed',
        nextAttemptAt: DateTime.utc(2030),
      );
      expect(queue.entries.single.isTerminal, isTrue);
      expect(queue.entries.single.attempts, 1);

      final reactivated = await queue.reactivate(
        queue.entries.single,
        simAccountId: 'subId:4',
      );

      expect(reactivated.hasFile, isTrue);
      expect(reactivated.filePath, entry.filePath);
      expect(reactivated.fileName, 'call.m4a');
      expect(reactivated.checksum, 'abc123');
      expect(reactivated.recordingDurationSeconds, 30);
      expect(reactivated.attempts, 0);
      expect(reactivated.retryable, isTrue);
      expect(reactivated.isTerminal, isFalse);
      expect(reactivated.lastError, '');
      expect(reactivated.lastStatus, 'PENDING_SYNC');
      expect(reactivated.lastStatusDetail, contains('awaiting upload'));
      expect(reactivated.nextAttemptAt, isNull);
      expect(reactivated.simAccountId, 'subId:4');
      expect(reactivated.simSubscriptionId, 4);
      expect(queue.dueEntries(now: DateTime.utc(2030)), hasLength(1));

      final reloaded = PendingRecordingUploadQueue('42');
      await reloaded.reload();
      expect(reloaded.entries.single.hasFile, isTrue);
      expect(reloaded.entries.single.checksum, 'abc123');
      expect(reloaded.entries.single.retryable, isTrue);
      expect(reloaded.entries.single.simSubscriptionId, 4);
    });

    test('bulk repair reactivates only terminal queue entries', () async {
      final queue = PendingRecordingUploadQueue('42');
      await queue.reload();
      final first = await _enqueue(queue, employeeKey: '42', callId: 1);
      await _enqueue(queue, employeeKey: '42', callId: 2);
      await queue.markFailure(
        first,
        'No recording found',
        retryable: false,
        status: 'RECORDING_UNAVAILABLE',
      );
      expect(queue.entries.first.isTerminal, isTrue);
      expect(queue.entries.last.isTerminal, isFalse);

      final reactivated = await queue.reactivateTerminalEntries();

      expect(reactivated, 1);
      expect(queue.retryableCount, 2);
      final firstAfter = queue.entries.firstWhere((entry) => entry.callId == 1);
      final secondAfter = queue.entries.firstWhere(
        (entry) => entry.callId == 2,
      );
      expect(firstAfter.lastStatus, 'PENDING_SYNC');
      expect(secondAfter.lastStatus, isNull);
    });

    test(
      'enqueueForCall only reopens a terminal task when requested',
      () async {
        final queue = PendingRecordingUploadQueue('42');
        await queue.reload();
        final entry = await _enqueue(queue, employeeKey: '42');
        await queue.markFailure(
          entry,
          'Upload failed',
          retryable: false,
          status: 'UPLOAD_FAILED',
        );

        final kept = await _enqueue(queue, employeeKey: '42');
        expect(kept.isTerminal, isTrue);
        expect(kept.attempts, 1);

        final reopened = await _enqueue(
          queue,
          employeeKey: '42',
          simAccountId: 'subId:5',
          simSubscriptionId: null,
          reactivateTerminal: true,
        );
        expect(reopened.isTerminal, isFalse);
        expect(reopened.attempts, 0);
        expect(reopened.lastStatus, 'PENDING_SYNC');
        expect(reopened.simSubscriptionId, 5);

        await queue.markFailure(
          reopened,
          'Upload failed again',
          retryable: false,
          status: 'UPLOAD_FAILED',
        );
        final switched = await _enqueue(
          queue,
          employeeKey: '42',
          simAccountId: 'phoneAccount:account-2',
          simSubscriptionId: null,
          reactivateTerminal: true,
        );
        expect(switched.isTerminal, isFalse);
        expect(switched.simAccountId, 'phoneAccount:account-2');
        expect(switched.simSubscriptionId, isNull);
      },
    );

    test('reads naive persisted timestamps as IST', () async {
      final entry = PendingRecordingUpload.fromJson(<String, dynamic>{
        'key': '9',
        'callId': 9,
        'employeeKey': '42',
        'startedAt': '2026-05-31 23:00:00',
        'endedAt': '2026-05-31 23:01:00',
        'queuedAt': '2026-06-01 00:00:00',
        'simAccountId': 'subId:7',
        'simSubscriptionId': null,
      });

      expect(entry.startedDateTime, DateTime.utc(2026, 5, 31, 17, 30));
      expect(entry.endedDateTime, DateTime.utc(2026, 5, 31, 17, 31));
      expect(entry.queuedAt, DateTime.utc(2026, 5, 31, 18, 30));
      expect(entry.effectiveSimSubscriptionId, 7);
    });
  });

  group('RecordingRetryPolicy', () {
    test('backoff grows monotonically with attempts', () {
      Duration? previous;
      for (var attempt = 0; attempt <= 10; attempt++) {
        final current = RecordingRetryPolicy.backoffFor(attempt);
        if (previous != null) {
          expect(current >= previous, isTrue);
        }
        previous = current;
      }
      expect(RecordingRetryPolicy.discoveryWindow, const Duration(hours: 24));
      expect(RecordingRetryPolicy.backoffFor(0), const Duration(minutes: 1));
    });
  });

  group('RecordingUploadService.enqueueFromCalls', () {
    test('queues only recent retryable Mobile SIM calls', () async {
      final now = DateTime.utc(2026, 6, 1, 12);
      final calls = <CallLogModel>[
        _call(
          id: 1,
          source: 'MOBILE',
          recordingStatus: 'PENDING_SYNC',
          startedAt: now.subtract(const Duration(hours: 1)),
        ),
        _call(
          id: 2,
          source: 'MOBILE',
          recordingStatus: 'UPLOAD_FAILED',
          startedAt: now.subtract(const Duration(days: 2)),
        ),
        _call(
          id: 3,
          source: 'MOBILE',
          recordingStatus: 'PENDING_SYNC',
          startedAt: now.subtract(const Duration(days: 2)),
        ),
        _call(
          id: 4,
          source: 'DOOCTI',
          recordingStatus: 'PENDING_SYNC',
          startedAt: now.subtract(const Duration(hours: 1)),
        ),
        _call(
          id: 5,
          source: 'MOBILE',
          recordingStatus: 'AVAILABLE',
          startedAt: now.subtract(const Duration(hours: 1)),
          recordingUrl: 'https://example.test/rec.m4a',
        ),
        _call(
          id: 6,
          source: 'MOBILE',
          recordingStatus: 'PENDING_SYNC',
          startedAt: now.subtract(const Duration(hours: 1)),
          durationSeconds: 0,
        ),
      ];

      final queued = await RecordingUploadService.enqueueFromCalls(
        calls,
        employeeKey: '42',
        now: now,
      );
      expect(queued, 2);
      final queue = PendingRecordingUploadQueue('42');
      await queue.reload();
      expect(queue.entries.map((entry) => entry.callId).toSet(), <int>{1, 2});
    });

    test('skips a call already linked to a recording', () async {
      final now = DateTime.utc(2026, 6, 1, 12);
      final linked = _call(
        id: 7,
        source: 'MOBILE',
        recordingStatus: 'PENDING_SYNC',
        startedAt: now.subtract(const Duration(hours: 1)),
        recordingUrl: 'https://example.test/rec.m4a',
      );
      expect(linked.hasRecording, isTrue);

      final queued = await RecordingUploadService.enqueueFromCalls(
        [linked],
        employeeKey: '42',
        now: now,
      );
      expect(queued, 0);
    });

    test('manual repair widens the window and includes unavailable and verification-failed calls', () async {
      final now = DateTime.utc(2026, 6, 1, 12);
      final calls = <CallLogModel>[
        _call(
          id: 1,
          source: 'MOBILE',
          recordingStatus: 'PENDING_SYNC',
          startedAt: now.subtract(const Duration(hours: 1)),
        ),
        _call(
          id: 2,
          source: 'MOBILE',
          recordingStatus: 'UPLOAD_FAILED',
          startedAt: now.subtract(const Duration(days: 2)),
        ),
        _call(
          id: 3,
          source: 'MOBILE',
          recordingStatus: 'RECORDING_UNAVAILABLE',
          startedAt: now.subtract(const Duration(days: 10)),
          simAccountId: 'subId:9',
          simSubscriptionId: null,
        ),
        _call(
          id: 4,
          source: 'MOBILE',
          recordingStatus: 'VERIFICATION_FAILED',
          startedAt: now.subtract(const Duration(days: 20)),
        ),
        _call(
          id: 5,
          source: 'MOBILE',
          recordingStatus: 'PENDING_SYNC',
          startedAt: now.subtract(const Duration(days: 40)),
        ),
      ];

      final normal = await RecordingUploadService.enqueueFromCalls(
        calls,
        employeeKey: '42',
        now: now,
      );
      expect(normal, 2);
      final normalQueue = PendingRecordingUploadQueue('42');
      await normalQueue.reload();
      expect(normalQueue.entries.map((entry) => entry.callId).toSet(), <int>{
        1,
        2,
      });

      SharedPreferences.setMockInitialValues(<String, Object>{});
      final repaired = await RecordingUploadService.enqueueFromCalls(
        calls,
        employeeKey: '42',
        now: now,
        includeUnavailable: true,
        includeVerificationFailed: true,
        pendingMaxAge: RecordingUploadService.manualRepairMaxAge,
        failedMaxAge: RecordingUploadService.manualRepairMaxAge,
        reactivateQueueEntries: true,
      );
      expect(repaired, 4);
      final repairedQueue = PendingRecordingUploadQueue('42');
      await repairedQueue.reload();
      expect(repairedQueue.entries.map((entry) => entry.callId).toSet(), <int>{
        1,
        2,
        3,
        4,
      });
      final inferred = repairedQueue.entries.firstWhere(
        (entry) => entry.callId == 3,
      );
      expect(inferred.simAccountId, 'subId:9');
      expect(inferred.simSubscriptionId, 9);
      expect(inferred.source, 'REPAIR');
    });

    test('manual repair reactivates a terminal queued task', () async {
      final now = DateTime.utc(2026, 6, 1, 12);
      final queue = PendingRecordingUploadQueue('42');
      await queue.reload();
      final entry = await _enqueue(
        queue,
        employeeKey: '42',
        callId: 1,
        startedAt: now.subtract(const Duration(hours: 1)),
      );
      await queue.markFailure(
        entry,
        'Upload failed',
        retryable: false,
        status: 'UPLOAD_FAILED',
      );
      expect(queue.entries.single.isTerminal, isTrue);

      final repaired = await RecordingUploadService.enqueueFromCalls(
        [
          _call(
            id: 1,
            source: 'MOBILE',
            recordingStatus: 'PENDING_SYNC',
            startedAt: now.subtract(const Duration(hours: 1)),
          ),
        ],
        employeeKey: '42',
        now: now,
        reactivateQueueEntries: true,
      );
      expect(repaired, 1);
      await queue.reload();
      expect(queue.entries.single.isTerminal, isFalse);
      expect(queue.entries.single.attempts, 0);
      expect(queue.entries.single.lastStatus, 'PENDING_SYNC');
    });
  });

  group('CallLogModel recording status detail', () {
    test('parses the backend detail and legacy SYNCED alias', () {
      final call = CallLogModel.fromJson(<String, dynamic>{
        'id': 10,
        'customer_number': '+919999999999',
        'call_direction': 'OUTBOUND',
        'call_status': 'COMPLETED',
        'duration_seconds': 30,
        'call_source': 'MOBILE',
        'recording_status': 'SYNCED',
        'recording_status_detail': 'Uploaded after the OEM file was indexed.',
      });
      expect(call.recordingStatus, 'SYNCED');
      expect(call.recordingSyncStatus, RecordingSyncStatus.available);
      expect(
        call.recordingStatusDetailLabel,
        'Uploaded after the OEM file was indexed.',
      );

      final pending = CallLogModel.fromJson(<String, dynamic>{
        'id': 11,
        'customer_number': '+919999999999',
        'call_direction': 'OUTBOUND',
        'call_status': 'COMPLETED',
        'duration_seconds': 30,
        'call_source': 'MOBILE',
        'recording_status': 'PENDING_SYNC',
      });
      expect(
        pending.recordingStatusDetailLabel,
        'Waiting for the device recording to be found and uploaded.',
      );
    });
  });
}
