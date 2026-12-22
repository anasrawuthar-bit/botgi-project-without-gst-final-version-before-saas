"""Atomic replay protection for authenticated offline writes."""
import json
import re
from functools import wraps

from django.db import transaction
from django.http import JsonResponse
from django.utils.dateformat import format as date_format

from job_tickets.models import SyncReceipt, Task
from .helpers import authenticate_mobile_request


def revision(task):
    return date_format(task.updated_at, 'U.u')


def replay_safe(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        key = request.headers.get('X-Sync-Id')
        if not key or request.method != 'POST':
            return view(request, *args, **kwargs)
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', key):
            return JsonResponse({'error': 'Invalid operation ID'}, status=400)
        if request.path.startswith('/api/mobile/'):
            user, error = authenticate_mobile_request(request)
            if error:
                return error
        else:
            user = request.user
        if not user.is_authenticated or str(user.pk) != request.headers.get('X-Sync-User'):
            return JsonResponse({'error': 'Sign back into the original account'}, status=401)
        expected_workspace = request.headers.get('X-Sync-Workspace')
        if expected_workspace:
            if request.path.startswith('/api/mobile/'):
                from .mobile_api_views import _work_space
                workspace = _work_space(request, user)
            else:
                workspace = getattr(request, 'current_workspace', None)
            if expected_workspace != str(getattr(workspace, 'pk', 'legacy')):
                return JsonResponse({'error': 'Switch back to the original workspace.'}, status=403)
        # ChatMessage already enforces uniqueness per sender, channel and client ID.
        if 'channel_id' in kwargs:
            return view(request, *args, **kwargs)
        task_id = kwargs.get('task_id') or kwargs.get('pk')
        with transaction.atomic():
            receipt, created = SyncReceipt.objects.get_or_create(
                user=user, operation=key, defaults={'route': request.path})
            if not created:
                if receipt.route != request.path:
                    return JsonResponse({'error': 'Operation ID already used'}, status=409)
                response = JsonResponse({'ok': True, 'replayed': True})
                response['X-Task-Revision'] = receipt.revision
                return response
            task = Task.objects.select_for_update().filter(pk=task_id).first() if task_id else None
            expected = request.headers.get('X-Task-Revision')
            if expected and task and expected != revision(task):
                transaction.set_rollback(True)
                return JsonResponse({'error': 'Task changed. Review the latest version.'}, status=409)
            response = view(request, *args, **kwargs)
            if not 200 <= response.status_code < 300 or not response.get('Content-Type','').startswith('application/json'):
                transaction.set_rollback(True)
                return response
            result = json.loads(response.content)
            if result.get('error') or result.get('ok') is False:
                transaction.set_rollback(True)
                return response
            if task:
                task.refresh_from_db(fields=['updated_at'])
                receipt.revision = revision(task)
                receipt.save(update_fields=['revision'])
                response['X-Task-Revision'] = receipt.revision
            return response
    return wrapped
