from unittest.mock import patch

from django.test import SimpleTestCase

from .models import WhatsAppIntegrationSettings
from .whatsapp_service import get_bridge_status, send_bridge_text_message
from .whatsapp_bridge_manager import can_manage_bridge
from .whatsender import gateway


@patch('job_tickets.whatsender.requests.request')
class ExternalGatewayTests(SimpleTestCase):
    def setUp(self):
        self.config = WhatsAppIntegrationSettings(delivery_method='external', external_token='test')

    def test_status(self, request):
        request.return_value.status_code = 200
        for state in ['connected', 'disconnected']:
            request.return_value.json.return_value = {
                'success': True, 'status': 'online', 'whatsapp': {'state': state, 'phone': 'private'}}
            result = get_bridge_status(self.config)
            self.assertEqual(result['data']['connected'], state == 'connected')
            self.assertNotIn('private', str(result))

    def test_text(self, request):
        request.return_value.status_code = 200
        request.return_value.json.return_value = {'success': True, 'messageId': 'example'}
        result = send_bridge_text_message('919876543210', 'ഹലോ', settings_obj=self.config)
        self.assertEqual(result['message_id'], 'example')
        self.assertEqual(request.call_args.args, ('POST', 'http://localhost:3005/api/v1/send-message'))
        self.assertEqual(request.call_args.kwargs['json'], {'phone': '919876543210', 'message': 'ഹലോ'})
        self.assertEqual(request.call_args.kwargs['headers']['Authorization'], 'Bearer test')
        self.assertFalse(request.call_args.kwargs['allow_redirects'])

    def test_rejected(self, request):
        request.return_value.status_code = 403
        blocked = send_bridge_text_message('919876543210', 'test', settings_obj=self.config)
        self.assertIn('Opt-out', blocked['error'])
        request.return_value.status_code = 401
        self.assertFalse(get_bridge_status(self.config)['ok'])
        request.return_value.status_code = 200
        request.return_value.json.return_value = {'success': False}
        self.assertFalse(get_bridge_status(self.config)['ok'])

    def test_isolation(self, request):
        self.assertFalse(can_manage_bridge(self.config))
        self.assertFalse(gateway(self.config, 'POST', '/api/session/logout')['ok'])
        self.config.external_url = 'http://remote.example'
        self.assertFalse(get_bridge_status(self.config)['ok'])
        request.assert_not_called()
