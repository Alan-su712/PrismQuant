"""仅使用临时配置和账本，按确认时的合约、持仓和真实档位模拟买卖。"""

import json
from types import SimpleNamespace

import pytest

from quant_system import paths, runtime_config
from quant_system.dashboard import autopilot_orchestrator, routes_prediction_lab as routes
from quant_system.prediction import polymarket_client
from tests.quant_system.prediction_evidence import paper_book


@pytest.fixture
def market(tmp_path, monkeypatch):
    srv = SimpleNamespace(runtime_config_path=tmp_path / "config.json", secrets_path=None, kill_switch_path=tmp_path / "stop")
    runtime_config.save_runtime_config(runtime_config.UserRuntimeConfig(), srv.runtime_config_path)
    ctx = SimpleNamespace(
        ledger=tmp_path / "paper.json", scan=tmp_path / "scan.json", options=tmp_path / "options.json",
        calls=[], on_quote=None, bid=.39, ask=.40, override={},
    )
    ctx.row = {
        "venue": "polymarket", "market_id": "31", "condition_id": "c31", "event_id": "e31",
        "question": "合成事件", "end_date": "2099-01-01T00:00:00Z", "action": "BET_YES",
        "market_prob_yes": .4, "market_prob_no": .6, "calibrated_prob_yes": .45, "calibrated_prob_no": .55,
        "clob_token_yes": "yes31", "clob_token_no": "no31", "suggested_stake_usd": 12.0,
    }
    ctx.buy = {"market_id": "31", "side": "YES", "stake_usd": 12.0}
    ctx.expected = {"condition_id": "c31", "clob_token_id": "yes31"}
    ctx.scan.write_text(json.dumps({"rows": [ctx.row]}), encoding="utf-8")
    monkeypatch.setattr(paths, "PREDICTION_DERIBIT_SCAN_PATH", ctx.options)
    monkeypatch.setattr(routes, "_resolved_pred_scan_path", lambda: ctx.scan)
    monkeypatch.setattr(routes, "_resolved_pred_ledger_override", lambda: ctx.ledger)
    monkeypatch.setattr(autopilot_orchestrator, "get_autopilot_orchestrator", lambda **kw: SimpleNamespace(
        get_cached_payload=lambda *_: None,
    ))

    def fetch(token, **kwargs):
        ctx.calls.append(token)
        if ctx.on_quote is not None:
            ctx.on_quote()
        return {**paper_book(token, "c31", ctx.bid, ctx.ask), **ctx.override}

    monkeypatch.setattr(polymarket_client, "PolymarketClient", lambda: SimpleNamespace(fetch_clob_book=fetch))

    def request(action, body):
        replies = []
        handler = SimpleNamespace(_send_json=lambda data, code: replies.append((code, data)))
        handle = routes.handle_prediction_lab_get if action == "book" else routes.handle_prediction_lab_post
        assert handle(handler, srv, "/api/prediction/" + action, body)
        assert len(replies) == 1
        return replies[0]

    def opened():
        status, response = request("paper-bet", ctx.buy)
        assert status == 200 and response["ok"]
        ctx.calls.clear()
        pos = json.loads(ctx.ledger.read_bytes())["positions"][0]
        return {k: pos[k] for k in ("opened_utc", "side", "clob_token_id", "shares")}

    ctx.request, ctx.opened = request, opened
    return ctx


@pytest.mark.parametrize("side", ["YES", "NO"])
@pytest.mark.parametrize("conditional", [True, False])
def test_paper_roundtrip_keeps_confirmed_side(market, side, conditional):
    token = side.lower() + "31"
    buy = dict(market.buy, side=side)
    if conditional:
        buy["expected"] = dict(market.expected, clob_token_id=token)
    code, response = market.request("paper-bet", buy)
    assert code == 200 and response["ok"]
    pos = json.loads(market.ledger.read_bytes())["positions"][0]
    assert pos["side"] == side and pos["clob_token_id"] == token
    close = {"market_id": "31"}
    if conditional:
        close["expected"] = {k: pos[k] for k in ("opened_utc", "side", "clob_token_id", "shares")}
    code, response = market.request("close-early", close)
    assert code == 200 and response["ok"] and market.calls == [token, token]
    state = json.loads(market.ledger.read_bytes())
    assert not state["positions"] and len(state["settled"]) == 1


@pytest.mark.parametrize("endpoint", ["paper-bet", "close-early"])
@pytest.mark.parametrize("bad", [None, [], {}, "missing", "extra", "blank", "boolean", "no_market"])
def test_explicit_condition_must_be_complete_before_fetch(market, endpoint, bad):
    body = dict(market.buy) if endpoint == "paper-bet" else {"market_id": "31"}
    expected = market.expected if endpoint == "paper-bet" else market.opened()
    if bad == "missing":
        expected.pop("clob_token_id")
    elif bad == "extra":
        expected["extra"] = 1
    elif bad in ("blank", "boolean"):
        expected["clob_token_id"] = " " if bad == "blank" else True
    elif bad == "no_market":
        body.pop("market_id")
    else:
        expected = bad
    before = market.ledger.read_bytes() if market.ledger.exists() else None
    code, result = market.request(endpoint, dict(body, expected=expected))
    assert code == 400 and not result["ok"] and not market.calls
    assert (market.ledger.read_bytes() if market.ledger.exists() else None) == before


@pytest.mark.parametrize("value", [True, 0, -1, "2", float("inf"), float("nan")])
def test_conditional_close_requires_finite_positive_shares(market, value):
    expected = dict(market.opened(), shares=value)
    code, _ = market.request("close-early", {"market_id": "31", "expected": expected})
    assert code == 400 and not market.calls


@pytest.mark.parametrize("key", ["condition_id", "clob_token_id"])
def test_conditional_bet_refuses_different_contract_before_fetch(market, key):
    expected = dict(market.expected, **{key: "other"})
    code, _ = market.request("paper-bet", dict(market.buy, expected=expected))
    assert code == 409 and not market.calls and not market.ledger.exists()


@pytest.mark.parametrize("key", ["opened_utc", "side", "clob_token_id", "shares", "gone"])
def test_conditional_close_refuses_different_holding_before_fetch(market, key):
    expected = market.opened()
    if key == "gone":
        market.ledger.unlink()
    else:
        expected[key] = {"side": "NO", "shares": expected["shares"] + 1}.get(key, "other")
    code, _ = market.request("close-early", {"market_id": "31", "expected": expected})
    assert code == 409 and not market.calls


@pytest.mark.parametrize("change", ["side", "gone", "duplicate", "boolean"])
def test_position_changes_while_waiting_for_exit_quote(market, change):
    expected = market.opened()
    state = json.loads(market.ledger.read_bytes())
    if change == "side":
        state["positions"][0]["side"] = "NO"
    elif change == "boolean":
        expected["shares"] = state["positions"][0]["shares"] = 1.0
        market.ledger.write_text(json.dumps(state), encoding="utf-8")
        state["positions"][0]["shares"] = True
    elif change == "gone":
        state["positions"].clear()
    else:
        state["positions"].append(dict(state["positions"][0]))
    market.on_quote = lambda: market.ledger.write_text(json.dumps(state), encoding="utf-8")
    code, result = market.request("close-early", {"market_id": "31", "expected": expected})
    assert code == 409 and not result["ok"] and market.calls == ["yes31"]
    assert json.loads(market.ledger.read_bytes()) == state


@pytest.mark.parametrize("target", ["scan", "ledger"])
def test_source_changes_while_waiting_for_entry_quote(market, target):
    if target == "scan":
        doc = {"rows": [dict(market.row, condition_id="other")]}
    else:
        doc = {"venue": "polymarket_paper", "cash_usd": 400.0, "positions": [], "settled": []}
    market.on_quote = lambda: getattr(market, target).write_text(json.dumps(doc), encoding="utf-8")
    code, result = market.request("paper-bet", dict(market.buy, expected=market.expected))
    assert code == 409 and not result["ok"] and market.calls == ["yes31"]
    assert (json.loads(market.ledger.read_bytes()) if market.ledger.exists() else None) == (doc if target == "ledger" else None)


def test_final_entry_commit_rechecks_market_after_ledger_lock(market, monkeypatch):
    from quant_system.prediction import prediction_ledger

    original = prediction_ledger.atomic_write_json
    observed = []

    def replace_market(path, data, **kwargs):
        if path == market.ledger:
            observed.append(path)
            other = dict(market.row, clob_token_yes="other")
            market.scan.write_text(json.dumps({"rows": [other]}), encoding="utf-8")
        return original(path, data, **kwargs)

    monkeypatch.setattr(prediction_ledger, "atomic_write_json", replace_market)
    code, result = market.request("paper-bet", dict(market.buy, expected=market.expected))
    assert code == 409 and not result["ok"] and observed
    assert market.calls == ["yes31"] and not market.ledger.exists()


@pytest.mark.parametrize("endpoint", ["paper-bet", "close-early"])
@pytest.mark.parametrize("when", ["quote", "replace"])
@pytest.mark.parametrize("change", ["venue", "revision", "capital", "gone", "live", "kill"])
def test_paper_permission_is_rechecked_before_replace(tmp_path, monkeypatch, market, endpoint, when, change):
    from quant_system.prediction import prediction_ledger

    config = tmp_path / "config.json"
    body = dict(market.buy, expected=market.expected) if endpoint == "paper-bet" else {"market_id": "31", "expected": market.opened()}
    before = market.ledger.read_bytes() if market.ledger.exists() else None

    def withdraw():
        if change == "kill":
            (tmp_path / "stop").touch()
            return
        if change == "gone":
            config.unlink()
            return
        # 只修改合成配置的相关字段，模拟外部程序替换文件时沿用旧时间戳。
        data = json.loads(config.read_bytes())
        if change == "venue":
            venue = "schwab" if data["venue"] != "schwab" else "binance"
            data.update(venue=venue, market_track=runtime_config.VENUE_PRESETS[venue]["market_track"])
        elif change == "revision":
            data["updated_at"] = "2099-01-01T00:00:00Z"
        elif change == "capital":
            data["prediction_paper_capital_usd"] += 1
        else:
            data["execution_mode"] = "live"
        config.write_text(json.dumps(data), encoding="utf-8")

    if when == "quote":
        market.on_quote = withdraw
    else:
        original = prediction_ledger.atomic_write_json

        def before_replace(path, data, **kwargs):
            if path == market.ledger:
                withdraw()
            return original(path, data, **kwargs)

        monkeypatch.setattr(prediction_ledger, "atomic_write_json", before_replace)
    code, result = market.request(endpoint, body)
    assert code == 409 and not result["ok"] and market.calls == ["yes31"]
    assert (market.ledger.read_bytes() if market.ledger.exists() else None) == before


def test_no_config_yet_still_allows_paper_roundtrip(tmp_path, market):
    config = tmp_path / "config.json"
    config.unlink()
    expected = market.opened()
    code, result = market.request("close-early", {"market_id": "31", "expected": expected})
    assert code == 200 and result["ok"] and not config.exists()


@pytest.mark.parametrize("endpoint", ["paper-bet", "close-early"])
def test_disabled_paper_authority_never_starts_quote(tmp_path, market, endpoint):
    body = dict(market.buy, expected=market.expected) if endpoint == "paper-bet" else {"market_id": "31", "expected": market.opened()}
    (tmp_path / "stop").touch()
    code, result = market.request(endpoint, body)
    assert code == 409 and not result["ok"] and not market.calls
