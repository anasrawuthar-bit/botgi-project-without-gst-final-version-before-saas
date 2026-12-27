import 'vendor_returns_screen.dart';
import 'package:flutter/material.dart';

import '../models/management_models.dart';
import '../services/management_service.dart';
import '../widgets/app_error_view.dart';
import '../widgets/app_surface_card.dart';

class ReportsScreen extends StatefulWidget {
  const ReportsScreen({super.key, required this.managementService});

  final ManagementService managementService;

  @override
  State<ReportsScreen> createState() => _ReportsScreenState();
}

class _ReportsScreenState extends State<ReportsScreen> {
  String _preset = 'this_month';
  late Future<ReportsSummary> _reportsFuture;

  @override
  void initState() {
    super.initState();
    _reportsFuture = widget.managementService.fetchReportsSummary(
      preset: _preset,
    );
  }

  Future<void> _reload() async {
    setState(() {
      _reportsFuture = widget.managementService.fetchReportsSummary(
        preset: _preset,
      );
    });
    await _reportsFuture;
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: const Text('Reports'), actions:[
        IconButton(tooltip: 'Vendor reconciliation', icon: const Icon(Icons.fact_check_outlined),
          onPressed: () => Navigator.push(context, MaterialPageRoute(
            builder: (_) => VendorReturnsScreen(auth: widget.managementService.authService)))),
      ]),
      body: SafeArea(
        child: FutureBuilder<ReportsSummary>(
          future: _reportsFuture,
          builder: (context, snapshot) {
            if (snapshot.connectionState == ConnectionState.waiting) {
              return const Center(child: CircularProgressIndicator());
            }

            if (snapshot.hasError) {
              return AppErrorView(error: snapshot.error, onRetry: _reload);
            }

            final reports = snapshot.data;
            if (reports == null) {
              return const Center(child: Text('No reports data.'));
            }

            return RefreshIndicator(
              onRefresh: _reload,
              child: ListView(
                padding: const EdgeInsets.fromLTRB(16, 14, 16, 20),
                children: [
                  Wrap(
                    spacing: 8,
                    children: [
                      ChoiceChip(
                        label: const Text('This Month'),
                        selected: _preset == 'this_month',
                        onSelected: (_) {
                          setState(() => _preset = 'this_month');
                          _reload();
                        },
                      ),
                      ChoiceChip(
                        label: const Text('Last Month'),
                        selected: _preset == 'last_month',
                        onSelected: (_) {
                          setState(() => _preset = 'last_month');
                          _reload();
                        },
                      ),
                    ],
                  ),
                  const SizedBox(height: 12),
                  Text(
                    'Period: ${reports.startDate} to ${reports.endDate}',
                    style: Theme.of(context).textTheme.bodySmall,
                  ),
                  const SizedBox(height: 10),
                  Row(
                    children: [
                      Expanded(
                        child: _MetricCard(
                          title: 'Revenue',
                          value: 'Rs ${reports.overallRevenue}',
                        ),
                      ),
                      const SizedBox(width: 10),
                      Expanded(
                        child: _MetricCard(
                          title: 'Net Profit',
                          value: 'Rs ${reports.overallProfit}',
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 10),
                  Row(
                    children: [
                      Expanded(
                        child: _MetricCard(
                          title: 'Jobs Finished',
                          value: '${reports.jobsFinished}',
                        ),
                      ),
                      const SizedBox(width: 10),
                      Expanded(
                        child: _MetricCard(
                          title: 'Margin',
                          value: '${reports.overallMargin}%',
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 12),
                  if (reports.crm case final crm?) ...[
                    AppSurfaceCard(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            'CRM',
                            style: Theme.of(context).textTheme.titleMedium,
                          ),
                          const SizedBox(height: 8),
                          _RowValue(
                            label: 'New inquiries',
                            value: '${crm["new_inquiries_count"]}',
                          ),
                          _RowValue(
                            label: 'Won / Lost',
                            value:
                                '${crm["won_leads_count"]} / ${crm["lost_leads_count"]}',
                          ),
                          _RowValue(
                            label: 'Collected',
                            value: 'Rs ${crm["total_cash_collected"]}',
                          ),
                          const Divider(),
                          _RowValue(
                            label: 'Current outstanding',
                            value: 'Rs ${crm["outstanding_receivables"]}',
                          ),
                          _RowValue(
                            label: 'Active deals',
                            value: 'Rs ${crm["active_balance"]}',
                          ),
                          _RowValue(
                            label: 'Won deals',
                            value: 'Rs ${crm["won_balance"]}',
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 12),
                  ],
                  AppSurfaceCard(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          'Breakdown',
                          style: Theme.of(context).textTheme.titleMedium,
                        ),
                        const SizedBox(height: 8),
                        _RowValue(
                          label: 'Total expenses',
                          value: 'Rs ${reports.overallExpense}',
                        ),
                        _RowValue(
                          label: 'Service Revenue',
                          value: 'Rs ${reports.serviceRevenue}',
                        ),
                        _RowValue(
                          label: 'Service Profit',
                          value: 'Rs ${reports.serviceProfit}',
                        ),
                        _RowValue(
                          label: 'Stock Income',
                          value: 'Rs ${reports.stockSalesIncome}',
                        ),
                        _RowValue(
                          label: 'Stock Profit',
                          value: 'Rs ${reports.stockSalesProfit}',
                        ),
                        _RowValue(
                          label: 'Vendor Revenue',
                          value: 'Rs ${reports.vendorRevenue}',
                        ),
                        _RowValue(
                          label: 'Vendor Profit',
                          value: 'Rs ${reports.vendorProfit}',
                        ),
                        _RowValue(
                          label: 'Stock Units Sold',
                          value: '${reports.stockSalesUnits}',
                        ),
                      ],
                    ),
                  ),
                  const SizedBox(height: 12),
                  AppSurfaceCard(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          'Top Products',
                          style: Theme.of(context).textTheme.titleMedium,
                        ),
                        const SizedBox(height: 10),
                        if (reports.topProducts.isEmpty)
                          const Text('No product sales in this period.')
                        else
                          ...reports.topProducts.map(
                            (product) => Padding(
                              padding: const EdgeInsets.only(bottom: 8),
                              child: Row(
                                mainAxisAlignment:
                                    MainAxisAlignment.spaceBetween,
                                children: [
                                  Expanded(
                                    child: Text(
                                      '${product.name} (${product.unitsSold})',
                                      maxLines: 1,
                                      overflow: TextOverflow.ellipsis,
                                    ),
                                  ),
                                  const SizedBox(width: 10),
                                  Text('Rs ${product.revenue}'),
                                ],
                              ),
                            ),
                          ),
                      ],
                    ),
                  ),
                ],
              ),
            );
          },
        ),
      ),
    );
  }
}

class _MetricCard extends StatelessWidget {
  const _MetricCard({required this.title, required this.value});

  final String title;
  final String value;

  @override
  Widget build(BuildContext context) {
    return AppSurfaceCard(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(title, style: Theme.of(context).textTheme.bodySmall),
          const SizedBox(height: 8),
          Text(
            value,
            style: Theme.of(
              context,
            ).textTheme.titleLarge?.copyWith(fontWeight: FontWeight.w700),
          ),
        ],
      ),
    );
  }
}

class _RowValue extends StatelessWidget {
  const _RowValue({required this.label, required this.value});

  final String label;
  final String value;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 4),
      child: Row(
        mainAxisAlignment: MainAxisAlignment.spaceBetween,
        children: [
          Expanded(child: Text(label)),
          Flexible(
            child: Text(
              value,
              textAlign: TextAlign.end,
              style: const TextStyle(fontWeight: FontWeight.w600),
            ),
          ),
        ],
      ),
    );
  }
}
