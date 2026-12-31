from types import SimpleNamespace

import pytest

from quant_system.dashboard.routes_trading_settings import TRADING_POST_PATHS, handle_trading_post


@pytest.mark.parametrize("code, passed", [
    ("def compute_target_weights(bars, held):\n    return {}", True),
    ("def bad(:", False),
    ("def compute_target_weights(bars, held):\n    return bars.shift(-1)", False),
])
def test_read_only_strategy_check(code, passed, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = "/api/strategies/custom/check"
    replies = []
    handler = SimpleNamespace(_send_json=lambda data, status=200: replies.append(data))
    assert path in TRADING_POST_PATHS
    assert handle_trading_post(handler, SimpleNamespace(), path, {"code": code})
    assert replies[0]["ok"] is passed
    assert len(replies[0]["checks"]) == 5
    assert bool(replies[0]["violations"]) != passed
    assert not list(tmp_path.iterdir())
