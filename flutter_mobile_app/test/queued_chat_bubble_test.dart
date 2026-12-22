import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_mobile_app/widgets/queued_chat_bubble.dart';

void main() {
  testWidgets('offline text stays visible until ack, failures offer retry', (
    tester,
  ) async {
    var retries = 0;
    for (final text in ['Hello', '\u0d39\u0d32\u0d4b']) {
      for (final failed in [false, true]) {
        await tester.pumpWidget(
          MaterialApp(
            home: Scaffold(
              body: QueuedChatBubble(
                row: {
                  'data': <String, dynamic>{'text_content': text},
                  if (failed) 'error': 'failed',
                },
                retry: () => retries++,
              ),
            ),
          ),
        );
        expect(find.text(text), findsOneWidget);
        expect(
          find.byIcon(Icons.schedule_rounded),
          failed ? findsNothing : findsOneWidget,
        );
        if (failed) await tester.tap(find.text('Retry'));
      }
    }
    expect(retries, 2);
  });
}
