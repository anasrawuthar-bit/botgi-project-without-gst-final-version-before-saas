import json
from django.test import TestCase, Client
from django.contrib.auth.models import User
from django.utils import timezone
from django.core.files.uploadedfile import SimpleUploadedFile

from job_tickets.models import (
    CompanyWorkspace,
    TechnicianProfile,
    Task,
    TaskAuditLog,
    TaskAttachment,
    JobTicket,
    ChatChannel,
    ChannelMember,
    ChatMessage,
    MessageReadReceipt,
)
from job_tickets.views.team_chat_views import _has_channel_access
from job_tickets.views.helpers import issue_mobile_jwt


class TeamChatAndTaskTests(TestCase):
    def setUp(self):
        self.client = Client()

        # Admin Staff
        self.staff_user = User.objects.create_user(
            username="testadmin",
            password="password123",
            is_staff=True,
            is_superuser=True
        )

        self.workspace = CompanyWorkspace.objects.create(
            name="Central Workshop",
            owner=self.staff_user,
            status=CompanyWorkspace.STATUS_ACTIVE
        )

        # Technician User
        self.tech_user = User.objects.create_user(
            username="tech_john",
            password="password123",
            is_staff=False
        )
        self.tech_profile = TechnicianProfile.objects.create(
            user=self.tech_user,
            workspace=self.workspace,
            unique_id="T001"
        )

        # Another Technician
        self.tech_user2 = User.objects.create_user(
            username="tech_mike",
            password="password123",
            is_staff=False
        )
        self.tech_profile2 = TechnicianProfile.objects.create(
            user=self.tech_user2,
            workspace=self.workspace,
            unique_id="T002"
        )

    def test_offline_create_replay_only_posts_one_card(self):
        channel = ChatChannel.get_or_create_workspace_group(self.workspace)
        for _ in range(2):
            response = self.client.post('/api/mobile/tasks/', json.dumps({
                'title':'Queued job', 'assign_to_me':True, 'destination_channel_id':channel.pk,
            }), content_type='application/json', HTTP_X_SYNC_ID='create1',
                HTTP_X_SYNC_USER=str(self.tech_user.pk),
                HTTP_AUTHORIZATION='Bearer ' + issue_mobile_jwt(self.tech_user))
            self.assertTrue(response.json()['ok'])
        task = Task.objects.get(title='Queued job')
        self.assertEqual(task.assigned_user, self.tech_user)
        self.assertEqual(channel.messages.filter(linked_task=task).count(), 1)

    def test_alarm_snapshot_includes_direct_assignments_beyond_first_page(self):
        Task.objects.bulk_create([
            Task(workspace=self.workspace, title=str(i), task_code=f'OFF-{i}', assigned_user=self.tech_user)
            for i in range(201)
        ])
        response = self.client.get('/api/mobile/tasks/?mine=1&alarm_sync=1',
            HTTP_AUTHORIZATION='Bearer ' + issue_mobile_jwt(self.tech_user))
        self.assertTrue(response.json()['complete'])
        self.assertEqual(len(response.json()['tasks']), 201)

    def test_offline_status_is_idempotent_and_rejects_stale_changes(self):
        from .views.sync import revision
        task = Task.objects.create(workspace=self.workspace, title='Offline task', assigned_to=self.tech_profile)
        headers = dict(HTTP_X_SYNC_ID='status1', HTTP_X_SYNC_USER=str(self.tech_user.pk),
                       HTTP_X_TASK_REVISION=revision(task),
                       HTTP_AUTHORIZATION='Bearer ' + issue_mobile_jwt(self.tech_user))
        url = f'/api/mobile/tasks/{task.pk}/status/'
        post = lambda: self.client.post(url, json.dumps({'status':'done'}), content_type='application/json', **headers)
        self.assertEqual(post().status_code, 200)
        self.assertTrue(post().json()['replayed'])
        headers['HTTP_X_SYNC_ID'] = 'status2'
        self.assertEqual(post().status_code, 409)
        headers['HTTP_X_SYNC_WORKSPACE'] = '999999'
        self.assertEqual(post().status_code, 403)
        headers['HTTP_X_SYNC_USER'] = str(self.tech_user2.pk)
        self.assertEqual(post().status_code, 401)

    def test_offline_attachment_and_checklist_replay(self):
        from tempfile import TemporaryDirectory
        task = Task.objects.create(workspace=self.workspace, title='Queued', assigned_to=self.tech_profile)
        headers = dict(HTTP_X_SYNC_ID='file1', HTTP_X_SYNC_USER=str(self.tech_user.pk),
                       HTTP_AUTHORIZATION='Bearer ' + issue_mobile_jwt(self.tech_user))
        with TemporaryDirectory() as root, self.settings(MEDIA_ROOT=root):
            for _ in range(2):
                response = self.client.post(f'/api/mobile/tasks/{task.pk}/attachments/',
                    {'file': SimpleUploadedFile('test.txt', b'upload')}, **headers)
                self.assertEqual(response.status_code, 200)
            self.assertEqual(task.attachments.count(), 1)
        self.client.force_login(self.staff_user)
        for _ in range(2):
            response = self.client.post(f'/api/work/task/{task.pk}/', json.dumps({'label':'Inspect'}),
                content_type='application/json', HTTP_X_SYNC_ID='check1', HTTP_X_SYNC_USER=str(self.staff_user.pk))
            self.assertEqual(response.status_code, 200)
        task.refresh_from_db()
        self.assertEqual(len(task.checklist), 1)

    def test_group_channel_and_member_creation(self):
        """Verify workspace team group chat auto-initialization and memberships."""
        channel = ChatChannel.get_or_create_workspace_group(self.workspace)
        self.assertEqual(channel.channel_type, ChatChannel.CHANNEL_TYPE_GROUP)
        self.assertFalse(channel.is_private)

        # Add members
        mem1, _ = ChannelMember.objects.get_or_create(channel=channel, user=self.staff_user)
        mem2, _ = ChannelMember.objects.get_or_create(channel=channel, user=self.tech_user)
        self.assertEqual(channel.members.count(), 2)

    def test_whatsapp_hybrid_storage_and_ephemeral_expiry(self):
        """Verify text stored in DB and media files get 7-day auto-expiry timestamp."""
        channel = ChatChannel.get_or_create_workspace_group(self.workspace)
        
        # 1. Permanent Text message
        text_msg = ChatMessage.objects.create(
            channel=channel,
            sender=self.tech_user,
            message_type=ChatMessage.MSG_TEXT,
            text_content="Starting motherboard diagnosis now."
        )
        self.assertIsNone(text_msg.media_expires_at)
        self.assertEqual(text_msg.text_content, "Starting motherboard diagnosis now.")

        # 2. Ephemeral Voice Note
        audio_file = SimpleUploadedFile("voice.webm", b"RIFFfakeaudiodata", content_type="audio/webm")
        voice_msg = ChatMessage.objects.create(
            channel=channel,
            sender=self.tech_user,
            message_type=ChatMessage.MSG_VOICE,
            text_content="Audio note",
            media_file=audio_file,
            media_duration_seconds=15,
        )
        self.assertIsNotNone(voice_msg.media_expires_at)
        delta = voice_msg.media_expires_at - timezone.now()
        self.assertGreaterEqual(delta.days, 6)

    def test_task_open_pool_lifecycle(self):
        """Test task creation in open pool, claiming, reassigning, and releasing to pool with audit logs."""
        # 1. Technician creates an open pool task
        task = Task.objects.create(
            workspace=self.workspace,
            title="Clean GPU Dust",
            description="High temperature issue",
            is_open_to_all=True,
            created_by=self.tech_user
        )
        self.assertTrue(task.task_code.startswith("TSK-"))
        self.assertTrue(task.is_claimable)
        self.assertEqual(task.get_assigned_name(), "Open Pool")

        # 2. Tech 2 claims the task
        task.claim(self.tech_user2)
        task.refresh_from_db()
        self.assertFalse(task.is_open_to_all)
        self.assertEqual(task.assigned_user, self.tech_user2)
        self.assertEqual(task.assigned_to, self.tech_profile2)
        self.assertEqual(task.status, Task.STATUS_IN_PROGRESS)

        # Verify audit log
        claim_log = TaskAuditLog.objects.filter(task=task, action=TaskAuditLog.ACTION_CLAIMED).first()
        self.assertIsNotNone(claim_log)
        self.assertEqual(claim_log.actor, self.tech_user2)

        # 3. Tech 2 releases task back to Open Pool
        task.release_to_pool(self.tech_user2)
        task.refresh_from_db()
        self.assertTrue(task.is_open_to_all)
        self.assertIsNone(task.assigned_user)
        self.assertIsNone(task.assigned_to)

        release_log = TaskAuditLog.objects.filter(task=task, action=TaskAuditLog.ACTION_RELEASED).first()
        self.assertIsNotNone(release_log)

        # 4. Staff reassigns to Tech 1
        task.reassign(self.tech_user, self.staff_user)
        task.refresh_from_db()
        self.assertFalse(task.is_open_to_all)
        self.assertEqual(task.assigned_user, self.tech_user)

        reassign_log = TaskAuditLog.objects.filter(task=task, action=TaskAuditLog.ACTION_REASSIGNED).first()
        self.assertIsNotNone(reassign_log)
        self.assertEqual(reassign_log.actor, self.staff_user)

    def test_private_task_thread_access_control(self):
        """Verify that private task threads are strictly isolated to creator, assignee, and superuser."""
        task = Task.objects.create(
            workspace=self.workspace,
            title="Confidential Server Audit",
            is_private_chat=True,
            created_by=self.staff_user,
            assigned_user=self.tech_user,
            is_open_to_all=False
        )
        private_channel = ChatChannel.get_or_create_task_channel(task)

        # Staff user has access (creator + superuser)
        self.assertTrue(_has_channel_access(private_channel, self.staff_user))
        # Tech John has access (assignee)
        self.assertTrue(_has_channel_access(private_channel, self.tech_user))
        # Tech Mike does NOT have access
        self.assertFalse(_has_channel_access(private_channel, self.tech_user2))

    def test_web_api_endpoints(self):
        """Verify chat messages API, task creation API, and claim API over HTTP."""
        self.client.force_login(self.tech_user)
        group_channel = ChatChannel.get_or_create_workspace_group(self.workspace)

        # 1. Send text message
        res = self.client.post(f'/api/chat/{group_channel.id}/send/', {
            'text_content': 'Hello team!',
            'message_type': 'text',
        })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['message']['text_content'], 'Hello team!')

        # 2. Create task via API
        res = self.client.post('/api/tasks/create-chat/', {
            'title': 'Install RAM on Workshop PC',
            'priority': 'high',
            'assignment_type': 'open',
        })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data['ok'])
        task_id = data['task_id']

        # 3. Claim the task as Tech 2
        self.client.force_login(self.tech_user2)
        res = self.client.post(f'/api/tasks/claim/{task_id}/')
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['claimed_by'], 'tech_mike')

        # 4. Check unread counts
        res = self.client.get('/api/chat/unread-count/')
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data['ok'])
        self.assertIn('unread_chat_count', data)
        self.assertIn('open_pool_count', data)

    def test_direct_messaging_and_task_completion(self):
        """Verify 1-on-1 DM channel creation, task detail retrieval, and mark as completed."""
        # 1. Start DM between tech_user and tech_user2
        self.client.force_login(self.tech_user)
        res = self.client.post(f'/api/chat/dm/{self.tech_user2.id}/')
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data['ok'])
        dm_channel_id = data['channel_id']
        self.assertEqual(data['channel_type'], 'direct')

        # 2. Send message in DM
        res = self.client.post(f'/api/chat/{dm_channel_id}/send/', {
            'text_content': 'Hey Mike, do you have the multimeter?',
        })
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()['ok'])

        # 3. Create task with alarm
        task = Task.objects.create(
            workspace=self.workspace,
            title="Replace MacBook Battery",
            priority=Task.PRIORITY_URGENT,
            created_by=self.staff_user,
            assigned_user=self.tech_user,
            has_alarm=True,
            is_open_to_all=False
        )

        # 4. Fetch task details via API
        res = self.client.get(f'/api/tasks/{task.id}/details/')
        self.assertEqual(res.status_code, 200)
        t_data = res.json()['task']
        self.assertEqual(t_data['title'], "Replace MacBook Battery")
        self.assertTrue(t_data['has_alarm'])
        self.assertTrue(t_data['can_complete'])

        # 5. Mark task as completed
        res = self.client.post(f'/api/tasks/{task.id}/complete/', {
            'note': 'Battery replaced and calibration cycle finished.'
        })
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()['ok'])

        task.refresh_from_db()
        self.assertEqual(task.status, Task.STATUS_DONE)
        self.assertIsNotNone(task.completed_at)

        # Audit log verified
        completed_log = TaskAuditLog.objects.filter(task=task, action=TaskAuditLog.ACTION_STATUS_CHANGED).first()
        self.assertIsNotNone(completed_log)
        self.assertIn('completed', completed_log.description)

    def test_task_creation_with_job_and_attachments(self):
        """Verify creating a task with linked JobTicket and attachments."""
        self.client.force_login(self.staff_user)

        job = JobTicket.objects.create(
            workspace=self.workspace,
            job_code="J-2026-999",
            customer_name="Alice Walker",
            customer_phone="9876543210",
            device_type="Laptop",
            device_brand="Dell",
            device_model="XPS 15",
            status="Under Inspection",
        )

        test_file = SimpleUploadedFile("schematic.pdf", b"%PDF-1.4 sample pdf content", content_type="application/pdf")

        res = self.client.post('/api/tasks/create-chat/', {
            'title': 'Board level diagnosis on XPS 15',
            'priority': 'urgent',
            'assignment_type': 'specific',
            'assigned_user_id': self.tech_user.id,
            'job_reference_id': job.id,
            'attachments': test_file,
        })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data['ok'])
        task_id = data['task_id']

        task = Task.objects.get(id=task_id)
        self.assertEqual(task.job_reference, job)
        self.assertEqual(task.attachments.count(), 1)
        self.assertEqual(task.attachments.first().file_name, 'schematic.pdf')

        # Test detail API serialization
        res_detail = self.client.get(f'/api/tasks/{task_id}/details/')
        self.assertEqual(res_detail.status_code, 200)
        detail_data = res_detail.json()['task']
        self.assertIsNotNone(detail_data['job_reference'])
        self.assertEqual(detail_data['job_reference']['job_code'], "J-2026-999")
        self.assertEqual(len(detail_data['attachments']), 1)
        self.assertEqual(detail_data['attachments'][0]['file_name'], 'schematic.pdf')

    def test_task_unable_to_complete(self):
        """Verify recording Unable to Complete with reason and resolution notes."""
        self.client.force_login(self.tech_user)

        task = Task.objects.create(
            workspace=self.workspace,
            task_code="TSK-TEST-UNC",
            title="Replace Motherboard Capacitor",
            assigned_user=self.tech_user,
            created_by=self.staff_user,
            status=Task.STATUS_IN_PROGRESS,
            has_alarm=True,
        )

        res = self.client.post(f'/api/tasks/{task.id}/unable-to-complete/', {
            'reason': 'Capacitor part obsolete; motherboard has traces burnt beyond repair.'
        })
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()['ok'])

        task.refresh_from_db()
        self.assertEqual(task.status, Task.STATUS_CANCELLED)
        self.assertIsNotNone(task.cancelled_at)
        self.assertEqual(task.resolution_notes, 'Capacitor part obsolete; motherboard has traces burnt beyond repair.')

        # Verify audit log was recorded
        audit = TaskAuditLog.objects.filter(task=task, action=TaskAuditLog.ACTION_STATUS_CHANGED).last()
        self.assertIsNotNone(audit)
        self.assertIn('unable to complete', audit.description.lower())

        # Verify task detail API returns resolution notes
        res_detail = self.client.get(f'/api/tasks/{task.id}/details/')
        self.assertEqual(res_detail.status_code, 200)
        task_data = res_detail.json()['task']
        self.assertEqual(task_data['status'], Task.STATUS_CANCELLED)
        self.assertEqual(task_data['resolution_notes'], 'Capacitor part obsolete; motherboard has traces burnt beyond repair.')
        self.assertFalse(task_data['can_complete'])
        self.assertFalse(task_data['can_unable_to_complete'])

    def test_active_alarms_in_unread_api(self):
        """Verify active alarms querying and silencing after completion/cancellation."""
        self.client.force_login(self.tech_user)

        # 1. Create task with alarm
        task = Task.objects.create(
            workspace=self.workspace,
            task_code="TSK-ALARM-1",
            title="Urgent Screen Replacement",
            assigned_user=self.tech_user,
            created_by=self.staff_user,
            status=Task.STATUS_IN_PROGRESS,
            has_alarm=True,
            alarm_time=timezone.now() - timezone.timedelta(minutes=5),
        )

        res = self.client.get('/api/chat/unread-count/')
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data['ok'])
        active_alarms = data.get('active_alarms', [])
        self.assertEqual(len(active_alarms), 1)
        self.assertEqual(active_alarms[0]['id'], task.id)
        self.assertEqual(active_alarms[0]['task_code'], "TSK-ALARM-1")

        # 2. Mark complete -> alarm disappears from active_alarms
        self.client.post(f'/api/tasks/{task.id}/complete/')
        res2 = self.client.get('/api/chat/unread-count/')
        active_alarms2 = res2.json().get('active_alarms', [])
        self.assertEqual(len(active_alarms2), 0)

    def test_task_alarm_update_by_assignee(self):
        """Verify that the assigned user can reschedule or disable task alarms."""
        task = Task.objects.create(
            workspace=self.workspace,
            task_code="TSK-ALARM-UPDATE",
            title="Diagnose Laptop Power Rail",
            assigned_user=self.tech_user,
            created_by=self.staff_user,
            status=Task.STATUS_IN_PROGRESS,
            has_alarm=False,
        )

        # 1. Tech user (assignee) sets a new alarm time
        self.client.force_login(self.tech_user)
        res = self.client.post(f'/api/tasks/{task.id}/alarm-update/', {
            'has_alarm': '1',
            'alarm_time': '2026-11-22T16:45:00',
        })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data['ok'])
        self.assertTrue(data['has_alarm'])
        self.assertIsNotNone(data['alarm_time_str'])

        task.refresh_from_db()
        self.assertTrue(task.has_alarm)
        self.assertIsNotNone(task.alarm_time)

        # Verify audit log was recorded
        audit = TaskAuditLog.objects.filter(task=task).last()
        self.assertIsNotNone(audit)
        self.assertIn('Alarm rescheduled', audit.description)

        # 2. Turn off alarm
        res_off = self.client.post(f'/api/tasks/{task.id}/alarm-update/', {
            'has_alarm': '0',
        })
        self.assertEqual(res_off.status_code, 200)
        self.assertFalse(res_off.json()['has_alarm'])

        task.refresh_from_db()
        self.assertFalse(task.has_alarm)
        self.assertIsNone(task.alarm_time)

        # 3. Unauthorized user cannot alter alarm
        self.client.force_login(self.tech_user2)
        res_unauth = self.client.post(f'/api/tasks/{task.id}/alarm-update/', {
            'has_alarm': '1',
            'alarm_time': '2026-11-22T17:00:00',
        })
        self.assertEqual(res_unauth.status_code, 403)

    def test_future_alarm_does_not_trigger_prematurely(self):
        """Verify that an alarm scheduled for the future does not trigger immediately upon claim or poll."""
        # Task in open pool with future alarm (1 hour ahead)
        future_time = timezone.now() + timezone.timedelta(hours=1)
        task = Task.objects.create(
            workspace=self.workspace,
            task_code="TSK-FUTURE-ALARM",
            title="Future Scheduled Task",
            is_open_to_all=True,
            status=Task.STATUS_OPEN,
            has_alarm=True,
            alarm_time=future_time,
        )

        self.client.force_login(self.tech_user)
        self.assertEqual(self.client.get('/api/tasks/due-alarms/').json()['alarms'], [])
        claim_res = self.client.post(f'/api/tasks/claim/{task.id}/')
        self.assertEqual(claim_res.status_code, 200)
        self.assertTrue(claim_res.json()['ok'])

        alarms = self.client.get('/api/tasks/due-alarms/').json()['alarms']
        self.assertEqual([alarm['id'] for alarm in alarms], [task.id])
        self.assertFalse(alarms[0]['is_due'])
        # Polling active_alarms must NOT return the future alarm
        unread_res = self.client.get('/api/chat/unread-count/')
        active_alarms = unread_res.json().get('active_alarms', [])
        self.assertEqual(len(active_alarms), 0, "Future alarm should not trigger early")

        # Now simulate time arriving: set alarm_time to past
        task.alarm_time = timezone.now() - timezone.timedelta(seconds=10)
        task.save(update_fields=['alarm_time'])

        # Now polling must include it
        unread_res2 = self.client.get('/api/chat/unread-count/')
        active_alarms2 = unread_res2.json().get('active_alarms', [])
        self.assertEqual(len(active_alarms2), 1)
        self.assertEqual(active_alarms2[0]['id'], task.id)

    def test_team_tasks_list_api(self):
        """Verify the live SPA task list endpoint returns categorized tasks and badge counts."""
        self.client.force_login(self.tech_user)

        # 1. Open pool task
        Task.objects.create(
            workspace=self.workspace,
            task_code="TSK-POOL-1",
            title="Open Pool Item",
            is_open_to_all=True,
            status=Task.STATUS_OPEN,
        )

        # 2. My task
        Task.objects.create(
            workspace=self.workspace,
            task_code="TSK-MY-1",
            title="My Dedicated Task",
            assigned_user=self.tech_user,
            status=Task.STATUS_IN_PROGRESS,
        )

        res = self.client.get('/api/tasks/list-live/')
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data['ok'])

        # Check structure
        self.assertIn('my_tasks', data)
        self.assertIn('open_pool_tasks', data)
        self.assertIn('assigned_tasks', data)
        self.assertIn('all_tasks', data)
        self.assertIn('counts', data)

        self.assertGreaterEqual(len(data['my_tasks']), 1)
        self.assertGreaterEqual(len(data['open_pool_tasks']), 1)
        self.assertEqual(data['counts']['my_tasks'], len(data['my_tasks']))

    def test_advanced_chat_quoted_reply(self):
        """Verify quoted reply links to original message and serializes reply_to payload."""
        channel = ChatChannel.get_or_create_workspace_group(self.workspace)
        ChannelMember.objects.get_or_create(channel=channel, user=self.staff_user)
        ChannelMember.objects.get_or_create(channel=channel, user=self.tech_user)

        self.client.force_login(self.staff_user)

        # 1. Post original message
        orig_res = self.client.post(f'/api/chat/{channel.id}/send/', {
            'text_content': 'Can someone check ticket #GI-100?'
        })
        self.assertEqual(orig_res.status_code, 200)
        orig_msg_id = orig_res.json()['message']['id']

        # 2. Tech user replies to original message
        self.client.force_login(self.tech_user)
        reply_res = self.client.post(f'/api/chat/{channel.id}/send/', {
            'text_content': 'I am working on it right now.',
            'reply_to_id': orig_msg_id,
        })
        self.assertEqual(reply_res.status_code, 200)
        reply_data = reply_res.json()['message']
        self.assertIsNotNone(reply_data['reply_to'])
        self.assertEqual(reply_data['reply_to']['id'], orig_msg_id)
        self.assertEqual(reply_data['reply_to']['sender_username'], self.staff_user.username)
        self.assertIn('check ticket', reply_data['reply_to']['text_content'])

    def test_advanced_chat_user_mentions(self):
        """Verify @mentions are parsed and stored in message.mentions relationship."""
        channel = ChatChannel.get_or_create_workspace_group(self.workspace)
        ChannelMember.objects.get_or_create(channel=channel, user=self.staff_user)
        ChannelMember.objects.get_or_create(channel=channel, user=self.tech_user)

        self.client.force_login(self.staff_user)

        # Post message with @tech_john mention
        res = self.client.post(f'/api/chat/{channel.id}/send/', {
            'text_content': f'Hello @{self.tech_user.username}, please inspect the unit.'
        })
        self.assertEqual(res.status_code, 200)
        msg_id = res.json()['message']['id']

        msg = ChatMessage.objects.get(id=msg_id)
        self.assertIn(self.tech_user, msg.mentions.all())

        # Tech user loads messages and verifies is_mentioned
        self.client.force_login(self.tech_user)
        list_res = self.client.get(f'/api/chat/{channel.id}/messages/')
        self.assertEqual(list_res.status_code, 200)
        messages = list_res.json()['messages']
        target_msg = next(m for m in messages if m['id'] == msg_id)
        self.assertTrue(target_msg['is_mentioned'])
        self.assertIn(self.tech_user.username, target_msg['mentions'])

    def test_advanced_chat_read_receipts_and_message_info(self):
        """Verify read receipts transition and message info endpoint returns delivery audit."""
        channel = ChatChannel.get_or_create_workspace_group(self.workspace)
        ChannelMember.objects.get_or_create(channel=channel, user=self.staff_user)
        ChannelMember.objects.get_or_create(channel=channel, user=self.tech_user)

        # 1. Staff sends a message
        self.client.force_login(self.staff_user)
        send_res = self.client.post(f'/api/chat/{channel.id}/send/', {
            'text_content': 'Important announcement.'
        })
        msg_id = send_res.json()['message']['id']

        # Initial status for staff user should be 'sent' or 'delivered' (delivered_at is set)
        msg_obj = ChatMessage.objects.get(id=msg_id)
        self.assertIsNotNone(msg_obj.delivered_at)

        # 2. Tech user opens chat and fetches messages (which marks as read)
        self.client.force_login(self.tech_user)
        get_res = self.client.get(f'/api/chat/{channel.id}/messages/')
        self.assertEqual(get_res.status_code, 200)

        # Check MessageReadReceipt was created for tech_user
        receipt_exists = MessageReadReceipt.objects.filter(message_id=msg_id, user=self.tech_user).exists()
        self.assertTrue(receipt_exists)

        # 3. Staff user queries message info endpoint
        self.client.force_login(self.staff_user)
        info_res = self.client.get(f'/api/chat/messages/{msg_id}/info/')
        self.assertEqual(info_res.status_code, 200)
        info_data = info_res.json()
        self.assertTrue(info_data['ok'])
        self.assertEqual(info_data['message_id'], msg_id)
        self.assertEqual(len(info_data['read_by']), 1)
        self.assertEqual(info_data['read_by'][0]['username'], self.tech_user.username)
        self.assertIsNotNone(info_data['read_by'][0]['read_at_time'])

    def test_mobile_task_buckets_and_created_by_filter(self):
        """Verify mobile API filters for the 4 task buckets: my tasks, pool, created by me, and completed."""
        # 1. Task assigned to tech_user (active)
        t_mine = Task.objects.create(
            workspace=self.workspace,
            title="Inspect Power Supply",
            assigned_to=self.tech_profile,
            created_by=self.staff_user,
            status=Task.STATUS_OPEN,
        )

        # 2. Task in Open Pool (active)
        t_pool = Task.objects.create(
            workspace=self.workspace,
            title="Sort Warehouse Inventory",
            is_open_to_all=True,
            created_by=self.staff_user,
            status=Task.STATUS_OPEN,
        )

        # 3. Task created by staff_user assigned to tech2 (active)
        t_assigned_by_staff = Task.objects.create(
            workspace=self.workspace,
            title="Repair Screen Dell Inspiron",
            assigned_to=self.tech_profile2,
            created_by=self.staff_user,
            status=Task.STATUS_IN_PROGRESS,
        )

        # 4. Completed task
        t_done = Task.objects.create(
            workspace=self.workspace,
            title="Thermal Paste Reapplication",
            assigned_to=self.tech_profile,
            created_by=self.tech_user,
            status=Task.STATUS_DONE,
        )

        token = issue_mobile_jwt(self.staff_user)
        headers = {'HTTP_AUTHORIZATION': f'Bearer {token}'}

        # Bucket 1: My tasks (staff user)
        res_mine = self.client.get('/api/mobile/tasks/?mine=1', **headers)
        self.assertEqual(res_mine.status_code, 200)
        data_mine = res_mine.json()
        self.assertIn('metrics', data_mine)
        metrics = data_mine['metrics']
        self.assertIn('my_tasks', metrics)
        self.assertIn('assigned_by_me', metrics)
        self.assertIn('pool', metrics)
        self.assertIn('done', metrics)
        self.assertEqual(metrics['pool'], 1)
        self.assertEqual(metrics['done'], 1)
        self.assertGreaterEqual(metrics['assigned_by_me'], 3)

        # Bucket 2: Open Pool
        res_pool = self.client.get('/api/mobile/tasks/?pool=1', **headers)
        self.assertEqual(res_pool.status_code, 200)
        data_pool = res_pool.json()
        pool_ids = [t['id'] for t in data_pool['tasks']]
        self.assertIn(t_pool.id, pool_ids)
        self.assertNotIn(t_mine.id, pool_ids)

        # Bucket 3: Assigned by Me (created_by=1)
        res_created = self.client.get('/api/mobile/tasks/?created_by=1', **headers)
        self.assertEqual(res_created.status_code, 200)
        data_created = res_created.json()
        created_ids = [t['id'] for t in data_created['tasks']]
        self.assertIn(t_assigned_by_staff.id, created_ids)
        self.assertIn(t_mine.id, created_ids)
        self.assertNotIn(t_done.id, created_ids)  # done task was created by tech_user

        # Bucket 4: Completed tasks (status=done)
        res_done = self.client.get('/api/mobile/tasks/?status=done', **headers)
        self.assertEqual(res_done.status_code, 200)
        data_done = res_done.json()
        done_ids = [t['id'] for t in data_done['tasks']]
        self.assertIn(t_done.id, done_ids)
        self.assertNotIn(t_mine.id, done_ids)
