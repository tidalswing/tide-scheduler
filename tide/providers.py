"""Server-side providers. No redirect following, blind write retries, or secret logging."""
import base64
import json
import re
import time
from datetime import datetime, timezone, timedelta
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler


class ProviderError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(method, url, headers=None, data=None, form=None):
    h = {'Accept': 'application/json', **(headers or {})}
    body = None
    if form is not None:
        h['Content-Type'] = 'application/x-www-form-urlencoded'
        body = urlencode(form).encode()
    if data is not None:
        h['Content-Type'] = 'application/json'
        body = json.dumps(data).encode()
    try:
        with build_opener(NoRedirect).open(Request(url, data=body, headers=h, method=method), timeout=7) as res:
            raw = res.read(2_000_001)
            if len(raw) > 2_000_000:
                raise ProviderError('Provider response exceeded size limit')
            obj = json.loads(raw) if raw else {}
            if not isinstance(obj, dict):
                raise ProviderError('Unexpected provider response')
            return obj
    except Exception:
        raise ProviderError('Provider request could not be verified') from None


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def instant(value):
    d = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if d.tzinfo is None:
        raise ValueError('Explicit timezone offset required')
    return d.astimezone(timezone.utc)


def verified_url(url, domains):
    if not isinstance(url, str) or len(url) > 2000 or any(ord(c) < 33 for c in url):
        raise ProviderError('Missing conference join URL')
    p = urlsplit(url)
    if p.scheme != 'https' or p.username or p.password or not p.hostname or not any(
            p.hostname == d or p.hostname.endswith('.' + d) for d in domains):
        raise ProviderError('Unrecognized conference join URL')
    return url


class Google:
    base = 'https://www.googleapis.com/calendar/v3'

    def __init__(self, client, secret, refresh, calendar='primary'):
        self.client, self.secret, self.refresh, self.calendar = client, secret, refresh, calendar
        self.events = '/calendars/' + quote(calendar, safe='') + '/events'

    def token(self):
        return fetch('POST', 'https://oauth2.googleapis.com/token', form={
            'client_id': self.client, 'client_secret': self.secret,
            'refresh_token': self.refresh, 'grant_type': 'refresh_token'})['access_token']

    def call(self, method, path, token, data=None):
        return fetch(method, self.base + path, {'Authorization': 'Bearer ' + token}, data=data)

    def busy(self, start, stop):
        obj = self.call('POST', '/freeBusy', self.token(), {
            'timeMin': iso(start), 'timeMax': iso(stop), 'items': [{'id': self.calendar}]})
        entries = list(obj['calendars'].values())
        if len(entries) != 1 or entries[0].get('errors'):
            raise ProviderError('Google availability incomplete')
        return [(instant(x['start']), instant(x['end'])) for x in entries[0]['busy']]

    def list_events(self, start, stop):
        q = urlencode({'timeMin': iso(start), 'timeMax': iso(stop), 'maxResults': 250,
                       'singleEvents': 'true', 'orderBy': 'startTime',
                       'fields': 'items(id,summary,start,end),nextPageToken'})
        result = self.call('GET', self.events + '?' + q, self.token())
        return {'events': [{'id': e['id'], 'title': e.get('summary', 'Busy'), 'start': e.get('start'),
                            'end': e.get('end')} for e in result['items']], 'truncated': bool(result.get('nextPageToken'))}

    def create(self, job, start, stop, join, notify, record):
        token = self.token()
        event_id = 'tide' + job['id']
        # Record the deterministic event ID before submitting for read-only recovery.
        record(calendar_event_id=event_id)
        body = {'id': event_id, 'summary': job['title'], 'visibility': 'private',
                'start': {'dateTime': iso(start)}, 'end': {'dateTime': iso(stop)}}
        if notify:
            body['attendees'] = [{'email': job['email']}]
        if join:
            body['location'] = join
            body['description'] = 'Join meeting: ' + join
        meet = job['provider'] == 'meet'
        if meet:
            body['conferenceData'] = {'createRequest': {'requestId': job['id'],
                                    'conferenceSolutionKey': {'type': 'hangoutsMeet'}}}
        extra = '&conferenceDataVersion=1' if meet else ''
        e = self.call('POST', self.events + '?sendUpdates=' + ('all' if notify else 'none') + extra, token, body)
        if e.get('id') != event_id:
            raise ProviderError('Unexpected calendar event ID')
        if meet:
            for i in range(4):
                for entry in e.get('conferenceData', {}).get('entryPoints', []):
                    if entry.get('entryPointType') == 'video':
                        return verified_url(entry.get('uri'), ('meet.google.com',))
                if i < 3:
                    time.sleep(i + 1)
                    e = self.call('GET', self.events + '/' + event_id, token)
            raise ProviderError('Meet provisioning was not verified')
        return join


def graph_instant(obj):
    if obj['timeZone'].upper() not in ('UTC', 'ETC/UTC'):
        raise ProviderError('Microsoft returned an unexpected timezone')
    raw = obj['dateTime']
    d = datetime.fromisoformat(raw.replace('Z', '+00:00'))
    return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d.astimezone(timezone.utc)


class Microsoft:
    base = 'https://graph.microsoft.com/v1.0'

    def __init__(self, tenant, client, secret, refresh):
        if not re.fullmatch(r'[A-Za-z0-9.-]+', tenant) or tenant in ('.', '..'):
            raise ValueError('Invalid Microsoft tenant')
        self.tenant, self.client, self.secret, self.refresh = tenant, client, secret, refresh

    def token(self):
        return fetch('POST', f'https://login.microsoftonline.com/{self.tenant}/oauth2/v2.0/token', form={
            'client_id': self.client, 'client_secret': self.secret,
            'refresh_token': self.refresh, 'grant_type': 'refresh_token',
            'scope': 'https://graph.microsoft.com/Calendars.ReadWrite offline_access'})['access_token']

    def call(self, method, path, token, data=None):
        return fetch(method, self.base + path, {'Authorization': 'Bearer ' + token,
                     'Prefer': 'outlook.timezone="UTC"'}, data=data)

    def view(self, start, stop, owner=False):
        token = self.token()
        fields = 'id,start,end,showAs,isCancelled' + (',subject' if owner else '')
        query = urlencode({'startDateTime': iso(start), 'endDateTime': iso(stop),
                           '$select': fields, '$top': 500})
        obj = self.call('GET', '/me/calendarView?' + query, token)
        return obj['value'], bool(obj.get('@odata.nextLink'))

    def busy(self, start, stop):
        items, truncated = self.view(start, stop)
        if truncated:
            raise ProviderError('Microsoft availability incomplete')
        return [(graph_instant(e['start']), graph_instant(e['end'])) for e in items
                if not e.get('isCancelled') and e.get('showAs') != 'free']

    def list_events(self, start, stop):
        items, truncated = self.view(start, stop, owner=True)
        return {'events': [{'id': e['id'], 'title': e.get('subject', 'Busy'),
                            'start': iso(graph_instant(e['start'])), 'end': iso(graph_instant(e['end']))} for e in items
                           if not e.get('isCancelled')], 'truncated': truncated}

    def create(self, job, start, stop, join, notify, record):
        body = {'subject': job['title'], 'sensitivity': 'private', 'transactionId': job['id'],
                'start': {'dateTime': iso(start)[:-1], 'timeZone': 'UTC'},
                'end': {'dateTime': iso(stop)[:-1], 'timeZone': 'UTC'}}
        if notify:
            body['attendees'] = [{'emailAddress': {'address': job['email']}, 'type': 'required'}]
        if join:
            body['location'] = {'displayName': join}
            body['body'] = {'contentType': 'text', 'content': 'Join meeting: ' + join}
        teams = job['provider'] == 'teams'
        if teams:
            body.update(isOnlineMeeting=True, onlineMeetingProvider='teamsForBusiness')
        token = self.token()
        e = self.call('POST', '/me/events', token, body)
        record(calendar_event_id=e['id'])
        if teams:
            return verified_url((e.get('onlineMeeting') or {}).get('joinUrl'),
                                ('teams.microsoft.com', 'teams.live.com', 'teams.cloud.microsoft'))
        return join


class Zoom:
    def __init__(self, account, client, secret, user):
        self.account, self.client, self.secret, self.user = account, client, secret, user

    def token(self):
        basic = base64.b64encode(f'{self.client}:{self.secret}'.encode()).decode()
        return fetch('POST', 'https://zoom.us/oauth/token',
                     {'Authorization': 'Basic ' + basic},
                     form={'grant_type': 'account_credentials', 'account_id': self.account})['access_token']

    def create(self, job, start, stop, record):
        token = self.token()
        e = fetch('POST', 'https://api.zoom.us/v2/users/' + quote(self.user, safe='') + '/meetings',
                  {'Authorization': 'Bearer ' + token}, data={'topic': job['title'], 'type': 2,
                   'start_time': iso(start), 'timezone': 'UTC', 'duration': int((stop - start) / timedelta(minutes=1)),
                   'settings': {'waiting_room': True, 'join_before_host': False, 'use_pmi': False}})
        record(zoom_meeting_id=str(e['id']))
        return verified_url(e.get('join_url'), ('zoom.us', 'zoomgov.com'))
