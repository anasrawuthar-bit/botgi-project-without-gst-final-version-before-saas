from decimal import Decimal
from datetime import timedelta
from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from job_tickets.models import CompanyProfile, CompanyUserMembership, CompanyWorkspace, WhatsAppPendingLead
from job_tickets.models_crm import CRMNotification, LeadPayment, SalesLead, sync_due_and_overdue_notifications_for_user
from job_tickets.whatsapp_service import accept_pending_whatsapp_lead


class CRMNotificationTests(TestCase):
    def setUp(self):
        self.staff_a = User.objects.create_user(username='crm_staff_a', password='pw', is_staff=True, is_superuser=True)
        self.staff_b = User.objects.create_user(username='crm_staff_b', password='pw', is_staff=True)
        self.workspace = CompanyWorkspace.objects.create(
            name='Test CRM Workspace',
            slug='test-crm-ws',
            status=CompanyWorkspace.STATUS_ACTIVE,
            owner=self.staff_a,
        )
        self.company = CompanyProfile.get_profile(workspace=self.workspace)
        for u in (self.staff_a, self.staff_b):
            CompanyUserMembership.objects.create(
                workspace=self.workspace,
                user=u,
                role=CompanyUserMembership.ROLE_STAFF,
                is_active=True,
            )

    def test_due_today_and_overdue_deduped_and_excludes_closed(self):
        today = timezone.localdate()
        SalesLead.objects.create(
            company=self.company,
            title='Due Today Lead',
            customer_name='Alice',
            customer_phone='9000000001',
            stage='new',
            next_follow_up=today,
            assigned_to=self.staff_a,
            created_by=self.staff_a,
        )
        SalesLead.objects.create(
            company=self.company,
            title='Overdue Lead',
            customer_name='Bob',
            customer_phone='9000000002',
            stage='quote_sent',
            next_follow_up=today - timedelta(days=2),
            assigned_to=self.staff_a,
            created_by=self.staff_a,
        )
        SalesLead.objects.create(
            company=self.company,
            title='Closed Won Lead',
            customer_name='Charlie',
            customer_phone='9000000003',
            stage='won',
            next_follow_up=today - timedelta(days=1),
            assigned_to=self.staff_a,
            created_by=self.staff_a,
        )

        created1 = sync_due_and_overdue_notifications_for_user(self.staff_a, company=self.company)
        self.assertEqual(created1, 2)
        created2 = sync_due_and_overdue_notifications_for_user(self.staff_a, company=self.company)
        self.assertEqual(created2, 0)

        events = set(CRMNotification.objects.filter(recipient=self.staff_a).values_list('event_type', flat=True))
        self.assertEqual(events, {'due_today', 'overdue'})

    def test_notifications_api_and_mark_read_and_pipeline_ui(self):
        today = timezone.localdate()
        lead = SalesLead.objects.create(
            company=self.company,
            title='API Lead',
            customer_name='Dina',
            customer_phone='9000000004',
            stage='new',
            next_follow_up=today,
            assigned_to=self.staff_a,
            created_by=self.staff_a,
        )

        client = Client()
        client.force_login(self.staff_a)

        resp = client.get(reverse('crm_notifications_api'), HTTP_HOST='localhost')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['unread_count'], 1)
        notif_id = data['notifications'][0]['id']

        read_resp = client.post(
            reverse('crm_notifications_mark_read_api'),
            {'notification_id': notif_id},
            HTTP_HOST='localhost',
        )
        self.assertEqual(read_resp.status_code, 200)
        self.assertEqual(read_resp.json()['unread_count'], 0)

        # Pipeline renders bell & sidebar badge
        pipe_resp = client.get(reverse('crm_pipeline'), HTTP_HOST='localhost')
        self.assertEqual(pipe_resp.status_code, 200)
        html = pipe_resp.content.decode()
        self.assertIn('crmNotifDropdownBtn', html)
        self.assertIn('sidebar-crm-notif-badge', html)
        self.assertIn('ZynDeskCrmNotifs', html)

        # Transfer initiate notifies staff_b
        t_resp = client.post(
            reverse('crm_lead_transfer_initiate', args=[lead.id]),
            {'target_user_id': self.staff_b.id, 'transfer_notes': 'Please follow up'},
            HTTP_HOST='localhost',
        )
        self.assertEqual(t_resp.status_code, 302)
        self.assertTrue(
            CRMNotification.objects.filter(recipient=self.staff_b, event_type='transfer_request', lead=lead).exists()
        )

    def test_whatsapp_pending_lead_assignment_notifies_assignee(self):
        pending = WhatsAppPendingLead.objects.create(
            phone='919000000099',
            customer_name='WA Lead',
            source=WhatsAppPendingLead.SOURCE_META_AD,
            initial_message='Need CCTV quote',
        )
        lead = accept_pending_whatsapp_lead(pending, actor=self.staff_a, assignee=self.staff_b)
        self.assertTrue(
            CRMNotification.objects.filter(
                recipient=self.staff_b,
                lead=lead,
                event_type=CRMNotification.EventType.LEAD_ASSIGNED,
            ).exists()
        )

    def test_won_lead_reminders_active_until_balance_cleared(self):
        today = timezone.localdate()
        won_lead = SalesLead.objects.create(
            company=self.company,
            title='Won With Balance',
            customer_name='Evan',
            customer_phone='9000000088',
            stage='won',
            deal_value=Decimal('10000.00'),
            next_follow_up=today,
            assigned_to=self.staff_a,
            created_by=self.staff_a,
        )
        LeadPayment.objects.create(
            lead=won_lead,
            amount=Decimal('4000.00'),
            payment_date=today,
            created_by=self.staff_a,
        )
        self.assertTrue(won_lead.allows_follow_up_reminders)
        self.assertTrue(won_lead.is_due_today)
        created = sync_due_and_overdue_notifications_for_user(self.staff_a, company=self.company)
        self.assertEqual(created, 1)

        # Clear remaining balance via payment view -> auto-clears unread follow-up notification
        client = Client()
        client.force_login(self.staff_a)
        resp = client.post(
            reverse('crm_lead_payment_add', args=[won_lead.id]),
            {'amount': '6000.00', 'payment_method': 'upi'},
            HTTP_HOST='localhost',
        )
        self.assertEqual(resp.status_code, 302)
        won_lead.refresh_from_db()
        self.assertFalse(won_lead.allows_follow_up_reminders)
        self.assertFalse(won_lead.is_due_today)
        self.assertEqual(
            CRMNotification.objects.filter(lead=won_lead, is_read=False).count(),
            0,
        )
