"""行情数据、1 分钟 K 线窗口管理与点时数据防未来函数门禁。"""

from __future__ import annotations

from quant_system.data.pit_guard import (
    OutOfRange,
    SAMPLE_END,
    assert_payload_dates,
    ensure_csv_dates,
    ensure_glob_max,
    ensure_parquet_max,
    reject_holdout,
    require_on_or_before,
)

__all__ = [
    "OutOfRange",
    "SAMPLE_END",
    "assert_payload_dates",
    "ensure_csv_dates",
    "ensure_glob_max",
    "ensure_parquet_max",
    "reject_holdout",
    "require_on_or_before",
]
