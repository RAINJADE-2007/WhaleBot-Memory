"""Field-level profile claims, with literal evidence and live dependencies."""
from __future__ import annotations
import hashlib
import json
import time

FIELDS = {'outer_identity','outer_summary','outer_style','summary','style','recent','boundaries','rumors'}
LIST_FIELDS = {'outer_style','style','recent','boundaries','rumors'}
CLAIM_SYSTEM = '''整理人物卡条目。输入只有目标用户的真实原话、带编号的有效事件和旧条目。
只抽取明确成立、以后有用的事实/偏好/边界；假设、疑问、玩笑和一次情绪不成为稳定人格。
只输出 JSON {"claims":[{"field":"recent","text":"准备期末考试","source_type":"event","source_id":12,"quote":"周五要参加期末考试","confidence":5}]}。
field 允许 outer_identity/outer_summary/outer_style/summary/style/recent/boundaries/rumors。
每条只含一个可核对的说法，最多8条。source_type 为 event 或 episode，source_id必须照抄输入编号。
quote必须连续原样摘自所选来源。episode来源还必须提供输入的revision。事件状态、时间以输入标记为准。
外层只放公开安全信息（身份/学校专业/中性风格）；健康/情绪/感情/家庭/住址位置/边界/传闻等敏感内容放内层 summary/style/recent/boundaries/rumors，不要放 outer_*，也不要放联系方式、证件、密码、钱款；不从已有卡片本身制造证据。
不确定就不写；没有新信息返回空claims，不编造名字、身份、关系或授权。'''


def migrate_profiles(conn):
    cols={r[1] for r in conn.execute('PRAGMA table_info(profiles)')}
    for name,ddl in [('revision','INTEGER NOT NULL DEFAULT 0'),('suppress_legacy','INTEGER NOT NULL DEFAULT 0')]:
        if name not in cols:conn.execute(f'ALTER TABLE profiles ADD COLUMN {name} {ddl}')
    conn.execute('''CREATE TABLE IF NOT EXISTS profile_claims(
        id INTEGER PRIMARY KEY AUTOINCREMENT, owner_qq TEXT NOT NULL, umo TEXT NOT NULL,
        field TEXT NOT NULL,text TEXT NOT NULL,quote TEXT NOT NULL,confidence INTEGER NOT NULL,
        event_id INTEGER,episode_id INTEGER,episode_revision INTEGER,
        status TEXT NOT NULL DEFAULT 'active',created REAL NOT NULL, fingerprint TEXT NOT NULL,
        UNIQUE(owner_qq,umo,fingerprint))''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_claim_owner ON profile_claims(owner_qq,status)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_claim_episode ON profile_claims(episode_id)')
    conn.execute('CREATE TABLE IF NOT EXISTS profile_epochs(owner_qq TEXT PRIMARY KEY,epoch INTEGER NOT NULL DEFAULT 0,'
                 'cutoff_event INTEGER NOT NULL DEFAULT 0,cutoff_episode INTEGER NOT NULL DEFAULT 0)')
    conn.execute('INSERT OR IGNORE INTO profile_epochs(owner_qq,epoch) '
                 'SELECT p.qq,pr.revision FROM profiles pr JOIN persons p ON p.id=pr.person_id WHERE p.qq IS NOT NULL')
    if 'valid_to' not in {r[1] for r in conn.execute('PRAGMA table_info(profile_claims)')}:
        conn.execute('ALTER TABLE profile_claims ADD COLUMN valid_to REAL')


class ProfileMemoryMixin:
    def _profile_epoch(self,c,qq):
        row=c.execute('SELECT * FROM profile_epochs WHERE owner_qq=?',(str(qq),)).fetchone()
        return dict(row) if row else {'epoch':0,'cutoff_event':0,'cutoff_episode':0}

    def _bump_profile_epoch(self,c,qq):
        c.execute('INSERT INTO profile_epochs(owner_qq,epoch) VALUES(?,1) '
                  'ON CONFLICT(owner_qq) DO UPDATE SET epoch=epoch+1',(str(qq),))

    def profile_revision(self,qq):
        with self._memory_conn() as c:
            return self._profile_epoch(c,qq)['epoch']

    def profile_cutoffs(self,qq):
        with self._memory_conn() as c:return self._profile_epoch(c,qq)

    def _invalidate_profile_episode(self,c,eid,reason):
        if reason in ('grounded_extract','legacy_import','legacy_add'):return
        # Existing summary cards have no trustworthy per-field dependencies.
        # Keep their JSON, but withhold the stale projection after a correction.
        c.execute('UPDATE profiles SET suppress_legacy=1,revision=revision+1 WHERE person_id IN '
                  '(SELECT person_id FROM episode_persons WHERE episode_id=?)',(eid,))
        for row in c.execute('SELECT qq FROM persons WHERE id IN '
            '(SELECT person_id FROM episode_persons WHERE episode_id=?) AND qq IS NOT NULL',(eid,)).fetchall():
            self._bump_profile_epoch(c,row['qq'])
        if reason == "self_forget":
            # The erasure transaction checks each raw quote separately. Disjoint
            # facts in a shared message retain their own original evidence.
            c.execute("DELETE FROM profile_claims WHERE episode_id=?", (eid,))
        else:
            c.execute("UPDATE profile_claims SET status='invalidated' WHERE status='active' AND "
                '(episode_id=? OR event_id IN (SELECT event_id FROM episode_sources WHERE episode_id=?))',(eid,eid))

    def commit_profile_claims(self,qq,nick,umo,items,window,episodes,expected_revision):
        if not self.enabled or not isinstance(items,list):return False
        pid=self.touch_person(qq,nick)
        event_ids={r['id'] for r in window}
        revisions={r['id']:r['revision'] for r in episodes}
        with self._memory_conn() as c:
            c.execute('BEGIN IMMEDIATE')
            epoch=self._profile_epoch(c,qq)
            if epoch['epoch']!=expected_revision:return False
            changed=0
            for item in items[:8]:
                if not isinstance(item,dict):continue
                field=item.get('field');text=str(item.get('text') or '').strip()[:120]
                quote=str(item.get('quote') or '').strip()[:160]
                if field not in FIELDS or len(text)<2 or not quote:continue
                # Match the existing profile visibility/sanitization conventions.
                if field.startswith('outer_'):
                    try:
                        from .profile import _filter_outer
                    except ImportError:
                        from profile import _filter_outer
                    text=_filter_outer(text)
                    if not text:continue
                try:source_id=int(item.get('source_id'))
                except (TypeError,ValueError):continue
                event_id=episode_id=revision=None
                evidence_time=time.time()
                if item.get('source_type')=='event' and source_id in event_ids:
                    if source_id<=epoch['cutoff_event']:continue
                    source=c.execute('SELECT * FROM memory_events WHERE id=? AND retired=0',(source_id,)).fetchone()
                    if not source or source['sender']!=str(qq) or source['umo']!=umo or quote not in source['text']:continue
                    # A corrected event must not leak back through its original raw message.
                    stale=c.execute('SELECT 1 FROM episode_sources s JOIN episodes e ON e.id=s.episode_id '
                        "WHERE s.event_id=? AND (e.status!='active' OR e.revision>1)",(source_id,)).fetchone()
                    if stale:continue
                    event_id=source_id
                    evidence_time=source['occurred']
                elif item.get('source_type')=='episode' and source_id in revisions:
                    if source_id<=epoch['cutoff_episode']:continue
                    source=c.execute('SELECT * FROM episodes WHERE id=?',(source_id,)).fetchone()
                    if (not source or source['owner_qq']!=str(qq) or source['umo']!=umo
                        or source['status']!='active' or source['revision']!=revisions[source_id]
                        or str(item.get('revision'))!=str(source['revision'])
                        or (source['valid_to'] is not None and source['valid_to']<=time.time())
                        or quote not in source['summary']):continue
                    episode_id=source_id;revision=source['revision']
                    evidence_time=source['last_verified'] or source['created']
                else:continue
                try:confidence=max(1,min(5,int(item.get('confidence',3))))
                except (TypeError,ValueError):confidence=3
                digest=hashlib.sha256(json.dumps([field,text,event_id,episode_id,revision,quote],ensure_ascii=False).encode()).hexdigest()
                cur=c.execute('INSERT OR IGNORE INTO profile_claims '
                    '(owner_qq,umo,field,text,quote,confidence,event_id,episode_id,episode_revision,created,fingerprint) '
                    'VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                    (str(qq),umo,field,text,quote,confidence,event_id,episode_id,revision,time.time(),digest))
                if cur.rowcount:
                    until=evidence_time+86400*(7 if field=='rumors' else 14) if field in ('recent','rumors') else None
                    c.execute('UPDATE profile_claims SET valid_to=? WHERE id=?',(until,cur.lastrowid))
                changed+=cur.rowcount
            if changed:
                c.execute("INSERT INTO profiles(person_id,data,updated,revision) VALUES(?,'{}',?,1) "
                    'ON CONFLICT(person_id) DO UPDATE SET updated=excluded.updated,revision=revision+1',(pid,time.time()))
                self._bump_profile_epoch(c,qq)
            return bool(changed)

    def _project_profile(self,qq,data):
        with self._memory_conn() as c:
            row=c.execute('SELECT suppress_legacy,revision FROM profiles pr JOIN persons p ON p.id=pr.person_id WHERE p.qq=?',(str(qq),)).fetchone()
            suppressed=bool(row and row['suppress_legacy'])
            out=({'updated':data.get('updated'), 'pinned':data.get('pinned',False)} if suppressed else dict(data))
            claims=c.execute('SELECT pc.* FROM profile_claims pc LEFT JOIN episodes e ON e.id=pc.episode_id '
                'LEFT JOIN memory_events ev ON ev.id=pc.event_id '
                "WHERE pc.owner_qq=? AND pc.status='active' AND (pc.valid_to IS NULL OR pc.valid_to>?) AND "
                "(pc.event_id IS NULL OR (ev.sender=pc.owner_qq AND ev.umo=pc.umo AND instr(ev.text,pc.quote)>0)) AND "
                "(pc.episode_id IS NULL OR (e.status='active' AND e.revision=pc.episode_revision "
                'AND (e.valid_to IS NULL OR e.valid_to>?))) ORDER BY pc.id DESC',(str(qq),time.time(),time.time())).fetchall()
            groups={}
            for claim in claims:
                entries=groups.setdefault(claim['field'],[])
                if len(entries)<5 and not any(x['text']==claim['text'] for x in entries):
                    entries.append({'text':claim['text'],'confidence':claim['confidence'],'evidence':claim['quote'],
                                    'claim_id':claim['id'],'source':'grounded'})
            for field,items in groups.items():
                out[field]=items if field in LIST_FIELDS else '；'.join(x['text'] for x in items)[:120]
            out['_legacy_fields']=[f for f in FIELDS if not suppressed and data.get(f) and f not in groups]
            out['_profile_revision']=row['revision'] if row else 0
            out['_evidence_state']=('mixed' if out['_legacy_fields'] else 'grounded') if claims else 'needs_review' if suppressed else 'legacy_unverified'
            return out

    def profile_evidence(self,qq,viewer):
        if str(viewer) not in (str(qq),self.owner_qq):return []
        with self._memory_conn() as c:
            out=[dict(r) for r in c.execute('SELECT pc.id,pc.field,pc.text,pc.quote,pc.event_id,pc.episode_id,pc.episode_revision,'
                "CASE WHEN pc.status='active' AND pc.event_id IS NOT NULL AND ev.id IS NULL "
                "THEN 'missing_source' ELSE pc.status END AS status,pc.valid_to "
                'FROM profile_claims pc LEFT JOIN memory_events ev ON ev.id=pc.event_id '
                'WHERE pc.owner_qq=? ORDER BY pc.id DESC LIMIT 30',(str(qq),))]
            for r in out:
                if r['status']=='active' and r['valid_to'] and r['valid_to']<=time.time():r['status']='expired'
            return out
