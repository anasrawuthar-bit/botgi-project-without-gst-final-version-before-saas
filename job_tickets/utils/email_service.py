import logging
import smtplib
import socket
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from django.core.mail import EmailMultiAlternatives
from django.core.validators import validate_email
from django.core.exceptions import ValidationError
from django.template.loader import render_to_string
from django.utils import timezone

from .smtp_manager import get_smtp_backend
from ..models import CompanyProfile, SMTPSettings
from ..views.helpers import get_daily_daybook_context
from ..whatsapp_service import generate_daily_report_context

logger = logging.getLogger(__name__)


def generate_daily_email_report_context(target_date=None, workspace=None) -> dict[str, Any]:
    """
    Compiles comprehensive operational, ticket, and financial figures
    for the daily business report email.
    """
    if not target_date:
        target_date = timezone.localdate()
    elif isinstance(target_date, str):
        try:
            target_date = datetime.strptime(target_date.strip(), '%Y-%m-%d').date()
        except (ValueError, TypeError):
            target_date = timezone.localdate()
    elif hasattr(target_date, 'date'):
        target_date = target_date.date()

    # 1. Base operational & high-level figures
    base_ctx = generate_daily_report_context(target_date=target_date, workspace=workspace)

    # 2. Detailed daybook reconciliation & account breakdown
    daybook = get_daily_daybook_context(target_date, workspace=workspace)

    profile = CompanyProfile.get_profile(workspace=workspace) if hasattr(CompanyProfile, 'get_profile') else None
    if not profile:
        profile = CompanyProfile.objects.filter(workspace=workspace).first() if workspace else CompanyProfile.objects.first()

    company_name = profile.company_name if profile and profile.company_name else base_ctx.get('company_name', 'ZynDesk')

    cash_inflows = Decimal(str(base_ctx.get('cash_inflows', '0.00')))
    bank_inflows = Decimal(str(base_ctx.get('bank_inflows', '0.00')))
    total_inflows = Decimal(str(base_ctx.get('total_inflows', '0.00')))
    cash_outflows = Decimal(str(base_ctx.get('cash_outflows', '0.00')))
    bank_outflows = Decimal(str(base_ctx.get('bank_outflows', '0.00')))
    total_expenses = Decimal(str(base_ctx.get('total_expenses', '0.00')))
    closing_cash = Decimal(str(base_ctx.get('cash_drawer_balance', '0.00')))
    total_liquid_balance = Decimal(str(base_ctx.get('total_liquid_balance', '0.00')))
    net_day_movement = Decimal(str(base_ctx.get('net_day_movement', '0.00')))

    net_cash_flow = daybook.get('net_cash_flow', cash_inflows - cash_outflows)
    net_bank_flow = daybook.get('net_bank_flow', bank_inflows - bank_outflows)
    opening_cash = daybook.get('opening_cash', Decimal('0.00'))

    account_rows = daybook.get('account_rows', [])

    return {
        'company_name': company_name,
        'profile': profile,
        'target_date': target_date,
        'target_date_str': target_date.strftime('%d %b %Y'),
        'target_date_iso': target_date.strftime('%Y-%m-%d'),
        'generated_at': timezone.localtime().strftime('%I:%M %p'),
        # Operational
        'tickets_created_count': base_ctx.get('tickets_created_count', 0),
        'tickets_completed_count': base_ctx.get('tickets_completed_count', 0),
        'tickets_delivered_count': base_ctx.get('tickets_delivered_count', 0),
        'active_tickets_count': base_ctx.get('active_tickets_count', 0),
        # Financial
        'cash_inflows': f"{cash_inflows:.2f}",
        'bank_inflows': f"{bank_inflows:.2f}",
        'total_inflows': f"{total_inflows:.2f}",
        'cash_outflows': f"{cash_outflows:.2f}",
        'bank_outflows': f"{bank_outflows:.2f}",
        'total_expenses': f"{total_expenses:.2f}",
        'opening_cash': f"{opening_cash:.2f}",
        'closing_cash': f"{closing_cash:.2f}",
        'net_cash_flow': f"{net_cash_flow:.2f}",
        'net_bank_flow': f"{net_bank_flow:.2f}",
        'net_liquidity_change': f"{net_day_movement:.2f}",
        'net_movement_positive': net_day_movement >= Decimal('0.00'),
        'total_liquid_balance': f"{total_liquid_balance:.2f}",
        'transactions_count': daybook.get('transactions_count', len(daybook.get('txns', []))),
        'account_rows': account_rows,
    }


def render_daily_email_report(target_date=None, workspace=None) -> tuple[str, str, dict[str, Any]]:
    """
    Renders both HTML and plain-text versions of the daily business report.
    Returns (html_content, plain_text_content, context).
    """
    context = generate_daily_email_report_context(target_date=target_date, workspace=workspace)

    html_content = render_to_string('job_tickets/emails/daily_report_email.html', context)

    # Plain text fallback
    plain_text = (
        f"DAILY BUSINESS SUMMARY - {context['company_name']}\n"
        f"Date: {context['target_date_str']} | Generated: {context['generated_at']}\n"
        f"====================================================\n\n"
        f"OPERATIONAL WORKLOAD:\n"
        f"• New Received: {context['tickets_created_count']}\n"
        f"• Completed: {context['tickets_completed_count']}\n"
        f"• Delivered / Closed: {context['tickets_delivered_count']}\n"
        f"• Active Backlog: {context['active_tickets_count']}\n\n"
        f"FINANCIAL DAYBOOK:\n"
        f"• Total Collections: Rs. {context['total_inflows']} (Cash: Rs. {context['cash_inflows']} | Bank: Rs. {context['bank_inflows']})\n"
        f"• Total Expenses: Rs. {context['total_expenses']} (Cash: Rs. {context['cash_outflows']} | Bank: Rs. {context['bank_outflows']})\n"
        f"• Net Day Movement: Rs. {context['net_liquidity_change']}\n\n"
        f"DRAWER & CAPITAL RECONCILIATION:\n"
        f"• Expected Cash in Drawer: Rs. {context['closing_cash']} (Opening: Rs. {context['opening_cash']})\n"
        f"• Total Liquid Capital: Rs. {context['total_liquid_balance']}\n\n"
        f"— Generated by ZynDesk Service Desk"
    )

    return html_content, plain_text, context


def send_daily_email_report(
    target_date=None,
    recipient_emails: str | list[str] | None = None,
    workspace=None,
    is_automatic: bool = False,
) -> dict[str, Any]:
    """
    Dispatches the daily business summary report email via the configured SMTP backend.
    """
    smtp_settings = SMTPSettings.get_settings(workspace=workspace)

    if not smtp_settings.host or not smtp_settings.host.strip():
        return {
            'ok': False,
            'error': 'Mail server (SMTP) is not configured. Please configure SMTP credentials in Settings.',
        }

    # Resolve recipient email addresses
    recipients: list[str] = []
    if recipient_emails:
        if isinstance(recipient_emails, str):
            recipients = [e.strip() for e in recipient_emails.split(',') if e.strip()]
        elif isinstance(recipient_emails, (list, tuple)):
            recipients = [str(e).strip() for e in recipient_emails if str(e).strip()]

    if not recipients:
        configured_email = (smtp_settings.daily_report_email or '').strip()
        if configured_email:
            recipients = [e.strip() for e in configured_email.split(',') if e.strip()]

    if not recipients:
        profile = CompanyProfile.get_profile(workspace=workspace) if hasattr(CompanyProfile, 'get_profile') else None
        if not profile:
            profile = CompanyProfile.objects.filter(workspace=workspace).first() if workspace else CompanyProfile.objects.first()
        if profile and profile.email and profile.email.strip():
            recipients = [profile.email.strip()]

    # Filter valid emails
    valid_recipients = list(dict.fromkeys(recipients))
    try:
        for recipient in valid_recipients:
            validate_email(recipient)
    except ValidationError:
        return {'ok': False, 'error': 'Check all recipient email addresses before sending.'}
    if not valid_recipients:
        return {
            'ok': False,
            'error': 'No valid recipient email address configured. Please provide an email address.',
        }

    try:
        html_content, text_content, context = render_daily_email_report(
            target_date=target_date,
            workspace=workspace,
        )

        backend = get_smtp_backend(smtp_settings)
        from_addr = (
            smtp_settings.from_email.strip()
            or smtp_settings.username.strip()
            or f"{context['company_name']} <noreply@yourdomain.com>"
        )

        subject = f"Daily Business Summary - {context['company_name']} ({context['target_date_str']})"

        email_msg = EmailMultiAlternatives(
            subject=subject,
            body=text_content,
            from_email=from_addr,
            to=valid_recipients,
            connection=backend,
        )
        email_msg.attach_alternative(html_content, "text/html")
        if email_msg.send(fail_silently=False) != 1:
            raise RuntimeError('The server did not accept the daily report.')

        # Mark last sent date
        target_date_obj = context['target_date']
        if is_automatic or not smtp_settings.daily_report_last_sent_date:
            SMTPSettings.objects.filter(pk=smtp_settings.pk).update(daily_report_last_sent_date=target_date_obj)

        logger.info(
            "Daily report email sent successfully for %s to %s",
            context['target_date_iso'],
            valid_recipients,
        )
        return {
            'ok': True,
            'sent_recipients': valid_recipients,
            'message': f"Daily report sent successfully to {', '.join(valid_recipients)}.",
            'target_date': context['target_date_iso'],
        }
    except (smtplib.SMTPException, socket.error, TimeoutError, Exception) as exc:
        logger.exception("Failed to send daily report email: %s", exc)
        return {
            'ok': False,
            'error': f"Failed to send email: {str(exc)}",
        }
