"""日线研究专用。用已结算的多头组合贡献选择候选，不写入交易端。"""
from collections import defaultdict

import numpy as np

from quant_system.research_os.cta_engine import _estimate_lw_cov
from quant_system.research_os.factor_lab import PRESET_FACTORS, compile_and_eval_panel_factor
from quant_system.research_os.nested_validation import GAP, _play, _slice, metrics
from quant_system.research_os.panel_alpha_algebra import (
    _cs_spearman_row, build_aligned_feature_panel, cs_rank_masked, verify_formula_prefix_invariance,
)
from quant_system.research_os.purged_validation import diebold_mariano_paired_test

LIBRARY = {p["id"]: p["formula"] for p in PRESET_FACTORS}
LIBRARY.update({f"smooth_{k}": f"ts_ema({v}, 5)" for k, v in LIBRARY.items()})
BUDGET = 13
# 归一化排名在零附近相消时，浮点尾差不能决定交易方向。
_RANK_ATOL = 8 * np.finfo(np.float64).eps


def lag_curve(days, points):
    """日终曲线最早从下一交易日使用。缺少前一日观测时不启用附加项。"""
    known = {}
    for day, near, far in points:
        if day in known:
            raise ValueError("波动率日期重复")
        known[day] = 0.0
        if near is not None and far is not None and np.isfinite([near, far]).all() and min(near, far) > 0:
            known[day] = float(np.clip(5 * (near / far - 1), -1, 1))
    if any(a >= b for a, b in zip(days, days[1:])):
        raise ValueError("基金日历逆序或重复")
    return np.array([0.0] + [known.get(day, 0.0) for day in days[:-1]])


class Memory:
    """每折新建。只累计不重叠的已结算窗口，不把旧收益按访问次数重复记账。"""

    def __init__(self, mode):
        if mode not in ("rank", "single", "curve", "veto", "earned"):
            raise ValueError("未登记的记忆模式")
        self.mode = mode
        self.generation = 0
        self.last = -1
        self.receipts = defaultdict(list)
        self.paused = set()

    def estimate(self, key):
        series = self.receipts.get(key)
        return float(np.mean(series)) if series else 0.0

    def batch(self):
        queue = list(LIBRARY)
        if len(queue) != 26 or len(set(LIBRARY.values())) != 26:
            raise ValueError("候选集合发生变化")
        offset = 7 * self.generation % len(queue)
        queue = queue[offset:] + queue[:offset]
        rest = queue[4:]
        if self.mode == "veto":
            rest.sort(key=lambda k: k in self.paused)
        if self.mode == "earned":
            rest.sort(key=self.estimate, reverse=True)
        return queue[:4] + rest[:BUDGET-4]

    def settle(self, start, end, scores):
        if start <= self.last or start >= end:
            raise ValueError("结算窗口逆序、重复或重叠")
        ids = self.batch()
        if set(scores) != set(ids) or not np.isfinite(list(scores.values())).all():
            raise ValueError("缺少实际评估、混入额外候选或分数无效")
        if self.mode == "earned":
            for key in ids:
                self.receipts[key].append(scores[key])
            ranked = {k: self.estimate(k) for k in ids}
        else:
            ranked = scores
        if self.mode == "veto":
            self.paused = {k for k in ids if scores[k] <= 0}
        self.last = end
        self.generation += 1
        best = max(ids, key=ranked.get)
        return best, ranked[best]


def directional_consensus(parent, child):
    """仅同向且非零的持仓有调仓资格，保留祖代已排除的标的。"""
    neutral = (np.abs(parent) <= _RANK_ATOL) | (np.abs(child) <= _RANK_ATOL)
    return np.ma.masked_where(neutral | (parent * child <= 0), (parent + child) / 2)


def adjust(weights, signal, cov):
    """在已持有资产之间调整。方差增量为 2x d'Σw + x² d'Σd。"""
    delta = np.zeros_like(weights, dtype=float)
    active = np.flatnonzero((weights > 0) & ~np.ma.getmaskarray(signal))
    if len(active) < 2:
        return delta
    scores = np.ma.getdata(signal)[active]
    low, high = scores.min(), scores.max()
    if high - low <= _RANK_ATOL:
        return delta
    lo = active[np.argmax(scores <= low + _RANK_ATOL)]
    hi = active[np.argmax(scores >= high - _RANK_ATOL)]
    if signal[hi] - signal[lo] <= _RANK_ATOL:
        return delta
    d = cov[hi] - cov[lo]
    cap = -2 * float(d @ weights) / max(float(d[hi] - d[lo]), 1e-14)
    size = max(0.0, min(0.10 * weights.sum(), weights[lo], weights.max()-weights[hi], cap))
    delta[lo], delta[hi] = -size, size
    return delta


class Window:
    """物理截取至结算日。候选共享同一基线、调仓时钟与风险模型。"""

    def __init__(self, panel, axis, fit, curve, recipe):
        if recipe["rebalance_bars"] != 10 or len(axis) != len(curve) or fit < 60:
            raise ValueError("调仓时钟或数据对齐错误")
        history = _slice(panel, axis[0], axis[-1])
        if any(not np.array_equal([b["t"] for b in bars], axis) for bars in history.values()):
            raise ValueError("固定基金池缺失或错位")
        self.start = fit + GAP
        self.base = _play(history, recipe, [], 0.0, 0.45, "tradfi", "1d", fit, axis)
        self.bundle = build_aligned_feature_panel(history, market="tradfi", interval="1d",
                                                  include_buy_duration=True)
        self.cols = [self.bundle.symbols.index(sym) for sym in history]
        self.close = self.bundle.fields["close"][:, self.cols]
        self.ret = np.zeros_like(self.close)
        self.ret[1:] = self.close[1:] / self.close[:-1] - 1
        self.cov = [_estimate_lw_cov(self.ret[t-61:t-1], len(history))
                    for t in range(self.start, len(axis))]
        vol = np.zeros_like(self.close)
        for t in range(60, len(axis)):
            vol[t] = self.ret[t-59:t+1].std(axis=0)
        self.external = curve[:, None] * cs_rank_masked(vol)
        self.cache = {}

    def signal(self, key, external=False):
        if key not in self.cache:
            raw = compile_and_eval_panel_factor(LIBRARY[key], self.bundle)
            self.cache[key] = np.nan_to_num(cs_rank_masked(raw[:, self.cols]), nan=0.0)
        x = self.cache[key]
        return x - self.external if external else x

    def rank_score(self, x):
        price = self.close[self.start:]
        y = price[4:] / price[:-4] - 1
        return float(np.mean([_cs_spearman_row(row, target) for row, target in zip(x[self.start:-4], y)]))

    def replay(self, x):
        base = self.base
        w = base["weights"]
        if x.shape != self.close.shape or not np.isfinite(np.ma.getdata(x)).all():
            raise ValueError("信号无法执行")
        change = np.zeros_like(w)
        for i, (today, cov) in enumerate(zip(w, self.cov)):
            t = self.start + i
            if i == 0 or (t - 26) % 10 == 0:
                if i + 10 < len(w):
                    change[i] = adjust(today, x[t-2], cov)
            elif np.array_equal(today, w[i-1]):
                carried = today + change[i-1]
                if carried @ cov @ carried <= today @ cov @ today + 1e-14:
                    change[i] = change[i-1]
        actual = w + change
        if (actual.min() < -1e-12 or np.any(np.abs(change.sum(axis=1)) > 1e-12)
                or np.any(actual.max(axis=1) > w.max(axis=1) + 1e-12)
                or any(a @ c @ a > b @ c @ b + 1e-12 for a, b, c in zip(actual, w, self.cov))
                or actual[-1].any()):
            raise ValueError("多头、总仓位、单项上限、风险或结算约束失效")
        turnover = np.abs(np.diff(change, axis=0, prepend=np.zeros_like(w[:1]))).sum(axis=1)
        slip = turnover * base["taker_slippage"]
        gross = np.r_[0.0, (change[:-1] * self.ret[self.start+1:]).sum(axis=1)]
        net = gross - turnover * 0.0005 - slip
        return dict(returns=base["returns"]+net, weights=actual, turnover=base["turnover"]+turnover,
                    slippage=base["slippage"]+slip, net=net, stress=net-slip)


def verify_library(window):
    for formula in LIBRARY.values():
        check = verify_formula_prefix_invariance(formula, window.bundle, check_points=(120, 191, 251))
        if not check["passed"]:
            raise ValueError("非因果候选禁止进入试验")


def discover(window, book):
    if book.last >= window.base["timestamps"][0]:
        raise ValueError("禁止重复评价已入账日期")
    scores, net, stress = {}, {}, {}
    for key in book.batch():
        x = window.signal(key, book.mode == "curve")
        r = window.replay(x)
        net[key] = float(r["net"].mean())
        stress[key] = float(r["stress"].mean())
        scores[key] = window.rank_score(x) if book.mode == "rank" else stress[key]
    ts = window.base["timestamps"]
    key, score = book.settle(int(ts[0]), int(ts[-1]), scores)
    return dict(start=int(ts[0]), end=int(ts[-1]), scores=scores, choice=key, score=score,
                net=net[key], stress=stress[key], generation=book.generation)


def audit(window, choice, mode):
    """独立训练尾段仅裁决一次，不更新候选顺序或已结算记忆。"""
    if choice["end"] >= window.base["timestamps"][0]:
        raise ValueError("发现和审核窗口重叠")
    base = window.base
    run = window.replay(window.signal(choice["choice"], mode == "curve"))
    a, b = metrics(run["returns"], 252), metrics(base["returns"], 252)
    stress = metrics(run["returns"] - run["slippage"], 252)["return_pct"]
    stress -= metrics(base["returns"] - base["slippage"], 252)["return_pct"]
    changed = int(np.any(abs(run["weights"]-base["weights"]) > 1e-10, axis=1).sum())
    p = diebold_mariano_paired_test(-base["returns"], -run["returns"]).get("p_value", 1.0)
    checks = dict(discovery=min(choice["score"], choice["net"], choice["stress"]) > 0,
                  net=a["return_pct"] > b["return_pct"], sharpe=a["sharpe"] > b["sharpe"],
                  risk=a["drawdown_pct"] <= b["drawdown_pct"], stress=stress > 0,
                  exposure=changed >= 10, significance=p < 0.05/(5*BUDGET))
    return dict(passed=all(checks.values()), failed=[k for k, v in checks.items() if not v],
                p_value=p, changed=changed, net_delta=a["return_pct"]-b["return_pct"],
                stress_delta=stress, dd_delta=a["drawdown_pct"]-b["drawdown_pct"])
