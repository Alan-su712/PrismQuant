"""PrismQuant 跨三市场「生存优先 · 容错边际 · 反手痒」行为纪律审计引擎（100% 只读，零网络请求）。

设计源自行为金融学与《金钱心理学》第一性原理：
1. 生存优先（Room for Error）：任何单一实验策略或高倍杠杆归零，都绝不允许把交易者清出牌桌；
   通过「核心零杠杆复利层 (Core) vs 隔离实验沙盒层 (Satellite)」的杠铃比例，量化极端归零后的主资产存活底线。
2. 波动是手续费，而不是罚款：统计真实成交笔数与隐形摩擦税（滑点/手续费估算），对抗高频手痒。
3. 绝不从短期结果倒推能力：当有效样本不足 30 笔或前向静默观察期未满时，明确提醒禁止过早调参或误信圣杯。
4. 基准诚实对照：将策略累计收益与「买完断网持有（Buy & Hold）」基准直接并排对比，拒绝确认偏误。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from quant_system.io_utils import safe_read_json
from quant_system.paths import (
    PREDICTION_PAPER_LEDGER_PATH,
    PREDICTION_SLOW_LP_STATE_PATH,
    crypto_futures_paper_path,
)
from quant_system.runtime_config import UserRuntimeConfig, load_runtime_config


def _parse_iso_utc(raw: str | None) -> datetime | None:
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _sf(val: Any, default: float = 0.0) -> float:
    try:
        v = float(val)
        return v if (v == v and abs(v) != float("inf")) else default
    except (TypeError, ValueError):
        return default


def _extract_benchmark_delta(curves: dict[str, Any] | None) -> tuple[float | None, float | None, float | None]:
    """从主权益曲线提取 (策略累计收益率%, 基准买入持有收益率%, 超额差%)。"""
    if not isinstance(curves, dict):
        return None, None, None
    pts = curves.get("paper_equity") or curves.get("equity_points") or curves.get("points") or []
    if not isinstance(pts, list) or len(pts) < 1:
        return None, None, None
    last = pts[-1] if isinstance(pts[-1], dict) else {}
    if last.get("return_pct") is not None:
        strat_ret = round(_sf(last.get("return_pct"), 0.0), 2)
        if last.get("spy_return_pct") is not None:
            bm_ret = round(_sf(last.get("spy_return_pct"), 0.0), 2)
            return strat_ret, bm_ret, round(strat_ret - bm_ret, 2)
        return strat_ret, None, None
    if len(pts) < 2:
        return None, None, None
    first = pts[0] if isinstance(pts[0], dict) else {}
    eq0 = _sf(first.get("equity"), 0.0)
    eq1 = _sf(last.get("equity"), 0.0)
    bm0 = _sf(first.get("benchmark_equity", first.get("spy_equity")), 0.0)
    bm1 = _sf(last.get("benchmark_equity", last.get("spy_equity")), 0.0)
    if eq0 <= 0.0 or eq1 <= 0.0:
        return None, None, None
    strat_ret = round(((eq1 - eq0) / eq0) * 100.0, 2)
    if bm0 > 0.0 and bm1 > 0.0:
        bm_ret = round(((bm1 - bm0) / bm0) * 100.0, 2)
        return strat_ret, bm_ret, round(strat_ret - bm_ret, 2)
    return strat_ret, None, None


def compute_survival_discipline_report(
    *,
    cfg: UserRuntimeConfig | None = None,
    runtime_config_path: Path | None = None,
    tradfi_ledger: dict[str, Any] | None = None,
    crypto_futures_ledger: dict[str, Any] | None = None,
    prediction_ledger: dict[str, Any] | None = None,
    slow_lp_state: dict[str, Any] | None = None,
    curves: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """构建跨三市场生存优先、容错边际与反手痒行为审计快照（100% 本地只读，<2ms）。"""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    rt = cfg or load_runtime_config(runtime_config_path)

    # 1) 读取三市场账本（若调用方未传入则只读默认隔离路径）
    from quant_system.runtime_config import is_crypto_venue

    venue_crypto = str(rt.venue or "binance").strip().lower()
    if not is_crypto_venue(venue_crypto):
        venue_crypto = "binance"

    tf_doc = tradfi_ledger if isinstance(tradfi_ledger, dict) else {}
    cf_doc = (
        crypto_futures_ledger
        if isinstance(crypto_futures_ledger, dict)
        else (safe_read_json(crypto_futures_paper_path(venue_crypto)) or {})
    )
    pr_doc = (
        prediction_ledger
        if isinstance(prediction_ledger, dict)
        else (safe_read_json(PREDICTION_PAPER_LEDGER_PATH) or {})
    )
    lp_doc = (
        slow_lp_state
        if isinstance(slow_lp_state, dict)
        else (safe_read_json(PREDICTION_SLOW_LP_STATE_PATH) or {})
    )

    # 2) 杠铃资金隔离：Core（美股零杠杆现货核心层）vs Satellite（加密合约风险敞口 + 预测市场沙盒）
    tradfi_equity = max(
        0.0,
        _sf(tf_doc.get("equity_usd", tf_doc.get("equity")), _sf(rt.paper_capital_usd, 10_000.0)),
    )
    tradfi_cash = max(0.0, _sf(tf_doc.get("cash_usd", tf_doc.get("cash")), tradfi_equity))

    # 加密合约实验层：统计实际占用保证金 + 账户权益（若是全额虚拟沙盒则以保证金/风险分配为准，无持仓时按配置的合约资金池与实时占用取合理口径）
    cf_positions = cf_doc.get("positions") or {}
    cf_pos_list = list(cf_positions.values()) if isinstance(cf_positions, dict) else (list(cf_positions) if isinstance(cf_positions, list) else [])
    crypto_margin_used = sum(
        abs(_sf(p.get("margin_usd", p.get("initial_margin_usd")), 0.0))
        for p in cf_pos_list
        if isinstance(p, dict)
    )
    crypto_notional = sum(
        abs(_sf(p.get("notional_usd"), abs(_sf(p.get("qty"), 0.0)) * _sf(p.get("mark_price", p.get("entry_price")), 0.0)))
        for p in cf_pos_list
        if isinstance(p, dict)
    )
    crypto_equity = max(0.0, _sf(cf_doc.get("equity_usd", cf_doc.get("equity")), 0.0))
    # 预测市场沙盒：取预测账本总权益（含慢盘 LP 盈亏）
    pred_equity = max(0.0, _sf(pr_doc.get("equity_usd"), 0.0))
    pred_open_stake = sum(
        max(0.0, _sf(p.get("stake_usd"), 0.0))
        for p in (pr_doc.get("positions") or [])
        if isinstance(p, dict)
    ) + sum(
        max(0.0, _sf(b.get("cost_usd"), 0.0))
        for b in (pr_doc.get("arb_baskets") or [])
        if isinstance(b, dict) and str(b.get("status") or "OPEN") == "OPEN"
    )
    lp_active_cnt = len(lp_doc.get("active_quotes") or [])

    # 实盘风控映射：若处于实盘模式，高风险层看实际硬顶与敞口；模拟盘下展示完整杠铃结构
    satellite_pool_usd = round(max(crypto_margin_used, min(crypto_equity, tradfi_equity * 0.5) if crypto_margin_used > 0 else 0.0) + pred_equity, 2)
    if crypto_margin_used <= 0.0 and crypto_equity > 0.0:
        # 加密沙盒空仓时仅统计实际活跃风险池（预测资金池），不虚夸空仓保证金为在险敞口
        satellite_pool_usd = round(pred_equity, 2)
    total_barbell_usd = max(1.0, round(tradfi_equity + satellite_pool_usd, 2))
    core_share_pct = round((tradfi_equity / total_barbell_usd) * 100.0, 1)
    satellite_share_pct = round(max(0.0, 100.0 - core_share_pct), 1)

    # 极端归零存活底线：假设全部在险实验仓（加密合约保证金 + 预测在仓与慢盘风险）瞬间归零，总资产剩余百分比
    instant_ruin_exposure = round(crypto_margin_used + pred_equity, 2)
    survival_floor_pct = round(max(0.0, ((total_barbell_usd - instant_ruin_exposure) / total_barbell_usd) * 100.0), 1)

    # 3) 交易笔数、摩擦成本估算与样本充分度统计
    tf_trades = tf_doc.get("trades") or tf_doc.get("fills") or []
    tf_trade_cnt = len(tf_trades) if isinstance(tf_trades, list) else int(_sf(tf_doc.get("trade_count"), 0))
    cf_trades = cf_doc.get("trades") or cf_doc.get("closed_trades") or []
    cf_trade_cnt = len(cf_trades) if isinstance(cf_trades, list) else int(_sf(cf_doc.get("trade_count"), 0))
    pred_settled = pr_doc.get("settled") or []
    pred_trade_cnt = len(pred_settled) if isinstance(pred_settled, list) else 0
    lp_fills = int(_sf(lp_doc.get("total_fills"), 0))
    total_trades = tf_trade_cnt + cf_trade_cnt + pred_trade_cnt + lp_fills

    # 估算隐形摩擦税（已付手续费/利息 + 预测 Taker 滑点费率估算）
    tf_fees = _sf(tf_doc.get("commission_paid_usd", tf_doc.get("fees_paid_usd")), 0.0) + _sf(tf_doc.get("margin_interest_paid"), 0.0)
    cf_fees = _sf(cf_doc.get("fees_paid_usd", cf_doc.get("total_fees_usd")), 0.0)
    if cf_fees <= 0.0 and isinstance(cf_trades, list):
        cf_fees = sum(abs(_sf(t.get("fee_usd", t.get("commission_usd")), 0.0)) for t in cf_trades if isinstance(t, dict))
    pred_est_friction = 0.0
    for s in pred_settled:
        if not isinstance(s, dict):
            continue
        st_u = max(0.0, _sf(s.get("stake_usd"), 0.0))
        ep = max(0.01, min(0.99, _sf(s.get("entry_prob"), 0.5)))
        slip_bps = max(0.0, _sf(s.get("entry_slippage_bps"), 0.0))
        pred_est_friction += st_u * (0.0625 * ep * (1.0 - ep) + slip_bps / 10_000.0)
    est_friction_usd = round(tf_fees + cf_fees + pred_est_friction, 2)

    # 4) 杠杆与激进模式检测
    active_lev = int(_sf(rt.futures_leverage, 1)) if crypto_margin_used > 0 or str(rt.crypto_exec_mode) == "usdm_futures" else 1
    alpha_mode = str(getattr(rt, "prediction_alpha_mode", "route_a_multi_alpha") or "route_a_multi_alpha").lower()
    allow_mid_sl = bool(getattr(rt, "prediction_allow_mid_sl", False))
    strat_ret, bm_ret, vs_do_nothing = _extract_benchmark_delta(curves)

    # 5) 综合容错生存分（0-100，第一性原理扣分项，无黑盒参数）
    score = 100
    warnings_cn: list[str] = []
    warnings_en: list[str] = []

    if active_lev >= 20:
        score -= 22
        warnings_cn.append(f"合约杠杆配置为 {active_lev}x（极易在正常波动中被清出牌桌，建议仅用严格隔离微仓）")
        warnings_en.append(f"Futures leverage is {active_lev}x (high liquidation risk in normal swings; keep strictly isolated)")
    elif active_lev > 10:
        score -= 10
        warnings_cn.append(f"合约杠杆为 {active_lev}x，注意预留充足保证金缓冲")
        warnings_en.append(f"Futures leverage at {active_lev}x; maintain generous margin buffer")

    if satellite_share_pct > 30.0:
        score -= 20
        warnings_cn.append(f"高风险实验沙盒占比 {satellite_share_pct:.1f}% > 30%，建议向 80/20 杠铃结构收敛")
        warnings_en.append(f"Experimental satellite share {satellite_share_pct:.1f}% > 30%; consider 80/20 barbell discipline")
    elif satellite_share_pct > 20.0:
        score -= 8

    if alpha_mode == "legacy_5m_twap":
        score -= 12
        warnings_cn.append("预测市场当前处于 5m 观测模式（高额 Taker 费率区），主力建议保持 Route A 慢盘与期权曲面")
        warnings_en.append("Prediction engine in 5m mode (high taker-fee zone); Route A slow markets recommended")

    if allow_mid_sl:
        score -= 8
        warnings_cn.append("已开启预测盘中毛刺止损（历史实证会误杀赢单，记住：波动是手续费而非罚款）")
        warnings_en.append("Prediction mid-window stop-loss enabled (empirical evidence shows it cuts winners; volatility is a fee, not a fine)")

    if total_trades < 30:
        warnings_cn.append(f"当前累计已结样本仅 {total_trades} 笔（<30），切忌从短期几笔盈亏倒推能力或频繁改参数")
        warnings_en.append(f"Only {total_trades} settled samples (<30); resist inferring skill from short-term luck or tinkering")

    if vs_do_nothing is not None and vs_do_nothing < -2.0:
        warnings_cn.append(f"当前策略跑输「买完断网持有」基准 {vs_do_nothing:+.2f}%，请诚实复盘摩擦与换手代价")
        warnings_en.append(f"Strategy trails Do-Nothing benchmark by {vs_do_nothing:+.2f}%; audit turnover & friction cost")

    score = max(10, min(100, int(score)))
    grade = "FORTRESS" if score >= 85 else ("BALANCED" if score >= 65 else "FRAGILE")

    # 6) 自愿前向静默观察期（Anti-Tinkering Observation Lock）
    obs_start_iso = str(getattr(rt, "observation_started_utc", "") or "").strip()
    obs_days = max(1, min(90, int(_sf(getattr(rt, "observation_window_days", 14), 14))))
    obs_note = str(getattr(rt, "observation_note", "") or "").strip()
    obs_start_dt = _parse_iso_utc(obs_start_iso)
    obs_active = False
    obs_elapsed_days = 0.0
    obs_remaining_days = 0.0
    obs_progress_pct = 0.0
    obs_end_iso = ""
    if obs_start_dt is not None:
        end_dt = obs_start_dt + timedelta(days=obs_days)
        obs_end_iso = end_dt.isoformat(timespec="seconds")
        elapsed_sec = max(0.0, (ref_now - obs_start_dt).total_seconds())
        rem_sec = max(0.0, (end_dt - ref_now).total_seconds())
        obs_elapsed_days = round(elapsed_sec / 86400.0, 2)
        obs_remaining_days = round(rem_sec / 86400.0, 2)
        obs_progress_pct = round(min(100.0, (elapsed_sec / max(1.0, obs_days * 86400.0)) * 100.0), 1)
        obs_active = rem_sec > 0.0

    # 7) 场景化一句话核心格言（不灌鸡汤，严格对应当前风险状态）
    if not warnings_cn:
        headline_cn = "杠铃结构稳健 · 容错空间充足：买完等待，把波动当作复利的手续费而非罚款。"
        headline_en = "Barbell intact with strong room for error: let compounding work; treat volatility as a fee, not a fine."
    else:
        headline_cn = warnings_cn[0]
        headline_en = warnings_en[0]

    return {
        "ok": True,
        "as_of_utc": ref_now.isoformat(timespec="seconds"),
        "room_for_error_score": score,
        "survival_grade": grade,
        "survival_floor_pct": survival_floor_pct,
        "barbell": {
            "core_equity_usd": round(tradfi_equity, 2),
            "core_cash_usd": round(tradfi_cash, 2),
            "satellite_pool_usd": satellite_pool_usd,
            "crypto_margin_used_usd": round(crypto_margin_used, 2),
            "crypto_notional_usd": round(crypto_notional, 2),
            "prediction_equity_usd": round(pred_equity, 2),
            "prediction_open_stake_usd": round(pred_open_stake, 2),
            "slow_lp_active_markets": lp_active_cnt,
            "core_share_pct": core_share_pct,
            "satellite_share_pct": satellite_share_pct,
            "active_leverage": active_lev,
        },
        "friction_audit": {
            "total_trades": total_trades,
            "tradfi_trades": tf_trade_cnt,
            "crypto_trades": cf_trade_cnt,
            "prediction_trades": pred_trade_cnt,
            "slow_lp_fills": lp_fills,
            "estimated_friction_usd": est_friction_usd,
            "sample_sufficient": total_trades >= 30,
        },
        "do_nothing_benchmark": {
            "benchmark_symbol": str(rt.benchmark_symbol or "QQQ"),
            "strategy_return_pct": strat_ret,
            "benchmark_return_pct": bm_ret,
            "alpha_vs_do_nothing_pct": vs_do_nothing,
        },
        "observation_window": {
            "active": obs_active,
            "started_utc": obs_start_iso,
            "ends_utc": obs_end_iso,
            "target_days": obs_days,
            "elapsed_days": obs_elapsed_days,
            "remaining_days": obs_remaining_days,
            "progress_pct": obs_progress_pct,
            "note": obs_note,
        },
        "headline_cn": headline_cn,
        "headline_en": headline_en,
        "warnings_cn": warnings_cn,
        "warnings_en": warnings_en,
    }
