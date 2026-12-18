"""Evidence-backed episodic memory. No framework or model dependencies.

GraphStore owns all writes. Raw inbound events, derived memories and immutable
revisions are separate; the chat history is never used as proof of user speech.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import re
import sqlite3
import time
import uuid
from difflib import SequenceMatcher
from datetime import datetime, timezone, timedelta
try:
    from .private_memories import PrivateMemoryMixin, date_for_words, explicit_plan
except ImportError:
    from private_memories import PrivateMemoryMixin, date_for_words, explicit_plan

KINDS = {'experience', 'plan', 'fact', 'preference'}
STATES = {'unknown', 'planned', 'ongoing', 'completed', 'cancelled'}
STATE_LABELS = {'unknown': '状态未确认', 'requested':'用户提出的请求，尚未确认', 'planned': '计划中', 'ongoing': '进行中',
                'completed': '已完成', 'cancelled': '已取消'}


def migrate_memory(conn):
    schema = '''
    CREATE TABLE IF NOT EXISTS memory_events (
      id INTEGER PRIMARY KEY AUTOINCREMENT, umo TEXT NOT NULL,
      sender TEXT NOT NULL, scope TEXT NOT NULL, message_id TEXT NOT NULL,
      text TEXT NOT NULL, occurred REAL NOT NULL, received REAL NOT NULL,
      reply_to TEXT NOT NULL DEFAULT '', UNIQUE(umo, sender, message_id));
    CREATE INDEX IF NOT EXISTS idx_memory_stream ON memory_events(umo,sender,id);
    CREATE TABLE IF NOT EXISTS episode_sources (
      episode_id INTEGER NOT NULL, event_id INTEGER NOT NULL, quote TEXT NOT NULL,
      PRIMARY KEY(episode_id,event_id,quote));
    CREATE TABLE IF NOT EXISTS episode_versions (
      episode_id INTEGER NOT NULL, revision INTEGER NOT NULL,
      snapshot TEXT NOT NULL, reason TEXT NOT NULL, actor TEXT NOT NULL,
      created REAL NOT NULL, PRIMARY KEY(episode_id,revision));
    CREATE TABLE IF NOT EXISTS private_memory_blocks (
      person TEXT NOT NULL, umo TEXT NOT NULL, kind TEXT NOT NULL, digest TEXT NOT NULL,
      PRIMARY KEY(person,umo,kind,digest));
    '''
    for statement in schema.split(';'):
        if statement.strip():
            conn.execute(statement)
    cols = {r[1] for r in conn.execute('PRAGMA table_info(episodes)')}
    for name, ddl in (
        ('owner_qq', "TEXT NOT NULL DEFAULT ''"),
        ('kind', "TEXT NOT NULL DEFAULT 'experience'"),
        ('event_state', "TEXT NOT NULL DEFAULT 'unknown'"),
        ('event_time', "TEXT NOT NULL DEFAULT ''"),
        ('valid_from', 'REAL'), ('valid_to', 'REAL'),
        ('provenance', "TEXT NOT NULL DEFAULT 'legacy_unverified'"),
        ('revision', 'INTEGER NOT NULL DEFAULT 1'),
        ('plan_kind', "TEXT NOT NULL DEFAULT ''"),
        ('due_date', "TEXT NOT NULL DEFAULT ''"),
    ):
        if name not in cols:
            conn.execute(f'ALTER TABLE episodes ADD COLUMN {name} {ddl}')
    if "retired" not in {r[1] for r in conn.execute("PRAGMA table_info(memory_events)")}:
        conn.execute("ALTER TABLE memory_events ADD COLUMN retired INTEGER NOT NULL DEFAULT 0")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_private_plans ON episodes(owner_qq,scope,status,event_state,due_date)")
    # Snapshot existing records without inventing a source or a date of truth.
    for row in conn.execute('SELECT * FROM episodes WHERE id NOT IN '
                            '(SELECT episode_id FROM episode_versions)'):
        conn.execute('INSERT INTO episode_versions VALUES(?,?,?,?,?,?)',
                     (row['id'], row['revision'], json.dumps(dict(row), ensure_ascii=False),
                      'legacy_import', '', time.time()))


def episode_reference(ep):
    text = str(ep.get('summary') or '')
    provenance = ep.get('provenance', 'legacy_unverified')
    label = ('历史记录，原话未核验' if provenance == 'legacy_unverified'
             else '主人修订' if provenance == 'manual' else '本人修订' if provenance == 'self_edit'
             else '用户原话有据')
    state = ep.get('event_state', 'unknown')
    parts = [label]
    if state != 'unknown':
        parts.append(STATE_LABELS.get(state, STATE_LABELS['unknown']))
    if ep.get('event_time'):
        parts.append('事件时间：' + str(ep['event_time']))
    if ep.get('due_date'):
        parts.append('对应日期：' + str(ep['due_date']))
    if ep.get('last_verified'):
        stamp = datetime.fromtimestamp(float(ep['last_verified']), timezone(timedelta(hours=8)))
        parts.append('记录时点：' + stamp.strftime('%Y-%m-%d'))
    parts.append('过去记录不代表当前状态或行动授权')
    return text + '（' + '；'.join(parts) + '）'


class EpisodeMemoryMixin(PrivateMemoryMixin):
    @contextmanager
    def _memory_conn(self):
        conn = self._conn()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def record_memory_event(self, umo, sender, text, message_id='', scope='private',
                            occurred=None, reply_to=''):
        """Return (event id, inserted). Caller supplies real pre-merge user text."""
        if not self.enabled or not umo or not sender or not str(text).strip():
            return 0, False
        now = time.time()
        try:
            occurred = float(occurred or now)
            if not 0 < occurred <= now + 300:
                occurred = now
        except (TypeError, ValueError):
            occurred = now
        # Missing upstream ids must not collapse repeated identical utterances.
        mid = str(message_id or 'local:' + uuid.uuid4().hex)
        with self._memory_conn() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                if self._blocked_memory(conn, str(sender), umo, 'mid', mid) or (
                    not message_id and self._blocked_memory(conn,str(sender),umo,'input',str(text).strip()[:8000])):
                    old = conn.execute("SELECT id FROM memory_events WHERE umo=? AND sender=? AND message_id=?",
                                       (umo,str(sender),mid)).fetchone()
                    return (old[0] if old else 0), False
                cur = conn.execute('INSERT OR IGNORE INTO memory_events '
                    '(umo,sender,scope,message_id,text,occurred,received,reply_to) '
                    'VALUES(?,?,?,?,?,?,?,?)',
                    (str(umo), str(sender), scope, mid, str(text).strip()[:8000],
                     occurred, now, str(reply_to)))
                row = conn.execute('SELECT id FROM memory_events WHERE '
                    'umo=? AND sender=? AND message_id=?', (umo, str(sender), mid)).fetchone()
                if cur.rowcount and row[0] % 100 == 0:
                    # Bound unreferenced raw text; evidence used by a memory stays.
                    conn.execute('DELETE FROM memory_events WHERE umo=? AND sender=? AND retired=0 '
                        'AND id NOT IN (SELECT event_id FROM episode_sources) '
                        'AND id NOT IN (SELECT event_id FROM profile_claims WHERE event_id IS NOT NULL) '
                        'AND id NOT IN (SELECT event_id FROM relation_event_claims) '
                        'AND id NOT IN (SELECT id FROM memory_events WHERE umo=? AND sender=? '
                        'ORDER BY id DESC LIMIT 500)', (umo,str(sender),umo,str(sender)))
                return int(row[0]), bool(cur.rowcount)
            except sqlite3.Error as exc:
                self._fail(exc)
                return 0, False

    def memory_window(self, umo, sender, limit=50):
        if not self.enabled:
            return []
        with self._memory_conn() as conn:
            return [dict(r) for r in reversed(conn.execute(
                'SELECT * FROM memory_events WHERE umo=? AND sender=? AND retired=0 '
                'ORDER BY id DESC LIMIT ?', (umo, str(sender), max(1, int(limit)))).fetchall())]

    def _episode_version(self, conn, eid, reason, actor):
        row = conn.execute('SELECT * FROM episodes WHERE id=?', (eid,)).fetchone()
        conn.execute('INSERT INTO episode_versions VALUES(?,?,?,?,?,?)',
                     (eid, row['revision'], json.dumps(dict(row), ensure_ascii=False),
                      reason, str(actor), time.time()))
        invalidator=getattr(self,'_invalidate_profile_episode',None)
        if callable(invalidator):invalidator(conn,eid,reason)

    def reschedule_private_plan(self, umo, sender, event_id, *, peers=()):
        """Only revise a uniquely identified private plan using explicit user text."""
        if not self.enabled or not event_id:
            return False
        with self._memory_conn() as conn:
            conn.execute('BEGIN IMMEDIATE')
            event = conn.execute(
                "SELECT * FROM memory_events WHERE id=? AND sender=? AND umo=? AND scope='private' AND retired=0",
                (event_id, str(sender), umo)).fetchone()
            if not event:
                return False
            text = event["text"].strip()
            match = re.fullmatch(
                r"(?:我(?:们)?(?:把)?)?([^，。！？；、,;!?]{4,32}?)(?:已经|现在|临时)?"
                r"(?:改到|挪到|延期到|推迟到)((?:下下?|这|本)?(?:周|星期)[一二三四五六日天]|"
                r"明天|后天|(?:\d{1,2}月)?\d{1,2}[日号])(?:了|啦)?"
                r"(?:[，,]\s*(?:周|星期)[一二三四五六日天]就?不去了)?[。！!]?", text)
            if not match or re.search(r'假如|如果|他说|她说|听说|能否|能不能|是否|要不|不|没|别|想|希望|再考虑|[“「『"：:]', match[1]):
                return False
            anchor = match[1].strip()
            if len(anchor) < 4 or not re.search(r'[\u4e00-\u9fffA-Za-z]{4}', anchor):
                return False
            rows = conn.execute(
                "SELECT e.* FROM episodes e WHERE e.owner_qq=? AND e.scope='private' "
                "AND e.status='active' AND e.event_state IN ('planned','requested') AND e.provenance IN ('user_quote','self_edit') "
                "AND (e.valid_to IS NULL OR e.valid_to>?) AND instr(e.summary,?)>0",
                (str(sender), time.time(), anchor)).fetchall()
            matches = [row for row in rows if row["umo"] == umo or any(
                row["umo"] == peer or (peer.endswith("!") and row["umo"].startswith(peer)) for peer in peers)]
            if len(matches) != 1:
                return False
            old = matches[0]
            eid = old["id"]
            if conn.execute("SELECT 1 FROM episode_sources WHERE episode_id=? AND event_id>=?",
                            (eid, event_id)).fetchone() or (old["last_verified"] or 0) > event["occurred"]:
                return False
            conn.execute("UPDATE episodes SET summary=?,detail='',event_time=?,due_date=?,last_verified=?, "
                         "revision=revision+1 WHERE id=?", (anchor + "改到" + match[2], match[2],
                         date_for_words(match[2],event["occurred"]),event["occurred"], eid))
            self._link_episode_event(conn, eid, event, text, "explicit_reschedule")
            return True

    def _link_episode_event(self, conn, eid, event, quote, reason):
        conn.execute('INSERT INTO episode_sources VALUES(?,?,?)', (eid,event['id'],quote))
        ids = [r[0] for r in conn.execute('SELECT DISTINCT ev.message_id '
            'FROM episode_sources s JOIN memory_events ev ON ev.id=s.event_id '
            'WHERE s.episode_id=? ORDER BY ev.id', (eid,))]
        conn.execute('UPDATE episodes SET source_msg_ids=?,valid_from=COALESCE(valid_from,?) WHERE id=?',
                     (json.dumps(ids),event['occurred'],eid))
        conn.execute('INSERT INTO episode_evidence(episode_id,quote,umo,created) VALUES(?,?,?,?)',
                     (eid,quote,event['umo'],event['occurred']))
        self._episode_version(conn,eid,reason,event['sender'])

    def episode_candidates(self, umo, sender):
        with self._memory_conn() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM episodes WHERE umo=? AND owner_qq=? AND status='active' "
                'ORDER BY id DESC LIMIT 15', (umo, str(sender)))]

    def commit_episode_batch(self, umo, sender, nick, items, window, candidates):
        """Ground against stored events, not model-supplied metadata; commit atomically.

        A follow-up may change an episode only through an actual reply to its
        source, or an explicit event-number reference. Revision checks reject a
        stale model result after a concurrent human correction.
        """
        if not self.enabled or not window:
            return 0
        allowed = {r['id'] for r in window}
        bases = {r['id']: r['revision'] for r in candidates}
        self.touch_person(sender, nick)
        changed = 0
        with self._memory_conn() as conn:
            conn.execute('BEGIN IMMEDIATE')
            for item in items[:3]:
                quote = str(item.get('quote') or '').strip()[:80]
                matches = [r for r in window if quote and quote in r['text']]
                if not matches:
                    continue
                # With an explicit reference, it must identify that exact event.
                ref = item.get('source_event_id')
                if ref is not None:
                    matches = [r for r in matches if str(r['id']) == str(ref)]
                if len(matches) != 1:
                    continue
                event = conn.execute('SELECT * FROM memory_events WHERE id=? AND retired=0',
                                     (matches[0]['id'],)).fetchone()
                if (not event or event['id'] not in allowed or event['umo'] != umo
                        or event['sender'] != str(sender) or quote not in event['text']):
                    continue
                # Corrections and schedule changes are not new events. They are handled
                # by the deterministic path, or by a reply referring to an existing plan.
                if re.search(r'你记错|你搞错|没这回事|没有这回事|我没说过', event['text']):
                    continue
                if not item.get('episode_id') and re.search(r'改到|挪到|延期到|推迟到', event['text']):
                    continue
                summary = str(item.get('summary') or '').strip()[:60]
                if len(summary) < 4:
                    continue
                target = item.get('episode_id')
                if target:
                    try:
                        target = int(target)
                    except (ValueError, TypeError):
                        continue
                    old = conn.execute('SELECT * FROM episodes WHERE id=?', (target,)).fetchone()
                    if (not old or old['owner_qq'] != str(sender) or old['umo'] != umo
                            or old['status'] != 'active' or bases.get(target) != old['revision']):
                        continue
                    sources = conn.execute('SELECT ev.message_id FROM episode_sources s '
                        'JOIN memory_events ev ON ev.id=s.event_id WHERE s.episode_id=?',
                        (target,)).fetchall()
                    explicit = bool(re.search(r'(?:事件\s*|#)' + str(target) + r'(?!\d)', event['text']))
                    replied = event['reply_to'] and any(r[0] == event['reply_to'] for r in sources)
                    if not (explicit or replied):
                        continue
                    if (conn.execute('SELECT 1 FROM episode_sources WHERE episode_id=? '
                                    'AND event_id>=?', (target,event['id'])).fetchone()
                            or (old['last_verified'] or 0) > event['occurred']):
                        continue
                    kind = item.get('kind') if item.get('kind') in KINDS else old['kind']
                    state = item.get('event_state') if item.get('event_state') in STATES else old['event_state']
                    if old['plan_kind']=='request' and state not in ('unknown','requested','cancelled'):
                        # A user's request alone is not evidence the assistant accepted or performed it.
                        continue
                    if state in ('completed','cancelled') and state!=old['event_state']:
                        heard = event['text']
                        if re.search(r'[？?「“"]|如果|要是|希望|可能|他说|她说|听说|据说|还没|没有|是不是|吗[。！!]?$',heard):
                            continue
                        cue = r'完了|完成|已交|交了|交完|结束|搞定|办妥|做完|考完|看完|到了' if state=='completed' else r'取消|不去了|不做了|作废|放弃'
                        if not re.search(cue,heard):
                            continue
                    event_time = str(item.get('event_time') or '')[:60]
                    event_time = event_time if event_time and event_time in event['text'] else old['event_time']
                    # A terminal event cannot silently become a plan again.
                    if old['event_state'] in ('completed','cancelled') and state not in (old['event_state'], 'unknown'):
                        continue
                    if state == 'unknown':
                        state = old['event_state']
                    due = date_for_words(event_time,event['occurred']) if event_time!=old['event_time'] else old['due_date']
                    conn.execute('UPDATE episodes SET summary=?,detail=?,kind=?,event_state=?, '
                        'event_time=?,due_date=?,last_verified=?,revision=revision+1 WHERE id=?',
                        (summary, str(item.get('detail') or '')[:160], kind, state, event_time,
                         due,event['occurred'], target))
                    eid = target
                    reason = 'explicit_followup'
                else:
                    plan = explicit_plan(event["text"]) if event["scope"]=="private" else None
                    plan_kind, due = "", ""
                    kind = item.get('kind') if item.get('kind') in KINDS else 'experience'
                    state = item.get('event_state') if item.get('event_state') in STATES else 'unknown'
                    event_time = str(item.get('event_time') or '')[:60]
                    if event_time not in event['text']:
                        event_time = ''
                    detail = str(item.get('detail') or '')[:160]
                    if plan:
                        plan_kind,event_time,summary = plan
                        state = "requested" if plan_kind=="request" else "planned"
                        kind,detail = "plan",""
                        due = date_for_words(event_time,event['occurred'])
                    elif kind=="plan" or state=="planned" or re.search(r"答应|承诺|约好|约定|保证会",summary):
                        # Retain literal speech as a statement, never a promised action.
                        summary,detail,kind,state,event_time = quote,"","experience","unknown",""
                    # The same evidence cannot resurrect an archived/retracted memory,
                    # even if a later model paraphrases its summary differently.
                    prior = conn.execute('SELECT s.quote,e.summary,e.status,e.revision FROM episode_sources s '
                        'JOIN episodes e ON e.id=s.episode_id WHERE s.event_id=? AND e.owner_qq=?',
                        (event['id'],str(sender))).fetchall()
                    if any(row['quote'] == quote or row['summary'] == summary or row['status'] != 'active'
                           or row['revision'] > 1 or
                           (SequenceMatcher(None, row['summary'], summary).ratio() >= 0.75 and
                            SequenceMatcher(None, row['quote'], quote).find_longest_match().size >=
                            max(3, min(len(row['quote']), len(quote)) * 0.6)) for row in prior):
                        continue
                    pid = conn.execute('SELECT id FROM persons WHERE qq=?', (str(sender),)).fetchone()[0]
                    cur = conn.execute('INSERT INTO episodes '
                        '(summary,detail,umo,scope,visibility,participants,status,confidence,source_msg_ids,'
                        'created,last_verified,owner_qq,kind,event_state,event_time,provenance,plan_kind,due_date) '
                        "VALUES(?,?,?,?,?,'[]','active',?,?,?,?,?,?,?,?, 'user_quote',?,?)",
                        (summary,detail,umo,event['scope'],'private',
                         max(1,min(5,int(item.get('confidence',3)))),json.dumps([event['message_id']]),
                         time.time(),event['occurred'],str(sender),kind,state,event_time,plan_kind,due))
                    eid = cur.lastrowid
                    conn.execute('INSERT INTO episode_persons VALUES(?,?,?)', (eid,pid,'speaker'))
                    reason = 'grounded_extract'
                # Link only already-resolved names literally present in the real
                # evidence message. Model output never creates/binds identities.
                for name in (item.get('participants') or [])[:5]:
                    if not isinstance(name,str) or not name or name not in event['text']:
                        continue
                    person = conn.execute('SELECT person_id FROM person_names WHERE name=?', (name,)).fetchone()
                    if person:
                        conn.execute('INSERT OR IGNORE INTO episode_persons VALUES(?,?,?)',
                                     (eid,person[0],'participant'))
                self._link_episode_event(conn, eid, event, quote, reason)
                changed += 1
            # No chat/LLM side effects before the transaction has committed.
        return changed

    def episode_audit(self, eid, viewer):
        if not self.enabled or str(viewer) != self.owner_qq:
            return None
        with self._memory_conn() as conn:
            row = conn.execute('SELECT * FROM episodes WHERE id=?', (eid,)).fetchone()
            if not row:
                return None
            out = dict(row)
            out['sources'] = [dict(r) for r in conn.execute(
                'SELECT s.quote,ev.* FROM episode_sources s JOIN memory_events ev ON ev.id=s.event_id '
                'WHERE s.episode_id=? ORDER BY ev.id', (eid,))]
            out['versions'] = [dict(r) for r in conn.execute(
                'SELECT * FROM episode_versions WHERE episode_id=? ORDER BY revision', (eid,))]
            return out

    def set_episode_state(self, eid, state, viewer):
        if not self.enabled or str(viewer) != self.owner_qq or state not in STATES:
            return False
        with self._memory_conn() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT * FROM episodes WHERE id=?', (eid,)).fetchone()
            if not row or row['status'] != 'active' or row['event_state'] == state:
                return False
            conn.execute("UPDATE episodes SET event_state=?,provenance='manual',revision=revision+1 WHERE id=?", (state,eid))
            self._episode_version(conn,eid,'manual_state',viewer)
            return True

    def set_episode_expiry(self, eid, until, viewer):
        """Explicit expiry only; passage of time never implies task completion."""
        if not self.enabled or str(viewer) != self.owner_qq:
            return False
        if until is not None and (not isinstance(until, (int,float)) or until <= 0):
            return False
        with self._memory_conn() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT * FROM episodes WHERE id=?', (eid,)).fetchone()
            if not row or row['status'] != 'active':
                return False
            conn.execute('UPDATE episodes SET valid_to=?,revision=revision+1 WHERE id=?', (until,eid))
            self._episode_version(conn,eid,'manual_expiry',viewer)
            return True

    def correction_warnings(self, umo, viewer, seconds=300):
        if not self.enabled or not viewer:
            return []
        with self._memory_conn() as conn:
            return [r[0] for r in conn.execute(
                "SELECT c.old_text FROM corrections c JOIN episodes e ON e.id=c.target_id "
                "WHERE c.target_type='episode' AND e.umo=? AND c.created>? AND "
                "(e.owner_qq=? OR ?=?) ORDER BY c.id DESC LIMIT 2",
                (umo,time.time()-seconds,str(viewer),str(viewer),self.owner_qq))]

    def _forget_episode_memory(self, conn, qq=None):
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='memory_jobs'").fetchone():
            if qq is None:conn.execute('DELETE FROM memory_jobs')
            else:
                for job in conn.execute('SELECT key,payload FROM memory_jobs').fetchall():
                    if str(json.loads(job['payload']).get('sender'))==str(qq):
                        conn.execute('DELETE FROM memory_jobs WHERE key=?',(job['key'],))
        # 遗忘/清空时一并清掉反复活 block 摘要（person 为明文 QQ；qq=None 表示全清）
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='private_memory_blocks'").fetchone():
            if qq is None:
                conn.execute('DELETE FROM private_memory_blocks')
            else:
                conn.execute('DELETE FROM private_memory_blocks WHERE person=?',(str(qq),))
        if qq is None:
            conn.execute('DELETE FROM relation_event_claims')
            conn.execute('DELETE FROM profile_claims')
            conn.execute('DELETE FROM profile_epochs')
            for table in ('episode_sources','episode_versions','episode_evidence',
                          'episode_persons','episodes','memory_events'):
                conn.execute(f'DELETE FROM {table}')
            conn.execute("DELETE FROM corrections WHERE target_type='episode'")
            return
        ids = [r[0] for r in conn.execute(
            "SELECT id FROM episodes WHERE owner_qq=? OR "
            "(owner_qq='' AND scope='private' AND umo=?)",
            (str(qq), 'napcat:FriendMessage:' + str(qq)))]
        conn.execute('DELETE FROM relation_event_claims WHERE speaker=? OR other_id IN '
                     '(SELECT id FROM persons WHERE qq=?)', (str(qq), str(qq)))
        conn.execute('DELETE FROM profile_claims WHERE owner_qq=?',(str(qq),))
        conn.execute('DELETE FROM profile_epochs WHERE owner_qq=?',(str(qq),))
        for eid in ids:
            for table in ('episode_sources','episode_versions','episode_evidence','episode_persons'):
                conn.execute(f'DELETE FROM {table} WHERE episode_id=?',(eid,))
            conn.execute("DELETE FROM corrections WHERE target_type='episode' AND target_id=?",(eid,))
            conn.execute('DELETE FROM episodes WHERE id=?',(eid,))
        conn.execute('DELETE FROM memory_events WHERE sender=?',(str(qq),))
