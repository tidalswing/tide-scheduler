from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tide.app import Scheduler
from tide.crm import Salesforce, run_worker, status, reconcile, claim, use_sf_cli
from tide.providers import instant, ProviderError


class Stub:
    destination='fixture:workspace'
    def __init__(self, failure=False):
        self.calls=[]
        self.failure=failure
        self.verified=[]

    def upsert(self,b):
        self.calls.append(b['id'])
        if self.failure:
            raise ProviderError('Timeout after potential write')
        return True

    def verify(self,b):
        self.verified.append(b['id'])
        return True


class CRMTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now=instant('2026-12-16T13:00:00Z')
        self.db=Path(self.tmp.name)/'bookings.sqlite3'
        self.app=Scheduler(self.db,now=lambda:self.now,crm_outbox=True)
        self.addCleanup(self.app.pool.shutdown)

    def book(self,app=None):
        a=app or self.app
        start=a.availability(days=1)['slots'][0]['start']
        proposal=a.preview({'start':start,'title':'Private planning','email':'guest@example.org','provider':'none'})
        row=a.book(proposal['confirmation_token'])
        return row,proposal

    def test_off_by_default(self):
        p=Path(self.tmp.name)/'default.sqlite'
        a=Scheduler(p,now=lambda:self.now)
        self.addCleanup(a.pool.shutdown)
        row,_=self.book(a)
        self.assertEqual(row['state'],'confirmed')
        self.assertEqual(status(p),{})

    def test_confirm_then_queue_once_without_provider_call(self):
        b,p=self.book()
        self.assertEqual(b['state'],'confirmed')
        self.assertEqual(status(self.db),{'pending':1})
        self.app.book(p['confirmation_token'])
        self.assertEqual(status(self.db),{'pending':1})
        sink=Stub()
        self.assertEqual(run_worker(self.db,sink,now=self.now),{'synced':1})
        self.assertEqual(run_worker(self.db,sink,now=self.now),{})
        self.assertEqual(sink.calls,[b['id']])

    def test_concurrent_workers_claim_once(self):
        self.book()
        adapter=Stub()
        with ThreadPoolExecutor(max_workers=4) as p:
            out=list(p.map(lambda _:run_worker(self.db,adapter,now=self.now),range(4)))
        self.assertEqual(sum(x.get('synced',0) for x in out),1)
        self.assertEqual(len(adapter.calls),1)

    def test_ambiguous_update_not_retried_and_read_only_reconciliation(self):
        b,_=self.book()
        adapter=Stub(failure=True)
        self.assertEqual(run_worker(self.db,adapter,now=self.now),{'needs_review':1})
        self.assertEqual(run_worker(self.db,adapter,now=self.now),{})
        self.assertEqual(reconcile(self.db,adapter,b['id'],self.now),{'synced':1})
        self.assertEqual(adapter.calls,adapter.verified)
        self.assertEqual(status(self.db),{'synced':1})
        self.assertEqual(self.app.get_booking(b['id'])['state'],'confirmed')

    def test_destination_pinned_and_no_automatic_working_claim_retry(self):
        b,_=self.book()
        a=Stub()
        self.assertEqual(claim(self.db,a,self.now)['id'],b['id'])
        self.assertEqual(status(self.db),{'working':1})
        self.assertEqual(run_worker(self.db,a,now=self.now),{})
        other=Stub();other.destination='fixture:wrong-workspace'
        self.book()
        with self.assertRaisesRegex(ValueError,'different CRM'):
            run_worker(self.db,other,now=self.now)

    def test_uncertain_calendar_write_never_queues(self):
        class Broken:
            def busy(self,*_):return []
            def create(self,*_):raise ProviderError()
        other=Path(self.tmp.name)/'calendar.sqlite'
        app=Scheduler(other,now=lambda:self.now,crm_outbox=True,calendars={'google':Broken()})
        self.addCleanup(app.pool.shutdown)
        b,_=self.book(app)
        self.assertEqual(b['state'],'needs_review')
        self.assertEqual(status(other),{})

    @patch('tide.crm.fetch')
    def test_salesforce_external_id_fields_privacy_and_matching_readback(self,fetch):
        row,_=self.book()
        sf=Salesforce('https://fixture.sandbox.my.salesforce.com','synthetic-token','66.0')
        b=self.app.get_booking(row['id'])
        fetch.side_effect=[{},{'Tide_Booking_ID__c':b['id'],'Starts_At__c':b['start'],
                               'Ends_At__c':b['end'],'Provider__c':'none'}]
        self.assertTrue(sf.upsert(b))
        patch_call, get_call=fetch.call_args_list
        self.assertEqual(patch_call.args[0],'PATCH')
        self.assertTrue(patch_call.args[1].endswith('/Tide_Booking__c/Tide_Booking_ID__c/'+b['id']))
        self.assertEqual(set(patch_call.kwargs['data']),{'Starts_At__c','Ends_At__c','Provider__c'})
        self.assertEqual(get_call.args[0],'GET')

    @patch('tide.crm.fetch')
    def test_salesforce_mismatched_readback_not_success(self,fetch):
        row,_=self.book()
        sf=Salesforce('https://fixture.my.salesforce.com','synthetic-token','66.0')
        fetch.side_effect=[{}, {'Tide_Booking_ID__c':'f'*32}]
        with self.assertRaises(ProviderError):
            sf.upsert(self.app.get_booking(row['id']))

    def test_rejects_unexpected_destinations(self):
        for url in ('https://fixture.my.salesforce.com.evil.example','https://fake.salesforce.com',
                    'http://fixture.my.salesforce.com','https://secret@fixture.my.salesforce.com'):
            with self.assertRaises(ValueError):
                Salesforce(url,'token','66.0')

    def test_cli_uses_only_explicit_org_and_rejects_wrong_domain(self):
        def run(cmd,**kw):
            self.assertEqual(cmd,['sf','org','display','--target-org','approved-sandbox','--json'])
            self.assertTrue(kw['capture_output'])
            return SimpleNamespace(stdout=json.dumps({'status':0,'result':{'accessToken':'not shown','username':'clndr@example.test','instanceUrl':'https://approved.sandbox.my.salesforce.com'}}))
        self.assertEqual(use_sf_cli('approved-sandbox','https://approved.sandbox.my.salesforce.com',runner=run),'clndr@example.test')
        with self.assertRaisesRegex(ValueError,'could not be verified'):
            use_sf_cli('approved-sandbox','https://wrong.my.salesforce.com',runner=run)

    def test_cli_transport_no_token_and_exact_record_readback(self):
        rec,_=self.book()
        calls=[]
        def run(cmd,**kw):
            calls.append((cmd,kw))
            if cmd[1]=='org':
                return SimpleNamespace(stdout=json.dumps({'status':0,'result':{'username':'clndr@example.test',
                     'instanceUrl':'https://approved.sandbox.my.salesforce.com','accessToken':'not shown'}}))
            self.assertEqual(cmd[5:7],['--target-org','clndr@example.test'])
            self.assertTrue(cmd[4].startswith('/services/data/v66.0/sobjects/Tide_Booking__c/Tide_Booking_ID__c/'))
            if cmd[8]=='PATCH':
                self.assertNotIn('not shown',' '.join(cmd))
                self.assertEqual(set(json.loads(kw['input'])),{'Starts_At__c','Ends_At__c','Provider__c'})
                return SimpleNamespace(stdout=json.dumps({'status':0,'result':{'statusCode':201,'body':{}}}))
            return SimpleNamespace(stdout=json.dumps({'status':0,'result':{'statusCode':200,'body':{
                'Tide_Booking_ID__c':rec['id'],'Starts_At__c':rec['start'],'Ends_At__c':rec['end'],'Provider__c':'none'}}}))
        sf=Salesforce.from_cli('https://approved.sandbox.my.salesforce.com','approved-sandbox','66.0',runner=run)
        self.assertTrue(sf.upsert(self.app.get_booking(rec['id'])))
        self.assertEqual(len(calls),3)
        with self.assertRaises(ProviderError):
            sf.call('GET','https://approved.sandbox.my.salesforce.com/services/data/v66.0/sobjects/Contact/test')

    def test_provider_failure_does_not_consume_rest_of_queue(self):
        for _ in range(3):self.book()
        adapter=Stub(failure=True)
        self.assertEqual(run_worker(self.db,adapter,now=self.now),{'needs_review':1})
        self.assertEqual(status(self.db),{'needs_review':1,'pending':2})
        self.assertEqual(len(adapter.calls),1)
