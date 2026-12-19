import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:firebase_core/firebase_core.dart';
import 'package:firebase_messaging/firebase_messaging.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../config/app_config.dart';
import '../models/chat_model.dart';
import '../screens/chat_conversation_screen.dart';
import '../screens/job_detail_screen.dart';
import '../screens/task_detail_screen.dart';
import 'auth_service.dart';
import 'chat_service.dart';
import 'jobs_service.dart';
import 'notification_service.dart';
import 'tasks_service.dart';

/// Global navigator key attached to MaterialApp so notification taps can navigate
/// directly to the target screen from anywhere (foreground, background, or cold start).
final GlobalKey<NavigatorState> rootNavigatorKey = GlobalKey<NavigatorState>();

/// Top-level background FCM isolate handler required by firebase_messaging.
@pragma('vm:entry-point')
Future<void> firebaseMessagingBackgroundHandler(RemoteMessage message) async {
  try {
    if (Firebase.apps.isEmpty) {
      await Firebase.initializeApp();
    }
  } catch (e) {
    debugPrint('FCM background Firebase init warning: $e');
  }

  // Android automatically displays messages containing `notification` when app is
  // backgrounded or terminated. If a data-only push ever arrives, show a local alert.
  if (message.notification == null && message.data.isNotEmpty) {
    try {
      await NotificationService.instance.init();
      final data = PushMessagingService.normalizePayload(message.data);
      final title = (data['title'] ?? 'Zyndesk').toString();
      final body = (data['body'] ?? '').toString();
      final channelId = PushMessagingService.resolveChannelId(data);
      final badgeCount = int.tryParse((data['badge_count'] ?? '').toString());
      final playAlarm = data['type'] == 'task_alarm';

      if (body.isNotEmpty) {
        await NotificationService.instance.showPushNotification(
          channelId: channelId,
          title: title,
          body: body,
          data: data,
          badgeCount: badgeCount,
          playAlarm: playAlarm,
        );
      }
    } catch (e) {
      debugPrint('FCM data-only background notification failed: $e');
    }
  }
}

/// Manages Firebase Cloud Messaging lifecycle, token registration,
/// foreground notification presentation, and deep-link navigation on tap.
class PushMessagingService {
  PushMessagingService._internal();
  static final PushMessagingService instance = PushMessagingService._internal();

  static const String _cachedTokenPrefKey = 'fcm_device_token';

  bool _firebaseReady = false;
  bool _listenersAttached = false;
  String? _cachedFcmToken;
  AuthService? _attachedAuthService;
  VoidCallback? _onForegroundEventRefresh;
  Map<String, dynamic>? _pendingTapPayload;
  String? _lastDispatchedTapSignature;
  DateTime? _lastDispatchedTapAt;
  StreamSubscription<String>? _tokenRefreshSub;

  bool get isFirebaseReady => _firebaseReady;
  String? get cachedFcmToken => _cachedFcmToken;
  String _lastSyncStatus = 'Not synced yet';
  String? _lastSyncError;
  String get lastSyncStatus => _lastSyncStatus;
  String? get lastSyncError => _lastSyncError;

  /// Pure helper: normalizes arbitrary dynamic maps (from FCM or JSON payload) to String keys.
  static Map<String, dynamic> normalizePayload(Map<dynamic, dynamic>? raw) {
    if (raw == null || raw.isEmpty) return <String, dynamic>{};
    final out = <String, dynamic>{};
    raw.forEach((key, value) {
      if (key != null && value != null) {
        out[key.toString()] = value;
      }
    });
    return out;
  }

  /// Pure helper: parses a serialized notification payload string safely.
  static Map<String, dynamic> parsePayloadJson(String? payload) {
    if (payload == null || payload.trim().isEmpty) return <String, dynamic>{};
    try {
      final decoded = jsonDecode(payload);
      if (decoded is Map) {
        return normalizePayload(decoded);
      }
    } catch (_) {}
    return <String, dynamic>{};
  }

  /// Pure helper: resolves the target Android notification channel ID from notification data.
  static String resolveChannelId(Map<String, dynamic> data) {
    final explicit = (data['channel_id_android'] ?? '').toString().trim();
    if (explicit.isNotEmpty) return explicit;
    final type = (data['type'] ?? '').toString().trim();
    switch (type) {
      case 'chat_message':
        return NotificationService.chatChannelId;
      case 'task_alarm':
        return NotificationService.alarmChannelId;
      case 'job_assigned':
      case 'job_update':
        return NotificationService.jobChannelId;
      default:
        return NotificationService.taskChannelId;
    }
  }

  /// Initialize Firebase App and wire FCM foreground/tap listeners once during app boot.
  Future<void> initialize() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      _cachedFcmToken = prefs.getString(_cachedTokenPrefKey);
    } catch (_) {}

    if (!_firebaseReady) {
      try {
        if (Firebase.apps.isEmpty) {
          await Firebase.initializeApp();
        }
        _firebaseReady = true;
      } catch (e) {
        debugPrint('Firebase initialization skipped/failed: $e');
        _firebaseReady = false;
      }
    }

    NotificationService.instance.setTapCallback((payloadMap) {
      enqueueOrDispatchTap(payloadMap);
    });

    if (!_firebaseReady || _listenersAttached) return;
    _listenersAttached = true;

    try {
      FirebaseMessaging.onBackgroundMessage(firebaseMessagingBackgroundHandler);

      await FirebaseMessaging.instance.setForegroundNotificationPresentationOptions(
        alert: true,
        badge: true,
        sound: true,
      );

      // Foreground FCM delivery
      FirebaseMessaging.onMessage.listen(_handleForegroundMessage);

      // Background tap wakeup
      FirebaseMessaging.onMessageOpenedApp.listen((RemoteMessage message) {
        final data = normalizePayload(message.data);
        if (data.isNotEmpty) {
          enqueueOrDispatchTap(data);
        }
      });

      // Terminated (cold-start) launch from FCM tray/lock-screen notification
      final initialMessage = await FirebaseMessaging.instance.getInitialMessage();
      if (initialMessage != null) {
        final data = normalizePayload(initialMessage.data);
        if (data.isNotEmpty) {
          enqueueOrDispatchTap(data);
        }
      }
    } catch (e) {
      debugPrint('FCM listener setup failed: $e');
    }
  }

  /// Register authenticated AppShell session so pending taps and live refreshes execute cleanly.
  void attachSession(
    AuthService authService, {
    VoidCallback? onForegroundEventRefresh,
  }) {
    _attachedAuthService = authService;
    _onForegroundEventRefresh = onForegroundEventRefresh;

    if (_cachedFcmToken != null &&
        _cachedFcmToken!.isNotEmpty &&
        authService.isAuthenticated) {
      unawaited(_persistAndUploadToken(authService, _cachedFcmToken!));
    }

    // Defer slightly so AppShell's initial build finishes before pushing deep-linked detail screens
    if (_pendingTapPayload != null) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        _flushPendingTap();
      });
    }
  }

  /// Detach session callbacks when logging out.
  void detachSession() {
    _attachedAuthService = null;
    _onForegroundEventRefresh = null;
    _pendingTapPayload = null;
  }

  /// Return last cached FCM token for logout deactivation even if network/Firebase is unavailable.
  Future<String?> getKnownToken() async {
    if (_cachedFcmToken != null && _cachedFcmToken!.isNotEmpty) {
      return _cachedFcmToken;
    }
    try {
      final prefs = await SharedPreferences.getInstance();
      _cachedFcmToken = prefs.getString(_cachedTokenPrefKey);
      return _cachedFcmToken;
    } catch (_) {
      return null;
    }
  }

  /// Request OS permissions, fetch current FCM device token, and sync it to Django backend.
  Future<void> syncTokenWithBackend(AuthService authService) async {
    if (!_firebaseReady) {
      _lastSyncStatus = 'Firebase not initialized';
      return;
    }
    if (!authService.isAuthenticated) {
      _lastSyncStatus = 'Not authenticated';
      return;
    }

    try {
      _lastSyncError = null;
      final settings = await FirebaseMessaging.instance.requestPermission(
        alert: true,
        badge: true,
        sound: true,
        provisional: false,
      );
      if (settings.authorizationStatus == AuthorizationStatus.denied) {
        _lastSyncStatus = 'Permission denied by Android';
        return;
      }

      bool uploaded = false;
      // Django sends to registration tokens. Keep the same identifier on refresh.
      // ignore: deprecated_member_use
      _tokenRefreshSub ??= FirebaseMessaging.instance.onTokenRefresh.listen((newToken) {
        final activeAuth = _attachedAuthService;
        if (activeAuth == null) return;
        if (newToken.isNotEmpty && activeAuth.isAuthenticated) {
          unawaited(_persistAndUploadToken(activeAuth, newToken));
        }
      });

      // Standard Android FCM token fetch first (most reliable across Play Services versions)
      try {
        // ignore: deprecated_member_use
        final token = await FirebaseMessaging.instance.getToken();
        if (token != null && token.isNotEmpty && authService.isAuthenticated) {
          uploaded = true;
          await _persistAndUploadToken(authService, token);
        }
      } catch (e) {
        _lastSyncError = e.toString();
        _lastSyncStatus = 'FCM getToken failed';
        debugPrint('FCM getToken warning: $e');
      }

      // Also call register() in its own try/catch so a register() failure never blocks getToken()
      try {
        await FirebaseMessaging.instance.register();
      } catch (e) {
        debugPrint('FCM register() warning: $e');
      }

      if (!uploaded && _cachedFcmToken != null && _cachedFcmToken!.isNotEmpty) {
        await _persistAndUploadToken(authService, _cachedFcmToken!);
      }
    } catch (e) {
      _lastSyncError = e.toString();
      _lastSyncStatus = 'Sync failed';
      debugPrint('FCM token sync failed: $e');
    }
  }

  Future<void> _persistAndUploadToken(AuthService authService, String token) async {
    _cachedFcmToken = token;
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString(_cachedTokenPrefKey, token);
    } catch (_) {}

    try {
      final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/devices/push-token/');
      final platformName = !kIsWeb && Platform.isIOS ? 'ios' : 'android';
      final deviceLabel = !kIsWeb
          ? '${Platform.operatingSystem[0].toUpperCase()}${Platform.operatingSystem.substring(1)} Device'
          : 'Mobile Web';

      await authService.apiClient.post(
        uri,
        headers: {
          ...authService.authHeaders(),
          'Content-Type': 'application/json',
        },
        body: jsonEncode({
          'token': token,
          'platform': platformName,
          'device_name': deviceLabel,
        }),
      );
      _lastSyncStatus = 'Registered on server';
      _lastSyncError = null;
    } catch (e) {
      _lastSyncStatus = 'Server upload failed';
      _lastSyncError = e.toString();
      debugPrint('Backend FCM push-token upload failed: $e');
    }
  }

  /// Clear cached FCM token on explicit logout (server-side deactivation happens in /api/mobile/logout/).
  Future<void> clearCachedTokenOnLogout() async {
    _cachedFcmToken = null;
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.remove(_cachedTokenPrefKey);
    } catch (_) {}
  }

  final chatUpdates = StreamController<int>.broadcast();

  Future<void> _handleForegroundMessage(RemoteMessage message) async {
    final data = normalizePayload(message.data);
    final eventId = (data['event_id'] ?? '').toString().trim();
    if (eventId.isNotEmpty) {
      if (NotificationService.instance.hasSeenEvent(eventId)) {
        return;
      }
      NotificationService.instance.markEventSeen(eventId);
    }

    final type = (data['type'] ?? '').toString().trim();

    // Suppress redundant chat banner/sound if user is currently reading that exact conversation
    if (type == 'chat_message') {
      final targetChannelId = int.tryParse((data['channel_id'] ?? '').toString());
      if (targetChannelId != null) chatUpdates.add(targetChannelId);
      if (targetChannelId != null &&
          targetChannelId == NotificationService.instance.activeChatChannelId) {
        _onForegroundEventRefresh?.call();
        return;
      }
    }

    final title = message.notification?.title ?? (data['title'] ?? 'Zyndesk Notification').toString();
    final body = message.notification?.body ?? (data['body'] ?? '').toString();
    final channelId = resolveChannelId(data);
    final badgeCount = int.tryParse((data['badge_count'] ?? '').toString());
    final playAlarm = type == 'task_alarm';

    if (title.isNotEmpty || body.isNotEmpty) {
      await NotificationService.instance.showPushNotification(
        channelId: channelId,
        title: title,
        body: body,
        data: data,
        badgeCount: badgeCount,
        playAlarm: playAlarm,
      );
    }

    _onForegroundEventRefresh?.call();
  }

  /// Store tap payload and immediately route if navigator & auth session are ready.
  void enqueueOrDispatchTap(Map<String, dynamic> payload) {
    if (payload.isEmpty) return;

    // Guard against double-firing the identical tap event within 2 seconds
    final sig = '${payload['type']}_${payload['channel_id']}_${payload['task_id']}_${payload['job_code']}';
    final now = DateTime.now();
    if (_lastDispatchedTapSignature == sig &&
        _lastDispatchedTapAt != null &&
        now.difference(_lastDispatchedTapAt!) < const Duration(seconds: 2)) {
      return;
    }

    _pendingTapPayload = Map<String, dynamic>.from(payload);
    _flushPendingTap();
  }

  void _flushPendingTap() {
    final payload = _pendingTapPayload;
    final auth = _attachedAuthService;
    final nav = rootNavigatorKey.currentState;
    if (payload == null || auth == null || !auth.isAuthenticated || nav == null) {
      return;
    }

    _pendingTapPayload = null;
    final sig = '${payload['type']}_${payload['channel_id']}_${payload['task_id']}_${payload['job_code']}';
    _lastDispatchedTapSignature = sig;
    _lastDispatchedTapAt = DateTime.now();

    NotificationService.instance.stopAlarm();

    final type = (payload['type'] ?? '').toString().trim();
    final tasksService = TasksService(auth);
    final jobsService = JobsService(auth);
    final chatService = ChatService(auth);

    if (type == 'chat_message') {
      final channelId = int.tryParse((payload['channel_id'] ?? '').toString()) ?? 0;
      if (channelId <= 0) return;

      NotificationService.instance.clearChannelNotification(channelId);

      // Look up cached channel or build from notification metadata
      ChatChannelModel? matched;
      final cached = chatService.cachedChannels;
      if (cached != null) {
        if (cached.workspaceGroup?.id == channelId) {
          matched = cached.workspaceGroup;
        } else {
          for (final dm in cached.dmChannels) {
            if (dm.id == channelId) {
              matched = dm;
              break;
            }
          }
        }
      }

      matched ??= ChatChannelModel(
        id: channelId,
        name: (payload['channel_name'] ?? payload['partner_name'] ?? 'Team Chat').toString(),
        channelType: (payload['channel_type'] ?? 'group').toString(),
        isPrivate: (payload['channel_type'] ?? '') == 'direct',
        partnerId: int.tryParse((payload['partner_id'] ?? '').toString()),
        partnerName: (payload['partner_name'] ?? '').toString(),
        partnerInitials: (payload['partner_initials'] ?? '').toString(),
      );

      nav.push(
        MaterialPageRoute(
          builder: (_) => ChatConversationScreen(
            channel: matched!,
            chatService: chatService,
            authService: auth,
            tasksService: tasksService,
            jobsService: jobsService,
          ),
        ),
      );
      return;
    }

    if (type == 'task_assigned' ||
        type == 'task_alarm' ||
        type == 'task_message' ||
        type == 'task_reassigned') {
      final taskId = int.tryParse((payload['task_id'] ?? '').toString()) ?? 0;
      if (taskId <= 0) return;

      nav.push(
        MaterialPageRoute(
          builder: (_) => TaskDetailScreen(
            taskId: taskId,
            tasksService: tasksService,
            jobsService: jobsService,
          ),
        ),
      );
      return;
    }

    if (type == 'job_assigned' || type == 'job_update') {
      final jobCode = (payload['job_code'] ?? '').toString().trim();
      if (jobCode.isEmpty) return;

      nav.push(
        MaterialPageRoute(
          builder: (_) => JobDetailScreen(
            jobCode: jobCode,
            jobsService: jobsService,
            tasksService: tasksService,
          ),
        ),
      );
    }
  }
}
