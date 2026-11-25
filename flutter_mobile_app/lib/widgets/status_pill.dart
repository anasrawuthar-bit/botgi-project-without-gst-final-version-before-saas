import 'package:flutter/material.dart';

import '../theme/app_colors.dart';

class StatusPill extends StatelessWidget {
  const StatusPill({super.key, required this.status, this.compact = false});

  final String status;
  final bool compact;

  @override
  Widget build(BuildContext context) {
    final styles = _stylesForStatus(status);
    return Container(
      padding: EdgeInsets.symmetric(
        horizontal: compact ? 8 : 10,
        vertical: compact ? 3 : 4,
      ),
      decoration: BoxDecoration(
        color: styles.bg,
        borderRadius: BorderRadius.circular(999),
      ),
      child: Text(
        status,
        style: TextStyle(
          color: styles.fg,
          fontSize: compact ? 11 : 12,
          fontWeight: FontWeight.w600,
        ),
      ),
    );
  }

  _StatusStyles _stylesForStatus(String value) {
    switch (value) {
      case 'Returned':
        return const _StatusStyles(Color(0xFFFEE2E2), Color(0xFFB91C1C));
      case 'Specialized Service':
        return const _StatusStyles(Color(0xFFFEF3C7), Color(0xFFB45309));
      case 'Completed':
        return const _StatusStyles(Color(0xFFDCFCE7), Color(0xFF15803D));
      case 'Ready for Pickup':
        return const _StatusStyles(Color(0xFFF3E8FF), Color(0xFF7E22CE));
      case 'Repairing':
        return const _StatusStyles(Color(0xFFDBEAFE), Color(0xFF1D4ED8));
      case 'Under Inspection':
        return const _StatusStyles(Color(0xFFE0F2FE), Color(0xFF0369A1));
      case 'Closed':
        return const _StatusStyles(Color(0xFFF1F5F9), Color(0xFF475569));
      case 'Pending':
        return const _StatusStyles(AppColors.warningBg, AppColors.warningFg);
      default:
        return const _StatusStyles(AppColors.infoBg, AppColors.infoFg);
    }
  }
}

class _StatusStyles {
  const _StatusStyles(this.bg, this.fg);

  final Color bg;
  final Color fg;
}
