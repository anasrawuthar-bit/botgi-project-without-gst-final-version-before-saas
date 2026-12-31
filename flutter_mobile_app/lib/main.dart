import 'dart:ui';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';

import 'config/app_config.dart';
import 'screens/security_screen.dart';
import 'screens/app_shell.dart';
import 'screens/login_screen.dart';
import 'services/auth_service.dart';
import 'services/background_sync.dart';
import 'services/chat_service.dart';
import 'services/jobs_service.dart';
import 'services/management_service.dart';
import 'services/push_messaging_service.dart';
import 'services/tasks_service.dart';
import 'services/token_store.dart';
import 'theme/app_theme.dart';
import 'widgets/app_snackbar.dart';

final GlobalKey<ScaffoldMessengerState> rootScaffoldMessengerKey =
    GlobalKey<ScaffoldMessengerState>();

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();

  // 1. Flutter framework error handling (rendering & layout exceptions)
  FlutterError.onError = (FlutterErrorDetails details) {
    FlutterError.presentError(details);
    debugPrint('[FlutterError] ${details.exceptionAsString()}');
  };

  // 2. Uncaught asynchronous Dart errors across the platform
  PlatformDispatcher.instance.onError = (Object error, StackTrace stack) {
    debugPrint('[PlatformDispatcher] Unhandled async error: $error\n$stack');
    // Return true to signify the error has been safely handled
    return true;
  };

  // 3. User-friendly widget build error fallback (avoids red screen of death and render overflows)
  ErrorWidget.builder = (FlutterErrorDetails details) {
    return Material(
      color: Colors.white,
      child: Center(
        child: SingleChildScrollView(
          padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 32),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Container(
                width: 64,
                height: 64,
                decoration: const BoxDecoration(
                  color: Color(0xFFFEE2E2),
                  shape: BoxShape.circle,
                ),
                child: const Icon(
                  Icons.warning_amber_rounded,
                  size: 32,
                  color: Color(0xFFDC2626),
                ),
              ),
              const SizedBox(height: 14),
              const Text(
                'Something went wrong displaying this view',
                textAlign: TextAlign.center,
                style: TextStyle(
                  fontSize: 15,
                  fontWeight: FontWeight.w600,
                  color: Color(0xFF0F172A),
                ),
              ),
              const SizedBox(height: 8),
              Text(
                kDebugMode
                    ? details.exceptionAsString()
                    : 'Please refresh the page or return to the previous screen.',
                textAlign: TextAlign.center,
                maxLines: 4,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(fontSize: 12.5, color: Colors.grey.shade600),
              ),
            ],
          ),
        ),
      ),
    );
  };

  try {
    await AppConfig.initialize();
  } catch (e) {
    debugPrint('[AppConfig] Initialization fallback: $e');
  }
  await initializeBackgroundSync();
  await PushMessagingService.instance.initialize();
  runApp(const MobileApp());
}

class MobileApp extends StatefulWidget {
  const MobileApp({super.key});

  @override
  State<MobileApp> createState() => _MobileAppState();
}

class _MobileAppState extends State<MobileApp> {
  final AuthService _authService = AuthService(TokenStore());
  late final JobsService _jobsService = JobsService(_authService);
  late final ManagementService _managementService = ManagementService(
    _authService,
  );
  late final TasksService _tasksService = TasksService(_authService);
  late final ChatService _chatService = ChatService(_authService);

  bool _isLoading = true;
  bool _isAuthenticated = false;

  @override
  void initState() {
    super.initState();
    _authService.addListener(_handleAuthChange);
    _bootstrapSession();
  }

  @override
  void dispose() {
    _authService.removeListener(_handleAuthChange);
    super.dispose();
  }

  void _handleAuthChange() {
    if (!mounted) return;
    final authed = _authService.isAuthenticated;
    if (_isAuthenticated != authed) {
      setState(() {
        _isAuthenticated = authed;
      });
      if (!authed && _authService.isSessionExpired) {
        _authService.clearSessionExpired();
        AppSnackbar.showWarning(context, 'Session expired. Please log in again.');
      }
    }
  }

  Future<void> _bootstrapSession() async {
    final hasSession = await _authService.restoreSession();
    if (!mounted) {
      return;
    }
    setState(() {
      _isLoading = false;
      _isAuthenticated = hasSession;
    });
  }

  void _onLoggedIn() {
    setState(() {
      _isAuthenticated = true;
    });
  }

  Future<void> _onLogout() async {
    await _authService.logout();
    if (!mounted) {
      return;
    }
    setState(() {
      _isAuthenticated = false;
    });
  }

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      navigatorKey: rootNavigatorKey,
      scaffoldMessengerKey: rootScaffoldMessengerKey,
      debugShowCheckedModeBanner: false,
      title: 'ZynDesk',
      theme: AppTheme.light(),
      builder: (context, child) => DeviceGate(active: _isAuthenticated, child: child!),
      home: _isLoading
          ? Scaffold(
              backgroundColor: Colors.white,
              body: Center(
                child: Image.asset(
                  'assets/images/logo.png',
                  width: 96,
                  height: 96,
                  fit: BoxFit.contain,
                  errorBuilder: (_, _, _) => const CircularProgressIndicator(),
                ),
              ),
            )
          : (_isAuthenticated
                ? AppShell(
                    authService: _authService,
                    jobsService: _jobsService,
                    managementService: _managementService,
                    tasksService: _tasksService,
                    chatService: _chatService,
                    onLogout: _onLogout,
                  )
                : LoginScreen(
                    authService: _authService,
                    onLoginSuccess: _onLoggedIn,
                  )),
    );
  }
}
