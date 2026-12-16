from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from tide.attendance import prep
from tide.providers import instant


class PrepJob(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/'test.sqlite'
        self.folder=Path(tmp.name)/'outbox'
        self.bid='a'*32
        self.now=instant('2026-12-16T14:00:00Z')
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute('''CREATE TABLE bookings(id,start,end,provider,calendar_event_id,state,join_url,email)''')
            c.execute('INSERT INTO bookings VALUES (?,?,?,?,?,?,?,?)',
                (self.bid,'2026-12-16T20:00:00Z','2026-12-16T20:30:00Z','zoom','fixture','confirmed',
                 'https://zoom.us/j/123?pwd=placeholder','someone@example.test'))
    def stage(self, **kw):
        return prep(self.db,self.folder,self.bid,owner_approved=True,now=self.now,**kw)
    def test_one_private_job_without_link_or_guest(self):
        self.assertEqual(self.stage(),'staged')
        self.assertEqual(self.stage(),'already_staged')
        f,=self.folder.glob('*.json')
        v=json.loads(f.read_text())
        self.assertEqual(v['action'],'prepare_only')
        self.assertEqual(v['provider'],'zoom')
        self.assertFalse(v['join'] or v['speak'] or v['record'])
        self.assertNotIn('zoom.us',f.read_text())
        self.assertNotIn('someone',f.read_text())
        self.assertEqual(f.stat().st_mode & 0o077,0)
    def test_only_confirmed_upcoming_and_authorized(self):
        with self.assertRaises(ValueError):
            prep(self.db,self.folder,self.bid,now=self.now)
        self.now=instant('2026-12-16T20:00:00Z')
        with self.assertRaises(ValueError):
            self.stage()
        self.now=instant('2026-12-16T14:00:00Z')
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute("UPDATE bookings SET state='canceled'")
        with self.assertRaises(ValueError):
            self.stage()
        self.assertFalse(self.folder.exists())
    def test_changed_start_does_not_silently_overwrite(self):
        self.stage()
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute("UPDATE bookings SET start='2026-12-16T19:45:00Z'")
        self.assertEqual(self.stage(),'needs_review')
    def test_reject_shared_folder(self):
        self.folder.mkdir(mode=0o700)
        self.folder.chmod(0o755)
        with self.assertRaises(ValueError):
            self.stage()
