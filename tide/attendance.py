"""Stage an owner-approved local meeting-prep job; never join or open meeting URLs."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

from .providers import instant, iso

BOOKING_ID = re.compile(r'[0-9a-f]{32}\Z')


def prep(db, outbox, booking, *, owner_approved=False, now=None):
    """Reads only the booking's scheduling fields, never attendee data or join links."""
    if not owner_approved or not BOOKING_ID.fullmatch(booking):
        raise ValueError('Provide an exact booking ID and explicit owner approval')
    now = datetime.now(timezone.utc) if now is None else now
    uri = Path(db).expanduser().resolve(strict=True).as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as db_conn:
        row = db_conn.execute('''SELECT id,start,end,provider,calendar_event_id
                                FROM bookings WHERE id=? AND state='confirmed' ''',(booking,)).fetchone()
    if not row or not row[4] or row[3] not in ('zoom','meet','teams'):
        raise ValueError('Booking has no confirmed provider calendar event')
    start, end = map(instant,row[1:3])
    if end <= start or start <= now:
        raise ValueError('Only upcoming meetings are eligible')
    d = Path(outbox).expanduser()
    d.mkdir(exist_ok=True,mode=0o700)
    if d.is_symlink() or not d.is_dir() or d.stat().st_mode & 0o077 or d.stat().st_uid != os.getuid():
        raise ValueError('Use an owner-only local outbox')
    filename = d / ('prep-' + booking + '.json')
    payload = json.dumps({'schema':1,'id':'prep-'+booking,'booking_id':booking,'run_at':iso(start),
                          'expires_at':iso(end),'provider':row[3],'action':'prepare_only',
                          'join':False,'record':False,'speak':False},
                         sort_keys=True, separators=(',',':')).encode()+b'\n'
    with tempfile.NamedTemporaryFile(dir=d, delete=False) as fd:
        temp = Path(fd.name)
        fd.write(payload)
        fd.flush()
        os.fsync(fd.fileno())
    try:
        try:
            os.link(temp,filename)
        except FileExistsError:
            if filename.is_symlink() or not filename.is_file() or filename.stat().st_size != len(payload):
                return 'needs_review'
            return 'already_staged' if filename.read_bytes()==payload else 'needs_review'
        return 'staged'
    finally:
        temp.unlink()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',required=True)
    p.add_argument('--outbox',required=True)
    p.add_argument('--booking',required=True)
    p.add_argument('--owner-approved',action='store_true')
    a=p.parse_args()
    try:
        state=prep(a.db,a.outbox,a.booking,owner_approved=a.owner_approved)
    except (ValueError,OSError,sqlite3.Error):
        p.exit(2,'Meeting prep was not staged; check approval, confirmed booking and private outbox.\n')
    print(state)


if __name__=='__main__':
    main()
