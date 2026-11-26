import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:http/http.dart' as http;
import 'package:path_provider/path_provider.dart';

import '../config/app_config.dart';
import '../theme/app_colors.dart';
import '../utils/app_exceptions.dart';
import '../widgets/app_snackbar.dart';

class AppUpdateService extends ChangeNotifier {
  AppUpdateService._internal();
  static final AppUpdateService instance = AppUpdateService._internal();

  static const int currentVersionCode = 23;
  static const String currentVersionName = '1.0.22';
  static const MethodChannel _channel = MethodChannel('com.corezyn.zyndesk/app_installer');

  bool _isChecking = false;
  bool _isDownloading = false;
  double _downloadProgress = 0.0;
  bool _updateReady = false;
  String? _latestVersionName;
  int? _latestVersionCode;
  String? _releaseNotes;
  String? _downloadUrl;
  String? _downloadedApkPath;
  String? _errorMessage;

  bool get isChecking => _isChecking;
  bool get isDownloading => _isDownloading;
  double get downloadProgress => _downloadProgress;
  bool get updateReady => _updateReady;
  String? get latestVersionName => _latestVersionName;
  int? get latestVersionCode => _latestVersionCode;
  String? get releaseNotes => _releaseNotes;
  String? get downloadUrl => _downloadUrl;
  String? get downloadedApkPath => _downloadedApkPath;
  String? get errorMessage => _errorMessage;

  /// Check for newer app releases from the server
  Future<void> checkForUpdate({bool silent = true, BuildContext? context}) async {
    if (_isChecking || _isDownloading) return;

    _isChecking = true;
    _errorMessage = null;
    notifyListeners();

    try {
      final uri = Uri.parse('${AppConfig.baseUrl}/api/app-release/');
      final response = await http.get(uri).timeout(const Duration(seconds: 12));

      if (response.statusCode != 200) {
        _isChecking = false;
        _errorMessage = 'Server returned status ${response.statusCode}';
        notifyListeners();
        if (!silent && context != null && context.mounted) {
          _showSnackBar(context, 'Unable to check for updates right now (Status ${response.statusCode}).');
        }
        return;
      }

      final data = jsonDecode(response.body) as Map<String, dynamic>;
      final techApp = data['technician_app'] as Map<String, dynamic>?;

      if (techApp == null) {
        _isChecking = false;
        notifyListeners();
        if (!silent && context != null && context.mounted) {
          _showSnackBar(context, 'No active mobile release configured on server.');
        }
        return;
      }

      final remoteCode = techApp['version_code'] as int? ?? 0;
      final remoteName = techApp['version_name']?.toString() ?? 'Unknown';
      final remoteUrl = techApp['download_url']?.toString() ?? '';
      final notes = techApp['release_notes']?.toString() ?? '';

      _latestVersionCode = remoteCode;
      _latestVersionName = remoteName;
      _releaseNotes = notes;
      _downloadUrl = remoteUrl;

      if (remoteCode > currentVersionCode) {
        // Update available! Check if already downloaded
        final tempDir = await getTemporaryDirectory();
        final targetFile = File('${tempDir.path}/zyndesk_v$remoteCode.apk');

        if (await targetFile.exists() && (await targetFile.length()) > 5 * 1024 * 1024) {
          _isChecking = false;
          _updateReady = true;
          _downloadedApkPath = targetFile.path;
          notifyListeners();

          if (context != null && context.mounted) {
            showUpdatePrompt(context);
          }
          return;
        }

        // Start background silent download
        _isChecking = false;
        notifyListeners();
        await startBackgroundDownload(
          remoteUrl,
          targetFile,
          onComplete: () {
            if (context != null && context.mounted) {
              showUpdatePrompt(context);
            }
          },
        );
      } else {
        _isChecking = false;
        _updateReady = false;
        notifyListeners();
        if (!silent && context != null && context.mounted) {
          _showSnackBar(context, 'You are already using the latest version (v$currentVersionName).');
        }
      }
    } catch (e) {
      _isChecking = false;
      _errorMessage = AppException.getDisplayMessage(e);
      notifyListeners();
      if (!silent && context != null && context.mounted) {
        _showSnackBar(context, 'Failed to check for updates: $_errorMessage');
      }
    }
  }

  /// Silently stream and download the APK to cache
  Future<void> startBackgroundDownload(String downloadUrl, File targetFile, {VoidCallback? onComplete}) async {
    if (_isDownloading) return;

    _isDownloading = true;
    _downloadProgress = 0.0;
    _errorMessage = null;
    notifyListeners();

    IOSink? sink;
    File? tempPartFile;
    http.Client? client;

    try {
      final uri = Uri.parse(downloadUrl);
      client = http.Client();
      final request = http.Request('GET', uri);
      final response = await client.send(request);

      if (response.statusCode != 200) {
        throw Exception('Download failed with status ${response.statusCode}');
      }

      final totalBytes = response.contentLength ?? 0;
      int receivedBytes = 0;

      tempPartFile = File('${targetFile.path}.part');
      if (await tempPartFile.exists()) {
        await tempPartFile.delete();
      }

      sink = tempPartFile.openWrite();
      DateTime lastNotifyTime = DateTime.now();

      await for (final chunk in response.stream) {
        sink.add(chunk);
        receivedBytes += chunk.length;

        if (totalBytes > 0) {
          final now = DateTime.now();
          if (now.difference(lastNotifyTime).inMilliseconds >= 300 || receivedBytes >= totalBytes) {
            lastNotifyTime = now;
            _downloadProgress = (receivedBytes / totalBytes).clamp(0.0, 1.0);
            notifyListeners();
          }
        }
      }

      await sink.flush();
      await sink.close();
      sink = null;

      if (await targetFile.exists()) {
        await targetFile.delete();
      }
      await tempPartFile.rename(targetFile.path);

      _isDownloading = false;
      _downloadProgress = 1.0;
      _updateReady = true;
      _downloadedApkPath = targetFile.path;
      notifyListeners();

      onComplete?.call();
    } catch (e) {
      try {
        await sink?.close();
      } catch (_) {}
      if (tempPartFile != null && await tempPartFile.exists()) {
        try {
          await tempPartFile.delete();
        } catch (_) {}
      }

      _isDownloading = false;
      _downloadProgress = 0.0;
      _errorMessage = AppException.getDisplayMessage(e);
      notifyListeners();
    } finally {
      client?.close();
    }
  }

  /// Launch native Android package installer with FileProvider URI
  Future<bool> installApk() async {
    final path = _downloadedApkPath;
    if (path == null || !File(path).existsSync()) {
      return false;
    }

    try {
      final success = await _channel.invokeMethod<bool>('installApk', {'filePath': path});
      return success ?? false;
    } on PlatformException catch (e) {
      debugPrint('Install APK PlatformException: ${e.message}');
      return false;
    } catch (e) {
      debugPrint('Install APK error: $e');
      return false;
    }
  }

  /// Display a floating update banner at bottom of the screen
  void showUpdatePrompt(BuildContext context) {
    if (!context.mounted) return;

    final messenger = ScaffoldMessenger.maybeOf(context);
    if (messenger == null) return;

    messenger.removeCurrentSnackBar();
    messenger.showSnackBar(
      SnackBar(
        duration: const Duration(seconds: 12),
        behavior: SnackBarBehavior.floating,
        backgroundColor: AppColors.ink900,
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
        content: Row(
          children: [
            Container(
              padding: const EdgeInsets.all(8),
              decoration: BoxDecoration(
                color: AppColors.primary.withAlpha(51),
                shape: BoxShape.circle,
              ),
              child: const Icon(Icons.system_update_rounded, color: AppColors.primary, size: 20),
            ),
            const SizedBox(width: 12),
            Expanded(
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    'ZynDesk v${_latestVersionName ?? 'New'} Ready',
                    style: const TextStyle(fontWeight: FontWeight.w700, color: Colors.white, fontSize: 13.5),
                  ),
                  const SizedBox(height: 2),
                  const Text(
                    'Tap INSTALL to update without losing data.',
                    style: TextStyle(color: Colors.white70, fontSize: 11.5),
                  ),
                ],
              ),
            ),
          ],
        ),
        action: SnackBarAction(
          label: 'INSTALL',
          textColor: AppColors.primary,
          onPressed: () {
            installApk();
          },
        ),
      ),
    );
  }

  void _showSnackBar(BuildContext context, String message) {
    if (!context.mounted) return;
    AppSnackbar.showInfo(context, message);
  }
}
