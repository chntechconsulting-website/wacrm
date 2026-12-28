import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/features/calls/models/call_log_model.dart';

void main() {
  group('CallLogModel.fromJson', () {
    test('reads customer_phone from the CRM call-log response', () {
      final call = CallLogModel.fromJson(<String, dynamic>{
        'id': 1,
        'customer_phone': '+91 98765 43210',
        'call_status': 'COMPLETED',
        'call_direction': 'OUTBOUND',
        'duration_seconds': 42,
        'provider': 'MOBILE_SIM',
        'sim_label': 'Airtel SIM 2',
        'recording_status': 'RECORDING_UNAVAILABLE',
      });

      expect(call.customerNumber, '+91 98765 43210');
      expect(call.callType, 'OUTBOUND');
      expect(call.isMobileSim, isTrue);
      expect(call.simLabel, 'Airtel SIM 2');
      expect(call.hasRecording, isFalse);
    });

    test('prefers customer_number and falls back to phone', () {
      final byCustomerNumber = CallLogModel.fromJson(<String, dynamic>{
        'id': 2,
        'customer_number': '9999999999',
        'phone': '1111111111',
      });
      final byPhone = CallLogModel.fromJson(<String, dynamic>{
        'id': 3,
        'phone': '2222222222',
      });

      expect(byCustomerNumber.customerNumber, '9999999999');
      expect(byPhone.customerNumber, '2222222222');
    });
  });

  group('CallLogModel SIM identity recovery', () {
    test('infers the subscription id from a subId token', () {
      final call = CallLogModel.fromJson(<String, dynamic>{
        'id': 4,
        'customer_number': '+919999999999',
        'sim_account_id': 'subId:7',
      });

      expect(call.simSubscriptionId, isNull);
      expect(call.effectiveSimSubscriptionId, 7);
      expect(call.effectiveSimAccountId, 'subId:7');
    });

    test('reconstructs the subId token from an explicit subscription id', () {
      final call = CallLogModel.fromJson(<String, dynamic>{
        'id': 5,
        'customer_number': '+919999999999',
        'sim_subscription_id': 3,
      });

      expect(call.effectiveSimSubscriptionId, 3);
      expect(call.effectiveSimAccountId, 'subId:3');
    });

    test('keeps non-subscription SIM tokens without guessing an id', () {
      final call = CallLogModel.fromJson(<String, dynamic>{
        'id': 6,
        'customer_number': '+919999999999',
        'sim_account_id': 'phoneAccount:account-2',
      });

      expect(call.effectiveSimSubscriptionId, isNull);
      expect(call.effectiveSimAccountId, 'phoneAccount:account-2');
    });

    test('prefers the explicit account token and subscription id', () {
      final call = CallLogModel.fromJson(<String, dynamic>{
        'id': 7,
        'customer_number': '+919999999999',
        'sim_account_id': 'phoneAccount:account-2',
        'sim_subscription_id': 4,
      });

      expect(call.effectiveSimSubscriptionId, 4);
      expect(call.effectiveSimAccountId, 'phoneAccount:account-2');
    });
  });
}
