import 'dart:convert';
import 'package:flutter/material.dart';
import '../services/auth_service.dart';
import '../config/app_config.dart';

class VendorReturnsScreen extends StatefulWidget {
  final AuthService auth;
  final String? job;
  const VendorReturnsScreen({super.key, required this.auth, this.job});
  @override
  State<VendorReturnsScreen> createState() => _ReturnsState();
}

class _ReturnsState extends State<VendorReturnsScreen> {
  List rows = [];
  bool busy = false, issues = false;
  String error = '', query = '';
  @override
  void initState() {
    super.initState();
    load();
  }

  Future<void> load([Map? correction]) async {
    if (busy) return;
    setState(() {
      busy = true;
      error = '';
    });
    final auth = widget.auth;
    final uri = Uri.parse(
      '${AppConfig.baseUrl}/api/mobile/vendor-returns/',
    ).replace(queryParameters: {if (widget.job != null) 'job': widget.job!});
    try {
      if (correction != null) {
        final res = await auth.apiClient.post(
          uri,
          headers: {...auth.authHeaders(), 'Content-Type': 'application/json'},
          body: jsonEncode(correction),
        );
        if (res.statusCode != 200) {
          throw Exception(jsonDecode(utf8.decode(res.bodyBytes))['error']);
        }
        if (mounted) {
          ScaffoldMessenger.of(
            context,
          ).showSnackBar(const SnackBar(content: Text('Billing synchronized')));
        }
      }
      final res = await auth.apiClient.get(uri, headers: auth.authHeaders());
      if (res.statusCode == 403) {
        throw Exception('Vendor and financial access required');
      }
      if (res.statusCode != 200) {
        throw Exception('Refresh to verify the latest amounts');
      }
      rows = jsonDecode(utf8.decode(res.bodyBytes))['rows'];
    } catch (e) {
      error = 'Please refresh before retrying. $e';
    } finally {
      if (mounted) {
        setState(() {
          busy = false;
        });
      }
    }
  }

  Future<void> correct(Map r) async {
    final data = <String, dynamic>{'revision': r['revision'], 'id': r['id']};
    final key = GlobalKey<FormState>();
    bool confirmed = false;
    final ok = await showDialog<bool>(
      context: context,
      builder: (context) => StatefulBuilder(
        builder: (context, update) => AlertDialog(
          title: Text('Correct ${r["job"]}'),
          content: SingleChildScrollView(
            child: Form(
              key: key,
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  for (final field in [
                    'vendor_bill_number',
                    'return_date',
                    'vendor_cost',
                    'client_charge',
                    'reason',
                  ])
                    TextFormField(
                      initialValue: r[field] ?? '',
                      decoration: InputDecoration(
                        labelText: field.replaceAll('_', ' '),
                      ),
                      validator: (s) =>
                          (s ?? '').trim().isEmpty ? 'Required' : null,
                      onSaved: (s) => data[field] = s!.trim(),
                    ),
                  if (r['final'])
                    CheckboxListTile(
                      value: confirmed,
                      onChanged: (v) => update(() => confirmed = v == true),
                      title: const Text(
                        'Confirm finalized bill correction. Update external invoices separately.',
                      ),
                    ),
                ],
              ),
            ),
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context),
              child: const Text('Cancel'),
            ),
            FilledButton(
              onPressed: r['final'] && !confirmed
                  ? null
                  : () {
                      if (key.currentState!.validate()) {
                        key.currentState!.save();
                        Navigator.pop(context, true);
                      }
                    },
              child: const Text('Save & sync'),
            ),
          ],
        ),
      ),
    );
    if (ok == true && mounted) {
      if (confirmed) data['correct_final'] = '1';
      await load(data);
    }
  }

  @override
  Widget build(BuildContext context) {
    final filtered = rows
        .where(
          (r) =>
              (!issues || r['issue'] != '') &&
              '${r["job"]} ${r["vendor"]} ${r["vendor_bill_number"]}'
                  .toLowerCase()
                  .contains(query),
        )
        .toList();
    return Scaffold(
      appBar: AppBar(
        title: const Text('Vendor returns'),
        actions: [
          IconButton(
            onPressed: busy ? null : () => load(),
            icon: const Icon(Icons.refresh),
          ),
        ],
      ),
      body: Column(
        children: [
          if (busy) const LinearProgressIndicator(),
          if (error != '')
            Padding(padding: const EdgeInsets.all(12), child: Text(error)),
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16),
            child: TextField(
              decoration: const InputDecoration(
                hintText: 'Job, vendor or bill',
              ),
              onChanged: (v) => setState(() => query = v.toLowerCase()),
            ),
          ),
          SwitchListTile(
            title: Text('Discrepancies only · ${filtered.length} shown'),
            value: issues,
            onChanged: (v) => setState(() => issues = v),
          ),
          Expanded(
            child: ListView.builder(
              itemCount: filtered.length,
              itemBuilder: (context, i) {
                final r = filtered[i];
                return Card(
                  child: ExpansionTile(
                    key: ValueKey(r['id']),
                    title: Text('${r["job"]} · ${r["vendor"]}'),
                    subtitle: Text(
                      r['issue'] == ''
                          ? 'Matched · ${r["return_date"]}'
                          : r['issue'],
                    ),
                    childrenPadding: const EdgeInsets.all(16),
                    expandedCrossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      for (final f in [
                        'vendor_bill_number',
                        'return_date',
                        'vendor_cost',
                        'vendor_discount_amount',
                        'net',
                        'vendor_paid_amount',
                        'vendor_balance_amount',
                        'client_charge',
                        'billed',
                        'difference',
                      ])
                        Text('${f.replaceAll("_", " ")}   ${r[f]}'),
                      if (r['final']) const Text('Final bill locked'),
                      if (r['editable'])
                        TextButton(
                          onPressed: busy || error != ''
                              ? null
                              : () => correct(r),
                          child: const Text('Correct return'),
                        ),
                      for (final a in r['history'])
                        ExpansionTile(
                          title: Text(a['reason']),
                          subtitle: Text('${a["actor"]} · ${a["time"]}'),
                          children: [
                            for (final f in a['after'].keys)
                              Text(
                                '${f.replaceAll("_", " ")}   ${a["before"][f]} → ${a["after"][f]}',
                              ),
                          ],
                        ),
                    ],
                  ),
                );
              },
            ),
          ),
        ],
      ),
    );
  }
}
