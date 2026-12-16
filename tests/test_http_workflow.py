"""Local HTTP acceptance path; every provider here is a fixture."""
from contextlib import closing
from email.parser import BytesParser
from email.policy import default
import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from wsgiref.simple_server import WSGIRequestHandler, make_server

from tide.app import Scheduler
from tide.crm import run_worker, status
from tide.mail_journey import stage_draft
from tide.providers import instant


URL = 'https://zoom.us/j/11111111111'
NOW = instant('2026-12-16T15:00:00Z')


class Calendar:
    def __init__(self): self.writes = []
    def busy(self,a,b): return []
    def create(self,job,a,b,join,notify,write):
        self.writes.append((job['id'],join,notify))
        write(calendar_event_id='fake-calendar')
        return join


class Zoom:
    def __init__(self): self.writes = []
    def create(self,job,a,b,write):
        self.writes.append(job['id'])
        write(zoom_meeting_id='fake-meeting')
        return URL


class CRM:
    destination='fixture:sandbox'
    def __init__(self): self.ids=[]
    def upsert(self,b): self.ids.append(b['id']); return True


class Quiet(WSGIRequestHandler):
    def log_message(self,*_): pass


class Workflow(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder=Path(folder.name)
        self.db=self.folder/'test.sqlite'
        self.calendar=Calendar(); self.zoom=Zoom()
        self.app=Scheduler(self.db,now=lambda:NOW,calendars={'microsoft':self.calendar},
                           zoom=self.zoom,public_booking=False,crm_outbox=True,durations=(15,30,45,60))
        self.addCleanup(self.app.pool.shutdown)
        self.server=make_server('127.0.0.1',0,self.app,handler_class=Quiet)
        self.addCleanup(self.server.server_close)
        thread=Thread(target=self.server.serve_forever,daemon=True,kwargs={'poll_interval':.02})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def fetch(self,path,body=None,role=None,expected=200):
        data=json.dumps(body).encode() if body is not None else None
        headers={'Content-Type':'application/json'} if data is not None else {}
        if role: headers['Authorization']='Bearer '+getattr(self.app,role+'_key')
        req=Request(f'http://127.0.0.1:{self.server.server_port}'+path,data=data,headers=headers)
        try: response=urlopen(req,timeout=3)
        except HTTPError as e: response=e
        with closing(response) as r:
            self.assertEqual(r.status,expected)
            return (json.load(r) if r.headers.get('Content-Type','').startswith('application/json') else r.read())

    def test_native_book_replay_recipient_link_draft_and_crm(self):
        self.assertIn(b'CLNDR',self.fetch('/'))
        self.assertIn(b'confirm',self.fetch('/app.js'))
        self.assertTrue(self.fetch('/health')['ok'])
        a=self.fetch('/api/availability?days=1&duration=60')
        self.assertEqual(a['duration_options'],[15,30,45,60])
        start=a['slots'][0]['start']
        request={'start':start,'email':'qa@example.test','title':'Fixture only','provider':'zoom','duration_minutes':60}
        self.fetch('/api/preview',request,role='read',expected=401)
        shorter=self.fetch('/api/preview',request|{'duration_minutes':15},role='book')
        p=self.fetch('/api/preview',request,role='book')
        self.assertEqual((instant(p['end'])-instant(p['start'])).total_seconds(),3600)
        self.assertFalse(p['will_invite'])
        self.assertEqual(self.calendar.writes,[])
        token={'confirmation_token':p['confirmation_token']}
        b=self.fetch('/api/book',token,role='book')
        self.assertEqual(self.fetch('/api/book',token,role='book'),b)
        self.assertEqual(b['join_url'],URL)
        self.assertEqual(len(self.calendar.writes),1)
        self.assertEqual(self.zoom.writes,[b['id']])
        self.fetch('/api/book',{'confirmation_token':shorter['confirmation_token']},role='book',expected=409)
        self.assertEqual(status(self.db),{'pending':1})
        self.fetch('/api/bookings/'+b['id'],expected=401)
        self.assertEqual(self.fetch('/api/bookings/'+b['id'],role='read')['calendar_event_id'],'fake-calendar')
        staged,f=stage_draft(self.db,self.folder/'drafts',b['id'],'confirmation','qa@host.test','America/Los_Angeles',now=NOW)
        msg=BytesParser(policy=default).parsebytes(f.read_bytes())
        self.assertEqual(staged,'prepared_for_review')
        self.assertEqual(msg['X-Unsent'],'1')
        self.assertIn(URL,msg.get_body(preferencelist=('html',)).get_content())
        crm=CRM()
        self.assertEqual(run_worker(self.db,crm),{'synced':1})
        self.assertEqual(run_worker(self.db,crm),{})
        self.assertEqual(crm.ids,[b['id']])

    def test_reject_unsupported_or_invalid_duration(self):
        self.fetch('/api/availability?duration=55',expected=400)
        a=self.fetch('/api/availability?days=1')
        self.assertEqual(a['duration_minutes'],30)
        request={'start':a['slots'][0]['start'],'email':'qa@example.test','title':'Fixture only','provider':'zoom'}
        for duration in (True,16,150,[30],45.0):
            self.fetch('/api/preview',request|{'duration_minutes':duration},role='book',expected=400)
        self.assertEqual(self.calendar.writes,[])
