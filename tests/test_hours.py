import tempfile
import unittest
from pathlib import Path
from tide.hours import Hours, load_hours
from tide.app import Error, Scheduler, from_env
from unittest.mock import patch
import os
from tide.providers import instant


class HoursTests(unittest.TestCase):
    def config(self, **overrides):
        return Hours(dict({'weekly':{'wed':[['09:00','10:00'],['13:00','14:00']]}}, **overrides))

    def app(self,hours,now='2026-12-16T15:00:00Z'):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        app=Scheduler(Path(tmp.name)/'test.sqlite',hours=hours,now=lambda:instant(now))
        self.addCleanup(app.pool.shutdown)
        return app

    def test_notice_split_intervals_and_increment(self):
        app=self.app(self.config(notice_minutes=135,step_minutes=15))
        slots=app.availability(days=1)['slots']
        self.assertEqual([x['start'][11:16] for x in slots],['17:15','17:30','21:00','21:15','21:30'])
        with self.assertRaises(Error):
            app.slot('2026-12-16T17:00:00Z')
        with self.assertRaises(Error):
            app.slot('2026-12-16T17:20:00Z')

    def test_override_closes_and_opens(self):
        app=self.app(self.config(overrides={'2026-12-16':[],'2026-12-17':[['08:30','09:00']]}))
        slots=app.availability(days=2)['slots']
        self.assertEqual(len(slots),1)
        self.assertTrue(slots[0]['start'].startswith('2026-12-17T16:30'))

    def test_short_horizon_excludes_remaining_week(self):
        app=self.app(self.config(horizon_days=1,overrides={'2026-12-17':[['09:00','10:00']]}))
        self.assertTrue(all(x['start'].startswith('2026-12-16') for x in app.availability()['slots']))
        with self.assertRaises(Error):
            app.slot('2026-12-17T17:00:00Z')

    def test_never_offers_ambiguous_fall_back(self):
        app=self.app(Hours({'weekly':{'sun':[['01:00','03:00']]}}),'2026-11-01T01:00:00Z')
        self.assertEqual([x['start'][11:16] for x in app.availability('2026-11-01',1)['slots']],['10:00','10:30'])

    def test_required_provider_cannot_fall_back_to_demo(self):
        with patch.dict(os.environ,{'TIDE_REQUIRE_CALENDAR':'microsoft','TIDE_DEFAULT_CALENDAR':'microsoft'},clear=True):
            with self.assertRaisesRegex(ValueError,'Required production calendar'):
                from_env()

    def test_invalid_policies_fail_preflight(self):
        for policy in ({'weeky':{}},{'weekly':{'wed':[['08:00','12:00'],['11:00','16:00']]}},
                       {'weekly':{},'horizon_days':True},{'weekly':{},'overrides':{'20261216':[]}}):
            with self.subTest(policy=policy), self.assertRaises(ValueError):
                Hours(policy)
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'hours.json'
            p.write_text('{"weekly":{},"weekly":{}}')
            with self.assertRaises(ValueError):
                load_hours(p)
