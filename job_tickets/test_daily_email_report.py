import datetime
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import Client as HttpClient, TestCase
from django.urls import reverse
from django.utils import timezone

from .models import CompanyProfile, SMTPSettings
from .utils.email_service import (
    generate_daily_email_report_context,
    render_daily_email_report,
    send_daily_email_report,
)


class DailyEmailReportTests(TestCase):
    def setUp(self):
        self.superadmin = User.objects.create_superuser(
            username='admin_report',
            email='admin@zyndesk.corezyn.in',
            password='Password123!',
        )
        self.staff_user = User.objects.create_user(
            username='staff_report',
            email='staff@zyndesk.corezyn.in',
            password='Password123!',
            is_staff=True,
            is_superuser=False,
        )
        self.client_http = HttpClient()

        self.profile = CompanyProfile.objects.create(
            company_name='Test Desk Solutions',
            email='contact@testdesk.com',
            phone1='+919876543210',
        )

        self.smtp = SMTPSettings.get_settings()
        self.smtp.host = 'smtp.example.com'
        self.smtp.port = 587
        self.smtp.username = 'notifications@example.com'
        self.smtp.password = 'supersecret'
        self.smtp.from_email = 'Test Desk <notifications@example.com>'
        self.smtp.notify_daily_report = True
        self.smtp.daily_report_email = 'reports@example.com'
        self.smtp.is_verified = True
        self.smtp.save()

    def test_generate_daily_email_report_context(self):
        ctx = generate_daily_email_report_context()
        self.assertIn('company_name', ctx)
        self.assertIn('target_date_str', ctx)
        self.assertIn('tickets_created_count', ctx)
        self.assertIn('total_inflows', ctx)
        self.assertIn('total_expenses', ctx)
        self.assertIn('closing_cash', ctx)

    def test_render_daily_email_report(self):
        html, text, ctx = render_daily_email_report()
        self.assertIn('Daily Business Summary', html)
        self.assertIn(ctx['company_name'], html)
        self.assertIn('OPERATIONAL WORKLOAD', text)
        self.assertIn('FINANCIAL DAYBOOK', text)

    def test_send_daily_email_report_unconfigured_smtp(self):
        self.smtp.host = ''
        self.smtp.save()

        result = send_daily_email_report(recipient_emails='test@example.com')
        self.assertFalse(result['ok'])
        self.assertIn('not configured', result['error'])

    @patch('django.core.mail.EmailMultiAlternatives.send')
    def test_send_daily_email_report_success(self, mock_send):
        mock_send.return_value = 1

        result = send_daily_email_report(
            recipient_emails='manager@example.com',
        )
        self.assertTrue(result['ok'])
        self.assertIn('manager@example.com', result['sent_recipients'])
        mock_send.assert_called_once()

        self.smtp.refresh_from_db()
        self.assertIsNotNone(self.smtp.daily_report_last_sent_date)

    @patch('django.core.mail.EmailMultiAlternatives.send')
    def test_email_daily_report_send_api(self, mock_send):
        mock_send.return_value = 1
        self.client_http.force_login(self.superadmin)

        url = reverse('email_daily_report_send_api')
        response = self.client_http.post(
            url,
            data={'date': '2026-11-23', 'email': 'owner@example.com'},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['ok'])
        self.assertIn('owner@example.com', data['sent_recipients'])

    def test_email_daily_report_preview_api(self):
        self.client_http.force_login(self.superadmin)

        url = reverse('email_daily_report_preview_api')
        response = self.client_http.get(url, {'date': '2026-11-23'})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['ok'])
        self.assertIn('html', data)
        self.assertIn('text', data)

    def test_management_command_dry_run(self):
        # Verify management command runs dry-run without exception
        call_command('send_daily_email_report', dry_run=True, force=True)
