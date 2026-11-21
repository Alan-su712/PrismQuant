"""嘉信逐笔行情与 DeepSeek 盘中风险影子信号。"""

from __future__ import annotations

import asyncio
import json
import math
import re
import sys
import threading
import time
from collections import deque
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research"
if str(RESEARCH) not in sys.path:
    sys.path.insert(0, str(RESEARCH))

import deepseek_service
import live_trading
import market_intelligence
import quantdinger_factor_research
import schwab_oauth
import us_largecap_model

STATE_PATH = ROOT / "console" / "daily_logs" / "intraday_runtime.json"
MAX_CANDIDATES = 25
MAX_AI_CANDIDATES = 8
QUOTE_MAX_AGE_SECONDS = 15
AI_MAX_AGE_SECONDS = 900
AI_REVIEW_INTERVAL_SECONDS = 300
INTELLIGENCE_MAX_AGE_SECONDS = 8 * 3600
MAX_SPREAD_BPS = 30
MAX_POSITION_WEIGHT = 0.20
MAX_GROSS_EXPOSURE = 1.0
NEW_YORK = ZoneInfo("America/New_York")
SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")


class IntradayError(RuntimeError):
    pass


def _number(value) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _timestamp(value) -> float | None:
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    stamp = result / 1000 if result > 10_000_000_000 else float(result)
    return stamp if stamp > 0 else None


def _market_open(now: datetime | None = None) -> bool:
    local = (now or datetime.now(timezone.utc)).astimezone(NEW_YORK)
    minute = local.hour * 60 + local.minute
    return local.weekday() < 5 and 570 <= minute < 960


class IntradayEngine:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._state = "已停止"
        self._started_at = ""
        self._connected_at = ""
        self._last_message_at = ""
        self._last_error = ""
        self._last_ai_error = ""
        self._intelligence_error = ""
        self._intelligence_refreshing = False
        self._last_ai_attempt = 0.0
        self._last_persist = 0.0
        self._model_version = ""
        self._signal_as_of = ""
        self._candidates: list[dict] = []
        self._qd_volume_ratio: dict[str, dict] = {}
        self._qd_factor_status: dict = {}
        self._vibe_factors: dict[str, dict] = {}
        self._weights: dict[str, float] = {}
        self._symbols: list[str] = []
        self._managed_tickers: set[str] = set()
        self._intelligence: dict = {}
        self._intelligence_by_ticker: dict[str, dict] = {}
        self._quotes: dict[str, dict] = {}
        self._bars: dict[str, deque] = {}
        self._overlay: dict = {}
        self._overlay_at = ""
        self._quote_count = 0
        self._events: deque = deque(maxlen=100)
        self._automatic_status: dict = {"enabled": False, "reason": "默认关闭", "submitted": []}
        self._auto_orders_sent = 0
        self._restore_events()

    def _restore_events(self) -> None:
        try:
            payload = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            rows = payload.get("events") if isinstance(payload, dict) else None
            if isinstance(rows, list):
                self._events.extend(row for row in rows[-100:] if isinstance(row, dict))
        except (OSError, json.JSONDecodeError):
            pass

    def _event(self, message: str, level: str = "info") -> None:
        self._events.append({
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "level": level,
            "message": str(message)[:240],
        })

    def _save_signal_context(self) -> None:
        path = us_largecap_model.SIGNAL_PATH
        try:
            signal = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raise IntradayError("尚无可用的本地模型信号；请先生成最新选股信号") from None
        if signal.get("model_version") != us_largecap_model.MODEL_VERSION:
            raise IntradayError("本地模型版本与信号不一致；请先更新选股信号")
        signal_day = date.fromisoformat(str(signal.get("as_of") or ""))
        if (datetime.now(timezone.utc).date() - signal_day).days > 7:
            raise IntradayError("本地模型候选超过 7 天；请先更新选股信号")
        candidates = signal.get("ai_candidates") or []
        clean = []
        for row in candidates[:MAX_CANDIDATES]:
            if not isinstance(row, dict):
                continue
            ticker = str(row.get("ticker") or "").upper()
            if SYMBOL_RE.fullmatch(ticker):
                clean.append({**row, "ticker": ticker})
        if not clean:
            raise IntradayError("本地模型没有有效的个股候选；未启动行情订阅")
        try:
            self._qd_factor_status = quantdinger_factor_research.live_volume_ratio_snapshot(
                [row["ticker"] for row in clean]
            )
            self._qd_volume_ratio = self._qd_factor_status.get("scores") or {}
            self._vibe_factors = self._qd_factor_status.get("vibe_factors") or {}
        except Exception as error:
            self._qd_volume_ratio = {}
            self._vibe_factors = {}
            self._qd_factor_status = {
                "as_of": "",
                "available_count": 0,
                "candidate_count": len(clean),
                "reason": f"QD 因子不可用：{type(error).__name__}",
            }
        weights = {}
        for row in signal.get("positions") or []:
            if not isinstance(row, dict):
                continue
            ticker = str(row.get("ticker") or "").upper()
            weight = _number(row.get("weight"))
            if ticker in {item["ticker"] for item in clean} and weight is not None and 0 < weight <= MAX_POSITION_WEIGHT:
                weights[ticker] = weight
        if sum(weights.values()) > MAX_GROSS_EXPOSURE + 1e-6:
            raise IntradayError("本地模型总仓位超过 100%；未启动行情订阅")
        self._model_version = str(signal.get("model_version") or "")
        self._signal_as_of = signal_day.isoformat()
        self._candidates = clean
        self._weights = weights
        try:
            self._managed_tickers = live_trading.managed_symbols()
        except Exception:
            self._managed_tickers = set()
        self._symbols = sorted({row["ticker"] for row in clean} | {"SPY", "QQQ"})
        snapshot = market_intelligence.status_payload()
        self._intelligence = snapshot if isinstance(snapshot, dict) else {}
        self._intelligence_by_ticker = {
            str(row.get("ticker") or "").upper(): row
            for row in self._intelligence.get("candidates", [])
            if isinstance(row, dict) and row.get("ticker")
        }

    def start(self) -> dict:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return self.status()
            if not schwab_oauth.ready():
                raise IntradayError("尚未完成嘉信官方行情授权")
            self._save_signal_context()
            self._stop.clear()
            self._state = "正在连接嘉信行情流"
            self._started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self._last_error = ""
            self._last_ai_error = ""
            self._event(f"启动影子行情引擎：{len(self._symbols) - 2} 只模型候选，模型信号日 {self._signal_as_of}")
            self._thread = threading.Thread(target=self._thread_main, name="intraday-shadow", daemon=True)
            self._thread.start()
            self._persist(force=True)
            return self.status()

    def stop(self) -> dict:
        with self._lock:
            self._stop.set()
            try:
                live_trading.configure_automation({"action": "disable"})
            except Exception as error:
                self._event(f"自动交易停止状态写入失败：{type(error).__name__}", "error")
            if self._thread and self._thread.is_alive():
                self._state = "正在停止"
            else:
                self._state = "已停止"
            self._event("停止盘中行情与 AI 自动交易；嘉信未完成订单未撤销")
            self._persist(force=True)
            return self.status()

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._run())
        except Exception as error:
            with self._lock:
                self._state = "连接失败"
                self._last_error = f"行情流启动失败：{type(error).__name__}"
                self._event(self._last_error, "error")
                self._persist(force=True)

    async def _run(self) -> None:
        retry_seconds = 3
        try:
            from schwab.streaming import StreamClient
        except ImportError:
            with self._lock:
                self._state = "缺少依赖"
                self._last_error = "缺少嘉信行情流依赖；请安装项目依赖"
                self._event(self._last_error, "error")
                self._persist(force=True)
            return

        fields = [
            StreamClient.LevelOneEquityFields.BID_PRICE,
            StreamClient.LevelOneEquityFields.ASK_PRICE,
            StreamClient.LevelOneEquityFields.LAST_PRICE,
            StreamClient.LevelOneEquityFields.MARK,
            StreamClient.LevelOneEquityFields.QUOTE_TIME_MILLIS,
            StreamClient.LevelOneEquityFields.TRADE_TIME_MILLIS,
            StreamClient.LevelOneEquityFields.TOTAL_VOLUME,
            StreamClient.LevelOneEquityFields.REGULAR_MARKET_QUOTE,
            StreamClient.LevelOneEquityFields.REGULAR_MARKET_TRADE,
            StreamClient.LevelOneEquityFields.SECURITY_STATUS,
        ]
        intelligence_task = asyncio.create_task(self._refresh_intelligence_if_needed())
        while not self._stop.is_set():
            stream = None
            review_task = None
            try:
                stream = StreamClient(schwab_oauth.client(), enforce_enums=False)
                stream.add_level_one_equity_handler(self._on_message)
                await asyncio.wait_for(stream.login(), timeout=35)
                await asyncio.wait_for(
                    stream.level_one_equity_subs(self._symbols, fields=fields), timeout=20
                )
                with self._lock:
                    self._state = "行情流已连接"
                    self._connected_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    self._last_error = ""
                    self._event(f"嘉信行情流已订阅 {len(self._symbols)} 个代码")
                    self._persist(force=True)
                retry_seconds = 3
                review_task = asyncio.create_task(self._review_loop())
                next_automation_check = 0.0
                while not self._stop.is_set():
                    try:
                        await asyncio.wait_for(stream.handle_message(), timeout=1.0)
                    except asyncio.TimeoutError:
                        pass
                    if time.monotonic() >= next_automation_check:
                        with self._lock:
                            now = time.time()
                            signals = self._signals(now)
                            runtime = {
                                "running": True,
                                "market_open": _market_open(datetime.fromtimestamp(now, timezone.utc)),
                                "deepseek_configured": deepseek_service.configured(),
                                "deepseek_review_at": self._overlay_at,
                                "market_risk_score": self._overlay.get("market_risk_score"),
                            }
                        try:
                            automatic = await asyncio.to_thread(
                                live_trading.process_automation,
                                signals,
                                runtime,
                            )
                            managed_tickers = await asyncio.to_thread(live_trading.managed_symbols)
                        except Exception as error:
                            automatic = {
                                "enabled": False,
                                "submitted": [],
                                "reason": f"自动执行检查失败：{type(error).__name__}",
                            }
                            managed_tickers = self._managed_tickers
                        with self._lock:
                            submitted = automatic.get("submitted") or []
                            self._automatic_status = {
                                "enabled": bool(automatic.get("enabled")),
                                "reason": str(automatic.get("reason") or "")[:180],
                                "submitted_count": len(submitted),
                            }
                            self._managed_tickers = managed_tickers
                            if submitted:
                                self._auto_orders_sent += len(submitted)
                                for order in submitted:
                                    side = "买入" if order.get("side") == "BUY" else "卖出"
                                    self._event(
                                        f"AI 自动实盘已向嘉信提交 {order.get('ticker')} {side} 限价单；等待成交同步",
                                        "warning",
                                    )
                            self._persist(force=bool(submitted))
                        next_automation_check = time.monotonic() + 1
            except Exception as error:
                if not self._stop.is_set():
                    with self._lock:
                        self._state = "行情流重连中"
                        self._last_error = f"行情流中断：{type(error).__name__}"
                        self._event(self._last_error, "error")
                        self._persist(force=True)
                    await asyncio.sleep(retry_seconds)
                    retry_seconds = min(30, retry_seconds * 2)
            finally:
                if review_task:
                    review_task.cancel()
                    await asyncio.gather(review_task, return_exceptions=True)
                if stream:
                    try:
                        await asyncio.wait_for(stream.logout(), timeout=5)
                    except Exception:
                        pass
        intelligence_task.cancel()
        await asyncio.gather(intelligence_task, return_exceptions=True)
        with self._lock:
            self._state = "已停止"
            self._persist(force=True)

    async def _refresh_intelligence_if_needed(self) -> None:
        today = datetime.now(NEW_YORK).date().isoformat()
        captured = self._intelligence.get("captured_at") or ""
        try:
            age = time.time() - datetime.fromisoformat(captured).timestamp()
        except (TypeError, ValueError, OSError):
            age = float("inf")
        if self._intelligence.get("as_of") == today and 0 <= age <= INTELLIGENCE_MAX_AGE_SECONDS:
            return
        with self._lock:
            self._intelligence_refreshing = True
            self._intelligence_error = ""
            self._event("正在刷新当日公开新闻与财报快照")
            self._persist(force=True)
        try:
            snapshot = await asyncio.to_thread(
                market_intelligence.refresh,
                self._candidates,
                today,
            )
            with self._lock:
                self._intelligence = snapshot
                self._intelligence_by_ticker = {
                    str(row.get("ticker") or "").upper(): row
                    for row in snapshot.get("candidates", [])
                    if isinstance(row, dict) and row.get("ticker")
                }
                news_count = sum(bool(row.get("headlines")) for row in self._intelligence_by_ticker.values())
                financial_count = sum(
                    row.get("source_status", {}).get("sec") == "可用"
                    for row in self._intelligence_by_ticker.values()
                )
                self._event(f"公开资料刷新完成：新闻 {news_count} 只，财报 {financial_count} 只")
        except Exception as error:
            with self._lock:
                self._intelligence_error = f"公开资料刷新失败：{type(error).__name__}"
                self._event(self._intelligence_error, "error")
        finally:
            with self._lock:
                self._intelligence_refreshing = False
                self._persist(force=True)

    def _on_message(self, message: dict) -> None:
        received = datetime.now(timezone.utc).timestamp()
        rows = message.get("content") if isinstance(message, dict) else None
        if not isinstance(rows, list):
            return
        with self._lock:
            for row in rows:
                if not isinstance(row, dict):
                    continue
                ticker = str(row.get("SYMBOL") or "").upper()
                if ticker not in self._symbols:
                    continue
                bid = _number(row.get("BID_PRICE"))
                ask = _number(row.get("ASK_PRICE"))
                last = _number(row.get("LAST_PRICE"))
                mark = _number(row.get("MARK"))
                if mark is None and bid is not None and ask is not None and bid > 0 and ask >= bid:
                    mark = (bid + ask) / 2
                if mark is None or mark <= 0:
                    mark = last
                quote_time = _timestamp(row.get("QUOTE_TIME_MILLIS"))
                if quote_time is None:
                    quote_time = _timestamp(row.get("TRADE_TIME_MILLIS"))
                self._quotes[ticker] = {
                    "bid": bid,
                    "ask": ask,
                    "last": last,
                    "mark": mark,
                    "quote_time": quote_time,
                    "received_at": received,
                    "regular_market_quote": row.get("REGULAR_MARKET_QUOTE"),
                    "regular_market_trade": row.get("REGULAR_MARKET_TRADE"),
                }
                self._quote_count += 1
                self._last_message_at = datetime.fromtimestamp(received, timezone.utc).isoformat(timespec="seconds")
                if mark is not None and quote_time is not None:
                    bucket = int(quote_time // 60)
                    bars = self._bars.setdefault(ticker, deque(maxlen=90))
                    if not bars or bucket > bars[-1]["minute"]:
                        bars.append({"minute": bucket, "open": mark, "high": mark, "low": mark, "close": mark})
                    elif bucket == bars[-1]["minute"]:
                        bar = bars[-1]
                        bar["high"] = max(bar["high"], mark)
                        bar["low"] = min(bar["low"], mark)
                        bar["close"] = mark
            self._persist()

    def _features(self, ticker: str, now: float) -> dict:
        quote = self._quotes.get(ticker) or {}
        quote_time = quote.get("quote_time")
        age = None if quote_time is None else now - quote_time
        bid = quote.get("bid")
        ask = quote.get("ask")
        mark = quote.get("mark")
        spread = None
        if bid is not None and ask is not None and mark and mark > 0 and bid > 0 and ask >= bid:
            spread = (ask - bid) / mark * 10000
        bars = list(self._bars.get(ticker) or [])
        closes = [float(row["close"]) for row in bars]

        def period_return(minutes: int) -> float | None:
            if len(closes) <= minutes or closes[-minutes - 1] <= 0:
                return None
            return closes[-1] / closes[-minutes - 1] - 1.0

        returns = [right / left - 1.0 for left, right in zip(closes[-31:-1], closes[-30:]) if left > 0]
        volatility = None
        if len(returns) >= 10:
            mean = sum(returns) / len(returns)
            volatility = math.sqrt(sum((item - mean) ** 2 for item in returns) / (len(returns) - 1))
        return {
            "ticker": ticker,
            "bid": bid,
            "ask": ask,
            "last": quote.get("last"),
            "mark": mark,
            "quote_time": quote_time,
            "quote_age_seconds": None if age is None else round(age, 1),
            "fresh": age is not None and -5 <= age <= QUOTE_MAX_AGE_SECONDS,
            "spread_bps": None if spread is None else round(spread, 1),
            "return_1m": period_return(1),
            "return_5m": period_return(5),
            "return_15m": period_return(15),
            "volatility_1m": volatility,
        }

    def _ai_fresh(self, now: float) -> bool:
        if not self._overlay_at:
            return False
        try:
            age = now - datetime.fromisoformat(self._overlay_at).timestamp()
        except (TypeError, ValueError, OSError):
            return False
        return 0 <= age <= AI_MAX_AGE_SECONDS

    def _signals(self, now: float) -> list[dict]:
        market_open = _market_open(datetime.fromtimestamp(now, timezone.utc))
        spy = self._features("SPY", now)
        qqq = self._features("QQQ", now)
        market_risk = _number(self._overlay.get("market_risk_score"))
        risk_by_ticker = self._overlay.get("risk_by_ticker") or {}
        stance_by_ticker = self._overlay.get("stance_by_ticker") or {}
        confidence_by_ticker = self._overlay.get("confidence_by_ticker") or {}
        signals = []
        for candidate in self._candidates:
            ticker = candidate["ticker"]
            features = self._features(ticker, now)
            ai_risk = _number(risk_by_ticker.get(ticker))
            ai_stance = stance_by_ticker.get(ticker)
            ai_confidence = _number(confidence_by_ticker.get(ticker))
            held_weight = self._weights.get(ticker, 0.0)
            action = "观察"
            reason = "等待足够的盘中样本"
            if not market_open:
                reason = "美股休市；不产生新增信号"
            elif not features["fresh"]:
                reason = "行情超过 15 秒或报价时间缺失"
            elif features["spread_bps"] is None or features["spread_bps"] > MAX_SPREAD_BPS:
                reason = "买卖价差缺失或超过本地流动性上限"
            elif (held_weight or ticker in self._managed_tickers) and (
                (features["return_5m"] is not None and features["return_5m"] <= -0.008)
                or (features["return_15m"] is not None and features["return_15m"] <= -0.02)
                or ai_stance == "谨慎"
            ):
                action, reason = "减仓提示", "本地短周期回撤条件触发；仅提示，不自动下单"
            elif not self._ai_fresh(now) or market_risk is None or ai_risk is None or ai_confidence is None:
                reason = "等待新鲜的 DeepSeek 风险评估"
            elif market_risk >= 0.65 or ai_risk >= 0.70:
                reason = "DeepSeek 动态风险门控阻止新增仓位"
            elif ai_stance != "积极" or ai_confidence < 0.60:
                reason = "DeepSeek 尚未给出足够信心的积极研究立场"
            elif not (spy["fresh"] and qqq["fresh"]):
                reason = "SPY 或 QQQ 行情不新鲜；市场方向过滤关闭"
            elif spy["return_5m"] is None or qqq["return_5m"] is None:
                reason = "等待 SPY 与 QQQ 至少 6 根分钟线"
            elif not (spy["return_5m"] > -0.001 and qqq["return_5m"] > -0.001):
                reason = "大盘短周期趋势过滤未通过"
            elif not (features["return_5m"] is not None and features["return_15m"] is not None):
                reason = "等待个股至少 16 根分钟线"
            elif (
                self._intelligence_error
                or self._intelligence_refreshing
                or self._intelligence.get("as_of") != datetime.now(NEW_YORK).date().isoformat()
            ):
                reason = "当日公开资料缺失或刷新失败；新增仓位已阻止"
            elif not (self._intelligence_by_ticker.get(ticker) or {}).get("eligible"):
                reason = "公开财报与近 7 日新闻未同时通过校验"
            elif features["return_5m"] >= 0.0025 and features["return_15m"] >= 0.004:
                action, reason = "买入候选", "本地趋势通过且 DeepSeek 风险门控放行；仅影子信号"
            else:
                reason = "短周期趋势条件未触发"
            signals.append({
                **features,
                "action": action,
                "reason": reason,
                "model_rank_score": candidate.get("model_rank_score"),
                "rank_score": candidate.get("rank_score"),
                "model_weight": held_weight,
                "qd_volume_ratio_20": (self._qd_volume_ratio.get(ticker) or {}).get("value"),
                "qd_volume_ratio_as_of": (self._qd_volume_ratio.get(ticker) or {}).get("as_of", ""),
                "vibe_factors": self._vibe_factors.get(ticker) or {},
                "ai_risk_score": ai_risk,
                "ai_stance": ai_stance or "—",
                "ai_confidence": ai_confidence,
                "target_weight_cap": min(
                    MAX_POSITION_WEIGHT,
                    (held_weight or 0.05) * max(0.0, 1.0 - (ai_risk or 1.0)) * (ai_confidence or 0.0),
                ),
            })
        order = {"减仓提示": 0, "买入候选": 1, "观察": 2}
        return sorted(signals, key=lambda row: (order.get(row["action"], 3), -float(row.get("rank_score") or 0)))

    def _review_inputs(self) -> tuple[str, list[dict], dict]:
        now = time.time()
        captured = self._intelligence.get("captured_at") or ""
        try:
            captured_age = now - datetime.fromisoformat(captured).timestamp()
        except (TypeError, ValueError, OSError):
            raise IntradayError("公开财报与新闻快照缺少有效时间") from None
        if captured_age < 0 or captured_age > 48 * 3600:
            raise IntradayError("公开财报与新闻快照超过 48 小时；先更新公开资料")
        if self._intelligence.get("as_of") != datetime.now(NEW_YORK).date().isoformat():
            raise IntradayError("公开新闻快照不是当日资料；先刷新公开资料")
        if self._intelligence_error:
            raise IntradayError(self._intelligence_error)
        intel_rows = self._intelligence_by_ticker
        candidates = []
        for candidate in self._candidates:
            ticker = candidate["ticker"]
            features = self._features(ticker, now)
            intel = intel_rows.get(ticker) or {}
            if not features["fresh"] or not intel.get("headlines"):
                continue
            financials = intel.get("financials") or {}
            candidates.append({
                "ticker": ticker,
                "rank_score": candidate.get("rank_score"),
                "model_rank_score": candidate.get("model_rank_score"),
                "momentum_6m": candidate.get("momentum_6m"),
                "momentum_12_1": candidate.get("momentum_12_1"),
                "quantdinger_factors": {
                    "volume_ratio_20": (self._qd_volume_ratio.get(ticker) or {}).get("value"),
                    "as_of": (self._qd_volume_ratio.get(ticker) or {}).get("as_of", ""),
                    "source": "QuantDinger FactorRegistry / 嘉信日线缓存",
                },
                "vibe_factors": self._vibe_factors.get(ticker) or {},
                "financials": financials,
                "filings": (intel.get("filings") or [])[:2],
                "headlines": (intel.get("headlines") or [])[:2],
                "fundamentals_verified": bool(intel.get("source_status", {}).get("sec") == "可用"),
                "price_action": {
                    "return_1m": features["return_1m"],
                    "return_5m": features["return_5m"],
                    "return_15m": features["return_15m"],
                    "spread_bps": features["spread_bps"],
                    "volatility_1m": features["volatility_1m"],
                },
            })
            if len(candidates) >= MAX_AI_CANDIDATES:
                break
        if not candidates:
            raise IntradayError("没有同时具备新鲜行情与新闻的候选；DeepSeek 不发请求")
        as_of = datetime.now(timezone.utc).isoformat(timespec="seconds")
        market_context = {
            "as_of": as_of,
            "model_version": self._model_version,
            "signal_as_of": self._signal_as_of,
            "sec_configured": bool(self._intelligence.get("sec_configured")),
            "spy_return_5m": self._features("SPY", now)["return_5m"],
            "qqq_return_5m": self._features("QQQ", now)["return_5m"],
        }
        return as_of, candidates, market_context

    async def _review_loop(self) -> None:
        while not self._stop.is_set():
            await asyncio.sleep(2)
            if not _market_open() or not deepseek_service.configured():
                continue
            now = time.time()
            if now - self._last_ai_attempt < AI_REVIEW_INTERVAL_SECONDS:
                continue
            with self._lock:
                if self._intelligence_refreshing:
                    continue
                self._last_ai_attempt = now
            try:
                as_of, candidates, market_context = self._review_inputs()
                result = await asyncio.to_thread(
                    deepseek_service.intraday_risk_overlay,
                    as_of,
                    candidates,
                    market_context,
                )
                with self._lock:
                    self._overlay = result
                    self._overlay_at = as_of
                    self._last_ai_error = ""
                    self._event(
                        f"DeepSeek 盘中风险评估完成：{len(candidates)} 只候选，费用 {result.get('costUsd', 0):.6f} 美元"
                    )
                    self._persist(force=True)
            except Exception as error:
                with self._lock:
                    self._last_ai_error = str(error)[:200]
                    self._event(f"DeepSeek 风险评估未采用：{self._last_ai_error}", "error")
                    self._persist(force=True)

    def status(self) -> dict:
        with self._lock:
            now = time.time()
            quotes = [self._features(ticker, now) for ticker in self._symbols]
            fresh_count = sum(1 for row in quotes if row["fresh"])
            return {
                "running": bool(self._thread and self._thread.is_alive() and not self._stop.is_set()),
                "state": self._state,
                "started_at": self._started_at,
                "connected_at": self._connected_at,
                "last_message_at": self._last_message_at,
                "last_error": self._last_error,
                "model_version": self._model_version,
                "signal_as_of": self._signal_as_of,
                "quantdinger_factor": {
                    "factor_id": "volume_ratio",
                    "as_of": self._qd_factor_status.get("as_of", ""),
                    "available_count": self._qd_factor_status.get("available_count", 0),
                    "candidate_count": self._qd_factor_status.get("candidate_count", 0),
                    "reason": self._qd_factor_status.get("reason", "尚未计算"),
                },
                "vibe_factor": {
                    "available_count": self._qd_factor_status.get("vibe_factor_count", 0),
                    "source": self._qd_factor_status.get("vibe_factor_source", "尚未计算"),
                },
                "candidate_count": len(self._candidates),
                "symbol_count": len(self._symbols),
                "quote_updates": self._quote_count,
                "fresh_quotes": fresh_count,
                "market_open": _market_open(),
                "deepseek": {
                    "configured": deepseek_service.configured(),
                    "last_review_at": self._overlay_at,
                    "market_risk_score": self._overlay.get("market_risk_score"),
                    "risk_by_ticker": self._overlay.get("risk_by_ticker", {}),
                    "stance_by_ticker": self._overlay.get("stance_by_ticker", {}),
                    "last_error": self._last_ai_error,
                    "intelligence_error": self._intelligence_error,
                    "intelligence_refreshing": self._intelligence_refreshing,
                    "cost_usd": self._overlay.get("costUsd"),
                    "intelligence_captured_at": self._intelligence.get("captured_at", ""),
                    "intelligence_as_of": self._intelligence.get("as_of", ""),
                    "sec_configured": bool(self._intelligence.get("sec_configured")),
                    "news_tickers": sum(bool(row.get("headlines")) for row in self._intelligence_by_ticker.values()),
                    "financial_tickers": sum(row.get("source_status", {}).get("sec") == "可用" for row in self._intelligence_by_ticker.values()),
                },
                "quotes": quotes,
                "signals": self._signals(now),
                "events": list(self._events)[-20:],
                "automation": dict(self._automatic_status),
                "mode": "嘉信实时行情 + DeepSeek 风险判断；自动实盘需单独启用",
                "max_order_requests_per_second": 2,
                "max_order_requests_per_minute": 120,
                "orders_sent": self._auto_orders_sent > 0,
            }

    def _persist(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._last_persist < 5:
            return
        self._last_persist = now
        try:
            STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "state": self._state,
                "started_at": self._started_at,
                "connected_at": self._connected_at,
                "last_message_at": self._last_message_at,
                "model_version": self._model_version,
                "signal_as_of": self._signal_as_of,
                "quote_updates": self._quote_count,
                "overlay_at": self._overlay_at,
                "events": list(self._events),
                "orders_sent": self._auto_orders_sent > 0,
                "automatic_status": self._automatic_status,
            }
            temporary = STATE_PATH.with_suffix(".tmp")
            temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(STATE_PATH)
        except OSError:
            self._event("无法写入盘中运行记录", "error")


_ENGINE = IntradayEngine()


def start() -> dict:
    return _ENGINE.start()


def stop() -> dict:
    return _ENGINE.stop()


def status() -> dict:
    return _ENGINE.status()
