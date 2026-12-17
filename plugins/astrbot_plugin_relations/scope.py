"""隐私分层 C：把一句话/一段文本归到 global/social/personal/owner。

纯逻辑，不 import astrbot，也不碰数据库；P1 ContextBuilder 先用它做只读过滤。
"""
from __future__ import annotations

import re

GLOBAL = "global_public"
SOCIAL = "social_public"
PERSONAL = "personal_private"
OWNER = "owner_private"

PRIORITY = {GLOBAL: 0, SOCIAL: 1, PERSONAL: 2, OWNER: 3}

OWNER_MARKERS = (
    "OWNER_ID_NOT_CONFIGURED", "示例主人", "主人让我", "主人转告", "主人安排",
    "主人的任务", "转述任务", "主人的私事",
)

PERSONAL_MARKERS = (
    "心情", "难过", "生气", "烦", "焦虑", "抑郁", "哭", "没考好",
    "生病", "医院", "吃药", "怀孕", "自杀", "体检",
    "喜欢谁", "暗恋", "前任", "恋人", "男朋友", "女朋友", "对象",
    "分手", "吵架", "家里", "父母", "爸爸", "妈妈", "父亲", "母亲",
    "哥哥", "姐姐", "弟弟", "妹妹", "老公", "老婆", "家庭",
    "地址", "住址", "住在", "住哪", "小区", "门牌",
    "工资", "欠", "转账", "余额", "银行卡", "密码", "验证码", "钱",
    "秘密", "不要提", "别问", "身份证", "护照", "电话", "手机号",
)

SOCIAL_MARKERS = (
    "同学", "朋友", "同事", "室友", "邻居", "老师",
    "准备考试", "在忙", "最近在学", "在学车",
)

GLOBAL_MARKERS = (
    "学生", "大学", "专业", "上班", "职业", "读研", "高中",
    "兴趣", "看小说", "打游戏", "听歌", "说话简短", "客气",
)


def _has(text: str, markers) -> bool:
    low = text.lower()
    return any(str(m).lower() in low for m in markers)


def clause_scope(text: str, default: str = PERSONAL) -> str:
    """单分句判定；不确定时归 default（默认 personal，fail closed）。"""
    text = str(text or "").strip()
    if not text:
        return default
    if _has(text, OWNER_MARKERS):
        return OWNER
    if _has(text, PERSONAL_MARKERS):
        return PERSONAL
    if _has(text, SOCIAL_MARKERS):
        return SOCIAL
    if _has(text, GLOBAL_MARKERS):
        return GLOBAL
    return default


def classify_scope(text: str, default: str = PERSONAL) -> str:
    """按标点切分，取最高层；混合句不会把 personal 半句降级。"""
    text = str(text or "").strip()
    if not text:
        return default
    parts = [p.strip() for p in re.split(r"[，,。；;、！!？?\n]+", text)
             if p.strip()]
    if not parts:
        return default
    scope = None
    for part in parts:
        cur = clause_scope(part, default)
        if scope is None or PRIORITY[cur] > PRIORITY[scope]:
            scope = cur
    return scope or default


def visible_scopes(is_owner: bool = False, is_self: bool = False,
                   is_group: bool = False) -> set[str]:
    if is_owner:
        return {GLOBAL, SOCIAL, PERSONAL, OWNER}
    if is_group:
        return {GLOBAL}
    if is_self:
        return {GLOBAL, SOCIAL, PERSONAL}
    return {GLOBAL, SOCIAL}


def visible(scope: str, is_owner: bool = False, is_self: bool = False,
            is_group: bool = False) -> bool:
    return scope in visible_scopes(is_owner, is_self, is_group)


def filter_items(items, is_owner: bool = False, is_self: bool = False,
                 is_group: bool = False, scope_key: str = "scope"):
    allowed = visible_scopes(is_owner, is_self, is_group)
    return [item for item in (items or [])
            if item.get(scope_key, PERSONAL) in allowed]


def rank(scope: str) -> int:
    return PRIORITY.get(scope, PRIORITY[PERSONAL])
