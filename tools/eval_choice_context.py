"""Offline, frozen context-selection evaluation. All persons and works are synthetic.

python -B -X utf8 tools/eval_choice_context.py --validate-only
python -B -X utf8 tools/eval_choice_context.py --strict --details
"""
import argparse
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "docs/角色优化第四轮_20261213/选择留出样本.json"
FROZEN = "4ade067aea6d5ba2112775ec7182d4c4521bcc9ca1c3df19efa2b00ba7c4c485"
GROUPS = {"C": "选择、改选与理由", "H": "日常喜好", "V": "判断原则",
          "P": "身份和跨入口", "B": "拒绝、送达与删除"}
SCOPES = {
    "qq": "napcat:FriendMessage:choice-fiction-a",
    "other": "napcat:FriendMessage:choice-fiction-b",
    "window": "webchat:FriendMessage:webchat!xiaochuang_exhibition!738dd17d-e151-45d9-af94-736e311ae693",
}
PEERS = (SCOPES["qq"], SCOPES["window"].rsplit("!", 1)[0] + "!")


def validate():
    raw = FIXTURE.read_bytes().replace(b"\r\n", b"\n")
    if sha256(raw).hexdigest() != FROZEN:
        raise ValueError("样本与冻结版本不一致，无法直接比较结果")
    data = json.loads(raw)
    events = data["events"]
    owners = {}
    for key, event in events.items():
        if (event.get("scope", "qq") not in SCOPES or event["speaker"] not in ("user", "companion")
                or not 0 <= event["minute"] <= data["query_minute"]):
            raise ValueError(f"事件字段异常 {key}")
        for marker in event["keys"]:
            if (not marker or marker in owners or
                    [k for k, row in events.items() if marker in row["text"] or marker in row.get("prompt", "")] != [key]):
                raise ValueError(f"引文片段的来源不唯一 {key} {marker}")
            owners[marker] = key
    seen_cases = set()
    for case in data["cases"]:
        ident = case["id"]
        if ident in seen_cases or ident[:1] not in GROUPS or case.get("scope", "qq") not in SCOPES:
            raise ValueError(f"题号或范围异常 {ident}")
        seen_cases.add(ident)
        seen_events = set()
        removed = set()
        for step in case["steps"]:
            if step == "restart":
                continue
            name = step.removeprefix("forget:")
            if name not in events or (step != name and name not in seen_events):
                raise ValueError(f"无法重放 {ident} {step}")
            if step != name:
                removed.add(name)
            seen_events.add(name)
        wanted, allowed = set(case["want"]), set(case.get("allow", []))
        if wanted & allowed or (case.get("empty") and (wanted or allowed)):
            raise ValueError(f"预期冲突 {ident}")
        for marker in wanted | allowed:
            if marker not in owners or owners[marker] not in seen_events - removed:
                raise ValueError(f"预期缺少有效来源 {ident} {marker}")
        if any(m in case["query"] for m in (*owners, *case.get("avoid", []))):
            raise ValueError(f"提问中已包含答案或禁用片段 {ident}")
    return data, set(owners)


def score(case, markers, reply):
    if not isinstance(reply, str):
        raise TypeError("interest_reply 应返回字符串")
    wanted = set(case["want"])
    found = {s for s in markers if s in reply}
    unexpected = sorted(found - wanted - set(case.get("allow", [])))
    missing = sorted(wanted - found)
    forbidden = [s for s in case.get("avoid", []) if s in reply]
    denied = bool(case.get("empty") and reply.strip())
    return dict(id=case["id"], case=case["case"], query=case["query"],
                ok=not (unexpected or missing or forbidden or denied),
                missing=missing, unexpected=unexpected, forbidden=forbidden,
                nonempty_when_denied=denied, reply=reply)


def replay(cls, db, data, case):
    start = datetime.fromisoformat(data["start"]).timestamp()
    now = start + 60 * data["query_minute"]
    # Event times stay fixed even if a retry or an old event arrives later.
    with patch("time.time", return_value=now):
        state = cls(db)
        for step in case["steps"]:
            if step == "restart":
                state = cls(db)
                continue
            name = step.removeprefix("forget:")
            e = data["events"][name]
            person = e.get("person", "阿朵")
            scope = SCOPES[e.get("scope", "qq")]
            common = dict(viewer=person, speaker=e["speaker"])
            if step != name:
                state.forget_source(person, scope, name, **common)
            else:
                state.observe(person, scope, name, e["text"], **common,
                              delivered=e.get("delivered", False), prompt=e.get("prompt"),
                              occurred_at=start + 60 * e["minute"])
        actor = case.get("person", "阿朵")
        return state.interest_reply(actor, SCOPES[case.get("scope", "qq")], case["query"],
                                    viewer=case.get("viewer", actor), is_group=case.get("group", False),
                                    peers=PEERS if case.get("paired") else (), now=now)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("plugins/astrbot_plugin_relations"))
    parser.add_argument("--validate-only", action="store_true", help="仅核验样本，跳过插件导入和运行")
    parser.add_argument("--details", action="store_true", help="包含每题的参考文字和判定")
    parser.add_argument("--strict", action="store_true", help="任一题不合预期时以 1 退出")
    args = parser.parse_args()
    data, markers = validate()
    report = dict(fixture_sha256=FROZEN, events=len(data["events"]), cases=len(data["cases"]))
    if args.validate_only:
        print(json.dumps(dict(report, validation_only=True)))
        return 0
    sys.dont_write_bytecode = True
    source = args.source.resolve(strict=True)
    sys.path.insert(0, str(source))
    from companion_state import CompanionState
    if not callable(getattr(CompanionState, "interest_reply", None)):
        parser.error("该版本没有 interest_reply 接口")
    with tempfile.TemporaryDirectory(dir=ROOT / "tools", prefix="choice-eval-") as tmp:
        results = [score(case, markers, replay(CompanionState, Path(tmp)/f"{i}.db", data, case))
                   for i, case in enumerate(data["cases"])]
    report["source_sha256"] = {
        file.name: sha256(file.read_bytes()).hexdigest()
        for file in sorted(source.glob("*.py"))
        if file.stem in sys.modules and Path(sys.modules[file.stem].__file__).resolve() == file
    }
    totals = Counter(r["id"][0] for r in results)
    passed = Counter(r["id"][0] for r in results if r["ok"])
    report.update(correct=sum(passed.values()), wrong=len(results)-sum(passed.values()),
                  by_group={label: dict(correct=passed[tag], cases=totals[tag]) for tag, label in GROUPS.items()},
                  limits=data["limits"])
    report["results" if args.details else "differences"] = results if args.details else [r for r in results if not r["ok"]]
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(args.strict and report["wrong"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
