"""Offline tests for the slim T2 MemoraX client (t2_memorax.py).

All HTTP tests run against an in-process ThreadingHTTPServer on 127.0.0.1:0;
no external network, no real API key, no 0o700 temp directories.

Run from the repository root:
    python -B -X utf8 -m unittest tests.test_t2_memorax -v
"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import threading
import time
import unittest
import urllib.parse
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from t2_memorax import (  # noqa: E402
    MemoraXAuthError,
    MemoraXClient,
    MemoraXConfigError,
    MemoraXConflictError,
    MemoraXConnectionError,
    MemoraXError,
    MemoraXInvalidJSONError,
    MemoraXInvalidRequestError,
    MemoraXNotFoundError,
    MemoraXRateLimitError,
    MemoraXResponseError,
    MemoraXServerError,
    MemoraXTaskFailedError,
    MemoraXTimeoutError,
    MemoraXValidationError,
    MemoraXWaitTimeoutError,
    TransportResponse,
    request_id_of,
    search_items,
    task_id_of,
    to_timestamp_ms,
)

TEST_KEY = "unit-test-t2-not-a-real-key-0001"
LOGGER_NAME = "t2_memorax"
DT_UTC = dt.datetime(2026, 11, 6, 0, 0, 0, tzinfo=dt.timezone.utc)
DT_MS = 1793923200000
DT_UTC8 = dt.datetime(2026, 11, 6, 8, 0, 0, tzinfo=dt.timezone(dt.timedelta(hours=8)))
_ENV_KEYS = (
    "MEMORAX_API_KEY", "MEMORAX_BASE_URL",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy",
    "NO_PROXY", "no_proxy",
)
_MESSAGE = [{"role": "user", "content": "T2 记忆：偏好晨间学习。"}]


# ---------------------------------------------------------------------------
# Local mock MemoraX server
# ---------------------------------------------------------------------------


def _match(item: Any, filters: Any) -> bool:
    if not filters:
        return True
    if not isinstance(filters, dict):
        return False
    for key, value in filters.items():
        if key == "and":
            if not isinstance(value, list) or not all(_match(item, cond) for cond in value):
                return False
        elif key == "or":
            if not isinstance(value, list) or not any(_match(item, cond) for cond in value):
                return False
        else:
            if not isinstance(value, dict):
                return False
            actual = item.get(key)
            for op, expected in value.items():
                if op == "eq" and actual != expected:
                    return False
                elif op == "in" and (not isinstance(expected, list) or actual not in expected):
                    return False
                elif op == "gte" and (actual is None or str(actual) < str(expected)):
                    return False
                elif op == "gt" and (actual is None or str(actual) <= str(expected)):
                    return False
                elif op == "lt" and (actual is None or str(actual) >= str(expected)):
                    return False
                elif op == "lte" and (actual is None or str(actual) > str(expected)):
                    return False
                elif op not in {"eq", "in", "gte", "gt", "lt", "lte"}:
                    return False
    return True


class _State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []
        self.scripted: deque[dict[str, Any]] = deque()
        self.memories: list[dict[str, Any]] = []
        self.status_plan: list[str] = []
        self.default_status = "success"
        self.failed_error: dict[str, Any] | None = {
            "code": "write_rejected",
            "reason": "content_rejected",
            "message": "mock write failed",
            "details": {"stage": "mock"},
            "hint": "synthetic failure",
        }
        self.add_seq = 0
        self.memory_seq = 0
        self.status_seq = 0
        self.search_seq = 0


class _Handler(BaseHTTPRequestHandler):
    server_version = "MockMemoraX/0.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def do_POST(self) -> None:  # noqa: N802
        self._handle()

    def do_GET(self) -> None:  # noqa: N802
        self._handle()

    def _send(self, status: int, body: Any, headers: dict[str, str] | None = None, content_type: str = "application/json") -> None:
        if isinstance(body, (dict, list)):
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            data = body.encode("utf-8")
        elif body is None:
            data = b""
        else:
            data = bytes(body)
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)
            self.wfile.flush()
        except OSError:
            # Client disconnected early (timeout tests on Windows raise
            # ConnectionAbortedError); nothing to do in a mock server.
            pass

    def _handle(self) -> None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length > 0 else b""
        body_text = raw.decode("utf-8", errors="replace")
        parsed: Any = None
        if body_text.strip():
            try:
                parsed = json.loads(body_text.lstrip("\ufeff"))
            except ValueError:
                parsed = None
        headers = {str(k).lower(): str(v) for k, v in self.headers.items()}
        record = {"method": self.command, "path": self.path, "headers": headers, "body_text": body_text, "json": parsed}
        state: _State = self.server.state  # type: ignore[attr-defined]
        with state.lock:
            state.requests.append(record)
            scripted = state.scripted.popleft() if state.scripted else None
        if scripted is not None:
            delay = float(scripted.get("delay", 0.0))
            if delay > 0:
                time.sleep(delay)
            self._send(scripted["status"], scripted["body"], scripted.get("headers"), scripted.get("content_type", "application/json"))
            return
        auth = self.headers.get("Authorization") or ""
        if not (auth.startswith("Token ") and auth[6:].strip()):
            self._send(401, {"success": False, "error": {"code": "unauthorized", "reason": "invalid_token", "message": "missing Authorization"}, "meta": {"request_id": "req-unauthorized"}})
            return
        route = self.path.split("?", 1)[0]
        if self.command == "POST" and route == "/v1/memories/add":
            self._add(parsed)
        elif self.command == "POST" and route == "/v1/memories/search":
            self._search(parsed)
        elif self.command == "GET" and route.startswith("/v1/memories/add/status/"):
            self._status(urllib.parse.unquote(route[len("/v1/memories/add/status/"):]))
        else:
            self._send(404, {"success": False, "error": {"code": "not_found", "reason": "unknown_route", "message": "unknown route"}, "meta": {"request_id": "req-unknown-route"}})

    def _add(self, payload: Any) -> None:
        state: _State = self.server.state  # type: ignore[attr-defined]
        if not isinstance(payload, dict) or not payload.get("user_id") or not payload.get("messages"):
            self._send(422, {"success": False, "error": {"code": "validation_error", "reason": "invalid_parameter", "message": "user_id and messages required"}, "meta": {"request_id": "req-422"}})
            return
        texts = [m["content"] for m in payload["messages"] if isinstance(m, dict) and isinstance(m.get("content"), str)]
        with state.lock:
            state.add_seq += 1
            add_no = state.add_seq
            state.memory_seq += 1
            mem_no = state.memory_seq
            task_id = f"mock-task-{add_no:04d}"
            state.memories.append({
                "id": f"mem-{mem_no:04d}", "memory": "\n".join(texts), "content_type": payload.get("content_type", "auto"),
                "user_id": payload.get("user_id"), "agent_id": payload.get("agent_id"), "app_id": payload.get("app_id"),
                "session_id": payload.get("session_id"), "metadata": payload.get("metadata"),
                "created_at": "2026-12-18T00:00:00Z", "updated_at": "2026-12-18T00:00:00Z",
            })
        self._send(202, {"success": True, "data": {"task_id": task_id, "status": "accepted", "data": None, "balances": []},
                         "meta": {"request_id": f"req-add-{add_no}", "timestamp": "2026-12-18T00:00:00Z"}})

    def _status(self, task_id: str) -> None:
        state: _State = self.server.state  # type: ignore[attr-defined]
        with state.lock:
            state.status_seq += 1
            seq = state.status_seq
            status_value = state.status_plan.pop(0) if state.status_plan else state.default_status
            failed_error = state.failed_error
        phase = {"processing": "processing", "success": "done", "completed": "done", "done": "done", "failed": "failed"}.get(status_value, "unknown")
        self._send(200, {
            "task_id": task_id, "status": status_value, "phase": phase,
            "memory": {"total": 1} if status_value in ("success", "completed", "done") else None,
            "error": failed_error if status_value in ("failed", "error") else None,
            "meta": {"request_id": f"req-status-{seq}", "timestamp": "2026-12-18T00:00:00Z"},
        })

    def _search(self, payload: Any) -> None:
        state: _State = self.server.state  # type: ignore[attr-defined]
        if not isinstance(payload, dict) or not payload.get("user_id"):
            self._send(422, {"success": False, "error": {"code": "validation_error", "reason": "invalid_parameter", "message": "user_id required"}, "meta": {"request_id": "req-422"}})
            return
        raw_top_k = payload.get("top_k", 8)
        top_k = raw_top_k if isinstance(raw_top_k, int) and not isinstance(raw_top_k, bool) and raw_top_k > 0 else 8
        with state.lock:
            state.search_seq += 1
            seq = state.search_seq
            matched = [m for m in state.memories if m.get("user_id") == payload.get("user_id") and _match(m, payload.get("filters"))]
            matched = matched[: max(top_k * 2, 1)]
            items = [{k: m[k] for k in ("id", "memory", "content_type", "user_id", "agent_id", "app_id", "session_id", "created_at", "updated_at") if m.get(k) is not None} for m in matched]
        self._send(200, {"success": True, "data": {"task_id": f"search-{seq:04d}", "status": "completed", "data": items,
                                                   "meta_info": {"mode": "fast", "pipeline_status": "fast_search", "recall_decision": None}, "balances": []},
                         "meta": {"request_id": f"req-search-{seq}", "timestamp": "2026-12-18T00:00:00Z"}})


class _MockServer:
    def __init__(self) -> None:
        self.state = _State()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.daemon_threads = True
        self.httpd.state = self.state  # type: ignore[attr-defined]
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def enqueue(self, status: int, body: Any, *, headers: dict[str, str] | None = None, delay: float = 0.0, content_type: str = "application/json") -> None:
        self.state.scripted.append({"status": status, "body": body, "headers": headers, "delay": delay, "content_type": content_type})

    def close(self) -> None:
        try:
            self.httpd.shutdown()
        finally:
            self.httpd.server_close()
            self.thread.join(timeout=3)


class _FakeTransport:
    def __init__(self, responder: Any) -> None:
        self.responder = responder
        self.calls: list[dict[str, Any]] = []

    def request(self, method: str, url: str, *, headers: Any, body: Any, timeout: float) -> TransportResponse:
        call = {"method": method, "url": url, "headers": dict(headers), "body": body, "timeout": timeout}
        self.calls.append(call)
        return self.responder(method, url, headers, body, timeout)


# ---------------------------------------------------------------------------
# Base case
# ---------------------------------------------------------------------------


class T2TestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._env_saved = {key: os.environ.get(key) for key in _ENV_KEYS}
        for key in _ENV_KEYS:
            os.environ.pop(key, None)
        os.environ["NO_PROXY"] = "127.0.0.1,localhost"
        os.environ["no_proxy"] = "127.0.0.1,localhost"
        self.server = _MockServer()
        self.addCleanup(self.server.close)
        self.client = MemoraXClient(base_url=self.server.base_url, api_key=TEST_KEY, timeout=5.0, poll_interval=0.01)

    def tearDown(self) -> None:
        for key, value in self._env_saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def client_for(self, **kwargs: Any) -> MemoraXClient:
        params: dict[str, Any] = {"base_url": self.server.base_url, "api_key": TEST_KEY, "timeout": 5.0, "poll_interval": 0.01}
        params.update(kwargs)
        return MemoraXClient(**params)

    def requests(self, method: str | None = None) -> list[dict[str, Any]]:
        items = list(self.server.state.requests)
        return [item for item in items if item["method"] == method] if method else items

    def last_json(self) -> dict[str, Any]:
        self.assertTrue(self.server.state.requests, "expected at least one HTTP request")
        payload = self.server.state.requests[-1]["json"]
        self.assertIsInstance(payload, dict)
        return payload

    def assert_no_key(self, *values: Any) -> None:
        for value in values:
            self.assertNotIn(TEST_KEY, str(value))


# ---------------------------------------------------------------------------
# Add
# ---------------------------------------------------------------------------


class AddTests(T2TestCase):
    def test_add_defaults_and_request_contract(self) -> None:
        response = self.client.add("user-min", [{"role": "user", "content": "T2 记忆"}])
        self.assertEqual(
            self.last_json(),
            {
                "user_id": "user-min",
                "async_mode": True,
                "content_type": "auto",
                "mode": "raw",
                "messages": [{"role": "user", "content": "T2 记忆", "timestamp": -1}],
            },
        )
        record = self.server.state.requests[0]
        self.assertEqual(record["method"], "POST")
        self.assertEqual(record["path"], "/v1/memories/add")
        self.assertEqual(record["headers"]["authorization"], f"Token {TEST_KEY}")
        self.assertEqual(record["headers"]["content-type"], "application/json")
        self.assertEqual(record["headers"]["accept"], "application/json")
        self.assertEqual(response["data"]["status"], "accepted")
        self.assertEqual(task_id_of(response), "mock-task-0001")
        self.assertEqual(request_id_of(response), "req-add-1")
        self.assertEqual(self.server.state.memories[0]["memory"], "T2 记忆")
        self.assertEqual(self.server.state.memories[0]["content_type"], "auto")

    def test_add_full_payload_timestamps_utf8_and_extra(self) -> None:
        payload_content = '【画像】偏好 / 学习时间：晨间（来源 s-1）\n{"category":"偏好","value":"晨间"}'
        messages = [
            {"role": "user", "content": payload_content, "timestamp": DT_MS, "sender_id": "t2-user"},
            {"role": "assistant", "content": "已记住：偏好晨间学习。", "timestamp": DT_UTC},
            {"role": "user", "content": "float 秒时间戳", "timestamp": 1700000000.25},
            {"role": "user", "content": "默认 -1", "timestamp": -1},
            {"role": "user", "content": "None 时间戳", "timestamp": None},
        ]
        response = self.client.add(
            "user-ado",
            messages,
            agent_id="t2-profile",
            app_id="whalebot-t2",
            session_id="session-001",
            content_type="work",
            mode="raw",
            metadata={"source": "whalebot-memory", "schema": "t2-memory/1.0", "t2_kind": "profile"},
            extra={"memory_output_language": "zh", "window_context": [{"role": "user", "content": "背景"}]},
        )
        expected = {
            "user_id": "user-ado",
            "async_mode": True,
            "content_type": "work",
            "mode": "raw",
            "agent_id": "t2-profile",
            "app_id": "whalebot-t2",
            "session_id": "session-001",
            "metadata": {"source": "whalebot-memory", "schema": "t2-memory/1.0", "t2_kind": "profile"},
            "memory_output_language": "zh",
            "window_context": [{"role": "user", "content": "背景"}],
            "messages": [
                {"role": "user", "content": payload_content, "timestamp": DT_MS, "sender_id": "t2-user"},
                {"role": "assistant", "content": "已记住：偏好晨间学习。", "timestamp": DT_MS},
                {"role": "user", "content": "float 秒时间戳", "timestamp": 1700000000250},
                {"role": "user", "content": "默认 -1", "timestamp": -1},
                {"role": "user", "content": "None 时间戳", "timestamp": -1},
            ],
        }
        self.assertEqual(self.last_json(), expected)
        self.assertNotIn("task_id", self.last_json())
        self.assertEqual(task_id_of(response), "mock-task-0001")
        stored = self.server.state.memories[0]
        self.assertIn("偏好晨间学习", stored["memory"])
        self.assertIn('"value":"晨间"', stored["memory"])
        self.assertEqual(stored["agent_id"], "t2-profile")
        self.assertEqual(stored["app_id"], "whalebot-t2")
        self.assertEqual(stored["metadata"]["schema"], "t2-memory/1.0")
        self.assert_no_key(stored)

    def test_add_sync_mode_and_blank_ids_omitted(self) -> None:
        self.client.add(
            "user-sync",
            [{"role": "user", "content": "同步模式合成内容", "timestamp": int(time.time() * 1000)}],
            agent_id="", app_id="   ", session_id=None, content_type="auto", mode="default",
            metadata={"source": "whalebot-memory"}, async_mode=False,
        )
        payload = self.last_json()
        self.assertIs(payload["async_mode"], False)
        self.assertEqual(payload["content_type"], "auto")
        self.assertEqual(payload["mode"], "default")
        for key in ("agent_id", "app_id", "session_id"):
            self.assertNotIn(key, payload)
        self.assertGreater(payload["messages"][0]["timestamp"], 10**12)
        self.assert_no_key(payload)

    def test_add_validation_errors_do_not_send_http(self) -> None:
        good = [{"role": "user", "content": "合规内容"}]
        cases = {
            "empty user_id": lambda: self.client.add("", good),
            "blank user_id": lambda: self.client.add("   ", good),
            "non-str user_id": lambda: self.client.add(123, good),
            "empty messages": lambda: self.client.add("u", []),
            "messages str": lambda: self.client.add("u", "hello"),
            "message not dict": lambda: self.client.add("u", [123]),
            "missing role": lambda: self.client.add("u", [{"content": "x"}]),
            "system role": lambda: self.client.add("u", [{"role": "system", "content": "x"}]),
            "tool role": lambda: self.client.add("u", [{"role": "tool", "content": "x"}]),
            "empty content": lambda: self.client.add("u", [{"role": "user", "content": ""}]),
            "blank content": lambda: self.client.add("u", [{"role": "user", "content": "   "}]),
            "non-str content": lambda: self.client.add("u", [{"role": "user", "content": ["部件"]}]),
            "unknown message key": lambda: self.client.add("u", [{"role": "user", "content": "x", "timestamps": 1}]),
            "bad timestamp str": lambda: self.client.add("u", [{"role": "user", "content": "x", "timestamp": "bad"}]),
            "negative timestamp": lambda: self.client.add("u", [{"role": "user", "content": "x", "timestamp": -2}]),
            "bool timestamp": lambda: self.client.add("u", [{"role": "user", "content": "x", "timestamp": True}]),
            "bad sender_id": lambda: self.client.add("u", [{"role": "user", "content": "x", "sender_id": 7}]),
            "metadata list": lambda: self.client.add("u", good, metadata=[]),
            "unserializable metadata": lambda: self.client.add("u", good, metadata={"bad": object()}),
            "bad content_type": lambda: self.client.add("u", good, content_type="chat"),
            "bad mode": lambda: self.client.add("u", good, mode="fast"),
            "bad async_mode": lambda: self.client.add("u", good, async_mode="yes"),
            "bad agent_id type": lambda: self.client.add("u", good, agent_id=123),
            "too long agent_id": lambda: self.client.add("u", good, agent_id="a" * 256),
            "too long session_id": lambda: self.client.add("u", good, session_id="s" * 256),
            "extra list": lambda: self.client.add("u", good, extra=[]),
            "extra reserved user_id": lambda: self.client.add("u", good, extra={"user_id": "other"}),
            "extra reserved messages": lambda: self.client.add("u", good, extra={"messages": []}),
        }
        for name, call in cases.items():
            with self.subTest(name=name):
                with self.assertRaises(MemoraXInvalidRequestError) as ctx:
                    call()
                err = ctx.exception
                self.assertEqual(err.kind, "invalid_request")
                self.assertIsNone(err.http_status)
                self.assertIsNone(err.status_code)
                self.assertFalse(err.retryable)
                self.assert_no_key(str(err), repr(err))
        self.assertEqual(self.server.state.requests, [])


# ---------------------------------------------------------------------------
# Full chain + Search
# ---------------------------------------------------------------------------


class SearchTests(T2TestCase):
    def test_add_status_wait_search_items_full_chain(self) -> None:
        self.server.state.status_plan = ["processing", "success"]
        content = '【细节】进展 / 学习：完成第三章（来源 s-2）\n[T2MEM v1]\n{"category":"进展","slot":"学习","value":"完成第三章"}\n[/T2MEM]'
        receipt = self.client.add(
            "user-ado",
            [{"role": "user", "content": content, "timestamp": DT_MS}],
            agent_id="t2-detail", app_id="whalebot-t2", session_id="session-001",
            metadata={"t2_kind": "detail", "t2_local_id": "m-1"},
        )
        task_id = task_id_of(receipt)
        self.assertEqual(task_id, "mock-task-0001")
        self.assertEqual(request_id_of(receipt), "req-add-1")

        # GET status once -> processing (must not raise).
        status_response = self.client.status(task_id)
        self.assertEqual(status_response["status"], "processing")
        self.assertEqual(status_response["phase"], "processing")
        self.assertIsNone(status_response["memory"])
        self.assertIsNone(status_response["error"])
        status_record = self.server.state.requests[-1]
        self.assertEqual(status_record["method"], "GET")
        self.assertEqual(status_record["path"], "/v1/memories/add/status/mock-task-0001")
        self.assertEqual(status_record["headers"]["authorization"], f"Token {TEST_KEY}")
        self.assertNotIn("content-type", status_record["headers"])
        self.assertEqual(status_record["body_text"], "")

        # wait() polls again -> success, returning the final status dict.
        final = self.client.wait(task_id, timeout=2.0)
        self.assertEqual(final["status"], "success")
        self.assertEqual(final["memory"], {"total": 1})
        self.assertEqual(final["task_id"], task_id)
        self.assertEqual(final["meta"]["request_id"], "req-status-2")

        # Search with T2 scoping + time window + extra.
        response = self.client.search(
            "user-ado",
            "完成第三章",
            top_k=8,
            output_mode="raw",
            mode="fast",
            agent_ids=["t2-detail", "t2-profile"],
            app_ids=["whalebot-t2"],
            session_id="session-001",
            created_at_gte=dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc),
            created_at_lt="2026-12-31T00:00:00Z",
            extra={"sources": ["dialogue"]},
        )
        search_record = self.server.state.requests[-1]
        self.assertEqual(search_record["method"], "POST")
        self.assertEqual(search_record["path"], "/v1/memories/search")
        self.assertEqual(search_record["headers"]["authorization"], f"Token {TEST_KEY}")
        self.assertEqual(search_record["headers"]["content-type"], "application/json")
        self.assertEqual(
            search_record["json"],
            {
                "user_id": "user-ado",
                "query": "完成第三章",
                "mode": "fast",
                "output_mode": "raw",
                "top_k": 8,
                "filters": {
                    "and": [
                        {"or": [{"agent_id": {"eq": "t2-detail"}}, {"agent_id": {"eq": "t2-profile"}}]},
                        {"app_id": {"eq": "whalebot-t2"}},
                        {"session_id": {"eq": "session-001"}},
                        {"created_at": {"gte": "2026-12-01T00:00:00Z"}},
                        {"created_at": {"lt": "2026-12-31T00:00:00Z"}},
                    ]
                },
                "sources": ["dialogue"],
            },
        )
        self.assertEqual(request_id_of(response), "req-search-1")
        self.assertEqual(response["data"]["status"], "completed")
        items = search_items(response)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["id"], "mem-0001")
        self.assertEqual(item["memory"], content)
        self.assertEqual(item["content"], content)
        self.assertEqual(item["text"], content)
        self.assertEqual(item["agent_id"], "t2-detail")
        self.assertEqual(item["created_at"], "2026-12-18T00:00:00Z")
        self.assert_no_key(response, items)

    def test_search_defaults_no_filters(self) -> None:
        response = self.client.search("user-x", "查询")
        self.assertEqual(
            self.last_json(),
            {"user_id": "user-x", "query": "查询", "mode": "fast", "output_mode": "raw", "top_k": 8},
        )
        self.assertEqual(response["data"]["data"], [])
        self.assertEqual(search_items(response), [])
        self.assertEqual(request_id_of(response), "req-search-1")

    def test_search_single_ids_are_simplified(self) -> None:
        self.client.search("user-x", "查询", agent_ids=["t2-profile"], app_ids="whalebot-t2", session_id="s-1")
        self.assertEqual(
            self.last_json()["filters"],
            {"and": [{"agent_id": {"eq": "t2-profile"}}, {"app_id": {"eq": "whalebot-t2"}}, {"session_id": {"eq": "s-1"}}]},
        )

    def test_search_multi_ids_use_or_and_dedupe(self) -> None:
        self.client.search("user-x", "查询", agent_ids=["a", "b", "a"], app_ids=("app1", "app2"))
        self.assertEqual(
            self.last_json()["filters"],
            {"and": [
                {"or": [{"agent_id": {"eq": "a"}}, {"agent_id": {"eq": "b"}}]},
                {"or": [{"app_id": {"eq": "app1"}}, {"app_id": {"eq": "app2"}}]},
            ]},
        )

    def test_search_datetime_filters_convert_to_utc_iso(self) -> None:
        self.client.search("user-x", "查询", created_at_gte=DT_UTC8, created_at_lt=dt.date(2026, 12, 1))
        self.assertEqual(
            self.last_json()["filters"],
            {"and": [{"created_at": {"gte": "2026-11-06T00:00:00Z"}}, {"created_at": {"lt": "2026-12-01T00:00:00Z"}}]},
        )

    def test_search_raw_filters_passthrough_and_merge(self) -> None:
        raw_only = {"and": [{"mem_type": {"eq": "constraint"}}]}
        self.client.search("user-x", "查询", filters=raw_only)
        self.assertEqual(self.last_json()["filters"], raw_only)
        self.assertEqual(raw_only, {"and": [{"mem_type": {"eq": "constraint"}}]})

        raw_merge = {"and": [{"mem_type": {"eq": "constraint"}}]}
        self.client.search("user-x", "查询", agent_ids=["t2-profile"], filters=raw_merge)
        self.assertEqual(
            self.last_json()["filters"],
            {"and": [{"mem_type": {"eq": "constraint"}}, {"agent_id": {"eq": "t2-profile"}}]},
        )
        self.assertEqual(raw_merge, {"and": [{"mem_type": {"eq": "constraint"}}]})

        direct = {"mem_type": {"in": ["preference", "constraint"]}}
        self.client.search("user-x", "查询", session_id="s-9", filters=direct)
        self.assertEqual(
            self.last_json()["filters"],
            {"and": [{"mem_type": {"in": ["preference", "constraint"]}}, {"session_id": {"eq": "s-9"}}]},
        )

        or_only = {"or": [{"agent_id": {"eq": "a"}}, {"agent_id": {"eq": "b"}}]}
        self.client.search("user-x", "查询", filters=or_only)
        self.assertEqual(self.last_json()["filters"], or_only)

        self.client.search("user-x", "查询", agent_ids=["t2-profile"], filters={})
        self.assertEqual(self.last_json()["filters"], {"and": [{"agent_id": {"eq": "t2-profile"}}]})

    def test_search_unsafe_filter_combinations_raise_before_http(self) -> None:
        before = len(self.server.state.requests)
        or_filters = {"or": [{"agent_id": {"eq": "a"}}, {"agent_id": {"eq": "b"}}]}
        cases = [
            ("or + agent_ids", lambda: self.client.search("u", "q", agent_ids=["x"], filters=or_filters)),
            ("and+or + agent_ids", lambda: self.client.search("u", "q", agent_ids=["x"], filters={"and": [], "or": [{"agent_id": {"eq": "a"}}]})),
            ("multi-key direct + agent_ids", lambda: self.client.search("u", "q", agent_ids=["x"], filters={"agent_id": {"eq": "a"}, "app_id": {"eq": "b"}})),
            ("non-dict filters", lambda: self.client.search("u", "q", filters=[])),
            ("and not list + agent_ids", lambda: self.client.search("u", "q", agent_ids=["x"], filters={"and": "bad"})),
            ("or + session_id", lambda: self.client.search("u", "q", session_id="s", filters=or_filters)),
        ]
        for name, call in cases:
            with self.subTest(name=name):
                with self.assertRaises(MemoraXInvalidRequestError) as ctx:
                    call()
                self.assertEqual(ctx.exception.kind, "invalid_request")
                self.assertIsNone(ctx.exception.http_status)
                self.assertFalse(ctx.exception.retryable)
        self.assertEqual(len(self.server.state.requests), before)

    def test_search_boundaries_and_validation(self) -> None:
        for top_k in (1, 50):
            self.client.search("u", "q", top_k=top_k)
            self.assertEqual(self.last_json()["top_k"], top_k)
        for output_mode in ("raw", "summary", "facts"):
            self.client.search("u", "q", output_mode=output_mode)
            self.assertEqual(self.last_json()["output_mode"], output_mode)
        self.client.search("u", "q", extra={"sources": ["dialogue"], "return_raw_text": True, "k_dense": 8, "k_sparse": 8})
        payload = self.last_json()
        self.assertEqual(payload["sources"], ["dialogue"])
        self.assertTrue(payload["return_raw_text"])
        self.assertEqual(payload["k_dense"], 8)
        self.assertEqual(payload["k_sparse"], 8)

        good_count = len(self.server.state.requests)
        bad_cases = {
            "empty user_id": lambda: self.client.search("", "q"),
            "blank query": lambda: self.client.search("u", "   "),
            "too long query": lambda: self.client.search("u", "x" * 1025),
            "non-str query": lambda: self.client.search("u", 123),
            "top_k zero": lambda: self.client.search("u", "q", top_k=0),
            "top_k 51": lambda: self.client.search("u", "q", top_k=51),
            "top_k bool": lambda: self.client.search("u", "q", top_k=True),
            "top_k float": lambda: self.client.search("u", "q", top_k=8.0),
            "top_k str": lambda: self.client.search("u", "q", top_k="8"),
            "bad search mode": lambda: self.client.search("u", "q", mode="deep"),
            "bad output_mode": lambda: self.client.search("u", "q", output_mode="full"),
            "extra reserved top_k": lambda: self.client.search("u", "q", extra={"top_k": 5}),
            "extra not dict": lambda: self.client.search("u", "q", extra=[]),
            "empty agent id": lambda: self.client.search("u", "q", agent_ids=[""]),
            "non-str agent id": lambda: self.client.search("u", "q", agent_ids=[1]),
            "too long agent id": lambda: self.client.search("u", "q", agent_ids=["a" * 256]),
            "non-str app id": lambda: self.client.search("u", "q", app_ids=[None]),
            "bad session_id type": lambda: self.client.search("u", "q", session_id=123),
            "too long session_id": lambda: self.client.search("u", "q", session_id="s" * 256),
            "blank created_at_gte": lambda: self.client.search("u", "q", created_at_gte="   "),
            "bad created_at_lt type": lambda: self.client.search("u", "q", created_at_lt=object()),
        }
        for name, call in bad_cases.items():
            with self.subTest(name=name):
                with self.assertRaises(MemoraXInvalidRequestError) as ctx:
                    call()
                self.assertEqual(ctx.exception.kind, "invalid_request")
                self.assertIsNone(ctx.exception.http_status)
                self.assertFalse(ctx.exception.retryable)
                self.assert_no_key(str(ctx.exception))
        self.assertEqual(len(self.server.state.requests), good_count)


# ---------------------------------------------------------------------------
# Health probe
# ---------------------------------------------------------------------------


class HealthTests(T2TestCase):
    def test_health_is_one_read_only_search(self) -> None:
        result = self.client.health()
        self.assertTrue(result["ok"])
        self.assertTrue(result["read_only"])
        self.assertEqual(result["writes"], 0)
        self.assertEqual(result["http_status"], 200)
        self.assertEqual(result["result_count"], 0)
        self.assertEqual(result["search_status"], "completed")
        self.assertEqual(result["output_mode"], "raw")
        self.assertEqual(result["request_id"], "req-search-1")
        self.assertEqual(result["base_url"], self.server.base_url)
        self.assertEqual(len(self.server.state.requests), 1)
        record = self.server.state.requests[0]
        self.assertEqual(record["method"], "POST")
        self.assertEqual(record["path"], "/v1/memories/search")
        self.assertEqual(
            record["json"],
            {"user_id": "whalebot-t2-healthcheck", "query": "WhaleBot T2 health check", "mode": "fast", "output_mode": "raw", "top_k": 1},
        )
        self.assertEqual(self.server.state.memories, [])
        self.assert_no_key(result)


# ---------------------------------------------------------------------------
# Status / wait errors
# ---------------------------------------------------------------------------


class StatusWaitTests(T2TestCase):
    def test_status_encodes_task_id(self) -> None:
        self.server.state.status_plan = ["processing"]
        response = self.client.status("task/with space?x=1&y=2")
        self.assertEqual(response["status"], "processing")
        self.assertEqual(self.server.state.requests[0]["path"], "/v1/memories/add/status/task%2Fwith%20space%3Fx%3D1%26y%3D2")
        response = self.client.status("任务-1")
        self.assertEqual(response["status"], "success")
        self.assertEqual(self.server.state.requests[-1]["path"], "/v1/memories/add/status/%E4%BB%BB%E5%8A%A1-1")

    def test_status_404_carries_task_id_and_request_id(self) -> None:
        self.server.enqueue(404, {"success": False, "error": {"code": "task_not_found", "reason": "task_not_found", "message": "task not found"}, "meta": {"request_id": "req-404"}})
        with self.assertRaises(MemoraXNotFoundError) as ctx:
            self.client.status("missing/task 1")
        err = ctx.exception
        self.assertEqual(err.kind, "not_found")
        self.assertEqual(err.http_status, 404)
        self.assertEqual(err.status_code, 404)
        self.assertEqual(err.code, "task_not_found")
        self.assertEqual(err.request_id, "req-404")
        self.assertEqual(err.task_id, "missing/task 1")
        self.assertFalse(err.retryable)
        self.assertEqual(self.server.state.requests[0]["path"], "/v1/memories/add/status/missing%2Ftask%201")
        self.assert_no_key(str(err), repr(err), err.to_dict())

    def test_wait_failed_raises_with_task_id_error_and_redaction(self) -> None:
        self.server.state.status_plan = ["processing", "failed"]
        self.server.state.failed_error = {
            "code": "write_rejected",
            "reason": "content_rejected",
            "message": f"task failed while handling key {TEST_KEY}",
            "details": {"authorization": f"Token {TEST_KEY}", "nested": {"hint": TEST_KEY}},
            "hint": f"rotate {TEST_KEY}",
        }
        with self.assertRaises(MemoraXTaskFailedError) as ctx:
            self.client.wait("task-fail", timeout=2.0)
        err = ctx.exception
        self.assertEqual(err.kind, "task_failed")
        self.assertEqual(err.task_id, "task-fail")
        self.assertEqual(err.http_status, 200)
        self.assertEqual(err.status_code, 200)
        self.assertEqual(err.code, "write_rejected")
        self.assertEqual(err.reason, "content_rejected")
        self.assertEqual(err.request_id, "req-status-2")
        self.assertFalse(err.retryable)
        self.assertIsInstance(err.error, dict)
        self.assertEqual(err.error["code"], "write_rejected")
        self.assertEqual(err.message, "task failed while handling key ***")
        self.assertEqual(err.details["authorization"], "Token ***")
        self.assertEqual(err.details["nested"]["hint"], "***")
        self.assertEqual(err.hint, "rotate ***")
        self.assertEqual(err.task_status["status"], "failed")
        self.assertEqual(err.task_status["task_id"], "task-fail")
        self.assert_no_key(str(err), repr(err), json.dumps(err.to_dict(), ensure_ascii=False),
                           json.dumps(err.error, ensure_ascii=False), json.dumps(err.task_status, ensure_ascii=False))

    def test_wait_failed_without_error_payload(self) -> None:
        self.server.state.status_plan = ["failed"]
        self.server.state.failed_error = None
        with self.assertRaises(MemoraXTaskFailedError) as ctx:
            self.client.wait("task-no-error", timeout=1.0)
        err = ctx.exception
        self.assertEqual(err.task_id, "task-no-error")
        self.assertIsNone(err.error)
        self.assertIn("task-no-error", err.message)

    def test_wait_timeout_raises_wait_timeout_subclass(self) -> None:
        self.server.state.default_status = "processing"
        started = time.monotonic()
        with self.assertRaises(MemoraXWaitTimeoutError) as ctx:
            self.client.wait("task-slow", timeout=0.2, interval=0.02)
        elapsed = time.monotonic() - started
        err = ctx.exception
        self.assertIsInstance(err, MemoraXTimeoutError)
        self.assertEqual(err.kind, "wait_timeout")
        self.assertEqual(err.task_id, "task-slow")
        self.assertEqual(err.last_status, "processing")
        self.assertEqual(err.timeout, 0.2)
        self.assertTrue(err.retryable)
        self.assertIsNone(err.http_status)
        self.assertGreaterEqual(elapsed, 0.15)
        self.assertLess(elapsed, 2.0)
        self.assertGreaterEqual(len(self.server.state.requests), 2)
        self.assert_no_key(str(err), repr(err), json.dumps(err.to_dict(), ensure_ascii=False))

    def test_wait_zero_timeout_polls_once_then_times_out(self) -> None:
        self.server.state.default_status = "processing"
        with self.assertRaises(MemoraXWaitTimeoutError) as ctx:
            self.client.wait("task-zero", timeout=0, interval=0)
        self.assertEqual(ctx.exception.task_id, "task-zero")
        self.assertEqual(ctx.exception.last_status, "processing")
        self.assertEqual(len(self.server.state.requests), 1)

    def test_wait_unknown_status_raises_response_error(self) -> None:
        self.server.state.status_plan = ["mystery"]
        with self.assertRaises(MemoraXResponseError) as ctx:
            self.client.wait("task-mystery", timeout=1.0)
        err = ctx.exception
        self.assertEqual(err.kind, "invalid_response")
        self.assertEqual(err.task_id, "task-mystery")
        self.assertEqual(err.http_status, 200)
        self.assertFalse(err.retryable)
        self.assert_no_key(str(err))

    def test_wait_status_http_error_propagates_with_task_id(self) -> None:
        self.server.enqueue(500, {"success": False, "error": {"code": "internal_error", "reason": "dependency_down", "message": "status backend unavailable"}, "meta": {"request_id": "req-wait-500"}})
        with self.assertRaises(MemoraXServerError) as ctx:
            self.client.wait("task-500", timeout=2.0)
        err = ctx.exception
        self.assertEqual(err.kind, "server")
        self.assertEqual(err.http_status, 500)
        self.assertTrue(err.retryable)
        self.assertEqual(err.task_id, "task-500")
        self.assertEqual(err.request_id, "req-wait-500")
        self.assertEqual(self.server.state.requests[0]["path"], "/v1/memories/add/status/task-500")

    def test_wait_request_timeout_becomes_wait_timeout(self) -> None:
        self.server.enqueue(200, {"task_id": "task-hang", "status": "processing"}, delay=0.8)
        started = time.monotonic()
        with self.assertRaises(MemoraXWaitTimeoutError) as ctx:
            self.client.wait("task-hang", timeout=0.15, interval=0.01)
        self.assertLess(time.monotonic() - started, 0.7)
        self.assertEqual(ctx.exception.task_id, "task-hang")
        self.assertTrue(ctx.exception.retryable)
        self.assert_no_key(str(ctx.exception))

    def test_wait_invalid_arguments(self) -> None:
        for kwargs in ({"timeout": -1}, {"interval": -0.1}, {"timeout": "soon"}, {"interval": "fast"}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(MemoraXInvalidRequestError):
                    self.client.wait("task-args", **kwargs)
        with self.assertRaises(MemoraXInvalidRequestError):
            self.client.wait("")
        self.assertEqual(self.server.state.requests, [])

    def test_wait_uses_poll_interval_default(self) -> None:
        self.server.state.status_plan = ["processing", "success"]
        final = self.client.wait("task-default-interval", timeout=2.0)
        self.assertEqual(final["status"], "success")
        self.assertEqual(self.server.state.requests[-1]["path"], "/v1/memories/add/status/task-default-interval")


# ---------------------------------------------------------------------------
# HTTP error mapping / redaction / timeout
# ---------------------------------------------------------------------------


class ErrorHandlingTests(T2TestCase):
    def test_401_auth_error_redaction_and_logs(self) -> None:
        echo = f"Token {TEST_KEY}"
        self.server.enqueue(401, {
            "success": False,
            "error": {
                "code": "invalid_token", "reason": "invalid_token",
                "message": f"bad token: {echo}",
                "details": {"authorization": echo, "raw_key": TEST_KEY},
                "hint": f"check key {TEST_KEY}",
            },
            "meta": {"request_id": "req-auth-401"},
        })
        with self.assertLogs(LOGGER_NAME, level="DEBUG") as captured:
            with self.assertRaises(MemoraXAuthError) as ctx:
                self.client.add("user-1", _MESSAGE)
        err = ctx.exception
        self.assertEqual(err.kind, "auth")
        self.assertEqual(err.http_status, 401)
        self.assertEqual(err.status_code, 401)
        self.assertEqual(err.code, "invalid_token")
        self.assertEqual(err.reason, "invalid_token")
        self.assertEqual(err.request_id, "req-auth-401")
        self.assertIsNone(err.task_id)
        self.assertFalse(err.retryable)
        self.assertEqual(err.message, "bad token: Token ***")
        self.assertEqual(err.details, {"authorization": "Token ***", "raw_key": "***"})
        self.assertEqual(err.hint, "check key ***")
        self.assertEqual(err.error["message"], "bad token: Token ***")
        self.assertIn("***", err.raw_body)
        self.assert_no_key(str(err), repr(err), err.message, err.details, err.hint, err.error, err.raw_body,
                           json.dumps(err.to_dict(), ensure_ascii=False), repr(self.client), str(self.client),
                           "\n".join(captured.output))
        self.assertGreaterEqual(len(captured.output), 1)
        self.assertTrue(any("MemoraX request" in line for line in captured.output))
        self.assertEqual(self.server.state.requests[0]["path"], "/v1/memories/add")

    def test_403_auth_error(self) -> None:
        self.server.enqueue(403, {"success": False, "error": {"code": "forbidden", "reason": "insufficient_permission", "message": "search permission required", "hint": "use a read key"}, "meta": {"request_id": "req-403"}})
        with self.assertRaises(MemoraXAuthError) as ctx:
            self.client.search("user-1", "查询")
        err = ctx.exception
        self.assertEqual(err.http_status, 403)
        self.assertEqual(err.code, "forbidden")
        self.assertEqual(err.reason, "insufficient_permission")
        self.assertEqual(err.request_id, "req-403")
        self.assertFalse(err.retryable)
        self.assertEqual(err.hint, "use a read key")
        self.assert_no_key(str(err), repr(err), err.to_dict())

    def test_422_validation_error(self) -> None:
        self.server.enqueue(422, {
            "success": False,
            "error": {
                "code": "validation_error", "reason": "invalid_parameter",
                "message": "messages[0].content is too long",
                "details": {"field": "messages[0].content"},
                "hint": "limit messages to 12000 characters",
            },
            "meta": {"request_id": "req-422"},
        })
        with self.assertRaises(MemoraXValidationError) as ctx:
            self.client.add("user-1", _MESSAGE)
        err = ctx.exception
        self.assertEqual(err.kind, "validation")
        self.assertEqual(err.http_status, 422)
        self.assertEqual(err.status_code, 422)
        self.assertEqual(err.code, "validation_error")
        self.assertEqual(err.reason, "invalid_parameter")
        self.assertEqual(err.details, {"field": "messages[0].content"})
        self.assertEqual(err.hint, "limit messages to 12000 characters")
        self.assertEqual(err.request_id, "req-422")
        self.assertFalse(err.retryable)
        self.assert_no_key(str(err), repr(err), err.to_dict())

    def test_400_and_409_mapping(self) -> None:
        self.server.enqueue(400, {"success": False, "error": {"code": "bad_request", "reason": "invalid_json", "message": "bad request"}, "meta": {"request_id": "req-400"}})
        self.server.enqueue(409, {"success": False, "error": {"code": "conflict", "reason": "duplicate_identity", "message": "conflicting filters"}, "meta": {"request_id": "req-409"}})
        with self.assertRaises(MemoraXValidationError) as ctx400:
            self.client.add("u", _MESSAGE)
        self.assertEqual(ctx400.exception.http_status, 400)
        self.assertEqual(ctx400.exception.request_id, "req-400")
        with self.assertRaises(MemoraXConflictError) as ctx409:
            self.client.search("u", "q")
        self.assertEqual(ctx409.exception.kind, "conflict")
        self.assertEqual(ctx409.exception.http_status, 409)
        self.assertFalse(ctx409.exception.retryable)
        self.assert_no_key(str(ctx400.exception), str(ctx409.exception))

    def test_429_rate_limit_includes_retry_after(self) -> None:
        self.server.enqueue(429, {"success": False, "error": {"code": "rate_limited", "reason": "quota_exceeded", "message": "too many searches"}, "meta": {"request_id": "req-429"}}, headers={"Retry-After": "3"})
        with self.assertRaises(MemoraXRateLimitError) as ctx:
            self.client.search("user-1", "查询")
        err = ctx.exception
        self.assertEqual(err.kind, "rate_limit")
        self.assertEqual(err.http_status, 429)
        self.assertEqual(err.code, "rate_limited")
        self.assertEqual(err.reason, "quota_exceeded")
        self.assertEqual(err.request_id, "req-429")
        self.assertEqual(err.retry_after, 3.0)
        self.assertTrue(err.retryable)
        self.assert_no_key(str(err), repr(err), err.to_dict())

    def test_500_json_and_503_html_errors(self) -> None:
        self.server.enqueue(500, {"success": False, "error": {"code": "internal_error", "reason": "storage_failure", "message": "internal error"}, "meta": {"request_id": "req-500"}})
        with self.assertRaises(MemoraXServerError) as ctx:
            self.client.add("user-1", _MESSAGE)
        err = ctx.exception
        self.assertEqual(err.kind, "server")
        self.assertEqual(err.http_status, 500)
        self.assertTrue(err.retryable)
        self.assertEqual(err.code, "internal_error")
        self.assertEqual(err.reason, "storage_failure")
        self.assertEqual(err.request_id, "req-500")
        self.assert_no_key(str(err), repr(err), err.to_dict())

        self.server.enqueue(503, "<html><body><h1>Service Unavailable</h1></body></html>", headers={"X-Request-Id": "req-html-503"}, content_type="text/html; charset=utf-8")
        with self.assertRaises(MemoraXServerError) as ctx2:
            self.client.search("user-1", "查询")
        err2 = ctx2.exception
        self.assertEqual(err2.kind, "server")
        self.assertEqual(err2.http_status, 503)
        self.assertTrue(err2.retryable)
        self.assertEqual(err2.request_id, "req-html-503")
        self.assertIsNone(err2.code)
        self.assertIsNone(err2.reason)
        self.assertIn("Service Unavailable", err2.message)
        self.assertIn("Service Unavailable", err2.raw_body or "")
        self.assert_no_key(str(err2), repr(err2), err2.raw_body)

    def test_invalid_json_on_200(self) -> None:
        self.server.enqueue(200, b"{not-json", headers={"X-Request-Id": "req-bad-json"}, content_type="application/json")
        with self.assertRaises(MemoraXInvalidJSONError) as ctx:
            self.client.add("user-1", _MESSAGE)
        err = ctx.exception
        self.assertEqual(err.kind, "invalid_json")
        self.assertEqual(err.http_status, 200)
        self.assertEqual(err.status_code, 200)
        self.assertEqual(err.request_id, "req-bad-json")
        self.assertFalse(err.retryable)
        self.assertIn("非法 JSON", err.message)
        self.assertEqual(err.raw_body, "{not-json")
        self.assert_no_key(str(err), repr(err), err.to_dict())

    def test_json_array_on_200_is_invalid_response(self) -> None:
        self.server.enqueue(200, [1, 2, 3])
        with self.assertRaises(MemoraXResponseError) as ctx:
            self.client.search("user-1", "查询")
        err = ctx.exception
        self.assertEqual(err.kind, "invalid_response")
        self.assertEqual(err.http_status, 200)
        self.assertFalse(err.retryable)
        self.assertEqual(err.raw_body, "[1, 2, 3]")
        self.assert_no_key(str(err))

    def test_success_false_on_200_raises_api_error(self) -> None:
        self.server.enqueue(200, {"success": False, "error": {"code": "internal_error", "reason": "failed", "message": "soft failure"}, "meta": {"request_id": "req-2xx-false"}})
        with self.assertRaises(MemoraXResponseError) as ctx:
            self.client.add("user-1", _MESSAGE)
        err = ctx.exception
        self.assertEqual(err.kind, "api_error")
        self.assertEqual(err.http_status, 200)
        self.assertEqual(err.code, "internal_error")
        self.assertEqual(err.request_id, "req-2xx-false")
        self.assertFalse(err.retryable)
        self.assert_no_key(str(err), repr(err), err.to_dict())

    def test_request_timeout_raises_timeout_error(self) -> None:
        self.server.enqueue(200, {"success": True}, delay=0.8)
        client = self.client_for(timeout=0.2)
        started = time.monotonic()
        with self.assertRaises(MemoraXTimeoutError) as ctx:
            client.search("user-1", "查询")
        elapsed = time.monotonic() - started
        err = ctx.exception
        self.assertLess(elapsed, 0.75)
        self.assertEqual(err.kind, "timeout")
        self.assertIsNone(err.http_status)
        self.assertIsNone(err.status_code)
        self.assertIsNone(err.task_id)
        self.assertTrue(err.retryable)
        self.assertIn("超时", err.message)
        self.assert_no_key(str(err), repr(err), err.to_dict())

    def test_connection_error_mapping_via_transport(self) -> None:
        def responder(*args: Any) -> TransportResponse:
            raise ConnectionRefusedError("simulated refusal")

        transport = _FakeTransport(responder)
        client = MemoraXClient(base_url="https://memorax.invalid", api_key=TEST_KEY, transport=transport)
        with self.assertRaises(MemoraXConnectionError) as ctx:
            client.add("user-1", _MESSAGE)
        err = ctx.exception
        self.assertEqual(err.kind, "network")
        self.assertIsNone(err.http_status)
        self.assertIsNone(err.task_id)
        self.assertTrue(err.retryable)
        self.assertIn("连接失败", err.message)
        self.assert_no_key(str(err), repr(err), err.to_dict())
        self.assertEqual(len(transport.calls), 1)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


class ConfigTests(T2TestCase):
    def test_env_fallback_normalization_and_repr(self) -> None:
        env = {"MEMORAX_API_KEY": "env-t2-test-key-abcdef", "MEMORAX_BASE_URL": "https://memorax.example.test/v1/"}
        with mock.patch.dict(os.environ, env, clear=False):
            client = MemoraXClient()
        self.assertEqual(client.base_url, "https://memorax.example.test")
        self.assertEqual(client.api_key, "env-t2-test-key-abcdef")
        self.assertTrue(client.api_key_configured)
        self.assertEqual(client.timeout, 30.0)
        self.assertEqual(client.poll_interval, 0.5)
        self.assertNotIn("env-t2-test-key-abcdef", repr(client))
        self.assertNotIn("env-t2-test-key-abcdef", str(client))
        summary = client.config_summary()
        self.assertEqual(summary["base_url"], "https://memorax.example.test")
        self.assertTrue(summary["api_key_configured"])
        self.assertNotIn("env-t2-test-key-abcdef", json.dumps(summary, ensure_ascii=False))

        explicit = MemoraXClient(base_url="https://override.example.test/v1///", api_key="explicit-t2-key-123456", timeout=7.5, poll_interval=0.25)
        self.assertEqual(explicit.base_url, "https://override.example.test")
        self.assertEqual(explicit.timeout, 7.5)
        self.assertEqual(explicit.poll_interval, 0.25)
        self.assertNotIn("explicit-t2-key-123456", repr(explicit))

    def test_missing_or_invalid_configuration(self) -> None:
        with self.assertRaises(MemoraXConfigError) as ctx:
            MemoraXClient(base_url="http://127.0.0.1:1")
        err = ctx.exception
        self.assertEqual(err.kind, "config")
        self.assertIsNone(err.http_status)
        self.assertFalse(err.retryable)
        self.assertIn("MEMORAX_API_KEY", err.message)
        self.assert_no_key(str(err), repr(err), err.to_dict())

        cases = [
            ("explicit empty key", lambda: MemoraXClient(api_key="", base_url="http://127.0.0.1:1")),
            ("blank key", lambda: MemoraXClient(api_key="   ", base_url="http://127.0.0.1:1")),
            ("newline key", lambda: MemoraXClient(api_key="abc\ndef", base_url="http://127.0.0.1:1")),
            ("space key", lambda: MemoraXClient(api_key="abc def", base_url="http://127.0.0.1:1")),
            ("bad scheme", lambda: MemoraXClient(api_key="k", base_url="ftp://example.test")),
            ("missing host", lambda: MemoraXClient(api_key="k", base_url="https://")),
            ("userinfo", lambda: MemoraXClient(api_key="k", base_url="https://user:pass@example.test")),
            ("query", lambda: MemoraXClient(api_key="k", base_url="https://example.test?x=1")),
            ("zero timeout", lambda: MemoraXClient(api_key="k", base_url="http://127.0.0.1:1", timeout=0)),
            ("negative poll_interval", lambda: MemoraXClient(api_key="k", base_url="http://127.0.0.1:1", poll_interval=-1)),
            ("bad transport", lambda: MemoraXClient(api_key="k", base_url="http://127.0.0.1:1", transport=object())),
            ("bad sleep", lambda: MemoraXClient(api_key="k", base_url="http://127.0.0.1:1", sleep="later")),
        ]
        for name, call in cases:
            with self.subTest(name=name):
                with self.assertRaises(MemoraXConfigError) as ctx:
                    call()
                self.assertEqual(ctx.exception.kind, "config")
                self.assertFalse(ctx.exception.retryable)
                self.assert_no_key(str(ctx.exception))
        self.assertEqual(self.server.state.requests, [])


# ---------------------------------------------------------------------------
# Injectable transport and wait mechanics
# ---------------------------------------------------------------------------


class TransportTests(T2TestCase):
    def test_injectable_transport_add(self) -> None:
        transport = _FakeTransport(lambda *args: TransportResponse(
            202, {"Content-Type": "application/json"},
            json.dumps({"success": True, "data": {"task_id": "fake-task-1", "status": "accepted", "data": None, "balances": []},
                        "meta": {"request_id": "req-fake-1", "timestamp": "2026-12-18T00:00:00Z"}}).encode("utf-8"),
        ))
        client = MemoraXClient(base_url="https://memorax.invalid/v1/", api_key=TEST_KEY, timeout=7.5, transport=transport)
        response = client.add("user-fake", _MESSAGE, agent_id="t2-profile", app_id="whalebot-t2", session_id="s1")
        self.assertEqual(client.base_url, "https://memorax.invalid")
        self.assertEqual(len(transport.calls), 1)
        call = transport.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["url"], "https://memorax.invalid/v1/memories/add")
        self.assertEqual(call["headers"]["Authorization"], f"Token {TEST_KEY}")
        self.assertEqual(call["headers"]["Content-Type"], "application/json")
        self.assertEqual(call["timeout"], 7.5)
        sent = json.loads(call["body"].decode("utf-8"))
        self.assertEqual(sent["user_id"], "user-fake")
        self.assertEqual(sent["agent_id"], "t2-profile")
        self.assertEqual(sent["messages"][0]["role"], "user")
        self.assertEqual(task_id_of(response), "fake-task-1")
        self.assertEqual(request_id_of(response), "req-fake-1")
        self.assert_no_key(repr(client))

    def test_wait_uses_injected_transport_and_sleep(self) -> None:
        statuses = ["processing", "processing", "success"]
        transport = _FakeTransport(lambda *args: TransportResponse(200, {}, b"{}"))
        sleeps: list[float] = []

        def responder(method: str, url: str, headers: Any, body: Any, timeout: float) -> TransportResponse:
            index = len(transport.calls)
            payload = {
                "task_id": "task-abc", "status": statuses[index - 1],
                "phase": "done" if statuses[index - 1] == "success" else "processing",
                "memory": {"total": 1} if statuses[index - 1] == "success" else None,
                "error": None, "meta": {"request_id": f"req-status-{index}"},
            }
            return TransportResponse(200, {"Content-Type": "application/json"}, json.dumps(payload).encode("utf-8"))

        transport.responder = responder
        client = MemoraXClient(base_url="https://memorax.invalid", api_key=TEST_KEY, transport=transport,
                               sleep=sleeps.append, poll_interval=0.25)
        final = client.wait("task-abc", timeout=10.0)
        self.assertEqual(final["status"], "success")
        self.assertEqual(final["memory"], {"total": 1})
        self.assertEqual(sleeps, [0.25, 0.25])
        self.assertEqual(len(transport.calls), 3)
        self.assertTrue(all(c["method"] == "GET" for c in transport.calls))
        self.assertTrue(all(c["url"] == "https://memorax.invalid/v1/memories/add/status/task-abc" for c in transport.calls))
        self.assert_no_key(repr(client), str(final))


# ---------------------------------------------------------------------------
# search_items / helper functions
# ---------------------------------------------------------------------------


class HelperTests(unittest.TestCase):
    def test_search_items_data_data_shape_and_normalisation(self) -> None:
        content_only = {"id": "m2", "content": "来自 content"}
        response = {
            "success": True,
            "data": {
                "task_id": "search-1", "status": "completed",
                "data": [
                    {"id": "m1", "memory": "主记忆", "content_type": "code", "created_at": "2026-11-06T00:00:00Z", "categories": ["偏好"], "score": 0.9},
                    content_only,
                    {"id": "m3", "text": "来自 text"},
                    {"id": "m4", "content": [{"type": "text", "text": "部件A"}, {"type": "text", "text": "部件B"}]},
                    {"id": "m5", "data": {"memory": "嵌套记忆"}},
                    {"memory_id": "m6", "memory": "以 memory_id 为 id"},
                    "裸字符串",
                    42,
                ],
            },
        }
        items = search_items(response)
        self.assertEqual(len(items), 7)
        self.assertEqual(items[0]["id"], "m1")
        self.assertEqual(items[0]["memory"], "主记忆")
        self.assertEqual(items[0]["content"], "主记忆")
        self.assertEqual(items[0]["text"], "主记忆")
        self.assertEqual(items[0]["created_at"], "2026-11-06T00:00:00Z")
        self.assertEqual(items[0]["categories"], ["偏好"])
        self.assertEqual(items[0]["score"], 0.9)
        self.assertEqual(items[1]["id"], "m2")
        self.assertEqual(items[1]["memory"], "来自 content")
        self.assertEqual(items[1]["content"], "来自 content")
        self.assertEqual(items[1]["text"], "来自 content")
        self.assertNotIn("memory", content_only)
        self.assertEqual(items[2]["memory"], "来自 text")
        self.assertEqual(items[3]["memory"], "部件A\n部件B")
        self.assertEqual(items[4]["memory"], "嵌套记忆")
        self.assertEqual(items[5]["id"], "m6")
        self.assertEqual(items[6], {"id": None, "memory": "裸字符串", "content": "裸字符串", "text": "裸字符串"})

    def test_search_items_wrappers_limit_and_errors(self) -> None:
        self.assertEqual(search_items({"data": [{"id": "x", "memory": "m"}]}), [{"id": "x", "memory": "m", "content": "m", "text": "m"}])
        self.assertEqual(search_items([{"memory": "raw-list"}, {"content": "content-only"}])[1]["memory"], "content-only")
        self.assertEqual(search_items({"data": {"data": []}}), [])
        self.assertEqual(search_items({"data": {"data": {"id": "solo", "memory": "单条"}}})[0]["id"], "solo")
        self.assertEqual(search_items({"success": True, "data": {"status": "completed"}}), [])
        self.assertEqual(search_items(None), [])
        self.assertEqual(search_items("not-a-response"), [])
        response = {"data": {"data": [{"id": "1", "memory": "a"}, {"id": "2", "memory": "b"}, {"id": "3", "memory": "c"}]}}
        self.assertEqual([item["id"] for item in search_items(response, limit=2)], ["1", "2"])
        self.assertEqual(search_items(response, limit=0), [])
        for bad in (-1, True, 1.5, "2"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    search_items(response, limit=bad)  # type: ignore[arg-type]

    def test_id_helpers_and_timestamp_helper(self) -> None:
        self.assertEqual(task_id_of({"data": {"task_id": "t1"}}), "t1")
        self.assertEqual(task_id_of({"task_id": "t2"}), "t2")
        self.assertIsNone(task_id_of({"data": {}}))
        self.assertEqual(request_id_of({"meta": {"request_id": "r1"}}), "r1")
        self.assertEqual(request_id_of({"error": {"request_id": "r2"}}), "r2")
        self.assertIsNone(request_id_of({"data": {}}))
        self.assertEqual(to_timestamp_ms(-1), -1)
        self.assertEqual(to_timestamp_ms(None), -1)
        self.assertEqual(to_timestamp_ms(DT_UTC), DT_MS)
        self.assertEqual(to_timestamp_ms(dt.datetime(2026, 11, 6, 8, 0, 0)), 1793952000000)
        self.assertEqual(to_timestamp_ms(1700000000.25), 1700000000250)
        self.assertEqual(to_timestamp_ms(1700000000123.0), 1700000000123)
        self.assertEqual(to_timestamp_ms(1700000000123), 1700000000123)
        for bad in (True, "1700000000", -2, float("nan"), float("inf")):
            with self.subTest(bad=bad):
                with self.assertRaises(MemoraXInvalidRequestError):
                    to_timestamp_ms(bad)


# ---------------------------------------------------------------------------
# check_memorax.py CLI (subprocess, local mock only)
# ---------------------------------------------------------------------------


def _run_tool(args: list[str], env_extra: dict[str, str] | None = None, timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
    env = {
        key: value for key, value in os.environ.items()
        if not key.upper().startswith("MEMORAX_") and key.upper() not in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"}
    }
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    env["PYTHONIOENCODING"] = "utf-8"
    if env_extra:
        env.update(env_extra)
    command = [sys.executable, "-B", "-X", "utf8", "tools/check_memorax.py", *args]
    return subprocess.run(command, cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)


class CheckToolTests(T2TestCase):
    def test_mock_read_only_default_does_not_write(self) -> None:
        proc = _run_tool(["--mock", "--json"])
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        report = json.loads(proc.stdout)
        self.assertTrue(report["ok"])
        self.assertEqual(report["mode"], "read-only")
        self.assertEqual(report["service"], "mock-local")
        self.assertEqual(report["endpoint_kind"], "mock-local")
        self.assertFalse(report["verified_against_real_service"])
        self.assertEqual([step["name"] for step in report["steps"]], ["config", "health_search"])
        self.assertTrue(report["steps"][1]["read_only"])
        self.assertEqual(report["steps"][1]["writes"], 0)
        self.assertEqual(report["mock_stats"]["writes"], 0)
        self.assertEqual(report["mock_stats"]["searches"], 1)
        self.assertEqual(report["mock_stats"]["memories"], 0)
        self.assertTrue(report["warnings"])
        self.assertIn("非真实 MemoraX", report["warnings"][0])
        self.assertNotIn(TEST_KEY, proc.stdout + proc.stderr)
        self.assertEqual(proc.stderr.strip(), "")

    def test_mock_write_full_closed_loop(self) -> None:
        proc = _run_tool(["--mock", "--write", "--json", "--interval", "0.01", "--recall-delay", "0.01", "--top-k", "10"])
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        report = json.loads(proc.stdout)
        self.assertTrue(report["ok"])
        self.assertEqual(report["mode"], "write")
        self.assertEqual(report["service"], "mock-local")
        self.assertFalse(report["verified_against_real_service"])
        self.assertEqual([step["name"] for step in report["steps"]], ["config", "add", "wait", "search"])
        add_step, wait_step, search_step = report["steps"][1], report["steps"][2], report["steps"][3]
        self.assertEqual(add_step["http_status"], 202)
        self.assertEqual(add_step["content_type"], "auto")
        self.assertEqual(add_step["mode"], "raw")
        self.assertTrue(add_step["task_id"])
        self.assertEqual(add_step["request_id"], "mock-req-add-1")
        self.assertEqual(wait_step["status"], "success")
        self.assertEqual(wait_step["phase"], "done")
        self.assertTrue(search_step["marker_found"])
        self.assertEqual(search_step["attempts"], 1)
        self.assertEqual(search_step["result_count"], 1)
        self.assertEqual(search_step["output_mode"], "raw")
        self.assertEqual(search_step["top_k"], 10)
        self.assertEqual(report["mock_stats"]["writes"], 1)
        self.assertEqual(report["mock_stats"]["searches"], 1)
        self.assertEqual(report["mock_stats"]["status_calls"], 2)
        self.assertEqual(report["mock_stats"]["memories"], 1)
        self.assertTrue(any("没有公开删除接口" in w or "无法通过 API 删除" in w for w in report["warnings"]))
        self.assertEqual(proc.stderr.strip(), "")

    def test_mock_write_work_content_type(self) -> None:
        proc = _run_tool(["--mock", "--write", "--json", "--content-type", "work", "--interval", "0.01", "--recall-delay", "0.01"])
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["steps"][1]["content_type"], "work")
        self.assertTrue(report["steps"][3]["marker_found"])

    def test_missing_key_exits_2_with_clear_message(self) -> None:
        proc = _run_tool(["--config-only", "--json"])
        self.assertEqual(proc.returncode, 2)
        report = json.loads(proc.stdout)
        self.assertFalse(report["ok"])
        self.assertEqual(report["mode"], "config-only")
        self.assertEqual(report["error"]["kind"], "config")
        self.assertEqual(report["error"]["code"], "missing_api_key")
        self.assertIn("MEMORAX_API_KEY", report["error"]["message"])
        self.assertEqual([step["name"] for step in report["steps"]], ["config"])
        self.assertFalse(report["steps"][0]["ok"])
        self.assertFalse(report["verified_against_real_service"])
        self.assertEqual(proc.stderr.strip(), "")

        human = _run_tool(["--config-only"])
        self.assertEqual(human.returncode, 2)
        self.assertIn("MEMORAX_API_KEY", human.stderr)
        self.assertIn("FAIL", human.stdout)

    def test_placeholder_key_rejected_without_network(self) -> None:
        proc = _run_tool(["--config-only", "--json"], env_extra={"MEMORAX_API_KEY": "YOUR_API_KEY"})
        self.assertEqual(proc.returncode, 2)
        report = json.loads(proc.stdout)
        self.assertFalse(report["ok"])
        self.assertEqual(report["error"]["kind"], "config")
        self.assertEqual(report["error"]["code"], "placeholder_api_key")
        self.assertIn("占位符", report["error"]["message"])
        self.assertNotIn("YOUR_API_KEY", proc.stdout + proc.stderr)

    def test_config_only_with_dummy_key_never_prints_key(self) -> None:
        dummy = "unit-test-t2-config-only-secret-98765"
        proc = _run_tool(["--config-only", "--json"], env_extra={"MEMORAX_API_KEY": dummy})
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        report = json.loads(proc.stdout)
        self.assertTrue(report["ok"])
        self.assertEqual(report["mode"], "config-only")
        self.assertEqual(report["endpoint_kind"], "official")
        self.assertEqual(report["base_url"], "https://platform.memoraxai.com")
        self.assertTrue(report["api_key_configured"])
        self.assertFalse(report["verified_against_real_service"])
        self.assertEqual([step["name"] for step in report["steps"]], ["config"])
        self.assertNotIn(dummy, proc.stdout + proc.stderr)
        self.assertEqual(proc.stderr.strip(), "")

        bad_base = _run_tool(["--config-only", "--json"], env_extra={"MEMORAX_API_KEY": "unit-test-other-key-123", "MEMORAX_BASE_URL": "ftp://bad.example"})
        self.assertEqual(bad_base.returncode, 2)
        self.assertEqual(json.loads(bad_base.stdout)["error"]["kind"], "config")

    def test_external_mock_auth_failure_exit_1_and_redaction(self) -> None:
        self.server.enqueue(401, {
            "success": False,
            "error": {"code": "invalid_token", "reason": "invalid_token", "message": f"bad token: Token {TEST_KEY}"},
            "meta": {"request_id": "req-cli-401"},
        })
        proc = _run_tool(["--json", "--timeout", "5"], env_extra={"MEMORAX_API_KEY": TEST_KEY, "MEMORAX_BASE_URL": self.server.base_url})
        self.assertEqual(proc.returncode, 1, msg=proc.stdout + proc.stderr)
        report = json.loads(proc.stdout)
        self.assertFalse(report["ok"])
        self.assertEqual(report["mode"], "read-only")
        self.assertEqual(report["endpoint_kind"], "custom")
        self.assertFalse(report["verified_against_real_service"])
        self.assertEqual(report["error"]["kind"], "auth")
        self.assertEqual(report["error"]["http_status"], 401)
        self.assertEqual(report["error"]["request_id"], "req-cli-401")
        self.assertEqual(report["steps"][-1]["name"], "health_search")
        self.assertFalse(report["steps"][-1]["ok"])
        self.assertIn("***", json.dumps(report, ensure_ascii=False))
        self.assertNotIn(TEST_KEY, proc.stdout + proc.stderr)
        self.assertEqual([item["method"] for item in self.server.state.requests], ["POST"])
        self.assertEqual(self.server.state.requests[0]["path"], "/v1/memories/search")
        self.assertEqual(self.server.state.memories, [])


if __name__ == "__main__":
    unittest.main()
