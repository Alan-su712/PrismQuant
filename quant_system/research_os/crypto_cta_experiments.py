"""Phase 2 加密 CTA 离线对比研究器（全部强制通过 EDFS 证伪漏斗与 Append-Only trials 总账，绝不覆盖冠军账本）。"""

from __future__ import annotations

import math
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from quant_system.paths import CRYPTO_ROOT_DIR, ROOT
from quant_system.research_os.cta_engine import run_pure_math_cta_pipeline
from quant_system.research_os.hmm_regime import _bars_per_year
from quant_system.research_os.edfs.adapters import (
    PrismQuantL0Adapter,
    PrismQuantL1Adapter,
    PrismQuantL2Adapter,
    PrismQuantL3Adapter,
)
from quant_system.research_os.edfs.breakers import (
    CircuitBreakers,
    VerifiedDataset,
    verify_panel_for_air_gap,
)
from quant_system.research_os.edfs.funnel import FalsificationFunnel
from quant_system.research_os.edfs.ledger import AppendOnlyTrialLedger
from quant_system.research_os.edfs.models import (
    AirGapMode,
    FunnelStage,
    HoldoutAirGapError,
    HypothesisTask,
    SandboxEvaluatorSpec,
    TrialRecord,
    TriggerEventType,
)
from quant_system.research_os.edfs.policy import EDFSPolicy, load_edfs_policy

# 预注册 Phase 2 三组离线实验候选（每项自由参数严格 <= 4，确保符合 L0 静态门禁）
PHASE2_CTA_EXPERIMENTS: dict[str, dict[str, Any]] = {
    "exp_pit_universe_30": {
        "hypothesis_id": "crypto_cta_pit_universe_30",
        "requires_pit_windows": True,
        "interval": "1h",
        "rebalance_bars": 12,
        "funding_oi_filter_mode": "default",
        "strategy_code": "signal = 0.30 * csmom + 0.35 * tsmom + 0.15 * orderflow + 0.20 * oi_fr",
        "params": {"rebalance_bars": 12, "top_k": 5, "w_oi_fr": 0.20},
    },
    "exp_funding_oi_filter": {
        "hypothesis_id": "crypto_cta_funding_oi_cool_filter",
        "requires_pit_windows": False,
        "interval": "1h",
        "rebalance_bars": 12,
        "funding_oi_filter_mode": "breakout_moderate_oi_cool_fr",
        "strategy_code": "signal = breakout_filter(csmom, tsmom, oi_z, funding_bps)",
        "params": {"rebalance_bars": 12, "top_k": 3, "w_oi_fr": 0.25},
    },
    "exp_4h_base_timeframe": {
        "hypothesis_id": "crypto_cta_4h_base_timeframe",
        "requires_pit_windows": False,
        "interval": "4h",
        "rebalance_bars": 3,
        "funding_oi_filter_mode": "default",
        "strategy_code": "signal = resample_4h_cta(csmom, tsmom, orderflow, oi_fr)",
        "params": {"rebalance_bars": 3, "top_k": 3, "w_oi_fr": 0.20},
    },
}


def _validate_and_normalize_pit_windows(
    pit_active_windows: Any,
) -> dict[str, list[int | None]] | None:
    """零魔术方法校验 pit_active_windows 并转换为严格 JSON 兼容表示。"""
    if pit_active_windows is None:
        return None
    if type(pit_active_windows) is not dict:
        raise HoldoutAirGapError("pit_active_windows 必须为原生 dict 或 None")
    out: dict[str, list[int | None]] = {}
    for sym, win in dict.items(pit_active_windows):
        if type(sym) is not str or not sym or len(sym) > 64:
            raise HoldoutAirGapError("pit_active_windows 键必须为非空短原生 str")
        if type(win) not in (tuple, list) or len(win) != 2:
            raise HoldoutAirGapError(f"pit_active_windows[{sym!r}] 必须为 2 元 tuple/list")
        s_ts, e_ts = win[0], win[1]
        if type(s_ts) is not int or abs(s_ts) > 10**18:
            raise HoldoutAirGapError(f"pit_active_windows[{sym!r}][0] 必须为原生 int")
        if e_ts is not None and (type(e_ts) is not int or abs(e_ts) > 10**18):
            raise HoldoutAirGapError(f"pit_active_windows[{sym!r}][1] 必须为原生 int 或 None")
        out[sym] = [s_ts, e_ts]
    return out


def _validate_and_normalize_funding_intervals(
    funding_intervals_sec: Any,
) -> dict[str, int] | None:
    """零魔术方法校验 funding_intervals_sec 并转换为严格 JSON 兼容字典。"""
    if funding_intervals_sec is None:
        return None
    if type(funding_intervals_sec) is not dict:
        raise HoldoutAirGapError("funding_intervals_sec 必须为原生 dict 或 None")
    out: dict[str, int] = {}
    for sym, iv in dict.items(funding_intervals_sec):
        if type(sym) is not str or not sym or len(sym) > 64:
            raise HoldoutAirGapError("funding_intervals_sec 键必须为非空短原生 str")
        if type(iv) is not int or iv < 0 or iv > 604_800:
            raise HoldoutAirGapError(f"funding_intervals_sec[{sym!r}] 必须为合法非负原生 int")
        out[sym] = iv
    return out


def _restore_pit_windows_from_config(raw: Any) -> dict[str, tuple[int, int | None]] | None:
    if not isinstance(raw, dict):
        return None
    return {
        str(k): (int(v[0]), None if v[1] is None else int(v[1]))
        for k, v in raw.items()
    }


def _extract_l1_metadata(res: Any) -> dict[str, Any]:
    if not isinstance(res, dict):
        return {"pit_mask_applied": False, "funding_intervals_sec": {}}
    raw_fi = res.get("funding_intervals_sec") or {}
    clean_fi: dict[str, int] = {}
    if isinstance(raw_fi, Mapping):
        for k, v in raw_fi.items():
            if isinstance(k, str) and len(k) <= 64 and isinstance(v, (int, float)) and not isinstance(v, bool):
                iv = max(0, min(604_800, int(v)))
                clean_fi[k] = iv
    return {
        "pit_mask_applied": bool(res.get("pit_mask_applied")),
        "funding_intervals_sec": clean_fi,
    }


def crypto_cta_l1_evaluator(
    task: HypothesisTask,
    fee_multiplier: float,
    *,
    dataset: VerifiedDataset,
    config: dict[str, Any],
    session_state: dict[str, Any],
) -> dict[str, Any]:
    """AppContainer 子进程内执行的加密 CTA L1 评估入口（纯导入引用，零闭包/零 pickle）。"""
    bound_panel = dataset.get_panel()
    pit_windows = _restore_pit_windows_from_config(config.get("pit_active_windows"))
    funding_ivs = config.get("funding_intervals_sec")
    res = run_pure_math_cta_pipeline(
        bound_panel,
        market="crypto",
        interval=str(config["interval"]),
        top_k=int(task.params.get("top_k", 3)),
        rebalance_bars=int(task.params.get("rebalance_bars", 12)),
        w_oi_fr=float(task.params.get("w_oi_fr", 0.20)),
        taker_fee_bps=5.0 * float(fee_multiplier),
        maker_fee_bps=2.0 * float(fee_multiplier),
        slippage_bps=3.0 * float(fee_multiplier),
        funding_intervals_sec=funding_ivs,
        pit_active_windows=pit_windows,
        funding_oi_filter_mode=str(config["funding_oi_filter_mode"]),
        fast_mode=True,
    )
    session_state["last_cta_out"] = res if isinstance(res, dict) else {}
    meta = _extract_l1_metadata(res)
    if not (isinstance(res, dict) and res.get("ok")):
        return {"sharpe_raw": -1.0, "trades": 0.0, "net_bps_after_fee": -10.0, "metadata": meta}
    oos = res.get("stage_b_oos_20") or {}
    full_m = res.get("stage_b_hifi_full") or {}
    sr = float(oos.get("sharpe") if oos.get("sharpe") is not None else (full_m.get("sharpe") or 0.0))
    ret_pct = float(oos.get("total_return_pct") or 0.0)
    n_trades = float(
        res.get("rebalance_events")
        or max(30, int(len(next(iter(bound_panel.values()), [])) / max(1, int(config["rebalance_bars"]))))
    )
    return {
        "sharpe_raw": round(sr, 4),
        "trades": n_trades,
        "net_bps_after_fee": round(ret_pct * 100.0, 2),
        "metadata": meta,
    }


def crypto_cta_l2_perturbation(
    task: HypothesisTask,
    perturbation_pct: float,
    *,
    dataset: VerifiedDataset,
    config: dict[str, Any],
    session_state: dict[str, Any],
) -> list[float]:
    """AppContainer 子进程内执行的加密 CTA L2 参数邻域扰动评估入口。"""
    bound_panel = dataset.get_panel()
    pit_windows = _restore_pit_windows_from_config(config.get("pit_active_windows"))
    funding_ivs = config.get("funding_intervals_sec")
    last_cta_out = session_state.get("last_cta_out") or {}
    base_sr = float((last_cta_out.get("stage_b_oos_20") or {}).get("sharpe") or 0.0)
    scale = max(0.05, float(perturbation_pct) / 100.0)
    out_srs: list[float] = []
    for mult in (1.0 - scale, 1.0, 1.0 + scale):
        rb = max(1, int(round(int(task.params.get("rebalance_bars", 12)) * mult)))
        res_p = run_pure_math_cta_pipeline(
            bound_panel,
            market="crypto",
            interval=str(config["interval"]),
            top_k=int(task.params.get("top_k", 3)),
            rebalance_bars=rb,
            w_oi_fr=float(task.params.get("w_oi_fr", 0.20)),
            funding_intervals_sec=funding_ivs,
            pit_active_windows=pit_windows,
            funding_oi_filter_mode=str(config["funding_oi_filter_mode"]),
            fast_mode=True,
        )
        oos_p = (res_p.get("stage_b_oos_20") or {}) if isinstance(res_p, dict) else {}
        out_srs.append(float(oos_p.get("sharpe") if oos_p.get("sharpe") is not None else base_sr))
    session_state["last_l2_sharpes"] = list(out_srs)
    return out_srs


def crypto_cta_l3_evaluator(
    task: HypothesisTask,
    slippage_multiplier: float,
    _max_token_budget: int,
    *,
    dataset: VerifiedDataset,
    config: dict[str, Any],
    session_state: dict[str, Any],
) -> dict[str, Any]:
    """AppContainer 子进程内执行的加密 CTA L3 红队评估入口。"""
    bound_panel = dataset.get_panel()
    pit_windows = _restore_pit_windows_from_config(config.get("pit_active_windows"))
    funding_ivs = config.get("funding_intervals_sec")
    l1_fee_mult = float(config.get("l1_fee_multiplier", 1.5))
    res_l3 = run_pure_math_cta_pipeline(
        bound_panel,
        market="crypto",
        interval=str(config["interval"]),
        top_k=int(task.params.get("top_k", 3)),
        rebalance_bars=int(task.params.get("rebalance_bars", 12)),
        w_oi_fr=float(task.params.get("w_oi_fr", 0.20)),
        taker_fee_bps=5.0 * l1_fee_mult,
        maker_fee_bps=2.0 * l1_fee_mult,
        slippage_bps=3.0 * float(slippage_multiplier),
        funding_intervals_sec=funding_ivs,
        pit_active_windows=pit_windows,
        funding_oi_filter_mode=str(config["funding_oi_filter_mode"]),
        fast_mode=True,
    )
    if not (isinstance(res_l3, dict) and res_l3.get("ok")):
        return {"sharpe_after_2x_slip": -1.0, "cross_market_passed": False, "token_cost": 0}
    oos = res_l3.get("stage_b_oos_20") or {}
    full_m = res_l3.get("stage_b_hifi_full") or {}
    sr_l3 = float(oos.get("sharpe") if oos.get("sharpe") is not None else (full_m.get("sharpe") or 0.0))
    # 严格提取未降采样的纯 20% OOS 逐 bar 收益序列，严禁混入 80% 样本内曲线或 UI 降采样点
    raw_oos_rets = res_l3.get("oos_bar_returns")
    if isinstance(raw_oos_rets, Sequence) and not isinstance(raw_oos_rets, (str, bytes)):
        rets = [
            float(x)
            for x in raw_oos_rets
            if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(float(x))
        ]
    else:
        curves = res_l3.get("curves") or []
        oos_pts = [pt for pt in curves if isinstance(pt, Mapping) and pt.get("is_oos") is True]
        rets = [
            float(pt["hifi_ret"])
            for pt in oos_pts
            if pt.get("hifi_ret") is not None and math.isfinite(float(pt["hifi_ret"]))
        ]
        if not rets:
            eqs = [
                float(pt["hifi_eq"])
                for pt in oos_pts
                if pt.get("hifi_eq") is not None and math.isfinite(float(pt["hifi_eq"]))
            ]
            rets = [(eqs[i] - eqs[i - 1]) / max(eqs[i - 1], 1e-12) for i in range(1, len(eqs))]
    last_l2 = list(session_state.get("last_l2_sharpes") or [])
    hist_srs = list(config.get("hist_srs_snapshot") or [])
    trial_srs = last_l2 + hist_srs
    return {
        "sharpe_after_2x_slip": sr_l3,
        "returns": rets[:50_000],
        "trial_sharpes": trial_srs[:10_000],
        # 离线单市场加密实验未执行独立跨市场盲测，fail-closed 记 False（绝不默认自证放行）
        "cross_market_passed": False,
        "token_cost": 0,
    }


def resample_panel_1h_to_4h(panel_1h: Mapping[str, Sequence[Mapping[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    """将 1h K 线面板严格因果聚合为 4h 完整收盘柱（兼容秒级与毫秒级 UTC 时间戳）。"""
    out: dict[str, list[dict[str, Any]]] = {}
    for sym, bars in panel_1h.items():
        buckets: dict[int, list[Mapping[str, Any]]] = {}
        is_ms = False
        for b in bars:
            raw_t = int(b.get("t") or 0)
            if raw_t <= 0:
                continue
            if raw_t >= 100_000_000_000:
                is_ms = True
                t_sec = raw_t // 1000
            else:
                t_sec = raw_t
            b_t = (t_sec // 14_400) * 14_400
            buckets.setdefault(b_t, []).append(b)
        agg: list[dict[str, Any]] = []
        for b_t in sorted(buckets.keys()):
            grp = buckets[b_t]
            if len(grp) < 2:
                continue
            agg.append({
                "t": b_t * 1000 if is_ms else b_t,
                "o": float(grp[0]["o"]),
                "h": max(float(x["h"]) for x in grp),
                "l": min(float(x["l"]) for x in grp),
                "c": float(grp[-1]["c"]),
                "v": sum(float(x.get("v") or 0.0) for x in grp),
                "qv": sum(float(x.get("qv") or (float(x.get("v") or 0.0) * float(x["c"]))) for x in grp),
                "funding_rate": float(grp[-1].get("funding_rate") or 0.0),
                "funding_interval_sec": int(grp[-1].get("funding_interval_sec") or 28_800),
                "oi": float(grp[-1].get("oi") or 0.0),
                "oi_usd": float(grp[-1].get("oi_usd") or 0.0),
                "taker_ls_ratio": float(grp[-1].get("taker_ls_ratio") or 1.0),
            })
        if agg:
            out[str(sym)] = agg
    return out


def run_crypto_cta_edfs_experiment(
    experiment_key: str,
    panel_by_sym: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    data_end_date: str,
    pit_active_windows: Mapping[str, tuple[int, int | None]] | None = None,
    funding_intervals_sec: Mapping[str, int] | None = None,
    policy: EDFSPolicy | None = None,
    ledger_path: Path | None = None,
    legacy_trials_path: Path | None = None,
    breaker_state_path: Path | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """将指定 Phase 2 加密 CTA 候选送入 EDFS 四级证伪漏斗并强制记入 Append-Only trials 总账。"""
    if type(experiment_key) is not str or experiment_key not in PHASE2_CTA_EXPERIMENTS:
        raise ValueError(f"未知实验标识: {experiment_key!r}")
    if type(data_end_date) is not str:
        raise HoldoutAirGapError("data_end_date 必须为原生 str")
    spec = PHASE2_CTA_EXPERIMENTS[experiment_key]

    clean_pit_windows = _validate_and_normalize_pit_windows(pit_active_windows)
    clean_funding_ivs = _validate_and_normalize_funding_intervals(funding_intervals_sec)

    # 硬守卫：时点币池未构建前，严禁执行扩至山寨币池的实验
    if bool(spec.get("requires_pit_windows")) and not clean_pit_windows:
        return {
            "ok": False,
            "blocked": True,
            "reason": "PIT_UNIVERSE_REQUIRED_BEFORE_ALTCOIN_EXPANSION",
            "experiment_key": experiment_key,
        }

    ref_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    pol = policy or load_edfs_policy()
    resolved_ledger = ledger_path or (ROOT / pol.accounting.ledger_path)
    resolved_legacy = (
        legacy_trials_path
        if legacy_trials_path is not None
        else (
            Path(pol.accounting.legacy_trials_path)
            if Path(pol.accounting.legacy_trials_path).is_absolute()
            else (ROOT / pol.accounting.legacy_trials_path)
        )
    )
    resolved_state = (
        breaker_state_path
        if breaker_state_path is not None
        else (Path(pol.state_path) if Path(pol.state_path).is_absolute() else (ROOT / pol.state_path))
    )
    ledger = AppendOnlyTrialLedger(resolved_ledger, legacy_trials_path=resolved_legacy)
    breakers = CircuitBreakers(pol, ledger, state_path=resolved_state)

    # P0-3 / R1: 在任何重采样或 evaluator 调用前扫描原始面板真实最大时间戳并签发不可伪造气隙证明
    raw_evidence = verify_panel_for_air_gap(panel_by_sym)
    pre_task = HypothesisTask(
        trial_id=f"ccta_{uuid.uuid4().hex[:10]}",
        batch_id=f"phase2_{ref_now.strftime('%Y%m%d')}",
        hypothesis_id=str(spec["hypothesis_id"]),
        trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
        strategy_code=str(spec["strategy_code"]),
        params=dict(spec["params"]),
        data_end_date=data_end_date,
        air_gap_mode=AirGapMode.ARCHIVE,
        actual_data_max_date=raw_evidence.max_utc_date.isoformat(),
    )
    breakers.check_holdout_air_gap(
        pre_task,
        now_utc=ref_now,
        data_evidence=raw_evidence,
        require_verified_data=True,
    )

    eval_panel: dict[str, list[dict[str, Any]]] = (
        resample_panel_1h_to_4h(panel_by_sym)
        if spec["interval"] == "4h"
        else {sym: [dict(x) for x in bars] for sym, bars in dict.items(panel_by_sym)}  # type: ignore[arg-type]
    )
    # 4h 重采样后二次扫描真实最大时间戳并签发可信句柄，杜绝分桶边界泄漏
    eval_evidence = verify_panel_for_air_gap(eval_panel)
    effective_max_dt = max(raw_evidence.max_utc_date, eval_evidence.max_utc_date)
    breakers.check_holdout_air_gap(
        pre_task,
        now_utc=ref_now,
        data_evidence=eval_evidence,
        require_verified_data=True,
    )

    hist_srs_snapshot: list[float] = [
        float(r.sharpe_raw)
        for r in ledger.read_all()
        if r.sharpe_raw is not None and math.isfinite(float(r.sharpe_raw))
    ][-5000:]

    base_cfg: dict[str, Any] = {
        "interval": str(spec["interval"]),
        "rebalance_bars": int(spec["rebalance_bars"]),
        "funding_oi_filter_mode": str(spec["funding_oi_filter_mode"]),
        "pit_active_windows": clean_pit_windows,
        "funding_intervals_sec": clean_funding_ivs,
    }
    l3_cfg = dict(base_cfg)
    l3_cfg["l1_fee_multiplier"] = float(pol.funnel.l1_fee_multiplier)
    l3_cfg["hist_srs_snapshot"] = hist_srs_snapshot

    mod_name = "quant_system.research_os.crypto_cta_experiments"
    l1_spec = SandboxEvaluatorSpec.from_import(mod_name, "crypto_cta_l1_evaluator", config=base_cfg)
    l2_spec = SandboxEvaluatorSpec.from_import(mod_name, "crypto_cta_l2_perturbation", config=base_cfg)
    l3_spec = SandboxEvaluatorSpec.from_import(mod_name, "crypto_cta_l3_evaluator", config=l3_cfg)

    l3_ppy = _bars_per_year(str(spec["interval"]), market="crypto")
    funnel = FalsificationFunnel(
        policy=pol,
        ledger=ledger,
        breakers=breakers,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=l1_spec),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=l2_spec),
        l3_runner=PrismQuantL3Adapter(
            evaluator=l3_spec,
            min_dsr=0.90,
            market="crypto",
            periods_per_year=l3_ppy,
        ),
        data_evidence=eval_evidence,
    )

    task = HypothesisTask(
        trial_id=pre_task.trial_id,
        batch_id=pre_task.batch_id,
        hypothesis_id=pre_task.hypothesis_id,
        trigger_event=pre_task.trigger_event,
        strategy_code=pre_task.strategy_code,
        params=dict(pre_task.params),
        data_end_date=data_end_date,
        air_gap_mode=AirGapMode.ARCHIVE,
        actual_data_max_date=effective_max_dt.isoformat(),
    )
    rec: TrialRecord = funnel.execute(task, now_utc=ref_now)
    l1_meta = funnel.last_stage_metadata.get(FunnelStage.L1_FAST_SCREEN) or {}
    return {
        "ok": True,
        "blocked": False,
        "experiment_key": experiment_key,
        "trial_id": rec.trial_id,
        "hypothesis_id": rec.hypothesis_id,
        "status": rec.status,
        "max_stage_reached": rec.max_stage_reached,
        "kill_reason_code": rec.kill_reason_code,
        "effective_n_weight": rec.effective_n_weight,
        "sharpe_raw": rec.sharpe_raw,
        "dsr_score": rec.dsr_score,
        "pit_mask_applied": bool(l1_meta.get("pit_mask_applied")),
        "funding_intervals_sec": dict(l1_meta.get("funding_intervals_sec") or {}),
        "challenger_shadow_spec": (
            create_challenger_shadow_spec(experiment_key, venue="binance")
            if rec.status == "CANDIDATE_PAPER"
            else None
        ),
    }


def create_challenger_shadow_spec(experiment_key: str, *, venue: str = "binance") -> dict[str, Any]:
    """生成与冠军 Alpha-X 账本物理隔离的 Phase 3 挑战者并行影子账本规格（绝不重置冠军账本）。"""
    clean_k = "".join(ch for ch in str(experiment_key).lower() if ch.isalnum() or ch in {"_", "-"}) or "challenger"
    v_slug = "".join(ch for ch in str(venue).lower() if ch.isalnum() or ch in {"_", "-"}) or "binance"
    shadow_path = CRYPTO_ROOT_DIR / v_slug / f"shadow_challenger_{clean_k}.json"
    return {
        "experiment_key": clean_k,
        "venue": v_slug,
        "shadow_state_path": str(shadow_path),
        "champion_untouched": True,
        "min_parallel_paper_days": 90,
        "promotion_gates": {
            "max_cost_drift_pct": 20.0,
            "max_slippage_multiplier": 1.5,
            "require_beat_champion_oos": True,
        },
    }
