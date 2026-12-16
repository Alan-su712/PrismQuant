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
) -> tuple[dict[str, Any], float]:
    """构建单个入选 Pod 的精简纯标量详情卡，并返回排序得分（优先 oos_sharpe）。"""
    summary = report.get("summary") if isinstance(report.get("summary"), Mapping) else {}
    dsr = report.get("dsr") if isinstance(report.get("dsr"), Mapping) else {}
    cscv_pbo = report.get("cscv_pbo") if isinstance(report.get("cscv_pbo"), Mapping) else {}
    stress_2x = report.get("stress_2x") if isinstance(report.get("stress_2x"), Mapping) else {}

    oos_sharpe = _finite_float_or_none(
        summary.get("oos_sharpe") if "oos_sharpe" in summary else report.get("oos_sharpe")
    )
    full_sharpe = _finite_float_or_none(
        summary.get("full_sharpe") if "full_sharpe" in summary else report.get("full_sharpe")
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
    score = (
        float(oos_sharpe)
        if oos_sharpe is not None
        else (float(full_sharpe) if full_sharpe is not None else 0.0)
    )

    card: dict[str, Any] = {
        "hypothesis_id": str(hyp.hypothesis_id),
        "institution_lineage": str(hyp.institution_lineage),
        "market_track": str(hyp.market_track),
        "interval": str(hyp.interval),
        "execution_fee_mode": eff_fee_mode,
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
) -> dict[str, Any]:
    return _to_lightweight_json({
        "ok": False,
        "generated_utc": generated_utc,
        "paper_only": True,
        "live_unlock_allowed": False,
        "required_paper_days": REQUIRED_PAPER_SOAK_DAYS,
        "error": error,
        "candidate_pod_ids": [str(x) for x in candidate_pod_ids],
        "selected_pod_ids": [str(x) for x in selected_pod_ids],
        "dropped_collinear_pods": list(dropped_collinear_pods),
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
    pod_scores: dict[str, float] = {}
    pod_cards: dict[str, dict[str, Any]] = {}
    panel_cache: dict[tuple[str, str, int, int], dict[str, list[dict[str, Any]]]] = {}

    for hyp in inst_hyps:
        readiness = assess_hypothesis_data_readiness(hyp, warehouse_path=db_path)
        if not readiness.get("ready"):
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
            continue

        preset = hyp.strategy_preset or hyp.formula_or_factor
        eff_market = (
            hyp.universe
            if hyp.universe in {"tradfi", "tradfi_50", "crypto", "crypto_broad"}
            else hyp.market_track
        )
        report = run_institutional_portfolio_backtest(
            panel,
            strategy_preset=preset,
            market=eff_market,
            interval=hyp.interval,
            rebalance_bars=int(hyp.rebalance_bars),
            vol_target_ann=float(hyp.vol_target_ann),
            execution_fee_mode=hyp.execution_fee_mode,
            use_hrp=True,
            use_meta_labeling=(preset == "lopez_meta_crypto_carry_trend"),
            run_pbo_audit=True,
            run_stress_2x=True,
            n_trials_audit=honest_n_trials,
        )
        if not isinstance(report, Mapping) or not report.get("ok"):
            continue

        raw_rets = (
            report.get("net_returns_series")
            if report.get("net_returns_series") is not None
            else report.get("net_returns")
        )
        pod_rets = _extract_valid_float_series(raw_rets)
        if pod_rets is None:
            continue

        hid = str(hyp.hypothesis_id)
        pod_returns_map[hid] = pod_rets
        pod_ts = _extract_valid_int_series(report.get("timestamps_series"), len(pod_rets))
        if pod_ts is not None:
            pod_timestamps_map[hid] = pod_ts
        card, score = _extract_pod_card(hyp, report)
        pod_cards[hid] = card
        pod_scores[hid] = score

    candidate_pod_ids = list(pod_returns_map.keys())
    if len(candidate_pod_ids) < 2:
        return _failure_blueprint(
            generated_utc=generated_utc,
            error="本地仓可用机构 Pod 不足 2 个，无法构建跨市场正交双核蓝图",
            candidate_pod_ids=candidate_pod_ids,
            selected_pod_ids=[],
            dropped_collinear_pods=[],
            max_corr_threshold=eff_max_corr,
            n_trials_audit=honest_n_trials,
            pod_details=[pod_cards[pid] for pid in candidate_pod_ids],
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
        )

    ortho = select_orthogonal_pods(
        usable_rets,
        pod_timestamps_map=usable_ts,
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
            pod_details=[pod_cards[pid] for pid in selected_pod_ids if pid in pod_cards],
        )

    sel_rets = {pid: usable_rets[pid] for pid in selected_pod_ids}
    sel_ts = {pid: usable_ts[pid] for pid in selected_pod_ids} if usable_ts is not None else None

    mp_raw = run_multi_pod_risk_parity_allocator(
        sel_rets,
        pod_timestamps_map=sel_ts,
        rebalance_bars=5,
        vol_window=30,
        oos_ratio=0.20,
        periods_per_year=252.0,
        n_trials_audit=honest_n_trials,
    )
    if not isinstance(mp_raw, Mapping) or not mp_raw.get("ok"):
        err_msg = (
            str(mp_raw.get("error") or "Multi-Pod 风险平价母组合计算失败")
            if isinstance(mp_raw, Mapping)
            else "Multi-Pod 风险平价母组合返回异常格式"
        )
        return _failure_blueprint(
            generated_utc=generated_utc,
            error=err_msg,
            candidate_pod_ids=usable_ids,
            selected_pod_ids=selected_pod_ids,
            dropped_collinear_pods=dropped_collinear_pods,
            max_corr_threshold=eff_max_corr,
            n_trials_audit=honest_n_trials,
            pod_details=[pod_cards[pid] for pid in selected_pod_ids if pid in pod_cards],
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

    return _to_lightweight_json({
        "ok": True,
        "generated_utc": generated_utc,
        "paper_only": True,
        "live_unlock_allowed": False,
        "required_paper_days": REQUIRED_PAPER_SOAK_DAYS,
        "n_trials_audit": int(honest_n_trials),
        "candidate_pod_ids": list(usable_ids),
        "selected_pod_ids": list(selected_pod_ids),
        "dropped_collinear_pods": dropped_collinear_pods,
        "max_corr_threshold": round(eff_max_corr, 4),
        "current_causal_pod_weights": current_weights,
        "diversification_ratio": round(float(div_ratio), 4),
        "pod_correlation_matrix": pod_corr_matrix,
        "overlap_only_audit": overlap_only_audit,
        "full_union_summary": full_union_summary,
        "pod_details": pod_details,
    })
