"""美股期权防御。只读已接收的截面和有版本记录的日线，不进行交易。"""
from __future__ import annotations

import hashlib
import json
import math
import time
from datetime import date, datetime, timedelta, timezone
from statistics import fmean, stdev

from quant_system.calendar import is_trading_day, session_bounds
from quant_system.options.opra import _seconds, close_window, eligible_snapshot, gamma_regime_for, is_realtime_quote

# 研究样本固定，不按日后数据是否齐全替换标的。
SYMBOLS = ("SPY", "QQQ", "IWM", "NVDA", "AAPL", "MSFT", "GOOGL", "AVGO")
REQUIRED_DAYS = 60
DAILY_HISTORY = 120
STEP = 5
PARAMS = {"skew_z_threshold": 1.5, "gex_negative_floor_m": 0.0, "defense_scale": 0.35}


def _session(day: date, step: int = 1) -> date:
    day += timedelta(days=step)
    while not is_trading_day(day):
        day += timedelta(days=step)
    return day


def verified_sessions(con, now: datetime, session: date | None = None) -> dict:
    """同一标的只取最早有证据的截面。调度器可在收盘前核对当日进度。"""
    from quant_system.research_os.data_warehouse import _BOUND_OPTION_ROWS

    params = [int(now.timestamp())]
    if session is not None:
        params.append(str(session))
    result = con.execute(f"""
        SELECT * FROM {_BOUND_OPTION_ROWS} WHERE available_ts <= ? AND capture_key IS NOT NULL
    """ + (" AND as_of_date = ?" if session is not None else "") +
        " ORDER BY as_of_date, available_ts, coalesce(json_extract_string(try_cast(opra_proof as JSON), "
        "'$.observed'), replace(capture_key, 'Z', '')), replace(capture_key, 'Z', ''), symbol", params)
    columns = [c[0] for c in result.description]
    grouped = {}
    for values in result.fetchall():
        item = dict(zip(columns, values))
        day, symbol = item["as_of_date"], item["symbol"]
        try:
            stamp = date.fromisoformat(day)
            bounds = session_bounds(stamp)
            if not bounds or (session is None and (bounds[1] > now or symbol not in SYMBOLS)):
                continue
            daily = grouped.setdefault(stamp, {})
            if symbol in daily or not item["opra_proof"]:
                continue
            item["opra_proof"] = json.loads(item["opra_proof"])
        except (ValueError, TypeError, OverflowError):
            continue
        item["data_source"] = item["first_source"]
        if eligible_snapshot(item, symbol, day, min(bounds[1], now)):
            item["gamma_regime"] = gamma_regime_for(item["total_net_gex_m"])
            daily[symbol] = item
    return grouped


def _session_digest(daily):
    """锁定所选原件、当时可用的时间和计算输入，不能用后到版本重写既有成绩。"""
    fields = ("capture_key", "available_ts", "opra_proof", "first_source", "skew_25d",
              "term_ratio_30_90", "total_net_gex_m", "iv_30d", "iv_90d", "spot")
    values = [[sym, *(daily[sym][field] for field in fields)] for sym in SYMBOLS]
    return hashlib.sha256(json.dumps(values, sort_keys=True, allow_nan=False).encode()).hexdigest()


def freeze_before_change(con):
    """回扫撤证或写入新版本前，保存尚未出分的完整首段。"""
    n, latest, locked = con.execute("""
        SELECT count(*), max(as_of_date), (SELECT max(session_day) FROM opra_study_days)
        FROM options_surface_snapshots WHERE opra_proof IS NOT NULL
    """).fetchone()
    if n >= REQUIRED_DAYS * len(SYMBOLS) and (not locked or latest > locked.isoformat()):
        read_panel(con, datetime.now(timezone.utc), freeze=True)


def _study_digest(rows):
    return hashlib.sha256(json.dumps([(str(k), rows[k]) for k in sorted(rows)]).encode()).hexdigest()


def _read_locks(con, *, prices=False):
    """核对整组记录，不能因原有中间行被删就按新行情补写旧锁。"""
    query = ("SELECT evidence_id, digest FROM opra_study_prices" if prices else
             "SELECT session_day, digest FROM opra_study_days")
    rows = dict(con.execute(query + """
        UNION ALL SELECT NULL, digest FROM opra_study_seals WHERE is_price=? ORDER BY 1
    """, [prices]).fetchall())
    seal = rows.pop(None, None)
    if (rows or seal is not None) and (not rows or _study_digest(rows) != seal):
        raise ValueError("期权研究锁损坏，禁止补登记")
    return rows


def _extend_locks(con, locked, new, *, prices=False):
    if not new:
        return
    insert = ("INSERT INTO opra_study_prices " if prices else "INSERT INTO opra_study_days ")
    con.execute("BEGIN TRANSACTION")
    try:
        con.execute(insert + "SELECT unnest(?), unnest(?)", [list(new), list(new.values())])
        con.execute("INSERT OR REPLACE INTO opra_study_seals VALUES (?, ?)",
                    [prices, _study_digest({**locked, **new})])
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


def read_panel(con, now: datetime, *, freeze: bool = False) -> tuple[dict, dict]:
    """满六十日后锁住首段，不能事后挑选表现更好的时段。"""
    grouped = verified_sessions(con, now)
    locked = _read_locks(con)
    if locked and len(locked) < REQUIRED_DAYS:
        raise ValueError("期权研究日锁不完整")
    if locked and session_bounds(list(locked)[REQUIRED_DAYS - 1])[1] > now:
        # 回放到建锁以前只能查看，不能用后来补入的早期日期移动真实起点。
        freeze = False
        locked = {}
    start = min(locked, default=None)
    panel = {}
    gap = None
    for day, daily in sorted(grouped.items()):
        if start and day < start:
            continue
        expected = _session(next(reversed(panel))) if panel else start or day
        if expected != day or len(daily) != len(SYMBOLS):
            if start or len(panel) >= REQUIRED_DAYS:
                gap = expected.isoformat()
                break
            panel.clear()
        if len(daily) == len(SYMBOLS):
            if day in locked and _session_digest(daily) != locked[day]:
                gap = day.isoformat()
                break
            panel[day] = daily
    if start and not panel:
        gap = start.isoformat()
    if freeze and len(panel) >= REQUIRED_DAYS:
        _extend_locks(con, locked, {day: _session_digest(data) for day, data in panel.items() if day not in locked})
    if panel and not gap:
        due = _session(max(panel))
        if session_bounds(due)[1] <= now:
            gap = due.isoformat()
    stored, latest = con.execute(
        "SELECT count(DISTINCT as_of_date), max(as_of_date) FROM options_surface_snapshots"
    ).fetchone()
    stats = {
        "opra_locked": bool(locked) or (freeze and len(panel) >= REQUIRED_DAYS),
        "opra_days": len(panel), "opra_symbols": len(SYMBOLS) if panel else 0,
        "opra_stored_days": stored, "opra_stored_latest_date": latest,
        "opra_first_date": min(panel).isoformat() if panel else None,
        "opra_latest_date": max(panel).isoformat() if panel else None, "opra_gap_date": gap,
    }
    return panel, stats


def _valid_bar(o, h, low, c, v) -> bool:
    return (all(type(value) in (int, float) and math.isfinite(value) and value > 0
                for value in (o, h, low, c, v)) and low <= min(o, c) <= max(o, c) <= h)


def _same_daily_source(item, sym, receipt):
    return (item.get("symbol", sym) == sym and item.get("empty", False) is False
            and item.get("source", "schwab") in ("schwab", "schwab_1d_bvc")
            and item.get("venue", "schwab") == "schwab" and is_realtime_quote(receipt, item))


def _complete_daily(ts, receipt, *sources):
    """日线标签只表示交易日。上游另给出的时间必须在收盘和本机收件之间。"""
    day = datetime.fromtimestamp(ts, timezone.utc).date()
    close = int(session_bounds(day)[1].timestamp())
    try:
        for source in sources:
            if "available_date" in source and str(source["available_date"]).strip() < day.isoformat():
                return False
            for key in ("received_ts", "available_ts", "captured_utc"):
                if key in source and not close <= _seconds(source[key]) <= _seconds(receipt):
                    return False
    except (ValueError, OverflowError, OSError):
        return False
    return True


def sync_daily(client, symbols: list[str], now: datetime, db_path) -> dict[str, int]:
    """只读嘉信常规时段日线。封存首份完整日线，不覆盖公用行情，不回填接收时间。"""
    from quant_system.research_os.data_warehouse import _record_bar_receipt, warehouse_connection

    counts = dict.fromkeys(symbols, 0)
    started = time.monotonic()
    closing = close_window(now)
    for sym in symbols:
        if closing and not close_window(now + timedelta(seconds=time.monotonic() - started)):
            break
        try:
            response = client.get_price_history_every_day(
                sym, start_datetime=now - timedelta(days=365), end_datetime=now, need_extended_hours_data=False,
            )
            if response.status_code != 200:
                continue
            body = response.json()
            if body.get("symbol") != sym or not isinstance(body.get("candles"), list):
                continue
            rows = {}
            for bar in body["candles"]:
                ms = bar.get("datetime") if isinstance(bar, dict) else None
                if type(ms) is not int or not 0 < ms <= now.timestamp() * 1000:
                    continue
                ts = ms // 86_400_000 * 86_400
                day = datetime.fromtimestamp(ts, timezone.utc).date()
                if ts + 86_400 > now.timestamp() or not is_trading_day(day):
                    continue
                prices = tuple(bar.get(k) for k in ("open", "high", "low", "close", "volume"))
                rows[ts] = (prices, bar) if ts not in rows and _valid_bar(*prices) else None
        except Exception:
            # 单个请求失败时保留其余标的，不泄漏客户端异常中的账户信息。
            continue
        if not rows:
            continue
        with warehouse_connection(db_path) as con:
            received = _record_bar_receipt(con)
            available = (received + 999_999_999) // 1_000_000_000
            receipt = str(received)
            if _seconds(receipt) < _seconds(now.isoformat()) or not _same_daily_source(body, sym, receipt):
                continue
            valid = [(sym, ts, *entry[0]) for ts, entry in rows.items()
                     if entry and _same_daily_source(entry[1], sym, receipt)
                     and _complete_daily(ts, receipt, body, entry[1])]
            if not valid:
                continue
            con.execute("BEGIN TRANSACTION")
            try:
                con.executemany("INSERT OR IGNORE INTO opra_daily_prices VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                [(*row, received, available) for row in valid])
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
            counts[sym] = len(valid)
    return counts


def _prices(con, now, *, receipts=None):
    """只读专用原始日线。公用库容许按收盘补开盘，不能用作模拟成交。"""
    rows = con.execute("""
        SELECT symbol, ts, o, h, l, c, v, received_ns, available_ts
        FROM opra_daily_prices WHERE available_ts <= ?
    """, [int(now.timestamp())]).fetchall()
    prices = {}
    for sym, ts, o, h, low, c, v, received, available in rows:
        if (sym not in SYMBOLS or ts <= 0 or ts % 86400 or not received or not available
                or not (ts + 86400) * 10**9 <= received <= available * 10**9
                or not _valid_bar(o, h, low, c, v)):
            continue
        day = datetime.fromtimestamp(ts, timezone.utc).date()
        prices[day, sym] = (available, o, c)
        if receipts is not None:
            receipts[day, sym] = received
    return prices


def _price(prices, day, sym, cutoff, *, opening=False):
    """专表只保留首个有效版本，截止时还不可见则不计。"""
    quote = prices.get((day, sym))
    if not quote or quote[0] > cutoff:
        return None
    return quote[1 if opening else 2]


def _seal_prices(con, days, prices, receipts, now):
    """锁住当时已用的收盘历史和每次开盘。其他字段、未来日期不参与比较。"""
    locked = _read_locks(con, prices=True)
    new = {}

    def verify(key, dates, cutoff, opening=False):
        data = []
        for day in dates:
            for sym in SYMBOLS:
                value = _price(prices, day, sym, cutoff, opening=opening)
                if value is None:
                    return key not in locked  # 未齐不登记，原计算仍逐项拒绝缺价。
                data.append((day.isoformat(), sym, value, prices[day, sym][0], receipts[day, sym]))
        digest = hashlib.sha256(json.dumps(data, allow_nan=False).encode()).hexdigest()
        if key in locked:
            return locked[key] == digest
        new[key] = digest
        return True

    first_issue, bad_open = len(days), None
    for i in range(20, len(days), STEP):
        decision = days[i]
        prior = []
        day = decision
        for _ in range(DAILY_HISTORY):
            day = _session(day, -1)
            prior.append(day)
        if not verify(f"C{decision}", prior, int(session_bounds(decision)[1].timestamp())):
            first_issue = i
            break
        if i < REQUIRED_DAYS:
            continue
        day = decision
        for _ in range(STEP + 1):
            day = _session(day)
            until = session_bounds(_session(day))[1]
            if until > now:
                break
            if not verify(f"O{day}", [day], int(until.timestamp()), opening=True):
                first_issue, bad_open = i, day
                break
        if first_issue == i:
            break
    _extend_locks(con, locked, new, prices=True)
    return first_issue, bad_open


def _history(prices, day):
    cutoff = int(session_bounds(day)[1].timestamp())
    closes = {symbol: [] for symbol in SYMBOLS}
    for i in range(DAILY_HISTORY):
        day = _session(day, -1)
        for sym, values in closes.items():
            if len(values) == i:
                value = _price(prices, day, sym, cutoff)
                if value is not None:
                    values.append(value)
    return closes


def missing_daily(con, symbols, day, now):
    """由已入库的连续交易日决定是否补采，不能仅凭接口返回的行数判断。"""
    if not symbols:
        return []
    history = _history(_prices(con, now), day)
    return [s for s in SYMBOLS if s in symbols and len(history[s]) < DAILY_HISTORY]


def stock_coverage(con, panel, now):
    """逐个核对已经到达的决策日，迟到的日线不能补齐历史缺口。"""
    if not panel:
        return {}, None
    days = list(panel)
    prices = _prices(con, now)
    counts = dict.fromkeys(SYMBOLS, DAILY_HISTORY)
    for day in days[20::STEP] or days[-1:]:
        history = _history(prices, day)
        counts = {sym: min(n, len(history[sym])) for sym, n in counts.items() if history[sym]}
    prior = _session(day, -1)
    return counts, int(session_bounds(prior)[1].timestamp()) if counts else None


def _weights(panel, prices, days, i):
    history = _history(prices, days[i])
    baseline, defended = [], []
    for sym, closes in history.items():
        if len(closes) < DAILY_HISTORY:
            return None
        weight = 1 / len(SYMBOLS) if closes[0] > fmean(closes[:20]) else 0.0
        prior = [panel[d][sym]["skew_25d"] for d in days[i-20:i]]
        current = panel[days[i]][sym]
        sd = stdev(prior)
        defend = (sd > 0 and current["skew_25d"] - fmean(prior) > PARAMS["skew_z_threshold"] * sd
                  and current["term_ratio_30_90"] > 1 and current["total_net_gex_m"] < PARAMS["gex_negative_floor_m"])
        baseline.append(weight)
        defended.append(weight * PARAMS["defense_scale"] if defend else weight)
    return baseline, defended


def score(blocks, bps):
    """连续持有并按实际仓位差换手。同时解出扣费后的可买金额，不能透支。"""
    fee = bps / 10000
    holdings = [0.] * len(SYMBOLS)
    value = peak = 1.0
    drawdown = turnover = 0.0
    changes = []
    for index, (weights, prices) in enumerate(blocks):
        before = value
        # 费用小于千分之一，迭代八次的误差小于双精度舍入误差。
        net = value
        for _ in range(8):
            traded = sum(abs(w * net - old) for w, old in zip(weights, holdings))
            net = value - traded * fee
        turnover += traded
        cash = net * (1 - sum(weights))
        holdings = [w * net for w in weights]
        drawdown = max(drawdown, 1 - net / peak)
        for i in range(len(prices) - 1):
            holdings = [p * b / a for p, a, b in zip(holdings, prices[i], prices[i+1])]
            value = cash + sum(holdings)
            if index == len(blocks) - 1 and i == len(prices) - 2:
                turnover += sum(holdings)
                value -= fee * sum(holdings)
            peak = max(peak, value)
            drawdown = max(drawdown, 1 - value / peak)
            changes.append(value / before - 1)
            before = value
    sd = stdev(changes) if len(changes) > 1 else 0.0
    return {"net_return_pct": (value - 1) * 100, "fees_pct": fee * turnover * 100, "turnover": turnover,
            "max_drawdown_pct": drawdown * 100,
            "sharpe": fmean(changes) * math.sqrt(252) / sd if sd > 0 else None}


def evaluate(db_path, *, now: datetime | None = None) -> dict:
    """首段六十日只作准备。第六十一日起，每五个交易日收盘定权，次日开盘执行。"""
    from quant_system.research_os.data_warehouse import warehouse_connection

    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("截止时间必须包含时区")
    with warehouse_connection(db_path) as con:
        panel, stats = read_panel(con, now, freeze=True)
        days = list(panel)
        result = {
            "opra_days": len(days), "opra_gap_date": stats["opra_gap_date"], "completed_blocks": 0,
            "enough_for_rejection": False, "eligible_for_promotion": False, "price_only": True,
        }
        if stats["opra_locked"] and stats["opra_gap_date"] and len(days) <= REQUIRED_DAYS:
            return {**result, "reason": f"{stats['opra_gap_date']} 已锁定样本中断，禁止续接"}
        if len(days) <= REQUIRED_DAYS:
            return {**result, "reason": "前六十个交易日只用于准备，等待第一笔样本外决策"}
        if not stats["opra_locked"]:
            return {**result, "reason": "回放日期早于已有锁，禁止另选起点"}
        receipts = {}
        prices = _prices(con, now, receipts=receipts)
        issue, bad_open = _seal_prices(con, days, prices, receipts, now)
        if issue < REQUIRED_DAYS:
            return {**result, "reason": f"{days[issue]} 准备所用日线已变化"}

    base_sum = reduced_sum = 0.0
    for i in range(20, REQUIRED_DAYS, STEP):
        pair = _weights(panel, prices, days, i)
        if pair is None:
            return {**result, "reason": f"{days[i]} 当时可见的历史日线不足"}
        base_sum += sum(pair[0])
        reduced_sum += sum(pair[1])
    if not base_sum:
        return {**result, "reason": "准备段没有基准仓位，无法固定对照仓位"}
    fixed = reduced_sum / base_sum
    groups = {"baseline": [], "fixed": [], "opra": []}
    reason = ""
    events = primary_events = 0
    interrupted = None
    for i in range(REQUIRED_DAYS, len(days), STEP):
        pair = _weights(panel, prices, days, i)
        if pair is None:
            reason = f"{days[i]} 缺少决策前已收到的完整日线"
            break
        base, reduced = pair
        # 先固定所有权重。之后才读取成交日和持仓期价格，不根据缺价剔除个股。
        incomplete = i + STEP + 2 >= len(days)
        if incomplete and not stats["opra_gap_date"]:
            result["pending_decision"] = str(days[i])
            break
        if i == issue and not bad_open:
            reason = f"{days[i]} 决策所用日线已变化"
            break
        entry = day = _session(days[i])
        opens = []
        for _ in range(STEP + 1):
            following = _session(day)
            cutoff = int(session_bounds(following)[1].timestamp())
            if cutoff > now.timestamp():
                break
            if day == bad_open:
                reason = f"{day} 成交所用日线已变化"
                break
            row = [_price(prices, day, s, cutoff, opening=True) for s in SYMBOLS]
            if None in row:
                reason = f"{day} 缺少可核验开盘价，停止计算"
                break
            opens.append(row)
            exit_day = day
            day = following
        weights = {"baseline": base, "fixed": [w * fixed for w in base], "opra": reduced}
        if incomplete or len(opens) != STEP + 1:
            # 期权中断不抹掉已有仓位。按最后可核实的开盘估算清仓，诊断账不参与裁决。
            if interrupted is None:
                interrupted = {key: list(blocks) for key, blocks in groups.items()}
                result["interrupted_exposure"] = dict(first_decision=str(days[i]), entry=str(entry),
                                                       observed_days=0, entry_confirmed=bool(opens),
                                                       last_observed=str(entry) if opens else None,
                                                       diagnostic_only=True, as_of_following_close=True)
            trace = result["interrupted_exposure"]
            if len(opens) >= 2:
                for key, blocks in interrupted.items():
                    blocks.append((weights[key], opens))
                    trace[key] = score(blocks, 5)
                trace["observed_days"] += len(opens) - 1
                trace["last_observed"] = str(exit_day)
            if len(opens) != STEP + 1:
                break
            continue
        if not groups["baseline"]:
            result.update(first_decision=str(days[i]), first_entry=str(entry))
        for key in groups:
            groups[key].append((weights[key], opens))
        events += sum(a > b for a, b in zip(base, reduced))
        if len(groups["baseline"]) == 24:
            primary_events = events
        result.update(last_exit=str(exit_day), completed_blocks=len(groups["baseline"]))
    if stats["opra_gap_date"]:
        reason = reason or f"{stats['opra_gap_date']} 期权样本中断，禁止拼接下一段"
    if reason:
        result["stopped_reason"] = reason
    if not result["completed_blocks"]:
        return {**result, "reason": reason or "首个样本外持仓期尚无完整开盘记录"}

    result.update({k: score(v, 5) for k, v in groups.items()})
    result.update(fee_bps_one_way=5, stress_bps_one_way=10, stress={k: score(v, 10) for k, v in groups.items()},
                  defense_events=events, fixed_scale=fixed, oos_days=STEP * result["completed_blocks"])
    # 只按首批二十四段执行一次淘汰条件，后续观察不改写本次结论。
    primary = {key: score(blocks[:24], 5) for key, blocks in groups.items()}
    drawdown = primary["baseline"]["max_drawdown_pct"]
    result["oos_sharpe"] = primary["opra"]["sharpe"]
    result["dd_reduction_pct"] = (1 - primary["opra"]["max_drawdown_pct"] / drawdown) * 100 if drawdown else None
    if result["completed_blocks"] >= 24:
        result["primary"] = primary
        reason = ""
        if not primary_events or not drawdown or result["oos_sharpe"] is None:
            reason = "首批样本没有触发防御或比较指标无法定义"
    else:
        reason = reason or "尚未完成二十四个不重叠的五日观察段"
    result.update(reason=reason, enough_for_rejection=not reason)
    return result
