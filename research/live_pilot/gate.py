"""100 美元占位账户的风控门禁。

常量在代码里，不读取策略配置。本模块没有网络调用，也没有下单函数。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from types import MappingProxyType

# 本阶段写死。提高金额只能先改 RUNBOOK 里的上限，再改这里。
_LIMITS = MappingProxyType({
    "stage_cap_usd": "100",
    "max_orders_per_day": 2,
    "max_limit_deviation": "0.01",
    "circuit_breaker_default": "停止",
    "live_send_enabled": False,
    "order_quantity": 1,
    "refresh_reminder_seconds": 86400,
})

FROZEN_PROMOTION = (
    "进入下一阶段需同时满足，连续 4 周：订单与预期逐笔一致；对账零差异；"
    "熔断在实盘环境下至少演练 1 次且有效；至少完成 1 次 7 天重登；"
    "无任何未预期的订单或持仓。",
    "金额不因盈亏提高。提高金额的唯一条件是存在一个已通过登记与自查的策略，"
    "并在 RUNBOOK 写明新的金额上限。没有这样的策略，金额保持不变。",
    "占位仓位不是策略。自买入成交日起满 7 个日历日后的下一交易日，"
    "用限价单卖出这 1 股。未满 7 日继续持有，不因盈亏卖出，也不加仓。"
    "卖出后若仍无已通过登记与自查的策略，不再买入。",
)

# v2 另建。上面的 FROZEN_PROMOTION 保持原文。
FROZEN_PROMOTION_V2_EFFECTIVE_AT = "2026-11-09 17:15:23 +08:00"
FROZEN_PROMOTION_V2_REASON = (
    "替换 v1 的原因：连续 4 周与第 7 天卖出冲突；"
    "7 天重登与网页手动下单不是同一件事；"
    "实盘熔断演练没有对应流程。"
)
FROZEN_PROMOTION_V2 = (
    "生效时间：2026-11-09 17:15:23 +08:00。此前没有本试点的任何订单。",
    "a. 占位仓位：买入 1 股后持有至少 4 周，不在第 7 天卖出，期间不加仓；4 周后是否卖出另行决定，不因盈亏。",
    "b. 每周一次只读对账，连续 4 周逐笔一致、零差异。",
    "c. 4 周内至少一次 7 天重登，由只读工具触发并记录成败。",
    "d. 实盘熔断演练：当前没有发送口，标为“发送口存在后适用”，不计入本阶段通过标准。",
    "e. 无未预期订单或持仓。",
    "f. 金额规则与 v1 相同：不因盈亏提高；提高的唯一条件是存在已通过登记与自查的策略。",
)

# v2.1 只澄清口径。上面的 V1 与 V2 原文不动。
FROZEN_PROMOTION_V2_1_REASON = "替换 V2 的原因：尚无订单，仅澄清口径。"
FROZEN_PROMOTION_V2_1 = (
    "a. 4 周起点为买入成交日。",
    "b. 漏掉一周对账记为该周失败，连续计数归零重来；补做的对账不抵消。",
    "c. “逐笔一致”指与下单前预期状态一致。",
    "d. 通过后的含义：仅允许“开始设计受限发送口”，不提高金额，不构成策略验证。",
    "e. 其余条款不变，d 条（实盘熔断演练）仍不计入本阶段。",
)

REAUTH_GUIDE = (
    "refresh token 已失效。请你本人在终端运行 python console/connect_schwab.py，"
    "在嘉信页面重新授权。不要把密钥或令牌写入代码、配置、日志、git 或报告。"
    "助手不得代跑这条命令。该脚本授权后会请求 SPY 日线并只打印根数；"
    "不要把行情数值抄进研究记录。"
)


class PilotRefused(RuntimeError):
    """门禁拒绝。不是券商拒单。"""


def limit(name: str):
    return _LIMITS[name]


def stage_cap() -> Decimal:
    return Decimal(limit("stage_cap_usd"))


def require_identity(account_hash: str, symbol: str) -> None:
    if account_hash is None or not str(account_hash).strip():
        raise PilotRefused("拒绝运行：账户白名单为空。")
    if symbol is None or not str(symbol).strip():
        raise PilotRefused("拒绝运行：占位标的为空。")


def mask_account(account_hash: str) -> str:
    text = str(account_hash or "").strip()
    if len(text) < 4:
        return "****"
    return "****" + text[-4:]


def check_whitelist(allowed_hash: str, seen_hash: str, positions: list) -> str:
    require_identity(allowed_hash, "SET")
    if seen_hash != str(allowed_hash).strip():
        raise PilotRefused("拒绝：返回的账户不在白名单内。不列出其他账户。")
    if positions:
        raise PilotRefused("拒绝：当前持仓不为空。占位演练从空仓开始。")
    return mask_account(allowed_hash)


def check_token(now: datetime, access_expires_at: datetime, refresh_expires_at: datetime) -> str:
    if now >= refresh_expires_at:
        raise PilotRefused(REAUTH_GUIDE)
    remaining = refresh_expires_at - now
    if remaining <= timedelta(seconds=int(limit("refresh_reminder_seconds"))):
        raise PilotRefused(
            "拒绝：refresh token 将在 24 小时内到期。" + REAUTH_GUIDE
        )
    if now >= access_expires_at:
        raise PilotRefused(
            "拒绝：access token 已过期。本进程不刷新令牌。"
            "请你本人重新打开已授权的本机客户端，让它在本地完成刷新；"
            "刷新失败时按重新授权处理。"
        )
    return "令牌仍在本地演练时钟内。本进程没有读取真实令牌。"


def _money(value, label: str) -> Decimal:
    try:
        number = Decimal(str(value))
    except Exception:
        raise PilotRefused(f"拒绝：{label}无效。") from None
    if not number.is_finite():
        raise PilotRefused(f"拒绝：{label}无效。")
    return number


def order_spec(symbol: str, instruction: str, limit_price: Decimal) -> dict:
    price = format(limit_price.quantize(Decimal("0.01")), "f")
    return {
        "orderType": "LIMIT",
        "session": "NORMAL",
        "duration": "DAY",
        "price": price,
        "orderStrategyType": "SINGLE",
        "orderLegCollection": [{
            "instruction": instruction,
            "quantity": int(limit("order_quantity")),
            "instrument": {"symbol": symbol.strip().upper(), "assetType": "EQUITY"},
        }],
    }


@dataclass
class Book:
    breaker: str = limit("circuit_breaker_default")
    shares: int = 0
    symbol: str = ""
    order_days: list[str] = field(default_factory=list)
    cash: Decimal = Decimal("0")
    log: list[str] = field(default_factory=list)


def _orders_on(book: Book, day: str) -> int:
    return sum(1 for item in book.order_days if item == day)


def screen_order(
    book: Book,
    *,
    account_hash: str,
    symbol: str,
    instruction: str,
    quantity,
    order_type: str,
    limit_price,
    latest,
    account_funds,
    available_cash,
    day: str,
) -> dict:
    require_identity(account_hash, symbol)
    symbol = symbol.strip().upper()
    instruction = str(instruction or "").upper()
    if instruction not in {"BUY", "SELL"}:
        raise PilotRefused("拒绝：只允许买入 1 股或卖出 1 股。")
    if type(quantity) is not int or quantity != int(limit("order_quantity")):
        raise PilotRefused("拒绝：数量必须是整数 1。")
    if str(order_type).upper() != "LIMIT":
        raise PilotRefused("拒绝：只允许限价单。")
    if book.symbol and book.symbol != symbol:
        raise PilotRefused("拒绝：只能有一个标的。")
    if instruction == "BUY" and book.shares != 0:
        raise PilotRefused("拒绝：只能有一个标的，且已持有 1 股。")
    if instruction == "SELL" and (book.shares != 1 or book.symbol != symbol):
        raise PilotRefused("拒绝：没有可卖出的这 1 股。")
    if _orders_on(book, day) >= int(limit("max_orders_per_day")):
        raise PilotRefused("拒绝：当日订单数已达 2。")

    latest_px = _money(latest, "最新价")
    limit_px = _money(limit_price, "限价")
    funds = _money(account_funds, "账户资金")
    cash = funds if available_cash is None else _money(available_cash, "可用资金")
    if latest_px <= 0 or limit_px <= 0 or funds <= 0 or cash < 0:
        raise PilotRefused("拒绝：价格或资金无效。")
    deviation = abs(limit_px - latest_px) / latest_px
    if deviation > Decimal(limit("max_limit_deviation")):
        raise PilotRefused("拒绝：限价偏离最新价超过 1%。")

    notional = limit_px * quantity
    spendable = min(stage_cap(), funds, cash)
    if notional > spendable:
        raise PilotRefused("拒绝：单笔金额超过账户资金或本阶段 100 美元上限。")
    shares_after = book.shares + (1 if instruction == "BUY" else -1)
    exposure = latest_px * shares_after
    if exposure > min(stage_cap(), funds):
        raise PilotRefused("拒绝：总敞口超过账户资金或本阶段上限。")

    spec = order_spec(symbol, instruction, limit_px)
    return {
        "account": mask_account(account_hash),
        "dry_run": True,
        "live_send": False,
        "day": day,
        "latest_replay": format(latest_px.quantize(Decimal("0.01")), "f"),
        "notional": format(notional.quantize(Decimal("0.01")), "f"),
        "order": spec,
    }


def accept_preview(book: Book, preview: dict, *, cash_delta: Decimal) -> None:
    """把演练预览记入影子账本。不代表券商已经成交。"""
    spec = preview["order"]
    leg = spec["orderLegCollection"][0]
    book.symbol = leg["instrument"]["symbol"]
    book.order_days.append(preview["day"])
    if leg["instruction"] == "BUY":
        book.shares += 1
        book.cash -= cash_delta
    else:
        book.shares -= 1
        book.cash += cash_delta
    book.log.append(f"影子账本记下预览 {leg['instruction']}，未发送。")


def reconcile(expected_shares: int, actual_shares: int, expected_orders: int, actual_orders: int) -> list[str]:
    gaps = []
    if expected_shares != actual_shares:
        gaps.append(f"持仓差异 预期 {expected_shares} 实际 {actual_shares}")
    if expected_orders != actual_orders:
        gaps.append(f"订单数差异 预期 {expected_orders} 实际 {actual_orders}")
    return gaps


def attempt_send(book: Book, preview: dict) -> None:
    """永远拒绝。先记熔断，再记本进程没有发送开关。"""
    if book.breaker != "运行":
        book.log.append(f"拒绝发送：熔断状态为{book.breaker}。订单未离开本机。")
        raise PilotRefused(f"拒绝：熔断状态为{book.breaker}。")
    if not limit("live_send_enabled"):
        book.log.append("拒绝发送：LIVE_SEND_ENABLED 为 False。")
        raise PilotRefused("拒绝：本进程不发送订单。")
    book.log.append("拒绝发送：没有下单函数。")
    raise PilotRefused("拒绝：本进程不发送订单。")


def replay_drill() -> dict:
    """用演练常数走完预览和对账。报价不是行情。"""
    account_hash = "REPLAY00001234"
    symbol = "PLACEHOLDER"
    day = "2010-01-04"
    latest = Decimal("10.00")
    funds = Decimal("100.00")
    book = Book(cash=funds)
    buy = screen_order(
        book,
        account_hash=account_hash,
        symbol=symbol,
        instruction="BUY",
        quantity=1,
        order_type="LIMIT",
        limit_price=latest,
        latest=latest,
        account_funds=funds,
        available_cash=funds,
        day=day,
    )
    accept_preview(book, buy, cash_delta=latest)
    after_buy = reconcile(book.shares, 1, _orders_on(book, day), 1)
    hold = {"action": "持有", "orders": 0, "shares": book.shares}
    sell = screen_order(
        book,
        account_hash=account_hash,
        symbol=symbol,
        instruction="SELL",
        quantity=1,
        order_type="LIMIT",
        limit_price=latest,
        latest=latest,
        account_funds=funds,
        available_cash=book.cash,
        day=day,
    )
    accept_preview(book, sell, cash_delta=latest)
    after_sell = reconcile(book.shares, 0, _orders_on(book, day), 2)
    breaker_log_from = len(book.log)
    send_results = []
    for _ in range(2):
        try:
            attempt_send(book, buy)
        except PilotRefused as error:
            send_results.append(str(error))
    now = datetime(2024, 12, 31, 15, 0, 0)
    try:
        check_token(now, now - timedelta(minutes=1), now - timedelta(seconds=1))
        token_result = "未拒绝"
    except PilotRefused as error:
        token_result = str(error)
    return {
        "mode": "replay",
        "quote_source": "演练常数 10.00，不是行情，也不是 2025-01-01 之后的价格",
        "account": mask_account(account_hash),
        "buy_preview": buy,
        "reconcile_after_buy": after_buy,
        "hold": hold,
        "sell_preview": sell,
        "reconcile_after_sell": after_sell,
        "shadow_shares": book.shares,
        "breaker": book.breaker,
        "send_attempts": send_results,
        "send_log": book.log[breaker_log_from:],
        "token_drill": token_result,
        "live_send_enabled": limit("live_send_enabled"),
    }
