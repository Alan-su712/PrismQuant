"""Superforecaster 自主侦探 Agent 专用免费零密钥多源搜证工具箱（严格只读白名单 + XXE/防注入净化）。

包含 5 件受控搜证工具（全部经过本机 200 OK 实测且免 API Key）：
1. google_news     : 全球主流财经/宏观新闻实时 RSS
2. bing_news       : 独立第二路新闻 RSS（交叉验真防单一信源偏差）
3. wikipedia       : 权威机构制度、事件背景与历史基准率检索
4. tech_sentiment  : Hacker News 科技/AI/加密圈一手讨论与情绪温度
5. past_mistakes   : 本机 EpisodicReflectionMemory 因果历史错题本检索
以及 Polymarket 慢速现实事件精选雷达（严格过滤 5m/15m 加密猜涨跌与体育滚球）。
"""

from __future__ import annotations

import email.utils
import html
import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.llm.news import MAX_RSS_BYTES, build_topic_query, fetch_topic_news, is_option_spam
from quant_system.prism_mind.memory import EpisodicReflectionMemory

ALLOWED_AGENT_TOOLS: frozenset[str] = frozenset({
    "google_news",
    "bing_news",
    "wikipedia",
    "tech_sentiment",
    "past_mistakes",
})

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_SPORTS_OR_NOISE_PATTERNS = (
    re.compile(r"\bup or down\b", re.IGNORECASE),
    re.compile(r"\b(?:5|15)\s*min", re.IGNORECASE),
    re.compile(r"\bvs\.?\b", re.IGNORECASE),
    re.compile(r"\b(?:nba|nfl|nhl|mlb|ufc|atp|wta|ncaa|fifa|premier league|champions league|la liga|serie a|bundesliga)\b", re.IGNORECASE),
    re.compile(r"\b(?:counter-strike|valorant|dota|league of legends|bo3|bo5|pgl major|esports|o/u|over/under|spread:|moneyline|win the match|map \d)\b", re.IGNORECASE),
)

_HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) PrismQuant-Superforecaster/0.10",
    "Accept": "application/json, application/xml, text/xml, */*",
}


def _default_fetch_bytes(url: str, timeout: float = 8.0, *, max_bytes: int = MAX_RSS_BYTES) -> bytes:
    from quant_system.venues.base import open_url_live

    req = urllib.request.Request(url, headers=_HTTP_HEADERS)
    with open_url_live(req, timeout=timeout) as resp:
        return resp.read(max_bytes)


def _clean_text(raw: Any, max_len: int = 200) -> str:
    txt = html.unescape(str(raw or ""))
    txt = _HTML_TAG_RE.sub(" ", txt)
    txt = " ".join(txt.split())
    return txt[:max_len]


def tool_search_google_news(
    query: str,
    *,
    days: int = 5,
    max_items: int = 4,
    timeout: float = 8.0,
    fetcher: Callable[[str, float], bytes] | None = None,
) -> list[dict[str, Any]]:
    """工具 1：Google News RSS 全球主流新闻最新进展。"""
    hours = max(24, min(336, int(days) * 24))
    items = fetch_topic_news(query, max_items=max_items, hours=hours, timeout=timeout, fetcher=fetcher)
    out: list[dict[str, Any]] = []
    for it in items:
        title = _clean_text(it.get("title"), 180)
        if title:
            out.append({
                "source": "TOOL_GOOGLE_NEWS",
                "timestamp_utc": str(it.get("published_at") or datetime.now(timezone.utc).isoformat(timespec="seconds")),
                "summary": title,
                "metrics": {"query": str(query)[:80]},
            })
    return out


def tool_search_bing_news(
    query: str,
    *,
    max_items: int = 4,
    timeout: float = 8.0,
    fetcher: Callable[[str, float], bytes] | None = None,
) -> list[dict[str, Any]]:
    """工具 2：Bing News RSS 独立第二路新闻交叉验真（含 512KB 上限与 XXE 防护）。"""
    q_clean = build_topic_query(query, days=5).replace(" when:5d", "").strip()
    if not q_clean:
        return []
    url = "https://www.bing.com/news/search?" + urllib.parse.urlencode({"q": q_clean, "format": "rss"})
    fetch = fetcher or _default_fetch_bytes
    try:
        raw = fetch(url, timeout)
    except Exception:  # noqa: BLE001
        return []

    raw_bytes = raw.encode("utf-8", errors="replace") if isinstance(raw, str) else bytes(raw)
    if len(raw_bytes) > MAX_RSS_BYTES:
        return []
    up = raw_bytes.upper()
    if b"<!DOCTYPE" in up or b"<!ENTITY" in up:
        return []
    try:
        root = ET.fromstring(raw_bytes)
    except ET.ParseError:
        return []

    out: list[dict[str, Any]] = []
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for item in root.findall(".//item"):
        title = _clean_text(item.findtext("title"), 160)
        desc = _clean_text(item.findtext("description"), 120)
        pub_raw = str(item.findtext("pubDate") or "").strip()
        if not title or is_option_spam(title):
            continue
        pub_iso = now_iso
        if pub_raw:
            try:
                parsed = email.utils.parsedate_to_datetime(pub_raw)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                pub_iso = parsed.astimezone(timezone.utc).isoformat(timespec="seconds")
            except (TypeError, ValueError):
                pub_iso = now_iso
        summary = f"{title} — {desc}"[:220] if desc and desc.lower() not in title.lower() else title
        out.append({
            "source": "TOOL_BING_NEWS",
            "timestamp_utc": pub_iso,
            "summary": summary,
            "metrics": {"query": q_clean[:80]},
        })
        if len(out) >= max(1, int(max_items)):
            break
    return out


def tool_search_wikipedia(
    query: str,
    *,
    max_items: int = 2,
    timeout: float = 8.0,
    fetcher: Callable[[str, float], bytes] | None = None,
) -> list[dict[str, Any]]:
    """工具 3：Wikipedia 权威背景与历史机制查询（用于构建 Outside View 基准率）。"""
    q_clean = build_topic_query(query, days=3).replace(" when:3d", "").strip()
    if not q_clean:
        return []
    url = "https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode({
        "action": "query",
        "list": "search",
        "srsearch": q_clean,
        "format": "json",
        "srlimit": max(1, min(4, int(max_items))),
    })
    fetch = fetcher or _default_fetch_bytes
    try:
        raw = fetch(url, timeout)
        doc = json.loads(raw.decode("utf-8", errors="ignore") if isinstance(raw, (bytes, bytearray)) else str(raw))
    except Exception:  # noqa: BLE001
        return []

    hits = ((doc.get("query") or {}).get("search")) or []
    out: list[dict[str, Any]] = []
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for h in hits[: max(1, int(max_items))]:
        if not isinstance(h, dict):
            continue
        title = _clean_text(h.get("title"), 80)
        snip = _clean_text(h.get("snippet"), 180)
        ts = str(h.get("timestamp") or now_iso)
        if title and snip:
            out.append({
                "source": "TOOL_WIKIPEDIA",
                "timestamp_utc": ts,
                "summary": f"[{title}] {snip}"[:220],
                "metrics": {"query": q_clean[:80]},
            })
    return out


def tool_search_tech_sentiment(
    query: str,
    *,
    max_items: int = 4,
    timeout: float = 8.0,
    fetcher: Callable[[str, float], bytes] | None = None,
) -> list[dict[str, Any]]:
    """工具 4：Hacker News Algolia 一手科技/AI/加密圈热议与情绪温度检索。"""
    q_clean = build_topic_query(query, days=5).replace(" when:5d", "").strip()
    if not q_clean:
        return []
    url = "https://hn.algolia.com/api/v1/search?" + urllib.parse.urlencode({
        "query": q_clean,
        "tags": "story",
        "hitsPerPage": max(1, min(6, int(max_items))),
    })
    fetch = fetcher or _default_fetch_bytes
    try:
        raw = fetch(url, timeout)
        doc = json.loads(raw.decode("utf-8", errors="ignore") if isinstance(raw, (bytes, bytearray)) else str(raw))
    except Exception:  # noqa: BLE001
        return []

    out: list[dict[str, Any]] = []
    for h in (doc.get("hits") or [])[: max(1, int(max_items))]:
        if not isinstance(h, dict):
            continue
        title = _clean_text(h.get("title"), 150)
        pts = int(h.get("points") or 0)
        cmts = int(h.get("num_comments") or 0)
        created = str(h.get("created_at") or datetime.now(timezone.utc).isoformat(timespec="seconds"))
        if title:
            out.append({
                "source": "TOOL_TECH_SENTIMENT",
                "timestamp_utc": created,
                "summary": f"{title} (HN热度: {pts}赞/{cmts}评)",
                "metrics": {"points": pts, "comments": cmts, "query": q_clean[:80]},
            })
    return out


def tool_query_past_mistakes(
    query: str,
    *,
    domain: str = "prediction",
    as_of_utc: str | None = None,
    memory_path: Path | None = None,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """工具 5：检索本机 EpisodicReflectionMemory 因果错题本，避免重复掉入同一认知陷阱。"""
    mem = EpisodicReflectionMemory(path=memory_path)
    recs = mem.query(query, domain=domain, as_of_utc=as_of_utc, limit=limit)
    out: list[dict[str, Any]] = []
    for m in recs:
        out.append({
            "source": "TOOL_PAST_MISTAKES",
            "timestamp_utc": m.available_utc,
            "summary": f"历史相似错题/案例「{m.subject[:48]}」结果={'YES' if m.outcome_yes else 'NO'}：{m.lesson}",
            "metrics": {"model_brier": m.model_brier, "market_brier": m.market_brier},
        })
    return out


def dispatch_agent_tool(
    tool_name: str,
    query: str,
    *,
    domain: str = "prediction",
    as_of_utc: str | None = None,
    memory_path: Path | None = None,
    fetcher: Callable[[str, float], bytes] | None = None,
) -> list[dict[str, Any]]:
    """安全白名单工具分发器（严禁执行白名单之外的任意调用）。"""
    name = str(tool_name or "").strip().lower()
    if name not in ALLOWED_AGENT_TOOLS:
        return []
    if name == "google_news":
        return tool_search_google_news(query, days=5, max_items=4, fetcher=fetcher)
    if name == "bing_news":
        return tool_search_bing_news(query, max_items=4, fetcher=fetcher)
    if name == "wikipedia":
        return tool_search_wikipedia(query, max_items=2, fetcher=fetcher)
    if name == "tech_sentiment":
        return tool_search_tech_sentiment(query, max_items=4, fetcher=fetcher)
    if name == "past_mistakes":
        return tool_query_past_mistakes(query, domain=domain, as_of_utc=as_of_utc, memory_path=memory_path, limit=3)
    return []


def _parse_iso_dt(raw: str | None) -> datetime | None:
    s = str(raw or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _is_sports_or_short_noise(question: str) -> bool:
    return any(p.search(question) for p in _SPORTS_OR_NOISE_PATTERNS)


def tool_fetch_polymarket_slow_events(
    *,
    limit: int = 8,
    min_liquidity_usd: float = 5000.0,
    min_days: float = 1.0,
    max_days: float = 180.0,
    timeout: float = 10.0,
    fetcher: Callable[[str, float], bytes] | None = None,
    now_utc: datetime | None = None,
) -> list[dict[str, Any]]:
    """从 Polymarket Gamma 精选适合 Superforecaster 现实逻辑推理的慢速高流量事件（严禁 5m/15m 赌博与体育/电竞盘）。"""
    url = "https://gamma-api.polymarket.com/markets?" + urllib.parse.urlencode({
        "active": "true",
        "closed": "false",
        "limit": "100",
        "order": "volume24hr",
        "ascending": "false",
    })
    try:
        raw = fetcher(url, timeout) if fetcher is not None else _default_fetch_bytes(url, timeout, max_bytes=4_194_304)
        rows = json.loads(raw.decode("utf-8", errors="ignore") if isinstance(raw, (bytes, bytearray)) else str(raw))
    except Exception:  # noqa: BLE001
        return []

    if not isinstance(rows, list):
        return []

    ref = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    picked: list[dict[str, Any]] = []
    seen_q: set[str] = set()

    for m in rows:
        if not isinstance(m, dict):
            continue
        q = _clean_text(m.get("question"), 180)
        if not q or q.lower() in seen_q or _is_sports_or_short_noise(q):
            continue
        liq = float(m.get("liquidityNum") or m.get("liquidity") or 0.0)
        vol24 = float(m.get("volume24hr") or m.get("volume24hrClob") or 0.0)
        if liq < float(min_liquidity_usd):
            continue

        end_dt = _parse_iso_dt(m.get("endDate") or m.get("endDateIso"))
        if end_dt is None:
            continue
        days_left = (end_dt - ref).total_seconds() / 86400.0
        if days_left < float(min_days) or days_left > float(max_days):
            continue

        # 解析 YES 隐含概率
        yes_prob: float | None = None
        op_raw = m.get("outcomePrices")
        try:
            op_list = json.loads(op_raw) if isinstance(op_raw, str) else op_raw
            if isinstance(op_list, list) and op_list:
                yes_prob = float(op_list[0])
        except (TypeError, ValueError, json.JSONDecodeError):
            yes_prob = None
        if yes_prob is None or not (0.05 <= yes_prob <= 0.95):
            continue

        seen_q.add(q.lower())
        picked.append({
            "market_id": str(m.get("id") or m.get("conditionId") or ""),
            "slug": str(m.get("slug") or ""),
            "question": q,
            "description": _clean_text(m.get("description"), 420),
            "resolution_source": _clean_text(m.get("resolutionSource"), 120),
            "market_prob_yes": round(yes_prob, 4),
            "liquidity_usd": round(liq, 2),
            "volume_24h_usd": round(vol24, 2),
            "end_date": end_dt.strftime("%Y-%m-%d"),
            "days_to_expiry": round(days_left, 1),
        })
        if len(picked) >= max(1, int(limit)):
            break
    return picked
