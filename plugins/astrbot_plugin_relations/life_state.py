"""此刻：她在干嘛、精力、小说/游戏进度、最近的小事。

P2/P3 基础状态；只做数据与简短渲染，不写行为。
"""
from __future__ import annotations

import json
import random
import sqlite3
import time
from datetime import datetime
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Asia/Shanghai")
except Exception:
    TZ = None

DEFAULT = {
    "identity": {"year": "大三", "major": "人工智能", "school": "南江大学"},
    "novel": {"title": "诡秘之主", "progress": "第一卷，看到灰雾之上"},
    "games": {"main": "原神", "side": ["崩坏：星穹铁道", "重返未来：1999"]},
    "activity": {},
    "energy": "normal",
    "recent_events": [],
}


def now_local():
    return datetime.now(TZ) if TZ else datetime.now()


def _slot(now: datetime) -> tuple[str, str, str]:
    h = now.hour
    weekend = now.weekday() >= 5
    if h < 2:
        return "dorm", "在熬夜摸鱼", "normal"
    if h < 7:
        return "sleep", "在睡觉", "low"
    if h < 9:
        return "morning", "刚醒，在洗漱/吃早饭", "normal"
    if h < 11:
        return ("dorm", "在宿舍摸鱼", "normal") if weekend else (
            "class", "在上课", "normal")
    if h < 14:
        return "lunch", "在吃饭/歇一会儿", "normal"
    if h < 16:
        return ("dorm", "在宿舍摸鱼", "normal") if weekend else (
            "class", "在上课", "normal")
    if h < 18:
        return ("dorm", "在宿舍摸鱼/打游戏", "normal") if weekend else (
            "study", "在跑实验/写作业", "normal")
    if h < 20:
        return "dinner", "在吃饭", "normal"
    return "dorm", "在宿舍看小说/打游戏", "normal"


def seed_state(now: float | None = None) -> dict:
    now = time.time() if now is None else float(now)
    data = json.loads(json.dumps(DEFAULT))
    data["recent_events"] = [{
        "kind": "cat",
        "summary": "食堂后门看到一只橘猫",
        "details": {"color": "橘", "feature": "右耳缺一角",
                    "behavior": "蹲在垃圾桶上，被看就跑"},
        "created": now - 3600,
        "shared": False,
    }]
    data["activity"] = {}
    return refresh(data, now)


def refresh(data: dict | None, now: float | None = None) -> dict:
    now = time.time() if now is None else float(now)
    data = dict(data or seed_state(now))
    dt = datetime.fromtimestamp(now, TZ) if TZ else datetime.fromtimestamp(now)
    act = data.get("activity") or {}
    kind, label, energy = _slot(dt)
    if (not act or act.get("kind") != kind
            or float(act.get("until") or 0) <= now):
        mode = ""
        until = now + 3600
        if kind in ("class", "study"):
            # 认真短、摸鱼长；比例偏摸鱼
            focus = random.random() < 0.35
            mode = "focus" if focus else "slack"
            minutes = random.randint(8, 18) if focus else random.randint(20, 45)
            label = f"{label}（{'认真' if focus else '摸鱼'}）"
            until = now + minutes * 60
        data["activity"] = {
            "slot": kind, "kind": kind, "mode": mode, "label": label,
            "energy": energy, "started": now, "until": until,
        }
        data["energy"] = energy
    return data


def render_brief(data: dict | None, now: float | None = None) -> str:
    data = data or {}
    now = time.time() if now is None else float(now)
    act = data.get("activity") or {}
    label = str(act.get("label") or "在忙")
    energy = {"low": "有点累", "normal": "还行", "high": "精神不错"}.get(
        str(data.get("energy") or "normal"), "还行")
    novel = data.get("novel") or {}
    game = data.get("games") or {}
    bits = [f"现在：{label}", f"精力：{energy}"]
    if novel.get("title"):
        bits.append(f"在追《{novel['title']}》{novel.get('progress', '')}")
    if game.get("main"):
        bits.append(f"主玩{game['main']}")
    events = data.get("recent_events") or []
    if events:
        latest = events[-1] or {}
        try:
            fresh = (now - float(latest.get("created") or 0)) < 86400
        except Exception:
            fresh = False
        if fresh and latest.get("summary"):
            details = latest.get("details") or {}
            detail = "，".join(str(v) for v in details.values() if v)
            line = str(latest["summary"]) + (f"（{detail}）" if detail else "")
            bits.append(f"最近：{line}")
    # Private outgoing messages are scoped by conversation_focus, never by
    # this global character-life summary shared with other conversations.
    return "；".join(bits)


def add_event(data: dict, kind: str, summary: str,
              details: dict | None = None, now: float | None = None) -> dict:
    now = time.time() if now is None else float(now)
    data = dict(data or seed_state(now))
    events = list(data.get("recent_events") or [])
    events.append({"kind": kind, "summary": str(summary)[:80],
                   "details": details or {}, "created": now,
                   "shared": False})
    data["recent_events"] = events[-20:]
    return data


class LifeStateStore:
    def __init__(self, db_path):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(self.path), timeout=10)
        try:
            con.execute(
                "CREATE TABLE IF NOT EXISTS life_state("
                "id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL, "
                "updated REAL NOT NULL)")
            con.commit()
        finally:
            con.close()

    def get(self, now: float | None = None) -> dict:
        con = sqlite3.connect(str(self.path), timeout=10)
        try:
            row = con.execute(
                "SELECT data FROM life_state WHERE id=1").fetchone()
            data = json.loads(row[0]) if row else seed_state(now)
            return refresh(data, now)
        finally:
            con.close()

    def save(self, data: dict, now: float | None = None) -> bool:
        now = time.time() if now is None else float(now)
        con = sqlite3.connect(str(self.path), timeout=10)
        try:
            con.execute(
                "INSERT INTO life_state(id, data, updated) VALUES(1,?,?) "
                "ON CONFLICT(id) DO UPDATE SET "
                "data=excluded.data, updated=excluded.updated",
                (json.dumps(data, ensure_ascii=False), now))
            con.commit()
            return True
        except sqlite3.Error:
            return False
        finally:
            con.close()
