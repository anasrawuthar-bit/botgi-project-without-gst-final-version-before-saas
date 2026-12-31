from decimal import Decimal
from uuid import UUID, uuid4
from functools import wraps
from django.contrib import messages
from django.db import transaction, IntegrityError
from django.shortcuts import redirect, get_object_or_404
from .models import (JobTicket, JobPaymentAudit, InventoryCreditPayment as Receipt)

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
        raise ValueError('Overpayment detected. Check the job payment history and contact an administrator before closing.')
    if amount < 0 or paid + amount > job.total_cost:
        raise ValueError(f'Payment exceeds the outstanding balance of Rs {job.balance_due:.2f}.')
    entries = receipts(job)
    received = sum((x.amount for x in entries), ZERO)
    opening = job.payment_audits.last()
    if entries and received != paid and not (opening and received + opening.before == paid):
        raise ValueError('Receipt total differs from job payments. Check the job payment history before collecting.')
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
