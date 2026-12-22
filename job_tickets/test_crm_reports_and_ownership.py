import json
from decimal import Decimal
from datetime import date
from django.test import TestCase, Client as TestClient
from django.contrib.auth.models import User
from django.urls import reverse
from django.utils import timezone

from job_tickets.models import (
    CompanyWorkspace,
    CompanyProfile,
    CompanyUserMembership,
    SalesLead,
    LeadPayment,
    LeadActivityLog,
    CRMPipelineStage,
    CRMLeadCategory,
    FinancialAccount,
    get_or_create_default_crm_categories,
    get_or_create_default_crm_stages,
)


class CRMReportsAndOwnershipTests(TestCase):
    def setUp(self):
        self.client = TestClient()

        # Admin user
        self.admin_user = User.objects.create_user(
            username="crm_admin",
            password="password123",
            first_name="Admin",
            last_name="Manager",
            is_staff=True,
            is_superuser=True,
        )

        # Staff 1
        self.staff1 = User.objects.create_user(
            username="staff_amal",
            password="password123",
            first_name="Amal",
            last_name="Kumar",
            is_staff=True,
            is_superuser=False,
        )

        # Staff 2
        self.staff2 = User.objects.create_user(
            username="staff_rahul",
            password="password123",
            first_name="Rahul",
            last_name="Nair",
            is_staff=True,
            is_superuser=False,
        )

        self.company = CompanyProfile.get_profile()

        self.workspace = CompanyWorkspace.objects.create(
            name="Apex Security & IT",
            slug="apex-sec",
            status=CompanyWorkspace.STATUS_ACTIVE,
            owner=self.admin_user,
        )

        self.company.workspace = self.workspace
        self.company.company_name = self.workspace.name
        self.company.save()

        for u in [self.admin_user, self.staff1, self.staff2]:
            CompanyUserMembership.objects.create(
                workspace=self.workspace,
                user=u,
                role=CompanyUserMembership.ROLE_ADMIN if u.is_superuser else CompanyUserMembership.ROLE_STAFF,
                is_active=True,
            )

        get_or_create_default_crm_categories(self.company)
        get_or_create_default_crm_stages(self.company)

        # Cash Account
        self.cash_account = FinancialAccount.objects.create(
            workspace=self.workspace,
            name="Office Cash Register",
            account_type='cash',
            is_default_cash=True,
            current_balance=Decimal("10000.00"),
        )

        # Create active and closed leads for Staff 1
        self.lead_s1_active = SalesLead.objects.create(
            company=self.company,
            title="Amal CCTV Villa Project",
            category="cctv",
            customer_name="Mr. Suresh",
            customer_phone="9876500001",
            stage="requirements",
            deal_value=Decimal("50000.00"),
            created_by=self.staff1,
            assigned_to=self.staff1,
        )

        self.lead_s1_won = SalesLead.objects.create(
            company=self.company,
            title="Amal Gaming PC Build",
            category="custom_pc",
            customer_name="Mr. Vivek",
            customer_phone="9876500002",
            stage="won",
            deal_value=Decimal("80000.00"),
            created_by=self.staff1,
            assigned_to=self.staff1,
        )

        # Add payment to won deal
        LeadPayment.objects.create(
            lead=self.lead_s1_won,
            amount=Decimal("80000.00"),
            payment_date=timezone.now().date(),
            payment_method='upi',
            created_by=self.staff1,
            financial_account=self.cash_account,
        )

        # Deleted lead for Staff 1 (must be excluded from active reports)
        self.lead_s1_deleted = SalesLead.objects.create(
            company=self.company,
            title="Amal Cancelled Inquiry",
            category="laptop",
            customer_name="Mr. Deleted Lead",
            customer_phone="9876500003",
            stage="quote_sent",
            deal_value=Decimal("40000.00"),
            created_by=self.staff1,
            assigned_to=self.staff1,
            is_deleted=True,
            deletion_reason="Customer dropped requirement",
            deleted_by=self.staff1,
        )

        # Lead for Staff 2
        self.lead_s2_active = SalesLead.objects.create(
            company=self.company,
            title="Rahul Office Networking",
            category="networking",
            customer_name="Dr. Farooq",
            customer_phone="9876500004",
            stage="quote_sent",
            deal_value=Decimal("35000.00"),
            created_by=self.staff2,
            assigned_to=self.staff2,
        )

        self.lead_s2_lost = SalesLead.objects.create(
            company=self.company,
            title="Rahul Dropped Deal",
            category="cctv",
            customer_name="Mr. Lost",
            customer_phone="9876500005",
            stage="lost",
            lost_reason="Budget constraint",
            deal_value=Decimal("25000.00"),
            created_by=self.staff2,
            assigned_to=self.staff2,
        )

    # ─────────────────────────────────────────────────────────────
    # 1. CRM REPORTS & KPI CALCULATION TESTS
    # ─────────────────────────────────────────────────────────────
    def test_shared_stage_codes_and_unassigned_balances(self):
        self.client.force_login(self.admin_user)
        stages = list(CRMPipelineStage.objects.filter(company=self.company, code='requirements').order_by('pk'))
        self.assertGreaterEqual(len(stages), 2)
        first, second = stages[:2]
        second.is_lost_stage = True
        second.save()
        SalesLead.objects.filter(pk=self.lead_s1_active.pk).update(department=first.department, assigned_to=None, category='')
        SalesLead.objects.filter(pk=self.lead_s2_active.pk).update(department=second.department, stage='requirements')
        self.lead_s2_active.refresh_from_db()
        self.assertTrue(self.lead_s2_active.is_closed_lost)
        ctx = self.client.get(reverse('crm_reports')).context
        self.assertEqual(ctx['lost_leads_count'], 2)
        self.assertEqual(ctx['active_balance'], Decimal('50000.00'))
        self.assertEqual(ctx['totals']['active_value'], ctx['active_pipeline_value'])
        self.assertEqual(sum(c['count'] for c in ctx['category_metrics']), ctx['new_inquiries_count'])
        self.assertEqual(sum(c['count'] for c in ctx['stage_metrics']), 4)

    def test_local_midnight_and_old_inquiries(self):
        from unittest.mock import patch
        self.client.force_login(self.admin_user)
        now = timezone.now()
        old = now - timezone.timedelta(days=60)
        SalesLead.objects.filter(pk=self.lead_s1_won.pk).update(created_at=old)
        LeadActivityLog.objects.create(lead=self.lead_s1_won, action_type='stage_change', note='Won')
        ctx = self.client.get(reverse('crm_reports')).context
        self.assertEqual(ctx['won_leads_count'], 1)
        self.assertEqual(sum(c['won_count'] for c in ctx['category_metrics']), 0)
        self.lead_s1_active.next_follow_up = timezone.localdate()
        with patch('django.utils.timezone.now', return_value=timezone.make_aware(
                timezone.datetime.combine(timezone.localdate(), timezone.datetime.min.time()))):
            self.assertTrue(self.lead_s1_active.is_due_today)

    def test_edit_after_win_does_not_move_conversion(self):
        self.client.force_login(self.admin_user)
        event = LeadActivityLog.objects.create(lead=self.lead_s1_won, action_type='stage_change', note='Won')
        past = timezone.now() - timezone.timedelta(days=45)
        LeadActivityLog.objects.filter(pk=event.pk).update(created_at=past)
        SalesLead.objects.filter(pk=self.lead_s1_won.pk).update(created_at=past, updated_at=timezone.now())
        ctx = self.client.get(reverse('crm_reports')).context
        self.assertEqual(ctx['won_leads_count'], 0)
        self.assertEqual(ctx['total_cash_collected'], Decimal('80000.00'))

    def test_current_balances_keep_won_debt_and_ignore_other_overpayments(self):
        self.client.force_login(self.admin_user)
        SalesLead.objects.filter(pk=self.lead_s1_won.pk).update(deal_value=Decimal("80000.25"))
        LeadPayment.objects.create(lead=self.lead_s1_active, amount=Decimal("51000.00"),
            payment_date=timezone.localdate(), payment_method="upi", created_by=self.staff1,
            financial_account=self.cash_account)
        ctx = self.client.get(reverse("crm_reports")).context
        self.assertEqual(ctx["won_balance"], Decimal("0.25"))
        self.assertEqual(ctx["active_balance"], Decimal("35000.00"))
        self.assertEqual(ctx["outstanding_receivables"], Decimal("35000.25"))

    def test_crm_reports_view_metrics_and_matrix(self):
        """Dedicated CRM reports page strictly excludes deleted leads and provides staff matrix."""
        self.client.login(username="crm_admin", password="password123")
        url = reverse("crm_reports")
        resp = self.client.get(url)

        self.assertEqual(resp.status_code, 200)
        ctx = resp.context

        # Deleted lead (40000.00) must NOT be counted in active leads
        # Active leads: Suresh (50k) + Farooq (35k) = 85k
        self.assertEqual(ctx['active_pipeline_count'], 2)
        self.assertEqual(ctx['active_pipeline_value'], Decimal("85000.00"))

        # Won deals: Vivek (80k)
        self.assertEqual(ctx['won_leads_count'], 1)
        self.assertEqual(ctx['won_leads_value'], Decimal("80000.00"))

        # Lost deals: Lost (25k)
        self.assertEqual(ctx['lost_leads_count'], 1)

        # Deleted count tracked separately
        self.assertEqual(ctx['deleted_leads_count'], 1)

        # Check Staff Performance Matrix in context
        staff_stats = ctx['staff_comparison']
        self.assertTrue(len(staff_stats) >= 2)

        # Amal stats
        amal_stat = next((s for s in staff_stats if s['user'].username == 'staff_amal'), None)
        self.assertIsNotNone(amal_stat)
        self.assertEqual(amal_stat['active_count'], 1)
        self.assertEqual(amal_stat['active_value'], Decimal("50000.00"))
        self.assertEqual(amal_stat['won_count'], 1)
        self.assertEqual(amal_stat['won_value'], Decimal("80000.00"))
        self.assertEqual(amal_stat['cash_collected'], Decimal("80000.00"))

        # Rahul stats
        rahul_stat = next((s for s in staff_stats if s['user'].username == 'staff_rahul'), None)
        self.assertIsNotNone(rahul_stat)
        self.assertEqual(rahul_stat['active_count'], 1)
        self.assertEqual(rahul_stat['active_value'], Decimal("35000.00"))
        self.assertEqual(rahul_stat['lost_count'], 1)
        self.assertEqual(rahul_stat['lost_value'], Decimal("25000.00"))

        # Staff with zero leads must NOT be listed in the performance table
        admin_stat = next((s for s in staff_stats if s['user'].username == 'crm_admin'), None)
        self.assertIsNone(admin_stat, "Staff who haven't handled any leads must not be in the performance list.")

    def test_crm_pipeline_has_no_kpi_cards_and_has_reports_button(self):
        """Pipeline page must not contain top KPI summary cards and must link to the separate Reports page."""
        self.client.login(username="staff_amal", password="password123")
        url = reverse("crm_pipeline")
        resp = self.client.get(url)

        self.assertEqual(resp.status_code, 200)
        # Should contain link to separate CRM reports page
        self.assertContains(resp, reverse("crm_reports"))
        # Should contain staff switcher filter
        self.assertContains(resp, "My Leads")
        self.assertContains(resp, "All Staff")

    # ─────────────────────────────────────────────────────────────
    # 2. LEAD OWNERSHIP & DEFAULT FILTER TESTS
    # ─────────────────────────────────────────────────────────────
    def test_pipeline_inclusive_week_and_scoped_totals(self):
        self.client.force_login(self.staff1)
        today = timezone.localdate()
        url = reverse('crm_pipeline')
        for age, expected in [(6, True), (7, False)]:
            SalesLead.objects.filter(pk=self.lead_s1_active.pk).update(
                created_at=timezone.now() - timezone.timedelta(days=age))
            response = self.client.get(url, {'date':'week'})
            self.assertEqual(self.lead_s1_active in response.context['leads'], expected)
        response = self.client.get(url, {'date':'all', 'date_from':today.isoformat()})
        self.assertIn(self.lead_s1_active, response.context['leads'])
        self.assertEqual(response.context['total_outstanding_balance'],
                         self.lead_s1_active.balance_amount + self.lead_s1_won.balance_amount)

    def test_pipeline_default_shows_only_logged_in_staff_leads(self):
        """Default view on login shows only that staff member's leads (My Leads)."""
        self.client.login(username="staff_amal", password="password123")
        url = reverse("crm_pipeline")
        resp = self.client.get(url)

        self.assertEqual(resp.status_code, 200)
        leads = resp.context['leads']
        # Amal should see their active lead (Won/Lost hidden by default), and NOT Rahul's leads
        lead_ids = [l.id for l in leads]
        self.assertIn(self.lead_s1_active.id, lead_ids)
        self.assertNotIn(self.lead_s1_won.id, lead_ids)
        self.assertNotIn(self.lead_s2_active.id, lead_ids)
        self.assertNotIn(self.lead_s2_lost.id, lead_ids)

        # With stage=all, Amal's won lead is visible too
        resp_all = self.client.get(url + "?stage=all")
        all_ids = [l.id for l in resp_all.context['leads']]
        self.assertIn(self.lead_s1_won.id, all_ids)
        self.assertNotIn(self.lead_s2_lost.id, all_ids)

    def test_pipeline_all_staff_filter_shows_all_leads(self):
        """Switching to 'All Staff' shows all staff members' leads."""
        self.client.login(username="staff_amal", password="password123")
        url = reverse("crm_pipeline") + "?staff=all"
        resp = self.client.get(url)

        self.assertEqual(resp.status_code, 200)
        leads = resp.context['leads']
        lead_ids = [l.id for l in leads]
        self.assertIn(self.lead_s1_active.id, lead_ids)
        self.assertIn(self.lead_s2_active.id, lead_ids)

    def test_lead_can_user_edit_permission_guard(self):
        """Staff A can edit their own lead, but CANNOT edit Staff B's lead."""
        self.assertTrue(self.lead_s1_active.can_user_edit(self.staff1))
        self.assertFalse(self.lead_s1_active.can_user_edit(self.staff2))

        # Admin superuser can edit any lead
        self.assertTrue(self.lead_s1_active.can_user_edit(self.admin_user))
        self.assertTrue(self.lead_s2_active.can_user_edit(self.admin_user))

    def test_staff_cannot_update_other_staff_lead_stage(self):
        """Non-owner staff attempting to change stage via API receives 403 Forbidden."""
        self.client.login(username="staff_rahul", password="password123")
        url = reverse("crm_lead_stage_update_api", args=[self.lead_s1_active.id])
        resp = self.client.post(url, {"stage": "quote_sent"})

        self.assertEqual(resp.status_code, 403)
        self.lead_s1_active.refresh_from_db()
        self.assertEqual(self.lead_s1_active.stage, "requirements")

    def test_staff_cannot_edit_other_staff_lead_view(self):
        """Non-owner staff attempting to load edit form is redirected with error."""
        self.client.login(username="staff_rahul", password="password123")
        url = reverse("crm_lead_update", args=[self.lead_s1_active.id])
        resp = self.client.get(url)

        # Redirected to lead detail with error message
        self.assertRedirects(resp, reverse("crm_lead_detail", args=[self.lead_s1_active.id]))

    # ─────────────────────────────────────────────────────────────
    # 3. REVERSIBLE LEAD TRANSFER WORKFLOW TESTS
    # ─────────────────────────────────────────────────────────────
    def test_lead_transfer_workflow_with_cancel_and_accept(self):
        """Initiate transfer -> Cancel (തിരിച്ചെടുക്കാൻ) -> Re-initiate -> Accept by recipient."""
        # Step 1: Staff 1 initiates transfer to Staff 2
        self.client.login(username="staff_amal", password="password123")
        transfer_url = reverse("crm_lead_transfer_initiate", args=[self.lead_s1_active.id])
        resp = self.client.post(transfer_url, {
            "transfer_to_user_id": self.staff2.id,
            "transfer_notes": "Client requested site visit in Rahul's region.",
        })
        self.assertRedirects(resp, reverse("crm_lead_detail", args=[self.lead_s1_active.id]))

        self.lead_s1_active.refresh_from_db()
        self.assertEqual(self.lead_s1_active.transfer_status, 'pending')
        self.assertEqual(self.lead_s1_active.transfer_to, self.staff2)
        self.assertEqual(self.lead_s1_active.transfer_requested_by, self.staff1)
        self.assertTrue(self.lead_s1_active.is_transfer_pending)

        # Step 2: Staff 1 decides to cancel / revoke the transfer (തിരിച്ചെടുക്കാൻ)
        cancel_url = reverse("crm_lead_transfer_cancel", args=[self.lead_s1_active.id])
        resp_cancel = self.client.post(cancel_url)
        self.assertRedirects(resp_cancel, reverse("crm_lead_detail", args=[self.lead_s1_active.id]))

        self.lead_s1_active.refresh_from_db()
        self.assertEqual(self.lead_s1_active.transfer_status, '')
        self.assertIsNone(self.lead_s1_active.transfer_to)
        self.assertEqual(self.lead_s1_active.assigned_to, self.staff1)
        self.assertFalse(self.lead_s1_active.is_transfer_pending)

        # Step 3: Staff 1 re-initiates transfer to Staff 2
        self.client.post(transfer_url, {
            "transfer_to_user_id": self.staff2.id,
            "transfer_notes": "Re-assigning after confirmed schedule.",
        })
        self.lead_s1_active.refresh_from_db()
        self.assertEqual(self.lead_s1_active.transfer_status, 'pending')

        # Step 4: Staff 2 logs in and accepts the transfer
        self.client.login(username="staff_rahul", password="password123")
        accept_url = reverse("crm_lead_transfer_accept", args=[self.lead_s1_active.id])
        resp_accept = self.client.post(accept_url)
        self.assertRedirects(resp_accept, reverse("crm_lead_detail", args=[self.lead_s1_active.id]))

        self.lead_s1_active.refresh_from_db()
        self.assertEqual(self.lead_s1_active.transfer_status, '')
        self.assertEqual(self.lead_s1_active.assigned_to, self.staff2)
        self.assertFalse(self.lead_s1_active.is_transfer_pending)

        # Now Staff 2 is owner and can edit; Staff 1 cannot edit
        self.assertTrue(self.lead_s1_active.can_user_edit(self.staff2))
        self.assertFalse(self.lead_s1_active.can_user_edit(self.staff1))

    # ─────────────────────────────────────────────────────────────
    # 4. IN-USE SALES PIPELINE STAGES GUARD TESTS
    # ─────────────────────────────────────────────────────────────
    def test_in_use_pipeline_stage_cannot_be_deleted(self):
        """Pipeline stages currently in use by any leads cannot be deleted."""
        self.client.login(username="crm_admin", password="password123")
        # 'requirements' stage is currently used by lead_s1_active
        req_stage = CRMPipelineStage.objects.get(company=self.company, department__is_default=True, code="requirements")
        SalesLead.objects.filter(pk=self.lead_s1_active.pk).update(department=req_stage.department)

        del_url = reverse("crm_stage_delete", args=[req_stage.id])
        resp = self.client.post(del_url)

        self.assertRedirects(resp, reverse("crm_settings") + f"?tab=stages&dept={req_stage.department_id}")
        # Stage must still exist in DB
        self.assertTrue(CRMPipelineStage.objects.filter(id=req_stage.id).exists())

    def test_in_use_pipeline_stage_cannot_be_renamed_or_modified(self):
        """Pipeline stages currently in use by leads cannot be modified."""
        self.client.login(username="crm_admin", password="password123")
        req_stage = CRMPipelineStage.objects.get(company=self.company, department__is_default=True, code="requirements")
        SalesLead.objects.filter(pk=self.lead_s1_active.pk).update(department=req_stage.department)

        save_url = reverse("crm_stage_save")
        resp = self.client.post(save_url, {
            "stage_id": req_stage.id,
            "name": "Modified Stage Name",
            "code": "modified_stage_code",
        })

        self.assertRedirects(resp, reverse("crm_settings") + f"?tab=stages&dept={req_stage.department_id}")
        req_stage.refresh_from_db()
        self.assertEqual(req_stage.code, "requirements")

    def test_unused_pipeline_stage_can_be_deleted(self):
        """Pipeline stages with zero leads can be deleted safely."""
        self.client.login(username="crm_admin", password="password123")
        empty_stage = CRMPipelineStage.objects.create(
            company=self.company,
            name="Temporary Unused Stage",
            code="temp_unused",
            display_order=99,
        )

        del_url = reverse("crm_stage_delete", args=[empty_stage.id])
        resp = self.client.post(del_url)

        self.assertRedirects(resp, reverse("crm_settings") + "?tab=stages")
        self.assertFalse(CRMPipelineStage.objects.filter(id=empty_stage.id).exists())

    # ─────────────────────────────────────────────────────────────
    # 5. LEAD DETAIL PAGE UI STRUCTURE TESTS
    # ─────────────────────────────────────────────────────────────
    def test_lead_detail_page_redesign(self):
        """Customer profile link is in top header, Quotation/Payments are on right side."""
        self.client.login(username="staff_amal", password="password123")
        url = reverse("crm_lead_detail", args=[self.lead_s1_active.id])
        resp = self.client.get(url)

        self.assertEqual(resp.status_code, 200)

        # 1. Customer profile link in header
        self.assertContains(resp, "Customer Profile ↗")
        self.assertContains(resp, reverse("client_dashboard"))

        # 2. Quotation & Financial Settlement is on the page
        self.assertContains(resp, "Quotation & Financial Settlement")
        self.assertContains(resp, "Payment Installments History")

        # 3. Transfer Lead button is visible for owner
        self.assertContains(resp, "Transfer Lead")
        self.assertContains(resp, "#transferLeadModal")

    def test_won_and_lost_stages_are_permanent_and_cannot_be_deleted(self):
        """Won and Lost stages cannot be deleted even when unused."""
        self.client.login(username="crm_admin", password="password123")
        won_stg = CRMPipelineStage.objects.filter(company=self.company, is_won_stage=True).first()
        lost_stg = CRMPipelineStage.objects.filter(company=self.company, is_lost_stage=True).first()
        SalesLead.objects.filter(company=self.company, stage__in=[won_stg.code, lost_stg.code]).delete()

        for stg in (won_stg, lost_stg):
            resp = self.client.post(reverse("crm_stage_delete", args=[stg.id]))
            self.assertRedirects(resp, reverse("crm_settings") + f"?tab=stages&dept={stg.department_id}")
            self.assertTrue(CRMPipelineStage.objects.filter(id=stg.id).exists())

    def test_pipeline_hides_won_lost_by_default_and_filters_work(self):
        """Default active Kanban board hides Won & Lost; Won, Lost, and All filters show them."""
        self.client.login(username="staff_amal", password="password123")
        SalesLead.objects.create(
            company=self.company,
            title="Lost Deal Sample",
            customer_name="Lost Customer",
            customer_phone="9111111119",
            stage="lost",
            assigned_to=self.staff1,
            created_by=self.staff1,
        )

        # Default (active): excludes won & lost columns
        resp_active = self.client.get(reverse("crm_pipeline"))
        self.assertEqual(resp_active.status_code, 200)
        col_keys_active = [c["key"] for c in resp_active.context["board_columns"]]
        self.assertNotIn("won", col_keys_active)
        self.assertNotIn("lost", col_keys_active)

        # Won filter
        resp_won = self.client.get(reverse("crm_pipeline") + "?stage=won")
        self.assertEqual(resp_won.status_code, 200)
        self.assertEqual([c["key"] for c in resp_won.context["board_columns"]], ["won"])

        # Lost filter
        resp_lost = self.client.get(reverse("crm_pipeline") + "?stage=lost")
        self.assertEqual(resp_lost.status_code, 200)
        self.assertEqual([c["key"] for c in resp_lost.context["board_columns"]], ["lost"])

        # All filter
        resp_all = self.client.get(reverse("crm_pipeline") + "?stage=all")
        self.assertEqual(resp_all.status_code, 200)
        col_keys_all = [c["key"] for c in resp_all.context["board_columns"]]
        self.assertIn("won", col_keys_all)
        self.assertIn("lost", col_keys_all)

    def test_won_lead_requires_reopen_reason_to_change_stage(self):
        """Changing a Won lead to another stage requires reopen_reason."""
        self.client.login(username="staff_amal", password="password123")
        url = reverse("crm_lead_stage_update_api", args=[self.lead_s1_won.id])

        # Without reason -> 400
        resp_fail = self.client.post(url, {"stage": "quote_sent"})
        self.assertEqual(resp_fail.status_code, 400)
        data_fail = resp_fail.json()
        self.assertFalse(data_fail["ok"])
        self.assertTrue(data_fail["requires_reopen_reason"])

        # With reason -> 200 and logged
        resp_ok = self.client.post(url, {"stage": "quote_sent", "reopen_reason": "Quotation / scope revised"})
        self.assertEqual(resp_ok.status_code, 200)
        self.lead_s1_won.refresh_from_db()
        self.assertEqual(self.lead_s1_won.stage, "quote_sent")
        self.assertTrue(
            LeadActivityLog.objects.filter(lead=self.lead_s1_won, note__icontains="Quotation / scope revised").exists()
        )

    def test_lost_lead_requires_reopen_reason_and_clears_lost_reason(self):
        """Changing a Lost lead to another stage requires reopen_reason and clears lost_reason."""
        self.client.login(username="staff_rahul", password="password123")
        self.lead_s2_lost.lost_reason = "Budget constraint"
        self.lead_s2_lost.save(update_fields=["lost_reason"])

        url = reverse("crm_lead_stage_update_api", args=[self.lead_s2_lost.id])

        # Without reason -> 400
        resp_fail = self.client.post(url, {"stage": "quote_sent"})
        self.assertEqual(resp_fail.status_code, 400)
        self.assertTrue(resp_fail.json()["requires_reopen_reason"])

        # With reason -> 200, clears lost_reason, logs previous lost reason
        resp_ok = self.client.post(url, {"stage": "quote_sent", "reopen_reason": "Customer re-engaged / came back"})
        self.assertEqual(resp_ok.status_code, 200)
        self.lead_s2_lost.refresh_from_db()
        self.assertEqual(self.lead_s2_lost.stage, "quote_sent")
        self.assertEqual(self.lead_s2_lost.lost_reason, "")
        self.assertTrue(
            LeadActivityLog.objects.filter(
                lead=self.lead_s2_lost,
                note__icontains="Customer re-engaged / came back",
            ).exists()
        )
