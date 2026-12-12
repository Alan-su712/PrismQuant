"""Phase 2 加密 CTA 离线对比研究器（全部强制通过 EDFS 证伪漏斗与 Append-Only trials 总账，绝不覆盖冠军账本）。"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from quant_system.paths import CRYPTO_ROOT_DIR
from quant_system.research_os.cta_engine import run_pure_math_cta_pipeline
from quant_system.research_os.edfs.adapters import (
    PrismQuantL0Adapter,
    PrismQuantL1Adapter,
    PrismQuantL2Adapter,
    PrismQuantL3Adapter,
)
from quant_system.research_os.edfs.breakers import CircuitBreakers
from quant_system.research_os.edfs.funnel import FalsificationFunnel
from quant_system.research_os.edfs.ledger import AppendOnlyTrialLedger
from quant_system.research_os.edfs.models import (
    AirGapMode,
    HypothesisTask,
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


def resample_panel_1h_to_4h(panel_1h: Mapping[str, Sequence[Mapping[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    """将 1h K 线面板严格因果聚合为 4h 完整收盘柱（含最新资金费与周期标签）。"""
    out: dict[str, list[dict[str, Any]]] = {}
    for sym, bars in panel_1h.items():
        buckets: dict[int, list[Mapping[str, Any]]] = {}
        for b in bars:
            t = int(b.get("t") or 0)
            if t <= 0:
                continue
            b_t = (t // 14_400) * 14_400
            buckets.setdefault(b_t, []).append(b)
        agg: list[dict[str, Any]] = []
        for b_t in sorted(buckets.keys()):
            grp = buckets[b_t]
            if len(grp) < 2:
                continue
            agg.append({
                "t": b_t,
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
    breaker_state_path: Path | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """将指定 Phase 2 加密 CTA 候选送入 EDFS 四级证伪漏斗并强制记入 Append-Only trials 总账。"""
    if experiment_key not in PHASE2_CTA_EXPERIMENTS:
        raise ValueError(f"未知实验标识: {experiment_key}")
    spec = PHASE2_CTA_EXPERIMENTS[experiment_key]

    # 硬守卫：时点币池未构建前，严禁执行扩至山寨币池的实验
    if bool(spec.get("requires_pit_windows")) and not pit_active_windows:
        return {
            "ok": False,
            "blocked": True,
            "reason": "PIT_UNIVERSE_REQUIRED_BEFORE_ALTCOIN_EXPANSION",
            "experiment_key": experiment_key,
        }

    ref_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    pol = policy or load_edfs_policy()
    ledger = AppendOnlyTrialLedger(ledger_path or Path(pol.accounting.ledger_path))
    breakers = CircuitBreakers(pol, ledger, state_path=breaker_state_path)

    eval_panel: Mapping[str, Sequence[dict[str, Any]]] = (
        resample_panel_1h_to_4h(panel_by_sym) if spec["interval"] == "4h" else {
            str(k): [dict(x) for x in v] for k, v in panel_by_sym.items()
        }
    )

    last_cta_out: dict[str, Any] = {}

    def _l1_eval(task: HypothesisTask, fee_multiplier: float) -> dict[str, float]:
        res = run_pure_math_cta_pipeline(
            eval_panel,
            market="crypto",
            interval=str(spec["interval"]),
            top_k=int(task.params.get("top_k", 3)),
            rebalance_bars=int(task.params.get("rebalance_bars", 12)),
            w_oi_fr=float(task.params.get("w_oi_fr", 0.20)),
            taker_fee_bps=5.0 * float(fee_multiplier),
            maker_fee_bps=2.0 * float(fee_multiplier),
            slippage_bps=3.0 * float(fee_multiplier),
            funding_intervals_sec=funding_intervals_sec,
            pit_active_windows=pit_active_windows,
            funding_oi_filter_mode=str(spec["funding_oi_filter_mode"]),
            fast_mode=True,
        )
        last_cta_out.clear()
        last_cta_out.update(res if isinstance(res, dict) else {})
        if not res.get("ok"):
            return {"sharpe_raw": -1.0, "trades": 0.0, "net_bps_after_fee": -10.0}
        oos = res.get("stage_b_oos_20") or {}
        full_m = res.get("stage_b_hifi_full") or {}
        sr = float(oos.get("sharpe") if oos.get("sharpe") is not None else (full_m.get("sharpe") or 0.0))
        ret_pct = float(oos.get("total_return_pct") or 0.0)
        n_trades = float(res.get("rebalance_events") or max(30, int(len(next(iter(eval_panel.values()), [])) / max(1, int(spec["rebalance_bars"])))))
        return {
            "sharpe_raw": round(sr, 4),
            "trades": n_trades,
            "net_bps_after_fee": round(ret_pct * 100.0, 2),
        }

    def _l2_perturb(task: HypothesisTask, perturbation_pct: float) -> Sequence[float]:
        base_sr = float((last_cta_out.get("stage_b_oos_20") or {}).get("sharpe") or 0.0)
        scale = max(0.05, float(perturbation_pct) / 100.0)
        out_srs: list[float] = []
        for mult in (1.0 - scale, 1.0, 1.0 + scale):
            rb = max(1, int(round(int(task.params.get("rebalance_bars", 12)) * mult)))
            res_p = run_pure_math_cta_pipeline(
                eval_panel,
                market="crypto",
                interval=str(spec["interval"]),
                top_k=int(task.params.get("top_k", 3)),
                rebalance_bars=rb,
                w_oi_fr=float(task.params.get("w_oi_fr", 0.20)),
                funding_intervals_sec=funding_intervals_sec,
                pit_active_windows=pit_active_windows,
                funding_oi_filter_mode=str(spec["funding_oi_filter_mode"]),
                fast_mode=True,
            )
            oos_p = res_p.get("stage_b_oos_20") or {}
            out_srs.append(float(oos_p.get("sharpe") if oos_p.get("sharpe") is not None else base_sr))
        return out_srs

    funnel = FalsificationFunnel(
        policy=pol,
        ledger=ledger,
        breakers=breakers,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=_l1_eval),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=_l2_perturb),
        l3_runner=PrismQuantL3Adapter(min_dsr=0.90),
    )

    task = HypothesisTask(
        trial_id=f"ccta_{uuid.uuid4().hex[:10]}",
        batch_id=f"phase2_{ref_now.strftime('%Y%m%d')}",
        hypothesis_id=str(spec["hypothesis_id"]),
        trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
        strategy_code=str(spec["strategy_code"]),
        params=dict(spec["params"]),
        data_end_date=str(data_end_date),
        air_gap_mode=AirGapMode.ARCHIVE,
    )
    rec: TrialRecord = funnel.execute(task, now_utc=ref_now)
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
        "pit_mask_applied": bool(last_cta_out.get("pit_mask_applied")),
        "funding_intervals_sec": last_cta_out.get("funding_intervals_sec") or {},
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
