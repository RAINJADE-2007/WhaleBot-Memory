"""Private self-service memory views. Identity and paired scopes come from the transport."""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import date, datetime, timedelta, timezone


SHANGHAI = timezone(timedelta(hours=8))
WHEN = (r"(?:\d{4}-\d{2}-\d{2}|(?:\d{4}年)?\d{1,2}月\d{1,2}[日号]|"
        r"(?:下下|本|这|下)?(?:周|星期)[一二三四五六日天]|今天|明天|后天|大后天|下次)"
        r"(?:早上|上午|中午|下午|晚上|晚)?(?:(?:\d{1,2}|[一二两三四五六七八九十]{1,3})(?:[:：]\d{2}|点(?:半|\d{1,2}分)?))?")
TIME_RE = re.compile(WHEN)
ACTION = r"(?:去|做|交|买|还|复习|学习|考|参加|完成|读|看|写|准备|提交|练习|练|打|上课|开会|见|带|取|接|送|陪|整理|讨论|报名|跑|游泳|运动|出发|回|教|帮)"
ACTION_RE = re.compile(ACTION)
UNCERTAIN = re.compile(r'[？?「」“”『』"<>]|如果|要是|假[设如装]|希望|也许|大概|不一定|没答应|不再|不想|不打算|可能|听说|据说|别人说|他说|她说|再考虑|能否|要不要|能不能|取消|改到|挪到|延期到|推迟到|已经|本来|原本')


def date_for_words(words, occurred):
    """A date anchor, not a scheduler. Leave ambiguous times undated."""
    value = str(words or "")
    if not TIME_RE.fullmatch(value):
        return ""
    base = datetime.fromtimestamp(occurred, SHANGHAI).date()
    iso = re.match(r"\d{4}-\d{2}-\d{2}", value)
    md = re.match(r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})[日号]", value)
    week = re.match(r"(下下|本|这|下)?(?:周|星期)([一二三四五六日天])", value)
    try:
        if iso:
            return date.fromisoformat(iso[0]).isoformat()
        if md:
            day = date(int(md[1] or base.year), int(md[2]), int(md[3]))
            return day.isoformat() if md[1] or day >= base else ""
        if week:
            weekday = "一二三四五六日".index(week[2].replace("天", "日"))
            days = weekday - base.weekday()
            days += {"下": 7, "下下": 14}.get(week[1], 0)
            if days < 0 and not week[1]:
                days += 7
            return (base + timedelta(days=days)).isoformat()
        for term, days in (("今天",0), ("明天",1), ("后天",2), ("大后天",3)):
            if value.startswith(term):
                return (base + timedelta(days=days)).isoformat()
    except ValueError:
        pass
    return ""


def explicit_plan(text):
    """Recognise one affirmative utterance. A request is never an accepted promise."""
    text = text.strip().rstrip("。！!").strip()
    text = re.sub(r"[，,]\s*(?:别跟群里说|不要在群里说|只在私聊说)$", "", text)
    text = re.sub(r"^(我(?:答应你?|承诺|保证)|我们(?:约好|约定))[，,]\s*",r"\1",text)
    if (not 4 <= len(text) <= 100 or UNCERTAIN.search(text)
            or re.search(r"[。，,；;\n]|[吗么嘛呢]$|不(?:去|来|做|交|了|是|会|想|能)|没(?:去|做|交|有)|"
                         r"(?:去|做|交|买|来|回|还)不(?:去|做|交|买|来|回|还|了)|的(?:人|那个人)?是", text)):
        return None
    times = list(TIME_RE.finditer(text))
    if len(times) > 1:
        return None
    when = times[0][0] if times else ""
    if (not when or when.startswith("今天")) and text.endswith(("了", "过")):
        return None
    core = (text[:times[0].start()] + text[times[0].end():]) if times else text
    # Removing a time in the middle of a noun can change its meaning.
    if times and times[0].start() and not re.fullmatch(
            r"(?:我(?:们)?(?:约好|约定|打算|计划|准备|答应你?|承诺|保证|决定|会|要)?|(?:请你?|记得)?(?:提醒我|陪我|帮我)|请你?|记得|我想请你)", text[:times[0].start()]):
        return None
    patterns = (
        ("request", r"(?:请(?:你)?|你(?:记得)?|记得)?(?:陪我|提醒我|叫我|帮我)"),
        ("request", r"一起(?=去|复习|看|打)" if when and text.endswith("吧") else r"(?!)"),
        ("commitment", r"我(?:答应你?|承诺|保证)(?:会|要)?"),
        ("plan", r"我们(?:约好|约定)(?:一起)?"),
        ("plan", r"我(?:决定|计划|打算|准备|要|会)(?:要)?"),
        ("plan", r"我" if when else r"(?!)"),
        ("plan", r"(?:要)?" if when and text.startswith(when) and "你" not in core else r"(?!)"),
    )
    for kind, prefix in patterns:
        match = re.match(prefix, core)
        if not match:
            continue
        action = core[match.end():]
        if kind == "request" and not when:
            return None
        if ACTION_RE.match(action) and len(action) >= 2:
            return kind, when, text
    return None


def memory_digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def private_scope_clause(person, umo, peers):
    if not isinstance(person, str) or not person or not isinstance(umo, str) or not umo or "GroupMessage" in umo:
        return None
    # Only exact configured origins or the operator-verified webchat account prefix.
    tests, params = ["e.umo=?"], [umo]
    for peer in peers or ():
        if not isinstance(peer, str) or not peer or peer == umo or "GroupMessage" in peer:
            continue
        if re.fullmatch(r"webchat:FriendMessage:webchat!xiaochuang_[\w-]{8,128}!", peer):
            tests.append("substr(e.umo,1,length(?))=?")
            params.extend((peer, peer))
        elif not peer.endswith("!"):
            tests.append("e.umo=?")
            params.append(peer)
    owner = "(e.owner_qq=? OR (e.owner_qq='' AND e.umo=?))"
    return "e.scope='private' AND "+owner+" AND ("+" OR ".join(tests)+")", [person, "napcat:FriendMessage:"+person, *params]


class PrivateMemoryMixin:
    @staticmethod
    def _has_legacy_excerpts(c, row):
        if row["provenance"] == "legacy_unverified":
            return True
        first = c.execute("SELECT reason FROM episode_versions WHERE episode_id=? "
                          "ORDER BY revision LIMIT 1", (row["id"],)).fetchone()
        return bool(first and first[0] in ("legacy_import", "legacy_add"))

    @staticmethod
    def _blocked_memory(c, person, umo, kind, value):
        return bool(value and c.execute("SELECT 1 FROM private_memory_blocks WHERE person=? AND umo=? "
                                        "AND kind=? AND digest=?", (person,umo,kind,memory_digest(value))).fetchone())

    def update_private_memory(self, person, umo, episode_id, action, expected_revision, *,
                              peers=(), summary=None, event_time=None):
        invalid = {"ok":False,"error":"invalid"}
        if not self.enabled:
            return {"ok":False,"error":"unavailable"}
        access = private_scope_clause(person, umo, peers)
        if not access:
            return {"ok":False,"error":"not_found"}
        if (type(episode_id) is not int or not 0 < episode_id < 2**63 or type(expected_revision) is not int
                or expected_revision < 1 or action not in ("edit","retract","forget","complete","cancel")):
            return invalid
        if action == "edit":
            if summary is None and event_time is None:
                return invalid
            for val, cap, minimum in ((summary,120,2),(event_time,60,0)):
                if val is not None and (not isinstance(val,str) or not minimum <= len(val.strip()) <= cap
                        or any(ord(char)<32 for char in val)):
                    return invalid
        elif summary is not None or event_time is not None:
            return invalid
        where, args = access
        with self._memory_conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT * FROM episodes e WHERE e.id=? AND "+where,(episode_id,*args)).fetchone()
            if not row:
                return {"ok":False,"error":"not_found"}
            if row["revision"] != expected_revision or (row["status"] != "active" and action!="forget"):
                return {"ok":False,"error":"conflict"}
            if action=="forget":
                forgotten = self._forget_private_record(c, row, person)
                if forgotten is None:
                    c.rollback()
                    return {"ok":False,"error":"conflict","reason":"shared_evidence"}
                return {"ok":True,"id":episode_id,"revision":expected_revision+1,"forgotten_event_ids":forgotten}
            status, state, title, when, due = (row[k] for k in ("status","event_state","summary","event_time","due_date"))
            until = row["valid_to"]
            now = time.time()
            if action=="retract":
                status, until = "retracted", now
            elif action in ("complete","cancel"):
                if row["kind"]!="plan":
                    return invalid
                if state in ("completed","cancelled"):
                    return {"ok":False,"error":"conflict"}
                state = "completed" if action=="complete" else "cancelled"
            else:
                if summary is not None:
                    title = summary.strip()
                if event_time is not None:
                    when = event_time.strip()
                    due = date_for_words(when,now)
                    if summary is None and row["event_time"] and title.count(row["event_time"])==1:
                        title = title.replace(row["event_time"],when)
            if (title,when,status,state)==(row["summary"],row["event_time"],row["status"],row["event_state"]):
                return {"ok":True,"id":episode_id,"revision":expected_revision}
            c.execute("UPDATE episodes SET summary=?,detail='',event_time=?,due_date=?,status=?,event_state=?,"
                      "last_verified=?,valid_to=?,provenance='self_edit',revision=revision+1 WHERE id=?",
                      (title,when,due,status,state,now,until,episode_id))
            c.execute("INSERT INTO corrections(target_type,target_id,old_text,new_text,reason,source,created) "
                      "VALUES('episode',?,?,?,?,?,?)",(episode_id,row["summary"],title if status=="active" else "",
                                                       "self_"+action,person,now))
            self._episode_version(c,episode_id,"self_"+action,person)
            return {"ok":True,"id":episode_id,"revision":expected_revision+1}

    def _forget_private_record(self, c, row, person):
        eid, origin = row["id"], row["umo"]
        def block(scope,kind,value):
            if value:
                c.execute("INSERT OR IGNORE INTO private_memory_blocks VALUES(?,?,?,?)",
                          (person,scope,kind,memory_digest(value)))

        quotes = [r[0] for r in c.execute("SELECT quote FROM episode_evidence WHERE episode_id=? AND umo=?",
                                           (eid,origin)) if r[0]]
        sources = {r["id"]:dict(r) for r in c.execute(
            "SELECT ev.* FROM memory_events ev JOIN episode_sources s ON s.event_id=ev.id "
            "WHERE s.episode_id=? AND ev.sender=? AND ev.scope='private'", (eid, person))}
        # Some early records have only platform message ids, without join rows.
        for mid in (() if sources else json.loads(row["source_msg_ids"] or "[]")):
            if not isinstance(mid,str) or not mid:
                continue
            raw = c.execute("SELECT * FROM memory_events WHERE sender=? AND umo=? AND scope='private' AND message_id=?",
                            (person,origin,mid)).fetchone()
            if raw: sources[raw["id"]] = dict(raw)
            block(origin,"mid",mid)
        if not sources and self._has_legacy_excerpts(c, row):
            for quote in quotes:
                if len(quote)<4: continue
                hits=c.execute("SELECT * FROM memory_events WHERE sender=? AND umo=? AND scope='private' "
                               "AND instr(text,?)>0 LIMIT 2", (person,origin,quote)).fetchall()
                if len(hits)==1:sources[hits[0]["id"]]=dict(hits[0])
        def disjoint(raw_text, candidate, forgotten):
            start=raw_text.find(candidate)
            return bool(candidate and forgotten and start>=0 and raw_text.count(candidate)==1 and
                        all(f and raw_text.count(f)==1 and (start+len(candidate)<=raw_text.index(f) or
                            start>=raw_text.index(f)+len(f)) for f in forgotten))
        # If independently revised memories share inseparable source wording,
        # decline the deletion instead of silently discarding another memory.
        all_titles={row["summary"]}
        for v in c.execute("SELECT snapshot FROM episode_versions WHERE episode_id=?", (eid,)):
            all_titles.add(json.loads(v[0]).get("summary",""))
        for event_id,raw in sources.items():
            cuts=[r[0] for r in c.execute("SELECT quote FROM episode_sources WHERE episode_id=? AND event_id=?",
                                           (eid,event_id))] or quotes
            for s in c.execute("SELECT e.id,e.summary,s.quote FROM episode_sources s JOIN episodes e ON e.id=s.episode_id "
                               "WHERE s.event_id=? AND e.id<>?", (event_id,eid)):
                if not disjoint(raw["text"],s["quote"],cuts):
                    other_sources={r[0] for r in c.execute("SELECT event_id FROM episode_sources WHERE episode_id=?",(s["id"],))}
                    if s["summary"] not in all_titles or not other_sources.issubset(sources):
                        return None
        for quote in quotes:
            block(origin,"excerpt",quote)
            block(origin,"excerpt",quote[:80])
        for version in c.execute("SELECT snapshot FROM episode_versions WHERE episode_id=?", (eid,)):
            snapshot=json.loads(version[0])
            block(origin,"summary",str(snapshot.get("summary") or "")[:60])
        block(origin,"summary",row["summary"])
        self._invalidate_profile_episode(c,eid,"self_forget")
        c.execute("DELETE FROM profile_claims WHERE episode_id=?", (eid,))
        touched_edges = set()
        for event_id, raw in sources.items():
            scope = raw["umo"]
            block(scope,"mid",raw["message_id"])
            block(scope,"input",raw["text"])
            forgotten = [r[0] for r in c.execute("SELECT quote FROM episode_sources WHERE episode_id=? AND event_id=?",
                                                  (eid,event_id))] or quotes
            for quote in forgotten:block(scope,"excerpt",quote)
            def safe_sibling(quote):
                # Two unrelated facts in one utterance may have disjoint evidence.
                # Keep only the exact traceable excerpt needed by the other fact.
                return disjoint(raw["text"],quote,forgotten)
            keep=[]
            for sibling in c.execute("SELECT e.id,e.summary,s.quote FROM episode_sources s JOIN episodes e "
                    "ON e.id=s.episode_id WHERE s.event_id=? AND e.id<>? AND e.owner_qq=? AND e.scope='private'",
                    (event_id,eid,person)).fetchall():
                if safe_sibling(sibling["quote"]):
                    keep.append(sibling["quote"])
                else:
                    # Older extractors could duplicate one event under a second id.
                    sid=sibling["id"]
                    self._invalidate_profile_episode(c,sid,"self_forget")
                    c.execute("DELETE FROM profile_claims WHERE episode_id=?",(sid,))
                    self._purge_episode(c,sid)
            for card in c.execute("SELECT id,quote FROM profile_claims WHERE event_id=?", (event_id,)).fetchall():
                if safe_sibling(card["quote"]):
                    keep.append(card["quote"])
                else:
                    c.execute("DELETE FROM profile_claims WHERE id=?", (card["id"],))
            for claim in c.execute("SELECT * FROM relation_event_claims WHERE speaker=? AND "
                    "(event_id=? OR (source_kind='history' AND umo=?))",(person,event_id,scope)).fetchall():
                if claim["source_kind"]=="history" and claim["evidence"] not in raw["text"]:
                    continue
                if safe_sibling(claim["evidence"]):
                    keep.append(claim["evidence"])
                    continue
                edge_clause = (" WHERE said_by=? AND source=? AND evidence=? AND edge_id IN "
                               "(SELECT id FROM edges WHERE rel=? AND (a_id=? OR b_id=?))")
                edge_args = (person,scope,claim["evidence"],claim["rel"],claim["other_id"],claim["other_id"])
                touched_edges.update(r[0] for r in c.execute("SELECT edge_id FROM edge_sources"+edge_clause,edge_args))
                c.execute("DELETE FROM edge_sources"+edge_clause,edge_args)
                c.execute("DELETE FROM relation_event_claims WHERE event_id=? AND other_id=? AND rel=?",
                          (claim["event_id"],claim["other_id"],claim["rel"]))
            c.execute("UPDATE memory_events SET text=?,retired=1,reply_to='' WHERE id=?",
                      ("\n".join(dict.fromkeys(keep)),event_id))
        self._purge_episode(c,eid)
        if touched_edges:
            c.executemany("DELETE FROM edges WHERE id=? AND NOT EXISTS "
                          "(SELECT 1 FROM edge_sources s WHERE s.edge_id=edges.id)", [(e,) for e in touched_edges])
            self._recompute_disputes(c)
        return sorted(sources)

    @staticmethod
    def _purge_episode(c,eid):
        for table in ("episode_sources","episode_evidence","episode_versions","episode_persons"):
            c.execute(f"DELETE FROM {table} WHERE episode_id=?", (eid,))
        c.execute("DELETE FROM corrections WHERE target_type='episode' AND target_id=?", (eid,))
        c.execute("DELETE FROM episodes WHERE id=?", (eid,))

    def capture_private_plan(self, umo, person, event_id, nick=""):
        if not self.enabled or not private_scope_clause(person, umo, ()):
            return 0
        with self._memory_conn() as c:
            row = c.execute("SELECT * FROM memory_events WHERE id=? AND sender=? AND umo=? AND scope='private'",
                            (event_id, person, umo)).fetchone()
        plan = explicit_plan(row["text"]) if row else None
        if not plan:
            return 0
        kind, when, summary = plan
        pid = self.touch_person(person, nick)
        with self._memory_conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT * FROM memory_events WHERE id=? AND sender=? AND umo=? AND scope='private' AND retired=0",
                            (event_id, person, umo)).fetchone()
            if not pid or not row or not c.execute("SELECT 1 FROM persons WHERE id=? AND qq=?", (pid,person)).fetchone():
                return 0
            if c.execute("SELECT 1 FROM episode_sources WHERE event_id=?", (event_id,)).fetchone():
                return 0
            eid = c.execute("INSERT INTO episodes(summary,umo,scope,owner_qq,created,last_verified,kind,"
                            "event_state,event_time,provenance,plan_kind,due_date,confidence) "
                            "VALUES(?,?,'private',?,?,?,'plan',?,?,'user_quote',?,?,5)",
                            (summary, umo, person, time.time(), row["occurred"],
                             "requested" if kind=="request" else "planned", when, kind,
                             date_for_words(when, row["occurred"]))).lastrowid
            c.execute("INSERT INTO episode_persons VALUES(?,?,'speaker')",(eid,pid))
            self._link_episode_event(c,eid,row,row["text"],"grounded_extract")
            return eid

    def list_private_memories(self, person, umo, *, peers=(), plans_only=False, limit=50, before_id=None):
        peers = tuple(peers or ())
        access = private_scope_clause(person, umo, peers)
        if not self.enabled or not access or type(limit) is not int or limit < 1:
            return []
        where, args = access
        if before_id is not None:
            if type(before_id) is not int or not 0 < before_id < 2**63:
                return []
            where += " AND e.id<?"
            args.append(before_id)
        if plans_only:
            where += " AND e.kind='plan'"
        with self._memory_conn() as c:
            c.execute("BEGIN")
            rows = c.execute("SELECT e.* FROM episodes e WHERE "+where+" ORDER BY e.id DESC LIMIT ?",
                             (*args, min(limit,100))).fetchall()
            result = []
            for row in rows:
                view = {key:row[key] for key in ("id","summary","kind","event_state","event_time",
                                                 "plan_kind","due_date","revision","status","provenance")}
                # Include own original excerpts only, even if a peer has since been unbound.
                linked = c.execute("SELECT ev.umo, ev.sender, ev.scope, ev.text, ev.occurred,s.quote "
                                   "FROM episode_sources s JOIN memory_events ev ON ev.id=s.event_id "
                                   "WHERE s.episode_id=? ORDER BY ev.id DESC", (row["id"],)).fetchall()
                def in_scope(source):
                    return source==umo or any(source==p or (
                        re.fullmatch(r"webchat:FriendMessage:webchat!xiaochuang_[\w-]{8,128}!", p) and source.startswith(p))
                        for p in peers if isinstance(p,str))
                view["sources"] = [{"quote":s["quote"],"occurred":s["occurred"],"verified":True}
                                   for s in linked if s["sender"]==person and s["scope"]=="private"
                                   and in_scope(s["umo"]) and s["quote"] in s["text"]][:8]
                if not linked and self._has_legacy_excerpts(c, row):
                    view["sources"] = [{"quote":s["quote"],"occurred":None,"verified":False}
                        for s in c.execute("SELECT quote FROM episode_evidence WHERE episode_id=? AND umo=? AND quote<>'' "
                                           "ORDER BY id DESC LIMIT 8",(row["id"],row["umo"]))]
                view["revisions"] = []
                for v in c.execute("SELECT revision,snapshot,reason,created FROM episode_versions "
                                   "WHERE episode_id=? ORDER BY revision DESC LIMIT 12", (row["id"],)):
                    snap = json.loads(v["snapshot"])
                    view["revisions"].append(dict(revision=v["revision"],reason=v["reason"],created=v["created"],
                        summary=snap.get("summary",""),event_state=snap.get("event_state","unknown"),
                        event_time=snap.get("event_time","")))
                result.append(view)
            return result

    def upcoming_private_plans(self, person, umo, *, peers=(), limit=3, now=None):
        access = private_scope_clause(person, umo, peers)
        if not self.enabled or not access or type(limit) is not int or limit < 1:
            return []
        where, args = access
        stamp = time.time() if now is None else now
        today = datetime.fromtimestamp(stamp, SHANGHAI).date().isoformat()
        with self._memory_conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT id,summary,plan_kind,kind,event_state,event_time,due_date,revision FROM episodes e WHERE "+where+
                " AND e.kind='plan' AND e.plan_kind<>'' AND e.status='active' "
                "AND e.event_state IN ('requested','planned','ongoing') AND (e.valid_to IS NULL OR e.valid_to>?) "
                "AND (e.due_date='' OR e.due_date>=?) ORDER BY (e.due_date=''),e.due_date,e.id DESC LIMIT ?",
                (*args, stamp, today, min(limit,50)))]
