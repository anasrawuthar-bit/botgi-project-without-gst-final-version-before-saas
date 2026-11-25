import 'dart:async';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;

import '../config/app_config.dart';

/// Tracks real-time network & server reachability and notifies listeners
/// when the app goes offline or comes back online.
class ConnectivityService extends ChangeNotifier {
  ConnectivityService._internal();
  static final ConnectivityService instance = ConnectivityService._internal();

  bool _isOnline = true;
  bool _showBackOnlineBanner = false;
  Timer? _probeTimer;
  Timer? _hideBannerTimer;
  bool _probing = false;

  bool get isOnline => _isOnline;
  bool get showBackOnlineBanner => _showBackOnlineBanner;

  /// Optional callback invoked when connection transitions from offline -> online.
  VoidCallback? onReconnected;

  void startMonitoring() {
    _scheduleNextProbe();
  }

  void stopMonitoring() {
    _probeTimer?.cancel();
    _probeTimer = null;
    _hideBannerTimer?.cancel();
    _hideBannerTimer = null;
  }

  void _scheduleNextProbe() {
    _probeTimer?.cancel();
    // Probe faster (5s) when offline so recovery is detected in real time;
    // gentle (20s) when online.
    final interval = Duration(seconds: _isOnline ? 20 : 5);
    _probeTimer = Timer(interval, () async {
      await checkNow();
      _scheduleNextProbe();
    });
  }

  /// Called by ApiClient whenever a server response (non-network-error) is received.
  void reportOnline() {
    if (!_isOnline) {
      _transitionToOnline();
    }
  }

  /// Called by ApiClient whenever a network/timeout/serverOffline error occurs.
  void reportOffline() {
    if (_isOnline) {
      _isOnline = false;
      _showBackOnlineBanner = false;
      _hideBannerTimer?.cancel();
      notifyListeners();
      _scheduleNextProbe();
    }
  }

  void _transitionToOnline() {
    _isOnline = true;
    _showBackOnlineBanner = true;
    notifyListeners();
    onReconnected?.call();
    _scheduleNextProbe();

    _hideBannerTimer?.cancel();
    _hideBannerTimer = Timer(const Duration(seconds: 3), () {
      if (_showBackOnlineBanner) {
        _showBackOnlineBanner = false;
        notifyListeners();
      }
    });
  }

  /// Lightweight reachability check against the configured backend.
  Future<bool> checkNow() async {
    if (_probing) return _isOnline;
    _probing = true;
    try {
      final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/me/');
      final res = await http.get(uri).timeout(const Duration(seconds: 4));
      // Any HTTP response (even 401/403) proves the server & internet are reachable.
      if (res.statusCode > 0) {
        reportOnline();
        return true;
      }
    } on SocketException {
      reportOffline();
    } on TimeoutException {
      reportOffline();
    } catch (_) {
      reportOffline();
    } finally {
      _probing = false;
    }
    return _isOnline;
  }
}
