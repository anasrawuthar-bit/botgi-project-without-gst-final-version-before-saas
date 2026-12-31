from unittest.mock import patch
from django.test import TestCase
from django.core.cache import cache
from django.contrib.auth.models import User,Group
from django.urls import reverse
from django.utils import timezone
from . import security
from .models import PasswordResetOTP
from .views.auth_views import _issue_password_reset_otp


class IdentityTests(TestCase):
    def setUp(self):
        cache.clear()
        with patch('job_tickets.security.mail',return_value=True) as send:
            with self.captureOnCommitCallbacks(execute=True):
                self.user=User.objects.create_user('tech_security','qa@example.org','A-valid-Password-12')
            self.token=send.call_args.args[2].split('#')[1].split()[0]
        self.user.groups.add(Group.objects.get_or_create(name='Technicians')[0])

    def confirm(self):
        self.client.post(reverse('confirm_email'),{'token':self.token})
        self.assertTrue(security.verified(self.user))

    def test_pending(self):
        self.assertIsNone(security.resolve(self.user.email))
        self.assertEqual(security.resolve(self.user.username),self.user)
        self.assertFalse(_issue_password_reset_otp(self.user)[0])
        for identifier in (self.user.email,self.user.username):
            self.client.post(reverse('forgot_password'),{'identifier':identifier})
        self.assertEqual(PasswordResetOTP.objects.count(),0)
        self.assertEqual(self.client.post(reverse('mobile_api_login'),{'username':self.user.username,'password':'A-valid-Password-12'}).status_code,200)

    def test_link(self):
        self.confirm()
        self.assertContains(self.client.post(reverse('confirm_email'),{'token':self.token}),'expired')
        self.assertEqual(security.resolve('QA@EXAMPLE.ORG'),self.user)
        self.user.email='changed@example.org'
        self.user.save()
        self.assertFalse(security.verified(self.user))
        self.assertIsNone(security.resolve(self.user.email))
        self.assertIsNone(security.resolve('qa@example.org'))

    def test_devices(self):
        self.confirm()
        with patch('job_tickets.security.mail'):
            r=self.client.post(reverse('mobile_api_login'),{'username':self.user.email,'password':'A-valid-Password-12'})
        token='Bearer '+r.json()['access_token']
        self.assertTrue(self.client.get(reverse('mobile_security'),HTTP_AUTHORIZATION=token).json()['verified'])
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse('account_security')).status_code,200)
        self.client.post(reverse('account_security'),{'action':'revoke','device':'others'})
        self.assertEqual(self.client.get(reverse('mobile_security'),HTTP_AUTHORIZATION=token).status_code,401)

    def test_web(self):
        self.confirm()
        r=self.client.post(reverse('login'),{'username':'QA@example.org','password':'A-valid-Password-12'})
        self.assertEqual(r.status_code,302)
        self.assertEqual(int(self.client.session['_auth_user_id']),self.user.pk)

    def test_recovery(self):
        self.confirm()
        with patch('job_tickets.utils.email_service.send_password_reset_otp_email',return_value=(True,'sent')) as send:
            self.client.post(reverse('forgot_password'),{'identifier':self.user.email})
        code=send.call_args.args[1]
        self.client.post(reverse('forgot_password_verify'),{'otp':code})
        self.assertIn('pwd_reset_token',self.client.session)
        self.user.email='new@example.org'
        self.user.save()
        self.assertEqual(self.client.get(reverse('forgot_password_reset')).status_code,302)

    def test_limits(self):
        self.confirm()
        for i in range(5):
            self.client.post(reverse('login'),{'username':self.user.username,'password':'bad'})
        self.assertEqual(self.client.post(reverse('mobile_api_login'),{'username':self.user.email,'password':'bad'}).status_code,429)

    def test_expired_and_replaced_links(self):
        from datetime import timedelta
        security.AccountSecurity.objects.filter(user=self.user).update(sent_at=timezone.now()-timedelta(days=2))
        self.client.post(reverse('confirm_email'),{'token':self.token})
        self.assertFalse(security.verified(self.user))
        cache.clear()
        with patch('job_tickets.security.mail',return_value=True) as send:
            self.assertTrue(security.send_link(self.user.pk))
            self.assertFalse(security.send_link(self.user.pk))
            replacement=send.call_args.args[2].split('#')[1].split()[0]
        self.client.post(reverse('confirm_email'),{'token':self.token})
        self.assertFalse(security.verified(self.user))
        self.token=replacement
        self.confirm()

    def test_duplicate(self):
        from django.core.exceptions import ValidationError
        with self.assertRaises(ValidationError):
            User.objects.create_user('another','QA@example.org')

    def test_admin_password_login_without_second_step(self):
        self.confirm()
        self.user.is_superuser = self.user.is_staff = True
        self.user.save()
        login = reverse('login')
        self.assertNotContains(self.client.get(login), 'name="factor"')
        for identifier in (self.user.username, self.user.email):
            response = self.client.post(login, {'username':identifier, 'password':'A-valid-Password-12'})
            self.assertEqual(response.status_code, 302)
            self.assertEqual(int(self.client.session['_auth_user_id']), self.user.pk)
            self.assertNotContains(self.client.get(reverse('account_security')), 'Authenticator app')
            self.client.logout()

    def test_recovery_never_uses_another_workspace_mail_server(self):
        from .models import CompanyWorkspace, SMTPSettings
        from .utils.email_service import send_password_reset_otp_email
        other = CompanyWorkspace.objects.create(name='Other', owner=self.user)
        SMTPSettings.objects.create(workspace=other, host='unrelated.invalid')
        with patch('job_tickets.utils.email_service.get_smtp_backend') as backend:
            self.assertFalse(send_password_reset_otp_email(self.user, '123456')[0])
            backend.assert_not_called()

    def test_legacy_shared_email_requires_unique_address(self):
        other = User.objects.create_user('legacy')
        User.objects.filter(pk=other.pk).update(email=self.user.email)
        security.AccountSecurity.objects.filter(user=self.user).update(address=None)
        cache.clear()
        with patch('job_tickets.security.mail',return_value=True) as send:
            self.assertIn('shared',security.resend_message(self.user))
            send.assert_not_called()
            User.objects.filter(pk=other.pk).update(email='')
            self.assertEqual(security.resend_message(self.user),'Verification link sent.')
            self.token=send.call_args.args[2].split('#')[1].split()[0]
            self.confirm()

    def test_browser_verification_with_csrf(self):
        from django.test import Client
        browser = Client(enforce_csrf_checks=True)
        url = reverse('confirm_email')
        page = browser.get(url, secure=True)
        self.assertContains(page, 'name="referrer" content="same-origin"')
        data = {'token': self.token, 'csrfmiddlewaretoken': page.cookies['csrftoken'].value}
        self.assertEqual(browser.post(url, data, secure=True, HTTP_ORIGIN='null').status_code, 403)
        self.assertFalse(security.verified(self.user))
        response = browser.post(url, data, secure=True, HTTP_ORIGIN='https://testserver')
        self.assertContains(response, 'Email verified.')
        self.assertTrue(security.verified(self.user))
