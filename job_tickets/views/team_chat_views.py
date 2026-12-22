import io
import json
import os
import re
from .sync import replay_safe, revision
from django.core.files.base import ContentFile
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST, require_GET
from django.views.decorators.csrf import csrf_exempt
from django.http import JsonResponse, HttpResponseForbidden
from django.utils import timezone
from django.db.models import Q, Max, Count
from django.contrib.auth.models import User

from job_tickets.models import (
    Task,
    TaskAuditLog,
    TaskAttachment,
    JobTicket,
    ChatChannel,
    ChannelMember,
    ChatMessage,
    MessageReadReceipt,
    TechnicianProfile,
    CompanyWorkspace,
)
from job_tickets.workspaces import get_current_workspace, collaboration_workspace, collaboration_users


def _workspace(request):
    return collaboration_workspace(request.user, get_current_workspace(request))


def _chat_thumb_name(media_name):
    """Return sibling thumbnail storage path for a chat media file."""
    if not media_name:
        return ''
    root, _ = os.path.splitext(media_name)
    return f'{root}_thumb.jpg'


def _ensure_chat_photo_thumbnail(media_file):
    """Generate and persist a lightweight JPEG thumbnail (~480px) if missing."""
    if not media_file or not getattr(media_file, 'name', ''):
        return ''
    ext = os.path.splitext(media_file.name)[1].lower()
    if ext not in ('.jpg', '.jpeg', '.png', '.webp'):
        return ''
    thumb_name = _chat_thumb_name(media_file.name)
    storage = media_file.storage
    try:
        if storage.exists(thumb_name):
            return thumb_name
        from PIL import Image, ImageOps

        with storage.open(media_file.name, 'rb') as fh:
            with Image.open(fh) as img:
                img = ImageOps.exif_transpose(img)
                if img.mode in ('RGBA', 'LA', 'P'):
                    bg = Image.new('RGB', img.size, (255, 255, 255))
                    rgba = img.convert('RGBA')
                    bg.paste(rgba, mask=rgba.split()[3])
                    img = bg
                elif img.mode != 'RGB':
                    img = img.convert('RGB')
                img.thumbnail((480, 480), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                img.save(buf, format='JPEG', quality=78, optimize=True, progressive=True)
                storage.save(thumb_name, ContentFile(buf.getvalue()))
        return thumb_name
    except Exception:
        return ''


def _has_channel_access(channel, user):
    """Check if user has permission to read/write in this channel."""
    if not user.is_superuser and collaboration_workspace(user, channel.workspace) != channel.workspace:
        return False
    if not channel.is_private:
        return True
    if user.is_superuser:
        return True
    if channel.task:
        task = channel.task
        assignee = task.get_assigned_user()
        if (task.created_by_id == user.id) or (assignee and assignee.id == user.id):
            return True
        return False
    return ChannelMember.objects.filter(channel=channel, user=user).exists()


def task_source(payload, user, workspace):
    raw = payload.get('source_message_id')
    if not raw:
        return None
    if not str(raw).isdigit():
        raise ValueError('Invalid message')
    msg = ChatMessage.objects.select_related('channel').filter(
        pk=raw, channel__workspace=workspace, is_deleted_for_everyone=False
    ).exclude(deleted_for_users=user).first()
    if not msg or not _has_channel_access(msg.channel, user):
        raise ValueError('Message unavailable')
    return msg


def _serialize_message(msg, current_user, member_read_map=None):
    """Format chat message into JSON-compatible dictionary."""
    sender_name = msg.sender.get_full_name() or msg.sender.username
    sender_initials = "".join([part[0] for part in sender_name.split() if part][:2]).upper() or msg.sender.username[:2].upper()

    # Read status computation (for outgoing messages)
    read_status = None
    if msg.sender_id == current_user.id:
        if member_read_map is not None:
            other_read_ids = list(member_read_map.values())
        else:
            other_read_ids = list(
                ChannelMember.objects.filter(channel_id=msg.channel_id)
                .exclude(user_id=msg.sender_id)
                .values_list('last_read_message_id', flat=True)
            )

        if not other_read_ids:
            read_status = 'delivered' if msg.delivered_at else 'sent'
        elif all((read_id or 0) >= msg.id for read_id in other_read_ids):
            read_status = 'read'  # Double blue check
        elif any((read_id or 0) >= msg.id for read_id in other_read_ids) or msg.delivered_at:
            read_status = 'delivered'  # Double grey check
        else:
            read_status = 'sent'  # Single grey check

    # Quoted reply serialization (skip if deleted)
    reply_payload = None
    if not msg.is_deleted_for_everyone and msg.reply_to_id and msg.reply_to and msg.reply_to.channel_id == msg.channel_id and not msg.reply_to.deleted_for_users.filter(pk=current_user.pk).exists():
        r = msg.reply_to
        reply_payload = {
            'id': r.id,
            'sender_id': r.sender_id,
            'sender_name': r.sender.get_full_name() or r.sender.username,
            'sender_username': r.sender.username,
            'text_content': 'This message was deleted' if r.is_deleted_for_everyone else ((r.text_content[:80] + '...') if len(r.text_content) > 80 else r.text_content),
            'message_type': 'deleted' if r.is_deleted_for_everyone else r.message_type,
            'file_name': '' if r.is_deleted_for_everyone else r.media_file_name,
        }

    # Mentions list
    mentioned_users = [] if msg.is_deleted_for_everyone else [u.username for u in msg.mentions.all()]
    is_mentioned = (current_user.username in mentioned_users)

    data = {
        'id': msg.id,
        'client_id': msg.client_id if msg.sender_id == current_user.id else None,
        'sender_id': msg.sender_id,
        'sender_name': sender_name,
        'sender_username': msg.sender.username,
        'sender_initials': sender_initials,
        'is_staff': msg.sender.is_staff,
        'is_me': (msg.sender_id == current_user.id),
        'is_deleted': bool(msg.is_deleted_for_everyone),
        'can_delete_everyone': bool(not msg.is_deleted_for_everyone and msg.message_type != ChatMessage.MSG_SYSTEM and (msg.sender_id == current_user.id or current_user.is_staff)),
        'message_type': 'deleted' if msg.is_deleted_for_everyone else msg.message_type,
        'text_content': ('You deleted this message' if (msg.is_deleted_for_everyone and msg.deleted_by_id == current_user.id) else 'This message was deleted') if msg.is_deleted_for_everyone else msg.text_content,
        'read_status': read_status,
        'reply_to': reply_payload,
        'mentions': mentioned_users,
        'is_mentioned': is_mentioned,
        'created_at_iso': msg.created_at.isoformat(),
        'created_at_time': timezone.localtime(msg.created_at).strftime('%I:%M %p'),
        'created_at_date': timezone.localtime(msg.created_at).strftime('%d %b %Y'),
    }

    if msg.is_deleted_for_everyone:
        return data

    # Linked task card payload
    if msg.linked_task:
        t = msg.linked_task
        assignee_user = t.get_assigned_user()
        data['task_card'] = {
            'id': t.id,
            'revision': revision(t),
            'task_code': t.task_code or f"TSK-{t.id}",
            'title': t.title,
            'description': t.description,
            'priority': t.priority,
            'priority_display': t.get_priority_display(),
            'status': t.status,
            'status_display': t.get_status_display(),
            'is_open_to_all': t.is_open_to_all,
            'assigned_name': t.get_assigned_name(),
            'assigned_user_id': assignee_user.id if assignee_user else None,
            'is_claimable': t.is_claimable,
            'is_private_chat': t.is_private_chat,
            'has_alarm': t.has_alarm,
            'is_done': (t.status == Task.STATUS_DONE),
            'resolution_notes': t.resolution_notes or '',
            'due_date_str': timezone.localtime(t.due_date).strftime('%d %b %Y, %I:%M %p') if t.due_date else None,
            'job_reference': {
                'id': t.job_reference.id,
                'job_code': t.job_reference.job_code,
                'customer_name': t.job_reference.customer_name,
            } if t.job_reference else None,
        }

    # Media attachments (WhatsApp transient gateway)
    if msg.media_file_name or msg.media_file:
        media_url = msg.media_file.url if (msg.media_file and not msg.is_purged_from_transit) else ''
        thumb_url = media_url
        if media_url and msg.message_type == ChatMessage.MSG_PHOTO:
            thumb_name = _ensure_chat_photo_thumbnail(msg.media_file)
            if thumb_name:
                try:
                    thumb_url = msg.media_file.storage.url(thumb_name)
                except Exception:
                    thumb_url = media_url
        data['media'] = {
            'file_name': msg.media_file_name,
            'file_size': msg.media_file_size,
            'duration_seconds': msg.media_duration_seconds,
            'media_url': media_url,
            'thumb_url': thumb_url,
            'is_purged': msg.is_purged_from_transit,
            'expires_at_iso': msg.media_expires_at.isoformat() if msg.media_expires_at else None,
        }

    return data


@login_required
def team_chat_dashboard(request):
    """
    Unified Team Workplace Chat & Task Collaboration Center.
    Accessible to all logged in users (staff & technicians).
    """
    workspace = _workspace(request)
    group_channel = ChatChannel.get_or_create_workspace_group(workspace)

    # Ensure current user is a registered member of group channel
    ChannelMember.objects.get_or_create(channel=group_channel, user=request.user)

    # Team members in this workspace (excluding current user)
    workspace_users = collaboration_users(workspace).exclude(pk=request.user.pk).order_by('first_name', 'username')

    # Direct Message (1-on-1) Channels & Unread counts mapped by user
    dm_channels_qs = ChatChannel.objects.filter(
        channel_type=ChatChannel.CHANNEL_TYPE_DIRECT,
        workspace=workspace, members__user=request.user,
    ).prefetch_related('members__user')

    user_dm_map = {}
    for dm in dm_channels_qs:
        mem = ChannelMember.objects.filter(channel=dm, user=request.user).first()
        last_id = mem.last_read_message_id if mem else 0
        unread = dm.messages.filter(id__gt=last_id).exclude(sender=request.user).exclude(deleted_for_users=request.user).filter(is_deleted_for_everyone=False).count()
        other_user = None
        for m in dm.members.all():
            if m.user_id != request.user.id:
                other_user = m.user
                break
        if other_user:
            user_dm_map[other_user.id] = {
                'channel_id': dm.id,
                'channel_name': other_user.get_full_name() or other_user.username,
                'unread_count': unread,
            }

    team_members = []
    for u in workspace_users:
        dm_info = user_dm_map.get(u.id, {})
        team_members.append({
            'user': u,
            'id': u.id,
            'username': u.username,
            'full_name': u.get_full_name() or u.username,
            'initial': (u.first_name[:1] if u.first_name else u.username[:1]).upper(),
            'is_staff': u.is_staff,
            'channel_id': dm_info.get('channel_id'),
            'unread_count': dm_info.get('unread_count', 0),
        })

    # Tasks for filtering sidebar
    task_qs = Task.objects.filter(workspace=workspace)
    task_qs = task_qs.select_related('assigned_user', 'assigned_to__user', 'created_by', 'job_reference').prefetch_related('attachments')

    # Open Pool Tasks (only unassigned and unclaimed)
    open_pool_tasks = task_qs.filter(
        assigned_user__isnull=True,
        assigned_to__isnull=True,
        claimed_at__isnull=True,
        status__in=[Task.STATUS_OPEN, Task.STATUS_IN_PROGRESS]
    ).order_by('-created_at')

    # My Tasks (assigned to current user)
    my_tasks = task_qs.filter(
        Q(assigned_user=request.user) | Q(assigned_to__user=request.user),
        status__in=[Task.STATUS_OPEN, Task.STATUS_IN_PROGRESS]
    ).order_by('-created_at')

    # Tasks specifically assigned by current user to other team members
    assigned_tasks = task_qs.filter(
        created_by=request.user,
        status__in=[Task.STATUS_OPEN, Task.STATUS_IN_PROGRESS]
    ).filter(
        Q(assigned_user__isnull=False) | Q(assigned_to__isnull=False)
    ).exclude(
        Q(assigned_user=request.user) | Q(assigned_to__user=request.user)
    ).order_by('-created_at')

    # Completed / Done tasks (listed in place of All Tasks)
    done_tasks = task_qs.filter(
        status=Task.STATUS_DONE
    ).order_by('-completed_at', '-updated_at', '-created_at')

    # Repair job tickets for linking (supports both workspace-scoped and standalone instances)
    job_qs = JobTicket.objects.filter(workspace=workspace)
    active_jobs = job_qs.order_by('-created_at')[:100]

    # Calculate unread counts
    membership = ChannelMember.objects.filter(channel=group_channel, user=request.user).first()
    last_read_id = membership.last_read_message_id if membership else 0
    group_unread_count = group_channel.messages.filter(id__gt=last_read_id).exclude(sender=request.user).exclude(deleted_for_users=request.user).filter(is_deleted_for_everyone=False).count()

    context = {
        'workspace': workspace,
        'group_channel': group_channel,
        'team_members': team_members,
        'open_pool_tasks': open_pool_tasks,
        'my_tasks': my_tasks,
        'assigned_tasks': assigned_tasks,
        'done_tasks': done_tasks,
        'active_tasks': done_tasks,
        'open_pool_count': open_pool_tasks.count(),
        'my_tasks_count': my_tasks.count(),
        'assigned_count': assigned_tasks.count(),
        'done_count': done_tasks.count(),
        'all_count': done_tasks.count(),
        'group_unread_count': group_unread_count,
        'workspace_users': workspace_users,
        'active_jobs': active_jobs,
    }
    return render(request, 'job_tickets/team_chat_dashboard.html', context)


@csrf_exempt
@login_required
def chat_dm_channel_api(request, user_id):
    """Get or create 1-on-1 DM channel between current user and target user."""
    target_user = get_object_or_404(collaboration_users(_workspace(request)), id=user_id)
    if target_user.id == request.user.id:
        return JsonResponse({'error': 'Cannot start a DM with yourself.'}, status=400)
    
    workspace = _workspace(request)
    dm_channel = ChatChannel.get_or_create_dm_channel(request.user, target_user, workspace=workspace)
    partner_name = target_user.get_full_name() or target_user.username

    return JsonResponse({
        'ok': True,
        'channel_id': dm_channel.id,
        'channel_name': partner_name,
        'channel_type': 'direct',
        'is_private': True,
        'partner_id': target_user.id,
        'partner_initials': "".join([p[0] for p in partner_name.split() if p][:2]).upper() or partner_name[:2].upper(),
    })


@login_required
@require_GET
def chat_messages_api(request, channel_id):
    """Retrieve messages for a channel with incremental polling (after_id) and history pagination (before_id)."""
    channel = get_object_or_404(ChatChannel, id=channel_id)
    if channel.workspace_id != getattr(_workspace(request), "pk", None) or not _has_channel_access(channel, request.user):
        return JsonResponse({'error': 'Access denied to this channel.'}, status=403)

    try:
        after_id = max(0, int(request.GET.get('after_id', 0) or 0))
    except (TypeError, ValueError):
        after_id = 0
    try:
        before_id = max(0, int(request.GET.get('before_id', 0) or 0))
    except (TypeError, ValueError):
        before_id = 0
    try:
        limit = min(max(1, int(request.GET.get('limit', 40) or 40)), 100)
    except (TypeError, ValueError):
        limit = 40

    qs = (
        channel.messages
        .exclude(deleted_for_users=request.user)
        .select_related(
            'sender', 'linked_task', 'linked_task__assigned_user',
            'linked_task__assigned_to__user', 'reply_to', 'reply_to__sender'
        )
        .prefetch_related('mentions')
    )
    has_more = False
    if after_id > 0:
        messages = list(qs.filter(id__gt=after_id).order_by('id')[:limit])
    elif before_id > 0:
        older_batch = list(qs.filter(id__lt=before_id).order_by('-id')[:limit + 1])
        has_more = len(older_batch) > limit
        messages = older_batch[:limit]
        messages.reverse()
    else:
        initial_batch = list(qs.order_by('-id')[:limit + 1])
        has_more = len(initial_batch) > limit
        messages = initial_batch[:limit]
        messages.reverse()

    # Update user's read receipt (skip when paginating older history)
    if messages and before_id == 0:
        max_id = max(m.id for m in messages)
        ChannelMember.advance_read(channel, request.user, max_id)
        new_receipts = [
            MessageReadReceipt(message=m, user=request.user)
            for m in messages if m.sender_id != request.user.id
        ]
        if new_receipts:
            MessageReadReceipt.objects.bulk_create(new_receipts, ignore_conflicts=True)

    member_read_map = dict(
        ChannelMember.objects.filter(channel=channel)
        .exclude(user=request.user)
        .values_list('user_id', 'last_read_message_id')
    )
    deleted_ids = list(
        channel.messages.filter(is_deleted_for_everyone=True)
        .order_by('-id')
        .values_list('id', flat=True)[:100]
    )
    hidden_ids = list(
        channel.messages.filter(deleted_for_users=request.user)
        .order_by('-id')
        .values_list('id', flat=True)[:100]
    )
    serialized = [_serialize_message(m, request.user, member_read_map=member_read_map) for m in messages]
    return JsonResponse({
        'ok': True,
        'channel_id': channel.id,
        'channel_name': channel.get_display_name_for(request.user),
        'channel_type': channel.channel_type,
        'is_private': channel.is_private,
        'messages': serialized,
        'has_more': has_more,
        'deleted_message_ids': deleted_ids,
        'hidden_message_ids': hidden_ids,
        'member_reads': {str(k): (v or 0) for k, v in member_read_map.items()},
    })


@csrf_exempt
@login_required
@require_POST
@replay_safe
def chat_send_message_api(request, channel_id):
    """Post a message (text, voice note, photo, document, task card, reply) into a channel."""
    channel = get_object_or_404(ChatChannel, id=channel_id)
    if channel.workspace_id != getattr(_workspace(request), "pk", None) or not _has_channel_access(channel, request.user):
        return JsonResponse({'error': 'Access denied to this channel.'}, status=403)

    msg_type = (request.POST.get('message_type') or ChatMessage.MSG_TEXT).strip()
    text_content = (request.POST.get('text_content') or '').strip()
    linked_task_id = request.POST.get('linked_task_id')
    reply_to_id = request.POST.get('reply_to_id')
    media_file = request.FILES.get('media_file')
    duration_sec = int(request.POST.get('duration_seconds') or 0)

    linked_task = None
    if linked_task_id:
        try:
            linked_task = Task.objects.get(id=int(linked_task_id), workspace=channel.workspace)
        except (Task.DoesNotExist, ValueError):
            pass

    reply_to = None
    if reply_to_id:
        try:
            reply_to = channel.messages.exclude(deleted_for_users=request.user).filter(id=int(reply_to_id), is_deleted_for_everyone=False).first()
        except (ValueError, TypeError):
            reply_to = None

    if not text_content and not media_file and not linked_task:
        return JsonResponse({'error': 'Message cannot be empty.'}, status=400)

    file_name = ''
    file_size = 0
    if media_file:
        file_name = media_file.name
        file_size = media_file.size
        if not msg_type or msg_type == ChatMessage.MSG_TEXT:
            if media_file.content_type.startswith('audio/'):
                msg_type = ChatMessage.MSG_VOICE
            elif media_file.content_type.startswith('image/'):
                msg_type = ChatMessage.MSG_PHOTO
            else:
                msg_type = ChatMessage.MSG_DOCUMENT

    # Extract @mentions from message text
    mentioned_users = []
    if text_content:
        usernames = set(re.findall(r'@([a-zA-Z0-9_\.\-]+)', text_content))
        if usernames:
            mentioned_users = list(collaboration_users(channel.workspace).filter(username__in=usernames))

    client_id = request.POST.get('client_id') or None
    if client_id and not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', str(client_id)):
        return JsonResponse({'error': 'Invalid send identifier'}, status=400)
    if msg_type not in {'text', 'voice', 'photo', 'document', 'task_card'}:
        return JsonResponse({'error': 'Invalid message type'}, status=400)
    if media_file and media_file.size > 25 * 1024 * 1024:
        return JsonResponse({'error': 'Upload exceeds 25 MB'}, status=413)
    fields = dict(
        message_type=msg_type,
        text_content=text_content,
        reply_to=reply_to,
        delivered_at=timezone.now(),
        linked_task=linked_task,
        media_file=media_file,
        media_file_name=file_name,
        media_file_size=file_size,
        media_duration_seconds=duration_sec,
    )
    if client_id:
        msg, created = ChatMessage.objects.get_or_create(
            channel=channel, sender=request.user, client_id=client_id, defaults=fields)
        if not created:
            if msg.deleted_for_users.filter(pk=request.user.pk).exists():
                return JsonResponse({'error': 'Message unavailable'}, status=409)
            return JsonResponse({'ok': True, 'message': _serialize_message(msg, request.user)})
    else:
        msg = ChatMessage.objects.create(channel=channel, sender=request.user, **fields)

    if msg.message_type == ChatMessage.MSG_PHOTO and msg.media_file:
        _ensure_chat_photo_thumbnail(msg.media_file)

    if mentioned_users:
        msg.mentions.set(mentioned_users)

    # Update sender read receipt
    ChannelMember.advance_read(channel, request.user, msg.id)

    return JsonResponse({
        'ok': True,
        'message': _serialize_message(msg, request.user)
    })


@login_required
@require_GET
def message_info_api(request, message_id):
    """Retrieve detailed delivery, sent, and per-member read receipt timeline for a message."""
    msg = get_object_or_404(
        ChatMessage.objects.select_related('channel', 'sender').prefetch_related('mentions'),
        id=message_id
    )
    if msg.channel.workspace_id != getattr(_workspace(request), "pk", None) or not _has_channel_access(msg.channel, request.user):
        return JsonResponse({'error': 'Access denied to this message.'}, status=403)

    receipts_qs = MessageReadReceipt.objects.filter(message=msg).select_related('user').order_by('read_at')
    read_users = {}
    for r in receipts_qs:
        read_users[r.user_id] = {
            'user_id': r.user.id,
            'username': r.user.username,
            'full_name': r.user.get_full_name() or r.user.username,
            'initial': (r.user.first_name[:1] if r.user.first_name else r.user.username[:1]).upper(),
            'read_at_time': timezone.localtime(r.read_at).strftime('%d %b %Y, %I:%M %p'),
        }

    members = ChannelMember.objects.filter(
        channel=msg.channel,
        last_read_message_id__gte=msg.id
    ).exclude(user=msg.sender).select_related('user')
    for m in members:
        if m.user_id not in read_users:
            read_users[m.user_id] = {
                'user_id': m.user.id,
                'username': m.user.username,
                'full_name': m.user.get_full_name() or m.user.username,
                'initial': (m.user.first_name[:1] if m.user.first_name else m.user.username[:1]).upper(),
                'read_at_time': timezone.localtime(m.last_read_at).strftime('%d %b %Y, %I:%M %p'),
            }

    all_channel_members = ChannelMember.objects.filter(channel=msg.channel).exclude(user=msg.sender).select_related('user')
    delivered_list = []
    for cm in all_channel_members:
        if cm.user_id not in read_users:
            delivered_list.append({
                'user_id': cm.user.id,
                'username': cm.user.username,
                'full_name': cm.user.get_full_name() or cm.user.username,
                'initial': (cm.user.first_name[:1] if cm.user.first_name else cm.user.username[:1]).upper(),
                'delivered_at_time': timezone.localtime(msg.delivered_at or msg.created_at).strftime('%d %b %Y, %I:%M %p'),
            })

    read_list = list(read_users.values())

    return JsonResponse({
        'ok': True,
        'message_id': msg.id,
        'sender_username': msg.sender.username,
        'text_content': msg.text_content,
        'message_type': msg.message_type,
        'sent_at_time': timezone.localtime(msg.created_at).strftime('%d %b %Y, %I:%M:%S %p'),
        'delivered_at_time': timezone.localtime(msg.delivered_at or msg.created_at).strftime('%d %b %Y, %I:%M:%S %p'),
        'read_by': read_list,
        'delivered_to': delivered_list,
        'total_readers': len(read_list),
        'total_recipients': all_channel_members.count(),
    })


def perform_chat_message_delete(msg, user, scope='me'):
    """Shared handler for Delete for Me / Delete for Everyone across web & mobile chat."""
    clean_scope = (scope or 'me').strip().lower()
    if clean_scope not in ('me', 'everyone'):
        return None, ('Invalid delete scope.', 400)

    if clean_scope == 'everyone':
        if msg.message_type == ChatMessage.MSG_SYSTEM:
            return None, ('System messages cannot be deleted for everyone.', 400)
        if msg.sender_id != user.id and not user.is_staff:
            return None, ('You can only delete your own messages for everyone.', 403)

        if not msg.is_deleted_for_everyone:
            if msg.media_file:
                try:
                    thumb_name = _chat_thumb_name(msg.media_file.name)
                    if thumb_name and msg.media_file.storage.exists(thumb_name):
                        msg.media_file.storage.delete(thumb_name)
                except Exception:
                    pass
                try:
                    msg.media_file.delete(save=False)
                except Exception:
                    pass
            msg.is_deleted_for_everyone = True
            msg.deleted_at = timezone.now()
            msg.deleted_by = user
            msg.text_content = ''
            msg.media_file = None
            msg.media_file_name = ''
            msg.media_file_size = 0
            msg.media_duration_seconds = 0
            msg.linked_task = None
            msg.save(update_fields=[
                'is_deleted_for_everyone', 'deleted_at', 'deleted_by',
                'text_content', 'media_file', 'media_file_name',
                'media_file_size', 'media_duration_seconds', 'linked_task',
            ])
        return _serialize_message(msg, user), None

    msg.deleted_for_users.add(user)
    return None, None


@csrf_exempt
@login_required
@require_POST
def chat_delete_message_api(request, message_id):
    """Delete a chat message for the current user or for everyone in the channel."""
    msg = get_object_or_404(ChatMessage.objects.select_related('channel'), id=message_id)
    if msg.channel.workspace_id != getattr(_workspace(request), "pk", None) or not _has_channel_access(msg.channel, request.user):
        return JsonResponse({'ok': False, 'error': 'Access denied.'}, status=403)

    scope = request.POST.get('scope')
    if not scope and 'application/json' in (request.content_type or ''):
        try:
            payload = json.loads((request.body or b'{}').decode('utf-8'))
            scope = payload.get('scope')
        except (ValueError, json.JSONDecodeError, UnicodeDecodeError):
            scope = 'me'

    serialized, err = perform_chat_message_delete(msg, request.user, scope=scope or 'me')
    if err:
        return JsonResponse({'ok': False, 'error': err[0]}, status=err[1])

    return JsonResponse({
        'ok': True,
        'message_id': msg.id,
        'scope': (scope or 'me').lower(),
        'message': serialized,
    })


@login_required
@require_GET
def task_detail_api(request, task_id):
    """Retrieve full task details, activity logs, and actionable permissions."""
    workspace = _workspace(request)
    task_qs = Task.objects.filter(workspace=workspace)
    task = get_object_or_404(task_qs, id=task_id)

    assignee = task.get_assigned_user()
    is_assignee = bool(assignee and assignee.id == request.user.id)
    is_creator = bool(task.created_by_id == request.user.id)
    is_privileged = request.user.is_staff or is_creator or is_assignee

    task_channel = task.chat_channels.filter(channel_type=ChatChannel.CHANNEL_TYPE_TASK_PRIVATE).first()

    audit_logs = []
    for log in task.audit_logs.select_related('actor').order_by('-created_at')[:20]:
        actor_name = log.actor.get_full_name() or log.actor.username if log.actor else 'System'
        audit_logs.append({
            'action': log.action,
            'action_display': log.get_action_display(),
            'actor_name': actor_name,
            'description': log.description,
            'created_at_time': timezone.localtime(log.created_at).strftime('%d %b %Y, %I:%M %p'),
        })

    attachments = []
    for att in task.attachments.all():
        attachments.append({
            'id': att.id,
            'file_name': att.file_name or (att.file.name.split('/')[-1] if att.file else 'Attachment'),
            'file_url': att.file.url if att.file else '',
            'file_size': att.file_size,
            'uploaded_by': att.uploaded_by.get_full_name() or att.uploaded_by.username if att.uploaded_by else 'Staff',
        })

    job_ref_data = None
    if task.job_reference:
        jr = task.job_reference
        job_ref_data = {
            'id': jr.id,
            'job_code': jr.job_code,
            'customer_name': jr.customer_name,
            'device': f"{jr.device_brand} {jr.device_model or jr.device_type}".strip(),
            'status': jr.status,
            'url': f"/jobs/{jr.id}/",
        }

    return JsonResponse({
        'ok': True,
        'task': {
            'id': task.id,
            'revision': revision(task),
            'task_code': task.task_code or f"TSK-{task.id}",
            'title': task.title,
            'description': task.description or '',
            'priority': task.priority,
            'priority_display': task.get_priority_display(),
            'status': task.status,
            'status_display': task.get_status_display(),
            'is_open_to_all': task.is_open_to_all,
            'is_claimable': task.is_claimable,
            'assigned_name': task.get_assigned_name(),
            'assigned_user_id': assignee.id if assignee else None,
            'created_by_name': task.created_by.get_full_name() or task.created_by.username if task.created_by else 'System',
            'created_at_str': timezone.localtime(task.created_at).strftime('%d %b %Y, %I:%M %p'),
            'due_date_str': timezone.localtime(task.due_date).strftime('%d %b %Y, %I:%M %p') if task.due_date else 'Open schedule',
            'completed_at_str': timezone.localtime(task.completed_at).strftime('%d %b %Y, %I:%M %p') if task.completed_at else None,
            'has_alarm': task.has_alarm,
            'alarm_time_str': timezone.localtime(task.alarm_time).strftime('%d %b %Y, %I:%M %p') if task.alarm_time else None,
            'alarm_time_iso': timezone.localtime(task.alarm_time).strftime('%Y-%m-%dT%H:%M') if task.alarm_time else '',
            'due_date_iso': timezone.localtime(task.due_date).strftime('%Y-%m-%dT%H:%M') if task.due_date else '',
            'can_manage_alarm': (task.status not in [Task.STATUS_DONE, Task.STATUS_CANCELLED] and is_privileged),
            'is_private_chat': task.is_private_chat,
            'channel_id': task_channel.id if task_channel else None,
            'channel_name': task_channel.name if task_channel else None,
            'can_claim': task.is_claimable,
            'can_complete': (task.status not in [Task.STATUS_DONE, Task.STATUS_CANCELLED] and is_privileged),
            'can_unable_to_complete': (task.status not in [Task.STATUS_DONE, Task.STATUS_CANCELLED] and is_privileged),
            'can_reassign': is_privileged,
            'can_release': (is_privileged and not task.is_open_to_all and task.status not in [Task.STATUS_DONE, Task.STATUS_CANCELLED]),
            'job_reference': job_ref_data,
            'attachments': attachments,
            'resolution_notes': task.resolution_notes or '',
            'audit_logs': audit_logs,
        }
    })


@csrf_exempt
@login_required
@require_POST
@replay_safe
def task_complete_api(request, task_id):
    """Mark a task as completed."""
    workspace = _workspace(request)
    task_qs = Task.objects.filter(workspace=workspace)
    task = get_object_or_404(task_qs, id=task_id)

    assignee = task.get_assigned_user()
    if not (request.user.is_staff or task.created_by_id == request.user.id or (assignee and assignee.id == request.user.id)):
        return JsonResponse({'error': 'Permission denied to complete this task.'}, status=403)

    note = (request.POST.get('note') or '').strip()
    task.complete_by_user(request.user, note=note)

    # Broadcast system completion message
    group_channel = ChatChannel.get_or_create_workspace_group(workspace)
    ChatMessage.objects.create(
        channel=group_channel,
        sender=request.user,
        message_type=ChatMessage.MSG_SYSTEM,
        text_content=f"✅ @{request.user.username} marked Task #{task.task_code} as COMPLETED! 🎉",
        linked_task=task,
    )

    for pc in task.chat_channels.filter(channel_type=ChatChannel.CHANNEL_TYPE_TASK_PRIVATE):
        ChatMessage.objects.create(
            channel=pc,
            sender=request.user,
            message_type=ChatMessage.MSG_SYSTEM,
            text_content=f"✅ Task marked as COMPLETED by @{request.user.username}.",
            linked_task=task,
        )

    return JsonResponse({
        'ok': True,
        'task_id': task.id,
        'task_code': task.task_code,
        'status': task.status,
        'status_display': task.get_status_display(),
    })


@csrf_exempt
@login_required
@require_POST
@replay_safe
def task_unable_to_complete_api(request, task_id):
    """Mark a task as unable to complete with an explanation reason."""
    workspace = _workspace(request)
    task_qs = Task.objects.filter(workspace=workspace)
    task = get_object_or_404(task_qs, id=task_id)

    assignee = task.get_assigned_user()
    if not (request.user.is_staff or task.created_by_id == request.user.id or (assignee and assignee.id == request.user.id)):
        return JsonResponse({'error': 'Permission denied to update this task.'}, status=403)

    reason = (request.POST.get('reason') or '').strip()
    if not reason:
        return JsonResponse({'error': 'Please enter a reason or explanation why this task could not be completed.'}, status=400)

    task.mark_unable_to_complete(request.user, reason=reason)

    # Broadcast system notification to workspace group stream
    group_channel = ChatChannel.get_or_create_workspace_group(workspace)
    ChatMessage.objects.create(
        channel=group_channel,
        sender=request.user,
        message_type=ChatMessage.MSG_SYSTEM,
        text_content=f"⚠️ @{request.user.username} marked Task #{task.task_code} as UNABLE TO COMPLETE. Reason: {reason}",
        linked_task=task,
    )

    return JsonResponse({
        'ok': True,
        'task_id': task.id,
        'task_code': task.task_code,
        'status': task.status,
        'status_display': 'Unable to Complete',
        'resolution_notes': task.resolution_notes,
    })


@csrf_exempt
@login_required
@require_POST
def task_claim_api(request, task_id):
    """Claim an open pool task for the logged-in user."""
    workspace = _workspace(request)
    task_qs = Task.objects.filter(workspace=workspace)
    task = get_object_or_404(task_qs, id=task_id)

    if not task.is_claimable:
        return JsonResponse({'error': 'This task is already claimed or no longer available.'}, status=400)

    if not task.claim(request.user):
        return JsonResponse({'error': 'Task already claimed.'}, status=409)

    # Ensure claiming user is added as member to task's private thread if one exists
    for pc in task.chat_channels.all():
        ChannelMember.objects.get_or_create(channel=pc, user=request.user)

    # Broadcast system message to workspace group chat
    group_channel = ChatChannel.get_or_create_workspace_group(workspace)
    ChatMessage.objects.create(
        channel=group_channel,
        sender=request.user,
        message_type=ChatMessage.MSG_SYSTEM,
        text_content=f"📢 @{request.user.username} claimed Task #{task.task_code}: {task.title}",
        linked_task=task,
    )

    return JsonResponse({
        'ok': True,
        'task_id': task.id,
        'task_code': task.task_code,
        'title': task.title,
        'status': task.status,
        'status_display': task.get_status_display(),
        'assigned_name': task.get_assigned_name(),
        'claimed_by': request.user.username,
        'has_alarm': task.has_alarm,
    })


@csrf_exempt
@login_required
@require_POST
def task_release_api(request, task_id):
    """Release a task back to the open pool."""
    workspace = _workspace(request)
    task_qs = Task.objects.filter(workspace=workspace)
    task = get_object_or_404(task_qs, id=task_id)

    assignee = task.get_assigned_user()
    if not (request.user.is_staff or task.created_by_id == request.user.id or (assignee and assignee.id == request.user.id)):
        return JsonResponse({'error': 'Permission denied to release this task.'}, status=403)

    task.release_to_pool(request.user)

    group_channel = ChatChannel.get_or_create_workspace_group(workspace)
    ChatMessage.objects.create(
        channel=group_channel,
        sender=request.user,
        message_type=ChatMessage.MSG_SYSTEM,
        text_content=f"🔓 @{request.user.username} released Task #{task.task_code} back to Open Pool",
        linked_task=task,
    )

    return JsonResponse({
        'ok': True,
        'task_id': task.id,
        'task_code': task.task_code,
        'status': task.status,
        'assigned_name': task.get_assigned_name(),
    })


@csrf_exempt
@login_required
@require_POST
@replay_safe
def task_reassign_api(request, task_id):
    """Reassign task to another team member."""
    workspace = _workspace(request)
    task_qs = Task.objects.filter(workspace=workspace)
    task = get_object_or_404(task_qs, id=task_id)

    assignee = task.get_assigned_user()
    if not (request.user.is_staff or task.created_by_id == request.user.id or (assignee and assignee.id == request.user.id)):
        return JsonResponse({'error': 'Permission denied to reassign this task.'}, status=403)

    new_user_id = request.POST.get('assigned_user_id')
    if not new_user_id:
        return JsonResponse({'error': 'Please select a team member to assign.'}, status=400)

    new_user = get_object_or_404(collaboration_users(workspace), id=new_user_id)
    task.reassign(new_user, request.user)

    # Ensure new assignee is added to private threads
    for pc in task.chat_channels.all():
        ChannelMember.objects.get_or_create(channel=pc, user=new_user)

    group_channel = ChatChannel.get_or_create_workspace_group(workspace)
    ChatMessage.objects.create(
        channel=group_channel,
        sender=request.user,
        message_type=ChatMessage.MSG_SYSTEM,
        text_content=f"🔄 @{request.user.username} reassigned Task #{task.task_code} to @{new_user.username}",
        linked_task=task,
    )

    try:
        from ..services.fcm_service import dispatch_task_push
        dispatch_task_push(task, event_type='task_reassigned', actor=request.user)
    except Exception:
        pass

    return JsonResponse({
        'ok': True,
        'task_id': task.id,
        'task_code': task.task_code,
        'assigned_name': task.get_assigned_name(),
    })


@csrf_exempt
@login_required
@require_POST
@replay_safe
def task_update_alarm_api(request, task_id):
    """
    Update or reschedule the alarm date & time for a task.
    Allowed for the assigned user, task creator, or staff members.
    """
    workspace = _workspace(request)
    task_qs = Task.objects.filter(workspace=workspace)
    task = get_object_or_404(task_qs, id=task_id)

    assignee = task.get_assigned_user()
    is_assignee = bool(assignee and assignee.id == request.user.id)
    is_creator = bool(task.created_by_id == request.user.id)
    is_privileged = bool(request.user.is_staff or is_creator or is_assignee)

    if not is_privileged:
        return JsonResponse({'ok': False, 'error': 'Permission denied. Only assigned members, creator, or staff can change alarm settings.'}, status=403)

    if task.status in [Task.STATUS_DONE, Task.STATUS_CANCELLED]:
        return JsonResponse({'ok': False, 'error': 'Cannot alter alarm on a completed or cancelled task.'}, status=400)

    has_alarm = request.POST.get('has_alarm') in ['true', '1', 'on', True]
    alarm_time_str = (request.POST.get('alarm_time') or '').strip()
    new_alarm_time = None

    if has_alarm:
        if alarm_time_str:
            try:
                from django.utils.dateparse import parse_datetime
                new_alarm_time = parse_datetime(alarm_time_str)
                if not new_alarm_time:
                    new_alarm_time = timezone.datetime.fromisoformat(alarm_time_str)
                if new_alarm_time and timezone.is_naive(new_alarm_time):
                    new_alarm_time = timezone.make_aware(new_alarm_time)
            except Exception:
                new_alarm_time = None

        if not new_alarm_time:
            new_alarm_time = task.due_date or timezone.now()

        task.has_alarm = True
        task.alarm_time = new_alarm_time
        time_display = timezone.localtime(new_alarm_time).strftime('%d %b %Y, %I:%M %p')
        action_desc = f"Alarm rescheduled to {time_display}."
    else:
        task.has_alarm = False
        task.alarm_time = None
        action_desc = "Alarm alert turned off."

    task.save(update_fields=['has_alarm', 'alarm_time', 'updated_at'])

    TaskAuditLog.objects.create(
        task=task,
        actor=request.user,
        action=TaskAuditLog.ACTION_STATUS_CHANGED,
        description=f"@{request.user.username}: {action_desc}",
        new_values={
            'has_alarm': task.has_alarm,
            'alarm_time': timezone.localtime(task.alarm_time).isoformat() if task.alarm_time else None,
        }
    )

    return JsonResponse({
        'ok': True,
        'has_alarm': task.has_alarm,
        'alarm_time_str': timezone.localtime(task.alarm_time).strftime('%d %b %Y, %I:%M %p') if task.alarm_time else None,
        'alarm_time_iso': timezone.localtime(task.alarm_time).strftime('%Y-%m-%dT%H:%M') if task.alarm_time else '',
        'message': action_desc,
    })


@csrf_exempt
@login_required
@require_POST
@replay_safe
def task_create_chat_api(request):
    """
    Create a new task directly from chat or quick modal.
    Accessible to anyone: Staff or Technicians!
    Supports sound alarm alerts and private discussion threads.
    """
    try:
        workspace = _workspace(request)
        try:
            source = task_source(request.POST, request.user, workspace)
        except ValueError:
            return JsonResponse({'ok': False, 'error': 'Message unavailable'}, status=400)


        title = (request.POST.get('title') or '').strip()
        if not title:
            return JsonResponse({'ok': False, 'error': 'Task title is required.'}, status=400)

        description = (request.POST.get('description') or '').strip()
        priority = (request.POST.get('priority') or Task.PRIORITY_MEDIUM).strip().lower()
        if priority not in dict(Task.PRIORITY_CHOICES):
            priority = Task.PRIORITY_MEDIUM

        assignment_type = request.POST.get('assignment_type', 'open')
        assigned_user_id = request.POST.get('assigned_user_id')
        is_private_chat = (request.POST.get('is_private_chat') in ['true', '1', 'on', True])
        has_alarm = (request.POST.get('has_alarm') in ['true', '1', 'on', True])

        due_date_str = request.POST.get('due_date')
        due_date = None
        if due_date_str:
            try:
                from django.utils.dateparse import parse_datetime
                due_date = parse_datetime(due_date_str)
                if not due_date:
                    due_date = timezone.datetime.fromisoformat(due_date_str)
                if due_date and timezone.is_naive(due_date):
                    due_date = timezone.make_aware(due_date)
            except Exception:
                due_date = None

        alarm_time = None
        if has_alarm:
            alarm_time_str = request.POST.get('alarm_time')
            if alarm_time_str:
                try:
                    from django.utils.dateparse import parse_datetime
                    alarm_time = parse_datetime(alarm_time_str)
                    if not alarm_time:
                        alarm_time = timezone.datetime.fromisoformat(alarm_time_str)
                    if alarm_time and timezone.is_naive(alarm_time):
                        alarm_time = timezone.make_aware(alarm_time)
                except Exception:
                    alarm_time = None
            if not alarm_time:
                alarm_time = due_date

        assigned_user = None
        assigned_to = None
        is_open_to_all = True

        if assignment_type == 'specific' and assigned_user_id:
            try:
                assigned_user = collaboration_users(workspace).get(id=int(assigned_user_id))
                is_open_to_all = False
                if hasattr(assigned_user, 'technician_profile'):
                    assigned_to = assigned_user.technician_profile
            except (User.DoesNotExist, ValueError):
                return JsonResponse({'error': 'Invalid assignee'}, status=400)

        # Linked Repair Job Ticket (optional)
        job_reference = None
        job_ref_id = request.POST.get('job_reference_id')
        if job_ref_id:
            try:
                job_reference = JobTicket.objects.filter(id=int(job_ref_id), workspace=workspace).first()
            except (ValueError, TypeError):
                job_reference = None

        task = Task.objects.create(
            workspace=workspace,
            title=title,
            description=description,
            priority=priority,
            due_date=due_date,
            has_alarm=has_alarm,
            alarm_time=alarm_time,
            is_open_to_all=is_open_to_all,
            is_private_chat=False,
            assigned_user=assigned_user,
            assigned_to=assigned_to,
            created_by=request.user,
            job_reference=job_reference,
        )

        # Handle multiple file attachments
        files = request.FILES.getlist('attachments')
        for f in files:
            TaskAttachment.objects.create(
                task=task,
                file=f,
                file_name=f.name,
                file_size=f.size,
                uploaded_by=request.user,
            )

        TaskAuditLog.objects.create(
            task=task,
            actor=request.user,
            action=TaskAuditLog.ACTION_CREATED,
            description=f"Task #{task.task_code} created by @{request.user.username}." + (f" Linked to Job #{job_reference.job_code}." if job_reference else ""),
            new_values={
                'title': task.title,
                'priority': task.priority,
                'is_open_to_all': task.is_open_to_all,
                'assigned_to': task.get_assigned_name(),
                'has_alarm': task.has_alarm,
                'job_reference': job_reference.job_code if job_reference else None,
                'attachment_count': len(files),
            }
        )

        channel = source.channel if source else ChatChannel.get_or_create_workspace_group(workspace)
        assignee_str = f"to @{assigned_user.username}" if assigned_user else "to [Open Pool]"
        job_str = f" (Job: {job_reference.job_code})" if job_reference else ""
        ChatMessage.objects.create(
            channel=channel,
            sender=request.user,
            message_type=ChatMessage.MSG_TASK_CARD,
            reply_to=source,
            text_content=f"📋 New Task Assigned {assignee_str}: #{task.task_code} - {task.title}{job_str}",
            linked_task=task,
        )

        try:
            from .helpers import broadcast_task_created
            broadcast_task_created(task)
        except Exception:
            pass

        return JsonResponse({
            'ok': True,
            'task_id': task.id,
            'task_code': task.task_code,
            'title': task.title,
            'priority': task.priority,
            'status': task.status,
            'is_open_to_all': task.is_open_to_all,
            'is_private_chat': False,
            'has_alarm': task.has_alarm,
            'assigned_name': task.get_assigned_name(),
            'channel_id': channel.id,
        })
    except Exception as e:
        import traceback
        traceback.print_exc()
        return JsonResponse({'ok': False, 'error': f"Failed to create task: {str(e)}"}, status=500)


def _serialize_task_for_dashboard(t, current_user):
    """Serialize a task into JSON format for live dashboard rendering."""
    is_claimable = t.is_claimable
    alarm_str = None
    if t.has_alarm:
        if t.alarm_time:
            alarm_str = timezone.localtime(t.alarm_time).strftime('%b %d, %Y %H:%M')
        elif t.due_date:
            alarm_str = timezone.localtime(t.due_date).strftime('%b %d, %Y %H:%M')
        else:
            alarm_str = 'At Due Date'

    due_str = timezone.localtime(t.due_date).strftime('%b %d, %Y %H:%M') if t.due_date else 'Open schedule'

    job_ref = None
    if t.job_reference:
        job_ref = {
            'job_code': t.job_reference.job_code,
            'customer_name': t.job_reference.customer_name,
            'url': f"/jobs/{t.job_reference.id}/",
        }

    assigned_user = t.get_assigned_user()

    return {
        'id': t.id,
        'revision': revision(t),
        'task_code': t.task_code or f"TSK-{t.id}",
        'title': t.title,
        'description': t.description or '',
        'status': t.status,
        'status_display': t.get_status_display(),
        'priority': t.priority,
        'priority_display': t.get_priority_display(),
        'has_alarm': t.has_alarm,
        'alarm_time_str': alarm_str,
        'due_date_str': due_str,
        'due_iso': t.due_date.isoformat() if t.due_date else '',
        'created_by_name': t.created_by.username if t.created_by else 'System',
        'assigned_name': t.get_assigned_name(),
        'assigned_user_id': assigned_user.id if assigned_user else None,
        'is_claimable': is_claimable,
        'is_done': (t.status == Task.STATUS_DONE),
        'resolution_notes': t.resolution_notes or '',
        'job_reference': job_ref,
        'attachment_count': t.attachments.count(),
    }


@login_required
@require_GET
def team_tasks_list_api(request):
    """Return categorized task lists and counts for live SPA dashboard updates without page reload."""
    workspace = _workspace(request)
    task_qs = Task.objects.filter(workspace=workspace)
    task_qs = task_qs.select_related('assigned_user', 'assigned_to__user', 'created_by', 'job_reference').prefetch_related('attachments')

    open_pool_qs = task_qs.filter(
        assigned_user__isnull=True,
        assigned_to__isnull=True,
        claimed_at__isnull=True,
        status__in=[Task.STATUS_OPEN, Task.STATUS_IN_PROGRESS]
    ).order_by('-created_at')

    my_tasks_qs = task_qs.filter(
        Q(assigned_user=request.user) | Q(assigned_to__user=request.user),
        status__in=[Task.STATUS_OPEN, Task.STATUS_IN_PROGRESS]
    ).order_by('-created_at')

    assigned_qs = task_qs.filter(
        created_by=request.user,
        status__in=[Task.STATUS_OPEN, Task.STATUS_IN_PROGRESS]
    ).filter(
        Q(assigned_user__isnull=False) | Q(assigned_to__isnull=False)
    ).exclude(
        Q(assigned_user=request.user) | Q(assigned_to__user=request.user)
    ).order_by('-created_at')

    done_qs = task_qs.filter(
        status=Task.STATUS_DONE
    ).order_by('-completed_at', '-updated_at', '-created_at')

    return JsonResponse({
        'ok': True,
        'my_tasks': [_serialize_task_for_dashboard(t, request.user) for t in my_tasks_qs],
        'open_pool_tasks': [_serialize_task_for_dashboard(t, request.user) for t in open_pool_qs],
        'assigned_tasks': [_serialize_task_for_dashboard(t, request.user) for t in assigned_qs],
        'done_tasks': [_serialize_task_for_dashboard(t, request.user) for t in done_qs],
        'all_tasks': [_serialize_task_for_dashboard(t, request.user) for t in done_qs],
        'counts': {
            'my_tasks': my_tasks_qs.count(),
            'open_pool': open_pool_qs.count(),
            'assigned': assigned_qs.count(),
            'done': done_qs.count(),
            'all': done_qs.count(),
        }
    })


@login_required
@require_GET
def chat_unread_count_api(request):
    """
    Lightweight real-time polling endpoint for live unread counts
    and direct message synchronization.
    """
    workspace = _workspace(request)
    group_channel = ChatChannel.get_or_create_workspace_group(workspace)

    membership = ChannelMember.objects.filter(channel=group_channel, user=request.user).first()
    last_read_id = membership.last_read_message_id if membership else 0
    group_unread = group_channel.messages.filter(id__gt=last_read_id).exclude(sender=request.user).exclude(deleted_for_users=request.user).filter(is_deleted_for_everyone=False).count()

    # Direct messages
    dm_channels_qs = ChatChannel.objects.filter(
        channel_type=ChatChannel.CHANNEL_TYPE_DIRECT,
        workspace=workspace, members__user=request.user,
    ).prefetch_related('members__user')

    dm_channels_data = []
    for dm in dm_channels_qs:
        mem = ChannelMember.objects.filter(channel=dm, user=request.user).first()
        last_id = mem.last_read_message_id if mem else 0
        unread = dm.messages.filter(id__gt=last_id).exclude(sender=request.user).exclude(deleted_for_users=request.user).filter(is_deleted_for_everyone=False).count()
        other_user = None
        for m in dm.members.all():
            if m.user_id != request.user.id:
                other_user = m.user
                break
        if other_user:
            dm_channels_data.append({
                'id': dm.id,
                'name': other_user.get_full_name() or other_user.username if other_user else dm.name,
                'unread_count': unread,
                'other_user_id': other_user.id if other_user else None,
            })

    task_qs = Task.objects.filter(workspace=workspace)

    open_pool_count = task_qs.filter(
        assigned_user__isnull=True,
        assigned_to__isnull=True,
        claimed_at__isnull=True,
        status__in=[Task.STATUS_OPEN, Task.STATUS_IN_PROGRESS]
    ).count()

    my_tasks_count = task_qs.filter(
        Q(assigned_user=request.user) | Q(assigned_to__user=request.user),
        status__in=[Task.STATUS_OPEN, Task.STATUS_IN_PROGRESS]
    ).count()

    assigned_count = task_qs.filter(
        created_by=request.user,
        status__in=[Task.STATUS_OPEN, Task.STATUS_IN_PROGRESS]
    ).filter(
        Q(assigned_user__isnull=False) | Q(assigned_to__isnull=False)
    ).exclude(
        Q(assigned_user=request.user) | Q(assigned_to__user=request.user)
    ).count()

    done_count = task_qs.filter(
        status=Task.STATUS_DONE
    ).count()

    all_count = done_count

    # Active sound alarms specifically assigned to current user
    active_alarms = []
    alarm_tasks = task_qs.filter(
        Q(assigned_user=request.user) | Q(assigned_to__user=request.user),
        has_alarm=True,
        status__in=[Task.STATUS_OPEN, Task.STATUS_IN_PROGRESS]
    )
    now = timezone.now()
    for at in alarm_tasks:
        effective_alarm_time = at.alarm_time or at.due_date
        if effective_alarm_time and effective_alarm_time <= now:
            active_alarms.append({
                'id': at.id,
                'trigger_iso': effective_alarm_time.isoformat(),
                'task_code': at.task_code or f"TSK-{at.id}",
                'title': at.title,
                'priority': at.priority,
            })

    return JsonResponse({
        'ok': True,
        'unread_chat_count': group_unread,
        'open_pool_count': open_pool_count,
        'my_tasks_count': my_tasks_count,
        'assigned_count': assigned_count,
        'done_count': done_count,
        'all_count': all_count,
        'private_channels': [],
        'dm_channels': dm_channels_data,
        'active_alarms': active_alarms,
    })
