import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;

import 'package:flutter_mobile_app/services/api_client.dart';
import 'package:flutter_mobile_app/services/tasks_service.dart';
import 'package:flutter_mobile_app/utils/app_exceptions.dart';
import 'package:flutter_mobile_app/widgets/app_error_view.dart';

void main() {
  group('AppException Tests', () {
    test('maps SocketException to network error', () {
      const socketError = SocketException('Failed host lookup: "dir.anasrawuthar.in"');
      final appError = AppException.from(socketError);

      expect(appError.type, AppExceptionType.network);
      expect(appError.isNetworkOrTimeout, isTrue);
      expect(appError.message, contains('internet connection'));
    });

    test('maps TimeoutException to timeout error', () {
      final timeout = TimeoutException('Future timed out');
      final appError = AppException.from(timeout);

      expect(appError.type, AppExceptionType.timeout);
      expect(appError.isNetworkOrTimeout, isTrue);
      expect(appError.message, contains('too long to respond'));
    });

    test('maps connection refused strings to serverOffline error', () {
      final error = Exception('Connection refused');
      final appError = AppException.from(error);

      expect(appError.type, AppExceptionType.serverOffline);
      expect(appError.isNetworkOrTimeout, isTrue);
      expect(appError.message, contains('Server is currently offline'));
    });

    test('maps SocketException connection refused to serverOffline error', () {
      const socketError = SocketException('Connection refused');
      final appError = AppException.from(socketError);

      expect(appError.type, AppExceptionType.serverOffline);
      expect(appError.isNetworkOrTimeout, isTrue);
      expect(appError.message, contains('Server is currently offline'));
    });

    test('parses Django REST 400 field error dictionary', () {
      final response = http.Response(
        '{"username": ["This field is required."], "email": ["Enter a valid email address."]}',
        400,
      );
      final appError = AppException.fromHttpResponse(response);

      expect(appError.type, AppExceptionType.validation);
      expect(appError.statusCode, 400);
      expect(appError.message, contains('username: This field is required.'));
      expect(appError.message, contains('email: Enter a valid email address.'));
    });

    test('parses Django REST 401 detail error', () {
      final response = http.Response(
        '{"detail": "Invalid token or session expired."}',
        401,
      );
      final appError = AppException.fromHttpResponse(response);

      expect(appError.type, AppExceptionType.unauthorized);
      expect(appError.statusCode, 401);
      expect(appError.message, 'Invalid token or session expired.');
    });

    test('parses 403 forbidden with fallback', () {
      final response = http.Response('', 403);
      final appError = AppException.fromHttpResponse(response);

      expect(appError.type, AppExceptionType.forbidden);
      expect(appError.statusCode, 403);
      expect(appError.message, contains('permission'));
    });

    test('parses 500 HTML error page gracefully', () {
      final response = http.Response(
        '<html><body><h1>500 Internal Server Error</h1></body></html>',
        500,
      );
      final appError = AppException.fromHttpResponse(response);

      expect(appError.type, AppExceptionType.server);
      expect(appError.statusCode, 500);
      expect(appError.message, contains('Internal server error'));
    });

    test('parses 502 Bad Gateway gracefully', () {
      final response = http.Response('Bad Gateway', 502);
      final appError = AppException.fromHttpResponse(response);

      expect(appError.type, AppExceptionType.server);
      expect(appError.statusCode, 502);
      expect(appError.message, contains('temporarily unavailable'));
    });

    test('TasksService.formatError delegates to AppException', () {
      const socketError = SocketException('Network is unreachable');
      final formatted = TasksService.formatError(socketError);

      expect(formatted, contains('internet connection'));
    });

    test('maps http.ClientException to network error', () {
      final clientError = http.ClientException('Connection reset by peer');
      final appError = AppException.from(clientError);

      expect(appError.type, AppExceptionType.network);
      expect(appError.isNetworkOrTimeout, isTrue);
    });

    test('maps friendly network error string to network type', () {
      final appError = AppException.from('No internet connection. Please verify your network and try again.');
      expect(appError.type, AppExceptionType.network);
      expect(appError.isNetworkOrTimeout, isTrue);
    });

    test('maps session expired string to unauthorized type', () {
      final appError = AppException.from('Session expired. Please log in again.');
      expect(appError.type, AppExceptionType.unauthorized);
    });

    test('maps access denied string to forbidden type', () {
      final appError = AppException.from('Access denied. You do not have permission to perform this action.');
      expect(appError.type, AppExceptionType.forbidden);
    });

    test('extracts specific errors when generic error code is also present', () {
      final response = http.Response(
        '{"error": "validation_error", "errors": {"sku": ["SKU already exists."]}}',
        400,
      );
      final appError = AppException.fromHttpResponse(response);

      expect(appError.type, AppExceptionType.validation);
      expect(appError.message, contains('sku: SKU already exists.'));
    });

    test('parses plain text error body instead of using generic fallback', () {
      final response = http.Response('Job is closed and cannot be updated.', 400);
      final appError = AppException.fromHttpResponse(response);

      expect(appError.type, AppExceptionType.validation);
      expect(appError.message, 'Job is closed and cannot be updated.');
    });

    test('formats snake_case technical error codes into readable text', () {
      final response = http.Response('{"error": "invalid_credentials"}', 401);
      final appError = AppException.fromHttpResponse(response);

      expect(appError.type, AppExceptionType.unauthorized);
      expect(appError.message, 'Invalid username or password.');
    });
  });

  group('ApiClient Utility Tests', () {
    test('safeJsonDecode parses valid json', () {
      final map = ApiClient.safeJsonDecode('{"status": "ok", "count": 5}');
      expect(map['status'], 'ok');
      expect(map['count'], 5);
    });

    test('safeJsonDecode handles empty or invalid strings without throwing', () {
      expect(ApiClient.safeJsonDecode(''), isEmpty);
      expect(ApiClient.safeJsonDecode('     '), isEmpty);
      expect(ApiClient.safeJsonDecode('<html>Invalid</html>'), isEmpty);
    });

    test('safeJsonListDecode parses list and handles non-list gracefully', () {
      final list = ApiClient.safeJsonListDecode('[1, 2, "three"]');
      expect(list.length, 3);
      expect(ApiClient.safeJsonListDecode('{"not": "list"}'), isEmpty);
      expect(ApiClient.safeJsonListDecode('invalid'), isEmpty);
    });
  });

  group('AppErrorView Widget Tests', () {
    testWidgets('renders network error state with retry button', (tester) async {
      bool retryPressed = false;

      const networkError = AppException(
        message: 'No internet connection.',
        type: AppExceptionType.network,
      );

      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: AppErrorView(
              error: networkError,
              onRetry: () => retryPressed = true,
            ),
          ),
        ),
      );

      expect(find.text('No Internet Connection'), findsOneWidget);
      expect(find.text('No internet connection.'), findsOneWidget);
      expect(find.byIcon(Icons.wifi_off_rounded), findsOneWidget);
      expect(find.text('Try Again'), findsOneWidget);

      await tester.tap(find.text('Try Again'));
      expect(retryPressed, isTrue);
    });

    testWidgets('correctly infers network type from raw string error', (tester) async {
      await tester.pumpWidget(
        const MaterialApp(
          home: Scaffold(
            body: AppErrorView(
              error: 'No internet connection. Please verify your network and try again.',
            ),
          ),
        ),
      );

      expect(find.text('No Internet Connection'), findsOneWidget);
      expect(find.byIcon(Icons.wifi_off_rounded), findsOneWidget);
    });

    testWidgets('renders timeout error state', (tester) async {
      const timeoutError = AppException(
        message: 'Server took too long.',
        type: AppExceptionType.timeout,
      );

      await tester.pumpWidget(
        const MaterialApp(
          home: Scaffold(
            body: AppErrorView(
              error: timeoutError,
            ),
          ),
        ),
      );

      expect(find.text('Connection Timed Out'), findsOneWidget);
      expect(find.text('Server took too long.'), findsOneWidget);
      expect(find.byIcon(Icons.hourglass_empty_rounded), findsOneWidget);
    });

    testWidgets('renders compact mode with retry icon button', (tester) async {
      bool retryPressed = false;

      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: AppErrorView(
              message: 'Embedded connection error',
              isCompact: true,
              onRetry: () => retryPressed = true,
            ),
          ),
        ),
      );

      expect(find.text('Embedded connection error'), findsOneWidget);
      expect(find.byIcon(Icons.refresh_rounded), findsOneWidget);

      await tester.tap(find.byIcon(Icons.refresh_rounded));
      expect(retryPressed, isTrue);
    });
  });
}
