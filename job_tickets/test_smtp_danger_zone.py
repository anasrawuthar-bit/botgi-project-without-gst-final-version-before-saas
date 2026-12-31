import datetime
from decimal import Decimal
from django.contrib.auth.models import User
from django.test import TestCase, Client as HttpClient
from django.utils import timezone

from .models import (
    Client,
    DailyJobCodeSequence,
    DataWipeRecoveryVault,
    Expense,
    JobTicket,
    ServiceLog,
    SMTPSettings,
)
from .forms import SMTPSettingsForm
from .utils.data_vault_manager import (
    create_vault_snapshot,
    execute_factory_reset,
    restore_vault_snapshot,
)


class SMTPSettingsAndDangerZoneTests(TestCase):
    def setUp(self):
        self.superadmin = User.objects.create_superuser(
            username='superadmin',
            email='admin@zyndesk.corezyn.in',
            password='Password123!',
        )
        self.staff_user = User.objects.create_user(
            username='regularstaff',
            email='staff@zyndesk.corezyn.in',
            password='Password123!',
            is_staff=True,
            is_superuser=False,
        )
        self.client_http = HttpClient()

    def test_disconnect_confirmation_and_preferences(self):
        config = SMTPSettings.objects.create(host='mail.example.org', password='private',
            is_verified=True, notify_daily_report=True, daily_report_email='ops@example.org')
        url = '/staff/smtp/disconnect/'
        data = {'confirm':'disconnect', 'revision':config.updated_at.isoformat()}
        self.client_http.force_login(self.staff_user)
        self.assertEqual(self.client_http.post(url,data).status_code,403)
        self.client_http.force_login(self.superadmin)
        self.assertEqual(self.client_http.get(url).status_code,405)
        self.assertEqual(self.client_http.post(url).status_code,400)
        self.assertEqual(self.client_http.post(url,dict(data,revision='old')).status_code,409)
        self.assertTrue(self.client_http.post(url,data).json()['ok'])
        config.refresh_from_db()
        self.assertFalse(config.host or config.password or config.is_verified)
        self.assertTrue(config.notify_daily_report and config.enable_password_reset_otp)
        self.assertEqual(config.connection_events.get().actor,self.superadmin.username)
        self.assertEqual(config.daily_report_email,'ops@example.org')
        self.client_http.post('/staff/company-profile/',{'smtp_otp_submit':'1','host':'unexpected'})
        config.refresh_from_db()
        self.assertFalse(config.enable_password_reset_otp or config.host)
        self.assertTrue(config.notify_daily_report)

    def test_connection_and_automation_save_independently(self):
        config = SMTPSettings.objects.create(host='smtp.example.org', username='user', password='private',
            is_verified=True, notify_daily_report=True, daily_report_email='ops@example.org')
        self.client_http.force_login(self.superadmin)
        url = '/staff/company-profile/'
        self.client_http.post(url, {'smtp_settings_submit':'1','smtp_revision':config.updated_at.isoformat(),
            'host':config.host,'username':'user','port':'465','use_ssl':'on','password':''})
        config.refresh_from_db()
        self.assertEqual(config.port,465)
        self.assertTrue(config.notify_daily_report and config.enable_password_reset_otp)
        self.assertEqual(config.password,'private')
        self.client_http.post(url, {'smtp_automation_submit':'1','daily_report_time':'15:00',
            'daily_report_email':'new@example.org'})
        config.refresh_from_db()
        self.assertEqual(config.daily_report_email,'new@example.org')
        self.assertEqual(config.password,'private')
        self.assertEqual(config.port,465)
        self.assertTrue(config.enable_password_reset_otp)

    def test_auto_check_and_failure(self):
        from .utils.smtp_manager import check_due_connections, get_smtp_backend
        from unittest.mock import patch
        config = SMTPSettings.objects.create(host='smtp.example.org')
        with patch('job_tickets.utils.smtp_manager.get_smtp_backend') as backend:
            backend.return_value.__enter__.return_value.connection.noop.return_value=(250,b'OK')
            check_due_connections()
            check_due_connections()
            backend.assert_called_once()
            backend.return_value.send_messages.assert_not_called()
        config.refresh_from_db()
        self.assertTrue(config.is_verified)
        with patch('django.core.mail.backends.smtp.EmailBackend.send_messages',side_effect=OSError):
            with self.assertRaises(OSError):
                get_smtp_backend(config).send_messages([object()])
        config.refresh_from_db()
        self.assertFalse(config.is_verified)
        self.assertEqual(config.connection_events.count(),2)

    def test_saved_password_is_private_and_bound_to_server(self):
        smtp = SMTPSettings(host='smtp.example.org', username='sender', password='private-value')
        self.assertNotIn('private-value', str(SMTPSettingsForm(instance=smtp)['password']))
        data = dict(host=smtp.host, port=587, username=smtp.username, use_tls=True)
        form = SMTPSettingsForm(data=data, instance=smtp)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['password'], 'private-value')
        data['host'] = 'other.example.org'
        self.assertIn('password', SMTPSettingsForm(data=data, instance=smtp).errors)

    def test_failed_replacement_keeps_verified_mail_server(self):
        from unittest.mock import patch
        config = SMTPSettings.get_settings(workspace=None)
        config.host = 'original.example.org'
        config.is_verified = True
        config.save()
        self.client_http.force_login(self.superadmin)
        with patch('job_tickets.utils.smtp_manager.EmailMessage.send', return_value=0) as send:
            response = self.client_http.post('/staff/smtp/test/', {
                'host': 'candidate.example.org', 'from_email': 'test@example.org',
                'test_email': 'test@example.org', 'port': '587', 'use_tls': 'on',
            })
            send.assert_called_once()
            self.assertFalse(response.json()['ok'])
        config.refresh_from_db()
        self.assertEqual(config.host, 'original.example.org')
        self.assertTrue(config.is_verified)

    def test_repeat_email_tests_keep_password_and_have_distinct_subjects(self):
        from unittest.mock import patch
        config = SMTPSettings.get_settings(workspace=None)
        config.host = 'smtp.example.org'
        config.username = config.from_email = 'sender@example.org'
        config.password = 'saved-only'
        config.save()
        self.client_http.force_login(self.superadmin)
        page = self.client_http.get('/staff/company-profile/?tab=smtp-settings')
        self.assertContains(page, 'id="smtp-connection"')
        self.assertNotContains(page, 'saved-only')
        with patch('job_tickets.utils.smtp_manager.EmailMessage.send', autospec=True, return_value=1) as send:
            for _ in range(2):
                result = self.client_http.post('/staff/smtp/test/', {
                    'host': config.host, 'port': '587', 'username': config.username,
                    'from_email': config.from_email, 'use_tls': '1', 'password': '',
                    'test_email': 'test@example.org',
                }).json()
                self.assertTrue(result['ok'], result)
            self.assertEqual(send.call_count, 2)
            self.assertEqual(len({call.args[0].subject for call in send.call_args_list}), 2)
        config.refresh_from_db()
        self.assertTrue(config.is_verified)
        self.assertEqual(config.password, 'saved-only')

    def test_no_delivery_does_not_verify_smtp(self):
        from unittest.mock import patch
        from .models import SMTPSettings
        from .utils.smtp_manager import test_smtp_connection
        config = SMTPSettings.objects.create(host='smtp.example.org', is_verified=True)
        with patch('job_tickets.utils.smtp_manager.EmailMessage.send', return_value=0):
            success, _ = test_smtp_connection(config, 'test@example.org')
        config.refresh_from_db()
        self.assertFalse(success)
        self.assertFalse(config.is_verified)

    def test_smtp_settings_defaults_and_form_validation(self):
        """Verify SMTPSettings model creation and form mutually-exclusive TLS/SSL rule."""
        smtp = SMTPSettings.get_settings()
        self.assertIsNotNone(smtp)
        self.assertFalse(smtp.is_verified)
        self.assertEqual(smtp.port, 587)

        # Form: cannot have both TLS and SSL enabled
        form_invalid = SMTPSettingsForm(data={
            'host': 'smtp.gmail.com',
            'port': 587,
            'username': 'test@gmail.com',
            'password': 'secretpassword',
            'use_tls': True,
            'use_ssl': True,
            'from_email': 'test@gmail.com',
        })
        self.assertFalse(form_invalid.is_valid())
        self.assertIn('use_ssl', form_invalid.errors)

        form_valid = SMTPSettingsForm(data={
            'host': 'smtp.gmail.com',
            'port': 587,
            'username': 'test@gmail.com',
            'password': 'secretpassword',
            'use_tls': True,
            'use_ssl': False,
            'from_email': 'test@gmail.com',
        })
        self.assertTrue(form_valid.is_valid())

    def test_superadmin_exclusivity_for_danger_zone(self):
        """Regular staff (non-superuser) must be strictly blocked (403) from Danger Zone APIs."""
        self.client_http.force_login(self.staff_user)

        res_wipe = self.client_http.post('/staff/danger-zone/wipe-data/')
        self.assertEqual(res_wipe.status_code, 403)

        res_restore = self.client_http.post('/staff/danger-zone/restore-vault/')
        self.assertEqual(res_restore.status_code, 403)

    def test_danger_zone_decoupled_from_smtp_and_requires_password_phrase(self):
        """
        Danger Zone is completely decoupled from SMTP.
        It does not require SMTP verification, but requires Super Admin password
        and exact confirmation phrase.
        """
        self.client_http.force_login(self.superadmin)
        from .models import CompanyProfile
        profile = CompanyProfile.get_profile()
        profile.company_name = "Zyndesk HQ"
        profile.save()

        # SMTP is completely unverified
        smtp = SMTPSettings.get_settings()
        smtp.is_verified = False
        smtp.save()

        # 1. Invalid password
        res_bad_pw = self.client_http.post('/staff/danger-zone/wipe-data/', {
            'password': 'WrongPassword!',
            'confirm_phrase': f"CONFIRM DELETE ALL DATA - {profile.company_name}",
        })
        self.assertEqual(res_bad_pw.status_code, 400)
        self.assertIn('Incorrect Super Admin account password', res_bad_pw.json()['error'])

        # 2. Invalid phrase
        res_bad_phrase = self.client_http.post('/staff/danger-zone/wipe-data/', {
            'password': 'Password123!',
            'confirm_phrase': 'WRONG PHRASE',
        })
        self.assertEqual(res_bad_phrase.status_code, 400)
        self.assertIn('Confirmation text does not match', res_bad_phrase.json()['error'])

        # 3. Successful execution without any SMTP requirement
        res_ok = self.client_http.post('/staff/danger-zone/wipe-data/', {
            'password': 'Password123!',
            'confirm_phrase': f"CONFIRM DELETE ALL DATA - {profile.company_name}",
        })
        self.assertEqual(res_ok.status_code, 200)
        self.assertTrue(res_ok.json()['ok'])
        self.assertIn('Factory data reset executed successfully', res_ok.json()['message'])

    def test_30_day_recovery_vault_and_smart_conflict_resolution(self):
        """
        Full lifecycle test:
        1. Create operational data (Jobs, Clients, Expenses, ServiceLogs).
        2. Execute Factory Reset -> creates 30-day vault and wipes active tables.
        3. Create a NEW post-wipe job with the SAME job_code as an old job.
        4. Restore Vault -> restores historical jobs.
        5. Verify NEW job remains 100% intact, and colliding restored job gets '-R' suffix.
        """
        # 1. Create historical operational records
        c1 = Client.objects.create(name='Original Client A', phone='9876543210')
        job1 = JobTicket.objects.create(
            job_code='GI-261122-001',
            customer_name='Original Client A',
            customer_phone='9876543210',
            device_type='Laptop',
            reported_issue='Broken Screen',
        )
        log1 = ServiceLog.objects.create(
            job_ticket=job1,
            description='Replaced LCD Screen',
            service_charge=Decimal('1500.00'),
        )
        job2 = JobTicket.objects.create(
            job_code='GI-261122-002',
            customer_name='Original Client B',
            customer_phone='9123456780',
            device_type='Desktop',
            reported_issue='No Power',
        )
        exp1 = Expense.objects.create(
            title='Workshop Supplies',
            amount=Decimal('450.00'),
            category='supplies',
        )

        self.assertEqual(JobTicket.objects.count(), 2)
        self.assertEqual(Client.objects.count(), 1)
        self.assertEqual(Expense.objects.count(), 1)

        # 2. Execute Factory Reset
        reset_res = execute_factory_reset(self.superadmin)
        self.assertTrue(reset_res['ok'])
        vault_id = reset_res['vault_id']

        # Verify active operational tables are cleanly wiped
        self.assertEqual(JobTicket.objects.count(), 0)
        self.assertEqual(ServiceLog.objects.count(), 0)
        self.assertEqual(Expense.objects.count(), 0)
        self.assertEqual(Client.objects.count(), 0)

        # Verify 30-Day Recovery Vault snapshot exists
        vault = DataWipeRecoveryVault.objects.get(vault_id=vault_id)
        self.assertEqual(vault.status, DataWipeRecoveryVault.STATUS_ACTIVE)
        self.assertEqual(vault.summary_meta['jobs_count'], 2)
        self.assertFalse(vault.is_expired)
        self.assertGreaterEqual(vault.days_remaining, 29)

        # 3. Simulate new repair ticket intake AFTER the wipe with conflicting code 'GI-261122-001'
        new_customer_job = JobTicket.objects.create(
            job_code='GI-261122-001',
            customer_name='New Walk-in Customer C',
            customer_phone='9998887776',
            device_type='MacBook Pro',
            reported_issue='Keyboard Liquid Spill',
        )
        self.assertEqual(JobTicket.objects.count(), 1)

        # 4. Execute Restore from Vault
        restore_res = restore_vault_snapshot(vault, self.superadmin)
        self.assertTrue(restore_res['ok'])
        self.assertEqual(restore_res['conflicts_resolved'], 1)
        self.assertEqual(restore_res['restored_jobs_count'], 2)

        # 5. Verify Smart Non-Destructive Conflict Resolution
        # Total jobs should now be 3 (1 newly created + 2 restored)
        self.assertEqual(JobTicket.objects.count(), 3)

        # The new active job must remain 100% UNTOUCHED
        intact_new_job = JobTicket.objects.get(id=new_customer_job.id)
        self.assertEqual(intact_new_job.job_code, 'GI-261122-001')
        self.assertEqual(intact_new_job.customer_name, 'New Walk-in Customer C')

        # The conflicting restored historical job must have '-R' suffix
        restored_collided_job = JobTicket.objects.filter(customer_name='Original Client A').first()
        self.assertIsNotNone(restored_collided_job)
        self.assertEqual(restored_collided_job.job_code, 'GI-261122-001-R')
        self.assertIn('Restored from 30-Day Backup', restored_collided_job.reported_issue)

        # The non-conflicting historical job keeps its original code
        restored_clean_job = JobTicket.objects.filter(customer_name='Original Client B').first()
        self.assertIsNotNone(restored_clean_job)
        self.assertEqual(restored_clean_job.job_code, 'GI-261122-002')

        # Relational integrity: ServiceLog must be remapped to the restored job
        restored_log = ServiceLog.objects.filter(job_ticket=restored_collided_job).first()
        self.assertIsNotNone(restored_log)
        self.assertEqual(restored_log.description, 'Replaced LCD Screen')

        # Vault status must be marked RESTORED
        vault.refresh_from_db()
        self.assertEqual(vault.status, DataWipeRecoveryVault.STATUS_RESTORED)
        self.assertEqual(vault.restored_by, self.superadmin)
