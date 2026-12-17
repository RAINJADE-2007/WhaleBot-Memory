"""情绪后果：事件评价、依恋、心情惯性、行为倾向。

只做状态与短渲染；不写台词。
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

if __package__:
    from .expression_intent import infer_intent, mixed_feelings
else:
    from expression_intent import infer_intent, mixed_feelings

STRONG_INSULT = ("废物", "垃圾", "滚", "去死", "傻逼", "贱", "闭嘴",
                 "恶心", "有病", "脑残")
MILD_INSULT = ("笨", "蠢", "烦", "讨厌", "没用", "弱智", "白痴")
PRAISE = ("可爱", "厉害", "聪明", "喜欢", "好看", "棒", "优秀", "乖")
CARE = ("累不累", "早点睡", "别太累", "辛苦", "抱抱", "关心", "注意身体")
APOLOGY = ("对不起", "抱歉", "我错了", "刚才说重了", "不该那么说")


def new_state(person_qq: str, is_owner: bool = False) -> dict:
    return {
        "person_qq": str(person_qq),
        "warmth": 4 if is_owner else 1,
        "trust": 4 if is_owner else 1,
        "hurt": 0,
        "mood": "neutral",
        "intensity": "low",
        "cause": "",
        "events": [],
        "updated": time.time(),
        "last_seen": time.time(),
    }


def _cause(kind: str, text: str) -> str:
    if kind == "comfort":
        return "对方遇到了烦心事"
    if kind == "celebrate":
        return "对方分享了一件开心事"
    if kind == "apology":
        return "他道歉了"
    if kind == "care":
        return "被关心"
    words = {"insult": STRONG_INSULT + MILD_INSULT,
             "praise": PRAISE}.get(kind, ())
    hit = next((w for w in words if w in text), "")
    if kind == "insult":
        return f"被说「{hit}」" if hit else "被说了"
    if kind == "praise":
        return f"被夸「{hit}」" if hit else "被夸了"
    return ""


def appraise(text: str, is_owner: bool = False) -> dict:
    kind, cue = infer_intent(text)
    tones = mixed_feelings(text)
    if tones and kind not in ('pause','repair'):
        return {"kind":"mixed", "severity":0, "cause":"对方同时提到"+"和".join(tones), "tones":list(tones)}
    severity = 0 if kind in ("neutral", "pause") else 1
    if kind == "insult" and cue not in MILD_INSULT:
        severity = 3
    return {"kind": kind, "severity": severity, "cause": _cause(kind, cue)}


def update(state: dict | None, event: dict, is_owner: bool = False,
           now: float | None = None) -> dict:
    now = time.time() if now is None else float(now)
    state = dict(state or new_state(event.get("person_qq", ""), is_owner))
    kind = event.get("kind")
    cause = str(event.get("cause") or "")
    if kind == "pause":
        # A request for space says nothing about the relationship or a past hurt.
        state["last_seen"] = now
        return state
    if kind == "insult":
        hurt = int(event.get("severity") or 1) + (2 if is_owner else 0)
        state["hurt"] = min(6, int(state.get("hurt") or 0) + hurt)
        state["mood"] = "hurt" if is_owner else "angry"
        state["intensity"] = "high" if hurt >= 2 else "medium"
        state["cause"] = cause
        state.setdefault("events", []).append(
            {"kind": "insult", "cause": cause, "created": now,
             "resolved": False})
    elif kind in ("mixed", "repair"):
        state["mood"] = "attentive"
        state["intensity"] = "low"
        state["cause"] = cause if kind == "mixed" else "对方说先前的话让自己不舒服"
    elif kind in ("celebrate", "comfort"):
        state["mood"] = "happy" if kind == "celebrate" else "concerned"
        state["intensity"] = "low"
        state["cause"] = cause
    elif kind == "praise":
        state["warmth"] = min(6, int(state.get("warmth") or 0) + 1)
        state["hurt"] = max(0, int(state.get("hurt") or 0) - 1)
        state["mood"] = "shy" if is_owner else "happy"
        state["intensity"] = "medium"
        state["cause"] = cause
    elif kind == "care":
        state["warmth"] = min(6, int(state.get("warmth") or 0) + 1)
        state["hurt"] = max(0, int(state.get("hurt") or 0) - 1)
        state["mood"] = "warm"
        state["intensity"] = "low"
        state["cause"] = cause
    elif kind == "apology":
        state["hurt"] = max(0, int(state.get("hurt") or 0) - 2)
        state["trust"] = min(6, int(state.get("trust") or 0) + 1)
        state["mood"] = "soft" if int(state["hurt"]) > 0 else "relieved"
        state["intensity"] = "medium"
        state["cause"] = cause
        for item in state.get("events") or []:
            if item.get("kind") == "insult":
                item["resolved"] = True
    state["events"] = (state.get("events") or [])[-10:]
    state["updated"] = now
    state["last_seen"] = now
    return state


def note_gap(state: dict | None, now: float | None = None,
             gap_hours: float = 12.0) -> dict:
    """很久没说话：不是暴怒，是闹一点别扭。"""
    now = time.time() if now is None else float(now)
    state = dict(state or {})
    last = float(state.get("last_seen") or state.get("updated") or 0)
    if (last and now - last > gap_hours * 3600
            and state.get("mood") not in ("hurt", "angry")):
        state["mood"] = "sulky"
        state["intensity"] = "medium"
        state["cause"] = "已经很久没聊天了"
        state["updated"] = now
    state["last_seen"] = now
    return state


def decay(state: dict | None, now: float | None = None) -> dict:
    now = time.time() if now is None else float(now)
    state = dict(state or {})
    last = float(state.get("updated") or 0)
    elapsed = max(0, now - last)
    if last and elapsed >= 6 * 3600:
        state["mood"] = "neutral"
        state["intensity"] = "low"
        state["cause"] = ""
        periods = int(elapsed // (6 * 3600))
        state["hurt"] = max(0, int(state.get("hurt") or 0) - periods)
        state["updated"] = last + periods * 6 * 3600
    return state


def render(state: dict | None) -> str:
    state = state or {}
    mood = str(state.get("mood") or "neutral")
    cause = str(state.get("cause") or "").strip()
    hurt = int(state.get("hurt") or 0)
    names = {"hurt": "有点委屈", "angry": "有点生气",
             "shy": "有点开心又不好意思", "happy": "挺开心",
             "warm": "心里暖暖的", "soft": "有点软下来了",
             "sulky": "有点闹别扭", "relieved": "松了口气",
             "concerned": "有点挂心，愿意听对方说", "attentive": "想认真听清楚", "neutral": "心情一般"}
    text = f"你现在{names.get(mood, '心情一般')}"
    if cause and mood not in ("neutral",):
        text += f"，因为{cause[:30]}"
    if hurt >= 3:
        text += "；这事你还没完全过去"
    return text + "。"


def behavior_hint(state: dict | None, is_owner: bool = False) -> str:
    state = state or {}
    mood = str(state.get("mood") or "neutral")
    hurt = int(state.get("hurt") or 0)
    if mood == "attentive":
        return "按对方实际提到的事回应，给他留一点说话的余地。"
    if mood == "concerned":
        return "先听对方说，不急着逗他开心。"
    if mood in ("shy", "happy", "warm"):
        if hurt >= 3:
            return "可以软一点，但还留着一点介意。"
        return "话可以多一点，允许嘴硬。"
    if hurt >= 3 and is_owner:
        return "回短一点，别主动哄；对方认真道歉才慢慢软。"
    if mood == "angry":
        return "可以怼回去，但别骂人。"
    if mood == "sulky":
        return "可以试探一句，但别刷屏。"
    return ""


class EmotionStore:
    def __init__(self, db_path):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(self.path), timeout=10)
        try:
            con.execute(
                "CREATE TABLE IF NOT EXISTS emotion("
                "person_qq TEXT PRIMARY KEY, data TEXT NOT NULL, "
                "updated REAL NOT NULL)")
            con.commit()
        finally:
            con.close()

    def get(self, person_qq: str, is_owner: bool = False,
            now: float | None = None) -> dict:
        con = sqlite3.connect(str(self.path), timeout=10)
        try:
            row = con.execute(
                "SELECT data FROM emotion WHERE person_qq=?",
                (str(person_qq),)).fetchone()
            data = json.loads(row[0]) if row else new_state(
                person_qq, is_owner)
            return decay(data, now)
        finally:
            con.close()

    def save(self, state: dict, now: float | None = None) -> bool:
        now = time.time() if now is None else float(now)
        con = sqlite3.connect(str(self.path), timeout=10)
        try:
            con.execute(
                "INSERT INTO emotion(person_qq, data, updated) VALUES(?,?,?) "
                "ON CONFLICT(person_qq) DO UPDATE SET "
                "data=excluded.data, updated=excluded.updated",
                (str(state.get("person_qq") or ""),
                 json.dumps(state, ensure_ascii=False), now))
            con.commit()
            return True
        except sqlite3.Error:
            return False
        finally:
            con.close()
