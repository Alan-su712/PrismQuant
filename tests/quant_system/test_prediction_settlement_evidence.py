"""合成裁决、账本与单轮扫描，禁止代理结算、身份串用、时间倒流和熔断后加仓。"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quant_system.prediction import auto_runner as runner
from quant_system.prediction import calibration_engine as calibration
from quant_system.prediction import crypto_short_pricer as pricer
from quant_system.prediction import prediction_ledger as paper
from quant_system.prediction.polymarket_client import _GammaReceipt
from quant_system.prediction.prediction_ledger import PredictionPaperLedger
from tests.quant_system.prediction_evidence import official_evidence, short_proof


START = datetime(2024, 1, 1, 8, 0, 0, 123456, tzinfo=timezone(timedelta(hours=8)))
END = START + timedelta(minutes=5)
NOW = END + timedelta(minutes=4)
IDS = {"event_id": "e", "event_cluster": "g", "cluster_id": 17, "condition_id": "c"}
META = {
    **IDS, "venue": "polymarket", "outcome_yes": "Up", "outcome_no": "Down",
    "underlying_symbol": "BTCUSDT", "book_source": "CLOB_L2", "is_crypto_short": True,
    "end_date": END.isoformat(), "event_start_utc": START.isoformat(),
}


def _open(path, kind="open", **overrides):
    ledger = PredictionPaperLedger(path)
    args = dict(market_id="m", question="合成事件", side="YES", entry_prob=0.55,
                calibrated_prob_side=0.8, now=START, extra_meta={**META, **overrides})
    if kind == "shadow":
        assert ledger.record_shadow_observation(**args)["ok"]
    else:
        assert ledger.place_paper_bet(**args, stake_usd=10.)["ok"]
        if kind == "early":
            assert ledger.close_position_early(market_id="m", exit_prob=0.9, now=START + timedelta(minutes=2))["ok"]
    return ledger


def _client(**changes):
    result = _GammaReceipt({"market_id": "m", "condition_id": "c", "event_id": "e", "outcome_yes": "Up",
              "outcome_no": "Down", "closed": True, "resolved": True, "outcome_yes_won": False,
              "received_utc": END.isoformat(), "payout_yes": 0.0, **changes})
    return SimpleNamespace(fetch_market_resolution=lambda *a, **kw: result)


def _proxy(*a, **kw):
    t = int(START.timestamp() * 1000)
    return [[t + i * 60000, "100", "101", "99", "101", "1", t + i * 60000 + 59999] for i in range(5)]


@pytest.mark.parametrize("kind", ["open", "early", "shadow"])
def test_proxy_never_settles_or_unlocks_late_official(tmp_path, kind):
    path = tmp_path / "paper.json"
    ledger = _open(path, kind)
    before = path.read_bytes()
    assert pricer.auto_settle_expired_crypto_bets(
        ledger, now=NOW, client=_client(resolved=False), transport=_proxy) == []
    assert path.read_bytes() == before
    if kind == "open":
        assert ledger.state["cash_usd"] == 990.0
        assert ledger.state["positions"][0]["stake_usd"] == 10.0
        assert ledger.state["win_count"] == ledger.state["resolved_count"] == 0
    cash = ledger.state["cash_usd"]
    ledger = PredictionPaperLedger(path)
    pricer.auto_settle_expired_crypto_bets(ledger, now=NOW, client=_client(), transport=_proxy)
    row = ledger.state["shadow_5m_settled" if kind == "shadow" else "settled"][0]
    assert row["resolution_method"] == "POLYMARKET_GAMMA_OFFICIAL"
    assert row["model_brier"] == 0.64
    assert all(row[k] == v for k, v in IDS.items())
    assert ledger.state["cash_usd"] == cash
    assert not ledger.state["positions"]
    after = path.read_bytes()
    assert not pricer.auto_settle_expired_crypto_bets(ledger, now=NOW, client=_client())
    assert path.read_bytes() == after


@pytest.mark.parametrize("changes", [
    {"market_id": "other"}, {"condition_id": "other"}, {"event_id": "other"},
    {"outcome_yes": "Down"}, {"outcome_no": "Up"}, {"closed": "false"}, {"resolved": 1},
    {"outcome_yes_won": "false"}, {"payout_yes": 1.0}, {"is_void": True},
    {"received_utc": START.isoformat()}, {"payout_yes": False}, {"received_utc": None},
    {"event_id": ""}, {"condition_id": None}, {"outcome_yes": None},
    {"received_utc": "2024-01-01T00:10:00"}, {"received_utc": "9999-01-01T00:10:00Z"},
])
def test_unverified_verdict_cannot_move_cash(tmp_path, changes):
    ledger = _open(tmp_path / "paper.json")
    assert not pricer.auto_settle_expired_crypto_bets(ledger, now=NOW, client=_client(**changes))
    assert ledger.state["positions"] and not ledger.state["settled"]


@pytest.mark.parametrize("end", ["2024-01-01T00:05:00", "2024-01-01T00:05:00+00:60"])
def test_wrong_expiry_timezone_never_releases_exposure(tmp_path, end):
    ledger = _open(tmp_path / "paper.json")
    # 模拟升级前留下的非法日期，新建仓自身已拒绝这种输入。
    ledger.state["positions"][0]["end_date"] = end
    ledger.save()
    assert not pricer.auto_settle_expired_crypto_bets(ledger, now=NOW, client=_client())
    assert ledger.state["positions"]


def test_official_void_not_converted_to_proxy_win(tmp_path):
    ledger = _open(tmp_path / "paper.json")
    client = _client(outcome_yes_won=None, is_void=True, payout_yes=0.5)
    pricer.auto_settle_expired_crypto_bets(ledger, now=NOW, client=client, transport=_proxy)
    rec = ledger.state["settled"][0]
    assert rec["settlement_type"] == "VOID_50_50"
    assert rec["model_brier"] is rec["market_brier"] is None
    assert rec["payout_usd"] == round(rec["shares"] * 0.5, 2)
    assert ledger.state["brier_resolved_count"] == 0


@pytest.mark.parametrize("kind", ["early", "shadow"])
def test_void_completes_diagnostic_without_a_binary_label(tmp_path, kind):
    ledger = _open(tmp_path / "paper.json", kind)
    cash = ledger.state["cash_usd"]
    client = _client(outcome_yes_won=None, is_void=True, payout_yes=0.5)
    pricer.auto_settle_expired_crypto_bets(ledger, now=NOW, client=client, transport=_proxy)
    rec = ledger.state["shadow_5m_settled" if kind == "shadow" else "settled"][0]
    assert rec["resolution_void"] is True
    assert not rec.get("pending_brier_backfill")
    assert rec["model_brier"] is rec["market_brier"] is None
    assert ledger.state["cash_usd"] == cash
    assert ledger.state["brier_resolved_count"] == 0
    pricer.auto_settle_expired_crypto_bets(ledger, now=NOW, client=_client())
    assert ledger.state["brier_resolved_count"] == 0


@pytest.mark.parametrize("kind", ["open", "early", "shadow"])
def test_receipt_time_and_identity_survive_restart(tmp_path, kind, monkeypatch):
    path = tmp_path / "paper.json"
    received = NOW + timedelta(milliseconds=224)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return received.astimezone(tz)

    monkeypatch.setattr(pricer, "datetime", _Clock)
    ledger = _open(path, kind)
    pricer.auto_settle_expired_crypto_bets(ledger, now=NOW, client=_client(received_utc=received.isoformat()))
    state = PredictionPaperLedger(path).state
    rec = state["shadow_5m_settled" if kind == "shadow" else "settled"][0]
    assert datetime.fromisoformat(rec["opened_utc"]) == START
    assert datetime.fromisoformat(rec["brier_available_utc"]) == received
    if kind == "open":
        assert not calibration._extract_causal_pillar_rows(state, as_of_utc=received - timedelta(microseconds=1))[0]
        assert calibration._extract_causal_pillar_rows(state, as_of_utc=received)[0] == [rec]
    assert all(rec[k] == v for k, v in IDS.items())


@pytest.mark.parametrize("kind", ["open", "early", "shadow"])
def test_exact_end_buffer_and_only_official_venue(tmp_path, kind):
    ledger = _open(tmp_path / "paper.json", kind)
    due = END + timedelta(seconds=12)
    pricer.auto_settle_expired_crypto_bets(ledger, now=due - timedelta(microseconds=1), client=_client())
    assert not ledger.state["brier_resolved_count"] and not ledger.state["shadow_5m_settled"]
    pricer.auto_settle_expired_crypto_bets(ledger, now=due, client=_client())
    assert ledger.state["brier_resolved_count"] or ledger.state["shadow_5m_settled"]
    ledger = _open(tmp_path / "other.json", kind, venue="binance_prediction")
    pricer.auto_settle_expired_crypto_bets(ledger, now=NOW, client=_client(), transport=_proxy)
    assert not ledger.state["brier_resolved_count"] and not ledger.state["shadow_5m_settled"]


def test_expired_position_cannot_exit_on_stale_mark(tmp_path):
    ledger = _open(tmp_path / "paper.json")
    ledger.mark_positions_to_market({"m": {"current_prob": 0.99}}, now=END)
    assert not ledger.close_position_early(market_id="m", exit_prob=0.99, now=END)["ok"]
    assert ledger.state["positions"][0]["current_prob"] == 0.55
    assert ledger.state["cash_usd"] == 990.0
    assert not ledger.state["settled"]


def test_unresolved_expired_order_blocks_automatic_exit_and_reentry(tmp_path, monkeypatch):
    path = tmp_path / "paper.json"
    ledger = _open(path)
    before = ledger.state["cash_usd"]
    cycle = _cycle(path, monkeypatch, now=NOW)
    assert not cycle["entries"] and not cycle["early_exits"]
    state = PredictionPaperLedger(path).state
    assert state["positions"][0]["stake_usd"] == 10. and state["cash_usd"] == before
    assert state["win_count"] == state["resolved_count"] == 0


@pytest.mark.parametrize("kind", ["open", "early"])
def test_direct_ledger_writes_keep_microseconds_and_are_not_official(tmp_path, kind):
    ledger = _open(tmp_path / "paper.json", kind)
    assert ledger.settle_market(market_id="m", now=NOW, outcome_yes_won=True)["ok"]
    rec = ledger.state["settled"][0]
    assert datetime.fromisoformat(rec["brier_available_utc"]) == NOW
    assert rec["resolution_method"] == "MANUAL"


@pytest.mark.parametrize("kind", ["open", "early", "shadow"])
def test_missing_response_identity_is_not_official(tmp_path, kind):
    ledger = _open(tmp_path / "paper.json", kind)
    partial = SimpleNamespace(fetch_market_resolution=lambda *a, **kw: {"resolved": True, "outcome_yes_won": True})
    pricer.auto_settle_expired_crypto_bets(ledger, now=NOW, client=partial)
    assert not ledger.state["brier_resolved_count"] and not ledger.state["shadow_5m_settled"]


TRADE = START + timedelta(seconds=150)


def _cycle(path, monkeypatch, *, now=TRADE, mode="legacy_5m_twap", delayed=False, **overrides):
    clock = [now]
    decision = now + timedelta(microseconds=1337) if delayed else now

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz)

    monkeypatch.setattr(paper, "datetime", Clock)
    monkeypatch.setattr(runner, "datetime", Clock)
    cfg = runner.UserRuntimeConfig(prediction_auto_enabled=True, prediction_alpha_mode=mode)
    row = dict(**META, market_id="m", action="BET_YES", clob_depth_ok=True, seconds_to_expiry=150,
               entry_price_prob=0.72, market_prob_yes=0.70, calibrated_prob_yes=0.85, suggested_stake_usd=10.,
               clob_best_bid_yes=.68, clob_best_ask_yes=.72, entry_slippage_bps=0., net_edge_pct=9.5,
               jury_verdict={"passed": True, "min_edge_required_pct": 1.5})
    row.update(**short_proof(decision), clob_token_yes="up", clob_token_no="down",
               short_interval_sec=300, event_start_utc=START.replace(microsecond=0).isoformat(),
               end_date=END.replace(microsecond=0).isoformat(), book_verified=True,
               book_ts=now.timestamp(), book_received_ts=decision.timestamp())
    row.update(overrides)
    row["clob_book_yes"] = {
        "token_id": "up", "market": "c", "book_verified": True, "book_ts": row["book_ts"],
        "book_received_ts": row["book_received_ts"], "best_bid": .68, "best_ask": .72,
        "bids": [{"price": .68, "size": 100}], "asks": [{"price": .72, "size": 100}],
    }

    def scan(**kwargs):
        clock[0] = decision
        return {"rows": [row]}

    monkeypatch.setattr(runner, "scan_prediction_opportunities", scan)
    bot = runner.PredictionAutoRunner(ledger_path=path, scan_path=None, status_path=path.with_name("status.json"))
    return bot.run_once(now=None if delayed else now, cfg=cfg)


@pytest.mark.parametrize("tripped,multiplier,probe", [(True, 1., 1.), (False, 0., 1.), (False, 1., 0.)])
def test_jury_cannot_bypass_calibration_or_zero_stake(tmp_path, monkeypatch, tripped, multiplier, probe):
    monkeypatch.setattr(calibration, "compute_online_brier_guard", lambda *a, **kw: {
        "circuit_breaker_tripped": tripped, "kelly_scale_mult": multiplier, "edge_penalty_pct": 99.,
    })
    monkeypatch.setattr(runner, "compute_loss_streak_guard", lambda *a, **kw: {
        "in_cooldown": False, "probe_scale_mult": probe, "evidence_valid": True, "daily_pnl_usd": 0.,
    })
    out = _cycle(tmp_path / "paper.json", monkeypatch)
    assert not out["entries"]
    if tripped or not multiplier:
        assert out["status"]["brier_kelly_mult"] == 0.


@pytest.mark.parametrize("mode", ["legacy_5m_twap", "route_a_multi_alpha"])
def test_runner_passes_event_chain_and_venue(tmp_path, monkeypatch, mode):
    path = tmp_path / "paper.json"
    _cycle(path, monkeypatch, mode=mode)
    state = PredictionPaperLedger(path).state
    rec = state["positions" if mode == "legacy_5m_twap" else "shadow_5m_open"][0]
    assert all(rec[k] == v for k, v in IDS.items()) and rec["venue"] == META["venue"]


@pytest.mark.parametrize("mode", ["legacy_5m_twap", "route_a_multi_alpha"])
def test_open_is_never_backdated_to_scan_start(tmp_path, monkeypatch, mode):
    path = tmp_path / "paper.json"
    received = TRADE + timedelta(microseconds=1337)
    cycle = _cycle(path, monkeypatch, mode=mode, delayed=True)
    state = PredictionPaperLedger(path).state
    rec = state["positions" if mode == "legacy_5m_twap" else "shadow_5m_open"][0]
    assert rec["book_verified"] is True
    assert rec["book_ts"] == TRADE.timestamp() and rec["book_received_ts"] == received.timestamp()
    assert datetime.fromisoformat(rec["opened_utc"]) == received
    if mode == "legacy_5m_twap":
        event = next(e for e in cycle["status"]["recent_events"] if e["kind"] == "ENTRY")
        assert datetime.fromisoformat(event["ts_utc"]) == received
        retry = _cycle(path, monkeypatch, mode=mode)
        assert not retry["entries"] and not retry["early_exits"]


@pytest.mark.parametrize("fields", [
    {}, {"book_received_ts": START.timestamp(), "book_ts": START.timestamp()},
    {"book_received_ts": True, "book_ts": True}, {"book_received_ts": START.timestamp()},
    {"book_received_ts": START.timestamp(), "book_ts": (START + timedelta(seconds=1)).timestamp()},
    {"book_received_ts": (START + timedelta(days=9999)).timestamp(), "book_ts": START.timestamp()},
])
def test_no_official_proof_for_unknown_or_stale_book(tmp_path, monkeypatch, fields):
    path = tmp_path / "paper.json"
    _cycle(path, monkeypatch, **{"book_verified": True, "book_ts": None, "book_received_ts": None, **fields})
    state = PredictionPaperLedger(path).state
    assert all(row.get("book_verified") is False for row in state["positions"])


def test_real_recent_calibration_veto_keeps_cash(tmp_path, monkeypatch):
    path = tmp_path / "paper.json"
    ledger = PredictionPaperLedger(path)
    for i in range(20):
        end = START.replace(microsecond=0) - timedelta(hours=24 - i)
        opened = end - timedelta(seconds=150)
        ledger.state["settled"].append({
            **META, **official_evidence(i, end + timedelta(minutes=1), pillar="LEGACY_5M"),
            "event_cluster": f"cluster-{i}", "cluster_id": i,
            "side": "YES", "market_id": f"m-{i}", "event_id": f"e-{i}",
            "condition_id": f"c-{i}", "resolution_verified": True, "resolution_received_utc": end.isoformat(),
            "entry_mode": "AUTO_PILOT", "strategy_pillar": "LEGACY_5M",
            "resolution_method": "POLYMARKET_GAMMA_OFFICIAL", "settlement_type": "BINARY_EXPIRY",
            "opened_utc": opened.isoformat(), "end_date": end.isoformat(),
            "settled_utc": (end + timedelta(minutes=1)).isoformat(), "expiry_outcome_won": True,
            "book_ts": opened.timestamp(), "book_received_ts": opened.timestamp(), "book_verified": True,
            "model_brier": 0.36, "market_brier": 0.25,
            "calibrated_prob_side": 0.4, "raw_model_prob_side": 0.4, "mid_market_prob_side": 0.5,
        })
    ledger.save()
    out = _cycle(path, monkeypatch)
    assert out["brier_guard"]["circuit_breaker_tripped"]
    assert out["status"]["brier_kelly_mult"] == 0.
    assert not out["entries"] and PredictionPaperLedger(path).state["cash_usd"] == 1000.0


def test_void_profit_does_not_count_as_a_won_event(tmp_path):
    ledger = PredictionPaperLedger(tmp_path / "paper.json")
    assert ledger.place_paper_bet(market_id="m", question="合成事件", side="YES", entry_prob=0.25,
                                  calibrated_prob_side=0.8, now=START, extra_meta=META, stake_usd=10.)["ok"]
    client = _client(outcome_yes_won=None, is_void=True, payout_yes=0.5)
    pricer.auto_settle_expired_crypto_bets(ledger, now=NOW, client=client)
    assert ledger.state["realized_pnl_usd"] > 0 and ledger.state["win_count"] == 0


def test_expired_shadow_not_recorded_when_seconds_field_lags(tmp_path, monkeypatch):
    result = _cycle(tmp_path / "paper.json", monkeypatch, mode="route_a_multi_alpha", now=END)
    assert not result["shadow_entries"]
