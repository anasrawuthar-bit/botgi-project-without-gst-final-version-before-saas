import logging
from datetime import datetime
from django.core.management.base import BaseCommand
from django.utils import timezone
from django.db import transaction

from job_tickets.models import CompanyWorkspace, SMTPSettings
from job_tickets.utils.email_service import render_daily_email_report, send_daily_email_report

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = 'Automatically send the daily business summary report via Email (for cron / scheduled tasks).'

    def add_arguments(self, parser):
        parser.add_argument(
            '--date',
            type=str,
            default='',
            help='Target report date in YYYY-MM-DD format (defaults to current date).',
        )
        parser.add_argument(
            '--email',
            type=str,
            default='',
            help='Override recipient email address (comma-separated for multiple).',
        )
        parser.add_argument(
            '--force',
            action='store_true',
            help='Force send regardless of scheduled closing time or whether already sent today.',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Render and display the daily report email without sending.',
        )

    def handle(self, *args, **options):
        date_str = options['date'].strip()
        override_email = options['email'].strip()
        force = options['force']
        dry_run = options['dry_run']

        if date_str:
            try:
                target_date = datetime.strptime(date_str, '%Y-%m-%d').date()
            except ValueError:
                self.stderr.write(self.style.ERROR(f"Invalid date format: {date_str}. Expected YYYY-MM-DD."))
                return
        else:
            target_date = timezone.localdate()

        current_time = timezone.localtime().time()

        workspaces = list(CompanyWorkspace.objects.filter(status=CompanyWorkspace.STATUS_ACTIVE))
        if not workspaces and not CompanyWorkspace.objects.exists():
            targets = [(None, SMTPSettings.get_settings())]
        else:
            targets = []
            for ws in workspaces:
                targets.append((ws, SMTPSettings.get_settings(workspace=ws)))

        total_sent = 0
        total_skipped = 0

        for ws, smtp_obj in targets:
            ws_label = ws.name if ws else 'Default / Global'

            if not smtp_obj.host or not smtp_obj.host.strip():
                if not (force and dry_run):
                    self.stdout.write(f"[{ws_label}] SMTP is not configured. Skipping.")
                    total_skipped += 1
                    continue

            if not smtp_obj.notify_daily_report and not force:
                self.stdout.write(f"[{ws_label}] Daily email report notification is not enabled. Skipping.")
                total_skipped += 1
                continue

            scheduled_time = smtp_obj.daily_report_time
            if not force and scheduled_time and current_time < scheduled_time:
                self.stdout.write(
                    f"[{ws_label}] Scheduled time is {scheduled_time.strftime('%H:%M')}, "
                    f"current time is {current_time.strftime('%H:%M')}. Skipping until closing time."
                )
                total_skipped += 1
                continue

            if not force and smtp_obj.daily_report_last_sent_date == target_date:
                self.stdout.write(
                    f"[{ws_label}] Daily email report already sent for {target_date}. Skipping duplicate send."
                )
                total_skipped += 1
                continue

            if dry_run:
                html_msg, txt_msg, ctx = render_daily_email_report(target_date=target_date, workspace=ws)
                self.stdout.write(self.style.SUCCESS(f"\n--- [DRY-RUN] Daily Email Report for {ws_label} ({target_date}) ---"))
                try:
                    self.stdout.write(txt_msg)
                except UnicodeEncodeError:
                    self.stdout.write(txt_msg.encode('ascii', errors='replace').decode('ascii'))
                self.stdout.write(f"HTML Payload Size: {len(html_msg)} characters.")
                self.stdout.write("---------------------------------------------------\n")
                continue

            self.stdout.write(f"[{ws_label}] Dispatching daily report email for {target_date}...")
            with transaction.atomic():
                locked = SMTPSettings.objects.select_for_update().get(pk=smtp_obj.pk)
                if not force and (locked.daily_report_last_sent_date == target_date or
                                  not locked.notify_daily_report or not locked.is_verified):
                    self.stdout.write(f'[{ws_label}] Already sent, disabled, or SMTP verification required.')
                    total_skipped += 1
                    continue
                result = send_daily_email_report(
                    target_date=target_date,
                    recipient_emails=override_email,
                    workspace=ws,
                    is_automatic=True,
                )

            if result.get('ok'):
                sent_to = ', '.join(result.get('sent_recipients', []))
                self.stdout.write(
                    self.style.SUCCESS(
                        f"[{ws_label}] Successfully sent daily email report to: {sent_to}"
                    )
                )
                total_sent += 1
            else:
                err = result.get('error', 'Unknown error')
                self.stderr.write(self.style.ERROR(f"[{ws_label}] Failed to send daily email report: {err}"))

        if dry_run:
            self.stdout.write(self.style.SUCCESS("Dry-run complete."))
        else:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Daily email report process finished. Sent: {total_sent}, Skipped: {total_skipped}."
                )
            )
