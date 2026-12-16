"""Strict, local availability policy; these settings are never returned to guests."""
from datetime import date, time
import json
from pathlib import Path
import re

DAYS = ('mon','tue','wed','thu','fri','sat','sun')


def load_hours(path):
    with Path(path).expanduser().open('rb') as f:
        raw = f.read(65_537)
    if len(raw) > 65_536:
        raise ValueError('Availability policy exceeds 64 KiB')
    def unique(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise ValueError('Duplicate availability key')
            out[k] = v
        return out
    return Hours(json.loads(raw, object_pairs_hook=unique))


class Hours:
    def __init__(self, obj):
        if (not isinstance(obj, dict) or 'weekly' not in obj or
                not set(obj) <= {'weekly','overrides','notice_minutes','horizon_days','step_minutes'}):
            raise ValueError('Invalid availability policy keys')
        weekly, overrides = obj['weekly'], obj.get('overrides', {})
        if not isinstance(weekly, dict) or not isinstance(overrides, dict) or not set(weekly) <= set(DAYS):
            raise ValueError('Invalid weekly hours or date overrides')
        self.weekly = {k:self.windows(v) for k,v in weekly.items()}
        self.overrides = {}
        for k, v in overrides.items():
            d = date.fromisoformat(k)
            if d.isoformat() != k:
                raise ValueError('Use ISO dates for overrides')
            self.overrides[d] = self.windows(v)
        def value(key, default, low, high):
            n = obj.get(key, default)
            if n is not None and (type(n) is not int or not low <= n <= high):
                raise ValueError('Invalid ' + key)
            if n is None and default is not None:
                raise ValueError('Invalid ' + key)
            return n
        self.notice = value('notice_minutes',5,0,129600)
        self.horizon = value('horizon_days',90,1,366)
        self.step = value('step_minutes',None,5,120)

    @staticmethod
    def windows(windows):
        if not isinstance(windows,list) or len(windows)>24:
            raise ValueError('Invalid availability intervals')
        out=[]
        for w in windows:
            if (not isinstance(w,list) or len(w)!=2 or any(
                    not isinstance(t,str) or not re.fullmatch(r'[0-2]\d:[0-5]\d', t) for t in w)):
                raise ValueError('Use local HH:MM start and end times')
            a,b=map(time.fromisoformat,w)
            if a>=b or (out and a<out[-1][1]):
                raise ValueError('Availability intervals must be sorted, non-overlapping and same-day')
            out.append((a,b))
        return tuple(out)

    def intervals(self, day):
        return self.overrides.get(day,self.weekly.get(DAYS[day.weekday()],()))
