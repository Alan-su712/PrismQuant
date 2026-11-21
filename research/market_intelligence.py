"""仅用于前瞻模拟的公开财报、申报与新闻摘要。"""

from __future__ import annotations

import email.utils
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as day_time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "research" / "data" / "intelligence"
SNAPSHOT_DIR = DATA_DIR / "snapshots"
LATEST = DATA_DIR / "latest.json"
USER_AGENT_FILE = DATA_DIR / ".sec-user-agent"
NEWS_FEED = "https://news.google.com/rss/search?"
SEC_BASE = "https://data.sec.gov"
ET_ZONE = ZoneInfo("America/New_York")
AI_CANDIDATE_LIMIT = 25
LOCK = threading.Lock()
LAST_REQUEST = 0.0


class IntelligenceError(RuntimeError):
    pass


def _user_agent() -> str:
    value = os.environ.get("SEC_USER_AGENT", "").strip()
    if not value and USER_AGENT_FILE.exists():
        try:
            value = USER_AGENT_FILE.read_text(encoding="utf-8").strip()
        except OSError:
            pass
    match = re.search(r"[^\s@]+@[^\s@]+\.[^\s@]+", value)
    if not match:
        return ""
    return value if "/" in value else f"AIQuantAxis/1.0 (contact: {match.group(0)})"


def _request(url: str, user_agent: str = "") -> bytes:
    global LAST_REQUEST
    with LOCK:
        delay = 0.12 - (time.monotonic() - LAST_REQUEST)
        if delay > 0:
            time.sleep(delay)
        LAST_REQUEST = time.monotonic()
    headers = {"User-Agent": user_agent} if user_agent else {"User-Agent": "AIQuantResearch/1.0"}
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        raise IntelligenceError(f"公开数据源返回 HTTP {error.code}") from None
    except Exception as error:
        raise IntelligenceError(f"公开数据源连接失败：{type(error).__name__}") from None


def _cached_json(name: str, url: str, user_agent: str, ttl: timedelta) -> dict:
    path = DATA_DIR / "cache" / name
    try:
        if path.exists() and datetime.now(timezone.utc).timestamp() - path.stat().st_mtime < ttl.total_seconds():
            return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        pass
    payload = json.loads(_request(url, user_agent))
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    try:
        temp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        temp.replace(path)
    except OSError:
        temp.unlink(missing_ok=True)
    return payload


def _ticker_map(user_agent: str) -> dict[str, dict]:
    payload = _cached_json(
        "company_tickers.json",
        "https://www.sec.gov/files/company_tickers.json",
        user_agent,
        timedelta(days=1),
    )
    return {
        str(row.get("ticker", "")).upper(): {
            "cik": int(row["cik_str"]), "name": str(row.get("title") or "")
        }
        for row in payload.values()
        if isinstance(row, dict) and row.get("ticker") and row.get("cik_str")
    }


def _fact(facts: dict, tags: tuple[str, ...], as_of: date, instant: bool = False) -> dict | None:
    valid = []
    for tag in tags:
        fact = facts.get(tag) or {}
        units = fact.get("units") or {}
        for unit_rows in units.values():
            for row in unit_rows:
                try:
                    end = date.fromisoformat(row.get("end", ""))
                    filed = date.fromisoformat(row.get("filed", ""))
                    start = date.fromisoformat(row["start"]) if row.get("start") else None
                    span = (end - start).days if start else 0
                    value = float(row["val"])
                except (KeyError, TypeError, ValueError):
                    continue
                form = str(row.get("form") or "")
                if end > as_of or filed > as_of or form not in {"10-Q", "10-K", "20-F", "40-F"}:
                    continue
                if instant != (start is None) or (not instant and not (70 <= span <= 120 or 320 <= span <= 400)):
                    continue
                valid.append({"value": value, "end": end, "filed": filed, "form": form, "span": span})
        if valid:
            break
    if not valid:
        return None
    valid.sort(key=lambda row: (row["end"], row["filed"]))
    current = valid[-1]
    previous = next((row for row in reversed(valid[:-1]) if 350 <= (current["end"] - row["end"]).days <= 380), None)
    return {
        "value": current["value"],
        "period_end": current["end"].isoformat(),
        "filed": current["filed"].isoformat(),
        "form": current["form"],
        "yoy_change": (current["value"] / previous["value"] - 1.0)
        if previous and previous["value"] else None,
    }


def _financials(payload: dict, as_of: date) -> dict:
    gaap = ((payload.get("facts") or {}).get("us-gaap") or {})
    specs = {
        "revenue": (("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"), False),
        "net_income": (("NetIncomeLoss", "ProfitLoss"), False),
        "operating_income": (("OperatingIncomeLoss",), False),
        "diluted_eps": (("EarningsPerShareDiluted",), False),
        "assets": (("Assets",), True),
        "liabilities": (("Liabilities",), True),
        "cash": (("CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"), True),
    }
    result = {name: _fact(gaap, tags, as_of, instant) for name, (tags, instant) in specs.items()}
    filed_dates = [row["filed"] for row in result.values() if row]
    result["latest_filed"] = max(filed_dates) if filed_dates else ""
    return result


def _filings(payload: dict, cik: int, as_of: date) -> list[dict]:
    recent = ((payload.get("filings") or {}).get("recent") or {})
    rows = []
    for index, filing_date in enumerate(recent.get("filingDate") or []):
        try:
            filed = date.fromisoformat(filing_date)
            form = recent.get("form", [])[index]
            accession = recent.get("accessionNumber", [])[index]
            document = recent.get("primaryDocument", [])[index]
        except (IndexError, TypeError, ValueError):
            continue
        if filed <= as_of and form in {"10-Q", "10-K", "8-K", "20-F", "6-K"}:
            rows.append({
                "form": form,
                "filed": filed.isoformat(),
                "report_date": (recent.get("reportDate", [""])[index] or ""),
                "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{document}",
            })
        if len(rows) == 4:
            break
    return rows


def _news(ticker: str, company: str, as_of: date) -> list[dict]:
    query = f'"{company or ticker}" stock when:7d'
    url = NEWS_FEED + urllib.parse.urlencode({"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"})
    try:
        root = ET.fromstring(_request(url))
    except ET.ParseError:
        raise IntelligenceError("新聞 RSS 格式無效") from None
    cutoff = datetime.combine(as_of, day_time.max, ET_ZONE).astimezone(timezone.utc)
    floor = cutoff - timedelta(days=7)
    items = []
    for item in root.findall("./channel/item"):
        try:
            published = email.utils.parsedate_to_datetime(item.findtext("pubDate", ""))
            if published.tzinfo is None:
                published = published.replace(tzinfo=timezone.utc)
            published = published.astimezone(timezone.utc)
        except (TypeError, ValueError, OverflowError, AttributeError):
            continue
        title = " ".join((item.findtext("title") or "").split())
        link = item.findtext("link") or ""
        if not title or not link or published > cutoff or published < floor:
            continue
        items.append({
            "title": title[:240],
            "source": (item.findtext("source") or "Google News")[:100],
            "published_at": published.isoformat(timespec="minutes"),
            "url": link,
        })
        if len(items) == 3:
            break
    return items


def _candidate_snapshot(candidate: dict, companies: dict, cutoff: date, user_agent: str) -> dict:
    ticker = str(candidate.get("ticker") or "").upper()
    company = companies.get(ticker, {})
    row = {
        "ticker": ticker,
        "rank_score": candidate.get("rank_score"),
        "model_rank_score": candidate.get("model_rank_score"),
        "momentum_6m": candidate.get("momentum_6m"),
        "momentum_12_1": candidate.get("momentum_12_1"),
        "company": company.get("name") or ticker,
        "financials": {},
        "filings": [],
        "headlines": [],
        "source_status": {"sec": "未配置联系标识" if not user_agent else "缺少資料", "news": "缺少資料"},
    }
    if user_agent and company:
        cik = company["cik"]
        padded = f"{cik:010d}"
        try:
            facts = _cached_json(f"facts_{padded}.json", f"{SEC_BASE}/api/xbrl/companyfacts/CIK{padded}.json", user_agent, timedelta(hours=12))
            submissions = _cached_json(f"submissions_{padded}.json", f"{SEC_BASE}/submissions/CIK{padded}.json", user_agent, timedelta(hours=6))
            row["financials"] = _financials(facts, cutoff)
            row["filings"] = _filings(submissions, cik, cutoff)
            filed = row["financials"].get("latest_filed")
            fresh_filing = bool(filed and 0 <= (cutoff - date.fromisoformat(filed)).days <= 180)
            has_financials = any(row["financials"].get(key) for key in ("revenue", "net_income", "diluted_eps"))
            row["source_status"]["sec"] = "可用" if fresh_filing and has_financials else "財報缺失或過期"
        except (IntelligenceError, json.JSONDecodeError) as error:
            row["source_status"]["sec"] = str(error)[:100]
    try:
        row["headlines"] = _news(ticker, row["company"], cutoff)
        row["source_status"]["news"] = "可用" if row["headlines"] else "近 7 日無符合新聞"
    except IntelligenceError as error:
        row["source_status"]["news"] = str(error)[:100]
    row["eligible"] = row["source_status"]["sec"] == "可用" and bool(row["headlines"])
    return row


def refresh(candidates: list[dict], as_of: str) -> dict:
    try:
        cutoff = date.fromisoformat(as_of)
    except ValueError:
        raise IntelligenceError("信号日期无效；未获取公开资料") from None
    user_agent = _user_agent()
    companies = _ticker_map(user_agent) if user_agent else {}
    with ThreadPoolExecutor(max_workers=5) as executor:
        rows = list(executor.map(
            lambda candidate: _candidate_snapshot(candidate, companies, cutoff, user_agent),
            candidates[:AI_CANDIDATE_LIMIT],
        ))
    snapshot = {
        "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "as_of": as_of,
        "candidate_limit": AI_CANDIDATE_LIMIT,
        "sec_configured": bool(user_agent),
        "status": "可供 AI 評估" if any(row["eligible"] for row in rows) else "公開財報或新聞不足；AI 策略保持空倉",
        "source_note": "財報與申報來自 SEC；新聞為 Google News RSS 標題摘要，僅供研究，來源可用性可能變動。",
        "candidates": rows,
    }
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    archive = SNAPSHOT_DIR / f"{as_of}-{datetime.now(timezone.utc).strftime('%H%M%S')}.json"
    content = json.dumps(snapshot, ensure_ascii=False, indent=2)
    archive.write_text(content, encoding="utf-8")
    LATEST.write_text(content, encoding="utf-8")
    return snapshot


def eligible_candidates(snapshot: dict) -> list[dict]:
    return [row for row in snapshot.get("candidates", []) if row.get("eligible")]


def status_payload() -> dict:
    empty = {
        "captured_at": "",
        "as_of": "",
        "sec_configured": bool(_user_agent()),
        "status": "尚无公开资料快照",
        "source_note": "",
        "candidates": [],
    }
    try:
        payload = json.loads(LATEST.read_text(encoding="utf-8"))
        if isinstance(payload, dict):
            return payload
    except (OSError, json.JSONDecodeError):
        pass
    return empty
