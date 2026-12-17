"""P3 表情包：把「社交动作」映射到现有分类，并审计标签覆盖。

不直接改第三方 meme_manager；先做策略层和审计，避免盲改 579 张图。
"""
from __future__ import annotations

ACTIONS = {
    "greet": "打招呼",
    "goodwill": "示好",
    "coquetry": "撒娇",
    "complain": "吐槽",
    "tease": "损人",
    "counter": "反击",
    "perfunctory": "敷衍",
    "smug": "得意",
    "close": "收尾",
}

# 现有分类 -> 主动作 / 次动作
CATEGORY_ACTIONS = {
    "morning": ("greet",),
    "reply": ("perfunctory", "greet"),
    "like": ("goodwill", "coquetry"),
    "happy": ("goodwill", "smug"),
    "meow": ("coquetry", "goodwill"),
    "shy": ("coquetry",),
    "color": ("coquetry",),
    "sad": ("complain",),
    "sigh": ("complain", "perfunctory"),
    "confused": ("complain",),
    "cpu": ("complain",),
    "fool": ("tease", "counter"),
    "baka": ("tease", "perfunctory"),
    "see": ("smug", "tease"),
    "angry": ("counter", "complain"),
    "sleep": ("close",),
    "work": ("close", "smug"),
    "affection": ("goodwill", "coquetry"),
    "food": ("goodwill", "close"),
    "tech": ("complain", "smug"),
    "portrait": ("perfunctory", "goodwill"),
    "greeting": ("greet",),
    "money": ("smug", "complain"),
    "teasing": ("tease", "counter"),
}

ACTION_KEYWORDS = {
    "greet": ("早", "晚安", "你好", "在吗", "哈喽", "hello"),
    "goodwill": ("谢谢", "喜欢", "可爱", "夸", "抱抱", "摸摸", "辛苦"),
    "coquetry": ("哼", "才不", "讨厌", "撒娇", "不要嘛", "人家"),
    "complain": ("累", "烦", "难过", "无语", "服了", "崩溃", "不想"),
    "tease": ("哈哈", "笨蛋", "笑死", "就这", "菜", "傻"),
    "counter": ("你才", "滚", "别烦", "挑衅", "来啊", "闭嘴"),
    "perfunctory": ("嗯", "哦", "行", "随便", "知道了", "好吧"),
    "smug": ("厉害", "我赢", "当然", "得意", "小看我"),
    "close": ("睡了", "晚安", "先这样", "走了", "下次", "拜拜"),
}

TAG_KEYWORDS = {
    "greet": ("早安", "晚安", "打招呼", "你好", "挥手"),
    "goodwill": ("爱心", "喜欢", "夸", "摸头", "抱", "感谢"),
    "coquetry": ("撒娇", "害羞", "脸红", "猫耳", "卖萌", "嘟嘴"),
    "complain": ("委屈", "哭", "叹气", "无语", "累", "烦", "崩溃"),
    "tease": ("嘲笑", "损", "指人", "得意", "坏笑", "看戏"),
    "counter": ("生气", "握拳", "举刀", "翻白眼", "威胁", "瞪"),
    "perfunctory": ("面无表情", "敷衍", "哦", "嗯", "摊手"),
    "smug": ("得意", "胜利", "握拳", "骄傲", "炫耀"),
    "close": ("晚安", "睡觉", "下班", "收工", "拜拜", "离开"),
}


def infer_action(text: str, is_question: bool = False) -> str:
    text = str(text or "").strip()
    if not text:
        return "perfunctory"
    for action in ("close", "counter", "complain", "coquetry",
                   "goodwill", "tease", "smug", "greet"):
        if any(k in text for k in ACTION_KEYWORDS[action]):
            return action
    if is_question:
        return "complain"
    if len(text) <= 3 and any(k in text for k in ("嗯", "哦", "行", "好")):
        return "perfunctory"
    return "perfunctory"


def categories_for(action: str) -> list[str]:
    return [category for category, actions in CATEGORY_ACTIONS.items()
            if action in actions]


def tag_score(tags, action: str) -> int:
    low = " ".join(str(t) for t in (tags or []))
    return sum(1 for k in TAG_KEYWORDS.get(action, ()) if k in low)


def best_action(tags) -> tuple[str, int]:
    best, score = "perfunctory", 0
    for action in ACTIONS:
        s = tag_score(tags, action)
        if s > score:
            best, score = action, s
    return best, score


def audit_images(images) -> dict:
    total = 0
    no_match = 0
    by_action = {a: 0 for a in ACTIONS}
    mismatches = []
    for image in images or []:
        tags = image.get("tags") or []
        category = str(image.get("category") or "")
        action, score = best_action(tags)
        total += 1
        if score == 0:
            no_match += 1
            continue
        by_action[action] += 1
        mapped = CATEGORY_ACTIONS.get(category, ())
        if action not in mapped:
            mismatches.append({
                "path": image.get("path") or image.get("id"),
                "category": category,
                "action": action,
                "score": score,
                "tags": tags[:8],
            })
    return {"total": total, "no_match": no_match,
            "by_action": by_action, "mismatches": mismatches[:50],
            "mismatch_count": len(mismatches)}
