import 'package:flutter/material.dart';
import '../services/outbox.dart';

class PendingChanges extends StatelessWidget {
  const PendingChanges({super.key});
  @override
  Widget build(BuildContext context) {
    final queue = Outbox.instance;
    return ListenableBuilder(
      listenable: queue,
      builder: (context, _) {
        final rows = queue.rows;
        if (rows.isEmpty) return const SizedBox.shrink();
        final errors = rows.where((r) => r['error'] != null).length;
        return TextButton.icon(
          icon: Icon(
            errors > 0 ? Icons.warning_amber : Icons.cloud_upload_outlined,
          ),
          label: Text('${rows.length} pending · $errors need review'),
          onPressed: () => showModalBottomSheet(
            context: context,
            showDragHandle: true,
            builder: (context) => SafeArea(
              child: ListenableBuilder(
                listenable: queue,
                builder: (context, _) {
                  if (queue.rows.isEmpty) {
                    return const ListTile(title: Text('All changes synced'));
                  }
                  return ListView(
                    shrinkWrap: true,
                    children: [
                      for (final r in queue.rows)
                        ListTile(
                          title: Text(r['label']),
                          subtitle: Text(
                            r['error'] ??
                                (r['sending'] == true
                                    ? 'Sending…'
                                    : 'Waiting to sync'),
                          ),
                          trailing: r['sending'] == true
                              ? const CircularProgressIndicator()
                              : PopupMenuButton<String>(
                                  itemBuilder: (_) => const [
                                    PopupMenuItem(
                                      value: 'retry',
                                      child: Text('Retry'),
                                    ),
                                    PopupMenuItem(
                                      value: 'discard',
                                      child: Text('Discard'),
                                    ),
                                  ],
                                  onSelected: (action) async {
                                    if (action == 'discard' &&
                                        await showDialog<bool>(
                                              context: context,
                                              builder: (ctx) => AlertDialog(
                                                title: const Text(
                                                  'Discard this change and its local files?',
                                                ),
                                                actions: [
                                                  TextButton(
                                                    onPressed: () =>
                                                        Navigator.pop(
                                                          ctx,
                                                          false,
                                                        ),
                                                    child: const Text('Keep'),
                                                  ),
                                                  TextButton(
                                                    onPressed: () =>
                                                        Navigator.pop(
                                                          ctx,
                                                          true,
                                                        ),
                                                    child: const Text(
                                                      'Discard',
                                                    ),
                                                  ),
                                                ],
                                              ),
                                            ) !=
                                            true) {
                                      return;
                                    }
                                    await queue.change(
                                      r['id'],
                                      discard: action == 'discard',
                                    );
                                  },
                                ),
                        ),
                    ],
                  );
                },
              ),
            ),
          ),
        );
      },
    );
  }
}
