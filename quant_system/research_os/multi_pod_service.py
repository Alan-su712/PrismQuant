"""PrismQuant Phase IV 正交双核母组合蓝图服务（L2 纯研究层）。

核心职责与铁律：
1. L2 纯研究层零倒流：严禁 import dashboard / engine / backtest / harness / __main__；
2. 只读加载预注册假说库中的全部 ``institutional_portfolio`` 假说（默认 H_MS01..H_MS05），
   对本地 DuckDB 仓内数据就绪条目严格按各自预注册参数执行因果组合回测（含诚实累加的
   ``n_trials_audit``），绝不外网拉数、绝不伪造合成样本、绝不向 DuckDB/账本写入；
3. 调用 ``select_orthogonal_pods`` 自动去共线精选跨市场零相关核心 Pod，仅使用入选 Pod
   调用 ``run_multi_pod_risk_parity_allocator``，以共同重叠期 ``overlap_only_audit`` 为主口径；
4. 强制只读 Paper-Only 安全锁（``paper_only=True``、``live_unlock_allowed=False``、
   ``required_paper_days=90``），彻底剥离所有庞大收益/时间戳/权重轨迹数组，输出纯 JSON 轻量蓝图。
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from quant_system.research_os.data_warehouse import (
    DEFAULT_WAREHOUSE_PATH,
    load_rich_bars_many,
    warehouse_connection,
)
from quant_system.research_os.edfs.ledger import AppendOnlyTrialLedger, TrialLedgerStore
from quant_system.research_os.hypothesis_registry import (
    DEFAULT_EDFS_LEDGER_PATH,
    REQUIRED_PAPER_SOAK_DAYS,
    SEC_EVENT_REQUIRED_EVENTS,
    _compute_is_only_sharpe,
    _evaluate_institutional_kill_criteria,
    _infer_dynamic_periods_per_year,
    _load_macro_pit_series_readonly,
    _load_sec_structured_events_readonly,
    _slice_pods_to_is_only,
    assess_hypothesis_data_readiness,
    load_hypothesis_registry,
)
from quant_system.research_os.institutional_portfolio_engine import (
    run_institutional_portfolio_backtest,
    run_multi_pod_risk_parity_allocator,
    select_orthogonal_pods,
)

DEFAULT_MAX_CORR: float = 0.55
MIN_SERVICE_MAX_CORR: float = 0.05
MAX_SERVICE_MAX_CORR: float = 0.99

STRATEGY_FAMILY_MAP: dict[str, str] = {
    "bridgewater_antonacci_allweather": "TREND_ALLWEATHER",
    "aqr_man_hrp_vol_trend": "TREND_ALLWEATHER",
    "twosigma_ortho_multi_alpha": "ORTHO_EQUITY",
    "lopez_meta_crypto_carry_trend": "CRYPTO_META_CARRY",
    "delta_neutral_funding_carry": "DELTA_NEUTRAL_CARRY",
    "sec_event_pead_insider": "SEC_EVENT_ALPHA",
}


def resolve_strategy_family(
    strategy_preset: str,
    report_family: str | None = None,
) -> str:
    """将机构策略预设稳定映射为跨家族 Multi-Pod 家族标签。"""
    key = str(strategy_preset or "").strip().lower()
    if key in STRATEGY_FAMILY_MAP:
        return STRATEGY_FAMILY_MAP[key]
    if report_family and str(report_family).strip():
        return str(report_family).strip().upper()
    if "allweather" in key or "aqr" in key or "trend" in key:
        return "TREND_ALLWEATHER"
    if "twosigma" in key or "ortho" in key:
        return "ORTHO_EQUITY"
    if "delta_neutral" in key:
        return "DELTA_NEUTRAL_CARRY"
    if "sec_event" in key:
        return "SEC_EVENT_ALPHA"
    if "crypto" in key or "carry" in key:
        return "CRYPTO_META_CARRY"
    return "OTHER_INSTITUTIONAL"

_HEAVY_BLUEPRINT_KEYS: frozenset[str] = frozenset({
    "net_returns_series",
    "timestamps_series",
    "portfolio_returns",
    "equity_curve",
    "pod_weights_history",
    "aligned_timestamps",
    "target_weights_history",
    "net_returns",
    "weights_history",
})


def _finite_float_or_none(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        fv = float(val)
    except (TypeError, ValueError):
        return None
    return fv if math.isfinite(fv) else None


def _finite_round(val: Any, ndigits: int) -> float | None:
    fv = _finite_float_or_none(val)
    return round(fv, ndigits) if fv is not None else None


def _to_lightweight_json(obj: Any) -> Any:
    """递归转换为纯 JSON 原生标量结构，彻底物理剥离任何重型时间序列与权重轨迹键。"""
    if obj is None or isinstance(obj, bool):
        return obj
    if isinstance(obj, int):
        return int(obj)
    if isinstance(obj, float):
        return float(obj) if math.isfinite(obj) else None
    if isinstance(obj, str):
        return obj
    if isinstance(obj, Mapping):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            ks = str(k)
            if ks in _HEAVY_BLUEPRINT_KEYS:
                continue
            out[ks] = _to_lightweight_json(v)
        return out
    if isinstance(obj, (list, tuple)):
        return [_to_lightweight_json(item) for item in obj]
    item_fn = getattr(obj, "item", None)
    if callable(item_fn) and not hasattr(obj, "__len__"):
        return _to_lightweight_json(item_fn())
    return str(obj)


def _extract_valid_float_series(raw: Any) -> list[float] | None:
    if raw is None or isinstance(raw, (str, bytes)):
        return None
    if not isinstance(raw, Sequence):
        tolist_fn = getattr(raw, "tolist", None)
        if callable(tolist_fn):
            raw = tolist_fn()
        else:
            return None
    if not isinstance(raw, Sequence) or len(raw) < 2:
        return None
    out: list[float] = []
    for x in raw:
        fv = _finite_float_or_none(x)
        if fv is None:
            return None
        out.append(fv)
    return out


def _extract_valid_int_series(raw: Any, expected_len: int) -> list[int] | None:
    if raw is None or isinstance(raw, (str, bytes)):
        return None
    if not isinstance(raw, Sequence):
        tolist_fn = getattr(raw, "tolist", None)
        if callable(tolist_fn):
            raw = tolist_fn()
        else:
            return None
    if not isinstance(raw, Sequence) or len(raw) != expected_len:
        return None
    out: list[int] = []
    for x in raw:
        if isinstance(x, bool):
            return None
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            return None
    return out


def _resolve_honest_n_trials_audit(
    total_registry_hypotheses: int,
    *,
    ledger_path: Path | None = None,
) -> int:
    """只读计算诚实多重检验试错次数：至少 max(12, 全假说数 * 3)，并与 EDFS 累计有效试错取大。"""
    base_n = max(12, int(total_registry_hypotheses) * 3)
    eff_ledger_path = Path(ledger_path) if ledger_path is not None else DEFAULT_EDFS_LEDGER_PATH
    ledger_n = 0
    if eff_ledger_path.is_file():
        store: TrialLedgerStore = AppendOnlyTrialLedger(eff_ledger_path)
        cum_n = _finite_float_or_none(store.get_cumulative_effective_n())
        if cum_n is not None and cum_n > 0.0:
            ledger_n = int(cum_n)
    return max(base_n, ledger_n)


def _load_warehouse_panel_readonly(
    *,
    db_market: str,
    interval: str,
    warehouse_path: Path,
    limit: int,
    min_bars: int,
) -> dict[str, list[dict[str, Any]]]:
    """严格只读从本地 DuckDB 加载多标的面板（文件不存在时不建库、绝不触网兜底）。"""
    if not warehouse_path.is_file():
        return {}
    with warehouse_connection(warehouse_path) as con:
        rows = con.execute(
            """
            SELECT symbol, COUNT(*) AS cnt
            FROM rich_bars
            WHERE market = ? AND interval = ?
            GROUP BY symbol
            HAVING COUNT(*) >= ?
            ORDER BY cnt DESC, symbol ASC
            """,
            [db_market, interval, max(1, int(min_bars))],
        ).fetchall()
    symbols = [str(r[0]).upper() for r in rows]
    if not symbols:
        return {}
    return load_rich_bars_many(
        market=db_market,
        symbols=symbols,
        interval=interval,
        limit=limit,
        db_path=warehouse_path,
    )


def _extract_pod_card(
    hyp: Any,
    report: Mapping[str, Any],
    *,
    pod_rets: Sequence[float] | None = None,
    verdict: str = "SURVIVED",
    bankrupt: bool = False,
) -> tuple[dict[str, Any], float]:
    """构建单个入选 Pod 的精简纯标量详情卡，并严格仅基于 IS（前 80%）样本计算排序得分（零 OOS 前视）。"""
    summary = report.get("summary") if isinstance(report.get("summary"), Mapping) else {}
    dsr = report.get("dsr") if isinstance(report.get("dsr"), Mapping) else {}
    cscv_pbo = report.get("cscv_pbo") if isinstance(report.get("cscv_pbo"), Mapping) else {}
    stress_2x = report.get("stress_2x") if isinstance(report.get("stress_2x"), Mapping) else {}

    is_sharpe = _finite_float_or_none(
        summary.get("is_sharpe") if "is_sharpe" in summary else report.get("is_sharpe")
    )
    oos_sharpe = _finite_float_or_none(
        summary.get("oos_sharpe") if "oos_sharpe" in summary else report.get("oos_sharpe")
    )
    raw_dd = _finite_float_or_none(
        summary.get("oos_max_dd_pct") if "oos_max_dd_pct" in summary else report.get("oos_max_dd_pct")
    )
    oos_max_dd_pct = abs(raw_dd) if raw_dd is not None else None

    dsr_usable = dsr.get("ok") is not False
    dsr_pct = _finite_float_or_none(dsr.get("dsr_pct")) if dsr_usable else None
    if dsr_pct is None and dsr_usable:
        dsr_prob = _finite_float_or_none(dsr.get("dsr_prob"))
        if dsr_prob is not None:
            dsr_pct = dsr_prob * 100.0

    pbo_usable = cscv_pbo.get("ok") is not False
    pbo_pct = _finite_float_or_none(cscv_pbo.get("pbo_pct")) if pbo_usable else None
    if pbo_pct is None and pbo_usable:
        pbo_val = _finite_float_or_none(cscv_pbo.get("pbo"))
        if pbo_val is not None:
            pbo_pct = pbo_val * 100.0

    raw_s2_passed = stress_2x.get("passed")
    if isinstance(raw_s2_passed, bool):
        stress_2x_passed = raw_s2_passed
    else:
        s2_ret = _finite_float_or_none(stress_2x.get("oos_net_return_pct"))
        stress_2x_passed = bool(
            (not bool(stress_2x.get("bankrupt"))) and s2_ret is not None and s2_ret > 0.0
        )

    eff_fee_mode = str(report.get("execution_fee_mode") or hyp.execution_fee_mode).strip().lower()
    preset = str(
        report.get("strategy_preset") or hyp.strategy_preset or hyp.formula_or_factor or ""
    ).strip()
    raw_report_family = (
        str(report.get("strategy_family")).strip()
        if report.get("strategy_family") is not None
        else None
    )
    strategy_family = resolve_strategy_family(preset, raw_report_family)

    # 铁律：select_orthogonal_pods 的排序分严格仅来自 IS（前 80%）样本，绝不使用 oos_sharpe 或 full_sharpe！
    if is_sharpe is not None:
        score = float(is_sharpe)
    elif pod_rets is not None and len(pod_rets) >= 2:
        pod_ppy = _finite_float_or_none(report.get("periods_per_year")) or (
            365.0 if str(hyp.market_track).strip().lower() == "crypto" else 252.0
        )
        raw_split = report.get("oos_split_idx")
        split_int = int(raw_split) if raw_split is not None and not isinstance(raw_split, bool) else None
        score = _compute_is_only_sharpe(
            pod_rets,
            oos_ratio=0.20,
            periods_per_year=pod_ppy,
            oos_split_idx=split_int,
        )
        is_sharpe = score
    else:
        score = 0.0

    card: dict[str, Any] = {
        "hypothesis_id": str(hyp.hypothesis_id),
        "institution_lineage": str(hyp.institution_lineage),
        "market_track": str(hyp.market_track),
        "interval": str(hyp.interval),
        "strategy_preset": preset,
        "strategy_family": strategy_family,
        "execution_fee_mode": eff_fee_mode,
        "verdict": str(verdict),
        "bankrupt": bool(bankrupt),
        "is_sharpe": _finite_round(is_sharpe, 3),
        "selection_score_is": _finite_round(score, 3),
        "oos_sharpe": _finite_round(oos_sharpe, 3),
        "oos_max_dd_pct": _finite_round(oos_max_dd_pct, 2),
        "dsr_pct": _finite_round(dsr_pct, 2),
        "pbo_pct": _finite_round(pbo_pct, 2),
        "stress_2x_passed": stress_2x_passed,
    }
    return card, score


def _sanitize_weights_map(raw: Any) -> dict[str, float]:
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, float] = {}
    for k, v in raw.items():
        fv = _finite_float_or_none(v)
        if fv is not None:
            out[str(k)] = round(max(0.0, fv), 6)
    return out


def _failure_blueprint(
    *,
    generated_utc: str,
    error: str,
    candidate_pod_ids: Sequence[str],
    selected_pod_ids: Sequence[str],
    dropped_collinear_pods: Sequence[Any],
    max_corr_threshold: float,
    n_trials_audit: int,
    pod_details: Sequence[Mapping[str, Any]],
    skipped_pods: Sequence[Mapping[str, Any]] = (),
    excluded_pods: Sequence[Mapping[str, Any]] = (),
    selected_families: Sequence[str] = (),
) -> dict[str, Any]:
    return _to_lightweight_json({
        "ok": False,
        "generated_utc": generated_utc,
        "paper_only": True,
        "live_unlock_allowed": False,
        "required_paper_days": REQUIRED_PAPER_SOAK_DAYS,
        "error": error,
        "selection_sample_mode": "is_only",
        "candidate_pod_ids": [str(x) for x in candidate_pod_ids],
        "selected_pod_ids": [str(x) for x in selected_pod_ids],
        "selected_families": [str(x) for x in selected_families],
        "dropped_collinear_pods": list(dropped_collinear_pods),
        "skipped_pods": [dict(x) for x in skipped_pods],
        "excluded_pods": [dict(x) for x in excluded_pods],
        "max_corr_threshold": round(float(max_corr_threshold), 4),
        "n_trials_audit": int(n_trials_audit),
        "pod_details": [dict(x) for x in pod_details],
    })


def build_orthogonal_dual_pod_blueprint(
    *,
    warehouse_path: Path | None = None,
    max_corr: float = DEFAULT_MAX_CORR,
    registry_path: Path | None = None,
    ledger_path: Path | None = None,
) -> dict[str, Any]:
    """构建跨市场正交双核母组合轻量蓝图（Paper-Only，共同重叠期为主口径）。

    参数：
        warehouse_path: 本地 DuckDB 数据仓路径（缺省取 ``DEFAULT_WAREHOUSE_PATH``）；
        max_corr: 贪心去共线相关系数上限阈值（默认 ``0.55``）；
        registry_path: 预注册假说库 YAML 路径（缺省取系统默认假说库）；
        ledger_path: 可选 EDFS 试错账本只读路径（用于诚实累计 ``n_trials_audit``）。
    """
    generated_utc = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    db_path = Path(warehouse_path) if warehouse_path is not None else DEFAULT_WAREHOUSE_PATH

    raw_mc = _finite_float_or_none(max_corr)
    eff_max_corr = (
        max(MIN_SERVICE_MAX_CORR, min(MAX_SERVICE_MAX_CORR, raw_mc))
        if raw_mc is not None
        else DEFAULT_MAX_CORR
    )

    all_hyps = load_hypothesis_registry(path=registry_path)
    honest_n_trials = _resolve_honest_n_trials_audit(len(all_hyps), ledger_path=ledger_path)
    inst_hyps = [h for h in all_hyps if h.evaluation_mode == "institutional_portfolio"]

    pod_returns_map: dict[str, list[float]] = {}
    pod_timestamps_map: dict[str, list[int]] = {}
    pod_oos_split_map: dict[str, int] = {}
    pod_scores: dict[str, float] = {}
    pod_cards: dict[str, dict[str, Any]] = {}
    skipped_pods: list[dict[str, Any]] = []
    excluded_pods: list[dict[str, Any]] = []
    panel_cache: dict[tuple[str, str, int, int], dict[str, list[dict[str, Any]]]] = {}
    macro_pit_cache: tuple[bool, dict[str, list[dict[str, Any]]] | None] = (False, None)
    sec_events_cache: tuple[bool, list[dict[str, Any]]] = (False, [])

    for hyp in inst_hyps:
        preset = hyp.strategy_preset or hyp.formula_or_factor
        family = resolve_strategy_family(preset)
        readiness = assess_hypothesis_data_readiness(hyp, warehouse_path=db_path)
        defer_sec_event_to_engine = (
            preset == "sec_event_pead_insider" and bool(readiness.get("bars_ready"))
        )
        if not readiness.get("ready") and not defer_sec_event_to_engine:
            skip_item: dict[str, Any] = {
                "hypothesis_id": str(hyp.hypothesis_id),
                "strategy_preset": preset,
                "strategy_family": family,
                "market_track": str(hyp.market_track),
                "status": "DATA_BUILDING",
                "reason": str(readiness.get("gap_reason") or "数据尚未达标，跳过该 Pod"),
            }
            if "collected_events" in readiness and "required_events" in readiness:
                skip_item["collected_events"] = int(readiness["collected_events"])
                skip_item["required_events"] = int(readiness["required_events"])
            skipped_pods.append(skip_item)
            continue

        db_market = "tradfi" if hyp.market_track == "tradfi" else "crypto"
        cache_key = (db_market, hyp.interval, int(hyp.load_limit), int(hyp.min_bars_per_symbol))
        if cache_key not in panel_cache:
            panel_cache[cache_key] = _load_warehouse_panel_readonly(
                db_market=db_market,
                interval=hyp.interval,
                warehouse_path=db_path,
                limit=int(hyp.load_limit),
                min_bars=int(hyp.min_bars_per_symbol),
            )
        panel = panel_cache[cache_key]
        if len(panel) < int(hyp.min_symbols):
            skipped_pods.append({
                "hypothesis_id": str(hyp.hypothesis_id),
                "strategy_preset": preset,
                "strategy_family": family,
                "market_track": str(hyp.market_track),
                "status": "DATA_BUILDING",
                "reason": (
                    f"本地仓 {db_market}/{hyp.interval} 有效标的仅 {len(panel)} 个"
                    f"（要求 >= {int(hyp.min_symbols)} 个）"
                ),
            })
            continue

        if preset == "delta_neutral_funding_carry":
            from quant_system.research_os import delta_neutral_carry_engine as _dn_mod

            dn_kwargs: dict[str, Any] = {
                "interval": hyp.interval,
                "run_pbo_audit": True,
                "run_stress_2x": True,
                "n_trials_audit": honest_n_trials,
            }
            if "max_open_pairs" in hyp.default_params:
                dn_kwargs["max_open_pairs"] = int(hyp.default_params["max_open_pairs"])
            if "safety_margin_pct" in hyp.default_params:
                dn_kwargs["safety_margin_pct"] = float(hyp.default_params["safety_margin_pct"])
            if "funding_ma_bars" in hyp.default_params:
                dn_kwargs["funding_ma_bars"] = int(hyp.default_params["funding_ma_bars"])
            if "neg_exit_streak" in hyp.default_params:
                dn_kwargs["neg_exit_streak"] = int(hyp.default_params["neg_exit_streak"])
            report = _dn_mod.run_delta_neutral_carry_backtest(panel, **dn_kwargs)
        elif preset == "sec_event_pead_insider":
            from quant_system.research_os import sec_event_alpha_engine as _sec_mod

            if not sec_events_cache[0]:
                sec_events_cache = (True, _load_sec_structured_events_readonly(db_path))
            eff_min_events = max(
                1, int(getattr(hyp, "min_required_events", 0) or SEC_EVENT_REQUIRED_EVENTS)
            )
            sec_kwargs: dict[str, Any] = {
                "interval": hyp.interval,
                "min_required_events": eff_min_events,
                "run_pbo_audit": True,
                "run_stress_2x": True,
                "n_trials_audit": honest_n_trials,
            }
            if "hold_bars" in hyp.default_params:
                sec_kwargs["hold_bars"] = int(hyp.default_params["hold_bars"])
            if "cluster_window_days" in hyp.default_params:
                sec_kwargs["cluster_window_days"] = int(hyp.default_params["cluster_window_days"])
            if "min_cluster_buyers" in hyp.default_params:
                sec_kwargs["min_cluster_buyers"] = int(hyp.default_params["min_cluster_buyers"])
            if "min_single_buy_usd" in hyp.default_params:
                sec_kwargs["min_single_buy_usd"] = float(hyp.default_params["min_single_buy_usd"])
            report = _sec_mod.run_sec_event_alpha_backtest(
                panel, sec_events_cache[1], **sec_kwargs
            )
        else:
            eff_market = (
                hyp.universe
                if hyp.universe in {"tradfi", "tradfi_50", "crypto", "crypto_broad"}
                else hyp.market_track
            )
            bt_kwargs: dict[str, Any] = {
                "strategy_preset": preset,
                "market": eff_market,
                "interval": hyp.interval,
                "rebalance_bars": int(hyp.rebalance_bars),
                "vol_target_ann": float(hyp.vol_target_ann),
                "execution_fee_mode": hyp.execution_fee_mode,
                "use_hrp": True,
                "use_meta_labeling": (preset == "lopez_meta_crypto_carry_trend"),
                "run_pbo_audit": True,
                "run_stress_2x": True,
                "n_trials_audit": honest_n_trials,
            }
            if getattr(hyp, "use_macro_pit", False):
                if not macro_pit_cache[0]:
                    macro_pit_cache = (True, _load_macro_pit_series_readonly(db_path))
                bt_kwargs["macro_pit_series"] = macro_pit_cache[1]
            report = run_institutional_portfolio_backtest(panel, **bt_kwargs)

        report_status = (
            str(report.get("status") or "").strip().upper()
            if isinstance(report, Mapping)
            else ""
        )
        if not isinstance(report, Mapping) or not report.get("ok") or report_status == "DATA_BUILDING":
            skip_rec: dict[str, Any] = {
                "hypothesis_id": str(hyp.hypothesis_id),
                "strategy_preset": preset,
                "strategy_family": family,
                "market_track": str(hyp.market_track),
                "status": "DATA_BUILDING" if report_status == "DATA_BUILDING" or preset == "sec_event_pead_insider" else "SKIPPED",
                "reason": (
                    str(report.get("error") or "样本或事件不足，跳过该 Pod")
                    if isinstance(report, Mapping)
                    else "回测引擎返回异常格式，跳过该 Pod"
                ),
            }
            if isinstance(report, Mapping) and (
                "collected_events" in report or "required_events" in report
            ):
                skip_rec["collected_events"] = int(report.get("collected_events") or 0)
                skip_rec["required_events"] = int(
                    report.get("required_events")
                    or (getattr(hyp, "min_required_events", 0) or SEC_EVENT_REQUIRED_EVENTS)
                )
            skipped_pods.append(skip_rec)
            continue

        raw_rets = (
            report.get("net_returns_series")
            if report.get("net_returns_series") is not None
            else report.get("net_returns")
        )
        pod_rets = _extract_valid_float_series(raw_rets)
        if pod_rets is None:
            skipped_pods.append({
                "hypothesis_id": str(hyp.hypothesis_id),
                "strategy_preset": preset,
                "strategy_family": family,
                "market_track": str(hyp.market_track),
                "status": "SKIPPED",
                "reason": "未产出有效净值收益序列，跳过该 Pod",
            })
            continue

        hid = str(hyp.hypothesis_id)
        # 纳入候选池之前强制执行预注册 kill_criteria 证伪审核与破产偿付检验：严禁破产或被证伪策略进入实仓母组合分配
        verdict, _kill_checks, failed_checks, eval_metrics = _evaluate_institutional_kill_criteria(
            hyp,
            report,
            fallback_universe_size=len(panel),
            n_trials_audit=honest_n_trials,
        )
        is_bankrupt = bool(eval_metrics.get("bankrupt")) or bool(report.get("bankrupt"))
        if is_bankrupt or verdict != "SURVIVED":
            excl_reason = (
                "策略触发破产(bankrupt=True)，严禁纳入母组合实仓分配"
                if is_bankrupt
                else ("证伪淘汰: " + "; ".join(failed_checks) if failed_checks else "未通过机构防过拟合证伪门禁")
            )
            excluded_pods.append({
                "hypothesis_id": hid,
                "strategy_preset": preset,
                "strategy_family": family,
                "market_track": str(hyp.market_track),
                "verdict": verdict,
                "bankrupt": is_bankrupt,
                "failed_checks": list(failed_checks),
                "reason": excl_reason,
            })
            continue

        pod_returns_map[hid] = pod_rets
        pod_ts = _extract_valid_int_series(report.get("timestamps_series"), len(pod_rets))
        if pod_ts is not None:
            pod_timestamps_map[hid] = pod_ts
        raw_split = report.get("oos_split_idx")
        if raw_split is not None and not isinstance(raw_split, bool):
            try:
                split_int = int(raw_split)
                if split_int > 0:
                    pod_oos_split_map[hid] = split_int
            except (TypeError, ValueError):
                pass
        card, score = _extract_pod_card(
            hyp,
            report,
            pod_rets=pod_rets,
            verdict=verdict,
            bankrupt=is_bankrupt,
        )
        pod_cards[hid] = card
        pod_scores[hid] = score

    candidate_pod_ids = list(pod_returns_map.keys())
    if len(candidate_pod_ids) < 2:
        insufficient_err = (
            f"通过证伪与偿付校验的幸存机构 Pod 不足 2 个（当前 {len(candidate_pod_ids)} 个，"
            f"已拦截淘汰 {len(excluded_pods)} 个），无法构建跨市场正交双核蓝图"
            if excluded_pods
            else "本地仓可用机构 Pod 不足 2 个，无法构建跨市场正交双核蓝图"
        )
        return _failure_blueprint(
            generated_utc=generated_utc,
            error=insufficient_err,
            candidate_pod_ids=candidate_pod_ids,
            selected_pod_ids=[],
            dropped_collinear_pods=[],
            max_corr_threshold=eff_max_corr,
            n_trials_audit=honest_n_trials,
            pod_details=[pod_cards[pid] for pid in candidate_pod_ids],
            skipped_pods=skipped_pods,
            excluded_pods=excluded_pods,
        )

    if len(pod_timestamps_map) >= 2:
        usable_ids = [pid for pid in candidate_pod_ids if pid in pod_timestamps_map]
        usable_rets = {pid: pod_returns_map[pid] for pid in usable_ids}
        usable_ts: dict[str, list[int]] | None = {pid: pod_timestamps_map[pid] for pid in usable_ids}
        usable_scores = {pid: pod_scores[pid] for pid in usable_ids}
    else:
        usable_ids = list(candidate_pod_ids)
        usable_rets = dict(pod_returns_map)
        usable_ts = None
        usable_scores = dict(pod_scores)

    if len(usable_ids) < 2:
        return _failure_blueprint(
            generated_utc=generated_utc,
            error="本地仓可用机构 Pod 不足 2 个，无法构建跨市场正交双核蓝图",
            candidate_pod_ids=candidate_pod_ids,
            selected_pod_ids=[],
            dropped_collinear_pods=[],
            max_corr_threshold=eff_max_corr,
            n_trials_audit=honest_n_trials,
            pod_details=[pod_cards[pid] for pid in candidate_pod_ids],
            skipped_pods=skipped_pods,
            excluded_pods=excluded_pods,
        )

    # 严格仅使用 IS（前 80%）样本收益与 IS 排序分执行正交去共线选择，彻底斩断 OOS 选择前视
    is_rets_for_ortho, is_ts_for_ortho = _slice_pods_to_is_only(
        usable_rets,
        usable_ts,
        oos_ratio=0.20,
        pod_oos_split_map=pod_oos_split_map,
    )
    ortho = select_orthogonal_pods(
        is_rets_for_ortho,
        pod_timestamps_map=is_ts_for_ortho,
        pod_scores=usable_scores,
        max_corr=eff_max_corr,
    )
    if not isinstance(ortho, Mapping) or not ortho.get("ok"):
        err_msg = (
            str(ortho.get("error") or "正交 Pod 去共线筛选失败")
            if isinstance(ortho, Mapping)
            else "正交 Pod 去共线筛选返回异常格式"
        )
        return _failure_blueprint(
            generated_utc=generated_utc,
            error=err_msg,
            candidate_pod_ids=usable_ids,
            selected_pod_ids=[],
            dropped_collinear_pods=[],
            max_corr_threshold=eff_max_corr,
            n_trials_audit=honest_n_trials,
            pod_details=[pod_cards[pid] for pid in usable_ids],
            skipped_pods=skipped_pods,
            excluded_pods=excluded_pods,
        )

    raw_selected = ortho.get("selected_pod_ids")
    selected_pod_ids = (
        [str(pid) for pid in raw_selected if str(pid) in usable_rets]
        if isinstance(raw_selected, Sequence) and not isinstance(raw_selected, (str, bytes))
        else []
    )
    raw_dropped = ortho.get("dropped_collinear_pods")
    dropped_collinear_pods = (
        _to_lightweight_json(list(raw_dropped))
        if isinstance(raw_dropped, Sequence) and not isinstance(raw_dropped, (str, bytes))
        else []
    )

    if len(selected_pod_ids) < 2:
        sel_details = [pod_cards[pid] for pid in selected_pod_ids if pid in pod_cards]
        sel_fams = list(dict.fromkeys(str(c["strategy_family"]) for c in sel_details if c.get("strategy_family")))
        return _failure_blueprint(
            generated_utc=generated_utc,
            error=(
                f"去共线阈值 |r|<={eff_max_corr:.2f} 过滤后仅余 {len(selected_pod_ids)} 个独立 Pod"
                "（至少需要 2 个），无法构建跨市场正交双核蓝图"
            ),
            candidate_pod_ids=usable_ids,
            selected_pod_ids=selected_pod_ids,
            dropped_collinear_pods=dropped_collinear_pods,
            max_corr_threshold=eff_max_corr,
            n_trials_audit=honest_n_trials,
            pod_details=sel_details,
            skipped_pods=skipped_pods,
            excluded_pods=excluded_pods,
            selected_families=sel_fams,
        )

    sel_rets = {pid: usable_rets[pid] for pid in selected_pod_ids}
    sel_ts = {pid: usable_ts[pid] for pid in selected_pod_ids} if usable_ts is not None else None
    dynamic_ppy = _infer_dynamic_periods_per_year(
        sel_ts,
        market_tracks=[str(pod_cards[pid].get("market_track") or "") for pid in selected_pod_ids if pid in pod_cards],
    )

    mp_raw = run_multi_pod_risk_parity_allocator(
        sel_rets,
        pod_timestamps_map=sel_ts,
        rebalance_bars=5,
        vol_window=30,
        oos_ratio=0.20,
        periods_per_year=dynamic_ppy,
        n_trials_audit=honest_n_trials,
    )
    if not isinstance(mp_raw, Mapping) or not mp_raw.get("ok"):
        err_msg = (
            str(mp_raw.get("error") or "Multi-Pod 风险平价母组合计算失败")
            if isinstance(mp_raw, Mapping)
            else "Multi-Pod 风险平价母组合返回异常格式"
        )
        sel_details = [pod_cards[pid] for pid in selected_pod_ids if pid in pod_cards]
        sel_fams = list(dict.fromkeys(str(c["strategy_family"]) for c in sel_details if c.get("strategy_family")))
        return _failure_blueprint(
            generated_utc=generated_utc,
            error=err_msg,
            candidate_pod_ids=usable_ids,
            selected_pod_ids=selected_pod_ids,
            dropped_collinear_pods=dropped_collinear_pods,
            max_corr_threshold=eff_max_corr,
            n_trials_audit=honest_n_trials,
            pod_details=sel_details,
            skipped_pods=skipped_pods,
            excluded_pods=excluded_pods,
            selected_families=sel_fams,
        )

    raw_overlap = (
        mp_raw.get("overlap_only_audit")
        if isinstance(mp_raw.get("overlap_only_audit"), Mapping)
        else {}
    )
    raw_summary = mp_raw.get("summary") if isinstance(mp_raw.get("summary"), Mapping) else {}

    # 优先使用精确共同重叠期 Choueifaty-Coignard DR
    ov_dr = (
        _finite_float_or_none(raw_overlap.get("diversification_ratio"))
        if raw_overlap.get("ok") is True
        else None
    )
    top_dr = _finite_float_or_none(mp_raw.get("diversification_ratio"))
    sum_dr = _finite_float_or_none(raw_summary.get("diversification_ratio"))
    div_ratio = ov_dr if ov_dr is not None else (top_dr if top_dr is not None else (sum_dr if sum_dr is not None else 1.0))

    current_weights = _sanitize_weights_map(mp_raw.get("current_causal_pod_weights"))
    if not current_weights:
        current_weights = _sanitize_weights_map(raw_overlap.get("avg_pod_weights"))
    if not current_weights:
        current_weights = _sanitize_weights_map(mp_raw.get("avg_pod_weights"))

    raw_corr_mat = (
        raw_overlap.get("pod_correlation_matrix")
        if isinstance(raw_overlap.get("pod_correlation_matrix"), Mapping) and raw_overlap.get("pod_correlation_matrix")
        else (
            ortho.get("selected_correlation_matrix")
            if isinstance(ortho.get("selected_correlation_matrix"), Mapping) and ortho.get("selected_correlation_matrix")
            else mp_raw.get("pod_correlation_matrix")
        )
    )
    pod_corr_matrix = _to_lightweight_json(raw_corr_mat) if isinstance(raw_corr_mat, Mapping) else {}

    overlap_only_audit: dict[str, Any] = {
        "ok": bool(raw_overlap.get("ok", False)),
        "overlap_days": int(raw_overlap.get("overlap_days") or raw_summary.get("overlap_days") or 0),
        "overlap_oos_bars": int(raw_overlap.get("overlap_oos_bars") or 0),
        "is_sharpe": _finite_round(raw_overlap.get("is_sharpe"), 3),
        "oos_sharpe": _finite_round(raw_overlap.get("oos_sharpe"), 3),
        "oos_net_return_pct": _finite_round(raw_overlap.get("oos_net_return_pct"), 2),
        "oos_max_dd_pct": _finite_round(raw_overlap.get("oos_max_dd_pct"), 2),
        "full_sharpe": _finite_round(raw_overlap.get("full_sharpe"), 3),
        "full_net_return_pct": _finite_round(raw_overlap.get("full_net_return_pct"), 2),
        "diversification_ratio": _finite_round(
            raw_overlap.get("diversification_ratio")
            if raw_overlap.get("diversification_ratio") is not None
            else div_ratio,
            4,
        ),
        "avg_pod_weights": _sanitize_weights_map(raw_overlap.get("avg_pod_weights")),
        "dsr": _to_lightweight_json(raw_overlap.get("dsr")) if isinstance(raw_overlap.get("dsr"), Mapping) else {},
        "cscv_pbo": (
            _to_lightweight_json(raw_overlap.get("cscv_pbo"))
            if isinstance(raw_overlap.get("cscv_pbo"), Mapping)
            else {}
        ),
    }
    if not overlap_only_audit["ok"] and raw_overlap.get("error"):
        overlap_only_audit["error"] = str(raw_overlap.get("error"))

    full_union_summary: dict[str, Any] = {
        "alignment_mode": str(mp_raw.get("alignment_mode") or raw_summary.get("alignment_mode") or ""),
        "periods_per_year": round(float(dynamic_ppy), 2),
        "aligned_bars": int(mp_raw.get("aligned_bars") or raw_summary.get("aligned_bars") or 0),
        "oos_bars": int(mp_raw.get("oos_bars") or raw_summary.get("oos_bars") or 0),
        "is_sharpe": _finite_round(raw_summary.get("is_sharpe"), 3),
        "oos_sharpe": _finite_round(raw_summary.get("oos_sharpe"), 3),
        "oos_net_return_pct": _finite_round(raw_summary.get("oos_net_return_pct"), 2),
        "oos_max_dd_pct": _finite_round(raw_summary.get("oos_max_dd_pct"), 2),
        "full_sharpe": _finite_round(raw_summary.get("full_sharpe"), 3),
        "full_net_return_pct": _finite_round(raw_summary.get("full_net_return_pct"), 2),
        "full_max_dd_pct": _finite_round(raw_summary.get("full_max_dd_pct"), 2),
        "diversification_ratio": _finite_round(top_dr if top_dr is not None else div_ratio, 4),
        "avg_pod_weights": _sanitize_weights_map(
            mp_raw.get("avg_pod_weights") or raw_summary.get("avg_pod_weights")
        ),
        "dsr": _to_lightweight_json(mp_raw.get("dsr")) if isinstance(mp_raw.get("dsr"), Mapping) else {},
        "cscv_pbo": (
            _to_lightweight_json(mp_raw.get("cscv_pbo"))
            if isinstance(mp_raw.get("cscv_pbo"), Mapping)
            else {}
        ),
    }

    pod_details = [pod_cards[pid] for pid in selected_pod_ids if pid in pod_cards]
    selected_families = list(
        dict.fromkeys(str(card["strategy_family"]) for card in pod_details if card.get("strategy_family"))
    )
    is_sel_corr = (
        _to_lightweight_json(ortho.get("selected_correlation_matrix"))
        if isinstance(ortho.get("selected_correlation_matrix"), Mapping)
        else {}
    )

    return _to_lightweight_json({
        "ok": True,
        "generated_utc": generated_utc,
        "paper_only": True,
        "live_unlock_allowed": False,
        "required_paper_days": REQUIRED_PAPER_SOAK_DAYS,
        "n_trials_audit": int(honest_n_trials),
        "periods_per_year": round(float(dynamic_ppy), 2),
        "selection_sample_mode": "is_only",
        "candidate_pod_ids": list(usable_ids),
        "selected_pod_ids": list(selected_pod_ids),
        "selected_families": selected_families,
        "dropped_collinear_pods": dropped_collinear_pods,
        "skipped_pods": skipped_pods,
        "excluded_pods": excluded_pods,
        "max_corr_threshold": round(eff_max_corr, 4),
        "current_causal_pod_weights": current_weights,
        "diversification_ratio": round(float(div_ratio), 4),
        "pod_correlation_matrix": pod_corr_matrix,
        "is_selection_correlation_matrix": is_sel_corr,
        "overlap_only_audit": overlap_only_audit,
        "full_union_summary": full_union_summary,
        "pod_details": pod_details,
    })
