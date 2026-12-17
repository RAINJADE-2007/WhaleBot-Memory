"""话轮策略：主人立即回、好友短缓冲、群聊不 @ 不回。

P2 先只记日志，不真正延迟。
"""
from __future__ import annotations

import time
import inspect


def is_addressed_to_bot(event) -> bool:
    """Accept explicit wake signals or a platform mention of this bot."""
    for name in ("is_at_or_wake_command", "is_at_bot"):
        value = getattr(event, name, False)
        if callable(value) and not inspect.iscoroutinefunction(value):
            try:
                value = value()
            except (AttributeError, TypeError):
                continue
        if value is True:
            return True
    raw = getattr(getattr(event, "message_obj", None), "raw_message", None)
    raw = raw if isinstance(raw, dict) else {}
    bot_id = raw.get("self_id") or getattr(getattr(event, "message_obj", None), "self_id", "")
    if bot_id is None or not str(bot_id).strip():
        return False
    parts = raw.get("message")
    if not isinstance(parts, (list, tuple)):
        get_messages = getattr(event, "get_messages", None)
        parts = get_messages() if callable(get_messages) else ()
    for part in parts:
        if not isinstance(part, dict):
            if type(part).__name__.lower() == "at" and str(getattr(part, "qq", "")) == str(bot_id):
                return True
            continue
        if part.get("type") != "at":
            continue
        fields = part.get("data") or part
        if isinstance(fields, dict) and str(fields.get("qq")) == str(bot_id):
            return True
    return False

REPLY_NOW = "reply_now"
BUFFER = "buffer"
SKIP = "skip"

QUESTION_WORDS = ("吗", "？", "?", "怎么", "为什么", "哪", "谁",
                  "多少", "是不是", "能不能", "要不要", "有没有",
                  "人呢", "在哪", "干嘛")

CONTINUATION_CUES = ("还有", "而且", "然后", "以及", "另外", "顺便",
                     "就是", "但是", "不过", "所以", "因为", "如果",
                     "其实", "那个", "的话")


def is_question(text: str) -> bool:
    text = str(text or "")
    return any(w in text for w in QUESTION_WORDS)


def decide(scene: str, text: str, is_at: bool = False, gap: float = 999.0,
           pending: int = 0, buffer_seconds: float = 2.0,
           group_require_at: bool = True) -> str:
    scene = str(scene or "friend")
    if scene == "owner":
        return REPLY_NOW
    if scene == "group":
        if group_require_at and not is_at:
            return SKIP
        return REPLY_NOW
    if is_at or is_question(text):
        return REPLY_NOW
    if gap < max(0.0, float(buffer_seconds)):
        return BUFFER
    return REPLY_NOW


def is_exact_cue(text: str, cues=None) -> bool:
    """整条消息只有「还有」这类连接词，才算未完成前缀。"""
    text = str(text or "").strip().rstrip("。！!？?，,、 ")
    if not text:
        return False
    cues = cues or CONTINUATION_CUES
    return text in {str(c).strip() for c in cues if str(c).strip()}


def is_continuation(text: str, cues=None) -> bool:
    """消息以未完成连接词结尾，才值得等窗口。"""
    text = str(text or "").strip().rstrip("。！!？?，,、 ")
    if not text:
        return False
    cues = cues or CONTINUATION_CUES
    return any(text.endswith(str(c).strip()) for c in cues if str(c).strip())


def merge_texts(texts) -> str:
    out = []
    seen = set()
    for text in texts or []:
        text = str(text or "").strip()
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return " ".join(out)


class TurnTracker:
    """内存态：按 umo 记最后一次时间和待合并文本，只用于日志/dry-run。"""

    def __init__(self, buffer_seconds: float = 2.0,
                 group_require_at: bool = True):
        self.buffer_seconds = max(0.0, float(buffer_seconds))
        self.group_require_at = bool(group_require_at)
        self.last: dict[str, float] = {}
        self.pending: dict[str, list[str]] = {}

    def feed(self, scene: str, umo: str, text: str, is_at: bool = False,
             now: float | None = None) -> dict:
        now = time.time() if now is None else float(now)
        gap = now - self.last.get(umo, 0.0) if umo in self.last else 999.0
        pending = list(self.pending.get(umo) or [])
        total = len(pending) + 1
        action = decide(scene, text, is_at=is_at, gap=gap,
                        pending=len(pending),
                        buffer_seconds=self.buffer_seconds,
                        group_require_at=self.group_require_at)
        if action == BUFFER:
            pending.append(str(text or "").strip())
            self.pending[umo] = pending
            merged = ""
        else:
            merged = merge_texts(pending + [text])
            self.pending.pop(umo, None)
        self.last[umo] = now
        return {"action": action, "gap": round(gap, 2),
                "count": total, "merged": merged}
