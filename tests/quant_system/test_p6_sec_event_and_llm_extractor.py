"""Phase VI Lane 2 离线测试：SEC Form 4 XML / 8-K 结构化抽取、只读 LLM 校验降级与 PIT 事件 Alpha 引擎。

100% 离线确定性测试，严禁触发真实外网请求。
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from quant_system.altdata.sec_event_extractor import (
    ALLOWED_8K_EVENT_TYPES,
    extract_8k_structured_event,
    parse_form4_xml_open_market,
    sync_sec_structured_events_to_warehouse,
)
from quant_system.research_os.data_warehouse import (
    get_altdata_warehouse_summary,
    query_sec_structured_events,
    upsert_sec_structured_events,
)
from quant_system.research_os.sec_event_alpha_engine import run_sec_event_alpha_backtest


# ---------------------------------------------------------------------------
# 1. DuckDB sec_structured_events 建表、PIT 强制 filed_date + 1 与查询测试
# ---------------------------------------------------------------------------
def test_sec_structured_events_warehouse_pit_and_summary(tmp_path: Path) -> None:
    missing_db = tmp_path / "not_created.duckdb"
    assert query_sec_structured_events(db_path=missing_db) == []
    empty_summary = get_altdata_warehouse_summary(db_path=missing_db)
    assert empty_summary["sec_structured_events_count"] == 0
    assert empty_summary["sec_structured_latest_date"] is None
    assert not missing_db.exists()

    db = tmp_path / "sec_events.duckdb"
    res = upsert_sec_structured_events(
        [
            # 缺 available_date -> 强制 filed_date + 1 天 (2026-05-02)
            {
                "symbol": "nvda",
                "form_type": "4",
                "filed_date": "2026-05-01",
                "accession_no": "0001045810-26-000001",
                "event_type": "INSIDER_OPEN_BUY",
                "polarity": 1.0,
                "confidence": 0.95,
                "net_insider_usd": 450_000.0,
                "insider_role": "CEO",
                "extractor": "xml_form4_deterministic",
                "summary": "CEO open-market purchase",
            },
            # 故意误填早于 filed_date 的 available_date（模拟未公告 transactionDate）-> 强制纠正为 filed_date + 1 天
            {
                "symbol": "AAPL",
                "form_type": "4",
                "filed_date": "2026-05-05",
                "available_date": "2026-05-01",
                "accession_no": "0000320193-26-000002",
                "event_type": "INSIDER_OPEN_BUY",
                "polarity": 1.0,
                "confidence": 0.95,
                "net_insider_usd": 300_000.0,
                "insider_role": "CFO",
            },
            # 8-K 事件
            {
                "symbol": "MSFT",
                "form_type": "8-K",
                "filed_date": "2026-05-03",
                "accession_no": "0000789019-26-000003",
                "event_type": "BUYBACK",
                "polarity": 0.6,
                "confidence": 0.8,
                "extractor": "rule_deterministic",
                "summary": "Share repurchase authorization",
            },
        ],
        db_path=db,
    )
    assert res["ok"] is True
    assert res["upserted"] == 3
    assert res["symbols"] == ["AAPL", "MSFT", "NVDA"]

    # 严格 PIT：filed_date 当日 (2026-05-01) 尚不可见，次日 (2026-05-02) 才可见
    assert query_sec_structured_events(as_of_date="2026-05-01", db_path=db) == []
    rows_may2 = query_sec_structured_events(as_of_date="2026-05-02", db_path=db)
    assert len(rows_may2) == 1
    assert rows_may2[0]["symbol"] == "NVDA"
    assert rows_may2[0]["available_date"] == "2026-05-02"
    expected_ts = int(datetime(2026, 5, 2, tzinfo=UTC).timestamp())
    assert rows_may2[0]["available_ts"] == expected_ts
    assert isinstance(rows_may2[0]["available_ts"], int)

    # AAPL 虽然误填了 2026-05-01，但被强制纠正为 2026-05-06，因此 2026-05-05 绝不可见
    rows_may5 = query_sec_structured_events(as_of_date="2026-05-05", db_path=db)
    assert {r["symbol"] for r in rows_may5} == {"NVDA", "MSFT"}

    rows_may6 = query_sec_structured_events(as_of_date="2026-05-06", db_path=db)
    assert {r["symbol"] for r in rows_may6} == {"NVDA", "MSFT", "AAPL"}
    aapl_row = next(r for r in rows_may6 if r["symbol"] == "AAPL")
    assert aapl_row["available_date"] == "2026-05-06"

    # event_types + symbols 过滤与非法日期 fail-closed
    only_buyback = query_sec_structured_events(event_types=["BUYBACK"], db_path=db)
    assert len(only_buyback) == 1 and only_buyback[0]["symbol"] == "MSFT"
    assert query_sec_structured_events(as_of_date="not-a-date", db_path=db) == []

    # 摘要兼容并包含新增字段
    summary = get_altdata_warehouse_summary(db_path=db)
    assert summary["ok"] is True
    assert summary["sec_structured_events_count"] == 3
    assert summary["sec_structured_latest_date"] == "2026-05-06"
    assert "sec_filings_count" in summary
    assert "crypto_4h_oi_coverage_pct" in summary


# ---------------------------------------------------------------------------
# 2. Form 4 XML 解析：仅计 'P'/'S'，忽略 'M'/'A'/'G'/'F'，强制 filed_date + 1
# ---------------------------------------------------------------------------
_FORM4_MIXED_XML = """<?xml version="1.0"?>
<ownershipDocument xmlns="http://www.sec.gov/edgar/document/f4">
  <reportingOwner>
    <reportingOwnerRelationship>
      <isDirector>1</isDirector>
      <isOfficer>1</isOfficer>
      <isTenPercentOwner>0</isTenPercentOwner>
      <officerTitle>President and Chief Executive Officer</officerTitle>
    </reportingOwnerRelationship>
  </reportingOwner>
  <nonDerivativeTable>
    <!-- 公开市场真买入 P：2,500 * 120 = 300,000 USD -->
    <nonDerivativeTransaction>
      <transactionDate><value>2026-04-01</value></transactionDate>
      <transactionCoding><transactionCode>P</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>2,500</value></transactionShares>
        <transactionPricePerShare><value>120.00</value></transactionPricePerShare>
      </transactionAmounts>
    </nonDerivativeTransaction>
    <!-- 期权行权 M：必须严格忽略 -->
    <nonDerivativeTransaction>
      <transactionDate><value>2026-04-01</value></transactionDate>
      <transactionCoding><transactionCode>M</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>50000</value></transactionShares>
        <transactionPricePerShare><value>10.00</value></transactionPricePerShare>
      </transactionAmounts>
    </nonDerivativeTransaction>
    <!-- 股权激励 A：必须严格忽略 -->
    <nonDerivativeTransaction>
      <transactionDate><value>2026-04-01</value></transactionDate>
      <transactionCoding><transactionCode>A</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>20000</value></transactionShares>
        <transactionPricePerShare><value>120.00</value></transactionPricePerShare>
      </transactionAmounts>
    </nonDerivativeTransaction>
    <!-- 赠与 G & 税扣 F：必须严格忽略 -->
    <nonDerivativeTransaction>
      <transactionDate><value>2026-04-01</value></transactionDate>
      <transactionCoding><transactionCode>G</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>10000</value></transactionShares>
        <transactionPricePerShare><value>120.00</value></transactionPricePerShare>
      </transactionAmounts>
    </nonDerivativeTransaction>
    <nonDerivativeTransaction>
      <transactionDate><value>2026-04-01</value></transactionDate>
      <transactionCoding><transactionCode>F</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>8000</value></transactionShares>
        <transactionPricePerShare><value>120.00</value></transactionPricePerShare>
      </transactionAmounts>
    </nonDerivativeTransaction>
  </nonDerivativeTable>
  <derivativeTable>
    <!-- 衍生品交易哪怕标 P 也不应进入非衍生品公开市场统计 -->
    <derivativeTransaction>
      <transactionCoding><transactionCode>P</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>99999</value></transactionShares>
        <transactionPricePerShare><value>100.00</value></transactionPricePerShare>
      </transactionAmounts>
    </derivativeTransaction>
  </derivativeTable>
</ownershipDocument>
"""

_FORM4_NOISE_ONLY_XML = """<?xml version="1.0"?>
<ownershipDocument>
  <reportingOwner>
    <reportingOwnerRelationship>
      <isOfficer>1</isOfficer>
      <officerTitle>Chief Financial Officer</officerTitle>
    </reportingOwnerRelationship>
  </reportingOwner>
  <nonDerivativeTable>
    <nonDerivativeTransaction>
      <transactionDate><value>2026-04-02</value></transactionDate>
      <transactionCoding><transactionCode>M</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>30000</value></transactionShares>
        <transactionPricePerShare><value>25.00</value></transactionPricePerShare>
      </transactionAmounts>
    </nonDerivativeTransaction>
    <nonDerivativeTransaction>
      <transactionDate><value>2026-04-02</value></transactionDate>
      <transactionCoding><transactionCode>A</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>15000</value></transactionShares>
        <transactionPricePerShare><value>110.00</value></transactionPricePerShare>
      </transactionAmounts>
    </nonDerivativeTransaction>
  </nonDerivativeTable>
</ownershipDocument>
"""

_FORM4_SELL_XML = """<?xml version="1.0"?>
<ownershipDocument>
  <reportingOwner>
    <reportingOwnerRelationship>
      <isDirector>1</isDirector>
    </reportingOwnerRelationship>
  </reportingOwner>
  <nonDerivativeTable>
    <nonDerivativeTransaction>
      <transactionDate><value>2026-04-05</value></transactionDate>
      <transactionCoding><transactionCode>S</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>4000</value></transactionShares>
        <transactionPricePerShare><value>100.00</value></transactionPricePerShare>
      </transactionAmounts>
    </nonDerivativeTransaction>
  </nonDerivativeTable>
</ownershipDocument>
"""


def test_parse_form4_xml_open_market_p_vs_m_a_and_pit_date() -> None:
    # 1) 混合 XML（带命名空间）：仅统计 'P' 300,000 USD，完全忽略 'M'/'A'/'G'/'F' 与衍生品
    #    transactionDate 为 2026-04-01，但 filed_date 为 2026-04-10 -> available_date 必须严格为 2026-04-11！
    res = parse_form4_xml_open_market(_FORM4_MIXED_XML, filed_date="2026-04-10")
    assert res["ok"] is True
    assert res["event_type"] == "INSIDER_OPEN_BUY"
    assert res["polarity"] == pytest.approx(1.0)
    assert res["buy_usd"] == pytest.approx(300_000.0)
    assert res["sell_usd"] == pytest.approx(0.0)
    assert res["net_open_market_usd"] == pytest.approx(300_000.0)
    assert res["buy_tx_count"] == 1
    assert res["sell_tx_count"] == 0
    assert res["ignored_tx_count"] == 4
    assert res["insider_role"] == "CEO"
    assert res["filed_date"] == "2026-04-10"
    assert res["available_date"] == "2026-04-11"  # 绝不使用 2026-04-01 transactionDate！

    # 2) 纯 'M'/'A' 噪音 -> INSIDER_NOISE_NON_MARKET (polarity=0.0, 0 USD)
    noise = parse_form4_xml_open_market(_FORM4_NOISE_ONLY_XML, filed_date="2026-04-12")
    assert noise["ok"] is True
    assert noise["event_type"] == "INSIDER_NOISE_NON_MARKET"
    assert noise["polarity"] == pytest.approx(0.0)
    assert noise["buy_usd"] == pytest.approx(0.0)
    assert noise["sell_usd"] == pytest.approx(0.0)
    assert noise["net_open_market_usd"] == pytest.approx(0.0)
    assert noise["insider_role"] == "CFO"
    assert noise["available_date"] == "2026-04-13"

    # 3) 公开市场卖出 'S' -> INSIDER_OPEN_SELL (polarity=-0.5)
    sell = parse_form4_xml_open_market(_FORM4_SELL_XML, filed_date="2026-04-15")
    assert sell["ok"] is True
    assert sell["event_type"] == "INSIDER_OPEN_SELL"
    assert sell["polarity"] == pytest.approx(-0.5)
    assert sell["sell_usd"] == pytest.approx(400_000.0)
    assert sell["net_open_market_usd"] == pytest.approx(-400_000.0)
    assert sell["insider_role"] == "Director"
    assert sell["available_date"] == "2026-04-16"

    # 4) 残缺畸形 XML 容错不崩
    broken = parse_form4_xml_open_market("<ownershipDocument><broken>", filed_date="2026-04-20")
    assert broken["ok"] is False
    assert broken["event_type"] == "INSIDER_NOISE_NON_MARKET"
    assert broken["net_open_market_usd"] == pytest.approx(0.0)
    assert broken["available_date"] == "2026-04-21"


# ---------------------------------------------------------------------------
# 3. 8-K 确定性规则基线 + 只读 LLM Schema 校验与异常降级
# ---------------------------------------------------------------------------
class _StubLLMClient:
    def __init__(self, response: Any = None, exc: Exception | None = None) -> None:
        self._response = response
        self._exc = exc
        self.calls = 0

    def complete_json(self, system: str, prompt: str, **kwargs: Any) -> Any:
        self.calls += 1
        if self._exc is not None:
            raise self._exc
        return self._response


def test_extract_8k_deterministic_rules_and_llm_schema_fallback() -> None:
    # 确定性规则全覆盖
    r_restate = extract_8k_structured_event(
        "Audit committee concluded non-reliance on prior statements.",
        items=["4.02"],
        filed_date="2026-05-01",
    )
    assert r_restate["event_type"] == "RESTATEMENT"
    assert r_restate["polarity"] == pytest.approx(-0.9)
    assert r_restate["available_date"] == "2026-05-02"
    assert r_restate["extractor"] == "rule_deterministic"

    r_depart = extract_8k_structured_event(
        "The Chief Financial Officer notified the board of his resignation effective next month.",
        items=["5.02"],
        filed_date="2026-05-02",
    )
    assert r_depart["event_type"] == "EXEC_DEPARTURE"
    assert r_depart["polarity"] == pytest.approx(-0.5)

    r_buyback = extract_8k_structured_event(
        "Board authorized a $10 billion share repurchase program.",
        items=["8.01"],
        filed_date="2026-05-03",
    )
    assert r_buyback["event_type"] == "BUYBACK"
    assert r_buyback["polarity"] == pytest.approx(0.6)

    r_beat = extract_8k_structured_event(
        "Quarterly revenue and EPS beat consensus and management raised guidance for FY26.",
        items=["2.02"],
        filed_date="2026-05-04",
    )
    assert r_beat["event_type"] == "EARNINGS_BEAT"
    assert r_beat["polarity"] == pytest.approx(0.7)

    r_rel = extract_8k_structured_event(
        "Company furnished press release announcing financial results for Q1.",
        items=["2.02"],
        filed_date="2026-05-05",
    )
    assert r_rel["event_type"] == "EARNINGS_RELEASE"
    assert r_rel["polarity"] == pytest.approx(0.2)

    r_agree = extract_8k_structured_event(
        "Company entered into a multi-year supply agreement.",
        items=["1.01"],
        filed_date="2026-05-06",
    )
    assert r_agree["event_type"] == "MATERIAL_AGREEMENT"
    assert r_agree["polarity"] == pytest.approx(0.3)

    r_neutral = extract_8k_structured_event(
        "Annual shareholder meeting date announcement.",
        items=["8.01"],
        filed_date="2026-05-07",
    )
    assert r_neutral["event_type"] == "NEUTRAL"
    assert r_neutral["polarity"] == pytest.approx(0.0)

    # enable_llm=False 时绝不调用 LLM
    never_called = _StubLLMClient({"event_type": "GUIDANCE_RAISE", "polarity": 0.8, "confidence": 0.9})
    r_disabled = extract_8k_structured_event(
        "Furnished Q1 results.",
        items=["2.02"],
        filed_date="2026-05-08",
        llm_client=never_called,
        enable_llm=False,
    )
    assert never_called.calls == 0
    assert r_disabled["extractor"] == "rule_deterministic"

    # enable_llm=True + 严格合法 JSON -> 采纳 llm_readonly
    good_llm = _StubLLMClient(
        {
            "event_type": "GUIDANCE_RAISE",
            "polarity": 0.85,
            "confidence": 0.92,
            "summary": "Raised full-year revenue outlook by 12%.",
        }
    )
    r_llm_ok = extract_8k_structured_event(
        "Furnished Q1 results and investor presentation.",
        items=["2.02"],
        filed_date="2026-05-08",
        llm_client=good_llm,
        enable_llm=True,
    )
    assert good_llm.calls == 1
    assert r_llm_ok["extractor"] == "llm_readonly"
    assert r_llm_ok["event_type"] == "GUIDANCE_RAISE"
    assert r_llm_ok["event_type"] in ALLOWED_8K_EVENT_TYPES
    assert r_llm_ok["polarity"] == pytest.approx(0.85)
    assert r_llm_ok["confidence"] == pytest.approx(0.92)
    assert r_llm_ok["available_date"] == "2026-05-09"

    # 非白名单 event_type -> 安全回退确定性规则
    bad_type_llm = _StubLLMClient({"event_type": "PLACE_MARKET_BUY_ORDER", "polarity": 0.9, "confidence": 0.9})
    r_bad_type = extract_8k_structured_event(
        "Board authorized share buyback.",
        items=["8.01"],
        filed_date="2026-05-08",
        llm_client=bad_type_llm,
        enable_llm=True,
    )
    assert r_bad_type["extractor"] == "rule_deterministic"
    assert r_bad_type["event_type"] == "BUYBACK"
    assert r_bad_type["llm_fallback_reason"] == "llm_schema_invalid"

    # 越界 polarity / confidence -> 安全回退确定性规则
    oob_llm = _StubLLMClient({"event_type": "EARNINGS_BEAT", "polarity": 3.5, "confidence": 1.2})
    r_oob = extract_8k_structured_event(
        "Furnished Q1 earnings.",
        items=["2.02"],
        filed_date="2026-05-08",
        llm_client=oob_llm,
        enable_llm=True,
    )
    assert r_oob["extractor"] == "rule_deterministic"
    assert r_oob["event_type"] == "EARNINGS_RELEASE"

    # LLM 超时/异常 -> 静默安全回退确定性规则
    err_llm = _StubLLMClient(exc=TimeoutError("LLM gateway timeout"))
    r_err = extract_8k_structured_event(
        "Material agreement signed.",
        items=["1.01"],
        filed_date="2026-05-08",
        llm_client=err_llm,
        enable_llm=True,
    )
    assert r_err["extractor"] == "rule_deterministic"
    assert r_err["event_type"] == "MATERIAL_AGREEMENT"
    assert r_err["llm_fallback_reason"] == "llm_call_failed: TimeoutError"


# ---------------------------------------------------------------------------
# 4. sync_sec_structured_events_to_warehouse 离线端到端同步（含 Form 4 XML 失败跳过与单标的容灾）
# ---------------------------------------------------------------------------
def test_sync_sec_structured_events_offline_and_xml_skip(tmp_path: Path) -> None:
    db = tmp_path / "sync_sec_structured.duckdb"

    def fake_get_json(url: str) -> Any:
        if "company_tickers.json" in url:
            return {
                "0": {"ticker": "NVDA", "cik_str": 1045810},
                "1": {"ticker": "BROKEN", "cik_str": 9999999},
            }
        if "CIK0001045810.json" in url:
            return {
                "filings": {
                    "recent": {
                        "form": ["4", "4", "8-K"],
                        "filingDate": ["2026-06-01", "2026-06-02", "2026-06-03"],
                        "accessionNumber": [
                            "0001045810-26-000101",
                            "0001045810-26-000102",
                            "0001045810-26-000103",
                        ],
                        "items": ["", "", ["2.02"]],
                        "primaryDocument": [
                            "xslF345X05/form4_ok.xml",
                            "xslF345X05/form4_missing.xml",
                            "nvda_8k.htm",
                        ],
                        "primaryDocDescription": ["FORM 4", "FORM 4", "8-K"],
                    }
                }
            }
        if "CIK0009999999.json" in url:
            raise RuntimeError("Simulated EDGAR 503 for BROKEN")
        raise AssertionError(f"Unexpected URL: {url}")

    def fake_get_text(url: str) -> str:
        # XSLT 前缀 xslF345X05/ 被剥离后命中原始 form4_ok.xml
        if url.endswith("/form4_ok.xml"):
            return _FORM4_MIXED_XML
        if "form4_missing.xml" in url:
            raise RuntimeError("404 XML not found")
        if url.endswith("/nvda_8k.htm"):
            return "<html><body><p>NVDA quarterly earnings beat consensus and raised guidance.</p></body></html>"
        raise RuntimeError(f"Unknown doc URL: {url}")

    sync_res = sync_sec_structured_events_to_warehouse(
        symbols=["NVDA", "BROKEN"],
        db_path=db,
        http_get_json=fake_get_json,
        http_get_text=fake_get_text,
        enable_llm=False,
    )
    assert sync_res["ok"] is True
    assert sync_res["symbols_synced"] == ["NVDA"]
    assert "BROKEN" in sync_res["errors"]
    assert sync_res["form4_parsed"] == 1
    assert sync_res["form4_skipped"] == 1  # XML 获取失败的 Form 4 被安全跳过，不编造金额
    assert sync_res["form8k_parsed"] == 1
    assert sync_res["upserted"] == 2

    stored = query_sec_structured_events(symbols=["NVDA"], db_path=db)
    assert len(stored) == 2
    by_acc = {r["accession_no"]: r for r in stored}
    f4 = by_acc["0001045810-26-000101"]
    assert f4["event_type"] == "INSIDER_OPEN_BUY"
    assert f4["net_insider_usd"] == pytest.approx(300_000.0)
    assert f4["available_date"] == "2026-06-02"  # filed_date + 1

    f8k = by_acc["0001045810-26-000103"]
    assert f8k["event_type"] == "EARNINGS_BEAT"
    assert f8k["available_date"] == "2026-06-04"  # filed_date + 1


# ---------------------------------------------------------------------------
# 5. SEC 事件 Alpha 引擎：DATA_BUILDING、未来篡改零前视、仓位硬约束、压测与 PBO/DSR
# ---------------------------------------------------------------------------
def _make_synthetic_tradfi_panel(
    symbols: tuple[str, ...] = ("AAPL", "MSFT", "NVDA", "AMZN", "META", "AMD", "AVGO", "JPM"),
    n_bars: int = 220,
    start_day: date = date(2025, 1, 2),
) -> tuple[dict[str, list[dict[str, Any]]], list[int], list[str]]:
    rng = np.random.default_rng(42)
    timestamps: list[int] = []
    iso_days: list[str] = []
    cur = start_day
    while len(timestamps) < n_bars:
        if cur.weekday() < 5:
            timestamps.append(int(datetime(cur.year, cur.month, cur.day, tzinfo=UTC).timestamp()))
            iso_days.append(cur.isoformat())
        cur += timedelta(days=1)

    panel: dict[str, list[dict[str, Any]]] = {}
    for idx, sym in enumerate(symbols):
        # 不同标的设置明显不同的波动率（验证 1/vol_20 逆波加权）
        daily_vol = 0.008 + 0.004 * idx
        drift = 0.0005 + 0.0001 * (idx % 3)
        rets = rng.normal(drift, daily_vol, size=n_bars)
        prices = 100.0 * np.cumprod(1.0 + np.clip(rets, -0.15, 0.15))
        bars: list[dict[str, Any]] = []
        for i in range(n_bars):
            c = float(prices[i])
            bars.append(
                {
                    "t": timestamps[i],
                    "o": c * 0.998,
                    "h": c * 1.01,
                    "l": c * 0.99,
                    "c": c,
                    "v": 1_000_000.0,
                }
            )
        panel[sym] = bars
    return panel, timestamps, iso_days


def _make_synthetic_events(
    symbols: tuple[str, ...],
    timestamps: list[int],
    iso_days: list[str],
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    # 在样本前段与后段均匀布放 >= 28 条真实类型事件（Form 4 单笔大额、集群小额、8-K BEAT/BUYBACK/RELEASE、负向避险）
    trigger_bars = [15, 22, 30, 38, 45, 55, 65, 75, 85, 95, 105, 115, 140, 150, 160, 170, 180, 190]
    for k, b_idx in enumerate(trigger_bars):
        sym = symbols[k % len(symbols)]
        if k % 4 == 0:
            # 单笔大额 Form 4 真买入 >= 250k
            events.append(
                {
                    "symbol": sym,
                    "form_type": "4",
                    "filed_date": iso_days[max(0, b_idx - 1)],
                    "available_date": iso_days[b_idx],
                    "available_ts": timestamps[b_idx],
                    "event_type": "INSIDER_OPEN_BUY",
                    "polarity": 1.0,
                    "confidence": 0.95,
                    "net_insider_usd": 350_000.0 + 50_000.0 * (k % 3),
                }
            )
        elif k % 4 == 1:
            # Form 4 集群真买入：两笔 100k（每笔 < 250k，但 30 天内 >= 2 笔触发）
            for offset in (0, 3):
                idx2 = min(len(timestamps) - 1, b_idx + offset)
                events.append(
                    {
                        "symbol": sym,
                        "form_type": "4",
                        "filed_date": iso_days[max(0, idx2 - 1)],
                        "available_date": iso_days[idx2],
                        "available_ts": timestamps[idx2],
                        "event_type": "INSIDER_OPEN_BUY",
                        "polarity": 1.0,
                        "confidence": 0.95,
                        "net_insider_usd": 120_000.0,
                    }
                )
        elif k % 4 == 2:
            events.append(
                {
                    "symbol": sym,
                    "form_type": "8-K",
                    "filed_date": iso_days[max(0, b_idx - 1)],
                    "available_date": iso_days[b_idx],
                    "available_ts": timestamps[b_idx],
                    "event_type": "EARNINGS_BEAT" if k % 8 == 2 else "BUYBACK",
                    "polarity": 0.7,
                    "confidence": 0.80,
                    "net_insider_usd": None,
                }
            )
        else:
            events.append(
                {
                    "symbol": sym,
                    "form_type": "8-K",
                    "filed_date": iso_days[max(0, b_idx - 1)],
                    "available_date": iso_days[b_idx],
                    "available_ts": timestamps[b_idx],
                    "event_type": "EARNINGS_RELEASE",
                    "polarity": 0.2,
                    "confidence": 0.70,
                    "net_insider_usd": None,
                }
            )
    return events


def test_sec_event_alpha_data_building_when_insufficient_events() -> None:
    panel, timestamps, iso_days = _make_synthetic_tradfi_panel()
    few_events = [
        {
            "symbol": "AAPL",
            "form_type": "4",
            "filed_date": iso_days[10],
            "available_date": iso_days[11],
            "available_ts": timestamps[11],
            "event_type": "INSIDER_OPEN_BUY",
            "polarity": 1.0,
            "confidence": 0.95,
            "net_insider_usd": 500_000.0,
        }
        for _ in range(5)
    ]
    res = run_sec_event_alpha_backtest(panel, few_events, min_required_events=20)
    assert res["ok"] is False
    assert res["status"] == "DATA_BUILDING"
    assert res["strategy_preset"] == "sec_event_pead_insider"
    assert res["strategy_family"] == "SEC_EVENT_ALPHA"
    assert res["collected_events"] == 5
    assert res["required_events"] == 20
    assert res["error"] == "insufficient_structured_events"


def test_sec_event_alpha_zero_lookahead_future_tampering() -> None:
    symbols = ("AAPL", "MSFT", "NVDA", "AMZN", "META", "AMD", "AVGO", "JPM")
    panel, timestamps, iso_days = _make_synthetic_tradfi_panel(symbols=symbols, n_bars=220)
    events = _make_synthetic_events(symbols, timestamps, iso_days)

    res_base = run_sec_event_alpha_backtest(
        panel,
        events,
        min_required_events=15,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    assert res_base["ok"] is True

    # 切点 cut = 130：同时剧烈篡改 t >= cut 的未来价格 AND 篡改/注入 available_ts >= timestamps[cut] 的未来事件
    cut = 130
    cut_ts = timestamps[cut]
    tampered_panel: dict[str, list[dict[str, Any]]] = {}
    for sym, bars in panel.items():
        new_bars = [dict(b) for b in bars]
        for i in range(cut, len(new_bars)):
            mult = 0.25 if i % 2 == 0 else 4.5
            new_bars[i]["c"] = new_bars[i]["c"] * mult
            new_bars[i]["o"] = new_bars[i]["c"]
            new_bars[i]["h"] = new_bars[i]["c"] * 1.02
            new_bars[i]["l"] = new_bars[i]["c"] * 0.98
        tampered_panel[sym] = new_bars

    tampered_events = [dict(e) for e in events if e["available_ts"] < cut_ts]
    # 注入大量极端未来事件（巨额买入 + 重述雷）
    for idx, sym in enumerate(symbols):
        tampered_events.append(
            {
                "symbol": sym,
                "form_type": "4",
                "filed_date": iso_days[cut - 1],
                "available_date": iso_days[cut],
                "available_ts": timestamps[cut],
                "event_type": "INSIDER_OPEN_BUY" if idx % 2 == 0 else "RESTATEMENT",
                "polarity": 1.0 if idx % 2 == 0 else -0.9,
                "confidence": 0.95,
                "net_insider_usd": 50_000_000.0 if idx % 2 == 0 else None,
            }
        )

    res_tampered = run_sec_event_alpha_backtest(
        tampered_panel,
        tampered_events,
        min_required_events=15,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    assert res_tampered["ok"] is True

    w_base = res_base["target_weights_history"][:cut]
    w_tamp = res_tampered["target_weights_history"][:cut]
    r_base = np.asarray(res_base["net_returns_series"][:cut], dtype=np.float64)
    r_tamp = np.asarray(res_tampered["net_returns_series"][:cut], dtype=np.float64)

    assert float(np.max(np.abs(w_base - w_tamp))) == 0.0
    assert float(np.max(np.abs(r_base - r_tamp))) == 0.0


def test_sec_event_alpha_full_audit_constraints_negative_exclusion_and_stress() -> None:
    symbols = ("AAPL", "MSFT", "NVDA", "AMZN", "META", "AMD", "AVGO", "JPM")
    panel, timestamps, iso_days = _make_synthetic_tradfi_panel(symbols=symbols, n_bars=240)
    events = _make_synthetic_events(symbols, timestamps, iso_days)

    res = run_sec_event_alpha_backtest(
        panel,
        events,
        hold_bars=20,
        min_required_events=20,
        run_pbo_audit=True,
        run_stress_2x=True,
        n_trials_audit=14,
    )
    assert res["ok"] is True
    assert res["status"] == "READY"
    assert res["strategy_preset"] == "sec_event_pead_insider"
    assert res["strategy_family"] == "SEC_EVENT_ALPHA"
    assert res["db_market"] == "tradfi"
    assert res["fee_bps_one_way"] == pytest.approx(1.5)
    assert res["triggered_signals"] > 0

    w_hist: np.ndarray = res["target_weights_history"]
    assert w_hist.shape == (240, len(symbols))
    # 严格纯多头、单票 <= 0.20、总敞口 <= 1.0
    assert float(np.min(w_hist)) >= 0.0
    assert float(np.max(w_hist)) <= 0.20 + 1e-9
    assert float(np.max(np.sum(w_hist, axis=1))) <= 1.0 + 1e-9

    # 四重机构防过拟合审计字段完整同构
    assert res["cscv_pbo"]["ok"] is True
    assert res["cscv_pbo"]["n_variants"] == 9
    assert 0.0 <= float(res["cscv_pbo"]["pbo"]) <= 1.0
    assert res["dsr"]["n_trials"] == 14
    assert 0.0 <= float(res["dsr"]["dsr_prob"]) <= 1.0
    assert res["stress_2x"]["effective_fee_bps"] == pytest.approx(3.0)
    # 2x 摩擦压测净收益严格不高于 1x 基准
    assert float(res["stress_2x"]["full_net_return_pct"]) <= float(res["summary"]["full_net_return_pct"]) + 1e-9
    assert len(res["net_returns_series"]) == 240
    assert len(res["timestamps_series"]) == 240


def test_sec_event_alpha_negative_exclusion_and_earnings_release_confirmation() -> None:
    # 验证：(1) 过去 10 日内出现 RESTATEMENT 屏蔽 8-K 入场；(2) EARNINGS_RELEASE 仅在次日收益 > 0 时触发
    panel, timestamps, _iso_days = _make_synthetic_tradfi_panel(symbols=("AAPL", "MSFT"), n_bars=90)
    # 精确控制 AAPL bar 40 收益为负 (-3%)，MSFT bar 40 收益为正 (+4%)
    panel["AAPL"][40]["c"] = panel["AAPL"][39]["c"] * 0.97
    panel["MSFT"][40]["c"] = panel["MSFT"][39]["c"] * 1.04

    events = [
        # AAPL: bar 40 财报发布但次日收跌 -> 不得入场
        {
            "symbol": "AAPL",
            "form_type": "8-K",
            "available_ts": timestamps[40],
            "event_type": "EARNINGS_RELEASE",
            "polarity": 0.2,
            "confidence": 0.7,
        },
        # MSFT: bar 40 财报发布且次日收涨 -> 确认正向 PEAD 惊喜并入场！
        {
            "symbol": "MSFT",
            "form_type": "8-K",
            "available_ts": timestamps[40],
            "event_type": "EARNINGS_RELEASE",
            "polarity": 0.2,
            "confidence": 0.7,
        },
        # AAPL: bar 55 出现 RESTATEMENT，bar 58 出现 BUYBACK（在 10 日屏蔽窗内 -> 必须屏蔽！）
        {
            "symbol": "AAPL",
            "form_type": "8-K",
            "available_ts": timestamps[55],
            "event_type": "RESTATEMENT",
            "polarity": -0.9,
            "confidence": 0.9,
        },
        {
            "symbol": "AAPL",
            "form_type": "8-K",
            "available_ts": timestamps[58],
            "event_type": "BUYBACK",
            "polarity": 0.6,
            "confidence": 0.8,
        },
    ]

    res = run_sec_event_alpha_backtest(
        panel,
        events,
        hold_bars=10,
        min_required_events=4,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    assert res["ok"] is True
    sym_idx = {s: i for i, s in enumerate(res["symbols"])}
    w = res["target_weights_history"]

    # bar 40..49：AAPL 因次日收跌不入场，MSFT 因次日收涨入场且满 10 根 bar 后退出
    assert float(w[40, sym_idx["AAPL"]]) == 0.0
    assert float(w[40, sym_idx["MSFT"]]) > 0.0
    assert float(w[49, sym_idx["MSFT"]]) > 0.0
    assert float(w[50, sym_idx["MSFT"]]) == 0.0

    # bar 58：AAPL 处于 RESTATEMENT 10 日避险期内，BUYBACK 被严格屏蔽
    assert float(w[58, sym_idx["AAPL"]]) == 0.0
    assert float(w[59, sym_idx["AAPL"]]) == 0.0
    assert math.isfinite(float(res["summary"]["full_net_return_pct"]))


def test_sec_event_alpha_inverse_vol_weighting_and_single_name_cap() -> None:
    # 7 只不同波动率标的同日触发，验证 1/vol_20 逆波加权（低波权重 > 高波权重）、单票 <= 0.20、总敞口 <= 1.0
    symbols = ("LOW1", "LOW2", "MID1", "MID2", "HIGH1", "HIGH2", "HIGH3")
    panel, timestamps, _iso_days = _make_synthetic_tradfi_panel(symbols=symbols, n_bars=90)
    events = [
        {
            "symbol": sym,
            "form_type": "8-K",
            "available_ts": timestamps[40],
            "event_type": "BUYBACK",
            "polarity": 0.6,
            "confidence": 0.8,
        }
        for sym in symbols
    ]
    res = run_sec_event_alpha_backtest(
        panel,
        events,
        hold_bars=10,
        min_required_events=7,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    assert res["ok"] is True
    sym_idx = {s: i for i, s in enumerate(res["symbols"])}
    w40 = res["target_weights_history"][40]
    assert float(np.sum(w40)) == pytest.approx(1.0, abs=1e-6)
    assert float(np.max(w40)) <= 0.20 + 1e-9
    # LOW1 波动率远低于 HIGH3，逆波权重严格大于 HIGH3
    assert float(w40[sym_idx["LOW1"]]) > float(w40[sym_idx["HIGH3"]])

