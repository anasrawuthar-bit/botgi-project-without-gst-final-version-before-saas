import 'dart:convert';
import 'dart:io';
import 'package:crypto/crypto.dart';
import 'package:path_provider/path_provider.dart';
import '../utils/app_exceptions.dart';
import 'api_client.dart';
import 'auth_service.dart';
import 'outbox.dart';

/// Recent reads are disposable. They never drive notification or alarm cleanup.
class WorkSnapshot {
  static Future<File> _file(String owner, Uri uri) async {
    final root = await getApplicationSupportDirectory();
    final name = sha256.convert(utf8.encode(uri.toString()));
    return File('${root.path}/snapshots/$owner/$name.json');
  }

  static Future<Json> get(AuthService auth, Uri uri) async {
    final owner = Outbox.account(auth);
    final token = auth.accessToken;
    try {
      final response = await auth.apiClient.get(
        uri,
        headers: auth.authHeaders(),
      );
      final result = ApiClient.safeJsonDecode(response.body);
      if (result.isNotEmpty && auth.accessToken == token) {
        try {
          final file = await _file(owner, uri);
          await file.parent.create(recursive: true);
          final temp = File(
            '${file.path}.${DateTime.now().microsecondsSinceEpoch}',
          );
          await temp.writeAsString(response.body);
          await temp.rename(file.path);
        } on FileSystemException {
          /* A full disk must not hide a valid server response. */
        }
      }
      return result;
    } on AppException catch (error) {
      try {
        final file = await _file(owner, uri);
        if (!error.isNetworkOrTimeout) {
          if ([401, 403, 404].contains(error.statusCode) && await file.exists()) {
            await file.delete();
          }
        } else if (auth.accessToken == token &&
            await file.exists() &&
            DateTime.now().difference(await file.lastModified()) <
                const Duration(days: 7)) {
          final saved = jsonDecode(await file.readAsString()) as Json;
          if (auth.accessToken == token && Outbox.account(auth) == owner) {
            return saved;
          }
        }
      } on FileSystemException {
        /* Keep the original error. */
      }
      rethrow;
    }
  }

  static Future<void> clear(AuthService auth) async {
    if (auth.currentUser?['id'] == null || !auth.isAuthenticated) return;
    final owner = Outbox.account(auth);
    try {
      final root = await getApplicationSupportDirectory();
      final folder = Directory('${root.path}/snapshots/$owner');
      if (await folder.exists()) await folder.delete(recursive: true);
    } on FileSystemException {
      /* Cache is scoped to the signed-in user. */
    }
  }
}
