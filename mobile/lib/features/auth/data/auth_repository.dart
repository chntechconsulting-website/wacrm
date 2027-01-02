import '../../../core/constants/api_endpoints.dart';
import '../../../core/network/api_client.dart';
import '../../../core/network/api_exceptions.dart';
import '../../../core/network/token_storage.dart';
import '../models/auth_token_model.dart';
import '../models/user_model.dart';

class AuthRepository {
  final ApiClient _client = ApiClient();

  Future<AuthTokenModel> login(String username, String password) async {
    final response = await _client.post(
      ApiEndpoints.login,
      body: {'username': username.trim(), 'password': password},
    );

    final tokenModel = AuthTokenModel.fromJson(response);
    if (tokenModel.twoFactorRequired) {
      // No CRM session is issued until the authenticator/recovery code is
      // verified, so never persist an empty token or user.
      return tokenModel;
    }

    await _persistSession(tokenModel);
    return tokenModel;
  }

  Future<AuthTokenModel> verifyTwoFactor(
    String challengeToken,
    String code,
  ) async {
    final response = await _client.post(
      ApiEndpoints.verifyTwoFactor,
      body: {'challenge_token': challengeToken, 'code': code.trim()},
    );

    final tokenModel = AuthTokenModel.fromJson(response);
    await _persistSession(tokenModel);
    return tokenModel;
  }

  Future<void> _persistSession(AuthTokenModel tokenModel) async {
    final user = tokenModel.user;
    if (!tokenModel.hasSession || user == null) {
      throw ApiException(
        'The server did not return a valid session. Please try again.',
      );
    }
    await TokenStorage.saveToken(tokenModel.accessToken);
    await TokenStorage.saveUserData(user.toJson());
  }

  Future<UserModel> getMe() async {
    final response = await _client.get(ApiEndpoints.me);
    final user = UserModel.fromJson(response);
    await TokenStorage.saveUserData(user.toJson());
    return user;
  }

  Future<void> logout() async {
    try {
      final token = await TokenStorage.getToken();
      if (token != null && token.isNotEmpty) {
        await _client.post(ApiEndpoints.logout);
      }
    } catch (_) {
      // Ignore network/auth errors on logout to ensure local session is cleared
    } finally {
      await TokenStorage.clearSession();
    }
  }
}
