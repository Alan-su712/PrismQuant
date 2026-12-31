"""预测市场模拟压力参数。费用按成交份额计算，不能据此宣称已核验实际费率。"""
from __future__ import annotations

from decimal import Decimal, DecimalException, ROUND_DOWN, ROUND_HALF_UP

STRESS_COEFFICIENT = 0.0625
_SHARE = Decimal("0.0001")
_USD = Decimal("0.00001")
_RATE = Decimal(str(STRESS_COEFFICIENT))


def fee_assumption(include_fees: bool) -> dict:
    return {
        "fee_source": "SIMULATED_STRESS" if include_fees else "SIMULATED_NO_FEES",
        "fee_verified": False,
        "fee_coefficient": STRESS_COEFFICIENT if include_fees else 0.0,
    }


def per_share_fee(price: float, coefficient: float = STRESS_COEFFICIENT) -> float:
    """每份合约的模拟费用，单位美元。研究接口兼容边界概率。"""
    try:
        p, rate = Decimal(str(price)), Decimal(str(coefficient))
        if 0 < p < 1 and 0 <= rate < 1:
            return float(rate * p * (1 - p))
    except DecimalException:
        pass
    return 0.0


def _charge(shares: Decimal, unit_fee: Decimal) -> Decimal:
    return (shares * unit_fee).quantize(_USD, rounding=ROUND_HALF_UP)


def trade_fee_usd(shares: float, price: float, coefficient: float = STRESS_COEFFICIENT) -> float:
    """每个成交档位只舍入一次。"""
    return float(_charge(Decimal(str(shares)), Decimal(str(per_share_fee(price, coefficient)))))


def _affordable(cash: Decimal, price: Decimal, unit_fee: Decimal) -> Decimal:
    # 费用最小单位大于低价合约的份额步长成本，直接反除后四舍五入可能透支。
    lo, hi = 0, int(cash / price / _SHARE) + 1
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        q = mid * _SHARE
        if q * price + _charge(q, unit_fee) <= cash:
            lo = mid
        else:
            hi = mid
    return lo * _SHARE


def _fill(amount, levels, *, buy: bool, gas_usd: float, include_fees: bool) -> dict | None:
    """买入按总预算，卖出按持有份额。只返回足量、方向正确的可见档位成交。"""
    try:
        left = Decimal(str(amount))
        gas = Decimal(str(gas_usd)) if include_fees else Decimal(0)
        if not left.is_finite() or not 0 <= gas < left:
            return None
        left -= gas
        shares = fees = notional = Decimal(0)
        consumed = []
        first = last = None
        result = None
        for level in levels:
            price, size = Decimal(str(level["price"])), Decimal(str(level["size"]))
            if not (0 < price < 1 and size.is_finite() and size > 0):
                return None
            if last is not None and (price <= last if buy else price >= last):
                return None
            first = first or price
            last = price
            if result is not None:
                # 成交量已足，剩余档位仍须同向有序且有效。
                continue
            unit = _RATE * price * (1 - price) if include_fees else Decimal(0)
            target = _affordable(left, price, unit) if buy else left
            qty = min(target, size.quantize(_SHARE, rounding=ROUND_DOWN) if buy else size)
            fee = _charge(qty, unit)
            if not buy:
                # 只携带已使用的价量供账本复算，禁止将该临时明细写入记录或回执。
                consumed.append({"price": float(price), "size": float(qty)})
            shares += qty
            fees += fee
            notional += qty * price
            left -= qty * price + fee if buy else qty
            if qty == target and shares:
                vwap = notional / shares
                result = {
                    "shares": float(shares), "fee_usd": float(fees), "net_stake_usd": float(notional),
                    "vwap_price": float(vwap), "slippage_bps": float(abs(vwap - first) * 10000 / first),
                    **({"_levels": consumed} if not buy else {}),
                }
        return result
    except (DecimalException, KeyError, TypeError, ValueError, OverflowError):
        return None


def buy_from_asks(budget_usd, asks, gas_usd=0.0, include_fees=True) -> dict | None:
    return _fill(budget_usd, asks, buy=True, gas_usd=gas_usd, include_fees=include_fees)


def sell_to_bids(shares, bids, include_fees=True) -> dict | None:
    return _fill(shares, bids, buy=False, gas_usd=0.0, include_fees=include_fees)


def buy_with_budget(budget_usd, price, gas_usd=0.0, include_fees=True) -> tuple[float, float, float] | None:
    """单价模拟无需推测档位深度，仍按相同预算和费用精度核算。"""
    try:
        qty = Decimal(str(budget_usd)) / Decimal(str(price))
    except DecimalException:
        return None
    fill = buy_from_asks(budget_usd, [{"price": price, "size": qty}], gas_usd, include_fees)
    if not fill:
        return None
    return fill["shares"], fill["fee_usd"], fill["net_stake_usd"]
