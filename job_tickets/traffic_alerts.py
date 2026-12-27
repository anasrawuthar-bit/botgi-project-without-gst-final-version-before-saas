"""Opt-in daily digests and five-minute availability checks."""
import ipaddress
import logging
import socket
from datetime import timedelta
from urllib.parse import urlsplit

import urllib3
from django.core.mail import EmailMessage
from django.db.models import Q
from django.utils import timezone

from .models import SMTPSettings, TrafficSite, WhatsAppIntegrationSettings
from .traffic import report
from .utils.smtp_manager import get_smtp_backend

log = logging.getLogger(__name__)


def online(origin):
    host = urlsplit(origin).hostname
    try:
        addresses = [ipaddress.ip_address(item[4][0]) for item in socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)]
        if not addresses or any(not a.is_global or a.is_multicast for a in addresses):
            return False
        # Pin the validated address and verify TLS against the registered hostname.
        pool = urllib3.HTTPSConnectionPool(str(addresses[0]), port=443, server_hostname=host,
                                           assert_hostname=host, cert_reqs='CERT_REQUIRED')
        with pool:
            response = pool.request('GET','/',headers={'Host':host,'User-Agent':'ZynDesk availability bot'},
                                    redirect=False,retries=False,timeout=5,preload_content=False)
            response.close()
            return 200 <= response.status < 400
    except (OSError, urllib3.exceptions.HTTPError, ValueError):
        return False


def notify(site, message, skip=()):
    workspace = site.company.workspace
    sent = set()
    if site.alerts_email and 'email' not in skip:
        try:
            config = SMTPSettings.get_settings(workspace)
            mail = EmailMessage('Website analytics · '+site.origin, message, config.from_email or config.username,
                                [site.alerts_email], connection=get_smtp_backend(config))
            if mail.send() == 1:
                sent.add('email')
        except Exception:
            log.warning('Analytics email failed for site %s',site.pk)
    if site.alerts_phone and 'whatsapp' not in skip:
        from .whatsapp_service import send_bridge_text_message, send_cloud_text_message
        config = WhatsAppIntegrationSettings.get_settings(workspace)
        send = send_cloud_text_message if config.delivery_method == 'cloud_api' else send_bridge_text_message
        try:
            if config.is_enabled and send(site.alerts_phone,message,settings_obj=config).get('ok'):
                sent.add('whatsapp')
            else:
                log.warning('Analytics WhatsApp failed for site %s',site.pk)
        except Exception:
            log.warning('Analytics WhatsApp unavailable for site %s', site.pk)
    return sent


def daily(site, today):
    channels = {name for name, value in [('email',site.alerts_email),('whatsapp',site.alerts_phone)] if value}
    state = site.summary_channels or {}
    if state.get('date') != str(today):
        state = {'date':str(today), 'sent':[], 'attempts':0}
    if state['attempts'] >= 4 or not channels:
        return
    day = today - timedelta(days=1)
    data = report(TrafficSite.objects.filter(pk=site.pk),day,day)
    message = '\n'.join([site.origin+' · '+str(day), *[f'{k}  {v}' for k,v in data['totals'].items()],
                         *data['alerts']])
    state['attempts'] += 1
    sent = notify(site,message,skip=state['sent'])
    state['sent'] = sorted(set(state['sent']) | sent)
    site.summary_channels = state
    if channels.issubset(state['sent']):
        site.last_summary = today
    site.save(update_fields=['last_summary','summary_channels'])


def tick():
    now = timezone.localtime()
    today = now.date()
    due = Q(last_check=None) | Q(last_check__lt=now-timedelta(minutes=5))
    for site in TrafficSite.objects.filter(due,active=True).select_related('company__workspace'):
        if not TrafficSite.objects.filter(due,pk=site.pk).update(last_check=now):
            continue
        try:
            recipients = site.alerts_email or site.alerts_phone
            if site.monitor:
                previous = site.failures
                site.failures = 0 if online(site.origin) else previous+1
                site.save(update_fields=['failures'])
                if recipients and (site.failures==2 or (previous>=2 and not site.failures)):
                    notify(site,site.origin+(' is reachable again.' if not site.failures else ' failed two availability checks.'))
            if not recipients:
                continue
            sites = TrafficSite.objects.filter(pk=site.pk)
            if now.hour>=8 and site.last_summary != today:
                daily(site,today)
            if not site.last_alert or now-site.last_alert>timedelta(hours=6):
                alerts = [a for a in report(sites,today,today)['alerts'] if 'availability checks' not in a]
                if alerts:
                    notify(site,'\n'.join([site.origin,*alerts]))
                    site.last_alert = now
                    site.save(update_fields=['last_alert'])
        except Exception:
            log.exception('Analytics check failed for site %s',site.pk)
