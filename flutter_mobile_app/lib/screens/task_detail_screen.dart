import '../services/outbox.dart';
import 'package:file_picker/file_picker.dart';
import 'dart:async';
import '../widgets/work_tools.dart';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:path_provider/path_provider.dart';
import 'package:url_launcher/url_launcher.dart';

import '../config/app_config.dart';
import '../models/task_model.dart';
import '../services/jobs_service.dart';
import '../services/notification_service.dart';
import '../services/tasks_service.dart';
import '../widgets/app_error_view.dart';
import '../widgets/app_snackbar.dart';
import '../widgets/priority_badge.dart';
import 'job_detail_screen.dart';

class TaskDetailScreen extends StatefulWidget {
  const TaskDetailScreen({
    super.key,
    required this.taskId,
    required this.tasksService,
    this.jobsService,
  });

  final int taskId;
  final TasksService tasksService;
  final JobsService? jobsService;

  @override
  State<TaskDetailScreen> createState() => _TaskDetailScreenState();
}

class _TaskDetailScreenState extends State<TaskDetailScreen> {
  TaskModel? _task;
  bool _isLoading = true;
  String? _errorMessage;

  StreamSubscription<Map<String, dynamic>>? _chatSubscription;
  bool _isUpdatingStatus = false;
  bool _isClaiming = false;
  StreamSubscription<String>? _syncSubscription;

  @override
  void initState() {
    super.initState();
    _loadTask();
    _subscribeToChat();
    _syncSubscription = Outbox.instance.delivered.stream.listen((path) async {
      if (!mounted || !path.startsWith('tasks/${widget.taskId}/')) return;
      try {
        final latest = await widget.tasksService.fetchTaskDetail(widget.taskId);
        if (mounted) setState(() => _task = latest);
      } catch (_) {
        // Keep the last confirmed task until the next refresh.
      }
    });
  }

  @override
  void dispose() {
    _syncSubscription?.cancel();
    _chatSubscription?.cancel();
    super.dispose();
  }

  Future<void> _claimTask() async {
    if (_task == null || _isClaiming) return;
    setState(() => _isClaiming = true);
    try {
      final updated = await widget.tasksService.acceptTask(_task!.id);
      if (!mounted) return;
      setState(() {
        _task = updated;
        _isClaiming = false;
      });
      AppSnackbar.showSuccess(
        context,
        'Task "${updated.title}" successfully claimed and assigned to you!',
      );
    } catch (e) {
      if (!mounted) return;
      setState(() => _isClaiming = false);
      AppSnackbar.showError(context, e);
    }
  }

  void _subscribeToChat() {
    _chatSubscription?.cancel();
    _chatSubscription = widget.tasksService.connectToTaskChat(widget.taskId).listen(
      _handleSocketEvent,
      onError: (_) {},
    );
  }

  void _handleSocketEvent(Map<String, dynamic> event) {
    if (!mounted) return;
    final type = event['type'] as String?;

    if (type == 'task_status_event') {
      final newStatus = (event['new_status'] ?? '').toString();
      final newDisplay = (event['status_display'] ?? '').toString();
      if (newStatus.isNotEmpty && _task != null) {
        setState(() {
          _task = _task!.copyWith(
            status: newStatus,
            statusDisplay: newDisplay.isNotEmpty ? newDisplay : _statusLabel(newStatus),
          );
        });
        AppSnackbar.showInfo(
          context,
          'Task status updated to ${newDisplay.isNotEmpty ? newDisplay : _statusLabel(newStatus)}',
          duration: const Duration(seconds: 2),
        );
      }
    } else if (type == 'task_priority_event') {
      final priority = (event['priority'] ?? '').toString();
      final priorityDisplay = (event['priority_display'] ?? '').toString();
      if (priority.isNotEmpty && _task != null) {
        setState(() {
          _task = _task!.copyWith(
            priority: priority,
            priorityDisplay: priorityDisplay.isNotEmpty ? priorityDisplay : _task!.priorityDisplay,
          );
        });
      }
    }
  }

  Future<void> _loadTask() async {
    setState(() {
      _isLoading = true;
      _errorMessage = null;
    });

    try {
      final task = await widget.tasksService.fetchTaskDetail(widget.taskId);
      if (!mounted) return;
      setState(() {
        _task = task;
        _isLoading = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _errorMessage = TasksService.formatError(e);
        _isLoading = false;
      });
    }
  }

  Future<void> _updateStatus(String status) async {
    setState(() {
      _isUpdatingStatus = true;
    });
    try {
      final synced = await widget.tasksService.updateTaskStatus(widget.taskId, status, _task?.revision);
      if (status == 'done' || status == 'cancelled') {
        await NotificationService.instance.turnOffAlarm(widget.taskId);
      }
      if (!mounted) return;
      if (!synced) {
        AppSnackbar.showInfo(context,'Status saved on device. Check pending changes for delivery.');
        return;
      }
      setState(() {
        if (_task != null) {
          _task = _task!.copyWith(
            status: status,
            statusDisplay: _statusLabel(status),
          );
        }
      });
      if (!mounted) return;
      AppSnackbar.showInfo(
        context,
        'Status updated to ${_statusLabel(status)}',
      );
      await _loadTask();
    } catch (e) {
      if (!mounted) return;
      AppSnackbar.showError(context, e);
    } finally {
      if (mounted) {
        setState(() {
          _isUpdatingStatus = false;
        });
      }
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

  Color _statusColor(String status) {
    switch (status) {
      case 'in_progress':
        return const Color(0xFFD97706);
      case 'done':
        return const Color(0xFF16A34A);
      case 'cancelled':
        return const Color(0xFF64748B);
      default:
        return const Color(0xFF2563EB);
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(
        title: const Text('Task & Directives', style: TextStyle(fontWeight: FontWeight.w700)),
        actions: [
          if (_task!=null && widget.tasksService.authService.currentUser?['is_staff']==true)
            IconButton(icon:const Icon(Icons.edit_outlined),tooltip:'Edit task',
              onPressed:()=>_editTask(_task!)),
          IconButton(
            icon: const Icon(Icons.refresh),
            onPressed: () {
              _loadTask();
              _subscribeToChat();
            },
            tooltip: 'Refresh',
          ),
        ],
      ),
      body: SafeArea(
        child: _isLoading && _task == null
            ? const Center(child: CircularProgressIndicator())
            : _errorMessage != null && _task == null
                ? AppErrorView(
                    error: _errorMessage,
                    onRetry: () {
                      _loadTask();
                      _subscribeToChat();
                    },
                  )
                : _task == null
                    ? const Center(child: Text('Task not found.'))
                    : ListView(
                        padding: const EdgeInsets.fromLTRB(16, 16, 16, 32),
                        children: [
                          if (_task!.canAccept) ...[
                            _buildClaimBanner(_task!),
                            const SizedBox(height: 12),
                          ],
                          _buildHeaderCard(_task!),
                          const SizedBox(height: 12),
                          _buildAlarmCard(_task!),
                          WorkChecklist(widget.tasksService.authService, widget.taskId),
                          const SizedBox(height: 12),
                          if (_task!.jobReference != null) ...[
                            _buildLinkedJobBanner(_task!),
                            const SizedBox(height: 12),
                          ],
                          _buildDirectivesCard(_task!),
                          ExpansionTile(title:Text('Task notes (${_task!.messages.length})'),
                            children:[for(final note in _task!.messages)
                              ListTile(title:Text(note.body),subtitle:Text(note.sender))]),
                          OutlinedButton.icon(onPressed:()=>_editTask(_task!,comment:true),
                            icon:const Icon(Icons.note_add_outlined),label:const Text('Add task note')),
                          OutlinedButton.icon(onPressed: _attachFile,
                            icon: const Icon(Icons.attach_file),label: const Text('Attach file')),
                          if (_task!.attachments.isNotEmpty) ...[
                            const SizedBox(height: 12),
                            _buildAttachmentsCard(_task!),
                          ],
                        ],
                      ),
      ),
    );
  }

  Widget _buildClaimBanner(TaskModel task) {
    return Container(
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: const Color(0xFFF0FDF4),
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: const Color(0xFF86EFAC)),
        boxShadow: [
          BoxShadow(
            color: const Color(0xFF16A34A).withValues(alpha: 0.08),
            blurRadius: 8,
            offset: const Offset(0, 2),
          ),
        ],
      ),
      child: Row(
        children: [
          Container(
            padding: const EdgeInsets.all(8),
            decoration: BoxDecoration(
              color: const Color(0xFFDCFCE7),
              borderRadius: BorderRadius.circular(8),
            ),
            child: const Icon(Icons.front_hand_rounded, color: Color(0xFF16A34A), size: 22),
          ),
          const SizedBox(width: 12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: const [
                Text(
                  'Open Pool Directive',
                  style: TextStyle(
                    fontWeight: FontWeight.w700,
                    fontSize: 14,
                    color: Color(0xFF166534),
                  ),
                ),
                SizedBox(height: 2),
                Text(
                  'Available for any active technician to accept.',
                  style: TextStyle(fontSize: 12, color: Color(0xFF15803D)),
                ),
              ],
            ),
          ),
          const SizedBox(width: 8),
          FilledButton(
            style: FilledButton.styleFrom(
              backgroundColor: const Color(0xFF16A34A),
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
            ),
            onPressed: _isClaiming ? null : _claimTask,
            child: _isClaiming
                ? const SizedBox(
                    width: 14,
                    height: 14,
                    child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white),
                  )
                : const Text('Claim Now', style: TextStyle(fontWeight: FontWeight.bold, fontSize: 13)),
          ),
        ],
      ),
    );
  }

  Widget _buildHeaderCard(TaskModel task) {
    final isUrgent = task.priority == 'urgent';

    return Card(
      elevation: 0,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(14),
        side: BorderSide(
          color: isUrgent ? const Color(0xFFDC2626) : Colors.grey.shade300,
          width: isUrgent ? 1.8 : 1,
        ),
      ),
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: [
                Expanded(
                  child: Wrap(
                    spacing: 6,
                    runSpacing: 4,
                    crossAxisAlignment: WrapCrossAlignment.center,
                    children: [
                      PriorityBadge(
                        priority: task.priority,
                        label: task.priorityDisplay,
                      ),
                      if (task.hasAlarm)
                        Container(
                          padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                          decoration: BoxDecoration(
                            color: const Color(0xFFFEF2F2),
                            borderRadius: BorderRadius.circular(4),
                            border: Border.all(color: const Color(0xFFEF4444)),
                          ),
                          child: const Row(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              Icon(Icons.notifications_active_rounded, size: 11, color: Color(0xFFDC2626)),
                              SizedBox(width: 3),
                              Text(
                                'ALARM',
                                style: TextStyle(
                                  fontSize: 10,
                                  fontWeight: FontWeight.w800,
                                  color: Color(0xFFDC2626),
                                ),
                              ),
                            ],
                          ),
                        ),
                      if (task.isOpenToAll)
                        Container(
                          padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                          decoration: BoxDecoration(
                            color: const Color(0xFFECFEFF),
                            borderRadius: BorderRadius.circular(4),
                            border: Border.all(color: const Color(0xFF06B6D4)),
                          ),
                          child: const Row(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              Icon(Icons.groups_rounded, size: 11, color: Color(0xFF0891B2)),
                              SizedBox(width: 3),
                              Text(
                                'OPEN POOL',
                                style: TextStyle(
                                  fontSize: 10,
                                  fontWeight: FontWeight.w800,
                                  color: Color(0xFF0891B2),
                                ),
                              ),
                            ],
                          ),
                        ),
                      if (task.isOverdue)
                        Container(
                          padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                          decoration: BoxDecoration(
                            color: const Color(0xFFFEF2F2),
                            borderRadius: BorderRadius.circular(4),
                            border: Border.all(color: const Color(0xFFDC2626)),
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
                  ),
                ),
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                  decoration: BoxDecoration(
                    color: _statusColor(task.status).withValues(alpha: 0.15),
                    borderRadius: BorderRadius.circular(8),
                  ),
                  child: Text(
                    task.statusDisplay,
                    style: TextStyle(
                      color: _statusColor(task.status),
                      fontWeight: FontWeight.w700,
                      fontSize: 12,
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 12),
            Text(
              task.title,
              style: const TextStyle(fontSize: 18, fontWeight: FontWeight.bold),
            ),
            const SizedBox(height: 10),

            // Due Date & Assigned Info
            if (task.dueDate.isNotEmpty) ...[
              Row(
                children: [
                  Icon(
                    Icons.schedule_rounded,
                    size: 16,
                    color: task.isOverdue ? const Color(0xFFDC2626) : Colors.blueGrey,
                  ),
                  const SizedBox(width: 6),
                  Text(
                    'Due: ${task.dueDate}',
                    style: TextStyle(
                      fontSize: 13,
                      fontWeight: FontWeight.w600,
                      color: task.isOverdue ? const Color(0xFFDC2626) : Colors.blueGrey.shade800,
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 6),
            ],

            Row(
              children: [
                Icon(Icons.person_pin_rounded, size: 16, color: Colors.blue.shade700),
                const SizedBox(width: 6),
                Text(
                  task.assignedTo.isNotEmpty
                      ? 'Assigned to: ${task.assignedToName.isNotEmpty ? task.assignedToName : task.assignedTo}'
                      : 'Assigned to: Unassigned (Pool)',
                  style: TextStyle(fontSize: 12.5, color: Colors.grey.shade800, fontWeight: FontWeight.w600),
                ),
              ],
            ),
            const SizedBox(height: 4),

            Row(
              children: [
                const Icon(Icons.account_circle_outlined, size: 15, color: Colors.grey),
                const SizedBox(width: 6),
                Text(
                  'Created by: ${task.createdBy} • ${task.createdAt}',
                  style: const TextStyle(fontSize: 11.5, color: Colors.grey),
                ),
              ],
            ),

            const SizedBox(height: 16),

            // Status Progression Stepper / Action Buttons
            Row(
              children: [
                if (task.canAccept)
                  Expanded(
                    child: FilledButton.icon(
                      style: FilledButton.styleFrom(
                        backgroundColor: const Color(0xFF16A34A),
                        padding: const EdgeInsets.symmetric(vertical: 13),
                        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                      ),
                      onPressed: _isClaiming ? null : _claimTask,
                      icon: _isClaiming
                          ? const SizedBox(
                              width: 16,
                              height: 16,
                              child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white),
                            )
                          : const Icon(Icons.touch_app_rounded),
                      label: Text(
                        _isClaiming ? 'Claiming Task...' : 'Accept & Claim Directive',
                        style: const TextStyle(fontWeight: FontWeight.w700),
                      ),
                    ),
                  )
                else if (task.status == 'open')
                  Expanded(
                    child: FilledButton.icon(
                      style: FilledButton.styleFrom(
                        backgroundColor: const Color(0xFFD97706),
                        padding: const EdgeInsets.symmetric(vertical: 12),
                        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                      ),
                      onPressed: _isUpdatingStatus ? null : () => _updateStatus('in_progress'),
                      icon: const Icon(Icons.play_arrow_rounded),
                      label: const Text('Start Work (In Progress)', style: TextStyle(fontWeight: FontWeight.w700)),
                    ),
                  )
                else if (task.status == 'in_progress') ...[
                  Expanded(
                    child: FilledButton.icon(
                      style: FilledButton.styleFrom(
                        backgroundColor: const Color(0xFF16A34A),
                        padding: const EdgeInsets.symmetric(vertical: 12),
                        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                      ),
                      onPressed: _isUpdatingStatus ? null : () => _updateStatus('done'),
                      icon: const Icon(Icons.check_circle_rounded),
                      label: const Text('Mark Completed', style: TextStyle(fontWeight: FontWeight.w700)),
                    ),
                  ),
                ] else if (task.status == 'done')
                  Expanded(
                    child: OutlinedButton.icon(
                      style: OutlinedButton.styleFrom(
                        padding: const EdgeInsets.symmetric(vertical: 12),
                        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                      ),
                      onPressed: _isUpdatingStatus ? null : () => _updateStatus('in_progress'),
                      icon: const Icon(Icons.replay_rounded),
                      label: const Text('Reopen Task', style: TextStyle(fontWeight: FontWeight.w700)),
                    ),
                  ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildLinkedJobBanner(TaskModel task) {
    final job = task.jobReference!;
    return Card(
      elevation: 0,
      color: const Color(0xFFEEF2FF),
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(12),
        side: const BorderSide(color: Color(0xFFC7D2FE)),
      ),
      child: InkWell(
        borderRadius: BorderRadius.circular(12),
        onTap: () {
          if (widget.jobsService != null) {
            Navigator.of(context).push(
              MaterialPageRoute(
                builder: (_) => JobDetailScreen(
                  jobCode: job.jobCode,
                  jobsService: widget.jobsService!,
                ),
              ),
            );
          }
        },
        child: Padding(
          padding: const EdgeInsets.all(14),
          child: Row(
            children: [
              Container(
                padding: const EdgeInsets.all(8),
                decoration: BoxDecoration(
                  color: const Color(0xFF4338CA).withValues(alpha: 0.12),
                  borderRadius: BorderRadius.circular(8),
                ),
                child: const Icon(Icons.build_circle_rounded, color: Color(0xFF4338CA), size: 22),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      children: [
                        Text(
                          'Job Ticket: ${job.jobCode}',
                          style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 14, color: Color(0xFF312E81)),
                        ),
                        const SizedBox(width: 6),
                        Container(
                          padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 1.5),
                          decoration: BoxDecoration(
                            color: Colors.white,
                            borderRadius: BorderRadius.circular(4),
                            border: Border.all(color: const Color(0xFFA5B4FC)),
                          ),
                          child: Text(
                            job.status,
                            style: const TextStyle(fontSize: 10, fontWeight: FontWeight.w700, color: Color(0xFF4338CA)),
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 2),
                    Text(
                      '${job.customerName} • ${job.device}',
                      style: TextStyle(fontSize: 12.5, color: Colors.indigo.shade900),
                    ),
                  ],
                ),
              ),
              const Icon(Icons.arrow_forward_ios_rounded, size: 14, color: Color(0xFF6366F1)),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildDirectivesCard(TaskModel task) {
    return Card(
      elevation: 0,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(12),
        side: BorderSide(color: Colors.grey.shade300),
      ),
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Row(
              children: [
                Icon(Icons.notes_rounded, size: 18, color: Colors.blueGrey),
                SizedBox(width: 6),
                Text(
                  'Work Directives & Instructions',
                  style: TextStyle(fontSize: 14, fontWeight: FontWeight.bold),
                ),
              ],
            ),
            const SizedBox(height: 10),
            Container(
              width: double.infinity,
              padding: const EdgeInsets.all(12),
              decoration: BoxDecoration(
                color: Colors.grey.shade50,
                borderRadius: BorderRadius.circular(8),
                border: Border.all(color: Colors.grey.shade200),
              ),
              child: Text(
                task.description.isEmpty ? 'No detailed technical directives provided.' : task.description,
                style: TextStyle(
                  fontSize: 13.5,
                  height: 1.45,
                  color: task.description.isEmpty ? Colors.grey : Colors.black87,
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Future<void> _editTask(TaskModel task, {bool comment=false}) async {
    var title = task.title;
    var description = comment ? '' : task.description;
    var priority = task.priority;
    final payload = await showDialog<Map<String,dynamic>>(
      context:context,
      builder:(dialog)=>AlertDialog(
        title:Text(comment?'Add task note':'Edit task'),
        content:SingleChildScrollView(child:Column(mainAxisSize:MainAxisSize.min,children:[
          if (!comment) TextFormField(initialValue:title,maxLength:200,
            decoration:const InputDecoration(labelText:'Title'),onChanged:(value)=>title=value.trim()),
          TextFormField(initialValue:description,minLines:2,maxLines:5,
            decoration:InputDecoration(labelText:comment?'Note':'Description'),
            onChanged:(value)=>description=value.trim()),
          if(!comment) DropdownButtonFormField<String>(
            initialValue:priority,decoration:const InputDecoration(labelText:'Priority'),
            items:[for(final p in ['low','medium','high','urgent'])
              DropdownMenuItem(value:p,child:Text(p.toUpperCase()))],
            onChanged:(p)=>priority=p??priority),
        ])),
        actions:[
          TextButton(onPressed:()=>Navigator.pop(dialog),child:const Text('Cancel')),
          FilledButton(onPressed:(){
            if(comment?description.isEmpty:title.isEmpty)return;
            Navigator.pop(dialog,<String,dynamic>{
              if(comment) 'body':description,
              if(!comment)...{'title':title,'description':description,'priority':priority},
            });
          },child:const Text('Save')),
        ],
      ),
    );
    if(!mounted || payload==null)return;
    try {
      final result=await Outbox.instance.submit(widget.tasksService.authService,
        'tasks/${task.id}/${comment?"message/":""}',payload,
        'Task #${task.id} · ${comment?"note":"edit"}',
        task:task.id, revision:comment?null:task.revision);
      if(mounted && result==null) AppSnackbar.showInfo(context,'Saved on device. Check pending changes.');
    } catch(e) {
      if(mounted) AppSnackbar.showError(context,e);
    }
  }

  Future<void> _attachFile() async {
    try {
      final files = await FilePicker.pickFiles(type: FileType.any);
      final path = files.firstOrNull?.path;
      if (!mounted || path == null) return;
      final id = widget.taskId;
      final sent = await Outbox.instance.submit(widget.tasksService.authService,
        'tasks/$id/attachments/', {}, 'Task #$id · attachment',
        task:id, filePath:path, fileField:'file');
      if (!mounted) return;
      if (sent == null) {
        AppSnackbar.showInfo(context,'Saved on device. Check pending uploads.');
      } else {
        await _loadTask();
      }
    } catch(e) {
      if(mounted) AppSnackbar.showError(context,e);
    }
  }

  Future<TaskModel?> _saveAlarm(TaskModel task, String time) async {
    final result = await Outbox.instance.submit(widget.tasksService.authService,
      'tasks/${task.id}/', {'has_alarm':time.isNotEmpty,'alarm_time':time},
      'Task #${task.id} · alarm', task:task.id,revision:task.revision);
    if (result?['task'] != null) return TaskModel.fromJson(result!['task']);
    if(mounted) AppSnackbar.showInfo(context,'Alarm change pending. Check sync status.');
    return null;
  }

  Future<void> _turnOffAlarm(TaskModel task) async {
    try {
      final updated = await _saveAlarm(task,'');
      await NotificationService.instance.turnOffAlarm(task.id);
      if (mounted) {
        if (updated == null) return;
        setState(() => _task = updated);
        AppSnackbar.showSuccess(context, 'Alarm turned off.');
      }
    } catch (e) {
      if (mounted) AppSnackbar.showError(context, e);
    }
  }

  Future<void> _changeAlarmTime(TaskModel task) async {
    final initial = task.effectiveAlarmDateTime ?? DateTime.now().add(const Duration(hours: 1));
    final pickedDate = await showDatePicker(
      context: context,
      initialDate: initial,
      firstDate: DateTime.now().subtract(const Duration(days: 1)),
      lastDate: DateTime.now().add(const Duration(days: 365)),
    );
    if (pickedDate == null || !mounted) return;

    final pickedTime = await showTimePicker(
      context: context,
      initialTime: TimeOfDay.fromDateTime(initial),
    );
    if (pickedTime == null || !mounted) return;

    final dt = DateTime(
      pickedDate.year,
      pickedDate.month,
      pickedDate.day,
      pickedTime.hour,
      pickedTime.minute,
    );
    final formatted =
        '${dt.year.toString().padLeft(4, '0')}-${dt.month.toString().padLeft(2, '0')}-${dt.day.toString().padLeft(2, '0')} '
        '${dt.hour.toString().padLeft(2, '0')}:${dt.minute.toString().padLeft(2, '0')}';

    try {
      final updated = await _saveAlarm(task,dt.toUtc().toIso8601String());
      await NotificationService.instance.turnOffAlarm(task.id);
      if (dt.isAfter(DateTime.now())) {
        await NotificationService.instance.scheduleAlarmNotification(
          taskId: task.id,
          title: task.title,
          scheduledTime: dt,
          description: task.description,
        );
      }
      if (mounted) {
        if (updated == null) return;
        setState(() => _task = updated);
        AppSnackbar.showSuccess(context, 'Alarm updated to $formatted');
      }
    } catch (e) {
      if (mounted) AppSnackbar.showError(context, e);
    }
  }

  Widget _buildAlarmCard(TaskModel task) {
    final hasAlarm = task.hasAlarm;
    return Card(
      elevation: 0,
      color: hasAlarm ? const Color(0xFFFEF2F2) : Colors.grey.shade50,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(12),
        side: BorderSide(color: hasAlarm ? const Color(0xFFFECACA) : Colors.grey.shade300),
      ),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
        child: Row(
          children: [
            Container(
              padding: const EdgeInsets.all(8),
              decoration: BoxDecoration(
                color: hasAlarm ? const Color(0xFFFEE2E2) : Colors.grey.shade200,
                borderRadius: BorderRadius.circular(10),
              ),
              child: Icon(
                hasAlarm ? Icons.alarm_on_rounded : Icons.alarm_off_rounded,
                size: 20,
                color: hasAlarm ? const Color(0xFFDC2626) : Colors.grey.shade600,
              ),
            ),
            const SizedBox(width: 12),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    hasAlarm ? 'Task Alarm Active' : 'No Alarm Set',
                    style: TextStyle(
                      fontSize: 13.5,
                      fontWeight: FontWeight.bold,
                      color: hasAlarm ? const Color(0xFF991B1B) : Colors.grey.shade800,
                    ),
                  ),
                  const SizedBox(height: 2),
                  Text(
                    hasAlarm
                        ? (task.alarmTime.isNotEmpty ? 'Scheduled: ${task.alarmTime}' : 'Alarm enabled')
                        : 'Tap Set to schedule an alarm reminder',
                    style: TextStyle(
                      fontSize: 12,
                      color: hasAlarm ? const Color(0xFFB91C1C) : Colors.grey.shade600,
                    ),
                  ),
                ],
              ),
            ),
            TextButton(
              onPressed: () => _changeAlarmTime(task),
              child: Text(
                hasAlarm ? 'Change' : 'Set',
                style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 12.5),
              ),
            ),
            if (hasAlarm)
              TextButton(
                onPressed: () => _turnOffAlarm(task),
                child: const Text(
                  'Turn Off',
                  style: TextStyle(color: Color(0xFFDC2626), fontWeight: FontWeight.bold, fontSize: 12.5),
                ),
              ),
          ],
        ),
      ),
    );
  }

  Future<void> _openAttachment(TaskAttachmentModel att) async {
    if (att.fileUrl.isEmpty) {
      AppSnackbar.showError(context, 'Attachment URL is unavailable.');
      return;
    }
    final resolvedUrl = att.fileUrl.startsWith('http')
        ? att.fileUrl
        : '${AppConfig.baseUrl}${att.fileUrl.startsWith('/') ? '' : '/'}${att.fileUrl}';
    final lower = att.fileName.toLowerCase();
    final authHeaders = widget.tasksService.authService.authHeaders();

    if (RegExp(r'\.(jpg|jpeg|png|gif|webp)$').hasMatch(lower)) {
      if (!mounted) return;
      showDialog(
        context: context,
        builder: (ctx) => Dialog(
          backgroundColor: Colors.transparent,
          insetPadding: const EdgeInsets.all(12),
          child: Stack(
            alignment: Alignment.topRight,
            children: [
              InteractiveViewer(
                child: ClipRRect(
                  borderRadius: BorderRadius.circular(12),
                  child: Image.network(resolvedUrl, headers: authHeaders, fit: BoxFit.contain),
                ),
              ),
              IconButton.filled(
                icon: const Icon(Icons.close),
                onPressed: () => Navigator.of(ctx).pop(),
              ),
            ],
          ),
        ),
      );
      return;
    }

    try {
      AppSnackbar.showInfo(context, 'Opening ${att.fileName}...');
      final response = await widget.tasksService.authService.apiClient.get(
        Uri.parse(resolvedUrl),
        headers: authHeaders,
      );
      final tempDir = await getTemporaryDirectory();
      final safeName = att.fileName.isNotEmpty ? att.fileName : 'attachment_${att.id}';
      final filePath = '${tempDir.path}/$safeName';
      await File(filePath).writeAsBytes(response.bodyBytes);
      final fileUri = Uri.file(filePath);
      if (await canLaunchUrl(fileUri)) {
        await launchUrl(fileUri, mode: LaunchMode.externalApplication);
      } else if (mounted) {
        AppSnackbar.showError(context, 'No app found to open $safeName.');
      }
    } catch (e) {
      if (mounted) AppSnackbar.showError(context, 'Could not open attachment: $e');
    }
  }

  Widget _buildAttachmentsCard(TaskModel task) {
    return Card(
      elevation: 0,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(12),
        side: BorderSide(color: Colors.grey.shade300),
      ),
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                const Icon(Icons.attach_file_rounded, size: 18, color: Colors.blueGrey),
                const SizedBox(width: 6),
                Text(
                  'Attachments (${task.attachments.length})',
                  style: const TextStyle(fontSize: 14, fontWeight: FontWeight.bold),
                ),
              ],
            ),
            const SizedBox(height: 10),
            ...task.attachments.map((att) => Padding(
                  padding: const EdgeInsets.only(bottom: 8),
                  child: InkWell(
                    onTap: () => _openAttachment(att),
                    borderRadius: BorderRadius.circular(8),
                    child: Container(
                      padding: const EdgeInsets.all(10),
                      decoration: BoxDecoration(
                        color: Colors.grey.shade50,
                        borderRadius: BorderRadius.circular(8),
                        border: Border.all(color: Colors.grey.shade200),
                      ),
                      child: Row(
                        children: [
                          const Icon(Icons.insert_drive_file_outlined, size: 20, color: Colors.indigo),
                          const SizedBox(width: 10),
                          Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(
                                  att.fileName,
                                  style: const TextStyle(fontSize: 13, fontWeight: FontWeight.w600),
                                  overflow: TextOverflow.ellipsis,
                                ),
                                Text(
                                  'Uploaded by ${att.uploadedBy} • ${att.uploadedAt}',
                                  style: const TextStyle(fontSize: 11, color: Colors.grey),
                                ),
                              ],
                            ),
                          ),
                          const Icon(Icons.open_in_new_rounded, size: 18, color: Color(0xFF2563EB)),
                        ],
                      ),
                    ),
                  ),
                )),
          ],
        ),
      ),
    );
  }
}

