from decimal import Decimal
from uuid import UUID, uuid4
from functools import wraps
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction, IntegrityError
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from .models import (JobTicket, JobPaymentAudit, InventoryCreditPayment as Receipt,
                     FinancialAccount, AccountTransaction, JobTicketLog, InventoryBill)
from .access_control import user_has_staff_access

ZERO = Decimal('0.00')


def money(value):
    import re
    if not re.fullmatch(r'[0-9]{1,8}(?:\.[0-9]{1,2})?', str(value)):
        raise ValueError('Enter a valid amount with at most two decimal places.')
    return Decimal(value).quantize(Decimal('.01'))


def state(job):
    return f'{job.total_cost:.2f}/{job.amount_paid or ZERO:.2f}/{job.payment_audits.count()}/{job.status}'


def receipts(job):
    return Receipt.objects.filter(bill__job_ticket=job, bill__entry_type='sale',
        direction=Receipt.DIRECTION_RECEIVABLE)


def check(job, amount, reference):
    paid = job.amount_paid or ZERO
    if paid > job.total_cost:
        raise ValueError('Overpayment detected. Review payment reconciliation before closing.')
    if amount < 0 or paid + amount > job.total_cost:
        raise ValueError(f'Payment exceeds the outstanding balance of Rs {job.balance_due:.2f}.')
    entries = receipts(job)
    received = sum((x.amount for x in entries), ZERO)
    opening = job.payment_audits.last()
    if entries and received != paid and not (opening and received + opening.before == paid):
        raise ValueError('Receipt total differs from job payments. Reconcile before collecting.')
    if amount and reference and entries.filter(reference_no__iexact=reference, amount__gt=0).exists():
        raise ValueError('This payment reference has already been used.')


def audit(job, user, action, before, payment=None, reason='', tendered=None, key=None):
    return JobPaymentAudit.objects.create(job=job, actor=user.get_username(), action=action,
        before=before, after=job.amount_paid, total=job.total_cost, payment=payment,
        reason=reason, tendered=tendered, request_id=key)


def guarded(view):
    @wraps(view)
    def submit(request, job_code):
        try:
            with transaction.atomic():
                job = get_object_or_404(JobTicket.objects.select_for_update(),
                    job_code=job_code, workspace=request.current_workspace)
                request.payment_job = job
                raw = request.POST.get('payment_key')
                request.payment_key = UUID(raw) if raw else None
                if raw and JobPaymentAudit.objects.filter(request_id=request.payment_key).exists():
                    raise ValueError('Payment already processed.')
                if 'payment_state' in request.POST and request.POST['payment_state'] != state(job):
                    raise ValueError('Bill changed. Refresh and verify the balance.')
                return view(request, job_code)
        except (ValueError, IntegrityError) as exc:
            messages.error(request, str(exc) if isinstance(exc, ValueError) else 'Settlement conflict. Refresh and verify payments.')
            return redirect('job_billing_staff',job_code=job_code)
    return submit


def tender(request, account, amount):
    raw = request.POST.get('cash_tendered')
    if not raw:
        return None
    if not account or account.account_type != 'cash' or amount <= 0:
        raise ValueError('Cash tendered is only for cash payments.')
    value = money(raw)
    if value < amount:
        raise ValueError('Cash received cannot be below the amount applied.')
    return value


def summary(job):
    paid = job.amount_paid or ZERO
    total = job.total_cost
    entries = list(receipts(job))
    received = sum((x.amount for x in entries), ZERO)
    moves = job.account_transactions.filter(transaction_type__in=['inflow','outflow'])
    ledger = sum((x.amount if x.transaction_type=='inflow' else -x.amount for x in moves
                  if x.inventory_credit_payment_id or x.transaction_type=='inflow'), ZERO)
    issues = []
    expected = 'paid' if paid >= total else ('part_paid' if paid else 'unpaid')
    if job.payment_status != expected and (paid or job.status == 'Closed'):
        issues.append('Payment status differs')
    if paid > total:
        issues.append('Overpaid')
    if received != paid:
        issues.append('Receipts differ')
    if ledger != paid:
        issues.append('Account differs')
    return dict(job=job, total=total, paid=paid, received=received, ledger=ledger,
                excess=max(ZERO,paid-total), issue=', '.join(issues), state=state(job), key=uuid4(),
                payments=[x for x in entries if x.amount > 0])


@login_required
def report(request):
    if not (request.user.is_superuser or (request.user.is_staff and user_has_staff_access(request.user,'reports_financial'))):
        raise PermissionDenied
    jobs = JobTicket.objects.filter(workspace=request.current_workspace).prefetch_related('service_logs','payment_audits')
    if request.GET.get('job'):
        jobs = jobs.filter(job_code=request.GET['job'])
    rows = [summary(j) for j in jobs.order_by('-updated_at')]
    if request.GET.get('issues'):
        rows = [x for x in rows if x['issue']]
    return render(request,'job_tickets/job_reconcile.html',{'rows':rows})


@login_required
@guarded
def correct(request,job_code):
    if not request.user.is_superuser or request.method!='POST':
        raise PermissionDenied
    job=request.payment_job
    data=request.POST
    reason=data.get('reason','').strip()
    action=data.get('action')
    if not reason or len(reason)>300 or action not in ('Refund','Reversal','Correct job total') or not request.payment_key or not data.get('payment_state'):
        raise ValueError('Confirm correction type and provide a reason.')
    row=summary(job)
    before=row['paid']
    entry=None
    if action=='Correct job total':
        if not row['payments'] or row['received']!=row['ledger'] or row['received']<0 or row['received']>job.total_cost or (row['received']==before and 'Payment status differs' not in row['issue']):
            raise ValueError('Only matching receipts and account balances can restore the recorded payment.')
        after=row['received']
    else:
        if not data.get('payment','').isdigit():
            raise ValueError('Select the original receipt.')
        original=get_object_or_404(receipts(job).select_for_update(),pk=data.get('payment'),amount__gt=0)
        amount=money(data.get('amount'))
        ref=f'JOB-REV-{original.pk}'
        remaining=original.amount+sum(x.amount for x in receipts(job).filter(reference_no=ref,amount__lt=0))
        if not 0<amount<=min(remaining,before) or row['received']!=before or row['ledger']!=before:
            raise ValueError('Check original receipt, remaining refundable amount and account totals.')
        account=original.financial_account
        if not account or not AccountTransaction.objects.filter(job_ticket=job,account=account,
                inventory_credit_payment=original,transaction_type='inflow',amount=original.amount).exists():
            raise ValueError('Original deposit could not be verified.')
        after=before-amount
        entry=Receipt.objects.create(workspace=job.workspace,party=original.party,bill=original.bill,
            direction=original.direction,payment_date=timezone.localdate(),payment_method=original.payment_method,
            financial_account=account,amount=-amount,balance_before=job.balance_due,
            balance_after=max(ZERO,job.total_cost-after),reference_no=ref,notes=action+' '+reason,created_by=request.user)
        account.withdraw(amount,action+' '+job.job_code,reference_no=ref,job_ticket=job,
                         inventory_credit_payment=entry,user=request.user)
    job.amount_paid=after
    job.payment_status='paid' if after>=job.total_cost else ('part_paid' if after else 'unpaid')
    job.save(update_fields=['amount_paid','payment_status','updated_at'])
    audit(job,request.user,action,before,entry,reason,key=request.payment_key)
    JobTicketLog.objects.create(job_ticket=job,user=request.user,action='PAYMENT',details=f'{action} {before} to {after}')
    messages.success(request,'Correction recorded. No external transfer was initiated.')
    return redirect('job_payment_report')
