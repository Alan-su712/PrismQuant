"""专项回归测试：无后视镜动态选池、Deflated Sharpe 去水分、±20% 参数高原扫描、API 与 CLI。"""

from __future__ import annotations

import json
import threading
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from quant_system.backtest.alpha_stock_swing_backtest import simulate_alpha_backtest
from quant_system.experimental.overfitting_audit import (
    compute_deflated_sharpe_ratio,
    run_overfitting_audit,
    score_parameter_plateau,
)
from quant_system.calendar import ET
from quant_system.cli_console import QuantDeveloperConsole
from quant_system.dashboard.server import create_server
from quant_system.data.bars import Bar
from quant_system.runtime_config import (
    UserRuntimeConfig,
    apply_developer_overrides_to_settings,
    load_runtime_config,
)
from quant_system.config import settings_for_strategy
from quant_system.strategy.alpha_stock_swing import ALPHA_BENCHMARK_SYMBOL, AlphaParams
from quant_system.strategy.dynamic_universe import (
    rank_causal_dynamic_universe,
    resolve_active_dynamic_universe,
)


def _make_daily_series(
    sym: str,
    start: date,
    n_days: int,
    *,
    drift_before: float = 0.001,
    drift_after: float = 0.001,
    cutoff_date: date | None = None,
    jump_on_cutoff: float = 1.0,
    volume: float = 2_000_000.0,
) -> list[Bar]:
    bars: list[Bar] = []
    px = 100.0
    cur = start
    added = 0
    while added < n_days:
        if cur.weekday() < 5:
            if cutoff_date is not None and cur == cutoff_date and jump_on_cutoff > 1.0:
                px *= jump_on_cutoff
            elif cutoff_date is not None and cur >= cutoff_date:
                px *= 1.0 + drift_after
            else:
                px *= 1.0 + drift_before
            ts = datetime(cur.year, cur.month, cur.day, 21, 0, tzinfo=timezone.utc)
            bars.append(Bar(sym, ts, px * 0.995, px * 1.01, px * 0.99, px, volume))
            added += 1
        cur += timedelta(days=1)
    return bars


def test_dynamic_universe_strict_zero_lookahead_and_held_retention(tmp_path: Path) -> None:
    """构造 t 日之后暴涨 10 倍的未来妖股，严格验证 t 日无后视镜选池绝不偷看未来。"""
    as_of = date(2024, 6, 3)
    start_d = date(2023, 10, 2)
    bars_map: dict[str, list[Bar]] = {}

    # 6 只正常稳健标的
    normals = ["AAPL", "MSFT", "JPM", "LLY", "XOM", "CAT"]
    for idx, sym in enumerate(normals):
        bars_map[sym] = _make_daily_series(sym, start_d, 210, drift_before=0.0018 - idx * 0.0002)

    # 1 只“未来妖股”：在 < as_of 之前持续阴跌滞涨，但在 >= as_of 当天瞬间暴涨 10x + 连续涨停
    bars_map["NVDA"] = _make_daily_series(
        "NVDA",
        start_d,
        210,
        drift_before=-0.0025,
        drift_after=0.03,
        cutoff_date=as_of,
        jump_on_cutoff=10.0,
    )

    picks_before = rank_causal_dynamic_universe(
        bars_map,
        [*normals, "NVDA"],
        as_of,
        top_k=4,
        min_history=100,
    )
    picked_syms_before = [r["symbol"] for r in picks_before]
    assert "NVDA" not in picked_syms_before, f"Lookahead leak! NVDA selected on {as_of}: {picked_syms_before}"

    # 而在未来日期（9 月份），NVDA 基于历史已发生涨幅靠实力正常入选
    picks_after = rank_causal_dynamic_universe(
        bars_map,
        [*normals, "NVDA"],
        date(2024, 9, 2),
        top_k=4,
        min_history=100,
    )
    assert any(r["symbol"] == "NVDA" for r in picks_after)

    # 验证平滑换池：已持仓标的即使本月未入选 Top-K 也会保留于 effective_universe 直至触发正常出场
    cache_p = tmp_path / "dyn_uni.json"
    res = resolve_active_dynamic_universe(
        as_of=datetime(2024, 6, 3, 10, 0, tzinfo=ET),
        held_symbols=("ORCL",),
        bars_by_sym=bars_map,
        cache_path=cache_p,
        top_k=3,
        force_refresh=True,
    )
    assert "ORCL" not in res["selected_symbols"][:3]
    assert "ORCL" in res["effective_universe"]
    assert "ORCL" in res["held_retained"]


def test_deflated_sharpe_ratio_and_plateau_scoring_properties() -> None:
    """验证 DSR 随试错次数单调递减、随观察夏普单调递增，以及高原评分区分高原与尖峰。"""
    dsr_1 = compute_deflated_sharpe_ratio(1.15, n_obs=1500, n_trials=1)
    dsr_36 = compute_deflated_sharpe_ratio(1.15, n_obs=1500, n_trials=36)
    dsr_200 = compute_deflated_sharpe_ratio(1.15, n_obs=1500, n_trials=200)
    assert dsr_1["dsr_prob"] > dsr_36["dsr_prob"] > dsr_200["dsr_prob"]

    dsr_low_sr = compute_deflated_sharpe_ratio(0.45, n_obs=1500, n_trials=36)
    dsr_hi_sr = compute_deflated_sharpe_ratio(1.65, n_obs=1500, n_trials=36)
    assert dsr_hi_sr["dsr_prob"] > dsr_36["dsr_prob"] > dsr_low_sr["dsr_prob"]

    plat = score_parameter_plateau([0.92, 0.94, 0.95, 0.93, 0.91])
    cliff = score_parameter_plateau([0.12, 0.25, 0.95, 0.18, 0.05])
    assert plat["status"] == "ROBUST_PLATEAU"
    assert cliff["status"] == "FRAGILE_CLIFF"
    assert plat["plateau_score"] > 85.0 and cliff["plateau_score"] < 40.0


def test_monthly_rolling_universe_backtest_smooth_exit() -> None:
    """验证回测引擎在 monthly_universe_by_ym 切换月份时无缝衔接与正常退出结算。"""
    start_d = date(2023, 6, 1)
    syms = (ALPHA_BENCHMARK_SYMBOL, "AAPL", "MSFT", "NVDA", "JPM")
    bars_map = {
        sym: _make_daily_series(
            sym,
            start_d,
            240,
            drift_before=0.0012 if sym != "NVDA" else 0.0022,
        )
        for sym in syms
    }
    first_date = bars_map[ALPHA_BENCHMARK_SYMBOL][100].timestamp.astimezone(ET).date()
    all_yms = sorted({b.timestamp.astimezone(ET).date().strftime("%Y-%m") for b in bars_map[ALPHA_BENCHMARK_SYMBOL]})
    sched = {
        ym: (("AAPL", "NVDA") if i % 2 == 0 else ("MSFT", "JPM"))
        for i, ym in enumerate(all_yms)
    }
    res = simulate_alpha_backtest(
        bars_map,
        params=AlphaParams(experimental_mode="off"),
        universe=("AAPL", "NVDA"),
        start_date=first_date,
        cost_bps=10.0,
        use_inv_vol=True,
        use_vix_shield=False,
        experimental_mode="off",
        monthly_universe_by_ym=sched,
    )
    assert res["final_usd"] > 0.0
    assert "daily_returns_summary" in res
    assert res["daily_returns_summary"]["n_obs"] >= 100


def test_apply_developer_overrides_dynamic_universe_behavior() -> None:
    """验证模拟盘启用动态选池且未设自定义池时自动生效，且实盘永远不受影响。"""
    rt_on = UserRuntimeConfig(
        market_track="us_equity",
        strategy_mode="alpha_stock_swing",
        dynamic_universe_enabled=True,
        us_custom_universe=(),
    )
    p_dyn = apply_developer_overrides_to_settings(
        settings_for_strategy("alpha_stock_swing", capital_usd=10_000.0, mode="paper"),
        rt_on,
    )
    assert len(p_dyn.universe) >= 10

    rt_custom = UserRuntimeConfig(
        market_track="us_equity",
        strategy_mode="alpha_stock_swing",
        dynamic_universe_enabled=True,
        us_custom_universe=("AAPL", "JPM"),
    )
    p_cust = apply_developer_overrides_to_settings(
        settings_for_strategy("alpha_stock_swing", capital_usd=10_000.0, mode="paper"),
        rt_custom,
    )
    assert p_cust.universe == ("AAPL", "JPM")

    l_live = apply_developer_overrides_to_settings(
        settings_for_strategy("core_index", mode="live"),
        rt_on,
    )
    assert l_live.capital_usd == 100.0
    assert l_live.allow_fractional is False


def test_lab_overfit_fallback_api_and_cli_commands(tmp_path: Path) -> None:
    """验证无 parquet 回退审计生成、/api/lab/overfit GET+POST、及 CLI `universe dynamic` 与 `lab overfit`。"""
    cfg_p = tmp_path / "cfg.json"
    sec_p = tmp_path / "sec.json"
    kill_p = tmp_path / "KILL"
    st_p = tmp_path / "status.json"
    lg_p = tmp_path / "ledger.json"
    st_p.write_text(json.dumps({"mode": "paper", "equity": 10000.0, "cash": 10000.0, "positions": {}}), encoding="utf-8")
    lg_p.write_text(json.dumps({"initial_capital": 10000.0, "cash": 10000.0, "fills": []}), encoding="utf-8")

    # 直接验证 fallback 审计结构
    rep_p = tmp_path / "overfit_rep.json"
    rep = run_overfitting_audit(
        parquet_path=tmp_path / "missing_prices.parquet",
        report_path=rep_p,
        save_report=True,
    )
    assert rep["ok"] is True and rep_p.is_file()
    assert len(rep["parameter_plateaus"]) == 8
    assert 0.0 <= rep["deflated_sharpe"]["dsr_prob"] <= 1.0

    # CLI 命令链路验证
    out: list[str] = []
    cli = QuantDeveloperConsole(
        config_path=cfg_p,
        secrets_path=sec_p,
        kill_switch_path=kill_p,
        status_path=st_p,
        paper_ledger_path=lg_p,
        print_fn=out.append,
        use_rich=False,
        initial_lang="en",
    )
    assert cli.execute_line("universe dynamic off --json") == 0
    assert load_runtime_config(cfg_p).dynamic_universe_enabled is False
    assert cli.execute_line("universe dynamic on --json") == 0
    assert load_runtime_config(cfg_p).dynamic_universe_enabled is True
    out.clear()
    assert cli.execute_line("lab overfit --json") == 0
    cli_ov = json.loads("\n".join(out))
    assert cli_ov["ok"] is True and len(cli_ov["parameter_plateaus"]) == 8

    # Web Server API 验证
    srv = create_server(
        "127.0.0.1",
        0,
        status_path=st_p,
        paper_ledger_path=lg_p,
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        with urllib.request.urlopen(f"{base}/api/lab/overfit", timeout=5) as r:
            ov_get = json.loads(r.read().decode("utf-8"))
        assert ov_get["ok"] is True and "parameter_plateaus" in ov_get["overfit"]

        req = urllib.request.Request(
            f"{base}/api/lab/overfit",
            data=json.dumps({"force_run": False}).encode("utf-8"),
            headers={"Origin": base, "X-AIQ-Token": srv.csrf_token, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            ov_post = json.loads(r.read().decode("utf-8"))
        assert ov_post["ok"] is True and len(ov_post["overfit"]["parameter_plateaus"]) == 8
    finally:
        srv.shutdown()
        srv.server_close()
