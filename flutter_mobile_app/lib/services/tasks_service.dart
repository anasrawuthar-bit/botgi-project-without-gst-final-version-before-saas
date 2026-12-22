import 'work_snapshot.dart';
import '../services/outbox.dart';
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import '../config/app_config.dart';
import '../models/task_model.dart';
import '../utils/app_exceptions.dart';
import 'api_client.dart';
import 'auth_service.dart';

class TasksService {
  TasksService(this._authService);

  /// Converts exceptions and raw server responses into clear, human-friendly error messages.
  static String formatError(Object error) {
    return AppException.getDisplayMessage(error);
  }

  final AuthService _authService;
  AuthService get authService => _authService;

  TaskMetrics _cachedMetrics = TaskMetrics();
  TaskMetrics get cachedMetrics => _cachedMetrics;

  final Map<String, TaskListResponse> _tasksCache = {};

  String _buildCacheKey({
    String status = 'active',
    String priority = '',
    String query = '',
    bool mineOnly = false,
    bool poolOnly = false,
    bool createdByMe = false,
  }) {
    return '${status}_${priority}_${query}_${mineOnly}_${poolOnly}_$createdByMe';
  }

  TaskListResponse? getCachedTasksWithMetrics({
    String status = 'active',
    String priority = '',
    String query = '',
    bool mineOnly = false,
    bool poolOnly = false,
    bool createdByMe = false,
  }) {
    final key = _buildCacheKey(
      status: status,
      priority: priority,
      query: query,
      mineOnly: mineOnly,
      poolOnly: poolOnly,
      createdByMe: createdByMe,
    );
    return _tasksCache[key];
  }

  void invalidateTasksCache() {
    _tasksCache.clear();
  }

  Future<TaskListResponse> fetchTasksWithMetrics({
    String status = 'active',
    String priority = '',
    String query = '',
    bool mineOnly = false,
    bool poolOnly = false,
    bool createdByMe = false,
  }) async {
    final queryParams = <String, String>{};
    if (status.isNotEmpty) queryParams['status'] = status;
    if (priority.isNotEmpty) queryParams['priority'] = priority;
    if (query.isNotEmpty) {
      queryParams['q'] = query;
      queryParams['query'] = query;
    }
    if (mineOnly) queryParams['mine'] = '1';
    if (poolOnly) queryParams['pool'] = '1';
    if (createdByMe) queryParams['created_by'] = '1';

    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/tasks/').replace(
      queryParameters: queryParams.isEmpty ? null : queryParams,
    );

    final body = await WorkSnapshot.get(_authService,uri);

    final tasksJson = body['tasks'];
    final metricsJson = body['metrics'];

    final tasks = (tasksJson is List)
        ? tasksJson.whereType<Map<String, dynamic>>().map(TaskModel.fromJson).toList(growable: false)
        : <TaskModel>[];

    final metrics = (metricsJson is Map<String, dynamic>)
        ? TaskMetrics.fromJson(metricsJson)
        : TaskMetrics(
            total: tasks.length,
            active: tasks.where((t) => t.status == 'open' || t.status == 'in_progress').length,
            urgent: tasks.where((t) => t.priority == 'urgent' && (t.status == 'open' || t.status == 'in_progress')).length,
            inProgress: tasks.where((t) => t.status == 'in_progress').length,
            open: tasks.where((t) => t.status == 'open').length,
            done: tasks.where((t) => t.status == 'done').length,
            pool: tasks.where((t) => t.isOpenToAll || t.assignedToId == null).length,
          );

    _cachedMetrics = metrics;
    final result = TaskListResponse(tasks: tasks, metrics: metrics);
    final key = _buildCacheKey(
      status: status,
      priority: priority,
      query: query,
      mineOnly: mineOnly,
      poolOnly: poolOnly,
      createdByMe: createdByMe,
    );
    _tasksCache[key] = result;

    return result;
  }

  Future<List<TaskModel>> fetchTasks({
    String status = 'active',
    String priority = '',
    String query = '',
    bool mineOnly = false,
    bool poolOnly = false,
    bool createdByMe = false,
  }) async {
    final response = await fetchTasksWithMetrics(
      status: status,
      priority: priority,
      query: query,
      mineOnly: mineOnly,
      poolOnly: poolOnly,
      createdByMe: createdByMe,
    );
    return response.tasks;
  }

  Future<List<TaskModel>> fetchAlarmSnapshot() async {
    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/tasks/?mine=1&alarm_sync=1');
    final response = await _authService.apiClient.get(uri,headers:_authService.authHeaders());
    final body = ApiClient.safeJsonDecode(response.body);
    if (body['complete'] != true || body['tasks'] is! List) {
      throw const FormatException('Incomplete alarm snapshot');
    }
    return (body['tasks'] as List).cast<Map<String,dynamic>>().map(TaskModel.fromJson).toList();
  }

  Future<TaskModel> fetchTaskDetail(int taskId) async {
    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/tasks/$taskId/');
    final body = await WorkSnapshot.get(_authService,uri);

    final taskJson = body['task'];
    if (taskJson is! Map<String, dynamic>) {
      throw const AppException(
        message: 'Malformed task detail response received from server.',
        type: AppExceptionType.validation,
      );
    }

    return TaskModel.fromJson(taskJson);
  }

  Future<TaskModel> acceptTask(int taskId) async {
    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/tasks/$taskId/accept/');
    final response = await _authService.apiClient.post(
      uri,
      headers: _authService.authHeaders(),
    );
    final body = ApiClient.safeJsonDecode(response.body);

    final taskJson = body['task'];
    if (taskJson is! Map<String, dynamic>) {
      throw const AppException(
        message: 'Malformed task response from server.',
        type: AppExceptionType.validation,
      );
    }

    invalidateTasksCache();
    return TaskModel.fromJson(taskJson);
  }

  Future<TaskModel> releaseTask(int taskId) async {
    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/tasks/$taskId/release/');
    final response = await _authService.apiClient.post(
      uri,
      headers: _authService.authHeaders(),
    );
    final body = ApiClient.safeJsonDecode(response.body);

    final taskJson = body['task'];
    if (taskJson is! Map<String, dynamic>) {
      throw const AppException(
        message: 'Malformed task response from server.',
        type: AppExceptionType.validation,
      );
    }

    invalidateTasksCache();
    return TaskModel.fromJson(taskJson);
  }

  Future<TaskModel> reassignTask(int taskId, int assignedUserId) async {
    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/tasks/$taskId/reassign/');
    final response = await _authService.apiClient.post(
      uri,
      headers: _authService.authHeaders(),
      body: jsonEncode({'assigned_user_id': assignedUserId}),
    );
    final body = ApiClient.safeJsonDecode(response.body);

    final taskJson = body['task'];
    if (taskJson is! Map<String, dynamic>) {
      throw const AppException(
        message: 'Malformed task response from server.',
        type: AppExceptionType.validation,
      );
    }

    invalidateTasksCache();
    return TaskModel.fromJson(taskJson);
  }

  Future<TaskModel?> createTask({
    int? destinationChannelId,
    required String title,
    String description = '',
    int? sourceMessageId,
    String priority = 'medium',
    String? dueDate,
    int? assignedToId,
    int? assignedUserId,
    bool isPrivateChat = false,
    bool assignToMe = false,
    bool isOpenToAll = false,
    bool hasAlarm = false,
    String? alarmTime,
    int? jobReferenceId,
    String? jobCode,
    String? initialMessage,
  }) async {
    final payload = <String, dynamic>{
      'title': title,
      'description': description,
      'source_message_id': ?sourceMessageId,
      'priority': priority,
    };
    if (dueDate != null && dueDate.isNotEmpty) payload['due_date'] = dueDate;
    if (isOpenToAll) {
      payload['is_open_to_all'] = true;
    } else if (assignedUserId != null) {
      payload['assigned_user_id'] = assignedUserId;
    } else if (assignedToId != null) {
      payload['assigned_to_id'] = assignedToId;
    } else if (assignToMe) {
      payload['assign_to_me'] = true;
    }
    if (isPrivateChat) payload['is_private_chat'] = true;
    if (hasAlarm) payload['has_alarm'] = true;
    if (alarmTime != null && alarmTime.isNotEmpty) payload['alarm_time'] = alarmTime;
    if (jobReferenceId != null) payload['job_reference_id'] = jobReferenceId;
    if (jobCode != null && jobCode.isNotEmpty) payload['job_code'] = jobCode;
    if (initialMessage != null && initialMessage.isNotEmpty) {
      payload['initial_message'] = initialMessage;
    }

    if (destinationChannelId != null) payload['destination_channel_id'] = destinationChannelId;
    final body = await Outbox.instance.submit(_authService,'tasks/',payload,'New task');
    if (body == null || body['replayed']==true) return null;
    final taskJson = body['task'];
    if (taskJson is! Map<String, dynamic>) {
      throw const AppException(
        message: 'Malformed task response from server.',
        type: AppExceptionType.validation,
      );
    }

    invalidateTasksCache();
    return TaskModel.fromJson(taskJson);
  }

  Future<TaskModel> updateTask({
    required int taskId,
    String? title,
    String? description,
    String? priority,
    String? dueDate,
    int? assignedToId,
    bool? hasAlarm,
    String? alarmTime,
  }) async {
    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/tasks/$taskId/');
    final payload = <String, dynamic>{};
    if (title != null) payload['title'] = title;
    if (description != null) payload['description'] = description;
    if (priority != null) payload['priority'] = priority;
    if (dueDate != null) payload['due_date'] = dueDate;
    if (assignedToId != null) payload['assigned_to_id'] = assignedToId;
    if (hasAlarm != null) payload['has_alarm'] = hasAlarm;
    if (alarmTime != null) payload['alarm_time'] = alarmTime;

    final response = await _authService.apiClient.post(
      uri,
      headers: _authService.authHeaders(),
      body: jsonEncode(payload),
    );
    final body = ApiClient.safeJsonDecode(response.body);

    final taskJson = body['task'];
    if (taskJson is! Map<String, dynamic>) {
      throw const AppException(
        message: 'Malformed update response from server.',
        type: AppExceptionType.validation,
      );
    }

    invalidateTasksCache();
    return TaskModel.fromJson(taskJson);
  }

  Future<bool> updateTaskStatus(int taskId, String status, String? revision) async {
    final result = await Outbox.instance.submit(_authService, 'tasks/$taskId/status/',
      {'status':status},'Task #$taskId · $status',task:taskId,revision:revision);
    invalidateTasksCache();
    return result != null;
  }

  Future<TaskMessageModel> sendTaskMessage(int taskId, String bodyText) async {
    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/tasks/$taskId/message/');
    final response = await _authService.apiClient.post(
      uri,
      headers: _authService.authHeaders(),
      body: jsonEncode({'body': bodyText}),
    );
    final body = ApiClient.safeJsonDecode(response.body);

    final msgJson = body['message'];
    if (msgJson is! Map<String, dynamic>) {
      throw const AppException(
        message: 'Malformed message response from server.',
        type: AppExceptionType.validation,
      );
    }

    return TaskMessageModel.fromJson(msgJson);
  }

  Future<List<TaskMessageModel>> fetchTaskMessages(int taskId, {int? sinceId}) async {
    final queryParams = <String, String>{};
    if (sinceId != null) queryParams['since_id'] = sinceId.toString();

    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/tasks/$taskId/messages/').replace(
      queryParameters: queryParams.isEmpty ? null : queryParams,
    );

    final response = await _authService.apiClient.get(uri, headers: _authService.authHeaders());
    final body = ApiClient.safeJsonDecode(response.body);

    final messagesJson = body['messages'];
    if (messagesJson is! List) return [];

    return messagesJson
        .whereType<Map<String, dynamic>>()
        .map(TaskMessageModel.fromJson)
        .toList(growable: false);
  }

  Future<List<TechnicianItem>> fetchTechnicians() async {
    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/technicians/');
    final response = await _authService.apiClient.get(uri, headers: _authService.authHeaders());
    final body = ApiClient.safeJsonDecode(response.body);

    final techsJson = body['technicians'];
    if (techsJson is! List) return [];

    return techsJson
        .whereType<Map<String, dynamic>>()
        .map(TechnicianItem.fromJson)
        .toList(growable: false);
  }

  Future<List<QuickJobItem>> fetchQuickJobs({String query = ''}) async {
    final queryParams = <String, String>{};
    if (query.isNotEmpty) queryParams['q'] = query;

    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/jobs/quick-list/').replace(
      queryParameters: queryParams.isEmpty ? null : queryParams,
    );

    final response = await _authService.apiClient.get(uri, headers: _authService.authHeaders());
    final body = ApiClient.safeJsonDecode(response.body);

    final jobsJson = body['jobs'];
    if (jobsJson is! List) return [];

    return jobsJson
        .whereType<Map<String, dynamic>>()
        .map(QuickJobItem.fromJson)
        .toList(growable: false);
  }

  /// Connect to the real-time WebSocket room for a specific task with automatic reconnection.
  Stream<Map<String, dynamic>> connectToTaskChat(int taskId) async* {
    int backoff = 2;
    while (true) {
      final token = _authService.accessToken ?? '';
      if (token.isEmpty) break;

      final uri = Uri.parse('${AppConfig.wsBaseUrl}/ws/tasks/$taskId/').replace(
        queryParameters: {'token': token},
      );

      WebSocket? socket;
      try {
        socket = await WebSocket.connect(uri.toString());
        socket.pingInterval = const Duration(seconds: 15);
        backoff = 2; // Reset on successful connection

        await for (final data in socket) {
          if (data is String) {
            try {
              final decoded = jsonDecode(data);
              if (decoded is Map<String, dynamic>) {
                yield decoded;
              }
            } catch (_) {}
          }
        }
      } catch (_) {
        // Socket or network error; fall through to reconnect
      } finally {
        try {
          await socket?.close();
        } catch (_) {}
      }

      if (_authService.accessToken == null || _authService.accessToken!.isEmpty) {
        break;
      }

      await Future<void>.delayed(Duration(seconds: backoff));
      backoff = (backoff * 2).clamp(2, 30);
    }
  }

  /// Connect to the real-time WebSocket feed for technician tasks with automatic reconnection.
  Stream<Map<String, dynamic>> connectToTechTasks() async* {
    int backoff = 2;
    while (true) {
      final token = _authService.accessToken ?? '';
      if (token.isEmpty) break;

      final uri = Uri.parse('${AppConfig.wsBaseUrl}/ws/tech_tasks/').replace(
        queryParameters: {'token': token},
      );

      WebSocket? socket;
      try {
        socket = await WebSocket.connect(uri.toString());
        socket.pingInterval = const Duration(seconds: 15);
        backoff = 2; // Reset on successful connection

        await for (final data in socket) {
          if (data is String) {
            try {
              final decoded = jsonDecode(data);
              if (decoded is Map<String, dynamic>) {
                yield decoded;
              }
            } catch (_) {}
          }
        }
      } catch (_) {
        // Socket or network error; fall through to reconnect
      } finally {
        try {
          await socket?.close();
        } catch (_) {}
      }

      if (_authService.accessToken == null || _authService.accessToken!.isEmpty) {
        break;
      }

      await Future<void>.delayed(Duration(seconds: backoff));
      backoff = (backoff * 2).clamp(2, 30);
    }
  }
}
