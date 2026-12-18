#!/usr/bin/env python
"""Acceptance evaluation for the T2 seven-day replay.

Runs the declared T2 scenario (Day 1 cold start -> 7 days -> Day 7 same question,
old-value replacement/replay, correction, withdrawal, identity isolation,
restart, empty-implementation control) and checks the T2 review criteria plus
the cost-of-memory test.

Examples:
    python -B -X utf8 tools/eval_t2_replay.py --strict
    python -B -X utf8 tools/eval_t2_replay.py --strict --details
    python -B -X utf8 tools/eval_t2_replay.py --backend memorax --strict   # real key required
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from demo_t2 import evaluate_t2, run_t2_demo  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--backend", choices=["sim", "memorax"], default="sim",
                        help="backend for the evaluation run (default: sim; memorax needs a real key)")
    parser.add_argument("--out", type=Path, default=ROOT / "artifacts" / "t2_eval")
    parser.add_argument("--details", action="store_true", help="show every check, not only failures")
    parser.add_argument("--strict", action="store_true", help="exit 1 when any check fails")
    args = parser.parse_args()
    try:
        report = run_t2_demo(out_dir=args.out, backend_name=args.backend, write_artifacts=True)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False, indent=2))
        return 2
    checks = evaluate_t2(report)
    passed = sum(1 for c in checks if c["ok"])
    failed = [c for c in checks if not c["ok"]]
    summary = {
        "ok": not failed,
        "passed": passed,
        "failed": len(failed),
        "total": len(checks),
        "backend": report["scenario"]["backend"],
        "report_path": str((args.out / "t2_report.json").resolve()),
        "checks": checks if args.details else failed,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return int(bool(args.strict and failed))


if __name__ == "__main__":
    raise SystemExit(main())
