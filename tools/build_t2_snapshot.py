#!/usr/bin/env python
"""Rebuild the committed T2 demo snapshot (docs/t2_demo_snapshot) reproducibly.

Runs the sim scenario in artifacts/t2_snapshot_run, normalises the report's
artifact paths to repository-relative paths, writes the four snapshot files,
and removes the run directory (no databases or local absolute paths ship).

Usage (from repo root):
    python -B -X utf8 tools/build_t2_snapshot.py
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from demo_t2 import render_transcript, run_t2_demo  # noqa: E402

SNAPSHOT_FILES = {"t2_report.json", "t2_transcript.md", "t2_profile.json", "t2_day7_context.txt"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "t2_demo_snapshot")
    args = parser.parse_args()
    out = args.out.resolve()
    if not out.is_relative_to(ROOT):
        print("ERROR: snapshot output must be inside the repository: " + str(out), file=sys.stderr)
        return 2
    rel = out.relative_to(ROOT).as_posix()
    run_tmp = ROOT / "artifacts" / "t2_snapshot_run"
    if run_tmp.exists():
        shutil.rmtree(run_tmp, ignore_errors=True)
    report = run_t2_demo(out_dir=run_tmp, backend_name="sim", write_artifacts=False)
    report["artifacts"] = {
        "run_dir": rel,
        "report_json": rel + "/t2_report.json",
        "transcript_md": rel + "/t2_transcript.md",
        "profile_json": rel + "/t2_profile.json",
        "day7_context_txt": rel + "/t2_day7_context.txt",
        "snapshot_note": "快照副本：artifacts 已规范化为仓库相对路径；运行产物 run/ 不随快照分发，其余数据与源报告一致。",
    }
    out.mkdir(parents=True, exist_ok=True)
    for path in out.iterdir():
        if path.name in SNAPSHOT_FILES:
            continue
        if path.is_dir() and path.name == "run":
            shutil.rmtree(path, ignore_errors=True)
            continue
        print("WARN: unexpected file in snapshot dir left untouched: " + path.name, file=sys.stderr)
    (out / "t2_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "t2_transcript.md").write_text(render_transcript(report), encoding="utf-8")
    profile_bundle = {
        "day7": report["profile"],
        "after_correction": report["correction"]["profile_after"],
        "note": "开发者视图：六类画像槽位 + 细节记忆 + 来源；正文来自数据面（sim 模拟或 MemoraX）。",
    }
    (out / "t2_profile.json").write_text(json.dumps(profile_bundle, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "t2_day7_context.txt").write_text(report["day7"]["context_text"], encoding="utf-8")
    shutil.rmtree(run_tmp, ignore_errors=True)
    print("snapshot written: " + str(out))
    for name in sorted(SNAPSHOT_FILES):
        print("  " + name + ": " + str((out / name).stat().st_size) + " bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
