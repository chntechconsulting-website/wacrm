import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/core/network/api_exceptions.dart';
import 'package:mobile/features/auth/data/auth_repository.dart';
import 'package:mobile/features/auth/models/auth_token_model.dart';
import 'package:mobile/features/auth/models/user_model.dart';
import 'package:mobile/features/auth/providers/auth_provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

class _FakeAuthRepository extends AuthRepository {
  _FakeAuthRepository({
    this.loginResult,
    this.loginError,
    this.verifyResult,
    this.verifyError,
  });

  final AuthTokenModel? loginResult;
  final Object? loginError;
  AuthTokenModel? verifyResult;
  Object? verifyError;
  int verifyCalls = 0;

  @override
  Future<AuthTokenModel> login(String username, String password) async {
    if (loginError != null) throw loginError!;
    return loginResult!;
  }

  @override
  Future<AuthTokenModel> verifyTwoFactor(
    String challengeToken,
    String code,
  ) async {
    verifyCalls++;
    if (verifyError != null) throw verifyError!;
    return verifyResult!;
  }

  @override
  Future<void> logout() async {}
}

UserModel _user() => UserModel(
  id: 1,
  username: 'admin',
  role: 'ADMIN',
  name: 'System Admin',
  email: 'admin@company.com',
  status: 'ACTIVE',
  isActive: true,
);

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() {
    SharedPreferences.setMockInitialValues({});
  });

  test(
    '2FA challenge keeps the login screen mounted (never enters loading)',
    () async {
      final repo = _FakeAuthRepository(
        loginResult: AuthTokenModel(
          accessToken: '',
          tokenType: 'bearer',
          twoFactorRequired: true,
          challengeToken: 'challenge-abc',
        ),
      );
      final provider = AuthProvider(repository: repo);
      final statuses = <AuthStatus>[];
      provider.addListener(() => statuses.add(provider.status));

      final success = await provider.login('admin', 'password');

      expect(success, isFalse);
      expect(provider.twoFactorRequired, isTrue);
      expect(provider.status, AuthStatus.unauthenticated);
      expect(provider.currentUser, isNull);
      expect(statuses, isNot(contains(AuthStatus.loading)));
    },
  );

  test(
    'wrong password returns the backend message instead of a silent reset',
    () async {
      final repo = _FakeAuthRepository(
        loginError: UnauthorizedException(
          'Incorrect username/email or password',
        ),
      );
      final provider = AuthProvider(repository: repo);
      final statuses = <AuthStatus>[];
      provider.addListener(() => statuses.add(provider.status));

      final success = await provider.login('admin', 'wrong');

      expect(success, isFalse);
      expect(provider.status, AuthStatus.unauthenticated);
      expect(
        provider.errorMessage,
        contains('Incorrect username/email or password'),
      );
      expect(statuses, isNot(contains(AuthStatus.loading)));
    },
  );

  test(
    'verifyTwoFactor completes the session and clears the challenge',
    () async {
      final repo = _FakeAuthRepository(
        loginResult: AuthTokenModel(
          accessToken: '',
          tokenType: 'bearer',
          twoFactorRequired: true,
          challengeToken: 'challenge-abc',
        ),
        verifyResult: AuthTokenModel(
          accessToken: 'jwt-token',
          tokenType: 'bearer',
          user: _user(),
        ),
      );
      final provider = AuthProvider(repository: repo);

      await provider.login('admin', 'password');
      final success = await provider.verifyTwoFactor('123456');

      expect(success, isTrue);
      expect(provider.status, AuthStatus.authenticated);
      expect(provider.currentUser?.username, 'admin');
      expect(provider.twoFactorRequired, isFalse);
      expect(repo.verifyCalls, 1);
    },
  );

  test('a rejected code keeps the challenge so the user can retry', () async {
    final repo = _FakeAuthRepository(
      loginResult: AuthTokenModel(
        accessToken: '',
        tokenType: 'bearer',
        twoFactorRequired: true,
        challengeToken: 'challenge-abc',
      ),
      verifyError: UnauthorizedException(
        'That authentication code is not valid.',
      ),
    );
    final provider = AuthProvider(repository: repo);

    await provider.login('admin', 'password');
    final success = await provider.verifyTwoFactor('000000');

    expect(success, isFalse);
    expect(provider.twoFactorRequired, isTrue);
    expect(provider.errorMessage, contains('not valid'));
    expect(provider.status, AuthStatus.unauthenticated);
  });
}
