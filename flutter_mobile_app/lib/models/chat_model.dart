class ChatChannelModel {
  final int id;
  final String name;
  final String channelType; // 'group' or 'direct'
  final bool isPrivate;
  final int? partnerId;
  final String partnerName;
  final String partnerInitials;
  final bool partnerIsStaff;
  final int unreadCount;
  final String? lastMessageText;
  final String? lastMessageSender;
  final String? lastMessageTime;
  final String updatedAt;

  const ChatChannelModel({
    required this.id,
    required this.name,
    required this.channelType,
    required this.isPrivate,
    this.partnerId,
    this.partnerName = '',
    this.partnerInitials = '',
    this.partnerIsStaff = false,
    this.unreadCount = 0,
    this.lastMessageText,
    this.lastMessageSender,
    this.lastMessageTime,
    this.updatedAt = '',
  });

  bool get isGroup => channelType == 'group';

  factory ChatChannelModel.fromJson(Map<String, dynamic> json) {
    final lastMsg = json['last_message'] as Map<String, dynamic>?;
    return ChatChannelModel(
      id: json['id'] as int? ?? 0,
      name: json['name'] as String? ?? 'Chat',
      channelType: json['channel_type'] as String? ?? 'group',
      isPrivate: json['is_private'] == true,
      partnerId: json['partner_id'] as int?,
      partnerName: json['partner_name'] as String? ?? '',
      partnerInitials: json['partner_initials'] as String? ?? '',
      partnerIsStaff: json['partner_is_staff'] == true,
      unreadCount: json['unread_count'] as int? ?? 0,
      lastMessageText: lastMsg?['text'] as String?,
      lastMessageSender: lastMsg?['sender_name'] as String?,
      lastMessageTime: lastMsg?['time'] as String?,
      updatedAt: json['updated_at'] as String? ?? '',
    );
  }
}

class ChatMessageMediaModel {
  final String fileName;
  final int fileSize;
  final int durationSeconds;
  final String mediaUrl;
  final String thumbUrl;
  final bool isPurged;

  const ChatMessageMediaModel({
    required this.fileName,
    required this.fileSize,
    required this.durationSeconds,
    required this.mediaUrl,
    this.thumbUrl = '',
    required this.isPurged,
  });

  String get effectiveThumbUrl => thumbUrl.isNotEmpty ? thumbUrl : mediaUrl;

  String get fileSizeFormatted {
    if (fileSize <= 0) return '';
    if (fileSize < 1024) return '$fileSize B';
    if (fileSize < 1024 * 1024) return '${(fileSize / 1024).toStringAsFixed(1)} KB';
    return '${(fileSize / (1024 * 1024)).toStringAsFixed(1)} MB';
  }

  factory ChatMessageMediaModel.fromJson(Map<String, dynamic> json) {
    return ChatMessageMediaModel(
      fileName: json['file_name'] as String? ?? '',
      fileSize: json['file_size'] as int? ?? 0,
      durationSeconds: json['duration_seconds'] as int? ?? 0,
      mediaUrl: json['media_url'] as String? ?? '',
      thumbUrl: json['thumb_url'] as String? ?? '',
      isPurged: json['is_purged'] == true,
    );
  }
}

class ChatMessageTaskCardModel {
  final int id;
  final String taskCode;
  final String title;
  final String description;
  final String priority;
  final String priorityDisplay;
  final String status;
  final String statusDisplay;
  final bool isOpenToAll;
  final String assignedName;
  final int? assignedUserId;
  final bool isClaimable;
  final bool hasAlarm;
  final bool isDone;
  final String resolutionNotes;
  final String? dueDateStr;
  final String? jobCode;
  final String? customerName;

  const ChatMessageTaskCardModel({
    required this.id,
    required this.taskCode,
    required this.title,
    required this.description,
    required this.priority,
    required this.priorityDisplay,
    required this.status,
    required this.statusDisplay,
    required this.isOpenToAll,
    required this.assignedName,
    this.assignedUserId,
    required this.isClaimable,
    required this.hasAlarm,
    required this.isDone,
    required this.resolutionNotes,
    this.dueDateStr,
    this.jobCode,
    this.customerName,
  });

  factory ChatMessageTaskCardModel.fromJson(Map<String, dynamic> json) {
    final jobRef = json['job_reference'] as Map<String, dynamic>?;
    return ChatMessageTaskCardModel(
      id: json['id'] as int? ?? 0,
      taskCode: json['task_code'] as String? ?? 'TSK',
      title: json['title'] as String? ?? '',
      description: json['description'] as String? ?? '',
      priority: json['priority'] as String? ?? 'medium',
      priorityDisplay: json['priority_display'] as String? ?? 'Medium',
      status: json['status'] as String? ?? 'open',
      statusDisplay: json['status_display'] as String? ?? 'Open',
      isOpenToAll: json['is_open_to_all'] == true,
      assignedName: json['assigned_name'] as String? ?? '',
      assignedUserId: json['assigned_user_id'] as int?,
      isClaimable: json['is_claimable'] == true,
      hasAlarm: json['has_alarm'] == true,
      isDone: json['is_done'] == true,
      resolutionNotes: json['resolution_notes'] as String? ?? '',
      dueDateStr: json['due_date_str'] as String?,
      jobCode: jobRef?['job_code'] as String?,
      customerName: jobRef?['customer_name'] as String?,
    );
  }
}

class ChatReplyModel {
  const ChatReplyModel({required this.id, required this.senderName, required this.text, required this.fileName});

  final int id;
  final String senderName;
  final String text;
  final String fileName;

  factory ChatReplyModel.fromJson(Map<String, dynamic> json) => ChatReplyModel(
    id: json['id'] as int? ?? 0,
    senderName: (json['sender_name'] ?? 'User').toString(),
    text: (json['text_content'] ?? '').toString(),
    fileName: (json['file_name'] ?? '').toString(),
  );
}

class ChatMessageModel {
  final String? clientId;
  final int id;
  final int senderId;
  final String senderName;
  final String senderUsername;
  final String senderInitials;
  final bool isMe;
  final String messageType;
  final String textContent;
  final String readStatus; // 'sent', 'delivered', 'read'
  final String createdAtTime;
  final String createdAtIso;
  final ChatMessageMediaModel? media;
  final ChatMessageTaskCardModel? taskCard;
  final bool isDeleted;
  final bool canDeleteEveryone;
  final List<String> mentions;
  final bool isMentioned;
  final ChatReplyModel? replyTo;

  const ChatMessageModel({
    this.clientId,
    required this.id,
    required this.senderId,
    required this.senderName,
    required this.senderUsername,
    required this.senderInitials,
    required this.isMe,
    required this.messageType,
    required this.textContent,
    required this.readStatus,
    required this.createdAtTime,
    required this.createdAtIso,
    this.media,
    this.taskCard,
    this.isDeleted = false,
    this.canDeleteEveryone = false,
    this.mentions = const [],
    this.isMentioned = false,
    this.replyTo,
  });

  bool get isVoice =>
      messageType == 'voice' ||
      (media != null &&
          RegExp(r'\.(m4a|aac|mp3|wav|ogg|weba)$', caseSensitive: false)
              .hasMatch(media!.fileName));

  bool get isPhoto =>
      messageType == 'photo' ||
      (media != null &&
          !isVoice &&
          RegExp(r'\.(jpg|jpeg|png|gif|webp)$', caseSensitive: false)
              .hasMatch(media!.fileName));

  bool get isDocument =>
      messageType == 'document' || (media != null && !isPhoto && !isVoice);

  bool get isTaskCard =>
      messageType == 'task_card' || taskCard != null;

  factory ChatMessageModel.fromJson(Map<String, dynamic> json) {
    final mediaJson = json['media'] as Map<String, dynamic>?;
    final taskCardJson = json['task_card'] as Map<String, dynamic>?;

    return ChatMessageModel(
      clientId: json['client_id'] as String?,
      id: json['id'] as int? ?? 0,
      senderId: json['sender_id'] as int? ?? 0,
      senderName: json['sender_name'] as String? ?? 'User',
      senderUsername: json['sender_username'] as String? ?? '',
      senderInitials: json['sender_initials'] as String? ?? '',
      isMe: json['is_me'] == true,
      messageType: json['message_type'] as String? ?? 'text',
      textContent: json['text_content'] as String? ?? '',
      readStatus: json['read_status'] as String? ?? 'sent',
      createdAtTime: json['created_at_time'] as String? ?? '',
      createdAtIso: json['created_at_iso'] as String? ?? '',
      media: mediaJson != null ? ChatMessageMediaModel.fromJson(mediaJson) : null,
      taskCard: taskCardJson != null
          ? ChatMessageTaskCardModel.fromJson(taskCardJson)
          : null,
      isDeleted: json['is_deleted'] == true,
      canDeleteEveryone: json['can_delete_everyone'] == true,
      mentions: (json['mentions'] as List? ?? []).map((e) => e.toString()).toList(),
      isMentioned: json['is_mentioned'] == true,
      replyTo: json['reply_to'] is Map<String, dynamic>
          ? ChatReplyModel.fromJson(json['reply_to'] as Map<String, dynamic>)
          : null,
    );
  }
}

class TeamMemberModel {
  final int id;
  final String username;
  final String name;
  final String initials;
  final bool isStaff;
  final bool isTech;
  final String roleDisplay;

  const TeamMemberModel({
    required this.id,
    required this.username,
    required this.name,
    required this.initials,
    required this.isStaff,
    required this.isTech,
    required this.roleDisplay,
  });

  factory TeamMemberModel.fromJson(Map<String, dynamic> json) {
    return TeamMemberModel(
      id: json['id'] as int? ?? 0,
      username: json['username'] as String? ?? '',
      name: json['name'] as String? ?? '',
      initials: json['initials'] as String? ?? '',
      isStaff: json['is_staff'] == true,
      isTech: json['is_tech'] == true,
      roleDisplay: json['role_display'] as String? ?? 'Member',
    );
  }
}

class ChatChannelsResponse {
  final ChatChannelModel? workspaceGroup;
  final List<ChatChannelModel> dmChannels;
  final List<TeamMemberModel> teamMembers;

  const ChatChannelsResponse({
    this.workspaceGroup,
    required this.dmChannels,
    required this.teamMembers,
  });

  factory ChatChannelsResponse.fromJson(Map<String, dynamic> json) {
    final groupJson = json['workspace_group'] as Map<String, dynamic>?;
    final dmsJson = json['dm_channels'] as List? ?? [];
    final membersJson = json['team_members'] as List? ?? [];

    return ChatChannelsResponse(
      workspaceGroup: groupJson != null ? ChatChannelModel.fromJson(groupJson) : null,
      dmChannels: dmsJson.map((e) => ChatChannelModel.fromJson(e as Map<String, dynamic>)).toList(),
      teamMembers: membersJson.map((e) => TeamMemberModel.fromJson(e as Map<String, dynamic>)).toList(),
    );
  }
}
