import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_mobile_app/models/management_models.dart';

void main() {
  test('net metrics include overhead and keep negative figures', () {
    final report = ReportsSummary.fromJson({
      'summary': {
        'overall_profit': '1.00',
        'period_net_profit': '-0.25',
        'period_total_expenses': '8.25',
        'net_profit_margin': '-3.125',
      },
      'crm': {'won_balance': '12.50'},
    });
    expect(report.overallProfit, '-0.25');
    expect(report.overallExpense, '8.25');
    expect(report.overallMargin, '-3.1');
    expect(report.crm?['won_balance'], '12.50');
  });
  test('legacy reports work without CRM permissions', () {
    final report = ReportsSummary.fromJson({
      'summary': {'overall_profit': '9.25'},
    });
    expect(report.overallProfit, '9.25');
    expect(report.crm, isNull);
  });
}
