import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/core/services/device_call_log_sync_service.dart';
import 'package:mobile/core/services/mobile_sim_call_service.dart';
import 'package:mobile/core/services/office_sim_service.dart';

const _component =
    'com.android.phone/com.android.services.telephony.TelephonyConnectionService';

OfficeSimMapping _mapping({
  int? subscriptionId = 2,
  String? accountId = 'account-2',
  String? component = _component,
  int? slot = 1,
  String number = '+919876543210',
}) {
  return OfficeSimMapping(
    subscriptionId: subscriptionId,
    simSlot: slot,
    carrierName: 'Airtel',
    displayName: 'Office',
    phoneNumber: number,
    phoneAccountId: accountId,
    phoneAccountComponent: component,
    simFingerprint: 'f' * 64,
    status: 'VERIFIED',
  );
}

void main() {
  group('Office SIM identity matching', () {
    test('matches the exact subscription token', () {
      final mapping = _mapping();
      expect(
        OfficeSimService.callMatches(mapping, simAccountId: 'subId:2'),
        isTrue,
      );
      expect(OfficeSimService.callMatches(mapping, subscriptionId: 2), isTrue);
      expect(
        OfficeSimService.callMatches(mapping, simAccountId: 'subId:1'),
        isFalse,
      );
    });

    test('matches phone account identity when no subscription exists', () {
      final mapping = _mapping(subscriptionId: null);
      expect(
        OfficeSimService.callMatches(
          mapping,
          simAccountId: 'phoneAccount:$_component#account-2',
        ),
        isTrue,
      );
      expect(
        OfficeSimService.callMatches(
          mapping,
          simAccountId: 'phoneAccount:account-2',
        ),
        isTrue,
      );
      expect(
        OfficeSimService.callMatches(
          mapping,
          simAccountId: 'phoneAccount:$_component#account-9',
        ),
        isFalse,
      );
    });

    test('never falls back to slot or phone number', () {
      final mapping = _mapping();
      expect(
        OfficeSimService.callMatches(mapping, simAccountId: null),
        isFalse,
      );
      expect(OfficeSimService.callMatches(mapping, simAccountId: ''), isFalse);
      expect(
        OfficeSimService.callMatches(mapping, simAccountId: '+919876543210'),
        isFalse,
      );
      expect(
        OfficeSimService.callMatches(mapping, simAccountId: 'SLOT:1'),
        isFalse,
      );
    });

    test('finds the installed SIM by subscription before account', () {
      final mapping = _mapping();
      final sims = [
        const SimAccount(
          subscriptionId: 1,
          slotIndex: 0,
          carrierName: 'Jio',
          displayName: 'Personal',
          phoneAccountId: 'account-1',
          phoneAccountComponent: _component,
          simFingerprint: 'a',
        ),
        const SimAccount(
          subscriptionId: 2,
          slotIndex: 1,
          carrierName: 'Airtel',
          displayName: 'Office',
          phoneAccountId: 'account-2',
          phoneAccountComponent: _component,
          simFingerprint: 'b',
        ),
      ];
      expect(OfficeSimService.matchSim(mapping, sims)?.subscriptionId, 2);
    });

    test('missing registered SIM produces no match (fail closed)', () {
      final mapping = _mapping();
      final sims = [
        const SimAccount(
          subscriptionId: 1,
          slotIndex: 0,
          carrierName: 'Jio',
          displayName: 'Personal',
        ),
      ];
      expect(OfficeSimService.matchSim(mapping, sims), isNull);
    });

    test('SIM without subscription uses phone account identity', () {
      final mapping = _mapping(subscriptionId: null);
      const sim = SimAccount(
        subscriptionId: -1,
        slotIndex: 0,
        carrierName: 'Airtel',
        displayName: 'Office',
        phoneAccountId: 'account-2',
        phoneAccountComponent: _component,
        simFingerprint: 'c',
      );
      expect(
        OfficeSimService.matchSim(mapping, [sim])?.phoneAccountId,
        'account-2',
      );
      expect(
        OfficeSimService.callMatches(mapping, simAccountId: sim.identityToken),
        isTrue,
      );
    });
  });

  group('SimAccount identity', () {
    test('parses phone account and fingerprint metadata', () {
      final sim = SimAccount.fromMap({
        'subscriptionId': 3,
        'slotIndex': 1,
        'carrierName': 'Vi',
        'displayName': 'Office',
        'phoneNumber': '+919111122233',
        'isDefault': true,
        'phoneAccountId': 'account-3',
        'phoneAccountComponent': _component,
        'simFingerprint': 'abc123',
        'isEmbedded': false,
        'isRemovable': true,
      });
      expect(sim.identityToken, 'subId:3');
      expect(sim.phoneAccountId, 'account-3');
      expect(sim.simFingerprint, 'abc123');
      expect(sim.isRemovable, isTrue);
    });

    test('falls back to phone account token when subscription is absent', () {
      const sim = SimAccount(
        subscriptionId: -1,
        slotIndex: 0,
        carrierName: 'Airtel',
        displayName: 'Office',
        phoneAccountId: 'account-9',
        phoneAccountComponent: _component,
      );
      expect(sim.identityToken, 'phoneAccount:$_component#account-9');
    });
  });

  group('Device call log SIM identity', () {
    test('reads canonical identity and subscription from native row', () {
      final entry = DeviceCallLogEntry.fromMap({
        'nativeCallReference': 'native-1',
        'phone': '+919876543210',
        'direction': 'INBOUND',
        'status': 'MISSED',
        'durationSeconds': 0,
        'simAccountId': 'subId:2',
        'simIdentity': 'subId:2',
        'simSubscriptionId': 2,
        'simSlotIndex': 1,
        'simIdentityStatus': 'RESOLVED',
      });
      expect(entry.direction, 'INBOUND');
      expect(entry.hasSimIdentity, isTrue);
      expect(entry.simSubscriptionId, 2);
      expect(entry.simSlotIndex, 1);
    });

    test('a row without SIM identity fails closed', () {
      final entry = DeviceCallLogEntry.fromMap({
        'nativeCallReference': 'native-2',
        'phone': '+919876543210',
        'direction': 'OUTBOUND',
        'status': 'COMPLETED',
        'durationSeconds': 10,
        'simIdentityStatus': 'MISSING',
      });
      expect(entry.hasSimIdentity, isFalse);
    });
  });

  group('Incremental call-log baseline', () {
    test('only rows strictly after the composite baseline are eligible', () {
      final baselineDate = 1700000000000;
      final baselineId = 500;

      DeviceCallLogEntry row({int? date, int? id}) {
        final rowDate = date ?? baselineDate;
        final rowId = id ?? baselineId;
        return DeviceCallLogEntry.fromMap({
          'nativeCallReference': 'native-$rowId',
          'deviceCallLogId': rowId,
          'dateMillis': rowDate,
          'phone': '+919876543210',
          'direction': 'INBOUND',
          'status': 'COMPLETED',
          'durationSeconds': 10,
          'simIdentity': 'subId:2',
          'simSubscriptionId': 2,
        });
      }

      expect(
        row(
          date: baselineDate - 1,
        ).isAfterBaseline(baselineDateMs: baselineDate, baselineId: baselineId),
        isFalse,
      );
      expect(
        row(
          date: baselineDate,
          id: 499,
        ).isAfterBaseline(baselineDateMs: baselineDate, baselineId: baselineId),
        isFalse,
      );
      expect(
        row(
          date: baselineDate,
          id: 500,
        ).isAfterBaseline(baselineDateMs: baselineDate, baselineId: baselineId),
        isFalse,
      );
      expect(
        row(
          date: baselineDate,
          id: 501,
        ).isAfterBaseline(baselineDateMs: baselineDate, baselineId: baselineId),
        isTrue,
      );
      expect(
        row(
          date: baselineDate + 1,
          id: 1,
        ).isAfterBaseline(baselineDateMs: baselineDate, baselineId: baselineId),
        isTrue,
      );
    });

    test('a row without a native cursor can never be proven newer', () {
      final entry = DeviceCallLogEntry.fromMap({
        'nativeCallReference': 'native-x',
        'phone': '+919876543210',
        'direction': 'INBOUND',
        'status': 'COMPLETED',
        'simIdentity': 'subId:2',
      });
      expect(entry.dateMillis, isNull);
      expect(entry.isAfterBaseline(baselineDateMs: 0, baselineId: 0), isFalse);
    });

    test('interprets naive backend timestamps as IST', () {
      final entry = DeviceCallLogEntry.fromMap({
        'nativeCallReference': 'native-z',
        'phone': '+919876543210',
        'direction': 'OUTBOUND',
        'status': 'COMPLETED',
        'startedAt': '2026-11-02 10:00:00',
        'endedAt': '2026-11-02 10:01:00',
        'simIdentity': 'subId:2',
      });
      expect(entry.startedDateTime, DateTime.utc(2026, 11, 2, 4, 30));
      expect(entry.endedDateTime, DateTime.utc(2026, 11, 2, 4, 31));
      expect(
        entry.dateMillis,
        DateTime.utc(2026, 11, 2, 4, 30).millisecondsSinceEpoch,
      );
    });

    test(
      'derives dateMillis from startedAt when the native field is absent',
      () {
        final entry = DeviceCallLogEntry.fromMap({
          'nativeCallReference': 'native-y',
          'phone': '+919876543210',
          'direction': 'OUTBOUND',
          'status': 'COMPLETED',
          'startedAt': '2026-11-02T10:00:00.000Z',
          'simIdentity': 'subId:2',
        });
        expect(
          entry.dateMillis,
          DateTime.utc(2026, 11, 2, 10).millisecondsSinceEpoch,
        );
      },
    );
  });

  group('Office SIM mapping JSON', () {
    test('round-trips configuration including verification state', () {
      final mapping = OfficeSimMapping.fromJson({
        'id': 4,
        'employee_id': 9,
        'subscription_id': 2,
        'sim_slot': 1,
        'carrier_name': 'Airtel',
        'display_name': 'Office',
        'phone_number': '+919876543210',
        'phone_account_id': 'account-2',
        'phone_account_component': _component,
        'sim_fingerprint': 'f' * 64,
        'status': 'REQUIRES_VERIFICATION',
        'verification_reason': 'SIM replaced',
      });
      expect(mapping.isVerified, isFalse);
      expect(mapping.verificationReason, 'SIM replaced');
      expect(OfficeSimMapping.fromJson(mapping.toJson()).subscriptionId, 2);
    });

    test('round-trips sync session fields and states', () {
      final mapping = OfficeSimMapping.fromJson({
        'id': 4,
        'employee_id': 9,
        'subscription_id': 2,
        'sim_fingerprint': 'f' * 64,
        'status': 'VERIFIED',
        'sync_status': 'PAUSED',
        'sync_activated_at': '2026-11-02T10:00:00',
        'sync_baseline_date_ms': 1700000000000,
        'sync_baseline_id': 500,
        'sync_watermark_date_ms': 1700000009000,
        'sync_watermark_id': 509,
        'last_successful_sync_at': '2026-11-02T10:05:00',
      });
      expect(mapping.syncStatus, 'PAUSED');
      expect(mapping.syncPaused, isTrue);
      expect(mapping.syncActive, isFalse);
      expect(mapping.syncBaselineDateMs, 1700000000000);
      expect(mapping.syncBaselineId, 500);
      expect(mapping.syncWatermarkDateMs, 1700000009000);
      expect(mapping.syncWatermarkId, 509);
      expect(mapping.syncActivatedAt, DateTime.utc(2026, 11, 2, 4, 30));
      expect(mapping.lastSuccessfulSyncAt, DateTime.utc(2026, 11, 2, 4, 35));

      final restored = OfficeSimMapping.fromJson(mapping.toJson());
      expect(restored.syncStatus, 'PAUSED');
      expect(restored.syncBaselineId, 500);
      expect(restored.syncWatermarkDateMs, 1700000009000);
      expect(restored.syncActivatedAt, DateTime.utc(2026, 11, 2, 4, 30));
    });

    test('preserves explicit timezone offsets in sync timestamps', () {
      final utc = OfficeSimMapping.fromJson({
        'sync_activated_at': '2026-11-02T10:00:00Z',
      });
      final offset = OfficeSimMapping.fromJson({
        'sync_activated_at': '2026-11-02T10:00:00+05:30',
      });

      expect(utc.syncActivatedAt, DateTime.utc(2026, 11, 2, 10));
      expect(offset.syncActivatedAt, DateTime.utc(2026, 11, 2, 4, 30));
    });

    test('REQUIRES_SIM_VERIFICATION is treated as needing re-verification', () {
      final mapping = OfficeSimMapping.fromJson({
        'status': 'REQUIRES_VERIFICATION',
        'sync_status': 'REQUIRES_SIM_VERIFICATION',
      });
      expect(mapping.syncRequiresVerification, isTrue);
      expect(mapping.syncActive, isFalse);
    });
  });
}
