import json
from decimal import Decimal
import requests

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .models import JobTicket, WhatsAppIntegrationSettings
from .access_control import user_has_staff_access
from .whatsapp_service import (
    get_bridge_status,
    get_cloud_status,
    logout_bridge_session,
    process_whatsapp_webhook_payload,
    render_daily_report_message,
    restart_bridge_session,
    send_bridge_text_message,
    send_cloud_template_message,
    send_cloud_text_message,
    send_daily_whatsapp_report,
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
def whatsapp_bridge_status_api(request):
    if not request.user.is_staff:
        return _forbidden_json()

    result = get_bridge_status()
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

    result = restart_bridge_session()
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

    result = send_bridge_text_message(phone, message)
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


@login_required
def whatsapp_inbox_view(request):
    """
    Renders the WhatsApp Web Desk inbox interface.
    """
    if not request.user.is_staff or not user_has_staff_access(request.user, "whatsapp_desk"):
        return redirect('unauthorized')

    settings_obj = WhatsAppIntegrationSettings.get_settings()
    bridge_url = getattr(settings_obj, 'bridge_api_url', 'http://127.0.0.1:3001').rstrip('/')
    return render(request, 'job_tickets/whatsapp_inbox.html', {
        'bridge_api_url': bridge_url,
    })


@login_required
@require_GET
def whatsapp_inbox_chats_api(request):
    """
    Proxies to WhatsApp bridge /api/chats and enriches the chats
    with BOTGI CRM context (customer name, open ticket count, latest job code).
    """
    if not request.user.is_staff:
        return _forbidden_json()

    settings_obj = WhatsAppIntegrationSettings.get_settings()
    bridge_url = getattr(settings_obj, 'bridge_api_url', 'http://127.0.0.1:3001').rstrip('/')

    try:
        resp = requests.get(f"{bridge_url}/api/chats", timeout=5)
        data = resp.json()
    except Exception as e:
        return JsonResponse({'ok': False, 'error': f"Failed to connect to WhatsApp bridge: {e}", 'chats': []}, status=503)

    if not data.get('ok'):
        return JsonResponse(data, status=resp.status_code if 'resp' in locals() else 500)

    chats = data.get('chats') or []
    # Enrich with CRM tickets
    for chat in chats:
        phone_raw = chat.get('phone') or ''
        if not phone_raw and str(chat.get('id', '')).endswith('@c.us'):
            phone_raw = str(chat.get('id', '')).split('@')[0]
        phone_digits = ''.join(ch for ch in str(phone_raw) if ch.isdigit())
        last_10 = phone_digits[-10:] if len(phone_digits) >= 10 else ''
        tickets = []
        if last_10 and len(last_10) == 10:
            tickets = list(JobTicket.objects.filter(customer_phone__icontains=last_10).order_by('-created_at')[:3])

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

    return JsonResponse({'ok': True, 'chats': chats, 'count': len(chats)})


@login_required
@require_GET
def whatsapp_inbox_messages_api(request, chat_id):
    """
    Fetches message history for a specific chat from the WhatsApp bridge.
    Optional ?mark_read=1 will also mark the chat as seen.
    """
    if not request.user.is_staff:
        return _forbidden_json()

    settings_obj = WhatsAppIntegrationSettings.get_settings()
    bridge_url = getattr(settings_obj, 'bridge_api_url', 'http://127.0.0.1:3001').rstrip('/')
    limit = request.GET.get('limit', 50)

    try:
        url = f"{bridge_url}/api/chats/{chat_id}/messages?limit={limit}"
        resp = requests.get(url, timeout=6)
        data = resp.json()
    except Exception as e:
        return JsonResponse({'ok': False, 'error': f"Failed to fetch messages: {e}", 'messages': []}, status=503)

    if request.GET.get('mark_read') == '1':
        try:
            requests.post(f"{bridge_url}/api/chats/{chat_id}/mark-read", timeout=2)
        except Exception:
            pass

    return JsonResponse(data, status=resp.status_code)


@login_required
@csrf_exempt
@require_POST
def whatsapp_inbox_send_api(request, chat_id):
    """
    Sends a WhatsApp message to chat_id via WhatsApp bridge.
    """
    if not request.user.is_staff:
        return _forbidden_json()

    try:
        body = json.loads(request.body.decode('utf-8') or '{}')
    except Exception:
        return JsonResponse({'ok': False, 'error': 'Invalid JSON body'}, status=400)

    message = (body.get('message') or '').strip()
    phone = (body.get('phone') or '').strip()
    if not message:
        return JsonResponse({'ok': False, 'error': 'Message text is required'}, status=400)

    settings_obj = WhatsAppIntegrationSettings.get_settings()
    bridge_url = getattr(settings_obj, 'bridge_api_url', 'http://127.0.0.1:3001').rstrip('/')

    try:
        payload = {'message': message}
        if phone:
            payload['phone'] = phone
        resp = requests.post(f"{bridge_url}/api/chats/{chat_id}/send", json=payload, timeout=20)
        return JsonResponse(resp.json(), status=resp.status_code)
    except Exception as e:
        return JsonResponse({'ok': False, 'error': f"Failed to send message: {e}"}, status=503)


@login_required
@require_GET
def whatsapp_inbox_crm_context_api(request, phone):
    """
    Returns full CRM context for a given customer phone number:
    all job tickets, active tickets, total spend, pending amount, etc.
    """
    if not request.user.is_staff:
        return _forbidden_json()

    phone_digits = ''.join(ch for ch in str(phone) if ch.isdigit())
    last_10 = phone_digits[-10:] if len(phone_digits) >= 10 else phone_digits

    if not last_10:
        return JsonResponse({'ok': True, 'found': False, 'tickets': []})

    tickets = list(JobTicket.objects.filter(customer_phone__icontains=last_10).order_by('-created_at'))
    if not tickets:
        return JsonResponse({'ok': True, 'found': False, 'tickets': []})

    primary_customer = tickets[0]
    total_spend = sum(t.final_amount or t.estimated_amount or 0 for t in tickets)
    active_statuses = ['PENDING', 'ACCEPTED', 'UNDER_INSPECTION', 'IN_PROGRESS', 'WAITING_FOR_PARTS', 'SPECIALIZED_SERVICE', 'COMPLETED']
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
            'technician_name': t.assigned_technician.get_full_name() if t.assigned_technician else (t.assigned_technician.username if t.assigned_technician else 'Unassigned'),
            'estimated_amount': str(t.estimated_amount or 0),
            'final_amount': str(t.final_amount or 0),
            'advance_paid': str(t.advance_paid or 0),
            'rack_location': t.rack_location.name if t.rack_location else '',
            'created_at': t.created_at.strftime('%d-%m-%Y %H:%M') if t.created_at else '',
            'is_active': t.status in active_statuses,
        })

    return JsonResponse({
        'ok': True,
        'found': True,
        'customer': {
            'name': primary_customer.customer_name,
            'phone': primary_customer.customer_phone,
            'email': primary_customer.customer_email or '',
            'total_tickets': len(tickets),
            'active_tickets_count': len(active_tickets),
            'total_spend': str(total_spend),
        },
        'tickets': tickets_data,
    })
