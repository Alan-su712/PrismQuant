"""币安预测只读盘口。事件、子市场和结果代币必须在同一份详情中匹配。"""

import time
from typing import Any

from quant_system.prediction.polymarket_client import _book_levels


def _id(value):
    return type(value) in (str, int) and str(value).isascii() and str(value).isdecimal() and 0 < len(str(value)) <= 20 and int(value) > 0


def _outcomes(market):
    outcomes = market.get("outcomes") or []
    if not isinstance(outcomes, list) or any(not isinstance(o, dict) or not isinstance(o.get("name"), str) for o in outcomes):
        return {}
    names = {o["name"].upper(): o for o in outcomes}
    if len(names) != len(outcomes):
        return {}
    if set(names) == {"UP", "DOWN"}:
        return {"YES": names["UP"], "NO": names["DOWN"]}
    return names if names.keys() <= {"YES", "NO"} else {}


def read_depth(client: Any, qs: dict) -> dict:
    if not client.has_credentials():
        return {"ok": False, "code": "NO_CREDENTIALS"}
    if not qs:
        result = client._signed_get("/sapi/v1/w3w/wallet/prediction/market/list", {"limit": 80})
        rows = []
        for topic in result["marketTopics"]:
            if topic.get("vendor", "").lower() != "predict_fun" or not _id(topic.get("marketTopicId")):
                continue
            for market in topic.get("markets", []):
                if market.get("tradingStatus") == "OPEN" and _id(market.get("marketId")):
                    sides = _outcomes(market)
                    if market.get("outcomes") and len(sides) != 2:
                        continue
                    row = {"topic": str(topic["marketTopicId"]), "market": str(market["marketId"]),
                           "title": str(market.get("question") or topic.get("question") or topic.get("title") or market["marketId"])[:220]}
                    if sides:
                        row.update(directional=sides["YES"]["name"].upper() == "UP",
                                   symbol=str(topic.get("symbol") or "")[:32],
                                   start=topic.get("startDate"), end=topic.get("endDate"),
                                   chance=sides["YES"].get("chance"))
                    rows.append(row)
        return {"ok": True, "markets": rows}
    if set(qs) != {"topic", "market", "side"} or any(len(v) != 1 for v in qs.values()):
        raise ValueError
    topic, market, side = (qs[k][0] for k in ("topic", "market", "side"))
    if not _id(topic) or not _id(market) or side not in ("YES", "NO"):
        raise ValueError
    detail = client._signed_get("/sapi/v1/w3w/wallet/prediction/market/detail", {"marketTopicId": topic})
    if str(detail.get("marketTopicId")) != topic or detail["vendor"].lower() != "predict_fun":
        raise ValueError
    contract, = [m for m in detail["markets"] if str(m["marketId"]) == market]
    if contract.get("tradingStatus") != "OPEN":
        return {"ok": False, "code": "CLOSED"}
    outcome = _outcomes(contract).get(side)
    if not outcome:
        return {"ok": False, "code": "UNVERIFIED"}
    token = outcome["tokenId"]
    if not isinstance(token, str) or not token or len(token) > 128 or not token.isascii() or not token.isdecimal():
        raise ValueError
    book = client._signed_get("/sapi/v1/w3w/wallet/prediction/order-book",
                              {"vendor": "predict_fun", "marketId": market, "tokenId": token})
    offset = getattr(client, "_time_offset_ms", 0)
    timestamp = book["timestamp"] - (offset if type(offset) is int else 0)
    if (book["tokenId"] != token or book["outcome"].upper() != outcome["name"].upper() or str(book.get("marketId", market)) != market
            or type(book["timestamp"]) is not int or not 0 <= time.time() * 1000 - timestamp <= 5000):
        return {"ok": False, "code": "UNVERIFIED"}
    bids = _book_levels(book["bids"], reverse=True)
    asks = _book_levels(book["asks"], reverse=False)
    if not bids or not asks or bids[0][0] >= asks[0][0]:
        return {"ok": False, "code": "NO_DEPTH"}
    return {"ok": True, "market": market, "topic": topic, "side": side, "token": token, "timestamp": timestamp, "outcome": outcome["name"],
            "bid": bids[0][0], "ask": asks[0][0], "bid_size": bids[0][1], "ask_size": asks[0][1]}
