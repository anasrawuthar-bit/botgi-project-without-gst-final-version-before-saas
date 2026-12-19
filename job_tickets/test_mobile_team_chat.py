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
