"""模拟盘实测交易复盘与迭代进化诊断引擎（只读汇总账本与事件日志，绝不擅自改写实盘参数）。"""

from __future__ import annotations

import json
import math
import os
import statistics
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from quant_system.paths import EVOLUTION_REPORT_PATH, LOGS_DIR, PAPER_LEDGER_PATH


def _parse_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = str(raw).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix="evo-", suffix=".tmp", delete=False
        ) as fh:
            tmp = Path(fh.name)
            fh.write(json.dumps(payload, ensure_ascii=False, indent=2))
        os.replace(tmp, path)
    except OSError:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _load_order_tags(logs_dir: Path) -> tuple[dict[str, dict], list[tuple[datetime | None, str, str, dict]]]:
    """从 logs/*.jsonl 提取每笔下单关联的入场形态 (`entry_mode`) 与出场类型 (`exit_type`)。"""
    order_tags: dict[str, dict] = {}
    signals: list[tuple[datetime | None, str, str, dict]] = []
    if not logs_dir.is_dir():
        return order_tags, signals

    latest_buy_mode: dict[str, str] = {}
    latest_sell_exit: dict[str, tuple[str, str]] = {}
    for path in sorted(logs_dir.glob("*.jsonl")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            ev = str(row.get("event") or "")
            data = row.get("data") or {}
            if not isinstance(data, dict):
                continue
            sym = str(data.get("symbol") or "").strip().upper()
            ts = _parse_iso(row.get("time"))
            if ev == "signal" and sym:
                act = str(data.get("action") or "").upper()
                signals.append((ts, sym, act, data))
                if act == "BUY":
                    mode = str(data.get("mode") or "").strip()
                    if mode:
                        latest_buy_mode[sym] = mode
                elif act == "SELL":
                    ex_type = str(data.get("exit_type") or "").strip()
                    reason = str(data.get("reason") or "").strip()
                    if ex_type or reason:
                        latest_sell_exit[sym] = (ex_type or _infer_exit_from_reason(reason), reason)
            elif ev == "order" and sym:
                oid = str(data.get("order_id") or "").strip()
                side = str(data.get("side") or "").upper()
                reason = str(data.get("reason") or "").strip()
                if not oid:
                    continue
                if side == "BUY":
                    entry_mode = latest_buy_mode.get(sym) or _infer_entry_from_reason(reason)
                    order_tags[oid] = {"entry_mode": entry_mode, "reason": reason}
                elif side == "SELL":
                    ex_t, sig_r = latest_sell_exit.get(sym, ("", ""))
                    order_tags[oid] = {
                        "exit_type": ex_t or _infer_exit_from_reason(reason or sig_r),
                        "reason": reason or sig_r,
                    }
    return order_tags, signals


def _infer_entry_from_reason(reason: str) -> str:
    if "抄底" in reason or "DIP_REVERSAL" in reason:
        return "DIP_REVERSAL"
    if "龙头" in reason or "趋势" in reason or "TREND_LEADER" in reason:
        return "TREND_LEADER"
    if "月度调仓" in reason:
        return "MONTHLY_REBALANCE"
    return "OTHER"


def _infer_exit_from_reason(reason: str) -> str:
    if "硬止损" in reason or "紧止损" in reason or "HARD_STOP" in reason:
        return "HARD_STOP"
    if "移动止盈" in reason or "TRAILING_STOP" in reason:
        return "TRAILING_STOP"
    if "VWAP" in reason or "INTRADAY_VWAP_TOP" in reason:
        return "INTRADAY_VWAP_TOP"
    if "动能衰竭" in reason or "EXHAUSTION_TOP" in reason:
        return "EXHAUSTION_TOP"
    if "熊市超跌" in reason or "BEAR_DIP_TP" in reason:
        return "BEAR_DIP_TP"
    if "趋势破位" in reason or "TREND_BREAK" in reason:
        return "TREND_BREAK"
    if "AI红灯" in reason or "AI_RED_EXIT" in reason:
        return "AI_RED_EXIT"
    if "轮动" in reason or "ROTATE" in reason:
        return "ROTATE_OUT"
    if "月度调仓" in reason:
        return "MONTHLY_REBALANCE"
    return "OTHER"


def _summarize_bucket(rows: list[dict]) -> dict[str, dict]:
    buckets: dict[str, list[dict]] = {}
    for row in rows:
        key = str(row.get("key") or "OTHER")
        buckets.setdefault(key, []).append(row)
    out: dict[str, dict] = {}
    for key, items in sorted(buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        rets = [float(x["return_pct"]) for x in items]
        pnls = [float(x["pnl_usd"]) for x in items]
        wins = [r for r in rets if r > 0.0]
        out[key] = {
            "trades": len(items),
            "win_rate": round(len(wins) / len(items), 4),
            "avg_return_pct": round(sum(rets) / len(rets), 2),
            "total_pnl_usd": round(sum(pnls), 2),
        }
    return out


def _summarize_genome_payload(raw: dict, source_path: Path) -> dict:
    """从 evolved_genome.json 提取统一只读的 V4.5 自进化基因舱摘要。"""
    tel = raw.get("telemetry") if isinstance(raw.get("telemetry"), dict) else {}
    sym_raw = raw.get("sym_evo") if isinstance(raw.get("sym_evo"), dict) else {}
    csevo_raw = raw.get("csevo") if isinstance(raw.get("csevo"), dict) else {}
    faci_raw = raw.get("faci") if isinstance(raw.get("faci"), dict) else {}

    orgs = sym_raw.get("organisms") if isinstance(sym_raw.get("organisms"), list) else []
    generation = int(tel.get("generation", sym_raw.get("generation", raw.get("generation", 0))) or 0)
    total_culled = int(tel.get("total_culled", sym_raw.get("total_culled", raw.get("total_culled", 0))) or 0)
    total_graduated = int(
        tel.get("total_graduated", sym_raw.get("total_graduated", raw.get("total_graduated", 0))) or 0
    )

    if "nursery_count" in tel:
        nursery_count = int(tel.get("nursery_count") or 0)
    elif orgs:
        nursery_count = sum(1 for o in orgs if isinstance(o, dict) and not bool(o.get("is_graduated", False)))
    else:
        nursery_count = int(raw.get("nursery_count", 0) or 0)

    population_size = int(tel.get("population_size", len(orgs) if orgs else raw.get("population_size", 0)) or 0)

    top_formulas = tel.get("top_formulas") if isinstance(tel.get("top_formulas"), list) else raw.get("top_formulas")
    if not isinstance(top_formulas, list):
        top_formulas = []
        if sym_raw and orgs:
            try:
                from quant_system.experimental.self_evolving_sym import SelfEvolvingSymbolicEngine

                top_formulas = SelfEvolvingSymbolicEngine.from_dict(sym_raw).top_formulas(k=3)
            except Exception:  # noqa: BLE001
                top_formulas = []

    top_formula = str(tel.get("top_formula") or raw.get("top_formula") or "")
    if not top_formula and top_formulas and isinstance(top_formulas[0], dict):
        top_formula = str(top_formulas[0].get("formula") or "")
    top_formula_ic = float(tel.get("top_formula_ic", raw.get("top_formula_ic", 0.0)) or 0.0)
    if top_formula_ic == 0.0 and top_formulas and isinstance(top_formulas[0], dict):
        top_formula_ic = float(top_formulas[0].get("ema_ic", 0.0) or 0.0)

    csevo_weights = (
        tel.get("csevo_weights")
        if isinstance(tel.get("csevo_weights"), dict)
        else (
            csevo_raw.get("posterior")
            if isinstance(csevo_raw.get("posterior"), dict)
            else (raw.get("csevo_weights") if isinstance(raw.get("csevo_weights"), dict) else {})
        )
    )
    csevo_clean = {str(k): round(float(v), 6) for k, v in csevo_weights.items() if isinstance(v, (int, float))}
    if not csevo_clean:
        csevo_clean = {"v3_anchor": 0.18, "v4_wdro": 0.54, "v45_sym_evo": 0.28}

    adahedge_weights = (
        tel.get("adahedge_weights")
        if isinstance(tel.get("adahedge_weights"), dict)
        else (raw.get("adahedge_weights") if isinstance(raw.get("adahedge_weights"), dict) else {})
    )
    if not adahedge_weights and isinstance(faci_raw.get("expert_names"), list) and isinstance(faci_raw.get("weights"), list):
        adahedge_weights = {
            str(n): round(float(w), 6)
            for n, w in zip(faci_raw["expert_names"], faci_raw["weights"])
            if isinstance(w, (int, float))
        }
    else:
        adahedge_weights = {
            str(k): round(float(v), 6) for k, v in adahedge_weights.items() if isinstance(v, (int, float))
        }

    return {
        "initialized": True,
        "source_path": str(source_path),
        "experimental_mode": str(tel.get("experimental_mode") or raw.get("experimental_mode") or "csevo"),
        "as_of_date": tel.get("as_of_date") or raw.get("last_processed_date"),
        "generation": generation,
        "total_culled": total_culled,
        "total_graduated": total_graduated,
        "nursery_count": nursery_count,
        "population_size": population_size,
        "top_formula": top_formula,
        "top_formula_ic": round(top_formula_ic, 6),
        "top_formulas": top_formulas[:3],
        "csevo_weights": csevo_clean,
        "adahedge_weights": adahedge_weights,
    }


def _load_self_evolving_genome(ledger_path: Path, genome_path: Path | None = None) -> dict:
    """只读加载 evolved_genome.json（若不存在则安全返回初始种子育苗状态）。"""
    candidates: list[Path] = []
    if genome_path is not None:
        candidates.append(Path(genome_path))
    else:
        candidates.append(ledger_path.parent / "evolved_genome.json")
        if ledger_path.parent.name == "paper":
            candidates.append(ledger_path.parent.parent / "evolved_genome.json")

    for cand in candidates:
        if not cand.is_file():
            continue
        try:
            raw = json.loads(cand.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(raw, dict):
            return _summarize_genome_payload(raw, cand)

    return {
        "initialized": False,
        "source_path": None,
        "experimental_mode": "csevo",
        "as_of_date": None,
        "generation": 0,
        "total_culled": 0,
        "total_graduated": 0,
        "nursery_count": 0,
        "population_size": 0,
        "top_formula": "",
        "top_formula_ic": 0.0,
        "top_formulas": [],
        "csevo_weights": {"v3_anchor": 0.18, "v4_wdro": 0.54, "v45_sym_evo": 0.28},
        "adahedge_weights": {},
    }


def _finite_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if math.isfinite(f) else None


def compute_portfolio_risk_metrics(
    daily_equity: dict | None,
    *,
    closed_trades: list[dict] | None = None,
    positions: dict | None = None,
    cash: float | None = None,
    initial_capital: float = 10_000.0,
) -> dict:
    """计算机构级组合尾部风险与集中度指标（Sortino / Calmar / MaxDD / VaR95 / CVaR95 / HHI）。"""
    points: list[tuple[str, float]] = []
    if isinstance(daily_equity, dict):
        for day_key in sorted(daily_equity.keys()):
            row = daily_equity.get(day_key)
            if not isinstance(row, dict):
                continue
            raw_eq = row["last_equity"] if row.get("last_equity") is not None else row.get("start_equity")
            eq_val = _finite_float(raw_eq)
            if eq_val is not None and eq_val > 0.0:
                points.append((str(day_key), eq_val))

    # 权益序列最大回撤与日收益率
    peak = 0.0
    daily_max_dd = 0.0
    daily_rets: list[float] = []
    prev_eq: float | None = None
    for _day, eq in points:
        if eq > peak:
            peak = eq
        if peak > 0.0:
            daily_max_dd = min(daily_max_dd, eq / peak - 1.0)
        if prev_eq is not None and prev_eq > 0.0:
            daily_rets.append(eq / prev_eq - 1.0)
        prev_eq = eq

    # 只有 1 天数据时，尝试用当日 start_equity -> last_equity 捕捉日内变化
    if len(points) == 1 and isinstance(daily_equity, dict):
        only_row = daily_equity.get(points[0][0]) or {}
        st_eq = _finite_float(only_row.get("start_equity"))
        la_eq = _finite_float(only_row.get("last_equity"))
        if st_eq is not None and la_eq is not None and st_eq > 0.0 and la_eq > 0.0:
            r0 = la_eq / st_eq - 1.0
            if abs(r0) > 1e-12:
                daily_rets.append(r0)
                daily_max_dd = min(daily_max_dd, r0)

    return_source = "insufficient"
    rets_for_tail: list[float] = []
    max_dd = daily_max_dd
    annual_scale = math.sqrt(252.0)
    if len(daily_rets) >= 2:
        return_source = "daily_equity"
        rets_for_tail = daily_rets
    elif closed_trades:
        trade_rets: list[float] = []
        for t in closed_trades:
            if not isinstance(t, dict):
                continue
            rp = _finite_float(t.get("return_pct"))
            if rp is not None:
                trade_rets.append(rp / 100.0)
        if trade_rets:
            return_source = "closed_trades"
            rets_for_tail = trade_rets
            annual_scale = 1.0
            eq_t = 1.0
            pk_t = 1.0
            trade_dd = 0.0
            for tr in trade_rets:
                eq_t *= max(1e-6, 1.0 + max(-0.99, tr))
                pk_t = max(pk_t, eq_t)
                trade_dd = min(trade_dd, eq_t / pk_t - 1.0)
            max_dd = trade_dd
    elif len(daily_rets) == 1:
        return_source = "daily_equity"
        rets_for_tail = daily_rets

    sortino = 0.0
    calmar = 0.0
    var_95 = 0.0
    cvar_95 = 0.0
    if rets_for_tail:
        ranked = sorted(rets_for_tail)
        var_idx = max(0, math.floor((len(ranked) - 1) * 0.05))
        var_95 = ranked[var_idx]
        tail = [r for r in ranked if r <= var_95]
        cvar_95 = statistics.fmean(tail) if tail else var_95

        # Sortino 需足够样本（>= 5）避免 1 天微跌触发 -15.87 等短窗口伪极值
        if len(rets_for_tail) >= 5:
            avg_r = statistics.fmean(rets_for_tail)
            downside = math.sqrt(statistics.fmean(min(0.0, r) ** 2 for r in rets_for_tail))
            if downside > 1e-6:
                sortino = max(-99.99, min(99.99, avg_r / downside * annual_scale))

        # Calmar 仅在 daily_equity 源下计算（绝不混用 closed_trades 回撤），并对短窗口做防溢出保护
        if return_source == "daily_equity" and len(points) >= 2 and points[0][1] > 0.0 and daily_max_dd < -1e-6:
            total_ratio = points[-1][1] / points[0][1]
            if total_ratio > 0.0:
                if len(daily_rets) >= 20:
                    years = len(daily_rets) / 252.0
                    # 用 log + clamp 彻底杜绝 OverflowError
                    log_ann = max(-10.0, min(5.0, math.log(total_ratio) / years))
                    eff_ret = math.expm1(log_ann)
                elif len(daily_rets) >= 5:
                    # 5~19 天短样本使用未年化累计收益率 / 最大回撤，避免指数外推到上万倍
                    eff_ret = total_ratio - 1.0
                else:
                    eff_ret = 0.0
                if eff_ret != 0.0:
                    calmar = max(-99.99, min(99.99, eff_ret / abs(daily_max_dd)))

    # 持仓集中度 HHI 与有效持股数：按持仓总市值 total_mv 归一化（sum(w_i)=1，无论现金多少或是否1.35x融资，严格满足 1/N <= HHI <= 1 且 1 <= N_eff <= N）
    pos_vals: list[float] = []
    if isinstance(positions, dict):
        for p in positions.values():
            if not isinstance(p, dict):
                continue
            qty = _finite_float(p.get("quantity")) or 0.0
            if qty <= 1e-6:
                continue
            mv = _finite_float(p.get("market_value")) or 0.0
            if mv <= 0.0:
                ap = _finite_float(p.get("avg_price")) or 0.0
                mv = qty * ap
            if mv > 0.0 and math.isfinite(mv):
                pos_vals.append(mv)
    total_mv = sum(pos_vals)
    eff_cash = _finite_float(cash)
    init_cap = _finite_float(initial_capital) or 10_000.0
    if points:
        total_eq = points[-1][1]
    elif eff_cash is not None:
        total_eq = eff_cash + total_mv
    else:
        total_eq = max(init_cap, total_mv)

    if total_mv > 1e-6 and pos_vals:
        inv_weights = [mv / total_mv for mv in pos_vals]
        hhi = sum(w * w for w in inv_weights)
        n_eff = (1.0 / hhi) if hhi > 1e-9 else 0.0
    else:
        hhi = 0.0
        n_eff = 0.0

    if total_eq > 1e-6 and eff_cash is not None:
        cash_weight_pct = max(-100.0, min(100.0, eff_cash / total_eq * 100.0))
    else:
        cash_weight_pct = 100.0 if not pos_vals else max(-100.0, min(100.0, (1.0 - total_mv / max(total_eq, 1e-6)) * 100.0))

    return {
        "sortino": round(float(sortino), 3),
        "calmar": round(float(calmar), 3),
        "max_drawdown_pct": round(float(max_dd) * 100.0, 2),
        "var_95_pct": round(float(var_95) * 100.0, 2),
        "cvar_95_pct": round(float(cvar_95) * 100.0, 2),
        "concentration_hhi": round(float(hhi), 4),
        "effective_positions_n": round(float(n_eff), 2),
        "cash_weight_pct": round(float(cash_weight_pct), 1),
        "sample_days": len(points),
        "return_source": return_source,
    }


def build_evolution_report(
    *,
    ledger_path: Path = PAPER_LEDGER_PATH,
    logs_dir: Path = LOGS_DIR,
    save_path: Path | None = EVOLUTION_REPORT_PATH,
    genome_path: Path | None = None,
) -> dict:
    """按 FIFO 配对模拟盘全部成交，生成分形态/分出场类型胜率、盈亏归因与 V4.5 自进化基因舱诊断报告。"""
    l_path = Path(ledger_path)
    l_dir = Path(logs_dir)
    order_tags, _signals = _load_order_tags(l_dir)
    self_evolving_genome = _load_self_evolving_genome(l_path, genome_path=genome_path)

    fills: list[dict] = []
    positions_count = 0
    ledger: dict = {}
    if l_path.is_file():
        try:
            parsed_ledger = json.loads(l_path.read_text(encoding="utf-8"))
            if isinstance(parsed_ledger, dict):
                ledger = parsed_ledger
        except (OSError, json.JSONDecodeError):
            ledger = {}
        if ledger:
            raw_fills = ledger.get("fills") or []
            if isinstance(raw_fills, list):
                fills = [f for f in raw_fills if isinstance(f, dict)]
            raw_pos = ledger.get("positions") or {}
            if isinstance(raw_pos, dict):
                positions_count = sum(1 for v in raw_pos.values() if isinstance(v, dict) and float(v.get("quantity") or 0) > 1e-6)

    # 按时间先后 FIFO 配对 BUY -> SELL
    lots_by_sym: dict[str, list[dict]] = {}
    closed_trades: list[dict] = []

    for fill in fills:
        sym = str(fill.get("symbol") or "").strip().upper()
        side = str(fill.get("side") or "").strip().upper()
        qty = float(fill.get("quantity") or 0.0)
        price = float(fill.get("price") or 0.0)
        oid = str(fill.get("order_id") or "").strip()
        ts = _parse_iso(fill.get("timestamp"))
        if not sym or qty <= 1e-6 or price <= 0.0:
            continue

        tag = order_tags.get(oid, {})
        if side == "BUY":
            lots_by_sym.setdefault(sym, []).append({
                "qty": qty,
                "price": price,
                "ts": ts,
                "entry_mode": str(tag.get("entry_mode") or "OTHER"),
            })
        elif side == "SELL":
            rem_sell = qty
            exit_type = str(tag.get("exit_type") or "OTHER")
            lots = lots_by_sym.get(sym) or []
            while rem_sell > 1e-6 and lots:
                lot = lots[0]
                matched = min(rem_sell, float(lot["qty"]))
                entry_px = float(lot["price"])
                pnl_usd = (price - entry_px) * matched
                ret_pct = (price / entry_px - 1.0) * 100.0
                hold_hours = (
                    max(0.0, (ts - lot["ts"]).total_seconds() / 3600.0)
                    if (ts is not None and lot["ts"] is not None)
                    else 0.0
                )
                closed_trades.append({
                    "symbol": sym,
                    "quantity": round(matched, 4),
                    "entry_price": round(entry_px, 4),
                    "exit_price": round(price, 4),
                    "pnl_usd": round(pnl_usd, 4),
                    "return_pct": round(ret_pct, 4),
                    "hold_hours": round(hold_hours, 2),
                    "entry_mode": lot["entry_mode"],
                    "exit_type": exit_type,
                    "closed_at": ts.isoformat() if ts else "",
                })
                lot["qty"] = round(float(lot["qty"]) - matched, 6)
                rem_sell = round(rem_sell - matched, 6)
                if lot["qty"] <= 1e-6:
                    lots.pop(0)

    n_closed = len(closed_trades)
    if n_closed > 0:
        wins = [t["return_pct"] for t in closed_trades if t["return_pct"] > 0.0]
        losses = [t["return_pct"] for t in closed_trades if t["return_pct"] <= 0.0]
        gross_win = sum(max(0.0, t["pnl_usd"]) for t in closed_trades)
        gross_loss = abs(sum(min(0.0, t["pnl_usd"]) for t in closed_trades))
        win_rate = round(len(wins) / n_closed, 4)
        avg_win_pct = round(sum(wins) / len(wins), 2) if wins else 0.0
        avg_loss_pct = round(sum(losses) / len(losses), 2) if losses else 0.0
        profit_factor = round(gross_win / gross_loss, 2) if gross_loss > 1e-9 else (99.0 if gross_win > 0 else 0.0)
        expectancy_pct = round(sum(t["return_pct"] for t in closed_trades) / n_closed, 2)
        avg_hold_hours = round(sum(t["hold_hours"] for t in closed_trades) / n_closed, 1)
        realized_pnl_usd = round(sum(t["pnl_usd"] for t in closed_trades), 2)
    else:
        win_rate = 0.0
        avg_win_pct = 0.0
        avg_loss_pct = 0.0
        profit_factor = 0.0
        expectancy_pct = 0.0
        avg_hold_hours = 0.0
        realized_pnl_usd = 0.0

    by_entry_mode = _summarize_bucket([{**t, "key": t["entry_mode"]} for t in closed_trades])
    by_exit_type = _summarize_bucket([{**t, "key": t["exit_type"]} for t in closed_trades])

    diagnostics: list[str] = []
    recommendations: list[str] = []
    if n_closed == 0:
        diagnostics.append("当前模拟盘尚无已平仓完整交易记录（开仓并平仓后将自动生成胜率与盈亏归因）。")
        recommendations.append("继续保持模拟盘运行；累计至少 10 笔已平仓交易后再结合样本外回测评估 V2 迭代参数。")
    else:
        diagnostics.append(
            f"已闭环 {n_closed} 笔交易：胜率 {win_rate:.1%}，盈亏比（Profit Factor）{profit_factor:.2f}，"
            f"单笔期望收益 {expectancy_pct:+.2f}%，累计已实现盈亏 ${realized_pnl_usd:+,.2f}。"
        )
        hard_stops = by_exit_type.get("HARD_STOP")
        if hard_stops and hard_stops["trades"] / n_closed >= 0.35:
            diagnostics.append(f"硬止损占比偏高（{hard_stops['trades']}/{n_closed} 笔），提示入场择时或止损宽度偏紧。")
            recommendations.append("复查追高位置是否离 EMA20 过远，或适当降低高波动标的仓位倍率。")
        dip_stats = by_entry_mode.get("DIP_REVERSAL")
        if dip_stats and dip_stats["trades"] >= 3 and dip_stats["avg_return_pct"] < 0:
            diagnostics.append(f"抄底反转模块近期均值为负（{dip_stats['avg_return_pct']:+.2f}%，{dip_stats['trades']} 笔）。")
            recommendations.append("保持熊市禁止抄飞刀护栏，必要时提高右侧 VWAP 反弹确认门槛。")
        if profit_factor >= 1.5 and n_closed >= 10:
            recommendations.append("当前实测盈亏比健康（>= 1.5），可保持观察并等待满足 3 个月（90 日历天 / 60 交易日）验收门槛。")
        elif not recommendations:
            recommendations.append("样本量尚有限，继续积累闭环交易并用样本外对照验证，绝不在盘中无监督自动调参。")

    risk_metrics = compute_portfolio_risk_metrics(
        ledger.get("daily_equity") if isinstance(ledger, dict) else None,
        closed_trades=closed_trades,
        positions=ledger.get("positions") if isinstance(ledger, dict) else None,
        cash=ledger.get("cash") if isinstance(ledger, dict) else None,
        initial_capital=float(ledger.get("initial_capital") or 10_000.0) if isinstance(ledger, dict) else 10_000.0,
    )

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "n_closed_trades": n_closed,
        "open_positions": positions_count,
        "win_rate": win_rate,
        "avg_win_pct": avg_win_pct,
        "avg_loss_pct": avg_loss_pct,
        "profit_factor": profit_factor,
        "expectancy_pct": expectancy_pct,
        "avg_hold_hours": avg_hold_hours,
        "realized_pnl_usd": realized_pnl_usd,
        "risk_metrics": risk_metrics,
        "by_entry_mode": by_entry_mode,
        "by_exit_type": by_exit_type,
        "recent_trades": closed_trades[-15:],
        "self_evolving_genome": self_evolving_genome,
        "diagnostics": diagnostics,
        "recommendations": recommendations,
    }
    if save_path is not None:
        _atomic_write_json(Path(save_path), report)
    return report


def format_evolution_summary(report: dict) -> str:
    """格式化简洁清晰的中文复盘与进化诊断终端报告。"""
    lines = [
        "============================================================",
        "  AI Quant 2.0 模拟盘实测复盘与进化诊断报告",
        "============================================================",
        f"生成时间：{report.get('generated_at', '')}",
        (
            f"已平仓交易：{report.get('n_closed_trades', 0)} 笔 ｜ "
            f"当前持仓：{report.get('open_positions', 0)} 只 ｜ "
            f"胜率：{float(report.get('win_rate', 0.0)):.1%} ｜ "
            f"盈亏比：{float(report.get('profit_factor', 0.0)):.2f}"
        ),
        (
            f"平均盈利：{float(report.get('avg_win_pct', 0.0)):+.2f}% ｜ "
            f"平均亏损：{float(report.get('avg_loss_pct', 0.0)):+.2f}% ｜ "
            f"单笔期望：{float(report.get('expectancy_pct', 0.0)):+.2f}% ｜ "
            f"已实现盈亏：${float(report.get('realized_pnl_usd', 0.0)):+,.2f}"
        ),
    ]
    rm = report.get("risk_metrics") if isinstance(report.get("risk_metrics"), dict) else None
    if rm:
        lines.append(
            f"尾部与集中度：Sortino {float(rm.get('sortino', 0.0)):.2f} ｜ "
            f"Calmar {float(rm.get('calmar', 0.0)):.2f} ｜ "
            f"最大回撤 {float(rm.get('max_drawdown_pct', 0.0)):+.2f}% ｜ "
            f"VaR95 {float(rm.get('var_95_pct', 0.0)):+.2f}% ｜ "
            f"CVaR95 {float(rm.get('cvar_95_pct', 0.0)):+.2f}% ｜ "
            f"HHI {float(rm.get('concentration_hhi', 0.0)):.3f}"
        )
    by_entry = report.get("by_entry_mode") or {}
    if by_entry:
        lines.append("\n[按入场形态归因]")
        for k, st in by_entry.items():
            lines.append(
                f"  - {k:<18} {st['trades']:>3} 笔 ｜ 胜率 {st['win_rate']:>5.1%} ｜ "
                f"均收益 {st['avg_return_pct']:+6.2f}% ｜ 净盈亏 ${st['total_pnl_usd']:+8.2f}"
            )
    by_exit = report.get("by_exit_type") or {}
    if by_exit:
        lines.append("\n[按出场原因归因]")
        for k, st in by_exit.items():
            lines.append(
                f"  - {k:<18} {st['trades']:>3} 笔 ｜ 胜率 {st['win_rate']:>5.1%} ｜ "
                f"均收益 {st['avg_return_pct']:+6.2f}% ｜ 净盈亏 ${st['total_pnl_usd']:+8.2f}"
            )
    genome = report.get("self_evolving_genome") if isinstance(report.get("self_evolving_genome"), dict) else None
    lines.append("\n[V4.5 自研自进化基因舱与反事实平行宇宙诊断]")
    if not genome or not genome.get("initialized"):
        csevo_init = (genome or {}).get("csevo_weights") or {
            "v3_anchor": 0.18,
            "v4_wdro": 0.54,
            "v45_sym_evo": 0.28,
        }
        lines.append("  * 状态：初始种子育苗待命（尚未检测到 evolved_genome.json，模拟盘运行首周期后将自动持久化符号基因库）")
        lines.append(
            f"  * CSEvo 初始先验：V3 规则锚 {float(csevo_init.get('v3_anchor', 0.18)):.1%} ｜ "
            f"V4 拓扑鲁棒 WDRO {float(csevo_init.get('v4_wdro', 0.54)):.1%} ｜ "
            f"V4.5 谱同调符号自进化 {float(csevo_init.get('v45_sym_evo', 0.28)):.1%}"
        )
    else:
        lines.append(
            f"  * SE-SymEvo 演化世代：第 {int(genome.get('generation', 0))} 代 ｜ "
            f"育苗观察舱(t≥1.6锁)：{int(genome.get('nursery_count', 0))} 只 ｜ "
            f"累计晋升：{int(genome.get('total_graduated', 0))} 只 ｜ "
            f"累计淘汰：{int(genome.get('total_culled', 0))} 只"
        )
        top_forms = genome.get("top_formulas") or []
        if top_forms:
            for idx, item in enumerate(top_forms[:3], start=1):
                if not isinstance(item, dict):
                    continue
                tag = "已晋升" if item.get("is_graduated") else "育苗观察"
                lines.append(
                    f"  * 基因 #{idx} [{tag}] {item.get('formula', '')} "
                    f"(Rank IC {float(item.get('ema_ic', 0.0)):+.4f}, t={float(item.get('oos_t_stat', 0.0)):+.2f})"
                )
        elif genome.get("top_formula"):
            lines.append(
                f"  * 头号存活公式：{genome.get('top_formula')} "
                f"(Rank IC {float(genome.get('top_formula_ic', 0.0)):+.4f})"
            )
        csevo_w = genome.get("csevo_weights") or {}
        lines.append(
            f"  * CSEvo 反事实影子账本权重：V3 规则锚 {float(csevo_w.get('v3_anchor', 0.0)):.1%} ｜ "
            f"V4 拓扑鲁棒 WDRO {float(csevo_w.get('v4_wdro', 0.0)):.1%} ｜ "
            f"V4.5 谱同调符号自进化 {float(csevo_w.get('v45_sym_evo', 0.0)):.1%}"
        )
        ada_w = genome.get("adahedge_weights") or {}
        if ada_w:
            ada_str = " · ".join(f"{k} {float(v):.1%}" for k, v in ada_w.items())
            lines.append(f"  * FACI-AdaHedge 专家权重：{ada_str}")

    lines.append("\n[诊断结论]")
    for d in report.get("diagnostics") or []:
        lines.append(f"  * {d}")
    lines.append("\n[进化建议（仅人工/回测审核后采纳，绝不无监督自动改参）]")
    for rec in report.get("recommendations") or []:
        lines.append(f"  -> {rec}")
    return "\n".join(lines)
