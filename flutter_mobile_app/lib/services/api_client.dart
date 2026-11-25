import 'dart:async';
import 'dart:convert';

import 'package:http/http.dart' as http;

import '../utils/app_exceptions.dart';
import 'connectivity_service.dart';

class ApiClient {
  ApiClient({
    this.defaultTimeout = const Duration(seconds: 15),
    this.onUnauthorized,
  });

  final Duration defaultTimeout;
  final Future<void> Function()? onUnauthorized;
  bool _isHandlingUnauthorized = false;

  Future<http.Response> get(
    Uri uri, {
    Map<String, String>? headers,
    Duration? timeout,
  }) async {
    return _sendRequest(
      () => http.get(uri, headers: headers),
      uri: uri,
      timeout: timeout,
    );
  }

  Future<http.Response> post(
    Uri uri, {
    Map<String, String>? headers,
    Object? body,
    Duration? timeout,
    bool isAuthRequest = false,
  }) async {
    return _sendRequest(
      () => http.post(uri, headers: headers, body: body),
      uri: uri,
      timeout: timeout,
      isAuthRequest: isAuthRequest,
    );
  }

  Future<http.Response> put(
    Uri uri, {
    Map<String, String>? headers,
    Object? body,
    Duration? timeout,
  }) async {
    return _sendRequest(
      () => http.put(uri, headers: headers, body: body),
      uri: uri,
      timeout: timeout,
    );
  }

  Future<http.Response> delete(
    Uri uri, {
    Map<String, String>? headers,
    Duration? timeout,
  }) async {
    return _sendRequest(
      () => http.delete(uri, headers: headers),
      uri: uri,
      timeout: timeout,
    );
  }

  Future<http.Response> _sendRequest(
    Future<http.Response> Function() action, {
    required Uri uri,
    Duration? timeout,
    bool isAuthRequest = false,
  }) async {
    try {
      final response = await action().timeout(timeout ?? defaultTimeout);
      ConnectivityService.instance.reportOnline();
      if (response.statusCode >= 400) {
        final path = uri.path.toLowerCase();
        final isAuthEndpoint = isAuthRequest ||
            path.endsWith('/login/') ||
            path.endsWith('/qr-login/') ||
            path.endsWith('/logout/');

        if (response.statusCode == 401 &&
            onUnauthorized != null &&
            !isAuthEndpoint &&
            !_isHandlingUnauthorized) {
          _isHandlingUnauthorized = true;
          // Trigger unauthorized hook in background without awaiting or blocking the exception
          Future<void>.microtask(() async {
            try {
              await onUnauthorized!();
            } catch (_) {
            } finally {
              _isHandlingUnauthorized = false;
            }
          });
        }
        throw AppException.fromHttpResponse(response);
      }
      return response;
    } catch (e, stack) {
      if (e is AppException) {
        if (e.isNetworkOrTimeout) {
          ConnectivityService.instance.reportOffline();
        }
        rethrow;
      }
      final mapped = AppException.from(e, stack);
      if (mapped.isNetworkOrTimeout) {
        ConnectivityService.instance.reportOffline();
      }
      throw mapped;
    }
  }

  /// Convenience utility that safely decodes a response body as a JSON Map.
  static Map<String, dynamic> safeJsonDecode(String rawBody) {
    if (rawBody.trim().isEmpty) return <String, dynamic>{};
    try {
      final decoded = jsonDecode(rawBody);
      if (decoded is Map<String, dynamic>) {
        return decoded;
      }
      if (decoded is Map) {
        return decoded.map((k, v) => MapEntry(k.toString(), v));
      }
    } catch (_) {}
    return <String, dynamic>{};
  }

  /// Convenience utility that safely decodes a response body as a JSON List.
  static List<dynamic> safeJsonListDecode(String rawBody) {
    if (rawBody.trim().isEmpty) return <dynamic>[];
    try {
      final decoded = jsonDecode(rawBody);
      if (decoded is List) {
        return decoded;
      }
    } catch (_) {}
    return <dynamic>[];
  }
}
