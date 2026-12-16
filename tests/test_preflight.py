import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from tide.preflight import outlook_check, zoom_check, run, MS, ZM
from tide.providers import ProviderError, instant

NOW=instant('2026-12-16T15:00:00Z')


class Outlook:
    def __init__(self,address='owner@example.test',can_edit=True,teams=True,window=None):
        self.calendar={'owner':{'address':address},'canEdit':can_edit,
                       'allowedOnlineMeetingProviders':['teamsForBusiness'] if teams else []}
        self.window={'value':[]} if window is None else window
        self.calls=[]
    def token(self):return 'fixture'
    def call(self,method,path,token):
        self.calls.append((method,path,token))
        return self.window if 'calendarView' in path else self.calendar


class Checks(unittest.TestCase):
    def test_exact_owner_read_only_and_minimal_calendar_fields(self):
        o=Outlook()
        proof=outlook_check(o,owner='OWNER@example.test',require_teams=True,now=NOW)
        self.assertEqual(proof['calendar_write'],'reported_not_tested')
        self.assertEqual(proof['teams'],'advertised_not_tested')
        self.assertEqual([x[0] for x in o.calls],['GET','GET'])
        view=parse_qs(urlsplit(o.calls[1][1]).query)
        self.assertNotIn('subject',view['$select'][0])
        self.assertNotIn('attendees',view['$select'][0])
        self.assertNotIn('owner@example.test',str(proof))

    def test_fails_closed_on_wrong_mailbox_or_access(self):
        for opts,err in [({'address':'wrong@example.test'},'wrong_outlook_mailbox'),
                         ({'can_edit':False},'calendar_does_not_report_write_access'),
                         ({'teams':False},'teams_not_enabled_for_outlook_calendar'),
                         ({'window':{'value':[],'@odata.nextLink':'ignored'}},'outlook_availability_read_incomplete')]:
            with self.subTest(opts=opts),self.assertRaisesRegex(ValueError,err):
                outlook_check(Outlook(**opts),owner='owner@example.test',require_teams=True,now=NOW)

    def test_missing_configuration_is_not_a_pass(self):
        summary=run('owner@example.test',check_zoom=True,env={})
        self.assertFalse(summary['provider_checks_passed'])
        self.assertFalse(summary['production_ready'])
        self.assertIn('native_booking',summary['not_tested'])

    @patch('tide.preflight.outlook_check',side_effect=ProviderError('private provider content'))
    def test_redacts_provider_error(self,_):
        summary=run('owner@example.test',env={k:'fixture' for k in MS})
        self.assertFalse(summary['provider_checks_passed'])
        self.assertNotIn('private provider content',str(summary))

    def test_zoom_verified_account_host_no_booking_write(self):
        class Z:
            user='host@example.test'
            def token(self):return 'fixture'
        def read(method,path,h):
            self.assertEqual(method,'GET')
            self.assertTrue(path.endswith('host%40example.test'))
            return {'email':'host@example.test','status':'active'}
        self.assertEqual(zoom_check(Z(),read)['meeting_create'],'not_tested')
        with self.assertRaisesRegex(ValueError,'wrong_zoom_host'):
            zoom_check(Z(),lambda *args:{'id':'unknown','status':'active'})

    @patch('tide.preflight.zoom_check',return_value={'host':'verified_active'})
    @patch('tide.preflight.outlook_check',return_value={'organizer':'verified'})
    def test_even_all_probe_success_is_not_production_approval(self,*_):
        summary=run('owner@example.test',check_zoom=True,env={k:'fixture' for k in MS+ZM})
        self.assertTrue(summary['provider_checks_passed'])
        self.assertFalse(summary['production_ready'])
