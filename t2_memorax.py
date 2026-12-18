"""Slim MemoraX API v0.1.0 client for T2 ("越用越懂你").

Used by t2_memory.py.  Standard library only (urllib.request, json, time,
dataclasses, typing); a single client, one transport, a compact error chain and
three response helpers.  This is a fresh T2 adapter, not the T7 mesh client.

Endpoints (MemoraX v0.1.0, docs published 2026-11-06):
    POST /v1/memories/add
    GET  /v1/memories/add/status/{task_id}
    POST /v1/memories/search
No public delete/update/list endpoint exists in v0.1.0.

Interface (task-7 / t2_memory.py):
    MemoraXClient(base_url=None, api_key=None, timeout=30.0, transport=None,
                  sleep=time.sleep, poll_interval=0.5)
    add(user_id, messages, *, agent_id=None, app_id=None, session_id=None,
        content_type="auto", mode="raw", metadata=None, async_mode=True,
        extra=None) -> dict
    status(task_id) -> dict
    wait(task_id, *, timeout=90.0, interval=None) -> dict
    search(user_id, query, *, top_k=8, output_mode="raw", mode="fast",
           agent_ids=None, app_ids=None, session_id=None, created_at_gte=None,
           created_at_lt=None, filters=None, extra=None) -> dict
    health(user_id="whalebot-t2-healthcheck", query=...) -> dict
    helpers: search_items, task_id_of, request_id_of, to_timestamp_ms.

Verification: protocol/error/redaction behaviour is tested against a local
mock HTTP server (tests/test_t2_memorax.py).  No real MEMORAX_API_KEY was
available, so real auth, raw-output layout, filter nesting (or inside and),
error codes, quotas and task retention are UNVERIFIED - run
tools/check_memorax.py with a real key before claiming live behaviour.

Security: the key comes from MEMORAX_API_KEY (or api_key=), is sent only as
"Authorization: Token <key>" to the configured base URL, and is never printed
or logged.  Error fields, raw bodies and nested error objects are redacted;
repr()/str() of client and errors omit it.  Debug logs contain only
method/path/status.  Filters support only documented fields (agent_id, app_id,
session_id, created_at, mem_type); arbitrary metadata keys are not filterable.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import logging
import math
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Sequence

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://platform.memoraxai.com"
ENV_BASE_URL = "MEMORAX_BASE_URL"
ENV_API_KEY = "MEMORAX_API_KEY"
DEFAULT_TIMEOUT = 30.0
DEFAULT_POLL_INTERVAL = 0.5
DEFAULT_WAIT_TIMEOUT = 90.0
DEFAULT_TOP_K = 8

ADD_PATH = "/v1/memories/add"
STATUS_PREFIX = "/v1/memories/add/status/"
SEARCH_PATH = "/v1/memories/search"

_CONTENT_TYPES = frozenset({"code", "work", "auto", "document"})
_ADD_MODES = frozenset({"default", "raw", "pre_summarized"})
_OUTPUT_MODES = frozenset({"raw", "summary", "facts"})
_ROLES = frozenset({"user", "assistant"})
_MESSAGE_KEYS = frozenset({"role", "content", "timestamp", "sender_id"})
_ADD_RESERVED = frozenset(
    {"user_id", "messages", "async_mode", "content_type", "mode", "agent_id", "app_id", "session_id", "metadata"}
)
_SEARCH_RESERVED = frozenset({"user_id", "query", "top_k", "mode", "output_mode", "filters"})
_SUCCESS = frozenset({"success", "completed", "done"})
_FAILED = frozenset({"failed", "error"})
_PENDING = frozenset({"processing", "accepted", "queued", "pending", "running", "in_progress"})
_MAX_ID = 255
_MAX_QUERY = 1024
_TOP_K_MIN, _TOP_K_MAX = 1, 50
_RAW_LIMIT = 4000

__all__ = [
    "ADD_PATH", "DEFAULT_BASE_URL", "DEFAULT_POLL_INTERVAL", "DEFAULT_TIMEOUT", "DEFAULT_TOP_K",
    "DEFAULT_WAIT_TIMEOUT", "ENV_API_KEY", "ENV_BASE_URL", "MemoraXAuthError", "MemoraXClient",
    "MemoraXConfigError", "MemoraXConflictError", "MemoraXConnectionError", "MemoraXError",
    "MemoraXInvalidJSONError", "MemoraXInvalidRequestError", "MemoraXNotFoundError",
    "MemoraXRateLimitError", "MemoraXResponseError", "MemoraXServerError", "MemoraXTaskFailedError",
    "MemoraXTimeoutError", "MemoraXValidationError", "MemoraXWaitTimeoutError", "TransportResponse",
    "UrllibTransport", "request_id_of", "search_items", "task_id_of", "to_timestamp_ms",
]


# ---------------------------------------------------------------------------
# Redaction / small helpers
# ---------------------------------------------------------------------------


def _variant_secrets(secrets: Sequence[str]) -> tuple[str, ...]:
    out: list[str] = []
    for secret in secrets:
        if not secret:
            continue
        for variant in (secret, urllib.parse.quote(secret, safe=""), json.dumps(secret)[1:-1]):
            if variant and variant not in out:
                out.append(variant)
    return tuple(out)


def _redact(value: Any, secrets: Sequence[str]) -> str:
    text = "" if value is None else str(value)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def _sanitize(value: Any, secrets: Sequence[str], depth: int = 0) -> Any:
    if depth > 20:
        return _redact(value, secrets)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _redact(value, secrets)
    if isinstance(value, Mapping):
        return {_redact(k, secrets): _sanitize(v, secrets, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize(v, secrets, depth + 1) for v in value]
    return _redact(value, secrets)


def _truncate(text: str, limit: int = _RAW_LIMIT) -> str:
    return text if len(text) <= limit else text[:limit] + "...[truncated]"


def _snippet(text: str, limit: int = 300) -> str:
    return " ".join(str(text or "").split())[:limit]


def _first_str(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, (int, float)):
        return str(value)
    return None


def _header(headers: Mapping[str, Any] | None, name: str) -> str | None:
    if not headers:
        return None
    target = name.lower()
    for key, value in headers.items():
        if str(key).lower() == target:
            return str(value) if value is not None else None
    return None


def _as_headers(raw: Any) -> dict[str, str]:
    if raw is None:
        return {}
    if isinstance(raw, Mapping):
        return {str(k): str(v) for k, v in raw.items()}
    items = getattr(raw, "items", None)
    if callable(items):
        try:
            return {str(k): str(v) for k, v in items()}
        except Exception:  # noqa: BLE001 - exotic header objects
            return {}
    return {}


def _rid(payload: Any, headers: Mapping[str, Any] | None = None) -> str | None:
    if isinstance(payload, Mapping):
        for container in (payload.get("meta"), payload, payload.get("error"), payload.get("data")):
            if isinstance(container, Mapping):
                value = container.get("request_id")
                if isinstance(value, str) and value.strip():
                    return value.strip()
    for name in ("x-request-id", "request-id", "x-correlation-id"):
        value = _header(headers, name)
        if value and value.strip():
            return value.strip()
    return None


def _tid_from(payload: Any) -> str | None:
    if not isinstance(payload, Mapping):
        return None
    data = payload.get("data")
    if isinstance(data, Mapping):
        value = data.get("task_id")
        if isinstance(value, str) and value.strip():
            return value.strip()
    value = payload.get("task_id")
    return value.strip() if isinstance(value, str) and value.strip() else None


def _retry_after(headers: Mapping[str, Any] | None) -> float | None:
    raw = _header(headers, "retry-after")
    if not raw:
        return None
    try:
        seconds = float(raw.strip())
    except (TypeError, ValueError):
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _encode(payload: Mapping[str, Any]) -> bytes:
    try:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise MemoraXInvalidRequestError(f"请求体无法序列化为 JSON（检查 metadata/extra）: {exc}") from exc


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class MemoraXError(Exception):
    """Base error for T2 MemoraX calls.

    Attributes: kind, http_status, status_code (alias of http_status), code
    (service error.code), reason, message, request_id, task_id, retryable, plus
    optional details/hint/error/raw_body/task_status/last_status/retry_after/
    timeout.  String and nested fields are redacted against the API key.
    """

    kind = "error"

    def __init__(
        self,
        message: str = "",
        *,
        kind: str | None = None,
        http_status: int | None = None,
        code: str | None = None,
        reason: str | None = None,
        request_id: str | None = None,
        task_id: str | None = None,
        retryable: bool = False,
        details: Any = None,
        hint: str | None = None,
        error: Any = None,
        raw_body: str | None = None,
        task_status: Any = None,
        last_status: str | None = None,
        retry_after: float | None = None,
        timeout: float | None = None,
        secrets: Sequence[str] = (),
    ) -> None:
        self._secrets = _variant_secrets(secrets)
        self.kind = kind or type(self).kind
        self.http_status = http_status
        self.status_code = http_status
        self.code = _redact(code, self._secrets) if code is not None else None
        self.reason = _redact(reason, self._secrets) if reason is not None else None
        self.request_id = _redact(request_id, self._secrets) if request_id is not None else None
        self.task_id = _redact(task_id, self._secrets) if task_id is not None else None
        self.retryable = bool(retryable)
        self.details = _sanitize(details, self._secrets) if details is not None else None
        self.hint = _redact(hint, self._secrets) if hint is not None else None
        self.error = _sanitize(error, self._secrets) if error is not None else None
        self.raw_body = _redact(raw_body, self._secrets) if raw_body is not None else None
        self.task_status = _sanitize(task_status, self._secrets) if task_status is not None else None
        self.last_status = _redact(last_status, self._secrets) if last_status is not None else None
        self.retry_after = retry_after
        self.timeout = timeout
        if message:
            self.message = _redact(message, self._secrets)
        elif self.kind == "task_failed":
            self.message = f"MemoraX task failed: {self.task_id or 'unknown'}"
        elif self.kind == "wait_timeout":
            self.message = f"MemoraX task {self.task_id or 'unknown'} did not finish in time"
        elif self.http_status is not None:
            self.message = f"MemoraX request failed with HTTP {self.http_status}"
        else:
            self.message = f"MemoraX {self.kind} error"
        super().__init__(self._format())

    def _format(self) -> str:
        parts = [f"kind={self.kind}"]
        for name in ("http_status", "code", "reason", "request_id", "task_id", "last_status"):
            value = getattr(self, name)
            if value:
                parts.append(f"{name}={value}")
        head = " ".join(parts)
        return f"{type(self).__name__}({head}): {self.message}"

    def __str__(self) -> str:
        return self._format()

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self._format()!r}>"

    def to_dict(self) -> dict[str, Any]:
        """Safe summary for CLI/logging (excludes raw_body and task_status)."""
        out: dict[str, Any] = {
            "kind": self.kind, "http_status": self.http_status, "status_code": self.status_code,
            "code": self.code, "reason": self.reason, "message": self.message,
            "request_id": self.request_id, "task_id": self.task_id, "retryable": self.retryable,
        }
        for name in ("details", "hint", "retry_after", "last_status", "error"):
            value = getattr(self, name)
            if value is not None:
                out[name] = value
        return out


class MemoraXConfigError(MemoraXError):
    """Missing/invalid client configuration (key, base URL, timeout, transport)."""

    kind = "config"


class MemoraXInvalidRequestError(MemoraXError):
    """Client-side validation failed; no HTTP request was sent."""

    kind = "invalid_request"


class MemoraXAuthError(MemoraXError):
    """HTTP 401/403: bad key or insufficient permission."""

    kind = "auth"


class MemoraXValidationError(MemoraXError):
    """HTTP 400/422: request parameters rejected by the service."""

    kind = "validation"


class MemoraXConflictError(MemoraXError):
    """HTTP 409: request conflicts with existing state."""

    kind = "conflict"


class MemoraXNotFoundError(MemoraXError):
    """HTTP 404: task/resource missing, expired or not visible."""

    kind = "not_found"


class MemoraXRateLimitError(MemoraXError):
    """HTTP 429: rate limited or quota exceeded (retry with backoff)."""

    kind = "rate_limit"


class MemoraXServerError(MemoraXError):
    """HTTP 5xx: service/dependency failure."""

    kind = "server"


class MemoraXTimeoutError(MemoraXError):
    """Network or HTTP request timeout (no HTTP status)."""

    kind = "timeout"


class MemoraXConnectionError(MemoraXError):
    """Connection failure (DNS/TLS/refused/reset)."""

    kind = "network"


class MemoraXResponseError(MemoraXError):
    """Unexpected response envelope or HTTP 2xx with success=false."""

    kind = "invalid_response"


class MemoraXInvalidJSONError(MemoraXResponseError):
    """HTTP 2xx response body was not valid JSON."""

    kind = "invalid_json"


class MemoraXTaskFailedError(MemoraXError):
    """Async Add task ended with status=failed; inspect .error and .task_id."""

    kind = "task_failed"


class MemoraXWaitTimeoutError(MemoraXTimeoutError):
    """wait() exhausted its total timeout before the task finished."""

    kind = "wait_timeout"


def _map_status(status: int) -> tuple[type[MemoraXError], str, bool]:
    if status in (401, 403):
        return MemoraXAuthError, "auth", False
    if status == 404:
        return MemoraXNotFoundError, "not_found", False
    if status == 408:
        return MemoraXTimeoutError, "timeout", True
    if status == 409:
        return MemoraXConflictError, "conflict", False
    if status == 425:
        return MemoraXError, "http", True
    if status == 429:
        return MemoraXRateLimitError, "rate_limit", True
    if status in (400, 422):
        return MemoraXValidationError, "validation", False
    if 500 <= status <= 599:
        return MemoraXServerError, "server", True
    return MemoraXError, "http", False


# ---------------------------------------------------------------------------
# Transport
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TransportResponse:
    """Minimal HTTP response returned by a transport."""

    status: int
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""


class UrllibTransport:
    """Default stdlib transport.  Custom transports implement request(...) with
    the same signature, return TransportResponse for any HTTP status, and raise
    TimeoutError/OSError for transport failures; they must not log bodies/headers.
    """

    def __init__(self, *, opener: Any | None = None) -> None:
        self._opener = opener

    def request(self, method: str, url: str, *, headers: Mapping[str, str], body: bytes | None, timeout: float) -> TransportResponse:
        request_headers = dict(headers)
        request_headers.setdefault("User-Agent", "WhaleBot-Memory-T2/0.1 (stdlib-urllib; MemoraX v0.1.0)")
        request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
        try:
            raw = self._opener.open(request, timeout=timeout) if self._opener is not None else urllib.request.urlopen(request, timeout=timeout)
            with raw as response:
                status = getattr(response, "status", None) or response.getcode()
                return TransportResponse(int(status), _as_headers(response.headers), response.read())
        except urllib.error.HTTPError as exc:
            try:
                error_body = exc.read()
            except Exception:  # noqa: BLE001
                error_body = b""
            finally:
                try:
                    exc.close()
                except Exception:  # noqa: BLE001
                    pass
            return TransportResponse(int(exc.code), _as_headers(exc.headers), error_body)


# ---------------------------------------------------------------------------
# Validation / payload helpers
# ---------------------------------------------------------------------------


def _require_user_id(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MemoraXInvalidRequestError("user_id 必须是非空字符串（Add 与 Search 使用同一个值）")
    return value.strip()


def _optional_id(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise MemoraXInvalidRequestError(f"{field} 必须是字符串或 None")
    text = value.strip()
    if not text:
        return None
    if len(text) > _MAX_ID:
        raise MemoraXInvalidRequestError(f"{field} 超过 MemoraX 文档的 255 字符上限")
    return text


def _require_task_id(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MemoraXInvalidRequestError("task_id 必须是非空字符串")
    return value.strip()


def _require_query(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MemoraXInvalidRequestError("query 必须是非空白字符串")
    if len(value) > _MAX_QUERY:
        raise MemoraXInvalidRequestError(f"query 超过 MemoraX 文档的 {_MAX_QUERY} 字符上限")
    return value


def _require_top_k(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise MemoraXInvalidRequestError("top_k 必须是整数")
    if not (_TOP_K_MIN <= value <= _TOP_K_MAX):
        raise MemoraXInvalidRequestError(f"top_k 必须在 {_TOP_K_MIN}-{_TOP_K_MAX} 之间（MemoraX v0.1.0）")
    return value


def _to_ms(value: Any, field: str = "timestamp") -> int:
    """-1 or 13-digit ms; datetime/date -> UTC ms; float seconds -> ms (>=1e11 = ms)."""
    if value is None:
        return -1
    if isinstance(value, bool):
        raise MemoraXInvalidRequestError(f"{field} 不能是布尔值")
    if isinstance(value, dt.datetime):
        moment = value if value.tzinfo is not None else value.replace(tzinfo=dt.timezone.utc)
        try:
            millis = int(round(moment.timestamp() * 1000.0))
        except (OverflowError, OSError, ValueError) as exc:
            raise MemoraXInvalidRequestError(f"{field} 无法转换为 Unix 毫秒时间戳") from exc
        if millis < -1:
            raise MemoraXInvalidRequestError(f"{field} 不能早于 1970-01-01（或用 -1 表示未提供）")
        return millis
    if isinstance(value, dt.date):
        return int(round(dt.datetime(value.year, value.month, value.day, tzinfo=dt.timezone.utc).timestamp() * 1000.0))
    if isinstance(value, float):
        if not math.isfinite(value):
            raise MemoraXInvalidRequestError(f"{field} 必须是有限数值")
        if value == -1.0:
            return -1
        if value < 0:
            raise MemoraXInvalidRequestError(f"{field} 不能为负（-1 表示未提供）")
        return int(round(value)) if value >= 1e11 else int(round(value * 1000.0))
    if isinstance(value, int):
        if value == -1:
            return -1
        if value < 0:
            raise MemoraXInvalidRequestError(f"{field} 不能为负（-1 表示未提供）")
        return value
    raise MemoraXInvalidRequestError(f"{field} 必须是 -1、13 位毫秒整数、datetime 或 float（秒）")


def to_timestamp_ms(value: Any) -> int:
    """Public helper: datetime/float/int timestamp -> 13-digit ms (or -1)."""
    return _to_ms(value, "value")


def _iso_time(value: Any, field: str) -> str:
    if isinstance(value, dt.datetime):
        moment = value if value.tzinfo is not None else value.replace(tzinfo=dt.timezone.utc)
        return moment.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(value, dt.date):
        return dt.datetime(value.year, value.month, value.day, tzinfo=dt.timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(value, str) and value.strip():
        return value.strip()
    raise MemoraXInvalidRequestError(f"{field} 必须是 ISO 8601 字符串或 datetime")


def _id_list(value: Any, field: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        raw: list[Any] = [value]
    elif isinstance(value, (bytes, bytearray, Mapping)):
        raise MemoraXInvalidRequestError(f"{field} 必须是字符串或字符串序列")
    else:
        try:
            raw = list(value)
        except TypeError as exc:
            raise MemoraXInvalidRequestError(f"{field} 必须是字符串或字符串序列") from exc
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise MemoraXInvalidRequestError(f"{field} 只能包含字符串")
        text = item.strip()
        if not text:
            raise MemoraXInvalidRequestError(f"{field} 不能包含空值")
        if len(text) > _MAX_ID:
            raise MemoraXInvalidRequestError(f"{field} 中的值超过 255 字符上限")
        if text not in out:
            out.append(text)
    return out


def _normalize_messages(messages: Any) -> list[dict[str, Any]]:
    if isinstance(messages, (str, bytes, bytearray, Mapping)):
        raise MemoraXInvalidRequestError("messages 必须是消息列表")
    try:
        raw_messages = list(messages)
    except TypeError as exc:
        raise MemoraXInvalidRequestError("messages 必须是可迭代的消息列表") from exc
    if not raw_messages:
        raise MemoraXInvalidRequestError("messages 不能为空；Add 至少需要一条消息")
    out: list[dict[str, Any]] = []
    for index, item in enumerate(raw_messages):
        if not isinstance(item, Mapping):
            raise MemoraXInvalidRequestError(f"messages[{index}] 必须是对象")
        unknown = [str(k) for k in item.keys() if k not in _MESSAGE_KEYS]
        if unknown:
            raise MemoraXInvalidRequestError(f"messages[{index}] 含未知字段 {sorted(unknown)}；仅支持 {sorted(_MESSAGE_KEYS)}")
        role = item.get("role")
        if not isinstance(role, str) or role.strip().lower() not in _ROLES:
            raise MemoraXInvalidRequestError(f"messages[{index}].role 必须是 'user' 或 'assistant'")
        body = item.get("content")
        if not isinstance(body, str) or not body.strip():
            raise MemoraXInvalidRequestError(f"messages[{index}].content 必须是非空白字符串（T2 写入文本）")
        message: dict[str, Any] = {
            "role": role.strip().lower(),
            "content": body,
            "timestamp": _to_ms(item.get("timestamp", -1), f"messages[{index}].timestamp"),
        }
        sender = item.get("sender_id")
        if sender is not None:
            if not isinstance(sender, str):
                raise MemoraXInvalidRequestError(f"messages[{index}].sender_id 必须是字符串或 None")
            if sender.strip():
                message["sender_id"] = sender.strip()
        out.append(message)
    return out


def _merge_extra(extra: Any, reserved: frozenset[str], label: str) -> dict[str, Any]:
    if not isinstance(extra, Mapping):
        raise MemoraXInvalidRequestError(f"{label} 的 extra 必须是 dict")
    merged: dict[str, Any] = {}
    for key, value in extra.items():
        if not isinstance(key, str) or not key:
            raise MemoraXInvalidRequestError(f"{label} 的 extra 键必须是非空字符串")
        if key in reserved:
            raise MemoraXInvalidRequestError(f"{label} 的 extra 不能覆盖保留字段 {key!r}")
        merged[key] = value
    return merged


def _build_filters(*, agent_ids: Any = None, app_ids: Any = None, session_id: Any = None,
                   created_at_gte: Any = None, created_at_lt: Any = None, filters: Any = None) -> dict[str, Any] | None:
    """Build Search filters: convenience args -> {"and": [...]}; raw filters rules:
    only filters -> verbatim; {"and": [...]} + args -> append; single direct
    condition + args -> wrap in "and"; filters with "or" + args -> raise.
    """
    conditions: list[dict[str, Any]] = []
    agents = _id_list(agent_ids, "agent_ids")
    if agents:
        conditions.append({"agent_id": {"eq": agents[0]}} if len(agents) == 1 else {"or": [{"agent_id": {"eq": v}} for v in agents]})
    apps = _id_list(app_ids, "app_ids")
    if apps:
        conditions.append({"app_id": {"eq": apps[0]}} if len(apps) == 1 else {"or": [{"app_id": {"eq": v}} for v in apps]})
    sid = _optional_id(session_id, "session_id")
    if sid is not None:
        conditions.append({"session_id": {"eq": sid}})
    if created_at_gte is not None:
        conditions.append({"created_at": {"gte": _iso_time(created_at_gte, "created_at_gte")}})
    if created_at_lt is not None:
        conditions.append({"created_at": {"lt": _iso_time(created_at_lt, "created_at_lt")}})

    raw: dict[str, Any] | None = None
    if filters is not None:
        if not isinstance(filters, Mapping):
            raise MemoraXInvalidRequestError("filters 必须是 dict 或 None")
        raw = copy.deepcopy(dict(filters)) or None
    if raw is None:
        return {"and": conditions} if conditions else None
    if not conditions:
        return raw
    keys = set(raw.keys())
    if keys == {"and"}:
        existing = raw.get("and")
        if existing is None:
            existing = []
        if not isinstance(existing, list):
            raise MemoraXInvalidRequestError("filters['and'] 必须是条件数组")
        return {"and": [*existing, *conditions]}
    if "and" not in keys and "or" not in keys:
        if len(raw) != 1:
            raise MemoraXInvalidRequestError("filters 含多个顶层条件键且无 and/or 数组，无法与便捷参数安全合并；请只传完整 filters")
        return {"and": [raw, *conditions]}
    raise MemoraXInvalidRequestError(
        "filters 含 'or' 或其他顶层键时不能与 agent_ids/app_ids/session_id/created_at_* 混用；"
        "请只传完整 filters，或使用仅含 'and' 的 filters"
    )


# ---------------------------------------------------------------------------
# Response helpers
# ---------------------------------------------------------------------------


def request_id_of(response: Any) -> str | None:
    """Return meta.request_id (with error/data/header fallbacks) from a response."""
    return _rid(response, None)


def task_id_of(response: Any) -> str | None:
    """Return data.task_id (or top-level task_id) from an Add/status response."""
    return _tid_from(response)


def _text_of(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        for key in ("text", "memory", "content"):
            if isinstance(value.get(key), str):
                return value[key]
        return None
    if isinstance(value, (list, tuple)):
        parts = [p if isinstance(p, str) else p.get("text") for p in value if isinstance(p, (str, Mapping))]
        texts = [p for p in parts if isinstance(p, str)]
        return "\n".join(texts) if texts else None
    return None


def search_items(response: Any, limit: int | None = None) -> list[dict[str, Any]]:
    """Normalise Search items into dicts with id / memory / content / text.

    Accepts {"data": {"data": [...]}} and {"data": [...]} (bare list too).
    Raw fields are preserved; normalised keys are always present:
    id (id/memory_id), memory (memory > content > text, incl. nested data),
    content and text (falling back to memory).  Bare strings are wrapped.
    limit slices after normalisation; note the service may return up to
    2 * top_k items (top_k is per-channel), so a hard budget is the caller's job.
    """
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 0):
        raise ValueError("limit must be a non-negative integer or None")
    if isinstance(response, (list, tuple)):
        raw_items = list(response)
    elif isinstance(response, Mapping):
        data = response.get("data")
        if isinstance(data, (list, tuple)):
            raw_items = list(data)
        elif isinstance(data, Mapping):
            inner = data.get("data")
            if inner is None:
                inner = data.get("items")
            raw_items = list(inner) if isinstance(inner, (list, tuple)) else ([inner] if isinstance(inner, Mapping) else [])
        else:
            raw_items = []
    else:
        raw_items = []
    out: list[dict[str, Any]] = []
    for raw in raw_items:
        if isinstance(raw, str):
            out.append({"id": None, "memory": raw, "content": raw, "text": raw})
            continue
        if not isinstance(raw, Mapping):
            continue
        item = dict(raw)
        nested = raw.get("data") if isinstance(raw.get("data"), Mapping) else None
        memory = _text_of(raw.get("memory")) or _text_of(raw.get("content")) or _text_of(raw.get("text"))
        if memory is None and nested is not None:
            memory = _text_of(nested.get("memory")) or _text_of(nested.get("content")) or _text_of(nested.get("text"))
        content_text = _text_of(raw.get("content")) if "content" in raw else None
        text_text = _text_of(raw.get("text")) if "text" in raw else None
        identifier = raw.get("id", raw.get("memory_id"))
        if identifier is None and nested is not None:
            identifier = nested.get("id")
        item["id"] = None if identifier is None else (identifier if isinstance(identifier, str) else str(identifier))
        item["memory"] = memory
        item["content"] = content_text if content_text is not None else memory
        item["text"] = text_text if text_text is not None else memory
        out.append(item)
    return out[:limit] if limit is not None else out


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


def _resolve_base_url(base_url: Any) -> str:
    raw = base_url if base_url is not None else os.environ.get(ENV_BASE_URL)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raw = DEFAULT_BASE_URL
    if not isinstance(raw, str):
        raise MemoraXConfigError(f"base_url 必须是字符串（或通过 {ENV_BASE_URL} 配置）")
    normalized = raw.strip().rstrip("/")
    if normalized.endswith("/v1"):
        normalized = normalized[:-3].rstrip("/")
    if not normalized or any(ch.isspace() for ch in normalized):
        raise MemoraXConfigError("base_url 不能为空或包含空白")
    parsed = urllib.parse.urlsplit(normalized)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise MemoraXConfigError(f"base_url 必须是 http(s)://host[:port][/prefix] 形式（可通过 {ENV_BASE_URL} 配置）")
    if parsed.username is not None or parsed.password is not None:
        raise MemoraXConfigError("base_url 不应包含用户名/密码；请使用 API Key 鉴权")
    if parsed.query or parsed.fragment:
        raise MemoraXConfigError("base_url 不应包含查询串或片段；只填写根地址（不含 /v1）")
    return normalized


def _resolve_api_key(api_key: Any) -> str:
    raw = api_key if api_key is not None else os.environ.get(ENV_API_KEY)
    if not isinstance(raw, str) or not raw.strip():
        raise MemoraXConfigError(
            f"未配置 MemoraX API Key：请设置环境变量 {ENV_API_KEY}（或向 MemoraXClient(api_key=...) 传入）。"
            "不要硬编码、提交或打印密钥；可运行 tools/check_memorax.py --config-only 检查配置。"
        )
    key = raw.strip()
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in key):
        raise MemoraXConfigError(f"{ENV_API_KEY} / api_key 含空白或控制字符；请检查环境变量")
    return key


def _seconds(value: Any, field: str, *, positive: bool, config: bool = False) -> float:
    exc = MemoraXConfigError if config else MemoraXInvalidRequestError
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise exc(f"{field} 必须是{'正数' if positive else '非负数'}（秒）")
    seconds = float(value)
    if not math.isfinite(seconds) or (seconds <= 0 if positive else seconds < 0):
        raise exc(f"{field} 必须是有限的{'正数' if positive else '非负数'}（秒）")
    return seconds


class MemoraXClient:
    """Slim MemoraX v0.1.0 client for T2.

    base_url defaults to MEMORAX_BASE_URL / https://platform.memoraxai.com
    (trailing / and /v1 stripped).  api_key defaults to MEMORAX_API_KEY and is
    never printed/logged.  timeout is per HTTP request (30s).  transport and
    sleep are injectable for tests.  poll_interval is the default wait()
    interval (0.5s; interval=None in wait() uses it).
    """

    def __init__(self, base_url: str | None = None, api_key: str | None = None, timeout: float = DEFAULT_TIMEOUT,
                 transport: Any | None = None, sleep: Callable[[float], Any] = time.sleep,
                 poll_interval: float = DEFAULT_POLL_INTERVAL) -> None:
        self._base_url = _resolve_base_url(base_url)
        self._api_key = _resolve_api_key(api_key)
        self._timeout = _seconds(timeout, "timeout", positive=True, config=True)
        self._poll_interval = _seconds(poll_interval, "poll_interval", positive=False, config=True)
        if not callable(sleep):
            raise MemoraXConfigError("sleep 必须是可调用对象（默认 time.sleep）")
        self._sleep = sleep
        if transport is None:
            self._transport: Any = UrllibTransport()
        elif callable(getattr(transport, "request", None)):
            self._transport = transport
        else:
            raise MemoraXConfigError("transport 必须提供可调用的 request(method, url, *, headers, body, timeout) 方法")
        self._secrets = _variant_secrets((self._api_key,))

    # -- introspection (never includes the key) ---------------------------

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def timeout(self) -> float:
        return self._timeout

    @property
    def poll_interval(self) -> float:
        return self._poll_interval

    @property
    def api_key(self) -> str:
        """Configured API key (for config/health checks; never log it)."""
        return self._api_key

    @property
    def api_key_configured(self) -> bool:
        return bool(self._api_key)

    def config_summary(self) -> dict[str, Any]:
        return {"base_url": self._base_url, "api_key_configured": True, "timeout": self._timeout,
                "poll_interval": self._poll_interval, "transport": type(self._transport).__name__}

    def __repr__(self) -> str:
        return (f"<MemoraXClient base_url={self._base_url!r} api_key_configured=True "
                f"timeout={self._timeout:g} poll_interval={self._poll_interval:g}>")

    # -- request plumbing --------------------------------------------------

    def _headers(self, *, has_body: bool) -> dict[str, str]:
        headers = {"Authorization": f"Token {self._api_key}", "Accept": "application/json"}
        if has_body:
            headers["Content-Type"] = "application/json"
        return headers

    def _error(self, *, status: int, payload: Mapping[str, Any] | None, method: str, path: str,
               headers: Mapping[str, Any], raw_text: str, task_id: str | None,
               force: tuple[type[MemoraXError], str, bool] | None = None) -> MemoraXError:
        error_obj = payload.get("error") if isinstance(payload, Mapping) else None
        err_dict = error_obj if isinstance(error_obj, Mapping) else None
        code = reason = message = hint = None
        details: Any = None
        if err_dict is not None:
            code = _first_str(err_dict.get("code"))
            reason = _first_str(err_dict.get("reason")) or _first_str(err_dict.get("type"))
            message = _first_str(err_dict.get("message")) or _first_str(err_dict.get("detail"))
            details = err_dict.get("details")
            hint = _first_str(err_dict.get("hint"))
        elif isinstance(error_obj, str):
            message = error_obj.strip() or None
        if isinstance(payload, Mapping):
            code = code or _first_str(payload.get("code"))
            reason = reason or _first_str(payload.get("reason"))
            if message is None:
                message = _first_str(payload.get("message")) or _first_str(payload.get("detail"))
            if details is None and "details" in payload:
                details = payload.get("details")
            if hint is None:
                hint = _first_str(payload.get("hint"))
        if message is None:
            message = _snippet(_redact(raw_text, self._secrets)) or f"MemoraX 请求失败：{method} {path} 返回 HTTP {status}"
        cls, kind, retryable = force if force is not None else _map_status(status)
        return cls(
            message, kind=kind, http_status=status, code=code, reason=reason,
            request_id=_rid(payload, headers), task_id=task_id or _tid_from(payload), retryable=retryable,
            details=details, hint=hint, error=error_obj, raw_body=_truncate(_redact(raw_text, self._secrets)),
            retry_after=_retry_after(headers), secrets=self._secrets,
        )

    def _request(self, method: str, path: str, *, payload: Mapping[str, Any] | None = None,
                 task_id: str | None = None, timeout: float | None = None) -> dict[str, Any]:
        body = _encode(payload) if payload is not None else None
        headers = self._headers(has_body=body is not None)
        url = self._base_url + path
        call_timeout = self._timeout if timeout is None else float(timeout)
        if not math.isfinite(call_timeout) or call_timeout <= 0:
            call_timeout = self._timeout
        logger.debug("MemoraX request %s %s", method, path)
        try:
            raw = self._transport.request(method=method, url=url, headers=headers, body=body, timeout=call_timeout)
        except MemoraXError as exc:
            if task_id and not exc.task_id:
                exc.task_id = _redact(task_id, self._secrets)
            raise
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            is_timeout = isinstance(reason, (TimeoutError, socket.timeout))
            message = f"MemoraX 请求超时（{call_timeout:g}s）：{method} {path}" if is_timeout else f"MemoraX 连接失败：{method} {path}：{_redact(reason, self._secrets)}"
            cls = MemoraXTimeoutError if is_timeout else MemoraXConnectionError
            raise cls(message, kind="timeout" if is_timeout else "network", task_id=task_id, retryable=True, secrets=self._secrets) from exc
        try:
            status = int(raw.status)
        except (AttributeError, TypeError, ValueError) as exc:
            raise MemoraXResponseError("transport 返回了无效的 HTTP 状态码", kind="invalid_response", task_id=task_id, retryable=False, secrets=self._secrets) from exc
        resp_headers = _as_headers(getattr(raw, "headers", None))
        body_raw = getattr(raw, "body", b"")
        if isinstance(body_raw, str):
            body_text = body_raw
        elif isinstance(body_raw, (bytes, bytearray)):
            body_text = bytes(body_raw).decode("utf-8", errors="replace")
        else:
            body_text = "" if body_raw is None else str(body_raw)
        logger.debug("MemoraX response %s %s -> HTTP %s", method, path, status)

        stripped = body_text.lstrip("\ufeff").strip()
        parsed: Any = None
        parse_ok = False
        if stripped:
            try:
                parsed = json.loads(stripped)
                parse_ok = True
            except (ValueError, json.JSONDecodeError):
                parse_ok = False

        if 200 <= status <= 299:
            if not parse_ok:
                snippet = _snippet(_redact(body_text, self._secrets))
                message = f"MemoraX 返回了非法 JSON（HTTP {status}，{method} {path}）" + (f"：{snippet}" if snippet else "")
                raise MemoraXInvalidJSONError(
                    message, kind="invalid_json", http_status=status, request_id=_rid(None, resp_headers),
                    task_id=task_id, retryable=False, raw_body=_truncate(_redact(body_text, self._secrets)),
                    secrets=self._secrets,
                )
            if not isinstance(parsed, Mapping):
                raise MemoraXResponseError(
                    f"MemoraX 响应 JSON 不是对象（HTTP {status}）；收到 {type(parsed).__name__}",
                    kind="invalid_response", http_status=status, request_id=_rid(None, resp_headers),
                    task_id=task_id, retryable=False, raw_body=_truncate(_redact(body_text, self._secrets)),
                    secrets=self._secrets,
                )
            if parsed.get("success") is False:
                raise self._error(status=status, payload=parsed, method=method, path=path, headers=resp_headers,
                                  raw_text=body_text, task_id=task_id,
                                  force=(MemoraXResponseError, "api_error", False))
            return dict(parsed)
        raise self._error(status=status, payload=parsed if isinstance(parsed, Mapping) else None,
                          method=method, path=path, headers=resp_headers, raw_text=body_text, task_id=task_id)

    # -- Add ---------------------------------------------------------------

    def add(self, user_id: str, messages: Iterable[Mapping[str, Any]], *, agent_id: str | None = None,
            app_id: str | None = None, session_id: str | None = None, content_type: str = "auto",
            mode: str = "raw", metadata: Mapping[str, Any] | None = None, async_mode: bool = True,
            extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """POST /v1/memories/add.

        messages: non-empty list of {"role": "user"|"assistant", "content":
        non-blank str, "timestamp": -1 or 13-digit ms; datetime/float seconds
        accepted and converted}.  Optional sender_id preserved.  content_type:
        code/work/auto/document (default auto).  mode: default/raw/pre_summarized
        (default raw for T2 structured records).  agent_id/app_id/session_id
        optional (<=255 chars; blank omitted).  metadata: optional dict (hints
        only; not filterable).  async_mode: True by default (production only;
        202 + data.task_id).  extra: additional top-level fields; reserved keys
        rejected.  Returns parsed response; use task_id_of + wait before search.
        """
        uid = _require_user_id(user_id)
        normalized = _normalize_messages(messages)
        if not isinstance(content_type, str) or content_type not in _CONTENT_TYPES:
            raise MemoraXInvalidRequestError(f"content_type 必须是 {sorted(_CONTENT_TYPES)} 之一")
        if not isinstance(mode, str) or mode not in _ADD_MODES:
            raise MemoraXInvalidRequestError(f"mode 必须是 {sorted(_ADD_MODES)} 之一")
        if not isinstance(async_mode, bool):
            raise MemoraXInvalidRequestError("async_mode 必须是布尔值（生产环境只允许 True）")
        if metadata is not None and not isinstance(metadata, Mapping):
            raise MemoraXInvalidRequestError("metadata 必须是 dict 或 None")
        payload: dict[str, Any] = {"user_id": uid, "async_mode": async_mode, "content_type": content_type, "mode": mode}
        for field_name, raw_value in (("agent_id", agent_id), ("app_id", app_id), ("session_id", session_id)):
            cleaned = _optional_id(raw_value, field_name)
            if cleaned is not None:
                payload[field_name] = cleaned
        if metadata is not None:
            payload["metadata"] = copy.deepcopy(dict(metadata))
        payload["messages"] = normalized
        if extra is not None:
            payload.update(_merge_extra(extra, _ADD_RESERVED, "add"))
        return self._request("POST", ADD_PATH, payload=payload)

    # -- Status / wait -----------------------------------------------------

    def status(self, task_id: str) -> dict[str, Any]:
        """GET /v1/memories/add/status/{task_id} once (task_id URL-encoded).

        Returns the status dict (processing/success/failed may all return
        normally); wait() interprets them.  HTTP errors carry task_id.
        """
        tid = _require_task_id(task_id)
        return self._status_request(tid, timeout=self._timeout)

    def _status_request(self, task_id: str, *, timeout: float) -> dict[str, Any]:
        return self._request("GET", f"{STATUS_PREFIX}{urllib.parse.quote(task_id, safe='')}", task_id=task_id, timeout=timeout)

    @staticmethod
    def _status_value(response: Mapping[str, Any]) -> str:
        value = response.get("status")
        if value is None and isinstance(response.get("data"), Mapping):
            value = response["data"].get("status")
        if not isinstance(value, str) or not value.strip():
            raise MemoraXResponseError("MemoraX 任务状态响应缺少 'status' 字段", kind="invalid_response",
                                       http_status=200, task_id=_tid_from(response), request_id=_rid(response, None), retryable=False)
        return value.strip().lower()

    def _task_failed(self, task_id: str, response: Mapping[str, Any]) -> MemoraXTaskFailedError:
        error_value: Any = response.get("error")
        if error_value is None and isinstance(response.get("data"), Mapping):
            error_value = response["data"].get("error")
        err = error_value if isinstance(error_value, Mapping) else None
        code = _first_str(err.get("code")) if err else None
        reason = (_first_str(err.get("reason")) or _first_str(err.get("type"))) if err else None
        message = (_first_str(err.get("message")) or _first_str(err.get("detail"))) if err else (error_value.strip() if isinstance(error_value, str) else None)
        if message is None:
            message = f"MemoraX 写入任务 {task_id} 失败（status=failed）" + (f"：{reason or code}" if (reason or code) else "")
        return MemoraXTaskFailedError(
            message, kind="task_failed", http_status=200, code=code, reason=reason,
            request_id=_rid(response, None), task_id=task_id, retryable=False,
            details=err.get("details") if err else None, hint=_first_str(err.get("hint")) if err else None,
            error=error_value, task_status=response, secrets=self._secrets,
        )

    def _wait_timeout(self, task_id: str, timeout: float, last_status: str | None,
                      last_response: Mapping[str, Any] | None) -> MemoraXWaitTimeoutError:
        message = f"MemoraX 写入任务 {task_id} 在 {timeout:g}s 内未完成" + (f"（最后状态：{last_status}）" if last_status else "")
        return MemoraXWaitTimeoutError(message, kind="wait_timeout", task_id=task_id, retryable=True,
                                       last_status=last_status, timeout=timeout, task_status=last_response, secrets=self._secrets)

    def wait(self, task_id: str, *, timeout: float = DEFAULT_WAIT_TIMEOUT, interval: float | None = None) -> dict[str, Any]:
        """Poll the Add task until success, failure or timeout.

        interval=None uses poll_interval (default 0.5).  Always polls once and
        sleeps at most min(interval, remaining).  success/completed/done ->
        returns the final status dict.  failed/error -> raises
        MemoraXTaskFailedError (task_id, error, task_status, request_id,
        code/reason; http_status=200, retryable=False).  Budget exhausted ->
        raises MemoraXWaitTimeoutError (MemoraXTimeoutError subclass) with
        task_id, last_status, timeout.  Unknown status -> MemoraXResponseError.
        Status HTTP errors propagate with task_id attached (not retried here).
        A status request timeout becomes MemoraXTimeoutError unless the total
        budget is exhausted, in which case it becomes MemoraXWaitTimeoutError.
        """
        tid = _require_task_id(task_id)
        budget = _seconds(timeout, "timeout", positive=False)
        poll = self._poll_interval if interval is None else _seconds(interval, "interval", positive=False)
        deadline = time.monotonic() + budget
        last_response: dict[str, Any] | None = None
        last_status: str | None = None
        while True:
            remaining = deadline - time.monotonic()
            call_timeout = min(self._timeout, max(remaining, 0.05))
            try:
                response = self._status_request(tid, timeout=call_timeout)
            except MemoraXTimeoutError as exc:
                if time.monotonic() >= deadline:
                    raise self._wait_timeout(tid, budget, last_status, last_response) from exc
                raise
            last_response = response
            value = self._status_value(response)
            last_status = value
            if value in _SUCCESS:
                return response
            if value in _FAILED:
                raise self._task_failed(tid, response)
            if value not in _PENDING:
                raise MemoraXResponseError(
                    f"MemoraX 任务 {tid} 返回了未预期的状态：{value!r}", kind="invalid_response",
                    http_status=200, request_id=_rid(response, None), task_id=tid, retryable=False,
                    task_status=response, secrets=self._secrets,
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise self._wait_timeout(tid, budget, last_status, last_response)
            self._sleep(min(poll, remaining))

    # -- Search ------------------------------------------------------------

    def search(self, user_id: str, query: str, *, top_k: int = DEFAULT_TOP_K, output_mode: str = "raw",
               mode: str = "fast", agent_ids: str | Iterable[str] | None = None,
               app_ids: str | Iterable[str] | None = None, session_id: str | None = None,
               created_at_gte: Any = None, created_at_lt: Any = None,
               filters: Mapping[str, Any] | None = None, extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """POST /v1/memories/search.

        user_id/query required (query <=1024 chars).  top_k 1-50 (default 8;
        service default 10) is PER-CHANNEL: up to 2*top_k items may come back;
        this client does not truncate.  output_mode raw/summary/facts (default
        raw here; service default summary); mode only "fast" in v0.1.0.
        agent_ids/app_ids: single -> {"field":{"eq":v}}; multiple -> an "or"
        group of eq conditions inside "and".  session_id -> eq.
        created_at_gte/lt -> ISO/datetime -> two created_at conditions.
        filters: raw documented filter object (e.g. mem_type, or groups);
        only filters -> verbatim; {"and":[...]} + args -> append; single direct
        condition + args -> wrap; "or" filters + args -> raise.  extra: extra
        top-level fields (sources, document_ids, return_raw_text, k_dense,
        k_sparse, ...); reserved keys rejected.  Parse with search_items().
        """
        uid = _require_user_id(user_id)
        query_text = _require_query(query)
        top_k_value = _require_top_k(top_k)
        if not isinstance(mode, str) or mode != "fast":
            raise MemoraXInvalidRequestError("search mode 在 MemoraX v0.1.0 中仅支持 'fast'")
        if not isinstance(output_mode, str) or output_mode not in _OUTPUT_MODES:
            raise MemoraXInvalidRequestError(f"output_mode 必须是 {sorted(_OUTPUT_MODES)} 之一")
        payload: dict[str, Any] = {"user_id": uid, "query": query_text, "mode": mode,
                                   "output_mode": output_mode, "top_k": top_k_value}
        filter_obj = _build_filters(agent_ids=agent_ids, app_ids=app_ids, session_id=session_id,
                                    created_at_gte=created_at_gte, created_at_lt=created_at_lt, filters=filters)
        if filter_obj is not None:
            payload["filters"] = filter_obj
        if extra is not None:
            payload.update(_merge_extra(extra, _SEARCH_RESERVED, "search"))
        return self._request("POST", SEARCH_PATH, payload=payload)

    # -- Read-only health probe -------------------------------------------

    def health(self, user_id: str = "whalebot-t2-healthcheck", query: str = "WhaleBot T2 health check") -> dict[str, Any]:
        """Read-only probe: one Search (top_k=1, raw), no writes.

        Consumes one retrieval call.  Returns ok, read_only, writes, http_status,
        base_url, request_id, search_status, output_mode, result_count.
        Raises MemoraXError subclasses on failure.
        """
        response = self.search(user_id, query, top_k=1, output_mode="raw", mode="fast")
        items = search_items(response)
        data = response.get("data") if isinstance(response, Mapping) else None
        return {
            "ok": True, "read_only": True, "writes": 0, "http_status": 200,
            "base_url": self._base_url, "request_id": request_id_of(response),
            "search_status": data.get("status") if isinstance(data, Mapping) else None,
            "output_mode": "raw", "result_count": len(items),
        }
