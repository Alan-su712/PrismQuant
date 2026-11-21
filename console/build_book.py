"""Read local Lean summaries and paper logs into console/book.js.

Numbers on the page come from these files. The script does not invent a
benchmark or a paper equity curve.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(r"F:\AI Quant")
DEBUG = ROOT / "Lean" / "Launcher" / "bin" / "Debug"
OUT = ROOT / "console" / "book.js"

STAT_KEYS = [
    "Net Profit",
    "Compounding Annual Return",
    "Drawdown",
    "Sharpe Ratio",
    "Win Rate",
    "Total Orders",
    "Total Fees",
    "Portfolio Turnover",
    "Beta",
    "Start Equity",
    "End Equity",
    "Average Win",
    "Average Loss",
    "Profit-Loss Ratio",
    "Sortino Ratio",
    "Alpha",
    "Loss Rate",
    "Expectancy",
    "Drawdown Recovery",
    "Annual Standard Deviation",
]

RUNTIME_KEYS = [
    "Equity",
    "Fees",
    "Holdings",
    "Net Profit",
    "Return",
    "Unrealized",
    "Volume",
]

TIME_RE = re.compile(r"Time: (\d{2}/\d{2}/\d{4})")
ID_RE = re.compile(r"OrderID: (\d+)")
SYM_RE = re.compile(r"Symbol: ([A-Z.]+)")
STATUS_RE = re.compile(r"Status: (\w+)")
QTY_RE = re.compile(r"Quantity: (-?\d+)")
FQ_RE = re.compile(r"FillQuantity: (-?\d+)")
FP_RE = re.compile(r"FillPrice: \$([0-9.]+)")
SP_RE = re.compile(r"StopPrice: \$([0-9.]+)")


def iso_from_unix(ts: int) -> str:
    moment = datetime.fromtimestamp(ts, timezone.utc)
    if moment.hour < 4:
        moment -= timedelta(days=1)
    return moment.date().isoformat()


def load_summary(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    stats = data["statistics"]
    runtime = data["runtimeStatistics"]
    state = data["state"]
    values = data["charts"]["Strategy Equity"]["series"]["Equity"]["values"]
    series = [[iso_from_unix(int(point[0])), round(float(point[4]), 2)] for point in values]
    return {
        "statistics": {key: stats.get(key) for key in STAT_KEYS},
        "runtime": {key: runtime.get(key) for key in RUNTIME_KEYS},
        "status": state.get("Status"),
        "runtimeError": state.get("RuntimeError") or "",
        "start": "2006-01-03",
        "end": "2026-10-20",
        "series": series,
    }


def parse_event(line: str) -> dict | None:
    if "OrderEvent():" not in line:
        return None
    time_m = TIME_RE.search(line)
    id_m = ID_RE.search(line)
    sym_m = SYM_RE.search(line)
    status_m = STATUS_RE.search(line)
    if not (time_m and id_m and sym_m and status_m):
        return None
    month, day, year = time_m.group(1).split("/")
    qty_m = QTY_RE.search(line)
    fill_qty_m = FQ_RE.search(line)
    fill_px_m = FP_RE.search(line)
    stop_m = SP_RE.search(line)
    return {
        "date": f"{year}-{month}-{day}",
        "orderId": int(id_m.group(1)),
        "symbol": sym_m.group(1),
        "status": status_m.group(1),
        "quantity": int(qty_m.group(1)) if qty_m else None,
        "fillQuantity": int(fill_qty_m.group(1)) if fill_qty_m else None,
        "fillPrice": fill_px_m.group(1) if fill_px_m else None,
        "stopPrice": stop_m.group(1) if stop_m else None,
        "gap": "unfavorable gap" in line,
    }


def load_paper(path: Path) -> dict:
    last = {}
    fills = []
    end_line = ""
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if "Local paper replay finished" in line:
            end_line = line.split("Debug: ", 1)[-1].strip()
        event = parse_event(line)
        if event is None:
            continue
        last[event["orderId"]] = event
        if event["status"] == "Filled" and event["fillQuantity"] is not None:
            fills.append(
                {
                    "date": event["date"],
                    "orderId": event["orderId"],
                    "symbol": event["symbol"],
                    "fillQuantity": event["fillQuantity"],
                    "fillPrice": event["fillPrice"],
                    "stopPrice": event["stopPrice"],
                    "stop": event["stopPrice"] is not None,
                    "gap": event["gap"],
                }
            )
    nets = defaultdict(int)
    for fill in fills:
        nets[fill["symbol"]] += fill["fillQuantity"]
    open_stops = [
        {
            "date": event["date"],
            "orderId": event["orderId"],
            "symbol": event["symbol"],
            "quantity": event["quantity"],
            "stopPrice": event["stopPrice"],
            "status": event["status"],
        }
        for event in last.values()
        if event["status"] == "Submitted" and event["stopPrice"]
    ]
    open_stops.sort(key=lambda item: (item["date"], item["orderId"]))
    equity = cash = holdings = ""
    match = re.search(
        r"Equity ([0-9]+(?:\.[0-9]+)?)\. Cash ([0-9]+(?:\.[0-9]+)?)\. Holdings ([0-9]+(?:\.[0-9]+)?)",
        end_line,
    )
    if match:
        equity, cash, holdings = match.groups()
    return {
        "endLine": end_line,
        "equity": equity,
        "cash": cash,
        "holdings": holdings,
        "fills": fills,
        "fillCount": len(fills),
        "stopCount": sum(1 for fill in fills if fill["stop"]),
        "nets": [
            {"symbol": symbol, "quantity": quantity}
            for symbol, quantity in sorted(nets.items())
            if quantity != 0
        ],
        "openStops": open_stops,
    }


def main() -> None:
    specs = [
        {
            "id": "ema",
            "algorithm": "EmaTrendBacktest",
            "name": "EMA 趋势",
            "method": "EMA 50/200。SPY、QQQ、IWM、AAPL。每 5 个交易日再平衡，多头等权，总仓约 90%，8% 止损。",
            "summary": "EmaTrendBacktest-summary.json",
            "paperLog": "EmaTrendBacktest-paper-console.log",
        },
        {
            "id": "dual",
            "algorithm": "DualMomentumBacktest",
            "name": "双动量",
            "method": "12 个月动量。SPY、QQQ、IWM。换月再平衡，正收益最强的一只仓位 90%，否则现金，8% 止损。",
            "summary": "DualMomentumBacktest-summary.json",
            "paperLog": "DualMomentumPaper-console.log",
        },
        {
            "id": "rsi",
            "algorithm": "RsiReversionBacktest",
            "name": "RSI 回归",
            "method": "RSI(2)。SPY、QQQ、IWM、AAPL、IBM、BAC。RSI 低于 10 进、高于 70 出，最多 3 个仓，各 30%，8% 止损。",
            "summary": "RsiReversionBacktest-summary.json",
            "paperLog": "RsiReversionBacktest-paper-console.log",
        },
    ]
    strategies = []
    for spec in specs:
        backtest = load_summary(DEBUG / spec["summary"])
        paper = load_paper(DEBUG / spec["paperLog"])
        strategies.append(
            {
                "id": spec["id"],
                "algorithm": spec["algorithm"],
                "name": spec["name"],
                "method": spec["method"],
                "summaryFile": spec["summary"],
                "paperLog": spec["paperLog"],
                "backtest": backtest,
                "paper": paper,
            }
        )
    book = {
        "generatedFrom": "Lean/Launcher/bin/Debug summaries and paper console logs",
        "engine": "2.5.0.0",
        "backtestWindow": {
            "start": "2006-01-03",
            "end": "2026-10-20",
            "startEquity": "100000",
            "fees": "$0.00",
            "model": "Charles Schwab equity fee model",
            "account": "Margin",
        },
        "paperWindow": {
            "start": "2020-01-02",
            "end": "2026-10-20",
            "startEquity": "100000",
            "broker": "PaperBrokerage",
            "data": "本地日线",
            "connectedSchwab": False,
        },
        "rsiBacktestRejection": {
            "date": "2014-12-03",
            "orderId": 1394,
            "text": "Initial Margin 68637.794039191，Free Margin 34229.8367621113032787。订单未完成。",
        },
        "strategies": strategies,
    }
    payload = json.dumps(book, ensure_ascii=False, separators=(",", ":"))
    OUT.write_text("window.BOOK=" + payload + ";\n", encoding="utf-8")
    for item in strategies:
        paper = item["paper"]
        print(
            item["id"],
            "series",
            len(item["backtest"]["series"]),
            "end",
            item["backtest"]["statistics"]["End Equity"],
            "fills",
            paper["fillCount"],
            "stops",
            paper["stopCount"],
            "nets",
            paper["nets"],
            "open",
            paper["openStops"],
            "equity",
            paper["equity"],
        )


if __name__ == "__main__":
    main()
