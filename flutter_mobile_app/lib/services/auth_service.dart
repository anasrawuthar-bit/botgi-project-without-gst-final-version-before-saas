import 'outbox.dart';
import 'work_snapshot.dart';
import 'notification_service.dart';
import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;

import '../config/app_config.dart';
import '../utils/app_exceptions.dart';
import 'api_client.dart';
import 'push_messaging_service.dart';
import 'token_store.dart';

class AuthService extends ChangeNotifier {
  AuthService(this._tokenStore) {
    _apiClient = ApiClient(
      onUnauthorized: () async {
        await logout(expired: true);
      },
    );
  }

  final TokenStore _tokenStore;
  late final ApiClient _apiClient;
  String? _accessToken;
  Map<String, dynamic>? _currentUser;
  bool _sessionExpired = false;
  bool _isLoggingOut = false;

  ApiClient get apiClient => _apiClient;
  Map<String, dynamic>? get currentUser => _currentUser;
  String? get accessToken => _accessToken;
  bool get isAuthenticated => _accessToken != null && _accessToken!.isNotEmpty;
  bool get isSessionExpired => _sessionExpired;

  void clearSessionExpired() {
    _sessionExpired = false;
  }

  Future<bool> restoreWorkerSession() async {
    if(!await _tokenStore.getKeepSignedIn())return false;
    _accessToken=await _tokenStore.readToken();
    _currentUser=await _tokenStore.readUser();
    return isAuthenticated && _currentUser?['id']!=null;
  }

  Future<bool> restoreSession() async {
    final keepSignedIn = await _tokenStore.getKeepSignedIn();
    if (!keepSignedIn) {
      await _tokenStore.clearToken();
      await _tokenStore.clearUser();
      return false;
    }

    final token = await _tokenStore.readToken();
    if (token == null || token.isEmpty) {
      return false;
    }

    _accessToken = token;
    _currentUser = await _tokenStore.readUser();
    notifyListeners();

    // Verify/refresh session profile in the background without blocking offline startup.
    // Note: ApiClient.onUnauthorized handles real 401 token invalidation automatically.
    unawaited(() async {
      try {
        await fetchMe();
        notifyListeners();
      } catch (_) {
        // Offline / server down / timeout: keep user signed in cleanly!
      }
    }());

    return true;
  }

  Future<void> login({
    required String username,
    required String password,
    bool keepSignedIn = true,
  }) async {
    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/login/');
    final response = await _apiClient.post(
      uri,
      headers: {'Content-Type': 'application/json'},
      body: jsonEncode({'username': username, 'password': password}),
      isAuthRequest: true,
    );

    final body = ApiClient.safeJsonDecode(response.body);
    final token = (body['access_token'] ?? '').toString();
    if (token.isEmpty) {
      throw const AppException(
        message: 'Access token missing from login response.',
        type: AppExceptionType.validation,
      );
    }

    _accessToken = token;
    _currentUser = body['user'] is Map<String, dynamic>
        ? (body['user'] as Map<String, dynamic>)
        : null;
    await _tokenStore.setKeepSignedIn(keepSignedIn);
    if (keepSignedIn) {
      await _tokenStore.saveToken(token);
      if (_currentUser != null) {
        await _tokenStore.saveUser(_currentUser!);
      }
    } else {
      await _tokenStore.clearToken();
      await _tokenStore.clearUser();
    }
    _sessionExpired = false;
    notifyListeners();
  }

  Future<void> loginWithQrToken({
    required String token,
    String? deviceName,
  }) async {
    String tokenToSubmit = token.trim();
    String? detectedServerUrl;

    if (tokenToSubmit.startsWith('{') && tokenToSubmit.endsWith('}')) {
      try {
        final parsed = jsonDecode(tokenToSubmit);
        if (parsed is Map) {
          if (parsed['token'] != null) {
            tokenToSubmit = parsed['token'].toString().trim();
          }
          if (parsed['server_url'] != null) {
            final raw = parsed['server_url'].toString().trim();
            if (raw.isNotEmpty) {
              detectedServerUrl = AppConfig.normalizeBaseUrl(raw);
            }
          }
        }
      } catch (_) {}
    }

    if (detectedServerUrl != null && detectedServerUrl.isNotEmpty) {
      await AppConfig.setMode(AppConfig.customMode);
      await AppConfig.setCustomBaseUrl(detectedServerUrl);
    }

    // Ensure baseUrl is not an unreachable local LAN address
    if (AppConfig.baseUrl.contains('192.168.') ||
        AppConfig.baseUrl.contains('10.0.2.2') ||
        AppConfig.baseUrl.contains('127.0.0.1') ||
        AppConfig.baseUrl.contains(':3000')) {
      await AppConfig.resetToDefault();
    }

    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/qr-login/');
    final payload = <String, dynamic>{
      'token': tokenToSubmit,
      'device_name': deviceName ?? 'Android Technician Device',
    };

    final response = await _apiClient.post(
      uri,
      headers: {'Content-Type': 'application/json'},
      body: jsonEncode(payload),
      timeout: const Duration(seconds: 12),
      isAuthRequest: true,
    );

    final body = ApiClient.safeJsonDecode(response.body);
    final accessToken = (body['access_token'] ?? '').toString();
    if (accessToken.isEmpty) {
      throw const AppException(
        message: 'Access token missing from QR login response.',
        type: AppExceptionType.validation,
      );
    }

    _accessToken = accessToken;
    _currentUser = body['user'] is Map<String, dynamic>
        ? (body['user'] as Map<String, dynamic>)
        : null;
    await _tokenStore.setKeepSignedIn(true);
    await _tokenStore.saveToken(accessToken);
    if (_currentUser != null) {
      await _tokenStore.saveUser(_currentUser!);
    }
    _sessionExpired = false;
    notifyListeners();
  }

  Future<Map<String, dynamic>> fetchMe() async {
    final response = await _apiClient.get(
      Uri.parse('${AppConfig.baseUrl}/api/mobile/me/'),
      headers: _authHeaders(),
    );
    final body = ApiClient.safeJsonDecode(response.body);

    final user = body['user'];
    if (user is! Map<String, dynamic>) {
      throw const AppException(
        message: 'Invalid user response received from server.',
        type: AppExceptionType.validation,
      );
    }
    _currentUser = user;
    if (await _tokenStore.getKeepSignedIn()) {
      await _tokenStore.saveUser(user);
    }
    return user;
  }

  Future<void> changePassword({
    required String currentPassword,
    required String newPassword,
    required String confirmPassword,
  }) async {
    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/change-password/');
    final payload = {
      'current_password': currentPassword,
      'new_password': newPassword,
      'confirm_password': confirmPassword,
    };

    final response = await _apiClient.post(
      uri,
      headers: _authHeaders(),
      body: jsonEncode(payload),
    );

    final body = ApiClient.safeJsonDecode(response.body);
    if (response.statusCode >= 400 || body['ok'] != true) {
      final msg = body['message'] ?? body['error'] ?? 'Failed to update password.';
      throw AppException(
        message: msg.toString(),
        type: AppExceptionType.validation,
      );
    }
  }

  Future<void> logout({bool expired = false}) async {
    if (_isLoggingOut) return;
    _isLoggingOut = true;
    Outbox.instance.detach();
    unawaited(WorkSnapshot.clear(this));
    _sessionExpired = expired;
    final token = _accessToken;
    final fcmToken = await PushMessagingService.instance.getKnownToken();
    _accessToken = null;
    _currentUser = null;
    PushMessagingService.instance.detachSession();
    await NotificationService.instance.resetSession();

    try {
      await _tokenStore.clearToken();
      await _tokenStore.clearUser();
      await PushMessagingService.instance.clearCachedTokenOnLogout();
      if (token != null && token.isNotEmpty) {
        try {
          final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/logout/');
          await http.post(
            uri,
            headers: {
              'Content-Type': 'application/json',
              'Authorization': 'Bearer $token',
            },
            body: fcmToken != null && fcmToken.isNotEmpty
                ? jsonEncode({'fcm_token': fcmToken})
                : null,
          ).timeout(const Duration(seconds: 4));
        } catch (_) {
          // Proceed with local logout even if network request fails or times out
        }
      }
    } finally {
      _isLoggingOut = false;
      notifyListeners();
    }
  }

  Map<String, String> authHeaders() => _authHeaders();

  Map<String, String> _authHeaders() {
    if (_accessToken == null || _accessToken!.isEmpty) {
      return {'Content-Type': 'application/json'};
    }
    return {
      'Content-Type': 'application/json',
      'Authorization': 'Bearer $_accessToken',
    };
  }
}
