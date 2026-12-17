"""服务器端批处理：从 data_v4.db 的私聊历史生成人物卡，写进 graph.db。

不需要在 QQ 私聊里发指令，也不需要 AstrBot 的 provider：
直接读 cmd_config.json 里的 DeepSeek key 调模型。

容器内运行：
    python /AstrBot/data/plugins/astrbot_plugin_relations/batch_profiles.py

常用参数：
    --data-dir /AstrBot/data
    --limit 40
    --only OWNER_ID_NOT_CONFIGURED,EXAMPLE_USER
    --dry-run          只打印会处理谁，不调模型
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from graph import (  # noqa: E402
    GraphStore, format_dialogue, list_conversations, read_conversations,
)
from profile import (  # noqa: E402
    PROFILE_SYSTEM, build_profile_prompt, merge_profile, parse_profile,
    sanitize_profile, summary_line,
)

NAME_QQ = re.compile(r"([^\s（）()]{1,16})[（(](\d{5,12})(?:[·.][^）)]*)?[）)]")


def load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def provider_from_config(path: Path):
    cfg = load_json(path)
    for source in cfg.get("provider_sources", []):
        key = source.get("key")
        if isinstance(key, list):
            key = key[0] if key else ""
        if not key:
            continue
        if source.get("id") == "deepseek_source" or "deepseek" in str(source.get("id", "")):
            return {
                "key": str(key),
                "base": str(source.get("api_base")
                            or "https://api.deepseek.com/v1").rstrip("/"),
                "model": "deepseek-chat",
            }
    raise SystemExit(f"在 {path} 里没找到可用的 DeepSeek provider")


def ask(provider: dict, prompt: str) -> str:
    body = {
        "model": provider["model"],
        "messages": [
            {"role": "system", "content": PROFILE_SYSTEM},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
        "max_tokens": 900,
    }
    req = urllib.request.Request(
        f"{provider['base']}/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {provider['key']}"},
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"]


def name_map(source_db: Path, owner_qq: str) -> dict[str, str]:
    """从主人私聊里的好友列表/工具输出里抽 QQ -> 昵称。"""
    names: dict[str, str] = {}
    try:
        turns = read_conversations(source_db, f"napcat:FriendMessage:{owner_qq}", 400)
    except Exception:
        turns = []
    for turn in turns:
        for match in NAME_QQ.finditer(turn.get("text", "")):
            name, qq = match.group(1).strip(), match.group(2)
            if name and qq not in names:
                names[qq] = name
    notes = source_db.parent / "plugin_data" / "friends" / "notes.json"
    data = load_json(notes)
    if isinstance(data, dict):
        for qq, value in data.items():
            if not re.fullmatch(r"\d{5,12}", str(qq)):
                continue
            if isinstance(value, dict) and value.get("name"):
                names[str(qq)] = str(value["name"])
    return names


def relation_note(store: GraphStore, name: str, owner_qq: str) -> str:
    if not owner_qq:
        return ""
    try:
        lines = store.describe_name(name, owner_qq, owner=True)
    except Exception:
        return ""
    mine = [line for line in lines if line.startswith("你的")]
    text = "；".join((mine or lines)[:2])
    return text.replace("你的", "主人的").replace(" / ", "、")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", default="/AstrBot/data")
    parser.add_argument("--source-db", default="")
    parser.add_argument("--graph-db", default="")
    parser.add_argument("--config", default="")
    parser.add_argument("--plugin-config", default=str(HERE / "config.json"))
    parser.add_argument("--limit", type=int, default=40)
    parser.add_argument("--only", default="")
    parser.add_argument("--names", default="",
                        help="覆盖显示名，例如 EXAMPLE_CONTACT=示例好友")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    data_dir = Path(args.data_dir)
    source_db = Path(args.source_db) if args.source_db else data_dir / "data_v4.db"
    graph_db = (Path(args.graph_db) if args.graph_db
                else data_dir / "plugin_data" / "relations" / "graph.db")
    cfg_path = Path(args.config) if args.config else data_dir / "cmd_config.json"
    plugin_cfg = load_json(Path(args.plugin_config))
    owner_qq = str(plugin_cfg.get("owner_qq") or "OWNER_ID_NOT_CONFIGURED")
    owner_real = str(plugin_cfg.get("owner_real_name") or "示例主人")

    if not source_db.exists():
        raise SystemExit(f"找不到 {source_db}")
    store = GraphStore(graph_db, {
        "owner_qq": owner_qq,
        "owner_name": "主人",
        "min_confidence": 1,
        "on_error": lambda exc: print("store error:", repr(exc)),
    })
    provider = None if args.dry_run else provider_from_config(cfg_path)
    names = name_map(source_db, owner_qq)
    override: dict[str, str] = {}
    for pair in args.names.split(","):
        qq, _, name = pair.partition("=")
        if qq.strip() and name.strip():
            override[qq.strip()] = name.strip()
    only = {x.strip() for x in args.only.split(",") if x.strip()}

    targets = []
    for umo in list_conversations(source_db):
        match = re.search(r"FriendMessage:(\d+)$", umo)
        if not match:
            continue
        qq = match.group(1)
        if qq == owner_qq:
            continue
        if only and qq not in only:
            continue
        targets.append((umo, qq))

    print(f"source={source_db}")
    print(f"graph={graph_db}")
    print(f"targets={len(targets)}" + (" (dry-run)" if args.dry_run else ""))
    done = ok = 0
    for umo, qq in targets:
        turns = read_conversations(source_db, umo, args.limit)
        if len(turns) < 2:
            print(f"- {qq}: 私聊太少，跳过")
            continue
        info = store.person_info_by_qq(qq)
        nick = names.get(qq) or ""
        name = (override.get(qq)
                or (info or {}).get("name")
                or nick or qq)
        if name.isdigit() and names.get(qq):
            name = names[qq]
        dialogue = format_dialogue(turns)
        if len(dialogue.strip()) < 20:
            print(f"- {qq}: 对话太短，跳过")
            continue
        if args.dry_run:
            print(f"- {name}（{qq}）: {len(turns)} 轮 / {len(dialogue)} 字")
            done += 1
            continue
        existing = sanitize_profile(
            store.get_profile(qq) or {}, [owner_real], [name])
        note = (relation_note(store, name, owner_qq)
                or relation_note(store, nick, owner_qq))
        prompt = build_profile_prompt(dialogue, name, existing, note)
        try:
            parsed = sanitize_profile(
                parse_profile(ask(provider, prompt)), [owner_real], [name])
            merged = merge_profile(existing, parsed, source=str(source_db))
            if not any(merged.get(k) for k in
                       ("summary", "style", "recent", "boundaries", "rumors")):
                print(f"- {name}（{qq}）: 模型返回空，跳过")
                continue
            store.set_profile(qq, name, merged)
            if override.get(qq):
                store.set_display_name(qq, name)
            if nick and nick != name:
                store.add_alias(name, nick)
            print(f"- {name}（{qq}）: {summary_line(merged, 70) or '已更新'}")
            ok += 1
        except Exception as exc:
            print(f"- {name}（{qq}）: 失败 {exc!r}")
        done += 1
    print(f"完成：处理 {done} 个，成功 {ok} 张")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
