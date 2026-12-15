import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/features/auth/models/auth_token_model.dart';

void main() {
  group('AuthTokenModel', () {
    test('parses a normal password session', () {
      final model = AuthTokenModel.fromJson({
        'access_token': 'jwt-token',
        'token_type': 'bearer',
        'user': {
          'id': 9,
          'username': 'chnm040',
          'role': 'SALES_EXECUTIVE',
          'name': 'Sales Rep',
          'email': 'rep@company.com',
          'is_active': true,
        },
      });

      expect(model.twoFactorRequired, isFalse);
      expect(model.challengeToken, isNull);
      expect(model.hasSession, isTrue);
      expect(model.user?.username, 'chnm040');
      expect(model.user?.role, 'SALES_EXECUTIVE');
    });

    test('parses a 2FA challenge without persisting a session', () {
      final model = AuthTokenModel.fromJson({
        'access_token': null,
        'token_type': 'bearer',
        'user': null,
        'two_factor_required': true,
        'challenge_token': 'challenge-abc',
      });

      expect(model.twoFactorRequired, isTrue);
      expect(model.challengeToken, 'challenge-abc');
      expect(model.accessToken, isEmpty);
      expect(model.user, isNull);
      expect(model.hasSession, isFalse);
    });

    test('never treats an empty token as a usable session', () {
      final model = AuthTokenModel.fromJson({
        'access_token': '',
        'user': {'id': 1, 'username': 'admin'},
      });

      expect(model.hasSession, isFalse);
    });
  });
}
