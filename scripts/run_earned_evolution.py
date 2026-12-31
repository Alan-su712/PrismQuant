"""先冻结单代结果，之后才能执行跨代对照。复核不覆盖原始结果。"""
import argparse
import hashlib
import json
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo

import duckdb
import numpy as np

from quant_system.research_os.earned_evolution import (
    LIBRARY, Memory, Window, audit, discover, lag_curve, verify_library,
)
from quant_system.research_os.nested_validation import GAP, metrics
from scripts.run_factor_ablation import ROOT, load_panel, paired_ci
from scripts.run_generation_value import KEYS, RECIPE, REGISTRY

PLAN = ROOT / "research/earned_evolution_20261222.md"
FIRST = PLAN.with_name("earned_single_20261222.json")
SECOND = PLAN.with_name("earned_memory_20261222.json")
SOURCE = ROOT / "data_clean/pre2025/cboe_vol.parquet"
GROUPS = {"single": ("rank", "single", "curve"), "memory": ("veto", "earned")}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def inputs():
    prefix = PLAN.read_text("utf8").split("## 运行记录")[0]
    if sha(prefix.encode()) != "51bd9f55fbf517be51e703c81e8e596de761c8ceed3b92a22cbf8f31bf6797cf":
        raise ValueError("登记指纹不符")
    panel, ts = load_panel()
    digest = sha(json.dumps(panel, sort_keys=True).encode())
    if digest != json.loads(REGISTRY.with_suffix(".json").read_text("utf8"))["panel_sha256"]:
        raise ValueError("基金行情变化")
    curve_hash = sha(SOURCE.read_bytes())
    if curve_hash not in prefix:
        raise ValueError("波动率源变化")
    with duckdb.connect() as db:
        rows = db.execute("SELECT date,vix,vix3m FROM read_parquet(?) "
                          "WHERE date BETWEEN '2011-01-01' AND '2024-12-31' ORDER BY date",
                          [str(SOURCE)]).fetchall()
    zone = ZoneInfo("America/New_York")
    days = [datetime.fromtimestamp(int(t), zone).date() for t in ts]
    curve = lag_curve(days, rows)
    valid = {d for d, a, b in rows if a and b and 0 < min(a, b) and np.isfinite([a, b]).all()}
    evidence = dict(plan_sha256=sha(prefix.encode()), panel_sha256=digest, curve_sha256=curve_hash,
                    curve_known=sum(d in valid for d in days[:-1]), days=len(days), formulas=LIBRARY)
    return panel, ts, curve, evidence


def digest_path(run):
    return sha(b"".join(run[k].astype("<f8").tobytes() for k in KEYS))


def execute(window, year, choices, audits):
    paths = {"base": window.base}
    if "single" in choices:
        sham = np.random.default_rng(20261222+year).standard_normal(window.close.shape)
        paths["random"] = window.replay(sham)
    for mode, key in choices.items():
        raw = window.replay(window.signal(key, mode == "curve"))
        paths[mode] = raw
        paths["gated_"+mode] = raw if audits[mode]["passed"] else window.base
    return paths


def fold(year, panel, ts, curve, stage, frozen, verify):
    years = ts.astype("datetime64[s]").astype("datetime64[Y]").astype(int)+1970
    first, end = np.searchsorted(years, [year, year+2])
    axis, term = (x[first-756-GAP:end] for x in (ts, curve))
    books = {mode: Memory(mode) for mode in GROUPS[stage]}
    rounds = []
    for fit in (192, 295, 398, 501):
        stop = fit + GAP + 91
        w = Window(panel, axis[:stop], fit, term[:stop], RECIPE)
        if fit == 192:
            verify_library(w)
        rounds.append({mode: discover(w, book) for mode, book in books.items()})
    review = Window(panel, axis[:756], 604, term[:756], RECIPE)
    choices = {m: rounds[-1][m]["choice"] for m in books}
    audits = {m: audit(review, rounds[-1][m], m) for m in books}
    if frozen:
        # 仅凭冻结候选还原配对基准，禁止重新选参或向记忆传入外测值。
        choices["single"] = frozen["choices"]["single"]
        audits["single"] = frozen["audits"]["single"]
    window = Window(panel, axis, 756, term, RECIPE)
    paths = execute(window, year, choices, audits)
    stamps = {k: digest_path(v) for k, v in paths.items()}
    if frozen and any(stamps[k] != frozen["hashes"][k] for k in ("base", "single", "gated_single")):
        raise ValueError("第一阶段执行指纹改变")
    if verify:
        # 从上一日收盘后的仓位独立重建每日增量，不使用回放器返回的毛收益。
        base = paths["base"]
        for name in books:
            run = paths[name]
            delta = run["weights"] - base["weights"]
            held = np.vstack((np.zeros_like(delta[:1]), delta[:-1]))
            fees = np.abs(delta-held).sum(axis=1)*0.0005
            slip = run["slippage"] - base["slippage"]
            gross = (held * window.ret[window.start:]).sum(axis=1)
            if not np.allclose(run["returns"]-base["returns"], gross-fees-slip, rtol=0, atol=1e-12):
                raise ValueError("增量现金流无法对账")
            if stamps["gated_"+name] != stamps[name if audits[name]["passed"] else "base"]:
                raise ValueError("审核后执行路径不符")
            print(year, name, gross.sum(), fees.sum(), slip.sum(), flush=True)
        cut = (end-first)//2
        t0 = int(ts[first+cut])
        shocked = {s: [b if b["t"] < t0 else
                       dict(b, **{k: b[k]*(0.1 if i % 2 else 9) for k in ("o","h","l","c","v","qv")})
                       for i, b in enumerate(bars)] for s, bars in panel.items()}
        changed = term.copy()
        changed[axis >= t0] = -1
        alternate = Window(shocked, axis, 756, changed, RECIPE)
        rerun = execute(alternate, year, choices, audits)
        for name, run in paths.items():
            for k in KEYS:
                if not np.array_equal(run[k][:cut], rerun[name][k][:cut]):
                    raise ValueError(f"{year} {name} {k} 出现历史重写")
        if np.array_equal(paths["base"]["returns"][cut:], rerun["base"]["returns"][cut:]):
            raise ValueError("未来扰动未生效")
    if not frozen:
        prices = np.array([[b["c"] for b in bars[first:end]] for bars in panel.values()])
        price = prices/prices[:, :1]
        for name, eq in (("equal", price.mean(axis=0)), ("SPY", price[0])):
            paths[name] = {"returns": np.r_[0., eq[1:]/eq[:-1]-1]}
    info = dict(year=year, first=int(ts[first]), last=int(ts[end-1]), n=int(end-first),
                audit_start=int(axis[616]), audit_end=int(axis[755]), rounds=rounds,
                choices=choices, audits=audits, hashes=stamps,
                metrics={k: metrics(v["returns"], 252) for k, v in paths.items()})
    print(year, choices, flush=True)
    return info, paths


def summarize(stage, folds, paths):
    totals = {}
    for k in paths[0]:
        ret = np.concatenate([p[k]["returns"] for p in paths])
        totals[k] = metrics(ret, 252)
        if "weights" in paths[0][k]:
            slip = np.concatenate([p[k]["slippage"] for p in paths])
            totals[k].update(stress=metrics(ret-slip, 252)["return_pct"],
                             turnover=sum(p[k]["turnover"].sum() for p in paths),
                             exposure=100*np.mean(np.concatenate([p[k]["weights"].sum(axis=1) for p in paths])))
    primary = ([("single", "base"), ("single", "random"), ("curve", "single")] if stage == "single"
               else [("earned", "single"), ("earned", "veto")])
    pairs = {}
    for a, b in primary + [(k, "base") for k in totals if k not in ("base", "SPY", "equal")]:
        key = a+"-"+b
        if key in pairs:
            continue
        diffs = [p[a]["returns"] - p[b]["returns"] for p in paths]
        ci = paired_ci(diffs, (0.005, 0.025, 0.975, 0.995))
        wins = sum(f["metrics"][a]["return_pct"] > f["metrics"][b]["return_pct"] for f in folds)
        changed = [int(np.any(abs(p[a]["weights"]-p[b]["weights"]) > 1e-10, axis=1).sum()) for p in paths]
        x, y = totals[a], totals[b]
        passed = (wins >= 4 and sum(changed) > 0 and ci[0] > 0 and x["sharpe"] > y["sharpe"]
                  and x["drawdown_pct"] <= y["drawdown_pct"]+1 and x["return_pct"] > y["return_pct"]
                  and x["stress"] > y["stress"])
        pairs[key] = dict(wins=wins, changed=changed, ci99=[ci[0], ci[3]], ci95=ci[1:3],
                          delta=float(np.mean(np.concatenate(diffs))*25200), passed=bool(passed))
    trials = sum(len(a["scores"]) for f in folds for step in f["rounds"] for a in step.values())
    if trials != len(GROUPS[stage])*260:
        raise ValueError("实际计算预算不符")
    return dict(totals=totals, pairs=pairs, trials=trials, audits=len(GROUPS[stage])*5,
                passed=all(pairs[a+"-"+b]["passed"] for a, b in primary[:2]), folds=folds)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=GROUPS)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    panel, ts, curve, evidence = inputs()
    previous = {}
    output = FIRST
    if args.stage == "memory":
        output = SECOND
        frozen = json.loads(FIRST.read_text("utf8"))
        if frozen["inputs"] != evidence:
            raise ValueError("阶段间输入改变")
        previous = {x["year"]: x for x in frozen["folds"]}
        if sorted(previous) != list(range(2015, 2025, 2)):
            raise ValueError("单代对照未完成")
    with ProcessPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(fold, year, panel, ts, curve, args.stage, previous.get(year), args.verify)
                   for year in range(2015, 2025, 2)]
        folds, paths = zip(*(f.result() for f in futures))
    result = summarize(args.stage, folds, paths)
    result["inputs"] = evidence
    if previous:
        result["first_sha256"] = sha(FIRST.read_text("utf8").encode())
    raw = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False, default=lambda x: x.item())+"\n"
    if args.verify or output.exists():
        if raw != output.read_text("utf8"):
            raise ValueError("结果不一致，拒绝覆盖")
        print("复核一致")
    else:
        with output.open("x", encoding="utf8", newline="\n") as out:
            out.write(raw)
    print(args.stage, result["trials"], result["passed"])


if __name__ == "__main__":
    main()
