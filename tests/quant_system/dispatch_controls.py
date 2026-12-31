"""给调度接线测试提供固定的正、负对照。无真实市场数据。"""
import math

import numpy as np

from quant_system.research_os.cta_engine import _bars_per_year, _segment_metrics


def hourly_control(panel, index):
    # 按实际输入时间生成等长收益。日间变化和日内变化只取决于当前时间。
    ts = np.array([bar["t"] for bar in next(iter(panel.values()))])
    n = len(ts)
    cut = int(.8 * n)
    step = math.ceil((n - 26) / 280)
    hour = ts // 3600
    daily = np.sin((hour // 24 + index) * np.pi / 2)
    hourly = np.sin((hour + index) * np.pi / 3)
    r = (.0006 if index == 0 else -.0002) + .0023 * daily + .005 * hourly
    equity = np.cumprod(1 + r[26:])
    weights = .30 + .02 * (hour % 2)
    turnover = np.abs(np.diff(weights, prepend=0.))
    marks = sorted({*range(26, n, step), n - 1})

    def metrics(start, end):
        return _segment_metrics(r[start:end], turnover[start:end], "1h", market="tradfi", timestamps=ts[start:end])

    return {
        "ok": True, "total_bars": n, "bars_per_year": _bars_per_year("1h", market="tradfi"),
        "curves": [
            {"t": int(ts[i]), "is_oos": i >= cut, "hifi_eq": float(equity[i-26]),
             "hifi_ret": float(r[i]), "hifi_turn": float(turnover[(marks[j-1]+1 if j else 26):i+1].sum())}
            for j, i in enumerate(marks)
        ],
        "oos_bar_returns": r[cut:].tolist(), "oos_bar_turnover": turnover[cut:].tolist(),
        "oos_bar_positions": weights[cut:].tolist(),
        "stage_b_in_sample_80": metrics(26, cut), "stage_b_oos_20": metrics(cut, n),
        "stage_b_hifi_full": metrics(26, n), "oos_audit": {"passed_oos_gate": index == 0},
        "three_tier_bridge": {},
        "latest_sim_allocation": [{"symbol": next(iter(panel)), "side": "LONG", "weight_pct": 30.0}],
    }
