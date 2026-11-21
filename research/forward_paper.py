"""三条独立的只读前瞻模拟账本。"""

from __future__ import annotations

import calendar
import json
import math
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
STATE_PATH = ROOT / "console" / "daily_logs" / "forward_simulation_v2.json"
INITIAL_CAPITAL = 100_000.0
STRATEGY_VERSION = "SIM-1.1"
STOCK_COST_BPS = 5
STOCK_REBALANCE_DAYS = 21
OPTIONS_FEE_PER_CONTRACT = 0.65
OPTIONS_TRADE_RISK = 0.01
OPTIONS_TOTAL_RISK = 0.10
OPTIONS_MAX_QUOTE_AGE_SECONDS = 900
OPTIONS_SLIPPAGE_PER_LEG = 0.05
OPTIONS_TRACK_ENABLED = False
NEW_YORK = ZoneInfo("America/New_York")


class PaperError(RuntimeError):
    pass


def _track() -> dict:
    return {
        "equity": INITIAL_CAPITAL,
        "cash": INITIAL_CAPITAL,
        "weights": {},
        "pending": None,
        "curve": [],
        "costs": 0.0,
        "data_gaps": [],
        "status": "等待启动",
        "last_error": "",
    }


def _empty_state() -> dict:
    return {
        "strategy_version": STRATEGY_VERSION,
        "model_version": "",
        "frozen_at": "",
        "start_date": "",
        "last_market_date": "",
        "last_stock_signal_date": "",
        "last_option_signal": None,
        "last_deepseek_signal_at": "",
        "sessions": 0,
        "benchmark_curve": [],
        "tracks": {
            "stock": _track(),
            "options": {**_track(), "positions": [], "proposals": [], "fees": 0.0,
                         "observed_snapshots": 0, "missing_snapshots": 0, "stress_cash": INITIAL_CAPITAL,
                         "stress_equity": INITIAL_CAPITAL, "last_snapshot_at": ""},
        "deepseek": {**_track(), "last_signal_status": "等待启动", "ai_assessment": None},
        },
        "logs": [],
    }


def load_state() -> dict:
    if not STATE_PATH.exists():
        return _empty_state()
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise PaperError("前瞻模拟账本无法读取；为保护历史记录，已停止写入") from None
    if not isinstance(state, dict) or state.get("strategy_version") != STRATEGY_VERSION:
        raise PaperError("模拟策略版本与账本不一致；未覆盖现有记录")
    if not isinstance(state.get("tracks"), dict) or not isinstance(state.get("logs"), list):
        raise PaperError("前瞻模拟账本结构无效；为保护历史记录，已停止写入")
    return state


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp = STATE_PATH.with_suffix(".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(STATE_PATH)


def _log(state: dict, message: str, level: str = "info") -> None:
    state["logs"].append({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                          "level": level, "message": str(message)[:300]})
    del state["logs"][:-200]


def _month_after(day: date, months: int) -> date:
    month = day.month - 1 + months
    year = day.year + month // 12
    month = month % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _valid_weights(weights: dict) -> dict[str, float]:
    if not isinstance(weights, dict):
        return {}
    clean = {}
    for ticker, weight in weights.items():
        try:
            value = float(weight)
        except (TypeError, ValueError):
            continue
        if ticker and math.isfinite(value) and value > 0:
            clean[str(ticker).upper()] = value
    total = sum(clean.values())
    if total > 1.000001:
        raise PaperError("模拟信号总敞口超过 100%，已拒绝")
    return clean


def _official_prices(market: dict) -> tuple[dict[str, dict[date, float]], list[date]]:
    prices = {}
    for ticker, rows in market.items():
        values = {}
        for row in rows:
            if row.get("source") != "嘉信官方行情":
                continue
            close = float(row.get("close") or 0)
            if close > 0:
                values[row["date"]] = close
        if values:
            prices[ticker] = values
    if "SPY" not in prices or "QQQ" not in prices:
        raise PaperError("未取得经过复权口径核验的 SPY 与 QQQ 官方日线；前瞻账本未更新")
    calendar_days = sorted(prices["SPY"])
    if not calendar_days or max(calendar_days) != max(prices["QQQ"]):
        raise PaperError("SPY 与 QQQ 最新官方日线日期不一致；前瞻账本未更新")
    age = (datetime.now(timezone.utc).date() - calendar_days[-1]).days
    if age > 4:
        raise PaperError("嘉信官方日线已过期；本次未生成模拟信号或记入收益")
    local = datetime.now(NEW_YORK)
    minute = local.hour * 60 + local.minute
    if local.weekday() < 5 and 570 <= minute < 960 and calendar_days[-1] >= local.date():
        raise PaperError("当日美股日线尚未收盘；请收盘后再更新前瞻模拟")
    return prices, calendar_days


def _metrics(curve: list[dict], capital: float) -> dict:
    if not curve:
        return {"start": "", "end": "", "sessions": 0, "total_return": None,
                "cagr": None, "max_drawdown": None, "sharpe": None, "ending_equity": capital}
    first = date.fromisoformat(curve[0]["date"])
    last = date.fromisoformat(curve[-1]["date"])
    years = max(0.0, (last - first).days / 365.25)
    equity = [float(row["equity"]) for row in curve]
    peak = capital
    drawdown = 0.0
    returns = []
    previous = capital
    for index, value in enumerate(equity):
        if previous > 0 and index > 0:
            returns.append(value / previous - 1.0)
        previous = value
        peak = max(peak, value)
        drawdown = min(drawdown, value / peak - 1.0 if peak else 0.0)
    end_equity = equity[-1]
    cagr = None if years <= 0 or end_equity <= 0 else (end_equity / capital) ** (1.0 / years) - 1.0
    deviation = 0.0
    if len(returns) > 1:
        mean = sum(returns) / len(returns)
        deviation = math.sqrt(sum((item - mean) ** 2 for item in returns) / (len(returns) - 1))
    sharpe = None if deviation <= 0 else (sum(returns) / len(returns)) / deviation * math.sqrt(252)
    return {"start": curve[0]["date"], "end": curve[-1]["date"], "sessions": len(curve),
            "total_return": end_equity / capital - 1.0, "cagr": cagr,
            "max_drawdown": drawdown, "sharpe": sharpe, "ending_equity": end_equity}


def _aligned_benchmark(state: dict, track_curve: list[dict], ticker: str) -> list[dict]:
    lookup = {row["date"]: row for row in state["benchmark_curve"]}
    return [{"date": row["date"], "equity": lookup[row["date"]][ticker]}
            for row in track_curve if row["date"] in lookup]


def status_payload(state: dict | None = None) -> dict:
    state = state or load_state()
    started = date.fromisoformat(state["start_date"]) if state.get("start_date") else None
    last = date.fromisoformat(state["last_market_date"]) if state.get("last_market_date") else None
    deadline = _month_after(started, 24) if started else None
    elapsed_days = 0 if not started or not last else max(0, (last - started).days)
    elapsed_months = round(elapsed_days / 30.4375, 1)
    tracks = {}
    for name, track in state["tracks"].items():
        curve = track.get("curve", [])
        metrics = _metrics(curve, INITIAL_CAPITAL)
        stress_metrics = (
            _metrics([{"date": row["date"], "equity": row.get("stress_equity", INITIAL_CAPITAL)}
                      for row in curve], INITIAL_CAPITAL)
            if name == "options" else None
        )
        benchmarks = {}
        for ticker in ("SPY", "QQQ"):
            aligned = _aligned_benchmark(state, curve, ticker)
            benchmarks[ticker] = _metrics(aligned, INITIAL_CAPITAL)
        valid_days = len(curve)
        coverage = 0.0 if not state.get("sessions") else min(1.0, valid_days / state["sessions"])
        target_met = (
            metrics["cagr"] is not None
            and metrics["cagr"] > 0.50
            and all(benchmarks[ticker]["cagr"] is not None and metrics["cagr"] > benchmarks[ticker]["cagr"]
                    for ticker in ("SPY", "QQQ"))
        )
        complete = bool(deadline and last and last >= deadline and coverage >= 0.98 and not track.get("data_gaps"))
        passed = complete and target_met
        if name == "options" and not OPTIONS_TRACK_ENABLED:
            label = "暂缓"
        elif not state.get("frozen_at"):
            label = "等待启动"
        elif complete:
            label = "已达标" if passed else "未达标"
        else:
            label = "前瞻验证中"
        tracks[name] = {
            "status": label,
            "enabled": name != "options" or OPTIONS_TRACK_ENABLED,
            "capital": INITIAL_CAPITAL,
            "metrics": metrics,
            "stress_metrics": stress_metrics,
            "benchmarks": benchmarks,
            "coverage": coverage,
            "valid_days": valid_days,
            "expected_days": state.get("sessions", 0),
            "data_gaps": track.get("data_gaps", [])[-10:],
            "last_error": track.get("last_error", ""),
            "passed": passed,
            "target_met": target_met,
            "positions": track.get("weights", {}),
            "ai_assessment": track.get("ai_assessment"),
            "pending_ai_assessment": (track.get("pending") or {}).get("ai_assessment"),
            "options_positions": track.get("positions", []),
            "proposals": track.get("proposals", []),
            "fees": track.get("fees", track.get("costs", 0.0)),
            "observed_snapshots": track.get("observed_snapshots", 0),
            "missing_snapshots": track.get("missing_snapshots", 0),
            "stress_equity": track.get("stress_equity"),
            "last_signal_status": track.get("last_signal_status", ""),
            "strategy_version": track.get("strategy_version", ""),
        }
    benchmark_metrics = {
        ticker: _metrics([{"date": row["date"], "equity": row[ticker]} for row in state["benchmark_curve"]],
                         INITIAL_CAPITAL)
        for ticker in ("SPY", "QQQ")
    }
    return {
        "strategy_version": STRATEGY_VERSION,
        "model_version": state.get("model_version", ""),
        "rules_frozen_at": state.get("frozen_at", ""),
        "start_date": state.get("start_date", ""),
        "last_market_date": state.get("last_market_date", ""),
        "deadline": deadline.isoformat() if deadline else "",
        "elapsed_months": elapsed_months,
        "required_months": 24,
        "target_cagr": 0.50,
        "strictly_above": True,
        "max_drawdown_gate": False,
        "sessions": state.get("sessions", 0),
        "benchmarks": benchmark_metrics,
        "tracks": tracks,
        "logs": state.get("logs", [])[-60:],
        "orders_sent": False,
    }


def needs_deepseek_request(state: dict | None = None, now: datetime | None = None,
                           strategy_version: str = "") -> bool:
    state = state or load_state()
    track = (state.get("tracks") or {}).get("deepseek") or {}
    if strategy_version and track.get("strategy_version") != strategy_version:
        return True
    last = state.get("last_deepseek_signal_at") or ""
    if not last:
        return True
    try:
        previous = datetime.fromisoformat(last)
    except ValueError:
        return True
    assessment = track.get("ai_assessment") or (track.get("pending") or {}).get("ai_assessment")
    interval = timedelta(minutes=5) if track.get("last_error") or not assessment else timedelta(days=7)
    return (now or datetime.now(timezone.utc)) - previous >= interval


def _stock_signal_weights(signal: dict) -> dict[str, float]:
    return _valid_weights({row.get("ticker"): row.get("weight") for row in signal.get("positions", [])
                           if isinstance(row, dict) and row.get("ticker")})


def _signal_due(state: dict, signal_date: str, market_calendar: list[date]) -> bool:
    previous = state.get("last_stock_signal_date") or ""
    if not previous:
        return True
    try:
        old = market_calendar.index(date.fromisoformat(previous))
        new = market_calendar.index(date.fromisoformat(signal_date))
    except (ValueError, IndexError):
        return True
    return new - old >= STOCK_REBALANCE_DAYS


def _apply_pending(track: dict, day: date, equity: float, costs: float) -> tuple[float, float]:
    pending = track.get("pending")
    if not pending or date.fromisoformat(pending["as_of"]) >= day:
        return equity, 0.0
    new_weights = _valid_weights(pending.get("weights") or {})
    old = track.get("weights") or {}
    turnover = sum(abs(new_weights.get(ticker, 0.0) - old.get(ticker, 0.0))
                   for ticker in set(new_weights) | set(old))
    fee = equity * turnover * costs / 10000.0
    track["weights"] = new_weights
    if pending.get("ai_assessment") is not None:
        track["ai_assessment"] = pending["ai_assessment"]
    track["pending"] = None
    track["costs"] = float(track.get("costs", 0.0)) + fee
    return max(0.0, equity - fee), turnover


def _daily_return(weights: dict, prices: dict[str, dict[date, float]], day: date, previous_day: date) -> float:
    result = 0.0
    for ticker, weight in weights.items():
        series = prices.get(ticker) or {}
        old = series.get(previous_day)
        new = series.get(day)
        if not old or not new:
            raise PaperError(f"{ticker} 缺少 {day.isoformat()} 官方日线；该日不计入有效收益")
        result += float(weight) * (new / old - 1.0)
    return result


def _quote_time(contract: dict) -> datetime | None:
    raw = contract.get("quoteTimeInLong") or contract.get("tradeTimeInLong")
    try:
        value = int(raw)
        stamp = value / 1000 if value > 10_000_000_000 else value
        return datetime.fromtimestamp(stamp, timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _market_open(now: datetime) -> bool:
    local = now.astimezone(NEW_YORK)
    minute = local.hour * 60 + local.minute
    return local.weekday() < 5 and 570 <= minute < 975


def _fresh_contract(contract: dict, now: datetime) -> bool:
    quoted = _quote_time(contract)
    if quoted is None:
        return False
    age = (now - quoted).total_seconds()
    return 0 <= age <= OPTIONS_MAX_QUOTE_AGE_SECONDS


def _chain_by_symbol(option_report: dict | None) -> dict[str, dict]:
    if not isinstance(option_report, dict):
        return {}
    return option_report.get("snapshots") or {}


def _options_equity(track: dict, stress: bool = False) -> float:
    cash = float(track.get("stress_cash" if stress else "cash", INITIAL_CAPITAL))
    market_value_key = "stress_market_value" if stress else "market_value"
    return cash + sum(float(row.get(market_value_key, 0)) for row in track.get("positions", []))


def _spread_candidate(symbol: str, direction: str, snapshot: dict, now: datetime) -> dict | None:
    contracts = snapshot.get("contracts") or []
    underlying = float(snapshot.get("underlyingPrice") or 0)
    if underlying <= 0:
        return None
    target_expiry = []
    for contract in contracts:
        try:
            expiration = date.fromisoformat(str(contract.get("expirationDate", ""))[:10])
            dte = int(contract.get("daysToExpiration") or (expiration - now.date()).days)
            strike = float(contract.get("strikePrice"))
            bid, ask = float(contract.get("bid") or 0), float(contract.get("ask") or 0)
            volume = float(contract.get("totalVolume") or 0)
            interest = float(contract.get("openInterest") or 0)
            multiplier = float(contract.get("multiplier") or 100)
        except (TypeError, ValueError):
            continue
        if dte < 30 or dte > 60 or strike <= 0 or bid <= 0 or ask < bid or multiplier != 100:
            continue
        if volume < 1 or interest < 25 or not _fresh_contract(contract, now):
            continue
        target_expiry.append((contract, expiration, strike, bid, ask))
    if not target_expiry:
        return None
    expirations = sorted({item[1] for item in target_expiry})
    expiry = expirations[0]
    chain = [item for item in target_expiry if item[1] == expiry]
    right = "CALL" if direction == "CALL" else "PUT"
    chain = [item for item in chain if str(item[0].get("putCall", "")).upper() == right]
    if not chain:
        return None
    long_item = min(chain, key=lambda item: abs(item[2] - underlying))
    long_contract, _exp, long_strike, _long_bid, long_ask = long_item
    width_goal = max(1.0, underlying * 0.05)
    if direction == "CALL":
        eligible = [item for item in chain if item[2] > long_strike and item[2] - long_strike >= width_goal * 0.65]
        short_item = min(eligible, key=lambda item: abs((item[2] - long_strike) - width_goal)) if eligible else None
    else:
        eligible = [item for item in chain if item[2] < long_strike and long_strike - item[2] >= width_goal * 0.65]
        short_item = min(eligible, key=lambda item: abs((long_strike - item[2]) - width_goal)) if eligible else None
    if short_item is None:
        return None
    short_contract, _exp, short_strike, short_bid, _short_ask = short_item
    debit = long_ask - short_bid
    width = abs(long_strike - short_strike)
    if debit <= 0 or debit >= width:
        return None
    return {
        "underlying": symbol,
        "strategy": "看涨借方价差" if direction == "CALL" else "看跌借方价差",
        "direction": direction,
        "expiration": expiry.isoformat(),
        "long_contract": long_contract.get("symbol", ""),
        "short_contract": short_contract.get("symbol", ""),
        "long_strike": long_strike,
        "short_strike": short_strike,
        "underlying_price": underlying,
        "entry_debit": round(debit, 4),
        "stressed_entry_debit": round(debit + 2 * OPTIONS_SLIPPAGE_PER_LEG, 4),
        "spread_width": round(width, 4),
        "multiplier": 100,
        "quote_at": snapshot.get("captured_at", ""),
        "long_quote": {"bid": _long_bid, "ask": long_ask},
        "short_quote": {"bid": short_bid, "ask": _short_ask},
    }


def _proposal_directions(signal: dict, prices: dict[str, dict[date, float]], day: date) -> list[tuple[str, str]]:
    rows = []
    for position in (signal.get("positions") or [])[:5]:
        ticker = str(position.get("ticker") or "").upper()
        if ticker:
            rows.append((ticker, "CALL"))
    qqq = prices.get("QQQ") or {}
    dates = sorted(d for d in qqq if d <= day)
    if len(dates) >= 21 and qqq[dates[-1]] / qqq[dates[-21]] - 1 <= -0.05:
        rows.append(("QQQ", "PUT"))
    seen = set()
    unique = []
    for ticker, direction in rows:
        if ticker in seen:
            continue
        seen.add(ticker)
        unique.append((ticker, direction))
    return unique


def _generate_proposals(state: dict, signal: dict, prices: dict[str, dict[date, float]],
                        option_report: dict | None, now: datetime) -> tuple[list[dict], str]:
    if not _market_open(now):
        return [], "已错过期权报价窗口；本次没有生成新信号"
    directions = _proposal_directions(signal, prices, date.fromisoformat(signal["as_of"]))
    if not directions:
        return [], "本日没有符合规则的期权入场条件"
    chains = _chain_by_symbol(option_report)
    proposals = []
    stale_symbols = []
    open_symbols = {row.get("underlying") for row in state["tracks"]["options"].get("positions", [])}
    risk_open = sum(float(row.get("max_loss", 0)) for row in state["tracks"]["options"].get("positions", []))
    equity = _options_equity(state["tracks"]["options"])
    room = max(0.0, equity * OPTIONS_TOTAL_RISK - risk_open)
    for ticker, direction in directions:
        if ticker in open_symbols or ticker not in chains:
            if ticker not in chains:
                stale_symbols.append(ticker)
            continue
        if not any(_fresh_contract(contract, now) for contract in chains[ticker].get("contracts") or []):
            stale_symbols.append(ticker)
            continue
        candidate = _spread_candidate(ticker, direction, chains[ticker], now)
        if not candidate:
            continue
        per_contract_risk = candidate["entry_debit"] * 100 + 4 * OPTIONS_FEE_PER_CONTRACT
        quantity = min(math.floor(equity * OPTIONS_TRADE_RISK / per_contract_risk),
                       math.floor(room / per_contract_risk)) if per_contract_risk > 0 else 0
        if quantity < 1:
            continue
        candidate["quantity"] = quantity
        candidate["max_loss"] = round(per_contract_risk * quantity, 2)
        candidate["stress_max_loss"] = round((candidate["stressed_entry_debit"] * 100
                                                + 4 * OPTIONS_FEE_PER_CONTRACT) * quantity, 2)
        candidate["fee_per_contract"] = OPTIONS_FEE_PER_CONTRACT
        candidate["status"] = "模拟持仓候选"
        proposals.append(candidate)
        room -= candidate["max_loss"]
        open_symbols.add(ticker)
    if stale_symbols:
        return [], "期权链或实时报价缺失、陈旧；本次全部候选保持空仓：" + ", ".join(sorted(set(stale_symbols)))
    return proposals, "没有符合流动性、到期日与风险限制的价差" if not proposals else "仅限借方价差；最大损失受风险预算限制"


def _mark_options(state: dict, option_report: dict | None, day: date,
                  now: datetime) -> tuple[bool, str]:
    track = state["tracks"]["options"]
    chains = _chain_by_symbol(option_report)
    report_at = ""
    if isinstance(option_report, dict):
        report_at = option_report.get("captured_at") or ""
    try:
        captured = datetime.fromisoformat(report_at.replace("Z", "+00:00"))
        fresh_report = 0 <= (now - captured).total_seconds() <= OPTIONS_MAX_QUOTE_AGE_SECONDS
    except (TypeError, ValueError):
        fresh_report = False
    if not fresh_report:
        return False, "本次没有新鲜期权链快照；未生成期权信号"
    if not chains or not any((snapshot.get("contracts") or []) for snapshot in chains.values()):
        return False, "嘉信未返回有效期权链；本次保持空仓"
    contract_map = {}
    for snapshot in chains.values():
        for row in snapshot.get("contracts") or []:
            if row.get("symbol"):
                contract_map[row["symbol"]] = row
    still_open = []
    quote_problem = ""
    for position in track.get("positions", []):
        expiration = date.fromisoformat(position["expiration"])
        underlying = position["underlying"]
        if day > expiration:
            quote_problem = f"{day} 漏过 {underlying} 到期日；没有历史期权报价，未估算结算"
            track["data_gaps"].append(quote_problem)
            continue
        long_leg = contract_map.get(position["long_contract"])
        short_leg = contract_map.get(position["short_contract"])
        if not long_leg or not short_leg or not _fresh_contract(long_leg, now) or not _fresh_contract(short_leg, now):
            quote_problem = f"{day} {underlying} 期权腿报价缺失或过期"
            track["data_gaps"].append(quote_problem)
            still_open.append(position)
            continue
        long_bid = float(long_leg.get("bid") or 0)
        short_ask = float(short_leg.get("ask") or 0)
        if long_bid <= 0 or short_ask <= 0:
            quote_problem = f"{day} {underlying} 期权退出报价无效"
            track["data_gaps"].append(quote_problem)
            still_open.append(position)
            continue
        spread_mark = max(0.0, min(position["spread_width"], long_bid - short_ask))
        position["market_value"] = round(spread_mark * 100 * position["quantity"], 2)
        position["stress_market_value"] = round(max(0.0, spread_mark - 2 * OPTIONS_SLIPPAGE_PER_LEG)
                                                   * 100 * position["quantity"], 2)
        position["last_quote_at"] = report_at
        if (expiration - day).days <= 7:
            exit_credit = long_bid - short_ask
            if exit_credit < 0:
                quote_problem = f"{day} {underlying} 价差退出报价为负；未模拟不合理成交"
                track["data_gaps"].append(quote_problem)
                still_open.append(position)
                continue
            quantity = int(position["quantity"])
            exit_fee = 2 * OPTIONS_FEE_PER_CONTRACT * quantity
            track["cash"] += exit_credit * position["multiplier"] * quantity - exit_fee
            track["stress_cash"] += (exit_credit - 2 * OPTIONS_SLIPPAGE_PER_LEG) * position["multiplier"] * quantity - exit_fee
            track["fees"] += exit_fee
            _log(state, f"{day} {underlying} 价差模拟平仓；使用反向买卖盘报价，费用 {exit_fee:.2f} 美元")
            continue
        still_open.append(position)
    track["positions"] = still_open
    if quote_problem:
        return False, quote_problem
    track["observed_snapshots"] = int(track.get("observed_snapshots", 0)) + 1
    return True, "期权链快照已归档并用于模拟估值"


def _open_proposals(state: dict, proposals: list[dict], day: date) -> None:
    track = state["tracks"]["options"]
    for proposal in proposals:
        equity = _options_equity(track)
        risk_open = sum(float(row.get("max_loss", 0)) for row in track["positions"])
        if any(row.get("underlying") == proposal["underlying"] for row in track["positions"]):
            continue
        if proposal["max_loss"] > equity * OPTIONS_TRADE_RISK + 0.01:
            continue
        if risk_open + proposal["max_loss"] > equity * OPTIONS_TOTAL_RISK + 0.01:
            continue
        quantity = int(proposal["quantity"])
        entry_cost = proposal["entry_debit"] * 100 * quantity
        fee = 2 * OPTIONS_FEE_PER_CONTRACT * quantity
        stress_cost = proposal["stressed_entry_debit"] * 100 * quantity
        track["cash"] -= entry_cost + fee
        track["stress_cash"] -= stress_cost + fee
        track["fees"] += fee
        position = {
            key: proposal[key] for key in (
                "underlying", "strategy", "direction", "expiration", "long_contract", "short_contract",
                "long_strike", "short_strike", "spread_width", "quantity", "max_loss", "entry_debit",
                "stressed_entry_debit", "quote_at", "multiplier", "long_quote", "short_quote",
            )
        }
        initial_mark = max(0.0, float(proposal["long_quote"]["bid"]) - float(proposal["short_quote"]["ask"]))
        position["market_value"] = round(initial_mark * 100 * quantity, 2)
        position["stress_market_value"] = round(max(0.0, initial_mark - 2 * OPTIONS_SLIPPAGE_PER_LEG)
                                                   * 100 * quantity, 2)
        position.update({"opened_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                         "opened_on": day.isoformat()})
        track["positions"].append(position)
        _log(state, f"{day} {position['underlying']} {position['strategy']} 模拟开仓 {quantity} 组；最大损失 {proposal['max_loss']:.2f} 美元")


def update(signal: dict, market: dict, option_report: dict | None = None,
           deepseek_result: dict | None = None, deepseek_error: str = "",
           deepseek_strategy_version: str = "") -> dict:
    prices, market_calendar = _official_prices(market)
    signal_date = date.fromisoformat(str(signal.get("as_of") or ""))
    if not signal_date or signal_date > market_calendar[-1]:
        raise PaperError("模型信号日期超出已确认的嘉信行情范围")
    model_version = str(signal.get("model_version") or "")
    if not model_version:
        raise PaperError("模型信号缺少版本号；前瞻模拟未更新")
    signal_weights = _stock_signal_weights(signal)
    state = load_state()
    now = datetime.now(timezone.utc)
    new_days = []
    proposal_signal = state.get("last_option_signal")
    if state.get("frozen_at") and state.get("model_version") != model_version:
        raise PaperError("模型版本与已冻结的前瞻账本不同；未混合不同版本数据")
    if not state.get("frozen_at"):
        if market_calendar[-1] != signal_date:
            raise PaperError("模型信号与最新官方日线不同步，尚未冻结规则")
        state["frozen_at"] = now.isoformat(timespec="seconds")
        state["start_date"] = signal_date.isoformat()
        state["last_market_date"] = signal_date.isoformat()
        state["model_version"] = model_version
        state["tracks"]["stock"]["pending"] = {"as_of": signal_date.isoformat(), "weights": signal_weights}
        state["tracks"]["stock"]["status"] = "前瞻验证中"
        for track_name in ("stock", "deepseek"):
            state["tracks"][track_name]["curve"].append(
                {"date": signal_date.isoformat(), "equity": INITIAL_CAPITAL}
            )
        state["tracks"]["options"]["curve"].append(
            {"date": signal_date.isoformat(), "equity": INITIAL_CAPITAL,
             "stress_equity": INITIAL_CAPITAL}
        )
        state["benchmark_curve"].append(
            {"date": signal_date.isoformat(), "SPY": INITIAL_CAPITAL, "QQQ": INITIAL_CAPITAL}
        )
        state["sessions"] = 1
        _log(state, f"规则 {STRATEGY_VERSION} 已冻结；24 个月计时从首个有效官方日线信号开始")
        state["last_stock_signal_date"] = signal_date.isoformat()
        state["last_option_signal"] = signal
    else:
        previous_day = date.fromisoformat(state["last_market_date"])
        new_days = [day for day in market_calendar if previous_day < day <= market_calendar[-1]]
        if len(new_days) > 21:
            state["tracks"]["stock"]["data_gaps"].append("未按日运行模拟，期间可能漏过月度调仓信号")
            state["tracks"]["deepseek"]["data_gaps"].append("未按周生成 DeepSeek 信号，前瞻轨迹不完整")
        previous_market_date = previous_day
        for day in new_days:
            if day not in (prices.get("QQQ") or {}):
                raise PaperError(f"{day} 缺少 QQQ 同期基准日线；前瞻账本未更新")
            for track_name in ("stock", "deepseek"):
                track = state["tracks"][track_name]
                equity = float(track.get("equity", INITIAL_CAPITAL))
                equity, _turnover = _apply_pending(track, day, equity, STOCK_COST_BPS)
                daily = _daily_return(track.get("weights") or {}, prices, day, previous_market_date)
                equity *= 1.0 + daily
                track["equity"] = equity
                track["curve"].append({"date": day.isoformat(), "equity": round(equity, 2)})
            benchmarks = state["benchmark_curve"]
            prior_spy = (prices.get("SPY") or {}).get(previous_market_date)
            prior_qqq = (prices.get("QQQ") or {}).get(previous_market_date)
            current_spy = (prices.get("SPY") or {}).get(day)
            current_qqq = (prices.get("QQQ") or {}).get(day)
            if not prior_spy or not prior_qqq or not current_spy or not current_qqq:
                raise PaperError(f"{day} SPY/QQQ 基准存在缺口；已停止更新前瞻轨迹")
            previous_benchmarks = benchmarks[-1] if benchmarks else {"SPY": INITIAL_CAPITAL, "QQQ": INITIAL_CAPITAL}
            benchmarks.append({"date": day.isoformat(),
                               "SPY": round(previous_benchmarks["SPY"] * current_spy / prior_spy, 2),
                               "QQQ": round(previous_benchmarks["QQQ"] * current_qqq / prior_qqq, 2)})
            state["sessions"] += 1
            option_track = state["tracks"]["options"]
            option_track["curve"].append({"date": day.isoformat(),
                                           "equity": round(option_track.get("equity", INITIAL_CAPITAL), 2),
                                           "stress_equity": round(option_track.get("stress_equity", INITIAL_CAPITAL), 2)})
            previous_market_date = day
        if new_days:
            state["last_market_date"] = new_days[-1].isoformat()
            if OPTIONS_TRACK_ENABLED and len(new_days) > 1:
                option_track = state["tracks"]["options"]
                option_track["missing_snapshots"] += len(new_days)
                option_track["data_gaps"].append("跨越多个交易日才更新；嘉信没有可用历史期权链，期权账本缺少逐日快照")
                option_track["proposals"] = []
                option_track["last_error"] = "缺少历史期权快照，保持空仓"
        signal_day = str(signal.get("as_of") or "")
        if signal_day and _signal_due(state, signal_day, market_calendar):
            state["tracks"]["stock"]["pending"] = {"as_of": signal_day, "weights": signal_weights}
            state["last_stock_signal_date"] = signal_day
        state["tracks"]["stock"]["status"] = "前瞻验证中"
        state["tracks"]["deepseek"]["status"] = "前瞻验证中"
    signal_day = str(signal.get("as_of") or "")
    if deepseek_result is not None:
        deepseek_weights = _valid_weights(deepseek_result.get("weights") or {})
        assessment = {
            "as_of": signal_day,
            "model": str(deepseek_result.get("model") or ""),
            "strategy_version": str(deepseek_result.get("strategy_version") or ""),
            "model_version": str(signal.get("model_version") or ""),
            "candidate_count": int(deepseek_result.get("candidate_count") or 0),
            "model_as_of": str(signal.get("model_as_of") or signal_day),
            "portfolio_risk": deepseek_result.get("portfolio_risk"),
            "assessments": deepseek_result.get("assessments") or [],
        }
        state["tracks"]["deepseek"]["pending"] = {
            "as_of": signal_day, "weights": deepseek_weights, "ai_assessment": assessment
        }
        state["tracks"]["deepseek"]["last_signal_status"] = "财报与新闻校验通过；动态风险已本地限幅"
        state["tracks"]["deepseek"]["last_error"] = ""
        state["tracks"]["deepseek"]["strategy_version"] = str(
            deepseek_result.get("strategy_version") or deepseek_strategy_version
        )
        state["last_deepseek_signal_at"] = now.isoformat(timespec="seconds")
        _log(state, "DeepSeek 周度模拟信号通过本地结构与股票池校验")
    elif deepseek_error:
        state["tracks"]["deepseek"]["pending"] = {"as_of": signal_day, "weights": {}}
        state["tracks"]["deepseek"]["last_signal_status"] = "调用或输出无效；下一交易日转为空仓"
        state["tracks"]["deepseek"]["last_error"] = deepseek_error[:300]
        state["tracks"]["deepseek"]["strategy_version"] = deepseek_strategy_version
        state["last_deepseek_signal_at"] = now.isoformat(timespec="seconds")
        _log(state, f"DeepSeek 信号未采用：{deepseek_error}", "warning")
    option_track = state["tracks"]["options"]
    if OPTIONS_TRACK_ENABLED and isinstance(option_report, dict) and option_report.get("captured_at") != option_track.get("last_snapshot_at"):
        okay, option_status = _mark_options(state, option_report, market_calendar[-1], now)
        option_track["last_snapshot_at"] = option_report.get("captured_at", "")
        if okay:
            proposals, reason = _generate_proposals(state, proposal_signal or {}, prices, option_report, now) if proposal_signal else ([], "等待冻结后的下一次信号")
            option_track["proposals"] = proposals
            _open_proposals(state, proposals, market_calendar[-1])
            option_track["last_error"] = "" if proposals or "没有符合规则" in reason or "没有符合流动性" in reason else reason
            if new_days and ("缺失" in reason or "陈旧" in reason or "错过" in reason):
                option_track["data_gaps"].append(f"{market_calendar[-1]} {reason}")
        else:
            option_track["proposals"] = []
            option_track["last_error"] = option_status
            if new_days:
                option_track["data_gaps"].append(f"{market_calendar[-1]} {option_status}")
    elif OPTIONS_TRACK_ENABLED and new_days:
        option_track["missing_snapshots"] = int(option_track.get("missing_snapshots", 0)) + 1
        option_track["proposals"] = []
        option_track["last_error"] = "本次没有期权快照；未生成新信号"
        option_track["data_gaps"].append(f"{market_calendar[-1]} 没有新鲜期权快照")
    state["last_option_signal"] = signal
    state["tracks"]["options"]["equity"] = _options_equity(state["tracks"]["options"])
    state["tracks"]["options"]["stress_equity"] = _options_equity(state["tracks"]["options"], stress=True)
    if option_track.get("curve"):
        option_track["curve"][-1]["equity"] = round(option_track["equity"], 2)
        option_track["curve"][-1]["stress_equity"] = round(option_track["stress_equity"], 2)
    state["tracks"]["options"]["status"] = "前瞻验证中" if OPTIONS_TRACK_ENABLED else "暂缓"
    save_state(state)
    return status_payload(state)


def record_error(message: str) -> dict:
    state = load_state()
    for track in state["tracks"].values():
        track["last_error"] = str(message)[:300]
    _log(state, message, "warning")
    save_state(state)
    return status_payload(state)
