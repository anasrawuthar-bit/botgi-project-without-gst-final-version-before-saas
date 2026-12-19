import 'dart:async';

import 'package:flutter/material.dart';

import '../models/chat_model.dart';
import '../services/auth_service.dart';
import '../services/chat_service.dart';
import '../services/jobs_service.dart';
import '../services/live_sync_service.dart';
import '../services/tasks_service.dart';
import '../utils/app_exceptions.dart';
import '../widgets/app_error_view.dart';
import '../widgets/app_snackbar.dart';
import 'chat_conversation_screen.dart';
import 'tasks_screen.dart';
import 'task_detail_screen.dart';
import 'job_detail_screen.dart';
import '../widgets/work_tools.dart';

class TeamChatScreen extends StatefulWidget {
  const TeamChatScreen({
    super.key,
    required this.chatService,
    required this.authService,
    this.tasksService,
    this.jobsService,
    this.initialTabIndex = 0,
    this.unreadChatCount = 0,
    this.activeTaskCount = 0,
  });

  final ChatService chatService;
  final AuthService authService;
  final TasksService? tasksService;
  final JobsService? jobsService;
  final int initialTabIndex;
  final int unreadChatCount;
  final int activeTaskCount;

  @override
  State<TeamChatScreen> createState() => _TeamChatScreenState();
}

class _TeamChatScreenState extends State<TeamChatScreen>
    with SingleTickerProviderStateMixin {
  late TabController _tabController;
  final GlobalKey<TasksScreenState> _tasksKey = GlobalKey<TasksScreenState>();

  ChatChannelsResponse? _channelsData;
  bool _isLoading = true;
  String? _errorMessage;
  Object? _lastError;
  StreamSubscription<void>? _syncSub;

  @override
  void initState() {
    super.initState();
    _tabController = TabController(
      length: 2,
      vsync: this,
      initialIndex: widget.initialTabIndex,
    );
    _tabController.addListener(() {
      if (mounted) setState(() {});
    });
    _channelsData = widget.chatService.cachedChannels;
    if (_channelsData != null) {
      _isLoading = false;
    }
    _loadChannels(silent: _channelsData != null);
    _syncSub = LiveSyncService.instance.onTick.listen((_) {
      if (mounted) _loadChannels(silent: true);
    });
  }

  @override
  void didUpdateWidget(covariant TeamChatScreen oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.initialTabIndex != widget.initialTabIndex &&
        widget.initialTabIndex != _tabController.index) {
      _tabController.animateTo(widget.initialTabIndex);
    }
  }

  @override
  void dispose() {
    _syncSub?.cancel();
    _tabController.dispose();
    super.dispose();
  }

  Future<void> _loadChannels({bool silent = false}) async {
    final startedAt = DateTime.now();
    if (!silent) {
      setState(() {
        _isLoading = true;
        _errorMessage = null;
        _lastError = null;
      });
    }

    try {
      final res = await widget.chatService.fetchChannels();
      if (mounted) {
        setState(() {
          _channelsData = res;
          _isLoading = false;
          _errorMessage = null;
          _lastError = null;
        });
      }
    } catch (e) {
      if (!silent && _channelsData == null) {
        final elapsedMs = DateTime.now().difference(startedAt).inMilliseconds;
        if (elapsedMs < 700) {
          await Future.delayed(Duration(milliseconds: 700 - elapsedMs));
        }
      }
      if (mounted) {
        final msg = AppException.getDisplayMessage(e);
        setState(() {
          _isLoading = false;
          _errorMessage = msg;
          _lastError = e;
        });
        if (!silent && _channelsData != null) {
          AppSnackbar.showWarning(context, 'Unable to sync chat channels: $msg');
        }
      }
    }
  }

  void _openConversation(ChatChannelModel channel) async {
    await Navigator.of(context).push(
      MaterialPageRoute(
        builder: (_) => ChatConversationScreen(
          channel: channel,
          chatService: widget.chatService,
          authService: widget.authService,
          tasksService: widget.tasksService,
          jobsService: widget.jobsService,
          teamMembers: _channelsData?.teamMembers ?? const [],
        ),
      ),
    );
    // Refresh channels list on return to update unread counts and snippets
    _loadChannels(silent: true);
  }

  Future<void> _searchWork() async {
    Future<Map<String,dynamic>>? search;
    final result=await showDialog<Map<String,dynamic>>(context:context,builder:(ctx)=>StatefulBuilder(builder:(ctx,update)=>AlertDialog(
      title:const Text('Search workspace'),
      content:SizedBox(width:420,height:360,child:Column(children:[
        TextField(autofocus:true,textInputAction:TextInputAction.search,decoration:const InputDecoration(hintText:'Chat, task, job or customer'),
          onSubmitted:(q)=>update(()=>search=workRequest(widget.authService,'search/0',query:{'q':q}))),
        if(search!=null)Expanded(child:FutureBuilder<Map<String,dynamic>>(future:search,builder:(ctx,s){
          if(s.hasError)return const Center(child:Text('Search failed. Try again.'));
          if(s.connectionState!=ConnectionState.done)return const Center(child:CircularProgressIndicator());
          final rows=s.data!['results'] as List;
          if(rows.isEmpty)return const Center(child:Text('No matches'));
          return ListView(children:[for(final row in rows)ListTile(title:Text(row['label'],maxLines:2,overflow:TextOverflow.ellipsis),
            subtitle:Text(row['kind']),onTap:()=>Navigator.pop(ctx,row))]);
        })),
      ])),actions:[TextButton(onPressed:()=>Navigator.pop(ctx),child:const Text('Close'))])));
    if(!mounted||result==null)return;
    if(result['kind']=='Chat'){
      _openConversation(ChatChannelModel(id:result['channel'],name:result['name'],partnerName:result['name'],channelType:result['type'],isPrivate:result['private']));
    }else if(result['kind']=='Task'&&widget.tasksService!=null){
      await Navigator.push(context,MaterialPageRoute(builder:(_)=>TaskDetailScreen(taskId:result['id'],tasksService:widget.tasksService!,jobsService:widget.jobsService)));
    }else if(result['kind']=='Job'&&widget.jobsService!=null){
      await Navigator.push(context,MaterialPageRoute(builder:(_)=>JobDetailScreen(jobCode:result['code'],jobsService:widget.jobsService!,tasksService:widget.tasksService)));
    }
  }

  void _showNewChatBottomSheet() {
    final members = _channelsData?.teamMembers ?? [];
    showModalBottomSheet(
      context: context,
      isScrollControlled: true,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(20)),
      ),
      builder: (ctx) {
        return _NewChatMembersSheet(
          members: members,
          onSelectMember: (member) async {
            Navigator.of(ctx).pop();
            try {
              final dmChannel =
                  await widget.chatService.startOrGetDm(member.id);
              if (mounted) {
                _openConversation(dmChannel);
              }
            } catch (e) {
              if (mounted) {
                AppSnackbar.showError(context, e);
              }
            }
          },
        );
      },
    );
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);

    return Scaffold(
      appBar: AppBar(
        title: const Text(
          'Chat & Tasks',
          style: TextStyle(fontWeight: FontWeight.bold),
        ),
        bottom: TabBar(
          controller: _tabController,
          indicatorColor: const Color(0xFF2563EB),
          labelColor: const Color(0xFF2563EB),
          unselectedLabelColor: theme.colorScheme.onSurface.withValues(alpha: 0.6),
          tabs: [
            Tab(
              icon: Badge(
                isLabelVisible: widget.unreadChatCount > 0,
                label: Text('${widget.unreadChatCount}'),
                child: const Icon(Icons.chat_bubble_rounded, size: 20),
              ),
              text: 'Chats',
            ),
            Tab(
              icon: Badge(
                isLabelVisible: widget.activeTaskCount > 0,
                label: Text('${widget.activeTaskCount}'),
                child: const Icon(Icons.task_alt_rounded, size: 20),
              ),
              text: 'Tasks',
            ),
          ],
        ),
        actions: [
          IconButton(tooltip:'Search workspace',onPressed:_searchWork,icon:const Icon(Icons.search)),
          IconButton(
            icon: const Icon(Icons.refresh_rounded),
            tooltip: 'Refresh',
            onPressed: () {
              if (_tabController.index == 0) {
                _loadChannels();
              } else {
                _tasksKey.currentState?.reload();
              }
            },
          ),
        ],
      ),
      body: TabBarView(
        controller: _tabController,
        children: [
          _buildChatsTab(),
          widget.tasksService != null
              ? TasksScreen(
                  key: _tasksKey,
                  tasksService: widget.tasksService!,
                  jobsService: widget.jobsService,
                  embedded: true,
                )
              : const Center(child: Text('Tasks service unavailable.')),
        ],
      ),
      floatingActionButton: (_tabController.index == 0 && _channelsData != null)
          ? FloatingActionButton.extended(
              onPressed: _showNewChatBottomSheet,
              backgroundColor: const Color(0xFF2563EB),
              foregroundColor: Colors.white,
              icon: const Icon(Icons.chat_rounded, size: 18),
              label: const Text('New Chat'),
            )
          : null,
    );
  }

  Widget _buildChatsTab() {
    if (_isLoading && _channelsData == null) {
      return const Center(
        child: Padding(
          padding: EdgeInsets.all(24),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              CircularProgressIndicator(),
              SizedBox(height: 14),
              Text(
                'Loading team chats...',
                style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w600, color: Colors.black54),
              ),
            ],
          ),
        ),
      );
    }

    if (_errorMessage != null && _channelsData == null) {
      return AppErrorView(
        error: _lastError ?? _errorMessage,
        onRetry: () => _loadChannels(),
      );
    }

    final group = _channelsData?.workspaceGroup;
    final dms = _channelsData?.dmChannels ?? [];

    return RefreshIndicator(
      onRefresh: () => _loadChannels(),
      child: ListView(
        padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 16),
        children: [
          // Pinned Workplace Group Card
          if (group != null) ...[
            InkWell(
              onTap: () => _openConversation(group),
              borderRadius: BorderRadius.circular(16),
              child: Container(
                padding: const EdgeInsets.all(14),
                decoration: BoxDecoration(
                  color: Theme.of(context).colorScheme.surface,
                  borderRadius: BorderRadius.circular(16),
                  border: Border.all(
                    color: const Color(0xFF2563EB).withValues(alpha: 0.25),
                    width: 1.5,
                  ),
                  boxShadow: [
                    BoxShadow(
                      color: const Color(0xFF2563EB).withValues(alpha: 0.06),
                      blurRadius: 10,
                      offset: const Offset(0, 3),
                    ),
                  ],
                ),
                child: Row(
                  children: [
                    Stack(
                      children: [
                        CircleAvatar(
                          radius: 26,
                          backgroundColor: const Color(0xFF2563EB),
                          child: const Icon(Icons.groups_rounded,
                              color: Colors.white, size: 28),
                        ),
                        Positioned(
                          right: 0,
                          bottom: 0,
                          child: Container(
                            padding: const EdgeInsets.all(2),
                            decoration: const BoxDecoration(
                              color: Colors.white,
                              shape: BoxShape.circle,
                            ),
                            child: const Icon(Icons.push_pin_rounded,
                                size: 12, color: Color(0xFF2563EB)),
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(width: 14),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Row(
                            mainAxisAlignment: MainAxisAlignment.spaceBetween,
                            children: [
                              Row(
                                children: [
                                  Text(
                                    group.name,
                                    style: const TextStyle(
                                      fontSize: 15,
                                      fontWeight: FontWeight.bold,
                                    ),
                                  ),
                                  const SizedBox(width: 6),
                                  Container(
                                    padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 1.5),
                                    decoration: BoxDecoration(
                                      color: const Color(0xFFEFF6FF),
                                      borderRadius: BorderRadius.circular(4),
                                    ),
                                    child: const Text(
                                      'GROUP',
                                      style: TextStyle(
                                        fontSize: 9.5,
                                        fontWeight: FontWeight.w800,
                                        color: Color(0xFF2563EB),
                                      ),
                                    ),
                                  ),
                                ],
                              ),
                              if (group.lastMessageTime != null)
                                Text(
                                  group.lastMessageTime!,
                                  style: TextStyle(
                                    fontSize: 11,
                                    color: Theme.of(context)
                                        .colorScheme
                                        .onSurface
                                        .withValues(alpha: 0.5),
                                  ),
                                ),
                            ],
                          ),
                          const SizedBox(height: 5),
                          Text(
                            group.lastMessageText != null
                                ? '${group.lastMessageSender ?? "User"}: ${group.lastMessageText}'
                                : 'Company-wide discussion channel for all staff & technicians.',
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: TextStyle(
                              fontSize: 12.5,
                              color: group.unreadCount > 0
                                  ? const Color(0xFF2563EB)
                                  : Theme.of(context)
                                      .colorScheme
                                      .onSurface
                                      .withValues(alpha: 0.6),
                              fontWeight: group.unreadCount > 0
                                  ? FontWeight.w600
                                  : FontWeight.normal,
                            ),
                          ),
                        ],
                      ),
                    ),
                    if (group.unreadCount > 0) ...[
                      const SizedBox(width: 8),
                      Container(
                        padding: const EdgeInsets.symmetric(
                            horizontal: 8, vertical: 3),
                        decoration: BoxDecoration(
                          color: const Color(0xFF2563EB),
                          borderRadius: BorderRadius.circular(12),
                        ),
                        child: Text(
                          '${group.unreadCount}',
                          style: const TextStyle(
                            color: Colors.white,
                            fontSize: 11,
                            fontWeight: FontWeight.bold,
                          ),
                        ),
                      ),
                    ],
                  ],
                ),
              ),
            ),
            const SizedBox(height: 20),
          ],

          // Section header: Direct Messages
          Row(
            children: [
              const Icon(Icons.person_pin_rounded, size: 18, color: Colors.blueGrey),
              const SizedBox(width: 6),
              const Text(
                'Direct Messages',
                style: TextStyle(
                  fontSize: 13,
                  fontWeight: FontWeight.bold,
                  color: Colors.blueGrey,
                  letterSpacing: 0.4,
                ),
              ),
              const Spacer(),
              Text(
                '${dms.length}',
                style: TextStyle(
                  fontSize: 12,
                  fontWeight: FontWeight.w600,
                  color: Colors.grey.shade600,
                ),
              ),
            ],
          ),
          const SizedBox(height: 10),

          // Direct Messages List or Empty State
          if (dms.isEmpty)
            Container(
              padding: const EdgeInsets.symmetric(vertical: 36, horizontal: 16),
              alignment: Alignment.center,
              child: Column(
                children: [
                  Icon(
                    Icons.chat_bubble_outline_rounded,
                    size: 42,
                    color: Colors.grey.shade400,
                  ),
                  const SizedBox(height: 10),
                  Text(
                    'No direct messages yet',
                    style: TextStyle(
                      fontSize: 14,
                      fontWeight: FontWeight.w600,
                      color: Colors.grey.shade600,
                    ),
                  ),
                  const SizedBox(height: 4),
                  Text(
                    'Tap "+ New Chat" to start messaging a team member.',
                    style: TextStyle(fontSize: 12, color: Colors.grey.shade500),
                  ),
                ],
              ),
            )
          else
            ...dms.map(_buildDmItem),
        ],
      ),
    );
  }

  Widget _buildDmItem(ChatChannelModel dm) {
    return ListTile(
      contentPadding:
          const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
      leading: CircleAvatar(
        radius: 22,
        backgroundColor: const Color(0xFF475569),
        child: Text(
          dm.partnerInitials.isNotEmpty ? dm.partnerInitials : 'U',
          style: const TextStyle(
            color: Colors.white,
            fontWeight: FontWeight.bold,
            fontSize: 13,
          ),
        ),
      ),
      title: Row(
        mainAxisAlignment: MainAxisAlignment.spaceBetween,
        children: [
          Expanded(
            child: Text(
              dm.partnerName,
              overflow: TextOverflow.ellipsis,
              style: const TextStyle(
                fontWeight: FontWeight.bold,
                fontSize: 14,
              ),
            ),
          ),
          if (dm.lastMessageTime != null)
            Text(
              dm.lastMessageTime!,
              style: TextStyle(
                fontSize: 11,
                color: Theme.of(context)
                    .colorScheme
                    .onSurface
                    .withValues(alpha: 0.5),
              ),
            ),
        ],
      ),
      subtitle: Row(
        children: [
          Expanded(
            child: Text(
              dm.lastMessageText ?? 'Tap to chat',
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(
                fontSize: 12,
                color: dm.unreadCount > 0
                    ? const Color(0xFF2563EB)
                    : Theme.of(context)
                        .colorScheme
                        .onSurface
                        .withValues(alpha: 0.6),
                fontWeight: dm.unreadCount > 0
                    ? FontWeight.w600
                    : FontWeight.normal,
              ),
            ),
          ),
          if (dm.unreadCount > 0)
            Container(
              margin: const EdgeInsets.only(left: 6),
              padding: const EdgeInsets.symmetric(
                  horizontal: 7, vertical: 2),
              decoration: BoxDecoration(
                color: const Color(0xFF2563EB),
                borderRadius: BorderRadius.circular(10),
              ),
              child: Text(
                '${dm.unreadCount}',
                style: const TextStyle(
                  color: Colors.white,
                  fontSize: 10,
                  fontWeight: FontWeight.bold,
                ),
              ),
            ),
        ],
      ),
      onTap: () => _openConversation(dm),
    );
  }
}

class _NewChatMembersSheet extends StatefulWidget {
  const _NewChatMembersSheet({
    required this.members,
    required this.onSelectMember,
  });

  final List<TeamMemberModel> members;
  final ValueChanged<TeamMemberModel> onSelectMember;

  @override
  State<_NewChatMembersSheet> createState() => _NewChatMembersSheetState();
}

class _NewChatMembersSheetState extends State<_NewChatMembersSheet> {
  final TextEditingController _searchCtrl = TextEditingController();
  String _filter = '';

  @override
  void dispose() {
    _searchCtrl.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final filtered = widget.members.where((m) {
      if (_filter.isEmpty) return true;
      final q = _filter.toLowerCase();
      return m.name.toLowerCase().contains(q) ||
          m.username.toLowerCase().contains(q);
    }).toList();

    return Container(
      constraints: BoxConstraints(
        maxHeight: MediaQuery.of(context).size.height * 0.75,
      ),
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              const Text(
                'Start a Direct Message',
                style: TextStyle(
                  fontSize: 17,
                  fontWeight: FontWeight.bold,
                ),
              ),
              IconButton(
                icon: const Icon(Icons.close_rounded),
                onPressed: () => Navigator.of(context).pop(),
              ),
            ],
          ),
          const SizedBox(height: 8),

          // Search Box
          TextField(
            controller: _searchCtrl,
            decoration: InputDecoration(
              hintText: 'Search colleagues...',
              prefixIcon: const Icon(Icons.search_rounded, size: 20),
              isDense: true,
              filled: true,
              fillColor: Theme.of(context)
                  .colorScheme
                  .surfaceContainerHighest
                  .withValues(alpha: 0.5),
              border: OutlineInputBorder(
                borderRadius: BorderRadius.circular(12),
                borderSide: BorderSide.none,
              ),
            ),
            onChanged: (val) {
              setState(() {
                _filter = val.trim();
              });
            },
          ),
          const SizedBox(height: 12),

          Expanded(
            child: filtered.isEmpty
                ? const Center(
                    child: Text(
                      'No team members found',
                      style: TextStyle(color: Colors.grey),
                    ),
                  )
                : ListView.separated(
                    itemCount: filtered.length,
                    separatorBuilder: (_, _) => const Divider(height: 1),
                    itemBuilder: (context, index) {
                      final member = filtered[index];
                      return ListTile(
                        leading: CircleAvatar(
                          radius: 20,
                          backgroundColor: member.isTech
                              ? const Color(0xFF0F172A)
                              : const Color(0xFF2563EB),
                          child: Text(
                            member.initials,
                            style: const TextStyle(
                              color: Colors.white,
                              fontSize: 12,
                              fontWeight: FontWeight.bold,
                            ),
                          ),
                        ),
                        title: Text(
                          member.name,
                          style: const TextStyle(
                            fontWeight: FontWeight.bold,
                            fontSize: 14,
                          ),
                        ),
                        subtitle: Text(
                          member.roleDisplay,
                          style: TextStyle(
                            fontSize: 12,
                            color: Theme.of(context)
                                .colorScheme
                                .onSurface
                                .withValues(alpha: 0.6),
                          ),
                        ),
                        trailing: const Icon(
                          Icons.chevron_right_rounded,
                          size: 20,
                          color: Colors.grey,
                        ),
                        onTap: () => widget.onSelectMember(member),
                      );
                    },
                  ),
          ),
        ],
      ),
    );
  }
}
