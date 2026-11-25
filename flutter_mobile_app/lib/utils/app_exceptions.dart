import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:http/http.dart' as http;

enum AppExceptionType {
  network,
  serverOffline,
  timeout,
  unauthorized,
  forbidden,
  notFound,
  validation,
  server,
  unknown,
}

class AppException implements Exception {
  const AppException({
    required this.message,
    required this.type,
    this.statusCode,
    this.originalError,
    this.stackTrace,
  });

  final String message;
  final AppExceptionType type;
  final int? statusCode;
  final Object? originalError;
  final StackTrace? stackTrace;

  bool get isNetworkOrTimeout =>
      type == AppExceptionType.network ||
      type == AppExceptionType.serverOffline ||
      type == AppExceptionType.timeout;

  @override
  String toString() => message;

  /// Extracts a clean, human-readable error message from any error or exception.
  static String getDisplayMessage(Object error) {
    if (error is AppException) {
      return error.message;
    }
    return AppException.from(error).message;
  }

  /// Converts any caught error into a structured [AppException].
  factory AppException.from(Object error, [StackTrace? stackTrace]) {
    if (error is AppException) {
      return error;
    }

    if (error is SocketException) {
      final sockMsg = '${error.message} ${error.osError?.message ?? ''}'.toLowerCase();
      if (sockMsg.contains('connection refused') ||
          sockMsg.contains('refused') ||
          sockMsg.contains('connection reset')) {
        return AppException(
          message: 'Server is currently offline or unreachable. Please verify the server is running and try again.',
          type: AppExceptionType.serverOffline,
          originalError: error,
          stackTrace: stackTrace,
        );
      }
      return AppException(
        message: 'No internet connection. Please check your Wi-Fi or mobile data and try again.',
        type: AppExceptionType.network,
        originalError: error,
        stackTrace: stackTrace,
      );
    }

    if (error is TimeoutException) {
      return AppException(
        message: 'The server took too long to respond. Please check if the server is online and try again.',
        type: AppExceptionType.timeout,
        originalError: error,
        stackTrace: stackTrace,
      );
    }

    if (error is HttpException) {
      return AppException(
        message: 'A network communication error occurred. Please try again.',
        type: AppExceptionType.network,
        originalError: error,
        stackTrace: stackTrace,
      );
    }

    if (error is http.ClientException) {
      final msg = error.message.toLowerCase();
      if (msg.contains('connection refused') || msg.contains('refused')) {
        return AppException(
          message: 'Server is currently offline or unreachable. Please verify the server is running and try again.',
          type: AppExceptionType.serverOffline,
          originalError: error,
          stackTrace: stackTrace,
        );
      }
      if (msg.contains('timed out') || msg.contains('timeout')) {
        return AppException(
          message: 'The server took too long to respond. Please check your connection and try again.',
          type: AppExceptionType.timeout,
          originalError: error,
          stackTrace: stackTrace,
        );
      }
      return AppException(
        message: 'Unable to reach the server. Please check your internet connection.',
        type: AppExceptionType.network,
        originalError: error,
        stackTrace: stackTrace,
      );
    }

    if (error is FormatException) {
      return AppException(
        message: 'The server returned an invalid data format.',
        type: AppExceptionType.unknown,
        originalError: error,
        stackTrace: stackTrace,
      );
    }

    final rawStr = error.toString().replaceFirst('Exception: ', '').trim();
    final lower = rawStr.toLowerCase();

    // Check common network failure strings
    if (lower.contains('socketexception') ||
        lower.contains('failed host lookup') ||
        lower.contains('network is unreachable') ||
        lower.contains('no internet connection') ||
        lower.contains('unable to reach the server') ||
        lower.contains('no address associated with hostname') ||
        lower.contains('software caused connection abort') ||
        lower.contains('clientexception')) {
      return AppException(
        message: rawStr.contains('internet') || rawStr.contains('reach')
            ? rawStr
            : 'Unable to reach the server. Please check your internet connection.',
        type: AppExceptionType.network,
        originalError: error,
        stackTrace: stackTrace,
      );
    }

    if (lower.contains('connection refused') ||
        lower.contains('server is currently offline') ||
        lower.contains('connection closed') ||
        lower.contains('connection reset') ||
        lower.contains('handshake failed') ||
        lower.contains('tls connection') ||
        lower.contains('certificate') ||
        lower.contains('handshake error')) {
      return AppException(
        message: 'Server is currently offline or unreachable. Please verify the server is running and try again.',
        type: AppExceptionType.serverOffline,
        originalError: error,
        stackTrace: stackTrace,
      );
    }

    if (lower.contains('timed out') ||
        lower.contains('timeout') ||
        lower.contains('too long to respond')) {
      return AppException(
        message: 'The server took too long to respond. Please check your connection and try again.',
        type: AppExceptionType.timeout,
        originalError: error,
        stackTrace: stackTrace,
      );
    }

    if (lower.contains('session expired') ||
        lower.contains('unauthorized') ||
        lower.contains('log in again')) {
      return AppException(
        message: 'Session expired. Please log in again.',
        type: AppExceptionType.unauthorized,
        originalError: error,
        stackTrace: stackTrace,
      );
    }

    if (lower.contains('access denied') ||
        lower.contains('forbidden') ||
        lower.contains('permission denied') ||
        lower.contains('do not have permission')) {
      return AppException(
        message: 'Access denied. You do not have permission to perform this action.',
        type: AppExceptionType.forbidden,
        originalError: error,
        stackTrace: stackTrace,
      );
    }

    if (lower.contains('internal server error') ||
        lower.contains('server gateway error') ||
        lower.contains('service temporarily unavailable') ||
        lower.contains('bad gateway')) {
      return AppException(
        message: rawStr,
        type: AppExceptionType.server,
        originalError: error,
        stackTrace: stackTrace,
      );
    }

    return AppException(
      message: rawStr.isNotEmpty ? rawStr : 'An unexpected error occurred. Please try again.',
      type: AppExceptionType.unknown,
      originalError: error,
      stackTrace: stackTrace,
    );
  }

  /// Parses an HTTP response into an [AppException] if it represents an error (status >= 400).
  factory AppException.fromHttpResponse(http.Response response) {
    final status = response.statusCode;
    final parsedBody = _safeParseJson(response.body);

    final extractedMessage = _extractErrorMessage(parsedBody, response.body, status);

    AppExceptionType type;
    if (status == 401) {
      type = AppExceptionType.unauthorized;
    } else if (status == 403) {
      type = AppExceptionType.forbidden;
    } else if (status == 404) {
      type = AppExceptionType.notFound;
    } else if (status >= 400 && status < 500) {
      type = AppExceptionType.validation;
    } else if (status >= 500) {
      type = AppExceptionType.server;
    } else {
      type = AppExceptionType.unknown;
    }

    return AppException(
      message: extractedMessage,
      type: type,
      statusCode: status,
      originalError: response.body,
    );
  }

  static dynamic _safeParseJson(String body) {
    if (body.trim().isEmpty) return null;
    try {
      return jsonDecode(body);
    } catch (_) {
      return null;
    }
  }

  static String _extractErrorMessage(dynamic body, String rawBody, int status) {
    if (body is Map) {
      // 1. non_field_errors (DRF standard top-level error)
      if (body['non_field_errors'] != null) {
        if (body['non_field_errors'] is List && (body['non_field_errors'] as List).isNotEmpty) {
          return (body['non_field_errors'] as List).map((e) => e.toString().trim()).join(', ');
        }
        final nonFieldStr = body['non_field_errors'].toString().trim();
        if (nonFieldStr.isNotEmpty) return nonFieldStr;
      }

      // 2. "errors" object or list (specific field validation errors)
      if (body['errors'] != null) {
        if (body['errors'] is List && (body['errors'] as List).isNotEmpty) {
          return (body['errors'] as List).map((e) => e.toString().trim()).join(', ');
        }
        if (body['errors'] is Map && (body['errors'] as Map).isNotEmpty) {
          final msgs = <String>[];
          (body['errors'] as Map).forEach((key, val) {
            if (val is List && val.isNotEmpty) {
              msgs.add('$key: ${val.join(", ")}');
            } else if (val != null && val.toString().trim().isNotEmpty) {
              msgs.add('$key: $val');
            }
          });
          if (msgs.isNotEmpty) return msgs.join('\n');
        }
      }

      // 3. Direct "detail" (DRF standard)
      if (body['detail'] != null) {
        if (body['detail'] is List && (body['detail'] as List).isNotEmpty) {
          return (body['detail'] as List).map((e) => e.toString().trim()).join(', ');
        }
        final detailStr = body['detail'].toString().trim();
        if (detailStr.isNotEmpty) return detailStr;
      }

      // 4. Direct "message"
      if (body['message'] != null) {
        if (body['message'] is List && (body['message'] as List).isNotEmpty) {
          return (body['message'] as List).map((e) => e.toString().trim()).join(', ');
        }
        final messageStr = body['message'].toString().trim();
        if (messageStr.isNotEmpty) return messageStr;
      }

      // 5. Direct "error"
      if (body['error'] != null) {
        if (body['error'] is Map) {
          final errMap = body['error'] as Map;
          if (errMap['message'] != null && errMap['message'].toString().trim().isNotEmpty) {
            return errMap['message'].toString().trim();
          }
        } else if (body['error'] is List && (body['error'] as List).isNotEmpty) {
          return (body['error'] as List).map((e) => e.toString().trim()).join(', ');
        } else {
          final errStr = body['error'].toString().trim();
          if (errStr.isNotEmpty) {
            return _formatTechnicalCode(errStr, status);
          }
        }
      }

      // 6. Field-level error dictionary (e.g. {"username": ["This field is required"]})
      final fieldMessages = <String>[];
      body.forEach((key, val) {
        final k = key.toString();
        if (k == 'status' || k == 'error' || k == 'success') return;
        if (val is List && val.isNotEmpty) {
          fieldMessages.add('$k: ${val.join(", ")}');
        } else if (val is String && val.trim().isNotEmpty) {
          fieldMessages.add('$k: ${val.trim()}');
        }
      });
      if (fieldMessages.isNotEmpty) {
        return fieldMessages.join('\n');
      }
    } else if (body is List && body.isNotEmpty) {
      return body.map((e) => e.toString().trim()).join(', ');
    }

    // 7. Plain text response check (non-JSON, non-HTML server error responses)
    final trimmedRaw = rawBody.trim();
    final lowerRaw = trimmedRaw.toLowerCase();
    final isGenericStatusText = lowerRaw == 'bad gateway' ||
        lowerRaw == 'internal server error' ||
        lowerRaw == 'service unavailable' ||
        lowerRaw == 'gateway timeout' ||
        lowerRaw == 'gateway time-out' ||
        lowerRaw == 'not found' ||
        lowerRaw == 'unauthorized' ||
        lowerRaw == 'forbidden';

    if (!isGenericStatusText &&
        trimmedRaw.isNotEmpty &&
        !lowerRaw.startsWith('<!doctype') &&
        !lowerRaw.startsWith('<html') &&
        !lowerRaw.contains('<body') &&
        trimmedRaw.length < 300) {
      return trimmedRaw;
    }

    // Status-specific fallback messages if body has no parseable text (e.g. HTML 500 error page)
    switch (status) {
      case 400:
        return 'Invalid request. Please check the inputs and try again.';
      case 401:
        return 'Session expired. Please log in again.';
      case 403:
        return 'Access denied. You do not have permission to perform this action.';
      case 404:
        return 'The requested resource was not found.';
      case 405:
        return 'Method not allowed for this operation.';
      case 408:
        return 'The request timed out. Please try again.';
      case 429:
        return 'Too many requests. Please wait a moment and try again.';
      case 500:
        return 'Internal server error. Please try again later.';
      case 502:
        return 'Server gateway error. The server is temporarily unavailable.';
      case 503:
        return 'Service temporarily unavailable. Please try again shortly.';
      case 504:
        return 'Gateway timed out. The server took too long to respond.';
      default:
        return 'Server returned error ($status). Please try again.';
    }
  }

  static String _formatTechnicalCode(String code, int status) {
    switch (code) {
      case 'invalid_credentials':
        return 'Invalid username or password.';
      case 'account_disabled':
      case 'inactive_user':
        return 'This account is disabled. Please contact your administrator.';
      case 'technician_only':
        return 'The mobile app is for technicians only.';
      case 'missing_token':
        return 'Authentication token is required.';
      case 'invalid_token':
        return 'Invalid or malformed authentication code.';
      case 'expired_token':
        return 'Authentication code has expired.';
      case 'method_not_allowed':
        return 'Method not allowed for this action.';
      case 'forbidden':
        return 'Access denied. You do not have permission for this action.';
      case 'not_found':
        return 'The requested record was not found.';
      case 'invalid_payload':
        return 'Invalid request data sent to server.';
      default:
        // Convert snake_case or SCREAMING_SNAKE to readable sentence if applicable
        if (code.contains('_')) {
          final words = code.split('_').map((w) {
            if (w.isEmpty) return '';
            return '${w[0].toUpperCase()}${w.substring(1).toLowerCase()}';
          }).join(' ');
          return words;
        }
        return code;
    }
  }
}
