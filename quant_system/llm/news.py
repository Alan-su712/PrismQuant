"""公开新闻标题采集（Google News RSS + 可选 SEC UA）。"""

from __future__ import annotations

import email.utils
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Callable

from quant_system.secrets_store import get_secret

NEWS_RSS_BASE = "https://news.google.com/rss/search?"
KNOWN_ETFS = frozenset({
    "IWM", "DIA", "SHY", "TLT", "GLD", "XLK", "XLF", "XLV", "XLE", "XLI", "XLY", "XLP", "XLU", "XLB",
})
_OPTION_SPAM = (
    re.compile(r"\b[A-Z]{1,5}\d{6}[CP]\d{8}\b"),
    re.compile(r"\b\d+(?:\.\d+)?\s+(?:call|put)\b", re.IGNORECASE),
)


def news_query(sym: str) -> str:
    """ETF 用指数/市场口径检索，避免搜到期权合约报价页；个股仍按 stock 检索。"""
    if sym == "SPY":
        return '"SPY" OR "S&P 500" ETF market when:1d'
    if sym == "QQQ":
        return '"QQQ" OR "Nasdaq 100" ETF market when:1d'
    if sym in KNOWN_ETFS:
        return f'"{sym}" ETF market when:1d'
    return f"{sym} stock when:1d"


def is_option_spam(title: str) -> bool:
    return any(p.search(title) for p in _OPTION_SPAM)


def sec_user_agent() -> str:
    """读取可选 SEC User-Agent（不存在时返回空字符串，不影响主流程）。"""
    return get_secret("sec_user_agent", env_var="SEC_USER_AGENT")


def _default_fetch(url: str, timeout: float = 10.0) -> bytes:
    ua = sec_user_agent() or "AIQuant2/1.0"
    req = urllib.request.Request(url, headers={"User-Agent": ua})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def fetch_recent_headlines(
    symbol: str,
    *,
    now: datetime | None = None,
    max_items: int = 8,
    hours: int = 24,
    timeout: float = 10.0,
    fetcher: Callable[[str, float], bytes] | None = None,
) -> tuple[list[dict[str, str]], str | None]:
    """拉取单个标的近 24 小时新闻标题；网络失败安全返回空列表及原因。"""
    sym = symbol.strip().upper()
    ref = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff = ref - timedelta(hours=hours)
    query = urllib.parse.urlencode(
        {"q": news_query(sym), "hl": "en-US", "gl": "US", "ceid": "US:en"}
    )
    url = NEWS_RSS_BASE + query
    fetch = fetcher or _default_fetch
    try:
        raw = fetch(url, timeout)
    except Exception as error:
        return [], f"新闻拉取失败：{type(error).__name__}"
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return [], "新闻 RSS XML 解析失败"

    items: list[dict[str, str]] = []
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        pub_raw = (item.findtext("pubDate") or "").strip()
        if not title or is_option_spam(title):
            continue
        pub_iso = ""
        if pub_raw:
            try:
                parsed = email.utils.parsedate_to_datetime(pub_raw)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                parsed_utc = parsed.astimezone(timezone.utc)
                if parsed_utc < cutoff or parsed_utc > ref + timedelta(minutes=5):
                    continue
                pub_iso = parsed_utc.isoformat()
            except (TypeError, ValueError):
                pub_iso = pub_raw[:32]
        # 截断长度并剥离换行，降低 prompt 注入风险
        clean_title = " ".join(title.split())[:180]
        items.append({"title": clean_title, "published_at": pub_iso})
        if len(items) >= max_items:
            break
    return items, None
