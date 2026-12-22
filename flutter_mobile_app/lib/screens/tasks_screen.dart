import 'dart:async';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:flutter/material.dart';

import '../models/task_model.dart';
import '../services/jobs_service.dart';
import '../services/live_sync_service.dart';
import '../services/notification_service.dart';
import '../services/tasks_service.dart';
import '../theme/app_colors.dart';
import '../widgets/app_error_view.dart';
import '../widgets/app_snackbar.dart';
import '../widgets/app_surface_card.dart';
import '../widgets/create_task_bottom_sheet.dart';
import '../widgets/priority_badge.dart';
import 'job_detail_screen.dart';
import 'task_detail_screen.dart';

enum TaskBucket {
  myTasks, // My Tasks
  openPool, // Open Pool
  assignedByMe, // Assigned by Me
  completed, // Completed tasks
}

class TasksScreen extends StatefulWidget {
  const TasksScreen({
    super.key,
    required this.tasksService,
    this.jobsService,
    this.embedded = false,
    this.initialBucket = TaskBucket.myTasks,
  });

  final TasksService tasksService;
  final JobsService? jobsService;
  final bool embedded;
  final TaskBucket initialBucket;

  @override
  State<TasksScreen> createState() => TasksScreenState();
}

class TasksScreenState extends State<TasksScreen> with AutomaticKeepAliveClientMixin<TasksScreen> {
  final TextEditingController _searchController = TextEditingController();
  StreamSubscription<Map<String, dynamic>>? _feedSubscription;
  StreamSubscription<void>? _syncSub;

  void reload({bool silent = false}) => _loadTasks(silent: silent);

  late TaskBucket _currentBucket;
  String _statusFilter = 'active';
  String _priorityFilter = '';
  bool _mineOnly = true;
  bool _showPool = false;
  bool _createdByMe = false;
  TaskMetrics _metrics = TaskMetrics();

  TaskListResponse? _cachedResponse;
  bool _isSyncing = false;
  int _generation = 0;
  String _due = 'All dates';
  bool _board = false;
  String get _viewKey => 'work-view-${widget.tasksService.authService.currentUser?['id'] ?? widget.tasksService.authService.accessToken.hashCode}';

  Future<void> _viewAction(String action) async {
    if(action=='board'){setState(()=>_board=!_board);return;}
    final prefs=await SharedPreferences.getInstance();
    if(!mounted)return;
    if(action=='save'){
      await prefs.setStringList(_viewKey,[_currentBucket.name,_priorityFilter,_due,_searchController.text,_board.toString()]);
      if(mounted)AppSnackbar.showInfo(context,'Saved on this device');
      return;
    }
    final view=prefs.getStringList(_viewKey);
    if(view==null||view.length!=5){AppSnackbar.showInfo(context,'Save a view first');return;}
    setState((){
      _currentBucket=TaskBucket.values.byName(view[0]);_priorityFilter=view[1];_due=view[2];
      _searchController.text=view[3];_board=view[4]=='true';
    });
    _loadTasks();
  }

  String _period(TaskModel task, DateTime now) {
    final due = DateTime.tryParse(task.dueDateIso)?.toLocal();
    if (task.isOverdue || (due != null && due.isBefore(now))) return 'Overdue';
    if (due == null) return 'No date';
    return DateUtils.isSameDay(due, now) ? 'Today' : 'Upcoming';
  }
  String? _errorMessage;
  Object? _lastError;

  @override
  bool get wantKeepAlive => true;

  void _syncFiltersWithBucket() {
    switch (_currentBucket) {
      case TaskBucket.myTasks:
        _mineOnly = true;
        _showPool = false;
        _createdByMe = false;
        _statusFilter = 'active';
        break;
      case TaskBucket.openPool:
        _mineOnly = false;
        _showPool = true;
        _createdByMe = false;
        _statusFilter = 'active';
        break;
      case TaskBucket.assignedByMe:
        _mineOnly = false;
        _showPool = false;
        _createdByMe = true;
        _statusFilter = 'active';
        break;
      case TaskBucket.completed:
        _mineOnly = false;
        _showPool = false;
        _createdByMe = false;
        _statusFilter = 'done';
        break;
    }
  }

  @override
  void initState() {
    super.initState();
    _currentBucket = widget.initialBucket;
    _syncFiltersWithBucket();

    // Synchronous instant cache lookup (0ms perceived latency)
    _cachedResponse = widget.tasksService.getCachedTasksWithMetrics(
      status: _statusFilter,
      priority: _priorityFilter,
      query: _searchController.text.trim(),
      mineOnly: _mineOnly,
      poolOnly: _showPool,
      createdByMe: _createdByMe,
    );
    if (_cachedResponse != null) {
      _metrics = _cachedResponse!.metrics;
    }

    _loadTasks(silent: _cachedResponse != null);
    _subscribeToFeed();
    _syncSub = LiveSyncService.instance.onTick.listen((_) {
      if (mounted) _loadTasks(silent: true);
    });
  }

  @override
  void dispose() {
    _syncSub?.cancel();
    _feedSubscription?.cancel();
    _searchController.dispose();
    super.dispose();
  }

  void _subscribeToFeed() {
    _feedSubscription?.cancel();
    _feedSubscription = widget.tasksService.connectToTechTasks().listen(
      (event) {
        if (!mounted) return;
        final action = event['action'] as String?;
        final title = (event['task_title'] ?? event['title'] ?? 'Task').toString();
        final hasAlarm = event['has_alarm'] == true;
        final isPool = event['is_open_to_all'] == true;

        if (action == 'task_created') {
          final taskId = event['task_id'] is int ? event['task_id'] as int : int.tryParse('${event['task_id']}') ?? 0;
          final alarmIso = (event['alarm_time_iso'] ?? '').toString();
          final alarmDt = alarmIso.isNotEmpty ? DateTime.tryParse(alarmIso)?.toLocal() : null;
          final isFutureAlarm = hasAlarm && (alarmDt == null || alarmDt.isAfter(DateTime.now().add(const Duration(seconds: 5))));

          if (hasAlarm && !isPool && !isFutureAlarm && alarmDt != null) {
            NotificationService.instance.markAlarmTriggered(taskId, alarmDt);
            NotificationService.instance.showAlarmNotification(
              taskId: taskId,
              title: title,
              priority: (event['priority_display'] ?? event['priority'] ?? '').toString(),
              description: (event['description'] ?? '').toString(),
              isOpenPool: false,
              playInAppTune: true,
            );
          } else if (hasAlarm && !isPool && alarmDt != null && isFutureAlarm) {
            NotificationService.instance.scheduleAlarmNotification(
              taskId: taskId,
              title: title,
              scheduledTime: alarmDt,
              description: (event['description'] ?? '').toString(),
              isOpenPool: false,
            );
          }

          AppSnackbar.showNotification(
            context,
            hasAlarm
                ? (isFutureAlarm ? '⏰ Scheduled Alarm: $title' : '🔔 ALARM: $title')
                : (isPool ? 'New Open Pool task available: $title' : 'New task assigned: $title'),
            icon: hasAlarm
                ? Icons.alarm_rounded
                : (isPool ? Icons.groups_rounded : Icons.assignment_ind_rounded),
            backgroundColor: (hasAlarm && !isFutureAlarm)
                ? const Color(0xFFDC2626)
                : (isPool ? const Color(0xFF4F46E5) : const Color(0xFF1565C0)),
            duration: Duration(seconds: (hasAlarm && !isFutureAlarm) ? 10 : 4),
            actionLabel: (hasAlarm && !isFutureAlarm) ? 'STOP' : null,
            onAction: (hasAlarm && !isFutureAlarm)
                ? () => NotificationService.instance.stopAlarmTune()
                : null,
          );
          _loadTasks(silent: true);
        } else if (action == 'task_accepted') {
          final techName = (event['assigned_to_name'] ?? 'A technician').toString();
          AppSnackbar.showInfo(context, 'Task "$title" claimed by $techName.');
          _loadTasks(silent: true);
        } else if (action == 'status_change') {
          final newStatus = (event['status_display'] ?? event['new_status'] ?? '').toString();
          AppSnackbar.showInfo(context, 'Task "$title" status updated: $newStatus');
          _loadTasks(silent: true);
        } else if (action == 'new_message') {
          final sender = (event['sender'] ?? 'Staff').toString();
          final preview = (event['preview'] ?? '').toString();
          AppSnackbar.showInfo(context, '$sender on "$title": $preview');
        }
      },
      onError: (_) {},
    );
  }

  Future<void> _loadTasks({bool silent = false}) async {
    final generation = ++_generation;
    final startedAt = DateTime.now();
    if (!silent) _cachedResponse = null;
    _syncFiltersWithBucket();
    final cached = widget.tasksService.getCachedTasksWithMetrics(
      status: _statusFilter,
      priority: _priorityFilter,
      query: _searchController.text.trim(),
      mineOnly: _mineOnly,
      poolOnly: _showPool,
      createdByMe: _createdByMe,
    );
    if (cached != null) {
      setState(() {
        _cachedResponse = cached;
        _metrics = cached.metrics;
      });
    }

    if (!silent && _cachedResponse == null) {
      setState(() {
        _isSyncing = true;
        _errorMessage = null;
        _lastError = null;
      });
    } else {
      if (mounted) {
        setState(() {
          _isSyncing = true;
        });
      }
    }

    try {
      final res = await widget.tasksService.fetchTasksWithMetrics(
        status: _statusFilter,
        priority: _priorityFilter,
        query: _searchController.text.trim(),
        mineOnly: _mineOnly,
        poolOnly: _showPool,
        createdByMe: _createdByMe,
      );
      if (!mounted || generation != _generation) return;
      setState(() {
        _cachedResponse = res;
        _metrics = res.metrics;
        _isSyncing = false;
        _errorMessage = null;
        _lastError = null;
      });
    } catch (e) {
      if (!silent && _cachedResponse == null) {
        final elapsedMs = DateTime.now().difference(startedAt).inMilliseconds;
        if (elapsedMs < 700) {
          await Future.delayed(Duration(milliseconds: 700 - elapsedMs));
        }
      }
      if (!mounted) return;
      if (generation != _generation) return;
      final msg = TasksService.formatError(e);
      setState(() {
        _isSyncing = false;
        if (_cachedResponse == null) {
          _errorMessage = msg;
          _lastError = e;
        }
      });
      if (_cachedResponse != null) {
        AppSnackbar.showWarning(context, 'Could not sync tasks: $msg');
      }
    }
  }

  Future<void> _acceptTask(TaskModel task) async {
    try {
      final updated = await widget.tasksService.acceptTask(task.id);
      if (!mounted) return;
      AppSnackbar.showSuccess(
        context,
        'Claimed task: "${updated.title}" successfully!',
      );
      _loadTasks();
    } catch (e) {
      if (!mounted) return;
      AppSnackbar.showError(context, e);
    }
  }

  Future<void> _updateStatus(TaskModel task, String newStatus) async {
    try {
      final synced = await widget.tasksService.updateTaskStatus(task.id, newStatus, task.revision);
      if (newStatus == 'done' || newStatus == 'cancelled') {
        await NotificationService.instance.turnOffAlarm(task.id);
      }
      if (!mounted) return;
      if (!synced) {
        AppSnackbar.showInfo(context,'Status saved on device. Check pending changes for delivery.');
        return;
      }
      AppSnackbar.showInfo(
        context,
        'Task moved to ${_statusLabel(newStatus)}',
      );
      _loadTasks();
    } catch (e) {
      if (!mounted) return;
      AppSnackbar.showError(context, e);
    }
  }

  String _statusLabel(String status) {
    switch (status) {
      case 'in_progress':
        return 'In Progress';
      case 'done':
        return 'Done';
      case 'cancelled':
        return 'Cancelled';
      default:
        return 'Open';
    }
  }

  String get _emptyStateMessage {
    if (_searchController.text.trim().isNotEmpty) {
      return 'No tasks matching "${_searchController.text.trim()}".';
    }
    switch (_currentBucket) {
      case TaskBucket.myTasks:
        return 'No tasks assigned to you right now.';
      case TaskBucket.openPool:
        return 'No unclaimed directives in the Open Pool.';
      case TaskBucket.assignedByMe:
        return 'You have not assigned any tasks yet.';
      case TaskBucket.completed:
        return 'No completed tasks found.';
    }
  }

  Widget _buildBucketFilterRow() {
    final buckets = [
      (
        bucket: TaskBucket.myTasks,
        title: 'My Work',
        icon: Icons.assignment_ind_rounded,
        count: _metrics.myTasks > 0 ? _metrics.myTasks : _metrics.active,
        color: const Color(0xFF2563EB),
      ),
      (
        bucket: TaskBucket.openPool,
        title: 'Open Pool',
        icon: Icons.groups_rounded,
        count: _metrics.pool,
        color: const Color(0xFF0891B2),
      ),
      (
        bucket: TaskBucket.assignedByMe,
        title: 'Assigned by Me',
        icon: Icons.outbox_rounded,
        count: _metrics.assignedByMe,
        color: const Color(0xFF7C3AED),
      ),
      (
        bucket: TaskBucket.completed,
        title: 'Completed',
        icon: Icons.check_circle_rounded,
        count: _metrics.done,
        color: const Color(0xFF16A34A),
      ),
    ];

    return Container(
      height: 46,
      margin: const EdgeInsets.fromLTRB(0, 4, 0, 4),
      child: ListView.separated(
        padding: const EdgeInsets.symmetric(horizontal: 16),
        scrollDirection: Axis.horizontal,
        itemCount: buckets.length,
        separatorBuilder: (_, _) => const SizedBox(width: 8),
        itemBuilder: (context, index) {
          final b = buckets[index];
          final isSelected = _currentBucket == b.bucket;
          return InkWell(
            onTap: () {
              if (_currentBucket != b.bucket) {
                setState(() {
                  _currentBucket = b.bucket;
                  _due = 'All dates';
                });
                _loadTasks();
              }
            },
            borderRadius: BorderRadius.circular(24),
            child: AnimatedContainer(
              duration: const Duration(milliseconds: 180),
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
              decoration: BoxDecoration(
                color: isSelected ? b.color : Colors.grey.shade100,
                borderRadius: BorderRadius.circular(24),
                border: Border.all(
                  color: isSelected ? b.color : Colors.grey.shade300,
                  width: isSelected ? 1.5 : 1,
                ),
                boxShadow: isSelected
                    ? [
                        BoxShadow(
                          color: b.color.withValues(alpha: 0.25),
                          blurRadius: 6,
                          offset: const Offset(0, 2),
                        ),
                      ]
                    : null,
              ),
              child: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Icon(
                    b.icon,
                    size: 16,
                    color: isSelected ? Colors.white : Colors.blueGrey.shade700,
                  ),
                  const SizedBox(width: 7),
                  Text(
                    b.title,
                    style: TextStyle(
                      fontSize: 12.5,
                      fontWeight: isSelected ? FontWeight.w700 : FontWeight.w600,
                      color: isSelected ? Colors.white : Colors.blueGrey.shade900,
                    ),
                  ),
                  const SizedBox(width: 6),
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                    decoration: BoxDecoration(
                      color: isSelected
                          ? Colors.white.withValues(alpha: 0.28)
                          : Colors.grey.shade300,
                      borderRadius: BorderRadius.circular(10),
                    ),
                    child: Text(
                      '${b.count}',
                      style: TextStyle(
                        fontSize: 11,
                        fontWeight: FontWeight.bold,
                        color: isSelected ? Colors.white : Colors.blueGrey.shade800,
                      ),
                    ),
                  ),
                ],
              ),
            ),
          );
        },
      ),
    );
  }

  Widget _buildSearchAndFilterBar() {
    return Padding(
      padding: const EdgeInsets.fromLTRB(16, 2, 16, 8),
      child: Row(
        children: [
          Expanded(
            child: TextField(
              controller: _searchController,
              decoration: InputDecoration(
                hintText: 'Search tasks by title, job or device...',
                hintStyle: TextStyle(fontSize: 13, color: Colors.grey.shade500),
                prefixIcon: const Icon(Icons.search, size: 20),
                suffixIcon: _searchController.text.isNotEmpty
                    ? IconButton(
                        icon: const Icon(Icons.clear, size: 18),
                        onPressed: () {
                          _searchController.clear();
                          _loadTasks();
                        },
                      )
                    : null,
                filled: true,
                fillColor: Colors.grey.shade100,
                contentPadding: const EdgeInsets.symmetric(horizontal: 14, vertical: 0),
                border: OutlineInputBorder(
                  borderRadius: BorderRadius.circular(10),
                  borderSide: BorderSide.none,
                ),
              ),
              onSubmitted: (_) => _loadTasks(),
            ),
          ),
          PopupMenuButton<String>(tooltip:'Work views',onSelected:_viewAction,itemBuilder:(_)=>[
            PopupMenuItem(value:'board',child:Text(_board?'List view':'Board view')),
            const PopupMenuItem(value:'save',child:Text('Save view')),
            const PopupMenuItem(value:'restore',child:Text('Restore saved view')),
          ]),
          const SizedBox(width: 8),
          PopupMenuButton<String>(
            icon: Container(
              padding: const EdgeInsets.all(9),
              decoration: BoxDecoration(
                color: _priorityFilter.isNotEmpty
                    ? Theme.of(context).colorScheme.primary.withValues(alpha: 0.12)
                    : Colors.grey.shade100,
                borderRadius: BorderRadius.circular(10),
                border: Border.all(
                  color: _priorityFilter.isNotEmpty
                      ? Theme.of(context).colorScheme.primary
                      : Colors.grey.shade300,
                ),
              ),
              child: Icon(
                Icons.filter_list_rounded,
                size: 20,
                color: _priorityFilter.isNotEmpty
                    ? Theme.of(context).colorScheme.primary
                    : Colors.blueGrey.shade700,
              ),
            ),
            tooltip: 'Filter by Priority',
            initialValue: _priorityFilter,
            onSelected: (value) {
              setState(() {
                _priorityFilter = value;
              });
              _loadTasks();
            },
            itemBuilder: (context) => [
              const PopupMenuItem(value: '', child: Text('All Priorities')),
              const PopupMenuItem(value: 'urgent', child: Text('⚡ Urgent')),
              const PopupMenuItem(value: 'high', child: Text('↑ High')),
              const PopupMenuItem(value: 'medium', child: Text('● Medium')),
              const PopupMenuItem(value: 'low', child: Text('↓ Low')),
            ],
          ),
          const SizedBox(width: 6),
          IconButton.filledTonal(
            icon: const Icon(Icons.refresh_rounded, size: 20),
            tooltip: 'Refresh',
            style: IconButton.styleFrom(
              padding: const EdgeInsets.all(9),
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
            ),
            onPressed: () => _loadTasks(silent: false),
          ),
        ],
      ),
    );
  }

  Widget _buildTaskList() {
    if (_cachedResponse == null && _isSyncing) {
      return ListView.separated(
        padding: const EdgeInsets.fromLTRB(16, 6, 16, 80),
        itemCount: 4,
        separatorBuilder: (context, index) => const SizedBox(height: 10),
        itemBuilder: (context, index) => AppSurfaceCard(
          child: SizedBox(
            height: 70,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              mainAxisAlignment: MainAxisAlignment.center,
              children: [
                Container(
                  height: 14,
                  width: 140,
                  decoration: BoxDecoration(
                    color: Colors.grey.shade200,
                    borderRadius: BorderRadius.circular(4),
                  ),
                ),
                const SizedBox(height: 8),
                Container(
                  height: 12,
                  width: 220,
                  decoration: BoxDecoration(
                    color: Colors.grey.shade100,
                    borderRadius: BorderRadius.circular(4),
                  ),
                ),
              ],
            ),
          ),
        ),
      );
    }

    if (_cachedResponse == null && _errorMessage != null) {
      return AppErrorView(
        error: _lastError ?? _errorMessage,
        onRetry: () => _loadTasks(silent: false),
      );
    }

    final now = DateTime.now();
    var tasks = [...?_cachedResponse?.tasks];
    if (_currentBucket != TaskBucket.completed) {
      if (_due != 'All dates') tasks.removeWhere((t) => _period(t, now) != _due);
      tasks.sort((a,b) {
        final x = DateTime.tryParse(a.dueDateIso);
        final y = DateTime.tryParse(b.dueDateIso);
        return x == null ? (y == null ? a.id.compareTo(b.id) : 1) : (y == null ? -1 : x.compareTo(y));
      });
    }
    if (_currentBucket == TaskBucket.openPool) {
      // In Open Pool, never show claimed or assigned tasks
      tasks = tasks.where((t) => t.isClaimable && t.assignedTo.isEmpty && t.claimedAt.isEmpty).toList();
    }
    if (tasks.isEmpty) {
      return RefreshIndicator(
        onRefresh: () async => _loadTasks(silent: true),
        child: ListView(
          physics: const AlwaysScrollableScrollPhysics(),
          children: [
            const SizedBox(height: 60),
            Center(
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Icon(Icons.task_alt_rounded, size: 60, color: Colors.grey.shade400),
                  const SizedBox(height: 14),
                  Text(
                    _emptyStateMessage,
                    style: TextStyle(
                      fontSize: 15,
                      fontWeight: FontWeight.w600,
                      color: Colors.grey.shade700,
                    ),
                    textAlign: TextAlign.center,
                  ),
                  const SizedBox(height: 8),
                  Text(
                    'Pull down to refresh or check other buckets.',
                    style: TextStyle(fontSize: 12.5, color: Colors.grey.shade500),
                  ),
                ],
              ),
            ),
          ],
        ),
      );
    }

    if(_board){
      final columns=<String,List<TaskModel>>{};
      for(final task in tasks){(columns[task.statusDisplay]??=[]).add(task);}
      return ListView(scrollDirection:Axis.horizontal,children:[
        for(final entry in columns.entries)SizedBox(width:MediaQuery.sizeOf(context).width.clamp(300,420).toDouble()*.9,
          child:Column(children:[
            ListTile(title:Text(entry.key),trailing:Text('${entry.value.length}')),
            Expanded(child:ListView.builder(padding:const EdgeInsets.fromLTRB(10,0,10,90),itemCount:entry.value.length,
              itemBuilder:(_,i)=>Padding(padding:const EdgeInsets.only(bottom:10),child:_buildTaskCard(entry.value[i])))),
          ])),
      ]);
    }
    return RefreshIndicator(
      onRefresh: () async => _loadTasks(silent: true),
      child: ListView.separated(
        padding: const EdgeInsets.fromLTRB(16, 6, 16, 80),
        itemCount: tasks.length,
        separatorBuilder: (context, index) => const SizedBox(height: 10),
        itemBuilder: (context, index) {
          final task = tasks[index];
          if (_currentBucket == TaskBucket.completed || index > 0 && _period(tasks[index-1], now) == _period(task, now)) return _buildTaskCard(task);
          return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Padding(padding: const EdgeInsets.symmetric(vertical: 8), child: Text(_period(task, now), style: Theme.of(context).textTheme.titleMedium)),
            _buildTaskCard(task),
          ]);
        },
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    super.build(context);

    final content = Column(
      children: [
        if (_isSyncing)
          const PreferredSize(
            preferredSize: Size.fromHeight(2),
            child: LinearProgressIndicator(
              minHeight: 2,
              backgroundColor: Colors.transparent,
              valueColor: AlwaysStoppedAnimation<Color>(AppColors.primary),
            ),
          )
        else
          const SizedBox(height: 2),

        // 4 Category Buckets (My Tasks, Open Pool, Assigned by Me, Completed)
        _buildBucketFilterRow(),

        // Search Bar & Priority Filter
        _buildSearchAndFilterBar(),
        if (_currentBucket != TaskBucket.completed)
          SingleChildScrollView(scrollDirection: Axis.horizontal, padding: const EdgeInsets.symmetric(horizontal: 12),
            child: Row(children: [for (final label in ['All dates','Overdue','Today','Upcoming','No date'])
              Padding(padding: const EdgeInsets.only(right: 6), child: ChoiceChip(label: Text(label), selected: _due == label,
                onSelected: (_) => setState(() => _due = label)))])),

        // Task List
        Expanded(
          child: _buildTaskList(),
        ),
      ],
    );

    final fab = FloatingActionButton.extended(
      onPressed: _openCreateTask,
      icon: const Icon(Icons.add_task_rounded),
      label: const Text('New Task'),
      backgroundColor: AppColors.primary,
      foregroundColor: Colors.white,
    );

    if (widget.embedded) {
      return Scaffold(
        backgroundColor: Colors.transparent,
        body: SafeArea(child: content),
        floatingActionButton: fab,
      );
    }

    return Scaffold(
      appBar: AppBar(
        title: const Text('Directives & Tasks', style: TextStyle(fontWeight: FontWeight.w700)),
        actions: [
          IconButton(
            icon: const Icon(Icons.refresh),
            tooltip: 'Refresh',
            onPressed: () => _loadTasks(silent: false),
          ),
        ],
      ),
      body: SafeArea(child: content),
      floatingActionButton: fab,
    );
  }

  Future<void> _openCreateTask() async {
    final created = await CreateTaskBottomSheet.show(
      context,
      tasksService: widget.tasksService,
      initialIsOpenPool: _currentBucket == TaskBucket.openPool,
    );
    if (created != null && mounted) {
      AppSnackbar.showSuccess(context, 'Directive "${created.title}" created successfully!');
      _loadTasks();
    }
  }


  Widget _buildTaskCard(TaskModel task) {
    Color leftBorderColor;
    switch (task.priority) {
      case 'urgent':
        leftBorderColor = const Color(0xFFDC2626);
        break;
      case 'high':
        leftBorderColor = const Color(0xFFEA580C);
        break;
      case 'low':
        leftBorderColor = Colors.grey.shade400;
        break;
      default:
        leftBorderColor = const Color(0xFF2563EB);
    }

    return AppSurfaceCard(
      child: InkWell(
        borderRadius: BorderRadius.circular(12),
        onTap: () async {
          await Navigator.of(context).push(
            MaterialPageRoute(
              builder: (_) => TaskDetailScreen(
                taskId: task.id,
                tasksService: widget.tasksService,
                jobsService: widget.jobsService,
              ),
            ),
          );
          _loadTasks();
        },
        child: Container(
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(12),
            border: Border(left: BorderSide(color: leftBorderColor, width: 4.5)),
          ),
          padding: const EdgeInsets.all(13),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              // Header: Priority + Overdue / Due Date
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Row(
                    children: [
                      PriorityBadge(
                        priority: task.priority,
                        label: task.priorityDisplay,
                      ),
                      if (task.hasAlarm) ...[
                        const SizedBox(width: 5),
                        Container(
                          padding: const EdgeInsets.symmetric(horizontal: 5, vertical: 2),
                          decoration: BoxDecoration(
                            color: const Color(0xFFFEF2F2),
                            borderRadius: BorderRadius.circular(4),
                            border: Border.all(color: const Color(0xFFEF4444), width: 0.8),
                          ),
                          child: const Row(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              Icon(Icons.alarm_rounded, size: 10, color: Color(0xFFDC2626)),
                              SizedBox(width: 2),
                              Text(
                                'ALARM',
                                style: TextStyle(
                                  fontSize: 9.5,
                                  fontWeight: FontWeight.w800,
                                  color: Color(0xFFDC2626),
                                ),
                              ),
                            ],
                          ),
                        ),
                      ],
                      if (task.isOpenToAll) ...[
                        const SizedBox(width: 5),
                        Container(
                          padding: const EdgeInsets.symmetric(horizontal: 5, vertical: 2),
                          decoration: BoxDecoration(
                            color: const Color(0xFFEEF2FF),
                            borderRadius: BorderRadius.circular(4),
                            border: Border.all(color: const Color(0xFF6366F1), width: 0.8),
                          ),
                          child: const Row(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              Icon(Icons.groups_rounded, size: 10, color: Color(0xFF4F46E5)),
                              SizedBox(width: 2),
                              Text(
                                'POOL',
                                style: TextStyle(
                                  fontSize: 9.5,
                                  fontWeight: FontWeight.w800,
                                  color: Color(0xFF4F46E5),
                                ),
                              ),
                            ],
                          ),
                        ),
                      ],
                      if (task.isOverdue) ...[
                        const SizedBox(width: 5),
                        Container(
                          padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                          decoration: BoxDecoration(
                            color: const Color(0xFFFEF2F2),
                            borderRadius: BorderRadius.circular(4),
                            border: Border.all(color: const Color(0xFFDC2626), width: 0.8),
                          ),
                          child: const Text(
                            'OVERDUE',
                            style: TextStyle(
                              fontSize: 10,
                              fontWeight: FontWeight.w800,
                              color: Color(0xFFDC2626),
                            ),
                          ),
                        ),
                      ],
                    ],
                  ),
                  if (task.dueDate.isNotEmpty)
                    Row(
                      children: [
                        Icon(
                          Icons.schedule_rounded,
                          size: 13,
                          color: task.isOverdue ? const Color(0xFFDC2626) : Colors.blueGrey,
                        ),
                        const SizedBox(width: 4),
                        Text(
                          task.dueDate,
                          style: TextStyle(
                            fontSize: 11,
                            fontWeight: FontWeight.w600,
                            color: task.isOverdue ? const Color(0xFFDC2626) : Colors.blueGrey.shade700,
                          ),
                        ),
                      ],
                    ),
                ],
              ),

              const SizedBox(height: 7),

              // Title
              Text(
                task.title,
                style: const TextStyle(
                  fontSize: 15,
                  fontWeight: FontWeight.w700,
                ),
              ),

              if (task.description.isNotEmpty) ...[
                const SizedBox(height: 3),
                Text(
                  task.description,
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    fontSize: 12.5,
                    color: Colors.grey.shade700,
                  ),
                ),
              ],

              // Linked Job Ticket Badge (Clickable!)
              if (task.jobReference != null) ...[
                const SizedBox(height: 7),
                InkWell(
                  borderRadius: BorderRadius.circular(6),
                  onTap: () {
                    if (widget.jobsService != null) {
                      Navigator.of(context).push(
                        MaterialPageRoute(
                          builder: (_) => JobDetailScreen(
                            jobCode: task.jobReference!.jobCode,
                            jobsService: widget.jobsService!,
                          ),
                        ),
                      );
                    }
                  },
                  child: Container(
                    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                    decoration: BoxDecoration(
                      color: const Color(0xFFEEF2FF),
                      borderRadius: BorderRadius.circular(6),
                      border: Border.all(color: const Color(0xFFC7D2FE)),
                    ),
                    child: Row(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        const Icon(Icons.build_circle_outlined, size: 14, color: Color(0xFF4338CA)),
                        const SizedBox(width: 4),
                        Text(
                          'Job ${task.jobReference!.jobCode} • ${task.jobReference!.device}',
                          style: const TextStyle(
                            fontSize: 11.5,
                            fontWeight: FontWeight.w600,
                            color: Color(0xFF3730A3),
                          ),
                        ),
                        const SizedBox(width: 4),
                        const Icon(Icons.open_in_new_rounded, size: 12, color: Color(0xFF6366F1)),
                      ],
                    ),
                  ),
                ),
              ],

              const SizedBox(height: 9),

              // Footer: Status + Assignee + Messages count + Quick action button
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Row(
                    children: [
                      _statusChip(task.status, task.statusDisplay),
                      const SizedBox(width: 8),
                      // Assignee tag
                      if (task.assignedTo.isNotEmpty) ...[
                        Container(
                          padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                          decoration: BoxDecoration(
                            color: Colors.grey.shade100,
                            borderRadius: BorderRadius.circular(4),
                          ),
                          child: Row(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              Icon(Icons.person_outline, size: 12, color: Colors.grey.shade700),
                              const SizedBox(width: 3),
                              Text(
                                task.assignedToName.isNotEmpty ? task.assignedToName : task.assignedTo,
                                style: TextStyle(fontSize: 11, color: Colors.grey.shade800, fontWeight: FontWeight.w500),
                              ),
                            ],
                          ),
                        ),
                        const SizedBox(width: 6),
                      ],
                      if (task.messagesCount > 0) ...[
                        const Icon(Icons.chat_bubble_outline_rounded, size: 13, color: Colors.blueGrey),
                        const SizedBox(width: 2),
                        Text(
                          '${task.messagesCount}',
                          style: const TextStyle(fontSize: 11, color: Colors.blueGrey, fontWeight: FontWeight.w600),
                        ),
                      ],
                    ],
                  ),

                  // Quick Action Button
                  if (task.canAccept)
                    FilledButton(
                      style: FilledButton.styleFrom(
                        backgroundColor: const Color(0xFF4F46E5),
                        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 2),
                        visualDensity: VisualDensity.compact,
                      ),
                      onPressed: () => _acceptTask(task),
                      child: const Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          Icon(Icons.assignment_turned_in_rounded, size: 15),
                          SizedBox(width: 3),
                          Text('Claim Task', style: TextStyle(fontSize: 12, fontWeight: FontWeight.w700)),
                        ],
                      ),
                    )
                  else if (task.status == 'open')
                    FilledButton.tonal(
                      style: FilledButton.styleFrom(
                        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 2),
                        visualDensity: VisualDensity.compact,
                      ),
                      onPressed: () => _updateStatus(task, 'in_progress'),
                      child: const Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          Icon(Icons.play_arrow_rounded, size: 16),
                          SizedBox(width: 2),
                          Text('Start', style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600)),
                        ],
                      ),
                    )
                  else if (task.status == 'in_progress')
                    FilledButton(
                      style: FilledButton.styleFrom(
                        backgroundColor: const Color(0xFF16A34A),
                        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 2),
                        visualDensity: VisualDensity.compact,
                      ),
                      onPressed: () => _updateStatus(task, 'done'),
                      child: const Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          Icon(Icons.check_rounded, size: 16),
                          SizedBox(width: 2),
                          Text('Complete', style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600)),
                        ],
                      ),
                    ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _statusChip(String status, String display) {
    Color bg;
    Color fg;
    switch (status) {
      case 'in_progress':
        bg = const Color(0xFFFFFBEB);
        fg = const Color(0xFFD97706);
        break;
      case 'done':
        bg = const Color(0xFFF0FDF4);
        fg = const Color(0xFF16A34A);
        break;
      case 'cancelled':
        bg = const Color(0xFFF1F5F9);
        fg = const Color(0xFF64748B);
        break;
      default:
        bg = const Color(0xFFEFF6FF);
        fg = const Color(0xFF2563EB);
    }

    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2.5),
      decoration: BoxDecoration(
        color: bg,
        borderRadius: BorderRadius.circular(6),
      ),
      child: Text(
        display,
        style: TextStyle(
          color: fg,
          fontSize: 10.5,
          fontWeight: FontWeight.w700,
        ),
      ),
    );
  }
}

