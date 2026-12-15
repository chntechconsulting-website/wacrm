import 'user_model.dart';

class AuthTokenModel {
  final String accessToken;
  final String tokenType;
  final UserModel? user;

  /// True when the password was accepted but the account has TOTP two-factor
  /// authentication enabled. In that case the backend returns a short-lived
  /// challenge token and no CRM session yet.
  final bool twoFactorRequired;
  final String? challengeToken;

  AuthTokenModel({
    required this.accessToken,
    required this.tokenType,
    this.user,
    this.twoFactorRequired = false,
    this.challengeToken,
  });

  /// A usable CRM session, as opposed to a 2FA challenge response.
  bool get hasSession => accessToken.isNotEmpty && user != null;

  factory AuthTokenModel.fromJson(Map<String, dynamic> json) {
    final rawUser = json['user'];
    return AuthTokenModel(
      accessToken: (json['access_token'] ?? '').toString(),
      tokenType: (json['token_type'] ?? 'bearer').toString(),
      user: rawUser is Map
          ? UserModel.fromJson(Map<String, dynamic>.from(rawUser))
          : null,
      twoFactorRequired: json['two_factor_required'] == true,
      challengeToken: json['challenge_token']?.toString(),
    );
  }
}
