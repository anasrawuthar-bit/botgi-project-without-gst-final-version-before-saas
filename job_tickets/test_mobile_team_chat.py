import json
from django.contrib.auth.models import User
from django.test import Client as HttpClient, TestCase
from django.urls import reverse
from django.utils import timezone

from .models import (
    ChannelMember,
    ChatChannel,
    ChatMessage,
    CompanyWorkspace,
    TechnicianProfile,
)
from .views.helpers import issue_mobile_jwt


class MobileTeamChatApiTests(TestCase):
    def setUp(self):
        self.user1 = User.objects.create_user(
            username='tech_arjun',
            email='arjun@example.com',
            password='Password123!',
            first_name='Arjun',
            last_name='Nair',
            is_staff=False,
        )
        self.tech_profile = TechnicianProfile.objects.create(
            user=self.user1,
            unique_id='TECH-01',
        )

        self.user2 = User.objects.create_user(
            username='manager_rahul',
            email='rahul@example.com',
            password='Password123!',
            first_name='Rahul',
            last_name='Kumar',
            is_staff=True,
        )

        self.workspace = CompanyWorkspace.objects.create(
            name='Alpha Lab',
            slug='alpha-lab',
            owner=self.user2,
            status=CompanyWorkspace.STATUS_ACTIVE,
        )

        self.client_http = HttpClient()
        self.token_user1 = issue_mobile_jwt(self.user1)
        self.token_user2 = issue_mobile_jwt(self.user2)

        self.headers_user1 = {'HTTP_AUTHORIZATION': f'Bearer {self.token_user1}'}
        self.headers_user2 = {'HTTP_AUTHORIZATION': f'Bearer {self.token_user2}'}

    def test_badge_excludes_hidden_and_other_workspace_messages(self):
        from .services.fcm_service import _compute_user_badge_count
        channel = ChatChannel.get_or_create_workspace_group()
        message = ChatMessage.objects.create(channel=channel, sender=self.user2, text_content='hello')
        self.assertEqual(_compute_user_badge_count(self.user1), 1)
        self.assertEqual(_compute_user_badge_count(self.user1, self.workspace.id), 0)
        message.deleted_for_users.add(self.user1)
        self.assertEqual(_compute_user_badge_count(self.user1), 0)

    def test_offline_bilingual_replay_preserves_text_and_order(self):
        channel = ChatChannel.get_or_create_workspace_group()
        url = reverse('mobile_api_chat_send_message', kwargs={'channel_id': channel.pk})
        texts = ['Offline test 30', 'മലയാളം പരീക്ഷണം 30']
        for attempt in range(2):
            for index, text in enumerate(texts):
                key = f'offline-{index}'
                response = self.client_http.post(
                    url, json.dumps({'text_content': text, 'client_id': key},
                                    ensure_ascii=False).encode('utf-8'),
                    content_type='application/json; charset=utf-8',
                    HTTP_X_SYNC_USER=str(self.user2.pk), HTTP_X_SYNC_ID=key,
                    **self.headers_user2,
                )
                self.assertEqual(response.status_code, 200 if attempt else 201)
                self.assertEqual(response.json()['message']['text_content'], text)
                self.assertEqual(response.json()['message']['client_id'], key)
        self.assertEqual(list(channel.messages.order_by('id').values_list(
            'text_content', flat=True)), texts)

    def test_retry_and_mobile_read_receipt(self):
        from .models import MessageReadReceipt
        channel = ChatChannel.get_or_create_workspace_group()
        url = reverse('mobile_api_chat_send_message', kwargs={'channel_id': channel.id})
        ids = [self.client_http.post(
            url, data=json.dumps({'text': 'Retry', 'client_id': 'retry-1'}),
            content_type='application/json', **self.headers_user2,
        ).json()['message']['id'] for _ in range(2)]
        self.assertEqual(ids[0], ids[1])
        url = reverse('mobile_api_chat_messages', kwargs={'channel_id': channel.id})
        for _ in range(2):
            self.client_http.get(url, **self.headers_user1)
        self.assertEqual(MessageReadReceipt.objects.filter(message_id=ids[0], user=self.user1).count(), 1)

    def test_mobile_chat_reply_round_trip(self):
        channel = ChatChannel.get_or_create_workspace_group()
        original = ChatMessage.objects.create(channel=channel, sender=self.user1, text_content='Please check this device')
        url = reverse('mobile_api_chat_send_message', kwargs={'channel_id': channel.id})
        response = self.client_http.post(
            url,
            data=json.dumps({'text': 'I will check it', 'reply_to_id': original.id}),
            content_type='application/json',
            **self.headers_user2,
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()['message']['reply_to']['id'], original.id)
        fetch_url = reverse('mobile_api_chat_messages', kwargs={'channel_id': channel.id})
        messages = self.client_http.get(fetch_url, **self.headers_user1).json()['messages']
        reply = next(message for message in messages if message['id'] == response.json()['message']['id'])
        self.assertEqual(reply['reply_to']['text_content'], 'Please check this device')

    def test_saved_search_and_mute_are_personal(self):
        channel = ChatChannel.get_or_create_workspace_group()
        msg = ChatMessage.objects.create(channel=channel, sender=self.user2, text_content='Find charger')
        url = f'/api/mobile/work/chat/{channel.pk}/'
        self.assertTrue(self.client_http.post(url, {'id': msg.pk}, content_type='application/json', **self.headers_user1).json()['saved'])
        self.assertTrue(self.client_http.post(url, {'muted': True}, content_type='application/json', **self.headers_user1).json()['muted'])
        self.assertEqual(len(self.client_http.get(url+'?mode=saved', **self.headers_user1).json()['messages']), 1)
        results = self.client_http.get('/api/mobile/work/search/0/?q=charger', **self.headers_user1).json()['results']
        self.assertEqual(results[0]['id'], msg.pk)
        msg.deleted_for_users.add(self.user1)
        self.assertFalse(self.client_http.get(url+'?mode=search&q=charger', **self.headers_user1).json()['messages'])

    def test_checklist_sync(self):
        from .models import Task
        task = Task.objects.create(title='Inspect', created_by=self.user1, assigned_to=self.tech_profile)
        url = f'/api/mobile/work/task/{task.pk}/'
        item = self.client_http.post(url, {'label': 'Test battery'}, content_type='application/json', **self.headers_user1).json()['items'][0]
        self.client_http.post(url, {'id': item['id'], 'done': True}, content_type='application/json', **self.headers_user1)
        task.refresh_from_db()
        self.assertTrue(task.checklist[0]['done'])
        outsider = User.objects.create_user(username='unassigned')
        headers = {'HTTP_AUTHORIZATION': 'Bearer ' + issue_mobile_jwt(outsider)}
        self.assertEqual(self.client_http.get(url, **headers).status_code, 403)
        self.assertEqual(self.client_http.post(url, {'label': 'Other'}, content_type='application/json', **headers).status_code, 403)
        self.client_http.force_login(self.user1)
        self.assertEqual(self.client_http.get(f'/api/work/task/{task.pk}/').json()['items'], task.checklist)

    def test_foreign_workspace_is_not_a_legacy_channel(self):
        foreign = ChatChannel.get_or_create_workspace_group(self.workspace)
        msg = ChatMessage.objects.create(channel=foreign, sender=self.user2, text_content='Private')
        for path in [f'/api/mobile/chat/{foreign.pk}/messages/', f'/api/mobile/chat/{foreign.pk}/send/',
                     f'/api/mobile/chat/messages/{msg.pk}/delete/']:
            method = self.client_http.get if path.endswith('messages/') else self.client_http.post
            self.assertEqual(method(path, **self.headers_user1).status_code, 403)
        self.client_http.force_login(self.user1)
        self.assertEqual(self.client_http.get(f'/api/chat/{foreign.pk}/messages/').status_code, 403)
        self.assertFalse(msg.deleted_for_users.exists())

    def test_claim_cannot_replace_winner(self):
        from .models import Task
        first = Task.objects.create(title='Claim once', created_by=self.user2, is_open_to_all=True)
        stale = Task.objects.get(pk=first.pk)
        self.assertTrue(first.claim(self.user1))
        self.assertIsNone(stale.claim(self.user2))
        stale.refresh_from_db()
        self.assertEqual(stale.assigned_user, self.user1)
        self.assertEqual(stale.audit_logs.filter(action='claimed').count(), 1)

    def test_mobile_chat_channels_list(self):
        url = reverse('mobile_api_chat_channels')
        response = self.client_http.get(url, **self.headers_user1)
        self.assertEqual(response.status_code, 200)

        data = response.json()
        self.assertTrue(data['ok'])
        self.assertIn('workspace_group', data)
        self.assertIn('dm_channels', data)
        self.assertIn('team_members', data)

        self.assertEqual(data['workspace_group']['channel_type'], 'group')
        # Check team members includes manager_rahul
        member_ids = [m['id'] for m in data['team_members']]
        self.assertIn(self.user2.id, member_ids)

    def test_mobile_chat_send_and_fetch_messages(self):
        group_channel = ChatChannel.get_or_create_workspace_group()

        # 1. Send message from user1
        send_url = reverse('mobile_api_chat_send_message', kwargs={'channel_id': group_channel.id})
        send_resp = self.client_http.post(
            send_url,
            data=json.dumps({'text': 'Hello team from mobile!'}),
            content_type='application/json',
            **self.headers_user1,
        )
        self.assertEqual(send_resp.status_code, 201)
        send_data = send_resp.json()
        self.assertTrue(send_data['ok'])
        self.assertEqual(send_data['message']['text_content'], 'Hello team from mobile!')
        self.assertTrue(send_data['message']['is_me'])

        # 2. Fetch messages as user2
        fetch_url = reverse('mobile_api_chat_messages', kwargs={'channel_id': group_channel.id})
        fetch_resp = self.client_http.get(fetch_url, **self.headers_user2)
        self.assertEqual(fetch_resp.status_code, 200)
        fetch_data = fetch_resp.json()
        self.assertTrue(fetch_data['ok'])
        self.assertGreaterEqual(len(fetch_data['messages']), 1)

        last_msg = fetch_data['messages'][-1]
        self.assertEqual(last_msg['text_content'], 'Hello team from mobile!')
        self.assertFalse(last_msg['is_me'])  # viewed by user2
        self.assertEqual(last_msg['sender_name'], 'Arjun Nair')

    def test_mobile_chat_dm_start_and_isolation(self):
        start_dm_url = reverse('mobile_api_chat_dm_start')

        # Cannot start DM with self
        self_resp = self.client_http.post(
            start_dm_url,
            data=json.dumps({'target_user_id': self.user1.id}),
            content_type='application/json',
            **self.headers_user1,
        )
        self.assertEqual(self_resp.status_code, 400)

        # Start DM with user2
        dm_resp = self.client_http.post(
            start_dm_url,
            data=json.dumps({'target_user_id': self.user2.id}),
            content_type='application/json',
            **self.headers_user1,
        )
        self.assertEqual(dm_resp.status_code, 200)
        dm_data = dm_resp.json()
        self.assertTrue(dm_data['ok'])
        channel_id = dm_data['channel_id']
        self.assertEqual(dm_data['channel_type'], 'direct')

        # Send DM from user1
        send_url = reverse('mobile_api_chat_send_message', kwargs={'channel_id': channel_id})
        self.client_http.post(
            send_url,
            data=json.dumps({'text': 'Private message to manager'}),
            content_type='application/json',
            **self.headers_user1,
        )

        # Verify channels list includes the DM
        channels_url = reverse('mobile_api_chat_channels')
        ch_resp = self.client_http.get(channels_url, **self.headers_user2)
        self.assertEqual(ch_resp.status_code, 200)
        dms = ch_resp.json()['dm_channels']
        self.assertTrue(any(dm['id'] == channel_id for dm in dms))

    def test_mobile_chat_unread_count(self):
        group_channel = ChatChannel.get_or_create_workspace_group()

        # Send a message from user1
        send_url = reverse('mobile_api_chat_send_message', kwargs={'channel_id': group_channel.id})
        self.client_http.post(
            send_url,
            data=json.dumps({'text': 'Unread notification test'}),
            content_type='application/json',
            **self.headers_user1,
        )

        # User2 unread count should be >= 1
        unread_url = reverse('mobile_api_chat_unread_count')
        unread_resp = self.client_http.get(unread_url, **self.headers_user2)
        self.assertEqual(unread_resp.status_code, 200)
        self.assertGreaterEqual(unread_resp.json()['unread_count'], 1)

        # When user2 opens and fetches messages, unread count resets
        fetch_url = reverse('mobile_api_chat_messages', kwargs={'channel_id': group_channel.id})
        self.client_http.get(fetch_url, **self.headers_user2)

        unread_resp_after = self.client_http.get(unread_url, **self.headers_user2)
        self.assertEqual(unread_resp_after.json()['unread_count'], 0)
