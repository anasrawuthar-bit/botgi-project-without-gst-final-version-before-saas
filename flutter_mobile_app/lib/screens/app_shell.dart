import '../services/outbox.dart';
import 'dart:async';
import 'package:flutter/material.dart';

import '../models/task_model.dart';
import '../services/auth_service.dart';
import '../services/chat_service.dart';
import '../services/connectivity_service.dart';
import '../services/jobs_service.dart';
import '../services/live_sync_service.dart';
import '../services/management_service.dart';
import '../services/notification_service.dart';
import '../widgets/pending_changes.dart';
import '../services/push_messaging_service.dart';
import '../services/tasks_service.dart';
import '../widgets/app_snackbar.dart';
import 'dashboard_screen.dart';
import 'feedback_screen.dart';
import 'job_detail_screen.dart';
import 'jobs_screen.dart';
import 'task_detail_screen.dart';
import 'team_chat_screen.dart';

class AppShell extends StatefulWidget {
  const AppShell({
    super.key,
    required this.authService,
    required this.jobsService,
    required this.managementService,
    required this.tasksService,
    required this.chatService,
    required this.onLogout,
  });

  final AuthService authService;
  final JobsService jobsService;
  final ManagementService managementService;
  final TasksService tasksService;
  final ChatService chatService;
  final Future<void> Function() onLogout;

  @override
  State<AppShell> createState() => _AppShellState();
}

class _AppShellState extends State<AppShell> with WidgetsBindingObserver {
  int _currentIndex = 0;
  int _chatInitialTab = 0;
  Timer? _pollTimer;
  final Set<int> _knownTaskIds = <int>{};
  final Set<String> _knownJobCodes = <String>{};
  int _activeTaskCount = 0;
  int _unreadChatCount = 0;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _attachOutbox();
    widget.authService.addListener(_attachOutbox);
    ConnectivityService.instance.addListener(_onConnectivityChanged);
    ConnectivityService.instance.onReconnected = () {
      unawaited(Outbox.instance.flush());
      if (!mounted) return;
      LiveSyncService.instance.triggerNow();
      _checkNewTasks();
      _checkNewJobs();
      _checkUnreadChat();
      unawaited(PushMessagingService.instance.syncTokenWithBackend(widget.authService));
    };
    ConnectivityService.instance.startMonitoring();
    LiveSyncService.instance.start(interval: const Duration(seconds: 10));

    _initNotifications();
    _checkNewTasks(initial: true);
    _checkNewJobs(initial: true);
    _checkUnreadChat();
    _pollTimer = Timer.periodic(
      const Duration(seconds: 12),
      (_) {
        _checkNewTasks();
        _checkNewJobs();
        _checkUnreadChat();
      },
    );
  }

  String? _attachedOwner;
  void _attachOutbox() {
    final auth=widget.authService;
    if (!auth.isAuthenticated || auth.currentUser?['id']==null) return;
    final owner=Outbox.account(auth);
    if (_attachedOwner==owner) return;
    _attachedOwner=owner;
    unawaited(Outbox.instance.attach(auth));
  }

  void _onConnectivityChanged() {
    if (mounted) {
      setState(() {});
    }
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      unawaited(Outbox.instance.flush());
      _checkNewTasks();
      if (PushMessagingService.instance.lastSyncStatus != 'Registered on server') {
        unawaited(PushMessagingService.instance.syncTokenWithBackend(widget.authService));
      }
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _pollTimer?.cancel();
    ConnectivityService.instance.removeListener(_onConnectivityChanged);
    ConnectivityService.instance.stopMonitoring();
    LiveSyncService.instance.stop();
    widget.authService.removeListener(_attachOutbox);
    Outbox.instance.detach();
    PushMessagingService.instance.detachSession();
    super.dispose();
  }

  int _totalBadgeCount() {
    final total = _activeTaskCount + _unreadChatCount;
    return total > 0 ? total : 1;
  }

  Future<void> _initNotifications() async {
    try {
      await NotificationService.instance.init();
    } catch (error) {
      debugPrint('Local notification setup failed: $error');
    }
    if (!mounted) return;
    PushMessagingService.instance.attachSession(
      widget.authService,
      onForegroundEventRefresh: () {
        if (!mounted) return;
        LiveSyncService.instance.triggerNow();
        _checkUnreadChat();
        _checkNewTasks();
        _checkNewJobs();
      },
    );
    await PushMessagingService.instance.syncTokenWithBackend(widget.authService);
    NotificationService.instance.onNotificationTap = (taskId) {
      if (!mounted) return;
      Navigator.of(context).push(
        MaterialPageRoute(
          builder: (_) => TaskDetailScreen(
            taskId: taskId,
            tasksService: widget.tasksService,
            jobsService: widget.jobsService,
          ),
        ),
      );
    };
    NotificationService.instance.onJobNotificationTap = (jobCode) {
      if (!mounted) return;
      Navigator.of(context).push(
        MaterialPageRoute(
          builder: (_) => JobDetailScreen(
            jobCode: jobCode,
            jobsService: widget.jobsService,
            tasksService: widget.tasksService,
          ),
        ),
      );
    };
  }

  bool _jobsReady = false;
  bool _checkingJobs = false;
  Future<void> _checkNewJobs({bool initial = false}) async {
    if (_checkingJobs || !mounted || !widget.authService.isAuthenticated) return;
    _checkingJobs = true;
    try {
      final jobs = await widget.jobsService.fetchJobs(scope: 'active');
      if (!mounted) return;

      if (initial || !_jobsReady) {
        _jobsReady = true;
        _knownJobCodes.clear();
        for (final j in jobs) {
          _knownJobCodes.add(j.jobCode);
        }
      } else {
        final newJobs = jobs.where((j) => !_knownJobCodes.contains(j.jobCode)).toList();
        for (final job in newJobs) {
          if (!mounted || !widget.authService.isAuthenticated) return;
          final alreadyNotified = NotificationService.instance.hasSeenEvent('job_${job.jobCode}_job_assigned');
          if (!alreadyNotified) {
            // 1. Android native push notification
            await NotificationService.instance.showJobNotification(
              jobCode: job.jobCode,
              customerName: job.customerName,
              device: job.device,
              badgeCount: _totalBadgeCount(),
            );
          }

          _knownJobCodes.add(job.jobCode);
          // 2. In-app interactive SnackBar
          if (mounted) {
            AppSnackbar.showNotification(
              context,
              'New Job Assigned: ${job.jobCode} (${job.device})',
              icon: Icons.build_circle_rounded,
              backgroundColor: const Color(0xFF0F172A),
              actionLabel: 'VIEW',
              duration: const Duration(seconds: 6),
              onAction: () {
                Navigator.of(context).push(
                  MaterialPageRoute(
                    builder: (_) => JobDetailScreen(
                      jobCode: job.jobCode,
                      jobsService: widget.jobsService,
                      tasksService: widget.tasksService,
                    ),
                  ),
                );
              },
            );
          }
        }
      }
    } catch (_) {
      // Ignore background poll errors silently
    } finally {
      _checkingJobs = false;
    }
  }

  void _showInAppAlarmDialog(TaskModel alarmTask) {
    if (!mounted) return;
    showDialog(
      context: context,
      barrierDismissible: false,
      builder: (ctx) => AlertDialog(
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(18)),
        title: Row(
          children: [
            Container(
              padding: const EdgeInsets.all(8),
              decoration: BoxDecoration(
                color: const Color(0xFFFEE2E2),
                borderRadius: BorderRadius.circular(10),
              ),
              child: const Icon(Icons.alarm_on_rounded, color: Color(0xFFDC2626), size: 24),
            ),
            const SizedBox(width: 10),
            const Expanded(
              child: Text('Task Alarm', style: TextStyle(fontWeight: FontWeight.bold, fontSize: 17)),
            ),
          ],
        ),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(alarmTask.title, style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 15)),
            if (alarmTask.description.isNotEmpty) ...[
              const SizedBox(height: 6),
              Text(alarmTask.description, maxLines: 3, overflow: TextOverflow.ellipsis, style: TextStyle(fontSize: 13, color: Colors.grey.shade700)),
            ],
            if (alarmTask.alarmTime.isNotEmpty) ...[
              const SizedBox(height: 8),
              Text('Scheduled: ${alarmTask.alarmTime}', style: const TextStyle(fontSize: 12, color: Color(0xFFDC2626), fontWeight: FontWeight.w600)),
            ],
          ],
        ),
        actions: [
          OutlinedButton.icon(
            onPressed: () {
              Navigator.of(ctx).pop();
              NotificationService.instance.snoozeAlarm(
                taskId: alarmTask.id,
                title: alarmTask.title,
                description: alarmTask.description,
                delay: const Duration(minutes: 5),
                onRingAgain: () => _showInAppAlarmDialog(alarmTask),
              );
              AppSnackbar.showInfo(context, 'Alarm snoozed for 5 minutes.');
            },
            icon: const Icon(Icons.snooze_rounded, size: 17),
            label: const Text('Snooze 5m'),
          ),
          TextButton(
            onPressed: () {
              Navigator.of(ctx).pop();
              NotificationService.instance.turnOffAlarm(alarmTask.id);
            },
            child: const Text('Turn Off', style: TextStyle(color: Color(0xFFDC2626), fontWeight: FontWeight.bold)),
          ),
          FilledButton(
            onPressed: () {
              Navigator.of(ctx).pop();
              NotificationService.instance.turnOffAlarm(alarmTask.id);
              Navigator.of(context).push(
                MaterialPageRoute(
                  builder: (_) => TaskDetailScreen(
                    taskId: alarmTask.id,
                    tasksService: widget.tasksService,
                    jobsService: widget.jobsService,
                  ),
                ),
              );
            },
            child: const Text('Open'),
          ),
        ],
      ),
    );
  }

  bool _tasksReady = false;
  bool _checkingTasks = false;
  Future<void> _checkNewTasks({bool initial = false}) async {
    if (_checkingTasks || !mounted || !widget.authService.isAuthenticated) return;
    _checkingTasks = true;
    try {
      final myTasks = await widget.tasksService.fetchAlarmSnapshot();

      if (!mounted) return;

      if (!widget.authService.isAuthenticated) return;
      // Sync & schedule alarms ONLY for tasks assigned to the current user (never unclaimed Open Pool)
      await NotificationService.instance.syncScheduledAlarms(
        myTasks,
        onAlarmRing: _showInAppAlarmDialog,
      );

      if (!mounted) return;

      if (initial || !_tasksReady) {
        _tasksReady = true;
        _knownTaskIds.clear();
        for (final t in myTasks) {
          _knownTaskIds.add(t.id);
        }
        setState(() {
          _activeTaskCount = myTasks.length;
        });
      } else {
        final newTasks = myTasks.where((t) => !_knownTaskIds.contains(t.id)).toList();
        for (final task in newTasks) {
          if (!mounted || !widget.authService.isAuthenticated) return;
          // Skip generic notification if an immediate alarm already triggered for this task
          final alarmDt = task.effectiveAlarmDateTime;
          final isImmediateAlarm = task.hasAlarm && alarmDt != null && !alarmDt.isAfter(DateTime.now());
          final alreadyNotified = NotificationService.instance.hasSeenEvent('task_${task.id}_task_created');
          if (!isImmediateAlarm) {
            if (!alreadyNotified) {
              await NotificationService.instance.showTaskNotification(
                taskId: task.id,
                title: task.title,
                priority: task.priorityDisplay,
                description: task.description,
                badgeCount: _totalBadgeCount(),
              );
            }

            if (mounted) {
              AppSnackbar.showNotification(
                context,
                'New Task: ${task.title}',
                icon: Icons.assignment_turned_in,
                backgroundColor: const Color(0xFF0F172A),
                actionLabel: 'OPEN',
                duration: const Duration(seconds: 6),
                onAction: () {
                  Navigator.of(context).push(
                    MaterialPageRoute(
                      builder: (_) => TaskDetailScreen(
                        taskId: task.id,
                        tasksService: widget.tasksService,
                        jobsService: widget.jobsService,
                      ),
                    ),
                  );
                },
              );
            }
          }
          _knownTaskIds.add(task.id);
        }
        if (mounted) {
          setState(() {
            _activeTaskCount = myTasks.length;
          });
        }
      }
    } catch (_) {
      // Ignore background poll errors silently
    } finally {
      _checkingTasks = false;
    }
  }

  Future<void> _checkUnreadChat() async {
    try {
      final count = await widget.chatService.fetchUnreadCount();
      if (!mounted) return;
      if (_unreadChatCount != count) {
        setState(() {
          _unreadChatCount = count;
        });
      }
    } catch (_) {}
  }

  String _jobsInitialScope = 'active';
  String _jobsInitialPreset = 'all';
  int _jobsNavEpoch = 0;

  void _navigateToJobs({String? scope, String? preset}) {
    setState(() {
      _jobsInitialScope = scope ?? 'all';
      _jobsInitialPreset = preset ?? 'all';
      _jobsNavEpoch++;
      _currentIndex = 1;
    });
  }

  @override
  Widget build(BuildContext context) {
    final pages = <Widget>[
      DashboardScreen(
        authService: widget.authService,
        jobsService: widget.jobsService,
        managementService: widget.managementService,
        tasksService: widget.tasksService,
        onNavigateToTasks: () {
          setState(() {
            _chatInitialTab = 1;
            _currentIndex = 2;
          });
        },
        onNavigateToChat: () {
          setState(() {
            _chatInitialTab = 0;
            _currentIndex = 2;
          });
        },
        onNavigateToJobs: _navigateToJobs,
        onLogout: widget.onLogout,
      ),
      JobsScreen(
        authService: widget.authService,
        jobsService: widget.jobsService,
        initialScope: _jobsInitialScope,
        initialPreset: _jobsInitialPreset,
        navEpoch: _jobsNavEpoch,
      ),
      TeamChatScreen(
        chatService: widget.chatService,
        authService: widget.authService,
        tasksService: widget.tasksService,
        jobsService: widget.jobsService,
        initialTabIndex: _chatInitialTab,
        unreadChatCount: _unreadChatCount,
        activeTaskCount: _activeTaskCount,
      ),
      FeedbackScreen(managementService: widget.managementService),
    ];

    final conn = ConnectivityService.instance;
    final isOffline = !conn.isOnline;
    final showOnlineBanner = conn.isOnline && conn.showBackOnlineBanner;

    return Scaffold(
      body: Column(
        children: [
          Expanded(
            child: IndexedStack(index: _currentIndex, children: pages),
          ),
          const PendingChanges(),
          AnimatedSize(
            duration: const Duration(milliseconds: 250),
            curve: Curves.easeInOut,
            child: (isOffline || showOnlineBanner)
                ? Container(
                    width: double.infinity,
                    padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 7),
                    color: isOffline ? const Color(0xFF0F172A) : const Color(0xFF16A34A),
                    child: Row(
                      mainAxisAlignment: MainAxisAlignment.center,
                      children: [
                        Icon(
                          isOffline ? Icons.cloud_off_rounded : Icons.cloud_done_rounded,
                          size: 15,
                          color: isOffline ? const Color(0xFFFBBF24) : Colors.white,
                        ),
                        const SizedBox(width: 8),
                        Text(
                          isOffline
                              ? 'You are offline • Showing cached data'
                              : 'Back online',
                          style: const TextStyle(
                            color: Colors.white,
                            fontSize: 12,
                            fontWeight: FontWeight.w600,
                          ),
                        ),
                      ],
                    ),
                  )
                : const SizedBox.shrink(),
          ),
        ],
      ),
      bottomNavigationBar: NavigationBar(
        selectedIndex: _currentIndex,
        height: 64,
        labelBehavior: NavigationDestinationLabelBehavior.alwaysHide,
        onDestinationSelected: (index) {
          setState(() {
            _currentIndex = index;
          });
        },
        destinations: [
          const NavigationDestination(
            icon: Icon(Icons.dashboard_outlined),
            selectedIcon: Icon(Icons.dashboard_rounded),
            label: 'Dashboard',
            tooltip: 'Dashboard',
          ),
          const NavigationDestination(
            icon: Icon(Icons.receipt_long_outlined),
            selectedIcon: Icon(Icons.receipt_long),
            label: 'Jobs',
            tooltip: 'Jobs',
          ),
          NavigationDestination(
            icon: Badge(
              isLabelVisible: (_unreadChatCount + _activeTaskCount) > 0,
              label: Text('${_unreadChatCount + _activeTaskCount}'),
              child: const Icon(Icons.chat_bubble_outline_rounded),
            ),
            selectedIcon: Badge(
              isLabelVisible: (_unreadChatCount + _activeTaskCount) > 0,
              label: Text('${_unreadChatCount + _activeTaskCount}'),
              child: const Icon(Icons.chat_bubble_rounded),
            ),
            label: 'Chat & Tasks',
            tooltip: 'Chat & Tasks',
          ),
          const NavigationDestination(
            icon: Icon(Icons.star_outline_rounded),
            selectedIcon: Icon(Icons.star_rounded),
            label: 'Feedback',
            tooltip: 'Feedback',
          ),
        ],
      ),
    );
  }
}
