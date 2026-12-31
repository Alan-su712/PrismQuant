"""按训练、隔离、测试三段重放选参策略。每折从空账本开始，不读取线上状态。"""
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from quant_system.research_os.asymmetric_scheduler import AsymmetricFactorScheduler
from quant_system.research_os.cross_sectional import _align_universe_panel
from quant_system.research_os.cta_engine import _active_history, run_pure_math_cta_pipeline
from quant_system.research_os.hmm_regime import _bars_per_year, fit_hmm_regimes
from quant_system.research_os.purged_validation import _annualized_sharpe_1d

GAP = 8 + 4
_trial_charge = ContextVar("nested_trial_charge", default=None)
_trial_guard = ContextVar("nested_trial_guard", default=None)
_trial_reserve = ContextVar("nested_trial_reserve", default=None)


@contextmanager
def account_nested_trials(charge, guard=None, *, reserve=None):
    """仅向发起这次嵌套回放的调度器报告消耗，异常退出后也要恢复调用上下文。"""
    token = _trial_charge.set(charge)
    previous = _trial_guard.set(guard)
    prior_reserve = _trial_reserve.set(reserve or charge)
    try:
        yield
    finally:
        _trial_reserve.reset(prior_reserve)
        _trial_guard.reset(previous)
        _trial_charge.reset(token)


def metrics(r, ppy):
    equity = np.cumprod(np.r_[1.0, 1.0 + r])
    sr = _annualized_sharpe_1d(r, ppy)
    if not np.isfinite(sr) or not np.isfinite(equity).all() or min(equity) <= 0:
        raise ValueError("净值或夏普无效")
    return dict(sharpe=sr, return_pct=float(100 * (equity[-1] - 1)),
                drawdown_pct=float(100 * (1 - np.min(equity / np.maximum.accumulate(equity)))))


def _slice(panel, start, end):
    result = {}
    for symbol, bars in panel.items():
        rows = [b for b in bars if start <= b["t"] <= end]
        if not rows:
            continue
        if any(a["t"] >= b["t"] for a, b in zip(rows, rows[1:])):
            raise ValueError("重复时间戳或逆序行情")
        result[symbol] = rows
    return result


def _play(panel, recipe, factors, blend, scale, market, interval, fit_end, ts):
    params = {k: v for k, v in recipe.items()
              if k not in {"id", "label_cn", "label_en", "allowed_markets", "use_elite_factors"}}
    guard = _trial_guard.get()
    if guard is not None:
        guard()
    reserve = _trial_reserve.get()
    if reserve is not None:
        reserve(1)
    if guard is not None:
        guard()
    result = run_pure_math_cta_pipeline(
        panel, market=market, interval=interval, allow_short=market == "crypto",
        validation_window=(fit_end, fit_end + GAP), high_vol_scale=scale,
        elite_factor_formulas=factors, elite_blend_weight=blend, **params,
    )
    if not result.get("ok") or not np.array_equal(result["timestamps"], ts[fit_end + GAP:]):
        raise ValueError("分折回测失败或时间轴不一致")
    if any(not np.isfinite(result[k]).all() for k in ("returns", "turnover", "weights", "slippage")):
        raise ValueError("分折执行结果存在非有限值")
    if result["injected"] != ([f["id"] for f in factors] if blend > 0 else []):
        raise ValueError("精英因子未完整注入")
    return result


def audit_incremental_value(factors, blend, play, ppy, *, recipe_count=1):
    """同配方配对回放。只允许用训练尾段；按原始权重移除，剩余风险不放大。"""
    from quant_system.research_os.purged_validation import diebold_mariano_paired_test

    by_id = {f["id"]: f for f in factors}
    ids = tuple(by_id)
    if len(ids) != len(factors) or not 0 <= blend <= 0.35:
        raise ValueError("重复因子或融合权重异常")
    mass = np.array([float(f["weight"]) for f in factors])
    if not np.isfinite(mass).all() or np.any(mass <= 0):
        raise ValueError("因子权重无效")
    # 同轮多配方也计入比较次数，避免在配方之间反复寻找显著结果。
    alpha = 0.05 / ((3 * len(ids) + 2) * recipe_count)
    cache = {}
    report = dict(status="baseline", kept=[], blend=0.0, trials=0, decisions={}, alpha=alpha)
    if not ids or not blend:
        return report

    def fraction(group):
        return blend * (sum(by_id[k]["weight"] for k in group) / sum(f["weight"] for f in factors))

    def path(group):
        if group not in cache:
            cache[group] = play([by_id[k] for k in group], fraction(group))
            report["trials"] += 1
        return cache[group]

    def compare(added, reference):
        a, b = path(added), path(reference)
        if not np.array_equal(a["timestamps"], b["timestamps"]):
            raise ValueError("配对时间轴不一致")
        ra, rb = a["returns"], b["returns"]
        left, right = metrics(ra, ppy), metrics(rb, ppy)
        changed = int(np.any(np.abs(a["weights"] - b["weights"]) > 1e-10, axis=1).sum())
        net = left["return_pct"] - right["return_pct"]
        stress = (metrics(ra - a["slippage"], ppy)["return_pct"]
                  - metrics(rb - b["slippage"], ppy)["return_pct"])
        dd = left["drawdown_pct"] - right["drawdown_pct"]
        sr = left["sharpe"] - right["sharpe"]
        test = diebold_mariano_paired_test(-rb, -ra)
        p = test.get("p_value", 1.0)
        checks = dict(sample=len(ra) >= 60, exposure=changed >= 10, net=net > 0, stress=stress > 0,
                      risk=dd <= 0, sharpe=sr > 0, significance=p < alpha)
        return dict(passed=all(checks.values()), failed=[k for k, ok in checks.items() if not ok],
                    net_delta_pct=net, stress_delta_pct=stress, drawdown_delta_pct=dd, sharpe_delta=sr,
                    p_value=p, changed_days=changed)

    survivors = []
    for fid in ids:
        alone = compare((fid,), ())
        marginal = compare(ids, tuple(k for k in ids if k != fid))
        report["decisions"][fid] = dict(alone=alone, marginal=marginal)
        if alone["passed"] and marginal["passed"]:
            survivors.append(fid)
    kept = tuple(survivors)
    if kept:
        report["portfolio"] = compare(kept, ())
        for fid in kept:
            report["decisions"][fid]["final"] = compare(kept, tuple(k for k in kept if k != fid))
        if report["portfolio"]["passed"] and all(report["decisions"][k]["final"]["passed"] for k in kept):
            report.update(status="accepted", kept=[by_id[k] for k in kept], blend=fraction(kept))
    return report


def discover_prefix(panel, ts, end, market, interval, scheduler, budget=None):
    """拟合参数及因子调度只见训练前缀。额外一个隔离点只供状态模型前向滤波。"""
    guard = _trial_guard.get()
    if guard is not None:
        guard()
    history = _slice(panel, ts[0], ts[end - 1])
    anchor = max(history, key=lambda s: len(history[s]))
    if not np.array_equal([b["t"] for b in history[anchor]], ts[:end]):
        raise ValueError("训练锚点与面板时间轴不匹配")
    candles = history[anchor]
    # 复用最后已知收盘作为未计入拟合的占位点，不取隔离带的行情。
    hmm = fit_hmm_regimes(candles + [dict(candles[-1], t=int(ts[end-1])+1)], market=market,
                          interval=interval, train_end=end, causal_only=True)
    if not hmm.get("ok") or hmm["train_end_idx"] != end:
        raise ValueError("因子发现模型未按训练边界拟合")
    regime = hmm["regimes"][end - 1]
    scale = {"high_vol": 0.25, "trend_down": 0.35}.get(regime, 0.45)
    discovery = scheduler.run_asymmetric_cycle(
        candles, panel=history, training_only=True, market=market, interval=interval, forward_horizon=4,
        current_regime=regime, regime_seq_is=hmm["regimes"][:end], trial_budget=budget,
        charge_trials=_trial_charge.get(), commit_guard=guard,
    )
    if not discovery.get("ok") or not discovery["dynamic_telemetry"]["panel_2d_active"]:
        raise ValueError("二维因子发现未完成")
    return discovery, regime, scale


def _verified_play(*args):
    run = _play(*args)
    if run.get("unpriced_positions"):
        raise ValueError("分折存在缺估值的持仓，禁止用于筛选、计分或晋级")
    return run


def _fresh_discovery(train, ts, inner, market, interval, budget):
    with TemporaryDirectory() as tmp:
        scheduler = AsymmetricFactorScheduler(ledger_path=Path(tmp) / "fold.json")
        return discover_prefix(train, ts, inner, market, interval, scheduler, budget)


def _audit_recipes(train, ts, recipes, market, interval, discovery, scale):
    inner = int(len(ts) * 0.8)
    trials = int(discovery["round_trials_evaluated"])
    report = dict(status="insufficient", by_recipe={}, trials=trials, factor_trials=trials)
    if len(ts) - inner - GAP < 60:
        return report
    factors = discovery["elite_factors"]
    blend = float(discovery["dynamic_telemetry"]["recommended_elite_blend"])
    report.update(status="evaluated", discovery_last=int(ts[inner-1]), audit_first=int(ts[inner+GAP]),
                  train_last=int(ts[-1]), candidates=factors, candidate_blend=blend)
    eligible = [r for r in recipes if r.get("use_elite_factors")]
    for recipe in eligible:
        def play(fs, w, recipe=recipe):
            return _verified_play(train, recipe, fs, w, scale, market, interval, inner, ts)

        audit = audit_incremental_value(factors, blend, play, _bars_per_year(interval, market=market),
                                        recipe_count=len(eligible))
        report["by_recipe"][recipe["id"]] = audit
        report["trials"] += audit["trials"]
    return report


def prepare_incremental_audits(panel, train_ts, recipes, market, interval, pit_windows=None):
    """只取最近训练窗。永久账本、手动候选和最终盲测均不能改变审核输入。"""
    ts = train_ts[-756:]
    inner = int(len(ts) * 0.8)
    if len(ts) - inner - GAP < 60:
        return dict(status="insufficient", by_recipe={}, trials=0, factor_trials=0)
    train = _active_history(_slice(panel, ts[0], ts[-1]), pit_windows)
    discovery, _, scale = _fresh_discovery(train, ts, inner, market, interval, 15)
    return _audit_recipes(train, ts, recipes, market, interval, discovery, scale)


def run_fold(panel, ts, train_end, recipes, market, interval, *, paired=False):
    """索引均左闭右开，训练前八成发现、训练尾段选参、外层只执行冻结方案。"""
    inner = int(train_end * 0.8)
    start = train_end + GAP
    if inner < 140 or train_end - inner - GAP < 24 or len(ts) - start < 16:
        raise ValueError("严格分折样本不足")
    train = _slice(panel, ts[0], ts[train_end - 1])
    discovery, regime, scale = _fresh_discovery(train, ts, inner, market, interval, None if paired else 15)
    audits = None if paired else _audit_recipes(train, ts[:train_end], recipes, market, interval, discovery, scale)
    elites = discovery["elite_factors"]
    blend = float(discovery["dynamic_telemetry"]["recommended_elite_blend"])
    ppy = _bars_per_year(interval, market=market)
    scores, eligible = {}, {}
    for recipe in recipes:
        rid = recipe["id"]
        if paired:
            eligible[rid] = (elites, blend) if recipe["use_elite_factors"] else ([], 0.0)
        else:
            audit = audits["by_recipe"].get(rid, {})
            eligible[rid] = audit.get("kept", []), audit.get("blend", 0.0)
        factors, weight = eligible[rid]
        for enabled in ([False, True] if paired and factors else [bool(factors)]):
            run = _verified_play(train, recipe, factors if enabled else [], weight, scale, market, interval, inner, ts[:train_end])
            m = metrics(run["returns"], ppy)
            scores[rid, enabled] = m["sharpe"] - 0.08 * m["drawdown_pct"]

    def choose(pool, mining):
        return max(pool, key=lambda r: scores[r["id"], bool(mining and eligible[r["id"]][0])])

    selected = choose(recipes, True)
    plans = {"grid_on": (selected, *eligible[selected["id"]])}
    if paired:
        fixed = choose([r for r in recipes if r["use_elite_factors"]], False)
        top = next(x for x in discovery["factors"] if x["tier"] != "pruned" and x.get("formula"))
        probe = dict(id=top["id"], formula=top["formula"], weight=1.0,
                     sign=1 if top.get("direction", "positive") == "positive" else -1)
        plans.update(grid_off=(choose(recipes, False), [], blend), off=(fixed, [], blend),
                     on=(fixed, elites, blend), probe=(fixed, [probe], 0.28))

    fold = _slice(panel, ts[0], ts[-1])
    runs = {}
    for name, (r, factors, w) in plans.items():
        runs[name] = _verified_play(fold, r, factors, w, scale, market, interval, train_end, ts)
    record = dict(train_first=int(ts[0]), discovery_last=int(ts[inner-1]), train_last=int(ts[train_end-1]),
                  test_first=int(ts[start]), test_last=int(ts[-1]), n_test=len(ts)-start, gap=GAP,
                  regime=regime, elite_factors=elites, blend=blend,
                  factor_trials=discovery["round_trials_evaluated"], inner_trials=len(scores),
                  selections={k: v[0]["id"] for k, v in plans.items()},
                  scores={f"{k}/{int(enabled)}": v for (k, enabled), v in scores.items()})
    if paired:
        record["probe"] = probe
    else:
        record["incremental_audits"] = audits
        record["inner_trials"] += audits["trials"] - audits["factor_trials"]
        record.update(elite_factors=plans["grid_on"][1], blend=plans["grid_on"][2])
    return record, runs


def evaluate_nested_walk_forward(panel, recipes, market, interval, pit_windows=None):
    """只用开发区前八成做五折外测，末两成留给调度器独立裁决。"""
    panel = _active_history(panel, pit_windows)
    aligned = _align_universe_panel(panel)
    if not aligned.get("ok"):
        raise ValueError("时间轴对齐失败")
    ts = aligned["ts"][:int(aligned["T"] * 0.8)]
    width = min(756, len(ts) // 2 - GAP)
    if width < 180:
        raise ValueError("开发区不足以隔离五折训练和最终盲测")
    folds, returns, stressed = [], [], []
    ppy = _bars_per_year(interval, market=market)
    for indices in np.array_split(np.arange(width + GAP, len(ts)), 5):
        timeline = ts[indices[0] - GAP - width:indices[-1] + 1]
        record, runs = run_fold(panel, timeline, width, recipes, market, interval)
        r = runs["grid_on"]
        returns.append(r["returns"])
        stressed.append(r["returns"] - r["slippage"])
        record.update(metrics(r["returns"], ppy))
        folds.append(record)
    sharpes = [f["sharpe"] for f in folds]
    median = float(np.median(sharpes))
    positive = sum(x > 0 for x in sharpes) / len(folds)
    normal = metrics(np.concatenate(returns), ppy)
    stress = metrics(np.concatenate(stressed), ppy)
    reasons = []
    if median < 0.35:
        reasons.append("LOW_MEDIAN_FOLD_SHARPE")
    if positive < 0.60:
        reasons.append("LOW_POSITIVE_FOLD_RATIO")
    if stress["sharpe"] < 0.20:
        reasons.append("FAILED_STRESS_2X_SLIPPAGE")
    return dict(ok=True, passed=not reasons, reason_codes=reasons, folds=folds, n_folds=len(folds),
                status="evaluated", trial_count=sum(f["factor_trials"] + f["inner_trials"] + 1 for f in folds),
                purge_bars=8, embargo_bars=4, gap_bars=GAP, median_fold_sharpe=median,
                positive_fold_ratio=positive, stitched_oos_sharpe=normal["sharpe"],
                stitched_stress2x_sharpe=stress["sharpe"])

