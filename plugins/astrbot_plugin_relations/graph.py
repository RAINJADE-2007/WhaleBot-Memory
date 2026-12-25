"""人际关系图内核：只依赖标准库，不 import astrbot，方便本地单测。

存储：plugin_data/relations/graph.db

三张核心表：
    persons       人。qq 可空——「小明」在没有对上 QQ 之前只是一个名字节点
    edges         关系边 (a 的 rel 是 b)，对称关系会按 id 排序后只存一条
    edge_sources  这条边是谁、在哪个会话、什么时候说的

为什么来源要单拎一张表：同一条边可能 A 说过、B 也说过，也可能先私聊说、
后来在群里又说了一遍。合并成一行会把「谁能看见」的信息覆盖掉，于是要么
漏注入、要么串号。来源表只追加，不覆盖。

对外：
    GraphStore          人/边的存取、可见性过滤、打分、渲染、绑定、导入
    read_conversations  只读 AstrBot 的 data_v4.db，取某会话最近几轮
    parse_relations     把模型返回的 JSON 洗成关系列表
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path

try:
    from .episode_memory import EpisodeMemoryMixin, migrate_memory, episode_reference
    from .profile_memory import ProfileMemoryMixin, migrate_profiles
except ImportError:
    from episode_memory import EpisodeMemoryMixin, migrate_memory, episode_reference
    from profile_memory import ProfileMemoryMixin, migrate_profiles

DAY = 86400.0


def _fmt_time(ts) -> str:
    try:
        return time.strftime("%m月%d日 %H:%M", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return ""

# 注入块的开头。必须和记忆插件、clock、favorite 的注入前缀一样被列进 SKIP，
# 否则下次抽取会把我们自己写的提示当成「用户说的话」再记一遍（HANDOFF §15 坑 1）。
# 这里故意沿用「（下面是你记得的」开头，记忆插件现有前缀也能兜住。
INJECT_HEAD = "（下面是你记得的关于对方人际关系"

SKIP_PREFIXES = (
    "<book_reading",
    "<conversation_focus",
    "<role_daily", "<current_world_fact",
    "<dynamic_context",
    "（现在是",
    "（下面是你记得的",          # 记忆插件 + 本插件
    "<关系备注>",
    "（这是实时查到",
    "[系统",
    "<记忆",
)

# rel -> (是否对称, 互斥类)
# 互斥类只有 romance / family：一个人不可能同时是「恋人」和「前任」，
# 也不可能同时是「父亲」和「哥哥」。同学+室友这种是可以共存的，不互斥。
RELATIONS: dict[str, tuple[bool, str]] = {
    "同学": (True, "school"),
    "同桌": (True, "school"),
    "同事": (True, "work"),
    "室友": (True, "home"),
    "邻居": (True, "home"),
    "朋友": (True, "friend"),
    "好朋友": (True, "friend"),
    "发小": (True, "friend"),
    "闺蜜": (True, "friend"),
    "兄弟": (True, "friend"),
    "姐妹": (True, "friend"),
    "网友": (True, "friend"),
    "搭子": (True, "friend"),
    "恋人": (True, "romance"),
    "前任": (True, "romance"),
    "暗恋": (False, "romance"),
    "暧昧": (True, "romance"),
    "父亲": (False, "family"),
    "母亲": (False, "family"),
    "哥哥": (False, "family"),
    "姐姐": (False, "family"),
    "弟弟": (False, "family"),
    "妹妹": (False, "family"),
    "儿子": (False, "family"),
    "女儿": (False, "family"),
    "亲戚": (True, "family"),
    "老师": (False, "work"),
    "学生": (False, "work"),
    "老板": (False, "work"),
    "下属": (False, "work"),
}

# 口语 -> 规范名。只放「和规范名不同」的写法。
REL_ALIASES: dict[str, str] = {
    "舍友": "室友", "同寝": "室友", "同宿舍": "室友",
    "哥们": "兄弟", "好哥们": "兄弟", "好兄弟": "兄弟", "死党": "闺蜜",
    "老铁": "朋友", "铁子": "朋友", "基友": "朋友",
    "青梅竹马": "发小",
    "学长": "同学", "学姐": "同学", "学弟": "同学", "学妹": "同学",
    "师兄": "同学", "师姐": "同学", "师弟": "同学", "师妹": "同学",
    "对象": "恋人", "男朋友": "恋人", "女朋友": "恋人", "女友": "恋人",
    "男友": "恋人", "老婆": "恋人", "老公": "恋人", "媳妇": "恋人",
    "男票": "恋人", "女票": "恋人",
    "爱人": "恋人", "情侣": "恋人", "在一起": "恋人",
    "前男友": "前任", "前女友": "前任", "前妻": "前任", "前夫": "前任",
    "前对象": "前任",
    "喜欢的人": "暗恋", "暗恋对象": "暗恋",
    "爸爸": "父亲", "老爸": "父亲", "爹": "父亲",
    "妈妈": "母亲", "老妈": "母亲", "娘": "母亲",
    "哥": "哥哥", "姐": "姐姐", "弟": "弟弟", "妹": "妹妹",
    "导师": "老师", "师父": "老师", "师傅": "老师", "班主任": "老师",
    "徒弟": "学生",
    "领导": "老板", "上司": "老板", "员工": "下属",
}

_REL_KEYS_BY_LEN = sorted(set(RELATIONS) | set(REL_ALIASES), key=len, reverse=True)
_RELATION_WORD = "(?P<term>" + "|".join(map(re.escape, _REL_KEYS_BY_LEN)) + ")"
_QUOTED_CLAIM = re.compile(r'“[^”]*(?:”|$)|「[^」]*(?:」|$)|『[^』]*(?:』|$)|"[^"]*(?:"|$)|‘[^’]*(?:’|$)')
_UNASSERTED_CLAIM = re.compile(r"如果|假[如设装]|要是|但愿|希望|可能|也许|或许|好像|想象|开玩笑|举例|打比方|听说|据说|未必|不确定|不知道|难道|是不是|[？?]|[吗么][。；;]?$")
_REPORTED_CLAIM = re.compile(r"说|告诉|声称|表示|提到|转述|写道")


def _direct_relation_assertion(text, quote, names, rel, op):
    """Accept explicit first-person assertions; extracted substrings alone cannot assign a speaker."""
    start = text.find(quote)
    if start < 0 or text.find(quote, start + 1) >= 0 or not names:
        return False
    end = start + len(quote)
    if any(m.start() < end and start < m.end() for m in _QUOTED_CLAIM.finditer(text)):
        return False
    person = "(?:" + "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) + ")"
    pair = f"(?:我(?:和|跟|与){person}|{person}(?:和|跟|与)我)"
    verb = r"(?:不再是|不是|并非|不算|已经不是)" if op == "remove" else r"(?:就是|是|算是)"
    templates = [
        rf"{person}{verb}我(?:的)?{_RELATION_WORD}",
        rf"{pair}{verb}{_RELATION_WORD}",
    ]
    if op == "add":
        templates.append(rf"我(?:的)?{_RELATION_WORD}(?:叫|就是|是)?{person}")
    elif rel_class(rel) in ("romance", "friend"):
        ending = r"分手|分了|离婚" if rel_class(rel) == "romance" else r"绝交|断交"
        templates.append(rf"{pair}(?:已经|早就|上个月|昨天|今天|刚刚|刚)?(?P<ending>{ending})")

    for sentence in re.finditer(r"[^。！？!?；;\n]+[。！？!?；;]?", text):
        if sentence.end() <= start or sentence.start() >= end or _UNASSERTED_CLAIM.search(sentence[0]):
            continue
        for part in re.finditer(r"[^，,。！？!?；;\n]+", sentence[0]):
            offset = sentence.start() + part.start()
            if offset >= end or offset + len(part[0]) <= start:
                continue
            if _REPORTED_CLAIM.search(sentence[0][:part.start()]):
                continue
            for template in templates:
                match = re.match(r"\s*(?:(?:其实|现在|目前|当时|今天|昨天|最近|对了)\s*)*" + template, part[0])
                if not match:
                    continue
                term = match.groupdict().get("term") or match.groupdict().get("ending")
                clipped = text[max(start, offset + match.start()):min(end, offset + match.end())]
                if term not in clipped or not any(n in clipped for n in names):
                    continue
                if "term" in match.groupdict() and REL_ALIASES.get(term, term) != rel:
                    continue
                if "ending" in match.groupdict() and not re.fullmatch(
                    r"\s*(?:了|啦)?(?:啊|呀|哦|呢)?\s*", part[0][match.end():]
                ):
                    continue
                # “小黎是我室友小夏的哥哥” does not make 小黎 my roommate.
                if re.match(r"^[\u3400-\u9fff]{0,5}的(?:同学|同事|室友|朋友|哥哥|姐姐|弟弟|妹妹|父亲|母亲)", part[0][match.end():]):
                    continue
                return True
    return False

# 反向称谓：A 说「B 是我哥哥」，B 说「A 是我弟弟/妹妹」是一致的，
# 不能因为字面不同就标成分歧。
RECIPROCAL: dict[str, set[str]] = {
    "哥哥": {"弟弟", "妹妹"},
    "姐姐": {"弟弟", "妹妹"},
    "弟弟": {"哥哥", "姐姐"},
    "妹妹": {"哥哥", "姐姐"},
    "父亲": {"儿子", "女儿"},
    "母亲": {"儿子", "女儿"},
    "儿子": {"父亲", "母亲"},
    "女儿": {"父亲", "母亲"},
    "老师": {"学生"},
    "学生": {"老师"},
    "老板": {"下属"},
    "下属": {"老板"},
}

# 只把「高置信度矛盾」标成分歧，避免把「暗恋/前任可以同时存在」这种
# 误判成冲突。亲属类见 _relation_conflict。
ROMANCE_CONFLICTS = {
    frozenset(("恋人", "前任")),
    frozenset(("恋人", "暗恋")),
    frozenset(("恋人", "暧昧")),
}

# 这些「名字」指向不了具体的人，抽到也没用
GENERIC_NAMES = {
    "他", "她", "它", "他们", "她们", "对方", "那个人", "有人", "别人",
    "我", "你", "您", "大家", "自己",
    "朋友", "同学", "同事", "室友", "对象", "男朋友", "女朋友", "男友", "女友",
    "老公", "老婆", "家人", "家里人", "亲戚", "老师", "老板", "领导",
    "哥", "姐", "弟", "妹", "前任", "恋人", "伴侣", "另一半",
    "大肥鱼", "肥鱼", "机器人", "bot",
}

_QQ_RE = re.compile(r"\d{5,12}")
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.M)
_CJK = re.compile(r"[\u4e00-\u9fff]+")
_LATIN = re.compile(r"[a-z][a-z0-9_+-]{1,}")

SCHEMA = """
CREATE TABLE IF NOT EXISTS persons (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    qq        TEXT,
    name      TEXT NOT NULL,
    created   REAL NOT NULL,
    last_seen REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_person_qq ON persons(qq) WHERE qq IS NOT NULL;

-- 名字单独一张表：一个人可以有多个外号，一个名字也只能指向一个人，
-- 这样「小明」在没对上 QQ 之前和之后都能被精确查回来。
CREATE TABLE IF NOT EXISTS person_names (
    person_id INTEGER NOT NULL,
    name      TEXT NOT NULL,
    UNIQUE(name)
);
CREATE INDEX IF NOT EXISTS idx_pname_pid ON person_names(person_id);

-- 人物卡：summary / style / recent / boundaries / rumors 存在 data(JSON) 里。
-- 和关系边分开：卡是「这个人是什么样」，边是「这个人和谁是什么关系」。
CREATE TABLE IF NOT EXISTS profiles (
    person_id INTEGER PRIMARY KEY,
    data      TEXT NOT NULL,
    updated   REAL NOT NULL,
    pinned    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS edges (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    a_id       INTEGER NOT NULL,
    b_id       INTEGER NOT NULL,
    rel        TEXT NOT NULL,
    confidence INTEGER NOT NULL DEFAULT 3,
    disputed   INTEGER NOT NULL DEFAULT 0,
    created    REAL NOT NULL,
    last_seen  REAL NOT NULL,
    hits       INTEGER NOT NULL DEFAULT 0,
    UNIQUE(a_id, rel, b_id)
);
CREATE INDEX IF NOT EXISTS idx_edge_a ON edges(a_id);
CREATE INDEX IF NOT EXISTS idx_edge_b ON edges(b_id);

CREATE TABLE IF NOT EXISTS edge_sources (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    edge_id   INTEGER NOT NULL,
    said_by   TEXT NOT NULL,
    scope     TEXT NOT NULL,
    source    TEXT NOT NULL,
    evidence  TEXT NOT NULL DEFAULT '',
    created   REAL NOT NULL,
    last_seen REAL NOT NULL,
    UNIQUE(edge_id, said_by, scope, source)
);
CREATE INDEX IF NOT EXISTS idx_src_edge ON edge_sources(edge_id);
CREATE INDEX IF NOT EXISTS idx_src_said ON edge_sources(said_by, scope, source);

-- Verified automated decisions. Keep a removal receipt after the edge is gone.
CREATE TABLE IF NOT EXISTS relation_event_claims (
    event_id INTEGER NOT NULL,
    other_id INTEGER NOT NULL,
    rel TEXT NOT NULL,
    op TEXT NOT NULL,
    evidence TEXT NOT NULL,
    speaker TEXT NOT NULL,
    umo TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    source_time REAL,
    PRIMARY KEY(event_id, other_id, rel)
);

-- 群消息在 conversations 里没有发言人，只能到达时记一笔；
-- 和记忆插件各自存一份，互不依赖。
CREATE TABLE IF NOT EXISTS group_turns (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    umo     TEXT NOT NULL,
    sender  TEXT NOT NULL DEFAULT '',
    nick    TEXT NOT NULL DEFAULT '',
    text    TEXT NOT NULL,
    created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_gturn_umo ON group_turns(umo, id DESC);

CREATE TABLE IF NOT EXISTS meta (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);

-- v0.2 互动事实：只记录「发生过」，不做语义推断
CREATE TABLE IF NOT EXISTS interactions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id  INTEGER NOT NULL,
    qq         TEXT NOT NULL,
    umo        TEXT NOT NULL,
    scope      TEXT NOT NULL,
    kind       TEXT NOT NULL,
    message_id TEXT NOT NULL DEFAULT '',
    created    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_inter_person ON interactions(person_id, created DESC);
CREATE INDEX IF NOT EXISTS idx_inter_umo ON interactions(umo, created DESC);

-- 聚合计数：每条消息更新，查询 O(1)
CREATE TABLE IF NOT EXISTS person_stats (
    person_id       INTEGER PRIMARY KEY,
    seen_group      INTEGER NOT NULL DEFAULT 0,
    direct_inbound  INTEGER NOT NULL DEFAULT 0,
    bot_reply       INTEGER NOT NULL DEFAULT 0,
    mention_count   INTEGER NOT NULL DEFAULT 0,
    last_inbound    REAL,
    last_reply      REAL,
    last_group_seen REAL
);

-- 别名来源：好友备注 / 群名片 / 自我介绍 / 抽取 / 手动
CREATE TABLE IF NOT EXISTS alias_sources (
    name       TEXT NOT NULL,
    person_id  INTEGER NOT NULL,
    source     TEXT NOT NULL,
    scope      TEXT NOT NULL DEFAULT '',
    created    REAL NOT NULL,
    UNIQUE(name, person_id, source, scope)
);

-- v0.3 情景记忆：双方一起经历过的事
CREATE TABLE IF NOT EXISTS episodes (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    summary        TEXT NOT NULL,
    detail         TEXT NOT NULL DEFAULT '',
    umo            TEXT NOT NULL DEFAULT '',
    scope          TEXT NOT NULL DEFAULT 'private',
    visibility     TEXT NOT NULL DEFAULT 'private',
    participants   TEXT NOT NULL DEFAULT '[]',
    status         TEXT NOT NULL DEFAULT 'active',
    confidence     INTEGER NOT NULL DEFAULT 3,
    source_msg_ids TEXT NOT NULL DEFAULT '[]',
    created        REAL NOT NULL,
    last_verified  REAL
);
CREATE INDEX IF NOT EXISTS idx_episodes_created ON episodes(created DESC);

CREATE TABLE IF NOT EXISTS episode_persons (
    episode_id INTEGER NOT NULL,
    person_id  INTEGER NOT NULL,
    role       TEXT NOT NULL DEFAULT 'participant',
    UNIQUE(episode_id, person_id)
);
CREATE INDEX IF NOT EXISTS idx_ep_person ON episode_persons(person_id);

CREATE TABLE IF NOT EXISTS episode_evidence (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    episode_id INTEGER NOT NULL,
    quote      TEXT NOT NULL,
    umo        TEXT NOT NULL DEFAULT '',
    created    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ep_evidence ON episode_evidence(episode_id);

-- v0.4 纠错记录：谁在什么时候撤回了哪条情景
CREATE TABLE IF NOT EXISTS corrections (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    target_type TEXT NOT NULL,
    target_id   INTEGER,
    old_text    TEXT NOT NULL DEFAULT '',
    new_text    TEXT NOT NULL DEFAULT '',
    reason      TEXT NOT NULL DEFAULT '',
    source      TEXT NOT NULL DEFAULT '',
    created     REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_corrections_target ON corrections(target_type, target_id);
"""

EDGE_SELECT = """
SELECT e.id AS edge_id, e.rel, e.confidence, e.disputed, e.last_seen, e.hits,
       pa.id AS a_id, pa.name AS a_name, pa.qq AS a_qq,
       pb.id AS b_id, pb.name AS b_name, pb.qq AS b_qq
FROM edges e
JOIN persons pa ON pa.id = e.a_id
JOIN persons pb ON pb.id = e.b_id
"""

EXTRACT_SYSTEM = """你在替一个聊天机器人整理「人际关系」。读下面的对话，只记录说话人（目标）明确说出的、关于他自己和别人的关系。

只记这些种类，其他一律跳过：
亲属（父亲/母亲/哥哥/姐姐/弟弟/妹妹/儿子/女儿/亲戚）、
同学/同桌/同事/室友/邻居、朋友/好朋友/发小/闺蜜/兄弟/姐妹/网友/搭子、
恋人/前任/暗恋/暧昧、老师/学生/老板/下属。

规则：
- 关系必须带明确的人名或称呼（小明、老王、张老师），不能是「他」「那个人」「有个朋友」
- 只依据目标自己说的话，不要推断，不要把玩笑、假设、「如果」「以后想」记成现在的关系
- 机器人自己不算，不要记「和大肥鱼是朋友」
- 不要记两个人之间的关系（「小明和小红是情侣」）；只记目标和另一个人
- 一个人可以有多条关系（同学 + 室友），分开写
- 如果目标说某段关系结束了（分手、离婚、绝交、不联系了），op 写 remove
- 拿不准就不写，宁缺毋滥
- 对话里标「你」的是机器人，不是目标；「你同学」「你朋友」是在说机器人，不要记成目标的关系
- other 必须原样出现在 evidence 里；证据里没有这个名字就不要记
- evidence 抄一句原话，最多 40 个字

只输出 JSON，不要解释：
{"relations":[
  {"other":"小明","rel":"室友","confidence":5,"evidence":"我室友小明昨天又通宵"},
  {"other":"小红","rel":"前女友","op":"remove","confidence":5,"evidence":"我和小红上个月分了"}
]}
confidence：5 = 明确直说，3 = 说得比较含糊，1 = 像玩笑。
rel 只能填上面列的种类，不要自己造词。"""


EPISODE_SYSTEM = """你在替聊天机器人整理「共同经历」。读下面的对话，提取 1-3 条双方一起经历过、以后可能还要提到的事。

值得记：一起做的事、约定的时间、对方的重要进展、共同的问题和后续。
不记：寒暄、一次性情绪、没有信息量的玩笑、机器人自己的设定。

每条：
- summary：一句话，≤40 字，第三人称
- detail：补充背景，≤120 字，可空
- quote：对话里的原话，≤40 字
- participants：只写对话里出现的人名或称呼，不含机器人
- confidence：5 = 明确直说，3 = 说得模糊，1 = 像玩笑
- source_event_id：证据原话所在的 [消息编号]，必须照抄；quote必须连续原样摘自这条用户原话
- kind：experience / plan / fact / preference
- event_state：unknown / planned / ongoing / completed / cancelled，状态必须用户明确说出，不能由时间流逝推断完成
- event_time：用户原话里的时间片段，可空；不要自行换算日期
- episode_id：仅当用户明确提到事件编号或回复引用该事件原消息时，填已有事件编号；否则留空
- 只有话题相似不构成同一事件；不得将假设、提问、引用别人的话记成用户事实，不从一次情绪推断性格
- 已有事件仅作定位参考，不是新证据，不要重复抽取；不记录行动授权

没有值得记的就返回空列表。只输出 JSON，不要解释：
{"episodes":[{"summary":"对方计划周六下午看展","detail":"对方提到周六下午有空","quote":"周六下午一起去看展吧","source_event_id":123,"kind":"plan","event_state":"planned","event_time":"周六下午","participants":[],"confidence":5}]}"""


def build_episode_prompt(dialogue: str, target: str) -> str:
    return (f"对话者是「{target}」。只记录双方共同经历，或对方明确说出的重要事件。\n"
            f"对话记录：\n{dialogue}")


def parse_episodes(raw: str) -> list[dict]:
    """模型输出 -> [{summary,detail,quote,participants,confidence}]。"""
    data = _json_payload(raw)
    if isinstance(data, dict):
        items = data.get("episodes") or data.get("events") or []
    elif isinstance(data, list):
        items = data
    else:
        items = []
    if not isinstance(items, list):
        return []
    out = []
    for item in items[:3]:
        if not isinstance(item, dict):
            continue
        summary = str(item.get("summary") or item.get("text") or "").strip()[:60]
        if len(summary) < 4:
            continue
        detail = str(item.get("detail") or "").strip()[:160]
        quote = str(item.get("quote") or item.get("evidence") or "").strip()[:80]
        if not quote:
            continue
        participants = []
        for name in (item.get("participants") or []):
            name = clean_name(name)
            if name and not is_generic_name(name) and name not in participants:
                participants.append(name)
        try:
            confidence = int(item.get("confidence", 3))
        except (TypeError, ValueError):
            confidence = 3
        out.append({
            "summary": summary,
            "detail": detail,
            "quote": quote,
            "participants": participants[:5],
            "confidence": max(1, min(5, confidence)),
            **{k: item[k] for k in ('source_event_id', 'episode_id', 'kind',
                                    'event_state', 'event_time') if k in item},
        })
    return out


def build_extract_prompt(dialogue: str, target: str) -> str:
    marker = ("群聊里标了「（目标）」的那几行才是目标说的话。\n"
              if "（目标）" in dialogue else "")
    return (
        f"目标是「{target}」。只记录目标本人明确说出的、关于自己和别人的关系。\n"
        f"{marker}\n"
        f"对话记录：\n{dialogue}"
    )


# ---------------------------------------------------------------- 文本工具

def clean_name(raw) -> str:
    """把模型/用户给的称呼洗成能当节点名的样子。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    s = re.sub(r"[（(].*?[）)]", "", s).strip()       # 小明（同学） -> 小明
    s = s.strip("「」『』\"'“”‘’《》<>【】[]")
    # 「我朋友小明」这种写法把关系词剥掉，留下名字
    s = re.sub(
        r"^我的?(?:朋友|同学|同事|室友|邻居|对象|男朋友|女朋友|"
        r"哥哥|姐姐|弟弟|妹妹|哥|姐|弟|妹|老师|老板|领导)", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > 16:
        return ""
    return s


def is_generic_name(name: str) -> bool:
    return (not name) or name in GENERIC_NAMES or name in ("我", "你")


def canon_rel(raw) -> str:
    """口语关系 -> 规范关系，认不出来返回空串。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    s = re.sub(r"[\s，,。.、：:；;！!？?的]+", "", s)
    for prefix in ("是", "我的", "我"):
        if s.startswith(prefix):
            s = s[len(prefix):]
    if s.endswith("关系"):
        s = s[:-2]
    if not s:
        return ""
    if s in RELATIONS:
        return s
    if s in REL_ALIASES:
        return REL_ALIASES[s]
    for key in _REL_KEYS_BY_LEN:                      # 高中同学 / 大学室友
        if key in s:
            return REL_ALIASES.get(key, key)
    return ""


def is_symmetric(rel: str) -> bool:
    return RELATIONS.get(rel, (False, ""))[0]


def rel_class(rel: str) -> str:
    return RELATIONS.get(rel, (False, ""))[1]


def relation_conflict(e1, e2) -> bool:
    """两条边是不是「同一件事的相反说法」。

    只判 romance / family 两类高置信度矛盾：
      - 恋人 vs 前任/暗恋/暧昧
      - 亲属称谓互斥（父亲 vs 母亲、哥哥 vs 姐姐……），
        但反向称谓（哥哥 vs 弟弟/妹妹）不算冲突
    同学+室友、朋友+同事这种可以共存，不判冲突。
    """
    rel1, rel2 = e1["rel"], e2["rel"]
    cls1, cls2 = rel_class(rel1), rel_class(rel2)
    if cls1 != cls2 or cls1 not in ("romance", "family"):
        return False
    same_dir = e1["a_id"] == e2["a_id"] and e1["b_id"] == e2["b_id"]
    if is_symmetric(rel1) and is_symmetric(rel2):
        same_dir = True                      # 对称关系没有方向
    if rel1 == rel2:
        if same_dir or is_symmetric(rel1):
            return False                     # 同一句话，或者双方说法一致
        return cls1 == "family"              # 「你是我爸」+「我是你爸」不可能
    if cls1 == "romance":
        return frozenset((rel1, rel2)) in ROMANCE_CONFLICTS
    # family
    if "亲戚" in (rel1, rel2):               # 泛称可以和具体称谓共存
        return False
    if not same_dir and rel2 in RECIPROCAL.get(rel1, set()):
        return False
    return True


def grams(text: str) -> set[str]:
    """中文取字二元组，英文数字取词。打分用。"""
    text = (text or "").lower()
    out = set(_LATIN.findall(text))
    for run in _CJK.findall(text):
        if len(run) == 1:
            out.add(run)
        else:
            out.update(run[i:i + 2] for i in range(len(run) - 1))
    return out


def text_similarity(a: str, b: str) -> float:
    """粗糙的字符二元组相似度，用于情景去重。"""
    ga, gb = grams(a), grams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / max(1, len(ga | gb))


def strip_injected(text: str, prefixes: tuple[str, ...] = SKIP_PREFIXES) -> str:
    """切掉夹在用户消息后面的注入块（extra_user_content_parts 是追加的）。"""
    if not text:
        return ""
    cut = len(text)
    for p in prefixes:
        idx = text.find(p)
        if idx != -1:
            cut = min(cut, idx)
    return text[:cut].strip()


def _content_text(content) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict):
                parts.append(part.get("text") or "")
            elif isinstance(part, str):
                parts.append(part)
        return "".join(parts).strip()
    return ""


def format_dialogue(turns: list[dict]) -> str:
    return "\n".join(
        f"{'对方' if t['role'] == 'user' else '你'}：{t['text'][:300]}" for t in turns
    )


def chunk_list(items: list, size: int) -> list[list]:
    size = max(1, int(size))
    return [items[i:i + size] for i in range(0, len(items), size)]


# ---------------------------------------------------------------- JSON 解析

def _json_payload(raw: str):
    """从模型输出里抠第一个完整 JSON（兼容 ```json 围栏和前后废话）。"""
    text = _FENCE.sub("", (raw or "").strip())
    starts = [i for i in (text.find("{"), text.find("[")) if i != -1]
    decoder = json.JSONDecoder()
    for idx in sorted(starts):
        try:
            return decoder.raw_decode(text[idx:])[0]
        except json.JSONDecodeError:
            continue
    return None


def parse_json_obj(raw: str) -> dict:
    data = _json_payload(raw)
    return data if isinstance(data, dict) else {}


def parse_relations(raw: str, target_name: str = "") -> list[dict]:
    """模型输出 -> [{other, rel, confidence, op, evidence}]，脏数据直接丢。"""
    data = _json_payload(raw)
    if isinstance(data, dict):
        items = data.get("relations") or data.get("relations_list") or []
    elif isinstance(data, list):
        items = data
    else:
        items = []
    if not isinstance(items, list):
        return []

    target = clean_name(target_name)
    out = []
    for item in items[:8]:
        if not isinstance(item, dict):
            continue
        other = clean_name(item.get("other") or item.get("name") or item.get("who"))
        if not other or is_generic_name(other) or other == target:
            continue
        # 「小明和小红」是第三方关系，不是一个人的名字，v1 不自动收
        if any(sep in other for sep in ("和", "跟", "与", "、", "&")):
            continue
        rel = canon_rel(item.get("rel") or item.get("relation"))
        if not rel:
            continue
        if other.startswith("大肥鱼") or other.startswith("肥鱼"):
            continue
        op = "remove" if str(item.get("op", "")).strip().lower() in (
            "remove", "delete", "del", "结束", "删除") else "add"
        try:
            confidence = int(item.get("confidence", 3))
        except (TypeError, ValueError):
            confidence = 3
        evidence = str(item.get("evidence", "")).strip()[:80]
        out.append({
            "other": other,
            "rel": rel,
            "confidence": max(1, min(5, confidence)),
            "op": op,
            "evidence": evidence,
            **({"source_event_id": item["source_event_id"]} if "source_event_id" in item else {}),
        })
    return out


def parse_notes_data(data) -> list[dict]:
    """好友备注（friends/notes.json）-> [{qq,name,text,rels}]。

    结构没在交接文档里写死，所以两种都认：
        {"12345": "高中同学"}
        {"12345": {"name": "张三", "note": "高中同学，人不错"}}
    认不出关系的条目跳过，不抛异常。
    """
    if not isinstance(data, dict):
        return []
    out = []
    for key, value in data.items():
        qq = str(key).strip()
        if not _QQ_RE.fullmatch(qq):
            continue
        name, text = "", ""
        if isinstance(value, str):
            text = value
        elif isinstance(value, dict):
            name = str(value.get("name") or value.get("nick")
                       or value.get("nickname") or "")
            text = str(value.get("note") or value.get("tag")
                       or value.get("relation") or value.get("desc") or "")
        if not text and not name:
            continue
        rels = []
        for token in re.split(r"[，,、;；/|]+", text):
            rel = canon_rel(token)
            if rel and rel not in rels:
                rels.append(rel)
        if not rels and text:
            rel = canon_rel(text)
            if rel:
                rels.append(rel)
        if not rels:
            continue
        out.append({"qq": qq, "name": clean_name(name),
                    "text": text[:80], "rels": rels})
    return out


# ---------------------------------------------------------------- 读 AstrBot 库

def list_conversations(db_path) -> list[str]:
    path = Path(db_path)
    if not path.exists():
        return []
    try:
        uri = f"file:{path.as_posix()}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=3)
        try:
            rows = con.execute(
                "SELECT user_id FROM conversations "
                "WHERE content IS NOT NULL AND content != '' AND content != '[]'"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []
    return [str(r[0]) for r in rows if r[0]]


def read_conversations(db_path, umo: str, limit: int = 20,
                       skip: tuple[str, ...] = SKIP_PREFIXES) -> list[dict]:
    """只读 data_v4.db，取某会话最近几轮；任何异常都返回空列表。"""
    path = Path(db_path)
    if not path.exists():
        return []

    row = None
    for attempt in range(2):                    # AstrBot 可能正在写，重试一次
        try:
            uri = f"file:{path.as_posix()}?mode=ro"
            con = sqlite3.connect(uri, uri=True, timeout=3)
            try:
                row = con.execute(
                    "SELECT content FROM conversations WHERE user_id = ?", (umo,)
                ).fetchone()
            finally:
                con.close()
            break
        except sqlite3.Error:
            if attempt == 1:
                return []
            time.sleep(0.2)

    if not row or not row[0]:
        return []
    try:
        msgs = json.loads(row[0])
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(msgs, list):
        return []

    turns = []
    for msg in msgs[-limit:]:
        if not isinstance(msg, dict):
            continue
        text = strip_injected(_content_text(msg.get("content")), skip)
        if not text:
            continue
        role = "user" if msg.get("role") == "user" else "assistant"
        turns.append({"role": role, "text": text})
    return turns


# ---------------------------------------------------------------- 图

class GraphStore(ProfileMemoryMixin, EpisodeMemoryMixin):
    def __init__(self, db_path, cfg: dict | None = None):
        cfg = cfg or {}
        self.path = Path(db_path)
        self.enabled = bool(cfg.get("enabled", True))
        self.owner_qq = str(cfg.get("owner_qq") or "")
        self.owner_name = str(cfg.get("owner_name") or "主人")
        # 拼错的 share_mode 不能悄悄退化成「谁都能看」：只认 involving，其余按 self
        self.share_mode = "involving" if str(
            cfg.get("share_mode") or "self") == "involving" else "self"
        self.min_confidence = max(1, min(5, int(cfg.get("min_confidence", 3))))
        self.recall_limit = max(1, int(cfg.get("recall_limit", 5)))
        self.budget_chars = max(60, int(cfg.get("budget_chars", 300)))
        self.half_life_days = max(1.0, float(cfg.get("half_life_days", 60)))
        self.decay_days = float(cfg.get("decay_days", 120))
        self.max_edges = max(1, int(cfg.get("max_edges", 3000)))
        # 默认不按昵称合并；只有显式配置 bind_by_nick=True 或 /关系 绑定 才合并身份
        self.bind_by_nick = bool(cfg.get("bind_by_nick", False))
        self.on_error = cfg.get("on_error")
        if self.enabled:
            self._init()

    # ---------- 基础 ----------

    def _fail(self, exc: BaseException) -> None:
        if callable(self.on_error):
            self.on_error(exc)

    def _conn(self):
        conn = sqlite3.connect(str(self.path), timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _init(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = self._conn()
            try:
                if conn.execute('PRAGMA user_version').fetchone()[0] > 6:
                    raise sqlite3.DatabaseError('关系库版本高于当前插件，拒绝降级写入')
                conn.executescript(SCHEMA)
                conn.execute('BEGIN IMMEDIATE')
                # v0.1 的库没有 disputed，就地补列，别让老库加载失败
                cols = [row[1] for row in conn.execute("PRAGMA table_info(edges)")]
                if "disputed" not in cols:
                    conn.execute(
                        "ALTER TABLE edges ADD COLUMN disputed INTEGER NOT NULL DEFAULT 0")
                # v0.2：persons 补列，老库/新库都能安全升级
                pcols = [row[1] for row in conn.execute("PRAGMA table_info(persons)")]
                for col, ddl in (
                    ("first_seen", "REAL"),
                    ("last_seen_any", "REAL"),
                    ("is_friend", "INTEGER NOT NULL DEFAULT 0"),
                    ("primary_name", "TEXT"),
                ):
                    if col not in pcols:
                        conn.execute(f"ALTER TABLE persons ADD COLUMN {col} {ddl}")
                migrate_memory(conn)
                migrate_profiles(conn)
                conn.execute("PRAGMA user_version = 6")
                conn.commit()
            finally:
                conn.close()
        except (sqlite3.Error, OSError) as exc:
            self.enabled = False
            self._fail(exc)

    def _meta_get(self, key: str, default: str = "0") -> str:
        conn = self._conn()
        try:
            row = conn.execute("SELECT v FROM meta WHERE k = ?", (key,)).fetchone()
            return row["v"] if row else default
        finally:
            conn.close()

    def _meta_set(self, key: str, value: str) -> None:
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO meta(k, v) VALUES(?, ?) "
                "ON CONFLICT(k) DO UPDATE SET v = excluded.v", (key, value))
            conn.commit()
        finally:
            conn.close()

    def get_flag(self, key: str) -> bool:
        try:
            return self._meta_get(key, "") == "1"
        except sqlite3.Error as exc:
            self._fail(exc)
            return False

    def set_flag(self, key: str) -> None:
        try:
            self._meta_set(key, "1")
        except sqlite3.Error as exc:
            self._fail(exc)

    def due(self, key: str, every: int | None = None) -> bool:
        n_every = int(every if every is not None else 8)
        if not self.enabled or n_every <= 0:
            return False
        try:
            n = int(self._meta_get(f"turns:{key}")) + 1
            self._meta_set(f"turns:{key}", str(n))
            return n % n_every == 0
        except (sqlite3.Error, ValueError) as exc:
            self._fail(exc)
            return False

    def due_warm(self, key: str, every: int, warmup: int = 0) -> bool:
        """新人的第 warmup 条消息先抽一次，之后回到 every 的正常节奏。

        只用一个计数器，避免「已抽过但没到 8 条」的状态分叉。
        """
        n_every = int(every)
        if not self.enabled or n_every <= 0:
            return False
        warm = max(0, int(warmup))
        try:
            n = int(self._meta_get(f"turns:{key}")) + 1
            self._meta_set(f"turns:{key}", str(n))
            if warm and n <= warm:
                return n == warm
            return n % n_every == 0
        except (sqlite3.Error, ValueError) as exc:
            self._fail(exc)
            return False

    # ---------- 人 ----------

    def _add_name(self, conn, person_id: int, name: str) -> bool:
        name = clean_name(name)
        if not name:
            return False
        try:
            conn.execute(
                "INSERT OR IGNORE INTO person_names(person_id, name) VALUES(?, ?)",
                (person_id, name))
            return True
        except sqlite3.IntegrityError:
            return False

    def _adopt_name(self, conn, person_id: int, name: str, *,
                    merge_orphan: bool = True) -> bool:
        """给有 QQ 的人加名字；只有显式允许时才把空 QQ 节点并进来。"""
        name = clean_name(name)
        if not name:
            return False
        row = conn.execute(
            "SELECT person_id FROM person_names WHERE name = ?", (name,)
        ).fetchone()
        if row and int(row["person_id"]) != int(person_id):
            owner = conn.execute(
                "SELECT id, qq FROM persons WHERE id = ?",
                (row["person_id"],)).fetchone()
            if owner and not owner["qq"]:
                if not merge_orphan:
                    return False             # 默认不按昵称合并；等显式绑定确认
                self._merge(conn, int(owner["id"]), int(person_id))
            else:
                return False                 # 不抢另一个真人的名字
        conn.execute(
            "INSERT OR IGNORE INTO person_names(person_id, name) VALUES(?, ?)",
            (person_id, name))
        return True

    def _person_by_qq(self, conn, qq: str):
        return conn.execute(
            "SELECT id, qq, name FROM persons WHERE qq = ?", (qq,)).fetchone()

    def _person_by_name(self, conn, name: str):
        return conn.execute(
            "SELECT p.id, p.qq, p.name FROM persons p "
            "JOIN person_names n ON n.person_id = p.id WHERE n.name = ?",
            (name,)).fetchone()

    def touch_person(self, qq: str, nick: str = "") -> int | None:
        """消息发送者：有 QQ 就一定有节点；昵称先到/后到都能补上。"""
        qq = str(qq or "").strip()
        if not qq:
            return None
        name = clean_name(nick)
        now = time.time()
        conn = self._conn()
        try:
            row = self._person_by_qq(conn, qq)
            if row:
                pid = row["id"]
                if name:
                    self._adopt_name(conn, pid, name,
                                     merge_orphan=self.bind_by_nick)
                    # 之前只有 QQ 号当名字，现在有昵称了就换掉
                    if _QQ_RE.fullmatch(str(row["name"] or "")):
                        conn.execute("UPDATE persons SET name = ? WHERE id = ?",
                                     (name, pid))
                conn.execute("UPDATE persons SET last_seen = ? WHERE id = ?", (now, pid))
                conn.commit()
                return pid

            # 仅显式开启 bind_by_nick 时，才把同名、还没 QQ 的孤儿节点并到当前 QQ；
            # 默认关闭，避免同名/改名把不同人合并；需要时用 /关系 绑定 显式确认。
            if name and self.bind_by_nick:
                orphan = self._person_by_name(conn, name)
                if orphan and orphan["qq"] is None:
                    conn.execute(
                        "UPDATE persons SET qq = ?, name = ?, last_seen = ? WHERE id = ?",
                        (qq, name, now, orphan["id"]))
                    conn.commit()
                    return orphan["id"]

            cur = conn.execute(
                "INSERT INTO persons(qq, name, created, last_seen) VALUES(?, ?, ?, ?)",
                (qq, name or qq, now, now))
            pid = int(cur.lastrowid)
            # 没有昵称时把 QQ 也当名字登记，否则 /关系 查 <QQ> 查不回来
            self._adopt_name(conn, pid, name or qq,
                             merge_orphan=self.bind_by_nick)
            conn.commit()
            return pid
        except sqlite3.IntegrityError as exc:
            conn.rollback()
            # 并发下 QQ 可能刚被别人插进去，再查一次
            conn2 = self._conn()
            try:
                row = self._person_by_qq(conn2, qq)
                return int(row["id"]) if row else None
            finally:
                conn2.close()
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return None
        finally:
            conn.close()

    # ---------- 互动事实（Phase 1） ----------

    def _stats(self, conn, person_id: int) -> dict:
        row = conn.execute(
            "SELECT * FROM person_stats WHERE person_id = ?", (person_id,)
        ).fetchone()
        return dict(row) if row else {}

    def touch_inbound(self, qq: str, nick: str = "", umo: str = "",
                      scope: str = "private", message_id: str = "") -> bool:
        """记一条「这个人找过 bot」。纯写，不调模型。"""
        qq = str(qq or "").strip()
        if not self.enabled or not qq or scope not in ("private", "group"):
            return False
        pid = self.touch_person(qq, nick)
        if not pid:
            return False
        now = time.time()
        private = 1 if scope == "private" else 0
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO interactions(person_id, qq, umo, scope, kind, "
                "message_id, created) VALUES(?,?,?,?,?,?,?)",
                (pid, qq, str(umo or ""), scope, "inbound",
                 str(message_id or ""), now))
            conn.execute(
                "INSERT INTO person_stats(person_id, seen_group, direct_inbound, "
                "bot_reply, mention_count, last_inbound, last_reply, last_group_seen) "
                "VALUES(?,?,?,0,0,?,NULL,?) "
                "ON CONFLICT(person_id) DO UPDATE SET "
                "seen_group = seen_group + excluded.seen_group, "
                "direct_inbound = direct_inbound + excluded.direct_inbound, "
                "last_inbound = excluded.last_inbound, "
                "last_group_seen = COALESCE(excluded.last_group_seen, "
                "last_group_seen)",
                (pid, 0 if private else 1, private, now,
                 None if private else now))
            conn.execute(
                "UPDATE persons SET last_seen_any = ?, "
                "first_seen = COALESCE(first_seen, created) WHERE id = ?",
                (now, pid))
            conn.commit()
            return True
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return False
        finally:
            conn.close()

    def touch_reply(self, qq: str, umo: str = "") -> bool:
        """记一条「bot 回过这个人」。群聊容易把整群回复算到个人，调用方要挡。"""
        qq = str(qq or "").strip()
        if not self.enabled or not qq:
            return False
        pid = self.touch_person(qq)
        if not pid:
            return False
        now = time.time()
        scope = "group" if "GroupMessage" in (umo or "") else "private"
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO interactions(person_id, qq, umo, scope, kind, "
                "message_id, created) VALUES(?,?,?,?,?,?,?)",
                (pid, qq, str(umo or ""), scope, "bot_reply", "", now))
            conn.execute(
                "INSERT INTO person_stats(person_id, bot_reply, last_reply) "
                "VALUES(?,1,?) ON CONFLICT(person_id) DO UPDATE SET "
                "bot_reply = bot_reply + 1, last_reply = excluded.last_reply",
                (pid, now))
            conn.commit()
            return True
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return False
        finally:
            conn.close()

    def touch_mention(self, qq: str, umo: str = "") -> bool:
        """记一条「这个名字在消息里被提到」。"""
        qq = str(qq or "").strip()
        if not self.enabled or not qq:
            return False
        pid = self.touch_person(qq)
        if not pid:
            return False
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO interactions(person_id, qq, umo, scope, kind, "
                "message_id, created) VALUES(?,?,?,?,?,?,?)",
                (pid, qq, str(umo or ""), "private", "mention", "",
                 time.time()))
            conn.execute(
                "INSERT INTO person_stats(person_id, mention_count) VALUES(?,1) "
                "ON CONFLICT(person_id) DO UPDATE SET "
                "mention_count = mention_count + 1", (pid,))
            conn.commit()
            return True
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return False
        finally:
            conn.close()

    def sync_friends(self, friends) -> int:
        """把 NapCat 好友列表同步成 is_friend/primary_name；空列表不动库。"""
        if not self.enabled or not friends:
            return 0
        rows = []
        for f in friends:
            if not isinstance(f, dict):
                continue
            qq = str(f.get("user_id") or f.get("qq") or "").strip()
            if not qq:
                continue
            nickname = str(f.get("nickname") or "").strip()
            remark = str(f.get("remark") or "").strip()
            nick = remark or nickname
            pid = self.touch_person(qq, nickname)
            if pid and nick and nick != nickname:
                pid = self.touch_person(qq, nick) or pid
            if pid:
                rows.append((clean_name(nick) or None, pid))
        if not rows:
            return 0
        conn = self._conn()
        try:
            conn.execute("UPDATE persons SET is_friend = 0 WHERE qq IS NOT NULL")
            conn.executemany(
                "UPDATE persons SET is_friend = 1, primary_name = ? WHERE id = ?",
                rows)
            conn.commit()
            return len(rows)
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return 0
        finally:
            conn.close()

    def interaction_summary(self, qq: str):
        qq = str(qq or "").strip()
        if not self.enabled or not qq:
            return None
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT p.id, p.qq, p.name, p.primary_name, p.is_friend, "
                "COALESCE(s.seen_group, 0) AS seen_group, "
                "COALESCE(s.direct_inbound, 0) AS direct_inbound, "
                "COALESCE(s.bot_reply, 0) AS bot_reply, "
                "COALESCE(s.mention_count, 0) AS mention_count, "
                "s.last_inbound, s.last_reply, s.last_group_seen "
                "FROM persons p LEFT JOIN person_stats s ON s.person_id = p.id "
                "WHERE p.qq = ?", (qq,)).fetchone()
            return dict(row) if row else None
        except sqlite3.Error as exc:
            self._fail(exc)
            return None
        finally:
            conn.close()

    def friend_tiers(self, owner_qq: str = "", close: int = 2,
                     regular: int = 4) -> dict:
        """按互动量给熟人分档：常聊 / 偶尔聊 / 普通 / 陌生。"""
        if not self.enabled:
            return {}
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT p.qq, p.is_friend, "
                "COALESCE(s.direct_inbound, 0) AS inbound, "
                "COALESCE(s.bot_reply, 0) AS replies, "
                "COALESCE(s.seen_group, 0) AS groups, "
                "COALESCE(s.last_inbound, 0) AS last "
                "FROM persons p LEFT JOIN person_stats s "
                "ON s.person_id = p.id "
                "WHERE p.qq IS NOT NULL AND p.qq != ?",
                (str(owner_qq or ""),)).fetchall()
        except sqlite3.Error as exc:
            self._fail(exc)
            return {}
        finally:
            conn.close()
        items = []
        for row in rows:
            score = (int(row["inbound"] or 0) + int(row["replies"] or 0)
                     + int(row["groups"] or 0))
            items.append((score, float(row["last"] or 0), str(row["qq"]),
                          int(row["is_friend"] or 0)))
        items.sort(key=lambda x: (x[0], x[1]), reverse=True)
        out = {}
        for idx, (score, _last, qq, is_friend) in enumerate(items):
            if idx < max(0, int(close)):
                out[qq] = "close"
            elif idx < max(0, int(close)) + max(0, int(regular)):
                out[qq] = "regular"
            elif score > 0 or is_friend:
                out[qq] = "acquaintance"
            else:
                out[qq] = "stranger"
        return out

    def interaction_line(self, qq: str, viewer_qq: str = "") -> str:
        """给注入用的一句硬事实；没有互动记录就返回空串。"""
        info = self.interaction_summary(qq)
        if not info:
            return ""
        direct = int(info.get("direct_inbound") or 0)
        group = int(info.get("seen_group") or 0)
        reply = int(info.get("bot_reply") or 0)
        if not (direct or group or reply):
            return ""
        name = info.get("primary_name") or info.get("name") or qq
        self_view = str(qq) == str(viewer_qq or "")
        parts = []
        if self_view:
            if direct:
                parts.append(f"你主动找过我 {direct} 次")
            if group:
                parts.append(f"你在群里说过 {group} 次话")
            if reply:
                parts.append(f"我回过你 {reply} 次")
        else:
            if direct:
                parts.append(f"「{name}」主动找过你 {direct} 次")
            elif group:
                parts.append(f"你在群里见过「{name}」发言 {group} 次")
            if reply:
                parts.append(f"你回过对方 {reply} 次")
        if info.get("is_friend"):
            parts.append("对方是你的好友")
        last = (info.get("last_inbound") or info.get("last_group_seen")
                or info.get("last_reply"))
        if last:
            parts.append(f"最近一次是 {_fmt_time(last)}")
        return "；".join(parts)

    def resolve_person(self, query: str):
        """名字/外号/QQ -> person；多人命中返回 {'ambiguous': [...]}。"""
        q = clean_name(query)
        if not q:
            return None
        conn = self._conn()
        try:
            if q.isdigit():
                row = conn.execute(
                    "SELECT id, qq, name, primary_name, is_friend FROM persons "
                    "WHERE qq = ?", (q,)).fetchone()
                return dict(row) if row else None
            row = conn.execute(
                "SELECT p.id, p.qq, p.name, p.primary_name, p.is_friend "
                "FROM persons p JOIN person_names n ON n.person_id = p.id "
                "WHERE n.name = ?", (q,)).fetchone()
            if row:
                return dict(row)
            row = conn.execute(
                "SELECT p.id, p.qq, p.name, p.primary_name, p.is_friend "
                "FROM alias_sources a JOIN persons p ON p.id = a.person_id "
                "WHERE a.name = ? ORDER BY a.created DESC LIMIT 1", (q,)).fetchone()
            if row:
                return dict(row)
            if len(q) >= 2:
                rows = conn.execute(
                    "SELECT DISTINCT p.id, p.qq, p.name, p.primary_name, p.is_friend "
                    "FROM persons p JOIN person_names n ON n.person_id = p.id "
                    "WHERE n.name LIKE ? LIMIT 6", (f"%{q}%",)).fetchall()
                if len(rows) == 1:
                    return dict(rows[0])
                if len(rows) > 1:
                    return {"ambiguous": [dict(r) for r in rows]}
            return None
        except sqlite3.Error as exc:
            self._fail(exc)
            return None
        finally:
            conn.close()

    def lookup_person(self, query: str, viewer_qq: str = "", *, is_group=False, umo="") -> dict:
        """按人查：主人看全量；本人看自己；普通好友查别人只看「认识」+ 公开层。"""
        if not self.enabled:
            return {"error": "关系图没开。"}
        if is_group or not viewer_qq:
            return {"text": "人物资料请在对应的私聊中查询。", "public_only": True}
        info = self.resolve_person(query)
        if not info:
            return {"error": f"没有「{query}」的记录。"}
        if "ambiguous" in info:
            cands = info["ambiguous"][:5]
            names = "、".join(
                (c.get("primary_name") or c.get("name") or c.get("qq") or "?")
                for c in cands)
            return {"error": f"「{query}」对应多个人：{names}。请给 QQ 号或更完整的名字。"}
        qq = str(info.get("qq") or "")
        viewer = str(viewer_qq or "")
        is_owner = bool(viewer) and viewer == self.owner_qq
        name = info.get("primary_name") or info.get("name") or qq
        if not is_owner and qq != viewer:
            # 普通好友查别人：只确认「认识」+ 公开层，不给 QQ/互动/关系/私事
            profile = self.get_profile(qq) if qq else None
            outer = ""
            if profile:
                try:
                    from .profile import summary_line
                except ImportError:
                    from profile import summary_line
                outer = summary_line(profile, 100, layer="outer")
            if qq:
                parts = [f"你认识「{name}」。"]
            else:
                parts = [f"你听过「{name}」，但没绑定 QQ，不好确认。"]
            if outer:
                parts.append("公开信息：" + outer[:100])
            parts.append("私事不方便说。")
            return {"text": "\n".join(parts), "qq": "", "name": name,
                    "public_only": True}
        line = self.interaction_line(qq, viewer) if qq else ""
        if is_owner:
            edges = self.describe_name(name, viewer, owner=True)
        elif qq == viewer:
            edges = [self.render_for_query(e, viewer)
                     for e in self.edges_for(qq, limit=10)]
        else:
            edges = []
        parts = []
        if qq:
            parts.append(f"记录：{name}（{qq}）")
        else:
            parts.append(f"记录：{name}（还没绑 QQ）")
            parts.append("提示：确认是谁后，让主人发「/关系 绑定 名字 QQ」。")
        if line:
            parts.append("互动：" + line)
        parts.append("关系：" + ("；".join(edges[:6]) if edges else "还没记到。"))
        profile = self.get_profile(qq) if qq else None
        if profile:
            outer = str(profile.get("outer_summary")
                        or profile.get("outer_identity") or "").strip()
            if outer:
                parts.append("公开印象：" + outer[:100])
        return {"text": "\n".join(parts), "qq": qq, "name": name}

    # ---------- 情景记忆（Phase 2） ----------

    def add_episode(self, speaker_qq: str, speaker_name: str, item: dict,
                    umo: str = "", scope: str = "private",
                    source_msg_ids=None) -> int:
        """兼容旧调用；未经真实消息核验的记录不冒充有据事实。"""
        if not self.enabled:
            return 0
        summary = str(item.get("summary") or "").strip()[:60]
        quote = str(item.get("quote") or "").strip()[:80]
        if len(summary) < 4:
            return 0
        me = self.touch_person(speaker_qq, speaker_name)
        if not me:
            return 0
        pids = {int(me)}
        names = []
        for name in (item.get("participants") or []):
            pid = self.person_for_name(name)
            if pid and int(pid) not in pids:
                pids.add(int(pid))
                names.append(clean_name(name))
        now = time.time()
        conn = self._conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if (self._blocked_memory(conn,str(speaker_qq),umo,"excerpt",quote)
                    or self._blocked_memory(conn,str(speaker_qq),umo,"summary",summary)
                    or any(self._blocked_memory(conn,str(speaker_qq),umo,"mid",str(mid)) for mid in (source_msg_ids or ()))):
                return 0
            rows = conn.execute(
                "SELECT id, summary FROM episodes WHERE umo = ? "
                "AND status = 'active' AND created > ? "
                "ORDER BY created DESC LIMIT 20",
                (umo, now - 7 * DAY)).fetchall()
            for row in rows:
                if text_similarity(summary, row["summary"]) >= 0.8:
                    # Re-reading an old summary is not a new verification.
                    conn.commit()
                    return 0
            cur = conn.execute(
                "INSERT INTO episodes(summary, detail, umo, scope, visibility, "
                "participants, status, confidence, source_msg_ids, created, "
                "last_verified) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (summary, str(item.get("detail") or "")[:160], umo, scope,
                 "private", json.dumps(names, ensure_ascii=False),
                 "active", max(1, min(5, int(item.get("confidence", 3)))),
                 json.dumps(source_msg_ids or [], ensure_ascii=False), now, now))
            eid = int(cur.lastrowid)
            for pid in pids:
                conn.execute(
                    "INSERT OR IGNORE INTO episode_persons(episode_id, person_id, role) "
                    "VALUES(?,?,?)", (eid, pid, "participant"))
            conn.execute(
                "INSERT INTO episode_evidence(episode_id, quote, umo, created) "
                "VALUES(?,?,?,?)", (eid, quote, umo, now))
            conn.execute('UPDATE episodes SET owner_qq=? WHERE id=?', (str(speaker_qq),eid))
            self._episode_version(conn,eid,'legacy_add',speaker_qq)
            conn.commit()
            return 1
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return 0
        finally:
            conn.close()

    def recent_episodes(self, qq: str, viewer_qq: str = "",
                        limit: int = 2, is_group: bool = False, umo: str = '',
                        query: str = '') -> list[dict]:
        """某人参与的情景；非主人只能看自己的。"""
        if not self.enabled or not qq:
            return []
        viewer = str(viewer_qq or "")
        if not viewer or (viewer != self.owner_qq and viewer != str(qq)):
            return []
        if is_group and not umo:
            return []
        conn = self._conn()
        try:
            sql = (
                "SELECT e.id, e.summary, e.detail, e.confidence, e.created, "
                "e.provenance,e.event_state,e.event_time,e.due_date,e.plan_kind,e.valid_from,e.valid_to,e.revision,e.last_verified, "
                "(SELECT quote FROM episode_evidence ev "
                " WHERE ev.episode_id = e.id ORDER BY ev.id DESC LIMIT 1) AS quote "
                "FROM episodes e "
                "JOIN episode_persons ep ON ep.episode_id = e.id "
                "JOIN persons p ON p.id = ep.person_id "
                "WHERE p.qq = ? AND e.status = 'active' "
                "AND (e.valid_from IS NULL OR e.valid_from<=?) "
                "AND (e.valid_to IS NULL OR e.valid_to>?) "
                "AND (?=0 OR (e.scope='group' AND e.umo=?)) "
                "AND (?=1 OR e.owner_qq=? OR (e.scope='group' AND e.umo=? AND ?=1) "
                "OR (e.owner_qq='' AND e.scope='private' AND e.umo=? AND ?=0)) "
                "ORDER BY e.created DESC,e.id DESC")
            args = (str(qq), time.time(), time.time(), int(is_group), umo,
                    int(viewer == self.owner_qq and viewer != str(qq) and not is_group), viewer, umo, int(is_group),
                    "napcat:FriendMessage:" + viewer, int(is_group))
            n = max(1, int(limit))
            terms = grams(query.strip())
            if not terms:
                return [dict(r) for r in conn.execute(sql + " LIMIT ?", (*args, n))]
            # The store already bounds active episodes; filter visibility in SQL
            # before scoring so private or expired records cannot influence ranking.
            rows = [dict(r) for r in conn.execute(sql, args)]
            rows.sort(key=lambda r: len(terms & grams(r["summary"] + " " + r["detail"])), reverse=True)
            return rows[:n]
        except sqlite3.Error as exc:
            self._fail(exc)
            return []
        finally:
            conn.close()

    def list_episodes(self, person_qq: str = "", limit: int = 10) -> list[dict]:
        """主人用：最近的情景；给 QQ 就只看这个人参与的。"""
        if not self.enabled:
            return []
        conn = self._conn()
        try:
            if person_qq:
                rows = conn.execute(
                    "SELECT e.id, e.summary, e.status, e.created FROM episodes e "
                    "JOIN episode_persons ep ON ep.episode_id = e.id "
                    "JOIN persons p ON p.id = ep.person_id "
                    "WHERE p.qq = ? ORDER BY e.created DESC LIMIT ?",
                    (str(person_qq), max(1, int(limit)))).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, summary, status, created FROM episodes "
                    "ORDER BY created DESC LIMIT ?",
                    (max(1, int(limit)),)).fetchall()
            return [dict(r) for r in rows]
        except sqlite3.Error as exc:
            self._fail(exc)
            return []
        finally:
            conn.close()

    def retract_episode(self, episode_id: int, viewer_qq: str = "") -> bool:
        if not self.enabled or str(viewer_qq or "") != self.owner_qq:
            return False
        conn = self._conn()
        try:
            conn.execute('BEGIN IMMEDIATE')
            old = conn.execute('SELECT summary FROM episodes WHERE id=?', (int(episode_id),)).fetchone()
            cur = conn.execute(
                "UPDATE episodes SET status = 'retracted',valid_to=?,revision=revision+1 "
                "WHERE id = ? AND status != 'retracted'",
                (time.time(), int(episode_id)))
            if cur.rowcount:
                conn.execute("INSERT INTO corrections(target_type,target_id,old_text,new_text,reason,source,created) "
                    "VALUES('episode',?,?,'','manual_retract',?,?)",
                    (int(episode_id),old['summary'],str(viewer_qq),time.time()))
                self._episode_version(conn,int(episode_id),'manual_retract',viewer_qq)
            conn.commit()
            return bool(cur.rowcount)
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return False
        finally:
            conn.close()

    def correct_episode(self, episode_id: int, summary: str,
                        viewer_qq: str = "") -> bool:
        summary = str(summary or "").strip()[:60]
        if (not self.enabled or len(summary) < 2
                or str(viewer_qq or "") != self.owner_qq):
            return False
        conn = self._conn()
        try:
            conn.execute('BEGIN IMMEDIATE')
            old = conn.execute('SELECT summary FROM episodes WHERE id=?', (int(episode_id),)).fetchone()
            cur = conn.execute(
                "UPDATE episodes SET summary = ?, status = 'active', "
                "last_verified = ?,valid_to=NULL,detail='',event_state='unknown',event_time='',due_date='',"
                "provenance='manual',revision=revision+1 WHERE id = ?",
                (summary, time.time(), int(episode_id)))
            if cur.rowcount:
                conn.execute("INSERT INTO corrections(target_type,target_id,old_text,new_text,reason,source,created) "
                    "VALUES('episode',?,?,?,'manual_correct',?,?)",
                    (int(episode_id),old['summary'],summary,str(viewer_qq),time.time()))
                self._episode_version(conn,int(episode_id),'manual_correct',viewer_qq)
            conn.commit()
            return bool(cur.rowcount)
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return False
        finally:
            conn.close()

    def retract_episodes_for_denial(self, qq: str, text: str,
                                    source: str = "",
                                    limit: int = 3, umo: str = "", *, peers=()) -> list[dict]:
        """用户否认旧记忆时，撤回相关情景并记一条 corrections。"""
        if not self.enabled or not qq:
            return []
        text = str(text or "")
        conn = self._conn()
        try:
            conn.execute('BEGIN IMMEDIATE')
            rows = conn.execute(
                "SELECT e.id, e.summary, e.detail, e.scope, e.umo FROM episodes e "
                "JOIN episode_persons ep ON ep.episode_id = e.id "
                "JOIN persons p ON p.id = ep.person_id "
                "WHERE p.qq = ? AND e.status = 'active' AND (e.owner_qq=p.qq OR "
                "(e.owner_qq='' AND e.scope='private' AND e.umo='napcat:FriendMessage:' || p.qq)) "
                "AND (?='' OR e.umo=? OR (? AND e.scope='private' AND e.owner_qq=p.qq)) "
                "ORDER BY e.created DESC", (str(qq),umo,umo,int(bool(peers)))).fetchall()
            if not rows:
                return []
            content = text
            for cue in ('你记错了','记错了','不是这样','没这回事','不是这个','你搞错了'):
                content = content.replace(cue,'')
            q = grams(content)
            scored = []
            for row in rows:
                if umo and row["umo"] != umo:
                    if not any(row["umo"] == peer or (peer.endswith("!") and row["umo"].startswith(peer)) for peer in peers):
                        continue
                    # Other private entries require a complete, unique memory reference.
                    if len(row["summary"]) < 5 or row["summary"] not in content:
                        continue
                g = grams((row["summary"] or "") + (row["detail"] or ""))
                score = len(q & g) / max(1, len(q)) if q else 0.0
                scored.append((score, row))
            matched = [row for score, row in scored if score >= 0.15]
            # Ambiguous denial must not delete an arbitrary recent memory.
            if not matched:
                return []
            if len(matched) > 1:
                # Before quote-span deduplication, one real event could be saved
                # twice. Only correct such copies together when BOTH the statement
                # and the single underlying source event coincide.
                if len({row["summary"] for row in matched}) != 1:
                    return []
                sources = [tuple(r[0] for r in conn.execute(
                    'SELECT DISTINCT event_id FROM episode_sources WHERE episode_id=? ORDER BY event_id',
                    (row['id'],))) for row in matched]
                if len(sources[0]) != 1 or len(set(sources)) != 1:
                    return []
            now = time.time()
            out = []
            for row in matched:
                conn.execute(
                    "UPDATE episodes SET status = 'retracted', "
                    "valid_to = ?,revision=revision+1 WHERE id = ?", (now, row["id"]))
                conn.execute(
                    "INSERT INTO corrections(target_type, target_id, old_text, "
                    "new_text, reason, source, created) "
                    "VALUES('episode', ?, ?, '', 'user_denied', ?, ?)",
                    (row["id"], row["summary"],
                     str(source or text)[:80], now))
                out.append({"id": row["id"], "summary": row["summary"]})
                self._episode_version(conn,row['id'],'user_denied',qq)
            conn.commit()
            return out
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return []
        finally:
            conn.close()

    def prune_episodes(self, keep_days: float = 180,
                       max_episodes: int = 500) -> int:
        """超期或超量的情景归档，不删证据。"""
        if not self.enabled:
            return 0
        now = time.time()
        cutoff = now - max(1.0, float(keep_days)) * DAY
        conn = self._conn()
        try:
            cur = conn.execute(
                "UPDATE episodes SET status = 'archived' "
                "WHERE status = 'active' AND created < ? AND NOT "
                "(plan_kind<>'' AND event_state IN ('planned','requested','ongoing') "
                "AND (due_date='' OR due_date>=date('now','+8 hours')))", (cutoff,))
            n = cur.rowcount
            rows = conn.execute(
                "SELECT id FROM episodes WHERE status = 'active' AND NOT "
                "(plan_kind<>'' AND event_state IN ('planned','requested','ongoing') "
                "AND (due_date='' OR due_date>=date('now','+8 hours'))) "
                "ORDER BY created DESC LIMIT -1 OFFSET ?",
                (max(1, int(max_episodes)),)).fetchall()
            for row in rows:
                conn.execute(
                    "UPDATE episodes SET status = 'archived' WHERE id = ?",
                    (row["id"],))
                n += 1
            conn.commit()
            return n
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return 0
        finally:
            conn.close()

    def note_message(self, qq: str, nick: str = "") -> bool:
        """消息到达时确保人存在；返回是否第一次见到。

        只建节点，不建边、不调模型。新人第一次说话就能在 /关系 出图 里
        看到一个「暂无关系」的节点；等抽到关系再连线。
        """
        qq = str(qq or "").strip()
        if not qq or not self.enabled:
            return False
        conn = self._conn()
        try:
            existed = bool(self._person_by_qq(conn, qq))
        except sqlite3.Error as exc:
            self._fail(exc)
            return False
        finally:
            conn.close()
        pid = self.touch_person(qq, nick)
        return bool(not existed and pid)

    def person_for_name(self, name: str, create: bool = True) -> int | None:
        """名字 -> 人。没有就建一个 qq 为空的节点。"""
        name = clean_name(name)
        if not name or is_generic_name(name):
            return None
        now = time.time()
        conn = self._conn()
        try:
            row = self._person_by_name(conn, name)
            if row:
                conn.execute("UPDATE persons SET last_seen = ? WHERE id = ?",
                             (now, row["id"]))
                conn.commit()
                return int(row["id"])
            if _QQ_RE.fullmatch(name):
                row = self._person_by_qq(conn, name)
                if row:
                    return int(row["id"])
            if not create:
                return None
            cur = conn.execute(
                "INSERT INTO persons(qq, name, created, last_seen) VALUES(?, ?, ?, ?)",
                (name if _QQ_RE.fullmatch(name) else None, name, now, now))
            pid = int(cur.lastrowid)
            self._add_name(conn, pid, name)
            conn.commit()
            return pid
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return None
        finally:
            conn.close()

    def set_display_name(self, qq: str, name: str) -> dict:
        """把某个 QQ 的显示名改掉（旧名保留为别名）。"""
        name = clean_name(name)
        if not name:
            return {"ok": False, "msg": "名字不对。"}
        conn = self._conn()
        try:
            row = self._person_by_qq(conn, str(qq))
            if not row:
                return {"ok": False, "msg": "没这个 QQ。"}
            other = self._person_by_name(conn, name)
            if other and other["id"] != row["id"]:
                return {"ok": False, "msg": "这个名字已经指给别人了。"}
            conn.execute("UPDATE persons SET name = ? WHERE id = ?",
                         (name, row["id"]))
            self._add_name(conn, row["id"], name)
            conn.commit()
            return {"ok": True, "pid": row["id"]}
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return {"ok": False, "msg": "改名失败。"}
        finally:
            conn.close()

    def add_alias(self, name: str, alias: str) -> dict:
        alias = clean_name(alias)
        pid = self.person_for_name(name, create=False)
        if not pid:
            return {"ok": False, "msg": "没听过这个名字。"}
        if not alias:
            return {"ok": False, "msg": "别名不对。"}
        if is_generic_name(alias):
            return {"ok": False, "msg": "这个别名太泛了，指向不了具体的人。"}
        conn = self._conn()
        try:
            other = self._person_by_name(conn, alias)
            if other and other["id"] != pid:
                return {"ok": False, "msg": "这个别名已经指给别人了。"}
            self._add_name(conn, pid, alias)
            conn.commit()
            return {"ok": True}
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return {"ok": False, "msg": "写库失败。"}
        finally:
            conn.close()

    def person_info(self, person_id: int) -> dict | None:
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT id, qq, name FROM persons WHERE id = ?", (person_id,)).fetchone()
            if not row:
                return None
            names = [r["name"] for r in conn.execute(
                "SELECT name FROM person_names WHERE person_id = ?", (person_id,))]
            return {"id": row["id"], "qq": row["qq"], "name": row["name"],
                    "aliases": names}
        except sqlite3.Error as exc:
            self._fail(exc)
            return None
        finally:
            conn.close()

    def person_info_by_qq(self, qq: str) -> dict | None:
        if not qq:
            return None
        conn = self._conn()
        try:
            row = self._person_by_qq(conn, str(qq))
            if not row:
                return None
            return self.person_info(int(row["id"]))
        finally:
            conn.close()

    # ---------- 人物卡 ----------

    def set_profile(self, qq: str, nick: str, data: dict) -> bool:
        if not self.enabled or not qq or not isinstance(data, dict):
            return False
        pid = self.touch_person(qq, nick)
        if not pid:
            return False
        now = time.time()
        conn = self._conn()
        try:
            conn.execute('BEGIN IMMEDIATE')
            conn.execute(
                "INSERT INTO profiles(person_id, data, updated) VALUES(?, ?, ?) "
                "ON CONFLICT(person_id) DO UPDATE SET "
                "data = excluded.data, updated = excluded.updated,revision=revision+1,suppress_legacy=0",
                (pid, json.dumps(data, ensure_ascii=False), now))
            self._bump_profile_epoch(conn,qq)
            conn.commit()
            return True
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return False
        finally:
            conn.close()

    def get_profile(self, qq: str) -> dict | None:
        if not self.enabled or not qq:
            return None
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT pr.data, pr.updated, pr.pinned FROM profiles pr "
                "JOIN persons p ON p.id = pr.person_id WHERE p.qq = ?",
                (str(qq),)).fetchone()
        except sqlite3.Error as exc:
            self._fail(exc)
            return None
        finally:
            conn.close()
        if not row:
            return None
        try:
            data = json.loads(row["data"])
        except (TypeError, json.JSONDecodeError):
            return None
        if not isinstance(data, dict):
            return None
        data["updated"] = row["updated"]
        data["pinned"] = bool(row["pinned"])
        return self._project_profile(str(qq),data)

    def delete_profile(self, qq: str) -> bool:
        if not self.enabled or not qq:
            return False
        conn = self._conn()
        try:
            conn.execute('BEGIN IMMEDIATE')
            row = self._person_by_qq(conn, str(qq))
            if not row:
                return False
            cur = conn.execute(
                "DELETE FROM profiles WHERE person_id = ?", (row["id"],))
            conn.execute('DELETE FROM profile_claims WHERE owner_qq=?',(str(qq),))
            self._bump_profile_epoch(conn,qq)
            conn.execute('UPDATE profile_epochs SET cutoff_event=(SELECT COALESCE(MAX(id),0) FROM memory_events WHERE sender=?),'
                         'cutoff_episode=(SELECT COALESCE(MAX(id),0) FROM episodes WHERE owner_qq=?) WHERE owner_qq=?',
                         (str(qq),str(qq),str(qq)))
            conn.commit()
            return bool(cur.rowcount)
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return False
        finally:
            conn.close()

    def rename_person(self, name: str, new_name: str):
        """给一个节点改主名字；旧名字保留为别名。"""
        if not self.enabled:
            return False, "关系库没开"
        info = self.resolve_person(name)
        if not info:
            return False, f"没听过「{name}」"
        if "ambiguous" in info:
            return False, f"「{name}」对应多个人，先给 QQ"
        new_name = clean_name(new_name)
        if not new_name:
            return False, "新名字为空"
        pid = int(info["id"])
        exists = self.person_for_name(new_name, create=False)
        if exists and int(exists) != pid:
            return False, f"「{new_name}」已经被另一个人用了"
        conn = self._conn()
        try:
            conn.execute("UPDATE persons SET name = ? WHERE id = ?",
                         (new_name, pid))
            conn.execute(
                "INSERT OR IGNORE INTO person_names(person_id, name) VALUES(?, ?)",
                (pid, new_name))
            conn.commit()
            return True, f"改好了：{info.get('name') or name} -> {new_name}"
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return False, f"改名失败：{exc}"
        finally:
            conn.close()

    def unbind_person(self, name: str):
        """解除名字节点和 QQ 的绑定，保留历史边。"""
        if not self.enabled:
            return False, "关系库没开"
        info = self.resolve_person(name)
        if not info:
            return False, f"没听过「{name}」"
        if "ambiguous" in info:
            return False, f"「{name}」对应多个人，先给 QQ"
        if not info.get("qq"):
            return False, f"「{name}」本来就没绑 QQ"
        conn = self._conn()
        try:
            conn.execute("UPDATE persons SET qq = NULL WHERE id = ?",
                         (int(info["id"]),))
            conn.commit()
            return True, f"解绑了：{info.get('name') or name}"
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return False, f"解绑失败：{exc}"
        finally:
            conn.close()

    def delete_orphan_person(self, name: str):
        """只删没有 QQ、没有边、没有人物卡、没有情景的空节点。"""
        if not self.enabled:
            return False, "关系库没开"
        pid = self.person_for_name(name, create=False)
        if not pid:
            return False, f"没听过「{name}」"
        conn = self._conn()
        try:
            row = conn.execute("SELECT qq FROM persons WHERE id = ?",
                               (int(pid),)).fetchone()
            if not row:
                return False, "节点不存在"
            if row["qq"]:
                return False, "这个节点还绑着 QQ，先 /关系 解绑"
            for table, key in (("edges", "a_id"), ("edges", "b_id"),
                               ("profiles", "person_id"),
                               ("episode_persons", "person_id")):
                n = conn.execute(
                    f"SELECT count(*) FROM {table} WHERE {key} = ?",
                    (int(pid),)).fetchone()[0]
                if n:
                    return False, "这个节点还有关系/人物卡/情景，不能删空"
            conn.execute("DELETE FROM person_names WHERE person_id = ?",
                         (int(pid),))
            conn.execute("DELETE FROM persons WHERE id = ?", (int(pid),))
            conn.commit()
            return True, f"删掉了空节点：{name}"
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return False, f"删空失败：{exc}"
        finally:
            conn.close()

    def list_profiles(self, limit: int = 100) -> list[dict]:
        if not self.enabled:
            return []
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT p.qq, p.name, pr.data, pr.updated FROM profiles pr "
                "JOIN persons p ON p.id = pr.person_id "
                "ORDER BY pr.updated DESC LIMIT ?", (limit,)).fetchall()
        except sqlite3.Error as exc:
            self._fail(exc)
            return []
        finally:
            conn.close()
        out = []
        for row in rows:
            try:
                data = json.loads(row["data"])
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(data, dict):
                continue
            data.update({"qq": row["qq"], "name": row["name"],
                         "updated": row["updated"]})
            projected=self.get_profile(row['qq']) if row['qq'] else data
            if projected is not None:
                projected.update({'qq':row['qq'],'name':row['name']})
                out.append(projected)
        return out

    def _merge(self, conn, old_id: int, keep_id: int) -> int:
        """把 old 合并进 keep（同一人的两个节点）。返回移动的边数。"""
        moved = 0
        rows = conn.execute(
            "SELECT * FROM edges WHERE a_id = ? OR b_id = ?", (old_id, old_id)
        ).fetchall()
        for edge in rows:
            a = keep_id if edge["a_id"] == old_id else edge["a_id"]
            b = keep_id if edge["b_id"] == old_id else edge["b_id"]
            if a == b:                                  # 合并后变成自环，丢掉
                conn.execute("DELETE FROM edge_sources WHERE edge_id = ?", (edge["id"],))
                conn.execute("DELETE FROM edges WHERE id = ?", (edge["id"],))
                continue
            rel = edge["rel"]
            if is_symmetric(rel) and a > b:
                a, b = b, a
            dup = conn.execute(
                "SELECT id, confidence, hits FROM edges "
                "WHERE a_id = ? AND rel = ? AND b_id = ? AND id != ?",
                (a, rel, b, edge["id"])).fetchone()
            if dup:
                conn.execute(
                    "UPDATE edges SET confidence = MAX(confidence, ?), "
                    "last_seen = MAX(last_seen, ?), hits = hits + ? WHERE id = ?",
                    (edge["confidence"], edge["last_seen"], edge["hits"], dup["id"]))
                for src in conn.execute(
                        "SELECT * FROM edge_sources WHERE edge_id = ?", (edge["id"],)):
                    conn.execute(
                        "INSERT INTO edge_sources(edge_id, said_by, scope, source, "
                        "evidence, created, last_seen) VALUES(?,?,?,?,?,?,?) "
                        "ON CONFLICT(edge_id, said_by, scope, source) DO UPDATE SET "
                        "last_seen = excluded.last_seen",
                        (dup["id"], src["said_by"], src["scope"], src["source"],
                         src["evidence"], src["created"], src["last_seen"]))
                conn.execute("DELETE FROM edge_sources WHERE edge_id = ?", (edge["id"],))
                conn.execute("DELETE FROM edges WHERE id = ?", (edge["id"],))
            else:
                conn.execute("UPDATE edges SET a_id = ?, b_id = ? WHERE id = ?",
                             (a, b, edge["id"]))
            moved += 1

        conn.execute("UPDATE OR IGNORE person_names SET person_id = ? WHERE person_id = ?",
                     (keep_id, old_id))
        conn.execute("UPDATE OR IGNORE relation_event_claims SET other_id=? WHERE other_id=?", (keep_id,old_id))
        conn.execute("DELETE FROM relation_event_claims WHERE other_id=?", (old_id,))
        for table in ("alias_sources","episode_persons"):
            conn.execute(f"UPDATE OR IGNORE {table} SET person_id=? WHERE person_id=?", (keep_id,old_id))
            conn.execute(f"DELETE FROM {table} WHERE person_id=?", (old_id,))
        conn.execute("DELETE FROM person_names WHERE person_id = ?", (old_id,))
        old = conn.execute("SELECT name FROM persons WHERE id = ?", (old_id,)).fetchone()
        keep = conn.execute("SELECT name FROM persons WHERE id = ?", (keep_id,)).fetchone()
        if old and keep and _QQ_RE.fullmatch(str(keep["name"] or "")) and old["name"]:
            conn.execute("UPDATE persons SET name = ? WHERE id = ?",
                         (old["name"], keep_id))

        old_prof = conn.execute(
            "SELECT data, updated FROM profiles WHERE person_id = ?",
            (old_id,)).fetchone()
        keep_prof = conn.execute(
            "SELECT updated FROM profiles WHERE person_id = ?",
            (keep_id,)).fetchone()
        if old_prof:
            if keep_prof:
                if old_prof["updated"] > keep_prof["updated"]:
                    conn.execute(
                        "UPDATE profiles SET data = ?, updated = ? WHERE person_id = ?",
                        (old_prof["data"], old_prof["updated"], keep_id))
            else:
                conn.execute("UPDATE profiles SET person_id = ? WHERE person_id = ?",
                             (keep_id, old_id))
        conn.execute("DELETE FROM profiles WHERE person_id = ?", (old_id,))

        # 互动事实跟着人走
        conn.execute("UPDATE interactions SET person_id = ? WHERE person_id = ?",
                     (keep_id, old_id))
        old_stats = conn.execute(
            "SELECT * FROM person_stats WHERE person_id = ?", (old_id,)).fetchone()
        keep_stats = conn.execute(
            "SELECT * FROM person_stats WHERE person_id = ?", (keep_id,)).fetchone()
        if old_stats:
            if keep_stats:
                conn.execute(
                    "UPDATE person_stats SET seen_group = seen_group + ?, "
                    "direct_inbound = direct_inbound + ?, "
                    "bot_reply = bot_reply + ?, mention_count = mention_count + ?, "
                    "last_inbound = MAX(COALESCE(last_inbound, 0), COALESCE(?, 0)), "
                    "last_reply = MAX(COALESCE(last_reply, 0), COALESCE(?, 0)), "
                    "last_group_seen = MAX(COALESCE(last_group_seen, 0), COALESCE(?, 0)) "
                    "WHERE person_id = ?",
                    (old_stats["seen_group"], old_stats["direct_inbound"],
                     old_stats["bot_reply"], old_stats["mention_count"],
                     old_stats["last_inbound"], old_stats["last_reply"],
                     old_stats["last_group_seen"], keep_id))
                conn.execute("DELETE FROM person_stats WHERE person_id = ?", (old_id,))
            else:
                conn.execute(
                    "UPDATE person_stats SET person_id = ? WHERE person_id = ?",
                    (keep_id, old_id))
        conn.execute("DELETE FROM persons WHERE id = ?", (old_id,))

        # 合并可能把两条本来分属两个人的矛盾关系并到同一对人身上
        pairs = set()
        for row in conn.execute(
                "SELECT a_id, b_id, rel FROM edges WHERE a_id = ? OR b_id = ?",
                (keep_id, keep_id)):
            cls = rel_class(row["rel"])
            if cls in ("romance", "family"):
                pairs.add((row["a_id"], row["b_id"], cls))
        for a_id, b_id, cls in pairs:
            self._refresh_disputes(conn, a_id, b_id, cls)
        return moved

    def bind(self, name: str, qq: str) -> dict:
        """把名字节点绑到 QQ 上；两边都有节点就合并。"""
        name = clean_name(name)
        qq = str(qq or "").strip()
        if not name:
            return {"ok": False, "msg": "名字不对。"}
        if not _QQ_RE.fullmatch(qq):
            return {"ok": False, "msg": "QQ 号看起来不对。"}
        conn = self._conn()
        try:
            p_name = self._person_by_name(conn, name)
            p_qq = self._person_by_qq(conn, qq)
            if not p_name and not p_qq:
                return {"ok": False, "msg": "没听过这个名字，也没见过这个 QQ。"}
            # 名字已经绑在另一个 QQ 上：合并会把两个人揉成一个，拒绝
            if p_name and p_name["qq"] and p_name["qq"] != qq:
                return {"ok": False,
                        "msg": f"{name} 已经绑在 {p_name['qq']} 上了。"}
            if p_name and not p_qq:
                conn.execute("UPDATE persons SET qq = ?, last_seen = ? WHERE id = ?",
                             (qq, time.time(), p_name["id"]))
                self._add_name(conn, p_name["id"], qq)
                conn.commit()
                return {"ok": True, "merged": 0, "pid": p_name["id"]}
            if not p_name and p_qq:
                self._add_name(conn, p_qq["id"], name)
                conn.commit()
                return {"ok": True, "merged": 0, "pid": p_qq["id"]}
            if p_name["id"] == p_qq["id"]:
                return {"ok": True, "merged": 0, "pid": p_qq["id"]}
            moved = self._merge(conn, p_name["id"], p_qq["id"])
            conn.commit()
            return {"ok": True, "merged": moved, "pid": p_qq["id"]}
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return {"ok": False, "msg": "合并失败。"}
        finally:
            conn.close()

    # ---------- 边 ----------

    def _supersede_same_speaker(self, conn, a_id: int, b_id: int, cls: str,
                                keep_rel: str, said_by: str) -> None:
        """同一个人改口（恋人 -> 前任）时，只撤掉他自己旧的声称。

        如果旧边还有别人的来源，旧边保留；新旧两条会在 _refresh_disputes
        里被标成分歧，而不是被悄悄删掉。
        """
        rows = conn.execute(
            "SELECT id, a_id, b_id, rel FROM edges "
            "WHERE ((a_id = ? AND b_id = ?) OR (a_id = ? AND b_id = ?)) "
            "AND rel != ?", (a_id, b_id, b_id, a_id, keep_rel)).fetchall()
        new_edge = {"a_id": a_id, "b_id": b_id, "rel": keep_rel}
        for row in rows:
            if rel_class(row["rel"]) != cls:
                continue
            # 只撤掉真正矛盾的旧说法：「前任+暗恋」「亲戚+哥哥」可以共存
            if not relation_conflict(new_edge, row):
                continue
            conn.execute("DELETE FROM edge_sources WHERE edge_id = ? AND said_by = ?",
                         (row["id"], said_by))
            left = conn.execute(
                "SELECT 1 FROM edge_sources WHERE edge_id = ? LIMIT 1",
                (row["id"],)).fetchone()
            if not left:
                conn.execute("DELETE FROM edges WHERE id = ?", (row["id"],))

    def _refresh_disputes(self, conn, a_id: int, b_id: int, cls: str) -> None:
        """重算一对人之间某一类关系的分歧标记。

        只有「高置信度矛盾」才标：恋人 vs 前任/暗恋/暧昧、非互逆的亲属称谓。
        同一句话由两个人说（比如都说「是室友」）不算分歧。
        """
        if cls not in ("romance", "family"):
            return
        rows = conn.execute(
            "SELECT id, a_id, b_id, rel FROM edges "
            "WHERE ((a_id = ? AND b_id = ?) OR (a_id = ? AND b_id = ?))",
            (a_id, b_id, b_id, a_id)).fetchall()
        rows = [row for row in rows if rel_class(row["rel"]) == cls]
        flags: dict[int, int] = {}
        for i in range(len(rows)):
            for j in range(i + 1, len(rows)):
                if relation_conflict(rows[i], rows[j]):
                    flags[rows[i]["id"]] = 1
                    flags[rows[j]["id"]] = 1
        for row in rows:
            conn.execute("UPDATE edges SET disputed = ? WHERE id = ?",
                         (flags.get(row["id"], 0), row["id"]))

    def _recompute_disputes(self, conn) -> None:
        """删边之后清掉已经不存在对手的 disputed 标记。"""
        rows = conn.execute("SELECT a_id, b_id, rel FROM edges").fetchall()
        seen = set()
        for row in rows:
            cls = rel_class(row["rel"])
            if cls not in ("romance", "family"):
                continue
            key = (min(row["a_id"], row["b_id"]),
                   max(row["a_id"], row["b_id"]), cls)
            if key in seen:
                continue
            seen.add(key)
            self._refresh_disputes(conn, row["a_id"], row["b_id"], cls)

    def _add_edge(self, a_id: int, rel: str, b_id: int, said_by: str, scope: str,
                  source: str, evidence: str = "", confidence: int = 3, proof=None) -> int:
        if a_id == b_id or rel not in RELATIONS:
            return 0
        if is_symmetric(rel) and a_id > b_id:
            a_id, b_id = b_id, a_id
        confidence = max(1, min(5, int(confidence)))
        cls = rel_class(rel)
        now = time.time()
        conn = self._conn()
        try:
            if proof and not self._record_relation_decision(conn, *proof):
                return 0
            # 无论新边是否已存在，都要先撤掉「同一个人」在同类的旧说法。
            # 否则 A 先说恋人、B 说恋人、A 改口前任时，A 的恋人来源会留在旧边上。
            if cls in ("romance", "family"):
                self._supersede_same_speaker(
                    conn, a_id, b_id, cls, keep_rel=rel, said_by=said_by)
            row = conn.execute(
                "SELECT id, confidence FROM edges WHERE a_id = ? AND rel = ? AND b_id = ?",
                (a_id, rel, b_id)).fetchone()
            if row:
                eid = int(row["id"])
                conn.execute(
                    "UPDATE edges SET confidence = MAX(confidence, ?), last_seen = ?, "
                    "hits = hits + 1 WHERE id = ?", (confidence, now, eid))
                created = 0
            else:
                cur = conn.execute(
                    "INSERT INTO edges(a_id, b_id, rel, confidence, created, last_seen) "
                    "VALUES(?, ?, ?, ?, ?, ?)",
                    (a_id, b_id, rel, confidence, now, now))
                eid = int(cur.lastrowid)
                created = 1
            conn.execute(
                "INSERT INTO edge_sources(edge_id, said_by, scope, source, evidence, "
                "created, last_seen) VALUES(?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(edge_id, said_by, scope, source) DO UPDATE SET "
                "evidence = excluded.evidence, last_seen = excluded.last_seen",
                (eid, said_by, scope, source, evidence[:120], now, now))
            if cls in ("romance", "family"):
                self._refresh_disputes(conn, a_id, b_id, cls)
            conn.commit()
            return created
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return 0
        finally:
            conn.close()

    def evidence_supports(self, other: str, evidence: str) -> bool:
        """原话里有没有这个名字，或者这个人已知的别名。"""
        other = clean_name(other)
        evidence = str(evidence or "").strip()
        if not evidence:
            return True
        if other and other in evidence:
            return True
        pid = self.person_for_name(other, create=False)
        if not pid:
            return False
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT name FROM person_names WHERE person_id = ?", (pid,)
            ).fetchall()
        except sqlite3.Error:
            return False
        finally:
            conn.close()
        return any(str(row["name"] or "") and str(row["name"]) in evidence
                   for row in rows)

    def _record_relation_decision(self, conn, ref, other_id, rel, op,
                                  speaker, umo, scope, quote):
        """Verify and consume evidence in the same transaction as the graph edit."""
        conn.execute("BEGIN IMMEDIATE")
        kind = ref.get("source_kind", "event")
        event_id = ref["id"]
        if kind == "history":
            if self._blocked_memory(conn,speaker,umo,"input",ref["text"]) or self._blocked_memory(
                    conn,speaker,umo,"excerpt",quote):
                return False
            # The archive reader has user text but no reliable event time. It
            # cannot remove a current claim or override an existing relation.
            if op != "add" or conn.execute(
                "SELECT 1 FROM edges e JOIN persons p ON p.qq=? WHERE "
                "(e.a_id=p.id AND e.b_id=?) OR (e.a_id=? AND e.b_id=p.id)",
                (speaker, other_id, other_id)).fetchone():
                return False
            when = None
        else:
            if kind == "group":
                event = conn.execute("SELECT text,created AS occurred FROM group_turns WHERE id=? AND sender=? AND umo=?",
                                     (-event_id, speaker, umo)).fetchone()
            else:
                event = conn.execute("SELECT text,occurred FROM memory_events WHERE id=? AND sender=? AND umo=? AND scope=? AND retired=0",
                                     (event_id, speaker, umo, scope)).fetchone()
            if not event or quote not in event["text"]:
                return False
            when = event["occurred"]
        later = conn.execute("SELECT rel FROM relation_event_claims WHERE speaker=? AND other_id=? "
                             "AND (source_time>? OR ? IS NULL)", (speaker, other_id, when, when))
        if any(r["rel"] == rel or (rel_class(rel) in ("romance", "family")
                                   and rel_class(r["rel"]) == rel_class(rel)) for r in later):
            return False
        cur = conn.execute("INSERT OR IGNORE INTO relation_event_claims "
                           "(event_id,other_id,rel,op,evidence,speaker,umo,source_kind,source_time) "
                           "VALUES(?,?,?,?,?,?,?,?,?)",
                           (event_id, other_id, rel, op, quote, speaker, umo, kind, when))
        return bool(cur.rowcount)

    def apply_from_events(self, speaker_qq, speaker_name, item, scope, umo, window):
        """Apply an automated assertion only when its speaker and quote can be traced."""
        return self._apply_from_window(speaker_qq, speaker_name, item, scope, umo,
                                       [r for r in window if r.get("source_kind", "event") in ("event", "group")])

    def apply_from_history(self, speaker_qq, speaker_name, item, umo, turns):
        if not umo or "GroupMessage" in umo:
            return {"added": 0, "removed": 0}
        window = []
        for turn in turns:
            if turn.get("role") != "user" or not turn.get("text"):
                continue
            text = turn["text"]
            key = hashlib.sha256(json.dumps([umo, speaker_qq, text], ensure_ascii=False).encode()).hexdigest()
            window.append({"id": "history:" + key, "source_kind": "history", "sender": str(speaker_qq),
                           "umo": umo, "scope": "private", "text": text})
        return self._apply_from_window(speaker_qq, speaker_name, item, "private", umo, window)

    def _apply_from_window(self, speaker_qq, speaker_name, item, scope, umo, window):
        empty = {"added": 0, "removed": 0}
        rel = canon_rel(item.get("rel"))
        other = clean_name(item.get("other"))
        quote = str(item.get("evidence") or "").strip()
        ref = item.get("source_event_id")
        if not self.enabled or not rel or not other or is_generic_name(other) or not quote:
            return empty
        matches = [r for r in window if r["sender"] == str(speaker_qq) and r["umo"] == umo
                   and r["scope"] == scope and quote in r["text"]
                   and (ref is None or str(r["id"]) == str(ref))]
        if len(matches) != 1:
            return empty
        op = item.get("op", "add")
        try:
            confidence = int(item.get("confidence", 3))
        except (ValueError, TypeError):
            return empty
        if confidence < self.min_confidence or op not in ("add", "remove"):
            return empty
        names = [other] if other in quote else []
        if not names:
            with self._memory_conn() as conn:
                names = [r[0] for r in conn.execute(
                    "SELECT n.name FROM person_names n JOIN person_names match ON match.person_id=n.person_id "
                    "WHERE match.name=?", (other,)) if r[0] and r[0] in quote]
        if not _direct_relation_assertion(matches[0]["text"], quote, names, rel, op):
            return empty
        me = self.touch_person(speaker_qq, speaker_name)
        other_id = self.person_for_name(other, create=op == "add")
        if not me or not other_id or me == other_id:
            return empty
        proof = (matches[0], other_id, rel, op, str(speaker_qq), umo, scope, quote)
        if op == "remove":
            return {"added": 0, "removed": self.remove_claim(me, other_id, rel, speaker_qq, proof=proof)}
        return {"added": self._add_edge(me, rel, other_id, speaker_qq, scope, umo,
                                        quote, confidence, proof=proof), "removed": 0}

    def apply(self, speaker_qq: str, speaker_name: str, item: dict,
              scope: str, source: str) -> dict:
        """把一条抽取结果落库。返回 {added, removed}。"""
        rel = canon_rel(item.get("rel"))
        other = clean_name(item.get("other"))
        if not rel or not other or is_generic_name(other):
            return {"added": 0, "removed": 0}
        # 高置信度的新关系，名字/别名必须出现在原话里；否则是串名
        if (item.get("op") != "remove"
                and int(item.get("confidence", 3)) >= 3
                and not self.evidence_supports(other, item.get("evidence", ""))):
            return {"added": 0, "removed": 0}
        me = self.touch_person(speaker_qq, speaker_name)
        other_id = self.person_for_name(other)
        if not me or not other_id or me == other_id:
            return {"added": 0, "removed": 0}
        if item.get("op") == "remove":
            return {"added": 0,
                    "removed": self.remove_claim(
                        me, other_id, rel, str(speaker_qq))}
        added = self._add_edge(
            me, rel, other_id, said_by=str(speaker_qq), scope=scope,
            source=source, evidence=item.get("evidence", ""),
            confidence=int(item.get("confidence", 3)))
        return {"added": added, "removed": 0}

    def add_manual(self, speaker_qq: str, speaker_name: str, other: str,
                   rel_raw: str, scope: str = "private", source: str = "manual",
                   evidence: str = "manual") -> dict:
        rel = canon_rel(rel_raw)
        if not rel:
            return {"ok": False, "msg": "这个关系我不认识。"}
        me = self.touch_person(speaker_qq, speaker_name)
        other_id = self.person_for_name(other)
        if not me or not other_id or me == other_id:
            return {"ok": False, "msg": "名字不对。"}
        self._add_edge(me, rel, other_id, said_by=speaker_qq, scope=scope,
                       source=source, evidence=evidence, confidence=5)
        return {"ok": True, "rel": rel, "other": other}

    def add_third_party(self, name_a: str, rel_raw: str, name_b: str,
                        said_by: str) -> dict:
        """主人补充第三方关系：「小明和小红是情侣」。

        这条边的来源是主人，所以默认只对主人可见，不会漏给小明或小红。
        """
        rel = canon_rel(rel_raw)
        if not rel:
            return {"ok": False, "msg": "这个关系我不认识。"}
        a = self.person_for_name(name_a)
        b = self.person_for_name(name_b)
        if not a or not b or a == b:
            return {"ok": False, "msg": "两个名字不对。"}
        self._add_edge(a, rel, b, said_by=said_by, scope="private",
                       source="manual", evidence="manual", confidence=5)
        return {"ok": True, "rel": rel}

    def remove_claim(self, a_id: int, b_id: int, rel: str, said_by: str, proof=None) -> int:
        """只撤掉「这个人自己」的声称，不动别人说的同一类关系。

        比如 A 说「我和 B 分手了」：删掉 A 名下的来源；如果 B 之前也说过
        「A 是我恋人」，B 那条来源保留，图里会显示成分歧，而不是被抹掉。
        """
        cls = rel_class(rel)
        conn = self._conn()
        try:
            if proof and not self._record_relation_decision(conn, *proof):
                return 0
            rows = conn.execute(
                "SELECT id, rel FROM edges WHERE (a_id = ? AND b_id = ?) "
                "OR (a_id = ? AND b_id = ?)", (a_id, b_id, b_id, a_id)).fetchall()
            affected, n = set(), 0
            for row in rows:
                row_cls = rel_class(row["rel"])
                if cls and (not proof or cls in ("romance", "family")):
                    if row_cls != cls:
                        continue
                elif row["rel"] != rel:
                    continue
                conn.execute(
                    "DELETE FROM edge_sources WHERE edge_id = ? AND said_by = ?",
                    (row["id"], said_by))
                left = conn.execute(
                    "SELECT 1 FROM edge_sources WHERE edge_id = ? LIMIT 1",
                    (row["id"],)).fetchone()
                if not left:
                    conn.execute("DELETE FROM edges WHERE id = ?", (row["id"],))
                    n += 1
                affected.add(row_cls)
            for row_cls in affected:
                self._refresh_disputes(conn, a_id, b_id, row_cls)
            conn.commit()
            return n
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return 0
        finally:
            conn.close()

    def remove_between(self, a_id: int, b_id: int, rel: str | None = None) -> int:
        """删掉两人之间的边；给了 rel 就只删同一互斥类（分手/绝交）。"""
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT id, rel FROM edges WHERE (a_id = ? AND b_id = ?) "
                "OR (a_id = ? AND b_id = ?)", (a_id, b_id, b_id, a_id)).fetchall()
            cls = rel_class(rel) if rel else ""
            affected, n = set(), 0
            for row in rows:
                if rel and cls:
                    if rel_class(row["rel"]) != cls:
                        continue
                elif rel and row["rel"] != rel:
                    continue
                conn.execute("DELETE FROM edge_sources WHERE edge_id = ?", (row["id"],))
                conn.execute("DELETE FROM edges WHERE id = ?", (row["id"],))
                affected.add(rel_class(row["rel"]))
                n += 1
            for row_cls in affected:          # 删掉一条冲突边后，剩下的要消掉分歧标记
                self._refresh_disputes(conn, a_id, b_id, row_cls)
            conn.commit()
            return n
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return 0
        finally:
            conn.close()

    def remove_between_names(self, name_a: str, name_b: str) -> int:
        a = self.person_for_name(name_a, create=False)
        b = self.person_for_name(name_b, create=False)
        if not a or not b:
            return 0
        return self.remove_between(a, b)

    # ---------- 读路径 ----------

    def recall(self, viewer_qq: str, is_group: bool = False, umo: str = "",
               query: str = "", mode: str | None = None,
               limit: int | None = None) -> list[dict]:
        """当前说话人能看到的关系。严格模式只看他自己说的。"""
        if not self.enabled or not viewer_qq:
            return []
        mode = mode or self.share_mode
        limit = int(limit or self.recall_limit)
        where = ["(pa.qq = ? OR pb.qq = ?)", "e.confidence >= ?", "e.disputed = 0"]
        args: list = [viewer_qq, viewer_qq, self.min_confidence]
        if is_group:
            # 群聊只能用在当前群公开说过的话；私聊学到的永远不进群
            where.append(
                "EXISTS (SELECT 1 FROM edge_sources s WHERE s.edge_id = e.id "
                "AND s.scope = 'group' AND s.source = ?)")
            args.append(umo)
            if mode != "involving":
                where.append(
                    "EXISTS (SELECT 1 FROM edge_sources s2 WHERE s2.edge_id = e.id "
                    "AND s2.said_by = ? AND s2.scope='group' AND s2.source=?)")
                args.extend((viewer_qq, umo))
        elif mode != "involving":
            where.append(
                "EXISTS (SELECT 1 FROM edge_sources s WHERE s.edge_id = e.id "
                "AND s.said_by = ?)")
            args.append(viewer_qq)

        sql = EDGE_SELECT + " WHERE " + " AND ".join(where) + " LIMIT 300"
        conn = self._conn()
        try:
            rows = conn.execute(sql, args).fetchall()
        except sqlite3.Error as exc:
            self._fail(exc)
            return []
        finally:
            conn.close()

        q = grams(query)
        now = time.time()
        scored = []
        for row in rows:
            d = dict(row)
            if not is_symmetric(d["rel"]) and d["a_qq"] != viewer_qq:
                continue
            other_name = d["b_name"] if d["a_qq"] == viewer_qq else d["a_name"]
            hit = 1.0 if (other_name and len(other_name) >= 2
                          and other_name in (query or "")) else 0.0
            if not hit and q:
                hit = 0.5 * len(q & grams(other_name or "")) / max(1, len(q))
            recency = 0.5 ** (max(0.0, now - d["last_seen"])
                              / (self.half_life_days * DAY))
            d["_score"] = (0.45 * d["confidence"] / 5.0 + 0.20 * recency
                           + 0.90 * hit)
            scored.append(d)
        scored.sort(key=lambda d: d["_score"], reverse=True)
        picked = scored[:max(1, limit)]

        if picked:
            conn = self._conn()
            try:
                marks = ",".join("?" * len(picked))
                conn.execute(f"UPDATE edges SET hits = hits + 1 WHERE id IN ({marks})",
                             [d["edge_id"] for d in picked])
                conn.commit()
            except sqlite3.Error as exc:
                self._fail(exc)
            finally:
                conn.close()
        return picked

    def mentioned_people(self, text: str, exclude_qq: str = "",
                         limit: int = 3) -> list[dict]:
        """消息里提到的人（只返回节点和名字，不返回任何画像）。"""
        if not self.enabled or not text:
            return []
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT p.id, p.qq, p.name, n.name AS alias "
                "FROM persons p JOIN person_names n ON n.person_id = p.id"
            ).fetchall()
        except sqlite3.Error as exc:
            self._fail(exc)
            return []
        finally:
            conn.close()
        hits = {}
        for row in rows:
            qq = str(row["qq"] or "")
            if not qq or qq == str(exclude_qq or ""):
                continue
            alias = clean_name(row["alias"])
            if len(alias) < 2 or is_generic_name(alias):
                continue
            if alias in text:
                old = hits.get(qq)
                if not old or len(alias) > len(old["alias"]):
                    hits[qq] = {"qq": qq, "name": row["name"] or alias,
                                "alias": alias}
        ordered = sorted(hits.values(), key=lambda x: len(x["alias"]), reverse=True)
        return ordered[:max(1, limit)]

    def lookup_mentioned(self, text: str, viewer_qq: str,
                         limit: int = 3) -> list[dict]:
        """主人专用：消息里提到的人，把他们的关系网翻出来。"""
        if (not self.enabled or not text or not viewer_qq
                or viewer_qq != self.owner_qq):
            return []                      # 双保险：非主人在代码层就拿不到
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT p.id, p.qq, p.name, n.name AS alias FROM persons p "
                "JOIN person_names n ON n.person_id = p.id").fetchall()
        except sqlite3.Error as exc:
            self._fail(exc)
            return []
        finally:
            conn.close()

        matched: dict[int, str] = {}
        for row in rows:
            alias = str(row["alias"] or "")
            if alias.isdigit() or len(alias) < 2 or alias not in text:
                continue                 # QQ 号不作为「消息里提到的人」去匹配
            if str(row["qq"] or "") == viewer_qq:
                continue
            # 更长的别名优先，避免「小明」命中「小明明」
            if row["id"] not in matched or len(alias) > len(matched[row["id"]]):
                matched[int(row["id"])] = alias
        if not matched:
            return []

        targets = sorted(matched.items(), key=lambda kv: len(kv[1]), reverse=True)[:3]
        out, seen = [], set()
        conn = self._conn()
        try:
            for pid, _ in targets:
                rows = conn.execute(
                    EDGE_SELECT + " WHERE (pa.id = ? OR pb.id = ?) "
                    "AND e.confidence >= ? AND e.disputed = 0 "
                    "AND (pa.qq IS NULL OR pa.qq != ?) "
                    "AND (pb.qq IS NULL OR pb.qq != ?) "
                    "ORDER BY e.confidence DESC, e.last_seen DESC LIMIT 12",
                    (pid, pid, self.min_confidence, viewer_qq, viewer_qq)).fetchall()
                for row in rows:
                    if row["edge_id"] in seen:
                        continue
                    seen.add(row["edge_id"])
                    out.append(dict(row))
        except sqlite3.Error as exc:
            self._fail(exc)
            return []
        finally:
            conn.close()
        out.sort(key=lambda d: (d["confidence"], d["last_seen"]), reverse=True)
        return out[:max(1, limit)]

    # ---------- 渲染 ----------

    def _display(self, qq: str | None, name: str, viewer_qq: str,
                 own: bool = False) -> str:
        if qq and qq == viewer_qq:
            return "对方" if own else "你"
        if qq and self.owner_qq and qq == self.owner_qq:
            return "你" if viewer_qq == self.owner_qq else self.owner_name
        return name

    def render_own(self, edge: dict, viewer_qq: str) -> str:
        rel = edge["rel"]
        a = self._display(edge["a_qq"], edge["a_name"], viewer_qq, own=True)
        b = self._display(edge["b_qq"], edge["b_name"], viewer_qq, own=True)
        if edge["a_qq"] == viewer_qq:
            return f"{a}的{rel}是{b}"
        if edge["b_qq"] == viewer_qq and is_symmetric(rel):
            return f"{b}和{a}是{rel}"
        return self.render_third(edge, viewer_qq)

    def render_third(self, edge: dict, viewer_qq: str) -> str:
        a = self._display(edge["a_qq"], edge["a_name"], viewer_qq)
        b = self._display(edge["b_qq"], edge["b_name"], viewer_qq)
        if is_symmetric(edge["rel"]):
            return f"{a}和{b}是{edge['rel']}"
        return f"{a}的{edge['rel']}是{b}"

    def render_for_query(self, edge: dict, viewer_qq: str) -> str:
        """「/关系 查」用：从查询者视角写，比第三人称顺。"""
        if edge["a_qq"] == viewer_qq:
            return f"你的{edge['rel']}是{edge['b_name']}"
        if edge["b_qq"] == viewer_qq and is_symmetric(edge["rel"]):
            return f"你和{edge['a_name']}是{edge['rel']}"
        return self.render_third(edge, viewer_qq)

    def build_block(self, edges: list[dict], viewer_qq: str,
                    extra: list[dict] | None = None, profile: str = "",
                    notes: list[str] | None = None,
                    notes_label: str = "公开信息",
                    facts: list[str] | None = None,
                    episodes: list[dict] | None = None,
                    warnings: list[str] | None = None) -> str:
        lines = []
        for edge in edges:
            line = self.render_own(edge, viewer_qq)
            if line not in lines:
                lines.append(line)
        extra_lines = []
        for edge in (extra or []):
            line = self.render_third(edge, viewer_qq)
            if line not in extra_lines and line not in lines:
                extra_lines.append(line)
        notes = [line for line in (notes or []) if line]
        facts = [line for line in (facts or []) if line]
        episodes = [e for e in (episodes or [])
                    if isinstance(e, dict) and e.get("summary")]
        warnings = [w for w in (warnings or []) if w]
        if (not lines and not extra_lines and not profile and not notes
                and not facts and not episodes and not warnings):
            return ""

        body = []
        if warnings:
            body.append("  - 注意：")
            body.extend(f"    · {w}" for w in warnings)
        if profile:
            body.append(f"  - 对方的画像：{profile}")
        if facts:
            body.append("  - 你记得的互动事实：")
            body.extend(f"    · {line}" for line in facts)
        if episodes:
            body.append("  - 你记得的共同经历：")
            body.extend(f"    · {episode_reference(e)}" for e in episodes[:3])
        if lines:
            body.extend(f"  - {line}" for line in lines)
        if extra_lines:
            body.append("  你之前听说过：")
            body.extend(f"  - {line}" for line in extra_lines)
        if notes:
            body.append(f"  你记得的{notes_label}：")
            body.extend(f"  - {line}" for line in notes)
        if lines or profile:
            head = [INJECT_HEAD + "的背景，不是他刚说的话。",
                    "  自然地用，别复述，别说「我记得你说过」这类话："]
        else:
            # 只有「主人问到的别人」时，标题别写成「对方」——这些不是对方自己说的
            head = ["（下面是你记得的关于别人人际关系的背景，不是他刚说的话。",
                    "  自然地用，别复述，别说「我记得你说过」这类话："]
        text = "\n".join(head + body + ["）"])
        while len(text) > self.budget_chars and len(body) > 1:
            body.pop()
            text = "\n".join(head + body + ["）"])
        if len(text) > self.budget_chars:
            return ""
        return text

    # ---------- 指令用查询 ----------

    def edges_for(self, qq: str, limit: int = 200) -> list[dict]:
        """自己说过的全部关系（不限会话），按另一端聚合。"""
        if not self.enabled or not qq:
            return []
        conn = self._conn()
        try:
            rows = conn.execute(
                EDGE_SELECT + " WHERE (pa.qq = ? OR pb.qq = ?) "
                "AND EXISTS (SELECT 1 FROM edge_sources s WHERE s.edge_id = e.id "
                "AND s.said_by = ?) ORDER BY e.last_seen DESC LIMIT ?",
                (qq, qq, qq, limit)).fetchall()
        except sqlite3.Error as exc:
            self._fail(exc)
            return []
        finally:
            conn.close()
        return [dict(r) for r in rows]

    def summarize_for(self, qq: str) -> list[tuple[str, list[str]]]:
        groups: dict[str, list[str]] = {}
        for edge in self.edges_for(qq):
            if edge["a_qq"] == qq:
                other = self._display(edge["b_qq"], edge["b_name"], qq, own=True)
            else:
                other = self._display(edge["a_qq"], edge["a_name"], qq, own=True)
            rels = groups.setdefault(other, [])
            label = edge["rel"]
            if edge["disputed"] and qq == self.owner_qq:
                label += "（分歧）"       # 只有主人看得到「有人在别处说了不同版本」
            if label not in rels:
                rels.append(label)
        return sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))

    def describe_name(self, name: str, viewer_qq: str,
                      owner: bool = False) -> list[str]:
        if owner and viewer_qq != self.owner_qq:
            owner = False                  # 双保险：全图查询只认主人
        pid = self.person_for_name(name, create=False)
        if not pid:
            return []
        conn = self._conn()
        try:
            if owner:
                rows = conn.execute(
                    EDGE_SELECT + " WHERE (pa.id = ? OR pb.id = ?) "
                    "ORDER BY e.confidence DESC, e.last_seen DESC LIMIT 30",
                    (pid, pid)).fetchall()
            else:
                rows = conn.execute(
                    EDGE_SELECT + " WHERE (pa.id = ? OR pb.id = ?) "
                    "AND ((pa.qq = ? AND pb.id = ?) OR (pb.qq = ? AND pa.id = ?)) "
                    "AND EXISTS (SELECT 1 FROM edge_sources s "
                    "            WHERE s.edge_id = e.id AND s.said_by = ?) "
                    "LIMIT 30",
                    (pid, pid, viewer_qq, pid, viewer_qq, pid,
                     viewer_qq)).fetchall()
        except sqlite3.Error as exc:
            self._fail(exc)
            return []
        finally:
            conn.close()
        out = []
        for row in rows:
            edge = dict(row)
            line = self.render_for_query(edge, viewer_qq)
            if owner and edge["disputed"]:
                line += "（说法不一致，暂不注入）"
            out.append(line)
        return out

    def sources_for(self, name: str, viewer_qq: str,
                    owner: bool = False) -> list[dict]:
        """口供档案：每条关系 + 每个来源（谁、在哪、什么时候、原话）。

        主人看全部来源；普通人只看「自己说过的」来源，不暴露别人背后怎么说他。
        """
        if owner and viewer_qq != self.owner_qq:
            owner = False                  # 双保险
        pid = self.person_for_name(name, create=False)
        if not pid:
            return []
        conn = self._conn()
        try:
            if owner:
                rows = conn.execute(
                    EDGE_SELECT + " WHERE (pa.id = ? OR pb.id = ?) "
                    "ORDER BY e.disputed DESC, e.confidence DESC, e.last_seen DESC "
                    "LIMIT 10", (pid, pid)).fetchall()
            else:
                rows = conn.execute(
                    EDGE_SELECT + " WHERE (pa.id = ? OR pb.id = ?) "
                    "AND ((pa.qq = ? AND pb.id = ?) OR (pb.qq = ? AND pa.id = ?)) "
                    "ORDER BY e.disputed DESC, e.last_seen DESC LIMIT 10",
                    (pid, pid, viewer_qq, pid, viewer_qq, pid)).fetchall()

            out = []
            for row in rows:
                edge = dict(row)
                src_rows = conn.execute(
                    "SELECT said_by, scope, source, evidence, created, last_seen "
                    "FROM edge_sources WHERE edge_id = ? "
                    "ORDER BY last_seen DESC LIMIT 5",
                    (edge["edge_id"],)).fetchall()
                sources = []
                for src in src_rows:
                    if not owner and src["said_by"] != viewer_qq:
                        continue
                    who = conn.execute(
                        "SELECT name FROM persons WHERE qq = ?",
                        (src["said_by"],)).fetchone()
                    said_name = who["name"] if who else src["said_by"]
                    if src["said_by"] == viewer_qq:
                        said_name = "你"
                    sources.append({
                        "said_by": src["said_by"],
                        "said_name": said_name,
                        "scope": src["scope"],
                        "source": src["source"],
                        "evidence": src["evidence"],
                        "created": src["created"],
                        "last_seen": src["last_seen"],
                    })
                if not sources and not owner:
                    continue
                edge["sources"] = sources
                edge["line"] = self.render_for_query(edge, viewer_qq)
                out.append(edge)
            return out
        except sqlite3.Error as exc:
            self._fail(exc)
            return []
        finally:
            conn.close()

    def export_graph(self, owner_qq: str = "", limit: int = 20) -> dict:
        """给 /关系 出图 用的全量视图（仅主人调用）。

        返回节点、边和统计；没有边的节点（刚建出来的新人）也会保留。
        """
        limit = max(4, int(limit))
        if not self.enabled:
            return {"nodes": [], "edges": [], "stats": {"enabled": False}}
        conn = self._conn()
        try:
            node_rows = conn.execute(
                "SELECT id, qq, name, last_seen FROM persons").fetchall()
            edge_rows = conn.execute(
                "SELECT e.id AS edge_id, e.rel, e.confidence, e.disputed, "
                "pa.id AS a_id, pa.name AS a_name, pa.qq AS a_qq, "
                "pb.id AS b_id, pb.name AS b_name, pb.qq AS b_qq, "
                "(SELECT COUNT(*) FROM edge_sources s "
                " WHERE s.edge_id = e.id) AS source_count "
                "FROM edges e "
                "JOIN persons pa ON pa.id = e.a_id "
                "JOIN persons pb ON pb.id = e.b_id").fetchall()
        except sqlite3.Error as exc:
            self._fail(exc)
            return {"nodes": [], "edges": [], "stats": {"enabled": False}}
        finally:
            conn.close()

        degree: dict[int, int] = {}
        for edge in edge_rows:
            degree[edge["a_id"]] = degree.get(edge["a_id"], 0) + 1
            degree[edge["b_id"]] = degree.get(edge["b_id"], 0) + 1

        nodes = []
        for row in node_rows:
            nodes.append({
                "id": row["id"],
                "qq": row["qq"],
                "name": row["name"],
                "last_seen": row["last_seen"],
                "degree": degree.get(row["id"], 0),
                "is_owner": bool(owner_qq and row["qq"] == owner_qq),
            })
        nodes.sort(key=lambda n: (0 if n["is_owner"] else 1,
                                  -n["degree"], -n["last_seen"]))
        shown = nodes[:limit]
        keep = {n["id"] for n in shown}

        edges = []
        for row in edge_rows:
            if row["a_id"] not in keep or row["b_id"] not in keep:
                continue
            edges.append({
                "id": row["edge_id"],
                "a": row["a_id"], "b": row["b_id"],
                "a_name": row["a_name"], "a_qq": row["a_qq"],
                "b_name": row["b_name"], "b_qq": row["b_qq"],
                "rel": row["rel"],
                "symmetric": is_symmetric(row["rel"]),
                "confidence": row["confidence"],
                "disputed": bool(row["disputed"]),
                "source_count": row["source_count"],
            })

        isolated = [n for n in shown if n["degree"] == 0]
        return {
            "nodes": shown,
            "edges": edges,
            "stats": {
                "persons_total": len(nodes),
                "persons_shown": len(shown),
                "edges_total": len(edge_rows),
                "edges_shown": len(edges),
                "disputed": sum(1 for e in edge_rows if e["disputed"]),
                "isolated": len(isolated),
                "truncated": len(nodes) > len(shown),
                "owner_qq": owner_qq,
            },
        }

    def all_edges(self, limit: int = 40) -> list[str]:
        conn = self._conn()
        try:
            rows = conn.execute(
                EDGE_SELECT + " ORDER BY e.confidence DESC, e.last_seen DESC LIMIT ?",
                (limit,)).fetchall()
        except sqlite3.Error as exc:
            self._fail(exc)
            return []
        finally:
            conn.close()
        out = []
        for row in rows:
            edge = dict(row)
            line = self.render_third(edge, self.owner_qq)
            if edge["disputed"]:
                line += "（说法不一致，暂不注入）"
            out.append(line)
        return out

    # ---------- 遗忘 / 维护 ----------

    def forget(self, qq: str) -> int:
        """清掉这个人：关于他的边、他说过的边，以及他本人的节点。"""
        if not self.enabled or not qq:
            return 0
        conn = self._conn()
        try:
            self._forget_episode_memory(conn,qq)
            row = self._person_by_qq(conn, qq)
            n = 0
            if row:
                pid = row["id"]
                edges = conn.execute(
                    "SELECT id FROM edges WHERE a_id = ? OR b_id = ?", (pid, pid)
                ).fetchall()
                for edge in edges:
                    conn.execute("DELETE FROM edge_sources WHERE edge_id = ?", (edge["id"],))
                    conn.execute("DELETE FROM edges WHERE id = ?", (edge["id"],))
                    n += 1
                for table in ("person_names", "profiles", "alias_sources", "episode_persons", "person_stats"):
                    conn.execute(f"DELETE FROM {table} WHERE person_id=?", (pid,))
                conn.execute("DELETE FROM persons WHERE id = ?", (pid,))
            conn.execute("DELETE FROM interactions WHERE qq=?", (qq,))
            conn.execute("DELETE FROM group_turns WHERE sender=?", (qq,))
            # 来源删多少不算「关系条数」，只统计整条边
            conn.execute("DELETE FROM edge_sources WHERE said_by = ?", (qq,))
            orphan = conn.execute(
                "DELETE FROM edges WHERE id NOT IN "
                "(SELECT edge_id FROM edge_sources)")
            n += orphan.rowcount or 0
            if n:
                self._recompute_disputes(conn)
            conn.commit()
            return n
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return 0
        finally:
            conn.close()

    def clear_all(self) -> int:
        conn = self._conn()
        try:
            self._forget_episode_memory(conn)
            n = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
            conn.execute("DELETE FROM edge_sources")
            conn.execute("DELETE FROM edges")
            conn.execute("DELETE FROM profiles")
            conn.execute("DELETE FROM person_names")
            conn.execute("DELETE FROM persons")
            for table in ("alias_sources", "person_stats", "interactions", "group_turns"):
                conn.execute(f"DELETE FROM {table}")
            conn.commit()
            return int(n)
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
            return 0
        finally:
            conn.close()

    def tap(self, umo: str, sender: str, nick: str, text: str) -> None:
        if not self.enabled or not text.strip():
            return
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO group_turns(umo, sender, nick, text, created) "
                "VALUES(?, ?, ?, ?, ?)",
                (umo, sender, nick[:40], text[:1000], time.time()))
            conn.commit()
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
        finally:
            conn.close()

    def group_dialogue(self, umo: str, limit: int = 24) -> list[dict]:
        if not self.enabled:
            return []
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT -id AS id, umo, sender, nick, text, 'group' AS scope, 'group' AS source_kind FROM group_turns WHERE umo = ? "
                "ORDER BY group_turns.id DESC LIMIT ?", (umo, limit)).fetchall()
            return [dict(r) for r in reversed(rows)]
        except sqlite3.Error as exc:
            self._fail(exc)
            return []
        finally:
            conn.close()

    def sender_turns(self, sender: str, limit: int = 40) -> list[dict]:
        """某个人在所有群里的最近发言，给「只混群、不私聊」的人做人物卡用。"""
        if not self.enabled or not sender:
            return []
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT sender, nick, text FROM group_turns WHERE sender = ? "
                "ORDER BY id DESC LIMIT ?", (str(sender), limit)).fetchall()
            return [dict(r) for r in reversed(rows)]
        except sqlite3.Error as exc:
            self._fail(exc)
            return []
        finally:
            conn.close()

    def prune_turns(self, umo: str, keep: int = 300) -> None:
        conn = self._conn()
        try:
            conn.execute(
                "DELETE FROM group_turns WHERE umo = ? AND NOT EXISTS "
                "(SELECT 1 FROM relation_event_claims c WHERE c.source_kind='group' "
                "AND c.event_id=-group_turns.id) AND id NOT IN ("
                "  SELECT id FROM group_turns WHERE umo = ? "
                "  ORDER BY id DESC LIMIT ?)", (umo, umo, keep))
            conn.commit()
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
        finally:
            conn.close()

    def decay(self) -> None:
        """低置信度且很久没再提到的边会烂掉；空壳名字节点也顺手清掉。"""
        if not self.enabled:
            return
        conn = self._conn()
        try:
            cutoff = time.time() - self.decay_days * DAY
            rows = conn.execute(
                "SELECT id FROM edges WHERE confidence <= 2 AND last_seen < ?",
                (cutoff,)).fetchall()
            for row in rows:
                conn.execute("DELETE FROM edge_sources WHERE edge_id = ?", (row["id"],))
                conn.execute("DELETE FROM edges WHERE id = ?", (row["id"],))
            if rows:
                self._recompute_disputes(conn)
            conn.execute(
                "DELETE FROM persons WHERE qq IS NULL AND id NOT IN "
                "(SELECT a_id FROM edges UNION SELECT b_id FROM edges) "
                "AND last_seen < ?", (time.time() - 2 * self.decay_days * DAY,))
            conn.execute(
                "DELETE FROM person_names WHERE person_id NOT IN "
                "(SELECT id FROM persons)")
            conn.commit()
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
        finally:
            conn.close()

    def prune(self) -> None:
        """全局边数上限：先删低置信度的老边，还超就删最老的。"""
        if not self.enabled:
            return
        conn = self._conn()
        try:
            total = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
            if total <= self.max_edges:
                return
            over = total - self.max_edges
            rows = conn.execute(
                "SELECT id FROM edges ORDER BY confidence ASC, last_seen ASC LIMIT ?",
                (over,)).fetchall()
            for row in rows:
                conn.execute("DELETE FROM edge_sources WHERE edge_id = ?", (row["id"],))
                conn.execute("DELETE FROM edges WHERE id = ?", (row["id"],))
            if rows:
                self._recompute_disputes(conn)
            conn.commit()
        except sqlite3.Error as exc:
            conn.rollback()
            self._fail(exc)
        finally:
            conn.close()

    # ---------- 从好友备注导入 ----------

    def import_notes(self, notes_path, owner_qq: str) -> dict:
        path = Path(notes_path)
        if not path.exists():
            return {"ok": False, "msg": f"没找到 {path}。"}
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            return {"ok": False, "msg": f"备注文件读不了：{exc}"}
        entries = parse_notes_data(data)
        if not entries:
            return {"ok": False, "msg": "备注里没认出可用的关系。"}
        me = self.touch_person(owner_qq, self.owner_name)
        added = 0
        for entry in entries:
            pid = self.touch_person(entry["qq"], entry["name"])
            if not pid or not me or pid == me:
                continue
            for rel in entry["rels"]:
                added += self._add_edge(me, rel, pid, said_by=owner_qq,
                                        scope="private", source="notes",
                                        evidence=entry["text"], confidence=5)
        return {"ok": True, "people": len(entries), "edges": added}

    # ---------- 统计 ----------

    def stats(self) -> dict:
        if not self.enabled:
            return {"enabled": False, "persons": 0, "edges": 0, "group_turns": 0}
        conn = self._conn()
        try:
            return {
                "enabled": True,
                "persons": conn.execute("SELECT COUNT(*) FROM persons").fetchone()[0],
                "edges": conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0],
                "group_turns": conn.execute(
                    "SELECT COUNT(*) FROM group_turns").fetchone()[0],
            }
        except sqlite3.Error as exc:
            self._fail(exc)
            return {"enabled": False, "persons": 0, "edges": 0, "group_turns": 0}
        finally:
            conn.close()
