import 'dart:async';

/// Central real-time silent-sync ticker for all screens so data stays fresh
/// automatically without pull-to-refresh or loading spinners.
class LiveSyncService {
  LiveSyncService._internal();
  static final LiveSyncService instance = LiveSyncService._internal();

  final StreamController<void> _controller = StreamController<void>.broadcast();
  Timer? _timer;

  Stream<void> get onTick => _controller.stream;

  void start({Duration interval = const Duration(seconds: 10)}) {
    _timer?.cancel();
    _timer = Timer.periodic(interval, (_) {
      if (!_controller.isClosed) {
        _controller.add(null);
      }
    });
  }

  void triggerNow() {
    if (!_controller.isClosed) {
      _controller.add(null);
    }
  }

  void stop() {
    _timer?.cancel();
    _timer = null;
  }
}
