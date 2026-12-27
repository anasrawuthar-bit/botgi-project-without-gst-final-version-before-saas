import json
from decimal import Decimal
import requests

from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .models import JobTicket, WhatsAppDeskMessage, WhatsAppDeskThread, WhatsAppIntegrationSettings, WhatsAppPendingLead
from .access_control import user_has_staff_access
from .workspaces import collaboration_users
from .whatsapp_bridge_manager import _settings_base_url
from .whatsapp_service import (
    accept_pending_whatsapp_lead,
    dismiss_pending_whatsapp_lead,
    get_bridge_status,
    get_cloud_status,
    logout_bridge_session,
    process_whatsapp_webhook_payload,
    record_outbound_desk_message,
    render_daily_report_message,
    restart_bridge_session,
    revoke_pending_whatsapp_lead,
    send_bridge_text_message,
    send_cloud_media_message,
    send_cloud_template_message,
    send_cloud_text_message,
    send_daily_whatsapp_report,
    upload_cloud_media,
    verify_whatsapp_webhook_signature,
)


def _forbidden_json():
    return JsonResponse({'ok': False, 'error': 'forbidden', 'message': 'Only staff can access this endpoint.'}, status=403)


@login_required
@require_GET
def whatsapp_cloud_status_api(request):
    if not request.user.is_staff:
        return _forbidden_json()

    settings_obj = WhatsAppIntegrationSettings.get_settings()
    result = get_cloud_status()
    missing = [
        field_name
        for field_name in ('api_version', 'phone_number_id', 'access_token', 'template_language_code')
        if not getattr(settings_obj, field_name, '').strip()
    ]
    configured = not missing
    profile = result.get('data') or {}
    status_code = 200 if result.get('ok') or not configured else 503

    return JsonResponse(
        {
            'ok': bool(result.get('ok')),
            'configured': configured,
            'missing': missing,
            'api_status_code': result.get('status'),
            'profile': profile if result.get('ok') else {},
            'webhook_verify_token_configured': bool((settings_obj.webhook_verify_token or '').strip()),
            'error': result.get('error', ''),
        },
        status=status_code,
    )


@login_required
@require_POST
def whatsapp_cloud_test_send_api(request):
    if not request.user.is_staff:
        return _forbidden_json()

    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'ok': False, 'error': 'invalid_payload', 'message': 'Invalid JSON payload.'}, status=400)

    settings_obj = WhatsAppIntegrationSettings.get_settings()
    phone = (payload.get('phone') or '').strip()
    mode = (payload.get('mode') or 'template').strip().lower()
    message = (payload.get('message') or '').strip()

    if not phone:
        return JsonResponse({'ok': False, 'error': 'missing_phone', 'message': 'Phone is required.'}, status=400)

    if mode == 'text':
        if not message:
            return JsonResponse({'ok': False, 'error': 'missing_message', 'message': 'Message is required for text mode.'}, status=400)
        result = send_cloud_text_message(phone, message)
    else:
        template_name = (payload.get('template_name') or settings_obj.test_template_name or 'hello_world').strip()
        if not template_name:
            return JsonResponse(
                {
                    'ok': False,
                    'error': 'missing_template_name',
                    'message': 'Template name is required for template mode.',
                },
                status=400,
            )
        result = send_cloud_template_message(phone, template_name, settings_obj.template_language_code)

    status_code = 200 if result.get('ok') else 503
    return JsonResponse(
        {
            'ok': bool(result.get('ok')),
            'api_status_code': result.get('status'),
            'message_id': result.get('message_id', ''),
            'response': result.get('data') or {},
            'error': result.get('error', ''),
        },
        status=status_code,
    )


@login_required
@require_GET
@never_cache
def whatsapp_bridge_status_api(request):
    if not request.user.is_staff:
        return _forbidden_json()

    settings_obj = WhatsAppIntegrationSettings.get_settings(getattr(request, 'current_workspace', None))
    if request.GET.get('preview') == 'qr':
        if not user_has_staff_access(request.user, 'company_settings'):
            return _forbidden_json()
        settings_obj.delivery_method = WhatsAppIntegrationSettings.DELIVERY_BRIDGE
        if settings_obj.bridge_base_url.rstrip('/') in ('http://localhost:3005', 'http://127.0.0.1:3005'):
            return JsonResponse({'ok': False, 'error': 'Use port 3001 for QR login.'}, status=400)
    result = get_bridge_status(settings_obj)
    bridge_payload = result.get('data') or {}
    if not isinstance(bridge_payload, dict):
        bridge_payload = {'raw': bridge_payload}

    raw_error = str(result.get('error') or '').strip()
    if raw_error and ('\\' in raw_error or '/' in raw_error or 'at ' in raw_error):
        clean_error = 'WhatsApp service is temporarily unreachable.'
    else:
        clean_error = raw_error

    if isinstance(bridge_payload, dict) and 'lastError' in bridge_payload:
        le = str(bridge_payload.get('lastError') or '').strip()
        if le and ('\\' in le or '/' in le or 'at ' in le):
            bridge_payload['lastError'] = 'WhatsApp service is initializing. Please wait...'

    return JsonResponse(
        {
            'ok': True,
            'bridge_ok': bool(result.get('ok')),
            'api_status_code': result.get('status'),
            'bridge': bridge_payload,
            'error': clean_error,
        }
    )


@login_required
@require_POST
def whatsapp_bridge_restart_api(request):
    if not request.user.is_staff:
        return _forbidden_json()

    clear_session = request.GET.get('clear_session') in ('1', 'true', 'yes')
    if not clear_session and request.body:
        try:
            body_data = json.loads(request.body.decode('utf-8'))
            if isinstance(body_data, dict):
                clear_session = bool(body_data.get('clear_session'))
        except (ValueError, UnicodeDecodeError):
            pass

    result = restart_bridge_session(clear_session=clear_session)
    status_code = 200 if result.get('ok') else 503
    return JsonResponse(
        {
            'ok': bool(result.get('ok')),
            'api_status_code': result.get('status'),
            'response': result.get('data') or {},
            'error': result.get('error', ''),
        },
        status=status_code,
    )


@login_required
@require_POST
def whatsapp_bridge_logout_api(request):
    if not request.user.is_staff:
        return _forbidden_json()

    result = logout_bridge_session()
    status_code = 200 if result.get('ok') else 503
    return JsonResponse(
        {
            'ok': bool(result.get('ok')),
            'api_status_code': result.get('status'),
            'response': result.get('data') or {},
            'error': result.get('error', ''),
        },
        status=status_code,
    )


@login_required
@require_GET
def whatsapp_bridge_logs_api(request):
    if not request.user.is_staff:
        return _forbidden_json()

    from .whatsapp_bridge_manager import get_bridge_logs

    settings_obj = WhatsAppIntegrationSettings.get_settings()
    try:
        tail = max(10, min(300, int(request.GET.get('tail') or 80)))
    except (TypeError, ValueError):
        tail = 80
    logs = get_bridge_logs(settings_obj, tail_lines=tail)
    return JsonResponse({'ok': True, **logs})


@login_required
@require_POST
def whatsapp_bridge_test_send_api(request):
    if not request.user.is_staff:
        return _forbidden_json()

    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'ok': False, 'error': 'invalid_payload', 'message': 'Invalid JSON payload.'}, status=400)

    phone = (payload.get('phone') or '').strip()
    message = (payload.get('message') or '').strip()

    if not phone:
        return JsonResponse({'ok': False, 'error': 'missing_phone', 'message': 'Phone is required.'}, status=400)
    if not message:
        return JsonResponse({'ok': False, 'error': 'missing_message', 'message': 'Message is required.'}, status=400)

    settings_obj = WhatsAppIntegrationSettings.get_settings(getattr(request, 'current_workspace', None))
    result = send_bridge_text_message(phone, message, settings_obj=settings_obj)
    status_code = 200 if result.get('ok') else 503
    return JsonResponse(
        {
            'ok': bool(result.get('ok')),
            'api_status_code': result.get('status'),
            'message_id': result.get('message_id', ''),
            'response': result.get('data') or {},
            'error': result.get('error', ''),
        },
        status=status_code,
    )


@login_required
@require_POST
def whatsapp_daily_report_send_api(request):
    if not request.user.is_staff:
        return _forbidden_json()

    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except json.JSONDecodeError:
        payload = {}

    target_phone = (payload.get('phone') or '').strip()
    target_date = (payload.get('date') or '').strip() or None
    current_workspace = getattr(request, 'current_workspace', None)

    result = send_daily_whatsapp_report(
        target_date=target_date,
        target_phone=target_phone,
        workspace=current_workspace,
        is_automatic=False,
    )
    status_code = 200 if result.get('ok') else 400
    return JsonResponse(
        {
            'ok': bool(result.get('ok')),
            'sent_count': result.get('sent_count', 0),
            'sent_phones': result.get('sent_phones', []),
            'failed_phones': result.get('failed_phones', []),
            'errors': result.get('errors', []),
            'message': result.get('message', ''),
            'error': result.get('error', ''),
        },
        status=status_code,
    )


@login_required
@require_GET
def whatsapp_daily_report_preview_api(request):
    if not request.user.is_staff:
        return _forbidden_json()

    target_date = (request.GET.get('date') or '').strip() or None
    current_workspace = getattr(request, 'current_workspace', None)

    message, context = render_daily_report_message(target_date=target_date, workspace=current_workspace)
    return JsonResponse({
        'ok': True,
        'message': message,
        'context': context,
    })


@csrf_exempt
@require_http_methods(["GET", "POST"])
def whatsapp_cloud_webhook_api(request):
    settings_obj = WhatsAppIntegrationSettings.get_settings()

    if request.method == 'GET':
        mode = (request.GET.get('hub.mode') or '').strip()
        verify_token = (request.GET.get('hub.verify_token') or '').strip()
        challenge = request.GET.get('hub.challenge') or ''
        expected_token = (settings_obj.webhook_verify_token or '').strip()

        if mode == 'subscribe' and expected_token and verify_token == expected_token:
            return HttpResponse(challenge)
        return HttpResponse('Forbidden', status=403)

    signature = (request.headers.get('X-Hub-Signature-256') or '').strip()
    if not verify_whatsapp_webhook_signature(request.body, signature):
        return JsonResponse({'ok': False, 'error': 'invalid_signature', 'message': 'Invalid webhook signature.'}, status=403)

    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'ok': False, 'error': 'invalid_payload', 'message': 'Invalid JSON payload.'}, status=400)

    summary = process_whatsapp_webhook_payload(payload)
    return JsonResponse({'ok': True, **summary})


def _bridge_headers(settings_obj):
    import os
    secret = (getattr(settings_obj, 'bridge_api_secret', '') or os.environ.get('WA_BRIDGE_SECRET', '')).strip()
    return {'X-Bridge-Secret': secret} if secret else {}


def _enrich_chat_crm(chat: dict, workspace=None):
    phone_raw = chat.get('phone') or ''
    if not phone_raw and str(chat.get('id', '')).endswith('@c.us'):
        phone_raw = str(chat.get('id', '')).split('@')[0]
    phone_digits = ''.join(ch for ch in str(phone_raw) if ch.isdigit())
    last_10 = phone_digits[-10:] if len(phone_digits) >= 10 else ''
    tickets = []
    if last_10 and len(last_10) == 10:
        tickets = list(JobTicket.objects.filter(workspace=workspace, customer_phone__endswith=last_10).order_by('-created_at'))

    chat['crm_linked'] = bool(tickets)
    chat['crm_tickets_count'] = len(tickets)
    if tickets:
        latest_t = tickets[0]
        chat['crm_customer_name'] = latest_t.customer_name
        chat['crm_latest_job_code'] = latest_t.job_code
        chat['crm_latest_status'] = latest_t.status
        chat['crm_latest_status_display'] = latest_t.get_status_display()
    else:
        chat['crm_customer_name'] = None
        chat['crm_latest_job_code'] = None
        chat['crm_latest_status'] = None
        chat['crm_latest_status_display'] = None


@login_required
def whatsapp_inbox_view(request):
    """
    Renders the WhatsApp Web Desk inbox interface (supports both Meta Cloud API and Bridge).
    """
    if not request.user.is_staff or not user_has_staff_access(request.user, "whatsapp_desk"):
        return redirect('unauthorized')

    settings_obj = WhatsAppIntegrationSettings.get_settings(getattr(request, 'current_workspace', None))
    bridge_url = _settings_base_url(settings_obj)
    User = get_user_model()
    staff_users = list(collaboration_users(settings_obj.workspace).filter(is_active=True, is_staff=True).order_by('first_name', 'username')[:100])
    pending_count = WhatsAppPendingLead.objects.filter(workspace=getattr(request, 'current_workspace', None),
        status__in=[WhatsAppPendingLead.STATUS_PENDING, WhatsAppPendingLead.STATUS_REVOKED]
    ).count()
    return render(request, 'job_tickets/whatsapp_inbox.html', {
        'bridge_api_url': bridge_url,
        'delivery_method': settings_obj.delivery_method,
        'is_cloud_api': settings_obj.delivery_method == WhatsAppIntegrationSettings.DELIVERY_CLOUD_API,
        'staff_users': staff_users,
        'pending_leads_count': pending_count,
    })


@login_required
@require_GET
def whatsapp_inbox_chats_api(request):
    """
    Returns WhatsApp chats from local Meta Cloud API store OR WhatsApp Bridge,
    enriched with BOTGI CRM context.
    """
    if not request.user.is_staff or not user_has_staff_access(request.user, "whatsapp_desk"):
        return _forbidden_json()

    settings_obj = WhatsAppIntegrationSettings.get_settings(getattr(request, 'current_workspace', None))
    if settings_obj.delivery_method in ('cloud_api', 'external'):
        threads = WhatsAppDeskThread.objects.filter(workspace=settings_obj.workspace).order_by('-last_message_at', '-updated_at')[:100]
        chats = []
        for th in threads:
            item = {
                'id': th.wa_id,
                'phone': th.phone,
                'name': th.display_name or th.phone,
                'unreadCount': th.unread_count,
                'timestamp': int(th.last_message_at.timestamp()) if th.last_message_at else int(th.updated_at.timestamp()),
                'isGroup': False,
                'chatType': 'user',
                'isWindowOpen': th.is_window_open,
                'windowExpiresAt': th.window_expires_at.isoformat() if th.window_expires_at else '',
                'isMetaAdWindow': th.is_meta_ad_window,
                'lastMessage': {
                    'body': th.last_message_preview or '',
                    'fromMe': th.last_message_from_me,
                    'ack': th.last_message_ack,
                },
            }
            _enrich_chat_crm(item, settings_obj.workspace)
            chats.append(item)
        return JsonResponse({'ok': True, 'mode': settings_obj.delivery_method, 'chats': chats, 'count': len(chats)})

    bridge_url = _settings_base_url(settings_obj)
    try:
        resp = requests.get(f"{bridge_url}/api/chats", headers=_bridge_headers(settings_obj), timeout=5)
        data = resp.json()
    except Exception as e:
        return JsonResponse({'ok': False, 'error': f"Failed to connect to WhatsApp bridge: {e}", 'chats': []}, status=503)

    if not data.get('ok'):
        return JsonResponse(data, status=resp.status_code if 'resp' in locals() else 500)

    chats = data.get('chats') or []
    for chat in chats:
        _enrich_chat_crm(chat, settings_obj.workspace)

    return JsonResponse({'ok': True, 'mode': 'bridge', 'chats': chats, 'count': len(chats)})


@login_required
@require_GET
def whatsapp_inbox_messages_api(request, chat_id):
    """
    Fetches message history for a specific chat from Meta Cloud API store or WhatsApp bridge.
    Optional ?mark_read=1 resets unread counter.
    """
    if not request.user.is_staff or not user_has_staff_access(request.user, "whatsapp_desk"):
        return _forbidden_json()

    settings_obj = WhatsAppIntegrationSettings.get_settings(getattr(request, 'current_workspace', None))
    try:
        limit = max(1, min(200, int(request.GET.get('limit') or 60)))
    except (TypeError, ValueError):
        limit = 60

    if settings_obj.delivery_method in ('cloud_api', 'external'):
        clean_id = ''.join(ch for ch in str(chat_id) if ch.isdigit())
        thread = WhatsAppDeskThread.objects.filter(workspace=settings_obj.workspace, wa_id=clean_id).first()
        if not thread:
            return JsonResponse({
                'ok': True,
                'mode': settings_obj.delivery_method,
                'messages': [],
                'isWindowOpen': False,
                'windowExpiresAt': '',
                'isMetaAdWindow': False,
            })

        if request.GET.get('mark_read') == '1' and thread.unread_count > 0:
            thread.unread_count = 0
            thread.save(update_fields=['unread_count', 'updated_at'])

        msgs = list(thread.messages.order_by('-timestamp', '-id')[:limit])
        msgs.reverse()
        serialized = []
        for m in msgs:
            serialized.append({
                'id': m.external_message_id or str(m.id),
                'fromMe': m.from_me,
                'messageType': m.message_type,
                'body': m.body or '',
                'mediaUrl': m.media_file.url if m.media_file else '',
                'mediaMimeType': m.media_mime_type or '',
                'mediaFilename': m.media_filename or '',
                'replyToPreview': m.reply_to_preview or '',
                'ack': m.ack,
                'errorMessage': m.error_message or '',
                'timestamp': int(m.timestamp.timestamp()),
            })
        return JsonResponse({
            'ok': True,
            'mode': settings_obj.delivery_method,
            'messages': serialized,
            'isWindowOpen': thread.is_window_open,
            'windowExpiresAt': thread.window_expires_at.isoformat() if thread.window_expires_at else '',
            'isMetaAdWindow': thread.is_meta_ad_window,
        })

    bridge_url = _settings_base_url(settings_obj)
    headers = _bridge_headers(settings_obj)
    try:
        url = f"{bridge_url}/api/chats/{chat_id}/messages?limit={limit}"
        resp = requests.get(url, headers=headers, timeout=6)
        data = resp.json()
    except Exception as e:
        return JsonResponse({'ok': False, 'error': f"Failed to fetch messages: {e}", 'messages': []}, status=503)

    if data.get('ok') and request.GET.get('mark_read') == '1':
        try:
            requests.post(f"{bridge_url}/api/chats/{chat_id}/mark-read", headers=headers, timeout=2)
        except Exception:
            pass

    return JsonResponse(data, status=resp.status_code)


@login_required
@csrf_exempt
@require_POST
def whatsapp_inbox_send_api(request, chat_id):
    """
    Sends a WhatsApp message (text, media file, or approved template) to chat_id
    via Meta Cloud API or WhatsApp bridge.
    """
    if not request.user.is_staff or not user_has_staff_access(request.user, "whatsapp_desk"):
        return _forbidden_json()

    settings_obj = WhatsAppIntegrationSettings.get_settings(getattr(request, 'current_workspace', None))
    is_multipart = bool(request.FILES)

    if is_multipart:
        message = (request.POST.get('message') or '').strip()
        phone = (request.POST.get('phone') or '').strip()
        reply_to = (request.POST.get('reply_to_message_id') or '').strip()
        template_name = ''
        language_code = settings_obj.template_language_code or 'en_US'
    else:
        try:
            body = json.loads(request.body.decode('utf-8') or '{}')
        except Exception:
            return JsonResponse({'ok': False, 'error': 'Invalid JSON body'}, status=400)
        message = (body.get('message') or '').strip()
        phone = (body.get('phone') or '').strip()
        reply_to = (body.get('reply_to_message_id') or '').strip()
        template_name = (body.get('template_name') or '').strip()
        language_code = (body.get('language_code') or settings_obj.template_language_code or 'en_US').strip()

    if settings_obj.delivery_method in ('cloud_api', 'external'):
        from .whatsapp_service import _phone_to_international
        target_phone = _phone_to_international(str(chat_id), settings_obj.default_country_code)
        if phone and _phone_to_international(phone, settings_obj.default_country_code) != target_phone:
            return JsonResponse({'ok': False, 'error': 'Recipient does not match this chat.'}, status=400)
        if not target_phone:
            return JsonResponse({'ok': False, 'error': 'Target phone is required.'}, status=400)

        if settings_obj.delivery_method == 'external' and (is_multipart or template_name or reply_to or '@g.us' in chat_id):
            return JsonResponse({'ok': False, 'error': 'WhatSender supports direct text only.'}, status=400)
        if is_multipart and 'file' in request.FILES:
            upload_file = request.FILES['file']
            mime = getattr(upload_file, 'content_type', '') or ''
            if mime.startswith('image/'):
                mtype = WhatsAppDeskMessage.TYPE_IMAGE
            elif mime.startswith('audio/'):
                mtype = WhatsAppDeskMessage.TYPE_AUDIO
            elif mime.startswith('video/'):
                mtype = WhatsAppDeskMessage.TYPE_VIDEO
            else:
                mtype = WhatsAppDeskMessage.TYPE_DOCUMENT

            up_res = upload_cloud_media(upload_file, mime_type=mime, filename=upload_file.name, settings_obj=settings_obj)
            if not up_res.get('ok'):
                return JsonResponse({'ok': False, 'error': up_res.get('error') or 'Media upload failed.'}, status=502)

            send_res = send_cloud_media_message(
                target_phone,
                mtype,
                media_id=up_res['media_id'], settings_obj=settings_obj,
                caption=message,
                filename=upload_file.name,
                reply_to_message_id=reply_to,
            )
            ack = WhatsAppDeskMessage.ACK_SENT if send_res.get('ok') else WhatsAppDeskMessage.ACK_FAILED
            record_outbound_desk_message(
                target_phone,
                mtype,
                message,
                external_message_id=send_res.get('message_id', ''),
                sender_user=request.user,
                media_file=upload_file,
                media_mime_type=mime,
                media_filename=upload_file.name,
                reply_to_message_id=reply_to,
                ack=ack,
                error_message=send_res.get('error', ''),
                settings_obj=settings_obj,
            )
            return JsonResponse(send_res, status=200 if send_res.get('ok') else 502)

        if template_name:
            send_res = send_cloud_template_message(target_phone, template_name, language_code, settings_obj=settings_obj)
            ack = WhatsAppDeskMessage.ACK_SENT if send_res.get('ok') else WhatsAppDeskMessage.ACK_FAILED
            record_outbound_desk_message(
                target_phone,
                WhatsAppDeskMessage.TYPE_TEMPLATE,
                f"[Template: {template_name}]",
                external_message_id=send_res.get('message_id', ''),
                sender_user=request.user,
                ack=ack,
                error_message=send_res.get('error', ''),
                settings_obj=settings_obj,
            )
            return JsonResponse(send_res, status=200 if send_res.get('ok') else 502)

        if not message:
            return JsonResponse({'ok': False, 'error': 'Message text is required'}, status=400)

        if settings_obj.delivery_method == 'external':
            send_res = send_bridge_text_message(target_phone, message, settings_obj=settings_obj)
        else:
            send_res = send_cloud_text_message(target_phone, message, reply_to_message_id=reply_to, settings_obj=settings_obj)
        ack = WhatsAppDeskMessage.ACK_SENT if send_res.get('ok') else WhatsAppDeskMessage.ACK_FAILED
        record_outbound_desk_message(
            target_phone,
            WhatsAppDeskMessage.TYPE_TEXT,
            message,
            external_message_id=send_res.get('message_id', ''),
            sender_user=request.user,
            reply_to_message_id=reply_to,
            ack=ack,
            error_message=send_res.get('error', ''),
            settings_obj=settings_obj,
        )
        return JsonResponse(send_res, status=200 if send_res.get('ok') else 502)

    attachment = request.FILES.get('file')
    if attachment and attachment.size > 16 * 1024 * 1024:
        return JsonResponse({'ok': False, 'error': 'Bridge attachments must be 16 MB or smaller.'}, status=400)
    if not message and not attachment:
        return JsonResponse({'ok': False, 'error': 'Message text is required'}, status=400)

    bridge_url = _settings_base_url(settings_obj)
    try:
        payload = {'message': message}
        if phone:
            payload['phone'] = phone
        route = 'send'
        if attachment:
            import base64
            route = 'send-media'
            payload.update(data=base64.b64encode(attachment.read()).decode('ascii'),
                           mime=attachment.content_type or 'application/octet-stream',
                           filename=attachment.name)
        resp = requests.post(
            f"{bridge_url}/api/chats/{chat_id}/{route}",
            json=payload,
            headers=_bridge_headers(settings_obj),
            timeout=90 if attachment else 20,
        )
        return JsonResponse(resp.json(), status=resp.status_code)
    except Exception as e:
        return JsonResponse({'ok': False, 'error': f"Failed to send message: {e}"}, status=503)


@login_required
@require_GET
def whatsapp_pending_leads_api(request):
    """List pending/revoked/accepted/dismissed WhatsApp & Meta Ad leads."""
    if not request.user.is_staff or not user_has_staff_access(request.user, "whatsapp_desk"):
        return _forbidden_json()

    status_filter = (request.GET.get('status') or 'pending').strip().lower()
    qs = WhatsAppPendingLead.objects.filter(workspace=getattr(request, 'current_workspace', None)).select_related('claimed_by', 'sales_lead', 'reviewed_by', 'thread')
    if status_filter == 'pending':
        qs = qs.filter(status__in=[WhatsAppPendingLead.STATUS_PENDING, WhatsAppPendingLead.STATUS_REVOKED])
    elif status_filter in {WhatsAppPendingLead.STATUS_ACCEPTED, WhatsAppPendingLead.STATUS_DISMISSED, WhatsAppPendingLead.STATUS_REVOKED}:
        qs = qs.filter(status=status_filter)

    items = []
    for pl in qs[:100]:
        items.append({
            'id': pl.id,
            'phone': pl.phone,
            'customer_name': pl.customer_name or pl.phone,
            'source': pl.source,
            'source_display': pl.get_source_display(),
            'ad_id': pl.ad_id,
            'ad_headline': pl.ad_headline,
            'ad_body': pl.ad_body,
            'ad_source_url': pl.ad_source_url,
            'initial_message': pl.initial_message,
            'messages_count': pl.messages_count,
            'status': pl.status,
            'status_display': pl.get_status_display(),
            'claimed_by_id': pl.claimed_by_id,
            'claimed_by_name': (pl.claimed_by.get_full_name() or pl.claimed_by.username) if pl.claimed_by else '',
            'sales_lead_id': pl.sales_lead_id,
            'sales_lead_code': pl.sales_lead.lead_code if pl.sales_lead else '',
            'sales_lead_url': reverse('crm_lead_detail', args=[pl.sales_lead_id]) if pl.sales_lead_id else '',
            'thread_wa_id': pl.thread.wa_id if pl.thread else pl.phone,
            'dismiss_reason': pl.dismiss_reason,
            'last_message_at': pl.last_message_at.isoformat() if pl.last_message_at else '',
        })
    return JsonResponse({'ok': True, 'leads': items, 'count': len(items)})


@login_required
@require_POST
def whatsapp_pending_lead_accept_api(request, lead_id):
    if not request.user.is_staff or not user_has_staff_access(request.user, "whatsapp_desk"):
        return _forbidden_json()

    pl = WhatsAppPendingLead.objects.filter(workspace=getattr(request, 'current_workspace', None), id=lead_id).first()
    if not pl:
        return JsonResponse({'ok': False, 'error': 'Pending lead not found.'}, status=404)

    try:
        body = json.loads(request.body.decode('utf-8') or '{}')
    except Exception:
        body = {}

    assignee = request.user
    assignee_id = body.get('assignee_id')
    if assignee_id:
        User = get_user_model()
        candidate = collaboration_users(pl.workspace).filter(
            id=assignee_id, is_active=True, is_staff=True
        ).first() if str(assignee_id).isdecimal() and len(str(assignee_id)) <= 18 else None
        if not candidate:
            return JsonResponse({'ok': False, 'error': 'Choose an available staff member.'}, status=400)
        assignee = candidate

    sales_lead = accept_pending_whatsapp_lead(
        pl,
        actor=request.user,
        assignee=assignee,
        category=(body.get('category') or '').strip(),
        title=(body.get('title') or '').strip(),
    )
    return JsonResponse({
        'ok': True,
        'sales_lead_id': sales_lead.id,
        'sales_lead_code': sales_lead.lead_code,
        'sales_lead_url': reverse('crm_lead_detail', args=[sales_lead.id]),
        'claimed_by_name': assignee.get_full_name() or assignee.username,
    })


@login_required
@require_POST
def whatsapp_pending_lead_revoke_api(request, lead_id):
    if not request.user.is_staff or not user_has_staff_access(request.user, "whatsapp_desk"):
        return _forbidden_json()

    pl = WhatsAppPendingLead.objects.filter(workspace=getattr(request, 'current_workspace', None), id=lead_id).first()
    if not pl:
        return JsonResponse({'ok': False, 'error': 'Pending lead not found.'}, status=404)

    try:
        body = json.loads(request.body.decode('utf-8') or '{}')
    except Exception:
        body = {}

    revoke_pending_whatsapp_lead(pl, actor=request.user, reason=(body.get('reason') or '').strip())
    return JsonResponse({'ok': True, 'status': pl.status})


@login_required
@require_POST
def whatsapp_pending_lead_dismiss_api(request, lead_id):
    if not request.user.is_staff or not user_has_staff_access(request.user, "whatsapp_desk"):
        return _forbidden_json()

    pl = WhatsAppPendingLead.objects.filter(workspace=getattr(request, 'current_workspace', None), id=lead_id).first()
    if not pl:
        return JsonResponse({'ok': False, 'error': 'Pending lead not found.'}, status=404)

    try:
        body = json.loads(request.body.decode('utf-8') or '{}')
    except Exception:
        body = {}

    dismiss_pending_whatsapp_lead(pl, actor=request.user, reason=(body.get('reason') or '').strip())
    return JsonResponse({'ok': True, 'status': pl.status})


@login_required
@require_GET
def whatsapp_inbox_crm_context_api(request, phone):
    """
    Returns full CRM context for a given customer phone number:
    all job tickets, active tickets, total spend, pending amount, etc.
    """
    if not request.user.is_staff or not user_has_staff_access(request.user, "whatsapp_desk"):
        return _forbidden_json()

    phone_digits = ''.join(ch for ch in str(phone) if ch.isdigit())
    last_10 = phone_digits[-10:] if len(phone_digits) >= 10 else phone_digits

    if len(last_10) != 10:
        return JsonResponse({'ok': True, 'found': False, 'tickets': []})

    tickets = list(JobTicket.objects.filter(workspace=getattr(request, 'current_workspace', None), customer_phone__endswith=last_10).select_related('assigned_to__user', 'rack').prefetch_related('service_logs').order_by('-created_at'))
    if not tickets:
        return JsonResponse({'ok': True, 'found': False, 'tickets': []})

    primary_customer = tickets[0]
    from .views.helpers import calculate_job_totals
    calculate_job_totals(tickets)
    total_spend = sum(t.grand_total for t in tickets if t.status == 'Closed')
    active_statuses = {code for code, _ in JobTicket.STATUS_CHOICES} - {'Closed', 'Returned'}
    active_tickets = [t for t in tickets if t.status in active_statuses]

    tickets_data = []
    for t in tickets:
        tickets_data.append({
            'id': t.id,
            'job_code': t.job_code,
            'device_type': t.device_type,
            'device_brand': t.device_brand,
            'device_model': t.device_model,
            'status': t.status,
            'status_display': t.get_status_display(),
            'reported_issue': t.reported_issue,
            'technician_name': (t.assigned_to.user.get_full_name() or t.assigned_to.user.username) if t.assigned_to and t.assigned_to.user_id else 'Unassigned',
            'estimated_amount': str(t.estimated_amount or 0),
            'final_amount': str(t.grand_total),
            'advance_paid': str(t.amount_paid or 0),
            'rack_location': t.rack_location_display if t.rack_id else '',
            'created_at': timezone.localtime(t.created_at).strftime('%d-%m-%Y %H:%M') if t.created_at else '',
            'is_active': t.status in active_statuses,
        })

    return JsonResponse({
        'ok': True,
        'found': True,
        'customer': {
            'name': primary_customer.customer_name,
            'phone': primary_customer.customer_phone,
            'email': getattr(primary_customer, 'customer_email', '') or '',
            'total_tickets': len(tickets),
            'active_tickets_count': len(active_tickets),
            'total_spend': str(total_spend),
        },
        'tickets': tickets_data,
    })
