"""SEC EDGAR Form 8-K 重大公告实时读取器与 DeepSeek 结构化事件评分器。

替代低信息密度的 RSS 新闻标题：直接抓取 SEC EDGAR 官方法定 8-K 公告原文（重点 Item 2.02 业绩、
7.01 重大披露、1.01 重大协议、5.02 高管变动、8.01 重大事项），并可选由 DeepSeek 提取结构化风险灯与指引方向。
"""

from __future__ import annotations

import html
import json
import os
import re
import threading
import time
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path

from quant_system.io_utils import atomic_write_json, safe_read_json
from quant_system.paths import CACHE_DIR, ROOT

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
SEC_ARCHIVES_URL = "https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_nodash}/{doc}"
DEFAULT_SEC_USER_AGENT = "PrismQuantResearch/1.0 (https://github.com/prismquant; set SEC_USER_AGENT=Name email@domain.com)"
SEC_TICKERS_CACHE = CACHE_DIR / "sec_company_tickers.json"
MATERIAL_ITEMS = ("2.02", "7.01", "8.01", "1.01", "5.02", "2.06", "4.02")
_MATERIAL_SET = frozenset(MATERIAL_ITEMS)

_SEC_RATE_LOCK = threading.Lock()
_SEC_LAST_REQ_TS: float = 0.0
_SEC_MIN_INTERVAL_S: float = 0.12  # SEC Fair Access Policy: <= 10 requests/second


def resolve_sec_user_agent() -> str:
    """解析符合 SEC EDGAR Fair Access Policy 的 User-Agent（优先环境变量 SEC_USER_AGENT 与 .sec-user-agent）。"""
    env_ua = os.environ.get("SEC_USER_AGENT", "").strip()
    if env_ua:
        return env_ua
    ua_file = ROOT / ".sec-user-agent"
    try:
        if ua_file.is_file():
            file_ua = ua_file.read_text(encoding="utf-8").strip()
            if file_ua:
                return file_ua
    except OSError:
        pass
    return DEFAULT_SEC_USER_AGENT


def throttle_sec_request() -> None:
    """强制进程内 SEC EDGAR 请求间隔 >= 120ms（<= 8.3 req/s），遵守 SEC <= 10 req/s 公平访问限制。"""
    global _SEC_LAST_REQ_TS
    with _SEC_RATE_LOCK:
        now = time.monotonic()
        wait = _SEC_MIN_INTERVAL_S - (now - _SEC_LAST_REQ_TS)
        if wait > 0:
            time.sleep(wait)
        _SEC_LAST_REQ_TS = time.monotonic()


USER_AGENT = resolve_sec_user_agent()


def is_material_8k_items(items: list[str] | tuple[str, ...]) -> bool:
    """判断 8-K 条款列表是否包含实质性重大事项（若条款列表为空则保守按重大处理）。"""
    if not items:
        return True
    for raw_item in items:
        codes = re.findall(r"\d+\.\d+", str(raw_item))
        if any(code in _MATERIAL_SET for code in codes):
            return True
    return False


@dataclass(frozen=True)
class Filing8K:
    symbol: str
    cik: str
    accession: str
    filing_date: str
    items: list[str]
    primary_doc: str
    url: str
    excerpt: str


def strip_html_text(raw_html: str, max_chars: int = 2500) -> str:
    """清理 SEC 8-K HTML 标签与多余空白，提取干净正文片段。"""
    cleaned = re.sub(r"(?is)<(script|style|ix:header).*?>.*?</\1>", " ", raw_html)
    cleaned = re.sub(r"(?s)<[^>]+>", " ", cleaned)
    cleaned = html.unescape(cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:max_chars]


def resolve_ticker_cik(symbol: str, cache_path: Path = SEC_TICKERS_CACHE) -> str | None:
    """通过 SEC 官方 company_tickers.json（带本地缓存）解析美股代码到 10 位 CIK。"""
    sym = symbol.strip().upper().replace(".", "-")
    raw_cached = safe_read_json(cache_path, default={})
    mapping: dict[str, str] = raw_cached if isinstance(raw_cached, dict) else {}
    if not mapping:
        from quant_system.venues.base import open_url_live

        throttle_sec_request()
        req = urllib.request.Request(SEC_TICKERS_URL, headers={"User-Agent": resolve_sec_user_agent()})
        with open_url_live(req, timeout=15) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        for entry in raw.values():
            t = str(entry.get("ticker") or "").strip().upper()
            c = str(entry.get("cik_str") or "").strip()
            if t and c.isdigit():
                mapping[t] = c.zfill(10)
        atomic_write_json(cache_path, mapping, indent=None)
    return mapping.get(sym)


def fetch_recent_8k(
    symbol: str,
    limit: int = 2,
    max_chars: int = 2500,
    *,
    material_only: bool = True,
) -> list[Filing8K]:
    """只读抓取指定美股最近的 SEC 8-K 重大公告元数据与清洗后原文片段。"""
    cik = resolve_ticker_cik(symbol)
    if not cik:
        return []
    from quant_system.venues.base import open_url_live

    throttle_sec_request()
    url = SEC_SUBMISSIONS_URL.format(cik=cik)
    req = urllib.request.Request(url, headers={"User-Agent": resolve_sec_user_agent()})
    with open_url_live(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    recent = (data.get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    dates = recent.get("filingDate") or []
    accs = recent.get("accessionNumber") or []
    docs = recent.get("primaryDocument") or []
    items_list = recent.get("items") or []

    out: list[Filing8K] = []
    cik_int = str(int(cik))
    for i, form in enumerate(forms):
        if str(form).upper() not in ("8-K", "8-K/A"):
            continue
        acc = str(accs[i]) if i < len(accs) else ""
        doc = str(docs[i]) if i < len(docs) else ""
        fdate = str(dates[i]) if i < len(dates) else ""
        raw_items = items_list[i] if i < len(items_list) else []
        if isinstance(raw_items, str):
            items = [x.strip() for x in raw_items.split(",") if x.strip()]
        else:
            items = [str(x).strip() for x in raw_items if str(x).strip()]
        if not acc or not doc:
            continue
        if material_only and items and not is_material_8k_items(items):
            continue
        acc_nodash = acc.replace("-", "")
        doc_url = SEC_ARCHIVES_URL.format(cik_int=cik_int, acc_nodash=acc_nodash, doc=doc)
        excerpt = ""
        try:
            throttle_sec_request()
            dreq = urllib.request.Request(doc_url, headers={"User-Agent": resolve_sec_user_agent()})
            with open_url_live(dreq, timeout=15) as dresp:
                raw_doc = dresp.read(120_000).decode("utf-8", errors="replace")
            excerpt = strip_html_text(raw_doc, max_chars=max_chars)
        except Exception:  # noqa: BLE001
            excerpt = ""
        out.append(Filing8K(
            symbol=symbol.upper(), cik=cik, accession=acc, filing_date=fdate,
            items=items, primary_doc=doc, url=doc_url, excerpt=excerpt,
        ))
        if len(out) >= limit:
            break
    return out


def _extract_first_balanced_json(text: str) -> str | None:
    """提取字符串中首个引号转义感知的平衡 {...} JSON 对象子串。"""
    if not text:
        return None
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    escape = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[start : idx + 1]
    return None


def parse_deepseek_8k_json(text: str) -> dict:
    """从 DeepSeek 响应中稳健提取首个平衡 {...} 结构化 8-K 评估 JSON（解析异常严格 Fail-Closed 为 yellow）。"""
    raw_json = _extract_first_balanced_json(text or "")
    if not raw_json:
        return {"risk_light": "yellow", "guidance": "none", "summary_cn": "未解析出结构化 JSON"}
    try:
        obj = json.loads(raw_json)
    except json.JSONDecodeError:
        return {"risk_light": "yellow", "guidance": "none", "summary_cn": "JSON 解析失败"}
    if not isinstance(obj, dict):
        return {"risk_light": "yellow", "guidance": "none", "summary_cn": "JSON 根节点非对象"}
    raw_light = obj.get("risk_light")
    light = str(raw_light).strip().lower() if raw_light is not None else ""
    if light not in ("green", "yellow", "red"):
        light = "yellow"
    guidance = str(obj.get("guidance") or "none").strip().lower()
    if guidance not in ("up", "flat", "down", "none"):
        guidance = "none"
    return {
        "risk_light": light,
        "guidance": guidance,
        "summary_cn": str(obj.get("summary_cn") or "")[:200],
    }


def scan_8k_events(symbols: list[str], use_deepseek: bool = False) -> list[dict]:
    """扫描一批美股最新实质性 8-K；默认 dry-run（0 DeepSeek 费用），开启 use_deepseek 时输出结构化评分。"""
    ds_client = None
    if use_deepseek:
        from quant_system.llm.deepseek_client import DeepSeekClient

        ds_client = DeepSeekClient()

    results: list[dict] = []
    for sym in symbols:
        filings = fetch_recent_8k(sym, limit=1, material_only=True)
        if not filings:
            results.append({"symbol": sym.upper(), "filing": None, "assessment": None})
            continue
        f = filings[0]
        material = is_material_8k_items(f.items)
        assessment = None
        if ds_client is not None and f.excerpt and material:
            prompt = (
                f"你是严谨的美股风控分析师。请阅读以下 {f.symbol} 于 {f.filing_date} 发布的 SEC 8-K（Items: {', '.join(f.items)}）正文片段，"
                "仅输出一行合法 JSON，字段为 {\"risk_light\": \"green|yellow|red\", \"guidance\": \"up|flat|down|none\", \"summary_cn\": \"不超过60字的客观中文摘要\"}。\n"
                "规则：重大财报造假/重述/退市/重大亏损预警给 red；业绩不及预期或指引下调/高管突发离职给 yellow；其余正常公告给 green。\n\n"
                f"原文片段：\n{f.excerpt[:1800]}"
            )
            try:
                parsed = ds_client.complete_json(
                    "Reply with valid JSON object only.",
                    prompt,
                    max_tokens=160,
                )
                assessment = parse_deepseek_8k_json(json.dumps(parsed, ensure_ascii=False))
            except Exception:  # noqa: BLE001
                assessment = None
        results.append({
            "symbol": f.symbol,
            "is_material": material,
            "filing": asdict(f),
            "assessment": assessment,
        })
    return results
