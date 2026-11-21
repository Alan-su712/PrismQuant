"""复用本地模型与公开资料快照生成盘前观察简报。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import market_intelligence
import us_largecap_model


def build() -> dict:
    signal = {}
    try:
        payload = json.loads(us_largecap_model.SIGNAL_PATH.read_text(encoding="utf-8"))
        if isinstance(payload, dict):
            signal = payload
    except (OSError, json.JSONDecodeError):
        pass

    intelligence = market_intelligence.status_payload()
    signal_date = str(signal.get("as_of") or "")
    intelligence_date = str(intelligence.get("as_of") or "")
    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "signal_as_of": signal_date,
        "intelligence_as_of": intelligence_date,
        "model_version": str(signal.get("model_version") or ""),
        "status": "可用",
        "warning": "",
        "source_note": "模型候选来自最近一次收盘信号；财报来自 SEC；新闻为本地 RSS 快照。仅汇总资料，不改写模型排序或生成订单。",
        "rows": [],
    }
    if not signal_date:
        result.update(status="等待数据", warning="尚无本地选股信号。")
        return result
    if not intelligence_date or intelligence_date < signal_date:
        result.update(
            status="公开资料待更新",
            warning="财报/新闻快照早于模型信号日期；暂不拼接，避免用旧资料生成简报。",
        )
        return result
    if intelligence_date != signal_date:
        result["warning"] = "排序基于最近收盘信号日；财报与新闻采用较新的公开资料日期，仅作事件背景，不回写模型排名。"

    intel_by_ticker = {
        str(row.get("ticker") or "").upper(): row
        for row in intelligence.get("candidates", [])
        if isinstance(row, dict) and row.get("ticker")
    }
    candidates = signal.get("ai_candidates") or signal.get("candidates") or []
    for candidate in candidates[:5]:
        if not isinstance(candidate, dict):
            continue
        ticker = str(candidate.get("ticker") or "").upper()
        if not ticker:
            continue
        info = intel_by_ticker.get(ticker) or {}
        financials = info.get("financials") or {}
        filings = info.get("filings") or []
        headlines = info.get("headlines") or []
        latest_filing = filings[0] if filings and isinstance(filings[0], dict) else {}
        latest_headline = headlines[0] if headlines and isinstance(headlines[0], dict) else {}
        result["rows"].append({
            "ticker": ticker,
            "company": str(info.get("company") or ticker),
            "rank_score": candidate.get("rank_score"),
            "sec_status": str((info.get("source_status") or {}).get("sec") or "缺少资料"),
            "latest_filed": str(financials.get("latest_filed") or ""),
            "filing_form": str(latest_filing.get("form") or ""),
            "filing_date": str(latest_filing.get("filed") or ""),
            "filing_url": str(latest_filing.get("url") or ""),
            "news_status": str((info.get("source_status") or {}).get("news") or "缺少资料"),
            "headline": str(latest_headline.get("title") or ""),
            "headline_date": str(latest_headline.get("published_at") or ""),
            "headline_source": str(latest_headline.get("source") or ""),
            "headline_url": str(latest_headline.get("url") or ""),
        })
    if not result["rows"]:
        result.update(status="暂无候选", warning="当前信号没有可展示的 AI 候选。")
    return result

