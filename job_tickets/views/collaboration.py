import json
import uuid
from .sync import replay_safe
from django.db import transaction
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from django.views.decorators.http import require_http_methods
from job_tickets.models import Task, ChatChannel, ChannelMember
from job_tickets.workspaces import get_current_workspace, collaboration_workspace
from .mobile_api_views import authenticate_mobile_request, _mobile_request_workspace, user_has_staff_access
from .team_chat_views import _has_channel_access, _serialize_message


@require_http_methods(['GET', 'HEAD'])
def protected_file(request, path):
    from django.http import FileResponse, Http404
    from job_tickets.models import ChatMessage, TaskAttachment
    from .team_chat_views import _chat_thumb_name
    from .mobile_api_views import _work_space
    if request.headers.get('Authorization'):
        user, error = authenticate_mobile_request(request)
        if error:
            return error
        workspace = _work_space(request, user)
    elif request.user.is_authenticated:
        user = request.user
        workspace = collaboration_workspace(user, get_current_workspace(request))
    else:
        raise Http404
    if path.startswith('chat_transit/'):
        qs = ChatMessage.objects.select_related('channel').filter(
            channel__workspace=workspace, is_deleted_for_everyone=False, is_purged_from_transit=False
        ).exclude(deleted_for_users=user)
        msg = qs.filter(media_file=path).first()
        if not msg and path.endswith('_thumb.jpg'):
            candidates = qs.filter(media_file__startswith=path[:-10] + '.', message_type=ChatMessage.MSG_PHOTO)
            msg = next((m for m in candidates if _chat_thumb_name(m.media_file.name) == path), None)
        if not msg or not _has_channel_access(msg.channel, user):
            raise Http404
        storage = msg.media_file.storage
    else:
        attachment = get_object_or_404(TaskAttachment.objects.select_related('task'), file=path, task__workspace=workspace)
        task = attachment.task
        if not (user == task.get_assigned_user() or user.pk == task.created_by_id or
                (user.is_staff and user_has_staff_access(user, 'task_management'))):
            raise Http404
        storage = attachment.file.storage
    try:
        response = FileResponse(storage.open(path, 'rb'))
    except FileNotFoundError:
        raise Http404
    response['Cache-Control'] = 'private, no-store'
    response['Content-Security-Policy'] = "default-src 'none'; sandbox"
    response['X-Content-Type-Options'] = 'nosniff'
    return response


@csrf_exempt
@replay_safe
def mobile(request, **kwargs):
    user, error = authenticate_mobile_request(request)
    if error:
        return error
    request.current_workspace = None
    return handle(request, user, collaboration_workspace(user, _mobile_request_workspace(request, user)), **kwargs)


@csrf_protect
@replay_safe
def web(request, **kwargs):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'Login required'}, status=401)
    return handle(request, request.user, collaboration_workspace(request.user, get_current_workspace(request)), **kwargs)


@require_http_methods(['GET', 'POST'])
@transaction.atomic
def handle(request, user, workspace, kind, pk):
    writing = request.method == 'POST'
    bad = JsonResponse({'error': 'Invalid action'}, status=400)
    denied = JsonResponse({'error': 'Access denied'}, status=403)
    try:
        data = json.loads(request.body) if writing else request.GET
        if not isinstance(data, dict):
            return bad
    except ValueError:
        return bad
    if kind == 'search' and not writing:
        from job_tickets.models import JobTicket, ChatMessage
        from django.urls import reverse
        query = request.GET.get('q', '').strip()[:100]
        if not query:
            return JsonResponse({'results': []})
        tasks = Task.objects.filter(workspace=workspace)
        jobs = JobTicket.objects.filter(workspace=workspace)
        if not user.is_staff:
            tasks = tasks.filter(Q(assigned_user=user) | Q(assigned_to__user=user) | Q(created_by=user))
            jobs = jobs.filter(assigned_to__user=user)
        else:
            if not user_has_staff_access(user, 'task_management'):
                tasks = tasks.none()
            if not user_has_staff_access(user, 'staff_dashboard'):
                jobs = jobs.none()
        messages = ChatMessage.objects.filter(channel__workspace=workspace, is_deleted_for_everyone=False).filter(
            Q(channel__is_private=False) | Q(channel__members__user=user)
        ).exclude(deleted_for_users=user).filter(Q(text_content__icontains=query) | Q(media_file_name__icontains=query)).distinct()
        results = []
        for task in tasks.filter(Q(task_code__icontains=query) | Q(title__icontains=query) | Q(description__icontains=query))[:20]:
            results.append(dict(kind='Task', id=task.pk, label=f'{task.task_code} · {task.title}',
                url=reverse('task_detail' if user.is_staff else 'technician_task_detail', args=[task.pk])))
        for job in jobs.filter(Q(job_code__icontains=query) | Q(customer_name__icontains=query))[:20]:
            results.append(dict(kind='Job', code=job.job_code, label=f'{job.job_code} · {job.customer_name}',
                url=reverse('staff_job_detail' if user.is_staff else 'technician_job_detail_alias', args=[job.job_code])))
        for msg in messages.select_related('channel', 'sender').order_by('-pk')[:30]:
            results.append(dict(kind='Chat', id=msg.pk, channel=msg.channel_id, name=msg.channel.get_display_name_for(user),
                private=msg.channel.is_private, type=msg.channel.channel_type,
                label=f'{msg.sender.username} · {msg.text_content or msg.media_file_name}'))
        return JsonResponse({'results': results})
    if kind == 'task':
        tasks = Task.objects.filter(workspace=workspace)
        task = get_object_or_404(tasks.select_for_update() if writing else tasks, pk=pk)
        if user.is_staff and not user_has_staff_access(user, 'task_management'):
            return denied
        if not user.is_staff and user != task.get_assigned_user() and user.pk != task.created_by_id:
            return denied
        items = task.checklist
        if writing:
            label = str(data.get('label') or '').strip()
            if label and len(label) <= 200 and len(items) < 100:
                items.append({'id': uuid.uuid4().hex, 'label': label, 'done': False})
            else:
                item = next((i for i in items if i['id'] == data.get('id')), None)
                if not item:
                    return bad
                if data.get('remove') is True:
                    items.remove(item)
                elif isinstance(data.get('done'), bool):
                    item['done'] = data['done']
                else:
                    return bad
            task.save(update_fields=['checklist'])
        recap = [f'{task.get_status_display()} · {task.get_assigned_name()}']
        recap.extend(f'{m.sender.username} · {m.body[:200]}' for m in task.messages.select_related('sender').order_by('-pk')[:3])
        from job_tickets.models import ChatMessage
        card = ChatMessage.objects.filter(linked_task=task, channel__workspace=workspace,
            is_deleted_for_everyone=False, reply_to__is_deleted_for_everyone=False
        ).exclude(deleted_for_users=user).exclude(reply_to__deleted_for_users=user).select_related(
            'reply_to__sender', 'channel').order_by('pk').first()
        source = None
        if card and card.reply_to.channel_id == card.channel_id and _has_channel_access(card.channel, user):
            original = card.reply_to
            source = dict(id=original.pk, channel=card.channel_id, name=original.sender.username,
                          text=original.text_content or original.media_file_name or 'Message')
        return JsonResponse({'items': items, 'recap': recap, 'source': source})
    if kind != 'chat':
        return bad
    channel = get_object_or_404(ChatChannel, pk=pk, workspace=workspace)
    if not _has_channel_access(channel, user):
        return denied
    members = ChannelMember.objects.filter(channel=channel, user=user)
    messages = channel.messages.exclude(deleted_for_users=user).filter(is_deleted_for_everyone=False)
    if writing:
        if isinstance(data.get('muted'), bool):
            ChannelMember.objects.update_or_create(channel=channel, user=user, defaults={'muted': data['muted']})
        elif type(data.get('id')) is int:
            message = get_object_or_404(messages, pk=data['id'])
            if message.saved_by.filter(pk=user.pk).exists():
                message.saved_by.remove(user)
                return JsonResponse({'saved': False})
            message.saved_by.add(user)
            return JsonResponse({'saved': True})
        else:
            return bad
    mode = data.get('mode')
    if mode == 'summary':
        from collections import Counter
        import re
        rows = list(messages.exclude(text_content='').select_related('sender').order_by('-pk')[:100])
        def words(row):
            return set(re.findall(r'\w{4,}', row.text_content.lower()))
        counts = Counter(word for row in rows for word in words(row))
        def score(row):
            terms = words(row)
            return (3 * bool(row.linked_task_id) + 2 * ('?' in row.text_content or '@' in row.text_content)
                    + sum(counts[w] for w in terms) / max(1, len(terms)))
        chosen = sorted(rows, key=score, reverse=True)[:5]
        messages = messages.filter(pk__in=[row.pk for row in chosen])
    elif mode == 'saved':
        messages = messages.filter(saved_by=user)
    elif mode == 'mentions':
        messages = messages.filter(mentions=user)
    elif mode == 'original':
        messages = messages.filter(pk=int(data['id'])) if str(data.get('id')).isdigit() else messages.none()
    elif mode == 'search':
        q = data.get('q', '').strip()[:120]
        messages = messages.filter(Q(text_content__icontains=q) | Q(media_file_name__icontains=q) |
                                   Q(linked_task__task_code__icontains=q) | Q(linked_task__title__icontains=q))
    else:
        messages = messages.none()
    rows = messages.select_related('sender','reply_to__sender','linked_task').prefetch_related('mentions').order_by('-id')[:80]
    return JsonResponse({'muted': members.filter(muted=True).exists(),
                         'messages': [_serialize_message(m, user) for m in rows]})
