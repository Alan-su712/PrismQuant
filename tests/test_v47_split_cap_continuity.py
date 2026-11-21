"""拆股日市值连续性。

以后的策略只要用「后复权收盘价 × 申报股数 × 申报期末之后的拆股乘积」，
就应该通过这些断言。断言看的是市值会不会在拆股日跳出拆股倍数，不看收益高低。
价格只读到 2024-12-31。
"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(r"F:\AI Quant")
sys.path.append(str(ROOT / ".runtime" / "audit-venv" / "Lib" / "site-packages"))

V47_PATH = ROOT / "research" / "experiments" / "v47_fcf_yield_momentum" / "run_backtest.py"
spec = importlib.util.spec_from_file_location("v47_run_backtest", V47_PATH)
v47 = importlib.util.module_from_spec(spec)
sys.modules["v47_run_backtest"] = v47
spec.loader.exec_module(v47)

# 已知拆股。日期是公告里的除权月，测试在该月附近寻找档案里的比率。
KNOWN_SPLITS = (
    ("AAPL", date(2020, 8, 1), date(2020, 8, 31), 4.0),
    ("TSLA", date(2020, 8, 1), date(2020, 8, 31), 5.0),
    ("TSLA", date(2022, 8, 1), date(2022, 8, 31), 3.0),
    ("AMZN", date(2022, 6, 1), date(2022, 6, 30), 20.0),
    ("GOOGL", date(2022, 7, 1), date(2022, 7, 31), 20.0),
    ("NVDA", date(2021, 7, 1), date(2021, 7, 31), 4.0),
    ("NVDA", date(2024, 6, 1), date(2024, 6, 30), 10.0),
)


def load_cases():
    import duckdb
    import pandas as pd

    prices = str(v47.base.DATA_DIR / "prices.parquet")
    connection = duckdb.connect()
    frame = connection.execute(
        """
        SELECT upper(ticker) AS ticker, CAST(date AS DATE) AS day, close, stock_splits
        FROM read_parquet(?)
        WHERE date <= DATE '2024-12-31' AND close > 0
          AND upper(ticker) IN ('AAPL', 'TSLA', 'AMZN', 'GOOGL', 'NVDA')
        """,
        [prices],
    ).df()
    connection.close()
    frame["ticker"] = frame["ticker"].map(v47.base.normalize_symbol)
    frame["day"] = pd.to_datetime(frame["day"]).dt.date
    return frame


def cap_on(close: float, shares: float, factor: float) -> float:
    return close * shares * factor


class SplitCapContinuityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.frame = load_cases()
        cls.suffix, _ = v47.load_split_suffix()

    def test_known_splits_do_not_jump_market_cap(self):
        shares = 1_000_000_000.0
        checks = []
        for ticker, start, end, expected in KNOWN_SPLITS:
            with self.subTest(ticker=ticker, start=start, expected=expected):
                rows = self.frame[self.frame["ticker"] == ticker].sort_values("day")
                window = rows[(rows["day"] >= start) & (rows["day"] <= end)]
                splits = window[window["stock_splits"].notna() & (window["stock_splits"] > 1.01)]
                self.assertFalse(splits.empty, f"{ticker} 在 {start} 至 {end} 没有找到大于 1 的拆股记录")
                ratio = float(splits.iloc[0]["stock_splits"])
                split_day = splits.iloc[0]["day"]
                self.assertAlmostEqual(ratio, expected, delta=expected * 0.02)
                before = rows[rows["day"] < split_day].iloc[-1]
                after = rows[rows["day"] >= split_day].iloc[0]
                share_end = split_day - timedelta(days=400)
                factor = v47.suffix_product_after(self.suffix, ticker, share_end)
                before_cap = cap_on(float(before["close"]), shares, factor)
                after_cap = cap_on(float(after["close"]), shares, factor)
                cap_ratio = after_cap / before_cap
                close_ratio = float(after["close"]) / float(before["close"])
                self.assertAlmostEqual(cap_ratio, close_ratio, places=8)
                self.assertLess(abs(cap_ratio - 1.0), 0.40, f"{ticker} {split_day} 市值比 {cap_ratio:.3f} 不像单日涨跌")
                self.assertGreater(abs(cap_ratio - ratio) / ratio, 0.50, f"{ticker} {split_day} 市值跳变接近拆股倍数 {ratio}")
                checks.append((ticker, split_day.isoformat()))
        print(f"RANGE_CHECKS {len(checks)} {checks}")
        self.assertGreater(len(checks), 0)


if __name__ == "__main__":
    unittest.main()
