"""DeepSeek Search / Fetch 客户端：搜索、抓正文、缓存、轻量限流。"""
from __future__ import annotations

import json
import ipaddress
import time
import urllib.error
import urllib.parse
import urllib.request


class WebError(Exception):
    """A safe diagnostic; never include credentials or raw upstream bodies."""

    def __init__(self, message: str, status: int | None = None,
                 retryable: bool | None = None):
        super().__init__(message)
        self.status = status
        self.retryable = (status in (408, 425, 429, 500, 502, 503, 504)
                          if retryable is None else bool(retryable))


def public_url(url: str) -> str:
    """Reject credential-bearing and obvious local targets before extraction."""
    url = str(url or "").strip()
    try:
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").rstrip(".").lower()
        if (parsed.scheme not in ("http", "https") or not host
                or parsed.username is not None or parsed.password is not None
                or any(ch.isspace() or ord(ch) < 32 for ch in url)
                or host in ("localhost", "localhost.localdomain")
                or host.endswith((".localhost", ".local", ".internal"))):
            raise ValueError
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None and not address.is_global:
            raise ValueError
        if parsed.port is not None and parsed.port not in (80, 443):
            raise ValueError
    except (ValueError, TypeError):
        raise WebError("只支持不含凭据的公开 http/https URL") from None
    return url[:8192]


def request_json(url: str, api_key: str, payload: dict, timeout: float,
                 transport=None) -> dict:
    """Bounded JSON POST with transport injection for offline verification."""
    if not api_key:
        raise WebError("缺少搜索服务 API Key")
    if not str(api_key).isascii():
        raise WebError("API Key 含非 ASCII 字符")
    headers = {"Authorization": f"Bearer {api_key}",
               "Content-Type": "application/json"}
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    try:
        if transport:
            status, text = transport(url, headers, body, timeout)
        else:
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = int(resp.status)
                raw = resp.read(2_000_001)
            if len(raw) > 2_000_000:
                raise WebError("搜索服务返回超过大小限制")
            text = raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raise WebError(f"搜索服务 HTTP {exc.code}", status=int(exc.code)) from None
    except (TimeoutError, OSError, urllib.error.URLError):
        raise WebError("搜索服务连接失败或超时", retryable=True) from None
    if not 200 <= int(status) < 300:
        raise WebError(f"搜索服务 HTTP {int(status)}", status=int(status))
    if len(str(text)) > 2_000_000:
        raise WebError("搜索服务返回超过大小限制")
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        raise WebError("搜索服务返回不是 JSON") from None
    if not isinstance(data, dict):
        raise WebError("搜索服务返回格式不对")
    return data


class FallbackWeb:
    """Retry a temporary failure once, then use an explicitly supplied backend.

    A fallback is never constructed or assumed to work by this wrapper. Callers
    may omit it when the secondary provider's capabilities are unverified.
    """

    def __init__(self, primary, fallback=None, retries: int = 1):
        self.primary = primary
        self.fallback = fallback
        self.retries = max(0, min(1, int(retries)))
        self.provider_name = getattr(primary, "provider_name", "unknown")
        self.supports_after = bool(getattr(primary, "supports_after", False))

    def _call(self, method, *args, **kwargs):
        for backend in (self.primary, self.fallback):
            if backend is None or not callable(getattr(backend, method, None)):
                continue
            for attempt in range(self.retries + 1):
                try:
                    value = getattr(backend, method)(*args, **kwargs)
                    provider = str(getattr(backend, "provider_name", "unknown"))
                    if method == "search":
                        if not isinstance(value, list):
                            raise WebError("搜索服务结果格式不对")
                        return [dict(item, source=provider,
                                     search_provider=provider)
                                for item in value if isinstance(item, dict)]
                    if not isinstance(value, dict) or not value.get("content"):
                        raise WebError("正文提取为空")
                    return dict(value, source=provider, fetch_provider=provider)
                except Exception as exc:
                    retryable = (bool(getattr(exc, "retryable", False))
                                 or isinstance(exc, (TimeoutError, ConnectionError)))
                    if not retryable or attempt >= self.retries:
                        break
        raise WebError(f"{method} 的可用搜索服务均失败")

    def search(self, query: str, count: int = 5, need_content: bool = False,
               **kwargs) -> list[dict]:
        return self._call("search", query, count=count,
                          need_content=need_content, **kwargs)

    def fetch(self, url: str) -> dict:
        return self._call("fetch", public_url(url))


def _clean_query(query: str) -> str:
    query = " ".join(str(query or "").split())
    if not query:
        raise WebError("query 为空")
    return query[:128]


def format_results(results: list[dict], max_chars: int = 600) -> str:
    lines = []
    for item in results or []:
        title = str(item.get("title") or "").strip()
        summary = str(item.get("summary") or item.get("snippet") or "").strip()
        url = str(item.get("url") or "").strip()
        date = str(item.get("date") or "")[:10]
        if not title and not summary:
            continue
        line = f"- {title}"
        if date:
            line += f"（{date}）"
        if summary:
            line += f"：{summary}"
        if url:
            line += f" {url}"
        lines.append(line[:max_chars])
    return "\n".join(lines)


class DeepSeekWeb:
    supports_after = True
    provider_name = "deepseek"

    def __init__(self, api_key: str, base_url: str = "https://api.deepseek.com",
                 timeout: float = 20.0, transport=None,
                 cache_ttl: float = 3600.0):
        self.api_key = str(api_key or "").strip()
        self.base_url = str(base_url or "https://api.deepseek.com").rstrip("/")
        self.timeout = float(timeout)
        self.transport = transport
        self.cache_ttl = float(cache_ttl)
        self._cache = {}

    def _post(self, path: str, payload: dict) -> dict:
        if not self.api_key:
            raise WebError("缺少 DeepSeek API Key")
        if any(ord(ch) > 127 for ch in self.api_key):
            raise WebError("DeepSeek API Key 含中文/非 ASCII 字符，可能填了占位符")
        cache_key = (path, json.dumps(payload, ensure_ascii=False, sort_keys=True))
        hit = self._cache.get(cache_key)
        if hit and hit[0] > time.time():
            return hit[1]
        url = self.base_url + path
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        status, text = self._send(url, headers, body)
        if status != 200:
            raise WebError(f"DeepSeek HTTP {status}", status=int(status))
        try:
            data = json.loads(text)
        except Exception as exc:
            raise WebError("返回不是 JSON") from None
        if not isinstance(data, dict):
            raise WebError("返回格式不对")
        self._cache[cache_key] = (time.time() + self.cache_ttl, data)
        return data

    def _send(self, url: str, headers: dict, body: bytes):
        if self.transport:
            return self.transport(url, headers, body, self.timeout)
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return int(resp.status), resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return int(exc.code), exc.read().decode("utf-8", "replace")
        except Exception as exc:
            raise WebError("DeepSeek 请求失败或超时", retryable=True) from None

    def search(self, query: str, count: int = 5,
               need_content: bool = False, ori_question: str = "",
               min_authority: int = 0, min_score: float = 0.0) -> list[dict]:
        query = _clean_query(query)
        count = max(1, min(50, int(count)))
        payload = {"query": query, "count": count,
                   "need_content": bool(need_content)}
        if ori_question:
            payload["ori_question"] = str(ori_question)[:128]
        data = self._post("/v1/tools/search", payload)
        results = data.get("results") or []
        if not isinstance(results, list):
            return []
        filtered = []
        for item in results:
            if not isinstance(item, dict):
                continue
            authority = item.get("authority")
            score = item.get("rerank_score")
            if authority is not None and int(authority) >= 0 and int(authority) < min_authority:
                continue
            if score is not None and float(score) < float(min_score):
                continue
            filtered.append(item)
        return (filtered or results)[:count]

    def fetch(self, url: str) -> dict:
        url = public_url(url)
        data = self._post("/v1/tools/fetch", {"url": url})
        return {"title": str(data.get("title") or ""),
                "url": url, "source": self.provider_name,
                "content": str(data.get("content") or "")[:16000]}
