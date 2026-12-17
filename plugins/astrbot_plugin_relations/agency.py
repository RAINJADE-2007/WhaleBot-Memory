"""选择：回、短回、晚点、不回；只给倾向，不直接控制发送。"""
from __future__ import annotations

import random

REPLY = "reply"
SHORT = "short"
DELAY = "delay"
SKIP = "skip"

BUSY_TEXTS = {
    "sleep": "Zzz~",
    "class": "在上课，等会儿。",
    "study": "在写作业/跑实验，晚点说。",
    "lunch": "在吃饭，等会儿。",
    "dinner": "在吃饭，等会儿。",
    "morning": "刚醒，等会儿。",
    "dorm": "在忙，等会儿。",
    "wind": "准备睡了，明天说。",
    "default": "在忙，等会儿。",
}


def decide(scene: str, life: dict | None, emotion: dict | None,
           is_at: bool = False, intent: str = "") -> str:
    if intent == "pause":
        return SKIP
    life = life or {}
    emotion = emotion or {}
    hurt = int(emotion.get("hurt") or 0)
    energy = str(life.get("energy") or "normal")
    act = life.get("activity") or {}
    kind = str(act.get("kind") or "")

    if scene != "group" and emotion.get("mood") in ("concerned", "attentive") and kind != "sleep":
        return REPLY
    if scene == "owner":
        if hurt >= 3 or energy == "low" or kind == "sleep":
            return SHORT
        return REPLY
    if scene == "group":
        return REPLY if is_at else SKIP
    if hurt >= 3:
        return SHORT
    mode = str(act.get("mode") or "")
    if kind == "sleep" or energy == "low":
        return DELAY
    if kind in ("class", "study") and mode != "slack":
        return DELAY
    return REPLY


def delayed_seconds(life: dict | None, now: float | None = None,
                    min_seconds: float = 300.0,
                    max_seconds: float = 1800.0) -> float:
    """忙完后多久补一句：睡觉不补，其余取活动剩余时间 + 一点随机。"""
    import time as _time
    now = _time.time() if now is None else float(now)
    life = life or {}
    act = life.get("activity") or {}
    if str(act.get("kind") or "") == "sleep":
        return 0.0
    base = max(0.0, float(act.get("until") or 0) - now)
    seconds = base + random.uniform(30, 150) if base > 0 else random.uniform(
        min_seconds, max_seconds)
    return max(0.0, min(float(max_seconds), max(float(min_seconds), seconds)))


def busy_text(life: dict | None, overrides: dict | None = None) -> str:
    life = life or {}
    act = life.get("activity") or {}
    kind = str(act.get("kind") or "default")
    table = dict(BUSY_TEXTS)
    table.update(overrides or {})
    return str(table.get(kind) or table.get("default") or "在忙，等会儿。")


def render(action: str) -> str:
    return {
        REPLY: "正常回。",
        SHORT: "回短一点。",
        DELAY: "可以晚点回，或者先回一句在忙。",
        SKIP: "不关己，可以不回。",
    }.get(action, "正常回。")
