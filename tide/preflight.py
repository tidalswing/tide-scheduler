"""Operator-only provider preflight. No calendar or meeting writes, no scheduler DB."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
import re
from urllib.parse import quote, urlencode

from .providers import Microsoft, Zoom, ProviderError, fetch, graph_instant, iso

MS=('MICROSOFT_TENANT','MICROSOFT_CLIENT_ID','MICROSOFT_CLIENT_SECRET','MICROSOFT_REFRESH_TOKEN')
ZM=('ZOOM_ACCOUNT_ID','ZOOM_CLIENT_ID','ZOOM_CLIENT_SECRET','ZOOM_HOST')
ADDRESS = re.compile(r'[^@\s]+@[^@\s]+\.[^@\s]+\Z')


def outlook_check(provider, *, owner, require_teams=False, now=None):
    if not isinstance(owner,str) or not ADDRESS.fullmatch(owner):
        raise ValueError('missing_or_invalid_expected_outlook_mailbox')
    token=provider.token()
    picked=provider.call('GET','/me/calendar?'+urlencode({
        '$select':'owner,canEdit,allowedOnlineMeetingProviders'
    }),token)
    address=picked.get('owner',{}).get('address')
    if not isinstance(address,str) or address.casefold()!=owner.casefold():
        raise ValueError('wrong_outlook_mailbox')
    if picked.get('canEdit') is not True:
        raise ValueError('calendar_does_not_report_write_access')
    teams='teamsForBusiness' in (picked.get('allowedOnlineMeetingProviders') or [])
    if require_teams and not teams:
        raise ValueError('teams_not_enabled_for_outlook_calendar')
    a=now or datetime.now(timezone.utc)
    b=a+timedelta(hours=6)
    window=provider.call('GET','/me/calendarView?'+urlencode({
        'startDateTime':iso(a),'endDateTime':iso(b),
        '$select':'start,end,showAs,isCancelled','$top':100
    }),token)
    if window.get('@odata.nextLink') or not isinstance(window.get('value'),list):
        raise ValueError('outlook_availability_read_incomplete')
    for row in window['value']:
        if row.get('isCancelled'):
            continue
        if (not isinstance(row.get('showAs'),str) or
                graph_instant(row['start'])>=graph_instant(row['end'])):
            raise ValueError('outlook_availability_read_incomplete')
    return {'organizer':'verified','calendar_read':'verified','calendar_write':'reported_not_tested',
            'teams':'advertised_not_tested' if teams else 'not_advertised'}


def zoom_check(provider, read=fetch):
    token=provider.token()
    user=read('GET','https://api.zoom.us/v2/users/'+quote(provider.user,safe=''),
              {'Authorization':'Bearer '+token})
    candidates=[user.get('id'),user.get('email')]
    if not any(isinstance(i,str) and provider.user.casefold()==i.casefold() for i in candidates):
        raise ValueError('wrong_zoom_host')
    if str(user.get('status','')).lower()!='active':
        raise ValueError('zoom_host_not_confirmed_active')
    return {'host':'verified_active','meeting_create':'not_tested'}


def settings(keys,env):
    values=tuple(env.get(k) for k in keys)
    return values if all(values) else None


def run(exact_mailbox, *, require_teams=False, check_zoom=False, env=None):
    env=os.environ if env is None else env
    checks={'outlook':{'status':'blocked','reason':'missing_outlook_configuration'},
            'zoom':{'status':'skipped','reason':'not_requested'}}
    ms=settings(MS,env)
    if ms:
        try:
            checks['outlook']={'status':'verified',**outlook_check(Microsoft(*ms),
                                    owner=exact_mailbox,require_teams=require_teams)}
        except (ValueError,ProviderError,AttributeError,TypeError,KeyError) as e:
            known=('missing_or_invalid_expected_outlook_mailbox','wrong_outlook_mailbox',
                   'calendar_does_not_report_write_access','teams_not_enabled_for_outlook_calendar',
                   'outlook_availability_read_incomplete')
            checks['outlook']['reason']=str(e) if str(e) in known else 'outlook_probe_failed'
    if check_zoom:
        checks['zoom']={'status':'blocked','reason':'missing_zoom_configuration'}
        zm=settings(ZM,env)
        if zm:
            try:
                checks['zoom']={'status':'verified',**zoom_check(Zoom(*zm))}
            except (ValueError,ProviderError,AttributeError,TypeError,KeyError) as e:
                known=('wrong_zoom_host','zoom_host_not_confirmed_active')
                checks['zoom']['reason']=str(e) if str(e) in known else 'zoom_probe_failed'
    return {'provider_checks_passed':all(c['status'] in ('verified','skipped') for c in checks.values()),
            'provider_checks':checks,
            'production_ready':False,
            'not_tested':['native_booking','invite_delivery','salesforce_write','public_cutover']}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--outlook-owner',required=True)
    p.add_argument('--require-teams',action='store_true')
    p.add_argument('--check-zoom',action='store_true')
    a=p.parse_args()
    summary=run(a.outlook_owner,require_teams=a.require_teams,check_zoom=a.check_zoom)
    print(json.dumps(summary,sort_keys=True))
    return 0 if summary['provider_checks_passed'] else 1


if __name__=='__main__':
    raise SystemExit(main())
