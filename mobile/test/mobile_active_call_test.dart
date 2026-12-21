import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/core/services/mobile_sim_call_service.dart';

const MethodChannel _simChannel = MethodChannel('com.wacrm.mobile/sim_call');

Map<String, dynamic> _activeCallMap({
  String callState = 'OFFHOOK',
  String? contactName = 'Test Customer',
  String? simLabel = 'Airtel FastLane',
  bool canEndCall = true,
  bool canRequestEndCall = false,
  bool? canMute,
  bool? canSpeaker,
  bool muted = false,
  bool speakerOn = false,
  String? remoteRequestId,
}) {
  return <String, dynamic>{
    'callId': 'SIM_123_abcd',
    'phone': '9344640682',
    'leadId': 42,
    'contactName': contactName,
    'simLabel': simLabel,
    'simPhoneNumber': '+919111122233',
    'simSlot': 0,
    'subscriptionId': 1,
    'remoteRequestId': remoteRequestId,
    'isRemoteCall': remoteRequestId != null,
    'startAt': 1766000000000,
    'offhookAt': callState == 'OFFHOOK' ? 1766000004000 : null,
    'callState': callState,
    'canEndCall': canEndCall,
    'canRequestEndCall': canRequestEndCall,
    'canMute': canMute,
    'canSpeaker': canSpeaker,
    'muted': muted,
    'speakerOn': speakerOn,
  };
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('MobileActiveCall parsing', () {
    test('parses native call state, timings and capabilities', () {
      final call = MobileActiveCall.fromMap(_activeCallMap());

      expect(call.callId, 'SIM_123_abcd');
      expect(call.phone, '9344640682');
      expect(call.leadId, 42);
      expect(call.contactName, 'Test Customer');
      expect(call.simLabel, 'Airtel FastLane');
      expect(call.simPhoneNumber, '+919111122233');
      expect(call.simSlot, 0);
      expect(call.subscriptionId, 1);
      expect(call.isRemoteCall, isFalse);
      expect(
        call.startAt,
        DateTime.fromMillisecondsSinceEpoch(1766000000000, isUtc: true),
      );
      expect(
        call.offhookAt,
        DateTime.fromMillisecondsSinceEpoch(1766000004000, isUtc: true),
      );
      expect(call.callState, 'OFFHOOK');
      expect(call.isConnected, isTrue);
      expect(call.isDialing, isFalse);
      expect(call.isRinging, isFalse);
      expect(call.isEnded, isFalse);
      expect(call.canEndCall, isTrue);
      expect(call.canRequestEndCall, isFalse);
      expect(call.canMute, isTrue);
      expect(call.canSpeaker, isTrue);
      expect(call.muted, isFalse);
      expect(call.speakerOn, isFalse);
    });

    test('normalizes state and exposes honest display fallbacks', () {
      final dialing = MobileActiveCall.fromMap(
        _activeCallMap(
          callState: 'dialing',
          contactName: '   ',
          simLabel: '  ',
          canEndCall: false,
          canMute: false,
          canSpeaker: false,
        ),
      );

      expect(dialing.callState, 'DIALING');
      expect(dialing.isDialing, isTrue);
      expect(dialing.displayTitle, '9344640682');
      expect(dialing.displaySubtitle, isEmpty);
      expect(dialing.displaySimLabel, isNull);
      expect(dialing.canEndCall, isFalse);
      expect(dialing.canMute, isFalse);
      expect(dialing.canSpeaker, isFalse);

      final unknown = MobileActiveCall.fromMap(<dynamic, dynamic>{
        'callId': 'SIM_EMPTY',
        'phone': '',
      });
      expect(unknown.displayTitle, 'Unknown number');
      expect(unknown.callState, 'DIALING');
      // Capabilities default to enabled only for local audio controls; end
      // call must be explicitly granted by the native layer.
      expect(unknown.canEndCall, isFalse);
      expect(unknown.canRequestEndCall, isFalse);
      expect(unknown.canMute, isTrue);
      expect(unknown.canSpeaker, isTrue);
    });

    test(
      'treats a remote request id as a remote call and keeps name + number',
      () {
        final call = MobileActiveCall.fromMap(
          _activeCallMap(remoteRequestId: 'req_789'),
        );

        expect(call.isRemoteCall, isTrue);
        expect(call.remoteRequestId, 'req_789');
        expect(call.displayTitle, 'Test Customer');
        expect(call.displaySubtitle, '9344640682');
      },
    );

    test('an ended payload is flagged as ended for the service to clear', () {
      final call = MobileActiveCall.fromMap(_activeCallMap(callState: 'ENDED'));
      expect(call.isEnded, isTrue);
      expect(call.isConnected, isFalse);
    });
  });

  group('MobileSimCallService in-call channel controls', () {
    late List<MethodCall> calls;
    Map<String, dynamic>? current;

    setUp(() {
      calls = <MethodCall>[];
      current = null;
      MobileSimCallService.activeCallNotifier.value = null;
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(_simChannel, (call) async {
            calls.add(call);
            final args = call.arguments is Map
                ? Map<dynamic, dynamic>.from(call.arguments as Map)
                : <dynamic, dynamic>{};
            switch (call.method) {
              case 'getActiveCall':
                return current == null
                    ? null
                    : Map<String, dynamic>.from(current!);
              case 'setMuted':
                if (current == null) return null;
                current!['muted'] = args['muted'] == true;
                return Map<String, dynamic>.from(current!);
              case 'setSpeakerphone':
                if (current == null) return null;
                current!['speakerOn'] = args['enabled'] == true;
                return Map<String, dynamic>.from(current!);
              case 'endCall':
                return true;
              case 'requestEndCallPermission':
                if (current != null) {
                  current!['canEndCall'] = true;
                  current!['canRequestEndCall'] = false;
                }
                return true;
              default:
                return null;
            }
          });
    });

    tearDown(() {
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(_simChannel, null);
      MobileSimCallService.activeCallNotifier.value = null;
    });

    test(
      'refreshActiveCall mirrors and clears the native active call',
      () async {
        current = _activeCallMap();
        await MobileSimCallService.refreshActiveCall();
        expect(MobileSimCallService.activeCall?.callId, 'SIM_123_abcd');

        current = null;
        await MobileSimCallService.refreshActiveCall();
        expect(MobileSimCallService.activeCall, isNull);
      },
    );

    test('mute and speaker mirror the native call response', () async {
      current = _activeCallMap();
      await MobileSimCallService.refreshActiveCall();

      expect(await MobileSimCallService.setMuted(true), isTrue);
      expect(calls.last.method, 'setMuted');
      expect((calls.last.arguments as Map)['muted'], isTrue);
      expect(MobileSimCallService.activeCall?.muted, isTrue);

      expect(await MobileSimCallService.setSpeakerphone(true), isTrue);
      expect(calls.last.method, 'setSpeakerphone');
      expect((calls.last.arguments as Map)['enabled'], isTrue);
      expect(MobileSimCallService.activeCall?.speakerOn, isTrue);
    });

    test(
      'endCall targets the active call and reports native acceptance',
      () async {
        current = _activeCallMap();
        await MobileSimCallService.refreshActiveCall();

        expect(await MobileSimCallService.endCall(), isTrue);
        expect(calls.last.method, 'endCall');
        expect((calls.last.arguments as Map)['callId'], 'SIM_123_abcd');
      },
    );

    test('permission request refreshes the updated capabilities', () async {
      current = _activeCallMap(canEndCall: false, canRequestEndCall: true);
      await MobileSimCallService.refreshActiveCall();
      expect(MobileSimCallService.activeCall?.canEndCall, isFalse);
      expect(MobileSimCallService.activeCall?.canRequestEndCall, isTrue);

      expect(await MobileSimCallService.requestEndCallPermission(), isTrue);
      expect(MobileSimCallService.activeCall?.canEndCall, isTrue);
      expect(MobileSimCallService.activeCall?.canRequestEndCall, isFalse);
    });

    test('native platform failures return false instead of throwing', () async {
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(_simChannel, (call) async {
            throw PlatformException(code: 'DEVICE_ERROR', message: 'failed');
          });

      expect(await MobileSimCallService.setMuted(true), isFalse);
      expect(await MobileSimCallService.setSpeakerphone(true), isFalse);
      expect(await MobileSimCallService.endCall(callId: 'SIM_1'), isFalse);
      expect(await MobileSimCallService.requestEndCallPermission(), isFalse);
    });
  });
}
