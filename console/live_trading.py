"""嘉信官方生产接口的股票实盘连接与逐笔确认下单。"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import sys
import tempfile
import threading
import time
from collections import deque
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import forward_paper
import schwab_oauth
import us_largecap_model as quant_research
import market_intelligence

LIVE_ROOT = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "AIQuant"
LEDGER_PATH = LIVE_ROOT / "live-ledger.dpapi"
LEDGER_PREFIX = b"QAL1"
MAX_QUOTE_AGE_SECONDS = 120
MAX_PLAN_AGE_SECONDS = 90
MAX_PRICE_DRIFT = 0.002
MAX_POSITION_WEIGHT = 0.20
MAX_GROSS_EXPOSURE = 1.0
MIN_ORDER_NOTIONAL = 25.0
CONFIRM_TEXT = "确认提交真实订单"
AUTO_CONFIRM_TEXT = "启用AI自动交易"
TERMINAL_ORDER_STATES = {"FILLED", "CANCELED", "REJECTED", "EXPIRED"}
MAX_AUTO_ORDERS_PER_DAY = 20
AUTO_SIGNAL_MAX_AGE_SECONDS = 15
NEW_YORK = ZoneInfo("America/New_York")

_LOCK = threading.RLock()
_PLANS: dict[str, dict] = {}
ORDER_REQUESTS_PER_SECOND = 2
ORDER_REQUESTS_PER_MINUTE = 120
_ORDER_REQUEST_TIMES: deque[float] = deque()
_LAST_ORDER_REQUEST = 0.0


class LiveTradingError(RuntimeError):
    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


def _refuse_legacy_order(action: str) -> None:
    root = Path(__file__).resolve().parents[1] / "research"
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from live_pilot.legacy_lock import LegacyLiveLocked, refuse_legacy_live
    try:
        refuse_legacy_live(action)
    except LegacyLiveLocked as error:
        raise LiveTradingError(str(error), 403) from None


def _broker_preview(client, account_hash, spec, action: str):
    _refuse_legacy_order(action)
    return client.preview_order(account_hash, spec)


def _broker_place(client, account_hash, spec, action: str):
    _refuse_legacy_order(action)
    return client.place_order(account_hash, spec)


def _wait_for_order_request_slot() -> None:
    global _LAST_ORDER_REQUEST
    with _LOCK:
        while True:
            now = time.monotonic()
            while _ORDER_REQUEST_TIMES and now - _ORDER_REQUEST_TIMES[0] >= 60:
                _ORDER_REQUEST_TIMES.popleft()
            spacing = 1.0 / ORDER_REQUESTS_PER_SECOND - (now - _LAST_ORDER_REQUEST)
            window = (
                60 - (now - _ORDER_REQUEST_TIMES[0])
                if len(_ORDER_REQUEST_TIMES) >= ORDER_REQUESTS_PER_MINUTE
                else 0.0
            )
            delay = max(spacing, window)
            if delay <= 0:
                _ORDER_REQUEST_TIMES.append(now)
                _LAST_ORDER_REQUEST = now
                return
            time.sleep(delay)


def _number(value, label: str, *, optional: bool = False) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        if optional:
            return None
        raise LiveTradingError(f"嘉信账户缺少有效的{label}")
    if not math.isfinite(result):
        raise LiveTradingError(f"嘉信账户的{label}无效")
    return result


def _response(response, action: str):
    code = response.status_code
    if code == 401:
        raise LiveTradingError("嘉信授权已失效，请重新连接", 401)
    if code == 403:
        raise LiveTradingError("嘉信应用没有此生产接口权限，请检查开发者门户订阅", 403)
    if code == 429:
        raise LiveTradingError("嘉信接口限流，请稍后重试", 429)
    if code >= 400:
        raise LiveTradingError(f"嘉信{action}失败，HTTP {code}", 502 if code >= 500 else 409)
    try:
        return response.json()
    except (ValueError, json.JSONDecodeError):
        return {}


def _client():
    if not schwab_oauth.ready():
        raise LiveTradingError("尚未完成嘉信官方 OAuth 授权", 401)
    return schwab_oauth.client()


def _account(client) -> tuple[str, str, dict]:
    accounts = _response(client.get_account_numbers(), "账户读取")
    if not isinstance(accounts, list) or not accounts:
        raise LiveTradingError("嘉信授权下没有可用账户")
    if len(accounts) != 1:
        raise LiveTradingError("检测到多个嘉信账户；请先明确指定要管理的账户")
    row = accounts[0]
    account_hash = str(row.get("hashValue") or "")
    account_number = str(row.get("accountNumber") or "")
    if not account_hash or not account_number:
        raise LiveTradingError("嘉信账户映射格式无效")
    payload = _response(client.get_account(account_hash, fields=["positions"]), "余额与持仓读取")
    details = payload.get("securitiesAccount") if isinstance(payload, dict) else None
    if not isinstance(details, dict):
        raise LiveTradingError("嘉信没有返回证券账户资料")
    return account_hash, account_number, details


def _fingerprint(account_number: str) -> str:
    return hashlib.sha256(account_number.encode("utf-8")).hexdigest()


def _automation_defaults() -> dict:
    return {
        "enabled": False,
        "max_order_notional_usd": None,
        "daily_loss_limit_usd": None,
        "max_position_pct": None,
        "max_gross_pct": None,
        "max_orders_per_day": None,
        "market_date": "",
        "day_start_net_liquidation": None,
        "orders_today": 0,
        "buys_today": 0,
        "traded_today": [],
        "last_account_check_at": 0.0,
        "last_order": None,
        "stop_reason": "默认关闭",
        "updated_at": "",
    }


def _automation_public(ledger: dict | None) -> dict:
    config = (ledger or {}).get("automation") or _automation_defaults()
    return {
        "enabled": bool(config.get("enabled")),
        "max_order_notional_usd": config.get("max_order_notional_usd"),
        "daily_loss_limit_usd": config.get("daily_loss_limit_usd"),
        "max_position_pct": config.get("max_position_pct"),
        "max_gross_pct": config.get("max_gross_pct"),
        "max_orders_per_day": config.get("max_orders_per_day"),
        "orders_today": int(config.get("orders_today") or 0),
        "buys_today": int(config.get("buys_today") or 0),
        "last_order": config.get("last_order"),
        "stop_reason": str(config.get("stop_reason") or ""),
        "updated_at": str(config.get("updated_at") or ""),
    }


def _positions(details: dict) -> dict[str, dict]:
    result: dict[str, dict] = {}
    rows = details.get("positions") or []
    if not isinstance(rows, list):
        raise LiveTradingError("嘉信持仓格式无效")
    for row in rows:
        instrument = row.get("instrument") or {}
        ticker = str(instrument.get("symbol") or "").upper()
        if not ticker:
            continue
        long_quantity = _number(row.get("longQuantity", 0), "持仓数量") or 0.0
        short_quantity = _number(row.get("shortQuantity", 0), "融券数量") or 0.0
        market_value = _number(row.get("marketValue", 0), "持仓市值") or 0.0
        current = result.setdefault(ticker, {
            "long": 0.0, "short": 0.0, "market_value": 0.0,
            "asset_type": str(instrument.get("assetType") or ""),
            "day_profit_loss": None, "long_open_profit_loss": None,
            "short_open_profit_loss": None, "average_price_total": 0.0,
            "average_price_quantity": 0.0,
        })
        current["long"] += long_quantity
        current["short"] += short_quantity
        current["market_value"] += market_value
        for target, source in (
            ("day_profit_loss", "currentDayProfitLoss"),
            ("long_open_profit_loss", "longOpenProfitLoss"),
            ("short_open_profit_loss", "shortOpenProfitLoss"),
        ):
            value = _number(row.get(source), source, optional=True)
            if value is not None:
                current[target] = (current[target] or 0.0) + value
        average_price = _number(row.get("averagePrice"), "平均成本", optional=True)
        quantity = long_quantity + short_quantity
        if average_price is not None and quantity > 0:
            current["average_price_total"] += average_price * quantity
            current["average_price_quantity"] += quantity
    for current in result.values():
        quantity = current.pop("average_price_quantity")
        total = current.pop("average_price_total")
        current["average_price"] = total / quantity if quantity else None
    return result


def _balances(details: dict) -> tuple[dict, float, float, float]:
    balances = details.get("currentBalances") or {}
    net_liquidation = _number(balances.get("liquidationValue"), "账户净值")
    available = _number(balances.get("availableFundsNonMarginableTrade"),
                        "非保证金可用资金")
    buying_power = _number(balances.get("buyingPowerNonMarginableTrade"),
                           "非保证金购买力")
    cash_available = max(0.0, min(available, buying_power))
    return balances, float(net_liquidation), cash_available, float(buying_power)


def _read_ledger() -> dict | None:
    try:
        encrypted = LEDGER_PATH.read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        raise LiveTradingError("无法读取本机实盘持仓账本") from None
    if not encrypted.startswith(LEDGER_PREFIX):
        raise LiveTradingError("本机实盘持仓账本格式无效")
    try:
        payload = schwab_oauth._dpapi(encrypted[len(LEDGER_PREFIX):], protect=False)
        ledger = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError, RuntimeError, OSError):
        raise LiveTradingError("无法解密本机实盘持仓账本") from None
    if not isinstance(ledger, dict) or ledger.get("version") != 1:
        raise LiveTradingError("本机实盘持仓账本版本无效")
    return ledger


def _write_ledger(ledger: dict) -> None:
    temporary = None
    try:
        LIVE_ROOT.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(ledger, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        encrypted = LEDGER_PREFIX + schwab_oauth._dpapi(payload, protect=True)
        with tempfile.NamedTemporaryFile(
            dir=LIVE_ROOT, prefix="live-", suffix=".tmp", delete=False
        ) as handle:
            temporary = Path(handle.name)
            handle.write(encrypted)
        os.replace(temporary, LEDGER_PATH)
    except (OSError, RuntimeError):
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        raise LiveTradingError("无法加密保存本机实盘持仓账本") from None


def _ledger_for(account_number: str, positions: dict, *, initialize: bool = False) -> dict | None:
    ledger = _read_ledger()
    fingerprint = _fingerprint(account_number)
    if ledger is not None:
        if ledger.get("account_fingerprint") != fingerprint:
            raise LiveTradingError("本机实盘账本绑定了另一个账户；已停止交易")
        return ledger
    if not initialize:
        return None
    ledger = {
        "version": 1,
        "account_fingerprint": fingerprint,
        "baseline_positions": {
            ticker: {"long": row["long"], "short": row["short"]}
            for ticker, row in positions.items()
        },
        "managed_quantity": {},
        "pending_orders": [],
        "blocked_reason": "",
        "automation": _automation_defaults(),
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    _write_ledger(ledger)
    return ledger


def _check_baseline(ledger: dict, positions: dict) -> None:
    baseline = ledger.get("baseline_positions") or {}
    managed = ledger.get("managed_quantity") or {}
    for ticker in set(baseline) | set(managed) | set(positions):
        original = baseline.get(ticker) or {}
        current = positions.get(ticker) or {"long": 0.0, "short": 0.0}
        expected_long = float(original.get("long", 0.0)) + float(managed.get(ticker, 0))
        expected_short = float(original.get("short", 0.0))
        if abs(float(current["long"]) - expected_long) > 1e-6 or abs(float(current["short"]) - expected_short) > 1e-6:
            raise LiveTradingError(
                f"{ticker} 的账户持仓与实盘账本不一致；为避免动到手动持仓，已暂停交易"
            )


def _reconcile_orders(client, account_hash: str, ledger: dict) -> None:
    remaining = []
    managed = ledger.setdefault("managed_quantity", {})
    for pending in ledger.get("pending_orders") or []:
        response = client.get_order(int(pending["order_id"]), account_hash)
        order = _response(response, "订单状态同步")
        if not isinstance(order, dict):
            raise LiveTradingError("嘉信订单状态格式无效；已暂停新的实盘订单")
        filled = _number(order.get("filledQuantity", 0), "成交数量")
        previous = float(pending.get("filled_quantity", 0))
        delta = float(filled) - previous
        if delta < -1e-6:
            raise LiveTradingError("嘉信成交数量回退；已暂停新的实盘订单")
        if delta > 0:
            ticker = str(pending["ticker"]).upper()
            signed = delta if pending["instruction"] == "BUY" else -delta
            new_quantity = float(managed.get(ticker, 0)) + signed
            if new_quantity < -1e-6:
                raise LiveTradingError("实盘账本成交数量异常；已暂停新的实盘订单")
            managed[ticker] = max(0.0, new_quantity)
        pending["filled_quantity"] = float(filled)
        status = str(order.get("status") or "").upper()
        if status not in TERMINAL_ORDER_STATES:
            remaining.append(pending)
    ledger["pending_orders"] = remaining
    ledger["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _write_ledger(ledger)


def _ai_snapshot() -> dict:
    try:
        state = forward_paper.load_state()
        track = state["tracks"]["deepseek"]
    except Exception:
        return {"ready": False, "reason": "无法读取已校验的 DeepSeek 前瞻信号"}

    pending = track.get("pending") or {}
    if pending and not pending.get("ai_assessment"):
        if not market_intelligence._user_agent():
            reason = "尚未配置 SEC_USER_AGENT 联系邮箱；请配置后重新生成 AI 信号"
        else:
            reason = str(track.get("last_error") or "最近一次 DeepSeek 评估失败；不沿用旧信号")[:220]
        return {
            "ready": False,
            "reason": reason,
        }
    assessment = pending.get("ai_assessment") or track.get("ai_assessment")
    weights = pending.get("weights") if pending.get("ai_assessment") else track.get("weights")
    if not isinstance(assessment, dict):
        if not market_intelligence._user_agent():
            reason = "尚未配置 SEC 联系邮箱；AI 需要先读取公开财报与新闻"
        else:
            reason = str(track.get("last_error") or track.get("last_signal_status") or "尚无有效 AI 风险信号")
        return {"ready": False, "reason": reason[:220]}

    try:
        signal = json.loads(quant_research.SIGNAL_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"ready": False, "reason": "当前本地模型信号不可读"}
    if assessment.get("model_version") != quant_research.MODEL_VERSION:
        return {"ready": False, "reason": "AI 风险信号对应旧模型版本；请重新生成信号"}
    if assessment.get("model_as_of") != signal.get("as_of"):
        return {"ready": False, "reason": "AI 风险信号与当前选股排名不匹配；请重新生成信号"}
    as_of = str(assessment.get("as_of") or "")
    try:
        age = (date.fromisoformat(str(state.get("last_market_date"))) - date.fromisoformat(as_of)).days
    except ValueError:
        return {"ready": False, "reason": "AI 风险信号日期无效"}
    if age < 0 or age > 7:
        return {"ready": False, "reason": "AI 风险信号超过七日有效期；请先更新市场数据"}
    if not isinstance(weights, dict):
        return {"ready": False, "reason": "AI 目标权重格式无效"}

    clean_weights = {}
    for ticker, raw_weight in weights.items():
        ticker = str(ticker).upper()
        weight = _number(raw_weight, f"{ticker} 的 AI 权重")
        if weight <= 0 or weight > MAX_POSITION_WEIGHT:
            return {"ready": False, "reason": f"{ticker} 的 AI 权重超出单股上限"}
        clean_weights[ticker] = weight
    if len(clean_weights) > 5 or sum(clean_weights.values()) > MAX_GROSS_EXPOSURE + 1e-6:
        return {"ready": False, "reason": "AI 组合超过本地持仓数或总敞口上限"}

    risk = assessment.get("portfolio_risk") or {}
    score = _number(risk.get("score"), "AI 组合风险分数", optional=True)
    if score is None or not 0 <= score <= 1:
        return {"ready": False, "reason": "AI 组合风险分数无效"}
    if sum(clean_weights.values()) > 1.0 - score + 1e-6:
        return {"ready": False, "reason": "AI 目标仓位未通过组合风险上限"}
    approved_tickers = {
        str(row.get("ticker") or "").upper()
        for row in assessment.get("assessments") or []
        if isinstance(row, dict)
    }
    signal_tickers = {
        str(row.get("ticker") or "").upper()
        for row in (signal.get("candidates") or signal.get("positions") or [])
        if isinstance(row, dict)
    }
    if any(ticker not in approved_tickers or ticker not in signal_tickers for ticker in clean_weights):
        return {"ready": False, "reason": "AI 目标股票不属于当前经校验的模型候选"}
    return {
        "ready": True,
        "reason": "",
        "as_of": as_of,
        "model_version": quant_research.MODEL_VERSION,
        "model_as_of": assessment.get("model_as_of"),
        "risk_score": score,
        "weights": clean_weights,
        "gross_exposure": sum(clean_weights.values()),
    }


def status() -> dict:
    ai = _ai_snapshot()
    try:
        client = _client()
        _account_hash, account_number, details = _account(client)
        balances, net_liquidation, cash_available, buying_power = _balances(details)
        positions = _positions(details)
        ledger = _ledger_for(account_number, positions)
        balance_fields = {
            "cash_balance": "cashBalance",
            "cash_available_for_trading": "cashAvailableForTrading",
            "cash_available_for_withdrawal": "cashAvailableForWithdrawal",
            "available_funds": "availableFunds",
            "buying_power": "buyingPower",
            "buying_power_nonmarginable": "buyingPowerNonMarginableTrade",
            "long_market_value": "longMarketValue",
            "short_market_value": "shortMarketValue",
            "margin_balance": "marginBalance",
            "maintenance_requirement": "maintenanceRequirement",
            "equity": "equity",
            "accrued_interest": "accruedInterest",
        }
        managed = (ledger or {}).get("managed_quantity") or {}
        return {
            "connected": True,
            "account": {
                "masked": "••••" + account_number[-4:],
                "type": str(details.get("type") or ""),
                "net_liquidation": net_liquidation,
                "nonmarginable_cash": cash_available,
                "buying_power": buying_power,
                "balances": {
                    name: _number(balances.get(source), source, optional=True)
                    for name, source in balance_fields.items()
                },
            },
            "positions": [
                {
                    "ticker": ticker,
                    "asset_type": row["asset_type"],
                    "long_quantity": row["long"],
                    "short_quantity": row["short"],
                    "net_quantity": row["long"] - row["short"],
                    "managed_quantity": float(managed.get(ticker, 0)),
                    "other_quantity": row["long"] - row["short"] - float(managed.get(ticker, 0)),
                    "average_price": row["average_price"],
                    "market_value": row["market_value"],
                    "day_profit_loss": row["day_profit_loss"],
                    "open_profit_loss": (
                        None if row["long_open_profit_loss"] is None and row["short_open_profit_loss"] is None
                        else (row["long_open_profit_loss"] or 0.0) + (row["short_open_profit_loss"] or 0.0)
                    ),
                }
                for ticker, row in sorted(positions.items())
            ],
            "ledger": {
                "initialized": ledger is not None,
                "managed_symbols": len((ledger or {}).get("managed_quantity") or {}),
                "pending_orders": len((ledger or {}).get("pending_orders") or []),
                "blocked_reason": (ledger or {}).get("blocked_reason") or "",
            },
            "automation": _automation_public(ledger),
            "ai": {key: value for key, value in ai.items() if key != "weights"},
        }
    except LiveTradingError as error:
        return {
            "connected": False,
            "error": str(error),
            "ledger": {"initialized": False, "managed_symbols": 0, "pending_orders": 0},
            "automation": _automation_public(None),
            "ai": {key: value for key, value in ai.items() if key != "weights"},
        }


def initialize() -> dict:
    with _LOCK:
        client = _client()
        _account_hash, account_number, details = _account(client)
        positions = _positions(details)
        ledger = _ledger_for(account_number, positions, initialize=True)
        _check_baseline(ledger, positions)
        return {
            "initialized": True,
            "baseline_positions": len(ledger.get("baseline_positions") or {}),
            "managed_symbols": len(ledger.get("managed_quantity") or {}),
        }


def _quotes(client, tickers: list[str]) -> dict[str, dict]:
    response = client.get_quotes(sorted(set(tickers)))
    payload = _response(response, "实时行情读取")
    if not isinstance(payload, dict):
        raise LiveTradingError("嘉信实时报价格式无效")
    result = {}
    now = time.time()
    for ticker in sorted(set(tickers)):
        row = payload.get(ticker) or payload.get(ticker.upper()) or {}
        quote = row.get("quote") if isinstance(row, dict) else None
        quote = quote if isinstance(quote, dict) else row
        bid = _number(quote.get("bidPrice"), f"{ticker} 买价", optional=True)
        ask = _number(quote.get("askPrice"), f"{ticker} 卖价", optional=True)
        last = _number(quote.get("lastPrice"), f"{ticker} 最新价", optional=True)
        timestamp = quote.get("quoteTimeInLong") or quote.get("tradeTimeInLong")
        try:
            stamp = int(timestamp) / (1000 if int(timestamp) > 10_000_000_000 else 1)
        except (TypeError, ValueError, OverflowError):
            raise LiveTradingError(f"{ticker} 缺少有效报价时间")
        age = now - stamp
        if age < -5 or age > MAX_QUOTE_AGE_SECONDS:
            raise LiveTradingError(f"{ticker} 报价已过期；请在实时报价恢复后重新生成预览")
        if not bid or not ask or bid <= 0 or ask <= 0 or ask < bid:
            raise LiveTradingError(f"{ticker} 买卖报价无效")
        result[ticker] = {
            "bid": bid,
            "ask": ask,
            "last": last if last and last > 0 else (bid + ask) / 2,
            "age_seconds": round(max(0.0, age), 1),
        }
    return result


def _limit_price(side: str, quote: dict) -> float:
    raw = quote["ask"] * (1.0005 if side == "BUY" else 0.9995) if side == "BUY" else quote["bid"] * 0.9995
    cents = math.ceil(raw * 100.0) if side == "BUY" else math.floor(raw * 100.0)
    return max(0.01, cents / 100.0)


def _order_spec(ticker: str, side: str, quantity: int, price: float) -> dict:
    return {
        "orderType": "LIMIT",
        "session": "NORMAL",
        "duration": "DAY",
        "price": f"{price:.2f}",
        "orderStrategyType": "SINGLE",
        "orderLegCollection": [{
            "instruction": side,
            "quantity": quantity,
            "instrument": {"symbol": ticker, "assetType": "EQUITY"},
        }],
    }


def plan(capital_usd: float) -> dict:
    _refuse_legacy_order("手动订单预览")
    with _LOCK:
        capital = _number(capital_usd, "模型分配本金")
        if capital is None or capital < 100:
            raise LiveTradingError("模型分配本金至少为 100 美元", 400)
        client = _client()
        account_hash, account_number, details = _account(client)
        positions = _positions(details)
        ledger = _ledger_for(account_number, positions)
        if ledger is None:
            raise LiveTradingError("请先初始化实盘管理范围；现有持仓不会被自动纳入策略")
        if (ledger.get("automation") or {}).get("enabled"):
            raise LiveTradingError("AI 自动实盘已启用；请先停止自动交易再生成手动订单")
        if ledger.get("blocked_reason"):
            raise LiveTradingError(str(ledger["blocked_reason"]))
        _reconcile_orders(client, account_hash, ledger)
        if ledger.get("pending_orders"):
            raise LiveTradingError("仍有嘉信订单未完成；同步成交状态前不生成新订单")

        # Re-read after order reconciliation so filled shares are checked against Schwab.
        account_hash, account_number, details = _account(client)
        if _fingerprint(account_number) != ledger.get("account_fingerprint"):
            raise LiveTradingError("嘉信账户与实盘账本不一致；已停止交易")
        positions = _positions(details)
        _check_baseline(ledger, positions)

        ai = _ai_snapshot()
        if not ai["ready"]:
            raise LiveTradingError("当前没有可执行的 AI 目标组合：" + ai["reason"])
        _balances_value, net_liquidation, cash_available, _buying_power = _balances(details)
        if capital > net_liquidation:
            raise LiveTradingError("模型分配本金超过账户净值")
        targets = ai["weights"]
        managed = ledger.get("managed_quantity") or {}
        tickers = sorted(set(targets) | {ticker for ticker, quantity in managed.items() if quantity > 0})
        if not tickers:
            raise LiveTradingError("AI 当前目标为空仓，且没有由本系统管理的持仓")
        quotes = _quotes(client, tickers)
        orders = []
        for ticker in tickers:
            quote = quotes[ticker]
            weight = float(targets.get(ticker, 0.0))
            target_shares = math.floor(capital * weight / quote["last"])
            current_shares = int(float(managed.get(ticker, 0)))
            delta = target_shares - current_shares
            if delta == 0:
                continue
            side = "BUY" if delta > 0 else "SELL"
            quantity = abs(delta)
            if side == "SELL" and quantity > current_shares:
                raise LiveTradingError(f"{ticker} 拟卖出数量超过本系统管理的持仓")
            price = _limit_price(side, quote)
            notional = round(quantity * price, 2)
            if notional < MIN_ORDER_NOTIONAL:
                continue
            account_value = float((positions.get(ticker) or {}).get("market_value", 0.0))
            if side == "BUY" and account_value + notional > net_liquidation * MAX_POSITION_WEIGHT:
                raise LiveTradingError(f"{ticker} 加入账户现有持仓后会超过净值的 20% 单股上限")
            spec = _order_spec(ticker, side, quantity, price)
            orders.append({
                "ticker": ticker,
                "side": side,
                "quantity": quantity,
                "limit_price": price,
                "estimated_notional": notional,
                "target_weight": weight,
                "reference_price": quote["ask"] if side == "BUY" else quote["bid"],
                "spec": spec,
            })

        if not orders:
            raise LiveTradingError("当前实盘持仓已符合 AI 目标，没有待提交订单")
        orders.sort(key=lambda row: (row["side"] == "BUY", row["ticker"]))
        buy_notional = sum(row["estimated_notional"] for row in orders if row["side"] == "BUY")
        if buy_notional > cash_available + 0.01:
            raise LiveTradingError("买入金额超过账户非保证金可用资金；不会借用保证金")

        for order in orders:
            _wait_for_order_request_slot()
            preview = _broker_preview(client, account_hash, order["spec"], "手动订单预览")
            _response(preview, f"{order['ticker']} 订单预览")

        plan_id = secrets.token_urlsafe(24)
        _PLANS[plan_id] = {
            "created_at": time.time(),
            "account_hash": account_hash,
            "account_fingerprint": ledger["account_fingerprint"],
            "orders": orders,
        }
        return {
            "plan_id": plan_id,
            "expires_in_seconds": MAX_PLAN_AGE_SECONDS,
            "capital_usd": capital,
            "ai_as_of": ai["as_of"],
            "ai_model_version": ai["model_version"],
            "portfolio_risk_score": ai["risk_score"],
            "cash_available": cash_available,
            "estimated_buy_notional": round(buy_notional, 2),
            "orders": [{key: row[key] for key in (
                "ticker", "side", "quantity", "limit_price", "estimated_notional", "target_weight"
            )} for row in orders],
            "confirmation_text": CONFIRM_TEXT,
        }


def submit(plan_id: str, confirmation: str) -> dict:
    _refuse_legacy_order("手动提交订单")
    if confirmation != CONFIRM_TEXT:
        raise LiveTradingError(f"请输入“{CONFIRM_TEXT}”后才能继续", 400)
    with _LOCK:
        pending_plan = _PLANS.get(plan_id)
        if not pending_plan:
            raise LiveTradingError("订单预览不存在或已使用；请重新生成")
        if time.time() - float(pending_plan["created_at"]) > MAX_PLAN_AGE_SECONDS:
            _PLANS.pop(plan_id, None)
            raise LiveTradingError("订单预览已过期；请重新生成")

        client = _client()
        account_hash, account_number, details = _account(client)
        if (_fingerprint(account_number) != pending_plan["account_fingerprint"]
                or account_hash != pending_plan["account_hash"]):
            raise LiveTradingError("嘉信账户在预览后发生变化；请重新生成订单")
        positions = _positions(details)
        ledger = _ledger_for(account_number, positions)
        if ledger is None or ledger.get("blocked_reason"):
            raise LiveTradingError("实盘持仓账本不可用；已停止提交订单")
        if (ledger.get("automation") or {}).get("enabled"):
            raise LiveTradingError("AI 自动实盘已启用；请先停止自动交易再提交手动订单")
        _reconcile_orders(client, account_hash, ledger)
        if ledger.get("pending_orders"):
            raise LiveTradingError("已有订单在成交中；请先同步订单状态")
        account_hash, account_number, details = _account(client)
        positions = _positions(details)
        _check_baseline(ledger, positions)
        _balances_value, _net_liquidation, cash_available, _buying_power = _balances(details)
        orders = pending_plan["orders"]
        buy_notional = sum(row["estimated_notional"] for row in orders if row["side"] == "BUY")
        if buy_notional > cash_available + 0.01:
            raise LiveTradingError("预览后非保证金可用资金发生变化；请重新生成订单")
        quotes = _quotes(client, [row["ticker"] for row in orders])
        for order in orders:
            current_reference = quotes[order["ticker"]]["ask" if order["side"] == "BUY" else "bid"]
            if abs(current_reference / order["reference_price"] - 1.0) > MAX_PRICE_DRIFT:
                raise LiveTradingError(f"{order['ticker']} 报价变化超过 0.2%；请重新生成预览")
            _wait_for_order_request_slot()
            preview = _broker_preview(client, account_hash, order["spec"], "提交前订单复核")
            _response(preview, f"{order['ticker']} 提交前订单复核")

        _PLANS.pop(plan_id, None)
        submitted = []
        for order in orders:
            _wait_for_order_request_slot()
            try:
                response = _broker_place(client, account_hash, order["spec"], "手动提交订单")
            except Exception:
                ledger["blocked_reason"] = "嘉信订单提交结果不确定；请先在嘉信确认订单状态"
                _write_ledger(ledger)
                raise LiveTradingError(ledger["blocked_reason"], 502) from None
            if response.status_code >= 500:
                ledger["blocked_reason"] = "嘉信订单提交结果不确定；请先在嘉信确认订单状态"
                _write_ledger(ledger)
                raise LiveTradingError(ledger["blocked_reason"], 502)
            if response.status_code >= 400:
                raise LiveTradingError(
                    f"{order['ticker']} 订单未被嘉信接受，HTTP {response.status_code}",
                    409,
                )
            location = str(response.headers.get("Location") or "")
            match = re.search(r"/orders/(\d+)(?:\?.*)?$", location)
            if not match:
                ledger["blocked_reason"] = "嘉信已接受请求但未返回可核对的订单编号；请先检查订单状态"
                _write_ledger(ledger)
                raise LiveTradingError(ledger["blocked_reason"], 502)
            order_id = int(match.group(1))
            ledger.setdefault("pending_orders", []).append({
                "order_id": order_id,
                "ticker": order["ticker"],
                "instruction": order["side"],
                "quantity": order["quantity"],
                "filled_quantity": 0,
            })
            ledger["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            _write_ledger(ledger)
            submitted.append({
                "ticker": order["ticker"],
                "side": order["side"],
                "quantity": order["quantity"],
                "order_id": order_id,
                "status": "已提交，等待嘉信成交状态",
            })
        return {"submitted": submitted, "pending_orders": len(ledger.get("pending_orders") or [])}


def _automation_parameters(payload: dict) -> dict:
    values = {
        "max_order_notional_usd": _number(payload.get("maxOrderNotionalUsd"), "最大单笔金额"),
        "daily_loss_limit_usd": _number(payload.get("dailyLossLimitUsd"), "每日亏损停机线"),
        "max_position_pct": _number(payload.get("maxPositionPct"), "单股仓位上限"),
        "max_gross_pct": _number(payload.get("maxGrossPct"), "组合总仓位上限"),
    }
    raw_orders = _number(payload.get("maxOrdersPerDay"), "每日委托上限")
    if values["max_order_notional_usd"] < MIN_ORDER_NOTIONAL:
        raise LiveTradingError(f"最大单笔金额不能低于 {MIN_ORDER_NOTIONAL:.0f} 美元", 400)
    if values["daily_loss_limit_usd"] <= 0:
        raise LiveTradingError("每日亏损停机线必须大于 0", 400)
    if not 1 <= values["max_position_pct"] <= MAX_POSITION_WEIGHT * 100:
        raise LiveTradingError("单股仓位上限必须在 1% 到 20% 之间", 400)
    if not 1 <= values["max_gross_pct"] <= MAX_GROSS_EXPOSURE * 100:
        raise LiveTradingError("组合总仓位上限必须在 1% 到 100% 之间", 400)
    if not raw_orders.is_integer() or not 1 <= raw_orders <= MAX_AUTO_ORDERS_PER_DAY:
        raise LiveTradingError(f"每日委托上限必须是 1 到 {MAX_AUTO_ORDERS_PER_DAY} 的整数", 400)
    values["max_orders_per_day"] = int(raw_orders)
    return values


def configure_automation(payload: dict, runtime: dict | None = None) -> dict:
    if not isinstance(payload, dict):
        raise LiveTradingError("自动实盘设置格式无效", 400)
    if str(payload.get("action") or "") == "enable":
        _refuse_legacy_order("启用AI自动交易")
    action = str(payload.get("action") or "")
    with _LOCK:
        ledger = _read_ledger()
        if action == "disable":
            if ledger is not None:
                config = ledger.setdefault("automation", _automation_defaults())
                config["enabled"] = False
                config["stop_reason"] = "用户已停止自动交易"
                config["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                _write_ledger(ledger)
            return {"automation": _automation_public(ledger)}
        if ledger is None:
            raise LiveTradingError("请先初始化实盘管理范围", 409)

        config = ledger.setdefault("automation", _automation_defaults())
        if action == "save":
            if config.get("enabled"):
                raise LiveTradingError("请先停止自动交易，再修改风险参数", 409)
            config.update(_automation_parameters(payload))
            config["stop_reason"] = "风险参数已保存；等待明确启用"
            config["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            _write_ledger(ledger)
            return {"automation": _automation_public(ledger)}
        if action != "enable":
            raise LiveTradingError("未知的自动实盘操作", 400)
        if payload.get("confirmation") != AUTO_CONFIRM_TEXT:
            raise LiveTradingError(f"请输入“{AUTO_CONFIRM_TEXT}”后才能启用", 400)
        if config.get("enabled"):
            return {"automation": _automation_public(ledger)}

        runtime = runtime or {}
        if not runtime.get("running"):
            raise LiveTradingError("请先启动盘中行情与 AI 监控，再启用自动交易", 409)
        if not runtime.get("deepseek_configured"):
            raise LiveTradingError("DeepSeek 尚未配置；AI 盘中风险门控不可用", 409)
        values = _automation_parameters(payload)
        client = _client()
        account_hash, account_number, details = _account(client)
        if _fingerprint(account_number) != ledger.get("account_fingerprint"):
            raise LiveTradingError("当前嘉信账户与本机实盘账本不一致", 409)
        if ledger.get("blocked_reason"):
            raise LiveTradingError(str(ledger["blocked_reason"]))
        positions = _positions(details)
        _check_baseline(ledger, positions)
        _reconcile_orders(client, account_hash, ledger)
        if ledger.get("pending_orders"):
            raise LiveTradingError("嘉信仍有未完成订单；同步完成后才能启用自动交易", 409)
        account_hash, account_number, details = _account(client)
        if _fingerprint(account_number) != ledger.get("account_fingerprint"):
            raise LiveTradingError("当前嘉信账户与本机实盘账本不一致", 409)
        _check_baseline(ledger, _positions(details))
        _balances_value, net_liquidation, _cash_available, _buying_power = _balances(details)
        if values["max_order_notional_usd"] > net_liquidation:
            raise LiveTradingError("最大单笔金额不能超过当前账户净值", 400)
        if values["daily_loss_limit_usd"] > net_liquidation:
            raise LiveTradingError("每日亏损停机线不能超过当前账户净值", 400)

        today = datetime.now(NEW_YORK).date().isoformat()
        if config.get("market_date") != today or config.get("day_start_net_liquidation") is None:
            config["market_date"] = today
            config["day_start_net_liquidation"] = net_liquidation
            config["orders_today"] = 0
            config["buys_today"] = 0
            config["traded_today"] = []
        else:
            day_start = _number(config.get("day_start_net_liquidation"), "今日账户净值基线")
            if day_start - net_liquidation >= values["daily_loss_limit_usd"]:
                raise LiveTradingError("今日已达到所设亏损停机线；请勿在当日重新启用自动交易", 409)

        config.update(values)
        config["enabled"] = True
        config["stop_reason"] = ""
        config["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        ledger["updated_at"] = config["updated_at"]
        _write_ledger(ledger)
        return {"automation": _automation_public(ledger)}


def managed_symbols() -> set[str]:
    with _LOCK:
        ledger = _read_ledger()
        if ledger is None:
            return set()
        return {
            str(ticker).upper()
            for ticker, quantity in (ledger.get("managed_quantity") or {}).items()
            if float(quantity or 0) > 0
        }


def process_automation(signals: list[dict], runtime: dict) -> dict:
    _refuse_legacy_order("AI自动下单")
    result = {"enabled": False, "submitted": [], "reason": ""}
    with _LOCK:
        try:
            ledger = _read_ledger()
            if ledger is None:
                return result
            config = ledger.setdefault("automation", _automation_defaults())
            if not config.get("enabled"):
                return result
            result["enabled"] = True
            if not runtime.get("running") or not runtime.get("market_open"):
                result["reason"] = "等待嘉信行情流与美股交易时段"
                return result

            now = time.time()
            last_check = float(config.get("last_account_check_at") or 0.0)
            pending_now = bool(ledger.get("pending_orders"))
            actionable_now = any(
                isinstance(row, dict)
                and row.get("action") in {"买入候选", "减仓提示"}
                and row.get("fresh")
                and _number(row.get("quote_age_seconds"), "行情延迟", optional=True) is not None
                and 0 <= float(row["quote_age_seconds"]) <= AUTO_SIGNAL_MAX_AGE_SECONDS
                for row in signals
            )
            if pending_now and now - last_check < 5:
                result["reason"] = "等待嘉信确认上一笔订单"
                return result
            if not actionable_now and now - last_check < 5:
                result["reason"] = "等待新的有效信号；风险与账户状态每 5 秒复核"
                return result
            config["last_account_check_at"] = now
            _write_ledger(ledger)

            client = _client()
            account_hash, account_number, details = _account(client)
            if _fingerprint(account_number) != ledger.get("account_fingerprint"):
                raise LiveTradingError("当前嘉信账户与本机实盘账本不一致")
            if ledger.get("blocked_reason"):
                raise LiveTradingError(str(ledger["blocked_reason"]))
            positions = _positions(details)
            _check_baseline(ledger, positions)
            _balances_value, net_liquidation, _cash_available, _buying_power = _balances(details)
            today = datetime.now(NEW_YORK).date().isoformat()
            if config.get("market_date") != today:
                config["market_date"] = today
                config["day_start_net_liquidation"] = net_liquidation
                config["orders_today"] = 0
                config["buys_today"] = 0
                config["traded_today"] = []
                config["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                ledger["updated_at"] = config["updated_at"]
                _write_ledger(ledger)
                result["reason"] = "已建立今日账户净值基线；下一轮检查风险限额"
                return result
            daily_limit = _number(config.get("daily_loss_limit_usd"), "每日亏损停机线")
            daily_start = _number(config.get("day_start_net_liquidation"), "今日账户净值基线")
            if daily_start - net_liquidation >= daily_limit:
                config["enabled"] = False
                config["stop_reason"] = "达到每日亏损停机线；自动交易已停止"
                config["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                ledger["updated_at"] = config["updated_at"]
                _write_ledger(ledger)
                result.update(enabled=False, reason=config["stop_reason"])
                return result
            _reconcile_orders(client, account_hash, ledger)
            if ledger.get("pending_orders"):
                result["reason"] = "等待嘉信确认上一笔订单"
                return result

            account_hash, account_number, details = _account(client)
            if _fingerprint(account_number) != ledger.get("account_fingerprint"):
                raise LiveTradingError("当前嘉信账户与本机实盘账本不一致")
            positions = _positions(details)
            _check_baseline(ledger, positions)
            _balances_value, net_liquidation, cash_available, _buying_power = _balances(details)
            daily_limit = _number(config.get("daily_loss_limit_usd"), "每日亏损停机线")
            daily_start = _number(config.get("day_start_net_liquidation"), "今日账户净值基线")
            if daily_start - net_liquidation >= daily_limit:
                config["enabled"] = False
                config["stop_reason"] = "达到每日亏损停机线；自动交易已停止"
                config["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                ledger["updated_at"] = config["updated_at"]
                _write_ledger(ledger)
                result.update(enabled=False, reason=config["stop_reason"])
                return result

            max_orders = int(config.get("max_orders_per_day") or 0)
            if int(config.get("orders_today") or 0) >= MAX_AUTO_ORDERS_PER_DAY:
                config["enabled"] = False
                config["stop_reason"] = "达到每日委托硬上限；自动交易已停止"
                config["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                ledger["updated_at"] = config["updated_at"]
                _write_ledger(ledger)
                result.update(enabled=False, reason=config["stop_reason"])
                return result

            ai_review_at = str(runtime.get("deepseek_review_at") or "")
            try:
                ai_age = time.time() - datetime.fromisoformat(ai_review_at).timestamp()
            except (TypeError, ValueError, OSError):
                ai_age = float("inf")
            ai_fresh = 0 <= ai_age <= 900
            market_risk = _number(runtime.get("market_risk_score"), "DeepSeek 市场风险", optional=True)
            candidates = [row for row in signals if isinstance(row, dict)]
            candidates.sort(key=lambda row: 0 if row.get("action") == "减仓提示" else 1)
            traded_today = set(config.get("traded_today") or [])
            managed = ledger.get("managed_quantity") or {}
            for signal in candidates:
                ticker = str(signal.get("ticker") or "").upper()
                if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", ticker):
                    continue
                action = signal.get("action")
                if action == "买入候选":
                    side = "BUY"
                    if int(config.get("buys_today") or 0) >= max_orders:
                        continue
                    ai_risk = _number(signal.get("ai_risk_score"), "个股风险", optional=True)
                    ai_confidence = _number(signal.get("ai_confidence"), "AI 信心", optional=True)
                    if (
                        not ai_fresh
                        or market_risk is None
                        or market_risk >= 0.65
                        or signal.get("ai_stance") != "积极"
                        or ai_risk is None
                        or ai_risk >= 0.70
                        or ai_confidence is None
                        or ai_confidence < 0.60
                    ):
                        continue
                elif action == "减仓提示":
                    side = "SELL"
                    managed_quantity = int(float(managed.get(ticker, 0) or 0))
                    if managed_quantity <= 0:
                        continue
                    return_5m = _number(signal.get("return_5m"), "五分钟收益", optional=True)
                    return_15m = _number(signal.get("return_15m"), "十五分钟收益", optional=True)
                    stop_loss = (return_5m is not None and return_5m <= -0.008) or (
                        return_15m is not None and return_15m <= -0.02
                    )
                    ai_exit = ai_fresh and signal.get("ai_stance") == "谨慎"
                    if not (stop_loss or ai_exit):
                        continue
                else:
                    continue

                if side == "BUY" and f"{ticker}:BUY" in traded_today:
                    continue
                if not signal.get("fresh") or _number(signal.get("quote_age_seconds"), "行情延迟", optional=True) is None:
                    continue
                signal_age = float(signal["quote_age_seconds"])
                if signal_age < 0 or signal_age > AUTO_SIGNAL_MAX_AGE_SECONDS:
                    continue
                signal_mark = _number(signal.get("mark"), "盘中参考价格", optional=True)
                signal_spread = _number(signal.get("spread_bps"), "盘中价差", optional=True)
                if signal_mark is None or signal_mark <= 0 or signal_spread is None or signal_spread > MAX_SPREAD_BPS:
                    continue

                try:
                    quote = _quotes(client, [ticker])[ticker]
                except LiveTradingError as error:
                    result["reason"] = str(error)
                    return result
                if quote["age_seconds"] > AUTO_SIGNAL_MAX_AGE_SECONDS:
                    result["reason"] = f"{ticker} 嘉信报价超过 15 秒；跳过本次信号"
                    return result
                actual_spread = (quote["ask"] - quote["bid"]) / ((quote["ask"] + quote["bid"]) / 2) * 10000
                reference = quote["ask"] if side == "BUY" else quote["bid"]
                if actual_spread > MAX_SPREAD_BPS or abs(reference / signal_mark - 1.0) > MAX_PRICE_DRIFT:
                    result["reason"] = f"{ticker} 价差或价格偏移超过限制；跳过本次信号"
                    return result
                price = _limit_price(side, quote)
                max_order = float(config.get("max_order_notional_usd") or 0)
                if side == "BUY":
                    target_cap = _number(signal.get("target_weight_cap"), "AI 单股目标上限", optional=True)
                    if target_cap is None or target_cap <= 0:
                        continue
                    per_position_cap = min(
                        float(config.get("max_position_pct") or 0) / 100.0,
                        target_cap,
                        MAX_POSITION_WEIGHT,
                    ) * net_liquidation
                    current_ticker_value = max(0.0, float((positions.get(ticker) or {}).get("market_value", 0.0)))
                    current_gross = sum(max(0.0, float(row.get("market_value") or 0)) for row in positions.values())
                    gross_room = net_liquidation * min(
                        float(config.get("max_gross_pct") or 0) / 100.0,
                        MAX_GROSS_EXPOSURE,
                    ) - current_gross
                    order_budget = min(
                        max_order,
                        per_position_cap - current_ticker_value,
                        gross_room,
                        cash_available,
                    )
                    quantity = math.floor(order_budget / price) if order_budget > 0 else 0
                    if ticker not in managed and sum(1 for item in managed.values() if float(item or 0) > 0) >= 5:
                        continue
                else:
                    order_budget = min(max_order, managed_quantity * price)
                    quantity = min(managed_quantity, math.floor(order_budget / price))
                notional = round(quantity * price, 2)
                if quantity < 1 or notional < MIN_ORDER_NOTIONAL:
                    continue

                spec = _order_spec(ticker, side, quantity, price)
                _wait_for_order_request_slot()
                _response(_broker_preview(client, account_hash, spec, "AI自动订单预览"), f"{ticker} 自动订单预览")
                _wait_for_order_request_slot()
                config["enabled"] = False
                config["stop_reason"] = "嘉信自动订单提交结果待核对"
                config["last_order"] = {
                    "ticker": ticker,
                    "side": side,
                    "quantity": quantity,
                    "limit_price": price,
                    "submitted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "status": "提交结果待核对",
                }
                ledger["blocked_reason"] = "自动订单提交状态待核对；请先检查嘉信订单"
                config["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                ledger["updated_at"] = config["updated_at"]
                _write_ledger(ledger)
                try:
                    response = _broker_place(client, account_hash, spec, "AI自动下单")
                except Exception:
                    ledger["blocked_reason"] = "嘉信自动订单提交结果不确定；请先在嘉信确认订单状态"
                    config["stop_reason"] = ledger["blocked_reason"]
                    config["last_order"]["status"] = "结果不确定"
                    config["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    ledger["updated_at"] = config["updated_at"]
                    _write_ledger(ledger)
                    result.update(enabled=False, reason=config["stop_reason"])
                    return result
                if response.status_code >= 500:
                    ledger["blocked_reason"] = "嘉信自动订单提交结果不确定；请先在嘉信确认订单状态"
                    config["stop_reason"] = ledger["blocked_reason"]
                    config["last_order"]["status"] = "结果不确定"
                    config["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    ledger["updated_at"] = config["updated_at"]
                    _write_ledger(ledger)
                    result.update(enabled=False, reason=config["stop_reason"])
                    return result
                if response.status_code >= 400:
                    ledger["blocked_reason"] = ""
                    config["stop_reason"] = f"嘉信拒绝自动订单，HTTP {response.status_code}；自动交易已停止"
                    config["last_order"]["status"] = "嘉信拒绝"
                    config["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    ledger["updated_at"] = config["updated_at"]
                    _write_ledger(ledger)
                    result.update(enabled=False, reason=config["stop_reason"])
                    return result
                location = str(response.headers.get("Location") or "")
                match = re.search(r"/orders/(\d+)(?:\?.*)?$", location)
                if not match:
                    ledger["blocked_reason"] = "嘉信已接受自动订单但没有返回可核对的订单编号；请先检查订单状态"
                    config["stop_reason"] = ledger["blocked_reason"]
                    config["last_order"]["status"] = "订单编号缺失"
                    config["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    ledger["updated_at"] = config["updated_at"]
                    _write_ledger(ledger)
                    result.update(enabled=False, reason=config["stop_reason"])
                    return result

                order_id = int(match.group(1))
                ledger.setdefault("pending_orders", []).append({
                    "order_id": order_id,
                    "ticker": ticker,
                    "instruction": side,
                    "quantity": quantity,
                    "filled_quantity": 0,
                })
                ledger["blocked_reason"] = ""
                config["orders_today"] = int(config.get("orders_today") or 0) + 1
                if side == "BUY":
                    config["buys_today"] = int(config.get("buys_today") or 0) + 1
                    config["traded_today"] = sorted(traded_today | {f"{ticker}:BUY"})
                config["last_order"] = {
                    "ticker": ticker,
                    "side": side,
                    "quantity": quantity,
                    "limit_price": price,
                    "order_id": order_id,
                    "submitted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "status": "等待嘉信成交同步",
                }
                config["enabled"] = True
                config["stop_reason"] = ""
                config["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                ledger["updated_at"] = config["updated_at"]
                _write_ledger(ledger)
                result["submitted"] = [{
                    "ticker": ticker,
                    "side": side,
                    "quantity": quantity,
                    "limit_price": price,
                    "estimated_notional": notional,
                    "order_id": order_id,
                }]
                result["reason"] = "自动订单已提交；等待嘉信成交同步"
                return result

            result["reason"] = "当前没有同时通过行情、AI 和账户风控的新信号"
            return result
        except LiveTradingError as error:
            try:
                ledger = locals().get("ledger")
                if isinstance(ledger, dict):
                    config = ledger.setdefault("automation", _automation_defaults())
                    config["enabled"] = False
                    config["stop_reason"] = str(error)
                    config["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    ledger["updated_at"] = config["updated_at"]
                    _write_ledger(ledger)
            except LiveTradingError:
                pass
            result.update(enabled=False, reason=str(error))
            return result
        except Exception as error:
            reason = f"自动执行异常：{type(error).__name__}；自动交易已停止"
            try:
                ledger = locals().get("ledger")
                if isinstance(ledger, dict):
                    config = ledger.setdefault("automation", _automation_defaults())
                    config["enabled"] = False
                    config["stop_reason"] = reason
                    config["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    ledger["updated_at"] = config["updated_at"]
                    _write_ledger(ledger)
            except Exception:
                pass
            result.update(enabled=False, reason=reason)
            return result
