"""只用离线合成档位，验证回放读取与逐帧成交的共同边界。"""
import gzip
import json
from datetime import datetime

import pytest

from quant_system.dashboard.autopilot_orchestrator import _load_bounded_l2_frames
from quant_system.prediction import l2_tick_recorder as recorder
from quant_system.prediction import logit_market_maker as maker
from tests.quant_system.prediction_evidence import maker_frame


def run(*frames, minimum=1):
    return maker.run_causal_maker_backtest(frames_by_market={"m":list(frames)}, min_frames_per_market=minimum)


def test_no_data_is_not_a_certificate():
    res = run()
    assert res["zero_lookahead_verified"] is False
    assert res["total_fills"] == 0 and res["markets_tested"] == 0
    assert res["research_only"] and not res["live_execution_enabled"]


@pytest.mark.parametrize("case", [
    "same", "clock_back", "naive", "clock_offset", "future_receipt", "future_event",
    "future_model", "future_price", "wrong_source", "bad_ms", "late_book", "missing_depth",
    "wrong_market", "wrong_asset", "wrong_leg", "wrong_event", "changed_expiry",
    "duplicate", "empty", "hidden", "crossed", "bad_quote", "not_closed", "no_event",
    "market_alias", "price_alias", "forged_age", "broken_origin", "expired", "old_book",
])
def test_invalid_or_late_evidence_cannot_create_a_fill(case):
    a = maker_frame(61)
    b = maker_frame(62, bid=.01, ask=.03)
    book = b["clob_book_yes"]
    if case == "same":
        b["_ts_utc"] = a["_ts_utc"]
    elif case == "clock_back":
        b["_ts_utc"] = maker_frame(60)["_ts_utc"]
    elif case == "naive":
        b["_ts_utc"] = b["_ts_utc"][:-6]
    elif case == "clock_offset":
        b["_ts_utc"] = b["_ts_utc"].replace("+00:00","+00:60")
    elif case == "future_receipt":
        book["book_received_ts"] = b["decision_ts"]+.00001
    elif case == "future_event":
        b["observed_ts"] = b["decision_ts"]+.00001
    elif case == "future_model":
        b["decision_ts"] += .00001
    elif case == "future_price":
        b["price_received_ms"] = b["decision_ts"]*1000+1
    elif case == "wrong_source":
        b["price_source"] = "BINANCE_PERPETUAL"
    elif case == "bad_ms":
        b["price_close_ms"] -= .001
    elif case == "late_book":
        book["book_ts"] = a["decision_ts"]
    elif case == "missing_depth":
        b.pop("clob_book_yes")
    elif case == "wrong_market":
        book["market"] = "other"
    elif case == "wrong_asset":
        b["underlying_symbol"] = "ETHUSDT"
    elif case == "wrong_leg":
        book["token_id"] = b["clob_token_no"]
    elif case == "wrong_event":
        b["event_id"] = "other"
    elif case == "changed_expiry":
        b["end_date"] = "2024-01-01T00:15:00Z"
    elif case == "duplicate":
        book["asks"] *= 2
    elif case == "empty":
        book["asks"] = []
    elif case == "hidden":
        book["book_verified"] = False
    elif case == "crossed":
        book["bids"][0]["price"] = book["best_bid"] = .04
    elif case == "bad_quote":
        b["calibrated_prob_yes"] = 0.0
    elif case == "not_closed":
        b["price_received_ms"] = b["price_close_ms"]
    elif case == "no_event":
        b["event_verified"] = False
    elif case == "market_alias":
        b["market_id"] = "other"
    elif case == "price_alias":
        b["clob_best_ask_yes"] = .02
    elif case == "forged_age":
        b["seconds_to_expiry"] = 1
    elif case == "broken_origin":
        b["venue"] = "other"
    elif case == "expired":
        b = maker_frame(301,bid=.01,ask=.03)
    elif case == "old_book":
        book["book_ts"] -= 8
    res = run(a,b)
    assert res["total_fills"] == 0 and not res["zero_lookahead_verified"]
    assert not res["live_execution_enabled"]


@pytest.mark.parametrize("qty,expected", [(9.99999,0),(10.,1),(10.00001,1)])
def test_depth_must_cover_size_before_any_display_rounding(qty,expected):
    res = run(maker_frame(61), maker_frame(62, bid=.01, ask=.03, size=qty))
    assert res["total_fills"] == expected
    assert res["zero_lookahead_verified"] and res["research_only"]
    assert not res["resolution_verified"] and res["settlement_source"] == "CLOB_MARK_TO_MARKET"


def test_equal_touch_is_not_a_fill_and_warmup_is_causal():
    a = maker_frame(61)
    q = maker.compute_logit_as_quotes(fair_prob=.80, market_bid=.49, market_ask=.51,
        seconds_remaining=239, interval_sec=300, belief_vol_logit_per_sqrt_min=.36,
        inventory_shares=0, max_inventory_shares=30, risk_aversion_gamma=.35,arrival_kappa=3.2)
    assert q.bid_active and q.bid_price
    b = maker_frame(62,bid=q.bid_price-.02,ask=q.bid_price)
    assert run(a,b)["total_fills"] == 0
    c = maker_frame(62,bid=.01,ask=.03)
    assert run(a,c,minimum=2)["total_fills"] == 0
    assert run(a,c)["total_fills"] == 1


@pytest.mark.parametrize("case", ["old", "future", "good"])
def test_gzip_and_bounded_reader_keep_original_evidence(tmp_path,case):
    for i in (61.875,62.875):
        frame = maker_frame(i, **({} if i<62 else dict(bid=.01,ask=.03,size=9.99999)))
        book = frame["clob_book_yes"]
        book["bids"][0]["hidden"] = book["hidden"] = "测试"
        if case=="old":
            del frame["clob_book_yes"]
        if case=="future":
            book["book_received_ts"] += 1
        now = datetime.fromisoformat(frame.pop("_ts_utc"))
        result = recorder.record_prediction_l2_snapshot([frame],now=now,snapshots_dir=tmp_path)
        assert result["recorded"] == int(case!="future")
        if case!="future":
            assert datetime.fromisoformat(result["ts_utc"]) == now
    frames = recorder.load_prediction_l2_snapshots(tmp_path)
    series,_,_,_ = _load_bounded_l2_frames(tmp_path)
    if case=="future":
        assert not frames and not series
        return
    if case=="good":
        for row in (frames[-1]["markets"][0], series["m"][-1]):
            assert row["clob_book_yes"]["asks"][0]["size"] == 9.99999
            assert row["event_id"] == "e-m" and row["clob_token_yes"] == "up-m"
            assert "hidden" not in str(row)
    one = maker.run_causal_maker_backtest(l2_dir=tmp_path,min_frames_per_market=1)
    two = maker.run_causal_maker_backtest(frames_by_market=series,min_frames_per_market=1)
    for r in (one,two):
        assert r["zero_lookahead_verified"] is (case=="good")
        assert r["total_fills"] == 0


@pytest.mark.parametrize("short", [True, False])
def test_barrier_depth_must_not_round_up(tmp_path, short):
    row = maker_frame(61.125, size=9.99999)
    row["is_crypto_short"] = short
    now = datetime.fromisoformat(row.pop("_ts_utc"))
    recorder.record_barrier_l2_snapshots([row], base_dir=tmp_path, now_utc=now)
    frame = recorder.load_prediction_l2_snapshots(tmp_path,category="barrier")[0]
    assert datetime.fromisoformat(frame["ts_utc"]) == now
    rec = frame["markets"][0]
    assert rec["asks"][0]["size"] == 9.99999
    assert rec["clob_book_yes"]["book_received_ts"] <= now.timestamp()


@pytest.mark.parametrize("case", [
    "good", "future", "fallback", "raw_clock", "price", "wrong_asset", "no_row",
    "bad_json", "missing", "unrelated", "wrong_count", "duplicate_field", "duplicate_id", "nested_time",
])
def test_missing_evidence_cancels_working_orders_on_both_readers(tmp_path, case):
    before, middle, after = maker_frame(61), maker_frame(62), maker_frame(63, bid=.01, ask=.03)
    book = middle["clob_book_yes"]
    if case == "future":
        book["book_received_ts"] += 2
    elif case == "fallback":
        middle["book_source"] = "SUMMARY"
    elif case == "raw_clock":
        book["timestamp"] = str(int(book["book_ts"] * 1000) + 5000)
    elif case == "price":
        middle["price_received_ms"] = middle["decision_ts"] * 1000 + 1
    elif case == "wrong_asset":
        book["asset_id"] = "another"
    for frame in (before, middle, after):
        if frame is middle and case in ("bad_json", "missing", "wrong_count", "unrelated",
                                         "duplicate_field", "duplicate_id", "nested_time"):
            row = {"ts_utc": frame["_ts_utc"], "category": "short", "count": 1, "markets": [frame]}
            if case == "missing":
                row["markets"] = []
            elif case == "unrelated":
                row["category"] = "barrier"
            elif case == "wrong_count":
                row["count"] = 2
            elif case == "duplicate_id":
                row.update(count=2, markets=[frame, frame])
            elif case == "nested_time":
                frame["_ts_utc"] = after["_ts_utc"]
            line = json.dumps(row)
            if case == "bad_json":
                line = "{"
            if case == "duplicate_field":
                line = '{"count": 0,' + line[1:]
            with gzip.open(next(tmp_path.glob("l2_ticks_*")), "at", encoding="utf-8") as fh:
                fh.write(line + "\n")
        else:
            values = [] if frame is middle and case == "no_row" else [frame]
            recorder.record_prediction_l2_snapshot(values, now=datetime.fromisoformat(frame["_ts_utc"]),
                                                   snapshots_dir=tmp_path)
    series, _, _, _ = _load_bounded_l2_frames(tmp_path)
    for source in ({"l2_dir": tmp_path}, {"frames_by_market": series}):
        report = maker.run_causal_maker_backtest(**source, min_frames_per_market=1)
        assert report["total_fills"] == int(case == "good")
        assert report["zero_lookahead_verified"] is (case == "good")


def test_drawdown_and_inventory_survive_warmup_restart():
    frames = [maker_frame(61), maker_frame(62), maker_frame(63, bid=.48, ask=.49)]
    gap = run(*frames, maker_frame(70, bid=.01, ask=.03), minimum=2)
    assert gap["total_fills"] == 1 and gap["pure_spread_pnl_usd"] == -4.9
    recovery = run(*frames, maker_frame(70, bid=.01, ask=.03), maker_frame(71, bid=.63, ask=.69), minimum=2)
    assert recovery["max_drawdown_usd"] == -4.9
    assert recovery["pure_spread_pnl_usd"] == 1.30


@pytest.mark.parametrize("conflict", ["condition", "yes", "inverted"])
def test_conflicting_markets_do_not_reuse_the_same_depth(conflict):
    originals = [maker_frame(61), maker_frame(62, bid=.01, ask=.03)]
    other = [maker_frame(63, mid="alias"), maker_frame(64, mid="alias", bid=.01, ask=.03)]
    for row in other:
        if conflict == "condition":
            row["condition_id"] = row["clob_book_yes"]["market"] = "c-m"
        elif conflict == "yes":
            row["clob_token_yes"] = row["clob_book_yes"]["token_id"] = "up-m"
        else:
            row["clob_token_no"] = "up-m"
    for entries in ({"alias": other, "m": originals}, {"m": originals, "alias": other}):
        report = maker.run_causal_maker_backtest(frames_by_market=entries, min_frames_per_market=1)
        assert report["total_fills"] == 1 and not report["zero_lookahead_verified"]
        assert report["top_markets"][0]["market_id"] == "m"


def _read_both(directory, **limits):
    series, _, _, _ = _load_bounded_l2_frames(directory, **limits)
    return [maker.run_causal_maker_backtest(min_frames_per_market=1, **source)
            for source in ({"l2_dir": directory}, {"frames_by_market": series})]


@pytest.mark.parametrize("case", ["exact", "size", "price", "clock", "before", "after"])
def test_raw_evidence_never_rounds_into_eligibility(tmp_path, case):
    a, b = maker_frame(61), maker_frame(62, bid=.01, ask=.03, size=10.)
    with gzip.open(tmp_path / "l2_ticks_proof.jsonl.gz", "wt", encoding="utf8") as fp:
        if case == "before":
            fp.write("{\n")
        for frame in (a, b):
            line = json.dumps({"ts_utc": frame["_ts_utc"], "markets": [frame]})
            if frame is b and case == "size":
                line = line.replace('"size": 10.0', '"size": 9.99999999999999999999')
            if frame is b and case == "price":
                line = line.replace('"price": 0.03', '"price": 0.030000000000000000001')
            if frame is b and case == "clock":
                line = line.replace(str(b["clob_book_yes"]["book_received_ts"]), str(int(b["decision_ts"]))+".000000001")
            fp.write(line + "\n")
        if case == "after":
            fp.write("{\n")
    for report in _read_both(tmp_path):
        assert report["total_fills"] == int(case in {"exact", "before", "after"})
        assert report["zero_lookahead_verified"] == (case == "exact")
        assert bool(report["rejected_frames"]) == (case != "exact")


@pytest.mark.parametrize("case", [
    "ok", "missing", "wrong_kind", "bad_clock", "naive", "preopen", "late_summary",
    "conflict_summary", "invalid", "different_spot", "different_open", "observing", "other_side",
])
def test_snapshot_never_fills_over_an_absent_or_conflicted_market(tmp_path, case):
    before, current, after = maker_frame(61), maker_frame(62), maker_frame(63, bid=.01, ask=.03)
    for frame in (before, current, after):
        when = datetime.fromisoformat(frame["_ts_utc"])
        rows = [frame]
        if frame is current:
            rows.append(maker_frame(62, mid="other"))
            if case == "missing":
                rows.pop(0)
            elif case == "wrong_kind":
                frame["is_crypto_short"] = False
            elif case == "bad_clock":
                frame["_ts_utc"] = after["_ts_utc"]
            elif case == "naive":
                frame["_ts_utc"] = frame["_ts_utc"][:-6]
            elif case == "preopen":
                frame["window_started"] = False
            elif case in ("late_summary", "conflict_summary"):
                offset = 10 if case == "late_summary" else -.5
                frame.update(action="BET_YES", book_verified=True, book_ts=frame["decision_ts"]+offset,
                             book_received_ts=frame["decision_ts"]+offset)
            elif case == "invalid":
                frame["market_id"] = ""
            elif case == "different_spot":
                frame["spot_price"] += 1
            elif case == "different_open":
                frame["window_open_price"] += 1
            elif case == "observing":
                frame.update(action="PASS", book_verified=False, book_ts=None, book_received_ts=None)
            elif case == "other_side":
                frame["clob_book_no"] = dict(frame["clob_book_yes"], token_id=frame["clob_token_no"],
                                             book_ts=frame["decision_ts"]-.5)
                frame.update(action="BET_NO", book_verified=True, book_ts=frame["decision_ts"]-.5,
                             book_received_ts=frame["decision_ts"]-.125)
        recorder.record_prediction_l2_snapshot(rows, now=when, snapshots_dir=tmp_path)
    for report in _read_both(tmp_path):
        expected = case in ("ok", "observing", "other_side")
        assert report["total_fills"] == int(expected)
        assert report["zero_lookahead_verified"] is expected


@pytest.mark.parametrize("problem", ["empty", "offset", "whitespace", "duplicate_token"])
def test_origin_requires_canonical_id_and_window(problem):
    mid = "" if problem == "empty" else "m"
    frames = [maker_frame(61, mid=mid), maker_frame(62, mid=mid, bid=.01, ask=.03)]
    for f in frames:
        if problem == "offset":
            f.update(event_start_utc="2024-01-01T00:00:01Z", end_date="2024-01-01T00:05:01Z")
            f["seconds_to_expiry"] += 1
        if problem == "whitespace":
            f["condition_id"] = f["clob_book_yes"]["market"] = " c-m"
        if problem == "duplicate_token":
            f["clob_token_no"] = f["clob_token_yes"]
    result = maker.run_causal_maker_backtest(frames_by_market={mid: frames}, min_frames_per_market=1)
    assert not result["zero_lookahead_verified"] and not result["total_fills"]


def test_clock_rollback_cannot_reprice_earlier_fills():
    first = maker_frame(61)
    crossed = maker_frame(62, bid=.01, ask=.03)
    bad = dict(maker_frame(60), spot_price=1.)
    result = run(first, crossed, bad)
    assert result["total_fills"] == 1 and result["pure_spread_pnl_usd"] == -4.90
    assert not result["zero_lookahead_verified"]


def test_truncated_replay_reports_the_actual_bound(tmp_path):
    for t in range(60, 181):
        row = maker_frame(t, **({"bid":.01,"ask":.03} if t == 180 else {}))
        recorder.record_prediction_l2_snapshot([row], now=datetime.fromisoformat(row["_ts_utc"]), snapshots_dir=tmp_path)
    whole, bounded = _read_both(tmp_path)
    assert whole["total_fills"] == 1 and not whole["truncated"]
    assert bounded["total_raw_frames"] == 120 and not bounded["total_fills"]
    assert bounded["truncated"] and bounded["truncation_reasons"] == ["frames_per_market"]
    assert not bounded["zero_lookahead_verified"]
    _, short = _read_both(tmp_path, max_raw_frames=30)
    assert short["total_raw_frames"] == 30 and short["truncation_reasons"] == ["raw_frames"]


@pytest.mark.parametrize("mark,rate", [(.49, 0.), (.50, 0.), (.51, 100.)])
def test_flat_inventory_mark_does_not_count_as_a_win(mark, rate):
    result = run(maker_frame(61), maker_frame(62, bid=.48, ask=.49), maker_frame(63, bid=mark, ask=mark+.01))
    assert result["total_fills"] == 1 and result["market_win_rate_pct"] == rate
    assert not result["resolution_verified"] and not result["live_execution_enabled"]


@pytest.mark.parametrize("opening", [1690., 1710.])
def test_different_windows_are_observations_only(opening):
    a = maker_frame(61)
    b = dict(maker_frame(61, mid="other"), short_interval_sec=900, window_open_price=opening)
    for row in (a, b):
        row.update(clob_best_ask_yes=.42, clob_best_ask_no=.44, clob_depth_ok=True)
    b["end_date"] = "2024-01-01T01:05:00+01:00"
    rows = maker.detect_cross_duration_arbitrage([a, b])
    assert len(rows) == 3
    assert all(not r["executable"] and r["observe_only"] and r["guaranteed_payout"] is None for r in rows)
    b["end_date"] = "2024-01-01T00:05:00+01:00"
    assert len(maker.detect_cross_duration_arbitrage([a, b])) == 2


def test_same_minute_cannot_change_across_markets():
    a = [maker_frame(61), maker_frame(63, bid=.01, ask=.03)]
    b = [dict(maker_frame(62, mid="other"), spot_price=1720.),
         dict(maker_frame(64, mid="other", bid=.01, ask=.03), spot_price=1720.)]
    for rows in ({"other": b, "m": a}, {"m": a, "other": b}):
        res = maker.run_causal_maker_backtest(frames_by_market=rows, min_frames_per_market=1)
        assert res["total_fills"] == 1 and not res["zero_lookahead_verified"]
        assert res["top_markets"][0]["market_id"] == "m"


def test_malformed_line_is_not_counted_again_for_each_missing_market(tmp_path):
    with gzip.open(tmp_path / "l2_ticks_proof.jsonl.gz", "wt", encoding="utf8") as fp:
        for t in (61, 63):
            batch = [maker_frame(t, mid=name) for name in ("a", "b", "c")]
            if t == 63:
                fp.write("{\n")
            fp.write(json.dumps({"ts_utc": batch[0]["_ts_utc"], "markets": batch})+"\n")
    for report in _read_both(tmp_path):
        assert report["rejected_frames"] == 1
