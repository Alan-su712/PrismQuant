# Frozen before the run. One book, no second pass.
#
# Data: local SPY hour bars only, 1998-01-02 through 2021-03-31.
# The file stops there. This run does not include 2022-2026.
#
# Side: at each hour's close, long if the close is above its 20-hour average,
# short if below. The order fills at the next hour's open.
# A loss of 1 percent from the fill exits at the stop. If that hour opens
# through the stop, the fill is the open. Winners are not cut at 1 percent.
# The position stays on while the side is unchanged.
# After a stop, that same side cannot be reopened until the average flips.
# Size is 0.90 of equity. Each entry and each exit pays 1 basis point of the
# traded notional. If a bar both gaps through the stop and would have been a
# winner, the stop is the fill.

import json
import zipfile
from datetime import datetime
from pathlib import Path

import numpy as np

ZIP = Path(r"F:\AI Quant\Lean\Data\equity\usa\hour\spy.zip")
OUT = Path(r"F:\AI Quant\research\hourly_spy_asymmetric_result.json")
PERIOD = 20
WEIGHT = 0.90
STOP = 0.01
COST = 0.0001


def load():
    with zipfile.ZipFile(ZIP) as archive:
        text = archive.read(archive.namelist()[0]).decode("utf-8", errors="replace")
    when = []
    opn = []
    high = []
    low = []
    close = []
    for line in text.splitlines():
        if not line.strip():
            continue
        left, rest = line.split(",", 1)
        parts = rest.split(",")
        when.append(datetime.strptime(left, "%Y%m%d %H:%M"))
        opn.append(float(parts[0]) / 10000.0)
        high.append(float(parts[1]) / 10000.0)
        low.append(float(parts[2]) / 10000.0)
        close.append(float(parts[3]) / 10000.0)
    return (
        when,
        np.asarray(opn),
        np.asarray(high),
        np.asarray(low),
        np.asarray(close),
    )


def main():
    when, opn, high, low, close = load()
    n = len(close)
    print(f"SPY hour {when[0]} -> {when[-1]} bars {n} first {close[0]:.4f} last {close[-1]:.4f}", flush=True)
    sma = np.full(n, np.nan)
    roll = np.cumsum(close)
    for i in range(PERIOD - 1, n):
        total = roll[i] - (roll[i - PERIOD] if i >= PERIOD else 0.0)
        sma[i] = total / PERIOD

    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    side = 0
    entry = 0.0
    notional = 0.0
    cash = 1.0
    blocked = 0
    wins = losses = stops = flips = 0
    win_sum = loss_sum = 0.0
    start_i = None

    def mark(px):
        if side == 0:
            return cash
        if side > 0:
            return cash + notional * px / entry
        return cash - notional * px / entry

    def flatten(px, reason):
        nonlocal equity, cash, side, entry, notional, blocked
        nonlocal wins, losses, stops, flips, win_sum, loss_sum
        value = mark(px)
        exit_cost = notional * COST
        value -= exit_cost
        trade = value / equity - 1.0 if equity > 0 else -1.0
        if trade > 0:
            wins += 1
            win_sum += trade
        elif trade < 0:
            losses += 1
            loss_sum += trade
        if reason == "stop":
            stops += 1
            blocked = side
        else:
            flips += 1
            blocked = 0
        cash = value
        equity = value
        side = 0
        entry = 0.0
        notional = 0.0

    def enter(px, new_side):
        nonlocal equity, cash, side, entry, notional
        gross = cash
        notional = gross * WEIGHT
        cost = notional * COST
        if new_side > 0:
            cash = gross - notional - cost
        else:
            cash = gross + notional - cost
        entry = px
        side = new_side
        equity = mark(px)

    def stop_hit(bar_i):
        stop_px = entry * (1.0 - STOP) if side > 0 else entry * (1.0 + STOP)
        hit = (side > 0 and low[bar_i] <= stop_px) or (side < 0 and high[bar_i] >= stop_px)
        if not hit:
            return False, 0.0
        gapped = (side > 0 and opn[bar_i] < stop_px) or (side < 0 and opn[bar_i] > stop_px)
        return True, opn[bar_i] if gapped else stop_px

    for i in range(PERIOD, n):
        if start_i is None:
            start_i = i
        signal = 1 if close[i - 1] > sma[i - 1] else -1 if close[i - 1] < sma[i - 1] else 0
        if side != 0:
            hit, fill = stop_hit(i)
            if hit:
                flatten(fill, "stop")
            elif signal != 0 and signal != side:
                flatten(opn[i], "flip")
        if side == 0 and signal != 0 and signal != blocked:
            enter(opn[i], signal)
            hit, fill = stop_hit(i)
            if hit:
                flatten(fill, "stop")
        if side != 0:
            equity = mark(close[i])
        if equity > peak:
            peak = equity
        drawdown = equity / peak - 1.0
        if drawdown < max_dd:
            max_dd = drawdown
        if equity <= 0:
            print("ruined", when[i], flush=True)
            break

    years = (when[-1] - when[start_i]).days / 365.25
    cagr = equity ** (1.0 / years) - 1.0 if equity > 0 and years > 0 else None
    hold = close[-1] / close[start_i]
    hold_cagr = hold ** (1.0 / years) - 1.0
    result = {
        "start": when[start_i].isoformat(sep=" "),
        "end": when[-1].isoformat(sep=" "),
        "years": years,
        "cagr": cagr,
        "max_drawdown": max_dd,
        "multiple": equity,
        "trades": wins + losses,
        "wins": wins,
        "losses": losses,
        "stops": stops,
        "flips": flips,
        "average_win": (win_sum / wins) if wins else None,
        "average_loss": (loss_sum / losses) if losses else None,
        "spy_hold_cagr": hold_cagr,
        "spy_hold_multiple": hold,
    }
    OUT.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2), flush=True)


if __name__ == "__main__":
    main()
