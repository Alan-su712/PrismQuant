"""专项回归测试：无后视镜动态选池、Deflated Sharpe 去水分、±20% 参数高原扫描、API 与 CLI。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from quant_system.calendar import ET
from quant_system.cli.console import QuantDeveloperConsole
from quant_system.config import settings_for_strategy
from quant_system.data.bars import Bar
from quant_system.research_os.overfit_metrics import (
    compute_deflated_sharpe_ratio,
    score_parameter_plateau,
)
from quant_system.runtime_config import (
    UserRuntimeConfig,
    apply_developer_overrides_to_settings,
    load_runtime_config,
)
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


def test_universe_requires_distinct_ordered_sessions():
    from dataclasses import replace

    bars = _make_daily_series("AAPL", date(2023, 10, 2), 90)

    def rank(rows):
        return rank_causal_dynamic_universe({"AAPL": rows}, ["AAPL"], date(2024, 6, 3), min_history=90)

    expected = rank(bars)
    assert expected and rank([bars[1], bars[0], *bars[2:]]) == expected
    assert not rank([bars[0], *bars[:-1]])
    assert not rank([replace(bars[0], close=900.0), *bars])
    assert rank([bars[0], *bars]) == expected
    assert not rank([replace(bars[0], symbol="MSFT"), *bars[1:]])


def test_earlier_selection_cannot_borrow_later_month_cache_or_watchlist(tmp_path):
    import json
    import pytest

    watch = tmp_path / "watch.json"
    cache = tmp_path / "universe.json"
    options = dict(cache_path=cache, bars_by_sym={}, h19_watchlist_path=watch, top_k=1)
    early = datetime(2024, 6, 3, 10, tzinfo=ET)
    late = datetime(2024, 6, 21, 10, tzinfo=ET)
    original = resolve_active_dynamic_universe(as_of=early, **options)
    watch.write_text(json.dumps({"generated_utc": late.isoformat(), "as_of": "2024-06-20",
                                 "holdings": [{"symbol": "LATER"}]}), encoding="utf-8")
    assert resolve_active_dynamic_universe(as_of=late, force_refresh=True, **options)["selected_symbols"] == ["LATER"]
    back = resolve_active_dynamic_universe(as_of=early, **options)
    assert back["as_of_date"] == original["as_of_date"]
    assert back["selected_symbols"] == original["selected_symbols"]
    assert resolve_active_dynamic_universe(as_of=early, **options)["cached"] is True
    with pytest.raises(ValueError):
        resolve_active_dynamic_universe(as_of=early.replace(tzinfo=None), **options)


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


def test_universe_dynamic_cli_commands(tmp_path: Path) -> None:
    """验证 CLI `universe dynamic` 开关切换与运行时持久化。"""
    cfg_p = tmp_path / "cfg.json"
    sec_p = tmp_path / "sec.json"
    kill_p = tmp_path / "KILL"
    st_p = tmp_path / "status.json"
    lg_p = tmp_path / "ledger.json"
    st_p.write_text('{"mode": "paper", "equity": 10000.0, "cash": 10000.0, "positions": {}}', encoding="utf-8")
    lg_p.write_text('{"initial_capital": 10000.0, "cash": 10000.0, "fills": []}', encoding="utf-8")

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
