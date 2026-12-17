"""Source-backed proactive sharing receipts, separate from role-play progress.

This module never sends a message, advances a fictional chapter, or reads chat
history. Call ``delivered`` only after successful delivery to the given scope.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit


def _text(value, limit=2000):
    return " ".join(str(value or "").split())[:limit]


def _topic_name(value):
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", str(value or "").lower())


def _number(value, default):
    number = float(default if value is None else value)
    if not math.isfinite(number):
        raise ValueError("share timestamps must be finite")
    return number


def _source_url(value):
    """Only retain credential-free public-looking web provenance; no network I/O."""
    value = str(value or "").strip()
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").lower()
        if parts.scheme not in ("http", "https") or not host or parts.username or parts.password:
            return ""
        if host == "localhost" or host.endswith((".localhost", ".local")):
            return ""
        try:
            if not ipaddress.ip_address(host).is_global:
                return ""
        except ValueError:
            pass
        return value
    except ValueError:
        return ""


def _first_grounded(items, body):
    if not isinstance(items, list):
        return None
    normalized = re.sub(r"\s+", "", body)
    # Prefer what happens in the story over page/catalogue metadata. Both still
    # need verbatim supporting evidence; ranking never creates a new claim.
    items = sorted(items, key=lambda item: bool(re.search(
        r'^(?:该|这|本)(?:页面|词条|资料|文章|文档)|^(?:所属版本|页面标题|更新时间)',
        str(item.get('text','')) if isinstance(item,dict) else '')))
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            continue
        evidence = item.get("evidence")
        if not isinstance(evidence, str):
            continue
        text = _text(item["text"], 180)
        evidence = _text(evidence, 240)
        quote = re.sub(r"\s+", "", evidence)
        if (not text or len(quote) < 4 or quote not in normalized
                or re.search(r"我(?:亲自|自己)?(?:玩过|通关|参加了|去过|亲眼|经历过)", text)):
            continue
        return {"text": text, "evidence": evidence}
    return None


def _share_text(topic, fact, opinion):
    """Keep whole source sentences; complete facts/opinions remain in basis."""
    def first_sentence(text):
        match = re.search(r"^.*?[。！？!?](?:$|\s*)", text)
        return match[0].strip() if match else text

    prefix = "读到一个细节："
    fact_sentence = first_sentence(fact)
    text = prefix + fact_sentence
    if opinion:
        opinion_sentence = first_sentence(opinion)
        addition = " 我在想：" + opinion_sentence
        if len(text + addition) <= 200:
            text += addition
    # Validated reflection facts are at most 180 characters; no mid-sentence cut.
    return text


class ShareProgress:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as con:
            con.execute(
                "CREATE TABLE IF NOT EXISTS proactive_share_receipts("
                "scope TEXT NOT NULL,topic_key TEXT NOT NULL,fingerprint TEXT NOT NULL,"
                "kind TEXT NOT NULL,reading_id INTEGER,content_hash TEXT NOT NULL DEFAULT '',"
                "work_topic TEXT NOT NULL DEFAULT '',title TEXT NOT NULL DEFAULT '',"
                "sent_text TEXT NOT NULL,sent_at REAL NOT NULL,PRIMARY KEY(scope,topic_key))"
            )
            if 'delivery_id' not in {r[1] for r in con.execute('PRAGMA table_info(proactive_share_receipts)')}:
                con.execute("ALTER TABLE proactive_share_receipts ADD COLUMN delivery_id TEXT NOT NULL DEFAULT ''")

    @contextmanager
    def _connection(self):
        con = sqlite3.connect(str(self.path), timeout=5)
        con.row_factory = sqlite3.Row
        try:
            with con:
                yield con
        finally:
            con.close()

    @staticmethod
    def _identity(topic):
        if not isinstance(topic, dict):
            return None
        kind = _text(topic.get("kind"), 40)
        if kind == "reading":
            try:
                reading_id = int(topic.get("reading_id"))
            except (TypeError, ValueError, OverflowError):
                return None
            content_hash = _text(topic.get("content_hash"), 128)
            if reading_id <= 0 or not content_hash:
                return None
            key = f"reading:{reading_id}:{content_hash}"
        else:
            original = _text(topic.get("text"))
            if not kind or not original:
                return None
            digest = hashlib.sha256((kind + "\0" + original).encode("utf-8")).hexdigest()
            key = "life:" + digest
        return key, hashlib.sha256(key.encode("utf-8")).hexdigest()

    def was_shared(self, scope, topic):
        scope = str(scope or "").strip()
        identity = self._identity(topic)
        if not scope or not identity:
            return False
        with self._connection() as con:
            return con.execute(
                "SELECT 1 FROM proactive_share_receipts WHERE scope=? AND topic_key=?",
                (scope, identity[0]),
            ).fetchone() is not None

    def delivered(self, scope, topic, text, sent_at=None,delivery_id=''):
        """Record a successful delivery; duplicates retain their original time."""
        scope, text = str(scope or "").strip(), _text(text)
        identity = self._identity(topic)
        if not scope or not text or not identity:
            return False
        sent_at = _number(sent_at, time.time())
        kind = _text(topic.get("kind"), 40)
        basis = topic.get("basis") if isinstance(topic.get("basis"), dict) else {}
        reading_id = int(topic["reading_id"]) if kind == "reading" else None
        with self._connection() as con:
            cur = con.execute(
                "INSERT OR IGNORE INTO proactive_share_receipts("
                "scope,topic_key,fingerprint,kind,reading_id,content_hash,work_topic,title,sent_text,sent_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (scope, *identity, kind, reading_id,
                 _text(topic.get("content_hash"), 128) if kind == "reading" else "",
                 _text(topic.get("topic") or basis.get("topic"), 80),
                 _text(basis.get("title"), 120), text, sent_at),
            )
            if delivery_id:
                con.execute("UPDATE proactive_share_receipts SET delivery_id=? WHERE scope=? AND topic_key=? AND delivery_id=''",
                            (str(delivery_id),scope,identity[0]))
            return cur.rowcount > 0

    def _qualified(self, now, allowed_topics=None, allow_spoilers=True):
        if isinstance(allowed_topics, str):
            allowed_topics = [allowed_topics]
        allowed = None if allowed_topics is None else {_topic_name(t) for t in allowed_topics}
        if allowed is not None and not allowed:
            return []
        with self._connection() as con:
            try:
                rows = con.execute(
                    "SELECT r.*,v.data AS reflection_data,v.created AS reflected_at "
                    "FROM world_readings r JOIN world_reflections v "
                    "ON v.reading_id=r.id AND v.content_hash=r.content_hash "
                    "WHERE r.expires>? AND (? OR r.kind!='story') "
                    "ORDER BY max(r.fetched,v.created) DESC,r.id DESC",
                    (now, bool(allow_spoilers)),
                ).fetchall()
            except sqlite3.OperationalError:
                # Sharing is optional on installations without world reading.
                return []
        qualified = []
        for row in rows:
            row = dict(row)
            if allowed is not None and _topic_name(row.get("topic")) not in allowed:
                continue
            if row.get("kind") not in ("story", "news"):
                continue
            title, work = _text(row.get("title"), 120), _text(row.get("topic"), 80)
            url = _source_url(row.get("url"))
            if not title or not work or not url or not str(row.get("content_hash") or ""):
                continue
            try:
                reflection = json.loads(row["reflection_data"])
            except (ValueError, TypeError):
                continue
            if not isinstance(reflection, dict):
                continue
            body = str(row.get("content") or "")[:16000]
            if len(re.sub(r"\s+", "", body)) < 40:
                continue
            fact = _first_grounded(reflection.get("facts"), body)
            if not fact:
                continue
            opinion = _first_grounded(reflection.get("opinions"), body)
            host = (urlsplit(url).hostname or "").lower()
            official = any(host == d or host.endswith("." + d)
                           for d in ("mihoyo.com", "hoyoverse.com", "bluepoch.com"))
            basis = {
                "kind": row["kind"], "source_kind": "official" if official else "community",
                "published": _text(row.get("published"), 40), "topic": work,
                "title": title, "url": url,
                "version": _text(row.get("version"), 40), "chapter": _text(row.get("chapter"), 80),
                "reading_id": row["id"], "content_hash": row["content_hash"],
                "fact": fact["text"], "opinion": opinion["text"] if opinion else "",
                "fact_evidence": fact["evidence"],
                "opinion_evidence": opinion["evidence"] if opinion else "",
            }
            candidate = {
                "kind": "reading", "reading_id": int(row["id"]),
                "content_hash": row["content_hash"], "topic": work,
                "text": _share_text(work, basis["fact"], basis["opinion"]),
                "basis": basis,
            }
            candidate["topic_key"], candidate["fingerprint"] = self._identity(candidate)
            qualified.append(candidate)
        return qualified

    def reading_candidates(self, scope, allowed_topics=None, allow_spoilers=True,
                           now=None, limit=5):
        scope = str(scope or "").strip()
        if not scope:
            return []
        now = _number(now, time.time())
        limit = max(0, min(100, int(limit)))
        if not limit:
            return []
        candidates = self._qualified(now, allowed_topics, allow_spoilers)
        with self._connection() as con:
            seen = {r[0] for r in con.execute(
                "SELECT topic_key FROM proactive_share_receipts WHERE scope=?", (scope,)
            )}
        return [candidate for candidate in candidates if candidate["topic_key"] not in seen][:limit]

    def progress(self, scope, now=None):
        """Count current source-backed notes and actual receipts, never game chapters."""
        now = _number(now, time.time())
        candidates = self._qualified(now)
        with self._connection() as con:
            receipts = con.execute(
                "SELECT topic_key,kind FROM proactive_share_receipts WHERE scope=?", (str(scope or "").strip(),)
            ).fetchall()
        seen = {row["topic_key"] for row in receipts}
        works = {}
        for candidate in candidates:
            work = works.setdefault(candidate["topic"], {"readings": 0, "shared": 0,
                                                        "latest_title": candidate["basis"]["title"]})
            work["readings"] += 1
            work["shared"] += candidate["topic_key"] in seen
        return {
            "description": "有依据的材料整理与实际分享统计，不代表角色游玩或章节通关进度。",
            "works": works,
            "readings": len(candidates), "shared": sum(work["shared"] for work in works.values()),
            "deliveries": len(receipts),
            "ordinary_shared": sum(row["kind"] != "reading" for row in receipts),
        }
