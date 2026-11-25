import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_mobile_app/services/notification_service.dart';
import 'package:flutter_mobile_app/services/push_messaging_service.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  group('PushMessagingService helpers', () {
    test('normalizePayload drops nulls and converts keys to strings', () {
      final result = PushMessagingService.normalizePayload({
        'type': 'chat_message',
        'channel_id': 42,
        'empty': null,
      });
      expect(result, {'type': 'chat_message', 'channel_id': 42});
    });

    test('parsePayloadJson safely decodes valid JSON and handles invalid input', () {
      expect(PushMessagingService.parsePayloadJson(null), isEmpty);
      expect(PushMessagingService.parsePayloadJson('invalid-json'), isEmpty);
      final parsed = PushMessagingService.parsePayloadJson(
        '{"type":"task_alarm","task_id":"15"}',
      );
      expect(parsed['type'], 'task_alarm');
      expect(parsed['task_id'], '15');
    });

    test('resolveChannelId maps notification types and explicit overrides correctly', () {
      expect(
        PushMessagingService.resolveChannelId({'type': 'chat_message'}),
        NotificationService.chatChannelId,
      );
      expect(
        PushMessagingService.resolveChannelId({'type': 'task_alarm'}),
        NotificationService.alarmChannelId,
      );
      expect(
        PushMessagingService.resolveChannelId({'type': 'job_assigned'}),
        NotificationService.jobChannelId,
      );
      expect(
        PushMessagingService.resolveChannelId({'type': 'task_assigned'}),
        NotificationService.taskChannelId,
      );
      expect(
        PushMessagingService.resolveChannelId({
          'type': 'task_assigned',
          'channel_id_android': 'task_alarms_v2',
        }),
        'task_alarms_v2',
      );
    });
  });

  group('NotificationService deduplication', () {
    test('markEventSeen records event IDs for hasSeenEvent lookups', () {
      const id = 'unit_test_event_chat_99999';
      expect(NotificationService.instance.hasSeenEvent(id), isFalse);
      NotificationService.instance.markEventSeen(id);
      expect(NotificationService.instance.hasSeenEvent(id), isTrue);
    });
  });
}
