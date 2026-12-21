import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/core/constants/api_endpoints.dart';
import 'package:mobile/core/network/api_exceptions.dart';
import 'package:mobile/features/auth/data/auth_repository.dart';
import 'package:mobile/features/auth/models/auth_token_model.dart';
import 'package:mobile/features/auth/presentation/login_screen.dart';
import 'package:mobile/features/auth/providers/auth_provider.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

class _FakeAuthRepository extends AuthRepository {
  _FakeAuthRepository({this.loginResult, this.loginError});

  final AuthTokenModel? loginResult;
  final Object? loginError;

  @override
  Future<AuthTokenModel> login(String username, String password) async {
    if (loginError != null) throw loginError!;
    return loginResult!;
  }

  @override
  Future<void> logout() async {}
}

Future<void> _pumpLogin(WidgetTester tester, AuthProvider provider) async {
  await tester.pumpWidget(
    ChangeNotifierProvider<AuthProvider>.value(
      value: provider,
      child: const MaterialApp(home: LoginScreen()),
    ),
  );
  await tester.pumpAndSettle();

  final fields = find.byType(TextFormField);
  await tester.enterText(fields.at(0), 'admin');
  await tester.enterText(fields.at(1), 'password');
  await tester.pump();

  final loginButton = find.widgetWithText(ElevatedButton, 'Login');
  await tester.ensureVisible(loginButton);
  await tester.tap(loginButton);
  await tester.pump();
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    ApiEndpoints.baseUrl = 'http://127.0.0.1:8000';
  });

  tearDown(() {
    ApiEndpoints.baseUrl = ApiEndpoints.liveServerBaseUrl;
  });

  testWidgets('shows the real login error instead of silently resetting', (
    tester,
  ) async {
    final provider = AuthProvider(
      repository: _FakeAuthRepository(
        loginError: UnauthorizedException(
          'Incorrect username/email or password',
        ),
      ),
    );

    await _pumpLogin(tester, provider);
    await tester.pumpAndSettle();

    expect(provider.status, AuthStatus.unauthenticated);
    expect(find.text('Incorrect username/email or password'), findsOneWidget);
  });

  testWidgets('exposes Live Server preset from build config and saves it', (
    tester,
  ) async {
    final originalLiveServer = ApiEndpoints.liveServerBaseUrl;
    ApiEndpoints.liveServerBaseUrl = 'https://live.example.test';
    addTearDown(() {
      ApiEndpoints.liveServerBaseUrl = originalLiveServer;
      ApiEndpoints.baseUrl = originalLiveServer;
    });
    final provider = AuthProvider(repository: _FakeAuthRepository());

    await tester.pumpWidget(
      ChangeNotifierProvider<AuthProvider>.value(
        value: provider,
        child: const MaterialApp(home: LoginScreen()),
      ),
    );
    await tester.pumpAndSettle();

    await tester.tap(find.byTooltip('Server Settings'));
    await tester.pumpAndSettle();

    expect(find.text('Live Server'), findsOneWidget);
    await tester.tap(find.text('Live Server'));
    await tester.pump();

    final serverField = tester.widget<TextField>(find.byType(TextField).last);
    expect(serverField.controller!.text, 'https://live.example.test');

    await tester.tap(find.text('Save'));
    await tester.pumpAndSettle();

    expect(ApiEndpoints.baseUrl, 'https://live.example.test');
    expect(ApiEndpoints.apiPrefix, 'https://live.example.test/api');
  });

  testWidgets('hides Live Server preset when build config is absent', (
    tester,
  ) async {
    final originalLiveServer = ApiEndpoints.liveServerBaseUrl;
    ApiEndpoints.liveServerBaseUrl = '';
    addTearDown(() {
      ApiEndpoints.liveServerBaseUrl = originalLiveServer;
      ApiEndpoints.baseUrl = originalLiveServer;
    });
    final provider = AuthProvider(repository: _FakeAuthRepository());

    await tester.pumpWidget(
      ChangeNotifierProvider<AuthProvider>.value(
        value: provider,
        child: const MaterialApp(home: LoginScreen()),
      ),
    );
    await tester.pumpAndSettle();

    await tester.tap(find.byTooltip('Server Settings'));
    await tester.pumpAndSettle();

    expect(find.text('Live Server'), findsNothing);
  });

  testWidgets('opens the two-factor dialog when the server sends a challenge', (
    tester,
  ) async {
    final provider = AuthProvider(
      repository: _FakeAuthRepository(
        loginResult: AuthTokenModel(
          accessToken: '',
          tokenType: 'bearer',
          twoFactorRequired: true,
          challengeToken: 'challenge-abc',
        ),
      ),
    );

    await _pumpLogin(tester, provider);
    await tester.pumpAndSettle();

    expect(provider.status, AuthStatus.unauthenticated);
    expect(find.text('Two-factor verification'), findsOneWidget);
    expect(find.text('Verify'), findsOneWidget);
  });
}
