from decimal import Decimal
import json
from django.test import TestCase, Client as TestClient
from django.contrib.auth.models import User
from django.utils import timezone
from django.urls import reverse

from job_tickets.models import (
    CompanyWorkspace,
    CompanyProfile,
    CompanyUserMembership,
    Client as CustomerClient,
    SalesLead,
    LeadPayment,
    LeadActivityLog,
    CRMPipelineStage,
    CRMLeadCategory,
    FinancialAccount,
    AccountTransaction,
    get_or_create_default_crm_categories,
    get_or_create_default_crm_stages,
)


class CRMPaymentAndBalanceTests(TestCase):
    def setUp(self):
        self.client = TestClient()

        self.user = User.objects.create_user(
            username="crm_admin",
            password="password123",
            is_staff=True,
            is_superuser=True,
        )

        self.workspace = CompanyWorkspace.objects.create(
            name="GI CCTV & Systems",
            slug="gi-cctv",
            status=CompanyWorkspace.STATUS_ACTIVE,
            owner=self.user,
        )

        self.company = CompanyProfile.get_profile(workspace=self.workspace)

        CompanyUserMembership.objects.create(
            workspace=self.workspace,
            user=self.user,
            role=CompanyUserMembership.ROLE_ADMIN,
            is_active=True,
        )

        get_or_create_default_crm_categories(self.company)
        get_or_create_default_crm_stages(self.company)

        # Financial accounts
        FinancialAccount.ensure_default_accounts(self.workspace)
        self.cash_acc = FinancialAccount.get_default_cash_account(self.workspace)

        # Create sample sales lead
        self.lead = SalesLead.objects.create(
            company=self.company,
            title="8-Channel CCTV Installation",
            category="cctv",
            customer_name="John Doe",
            customer_phone="9876543210",
            stage="quote_sent",
            deal_value=Decimal("50000.00"),
            created_by=self.user,
        )

        self.client.login(username="crm_admin", password="password123")

    def test_lead_initial_financial_properties(self):
        """Lead starts with 0 paid, full balance due, and unpaid status."""
        self.assertEqual(self.lead.total_paid, Decimal("0.00"))
        self.assertEqual(self.lead.balance_amount, Decimal("50000.00"))
        self.assertEqual(self.lead.payment_status, "unpaid")
        self.assertEqual(self.lead.payment_progress_pct, 0)

    def test_lead_partial_and_full_payment_properties(self):
        """Payments update total_paid, balance_amount, and payment_status accurately."""
        # 1. First installment: 40% advance (20,000)
        p1 = LeadPayment.objects.create(
            lead=self.lead,
            amount=Decimal("20000.00"),
            payment_method="upi",
            reference_no="UPI-48291039",
            created_by=self.user,
        )
        self.assertTrue(p1.payment_code.startswith("PAY-"))
        self.assertEqual(self.lead.total_paid, Decimal("20000.00"))
        self.assertEqual(self.lead.balance_amount, Decimal("30000.00"))
        self.assertEqual(self.lead.payment_status, "partial")
        self.assertEqual(self.lead.payment_progress_pct, 40)

        # 2. Second installment: Final settlement (30,000)
        p2 = LeadPayment.objects.create(
            lead=self.lead,
            amount=Decimal("30000.00"),
            payment_method="bank_transfer",
            reference_no="IMPS-998877",
            created_by=self.user,
        )
        self.assertEqual(self.lead.total_paid, Decimal("50000.00"))
        self.assertEqual(self.lead.balance_amount, Decimal("0.00"))
        self.assertEqual(self.lead.payment_status, "paid")
        self.assertEqual(self.lead.payment_progress_pct, 100)

        # 3. Extra overpayment (2,000)
        LeadPayment.objects.create(
            lead=self.lead,
            amount=Decimal("2000.00"),
            payment_method="cash",
            created_by=self.user,
        )
        self.assertEqual(self.lead.total_paid, Decimal("52000.00"))
        self.assertEqual(self.lead.balance_amount, Decimal("0.00"))
        self.assertEqual(self.lead.payment_status, "overpaid")
        self.assertEqual(self.lead.payment_progress_pct, 100)

    def test_crm_lead_payment_add_view_success_and_stage_advance(self):
        """POST to payment add view creates LeadPayment, advances stage, and logs activity."""
        url = reverse("crm_lead_payment_add", kwargs={"lead_id": self.lead.id})
        post_data = {
            "amount": "25000.00",
            "payment_date": timezone.localdate().strftime("%Y-%m-%d"),
            "payment_method": "upi",
            "reference_no": "UTR-5544332211",
            "notes": "50% advance received for CCTV setup",
            "auto_advance_stage": "1",
        }

        response = self.client.post(url, data=post_data, follow=True)
        self.assertEqual(response.status_code, 200)

        # Verify payment created
        self.lead.refresh_from_db()
        self.assertEqual(self.lead.payments.count(), 1)
        payment = self.lead.payments.first()
        self.assertEqual(payment.amount, Decimal("25000.00"))
        self.assertEqual(payment.reference_no, "UTR-5544332211")
        self.assertEqual(self.lead.total_paid, Decimal("25000.00"))
        self.assertEqual(self.lead.balance_amount, Decimal("25000.00"))
        self.assertEqual(self.lead.payment_status, "partial")

        # Verify stage auto-advanced to in_progress
        self.assertEqual(self.lead.stage, "in_progress")

        # Verify activity logs
        logs = list(self.lead.activity_logs.all())
        action_types = [log.action_type for log in logs]
        self.assertIn("payment_received", action_types)
        self.assertIn("stage_change", action_types)

    def test_invalid_amount_date_account_and_failed_deposit_are_not_recorded(self):
        from unittest.mock import patch
        url = reverse('crm_lead_payment_add', args=[self.lead.id])
        headers = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}
        for data in [{'amount': v} for v in ('NaN', 'Infinity', '-1', '0.009', '10000000000')] + [
            {'amount':'1', 'payment_date':'2026-02-29'},
            {'amount':'1', 'financial_account':'99999999'},
        ]:
            self.assertEqual(self.client.post(url, data, **headers).status_code, 400)
        before = self.cash_acc.current_balance
        def fail(account, **kwargs):
            FinancialAccount.objects.filter(pk=account.pk).update(current_balance=Decimal('123.45'))
            raise ValueError('unavailable')
        with patch.object(FinancialAccount, 'deposit', fail):
            response = self.client.post(url, {'amount':'1.25', 'financial_account':self.cash_acc.pk}, **headers)
        self.assertEqual(response.status_code, 400)
        self.cash_acc.refresh_from_db()
        self.assertEqual(self.cash_acc.current_balance, before)
        self.assertFalse(self.lead.payments.exists())

    def test_crm_lead_payment_add_zero_amount_rejected(self):
        """Zero or negative amount is rejected."""
        url = reverse("crm_lead_payment_add", kwargs={"lead_id": self.lead.id})
        response = self.client.post(url, data={"amount": "0.00"}, follow=True)
        self.assertEqual(response.status_code, 200)
        self.lead.refresh_from_db()
        self.assertEqual(self.lead.payments.count(), 0)

    def test_crm_lead_payment_with_financial_account_deposit_and_deletion(self):
        """Recording payment with financial account deposits money and deletion reverses it."""
        initial_balance = self.cash_acc.current_balance
        url = reverse("crm_lead_payment_add", kwargs={"lead_id": self.lead.id})

        post_data = {
            "amount": "15000.00",
            "payment_date": timezone.localdate().strftime("%Y-%m-%d"),
            "payment_method": "cash",
            "financial_account": str(self.cash_acc.id),
            "reference_no": "REC-001",
            "notes": "Cash advance received at counter",
        }

        response = self.client.post(url, data=post_data, follow=True)
        self.assertEqual(response.status_code, 200)

        # Verify cash account balance increased
        self.cash_acc.refresh_from_db()
        self.assertEqual(self.cash_acc.current_balance, initial_balance + Decimal("15000.00"))

        payment = self.lead.payments.first()
        self.assertIsNotNone(payment.account_transaction)

        # Delete the payment
        del_url = reverse("crm_lead_payment_delete", kwargs={"payment_id": payment.id})
        del_resp = self.client.post(del_url, follow=True)
        self.assertEqual(del_resp.status_code, 200)

        # Verify payment deleted and cash account reversed
        self.assertEqual(self.lead.payments.count(), 0)
        self.cash_acc.refresh_from_db()
        self.assertEqual(self.cash_acc.current_balance, initial_balance)

        # Verify activity log
        logs = [log.action_type for log in self.lead.activity_logs.all()]
        self.assertIn("payment_deleted", logs)

    def test_crm_views_render_with_payments(self):
        """Lead detail and CRM pipeline views render without template errors."""
        LeadPayment.objects.create(
            lead=self.lead,
            amount=Decimal("10000.00"),
            payment_method="upi",
            created_by=self.user,
        )

        detail_url = reverse("crm_lead_detail", kwargs={"lead_id": self.lead.id})
        detail_resp = self.client.get(detail_url)
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, "Financial Settlement")
        self.assertContains(detail_resp, "Payment Received")
        self.assertContains(detail_resp, "Remaining Balance")
        self.assertContains(detail_resp, "Record Payment")

        pipeline_url = reverse("crm_pipeline")
        pipeline_resp = self.client.get(pipeline_url)
        self.assertEqual(pipeline_resp.status_code, 200)

        # Reports page hosts the dedicated KPI cards (Cash Collected, Outstanding, etc.)
        reports_url = reverse("crm_reports")
        reports_resp = self.client.get(reports_url)
        self.assertEqual(reports_resp.status_code, 200)
        self.assertContains(reports_resp, "Cash Collected")
        self.assertContains(reports_resp, "Receivables")

    def test_crm_client_sync_on_lead_create_and_update(self):
        """Creating/updating lead auto-syncs email and address to Client directory."""
        # Pre-create customer without email/address
        unrelated = CustomerClient.objects.create(name="Legacy customer", phone="9048123456")
        cust = CustomerClient.objects.create(
            workspace=self.workspace,
            name="Ramesh Kumar",
            phone="9048123456",
            email="",
            address="",
        )

        create_url = reverse("crm_lead_create")
        post_data = {
            "customer_phone": "9048123456",
            "customer_name": "Ramesh Kumar Updated",
            "customer_email": "ramesh@example.com",
            "site_location": "Main Road, Manjeri",
            "category": "",
            "title": "Shop Security & Cameras",
            "deal_value": "25000.00",
            "priority": "warm",
            "stage": "new",
        }
        resp = self.client.post(create_url, post_data)
        self.assertEqual(resp.status_code, 302)

        cust.refresh_from_db()
        unrelated.refresh_from_db()
        self.assertEqual(unrelated.email, "")
        self.assertEqual(unrelated.name, "Legacy customer")
        self.assertEqual(cust.email, "ramesh@example.com")
        self.assertEqual(cust.address, "Main Road, Manjeri")

        created_lead = SalesLead.objects.get(customer_phone="9048123456")
        self.assertEqual(created_lead.client, cust)
        self.assertEqual(created_lead.category, "")

        # Test update sync
        update_url = reverse("crm_lead_update", kwargs={"lead_id": created_lead.id})
        update_data = {
            "customer_phone": "9048123456",
            "customer_name": "Ramesh Kumar Updated",
            "customer_email": "ramesh.new@example.com",
            "site_location": "Kozhikode Town",
            "category": "",
            "title": "Shop Security & Cameras",
            "deal_value": "25000.00",
            "priority": "warm",
            "stage": "new",
        }
        update_resp = self.client.post(update_url, update_data)
        self.assertEqual(update_resp.status_code, 302)

        cust.refresh_from_db()
        self.assertEqual(cust.email, "ramesh.new@example.com")
        self.assertEqual(cust.address, "Kozhikode Town")

    def test_crm_category_fields_schema_api(self):
        """Staff can save custom specification schemas for categories."""
        cctv_cat = CRMLeadCategory.objects.filter(company=self.company, code="cctv").first()
        self.assertIsNotNone(cctv_cat)

        api_url = reverse("crm_category_fields_save_api", kwargs={"category_id": cctv_cat.id})
        custom_schema = [
            {"label": "Total Cameras", "key": "camera_count", "type": "number", "options": [], "default": "4"},
            {"label": "Technology", "key": "camera_tech", "type": "select", "options": ["HD Analog", "IP PoE", "Wireless"], "default": "IP PoE"},
            {"label": "Wall Rack", "key": "rack_needed", "type": "boolean", "options": [], "default": "true"},
            {"label": "Custom Remarks", "key": "notes", "type": "text", "options": [], "default": ""},
        ]
        resp = self.client.post(
            api_url,
            data=json.dumps({"fields_schema": custom_schema}),
            content_type="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["fields_count"], 4)

        cctv_cat.refresh_from_db()
        self.assertEqual(len(cctv_cat.fields_schema), 4)
        self.assertEqual(cctv_cat.fields_schema[1]["type"], "select")
        self.assertEqual(cctv_cat.fields_schema[2]["type"], "boolean")

    def test_crm_custom_date_filtering(self):
        """Pipeline date filter supports custom date range."""
        today = timezone.now().date()
        today_str = today.strftime("%Y-%m-%d")

        url = f"{reverse('crm_pipeline')}?date=custom&date_from={today_str}&date_to={today_str}"
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["selected_date"], "custom")
        self.assertEqual(resp.context["date_from"], today_str)
        self.assertEqual(resp.context["date_to"], today_str)
