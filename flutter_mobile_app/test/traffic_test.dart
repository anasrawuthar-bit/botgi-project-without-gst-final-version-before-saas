import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_mobile_app/services/management_service.dart';
import 'package:flutter_mobile_app/screens/traffic_screen.dart';

class _Service extends Fake implements ManagementService {
  @override
  Future<Map<String, dynamic>> analytics(
    Map<String, String> filters, {
    Map<String, dynamic>? settings,
  }) async => {
    'start': '2026-12-01',
    'end': '2026-12-01',
    'sites': [],
    'live': 1,
    'activity': [],
    'admin': true,
    'alerts': [],
    'daily': {'2026-12-01': 1},
    'heat': List.generate(7, (_) => List.filled(24, 1)),
    'totals': {'Visitors': 1, 'Customers': 1, 'Linked visitors': 1, 'Leads': 1},
    'previous': {'Visitors': 0},
    'points': [
      [10, 76, 1],
    ],
    'groups': {
      'device': [
        ['Mobile', 1],
      ],
    },
    'journeys': [
      [
        2,
        'LD-2',
        'Google',
        'Winter',
        ['Home'],
      ],
    ],
    'campaigns': [
      ['example.org', 'Google', 'Winter', 1, 1, '100', '200'],
    ],
    'actions': {'tracking': 1},
  };
}

void main() {
  testWidgets('traffic renders campaigns and journeys on a narrow phone', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(360, 720);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    await tester.pumpWidget(
      MaterialApp(home: TrafficScreen(service: _Service())),
    );
    await tester.pumpAndSettle();
    expect(find.text('Visitors'), findsWidgets);
    await tester.scrollUntilVisible(
      find.text('Customer journeys'),
      300,
      scrollable: find.byType(Scrollable).first,
    );
    await tester.pumpAndSettle();
    expect(find.textContaining('LD-2'), findsOneWidget);
    expect(tester.takeException(), isNull);
    await tester.pumpWidget(const SizedBox());
  });
}
