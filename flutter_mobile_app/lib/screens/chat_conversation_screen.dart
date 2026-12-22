import '../services/outbox.dart';
import '../widgets/queued_chat_bubble.dart';
import 'dart:async';
import '../widgets/work_tools.dart';
import '../config/app_config.dart';
import '../services/push_messaging_service.dart';
import 'dart:io';

import 'package:audioplayers/audioplayers.dart';
import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:image_picker/image_picker.dart';
import 'package:path_provider/path_provider.dart';
import 'package:record/record.dart';

import '../models/chat_model.dart';
import '../services/auth_service.dart';
import '../services/chat_service.dart';
import '../services/jobs_service.dart';
import '../services/notification_service.dart';
import '../services/tasks_service.dart';
import '../utils/app_exceptions.dart';
import '../widgets/app_error_view.dart';
import '../widgets/app_snackbar.dart';
import '../widgets/cached_chat_image.dart';
import '../widgets/create_task_bottom_sheet.dart';
import '../widgets/voice_message_player.dart';
import 'task_detail_screen.dart';

class ChatConversationScreen extends StatefulWidget {
  const ChatConversationScreen({
    super.key,
    required this.channel,
    required this.chatService,
    required this.authService,
    this.tasksService,
    this.jobsService,
    this.teamMembers = const [],
  });

  final ChatChannelModel channel;
  final ChatService chatService;
  final AuthService authService;
  final TasksService? tasksService;
  final JobsService? jobsService;
  final List<TeamMemberModel> teamMembers;

  @override
  State<ChatConversationScreen> createState() => _ChatConversationScreenState();
}

class _ChatConversationScreenState extends State<ChatConversationScreen> {
  final TextEditingController _textController = TextEditingController();
  final ScrollController _scrollController = ScrollController();
  final FocusNode _focusNode = FocusNode();

  List<ChatMessageModel> _messages = [];
  String get _chatPath => 'chat/${widget.channel.id}/send/';
  StreamSubscription<(String, Json)>? _outgoing;

  void _refreshQueue() {
    if (mounted) setState(() {});
  }
  List<TeamMemberModel> _teamMembers = [];
  bool _showMentionPicker = false;
  String _mentionQuery = '';
  int _mentionStartOffset = -1;
  bool _isLoading = true;
  bool _isSending = false;
  bool _isPolling = false;
  int _readThrough=0;
  String _receipt(ChatMessageModel msg)=>msg.isMe && msg.id<=_readThrough?'read':msg.readStatus;
  int _syncCursor=0;
  WebSocket? _socket;
  Timer? _reconnect;
  Future<void> _connectChat() async {
    try {
      final socket = await WebSocket.connect('${AppConfig.wsBaseUrl}/ws/chat/${widget.channel.id}/', headers:widget.authService.authHeaders()).timeout(const Duration(seconds:10));
      if(!mounted){await socket.close();return;}
      _socket=socket;
      socket.pingInterval=const Duration(seconds:30);
      await for(final _ in socket){if(mounted)_pollNewMessages();}
    }catch(_){
      // Periodic sync stays active during a disconnect.
    }finally{
      _socket=null;
      if(mounted)_reconnect=Timer(const Duration(seconds:8),_connectChat);
    }
  }
  static final _drafts = <String,String>{};
  late final String _draftKey;
  bool _muted = false;
  bool _failed = false;
  final _removed = <int>{};
  (String,String)? _retryUpload;
  double? _uploaded;
  final _anchors = <int, GlobalKey>{};
  StreamSubscription<int>? _incoming;

  Future<void> _find([int? id]) async {
    final anchor = _anchors[id]?.currentContext;
    if (anchor != null) {
      await Scrollable.ensureVisible(anchor, alignment: .5);
      return;
    }
    final selected = await Navigator.push<ChatMessageModel>(context, MaterialPageRoute(builder: (_) =>
      ChatFinder(widget.authService,widget.channel.id,original:id)));
    if(mounted && selected!=null){
      setState(()=>_replyingTo=selected);
      _focusNode.requestFocus();
    }
  }

  Future<void> _preference([Map<String,dynamic>? body]) async {
    try {
      final response=await workRequest(widget.authService,'chat/${widget.channel.id}',body:body);
      if(!mounted)return;
      if(response.containsKey('muted'))setState(()=>_muted=response['muted']==true);
      if(response.containsKey('saved'))AppSnackbar.showInfo(context,response['saved']==true?'Message saved':'Removed from saved');
    }catch(e){if(mounted && body!=null)AppSnackbar.showError(context,e);}
  }
  ChatMessageModel? _replyingTo;
  int _newMessagesWhileReading = 0;
  String? _errorMessage;
  Timer? _pollingTimer;

  AudioRecorder? _audioRecorder;
  AudioPlayer? _incomingAudioPlayer;
  int _lastIncomingSoundMs = 0;
  bool _isRecording = false;
  int _recordDurationSeconds = 0;
  Timer? _recordTimer;
  String? _currentRecordPath;

  @override
  void initState() {
    super.initState();
    NotificationService.instance.activeChatChannelId = widget.channel.id;
    NotificationService.instance.clearChannelNotification(widget.channel.id);
    _draftKey = '${AppConfig.baseUrl}/${widget.authService.accessToken.hashCode}/${widget.channel.id}';
    _textController.text = _drafts.remove(_draftKey) ?? '';
    Outbox.instance.addListener(_refreshQueue);
    _outgoing = Outbox.instance.chatSent.stream.listen((event) {
      if (!mounted || event.$1 != _chatPath) return;
      final sent = ChatMessageModel.fromJson(event.$2);
      if (_messages.any((message) => message.id == sent.id)) return;
      setState(() {
        _errorMessage = null;
        _messages.add(sent);
        _messages.sort((a,b) => a.id.compareTo(b.id));
      });
    });
    _incoming = PushMessagingService.instance.chatUpdates.stream.listen((id){
      if(id==widget.channel.id)_pollNewMessages();
    });
    _preference();
    _audioRecorder = AudioRecorder();
    _scrollController.addListener(_handleScroll);
    _teamMembers = List<TeamMemberModel>.from(widget.teamMembers);
    if (_teamMembers.isEmpty) {
      _loadTeamMembersFallback();
    }
    _loadInitialMessages();
    _startPolling();
    _connectChat();
  }

  void _handleScroll() {
    if (_scrollController.hasClients && _scrollController.offset < 120 && _newMessagesWhileReading > 0) {
      setState(() => _newMessagesWhileReading = 0);
    }
  }

  Future<void> _loadTeamMembersFallback() async {
    try {
      final resp = await widget.chatService.fetchChannels();
      if (mounted && resp.teamMembers.isNotEmpty) {
        setState(() {
          _teamMembers = resp.teamMembers;
        });
      }
    } catch (_) {}
  }

  List<TeamMemberModel> get _filteredMentionMembers {
    final q = _mentionQuery.trim().toLowerCase();
    final filtered = _teamMembers.where((m) {
      if (q.isEmpty) return true;
      return m.username.toLowerCase().contains(q) || m.name.toLowerCase().contains(q);
    }).toList();
    return filtered.take(8).toList();
  }

  void _onComposerChanged(String val) {
    final sel = _textController.selection;
    final cursor = sel.isValid && sel.baseOffset >= 0 ? sel.baseOffset : val.length;
    final beforeCursor = cursor <= val.length ? val.substring(0, cursor) : val;
    final match = RegExp(r'(?:^|\s)@([a-zA-Z0-9_.\-]*)$').firstMatch(beforeCursor);
    if (match != null) {
      final query = match.group(1) ?? '';
      final startOffset = cursor - query.length - 1;
      setState(() {
        _showMentionPicker = true;
        _mentionQuery = query;
        _mentionStartOffset = startOffset;
      });
    } else if (_showMentionPicker) {
      setState(() {
        _showMentionPicker = false;
        _mentionQuery = '';
        _mentionStartOffset = -1;
      });
    } else {
      setState(() {});
    }
  }

  void _insertMention(TeamMemberModel member) {
    final text = _textController.text;
    final sel = _textController.selection;
    final cursor = sel.isValid && sel.baseOffset >= 0 ? sel.baseOffset : text.length;
    final start = (_mentionStartOffset >= 0 && _mentionStartOffset <= cursor) ? _mentionStartOffset : cursor;
    final replacement = '@${member.username} ';
    final nextText = text.replaceRange(start, cursor, replacement);
    final nextCursor = start + replacement.length;
    _textController.value = TextEditingValue(
      text: nextText,
      selection: TextSelection.collapsed(offset: nextCursor),
    );
    setState(() {
      _showMentionPicker = false;
      _mentionQuery = '';
      _mentionStartOffset = -1;
    });
    _focusNode.requestFocus();
  }

  Widget _buildMentionRichText(String text, TextStyle baseStyle, {required bool isMe}) {
    final regex = RegExp(r'@([a-zA-Z0-9_.\-]+)');
    final matches = regex.allMatches(text).toList();
    if (matches.isEmpty) {
      return Text(text, style: baseStyle);
    }
    final spans = <InlineSpan>[];
    int lastEnd = 0;
    for (final m in matches) {
      if (m.start > lastEnd) {
        spans.add(TextSpan(text: text.substring(lastEnd, m.start)));
      }
      spans.add(
        TextSpan(
          text: m.group(0),
          style: baseStyle.copyWith(
            fontWeight: FontWeight.w800,
            color: isMe ? const Color(0xFFFEF08A) : const Color(0xFF1D4ED8),
            decoration: TextDecoration.underline,
            decorationColor: isMe ? const Color(0xFFFEF08A) : const Color(0xFF1D4ED8),
          ),
        ),
      );
      lastEnd = m.end;
    }
    if (lastEnd < text.length) {
      spans.add(TextSpan(text: text.substring(lastEnd)));
    }
    return Text.rich(TextSpan(style: baseStyle, children: spans));
  }

  @override
  void dispose() {
    if (NotificationService.instance.activeChatChannelId == widget.channel.id) {
      NotificationService.instance.activeChatChannelId = null;
    }
    _pollingTimer?.cancel();
    _recordTimer?.cancel();
    _audioRecorder?.dispose();
    _incomingAudioPlayer?.dispose();
    _reconnect?.cancel();
    _socket?.close();
    Outbox.instance.removeListener(_refreshQueue);
    _outgoing?.cancel();
    _incoming?.cancel();
    if(_textController.text.isNotEmpty)_drafts[_draftKey]=_textController.text;
    _textController.dispose();
    _scrollController.dispose();
    _focusNode.dispose();
    super.dispose();
  }

  void _startPolling() {
    _pollingTimer?.cancel();
    _pollingTimer = Timer.periodic(const Duration(seconds: 3), (_) {
      if (mounted) {
        _pollNewMessages();
      }
    });
  }

  Future<void> _loadInitialMessages() async {
    setState(() {
      _isLoading = true;
      _errorMessage = null;
    });

    try {
      final msgs = await widget.chatService.fetchMessages(widget.channel.id);
      if (mounted) {
        setState(() {
          final ids = msgs.map((m) => m.id).toSet();
          _messages = [...msgs, ..._messages.where((m) => !ids.contains(m.id))]
            ..sort((a,b) => a.id.compareTo(b.id));
          _syncCursor=msgs.isEmpty?0:msgs.last.id;
          _isLoading = false;
        });
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          _isLoading = false;
          _errorMessage = AppException.getDisplayMessage(e);
        });
      }
    }
  }

  Future<void> _pollNewMessages() async {
    if (_isLoading || _isSending || _isPolling) return;
    _isPolling = true;
    final lastId = _syncCursor;
    try {
      final sync = await widget.chatService.fetchMessagesWithSync(
        widget.channel.id,
        sinceId: lastId,
      );
      if (!mounted) return;
      if (_errorMessage != null) setState(() => _errorMessage = null);
      if(sync.readThrough>_readThrough)setState(()=>_readThrough=sync.readThrough);
      if(sync.messages.isNotEmpty)_syncCursor=sync.messages.last.id;
      bool changed = false;
      int incoming=0;
      final deletedSet = sync.deletedMessageIds.toSet();
      final hiddenSet = sync.hiddenMessageIds.toSet();

      if (sync.messages.isNotEmpty || deletedSet.isNotEmpty || hiddenSet.isNotEmpty) {
        setState(() {
          _removed.addAll({...hiddenSet,...deletedSet});
          if(_removed.contains(_replyingTo?.id))_replyingTo=null;
          if (hiddenSet.isNotEmpty) {
            final before = _messages.length;
            _messages.removeWhere((m) => hiddenSet.contains(m.id));
            if (_messages.length != before) changed = true;
          }
          if (deletedSet.isNotEmpty) {
            for (int i = 0; i < _messages.length; i++) {
              final m = _messages[i];
              if (deletedSet.contains(m.id) && !m.isDeleted) {
                _messages[i] = ChatMessageModel(
                  id: m.id,
                  senderId: m.senderId,
                  senderName: m.senderName,
                  senderUsername: m.senderUsername,
                  senderInitials: m.senderInitials,
                  isMe: m.isMe,
                  messageType: 'deleted',
                  textContent: 'This message was deleted',
                  readStatus: m.readStatus,
                  createdAtTime: m.createdAtTime,
                  createdAtIso: m.createdAtIso,
                  isDeleted: true,
                );
                changed = true;
              }
            }
          }
          final existingIds = _messages.map((m) => m.id).toSet();
          for (final m in sync.messages) {
            if (!existingIds.contains(m.id)) {
              _messages.add(m);
              if(!m.isMe)incoming++;
              changed = true;
            }
          }
          _messages.sort((a,b)=>a.id.compareTo(b.id));
        });
        if (changed && incoming>0) {
          if (!_scrollController.hasClients || _scrollController.offset < 120) {
            _scrollToBottom();
          } else {
            setState(() => _newMessagesWhileReading += incoming);
          }
        }
        if (changed) {
          final latest = _messages.isNotEmpty ? _messages.last : null;
          if (latest != null &&
              !latest.isMe &&
              latest.messageType != 'system' &&
              sync.messages.any((m) => m.id == latest.id)) {
            if (!_muted) _playIncomingMessageSound();
          }
        }
      }
    } catch (_) {
      // Ignore background poll errors
    } finally {
      _isPolling = false;
    }
  }

  Future<void> _playIncomingMessageSound() async {
    final nowMs = DateTime.now().millisecondsSinceEpoch;
    if (nowMs - _lastIncomingSoundMs < 800) return;
    _lastIncomingSoundMs = nowMs;
    try {
      _incomingAudioPlayer ??= AudioPlayer()..setPlayerMode(PlayerMode.lowLatency);
      await _incomingAudioPlayer!.stop();
      await _incomingAudioPlayer!.play(AssetSource('audio/zyndesk_notify.wav'));
    } catch (_) {
      // Ignore audio focus/platform issues
    }
  }

  void _scrollToBottom({bool instant = false}) {
    if (_newMessagesWhileReading != 0 && mounted) {
      setState(() => _newMessagesWhileReading = 0);
    }
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (_scrollController.hasClients) {
        if (instant) {
          _scrollController.jumpTo(0.0);
        } else {
          _scrollController.animateTo(
            0.0,
            duration: const Duration(milliseconds: 220),
            curve: Curves.easeOut,
          );
        }
      }
    });
  }

  Future<void> _handleSendMessage() => _queueChat();

  Future<void> _queueChat({String? file, String? type}) async {
    final text = _textController.text.trim();
    if (_isSending || (text.isEmpty && file == null)) return;
    final reply = _replyingTo;
    setState(() {
      _showMentionPicker = false;
      _mentionQuery = '';
      _mentionStartOffset = -1;
      _isSending = true;
      _retryUpload = null;
      if (file != null) _uploaded = 0;
    });
    try {
      await Outbox.instance.submit(
        widget.authService, 'chat/${widget.channel.id}/send/',
        {'text_content': text, 'reply_to_id': ?reply?.id,
         'message_type': ?type},
        'Chat ${widget.channel.id} · ${type ?? "message"}',
        filePath: file, fileField: 'media_file',
        onSaved: () {
          if (!mounted) return;
          setState(() {
            if (_textController.text.trim() == text) _textController.clear();
            if (_replyingTo?.id == reply?.id) _replyingTo = null;
            _failed = false;
            if (file == null) _isSending = false;
          });
          _scrollToBottom();
        },
        progress: file == null ? null : (v) {
          if (mounted && _isSending) setState(() => _uploaded = v);
        },
      );
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _failed = file == null;
        if (file != null) _retryUpload = (file,type!);
      });
      AppSnackbar.showError(context,e);
    } finally {
      if (mounted && (file != null || _failed)) setState(() { _isSending = false; _uploaded = null; });
    }
  }

  Future<void> _pickAndSendPhoto(ImageSource source) async {
    try {
      final picker = ImagePicker();
      final picked = await picker.pickImage(
        source: source,
        imageQuality: 82,
        maxWidth: 1920,
        maxHeight: 1920,
      );
      if (picked == null || !mounted) return;
      await _showPhotoSendPreview(picked.path);
    } catch (e) {
      if (mounted) {
        AppSnackbar.showError(context, 'Unable to pick photo: $e');
      }
    }
  }

  Future<void> _pickAndSendDocument() async {
    try {
      final files = await FilePicker.pickFiles(type: FileType.any);
      if (files.isEmpty || files.first.path == null || !mounted) return;
      await _showDocumentSendPreview(files.first.path!, files.first.name);
    } catch (e) {
      if (mounted) {
        AppSnackbar.showError(context, 'Unable to pick document: $e');
      }
    }
  }

  /// Shows a preview dialog before sending a photo; user can add caption.
  Future<void> _showPhotoSendPreview(String filePath) async {
    final captionCtrl = TextEditingController();
    final file = File(filePath);
    final confirmed = await showDialog<bool>(
      context: context,
      barrierDismissible: false,
      builder: (ctx) => Dialog(
        insetPadding: const EdgeInsets.all(16),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            // Header
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 14, 8, 0),
              child: Row(
                children: [
                  const Icon(Icons.image_rounded, size: 20, color: Color(0xFF2563EB)),
                  const SizedBox(width: 8),
                  const Text('Send Photo', style: TextStyle(fontWeight: FontWeight.bold, fontSize: 16)),
                  const Spacer(),
                  IconButton(icon: const Icon(Icons.close), onPressed: () => Navigator.of(ctx).pop(false)),
                ],
              ),
            ),
            // Preview
            Flexible(
              child: Padding(
                padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                child: ClipRRect(
                  borderRadius: BorderRadius.circular(12),
                  child: Image.file(file, fit: BoxFit.contain),
                ),
              ),
            ),
            // Caption
            Padding(
              padding: const EdgeInsets.fromLTRB(12, 4, 12, 4),
              child: TextField(
                controller: captionCtrl,
                maxLines: 3,
                minLines: 1,
                decoration: InputDecoration(
                  hintText: 'Add a caption...',
                  hintStyle: const TextStyle(fontSize: 13),
                  filled: true,
                  fillColor: Colors.grey.shade100,
                  border: OutlineInputBorder(borderRadius: BorderRadius.circular(10), borderSide: BorderSide.none),
                  contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                ),
              ),
            ),
            // Actions
            Padding(
              padding: const EdgeInsets.fromLTRB(12, 4, 12, 14),
              child: Row(
                children: [
                  Expanded(
                    child: OutlinedButton(
                      onPressed: () => Navigator.of(ctx).pop(false),
                      style: OutlinedButton.styleFrom(shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10))),
                      child: const Text('Cancel'),
                    ),
                  ),
                  const SizedBox(width: 10),
                  Expanded(
                    child: ElevatedButton.icon(
                      onPressed: () => Navigator.of(ctx).pop(true),
                      icon: const Icon(Icons.send_rounded, size: 17),
                      label: const Text('Send'),
                      style: ElevatedButton.styleFrom(
                        backgroundColor: const Color(0xFF2563EB),
                        foregroundColor: Colors.white,
                        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
    if (confirmed == true && mounted) {
      final caption = captionCtrl.text.trim();
      if (caption.isNotEmpty) _textController.text = caption;
      await _sendMedia(filePath, 'photo');
    }
    captionCtrl.dispose();
  }

  /// Shows a preview bottom sheet before sending a document.
  Future<void> _showDocumentSendPreview(String filePath, String fileName) async {
    final captionCtrl = TextEditingController();
    final file = File(filePath);
    final fileSizeBytes = await file.length();
    String sizeStr;
    if (fileSizeBytes < 1024) {
      sizeStr = '$fileSizeBytes B';
    } else if (fileSizeBytes < 1024 * 1024) {
      sizeStr = '${(fileSizeBytes / 1024).toStringAsFixed(1)} KB';
    } else {
      sizeStr = '${(fileSizeBytes / (1024 * 1024)).toStringAsFixed(1)} MB';
    }

    if (!mounted) return;
    final confirmed = await showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      shape: const RoundedRectangleBorder(borderRadius: BorderRadius.vertical(top: Radius.circular(20))),
      builder: (ctx) => Padding(
        padding: EdgeInsets.only(bottom: MediaQuery.of(ctx).viewInsets.bottom),
        child: SafeArea(
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    const Icon(Icons.description_rounded, color: Color(0xFF2563EB), size: 20),
                    const SizedBox(width: 8),
                    const Text('Send Document', style: TextStyle(fontWeight: FontWeight.bold, fontSize: 16)),
                    const Spacer(),
                    IconButton(icon: const Icon(Icons.close), onPressed: () => Navigator.of(ctx).pop(false)),
                  ],
                ),
                const SizedBox(height: 10),
                Container(
                  padding: const EdgeInsets.all(14),
                  decoration: BoxDecoration(
                    color: const Color(0xFFF1F5F9),
                    borderRadius: BorderRadius.circular(12),
                  ),
                  child: Row(
                    children: [
                      Container(
                        padding: const EdgeInsets.all(10),
                        decoration: BoxDecoration(
                          color: const Color(0xFF2563EB).withValues(alpha: 0.12),
                          borderRadius: BorderRadius.circular(10),
                        ),
                        child: const Icon(Icons.insert_drive_file_rounded, color: Color(0xFF2563EB), size: 28),
                      ),
                      const SizedBox(width: 12),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(fileName, maxLines: 2, overflow: TextOverflow.ellipsis,
                                style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 14)),
                            const SizedBox(height: 2),
                            Text(sizeStr, style: TextStyle(fontSize: 12, color: Colors.grey.shade600)),
                          ],
                        ),
                      ),
                    ],
                  ),
                ),
                const SizedBox(height: 12),
                TextField(
                  controller: captionCtrl,
                  maxLines: 3,
                  minLines: 1,
                  decoration: InputDecoration(
                    hintText: 'Add a caption...',
                    hintStyle: const TextStyle(fontSize: 13),
                    filled: true,
                    fillColor: Colors.grey.shade100,
                    border: OutlineInputBorder(borderRadius: BorderRadius.circular(10), borderSide: BorderSide.none),
                    contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                  ),
                ),
                const SizedBox(height: 12),
                Row(
                  children: [
                    Expanded(
                      child: OutlinedButton(
                        onPressed: () => Navigator.of(ctx).pop(false),
                        style: OutlinedButton.styleFrom(shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10))),
                        child: const Text('Cancel'),
                      ),
                    ),
                    const SizedBox(width: 10),
                    Expanded(
                      child: ElevatedButton.icon(
                        onPressed: () => Navigator.of(ctx).pop(true),
                        icon: const Icon(Icons.send_rounded, size: 17),
                        label: const Text('Send'),
                        style: ElevatedButton.styleFrom(
                          backgroundColor: const Color(0xFF2563EB),
                          foregroundColor: Colors.white,
                          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                        ),
                      ),
                    ),
                  ],
                ),
              ],
            ),
          ),
        ),
      ),
    );
    if (confirmed == true && mounted) {
      final caption = captionCtrl.text.trim();
      if (caption.isNotEmpty) _textController.text = caption;
      await _sendMedia(filePath, 'document');
    }
    captionCtrl.dispose();
  }

  static const MethodChannel _docViewerChannel =
      MethodChannel('com.corezyn.zyndesk/doc_viewer');

  Future<File?> _downloadMediaToTemp(String url, String fileName) async {
    final uri = Uri.parse(AppConfig.baseUrl).resolve(url);
    if (uri.origin != Uri.parse(AppConfig.baseUrl).origin) return null;
    final response = await widget.authService.apiClient
        .get(uri, headers: widget.authService.authHeaders());
    if (response.statusCode != 200) return null;
    final tempDir = await getTemporaryDirectory();
    final safeName = fileName.isNotEmpty
        ? fileName.replaceAll(RegExp(r'[^A-Za-z0-9._-]'), '_')
        : 'file_${DateTime.now().millisecondsSinceEpoch}';
    final file = File('${tempDir.path}/$safeName');
    await file.writeAsBytes(response.bodyBytes);
    return file;
  }

  /// Opens a document/image in-app instead of launching browser.
  Future<void> _openDocumentInApp(ChatMessageModel msg) async {
    final media = msg.media!;
    final url = media.mediaUrl;
    final rawName = media.fileName.isNotEmpty ? media.fileName : 'Attachment';
    final fileName = rawName.toLowerCase();

    if (RegExp(r'\.(jpg|jpeg|png|gif|webp)$').hasMatch(fileName)) {
      _showPhotoPreview(url, fileName: rawName);
      return;
    }

    try {
      AppSnackbar.showInfo(context, 'Loading document...');
      final file = await _downloadMediaToTemp(url, rawName);
      if (!mounted) return;
      if (file == null) {
        AppSnackbar.showError(context, 'Could not download file.');
        return;
      }

      if (fileName.endsWith('.pdf')) {
        await Navigator.of(context).push(
          MaterialPageRoute(
            builder: (_) => _InAppPdfViewerScreen(
              filePath: file.path,
              fileName: rawName,
              channel: _docViewerChannel,
            ),
          ),
        );
        return;
      }

      // Non-PDF document: show clean in-app preview sheet with Open & Share
      await showModalBottomSheet(
        context: context,
        shape: const RoundedRectangleBorder(
          borderRadius: BorderRadius.vertical(top: Radius.circular(20)),
        ),
        builder: (ctx) => SafeArea(
          child: Padding(
            padding: const EdgeInsets.all(20),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                Container(
                  padding: const EdgeInsets.all(14),
                  decoration: BoxDecoration(
                    color: const Color(0xFF2563EB).withValues(alpha: 0.10),
                    shape: BoxShape.circle,
                  ),
                  child: const Icon(Icons.description_rounded, color: Color(0xFF2563EB), size: 32),
                ),
                const SizedBox(height: 12),
                Text(rawName, textAlign: TextAlign.center, style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 15)),
                if (media.fileSizeFormatted.isNotEmpty) ...[
                  const SizedBox(height: 4),
                  Text(media.fileSizeFormatted, style: TextStyle(fontSize: 12, color: Colors.grey.shade600)),
                ],
                const SizedBox(height: 18),
                Row(
                  children: [
                    Expanded(
                      child: OutlinedButton.icon(
                        onPressed: () async {
                          Navigator.of(ctx).pop();
                          await _docViewerChannel.invokeMethod('shareFile', {
                            'filePath': file.path,
                            'title': 'Share $rawName',
                          });
                        },
                        icon: const Icon(Icons.share_rounded, size: 18),
                        label: const Text('Share'),
                      ),
                    ),
                    const SizedBox(width: 10),
                    Expanded(
                      child: FilledButton.icon(
                        onPressed: () async {
                          Navigator.of(ctx).pop();
                          await _docViewerChannel.invokeMethod('openWithSystemApp', {
                            'filePath': file.path,
                          });
                        },
                        icon: const Icon(Icons.open_in_new_rounded, size: 18),
                        label: const Text('Open'),
                      ),
                    ),
                  ],
                ),
              ],
            ),
          ),
        ),
      );
    } catch (e) {
      if (mounted) AppSnackbar.showError(context, 'Could not open file: $e');
    }
  }

  /// Long-press options: delete for me / delete for everyone.
  void _showMessageOptions(ChatMessageModel msg) {
    if (msg.isDeleted) return;
    showModalBottomSheet(
      context: context,
      shape: const RoundedRectangleBorder(borderRadius: BorderRadius.vertical(top: Radius.circular(16))),
      builder: (ctx) => SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Container(
              width: 36,
              height: 4,
              margin: const EdgeInsets.only(top: 10, bottom: 8),
              decoration: BoxDecoration(color: Colors.grey.shade300, borderRadius: BorderRadius.circular(2)),
            ),
            ListTile(
              leading: const Icon(Icons.reply_rounded),
              title: const Text('Reply'),
              onTap: () {
                Navigator.of(ctx).pop();
                setState(() => _replyingTo = msg);
                _focusNode.requestFocus();
              },
            ),
            ListTile(leading: const Icon(Icons.bookmark_outline),title: const Text('Save / unsave'),onTap:(){
              Navigator.pop(ctx); _preference({'id':msg.id});
            }),
            if(widget.tasksService!=null && !msg.isTaskCard)
              ListTile(leading:const Icon(Icons.add_task),title:const Text('Create task from message'),onTap:(){
                Navigator.pop(ctx); _createNewTaskFromChat(msg);
              }),
            if (msg.canDeleteEveryone)
              ListTile(
                leading: const Icon(Icons.delete_forever_rounded, color: Color(0xFFDC2626)),
                title: const Text('Delete for Everyone', style: TextStyle(color: Color(0xFFDC2626), fontWeight: FontWeight.w600)),
                onTap: () {
                  Navigator.of(ctx).pop();
                  _confirmDeleteMessage(msg, 'everyone');
                },
              ),
            ListTile(
              leading: const Icon(Icons.delete_outline_rounded, color: Colors.grey),
              title: const Text('Delete for Me'),
              onTap: () {
                Navigator.of(ctx).pop();
                _confirmDeleteMessage(msg, 'me');
              },
            ),
            ListTile(
              leading: const Icon(Icons.close_rounded, color: Colors.grey),
              title: const Text('Cancel'),
              onTap: () => Navigator.of(ctx).pop(),
            ),
          ],
        ),
      ),
    );
  }

  Future<void> _confirmDeleteMessage(ChatMessageModel msg, String scope) async {
    try {
      await widget.chatService.deleteMessage(msg.id, scope: scope);
      if (!mounted) return;
      setState(() {
        _removed.add(msg.id);
        if(_replyingTo?.id==msg.id)_replyingTo=null;
        if (scope == 'everyone') {
          // Replace with deleted placeholder
          final idx = _messages.indexWhere((m) => m.id == msg.id);
          if (idx != -1) {
            _messages[idx] = ChatMessageModel(
              id: msg.id,
              senderId: msg.senderId,
              senderName: msg.senderName,
              senderUsername: msg.senderUsername,
              senderInitials: msg.senderInitials,
              isMe: msg.isMe,
              messageType: 'deleted',
              textContent: 'This message was deleted',
              readStatus: msg.readStatus,
              createdAtTime: msg.createdAtTime,
              createdAtIso: msg.createdAtIso,
              isDeleted: true,
            );
          }
        } else {
          _messages.removeWhere((m) => m.id == msg.id);
        }
      });
    } catch (e) {
      if (mounted) AppSnackbar.showError(context, e);
    }
  }

  /// Builds a date separator label (Today / Yesterday / date).
  Widget _buildDateSeparator(String label) {
    return Center(
      child: Container(
        margin: const EdgeInsets.symmetric(vertical: 10),
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 5),
        decoration: BoxDecoration(
          color: Colors.grey.shade200,
          borderRadius: BorderRadius.circular(20),
        ),
        child: Text(
          label,
          style: TextStyle(
            fontSize: 11.5,
            fontWeight: FontWeight.w600,
            color: Colors.grey.shade600,
          ),
        ),
      ),
    );
  }

  String _dateLabelFor(DateTime dt) {
    final now = DateTime.now();
    final today = DateTime(now.year, now.month, now.day);
    final msgDay = DateTime(dt.year, dt.month, dt.day);
    final diff = today.difference(msgDay).inDays;
    if (diff == 0) return 'Today';
    if (diff == 1) return 'Yesterday';
    // e.g. "18 Oct 2026"
    const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    return '${dt.day} ${months[dt.month - 1]} ${dt.year}';
  }

  Future<void> _startRecording() async {
    try {
      if (_audioRecorder == null) return;
      final hasPerm = await _audioRecorder!.hasPermission();
      if (!mounted) return;
      if (!hasPerm) {
        AppSnackbar.showError(context, 'Microphone permission is required to record audio.');
        return;
      }

      final tempDir = await getTemporaryDirectory();
      final filePath = '${tempDir.path}/voice_${DateTime.now().millisecondsSinceEpoch}.m4a';
      _currentRecordPath = filePath;

      await _audioRecorder!.start(
        const RecordConfig(encoder: AudioEncoder.aacLc, bitRate: 64000),
        path: filePath,
      );

      setState(() {
        _isRecording = true;
        _recordDurationSeconds = 0;
      });

      _recordTimer?.cancel();
      _recordTimer = Timer.periodic(const Duration(seconds: 1), (_) {
        if (mounted) {
          setState(() {
            _recordDurationSeconds++;
          });
        }
      });
    } catch (e) {
      if (mounted) {
        AppSnackbar.showError(context, 'Could not start audio recording: $e');
      }
    }
  }

  Future<void> _stopAndSendRecording() async {
    _recordTimer?.cancel();
    try {
      final path = await _audioRecorder?.stop();
      setState(() => _isRecording = false);
      final finalPath = path ?? _currentRecordPath;
      if (finalPath != null && await File(finalPath).exists()) {
        if(!mounted)return;
        final player=AudioPlayer();
        try {
          final send=await showDialog<bool>(context:context,builder:(ctx)=>AlertDialog(
            title:const Text('Review voice note'),
            content:Row(children:[
              IconButton(tooltip:'Play',onPressed:()=>player.play(DeviceFileSource(finalPath)),icon:const Icon(Icons.play_arrow)),
              IconButton(tooltip:'Pause',onPressed:player.pause,icon:const Icon(Icons.pause)),
              Text('$_recordDurationSeconds seconds'),
            ]),actions:[
              TextButton(onPressed:()=>Navigator.pop(ctx,false),child:const Text('Discard')),
              FilledButton(onPressed:()=>Navigator.pop(ctx,true),child:const Text('Send')),
            ]));
          await player.stop();
          if(send==true && mounted)await _sendMedia(finalPath,'voice');
        }finally{await player.dispose();}
      }
    } catch (e) {
      if (mounted) {
        setState(() => _isRecording = false);
        AppSnackbar.showError(context, 'Failed to save recording: $e');
      }
    }
  }

  Future<void> _cancelRecording() async {
    _recordTimer?.cancel();
    try {
      final path = await _audioRecorder?.stop();
      setState(() => _isRecording = false);
      final finalPath = path ?? _currentRecordPath;
      if (finalPath != null) {
        final f = File(finalPath);
        if (await f.exists()) {
          await f.delete();
        }
      }
    } catch (_) {
      if (mounted) setState(() => _isRecording = false);
    }
  }

  Future<void> _sendMedia(String filePath, String messageType) =>
      _queueChat(file:filePath, type:messageType);

  void _showAttachmentBottomSheet() {
    showModalBottomSheet(
      context: context,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(20)),
      ),
      builder: (ctx) {
        return SafeArea(
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 20),
            child: Row(
              mainAxisAlignment: MainAxisAlignment.spaceEvenly,
              children: [
                _buildAttachOption(
                  icon: Icons.camera_alt_rounded,
                  color: const Color(0xFFEF4444),
                  label: 'Camera',
                  onTap: () {
                    Navigator.of(ctx).pop();
                    _pickAndSendPhoto(ImageSource.camera);
                  },
                ),
                _buildAttachOption(
                  icon: Icons.photo_library_rounded,
                  color: const Color(0xFF8B5CF6),
                  label: 'Gallery',
                  onTap: () {
                    Navigator.of(ctx).pop();
                    _pickAndSendPhoto(ImageSource.gallery);
                  },
                ),
                _buildAttachOption(
                  icon: Icons.insert_drive_file_rounded,
                  color: const Color(0xFF2563EB),
                  label: 'Document',
                  onTap: () {
                    Navigator.of(ctx).pop();
                    _pickAndSendDocument();
                  },
                ),
                if (widget.tasksService != null)
                  _buildAttachOption(
                    icon: Icons.task_alt_rounded,
                    color: const Color(0xFF10B981),
                    label: 'Task',
                    onTap: () {
                      Navigator.of(ctx).pop();
                      _createNewTaskFromChat();
                    },
                  ),
              ],
            ),
          ),
        );
      },
    );
  }

  Widget _buildAttachOption({
    required IconData icon,
    required Color color,
    required String label,
    required VoidCallback onTap,
  }) {
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(16),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            CircleAvatar(
              radius: 26,
              backgroundColor: color.withValues(alpha: 0.12),
              child: Icon(icon, color: color, size: 26),
            ),
            const SizedBox(height: 8),
            Text(
              label,
              style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w600),
            ),
          ],
        ),
      ),
    );
  }

  Future<void> _createNewTaskFromChat([ChatMessageModel? source]) async {
    if (widget.tasksService == null) return;
    final created = await CreateTaskBottomSheet.show(
      context,
      tasksService: widget.tasksService!,
      initialTitle: source == null ? null : _messageSnippet(source).characters.take(80).toString(),
      initialDescription: source == null ? null : _messageSnippet(source),
      sourceMessageId: source?.id,
      destinationChannelId: widget.channel.id,
      initialIsOpenPool: false,
    );
    if (created != null && mounted) {
      await _pollNewMessages();
    }
  }

  void _showPhotoPreview(String url, {String? fileName}) {
    final name = (fileName != null && fileName.isNotEmpty)
        ? fileName
        : 'zyndesk_${DateTime.now().millisecondsSinceEpoch}.jpg';
    showDialog(
      context: context,
      builder: (ctx) => Dialog(
        backgroundColor: Colors.black,
        insetPadding: const EdgeInsets.all(10),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
        child: Stack(
          alignment: Alignment.topRight,
          children: [
            Center(
              child: InteractiveViewer(
                child: ClipRRect(
                  borderRadius: BorderRadius.circular(12),
                  child: CachedChatImage(
                    imageUrl: url,
                    httpHeaders: widget.authService.authHeaders(),
                    fit: BoxFit.contain,
                    placeholder: (context) => const SizedBox(
                      height: 220,
                      child: Center(
                        child: CircularProgressIndicator(color: Colors.white70, strokeWidth: 2.5),
                      ),
                    ),
                    errorWidget: (context) => const SizedBox(
                      height: 220,
                      child: Center(
                        child: Icon(Icons.broken_image_rounded, size: 48, color: Colors.white54),
                      ),
                    ),
                  ),
                ),
              ),
            ),
            Positioned(
              top: 8,
              right: 8,
              child: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  IconButton.filled(
                    style: IconButton.styleFrom(backgroundColor: Colors.black54),
                    tooltip: 'Save to Gallery',
                    icon: const Icon(Icons.download_rounded, color: Colors.white),
                    onPressed: () async {
                      try {
                        final f = await _downloadMediaToTemp(url, name);
                        if (f == null) {
                          if (mounted) AppSnackbar.showError(context, 'Failed to download image.');
                          return;
                        }
                        await _docViewerChannel.invokeMethod('saveImageToGallery', {
                          'filePath': f.path,
                          'fileName': name,
                        });
                        if (mounted) AppSnackbar.showSuccess(context, 'Saved to Gallery.');
                      } catch (e) {
                        if (mounted) AppSnackbar.showError(context, 'Could not save: $e');
                      }
                    },
                  ),
                  const SizedBox(width: 6),
                  IconButton.filled(
                    style: IconButton.styleFrom(backgroundColor: Colors.black54),
                    tooltip: 'Share',
                    icon: const Icon(Icons.share_rounded, color: Colors.white),
                    onPressed: () async {
                      try {
                        final f = await _downloadMediaToTemp(url, name);
                        if (f == null) return;
                        await _docViewerChannel.invokeMethod('shareFile', {
                          'filePath': f.path,
                          'mimeType': 'image/*',
                          'title': 'Share Photo',
                        });
                      } catch (e) {
                        if (mounted) AppSnackbar.showError(context, 'Could not share: $e');
                      }
                    },
                  ),
                  const SizedBox(width: 6),
                  IconButton.filled(
                    style: IconButton.styleFrom(backgroundColor: Colors.black54),
                    icon: const Icon(Icons.close, color: Colors.white),
                    onPressed: () => Navigator.of(ctx).pop(),
                  ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final isGroup = widget.channel.isGroup;
    final confirmed = _messages.where((m) => m.isMe).map((m) => m.clientId).toSet();
    final pending = Outbox.instance.rows.where((row) =>
        row['path'] == _chatPath && !confirmed.contains(row['id'])).toList().reversed.toList();
    final empty = _messages.isEmpty && pending.isEmpty;

    return Scaffold(
      appBar: AppBar(
        titleSpacing: 0,
        title: Row(
          children: [
            CircleAvatar(
              radius: 18,
              backgroundColor: isGroup
                  ? const Color(0xFF2563EB)
                  : const Color(0xFF475569),
              child: isGroup
                  ? const Icon(Icons.groups_rounded, size: 20, color: Colors.white)
                  : Text(
                      widget.channel.partnerInitials.isNotEmpty
                          ? widget.channel.partnerInitials
                          : 'U',
                      style: const TextStyle(
                        color: Colors.white,
                        fontWeight: FontWeight.bold,
                        fontSize: 13,
                      ),
                    ),
            ),
            const SizedBox(width: 12),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    isGroup ? widget.channel.name : widget.channel.partnerName,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(
                      fontSize: 15,
                      fontWeight: FontWeight.bold,
                    ),
                  ),
                  Text(
                    isGroup
                        ? 'Workspace Team Chat'
                        : (widget.channel.partnerIsStaff ? 'Staff' : 'Technician'),
                    style: TextStyle(
                      fontSize: 11,
                      color: theme.colorScheme.onSurface.withValues(alpha: 0.6),
                    ),
                  ),
                ],
              ),
            ),
          ],
        ),
        actions: [
          IconButton(
            icon: const Icon(Icons.search),
            tooltip:'Find messages',
            onPressed:()=>_find(),
          ),
          IconButton(icon:Icon(_muted?Icons.notifications_off:Icons.notifications_outlined),
            tooltip:_muted?'Unmute chat':'Mute chat',onPressed:()=>_preference({'muted':!_muted})),
          IconButton(
            icon: const Icon(Icons.refresh_rounded, size: 20),
            tooltip: 'Refresh messages',
            onPressed: _loadInitialMessages,
          ),
        ],
      ),
      body: SafeArea(
        child: Column(
          children: [
            // Message Area
            Expanded(
              child: _isLoading && empty
                  ? const Center(child: CircularProgressIndicator())
                  : _errorMessage != null && empty
                      ? AppErrorView(
                          error: _errorMessage,
                          onRetry: _loadInitialMessages,
                        )
                      : empty
                          ? Center(
                              child: Column(
                                mainAxisAlignment: MainAxisAlignment.center,
                                children: [
                                  Icon(
                                    isGroup
                                        ? Icons.forum_outlined
                                        : Icons.chat_bubble_outline_rounded,
                                    size: 48,
                                    color: theme.colorScheme.outline
                                        .withValues(alpha: 0.5),
                                  ),
                                  const SizedBox(height: 12),
                                  Text(
                                    isGroup
                                        ? 'Start the team discussion!'
                                        : 'Send a message, photo, or task to ${widget.channel.partnerName}',
                                    style: TextStyle(
                                      color: theme.colorScheme.onSurface
                                          .withValues(alpha: 0.7),
                                      fontSize: 13,
                                    ),
                                  ),
                                ],
                              ),
                            )
                          : ListView.builder(
                              controller: _scrollController,
                              reverse: true,
                              padding: const EdgeInsets.symmetric(
                                horizontal: 16,
                                vertical: 12,
                              ),
                              itemCount: _messages.length + pending.length,
                              itemBuilder: (context, index) {
                                if (index < pending.length) {
                                  final row = pending[index];
                                  return QueuedChatBubble(
                                    key: ValueKey(row['id']),
                                    row: row,
                                    retry: () => Outbox.instance.change(row['id']),
                                  );
                                }
                                final msgIndex = _messages.length + pending.length - 1 - index;
                                final msg = _messages[msgIndex];
                                // Date separator: show if first message or day changed
                                Widget? separator;
                                if (msgIndex == 0) {
                                  final dt = DateTime.tryParse(msg.createdAtIso)?.toLocal();
                                  separator = _buildDateSeparator(dt != null ? _dateLabelFor(dt) : '');
                                } else {
                                  final prev = _messages[msgIndex - 1];
                                  final prevDt = DateTime.tryParse(prev.createdAtIso)?.toLocal();
                                  final curDt = DateTime.tryParse(msg.createdAtIso)?.toLocal();
                                  if (prevDt != null && curDt != null) {
                                    final prevDay = DateTime(prevDt.year, prevDt.month, prevDt.day);
                                    final curDay = DateTime(curDt.year, curDt.month, curDt.day);
                                    if (curDay.isAfter(prevDay)) {
                                      separator = _buildDateSeparator(_dateLabelFor(curDt));
                                    }
                                  }
                                }
                                final bubble = RepaintBoundary(
                                  child: GestureDetector(
                                    key: _anchors.putIfAbsent(msg.id,()=>GlobalKey()),
                                    onHorizontalDragEnd:(details){
                                      if(!msg.isDeleted && (details.primaryVelocity??0)>180){
                                        setState(()=>_replyingTo=msg); _focusNode.requestFocus();
                                      }
                                    },
                                    onLongPress: () => _showMessageOptions(msg),
                                    child: Column(
                                      crossAxisAlignment: msg.isMe ? CrossAxisAlignment.end : CrossAxisAlignment.start,
                                      children: [
                                        if (msg.replyTo != null && !_removed.contains(msg.replyTo!.id)) InkWell(onTap:()=>_find(msg.replyTo!.id),child:_buildReplyQuote(msg.replyTo!)),
                                        _buildMessageBubble(msg, isGroup),
                                      ],
                                    ),
                                  ),
                                );
                                if (separator != null) {
                                  return Column(
                                    mainAxisSize: MainAxisSize.min,
                                    children: [separator, bubble],
                                  );
                                }
                                return bubble;
                              },
                            ),
            ),

            if (_newMessagesWhileReading > 0)
              TextButton.icon(
                onPressed: _scrollToBottom,
                icon: const Icon(Icons.arrow_downward_rounded, size: 18),
                label: Text('$_newMessagesWhileReading new messages'),
              ),

            if (_replyingTo != null && !_isRecording)
              Container(
                padding: const EdgeInsets.fromLTRB(16, 8, 8, 8),
                color: theme.colorScheme.surfaceContainerHighest,
                child: Row(children: [
                  const Icon(Icons.reply_rounded, size: 20),
                  const SizedBox(width: 10),
                  Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                    Text('Replying to ${_replyingTo!.senderName}', style: const TextStyle(fontWeight: FontWeight.bold)),
                    Text(_messageSnippet(_replyingTo!), maxLines: 1, overflow: TextOverflow.ellipsis),
                  ])),
                  IconButton(tooltip: 'Cancel reply', onPressed: () => setState(() => _replyingTo = null), icon: const Icon(Icons.close)),
                ]),
              ),

            // Mention Autocomplete Popup
            if (_showMentionPicker && !_isRecording && _filteredMentionMembers.isNotEmpty)
              Container(
                constraints: const BoxConstraints(maxHeight: 185),
                decoration: BoxDecoration(
                  color: theme.colorScheme.surface,
                  border: Border(
                    top: BorderSide(
                      color: theme.colorScheme.outline.withValues(alpha: 0.2),
                    ),
                  ),
                  boxShadow: [
                    BoxShadow(
                      color: Colors.black.withValues(alpha: 0.06),
                      blurRadius: 8,
                      offset: const Offset(0, -2),
                    ),
                  ],
                ),
                child: ListView.separated(
                  shrinkWrap: true,
                  padding: const EdgeInsets.symmetric(vertical: 4),
                  itemCount: _filteredMentionMembers.length,
                  separatorBuilder: (_, _) => Divider(
                    height: 1,
                    color: theme.colorScheme.outline.withValues(alpha: 0.1),
                  ),
                  itemBuilder: (context, idx) {
                    final member = _filteredMentionMembers[idx];
                    return InkWell(
                      onTap: () => _insertMention(member),
                      child: Padding(
                        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
                        child: Row(
                          children: [
                            CircleAvatar(
                              radius: 14,
                              backgroundColor: const Color(0xFF2563EB).withValues(alpha: 0.14),
                              child: Text(
                                member.initials.isNotEmpty ? member.initials : member.name.characters.take(2).toString().toUpperCase(),
                                style: const TextStyle(
                                  fontSize: 11,
                                  fontWeight: FontWeight.w700,
                                  color: Color(0xFF2563EB),
                                ),
                              ),
                            ),
                            const SizedBox(width: 10),
                            Expanded(
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  Text(
                                    member.name.isNotEmpty ? member.name : member.username,
                                    style: const TextStyle(fontSize: 13, fontWeight: FontWeight.w600),
                                    overflow: TextOverflow.ellipsis,
                                  ),
                                  Text(
                                    '@${member.username}',
                                    style: TextStyle(
                                      fontSize: 11,
                                      color: theme.colorScheme.onSurface.withValues(alpha: 0.6),
                                    ),
                                  ),
                                ],
                              ),
                            ),
                            Text(
                              member.roleDisplay,
                              style: TextStyle(
                                fontSize: 11,
                                color: theme.colorScheme.onSurface.withValues(alpha: 0.55),
                              ),
                            ),
                          ],
                        ),
                      ),
                    );
                  },
                ),
              ),

            if (_uploaded!=null)LinearProgressIndicator(value:_uploaded),
            if (_retryUpload case final upload?)
              Row(mainAxisAlignment:MainAxisAlignment.center,children:[
                TextButton(onPressed:_isSending?null:()=>_sendMedia(upload.$1,upload.$2),child:Text('Retry ${upload.$2} upload')),
                IconButton(onPressed:()=>setState(()=>_retryUpload=null),icon:const Icon(Icons.close)),
              ]),
            if (_failed && !_isSending && _textController.text.trim().isNotEmpty)
              TextButton.icon(onPressed:_handleSendMessage,icon:const Icon(Icons.refresh),label:const Text('Not saved · Retry')),
            // Message Composer
            if (_isRecording)
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
                decoration: BoxDecoration(
                  color: theme.colorScheme.surface,
                  border: Border(
                    top: BorderSide(
                      color: theme.colorScheme.outline.withValues(alpha: 0.15),
                    ),
                  ),
                ),
                child: Row(
                  children: [
                    IconButton(
                      icon: const Icon(Icons.delete_outline_rounded, color: Colors.red, size: 26),
                      tooltip: 'Cancel recording',
                      onPressed: _cancelRecording,
                    ),
                    const SizedBox(width: 8),
                    Container(
                      width: 10,
                      height: 10,
                      decoration: const BoxDecoration(
                        color: Colors.red,
                        shape: BoxShape.circle,
                      ),
                    ),
                    const SizedBox(width: 8),
                    Text(
                      'Recording ${(_recordDurationSeconds ~/ 60)}:${(_recordDurationSeconds % 60).toString().padLeft(2, '0')}',
                      style: const TextStyle(
                        fontWeight: FontWeight.w700,
                        color: Colors.red,
                        fontSize: 14,
                      ),
                    ),
                    const Spacer(),
                    Container(
                      decoration: const BoxDecoration(
                        color: Color(0xFF10B981),
                        shape: BoxShape.circle,
                      ),
                      child: IconButton(
                        icon: const Icon(Icons.send_rounded, color: Colors.white, size: 20),
                        tooltip: 'Send voice message',
                        onPressed: _stopAndSendRecording,
                      ),
                    ),
                  ],
                ),
              )
            else
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                decoration: BoxDecoration(
                  color: theme.colorScheme.surface,
                  border: Border(
                    top: BorderSide(
                      color: theme.colorScheme.outline.withValues(alpha: 0.15),
                    ),
                  ),
                ),
                child: Row(
                  children: [
                    IconButton(
                      icon: const Icon(Icons.add_circle_outline_rounded, color: Color(0xFF2563EB), size: 26),
                      tooltip: 'Attach photo, document, or task',
                      onPressed: _isSending ? null : _showAttachmentBottomSheet,
                    ),
                    Expanded(
                      child: Container(
                        decoration: BoxDecoration(
                          color: theme.colorScheme.surfaceContainerHighest
                              .withValues(alpha: 0.5),
                          borderRadius: BorderRadius.circular(24),
                          border: Border.all(
                            color: theme.colorScheme.outline.withValues(alpha: 0.2),
                          ),
                        ),
                        child: TextField(
                          controller: _textController,
                          focusNode: _focusNode,
                          maxLines: 4,
                          minLines: 1,
                          textCapitalization: TextCapitalization.sentences,
                          onChanged: _onComposerChanged,
                          decoration: const InputDecoration(
                            hintText: 'Type a message...',
                            hintStyle: TextStyle(fontSize: 14),
                            contentPadding: EdgeInsets.symmetric(
                              horizontal: 16,
                              vertical: 10,
                            ),
                            border: InputBorder.none,
                          ),
                          onSubmitted: (_) => _handleSendMessage(),
                        ),
                      ),
                    ),
                    const SizedBox(width: 8),
                    if (_textController.text.trim().isNotEmpty)
                      Container(
                        decoration: const BoxDecoration(
                          color: Color(0xFF2563EB),
                          shape: BoxShape.circle,
                        ),
                        child: IconButton(
                          icon: _isSending
                              ? const SizedBox(
                                  width: 18,
                                  height: 18,
                                  child: CircularProgressIndicator(
                                    strokeWidth: 2,
                                    color: Colors.white,
                                  ),
                                )
                              : const Icon(Icons.send_rounded, color: Colors.white, size: 19),
                          onPressed: _isSending ? null : _handleSendMessage,
                        ),
                      )
                    else
                      Container(
                        decoration: BoxDecoration(
                          color: const Color(0xFF2563EB).withValues(alpha: 0.12),
                          shape: BoxShape.circle,
                        ),
                        child: IconButton(
                          icon: const Icon(Icons.mic_rounded, color: Color(0xFF2563EB), size: 24),
                          tooltip: 'Record voice message',
                          onPressed: _isSending ? null : _startRecording,
                        ),
                      ),
                  ],
                ),
              ),
          ],
        ),
      ),
    );
  }

  String _messageSnippet(ChatMessageModel msg) {
    if (msg.textContent.trim().isNotEmpty) return msg.textContent;
    if (msg.media?.fileName.isNotEmpty == true) return msg.media!.fileName;
    if (msg.taskCard != null) return msg.taskCard!.title;
    return 'Message';
  }

  Widget _buildReplyQuote(ChatReplyModel reply) {
    final snippet = reply.text.isNotEmpty ? reply.text : (reply.fileName.isNotEmpty ? reply.fileName : 'Message');
    return Container(
      constraints: BoxConstraints(maxWidth: MediaQuery.sizeOf(context).width * .72),
      margin: const EdgeInsets.only(top: 6),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 7),
      decoration: BoxDecoration(color: Theme.of(context).colorScheme.surfaceContainerHighest, borderRadius: BorderRadius.circular(10)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(reply.senderName, style: const TextStyle(fontSize: 12, fontWeight: FontWeight.bold)),
        Text(snippet, maxLines: 2, overflow: TextOverflow.ellipsis, style: const TextStyle(fontSize: 12)),
      ]),
    );
  }

  Widget _buildMessageBubble(ChatMessageModel msg, bool isGroup) {
    final theme = Theme.of(context);
    final isMe = msg.isMe;

    // Deleted message placeholder
    if (msg.isDeleted || msg.messageType == 'deleted') {
      return Align(
        alignment: isMe ? Alignment.centerRight : Alignment.centerLeft,
        child: Container(
          margin: const EdgeInsets.symmetric(vertical: 4),
          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
          decoration: BoxDecoration(
            color: theme.colorScheme.surfaceContainerHighest.withValues(alpha: 0.5),
            borderRadius: BorderRadius.circular(14),
            border: Border.all(color: Colors.grey.shade300),
          ),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(Icons.block_rounded, size: 14, color: Colors.grey.shade500),
              const SizedBox(width: 6),
              Text(
                'This message was deleted',
                style: TextStyle(fontSize: 13, fontStyle: FontStyle.italic, color: Colors.grey.shade500),
              ),
            ],
          ),
        ),
      );
    }

    if (msg.messageType == 'system') {
      return Center(
        child: Container(
          margin: const EdgeInsets.symmetric(vertical: 6),
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 4),
          decoration: BoxDecoration(
            color: theme.colorScheme.surfaceContainerHighest.withValues(alpha: 0.7),
            borderRadius: BorderRadius.circular(12),
          ),
          child: Text(
            msg.textContent,
            style: TextStyle(
              fontSize: 11,
              fontStyle: FontStyle.italic,
              color: theme.colorScheme.onSurface.withValues(alpha: 0.7),
            ),
          ),
        ),
      );
    }

    if (msg.isTaskCard && msg.taskCard != null) {
      return _buildTaskCardBubble(msg.taskCard!, isMe);
    }

    if (msg.isVoice && msg.media != null && msg.media!.mediaUrl.isNotEmpty) {
      return _buildVoiceBubble(msg, isMe);
    }

    if (msg.isPhoto && msg.media != null && msg.media!.mediaUrl.isNotEmpty) {
      return _buildPhotoBubble(msg, isMe);
    }

    if (msg.isDocument && msg.media != null && msg.media!.mediaUrl.isNotEmpty) {
      return _buildDocumentBubble(msg, isMe);
    }

    return Align(
      alignment: isMe ? Alignment.centerRight : Alignment.centerLeft,
      child: Container(
        margin: const EdgeInsets.symmetric(vertical: 4),
        constraints: BoxConstraints(
          maxWidth: MediaQuery.of(context).size.width * 0.66,
        ),
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
        decoration: BoxDecoration(
          color: isMe
              ? const Color(0xFF0F172A)
              : theme.colorScheme.surfaceContainerHighest.withValues(alpha: 0.8),
          borderRadius: BorderRadius.only(
            topLeft: const Radius.circular(16),
            topRight: const Radius.circular(16),
            bottomLeft: Radius.circular(isMe ? 16 : 4),
            bottomRight: Radius.circular(isMe ? 4 : 16),
          ),
          boxShadow: [
            BoxShadow(
              color: Colors.black.withValues(alpha: 0.04),
              blurRadius: 4,
              offset: const Offset(0, 2),
            ),
          ],
        ),
        child: Column(
          crossAxisAlignment:
              isMe ? CrossAxisAlignment.end : CrossAxisAlignment.start,
          children: [
            if (!isMe && isGroup) ...[
              Text(
                msg.senderName,
                style: const TextStyle(
                  fontSize: 11,
                  fontWeight: FontWeight.bold,
                  color: Color(0xFF2563EB),
                ),
              ),
              const SizedBox(height: 3),
            ],
            _buildMentionRichText(
              msg.textContent,
              TextStyle(
                fontSize: 14,
                color: isMe ? Colors.white : theme.colorScheme.onSurface,
                height: 1.3,
              ),
              isMe: isMe,
            ),
            const SizedBox(height: 4),
            Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Text(
                  msg.createdAtTime,
                  style: TextStyle(
                    fontSize: 10,
                    color: isMe
                        ? Colors.white.withValues(alpha: 0.6)
                        : theme.colorScheme.onSurface.withValues(alpha: 0.5),
                  ),
                ),
                if (isMe) ...[
                  const SizedBox(width: 4),
                  Icon(
                    _receipt(msg) == 'read'
                        ? Icons.done_all_rounded
                        : (_receipt(msg) == 'delivered'
                            ? Icons.done_all_rounded
                            : Icons.done_rounded),
                    size: 13,
                    color: _receipt(msg) == 'read'
                        ? const Color(0xFF38BDF8)
                        : Colors.white.withValues(alpha: 0.6),
                  ),
                ],
              ],
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildTaskCardBubble(ChatMessageTaskCardModel tc, bool isMe) {
    return Align(
      alignment: isMe ? Alignment.centerRight : Alignment.centerLeft,
      child: InkWell(
        onTap: () {
          if (widget.tasksService != null) {
            Navigator.of(context).push(
              MaterialPageRoute(
                builder: (_) => TaskDetailScreen(
                  taskId: tc.id,
                  tasksService: widget.tasksService!,
                  jobsService: widget.jobsService,
                ),
              ),
            );
          }
        },
        borderRadius: BorderRadius.circular(16),
        child: Container(
          margin: const EdgeInsets.symmetric(vertical: 6),
          constraints: BoxConstraints(
            maxWidth: MediaQuery.of(context).size.width * 0.82,
          ),
          padding: const EdgeInsets.all(14),
          decoration: BoxDecoration(
            color: Colors.white,
            borderRadius: BorderRadius.circular(16),
            border: Border.all(
              color: tc.priority == 'urgent'
                  ? const Color(0xFFEF4444)
                  : const Color(0xFF3B82F6),
              width: 1.5,
            ),
            boxShadow: [
              BoxShadow(
                color: Colors.black.withValues(alpha: 0.05),
                blurRadius: 8,
                offset: const Offset(0, 3),
              ),
            ],
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                    decoration: BoxDecoration(
                      color: const Color(0xFFEFF6FF),
                      borderRadius: BorderRadius.circular(6),
                    ),
                    child: Text(
                      tc.taskCode,
                      style: const TextStyle(
                        fontSize: 11,
                        fontWeight: FontWeight.bold,
                        color: Color(0xFF2563EB),
                      ),
                    ),
                  ),
                  Row(
                    children: [
                      if (tc.hasAlarm) ...[
                        const Icon(Icons.alarm_rounded, size: 14, color: Color(0xFFDC2626)),
                        const SizedBox(width: 4),
                      ],
                      Container(
                        padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                        decoration: BoxDecoration(
                          color: tc.isDone
                              ? const Color(0xFFDCFCE7)
                              : (tc.priority == 'urgent'
                                  ? const Color(0xFFFEF2F2)
                                  : const Color(0xFFF1F5F9)),
                          borderRadius: BorderRadius.circular(4),
                        ),
                        child: Text(
                          tc.isDone ? 'COMPLETED' : tc.priorityDisplay.toUpperCase(),
                          style: TextStyle(
                            fontSize: 10,
                            fontWeight: FontWeight.bold,
                            color: tc.isDone
                                ? const Color(0xFF16A34A)
                                : (tc.priority == 'urgent'
                                    ? const Color(0xFFDC2626)
                                    : const Color(0xFF475569)),
                          ),
                        ),
                      ),
                    ],
                  ),
                ],
              ),
              const SizedBox(height: 8),
              Text(
                tc.title,
                style: const TextStyle(
                  fontSize: 15,
                  fontWeight: FontWeight.w700,
                  color: Color(0xFF0F172A),
                ),
              ),
              if (tc.jobCode != null && tc.jobCode!.isNotEmpty) ...[
                const SizedBox(height: 4),
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                  decoration: BoxDecoration(
                    color: const Color(0xFFF8FAFC),
                    borderRadius: BorderRadius.circular(4),
                    border: Border.all(color: const Color(0xFFE2E8F0)),
                  ),
                  child: Text(
                    'Job: ${tc.jobCode} (${tc.customerName ?? ''})',
                    style: const TextStyle(fontSize: 11, color: Color(0xFF475569)),
                  ),
                ),
              ],
              if (tc.description.isNotEmpty) ...[
                const SizedBox(height: 6),
                Text(
                  tc.description,
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(fontSize: 12, color: Colors.grey.shade600),
                ),
              ],
              const SizedBox(height: 10),
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Text(
                    tc.isClaimable
                        ? '⚡ Available in Open Pool'
                        : (tc.assignedName.isNotEmpty ? 'Assigned: ${tc.assignedName}' : 'Directive'),
                    style: TextStyle(
                      fontSize: 11.5,
                      fontWeight: FontWeight.w600,
                      color: tc.isClaimable ? const Color(0xFF0891B2) : Colors.grey.shade700,
                    ),
                  ),
                  const Row(
                    children: [
                      Text(
                        'View Details',
                        style: TextStyle(
                          fontSize: 11,
                          fontWeight: FontWeight.bold,
                          color: Color(0xFF2563EB),
                        ),
                      ),
                      Icon(Icons.chevron_right_rounded, size: 16, color: Color(0xFF2563EB)),
                    ],
                  ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildPhotoBubble(ChatMessageModel msg, bool isMe) {
    final media = msg.media!;
    final authHeaders = widget.authService.authHeaders();

    return Align(
      alignment: isMe ? Alignment.centerRight : Alignment.centerLeft,
      child: Container(
        margin: const EdgeInsets.symmetric(vertical: 4),
        constraints: BoxConstraints(
          maxWidth: MediaQuery.of(context).size.width * 0.62,
        ),
        padding: const EdgeInsets.all(6),
        decoration: BoxDecoration(
          color: isMe
              ? const Color(0xFF0F172A)
              : Colors.grey.shade100,
          borderRadius: BorderRadius.circular(16),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            if (!isMe && widget.channel.isGroup) ...[
              Padding(
                padding: const EdgeInsets.fromLTRB(6, 4, 6, 4),
                child: Text(
                  msg.senderName,
                  style: const TextStyle(
                    fontSize: 11,
                    fontWeight: FontWeight.bold,
                    color: Color(0xFF2563EB),
                  ),
                ),
              ),
            ],
            ClipRRect(
              borderRadius: BorderRadius.circular(12),
              child: CachedChatImage(
                imageUrl: media.mediaUrl,
                thumbUrl: media.effectiveThumbUrl,
                fileSizeBytes: media.fileSize,
                fileSizeLabel: media.fileSizeFormatted,
                autoDownload: isMe,
                httpHeaders: authHeaders,
                height: 165,
                width: double.infinity,
                fit: BoxFit.cover,
                cacheWidth: 600,
                onTapImage: () => _showPhotoPreview(media.mediaUrl, fileName: media.fileName),
                errorWidget: (context) => Container(
                  height: 120,
                  color: Colors.grey.shade300,
                  child: const Center(
                    child: Icon(Icons.broken_image_rounded, size: 36, color: Colors.grey),
                  ),
                ),
                placeholder: (context) => Container(
                  height: 165,
                  color: Colors.grey.shade200,
                  child: const Center(
                    child: CircularProgressIndicator(strokeWidth: 2),
                  ),
                ),
              ),
            ),
            if (msg.textContent.isNotEmpty) ...[
              Padding(
                padding: const EdgeInsets.fromLTRB(6, 6, 6, 2),
                child: Text(
                  msg.textContent,
                  style: TextStyle(
                    fontSize: 13,
                    color: isMe ? Colors.white : Colors.black87,
                  ),
                ),
              ),
            ],
            Padding(
              padding: const EdgeInsets.fromLTRB(6, 2, 6, 2),
              child: Row(
                mainAxisAlignment: MainAxisAlignment.end,
                children: [
                  Text(
                    msg.createdAtTime,
                    style: TextStyle(
                      fontSize: 10,
                      color: isMe ? Colors.white60 : Colors.black45,
                    ),
                  ),
                  if (isMe) ...[
                    const SizedBox(width: 4),
                    Icon(
                      _receipt(msg) == 'read' ? Icons.done_all_rounded : Icons.done_rounded,
                      size: 13,
                      color: _receipt(msg) == 'read' ? const Color(0xFF38BDF8) : Colors.white60,
                    ),
                  ],
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildDocumentBubble(ChatMessageModel msg, bool isMe) {
    final media = msg.media!;

    return Align(
      alignment: isMe ? Alignment.centerRight : Alignment.centerLeft,
      child: Container(
        margin: const EdgeInsets.symmetric(vertical: 4),
        constraints: BoxConstraints(
          maxWidth: MediaQuery.of(context).size.width * 0.66,
        ),
        padding: const EdgeInsets.all(10),
        decoration: BoxDecoration(
          color: isMe ? const Color(0xFF0F172A) : Colors.white,
          borderRadius: BorderRadius.only(
            topLeft: const Radius.circular(16),
            topRight: const Radius.circular(16),
            bottomLeft: Radius.circular(isMe ? 16 : 4),
            bottomRight: Radius.circular(isMe ? 4 : 16),
          ),
          border: Border.all(
            color: isMe ? Colors.transparent : const Color(0xFFE2E8F0),
          ),
          boxShadow: [
            BoxShadow(
              color: Colors.black.withValues(alpha: 0.04),
              blurRadius: 4,
              offset: const Offset(0, 2),
            ),
          ],
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            if (!isMe && widget.channel.isGroup) ...[
              Text(
                msg.senderName,
                style: const TextStyle(
                  fontSize: 11,
                  fontWeight: FontWeight.bold,
                  color: Color(0xFF2563EB),
                ),
              ),
              const SizedBox(height: 6),
            ],
            InkWell(
              onTap: () => _openDocumentInApp(msg),
              borderRadius: BorderRadius.circular(10),
              child: Container(
                padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                decoration: BoxDecoration(
                  color: isMe
                      ? Colors.white.withValues(alpha: 0.10)
                      : const Color(0xFFF8FAFC),
                  borderRadius: BorderRadius.circular(10),
                ),
                child: Row(
                  children: [
                    Container(
                      padding: const EdgeInsets.all(8),
                      decoration: BoxDecoration(
                        color: const Color(0xFF2563EB).withValues(alpha: isMe ? 0.25 : 0.12),
                        borderRadius: BorderRadius.circular(8),
                      ),
                      child: Icon(
                        Icons.description_rounded,
                        color: isMe ? Colors.white : const Color(0xFF2563EB),
                        size: 22,
                      ),
                    ),
                    const SizedBox(width: 10),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            media.fileName.isNotEmpty ? media.fileName : 'Attached File',
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: TextStyle(
                              fontWeight: FontWeight.w600,
                              fontSize: 13,
                              color: isMe ? Colors.white : const Color(0xFF0F172A),
                            ),
                          ),
                          if (media.fileSizeFormatted.isNotEmpty) ...[
                            const SizedBox(height: 2),
                            Text(
                              media.fileSizeFormatted,
                              style: TextStyle(
                                fontSize: 11,
                                color: isMe ? Colors.white60 : Colors.grey.shade600,
                              ),
                            ),
                          ],
                        ],
                      ),
                    ),
                    const SizedBox(width: 6),
                    Icon(
                      Icons.open_in_new_rounded,
                      size: 18,
                      color: isMe ? Colors.white70 : const Color(0xFF2563EB),
                    ),
                  ],
                ),
              ),
            ),
            if (msg.textContent.isNotEmpty) ...[
              const SizedBox(height: 6),
              Text(
                msg.textContent,
                style: TextStyle(
                  fontSize: 13,
                  color: isMe ? Colors.white : Colors.black87,
                ),
              ),
            ],
            const SizedBox(height: 4),
            Row(
              mainAxisAlignment: MainAxisAlignment.end,
              children: [
                Text(
                  msg.createdAtTime,
                  style: TextStyle(
                    fontSize: 10,
                    color: isMe ? Colors.white60 : Colors.black45,
                  ),
                ),
                if (isMe) ...[
                  const SizedBox(width: 4),
                  Icon(
                    _receipt(msg) == 'read' ? Icons.done_all_rounded : Icons.done_rounded,
                    size: 13,
                    color: _receipt(msg) == 'read' ? const Color(0xFF38BDF8) : Colors.white60,
                  ),
                ],
              ],
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildVoiceBubble(ChatMessageModel msg, bool isMe) {
    final media = msg.media!;
    final theme = Theme.of(context);

    return Align(
      alignment: isMe ? Alignment.centerRight : Alignment.centerLeft,
      child: Container(
        margin: const EdgeInsets.symmetric(vertical: 4),
        constraints: BoxConstraints(
          maxWidth: MediaQuery.of(context).size.width * 0.82,
        ),
        padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 4),
        decoration: BoxDecoration(
          color: isMe
              ? const Color(0xFF0F172A)
              : theme.colorScheme.surfaceContainerHighest.withValues(alpha: 0.85),
          borderRadius: BorderRadius.only(
            topLeft: const Radius.circular(16),
            topRight: const Radius.circular(16),
            bottomLeft: Radius.circular(isMe ? 16 : 4),
            bottomRight: Radius.circular(isMe ? 4 : 16),
          ),
          boxShadow: [
            BoxShadow(
              color: Colors.black.withValues(alpha: 0.04),
              blurRadius: 4,
              offset: const Offset(0, 2),
            ),
          ],
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            if (!isMe && widget.channel.isGroup)
              Padding(
                padding: const EdgeInsets.fromLTRB(10, 6, 10, 0),
                child: Text(
                  msg.senderName,
                  style: const TextStyle(
                    fontSize: 11.5,
                    fontWeight: FontWeight.bold,
                    color: Color(0xFF2563EB),
                  ),
                ),
              ),
            VoiceMessagePlayer(
              url: media.mediaUrl,
              download: () async {
                final file = await _downloadMediaToTemp(media.mediaUrl, 'voice_${msg.id}_${media.fileName}');
                if (file == null) throw StateError('Voice note unavailable');
                return file.path;
              },
              isMe: isMe,
              initialDurationSeconds: media.durationSeconds,
            ),
            if (msg.textContent.isNotEmpty)
              Padding(
                padding: const EdgeInsets.fromLTRB(10, 2, 10, 4),
                child: Text(
                  msg.textContent,
                  style: TextStyle(
                    fontSize: 13,
                    color: isMe ? Colors.white : Colors.black87,
                  ),
                ),
              ),
            Padding(
              padding: const EdgeInsets.only(right: 8, bottom: 4),
              child: Row(
                mainAxisAlignment: MainAxisAlignment.end,
                children: [
                  Text(
                    msg.createdAtTime,
                    style: TextStyle(
                      fontSize: 10,
                      color: isMe ? Colors.white60 : Colors.black45,
                    ),
                  ),
                  if (isMe) ...[
                    const SizedBox(width: 4),
                    Icon(
                      _receipt(msg) == 'read' ? Icons.done_all_rounded : Icons.done_rounded,
                      size: 13,
                      color: _receipt(msg) == 'read' ? const Color(0xFF38BDF8) : Colors.white60,
                    ),
                  ],
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _InAppPdfViewerScreen extends StatefulWidget {
  const _InAppPdfViewerScreen({
    required this.filePath,
    required this.fileName,
    required this.channel,
  });

  final String filePath;
  final String fileName;
  final MethodChannel channel;

  @override
  State<_InAppPdfViewerScreen> createState() => _InAppPdfViewerScreenState();
}

class _InAppPdfViewerScreenState extends State<_InAppPdfViewerScreen> {
  int _pageCount = 0;
  int _currentPage = 0;
  bool _loading = true;
  String? _error;
  final Map<int, Uint8List> _pageCache = <int, Uint8List>{};

  @override
  void initState() {
    super.initState();
    _initPdf();
  }

  Future<void> _initPdf() async {
    try {
      final count = await widget.channel.invokeMethod<int>('getPdfPageCount', {
            'filePath': widget.filePath,
          }) ??
          0;
      if (!mounted) return;
      setState(() {
        _pageCount = count;
        _loading = false;
      });
    } catch (e) {
      if (mounted) {
        setState(() {
          _loading = false;
          _error = 'Unable to render PDF in-app: $e';
        });
      }
    }
  }

  Future<Uint8List?> _renderPage(int index) async {
    if (_pageCache.containsKey(index)) return _pageCache[index];
    final bytes = await widget.channel.invokeMethod<Uint8List>('renderPdfPage', {
      'filePath': widget.filePath,
      'pageIndex': index,
      'width': 1200,
    });
    if (bytes != null) {
      _pageCache[index] = bytes;
    }
    return bytes;
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(
        title: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(widget.fileName, style: const TextStyle(fontSize: 15, fontWeight: FontWeight.bold), overflow: TextOverflow.ellipsis),
            if (_pageCount > 0)
              Text('Page ${_currentPage + 1} of $_pageCount', style: TextStyle(fontSize: 11.5, color: Colors.grey.shade600)),
          ],
        ),
        actions: [
          IconButton(
            tooltip: 'Share',
            icon: const Icon(Icons.share_rounded),
            onPressed: () async {
              await widget.channel.invokeMethod('shareFile', {
                'filePath': widget.filePath,
                'mimeType': 'application/pdf',
                'title': 'Share ${widget.fileName}',
              });
            },
          ),
          IconButton(
            tooltip: 'Open with external app',
            icon: const Icon(Icons.open_in_new_rounded),
            onPressed: () async {
              await widget.channel.invokeMethod('openWithSystemApp', {
                'filePath': widget.filePath,
                'mimeType': 'application/pdf',
              });
            },
          ),
        ],
      ),
      body: _loading
          ? const Center(child: CircularProgressIndicator())
          : _error != null
              ? Center(
                  child: Padding(
                    padding: const EdgeInsets.all(24),
                    child: Column(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        const Icon(Icons.picture_as_pdf_rounded, size: 48, color: Colors.red),
                        const SizedBox(height: 12),
                        Text(_error!, textAlign: TextAlign.center),
                        const SizedBox(height: 16),
                        FilledButton.icon(
                          onPressed: () => widget.channel.invokeMethod('openWithSystemApp', {
                            'filePath': widget.filePath,
                            'mimeType': 'application/pdf',
                          }),
                          icon: const Icon(Icons.open_in_new_rounded),
                          label: const Text('Open with PDF Viewer'),
                        ),
                      ],
                    ),
                  ),
                )
              : PageView.builder(
                  itemCount: _pageCount,
                  onPageChanged: (i) => setState(() => _currentPage = i),
                  itemBuilder: (context, index) {
                    return FutureBuilder<Uint8List?>(
                      future: _renderPage(index),
                      builder: (context, snap) {
                        if (!snap.hasData) {
                          return const Center(child: CircularProgressIndicator());
                        }
                        return InteractiveViewer(
                          minScale: 0.8,
                          maxScale: 4.0,
                          child: Center(
                            child: Image.memory(snap.data!, fit: BoxFit.contain),
                          ),
                        );
                      },
                    );
                  },
                ),
    );
  }
}
