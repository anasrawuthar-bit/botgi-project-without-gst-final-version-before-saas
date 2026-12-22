import 'dart:convert';
import 'dart:io';
import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_mobile_app/services/auth_service.dart';
import 'package:flutter_mobile_app/services/outbox.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

class Session extends Fake implements AuthService {
  Session(this.id);
  final int id;
  @override
  bool get isAuthenticated => true;
  @override
  Map<String, dynamic> get currentUser => {'id': id};
  @override
  Map<String, String> authHeaders() => {'Authorization': 'Bearer fake'};
}

void main() {
  test('offline chat preserves text and send order across a restart', () async {
    final root = await Directory.systemTemp.createTemp('chat-replay');
    final auth = Session(7);
    final sent = <String>[];
    final ids = <String>[];
    var online = false;
    Outbox make() => Outbox(
      directory: () async => root,
      client: () => MockClient((request) async {
        final body = jsonDecode(utf8.decode(request.bodyBytes));
        ids.add(body['client_id'] as String);
        if (!online) return http.Response('{}', 503);
        sent.add(body['text_content'] as String);
        return http.Response('{"ok":true}', 200);
      }),
    );
    final writer = make();
    final reader = make();
    const messages = ['Offline 30 · മലയാളം', 'Second message ✓'];
    try {
      await writer.attach(auth);
      for (final message in messages) {
        await writer.submit(auth, 'chat/4/send/', {'text_content': message}, 'Chat');
      }
      expect(writer.rows, hasLength(2));
      writer.detach();
      online = true;
      await reader.attach(auth, drain: false);
      await reader.change(reader.rows.first['id']);
      expect(sent, messages);
      expect(ids[0], ids[1]);
      expect(ids[2], isNot(ids[0]));
      expect(reader.rows, isEmpty);
    } finally {
      writer.detach();
      reader.detach();
      await root.delete(recursive: true);
    }
  });

  test('reconnection bypasses local network backoff across restart', () async {
    final root = await Directory.systemTemp.createTemp('chat-replay');
    final auth = Session(7);
    final sent = <String>[];
    final ids = <String>[];
    var online = false;
    Outbox make() => Outbox(
      directory: () async => root,
      client: () => MockClient((request) async {
        final body = jsonDecode(utf8.decode(request.bodyBytes));
        ids.add(body['client_id'] as String);
        if (!online) throw const SocketException('offline');
        sent.add(body['text_content'] as String);
        return http.Response('{"ok":true}', 200);
      }),
    );
    final writer = make();
    final reader = make();
    const messages = ['Offline 30 · മലയാളം', 'Second message ✓'];
    try {
      await writer.attach(auth);
      for (final message in messages) {
        await writer.submit(auth, 'chat/4/send/', {'text_content': message}, 'Chat');
      }
      expect(writer.rows, hasLength(2));
      writer.detach();
      online = true;
      await reader.attach(auth, drain: false);
      await reader.flush(reconnected: true);
      expect(sent, messages);
      expect(ids[0], ids[1]);
      expect(ids[2], isNot(ids[0]));
      expect(reader.rows, isEmpty);
    } finally {
      writer.detach();
      reader.detach();
      await root.delete(recursive: true);
    }
  });

  test('alarm push can check queued cancellations without replaying edits', () async {
    final directory = await Directory.systemTemp.createTemp('alarm-queue');
    final auth = Session(7);
    var attempts = 0;
    Outbox box() => Outbox(
      directory: () async => directory,
      client: () => MockClient((request) async {
        attempts++;
        return http.Response('{}', 503);
      }),
    );
    final writer = box();
    final reader = box();
    try {
      await writer.attach(auth);
      await writer.submit(auth, 'tasks/3/', {'has_alarm': false}, 'Cancel', task: 3);
      writer.detach();
      final before = attempts;
      await reader.attach(auth, drain: false);
      expect(reader.loaded, isTrue);
      expect(reader.suppresses(3), isTrue);
      expect(reader.suppresses(4), isFalse);
      expect(attempts, before);
    } finally {
      writer.detach();
      reader.detach();
      await directory.delete(recursive: true);
    }
  });

  test(
    'offline upload survives restart and account changes with stable ID',
    () async {
      final root = await Directory.systemTemp.createTemp('outbox');
      final auth = Session(1);
      final ids = <String>[];
      var online = false;
      Outbox make() => Outbox(
        directory: () async => root,
        client: () => MockClient((req) async {
          ids.add(req.headers['X-Sync-Id']!);
          expect(req.body, contains('original bytes'));
          return http.Response('{"ok":true}', online ? 200 : 503);
        }),
      );
      final file = await File(
        '${root.path}/source.txt',
      ).writeAsString('original bytes');
      final first = make();
      await first.attach(auth);
      await first.submit(
        auth,
        'tasks/5/attachments/',
        {},
        'File',
        task: 5,
        filePath: file.path,
        fileField: 'file',
      );
      expect(first.rows.length, 1);
      await file.delete();
      first.detach();
      online = true;
      final next = make();
      await next.attach(Session(2));
      expect(next.rows, isEmpty);
      await next.attach(auth);
      expect(next.rows.length, 1);
      await next.change(next.rows.single['id']);
      expect(ids.length, 2);
      expect(ids.first, ids.last);
      expect(next.rows, isEmpty);
      next.detach();
      await root.delete(recursive: true);
    },
  );

  test(
    'conflict holds later edits for that task and permits other tasks',
    () async {
      final root = await Directory.systemTemp.createTemp('outbox');
      final auth = Session(7);
      final sent = <String>[];
      final box = Outbox(
        directory: () async => root,
        client: () => MockClient((req) async {
          sent.add(req.url.path);
          return http.Response(
            '{"ok":true}',
            req.url.path.contains('/1/') ? 409 : 200,
          );
        }),
      );
      await box.attach(auth);
      for (final id in [1, 1, 2]) {
        await box.submit(
          auth,
          'tasks/$id/status/',
          {'status': 'done'},
          'Done',
          task: id,
          revision: '1',
        );
      }
      expect(sent.length, 2);
      expect(box.rows.length, 2);
      expect(box.rows.first['error'], contains('changed'));
      box.detach();
      await root.delete(recursive: true);
    },
  );
}
