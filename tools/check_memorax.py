#!/usr/bin/env python3
"""Minimal MemoraX v0.1.0 smoke test for T2 (WhaleBot-Memory).

Default: READ-ONLY - validates config and issues one Search (health probe).
Writes only when --write is passed explicitly.

    --config-only  validate env/config only; no network request
    (default)      read-only health check via one Search; no writes
    --write        Add one synthetic raw record -> wait task -> Search recall
    --mock         run against a local 127.0.0.1 mock MemoraX server
                   (NOT the real service; fake key; no external network)

Honesty notes:
* --mock validates this script and t2_memorax.py wire protocol only; JSON output
  says service=mock-local and verified_against_real_service=false.
* --write writes one synthetic record (synthetic IDs/content) and warns that
  MemoraX API v0.1.0 has no public delete endpoint, so the record may remain in
  the account and cannot be removed via the public API.  Do not write real
  personal data.
* The API key is never printed; it is read from MEMORAX_API_KEY only (there is
  no --api-key flag, to keep keys out of shell history).  Output is scrubbed.

Exit codes: 0 pass; 1 smoke/API/network failure; 2 config missing/invalid or CLI
usage error; 130 interrupted.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from t2_memorax import (  # noqa: E402 - path bootstrap above
    DEFAULT_BASE_URL,
    DEFAULT_TOP_K,
    ENV_API_KEY,
    MemoraXClient,
    MemoraXConfigError,
    MemoraXError,
    UrllibTransport,
    request_id_of,
    search_items,
    task_id_of,
)

EXIT_OK, EXIT_FAIL, EXIT_CONFIG, EXIT_INTERRUPTED = 0, 1, 2, 130
OFFICIAL_BASE_URL = DEFAULT_BASE_URL
MOCK_API_KEY = "mock-not-a-real-key"
SMOKE_USER_ID = "whalebot-t2-smoke-user"
SMOKE_AGENT_ID = "whalebot-t2-smoke-agent"
SMOKE_APP_ID = "whalebot-t2-smoke-app"
_PLACEHOLDERS = {"your_api_key", "your-api-key", "your_api_key_here", "replace_me", "replace-me", "changeme", "xxx", "<your api key>", "api_key"}


class _ConfigFailure(Exception):
    def __init__(self, error: dict[str, Any]) -> None:
        super().__init__(error.get("message", "configuration error"))
        self.error = error


def _config_error(code: str, message: str) -> dict[str, Any]:
    return {"kind": "config", "http_status": None, "status_code": None, "code": code, "reason": code,
            "message": message, "request_id": None, "task_id": None, "retryable": False}


def _hint(kind: str | None) -> str:
    table = {
        "config": "检查 MEMORAX_API_KEY / MEMORAX_BASE_URL；不要硬编码或提交密钥。可先 --config-only 或 --mock 自测。",
        "auth": "鉴权失败：核对 Key 有效性与 read（Search/状态）/write（Add）权限，确认不是占位符。",
        "validation": "参数错误：核对字段/枚举/限制（top_k 1-50、query <= 1024、content_type/mode 组合）。",
        "rate_limit": "限流或配额不足：检查额度，按 Retry-After/服务策略退避。",
        "server": "服务端错误：保存 request_id 与 task_id，退避重试或联系服务方；不要把失败当成功。",
        "timeout": "网络或请求超时：检查网络/代理/超时设置；本次未确认服务状态。",
        "network": "连接失败：检查网络、DNS、TLS 与 base_url。",
        "invalid_json": "返回非法 JSON：可能被代理/网关拦截；保存 request_id 并核对 base_url。",
        "invalid_response": "响应结构不符合预期：保存 request_id，核对文档版本与服务端变更。",
        "api_error": "HTTP 2xx 但 success=false：保存 request_id，按 error 排查。",
        "task_failed": "写入任务失败：保留 task_id 与 error，检查内容/长度/权限后再决定是否重写。",
        "wait_timeout": "轮询超时：任务可能仍在处理；用同一 task_id 重新查询，勿重复盲写。",
        "recall_miss": "写入成功但检索未命中：可能 raw 原文投影未返回、索引延迟、filters（or 嵌套）或 top_k 截断；请人工核查 task_id/request_id。",
        "interrupted": "已中断；本次检查未完成，不要视为通过。",
        "unexpected": "未预期错误：查看 message；正常路径不会输出密钥。",
    }
    return table.get(kind or "", "查看 error 的 message/request_id/task_id，并核对 docs/MEMORAX_INTEGRATION.md 或 task-7 说明。")


def _scrub(value: Any, secrets: list[str]) -> Any:
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, "***")
        return value
    if isinstance(value, Mapping):
        return {_scrub(str(k), secrets): _scrub(v, secrets) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub(v, secrets) for v in value]
    return value


def _human(report: dict[str, Any]) -> str:
    lines = [f"MemoraX T2 smoke check | mode={report.get('mode')} | service={report.get('service')} | endpoint={report.get('endpoint_kind')}"]
    if report.get("base_url"):
        lines.append(f"base_url: {report['base_url']}")
    lines.append(f"api_key_configured: {'yes' if report.get('api_key_configured') else 'no'} (key value is never printed)")
    for warning in report.get("warnings") or []:
        lines.append(f"[warn] {warning}")
    for step in report.get("steps") or []:
        label = "OK" if step.get("ok") else "FAIL"
        extras = ", ".join(f"{k}={v}" for k, v in step.items() if k not in ("name", "ok", "error") and v not in (None, "", []))
        lines.append(f"[{step.get('name')}] {label}" + (f" {extras}" if extras else ""))
    if report.get("mock_stats"):
        lines.append("mock_stats: " + json.dumps(report["mock_stats"], ensure_ascii=False))
    if report.get("ok"):
        lines.append("RESULT: PASS")
    else:
        err = report.get("error") or {}
        lines.append(f"RESULT: FAIL kind={err.get('kind')} http_status={err.get('http_status')} request_id={err.get('request_id')} task_id={err.get('task_id')}")
    return "\n".join(lines)


def _emit(report: dict[str, Any], args: argparse.Namespace, code: int, secrets: list[str]) -> int:
    cleaned = _scrub(report, secrets)
    if args.json:
        print(json.dumps(cleaned, ensure_ascii=False, indent=2))
        sys.stdout.flush()
        return code
    print(_human(cleaned))
    if not cleaned.get("ok"):
        err = cleaned.get("error") or {}
        sys.stderr.write(f"错误：{err.get('message', '未知错误')}\n提示：{_hint(err.get('kind'))}\n")
        sys.stderr.flush()
    return code


# ---------------------------------------------------------------------------
# Local mock server (--mock only; NOT the real MemoraX service)
# ---------------------------------------------------------------------------


def _match(item: Mapping[str, Any], filters: Any) -> bool:
    if not filters:
        return True
    if not isinstance(filters, Mapping):
        return False
    for key, value in filters.items():
        if key == "and":
            if not isinstance(value, list) or not all(_match(item, cond) for cond in value):
                return False
        elif key == "or":
            if not isinstance(value, list) or not any(_match(item, cond) for cond in value):
                return False
        else:
            if not isinstance(value, Mapping):
                return False
            actual = item.get(key)
            for op, expected in value.items():
                if op == "eq" and actual != expected:
                    return False
                if op == "in" and (not isinstance(expected, list) or actual not in expected):
                    return False
                if op == "gte" and (actual is None or str(actual) < str(expected)):
                    return False
                if op == "gt" and (actual is None or str(actual) <= str(expected)):
                    return False
                if op == "lt" and (actual is None or str(actual) >= str(expected)):
                    return False
                if op == "lte" and (actual is None or str(actual) > str(expected)):
                    return False
                if op not in {"eq", "in", "gte", "gt", "lt", "lte"}:
                    return False
    return True


class _MockState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.memories: list[dict[str, Any]] = []
        self.status_plans: dict[str, list[str]] = {}
        self.writes = 0
        self.searches = 0
        self.status_calls = 0
        self.seq = 0


class _MockHandler(BaseHTTPRequestHandler):
    server_version = "WhaleBotT2MockMemoraX/0.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _state(self) -> _MockState:
        return self.server.state  # type: ignore[attr-defined]

    def _send(self, status: int, payload: Mapping[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            self.wfile.flush()
        except OSError:
            pass

    def _body(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    def _authed(self) -> bool:
        auth = self.headers.get("Authorization") or ""
        return auth.startswith("Token ") and bool(auth[6:].strip())

    def _deny(self) -> bool:
        if self._authed():
            return False
        self._send(401, {"success": False, "error": {"code": "unauthorized", "reason": "invalid_token", "message": "missing or invalid Authorization"}, "meta": {"request_id": "mock-401"}})
        return True

    def do_POST(self) -> None:  # noqa: N802
        if self._deny():
            return
        route = self.path.split("?", 1)[0]
        if route == "/v1/memories/add":
            self._add()
        elif route == "/v1/memories/search":
            self._search()
        else:
            self._send(404, {"success": False, "error": {"code": "not_found", "reason": "unknown_route", "message": "unknown mock route"}, "meta": {"request_id": "mock-404"}})

    def do_GET(self) -> None:  # noqa: N802
        if self._deny():
            return
        prefix = "/v1/memories/add/status/"
        route = self.path.split("?", 1)[0]
        if not route.startswith(prefix):
            self._send(404, {"success": False, "error": {"code": "not_found", "reason": "unknown_route", "message": "unknown mock route"}, "meta": {"request_id": "mock-404"}})
            return
        task_id = urllib.parse.unquote(route[len(prefix):])
        state = self._state()
        with state.lock:
            state.status_calls += 1
            plan = state.status_plans.get(task_id)
            status = plan.pop(0) if plan else "success"
            state.seq += 1
            seq = state.seq
        phase = {"processing": "processing", "success": "done", "failed": "failed"}.get(status, "unknown")
        error = {"code": "write_rejected", "reason": "content_rejected", "message": "mock task failed"} if status == "failed" else None
        self._send(200, {"task_id": task_id, "status": status, "phase": phase,
                         "memory": {"total": 1} if status in ("success", "completed", "done") else None,
                         "error": error, "meta": {"request_id": f"mock-req-status-{seq}"}})

    def _add(self) -> None:
        payload = self._body()
        user_id = payload.get("user_id")
        messages = payload.get("messages")
        if not isinstance(user_id, str) or not user_id.strip() or not isinstance(messages, list) or not messages:
            self._send(422, {"success": False, "error": {"code": "validation_error", "reason": "invalid_parameter", "message": "user_id and messages are required"}, "meta": {"request_id": "mock-422"}})
            return
        texts = [m.get("content") for m in messages if isinstance(m, dict) and isinstance(m.get("content"), str)]
        state = self._state()
        now = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
        with state.lock:
            state.seq += 1
            seq = state.seq
            state.writes += 1
            task_id = f"mock-task-{uuid.uuid4().hex[:12]}"
            state.status_plans[task_id] = ["processing", "success"]
            state.memories.append({
                "id": f"mock-mem-{seq:04d}", "memory": "\n".join(texts), "content_type": payload.get("content_type") or "auto",
                "user_id": user_id.strip(), "agent_id": payload.get("agent_id"), "app_id": payload.get("app_id"),
                "session_id": payload.get("session_id"), "created_at": now, "updated_at": now,
            })
        self._send(202, {"success": True, "data": {"task_id": task_id, "status": "accepted", "data": None, "balances": []},
                         "meta": {"request_id": f"mock-req-add-{seq}", "timestamp": now}})

    def _search(self) -> None:
        payload = self._body()
        user_id = payload.get("user_id")
        if not isinstance(user_id, str) or not user_id.strip():
            self._send(422, {"success": False, "error": {"code": "validation_error", "reason": "invalid_parameter", "message": "user_id is required"}, "meta": {"request_id": "mock-422"}})
            return
        raw_top_k = payload.get("top_k", 8)
        top_k = raw_top_k if isinstance(raw_top_k, int) and not isinstance(raw_top_k, bool) and raw_top_k > 0 else 8
        state = self._state()
        with state.lock:
            state.searches += 1
            seq = state.searches
            items = [{
                key: m[key] for key in ("id", "memory", "content_type", "user_id", "agent_id", "app_id", "session_id", "created_at", "updated_at")
            } for m in state.memories if m["user_id"] == user_id.strip() and _match(m, payload.get("filters"))][: max(top_k * 2, 1)]
        now = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
        self._send(200, {"success": True, "data": {"task_id": f"mock-search-{seq}", "status": "completed", "data": items,
                                                   "meta_info": {"mode": "fast", "pipeline_status": "fast_search", "recall_decision": None},
                                                   "balances": []}, "meta": {"request_id": f"mock-req-search-{seq}", "timestamp": now}})


class _MockServer:
    def __init__(self) -> None:
        self.state = _MockState()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _MockHandler)
        self.httpd.daemon_threads = True
        self.httpd.state = self.state  # type: ignore[attr-defined]
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self) -> None:
        try:
            self.httpd.shutdown()
        finally:
            self.httpd.server_close()
            self.thread.join(timeout=3)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="check_memorax.py",
        description="MemoraX v0.1.0 最小 smoke test（T2）。默认只读；--write 才写入合成记录；--mock 为本地模拟（非真实服务）。",
        epilog=(
            "examples:\n"
            "  python -B -X utf8 tools/check_memorax.py --config-only --json\n"
            "  python -B -X utf8 tools/check_memorax.py --json            # 只读 Search\n"
            "  python -B -X utf8 tools/check_memorax.py --write --json    # 写入合成记录并验证召回\n"
            "  python -B -X utf8 tools/check_memorax.py --mock --json\n"
            "  python -B -X utf8 tools/check_memorax.py --mock --write --json\n"
            "\nenv: MEMORAX_API_KEY (真实模式必填); MEMORAX_BASE_URL (默认 https://platform.memoraxai.com)\n"
            "exit: 0=通过; 1=smoke/API/网络失败; 2=配置缺失/无效或用法错误; 130=中断"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--config-only", action="store_true", help="只检查配置，不发起网络请求")
    mode.add_argument("--write", action="store_true", help="写一条合成记录并轮询/检索验证（会留数据；无公开删除接口）")
    parser.add_argument("--mock", action="store_true", help="本地 127.0.0.1 mock 自测（非真实 MemoraX，假 Key，不访问外网）")
    parser.add_argument("--json", action="store_true", help="stdout 输出 JSON（失败也输出 JSON）")
    parser.add_argument("--base-url", default=None, help="覆盖 MEMORAX_BASE_URL（不能与 --mock 同用）")
    parser.add_argument("--timeout", type=float, default=30.0, help="单次 HTTP 超时秒数（默认 30）")
    parser.add_argument("--wait-timeout", type=float, default=90.0, help="等待 Add 任务的总超时秒数（默认 90）")
    parser.add_argument("--interval", type=float, default=None, help="轮询间隔秒数（真实默认 0.5；--mock 默认 0.05）")
    parser.add_argument("--top-k", type=int, default=DEFAULT_TOP_K, help="召回检索 top_k（1-50，默认 8）")
    parser.add_argument("--content-type", choices=["auto", "work"], default="auto", help="--write 的 content_type（默认 auto，与 t2_memory.py 一致）")
    parser.add_argument("--recall-attempts", type=int, default=3, help="--write 后检索 marker 的最大尝试次数（默认 3）")
    parser.add_argument("--recall-delay", type=float, default=None, help="召回重试间隔秒数（真实默认 1.0；--mock 默认 0.05）")
    parser.add_argument("--debug", action="store_true", help="stderr 输出调试日志（仅方法/路径/状态，不含密钥/正文）")
    return parser


def _args(argv: list[str] | None) -> argparse.Namespace:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.mock and args.base_url:
        parser.error("--mock 不能与 --base-url 同时使用")
    if args.mock and args.config_only:
        parser.error("--config-only 检查真实环境变量，不能与 --mock 同时使用")
    if args.interval is None:
        args.interval = 0.05 if args.mock else 0.5
    if args.recall_delay is None:
        args.recall_delay = 0.05 if args.mock else 1.0
    if not (0 < args.timeout <= 3600):
        parser.error("--timeout 必须在 (0, 3600] 秒")
    if not (0 <= args.wait_timeout <= 3600):
        parser.error("--wait-timeout 必须在 [0, 3600] 秒")
    if not (0 <= args.interval <= 3600):
        parser.error("--interval 必须在 [0, 3600] 秒")
    if not (1 <= args.top_k <= 50):
        parser.error("--top-k 必须在 1-50 之间")
    if not (1 <= args.recall_attempts <= 10):
        parser.error("--recall-attempts 必须在 1-10 之间")
    if not (0 <= args.recall_delay <= 300):
        parser.error("--recall-delay 必须在 [0, 300] 秒")
    return args


def _real_client(args: argparse.Namespace, secrets: list[str]) -> MemoraXClient:
    raw = os.environ.get(ENV_API_KEY)
    if not raw or not raw.strip():
        raise _ConfigFailure(_config_error(
            "missing_api_key",
            f"未检测到环境变量 {ENV_API_KEY}。请先设置真实 Key（bash: export {ENV_API_KEY}=\"...\"；PowerShell: $env:{ENV_API_KEY}=\"...\"），"
            "或运行 --mock 在本地模拟服务上自测（不访问真实服务）。不要硬编码、提交或打印密钥。",
        ))
    key = raw.strip()
    secrets.append(key)
    if key.lower() in _PLACEHOLDERS:
        raise _ConfigFailure(_config_error(
            "placeholder_api_key",
            f"{ENV_API_KEY} 看起来仍是文档示例占位符。请替换为控制台中的真实 Key；不要写进仓库或终端历史。",
        ))
    try:
        return MemoraXClient(base_url=args.base_url, api_key=key, timeout=args.timeout)
    except MemoraXConfigError as exc:
        raise _ConfigFailure(exc.to_dict()) from exc


def main(argv: list[str] | None = None) -> int:
    args = _args(argv)
    if args.debug:
        logging.basicConfig(level=logging.DEBUG, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    mode = "config-only" if args.config_only else ("write" if args.write else "read-only")
    report: dict[str, Any] = {
        "ok": False, "mode": mode, "service": "mock-local" if args.mock else "memorax",
        "endpoint_kind": "mock-local" if args.mock else "custom", "verified_against_real_service": False,
        "base_url": None, "api_key_configured": False, "steps": [], "warnings": [], "error": None,
    }
    secrets: list[str] = []
    mock: _MockServer | None = None
    if args.mock:
        report["warnings"].append("本地模拟服务（非真实 MemoraX）；仅验证脚本与协议，不能证明真实服务/真实 Key/真实网络可用。")
    if args.write:
        report["warnings"].append("--write 会写入一条合成测试记录；v0.1.0 无公开删除接口，可能无法通过 API 删除。请勿写入真实个人数据。")

    def finish(code: int) -> int:
        if mock is not None:
            st = mock.state
            report["mock_stats"] = {"writes": st.writes, "searches": st.searches, "status_calls": st.status_calls, "memories": len(st.memories)}
        report["ok"] = code == EXIT_OK
        report["verified_against_real_service"] = bool(
            code == EXIT_OK and not args.mock and report.get("endpoint_kind") == "official" and mode in ("read-only", "write")
        )
        return _emit(report, args, code, secrets)

    try:
        if args.mock:
            mock = _MockServer()
            report["base_url"] = mock.base_url
            report["endpoint_kind"] = "mock-local"
            report["api_key_configured"] = True
            transport = UrllibTransport(opener=urllib.request.build_opener(urllib.request.ProxyHandler({})))
            client = MemoraXClient(base_url=mock.base_url, api_key=MOCK_API_KEY, timeout=args.timeout, transport=transport)
        else:
            try:
                client = _real_client(args, secrets)
            except _ConfigFailure as exc:
                report["steps"].append({"name": "config", "ok": False, "error": exc.error})
                report["error"] = exc.error
                return finish(EXIT_CONFIG)
            report["base_url"] = client.base_url
            report["api_key_configured"] = True
            report["endpoint_kind"] = "official" if client.base_url == OFFICIAL_BASE_URL else "custom"

        report["steps"].append({"name": "config", "ok": True, "base_url": report["base_url"],
                                "endpoint_kind": report["endpoint_kind"], "mode": mode})
        if mode == "config-only":
            return finish(EXIT_OK)

        if mode == "read-only":
            try:
                probe = client.health(SMOKE_USER_ID)
            except MemoraXError as exc:
                error = exc.to_dict()
                report["steps"].append({"name": "health_search", "ok": False, "error": error})
                report["error"] = error
                return finish(EXIT_FAIL)
            report["steps"].append({"name": "health_search", "ok": True, "read_only": True, "writes": 0,
                                    "http_status": probe.get("http_status"), "request_id": probe.get("request_id"),
                                    "search_status": probe.get("search_status"), "result_count": probe.get("result_count")})
            return finish(EXIT_OK)

        now = dt.datetime.now(dt.timezone.utc)
        run_id = now.strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
        marker = f"WHALEBOT_T2_SMOKE_{run_id}"
        session_id = f"whalebot-t2-smoke-{run_id}"
        content = json.dumps(
            {"schema": "whalebot.t2.smoke.v1", "marker": marker,
             "note": "Synthetic smoke record written by tools/check_memorax.py; safe to ignore.",
             "created_at_utc": now.isoformat()},
            ensure_ascii=False,
        )
        try:
            receipt = client.add(
                SMOKE_USER_ID,
                [{"role": "user", "content": content, "timestamp": int(now.timestamp() * 1000)}],
                agent_id=SMOKE_AGENT_ID, app_id=SMOKE_APP_ID, session_id=session_id,
                content_type=args.content_type, mode="raw",
                metadata={"source": "whalebot-t2-check", "schema": "whalebot.t2.smoke.v1", "marker": marker},
                async_mode=True,
            )
        except MemoraXError as exc:
            error = exc.to_dict()
            report["steps"].append({"name": "add", "ok": False, "error": error})
            report["error"] = error
            return finish(EXIT_FAIL)
        task_id = task_id_of(receipt)
        if not task_id:
            error = {"kind": "invalid_response", "http_status": 202, "code": "missing_task_id", "reason": "missing_task_id",
                     "message": "Add 响应缺少 data.task_id", "request_id": request_id_of(receipt), "task_id": None, "retryable": False}
            report["steps"].append({"name": "add", "ok": False, "http_status": 202, "error": error})
            report["error"] = error
            return finish(EXIT_FAIL)
        report["steps"].append({"name": "add", "ok": True, "http_status": 202, "task_id": task_id,
                                "request_id": request_id_of(receipt), "content_type": args.content_type,
                                "mode": "raw", "marker": marker, "record_chars": len(content)})
        try:
            final = client.wait(task_id, timeout=args.wait_timeout, interval=args.interval)
        except MemoraXError as exc:
            error = exc.to_dict()
            report["steps"].append({"name": "wait", "ok": False, "task_id": task_id, "error": error})
            report["error"] = error
            return finish(EXIT_FAIL)
        report["steps"].append({"name": "wait", "ok": True, "task_id": task_id, "status": final.get("status"),
                                "phase": final.get("phase"), "request_id": request_id_of(final)})

        last_request_id: str | None = None
        items: list[dict[str, Any]] = []
        found: list[dict[str, Any]] = []
        attempts = 0
        for attempt in range(1, args.recall_attempts + 1):
            attempts = attempt
            try:
                response = client.search(
                    SMOKE_USER_ID, marker, top_k=args.top_k, output_mode="raw", mode="fast",
                    agent_ids=[SMOKE_AGENT_ID], app_ids=[SMOKE_APP_ID], session_id=session_id,
                )
            except MemoraXError as exc:
                error = exc.to_dict()
                report["steps"].append({"name": "search", "ok": False, "attempt": attempt, "task_id": task_id, "error": error})
                report["error"] = error
                return finish(EXIT_FAIL)
            last_request_id = request_id_of(response) or last_request_id
            items = search_items(response)
            found = [item for item in items if marker in "\n".join(p for p in (item.get("memory"), item.get("content"), item.get("text")) if isinstance(p, str))]
            if found:
                break
            if attempt < args.recall_attempts and args.recall_delay > 0:
                time.sleep(args.recall_delay)
        step: dict[str, Any] = {
            "name": "search", "ok": bool(found), "task_id": task_id, "request_id": last_request_id,
            "marker_found": bool(found), "result_count": len(items), "attempts": attempts, "top_k": args.top_k,
            "output_mode": "raw",
            "filters": {"agent_ids": [SMOKE_AGENT_ID], "app_ids": [SMOKE_APP_ID], "session_id": session_id},
            "matched_ids": [str(item.get("id")) for item in found[:5]],
        }
        if not found:
            error = {"kind": "recall_miss", "http_status": 200, "code": "marker_not_recalled",
                     "reason": "raw_output_or_indexing_or_filters",
                     "message": "写入任务成功，但检索未返回含合成 marker 的项；可能 raw 未返回原文、索引延迟、filters 处理不同或 top_k 截断。请保留 task_id/request_id 人工核查。",
                     "request_id": last_request_id, "task_id": task_id, "retryable": True}
            step["error"] = error
            report["steps"].append(step)
            report["error"] = error
            return finish(EXIT_FAIL)
        report["steps"].append(step)
        return finish(EXIT_OK)

    except KeyboardInterrupt:
        report["error"] = {"kind": "interrupted", "http_status": None, "code": "interrupted", "reason": "keyboard_interrupt",
                           "message": "用户中断；本次检查未完成。", "request_id": None, "task_id": None, "retryable": False}
        return finish(EXIT_INTERRUPTED)
    except Exception as exc:  # noqa: BLE001 - keep CLI output clean
        report["error"] = {"kind": "unexpected", "http_status": None, "code": type(exc).__name__, "reason": type(exc).__name__,
                           "message": f"{type(exc).__name__}: {exc}", "request_id": None, "task_id": None, "retryable": False}
        return finish(EXIT_FAIL)
    finally:
        if mock is not None:
            mock.close()


if __name__ == "__main__":
    sys.exit(main())
