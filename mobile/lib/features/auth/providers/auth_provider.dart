import 'package:flutter/material.dart';

import '../../../core/constants/api_endpoints.dart';
import '../../../core/network/api_client.dart';
import '../../../core/network/api_exceptions.dart';
import '../../../core/network/token_storage.dart';
import '../../../core/services/mobile_remote_call_service.dart';
import '../../../core/services/office_sim_service.dart';
import '../data/auth_repository.dart';
import '../models/user_model.dart';

enum AuthStatus { uninitialized, authenticated, unauthenticated, loading }

class AuthProvider extends ChangeNotifier {
  final AuthRepository _repository;
  UserModel? _currentUser;
  AuthStatus _status = AuthStatus.uninitialized;
  String? _errorMessage;
  String? _twoFactorChallengeToken;
  bool _loggingOut = false;

  UserModel? get currentUser => _currentUser;
  AuthStatus get status => _status;
  bool get isAuthenticated =>
      _status == AuthStatus.authenticated && _currentUser != null;
  String? get errorMessage => _errorMessage;

  /// True after a password login when the account still needs its TOTP code.
  bool get twoFactorRequired => _twoFactorChallengeToken != null;

  AuthProvider({AuthRepository? repository})
      : _repository = repository ?? AuthRepository() {
    // Register global unauthorized (401) listener. Only an active, fully
    // authenticated session should be signed out: startup (`/auth/me`), login
    // and logout requests handle their own 401 responses, and reacting to a
    // 401 while already unauthenticated/logging out caused an endless
    // splash -> login flicker loop.
    ApiClient().onUnauthorized = () {
      if (_status == AuthStatus.authenticated && !_loggingOut) {
        logout();
      }
    };
  }

  Future<void> initAuth() async {
    _status = AuthStatus.loading;
    notifyListeners();

    final savedUrl = await TokenStorage.getServerUrl();
    final normalizedSaved = ApiEndpoints.normalizeServerUrl(savedUrl ?? '');
    if (normalizedSaved.isNotEmpty &&
        !normalizedSaved.contains('10.0.2.2')) {
      ApiEndpoints.baseUrl = normalizedSaved;
    } else {
      ApiEndpoints.baseUrl = ApiEndpoints.liveServerBaseUrl;
      if (ApiEndpoints.liveServerBaseUrl.isNotEmpty) {
        await TokenStorage.saveServerUrl(ApiEndpoints.liveServerBaseUrl);
      }
    }

    final token = await TokenStorage.getToken();
    final cachedUser = await TokenStorage.getUserData();

    if (token != null && token.isNotEmpty) {
      if (cachedUser != null) {
        _currentUser = UserModel.fromJson(cachedUser);
      }
      try {
        _currentUser = await _repository.getMe();
        _status = AuthStatus.authenticated;
      } catch (e) {
        // If token invalid, unauthenticate; if network error, keep cached user
        if (e.toString().contains('401') || e.toString().contains('expired')) {
          await TokenStorage.clearSession();
          try {
            await MobileRemoteCallService.instance.clearLocalSession();
          } catch (_) {}
          await OfficeSimService.clearLocalCache();
          _currentUser = null;
          _status = AuthStatus.unauthenticated;
        } else if (_currentUser != null) {
          _status = AuthStatus.authenticated;
        } else {
          _status = AuthStatus.unauthenticated;
        }
      }
    } else {
      _status = AuthStatus.unauthenticated;
    }

    notifyListeners();
  }

  Future<bool> login(
    String username,
    String password, {
    bool rememberMe = true,
  }) async {
    // Do NOT switch the global auth status to `loading` here. AuthGate renders
    // the startup loader for that status, which unmounts the login screen
    // before the result arrives. The login screen tracks its own submitting
    // state so it stays mounted and can show errors or the 2FA step.
    _errorMessage = null;
    _twoFactorChallengeToken = null;
    notifyListeners();

    try {
      final tokenModel = await _repository.login(username, password);

      // The password was accepted. Remember the identifier for the next
      // sign-in even when a second factor is still required.
      if (rememberMe) {
        await TokenStorage.saveRememberedUsername(username);
      }

      if (tokenModel.twoFactorRequired) {
        final challenge = tokenModel.challengeToken;
        if (challenge == null || challenge.isEmpty) {
          _errorMessage = 'Two-factor authentication is required, but the server did not return a challenge. Please try again.';
          _status = AuthStatus.unauthenticated;
          notifyListeners();
          return false;
        }
        _twoFactorChallengeToken = challenge;
        _status = AuthStatus.unauthenticated;
        notifyListeners();
        return false;
      }

      final user = tokenModel.user;
      if (user == null) {
        throw ApiException('The server did not return a valid user session.');
      }

      _currentUser = user;
      _status = AuthStatus.authenticated;

      notifyListeners();
      return true;
    } catch (e) {
      _errorMessage = e.toString().replaceAll('ApiException: ', '');
      _status = AuthStatus.unauthenticated;
      notifyListeners();
      return false;
    }
  }

  /// Completes a password login that returned a 2FA challenge.
  Future<bool> verifyTwoFactor(String code) async {
    final challenge = _twoFactorChallengeToken;
    if (challenge == null || challenge.isEmpty) {
      _errorMessage = 'Your sign-in session expired. Please sign in again.';
      notifyListeners();
      return false;
    }

    _errorMessage = null;
    notifyListeners();

    try {
      final tokenModel = await _repository.verifyTwoFactor(challenge, code);
      final user = tokenModel.user;
      if (user == null) {
        throw ApiException('The server did not return a valid user session.');
      }

      _currentUser = user;
      _twoFactorChallengeToken = null;
      _status = AuthStatus.authenticated;
      notifyListeners();
      return true;
    } catch (e) {
      _errorMessage = e.toString().replaceAll('ApiException: ', '');
      _status = AuthStatus.unauthenticated;
      notifyListeners();
      return false;
    }
  }

  /// Abandons the pending two-factor challenge and returns to the password
  /// step. Called when the user closes the verification dialog.
  void cancelTwoFactor() {
    _twoFactorChallengeToken = null;
    _errorMessage = null;
    notifyListeners();
  }

  Future<void> logout() async {
    if (_loggingOut) return;
    _loggingOut = true;
    _status = AuthStatus.loading;
    notifyListeners();

    try {
      // Revoke this phone for remote calling while the session token is still
      // valid, then clear the local session and Office SIM cache.
      try {
        await MobileRemoteCallService.instance.handleLogout();
      } catch (_) {}
      await _repository.logout();
      try {
        await OfficeSimService.clearLocalCache();
      } catch (_) {}
    } finally {
      _currentUser = null;
      _twoFactorChallengeToken = null;
      _status = AuthStatus.unauthenticated;
      _loggingOut = false;
      notifyListeners();
    }
  }

  void updateServerUrl(String newUrl) {
    final url = ApiEndpoints.normalizeServerUrl(newUrl);
    ApiEndpoints.baseUrl = url;
    TokenStorage.saveServerUrl(url);
    notifyListeners();
  }
}
