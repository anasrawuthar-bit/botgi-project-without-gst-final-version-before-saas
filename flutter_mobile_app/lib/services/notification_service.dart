import 'outbox.dart';
import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:audioplayers/audioplayers.dart';
import 'package:flutter_local_notifications/flutter_local_notifications.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:timezone/data/latest_all.dart' as tzdata;
import 'package:timezone/timezone.dart' as tz;

import '../models/task_model.dart';

class NotificationService {
  NotificationService._();
  static final NotificationService instance = NotificationService._();

  static const String chatChannelId = 'chat_messages_v2';
  static const String taskChannelId = 'task_assignments_v2';
  static const String alarmChannelId = 'task_alarms_v2';
  static const String jobChannelId = 'job_assignments_v2';

  final FlutterLocalNotificationsPlugin _notificationsPlugin =
      FlutterLocalNotificationsPlugin();
  AudioPlayer? _alarmPlayer;

  AudioPlayer _getAlarmPlayer() => _alarmPlayer ??= AudioPlayer();

  bool background = false;
  bool _initialized = false;
  bool _tzInitialized = false;
  final Map<String, Timer> _scheduledTimers = <String, Timer>{};
  final Set<String> _sessionTriggeredKeys = <String>{};
  final Set<String> _seenEventIds = <String>{};
  Timer? _loopTimer;

  /// Currently open ChatConversationScreen channel ID (to suppress redundant foreground alerts).
  int? activeChatChannelId;

  void Function(int taskId)? onNotificationTap;
  void Function(String jobCode)? onJobNotificationTap;
  void Function(Map<String, dynamic> payload)? _onPayloadTap;
  Map<String, dynamic>? _pendingLaunchPayload;

  bool hasSeenEvent(String eventId) =>
      eventId.isNotEmpty && _seenEventIds.contains(eventId);

  void markEventSeen(String eventId) {
    if (eventId.isEmpty) return;
    if (_seenEventIds.length > 400) {
      _seenEventIds.clear();
    }
    _seenEventIds.add(eventId);
  }

  void setTapCallback(void Function(Map<String, dynamic> payload) callback) {
    _onPayloadTap = callback;
    final pending = _pendingLaunchPayload;
    if (pending != null) {
      _pendingLaunchPayload = null;
      callback(pending);
    }
  }

  Map<String, dynamic>? _decodeTapPayload(String? payload) {
    if (payload == null || payload.trim().isEmpty) return null;
    try {
      final decoded = jsonDecode(payload);
      if (decoded is Map) {
        return decoded.map((k, v) => MapEntry(k.toString(), v));
      }
    } catch (_) {}

    if (payload.startsWith('job:')) {
      return <String, dynamic>{
        'type': 'job_assigned',
        'job_code': payload.substring(4),
      };
    }
    final numericId = int.tryParse(payload.trim());
    if (numericId != null) {
      return <String, dynamic>{
        'type': 'task_assigned',
        'task_id': numericId.toString(),
      };
    }
    return null;
  }

  void _handleNotificationPayloadString(String? payload) {
    stopAlarmTune();
    final map = _decodeTapPayload(payload);
    if (map != null && map.isNotEmpty) {
      if (_onPayloadTap != null) {
        _onPayloadTap!(map);
        return;
      }
      _pendingLaunchPayload = map;
    }

    if (payload != null) {
      if (payload.startsWith('job:') && onJobNotificationTap != null) {
        onJobNotificationTap!(payload.substring(4));
      } else if (onNotificationTap != null) {
        final id = int.tryParse(payload);
        if (id != null) {
          onNotificationTap!(id);
        }
      }
    }
  }

  void _handleAction(NotificationResponse response) {
    if (response.actionId == 'turn_off' || response.actionId == 'snooze_5m') {
      final payload = _decodeTapPayload(response.payload);
      final owner=payload?['owner'];
      if(owner!=null && owner!=Outbox.instance.owner) return;
      final id = int.tryParse(payload?['task_id'].toString() ?? '');
      final at = payload?['at'];
      if (id != null && at is int) {
        unawaited(
          markAlarmTriggered(id, DateTime.fromMillisecondsSinceEpoch(at)),
        );
      }
    }
    if (response.actionId == 'turn_off') {
      final map = _decodeTapPayload(response.payload);
      final tid = int.tryParse('${map?['task_id'] ?? ''}');
      if (tid != null && tid > 0) {
        unawaited(turnOffAlarm(tid));
      } else {
        unawaited(stopAlarmTune());
      }
      return;
    }
    if (response.actionId == 'snooze_5m') {
      final map = _decodeTapPayload(response.payload);
      final tid = int.tryParse('${map?['task_id'] ?? ''}');
      if (tid != null && tid > 0) {
        unawaited(
          snoozeAlarm(
            taskId: tid,
            title: (map?['title'] ?? 'Task Alarm').toString(),
            delay: const Duration(minutes: 5),
          ),
        );
      } else {
        unawaited(stopAlarmTune());
      }
      return;
    }
    _handleNotificationPayloadString(response.payload);
  }

  Future<void>? _initialization;
  Future<void> init() {
    if (_initialized) return Future.value();
    return _initialization ??= _initialize().whenComplete(
      () => _initialization = null,
    );
  }

  Future<void> _initialize() async {
    if (!_tzInitialized) {
      try {
        tzdata.initializeTimeZones();
      } catch (_) {}
      _tzInitialized = true;
    }

    if (_initialized) return;

    const androidSettings = AndroidInitializationSettings(
      '@mipmap/ic_launcher',
    );
    final initSettings = InitializationSettings(android: androidSettings,
      iOS: DarwinInitializationSettings(requestAlertPermission:!background,
        requestSoundPermission:!background,requestBadgePermission:!background));

    await _notificationsPlugin.initialize(
      settings: initSettings,
      onDidReceiveNotificationResponse: _handleAction,
    );

    final androidPlugin = _notificationsPlugin
        .resolvePlatformSpecificImplementation<
          AndroidFlutterLocalNotificationsPlugin
        >();
    if (androidPlugin != null) {
      if(!background) await androidPlugin.requestNotificationsPermission();

      // Explicitly register all 4 notification channels with unique custom tune, badges, and lock-screen visibility
      await androidPlugin.createNotificationChannel(
        const AndroidNotificationChannel(
          chatChannelId,
          'Team & Direct Chat',
          description:
              'Team chat, voice notes, photos, documents, and direct messages',
          importance: Importance.max,
          playSound: true,
          sound: RawResourceAndroidNotificationSound('zyndesk_notify'),
          enableVibration: true,
          showBadge: true,
        ),
      );
      await androidPlugin.createNotificationChannel(
        const AndroidNotificationChannel(
          taskChannelId,
          'Task Assignments',
          description:
              'Notifications when tasks and directives are assigned to you',
          importance: Importance.max,
          playSound: true,
          sound: RawResourceAndroidNotificationSound('zyndesk_notify'),
          enableVibration: true,
          showBadge: true,
        ),
      );
      await androidPlugin.createNotificationChannel(
        const AndroidNotificationChannel(
          alarmChannelId,
          'Task Alarms & Melodic Alerts',
          description:
              'Melodic alarm ringtone & vibration alerts for scheduled directives',
          importance: Importance.max,
          playSound: true,
          sound: RawResourceAndroidNotificationSound('task_alarm'),
          audioAttributesUsage: AudioAttributesUsage.alarm,
          enableVibration: true,
          showBadge: true,
        ),
      );
      await androidPlugin.createNotificationChannel(
        const AndroidNotificationChannel(
          jobChannelId,
          'Job Assignments',
          description: 'Notifications when new repair jobs are assigned to you',
          importance: Importance.max,
          playSound: true,
          sound: RawResourceAndroidNotificationSound('zyndesk_notify'),
          enableVibration: true,
          showBadge: true,
        ),
      );
    }

    if(background){_initialized=true;return;}
    // Check if the app was cold-started by tapping a local notification
    try {
      final launchDetails = await _notificationsPlugin
          .getNotificationAppLaunchDetails();
      if (launchDetails != null &&
          launchDetails.didNotificationLaunchApp &&
          launchDetails.notificationResponse != null) {
        final response = launchDetails.notificationResponse!;
        if (response.actionId == 'snooze_5m' ||
            response.actionId == 'turn_off') {
          _handleAction(response);
        } else {
          final payloadMap = _decodeTapPayload(response.payload);
          if (payloadMap != null && payloadMap.isNotEmpty) {
            if (_onPayloadTap != null) {
              _onPayloadTap!(payloadMap);
            } else {
              _pendingLaunchPayload = payloadMap;
            }
          }
        }
      }
    } catch (_) {}

    _initialized = true;
  }

  Future<void> stopAlarm() => stopAlarmTune();

  int _session = 0;

  Future<void> resetSession() async {
    _session++;
    for (final timer in _scheduledTimers.values) {
      timer.cancel();
    }
    _scheduledTimers.clear();
    _seenEventIds.clear();
    _sessionTriggeredKeys.clear();
    activeChatChannelId = null;
    _pendingLaunchPayload = null;
    await clearAllNotifications();
    await stopAlarmTune();
  }

  Future<void> clearAllNotifications() async {
    try {
      await _notificationsPlugin.cancelAll();
    } catch (_) {}
  }

  /// Cancel only currently delivered notifications in the shade without removing
  /// pending scheduled alarms (`zonedSchedule`).
  Future<void> clearDeliveredNotifications() async {
    try {
      final androidPlugin = _notificationsPlugin
          .resolvePlatformSpecificImplementation<
            AndroidFlutterLocalNotificationsPlugin
          >();
      if (androidPlugin != null) {
        final active = await androidPlugin.getActiveNotifications();
        for (final item in active) {
          if (item.id != null) {
            await _notificationsPlugin.cancel(id: item.id!);
          }
        }
      }
    } catch (_) {}
  }

  Future<void> turnOffAlarm(int taskId) async {
    await stopAlarmTune();
    final prefs = await SharedPreferences.getInstance();
    await prefs.remove('scheduled_${Outbox.instance.owner}_$taskId');
    try {
      await _notificationsPlugin.cancel(id: taskId + 90000);
    } catch (_) {}
    _scheduledTimers.remove('snooze_$taskId')?.cancel();
    final prefix = 'alarm_triggered_${taskId}_';
    final toRemove = _scheduledTimers.keys
        .where((k) => k.startsWith(prefix))
        .toList();
    for (final k in toRemove) {
      _scheduledTimers.remove(k)?.cancel();
    }
  }

  Future<void> snoozeAlarm({
    required int taskId,
    required String title,
    String? description,
    Duration delay = const Duration(minutes: 5),
    void Function()? onRingAgain,
  }) async {
    await stopAlarmTune();
    try {
      await _notificationsPlugin.cancel(id: taskId + 90000);
    } catch (_) {}

    final session = _session;
    final snoozeUntil = DateTime.now().add(delay);
    await scheduleAlarmNotification(
      taskId: taskId,
      title: title,
      scheduledTime: snoozeUntil,
      description: description,
    );
    if (session != _session) {
      await _notificationsPlugin.cancel(id: taskId + 90000);
      return;
    }
    final key = 'snooze_$taskId';
    _scheduledTimers[key]?.cancel();
    _scheduledTimers[key] = Timer(delay, () async {
      _scheduledTimers.remove(key);
      await showAlarmNotification(
        taskId: taskId,
        title: title,
        priority: 'Urgent',
        description: description ?? 'Snoozed alarm reminder',
        playInAppTune: !background,
      );
      onRingAgain?.call();
    });
  }

  Future<void> clearChannelNotification(int channelId) async {
    try {
      await _notificationsPlugin.cancel(id: 700000 + channelId);
    } catch (_) {}
  }

  Future<void> playAlarmTune({bool loop = true}) async {
    await stopAlarmTune();
    try {
      final player = _getAlarmPlayer();
      await player.setVolume(1.0);
      await player.play(AssetSource('audio/task_alarm.wav'));
      if (loop) {
        int repeats = 0;
        _loopTimer = Timer.periodic(const Duration(milliseconds: 3600), (
          timer,
        ) async {
          repeats++;
          if (repeats >= 5) {
            timer.cancel();
            return;
          }
          try {
            await player.stop();
            await player.play(AssetSource('audio/task_alarm.wav'));
          } catch (_) {
            timer.cancel();
          }
        });
      }
    } catch (_) {}
  }

  Future<void> stopAlarmTune() async {
    _loopTimer?.cancel();
    _loopTimer = null;
    try {
      await _alarmPlayer?.stop();
    } catch (_) {}
  }

  AndroidNotificationDetails _alarmAndroidDetails({int? badgeCount}) {
    return AndroidNotificationDetails(
      alarmChannelId,
      'Task Alarms & Melodic Alerts',
      channelDescription:
          'Melodic alarm ringtone & vibration alerts for scheduled directives and open pool tasks',
      importance: Importance.max,
      priority: Priority.max,
      category: AndroidNotificationCategory.alarm,
      audioAttributesUsage: AudioAttributesUsage.alarm,
      fullScreenIntent: true,
      playSound: true,
      sound: const RawResourceAndroidNotificationSound('task_alarm'),
      enableVibration: true,
      vibrationPattern: Int64List.fromList([0, 600, 250, 600, 250, 800]),
      showWhen: true,
      channelShowBadge: true,
      number: badgeCount,
      visibility: NotificationVisibility.public,
      icon: '@mipmap/ic_launcher',
      actions: <AndroidNotificationAction>[
        AndroidNotificationAction(
          'snooze_5m',
          'Snooze 5m',
          showsUserInterface: true,
          cancelNotification: true,
        ),
        AndroidNotificationAction(
          'turn_off',
          'Turn Off',
          showsUserInterface: true,
          cancelNotification: true,
        ),
      ],
    );
  }

  AndroidFlutterLocalNotificationsPlugin? get _android => _notificationsPlugin
      .resolvePlatformSpecificImplementation<AndroidFlutterLocalNotificationsPlugin>();

  Future<bool?> exactAlarmAccess() async => _android?.canScheduleExactNotifications();

  Future<void> requestExactAlarmAccess() async {
    await _android?.requestExactAlarmsPermission();
  }

  Future<void> deliverAlarmPush(Map<String, dynamic> data) async {
    final id = int.tryParse(data['task_id'].toString());
    final time = DateTime.tryParse(data['alarm_time_iso'].toString()) ??
        DateTime.tryParse(data['due_date_iso'].toString());
    if (id == null || time == null || Outbox.instance.suppresses(id)) return;
    final now = DateTime.now();
    if (time.isAfter(now) || now.difference(time) > const Duration(minutes: 30)) return;
    final key = _alarmPrefKey(id, time);
    if (await _hasTriggered(key) || await _alreadyDisplayed(id, time)) return;
    await _notificationsPlugin.cancel(id: id + 90000);
    await showPushNotification(
      channelId: alarmChannelId,
      title: data['title']?.toString() ?? 'Task alarm',
      body: data['body']?.toString() ?? 'Scheduled reminder',
      data: {...data, 'owner': Outbox.instance.owner, 'at': time.millisecondsSinceEpoch},
      badgeCount: int.tryParse(data['badge_count'].toString()),
    );
  }

  Future<bool> _alreadyDisplayed(int id, DateTime time) async {
    if (_android == null) return false;
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.reload();
      if (prefs.getInt('scheduled_${Outbox.instance.owner}_$id') != time.millisecondsSinceEpoch) {
        return false;
      }
      final pending = await _notificationsPlugin.pendingNotificationRequests();
      if (pending.any((item) => item.id == id + 90000)) return false;
      // Android removes a one-shot alarm after posting it. It may already
      // have been dismissed by the time a delayed server push arrives.
      await markAlarmTriggered(id, time);
      return true;
    } catch (_) {
      // Allow the push fallback when Android cannot report delivery.
      return false;
    }
  }

  Future<void> showPushNotification({
    required String channelId,
    required String title,
    required String body,
    required Map<String, dynamic> data,
    int? badgeCount,
    bool playAlarm = false,
  }) async {
    await init();

    if (playAlarm || channelId == alarmChannelId) {
      final taskId = int.tryParse(data['task_id'].toString());
      if (taskId == null || Outbox.instance.suppresses(taskId)) return;
      final time =
          DateTime.tryParse(data['alarm_time_iso'].toString()) ??
          DateTime.tryParse(data['due_date_iso'].toString());
      if (time == null ||
          time.isAfter(DateTime.now()) ||
          await _hasTriggered(_alarmPrefKey(taskId, time))) {
        return;
      }
      if (!background) {
        if (await _alreadyDisplayed(taskId, time)) return;
        await _notificationsPlugin.cancel(id: taskId + 90000);
      }
      await markAlarmTriggered(taskId, time);
      if (!background) unawaited(playAlarmTune(loop: true));
    }

    final type = (data['type'] ?? '').toString();
    int notificationId;
    String? groupKey;

    if (type == 'chat_message') {
      final chId = int.tryParse((data['channel_id'] ?? '').toString()) ?? 0;
      notificationId = chId > 0
          ? 700000 + chId
          : DateTime.now().millisecondsSinceEpoch & 0x7fffffff;
      groupKey = 'zyndesk_chat_group';
    } else if (type == 'job_assigned' || type == 'job_update') {
      final jobCode = (data['job_code'] ?? '').toString();
      notificationId = jobCode.isNotEmpty
          ? jobCode.hashCode & 0x7fffffff
          : 800001;
      groupKey = 'zyndesk_jobs_group';
    } else {
      final taskId = int.tryParse((data['task_id'] ?? '').toString()) ?? 0;
      notificationId = (type == 'task_alarm' ? 90000 : 100000) + taskId;
      groupKey = 'zyndesk_tasks_group';
    }

    final AndroidNotificationDetails androidDetails;
    if (channelId == alarmChannelId) {
      androidDetails = _alarmAndroidDetails(badgeCount: badgeCount);
    } else if (channelId == chatChannelId) {
      androidDetails = AndroidNotificationDetails(
        chatChannelId,
        'Team & Direct Chat',
        channelDescription:
            'Team chat, voice notes, photos, documents, and direct messages',
        importance: Importance.max,
        priority: Priority.high,
        playSound: true,
        sound: const RawResourceAndroidNotificationSound('zyndesk_notify'),
        showWhen: true,
        channelShowBadge: true,
        number: badgeCount,
        visibility: NotificationVisibility.public,
        groupKey: groupKey,
        icon: '@mipmap/ic_launcher',
      );
    } else if (channelId == jobChannelId) {
      androidDetails = AndroidNotificationDetails(
        jobChannelId,
        'Job Assignments',
        channelDescription:
            'Notifications when new repair jobs are assigned to you',
        importance: Importance.max,
        priority: Priority.high,
        playSound: true,
        sound: const RawResourceAndroidNotificationSound('zyndesk_notify'),
        showWhen: true,
        channelShowBadge: true,
        number: badgeCount,
        visibility: NotificationVisibility.public,
        groupKey: groupKey,
        icon: '@mipmap/ic_launcher',
      );
    } else {
      androidDetails = AndroidNotificationDetails(
        taskChannelId,
        'Task Assignments',
        channelDescription:
            'Notifications when tasks and directives are assigned to you',
        importance: Importance.max,
        priority: Priority.high,
        playSound: true,
        sound: const RawResourceAndroidNotificationSound('zyndesk_notify'),
        showWhen: true,
        channelShowBadge: true,
        number: badgeCount,
        visibility: NotificationVisibility.public,
        groupKey: groupKey,
        icon: '@mipmap/ic_launcher',
      );
    }

    await _notificationsPlugin.show(
      id: notificationId,
      title: title,
      body: body,
      notificationDetails: NotificationDetails(android: androidDetails,iOS:const DarwinNotificationDetails()),
      payload: jsonEncode(data),
    );
  }

  Future<void> showTaskNotification({
    required int taskId,
    required String title,
    required String priority,
    String? description,
    int? badgeCount,
  }) async {
    await init();

    final androidDetails = AndroidNotificationDetails(
      taskChannelId,
      'Task Assignments',
      channelDescription:
          'Notifications when tasks and directives are assigned to you',
      importance: Importance.max,
      priority: Priority.high,
      showWhen: true,
      channelShowBadge: true,
      number: badgeCount,
      visibility: NotificationVisibility.public,
      groupKey: 'zyndesk_tasks_group',
      icon: '@mipmap/ic_launcher',
    );

    final notificationDetails = NotificationDetails(android: androidDetails,iOS:const DarwinNotificationDetails());

    final cleanDesc = (description ?? '').trim();
    final body = priority.isNotEmpty
        ? 'Priority: $priority${cleanDesc.isNotEmpty ? ' • $cleanDesc' : ''}'
        : cleanDesc;

    await _notificationsPlugin.show(
      id: taskId + 100000,
      title: 'New Task Assigned: $title',
      body: body.isEmpty ? 'You have a new task assigned.' : body,
      notificationDetails: notificationDetails,
      payload: jsonEncode({
        'type': 'task_assigned',
        'task_id': taskId.toString(),
      }),
    );
    markEventSeen('task_${taskId}_task_created');
  }

  Future<void> showAlarmNotification({
    required int taskId,
    required String title,
    required String priority,
    String? description,
    bool isOpenPool = false,
    bool playInAppTune = true,
    int? badgeCount,
  }) async {
    await init();

    if (playInAppTune) {
      unawaited(playAlarmTune(loop: true));
    }

    final notificationDetails = NotificationDetails(
      iOS:const DarwinNotificationDetails(),
      android: _alarmAndroidDetails(badgeCount: badgeCount),
    );

    final cleanDesc = (description ?? '').trim();
    final prefix = isOpenPool ? '🔔 [OPEN POOL ALARM]' : '🔔 [TASK ALARM]';
    final body = cleanDesc.isNotEmpty
        ? cleanDesc
        : 'Scheduled alarm directive requiring attention.';

    await _notificationsPlugin.show(
      id: taskId + 90000,
      title: '$prefix $title',
      body: body,
      notificationDetails: notificationDetails,
      payload: jsonEncode({
        'type': 'task_alarm',
        'task_id': taskId.toString(),
        'title': title,
      }),
    );
    markEventSeen('task_${taskId}_task_created');
  }

  Future<void> scheduleAlarmNotification({
    required int taskId,
    required String title,
    required DateTime scheduledTime,
    String? description,
    bool isOpenPool = false,
  }) async {
    await init();
    if (!scheduledTime.isAfter(DateTime.now())) return;

    try {
      final tzTime = tz.TZDateTime.from(scheduledTime.toUtc(), tz.UTC);
      final notificationDetails = NotificationDetails(
      iOS:const DarwinNotificationDetails(),
        android: _alarmAndroidDetails(),
      );
      final cleanDesc = (description ?? '').trim();
      final prefix = isOpenPool ? '🔔 [OPEN POOL ALARM]' : '🔔 [TASK ALARM]';
      final body = cleanDesc.isNotEmpty
          ? cleanDesc
          : 'Scheduled alarm directive time reached.';

      try {
        await _notificationsPlugin.zonedSchedule(
          id: taskId + 90000,
          title: '$prefix $title',
          body: body,
          scheduledDate: tzTime,
          notificationDetails: notificationDetails,
          androidScheduleMode: AndroidScheduleMode.alarmClock,
          payload: jsonEncode({
            'type': 'task_alarm',
            'task_id': taskId.toString(),
            'title': title,
            'owner': Outbox.instance.owner,
            'alarm_clock': true,
            'at': scheduledTime.millisecondsSinceEpoch,
          }),
        );
      } catch (_) {
        await _notificationsPlugin.zonedSchedule(
          id: taskId + 90000,
          title: '$prefix $title',
          body: body,
          scheduledDate: tzTime,
          notificationDetails: notificationDetails,
          androidScheduleMode: AndroidScheduleMode.inexactAllowWhileIdle,
          payload: jsonEncode({
            'type': 'task_alarm',
            'task_id': taskId.toString(),
            'title': title,
            'owner': Outbox.instance.owner,
            'at': scheduledTime.millisecondsSinceEpoch,
          }),
        );
      }
      final prefs = await SharedPreferences.getInstance();
      await prefs.setInt('scheduled_${Outbox.instance.owner}_$taskId', scheduledTime.millisecondsSinceEpoch);
    } catch (_) {
      // Active in-app timers remain available when platform scheduling fails.
    }
  }

  String _alarmPrefKey(int taskId, DateTime? triggerTime) {
    final stamp = triggerTime != null
        ? triggerTime.toUtc().millisecondsSinceEpoch.toString()
        : 'immediate';
    return 'alarm_triggered_${taskId}_${Outbox.instance.owner}_$stamp';
  }

  Future<bool> _hasTriggered(String key) async {
    if (_sessionTriggeredKeys.contains(key)) return true;
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.reload();
      final val = prefs.getBool(key) ?? false;
      if (val) _sessionTriggeredKeys.add(key);
      return val;
    } catch (_) {
      return false;
    }
  }

  Future<void> markAlarmTriggered(int taskId, DateTime? triggerTime) async {
    final key = _alarmPrefKey(taskId, triggerTime);
    _sessionTriggeredKeys.add(key);
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setBool(key, true);
    } catch (_) {}
  }

  Future<void> syncScheduledAlarms(
    List<TaskModel> tasks, {
    void Function(TaskModel task)? onAlarmRing,
  }) async {
    final session = _session;
    await init();
    final pending = <int, int?>{};
    final upgrade = <int>{};
    final exact = await exactAlarmAccess() == true;
    try {
      for (final item
          in await _notificationsPlugin.pendingNotificationRequests()) {
        final payload = item.payload;
        if (payload == null || !payload.startsWith('{')) continue;
        final data = jsonDecode(payload);
        if (data['type'] != 'task_alarm') continue;
        final id = int.tryParse(data['task_id'].toString());
        if (id != null && item.id == id + 90000) {
          pending[id] = data['at'] as int?;
          if (exact && data['alarm_clock'] != true) upgrade.add(id);
        }
      }
    } catch (_) {
      // In-app timers still work when platform scheduling is unavailable.
    }
    final activeKeys = <String>{};
    final now = DateTime.now();

    for (final task in tasks) {
      if (session != _session) return;
      if (Outbox.instance.suppresses(task.id)) {
        pending.remove(task.id);
        continue;
      }
      if (!task.hasAlarm) continue;
      if (task.status != 'open' && task.status != 'in_progress') continue;
      // Never ring alarm for unclaimed Open Pool tasks; only ring for tasks assigned to this user
      if (task.isClaimable || (!task.isMine && task.isOpenToAll)) continue;

      final triggerTime = task.effectiveAlarmDateTime;
      // Never ring before/without an explicit alarm time
      if (triggerTime == null) continue;

      final key = _alarmPrefKey(task.id, triggerTime);
      activeKeys.add(key);
      activeKeys.add('snooze_${task.id}');
      final scheduledAt = pending.remove(task.id);

      if (await _hasTriggered(key)) {
        continue;
      }

      if (session != _session) return;
      if (!triggerTime.isAfter(now)) {
        if (now.difference(triggerTime) > const Duration(minutes: 30) ||
            await _alreadyDisplayed(task.id, triggerTime)) {
          continue;
        }
        if (scheduledAt == triggerTime.millisecondsSinceEpoch) {
          await _notificationsPlugin.cancel(id: task.id + 90000);
        }
        await markAlarmTriggered(task.id, triggerTime);
        await showAlarmNotification(
          taskId: task.id,
          title: task.title,
          priority: task.priorityDisplay,
          description: task.description,
          isOpenPool: false,
          playInAppTune: !background,
        );
        onAlarmRing?.call(task);
      } else {
        // Schedule future alarm (system background notification + exact in-app timer)
        if (scheduledAt != triggerTime.millisecondsSinceEpoch || upgrade.contains(task.id)) {
          await scheduleAlarmNotification(
            taskId: task.id,
            title: task.title,
            scheduledTime: triggerTime,
            description: task.description,
            isOpenPool: false,
          );
          if (session != _session) {
            await _notificationsPlugin.cancel(id: task.id + 90000);
            return;
          }
        }

        if (!background && !_scheduledTimers.containsKey(key)) {
          final delay = triggerTime.difference(DateTime.now());
          if (delay <= const Duration(days: 7)) {
            _scheduledTimers[key] = Timer(delay, () async {
              _scheduledTimers.remove(key);
              if (await _hasTriggered(key) || session != _session) return;
              if (await _alreadyDisplayed(task.id, triggerTime)) return;
              await _notificationsPlugin.cancel(id: task.id + 90000);
              await markAlarmTriggered(task.id, triggerTime);
              await showAlarmNotification(
                taskId: task.id,
                title: task.title,
                priority: task.priorityDisplay,
                description: task.description,
                isOpenPool: false,
                playInAppTune: !background,
              );
              onAlarmRing?.call(task);
            });
          }
        }
      }
    }

    if (session != _session) return;
    for (final id in pending.keys) {
      await _notificationsPlugin.cancel(id: id + 90000);
      final prefs = await SharedPreferences.getInstance();
      await prefs.remove('scheduled_${Outbox.instance.owner}_$id');
    }
    // Cancel timers for completed/cancelled/removed tasks
    final keysToRemove = _scheduledTimers.keys
        .where((k) => !activeKeys.contains(k))
        .toList();
    for (final k in keysToRemove) {
      _scheduledTimers.remove(k)?.cancel();
    }
  }

  Future<void> showJobNotification({
    required String jobCode,
    required String customerName,
    required String device,
    int? badgeCount,
  }) async {
    await init();

    final androidDetails = AndroidNotificationDetails(
      jobChannelId,
      'Job Assignments',
      channelDescription:
          'Notifications when new repair jobs are assigned to you',
      importance: Importance.max,
      priority: Priority.high,
      showWhen: true,
      channelShowBadge: true,
      number: badgeCount,
      visibility: NotificationVisibility.public,
      groupKey: 'zyndesk_jobs_group',
      icon: '@mipmap/ic_launcher',
    );

    final notificationDetails = NotificationDetails(android: androidDetails,iOS:const DarwinNotificationDetails());

    final cleanDevice = device.trim();
    final cleanCustomer = customerName.trim();
    final body = cleanDevice.isNotEmpty
        ? '$cleanDevice${cleanCustomer.isNotEmpty ? ' • $cleanCustomer' : ''}'
        : cleanCustomer;

    await _notificationsPlugin.show(
      id: jobCode.hashCode & 0x7fffffff,
      title: 'New Job Assigned: $jobCode',
      body: body.isEmpty ? 'A new repair job has been assigned to you.' : body,
      notificationDetails: notificationDetails,
      payload: jsonEncode({'type': 'job_assigned', 'job_code': jobCode}),
    );
    markEventSeen('job_${jobCode}_job_assigned');
  }
}
