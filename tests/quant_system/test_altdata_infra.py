"""SEC Form 4 点时防未来函数索引与 8-K 文本解析单元测试。"""

from __future__ import annotations

from datetime import date

import pandas as pd

from quant_system.altdata.sec_8k_reader import parse_deepseek_8k_json, strip_html_text
from quant_system.altdata.sec_form4 import PitForm4Index


def test_pit_form4_index_strictly_excludes_same_day_and_future_filings() -> None:
    df = pd.DataFrame([
        # Past buy within 90d window (CEO)
        {"filing_date": date(2024, 5, 10), "issuer_cik": "0000320193", "symbol": "AAPL",
         "trans_code": "P", "owner_cik": "0000000001", "is_csuite": True, "dollar_value": 500_000.0},
        # Second distinct insider buy within 90d
        {"filing_date": date(2024, 5, 20), "issuer_cik": "0000320193", "symbol": "AAPL",
         "trans_code": "P", "owner_cik": "0000000002", "is_csuite": False, "dollar_value": 250_000.0},
        # Same-day filing -> MUST be excluded when as_of == 2024-05-31
        {"filing_date": date(2024, 5, 31), "issuer_cik": "0000320193", "symbol": "AAPL",
         "trans_code": "P", "owner_cik": "0000000003", "is_csuite": False, "dollar_value": 9_000_000.0},
        # Future filing -> MUST be excluded
        {"filing_date": date(2024, 6, 5), "issuer_cik": "0000320193", "symbol": "AAPL",
         "trans_code": "S", "owner_cik": "0000000004", "is_csuite": True, "dollar_value": 5_000_000.0},
    ])
    idx = PitForm4Index(df)
    n_buyers, buy_dol, sell_dol, net_ratio, csuite = idx.features_asof("0000320193", date(2024, 5, 31), lookback_days=90)
    assert n_buyers == 2
    assert buy_dol == 750_000.0
    assert sell_dol == 0.0
    assert net_ratio == 1.0
    assert csuite is True

    # On 2024-06-01, the 2024-05-31 filing becomes visible
    n2, b2, _, _, _ = idx.features_asof("0000320193", date(2024, 6, 1), lookback_days=90)
    assert n2 == 3
    assert b2 == 9_750_000.0


def test_sec_8k_html_strip_and_json_parser() -> None:
    raw = "<html><head><style>.x{}</style></head><body><p>Item 2.02 &amp; Guidance raised 15%.</p></body></html>"
    assert strip_html_text(raw) == "Item 2.02 & Guidance raised 15%."

    parsed = parse_deepseek_8k_json('```json\n{"risk_light": "YELLOW", "guidance": "down", "summary_cn": "指引下调"}\n```')
    assert parsed == {"risk_light": "yellow", "guidance": "down", "summary_cn": "指引下调"}
    fallback = parse_deepseek_8k_json("not json")
    assert fallback["risk_light"] == "yellow"
