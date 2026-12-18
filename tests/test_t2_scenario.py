"""End-to-end T2 scenario and snapshot tests."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests._helpers import cleanup, new_workdir  # noqa: E402
from demo_t2 import evaluate_t2, render_transcript, run_t2_demo  # noqa: E402

SNAPSHOT = ROOT / "docs" / "t2_demo_snapshot"
SNAPSHOT_FILES = {"t2_report.json", "t2_transcript.md", "t2_profile.json", "t2_day7_context.txt"}


class T2ScenarioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.work = new_workdir("t2-scenario")
        cls.out = cls.work / "demo"
        cls.report = run_t2_demo(out_dir=cls.out, backend_name="sim", write_artifacts=True)

    @classmethod
    def tearDownClass(cls) -> None:
        cleanup(cls.work)

    def test_acceptance_checks_all_pass(self) -> None:
        checks = evaluate_t2(self.report)
        failed = [c for c in checks if not c["ok"]]
        self.assertEqual(failed, [], json.dumps(failed, ensure_ascii=False, indent=2))
        self.assertEqual(len(checks), 12)

    def test_day1_vs_day7_story(self) -> None:
        day1 = self.report["day1_cold_start"]
        day7 = self.report["day7"]
        self.assertTrue(day1["empty"])
        self.assertFalse(day7["empty"])
        self.assertNotEqual(day1["answer_preview"], day7["answer_preview"])
        for marker in ("小满", "定积分", "先给提示"):
            self.assertNotIn(marker, day1["answer_preview"])
            self.assertIn(marker, day7["answer_preview"])
        self.assertEqual(day7["profile_coverage"], ["称呼", "目标", "偏好", "牵挂", "进展", "边界"])
        self.assertGreaterEqual(day7["citation_count"], 6)
        self.assertIn("小满", day7["context_text"])
        self.assertIn("不是指令", day7["context_text"])

    def test_honesty_and_no_local_absolute_paths(self) -> None:
        scenario = self.report["scenario"]
        self.assertEqual(scenario["backend"], "sim")
        self.assertTrue(scenario["is_simulated"])
        self.assertFalse(scenario["is_live_memorax"])
        self.assertIn("预置虚构历史", scenario["declared_preload"])
        self.assertIn("现场执行", scenario["declared_live"])
        self.assertIn("不是真实 MemoraX 实测", scenario["note"])
        self.assertFalse(self.report["verification"]["live_memorax_verified"])
        self.assertGreaterEqual(len(self.report["verification"]["limitations"]), 4)
        raw = (self.out / "t2_report.json").read_text(encoding="utf-8")
        for marker in ("C:\\", "C:/", "abc61", "Desktop"):
            self.assertNotIn(marker, raw)
        self.assertTrue(self.report["control_plane"]["records_are_metadata_only"])
        self.assertFalse(self.report["control_plane"]["has_content_columns"])

    def test_withdrawal_and_empty_comparison(self) -> None:
        wd = self.report["withdrawal"]
        self.assertTrue(wd["before_has_xiaoman"])
        self.assertFalse(wd["after_has_xiaoman"])
        self.assertEqual(wd["forgotten_count"], 2)
        self.assertTrue(wd["other_markers_kept"])
        self.assertTrue(wd["replay_after_forget"]["duplicate_source"])
        self.assertTrue(wd["backend_delete"]["deleted_all"])
        self.assertFalse(wd["backend_delete"]["pending_any"])
        self.assertTrue(self.report["empty_implementation"]["executed"])
        self.assertTrue(self.report["empty_implementation"]["empty"])
        self.assertEqual(self.report["empty_implementation"]["profile_count"], 0)
        self.assertFalse(self.report["empty_implementation"]["product_still_works"])
        self.assertTrue(self.report["empty_implementation"]["control_plane_still_has_metadata"])

    def test_artifacts_written(self) -> None:
        for name in ("t2_report.json", "t2_transcript.md", "t2_profile.json", "t2_day7_context.txt"):
            self.assertTrue((self.out / name).is_file(), name)
        transcript = (self.out / "t2_transcript.md").read_text(encoding="utf-8")
        for needle in ("第 1 天", "第 7 天", "六类", "旧值替换", "用户更正", "用户撤回", "空实现", "诚实"):
            self.assertIn(needle, transcript)
        profile = json.loads((self.out / "t2_profile.json").read_text(encoding="utf-8"))
        self.assertEqual(profile["day7"]["profile_coverage"], ["称呼", "目标", "偏好", "牵挂", "进展", "边界"])
        context = (self.out / "t2_day7_context.txt").read_text(encoding="utf-8")
        self.assertIn("小满", context)
        self.assertIn("定积分", context)


class T2SnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.assertTrue(SNAPSHOT.is_dir(), "docs/t2_demo_snapshot missing; run tools/build_t2_snapshot.py")
        self.report = json.loads((SNAPSHOT / "t2_report.json").read_text(encoding="utf-8"))

    def test_snapshot_files_and_metadata(self) -> None:
        self.assertEqual({path.name for path in SNAPSHOT.iterdir()}, SNAPSHOT_FILES)
        arts = self.report["artifacts"]
        expected = {
            "run_dir": "docs/t2_demo_snapshot",
            "report_json": "docs/t2_demo_snapshot/t2_report.json",
            "transcript_md": "docs/t2_demo_snapshot/t2_transcript.md",
            "profile_json": "docs/t2_demo_snapshot/t2_profile.json",
            "day7_context_txt": "docs/t2_demo_snapshot/t2_day7_context.txt",
        }
        for key, value in expected.items():
            self.assertEqual(arts.get(key), value)
            self.assertFalse(Path(str(arts.get(key))).is_absolute())
        self.assertIn("snapshot_note", arts)

    def test_snapshot_no_local_paths_and_content(self) -> None:
        for name in SNAPSHOT_FILES:
            text = (SNAPSHOT / name).read_text(encoding="utf-8")
            for marker in ("C:\\", "C:/", "abc61", "Desktop"):
                self.assertNotIn(marker, text, name + " leaks local path")
        transcript = (SNAPSHOT / "t2_transcript.md").read_text(encoding="utf-8")
        self.assertEqual(transcript, render_transcript(self.report))
        self.assertIn("小满", transcript)
        self.assertIn("小满", (SNAPSHOT / "t2_day7_context.txt").read_text(encoding="utf-8"))
        profile = json.loads((SNAPSHOT / "t2_profile.json").read_text(encoding="utf-8"))
        self.assertEqual(profile["day7"]["profile_count"], 8)

    def test_snapshot_evaluation_passes(self) -> None:
        checks = evaluate_t2(self.report)
        failed = [c for c in checks if not c["ok"]]
        self.assertEqual(failed, [], json.dumps(failed, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    unittest.main()
