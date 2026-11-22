"""美股期权 Black-Scholes 定价、经验看跌偏度曲面（Skew）与嘉信期权成本模型。

用于：
1. 历史参数化波动率曲面仿真回测（H28/H29，明确标注非 OPRA 逐笔实盘期权链）；
2. 实时期权链特征校验与限定风险价差（Vertical Credit Spread）最大亏损/盈亏比核算。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

SCHWAB_FEE_PER_CONTRACT = 0.65
DEFAULT_PUT_SKEW_SLOPE = 0.35
DEFAULT_HALF_SPREAD_PCT = 0.04
MIN_HALF_SPREAD_USD = 0.02


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def skew_iv(
    atm_iv: float,
    spot: float,
    strike: float,
    t_years: float,
    skew_slope: float = DEFAULT_PUT_SKEW_SLOPE,
) -> float:
    """经验美股指数看跌偏度曲面：OTM 看跌期权隐含波动率高于 ATM（VIX）。"""
    base = max(0.05, float(atm_iv))
    if spot <= 0 or strike <= 0:
        return base
    otm_log = max(0.0, math.log(spot / strike))
    scale = math.sqrt(max(t_years, 1.0 / 252.0))
    mult = 1.0 + skew_slope * (otm_log / scale)
    return max(0.5 * base, min(2.5 * base, base * mult))


def bs_put_price(spot: float, strike: float, t_years: float, r: float, sigma: float) -> float:
    """欧式看跌期权 Black-Scholes 理论价（每股美元）。"""
    if t_years <= 1e-9 or sigma <= 1e-9:
        return max(0.0, strike - spot)
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (r + 0.5 * sigma * sigma) * t_years) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t
    return max(0.0, strike * math.exp(-r * t_years) * _norm_cdf(-d2) - spot * _norm_cdf(-d1))


def bs_call_price(spot: float, strike: float, t_years: float, r: float, sigma: float) -> float:
    """欧式看涨期权 Black-Scholes 理论价（每股美元）。"""
    if t_years <= 1e-9 or sigma <= 1e-9:
        return max(0.0, spot - strike)
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (r + 0.5 * sigma * sigma) * t_years) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t
    return max(0.0, spot * _norm_cdf(d1) - strike * math.exp(-r * t_years) * _norm_cdf(d2))


def bs_put_delta(spot: float, strike: float, t_years: float, r: float, sigma: float) -> float:
    """欧式看跌期权 Delta（位于 [-1, 0]）。"""
    if t_years <= 1e-9 or sigma <= 1e-9:
        return -1.0 if spot < strike else 0.0
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (r + 0.5 * sigma * sigma) * t_years) / (sigma * sqrt_t)
    return _norm_cdf(d1) - 1.0


def find_put_strike_by_delta(
    spot: float,
    atm_iv: float,
    t_years: float,
    r: float = 0.02,
    target_abs_delta: float = 0.20,
    strike_step: float = 1.0,
    skew_slope: float = DEFAULT_PUT_SKEW_SLOPE,
) -> float:
    """按目标看跌 |Delta| 二分求解行权价（含偏度曲面，按 strike_step 取整）。"""
    lo, hi = spot * 0.50, spot * 1.02
    for _ in range(40):
        mid = 0.5 * (lo + hi)
        iv = skew_iv(atm_iv, spot, mid, t_years, skew_slope=skew_slope)
        abs_d = abs(bs_put_delta(spot, mid, t_years, r, iv))
        if abs_d < target_abs_delta:
            lo = mid
        else:
            hi = mid
    raw = 0.5 * (lo + hi)
    if strike_step > 0:
        return max(strike_step, round(raw / strike_step) * strike_step)
    return raw


def half_spread(mid_price: float, half_spread_pct: float = DEFAULT_HALF_SPREAD_PCT) -> float:
    """现实单边买卖价差滑点（每股美元）。"""
    if mid_price <= 0:
        return 0.0
    return max(MIN_HALF_SPREAD_USD, mid_price * half_spread_pct)


@dataclass(frozen=True)
class PutSpreadQuote:
    short_strike: float
    long_strike: float
    width: float
    short_mid: float
    long_mid: float
    net_credit_mid: float
    net_credit_exec: float  # 扣单边滑点后的实际开仓净权利金（每股）
    max_loss_per_share: float  # 限定最大亏损（每股，不含手续费）
    entry_fee_per_contract: float  # 嘉信双腿手续费（每张 $1.30）


def quote_put_credit_spread(
    spot: float,
    short_strike: float,
    long_strike: float,
    atm_iv: float,
    t_years: float,
    r: float = 0.02,
    skew_slope: float = DEFAULT_PUT_SKEW_SLOPE,
    half_spread_pct: float = DEFAULT_HALF_SPREAD_PCT,
    fee_per_leg: float = SCHWAB_FEE_PER_CONTRACT,
) -> PutSpreadQuote:
    """对限定风险垂直看跌信用价差（卖高行权价 Put + 买低行权价 Put）进行含偏度与滑点报价。"""
    if long_strike >= short_strike:
        raise ValueError("Put credit spread requires long_strike < short_strike")
    iv_s = skew_iv(atm_iv, spot, short_strike, t_years, skew_slope=skew_slope)
    iv_l = skew_iv(atm_iv, spot, long_strike, t_years, skew_slope=skew_slope)
    s_mid = bs_put_price(spot, short_strike, t_years, r, iv_s)
    l_mid = bs_put_price(spot, long_strike, t_years, r, iv_l)
    s_bid = max(0.0, s_mid - half_spread(s_mid, half_spread_pct))
    l_ask = l_mid + half_spread(l_mid, half_spread_pct)
    net_mid = max(0.0, s_mid - l_mid)
    net_exec = s_bid - l_ask
    width = short_strike - long_strike
    max_loss = max(0.01, width - max(0.0, net_exec))
    return PutSpreadQuote(
        short_strike=short_strike,
        long_strike=long_strike,
        width=width,
        short_mid=s_mid,
        long_mid=l_mid,
        net_credit_mid=net_mid,
        net_credit_exec=net_exec,
        max_loss_per_share=max_loss,
        entry_fee_per_contract=2.0 * fee_per_leg,
    )


def mark_put_credit_spread_close(
    spot: float,
    short_strike: float,
    long_strike: float,
    atm_iv: float,
    t_years: float,
    r: float = 0.02,
    skew_slope: float = DEFAULT_PUT_SKEW_SLOPE,
    half_spread_pct: float = DEFAULT_HALF_SPREAD_PCT,
    at_expiry: bool = False,
) -> tuple[float, float]:
    """计算平仓买回价差的（理论中间价, 含滑点实际平仓成本），每股美元。"""
    if at_expiry or t_years <= 1e-9:
        intrinsic = max(0.0, short_strike - spot) - max(0.0, long_strike - spot)
        return intrinsic, intrinsic
    iv_s = skew_iv(atm_iv, spot, short_strike, t_years, skew_slope=skew_slope)
    iv_l = skew_iv(atm_iv, spot, long_strike, t_years, skew_slope=skew_slope)
    s_mid = bs_put_price(spot, short_strike, t_years, r, iv_s)
    l_mid = bs_put_price(spot, long_strike, t_years, r, iv_l)
    mid_cost = max(0.0, s_mid - l_mid)
    s_ask = s_mid + half_spread(s_mid, half_spread_pct)
    l_bid = max(0.0, l_mid - half_spread(l_mid, half_spread_pct))
    exec_cost = max(0.0, s_ask - l_bid)
    return mid_cost, exec_cost
