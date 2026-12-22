from django.core.management.base import BaseCommand
from job_tickets.alarm_scheduler import _alarm_loop
from job_tickets.whatsapp_scheduler import start_daily_report_scheduler


class Command(BaseCommand):
    help = 'Run one long-lived alarm and daily report worker alongside the web server.'

    def handle(self, *args, **options):
        start_daily_report_scheduler()
        self.stdout.write('Delivery worker running')
        _alarm_loop()
