from datetime import date, datetime
from decimal import Decimal
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from .access_control import user_has_staff_access
from .models import CompanyUserMembership, JobTicket, JobTicketLog, SpecializedService, ServiceLog, VendorReturnAudit

RETURNED = 'Returned from Vendor'
ZERO = Decimal('0.00')


def allowed(user, workspace):
    if user.is_superuser:
        return True
    if not workspace or not user.is_staff:
        return False
    if workspace.owner_id == user.pk:
        return True
    return (CompanyUserMembership.objects.filter(user=user, workspace=workspace, is_active=True,
                role__in=['admin', 'owner', 'staff']).exists() and
            not user.groups.filter(name='Read Only').exists() and
            user_has_staff_access(user, 'vendor_management') and user_has_staff_access(user, 'reports_financial'))


def money(raw):
    import re
    if not re.fullmatch(r'[0-9]{1,8}(?:\.[0-9]{1,2})?', str(raw)):
        raise ValueError('Enter a non-negative amount with at most two decimal places.')
    return Decimal(str(raw)).quantize(Decimal('.01'))


def snapshot(s, line):
    fields = ('vendor_cost', 'vendor_discount_amount', 'vendor_paid_amount',
              'vendor_balance_amount', 'client_charge', 'vendor_bill_number')
    return {**{key: str(getattr(s, key)) if getattr(s, key) is not None else '' for key in fields},
            'return_date': timezone.localdate(s.returned_date).isoformat() if s.returned_date else '',
            'billed': str(line.service_charge) if line else '', 'revision': s.revision}


def final(job):
    return bool(job.status == 'Closed' or job.vyapar_invoice_number)


def candidate(s, logs):
    rows = [line for line in logs if line.vendor_locked]
    if not s.vendor_id or len(rows) > 1:
        raise ValueError('Check vendor or duplicate billing lines manually.')
    if not rows:
        return None
    line = rows[0]
    if (line.part_cost or hasattr(line, 'product_sale') or
            (line.vendor_return_id != s.pk and (line.vendor_return_id or
             line.description != 'Specialized Service - ' + s.vendor.company_name))):
        raise ValueError('Review ambiguous billing line manually.')
    return line


@transaction.atomic
def change(pk, user, workspace, data, initial=False):
    from .views.helpers import send_job_update_message
    if not user.is_superuser and (not workspace or not (allowed(user, workspace) or (initial and user.is_staff and
            user_has_staff_access(user, 'vendor_management')))):
        raise PermissionDenied
    ref = get_object_or_404(SpecializedService, pk=pk, job_ticket__workspace=workspace)
    job = JobTicket.objects.select_for_update().get(pk=ref.job_ticket_id, workspace=workspace)
    s = SpecializedService.objects.select_for_update().get(pk=pk, job_ticket=job)
    if s.status != ('Sent to Vendor' if initial else RETURNED):
        raise ValueError('Vendor status changed. Refresh before continuing.')
    if final(job) and (initial or not user.is_superuser or str(data.get('correct_final')) != '1'):
        raise ValueError('Final bill locked. An administrator must confirm the correction.')
    if not initial and str(data.get('revision')) != str(s.revision):
        raise ValueError('Return changed. Refresh and check the latest amounts.')
    reason = 'Vendor return recorded' if initial else str(data.get('reason') or '').strip()
    bill = str(data.get('vendor_bill_number') or '').strip()
    if not reason or len(reason) > 300 or not bill or len(bill) > 100:
        raise ValueError('A bill number and correction reason are required.')
    logs = list(job.service_logs.select_for_update())
    line = candidate(s, logs)
    if initial and line:
        raise ValueError('Existing billing line needs review.')
    before = snapshot(s, line)
    cost, charge = money(data.get('vendor_cost')), money(data.get('client_charge'))
    paid = s.vendor_paid_amount or ZERO
    payments = sum((p.amount for p in s.payment_transactions.all()), ZERO)
    if payments > paid:
        raise ValueError('Reconcile vendor payments first.')
    balance = cost - (s.vendor_discount_amount or ZERO) - paid
    if balance < 0:
        raise ValueError('Vendor cost cannot be below payments plus discount.')
    gross = charge + sum((x.service_charge or ZERO) + (x.part_cost or ZERO) for x in logs if x != line)
    if gross - (job.discount_amount or ZERO) < (job.amount_paid or ZERO):
        raise ValueError('Revised bill cannot be below customer payments plus discount.')
    day = data.get('return_date') or before['return_date'] or timezone.localdate().isoformat()
    if day != before['return_date']:
        s.returned_date = timezone.make_aware(datetime.combine(date.fromisoformat(str(day)), timezone.localtime().time()))
    s.status, s.vendor_bill_number = RETURNED, bill
    s.vendor_cost, s.client_charge, s.vendor_balance_amount = cost, charge, balance
    s.revision += 1
    s.save()
    if not line:
        line = ServiceLog(job_ticket=job, part_cost=ZERO, description='Specialized Service - ' + s.vendor.company_name)
    line.vendor_return, line.service_charge = s, charge
    line.save()
    if initial:
        job.status = 'Repairing'
    job.save(update_fields=['status', 'updated_at'])
    VendorReturnAudit.objects.create(service=s, actor=user, actor_name=user.get_username(),
        reason=reason, before=before, after=snapshot(s, line))
    title = 'Device returned from vendor' if initial else 'Vendor return details edited'
    JobTicketLog.objects.create(job_ticket=job, user=user, action='STATUS',
        details=f'{title}. Client charge {charge}. Revision {s.revision}.')
    transaction.on_commit(lambda: send_job_update_message(job.job_code, job.status), robust=True)
    return job

def records(user, workspace, code='', pk=None):
    if not allowed(user, workspace):
        raise PermissionDenied
    qs = SpecializedService.objects.filter(job_ticket__workspace=workspace, status=RETURNED).select_related(
        'vendor', 'job_ticket').prefetch_related('job_ticket__service_logs__product_sale', 'corrections', 'payment_transactions')
    if code:
        qs = qs.filter(job_ticket__job_code=code)
    if pk is not None:
        qs = qs.filter(pk=pk)
    result = []
    for s in qs.order_by('-returned_date'):
        job = s.job_ticket
        issues = []
        editable = not final(job) or user.is_superuser
        try:
            line = candidate(s, job.service_logs.all())
            if not line:
                issues.append('Missing billing line')
            elif not line.vendor_return_id:
                issues.append('Unlinked line')
        except ValueError as exc:
            line, editable = None, False
            issues.append(str(exc))
        delta = (line.service_charge if line else ZERO) - (s.client_charge or ZERO)
        if delta:
            issues.append('Charge mismatch')
        paid = s.vendor_paid_amount or ZERO
        if sum((p.amount for p in s.payment_transactions.all()), ZERO) > paid:
            issues.append('Check payments')
            editable = False
        if (s.vendor_cost or ZERO) - s.vendor_discount_amount - paid != s.vendor_balance_amount:
            issues.append('Balance mismatch')
        if s.client_charge is None or s.vendor_cost is None:
            issues.append('Incomplete amounts')
        result.append(dict(snapshot(s, line), id=s.pk, job=job.job_code,
            vendor=s.vendor.company_name if s.vendor else 'Missing vendor', issue=', '.join(issues),
            difference=str(delta) if line else '', net=str(s.vendor_net_payable),
            final=final(job), editable=editable,
            history=[dict(actor=a.actor_name, time=timezone.localtime(a.created).isoformat(timespec='seconds'),
                          reason=a.reason, before=a.before, after=a.after) for a in s.corrections.all()]))
    return result


@login_required
def review(request, service_id=None):
    rows = records(request.user, request.current_workspace, pk=service_id)
    if request.GET.get('issues'):
        rows = [r for r in rows if r['issue']]
    return render(request, 'job_tickets/vendor_review.html', dict(rows=rows, detail=service_id,
        issues=sum(bool(r['issue']) for r in rows)))


@csrf_exempt
@require_http_methods(['GET', 'POST'])
def mobile(request):
    import json
    from .views.mobile_api_views import authenticate_mobile_request, _work_space
    if not request.headers.get('Authorization', '').startswith('Bearer '):
        return JsonResponse({'error':'Sign in required'}, status=401)
    user, error = authenticate_mobile_request(request)
    if error is not None:
        return error
    workspace = _work_space(request, user)
    if not allowed(user, workspace):
        return JsonResponse({'error':'Vendor and financial access required'}, status=403)
    try:
        if request.method == 'POST':
            data = json.loads(request.body)
            if not isinstance(data, dict):
                raise ValueError('Invalid return')
            change(int(data.get('id', 0)), user, workspace, data)
            return JsonResponse({'ok': True})
        return JsonResponse({'rows':records(user, workspace, request.GET.get('job', ''))})
    except (ValueError, TypeError) as exc:
        return JsonResponse({'error':str(exc)}, status=400)

