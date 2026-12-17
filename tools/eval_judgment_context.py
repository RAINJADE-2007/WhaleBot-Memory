"""Offline selection of evidence for independent judgments. Uses fictional data only.

python -B -X utf8 tools/eval_judgment_context.py --source releases/character-0.20.0/character-0.20.0.zip
python -B -X utf8 tools/eval_judgment_context.py --strict --details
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

from eval_choice_context import PEERS, ROOT, SCOPES

FIXTURE = ROOT / "docs/角色优化第五轮_20261213/判断留出样本.json"
FROZEN = "e2e345abe0cb96733a973763b03787d4a295d7cadc874be02c44088d8f917493"
GROUPS = {"N": "新问题与用户立场", "R": "按新条件重审", "H": "回忆与改选归属",
          "G": "修订、撤回与复述", "P": "配对与可见范围"}
DEFAULT_PERSON = "简梨"


def validate():
    raw = FIXTURE.read_bytes().replace(b"\r\n", b"\n")
    if sha256(raw).hexdigest() != FROZEN:
        raise ValueError("留出样本已改变，无法直接比较前后结果")
    data = json.loads(raw)
    events = data["events"]
    markers = set()
    for name, row in events.items():
        if (not 0 <= row["minute"] < data["query_minute"] or row.get("scope", "qq") not in SCOPES
                or row["speaker"] not in {"companion", "user"} or not row["keys"]):
            raise ValueError(f"事件异常 {name}")
        for marker in row["keys"]:
            if (not marker or marker in markers or marker not in row["text"]
                    or any(marker in e["text"] or marker in e.get("prompt", "")
                           for k, e in events.items() if k != name)):
                raise ValueError(f"引文没有唯一来源 {name} {marker}")
            markers.add(marker)
    ids = set()
    for case in data["cases"]:
        ident = case["id"]
        if (ident in ids or ident[:1] not in GROUPS or case.get("scope", "qq") not in SCOPES
                or any(k in case["query"] for k in markers | set(case.get("avoid", [])))):
            raise ValueError(f"题号、范围或提问泄题 {ident}")
        ids.add(ident)
        seen, removed = set(), set()
        for step in case["steps"]:
            if step == "restart":
                continue
            name = step.removeprefix("forget:")
            if name not in events or (step != name and name not in seen):
                raise ValueError(f"无效步骤 {ident} {step}")
            if step != name:
                removed.add(name)
            seen.add(name)
        if not set(case["want"]) <= seen - removed:
            raise ValueError(f"要求命中已删除或未使用的发言 {ident}")
    return data, markers


def replay(cls, db, data, case):
    start = datetime.fromisoformat(data["start"]).timestamp()
    now = start + 60 * data["query_minute"]
    with patch("time.time", return_value=now):
        state = cls(db)
        for step in case["steps"]:
            if step == "restart":
                state = cls(db)
                continue
            name = step.removeprefix("forget:")
            row = data["events"][name]
            actor = row.get("person", DEFAULT_PERSON)
            scope = SCOPES[row.get("scope", "qq")]
            common = dict(viewer=actor, speaker=row["speaker"])
            if step != name:
                state.forget_source(actor, scope, name, **common)
            else:
                state.observe(actor, scope, name, row["text"], **common, prompt=row.get("prompt"),
                              delivered=row.get("delivered", False), occurred_at=start + 60 * row["minute"])
        actor = case.get("person", DEFAULT_PERSON)
        scope = SCOPES[case.get("scope", "qq")]
        query = case["query"]
        access = dict(viewer=case.get("viewer", actor), is_group=case.get("group", False))
        # As in main.on_message, capture the incoming turn before the private reference is built.
        state.observe(actor, scope, "query", query, **access, occurred_at=now)
        reference = state.brief(actor, scope, **access, query=query, recent=[], last_exchange=[],
                                peers=PEERS if case.get("paired") else (),
                                allowed=lambda title: title not in case.get("blocked", []))
        # Only the first component of main.inject_relations' reference block is in scope.
        return escape(reference, quote=False)[:1100]


def score(data, case, markers, excerpt):
    wanted = {key for name in case["want"] for key in data["events"][name]["keys"]}
    found = {key for key in markers if key in excerpt}
    forbidden = [key for key in case.get("avoid", []) if key in excerpt]
    return dict(id=case["id"], case=case["case"], query=case["query"], ok=found == wanted and not forbidden,
                missing=sorted(wanted - found), unexpected=sorted(found - wanted), forbidden=forbidden,
                reference=excerpt)


def source_hashes(source):
    # Resolve the actual imports, including companion modules loaded directly from the release ZIP.
    files = {}
    for module in list(sys.modules.values()):
        path = getattr(module, "__file__", None)
        if path and Path(path).parent == source and path.endswith(".py"):
            files[Path(path).name] = sha256(module.__loader__.get_data(path)).hexdigest()
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("plugins/astrbot_plugin_relations"),
                        help="插件目录或角色发布 ZIP")
    parser.add_argument("--validate-only", action="store_true", help="只验证冻结样本，不导入插件")
    parser.add_argument("--details", action="store_true", help="包含全部参考段，默认仅输出失败场景")
    parser.add_argument("--strict", action="store_true", help="有任一错误时返回 1")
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
        parser.error("导入的角色模块与选定版本不一致")
    report["source_sha256"] = source_hashes(source)
    with tempfile.TemporaryDirectory(dir=ROOT / "tools", prefix="judgment-eval-") as tmp:
        results = []
        for i, case in enumerate(data["cases"]):
            reference = replay(companion_state.CompanionState, Path(tmp) / f"{i}.db", data, case)
            results.append(score(data, case, markers, reference))
    totals = Counter(r["id"][0] for r in results)
    passed = Counter(r["id"][0] for r in results if r["ok"])
    report.update(correct=sum(passed.values()), wrong=len(results) - sum(passed.values()),
                  by_group={name: dict(correct=passed[k], cases=totals[k]) for k, name in GROUPS.items()},
                  limits=data["limits"])
    report["results" if args.details else "differences"] = results if args.details else [r for r in results if not r["ok"]]
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(args.strict and report["wrong"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
