import 'package:flutter/material.dart';

import '../theme/app_colors.dart';
import '../utils/app_exceptions.dart';

class AppErrorView extends StatelessWidget {
  const AppErrorView({
    super.key,
    this.error,
    this.message,
    this.title,
    this.icon,
    this.onRetry,
    this.isCompact = false,
  });

  final Object? error;
  final String? message;
  final String? title;
  final IconData? icon;
  final VoidCallback? onRetry;
  final bool isCompact;

  @override
  Widget build(BuildContext context) {
    final appException = error is AppException
        ? (error as AppException)
        : (error != null ? AppException.from(error!) : null);

    final resolvedType = (appException != null && appException.type != AppExceptionType.unknown)
        ? appException.type
        : _inferTypeFromMessage(message ?? error?.toString());

    final IconData resolvedIcon = icon ?? _resolveIcon(resolvedType);
    final String resolvedTitle = title ?? _resolveTitle(resolvedType);
    final String resolvedMessage = message ??
        (appException != null
            ? appException.message
            : 'An unexpected error occurred. Please try again.');

    final Color primaryColor = _resolveAccentColor(resolvedType);

    if (isCompact) {
      return Container(
        padding: const EdgeInsets.all(12),
        margin: const EdgeInsets.symmetric(vertical: 8),
        decoration: BoxDecoration(
          color: primaryColor.withAlpha(20),
          borderRadius: BorderRadius.circular(12),
          border: Border.all(color: primaryColor.withAlpha(50)),
        ),
        child: Row(
          children: [
            Icon(resolvedIcon, color: primaryColor, size: 24),
            const SizedBox(width: 12),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                mainAxisSize: MainAxisSize.min,
                children: [
                  Text(
                    resolvedTitle,
                    style: TextStyle(
                      fontWeight: FontWeight.w700,
                      fontSize: 13,
                      color: primaryColor,
                    ),
                  ),
                  const SizedBox(height: 2),
                  Text(
                    resolvedMessage,
                    style: const TextStyle(fontSize: 12, color: AppColors.ink700),
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                  ),
                ],
              ),
            ),
            if (onRetry != null) ...[
              const SizedBox(width: 8),
              IconButton(
                icon: const Icon(Icons.refresh_rounded, size: 20),
                color: primaryColor,
                tooltip: 'Retry',
                onPressed: onRetry,
              ),
            ],
          ],
        ),
      );
    }

    return Center(
      child: SingleChildScrollView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 32),
        child: Column(
          mainAxisAlignment: MainAxisAlignment.center,
          crossAxisAlignment: CrossAxisAlignment.center,
          children: [
            Container(
              width: 72,
              height: 72,
              decoration: BoxDecoration(
                color: primaryColor.withAlpha(22),
                shape: BoxShape.circle,
              ),
              child: Icon(
                resolvedIcon,
                size: 36,
                color: primaryColor,
              ),
            ),
            const SizedBox(height: 16),
            Text(
              resolvedTitle,
              textAlign: TextAlign.center,
              style: const TextStyle(
                fontSize: 17,
                fontWeight: FontWeight.w700,
                color: Color(0xFF0F172A),
                letterSpacing: -0.2,
              ),
            ),
            const SizedBox(height: 8),
            ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 380),
              child: Text(
                resolvedMessage,
                textAlign: TextAlign.center,
                style: const TextStyle(
                  fontSize: 13.5,
                  height: 1.45,
                  color: AppColors.ink700,
                ),
              ),
            ),
            if (onRetry != null) ...[
              const SizedBox(height: 20),
              FilledButton.icon(
                onPressed: onRetry,
                icon: const Icon(Icons.refresh_rounded, size: 18),
                label: const Text('Try Again'),
                style: FilledButton.styleFrom(
                  padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 12),
                  shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(10),
                  ),
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }

  AppExceptionType _inferTypeFromMessage(String? msg) {
    if (msg == null) return AppExceptionType.unknown;
    final lower = msg.toLowerCase();
    if (lower.contains('server is currently offline') ||
        lower.contains('connection refused') ||
        lower.contains('server is offline')) {
      return AppExceptionType.serverOffline;
    }
    if (lower.contains('internet') ||
        lower.contains('network') ||
        lower.contains('offline') ||
        lower.contains('reach server') ||
        lower.contains('reach the server') ||
        lower.contains('connect') ||
        lower.contains('unreachable') ||
        lower.contains('socket')) {
      return AppExceptionType.network;
    }
    if ((lower.contains('time') && lower.contains('out')) || lower.contains('took too long')) {
      return AppExceptionType.timeout;
    }
    if (lower.contains('forbidden') ||
        lower.contains('permission') ||
        lower.contains('restricted') ||
        lower.contains('access denied')) {
      return AppExceptionType.forbidden;
    }
    if (lower.contains('session') ||
        lower.contains('unauthorized') ||
        lower.contains('login again') ||
        lower.contains('expired token')) {
      return AppExceptionType.unauthorized;
    }
    if (lower.contains('not found') || lower.contains('404')) {
      return AppExceptionType.notFound;
    }
    if (lower.contains('server error') ||
        lower.contains('500') ||
        lower.contains('502') ||
        lower.contains('503') ||
        lower.contains('gateway') ||
        lower.contains('temporarily unavailable')) {
      return AppExceptionType.server;
    }
    return AppExceptionType.unknown;
  }

  IconData _resolveIcon(AppExceptionType type) {
    switch (type) {
      case AppExceptionType.network:
        return Icons.wifi_off_rounded;
      case AppExceptionType.serverOffline:
        return Icons.cloud_off_rounded;
      case AppExceptionType.timeout:
        return Icons.hourglass_empty_rounded;
      case AppExceptionType.unauthorized:
        return Icons.lock_clock_rounded;
      case AppExceptionType.forbidden:
        return Icons.lock_outline_rounded;
      case AppExceptionType.notFound:
        return Icons.search_off_rounded;
      case AppExceptionType.server:
        return Icons.dns_rounded;
      case AppExceptionType.validation:
      case AppExceptionType.unknown:
        return Icons.error_outline_rounded;
    }
  }

  String _resolveTitle(AppExceptionType type) {
    switch (type) {
      case AppExceptionType.network:
        return 'No Internet Connection';
      case AppExceptionType.serverOffline:
        return 'Server Offline / Unreachable';
      case AppExceptionType.timeout:
        return 'Connection Timed Out';
      case AppExceptionType.unauthorized:
        return 'Session Expired';
      case AppExceptionType.forbidden:
        return 'Access Restricted';
      case AppExceptionType.notFound:
        return 'Not Found';
      case AppExceptionType.server:
        return 'Server Error';
      case AppExceptionType.validation:
        return 'Unable to Process';
      case AppExceptionType.unknown:
        return 'Something Went Wrong';
    }
  }

  Color _resolveAccentColor(AppExceptionType type) {
    switch (type) {
      case AppExceptionType.network:
      case AppExceptionType.timeout:
        return const Color(0xFFD97706); // Amber / Warning
      case AppExceptionType.forbidden:
      case AppExceptionType.unauthorized:
        return const Color(0xFF475569); // Slate / Lock
      case AppExceptionType.notFound:
        return const Color(0xFF64748B);
      case AppExceptionType.serverOffline:
      case AppExceptionType.server:
      case AppExceptionType.validation:
      case AppExceptionType.unknown:
        return const Color(0xFFDC2626); // Red / Error
    }
  }
}
