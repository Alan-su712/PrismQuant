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
    "tradfi_macro_pulse",
    "crypto_crowd_pulse",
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
    if name == "tradfi_macro_pulse":
        return tool_fetch_tradfi_macro_pulse(query or "SPY", fetcher=fetcher)
    if name == "crypto_crowd_pulse":
        return tool_fetch_crypto_crowd_pulse(query or "BTCUSDT", fetcher=fetcher)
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


def _sanitize_market_symbol(raw: str, *, default: str, is_crypto: bool = False) -> str:
    clean = re.sub(r"[^A-Za-z0-9._^-]", "", str(raw or "").strip().upper())[:16]
    if not clean:
        clean = default
    if is_crypto and not clean.endswith(("USDT", "USDC", "USD", "BUSD")):
        clean = f"{clean}USDT"
    return clean


def _extract_yahoo_closes(raw_bytes: bytes) -> list[float]:
    try:
        payload = json.loads(raw_bytes.decode("utf-8", errors="ignore"))
        result = ((payload or {}).get("chart") or {}).get("result") or []
        if not result:
            return []
        quotes = ((result[0].get("indicators") or {}).get("quote") or [{}])[0]
        raw_closes = quotes.get("close") or []
        out = [float(x) for x in raw_closes if x is not None and float(x) > 0.0]
        return out
    except Exception:  # noqa: BLE001
        return []


def _compute_price_stats(closes: list[float], *, periods_per_year: float = 252.0) -> dict[str, Any]:
    if not closes:
        return {}
    import math

    n = len(closes)
    last_px = float(closes[-1])
    w5 = min(5, n - 1)
    w20 = min(20, n - 1)
    w60 = min(60, n - 1)
    ret_5d = ((last_px / closes[-1 - w5]) - 1.0) * 100.0 if w5 > 0 else 0.0
    ret_20d = ((last_px / closes[-1 - w20]) - 1.0) * 100.0 if w20 > 0 else 0.0
    ret_60d = ((last_px / closes[-1 - w60]) - 1.0) * 100.0 if w60 > 0 else 0.0
    peak_60 = max(closes[-w60 - 1 :]) if w60 > 0 else last_px
    dd_60 = ((last_px / peak_60) - 1.0) * 100.0 if peak_60 > 0 else 0.0

    ann_vol = 0.0
    if w20 >= 2:
        rets = [(closes[i] / closes[i - 1]) - 1.0 for i in range(n - w20, n)]
        mu = sum(rets) / len(rets)
        var = sum((r - mu) ** 2 for r in rets) / max(1, len(rets) - 1)
        ann_vol = math.sqrt(max(0.0, var)) * math.sqrt(periods_per_year) * 100.0

    return {
        "last_close": round(last_px, 4),
        "ret_5d_pct": round(ret_5d, 2),
        "ret_20d_pct": round(ret_20d, 2),
        "ret_60d_pct": round(ret_60d, 2),
        "ann_vol_20d_pct": round(ann_vol, 2),
        "drawdown_60d_pct": round(dd_60, 2),
        "bars_used": n,
    }


def fetch_tradfi_macro_snapshot(
    symbol: str = "SPY",
    *,
    timeout: float = 8.0,
    fetcher: Callable[[str, float], bytes] | None = None,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    """拉取美股宏观恐慌与跨资产客观快照（^VIX / ^VIX3M / ^TNX + 本地 12 资产日线缓存）。"""
    sym = _sanitize_market_symbol(symbol, default="SPY", is_crypto=False)
    fetch_fn = fetcher or _default_fetch_bytes
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # 1) 宏观恐慌/利率指标（Yahoo Finance 零密钥）
    macro_quotes: dict[str, list[float]] = {}
    for key, ysym in (("vix", "%5EVIX"), ("vix3m", "%5EVIX3M"), ("tnx", "%5ETNX")):
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ysym}?range=1mo&interval=1d"
        try:
            raw = fetch_fn(url, timeout)
            vals = _extract_yahoo_closes(raw)
            if vals:
                macro_quotes[key] = vals
        except Exception:  # noqa: BLE001
            continue

    vix_vals = macro_quotes.get("vix") or []
    vix3m_vals = macro_quotes.get("vix3m") or []
    tnx_vals = macro_quotes.get("tnx") or []

    vix_level = round(vix_vals[-1], 2) if vix_vals else None
    vix_5d_chg = round(vix_vals[-1] - vix_vals[-min(6, len(vix_vals))], 2) if len(vix_vals) >= 2 else None
    vix3m_level = round(vix3m_vals[-1], 2) if vix3m_vals else None
    vix_term_ratio = round(vix_level / vix3m_level, 3) if (vix_level and vix3m_level and vix3m_level > 0) else None
    tnx_yield_pct = round(tnx_vals[-1], 3) if tnx_vals else None
    tnx_5d_bps = round((tnx_vals[-1] - tnx_vals[-min(6, len(tnx_vals))]) * 100.0, 1) if len(tnx_vals) >= 2 else None

    # 2) 目标标的日线（优先本地缓存，未命中则在线查 Yahoo 3mo）
    from quant_system.industrial.cross_asset_data import load_cached_daily_bars

    sym_bars = load_cached_daily_bars(sym, cache_dir=cache_dir, max_bars=120)
    closes = [float(b.get("close") or 0.0) for b in sym_bars if float(b.get("close") or 0.0) > 0.0]
    price_source = "local_cross_asset_cache"
    if len(closes) < 10:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range=3mo&interval=1d"
        try:
            raw = fetch_fn(url, timeout)
            remote_closes = _extract_yahoo_closes(raw)
            if remote_closes:
                closes = remote_closes
                price_source = "yahoo_finance_live"
        except Exception:  # noqa: BLE001
            pass

    price_stats = _compute_price_stats(closes, periods_per_year=252.0)

    # 3) 跨资产信用利差与避险轮动代理（HYG/TLT、GLD/SPY）
    def _ret20(s: str) -> float | None:
        bs = load_cached_daily_bars(s, cache_dir=cache_dir, max_bars=60)
        cs = [float(b.get("close") or 0.0) for b in bs if float(b.get("close") or 0.0) > 0.0]
        if len(cs) < 21:
            return None
        return round(((cs[-1] / cs[-21]) - 1.0) * 100.0, 2)

    hyg_20 = _ret20("HYG")
    tlt_20 = _ret20("TLT")
    gld_20 = _ret20("GLD")
    spy_20 = _ret20("SPY")
    credit_spread_momentum_pct = round(hyg_20 - tlt_20, 2) if (hyg_20 is not None and tlt_20 is not None) else None
    gold_vs_spy_20d_pct = round(gld_20 - spy_20, 2) if (gld_20 is not None and spy_20 is not None) else None

    return {
        "ok": bool(price_stats or vix_level is not None),
        "domain": "tradfi",
        "symbol": sym,
        "timestamp_utc": now_iso,
        "price_source": price_source,
        **price_stats,
        "vix_level": vix_level,
        "vix_5d_change": vix_5d_chg,
        "vix3m_level": vix3m_level,
        "vix_term_ratio": vix_term_ratio,
        "tnx_yield_pct": tnx_yield_pct,
        "tnx_5d_bps": tnx_5d_bps,
        "credit_spread_hyg_minus_tlt_20d_pct": credit_spread_momentum_pct,
        "gold_minus_spy_20d_pct": gold_vs_spy_20d_pct,
    }


def tool_fetch_tradfi_macro_pulse(
    symbol: str = "SPY",
    *,
    timeout: float = 8.0,
    fetcher: Callable[[str, float], bytes] | None = None,
    cache_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """工具 6：美股宏观恐慌与跨资产风险偏好脉搏（^VIX / 期限结构 / 美债 / 信用利差 / 标的动量）。"""
    snap = fetch_tradfi_macro_snapshot(symbol, timeout=timeout, fetcher=fetcher, cache_dir=cache_dir)
    if not snap.get("ok"):
        return []
    ts = str(snap["timestamp_utc"])
    sym = str(snap["symbol"])
    out: list[dict[str, Any]] = []

    if snap.get("last_close") is not None:
        out.append({
            "source": "TOOL_TRADFI_PRICE",
            "timestamp_utc": ts,
            "summary": (
                f"{sym} 最新收盘 {snap['last_close']:.2f}：5日 {snap['ret_5d_pct']:+.2f}%、"
                f"20日 {snap['ret_20d_pct']:+.2f}%、60日 {snap['ret_60d_pct']:+.2f}%、"
                f"20日年化波动 {snap['ann_vol_20d_pct']:.1f}%、距60日高点回撤 {snap['drawdown_60d_pct']:.1f}%"
            ),
            "metrics": {
                "last_close": snap["last_close"],
                "ret_5d_pct": snap["ret_5d_pct"],
                "ret_20d_pct": snap["ret_20d_pct"],
                "ann_vol_20d_pct": snap["ann_vol_20d_pct"],
                "drawdown_60d_pct": snap["drawdown_60d_pct"],
            },
        })

    macro_parts: list[str] = []
    if snap.get("vix_level") is not None:
        v_txt = f"VIX={snap['vix_level']:.2f}"
        if snap.get("vix_5d_change") is not None:
            v_txt += f"(5日{snap['vix_5d_change']:+.2f})"
        macro_parts.append(v_txt)
    if snap.get("vix_term_ratio") is not None:
        tr = float(snap["vix_term_ratio"])
        state = "期限倒挂/机构避险恐慌" if tr >= 1.03 else ("极度自满" if tr <= 0.85 else "正常升水")
        macro_parts.append(f"VIX/VIX3M={tr:.3f}({state})")
    if snap.get("tnx_yield_pct") is not None:
        t_txt = f"10Y美债={snap['tnx_yield_pct']:.2f}%"
        if snap.get("tnx_5d_bps") is not None:
            t_txt += f"(5日{snap['tnx_5d_bps']:+.1f}bps)"
        macro_parts.append(t_txt)
    if snap.get("credit_spread_hyg_minus_tlt_20d_pct") is not None:
        macro_parts.append(f"信用偏好HYG-TLT(20日)={snap['credit_spread_hyg_minus_tlt_20d_pct']:+.2f}%")
    if snap.get("gold_minus_spy_20d_pct") is not None:
        macro_parts.append(f"避险轮动GLD-SPY(20日)={snap['gold_minus_spy_20d_pct']:+.2f}%")

    if macro_parts:
        out.append({
            "source": "TOOL_TRADFI_MACRO_PULSE",
            "timestamp_utc": ts,
            "summary": "美股宏观情绪与跨资产脉搏：" + "；".join(macro_parts),
            "metrics": {
                "vix_level": snap.get("vix_level"),
                "vix_term_ratio": snap.get("vix_term_ratio"),
                "tnx_yield_pct": snap.get("tnx_yield_pct"),
                "credit_spread_20d_pct": snap.get("credit_spread_hyg_minus_tlt_20d_pct"),
            },
        })
    return out


def fetch_crypto_crowd_snapshot(
    symbol: str = "BTCUSDT",
    *,
    timeout: float = 8.0,
    fetcher: Callable[[str, float], bytes] | None = None,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    """拉取加密货币人性情绪与杠杆拥挤度客观快照（Fear&Greed + Binance永续资金费率/基差/散户多空比）。"""
    sym = _sanitize_market_symbol(symbol, default="BTCUSDT", is_crypto=True)
    fetch_fn = fetcher or _default_fetch_bytes
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # 1) Alternative.me Crypto Fear & Greed Index
    fng_value: int | None = None
    fng_label: str = ""
    fng_5d_change: int | None = None
    try:
        raw_fng = fetch_fn("https://api.alternative.me/fng/?limit=5", timeout)
        fng_doc = json.loads(raw_fng.decode("utf-8", errors="ignore"))
        rows = fng_doc.get("data") or []
        if rows:
            fng_value = int(float(rows[0].get("value")))
            fng_label = _clean_text(rows[0].get("value_classification"), 40)
            if len(rows) >= 2:
                fng_5d_change = fng_value - int(float(rows[-1].get("value")))
    except Exception:  # noqa: BLE001
        pass

    # 2) Binance Futures 永续资金费率与基差
    mark_price: float | None = None
    index_price: float | None = None
    funding_rate_pct: float | None = None
    funding_ann_pct: float | None = None
    basis_bps: float | None = None
    try:
        u_prem = f"https://fapi.binance.com/fapi/v1/premiumIndex?symbol={urllib.parse.quote(sym)}"
        prem = json.loads(fetch_fn(u_prem, timeout).decode("utf-8", errors="ignore"))
        if isinstance(prem, dict) and prem.get("markPrice"):
            mark_price = round(float(prem["markPrice"]), 4)
            index_price = round(float(prem.get("indexPrice") or mark_price), 4)
            fr = float(prem.get("lastFundingRate") or 0.0)
            funding_rate_pct = round(fr * 100.0, 4)
            funding_ann_pct = round(fr * 3.0 * 365.0 * 100.0, 2)
            if index_price > 0:
                basis_bps = round(((mark_price / index_price) - 1.0) * 10000.0, 2)
    except Exception:  # noqa: BLE001
        pass

    # 3) Binance Futures 全网账户多空持仓比（散户拥挤度铁证）
    long_account_pct: float | None = None
    short_account_pct: float | None = None
    long_short_ratio: float | None = None
    try:
        u_ls = (
            "https://fapi.binance.com/futures/data/globalLongShortAccountRatio"
            f"?symbol={urllib.parse.quote(sym)}&period=1d&limit=3"
        )
        ls_rows = json.loads(fetch_fn(u_ls, timeout).decode("utf-8", errors="ignore"))
        if isinstance(ls_rows, list) and ls_rows:
            latest = ls_rows[-1]
            long_account_pct = round(float(latest.get("longAccount") or 0.0) * 100.0, 2)
            short_account_pct = round(float(latest.get("shortAccount") or 0.0) * 100.0, 2)
            long_short_ratio = round(float(latest.get("longShortRatio") or 1.0), 3)
    except Exception:  # noqa: BLE001
        pass

    # 4) 标的日线走势（优先本地缓存，未命中则查 Binance Spot 90d Klines）
    from quant_system.industrial.cross_asset_data import load_cached_daily_bars

    sym_bars = load_cached_daily_bars(sym, cache_dir=cache_dir, max_bars=120)
    closes = [float(b.get("close") or 0.0) for b in sym_bars if float(b.get("close") or 0.0) > 0.0]
    price_source = "local_cross_asset_cache"
    if len(closes) < 10:
        try:
            u_kl = f"https://api.binance.com/api/v3/klines?symbol={urllib.parse.quote(sym)}&interval=1d&limit=90"
            krows = json.loads(fetch_fn(u_kl, timeout).decode("utf-8", errors="ignore"))
            if isinstance(krows, list) and len(krows) >= 2:
                # 剔除未收盘的最后一根日线，仅保留已收盘日线防未来函数
                closes = [float(r[4]) for r in krows[:-1] if isinstance(r, list) and len(r) >= 5 and float(r[4]) > 0]
                price_source = "binance_spot_live"
        except Exception:  # noqa: BLE001
            pass

    price_stats = _compute_price_stats(closes, periods_per_year=365.0)
    if price_stats.get("last_close") is None and mark_price is not None:
        price_stats["last_close"] = mark_price

    return {
        "ok": bool(price_stats or fng_value is not None or mark_price is not None),
        "domain": "crypto",
        "symbol": sym,
        "timestamp_utc": now_iso,
        "price_source": price_source,
        **price_stats,
        "mark_price": mark_price,
        "index_price": index_price,
        "fear_greed_index": fng_value,
        "fear_greed_label": fng_label,
        "fear_greed_5d_change": fng_5d_change,
        "funding_rate_8h_pct": funding_rate_pct,
        "funding_rate_ann_pct": funding_ann_pct,
        "perp_basis_bps": basis_bps,
        "global_long_account_pct": long_account_pct,
        "global_short_account_pct": short_account_pct,
        "global_long_short_ratio": long_short_ratio,
    }


def tool_fetch_crypto_crowd_pulse(
    symbol: str = "BTCUSDT",
    *,
    timeout: float = 8.0,
    fetcher: Callable[[str, float], bytes] | None = None,
    cache_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """工具 7：加密货币恐慌贪婪指数、永续资金费率与全网散户多空拥挤度脉搏。"""
    snap = fetch_crypto_crowd_snapshot(symbol, timeout=timeout, fetcher=fetcher, cache_dir=cache_dir)
    if not snap.get("ok"):
        return []
    ts = str(snap["timestamp_utc"])
    sym = str(snap["symbol"])
    out: list[dict[str, Any]] = []

    if snap.get("last_close") is not None:
        out.append({
            "source": "TOOL_CRYPTO_PRICE",
            "timestamp_utc": ts,
            "summary": (
                f"{sym} 参考价 {snap['last_close']:.2f}（永续标记 {snap.get('mark_price') or snap['last_close']:.2f}）："
                f"5日 {snap.get('ret_5d_pct', 0.0):+.2f}%、20日 {snap.get('ret_20d_pct', 0.0):+.2f}%、"
                f"20日年化波动 {snap.get('ann_vol_20d_pct', 0.0):.1f}%、距60日高点回撤 {snap.get('drawdown_60d_pct', 0.0):.1f}%"
            ),
            "metrics": {
                "last_close": snap["last_close"],
                "ret_5d_pct": snap.get("ret_5d_pct", 0.0),
                "ret_20d_pct": snap.get("ret_20d_pct", 0.0),
                "ann_vol_20d_pct": snap.get("ann_vol_20d_pct", 0.0),
                "drawdown_60d_pct": snap.get("drawdown_60d_pct", 0.0),
            },
        })

    crowd_parts: list[str] = []
    if snap.get("fear_greed_index") is not None:
        fg_txt = f"全网恐慌贪婪指数={snap['fear_greed_index']}/100({snap.get('fear_greed_label') or ''})"
        if snap.get("fear_greed_5d_change") is not None:
            fg_txt += f"[5日{snap['fear_greed_5d_change']:+d}]"
        crowd_parts.append(fg_txt)
    if snap.get("funding_rate_ann_pct") is not None:
        crowd_parts.append(
            f"Binance永续资金费率8h={snap['funding_rate_8h_pct']:+.4f}%(年化{snap['funding_rate_ann_pct']:+.1f}%)"
        )
    if snap.get("perp_basis_bps") is not None:
        crowd_parts.append(f"永续-现货基差={snap['perp_basis_bps']:+.1f}bps")
    if snap.get("global_long_short_ratio") is not None:
        lsr = float(snap["global_long_short_ratio"])
        crowd_note = "散户极度拥挤做多" if lsr >= 2.2 else ("散户偏空拥挤" if lsr <= 0.75 else "多空相对均衡")
        crowd_parts.append(
            f"全网账户多头{snap['global_long_account_pct']:.1f}%/空头{snap['global_short_account_pct']:.1f}%(多空比{lsr:.2f},{crowd_note})"
        )

    if crowd_parts:
        out.append({
            "source": "TOOL_CRYPTO_CROWD_PULSE",
            "timestamp_utc": ts,
            "summary": "加密货币群体情绪与杠杆拥挤脉搏：" + "；".join(crowd_parts),
            "metrics": {
                "fear_greed_index": snap.get("fear_greed_index"),
                "funding_rate_ann_pct": snap.get("funding_rate_ann_pct"),
                "perp_basis_bps": snap.get("perp_basis_bps"),
                "global_long_short_ratio": snap.get("global_long_short_ratio"),
            },
        })
    return out
