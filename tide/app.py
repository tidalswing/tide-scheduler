"""Dependency-free WSGI scheduler for one host. See docs before internet deployment."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, time as clocktime, timedelta, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo

from .hours import load_hours
from .providers import Google, Microsoft, Zoom, ProviderError, instant, iso

UTC = timezone.utc
OPTIONS = {'none': 'No video link', 'zoom': 'Zoom', 'meet': 'Google Meet', 'teams': 'Microsoft Teams'}
DEMO_SECRET = secrets.token_urlsafe(48)
DEMO_READ = secrets.token_urlsafe(40)
DEMO_BOOK = secrets.token_urlsafe(40)
EMAIL = re.compile(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~.-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9.-]{0,189}[A-Za-z0-9])?\.[A-Za-z]{2,24}\Z")


class Error(Exception):
    def __init__(self, status, code):
        self.status, self.code = status, code


class Scheduler:
    def __init__(self, db, zone='America/Los_Angeles', secret=DEMO_SECRET, read_key=DEMO_READ,
                 book_key=DEMO_BOOK, calendars=None, zoom=None, default_calendar=None,
                 public_booking=True, notify=False, open_hour=9, close_hour=17,
                 duration=30, now=None, cache_seconds=12, crm_outbox=False, hours=None, durations=None):
        if not (0 <= open_hour < close_hour <= 23 and 15 <= duration <= 120 and duration % 5 == 0):
            raise ValueError('Invalid working hours or duration')
        if min(map(len, (secret, read_key, book_key))) < 32 or len({secret, read_key, book_key}) != 3:
            raise ValueError('Use three distinct keys, each at least 32 characters')
        self.db, self.zone, self.secret, self.read_key, self.book_key = str(db), ZoneInfo(zone), secret.encode(), read_key, book_key
        self.calendars = calendars or {}
        self.zoom, self.default_calendar, self.public_booking, self.notify = zoom, default_calendar, public_booking, notify
        if default_calendar not in (None, *self.calendars):
            raise ValueError('Default calendar must be configured')
        if self.calendars and default_calendar is None:
            self.default_calendar = next(iter(self.calendars))
        self.open_hour, self.close_hour, self.duration = open_hour, close_hour, duration
        options = tuple(durations) if durations is not None else (duration,)
        if (not 1 <= len(options) <= 12 or duration not in options or
                any(type(n) is not int or n < 15 or n > 120 or n % 5 for n in options) or
                len(set(options)) != len(options)):
            raise ValueError('Invalid allowed meeting durations')
        self.durations = tuple(sorted(options))
        self.now = now or (lambda: datetime.now(UTC))
        self.crm_outbox = crm_outbox
        self.hours = hours
        self.notice = hours.notice if hours else 5
        self.horizon = hours.horizon if hours else 90
        self.cache, self.lock, self.cache_seconds = {}, threading.Lock(), max(0, min(20, cache_seconds))
        self.pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix='calendar-read')
        # Precreate a mode-0600 file without changing an existing file's permissions.
        try:
            os.close(os.open(self.db, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            pass
        with closing(self.conn()) as c:
            c.execute('PRAGMA journal_mode=WAL')
            c.execute('''CREATE TABLE IF NOT EXISTS bookings (
                id TEXT PRIMARY KEY, start TEXT NOT NULL, end TEXT NOT NULL,
                title TEXT NOT NULL, email TEXT NOT NULL, provider TEXT NOT NULL,
                state TEXT NOT NULL, calendar TEXT, calendar_event_id TEXT,
                zoom_meeting_id TEXT, join_url TEXT, updated TEXT NOT NULL
            )''')
            c.execute('CREATE INDEX IF NOT EXISTS bookings_slots ON bookings(start,end,state)')
            c.execute("""CREATE TABLE IF NOT EXISTS crm_outbox (
                booking_id TEXT PRIMARY KEY REFERENCES bookings(id), state TEXT NOT NULL,
                changed TEXT NOT NULL, destination TEXT
            )""")
            c.execute("CREATE INDEX IF NOT EXISTS crm_pending ON crm_outbox(state,changed)")
            c.commit()

    def conn(self):
        c = sqlite3.connect(self.db, timeout=5)
        c.row_factory = sqlite3.Row
        return c

    def choices(self):
        return {k: v for k, v in OPTIONS.items() if
                k == 'none' or (k == 'zoom' and self.zoom) or
                (k == 'meet' and 'google' in self.calendars) or
                (k == 'teams' and 'microsoft' in self.calendars)}

    def runway(self, day, days=7):
        try:
            d = date.fromisoformat(day) if day else self.now().astimezone(self.zone).date()
            n = int(days)
        except (ValueError, TypeError):
            raise Error(400, 'invalid_dates') from None
        today = self.now().astimezone(self.zone).date()
        last_start = self.horizon-1 if self.hours else self.horizon-n
        if not 1 <= n <= 14 or not today <= d <= today + timedelta(days=last_start):
            raise Error(400, 'dates_out_of_range')
        return d, n

    def get_busy(self, start, stop, fresh=False):
        results = []
        misses = {}
        now = time.monotonic()
        for name, provider in self.calendars.items():
            cache_key = name, start, stop
            with self.lock:
                item = self.cache.get(cache_key)
            if not fresh and item and item[0] > now:
                results.extend(item[1])
            else:
                misses[cache_key] = self.pool.submit(provider.busy, start, stop)
        try:
            for key, job in misses.items():
                value = job.result(timeout=10)
                if not isinstance(value, list) or any(a >= b for a, b in value):
                    raise ProviderError('Invalid calendar availability')
                results.extend(value)
                if not fresh and self.cache_seconds:
                    with self.lock:
                        if len(self.cache) >= 64:
                            self.cache.pop(next(iter(self.cache)))
                        self.cache[key] = time.monotonic() + self.cache_seconds, value
        except Exception:
            raise Error(503, 'calendar_unavailable') from None
        return results

    def local_busy(self, start, stop):
        with closing(self.conn()) as c:
            return [(instant(r['start']), instant(r['end'])) for r in c.execute(
                "SELECT start,end FROM bookings WHERE start < ? AND end > ? AND state != 'conflict'",
                (iso(stop), iso(start)))]

    def length(self, value):
        if value is None:
            return self.duration
        if isinstance(value,str) and re.fullmatch(r'[0-9]{1,3}',value):
            value=int(value)
        if type(value) is not int or value not in self.durations:
            raise Error(400,'duration_unavailable')
        return value

    def slots_for(self, day, minutes=None):
        if day >= self.now().astimezone(self.zone).date() + timedelta(days=self.horizon):
            return
        intervals = (self.hours.intervals(day) if self.hours else
                     ((clocktime(self.open_hour),clocktime(self.close_hour)),) if day.weekday()<5 else ())
        minutes = self.length(minutes)
        duration = timedelta(minutes=minutes)
        step = timedelta(minutes=(self.hours.step if self.hours and self.hours.step else minutes))
        for opens, closes in intervals:
            a = datetime.combine(day,opens,self.zone)
            end = datetime.combine(day,closes,self.zone)
            while a + duration <= end:
                b = a + duration
                # Fail closed on nonexistent or ambiguous wall times.
                if all(t.utcoffset()==t.replace(fold=1).utcoffset() for t in (a,b)) and a.utcoffset()==b.utcoffset():
                    yield a.astimezone(UTC), b.astimezone(UTC)
                a += step

    @staticmethod
    def conflict(a, b, busy):
        return any(a < y and x < b for x, y in busy)

    def availability(self, day=None, days=7, minutes=None):
        minutes = self.length(minutes)
        day, days = self.runway(day, days)
        a = datetime.combine(day, clocktime.min, self.zone).astimezone(UTC)
        b = datetime.combine(day + timedelta(days=days), clocktime.min, self.zone).astimezone(UTC)
        busy = self.get_busy(a, b) + self.local_busy(a, b)
        earliest = self.now() + timedelta(minutes=self.notice)
        slots = [{'start': iso(x), 'end': iso(y)} for i in range(days)
                 for x, y in self.slots_for(day + timedelta(days=i),minutes)
                 if x >= earliest and not self.conflict(x, y, busy)]
        return {'timezone': self.zone.key, 'duration_minutes': minutes,'duration_options':self.durations, 'start_date': day.isoformat(),
                'days': days, 'slots': slots, 'meeting_tools': self.choices(), 'public_booking': self.public_booking}

    def decode_token(self, token):
        try:
            packed, mac = token.split('.')
            actual = hmac.new(self.secret, packed.encode('ascii'), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(actual, mac):
                raise ValueError()
            record = json.loads(base64.urlsafe_b64decode(packed))
            if record['expires'] < self.now().timestamp():
                raise Error(410, 'proposal_expired')
            return record
        except Error:
            raise
        except (KeyError, TypeError, ValueError, UnicodeError, AttributeError):
            raise Error(400, 'bad_confirmation_token') from None

    def slot(self, start, minutes=None):
        try:
            a = instant(start)
        except (AttributeError, TypeError, ValueError, OverflowError):
            raise Error(400, 'invalid_slot') from None
        day = a.astimezone(self.zone).date()
        self.runway(day.isoformat(), 1)
        if a >= self.now() + timedelta(minutes=self.notice):
            for x, y in self.slots_for(day,minutes):
                if a == x:
                    return x, y
        raise Error(409, 'slot_unavailable')

    def preview(self, body):
        title, email, provider = (body.get('title'), body.get('email'), body.get('provider', 'none'))
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 100 or not title.isprintable():
            raise Error(400, 'invalid_title')
        if not isinstance(email, str) or len(email) > 254 or not EMAIL.fullmatch(email):
            raise Error(400, 'invalid_email')
        if not isinstance(provider, str) or provider not in self.choices():
            raise Error(400, 'provider_unavailable')
        minutes=self.length(body.get('duration_minutes'))
        a, b = self.slot(body.get('start'),minutes)
        localday = a.astimezone(self.zone).date()
        # Availability cache is keyed to the same window, so pass its start/days
        # when known (browser and agents receive these with the first response).
        day, days = self.runway(body.get('window_start') or localday.isoformat(), body.get('window_days', 1))
        if not day <= localday < day + timedelta(days=days):
            raise Error(400, 'slot_outside_window')
        x = datetime.combine(day, clocktime.min, self.zone).astimezone(UTC)
        y = datetime.combine(day + timedelta(days=days), clocktime.min, self.zone).astimezone(UTC)
        if self.conflict(a, b, self.local_busy(a,b) + self.get_busy(x,y)):
            raise Error(409, 'slot_unavailable')
        job = {'id': secrets.token_hex(16), 'start': iso(a), 'end': iso(b), 'email': email,
               'title': title.strip(), 'provider': provider,'duration_minutes':minutes,'expires': int(self.now().timestamp())+300}
        packed = base64.urlsafe_b64encode(json.dumps(job, separators=(',', ':'), ensure_ascii=True).encode()).decode()
        return {**job, 'confirmation_token': packed+'.'+hmac.new(self.secret, packed.encode(), hashlib.sha256).hexdigest(),
                'will_invite': bool(self.notify and self.calendar_for(provider))}

    def calendar_for(self, provider):
        return {'meet': 'google', 'teams': 'microsoft'}.get(provider, self.default_calendar)

    def get_booking(self, job_id):
        with closing(self.conn()) as c:
            row = c.execute('SELECT * FROM bookings WHERE id=?', (job_id,)).fetchone()
        return dict(row) if row is not None else None

    @staticmethod
    def result(job, read=False):
        fields = ['id', 'start', 'end', 'title', 'provider', 'state', 'join_url']
        if read:
            fields += ['email', 'calendar', 'calendar_event_id', 'zoom_meeting_id', 'updated']
        return {k: job[k] for k in fields}

    def book(self, token):
        job = self.decode_token(token)
        old = self.get_booking(job['id'])
        if old:
            return self.result(old)
        a, b = self.slot(job['start'],job.get('duration_minutes'))
        if job['end'] != iso(b) or job['provider'] not in self.choices():
            raise Error(409, 'proposal_changed')
        calendar = self.calendar_for(job['provider'])
        with closing(self.conn()) as c, c:
            c.execute('BEGIN IMMEDIATE')
            old = c.execute('SELECT * FROM bookings WHERE id=?', (job['id'],)).fetchone()
            if old:
                return self.result(old)
            if c.execute("SELECT 1 FROM bookings WHERE start < ? AND end > ? AND state != 'conflict'",
                         (job['end'], job['start'])).fetchone():
                raise Error(409, 'slot_unavailable')
            c.execute('INSERT INTO bookings(id,start,end,title,email,provider,state,calendar,updated) VALUES(?,?,?,?,?,?,?,?,?)',
                      (job['id'], job['start'], job['end'], job['title'],job['email'],job['provider'],'pending',calendar,iso(self.now())))

        def write(state=None, calendar_event_id=None, zoom_meeting_id=None, join_url=None):
            # Known columns only; never log provider response or attendee input.
            with closing(self.conn()) as c, c:
                c.execute('''UPDATE bookings SET state=COALESCE(?,state), calendar_event_id=COALESCE(?,calendar_event_id),
                           zoom_meeting_id=COALESCE(?,zoom_meeting_id), join_url=COALESCE(?,join_url), updated=? WHERE id=?''',
                          (state, calendar_event_id,zoom_meeting_id,join_url,iso(self.now()),job['id']))
                if state == 'confirmed' and self.crm_outbox:
                    c.execute("INSERT OR IGNORE INTO crm_outbox(booking_id,state,changed) VALUES(?,'pending',?)",
                              (job['id'],iso(self.now())))

        # Before an external write, an unavailable calendar can safely release the slot.
        try:
            busy = self.get_busy(a,b,fresh=True)
        except Error:
            write(state='conflict')
            raise
        if self.conflict(a,b,busy):
            write(state='conflict')
            raise Error(409,'slot_unavailable')
        try:
            join = self.zoom.create(job,a,b,write) if job['provider']=='zoom' else None
            if join:
                write(join_url=join)
            if calendar:
                join = self.calendars[calendar].create(job,a,b,join,self.notify,write)
            write(state='confirmed',join_url=join)
        except Exception:
            # An API timeout may mean success. Keep slot, never retry writes blindly.
            write(state='needs_review')
        return self.result(self.get_booking(job['id']))

    def authorized(self, environ, write=False):
        supplied = environ.get('HTTP_AUTHORIZATION', '')
        keys = (self.book_key,) if write else (self.read_key, self.book_key)
        return len(supplied) < 1024 and any(hmac.compare_digest(supplied.encode(), ('Bearer '+k).encode()) for k in keys)

    def dispatch(self, env):
        path, method = env.get('PATH_INFO', '/'), env.get('REQUEST_METHOD','GET')
        args = parse_qs(env.get('QUERY_STRING',''), max_num_fields=10)
        q = lambda k, default=None: args.get(k, [default])[0]
        if method == 'GET':
            if path in ('/', '/app.js', '/style.css'):
                file, typ = {'/':('index.html','text/html'),'/app.js':('app.js','text/javascript'),
                             '/style.css':('style.css','text/css')}[path]
                return 200, typ+'; charset=utf-8', (Path(__file__).parent/'web'/file).read_bytes()
            if path == '/health':
                return 200, 'application/json', {'ok':True}
            if path == '/api/availability':
                return 200, 'application/json', self.availability(q('date'),q('days',7),q('duration'))
            if path == '/api/calendar':
                if not self.authorized(env):
                    raise Error(401,'authorization_required')
                day, days = self.runway(q('date'),q('days',7))
                a = datetime.combine(day,clocktime.min,self.zone)
                b = datetime.combine(day+timedelta(days=days),clocktime.min,self.zone)
                try:
                    pending = {name: self.pool.submit(backend.list_events,a,b) for name,backend in self.calendars.items()}
                    return 200,'application/json',{'calendars':{k:v.result(timeout=10) for k,v in pending.items()}}
                except Exception:
                    raise Error(503,'calendar_unavailable') from None
            if re.fullmatch(r'/api/bookings/[0-9a-f]{32}',path):
                if not self.authorized(env):
                    raise Error(401,'authorization_required')
                row=self.get_booking(path.rsplit('/',1)[1])
                if not row:
                    raise Error(404,'not_found')
                return 200,'application/json',self.result(row,read=True)
        if method == 'POST' and path in ('/api/preview','/api/book'):
            if not self.public_booking and not self.authorized(env,write=True):
                raise Error(401,'authorization_required')
            if env.get('CONTENT_TYPE','').split(';',1)[0].strip() != 'application/json':
                raise Error(415,'json_required')
            try:
                length=int(env.get('CONTENT_LENGTH',''))
                if not 1 <= length <= 8192:
                    raise Error(413,'body_limit')
                body=json.loads(env['wsgi.input'].read(length))
                if not isinstance(body,dict):
                    raise ValueError()
            except (ValueError,TypeError):
                raise Error(400,'invalid_json') from None
            if path == '/api/preview':
                return 200,'application/json',self.preview(body)
            row = self.book(body.get('confirmation_token'))
            return (200 if row['state']=='confirmed' else 409 if row['state']=='conflict' else 202),'application/json',row
        raise Error(404,'not_found')

    def __call__(self, env, start_response):
        try:
            status, content_type, data = self.dispatch(env)
        except Error as err:
            status, content_type, data = err.status,'application/json',{'error':err.code}
        except ValueError:
            status, content_type, data = 400,'application/json',{'error':'invalid_request'}
        except Exception:
            status, content_type, data = 503,'application/json',{'error':'temporarily_unavailable'}
        from http import HTTPStatus
        body = data if isinstance(data,bytes) else json.dumps(data,separators=(',',':')).encode()
        start_response(f'{status} {HTTPStatus(status).phrase}', [('Content-Type',content_type),('Content-Length',str(len(body))),
          ('Cache-Control','no-store'),('X-Content-Type-Options','nosniff'),('Referrer-Policy','no-referrer'),
          ('Content-Security-Policy',"default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")])
        return [body]


def from_env():
    get=os.environ.get
    def setup(names, cls, *extra):
        vals=[get(k) for k in names]
        if not any(vals):
            return None
        if not all(vals):
            raise ValueError('Incomplete provider configuration: '+', '.join(names))
        return cls(*vals,*extra)
    google=setup(('GOOGLE_CLIENT_ID','GOOGLE_CLIENT_SECRET','GOOGLE_REFRESH_TOKEN'),Google,get('GOOGLE_CALENDAR_ID','primary'))
    microsoft=setup(('MICROSOFT_TENANT','MICROSOFT_CLIENT_ID','MICROSOFT_CLIENT_SECRET','MICROSOFT_REFRESH_TOKEN'),Microsoft)
    zoom=setup(('ZOOM_ACCOUNT_ID','ZOOM_CLIENT_ID','ZOOM_CLIENT_SECRET','ZOOM_HOST'),Zoom)
    live=bool(google or microsoft or zoom)
    keys=tuple(get(k) for k in ('TIDE_SECRET','TIDE_READ_KEY','TIDE_BOOK_KEY'))
    required=get('TIDE_REQUIRE_CALENDAR')
    if required and (required not in {'microsoft','google'} or
                     not {'microsoft':microsoft,'google':google}[required] or
                     get('TIDE_DEFAULT_CALENDAR')!=required):
        raise ValueError('Required production calendar is not configured as the default')
    if (live or any(keys)) and not all(keys):
        raise ValueError('Set all three scheduler keys outside demo mode')
    return Scheduler(get('TIDE_DB','scheduler.sqlite3'),zone=get('TIDE_ZONE','America/Los_Angeles'),
        secret=keys[0] or DEMO_SECRET,read_key=keys[1] or DEMO_READ,book_key=keys[2] or DEMO_BOOK,
        calendars={k:v for k,v in {'google':google,'microsoft':microsoft}.items() if v},zoom=zoom,
        default_calendar=get('TIDE_DEFAULT_CALENDAR') or None,
        public_booking=get('TIDE_PUBLIC_BOOKING','0' if live else '1')=='1',
        notify=get('TIDE_SEND_INVITES','0')=='1', open_hour=int(get('TIDE_OPEN_HOUR','9')),
        close_hour=int(get('TIDE_CLOSE_HOUR','17')),duration=int(get('TIDE_DURATION','30')),
        crm_outbox=get('TIDE_CRM_OUTBOX','0')=='1',
        hours=load_hours(get('TIDE_HOURS_FILE')) if get('TIDE_HOURS_FILE') else None,
        durations=tuple(int(x) for x in get('TIDE_DURATIONS').split(',')) if get('TIDE_DURATIONS') else None)


if __name__ == '__main__':
    from socketserver import ThreadingMixIn
    from wsgiref.simple_server import WSGIServer, WSGIRequestHandler,make_server

    class Server(ThreadingMixIn,WSGIServer):
        daemon_threads=True

    class Quiet(WSGIRequestHandler):
        def log_message(self,*args):
            pass

    app=from_env()
    port=int(os.environ.get('PORT','8080'))
    with make_server('127.0.0.1',port,app,server_class=Server,handler_class=Quiet) as server:
        print(f'Tide Scheduler: http://127.0.0.1:{port}',flush=True)
        server.serve_forever()
