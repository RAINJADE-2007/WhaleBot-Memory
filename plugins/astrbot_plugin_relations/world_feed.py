"""世界窗口：把网上刷到的游戏/小说动态存成她自己的生活输入。"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

try:
    from .web_tools import WebError, public_url, request_json
except ImportError:
    from web_tools import WebError, public_url, request_json

KEYWORDS = ("原神", "星铁", "星穹", "1999", "诡秘", "小说", "游戏",
            "版本", "活动", "更新", "新闻", "热搜", "新书")
BAD_TITLES = ("群聊的聊天记录", "聊天记录", "转发消息", "AstrBot")
OFFICIAL_DOMAINS = ("mihoyo.com", "hoyoverse.com", "bluepoch.com")
TOPIC_GROUPS = {
    "原神": ("原神",),
    "星铁": ("星铁", "星穹", "崩坏星穹铁道", "崩坏：星穹铁道"),
    "1999": ("1999", "重返未来"),
    "诡秘": ("诡秘",),
}
TAG_RE = re.compile(r"<[^>]+>")

BOOTSTRAP_TOPICS = (
    "原神 新版本 活动 前瞻 官方 site:ys.mihoyo.com",
    "原神 卡池 角色 活动 site:ys.mihoyo.com",
    "崩坏星穹铁道 新版本 角色 活动 site:honkai-star-rail.hoyoverse.com",
    "崩坏星穹铁道 前瞻 卡池 site:honkai-star-rail.hoyoverse.com",
    "重返未来1999 新版本 活动 官方 site:re.bluepoch.com",
    "重返未来1999 箱中巡游 角色 官方 site:re.bluepoch.com",
    "诡秘之主 动画 新书 讨论",
    "诡秘之主 最新 消息",
    "热门小说 排行 新书",
    "网络文学 新书 榜",
)


def _date_ts(value) -> float:
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        try:
            return parsedate_to_datetime(text).timestamp()
        except (ValueError, TypeError, OverflowError):
            return 0.0


def canonical_url(url: str) -> str:
    """Remove fragments/tracking only; keep query values that identify a page."""
    try:
        parts = urllib.parse.urlsplit(str(url or "").strip())
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username:
            return ""
        query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
                 if not k.lower().startswith("utm_")
                 and k.lower() not in ("fbclid", "gclid")]
        return urllib.parse.urlunsplit((parts.scheme.lower(), parts.netloc.lower(),
                                       parts.path or "/", urllib.parse.urlencode(query), ""))
    except (ValueError, TypeError):
        return ""


def is_official(url: str) -> bool:
    try:
        host = urllib.parse.urlparse(str(url or "")).hostname or ""
    except Exception:
        return False
    host = host.lower()
    return any(host == d or host.endswith("." + d) for d in OFFICIAL_DOMAINS)


def is_dynamic_official_index(url: str) -> bool:
    """Only home/news indexes may be undated snapshots, never article URLs."""
    if not is_official(url):
        return False
    path = urllib.parse.urlsplit(str(url)).path.strip("/").lower()
    path = re.sub(r"^(?:[a-z]{2}(?:-[a-z]{2})?/)", "", path)
    return path in ("", "index.html", "main", "main/m", "news", "main/news", "main/m/news")


def publication_date(page: dict) -> str:
    """Read publication metadata or a date heading; event dates are not dates of publication."""
    for key in ("published", "date", "published_date", "datePublished"):
        if _date_ts(page.get(key)):
            return str(page[key])
    body = str(page.get("content") or page.get("raw_content") or "")
    # HTML/JSON metadata can be preserved by a search or extraction backend.
    patterns = (
        r'"datePublished"\s*:\s*"([^"]+)"',
        r'<meta\b[^>]*(?:property|name)=[\"\'](?:article:published_time|datePublished|pubdate)[\"\'][^>]*content=[\"\']([^\"\']+)',
        r'(?:发布时间|发布日期|发表时间|发表于|发布于)\s*[:：]?\s*(\d{4}[-./年]\d{1,2}[-./月]\d{1,2}(?:日)?(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?)',
        # A standalone date among the article heading lines is conventional.
        r'(?m)^\s*(?:\*\*|#\s*)?(\d{4}[-./年]\d{1,2}[-./月]\d{1,2}(?:日)?)(?:\*\*)?\s*$',
    )
    for pattern in patterns:
        match = re.search(pattern, body[:3000], re.I)
        if not match:
            continue
        value = match.group(1).replace("年", "-").replace("月", "-").replace("日", "")
        value = value.replace("/", "-")
        # Do not replace decimal punctuation in an ISO time zone.
        if re.match(r"^\d{4}\.\d{1,2}\.\d{1,2}$", value):
            value = value.replace(".", "-")
        value = re.sub(r"^(\d{4})-(\d{1,2})-(\d{1,2})", lambda m:
                       f"{int(m[1]):04d}-{int(m[2]):02d}-{int(m[3]):02d}", value)
        try:
            date = datetime.fromisoformat(value)
            return date.isoformat()
        except ValueError:
            continue
    return ""


def _verified_news_items(items, web, fresh_days, now, max_fetch=3):
    """Unknown/old article dates fail closed; today's fetch is not today's publication."""
    cutoff = now - max(1.0, float(fresh_days)) * 86400
    out, fetched = [], 0
    for item in items or []:
        row = dict(item)
        published = str(row.get("published") or row.get("date") or "")
        stamp = _date_ts(published)
        dynamic = is_dynamic_official_index(row.get("url", ""))
        if not stamp and not dynamic and web and hasattr(web, "fetch") and fetched < max_fetch:
            fetched += 1
            try:
                published = publication_date(web.fetch(row["url"]))
                stamp = _date_ts(published)
            except Exception:
                pass
        if stamp:
            if stamp < cutoff or stamp > now + 86400:
                continue
            row["published"] = published
        elif dynamic:
            row["published"] = ""
            row["tags"] = str(row.get("tags") or "") + " date_unverified_snapshot"
        else:
            continue
        out.append(row)
    return out


def clean_text(text: str, limit: int = 120) -> str:
    text = TAG_RE.sub(" ", str(text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def parse_rss(xml_text: str, source: str = "", limit: int = 5) -> list[dict]:
    try:
        root = ET.fromstring(str(xml_text or ""))
    except ET.ParseError:
        return []
    items = []
    nodes = root.findall(".//item") or root.findall(
        ".//{http://www.w3.org/2005/Atom}entry")
    for node in nodes[:limit]:
        def text(tag):
            found = node.find(tag)
            if found is None:
                found = node.find("{http://www.w3.org/2005/Atom}" + tag)
            if found is None and tag == "link":
                found = node.find("{http://www.w3.org/2005/Atom}link")
            return clean_text(found.text if found is not None else "")
        title = text("title")
        link = text("link")
        summary = text("description") or text("summary")
        if not title:
            continue
        items.append({"kind": "world", "title": title,
                      "summary": summary, "url": link,
                      "source": source or "rss", "tags": "rss",
                      "published": text("pubDate") or text("published") or text("updated")})
    return items


def fetch_rss(url: str, timeout: float = 10.0,
              limit: int = 5) -> list[dict]:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(2_000_000)
    return parse_rss(raw.decode("utf-8", "replace"), url, limit)


def fetch_deepseek(web, query: str, max_results: int = 3,
                   fresh_days: float = 30.0,
                   now: float | None = None) -> list[dict]:
    """Legacy name: normalize results from whichever search backend was used."""
    if not web:
        return []
    now = time.time() if now is None else float(now)
    cutoff = now - max(1.0, float(fresh_days)) * 86400
    search_query = str(query or "")
    if (getattr(web, "supports_after", False)
            and "after:" not in search_query and "before:" not in search_query):
        search_query += " after:" + datetime.fromtimestamp(
            cutoff, timezone.utc).strftime("%Y-%m-%d")
    out = []
    for item in web.search(search_query, count=max_results,
                           need_content=False) or []:
        title = clean_text(item.get("title"), 80)
        url = str(item.get("url") or "")
        if not title or not url:
            continue
        if any(bad in title for bad in BAD_TITLES):
            continue
        published = str(item.get("date") or item.get("published")
                        or item.get("published_date") or "")
        published_ts = _date_ts(published)
        if published_ts and published_ts < cutoff:
            continue
        out.append({"kind": "world", "title": title,
                    "summary": clean_text(
                        item.get("summary") or item.get("snippet"), 200),
                    "url": url, "source": str(item.get("search_provider")
                        or item.get("source") or getattr(web, "provider_name", "deepseek")),
                    "tags": ("official" if is_official(url) else "rumor")
                    + " " + str(query)[:30],
                    "published": published})
    return _verified_news_items(out, web, fresh_days, now)


class TavilySearch:
    """把 Tavily 包成和 DeepSeekWeb 一样的 search 接口。"""

    supports_after = False
    provider_name = "tavily"

    def __init__(self, api_key: str, timeout: float = 15.0, transport=None,
                 cache_ttl: float = 3600.0, max_content_chars: int = 16000):
        self.api_key = str(api_key or "").strip()
        self.timeout = max(1.0, min(30.0, float(timeout)))
        self.transport = transport
        self.cache_ttl = max(0.0, float(cache_ttl))
        self.max_content_chars = max(500, min(32000, int(max_content_chars)))
        self._fetch_cache = {}

    def search(self, query: str, count: int = 5,
               need_content: bool = False, **kwargs) -> list[dict]:
        query = " ".join(str(query or "").split())[:256]
        if not query:
            raise WebError("搜索词为空")
        payload = {"query": query, "max_results": max(1, min(20, int(count))),
                   "search_depth": "basic", "include_answer": False,
                   "include_raw_content": False, "include_published_date": True}
        data = request_json("https://api.tavily.com/search", self.api_key,
                            payload, self.timeout, self.transport)
        if not isinstance(data.get("results"), list):
            raise WebError("Tavily 搜索结果格式不对")
        out = []
        for item in data["results"]:
            if not isinstance(item, dict):
                continue
            title = clean_text(item.get("title"), 100)
            url = str(item.get("url") or "").strip()
            if not title or not url:
                continue
            out.append({"kind": "world", "title": title,
                        "summary": clean_text(item.get("content"), 800),
                        "url": url, "source": self.provider_name,
                        "date": str(item.get("published_date") or ""),
                        "tags": query[:80]})
        return out[:payload["max_results"]]

    def fetch(self, url: str) -> dict:
        url = public_url(url)
        now = time.time()
        cached = self._fetch_cache.get(url)
        if cached and cached[0] > now:
            return dict(cached[1])
        payload = {"urls": [url], "extract_depth": "basic", "format": "markdown",
                   "include_images": False, "timeout": min(10.0, self.timeout)}
        data = request_json("https://api.tavily.com/extract", self.api_key,
                            payload, self.timeout, self.transport)
        rows = data.get("results") or []
        # Extract may return HTTP 200 with failed_results and no usable body.
        item = next((r for r in rows if isinstance(r, dict)
                     and str(r.get("url") or "").rstrip("/") == url.rstrip("/")), None)
        if not item or not str(item.get("raw_content") or "").strip():
            raise WebError("Tavily 未能提取该页面正文")
        page = {"title": clean_text(item.get("title"), 200), "url": url,
                "content": str(item["raw_content"])[:self.max_content_chars],
                "source": self.provider_name, "fetch_provider": self.provider_name}
        self._fetch_cache = {k: v for k, v in self._fetch_cache.items() if v[0] > now}
        if len(self._fetch_cache) >= 64:
            self._fetch_cache.pop(next(iter(self._fetch_cache)))
        self._fetch_cache[url] = (now + self.cache_ttl, page)
        return dict(page)


def fetch_tavily(api_key: str, query: str, max_results: int = 3,
                 timeout: float = 15.0) -> list[dict]:
    if not api_key:
        return []
    return TavilySearch(api_key, timeout=timeout).search(query, count=max_results)


class WorldStore:
    def __init__(self, db_path):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(self.path), timeout=10)
        try:
            con.execute(
                "CREATE TABLE IF NOT EXISTS world_items("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, title TEXT, "
                "summary TEXT, url TEXT UNIQUE, source TEXT, tags TEXT, "
                "fetched REAL, expires REAL, published TEXT, "
                "seen INTEGER DEFAULT 0)")
            cols = [row[1] for row in con.execute(
                "PRAGMA table_info(world_items)")]
            if "published" not in cols:
                con.execute("ALTER TABLE world_items ADD COLUMN published TEXT")
            con.commit()
        finally:
            con.close()

    def add(self, items: list[dict], ttl_hours: float = 72.0) -> int:
        """Compatibility: return successful writes, including refreshed URLs."""
        return self.add_report(items, ttl_hours)["written"]

    def add_report(self, items: list[dict], ttl_hours: float = 72.0) -> dict:
        now = time.time()
        counts = {"added": 0, "updated": 0, "written": 0, "write_failed": 0}
        con = sqlite3.connect(str(self.path), timeout=10)
        try:
            con.execute("BEGIN IMMEDIATE")
            for item in items or []:
                if not isinstance(item, dict):
                    counts["write_failed"] += 1
                    continue
                url = canonical_url(item.get("url"))
                if not url:
                    counts["write_failed"] += 1
                    continue
                try:
                    exists = con.execute("SELECT 1 FROM world_items WHERE url=?", (url,)).fetchone()
                    con.execute(
                        "INSERT INTO world_items(kind,title,summary,url,source,"
                        "tags,fetched,expires,published,seen) "
                        "VALUES(?,?,?,?,?,?,?,?,?,0) "
                        "ON CONFLICT(url) DO UPDATE SET title=excluded.title, "
                        "summary=excluded.summary, fetched=excluded.fetched, "
                        "expires=excluded.expires, published=excluded.published, "
                        "source=excluded.source, tags=excluded.tags, kind=excluded.kind",
                        (str(item.get("kind") or "world"),
                         clean_text(item.get("title"), 100),
                         clean_text(item.get("summary"), 200), url,
                         str(item.get("source") or ""),
                         str(item.get("tags") or ""), now,
                         now + max(1.0, ttl_hours) * 3600,
                         str(item.get("published") or "")[:40]))
                    counts["updated" if exists else "added"] += 1
                    counts["written"] += 1
                except sqlite3.Error:
                    counts["write_failed"] += 1
                    continue
            con.commit()
            return counts
        finally:
            con.close()

    def recent(self, limit: int = 20, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else float(now)
        con = sqlite3.connect(str(self.path), timeout=10)
        con.row_factory = sqlite3.Row
        try:
            rows = con.execute(
                "SELECT title,summary,url,source,tags,fetched,published "
                "FROM world_items WHERE expires > ?",
                (now,)).fetchall()
            # SQLite orders ISO/RFC strings and numeric fetched timestamps by
            # storage class, not chronology. Parse all dates to a numeric key.
            usable = [dict(r) for r in rows if _date_ts(r["published"])
                      or ("date_unverified_snapshot" in str(r["tags"])
                          and is_dynamic_official_index(r["url"]))]
            usable.sort(key=lambda row: (_date_ts(row["published"]) or row["fetched"],
                                         row["fetched"]), reverse=True)
            return usable[:max(0, int(limit))]
        finally:
            con.close()

    def prune(self, now: float | None = None) -> int:
        now = time.time() if now is None else float(now)
        con = sqlite3.connect(str(self.path), timeout=10)
        try:
            cur = con.execute("DELETE FROM world_items WHERE expires <= ?", (now,))
            con.commit()
            return int(cur.rowcount)
        finally:
            con.close()


def _run_report(store, queries, rss_urls, web, api_key, ttl_hours,
                fresh_days, now, count):
    started = time.monotonic()
    now = time.time() if now is None else float(now)
    report = {"searched": 0, "rss_attempted": 0, "succeeded": 0,
              "failed": 0, "empty": 0, "added": 0, "updated": 0,
              "written": 0, "write_failed": 0, "errors": []}

    def accept(items):
        if not items:
            report["empty"] += 1
            return
        result = store.add_report(items, ttl_hours)
        for key in ("added", "updated", "written", "write_failed"):
            report[key] += result[key]

    def fail(stage, exc):
        report["failed"] += 1
        # Do not preserve arbitrary exception bodies, URLs, keys, or page text.
        status = getattr(exc, "status", None)
        report["errors"].append({"stage": stage,
                                 "error": f"HTTP {status}" if status else type(exc).__name__})

    for url in rss_urls or []:
        report["rss_attempted"] += 1
        try:
            accept(_verified_news_items(fetch_rss(url), web, fresh_days, now))
            report["succeeded"] += 1
        except Exception as exc:
            fail("rss", exc)
    for query in queries or []:
        report["searched"] += 1
        try:
            if web:
                items = fetch_deepseek(web, query, max_results=count,
                                       fresh_days=fresh_days, now=now)
            elif api_key:
                items = fetch_deepseek(TavilySearch(api_key), query,
                                       max_results=count, fresh_days=fresh_days, now=now)
            else:
                raise WebError("没有可用搜索客户端")
            accept(items)
            report["succeeded"] += 1
        except Exception as exc:
            fail("search", exc)
    total = report["searched"] + report["rss_attempted"]
    if total == 0:
        report["status"] = "no_sources"
    elif report["failed"] == total:
        report["status"] = "failed"
    elif report["failed"] or report["write_failed"]:
        report["status"] = "partial"
    elif not report["written"]:
        report["status"] = "no_results"
    else:
        report["status"] = "success"
    report["errors"] = report["errors"][:20]
    report["elapsed_seconds"] = round(time.monotonic() - started, 3)
    return report


def refresh_report(store: WorldStore, queries=None, rss_urls=None,
                   web=None, api_key: str = "", ttl_hours: float = 72.0,
                   fresh_days: float = 30.0, now: float | None = None) -> dict:
    """Per-run counts distinguish HTTP failure, zero matches, inserts and updates."""
    return _run_report(store, queries, rss_urls, web, api_key, ttl_hours,
                       fresh_days, now, 3)


def refresh(store: WorldStore, queries=None, rss_urls=None,
            web=None, api_key: str = "", ttl_hours: float = 72.0,
            fresh_days: float = 30.0, now: float | None = None) -> int:
    return refresh_report(store, queries, rss_urls, web, api_key, ttl_hours,
                          fresh_days, now)["written"]


def bootstrap_report(web, store: WorldStore, topics=None,
                     fresh_days: float = 30.0, count: int = 5,
                     now: float | None = None) -> dict:
    """Search topic snapshots without concealing partial or total failures."""
    report = _run_report(store, BOOTSTRAP_TOPICS if topics is None else topics,
                          [], web, "", 72.0, fresh_days, now,
                          max(1, min(20, int(count))))
    report["pruned"] = store.prune(now=now)
    return report


def bootstrap(web, store: WorldStore, topics=None,
              fresh_days: float = 30.0, count: int = 5,
              now: float | None = None) -> int:
    """Compatibility: return successful writes, including refreshed snapshots."""
    return bootstrap_report(web, store, topics, fresh_days, count, now)["written"]


def brief(store: WorldStore, limit: int = 8,
          now: float | None = None,
          max_published_days: float = 30.0) -> str:
    """给她看的“现在大概什么情况”：去重后的最近标题。"""
    now = time.time() if now is None else float(now)
    lines = []
    seen = set()
    for row in store.recent(60, now):
        title = str(row.get("title") or "").strip()
        if not title:
            continue
        published_ts = _date_ts(row.get("published"))
        if (published_ts
                and now - published_ts > max_published_days * 86400):
            continue
        key = title[:40]
        if key in seen:
            continue
        seen.add(key)
        lines.append(title[:100] + ("（抓取快照，发布日期未核验）"
                     if "date_unverified_snapshot" in str(row.get("tags")) else ""))
        if len(lines) >= max(1, int(limit)):
            break
    return "；".join(lines)


def pick_for_query(store: WorldStore, query: str,
                   now: float | None = None,
                   max_age_hours: float = 36.0,
                   max_published_days: float = 30.0) -> dict | None:
    query = str(query or "")
    if not query or not any(k in query for k in KEYWORDS):
        return None
    now = time.time() if now is None else float(now)
    rows = store.recent(20, now)
    groups = [aliases for aliases in TOPIC_GROUPS.values()
              if any(a in query for a in aliases)]
    if not rows:
        return None
    terms = [k for k in KEYWORDS if k in query]
    boost = [k for k in ("新版本", "版本", "活动", "更新", "上线",
                         "开启", "前瞻", "卡池")
             if k in query]
    boost.extend(re.findall(r"(?<!\d)\d+\.\d+(?!\d)", query))
    scored = []
    for row in rows:
        title = str(row.get("title") or "")
        if any(bad in title for bad in BAD_TITLES):
            continue
        try:
            if now - float(row.get("fetched") or 0) > max_age_hours * 3600:
                continue
        except Exception:
            pass
        published_ts = _date_ts(row.get("published"))
        if (published_ts
                and now - published_ts > max_published_days * 86400):
            continue
        text = (title + " " + str(row.get("summary") or "") + " "
                + str(row.get("tags") or ""))
        if groups and not any(any(a in text for a in aliases)
                              for aliases in groups):
            continue
        score = sum(1 for t in terms if t in text)
        if not score:
            continue
        score += sum(1 for t in boost if t in text)
        if "官方网站" in title and not any(
                t in title for t in ("版本", "活动", "更新", "开启")):
            score -= 1
        if score:
            scored.append((score, row))
    if not scored:
        return None
    scored.sort(key=lambda x: x[0], reverse=True)
    return scored[0][1]


def render(item: dict) -> str:
    if not item:
        return ""
    title = clean_text(item.get("title"), 80)
    summary = clean_text(item.get("summary"), 60)
    text = f"{title}；{summary}" if summary else title
    if "date_unverified_snapshot" in str(item.get("tags")):
        text += "（抓取快照，发布日期未核验，不能仅据此认定当前状态）"
    elif item.get("published"):
        text += "（资料发布日期：" + clean_text(item["published"], 40) + "）"
    return text
