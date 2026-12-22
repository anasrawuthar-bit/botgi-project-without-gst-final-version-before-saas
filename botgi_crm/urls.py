# botgi_crm/urls.py
from django.contrib import admin
from django.urls import path, include # Make sure 'include' is here
from django.conf import settings
from django.conf.urls.static import static
from django.views.static import serve as static_serve
from django.views.generic.base import RedirectView

import posixpath
import re
from job_tickets.views.collaboration import protected_file


def serve_media(request, path):
    path = posixpath.normpath('/' + path.replace(chr(92), '/')).lstrip('/')
    if path.lower().startswith(('chat_transit/', 'task_attachments/')):
        return protected_file(request, path)
    response = static_serve(request, path, document_root=settings.MEDIA_ROOT)
    if not (path.startswith('app_releases/') and path.endswith('.apk') and response.status_code == 200):
        return response
    response['Accept-Ranges'] = 'bytes'
    match = re.fullmatch(r'bytes=(\d{0,18})-(\d{0,18})', request.headers.get('Range', ''))
    if not match or not any(match.groups()) or request.method != 'GET' or (
        'If-Range' in request.headers and request.headers['If-Range'] != response.get('Last-Modified')
    ):
        return response
    size = int(response['Content-Length'])
    first, last = match.groups()
    start = int(first) if first else max(0, size - int(last))
    end = min(int(last), size - 1) if first and last else size - 1
    if start > end:
        response.status_code = 416
        response.streaming_content = ()
        response['Content-Range'] = f'bytes */{size}'
        response['Content-Length'] = '0'
        return response
    source = response.file_to_stream
    source.seek(start)

    def blocks():
        remaining = end - start + 1
        while remaining:
            block = source.read(min(65536, remaining))
            if not block:
                break
            yield block
            remaining -= len(block)

    response.streaming_content = blocks()
    response.status_code = 206
    response['Content-Range'] = f'bytes {start}-{end}/{size}'
    response['Content-Length'] = str(end - start + 1)
    return response


from django.views.generic import TemplateView
from job_tickets.services import browser_delivery

urlpatterns = [
    path('work-sw.js', TemplateView.as_view(template_name='job_tickets/work-sw.js', content_type='application/javascript')),
    path('api/work-session/', browser_delivery.session),
    path('api/work-push/', browser_delivery.subscribe),
    path('media/<path:path>', serve_media),
    path('favicon.ico', RedirectView.as_view(url='/static/favicon.ico', permanent=True)),
    path('node/', admin.site.urls),
    path('', include('job_tickets.urls')), # This line adds all your app's URLs
]

# Serve static and media files
if settings.DEBUG:
    if settings.STATIC_ROOT.exists():
        urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
else:
    # Fallback to serve static files if WhiteNoise does not catch them
    _static_dir = (
        settings.STATIC_ROOT
        if (settings.STATIC_ROOT and settings.STATIC_ROOT.exists())
        else (settings.BASE_DIR / 'job_tickets' / 'static')
    )
    urlpatterns += [
        path('static/<path:path>', static_serve, {'document_root': _static_dir}),
    ]


# Error handlers (only work when DEBUG=False)
if not settings.DEBUG:
    from job_tickets.views import custom_404, custom_500
    handler404 = custom_404
    handler500 = custom_500
