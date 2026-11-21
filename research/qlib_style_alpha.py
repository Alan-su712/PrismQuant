# One run, spec fixed before any result.
#
# Taken from Microsoft Qlib's published Alpha158 + Topk idea
# (examples/benchmarks/LightGBM/workflow_config_lightgbm_Alpha158.yaml):
# features known at the close, label is the return from the next close to the
# close after that, and the book buys the highest scores instead of shorting.
# LightGBM is not installed here. The tree is sklearn
# HistGradientBoostingRegressor with the same fixed settings as the earlier
# daily walk-forward: depth 3, 100 trees, learning rate 0.05, leaf 50, L2 1.
# Those tree settings are not Qlib's CSI300-tuned LightGBM numbers, and they
# are not searched on this sample.
#
# Universe: SPY QQQ IWM AAPL IBM BAC. Each day, long the two highest scores
# that are positive, 0.45 each. Otherwise that slot is cash.
# Refit every 63 trading days on an expanding window. Training labels must
# already be finished, so the return being earned is not in the fit.
# Minimum history: 60 feature days plus 504 training days.
# A name that enters or leaves pays 1 basis point of its weight.
# VWAP is (high+low+close)/3 because the local bars have no exchange VWAP.
# Scorecard is out of sample only, through 2026-10-20, against QQQ buy-and-hold
# on the same dates.

import json
import zipfile
from datetime import datetime, date
from pathlib import Path

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

DATA = Path(r"F:\AI Quant\Lean\Data\equity\usa")
OUT = Path(r"F:\AI Quant\research\qlib_style_alpha_result.json")
END = date(2026, 10, 20)
TICKERS = ["spy", "qqq", "iwm", "aapl", "ibm", "bac"]
WINDOWS = (5, 10, 20, 30, 60)
FEATURE_DAYS = 60
MIN_TRAIN_DAYS = 504
REFIT_EVERY = 63
TOPK = 2
SLOT = 0.45
COST = 0.0001


def load_scale(ticker):
    rows = []
    path = DATA / "factor_files" / f"{ticker}.csv"
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        parts = line.split(",")
        day = datetime.strptime(parts[0], "%Y%m%d").date()
        rows.append((day, float(parts[1]) * float(parts[2])))
    rows.sort()
    return rows


def scale_on(rows, day):
    factor = 1.0
    for row_day, scale in reversed(rows):
        if row_day < day:
            break
        factor = scale
    return factor


def load_bars(ticker):
    factors = load_scale(ticker)
    path = DATA / "daily" / f"{ticker}.zip"
    with zipfile.ZipFile(path) as archive:
        text = archive.read(archive.namelist()[0]).decode("utf-8", errors="replace")
    days, opn, high, low, close, volume = [], [], [], [], [], []
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split(",")
        day = datetime.strptime(parts[0][:8], "%Y%m%d").date()
        if day > END:
            continue
        scale = scale_on(factors, day)
        days.append(day)
        opn.append(float(parts[1]) / 10000.0 * scale)
        high.append(float(parts[2]) / 10000.0 * scale)
        low.append(float(parts[3]) / 10000.0 * scale)
        close.append(float(parts[4]) / 10000.0 * scale)
        volume.append(float(parts[5]))
    return days, np.asarray(opn), np.asarray(high), np.asarray(low), np.asarray(close), np.asarray(volume)


def build_panel():
    series = {}
    for ticker in TICKERS:
        days, opn, high, low, close, volume = load_bars(ticker)
        series[ticker] = {
            day: (opn[i], high[i], low[i], close[i], volume[i]) for i, day in enumerate(days)
        }
        print(f"loaded {ticker} {days[0]} -> {days[-1]} n {len(days)}", flush=True)
    calendar = None
    for ticker in TICKERS:
        own = set(series[ticker])
        calendar = own if calendar is None else calendar & own
    calendar = sorted(calendar)
    n = len(calendar)
    k = len(TICKERS)
    opn = np.zeros((n, k))
    high = np.zeros((n, k))
    low = np.zeros((n, k))
    close = np.zeros((n, k))
    volume = np.zeros((n, k))
    for i, day in enumerate(calendar):
        for j, ticker in enumerate(TICKERS):
            bar = series[ticker][day]
            opn[i, j], high[i, j], low[i, j], close[i, j], volume[i, j] = bar
    return calendar, opn, high, low, close, volume


def kbar(o, h, l, c):
    span = h - l
    up = h - np.maximum(o, c)
    down = np.minimum(o, c) - l
    safe_o = np.where(o > 0, o, np.nan)
    safe_span = np.where(np.abs(span) > 1e-12, span, np.nan)
    return np.column_stack(
        [
            (c - o) / safe_o,
            span / safe_o,
            (c - o) / safe_span,
            up / safe_o,
            up / safe_span,
            down / safe_o,
            down / safe_span,
            (2 * c - h - l) / safe_o,
            (2 * c - h - l) / safe_span,
        ]
    )


def window_block(h, l, c, v, d):
    n = len(c)
    out = np.full((n, 29), np.nan)
    logv = np.log(v + 1.0)
    ret = np.full(n, np.nan)
    ret[1:] = c[1:] / c[:-1] - 1.0
    vchg = np.full(n, np.nan)
    good_v = (v[1:] > 0) & (v[:-1] > 0)
    vchg[1:] = np.where(good_v, v[1:] / np.where(v[:-1] > 0, v[:-1], np.nan), np.nan)
    log_vchg = np.log(np.abs(vchg) + 1.0)
    x = np.arange(d, dtype=float)
    x_var = np.var(x)
    for i in range(d, n):
        sl = slice(i - d + 1, i + 1)
        cc = c[sl]
        if np.any(cc <= 0) or c[i] <= 0:
            continue
        hh = h[sl]
        ll = l[sl]
        vv = v[sl]
        price = c[i]
        slope = np.cov(x, cc, bias=True)[0, 1] / x_var
        intercept = np.mean(cc) - slope * np.mean(x)
        fitted = intercept + slope * x
        resid = cc - fitted
        ss_tot = np.sum((cc - np.mean(cc)) ** 2)
        rsqr = 1.0 - np.sum(resid ** 2) / ss_tot if ss_tot > 0 else 0.0
        hi = np.max(hh)
        lo = np.min(ll)
        order_high = int(np.argmax(hh))
        order_low = int(np.argmin(ll))
        rets = ret[sl]
        valid_ret = np.isfinite(rets)
        up = rets > 0
        down = rets < 0
        abs_move = np.abs(rets)
        abs_sum = np.nansum(abs_move)
        vdiff = np.diff(vv, prepend=vv[0])
        vdiff[0] = 0.0
        vabs = np.abs(vdiff)
        vabs_sum = np.sum(vabs)
        corr_cv = _corr(cc, logv[sl])
        cord = _corr(rets, log_vchg[sl])
        wave = np.abs(rets) * vv
        wave_mean = np.nanmean(wave)
        out[i] = [
            c[i - d] / price,
            np.mean(cc) / price,
            np.std(cc, ddof=1) / price,
            slope / price,
            rsqr,
            resid[-1] / price,
            hi / price,
            lo / price,
            np.quantile(cc, 0.8) / price,
            np.quantile(cc, 0.2) / price,
            np.mean(cc <= price),
            (price - lo) / (hi - lo) if hi > lo else 0.0,
            (d - 1 - order_high) / d,
            (d - 1 - order_low) / d,
            (order_high - order_low) / d,
            corr_cv,
            cord,
            np.mean(up[valid_ret]) if valid_ret.any() else np.nan,
            np.mean(down[valid_ret]) if valid_ret.any() else np.nan,
            (np.mean(up[valid_ret]) - np.mean(down[valid_ret])) if valid_ret.any() else np.nan,
            np.nansum(np.where(up, rets, 0.0)) / abs_sum if abs_sum > 0 else 0.0,
            np.nansum(np.where(down, -rets, 0.0)) / abs_sum if abs_sum > 0 else 0.0,
            0.0,
            np.mean(vv) / vv[-1] if vv[-1] > 0 else np.nan,
            np.std(vv, ddof=1) / vv[-1] if vv[-1] > 0 else np.nan,
            np.nanstd(wave, ddof=1) / wave_mean if wave_mean and wave_mean > 0 else np.nan,
            np.sum(np.where(vdiff > 0, vdiff, 0.0)) / vabs_sum if vabs_sum > 0 else 0.0,
            np.sum(np.where(vdiff < 0, -vdiff, 0.0)) / vabs_sum if vabs_sum > 0 else 0.0,
            0.0,
        ]
        out[i, 22] = out[i, 20] - out[i, 21]
        out[i, 28] = out[i, 26] - out[i, 27]
    return out


def _corr(a, b):
    mask = np.isfinite(a) & np.isfinite(b)
    if mask.sum() < 3:
        return np.nan
    if np.std(a[mask]) == 0 or np.std(b[mask]) == 0:
        return 0.0
    return float(np.corrcoef(a[mask], b[mask])[0, 1])


def features_for_ticker(opn, high, low, close, volume):
    parts = [kbar(opn, high, low, close)]
    vwap = (high + low + close) / 3.0
    safe_c = np.where(close > 0, close, np.nan)
    parts.append(np.column_stack([opn / safe_c, high / safe_c, low / safe_c, vwap / safe_c]))
    for window in WINDOWS:
        parts.append(window_block(high, low, close, volume, window))
    return np.column_stack(parts)


def fit_model(train_x, train_y):
    model = HistGradientBoostingRegressor(
        loss="squared_error",
        learning_rate=0.05,
        max_iter=100,
        max_depth=3,
        min_samples_leaf=50,
        l2_regularization=1.0,
        random_state=0,
    )
    model.fit(train_x, train_y)
    return model


def path_stats(days, curve, start_index, end_index):
    equity = curve[-1]
    peak = 1.0
    max_dd = 0.0
    for value in curve:
        if value > peak:
            peak = value
        drawdown = value / peak - 1.0
        if drawdown < max_dd:
            max_dd = drawdown
    years = (days[end_index] - days[start_index]).days / 365.25
    cagr = None if equity <= 0 or years <= 0 else equity ** (1.0 / years) - 1.0
    return {
        "start": days[start_index].isoformat(),
        "end": days[end_index].isoformat(),
        "years": years,
        "cagr": cagr,
        "max_drawdown": max_dd,
        "multiple": equity,
    }


def main():
    print("spec qlib-style alpha158 top2 long-only hgb depth3 refit 63", flush=True)
    calendar, opn, high, low, close, volume = build_panel()
    qqq_index = TICKERS.index("qqq")
    spy_index = TICKERS.index("spy")
    spy_map = {calendar[i]: close[i, spy_index] for i in range(len(calendar))}
    print(f"SPY 2006-01-03 adjusted {spy_map.get(date(2006, 1, 3))}", flush=True)
    n, k = close.shape
    feat = np.full((n, k, 9 + 4 + 29 * len(WINDOWS)), np.nan)
    for j in range(k):
        feat[:, j, :] = features_for_ticker(opn[:, j], high[:, j], low[:, j], close[:, j], volume[:, j])
        print(f"features {TICKERS[j]}", flush=True)
    forward = np.full((n, k), np.nan)
    for i in range(n - 2):
        base = close[i + 1]
        nxt = close[i + 2]
        good = (base > 0) & (nxt > 0)
        forward[i, good] = nxt[good] / base[good] - 1.0

    day_x, day_y = [], []
    for j in range(n):
        mask = np.isfinite(feat[j]).all(axis=1) & np.isfinite(forward[j])
        day_x.append(feat[j, mask])
        day_y.append(forward[j, mask])

    first_test = FEATURE_DAYS + MIN_TRAIN_DAYS
    equity = 1.0
    curve = []
    held = {}
    ics = []
    invested = 0
    model = None
    block_start = None
    last_i = first_test
    for i in range(first_test, n - 2):
        last_i = i
        if model is None or i - block_start >= REFIT_EVERY:
            block_start = i
            train_x = np.concatenate(day_x[FEATURE_DAYS : i - 1])
            train_y = np.concatenate(day_y[FEATURE_DAYS : i - 1])
            print(f"fit through {calendar[i - 2]} rows {len(train_y)} test {calendar[i]}", flush=True)
            model = fit_model(train_x, train_y)
        today = feat[i]
        usable = np.isfinite(today).all(axis=1) & np.isfinite(forward[i])
        pred = np.full(k, np.nan)
        if usable.any():
            pred[usable] = model.predict(today[usable])
        finite = np.isfinite(pred)
        if finite.sum() >= 3 and np.std(pred[finite]) > 0 and np.std(forward[i, finite]) > 0:
            ics.append(float(np.corrcoef(pred[finite], forward[i, finite])[0, 1]))
        order = np.argsort(np.where(finite, pred, -np.inf))[::-1]
        chosen = {}
        for name in order:
            if not finite[name] or pred[name] <= 0 or len(chosen) >= TOPK:
                continue
            chosen[int(name)] = SLOT
        cost = 0.0
        names = set(held) | set(chosen)
        for name in names:
            old = held.get(name, 0.0)
            new = chosen.get(name, 0.0)
            if old != new:
                cost += COST * max(old, new)
        step = sum(weight * forward[i, name] for name, weight in chosen.items()) - cost
        if chosen:
            invested += 1
        equity *= 1.0 + step
        curve.append(equity)
        held = chosen
        if equity <= 0:
            print("ruined", calendar[i + 2], flush=True)
            break

    # The return chosen on day i is earned from close i+1 to close i+2.
    end_index = min(last_i + 2, n - 1)
    start_index = first_test + 1
    stats = path_stats(calendar, curve, start_index, end_index)
    qqq_multiple = close[end_index, qqq_index] / close[start_index, qqq_index]
    qqq_years = (calendar[end_index] - calendar[start_index]).days / 365.25
    result = {
        "spec": "qlib Alpha158-style features, long top 2 positive scores, sklearn HGB",
        "topk": TOPK,
        "slot_weight": SLOT,
        "cost_per_side": COST,
        "mean_daily_ic": float(np.mean(ics)) if ics else None,
        "ic_days": len(ics),
        "invested_days": invested,
        "test_days": len(curve),
        "net": stats,
        "qqq_same_window_cagr": qqq_multiple ** (1.0 / qqq_years) - 1.0,
        "qqq_same_window_multiple": float(qqq_multiple),
    }
    OUT.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2), flush=True)


if __name__ == "__main__":
    main()
