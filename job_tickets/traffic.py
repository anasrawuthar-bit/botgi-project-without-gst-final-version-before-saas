"""Public events and permission-scoped web/mobile analytics."""
import json
from ipaddress import ip_address
import re
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import validate_email, URLValidator
from django.db import transaction
from django.db.models import Sum, Count, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render, get_object_or_404
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST, require_http_methods

from .access_control import user_has_staff_access
from .models import (TrafficSite, TrafficEvent, CompanyProfile, CompanyWorkspace,
                     SalesLead, LeadActivityLog, LeadPayment, CRMDepartment)
from .models_crm import with_crm_outcome

ACTIONS = {'page', 'pulse', 'whatsapp', 'call', 'tracking', 'receipt', 'estimate',
           'invoice', 'feedback', 'whatsapp_link', 'enquiry', 'download'}
BOT = re.compile(r'bot|crawler|spider|headless|preview|facebookexternalhit|curl/|python-requests|lighthouse', re.I)


def digest(site, text):
    return salted_hmac('traffic', f'{site.pk}:{text}', algorithm='sha256').hexdigest()


def trusted_edge(request):
    if not getattr(settings, 'TRAFFIC_TRUST_EDGE', False):
        return False
    try:
        peer = ip_address(request.META.get('REMOTE_ADDR', ''))
        ip_address(request.headers.get('CF-Connecting-IP', ''))
    except ValueError:
        return False
    return peer.is_loopback and bool(request.headers.get('CF-Ray'))


def location(request):
    if not trusted_edge(request):
        return '', []
    h = request.headers
    country = h.get('CF-IPCountry', '')
    if not re.fullmatch('[A-Z]{2}',country) or country == 'XX':
        return '', []
    if not getattr(settings, 'TRAFFIC_EDGE_CITY', False):
        return country, []
    label = ' / '.join(v for v in (country, h.get('CF-Region'), h.get('CF-IPCity')) if v)
    try:
        lat, lon = (round(float(h[k])) for k in ('CF-IPLatitude', 'CF-IPLongitude'))
        if abs(lat) <= 90 and abs(lon) <= 180:
            return label[:160], [lat, lon]
    except (ValueError, OverflowError, KeyError):
        pass
    return label[:160], []


def tracker(request):
    response = HttpResponse(Path(__file__).with_name('traffic.js').read_bytes(), content_type='application/javascript')
    if request.GET.get('check') == 'location':
        response['Cache-Control'] = 'private, no-store'
        response['X-Location-Available'] = 'none'
        if trusted_edge(request) and request.headers.get('CF-IPCountry'):
            response['X-Location-Available'] = 'country'
            if all(request.headers.get(k) for k in ('CF-IPCity','CF-Region','CF-IPLatitude','CF-IPLongitude')):
                response['X-Location-Available'] = 'city'
    return response


def limited(site, request, kind, limit):
    ip = request.META.get('REMOTE_ADDR', '')
    if trusted_edge(request):
        ip = request.headers.get('CF-Connecting-IP', ip)
    key = 'traffic:' + digest(site, ip + kind)
    if cache.add(key, 1, 60):
        return False
    try:
        return cache.incr(key) > limit
    except ValueError:
        return False


@csrf_exempt
@require_POST
def collect(request, key):
    site = get_object_or_404(TrafficSite.objects.select_related('company'), key=key, active=True)
    if request.headers.get('Origin') != site.origin:
        return HttpResponse(status=403)

    def reply(status=204):
        response = HttpResponse(status=status)
        response['Access-Control-Allow-Origin'] = site.origin
        response['Cache-Control'] = 'no-store'
        return response

    if len(request.body) > 16384:
        return reply(413)
    try:
        data = json.loads(request.body)
        if not isinstance(data, dict) or any(not isinstance(v, str) for v in data.values()):
            return reply(400)
    except (ValueError, UnicodeError):
        return reply(400)
    kind = data.get('kind', '')
    if kind not in ACTIONS or not all(re.fullmatch('[a-f0-9-]{32,36}', data.get(k, ''))
                                      for k in ('id', 'session', 'visitor')):
        return reply(400)
    ua = request.headers.get('User-Agent', '')
    if request.user.is_staff:
        return reply(403 if kind == 'enquiry' else 204)
    if limited(site, request, 'all', 600):
        return reply(429)
    event_key = digest(site, data['id'])
    if BOT.search(ua) or data.get('trap'):
        if kind == 'page':
            TrafficEvent.objects.get_or_create(site=site, event_key=event_key, defaults={'kind': 'bot', 'page': '/'})
        return reply(403 if kind == 'enquiry' else 204)
    session = digest(site, data['session'])
    if kind == 'pulse':
        TrafficEvent.objects.filter(site=site, session=session, event_key=event_key, kind='page',
                                    at__gte=timezone.now()-timedelta(hours=12)).update(last_seen=timezone.now())
        return reply()
    private = request.headers.get('DNT') == '1' or request.headers.get('Sec-GPC') == '1'
    if private and kind != 'enquiry':
        return reply()

    def label(name, default=''):
        raw = data.get(name, '').strip()
        return re.sub(r'[^\w .:/-]', '', raw)[:80] or default

    def match(options, fallback):
        return next((name for token, name in options if token in ua), fallback)

    if kind == 'enquiry':
        name = data.get('name', '').strip()
        phone = re.sub(r'[\s()-]', '', data.get('phone', ''))
        message = data.get('message', '').strip()
        if not (0 < len(name) <= 150 and re.fullmatch(r'\+?[0-9]{7,15}', phone) and 0 < len(message) <= 1500):
            return reply(400)
        if limited(site, request, 'lead', 6):
            return reply(429)
    place, point = location(request)
    fields = dict(kind=kind, page=label('page', '/'), visitor=digest(site, data['visitor']),
                  session=session, source=label('source', 'Direct'), campaign=label('campaign'),
                  medium=label('medium'), location=place, point=point,
                  device='Tablet' if re.search('iPad|Tablet|Android(?!.*Mobile)', ua) else
                         'Mobile' if re.search('Mobile|iPhone', ua) else 'Desktop',
                  browser=match([('Edg', 'Edge'), ('OPR/', 'Opera'), ('Firefox', 'Firefox'),
                                 ('Chrome', 'Chrome'), ('CriOS', 'Chrome'), ('Safari', 'Safari')], 'Other'),
                  platform=match([('Android', 'Android'), ('iPhone', 'iOS'), ('iPad', 'iOS'),
                                  ('Windows', 'Windows'), ('Mac OS', 'macOS'), ('Linux', 'Linux')], 'Other'))
    if kind == 'enquiry' and (private or data.get('journey') != 'yes'):
        # Keep campaign totals, unlink the enquiry from the browsing session.
        fields.update(visitor='', session='', page='Enquiry', location='', point=[])
    with transaction.atomic():
        event, created = TrafficEvent.objects.get_or_create(site=site, event_key=event_key, defaults=fields)
        if not created:
            return reply(204 if event.kind == kind else 409)
        if kind == 'enquiry':
            departments = CRMDepartment.objects.filter(company=site.company, is_active=True)
            dept = departments.filter(code='general').first() or departments.order_by('-is_default', 'display_order', 'id').first()
            stage, owner = 'new', None
            if dept:
                stage = dept.stages.filter(is_active=True, is_won_stage=False, is_lost_stage=False).order_by(
                    'display_order','id').values_list('code',flat=True).first() or 'new'
                owner = dept.memberships.filter(role='leader',user__is_active=True,user__is_staff=True).order_by(
                    'pk').values_list('user_id',flat=True).first()
            lead = SalesLead.objects.create(company=site.company, department=dept, category='general',
                                            stage=stage, assigned_to_id=owner,
                                            lead_source='website', customer_name=name, customer_phone=phone,
                                            title=message[:200])
            LeadActivityLog.objects.create(lead=lead, action_type='created',
                note=f"Website enquiry · {site.origin} · {event.source} · {event.campaign}\n{message}")
            event.lead = lead
            event.journey = bool(event.session)
            event.save(update_fields=['lead', 'journey'])
    return reply()


def midnight(day):
    return timezone.make_aware(datetime.combine(day, time.min))


def report(sites, start, end, crm=True, financial=True, scope=Q()):
    now = timezone.now()
    first, after = midnight(start), midnight(end+timedelta(days=1))
    base = TrafficEvent.objects.filter(site__in=sites)
    events = base.filter(at__gte=first, at__lt=after)
    pages = events.filter(kind='page')
    prior = base.filter(kind='page', at__gte=midnight(start-(end-start)-timedelta(days=1)), at__lt=first)
    seen = set(base.filter(kind='page', at__lt=first, visitor__in=pages.values('visitor')).values_list('visitor', flat=True))
    visitors, visits = set(), {}
    metrics = ['source', 'medium', 'campaign', 'device', 'browser', 'platform', 'location', 'page', 'site']
    buckets = {name: Counter() for name in metrics}
    points = Counter()
    daily = {str(start+timedelta(days=i)): 0 for i in range((end-start).days+1)}
    heat = [[0]*24 for _ in range(7)]
    origins = dict(sites.values_list('pk', 'origin'))
    for row in pages.order_by('at').values().iterator():
        visitor = row['visitor']
        visitors.add(visitor)
        stamp = timezone.localtime(row['at'])
        daily[str(stamp.date())] += 1
        heat[stamp.weekday()][stamp.hour] += 1
        key = row['session']
        info = visits.setdefault(key, [row['at'], row['at'], 0])
        info[1] = max(info[1], min(after, row['last_seen']))
        info[2] += 1
        for metric in metrics:
            value = origins[row['site_id']] if metric == 'site' else row[metric]
            buckets[metric][value or 'Unknown'] += 1
        if row['point']:
            points[tuple(row['point'])] += 1
    actions = Counter(dict(events.exclude(kind__in=['page','enquiry']).values_list('kind').annotate(n=Count('id'))))
    totals = {'Visitors': len(visitors), 'Page views': sum(daily.values()), 'Sessions': len(visits),
              'New': len(visitors-seen), 'Returning': len(visitors & seen),
              'Bounce %': round(100*sum(v[2] == 1 for v in visits.values())/max(1,len(visits)), 1),
              'Avg seconds': round(sum((v[1]-v[0]).total_seconds() for v in visits.values())/max(1,len(visits))),
              'WhatsApp clicks': actions['whatsapp'], 'Calls': actions['call']}
    live = base.filter(kind='page', last_seen__gte=now-timedelta(seconds=90))
    result = dict(start=str(start), end=str(end), totals=totals, daily=daily, heat=heat, actions=dict(actions),
                  previous={'Visitors': prior.values('visitor').distinct().count(), 'Page views': prior.count()},
                  live=live.values('visitor').distinct().count(),
                  activity=[[timezone.localtime(t).strftime('%H:%M:%S'), origins[s], p, src] for t,s,p,src in
                            live.order_by('-last_seen').values_list('last_seen','site_id','page','source')[:12]],
                  groups={k: v.most_common(30) for k,v in buckets.items()},
                  points=[[x,y,n] for (x,y),n in points.most_common(200)],
                  alerts=[], campaigns=[], journeys=[])
    alerts = result['alerts']
    if totals['Page views'] >= max(50, 2*result['previous']['Page views']):
        alerts.append('Page views at least doubled compared with the previous period.')
    if actions['bot'] >= max(10, totals['Page views']//2):
        alerts.append('High automated traffic. Bots are excluded from page views.')
    for site in sites:
        if site.monitor and site.failures >= 2:
            alerts.append(site.origin+' failed consecutive availability checks.')
    if crm:
        leads = with_crm_outcome(SalesLead.objects.filter(scope, web_enquiry__in=events, company_id__in=sites.values('company_id'),
                                                         is_deleted=False)).select_related('web_enquiry')
        payments = {}
        if financial:
            payments = dict(LeadPayment.objects.filter(lead__in=leads, payment_date__lte=end)
                            .values_list('lead_id').annotate(total=Sum('amount')).order_by())
        campaigns = defaultdict(lambda: [0,0,Decimal(0),Decimal(0)])
        linked, customers = set(), set()
        for lead in leads.order_by('-created_at'):
            e = lead.web_enquiry
            line = campaigns[(origins[e.site_id], e.source, e.campaign or 'Unspecified')]
            line[0] += 1
            line[2] += payments.get(lead.pk, 0)
            won = lead.crm_outcome == 'won'
            if won:
                line[1] += 1
                if financial:
                    line[3] += lead.deal_value
            if e.journey:
                linked.add(e.visitor)
                if won:
                    customers.add(e.visitor)
                if len(result['journeys']) < 20:
                    steps = base.filter(site_id=e.site_id, visitor=e.visitor, session=e.session,
                                        at__lte=e.at).exclude(kind='enquiry').order_by('at')
                    result['journeys'].append([lead.pk, lead.lead_code, e.source, e.campaign,
                        [timezone.localtime(t).strftime('%H:%M')+' · '+k+' · '+p for t,k,p in steps.values_list('at','kind','page')[:50]]])
        for key, values in campaigns.items():
            result['campaigns'].append([*key, *(values if financial else values[:2])])
        totals['Leads'] = sum(v[0] for v in campaigns.values())
        totals['Won'] = sum(v[1] for v in campaigns.values())
        totals['Linked visitors'] = len(linked & visitors)
        totals['Customers'] = len(customers & visitors)
        totals['Visitor to customer %'] = round(100*totals['Customers']/max(1,len(visitors)),2)
        if financial:
            totals['Collected'] = sum(payments.values(), Decimal(0))
            totals['Won value'] = sum(v[3] for v in campaigns.values())
        if len(visitors)>=100 and totals['Leads']*100 < len(visitors):
            alerts.append('Fewer than one enquiry per 100 visitors.')
    return result



def export(data, fmt):
    rows = [['Website analytics', data['start'], data['end']], ['Live now', data['live']]]
    for name in ('totals','previous','actions','daily'):
        rows += [[name.title(), k, v] for k,v in data[name].items()]
    for name, pairs in data['groups'].items():
        rows += [[name.title(), k, v] for k,v in pairs]
    rows += [['Site', 'Source', 'Campaign', 'Leads', 'Won', 'Collected', 'Won value'], *data['campaigns']]
    rows += [['Day', 'Hour', 'Views']]
    rows += [[day,h,n] for day,counts in zip('Mon Tue Wed Thu Fri Sat Sun'.split(), data['heat']) for h,n in enumerate(counts) if n]
    output = BytesIO()
    if fmt == 'xlsx':
        from openpyxl import Workbook
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = 'Traffic'
        for row in rows:
            sheet.append(["'"+v if isinstance(v,str) and v.startswith(('=', '+', '-', '@')) else v for v in row])
        for column in 'ABCDEFG':
            sheet.column_dimensions[column].width = 32
        sheet.freeze_panes = 'A2'
        workbook.save(output)
        mime = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    else:
        from reportlab.pdfgen.canvas import Canvas
        from textwrap import wrap
        doc = Canvas(output)
        y = 800
        for row in rows:
            for line in wrap('   |   '.join(map(str, row)), 86):
                if y < 40:
                    doc.showPage()
                    y = 800
                doc.setFont('Courier', 9)
                doc.drawString(32,y,line)
                y -= 14
        doc.save()
        mime = 'application/pdf'
    response = HttpResponse(output.getvalue(), content_type=mime)
    response['Content-Disposition'] = f'attachment; filename="traffic-{data["end"]}.{fmt}"'
    return response


def configure(request, company):
    try:
        args = json.loads(request.body)
        if not isinstance(args,dict):
            raise ValueError
        if args.get('action') == 'add':
            origin = args['origin'].strip().lower().rstrip('/')
            URLValidator(schemes=['https'])(origin)
            parsed = urlsplit(origin)
            if len(origin)>255 or not parsed.hostname or parsed.netloc != parsed.hostname or origin != 'https://'+parsed.hostname:
                raise ValueError
            TrafficSite.objects.get_or_create(company=company, origin=origin)
        else:
            site = TrafficSite.objects.get(company=company, pk=int(args['site']))
            email = args.get('email','').strip()
            phone = args.get('phone','').strip()
            if email:
                validate_email(email)
            if phone and not re.fullmatch('[1-9][0-9]{10,14}',phone):
                raise ValueError
            site.alerts_email, site.alerts_phone = email, phone
            site.active = args.get('active') is True
            site.monitor = args.get('monitor') is True
            site.save(update_fields=['alerts_email','alerts_phone','active','monitor'])
        return JsonResponse({'ok': True})
    except (ValidationError, ValueError, TypeError, AttributeError, KeyError, TrafficSite.DoesNotExist):
        return JsonResponse({'error':'Check the HTTPS origin, email and international phone number.'},status=400)


@never_cache
@require_http_methods(['GET','POST'])
def dashboard(request, mobile=False):
    if mobile:
        from .views.mobile_api_views import authenticate_mobile_request, _work_space
        if not request.headers.get('Authorization','').startswith('Bearer '):
            return JsonResponse({'error':'Sign in required'}, status=401)
        user, error = authenticate_mobile_request(request)
        if error:
            return error
        workspace = _work_space(request,user)
    else:
        user = request.user
        workspace = getattr(request,'current_workspace',None)
    def can(key):
        return user.is_superuser or user_has_staff_access(user,key)
    if (not user.is_staff or not can('reports_dashboard') or
            (workspace is None and CompanyWorkspace.objects.exists())):
        return JsonResponse({'error':'Reports access required'},status=403)
    company = CompanyProfile.get_profile(workspace)
    if request.method == 'POST':
        if not user.is_superuser:
            return JsonResponse({'error':'Administrator required'},status=403)
        return configure(request,company)
    if not mobile and not request.GET.get('format'):
        return render(request,'job_tickets/traffic.html')
    all_sites = TrafficSite.objects.filter(company=company).order_by('origin')
    sites = all_sites
    today = timezone.localdate()
    try:
        if request.GET.get('site'):
            sites = sites.filter(pk=int(request.GET['site']))
            if not sites.exists():
                raise ValueError
        end = date.fromisoformat(request.GET.get('end') or str(today))
        start = date.fromisoformat(request.GET.get('start') or str(end-timedelta(days=6)))
        if start.year < 2000 or end > today or not 0 <= (end-start).days < 366:
            raise ValueError
    except (ValueError,OverflowError):
        return JsonResponse({'error':'Choose a valid site and up to 366 days ending today or earlier.'},status=400)
    crm = can('crm') and can('crm_reports')
    scope = Q()
    if crm and not user.is_superuser:
        from .models_crm import get_user_crm_departments
        departments = get_user_crm_departments(user, company)
        scope = Q(department__in=departments)
        if any(d.is_default for d in departments):
            scope |= Q(department__isnull=True)
        if not can('crm_view_all'):
            scope &= Q(assigned_to=user)
    data = report(sites,start,end,crm,can('reports_financial'),scope)
    fmt = request.GET.get('format')
    if fmt in ('xlsx','pdf'):
        return export(data,fmt)
    data['sites'] = []
    data['admin'] = user.is_superuser
    for site in all_sites:
        info = dict(id=site.pk, origin=site.origin, active=site.active)
        if user.is_superuser:
            src = request.build_absolute_uri('/traffic.js')
            info.update(snippet=f'<script defer src="{src}" data-site="{site.key}"></script>',
                        monitor=site.monitor, email=site.alerts_email, phone=site.alerts_phone,
                        checked=site.last_check, failures=site.failures)
        data['sites'].append(info)
    return JsonResponse(data)


@csrf_exempt
def mobile_dashboard(request):
    return dashboard(request,mobile=True)
