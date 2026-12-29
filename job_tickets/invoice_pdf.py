from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit, parse_qs, unquote
import logging
import qrcode
from django.conf import settings
from django.http import FileResponse
from django.shortcuts import render
from django.template.loader import render_to_string


def download(request, context):
    # Render the same print layout without executing page scripts or contacting external services.
    template = 'job_tickets/job_billing_print.html'
    try:
        import subprocess
        import sys
        html = render_to_string(template, context, request=request)
        data = subprocess.run([sys.executable, str(Path(__file__).resolve()), settings.MEDIA_URL,
                               str(settings.MEDIA_ROOT)], input=html.encode('utf8'),
                              stdout=subprocess.PIPE, check=True, timeout=40).stdout
        if not data.startswith(b'%PDF-'):
            raise ValueError('Invalid PDF output')
        return FileResponse(BytesIO(data), as_attachment=True, content_type='application/pdf',
                            filename=f"Invoice-{context['job'].job_code}.pdf")
    except Exception:
        logging.getLogger(__name__).exception('Invoice PDF rendering failed')
        return render(request, template, context)


if __name__ == '__main__':
    import sys
    from playwright.sync_api import sync_playwright
    media_url, media_root = sys.argv[1:]
    html = sys.stdin.buffer.read().decode('utf8')
    def resource(route):
        url = urlsplit(route.request.url)
        if url.hostname == 'api.qrserver.com':
            data = parse_qs(url.query).get('data', [''])[0]
            image = BytesIO()
            qrcode.make(data).save(image, format='PNG')
            return route.fulfill(body=image.getvalue(), content_type='image/png')
        prefix = urlsplit(media_url).path
        if url.hostname == 'invoice.invalid' and url.path.startswith(prefix):
            root = Path(media_root).resolve()
            path = (root / unquote(url.path[len(prefix):])).resolve()
            if path.is_relative_to(root) and path.is_file() and path.suffix.lower() in ('.png','.jpg','.jpeg','.webp'):
                return route.fulfill(path=str(path))
        return route.abort()

    with sync_playwright() as pw:
        chrome = Path('C:/Program Files/Google/Chrome/Application/chrome.exe')
        browser = pw.chromium.launch(executable_path=str(chrome) if chrome.exists() else None)
        page = browser.new_page(java_script_enabled=False)
        page.route('**/*', resource)
        page.emulate_media(media='print')
        page.set_content(html.replace('<head>', '<head><base href="https://invoice.invalid/">', 1))
        data = page.pdf(format='A4', print_background=True, prefer_css_page_size=True)
        browser.close()
    sys.stdout.buffer.write(data)
