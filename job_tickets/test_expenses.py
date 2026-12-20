from datetime import date, datetime, time
from decimal import Decimal
import json
from django.contrib.auth.models import Group, User
from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from .access_control import apply_staff_access
from .models import (
    CompanyUserMembership, CompanyWorkspace, Expense, InventoryBill, InventoryEntry,
    InventoryParty, JobTicket, Product, ServiceLog, SpecializedService, TechnicianProfile, Vendor,
)
from .views.helpers import get_monthly_summary_context, report_date_bounds


def _make_workspace_and_user(username='exp_user', access_keys=None):
    user = User.objects.create_user(
        username=username,
        password='TestPassword123!',
        is_staff=True,
    )
    if access_keys is None:
        access_keys = {'staff_dashboard', 'expense_management'}
    apply_staff_access(user, access_keys)
    ws = CompanyWorkspace.objects.create(name=f'Workspace {username}', owner=user)
    CompanyUserMembership.objects.create(
        workspace=ws,
        user=user,
        role=CompanyUserMembership.ROLE_ADMIN,
    )
    return ws, user


class ExpenseSystemTests(TestCase):
    def setUp(self):
        self.workspace, self.user = _make_workspace_and_user('exp_staff', {'staff_dashboard', 'expense_management'})

        # Technician
        self.tech_user = User.objects.create_user(
            username='exp_tech',
            password='Password123!',
        )
        tech_group, _ = Group.objects.get_or_create(name='Technicians')
        self.tech_user.groups.add(tech_group)
        CompanyUserMembership.objects.create(
            user=self.tech_user,
            workspace=self.workspace,
            role=CompanyUserMembership.ROLE_TECHNICIAN,
        )
        self.tech_profile = TechnicianProfile.objects.create(
            user=self.tech_user,
            workspace=self.workspace,
            unique_id='EXP-T01',
        )

        # Job ticket
        self.job = JobTicket.objects.create(
            workspace=self.workspace,
            job_code='JOB-2026-EXP01',
            customer_name='Bob Williams',
            customer_phone='9876543210',
            device_type='Laptop',
            reported_issue='Display repair',
            status='In Progress',
            assigned_to=self.tech_profile,
        )

    def test_expense_sequence_number_and_isolation(self):
        ws2, user2 = _make_workspace_and_user('exp_user2')

        exp1 = Expense.objects.create(
            workspace=self.workspace,
            title='Office Electric Bill',
            amount=Decimal('1200.00'),
            category=Expense.CATEGORY_UTILITIES,
            payment_mode=Expense.PAYMENT_MODE_BANK,
            expense_date=timezone.localdate(),
            recorded_by=self.user,
        )
        self.assertTrue(exp1.expense_number.startswith('EXP-'))
        self.assertTrue(bool(exp1.expense_number))

        exp2 = Expense.objects.create(
            workspace=self.workspace,
            title='Display Courier',
            amount=Decimal('250.00'),
            category=Expense.CATEGORY_TRAVEL,
            payment_mode=Expense.PAYMENT_MODE_CASH,
            expense_date=timezone.localdate(),
            job_ticket=self.job,
            recorded_by=self.user,
        )
        self.assertTrue(exp2.expense_number.startswith('EXP-'))
        self.assertEqual(exp2.job_ticket, self.job)

        # Other workspace expense
        exp_other = Expense.objects.create(
            workspace=ws2,
            title='Other Shop Rent',
            amount=Decimal('8000.00'),
            category=Expense.CATEGORY_RENT,
            expense_date=timezone.localdate(),
        )
        self.assertEqual(Expense.objects.filter(workspace=self.workspace).count(), 2)
        self.assertEqual(Expense.objects.filter(workspace=ws2).count(), 1)

    def test_expense_access_control(self):
        # User without expense_management permission
        ws_no_access, user_no_access = _make_workspace_and_user('no_exp_user', {'staff_dashboard'})
        self.client.force_login(user_no_access)
        response = self.client.get(reverse('expense_dashboard'))
        # Should be redirected to unauthorized
        self.assertEqual(response.status_code, 302)

        # User with expense_management permission
        self.client.force_login(self.user)
        response = self.client.get(reverse('expense_dashboard'))
        self.assertEqual(response.status_code, 200)

    def test_expense_create_overhead_and_job_linked(self):
        self.client.force_login(self.user)

        # 1. Create overhead expense
        res_overhead = self.client.post(reverse('expense_create'), {
            'title': 'Office Internet Bill',
            'amount': '899.00',
            'category': Expense.CATEGORY_SOFTWARE_INTERNET,
            'payment_mode': Expense.PAYMENT_MODE_UPI,
            'expense_date': str(timezone.localdate()),
            'job_ticket': '',
        })
        self.assertEqual(res_overhead.status_code, 302)
        overhead_exp = Expense.objects.filter(workspace=self.workspace, title='Office Internet Bill').first()
        self.assertIsNotNone(overhead_exp)
        self.assertEqual(overhead_exp.amount, Decimal('899.00'))
        self.assertIsNone(overhead_exp.job_ticket)

        # 2. Create job-linked direct expense
        res_job_exp = self.client.post(reverse('expense_create'), {
            'title': 'Urgent Courier Delivery',
            'amount': '150.00',
            'category': Expense.CATEGORY_TRAVEL,
            'payment_mode': Expense.PAYMENT_MODE_CASH,
            'expense_date': str(timezone.localdate()),
            'job_ticket': str(self.job.id),
        })
        self.assertEqual(res_job_exp.status_code, 302)
        job_exp = Expense.objects.filter(workspace=self.workspace, title='Urgent Courier Delivery').first()
        self.assertIsNotNone(job_exp)
        self.assertEqual(job_exp.job_ticket, self.job)

    def test_expense_delete(self):
        self.client.force_login(self.user)
        exp = Expense.objects.create(
            workspace=self.workspace,
            title='Delete Me',
            amount=Decimal('50.00'),
            category=Expense.CATEGORY_REFRESHMENTS,
            expense_date=timezone.localdate(),
        )
        del_resp = self.client.post(reverse('expense_delete', args=[exp.id]))
        self.assertEqual(del_resp.status_code, 302)
        self.assertFalse(Expense.objects.filter(id=exp.id).exists())

    def test_job_profitability_with_direct_expenses(self):
        # Service log: Parts = 1000, Labor = 1500 => Total Bill = 2500
        ServiceLog.objects.create(
            job_ticket=self.job,
            description='Screen Panel Replacement',
            part_cost=Decimal('1000.00'),
            service_charge=Decimal('1500.00'),
        )

        # Direct Job Expense: Travel = 150, Outsource = 350 => Total Direct Exp = 500
        Expense.objects.create(
            workspace=self.workspace,
            job_ticket=self.job,
            title='Screen Courier',
            amount=Decimal('150.00'),
            category=Expense.CATEGORY_TRAVEL,
            expense_date=timezone.localdate(),
        )
        Expense.objects.create(
            workspace=self.workspace,
            job_ticket=self.job,
            title='External Lab Diagnosis',
            amount=Decimal('350.00'),
            category=Expense.CATEGORY_JOB_PARTS_OUTSOURCE,
            expense_date=timezone.localdate(),
        )

        self.client.force_login(self.user)
        res = self.client.get(reverse('staff_job_detail', args=[self.job.job_code]))
        self.assertEqual(res.status_code, 200)

        # Verify job_expenses in context
        self.assertEqual(len(res.context['job_expenses']), 2)
        self.assertEqual(res.context['job_expenses_total'], Decimal('500.00'))
        # Net Profit: 2500 (billed) - 500 (direct expenses) = 2000
        self.assertEqual(res.context['job_net_profit'], Decimal('2000.00'))

    def test_monthly_summary_report_overhead_and_net_profit(self):
        # Mark job as closed
        self.job.status = 'Closed'
        self.job.save()

        # Service log: Parts = 500, Labor = 1500 => Revenue = 2000, Parts Cost = 500 => Margin = 1500
        ServiceLog.objects.create(
            job_ticket=self.job,
            description='Keyboard Replacement',
            part_cost=Decimal('500.00'),
            service_charge=Decimal('1500.00'),
        )

        # Direct Job Expense = 200
        Expense.objects.create(
            workspace=self.workspace,
            job_ticket=self.job,
            title='Keyboard Delivery',
            amount=Decimal('200.00'),
            category=Expense.CATEGORY_TRAVEL,
            expense_date=timezone.localdate(),
        )

        # Shop Overhead Expense = 600
        Expense.objects.create(
            workspace=self.workspace,
            title='Shop Electricity',
            amount=Decimal('600.00'),
            category=Expense.CATEGORY_UTILITIES,
            expense_date=timezone.localdate(),
        )

        today = timezone.localdate()
        start, end = report_date_bounds(today, today)
        ctx = get_monthly_summary_context(
            start, end, str(today), str(today),
            workspace=self.workspace,
        )

        self.assertEqual(ctx.get('period_overhead_expenses'), Decimal('600.00'))
        self.assertEqual(ctx.get('closed_job_expenses'), Decimal('200.00'))
        # Revenue: 2000 (500 parts + 1500 labor), closed job direct expense: 200, overall profit: 1800
        # Total cost & operating expenses: 200 + 600 = 800
        # True net profit after shop overhead (600) = 2000 - 200 - 600 = 1200
        self.assertEqual(ctx.get('overall_expense'), Decimal('200.00'))
        self.assertEqual(ctx.get('overall_profit'), Decimal('1800.00'))
        self.assertEqual(ctx.get('period_total_expenses'), Decimal('800.00'))
        self.assertEqual(ctx.get('period_net_profit'), Decimal('1200.00'))
        self.assertEqual(ctx.get('net_profit_margin'), Decimal('60.00'))

    def test_financial_summary_repro_open_vs_closed_and_outputs(self):
        """Regression test for QA repro GI-261220-001 (1-31 Dec)."""
        apply_staff_access(self.user, {'staff_dashboard', 'expense_management', 'reports_dashboard', 'reports_financial'})
        self.client.force_login(self.user)

        period_start = date(2026, 12, 1)
        period_end = date(2026, 12, 31)
        start_dt, end_dt = report_date_bounds(period_start, period_end)

        # Direct retail stock sale in Dec: Revenue 300, COGS 200, Margin 100
        party = InventoryParty.objects.create(
            workspace=self.workspace,
            name='QA Retail Customer',
            party_type='customer',
            phone='9000000099',
        )
        bill = InventoryBill.objects.create(
            workspace=self.workspace,
            bill_number='BILL-QA-REPRO-001',
            entry_type='sale',
            entry_date=date(2026, 12, 15),
            invoice_number='BILL-QA-REPRO-001',
            party=party,
            created_by=self.user,
        )
        product = Product.objects.create(
            workspace=self.workspace,
            name='QA Repro Stock Item',
            sku='QA-REPRO-001',
            unit_price=Decimal('300.00'),
            cost_price=Decimal('200.00'),
            stock_quantity=10,
        )
        InventoryEntry.objects.create(
            workspace=self.workspace,
            bill=bill,
            entry_number='SE-QA-REPRO-001',
            entry_type='sale',
            entry_date=date(2026, 12, 15),
            invoice_number='BILL-QA-REPRO-001',
            party=party,
            product=product,
            quantity=1,
            unit_price=Decimal('300.00'),
            taxable_amount=Decimal('300.00'),
            total_amount=Decimal('300.00'),
            stock_before=10,
            stock_after=9,
            created_by=self.user,
        )

        # Job GI-261220-001 (initially Open) with Vendor 350/200 and direct job expense 125
        vendor = Vendor.objects.create(workspace=self.workspace, name='QA Vendor')
        qa_job = JobTicket.objects.create(
            workspace=self.workspace,
            job_code='GI-261220-001',
            customer_name='QA Customer',
            customer_phone='9000000001',
            device_type='Laptop',
            reported_issue='Motherboard',
            status='In Progress',
            assigned_to=self.tech_profile,
        )
        SpecializedService.objects.create(
            job_ticket=qa_job,
            vendor=vendor,
            status='Returned from Vendor',
            vendor_cost=Decimal('200.00'),
            client_charge=Decimal('350.00'),
        )
        Expense.objects.create(
            workspace=self.workspace,
            job_ticket=qa_job,
            title='Direct Job Courier',
            amount=Decimal('125.00'),
            category=Expense.CATEGORY_TRAVEL,
            expense_date=date(2026, 12, 20),
            recorded_by=self.user,
        )

        # --- Case 1: Job is OPEN ---
        open_ctx = get_monthly_summary_context(
            start_dt, end_dt, period_start.isoformat(), period_end.isoformat(),
            workspace=self.workspace,
        )
        self.assertEqual(open_ctx['stock_sales_income'], Decimal('300.00'))
        self.assertEqual(open_ctx['stock_sales_cogs'], Decimal('200.00'))
        self.assertEqual(open_ctx['stock_sales_profit'], Decimal('100.00'))
        self.assertEqual(open_ctx['overall_revenue'], Decimal('300.00'))
        self.assertEqual(open_ctx['closed_job_expenses'], Decimal('0.00'))
        self.assertEqual(open_ctx['period_unclosed_job_expenses'], Decimal('125.00'))
        self.assertEqual(open_ctx['overall_expense'], Decimal('200.00'))
        self.assertEqual(open_ctx['period_total_expenses'], Decimal('200.00'))
        self.assertEqual(open_ctx['period_net_profit'], Decimal('100.00'))
        self.assertEqual(
            open_ctx['overall_revenue'] - open_ctx['period_total_expenses'],
            open_ctx['period_net_profit'],
        )
        open_chart = json.loads(open_ctx['financial_streams_chart_json'])
        self.assertEqual(open_chart['total_expenses'], 200.0)
        self.assertEqual(open_chart['net_profit'], 100.0)
        self.assertEqual(open_chart['direct_job_expenses'], 0.0)

        # Verify exact wording for open/unclosed job expense in HTML
        open_dash = self.client.get(reverse('reports_dashboard'), {
            'tab': 'financial',
            'start_date': period_start.isoformat(),
            'end_date': period_end.isoformat(),
        })
        self.assertEqual(open_dash.status_code, 200)
        self.assertContains(
            open_dash,
            'dated in this period on jobs not closed in the selected period are excluded from these totals.',
        )

        # --- Case 2: Job is CLOSED ---
        closed_dt = timezone.make_aware(datetime.combine(date(2026, 12, 22), time(12, 0)))
        qa_job.status = 'Closed'
        qa_job.closed_at = closed_dt
        qa_job.save()

        closed_ctx = get_monthly_summary_context(
            start_dt, end_dt, period_start.isoformat(), period_end.isoformat(),
            workspace=self.workspace,
        )
        self.assertEqual(closed_ctx['stock_sales_income'], Decimal('300.00'))
        self.assertEqual(closed_ctx['stock_sales_cogs'], Decimal('200.00'))
        self.assertEqual(closed_ctx['vendor_revenue'], Decimal('350.00'))
        self.assertEqual(closed_ctx['vendor_expense'], Decimal('200.00'))
        self.assertEqual(closed_ctx['closed_job_expenses'], Decimal('125.00'))
        self.assertEqual(closed_ctx['period_unclosed_job_expenses'], Decimal('0.00'))
        self.assertEqual(closed_ctx['overall_revenue'], Decimal('650.00'))
        self.assertEqual(closed_ctx['overall_expense'], Decimal('525.00'))
        self.assertEqual(closed_ctx['period_total_expenses'], Decimal('525.00'))
        self.assertEqual(closed_ctx['period_net_profit'], Decimal('125.00'))
        self.assertEqual(
            closed_ctx['overall_revenue'] - closed_ctx['period_total_expenses'],
            closed_ctx['period_net_profit'],
        )
        self.assertEqual(
            closed_ctx['previous_month_in_closed_expense'] + closed_ctx['current_month_in_closed_expense'],
            Decimal('325.00'),
        )

        # Verify block sum matches totals with no double-counting
        block_expenses = sum((b['expense'] for b in closed_ctx['closed_financial_blocks']), Decimal('0.00'))
        self.assertEqual(block_expenses, closed_ctx['overall_expense'])

        # Verify dashboard HTML
        dash_resp = self.client.get(reverse('reports_dashboard'), {
            'tab': 'financial',
            'start_date': period_start.isoformat(),
            'end_date': period_end.isoformat(),
        })
        self.assertEqual(dash_resp.status_code, 200)
        self.assertContains(dash_resp, 'Direct Job Expenses')
        self.assertContains(dash_resp, '650.00')
        self.assertContains(dash_resp, '525.00')
        self.assertContains(dash_resp, '125.00')

        # Verify printable HTML report & reconciliation formula includes Direct Retail
        print_resp = self.client.get(reverse('print_monthly_summary_report'), {
            'start_date': period_start.isoformat(),
            'end_date': period_end.isoformat(),
        })
        self.assertEqual(print_resp.status_code, 200)
        self.assertContains(print_resp, 'Direct Job Expenses')
        self.assertContains(print_resp, 'Direct Retail: &#8377;300.00')
        self.assertContains(print_resp, '650.00')
        self.assertContains(print_resp, '525.00')
        self.assertContains(print_resp, '125.00')

        # Verify PDF template rendering
        pdf_req = RequestFactory().get('/')
        pdf_req.user = self.user
        pdf_html = render_to_string('job_tickets/print_monthly_summary_pdf.html', closed_ctx, request=pdf_req)
        self.assertIn('Direct Job Expenses (Closed Jobs)', pdf_html)
        self.assertIn('Total Cost &amp; Operating Expenses', pdf_html)
        self.assertIn('650.00', pdf_html)
        self.assertIn('525.00', pdf_html)
        self.assertIn('125.00', pdf_html)

        # Verify CSV export
        csv_resp = self.client.get(reverse('export_monthly_summary_csv'), {
            'start_date': period_start.isoformat(),
            'end_date': period_end.isoformat(),
        })
        self.assertEqual(csv_resp.status_code, 200)
        csv_body = csv_resp.content.decode()
        self.assertIn('Closed Revenue,650.00', csv_body)
        self.assertIn('Closed Expense,525.00', csv_body)
        self.assertIn('Closed Job Direct Expenses,125.00', csv_body)
        self.assertIn('Total Cost & Operating Expenses,525.00', csv_body)
        self.assertIn('True Net Operating Profit,125.00', csv_body)
        self.assertIn('Direct Job Expenses,Job-linked expenses on closed jobs,0.00,125.00,-125.00', csv_body)

    def test_financial_summary_discounts_overhead_prior_job_expense_and_returns(self):
        """Verify matching principle, discounts, overhead, and stock sale returns all reconcile."""
        period_start = date(2026, 12, 1)
        period_end = date(2026, 12, 31)
        start_dt, end_dt = report_date_bounds(period_start, period_end)

        party = InventoryParty.objects.create(
            workspace=self.workspace,
            name='Return Customer',
            party_type='customer',
            phone='9000000098',
        )
        sale_bill = InventoryBill.objects.create(
            workspace=self.workspace,
            bill_number='BILL-RET-SALE-001',
            entry_type='sale',
            entry_date=date(2026, 12, 10),
            invoice_number='BILL-RET-SALE-001',
            party=party,
            created_by=self.user,
        )
        return_bill = InventoryBill.objects.create(
            workspace=self.workspace,
            bill_number='BILL-RET-001',
            entry_type='sale_return',
            entry_date=date(2026, 12, 12),
            invoice_number='BILL-RET-001',
            party=party,
            created_by=self.user,
        )
        product = Product.objects.create(
            workspace=self.workspace,
            name='Returnable Cable',
            sku='RET-CBL-01',
            unit_price=Decimal('300.00'),
            cost_price=Decimal('200.00'),
            stock_quantity=10,
        )
        # Sale of 2 units = 600 revenue / 400 COGS
        InventoryEntry.objects.create(
            workspace=self.workspace,
            bill=sale_bill,
            entry_number='SE-RET-001',
            entry_type='sale',
            entry_date=date(2026, 12, 10),
            invoice_number='BILL-RET-SALE-001',
            party=party,
            product=product,
            quantity=2,
            unit_price=Decimal('300.00'),
            taxable_amount=Decimal('600.00'),
            total_amount=Decimal('600.00'),
            stock_before=10,
            stock_after=8,
            created_by=self.user,
        )
        # Sale return of 1 unit = -300 revenue / -200 COGS -> net Stock Sales 300/200/100
        InventoryEntry.objects.create(
            workspace=self.workspace,
            bill=return_bill,
            entry_number='SR-RET-001',
            entry_type='sale_return',
            entry_date=date(2026, 12, 12),
            invoice_number='BILL-RET-001',
            party=party,
            product=product,
            quantity=1,
            unit_price=Decimal('300.00'),
            taxable_amount=Decimal('300.00'),
            total_amount=Decimal('300.00'),
            stock_before=8,
            stock_after=9,
            created_by=self.user,
        )

        # Job closed in Dec with customer discount 50 and direct job expense dated in Nov (prior month)
        closed_dt = timezone.make_aware(datetime.combine(date(2026, 12, 18), time(15, 0)))
        job = JobTicket.objects.create(
            workspace=self.workspace,
            job_code='GI-261218-002',
            customer_name='Discount Customer',
            customer_phone='9000000002',
            device_type='Desktop',
            reported_issue='PSU replacement',
            status='Closed',
            discount_amount=Decimal('50.00'),
            closed_at=closed_dt,
            assigned_to=self.tech_profile,
        )
        ServiceLog.objects.create(
            job_ticket=job,
            description='PSU Labor',
            part_cost=Decimal('0.00'),
            service_charge=Decimal('500.00'),
        )
        # Prior-month direct job expense matched to Dec close period
        Expense.objects.create(
            workspace=self.workspace,
            job_ticket=job,
            title='Nov Courier for Dec Job',
            amount=Decimal('75.00'),
            category=Expense.CATEGORY_TRAVEL,
            expense_date=date(2026, 11, 28),
            recorded_by=self.user,
        )
        # Shop overhead in Dec = 100
        Expense.objects.create(
            workspace=self.workspace,
            title='Dec Utilities',
            amount=Decimal('100.00'),
            category=Expense.CATEGORY_UTILITIES,
            expense_date=date(2026, 12, 5),
            recorded_by=self.user,
        )

        ctx = get_monthly_summary_context(
            start_dt, end_dt, period_start.isoformat(), period_end.isoformat(),
            workspace=self.workspace,
        )
        # Revenue: 300 (net stock sales) + 500 (service) - 50 (discount) = 750
        self.assertEqual(ctx['overall_revenue'], Decimal('750.00'))
        # Closed job expense includes Nov-dated 75; overall_expense = 200 (stock COGS) + 75 = 275
        self.assertEqual(ctx['closed_job_expenses'], Decimal('75.00'))
        self.assertEqual(ctx['overall_expense'], Decimal('275.00'))
        self.assertEqual(ctx['overall_profit'], Decimal('475.00'))
        # Period total expenses = 275 + 100 (overhead) = 375
        self.assertEqual(ctx['period_total_expenses'], Decimal('375.00'))
        # Net profit = 750 - 375 = 375 (50.00% margin)
        self.assertEqual(ctx['period_net_profit'], Decimal('375.00'))
        self.assertEqual(ctx['net_profit_margin'], Decimal('50.00'))
        self.assertEqual(
            ctx['overall_revenue'] - ctx['period_total_expenses'],
            ctx['period_net_profit'],
        )

    def test_financial_summary_zero_net_margin_preserved(self):
        """A zero net_profit_margin must render as 0.0%/0.00%, not fall back to overall_margin."""
        apply_staff_access(self.user, {'staff_dashboard', 'expense_management', 'reports_dashboard', 'reports_financial'})
        self.client.force_login(self.user)

        period_start = date(2026, 12, 1)
        period_end = date(2026, 12, 31)
        start_dt, end_dt = report_date_bounds(period_start, period_end)

        closed_dt = timezone.make_aware(datetime.combine(date(2026, 12, 10), time(12, 0)))
        job = JobTicket.objects.create(
            workspace=self.workspace,
            job_code='GI-261210-ZERO',
            customer_name='Zero Margin Customer',
            customer_phone='9000000010',
            device_type='Laptop',
            reported_issue='Software tune-up',
            status='Closed',
            closed_at=closed_dt,
            assigned_to=self.tech_profile,
        )
        ServiceLog.objects.create(
            job_ticket=job,
            description='OS Install',
            part_cost=Decimal('0.00'),
            service_charge=Decimal('500.00'),
        )
        # Overhead exactly equals gross profit -> net profit = 0, net margin = 0.00%, overall_margin = 100.00%
        Expense.objects.create(
            workspace=self.workspace,
            title='December Rent Share',
            amount=Decimal('500.00'),
            category=Expense.CATEGORY_RENT,
            expense_date=date(2026, 12, 5),
            recorded_by=self.user,
        )

        ctx = get_monthly_summary_context(
            start_dt, end_dt, period_start.isoformat(), period_end.isoformat(),
            workspace=self.workspace,
        )
        self.assertEqual(ctx['overall_revenue'], Decimal('500.00'))
        self.assertEqual(ctx['overall_profit'], Decimal('500.00'))
        self.assertEqual(ctx['overall_margin'], Decimal('100.00'))
        self.assertEqual(ctx['period_net_profit'], Decimal('0.00'))
        self.assertEqual(ctx['net_profit_margin'], Decimal('0.00'))

        # Dashboard HTML
        dash_resp = self.client.get(reverse('reports_dashboard'), {
            'tab': 'financial',
            'start_date': period_start.isoformat(),
            'end_date': period_end.isoformat(),
        })
        self.assertEqual(dash_resp.status_code, 200)
        self.assertContains(dash_resp, '0.0% Margin')
        self.assertNotContains(dash_resp, '100.0% Margin')

        # Print HTML
        print_resp = self.client.get(reverse('print_monthly_summary_report'), {
            'start_date': period_start.isoformat(),
            'end_date': period_end.isoformat(),
        })
        self.assertEqual(print_resp.status_code, 200)
        self.assertContains(print_resp, '0.0% Margin')
        self.assertNotContains(print_resp, '100.0% Margin')

        # PDF HTML
        pdf_req = RequestFactory().get('/')
        pdf_req.user = self.user
        pdf_html = render_to_string('job_tickets/print_monthly_summary_pdf.html', ctx, request=pdf_req)
        self.assertIn('Net Operating Profit (0.00%)', pdf_html)
        self.assertIn('0.0% Margin', pdf_html)
        self.assertNotIn('100.0% Margin', pdf_html)

        # CSV
        csv_resp = self.client.get(reverse('export_monthly_summary_csv'), {
            'start_date': period_start.isoformat(),
            'end_date': period_end.isoformat(),
        })
        self.assertEqual(csv_resp.status_code, 200)
        csv_body = csv_resp.content.decode()
        self.assertIn('Overall Margin %,100.00', csv_body)
        self.assertIn('Net Operating Margin %,0.00', csv_body)

    def test_financial_summary_cross_period_job_expenses(self):
        """Expenses before close month and after closure in another period follow closed-job matching."""
        apply_staff_access(self.user, {'staff_dashboard', 'expense_management', 'reports_dashboard', 'reports_financial'})
        self.client.force_login(self.user)

        nov_start, nov_end = report_date_bounds(date(2026, 11, 1), date(2026, 11, 30))
        dec_start, dec_end = report_date_bounds(date(2026, 12, 1), date(2026, 12, 31))

        # Job A: closed in Dec, direct expense ₹80 dated in Nov (before close month)
        job_a = JobTicket.objects.create(
            workspace=self.workspace,
            job_code='GI-261215-JOBA',
            customer_name='Customer A',
            customer_phone='9000000021',
            device_type='Laptop',
            reported_issue='Hinge',
            status='Closed',
            closed_at=timezone.make_aware(datetime.combine(date(2026, 12, 15), time(12, 0))),
            assigned_to=self.tech_profile,
        )
        ServiceLog.objects.create(
            job_ticket=job_a,
            description='Hinge Repair',
            part_cost=Decimal('0.00'),
            service_charge=Decimal('300.00'),
        )
        Expense.objects.create(
            workspace=self.workspace,
            job_ticket=job_a,
            title='Nov Advance Courier (Job A)',
            amount=Decimal('80.00'),
            category=Expense.CATEGORY_TRAVEL,
            expense_date=date(2026, 11, 25),
            recorded_by=self.user,
        )

        # Job B: closed in Nov, post-closure expense ₹60 recorded in Dec
        job_b = JobTicket.objects.create(
            workspace=self.workspace,
            job_code='GI-261120-JOBB',
            customer_name='Customer B',
            customer_phone='9000000022',
            device_type='Desktop',
            reported_issue='Power',
            status='Closed',
            closed_at=timezone.make_aware(datetime.combine(date(2026, 11, 20), time(12, 0))),
            assigned_to=self.tech_profile,
        )
        ServiceLog.objects.create(
            job_ticket=job_b,
            description='Power Repair',
            part_cost=Decimal('0.00'),
            service_charge=Decimal('400.00'),
        )
        Expense.objects.create(
            workspace=self.workspace,
            job_ticket=job_b,
            title='Dec Post-Closure Warranty Courier (Job B)',
            amount=Decimal('60.00'),
            category=Expense.CATEGORY_TRAVEL,
            expense_date=date(2026, 12, 8),
            recorded_by=self.user,
        )

        nov_ctx = get_monthly_summary_context(nov_start, nov_end, '2026-11-01', '2026-11-30', workspace=self.workspace)
        dec_ctx = get_monthly_summary_context(dec_start, dec_end, '2026-12-01', '2026-12-31', workspace=self.workspace)

        # Nov historical report matches Job B's post-closure ₹60 expense, excludes Job A's Nov-dated ₹80
        self.assertEqual(nov_ctx['overall_revenue'], Decimal('400.00'))
        self.assertEqual(nov_ctx['closed_job_expenses'], Decimal('60.00'))
        self.assertEqual(nov_ctx['period_unclosed_job_expenses'], Decimal('80.00'))
        self.assertEqual(nov_ctx['period_total_expenses'], Decimal('60.00'))
        self.assertEqual(nov_ctx['period_net_profit'], Decimal('340.00'))

        # Dec report matches Job A's Nov-dated ₹80 expense, excludes Job B's Dec-dated ₹60 post-closure expense
        self.assertEqual(dec_ctx['overall_revenue'], Decimal('300.00'))
        self.assertEqual(dec_ctx['closed_job_expenses'], Decimal('80.00'))
        self.assertEqual(dec_ctx['period_unclosed_job_expenses'], Decimal('60.00'))
        self.assertEqual(dec_ctx['period_total_expenses'], Decimal('80.00'))
        self.assertEqual(dec_ctx['period_net_profit'], Decimal('220.00'))

        # Arithmetic verification across rows & totals for both months
        for ctx in (nov_ctx, dec_ctx):
            row_rev = sum((b['revenue'] for b in ctx['closed_financial_blocks']), Decimal('0.00'))
            row_exp = sum((b['expense'] for b in ctx['closed_financial_blocks']), Decimal('0.00'))
            self.assertEqual(row_rev, ctx['overall_revenue'])
            self.assertEqual(row_exp + ctx['period_overhead_expenses'], ctx['period_total_expenses'])
            self.assertEqual(ctx['overall_revenue'] - ctx['period_total_expenses'], ctx['period_net_profit'])

        # Precise wording across HTML, print, PDF, CSV for Dec report
        expected_note = '60.00 in direct job expenses dated in this period on jobs not closed in the selected period are excluded from these totals.'
        dash_resp = self.client.get(reverse('reports_dashboard'), {'tab': 'financial', 'start_date': '2026-12-01', 'end_date': '2026-12-31'})
        self.assertContains(dash_resp, expected_note)
        print_resp = self.client.get(reverse('print_monthly_summary_report'), {'start_date': '2026-12-01', 'end_date': '2026-12-31'})
        self.assertContains(print_resp, expected_note)
        pdf_req = RequestFactory().get('/')
        pdf_req.user = self.user
        pdf_html = render_to_string('job_tickets/print_monthly_summary_pdf.html', dec_ctx, request=pdf_req)
        self.assertIn(expected_note, pdf_html)
        csv_resp = self.client.get(reverse('export_monthly_summary_csv'), {'start_date': '2026-12-01', 'end_date': '2026-12-31'})
        self.assertIn('Job Expenses Dated in Period (Jobs Not Closed in Selected Period; Excluded from P&L),60.00', csv_resp.content.decode())


class FeedbackCenterTests(TestCase):
    def setUp(self):
        self.workspace, self.user = _make_workspace_and_user(
            'feedback_staff',
            {'staff_dashboard', 'feedback_analytics'}
        )
        self.tech_user = User.objects.create_user('fb_tech', password='Password123!')
        tech_group, _ = Group.objects.get_or_create(name='Technicians')
        self.tech_user.groups.add(tech_group)
        CompanyUserMembership.objects.create(
            user=self.tech_user,
            workspace=self.workspace,
            role=CompanyUserMembership.ROLE_TECHNICIAN,
        )
        self.tech = TechnicianProfile.objects.create(
            user=self.tech_user,
            workspace=self.workspace,
            unique_id='FBT-01',
        )
        self.closed_job = JobTicket.objects.create(
            workspace=self.workspace,
            job_code='JOB-FB-001',
            customer_name='Sarah Connor',
            customer_phone='9876543210',
            device_type='Laptop',
            reported_issue='Keyboard fix',
            status='Closed',
            closed_at=timezone.now(),
            feedback_followup_enabled=True,
            feedback_due_at=timezone.now() - timezone.timedelta(hours=1),
            assigned_to=self.tech,
        )

    def test_feedback_analytics_dashboard_renders(self):
        self.client.force_login(self.user)
        res = self.client.get(reverse('feedback_analytics'))
        self.assertEqual(res.status_code, 200)
        # Verify 0 rating does not show Critical
        self.assertContains(res, "No Ratings Yet")
        self.assertNotContains(res, "Critical Attention")

    def test_feedback_queue_status_filtering(self):
        self.client.force_login(self.user)
        # Filter: need_call
        res = self.client.get(reverse('feedback_analytics') + '?queue_status=need_call')
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, self.closed_job.job_code)

        # Filter: no_answer (job is not in no_answer yet, so should be empty)
        res_na = self.client.get(reverse('feedback_analytics') + '?queue_status=no_answer')
        self.assertEqual(res_na.status_code, 200)
        self.assertNotContains(res_na, self.closed_job.job_code)

    def test_update_feedback_followup_no_answer(self):
        self.client.force_login(self.user)
        res = self.client.post(reverse('update_feedback_followup', args=[self.closed_job.job_code]), {
            'feedback_action': 'no_answer',
            'feedback_note': 'Customer phone was busy',
        })
        self.assertEqual(res.status_code, 302)
        self.closed_job.refresh_from_db()
        self.assertEqual(self.closed_job.feedback_followup_status, JobTicket.FEEDBACK_NO_ANSWER)
        self.assertEqual(self.closed_job.feedback_call_attempts, 1)
        self.assertIn('Attempt 1/3: No answer. Rescheduled for tomorrow.', self.closed_job.feedback_followup_note)
        # Due at is pushed into future (tomorrow)
        self.assertGreater(self.closed_job.feedback_due_at, timezone.now())

    def test_update_feedback_followup_no_answer_reaches_unreachable_on_third_attempt(self):
        self.client.force_login(self.user)
        self.closed_job.feedback_call_attempts = 2
        self.closed_job.save(update_fields=['feedback_call_attempts'])

        res = self.client.post(reverse('update_feedback_followup', args=[self.closed_job.job_code]), {
            'feedback_action': 'no_answer',
        })
        self.assertEqual(res.status_code, 302)
        self.closed_job.refresh_from_db()
        self.assertEqual(self.closed_job.feedback_call_attempts, 3)
        self.assertEqual(self.closed_job.feedback_followup_status, JobTicket.FEEDBACK_UNREACHABLE)
        self.assertIn('Attempt 3/3: No answer. Max attempts reached; marked unreachable.', self.closed_job.feedback_followup_note)

    def test_update_feedback_followup_call_later_default_preset(self):
        self.client.force_login(self.user)
        res = self.client.post(reverse('update_feedback_followup', args=[self.closed_job.job_code]), {
            'feedback_action': 'call_later',
            'callback_preset': '2_days',
            'feedback_note': 'Call after 5 PM',
        })
        self.assertEqual(res.status_code, 302)
        self.closed_job.refresh_from_db()
        self.assertEqual(self.closed_job.feedback_followup_status, JobTicket.FEEDBACK_CALL_LATER)
        # Approx 2 days from now
        diff = self.closed_job.feedback_due_at - timezone.now()
        self.assertGreaterEqual(diff.total_seconds(), 86400 * 1.8)
        self.assertIn('Callback requested', self.closed_job.feedback_followup_note)
        self.assertIn('Call after 5 PM', self.closed_job.feedback_followup_note)

    def test_update_feedback_followup_call_later_custom_date(self):
        self.client.force_login(self.user)
        res = self.client.post(reverse('update_feedback_followup', args=[self.closed_job.job_code]), {
            'feedback_action': 'call_later',
            'callback_preset': 'custom',
            'callback_date': '2026-10-20',
            'feedback_note': 'Customer traveling until Oct 20',
        })
        self.assertEqual(res.status_code, 302)
        self.closed_job.refresh_from_db()
        self.assertEqual(self.closed_job.feedback_followup_status, JobTicket.FEEDBACK_CALL_LATER)
        self.assertEqual(timezone.localtime(self.closed_job.feedback_due_at).strftime('%Y-%m-%d'), '2026-10-20')
        self.assertIn('Customer traveling until Oct 20', self.closed_job.feedback_followup_note)

    def test_update_feedback_followup_mark_received(self):
        self.client.force_login(self.user)
        res = self.client.post(reverse('update_feedback_followup', args=[self.closed_job.job_code]), {
            'feedback_action': 'mark_received',
            'feedback_rating': '9',
            'feedback_note': 'Very happy with fast keyboard replacement',
        })
        self.assertEqual(res.status_code, 302)
        self.closed_job.refresh_from_db()
        self.assertEqual(self.closed_job.feedback_followup_status, JobTicket.FEEDBACK_RECEIVED)
        self.assertEqual(self.closed_job.feedback_rating, 9)
        self.assertIn('Very happy', self.closed_job.feedback_comment)


