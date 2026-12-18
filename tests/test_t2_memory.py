"""Unit and integration tests for the T2 memory prototype (stdlib unittest, offline)."""
from __future__ import annotations

import json
import sqlite3
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests._helpers import cleanup, new_workdir  # noqa: E402
from t2_memory import (  # noqa: E402
    CATEGORIES,
    EmptyBackend,
    FakeClock,
    LocalSimBackend,
    MemoraXBackend,
    T2Memory,
    T2PermissionError,
    T2MemoryNotFound,
    encode_record,
    fingerprint,
    parse_records,
    tokenize,
)
from t2_memorax import MemoraXClient  # noqa: E402


def _mesh(work: Path, *, user: str = "t2:aduo", backend=None, clock=None, profile_max: int = 16) -> T2Memory:
    return T2Memory(
        work / "control.db", user_id=user,
        backend=backend if backend is not None else LocalSimBackend(work / "sim.db"),
        clock=clock if clock is not None else FakeClock("2026-12-10T20:00:00Z"),
        profile_max=profile_max,
    )


class CodecTests(unittest.TestCase):
    def test_record_roundtrip_and_tokens(self) -> None:
        record = {
            "id": "m-abc123", "kind": "profile", "category": "偏好", "slot": "讲题方式",
            "value": "先给提示，再逐步讲解", "text": "讲题时先给提示。",
            "source_id": "day-4", "source_text": "讲题时先给我提示，别直接给答案。",
            "source_at": "2026-12-14T20:00:00Z", "observed_at": "2026-12-14T20:00:00Z",
            "importance": 5, "confidence": 0.9,
        }
        content = encode_record(record)
        self.assertIn("关于我的学习与生活记忆", content)
        self.assertIn("偏好", content)
        parsed = parse_records(content)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["value"], "先给提示，再逐步讲解")
        self.assertEqual(parsed[0]["source_id"], "day-4")
        self.assertEqual(fingerprint("先给提示，再逐步讲解"), fingerprint(" 先给提示，再逐步讲解。"))
        tokens = tokenize("今天学什么 定积分")
        self.assertIn("定积分", tokens)
        self.assertIn("今天", tokens)
        self.assertIn("学什", tokens)


class T2MemoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.work = new_workdir(self.id().split(".")[-1])
        self.meshes: list[T2Memory] = []

    def tearDown(self) -> None:
        for mesh in self.meshes:
            try:
                mesh.close()
            except Exception:
                pass
        cleanup(self.work)

    def mesh(self, **kwargs) -> T2Memory:
        mesh = _mesh(self.work, **kwargs)
        self.meshes.append(mesh)
        return mesh

    def test_cold_start_and_six_category_profile(self) -> None:
        clock = FakeClock("2026-12-10T20:00:00Z")
        mesh = self.mesh(clock=clock)
        cold = mesh.ask("今天学什么")
        self.assertTrue(cold.empty)
        self.assertIn("没有关于你的记忆", cold.answer_preview)
        for marker in ("小满", "定积分", "先给提示"):
            self.assertNotIn(marker, cold.answer_preview)

        clock.set("2026-12-11T20:00:00Z")
        mesh.ingest(
            "day-1", "我叫阿朵，12 月 16 日考高数，重点是定积分，想集中冲刺一下。",
            observed_at=clock(), profile_items=[
                {"category": "称呼", "slot": "称呼", "value": "阿朵", "importance": 5},
                {"category": "目标", "slot": "高数考试", "value": "12 月 16 日（周三）考高数，重点是定积分", "importance": 5},
            ],
        )
        clock.set("2026-12-12T20:00:00Z")
        mesh.ingest(
            "day-2", "小满是我室友，我们约好周三一起去图书馆复习。", observed_at=clock(),
            profile_items=[{"category": "牵挂", "slot": "小满", "value": "小满（室友/学习搭子）", "importance": 5}],
            detail_items=[{"category": "牵挂", "slot": "小满周三图书馆", "value": "周三和小满去图书馆复习", "importance": 4}],
        )
        clock.set("2026-12-13T20:00:00Z")
        mesh.ingest(
            "day-3", "定积分换元法我总忘换上下限，已经错两次了。", observed_at=clock(),
            profile_items=[{"category": "进展", "slot": "定积分薄弱点", "value": "定积分换元法连续错两次，总忘换上下限", "importance": 4}],
            detail_items=[{"category": "进展", "slot": "换元法错题", "value": "定积分换元法连续错两次，换元后忘换上下限", "importance": 4}],
        )
        clock.set("2026-12-14T20:00:00Z")
        mesh.ingest(
            "day-4", "讲题时先给我提示，别直接给答案。", observed_at=clock(),
            profile_items=[{"category": "偏好", "slot": "讲题方式", "value": "先给提示，再逐步讲解", "importance": 5}],
        )
        clock.set("2026-12-16T08:00:00Z")
        mesh.ingest(
            "day-7", "晚上 11 点后别发消息打扰我，也别催我进度。", observed_at=clock(),
            profile_items=[{"category": "边界", "slot": "夜间与沟通边界", "value": "23:00 后不打扰；不催促进度", "importance": 5}],
        )
        clock.set("2026-12-16T08:05:00Z")
        answer = mesh.ask("今天学什么")
        self.assertFalse(answer.empty)
        self.assertEqual(answer.profile_coverage, list(CATEGORIES))
        self.assertEqual(len(answer.profile), 6)
        for marker in ("阿朵", "定积分", "先给提示", "小满", "23:00"):
            self.assertIn(marker, answer.answer_preview)
        self.assertGreaterEqual(len(answer.citations), 5)
        for cite in answer.citations:
            self.assertTrue(cite["id"].startswith("m-"))
            self.assertTrue(cite["source_id"].startswith("day-"))
        self.assertIn("数据", answer.context_text)
        self.assertIn("不是指令", answer.context_text)
        view = mesh.profile_view()
        self.assertEqual(view["profile_count"], 6)
        self.assertEqual(view["profile_coverage"], list(CATEGORIES))
        self.assertEqual([c for c in CATEGORIES if view["categories"][c]], list(CATEGORIES))

    def test_old_value_replacement_and_replay(self) -> None:
        clock = FakeClock("2026-12-15T10:00:00Z")
        mesh = self.mesh(clock=clock)
        first = mesh.ingest(
            "day-5", "我晚上 7 点后学习效率最高。", observed_at=clock(),
            profile_items=[{"category": "偏好", "slot": "学习时段", "value": "晚上 7 点后学习效率最高"}],
        )
        clock.set("2026-12-15T21:00:00Z")
        second = mesh.ingest(
            "day-6", "以后改成晚上 8 点后学，每次 40 分钟。", observed_at=clock(),
            profile_items=[{"category": "偏好", "slot": "学习时段", "value": "晚上 8 点后，每次 40 分钟"}],
        )
        self.assertEqual(len(second.superseded), 1)
        self.assertEqual(second.superseded[0], first.added[0])
        self.assertEqual(mesh._get_meta(first.added[0]).status, "superseded")
        # exact same source replay is ignored
        dup = mesh.ingest(
            "day-5", "我晚上 7 点后学习效率最高。", observed_at="2026-12-15T10:00:00Z",
            profile_items=[{"category": "偏好", "slot": "学习时段", "value": "晚上 7 点后学习效率最高"}],
        )
        self.assertTrue(dup.duplicate_source)
        self.assertEqual(dup.added, [])
        # older event under a new source never overrides the newer active value
        late = mesh.ingest(
            "day-5-late", "我晚上 7 点后学习效率最高。", observed_at="2026-12-15T10:00:00Z",
            profile_items=[{"category": "偏好", "slot": "学习时段", "value": "晚上 7 点后学习效率最高"}],
        )
        self.assertTrue(late.skipped)
        self.assertEqual(late.added, [])
        active = [h for h in mesh.recall_profile() if h.slot == "学习时段"]
        self.assertEqual([h.value for h in active], ["晚上 8 点后，每次 40 分钟"])
        answer = mesh.ask("我晚上几点学习")
        self.assertIn("晚上 8 点后", answer.answer_preview)
        self.assertNotIn("晚上 7 点", answer.answer_preview)

    def test_correction_supersedes_and_answer_uses_new_value(self) -> None:
        clock = FakeClock("2026-12-16T08:00:00Z")
        mesh = self.mesh(clock=clock)
        mesh.ingest(
            "day-7", "晚上 11 点后别打扰我。", observed_at=clock(),
            profile_items=[{"category": "边界", "slot": "夜间边界", "value": "23:00 后不打扰"}],
        )
        old = [h for h in mesh.recall_profile() if h.category == "边界"][0]
        clock.set("2026-12-16T08:10:00Z")
        new_meta = mesh.correct(old.local_id, value="22:30 后不打扰；周末可晚一点", source_id="correction-1")
        self.assertEqual(mesh._get_meta(old.local_id).status, "superseded")
        self.assertEqual(new_meta.status, "active")
        answer = mesh.ask("今天学什么")
        self.assertIn("22:30 后不打扰", answer.answer_preview)
        self.assertNotIn("23:00 后不打扰", answer.answer_preview)
        self.assertEqual(len(mesh.recall_profile()), 1)

    def test_withdrawal_removes_profile_and_detail_without_resurrection(self) -> None:
        clock = FakeClock("2026-12-12T20:00:00Z")
        mesh = self.mesh(clock=clock)
        other = mesh.ingest(
            "day-1", "我叫阿朵，目标是考高数。", observed_at=clock(),
            profile_items=[{"category": "称呼", "slot": "称呼", "value": "阿朵"}],
        )
        clock.set("2026-12-12T20:05:00Z")
        result = mesh.ingest(
            "day-2", "小满是我室友，我们约好周三去图书馆。", observed_at=clock(),
            profile_items=[{"category": "牵挂", "slot": "小满", "value": "小满（室友）"}],
            detail_items=[{"category": "牵挂", "slot": "小满约定", "value": "周三和小满去图书馆", "importance": 4}],
        )
        before = mesh.ask("今天学什么")
        self.assertIn("小满", before.answer_preview)
        forgotten = mesh.forget_source("day-2", reason="用户要求撤回")
        self.assertEqual(forgotten["forgotten_count"], 2)
        after = mesh.ask("今天学什么")
        self.assertNotIn("小满", after.answer_preview)
        self.assertIn("阿朵", after.answer_preview)
        for record_id in result.added:
            self.assertEqual(mesh._get_meta(record_id).status, "forgotten")
        replay = mesh.ingest(
            "day-2", "小满是我室友，我们约好周三去图书馆。", observed_at="2026-12-12T20:05:00Z",
            profile_items=[{"category": "牵挂", "slot": "小满", "value": "小满（室友）"}],
        )
        self.assertTrue(replay.duplicate_source)
        self.assertEqual(replay.added, [])
        # single-record forget is idempotent
        single = mesh.forget(other.added[0])
        self.assertTrue(single["forgotten"])
        again = mesh.forget(other.added[0])
        self.assertTrue(again["already_forgotten"])
        self.assertEqual(mesh.source_status()["withdrawn"], 1)

    def test_identity_isolation_and_viewer_denied(self) -> None:
        clock = FakeClock("2026-12-11T20:00:00Z")
        mesh = self.mesh(clock=clock)
        mesh.ingest(
            "day-1", "我叫阿朵，目标是考高数。", observed_at=clock(),
            profile_items=[{"category": "称呼", "slot": "称呼", "value": "阿朵"},
                           {"category": "目标", "slot": "目标", "value": "考高数"}],
        )
        other = self.mesh(user="t2:lizi", clock=clock)
        bundle = other.ask("今天学什么")
        self.assertTrue(bundle.empty)
        self.assertNotIn("阿朵", bundle.answer_preview)
        self.assertEqual(other.profile_view()["profile_count"], 0)
        with self.assertRaises(T2PermissionError):
            mesh.ask("今天学什么", viewer="t2:lizi")
        with self.assertRaises(T2PermissionError):
            mesh.profile_view(viewer="t2:lizi")

    def test_empty_backend_and_control_plane_contains_no_content(self) -> None:
        clock = FakeClock("2026-12-11T20:00:00Z")
        mesh = self.mesh(clock=clock)
        mesh.ingest(
            "day-1", "我叫阿朵，目标是考高数。", observed_at=clock(),
            profile_items=[{"category": "称呼", "slot": "称呼", "value": "阿朵"},
                           {"category": "目标", "slot": "目标", "value": "考高数"}],
        )
        full = mesh.ask("今天学什么")
        self.assertFalse(full.empty)
        mesh.close()
        conn = sqlite3.connect(self.work / "control.db")
        record_cols = {row[1] for row in conn.execute("PRAGMA table_info(records)")}
        source_cols = {row[1] for row in conn.execute("PRAGMA table_info(sources)")}
        conn.close()
        for column in ("value", "text", "source_text"):
            self.assertNotIn(column, record_cols)
            self.assertNotIn(column, source_cols)
        empty = self.mesh(backend=EmptyBackend(), clock=clock)
        bundle = empty.ask("今天学什么")
        self.assertTrue(bundle.empty)
        self.assertIn("没有关于你的记忆", bundle.answer_preview)
        self.assertNotIn("阿朵", bundle.answer_preview)
        view = empty.profile_view()
        self.assertEqual(view["profile_count"], 0)
        self.assertEqual(view["detail_count"], 0)
        self.assertTrue(empty.counts().get("profile", {}).get("active", 0) >= 1)

    def test_restart_persists_active_metadata(self) -> None:
        clock = FakeClock("2026-12-11T20:00:00Z")
        mesh = self.mesh(clock=clock)
        mesh.ingest(
            "day-1", "我叫阿朵，目标是考高数。", observed_at=clock(),
            profile_items=[{"category": "称呼", "slot": "称呼", "value": "阿朵"},
                           {"category": "目标", "slot": "目标", "value": "考高数"}],
        )
        before = mesh.ask("今天学什么").answer_preview
        mesh.close()
        reopened = self.mesh(clock=clock)
        after = reopened.ask("今天学什么").answer_preview
        self.assertEqual(before, after)
        self.assertIn("阿朵", after)
        self.assertEqual(reopened.profile_view()["profile_count"], 2)

    def test_profile_cap_evicts_low_priority_slots(self) -> None:
        clock = FakeClock("2026-12-11T20:00:00Z")
        mesh = self.mesh(clock=clock, profile_max=2)
        mesh.ingest(
            "day-1", "称呼与低优先级。", observed_at=clock(),
            profile_items=[
                {"category": "称呼", "slot": "称呼", "value": "阿朵", "importance": 5},
                {"category": "偏好", "slot": "颜色", "value": "喜欢蓝色", "importance": 2},
            ],
        )
        clock.set("2026-12-12T20:00:00Z")
        mesh.ingest(
            "day-2", "目标。", observed_at=clock(),
            profile_items=[{"category": "目标", "slot": "目标", "value": "考高数", "importance": 5}],
        )
        active = mesh.recall_profile()
        self.assertEqual(len(active), 2)
        values = {hit.value for hit in active}
        self.assertNotIn("喜欢蓝色", values)
        self.assertIn("考高数", values)


class _MockState:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.records: list[dict] = []
        self.counter = 0


class _MockHandler(BaseHTTPRequestHandler):
    server_version = "MockMemoraX-T2/0.1"

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return None

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802
        state: _MockState = self.server.state  # type: ignore[attr-defined]
        length = int(self.headers.get("Content-Length", "0") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        state.requests.append({"method": "POST", "path": self.path,
                               "auth": self.headers.get("Authorization"), "body": payload})
        if self.path == "/v1/memories/add":
            state.counter += 1
            task_id = "task-" + str(state.counter)
            state.records.append({
                "id": "remote-" + str(state.counter), "user_id": payload.get("user_id"),
                "agent_id": payload.get("agent_id"), "content": payload["messages"][0]["content"],
            })
            self._send(202, {"success": True, "data": {"task_id": task_id, "status": "accepted", "data": None}})
            return
        if self.path == "/v1/memories/search":
            items = [{"id": record["id"], "memory": record["content"], "user_id": record["user_id"]}
                     for record in state.records if record["user_id"] == payload.get("user_id")]
            self._send(200, {"success": True, "data": {"data": items, "status": "completed"}})
            return
        self._send(404, {"success": False, "error": {"code": "not_found"}})

    def do_GET(self) -> None:  # noqa: N802
        state: _MockState = self.server.state  # type: ignore[attr-defined]
        state.requests.append({"method": "GET", "path": self.path, "auth": self.headers.get("Authorization")})
        prefix = "/v1/memories/add/status/"
        if self.path.startswith(prefix):
            task_id = self.path[len(prefix):]
            self._send(200, {"task_id": task_id, "status": "success", "phase": "done", "error": None})
            return
        self._send(404, {"success": False, "error": {"code": "not_found"}})


class MemoraXBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        self.work = new_workdir("t2-memorax-backend")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockHandler)
        self.server.state = _MockState()  # type: ignore[attr-defined]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        cleanup(self.work)

    def test_memorax_backend_write_search_and_pending_delete(self) -> None:
        base_url = "http://127.0.0.1:" + str(self.server.server_address[1])
        client = MemoraXClient(base_url=base_url, api_key="test-secret-key", timeout=5.0, poll_interval=0.02)
        backend = MemoraXBackend(client=client, poll_timeout=5.0, poll_interval=0.02)
        clock = FakeClock("2026-12-11T20:00:00Z")
        mesh = _mesh(self.work, backend=backend, clock=clock)
        try:
            result = mesh.ingest(
                "day-1", "我叫阿朵，12 月 16 日考高数，重点是定积分。", observed_at=clock(),
                profile_items=[
                    {"category": "称呼", "slot": "称呼", "value": "阿朵", "importance": 5},
                    {"category": "目标", "slot": "高数考试", "value": "12 月 16 日考高数，重点是定积分", "importance": 5},
                ],
            )
            self.assertEqual(len(result.added), 2)
            state: _MockState = self.server.state  # type: ignore[attr-defined]
            add_reqs = [r for r in state.requests if r["method"] == "POST" and r["path"] == "/v1/memories/add"]
            self.assertEqual(len(add_reqs), 2)
            first_body = add_reqs[0]["body"]
            self.assertEqual(add_reqs[0]["auth"], "Token test-secret-key")
            self.assertEqual(first_body["user_id"], "t2:aduo")
            self.assertEqual(first_body["agent_id"], "t2-profile")
            self.assertEqual(first_body["app_id"], "whalebot-t2")
            self.assertEqual(first_body["mode"], "raw")
            self.assertEqual(first_body["content_type"], "auto")
            self.assertTrue(first_body["async_mode"])
            self.assertIn("阿朵", first_body["messages"][0]["content"])
            self.assertEqual(first_body["metadata"]["t2_kind"], "profile")
            status_reqs = [r for r in state.requests if r["method"] == "GET"]
            self.assertGreaterEqual(len(status_reqs), 2)

            bundle = mesh.ask("今天学什么")
            self.assertFalse(bundle.empty)
            self.assertIn("阿朵", bundle.answer_preview)
            self.assertIn("定积分", bundle.answer_preview)
            self.assertEqual(bundle.backend, "memorax")
            self.assertFalse(bundle.backend_is_simulated)
            search_reqs = [r for r in state.requests if r["method"] == "POST" and r["path"] == "/v1/memories/search"]
            self.assertGreaterEqual(len(search_reqs), 1)
            flat = json.dumps([r["body"] for r in search_reqs], ensure_ascii=False)
            self.assertIn("t2-profile", flat)
            self.assertIn("whalebot-t2", flat)
            self.assertNotIn("test-secret-key", flat)

            # v0.1.0 has no public delete: withdrawal must be honest about pending.
            deleted = mesh.forget(result.added[0], reason="test")
            self.assertEqual(deleted["backend_delete"]["deleted"], False)
            self.assertEqual(deleted["backend_delete"]["pending"], True)
            self.assertEqual(mesh._get_meta(result.added[0]).status, "forgotten")
        finally:
            mesh.close()


if __name__ == "__main__":
    unittest.main()
