"""Bounded durable memory jobs; one keyed generation owns each completion."""
from contextlib import contextmanager
from pathlib import Path
import hashlib
import json
import sqlite3
import time
import uuid


class WorkDeferred(Exception):
    """Expected temporary unavailability, not a failed attempt."""


class WorkQueue:
    def __init__(self,path):
        self.path=Path(path)
        with self.connect() as c:
            c.execute('''CREATE TABLE IF NOT EXISTS memory_jobs(
                key TEXT PRIMARY KEY,kind TEXT NOT NULL,payload TEXT NOT NULL,
                generation INTEGER NOT NULL,state TEXT NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,
                due REAL NOT NULL,lease_until REAL NOT NULL DEFAULT 0,token TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '',updated REAL NOT NULL)''')
            c.execute('CREATE INDEX IF NOT EXISTS idx_memory_jobs_due ON memory_jobs(state,due)')

    @contextmanager
    def connect(self):
        c=sqlite3.connect(str(self.path),timeout=5);c.row_factory=sqlite3.Row
        try:
            with c:yield c
        finally:c.close()

    def enqueue(self,kind,payload,now=None):
        if kind not in ('episode','profile','relation'):raise ValueError('unsupported job')
        if not isinstance(payload,dict) or not payload.get('umo') or not payload.get('sender'):raise ValueError('missing job scope')
        now=time.time() if now is None else now
        key=hashlib.sha256(json.dumps([kind,payload['umo'],payload['sender']]).encode()).hexdigest()
        with self.connect() as c:
            c.execute('INSERT INTO memory_jobs(key,kind,payload,generation,state,due,updated) '
                "VALUES(?,?,?,1,'queued',?,?) ON CONFLICT(key) DO UPDATE SET "
                'payload=excluded.payload,generation=generation+1,attempts=0,error=\'\','
                "state=CASE WHEN memory_jobs.state='running' THEN 'running' ELSE 'queued' END,"
                'due=excluded.due,updated=excluded.updated',
                (key,kind,json.dumps(payload,ensure_ascii=False),now,now))
        return key

    def claim(self,now=None,lease=180):
        now=time.time() if now is None else now
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute("SELECT * FROM memory_jobs WHERE (state='queued' AND due<=?) "
                "OR (state='running' AND lease_until<=?) ORDER BY due,key LIMIT 1",(now,now)).fetchone()
            if not row:return None
            token=uuid.uuid4().hex
            c.execute("UPDATE memory_jobs SET state='running',token=?,lease_until=?,updated=? WHERE key=?",
                      (token,now+lease,now,row['key']))
            job=dict(row);job.update(token=token,state='running',payload=json.loads(row['payload']))
            return job

    def settle(self,job,error=None,deferred=False,now=None):
        now=time.time() if now is None else now
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT * FROM memory_jobs WHERE key=?',(job['key'],)).fetchone()
            if not row or row['token']!=job['token'] or row['state']!='running':return False
            if row['generation']!=job['generation']:
                state='queued';attempts=0;due=now;error=''
            elif deferred:
                state='queued';attempts=row['attempts'];due=now+30;error=''
            elif error:
                attempts=row['attempts']+1;state='failed' if attempts>=3 else 'queued'
                due=now+min(60,5*2**(attempts-1))
            else:
                state='done';attempts=row['attempts'];due=now
            c.execute('UPDATE memory_jobs SET state=?,attempts=?,due=?,error=?,token=\'\',lease_until=0,updated=? WHERE key=?',
                      (state,attempts,due,str(error or '')[:80],now,job['key']))
            return True

    def status(self):
        with self.connect() as c:
            return {r['state']:r['n'] for r in c.execute('SELECT state,count(*) n FROM memory_jobs GROUP BY state')}

    def current(self,job):
        with self.connect() as c:
            row=c.execute('SELECT generation,token,state FROM memory_jobs WHERE key=?',(job['key'],)).fetchone()
            return bool(row and row['generation']==job['generation'] and row['token']==job['token'] and row['state']=='running')

    def retry_failed(self):
        with self.connect() as c:
            return c.execute("UPDATE memory_jobs SET state='queued',attempts=0,error='',due=?,generation=generation+1 WHERE state='failed'",(time.time(),)).rowcount

    def forget(self,qq=None):
        with self.connect() as c:
            if qq is None:c.execute('DELETE FROM memory_jobs')
            else:
                for row in c.execute('SELECT key,payload FROM memory_jobs').fetchall():
                    if str(json.loads(row['payload']).get('sender'))==str(qq):
                        c.execute('DELETE FROM memory_jobs WHERE key=?',(row['key'],))
