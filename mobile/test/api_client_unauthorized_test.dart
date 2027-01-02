import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/core/network/api_client.dart';
import 'package:mobile/core/network/api_exceptions.dart';
import 'package:mobile/core/network/token_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() async {
    SharedPreferences.setMockInitialValues({});
    await TokenStorage.saveToken('expired-token');
    ApiClient().debugSetHttpClient(
      MockClient((request) async {
        return http.Response(
          jsonEncode({'detail': 'Session expired'}),
          401,
          headers: {'content-type': 'application/json'},
        );
      }),
    );
  });

  tearDown(() {
    ApiClient().onUnauthorized = null;
    ApiClient().debugSetHttpClient(null);
  });

  test('401 from /auth/logout never triggers the global unauthorized handler',
      () async {
    var unauthorizedCalls = 0;
    ApiClient().onUnauthorized = () {
      unauthorizedCalls++;
    };

    await expectLater(
      ApiClient().post('https://example.test/api/auth/logout'),
      throwsA(isA<UnauthorizedException>()),
    );

    expect(unauthorizedCalls, 0);
  });

  test('401 from a normal endpoint still triggers the global handler',
      () async {
    var unauthorizedCalls = 0;
    ApiClient().onUnauthorized = () {
      unauthorizedCalls++;
    };

    await expectLater(
      ApiClient().get('https://example.test/api/leads'),
      throwsA(isA<UnauthorizedException>()),
    );

    expect(unauthorizedCalls, 1);
  });
}
