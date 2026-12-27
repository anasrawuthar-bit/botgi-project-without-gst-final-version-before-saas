from urllib.parse import urlsplit

import requests


def valid_endpoint(url):
    try:
        parsed = urlsplit(url or '')
        port = parsed.port
        return bool(parsed.hostname and port != 0 and not parsed.netloc.count('@')
                    and not parsed.query and not parsed.fragment and not parsed.path.strip('/')
                    and (parsed.scheme == 'https' or (parsed.scheme == 'http'
                         and parsed.hostname in ('localhost', '127.0.0.1', '::1'))))
    except ValueError:
        return False


def gateway(settings, method, path, payload=None):
    def fail(reason, status=400):
        return {'ok': False, 'status': status, 'error': reason, 'data': {'connected': False}}

    checking = (method, path) == ('GET', '/api/session/status')
    if not checking and (method, path) != ('POST', '/api/messages/send'):
        return fail('Manage pairing in WhatSender Desktop. Only text delivery is supported.')
    if not valid_endpoint(settings.external_url) or not settings.external_token:
        return fail('Save the WhatSender gateway URL and token first.')
    route = 'status' if checking else 'send-message'
    try:
        response = requests.request(
            method, settings.external_url.rstrip('/') + '/api/v1/' + route,
            headers={'Authorization': 'Bearer ' + settings.external_token},
            json=None if checking else {'phone': payload['to'], 'message': payload['message']},
            timeout=(3, 5 if checking else 30), allow_redirects=False)
        if response.status_code == 403 and not checking:
            return fail('WhatSender blocked this recipient. Check Opt-out & Blacklist.', 403)
        if response.status_code in (401, 403):
            return fail('WhatSender rejected the token. Check API Gateway & Token.', 403)
        data = response.json()
    except (requests.RequestException, ValueError):
        return fail('Check WhatSender Desktop and the gateway URL. No confirmation received.', 503)
    if not 200 <= response.status_code < 300 or not isinstance(data, dict) or data.get('success') is not True:
        return fail('WhatSender did not confirm the request. Check Live Dispatch.', 502)
    if checking:
        wa = data.get('whatsapp')
        connected = (data.get('status') == 'online' and isinstance(wa, dict)
                     and str(wa.get('state')).lower() in ('connected', 'ready'))
        result = {'connected': connected, 'status': 'connected' if connected else 'unpaired'}
    else:
        result = {'messageId': data.get('messageId') or data.get('message_id') or data.get('id') or ''}
    return {'ok': True, 'status': response.status_code, 'data': result}
