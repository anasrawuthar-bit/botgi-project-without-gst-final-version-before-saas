import 'package:flutter/material.dart';
import '../services/outbox.dart';

class QueuedChatBubble extends StatelessWidget {
  const QueuedChatBubble({super.key, required this.row, required this.retry});
  final Json row;
  final VoidCallback retry;

  @override
  Widget build(BuildContext context) {
    final data = row['data'] as Json;
    final text = data['text_content'] as String? ?? '';
    final file = row['filename'] as String?;
    final failed = row['error'] != null;
    final stamp = row['queuedAt'] as int?;
    final time = stamp == null
        ? ''
        : TimeOfDay.fromDateTime(
            DateTime.fromMillisecondsSinceEpoch(stamp),
          ).format(context);
    return Align(
      alignment: Alignment.centerRight,
      child: Container(
        margin: const EdgeInsets.symmetric(vertical: 4),
        constraints: BoxConstraints(
          maxWidth: MediaQuery.sizeOf(context).width * .66,
        ),
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
        decoration: const BoxDecoration(
          color: Color(0xFF0F172A),
          borderRadius: BorderRadius.only(
            topLeft: Radius.circular(16),
            topRight: Radius.circular(16),
            bottomLeft: Radius.circular(16),
            bottomRight: Radius.circular(4),
          ),
        ),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.end,
          children: [
            if (file != null)
              Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  const Icon(
                    Icons.attach_file,
                    color: Colors.white70,
                    size: 16,
                  ),
                  Flexible(
                    child: Text(
                      file,
                      style: const TextStyle(color: Colors.white),
                    ),
                  ),
                ],
              ),
            if (text.isNotEmpty)
              Text(
                text,
                style: const TextStyle(
                  color: Colors.white,
                  fontSize: 15,
                  height: 1.4,
                ),
              ),
            const SizedBox(height: 4),
            if (failed)
              TextButton.icon(
                onPressed: retry,
                icon: const Icon(Icons.refresh, size: 16),
                style: TextButton.styleFrom(
                  foregroundColor: Colors.orange.shade200,
                ),
                label: const Text('Retry'),
              )
            else
              Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Flexible(
                    child: Text(
                      time,
                      style: const TextStyle(
                        fontSize: 10,
                        color: Colors.white70,
                      ),
                    ),
                  ),
                  const SizedBox(width: 4),
                  const Tooltip(
                    message: 'Waiting to send',
                    child: Icon(
                      Icons.schedule_rounded,
                      size: 14,
                      color: Colors.white70,
                    ),
                  ),
                ],
              ),
          ],
        ),
      ),
    );
  }
}
