"""预测市场 Phase 2 概率校准实验室：在线 Brier 自进化风控 + 5m 历史 Walk-Forward 胜率回测引擎。

核心职责：
1. `compute_online_brier_guard(ledger_state)`：
   - 实时统计样本外 Brier Score、Brier Skill Score (BSS = 1 - Brier_model / Brier_mkt)、
     分币种/分概率桶校准误差，在模型近期落后市场基线时自动输出防御降仓乘数与 Edge 门槛惩罚。
2. `run_crypto_5m_walkforward_backtest(...)`：
   - 基于币安真实历史 1m K 线（零未来函数严格 Walk-Forward 切分），
     客观对比「厚尾 Student-t 跳跃模型 2.0」vs「经典高斯 BSM 1.0」vs「基准盘口」的
     Brier Score、Log-Loss、ECE 校准误差、10 档可靠性校准曲线、分时间桶表现与扣滑点 1/4 凯利净值曲线。
"""

from __future__ import annotations

import json
import math
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from quant_system.io_utils import atomic_write_json
from quant_system.paths import PREDICTION_CALIBRATION_REPORT_PATH
from quant_system.prediction.crypto_short_pricer import (
    TransportFn,
    _norm_cdf,
    apply_online_bayesian_calibration,
    compute_student_t_jump_up_probability,
    estimate_parkinson_ewma_vol,
    fetch_binance_1m_klines,
)
from quant_system.prediction.prediction_ledger import (
    DIRECTIONAL_PILLARS,
    NON_DIRECTIONAL_PILLARS,
    infer_record_pillar,
)


def _parse_iso_dt(raw: datetime | str | None) -> datetime | None:
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc) if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _row_brier_available_dt(rec: dict[str, Any]) -> datetime | None:
    """严格判定该条历史结算记录的到期 Brier 真实可观测时间（杜绝提前平仓回填穿越）。"""
    avail = _parse_iso_dt(rec.get("brier_available_utc"))
    if avail is not None:
        return avail
    if str(rec.get("settlement_type") or "") == "EARLY_EXIT":
        end_dt = _parse_iso_dt(rec.get("end_date"))
        bf_dt = _parse_iso_dt(rec.get("brier_backfilled_utc"))
        if end_dt is not None and bf_dt is not None:
            return max(end_dt + timedelta(seconds=12), bf_dt)
        if end_dt is not None:
            return end_dt + timedelta(seconds=12)
        if bf_dt is not None:
            return bf_dt
    return _parse_iso_dt(rec.get("settled_utc"))


def _binary_log_loss(prob: float, outcome: float) -> float:
    p = max(1e-4, min(1.0 - 1e-4, float(prob)))
    y = 1.0 if outcome >= 0.5 else 0.0
    return -(y * math.log(p) + (1.0 - y) * math.log(1.0 - p))


def _extract_causal_pillar_rows(
    ledger_state: dict[str, Any] | None,
    *,
    as_of_utc: datetime | str | None = None,
    strategy_pillar: str | None = None,
) -> tuple[list[dict[str, Any]], str, dict[str, int]]:
    """严格按 brier_available_utc 因果排序并按 strategy_pillar 物理隔离，绝不混洗 5m/Deribit/LLM。"""
    as_of_dt = _parse_iso_dt(as_of_utc)
    settled = list((ledger_state or {}).get("settled") or [])
    req_pillar = str(strategy_pillar or "").strip().upper()

    valid_rows: list[tuple[datetime, int, str, dict[str, Any]]] = []
    min_dt = datetime.min.replace(tzinfo=timezone.utc)
    for idx, s in enumerate(settled):
        if not isinstance(s, dict):
            continue
        if s.get("model_brier") is None or s.get("market_brier") is None:
            continue
        avail_dt = _row_brier_available_dt(s)
        if as_of_dt is not None:
            if avail_dt is None or avail_dt > as_of_dt:
                continue
        pillar = infer_record_pillar(s)
        valid_rows.append((avail_dt or min_dt, idx, pillar, s))

    # 无论 as_of_utc 是否为 None，均严格按 brier_available_utc 因果升序排序
    valid_rows.sort(key=lambda item: (item[0], item[1]))

    by_pillar: dict[str, list[dict[str, Any]]] = {}
    for _, _, pillar, rec in valid_rows:
        by_pillar.setdefault(pillar, []).append(rec)

    per_pillar_counts = {p: len(rs) for p, rs in by_pillar.items()}

    if req_pillar:
        return list(by_pillar.get(req_pillar) or []), req_pillar, per_pillar_counts

    if not by_pillar:
        return [], "UNSPECIFIED", {}

    # 默认按方向性支柱隔离：排除 TAIL_CARRY/COMB_ARB 等非方向性支柱，若存在多支柱则绝不混洗
    dir_pillars = [p for p in by_pillar if p not in NON_DIRECTIONAL_PILLARS]
    cand_pillars = dir_pillars if dir_pillars else list(by_pillar.keys())
    if len(cand_pillars) == 1:
        active_pillar = cand_pillars[0]
    else:
        # 优先选取最新一条可观测记录所属支柱；若时间相同则优先 DERIBIT_SURFACE，其次样本数最多者
        latest_dt_by_p: dict[str, datetime] = {}
        for avail_dt, _, pillar, _ in valid_rows:
            if pillar in cand_pillars:
                latest_dt_by_p[pillar] = avail_dt
        active_pillar = max(
            cand_pillars,
            key=lambda p: (
                latest_dt_by_p.get(p, min_dt),
                1 if p == "DERIBIT_SURFACE" else 0,
                len(by_pillar[p]),
            ),
        )
    return list(by_pillar[active_pillar]), active_pillar, per_pillar_counts


def fit_online_temperature_and_pooling(
    ledger_state: dict[str, Any] | None,
    *,
    as_of_utc: datetime | str | None = None,
    strategy_pillar: str | None = None,
) -> dict[str, Any]:
    """零未来函数在线一维对数几率校准：按 strategy_pillar 严格隔离且无条件按 brier_available_utc 因果排序。"""
    brier_rows, active_pillar, per_pillar_counts = _extract_causal_pillar_rows(
        ledger_state,
        as_of_utc=as_of_utc,
        strategy_pillar=strategy_pillar,
    )

    sample = brier_rows[-60:]
    n = len(sample)
    if n < 12:
        return {
            "fitted": False,
            "strategy_pillar": active_pillar,
            "isolated_by_pillar": True,
            "per_pillar_counts": per_pillar_counts,
            "sample_count": n,
            "kappa": 0.70,
            "temperature": 1.07,
            "pool_weight": 0.75,
            "raw_brier": None,
            "calibrated_brier": None,
            "market_brier": None,
        }

    pairs: list[tuple[float, float, float]] = []
    for s in sample:
        raw_p = s.get("raw_model_prob_side")
        if raw_p is None:
            raw_p = s.get("calibrated_prob_side")
        mid_p = s.get("mid_market_prob_side")
        if mid_p is None:
            mid_p = s.get("entry_prob")
        pm = max(0.02, min(0.98, float(raw_p or 0.5)))
        pk = max(0.02, min(0.98, float(mid_p or 0.5)))
        won = s.get("expiry_outcome_won") if "expiry_outcome_won" in s else s.get("outcome_won")
        y = 1.0 if bool(won) else 0.0
        pairs.append((pm, pk, y))

    raw_b = sum((pm - y) ** 2 for pm, _, y in pairs) / n
    mkt_b = sum((pk - y) ** 2 for _, pk, y in pairs) / n

    best_obj = 1e9
    best_k = 0.75
    best_b = raw_b

    # 单参数可识别 1D 网格（L2 正则化 Log-Loss Proper Scoring Rule），根除 2D 共线冗余与二次压缩震荡
    for k_i in range(40, 96, 5):
        kv = k_i / 100.0
        ll_sum = 0.0
        b_sum = 0.0
        for pm, pk, y in pairs:
            pc = apply_online_bayesian_calibration(pm, pk, kappa=kv)
            ll_sum += _binary_log_loss(pc, y)
            b_sum += (pc - y) ** 2
        ll_avg = ll_sum / n
        b_avg = b_sum / n
        obj = ll_avg + 0.002 * ((kv - 0.75) ** 2)
        if obj < best_obj:
            best_obj = obj
            best_k = kv
            best_b = b_avg

    compat_pool = 0.75
    compat_temp = round(compat_pool / best_k, 2)
    return {
        "fitted": True,
        "strategy_pillar": active_pillar,
        "isolated_by_pillar": True,
        "per_pillar_counts": per_pillar_counts,
        "sample_count": n,
        "kappa": round(best_k, 2),
        "temperature": compat_temp,
        "pool_weight": compat_pool,
        "raw_brier": round(raw_b, 4),
        "calibrated_brier": round(best_b, 4),
        "market_brier": round(mkt_b, 4),
    }


def compute_online_brier_guard(
    ledger_state: dict[str, Any] | None,
    *,
    as_of_utc: datetime | str | None = None,
    strategy_pillar: str | None = None,
) -> dict[str, Any]:
    """根据已到期结算样本的 Brier 技能分（BSS）计算按支柱隔离的在线自适应风控参数与自动熔断门禁。"""
    brier_rows, active_pillar, per_pillar_counts = _extract_causal_pillar_rows(
        ledger_state,
        as_of_utc=as_of_utc,
        strategy_pillar=strategy_pillar,
    )
    n_total = len(brier_rows)
    online_cal = fit_online_temperature_and_pooling(
        ledger_state,
        as_of_utc=as_of_utc,
        strategy_pillar=active_pillar if active_pillar != "UNSPECIFIED" else strategy_pillar,
    )

    # 构造 5 档概率分桶（面向真实在线样本）
    buckets_acc: list[dict[str, float]] = [
        {"low": i * 0.2, "high": (i + 1) * 0.2, "n": 0.0, "sum_p": 0.0, "sum_y": 0.0}
        for i in range(5)
    ]
    by_symbol: dict[str, dict[str, float]] = {}

    for s in brier_rows:
        p_m = max(0.01, min(0.99, float(s.get("calibrated_prob_side") or 0.5)))
        exp_won = s.get("expiry_outcome_won") if "expiry_outcome_won" in s else s.get("outcome_won")
        y = 1.0 if bool(exp_won) else 0.0
        b_idx = min(4, max(0, int(p_m * 5.0)))
        buckets_acc[b_idx]["n"] += 1.0
        buckets_acc[b_idx]["sum_p"] += p_m
        buckets_acc[b_idx]["sum_y"] += y

        sym = str(s.get("underlying_symbol") or "MACRO").upper()
        st = by_symbol.setdefault(sym, {"n": 0.0, "wins": 0.0, "mb": 0.0, "mkb": 0.0, "pnl": 0.0})
        st["n"] += 1.0
        st["wins"] += y
        st["mb"] += float(s["model_brier"])
        st["mkb"] += float(s["market_brier"])
        st["pnl"] += float(s.get("pnl_usd") or 0.0)

    if n_total == 0:
        return {
            "status": "WARMUP",
            "status_label": "冷启动积累样本中 (<10笔)",
            "strategy_pillar": active_pillar,
            "isolated_by_pillar": True,
            "per_pillar_counts": per_pillar_counts,
            "circuit_breaker_tripped": False,
            "sample_count": 0,
            "recent_window": 0,
            "model_brier": None,
            "market_brier": None,
            "brier_skill_score": None,
            "kelly_scale_mult": 1.0,
            "edge_penalty_pct": 0.0,
            "online_kappa": online_cal["kappa"],
            "online_temp": online_cal["temperature"],
            "online_pool_weight": online_cal["pool_weight"],
            "calibrated_brier_est": None,
            "symbol_stats": [],
            "buckets": [],
        }

    recent = brier_rows[-25:]
    rec_mb = sum(float(s["model_brier"]) for s in recent) / len(recent)
    rec_mkb = sum(float(s["market_brier"]) for s in recent) / len(recent)
    bss = 1.0 - (rec_mb / max(rec_mkb, 1e-4))

    if n_total < 10:
        status = "WARMUP"
        label = f"样本校准积累中 ({n_total}/10 笔 · 当前 BSS {bss:+.3f})"
        kelly_mult = 1.0
        edge_pen = 0.0
    elif n_total >= 20 and bss <= -0.10:
        status = "CIRCUIT_BREAKER_HALT"
        label = f"模型严重劣化自动熔断停机 (n={n_total}, BSS {bss:+.3f} <= -0.10) · 强制 0.0× 凯利"
        kelly_mult = 0.0
        edge_pen = 99.0
    elif bss < -0.05:
        status = "DEFENSIVE_THROTTLE"
        label = f"模型落后市场基线 (BSS {bss:+.3f}) · 已自动缩仓 0.5× 并抬升门槛 +2.5%"
        kelly_mult = 0.50
        edge_pen = 2.5
    elif bss < 0.0:
        status = "CAUTION"
        label = f"轻度校准波动 (BSS {bss:+.3f}) · 已自动收紧凯利 0.75× 并抬升门槛 +1.0%"
        kelly_mult = 0.75
        edge_pen = 1.0
    else:
        status = "OUTPERFORMING"
        label = f"样本外领先市场基线 (BSS {bss:+.3f}) · 正常 1.0× 凯利运行"
        kelly_mult = 1.0
        edge_pen = 0.0

    sym_list = [
        {
            "symbol": sym,
            "count": int(v["n"]),
            "win_rate_pct": round((v["wins"] / v["n"]) * 100.0, 1),
            "model_brier": round(v["mb"] / v["n"], 4),
            "market_brier": round(v["mkb"] / v["n"], 4),
            "pnl_usd": round(v["pnl"], 2),
        }
        for sym, v in sorted(by_symbol.items(), key=lambda kv: -kv[1]["n"])
    ]
    buckets = [
        {
            "range": f"{int(b['low']*100)}–{int(b['high']*100)}%",
            "count": int(b["n"]),
            "pred_mean": round(b["sum_p"] / b["n"], 4) if b["n"] > 0 else None,
            "actual_rate": round(b["sum_y"] / b["n"], 4) if b["n"] > 0 else None,
        }
        for b in buckets_acc
    ]

    return {
        "status": status,
        "status_label": label,
        "strategy_pillar": active_pillar,
        "isolated_by_pillar": True,
        "per_pillar_counts": per_pillar_counts,
        "circuit_breaker_tripped": bool(kelly_mult == 0.0),
        "sample_count": n_total,
        "recent_window": len(recent),
        "model_brier": round(rec_mb, 4),
        "market_brier": round(rec_mkb, 4),
        "brier_skill_score": round(bss, 4),
        "kelly_scale_mult": kelly_mult,
        "edge_penalty_pct": edge_pen,
        "online_kappa": online_cal["kappa"],
        "online_temp": online_cal["temperature"],
        "online_pool_weight": online_cal["pool_weight"],
        "calibrated_brier_est": online_cal["calibrated_brier"],
        "symbol_stats": sym_list,
        "buckets": buckets,
    }


def _record_cluster_key(rec: dict[str, Any], idx: int) -> str:
    """提取配对 Brier 检验的事件簇 / 日期簇键，阻止同日高相关连单被误当作独立样本。"""
    for k in ("event_cluster", "event_id", "cluster_id"):
        val = str(rec.get(k) or "").strip()
        if val:
            return f"event:{val}"
    dt = _row_brier_available_dt(rec) or _parse_iso_dt(rec.get("end_date"))
    if dt is not None:
        return f"day:{dt.strftime('%Y-%m-%d')}"
    return f"row:{idx}"


def compute_paired_skill_significance(
    rows: list[dict[str, Any]],
    *,
    n_boot: int = 400,
    seed: int = 42,
    strategy_pillar: str | None = None,
    min_clusters: int = 5,
) -> dict[str, Any]:
    """按日/事件簇 Block Bootstrap 配对 Brier 显著性检验（并彻底修复 std_d < 1e-12 误赋 p=0.0 漏洞）。"""
    req_pillar = str(strategy_pillar or "").strip().upper()
    dir_rows: list[dict[str, Any]] = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        if r.get("model_brier") is None or r.get("market_brier") is None:
            continue
        pillar = infer_record_pillar(r)
        if req_pillar:
            if pillar != req_pillar:
                continue
        elif pillar not in DIRECTIONAL_PILLARS:
            continue
        dir_rows.append(r)

    n = len(dir_rows)
    if n == 0:
        return {
            "n": 0,
            "n_clusters": 0,
            "bootstrap_mode": "CLUSTER_BLOCK",
            "strategy_pillar": req_pillar or "ALL_DIRECTIONAL",
            "mean_diff": None,
            "ll_mean_diff": None,
            "ci95_low": None,
            "ci95_high": None,
            "p_value": 1.0,
            "significant_outperform": False,
            "degenerate_zero_variance": False,
            "required_n_est": 250,
            "model_brier_mean": None,
            "market_brier_mean": None,
        }

    diffs = [float(r["model_brier"]) - float(r["market_brier"]) for r in dir_rows]
    b_m = sum(float(r["model_brier"]) for r in dir_rows) / n
    b_mkt = sum(float(r["market_brier"]) for r in dir_rows) / n
    mean_d = sum(diffs) / n
    var_d = sum((d - mean_d) ** 2 for d in diffs) / max(1, n - 1) if n > 1 else 0.0
    std_d = math.sqrt(max(0.0, var_d))

    # 按日/事件簇聚簇
    cluster_map: dict[str, list[float]] = {}
    for idx, (rec, d_val) in enumerate(zip(dir_rows, diffs)):
        ck = _record_cluster_key(rec, idx)
        cluster_map.setdefault(ck, []).append(d_val)
    clusters = list(cluster_map.values())
    n_clusters = len(clusters)
    cluster_means = [sum(c) / len(c) for c in clusters]
    c_mean = sum(cluster_means) / max(1, n_clusters)
    c_var = sum((m - c_mean) ** 2 for m in cluster_means) / max(1, n_clusters - 1) if n_clusters > 1 else 0.0
    cluster_std = math.sqrt(max(0.0, c_var))

    ll_diffs: list[float] = []
    for r in dir_rows:
        exp_won = r.get("expiry_outcome_won") if "expiry_outcome_won" in r else r.get("outcome_won")
        if exp_won is None or r.get("calibrated_prob_side") is None:
            continue
        p_m = max(0.01, min(0.99, float(r["calibrated_prob_side"])))
        p_k = max(0.01, min(0.99, float(r.get("mid_market_prob_side") or r.get("entry_prob") or 0.5)))
        y = 1.0 if bool(exp_won) else 0.0
        ll_m = -(y * math.log(p_m) + (1.0 - y) * math.log(1.0 - p_m))
        ll_k = -(y * math.log(p_k) + (1.0 - y) * math.log(1.0 - p_k))
        ll_diffs.append(ll_m - ll_k)
    ll_mean_diff = round(sum(ll_diffs) / len(ll_diffs), 4) if ll_diffs else None

    min_c_req = max(2, int(min_clusters))
    degenerate_zero_var = bool(std_d < 1e-12 or cluster_std < 1e-12)
    if degenerate_zero_var or n_clusters < min_c_req:
        # Fail-Closed：零方差退化样本或独立日/事件簇不足时严禁误赋 p=0.0！
        ci_low = mean_d
        ci_high = max(mean_d, 0.0)
        p_val = 1.0
        significant = False
    else:
        rng = random.Random(seed)
        boots: list[float] = []
        iters = max(100, int(n_boot))
        for _ in range(iters):
            s_num = 0.0
            s_den = 0
            for _ in range(n_clusters):
                blk = clusters[rng.randrange(n_clusters)]
                s_num += sum(blk)
                s_den += len(blk)
            boots.append(s_num / max(1, s_den))
        boots.sort()
        lo_idx = max(0, min(iters - 1, int(0.025 * iters)))
        hi_idx = max(0, min(iters - 1, int(0.975 * iters)))
        ci_low = boots[lo_idx]
        ci_high = boots[hi_idx]
        p_val = sum(1 for x in boots if x >= 0.0) / float(iters)
        significant = bool(n >= 10 and n_clusters >= min_c_req and ci_high < 0.0 and p_val < 0.05)

    std_eff = max(std_d, cluster_std) if (n >= 5 and max(std_d, cluster_std) > 1e-6) else 0.18
    delta_eff = max(abs(mean_d), 0.005)
    required_n_est = int(max(30, min(50_000, math.ceil(6.18 * (std_eff ** 2) / (delta_eff ** 2)))))

    return {
        "n": n,
        "n_clusters": n_clusters,
        "bootstrap_mode": "CLUSTER_BLOCK",
        "strategy_pillar": req_pillar or "ALL_DIRECTIONAL",
        "mean_diff": round(mean_d, 4),
        "ll_mean_diff": ll_mean_diff,
        "ci95_low": round(ci_low, 4),
        "ci95_high": round(ci_high, 4),
        "p_value": round(p_val, 4),
        "significant_outperform": significant,
        "degenerate_zero_variance": degenerate_zero_var,
        "required_n_est": required_n_est,
        "model_brier_mean": round(b_m, 4),
        "market_brier_mean": round(b_mkt, 4),
    }


def fetch_binance_1m_history_extended(
    symbol: str,
    *,
    total_bars: int = 1200,
    timeout: float = 8.0,
    transport: TransportFn | None = None,
) -> list[dict[str, float]]:
    """分页向前回溯拉取币安真实 1m K 线（支持 1000–3500 根，供 200–600 场 5m Walk-Forward 回测）。"""
    sym = str(symbol or "BTCUSDT").strip().upper()
    target = max(120, min(3500, int(total_bars)))
    chunks: list[list[dict[str, float]]] = []
    seen_ms: set[int] = set()
    end_ms: int | None = None
    max_pages = max(1, min(4, (target + 999) // 1000))

    for _ in range(max_pages):
        need = min(1000, target - len(seen_ms))
        if need <= 0:
            break
        batch = fetch_binance_1m_klines(
            sym,
            limit=need,
            end_ms=end_ms,
            timeout=timeout,
            transport=transport,
        )
        if not batch:
            break
        fresh = [k for k in batch if int(k["open_ms"]) not in seen_ms]
        if not fresh:
            break
        for k in fresh:
            seen_ms.add(int(k["open_ms"]))
        chunks.append(fresh)
        oldest_ms = int(min(k["open_ms"] for k in fresh))
        end_ms = oldest_ms - 1
        if len(batch) < need:
            break

    merged: list[dict[str, float]] = []
    for ch in chunks:
        merged.extend(ch)
    merged.sort(key=lambda x: float(x["open_ms"]))
    return merged


def _expected_calibration_error(pairs: list[tuple[float, float]], n_bins: int = 10) -> tuple[float, list[dict[str, Any]]]:
    """计算 10 档可靠性校准曲线与加权期望校准误差（ECE，越接近 0 越准）。"""
    bins: list[list[tuple[float, float]]] = [[] for _ in range(n_bins)]
    for p, y in pairs:
        pc = max(0.0, min(0.999999, float(p)))
        idx = min(n_bins - 1, max(0, int(pc * n_bins)))
        bins[idx].append((pc, 1.0 if y >= 0.5 else 0.0))

    total = max(1, len(pairs))
    ece = 0.0
    curve: list[dict[str, Any]] = []
    for i, pts in enumerate(bins):
        lo = i / n_bins
        hi = (i + 1) / n_bins
        if pts:
            mp = sum(x[0] for x in pts) / len(pts)
            my = sum(x[1] for x in pts) / len(pts)
            ece += (len(pts) / total) * abs(mp - my)
            curve.append({
                "bin": f"{int(lo*100)}–{int(hi*100)}%",
                "center": round((lo + hi) / 2.0, 2),
                "count": len(pts),
                "pred_mean": round(mp, 4),
                "actual_rate": round(my, 4),
                "abs_error": round(abs(mp - my), 4),
            })
        else:
            curve.append({
                "bin": f"{int(lo*100)}–{int(hi*100)}%",
                "center": round((lo + hi) / 2.0, 2),
                "count": 0,
                "pred_mean": None,
                "actual_rate": None,
                "abs_error": None,
            })
    return round(ece, 4), curve


def run_crypto_5m_walkforward_backtest(
    *,
    symbol: str = "BTCUSDT",
    windows: int = 300,
    min_edge_pct: float = 5.0,
    slippage_bps: float = 120.0,
    kelly_fraction: float = 0.25,
    initial_capital_usd: float = 1000.0,
    klines: list[dict[str, float]] | None = None,
    transport: TransportFn | None = None,
    save_path: Path | None = PREDICTION_CALIBRATION_REPORT_PATH,
    now: datetime | None = None,
) -> dict[str, Any]:
    """严格零未来函数 5m Walk-Forward 回测：对比无偏 Parkinson-EWMA 重尾 3.1 vs 高斯 BSM vs 高速竞争做市商基准。"""
    from quant_system.research_os.overfit_metrics import compute_deflated_sharpe_ratio
    from quant_system.prediction.superforecaster import (
        binary_fractional_kelly,
        compute_polymarket_taker_fee_rate,
    )

    sym = str(symbol or "BTCUSDT").strip().upper()
    target_windows = max(40, min(650, int(windows)))
    edge_th = max(1.0, min(20.0, float(min_edge_pct)))
    slip_prob = max(0.0, min(0.08, float(slippage_bps) / 10_000.0))
    half_spread = max(0.006, slip_prob * 0.5)
    kelly_f = max(0.05, min(0.50, float(kelly_fraction)))
    init_cap = max(100.0, float(initial_capital_usd))

    bars = list(klines) if klines is not None else fetch_binance_1m_history_extended(
        sym,
        total_bars=target_windows * 5 + 80,
        transport=transport,
    )
    if len(bars) < 80:
        return {
            "ok": False,
            "error": f"可用 1m 历史 K 线不足（仅 {len(bars)} 根，至少需要 80 根才能构建 Walk-Forward 5m 窗口）",
            "symbol": sym,
        }

    # 构建 open_ms 索引，严格按 UTC 5 分钟整点切出完整 5 根 1m K 线场次
    win_records: list[tuple[int, list[dict[str, float]]]] = []
    for idx in range(36, len(bars) - 5):
        oms = int(round(float(bars[idx]["open_ms"])))
        if oms % 300_000 != 0:
            continue
        seg = bars[idx : idx + 5]
        # 确认 5 根 K 线时间连续（无缺口）
        if all(int(round(float(seg[j]["open_ms"]))) - oms == j * 60_000 for j in range(5)):
            win_records.append((idx, seg))

    if len(win_records) > target_windows:
        win_records = win_records[-target_windows:]
    if len(win_records) < 10:
        return {
            "ok": False,
            "error": f"连续完整 5m 窗口数不足（仅 {len(win_records)} 场）",
            "symbol": sym,
        }

    t_pairs: list[tuple[float, float]] = []
    g_pairs: list[tuple[float, float]] = []
    m_pairs: list[tuple[float, float]] = []
    t_briers: list[float] = []
    g_briers: list[float] = []
    m_briers: list[float] = []
    t_ll: list[float] = []
    g_ll: list[float] = []

    time_buckets: dict[int, dict[str, Any]] = {
        180: {"label": "剩 180s (2m后)", "n": 0, "t_b": 0.0, "g_b": 0.0, "m_b": 0.0, "t_hit": 0},
        120: {"label": "剩 120s (3m后)", "n": 0, "t_b": 0.0, "g_b": 0.0, "m_b": 0.0, "t_hit": 0},
        60: {"label": "剩 60s (4m后)", "n": 0, "t_b": 0.0, "g_b": 0.0, "m_b": 0.0, "t_hit": 0},
    }
    regime_counts: dict[str, int] = {"CALM": 0, "ELEVATED_VOL": 0, "JUMP_FAT_TAIL": 0}

    # 多门槛敏感度与主策略资金模拟（严格每场最多下单 1 次，按 1/4 凯利扣真实滑点）
    thresholds = sorted({3.0, 5.0, 8.0, round(edge_th, 1)})
    sim_trackers: dict[float, dict[str, Any]] = {
        th: {
            "equity": init_cap,
            "peak": init_cap,
            "max_dd_pct": 0.0,
            "trades": 0,
            "wins": 0,
            "pnls": [],
            "curve": [round(init_cap, 2)],
        }
        for th in thresholds
    }

    slice_specs = ((1, 180), (2, 120), (3, 60))
    n_win_total = len(win_records)
    split_idx_val = int(n_win_total * 0.50)
    split_idx_test = int(n_win_total * 0.75)
    split_acc: dict[str, dict[str, Any]] = {
        "train_50": {"t_b": [], "m_b": [], "pnls": [], "wins": 0, "trades": 0},
        "val_25": {"t_b": [], "m_b": [], "pnls": [], "wins": 0, "trades": 0},
        "test_25": {"t_b": [], "m_b": [], "pnls": [], "wins": 0, "trades": 0},
    }
    past_settled_cal: list[tuple[float, float, float]] = []

    for win_i, (bar_idx, seg) in enumerate(win_records):
        split_key = "train_50" if win_i < split_idx_val else ("val_25" if win_i < split_idx_test else "test_25")
        open_px = float(seg[0]["open"])
        close_px = float(seg[4]["close"])
        outcome_up = 1.0 if close_px >= open_px else 0.0

        # 严格零未来：每场开始前仅用已完成的前序 5m 窗口拟合一维 kappa
        online_kappa = 0.75
        if len(past_settled_cal) >= 20:
            recent_cal = past_settled_cal[-80:]
            best_obj = 1e9
            for k_i in range(40, 96, 5):
                kv = k_i / 100.0
                ll_s = sum(
                    _binary_log_loss(apply_online_bayesian_calibration(pr, pm, kappa=kv), ys)
                    for pr, pm, ys in recent_cal
                ) / len(recent_cal)
                obj_k = ll_s + 0.002 * ((kv - 0.75) ** 2)
                if obj_k < best_obj:
                    best_obj = obj_k
                    online_kappa = kv

        # 仅统计该窗口开盘之前的历史波动率体制计数
        pre_bars = bars[max(0, bar_idx - 45) : bar_idx]
        pre_vol = estimate_parkinson_ewma_vol(pre_bars)
        regime_counts[pre_vol["jump_regime"]] = regime_counts.get(pre_vol["jump_regime"], 0) + 1

        entered_th: set[float] = set()
        win_cal_records: list[tuple[float, float, float]] = []
        cal_120s_sample: tuple[float, float, float] | None = None

        for k_pos, sec_rem in slice_specs:
            # 严格已闭合 K 线（seg[k_pos] 在 300 - sec_rem 秒时已完整收盘）
            closed_so_far = bars[max(0, bar_idx - 45) : bar_idx + k_pos + 1]
            spot_now = float(seg[k_pos]["close"])
            prev_spot = float(seg[k_pos - 1]["close"]) if k_pos >= 1 else open_px
            ref3_idx = bar_idx + k_pos - 3
            ref3_px = float(bars[ref3_idx]["close"]) if ref3_idx >= 0 else open_px
            ret_3m = (spot_now / ref3_px - 1.0) if ref3_px > 0 else 0.0

            vol_info = estimate_parkinson_ewma_vol(closed_so_far)
            priced = compute_student_t_jump_up_probability(
                spot_price=spot_now,
                window_open_price=open_px,
                seconds_remaining=float(sec_rem),
                sigma_1m=float(vol_info["sigma_1m"]),
                nu_df=float(vol_info["nu_df"]),
                jump_regime=str(vol_info["jump_regime"]),
                ret_3m=ret_3m,
                window_started=True,
            )
            p_t_raw = float(priced["prob_up"])
            p_g = float(priced["bsm_gaussian_prob_up"])

            # 高速竞争性做市商基准（35m 收盘对数波动率 + ~5s 微延迟，零人为 0.5 掺水拉偏）
            mm_closes = [float(b["close"]) for b in closed_so_far[:-1]][-35:]
            mm_rets = [
                math.log(mm_closes[j] / mm_closes[j - 1])
                for j in range(1, len(mm_closes))
                if mm_closes[j - 1] > 0 and mm_closes[j] > 0
            ]
            sig_mm = max(0.0003, math.sqrt(sum(r * r for r in mm_rets) / max(1, len(mm_rets))))
            s_mm = 0.90 * spot_now + 0.10 * prev_spot
            z_mm = math.log(max(1e-9, s_mm) / max(1e-9, open_px)) / max(1e-6, (sig_mm / math.sqrt(60.0)) * math.sqrt(float(sec_rem + 5)))
            p_mkt = max(0.03, min(0.97, round(_norm_cdf(z_mm), 4)))
            if sec_rem == 120:
                cal_120s_sample = (p_t_raw, p_mkt, outcome_up)

            p_t = apply_online_bayesian_calibration(p_t_raw, p_mkt, kappa=online_kappa)

            t_pairs.append((p_t, outcome_up))
            g_pairs.append((p_g, outcome_up))
            m_pairs.append((p_mkt, outcome_up))

            bt = (p_t - outcome_up) ** 2
            bg = (p_g - outcome_up) ** 2
            bm = (p_mkt - outcome_up) ** 2
            t_briers.append(bt)
            g_briers.append(bg)
            m_briers.append(bm)
            split_acc[split_key]["t_b"].append(bt)
            split_acc[split_key]["m_b"].append(bm)
            t_ll.append(_binary_log_loss(p_t, outcome_up))
            g_ll.append(_binary_log_loss(p_g, outcome_up))

            tb = time_buckets[sec_rem]
            tb["n"] += 1
            tb["t_b"] += bt
            tb["g_b"] += bg
            tb["m_b"] += bm
            tb["t_hit"] += 1 if ((p_t >= 0.5 and outcome_up == 1.0) or (p_t < 0.5 and outcome_up == 0.0)) else 0

            # 扣真实半点差 + Polymarket 官方统一动态 Taker 手续费
            ask_up = min(0.95, p_mkt + half_spread)
            ask_dn = min(0.95, (1.0 - p_mkt) + half_spread)
            fee_up = compute_polymarket_taker_fee_rate(ask_up)
            fee_dn = compute_polymarket_taker_fee_rate(ask_dn)
            eff_up = min(0.97, ask_up + fee_up)
            eff_dn = min(0.97, ask_dn + fee_dn)
            cal_up = p_t
            cal_dn = 1.0 - cal_up
            edge_up_pct = (cal_up - eff_up) * 100.0
            edge_dn_pct = (cal_dn - eff_dn) * 100.0

            for th in thresholds:
                if th in entered_th:
                    continue
                side = ""
                eff_cost = 0.5
                cal_side = 0.5
                raw_side = 0.5
                mid_side = 0.5
                if edge_up_pct >= edge_dn_pct and edge_up_pct >= th and 0.62 <= ask_up <= 0.90:
                    side = "UP"
                    eff_cost = eff_up
                    cal_side = cal_up
                    raw_side = p_t_raw
                    mid_side = p_mkt
                elif edge_dn_pct > edge_up_pct and edge_dn_pct >= th and 0.62 <= ask_dn <= 0.90:
                    side = "DOWN"
                    eff_cost = eff_dn
                    cal_side = cal_dn
                    raw_side = 1.0 - p_t_raw
                    mid_side = 1.0 - p_mkt
                if not side:
                    continue
                tr = sim_trackers[th]
                kw = binary_fractional_kelly(calibrated_prob=cal_side, market_price=eff_cost, kelly_fraction=kelly_f)
                stake = min(50.0, tr["equity"] * kw)
                if stake < 2.0:
                    continue
                entered_th.add(th)
                won = (side == "UP" and outcome_up == 1.0) or (side == "DOWN" and outcome_up == 0.0)
                shares = stake / eff_cost
                pnl = (shares - stake) if won else (-stake)
                tr["equity"] = max(10.0, tr["equity"] + pnl)
                tr["peak"] = max(tr["peak"], tr["equity"])
                dd_pct = ((tr["peak"] - tr["equity"]) / max(tr["peak"], 1e-6)) * 100.0
                tr["max_dd_pct"] = max(tr["max_dd_pct"], dd_pct)
                tr["trades"] += 1
                tr["wins"] += 1 if won else 0
                tr["pnls"].append(pnl)
                tr["curve"].append(round(tr["equity"], 2))
                if abs(th - round(edge_th, 1)) < 1e-6:
                    split_acc[split_key]["trades"] += 1
                    split_acc[split_key]["wins"] += 1 if won else 0
                    split_acc[split_key]["pnls"].append(pnl)
                    win_cal_records.append((raw_side, mid_side, 1.0 if won else 0.0))

        # 严格在本 5m 窗口全部结束后才把结果送入滚动校准历史（零未来）
        if win_cal_records:
            past_settled_cal.extend(win_cal_records)
        elif cal_120s_sample is not None:
            # 即使未建仓，也按 120s 切片记录客观概率样本供在线 kappa 学习（避免被末尾 60s 切片覆盖）
            past_settled_cal.append(cal_120s_sample)

    n_eval = max(1, len(t_briers))
    brier_t = round(sum(t_briers) / n_eval, 4)
    brier_g = round(sum(g_briers) / n_eval, 4)
    brier_m = round(sum(m_briers) / n_eval, 4)
    bss_t = round(1.0 - (brier_t / max(brier_m, 1e-4)), 4)
    ll_t = round(sum(t_ll) / n_eval, 4)
    ll_g = round(sum(g_ll) / n_eval, 4)

    ece_t, rel_curve_t = _expected_calibration_error(t_pairs, n_bins=10)
    ece_g, rel_curve_g = _expected_calibration_error(g_pairs, n_bins=10)

    # 合并 Student-t 与高斯 BSM 的 10 档可靠性对比曲线
    reliability_bins: list[dict[str, Any]] = []
    for bt_item, bg_item in zip(rel_curve_t, rel_curve_g):
        reliability_bins.append({
            "bin": bt_item["bin"],
            "center": bt_item["center"],
            "count": bt_item["count"],
            "t_pred": bt_item["pred_mean"],
            "t_actual": bt_item["actual_rate"],
            "g_pred": bg_item["pred_mean"],
            "g_actual": bg_item["actual_rate"],
        })

    def _summarize_sim(tr: dict[str, Any]) -> dict[str, Any]:
        pnls = tr["pnls"]
        n_tr = len(pnls)
        ret_pct = ((tr["equity"] - init_cap) / init_cap) * 100.0
        win_rate = (tr["wins"] / n_tr * 100.0) if n_tr > 0 else 0.0
        sharpe = 0.0
        if n_tr >= 3:
            mu = sum(pnls) / n_tr
            var = sum((x - mu) ** 2 for x in pnls) / (n_tr - 1)
            sd = math.sqrt(max(var, 1e-9))
            sharpe = (mu / sd) * math.sqrt(min(n_tr, 100.0))
        # 将净值曲线等距抽样至最多 100 点便于轻量化 SVG 渲染
        raw_c = tr["curve"]
        if len(raw_c) > 100:
            step = (len(raw_c) - 1) / 99.0
            sampled = [raw_c[int(round(i * step))] for i in range(100)]
        else:
            sampled = list(raw_c)
        return {
            "trades": n_tr,
            "wins": tr["wins"],
            "win_rate_pct": round(win_rate, 1),
            "final_equity_usd": round(tr["equity"], 2),
            "total_return_pct": round(ret_pct, 2),
            "max_drawdown_pct": round(tr["max_dd_pct"], 2),
            "trade_sharpe": round(sharpe, 2),
            "equity_curve": sampled,
        }

    main_sim = _summarize_sim(sim_trackers[round(edge_th, 1)])
    threshold_grid = [
        {"edge_threshold_pct": th, **_summarize_sim(sim_trackers[th])}
        for th in thresholds
    ]
    time_bucket_rows = [
        {
            "seconds_remaining": sec_r,
            "label": v["label"],
            "samples": v["n"],
            "student_t_brier": round(v["t_b"] / max(1, v["n"]), 4),
            "gaussian_brier": round(v["g_b"] / max(1, v["n"]), 4),
            "market_brier": round(v["m_b"] / max(1, v["n"]), 4),
            "accuracy_pct": round((v["t_hit"] / max(1, v["n"])) * 100.0, 1),
        }
        for sec_r, v in sorted(time_buckets.items(), reverse=True)
    ]

    oos_splits = {}
    for sp_k, acc in split_acc.items():
        n_sp = max(1, len(acc["t_b"]))
        n_tr = int(acc["trades"])
        pnl_sum = round(sum(acc["pnls"]), 2)
        oos_splits[sp_k] = {
            "slices": len(acc["t_b"]),
            "model_brier": round(sum(acc["t_b"]) / n_sp, 4),
            "market_brier": round(sum(acc["m_b"]) / n_sp, 4),
            "trades": n_tr,
            "win_rate_pct": round((acc["wins"] / n_tr) * 100.0, 1) if n_tr > 0 else 0.0,
            "net_pnl_usd": pnl_sum,
            "return_pct": round((pnl_sum / init_cap) * 100.0, 2),
        }

    main_tr_state = sim_trackers[round(edge_th, 1)]
    main_pnls = list(main_tr_state["pnls"])
    n_main_tr = len(main_pnls)
    n_trials_cal = max(1, len(thresholds))
    if n_main_tr >= 3:
        # 严格与 _summarize_sim 中 trade_sharpe 的 sqrt(ann_factor) 缩放口径一致，彻底消除默认 252 还原错配
        ann_factor = float(min(n_main_tr, 100))
        mu_p = sum(main_pnls) / n_main_tr
        var_p = sum((x - mu_p) ** 2 for x in main_pnls) / (n_main_tr - 1)
        sd_p = math.sqrt(max(var_p, 1e-9))
        sr_ann_exact = (mu_p / sd_p) * math.sqrt(ann_factor)
        pnl_skew = 0.0
        pnl_kurt = 3.0
        if n_main_tr >= 8:
            pop_var = sum((x - mu_p) ** 2 for x in main_pnls) / n_main_tr
            if pop_var > 1e-18:
                pop_sd = math.sqrt(pop_var)
                sk_p = sum(((x - mu_p) / pop_sd) ** 3 for x in main_pnls) / n_main_tr
                ku_p = sum(((x - mu_p) / pop_sd) ** 4 for x in main_pnls) / n_main_tr
                if math.isfinite(sk_p):
                    pnl_skew = sk_p
                if math.isfinite(ku_p) and ku_p >= 1.0:
                    pnl_kurt = ku_p
        dsr_report = compute_deflated_sharpe_ratio(
            observed_sharpe=sr_ann_exact,
            n_obs=n_main_tr,
            n_trials=n_trials_cal,
            skewness=pnl_skew,
            kurtosis=pnl_kurt,
            periods_per_year=ann_factor,
            is_annualized=True,
        )
    else:
        dsr_report = {
            "dsr_prob": 0.0,
            "dsr_pct": 0.0,
            "z_score": 0.0,
            "observed_sharpe": 0.0,
            "observed_per_obs_sharpe": 0.0,
            "expected_max_null_sharpe": 0.0,
            "periods_per_year": float(max(1, n_main_tr)),
            "n_trials": n_trials_cal,
            "trials_sharpe_std": 0.45,
            "n_obs": n_main_tr,
            "skewness": 0.0,
            "kurtosis": 3.0,
            "verdict": "UNRELIABLE_OVERFIT",
        }

    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    report = {
        "ok": True,
        "generated_utc": ref_now.isoformat(timespec="seconds"),
        "symbol": sym,
        "windows_evaluated": len(win_records),
        "slices_evaluated": n_eval,
        "min_edge_pct": edge_th,
        "slippage_bps": float(slippage_bps),
        "kelly_fraction": kelly_f,
        "initial_capital_usd": init_cap,
        "metrics": {
            "student_t_brier": brier_t,
            "gaussian_bsm_brier": brier_g,
            "market_baseline_brier": brier_m,
            "brier_skill_score": bss_t,
            "student_t_log_loss": ll_t,
            "gaussian_bsm_log_loss": ll_g,
            "student_t_ece": ece_t,
            "gaussian_bsm_ece": ece_g,
            "log_loss_improvement": round(ll_g - ll_t, 4),
            "brier_improvement_vs_bsm": round(brier_g - brier_t, 4),
            "win_rate_pct": main_sim["win_rate_pct"],
        },
        "oos_splits": oos_splits,
        "deflated_sharpe_ratio": dsr_report,
        "regime_counts": regime_counts,
        "simulation": main_sim,
        "threshold_grid": threshold_grid,
        "time_buckets": time_bucket_rows,
        "reliability_bins": reliability_bins,
    }
    if save_path is not None:
        atomic_write_json(save_path, report)
    return report


def load_prediction_calibration_report(path: Path | None = None) -> dict[str, Any] | None:
    target = Path(path or PREDICTION_CALIBRATION_REPORT_PATH)
    if not target.is_file():
        return None
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and raw.get("ok"):
            return raw
    except Exception:  # noqa: BLE001
        pass
    return None
