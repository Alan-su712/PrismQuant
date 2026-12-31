"""仅供离线模拟的同一事件身份和逐腿终局回执。"""
from quant_system.prediction.polymarket_client import _GammaReceipt


def synthetic_legs(prices: dict[str, float], expiry: str, side: str = "YES") -> list[dict]:
    return [
        {"market_id": key, "side": side, "ask_price": price, "end_date": expiry,
         "venue": "polymarket", "event_id": "event", "condition_id": f"c-{key}",
         "outcome_yes": "Yes", "outcome_no": "No", "clob_token_yes": f"{key}-y", "clob_token_no": f"{key}-n",
         "resolution_source": "合成裁决源"}
        for key, price in prices.items()
    ]


def synthetic_verdicts(legs: list[dict], received) -> dict:
    return {
        leg["market_id"]: _GammaReceipt({
            **{key: leg[key] for key in ("market_id", "event_id", "condition_id", "end_date", "clob_token_yes",
                                          "clob_token_no", "outcome_yes", "outcome_no", "resolution_source")},
            "closed": True, "resolved": True, "closed_utc": leg["end_date"], "received_utc": received.isoformat(),
            "is_void": False, "payout_yes": float(i == 0), "outcome_yes_won": i == 0,
            "outcome_prices": [float(i == 0), float(i != 0)],
        }) for i, leg in enumerate(legs)
    }
