import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';
import 'package:crypto/crypto.dart';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import 'package:path_provider/path_provider.dart';
import '../config/app_config.dart';
import 'auth_service.dart';
import 'chat_service.dart';

typedef Json = Map<String, dynamic>;

class Outbox extends ChangeNotifier {
  Outbox({
    Future<Directory> Function()? directory,
    http.Client Function()? client,
  }) : _directory = directory ?? getApplicationSupportDirectory,
       _client = client ?? http.Client.new;
  final Future<Directory> Function() _directory;
  final http.Client Function() _client;
  static final instance = Outbox();
  final _random = Random.secure();
  AuthService? _auth;
  String _account = '';
  String get owner => _account;
  int _session = 0;
  Timer? _timer;
  Future<void> _tail = Future.value();
  bool _running = false;
  bool _loaded = false;
  Future<void> Function()? onQueued;
  bool get loaded => _loaded;

  // Separate Flutter engines have independent memory. Serialize disk mutations
  // and merge the latest manifest before committing a foreground or worker edit.
  Future<T> _locked<T>(Future<T> Function() action) async {
    final epoch = _session;
    if (_account.isEmpty) throw StateError('No active account');
    final dir = await _dir(_account);
    final lock = File('${dir.path}/queue.lock');
    for (var attempt = 0; ; attempt++) {
      try {
        await lock.create(exclusive: true);
        break;
      } on FileSystemException {
        if (attempt >= 100) rethrow;
        if (await lock.exists() &&
            DateTime.now().difference(await lock.lastModified()) >
                const Duration(minutes: 2)) {
          try {
            await lock.delete();
          } on FileSystemException {
            /* Another worker recovered it. */
          }
        }
        await Future<void>.delayed(const Duration(milliseconds: 30));
      }
    }
    try {
      if (epoch != _session) throw StateError('Session changed');
      if (_loaded) {
        final file = File('${dir.path}/queue.json');
        final disk = await file.exists()
            ? (jsonDecode(await file.readAsString()) as List).cast<Json>()
            : <Json>[];
        if (epoch != _session) throw StateError('Session changed');
        final current = {for (final r in _rows) r['id']: r};
        _rows.clear();
        for (final saved in disk) {
          final row = current[saved['id']];
          if (row == null) {
            _rows.add(saved);
            continue;
          }
          if (row['sending'] != true) {
            row
              ..clear()
              ..addAll(saved);
          }
          _rows.add(row);
        }
      }
      return await action();
    } finally {
      await lock.delete();
    }
  }

  final List<Json> _rows = [];
  List<Json> get rows => List.unmodifiable(_rows);
  final chatSent = StreamController<(String, Json)>.broadcast(sync: true);
  final delivered = StreamController<String>.broadcast();
  final _progress = <String, void Function(double)>{};
  final _responses = <String, Json>{};

  Future<T> _serial<T>(Future<T> Function() action) {
    final result = _tail.then((_) => _locked(action));
    _tail = result.then<void>(
      (_) {},
      onError: (Object e) {
        debugPrint('Sync storage: ${e.runtimeType}');
      },
    );
    return result;
  }

  static String account(AuthService auth) {
    final id = auth.currentUser?['id'];
    if (id == null || !auth.isAuthenticated) {
      throw StateError('Sign in to sync');
    }
    return sha256
        .convert(
          utf8.encode(
            '${AppConfig.baseUrl}|$id|${auth.currentUser?['workspace_id']}',
          ),
        )
        .toString();
  }

  Future<Directory> _dir(String owner) async {
    final root = await _directory();
    return Directory('${root.path}/pending/$owner').create(recursive: true);
  }

  Future<void> _save(Directory dir, List<Json> rows) async {
    final temp = File('${dir.path}/queue.tmp');
    await temp.writeAsString(
      jsonEncode([for (final row in rows) Map.of(row)..remove('sending')]),
      flush: true,
    );
    await temp.rename('${dir.path}/queue.json');
  }

  Future<void> attach(AuthService auth, {bool drain = true}) async {
    detach();
    _auth = auth;
    _account = account(auth);
    final epoch = _session;
    _serial(() async {
      if (epoch != _session) return;
      final dir = await _dir(_account);
      final file = File('${dir.path}/queue.json');
      final saved = await file.exists()
          ? (jsonDecode(await file.readAsString()) as List).cast<Json>()
          : <Json>[];
      if (epoch != _session) return;
      for (final row in saved) {
        row.remove('sending');
      }
      _rows.addAll(saved);
      _loaded = true;
      notifyListeners();
    });
    if (!drain) return _tail;
    _timer = Timer.periodic(const Duration(seconds: 15), (_) => flush());
    await flush();
  }

  void detach() {
    _session++;
    _timer?.cancel();
    _auth = null;
    _account = '';
    _loaded = false;
    _rows.clear();
    _progress.clear();
    _responses.clear();
  }

  bool suppresses(int id) => _rows.any(
    (r) =>
        r['task'] == id &&
        r['error'] == null &&
        (['done', 'cancelled'].contains(r['data']['status']) ||
            r['data']['has_alarm'] != null),
  );

  Future<Json?> submit(
    AuthService auth,
    String path,
    Json data,
    String label, {
    void Function()? onSaved,
    String? filePath,
    String? fileField,
    int? task,
    String? revision,
    void Function(double)? progress,
  }) async {
    final owner = account(auth);
    if (owner != _account || auth != _auth) throw StateError('Session changed');
    final epoch = _session;
    final id = List.generate(
      16,
      (_) => _random.nextInt(256).toRadixString(16).padLeft(2, '0'),
    ).join();
    final row = <String, dynamic>{
      'id': id,
      'path': path,
      'queuedAt': DateTime.now().millisecondsSinceEpoch,
      'label': label,
      'data': {...data, if (path.startsWith('chat/')) 'client_id': id},
      'task': task,
      'stream': path == 'tasks/'
          ? id
          : task == null
          ? path
          : 'task/$task',
      'revision': revision,
    };
    await _serial(() async {
      if (!_loaded || epoch != _session) {
        throw StateError(
          'Could not open saved changes. Reopen the app before retrying.',
        );
      }
      final dir = await _dir(owner);
      if (filePath != null) {
        final source = File(filePath);
        final limit = task == null ? 25 : 10;
        if (await source.length() > limit * 1024 * 1024) {
          throw Exception('File exceeds $limit MB');
        }
        row['filename'] = source.uri.pathSegments.last;
        row['field'] = fileField;
        await source.copy('${dir.path}/$id.bin');
      }
      if (epoch != _session) throw StateError('Session changed');
      await _save(dir, [..._rows, row]);
      if (epoch != _session) return;
      _rows.add(row);
      if (progress != null) _progress[id] = progress;
      notifyListeners();
    });
    if (onQueued != null) unawaited(onQueued!());
    if (epoch == _session) onSaved?.call();
    if (_running || epoch != _session) {
      _progress.remove(id);
      return null;
    }
    await flush(waitFor: id);
    _progress.remove(id);
    return _responses.remove(id);
  }

  Future<void> change(String id, {bool discard = false}) async {
    final epoch = _session;
    await _serial(() async {
      if (epoch != _session) return;
      final dir = await _dir(_account);
      if (epoch != _session) return;
      final row = _rows.where((r) => r['id'] == id).firstOrNull;
      if (row == null || row['sending'] == true) return;
      if (discard) {
        await _save(dir, _rows.where((r) => r != row).toList());
        _rows.remove(row);
        _progress.remove(id);
        await _deleteFile(dir, id);
      } else {
        row.remove('error');
        row.remove('after');
        await _save(dir, _rows);
      }
      notifyListeners();
    });
    await flush();
  }

  Future<void> _deleteFile(Directory dir, String id) async {
    try {
      await File('${dir.path}/$id.bin').delete();
    } on FileSystemException {
      /* No attachment. */
    }
  }

  Future<void> flush({String? waitFor, bool reconnected = false}) async {
    if (_running || _auth == null) return;
    _running = true;
    final epoch = _session;
    final auth = _auth!;
    try {
      await _tail;
      if (!_loaded || epoch != _session) return;
      final dir = await _dir(_account);
      await _serial(() async {
        notifyListeners();
      });
      final blocked = <String>{};
      for (final row in List<Json>.of(_rows)) {
        if (epoch != _session ||
            !auth.isAuthenticated ||
            account(auth) != _account) {
          return;
        }
        if (!_rows.contains(row)) continue;
        final stream = row['stream'] as String;
        if (blocked.contains(stream) ||
            row['error'] != null ||
            (!(reconnected && row['transportFailure'] == true) &&
                (row['after'] ?? 0) > DateTime.now().millisecondsSinceEpoch)) {
          blocked.add(stream);
          continue;
        }
        final id = row['id'] as String;
        row['sending'] = true;
        notifyListeners();
        Json? result;
        String? revision;
        final client = _client();
        try {
          final uri = Uri.parse(
            '${AppConfig.baseUrl}/api/mobile/${row["path"]}',
          );
          final data = row['data'] as Json;
          final http.BaseRequest request;
          if (row['filename'] != null) {
            final multipart = ChatUpload(uri, _progress[id]);
            data.forEach((k, v) {
              if (v != null) multipart.fields[k] = v.toString();
            });
            multipart.files.add(
              await http.MultipartFile.fromPath(
                row['field'],
                '${dir.path}/$id.bin',
                filename: row['filename'],
              ),
            );
            request = multipart;
          } else {
            request = http.Request('POST', uri)
              ..headers['Content-Type'] = 'application/json'
              ..body = jsonEncode(data);
          }
          request.followRedirects = false;
          request.headers.addAll({
            'Authorization': auth.authHeaders()['Authorization']!,
            'X-Sync-User': auth.currentUser!['id'].toString(),
            'X-Sync-Id': id,
            if (auth.currentUser!.containsKey('workspace_id'))
              'X-Sync-Workspace':
                  auth.currentUser!['workspace_id']?.toString() ?? 'legacy',
            if ((row['revision'] ?? '') != '')
              'X-Task-Revision': row['revision'],
          });
          if (epoch != _session) return;
          final response = await client
              .send(request)
              .then(http.Response.fromStream)
              .timeout(Duration(seconds: row['filename'] == null ? 20 : 120));
          final code = response.statusCode;
          if (code >= 500 || code == 408 || code == 429 || code == 401) {
            throw HttpException('Retry later: $code');
          }
          if (code >= 200 && code < 300) {
            final body = jsonDecode(utf8.decode(response.bodyBytes)) as Json;
            if (body['ok'] == true || body['items'] is List) {
              result = body;
              revision = response.headers['x-task-revision'];
            }
          }
          if (result == null) {
            row['error'] = code == 409
                ? 'Task changed. Review before discarding.'
                : 'Rejected ($code). Check details or access.';
          }
        } on FileSystemException {
          row['error'] = 'Local file unavailable';
        } catch (error) {
          row['transportFailure'] = error is SocketException ||
              error is http.ClientException || error is TimeoutException;
          final delay = ((row['delay'] ?? 5) * 2).clamp(10, 180);
          row['delay'] = delay;
          row['after'] = DateTime.now().millisecondsSinceEpoch + delay * 1000;
        } finally {
          client.close();
          _progress.remove(id);
        }
        if (epoch != _session) return;
        if (result == null) blocked.add(stream);
        await _serial(() async {
          if (epoch != _session) return;
          row.remove('sending');
          if (!_rows.contains(row)) return;
          if (result != null) {
            if (revision != null && row['revision'] != null) {
              for (final next in _rows) {
                if (next != row &&
                    next['stream'] == stream &&
                    next['revision'] == row['revision']) {
                  next['revision'] = revision;
                }
              }
            }
            await _save(dir, _rows.where((r) => r != row).toList());
            if (epoch != _session) return;
            _rows.remove(row);
            final message = result!['message'];
            if (message is Json && row['path'].startsWith('chat/')) {
              chatSent.add((row['path'] as String, message));
            }
            if (waitFor == id) _responses[id] = result;
            delivered.add(row['path']);
            await _deleteFile(dir, id);
          } else {
            await _save(dir, _rows);
          }
          notifyListeners();
        });
      }
    } catch (e) {
      for (final row in _rows) {
        row.remove('sending');
      }
      debugPrint('Sync deferred: ${e.runtimeType}');
    } finally {
      _running = false;
    }
  }
}
