"""公开新闻标题采集（Google News RSS + XXE 安全防护 + 加密货币检索 + 并发批量拉取）。"""

from __future__ import annotations

import email.utils
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Callable, Sequence

from quant_system.secrets_store import get_secret

NEWS_RSS_BASE = "https://news.google.com/rss/search?"
MAX_RSS_BYTES = 512_000

KNOWN_ETFS = frozenset({
    "IWM", "DIA", "SHY", "TLT", "GLD", "XLK", "XLF", "XLV", "XLE", "XLI", "XLY", "XLP", "XLU", "XLB",
})

CRYPTO_QUERY_PHRASES: dict[str, str] = {
    "BTC": "Bitcoin BTC crypto",
    "ETH": "Ethereum ETH crypto",
    "SOL": "Solana SOL crypto",
    "BNB": "BNB Binance crypto",
    "XRP": "Ripple XRP crypto",
    "DOGE": "Dogecoin DOGE crypto",
    "ADA": "Cardano ADA crypto",
    "AVAX": "Avalanche AVAX crypto",
    "LINK": "Chainlink LINK crypto",
    "SUI": "Sui SUI crypto",
    "DOT": "Polkadot DOT crypto",
    "TON": "Toncoin TON crypto",
    "TRX": "TRON TRX crypto",
    "LTC": "Litecoin LTC crypto",
    "BCH": "Bitcoin Cash BCH crypto",
    "NEAR": "NEAR Protocol crypto",
    "UNI": "Uniswap UNI crypto",
    "AAVE": "Aave AAVE crypto",
    "PEPE": "Pepe PEPE crypto",
    "SHIB": "Shiba Inu SHIB crypto",
}

_CRYPTO_PAIR_RE = re.compile(r"^([A-Z0-9]{2,10})(?:[-/_]?(?:USDT|USDC)|[-/_]USD)$")
_OPTION_SPAM = (
    re.compile(r"\b[A-Z]{1,5}\d{6}[CP]\d{8}\b"),
    re.compile(r"\b\d+(?:\.\d+)?\s+(?:call|put)\b", re.IGNORECASE),
)


def _extract_crypto_base(sym: str) -> str | None:
    m = _CRYPTO_PAIR_RE.match(sym)
    if m:
        return m.group(1)
    return None


def news_query(sym: str) -> str:
    """ETF 用指数/市场口径检索，加密货币交易对映射为全称+代币+crypto，个股按 stock 检索。"""
    clean = sym.strip().upper()
    if clean == "SPY":
        return '"SPY" OR "S&P 500" ETF market when:1d'
    if clean == "QQQ":
        return '"QQQ" OR "Nasdaq 100" ETF market when:1d'
    if clean in KNOWN_ETFS:
        return f'"{clean}" ETF market when:1d'
    crypto_base = _extract_crypto_base(clean)
    if crypto_base:
        phrase = CRYPTO_QUERY_PHRASES.get(crypto_base, f"{crypto_base} crypto")
        return f"{phrase} when:1d"
    return f"{clean} stock when:1d"


def is_option_spam(title: str) -> bool:
    return any(p.search(title) for p in _OPTION_SPAM)


def sec_user_agent() -> str:
    """读取可选 SEC User-Agent（不存在时返回空字符串，不影响主流程）。"""
    return get_secret("sec_user_agent", env_var="SEC_USER_AGENT")


def _default_fetch(url: str, timeout: float = 10.0) -> bytes:
    from quant_system.venues.base import open_url_live

    ua = sec_user_agent() or "AIQuant2/1.0"
    req = urllib.request.Request(url, headers={"User-Agent": ua})
    with open_url_live(req, timeout=timeout) as resp:
        return resp.read(MAX_RSS_BYTES)


def fetch_recent_headlines(
    symbol: str,
    *,
    now: datetime | None = None,
    max_items: int = 8,
    hours: int = 24,
    timeout: float = 10.0,
    fetcher: Callable[[str, float], bytes] | None = None,
) -> tuple[list[dict[str, str]], str | None]:
    """拉取单个标的近 24 小时新闻标题；含 512KB 上限与 XXE 实体炸弹拦截。"""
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

    raw_bytes = raw.encode("utf-8", errors="replace") if isinstance(raw, str) else bytes(raw)
    if len(raw_bytes) > MAX_RSS_BYTES:
        return [], "新闻 RSS 响应超过 512KB 安全上限"
    upper_bytes = raw_bytes.upper()
    if b"<!DOCTYPE" in upper_bytes or b"<!ENTITY" in upper_bytes:
        return [], "新闻 RSS 含不安全 XML 实体声明 (XXE 防护已拦截)"

    try:
        root = ET.fromstring(raw_bytes)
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


def fetch_headlines_batch(
    symbols: Sequence[str],
    *,
    now: datetime | None = None,
    max_items: int = 8,
    hours: int = 24,
    timeout: float = 10.0,
    fetcher: Callable[[str, float], bytes] | None = None,
    max_workers: int = 6,
) -> dict[str, tuple[list[dict[str, str]], str | None]]:
    """使用线程池并发拉取多只标的新闻标题，将 20 标的串行长耗时压缩至秒级。"""
    unique_syms: list[str] = []
    seen: set[str] = set()
    for raw_sym in symbols:
        sym = str(raw_sym or "").strip().upper()
        if sym and sym not in seen:
            seen.add(sym)
            unique_syms.append(sym)
    if not unique_syms:
        return {}

    workers = max(1, min(int(max_workers), len(unique_syms)))
    results: dict[str, tuple[list[dict[str, str]], str | None]] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        fut_map = {
            pool.submit(
                fetch_recent_headlines,
                sym,
                now=now,
                max_items=max_items,
                hours=hours,
                timeout=timeout,
                fetcher=fetcher,
            ): sym
            for sym in unique_syms
        }
        for fut in as_completed(fut_map):
            sym = fut_map[fut]
            try:
                results[sym] = fut.result()
            except Exception as error:  # noqa: BLE001
                results[sym] = ([], f"新闻拉取失败：{type(error).__name__}")
    return {sym: results[sym] for sym in unique_syms}
