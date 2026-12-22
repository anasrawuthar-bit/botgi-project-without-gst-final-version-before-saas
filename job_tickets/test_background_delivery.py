import json
import socketserver
import threading
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from .alarm_scheduler import dispatch_due_task_alarms
from .models import CompanyWorkspace, SMTPSettings, Task, WebPushSubscription
from .utils.smtp_manager import test_smtp_connection as verify_smtp


class LocalMailbox(socketserver.StreamRequestHandler):
    def handle(self):
        self.wfile.write(b'220 localhost ready\r\n')
        for line in self.rfile:
            verb = line.split()[0].upper()
            if verb == b'QUIT':
                self.wfile.write(b'221 closing\r\n')
                return
            if verb == b'DATA':
                self.wfile.write(b'354 send message\r\n')
                self.server.mail = b''.join(iter(self.rfile.readline, b'.\r\n'))
            self.wfile.write(b'250 OK\r\n')


class DeliveryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='alice')
        self.workspace = CompanyWorkspace.objects.create(name='Office', owner=self.user)

    def test_smtp_local_handshake_and_message(self):
        with socketserver.TCPServer(('127.0.0.1',0),LocalMailbox) as server:
            thread = threading.Thread(target=server.handle_request,daemon=True)
            thread.start()
            settings = SMTPSettings.objects.create(host='127.0.0.1',port=server.server_address[1],
                from_email='outbox@example.org',use_tls=False)
            success, reason = verify_smtp(settings,'mailbox@example.org')
            self.assertTrue(success,reason)
            thread.join(2)
            self.assertIn(b'To: mailbox@example.org',server.mail)
            self.assertTrue(settings.is_verified)

    def test_workspace_does_not_inherit_global_smtp(self):
        SMTPSettings.objects.create(host='private.example.org', password='secret')
        self.assertFalse(SMTPSettings.get_settings(self.workspace).password)

    @patch('job_tickets.services.fcm_service.send_push_to_users')
    def test_alarm_claim_and_reschedule(self, send):
        now = timezone.now()
        Task.objects.bulk_create([Task(title='Later',task_code=f'LATER-{n}',workspace=self.workspace,
            assigned_user=self.user,has_alarm=True,alarm_time=now+timedelta(days=1)) for n in range(55)])
        alarm=Task.objects.create(title='Due',workspace=self.workspace,assigned_user=self.user,
            has_alarm=True,alarm_time=now-timedelta(seconds=5))
        dispatch_due_task_alarms()
        dispatch_due_task_alarms()
        self.assertEqual(send.call_count,1)
        alarm.refresh_from_db()
        alarm.alarm_time=now-timedelta(seconds=1)
        alarm.save(update_fields=['alarm_time'])
        dispatch_due_task_alarms()
        self.assertEqual(send.call_count,2)

    @patch('job_tickets.services.fcm_service._get_firebase_app', return_value=object())
    @patch('firebase_admin.messaging.send')
    def test_android_alarm_handling_requires_client_support(self, send, app):
        from .models import MobileDeviceToken
        from .services.fcm_service import _send_fcm_worker
        row = MobileDeviceToken.objects.create(user=self.user, workspace=self.workspace,
                                               token='test-device', platform='android')
        for supported, kind in ((False, 'task_alarm'), (True, 'task_alarm'), (True, 'chat_message')):
            row.handles_alarm_push = supported
            row.save()
            count = _send_fcm_worker([self.user.pk], 'Title', 'Body', {'type': kind},
                                     'task_alarms_v2', 'task_alarm', True, 'test', self.workspace.pk)
            self.assertEqual(count, 1)
            message = send.call_args.args[0]
            local = supported and kind == 'task_alarm'
            self.assertEqual(message.notification is None, local)
            self.assertEqual(message.android.notification is None, local)
            self.assertEqual(message.data['recipient_id'], str(self.user.pk))
            self.assertEqual(message.data['workspace_id'], str(self.workspace.pk))

    def test_worker_scope_and_subscriptions(self):
        self.assertEqual(self.client.get('/api/work-session/').status_code,401)
        self.client.force_login(self.user)
        session=self.client.get('/api/work-session/').json()
        response=self.client.get('/work-sw.js')
        self.assertEqual(response.status_code,200)
        self.assertContains(response,'workQueue')
        body={'scope':session['scope'],'subscription':{'endpoint':'https://untrusted.example.org/a',
              'keys':{'auth':'example','p256dh':'example'}}}
        def submit():
            return self.client.post('/api/work-push/',json.dumps(body),content_type='application/json')
        self.assertEqual(submit().status_code,400)
        body['subscription']['endpoint']='https://fcm.googleapis.com/fcm/send/test'
        self.assertEqual(submit().status_code,200)
        self.assertEqual(WebPushSubscription.objects.count(),1)
        body['remove']=True
        self.assertEqual(submit().status_code,200)
        self.assertFalse(WebPushSubscription.objects.exists())
