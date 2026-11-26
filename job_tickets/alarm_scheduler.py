import logging
import threading
from datetime import timedelta

from django.db import close_old_connections
from django.db.models import Q
from django.utils import timezone

logger = logging.getLogger(__name__)

_alarm_thread = None
_alarm_lock = threading.Lock()


def dispatch_due_task_alarms():
    """Check for assigned tasks whose alarm time is due and send high-priority FCM alarms."""
    from job_tickets.models import Task
    from job_tickets.services.fcm_service import dispatch_task_push

    now = timezone.now()
    stale_cutoff = now - timedelta(minutes=30)

    candidates = (
        Task.objects
        .filter(
            has_alarm=True,
            alarm_push_sent_at__isnull=True,
            status__in=[Task.STATUS_OPEN, Task.STATUS_IN_PROGRESS],
        )
        .filter(Q(assigned_user__isnull=False) | Q(assigned_to__isnull=False))
        .select_related('assigned_user', 'assigned_to', 'assigned_to__user')[:50]
    )

    for task in candidates:
        trigger_dt = task.alarm_time or task.due_date
        if not trigger_dt or trigger_dt > now:
            continue

        # Claim atomically so concurrent workers never double-fire
        updated = Task.objects.filter(
            id=task.id,
            alarm_push_sent_at__isnull=True,
        ).update(alarm_push_sent_at=now)
        if not updated:
            continue

        if trigger_dt < stale_cutoff:
            # Skip historical overdue alarms without ringing suddenly
            continue

        dispatch_task_push(task, event_type='task_alarm', actor=None)


def _alarm_loop():
    stop_event = threading.Event()
    while not stop_event.is_set():
        try:
            close_old_connections()
            dispatch_due_task_alarms()
        except Exception as exc:
            logger.warning("Task alarm scheduler tick failed: %s", exc)
        finally:
            close_old_connections()
        stop_event.wait(10)


def start_task_alarm_scheduler():
    """Start the background daemon thread that dispatches due task alarms via FCM."""
    global _alarm_thread
    with _alarm_lock:
        if _alarm_thread is not None and _alarm_thread.is_alive():
            return
        _alarm_thread = threading.Thread(
            target=_alarm_loop,
            name='task-alarm-fcm-scheduler',
            daemon=True,
        )
        _alarm_thread.start()
