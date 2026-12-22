import 'dart:io';
import 'package:flutter/foundation.dart';
import 'package:flutter/widgets.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:workmanager/workmanager.dart';
import '../config/app_config.dart';
import 'auth_service.dart';
import 'notification_service.dart';
import 'outbox.dart';
import 'tasks_service.dart';
import 'token_store.dart';

const _periodic = 'com.corezyn.zyndesk.sync';
const _upload = 'com.corezyn.zyndesk.upload';

@pragma('vm:entry-point')
void runBackgroundSync() {
  Workmanager().executeTask((task, input) async {
    WidgetsFlutterBinding.ensureInitialized();
    final store = TokenStore();
    final auth = AuthService(store);
    final queue = Outbox.instance;
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.reload();
      await AppConfig.initialize();
      if (!await auth.restoreWorkerSession()) return true;
      final token = auth.accessToken;
      final notifications = NotificationService.instance..background = true;
      await queue.attach(auth, drain: false);
      if (!queue.loaded) return false;
      // A newly connected network may need a moment for DNS and routing.
      for (final seconds in [0, 2, 5]) {
        if (seconds > 0) await Future<void>.delayed(Duration(seconds: seconds));
        await prefs.reload();
        if (await store.readToken() != token) return true;
        await queue.flush(reconnected: true);
        if (!queue.rows.any((r) => r['transportFailure'] == true && r['error'] == null)) break;
      }
      await prefs.reload();
      if (await store.readToken() != token) return true;
      if (!queue.loaded) return false;
      final tasks = await TasksService(auth).fetchAlarmSnapshot();
      await prefs.reload();
      if (await store.readToken() != token) return true;
      await notifications.syncScheduledAlarms(tasks);
      return !queue.rows.any((r) => r['error'] == null);
    } catch (e) {
      debugPrint('Background sync deferred: ${e.runtimeType}');
      return false;
    } finally {
      queue.detach();
    }
  });
}

Future<void> initializeBackgroundSync() async {
  if (kIsWeb || !(Platform.isAndroid || Platform.isIOS)) return;
  try {
    final manager = Workmanager();
    await manager.initialize(runBackgroundSync);
    final network = Constraints(networkType: NetworkType.connected);
    if (Platform.isAndroid) {
      Outbox.instance.onQueued = () async {
        try {
          await manager.registerOneOffTask(
            _upload,
            _upload,
            constraints: network,
            existingWorkPolicy: ExistingWorkPolicy.keep,
          );
        } catch (e) {
          debugPrint('Upload registration failed: ${e.runtimeType}');
        }
      };
    }
    await manager.registerPeriodicTask(
      _periodic,
      _periodic,
      frequency: const Duration(minutes: 15),
      constraints: network,
      existingWorkPolicy: ExistingPeriodicWorkPolicy.keep,
    );
  } catch (e) {
    debugPrint('Background registration unavailable: ${e.runtimeType}');
  }
}
