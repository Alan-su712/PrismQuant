"""仅在登记过的开发集上配对重放跨代实验。复核模式不覆盖结果。"""
import hashlib
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from quant_system.research_os.ai_central_dispatcher import _CTA_RECIPES
from quant_system.research_os.asymmetric_scheduler import AsymmetricFactorScheduler
from quant_system.research_os.nested_validation import (
    GAP, _play, _slice, audit_incremental_value, discover_prefix, metrics,
)
from scripts.run_factor_ablation import ROOT, SYMBOLS, load_panel, paired_ci

REGISTRY = ROOT / "research/generation_value_20261222.md"
RECIPE = next(r for r in _CTA_RECIPES if r["id"] == "recency_elite_v1")
KEYS = ("returns", "weights", "turnover", "slippage")


def discover(train, axis, directory):
    carry = AsymmetricFactorScheduler(directory / "carry.json")
    rounds = []
    for generation, end in enumerate((252, 378, 504, 604), 1):
        def step(scheduler, budget, expected, end=end):
            data, regime, scale = discover_prefix(train, axis, end, "tradfi", "1d", scheduler, budget)
            trials = data["round_trials_evaluated"]
            if data["generation"] != expected or not 0 <= trials <= budget or int(trials) != trials:
                raise ValueError("实际代数或计费与登记不符")
            return dict(generation=expected, trials=int(trials), regime=regime, scale=scale,
                        factors=data["elite_factors"], blend=data["dynamic_telemetry"]["recommended_elite_blend"])

        cold = step(AsymmetricFactorScheduler(directory / f"cold{end}.json"), 15, 1)
        warm = step(carry, cold["trials"], generation)
        matched = cold
        if warm["trials"] != cold["trials"]:
            matched = step(AsymmetricFactorScheduler(directory / f"matched{end}.json"), warm["trials"], 1)
        if matched["trials"] != warm["trials"] or len({a["regime"] for a in (cold, warm, matched)}) != 1:
            raise ValueError("等实耗组无法匹配或状态不同")
        if generation == 1 and cold != warm:
            raise ValueError("起点不一致")
        rounds.append(dict(end=end, last=int(axis[end-1]), cold=cold, warm=warm, matched=matched,
                           extra_trials=0 if matched is cold else matched["trials"]))
    return rounds


def run_year(year, panel, ts, verify):
    dates = ts.astype("datetime64[s]").astype("datetime64[Y]").astype(int) + 1970
    first, end = np.searchsorted(dates, [year, year+2])
    axis = ts[first-756-GAP:end]
    train = _slice(panel, axis[0], axis[755])
    with TemporaryDirectory() as tmp:
        rounds = discover(train, axis[:604], Path(tmp))
    final = rounds[-1]
    scale = final["cold"]["scale"]

    def replay(fs, w):
        return _play(train, RECIPE, fs, w, scale, "tradfi", "1d", 604, axis[:756])

    audits = {}
    plans = {"base": ([], 0.0)}
    for name in ("cold", "warm", "matched"):
        args = final[name]["factors"], final[name]["blend"]
        plans[name] = args
        if name != "matched":
            a = audit_incremental_value(*args, replay, 252)
            if a["trials"] > 3*len(args[0]) + 2:
                raise ValueError("审核回放超出登记上界")
            audits[name] = a
            plans["filtered_"+name] = a["kept"], a["blend"]
    outer = _slice(panel, axis[0], axis[-1])
    runs = {}
    for name, (fs, w) in plans.items():
        r = _play(outer, RECIPE, fs, w, scale, "tradfi", "1d", 756, axis)
        if not fs and name != "base" and any(not np.array_equal(r[k], runs["base"][k]) for k in KEYS):
            raise ValueError("回退基线不一致")
        if verify:
            cut = 756 + GAP + (end-first)//2
            prefix = _slice(outer, axis[0], axis[cut-1])
            early = _play(prefix, RECIPE, fs, w, scale, "tradfi", "1d", 756, axis[:cut])
            # 提前结束会触发最后一天强平，末日以外必须完全相同。
            for k in KEYS:
                if not np.array_equal(early[k][:-1], r[k][:len(early[k])-1]):
                    raise ValueError(f"{year} {name} {k} 截断后历史改变")
        runs[name] = r
    prices = np.array([[b["c"] for b in bars[first:end]] for bars in panel.values()])
    rebased = prices / prices[:, :1]
    for name, eq in (("equal", rebased.mean(axis=0)), ("SPY", rebased[0])):
        runs[name] = {"returns": np.r_[0., eq[1:]/eq[:-1] - 1]}
    paths = {k: hashlib.sha256(b"".join(v[key].astype("<f8").tobytes()
             for key in KEYS if key in v)).hexdigest() for k, v in runs.items()}
    info = dict(year=year, train_first=axis[0], audit_first=axis[604+GAP], audit_last=axis[755],
                test_first=axis[756+GAP], test_last=axis[-1], n_test=end-first, rounds=rounds,
                audits=audits, metrics={k: metrics(v["returns"], 252) for k, v in runs.items()},
                injected={k: v["injected"] for k, v in runs.items() if "injected" in v}, paths_sha256=paths)
    print(year, [(x["cold"]["trials"], x["warm"]["trials"]) for x in rounds], flush=True)
    return info, runs


def summarize(folds, samples):
    totals, pairs = {}, {}
    for name in samples[0]:
        ret = np.concatenate([f[name]["returns"] for f in samples])
        totals[name] = metrics(ret, 252)
        if "slippage" in samples[0][name]:
            slip = np.concatenate([f[name]["slippage"] for f in samples])
            totals[name].update(stress_return_pct=metrics(ret-slip, 252)["return_pct"],
                                turnover=sum(f[name]["turnover"].sum() for f in samples))
    for a, b in (("warm", "cold"), ("warm", "matched"), ("warm", "base"), ("cold", "base"),
                 ("filtered_warm", "filtered_cold"), ("filtered_warm", "warm"), ("filtered_cold", "cold"),
                 ("filtered_warm", "base"), ("filtered_cold", "base")):
        diff = [f[a]["returns"] - f[b]["returns"] for f in samples]
        changed = [int(np.any(np.abs(f[a]["weights"] - f[b]["weights"]) > 1e-10, axis=1).sum())
                   for f in samples]
        wins = sum(f["metrics"][a]["return_pct"] > f["metrics"][b]["return_pct"] for f in folds)
        ci = paired_ci(diff)
        x, y = totals[a], totals[b]
        passed = (sum(changed) > 0 and wins >= 4 and ci[0] > 0 and x["sharpe"] > y["sharpe"]
                  and x["drawdown_pct"] <= y["drawdown_pct"]+2 and x["stress_return_pct"] > y["stress_return_pct"])
        pairs[a+"-"+b] = dict(changed_days=changed, wins=wins, ci95_pct=ci, passed=bool(passed),
                               annual_mean_delta_pct=float(np.mean(np.concatenate(diff))*25200))
    accepted = pairs["warm-cold"]["passed"] and totals["warm"]["return_pct"] > totals["matched"]["return_pct"]
    counts = {k: sum(r[k]["trials"] for f in folds for r in f["rounds"]) for k in ("cold", "warm", "matched")}
    counts["matched_extra"] = sum(r["extra_trials"] for f in folds for r in f["rounds"])
    counts["audit"] = sum(a["trials"] for f in folds for a in f["audits"].values())
    return dict(totals=totals, pairs=pairs, accepted=accepted, trials=counts,
                useful=accepted and pairs["warm-base"]["passed"])


def main():
    panel, ts = load_panel()
    digest = hashlib.sha256(json.dumps(panel, sort_keys=True).encode()).hexdigest()
    # 恢复登记时的原始行尾，避免检出仓库时自动转换换行导致误报。
    prefix = REGISTRY.read_text("utf8").split("## 运行记录")[0]
    registry = hashlib.sha256((prefix.removesuffix("\n") + "\r\n").encode()).hexdigest()
    if registry != "fa10a2a2babd331eab052be66fc422bf25649f76e7acf147c2519f716afa4aa1":
        raise ValueError("预登记发生变化")
    if digest != json.loads((ROOT/"research/alpha_ablation_20261222.json").read_text("utf8"))["panel_sha256"]:
        raise ValueError("输入指纹变化")
    verify = "--verify" in sys.argv
    path = REGISTRY.with_suffix(".json")
    with ProcessPoolExecutor(max_workers=3) as pool:
        tasks = [pool.submit(run_year, y, panel, ts, verify) for y in range(2015, 2025, 2)]
        folds, samples = zip(*(t.result() for t in tasks))
    report = summarize(folds, samples)
    report.update(folds=folds, symbols=SYMBOLS, n_test=sum(f["n_test"] for f in folds),
                  panel_sha256=digest, registry_sha256=registry)
    raw = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False, default=lambda v: v.item()) + "\n"
    if verify or path.exists():
        if raw != path.read_text("utf8"):
            raise ValueError("与原始实验不一致")
        print("逐项复核一致")
    else:
        path.write_text(raw, encoding="utf8")


if __name__ == "__main__":
    main()
