import json
import mimetypes
from decimal import Decimal
from django.db import transaction
from django.core.exceptions import ValidationError
from django.shortcuts import render, get_object_or_404, redirect
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse, HttpResponseForbidden, HttpResponse
from django.utils import timezone
from django.utils.text import slugify
from django.db.models import Q, Sum
from django.contrib import messages
from django.contrib.auth.models import User
from django.views.decorators.http import require_POST

from job_tickets.models import (
    SalesLead,
    LeadPayment,
    LeadActivityLog,
    LeadStickyNote,
    LeadCameraAnglePhoto,
    CRMDepartment,
    CRMDepartmentMember,
    CRMLeadCategory,
    CRMPipelineStage,
    get_or_create_default_crm_department,
    get_user_crm_departments,
    user_is_crm_dept_leader,
    get_or_create_default_crm_categories,
    get_or_create_default_crm_stages,
    get_builtin_crm_category_templates,
    seed_department_categories,
    Client,
    CompanyProfile,
    CompanyWorkspace,
    FinancialAccount,
)
from job_tickets.models_crm import (
    CRMNotification,
    create_crm_notification,
    filter_follow_up_eligible_leads,
    sync_due_and_overdue_notifications_for_user,
)
from job_tickets.views.helpers import phone_lookup_variants
from job_tickets.access_control import user_has_staff_access


def _crm_money(raw):
    amount = LeadPayment._meta.get_field('amount').clean(raw, None)
    if amount < 0:
        raise ValidationError('Enter a non-negative amount.')
    return amount


def _crm_error(request, message, lead):
    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({'status': 'error', 'message': message}, status=400)
    messages.error(request, message)
    return redirect('crm_lead_detail', lead_id=lead.pk)


def _crm_company(request):
    workspace = getattr(request, 'current_workspace', None)
    if workspace is None:
        from django.core.exceptions import PermissionDenied
        legacy = CompanyProfile.objects.filter(workspace__isnull=True).first()
        if legacy:
            return legacy
        if CompanyProfile.objects.exists():
            raise PermissionDenied
    return CompanyProfile.get_profile(workspace=workspace)


def _staff_check(request):
    if not request.user.is_authenticated:
        return False
    if request.user.is_superuser:
        return True
    return request.user.is_staff and user_has_staff_access(request.user, "crm")


def _resolve_crm_department(request, company):
    """Resolve active CRMDepartment for the user from query/POST/session."""
    user_depts = get_user_crm_departments(request.user, company)
    if not user_depts:
        default_dept = get_or_create_default_crm_department(company)
        user_depts = [default_dept]

    raw_dept = (
        request.POST.get('dept')
        or request.GET.get('dept')
        or str(request.session.get('crm_active_dept_id') or '')
    ).strip()

    selected_dept = None
    if raw_dept.isdigit():
        dept_id = int(raw_dept)
        selected_dept = next((d for d in user_depts if d.id == dept_id), None)
    elif raw_dept:
        selected_dept = next((d for d in user_depts if d.code == raw_dept), None)

    if selected_dept is None:
        selected_dept = user_depts[0]

    request.session['crm_active_dept_id'] = selected_dept.id
    is_leader = user_is_crm_dept_leader(request.user, selected_dept)
    return selected_dept, user_depts, is_leader


@login_required
def crm_client_lookup_api(request):
    """
    AJAX endpoint to search existing Client records by phone number.
    Auto-populates customer name, address/location, and email.
    """
    if not _staff_check(request):
        return JsonResponse({'error': 'Unauthorized'}, status=403)

    raw_phone = request.GET.get('phone', '').strip()
    if not raw_phone or len(raw_phone) < 4:
        return JsonResponse({'found': False})

    variants = phone_lookup_variants(raw_phone)
    client = Client.objects.filter(workspace=getattr(request, 'current_workspace', None), phone__in=variants, is_active=True).first()
    if not client:
        client = Client.objects.filter(workspace=getattr(request, 'current_workspace', None), phone__icontains=raw_phone, is_active=True).first()

    if client:
        return JsonResponse({
            'found': True,
            'client': {
                'id': client.id,
                'name': client.name,
                'phone': client.phone,
                'email': client.email or '',
                'address': client.address or '',
                'company_name': client.company_name or '',
            }
        })
    return JsonResponse({'found': False})


def crm_report_metrics(company, user, start_date, end_date):
    from django.db.models import OuterRef, Subquery
    from django.db.models.functions import Coalesce
    departments = get_user_crm_departments(user, company)
    scope = Q(department__in=departments)
    if user.is_superuser or any(d.is_default for d in departments):
        scope |= Q(department__isnull=True)
    default_department_id = next((d.pk for d in departments if d.is_default), None)
    from ..models_crm import with_crm_outcome
    active_leads_qs = with_crm_outcome(SalesLead.objects.filter(scope, company=company, is_deleted=False))
    deleted_leads_count = SalesLead.objects.filter(scope, company=company, is_deleted=True).count()

    # Inquiries created during this period
    period_leads = active_leads_qs.filter(created_at__date__gte=start_date, created_at__date__lte=end_date)
    new_inquiries_count = period_leads.count()

    # Currently active / open in pipeline (any lead currently not closed)
    active_pipeline_leads = active_leads_qs.filter(crm_outcome='active')
    active_pipeline_count = active_pipeline_leads.count()
    active_pipeline_value = active_pipeline_leads.aggregate(total=Sum('deal_value'))['total'] or Decimal('0.00')

    # Later edits and payments must not move a deal into a new period.
    latest_change = LeadActivityLog.objects.filter(
        lead_id=OuterRef('pk'), action_type='stage_change'
    ).order_by('-created_at', '-pk').values('created_at')[:1]
    closures = active_leads_qs.annotate(
        stage_since=Coalesce(Subquery(latest_change), 'created_at')
    )
    # Won leads during period
    won_leads_period = closures.filter(crm_outcome='won', stage_since__date__gte=start_date, stage_since__date__lte=end_date)
    won_leads_count = won_leads_period.count()
    won_leads_value = won_leads_period.aggregate(total=Sum('deal_value'))['total'] or Decimal('0.00')

    # Lost leads during period
    lost_leads_period = closures.filter(crm_outcome='lost', stage_since__date__gte=start_date, stage_since__date__lte=end_date)
    lost_leads_count = lost_leads_period.count()
    lost_leads_value = lost_leads_period.aggregate(total=Sum('deal_value'))['total'] or Decimal('0.00')

    total_closed = won_leads_count + lost_leads_count
    conversion_rate = round((won_leads_count / total_closed) * 100, 1) if total_closed > 0 else 0.0

    # Total cash collected in this period
    period_payments = LeadPayment.objects.filter(
        lead__in=active_leads_qs,
        payment_date__gte=start_date,
        payment_date__lte=end_date
    )
    total_cash_collected = period_payments.aggregate(total=Sum('amount'))['total'] or Decimal('0.00')

    # Current balances include payments from all dates. Cap each deal separately.
    active_balance = won_balance = Decimal('0.00')
    for deal in active_leads_qs.exclude(crm_outcome='lost').values(
        'pk', 'crm_outcome', 'deal_value'
    ).annotate(received=Sum('payments__amount')).iterator():
        balance = max(Decimal('0.00'), (deal['deal_value'] or Decimal('0.00')) -
                      (deal['received'] or Decimal('0.00')))
        if deal['crm_outcome'] == 'won':
            won_balance += balance
        else:
            active_balance += balance
    outstanding_receivables = active_balance + won_balance

    return {
        'department_scope': scope,
        'default_department_id': default_department_id,
        'active_leads_qs': active_leads_qs,
        'deleted_leads_count': deleted_leads_count,
        'period_leads': period_leads,
        'new_inquiries_count': new_inquiries_count,
        'active_pipeline_leads': active_pipeline_leads,
        'active_pipeline_count': active_pipeline_count,
        'active_pipeline_value': active_pipeline_value,
        'won_leads_period': won_leads_period,
        'won_leads_count': won_leads_count,
        'won_leads_value': won_leads_value,
        'lost_leads_period': lost_leads_period,
        'lost_leads_count': lost_leads_count,
        'lost_leads_value': lost_leads_value,
        'conversion_rate': conversion_rate,
        'period_payments': period_payments,
        'total_cash_collected': total_cash_collected,
        'outstanding_receivables': outstanding_receivables,
        'active_balance': active_balance,
        'won_balance': won_balance,
    }


@login_required
def crm_reports_view(request):
    """
    Dedicated CRM Reports & Analytics View with:
    - Current month / selected period KPI cards
    - Strict isolation of deleted leads from active lead sums
    - Comprehensive Staff Performance & Lead Comparison Table:
      * Staff member details
      * Currently active leads count & value
      * Won leads count & value
      * Lost leads count & value
      * Total inquiries handled
      * Win Conversion Rate %
      * Cash Collected (LeadPayment)
    - Category breakdown
    - Stage funnel distribution
    """
    if not _staff_check(request) or not user_has_staff_access(request.user, "crm_reports"):
        return HttpResponseForbidden("Access denied. CRM Reports permission required.")

    company = _crm_company(request)
    today = timezone.localdate()

    # Timeframe handling
    period = request.GET.get('period', 'this_month').strip()
    date_from_str = request.GET.get('date_from', '').strip()
    date_to_str = request.GET.get('date_to', '').strip()

    if period == 'this_month':
        start_date = today.replace(day=1)
        end_date = today
        period_label = f"This Month ({start_date.strftime('%b %Y')})"
    elif period == 'last_month':
        first_this_month = today.replace(day=1)
        last_day_prev_month = first_this_month - timezone.timedelta(days=1)
        start_date = last_day_prev_month.replace(day=1)
        end_date = last_day_prev_month
        period_label = f"Last Month ({start_date.strftime('%b %Y')})"
    elif period == 'this_quarter':
        current_quarter = (today.month - 1) // 3 + 1
        start_month = 3 * (current_quarter - 1) + 1
        start_date = today.replace(month=start_month, day=1)
        end_date = today
        period_label = f"Q{current_quarter} {today.year}"
    elif period == 'this_year':
        start_date = today.replace(month=1, day=1)
        end_date = today
        period_label = f"Year {today.year}"
    elif period == 'custom' or (date_from_str and date_to_str):
        try:
            start_date = timezone.datetime.strptime(date_from_str, '%Y-%m-%d').date() if date_from_str else today.replace(day=1)
        except Exception:
            start_date = today.replace(day=1)
        try:
            end_date = timezone.datetime.strptime(date_to_str, '%Y-%m-%d').date() if date_to_str else today
        except Exception:
            end_date = today
        if end_date < start_date:
            start_date, end_date = end_date, start_date
            date_from_str, date_to_str = start_date.isoformat(), end_date.isoformat()
        period = 'custom'
        period_label = f"{start_date.strftime('%d %b %Y')} to {end_date.strftime('%d %b %Y')}"
    else:
        start_date = today.replace(day=1)
        end_date = today
        period_label = f"This Month ({start_date.strftime('%b %Y')})"

    metrics = crm_report_metrics(company, request.user, start_date, end_date)
    scope = metrics['department_scope']
    default_department_id = metrics['default_department_id']
    active_leads_qs = metrics['active_leads_qs']
    deleted_leads_count = metrics['deleted_leads_count']
    period_leads = metrics['period_leads']
    new_inquiries_count = metrics['new_inquiries_count']
    active_pipeline_leads = metrics['active_pipeline_leads']
    active_pipeline_count = metrics['active_pipeline_count']
    active_pipeline_value = metrics['active_pipeline_value']
    won_leads_period = metrics['won_leads_period']
    won_leads_count = metrics['won_leads_count']
    won_leads_value = metrics['won_leads_value']
    lost_leads_period = metrics['lost_leads_period']
    lost_leads_count = metrics['lost_leads_count']
    lost_leads_value = metrics['lost_leads_value']
    conversion_rate = metrics['conversion_rate']
    period_payments = metrics['period_payments']
    total_cash_collected = metrics['total_cash_collected']
    outstanding_receivables = metrics['outstanding_receivables']
    active_balance = metrics['active_balance']
    won_balance = metrics['won_balance']
    # ── STAFF PERFORMANCE & COMPARISON MATRIX ──
    staff_users = list(User.objects.filter(
        Q(assigned_sales_leads__company=company) |
        Q(created_sales_leads__company=company) |
        Q(is_staff=True, is_active=True)
    ).distinct().order_by('first_name', 'username'))

    staff_comparison = []
    totals = {
        'active_count': 0,
        'active_value': Decimal('0.00'),
        'won_count': 0,
        'won_value': Decimal('0.00'),
        'lost_count': 0,
        'lost_value': Decimal('0.00'),
        'total_handled': 0,
        'cash_collected': Decimal('0.00'),
    }

    for staff in [*staff_users, None]:
        s_active = active_pipeline_leads.filter(assigned_to=staff)
        s_active_count = s_active.count()
        s_active_val = s_active.aggregate(t=Sum('deal_value'))['t'] or Decimal('0.00')

        s_won = won_leads_period.filter(assigned_to=staff)
        s_won_count = s_won.count()
        s_won_val = s_won.aggregate(t=Sum('deal_value'))['t'] or Decimal('0.00')

        s_lost = lost_leads_period.filter(assigned_to=staff)
        s_lost_count = s_lost.count()
        s_lost_val = s_lost.aggregate(t=Sum('deal_value'))['t'] or Decimal('0.00')

        s_handled = s_active_count + s_won_count + s_lost_count
        s_closed = s_won_count + s_lost_count
        s_win_rate = round((s_won_count / s_closed) * 100, 1) if s_closed > 0 else 0.0

        s_payments = period_payments.filter(lead__assigned_to=staff)
        s_cash = s_payments.aggregate(t=Sum('amount'))['t'] or Decimal('0.00')

        if s_handled > 0 or s_cash > Decimal('0.00'):
            staff_comparison.append({
                'user': staff,
                'name': (staff.get_full_name() or staff.username) if staff else 'Unassigned',
                'username': staff.username if staff else '',
                'active_count': s_active_count,
                'active_value': s_active_val,
                'won_count': s_won_count,
                'won_value': s_won_val,
                'lost_count': s_lost_count,
                'lost_value': s_lost_val,
                'total_handled': s_handled,
                'win_rate': s_win_rate,
                'cash_collected': s_cash,
            })
            totals['active_count'] += s_active_count
            totals['active_value'] += s_active_val
            totals['won_count'] += s_won_count
            totals['won_value'] += s_won_val
            totals['lost_count'] += s_lost_count
            totals['lost_value'] += s_lost_val
            totals['total_handled'] += s_handled
            totals['cash_collected'] += s_cash

    staff_comparison.sort(key=lambda x: (x['won_value'], x['active_count']), reverse=True)
    total_staff_closed = totals['won_count'] + totals['lost_count']
    totals['win_rate'] = round((totals['won_count'] / total_staff_closed) * 100, 1) if total_staff_closed > 0 else 0.0

    # ── CATEGORY BREAKDOWN ──
    inquiry_wins = period_leads.filter(crm_outcome='won')
    from django.db.models import Count
    category_metrics = []
    def definitions(model):
        return {(obj.department_id, obj.code): obj for obj in
                model.objects.filter(scope, company=company).select_related('department')}

    def label_for(mapping, department_id, code):
        item = mapping.get((department_id, code))
        if department_id is None and item is None:
            item = mapping.get((default_department_id, code))
        name = item.name if item else (code or 'Uncategorized')
        return name, item.color if item else '#64748b'

    labels = definitions(CRMLeadCategory)
    for row in period_leads.order_by().values('department_id', 'department__name', 'category').annotate(
        count=Count('pk'), value=Sum('deal_value'),
        won_count=Count('pk', filter=Q(crm_outcome='won')),
    ).order_by('category', 'department_id'):
        code = row.pop('category')
        name, color = label_for(labels, row['department_id'], code)
        category_metrics.append(dict(row, code=code, name=name, color=color))

    stage_metrics = []
    stages = definitions(CRMPipelineStage)
    for row in active_leads_qs.order_by().values('department_id', 'department__name', 'stage', 'crm_outcome').annotate(
        count=Count('pk'), value=Sum('deal_value')
    ).order_by('stage', 'department_id'):
        code = row['stage']
        name, color = label_for(stages, row['department_id'], code)
        stage_metrics.append({
            'code': code, 'name': name, 'department__name': row['department__name'], 'color': color,
            'is_won': row['crm_outcome'] == 'won', 'is_lost': row['crm_outcome'] == 'lost',
            'count': row['count'], 'value': row['value'],
        })

    # Source & Referral metrics for the period
    source_metrics = []
    source_labels = dict(SalesLead.LeadSource.choices)
    for row in period_leads.order_by().values('lead_source').annotate(
        count=Count('pk'), value=Sum('deal_value'),
        won_count=Count('pk', filter=Q(crm_outcome='won')),
    ).order_by('lead_source'):
        code = row.pop('lead_source')
        source_metrics.append(dict(row, code=code, label=source_labels.get(code, code or 'Unknown')))

    staff_referral_metrics = []
    for staff in staff_users:
        ref_qs = period_leads.filter(referral_type=SalesLead.ReferralType.STAFF, referred_by_user=staff)
        ref_count = ref_qs.count()
        if ref_count > 0:
            staff_referral_metrics.append({
                'name': staff.get_full_name() or staff.username,
                'count': ref_count,
                'won_count': inquiry_wins.filter(referral_type=SalesLead.ReferralType.STAFF, referred_by_user=staff).count(),
                'value': ref_qs.aggregate(t=Sum('deal_value'))['t'] or Decimal('0.00'),
            })
    external_referral_leads = list(
        period_leads.filter(referral_type=SalesLead.ReferralType.EXTERNAL)
        .order_by('-created_at')[:25]
    )

    # Leads Brought Leaderboard (Staff: created_by or referred_by_user; External: grouped by name/phone)
    staff_brought_leaderboard = []
    for staff in staff_users:
        brought_qs = period_leads.filter(
            Q(referred_by_user=staff, referral_type=SalesLead.ReferralType.STAFF) |
            Q(created_by=staff)
        ).distinct()
        total_brought = brought_qs.count()
        if total_brought == 0:
            continue
        referred_cnt = period_leads.filter(referral_type=SalesLead.ReferralType.STAFF, referred_by_user=staff).count()
        created_cnt = period_leads.filter(created_by=staff).count()
        won_brought_qs = inquiry_wins.filter(
            Q(referred_by_user=staff, referral_type=SalesLead.ReferralType.STAFF) |
            Q(created_by=staff)
        ).distinct()
        won_cnt = won_brought_qs.count()
        won_val = won_brought_qs.aggregate(t=Sum('deal_value'))['t'] or Decimal('0.00')
        win_pct = round((won_cnt / total_brought) * 100, 1) if total_brought > 0 else 0.0
        staff_brought_leaderboard.append({
            'user': staff,
            'name': staff.get_full_name() or staff.username,
            'username': staff.username,
            'referred_count': referred_cnt,
            'created_count': created_cnt,
            'total_brought': total_brought,
            'won_count': won_cnt,
            'won_value': won_val,
            'win_rate': win_pct,
        })
    staff_brought_leaderboard.sort(key=lambda r: (r['total_brought'], r['won_count'], r['won_value']), reverse=True)

    ext_groups = {}
    for el in period_leads.filter(referral_type=SalesLead.ReferralType.EXTERNAL):
        key = ((el.referral_name or 'External').strip(), (el.referral_phone or '').strip())
        if key not in ext_groups:
            ext_groups[key] = {'name': key[0], 'phone': key[1], 'count': 0, 'won_count': 0, 'won_value': Decimal('0.00')}
        ext_groups[key]['count'] += 1
    for el in inquiry_wins.filter(referral_type=SalesLead.ReferralType.EXTERNAL):
        key = ((el.referral_name or 'External').strip(), (el.referral_phone or '').strip())
        if key in ext_groups:
            ext_groups[key]['won_count'] += 1
            ext_groups[key]['won_value'] += (el.deal_value or Decimal('0.00'))
    external_referrer_leaderboard = sorted(
        ext_groups.values(),
        key=lambda r: (r['count'], r['won_count'], r['won_value']),
        reverse=True,
    )

    context = {
        'company': company,
        'today': today,
        'period': period,
        'period_label': period_label,
        'start_date': start_date,
        'end_date': end_date,
        'new_inquiries_count': new_inquiries_count,
        'active_pipeline_count': active_pipeline_count,
        'active_pipeline_value': active_pipeline_value,
        'won_leads_count': won_leads_count,
        'won_leads_value': won_leads_value,
        'lost_leads_count': lost_leads_count,
        'lost_leads_value': lost_leads_value,
        'conversion_rate': conversion_rate,
        'total_cash_collected': total_cash_collected,
        'outstanding_receivables': outstanding_receivables,
        'active_balance': active_balance,
        'won_balance': won_balance,
        'deleted_leads_count': deleted_leads_count,
        'staff_comparison': staff_comparison,
        'totals': totals,
        'category_metrics': category_metrics,
        'stage_metrics': stage_metrics,
        'source_metrics': source_metrics,
        'staff_referral_metrics': staff_referral_metrics,
        'external_referral_leads': external_referral_leads,
        'staff_brought_leaderboard': staff_brought_leaderboard,
        'external_referrer_leaderboard': external_referrer_leaderboard,
    }
    return render(request, 'job_tickets/crm/reports.html', context)


@login_required
def crm_pipeline_view(request):
    """
    Main Sales CRM Pipeline view supporting:
    - Kanban Board View & Dense List Table View toggle
    - Dynamic Category filtering
    - Follow-up intelligence (Due Today, Overdue, All)
    - Dynamic Stage & Date range filtering
    - Live Search
    """
    if not _staff_check(request):
        return HttpResponseForbidden("Access denied. Staff privilege required.")

    company = _crm_company(request)
    today = timezone.localdate()
    selected_dept, user_departments, is_dept_leader = _resolve_crm_department(request, company)

    # Load dynamic categories and stages scoped to active department (auto-seed if empty)
    categories_qs = CRMLeadCategory.objects.filter(
        company=company, department=selected_dept, is_active=True
    ).order_by('display_order', 'id')
    if not categories_qs.exists():
        get_or_create_default_crm_categories(company, department=selected_dept)
        categories_qs = CRMLeadCategory.objects.filter(
            company=company, department=selected_dept, is_active=True
        ).order_by('display_order', 'id')

    stages_qs = CRMPipelineStage.objects.filter(
        company=company, department=selected_dept, is_active=True
    ).order_by('display_order', 'id')
    if not stages_qs.exists():
        get_or_create_default_crm_stages(company, department=selected_dept)
        stages_qs = CRMPipelineStage.objects.filter(
            company=company, department=selected_dept, is_active=True
        ).order_by('display_order', 'id')

    closed_stages = [s.code for s in stages_qs if (s.is_won_stage or s.is_lost_stage)]
    if not closed_stages:
        closed_stages = ['won', 'lost']

    can_view_all_leads = user_has_staff_access(request.user, "crm_view_all")

    # Query params
    selected_staff = request.GET.get('staff', 'my').strip()
    if not can_view_all_leads and selected_staff not in ('my', 'transfers'):
        selected_staff = 'my'
    selected_category = request.GET.get('category', 'all').strip()
    selected_stage = request.GET.get('stage', 'active').strip() or 'active'
    selected_follow_up = request.GET.get('follow_up', 'all').strip()
    selected_date = request.GET.get('date', 'all').strip()
    date_from = request.GET.get('date_from', '').strip()
    date_to = request.GET.get('date_to', '').strip()
    search_q = request.GET.get('q', '').strip()
    view_mode = request.GET.get('view_mode', 'board').strip()

    leads_qs = SalesLead.objects.filter(
        company=company, department=selected_dept, is_deleted=False
    ).select_related('client', 'assigned_to', 'created_by', 'transfer_to', 'transfer_requested_by', 'department').prefetch_related('payments')
    deleted_leads_count = SalesLead.objects.filter(company=company, department=selected_dept, is_deleted=True).count()

    # Only list staff users who actually have active leads assigned in this department
    all_staff_members = list(User.objects.filter(
        assigned_sales_leads__company=company,
        assigned_sales_leads__department=selected_dept,
        assigned_sales_leads__is_deleted=False,
    ).distinct().order_by('first_name', 'username'))

    # Pending transfer count for current logged-in user
    pending_transfers_count = SalesLead.objects.filter(
        company=company,
        department=selected_dept,
        is_deleted=False,
        transfer_to=request.user,
        transfer_status='pending'
    ).count()

    # Apply Staff filter (Default: 'my' - logged-in staff member only)
    if selected_staff == 'my':
        leads_qs = leads_qs.filter(assigned_to=request.user)
    elif selected_staff == 'all':
        pass  # Show all staff leads
    elif selected_staff == 'transfers':
        leads_qs = leads_qs.filter(transfer_to=request.user, transfer_status='pending')
    elif selected_staff.isdigit():
        leads_qs = leads_qs.filter(assigned_to_id=int(selected_staff))

    won_stage_codes = [s.code for s in stages_qs if s.is_won_stage] or ['won']
    lost_stage_codes = [s.code for s in stages_qs if s.is_lost_stage] or ['lost']

    # Apply Category filter
    if selected_category and selected_category != 'all':
        leads_qs = leads_qs.filter(category=selected_category)

    # Apply Date range filter
    if selected_date == 'today':
        leads_qs = leads_qs.filter(created_at__date=today)
    elif selected_date == 'week':
        week_ago = today - timezone.timedelta(days=6)
        leads_qs = leads_qs.filter(created_at__date__range=(week_ago, today))
    elif selected_date == 'month':
        month_ago = today - timezone.timedelta(days=29)
        leads_qs = leads_qs.filter(created_at__date__range=(month_ago, today))
    elif selected_date == 'custom' or ('date' not in request.GET and (date_from or date_to)):
        selected_date = 'custom'
        try:
            date_from, date_to = [timezone.datetime.strptime(v, '%Y-%m-%d').date().isoformat() if v else '' for v in (date_from, date_to)]
        except ValueError:
            messages.error(request, 'Choose valid dates for the lead filter.')
            leads_qs = leads_qs.none()
            date_from = date_to = ''
        if date_from and date_to and date_from > date_to:
            date_from, date_to = date_to, date_from
        if date_from:
            leads_qs = leads_qs.filter(created_at__date__gte=date_from)
        if date_to:
            leads_qs = leads_qs.filter(created_at__date__lte=date_to)

    # Apply Search Query
    if search_q:
        leads_qs = leads_qs.filter(
            Q(lead_code__icontains=search_q) |
            Q(customer_name__icontains=search_q) |
            Q(customer_phone__icontains=search_q) |
            Q(site_location__icontains=search_q) |
            Q(title__icontains=search_q)
        )

    # Global KPI counts across follow-up eligible leads (active + Won with pending balance)
    total_leads_count = leads_qs.count()
    follow_up_eligible_qs = filter_follow_up_eligible_leads(
        leads_qs,
        won_stage_codes=won_stage_codes,
        lost_stage_codes=lost_stage_codes,
    )
    due_today_count = follow_up_eligible_qs.filter(next_follow_up=today).count()
    overdue_count = follow_up_eligible_qs.filter(next_follow_up__lt=today).count()
    active_deal_sum = leads_qs.exclude(stage__in=closed_stages).aggregate(
        total=Sum('deal_value')
    )['total'] or Decimal('0.00')

    balances = leads_qs.values('pk', 'stage', 'deal_value').annotate(received=Sum('payments__amount'))
    total_collected_sum = total_outstanding_balance = Decimal('0.00')
    for lead in balances:
        paid = lead['received'] or Decimal('0.00')
        total_collected_sum += paid
        if lead['stage'] not in lost_stage_codes:
            total_outstanding_balance += max(Decimal('0.00'), (lead['deal_value'] or Decimal('0.00')) - paid)

    won_leads_count = leads_qs.filter(stage__in=won_stage_codes).count()
    lost_leads_count = leads_qs.filter(stage__in=lost_stage_codes).count()

    # Apply Stage / Deal Status filter (default: 'active' hides Won & Lost from active board)
    if selected_stage == 'active':
        if not search_q and selected_follow_up not in ('due_today', 'overdue'):
            leads_qs = leads_qs.exclude(stage__in=closed_stages)
    elif selected_stage == 'won':
        leads_qs = leads_qs.filter(stage__in=won_stage_codes)
    elif selected_stage == 'lost':
        leads_qs = leads_qs.filter(stage__in=lost_stage_codes)
    elif selected_stage and selected_stage != 'all':
        leads_qs = leads_qs.filter(stage=selected_stage)

    # Apply Follow-up filter (includes active leads + Won leads with pending balance)
    if selected_follow_up == 'due_today':
        leads_qs = filter_follow_up_eligible_leads(
            leads_qs, won_stage_codes=won_stage_codes, lost_stage_codes=lost_stage_codes
        ).filter(next_follow_up=today)
    elif selected_follow_up == 'overdue':
        leads_qs = filter_follow_up_eligible_leads(
            leads_qs, won_stage_codes=won_stage_codes, lost_stage_codes=lost_stage_codes
        ).filter(next_follow_up__lt=today)

    # Group leads by stage for Kanban Board view
    if selected_stage == 'active':
        if search_q or selected_follow_up in ('due_today', 'overdue'):
            matching_stages = {lead.stage for lead in leads_qs}
            visible_stages = [
                stg for stg in stages_qs
                if not (stg.is_won_stage or stg.is_lost_stage) or stg.code in matching_stages
            ]
        else:
            visible_stages = [stg for stg in stages_qs if not (stg.is_won_stage or stg.is_lost_stage)]
    elif selected_stage == 'won':
        visible_stages = [stg for stg in stages_qs if stg.is_won_stage]
    elif selected_stage == 'lost':
        visible_stages = [stg for stg in stages_qs if stg.is_lost_stage]
    elif selected_stage and selected_stage != 'all':
        visible_stages = [stg for stg in stages_qs if stg.code == selected_stage]
    else:
        visible_stages = list(stages_qs)

    board_columns = []
    for stg in visible_stages:
        stage_leads = [lead for lead in leads_qs if lead.stage == stg.code]
        stage_total_val = sum((lead.deal_value for lead in stage_leads), Decimal('0.00'))
        board_columns.append({
            'key': stg.code,
            'name': stg.name,
            'color': stg.color,
            'is_won': stg.is_won_stage,
            'is_lost': stg.is_lost_stage,
            'leads': stage_leads,
            'count': len(stage_leads),
            'total_value': stage_total_val,
        })

    context = {
        'company': company,
        'leads': leads_qs,
        'board_columns': board_columns,
        'stages': stages_qs,
        'categories': categories_qs,
        'categories_json': json.dumps({
            cat.code: {
                'name': cat.name,
                'color': cat.color,
                'fields': cat.fields_schema or []
            }
            for cat in categories_qs
        }),
        'view_mode': view_mode,
        'selected_staff': selected_staff,
        'all_staff_members': all_staff_members,
        'can_view_all_leads': can_view_all_leads,
        'selected_dept': selected_dept,
        'user_departments': user_departments,
        'is_dept_leader': is_dept_leader,
        'can_open_crm_settings': bool(request.user.is_superuser or is_dept_leader),
        'pending_transfers_count': pending_transfers_count,
        'selected_category': selected_category,
        'selected_stage': selected_stage,
        'selected_follow_up': selected_follow_up,
        'selected_date': selected_date,
        'date_from': date_from,
        'date_to': date_to,
        'search_q': search_q,
        'total_leads_count': total_leads_count,
        'due_today_count': due_today_count,
        'overdue_count': overdue_count,
        'active_deal_sum': active_deal_sum,
        'total_collected_sum': total_collected_sum,
        'total_outstanding_balance': total_outstanding_balance,
        'deleted_leads_count': deleted_leads_count,
        'won_leads_count': won_leads_count,
        'lost_leads_count': lost_leads_count,
        'lead_source_choices': SalesLead.LeadSource.choices,
        'referral_type_choices': SalesLead.ReferralType.choices,
        'referral_staff_users': User.objects.filter(is_active=True, is_staff=True).order_by('first_name', 'username'),
        'today': today,
    }
    return render(request, 'job_tickets/crm/pipeline.html', context)


@login_required
def crm_lead_create_view(request):
    """
    Create a new Sales Lead with dynamic category requirements and Client directory integration.
    """
    if not _staff_check(request):
        return HttpResponseForbidden("Access denied.")

    company = _crm_company(request)
    selected_dept, _, _ = _resolve_crm_department(request, company)
    categories_qs = CRMLeadCategory.objects.filter(
        company=company, department=selected_dept, is_active=True
    ).order_by('display_order', 'id')
    stages_qs = CRMPipelineStage.objects.filter(
        company=company, department=selected_dept, is_active=True
    ).order_by('display_order', 'id')

    if request.method == 'POST':
        category = request.POST.get('category', '').strip()
        title = request.POST.get('title', '').strip()
        customer_name = request.POST.get('customer_name', '').strip()
        customer_phone = request.POST.get('customer_phone', '').strip()
        customer_email = request.POST.get('customer_email', '').strip()
        site_location = request.POST.get('site_location', '').strip()
        priority = request.POST.get('priority', 'warm').strip()
        deal_value_str = request.POST.get('deal_value', '0').strip()
        next_follow_up = request.POST.get('next_follow_up', '').strip() or None
        stage = request.POST.get('stage', 'new').strip()
        quotation_notes = request.POST.get('quotation_notes', '').strip()
        quotation_number = request.POST.get('quotation_number', '').strip()
        notes = request.POST.get('notes', '').strip()

        if not customer_name or not customer_phone:
            messages.error(request, "Customer name and phone number are required.")
            return redirect('crm_pipeline')

        try:
            deal_value = _crm_money(deal_value_str or '0')
        except ValidationError:
            messages.error(request, 'Enter a valid deal value with up to two decimal places.')
            return redirect('crm_pipeline')

        # Connect or create Client in directory
        client = None
        client_id = request.POST.get('client_id', '').strip()
        if client_id and client_id.isdigit():
            client = Client.objects.filter(workspace=getattr(request, 'current_workspace', None), id=int(client_id)).first()

        if not client:
            variants = phone_lookup_variants(customer_phone)
            client = Client.objects.filter(workspace=getattr(request, 'current_workspace', None), phone__in=variants).first()

        if not client:
            try:
                active_ws = company.workspace
                client = Client.objects.create(
                    workspace=active_ws,
                    name=customer_name,
                    phone=customer_phone,
                    email=customer_email,
                    address=site_location,
                )
            except Exception:
                pass
        else:
            # Auto-sync email, address, and name to customer directory
            updated_client_fields = []
            if customer_email and client.email != customer_email:
                client.email = customer_email
                updated_client_fields.append('email')
            if site_location and client.address != site_location:
                client.address = site_location
                updated_client_fields.append('address')
            if customer_name and client.name != customer_name:
                client.name = customer_name
                updated_client_fields.append('name')
            if updated_client_fields:
                updated_client_fields.append('updated_at')
                try:
                    client.save(update_fields=updated_client_fields)
                except Exception:
                    pass

        # Build dynamic category requirements JSON
        req_data = {}
        cat_obj = categories_qs.filter(code=category).first() if category else None
        schema_fields = cat_obj.fields_schema if (cat_obj and cat_obj.fields_schema) else []
        bool_keys = {f['key'] for f in schema_fields if f.get('type') == 'boolean'}

        # First collect any dynamic fields prefixed with spec_
        for post_k, post_v in request.POST.items():
            if post_k.startswith('spec_'):
                clean_k = post_k[5:]
                if clean_k in bool_keys:
                    req_data[clean_k] = True
                else:
                    req_data[clean_k] = post_v

        # Unchecked checkboxes default to False
        for b_key in bool_keys:
            if b_key not in req_data:
                req_data[b_key] = False

        # Fallback to legacy field names if dynamic spec_ fields were not supplied
        if not req_data and category:
            if category == 'cctv':
                req_data = {
                    'premises_type': request.POST.get('cctv_premises_type', 'Residential'),
                    'camera_tech': request.POST.get('cctv_camera_tech', 'HD_Analog'),
                    'camera_count': int(request.POST.get('cctv_camera_count', 4) or 4),
                    'dome_count': int(request.POST.get('cctv_dome_count', 2) or 0),
                    'bullet_count': int(request.POST.get('cctv_bullet_count', 2) or 0),
                    'storage_hdd': request.POST.get('cctv_storage_hdd', '1TB'),
                    'cable_meters': int(request.POST.get('cctv_cable_meters', 90) or 0),
                    'power_type': request.POST.get('cctv_power_type', 'Centralized SMPS'),
                    'rack_needed': request.POST.get('cctv_rack_needed') == '1',
                    'monitor_needed': request.POST.get('cctv_monitor_needed') == '1',
                    'internet_available': request.POST.get('cctv_internet_available') == '1',
                }
            elif category == 'custom_pc':
                req_data = {
                    'purpose': request.POST.get('pc_purpose', 'Gaming & Editing'),
                    'target_budget': request.POST.get('pc_target_budget', ''),
                    'processor': request.POST.get('pc_processor', ''),
                    'motherboard': request.POST.get('pc_motherboard', ''),
                    'ram': request.POST.get('pc_ram', '16GB'),
                    'storage_primary': request.POST.get('pc_storage_primary', '512GB NVMe SSD'),
                    'storage_secondary': request.POST.get('pc_storage_secondary', 'None'),
                    'gpu': request.POST.get('pc_gpu', ''),
                    'cabinet_smps': request.POST.get('pc_cabinet_smps', ''),
                    'monitor_included': request.POST.get('pc_monitor_included', 'None'),
                }
            elif category == 'laptop':
                req_data = {
                    'condition': request.POST.get('laptop_condition', 'Refurbished'),
                    'purpose': request.POST.get('laptop_purpose', 'Office & Browsing'),
                    'preferred_brands': request.POST.get('laptop_preferred_brands', ''),
                    'screen_size': request.POST.get('laptop_screen_size', '14"'),
                    'specs_notes': request.POST.get('laptop_specs_notes', ''),
                }
            elif category == 'networking':
                req_data = {
                    'network_type': request.POST.get('net_type', 'Office WiFi & LAN'),
                    'nodes_count': request.POST.get('net_nodes_count', ''),
                    'router_switch': request.POST.get('net_router_switch', ''),
                    'cable_requirement': request.POST.get('net_cable', 'Cat6'),
                }

        if not title:
            if category:
                cat_label = cat_obj.name if cat_obj else category.title()
                title = f"{customer_name} - {cat_label}"
            else:
                title = f"{customer_name} - General Inquiry"

        valid_sources = {c[0] for c in SalesLead.LeadSource.choices}
        lead_source = request.POST.get('lead_source', SalesLead.LeadSource.WALK_IN).strip()
        if lead_source not in valid_sources:
            lead_source = SalesLead.LeadSource.WALK_IN

        valid_ref_types = {c[0] for c in SalesLead.ReferralType.choices}
        referral_type = request.POST.get('referral_type', SalesLead.ReferralType.NONE).strip()
        if referral_type not in valid_ref_types:
            referral_type = SalesLead.ReferralType.NONE

        referred_by_user_id = None
        referral_name = ''
        referral_phone = ''
        if referral_type == SalesLead.ReferralType.STAFF:
            raw_ref_uid = request.POST.get('referred_by_user', '').strip()
            if raw_ref_uid.isdigit():
                referred_by_user_id = int(raw_ref_uid)
        elif referral_type == SalesLead.ReferralType.EXTERNAL:
            referral_name = request.POST.get('referral_name', '').strip()[:150]
            referral_phone = request.POST.get('referral_phone', '').strip()[:20]

        lead = SalesLead.objects.create(
            company=company,
            department=selected_dept,
            title=title,
            category=category,
            client=client,
            customer_name=customer_name,
            customer_phone=customer_phone,
            customer_email=customer_email,
            site_location=site_location,
            stage=stage,
            priority=priority,
            deal_value=deal_value,
            next_follow_up=next_follow_up,
            requirements_data=req_data,
            quotation_number=quotation_number,
            quotation_notes=quotation_notes,
            lead_source=lead_source,
            referral_type=referral_type,
            referred_by_user_id=referred_by_user_id,
            referral_name=referral_name,
            referral_phone=referral_phone,
            created_by=request.user,
            assigned_to=request.user,
        )

        if 'quotation_file' in request.FILES:
            lead.quotation_file = request.FILES['quotation_file']
            lead.save()

        # Process any CCTV camera angle photos uploaded during initial lead creation
        if lead.category == 'cctv':
            angle_files = request.FILES.getlist('camera_angle_photos')
            angle_labels = request.POST.getlist('camera_angle_labels')
            angle_notes = request.POST.getlist('camera_angle_notes')
            for idx, f in enumerate(angle_files):
                try:
                    lbl = angle_labels[idx].strip() if idx < len(angle_labels) and angle_labels[idx].strip() else f"Camera Angle {idx + 1}"
                    nt = angle_notes[idx].strip() if idx < len(angle_notes) else ""
                    f.seek(0)
                    data = f.read()
                    LeadCameraAnglePhoto.objects.create(
                        lead=lead,
                        camera_label=lbl,
                        coverage_notes=nt,
                        image=f,
                        image_name=f.name,
                        image_content_type=getattr(f, 'content_type', 'image/jpeg') or 'image/jpeg',
                        image_data=data,
                        uploaded_by=request.user,
                    )
                except Exception:
                    pass

        LeadActivityLog.objects.create(
            lead=lead,
            user=request.user,
            action_type='created',
            note=f"Lead created in stage '{lead.stage_name}'. {notes}".strip()
        )

        messages.success(request, f"Sales Lead #{lead.lead_code} created successfully.")
        return redirect('crm_lead_detail', lead_id=lead.id)

    pre_client = None
    client_id_param = request.GET.get('client_id', '').strip()
    if client_id_param and client_id_param.isdigit():
        pre_client = Client.objects.filter(workspace=getattr(request, 'current_workspace', None), id=int(client_id_param)).first()

    context = {
        'company': company,
        'categories': categories_qs,
        'categories_json': json.dumps({
            cat.code: {
                'name': cat.name,
                'color': cat.color,
                'fields': cat.fields_schema or []
            }
            for cat in categories_qs
        }),
        'stages': stages_qs,
        'priorities': SalesLead.Priority.choices,
        'lead_source_choices': SalesLead.LeadSource.choices,
        'referral_type_choices': SalesLead.ReferralType.choices,
        'referral_staff_users': User.objects.filter(is_active=True, is_staff=True).order_by('first_name', 'username'),
        'pre_client': pre_client,
    }
    return render(request, 'job_tickets/crm/lead_form.html', context)


@login_required
def crm_lead_detail_view(request, lead_id):
    """
    Executive workspace for a single Sales Lead:
    - Customer & Site info
    - Dynamic Specifications cards
    - Dynamic Visual Stage Stepper
    - External Quotation (Vyapar/Tally) preview, download & WhatsApp dispatch
    - Client Leads History
    - Activity & Follow-up notes log
    """
    if not _staff_check(request):
        return HttpResponseForbidden("Access denied.")

    lead = get_object_or_404(
        SalesLead.objects.select_related('client', 'assigned_to', 'created_by'),
        company=_crm_company(request), id=lead_id
    )

    activities = lead.activity_logs.select_related('user').all()
    # Prioritize user discussion notes over automated date rescheduling lines
    discussion_note = activities.filter(action_type='note').exclude(
        note__startswith='Follow-up date scheduled'
    ).exclude(
        note__startswith='Follow-up date rescheduled'
    ).first()
    latest_note = discussion_note or activities.filter(action_type='note').first() or activities.first()

    other_leads = []
    if lead.client:
        other_leads = SalesLead.objects.filter(
            company=lead.company, department=lead.department, is_deleted=False,
            client=lead.client
        ).exclude(id=lead.id).order_by('-created_at')[:6]
    elif lead.customer_phone:
        other_leads = SalesLead.objects.filter(
            company=lead.company, department=lead.department, is_deleted=False,
            customer_phone=lead.customer_phone
        ).exclude(id=lead.id).order_by('-created_at')[:6]

    lead_dept = lead.department or get_or_create_default_crm_department(lead.company)
    stages_qs = CRMPipelineStage.objects.filter(company=lead.company, department=lead_dept, is_active=True).order_by('display_order', 'id')
    if not stages_qs.exists():
        get_or_create_default_crm_stages(lead.company, department=lead_dept)
        stages_qs = CRMPipelineStage.objects.filter(company=lead.company, department=lead_dept, is_active=True).order_by('display_order', 'id')

    sticky_notes = list(lead.sticky_notes.select_related('created_by').order_by('-is_pinned', '-updated_at', '-id'))
    payments = list(lead.payments.select_related('created_by', 'financial_account').order_by('-payment_date', '-id'))
    financial_accounts = list(FinancialAccount.objects.filter(workspace=lead.company.workspace, is_active=True).order_by('-is_default_cash', '-is_default_bank', 'name'))
    camera_photos = list(lead.camera_photos.select_related('uploaded_by').all()) if lead.category == 'cctv' else []

    # Format requirements_data with schema labels if available
    specs_display = []
    cat_obj = CRMLeadCategory.objects.filter(company=lead.company, department=lead_dept, code=lead.category).first() if lead.category else None
    schema_map = {f['key']: f for f in (cat_obj.fields_schema if cat_obj and cat_obj.fields_schema else [])}

    if lead.requirements_data and isinstance(lead.requirements_data, dict):
        for k, v in lead.requirements_data.items():
            field_meta = schema_map.get(k, {})
            label = field_meta.get('label') or k.replace('_', ' ').title()
            val_type = field_meta.get('type')
            if isinstance(v, bool) or val_type == 'boolean' or v in [True, False, 'true', 'false', '1', '0']:
                bool_val = v in [True, 'true', '1', 1]
                specs_display.append({
                    'label': label,
                    'value': 'Yes' if bool_val else 'No',
                    'is_bool': True,
                    'bool_val': bool_val
                })
            elif v is not None and str(v).strip():
                specs_display.append({
                    'label': label,
                    'value': str(v).strip(),
                    'is_bool': False
                })

    can_edit = lead.can_user_edit(request.user)
    available_transfer_staff = list(User.objects.filter(
        is_staff=True, is_active=True
    ).exclude(id=request.user.id).order_by('first_name', 'username'))

    context = {
        'lead': lead,
        'can_edit': can_edit,
        'available_transfer_staff': available_transfer_staff,
        'activities': activities,
        'latest_note': latest_note,
        'sticky_notes': sticky_notes,
        'payments': payments,
        'financial_accounts': financial_accounts,
        'other_leads': other_leads,
        'stages_list': stages_qs,
        'specs_display': specs_display,
        'camera_photos': camera_photos,
        'today': timezone.localdate(),
    }
    return render(request, 'job_tickets/crm/lead_detail.html', context)


@login_required
def crm_lead_update_view(request, lead_id):
    """
    Edit existing Sales Lead specifications, contact details, deal valuation, and notes.
    """
    if not _staff_check(request):
        return HttpResponseForbidden("Access denied.")

    lead = get_object_or_404(SalesLead, company=_crm_company(request), id=lead_id)
    if not lead.can_user_edit(request.user):
        messages.error(request, "Permission denied. You can only edit leads assigned to you.")
        return redirect('crm_lead_detail', lead_id=lead.id)
    company = lead.company
    lead_dept = lead.department or get_or_create_default_crm_department(company)
    categories_qs = CRMLeadCategory.objects.filter(company=company, department=lead_dept, is_active=True).order_by('display_order', 'id')
    stages_qs = CRMPipelineStage.objects.filter(company=company, department=lead_dept, is_active=True).order_by('display_order', 'id')

    if request.method == 'POST':
        lead.title = request.POST.get('title', lead.title).strip()
        lead.category = request.POST.get('category', lead.category).strip()
        lead.customer_name = request.POST.get('customer_name', lead.customer_name).strip()
        lead.customer_phone = request.POST.get('customer_phone', lead.customer_phone).strip()
        lead.customer_email = request.POST.get('customer_email', lead.customer_email).strip()
        lead.site_location = request.POST.get('site_location', lead.site_location).strip()
        lead.priority = request.POST.get('priority', lead.priority).strip()

        deal_val_str = request.POST.get('deal_value', '').strip()
        if deal_val_str:
            try:
                lead.deal_value = _crm_money(deal_val_str)
            except ValidationError:
                return _crm_error(request, 'Enter a valid deal value with up to two decimal places.', lead)

        follow_up_str = request.POST.get('next_follow_up', '').strip()
        lead.next_follow_up = follow_up_str if follow_up_str else None

        lead.quotation_number = request.POST.get('quotation_number', lead.quotation_number).strip()
        lead.quotation_notes = request.POST.get('quotation_notes', lead.quotation_notes).strip()
        lead.external_invoice_number = request.POST.get('external_invoice_number', lead.external_invoice_number).strip()
        lead.lost_reason = request.POST.get('lost_reason', lead.lost_reason).strip()

        valid_sources = {c[0] for c in SalesLead.LeadSource.choices}
        posted_source = request.POST.get('lead_source', lead.lead_source).strip()
        if posted_source in valid_sources:
            lead.lead_source = posted_source

        valid_ref_types = {c[0] for c in SalesLead.ReferralType.choices}
        posted_ref_type = request.POST.get('referral_type', lead.referral_type).strip()
        if posted_ref_type in valid_ref_types:
            lead.referral_type = posted_ref_type

        if lead.referral_type == SalesLead.ReferralType.STAFF:
            raw_ref_uid = request.POST.get('referred_by_user', '').strip()
            lead.referred_by_user_id = int(raw_ref_uid) if raw_ref_uid.isdigit() else None
            lead.referral_name = ''
            lead.referral_phone = ''
        elif lead.referral_type == SalesLead.ReferralType.EXTERNAL:
            lead.referred_by_user = None
            lead.referral_name = request.POST.get('referral_name', '').strip()[:150]
            lead.referral_phone = request.POST.get('referral_phone', '').strip()[:20]
        else:
            lead.referred_by_user = None
            lead.referral_name = ''
            lead.referral_phone = ''

        # Auto-sync customer details to client directory
        client = lead.client if lead.client_id and lead.client.workspace_id == lead.company.workspace_id else None
        if not client and lead.customer_phone:
            variants = phone_lookup_variants(lead.customer_phone)
            client = Client.objects.filter(workspace=getattr(request, 'current_workspace', None), phone__in=variants).first()
            if client:
                lead.client = client
        if client:
            updated_client_fields = []
            if lead.customer_email and client.email != lead.customer_email:
                client.email = lead.customer_email
                updated_client_fields.append('email')
            if lead.site_location and client.address != lead.site_location:
                client.address = lead.site_location
                updated_client_fields.append('address')
            if lead.customer_name and client.name != lead.customer_name:
                client.name = lead.customer_name
                updated_client_fields.append('name')
            if updated_client_fields:
                updated_client_fields.append('updated_at')
                try:
                    client.save(update_fields=updated_client_fields)
                except Exception:
                    pass

        req_data = dict(lead.requirements_data or {})
        cat_obj = categories_qs.filter(code=lead.category).first() if lead.category else None
        schema_fields = cat_obj.fields_schema if (cat_obj and cat_obj.fields_schema) else []
        bool_keys = {f['key'] for f in schema_fields if f.get('type') == 'boolean'}

        has_dynamic_specs = False
        for post_k, post_v in request.POST.items():
            if post_k.startswith('spec_'):
                has_dynamic_specs = True
                clean_k = post_k[5:]
                if clean_k in bool_keys:
                    req_data[clean_k] = True
                else:
                    req_data[clean_k] = post_v

        if has_dynamic_specs:
            for b_key in bool_keys:
                if f'spec_{b_key}' not in request.POST:
                    req_data[b_key] = False
            if lead.category == 'cctv':
                dome_raw = str(req_data.get('dome_count', '')).strip()
                bullet_raw = str(req_data.get('bullet_count', '')).strip()
                if dome_raw != '' or bullet_raw != '':
                    try:
                        d_cnt = max(0, int(dome_raw or 0))
                    except (TypeError, ValueError):
                        d_cnt = 0
                    try:
                        b_cnt = max(0, int(bullet_raw or 0))
                    except (TypeError, ValueError):
                        b_cnt = 0
                    req_data['camera_count'] = d_cnt + b_cnt
        elif lead.category == 'cctv':
            req_data.update({
                'premises_type': request.POST.get('cctv_premises_type', req_data.get('premises_type', 'Residential')),
                'camera_tech': request.POST.get('cctv_camera_tech', req_data.get('camera_tech', 'HD_Analog')),
                'camera_count': int(request.POST.get('cctv_camera_count', req_data.get('camera_count', 4)) or 4),
                'dome_count': int(request.POST.get('cctv_dome_count', req_data.get('dome_count', 2)) or 0),
                'bullet_count': int(request.POST.get('cctv_bullet_count', req_data.get('bullet_count', 2)) or 0),
                'storage_hdd': request.POST.get('cctv_storage_hdd', req_data.get('storage_hdd', '1TB')),
                'cable_meters': int(request.POST.get('cctv_cable_meters', req_data.get('cable_meters', 90)) or 0),
                'power_type': request.POST.get('cctv_power_type', req_data.get('power_type', 'Centralized SMPS')),
                'rack_needed': request.POST.get('cctv_rack_needed') == '1',
                'monitor_needed': request.POST.get('cctv_monitor_needed') == '1',
                'internet_available': request.POST.get('cctv_internet_available') == '1',
            })
        elif lead.category == 'custom_pc':
            req_data.update({
                'purpose': request.POST.get('pc_purpose', req_data.get('purpose', '')),
                'target_budget': request.POST.get('pc_target_budget', req_data.get('target_budget', '')),
                'processor': request.POST.get('pc_processor', req_data.get('processor', '')),
                'motherboard': request.POST.get('pc_motherboard', req_data.get('motherboard', '')),
                'ram': request.POST.get('pc_ram', req_data.get('ram', '16GB')),
                'storage_primary': request.POST.get('pc_storage_primary', req_data.get('storage_primary', '')),
                'storage_secondary': request.POST.get('pc_storage_secondary', req_data.get('storage_secondary', '')),
                'gpu': request.POST.get('pc_gpu', req_data.get('gpu', '')),
                'cabinet_smps': request.POST.get('pc_cabinet_smps', req_data.get('cabinet_smps', '')),
                'monitor_included': request.POST.get('pc_monitor_included', req_data.get('monitor_included', '')),
            })
        elif lead.category == 'laptop':
            req_data.update({
                'condition': request.POST.get('laptop_condition', req_data.get('condition', 'Refurbished')),
                'purpose': request.POST.get('laptop_purpose', req_data.get('purpose', '')),
                'preferred_brands': request.POST.get('laptop_preferred_brands', req_data.get('preferred_brands', '')),
                'screen_size': request.POST.get('laptop_screen_size', req_data.get('screen_size', '14"')),
                'specs_notes': request.POST.get('laptop_specs_notes', req_data.get('specs_notes', '')),
            })
        lead.requirements_data = req_data

        if 'quotation_file' in request.FILES:
            lead.quotation_file = request.FILES['quotation_file']

        if lead.category == 'cctv':
            angle_files = request.FILES.getlist('camera_angle_photos')
            angle_labels = request.POST.getlist('camera_angle_labels')
            angle_notes = request.POST.getlist('camera_angle_notes')
            for idx, f in enumerate(angle_files):
                try:
                    lbl = angle_labels[idx].strip() if idx < len(angle_labels) and angle_labels[idx].strip() else f"Camera Angle {idx + 1}"
                    nt = angle_notes[idx].strip() if idx < len(angle_notes) else ""
                    f.seek(0)
                    data = f.read()
                    LeadCameraAnglePhoto.objects.create(
                        lead=lead,
                        camera_label=lbl,
                        coverage_notes=nt,
                        image=f,
                        image_name=f.name,
                        image_content_type=getattr(f, 'content_type', 'image/jpeg') or 'image/jpeg',
                        image_data=data,
                        uploaded_by=request.user,
                    )
                except Exception:
                    pass

        lead.save()

        LeadActivityLog.objects.create(
            lead=lead,
            user=request.user,
            action_type='note',
            note="Lead specifications & details updated."
        )

        messages.success(request, f"Lead #{lead.lead_code} updated.")
        return redirect('crm_lead_detail', lead_id=lead.id)

    context = {
        'lead': lead,
        'categories': categories_qs,
        'categories_json': json.dumps({
            cat.code: {
                'name': cat.name,
                'color': cat.color,
                'fields': cat.fields_schema or []
            }
            for cat in categories_qs
        }),
        'stages': stages_qs,
        'priorities': SalesLead.Priority.choices,
        'lead_source_choices': SalesLead.LeadSource.choices,
        'referral_type_choices': SalesLead.ReferralType.choices,
        'referral_staff_users': User.objects.filter(is_active=True, is_staff=True).order_by('first_name', 'username'),
    }
    return render(request, 'job_tickets/crm/lead_form.html', context)


@login_required
@require_POST
def crm_lead_stage_update_api(request, lead_id):
    """
    AJAX endpoint to update lead stage via drag-and-drop or visual stepper.
    """
    if not _staff_check(request):
        return JsonResponse({'error': 'Unauthorized'}, status=403)

    lead = get_object_or_404(SalesLead, company=_crm_company(request), id=lead_id)
    if not lead.can_user_edit(request.user):
        return JsonResponse({
            'ok': False,
            'message': f"Permission denied. This lead is assigned to {lead.assigned_to.get_full_name() or lead.assigned_to.username} (read-only)."
        }, status=403)

    new_stage = request.POST.get('stage', '').strip()

    lead_dept = lead.department or get_or_create_default_crm_department(lead.company)
    valid_stages = {s.code: s.name for s in CRMPipelineStage.objects.filter(company=lead.company, department=lead_dept, is_active=True)}
    if not valid_stages:
        valid_stages = dict(SalesLead.Stage.choices)

    if new_stage not in valid_stages:
        return JsonResponse({'ok': False, 'message': 'Invalid stage'}, status=400)

    reopen_reason = (request.POST.get('reopen_reason') or '').strip()
    was_lost = lead.is_closed_lost
    prev_lost_reason = (lead.lost_reason or '').strip()
    if (lead.is_closed_won or was_lost) and new_stage != lead.stage and not reopen_reason:
        return JsonResponse({
            'ok': False,
            'requires_reopen_reason': True,
            'message': 'Please provide a reason for changing this closed lead to another status.',
        }, status=400)

    stage_changed = lead.stage != new_stage
    old_stage_display = lead.stage_name
    lead.stage = new_stage

    inv_num = request.POST.get('external_invoice_number', '').strip()
    if inv_num:
        lead.external_invoice_number = inv_num

    lost_reason = request.POST.get('lost_reason', '').strip()
    if lost_reason:
        lead.lost_reason = lost_reason
    elif was_lost and new_stage != 'lost':
        lead.lost_reason = ''

    lead.save()

    new_stage_display = lead.stage_name
    log_note = f"Stage changed from '{old_stage_display}' to '{new_stage_display}'."
    if inv_num:
        log_note += f" Invoice #{inv_num} recorded."
    if reopen_reason:
        log_note += f" Reopen Reason: {reopen_reason}."
    if was_lost and prev_lost_reason and new_stage != 'lost':
        log_note += f" (Previous lost reason: {prev_lost_reason})."
    if lost_reason:
        log_note += f" Reason: {lost_reason}."

    LeadActivityLog.objects.create(
        lead=lead,
        user=request.user,
        action_type='stage_change' if stage_changed else 'note',
        note=log_note
    )
    if lead.assigned_to and lead.assigned_to_id != request.user.id:
        create_crm_notification(
            recipient=lead.assigned_to,
            lead=lead,
            actor=request.user,
            event_type=CRMNotification.EventType.STAGE_UPDATED,
            title=f"Stage updated: {lead.customer_name or lead.lead_code}",
            message=log_note,
        )

    return JsonResponse({
        'ok': True,
        'lead_id': lead.id,
        'new_stage': lead.stage,
        'new_stage_display': new_stage_display,
        'message': f"Moved to {new_stage_display}"
    })


@login_required
@require_POST
def crm_lead_transfer_initiate(request, lead_id):
    """
    Staff initiates transfer of their lead to another staff member.
    Status becomes 'pending'. Initiator can cancel at any time before recipient accepts.
    """
    if not _staff_check(request):
        return HttpResponseForbidden("Access denied.")

    lead = get_object_or_404(SalesLead, company=_crm_company(request), id=lead_id)
    if not lead.can_user_edit(request.user):
        messages.error(request, "Permission denied. You can only transfer leads assigned to you.")
        return redirect('crm_lead_detail', lead_id=lead.id)

    target_user_id = (request.POST.get('target_user_id') or request.POST.get('transfer_to_user_id') or '').strip()
    notes = request.POST.get('transfer_notes', '').strip()

    if not target_user_id or not target_user_id.isdigit():
        messages.error(request, "Please select a staff member to transfer this lead to.")
        return redirect('crm_lead_detail', lead_id=lead.id)

    target_user = get_object_or_404(User, id=int(target_user_id))
    if target_user.id == request.user.id:
        messages.error(request, "You cannot transfer a lead to yourself.")
        return redirect('crm_lead_detail', lead_id=lead.id)

    lead.transfer_to = target_user
    lead.transfer_status = 'pending'
    lead.transfer_notes = notes
    lead.transfer_requested_by = request.user
    lead.transfer_requested_at = timezone.now()
    lead.save(update_fields=[
        'transfer_to', 'transfer_status', 'transfer_notes',
        'transfer_requested_by', 'transfer_requested_at', 'updated_at'
    ])

    recipient_name = target_user.get_full_name() or target_user.username
    sender_name = request.user.get_full_name() or request.user.username
    LeadActivityLog.objects.create(
        lead=lead,
        user=request.user,
        action_type='transfer',
        note=f"Transfer request sent to {recipient_name} by {sender_name}. Handover note: {notes or 'No notes provided.'}"
    )
    create_crm_notification(
        recipient=target_user,
        lead=lead,
        actor=request.user,
        event_type=CRMNotification.EventType.TRANSFER_REQUEST,
        title=f"Lead Transfer Request: {lead.customer_name or lead.lead_code}",
        message=f"{sender_name} sent you Lead #{lead.lead_code}. {notes}".strip(),
    )

    messages.success(request, f"Lead transfer request sent to {recipient_name}. You can revoke this transfer at any time until accepted.")
    return redirect('crm_lead_detail', lead_id=lead.id)


@login_required
@require_POST
def crm_lead_transfer_cancel(request, lead_id):
    """
    Initiator (or admin) revokes / cancels a pending lead transfer before recipient accepts it.
    """
    if not _staff_check(request):
        return HttpResponseForbidden("Access denied.")

    lead = get_object_or_404(SalesLead, company=_crm_company(request), id=lead_id)
    if lead.transfer_requested_by_id != request.user.id and not request.user.is_superuser:
        messages.error(request, "Only the initiating staff member or administrator can revoke this transfer.")
        return redirect('crm_lead_detail', lead_id=lead.id)

    if lead.transfer_status != 'pending':
        messages.warning(request, "This lead does not have an active pending transfer.")
        return redirect('crm_lead_detail', lead_id=lead.id)

    target_name = (lead.transfer_to.get_full_name() or lead.transfer_to.username) if lead.transfer_to else 'Staff'
    user_name = request.user.get_full_name() or request.user.username

    lead.transfer_status = ''
    lead.transfer_to = None
    lead.transfer_notes = ''
    lead.transfer_requested_by = None
    lead.transfer_requested_at = None
    lead.save(update_fields=[
        'transfer_status', 'transfer_to', 'transfer_notes',
        'transfer_requested_by', 'transfer_requested_at', 'updated_at'
    ])

    LeadActivityLog.objects.create(
        lead=lead,
        user=request.user,
        action_type='transfer',
        note=f"Transfer request to {target_name} was revoked / cancelled by {user_name}."
    )

    messages.info(request, "Lead transfer request revoked successfully. The lead remains assigned to you.")
    return redirect('crm_lead_detail', lead_id=lead.id)


@login_required
@require_POST
def crm_lead_transfer_accept(request, lead_id):
    """
    Recipient (or admin) accepts the pending lead transfer.
    Ownership (assigned_to) changes to recipient, who now has full management permissions.
    """
    if not _staff_check(request):
        return HttpResponseForbidden("Access denied.")

    lead = get_object_or_404(SalesLead, company=_crm_company(request), id=lead_id)
    if lead.transfer_to_id != request.user.id and not request.user.is_superuser:
        messages.error(request, "You are not the designated recipient for this lead transfer.")
        return redirect('crm_lead_detail', lead_id=lead.id)

    if lead.transfer_status != 'pending':
        messages.warning(request, "This lead does not have a pending transfer awaiting acceptance.")
        return redirect('crm_lead_detail', lead_id=lead.id)

    prev_owner = lead.assigned_to
    prev_name = (prev_owner.get_full_name() or prev_owner.username) if prev_owner else 'Previous Staff'
    new_name = request.user.get_full_name() or request.user.username

    lead.assigned_to = request.user
    lead.transfer_status = ''
    lead.transfer_to = None
    lead.transfer_notes = ''
    lead.transfer_requested_by = None
    lead.transfer_requested_at = None
    lead.save(update_fields=[
        'assigned_to', 'transfer_status', 'transfer_to',
        'transfer_notes', 'transfer_requested_by', 'transfer_requested_at', 'updated_at'
    ])

    LeadActivityLog.objects.create(
        lead=lead,
        user=request.user,
        action_type='transfer',
        note=f"Lead transfer accepted by {new_name}. Ownership successfully transferred from {prev_name}."
    )
    if prev_owner and prev_owner.id != request.user.id:
        create_crm_notification(
            recipient=prev_owner,
            lead=lead,
            actor=request.user,
            event_type=CRMNotification.EventType.TRANSFER_ACCEPTED,
            title=f"Transfer Accepted: {lead.customer_name or lead.lead_code}",
            message=f"{new_name} accepted Lead #{lead.lead_code}.",
        )

    messages.success(request, f"Lead #{lead.lead_code} accepted! You are now the assigned owner.")
    return redirect('crm_lead_detail', lead_id=lead.id)


@login_required
@require_POST
def crm_lead_transfer_decline(request, lead_id):
    """
    Recipient declines a pending lead transfer.
    Lead remains with the original owner.
    """
    if not _staff_check(request):
        return HttpResponseForbidden("Access denied.")

    lead = get_object_or_404(SalesLead, company=_crm_company(request), id=lead_id)
    if lead.transfer_to_id != request.user.id and not request.user.is_superuser:
        messages.error(request, "You are not the designated recipient for this transfer.")
        return redirect('crm_lead_detail', lead_id=lead.id)

    if lead.transfer_status != 'pending':
        messages.warning(request, "This lead does not have a pending transfer.")
        return redirect('crm_lead_detail', lead_id=lead.id)

    decliner_name = request.user.get_full_name() or request.user.username
    reason = request.POST.get('decline_reason', '').strip()

    lead.transfer_status = ''
    lead.transfer_to = None
    lead.transfer_notes = ''
    lead.transfer_requested_by = None
    lead.transfer_requested_at = None
    lead.save(update_fields=[
        'transfer_status', 'transfer_to', 'transfer_notes',
        'transfer_requested_by', 'transfer_requested_at', 'updated_at'
    ])

    LeadActivityLog.objects.create(
        lead=lead,
        user=request.user,
        action_type='transfer',
        note=f"Transfer request declined by {decliner_name}. {f'Reason: {reason}' if reason else ''}"
    )

    messages.info(request, "Lead transfer request declined.")
    return redirect('crm_pipeline')


@login_required
@require_POST
def crm_lead_quotation_upload_view(request, lead_id):
    """
    Upload external quotation PDF or image (e.g. from Vyapar / Tally) and set quoted amount.
    """
    if not _staff_check(request):
        return HttpResponseForbidden("Access denied.")

    lead = get_object_or_404(SalesLead, company=_crm_company(request), id=lead_id)
    if not lead.can_user_edit(request.user):
        messages.error(request, "Permission denied. You can only delete leads assigned to you.")
        return redirect('crm_lead_detail', lead_id=lead.id)
    if not lead.can_user_edit(request.user):
        messages.error(request, "Permission denied. You can only modify quotations for leads assigned to you.")
        return redirect('crm_lead_detail', lead_id=lead.id)

    deal_val_str = request.POST.get('deal_value', '').strip()
    if deal_val_str:
        try:
            lead.deal_value = _crm_money(deal_val_str)
        except ValidationError:
            return _crm_error(request, 'Enter a valid deal value with up to two decimal places.', lead)

    quote_num = request.POST.get('quotation_number', '').strip()
    if quote_num:
        lead.quotation_number = quote_num

    quote_notes = request.POST.get('quotation_notes', '').strip()
    if quote_notes:
        lead.quotation_notes = quote_notes

    if 'quotation_file' in request.FILES:
        lead.quotation_file = request.FILES['quotation_file']
        if lead.stage in ['new', 'requirements']:
            lead.stage = 'quote_sent'

    lead.save()

    LeadActivityLog.objects.create(
        lead=lead,
        user=request.user,
        action_type='quote_uploaded',
        note=f"Quotation updated. Amount: ₹{lead.deal_value:,.2f}. File attached: {'Yes' if lead.quotation_file else 'No'}."
    )

    messages.success(request, "Quotation updated successfully.")
    return redirect('crm_lead_detail', lead_id=lead.id)


@login_required
@require_POST
@transaction.atomic
def crm_lead_payment_add_view(request, lead_id):
    """
    Record an installment / payment received against a Sales Lead.
    Optionally deposits into a Financial Account (Cash Drawer / Bank) and logs an activity entry.
    """
    if not _staff_check(request):
        return HttpResponseForbidden("Access denied.")

    lead = get_object_or_404(SalesLead, company=_crm_company(request), id=lead_id)
    if not lead.can_user_edit(request.user):
        messages.error(request, "Permission denied. You can only delete leads assigned to you.")
        return redirect('crm_lead_detail', lead_id=lead.id)

    amount_str = request.POST.get('amount', '').strip()
    try:
        amount = _crm_money(amount_str)
    except ValidationError:
        return _crm_error(request, 'Enter a valid payment amount with up to two decimal places.', lead)
    if not amount:
        return _crm_error(request, 'Payment amount must be greater than zero.', lead)

    payment_date_str = request.POST.get('payment_date', '').strip()
    payment_date = timezone.localdate()
    if payment_date_str:
        try:
            payment_date = timezone.datetime.strptime(payment_date_str, '%Y-%m-%d').date()
        except ValueError:
            return _crm_error(request, 'Enter a valid payment date.', lead)

    payment_method = request.POST.get('payment_method', LeadPayment.PAYMENT_METHOD_UPI).strip()
    reference_no = request.POST.get('reference_no', '').strip()
    notes = request.POST.get('notes', '').strip()
    receipt_file = request.FILES.get('receipt_file')
    account_id = request.POST.get('financial_account', '').strip()
    auto_advance_stage = request.POST.get('auto_advance_stage', '').strip()

    fin_account = None
    account_txn = None

    if account_id:
        if not account_id.isdecimal() or len(account_id) > 18:
            return _crm_error(request, 'Select a valid account.', lead)
        fin_account = FinancialAccount.objects.filter(
            id=account_id, workspace=lead.company.workspace, is_active=True
        ).first()
        if not fin_account:
            return _crm_error(request, 'Select an active account for this company.', lead)
        try:
            account_txn = fin_account.deposit(
                amount=amount, description=f"CRM Payment - {lead.lead_code} ({lead.customer_name})",
                reference_no=reference_no, transaction_date=payment_date, user=request.user,
            )
            if account_txn is None:
                raise ValueError('Missing deposit')
        except Exception:
            transaction.set_rollback(True)
            return _crm_error(request, 'Deposit failed. No payment was recorded.', lead)

    payment = LeadPayment.objects.create(
        lead=lead,
        amount=amount,
        payment_date=payment_date,
        payment_method=payment_method,
        financial_account=fin_account,
        account_transaction=account_txn,
        reference_no=reference_no,
        notes=notes,
        receipt_file=receipt_file,
        created_by=request.user if request.user.is_authenticated else None,
    )

    # Auto-stage progression: if requested and lead is in early stages
    if auto_advance_stage in ['1', 'true', 'yes'] and lead.stage in ['new', 'requirements', 'quote_sent']:
        lead.stage = 'in_progress'
        lead.save(update_fields=['stage', 'updated_at'])
        LeadActivityLog.objects.create(
            lead=lead,
            user=request.user,
            action_type='stage_change',
            note=f"Stage automatically advanced to In Progress after recording payment of ₹{amount:,.2f}."
        )

    # Log payment event in activity audit trail
    method_display = payment.get_payment_method_display()
    ref_part = f" (Ref: {reference_no})" if reference_no else ""
    acct_part = f" deposited into {fin_account.name}" if fin_account else ""
    LeadActivityLog.objects.create(
        lead=lead,
        user=request.user,
        action_type='payment_received',
        note=f"Payment #{payment.payment_code} of ₹{amount:,.2f} received via {method_display}{ref_part}{acct_part}. Remaining balance: ₹{lead.balance_amount:,.2f}."
    )

    # Auto-clear due/overdue CRM notifications once a Won lead's balance is settled
    if lead.is_closed_won and lead.balance_amount <= Decimal('0.00'):
        CRMNotification.objects.filter(
            lead=lead,
            is_read=False,
            event_type__in=[CRMNotification.EventType.DUE_TODAY, CRMNotification.EventType.OVERDUE],
        ).update(is_read=True, read_at=timezone.now())

    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({
            'status': 'success',
            'message': f"Payment of ₹{amount:,.2f} recorded successfully.",
            'payment_id': payment.id,
            'payment_code': payment.payment_code,
            'total_paid': float(lead.total_paid),
            'balance_amount': float(lead.balance_amount),
            'payment_status': lead.payment_status,
            'payment_progress_pct': lead.payment_progress_pct,
        })

    messages.success(request, f"Payment of ₹{amount:,.2f} recorded successfully.")
    return redirect('crm_lead_detail', lead_id=lead.id)


@login_required
@require_POST
@transaction.atomic
def crm_lead_payment_delete_view(request, payment_id):
    """
    Delete a recorded payment and reverse any associated financial account deposit.
    """
    if not _staff_check(request):
        return HttpResponseForbidden("Access denied.")

    payment = get_object_or_404(
        LeadPayment.objects.select_for_update(),
        lead__company=_crm_company(request), id=payment_id
    )
    lead = payment.lead
    if not lead.can_user_edit(request.user):
        return HttpResponseForbidden('Access denied.')
    amount = payment.amount
    payment_code = payment.payment_code
    if payment.financial_account_id and payment.account_transaction_id:
        acc = get_object_or_404(FinancialAccount.objects.select_for_update(),
                                pk=payment.financial_account_id, workspace=lead.company.workspace)
        acc.current_balance -= amount
        acc.save(update_fields=['current_balance', 'updated_at'])
        payment.account_transaction.delete()

    # Log activity
    LeadActivityLog.objects.create(
        lead=lead,
        user=request.user,
        action_type='payment_deleted',
        note=f"Payment #{payment_code} of ₹{amount:,.2f} was removed by @{request.user.username}."
    )

    payment.delete()

    # Auto-clear due/overdue CRM notifications once a Won lead's balance is settled
    if lead.is_closed_won and lead.balance_amount <= Decimal('0.00'):
        CRMNotification.objects.filter(
            lead=lead,
            is_read=False,
            event_type__in=[CRMNotification.EventType.DUE_TODAY, CRMNotification.EventType.OVERDUE],
        ).update(is_read=True, read_at=timezone.now())

    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({
            'status': 'success',
            'message': f"Payment #{payment_code} deleted successfully.",
            'total_paid': float(lead.total_paid),
            'balance_amount': float(lead.balance_amount),
            'payment_status': lead.payment_status,
            'payment_progress_pct': lead.payment_progress_pct,
        })

    messages.success(request, f"Payment #{payment_code} removed successfully.")
    return redirect('crm_lead_detail', lead_id=lead.id)


@login_required
@require_POST
def crm_lead_add_note_view(request, lead_id):
    """
    Add a follow-up call note or meeting note to the lead's timeline.
    Also allows rescheduling the next follow-up date.
    """
    if not _staff_check(request):
        return HttpResponseForbidden("Access denied.")

    lead = get_object_or_404(SalesLead, company=_crm_company(request), id=lead_id)
    if not lead.can_user_edit(request.user):
        messages.error(request, "Permission denied. You can only record notes for leads assigned to you.")
        return redirect('crm_lead_detail', lead_id=lead.id)
    note_text = request.POST.get('note', '').strip()
    next_follow_up_str = request.POST.get('next_follow_up', '').strip()

    if next_follow_up_str:
        lead.next_follow_up = next_follow_up_str
        lead.save(update_fields=['next_follow_up'])

    if note_text:
        LeadActivityLog.objects.create(
            lead=lead,
            user=request.user,
            action_type='note',
            note=note_text
        )
        notified_ids = {request.user.id}
        if lead.assigned_to and lead.assigned_to_id not in notified_ids:
            create_crm_notification(
                recipient=lead.assigned_to,
                lead=lead,
                actor=request.user,
                event_type=CRMNotification.EventType.LEAD_NOTE,
                title=f"New Note on {lead.customer_name or lead.lead_code}",
                message=note_text[:200],
            )
            notified_ids.add(lead.assigned_to_id)
        if '@' in note_text:
            import re as _re
            mentioned_usernames = set(_re.findall(r'@([A-Za-z0-9_.+-]+)', note_text))
            if mentioned_usernames:
                for m_user in User.objects.filter(username__in=mentioned_usernames, is_active=True):
                    if m_user.id not in notified_ids:
                        create_crm_notification(
                            recipient=m_user,
                            lead=lead,
                            actor=request.user,
                            event_type=CRMNotification.EventType.LEAD_NOTE,
                            title=f"Mentioned in Lead #{lead.lead_code}",
                            message=note_text[:200],
                        )
                        notified_ids.add(m_user.id)
        messages.success(request, "Follow-up note saved successfully.")
    elif next_follow_up_str:
        try:
            formatted_date = lead.next_follow_up.strftime('%d %b %Y')
        except Exception:
            formatted_date = next_follow_up_str
        LeadActivityLog.objects.create(
            lead=lead,
            user=request.user,
            action_type='note',
            note=f"Follow-up date scheduled for {formatted_date}."
        )
        messages.success(request, "Follow-up date updated.")

    return redirect('crm_lead_detail', lead_id=lead.id)


@login_required
@require_POST
def crm_lead_delete_view(request, lead_id):
    """
    Soft-delete a Sales Lead with mandatory deletion reason and activity log tracking.
    """
    if not _staff_check(request) or not user_has_staff_access(request.user, "crm_delete"):
        return HttpResponseForbidden("Access denied. CRM Delete permission required.")

    lead = get_object_or_404(SalesLead, company=_crm_company(request), id=lead_id)
    if not lead.can_user_edit(request.user):
        messages.error(request, "Permission denied. You can only delete leads assigned to you.")
        return redirect('crm_lead_detail', lead_id=lead.id)
    preset = request.POST.get('reason_preset', '').strip()
    notes = request.POST.get('deletion_reason', '').strip()

    if preset and preset != 'Other Reason':
        reason = f"{preset} - {notes}" if notes else preset
    else:
        reason = notes or "Archived by staff"

    code = lead.lead_code
    lead.is_deleted = True
    lead.deleted_at = timezone.now()
    lead.deleted_by = request.user
    lead.deletion_reason = reason
    lead.save(update_fields=['is_deleted', 'deleted_at', 'deleted_by', 'deletion_reason'])

    LeadActivityLog.objects.create(
        lead=lead,
        user=request.user,
        action_type='deleted',
        note=f"Lead moved to Deleted Archive by {request.user.get_full_name() or request.user.username}. Reason: {reason}"
    )

    messages.success(request, f"Sales Lead #{code} has been moved to Deleted Archive.")
    return redirect('crm_pipeline')


@login_required
@require_POST
def crm_lead_restore_view(request, lead_id):
    """
    Restore a soft-deleted lead back to active pipeline.
    """
    if not _staff_check(request) or not user_has_staff_access(request.user, "crm_delete"):
        return HttpResponseForbidden("Access denied. CRM Delete permission required.")

    lead = get_object_or_404(SalesLead, company=_crm_company(request), id=lead_id)
    if not lead.can_user_edit(request.user):
        messages.error(request, "Permission denied. You can only delete leads assigned to you.")
        return redirect('crm_lead_detail', lead_id=lead.id)
    code = lead.lead_code
    lead.is_deleted = False
    lead.deleted_at = None
    lead.deleted_by = None
    lead.deletion_reason = ''
    lead.save(update_fields=['is_deleted', 'deleted_at', 'deleted_by', 'deletion_reason'])

    LeadActivityLog.objects.create(
        lead=lead,
        user=request.user,
        action_type='restored',
        note=f"Lead restored to active pipeline by {request.user.get_full_name() or request.user.username}."
    )

    messages.success(request, f"Sales Lead #{code} has been successfully restored to the active pipeline.")
    return redirect('crm_lead_detail', lead_id=lead.id)


@login_required
@require_POST
def crm_lead_permanent_delete_view(request, lead_id):
    """
    Permanently delete a lead from database (Admin only).
    """
    if not request.user.is_superuser:
        return HttpResponseForbidden("Only administrators can permanently purge deleted leads.")

    lead = get_object_or_404(SalesLead, company=_crm_company(request), id=lead_id, is_deleted=True)
    code = lead.lead_code
    lead.delete()
    messages.success(request, f"Sales Lead #{code} permanently removed from database.")
    return redirect('crm_settings')


# ══════════════════════════════════════════════════════════════
# ── Category Management & Pipeline Status Management Views ──
# ══════════════════════════════════════════════════════════════

@login_required
def crm_settings_view(request):
    """
    Executive CRM Configuration Center (Department-scoped):
    - Tab 1: Product Categories Management
    - Tab 2: Sales Pipeline Stages Management
    - Tab 3: Departments Management (Superuser)
    """
    if not _staff_check(request):
        return HttpResponseForbidden("Access denied. Staff privilege required.")

    company = _crm_company(request)
    selected_dept, user_departments, is_dept_leader = _resolve_crm_department(request, company)
    leader_depts = [d for d in user_departments if user_is_crm_dept_leader(request.user, d)]
    if not leader_depts and not request.user.is_superuser:
        return HttpResponseForbidden("Access denied. Department Leader permission required.")

    if not is_dept_leader and leader_depts:
        selected_dept = leader_depts[0]
        request.session['crm_active_dept_id'] = selected_dept.id
        is_dept_leader = True

    get_or_create_default_crm_categories(company, department=selected_dept)
    get_or_create_default_crm_stages(company, department=selected_dept)

    active_tab = request.GET.get('tab', 'categories').strip()
    if not request.user.is_superuser and active_tab in ('categories', 'departments', ''):
        active_tab = 'stages'

    if request.user.is_superuser:
        categories = list(
            CRMLeadCategory.objects.filter(company=company, department__isnull=False)
            .select_related('department')
            .order_by('department__display_order', 'display_order', 'id')
        )
        deleted_leads = list(
            SalesLead.objects.filter(company=company, is_deleted=True)
            .select_related('deleted_by', 'client', 'department')
            .order_by('-deleted_at', '-id')
        )
    else:
        categories = list(
            CRMLeadCategory.objects.filter(company=company, department__in=leader_depts)
            .select_related('department')
            .order_by('department__display_order', 'display_order', 'id')
        )
        deleted_leads = list(
            SalesLead.objects.filter(company=company, department__in=leader_depts, is_deleted=True)
            .select_related('deleted_by', 'client', 'department')
            .order_by('-deleted_at', '-id')
        )

    stages = list(CRMPipelineStage.objects.filter(company=company, department=selected_dept).order_by('display_order', 'id'))

    for cat in categories:
        cat.lead_count = SalesLead.objects.filter(company=company, department=cat.department, category=cat.code, is_deleted=False).count()

    for stg in stages:
        stg.lead_count = SalesLead.objects.filter(company=company, department=selected_dept, stage=stg.code, is_deleted=False).count()

    departments_list = []
    if request.user.is_superuser:
        all_depts = CRMDepartment.objects.filter(company=company).prefetch_related('memberships__user').order_by('display_order', 'id')
        for d in all_depts:
            memberships = list(d.memberships.all())
            d.member_count = len(memberships)
            d.leader_names = [m.user.get_full_name() or m.user.username for m in memberships if m.role == CRMDepartmentMember.ROLE_LEADER]
            d.stage_count = CRMPipelineStage.objects.filter(company=company, department=d, is_active=True).count()
            dept_cats = list(CRMLeadCategory.objects.filter(company=company, department=d, is_active=True).order_by('display_order', 'id'))
            d.category_count = len(dept_cats)
            d.category_codes_csv = ','.join(c.code for c in dept_cats)
            d.category_names = [c.name for c in dept_cats]
            d.lead_count = SalesLead.objects.filter(company=company, department=d, is_deleted=False).count()
            departments_list.append(d)

    context = {
        'company': company,
        'active_tab': active_tab,
        'selected_dept': selected_dept,
        'leader_departments': leader_depts if not request.user.is_superuser else user_departments,
        'departments_list': departments_list,
        'builtin_category_templates': get_builtin_crm_category_templates(),
        'categories': categories,
        'categories_fields_json': json.dumps({cat.id: cat.fields_schema or [] for cat in categories}),
        'stages': stages,
        'deleted_leads': deleted_leads,
    }
    return render(request, 'job_tickets/crm/settings.html', context)


@login_required
@require_POST
def crm_category_fields_save_api(request, category_id):
    """Save custom specification fields schema for a CRM category (Superuser only)."""
    if not request.user.is_authenticated or not request.user.is_superuser:
        return JsonResponse({'error': 'Superuser permission required'}, status=403)

    cat = get_object_or_404(CRMLeadCategory, company=_crm_company(request), id=category_id)

    try:
        data = json.loads(request.body.decode('utf-8'))
        fields_schema = data.get('fields_schema', [])
        cleaned_schema = []
        for f in fields_schema:
            if isinstance(f, dict) and f.get('label') and f.get('key'):
                clean_type = f.get('type', 'text')
                if clean_type not in ['select', 'boolean', 'number', 'text']:
                    clean_type = 'text'
                opts = []
                if clean_type == 'select':
                    raw_opts = f.get('options', [])
                    if isinstance(raw_opts, str):
                        opts = [o.strip() for o in raw_opts.split(',') if o.strip()]
                    elif isinstance(raw_opts, list):
                        opts = [str(o).strip() for o in raw_opts if str(o).strip()]

                cleaned_schema.append({
                    'label': str(f.get('label')).strip(),
                    'key': slugify(str(f.get('key')).strip()).replace('-', '_'),
                    'type': clean_type,
                    'options': opts,
                    'default': f.get('default', '')
                })
        cat.fields_schema = cleaned_schema
        cat.save(update_fields=['fields_schema'])
        return JsonResponse({'ok': True, 'fields_count': len(cleaned_schema), 'fields_schema': cleaned_schema})
    except Exception as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)


@login_required
@require_POST
def crm_category_save_view(request):
    """Create or update a CRM Product / Service Category (Superuser only)."""
    if not request.user.is_authenticated or not request.user.is_superuser:
        return HttpResponseForbidden("Access denied. Superuser privilege required.")

    company = _crm_company(request)
    selected_dept, _, _ = _resolve_crm_department(request, company)

    category_id = request.POST.get('category_id', '').strip()
    name = request.POST.get('name', '').strip()
    code = request.POST.get('code', '').strip().lower().replace(' ', '_')
    color = request.POST.get('color', '#2563eb').strip()
    order_val = request.POST.get('display_order', '0').strip()
    is_active = request.POST.get('is_active') == '1'

    if not name:
        messages.error(request, "Category name is required.")
        return redirect(f'/staff/crm/settings/?tab=categories&dept={selected_dept.id}')

    try:
        order = int(order_val)
    except Exception:
        order = 0

    if not code:
        code = slugify(name).replace('-', '_')

    if category_id and category_id.isdigit():
        cat = get_object_or_404(CRMLeadCategory, id=int(category_id), company=company)
        if not user_is_crm_dept_leader(request.user, cat.department):
            return HttpResponseForbidden("Access denied.")
        cat.name = name
        cat.color = color
        cat.display_order = order
        cat.is_active = is_active
        cat.save()
        messages.success(request, f"Category '{name}' updated successfully.")
    else:
        target_dept = selected_dept
        auto_create_dept = request.POST.get('auto_create_dept') == '1'
        if auto_create_dept and request.user.is_superuser:
            dept_base_code = code or slugify(name).replace('-', '_') or 'dept'
            dept_code = dept_base_code
            d_counter = 1
            while CRMDepartment.objects.filter(company=company, code=dept_code).exists():
                dept_code = f"{dept_base_code}_{d_counter}"
                d_counter += 1
            target_dept = CRMDepartment.objects.create(
                company=company,
                name=name,
                code=dept_code,
                color=color,
                display_order=order,
                is_active=is_active,
            )
            get_or_create_default_crm_stages(company, department=target_dept)

        base_code = code
        counter = 1
        while CRMLeadCategory.objects.filter(company=company, department=target_dept, code=code).exists():
            code = f"{base_code}_{counter}"
            counter += 1

        tpl_match = next((t for t in get_builtin_crm_category_templates() if t['code'] == code or t['name'].lower() == name.lower()), None)
        CRMLeadCategory.objects.create(
            company=company,
            department=target_dept,
            name=name,
            code=code,
            color=color,
            display_order=order,
            is_active=is_active,
            fields_schema=tpl_match['fields_schema'] if tpl_match else [],
        )
        messages.success(request, f"Category '{name}' created successfully.")

    return redirect(f'/staff/crm/settings/?tab=categories&dept={selected_dept.id}')


@login_required
@require_POST
def crm_category_delete_view(request, category_id):
    """Delete a category if unused, or deactivate it if leads exist (Superuser only)."""
    if not request.user.is_authenticated or not request.user.is_superuser:
        return HttpResponseForbidden("Access denied. Superuser privilege required.")

    company = _crm_company(request)
    cat = get_object_or_404(CRMLeadCategory, id=category_id, company=company)

    lead_count = SalesLead.objects.filter(company=company, department=cat.department, category=cat.code).count()
    if lead_count > 0:
        cat.is_active = False
        cat.save()
        messages.warning(request, f"Category '{cat.name}' has {lead_count} existing leads. It has been deactivated to preserve records.")
    else:
        cat.delete()
        messages.success(request, f"Category '{cat.name}' deleted successfully.")

    dept_q = f"&dept={cat.department_id}" if cat.department_id else ""
    return redirect(f'/staff/crm/settings/?tab=categories{dept_q}')


@login_required
@require_POST
def crm_stage_save_view(request):
    """Create or update a CRM Pipeline Stage."""
    if not _staff_check(request):
        return HttpResponseForbidden("Access denied.")

    company = _crm_company(request)
    selected_dept, _, is_leader = _resolve_crm_department(request, company)
    explicit_dept = (request.POST.get('dept') or '').strip()
    if explicit_dept.isdigit() and int(explicit_dept) != selected_dept.id:
        return HttpResponseForbidden("Access denied. You do not belong to this department.")
    if not is_leader:
        return HttpResponseForbidden("Access denied. Department Leader permission required.")

    stage_id = request.POST.get('stage_id', '').strip()
    name = request.POST.get('name', '').strip()
    code = request.POST.get('code', '').strip().lower().replace(' ', '_')
    color = request.POST.get('color', '#0284c7').strip()
    order_val = request.POST.get('display_order', '0').strip()
    stage_type = request.POST.get('stage_type', 'standard').strip()
    is_active = request.POST.get('is_active') == '1'

    if not name:
        messages.error(request, "Stage name is required.")
        return redirect(f'/staff/crm/settings/?tab=stages&dept={selected_dept.id}')

    try:
        order = int(order_val)
    except Exception:
        order = 0

    if not code:
        code = slugify(name).replace('-', '_')

    is_won = (stage_type == 'won')
    is_lost = (stage_type == 'lost')

    if stage_id and stage_id.isdigit():
        stg = get_object_or_404(CRMPipelineStage, id=int(stage_id), company=company)
        if not user_is_crm_dept_leader(request.user, stg.department):
            return HttpResponseForbidden("Access denied.")
        lead_count = SalesLead.objects.filter(company=company, department=stg.department, stage=stg.code).count()
        if lead_count > 0:
            messages.error(request, f"Stage '{stg.name}' cannot be edited because it is currently assigned to {lead_count} lead(s). Modifying stages in use is locked.")
            return redirect(f'/staff/crm/settings/?tab=stages&dept={selected_dept.id}')

        if stg.is_won_stage or stg.is_lost_stage:
            is_won = stg.is_won_stage
            is_lost = stg.is_lost_stage
            is_active = True

        stg.name = name
        stg.color = color
        stg.display_order = order
        stg.is_won_stage = is_won
        stg.is_lost_stage = is_lost
        stg.is_active = is_active
        stg.save()
        messages.success(request, f"Pipeline Stage '{name}' updated successfully.")
    else:
        base_code = code
        counter = 1
        while CRMPipelineStage.objects.filter(company=company, department=selected_dept, code=code).exists():
            code = f"{base_code}_{counter}"
            counter += 1

        CRMPipelineStage.objects.create(
            company=company,
            department=selected_dept,
            name=name,
            code=code,
            color=color,
            display_order=order,
            is_won_stage=is_won,
            is_lost_stage=is_lost,
            is_active=is_active,
        )
        messages.success(request, f"Pipeline Stage '{name}' created successfully.")

    return redirect(f'/staff/crm/settings/?tab=stages&dept={selected_dept.id}')


@login_required
@require_POST
def crm_stage_delete_view(request, stage_id):
    """Delete a pipeline stage if unused, or deactivate it if leads exist."""
    if not _staff_check(request):
        return HttpResponseForbidden("Access denied.")

    company = _crm_company(request)
    stg = get_object_or_404(CRMPipelineStage, id=stage_id, company=company)
    if not user_is_crm_dept_leader(request.user, stg.department):
        return HttpResponseForbidden("Access denied. Department Leader permission required.")

    dept_q = f"&dept={stg.department_id}" if stg.department_id else ""
    if stg.is_won_stage or stg.is_lost_stage:
        messages.error(request, f"Stage '{stg.name}' is a permanent deal closure status and cannot be deleted.")
        return redirect(f'/staff/crm/settings/?tab=stages{dept_q}')

    lead_count = SalesLead.objects.filter(company=company, department=stg.department, stage=stg.code).count()
    if lead_count > 0:
        messages.error(request, f"Stage '{stg.name}' cannot be deleted because it is currently assigned to {lead_count} lead(s). Please move or reassign those leads before deleting this stage.")
    else:
        stg.delete()
        messages.success(request, f"Stage '{stg.name}' deleted successfully.")

    return redirect(f'/staff/crm/settings/?tab=stages{dept_q}')


@login_required
def crm_stage_reorder_view(request, stage_id, direction):
    """Re-order a stage up or down in the sales pipeline sequence."""
    if not _staff_check(request):
        return HttpResponseForbidden("Access denied.")

    company = _crm_company(request)
    stg = get_object_or_404(CRMPipelineStage, id=stage_id, company=company)
    if not user_is_crm_dept_leader(request.user, stg.department):
        return HttpResponseForbidden("Access denied.")

    stages = list(CRMPipelineStage.objects.filter(company=company, department=stg.department).order_by('display_order', 'id'))

    idx = None
    for i, s in enumerate(stages):
        if s.id == stg.id:
            idx = i
            break

    if idx is not None:
        if direction == 'up' and idx > 0:
            swap_stg = stages[idx - 1]
            stg.display_order, swap_stg.display_order = swap_stg.display_order, stg.display_order
            if stg.display_order == swap_stg.display_order:
                stg.display_order = idx - 1
                swap_stg.display_order = idx
            stg.save()
            swap_stg.save()
        elif direction == 'down' and idx < len(stages) - 1:
            swap_stg = stages[idx + 1]
            stg.display_order, swap_stg.display_order = swap_stg.display_order, stg.display_order
            if stg.display_order == swap_stg.display_order:
                stg.display_order = idx + 1
                swap_stg.display_order = idx
            stg.save()
            swap_stg.save()

    dept_q = f"&dept={stg.department_id}" if stg.department_id else ""
    return redirect(f'/staff/crm/settings/?tab=stages{dept_q}')


@login_required
@require_POST
def crm_department_save_view(request):
    """Create or update a CRM Department (Superuser only) and seed default stages."""
    if not request.user.is_authenticated or not request.user.is_superuser:
        return HttpResponseForbidden("Access denied. Superuser privilege required.")

    company = _crm_company(request)
    dept_id = request.POST.get('department_id', '').strip()
    name = request.POST.get('name', '').strip()
    color = request.POST.get('color', '#2563eb').strip() or '#2563eb'
    order_val = request.POST.get('display_order', '0').strip()
    is_active = request.POST.get('is_active', '1') == '1'

    if not name:
        messages.error(request, "Department name is required.")
        return redirect('/staff/crm/settings/?tab=departments')

    try:
        order = int(order_val)
    except Exception:
        order = 0

    selected_template = request.POST.get('category_template', '').strip()
    custom_cat_name = request.POST.get('custom_category', '').strip()
    if selected_template == '__custom__':
        selected_templates = []
        custom_cat_names = [custom_cat_name] if custom_cat_name else []
    elif selected_template:
        selected_templates = [selected_template]
        custom_cat_names = []
    else:
        selected_templates = []
        custom_cat_names = [custom_cat_name] if custom_cat_name else []

    if dept_id and dept_id.isdigit():
        dept = get_object_or_404(CRMDepartment, id=int(dept_id), company=company)
        dept.name = name
        dept.color = color
        dept.display_order = order
        dept.is_active = is_active
        dept.save()
        if selected_templates or custom_cat_names:
            created_cats = seed_department_categories(
                company, dept, selected_codes=selected_templates, custom_names=custom_cat_names
            )
            keep_ids = {c.id for c in created_cats[:1]}
            for cat in CRMLeadCategory.objects.filter(company=company, department=dept).exclude(id__in=keep_ids):
                has_leads = SalesLead.objects.filter(
                    company=company, department=dept, category=cat.code, is_deleted=False
                ).exists()
                if has_leads:
                    if cat.is_active:
                        cat.is_active = False
                        cat.save(update_fields=['is_active'])
                else:
                    cat.delete()
        messages.success(request, f"Department '{name}' updated successfully.")
    else:
        base_code = slugify(name).replace('-', '_') or 'dept'
        code = base_code
        counter = 1
        while CRMDepartment.objects.filter(company=company, code=code).exists():
            code = f"{base_code}_{counter}"
            counter += 1
        dept = CRMDepartment.objects.create(
            company=company,
            name=name,
            code=code,
            color=color,
            display_order=order,
            is_active=is_active,
        )
        get_or_create_default_crm_stages(company, department=dept)
        if selected_templates or custom_cat_names:
            seed_department_categories(company, dept, selected_codes=selected_templates, custom_names=custom_cat_names)
        else:
            get_or_create_default_crm_categories(company, department=dept)
        messages.success(request, f"Department '{name}' created with default Kanban stages.")

    return redirect('/staff/crm/settings/?tab=departments')


@login_required
@require_POST
def crm_department_delete_view(request, dept_id):
    """Delete an unused CRM Department or deactivate it if it has leads."""
    if not request.user.is_authenticated or not request.user.is_superuser:
        return HttpResponseForbidden("Access denied.")

    company = _crm_company(request)
    dept = get_object_or_404(CRMDepartment, id=dept_id, company=company)
    other_active = CRMDepartment.objects.filter(company=company, is_active=True).exclude(id=dept.id).order_by('display_order', 'id')
    if not other_active.exists():
        messages.error(request, "At least one active CRM department is required.")
        return redirect('/staff/crm/settings/?tab=departments')

    was_default = dept.is_default
    lead_count = SalesLead.objects.filter(company=company, department=dept).count()
    if lead_count > 0:
        dept.is_active = False
        dept.is_default = False
        dept.save(update_fields=['is_active', 'is_default'])
        messages.warning(request, f"Department '{dept.name}' has {lead_count} lead(s), so it was deactivated instead of deleted.")
    else:
        dept_name = dept.name
        dept.delete()
        messages.success(request, f"Department '{dept_name}' deleted.")

    if was_default:
        replacement = other_active.first()
        if replacement:
            replacement.is_default = True
            replacement.save(update_fields=['is_default'])
    return redirect('/staff/crm/settings/?tab=departments')


# ══════════════════════════════════════════════════════════════
# ── Windows Sticky Notes API Endpoints ──
# ══════════════════════════════════════════════════════════════

@login_required
@require_POST
def crm_lead_sticky_note_save_api(request, lead_id):
    """Create or update a Windows-style Sticky Note for a Sales Lead."""
    if not _staff_check(request):
        return JsonResponse({'error': 'Unauthorized'}, status=403)

    lead = get_object_or_404(SalesLead, company=_crm_company(request), id=lead_id)
    if not lead.can_user_edit(request.user):
        return JsonResponse({'status': 'error', 'message': 'Permission denied. You can only modify notes on leads assigned to you.'}, status=403)

    try:
        if request.content_type == 'application/json':
            payload = json.loads(request.body.decode('utf-8') or '{}')
        else:
            payload = request.POST.dict()
            if 'checklist_data' in payload and isinstance(payload['checklist_data'], str):
                try:
                    payload['checklist_data'] = json.loads(payload['checklist_data'])
                except Exception:
                    payload['checklist_data'] = []
    except Exception as e:
        return JsonResponse({'error': f'Invalid request data: {e}'}, status=400)

    note_id = payload.get('note_id')
    color = str(payload.get('color', 'yellow')).strip().lower()
    if color not in dict(LeadStickyNote.COLOR_CHOICES):
        color = 'yellow'

    content = payload.get('content', '').strip()
    checklist = payload.get('checklist_data', [])
    if not isinstance(checklist, list):
        checklist = []

    cleaned_checklist = []
    for item in checklist:
        if isinstance(item, dict):
            text = str(item.get('text', '')).strip()
            if text:
                cleaned_checklist.append({
                    'text': text,
                    'done': bool(item.get('done', False)),
                })

    is_pinned = bool(payload.get('is_pinned', False))

    if note_id and str(note_id).isdigit():
        note = get_object_or_404(LeadStickyNote, id=int(note_id), lead=lead)
        note.color = color
        note.content = content
        note.checklist_data = cleaned_checklist
        note.is_pinned = is_pinned
        note.save()
    else:
        note = LeadStickyNote.objects.create(
            lead=lead,
            created_by=request.user,
            color=color,
            content=content,
            checklist_data=cleaned_checklist,
            is_pinned=is_pinned,
        )

    return JsonResponse({
        'success': True,
        'note': {
            'id': note.id,
            'color': note.color,
            'content': note.content,
            'checklist_data': note.checklist_data,
            'is_pinned': note.is_pinned,
            'updated_at': note.updated_at.strftime('%d %b %Y, %I:%M %p'),
            'author': note.created_by.get_full_name() or note.created_by.username if note.created_by else 'Staff',
        }
    })


@login_required
@require_POST
def crm_lead_sticky_note_delete_api(request, note_id):
    """Delete a sticky note."""
    if not _staff_check(request):
        return JsonResponse({'error': 'Unauthorized'}, status=403)

    note = get_object_or_404(LeadStickyNote, lead__company=_crm_company(request), id=note_id)
    note.delete()
    return JsonResponse({'success': True})


@login_required
@require_POST
def crm_lead_sticky_note_toggle_pin_api(request, note_id):
    """Toggle sticky note pin status."""
    if not _staff_check(request):
        return JsonResponse({'error': 'Unauthorized'}, status=403)

    note = get_object_or_404(LeadStickyNote, lead__company=_crm_company(request), id=note_id)
    note.is_pinned = not note.is_pinned
    note.save(update_fields=['is_pinned', 'updated_at'])
    return JsonResponse({'success': True, 'is_pinned': note.is_pinned})


@login_required
@require_POST
def crm_lead_camera_photo_upload_api(request, lead_id):
    """
    AJAX endpoint to upload one or multiple camera angle photos for a CCTV lead.
    Restricted strictly to CCTV category leads (lead.category == 'cctv').
    Supports:
    - Batch upload: multiple files via `image_files` list, along with `camera_labels` and `coverage_notes` lists.
    - Single file: `image_file` or `image_files[0]` with `camera_label` and `coverage_notes`.
    """
    if not _staff_check(request):
        return JsonResponse({'success': False, 'error': 'Unauthorized'}, status=403)

    lead = get_object_or_404(SalesLead, company=_crm_company(request), id=lead_id)
    if not lead.can_user_edit(request.user):
        return JsonResponse({'success': False, 'error': 'Permission denied. You can only upload photos for leads assigned to you.'}, status=403)

    if lead.category != 'cctv':
        return JsonResponse({
            'success': False,
            'error': 'Camera angle photos are strictly for CCTV & Security leads.'
        }, status=400)

    # Collect files from multipart form
    uploaded_files = request.FILES.getlist('image_files')
    if not uploaded_files and 'image_file' in request.FILES:
        uploaded_files = [request.FILES['image_file']]

    if not uploaded_files:
        return JsonResponse({'success': False, 'error': 'Please select at least one image file to upload.'}, status=400)

    # Collect labels and coverage notes
    labels = request.POST.getlist('camera_labels')
    notes = request.POST.getlist('coverage_notes')

    single_label = request.POST.get('camera_label', '').strip()
    single_note = request.POST.get('coverage_notes', '').strip()

    created_photos = []
    labels_summary = []

    try:
        current_count = lead.camera_photos.count()
        for idx, f in enumerate(uploaded_files):
            # Determine label
            label = ''
            if idx < len(labels) and labels[idx].strip():
                label = labels[idx].strip()
            elif single_label and len(uploaded_files) == 1:
                label = single_label
            else:
                label = f"Camera {current_count + idx + 1}"

            # Determine notes
            note = ''
            if idx < len(notes):
                note = notes[idx].strip()
            elif single_note and len(uploaded_files) == 1:
                note = single_note

            f.seek(0)
            image_bytes = f.read()

            photo = LeadCameraAnglePhoto.objects.create(
                lead=lead,
                camera_label=label,
                coverage_notes=note,
                image=f,
                image_name=f.name,
                image_content_type=getattr(f, 'content_type', 'image/jpeg') or 'image/jpeg',
                image_data=image_bytes,
                uploaded_by=request.user,
            )

            uploader_name = (
                photo.uploaded_by.get_full_name() or photo.uploaded_by.username
                if photo.uploaded_by else 'Staff'
            )

            created_photos.append({
                'id': photo.id,
                'camera_label': photo.camera_label,
                'coverage_notes': photo.coverage_notes,
                'photo_url': photo.photo_url,
                'image_name': photo.image_name,
                'uploaded_by': uploader_name,
                'created_at': photo.created_at.strftime('%d %b %Y, %I:%M %p'),
            })
            labels_summary.append(label)

        # Activity log summary
        if len(created_photos) == 1:
            log_note = f"Added CCTV camera angle photo: {labels_summary[0]}."
        else:
            names_str = ", ".join(labels_summary[:5])
            if len(labels_summary) > 5:
                names_str += f" and {len(labels_summary) - 5} more"
            log_note = f"Added {len(created_photos)} CCTV camera angle photos: {names_str}."

        LeadActivityLog.objects.create(
            lead=lead,
            user=request.user,
            action_type='camera_photo_added',
            note=log_note
        )

        return JsonResponse({
            'success': True,
            'message': f"Successfully uploaded {len(created_photos)} camera angle photo(s).",
            'photo': created_photos[0] if created_photos else None,
            'photos': created_photos,
            'count': len(created_photos),
            'total_count': lead.camera_photos.count(),
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_POST
def crm_lead_camera_photo_delete_api(request, lead_id, photo_id):
    """
    AJAX endpoint to delete a camera angle photo from a CCTV lead.
    """
    if not _staff_check(request):
        return JsonResponse({'success': False, 'error': 'Unauthorized'}, status=403)

    lead = get_object_or_404(SalesLead, company=_crm_company(request), id=lead_id)
    if not lead.can_user_edit(request.user):
        return JsonResponse({'success': False, 'error': 'Permission denied. You can only delete photos for leads assigned to you.'}, status=403)
    photo = get_object_or_404(LeadCameraAnglePhoto, id=photo_id, lead=lead)

    photo_label = photo.camera_label
    photo.delete()

    LeadActivityLog.objects.create(
        lead=lead,
        user=request.user,
        action_type='camera_photo_deleted',
        note=f"Deleted CCTV camera angle photo: {photo_label}."
    )

    return JsonResponse({
        'success': True,
        'message': f"Camera angle photo '{photo_label}' deleted successfully."
    })


@login_required
def crm_lead_camera_photo_file(request, lead_id, photo_id):
    """
    Stream camera angle photo image file or binary data.
    """
    if not _staff_check(request):
        return HttpResponseForbidden("Access denied.")

    lead = get_object_or_404(SalesLead, company=_crm_company(request), id=lead_id)
    photo = get_object_or_404(LeadCameraAnglePhoto, id=photo_id, lead=lead)

    if photo.image_data:
        response = HttpResponse(photo.image_data, content_type=photo.image_content_type or 'image/jpeg')
        response['Content-Disposition'] = f'inline; filename="{photo.image_name or f"camera-photo-{photo.id}.jpg"}"'
        return response

    if photo.image:
        try:
            with photo.image.open('rb') as f:
                content = f.read()
            response = HttpResponse(
                content,
                content_type=photo.image_content_type or mimetypes.guess_type(photo.image.name)[0] or 'image/jpeg'
            )
            response['Content-Disposition'] = f'inline; filename="{photo.image_name or f"camera-photo-{photo.id}.jpg"}"'
            return response
        except Exception:
            pass

    return HttpResponse(status=404)


@login_required
def crm_notifications_api(request):
    """
    Return Sales CRM notifications & unread count for the logged-in user,
    lazily syncing today's Due Today & Overdue alerts (once per lead per day).
    """
    if not _staff_check(request):
        return JsonResponse({'ok': False, 'error': 'Unauthorized'}, status=403)

    workspace = getattr(request, 'current_workspace', None)
    company = CompanyProfile.get_profile(workspace=workspace)
    sync_due_and_overdue_notifications_for_user(request.user, company=company)

    base_qs = CRMNotification.objects.filter(recipient=request.user)
    unread_count = base_qs.filter(is_read=False).count()
    items = list(base_qs.select_related('lead', 'actor')[:25])

    from django.utils.timesince import timesince
    now = timezone.now()
    serialized = []
    for n in items:
        serialized.append({
            'id': n.id,
            'event_type': n.event_type,
            'event_label': n.get_event_type_display(),
            'title': n.title,
            'message': n.message,
            'action_url': n.action_url or '/staff/crm/pipeline/',
            'is_read': n.is_read,
            'lead_id': n.lead_id,
            'lead_code': n.lead.lead_code if n.lead else '',
            'created_at': n.created_at.isoformat(),
            'time_ago': f"{timesince(n.created_at, now)} ago",
        })

    return JsonResponse({
        'ok': True,
        'unread_count': unread_count,
        'notifications': serialized,
    })


@login_required
@require_POST
def crm_notifications_mark_read_api(request):
    """
    Mark one or all Sales CRM notifications as read for the logged-in user.
    """
    if not _staff_check(request):
        return JsonResponse({'ok': False, 'error': 'Unauthorized'}, status=403)

    payload = {}
    if request.content_type and 'application/json' in request.content_type:
        try:
            payload = json.loads(request.body.decode('utf-8') or '{}')
        except Exception:
            payload = {}

    notif_id = request.POST.get('notification_id') or payload.get('notification_id')
    mark_all = str(request.POST.get('mark_all') or payload.get('mark_all') or '').lower() in ('1', 'true', 'yes')

    now = timezone.now()
    qs = CRMNotification.objects.filter(recipient=request.user, is_read=False)
    if mark_all or not notif_id:
        qs.update(is_read=True, read_at=now)
    else:
        qs.filter(id=notif_id).update(is_read=True, read_at=now)

    unread_count = CRMNotification.objects.filter(recipient=request.user, is_read=False).count()
    return JsonResponse({'ok': True, 'unread_count': unread_count})


