from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from pathlib import Path
import sqlite3
import tempfile
import unittest

from tide.app import Scheduler
from tide.mail_journey import render, stage_draft
from tide.providers import ProviderError

NOW = datetime(2026,12,16,15,tzinfo=timezone.utc)
ID = 'ab'*16
BOOKING = {'id': ID, 'start':'2026-12-16T18:30:00Z', 'end':'2026-12-16T19:00:00Z',
           'email':'guest@example.org', 'title':'Studio intro & roadmap', 'provider':'zoom',
           'state':'confirmed', 'join_url':'https://zoom.us/j/123?pwd=hello'}
SENDER='host@example.org'
ZONE='America/Los_Angeles'


class TestMail(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.scheduler=Scheduler(self.root/'db')
        self.addCleanup(self.scheduler.pool.shutdown)
        with closing(sqlite3.connect(self.root/'db')) as conn, conn:
            conn.execute('INSERT INTO bookings(id,start,end,title,email,provider,state,join_url,updated) VALUES(?,?,?,?,?,?,?,?,?)',
                         tuple(BOOKING[k] for k in ('id','start','end','title','email','provider','state','join_url'))+(NOW.isoformat(),))

    def stage(self,stage='confirmation'):
        return stage_draft(self.root/'db',self.root/'drafts',ID,stage,SENDER,ZONE,now=NOW)

    def test_branded_mime_has_html_plain_confirmed_utc_and_owner_selected_recipient(self):
        state, path = self.stage()
        self.assertEqual(state,'prepared_for_review')
        msg=BytesParser(policy=policy.default).parsebytes(path.read_bytes())
        self.assertEqual(msg['From'],SENDER)
        self.assertEqual(msg['To'],BOOKING['email'])
        self.assertEqual(msg['X-Unsent'],'1')
        all_parts={p.get_content_type():p.get_content() for p in msg.iter_parts()}
        self.assertIn("10:30 AM PST", all_parts['text/plain'])
        self.assertIn("Studio intro &amp; roadmap", all_parts['text/html'])
        self.assertIn("Join on Zoom", all_parts['text/html'])
        self.assertNotIn('host_url', all_parts['text/html'])
        self.assertFalse(path.stat().st_mode & 0o077)

    def test_atomic_concurrent_repeated_confirmations_have_one_file_and_id(self):
        with ThreadPoolExecutor(max_workers=6) as p:
            results=list(p.map(lambda _:self.stage(),range(12)))
        self.assertEqual(sum(s=='prepared_for_review' for s,path in results),1)
        self.assertEqual(len({path for s,path in results}),1)
        self.assertEqual(len(list((self.root/'drafts').glob('*.eml'))),1)

    def test_changed_booking_does_not_replace_previous_draft(self):
        _,path=self.stage()
        old=path.read_bytes()
        with closing(sqlite3.connect(self.root/'db')) as conn, conn:
            conn.execute('UPDATE bookings SET title=? WHERE id=?',('Updated title',ID))
        state,newpath=self.stage()
        self.assertEqual(state,'review_existing_draft')
        self.assertEqual(newpath,path)
        self.assertEqual(path.read_bytes(),old)

    def test_reminder_window_and_separate_artifact(self):
        self.assertNotEqual(self.stage()[1], self.stage('reminder')[1])
        with self.assertRaises(ValueError):
            render(BOOKING, 'reminder', SENDER, ZONE, now=datetime(2026,12,14,13,tzinfo=timezone.utc))

    def test_rejects_unconfirmed_invalid_link_and_header_injection(self):
        with self.assertRaises(ValueError): render(BOOKING|{'state':'pending'},'confirmation',SENDER,ZONE,now=NOW)
        with self.assertRaises(ProviderError): render(BOOKING|{'join_url':'https://zoom.us.example.org/fake'},'confirmation',SENDER,ZONE,now=NOW)
        with self.assertRaises(ValueError): render(BOOKING,'confirmation','a@example.org\r\nBcc: c@example.org',ZONE,now=NOW)

    def test_none_and_branded_escaping(self):
        key,msg,html=render(BOOKING|{'provider':'none'},'confirmation',SENDER,ZONE,brand='<Studio>',now=NOW)
        self.assertIn('&lt;STUDIO&gt;',html)
        self.assertNotIn('zoom.us',html)
        self.assertIn('No video link',html)

    def test_alternate_brand_colors_are_validated(self):
        _,_,html=render(BOOKING,'confirmation',SENDER,ZONE,now=NOW,colors={'accent':'#445566'})
        self.assertIn('#445566',html)
        with self.assertRaises(ValueError):
            render(BOOKING,'confirmation',SENDER,ZONE,now=NOW,colors={'accent':'red;url(test)'})
