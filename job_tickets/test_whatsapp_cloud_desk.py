import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse

from .models import (
    WhatsAppDeskMessage,
    WhatsAppDeskThread,
    WhatsAppIntegrationSettings,
    WhatsAppPendingLead,
)
from .models_crm import SalesLead
from .whatsapp_service import process_whatsapp_webhook_payload

User = get_user_model()


class WhatsAppCloudDeskAndLeadsTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            username='wa_staff',
            password='pw',
            is_staff=True,
            is_superuser=True,
        )
        self.assignee = User.objects.create_user(
            username='sales_rep',
            password='pw',
            is_staff=True,
        )
        self.settings_obj = WhatsAppIntegrationSettings.get_settings()
        self.settings_obj.is_enabled = True
        self.settings_obj.delivery_method = WhatsAppIntegrationSettings.DELIVERY_CLOUD_API
        self.settings_obj.phone_number_id = '1234567890'
        self.settings_obj.access_token = 'test-token'
        self.settings_obj.save()
        self.client = Client()
        self.client.force_login(self.staff)

    def test_meta_ad_webhook_creates_thread_and_deduplicates_pending_lead(self):
        payload = {
            'entry': [{
                'changes': [{
                    'value': {
                        'contacts': [{'wa_id': '919876543210', 'profile': {'name': 'Rahul K'}}],
                        'messages': [{
                            'id': 'wamid.ad.1',
                            'from': '919876543210',
                            'type': 'text',
                            'text': {'body': 'Need CCTV quote for shop'},
                            'referral': {
                                'source_type': 'ad',
                                'source_id': 'ad_999',
                                'headline': '4CH CCTV Combo Offer',
                                'body': 'Install in 24h',
                                'source_url': 'https://fb.me/ad999',
                                'ctwa_clid': 'clid_abc',
                            },
                        }],
                    }
                }]
            }]
        }
        res = process_whatsapp_webhook_payload(payload)
        self.assertTrue(res['ok'])
        self.assertEqual(res['desk_messages_saved'], 1)
        self.assertEqual(res['pending_leads_created'], 1)

        thread = WhatsAppDeskThread.objects.get(wa_id='919876543210')
        self.assertEqual(thread.display_name, 'Rahul K')
        self.assertTrue(thread.is_meta_ad_window)
        self.assertTrue(thread.is_window_open)
        self.assertEqual(thread.unread_count, 1)

        pl = WhatsAppPendingLead.objects.get(phone='919876543210')
        self.assertEqual(pl.source, WhatsAppPendingLead.SOURCE_META_AD)
        self.assertEqual(pl.ad_headline, '4CH CCTV Combo Offer')
        self.assertEqual(pl.messages_count, 1)

        # Second message from same number increments count without duplicating pending lead
        payload['entry'][0]['changes'][0]['value']['messages'][0]['id'] = 'wamid.ad.2'
        payload['entry'][0]['changes'][0]['value']['messages'][0]['text']['body'] = 'Send price list'
        res2 = process_whatsapp_webhook_payload(payload)
        self.assertEqual(res2['pending_leads_created'], 0)
        pl.refresh_from_db()
        self.assertEqual(pl.messages_count, 2)

    @patch('job_tickets.whatsapp_service.download_cloud_media')
    def test_webhook_inbound_media_and_status_ack(self, mock_download):
        mock_download.return_value = (ContentFile(b'fake-img-bytes', name='cam.jpg'), 'image/jpeg', 'cam.jpg')
        inbound = {
            'entry': [{
                'changes': [{
                    'value': {
                        'contacts': [{'wa_id': '919111222333', 'profile': {'name': 'Suresh'}}],
                        'messages': [{
                            'id': 'wamid.img.1',
                            'from': '919111222333',
                            'type': 'image',
                            'image': {'id': 'media_555', 'mime_type': 'image/jpeg', 'caption': 'Site photo'},
                        }],
                    }
                }]
            }]
        }
        process_whatsapp_webhook_payload(inbound)
        msg = WhatsAppDeskMessage.objects.get(external_message_id='wamid.img.1')
        self.assertEqual(msg.message_type, WhatsAppDeskMessage.TYPE_IMAGE)
        self.assertEqual(msg.body, 'Site photo')
        self.assertTrue(bool(msg.media_file.name))

        # Status webhook updates ack to read (3)
        status_payload = {
            'entry': [{
                'changes': [{
                    'value': {
                        'statuses': [{'id': 'wamid.img.1', 'status': 'read'}],
                    }
                }]
            }]
        }
        process_whatsapp_webhook_payload(status_payload)
        msg.refresh_from_db()
        self.assertEqual(msg.ack, WhatsAppDeskMessage.ACK_READ)

    @patch('job_tickets.whatsapp_views.send_cloud_text_message')
    @patch('job_tickets.whatsapp_views.send_cloud_media_message')
    @patch('job_tickets.whatsapp_views.upload_cloud_media')
    def test_desk_cloud_api_endpoints_and_media_send(self, mock_upload, mock_send_media, mock_send_text):
        mock_send_text.return_value = {'ok': True, 'status': 200, 'message_id': 'wamid.out.txt', 'data': {}}
        mock_upload.return_value = {'ok': True, 'media_id': 'm_900'}
        mock_send_media.return_value = {'ok': True, 'status': 200, 'message_id': 'wamid.out.doc', 'data': {}}

        thread = WhatsAppDeskThread.objects.create(
            wa_id='919876500000',
            phone='919876500000',
            display_name='Anil',
            unread_count=2,
        )

        # Inbox page renders
        page_resp = self.client.get(reverse('whatsapp_inbox'), HTTP_HOST='localhost')
        self.assertEqual(page_resp.status_code, 200)

        # Chats API returns cloud_api mode
        chats_resp = self.client.get(reverse('whatsapp_inbox_chats_api'), HTTP_HOST='localhost')
        self.assertEqual(chats_resp.status_code, 200)
        self.assertEqual(chats_resp.json()['mode'], 'cloud_api')

        # Send text
        send_resp = self.client.post(
            reverse('whatsapp_inbox_send_api', args=[thread.wa_id]),
            data=json.dumps({'message': 'Hello Anil', 'phone': thread.phone}),
            content_type='application/json',
            HTTP_HOST='localhost',
        )
        self.assertEqual(send_resp.status_code, 200)
        self.assertTrue(WhatsAppDeskMessage.objects.filter(external_message_id='wamid.out.txt').exists())

        # Send document
        pdf = SimpleUploadedFile('quote.pdf', b'%PDF-1.4 test', content_type='application/pdf')
        media_resp = self.client.post(
            reverse('whatsapp_inbox_send_api', args=[thread.wa_id]),
            data={'file': pdf, 'message': 'Quotation attached', 'phone': thread.phone},
            HTTP_HOST='localhost',
        )
        self.assertEqual(media_resp.status_code, 200)
        self.assertTrue(WhatsAppDeskMessage.objects.filter(external_message_id='wamid.out.doc', message_type='document').exists())

        # Messages API with mark_read=1 resets unread_count
        msg_resp = self.client.get(
            reverse('whatsapp_inbox_messages_api', args=[thread.wa_id]) + '?mark_read=1',
            HTTP_HOST='localhost',
        )
        self.assertEqual(msg_resp.status_code, 200)
        thread.refresh_from_db()
        self.assertEqual(thread.unread_count, 0)

    def test_pending_lead_accept_revoke_and_dismiss_workflow(self):
        pl = WhatsAppPendingLead.objects.create(
            phone='919999888877',
            customer_name='Meera',
            source=WhatsAppPendingLead.SOURCE_META_AD,
            ad_headline='Laptop Repair Ad',
            initial_message='Screen broken',
        )

        # Accept & assign to sales_rep
        acc_resp = self.client.post(
            reverse('whatsapp_pending_lead_accept_api', args=[pl.id]),
            data=json.dumps({'assignee_id': self.assignee.id}),
            content_type='application/json',
            HTTP_HOST='localhost',
        )
        self.assertEqual(acc_resp.status_code, 200)
        pl.refresh_from_db()
        self.assertEqual(pl.status, WhatsAppPendingLead.STATUS_ACCEPTED)
        self.assertEqual(pl.claimed_by, self.assignee)
        self.assertIsNotNone(pl.sales_lead)
        self.assertEqual(pl.sales_lead.assigned_to, self.assignee)
        self.assertFalse(pl.sales_lead.is_deleted)

        # Revoke back to pending/revoked
        rev_resp = self.client.post(
            reverse('whatsapp_pending_lead_revoke_api', args=[pl.id]),
            data=json.dumps({'reason': 'Wrong team'}),
            content_type='application/json',
            HTTP_HOST='localhost',
        )
        self.assertEqual(rev_resp.status_code, 200)
        pl.refresh_from_db()
        self.assertEqual(pl.status, WhatsAppPendingLead.STATUS_REVOKED)
        self.assertIsNone(pl.claimed_by)
        lead = SalesLead.objects.get(id=pl.sales_lead_id)
        self.assertTrue(lead.is_deleted)

        # Dismiss
        dis_resp = self.client.post(
            reverse('whatsapp_pending_lead_dismiss_api', args=[pl.id]),
            data=json.dumps({'reason': 'Duplicate'}),
            content_type='application/json',
            HTTP_HOST='localhost',
        )
        self.assertEqual(dis_resp.status_code, 200)
        pl.refresh_from_db()
        self.assertEqual(pl.status, WhatsAppPendingLead.STATUS_DISMISSED)
