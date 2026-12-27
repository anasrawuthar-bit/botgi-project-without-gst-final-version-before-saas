import 'dart:async';
import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import '../services/management_service.dart';
import '../widgets/app_surface_card.dart';

class TrafficScreen extends StatefulWidget {
  final ManagementService service;
  const TrafficScreen({super.key, required this.service});
  @override
  State<TrafficScreen> createState() => _TrafficState();
}

class _TrafficState extends State<TrafficScreen> with WidgetsBindingObserver {
  Map<String, dynamic>? data;
  String site = '', error = '';
  DateTimeRange? range;
  int sequence = 0;
  Timer? timer;
  bool busy = false;
  String date(DateTime d) => d.toIso8601String().substring(0, 10);
  DateTime get today =>
      DateTime.now().toUtc().add(const Duration(hours: 5, minutes: 30));
  Map<String, String> get filters => {
    'site': site,
    if (range != null) ...{
      'start': date(range!.start),
      'end': date(range!.end),
    },
  };

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    reload();
    timer = Timer.periodic(const Duration(seconds: 30), (_) {
      if (!busy &&
          WidgetsBinding.instance.lifecycleState == AppLifecycleState.resumed &&
          ModalRoute.of(context)?.isCurrent == true) {
        reload(silent: true);
      }
    });
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) reload(silent: true);
  }

  @override
  void dispose() {
    timer?.cancel();
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  Future<void> reload({bool silent = false}) async {
    final current = ++sequence;
    if (!silent) {
      setState(() {
        busy = true;
        error = '';
      });
    }
    try {
      final next = await widget.service.analytics(filters);
      if (mounted && current == sequence) {
        setState(() {
          data = next;
          error = '';
          busy = false;
        });
      }
    } catch (e) {
      if (mounted && current == sequence) {
        setState(() {
          error =
              'Unable to refresh analytics. Check your connection and reports access.';
          busy = false;
          if (!silent) data = null;
        });
      }
    }
  }

  void note(String text) {
    if (mounted) {
      ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(text)));
    }
  }

  Future<void> export(String type) async {
    try {
      final bytes = Uint8List.fromList(
        await widget.service.exportAnalytics(filters, type),
      );
      final path = await FilePicker.saveFile(
        dialogTitle: 'Save analytics',
        fileName: 'analytics-${date(today)}.$type',
        bytes: bytes,
      );
      if (path == null) return;
      note('Report saved');
    } catch (_) {
      note('Could not save the report');
    }
  }

  Future<void> choose() async {
    final d = today;
    final chosen = await showDateRangePicker(
      context: context,
      firstDate: DateTime(2000),
      lastDate: DateTime(d.year, d.month, d.day),
      initialDateRange: range,
    );
    if (!mounted || chosen == null) return;
    if (chosen.duration.inDays >= 366) {
      note('Select up to 366 days');
      return;
    }
    range = chosen;
    await reload();
  }

  Future<void> edit([Map? entry]) async {
    String origin = '',
        email = entry?['email'] ?? '',
        phone = entry?['phone'] ?? '';
    bool active = entry?['active'] ?? true,
        monitor = entry?['monitor'] ?? false;
    final ok = await showDialog<bool>(
      context: context,
      builder: (context) => StatefulBuilder(
        builder: (ctx, update) => AlertDialog(
          title: Text(entry == null ? 'Add website' : 'Website settings'),
          content: SingleChildScrollView(
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                if (entry == null)
                  TextField(
                    decoration: const InputDecoration(
                      labelText: 'https://example.com',
                    ),
                    onChanged: (v) => origin = v,
                  )
                else ...[
                  Text(entry['origin']),
                  TextButton.icon(
                    icon: const Icon(Icons.copy),
                    label: const Text('Copy tracking script'),
                    onPressed: () => Clipboard.setData(
                      ClipboardData(text: entry['snippet']),
                    ),
                  ),
                  SwitchListTile(
                    title: const Text('Track visits'),
                    value: active,
                    onChanged: (v) => update(() => active = v),
                  ),
                  SwitchListTile(
                    title: const Text('Monitor uptime'),
                    value: monitor,
                    onChanged: (v) => update(() => monitor = v),
                  ),
                  const Text(
                    'Authorized recipients receive alerts and daily business totals at 8 am IST.',
                  ),
                  TextFormField(
                    initialValue: email,
                    decoration: const InputDecoration(labelText: 'Email'),
                    onChanged: (v) => email = v,
                  ),
                  TextFormField(
                    initialValue: phone,
                    decoration: const InputDecoration(
                      labelText: 'WhatsApp with country code',
                    ),
                    keyboardType: TextInputType.phone,
                    onChanged: (v) => phone = v,
                  ),
                ],
              ],
            ),
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(ctx, false),
              child: const Text('Cancel'),
            ),
            FilledButton(
              onPressed: () => Navigator.pop(ctx, true),
              child: const Text('Save'),
            ),
          ],
        ),
      ),
    );
    if (ok != true || !mounted) return;
    try {
      await widget.service.analytics(
        {},
        settings: entry == null
            ? {'action': 'add', 'origin': origin}
            : {
                'site': entry['id'],
                'active': active,
                'monitor': monitor,
                'email': email,
                'phone': phone,
              },
      );
      if (mounted) await reload();
    } catch (_) {
      note('Check the site URL and contact details.');
    }
  }

  Widget section(String title, List<Widget> children) => AppSurfaceCard(
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text(
          title,
          style: Theme.of(
            context,
          ).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.bold),
        ),
        const SizedBox(height: 10),
        if (children.isEmpty) const Text('No activity yet.') else ...children,
      ],
    ),
  );
  Widget bars(String name, List rows) {
    final peak = rows.fold<int>(1, (v, r) => r[1] > v ? r[1] as int : v);
    return section(name, [
      for (final row in rows)
        Padding(
          padding: const EdgeInsets.only(bottom: 8),
          child: Column(
            children: [
              Row(
                children: [
                  Expanded(child: Text(row[0].toString())),
                  Text(row[1].toString()),
                ],
              ),
              const SizedBox(height: 4),
              LinearProgressIndicator(
                value: row[1] / peak,
                color: Colors.teal,
                borderRadius: BorderRadius.circular(6),
              ),
            ],
          ),
        ),
    ]);
  }

  Widget heat(List values) {
    final max = values
        .expand((v) => v as List)
        .fold<int>(1, (v, n) => n > v ? n as int : v);
    return section('Peak hours · IST', [
      SingleChildScrollView(
        scrollDirection: Axis.horizontal,
        child: Column(
          children: [
            Row(
              children: [
                const SizedBox(width: 40),
                for (int h = 0; h < 24; h++)
                  SizedBox(
                    width: 20,
                    child: Text(
                      h.toString(),
                      style: const TextStyle(fontSize: 10),
                    ),
                  ),
              ],
            ),
            for (int i = 0; i < 7; i++)
              Row(
                children: [
                  SizedBox(
                    width: 40,
                    child: Text(
                      ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'][i],
                    ),
                  ),
                  for (final n in values[i])
                    Tooltip(
                      message: '$n views',
                      child: Container(
                        margin: const EdgeInsets.all(1),
                        width: 18,
                        height: 18,
                        color: Colors.teal.withValues(
                          alpha: .08 + .92 * n / max,
                        ),
                      ),
                    ),
                ],
              ),
          ],
        ),
      ),
    ]);
  }

  List<Widget> content(Map d) {
    final totals = d['totals'] as Map;
    final previous = d['previous'] as Map;
    final daily = (d['daily'] as Map).entries.toList();
    final peak = daily.fold<int>(1, (v, e) => e.value > v ? e.value as int : v);
    return [
      DropdownButtonFormField<String>(
        key: ValueKey(site),
        initialValue: site,
        isExpanded: true,
        items: [
          const DropdownMenuItem(value: '', child: Text('All websites')),
          for (final s in d['sites'])
            DropdownMenuItem(
              value: s['id'].toString(),
              child: Text(s['origin']),
            ),
        ],
        onChanged: (v) {
          site = v ?? '';
          reload();
        },
      ),
      OutlinedButton.icon(
        onPressed: choose,
        icon: const Icon(Icons.date_range),
        label: Text("${d['start']} – ${d['end']}"),
      ),
      Wrap(
        spacing: 6,
        children: [
          for (final n in [1, 7, 30])
            ActionChip(
              label: Text(n == 1 ? 'Today' : '$n days'),
              onPressed: () {
                final now = today, day = DateTime(now.year, now.month, now.day);
                range = DateTimeRange(
                  start: day.subtract(Duration(days: n - 1)),
                  end: day,
                );
                reload();
              },
            ),
        ],
      ),
      for (final a in d['alerts'])
        Card(
          child: ListTile(
            leading: const Icon(Icons.warning_amber),
            title: Text(a),
          ),
        ),
      section('${d['live']} online · last 90 seconds', [
        for (final a in d['activity']) Text((a as List).join(' · ')),
      ]),
      LayoutBuilder(
        builder: (context, c) => Wrap(
          children: [
            for (final e in totals.entries)
              SizedBox(
                width: c.maxWidth / (c.maxWidth > 600 ? 4 : 2),
                child: section(e.key, [
                  Text(
                    e.value.toString(),
                    style: Theme.of(context).textTheme.headlineSmall,
                  ),
                  if (previous.containsKey(e.key))
                    Text('Previous ${previous[e.key]}'),
                ]),
              ),
          ],
        ),
      ),
      section('Daily page views', [
        SizedBox(
          height: 130,
          child: SingleChildScrollView(
            scrollDirection: Axis.horizontal,
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.end,
              children: [
                for (final e in daily)
                  Tooltip(
                    message: e.key,
                    child: InkWell(
                      onTap: () {
                        final day = DateTime.parse(e.key);
                        range = DateTimeRange(start: day, end: day);
                        reload();
                      },
                      child: SizedBox(
                        width: 44,
                        child: Column(
                          mainAxisAlignment: MainAxisAlignment.end,
                          children: [
                            Text(e.value.toString()),
                            Container(
                              color: Colors.teal,
                              width: 25,
                              height: 2.0 + 72 * e.value / peak,
                            ),
                            Text(
                              e.key.substring(5),
                              style: const TextStyle(fontSize: 11),
                            ),
                          ],
                        ),
                      ),
                    ),
                  ),
              ],
            ),
          ),
        ),
      ]),
      heat(d['heat']),
      if (totals.containsKey('Customers'))
        bars('Consent-based funnel', [
          for (final key in ['Visitors', 'Linked visitors', 'Customers'])
            [key, totals[key]],
        ]),
      bars('Business events', [
        for (final e in (d['actions'] as Map).entries) [e.key, e.value],
      ]),
      if ((d['points'] as List).isNotEmpty)
        section('Approximate locations', [
          AspectRatio(
            aspectRatio: 2,
            child: CustomPaint(painter: _Geo(d['points'])),
          ),
        ]),
      for (final e in (d['groups'] as Map).entries)
        ExpansionTile(
          title: Text(e.key.toString().toUpperCase()),
          children: [bars('Page views', e.value)],
        ),
      if (totals.containsKey('Leads')) ...[
        section('Campaigns · lead cohort', [
          for (final row in d['campaigns'])
            ListTile(
              contentPadding: EdgeInsets.zero,
              title: Text(row.take(3).join(' · ')),
              subtitle: Text(
                '${row[3]} leads · ${row[4]} won${row.length > 5 ? '\nCollected ₹${row[5]} · Won ₹${row[6]}' : ''}',
              ),
            ),
        ]),
        section('Customer journeys', [
          for (final row in d['journeys'])
            ExpansionTile(
              title: Text(row.skip(1).take(3).join(' · ')),
              children: [
                for (final step in row[4]) ListTile(title: Text(step)),
              ],
            ),
        ]),
      ],
      if (d['admin'] == true)
        section('Websites & alerts', [
          for (final s in d['sites'])
            ListTile(
              title: Text(s['origin']),
              trailing: const Icon(Icons.settings_outlined),
              onTap: () => edit(s),
            ),
          TextButton.icon(
            onPressed: () => edit(),
            icon: const Icon(Icons.add),
            label: const Text('Add website'),
          ),
        ]),
    ];
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text('Website analytics'),
      actions: [
        if (data != null)
          PopupMenuButton<String>(
            onSelected: export,
            itemBuilder: (_) => const [
              PopupMenuItem(value: 'pdf', child: Text('PDF')),
              PopupMenuItem(value: 'xlsx', child: Text('Excel')),
            ],
          ),
      ],
    ),
    body: SafeArea(
      child: RefreshIndicator(
        onRefresh: reload,
        child: ListView(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: const EdgeInsets.all(14),
          children: [
            if (busy) const LinearProgressIndicator(),
            if (error.isNotEmpty)
              ListTile(
                title: Text(error),
                trailing: IconButton(
                  icon: const Icon(Icons.refresh),
                  onPressed: () => reload(),
                ),
              ),
            if (data != null) ...content(data!),
          ],
        ),
      ),
    ),
  );
}

class _Geo extends CustomPainter {
  final List points;
  _Geo(this.points);
  @override
  void paint(Canvas c, Size size) {
    c.scale(size.width / 360, size.height / 180);
    final paint = Paint()..color = const Color(0xffdce8ed);
    c.drawRect(const Rect.fromLTWH(0, 0, 360, 180), paint);
    paint.color = const Color(0xff94b2c4);
    for (final coords in [
      [12, 24, 65, 17, 119, 31, 86, 68, 102, 83, 58, 53],
      [101, 79, 145, 100, 118, 145],
      [164, 66, 184, 54, 212, 59, 228, 82, 200, 125],
      [169, 55, 211, 22, 354, 26, 302, 70, 277, 67, 260, 83, 232, 64],
      [293, 108, 318, 101, 334, 119, 295, 123],
    ]) {
      final p = Path()..moveTo(coords[0].toDouble(), coords[1].toDouble());
      for (int i = 2; i < coords.length; i += 2) {
        p.lineTo(coords[i].toDouble(), coords[i + 1].toDouble());
      }
      c.drawPath(p..close(), paint);
    }
    paint.color = Colors.teal;
    for (final row in points) {
      c.drawCircle(Offset(180.0 + row[1], 90.0 - row[0]), 4, paint);
    }
  }

  @override
  bool shouldRepaint(_Geo old) => old.points != points;
}
