import io
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from tide.app import Error, Scheduler
from tide.providers import Google, Microsoft, Zoom, ProviderError, instant


class Calendar:
    def __init__(self):
        self.blocked = []
        self.reads = 0
        self.writes = []
        self.fail_read = False
        self.fail_write = False

    def busy(self,a,b):
        self.reads += 1
        if self.fail_read:
            raise ProviderError()
        return self.blocked

    def list_events(self,a,b):
        return {'events':[{'id':'abc','title':'Sensitive meeting'}],'truncated':False}

    def create(self,job,a,b,join,notify,record):
        self.writes.append((job['provider'],join,notify))
        record(calendar_event_id='calendar-1')
        if self.fail_write:
            raise ProviderError()
        return join or {'meet':'https://meet.google.com/abc-defg-hij','teams':'https://teams.microsoft.com/l/example'}.get(job['provider'])


class FixtureZoom:
    def __init__(self):
        self.calls = 0

    def create(self,job,a,b,record):
        self.calls += 1
        record(zoom_meeting_id='1234')
        return 'https://zoom.us/j/1234'


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.google=Calendar()
        self.microsoft=Calendar()
        self.zoom=FixtureZoom()
        self.clock=instant('2026-12-16T13:00:00Z')
        self.app=Scheduler(Path(self.tmp.name)/'bookings.sqlite', calendars={'google':self.google,'microsoft':self.microsoft},
                           zoom=self.zoom,now=lambda:self.clock,public_booking=False)

    def tearDown(self):
        self.app.pool.shutdown()
        self.tmp.cleanup()

    def sample(self,method='zoom'):
        day=self.app.availability()
        return {'start':day['slots'][0]['start'],'email':'guest@example.org','title':'Intro',
                'provider':method,'window_start':day['start_date'],'window_days':day['days']}

    def test_provider_choices_match_configs(self):
        self.assertEqual(set(self.app.choices()), {'none','zoom','meet','teams'})
        solo=Scheduler(Path(self.tmp.name)/'solo.sqlite')
        self.addCleanup(solo.pool.shutdown)
        self.assertEqual(solo.choices(),{'none':'No video link'})

    def test_fast_read_no_email_no_event_titles_and_cache_reuse(self):
        sample=self.sample()
        for _ in range(3):
            self.app.preview(sample)
        self.assertEqual((self.google.reads,self.microsoft.reads),(1,1))
        serialized=json.dumps(self.app.availability())
        self.assertNotIn('guest@example.org',serialized)
        self.assertNotIn('Sensitive meeting',serialized)
        self.assertFalse(self.google.writes)

    def test_zoom_link_attached_and_retry_is_idempotent(self):
        proposal=self.app.preview(self.sample())
        book=self.app.book(proposal['confirmation_token'])
        self.assertEqual(book['state'],'confirmed')
        self.assertEqual(book['join_url'],'https://zoom.us/j/1234')
        self.assertEqual(self.google.writes,[('zoom',book['join_url'],False)])
        self.assertEqual(self.app.book(proposal['confirmation_token']),book)
        self.assertEqual(self.zoom.calls,1)

    def test_teams_uses_microsoft_meet_uses_google(self):
        for method,host in [('teams','teams.microsoft.com'),('meet','meet.google.com')]:
            p=self.app.preview(self.sample(method))
            r=self.app.book(p['confirmation_token'])
            self.assertEqual(urlsplit(r['join_url']).hostname,host)
        self.assertEqual(self.google.writes,[('meet',None,False)])
        self.assertEqual(self.microsoft.writes,[('teams',None,False)])

    def test_stale_availability_rechecked_before_zoom(self):
        p=self.app.preview(self.sample())
        self.microsoft.blocked=[(instant(p['start']),instant(p['end']))]
        with self.assertRaisesRegex(Error,'slot_unavailable'):
            self.app.book(p['confirmation_token'])
        self.assertEqual(self.zoom.calls,0)
        self.assertEqual(self.app.get_booking(p['id'])['state'],'conflict')

    def test_uncertain_write_stays_reserved_no_retry(self):
        self.google.fail_write=True
        sample=self.sample()
        p=self.app.preview(sample)
        r=self.app.book(p['confirmation_token'])
        self.assertEqual(r['state'],'needs_review')
        self.assertEqual(self.app.book(p['confirmation_token']),r)
        self.assertEqual(self.zoom.calls,1)
        with self.assertRaisesRegex(Error,'slot_unavailable'):
            self.app.preview(sample)

    def test_parallel_booking_only_one_confirms(self):
        sample=self.sample()
        proposals=[self.app.preview(sample) for _ in range(5)]
        barrier=threading.Barrier(len(proposals))
        def commit(p):
            barrier.wait()
            try: return self.app.book(p['confirmation_token'])['state']
            except Error as e: return e.code
        with ThreadPoolExecutor(max_workers=5) as pool:
            result=list(pool.map(commit,proposals))
        self.assertEqual(result.count('confirmed'),1)
        self.assertEqual(result.count('slot_unavailable'),4)
        self.assertEqual(self.zoom.calls,1)

    def test_tampered_and_expired_proposals_do_not_book(self):
        p=self.app.preview(self.sample())
        with self.assertRaisesRegex(Error,'bad_confirmation_token'):
            self.app.book('x'+p['confirmation_token'])
        self.clock=instant('2026-12-16T13:30:00Z')
        with self.assertRaisesRegex(Error,'proposal_expired'):
            self.app.book(p['confirmation_token'])

    def test_sunday_no_slots_dst_shift_verified(self):
        # 9 a.m. Los Angeles remains 9 a.m. after DST, UTC offset changes.
        self.clock=instant('2026-10-29T00:00:00Z')
        self.assertEqual(self.app.availability('2026-10-30',1)['slots'][0]['start'],'2026-10-30T16:00:00Z')
        self.assertFalse(self.app.availability('2026-11-01',1)['slots'])
        self.assertEqual(self.app.availability('2026-11-02',1)['slots'][0]['start'],'2026-11-02T17:00:00Z')

    def test_live_availability_failure_fails_closed(self):
        self.google.fail_read=True
        with self.assertRaisesRegex(Error,'calendar_unavailable'):
            self.app.availability()

    def test_http_roles_method_and_private_lookup(self):
        def call(path,body=None,key=None):
            data=json.dumps(body).encode() if body is not None else b''
            env={'REQUEST_METHOD':'POST' if body is not None else 'GET','PATH_INFO':path,
                 'CONTENT_LENGTH':str(len(data)),'CONTENT_TYPE':'application/json','wsgi.input':io.BytesIO(data)}
            if key: env['HTTP_AUTHORIZATION']='Bearer '+key
            status=[]
            payload=b''.join(self.app(env,lambda line, headers:status.append(int(line.split(' ')[0]))))
            return status[0], json.loads(payload)
        self.assertEqual(call('/api/calendar')[0],401)
        self.assertEqual(call('/api/calendar',key=self.app.read_key)[0],200)
        self.assertEqual(call('/api/preview',self.sample(),self.app.read_key)[0],401)
        _,p=call('/api/preview',self.sample(),self.app.book_key)
        booking_status,row=call('/api/book',{'confirmation_token':p['confirmation_token']},self.app.book_key)
        self.assertEqual(booking_status,200)
        self.assertNotIn('email',row)
        path='/api/bookings/'+row['id']
        self.assertEqual(call(path)[0],401)
        self.assertEqual(call(path,key=self.app.read_key)[1]['email'],'guest@example.org')


class ProviderContractTests(unittest.TestCase):
    def setUp(self):
        self.job={'id':'a'*32,'provider':'meet','title':'Intro','email':'guest@example.org'}
        self.st=instant('2026-12-16T16:00:00Z')
        self.en=instant('2026-12-16T16:30:00Z')
        self.saved={}
    def record(self,**kw):
        self.saved.update(kw)
    @patch('tide.providers.time.sleep',return_value=None)
    @patch('tide.providers.fetch')
    def test_google_meet_polls_existing_event_and_invites_only_if_enabled(self,fetch,sleep):
        eid='tide'+self.job['id']
        fetch.side_effect=[{'access_token':'fake-token'},{'id':eid},
                           {'id':eid,'conferenceData':{'entryPoints':[{'entryPointType':'video','uri':'https://meet.google.com/abc-defg-hij'}]}}]
        url=Google('fake-client','fake-secret','fake-refresh').create(self.job,self.st,self.en,None,False,self.record)
        method,route,headers=fetch.call_args_list[1].args
        body=fetch.call_args_list[1].kwargs['data']
        self.assertEqual(method,'POST')
        self.assertIn('sendUpdates=none&conferenceDataVersion=1',route)
        self.assertNotIn('attendees',body)
        self.assertEqual(body['conferenceData']['createRequest']['conferenceSolutionKey']['type'],'hangoutsMeet')
        self.assertEqual(fetch.call_args_list[2].args[0],'GET')
        self.assertEqual(self.saved['calendar_event_id'],eid)
        self.assertTrue(url.startswith('https://meet.google.com/'))
    @patch('tide.providers.fetch')
    def test_teams_uses_native_calendar_invite(self,fetch):
        fetch.side_effect=[{'access_token':'fake-token'},
                           {'id':'teams-1','onlineMeeting':{'joinUrl':'https://teams.microsoft.com/l/meetup-join/id'}}]
        self.job['provider']='teams'
        Microsoft('organizations','fake-client','fake-secret','fake-refresh').create(self.job,self.st,self.en,None,True,self.record)
        body=fetch.call_args.kwargs['data']
        self.assertEqual(body['onlineMeetingProvider'],'teamsForBusiness')
        self.assertTrue(body['isOnlineMeeting'])
        self.assertEqual(body['transactionId'],self.job['id'])
        self.assertEqual(body['attendees'][0]['emailAddress']['address'],'guest@example.org')
    @patch('tide.providers.fetch')
    def test_zoom_keeps_join_url_not_host_url(self,fetch):
        fetch.side_effect=[{'access_token':'fake-token'},{'id':123,'join_url':'https://zoom.us/j/123',
                           'start_url':'https://zoom.us/sensitive'}]
        link=Zoom('fake-id','fake-client','fake-secret','owner@example.org').create(self.job,self.st,self.en,self.record)
        self.assertEqual(link,'https://zoom.us/j/123')
        self.assertEqual(self.saved,{'zoom_meeting_id':'123'})
        self.assertTrue(fetch.call_args.kwargs['data']['settings']['waiting_room'])
    @patch('tide.providers.fetch')
    def test_google_zoom_attachment_payload(self,fetch):
        fetch.side_effect=[{'access_token':'fake-token'},{'id':'tide'+self.job['id']}]
        self.job['provider']='zoom'
        join='https://zoom.us/j/123'
        Google('fake-client','fake-secret','fake-refresh').create(self.job,self.st,self.en,join,True,self.record)
        self.assertEqual(fetch.call_args.kwargs['data']['location'],join)
        self.assertIn('sendUpdates=all',fetch.call_args.args[1])
