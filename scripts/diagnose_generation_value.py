"""重放已登记的训练过程，按原始持仓归因。只读开发行情，不向调度器写回结果。"""
import hashlib
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from quant_system.research_os.asymmetric_scheduler import AsymmetricFactorScheduler
from quant_system.research_os.factor_lab import compile_and_eval_panel_factor
from quant_system.research_os.nested_validation import _play, _slice, discover_prefix
from quant_system.research_os.panel_alpha_algebra import (
    _cs_spearman_row, build_aligned_feature_panel, verify_formula_prefix_invariance,
)
from scripts.run_generation_value import KEYS, RECIPE, REGISTRY, load_panel


def trace_round(data):
    rows = data["factors"]
    skipped = [x for x in rows if x.get("skipped_saved_compute")]
    return dict(trials=int(data["round_trials_evaluated"]),
                blocked=[x["id"] for x in skipped if x.get("graveyard_blocked")],
                paused=[x["id"] for x in skipped if not x.get("graveyard_blocked")],
                buried_total=len(data["graveyard_hashes"]),
                repaired=len(data["autopsy_repaired"]), incubated=len(data["newly_incubated"]),
                elite={x["id"]: dict(origin=x["origin"], direction=x["direction"],
                                     ic=x["is_rank_ic"], t=x["neff_t_stat"])
                       for x in rows if x["tier"] == "elite"})


def timing(bundle, factor):
    check = verify_formula_prefix_invariance(factor["formula"], bundle, check_points=(251, 377, 503))
    if not check["passed"]:
        raise ValueError("改动未来特征影响了历史信号")
    close = bundle.fields["close"]
    raw = compile_and_eval_panel_factor(factor["formula"], bundle)
    valid = np.isfinite(raw) & bundle.tradable_mask
    safe = np.where(valid, raw, 0.0)
    count = valid.cumsum(axis=0)
    mean = safe.cumsum(axis=0) / np.maximum(count, 1)
    var = (safe * safe).cumsum(axis=0) / np.maximum(count, 1) - mean * mean
    z = np.clip((safe - mean) / np.sqrt(np.maximum(var, 1e-8)), -3, 3)
    # 同一批日期与标的比较，首次观测或缺失值不参与相关性计算。
    mask = valid & (count >= 2)
    idx = np.arange(len(close) - 12)
    series = {}
    for name, values, start, end in (("raw04", raw, 0, 4), ("raw02", raw, 0, 2),
                                     ("raw24", raw, 2, 4), ("raw212", raw, 2, 12),
                                     ("scaled212", z, 2, 12)):
        y = close[idx + end] / close[idx + start] - 1.0
        x = np.where(mask[idx], values[idx] * factor["sign"], np.nan)
        series[name] = np.array([_cs_spearman_row(a, b) for a, b in zip(x, y)])
    common = np.isfinite(list(series.values())).all(axis=0)
    return dict(n=int(common.sum()), prefix_passed=True,
                **{k: float(v[common].mean()) for k, v in series.items()})


def attribution(fold, axis, panel):
    final = fold["rounds"][-1]
    prices = np.array([[b["c"] for b in rows] for rows in panel.values()]).T
    changes = np.diff(prices, axis=0) / prices[:-1]
    out = {}
    for arm in ("base", "cold", "warm", "matched"):
        x = final.get(arm, {"factors": [], "blend": 0.0})
        r = _play(panel, RECIPE, x["factors"], x["blend"], final["cold"]["scale"],
                  "tradfi", "1d", 756, axis)
        digest = hashlib.sha256(b"".join(r[k].astype("<f8").tobytes() for k in KEYS)).hexdigest()
        if digest != fold["paths_sha256"][arm]:
            raise ValueError("执行路径改变")
        n = len(r["returns"])
        held = np.vstack([np.zeros_like(r["weights"][0]), r["weights"][:-1]])
        ret = changes[-n:]
        gross = (held * ret).sum(axis=1)
        pool = ret.mean(axis=1)
        exposure = held.sum(axis=1) * pool
        allocation = (held * (ret - pool[:, None])).sum(axis=1)
        if not np.allclose(gross, exposure + allocation, atol=1e-12, rtol=0):
            raise ValueError("仓位和配置两项未能还原毛收益")
        fees = gross - r["returns"] - r["slippage"]
        if fees.min() < -1e-12 or (fees - r["turnover"] * 0.0005).max() > 1e-12:
            raise ValueError("交易成本或持仓时点不匹配")
        out[arm] = dict(gross_sum=float(gross.sum()), fees_sum=float(fees.sum()),
                        slip_sum=float(r["slippage"].sum()), net_sum=float(r["returns"].sum()),
                        exposure_sum=float(np.abs(held).sum()), pool_sum=float(exposure.sum()),
                        allocation_sum=float(allocation.sum()))
    return out


def diagnose(fold, panel, ts):
    axis = ts[(ts >= fold["train_first"]) & (ts <= fold["test_last"])]
    train = _slice(panel, axis[0], axis[603])
    steps = []
    with TemporaryDirectory() as tmp:
        warm = AsymmetricFactorScheduler(Path(tmp) / "carry.json")
        for prev in fold["rounds"]:
            end = prev["end"]
            cold = AsymmetricFactorScheduler(Path(tmp) / f"cold{end}.json")
            step = {}
            for arm, scheduler in (("cold", cold), ("warm", warm)):
                budget = 15 if arm == "cold" else step["cold"]["trials"]
                data, regime, scale = discover_prefix(train, axis[:604], end, "tradfi", "1d", scheduler, budget)
                actual = dict(generation=data["generation"], trials=data["round_trials_evaluated"],
                              factors=data["elite_factors"], regime=regime, scale=scale,
                              blend=data["dynamic_telemetry"]["recommended_elite_blend"])
                if actual != prev[arm] or axis[end-1] != prev["last"]:
                    raise ValueError("训练结果不符")
                step[arm] = trace_round(data)
            steps.append(step)
    bundle = build_aligned_feature_panel(train, market="tradfi", interval="1d")
    signals = {arm: {f["id"]: timing(bundle, f) for f in fold["rounds"][-1][arm]["factors"]}
               for arm in ("cold", "warm")}
    paths = attribution(fold, axis, _slice(panel, axis[0], axis[-1]))
    print(fold["year"], flush=True)
    return dict(year=fold["year"], n=fold["n_test"], steps=steps, signals=signals, paths=paths)


def main():
    panel, ts = load_panel()
    source = json.loads(REGISTRY.with_suffix(".json").read_text("utf8"))
    if hashlib.sha256(json.dumps(panel, sort_keys=True).encode()).hexdigest() != source["panel_sha256"]:
        raise ValueError("行情指纹改变")
    with ProcessPoolExecutor(max_workers=3) as pool:
        tasks = [pool.submit(diagnose, f, panel, ts) for f in source["folds"]]
        folds = [task.result() for task in tasks]
    report = dict(panel_sha256=source["panel_sha256"], folds=folds)
    output = REGISTRY.with_name("generation_diagnosis_20261222.json")
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
