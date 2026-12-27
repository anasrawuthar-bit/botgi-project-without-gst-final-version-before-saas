import json
import uuid
from datetime import timedelta
from unittest.mock import patch
from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from .models import CompanyProfile, SalesLead, TrafficEvent, TrafficSite, LeadPayment
from .traffic import report
from .traffic_alerts import tick
from .views.helpers import issue_mobile_jwt


class TrafficTests(TestCase):
    @patch('job_tickets.traffic_alerts.notify')
    def test_retry_only_failed_channel(self, notify):
        from .traffic_alerts import daily
        self.site.alerts_email='alerts@example.org'
        self.site.alerts_phone='919999999999'
        notify.side_effect=[{'email'}, {'whatsapp'}]
        daily(self.site,self.day)
        self.assertIsNone(self.site.last_summary)
        self.site.refresh_from_db(fields=['summary_channels'])
        daily(self.site,self.day)
        self.assertEqual(notify.call_args.kwargs['skip'],['email'])
        self.assertEqual(self.site.last_summary,self.day)

    def test_trust_only_tunnel(self):
        from django.test import RequestFactory
        from .traffic import location
        headers=dict(HTTP_CF_IPCOUNTRY='IN',HTTP_CF_RAY='edge',HTTP_CF_IPCITY='Untrusted',
                     HTTP_CF_CONNECTING_IP='192.0.2.10')
        with self.settings(TRAFFIC_TRUST_EDGE=True,TRAFFIC_EDGE_CITY=False):
            self.assertEqual(location(RequestFactory().get('/',**headers)),('IN',[]))
            self.assertEqual(location(RequestFactory().get('/',REMOTE_ADDR='192.0.2.8',**headers)),('',[]))

    def setUp(self):
        self.site = TrafficSite.objects.create(company=CompanyProfile.get_profile(), origin='https://example.org')
        self.user = User.objects.create_superuser('owner', password='test-only')
        self.url = f'/traffic/{self.site.key}/'
        self.data = dict(visitor=uuid.uuid4().hex, session=uuid.uuid4().hex, page='Home',
                         source='Google', campaign='Summer')
        self.day = timezone.localdate()

    def send(self, kind, origin='https://example.org', **kw):
        body = dict(self.data, kind=kind, id=uuid.uuid4().hex)
        body.update(kw)
        return self.client.post(self.url, json.dumps(body), content_type='text/plain', HTTP_ORIGIN=origin)

    def test_journey_and_conversions(self):
        key = uuid.uuid4().hex
        self.assertEqual(self.send('page',id=key).status_code,204)
        self.send('pulse',id=key)
        self.send('whatsapp')
        self.send('page')
        for _ in range(2):
            self.assertEqual(self.send('enquiry',id=self.data['visitor'],name='Alex',phone='919999999999',
                                       message='Quote',journey='yes').status_code,204)
        lead = SalesLead.objects.get(lead_source='website')
        lead.stage='won'
        lead.deal_value=500
        lead.save()
        LeadPayment.objects.create(lead=lead,amount=45)
        data=report(TrafficSite.objects.all(),self.day,self.day)
        self.assertEqual(data['totals']['Visitor to customer %'],100)
        self.assertEqual(data['totals']['Bounce %'],0)
        self.assertEqual(data['totals']['Collected'],45)
        self.assertEqual(data['campaigns'][0][2],'Summer')
        self.assertEqual(len(data['journeys'][0][-1]),3)

    def test_isolation(self):
        self.assertEqual(self.send('page',origin='https://other.example').status_code,403)
        self.assertEqual(self.send('enquiry').status_code,400)
        self.client.force_login(self.user)
        self.send('page')
        self.assertFalse(TrafficEvent.objects.exists())
        self.assertEqual(self.client.get('/staff/analytics/?format=json&site=999').status_code,400)
        self.assertEqual(self.client.get('/staff/analytics/?format=json&start=2026-01-02&end=2026-01-01').status_code,400)

    def test_privacy(self):
        self.send('page')
        self.send('enquiry',name='Test',phone='919999999998',message='Enquiry')
        event=TrafficEvent.objects.get(kind='enquiry')
        self.assertFalse(event.session or event.visitor or event.journey)
        self.assertEqual(event.steps().count(),0)

    def test_web_mobile_and_exports(self):
        self.send('page')
        self.assertEqual(self.client.get('/api/mobile/analytics/').status_code,401)
        self.assertEqual(self.client.get('/staff/analytics/').status_code,403)
        self.client.force_login(self.user)
        web=self.client.get('/staff/analytics/?format=json').json()
        mobile=self.client.get('/api/mobile/analytics/',HTTP_AUTHORIZATION='Bearer '+issue_mobile_jwt(self.user))
        self.assertEqual(mobile.status_code,200)
        self.assertEqual(mobile.json()['totals'],web['totals'])
        for ext,magic in [('pdf',b'%PDF'),('xlsx',b'PK')]:
            self.assertTrue(self.client.get('/staff/analytics/?format='+ext).content.startswith(magic))

    @patch('job_tickets.traffic_alerts.notify')
    @patch('job_tickets.traffic_alerts.online',return_value=False)
    def test_monitor(self, probe, notify):
        site=self.site
        site.monitor=True
        site.alerts_email='admin@example.org'
        site.last_summary=self.day
        site.save()
        tick()
        tick()
        self.assertEqual(probe.call_count,1)
        TrafficSite.objects.update(last_check=timezone.now()-timedelta(minutes=6))
        tick()
        notify.assert_called_once()

    def test_external_install_and_controls(self):
        self.client.force_login(self.user)
        url='/staff/analytics/'
        response=self.client.post(url,{'action':'add','origin':'https://two.example'},content_type='application/json')
        self.assertEqual(response.status_code,200)
        other=TrafficSite.objects.get(origin='https://two.example')
        self.assertContains(self.client.get(url+'?format=json'),str(other.key))
        self.assertEqual(self.client.post(url,{'site':other.pk,'active':False,'monitor':False},
                                          content_type='application/json').status_code,200)
        self.client.logout()
        self.assertEqual(self.client.post(f'/traffic/{other.key}/',HTTP_ORIGIN=other.origin).status_code,404)

    def test_location_and_custom_pipeline(self):
        from .models import CRMDepartment, CRMPipelineStage
        department=CRMDepartment.objects.create(company=self.site.company,code='general',name='General')
        CRMPipelineStage.objects.create(company=self.site.company,department=department,code='intake',name='Intake')
        department.memberships.create(user=self.user,role='leader')
        body=dict(self.data,kind='page',id=uuid.uuid4().hex)
        with self.settings(TRAFFIC_TRUST_EDGE=True, TRAFFIC_EDGE_CITY=True):
            self.client.post(self.url,json.dumps(body),content_type='text/plain',HTTP_ORIGIN=self.site.origin,
                             HTTP_CF_CONNECTING_IP='192.0.2.1',HTTP_CF_RAY='test',
                             HTTP_CF_IPCOUNTRY='IN',HTTP_CF_REGION='Kerala',HTTP_CF_IPCITY='Kochi',
                             HTTP_CF_IPLATITUDE='10.21',HTTP_CF_IPLONGITUDE='76.31')
        event=TrafficEvent.objects.get(kind='page')
        self.assertEqual(event.point,[10,76])
        self.assertEqual(event.location,'IN / Kerala / Kochi')
        self.send('enquiry',name='Alex',phone='919999999999',message='Test')
        lead=SalesLead.objects.get(lead_source='website')
        self.assertEqual(lead.assigned_to,self.user)
        self.assertEqual(lead.stage,'intake')

    def test_staff_pages(self):
        self.client.force_login(self.user)
        self.assertContains(self.client.get('/staff/analytics/'),'Website analytics')
        from django.template.loader import get_template
        for name in ['client_status','job_billing_print','job_creation_receipt_print','crm/lead_detail','home']:
            get_template('job_tickets/'+name+'.html')

    def test_previous_period_and_bots(self):
        self.send('page')
        TrafficEvent.objects.update(at=timezone.now()-timedelta(days=1),last_seen=timezone.now()-timedelta(days=1))
        self.send('page')
        self.client.post(self.url,json.dumps(dict(self.data,kind='page',id=uuid.uuid4().hex)),
            content_type='text/plain',HTTP_ORIGIN=self.site.origin,HTTP_USER_AGENT='ExampleBot')
        data=report(TrafficSite.objects.all(),self.day,self.day)
        self.assertEqual(data['actions']['bot'],1)
        self.assertEqual(data['totals']['Returning'],1)
        self.assertEqual(data['totals']['Page views'],1)
        self.assertEqual(data['previous']['Visitors'],1)

