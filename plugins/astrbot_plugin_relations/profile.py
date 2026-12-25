"""人物卡：从一段对话里总结「这个人是什么样」。

纯逻辑，不 import astrbot；main.py 负责调模型和存库。

一张卡分两层：
- outer_*：可对第三人说的公开安全层（身份/学校专业/公开兴趣/中性风格）
- summary/style/recent/boundaries/rumors：内层，只给本人和主人；健康、情绪、感情、位置、边界、传闻等敏感内容只进内层
旧版扁平卡没有 outer_*，读取时自动当成「只有内层」，不会把旧隐私自动公开；外层注入也不回退内层。
"""

from __future__ import annotations

import json
import re
import time

INNER_FIELDS = ("style", "recent", "boundaries", "rumors")
PROFILE_FIELDS = INNER_FIELDS        # 兼容旧调用
OUTER_EVIDENCE = False               # 外层永远不存原话

# 外层只保留公开安全信息（身份/学校专业/中性风格）；以下敏感内容只进内层
_OUTER_PRIVATE = (
    # 证件/联系方式/金钱
    "身份证", "证件号", "护照", "手机", "手机号", "电话号码", "电话",
    "银行卡", "卡号", "密码", "验证码", "转账", "余额", "欠款", "工资",
    "钱", "qq", "微信", "wechat", "邮箱", "email",
    # 家庭/住址/位置
    "家庭", "家人", "家里", "父母", "爸爸", "妈妈", "父亲", "母亲",
    "哥哥", "姐姐", "弟弟", "妹妹", "儿子", "女儿", "老公", "老婆",
    "地址", "住址", "住在", "住哪", "住处", "小区", "门牌",
    "宿舍", "寝室", "老家", "家乡", "租房", "搬家", "定位", "位置", "行踪",
    # 健康/情绪/心理
    "健康", "身体", "生病", "看病", "医院", "住院", "吃药", "药物",
    "手术", "体检", "怀孕", "抑郁", "焦虑", "心理", "精神",
    "自杀", "自残", "失眠", "治疗", "诊断", "过敏", "残疾", "病历",
    "心情", "情绪", "难过", "伤心", "生气", "烦躁", "崩溃", "委屈",
    "孤独", "痛苦", "压力", "哭", "病",
    # 感情/关系
    "感情", "关系", "暗恋", "喜欢谁", "喜欢的人", "前任", "前男友",
    "前女友", "前妻", "前夫", "恋人", "男朋友", "女朋友", "男友", "女友",
    "对象", "分手", "吵架", "冷战", "离婚", "暧昧", "恋爱", "谈恋爱",
    "约会", "出轨", "表白", "被拒", "相亲", "婚姻",
    # 边界/隐私/传闻
    "边界", "底线", "隐私", "秘密", "私事", "不要提", "别问", "不想说",
    "不能提", "不要问", "忌讳", "雷区", "伤口",
    "传闻", "八卦", "谣言", "听说", "据说", "别人说", "有人说", "转述",
)

PROFILE_SYSTEM = """你在给一个 QQ 聊天机器人整理「好友人物卡」。读下面的对话，只写目标本人明确说过、或明显表现出的东西。

卡片分两层：

【外层 outer_*：只放可对第三人说的公开安全信息】
- outer_summary：一句话，20~50 字，只写公开身份/学校专业/公开兴趣/中性说话风格，例如「在安徽大学读计算机专业，说话客气有礼貌」。健康、情绪、感情、家庭、住址位置、边界、传闻、隐私经历一律不要写进外层。
- outer_identity：身份/学校/专业，例如「学生 / 安徽大学」；没有就空字符串。
- outer_style：公开可见的说话风格，最多 3 条；不要 evidence。

【内层：只给本人和主人】
- summary：放健康/就医、情绪/心理、恋爱/分手、家庭、住址/行踪、联系方式、证件、金钱、边界、传闻、原话依据等敏感或私密信息；没有就空字符串。
- style/recent/boundaries/rumors：分别放说话风格、近期私事、边界/禁忌、未证实传闻；与敏感信息有关的条目也放这里，没有就空列表。

规则：
- 只依据目标本人说的话；机器人自己的话不算
- 用中性、可观察的描述；不要写「爱打听隐私」「有心机」这类人格评判
- 提到机器人自己时写「我」，不要写「机器人」「AI」「bot」
- summary/style 里不要写具体姓名，用「主人」「对方」
- summary 必须和对话里的明确说法一致；不要把「高中同学」写成「高中同学的朋友」
- 健康、情绪、感情、恋爱、家庭、住址位置、边界、传闻、隐私经历只写内层；外层只保留公开安全信息
- 涉及第三方的说法、未经确认的，放在内层 recent/boundaries/rumors，不要当事实，也不要写进外层
- 不推断、不脑补；没有就返回空列表/空字符串
- 玩笑、反话、夸张说法放进内层 rumors，不要当事实
- 每条 text 不超过 30 字；confidence 1~5
- 内层 evidence 抄一句原话，最多 40 字；抄不出原话就不要写这条；外层不要 evidence
- 不要写 QQ 号、姓名
- 下面的「最近共同经历」只放内层，不要写进外层；不要编造
只输出 JSON，不要解释：
{"outer_summary":"在安徽大学读计算机专业，说话客气有礼貌",
 "outer_identity":"学生 / 安徽大学",
 "outer_style":[{"text":"说话客气，会用礼貌用语","confidence":4}],
 "summary":"",
 "style":[],
 "recent":[],
 "boundaries":[],
 "rumors":[]}"""


def _json_payload(raw: str):
    text = (raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.M)
    starts = [i for i in (text.find("{"), text.find("[")) if i != -1]
    decoder = json.JSONDecoder()
    for idx in sorted(starts):
        try:
            return decoder.raw_decode(text[idx:])[0]
        except json.JSONDecodeError:
            continue
    return None


def build_profile_prompt(dialogue: str, target: str, existing: dict | None = None,
                         relation_note: str = "", episodes: str = "",
                         is_owner: bool = False) -> str:
    old = json.dumps(existing or {}, ensure_ascii=False)
    if len(old) > 2400:
        old = old[:2400] + "…"
    rel = f"已知关系（只用于内层，不要写进外层）：{relation_note}\n" if relation_note else ""
    ep = (f"最近共同经历（只用于内层 summary/recent，不要写进外层）：\n"
          f"{episodes}\n") if episodes else ""
    owner_rule = (
        "目标就是你的主人本人。外层 summary 必须体现「对方就是主人」，"
        "或直接描述主人本人；禁止写成「主人的同学/朋友」这类把主人当第三方的说法。\n"
        if is_owner else
        "「主人」指你的主人（第三方），「对方」是目标；不要把目标称为主人。\n"
    )
    return (
        f"目标是「{target}」。下面标「对方」的是目标，「你」是机器人。\n"
        f"{owner_rule}{rel}{ep}"
        f"已有卡片（可能为空；仍然成立的条目可以保留）：{old}\n\n"
        f"对话记录：\n{dialogue}"
    )


def _clean_text(value, limit: int = 60) -> str:
    text = str(value or "").replace("\n", " ").strip()
    return text[:limit]


def _clean_items(items, evidence: bool = True, limit: int = 5) -> list[dict]:
    if not isinstance(items, list):
        return []
    out = []
    seen = set()
    for item in items[:8]:
        if isinstance(item, str):
            item = {"text": item}
        if not isinstance(item, dict):
            continue
        text = _clean_text(item.get("text") or item.get("内容"), 60)
        if len(text) < 2 or text in seen:
            continue
        seen.add(text)
        try:
            conf = int(item.get("confidence", 3))
        except (TypeError, ValueError):
            conf = 3
        row = {
            "text": text,
            "confidence": max(1, min(5, conf)),
        }
        if evidence:
            row["evidence"] = _clean_text(
                item.get("evidence") or item.get("原话"), 80)
        out.append(row)
        if len(out) >= limit:
            break
    return out


def _normalize(profile: dict | None) -> dict:
    """兼容旧扁平卡：没有 outer_* 的旧数据全部算内层。"""
    if not isinstance(profile, dict):
        return {}
    data = dict(profile)
    for key in ("outer_summary", "outer_identity"):
        data.setdefault(key, _clean_text(profile.get(key), 120))
    data.setdefault("outer_style", _clean_items(
        profile.get("outer_style"), evidence=False))
    data.setdefault("summary", _clean_text(profile.get("summary"), 120))
    for field in INNER_FIELDS:
        data.setdefault(field, list(profile.get(field) or []))
    return data


def _filter_outer(text: str) -> str:
    text = _clean_text(text, 120)
    if not text:
        return ""
    # 按标点拆句：只丢掉带隐私词的半句，不把「在安徽大学读书」一起丢掉
    parts = re.split(r"(?<=[，,。；;、])", text)
    kept = []
    for part in parts:
        low = part.lower()
        if any(marker.lower() in low for marker in _OUTER_PRIVATE):
            continue
        if part.strip():
            kept.append(part)
    text = "".join(kept).strip("，,。；;、 ")
    return text[:120]


def parse_profile(raw: str) -> dict:
    data = _json_payload(raw)
    if not isinstance(data, dict):
        return {}
    outer = data.get("outer") if isinstance(data.get("outer"), dict) else {}
    inner = data.get("inner") if isinstance(data.get("inner"), dict) else {}

    outer_summary = _clean_text(
        data.get("outer_summary") or outer.get("summary"), 120)
    outer_identity = _clean_text(
        data.get("outer_identity") or outer.get("identity"), 80)
    outer_style = _clean_items(
        data.get("outer_style") or outer.get("style"), evidence=False, limit=3)
    summary = _clean_text(
        data.get("summary") or inner.get("summary"), 120)
    out = {
        "outer_summary": outer_summary,
        "outer_identity": outer_identity,
        "outer_style": outer_style,
        "summary": summary,
    }
    for field in INNER_FIELDS:
        out[field] = _clean_items(
            data.get(field) or inner.get(field), evidence=True)
    return out


def _same(a: str, b: str) -> bool:
    a, b = (a or "").strip(), (b or "").strip()
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a) >= 4 and len(b) >= 4:
        return a in b or b in a
    return False


def _clean_text_for_view(text: str, replacements) -> str:
    text = str(text or "")
    for src, dst in replacements:
        text = text.replace(src, dst)
    text = text.replace("机器人", "我")
    text = re.sub(r"\d{5,12}", "", text)
    return text.strip()


def sanitize_profile(profile: dict | None, owner_names=None,
                     target_names=None, is_owner: bool = False) -> dict:
    """清洗名字/QQ，并确保 outer 不含隐私词；内层 evidence 保留原话。"""
    data = _normalize(profile)
    if not data:
        return {}
    replacements = []
    for name in (owner_names or []):
        if name:
            replacements.append((str(name), "主人"))
    for name in (target_names or []):
        if name:
            replacements.append((str(name), "对方"))
    replacements.sort(key=lambda x: len(x[0]), reverse=True)

    out = {
        "outer_summary": _filter_outer(
            _clean_text_for_view(data.get("outer_summary"), replacements)),
        "outer_identity": _filter_outer(
            _clean_text_for_view(data.get("outer_identity"), replacements)),
        "outer_style": [],
        "summary": _clean_text_for_view(data.get("summary"), replacements),
    }
    # 目标是主人本人时，不能把主人写成第三方
    if is_owner and "主人的" in out["summary"]:
        out["summary"] = "本人就是主人。"
    if is_owner and "主人的" in out["outer_summary"]:
        out["outer_summary"] = "本人就是主人。"
    for item in data.get("outer_style") or []:
        if not isinstance(item, dict):
            continue
        text = _filter_outer(
            _clean_text_for_view(item.get("text"), replacements))
        if text:
            try:
                conf = int(item.get("confidence", 3))
            except (TypeError, ValueError):
                conf = 3
            out["outer_style"].append({
                "text": text,
                "confidence": max(1, min(5, conf)),
            })
        if len(out["outer_style"]) >= 3:
            break
    for field in INNER_FIELDS:
        items = []
        for item in (data.get(field) or []):
            if not isinstance(item, dict):
                continue
            items.append({
                **item,
                "text": _clean_text_for_view(item.get("text", ""), replacements),
            })
        out[field] = items
    if is_owner:
        for field in INNER_FIELDS:
            for item in out.get(field) or []:
                text = str(item.get("text") or "")
                if "主人的" in text:
                    item["text"] = text.replace("主人的", "对方的")
    if data.get("updated"):
        out["updated"] = data["updated"]
    if data.get("source"):
        out["source"] = data["source"]
    if data.get("pinned"):
        out["pinned"] = True
    return out


def _merge_items(old_items, new_items, source: str, evidence: bool = True):
    existing = [item for item in (old_items or []) if isinstance(item, dict)]
    merged = []
    for item in (new_items or []):
        if not isinstance(item, dict):
            continue
        hit = next((x for x in existing
                    if _same(x.get("text", ""), item.get("text", ""))), None)
        row = {
            "text": item.get("text", ""),
            "confidence": max(
                int(hit.get("confidence", 3)) if hit else 1,
                int(item.get("confidence", 3))),
            "source": source,
            "updated": time.time(),
        }
        if evidence:
            row["evidence"] = (item.get("evidence")
                               or (hit or {}).get("evidence", ""))
        merged.append(row)
    for item in existing:
        if any(_same(item.get("text", ""), x.get("text", "")) for x in merged):
            continue
        merged.append(item)
    return merged[:5]


def merge_profile(old: dict | None, new: dict, source: str = "") -> dict:
    old = _normalize(old)
    new = _normalize(new)
    merged = {
        "outer_summary": (_clean_text(new.get("outer_summary"), 120)
                          or _clean_text(old.get("outer_summary"), 120)),
        "outer_identity": (_clean_text(new.get("outer_identity"), 80)
                           or _clean_text(old.get("outer_identity"), 80)),
        "outer_style": _merge_items(
            old.get("outer_style"), new.get("outer_style"), source,
            evidence=False),
        "summary": (_clean_text(new.get("summary"), 120)
                    or _clean_text(old.get("summary"), 120)),
    }
    for field in INNER_FIELDS:
        merged[field] = _merge_items(
            old.get(field), new.get(field), source, evidence=True)
    merged["updated"] = time.time()
    merged["source"] = source
    if old.get("pinned"):
        merged["pinned"] = True
    return merged


def summary_line(profile: dict | None, max_chars: int = 90,
                 layer: str = "inner") -> str:
    data = _normalize(profile)
    if not data:
        return ""
    if layer == "outer":
        text = _filter_outer(_clean_text(data.get("outer_summary"), 120))
        identity = _filter_outer(_clean_text(data.get("outer_identity"), 80))
        if not text:
            text = identity
        style = data.get("outer_style") or []
        if not text and style and isinstance(style[0], dict):
            text = _filter_outer(_clean_text(style[0].get("text"), 120))
        if style and isinstance(style[0], dict):
            extra = _filter_outer(_clean_text(style[0].get("text"), 40))
            if extra and extra not in text:
                text = f"{text}；{extra}" if text else extra
        # 旧版扁平卡只有内层：外层只读 outer_*，绝不把内层 summary/recent/style 回退成外层。
        return text[:max_chars]

    text = _clean_text(data.get("summary"), 120)
    if not text:
        for field in ("recent", "style"):
            items = data.get(field) or []
            if items and isinstance(items[0], dict):
                text = _clean_text(items[0].get("text"), 120)
                break
    if not text:
        return ""
    style = data.get("style") or []
    if style and isinstance(style[0], dict):
        extra = _clean_text(style[0].get("text"), 40)
        if extra and extra not in text:
            text = f"{text}；{extra}"
    return text[:max_chars]


def _fmt_items(items, with_evidence: bool = True) -> list[str]:
    lines = []
    for item in (items or [])[:3]:
        if not isinstance(item, dict):
            continue
        text = _clean_text(item.get("text"), 80)
        if not text:
            continue
        conf = item.get("confidence", 3)
        evidence = _clean_text(item.get("evidence"), 36)
        if with_evidence and evidence:
            lines.append(f"- {text}（{conf}/5，「{evidence}」）")
        else:
            lines.append(f"- {text}（{conf}/5）")
    return lines


def render_card(name: str, qq: str | None, relations: list[str],
                profile: dict | None, nick: str = "",
                layer: str = "all") -> str:
    title = f"{name}（QQ {qq}）" if qq else name
    if nick and nick != name:
        title += f" · 昵称 {nick}"
    lines = [title]
    if isinstance(profile,dict):
        state=profile.get('_evidence_state')
        if state=='legacy_unverified':lines.append('依据：历史摘要，条目原话尚未逐项核验。')
        elif state=='needs_review':lines.append('依据：旧内容涉及已修正事件，暂不采用，等待有据更新。')
        elif state=='mixed':lines.append('依据：部分条目有原话，保留的历史部分尚未逐项核验。')
    if relations:
        lines.append("关系：" + "；".join(relations[:4]))
    else:
        lines.append("关系：暂无记录")
    data = _normalize(profile)
    if not data:
        lines.append("人物卡：还没总结。发 /人物 更新 试试。")
        return "\n".join(lines)

    outer_summary = _filter_outer(_clean_text(data.get("outer_summary"), 120))
    outer_identity = _filter_outer(_clean_text(data.get("outer_identity"), 80))
    outer_style = []
    for item in (data.get("outer_style") or []):
        if not isinstance(item, dict):
            continue
        text = _filter_outer(_clean_text(item.get("text"), 80))
        if not text:
            continue
        outer_style.append(f"- {text}（{item.get('confidence', 3)}/5）")
    has_outer = bool(outer_summary or outer_identity or outer_style)

    if layer == "outer":
        lines.append("公开层（可对第三人）：")
        if outer_summary:
            lines.append(f"一句话：{outer_summary}")
        if outer_identity:
            lines.append(f"身份：{outer_identity}")
        if outer_style:
            lines.append("风格：")
            lines.extend(outer_style)
        if not has_outer:
            lines.append("- 暂无公开信息")
        updated = data.get("updated")
        if updated:
            lines.append("更新：" + time.strftime(
                "%Y-%m-%d %H:%M", time.localtime(float(updated))))
        return "\n".join(lines)

    lines.append("公开层（可对第三人）：")
    if outer_summary:
        lines.append(f"一句话：{outer_summary}")
    if outer_identity:
        lines.append(f"身份：{outer_identity}")
    if outer_style:
        lines.append("风格：")
        lines.extend(outer_style)
    if not has_outer:
        lines.append("- 暂无公开信息，等下次 /人物 更新 生成")

    lines.append("内层（仅本人和主人）：")
    summary = _clean_text(data.get("summary"), 120)
    if summary:
        lines.append(f"一句话：{summary}")
    for field, label in (("style", "说话风格"), ("recent", "最近"),
                         ("boundaries", "注意"), ("rumors", "存疑")):
        items = _fmt_items(data.get(field), with_evidence=True)
        if items:
            lines.append(f"{label}：")
            lines.extend(items)
    updated = data.get("updated")
    if updated:
        lines.append("更新：" + time.strftime(
            "%Y-%m-%d %H:%M", time.localtime(float(updated))))
    return "\n".join(lines)
