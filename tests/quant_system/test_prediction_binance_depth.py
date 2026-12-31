import time
from unittest.mock import Mock

import pytest

from quant_system.prediction.binance_depth import read_depth


@pytest.mark.parametrize("side,name", [("YES", "Up"), ("NO", "Down")])
def test_direction(side, name):
    client = Mock()
    market = {"marketId": 12, "tradingStatus": "OPEN", "outcomes": [
        {"name": "Down", "tokenId": "7", "chance": .3}, {"name": "Up", "tokenId": "8", "chance": .7}]}
    topic = {"marketTopicId": 5, "vendor": "predict_fun", "title": "BTC", "markets": [market]}
    token = "8" if side == "YES" else "7"
    client._signed_get.side_effect = [{"marketTopics": [topic]}, topic,
        {"outcome": name, "tokenId": token, "timestamp": int(time.time()*1000),
         "bids": [["0.42", "1"]], "asks": [["0.45", "3"]]}]
    row = read_depth(client, {})["markets"][0]
    assert row["directional"] and row["chance"] == .7
    result = read_depth(client, {"topic": ["5"], "market": ["12"], "side": [side]})
    assert result["ok"] and result["token"] == token and result["side"] == side


def test_list_open_only():
    client = Mock()
    client._signed_get.return_value = {"marketTopics": [{"marketTopicId": 5, "vendor": "PREDICT_FUN",
        "markets": [{"marketId": 12, "tradingStatus": "OPEN", "question": "测试"},
                    {"marketId": 14, "tradingStatus": "OPEN", "outcomes": [{"name": None}]},
                    {"marketId": 13, "tradingStatus": "CLOSED"}]}]}
    assert read_depth(client, {})["markets"] == [{"topic": "5", "market": "12", "title": "测试"}]


@pytest.mark.parametrize("patch", [{}, {"tokenId": "9"}, {"timestamp": 1}, {"outcome": "NO"}, {"bids": []}])
def test_bind_outcome_and_time(patch):
    client = Mock()
    client._signed_get.side_effect = [
        {"marketTopicId": 5, "vendor": "PREDICT_FUN", "markets": [{"marketId": 12, "tradingStatus": "OPEN",
         "outcomes": [{"name": "YES", "tokenId": "543"}]}]},
        {"tokenId": "543", "outcome": "YES", "timestamp": int(time.time()*1000),
         "bids": [{"price": "0.52", "size": "100"}], "asks": [{"price": "0.53", "size": "200"}], **patch}]
    res = read_depth(client, {"topic": ["5"], "market": ["12"], "side": ["YES"]})
    assert res["ok"] == (not patch)
    assert client._signed_get.call_args.args[1] == {"vendor": "predict_fun", "marketId": "12", "tokenId": "543"}
    if not patch:
        assert res["bid"] == .52 and res["ask"] == .53
