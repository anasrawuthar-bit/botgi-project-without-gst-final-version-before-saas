import logging
import os
import threading

from django.conf import settings
from django.db import transaction, connections
from django.contrib.auth.models import User
from django.db.models import Q
from django.utils import timezone

logger = logging.getLogger(__name__)

_firebase_lock = threading.Lock()
_firebase_app = None


def _get_firebase_app():
    """Initialize Firebase Admin SDK once using settings.FIREBASE_CREDENTIALS_PATH."""
    global _firebase_app
    if _firebase_app is not None:
        return _firebase_app

    with _firebase_lock:
        if _firebase_app is not None:
            return _firebase_app
        try:
            import firebase_admin
            from firebase_admin import credentials

            if firebase_admin._apps:
                _firebase_app = firebase_admin.get_app()
                return _firebase_app

            cred_path = getattr(settings, 'FIREBASE_CREDENTIALS_PATH', '')
            if not cred_path or not os.path.exists(cred_path):
                logger.warning("Firebase credentials file not found at %s; FCM disabled.", cred_path)
                return None

            cred = credentials.Certificate(cred_path)
            _firebase_app = firebase_admin.initialize_app(cred)
            return _firebase_app
        except Exception as exc:
            logger.exception("Failed to initialize Firebase Admin SDK: %s", exc)
            return None


def _compute_user_badge_count(user, workspace_id=None):
    """Return total active tasks + unread chat messages for launcher/notification badge count."""
    try:
        from job_tickets.models import ChannelMember, ChatChannel, Task

        from django.db.models import OuterRef, Subquery, Value
        from django.db.models.functions import Coalesce
        from job_tickets.models import ChatMessage
        channels = ChatChannel.objects.filter(workspace_id=workspace_id).filter(
            Q(channel_type=ChatChannel.CHANNEL_TYPE_GROUP)
            | Q(channel_type=ChatChannel.CHANNEL_TYPE_DIRECT, members__user=user)
        )
        marker = ChannelMember.objects.filter(
            channel_id=OuterRef('channel_id'), user=user
        ).values('last_read_message_id')[:1]
        unread = ChatMessage.objects.filter(
            channel__in=channels, is_deleted_for_everyone=False,
            id__gt=Coalesce(Subquery(marker), Value(0)),
        ).exclude(sender=user).exclude(deleted_for_users=user).count()

        active_tasks = Task.objects.filter(
            Q(assigned_user=user) | Q(assigned_to__user=user),
            workspace_id=workspace_id,
            status__in=[Task.STATUS_OPEN, Task.STATUS_IN_PROGRESS],
        ).count()
        return unread + active_tasks
    except Exception:
        logger.exception("Could not calculate notification badge")
        return 0


def _send_fcm_worker(user_ids, title, body, data, channel_id, sound, high_priority, collapse_key, workspace_id):
    app = _get_firebase_app()
    if app is None:
        return

    try:
        from firebase_admin import messaging
        from job_tickets.models import MobileDeviceToken

        tokens_qs = (
            MobileDeviceToken.objects
            .filter(user_id__in=user_ids, is_active=True, user__is_active=True)
            .select_related('user')
        )
        tokens_qs = tokens_qs.filter(workspace_id=workspace_id)
        token_rows = list(tokens_qs)
        if not token_rows:
            return

        str_data = {str(k): ('' if v is None else str(v)) for k, v in (data or {}).items()}
        str_data['title'] = title
        str_data['body'] = body
        str_data['channel_id_android'] = channel_id

        accepted = 0
        invalid_tokens = []

        # Group or send individually with per-user badge count
        badge_cache = {}
        for row in token_rows:
            if row.user_id not in badge_cache:
                badge_cache[row.user_id] = _compute_user_badge_count(row.user, workspace_id=workspace_id or row.workspace_id)
            badge_count = badge_cache[row.user_id]

            msg_data = dict(str_data)
            msg_data['recipient_id'] = str(row.user_id)
            msg_data['workspace_id'] = str(row.workspace_id or 'legacy')
            msg_data['badge_count'] = str(badge_count)

            android_notif = messaging.AndroidNotification(
                title=title,
                body=body,
                channel_id=channel_id,
                sound=sound or ('task_alarm' if channel_id == 'task_alarms_v2' else 'zyndesk_notify'),
                visibility='public',
                priority='max' if high_priority else 'high',
                notification_count=badge_count,
                tag=collapse_key,
            )

            # Updated Android clients reconcile an alarm with their offline schedule.
            local_alarm = (row.platform == 'android' and row.handles_alarm_push
                           and msg_data.get('type') == 'task_alarm')
            android_cfg = messaging.AndroidConfig(
                priority='high' if high_priority else 'normal',
                collapse_key=collapse_key,
                notification=None if local_alarm else android_notif,
                ttl=300 if local_alarm else 3600,
            )

            apns_cfg = messaging.APNSConfig(
                payload=messaging.APNSPayload(
                    aps=messaging.Aps(
                        alert=messaging.ApsAlert(title=title, body=body),
                        badge=badge_count,
                        sound=sound or 'default',
                    )
                )
            )

            message = messaging.Message(
                token=row.token,
                notification=None if local_alarm else messaging.Notification(title=title, body=body),
                data=msg_data,
                android=android_cfg,
                apns=apns_cfg,
            )

            try:
                messaging.send(message, app=app)
                accepted += 1
            except messaging.UnregisteredError:
                invalid_tokens.append(row.token)
            except Exception as send_err:
                err_str = str(send_err).lower()
                if 'requested entity was not found' in err_str or 'not a valid fcm registration token' in err_str:
                    invalid_tokens.append(row.token)
                else:
                    logger.warning("FCM send error for user %s: %s", row.user_id, send_err)

        if invalid_tokens:
            MobileDeviceToken.objects.filter(token__in=invalid_tokens).update(is_active=False)
        return accepted
    except Exception as exc:
        logger.exception("Unexpected error in FCM dispatch worker: %s", exc)


def send_push_to_users(
    user_ids,
    *,
    title,
    body,
    data=None,
    channel_id='task_assignments',
    sound=None,
    high_priority=True,
    collapse_key=None,
    workspace_id=None,
    alarm_claim=None,
):
    """Queue an asynchronous FCM push notification to the given Django User IDs."""
    clean_ids = [int(uid) for uid in set(user_ids or []) if uid]
    if not clean_ids:
        return

    def deliver():
        delivered = web_count = 0
        try:
            delivered = _send_fcm_worker(clean_ids, title, body, data, channel_id, sound, high_priority, collapse_key, workspace_id)
            from .browser_delivery import send_browser_push
            web_count = send_browser_push(clean_ids, workspace_id, data or {})
        except Exception:
            logger.exception('Push dispatch failed')
        finally:
            if alarm_claim and not delivered and not web_count:
                from job_tickets.models import Task
                task_id, stamp = alarm_claim
                Task.objects.filter(pk=task_id, alarm_push_sent_at=stamp).update(alarm_push_sent_at=None)
            connections.close_all()

    transaction.on_commit(lambda: threading.Thread(target=deliver, daemon=True).start(), robust=True)


def dispatch_chat_message_push(chat_msg):
    """Send FCM notification for a newly created ChatMessage (Group or DM)."""
    try:
        from job_tickets.models import ChannelMember, ChatChannel, MobileDeviceToken

        channel = chat_msg.channel
        sender = chat_msg.sender
        if not channel or not sender:
            return

        if channel.is_private or channel.channel_type == ChatChannel.CHANNEL_TYPE_DIRECT:
            recipient_ids = list(
                ChannelMember.objects
                .filter(channel=channel)
                .exclude(user=sender)
                .values_list('user_id', flat=True)
            )
            title = sender.get_full_name() or sender.username
        else:
            # Workspace group chat: notify all active users with tokens in this workspace except sender
            tok_qs = MobileDeviceToken.objects.filter(is_active=True).exclude(user=sender)
            tok_qs = tok_qs.filter(workspace_id=channel.workspace_id)
            from job_tickets.models import WebPushSubscription
            browser_ids = WebPushSubscription.objects.filter(workspace_id=channel.workspace_id).values_list('user_id',flat=True)
            recipient_ids = list(set(tok_qs.values_list('user_id', flat=True)).union(browser_ids))
            recipient_ids = [uid for uid in recipient_ids if uid != sender.pk]
            title = f"{sender.get_full_name() or sender.username} • {channel.name}"

        if not recipient_ids:
            return

        muted = set(ChannelMember.objects.filter(channel=channel, muted=True).values_list('user_id', flat=True))
        recipient_ids = [uid for uid in recipient_ids if uid not in muted]
        msg_type = chat_msg.message_type
        if msg_type == 'voice':
            body = '🎤 Sent a voice message'
        elif msg_type == 'photo':
            body = chat_msg.text_content or '📷 Sent a photo'
        elif msg_type == 'document':
            fname = chat_msg.media_file_name or 'Document'
            body = chat_msg.text_content or f'📄 Sent {fname}'
        elif msg_type == 'task_card' and chat_msg.linked_task:
            body = f"📋 Task #{chat_msg.linked_task.task_code}: {chat_msg.linked_task.title}"
        else:
            body = (chat_msg.text_content or 'New message').strip()

        if len(body) > 160:
            body = body[:157] + '...'

        partner_name = ''
        partner_initials = ''
        partner_id = ''
        if channel.channel_type == ChatChannel.CHANNEL_TYPE_DIRECT:
            partner_name = sender.get_full_name() or sender.username
            parts = [p[0] for p in partner_name.split() if p]
            partner_initials = ''.join(parts[:2]).upper() or sender.username[:2].upper()
            partner_id = str(sender.id)

        send_push_to_users(
            recipient_ids,
            title=title,
            body=body,
            channel_id='chat_messages_v2',
            sound='zyndesk_notify',
            collapse_key=f'chat_{channel.id}',
            workspace_id=channel.workspace_id,
            data={
                'type': 'chat_message',
                'event_id': f'chat_{chat_msg.id}',
                'channel_id': str(channel.id),
                'channel_name': partner_name if channel.channel_type == ChatChannel.CHANNEL_TYPE_DIRECT else channel.name,
                'channel_type': channel.channel_type,
                'partner_id': partner_id,
                'partner_name': partner_name,
                'partner_initials': partner_initials,
                'sender_id': str(sender.id),
                'sender_name': sender.get_full_name() or sender.username,
            },
        )
    except Exception as exc:
        logger.warning("dispatch_chat_message_push failed: %s", exc)


def dispatch_task_push(task, *, event_type='task_assigned', actor=None):
    """Send FCM notification for a Task assignment, Open Pool broadcast, or Task Alarm."""
    try:
        from job_tickets.models import MobileDeviceToken

        recipient_ids = []
        if task.assigned_user_id:
            recipient_ids = [task.assigned_user_id]
        elif task.assigned_to and task.assigned_to.user_id:
            recipient_ids = [task.assigned_to.user_id]
        elif task.is_open_to_all:
            tok_qs = MobileDeviceToken.objects.filter(is_active=True)
            tok_qs = tok_qs.filter(workspace_id=task.workspace_id)
            from job_tickets.models import WebPushSubscription
            browser_ids = WebPushSubscription.objects.filter(workspace_id=task.workspace_id).values_list('user_id',flat=True)
            recipient_ids = list(set(tok_qs.values_list('user_id', flat=True)).union(browser_ids))

        if actor and actor.id in recipient_ids and len(recipient_ids) > 1:
            recipient_ids = [uid for uid in recipient_ids if uid != actor.id]
        elif actor and actor.id in recipient_ids and event_type == 'task_created':
            # Don't notify creator if they created an open pool or self task directly, unless alarm
            if not task.has_alarm:
                recipient_ids = []

        if not recipient_ids:
            return

        now = timezone.now()
        trigger_dt = task.alarm_time or task.due_date
        is_future_alarm = bool(task.has_alarm and trigger_dt and trigger_dt > now)
        is_unclaimed_pool = bool(task.is_open_to_all and not task.assigned_user_id and not task.assigned_to_id)

        # Only ring alarm immediately for an assigned task whose alarm time is ALREADY due (never for Open Pool or future alarms)
        if task.has_alarm and not is_future_alarm and not is_unclaimed_pool and trigger_dt is not None and task.status in ('open', 'in_progress'):
            channel_id = 'task_alarms_v2'
            sound = 'task_alarm'
            title = f"🔔 [TASK ALARM] {task.title}"
            push_type = 'task_alarm'
        elif task.is_open_to_all:
            channel_id = 'task_assignments_v2'
            sound = 'zyndesk_notify'
            title = f"Open Pool Task: {task.title}"
            push_type = 'task_assigned'
        else:
            channel_id = 'task_assignments_v2'
            sound = 'zyndesk_notify'
            title = f"New Task: {task.title}"
            push_type = 'task_assigned'

        desc = (task.description or '').strip()
        if desc:
            body = f"[{task.get_priority_display()}] {desc[:120]}"
        elif is_future_alarm:
            body = f"[{task.get_priority_display()}] Scheduled alarm at {timezone.localtime(trigger_dt).strftime('%d %b, %I:%M %p')}"
        else:
            body = f"Priority: {task.get_priority_display()} • Tap to open directive."

        alarm_claim = None
        if push_type == 'task_alarm':
            from job_tickets.models import Task
            stamp = timezone.now()
            claimed = Task.objects.filter(
                pk=task.pk, workspace_id=task.workspace_id, has_alarm=True,
                assigned_user_id=task.assigned_user_id, assigned_to_id=task.assigned_to_id,
                alarm_time=task.alarm_time, due_date=task.due_date,
                status__in=[Task.STATUS_OPEN, Task.STATUS_IN_PROGRESS],
                alarm_push_sent_at__isnull=True,
            ).update(alarm_push_sent_at=stamp)
            if not claimed:
                return
            alarm_claim = (task.pk, stamp)

        send_push_to_users(
            recipient_ids,
            title=title,
            body=body,
            channel_id=channel_id,
            sound=sound,
            high_priority=True,
            alarm_claim=alarm_claim,
            collapse_key=f'task_{task.id}',
            workspace_id=task.workspace_id,
            data={
                'type': push_type,
                'event_id': (f'task_{task.id}_alarm_{trigger_dt.isoformat()}' if push_type == 'task_alarm'
                             else f'task_{task.id}_{event_type}'),
                'task_id': str(task.id),
                'task_code': task.task_code or f'TSK-{task.id}',
                'has_alarm': 'true' if task.has_alarm else 'false',
                'alarm_time_iso': task.alarm_time.isoformat() if task.alarm_time else '',
                'due_date_iso': task.due_date.isoformat() if task.due_date else '',
                'is_open_to_all': 'true' if task.is_open_to_all else 'false',
                'priority': task.priority,
            },
        )
    except Exception as exc:
        logger.warning("dispatch_task_push failed: %s", exc)


def dispatch_task_message_push(task, task_msg):
    """Send FCM notification when a comment is added to a Task."""
    try:
        sender = task_msg.sender
        recipient_ids = set()
        if task.assigned_user_id:
            recipient_ids.add(task.assigned_user_id)
        if task.assigned_to and task.assigned_to.user_id:
            recipient_ids.add(task.assigned_to.user_id)
        if task.created_by_id:
            recipient_ids.add(task.created_by_id)
        if sender:
            recipient_ids.discard(sender.id)

        if not recipient_ids:
            return

        sender_name = (sender.get_full_name() or sender.username) if sender else 'Team'
        send_push_to_users(
            list(recipient_ids),
            title=f"{sender_name} on Task #{task.task_code or task.id}",
            body=(task_msg.body or 'Updated directive').strip()[:140],
            channel_id='task_assignments_v2',
            sound='zyndesk_notify',
            collapse_key=f'task_msg_{task.id}',
            workspace_id=task.workspace_id,
            data={
                'type': 'task_message',
                'event_id': f'task_msg_{task_msg.id}',
                'task_id': str(task.id),
            },
        )
    except Exception as exc:
        logger.warning("dispatch_task_message_push failed: %s", exc)


def dispatch_job_push(job, *, event_type='job_assigned', body_override=None):
    """Send FCM notification to the technician assigned to a JobTicket."""
    try:
        if not job or not job.assigned_to or not job.assigned_to.user_id:
            return

        device = f"{job.device_type} {job.device_brand or ''}".strip() or 'Repair Device'
        title = f"New Job Assigned: {job.job_code}" if event_type == 'job_assigned' else f"Job Update: {job.job_code}"
        body = body_override or f"{device} • {job.customer_name} ({job.status})"

        send_push_to_users(
            [job.assigned_to.user_id],
            title=title,
            body=body[:160],
            channel_id='job_assignments_v2',
            sound='zyndesk_notify',
            collapse_key=f'job_{job.job_code}',
            workspace_id=job.workspace_id,
            data={
                'type': 'job_assigned',
                'event_id': f'job_{job.job_code}_{event_type}',
                'job_code': job.job_code,
                'device': device,
                'customer_name': job.customer_name or '',
                'status': job.status or '',
            },
        )
    except Exception as exc:
        logger.warning("dispatch_job_push failed: %s", exc)
