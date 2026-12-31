import logging
import threading
import time
from django.core.management import call_command

logger = logging.getLogger(__name__)

_scheduler_thread = None
_scheduler_started = False
_lock = threading.Lock()


def _scheduler_loop():
    """Background loop that periodically checks and sends scheduled daily WhatsApp reports."""
    from django.db import close_old_connections

    # Wait 15 seconds after boot to let Django and WhatsApp bridge fully initialize
    time.sleep(15)
    logger.info("[whatsapp_scheduler] Scheduled Daily Report background worker started.")

    while True:
        try:
            close_old_connections()
            from django.conf import settings
            if getattr(settings, 'WHATSAPP_BRIDGE_AUTO_START', True):
                call_command('send_daily_whatsapp_report')
        except Exception as exc:
            logger.warning("[whatsapp_scheduler] Error in scheduled daily report runner: %s", exc)

        try:
            close_old_connections()
            call_command('send_daily_email_report')
        except Exception as exc:
            logger.warning("[whatsapp_scheduler] Error in scheduled daily email report runner: %s", exc)
        finally:
            try:
                close_old_connections()
            except Exception:
                pass

        # Poll every 30 seconds to catch the exact minute
        try:
            from .traffic_alerts import tick
            tick()
        except Exception:
            logger.exception('Analytics scheduler failed')
        try:
            from .utils.smtp_manager import check_due_connections
            check_due_connections()
        except Exception:
            logger.warning('SMTP connection check could not run')
        time.sleep(30)


def start_daily_report_scheduler():
    """Start the background daemon thread once if not already running."""
    global _scheduler_thread, _scheduler_started
    with _lock:
        if _scheduler_started:
            return
        _scheduler_started = True
        _scheduler_thread = threading.Thread(
            target=_scheduler_loop,
            name="WhatsAppDailyReportScheduler",
            daemon=True,
        )
        _scheduler_thread.start()
