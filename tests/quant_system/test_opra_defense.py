"""合成合约与离线日线，只验证数据资格、交易时序和记账，不宣称策略有效。"""
import json
from datetime import date, datetime, timedelta, timezone

import pytest

from quant_system.calendar import session_bounds
from quant_system.research_os import data_warehouse as wh
from quant_system.research_os import hypothesis_registry as registry

NAMES = ("SPY", "QQQ", "IWM", "NVDA", "AAPL", "MSFT", "GOOGL", "AVGO")
KEY = "H_GS04_TRADFI_OPRA_SKEW_DEFENSE"


def sessions(start, n):
    days = []
    while len(days) < n:
        if session_bounds(start):
            days.append(start)
        start += timedelta(days=1)
    return days


def observation(sym, day, skew=0.04, lag=8):
    stamp = (session_bounds(day)[1] - timedelta(minutes=lag)).astimezone(timezone.utc)
    ms = int(stamp.timestamp() * 1000) - 500
    return dict(
        symbol=sym, as_of_date=day.isoformat(), captured_utc=stamp.isoformat(), spot=100.0,
        iv_30d=0.24, iv_90d=0.20, term_ratio_30_90=1.2, skew_25d=skew,
        total_net_gex_m=-1.5, left_tail_prob=0.08, n_contracts=24,
        data_source="schwab_opra_live",
        opra_proof=dict(version=1, min_quote_ms=ms, max_quote_ms=ms, spot_quote_ms=ms,
                        realtime=True, contracts=24, full_chain_requested=True,
                        archive_file=f"{sym}.parquet", archive_digest="a"*64),
    )


def load_sample(db, rows):
    archives = []
    for row in rows:
        if row.get("opra_proof"):
            stamp = datetime.fromisoformat(row["captured_utc"])
            name = f"captures/{stamp:%H%M%S%f}/{row['symbol']}.parquet"
            row["opra_proof"] = dict(row["opra_proof"], archive_file=name)
            archives.append((row["as_of_date"], name, row["opra_proof"]["archive_digest"]))
    if archives:
        with wh.warehouse_connection(db) as con:
            con.executemany("INSERT OR IGNORE INTO opra_archive_files VALUES (?, ?, ?)", archives)
    assert wh.upsert_options_surface_snapshot(rows, db_path=db) == len(rows)


def readiness(db):
    hyp = next(h for h in registry.load_hypothesis_registry() if h.hypothesis_id == KEY)
    return registry.assess_hypothesis_data_readiness(hyp, warehouse_path=db)


def test_six_proven_sessions_skip_holidays_and_use_frozen_names(tmp_path):
    db = tmp_path / "six.duckdb"
    days = sessions(date(2024, 11, 25), 6)
    assert date(2024, 11, 28) not in days
    rows = [observation(s, d) for d in days for s in NAMES]
    load_sample(db, rows + [observation("SPY", days[0], lag=2)])
    rd = readiness(db)
    assert rd["opra_days"] == rd["opra_stored_days"] == 6
    assert rd["opra_progress_pct"] == 10 and not rd["ready"]
    assert "6/60" in rd["gap_reason"]
    # 无关标的不能补上本日缺失的一只。
    extra = sessions(days[-1] + timedelta(days=1), 1)[0]
    load_sample(db, [observation(s, extra) for s in NAMES[:-1] + ("MU",)])
    assert readiness(db)["opra_days"] == 0


def test_series_restarts_after_missing_day_and_allows_no_cherry_picking(tmp_path):
    db = tmp_path / "gap.duckdb"
    days = sessions(date(2024, 2, 1), 9)
    rows = [observation(s, d) for d in days if d != days[5] for s in NAMES]
    load_sample(db, rows)
    assert readiness(db)["opra_days"] == 3
    with wh.warehouse_connection(db) as con:
        con.execute("UPDATE options_surface_snapshots SET opra_proof='invalid' WHERE symbol='QQQ' AND as_of_date=?",
                    [str(days[7])])
    assert readiness(db)["opra_days"] == 1
    assert wh.get_altdata_warehouse_summary(db_path=db)["opra_days"] == 1


@pytest.mark.parametrize("defect", ["missing", "delayed", "inconsistent", "missing_gex", "zero_count",
                                    "absent_spot", "invalid_tail", "invalid_version", "next_day"])
def test_legacy_or_corrupt_evidence_not_counted(tmp_path, defect):
    db = tmp_path / "fake.duckdb"
    day = date(2024, 6, 12)
    rows = [observation(s, day) for s in NAMES]
    last = rows[-1]
    if defect == "missing":
        last.pop("opra_proof")
    if defect == "delayed":
        last["opra_proof"]["realtime"] = False
    if defect == "invalid_version":
        last["opra_proof"]["version"] = True
    if defect == "inconsistent":
        last["iv_90d"] = 0.1
    if defect == "missing_gex":
        last.pop("total_net_gex_m")
    if defect == "invalid_tail":
        last["left_tail_prob"] = 7
    if defect == "zero_count":
        last["n_contracts"] = 0
    if defect == "absent_spot":
        last.pop("spot")
    if defect == "next_day":
        last["available_date"] = str(day + timedelta(days=1))
    load_sample(db, rows)
    rd = readiness(db)
    assert rd["opra_days"] == 0
    assert rd["opra_stored_days"] == 1
    assert not rd["ready"]


def test_stock_daily_archive_uses_receipt_and_never_edits_shared_prices(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from quant_system.research_os.opra_defense import sync_daily

    db = tmp_path / "stocks.duckdb"
    days = sessions(date(2024, 1, 2), 123)
    now = session_bounds(days[-1])[0].astimezone(timezone.utc) + timedelta(hours=1)
    stamp = int(now.timestamp())
    monkeypatch.setattr(wh, "_receipt_ns", lambda: stamp * 10**9 + 30)
    candles = [
        dict(datetime=int(session_bounds(d)[0].timestamp()) * 1000,
             open=100, high=102, low=98, close=101, volume=20)
        for d in days
    ]
    # 同一交易日两份报价，且行情其它字段不一致。不得按顺序选一条。
    candles.append(dict(candles[0], open=99))
    candles[1]["open"] = 0

    def reply(symbol, **kwargs):
        assert kwargs["need_extended_hours_data"] is False
        assert kwargs["end_datetime"] == now
        return SimpleNamespace(status_code=200, json=lambda: {"symbol": "SPY", "candles": candles})

    client = SimpleNamespace(get_price_history_every_day=reply)
    assert sync_daily(client, ["SPY", "QQQ"], now, db) == {"SPY": 120, "QQQ": 0}
    candles[2]["open"] = 101
    assert sync_daily(client, ["SPY"], now, db) == {"SPY": 120}
    with wh.warehouse_connection(db) as con:
        assert con.execute("SELECT count(*) FROM rich_bars").fetchone()[0] == 0
        assert con.execute("SELECT count(*), max(o), min(available_ts) FROM opra_daily_prices").fetchone() == (
            120, 100.0, stamp + 1)
        assert con.execute("SELECT max(ts) FROM opra_daily_prices").fetchone()[0] < stamp - 86400


def test_confirmed_options_use_real_daily_link_without_enabling_accounts(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from quant_system.options import schwab_chain as chain
    from quant_system.broker import schwab_oauth
    from quant_system.research_os import opra_defense

    seen = []
    day = date(2024, 5, 6)
    at = datetime.fromisoformat(observation("SPY", day)["captured_utc"])

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at.astimezone(tz)

    def sync(client, symbols, now, db_path):
        seen.append((client, symbols, now, db_path))
        return {"SPY": 120}

    fake = SimpleNamespace(get_option_chain=lambda *a, **kw: SimpleNamespace(
        status_code=200, json=lambda: {"symbol": "SPY"}))
    monkeypatch.setattr(chain, "datetime", Clock)
    monkeypatch.setattr(schwab_oauth, "client", lambda: fake)
    monkeypatch.setattr(chain, "_snapshot_record", lambda *a: dict(observation("SPY", day), quality="verified"))
    monkeypatch.setattr(opra_defense, "sync_daily", sync)
    db = tmp_path / "api.duckdb"
    out = chain.collect_live_option_snapshots(["SPY"], snapshot_dir=tmp_path / "opra", warehouse_db_path=db)
    assert seen == [(fake, ["SPY"], at, db)]
    assert out[0]["daily_bars"] == 120
    chain.collect_live_option_snapshots(["SPY"], snapshot_dir=tmp_path / "opra", persist_warehouse=False)
    assert len(seen) == 1


def _bars_and_clocks(days):
    rows = []
    for counter, day in enumerate(days[:-1]):
        timestamp = _utc(day)
        available = int(session_bounds(days[counter + 1])[0].timestamp())
        for idx, sym in enumerate(NAMES):
            close = 100 + idx + counter * 0.2
            price = close + (counter % 5 - 2) * 0.4
            rows.append((sym, timestamp, price, close + 1, close - 1, close, 100, available * 10**9, available))
    return rows


# 每一例独有原账，其他用例已经锁定的价格不能串过来。
@pytest.fixture
def study(tmp_path_factory):
    import pandas as pd

    path = tmp_path_factory.mktemp("opra") / "sample.duckdb"
    days = sessions(date(2023, 3, 1), 312)
    sample = days[120:308]
    rows = []
    for i, day in enumerate(sample):
        for sym in NAMES:
            skew = 0.12 if i % 10 == 0 else 0.035 + 0.001 * (i % 3)
            rows.append(observation(sym, day, skew))
    # 直接插入独立构造的合成数据，不通过被测策略生成信号。
    bars = pd.DataFrame(_bars_and_clocks(days))
    for item in rows:
        stamp = datetime.fromisoformat(item["captured_utc"])
        item.update(available_ts=int(stamp.timestamp()), capture_key=stamp.isoformat(),
                    first_source=item["data_source"], opra_proof=json.dumps(item["opra_proof"]))
    quotes = pd.DataFrame(rows)
    with wh.warehouse_connection(path) as con:
        con.register("_prices_test", bars)
        con.register("_quotes_test", quotes)
        con.execute("INSERT INTO opra_daily_prices SELECT * FROM _prices_test")
        con.execute("INSERT INTO options_surface_snapshots BY NAME SELECT * FROM _quotes_test")
        con.execute("""INSERT INTO opra_archive_files
                       SELECT as_of_date, symbol||'.parquet', repeat('a',64) FROM _quotes_test""")
    return path, sample, days


def _audit(path, tmp_path):
    out = registry.run_registry_falsification_audit(
        warehouse_path=path, hypothesis_ids=[KEY], ledger_path=tmp_path / "empty.json",
    )
    assert out["summary"]["total"] == 1
    assert out["summary"]["survived"] == 0
    return out["results"][0]


def test_actual_registry_runs_predeclared_costed_evaluator(study, tmp_path):
    db, sample, _ = study
    rd = readiness(db)
    assert rd["opra_days"] == 188 and rd["qualified_symbols"] == 8 and rd["ready"]
    result = _audit(db, tmp_path)
    metrics = result["metrics"]
    assert metrics["completed_blocks"] == 25
    assert metrics["oos_days"] == 125
    assert metrics["first_decision"] == str(sample[60])
    assert metrics["first_entry"] == str(sample[61])
    assert metrics["last_exit"] == str(study[2][306])
    assert metrics["fixed_scale"] == pytest.approx((1 + 0.35) / 2)
    assert metrics["defense_events"] == 13 * len(NAMES)
    assert metrics["eligible_for_promotion"] is False
    assert result["verdict"] == "FALSIFIED"
    assert metrics["dd_reduction_pct"] < 15
    assert metrics["opra"]["net_return_pct"] < metrics["baseline"]["net_return_pct"]
    for group in ("baseline", "fixed", "opra"):
        assert metrics[group]["fees_pct"] > 0
        assert metrics[group]["net_return_pct"] > metrics["stress"][group]["net_return_pct"]
    assert not list(tmp_path.glob("*.json"))
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("decision", [25, 55, 60])
def test_readiness_cannot_borrow_late_history_from_a_later_day(study, decision):
    from quant_system.research_os.opra_defense import evaluate

    db, sample, _ = study
    assert readiness(db)["ready"]
    first_late = _utc(sample[decision + 1])
    with wh.warehouse_connection(db) as con:
        con.execute("UPDATE opra_daily_prices SET received_ns=?, available_ts=? WHERE ts=? AND symbol='SPY'",
                    [first_late * 10**9, first_late, _utc(sample[decision - 1])])
    report = evaluate(db, now=session_bounds(sample[-1])[1])
    assert not report["enough_for_rejection"]
    rd = readiness(db)
    assert not rd["ready"] and rd["readiness_pct"] < 100


def test_fixed_day_60_gate_and_no_incomplete_block(study):
    from quant_system.research_os.opra_defense import evaluate

    db, sample, _ = study
    for n, blocks in [(59, 0), (60, 0), (61, 0), (67, 0), (68, 1), (73, 2)]:
        now = session_bounds(sample[n-1])[1]
        m = evaluate(db, now=now)
        assert m["completed_blocks"] == blocks
        assert m["opra_days"] == n
        assert not m["eligible_for_promotion"]
        assert ("opra" in m) == (blocks > 0)
        assert not m["enough_for_rejection"]


def test_replay_future_mutation_unchanged_and_current_close_not_known(study, tmp_path):
    import shutil
    from quant_system.research_os.opra_defense import evaluate

    src, sample, _ = study
    db = tmp_path / "other.duckdb"
    shutil.copyfile(src, db)
    now = session_bounds(sample[88])[1]
    before = evaluate(db, now=now)
    assert before["completed_blocks"] == 5
    with wh.warehouse_connection(db) as con:
        con.execute("UPDATE options_surface_snapshots SET skew_25d=0.99 WHERE as_of_date>?", [str(sample[88])])
        con.execute("UPDATE opra_daily_prices SET o=1, l=1 WHERE available_ts > ?", [int(now.timestamp())])
    assert evaluate(db, now=now) == before
    # 如果错误地用第 61 日收盘决定第 62 日开盘是否买入，下面的结果将变。
    with wh.warehouse_connection(db) as con:
        con.execute("UPDATE opra_daily_prices SET c=1,l=1 WHERE ts=?", [_utc(sample[60])])
    assert evaluate(db, now=session_bounds(sample[67])[1]) == evaluate(src, now=session_bounds(sample[67])[1])


def _utc(day):
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())


@pytest.mark.parametrize("failure", ["prior_receipt", "clockless", "retrospective", "foreign", "holiday",
                                    "bad_price", "lost_open", "absent_day", "missing_price_day"])
def test_no_hiding_gaps_or_using_unrelated_stock_prices(study, tmp_path, failure):
    import shutil
    from quant_system.research_os.opra_defense import evaluate

    src, sample, dates = study
    db = tmp_path / "gap.duckdb"
    shutil.copyfile(src, db)
    prior = _utc(sample[59])
    day = _utc(sample[62])
    now = session_bounds(dates[-1])[1]
    with wh.warehouse_connection(db) as con:
        if failure == "absent_day":
            con.execute("DELETE FROM options_surface_snapshots WHERE as_of_date=?", [str(sample[63])])
        elif failure == "retrospective":
            # 事后同步的过去日线不能给当时的信号放行。
            con.execute("UPDATE opra_daily_prices SET received_ns=?, available_ts=? WHERE ts=?",
                        [_utc(sample[65])*10**9, _utc(sample[65]), prior])
        elif failure == "prior_receipt":
            con.execute("UPDATE opra_daily_prices SET received_ns=received_ns+1 WHERE ts=?", [prior])
        elif failure == "clockless":
            con.execute("UPDATE opra_daily_prices SET received_ns=0 WHERE ts=?", [prior])
        elif failure == "foreign":
            con.execute("UPDATE opra_daily_prices SET symbol='MU' WHERE symbol='SPY' AND ts=?", [prior])
        elif failure == "holiday":
            con.execute("UPDATE opra_daily_prices SET ts=? WHERE ts=?", [_utc(date(2023, 1, 1)), prior])
        elif failure == "bad_price":
            con.execute("UPDATE opra_daily_prices SET o=0 WHERE ts=?", [day])
        elif failure == "lost_open":
            con.execute("UPDATE opra_daily_prices SET available_ts=? WHERE ts=?", [_utc(sample[75]), day])
        else:
            con.execute("DELETE FROM opra_daily_prices WHERE ts=?", [day])
    result = evaluate(db, now=now)
    assert not result["enough_for_rejection"] and not result["eligible_for_promotion"]
    assert result["reason"]
    if failure != "absent_day":
        assert result["completed_blocks"] == 0
    else:
        assert result["opra_days"] == 63 and result["opra_gap_date"] == str(sample[63])


def test_round_trip_uses_both_sides_and_drift():
    from quant_system.research_os.opra_defense import score

    # 买入 100% 后首日上涨 10%，剩余时间横盘。买卖各收万分之五。
    f = 0.0005
    prices = [[100.] * 8] + [[110.] * 8] * 5
    w = [0.125] * 8
    r = score([(w, prices)], 5)
    final = 1.1 / (1 + f) * (1 - f)
    assert r["net_return_pct"] == pytest.approx((final - 1) * 100)
    assert r["fees_pct"] == pytest.approx(2.1 / (1 + f) * f * 100)
    # 下一段持仓不变时不得再收一轮完整建仓费用。
    second = [[110.] * 8] * 6
    same = score([(w, prices), (w, second)], 5)
    assert same["fees_pct"] == pytest.approx(r["fees_pct"])
    assert same["net_return_pct"] == pytest.approx(r["net_return_pct"])
    # 股数不变但两只标的相对权重已变，需要按真实差额调仓。
    first = [[100.] * 8] + [[120., 80.] + [100.] * 6] * 5
    last = [first[-1]] * 6
    weights = [0.5, 0.5] + [0.] * 6
    actual = score([(weights, first), (weights, last)], 5)
    assert actual["net_return_pct"] == pytest.approx(((1 - 0.2 * f) / (1 + f) * (1 - f) - 1) * 100)


def test_paper_risk_does_not_trade_from_unverified_or_stale_preview(tmp_path):
    from quant_system.strategy.lab_risk_overlay import evaluate_tradfi_gex_and_8k_valve

    raw = tmp_path / "options_snapshots"
    day = date(2024, 6, 14)
    folder = raw / str(day)
    folder.mkdir(parents=True)
    spy = dict(observation("SPY", day), gamma_regime="NEGATIVE_GAMMA", rnd={"left_tail_prob": 0.08})
    preview = {k: v for k, v in spy.items() if k != "opra_proof"}
    (folder / "summary.json").write_text(json.dumps({"SPY": preview}), encoding="utf-8")
    def evaluate_risk(cutoff):
        return evaluate_tradfi_gex_and_8k_valve(["AAPL", "SPY"], options_snapshots_dir=raw, as_of_date=cutoff)

    assert not evaluate_risk(str(day))["real_opra_count"]
    db = tmp_path / "research_os" / "market_warehouse.duckdb"
    load_sample(db, [spy])
    # 周末取周五，不允许把周五摘要延用到下周一收盘后。
    assert evaluate_risk("2024-06-16")["macro_de_risk_multiplier"] == 0.82
    assert evaluate_risk("2024-06-17")["macro_de_risk_multiplier"] == 1
    assert not evaluate_risk("2024-06-13")["real_opra_count"]


def test_confirmed_captures_select_first_by_clock_not_by_input_order(tmp_path):
    from quant_system.research_os.opra_defense import read_panel

    db = tmp_path / "fast.duckdb"
    day = date(2024, 6, 14)
    rows = [observation(s, day) for s in NAMES]
    load_sample(db, [observation("SPY", day, 0.77, lag=2)] + rows)
    with wh.warehouse_connection(db) as con:
        for when in [session_bounds(day)[0], session_bounds(day)[1] - timedelta(seconds=1)]:
            assert not read_panel(con, when)[0]
        assert read_panel(con, session_bounds(day)[1])[0][day]["SPY"]["skew_25d"] == 0.04


def test_hypothesis_cannot_be_promoted_by_relabeling_the_result():
    hyp = next(h for h in registry.load_hypothesis_registry() if h.hypothesis_id == KEY)
    assert registry._reverify_metrics_against_kill_criteria(hyp, {
        "oos_sharpe": 10, "dd_reduction_pct": 80, "eligible_for_promotion": True,
    })


def test_absent_tail_days_match_explicit_middle_gap(study, tmp_path):
    import shutil
    from quant_system.research_os.opra_defense import evaluate

    src, sample, _ = study
    db = tmp_path / "tail.duckdb"
    shutil.copyfile(src, db)
    cutoff = session_bounds(sample[182])[1]
    with wh.warehouse_connection(db) as con:
        con.execute("DELETE FROM options_surface_snapshots WHERE as_of_date>=?", [str(sample[176])])
    missing = evaluate(db, now=cutoff)
    assert missing["opra_gap_date"] == str(sample[176])
    assert missing["completed_blocks"] == 22
    assert not missing["enough_for_rejection"]
    load_sample(db, [observation(s, sample[182]) for s in NAMES])
    assert evaluate(db, now=cutoff) == missing


def test_early_execution_uses_first_available_print_even_after_revision(study, tmp_path):
    import shutil
    from quant_system.research_os.opra_defense import evaluate

    src, sample, _ = study
    db = tmp_path / "revised.duckdb"
    shutil.copyfile(src, db)
    day, stamp = sample[61], int(session_bounds(sample[62])[0].timestamp())
    cutoff = session_bounds(sample[182])[1]
    with wh.warehouse_connection(db) as con:
        con.execute("DELETE FROM opra_daily_prices WHERE ts=?", [_utc(day)])
        sql = """INSERT INTO rich_bar_versions
            (symbol, ts, o, h, l, c, v, received_ns, available_ts, market, interval, source)
            VALUES (?, ?, ?, 180, 90, 118.1, 100, ?, ?, 'tradfi', '1d', 'schwab_1d_bvc')"""
        con.executemany(sql, [(s, _utc(day), 100, stamp*10**9, stamp) for s in NAMES])
    assert evaluate(db, now=cutoff)["completed_blocks"] == 0
    dedicated = """INSERT OR IGNORE INTO opra_daily_prices
        VALUES (?, ?, ?, 180, 90, 118.1, 100, ?, ?)"""
    with wh.warehouse_connection(db) as con:
        con.executemany(dedicated, [(s, _utc(day), 100, stamp*10**9, stamp) for s in NAMES])
    old = evaluate(db, now=cutoff)
    with wh.warehouse_connection(db) as con:
        later = stamp + 7200
        con.execute("UPDATE rich_bar_versions SET retired_ns=? WHERE ts=?", [later * 10**9, _utc(day)])
        con.executemany(sql, [(s, _utc(day), 120, later*10**9, later) for s in NAMES])
        con.executemany(dedicated, [(s, _utc(day), 120, later*10**9, later) for s in NAMES])
    new = evaluate(db, now=cutoff)
    assert old["opra"] == new["opra"]
    assert new["pending_decision"] == str(sample[180])
    assert new["completed_blocks"] == 24 and new["enough_for_rejection"]
    assert new["primary"] == evaluate(db, now=session_bounds(sample[-1])[1])["primary"]


def test_first_observation_orders_fractional_seconds_by_value(tmp_path):
    from quant_system.research_os.opra_defense import verified_sessions

    db = tmp_path / "fraction.duckdb"
    day = date(2024, 6, 14)
    early = observation("SPY", day, 0.04)
    t = datetime.fromisoformat(early["captured_utc"])
    early["captured_utc"] = t.replace(microsecond=100000).isoformat()
    late = dict(early, captured_utc=t.replace(microsecond=110000).isoformat(), skew_25d=0.7)
    load_sample(db, [late, early])
    with wh.warehouse_connection(db) as con:
        first = verified_sessions(con, session_bounds(day)[1], day)[day]["SPY"]
        assert first["skew_25d"] == 0.04
    assert wh.query_options_surface_history("SPY", db_path=db)[0]["skew_25d"] == 0.04


def test_late_delivery_blocks_stale_quotes_even_before_close(tmp_path):
    from quant_system.options.opra import eligible_snapshot

    day = date(2024, 6, 14)
    closing = session_bounds(day)[1]
    row = observation("SPY", day, lag=14)
    row["received_ts"] = int(closing.timestamp()) - 60
    assert not eligible_snapshot(row, "SPY", str(day), closing)
    db = tmp_path / "stale.duckdb"
    load_sample(db, [row])
    assert not wh.query_options_surface_history("SPY", db_path=db)[0]["opra_verified"]


@pytest.mark.parametrize("label", [None, "POSITIVE_GAMMA"])
def test_verified_risk_uses_signed_exposure_even_with_bad_label(tmp_path, label):
    from quant_system.strategy.lab_risk_overlay import evaluate_tradfi_gex_and_8k_valve

    db = tmp_path / "research_os" / "market_warehouse.duckdb"
    day = date(2024, 6, 14)
    load_sample(db, [dict(observation("SPY", day), gamma_regime=label)])
    result = evaluate_tradfi_gex_and_8k_valve(
        ["SPY"], options_snapshots_dir=tmp_path / "options_snapshots", as_of_date=str(day),
    )
    assert result["real_opra_count"] == 1
    assert result["macro_de_risk_multiplier"] == 0.82


def test_close_retry_repairs_only_missing_daily_prices(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from quant_system.broker import schwab_oauth
    from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator
    from quant_system.options import schwab_chain
    from quant_system.research_os import opra_defense

    day = date(2024, 6, 14)
    now = (session_bounds(day)[1] - timedelta(minutes=3)).astimezone(timezone.utc)
    db = tmp_path / "research_os" / "market_warehouse.duckdb"
    load_sample(db, [observation(s, day) for s in schwab_chain.DEFAULT_OPTION_WATCHLIST])
    obj = AutopilotOrchestrator(options_snapshots_dir=tmp_path / "options_snapshots",
                                runtime_config_path=tmp_path / "config.json")
    calls = []
    client = SimpleNamespace()
    monkeypatch.setattr(schwab_oauth, "client", lambda: client)
    monkeypatch.setattr(obj, "_current_utc_now", lambda: now)
    monkeypatch.setattr(schwab_chain, "backfill_options_snapshots_to_warehouse", lambda **kw: {})
    monkeypatch.setattr(schwab_chain, "collect_live_option_snapshots", lambda **kw: pytest.fail("不应重复取期权"))
    monkeypatch.setattr(opra_defense, "sync_daily",
                        lambda conn, names, clock, path: calls.append((conn, names, path)) or dict.fromkeys(names, 0))
    result = obj._job_tradfi_opra_options_sync()
    assert calls == [(client, list(NAMES), db)]
    assert result["payload"]["daily_missing"] == 8
    assert result["payload"]["reason"] != "close_complete"


@pytest.mark.parametrize("target,extra", [
    ("body", {"empty": True}), ("body", {"isDelayed": True}),
    ("body", {"received_ts": 2_000_000_000}), ("bar", {"available_ts": 2_000_000_000}),
    ("bar", {"symbol": "QQQ"}), ("bar", {"source": "yahoo_1d_bvc"}),
    ("bar", {"delayed": True}), ("bar", {"open": None}),
])
def test_unproven_daily_bar_cannot_become_an_opening(monkeypatch, tmp_path, target, extra):
    from types import SimpleNamespace
    from quant_system.research_os.opra_defense import sync_daily

    day = date(2024, 6, 12)
    now = session_bounds(day)[1] + timedelta(days=1)
    monkeypatch.setattr(wh, "_receipt_ns", lambda: int(now.timestamp()) * 10**9)
    bar = dict(datetime=_utc(day)*1000, open=100, high=110, low=99, close=101, volume=50)
    body = {"symbol": "SPY", "candles": [bar]}
    (body if target == "body" else bar).update(extra)
    reply = SimpleNamespace(status_code=200, json=lambda: body)
    client = SimpleNamespace(get_price_history_every_day=lambda *args, **kwargs: reply)
    db = tmp_path / "daily.duckdb"
    assert sync_daily(client, ["SPY"], now, db) == {"SPY": 0}
    with wh.warehouse_connection(db) as con:
        assert con.execute("SELECT count(*) FROM opra_daily_prices").fetchone() == (0,)


def test_revoking_a_proven_day_cannot_restart_a_locked_study(study, tmp_path):
    import shutil
    from quant_system.research_os.opra_defense import evaluate

    src, sample, _ = study
    db = tmp_path / "locked.duckdb"
    shutil.copyfile(src, db)
    cutoff = session_bounds(sample[-1])[1]
    assert evaluate(db, now=cutoff)["enough_for_rejection"]
    with wh.warehouse_connection(db) as con:
        con.execute("UPDATE options_surface_snapshots SET opra_proof=NULL WHERE as_of_date=? AND symbol='SPY'",
                    [str(sample[1])])
    result = evaluate(db, now=cutoff)
    assert result["opra_gap_date"] == str(sample[1])
    assert result["completed_blocks"] == 0 and not result["enough_for_rejection"]


@pytest.mark.parametrize("case", ["earlier", "withdraw", "later", "rewrite", "unscored"])
def test_frozen_inputs_never_substitute_a_different_snapshot(study, tmp_path, case):
    import shutil
    from quant_system.research_os.opra_defense import evaluate

    src, sample, _ = study
    db = tmp_path / "versions.duckdb"
    shutil.copyfile(src, db)
    cutoff = session_bounds(sample[182])[1]
    day = sample[60]
    other = observation("SPY", day, 0.035)
    if case == "unscored":
        from quant_system.research_os.availability import capture_key
        other = observation("SPY", sample[1])
        with wh.warehouse_connection(db) as con:
            con.execute("UPDATE options_surface_snapshots SET capture_key=? WHERE as_of_date=? AND symbol='SPY'",
                        [capture_key(other["captured_utc"]), str(sample[1])])
        other.pop("opra_proof")
        wh.upsert_options_surface_snapshot(other, db_path=db)
        after = evaluate(db, now=session_bounds(sample[-1])[1])
        assert not after["enough_for_rejection"] and after["opra_gap_date"] == str(sample[1])
        return
    original = evaluate(db, now=cutoff)
    assert original["enough_for_rejection"]
    stamp = datetime.fromisoformat(other["captured_utc"])
    dt = timedelta(seconds=-1 if case == "earlier" else 1)
    other["captured_utc"] = (stamp + dt).isoformat()
    for key in ("min_quote_ms", "max_quote_ms", "spot_quote_ms"):
        other["opra_proof"][key] += int(dt.total_seconds()*1000)
    load_sample(db, [other])
    with wh.warehouse_connection(db) as con:
        assert con.execute("""SELECT count(opra_proof) FROM options_surface_snapshots
            WHERE as_of_date=? AND symbol='SPY'""", [str(day)]).fetchone() == (2,)
        if case == "withdraw":
            con.execute("UPDATE options_surface_snapshots SET opra_proof=NULL WHERE captured_utc=? AND symbol='SPY'",
                        [stamp.isoformat()])
        if case == "rewrite":
            con.execute("UPDATE options_surface_snapshots SET skew_25d=0.21 WHERE captured_utc=? AND symbol='SPY'",
                        [stamp.isoformat()])
    new = evaluate(db, now=cutoff)
    if case == "later":
        assert new == original
    else:
        assert new["opra_gap_date"] == str(day)
        assert not new["enough_for_rejection"] and new["completed_blocks"] == 0
