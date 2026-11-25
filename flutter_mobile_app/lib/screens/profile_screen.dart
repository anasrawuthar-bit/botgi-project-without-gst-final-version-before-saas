import 'package:flutter/material.dart';

import '../services/app_update_service.dart';
import '../services/auth_service.dart';
import '../services/notification_service.dart';
import '../services/push_messaging_service.dart';
import '../theme/app_colors.dart';
import '../widgets/app_surface_card.dart';

class ProfileScreen extends StatefulWidget {
  const ProfileScreen({
    super.key,
    required this.authService,
    required this.onLogout,
  });

  final AuthService authService;
  final Future<void> Function() onLogout;

  @override
  State<ProfileScreen> createState() => _ProfileScreenState();
}

class _ProfileScreenState extends State<ProfileScreen> {
  bool _isLoading = false;

  @override
  void initState() {
    super.initState();
    _fetchProfile();
  }

  Future<void> _fetchProfile() async {
    setState(() => _isLoading = true);
    try {
      await widget.authService.fetchMe();
    } catch (_) {
      // Ignore errors on background refresh; keep cached currentUser
    } finally {
      if (mounted) {
        setState(() => _isLoading = false);
      }
    }
  }

  String _getInitials(String fullName, String username) {
    final target = fullName.trim().isNotEmpty ? fullName.trim() : username.trim();
    if (target.isEmpty) return 'T';
    final parts = target.split(RegExp(r'\s+'));
    if (parts.length >= 2 && parts[0].isNotEmpty && parts[1].isNotEmpty) {
      return '${parts[0][0]}${parts[1][0]}'.toUpperCase();
    }
    return target.substring(0, 1).toUpperCase();
  }

  @override
  Widget build(BuildContext context) {
    final user = widget.authService.currentUser ?? {};
    final fullName = (user['full_name'] ?? '').toString();
    final username = (user['username'] ?? '').toString();
    final email = (user['email'] ?? '').toString();
    final role = (user['role'] ?? 'technician').toString();
    final techId = (user['technician_id'] ?? '').toString();

    final displayName = fullName.isNotEmpty ? fullName : (username.isNotEmpty ? username : 'Technician');
    final initials = _getInitials(fullName, username);

    final canPop = Navigator.of(context).canPop();
    final content = SafeArea(
      child: RefreshIndicator(
        onRefresh: _fetchProfile,
        color: AppColors.primary,
        child: ListView(
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 16),
          physics: const AlwaysScrollableScrollPhysics(),
          children: [
            if (!canPop)
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Text(
                    'Profile',
                    style: Theme.of(context).textTheme.headlineSmall?.copyWith(
                          fontWeight: FontWeight.bold,
                          color: AppColors.ink900,
                        ),
                  ),
                  if (_isLoading)
                    const SizedBox(
                      width: 18,
                      height: 18,
                      child: CircularProgressIndicator(strokeWidth: 2, color: AppColors.primary),
                    ),
                ],
              ),
            if (!canPop) const SizedBox(height: 16),

            // User Identity Header Card
            AppSurfaceCard(
              padding: const EdgeInsets.symmetric(vertical: 20, horizontal: 16),
              child: Column(
                children: [
                  CircleAvatar(
                    radius: 36,
                    backgroundColor: AppColors.primary,
                    child: Text(
                      initials,
                      style: const TextStyle(
                        fontSize: 24,
                        fontWeight: FontWeight.bold,
                        color: Colors.white,
                        letterSpacing: 1.1,
                      ),
                    ),
                  ),
                  const SizedBox(height: 12),
                  Text(
                    displayName,
                    style: const TextStyle(
                      fontSize: 18,
                      fontWeight: FontWeight.bold,
                      color: AppColors.ink900,
                    ),
                    textAlign: TextAlign.center,
                  ),
                  if (username.isNotEmpty) ...[
                    const SizedBox(height: 2),
                    Text(
                      '@$username',
                      style: const TextStyle(
                        fontSize: 13,
                        color: AppColors.ink500,
                        fontWeight: FontWeight.w500,
                      ),
                    ),
                  ],
                  const SizedBox(height: 10),
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 4),
                    decoration: BoxDecoration(
                      color: AppColors.primarySoft,
                      borderRadius: BorderRadius.circular(16),
                    ),
                    child: Text(
                      role.toUpperCase(),
                      style: const TextStyle(
                        fontSize: 11.5,
                        fontWeight: FontWeight.bold,
                        color: AppColors.primary,
                        letterSpacing: 0.6,
                      ),
                    ),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 16),

            // Account Details Card
            AppSurfaceCard(
              padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Padding(
                    padding: const EdgeInsets.only(top: 8, bottom: 4),
                    child: Text(
                      'Account Details',
                      style: TextStyle(
                        fontSize: 12,
                        fontWeight: FontWeight.bold,
                        color: Colors.grey.shade600,
                        letterSpacing: 0.5,
                      ),
                    ),
                  ),
                  const Divider(height: 12),
                  _buildDetailRow(
                    icon: Icons.person_outline_rounded,
                    label: 'Full Name',
                    value: fullName.isNotEmpty ? fullName : '—',
                  ),
                  const Divider(height: 1),
                  _buildDetailRow(
                    icon: Icons.alternate_email_rounded,
                    label: 'Username',
                    value: username.isNotEmpty ? username : '—',
                  ),
                  const Divider(height: 1),
                  _buildDetailRow(
                    icon: Icons.email_outlined,
                    label: 'Email',
                    value: email.isNotEmpty ? email : '—',
                  ),
                  if (techId.isNotEmpty) ...[
                    const Divider(height: 1),
                    _buildDetailRow(
                      icon: Icons.badge_outlined,
                      label: 'Technician ID',
                      value: techId,
                      valueColor: AppColors.primary,
                      isBold: true,
                    ),
                  ],
                  const Divider(height: 1),
                  _buildDetailRow(
                    icon: Icons.security_rounded,
                    label: 'Role',
                    value: role.isNotEmpty ? role[0].toUpperCase() + role.substring(1) : 'Technician',
                  ),
                ],
              ),
            ),
            const SizedBox(height: 16),

            // App Updates Card
            _buildAppUpdatesCard(context),
            const SizedBox(height: 20),

            // Logout Action
            FilledButton.icon(
              onPressed: widget.onLogout,
              style: FilledButton.styleFrom(
                backgroundColor: const Color(0xFFEF4444),
                foregroundColor: Colors.white,
                padding: const EdgeInsets.symmetric(vertical: 14),
                shape: RoundedRectangleBorder(
                  borderRadius: BorderRadius.circular(10),
                ),
              ),
              icon: const Icon(Icons.logout_rounded, size: 18),
              label: const Text(
                'Log Out',
                style: TextStyle(fontWeight: FontWeight.w600, fontSize: 15),
              ),
            ),
            const SizedBox(height: 32),

            // App Branding Footer
            _buildPushDiagnosticsCard(),
            const SizedBox(height: 16),
            Center(
              child: Column(
                children: [
                  ClipRRect(
                    borderRadius: BorderRadius.circular(10),
                    child: Image.asset(
                      'assets/images/logo.png',
                      width: 36,
                      height: 36,
                      fit: BoxFit.contain,
                      errorBuilder: (context, error, stackTrace) => const Icon(
                        Icons.handyman_rounded,
                        size: 32,
                        color: AppColors.primary,
                      ),
                    ),
                  ),
                  const SizedBox(height: 8),
                  Text(
                    'ZynDesk',
                    style: TextStyle(
                      fontWeight: FontWeight.w700,
                      fontSize: 13,
                      color: Colors.grey.shade700,
                    ),
                  ),
                  const SizedBox(height: 3),
                  Text(
                    'Corezyn • Every Service. One Desk • v${AppUpdateService.currentVersionName} (Build ${AppUpdateService.currentVersionCode})',
                    style: TextStyle(
                      fontSize: 11.5,
                      color: Colors.grey.shade500,
                    ),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 16),
          ],
        ),
      ),
    );

    if (canPop) {
      return Scaffold(
        appBar: AppBar(
          title: const Text('Profile', style: TextStyle(fontWeight: FontWeight.w700)),
          centerTitle: false,
        ),
        body: content,
      );
    }
    return content;
  }

  Widget _buildAppUpdatesCard(BuildContext context) {
    return AnimatedBuilder(
      animation: AppUpdateService.instance,
      builder: (context, _) {
        final update = AppUpdateService.instance;
        return AppSurfaceCard(
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                children: [
                  Container(
                    padding: const EdgeInsets.all(7),
                    decoration: BoxDecoration(
                      color: AppColors.primary.withAlpha(30),
                      borderRadius: BorderRadius.circular(8),
                    ),
                    child: const Icon(
                      Icons.system_update_rounded,
                      size: 18,
                      color: AppColors.primary,
                    ),
                  ),
                  const SizedBox(width: 10),
                  Text(
                    'Application Updates',
                    style: TextStyle(
                      fontSize: 13,
                      fontWeight: FontWeight.bold,
                      color: Colors.grey.shade800,
                    ),
                  ),
                  const Spacer(),
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                    decoration: BoxDecoration(
                      color: Colors.grey.shade100,
                      borderRadius: BorderRadius.circular(6),
                      border: Border.all(color: Colors.grey.shade300),
                    ),
                    child: Text(
                      'v${AppUpdateService.currentVersionName} (${AppUpdateService.currentVersionCode})',
                      style: TextStyle(
                        fontSize: 11,
                        fontWeight: FontWeight.w600,
                        color: Colors.grey.shade700,
                      ),
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 12),
              if (update.updateReady) ...[
                Container(
                  padding: const EdgeInsets.all(12),
                  decoration: BoxDecoration(
                    color: Colors.green.shade50,
                    borderRadius: BorderRadius.circular(8),
                    border: Border.all(color: Colors.green.shade200),
                  ),
                  child: Row(
                    children: [
                      Icon(Icons.check_circle_rounded, color: Colors.green.shade700, size: 20),
                      const SizedBox(width: 10),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              'v${update.latestVersionName} Ready to Apply',
                              style: TextStyle(
                                fontWeight: FontWeight.bold,
                                color: Colors.green.shade900,
                                fontSize: 13,
                              ),
                            ),
                            const SizedBox(height: 2),
                            Text(
                              'Ready to install. Tap below to update.',
                              style: TextStyle(
                                color: Colors.green.shade800,
                                fontSize: 11,
                              ),
                            ),
                          ],
                        ),
                      ),
                    ],
                  ),
                ),
                const SizedBox(height: 10),
                SizedBox(
                  width: double.infinity,
                  child: FilledButton.icon(
                    onPressed: () {
                      update.installApk();
                    },
                    style: FilledButton.styleFrom(
                      backgroundColor: Colors.green.shade600,
                      foregroundColor: Colors.white,
                      padding: const EdgeInsets.symmetric(vertical: 11),
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                    ),
                    icon: const Icon(Icons.install_mobile_rounded, size: 18),
                    label: Text(
                      '1-Tap Apply Update (v${update.latestVersionName})',
                      style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 13.5),
                    ),
                  ),
                ),
              ] else if (update.isDownloading) ...[
                Text(
                  'Downloading update...',
                  style: TextStyle(fontSize: 12, color: Colors.grey.shade700, fontWeight: FontWeight.w500),
                ),
                const SizedBox(height: 6),
                LinearProgressIndicator(
                  value: update.downloadProgress > 0 ? update.downloadProgress : null,
                  backgroundColor: Colors.grey.shade200,
                  color: AppColors.primary,
                  minHeight: 6,
                  borderRadius: BorderRadius.circular(3),
                ),
                const SizedBox(height: 4),
                Text(
                  '${(update.downloadProgress * 100).toInt()}% downloaded',
                  style: TextStyle(fontSize: 11, color: Colors.grey.shade500),
                ),
              ] else if (update.isChecking) ...[
                Row(
                  children: [
                    const SizedBox(
                      width: 14,
                      height: 14,
                      child: CircularProgressIndicator(strokeWidth: 2, color: AppColors.primary),
                    ),
                    const SizedBox(width: 8),
                    Text(
                      'Checking for updates...',
                      style: TextStyle(fontSize: 12, color: Colors.grey.shade600),
                    ),
                  ],
                ),
              ] else ...[
                Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    Expanded(
                      child: Text(
                        'Background silent OTA update is active.',
                        style: TextStyle(
                          fontSize: 11.5,
                          color: Colors.grey.shade600,
                        ),
                      ),
                    ),
                    OutlinedButton.icon(
                      onPressed: () {
                        update.checkForUpdate(silent: false, context: context);
                      },
                      style: OutlinedButton.styleFrom(
                        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                        side: BorderSide(color: AppColors.primary.withAlpha(128)),
                      ),
                      icon: const Icon(Icons.refresh_rounded, size: 15, color: AppColors.primary),
                      label: const Text(
                        'Check Now',
                        style: TextStyle(
                          fontSize: 12,
                          fontWeight: FontWeight.w600,
                          color: AppColors.primary,
                        ),
                      ),
                    ),
                  ],
                ),
              ],
            ],
          ),
        );
      },
    );
  }

  Widget _buildPushDiagnosticsCard() {
    final push = PushMessagingService.instance;
    final tokenPreview = (push.cachedFcmToken != null && push.cachedFcmToken!.length > 14)
        ? '${push.cachedFcmToken!.substring(0, 14)}...'
        : (push.cachedFcmToken ?? 'None');

    return AppSurfaceCard(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              const Icon(Icons.notifications_active_outlined, size: 18, color: AppColors.primary),
              const SizedBox(width: 8),
              const Text(
                'Push Notifications',
                style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w700, color: AppColors.ink900),
              ),
              const Spacer(),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                decoration: BoxDecoration(
                  color: push.lastSyncStatus == 'Registered on server'
                      ? Colors.green.shade50
                      : Colors.orange.shade50,
                  borderRadius: BorderRadius.circular(8),
                ),
                child: Text(
                  push.lastSyncStatus,
                  style: TextStyle(
                    fontSize: 11,
                    fontWeight: FontWeight.w700,
                    color: push.lastSyncStatus == 'Registered on server'
                        ? Colors.green.shade700
                        : Colors.orange.shade800,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 8),
          Text(
            'Firebase: ${push.isFirebaseReady ? "Ready" : "Failed"} • Token: $tokenPreview',
            style: TextStyle(fontSize: 11.5, color: Colors.grey.shade600),
          ),
          if (push.lastSyncError != null && push.lastSyncError!.isNotEmpty) ...[
            const SizedBox(height: 4),
            Text(
              push.lastSyncError!,
              maxLines: 2,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(fontSize: 11, color: Colors.red.shade700),
            ),
          ],
          const SizedBox(height: 10),
          Row(
            children: [
              Expanded(
                child: OutlinedButton.icon(
                  onPressed: () async {
                    await push.syncTokenWithBackend(widget.authService);
                    if (mounted) setState(() {});
                  },
                  icon: const Icon(Icons.sync_rounded, size: 16),
                  label: const Text('Sync Token', style: TextStyle(fontSize: 12)),
                ),
              ),
              const SizedBox(width: 8),
              Expanded(
                child: FilledButton.icon(
                  onPressed: () async {
                    await NotificationService.instance.showPushNotification(
                      channelId: NotificationService.jobChannelId,
                      title: 'ZynDesk Test Notification',
                      body: 'Notification sound & tray delivery are working!',
                      data: const {'type': 'job_assigned'},
                    );
                  },
                  icon: const Icon(Icons.notifications_rounded, size: 16),
                  label: const Text('Test Alert', style: TextStyle(fontSize: 12)),
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildDetailRow({
    required IconData icon,
    required String label,
    required String value,
    Color? valueColor,
    bool isBold = false,
  }) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 12),
      child: Row(
        children: [
          Icon(icon, size: 18, color: AppColors.ink500),
          const SizedBox(width: 12),
          Text(
            label,
            style: const TextStyle(
              fontSize: 13.5,
              color: AppColors.ink700,
              fontWeight: FontWeight.w500,
            ),
          ),
          const Spacer(),
          Flexible(
            child: Text(
              value,
              textAlign: TextAlign.end,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(
                fontSize: 13.5,
                color: valueColor ?? AppColors.ink900,
                fontWeight: isBold ? FontWeight.bold : FontWeight.w600,
              ),
            ),
          ),
        ],
      ),
    );
  }
}
