"""嘉信线上美股订单佣金的历史费率。"""

from datetime import date


def online_us_equity_commission(execution_date: date) -> float:
    """返回指定成交日每笔线上交易所挂牌美股基础佣金（美元），不含场外股、行业费和滑点。"""
    if execution_date < date(2017, 2, 3):
        return 8.95
    if execution_date < date(2017, 3, 3):
        return 6.95
    if execution_date < date(2019, 10, 7):
        return 4.95
    return 0.0


def sec_section31_rate_per_million(execution_date: date) -> float:
    """返回卖出交易对应的 SEC 第31条规则费参考费率（美元/百万美元）。"""
    schedule = (
        (date(2016, 1, 1), 21.80),
        (date(2017, 7, 4), 23.10),
        (date(2018, 5, 22), 13.00),
        (date(2019, 4, 16), 20.70),
        (date(2020, 2, 18), 22.10),
        (date(2021, 2, 25), 5.10),
        (date(2022, 5, 14), 22.90),
        (date(2023, 2, 27), 8.00),
        (date(2024, 5, 22), 27.80),
        (date(2025, 5, 14), 0.00),
        (date(2026, 4, 4), 20.60),
    )
    for effective_date, rate in reversed(schedule):
        if execution_date >= effective_date:
            return rate
    return schedule[0][1]


def sec_section31_fee_reference(execution_date: date, sale_notional: float) -> float:
    """按 SEC 公布费率估算卖出规则费；不能视为嘉信客户实际 Industry Fee。"""
    return max(0.0, sale_notional) * sec_section31_rate_per_million(execution_date) / 1_000_000


def finra_taf_equity_sale_fee(execution_date: date, shares: float) -> float:
    """估算卖出股票的 FINRA TAF；按每笔订单封顶，2026 年第四季度费率为零。"""
    if shares <= 0 or date(2026, 10, 1) <= execution_date < date(2027, 1, 1):
        return 0.0
    if execution_date < date(2022, 1, 1):
        rate, cap = 0.000119, 5.95
    elif execution_date < date(2023, 1, 1):
        rate, cap = 0.000130, 6.49
    elif execution_date < date(2024, 1, 1):
        rate, cap = 0.000145, 7.27
    elif execution_date < date(2026, 1, 1):
        rate, cap = 0.000166, 8.30
    else:
        rate, cap = 0.000195, 9.79
    return min(shares * rate, cap)


def estimated_online_equity_order_fees(
    execution_date: date, side: str, notional: float, shares: float
) -> dict[str, float]:
    """估算线上普通股单笔费用；卖出规则费仅作 SEC/FINRA 费率参考。"""
    if side not in {"buy", "sell"}:
        raise ValueError("side 必须为 buy 或 sell")
    commission = online_us_equity_commission(execution_date)
    sec_reference = (
        sec_section31_fee_reference(execution_date, notional) if side == "sell" else 0.0
    )
    taf_reference = (
        finra_taf_equity_sale_fee(execution_date, shares) if side == "sell" else 0.0
    )
    return {
        "commission": commission,
        "sec_section31_reference": sec_reference,
        "finra_taf_reference": taf_reference,
        "total_estimated": commission + sec_reference + taf_reference,
    }
