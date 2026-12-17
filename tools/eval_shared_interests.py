"""Replay private interest evidence against a plugin source folder or a release ZIP.

python -B -X utf8 tools/eval_shared_interests.py --source releases/character-0.21.3/character-0.21.3.zip
python -B -X utf8 tools/eval_shared_interests.py --strict --details
"""
import argparse
from collections import Counter
from datetime import datetime
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

from eval_judgment_context import PEERS, ROOT, SCOPES, source_hashes

FIXTURE = ROOT / "docs/角色优化第六轮_20261213/相处留出样本.json"
FROZEN = "702a18db30244ebf36a7529c0ee12ce8e7823d736e672b07c40f054409586024"
GROUPS = {"A": "自主选题与近期避让", "B": "拒绝、恢复与分寸", "C": "共同讨论与共同喜好",
          "D": "更正、撤回与重试", "P": "身份、入口和可见性"}
PERSON = "栗子"


def validate():
    raw = FIXTURE.read_bytes().replace(b"\r\n", b"\n")
    if sha256(raw).hexdigest() != FROZEN:
        raise ValueError("样本与冻结版本不一致，不能直接比较")
    data = json.loads(raw)
    events = data["events"]
    markers = {}
    for key, event in events.items():
        if (event["speaker"] not in ("user", "companion") or event.get("scope", "qq") not in SCOPES
                or not 0 <= event["minute"] < data["query_minute"]):
            raise ValueError(f"事件范围、时间或身份异常 {key}")
        marker = event.get("key")
        if marker:
            owners = [k for k, row in events.items() if marker in row["text"] or marker in row.get("prompt", "")]
            if owners != [key] or marker not in event["text"]:
                raise ValueError(f"来源标记不唯一 {key} {marker}")
            markers[key] = marker
    ids = set()
    for case in data["cases"]:
        ident = case["id"]
        if ident in ids or ident[:1] not in GROUPS or case.get("scope", "qq") not in SCOPES:
            raise ValueError(f"题号或范围异常 {ident}")
        ids.add(ident)
        seen, removed = set(), set()
        for step in case["steps"]:
            if step == "restart":
                continue
            name = step.removeprefix("forget:")
            if name not in events or (step != name and name not in seen):
                raise ValueError(f"无法回放 {ident} {step}")
            if step != name:
                removed.add(name)
            seen.add(name)
        wanted, optional = set(case["want"]), set(case.get("allow", []))
        if (wanted & optional or not (wanted | optional) <= markers.keys() & (seen - removed)
                or (case.get("silent") and wanted)
                or any(s in case["query"] for s in [*markers.values(), *case.get("avoid", [])])):
            raise ValueError(f"预期的证据互相冲突、已移除或在问题里出现 {ident}")
    return data, markers


def replay(cls, path, data, case):
    start = datetime.fromisoformat(data["start"]).timestamp()
    now = start + 60 * data["query_minute"]
    with patch("time.time", return_value=now):
        state = cls(path)
        for step in case["steps"]:
            if step == "restart":
                state = cls(path)
                continue
            name = step.removeprefix("forget:")
            row = data["events"][name]
            who = row.get("person", PERSON)
            scope = SCOPES[row.get("scope", "qq")]
            auth = dict(viewer=who, speaker=row["speaker"])
            if step == name:
                state.observe(who, scope, name, row["text"], **auth, delivered=row.get("delivered", False),
                              prompt=row.get("prompt"), occurred_at=start + 60 * row["minute"])
            else:
                state.forget_source(who, scope, name, **auth)
        who = case.get("person", PERSON)
        scope = SCOPES[case.get("scope", "qq")]
        auth = dict(viewer=case.get("viewer", who), is_group=case.get("group", False))
        query = case["query"]
        state.observe(who, scope, "query", query, **auth, occurred_at=now)
        recent = case.get("recent", [])
        ref = state.brief(who, scope, **auth, peers=PEERS if case.get("paired") else (),
                          query=query, recent=recent, last_exchange=recent,
                          allow_suggestion=not case.get("paused", False),
                          allowed=lambda title: title not in case.get("blocked", []))
        return escape(ref, quote=False)[:1100]


def score(markers, case, ref):
    found = {k for k, marker in markers.items() if marker in ref}
    wanted = set(case["want"])
    missing = sorted(markers[k] for k in wanted - found)
    unexpected = sorted(markers[k] for k in found - wanted - set(case.get("allow", [])))
    forbidden = [s for s in case.get("avoid", []) if s in ref]
    if case.get("silent") and ref.strip():
        forbidden.append("无权查看时参考段应为空")
    return dict(id=case["id"], case=case["case"], query=case["query"], reference=ref,
                ok=not (missing or unexpected or forbidden), missing=missing, unexpected=unexpected,
                forbidden=forbidden)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("plugins/astrbot_plugin_relations"),
                        help="插件目录或发布 ZIP")
    parser.add_argument("--validate-only", action="store_true", help="只核对冻结样本")
    parser.add_argument("--strict", action="store_true", help="任何场景失败时以 1 退出")
    parser.add_argument("--details", action="store_true", help="显示所有参考文本和逐题判定")
    args = parser.parse_args()
    data, markers = validate()
    report = dict(fixture_sha256=FROZEN, events=len(data["events"]), cases=len(data["cases"]))
    if args.validate_only:
        print(json.dumps(dict(report, validation_only=True)))
        return 0
    source = args.source.resolve(strict=True)
    if source.is_file():
        report["archive_sha256"] = sha256(source.read_bytes()).hexdigest()
        source = source / "plugins/astrbot_plugin_relations"
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(source))
    import companion_state
    if Path(companion_state.__file__).parent != source:
        parser.error("插件版本与指定目录不符")
    with tempfile.TemporaryDirectory(dir=ROOT / "tools", prefix="shared-eval-") as temp:
        results = []
        for i, case in enumerate(data["cases"]):
            ref = replay(companion_state.CompanionState, Path(temp) / f"trial{i}.db", data, case)
            results.append(score(markers, case, ref))
    totals = Counter(r["id"][0] for r in results)
    passed = Counter(r["id"][0] for r in results if r["ok"])
    report.update(source_sha256=source_hashes(source), correct=sum(passed.values()),
                  wrong=len(results) - sum(passed.values()),
                  by_group={label: dict(correct=passed[k], cases=totals[k]) for k, label in GROUPS.items()},
                  limits=data["limits"])
    report["results" if args.details else "differences"] = results if args.details else [r for r in results if not r["ok"]]
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(args.strict and report["wrong"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
