import json
from django.test import TestCase, Client as TestClient
from django.contrib.auth.models import User, Group
from django.urls import reverse

from job_tickets.models import (
    CompanyWorkspace,
    CompanyProfile,
    CompanyUserMembership,
    TechnicianProfile,
    JobTicket,
    Client as CustomerClient,
)
from job_tickets.views.mobile_api_views import (
    _mobile_technician_can_change_status,
    _mobile_technician_status_choices,
)
from job_tickets.views.helpers import get_mobile_job_available_actions


class MobileReturnedStatusLockTests(TestCase):
    def setUp(self):
        self.client = TestClient()

        self.owner = User.objects.create_user(
            username="ws_owner",
            password="password123",
            is_staff=True,
            is_superuser=True,
        )

        self.workspace = CompanyWorkspace.objects.create(
            name="ZynDesk Labs",
            slug="zyndesk-lab",
            status=CompanyWorkspace.STATUS_ACTIVE,
            owner=self.owner,
        )
        self.company = CompanyProfile.get_profile(workspace=self.workspace)

        self.tech_group, _ = Group.objects.get_or_create(name='Technicians')

        self.tech_user = User.objects.create_user(
            username="tech_arun",
            password="password123",
            is_staff=False,
        )
        self.tech_user.groups.add(self.tech_group)

        CompanyUserMembership.objects.create(
            workspace=self.workspace,
            user=self.tech_user,
            role=CompanyUserMembership.ROLE_TECHNICIAN,
            is_active=True,
        )
        self.tech_profile = TechnicianProfile.objects.create(
            user=self.tech_user,
            workspace=self.workspace,
            unique_id="TECH-ARUN-01",
        )

        self.customer = CustomerClient.objects.create(
            workspace=self.workspace,
            name="Test Customer",
            phone="9876543210",
        )

        self.job = JobTicket.objects.create(
            workspace=self.workspace,
            job_code="JB-261123-001",
            customer_name="Test Customer",
            customer_phone="9876543210",
            assigned_to=self.tech_profile,
            status="Repairing",
            device_brand="HP",
            device_model="Pavilion",
            reported_issue="Motherboard short circuit",
        )

    def _auth_headers(self):
        login_url = reverse('mobile_api_login')
        res = self.client.post(
            login_url,
            json.dumps({'username': 'tech_arun', 'password': 'password123'}),
            content_type='application/json',
        )
        token = res.json().get('access_token') or res.json().get('token')
        return {'HTTP_AUTHORIZATION': f'Bearer {token}'}

    def test_returned_status_locks_permissions_and_choices(self):
        """Verify _mobile_technician_can_change_status and status choices are empty when Returned."""
        # 1. When in Repairing: can change status
        self.assertTrue(_mobile_technician_can_change_status(self.job))
        self.assertTrue(len(_mobile_technician_status_choices(self.job)) > 0)
        self.assertTrue(len(get_mobile_job_available_actions(self.tech_user, self.job)) > 0)

        # 2. Transition to Returned
        self.job.status = 'Returned'
        self.job.save(update_fields=['status'])

        # Now status changes MUST be permanently locked
        self.assertFalse(_mobile_technician_can_change_status(self.job))
        self.assertEqual(_mobile_technician_status_choices(self.job), [])
        self.assertEqual(get_mobile_job_available_actions(self.tech_user, self.job), [])

    def test_mobile_api_rejects_status_change_when_returned(self):
        """Technician calling update endpoint on returned job gets 403 status_locked."""
        headers = self._auth_headers()
        self.job.status = 'Returned'
        self.job.save(update_fields=['status'])

        update_url = reverse('mobile_api_job_technician_update', kwargs={'job_code': self.job.job_code})
        response = self.client.post(
            update_url,
            json.dumps({'status': 'Repairing', 'technician_notes': 'Trying to reopen'}),
            content_type='application/json',
            **headers,
        )
        self.assertEqual(response.status_code, 403)
        data = response.json()
        self.assertEqual(data.get('error'), 'status_locked')

    def test_mobile_api_rejects_actions_when_returned(self):
        """Technician calling job action on returned job gets 403 status_locked."""
        headers = self._auth_headers()
        self.job.status = 'Returned'
        self.job.save(update_fields=['status'])

        action_url = reverse('mobile_api_job_action', args=[self.job.job_code])
        for action_key in ['start', 'complete', 'under_inspection', 'mark_returned', 'request_specialized_service']:
            response = self.client.post(
                action_url,
                json.dumps({'action': action_key}),
                content_type='application/json',
                **headers,
            )
            self.assertEqual(response.status_code, 403)
            data = response.json()
            self.assertEqual(data.get('error'), 'status_locked')

    def test_marking_returned_via_action_locks_subsequent_updates(self):
        """Technician marks job returned via action, then cannot make any further status changes."""
        headers = self._auth_headers()
        action_url = reverse('mobile_api_job_action', args=[self.job.job_code])

        # Step 1: Mark as returned
        res = self.client.post(
            action_url,
            json.dumps({'action': 'mark_returned'}),
            content_type='application/json',
            **headers,
        )
        self.assertEqual(res.status_code, 200)

        self.job.refresh_from_db()
        self.assertEqual(self.job.status, 'Returned')

        # Step 2: Try to change status afterwards -> blocked!
        update_url = reverse('mobile_api_job_technician_update', kwargs={'job_code': self.job.job_code})
        res2 = self.client.post(
            update_url,
            json.dumps({'status': 'Completed'}),
            content_type='application/json',
            **headers,
        )
        self.assertEqual(res2.status_code, 403)
        self.assertEqual(res2.json().get('error'), 'status_locked')
