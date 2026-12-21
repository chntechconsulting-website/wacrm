import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/core/services/mobile_sim_call_service.dart';
import 'package:mobile/features/calls/presentation/in_call_screen.dart';

const MethodChannel _simChannel = MethodChannel('com.wacrm.mobile/sim_call');

Map<String, dynamic> _callMap({
  String callId = 'SIM_TEST_1',
  String phone = '9344640682',
  String? contactName = 'Test Customer',
  String? simLabel = 'Airtel FastLane',
  String callState = 'OFFHOOK',
  bool canEndCall = true,
  bool canRequestEndCall = false,
  bool muted = false,
  bool speakerOn = false,
}) {
  final now = DateTime.now().toUtc().millisecondsSinceEpoch;
  return <String, dynamic>{
    'callId': callId,
    'phone': phone,
    'contactName': contactName,
    'simLabel': simLabel,
    'simPhoneNumber': '+919111122233',
    'simSlot': 0,
    'subscriptionId': 1,
    'isRemoteCall': false,
    'startAt': now - 20000,
    'offhookAt': callState == 'OFFHOOK' ? now - 12000 : null,
    'callState': callState,
    'canEndCall': canEndCall,
    'canRequestEndCall': canRequestEndCall,
    'canMute': true,
    'canSpeaker': true,
    'muted': muted,
    'speakerOn': speakerOn,
  };
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  late List<MethodCall> calls;
  Map<String, dynamic>? currentMap;

  setUp(() {
    calls = <MethodCall>[];
    currentMap = null;
    MobileSimCallService.activeCallNotifier.value = null;
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(_simChannel, (call) async {
          calls.add(call);
          final args = call.arguments is Map
              ? Map<dynamic, dynamic>.from(call.arguments as Map)
              : <dynamic, dynamic>{};
          switch (call.method) {
            case 'getActiveCall':
              return currentMap == null
                  ? null
                  : Map<String, dynamic>.from(currentMap!);
            case 'setMuted':
              if (currentMap == null) return null;
              currentMap!['muted'] = args['muted'] == true;
              return Map<String, dynamic>.from(currentMap!);
            case 'setSpeakerphone':
              if (currentMap == null) return null;
              currentMap!['speakerOn'] = args['enabled'] == true;
              return Map<String, dynamic>.from(currentMap!);
            case 'endCall':
              return true;
            case 'requestEndCallPermission':
              if (currentMap != null) {
                currentMap!['canEndCall'] = true;
                currentMap!['canRequestEndCall'] = false;
              }
              return true;
            default:
              return null;
          }
        });
    MobileSimCallService.attach(onCallEnded: (_) async {});
  });

  tearDown(() {
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(_simChannel, null);
    MobileSimCallService.activeCallNotifier.value = null;
  });

  testWidgets('InCallScreen renders dark identity, status and real controls', (
    tester,
  ) async {
    final call = MobileActiveCall.fromMap(_callMap());
    await tester.pumpWidget(
      MaterialApp(
        home: InCallScreen(call: call, onMinimize: () {}),
      ),
    );

    expect(find.text('Test Customer'), findsOneWidget);
    expect(find.text('9344640682'), findsOneWidget);
    expect(find.text('Airtel FastLane • Mobile SIM'), findsOneWidget);
    expect(find.text('In call'), findsOneWidget);
    expect(find.text('Mute'), findsOneWidget);
    expect(find.text('Speaker'), findsOneWidget);
    expect(find.text('End call'), findsOneWidget);
    expect(find.byTooltip('Minimize call screen'), findsOneWidget);
    // Unsupported mockup controls are omitted.
    expect(find.text('Keypad'), findsNothing);
    expect(find.text('Record'), findsNothing);
    expect(find.text('Add call'), findsNothing);

    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('overlay mirrors mute, speaker, minimize, restore and end', (
    tester,
  ) async {
    currentMap = _callMap();
    await MobileSimCallService.refreshActiveCall();
    await tester.pumpWidget(
      MaterialApp(
        builder: (context, child) =>
            MobileSimCallOverlay(child: child ?? const SizedBox.shrink()),
        home: const Scaffold(body: Text('Home')),
      ),
    );
    await tester.pump();

    expect(find.text('Test Customer'), findsOneWidget);
    expect(find.text('In call'), findsOneWidget);

    await tester.tap(find.text('Mute'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
    final muteCall = calls.lastWhere((c) => c.method == 'setMuted');
    expect((muteCall.arguments as Map)['muted'], isTrue);
    expect(find.text('Muted'), findsOneWidget);

    await tester.tap(find.text('Speaker'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
    final speakerCall = calls.lastWhere((c) => c.method == 'setSpeakerphone');
    expect((speakerCall.arguments as Map)['enabled'], isTrue);

    await tester.tap(find.byTooltip('Minimize call screen'));
    await tester.pump();
    expect(find.byType(MinimizedCallPill), findsOneWidget);
    expect(find.text('Home'), findsOneWidget);
    expect(find.textContaining('Test Customer'), findsOneWidget);

    await tester.tap(find.byTooltip('Return to call screen'));
    await tester.pump();
    expect(find.byType(InCallScreen), findsOneWidget);
    expect(find.text('End call'), findsOneWidget);

    await tester.tap(find.text('End call'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
    final endCall = calls.lastWhere((c) => c.method == 'endCall');
    expect((endCall.arguments as Map)['callId'], 'SIM_TEST_1');

    MobileSimCallService.activeCallNotifier.value = null;
    await tester.pump();
    expect(find.byType(InCallScreen), findsNothing);
    expect(find.byType(MinimizedCallPill), findsNothing);
    expect(find.text('Home'), findsOneWidget);

    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets(
    'offers the real permission request when end call is unavailable',
    (tester) async {
      currentMap = _callMap(canEndCall: false, canRequestEndCall: true);
      await MobileSimCallService.refreshActiveCall();
      await tester.pumpWidget(
        MaterialApp(
          builder: (context, child) =>
              MobileSimCallOverlay(child: child ?? const SizedBox.shrink()),
          home: const Scaffold(body: Text('Home')),
        ),
      );
      await tester.pump();

      expect(find.text('End call'), findsNothing);
      expect(
        find.text('Allow call controls to end this call from WACRM.'),
        findsOneWidget,
      );
      expect(find.text('Mute'), findsOneWidget);
      expect(find.text('Speaker'), findsOneWidget);

      await tester.tap(find.text('Allow'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 50));
      expect(
        calls.where((c) => c.method == 'requestEndCallPermission').length,
        1,
      );
      expect(find.text('End call'), findsOneWidget);
      expect(
        find.text('Allow call controls to end this call from WACRM.'),
        findsNothing,
      );

      await tester.pumpWidget(const SizedBox.shrink());
    },
  );

  testWidgets(
    'server version without in-app end call hides End call honestly',
    (tester) async {
      final call = MobileActiveCall.fromMap(
        _callMap(canEndCall: false, canRequestEndCall: false),
      );
      await tester.pumpWidget(
        MaterialApp(
          home: InCallScreen(call: call, onMinimize: () {}),
        ),
      );

      expect(find.text('End call'), findsNothing);
      expect(
        find.textContaining('End this call from your Phone app.'),
        findsOneWidget,
      );
      expect(find.text('Allow'), findsNothing);
      expect(find.text('Mute'), findsOneWidget);
      expect(find.text('Speaker'), findsOneWidget);

      await tester.pumpWidget(const SizedBox.shrink());
    },
  );

  testWidgets('overlay responds to native call state events', (tester) async {
    await tester.pumpWidget(
      MaterialApp(
        builder: (context, child) =>
            MobileSimCallOverlay(child: child ?? const SizedBox.shrink()),
        home: const Scaffold(body: Text('Home')),
      ),
    );

    final payload = _callMap(callState: 'DIALING', contactName: 'Event Lead');
    var message = const StandardMethodCodec().encodeMethodCall(
      MethodCall('onCallStateChanged', payload),
    );
    await TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .handlePlatformMessage('com.wacrm.mobile/sim_call', message, (_) {});
    await tester.pump();
    expect(find.text('Event Lead'), findsOneWidget);
    expect(find.text('Calling…'), findsOneWidget);

    final connected = _callMap(callState: 'OFFHOOK', contactName: 'Event Lead');
    message = const StandardMethodCodec().encodeMethodCall(
      MethodCall('onCallStateChanged', connected),
    );
    await TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .handlePlatformMessage('com.wacrm.mobile/sim_call', message, (_) {});
    await tester.pump();
    expect(find.text('In call'), findsOneWidget);

    final ended = _callMap(callState: 'ENDED', contactName: 'Event Lead');
    message = const StandardMethodCodec().encodeMethodCall(
      MethodCall('onCallStateChanged', ended),
    );
    await TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .handlePlatformMessage('com.wacrm.mobile/sim_call', message, (_) {});
    await tester.pump();
    expect(find.byType(InCallScreen), findsNothing);
    expect(MobileSimCallService.activeCallNotifier.value, isNull);

    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('system back minimizes the call screen before popping routes', (
    tester,
  ) async {
    await tester.pumpWidget(const _BackAwareApp());
    await tester.tap(find.text('Open next'));
    await tester.pumpAndSettle();
    expect(find.text('Second Page'), findsOneWidget);

    currentMap = _callMap();
    await MobileSimCallService.refreshActiveCall();
    await tester.pump();
    expect(find.byType(InCallScreen), findsOneWidget);

    Future<void> pressBack() async {
      final message = const JSONMethodCodec().encodeMethodCall(
        const MethodCall('popRoute'),
      );
      final handled = TestDefaultBinaryMessengerBinding
          .instance
          .defaultBinaryMessenger
          .handlePlatformMessage('flutter/navigation', message, (_) {});
      await tester.pump();
      await handled;
      await tester.pump();
    }

    await pressBack();
    expect(find.byType(InCallScreen), findsNothing);
    expect(find.byType(MinimizedCallPill), findsOneWidget);
    // The first back press minimizes instead of popping the page underneath.
    expect(find.text('Second Page'), findsOneWidget);

    await pressBack();
    for (var i = 0; i < 6; i++) {
      await tester.pump(const Duration(milliseconds: 100));
    }
    expect(find.text('Second Page'), findsNothing);
    expect(find.text('Open next'), findsOneWidget);
    expect(MobileSimCallService.activeCallNotifier.value, isNotNull);

    await tester.pumpWidget(const SizedBox.shrink());
  });
}

/// Mirrors WaCrmApp's early back observer + root call overlay.
class _BackAwareApp extends StatefulWidget {
  const _BackAwareApp();

  @override
  State<_BackAwareApp> createState() => _BackAwareAppState();
}

class _BackAwareAppState extends State<_BackAwareApp>
    with WidgetsBindingObserver {
  final GlobalKey<MobileSimCallOverlayState> _overlayKey =
      GlobalKey<MobileSimCallOverlayState>();

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  Future<bool> didPopRoute() async {
    return _overlayKey.currentState?.handleBackPressed() ?? false;
  }

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      builder: (context, child) => MobileSimCallOverlay(
        key: _overlayKey,
        child: child ?? const SizedBox.shrink(),
      ),
      home: Builder(
        builder: (context) => Scaffold(
          body: Center(
            child: TextButton(
              onPressed: () {
                Navigator.of(context).push(
                  MaterialPageRoute<void>(
                    builder: (_) => const Scaffold(body: Text('Second Page')),
                  ),
                );
              },
              child: const Text('Open next'),
            ),
          ),
        ),
      ),
    );
  }
}
