import base64
from datetime import datetime, timezone as dt_timezone, timedelta
import hashlib
import hmac
import json
import logging
import mimetypes
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import requests
from django.conf import settings as django_settings
from django.core.files.base import ContentFile
from django.db import connection, transaction
from django.urls import reverse
from django.utils import timezone

from .models import (
    CompanyProfile,
    JobTicket,
    MessageQueue,
    WhatsAppDeskMessage,
    WhatsAppDeskThread,
    WhatsAppIntegrationSettings,
    WhatsAppNotificationLog,
    WhatsAppPendingLead,
)
from .models_crm import CRMNotification, LeadActivityLog, SalesLead, create_crm_notification

logger = logging.getLogger(__name__)

_dispatch_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix='wa_dispatcher')

RECEIPT_TOKEN_MAX_AGE_SECONDS = 60 * 60 * 24
GRAPH_API_BASE_URL = 'https://graph.facebook.com'
DEFAULT_API_TIMEOUT = 15
DEFAULT_BRIDGE_TIMEOUT = 45
DEFAULT_TEMPLATE_LANGUAGE_CODE = 'en_US'
DEFAULT_GRAPH_API_VERSION = 'v23.0'
PLACEHOLDER_PATTERN = re.compile(r'{([a-zA-Z_][a-zA-Z0-9_]*)}')


def _settings() -> WhatsAppIntegrationSettings:
    return WhatsAppIntegrationSettings.get_settings()


def _b64url_encode(raw_bytes: bytes) -> str:
    return base64.urlsafe_b64encode(raw_bytes).decode('utf-8').rstrip('=')


def _b64url_decode(encoded_text: str) -> bytes:
    padding = '=' * (-len(encoded_text) % 4)
    return base64.urlsafe_b64decode(f"{encoded_text}{padding}")


def _is_local_or_private_url(url: str) -> bool:
    try:
        from urllib.parse import urlparse
        hostname = (urlparse(url).hostname or '').lower()
        if not hostname:
            return True
        if hostname in {'127.0.0.1', 'localhost', '::1', '0.0.0.0'}:
            return True
        if hostname.startswith('192.168.') or hostname.startswith('10.') or hostname.startswith('172.'):
            return True
    except Exception:
        pass
    return False


def _public_base_url(settings_obj: WhatsAppIntegrationSettings) -> str:
    from .middleware import get_last_known_base_url
    current_active = get_last_known_base_url()

    raw_url = (settings_obj.public_site_url or '').strip()

    # If the user is currently using a specific domain (e.g. http://192.168.1.2:3000),
    # and either:
    # 1. No public_site_url is configured, OR
    # 2. public_site_url is a local/private network URL that doesn't match current_active,
    # then automatically replace it with the currently active domain.
    if current_active:
        if not raw_url or _is_local_or_private_url(raw_url):
            return current_active

    if not raw_url:
        raw_url = current_active or getattr(django_settings, 'PUBLIC_BASE_URL', '') or 'http://127.0.0.1:3000'
    if raw_url.startswith('http://') or raw_url.startswith('https://'):
        return raw_url.rstrip('/')
    return f"http://{raw_url}".rstrip('/')


def _build_status_link(settings_obj: WhatsAppIntegrationSettings, job: JobTicket) -> str:
    base_url = _public_base_url(settings_obj)
    if not base_url:
        return ''
    token = create_receipt_access_token(job)
    return f"{base_url}{reverse('client_status', args=[job.job_code])}?token={token}&utm_source=WhatsApp"


def _build_receipt_link(settings_obj: WhatsAppIntegrationSettings, job: JobTicket) -> str:
    base_url = _public_base_url(settings_obj)
    if not base_url:
        return ''
    token = create_receipt_access_token(job)
    return f"{base_url}{reverse('job_creation_receipt_public', args=[job.job_code])}?token={token}&autoprint=0&utm_source=WhatsApp"


def _build_receipt_pdf_link(settings_obj: WhatsAppIntegrationSettings, job: JobTicket) -> str:
    base_url = _public_base_url(settings_obj)
    if not base_url:
        return ''
    token = create_receipt_access_token(job)
    return f"{base_url}{reverse('job_creation_receipt_pdf_public', args=[job.job_code])}?token={token}"


def _build_job_ticket_pdf_url(settings_obj: WhatsAppIntegrationSettings, job: JobTicket) -> str:
    if settings_obj.delivery_method in ('bridge', 'external'):
        return _build_receipt_link(settings_obj, job)
    return _build_receipt_pdf_link(settings_obj, job)


def _job_ticket_pdf_filename(job: JobTicket) -> str:
    safe_job_code = re.sub(r'[^a-zA-Z0-9_.-]+', '-', job.job_code).strip('-') or 'job-ticket'
    return f"{safe_job_code}.pdf"


def create_receipt_access_token(job: JobTicket, issued_at=None) -> str:
    issued_ts = int((issued_at or timezone.now()).timestamp())
    payload = f"{job.job_code}:{job.customer_phone}:{issued_ts}".encode('utf-8')
    signature = hmac.new(django_settings.SECRET_KEY.encode('utf-8'), payload, hashlib.sha256).digest()
    return f"{_b64url_encode(payload)}.{_b64url_encode(signature)}"


def verify_receipt_access_token(
    job: JobTicket,
    token: str,
    max_age_seconds: int | None = RECEIPT_TOKEN_MAX_AGE_SECONDS,
) -> bool:
    if not token:
        return False
    parts = token.split('.')
    if len(parts) != 2:
        return False

    payload_b64, signature_b64 = parts
    try:
        payload = _b64url_decode(payload_b64)
    except (ValueError, TypeError):
        return False

    expected_signature = hmac.new(django_settings.SECRET_KEY.encode('utf-8'), payload, hashlib.sha256).digest()
    if not hmac.compare_digest(_b64url_encode(expected_signature), signature_b64):
        return False

    try:
        payload_text = payload.decode('utf-8')
        job_code, phone, issued_raw = payload_text.split(':', 2)
        issued_ts = int(issued_raw)
    except (ValueError, UnicodeDecodeError):
        return False

    if job_code != job.job_code:
        return False
    if phone != job.customer_phone:
        return False

    if max_age_seconds is not None and max_age_seconds > 0:
        now_ts = int(timezone.now().timestamp())
        if issued_ts > now_ts + 60 or now_ts - issued_ts > max_age_seconds:
            return False

    return True


def _phone_to_international(raw_phone: str, default_country_code: str) -> str:
    digits = ''.join(ch for ch in (raw_phone or '') if ch.isdigit())
    if not digits or len(digits) < 7:
        return ''
    if digits.startswith('00'):
        digits = digits[2:]

    country_code = ''.join(ch for ch in (default_country_code or '') if ch.isdigit())
    # Handle domestic trunk zero (e.g. 09876543210 -> 9876543210 in India / 10-digit systems)
    if digits.startswith('0') and len(digits) == 11 and (not country_code or country_code == '91'):
        digits = digits[1:]
    elif digits.startswith('0') and len(digits) > 10:
        digits = digits.lstrip('0')

    if len(digits) >= 11:
        return digits

    if country_code:
        return f"{country_code}{digits}"
    return digits


def _graph_api_url(settings_obj: WhatsAppIntegrationSettings, path: str) -> str:
    version = (settings_obj.api_version or DEFAULT_GRAPH_API_VERSION).strip() or DEFAULT_GRAPH_API_VERSION
    return f"{GRAPH_API_BASE_URL}/{version}/{path.lstrip('/')}"


def _cloud_api_request(
    method: str,
    path: str,
    *,
    payload: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    settings_obj: WhatsAppIntegrationSettings | None = None,
) -> dict[str, Any]:
    settings_obj = settings_obj or _settings()
    access_token = (settings_obj.access_token or '').strip()
    if not access_token:
        return {
            'ok': False,
            'status': 400,
            'error': 'WhatsApp Cloud API access token is missing.',
            'data': None,
        }

    try:
        response = requests.request(
            method.upper(),
            _graph_api_url(settings_obj, path),
            headers={
                'Authorization': f"Bearer {access_token}",
                'Content-Type': 'application/json',
            },
            json=payload,
            params=params,
            timeout=DEFAULT_API_TIMEOUT,
        )
    except requests.RequestException as exc:
        return {
            'ok': False,
            'status': None,
            'error': str(exc),
            'data': None,
        }

    try:
        data = response.json()
    except ValueError:
        data = {'raw': response.text}

    error_message = ''
    if not response.ok:
        if isinstance(data, dict) and isinstance(data.get('error'), dict):
            error_message = data['error'].get('message') or json.dumps(data['error'], default=str)
        else:
            error_message = json.dumps(data, default=str) if data else response.text

    return {
        'ok': response.ok,
        'status': response.status_code,
        'error': error_message,
        'data': data,
    }


def _bridge_base_url(settings_obj: WhatsAppIntegrationSettings) -> str:
    raw_url = (settings_obj.bridge_base_url or '').strip()
    if not raw_url:
        return ''
    if raw_url.startswith('http://') or raw_url.startswith('https://'):
        return raw_url.rstrip('/')
    return f"http://{raw_url}".rstrip('/')


def _bridge_api_request(
    method: str,
    path: str,
    *,
    payload: dict[str, Any] | None = None,
    settings_obj: WhatsAppIntegrationSettings | None = None,
) -> dict[str, Any]:
    settings_obj = settings_obj or _settings()
    if settings_obj.delivery_method == 'external':
        from .whatsender import gateway
        return gateway(settings_obj, method, path, payload)
    base_url = _bridge_base_url(settings_obj)
    if not base_url:
        return {
            'ok': False,
            'status': 400,
            'error': 'WhatsApp bridge base URL is missing.',
            'data': None,
        }

    headers = {}
    bridge_secret = (getattr(settings_obj, 'bridge_api_secret', '') or os.environ.get('WA_BRIDGE_SECRET', '')).strip()
    if bridge_secret:
        headers['X-Bridge-Secret'] = bridge_secret

    try:
        response = requests.request(
            method.upper(),
            f"{base_url}/{path.lstrip('/')}",
            json=payload,
            headers=headers or None,
            timeout=DEFAULT_BRIDGE_TIMEOUT,
        )
    except requests.RequestException as exc:
        return {
            'ok': False,
            'status': None,
            'error': str(exc),
            'data': None,
        }

    try:
        data = response.json()
    except ValueError:
        data = {'raw': response.text}

    payload_ok = data.get('ok') if isinstance(data, dict) else None
    ok = response.ok and payload_ok is not False
    error_message = ''
    if not ok:
        if isinstance(data, dict):
            error_message = data.get('message') or data.get('error') or json.dumps(data, default=str)
        else:
            error_message = response.text

    return {
        'ok': ok,
        'status': response.status_code,
        'error': error_message,
        'data': data,
    }


def _extract_graph_message_id(data: Any) -> str:
    if not isinstance(data, dict):
        return ''
    messages = data.get('messages')
    if isinstance(messages, list) and messages:
        first_message = messages[0] or {}
        if isinstance(first_message, dict):
            return (first_message.get('id') or '').strip()
    return ''


def _extract_bridge_message_id(data: Any) -> str:
    if not isinstance(data, dict):
        return ''
    for key in ('messageId', 'message_id', 'id'):
        value = data.get(key)
        if value:
            return str(value).strip()
    delivery = data.get('delivery')
    if isinstance(delivery, dict):
        for key in ('messageId', 'message_id', 'id'):
            value = delivery.get(key)
            if value:
                return str(value).strip()
    return ''


def get_cloud_status() -> dict[str, Any]:
    settings_obj = _settings()
    missing = [
        field_name
        for field_name in ('api_version', 'phone_number_id', 'access_token')
        if not getattr(settings_obj, field_name, '').strip()
    ]
    if missing:
        return {
            'ok': False,
            'status': 400,
            'error': f"Missing required WhatsApp Cloud API settings: {', '.join(missing)}.",
            'data': {'configured': False, 'missing': missing},
        }

    result = _cloud_api_request(
        'GET',
        settings_obj.phone_number_id,
        params={'fields': 'display_phone_number,verified_name,quality_rating,code_verification_status'},
        settings_obj=settings_obj,
    )
    if isinstance(result.get('data'), dict):
        result['data']['configured'] = True
        result['data']['missing'] = []
    return result


def get_bridge_status(settings_obj=None) -> dict[str, Any]:
    settings_obj = settings_obj or _settings()
    if settings_obj.delivery_method == 'external':
        return _bridge_api_request('GET', '/api/session/status', settings_obj=settings_obj)
    from .whatsapp_bridge_manager import bridge_process_snapshot, ensure_bridge_running

    process_info = ensure_bridge_running(settings_obj)
    result = _bridge_api_request('GET', '/api/session/status', settings_obj=settings_obj)
    if not isinstance(result.get('data'), dict):
        result['data'] = {}
    result['data']['configured'] = bool(_bridge_base_url(settings_obj))
    result['data']['baseUrl'] = _bridge_base_url(settings_obj)
    result['data']['process'] = process_info or bridge_process_snapshot(settings_obj)
    return result


def restart_bridge_session(*, clear_session: bool = False) -> dict[str, Any]:
    settings_obj = _settings()
    from .whatsapp_bridge_manager import can_manage_bridge, restart_bridge

    if can_manage_bridge(settings_obj):
        process_result = restart_bridge(settings_obj, clear_session=clear_session)
        if not process_result.get('ok'):
            return {
                'ok': False,
                'status': None,
                'error': process_result.get('error') or 'Failed to restart WhatsApp bridge process.',
                'data': process_result,
            }
        time.sleep(1)
        status_result = _bridge_api_request('GET', '/api/session/status', settings_obj=settings_obj)
        if not isinstance(status_result.get('data'), dict):
            status_result['data'] = {}
        status_result['data']['process'] = process_result.get('process') or {}
        status_result['ok'] = True
        return status_result

    return _bridge_api_request(
        'POST',
        '/api/session/restart',
        payload={'clear_session': clear_session} if clear_session else None,
        settings_obj=settings_obj,
    )


def logout_bridge_session() -> dict[str, Any]:
    settings_obj = _settings()
    result = _bridge_api_request('POST', '/api/session/logout', settings_obj=settings_obj)
    if result.get('ok'):
        return result

    from .whatsapp_bridge_manager import can_manage_bridge, restart_bridge

    if not can_manage_bridge(settings_obj):
        return result

    process_result = restart_bridge(settings_obj, clear_session=True)
    return {
        'ok': bool(process_result.get('ok')),
        'status': result.get('status'),
        'error': '' if process_result.get('ok') else (process_result.get('error') or result.get('error', '')),
        'data': process_result,
    }


def send_cloud_text_message(
    phone_number: str,
    message: str,
    *,
    reply_to_message_id: str = '',
    settings_obj=None,
) -> dict[str, Any]:
    settings_obj = settings_obj or _settings()
    phone_number_id = (settings_obj.phone_number_id or '').strip()
    target = _phone_to_international(phone_number, settings_obj.default_country_code)
    message = (message or '').strip()

    if not phone_number_id:
        return {'ok': False, 'status': 400, 'error': 'Phone Number ID is missing.', 'data': None}
    if not target:
        return {'ok': False, 'status': 400, 'error': 'Invalid target phone number.', 'data': None}
    if not message:
        return {'ok': False, 'status': 400, 'error': 'Message is required.', 'data': None}

    payload: dict[str, Any] = {
        'messaging_product': 'whatsapp',
        'to': target,
        'type': 'text',
        'text': {
            'body': message,
            'preview_url': False,
        },
    }
    if reply_to_message_id:
        payload['context'] = {'message_id': reply_to_message_id}

    result = _cloud_api_request(
        'POST',
        f"{phone_number_id}/messages",
        payload=payload,
        settings_obj=settings_obj,
    )
    result['message_id'] = _extract_graph_message_id(result.get('data'))
    return result


def upload_cloud_media(file_obj, mime_type: str = '', filename: str = '', *, settings_obj=None) -> dict[str, Any]:
    """Upload a local media file to Meta Graph API and return {'ok', 'media_id', ...}."""
    settings_obj = settings_obj or _settings()
    phone_number_id = (settings_obj.phone_number_id or '').strip()
    access_token = (settings_obj.access_token or '').strip()
    if not phone_number_id or not access_token:
        return {'ok': False, 'status': 400, 'error': 'Cloud API credentials are missing.'}

    fname = filename or getattr(file_obj, 'name', 'attachment')
    guessed_mime = mime_type or mimetypes.guess_type(fname)[0] or 'application/octet-stream'
    if hasattr(file_obj, 'seek'):
        file_obj.seek(0)

    try:
        resp = requests.post(
            _graph_api_url(settings_obj, f"{phone_number_id}/media"),
            headers={'Authorization': f"Bearer {access_token}"},
            data={'messaging_product': 'whatsapp', 'type': guessed_mime},
            files={'file': (os.path.basename(fname), file_obj, guessed_mime)},
            timeout=DEFAULT_CLOUD_TIMEOUT,
        )
        data = resp.json() if resp.content else {}
    except Exception as exc:
        return {'ok': False, 'status': None, 'error': str(exc), 'data': None}

    media_id = (data.get('id') or '').strip() if isinstance(data, dict) else ''
    return {
        'ok': bool(resp.ok and media_id),
        'status': resp.status_code,
        'media_id': media_id,
        'error': '' if (resp.ok and media_id) else (data.get('error', {}).get('message') if isinstance(data, dict) else resp.text),
        'data': data,
    }


def send_cloud_media_message(
    phone_number: str,
    media_type: str,
    *,
    media_id: str = '',
    link: str = '',
    caption: str = '',
    filename: str = '',
    reply_to_message_id: str = '',
    settings_obj=None,
) -> dict[str, Any]:
    """Send image, document, audio, or video via Meta Cloud API."""
    settings_obj = settings_obj or _settings()
    phone_number_id = (settings_obj.phone_number_id or '').strip()
    target = _phone_to_international(phone_number, settings_obj.default_country_code)
    mtype = media_type if media_type in {'image', 'document', 'audio', 'video'} else 'document'

    if not phone_number_id:
        return {'ok': False, 'status': 400, 'error': 'Phone Number ID is missing.', 'data': None}
    if not target:
        return {'ok': False, 'status': 400, 'error': 'Invalid target phone number.', 'data': None}
    if not media_id and not link:
        return {'ok': False, 'status': 400, 'error': 'Media ID or link is required.', 'data': None}

    media_obj: dict[str, Any] = {'id': media_id} if media_id else {'link': link}
    if caption and mtype in {'image', 'document', 'video'}:
        media_obj['caption'] = caption
    if filename and mtype == 'document':
        media_obj['filename'] = filename

    payload: dict[str, Any] = {
        'messaging_product': 'whatsapp',
        'to': target,
        'type': mtype,
        mtype: media_obj,
    }
    if reply_to_message_id:
        payload['context'] = {'message_id': reply_to_message_id}

    result = _cloud_api_request(
        'POST',
        f"{phone_number_id}/messages",
        payload=payload,
        settings_obj=settings_obj,
    )
    result['message_id'] = _extract_graph_message_id(result.get('data'))
    return result


def download_cloud_media(media_id: str, settings_obj: WhatsAppIntegrationSettings | None = None) -> tuple[ContentFile | None, str, str]:
    """Download an inbound Meta Cloud API media binary by media_id."""
    settings_obj = settings_obj or _settings()
    access_token = (settings_obj.access_token or '').strip()
    if not access_token or not media_id:
        return None, '', ''

    try:
        meta_resp = requests.get(
            _graph_api_url(settings_obj, media_id),
            headers={'Authorization': f"Bearer {access_token}"},
            timeout=10,
        )
        if not meta_resp.ok:
            return None, '', ''
        meta_json = meta_resp.json()
        media_url = (meta_json.get('url') or '').strip()
        mime_type = (meta_json.get('mime_type') or 'application/octet-stream').strip()
        if not media_url:
            return None, mime_type, ''

        file_resp = requests.get(
            media_url,
            headers={'Authorization': f"Bearer {access_token}"},
            timeout=20,
        )
        if not file_resp.ok:
            return None, mime_type, ''
        ext = mimetypes.guess_extension(mime_type.split(';')[0].strip()) or '.bin'
        fname = f"wa_{media_id}{ext}"
        return ContentFile(file_resp.content, name=fname), mime_type, fname
    except Exception as exc:
        logger.warning("Failed to download Meta Cloud media %s: %s", media_id, exc)
        return None, '', ''


def send_cloud_template_message(
    phone_number: str,
    template_name: str,
    language_code: str,
    body_parameters: list[dict[str, str]] | None = None,
    button_url_suffix: str = '',
    button_index: str = '0',
    settings_obj=None,
) -> dict[str, Any]:
    settings_obj = settings_obj or _settings()
    phone_number_id = (settings_obj.phone_number_id or '').strip()
    target = _phone_to_international(phone_number, settings_obj.default_country_code)
    template_name = (template_name or '').strip()
    language_code = (language_code or settings_obj.template_language_code or DEFAULT_TEMPLATE_LANGUAGE_CODE).strip()

    if not phone_number_id:
        return {'ok': False, 'status': 400, 'error': 'Phone Number ID is missing.', 'data': None}
    if not target:
        return {'ok': False, 'status': 400, 'error': 'Invalid target phone number.', 'data': None}
    if not template_name:
        return {'ok': False, 'status': 400, 'error': 'Template name is required.', 'data': None}

    def build_template_payload(current_language_code: str, current_button_url_suffix: str = '') -> dict[str, Any]:
        template_payload: dict[str, Any] = {
            'name': template_name,
            'language': {'code': current_language_code or DEFAULT_TEMPLATE_LANGUAGE_CODE},
        }
        if body_parameters:
            template_payload['components'] = [{'type': 'body', 'parameters': body_parameters}]
        if current_button_url_suffix:
            components = template_payload.setdefault('components', [])
            components.append(
                {
                    'type': 'button',
                    'sub_type': 'url',
                    'index': str(button_index),
                    'parameters': [
                        {
                            'type': 'text',
                            'text': current_button_url_suffix,
                        }
                    ],
                }
            )
        return template_payload

    def send_once(current_language_code: str, current_button_url_suffix: str = '') -> dict[str, Any]:
        result = _cloud_api_request(
            'POST',
            f"{phone_number_id}/messages",
            payload={
                'messaging_product': 'whatsapp',
                'to': target,
                'type': 'template',
                'template': build_template_payload(current_language_code, current_button_url_suffix),
            },
            settings_obj=settings_obj,
        )
        result['message_id'] = _extract_graph_message_id(result.get('data'))
        return result

    def error_text(result: dict[str, Any]) -> str:
        parts: list[str] = []
        if result.get('error'):
            parts.append(str(result['error']))
        data = result.get('data')
        if isinstance(data, dict):
            error_payload = data.get('error')
            if isinstance(error_payload, dict):
                for key in ('message', 'type', 'code'):
                    value = error_payload.get(key)
                    if value not in (None, ''):
                        parts.append(str(value))
                error_data = error_payload.get('error_data')
                if isinstance(error_data, dict):
                    details = error_data.get('details')
                    if details:
                        parts.append(str(details))
        return ' '.join(parts).strip().lower()

    def is_translation_missing(result: dict[str, Any]) -> bool:
        if result.get('ok'):
            return False
        return 'template name' in error_text(result) and 'does not exist in' in error_text(result)

    def is_button_mismatch(result: dict[str, Any]) -> bool:
        if result.get('ok'):
            return False
        text = error_text(result)
        if 'button' not in text:
            return False
        return any(
            token in text
            for token in (
                'localizable_params',
                'parameter',
                'component',
                'sub_type',
                'buttons',
            )
        )

    candidate_language_codes: list[str] = []
    for candidate in (
        language_code,
        language_code.split('_', 1)[0] if '_' in language_code else '',
        DEFAULT_TEMPLATE_LANGUAGE_CODE if language_code == 'en' else '',
    ):
        candidate = (candidate or '').strip()
        if candidate and candidate not in candidate_language_codes:
            candidate_language_codes.append(candidate)

    last_result: dict[str, Any] | None = None
    for index, candidate_language_code in enumerate(candidate_language_codes):
        result = send_once(candidate_language_code, button_url_suffix)
        if result.get('ok'):
            return result

        last_result = result
        has_more_languages = index < len(candidate_language_codes) - 1
        if is_translation_missing(result) and has_more_languages:
            continue

        if button_url_suffix and is_button_mismatch(result):
            retry_without_button = send_once(candidate_language_code, '')
            if retry_without_button.get('ok'):
                return retry_without_button

            last_result = retry_without_button
            if is_translation_missing(retry_without_button) and has_more_languages:
                continue
            return retry_without_button

        if not is_translation_missing(result) or not has_more_languages:
            return result

    return last_result or send_once(language_code, button_url_suffix)


def send_cloud_document_message(
    phone_number: str,
    pdf_url: str,
    caption: str = '',
    filename: str = 'job-ticket.pdf',
) -> dict[str, Any]:
    settings_obj = _settings()
    phone_number_id = (settings_obj.phone_number_id or '').strip()
    target = _phone_to_international(phone_number, settings_obj.default_country_code)
    pdf_url = (pdf_url or '').strip()

    if not phone_number_id:
        return {'ok': False, 'status': 400, 'error': 'Phone Number ID is missing.', 'data': None}
    if not target:
        return {'ok': False, 'status': 400, 'error': 'Invalid target phone number.', 'data': None}
    if not pdf_url:
        return {'ok': False, 'status': 400, 'error': 'Document URL is required.', 'data': None}

    result = _cloud_api_request(
        'POST',
        f"{phone_number_id}/messages",
        payload={
            'messaging_product': 'whatsapp',
            'to': target,
            'type': 'document',
            'document': {
                'link': pdf_url,
                'caption': caption or '',
                'filename': filename or 'job-ticket.pdf',
            },
        },
        settings_obj=settings_obj,
    )
    result['message_id'] = _extract_graph_message_id(result.get('data'))
    return result


def send_bridge_text_message(phone_number: str, message: str, *, settings_obj=None) -> dict[str, Any]:
    settings_obj = settings_obj or _settings()
    target = _phone_to_international(phone_number, settings_obj.default_country_code)
    message = (message or '').strip()

    if not target:
        return {'ok': False, 'status': 400, 'error': 'Invalid target phone number.', 'data': None}
    if not message:
        return {'ok': False, 'status': 400, 'error': 'Message is required.', 'data': None}

    result = _bridge_api_request(
        'POST',
        '/api/messages/send',
        payload={
            'to': target,
            'message': message,
        },
        settings_obj=settings_obj,
    )
    result['message_id'] = _extract_bridge_message_id(result.get('data'))
    return result


def send_bridge_document_message(
    phone_number: str,
    pdf_url: str,
    caption: str = '',
    filename: str = 'job-ticket.pdf',
) -> dict[str, Any]:
    settings_obj = _settings()
    target = _phone_to_international(phone_number, settings_obj.default_country_code)
    pdf_url = (pdf_url or '').strip()

    if not target:
        return {'ok': False, 'status': 400, 'error': 'Invalid target phone number.', 'data': None}
    if not pdf_url:
        return {'ok': False, 'status': 400, 'error': 'Document URL is required.', 'data': None}

    result = _bridge_api_request(
        'POST',
        '/api/messages/send-pdf',
        payload={
            'to': target,
            'pdf_url': pdf_url,
            'caption': caption or '',
            'filename': filename or 'job-ticket.pdf',
        },
        settings_obj=settings_obj,
    )
    result['message_id'] = _extract_bridge_message_id(result.get('data'))
    return result


def _queue_log_event_type(event_type: str) -> str:
    valid_choices = {choice[0] for choice in WhatsAppNotificationLog.EVENT_CHOICES}
    return event_type if event_type in valid_choices else 'manual'


def _queue_response_payload(raw_payload: Any, error_message: str = '') -> dict[str, Any]:
    if isinstance(raw_payload, dict):
        payload = dict(raw_payload)
    elif raw_payload in (None, ''):
        payload = {}
    else:
        payload = {'raw': raw_payload}

    if error_message and 'error' not in payload:
        payload['error'] = error_message
    return payload


def create_message_queue(
    phone_number: str,
    *,
    job: JobTicket | None = None,
    event_type: str = MessageQueue.EVENT_MANUAL,
    message: str = '',
    pdf_url: str = '',
    caption: str = '',
    filename: str = 'job-ticket.pdf',
) -> dict[str, Any]:
    settings_obj = _settings()
    target = _phone_to_international(phone_number, settings_obj.default_country_code)
    if not target:
        return {
            'ok': False,
            'status': 400,
            'error': 'Invalid target phone number.',
            'data': None,
        }

    message = (message or '').strip()
    pdf_url = (pdf_url or '').strip()
    caption = (caption or '').strip()
    filename = (filename or 'job-ticket.pdf').strip() or 'job-ticket.pdf'

    if not message and not pdf_url:
        return {
            'ok': False,
            'status': 400,
            'error': 'Message or pdf_url is required.',
            'data': None,
        }

    queue = MessageQueue.objects.create(
        job_ticket=job,
        channel=MessageQueue.CHANNEL_WHATSAPP,
        event_type=event_type,
        target_phone=target,
        message=message,
        pdf_url=pdf_url,
        caption=caption,
        filename=filename,
        status=MessageQueue.STATUS_PENDING,
    )

    transaction.on_commit(lambda queue_id=queue.id: dispatch_message_queue_task(queue_id))

    return {
        'ok': True,
        'status': 202,
        'error': '',
        'queued': True,
        'data': {
            'message_queue_id': queue.id,
            'status': queue.status,
            'event_type': queue.event_type,
            'to': queue.target_phone,
        },
    }


def update_message_queue_status(
    queue_id: int,
    status: str,
    *,
    bridge_message_id: str = '',
    bridge_status_code: int | None = None,
    bridge_response: Any = None,
    error_message: str = '',
    transport: str = 'whatsapp-cloud-api',
) -> MessageQueue:
    queue = MessageQueue.objects.select_related('job_ticket').get(pk=queue_id)
    normalized_status = (status or '').strip().lower()
    valid_statuses = {
        MessageQueue.STATUS_PENDING,
        MessageQueue.STATUS_SENT,
        MessageQueue.STATUS_DELIVERED,
        MessageQueue.STATUS_READ,
        MessageQueue.STATUS_FAILED,
    }
    if normalized_status not in valid_statuses:
        raise ValueError('Invalid queue status.')

    now = timezone.now()
    queue.status = normalized_status
    queue.transport = (transport or queue.transport or 'whatsapp-cloud-api').strip()
    queue.bridge_message_id = (bridge_message_id or queue.bridge_message_id or '').strip()
    queue.bridge_status_code = bridge_status_code if bridge_status_code is not None else queue.bridge_status_code
    queue.response_payload = _queue_response_payload(bridge_response, error_message=error_message)
    queue.error_message = (error_message or '').strip()

    update_fields = [
        'status',
        'transport',
        'bridge_message_id',
        'bridge_status_code',
        'response_payload',
        'error_message',
        'updated_at',
    ]

    is_success = normalized_status in {
        MessageQueue.STATUS_SENT,
        MessageQueue.STATUS_DELIVERED,
        MessageQueue.STATUS_READ,
    }

    if is_success:
        if not queue.sent_at:
            queue.sent_at = now
            update_fields.append('sent_at')
        queue.failed_at = None
        queue.next_retry_at = None
        update_fields.extend(['failed_at', 'next_retry_at'])
        if not queue.error_message:
            queue.error_message = ''
    elif normalized_status == MessageQueue.STATUS_FAILED:
        queue.failed_at = now
        update_fields.append('failed_at')
        if queue.retry_count < queue.max_retries:
            backoff_secs = (2 ** queue.retry_count) * 60
            queue.next_retry_at = now + timezone.timedelta(seconds=backoff_secs)
            update_fields.append('next_retry_at')

    queue.save(update_fields=update_fields)

    if queue.job_ticket_id:
        log_message = queue.message or queue.caption or ''
        log_payload = queue.response_payload or {}
        if queue.bridge_message_id and 'bridge_message_id' not in log_payload:
            log_payload['bridge_message_id'] = queue.bridge_message_id
        if queue.bridge_status_code is not None and 'bridge_status_code' not in log_payload:
            log_payload['bridge_status_code'] = queue.bridge_status_code
        if queue.error_message and 'error' not in log_payload:
            log_payload['error'] = queue.error_message

        WhatsAppNotificationLog.objects.update_or_create(
            message_queue=queue,
            defaults={
                'job_ticket': queue.job_ticket,
                'event_type': _queue_log_event_type(queue.event_type),
                'target_phone': queue.target_phone,
                'message': log_message,
                'was_successful': is_success,
                'response_text': json.dumps(log_payload, default=str)[:4000],
            },
        )

    return queue


@transaction.atomic
def update_message_queue_status_by_message_id(
    external_message_id: str,
    status: str,
    *,
    bridge_status_code: int | None = None,
    bridge_response: Any = None,
    error_message: str = '',
    transport: str = 'whatsapp-cloud-api-webhook',
) -> MessageQueue | None:
    external_message_id = (external_message_id or '').strip()
    if not external_message_id:
        return None

    queue = MessageQueue.objects.select_for_update().filter(bridge_message_id=external_message_id).order_by('-created_at').first()
    if not queue:
        return None

    if not _advance_status(queue.status, status):
        return queue
    return update_message_queue_status(
        queue.id,
        status,
        bridge_message_id=external_message_id,
        bridge_status_code=bridge_status_code,
        bridge_response=bridge_response,
        error_message=error_message,
        transport=transport,
    )


def _template_for_event(settings_obj: WhatsAppIntegrationSettings, event_type: str) -> str:
    if event_type == MessageQueue.EVENT_CREATED:
        return settings_obj.created_template
    if event_type == MessageQueue.EVENT_COMPLETED:
        return settings_obj.completed_template
    if event_type == MessageQueue.EVENT_ESTIMATE:
        return settings_obj.estimate_template
    if event_type == MessageQueue.EVENT_FEEDBACK:
        return settings_obj.feedback_template
    return settings_obj.delivered_template


def _template_name_for_event(settings_obj: WhatsAppIntegrationSettings, event_type: str) -> str:
    if event_type == MessageQueue.EVENT_CREATED:
        return (settings_obj.created_template_name or '').strip()
    if event_type == MessageQueue.EVENT_COMPLETED:
        return (settings_obj.completed_template_name or '').strip()
    if event_type == MessageQueue.EVENT_DELIVERED:
        return (settings_obj.delivered_template_name or '').strip()
    if event_type == MessageQueue.EVENT_ESTIMATE:
        return (settings_obj.estimate_template_name or '').strip()
    if event_type == MessageQueue.EVENT_FEEDBACK:
        return (settings_obj.feedback_template_name or '').strip()
    return ''


def _message_context(job: JobTicket, settings_obj: WhatsAppIntegrationSettings) -> dict[str, Any]:
    company = None
    try:
        from .models import CompanyProfile
        company = CompanyProfile.get_profile(workspace=getattr(job, 'workspace', None))
    except Exception:
        pass
    company_name = (company.company_name if company and getattr(company, 'company_name', None) else '').strip() or 'our service center'

    return {
        'company_name': company_name,
        'job_code': job.job_code,
        'customer_name': job.customer_name,
        'customer_phone': job.customer_phone,
        'device_type': job.device_type,
        'device_brand': job.device_brand,
        'device_model': job.device_model,
        'reported_issue': job.reported_issue,
        'status': job.get_status_display(),
        'status_link': _build_status_link(settings_obj, job),
        'receipt_link': _build_receipt_link(settings_obj, job),
        'updated_at': timezone.localtime(job.updated_at).strftime('%d-%m-%Y %I:%M %p'),
        'estimated_delivery': job.estimated_delivery.strftime('%d-%m-%Y') if job.estimated_delivery else '-',
        'estimated_amount': f"Rs {job.estimated_amount:.2f}" if job.estimated_amount is not None else '-',
        'estimation_note': (job.estimation_note or '').strip() or '-',
    }


def _render_message(template: str, job: JobTicket, settings_obj: WhatsAppIntegrationSettings) -> str:
    context = _message_context(job, settings_obj)
    try:
        return template.format(**context).strip()
    except KeyError as exc:
        logger.warning('WhatsApp template placeholder missing: %s', exc)
        return (
            f"Hello {job.customer_name}, your ticket {job.job_code} update:\n"
            f"Status: {job.get_status_display()}"
        )


def _render_created_pdf_caption(job: JobTicket, settings_obj: WhatsAppIntegrationSettings) -> str:
    caption_template = (
        (settings_obj.created_template or '').strip()
        or (settings_obj.created_pdf_caption_template or '').strip()
        or "Job Ticket {job_code}"
    )
    caption = _render_message(caption_template, job, settings_obj)
    context = _message_context(job, settings_obj)

    receipt_link = context.get('receipt_link') or ''
    status_link = context.get('status_link') or ''
    additions = []
    if receipt_link and receipt_link not in caption:
        additions.append(f"Receipt: {receipt_link}")
    if status_link and status_link not in caption:
        additions.append(f"Track status: {status_link}")
    if additions:
        caption = f"{caption}\n" + "\n".join(additions)
    return caption.strip()


def _template_body_parameters(template: str, context: dict[str, Any]) -> list[dict[str, str]]:
    parameters: list[dict[str, str]] = []
    for placeholder_name in PLACEHOLDER_PATTERN.findall(template or ''):
        value = str(context.get(placeholder_name, '') or '').strip()
        parameters.append({'type': 'text', 'text': value[:1024] or '-'})
    return parameters


def _status_button_suffix(job: JobTicket) -> str:
    return f"{job.job_code}/"


def _deliver_template_queue(queue: MessageQueue) -> tuple[dict[str, Any], str]:
    settings_obj = _settings()
    if not queue.job_ticket_id:
        return (
            {'ok': False, 'status': 400, 'error': 'Template delivery requires an attached job ticket.', 'data': None},
            'whatsapp-cloud-api-template',
        )

    template_name = _template_name_for_event(settings_obj, queue.event_type)
    if not template_name:
        return (
            {'ok': False, 'status': 400, 'error': 'Approved template name is not configured for this event.', 'data': None},
            'whatsapp-cloud-api-template',
        )

    context = _message_context(queue.job_ticket, settings_obj)
    body_parameters = _template_body_parameters(_template_for_event(settings_obj, queue.event_type), context)
    return (
        send_cloud_template_message(
            queue.target_phone,
            template_name,
            settings_obj.template_language_code,
            body_parameters=body_parameters,
            button_url_suffix=_status_button_suffix(queue.job_ticket),
        ),
        'whatsapp-cloud-api-template',
    )


def _deliver_bridge_queue(queue: MessageQueue) -> tuple[dict[str, Any], str]:
    settings_obj = _settings()
    if settings_obj.delivery_method == 'external':
        text = queue.message or queue.caption or ''
        if queue.pdf_url and queue.pdf_url not in text:
            text = (text + '\n' + queue.pdf_url).strip()
        return send_bridge_text_message(queue.target_phone, text, settings_obj=settings_obj), 'whatsender-text'
    if queue.pdf_url:
        return (
            send_bridge_document_message(queue.target_phone, queue.pdf_url, queue.caption, queue.filename),
            'whatsapp-bridge-document',
        )
    return (
        send_bridge_text_message(queue.target_phone, queue.message),
        'whatsapp-bridge-text',
    )


def _deliver_message_queue(queue: MessageQueue) -> tuple[dict[str, Any], str]:
    settings_obj = _settings()
    if settings_obj.delivery_method in ('bridge', 'external'):
        return _deliver_bridge_queue(queue)
    if queue.pdf_url:
        doc_result = send_cloud_document_message(queue.target_phone, queue.pdf_url, queue.caption, queue.filename)
        if doc_result.get('ok'):
            return (doc_result, 'whatsapp-cloud-api-document')
        err_msg = str(doc_result.get('error') or '').lower()
        # If Meta blocks document outside 24h window and template is configured, fall back to template
        if (
            ('24 hours' in err_msg or '131047' in err_msg or 'outside' in err_msg)
            and queue.event_type == MessageQueue.EVENT_CREATED
            and settings_obj.created_template_name
        ):
            template_result, transport = _deliver_template_queue(queue)
            if template_result.get('ok'):
                return (template_result, transport)
        return (doc_result, 'whatsapp-cloud-api-document')
    if queue.event_type in {
        MessageQueue.EVENT_CREATED,
        MessageQueue.EVENT_COMPLETED,
        MessageQueue.EVENT_DELIVERED,
        MessageQueue.EVENT_ESTIMATE,
        MessageQueue.EVENT_FEEDBACK,
    }:
        return _deliver_template_queue(queue)
    return (
        send_cloud_text_message(queue.target_phone, queue.message),
        'whatsapp-cloud-api-text',
    )


def _dispatch_message_queue_after_commit(queue_id: int) -> None:
    queue = (
        MessageQueue.objects.filter(pk=queue_id)
        .select_related('job_ticket')
        .first()
    )
    if not queue:
        return

    try:
        result, transport = _deliver_message_queue(queue)
        if result.get('ok'):
            update_message_queue_status(
                queue.id,
                MessageQueue.STATUS_SENT,
                bridge_message_id=result.get('message_id', ''),
                bridge_status_code=result.get('status'),
                bridge_response=result.get('data'),
                transport=transport,
            )
        else:
            update_message_queue_status(
                queue.id,
                MessageQueue.STATUS_FAILED,
                bridge_status_code=result.get('status'),
                bridge_response=result.get('data'),
                error_message=result.get('error', 'WhatsApp Cloud API request failed.'),
                transport=transport,
            )
    except Exception:
        logger.exception('Failed to dispatch WhatsApp message queue %s', queue_id)
        settings_obj = _settings()
        transport = (
            'whatsapp-bridge'
            if settings_obj.delivery_method in ('bridge', 'external')
            else 'whatsapp-cloud-api'
        )
        update_message_queue_status(
            queue_id,
            MessageQueue.STATUS_FAILED,
            error_message='Unexpected error while sending WhatsApp message.',
            transport=transport,
        )


def _safe_dispatch_worker(queue_id: int) -> None:
    try:
        _dispatch_message_queue_after_commit(queue_id)
    finally:
        connection.close()


def dispatch_message_queue_task(queue_id: int) -> None:
    is_sync = getattr(django_settings, 'TESTING', False) or 'test' in sys.argv or getattr(django_settings, 'WHATSAPP_DISPATCH_SYNC', False)
    if is_sync:
        _dispatch_message_queue_after_commit(queue_id)
    else:
        _dispatch_executor.submit(_safe_dispatch_worker, queue_id)


def _should_send(settings_obj: WhatsAppIntegrationSettings, event_type: str) -> bool:
    if not settings_obj.is_enabled:
        return False
    if event_type == MessageQueue.EVENT_CREATED:
        return settings_obj.notify_on_created
    if event_type == MessageQueue.EVENT_COMPLETED:
        return settings_obj.notify_on_completed
    if event_type == MessageQueue.EVENT_DELIVERED:
        return settings_obj.notify_on_delivered
    if event_type == MessageQueue.EVENT_FEEDBACK:
        return settings_obj.notify_on_feedback
    return False


def queue_job_whatsapp_message(job: JobTicket, event_type: str) -> dict[str, Any]:
    settings_obj = _settings()
    message = _render_message(_template_for_event(settings_obj, event_type), job, settings_obj)
    pdf_url = ''
    caption = ''
    filename = 'job-ticket.pdf'
    if event_type == MessageQueue.EVENT_CREATED:
        pdf_url = _build_job_ticket_pdf_url(settings_obj, job)
        caption = _render_created_pdf_caption(job, settings_obj)
        filename = _job_ticket_pdf_filename(job)
    return create_message_queue(
        job.customer_phone,
        job=job,
        event_type=event_type,
        message=message,
        pdf_url=pdf_url,
        caption=caption,
        filename=filename,
    )


def _advance_status(current, new):
    return new in {
        'pending': {'sent', 'delivered', 'read', 'failed'},
        'sent': {'delivered', 'read', 'failed'},
        'failed': {'delivered', 'read'},
        'delivered': {'read'},
        'read': set(),
    }.get(current, set())


def _map_webhook_status(status_value: str) -> str | None:
    normalized = (status_value or '').strip().lower()
    if normalized in {'sent', 'delivered', 'read'}:
        return normalized
    if normalized in {'failed', 'undeliverable'}:
        return MessageQueue.STATUS_FAILED
    return None


def _ack_from_webhook_status(status_str: str) -> int:
    mapping = {
        'sent': WhatsAppDeskMessage.ACK_SENT,
        'delivered': WhatsAppDeskMessage.ACK_DELIVERED,
        'read': WhatsAppDeskMessage.ACK_READ,
        'failed': WhatsAppDeskMessage.ACK_FAILED,
        'undeliverable': WhatsAppDeskMessage.ACK_FAILED,
    }
    return mapping.get((status_str or '').strip().lower(), WhatsAppDeskMessage.ACK_SENT)


def record_outbound_desk_message(
    phone_number: str,
    message_type: str,
    body: str,
    *,
    external_message_id: str = '',
    sender_user=None,
    media_file=None,
    media_mime_type: str = '',
    media_filename: str = '',
    reply_to_message_id: str = '',
    ack: int = WhatsAppDeskMessage.ACK_SENT,
    error_message: str = '',
    settings_obj: WhatsAppIntegrationSettings | None = None,
) -> WhatsAppDeskMessage | None:
    settings_obj = settings_obj or _settings()
    wa_id = _phone_to_international(phone_number, settings_obj.default_country_code)
    if not wa_id:
        return None
    workspace = getattr(settings_obj, 'workspace', None)
    now = timezone.now()
    preview = (body or media_filename or f"[{message_type}]").strip()[:255]

    thread, _ = WhatsAppDeskThread.objects.get_or_create(
        workspace=workspace,
        wa_id=wa_id,
        defaults={'phone': wa_id},
    )
    thread.last_message_preview = preview
    thread.last_message_from_me = True
    thread.last_message_ack = ack
    thread.last_message_at = now
    thread.save(update_fields=[
        'last_message_preview',
        'last_message_from_me',
        'last_message_ack',
        'last_message_at',
        'updated_at',
    ])

    reply_preview = ''
    if reply_to_message_id:
        ref_msg = WhatsAppDeskMessage.objects.filter(
            thread=thread,
            external_message_id=reply_to_message_id,
        ).first()
        if ref_msg:
            reply_preview = (ref_msg.body or ref_msg.media_filename or f"[{ref_msg.message_type}]")[:255]

    msg = WhatsAppDeskMessage.objects.create(
        thread=thread,
        external_message_id=external_message_id or '',
        from_me=True,
        sender_user=sender_user,
        message_type=message_type,
        body=body or '',
        media_mime_type=media_mime_type or '',
        media_filename=media_filename or '',
        reply_to_message_id=reply_to_message_id or '',
        reply_to_preview=reply_preview,
        ack=ack,
        error_message=error_message or '',
        timestamp=now,
    )
    if media_file is not None:
        if hasattr(media_file, 'seek'):
            media_file.seek(0)
        msg.media_file.save(media_filename or getattr(media_file, 'name', 'file.bin'), media_file, save=True)
    return msg


@transaction.atomic
def accept_pending_whatsapp_lead(
    pending_lead: WhatsAppPendingLead,
    *,
    actor,
    assignee=None,
    category: str = '',
    title: str = '',
) -> SalesLead:
    from .models_crm import get_or_create_default_crm_department
    pending_lead = WhatsAppPendingLead.objects.select_for_update().get(pk=pending_lead.pk)
    if pending_lead.status == WhatsAppPendingLead.STATUS_ACCEPTED and pending_lead.sales_lead_id:
        return pending_lead.sales_lead
    target_user = assignee or actor
    company = CompanyProfile.objects.filter(workspace=pending_lead.workspace).first()
    if company is None:
        company = CompanyProfile.objects.create(workspace=pending_lead.workspace, company_name='BOTGI Service Desk')
    department = get_or_create_default_crm_department(company)

    customer_name = (pending_lead.customer_name or '').strip() or pending_lead.phone
    lead_title = (title or '').strip()
    if not lead_title:
        if pending_lead.ad_headline:
            lead_title = f"{customer_name} - {pending_lead.ad_headline[:100]}"
        else:
            lead_title = f"{customer_name} - WhatsApp Enquiry"

    sales_lead = pending_lead.sales_lead
    if sales_lead and not sales_lead.is_deleted:
        sales_lead.assigned_to = target_user
        if lead_title:
            sales_lead.title = lead_title
        if category:
            sales_lead.category = category
        sales_lead.save()
    else:
        sales_lead = SalesLead.objects.create(
            company=company,
            department=department,
            title=lead_title[:200],
            category=category or SalesLead.Category.GENERAL,
            customer_name=customer_name[:150],
            customer_phone=pending_lead.phone[:20],
            stage=SalesLead.Stage.NEW,
            priority=SalesLead.Priority.HOT if pending_lead.source == WhatsAppPendingLead.SOURCE_META_AD else SalesLead.Priority.WARM,
            lead_source=SalesLead.LeadSource.META_AD if pending_lead.source == WhatsAppPendingLead.SOURCE_META_AD else SalesLead.LeadSource.WHATSAPP,
            requirements_data={
                'whatsapp_source': pending_lead.source,
                'meta_ad_id': pending_lead.ad_id,
                'meta_ad_headline': pending_lead.ad_headline,
                'meta_ad_url': pending_lead.ad_source_url,
                'ctwa_clid': pending_lead.ctwa_clid,
                'initial_message': pending_lead.initial_message,
            },
            assigned_to=target_user,
            created_by=actor,
        )

    pending_lead.status = WhatsAppPendingLead.STATUS_ACCEPTED
    pending_lead.claimed_by = target_user
    pending_lead.accepted_at = timezone.now()
    pending_lead.reviewed_by = actor
    pending_lead.sales_lead = sales_lead
    pending_lead.save()

    source_label = 'Meta Ad (Click-to-WhatsApp)' if pending_lead.source == WhatsAppPendingLead.SOURCE_META_AD else 'Direct WhatsApp'
    LeadActivityLog.objects.create(
        lead=sales_lead,
        user=actor,
        action_type='created',
        note=f"Confirmed from {source_label} pending queue and assigned to {target_user.get_full_name() or target_user.username}. Initial message: {pending_lead.initial_message[:300]}",
    )
    if target_user and actor and getattr(target_user, 'id', None) != getattr(actor, 'id', None):
        create_crm_notification(
            recipient=target_user,
            lead=sales_lead,
            actor=actor,
            event_type=CRMNotification.EventType.LEAD_ASSIGNED,
            title=f"Lead Assigned: {sales_lead.customer_name or sales_lead.lead_code}",
            message=f"Assigned from {source_label} by {actor.get_full_name() or actor.username}.",
        )
    return sales_lead


def revoke_pending_whatsapp_lead(
    pending_lead: WhatsAppPendingLead,
    *,
    actor,
    reason: str = '',
) -> WhatsAppPendingLead:
    if pending_lead.sales_lead and not pending_lead.sales_lead.is_deleted:
        sales_lead = pending_lead.sales_lead
        sales_lead.is_deleted = True
        sales_lead.deleted_at = timezone.now()
        sales_lead.deleted_by = actor
        sales_lead.save(update_fields=['is_deleted', 'deleted_at', 'deleted_by', 'updated_at'])
        LeadActivityLog.objects.create(
            lead=sales_lead,
            user=actor,
            action_type='note',
            note=f"Lead revoked back to WhatsApp Pending Confirmation queue by {actor.get_full_name() or actor.username}. {reason}".strip(),
        )

    pending_lead.status = WhatsAppPendingLead.STATUS_REVOKED
    pending_lead.claimed_by = None
    pending_lead.accepted_at = None
    pending_lead.reviewed_by = actor
    if reason:
        pending_lead.dismiss_reason = reason[:255]
    pending_lead.save()
    return pending_lead


def dismiss_pending_whatsapp_lead(
    pending_lead: WhatsAppPendingLead,
    *,
    actor,
    reason: str = '',
) -> WhatsAppPendingLead:
    pending_lead.status = WhatsAppPendingLead.STATUS_DISMISSED
    pending_lead.reviewed_by = actor
    pending_lead.dismiss_reason = (reason or 'Dismissed by staff')[:255]
    pending_lead.save()
    return pending_lead


def process_whatsapp_webhook_payload(payload: dict[str, Any]) -> dict[str, Any]:
    settings_obj = _settings()
    workspace = getattr(settings_obj, 'workspace', None)
    updated_queue_ids: list[int] = []
    incoming_messages = 0
    inbound_captured = 0
    desk_messages_saved = 0
    pending_leads_created = 0
    ignored_status_updates = 0

    for entry in payload.get('entry', []) or []:
        for change in entry.get('changes', []) or []:
            value = change.get('value') or {}
            contact_names: dict[str, str] = {}
            for contact in value.get('contacts', []) or []:
                wa_id = ''.join(ch for ch in str(contact.get('wa_id') or '') if ch.isdigit())
                prof_name = ((contact.get('profile') or {}).get('name') or '').strip()
                if wa_id and prof_name:
                    contact_names[wa_id] = prof_name

            raw_messages = value.get('messages') or []
            incoming_messages += len(raw_messages)

            for incoming in raw_messages:
                from_phone = (incoming.get('from') or '').strip()
                clean_phone = ''.join(ch for ch in from_phone if ch.isdigit())
                if not clean_phone:
                    continue

                ext_msg_id = (incoming.get('id') or '').strip()
                msg_type = (incoming.get('type') or 'text').strip()
                text_body = ''
                media_id = ''
                media_mime = ''
                media_filename = ''

                if msg_type == 'text':
                    text_body = ((incoming.get('text') or {}).get('body') or '').strip()
                elif msg_type == 'button':
                    text_body = ((incoming.get('button') or {}).get('text') or '').strip()
                elif msg_type == 'interactive':
                    interactive = incoming.get('interactive') or {}
                    btn = interactive.get('button_reply') or {}
                    lst = interactive.get('list_reply') or {}
                    text_body = (btn.get('title') or lst.get('title') or '').strip()
                elif msg_type in {'image', 'document', 'audio', 'video'}:
                    media_obj = incoming.get(msg_type) or {}
                    media_id = (media_obj.get('id') or '').strip()
                    media_mime = (media_obj.get('mime_type') or '').strip()
                    media_filename = (media_obj.get('filename') or '').strip()
                    text_body = (media_obj.get('caption') or '').strip()
                elif msg_type == 'location':
                    loc = incoming.get('location') or {}
                    lat = loc.get('latitude')
                    lng = loc.get('longitude')
                    loc_name = (loc.get('name') or loc.get('address') or '').strip()
                    text_body = f"📍 Location: {loc_name} ({lat}, {lng})".strip()
                elif msg_type == 'contacts':
                    contacts_list = incoming.get('contacts') or []
                    names = [((c.get('name') or {}).get('formatted_name') or '').strip() for c in contacts_list]
                    text_body = f"👤 Shared contact: {', '.join(n for n in names if n) or 'Contact'}"
                else:
                    msg_type = WhatsAppDeskMessage.TYPE_UNSUPPORTED
                    text_body = f"[Unsupported message type: {incoming.get('type') or 'unknown'}]"

                referral = incoming.get('referral') or {}
                is_meta_ad = bool(referral and (referral.get('source_type') == 'ad' or referral.get('ctwa_clid') or referral.get('source_id')))
                received = timezone.now()
                try:
                    stamp = int(incoming.get('timestamp'))
                    now = min(received, datetime.fromtimestamp(stamp, dt_timezone.utc)) if stamp > 0 else received
                except (ValueError, TypeError, OverflowError, OSError):
                    now = received
                sender_name = contact_names.get(clean_phone, '')
                preview_text = text_body or media_filename or f"[{msg_type}]"
                with transaction.atomic():
                    # Serialize first contact too, including legacy threads with NULL workspace.
                    WhatsAppIntegrationSettings.objects.select_for_update().get(pk=settings_obj.pk)
                    thread, _ = WhatsAppDeskThread.objects.select_for_update().get_or_create(
                        workspace=workspace, wa_id=clean_phone, defaults={'phone': clean_phone},
                    )
                    if ext_msg_id and thread.messages.filter(external_message_id=ext_msg_id).exists():
                        continue
                    if sender_name and not thread.display_name:
                        thread.display_name = sender_name[:150]
                    thread.unread_count += 1
                    if not thread.last_customer_message_at or now >= thread.last_customer_message_at:
                        thread.last_customer_message_at = now
                    expires = now + timedelta(hours=72 if is_meta_ad else 24)
                    if not thread.window_expires_at or expires > thread.window_expires_at:
                        thread.window_expires_at = expires
                        thread.is_meta_ad_window = is_meta_ad
                    if not thread.last_message_at or now >= thread.last_message_at:
                        thread.last_message_preview = preview_text[:255]
                        thread.last_message_from_me = False
                        thread.last_message_ack = 0
                        thread.last_message_at = now
                    thread.save()

                    reply_to_id = ((incoming.get('context') or {}).get('id') or '').strip()
                    reply_preview = ''
                    if reply_to_id:
                        ref_msg = WhatsAppDeskMessage.objects.filter(
                            thread=thread,
                            external_message_id=reply_to_id,
                        ).first()
                        if ref_msg:
                            reply_preview = (ref_msg.body or ref_msg.media_filename or f"[{ref_msg.message_type}]")[:255]

                    desk_msg = WhatsAppDeskMessage.objects.create(
                        thread=thread,
                        external_message_id=ext_msg_id,
                        from_me=False,
                        message_type=msg_type,
                        body=text_body,
                        media_mime_type=media_mime,
                        media_filename=media_filename,
                        reply_to_message_id=reply_to_id,
                        reply_to_preview=reply_preview,
                        ack=WhatsAppDeskMessage.ACK_DELIVERED,
                        raw_payload=incoming,
                        timestamp=now,
                    )
                if media_id:
                    content_file, dl_mime, dl_name = download_cloud_media(media_id, settings_obj=settings_obj)
                    if content_file is not None:
                        desk_msg.media_mime_type = desk_msg.media_mime_type or dl_mime
                        desk_msg.media_filename = desk_msg.media_filename or dl_name
                        desk_msg.media_file.save(desk_msg.media_filename or dl_name, content_file, save=True)
                desk_messages_saved += 1
                last_10 = clean_phone[-10:] if len(clean_phone) >= 10 else clean_phone
                matched_job = None
                if len(last_10) >= 10:
                    matched_job = (
                        JobTicket.objects.filter(workspace=workspace, customer_phone__endswith=last_10)
                        .exclude(status='Closed')
                        .order_by('-updated_at')
                        .first()
                    ) or (
                        JobTicket.objects.filter(workspace=workspace, customer_phone__endswith=last_10)
                        .order_by('-created_at')
                        .first()
                    )
                    if matched_job and text_body:
                        from .models import JobTicketLog
                        JobTicketLog.objects.create(
                            job_ticket=matched_job,
                            user=None,
                            action='NOTE',
                            details=f"[WhatsApp Customer Reply]: {text_body[:500]}",
                        )
                        inbound_captured += 1

                # Capture into Pending Confirmation queue if from a Meta Ad OR unknown number (not an existing JobTicket/SalesLead)
                existing_lead = SalesLead.objects.filter(
                    company__workspace=workspace,
                    customer_phone__endswith=last_10,
                    is_deleted=False,
                ).exists() if len(last_10) >= 10 else False

                if is_meta_ad or (not matched_job and not existing_lead):
                    pending_qs = WhatsAppPendingLead.objects.filter(
                        workspace=workspace,
                        phone=clean_phone,
                        status__in=[WhatsAppPendingLead.STATUS_PENDING, WhatsAppPendingLead.STATUS_REVOKED],
                    ).order_by('-created_at')
                    pending_obj = pending_qs.first()
                    if pending_obj:
                        pending_obj.thread = thread
                        pending_obj.messages_count = (pending_obj.messages_count or 0) + 1
                        pending_obj.last_message_at = max(pending_obj.last_message_at or now, now)
                        if sender_name and not pending_obj.customer_name:
                            pending_obj.customer_name = sender_name
                        if is_meta_ad:
                            pending_obj.source = WhatsAppPendingLead.SOURCE_META_AD
                            pending_obj.ad_id = (referral.get('source_id') or pending_obj.ad_id)[:64]
                            pending_obj.ad_headline = (referral.get('headline') or pending_obj.ad_headline)[:255]
                            pending_obj.ad_body = referral.get('body') or pending_obj.ad_body
                            pending_obj.ad_source_url = (referral.get('source_url') or pending_obj.ad_source_url)[:500]
                            pending_obj.ctwa_clid = (referral.get('ctwa_clid') or pending_obj.ctwa_clid)[:255]
                        pending_obj.save()
                    else:
                        WhatsAppPendingLead.objects.create(
                            workspace=workspace,
                            thread=thread,
                            phone=clean_phone,
                            customer_name=sender_name[:150],
                            source=WhatsAppPendingLead.SOURCE_META_AD if is_meta_ad else WhatsAppPendingLead.SOURCE_WHATSAPP,
                            ad_id=(referral.get('source_id') or '')[:64],
                            ad_headline=(referral.get('headline') or '')[:255],
                            ad_body=referral.get('body') or '',
                            ad_source_url=(referral.get('source_url') or '')[:500],
                            ctwa_clid=(referral.get('ctwa_clid') or '')[:255],
                            initial_message=preview_text,
                            last_message_at=now,
                        )
                        pending_leads_created += 1
                        try:
                            from django.contrib.auth import get_user_model
                            from .access_control import user_has_staff_access
                            _User = get_user_model()
                            _inbox_url = reverse('whatsapp_inbox')
                            _lead_lbl = 'Meta Ad' if is_meta_ad else 'WhatsApp'
                            _display = (sender_name[:80] or clean_phone)
                            for _staff in _User.objects.filter(is_active=True, is_staff=True)[:30]:
                                if _staff.is_superuser or user_has_staff_access(_staff, 'crm'):
                                    create_crm_notification(
                                        recipient=_staff,
                                        event_type=CRMNotification.EventType.WHATSAPP_PENDING_LEAD,
                                        title=f"New {_lead_lbl} Lead: {_display}",
                                        message=preview_text[:200],
                                        action_url=_inbox_url,
                                    )
                        except Exception:
                            pass

            for status_payload in value.get('statuses', []) or []:
                ext_status_id = (status_payload.get('id') or '').strip()
                raw_status = status_payload.get('status')
                mapped_status = _map_webhook_status(raw_status)

                errors = status_payload.get('errors') or []
                error_message = ''
                if errors:
                    parts = []
                    for item in errors:
                        if isinstance(item, dict):
                            parts.append(item.get('title') or item.get('message') or json.dumps(item, default=str))
                        else:
                            parts.append(str(item))
                    error_message = '; '.join(part for part in parts if part)

                if ext_status_id and mapped_status:
                    new_ack = _ack_from_webhook_status(raw_status)
                    with transaction.atomic():
                        messages = WhatsAppDeskMessage.objects.select_for_update().filter(
                            thread__workspace=workspace, external_message_id=ext_status_id,
                        )
                        for dmsg in messages:
                            current = {0:'pending', 1:'sent', 2:'delivered', 3:'read', 4:'failed'}.get(dmsg.ack)
                            if not _advance_status(current, mapped_status):
                                continue
                            dmsg.ack = new_ack
                            dmsg.error_message = error_message if new_ack == WhatsAppDeskMessage.ACK_FAILED else ''
                            dmsg.save(update_fields=['ack', 'error_message'])
                            thread = WhatsAppDeskThread.objects.select_for_update().get(pk=dmsg.thread_id)
                            if dmsg.from_me and thread.last_message_from_me and thread.messages.order_by('-timestamp', '-pk').first().pk == dmsg.pk:
                                thread.last_message_ack = new_ack
                                thread.save(update_fields=['last_message_ack', 'updated_at'])

                if not mapped_status:
                    ignored_status_updates += 1
                    continue

                queue = update_message_queue_status_by_message_id(
                    ext_status_id,
                    mapped_status,
                    bridge_response=status_payload,
                    error_message=error_message,
                    transport='whatsapp-cloud-api-webhook',
                )
                if queue:
                    updated_queue_ids.append(queue.id)
                else:
                    ignored_status_updates += 1

    return {
        'ok': True,
        'inbound_captured': inbound_captured,
        'desk_messages_saved': desk_messages_saved,
        'pending_leads_created': pending_leads_created,
        'status_updates': len(updated_queue_ids),
        'updated_queue_ids': updated_queue_ids,
        'incoming_messages': incoming_messages,
        'ignored_status_updates': ignored_status_updates,
    }


def verify_whatsapp_webhook_signature(raw_body: bytes, signature_header: str) -> bool:
    settings_obj = _settings()
    app_secret = (settings_obj.app_secret or '').strip()
    if not app_secret:
        return True

    signature_header = (signature_header or '').strip()
    if not signature_header.startswith('sha256='):
        return False

    provided_signature = signature_header.split('=', 1)[1].strip()
    expected_signature = hmac.new(app_secret.encode('utf-8'), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(provided_signature, expected_signature)


def send_job_whatsapp_notification(job: JobTicket, event_type: str) -> dict[str, Any]:
    settings_obj = _settings()
    if not _should_send(settings_obj, event_type):
        return {'ok': False, 'skipped': True, 'reason': 'Event disabled or integration not enabled.'}

    is_cloud_delivery = settings_obj.delivery_method == WhatsAppIntegrationSettings.DELIVERY_CLOUD_API
    template_name = _template_name_for_event(settings_obj, event_type)
    if is_cloud_delivery and event_type != MessageQueue.EVENT_CREATED and not template_name:
        return {
            'ok': False,
            'skipped': True,
            'reason': 'Approved WhatsApp template name is missing for this event.',
        }

    return queue_job_whatsapp_message(job, event_type)


def generate_daily_report_context(target_date=None, workspace=None) -> dict[str, Any]:
    """Compile daily operational, ticket, and financial figures for the WhatsApp summary."""
    from datetime import date, datetime
    from .models import CompanyProfile, JobTicket
    from .views.helpers import get_daily_daybook_context, get_daily_report_jobs, scope_to_workspace

    if not target_date:
        target_date = timezone.localdate()
    elif isinstance(target_date, str):
        try:
            target_date = datetime.strptime(target_date.strip(), '%Y-%m-%d').date()
        except (ValueError, TypeError):
            target_date = timezone.localdate()
    elif hasattr(target_date, 'date'):
        target_date = target_date.date()

    profile = CompanyProfile.objects.filter(workspace=workspace).first() if workspace else CompanyProfile.objects.first()
    company_name = profile.company_name if profile and profile.company_name else "BOTGI Service Desk"

    tickets_created = get_daily_report_jobs(target_date, 'in', workspace=workspace).count()
    tickets_completed = get_daily_report_jobs(target_date, 'completed', workspace=workspace).count()
    tickets_delivered = get_daily_report_jobs(target_date, 'out', workspace=workspace).count()

    active_tickets_qs = scope_to_workspace(JobTicket.objects, workspace)
    active_backlog = active_tickets_qs.exclude(status__in=['Closed', 'Cancelled', 'Returned']).count()

    daybook = get_daily_daybook_context(target_date, workspace=workspace)

    cash_inflows = daybook.get('cash_inflows', 0) or 0
    bank_inflows = daybook.get('bank_inflows', 0) or 0
    total_inflows = daybook.get('total_inflows', 0) or 0
    cash_outflows = daybook.get('cash_outflows', 0) or 0
    bank_outflows = daybook.get('bank_outflows', 0) or 0
    total_expenses = cash_outflows + bank_outflows
    cash_drawer_balance = daybook.get('expected_closing_cash', 0) or 0
    total_liquid_balance = daybook.get('closing_liquid_capital', 0) or 0
    net_movement = daybook.get('net_day_movement', 0) or 0

    return {
        'company_name': company_name,
        'date': target_date.strftime('%d %b %Y'),
        'date_iso': target_date.strftime('%Y-%m-%d'),
        'generated_time': timezone.localtime().strftime('%I:%M %p'),
        'tickets_created_count': tickets_created,
        'tickets_completed_count': tickets_completed,
        'tickets_delivered_count': tickets_delivered,
        'active_tickets_count': active_backlog,
        'cash_inflows': f"{cash_inflows:.2f}",
        'bank_inflows': f"{bank_inflows:.2f}",
        'total_inflows': f"{total_inflows:.2f}",
        'cash_outflows': f"{cash_outflows:.2f}",
        'bank_outflows': f"{bank_outflows:.2f}",
        'total_expenses': f"{total_expenses:.2f}",
        'cash_drawer_balance': f"{cash_drawer_balance:.2f}",
        'total_liquid_balance': f"{total_liquid_balance:.2f}",
        'net_day_movement': f"{net_movement:.2f}",
    }


def render_daily_report_message(template: str = '', target_date=None, workspace=None) -> tuple[str, dict[str, Any]]:
    """Render the daily summary message template using real-time figures."""
    settings_obj = WhatsAppIntegrationSettings.get_settings(workspace=workspace)
    tmpl = (template or '').strip() or (settings_obj.daily_report_template or '').strip()
    context = generate_daily_report_context(target_date=target_date, workspace=workspace)

    message = tmpl
    for k, v in context.items():
        message = message.replace(f"{{{k}}}", str(v))

    return message, context


def send_daily_whatsapp_report(
    target_date=None,
    target_phone: str = '',
    workspace=None,
    is_automatic: bool = False,
) -> dict[str, Any]:
    """Dispatch the daily summary message via the configured WhatsApp bridge/Cloud API."""
    from datetime import datetime
    from .models import CompanyProfile

    settings_obj = WhatsAppIntegrationSettings.get_settings(workspace=workspace)
    if not settings_obj.is_enabled:
        return {
            'ok': False,
            'error': 'WhatsApp messaging engine is currently disabled in Company Settings.',
        }

    phones_raw = target_phone.strip() if target_phone else (settings_obj.daily_report_phone or '').strip()
    phone_list = [p.strip() for p in phones_raw.split(',') if p.strip()]

    if not phone_list:
        profile = CompanyProfile.objects.filter(workspace=workspace).first() if workspace else CompanyProfile.objects.first()
        if profile and profile.phone1:
            phone_list = [profile.phone1]
        elif profile and profile.phone2:
            phone_list = [profile.phone2]

    if not phone_list:
        return {
            'ok': False,
            'error': 'No recipient phone number found. Please set a recipient phone number in WhatsApp Settings.',
        }

    message, context = render_daily_report_message(target_date=target_date, workspace=workspace)
    if not message.strip():
        return {
            'ok': False,
            'error': 'Daily report template rendered empty message.',
        }

    is_bridge = settings_obj.delivery_method in ('bridge', 'external')
    transport = 'whatsapp-bridge' if is_bridge else 'whatsapp-cloud-api'

    sent_phones = []
    failed_phones = []
    errors = []

    for raw_phone in phone_list:
        intl_phone = _phone_to_international(raw_phone, settings_obj.default_country_code)
        if not intl_phone:
            failed_phones.append(raw_phone)
            errors.append(f"Invalid phone: {raw_phone}")
            continue

        try:
            if is_bridge:
                result = send_bridge_text_message(intl_phone, message, settings_obj=settings_obj)
            else:
                result = send_cloud_text_message(intl_phone, message)

            is_ok = bool(result.get('ok'))
            response_text = json.dumps(result.get('data') or result)

            WhatsAppNotificationLog.objects.create(
                job_ticket=None,
                event_type='daily_report',
                target_phone=intl_phone,
                message=message,
                was_successful=is_ok,
                response_text=response_text,
            )

            if is_ok:
                sent_phones.append(intl_phone)
            else:
                failed_phones.append(intl_phone)
                errors.append(f"{intl_phone}: {result.get('error', 'Send failed')}")
        except Exception as e:
            logger.exception("Error sending WhatsApp daily report to %s: %s", raw_phone, e)
            failed_phones.append(raw_phone)
            errors.append(f"{raw_phone}: {str(e)}")

    overall_ok = len(sent_phones) > 0

    if overall_ok and is_automatic:
        report_dt = target_date or timezone.localdate()
        if isinstance(report_dt, str):
            try:
                report_dt = datetime.strptime(report_dt.strip(), '%Y-%m-%d').date()
            except Exception:
                report_dt = timezone.localdate()
        elif hasattr(report_dt, 'date'):
            report_dt = report_dt.date()
        settings_obj.daily_report_last_sent_date = report_dt
        settings_obj.save(update_fields=['daily_report_last_sent_date', 'updated_at'])

    return {
        'ok': overall_ok,
        'sent_count': len(sent_phones),
        'sent_phones': sent_phones,
        'failed_phones': failed_phones,
        'errors': errors,
        'message': message,
        'date': context.get('date'),
        'transport': transport,
    }
