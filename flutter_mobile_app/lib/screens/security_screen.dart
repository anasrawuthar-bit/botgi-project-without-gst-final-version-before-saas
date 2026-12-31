import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:local_auth/local_auth.dart';
import 'package:shared_preferences/shared_preferences.dart';
import '../services/auth_service.dart';
import '../config/app_config.dart';

const lockKey = 'device_lock';
Future<bool> authenticateDevice() async {
  try {
    return await LocalAuthentication().authenticate(
      localizedReason: 'Unlock ZynDesk with your device credentials',
    );
  } catch (_) {
    return false;
  }
}

class DeviceGate extends StatefulWidget {
  final Widget child;
  final bool active;
  const DeviceGate({super.key, required this.active, required this.child});
  @override
  State<DeviceGate> createState() => _Gate();
}

class _Gate extends State<DeviceGate> with WidgetsBindingObserver {
  bool locked = true, busy = false;
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    check();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  void didUpdateWidget(DeviceGate old) {
    super.didUpdateWidget(old);
    if (old.active != widget.active) {
      locked = true;
      check();
    }
  }

  Future<void> check() async {
    final prefs = await SharedPreferences.getInstance();
    if (mounted && prefs.getBool(lockKey) != true) {
      setState(() => locked = false);
    }
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.paused && !busy) {
      setState(() => locked = true);
    }
    if (state == AppLifecycleState.resumed && !busy) {
      check();
    }
  }

  Future<void> unlock() async {
    if (busy) return;
    busy = true;
    final ok = await authenticateDevice();
    busy = false;
    if (ok && mounted) setState(() => locked = false);
  }

  @override
  Widget build(BuildContext context) {
    final hide = widget.active && locked;
    return Stack(
      fit: StackFit.expand,
      children: [
        Offstage(offstage: hide, child: widget.child),
        if (hide)
          Material(
            child: Center(
              child: FilledButton.icon(
                onPressed: unlock,
                icon: const Icon(Icons.lock),
                label: const Text('Unlock ZynDesk'),
              ),
            ),
          ),
      ],
    );
  }
}

class SecurityScreen extends StatefulWidget {
  final AuthService auth;
  const SecurityScreen({super.key, required this.auth});
  @override
  State<SecurityScreen> createState() => _Screen();
}

class _Screen extends State<SecurityScreen> with WidgetsBindingObserver {
  Map data = {};
  bool busy = false, lock = false;
  String message = '';
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    load();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed && mounted) load();
  }

  Future<void> load([Map<String, String>? action]) async {
    if (busy) return;
    setState(() {
      busy = true;
      message = '';
    });
    try {
      lock = (await SharedPreferences.getInstance()).getBool(lockKey) ?? false;
      if (!mounted) return;
      final auth = widget.auth;
      final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/security/');
      final headers = Map<String, String>.from(auth.authHeaders())
        ..removeWhere((k, v) => k.toLowerCase() == 'content-type');
      final r = action == null
          ? await auth.apiClient.get(uri, headers: headers)
          : await auth.apiClient.post(uri, headers: headers, body: action);
      if (r.statusCode != 200) throw Exception();
      data = jsonDecode(utf8.decode(r.bodyBytes));
      message = data['message'] ?? '';
    } catch (_) {
      data = {};
      message = 'Unable to refresh. Check your connection and sign-in.';
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text('Account security'),
      actions: [
        IconButton(
          onPressed: busy ? null : () => load(),
          icon: const Icon(Icons.refresh),
        ),
      ],
    ),
    body: ListView(
      padding: const EdgeInsets.all(16),
      children: [
        if (busy) const LinearProgressIndicator(),
        if (message.isNotEmpty) Text(message),
        if (data.isNotEmpty) ...[
          ListTile(
            title: Text(data['email'] == '' ? 'No email added' : data['email']),
            subtitle: Text(
              data['verified']
                  ? 'Verified'
                  : 'Verification pending · Use your username',
            ),
          ),
          if (data['email'] != '' && !data['verified'])
            OutlinedButton(
              onPressed: busy ? null : () => load({'action': 'resend'}),
              child: const Text('Send verification link'),
            ),
          SwitchListTile(
            title: const Text('Lock when leaving the app'),
            subtitle: const Text('Use fingerprint, face or device PIN'),
            value: lock,
            onChanged: (v) async {
              if (await authenticateDevice()) {
                await (await SharedPreferences.getInstance()).setBool(
                  lockKey,
                  v,
                );
                if (mounted) setState(() => lock = v);
              } else if (mounted) {
                setState(() => message = 'Device authentication required.');
              }
            },
          ),
          const Divider(),
          const Text('Other devices'),
          for (final d in data['devices'])
            ListTile(
              title: Text(d['user_agent']),
              subtitle: Text(d['last_activity_at']),
              trailing: IconButton(
                tooltip: 'Sign out device',
                icon: const Icon(Icons.logout),
                onPressed: busy
                    ? null
                    : () => load({'device': d['id'].toString()}),
              ),
            ),
          if (data['devices'].isNotEmpty)
            OutlinedButton(
              onPressed: busy ? null : () => load({'device': 'others'}),
              child: const Text('Sign out all other devices'),
            ),
          const Divider(),
          const Text('Security history'),
          for (final e in data['events'])
            ListTile(
              title: Text(e['event']),
              subtitle: Text('${e["created"]} · ${e["ip"] ?? ""}'),
            ),
        ],
      ],
    ),
  );
}
