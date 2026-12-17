"""短期状态：话题、情绪、未完成事件，带 TTL。

纯逻辑 + 独立 SQLite 表；P2 先独立，P1 builder 后续接入。
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path
if __package__:
    from .expression_intent import own_words
else:
    from expression_intent import own_words

MOODS = ("neutral", "happy", "upset", "angry", "proud", "shy")
SAD = ("难过", "伤心", "委屈", "烦", "焦虑", "抑郁", "想哭", "没考好",
       "不舒服", "生病", "累")
HAPPY = ("开心", "高兴", "哈哈", "笑死", "太好了", "嘿嘿")
ANGRY = ("生气", "气死", "滚", "讨厌", "烦死", "别烦")
PROUD = ("厉害", "夸我", "赢了", "牛", "优秀", "得意")
SHY = ("害羞", "脸红", "别夸", "不好意思")

DEFAULT_TTL = 1800.0
MOOD_TTL = 300.0
MOOD_NEUTRAL_TURNS = 3
CONNECTIVES = ("但是", "不过", "所以", "然后", "而且", "还有", "就是",
               "那个", "其实", "因为", "如果", "以及", "另外", "顺便",
               "可是", "只是", "虽然")
FRAGMENT_STARTS = ("挺", "很", "太", "真的", "有点", "就是", "也", "还")
QUESTION_STARTS = ("怎么", "为什么", "是不是", "难道")


def is_question(text: str) -> bool:
    text = str(text or "").strip()
    return text.endswith(("?", "？", "吗", "么"))


def clean_topic(text: str) -> str:
    text = str(text or "").strip()
    for word in CONNECTIVES:
        if text.startswith(word):
            text = text[len(word):].strip()
            break
    if not text or text.startswith(FRAGMENT_STARTS):
        return ""
    if text.startswith(QUESTION_STARTS) and not is_question(text):
        return ""
    return text.strip(" \t\r\n，。！!？?、；;：:" )[:24]


def infer(text: str, now: float | None = None) -> dict:
    now = time.time() if now is None else float(now)
    text = str(text or "").strip()
    own_text = own_words(text)
    mood, strength = "neutral", "low"
    for words, name in ((SAD, "upset"), (ANGRY, "angry"),
                        (HAPPY, "happy"), (PROUD, "proud"),
                        (SHY, "shy")):
        if any(w in own_text for w in words):
            mood = name
            strength = "high" if ("很" in text or "特别" in text or "死" in text) else "medium"
            break
    open_loop = own_text[:40] if is_question(own_text) else ""
    return {
        "topic": clean_topic(text),
        "mood": mood,
        "mood_strength": strength,
        "mood_expire_at": now + MOOD_TTL if mood != "neutral" else 0.0,
        "mood_neutral_turns": 0,
        "open_loops": [open_loop] if open_loop else [],
        "loop_deadlines": {open_loop: now + DEFAULT_TTL} if open_loop else {},
        "updated_at": now,
        "expire_at": now + DEFAULT_TTL,
    }


def _decay_mood(state: dict, now: float) -> dict:
    """Decay emotion independently of the longer-lived topic/open questions.

    Legacy records inherit one bounded deadline from their last update. Once
    migrated, neutral messages keep that deadline instead of refreshing it.
    """
    state = dict(state)
    if state.get("mood", "neutral") == "neutral":
        state["mood"] = "neutral"
        state["mood_strength"] = "low"
        state["mood_expire_at"] = 0.0
        state["mood_neutral_turns"] = 0
        return state
    deadline = state.get("mood_expire_at")
    if deadline is None:
        deadline = float(state.get("updated_at") or now) + MOOD_TTL
    state["mood_expire_at"] = float(deadline)
    neutral_turns = int(state.get("mood_neutral_turns") or 0)
    state["mood_neutral_turns"] = neutral_turns
    if now >= float(deadline) or neutral_turns >= MOOD_NEUTRAL_TURNS:
        state["mood"] = "neutral"
        state["mood_strength"] = "low"
        state["mood_expire_at"] = 0.0
        state["mood_neutral_turns"] = 0
    return state


def _live_questions(state, now):
    deadlines = state.get("loop_deadlines") or {}
    legacy_limit = float(state.get("expire_at") or 0)
    return {q: float(deadlines.get(q, legacy_limit)) for q in state.get("open_loops") or ()
            if isinstance(q, str) and is_question(q) and float(deadlines.get(q, legacy_limit)) > now}


def _resolved(question, reply):
    """Only retire a question when the reply confirms the same concrete action."""
    if is_question(reply):
        return False
    for action, answer in (("交", "交了|交完|提交成功"), ("收到", "收到了"),
                           ("找到", "找到了"), ("做完", "做完了"), ("解决", "解决了")):
        if action in question and re.search(r"^(?:我|嗯|好|已经|刚才|刚刚|都|早就|，|,| )*(?:" + answer + r")[。！!.啦了\s]*$", reply):
            return True
    return False


def merge(old: dict | None, text: str, now: float | None = None,
          ttl: float = DEFAULT_TTL) -> dict:
    now = time.time() if now is None else float(now)
    new = infer(text, now)
    if not isinstance(old, dict) or float(old.get("expire_at") or 0) <= now:
        new["expire_at"] = now + max(60.0, float(ttl))
        new["loop_deadlines"] = {q: new["expire_at"] for q in new["open_loops"]}
        return new
    state = _decay_mood(old, now)
    state["topic"] = new["topic"] or state.get("topic", "")
    if new["mood"] != "neutral":
        state["mood"] = new["mood"]
        state["mood_strength"] = new["mood_strength"]
        state["mood_expire_at"] = new["mood_expire_at"]
        state["mood_neutral_turns"] = 0
    elif state.get("mood") != "neutral":
        state["mood_neutral_turns"] += 1
        state = _decay_mood(state, now)
    loops = _live_questions(state, now)
    reply = str(text or "").strip()
    matches = [question for question in loops if _resolved(question, reply)]
    if len(matches) == 1:
        loops.pop(matches[0])
    for item in new["open_loops"]:
        loops[item] = now + max(60.0, float(ttl))
    state["open_loops"] = list(loops)[-3:]
    state["loop_deadlines"] = {q: loops[q] for q in state["open_loops"]}
    state["updated_at"] = now
    state["expire_at"] = now + max(60.0, float(ttl))
    return state


def render(state: dict | None, now: float | None = None) -> str:
    if not state:
        return ""
    now = time.time() if now is None else float(now)
    state = _decay_mood(state, now)
    parts = []
    topic = clean_topic(str(state.get("topic") or ""))
    if topic:
        parts.append(f"最近话题：{topic}")
    mood = str(state.get("mood") or "neutral")
    if mood != "neutral":
        parts.append(f"当前情绪：{mood}/{state.get('mood_strength', 'low')}")
    loops = list(_live_questions(state, now))
    if loops:
        parts.append("未完成：" + "；".join(loops[-2:]))
    return "；".join(parts)


class ShortStateStore:
    def __init__(self, db_path):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(self.path), timeout=10)
        try:
            con.execute(
                "CREATE TABLE IF NOT EXISTS short_state("
                "conversation_id TEXT PRIMARY KEY, data TEXT NOT NULL, "
                "updated REAL NOT NULL, expire REAL NOT NULL)")
            con.commit()
        finally:
            con.close()

    def get(self, conversation_id: str, now: float | None = None):
        now = time.time() if now is None else float(now)
        con = sqlite3.connect(str(self.path), timeout=10)
        try:
            row = con.execute(
                "SELECT data FROM short_state WHERE conversation_id=? "
                "AND expire > ?", (str(conversation_id), now)).fetchone()
            return _decay_mood(json.loads(row[0]), now) if row else None
        finally:
            con.close()

    def save(self, conversation_id: str, state: dict) -> bool:
        con = sqlite3.connect(str(self.path), timeout=10)
        try:
            con.execute(
                "INSERT INTO short_state(conversation_id, data, updated, expire) "
                "VALUES(?,?,?,?) ON CONFLICT(conversation_id) DO UPDATE SET "
                "data=excluded.data, updated=excluded.updated, "
                "expire=excluded.expire",
                (str(conversation_id),
                 json.dumps(state, ensure_ascii=False),
                 float(state.get("updated_at") or time.time()),
                 float(state.get("expire_at") or time.time())))
            con.commit()
            return True
        except sqlite3.Error:
            return False
        finally:
            con.close()

    def prune(self, now: float | None = None) -> int:
        now = time.time() if now is None else float(now)
        con = sqlite3.connect(str(self.path), timeout=10)
        try:
            cur = con.execute("DELETE FROM short_state WHERE expire <= ?", (now,))
            con.commit()
            return int(cur.rowcount)
        finally:
            con.close()
