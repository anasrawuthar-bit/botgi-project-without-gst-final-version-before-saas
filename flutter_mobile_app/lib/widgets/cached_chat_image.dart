import 'dart:async';
import 'dart:convert';
import 'package:crypto/crypto.dart';
import 'dart:io';
import 'dart:ui';

import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import 'package:path_provider/path_provider.dart';

/// Disk-cached network image widget with optional WhatsApp-style
/// blurred-thumbnail preview and streamed download progress.
class CachedChatImage extends StatefulWidget {
  final String imageUrl;
  final String thumbUrl;
  final int fileSizeBytes;
  final String fileSizeLabel;
  final bool autoDownload;
  final Map<String, String>? httpHeaders;
  final double? height;
  final double? width;
  final BoxFit fit;
  final int? cacheWidth;
  final VoidCallback? onTapImage;
  final Widget Function(BuildContext context)? placeholder;
  final Widget Function(BuildContext context)? errorWidget;

  const CachedChatImage({
    super.key,
    required this.imageUrl,
    this.thumbUrl = '',
    this.fileSizeBytes = 0,
    this.fileSizeLabel = '',
    this.autoDownload = true,
    this.httpHeaders,
    this.height,
    this.width,
    this.fit = BoxFit.cover,
    this.cacheWidth,
    this.onTapImage,
    this.placeholder,
    this.errorWidget,
  });

  @override
  State<CachedChatImage> createState() => _CachedChatImageState();
}

class _CachedChatImageState extends State<CachedChatImage> {
  static final Map<String, Future<File?>> _inFlight = {};

  File? _fullFile;
  File? _thumbFile;
  bool _loading = true;
  bool _isDownloading = false;
  bool _hasError = false;
  int _receivedBytes = 0;
  int _totalBytes = 0;

  @override
  void initState() {
    super.initState();
    _initImageState();
  }

  @override
  void didUpdateWidget(covariant CachedChatImage oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (jsonEncode(oldWidget.httpHeaders) != jsonEncode(widget.httpHeaders) ||
        oldWidget.imageUrl != widget.imageUrl ||
        oldWidget.thumbUrl != widget.thumbUrl ||
        oldWidget.autoDownload != widget.autoDownload) {
      _initImageState();
    }
  }

  String _cacheKey(String url) {
    final scope = jsonEncode([url, widget.httpHeaders]);
    return 'chatimg_${sha256.convert(utf8.encode(scope))}.img';
  }

  Future<File> _cacheFileFor(String url) async {
    final dir = await getTemporaryDirectory();
    final cacheDir = Directory('${dir.path}/chat_img_cache');
    if (!await cacheDir.exists()) {
      await cacheDir.create(recursive: true);
    }
    return File('${cacheDir.path}/${_cacheKey(url)}');
  }

  Future<File?> _getOrDownloadSimple(String url) {
    final key = _cacheKey(url);
    final existing = _inFlight[key];
    if (existing != null) return existing;

    final future = () async {
      try {
        final file = await _cacheFileFor(url);
        if (await file.exists() && await file.length() > 0) {
          return file;
        }
        final res = await http
            .get(Uri.parse(url), headers: widget.httpHeaders)
            .timeout(const Duration(seconds: 25));
        if (res.statusCode >= 200 && res.statusCode < 300 && res.bodyBytes.isNotEmpty) {
          await file.writeAsBytes(res.bodyBytes, flush: true);
          return file;
        }
        return null;
      } catch (_) {
        return null;
      } finally {
        _inFlight.remove(key);
      }
    }();

    _inFlight[key] = future;
    return future;
  }

  Future<void> _initImageState() async {
    final fullUrl = widget.imageUrl.trim();
    if (fullUrl.isEmpty) {
      if (mounted) {
        setState(() {
          _fullFile = null;
          _thumbFile = null;
          _loading = false;
          _hasError = true;
        });
      }
      return;
    }

    // 1. Check if full image is already cached on disk
    final targetFull = await _cacheFileFor(fullUrl);
    if (await targetFull.exists() && await targetFull.length() > 0) {
      if (!mounted || widget.imageUrl.trim() != fullUrl) return;
      setState(() {
        _fullFile = targetFull;
        _loading = false;
        _isDownloading = false;
        _hasError = false;
      });
      return;
    }

    // 2. If autoDownload is enabled, stream full image immediately
    if (widget.autoDownload) {
      await _startStreamedDownload();
      return;
    }

    // 3. Otherwise, load lightweight thumbnail (to display blurred + download pill)
    final tUrl = widget.thumbUrl.trim();
    File? thumb;
    if (tUrl.isNotEmpty) {
      thumb = await _getOrDownloadSimple(tUrl);
    }
    if (!mounted || widget.imageUrl.trim() != fullUrl) return;
    setState(() {
      _thumbFile = thumb;
      _fullFile = null;
      _loading = false;
      _hasError = false;
    });
  }

  Future<void> _startStreamedDownload() async {
    final fullUrl = widget.imageUrl.trim();
    if (fullUrl.isEmpty || _isDownloading) return;

    setState(() {
      _isDownloading = true;
      _loading = false;
      _hasError = false;
      _receivedBytes = 0;
      _totalBytes = widget.fileSizeBytes;
    });

    final client = http.Client();
    IOSink? sink;
    File? partFile;
    try {
      final targetFile = await _cacheFileFor(fullUrl);
      if (await targetFile.exists() && await targetFile.length() > 0) {
        if (!mounted) return;
        setState(() {
          _fullFile = targetFile;
          _isDownloading = false;
        });
        return;
      }

      final req = http.Request('GET', Uri.parse(fullUrl));
      if (widget.httpHeaders != null) {
        req.headers.addAll(widget.httpHeaders!);
      }
      final streamed = await client.send(req).timeout(const Duration(seconds: 45));
      if (streamed.statusCode < 200 || streamed.statusCode >= 300) {
        throw HttpException('HTTP ${streamed.statusCode}');
      }

      final contentLen = streamed.contentLength ?? 0;
      if (mounted && contentLen > 0) {
        setState(() => _totalBytes = contentLen);
      }

      partFile = File('${targetFile.path}.part');
      sink = partFile.openWrite();
      int received = 0;
      int lastUiUpdateMs = 0;

      await for (final chunk in streamed.stream) {
        sink.add(chunk);
        received += chunk.length;
        final nowMs = DateTime.now().millisecondsSinceEpoch;
        if (mounted && (nowMs - lastUiUpdateMs >= 80 || (_totalBytes > 0 && received >= _totalBytes))) {
          lastUiUpdateMs = nowMs;
          setState(() => _receivedBytes = received);
        }
      }

      await sink.flush();
      await sink.close();
      sink = null;

      if (received > 0) {
        await partFile.rename(targetFile.path);
        if (!mounted) return;
        setState(() {
          _fullFile = targetFile;
          _isDownloading = false;
          _hasError = false;
        });
      } else {
        throw const FormatException('Empty image');
      }
    } catch (_) {
      try {
        await sink?.close();
        if (partFile != null && await partFile.exists()) {
          await partFile.delete();
        }
      } catch (_) {}
      if (!mounted) return;
      setState(() {
        _isDownloading = false;
        _hasError = _thumbFile == null;
      });
    } finally {
      client.close();
    }
  }

  String _formatBytes(int bytes) {
    if (bytes <= 0) return '';
    if (bytes < 1024) return '$bytes B';
    if (bytes < 1024 * 1024) return '${(bytes / 1024).toStringAsFixed(0)} KB';
    return '${(bytes / (1024 * 1024)).toStringAsFixed(1)} MB';
  }

  @override
  Widget build(BuildContext context) {
    // Full image cached & ready -> sharp display, tap opens preview
    if (_fullFile != null) {
      final imgWidget = Image.file(
        _fullFile!,
        height: widget.height,
        width: widget.width,
        fit: widget.fit,
        cacheWidth: widget.cacheWidth,
        frameBuilder: (context, child, frame, wasSynchronouslyLoaded) {
          if (wasSynchronouslyLoaded) return child;
          return AnimatedOpacity(
            opacity: frame == null ? 0 : 1,
            duration: const Duration(milliseconds: 180),
            curve: Curves.easeOut,
            child: child,
          );
        },
        errorBuilder: (context, _, _) =>
            widget.errorWidget?.call(context) ??
            SizedBox(
              height: widget.height,
              width: widget.width,
              child: const Center(child: Icon(Icons.broken_image_rounded, color: Colors.grey)),
            ),
      );
      if (widget.onTapImage != null) {
        return GestureDetector(onTap: widget.onTapImage, child: imgWidget);
      }
      return imgWidget;
    }

    if (_loading && _thumbFile == null) {
      return widget.placeholder?.call(context) ??
          SizedBox(
            height: widget.height,
            width: widget.width,
            child: const Center(child: CircularProgressIndicator(strokeWidth: 2)),
          );
    }

    if (_hasError && _thumbFile == null) {
      return widget.errorWidget?.call(context) ??
          SizedBox(
            height: widget.height,
            width: widget.width,
            child: const Center(child: Icon(Icons.broken_image_rounded, color: Colors.grey)),
          );
    }

    // WhatsApp-style blurred thumbnail + Download / Live Progress overlay
    final total = _totalBytes > 0 ? _totalBytes : widget.fileSizeBytes;
    final progress = (total > 0 && _receivedBytes > 0)
        ? (_receivedBytes / total).clamp(0.0, 1.0)
        : null;
    final sizeText = widget.fileSizeLabel.isNotEmpty
        ? widget.fileSizeLabel
        : _formatBytes(total);

    final progressText = _isDownloading
        ? (total > 0
            ? '${_formatBytes(_receivedBytes)} / ${_formatBytes(total)} (${((progress ?? 0) * 100).toInt()}%)'
            : _formatBytes(_receivedBytes))
        : (sizeText.isNotEmpty ? sizeText : 'Download');

    return SizedBox(
      height: widget.height ?? 165,
      width: widget.width ?? double.infinity,
      child: Stack(
        fit: StackFit.expand,
        children: [
          if (_thumbFile != null)
            ImageFiltered(
              imageFilter: ImageFilter.blur(sigmaX: 11, sigmaY: 11),
              child: Image.file(
                _thumbFile!,
                fit: BoxFit.cover,
                cacheWidth: 320,
              ),
            )
          else
            Container(color: Colors.grey.shade300),
          Container(color: Colors.black.withAlpha(55)),
          Center(
            child: Material(
              color: Colors.black.withAlpha(155),
              borderRadius: BorderRadius.circular(24),
              child: InkWell(
                onTap: _isDownloading ? null : _startStreamedDownload,
                borderRadius: BorderRadius.circular(24),
                child: Padding(
                  padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 9),
                  child: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      if (_isDownloading)
                        SizedBox(
                          width: 20,
                          height: 20,
                          child: CircularProgressIndicator(
                            value: progress,
                            strokeWidth: 2.4,
                            color: Colors.white,
                            backgroundColor: Colors.white24,
                          ),
                        )
                      else
                        const Icon(Icons.download_rounded, color: Colors.white, size: 20),
                      const SizedBox(width: 8),
                      Text(
                        progressText,
                        style: const TextStyle(
                          color: Colors.white,
                          fontSize: 12.5,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                    ],
                  ),
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }
}
