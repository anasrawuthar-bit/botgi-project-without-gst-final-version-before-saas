import 'package:flutter/material.dart';

import '../models/task_model.dart';
import '../services/tasks_service.dart';
import '../theme/app_colors.dart';
import '../widgets/app_snackbar.dart';

class CreateTaskBottomSheet extends StatefulWidget {
  const CreateTaskBottomSheet({
    super.key,
    required this.tasksService,
    this.initialTitle,
    this.initialDescription,
    this.sourceMessageId,
    this.destinationChannelId,
    this.initialIsOpenPool = false,
  });

  final TasksService tasksService;
  final String? initialTitle;
  final String? initialDescription;
  final int? sourceMessageId;
  final int? destinationChannelId;
  final bool initialIsOpenPool;

  static Future<TaskModel?> show(
    BuildContext context, {
    required TasksService tasksService,
    String? initialTitle,
    String? initialDescription,
    int? sourceMessageId,
    int? destinationChannelId,
    bool initialIsOpenPool = false,
  }) {
    return showModalBottomSheet<TaskModel>(
      context: context,
      isScrollControlled: true,
      backgroundColor: Colors.white,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(24)),
      ),
      builder: (ctx) => Padding(
        padding: EdgeInsets.only(bottom: MediaQuery.of(ctx).viewInsets.bottom),
        child: CreateTaskBottomSheet(
          tasksService: tasksService,
          initialTitle: initialTitle,
          initialDescription: initialDescription,
          sourceMessageId: sourceMessageId,
          destinationChannelId: destinationChannelId,
          initialIsOpenPool: initialIsOpenPool,
        ),
      ),
    );
  }

  @override
  State<CreateTaskBottomSheet> createState() => _CreateTaskBottomSheetState();
}

class _CreateTaskBottomSheetState extends State<CreateTaskBottomSheet> {
  final _formKey = GlobalKey<FormState>();
  late final TextEditingController _titleController;
  final TextEditingController _descController = TextEditingController();

  String _priority = 'medium';
  bool _isOpenToAll = false;
  bool _hasAlarm = false;
  DateTime? _dueDate;
  DateTime? _alarmTime;
  bool _isSubmitting = false;

  @override
  void initState() {
    super.initState();
    _titleController = TextEditingController(text: widget.initialTitle ?? '');
    _descController.text = widget.initialDescription ?? '';
    _isOpenToAll = widget.initialIsOpenPool;
  }

  @override
  void dispose() {
    _titleController.dispose();
    _descController.dispose();
    super.dispose();
  }

  Future<DateTime?> _pickDateTime({required DateTime initial}) async {
    final now = DateTime.now();
    final pickedDate = await showDatePicker(
      context: context,
      initialDate: initial.isBefore(now) ? now : initial,
      firstDate: DateTime(now.year, now.month, now.day),
      lastDate: now.add(const Duration(days: 365)),
    );
    if (pickedDate == null || !mounted) return null;

    final pickedTime = await showTimePicker(
      context: context,
      initialTime: TimeOfDay.fromDateTime(initial),
    );
    if (pickedTime == null || !mounted) return null;

    return DateTime(
      pickedDate.year,
      pickedDate.month,
      pickedDate.day,
      pickedTime.hour,
      pickedTime.minute,
    );
  }

  Future<void> _pickDueDate() async {
    final result = await _pickDateTime(
      initial: _dueDate ?? DateTime.now().add(const Duration(hours: 4)),
    );
    if (result != null && mounted) {
      setState(() => _dueDate = result);
    }
  }

  Future<void> _pickAlarmTime() async {
    final result = await _pickDateTime(
      initial: _alarmTime ?? DateTime.now().add(const Duration(minutes: 10)),
    );
    if (result != null && mounted) {
      setState(() => _alarmTime = result);
    }
  }

  String _formatDateTimeParam(DateTime dt) {
    return '${dt.year}-${dt.month.toString().padLeft(2, '0')}-${dt.day.toString().padLeft(2, '0')} '
        '${dt.hour.toString().padLeft(2, '0')}:${dt.minute.toString().padLeft(2, '0')}';
  }

  Future<void> _submit() async {
    if (!_formKey.currentState!.validate()) return;

    setState(() => _isSubmitting = true);
    try {
      final dueDateStr = _dueDate?.toUtc().toIso8601String();
      final alarmTimeStr = (_hasAlarm && _alarmTime != null) ? _alarmTime!.toUtc().toIso8601String() : null;

      final task = await widget.tasksService.createTask(
        title: _titleController.text.trim(),
        description: _descController.text.trim(),
        sourceMessageId: widget.sourceMessageId,
        destinationChannelId: widget.destinationChannelId,
        priority: _priority,
        isOpenToAll: _isOpenToAll,
        assignToMe: !_isOpenToAll,
        hasAlarm: _hasAlarm,
        alarmTime: alarmTimeStr,
        dueDate: dueDateStr,
      );

      if (!mounted) return;
      if(task==null) AppSnackbar.showInfo(context,'Task saved on device. Check pending changes.');
      Navigator.of(context).pop(task);
    } catch (e) {
      if (!mounted) return;
      AppSnackbar.showError(context, e);
    } finally {
      if (mounted) {
        setState(() => _isSubmitting = false);
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    return SingleChildScrollView(
      padding: const EdgeInsets.fromLTRB(20, 16, 20, 24),
      child: Form(
        key: _formKey,
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            // Handle bar
            Center(
              child: Container(
                width: 44,
                height: 4,
                decoration: BoxDecoration(
                  color: Colors.grey.shade300,
                  borderRadius: BorderRadius.circular(2),
                ),
              ),
            ),
            const SizedBox(height: 14),

            // Header
            Row(
              children: [
                Container(
                  padding: const EdgeInsets.all(8),
                  decoration: BoxDecoration(
                    color: AppColors.primary.withValues(alpha: 0.1),
                    borderRadius: BorderRadius.circular(10),
                  ),
                  child: const Icon(Icons.add_task_rounded, color: AppColors.primary, size: 22),
                ),
                const SizedBox(width: 12),
                const Text(
                  'Create New Directive / Task',
                  style: TextStyle(
                    fontSize: 17,
                    fontWeight: FontWeight.w700,
                    color: AppColors.ink900,
                  ),
                ),
              ],
            ),
            const SizedBox(height: 18),

            // Title
            TextFormField(
              controller: _titleController,
              autofocus: true,
              textCapitalization: TextCapitalization.sentences,
              decoration: InputDecoration(
                labelText: 'Task Title *',
                hintText: 'e.g. Inspect power IC or check display cable',
                prefixIcon: const Icon(Icons.title_rounded),
                border: OutlineInputBorder(borderRadius: BorderRadius.circular(12)),
              ),
              validator: (v) {
                if (v == null || v.trim().isEmpty) {
                  return 'Task title is required.';
                }
                return null;
              },
            ),
            const SizedBox(height: 14),

            // Description
            TextFormField(
              controller: _descController,
              maxLines: 3,
              textCapitalization: TextCapitalization.sentences,
              decoration: InputDecoration(
                labelText: 'Description (optional)',
                hintText: 'Details, steps, notes for assignee...',
                prefixIcon: const Icon(Icons.notes_rounded),
                alignLabelWithHint: true,
                border: OutlineInputBorder(borderRadius: BorderRadius.circular(12)),
              ),
            ),
            const SizedBox(height: 16),

            // Priority Selector
            const Text(
              'Priority',
              style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: AppColors.ink700),
            ),
            const SizedBox(height: 8),
            Row(
              children: [
                _priorityChoice('low', 'Low', Colors.blue.shade600),
                const SizedBox(width: 8),
                _priorityChoice('medium', 'Medium', Colors.amber.shade700),
                const SizedBox(width: 8),
                _priorityChoice('high', 'High', Colors.orange.shade700),
                const SizedBox(width: 8),
                _priorityChoice('urgent', 'Urgent', Colors.red.shade600),
              ],
            ),
            const SizedBox(height: 16),

            // Open Pool Toggle
            SwitchListTile(
              contentPadding: EdgeInsets.zero,
              title: const Text('Open Pool', style: TextStyle(fontWeight: FontWeight.w600, fontSize: 14)),
              subtitle: Text(
                _isOpenToAll
                    ? 'Anyone in team can claim this task'
                    : 'Personal / Direct directive',
                style: TextStyle(fontSize: 12, color: Colors.grey.shade600),
              ),
              value: _isOpenToAll,
              activeThumbColor: const Color(0xFF0891B2),
              onChanged: (val) => setState(() => _isOpenToAll = val),
            ),

            // Alarm Toggle
            SwitchListTile(
              contentPadding: EdgeInsets.zero,
              title: const Text('Alarm Alert Tune', style: TextStyle(fontWeight: FontWeight.w600, fontSize: 14)),
              subtitle: Text(
                _hasAlarm
                    ? 'Melodic alarm ring on mobile & web when scheduled or dispatched'
                    : 'Standard silent directive',
                style: TextStyle(fontSize: 12, color: Colors.grey.shade600),
              ),
              value: _hasAlarm,
              activeThumbColor: Colors.red.shade600,
              onChanged: (val) => setState(() {
                _hasAlarm = val;
                if (!val) _alarmTime = null;
              }),
            ),
            if (_hasAlarm) ...[
              const SizedBox(height: 4),
              InkWell(
                onTap: _pickAlarmTime,
                borderRadius: BorderRadius.circular(12),
                child: Container(
                  padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
                  decoration: BoxDecoration(
                    color: Colors.red.shade50.withValues(alpha: 0.45),
                    border: Border.all(color: Colors.red.shade200),
                    borderRadius: BorderRadius.circular(12),
                  ),
                  child: Row(
                    children: [
                      Icon(Icons.alarm_rounded, size: 18, color: Colors.red.shade600),
                      const SizedBox(width: 10),
                      Expanded(
                        child: Text(
                          _alarmTime != null
                              ? 'Alarm Time: ${_formatDateTimeParam(_alarmTime!)}'
                              : 'Schedule Alarm Time (Optional • Immediate if empty)',
                          style: TextStyle(
                            fontSize: 12.5,
                            fontWeight: _alarmTime != null ? FontWeight.w700 : FontWeight.w500,
                            color: _alarmTime != null ? Colors.red.shade900 : Colors.red.shade700,
                          ),
                        ),
                      ),
                      if (_alarmTime != null)
                        IconButton(
                          icon: const Icon(Icons.clear, size: 16),
                          padding: EdgeInsets.zero,
                          constraints: const BoxConstraints(),
                          onPressed: () => setState(() => _alarmTime = null),
                        ),
                    ],
                  ),
                ),
              ),
            ],
            const SizedBox(height: 10),

            Wrap(children:[
              TextButton(onPressed:_dueDate?.subtract(const Duration(minutes:30)).isAfter(DateTime.now())==true?()=>setState((){
                _hasAlarm=true;_alarmTime=_dueDate!.subtract(const Duration(minutes:30));
              }):null,child:const Text('30 min before due')),
              TextButton(onPressed:()=>setState((){
                final now=DateTime.now();_hasAlarm=true;_alarmTime=DateTime(now.year,now.month,now.day+1,9);
              }),child:const Text('Tomorrow 9 AM')),
            ]),
            // Due Date Picker Button
            InkWell(
              onTap: _pickDueDate,
              borderRadius: BorderRadius.circular(12),
              child: Container(
                padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
                decoration: BoxDecoration(
                  border: Border.all(color: Colors.grey.shade300),
                  borderRadius: BorderRadius.circular(12),
                ),
                child: Row(
                  children: [
                    Icon(Icons.calendar_today_rounded, size: 18, color: Colors.grey.shade700),
                    const SizedBox(width: 10),
                    Expanded(
                      child: Text(
                        _dueDate != null
                            ? 'Due: ${_dueDate!.year}-${_dueDate!.month.toString().padLeft(2, '0')}-${_dueDate!.day.toString().padLeft(2, '0')} ${_dueDate!.hour.toString().padLeft(2, '0')}:${_dueDate!.minute.toString().padLeft(2, '0')}'
                            : 'Set Due Date & Time (Optional)',
                        style: TextStyle(
                          fontSize: 13,
                          fontWeight: _dueDate != null ? FontWeight.w600 : FontWeight.normal,
                          color: _dueDate != null ? AppColors.ink900 : Colors.grey.shade600,
                        ),
                      ),
                    ),
                    if (_dueDate != null)
                      IconButton(
                        icon: const Icon(Icons.clear, size: 16),
                        padding: EdgeInsets.zero,
                        constraints: const BoxConstraints(),
                        onPressed: () => setState(() => _dueDate = null),
                      ),
                  ],
                ),
              ),
            ),
            const SizedBox(height: 24),

            // Action Button
            FilledButton.icon(
              onPressed: _isSubmitting ? null : _submit,
              icon: _isSubmitting
                  ? const SizedBox(
                      width: 18,
                      height: 18,
                      child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white),
                    )
                  : const Icon(Icons.check_circle_rounded, size: 20),
              label: Text(
                _isSubmitting ? 'Creating...' : 'Create Directive',
                style: const TextStyle(fontSize: 15, fontWeight: FontWeight.w700),
              ),
              style: FilledButton.styleFrom(
                padding: const EdgeInsets.symmetric(vertical: 15),
                backgroundColor: AppColors.primary,
                shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _priorityChoice(String val, String label, Color color) {
    final isSelected = _priority == val;
    return Expanded(
      child: InkWell(
        onTap: () => setState(() => _priority = val),
        borderRadius: BorderRadius.circular(10),
        child: Container(
          padding: const EdgeInsets.symmetric(vertical: 8),
          alignment: Alignment.center,
          decoration: BoxDecoration(
            color: isSelected ? color : color.withValues(alpha: 0.08),
            borderRadius: BorderRadius.circular(10),
            border: Border.all(color: color, width: isSelected ? 1.5 : 1),
          ),
          child: Text(
            label,
            style: TextStyle(
              fontSize: 12,
              fontWeight: isSelected ? FontWeight.w700 : FontWeight.w600,
              color: isSelected ? Colors.white : color,
            ),
          ),
        ),
      ),
    );
  }
}
