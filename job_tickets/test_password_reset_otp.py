from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .access_control import apply_staff_access
from .forms import WhatsAppIntegrationSettingsForm
from .models import (
    CompanyUserMembership,
    CompanyWorkspace,
    PasswordResetOTP,
    SMTPSettings,
    WhatsAppIntegrationSettings,
)
from .utils.email_service import mask_email


class PasswordResetOTPAndWhatsAppFormTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username='otp_admin',
            email='adminowner@example.com',
            password='OldPassword123!',
            is_staff=True,
        )
        apply_staff_access(self.admin, {'staff_dashboard', 'company_settings'})
        self.workspace = CompanyWorkspace.objects.create(name='OTP Test WS', owner=self.admin)
        CompanyUserMembership.objects.create(
            workspace=self.workspace,
            user=self.admin,
            role=CompanyUserMembership.ROLE_ADMIN,
        )
        self.user = User.objects.create_user(
            username='staff_two',
            email='anasrawuthar@gmail.com',
            password='InitialPassword123!',
            is_staff=True,
        )
        CompanyUserMembership.objects.create(
            workspace=self.workspace,
            user=self.user,
            role=CompanyUserMembership.ROLE_STAFF,
        )
        self.user.security_profile.verified_at = timezone.now()
        self.user.security_profile.save(update_fields=['verified_at'])
        self.smtp = SMTPSettings.objects.create(
            workspace=self.workspace,
            host='smtp.example.com',
            port=587,
            username='noreply@example.com',
            password='secret',
            use_tls=True,
            is_verified=True,
            enable_password_reset_otp=True,
        )

    def test_mask_email(self):
        masked = mask_email('anasrawuthar@gmail.com')
        self.assertTrue(masked.startswith('an'))
        self.assertIn('ar@gm', masked)
        self.assertTrue(masked.endswith('.com'))
        self.assertNotEqual(masked, 'anasrawuthar@gmail.com')
        self.assertEqual(mask_email(''), '***')

    @patch('job_tickets.utils.email_service.send_password_reset_otp_email')
    def test_full_forgot_password_otp_flow(self, mock_send):
        mock_send.return_value = (True, 'OTP sent.')

        # Step 1: request OTP
        resp1 = self.client.post(reverse('forgot_password'), {'identifier': 'staff_two'})
        self.assertRedirects(resp1, reverse('forgot_password_verify'))
        mock_send.assert_called_once()
        sent_otp = mock_send.call_args.args[1]
        self.assertEqual(len(sent_otp), 6)

        # Verify masked email shown on verify page
        verify_get = self.client.get(reverse('forgot_password_verify'))
        self.assertEqual(verify_get.status_code, 200)
        self.assertContains(verify_get, 'your verified email')

        # Wrong OTP increments attempts
        bad_verify = self.client.post(reverse('forgot_password_verify'), {'action': 'verify', 'otp': '000000' if sent_otp != '000000' else '111111'})
        self.assertEqual(bad_verify.status_code, 200)
        self.assertContains(bad_verify, 'Invalid OTP')

        # Correct OTP advances to reset step
        good_verify = self.client.post(reverse('forgot_password_verify'), {'action': 'verify', 'otp': sent_otp})
        self.assertRedirects(good_verify, reverse('forgot_password_reset'))

        # Step 3: set new password
        reset_resp = self.client.post(reverse('forgot_password_reset'), {
            'new_password': 'BrandNewStrongPassword9!',
            'confirm_password': 'BrandNewStrongPassword9!',
        })
        self.assertRedirects(reset_resp, reverse('login'))

        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('BrandNewStrongPassword9!'))
        self.assertFalse(PasswordResetOTP.objects.filter(user=self.user, is_used=False).exists())

    def test_expired_otp_rejected(self):
        session = self.client.session
        session['pwd_reset_user_id'] = self.user.id
        session['pwd_reset_masked_email'] = mask_email(self.user.email)
        session.save()
        PasswordResetOTP.objects.create(
            user=self.user,
            email=self.user.email,
            otp_hash=make_password('123456'),
            expires_at=timezone.now() - timedelta(minutes=1),
        )
        resp = self.client.post(reverse('forgot_password_verify'), {'action': 'verify', 'otp': '123456'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'expired')

    @patch('job_tickets.utils.email_service.send_password_reset_otp_email')
    def test_admin_smtp_send_reset_otp_for_second_user(self, mock_send):
        mock_send.return_value = (True, f'OTP sent to {mask_email(self.user.email)}.')
        self.client.force_login(self.admin)
        resp = self.client.post(reverse('smtp_send_user_reset_otp_api'), {'user_id': str(self.user.id)})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['masked_email'], mask_email(self.user.email))
        mock_send.assert_called_once()

    def test_whatsapp_form_hides_legacy_bridge_qr_option(self):
        wa = WhatsAppIntegrationSettings.objects.create(
            workspace=self.workspace,
            delivery_method=WhatsAppIntegrationSettings.DELIVERY_BRIDGE,
        )
        form = WhatsAppIntegrationSettingsForm(instance=wa)
        choice_values = [val for val, _ in form.fields['delivery_method'].choices]
        self.assertNotIn(WhatsAppIntegrationSettings.DELIVERY_BRIDGE, choice_values)
        self.assertIn(WhatsAppIntegrationSettings.DELIVERY_EXTERNAL, choice_values)
        self.assertIn(WhatsAppIntegrationSettings.DELIVERY_CLOUD_API, choice_values)
        self.assertEqual(form.initial['delivery_method'], WhatsAppIntegrationSettings.DELIVERY_EXTERNAL)
