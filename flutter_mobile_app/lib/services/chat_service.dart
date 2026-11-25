import 'dart:convert';
import 'package:http/http.dart' as http;

import '../config/app_config.dart';
import '../models/chat_model.dart';
import '../utils/app_exceptions.dart';
import 'api_client.dart';
import 'auth_service.dart';

class ChatMessagesSyncResult {
  const ChatMessagesSyncResult({
    required this.messages,
    this.deletedMessageIds = const <int>[],
    this.hiddenMessageIds = const <int>[],
  });

  final List<ChatMessageModel> messages;
  final List<int> deletedMessageIds;
  final List<int> hiddenMessageIds;
}

class ChatService {
  ChatService(this._authService);

  final AuthService _authService;

  ChatChannelsResponse? _cachedChannels;
  ChatChannelsResponse? get cachedChannels => _cachedChannels;

  int _cachedUnreadCount = 0;
  int get cachedUnreadCount => _cachedUnreadCount;

  Future<ChatChannelsResponse> fetchChannels() async {
    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/chat/channels/');
    final response = await _authService.apiClient.get(uri, headers: _authService.authHeaders());
    final body = ApiClient.safeJsonDecode(response.body);

    final parsed = ChatChannelsResponse.fromJson(body);
    _cachedChannels = parsed;
    return parsed;
  }

  Future<List<ChatMessageModel>> fetchMessages(int channelId, {int? sinceId}) async {
    final res = await fetchMessagesWithSync(channelId, sinceId: sinceId);
    return res.messages;
  }

  Future<ChatMessagesSyncResult> fetchMessagesWithSync(int channelId, {int? sinceId}) async {
    final queryParams = <String, String>{};
    if (sinceId != null && sinceId > 0) {
      queryParams['since_id'] = sinceId.toString();
    }
    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/chat/$channelId/messages/')
        .replace(queryParameters: queryParams.isNotEmpty ? queryParams : null);

    final response = await _authService.apiClient.get(uri, headers: _authService.authHeaders());
    final body = ApiClient.safeJsonDecode(response.body);

    final messagesJson = body['messages'] as List? ?? [];
    final deletedIds = (body['deleted_message_ids'] as List? ?? [])
        .map((e) => int.tryParse('$e') ?? 0)
        .where((id) => id > 0)
        .toList();
    final hiddenIds = (body['hidden_message_ids'] as List? ?? [])
        .map((e) => int.tryParse('$e') ?? 0)
        .where((id) => id > 0)
        .toList();
    return ChatMessagesSyncResult(
      messages: messagesJson
          .map((e) => ChatMessageModel.fromJson(e as Map<String, dynamic>))
          .toList(),
      deletedMessageIds: deletedIds,
      hiddenMessageIds: hiddenIds,
    );
  }

  Future<ChatMessageModel> sendMessage(int channelId, String text) async {
    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/chat/$channelId/send/');
    final response = await _authService.apiClient.post(
      uri,
      headers: {
        ..._authService.authHeaders(),
        'Content-Type': 'application/json',
      },
      body: jsonEncode({'text': text}),
    );
    final body = ApiClient.safeJsonDecode(response.body);

    final msgJson = body['message'] as Map<String, dynamic>?;
    if (msgJson == null) {
      throw const AppException(
        message: 'Malformed message response from server.',
        type: AppExceptionType.validation,
      );
    }
    return ChatMessageModel.fromJson(msgJson);
  }

  Future<ChatMessageModel> sendMediaMessage(
    int channelId, {
    required String filePath,
    String? text,
    required String messageType,
  }) async {
    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/chat/$channelId/send/');
    final request = http.MultipartRequest('POST', uri);
    request.headers.addAll(_authService.authHeaders());
    if (text != null && text.trim().isNotEmpty) {
      request.fields['text_content'] = text.trim();
    }
    request.fields['message_type'] = messageType;
    request.files.add(await http.MultipartFile.fromPath('media_file', filePath));

    final streamedResponse = await request.send();
    final response = await http.Response.fromStream(streamedResponse);
    final body = ApiClient.safeJsonDecode(response.body);

    final msgJson = body['message'] as Map<String, dynamic>?;
    if (msgJson == null) {
      throw const AppException(
        message: 'Malformed media response from server.',
        type: AppExceptionType.validation,
      );
    }
    return ChatMessageModel.fromJson(msgJson);
  }

  Future<ChatMessageModel> sendTaskMessage(
    int channelId, {
    required int taskId,
    String? text,
  }) async {
    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/chat/$channelId/send/');
    final response = await _authService.apiClient.post(
      uri,
      headers: {
        ..._authService.authHeaders(),
        'Content-Type': 'application/json',
      },
      body: jsonEncode({
        'linked_task_id': taskId,
        'message_type': 'task_card',
        if (text != null && text.trim().isNotEmpty) 'text': text.trim(),
      }),
    );
    final body = ApiClient.safeJsonDecode(response.body);

    final msgJson = body['message'] as Map<String, dynamic>?;
    if (msgJson == null) {
      throw const AppException(
        message: 'Malformed task response from server.',
        type: AppExceptionType.validation,
      );
    }
    return ChatMessageModel.fromJson(msgJson);
  }

  Future<ChatChannelModel> startOrGetDm(int targetUserId) async {
    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/chat/dm/start/');
    final response = await _authService.apiClient.post(
      uri,
      headers: {
        ..._authService.authHeaders(),
        'Content-Type': 'application/json',
      },
      body: jsonEncode({'target_user_id': targetUserId}),
    );
    final body = ApiClient.safeJsonDecode(response.body);

    return ChatChannelModel(
      id: body['channel_id'] as int? ?? 0,
      name: body['channel_name'] as String? ?? 'Direct Message',
      channelType: 'direct',
      isPrivate: true,
      partnerId: body['partner_id'] as int?,
      partnerName: body['partner_name'] as String? ?? '',
      partnerInitials: body['partner_initials'] as String? ?? '',
      partnerIsStaff: body['partner_is_staff'] == true,
    );
  }

  /// Deletes a chat message. [scope] is 'me' or 'everyone'.
  Future<void> deleteMessage(int messageId, {String scope = 'me'}) async {
    final uri = Uri.parse(
        '${AppConfig.baseUrl}/api/mobile/chat/messages/$messageId/delete/');
    final response = await _authService.apiClient.post(
      uri,
      headers: {
        ..._authService.authHeaders(),
        'Content-Type': 'application/json',
      },
      body: jsonEncode({'scope': scope}),
    );
    if (response.statusCode != 200) {
      final body = ApiClient.safeJsonDecode(response.body);
      throw AppException(
        message: body['error'] as String? ?? 'Failed to delete message.',
        type: AppExceptionType.server,
      );
    }
  }

  Future<int> fetchUnreadCount() async {
    try {
      final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/chat/unread-count/');
      final response = await _authService.apiClient.get(uri, headers: _authService.authHeaders());
      if (response.statusCode == 200) {
        final body = ApiClient.safeJsonDecode(response.body);
        final count = body['unread_count'] as int? ?? 0;
        _cachedUnreadCount = count;
        return count;
      }
    } catch (_) {}
    return _cachedUnreadCount;
  }
}
