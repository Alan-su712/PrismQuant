"""复现 2026-12-22 预登记的开发集消融；只读本地历史，不打开封存目录。"""
import hashlib
import json
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb
import numpy as np

from quant_system.research_os.ai_central_dispatcher import _CTA_RECIPES, _recipe_allowed_for_market
from quant_system.research_os.nested_validation import GAP, metrics, run_fold

ROOT = Path(__file__).resolve().parents[1]
SYMBOLS = "SPY QQQ DIA IWM XLK XLE XLY XLU XLI XLP XLV XLF XLB GLD TLT".split()
REGISTRY = ROOT / "research/alpha_ablation_20261222.md"


def load_panel():
    panel = {s: [] for s in SYMBOLS}
    zone = ZoneInfo("America/New_York")
    with duckdb.connect() as db:
        rows = db.execute("""
            SELECT ticker, date, open, high, low, close, volume, adj_close
            FROM read_parquet(?) WHERE ticker IN (SELECT unnest(?))
            AND date BETWEEN '2011-01-01' AND '2024-12-31' ORDER BY ticker, date
        """, [str(ROOT / "data_clean/pre2025/prices.parquet"), SYMBOLS]).fetchall()
    last = {}
    for sym, date, o, h, low, close, volume, adj in rows:
        if not all(np.isfinite(x) and x > 0 for x in (o, h, low, close, volume, adj)):
            raise ValueError("缺失或无效行情")
        prev, base = last.get(sym, (adj, 100.0))
        c = base * (adj / prev)
        last[sym] = adj, c
        ts = int(datetime.combine(date, time(16), tzinfo=zone).timestamp())
        panel[sym].append(dict(t=ts, o=o*c/close, h=h*c/close, l=low*c/close, c=c, v=volume, qv=c*volume))
    calendar = [b["t"] for b in panel["SPY"]]
    if len(set(calendar)) != 3522 or any([b["t"] for b in bars] != calendar for bars in panel.values()):
        raise ValueError("缺失、重复或错位日线")
    return panel, np.array(calendar)


def paired_ci(diffs, quantiles=(0.025, 0.975)):
    rng = np.random.default_rng(20261222)
    total = np.zeros(10000)
    for d in diffs:
        n = len(d)
        starts = rng.integers(n, size=(len(total), (n + 19) // 20))
        idx = (starts[:, :, None] + np.arange(20)) % n
        total += d[idx.reshape(len(total), -1)[:, :n]].sum(axis=1)
    return np.quantile(total * (25200 / sum(map(len, diffs))), quantiles).tolist()


def summarize(folds, samples):
    totals = {}
    for name in samples[0]:
        returns = np.concatenate([f[name]["returns"] for f in samples])
        totals[name] = metrics(returns, 252)
        if "slippage" in samples[0][name]:
            slip = np.concatenate([f[name]["slippage"] for f in samples])
            totals[name]["stress_return_pct"] = metrics(returns - slip, 252)["return_pct"]
            totals[name]["turnover"] = float(sum(f[name]["turnover"].sum() for f in samples))
    pairs = {}
    for a, b in (("on", "off"), ("grid_on", "grid_off"), ("probe", "off")):
        diff = [f[a]["returns"] - f[b]["returns"] for f in samples]
        changed = [int(np.any(np.abs(f[a]["weights"] - f[b]["weights"]) > 1e-10, axis=1).sum()) for f in samples]
        wins = sum(f["metrics"][a]["return_pct"] > f["metrics"][b]["return_pct"] for f in folds)
        pairs[a] = dict(changed_days=changed, wins=int(wins), ci95_pct=paired_ci(diff),
                        annual_mean_delta_pct=float(np.mean(np.concatenate(diff))*25200))
    main = pairs["on"]
    a, b = totals["on"], totals["off"]
    accepted = (main["wins"] >= 4 and sum(n > 0 for n in main["changed_days"]) >= 3
                and a["sharpe"] > b["sharpe"] and a["drawdown_pct"] <= b["drawdown_pct"] + 2
                and a["stress_return_pct"] > b["stress_return_pct"] and main["ci95_pct"][0] > 0)
    return dict(totals=totals, pairs=pairs, accepted=bool(accepted))


def main():
    panel, ts = load_panel()
    dates = ts.astype("datetime64[s]").astype("datetime64[Y]").astype(int) + 1970
    recipes = [r for r in _CTA_RECIPES if _recipe_allowed_for_market(r, "tradfi")]
    if len(recipes) != 11:
        raise ValueError("配方池与登记不符")
    folds, samples = [], []
    for year in range(2015, 2025, 2):
        first, end = np.searchsorted(dates, [year, year + 2])
        axis = ts[first - 756 - GAP:end]
        info, runs = run_fold(panel, axis, 756, recipes, "tradfi", "1d", paired=True)
        prices = np.array([[b["c"] for b in bars[first:end]] for bars in panel.values()])
        rebased = prices / prices[:, :1]
        for name, eq in (("equal", rebased.mean(axis=0)), ("SPY", rebased[0])):
            runs[name] = {"returns": np.r_[0., eq[1:] / eq[:-1] - 1]}
        info["metrics"] = {k: metrics(v["returns"], 252) for k, v in runs.items()}
        info["injected"] = {k: v["injected"] for k, v in runs.items() if "injected" in v}
        info["paths_sha256"] = {k: hashlib.sha256(b"".join(v[key].astype("<f8").tobytes()
            for key in ("returns", "weights", "turnover", "slippage") if key in v)).hexdigest()
            for k, v in runs.items()}
        folds.append(info)
        samples.append(runs)
        print(year, info["n_test"], flush=True)
    report = summarize(folds, samples)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    report.update(folds=folds, symbols=SYMBOLS, n_test=sum(f["n_test"] for f in folds),
                  panel_sha256=hashlib.sha256(json.dumps(panel, sort_keys=True).encode()).hexdigest(),
                  registry_sha256=hashlib.sha256(REGISTRY.read_bytes().split("## 运行记录".encode())[0]).hexdigest())
    REGISTRY.with_suffix(".json").write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False, default=lambda v: v.item())
                                              + "\n", encoding="utf8")


if __name__ == "__main__":
    main()

