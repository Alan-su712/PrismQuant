"""离线合成到期记录，盘口在开仓前一秒可见，到期十二秒后正式入账。"""

import time
from datetime import datetime, timedelta, timezone


def paper_book(token, condition, bid, ask, size=100.):
    # 合成盘口模拟毫秒级收件，向下截断，避免微秒换算把测试报价移到决策之后。
    stamp = int(time.time() * 1000) / 1000
    return {
        "token_id": token, "market": condition, "book_source": "CLOB_L2",
        "book_verified": True, "book_ts": stamp, "book_received_ts": stamp,
        "best_bid": bid, "best_ask": ask, "bids": [{"price": bid, "size": size}],
        "asks": [{"price": ask, "size": size}],
    }


def short_proof(decision):
    stamp = decision.timestamp()
    close_ms = int(stamp // 60) * 60_000 - 1
    return {
        "decision_ts": stamp, "observed_ts": stamp - 1, "event_verified": True,
        "price_verified": True, "price_source": "BINANCE_SPOT", "price_close_ms": close_ms,
        "price_received_ms": close_ms + 1,
    }


def maker_frame(second, *, mid="m", symbol="BTCUSDT", bid=0.49, ask=0.51, size=100.0, prob=0.80):
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    when = start + timedelta(seconds=second)
    stamp = when.timestamp()
    return {
        "market_id": mid, "condition_id": "c-" + mid, "event_id": "e-" + mid,
        "venue": "polymarket", "clob_token_yes": "up-" + mid, "clob_token_no": "down-" + mid,
        "_ts_utc": when.isoformat(), "event_start_utc": start.isoformat(),
        "end_date": (start + timedelta(seconds=300)).isoformat(),
        "is_crypto_short": True, "book_source": "CLOB_L2", "underlying_symbol": symbol,
        "seconds_to_expiry": 300 - second, "short_interval_sec": 300,
        "spot_price": 1700.0, "window_open_price": 1700.0, "sigma_1m_pct": 0.15,
        "market_prob_yes": (bid+ask)/2, "calibrated_prob_yes": prob,
        "clob_best_bid_yes": bid, "clob_best_ask_yes": ask,
        "clob_book_yes": {
            "book_verified": True, "book_source": "CLOB_L2", "market": "c-" + mid,
            "book_ts": stamp-.25, "book_received_ts": stamp-.125, "token_id": "up-" + mid,
            "bids": [{"price": bid, "size": 100.0}], "asks": [{"price": ask, "size": size}],
            "best_bid": bid, "best_ask": ask,
        },
        **short_proof(when),
    }


def official_evidence(i: int, settled: datetime, *, pillar: str = "DERIBIT_SURFACE", won: bool = True,
                      price: float = .51):
    from quant_system.prediction.fee_model import buy_from_asks, fee_assumption

    fill = buy_from_asks(10., [{"price": price, "size": 100.}], .02)
    payout = round(fill["shares"], 2) if won else 0.
    opened = settled - timedelta(minutes=5)
    end = settled - timedelta(seconds=12)
    extra = {}
    if pillar == "LEGACY_5M":
        end = datetime.fromtimestamp(end.timestamp() // 300 * 300, tz=timezone.utc)
        opened = end - timedelta(seconds=150)
        extra = {
            **short_proof(opened), "is_crypto_short": True, "short_interval_sec": 300,
            "event_start_utc": (end-timedelta(seconds=300)).isoformat(),
        }
    return {
        **extra,
        "side": "YES", "clob_token_yes": f"up-{i}", "clob_token_no": f"down-{i}", "clob_token_id": f"up-{i}",
        "execution_verified": True, "execution_side": "YES", "execution_stake_usd": 10.,
        "stake_usd": 10., "execution_price": price, "entry_prob": price, **fee_assumption(True),
        "shares": fill["shares"], "net_stake_usd": fill["net_stake_usd"], "gas_usd": .02,
        "fee_usd": fill["fee_usd"], "payout_usd": payout, "pnl_usd": round(payout-10., 2),
        "entry_slippage_bps": fill["slippage_bps"], "fee_rate": fill["fee_usd"] / fill["net_stake_usd"],
        "fee_per_share_usd": fill["fee_usd"] / fill["shares"],
        "market_id": f"market-{i}", "event_id": f"event-{i}", "condition_id": f"condition-{i}",
        "strategy_pillar": pillar, "entry_mode": "AUTO_PILOT" if pillar == "LEGACY_5M" else pillar,
        "venue": "polymarket", "book_source": "CLOB_L2", "book_verified": True,
        "book_ts": opened.timestamp() - 2.0, "book_received_ts": opened.timestamp() - 1.0,
        "settlement_type": "BINARY_EXPIRY", "resolution_method": "POLYMARKET_GAMMA_OFFICIAL",
        "resolution_verified": True, "resolution_received_utc": settled.isoformat(),
        "expiry_outcome_won": won, "opened_utc": opened.isoformat(),
        "end_date": end.isoformat(), "settled_utc": settled.isoformat(),
    }
