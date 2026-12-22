import '../services/outbox.dart';
import '../services/work_snapshot.dart';
import 'dart:convert';
import 'package:flutter/material.dart';
import '../config/app_config.dart';
import '../services/auth_service.dart';
import '../models/chat_model.dart';

Future<Map<String, dynamic>> workRequest(
  AuthService auth,
  String path, {
  Map<String, String>? query,
  Map<String, dynamic>? body,
}) async {
  final uri = Uri.parse(
    '${AppConfig.baseUrl}/api/mobile/work/$path/',
  ).replace(queryParameters: query);
  if(body == null && path.startsWith('task/')) return WorkSnapshot.get(auth,uri);
  final response = body == null
      ? await auth.apiClient.get(uri, headers: auth.authHeaders())
      : await auth.apiClient.post(
          uri,
          headers: auth.authHeaders(),
          body: jsonEncode(body),
        );
  return jsonDecode(response.body) as Map<String, dynamic>;
}

class WorkChecklist extends StatefulWidget {
  const WorkChecklist(this.auth, this.id, {super.key});
  final AuthService auth;
  final int id;
  @override
  State<WorkChecklist> createState() => _ChecklistState();
}

class _ChecklistState extends State<WorkChecklist> {
  final input = TextEditingController();
  List items = [];
  List recap = [];
  Map<String,dynamic>? source;
  bool busy = false;
  bool failed = false;
  @override
  void initState() {
    super.initState();
    load();
  }

  @override
  void dispose() {
    input.dispose();
    super.dispose();
  }

  Future<void> load([Map<String, dynamic>? body]) async {
    if (busy) return;
    setState(() => busy = true);
    try {
      final result = body == null
          ? await workRequest(widget.auth,'task/${widget.id}')
          : await Outbox.instance.submit(widget.auth,'work/task/${widget.id}/',body,
              'Task #${widget.id} · checklist',task:widget.id);
      if (!mounted) return;
      if (result == null || result['replayed']==true) {
        if (body?['label'] != null) input.clear();
        ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content:Text('Checklist saved on device. Refresh after sync.')));
        return;
      }
      if (!mounted) return;
      items = result['items'] as List;
      recap = result['recap'] as List? ?? [];
      source = result['source'] as Map<String,dynamic>?;
      if (body?['label'] != null) input.clear();
      failed = false;
    } catch (_) {
      failed = true;
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => Card(
    child: Column(
      children: [
        ListTile(
          title: Text(
            'Checklist · ${items.where((i) => i["done"] == true).length}/${items.length}',
          ),
          trailing: IconButton(
            tooltip: 'Refresh checklist',
            onPressed: busy ? null : () => load(),
            icon: const Icon(Icons.refresh),
          ),
        ),
        if (recap.isNotEmpty) ExpansionTile(title: const Text('Task recap'),children:[
          for(final line in recap)ListTile(title:Text(line)),
        ]),
        if(source!=null) ListTile(
          leading:const Icon(Icons.forum_outlined),
          title:Text('From @${source!["name"]}'),
          subtitle:Text(source!['text'],maxLines:2,overflow:TextOverflow.ellipsis),
          onTap:()=>Navigator.push(context,MaterialPageRoute(builder:(_)=>ChatFinder(widget.auth,source!['channel'],original:source!['id']))),
        ),
        if (busy) const LinearProgressIndicator(),
        if (failed) const Text('Checklist unavailable. Refresh to retry.'),
        for (final i in items)
          CheckboxListTile(
            value: i['done'],
            title: Text(i['label']),
            secondary: IconButton(
              tooltip: 'Remove step',
              onPressed: busy
                  ? null
                  : () => load({'id': i['id'], 'remove': true}),
              icon: const Icon(Icons.close),
            ),
            onChanged: busy ? null : (v) => load({'id': i['id'], 'done': v}),
          ),
        Padding(
          padding: const EdgeInsets.all(12),
          child: TextField(
            controller: input,
            enabled: !busy,
            maxLength: 200,
            decoration: InputDecoration(
              hintText: 'Add a step',
              counterText: '',
              suffixIcon: IconButton(
                icon: const Icon(Icons.add),
                onPressed: () {
                  if (input.text.trim().isNotEmpty) {
                    load({'label': input.text.trim()});
                  }
                },
              ),
            ),
            onSubmitted: (v) {
              if (v.trim().isNotEmpty) load({'label': v.trim()});
            },
          ),
        ),
      ],
    ),
  );
}

class ChatFinder extends StatefulWidget {
  const ChatFinder(this.auth, this.channel, {super.key, this.original});
  final AuthService auth;
  final int channel;
  final int? original;
  @override
  State<ChatFinder> createState() => _FinderState();
}

class _FinderState extends State<ChatFinder> {
  String mode = 'search', query = '';
  late Future<Map<String, dynamic>> result;
  @override
  void initState() {
    super.initState();
    if (widget.original != null) mode = 'original';
    result = find();
  }

  Future<Map<String, dynamic>> find() => workRequest(
    widget.auth,
    'chat/${widget.channel}',
    query: {'mode': mode, 'q': query, 'id': '${widget.original}'},
  );
  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: Text(mode == 'original' ? 'Original message' : 'Find messages'),
    ),
    body: Column(
      children: [
        if (mode != 'original') ...[
          SingleChildScrollView(
            scrollDirection: Axis.horizontal,
            child: SegmentedButton<String>(
              segments: const [
                ButtonSegment(value: 'search', label: Text('Search')),
                ButtonSegment(value: 'saved', label: Text('Saved')),
                ButtonSegment(value: 'mentions', label: Text('Mentions')),
                ButtonSegment(value: 'summary', label: Text('Recap')),
              ],
              selected: {mode},
              onSelectionChanged: (s) => setState(() {
                mode = s.first;
                result = find();
              }),
            ),
          ),
          if (mode == 'summary')
            const Text('Highlights from the last 100 text messages'),
          if (mode == 'search')
            Padding(
              padding: const EdgeInsets.all(12),
              child: TextField(
                textInputAction: TextInputAction.search,
                decoration: const InputDecoration(
                  hintText: 'Message, file or task code',
                  prefixIcon: Icon(Icons.search),
                ),
                onSubmitted: (v) => setState(() {
                  query = v;
                  result = find();
                }),
              ),
            ),
        ],
        Expanded(
          child: FutureBuilder<Map<String, dynamic>>(
            future: result,
            builder: (context, s) {
              if (s.hasError) {
                return Center(
                  child: TextButton(
                    onPressed: () => setState(() => result = find()),
                    child: const Text('Could not load. Retry'),
                  ),
                );
              }
              if (s.connectionState != ConnectionState.done) {
                return const Center(child: CircularProgressIndicator());
              }
              final rows = (s.data!['messages'] as List)
                  .cast<Map<String, dynamic>>()
                  .map(ChatMessageModel.fromJson)
                  .toList();
              if (rows.isEmpty) {
                return const Center(child: Text('No matching messages'));
              }
              return ListView(
                children: [
                  for (final m in rows)
                    ListTile(
                      title: Text('${m.senderName} · ${m.createdAtTime}'),
                      subtitle: Text(
                        m.textContent.isEmpty
                            ? m.media?.fileName ??
                                  m.taskCard?.title ??
                                  'Message'
                            : m.textContent,
                      ),
                      trailing: const Icon(Icons.reply),
                      onTap: () => Navigator.pop(context, m),
                    ),
                ],
              );
            },
          ),
        ),
      ],
    ),
  );
}
