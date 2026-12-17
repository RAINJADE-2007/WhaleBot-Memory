"""Shared delivery identity and crash-safe local follow-up receipts.

Transport ambiguity is never retried automatically. Ledger reconciliation
repairs local bookkeeping only; it cannot grant permission to send messages.
"""
from contextlib import contextmanager
import hashlib,json,sqlite3,time

class DeliveryLedger:
    def __init__(self,path):
        self.path=str(path)
        with self.connect() as c:
            c.execute('''CREATE TABLE IF NOT EXISTS unified_deliveries(
                id TEXT PRIMARY KEY,scope TEXT NOT NULL,purpose TEXT NOT NULL,payload TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'prepared',created REAL NOT NULL,updated REAL NOT NULL,
                sent_at REAL, effects_done INTEGER NOT NULL DEFAULT 0)''')
            cols={r[1] for r in c.execute('PRAGMA table_info(unified_deliveries)')}
            for name,ddl in [('effects_attempts','INTEGER NOT NULL DEFAULT 0'),('effects_due','REAL NOT NULL DEFAULT 0')]:
                if name not in cols:c.execute(f'ALTER TABLE unified_deliveries ADD COLUMN {name} {ddl}')

    @contextmanager
    def connect(self):
        c=sqlite3.connect(self.path,timeout=5);c.row_factory=sqlite3.Row
        try:
            with c:yield c
        finally:c.close()

    @staticmethod
    def identity(scope,purpose,key):
        return hashlib.sha256(json.dumps([scope,purpose,key],ensure_ascii=False).encode()).hexdigest()

    def get(self,delivery_id):
        with self.connect() as c:
            row=c.execute('SELECT * FROM unified_deliveries WHERE id=?',(delivery_id,)).fetchone()
            if not row:return None
            result=dict(row);result['payload']=json.loads(row['payload']);return result

    def prepare(self,delivery_id,scope,purpose,payload):
        now=time.time()
        with self.connect() as c:
            c.execute('INSERT OR IGNORE INTO unified_deliveries(id,scope,purpose,payload,created,updated) VALUES(?,?,?,?,?,?)',
                      (delivery_id,scope,purpose,json.dumps(payload,ensure_ascii=False),now,now))
        return self.get(delivery_id)

    def begin(self,delivery_id):
        with self.connect() as c:
            return bool(c.execute("UPDATE unified_deliveries SET state='sending',updated=? WHERE id=? AND state IN ('prepared','failed')",
                                  (time.time(),delivery_id)).rowcount)

    def settle(self,delivery_id,state,visible_text=None):
        if state not in ('delivered','uncertain','failed','cancelled'):raise ValueError('invalid receipt')
        now=time.time()
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute("SELECT * FROM unified_deliveries WHERE id=? AND state='sending'",(delivery_id,)).fetchone()
            if not row:return False
            payload=json.loads(row['payload'])
            if visible_text is not None:payload['text']=str(visible_text)
            c.execute('UPDATE unified_deliveries SET state=?,payload=?,sent_at=?,updated=? WHERE id=?',
                      (state,json.dumps(payload,ensure_ascii=False),now if state=='delivered' else None,now,delivery_id))
            return True

    def pending_effects(self):
        with self.connect() as c:
            ids=[r[0] for r in c.execute("SELECT id FROM unified_deliveries WHERE state='delivered' AND effects_done=0 AND effects_attempts<3 AND effects_due<=? ORDER BY sent_at LIMIT 20",(time.time(),))]
        return [self.get(i) for i in ids]

    def finish_effects(self,delivery_id):
        with self.connect() as c:
            c.execute("UPDATE unified_deliveries SET effects_done=1 WHERE id=? AND state='delivered'",(delivery_id,))

    def effect_failed(self,delivery_id):
        with self.connect() as c:
            c.execute('UPDATE unified_deliveries SET effects_attempts=effects_attempts+1,effects_due=? WHERE id=?',
                      (time.time()+30,delivery_id))

    def retry_effects(self):
        with self.connect() as c:
            return c.execute("UPDATE unified_deliveries SET effects_attempts=0,effects_due=0 "
                "WHERE state='delivered' AND effects_done=0 AND effects_attempts>=3").rowcount

    def withheld(self,delivery_id):
        row=self.get(delivery_id)
        return bool(row and row['state'] in ('sending','uncertain','delivered','cancelled'))

    def contact_paused(self, scope, purpose, threshold=3):
        """Leave ambiguous sends untouched. Resume only after a verified resolution."""
        with self.connect() as c:
            rows = c.execute(
                "SELECT state FROM unified_deliveries WHERE scope=? AND purpose=? "
                "AND state IN ('sending','uncertain','delivered','failed') "
                "ORDER BY created DESC, rowid DESC LIMIT ?",
                (scope, purpose, threshold)).fetchall()
        return len(rows) == threshold and all(r[0] != "delivered" for r in rows)

    def status(self):
        with self.connect() as c:
            status={r[0]:r[1] for r in c.execute('SELECT state,count(*) FROM unified_deliveries GROUP BY state')}
            status['bookkeeping_failed']=c.execute('SELECT count(*) FROM unified_deliveries WHERE effects_done=0 AND effects_attempts>=3').fetchone()[0]
            return status
