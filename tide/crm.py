"""CLNDR CRM worker. Explicit, separate from the web app; confirmed bookings only."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
from urllib.parse import urlsplit, urlencode

from .providers import fetch, iso, instant, ProviderError


def use_sf_cli(alias, expected_instance, runner=subprocess.run):
    # Resolve and pin the CLI identity; never export its bearer token.
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.@+-]{0,179}', alias):
        raise ValueError('Use an explicit Salesforce CLI alias or username')
    try:
        cmd=['sf','org','display','--target-org',alias,'--json']
        process=runner(cmd,capture_output=True,text=True,timeout=25,check=True)
        response=json.loads(process.stdout)
        result=response['result']
        local=urlsplit(result['instanceUrl'])
        intended=urlsplit(expected_instance)
        if response.get('status')!=0 or local.scheme!='https' or intended.scheme!='https' or local.netloc!=intended.netloc or local.path not in ('','/') or local.query or local.fragment:
            raise ValueError()
        username=result['username']
        if not isinstance(username,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.@+\-]{0,179}',username):
            raise ValueError()
        return username
    except (ValueError,TypeError,KeyError,OSError,subprocess.SubprocessError):
        raise ValueError('Salesforce CLI org could not be verified against the intended My Domain') from None


class Salesforce:
    """Upsert exactly one CLNDR booking record using its stable external ID."""
    object_name = 'Tide_Booking__c'
    external_id = 'Tide_Booking_ID__c'

    def __init__(self, instance, token, version):
        u = urlsplit(instance)
        if (u.scheme != 'https' or not u.hostname or u.username or u.password or u.port or
                u.path not in ('', '/') or u.fragment or u.query or
                not u.hostname.endswith('.my.salesforce.com') or
                not re.fullmatch(r'[a-z0-9][a-z0-9.-]*\.my\.salesforce\.com',u.hostname)):
            raise ValueError('Use the exact Salesforce My Domain HTTPS origin')
        if not re.fullmatch(r'\d{2}\.0',version):
            raise ValueError('Use an enabled Salesforce API version, e.g. 66.0')
        if not token or any(c.isspace() for c in token):
            raise ValueError('Set the integration user access token securely')
        self.destination = 'salesforce:' + u.hostname
        self.base = f'https://{u.hostname}/services/data/v{version}/sobjects/{self.object_name}/{self.external_id}/'
        self.headers = {'Authorization':'Bearer '+token}

    @classmethod
    def from_cli(cls, instance, alias, version, runner=subprocess.run):
        adapter=cls(instance,'cli-transport',version)
        adapter.cli_identity=use_sf_cli(alias,instance,runner=runner)
        adapter.cli_origin=instance.rstrip('/')
        adapter.runner=runner
        adapter.headers={}
        return adapter

    def call(self,method,url,data=None):
        if not hasattr(self,'cli_identity'):
            return fetch(method,url,self.headers,data=data) if data is not None else fetch(method,url,self.headers)
        if method not in ('GET','PATCH') or not url.startswith(self.base):
            raise ProviderError('Refusing unrelated CLI request')
        path=url.removeprefix(self.cli_origin)
        cmd=['sf','api','request','rest',path,'--target-org',self.cli_identity,'--method',method,'--json']
        opts=dict(capture_output=True,text=True,timeout=25,check=True)
        if data is not None:
            cmd+=['--header','Content-Type:application/json','--body','-']
            opts['input']=json.dumps(data)
        try:
            proc=self.runner(cmd,**opts)
            result=json.loads(proc.stdout)
            body=result['result']['body']
            code=result['result']['statusCode']
            if result['status']!=0 or code not in ((200,) if method=='GET' else (201,204)):
                raise ValueError()
            if method=='GET' and not isinstance(body,dict):
                raise ValueError()
            return body
        except (ValueError,TypeError,KeyError,OSError,subprocess.SubprocessError):
            raise ProviderError('Salesforce CLI request could not be verified') from None

    def fields(self, booking):
        # Do not send join links, meeting titles, email bodies or calendar IDs.
        return {'Starts_At__c':booking['start'],'Ends_At__c':booking['end'],'Provider__c':booking['provider']}

    def url(self, bid):
        if not re.fullmatch(r'[0-9a-f]{32}',bid):
            raise ValueError('Invalid booking ID')
        return self.base+bid

    def upsert(self, booking):
        expected=self.fields(booking)
        self.call('PATCH',self.url(booking['id']),data=expected)
        return self.verify(booking)

    def verify(self, booking):
        expected=self.fields(booking)
        query=urlencode({'fields':','.join([self.external_id,*expected])})
        remote=self.call('GET',self.url(booking['id'])+'?'+query)
        if remote.get(self.external_id)!=booking['id']:
            raise ProviderError('Salesforce booking identity did not match')
        for field, value in expected.items():
            got=remote.get(field)
            try:
                same=(instant(got)==instant(value)) if field in ('Starts_At__c','Ends_At__c') else got==value
            except (TypeError,ValueError,AttributeError):
                same=False
            if not same:
                raise ProviderError('Salesforce booking readback did not match')
        return True


def connection(db, read_only=False):
    # Require an existing scheduler DB, never silently create a second one.
    path=Path(db).expanduser().resolve(strict=True).as_uri()
    c=sqlite3.connect(path+('?mode=ro' if read_only else '?mode=rw'),uri=True,timeout=5)
    c.row_factory=sqlite3.Row
    return c


def status(db):
    with closing(connection(db,read_only=True)) as c:
        return dict(Counter(r['state'] for r in c.execute('SELECT state FROM crm_outbox')))


def claim(db, adapter, now):
    with closing(connection(db)) as c,c:
        c.execute('BEGIN IMMEDIATE')
        pinned=c.execute("SELECT destination FROM crm_outbox WHERE destination IS NOT NULL LIMIT 1").fetchone()
        if pinned and pinned['destination']!=adapter.destination:
            raise ValueError('This queue is already bound to a different CRM destination')
        row=c.execute("""SELECT b.id,b.start,b.end,b.provider FROM bookings b JOIN crm_outbox o ON o.booking_id=b.id
                        WHERE o.state='pending' AND b.state='confirmed' ORDER BY o.changed,b.id LIMIT 1""").fetchone()
        if row:
            c.execute("""UPDATE crm_outbox SET state='working', changed=?, destination=?
                         WHERE booking_id=? AND state='pending'""",(iso(now),adapter.destination,row['id']))
            return dict(row)
    return None


def mark(db, bid, old_state, new_state, now):
    with closing(connection(db)) as c,c:
        result=c.execute('UPDATE crm_outbox SET state=?,changed=? WHERE booking_id=? AND state=?',
                  (new_state,iso(now),bid,old_state))
        if result.rowcount!=1:
            raise ValueError('CRM state changed during reconciliation')


def run_worker(db, adapter, limit=10, now=None):
    """One bounded pass. Adapters expose destination, upsert, and verify."""
    if not 1<=limit<=50:
        raise ValueError('Worker limit must be 1–50')
    now=now or datetime.now(timezone.utc)
    counts=Counter()
    for _ in range(limit):
        job=claim(db,adapter,now)
        if job is None:
            break
        try:
            if adapter.upsert(job) is not True:
                raise ProviderError('Missing CRM readback')
            mark(db,job['id'],'working','synced',now)
            counts['synced']+=1
        except Exception:
            # Flows can fire on upsert. Never blindly resend an ambiguous write.
            mark(db,job['id'],'working','needs_review',now)
            counts['needs_review']+=1
            break  # Possible shared auth or transport failure; leave the rest pending.
    return dict(counts)


def reconcile(db, adapter, bid, now=None):
    """Read only at the provider, promote local state only after exact readback."""
    if not re.fullmatch(r'[0-9a-f]{32}',bid):
        raise ValueError('Invalid booking ID')
    with closing(connection(db,read_only=True)) as c:
        row=c.execute("""SELECT b.id,b.start,b.end,b.provider,o.state AS crm_state,o.destination AS crm_destination
                          FROM bookings b JOIN crm_outbox o ON b.id=o.booking_id
                          WHERE b.id=? AND b.state='confirmed'""",(bid,)).fetchone()
    if not row or row['crm_destination']!=adapter.destination or row['crm_state'] not in ('working','needs_review'):
        raise ValueError('No reconcileable booking for this destination')
    if adapter.verify(dict(row)) is not True:
        raise ProviderError('Missing CRM readback')
    mark(db,bid,row['crm_state'],'synced',now or datetime.now(timezone.utc))
    return {'synced':1}


def main():
    a=argparse.ArgumentParser(description=__doc__)
    a.add_argument('action',choices=['status','review','sync','reconcile'])
    a.add_argument('--db',required=True)
    a.add_argument('--limit',type=int,default=10)
    a.add_argument('--booking-id')
    a.add_argument('--sf-org',help='Explicit existing Salesforce CLI alias; never selects a default org')
    p=a.parse_args()
    try:
        if p.action=='status':
            result=status(p.db)
        elif p.action=='review':
            with closing(connection(p.db,read_only=True)) as c:
                result={'review':[dict(row) for row in c.execute(
                    "SELECT booking_id,state,changed FROM crm_outbox WHERE state IN ('working','needs_review') ORDER BY changed LIMIT 100")]}
        else:
            env=os.environ
            host=env.get('TIDE_SF_INSTANCE','')
            version=env.get('TIDE_SF_API_VERSION','66.0')
            sf=(Salesforce.from_cli(host,p.sf_org,version) if p.sf_org else
                Salesforce(host,env.get('TIDE_SF_ACCESS_TOKEN',''),version))
            result=run_worker(p.db,sf,p.limit) if p.action=='sync' else reconcile(p.db,sf,p.booking_id or '')
    except (ValueError,OSError,sqlite3.Error,ProviderError):
        a.exit(2,'CRM action could not be verified. No automatic replay. Check scheduler DB, destination and provider permissions.\n')
    print(json.dumps(result,separators=(',',':')))

if __name__=='__main__':
    main()
