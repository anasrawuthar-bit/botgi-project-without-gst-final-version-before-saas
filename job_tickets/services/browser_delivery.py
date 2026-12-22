import base64
import hashlib
import json
import logging
from urllib.parse import urlsplit

from django.conf import settings
from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from job_tickets.models import WebPushSubscription
from job_tickets.workspaces import collaboration_workspace

logger = logging.getLogger(__name__)


def public_key():
    if not settings.WEB_PUSH_KEY.is_file():
        return ''
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from py_vapid import Vapid
    key = Vapid.from_file(str(settings.WEB_PUSH_KEY))
    raw = key.public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).decode().rstrip('=')


def scope(request):
    return f"{request.user.pk}:{getattr(getattr(request, 'current_workspace', None), 'pk', 'legacy')}"


@never_cache
@require_GET
def session(request):
    if not request.user.is_authenticated:
        return JsonResponse({}, status=401)
    try:
        key = public_key()
    except Exception:
        logger.exception('Check the browser push signing key')
        key = ''
    return JsonResponse(dict(scope=scope(request), user=str(request.user.pk), token=get_token(request), key=key))


@require_POST
def subscribe(request):
    if not request.user.is_authenticated:
        return JsonResponse({}, status=401)
    try:
        body = json.loads(request.body)
        sub = body['subscription']
        endpoint = sub['endpoint']
        if not isinstance(endpoint, str):
            raise ValueError
        url = urlsplit(endpoint)
        allowed = {'fcm.googleapis.com', 'updates.push.services.mozilla.com',
                   'web.push.apple.com', 'push.services.mozilla.com'}
        if (url.scheme != 'https' or url.port not in (443, None) or url.username is not None or
                not url.hostname or (url.hostname not in allowed and not url.hostname.endswith('.notify.windows.com')) or
                len(endpoint) > 4096 or not isinstance(sub['keys']['auth'], str) or
                not isinstance(sub['keys']['p256dh'], str)):
            raise ValueError
    except (TypeError, KeyError, ValueError):
        return JsonResponse({'error':'Invalid subscription'}, status=400)
    if body.get('scope') != scope(request):
        return JsonResponse({}, status=403)
    identifier = hashlib.sha256(endpoint.encode()).hexdigest()
    if body.get('remove'):
        WebPushSubscription.objects.filter(endpoint_id=identifier,user=request.user).delete()
    else:
        workspace = collaboration_workspace(request.user, getattr(request, 'current_workspace', None))
        WebPushSubscription.objects.update_or_create(endpoint_id=identifier, defaults=dict(
            user=request.user, workspace=workspace, subscription=sub,
            origin=request.build_absolute_uri('/').rstrip('/')))
    return JsonResponse({'ok':True})


def send_browser_push(users, workspace_id, data):
    if not settings.WEB_PUSH_KEY.is_file():
        return 0
    from pywebpush import webpush, WebPushException
    delivered = 0
    rows = WebPushSubscription.objects.filter(user_id__in=users, workspace_id=workspace_id,
                                              user__is_active=True).select_related('user','workspace')
    kind = data.get('type','')
    alarm = kind == 'task_alarm'
    title = {'task_alarm':'Task alarm','chat_message':'New chat message',
             'job_assigned':'New job assignment'}.get(kind,'Task update')
    for row in rows:
        try:
            if collaboration_workspace(row.user, row.workspace) != row.workspace:
                continue
            payload = dict(scope=f"{row.user_id}:{row.workspace_id or 'legacy'}", alarm=alarm,
                           title=title, body='Open ZynDesk to view details.', tag=data.get('event_id',''))
            webpush(subscription_info=row.subscription, data=json.dumps(payload),
                    vapid_private_key=str(settings.WEB_PUSH_KEY),
                    vapid_claims={'sub':settings.WEB_PUSH_CONTACT or row.origin},
                    ttl=300 if alarm else 3600, timeout=10,
                    headers={'Urgency':'high' if alarm else 'normal'})
            delivered += 1
        except WebPushException as exc:
            status = getattr(exc.response,'status_code',None)
            if status in (404,410):
                row.delete()
            else:
                logger.warning('Browser push rejected for subscription %s (%s)',row.pk,status)
        except Exception as exc:
            logger.warning('Browser delivery failed for subscription %s (%s)',row.pk,type(exc).__name__)
    return delivered
