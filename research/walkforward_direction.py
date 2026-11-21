# Walk-forward direction model. The spec below was fixed before the run.
# It is not a search over depths, windows, or thresholds.
#
# Universe: SPY QQQ IWM AAPL IBM BAC. One position, 0.90 of equity, no extra leverage.
# Features at the close use only that close and earlier prices:
#   1, 5, 20, and 60 day returns
#   distance from the 20 and 60 day averages
#   20 day return volatility
#   volume versus its 20 day average
# Label: the next close-to-close return. The model is a gradient-boosted tree
# regressor, depth 3, 100 iterations, learning rate 0.05, leaf size 50,
# L2 penalty 1, random_state 0.
# Fit on an expanding window. Refit every 63 trading days. Training stops the
# day before the block starts, so the return being predicted is not in the fit.
# The first fit needs 60 feature days plus 504 training days.
# Each day, long the name with the highest predicted return when that
# prediction is positive. Otherwise short the name with the lowest predicted
# return when that prediction is negative. Otherwise hold cash.
# A change of name or side pays 1 basis point of the 0.90 notional per side.
# Scorecard is the out-of-sample path only, through 2026-10-20.
# Gross of that cost is printed beside it. SPY buy-and-hold on the same dates
# is a benchmark, not a candidate.

import json
import zipfile
from datetime import datetime, date
from pathlib import Path

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

DATA = Path(r"F:\AI Quant\Lean\Data\equity\usa")
OUT = Path(r"F:\AI Quant\research\walkforward_direction_result.json")
END = date(2026, 10, 20)
TICKERS = ["spy", "qqq", "iwm", "aapl", "ibm", "bac"]
FEATURE_DAYS = 60
MIN_TRAIN_DAYS = 504
REFIT_EVERY = 63
WEIGHT = 0.90
COST_PER_SIDE = 0.0001
DEPTH = 3
TREES = 100
LEARNING_RATE = 0.05
LEAF = 50
L2 = 1.0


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
    days = []
    closes = []
    volumes = []
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split(",")
        day = datetime.strptime(parts[0][:8], "%Y%m%d").date()
        if day > END:
            continue
        raw = float(parts[4]) / 10000.0
        days.append(day)
        closes.append(raw * scale_on(factors, day))
        volumes.append(float(parts[5]))
    return days, np.asarray(closes, dtype=float), np.asarray(volumes, dtype=float)


def build_panel():
    series = {}
    for ticker in TICKERS:
        days, closes, volumes = load_bars(ticker)
        series[ticker] = {day: (closes[i], volumes[i]) for i, day in enumerate(days)}
        print(f"loaded {ticker} {days[0]} -> {days[-1]} n {len(days)}", flush=True)
    calendar = None
    for ticker in TICKERS:
        own = set(series[ticker])
        calendar = own if calendar is None else calendar & own
    calendar = sorted(day for day in calendar)
    n = len(calendar)
    k = len(TICKERS)
    close = np.zeros((n, k))
    volume = np.zeros((n, k))
    for i, day in enumerate(calendar):
        for j, ticker in enumerate(TICKERS):
            price, shares = series[ticker][day]
            close[i, j] = price
            volume[i, j] = shares
    return calendar, close, volume


def features_and_forward(close, volume):
    n, k = close.shape
    feat = np.full((n, k, 8), np.nan)
    forward = np.full((n, k), np.nan)
    for i in range(FEATURE_DAYS, n):
        window = close[i - FEATURE_DAYS : i + 1]
        rets = close[i - 19 : i + 1] / close[i - 20 : i] - 1.0
        vol_window = volume[i - 19 : i + 1]
        for j in range(k):
            price = close[i, j]
            if price <= 0 or np.any(window[:, j] <= 0):
                continue
            sma20 = np.mean(close[i - 19 : i + 1, j])
            sma60 = np.mean(window[:, j])
            vol_mean = np.mean(vol_window[:, j])
            feat[i, j] = (
                price / close[i - 1, j] - 1.0,
                price / close[i - 5, j] - 1.0,
                price / close[i - 20, j] - 1.0,
                price / close[i - 60, j] - 1.0,
                price / sma20 - 1.0,
                price / sma60 - 1.0,
                np.std(rets[:, j], ddof=1),
                price * 0.0 if vol_mean <= 0 else volume[i, j] / vol_mean - 1.0,
            )
        if i + 1 < n:
            base = close[i]
            nxt = close[i + 1]
            good = (base > 0) & (nxt > 0)
            forward[i, good] = nxt[good] / base[good] - 1.0
    return feat, forward


def fit_model(train_x, train_y):
    model = HistGradientBoostingRegressor(
        loss="squared_error",
        learning_rate=LEARNING_RATE,
        max_iter=TREES,
        max_depth=DEPTH,
        min_samples_leaf=LEAF,
        l2_regularization=L2,
        random_state=0,
    )
    model.fit(train_x, train_y)
    return model


def choose(pred):
    order = np.argsort(pred)
    best = int(order[-1])
    worst = int(order[0])
    if pred[best] > 0:
        return best, 1
    if pred[worst] < 0:
        return worst, -1
    return None, 0


def path_stats(days, equity_after_each, start_index):
    equity = equity_after_each[-1]
    peak = 1.0
    max_dd = 0.0
    level = 1.0
    for value in equity_after_each:
        level = value
        if level > peak:
            peak = level
        drawdown = level / peak - 1.0
        if drawdown < max_dd:
            max_dd = drawdown
    start = days[start_index]
    end = days[start_index + len(equity_after_each)]
    years = (end - start).days / 365.25
    cagr = None if equity <= 0 or years <= 0 else equity ** (1.0 / years) - 1.0
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "years": years,
        "cagr": cagr,
        "max_drawdown": max_dd,
        "multiple": equity,
    }


def main():
    print(
        "spec hist_gradient_boosting depth 3 trees 100 lr 0.05 leaf 50 l2 1 "
        "refit 63 min_train 504 weight 0.90 cost 1bp/side",
        flush=True,
    )
    calendar, close, volume = build_panel()
    spy_index = TICKERS.index("spy")
    anchor = {calendar[i]: close[i, spy_index] for i in range(len(calendar))}
    print(f"SPY 2006-01-03 adjusted {anchor.get(date(2006, 1, 3))}", flush=True)
    feat, forward = features_and_forward(close, volume)
    n, k, _ = feat.shape
    first_test = FEATURE_DAYS + MIN_TRAIN_DAYS
    if first_test >= n - 2:
        raise RuntimeError("not enough history to train")

    day_x = []
    day_y = []
    for j in range(n):
        mask = np.isfinite(feat[j]).all(axis=1) & np.isfinite(forward[j])
        day_x.append(feat[j, mask])
        day_y.append(forward[j, mask])

    gross = 1.0
    net = 1.0
    gross_curve = []
    net_curve = []
    held = (None, 0)
    longs = shorts = flats = 0
    switches = 0
    correct = 0
    decided = 0
    model = None
    block_start = None

    for i in range(first_test, n - 1):
        if model is None or i - block_start >= REFIT_EVERY:
            block_start = i
            # Labels here end on this close. Tomorrow's return is not in the fit.
            train_x = np.concatenate(day_x[FEATURE_DAYS:i])
            train_y = np.concatenate(day_y[FEATURE_DAYS:i])
            print(
                f"fit through {calendar[i - 1]} rows {len(train_y)} test from {calendar[i]}",
                flush=True,
            )
            model = fit_model(train_x, train_y)

        today = feat[i]
        usable = np.isfinite(today).all(axis=1) & np.isfinite(forward[i])
        if not usable.any():
            gross_curve.append(gross)
            net_curve.append(net)
            continue
        pred = np.full(k, -np.inf)
        pred[usable] = model.predict(today[usable])
        # Names that cannot be traded stay out of the argmax.
        pred[~usable] = np.nan
        finite = np.isfinite(pred)
        name, side = choose(pred[finite])
        # Map back to the original ticker index.
        name = int(np.flatnonzero(finite)[name]) if name is not None else None
        position = (name, side)
        trade_cost = 0.0
        if position != held:
            if held[1] != 0:
                trade_cost += COST_PER_SIDE * WEIGHT
            if side != 0:
                trade_cost += COST_PER_SIDE * WEIGHT
            switches += 1
        held = position
        if side == 0:
            step = 0.0
            flats += 1
        else:
            step = side * WEIGHT * forward[i, name]
            decided += 1
            if step > 0:
                correct += 1
            if side > 0:
                longs += 1
            else:
                shorts += 1
        gross *= 1.0 + step
        net *= 1.0 + step - trade_cost
        gross_curve.append(gross)
        net_curve.append(net)
        if gross <= 0 or net <= 0:
            print("equity ruined", calendar[i + 1], flush=True)
            break

    # The last curve point is the equity at calendar[i+1] after the return that ended there.
    net_stats = path_stats(calendar, net_curve, first_test)
    gross_stats = path_stats(calendar, gross_curve, first_test)
    spy = close[first_test:, spy_index]
    spy_multiple = spy[-1] / spy[0]
    spy_years = (calendar[-1] - calendar[first_test]).days / 365.25
    spy_cagr = spy_multiple ** (1.0 / spy_years) - 1.0
    result = {
        "model": "HistGradientBoostingRegressor",
        "max_depth": DEPTH,
        "max_iter": TREES,
        "learning_rate": LEARNING_RATE,
        "min_samples_leaf": LEAF,
        "l2_regularization": L2,
        "refit_every": REFIT_EVERY,
        "min_train_days": MIN_TRAIN_DAYS,
        "weight": WEIGHT,
        "cost_per_side": COST_PER_SIDE,
        "tickers": TICKERS,
        "long_days": longs,
        "short_days": shorts,
        "flat_days": flats,
        "switches": switches,
        "hit_rate_when_in_market": (correct / decided) if decided else None,
        "net": net_stats,
        "gross": gross_stats,
        "spy_same_window_cagr": spy_cagr,
        "spy_same_window_multiple": spy_multiple,
    }
    OUT.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2), flush=True)


if __name__ == "__main__":
    main()
