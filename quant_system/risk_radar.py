"""实盘持仓风控雷达（100% 只读监控，绝不下任何单，绝不保存账号/哈希/令牌）。

功能：
  1. 只读拉取嘉信脱敏账户汇总（净资产、自有现金、融资借款、PDT 往返计数）与逐笔持仓；
  2. 为每只持仓与基准 SPY/QQQ 实时拉取嘉信免费期权链波动率曲面（30D/90D IV、期限倒挂比、25D 偏度）；
  3. 自动生成红/黄/蓝中文风险警报（单票极端集中、融资借贷陷阱、PDT 限制、近月波动率倒挂风暴、极端 IV）；
  4. 计算去集中度释放自有现金的纯算术情景（仅供人工评估参考，绝不自动交易）；
  5. 可选扫描前 5 大持仓最新 SEC EDGAR 8-K 重大公告（默认 0 DeepSeek 费用，传 --deepseek 才启用 AI 摘要）；
  6. 脱敏原子写入 `.runtime/quant_system/risk_radar.json` 供本机看板离线轮询展示。
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.options.schwab_chain import parse_schwab_chain, summarize_surface
from quant_system.paths import RISK_RADAR_PATH

FORBIDDEN_SECRET_KEYS = ("accountNumber", "hashValue", "access_token", "refresh_token", "api_secret", "apiSecret")
BENCHMARK_SYMBOLS = ("SPY", "QQQ")
_CRYPTO_VENUES = {"binance", "bybit", "okx"}
_CRYPTO_STABLE_COINS = {"USDT", "USDC", "FDUSD", "BUSD", "TUSD", "USDP", "DAI", "USD"}
_DEFAULT_SAVE_SENTINEL = Path("__DEFAULT_RADAR_PATH__")


def radar_path_for_venue(venue: str | None = None, base_path: Path | None = None) -> Path:
    """按交易渠道隔离风控雷达快照路径（嘉信保留 risk_radar.json，其他渠道独立存储防串台）。"""
    if base_path is not None:
        return Path(base_path)
    vid = str(venue or "schwab").strip().lower()
    if not vid or vid == "schwab":
        return RISK_RADAR_PATH
    safe_vid = "".join(ch for ch in vid if ch.isalnum() or ch in {"_", "-"}) or "venue"
    return RISK_RADAR_PATH.parent / f"risk_radar_{safe_vid}.json"


def _f(val, default: float = 0.0) -> float:
    try:
        x = float(val)
        return x if math.isfinite(x) else default
    except (TypeError, ValueError):
        return default


def _atomic_write_json(path: Path, payload: dict) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    for forbidden in FORBIDDEN_SECRET_KEYS:
        if forbidden in text:
            raise RuntimeError(f"安全阻断：风控雷达输出包含禁止字段 {forbidden}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix="radar-", suffix=".tmp", delete=False
        ) as fh:
            tmp = Path(fh.name)
            fh.write(text)
        os.replace(tmp, path)
    except OSError:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        raise


def sanitize_account_payload(payload: dict) -> tuple[dict, list[dict]]:
    """从嘉信 get_account JSON 脱敏提取账户指标与持仓列表，彻底剔除账号与哈希。"""
    sec = payload.get("securitiesAccount") if isinstance(payload, dict) else None
    if not isinstance(sec, dict):
        raise ValueError("嘉信账户返回结构无效（缺少 securitiesAccount）")

    bal = sec.get("currentBalances") or sec.get("initialBalances") or {}
    liq = _f(bal.get("liquidationValue", bal.get("equity")), 0.0)
    cash = _f(bal.get("cashBalance", bal.get("cashAvailableForTrading")), 0.0)
    margin_bal = _f(bal.get("marginBalance"), 0.0)
    avail_margin = _f(bal.get("availableFunds"), 0.0)
    bp_margin = _f(bal.get("buyingPower"), 0.0)
    dt_bp = _f(bal.get("dayTradingBuyingPower"), 0.0)
    round_trips = int(sec.get("roundTrips") or 0)
    is_dt = bool(sec.get("isDayTrader"))
    acct_type = str(sec.get("type") or "UNKNOWN").upper()
    is_borrowing = (cash < -1.0) or (abs(margin_bal) > 1.0)

    positions: list[dict] = []
    for row in sec.get("positions") or []:
        if not isinstance(row, dict):
            continue
        inst = row.get("instrument") or {}
        sym = str(inst.get("symbol") or row.get("symbol") or "").strip().upper()
        if not sym:
            continue
        asset_type = str(inst.get("assetType") or "EQUITY").upper()
        qty = _f(row.get("longQuantity", row.get("quantity")), 0.0)
        short_qty = _f(row.get("shortQuantity"), 0.0)
        if qty <= 1e-6 and short_qty <= 1e-6:
            continue
        avg_px = _f(row.get("averagePrice"), 0.0)
        mv = _f(row.get("marketValue"), 0.0)
        cost_basis = qty * avg_px if (qty > 0 and avg_px > 0) else 0.0
        raw_pnl = row.get("longOpenProfitLoss")
        pnl_usd = _f(raw_pnl, mv - cost_basis) if raw_pnl is not None else (mv - cost_basis)
        pnl_pct = (pnl_usd / cost_basis) if cost_basis > 0 else 0.0
        weight = (mv / liq) if liq > 0 else 0.0
        unit_price = (mv / qty) if qty > 0 else avg_px
        positions.append({
            "symbol": sym,
            "asset_type": asset_type,
            "quantity": round(qty, 4),
            "short_quantity": round(short_qty, 4),
            "avg_price": round(avg_px, 4),
            "last_price": round(unit_price, 4),
            "market_value_usd": round(mv, 2),
            "cost_basis_usd": round(cost_basis, 2),
            "open_pnl_usd": round(pnl_usd, 2),
            "open_pnl_pct": round(pnl_pct * 100.0, 2),
            "weight_pct": round(weight * 100.0, 2),
            "eligible_covered_call": bool(asset_type in {"EQUITY", "COLLECTIVE_INVESTMENT"} and qty >= 100.0),
        })

    positions.sort(key=lambda p: (-p["market_value_usd"], p["symbol"]))
    weights = [p["weight_pct"] / 100.0 for p in positions if p["weight_pct"] > 0]
    hhi = sum(w * w for w in weights)
    n_eff = (1.0 / hhi) if hhi > 1e-9 else 0.0
    top1 = positions[0]["weight_pct"] if positions else 0.0
    top3 = round(sum(p["weight_pct"] for p in positions[:3]), 2)
    total_mv = round(sum(p["market_value_usd"] for p in positions), 2)
    total_cost = round(sum(p["cost_basis_usd"] for p in positions), 2)
    total_pnl = round(sum(p["open_pnl_usd"] for p in positions), 2)
    total_pnl_pct = round((total_pnl / total_cost) * 100.0, 2) if total_cost > 0 else 0.0

    account = {
        "account_type": acct_type,
        "liquidation_value_usd": round(liq, 2),
        "total_market_value_usd": total_mv,
        "total_cost_basis_usd": total_cost,
        "total_open_pnl_usd": total_pnl,
        "total_open_pnl_pct": total_pnl_pct,
        "cash_balance_usd": round(cash, 2),
        "margin_balance_usd": round(margin_bal, 2),
        "is_borrowing_margin": is_borrowing,
        "available_funds_margin_usd": round(avail_margin, 2),
        "buying_power_margin_usd": round(bp_margin, 2),
        "day_trading_buying_power_usd": round(dt_bp, 2),
        "round_trips": round_trips,
        "is_day_trader": is_dt,
        "pdt_restricted": bool(liq < 25_000.0 and (round_trips >= 3 or (acct_type == "MARGIN" and dt_bp <= 0.0))),
        "n_positions": len(positions),
        "effective_holdings_n": round(n_eff, 2),
        "top1_weight_pct": round(top1, 2),
        "top3_weight_pct": top3,
    }
    return account, positions


def _surface_regime(iv_30d: float | None, term_ratio: float | None) -> str:
    if iv_30d is None and term_ratio is None:
        return "NO_OPTIONS"
    if term_ratio is not None and term_ratio > 1.0:
        return "BACKWARDATION_STORM"
    if iv_30d is not None and iv_30d >= 0.60:
        return "EXTREME_IV"
    return "NORMAL"


def compute_deconcentration_scenarios(account: dict, positions: list[dict]) -> list[dict]:
    """为权重 > 30% 的高集中持仓计算降至 30%/20% 释放的自有现金情景（纯算术参考，不下单）。"""
    liq = float(account.get("liquidation_value_usd") or 0.0)
    if liq <= 0:
        return []
    scenarios: list[dict] = []
    for p in positions:
        if p["weight_pct"] <= 30.0 or p["quantity"] <= 0 or p["market_value_usd"] <= 0:
            continue
        unit_px = p["market_value_usd"] / p["quantity"]
        if unit_px <= 0:
            continue
        targets = []
        for target_pct in (30.0, 20.0):
            target_val = liq * (target_pct / 100.0)
            trim_usd = max(0.0, p["market_value_usd"] - target_val)
            trim_sh = trim_usd / unit_px
            targets.append({
                "target_weight_pct": target_pct,
                "trim_shares": round(trim_sh, 4),
                "remaining_shares": round(max(0.0, p["quantity"] - trim_sh), 4),
                "freed_own_cash_usd": round(trim_usd, 2),
            })
        scenarios.append({
            "symbol": p["symbol"],
            "current_weight_pct": p["weight_pct"],
            "current_market_value_usd": p["market_value_usd"],
            "note": "纯算术参考（释放纯自有现金，零融资），系统绝不自动执行。",
            "targets": targets,
        })
    return scenarios


def evaluate_risk_alerts(account: dict, positions: list[dict], benchmarks: dict[str, dict]) -> list[dict]:
    """生成分层中文风控警报列表（red / yellow / info）。"""
    alerts: list[dict] = []

    # 1. 单票集中度警报
    for p in positions:
        w = p["weight_pct"]
        if w >= 50.0:
            alerts.append({
                "level": "red",
                "code": "SINGLE_STOCK_EXTREME",
                "title": f"单票极端集中：{p['symbol']} 占比 {w:.1f}%",
                "detail": (
                    f"{p['symbol']} 市值 ${p['market_value_usd']:,.2f}（浮盈亏 {p['open_pnl_usd']:+,.2f} / {p['open_pnl_pct']:+.1f}%），"
                    f"单票超过总权益 50%，整个账户有效分散度仅 {account['effective_holdings_n']:.1f} 只股票。"
                ),
            })
        elif w >= 25.0:
            alerts.append({
                "level": "yellow",
                "code": "SINGLE_STOCK_HIGH",
                "title": f"单票偏高集中：{p['symbol']} 占比 {w:.1f}%",
                "detail": f"{p['symbol']} 市值 ${p['market_value_usd']:,.2f}，超过单票 25% 警戒线。",
            })

    # 2. 融资借贷陷阱 / 已动用融资警报
    if account["is_borrowing_margin"]:
        alerts.append({
            "level": "red",
            "code": "MARGIN_DEBT_ACTIVE",
            "title": "检测到已动用融资借款",
            "detail": (
                f"当前现金余额 ${account['cash_balance_usd']:,.2f}、融资余额 ${account['margin_balance_usd']:,.2f}，"
                "嘉信融资利率约年化 11%–13%，请立刻核查并优先归还融资。"
            ),
        })
    elif account["cash_balance_usd"] < 100.0 and account["available_funds_margin_usd"] >= 100.0:
        alerts.append({
            "level": "yellow",
            "code": "MARGIN_TRAP_WARNING",
            "title": f"零自有现金（${account['cash_balance_usd']:.2f}）：${account['available_funds_margin_usd']:,.0f} 可用额为融资借贷",
            "detail": (
                f"嘉信显示的可用资金 ${account['available_funds_margin_usd']:,.2f}（购买力 ${account['buying_power_margin_usd']:,.2f}）"
                "几乎全部是年化 ~11%–13% 的保证金借款，绝不可当作自有现金开新仓或买期权。"
            ),
        })

    # 3. PDT 限制警报
    if account["pdt_restricted"]:
        alerts.append({
            "level": "red",
            "code": "PDT_RESTRICTED",
            "title": f"PDT 日内交易受限（权益 ${account['liquidation_value_usd']:,.0f} < $25,000，roundTrips={account['round_trips']}）",
            "detail": (
                f"当前日内购买力 ${account['day_trading_buying_power_usd']:,.2f}，严禁做当天买入当天卖出的日内当冲交易，"
                "否则将触发 90 天账户限制。"
            ),
        })

    # 4. 波动率期限倒挂风暴 & 极端 IV 警报
    back_syms: list[str] = []
    extreme_iv_syms: list[str] = []
    for p in positions:
        s = p.get("surface") or {}
        if s.get("term_ratio_30_90") is not None and s["term_ratio_30_90"] > 1.0:
            back_syms.append(f"{p['symbol']}({s['term_ratio_30_90']:.2f})")
        if s.get("iv_30d") is not None and s["iv_30d"] >= 0.60:
            extreme_iv_syms.append(f"{p['symbol']}({s['iv_30d']*100:.0f}%)")
    for bsym, bs in benchmarks.items():
        if bs.get("term_ratio_30_90") is not None and bs["term_ratio_30_90"] > 1.0:
            back_syms.append(f"{bsym}({bs['term_ratio_30_90']:.2f})")

    if back_syms:
        alerts.append({
            "level": "red" if len(back_syms) >= 3 else "yellow",
            "code": "VOL_BACKWARDATION_STORM",
            "title": f"波动率期限倒挂风暴（{len(back_syms)} 个标的近月 IV > 远月 IV）",
            "detail": (
                f"倒挂标的（30D/90D 比 > 1.0）：{', '.join(back_syms[:10])}。"
                "市场正在为近期大波动定价，严禁此时裸卖期权或加杠杆抄底。"
            ),
        })

    if extreme_iv_syms:
        alerts.append({
            "level": "yellow",
            "code": "EXTREME_HOLDING_IV",
            "title": f"持仓极端高隐波（30D IV ≥ 60%）：{', '.join(extreme_iv_syms)}",
            "detail": "高隐波意味短期大幅跳空风险，请严控单票权重。",
        })

    # 5. Covered Call 股数提示
    if positions and not any(p["eligible_covered_call"] for p in positions):
        alerts.append({
            "level": "info",
            "code": "NO_COVERED_CALL_ELIGIBLE",
            "title": "全部持仓均不足 100 股，暂不可做备兑看涨 (Covered Call)",
            "detail": "美股每张标准期权对应 100 股正股，当前所有持仓均不满足备兑卖权门槛。",
        })

    return alerts


def _fetch_schwab_account_live() -> dict:
    """只读拉取嘉信单账户资金与持仓原始 JSON（内部丢弃 accountHash，遇连接失效自动重置会话重试 1 次）。"""
    from quant_system.broker import schwab_oauth

    last_err: Exception | None = None
    for attempt in range(2):
        try:
            client = schwab_oauth.client()
            r_nums = client.get_account_numbers()
            if int(getattr(r_nums, "status_code", 0)) != 200:
                raise RuntimeError(f"嘉信读取账户列表失败：HTTP {getattr(r_nums, 'status_code', '?')}")
            rows = r_nums.json()
            if not isinstance(rows, list) or not rows:
                raise RuntimeError("嘉信未返回有效授权账户")
            acct_hash = str(rows[0].get("hashValue") or "").strip()
            if not acct_hash:
                raise RuntimeError("嘉信账户哈希为空")
            r_acc = client.get_account(acct_hash, fields=["positions"])
            if int(getattr(r_acc, "status_code", 0)) != 200:
                raise RuntimeError(f"嘉信读取持仓快照失败：HTTP {getattr(r_acc, 'status_code', '?')}")
            return r_acc.json()
        except Exception as err:  # noqa: BLE001
            last_err = err
            if attempt == 0:
                schwab_oauth.reset_client()
                continue
            raise
    raise RuntimeError(f"嘉信读取账户失败：{last_err}")  # pragma: no cover


def _fetch_schwab_chain_live(symbol: str, strike_count: int = 24) -> dict | None:
    from quant_system.broker import schwab_oauth

    sym = symbol.strip().upper()
    for attempt in range(2):
        try:
            client = schwab_oauth.client()
            resp = client.get_option_chain(sym, strike_count=strike_count)
            if int(getattr(resp, "status_code", 0)) != 200:
                return None
            data = resp.json()
            return data if isinstance(data, dict) else None
        except Exception:  # noqa: BLE001
            if attempt == 0:
                schwab_oauth.reset_client()
                continue
            return None
    return None


def _build_crypto_spot_radar(
    venue_id: str,
    *,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    venue_client: Any = None,
    now: datetime,
) -> dict:
    """100% 只读构建 Binance / Bybit / OKX 加密现货实盘持仓风控雷达（零下单、零杠杆）。"""
    from quant_system.runtime_config import VENUE_PRESETS, load_runtime_config
    from quant_system.venues.factory import create_venue_client

    rt_cfg = load_runtime_config(runtime_config_path)
    client = venue_client or create_venue_client(venue_id, cfg=rt_cfg, secrets_path=secrets_path)
    v_meta = VENUE_PRESETS.get(venue_id, {})
    v_label = str(v_meta.get("label") or venue_id.upper())

    if hasattr(client, "has_credentials") and not client.has_credentials():
        raise RuntimeError(
            f"尚未配置 {venue_id.upper()} API Key / Secret，请在「设置 → 交易渠道与向导」保存密钥后再刷新实盘雷达。"
        )

    _acct_id, cash_usdt, raw_positions = client.account_snapshot()
    cash_total = max(0.0, float(cash_usdt or 0.0))

    # 区分真实可交易现货币种、其它稳定币现金与币安 Simple Earn 活期映射凭证 (LD*)
    tradeable_raw: dict[str, Any] = {}
    earn_dust_notes: list[str] = []
    stable_extras: list[str] = []
    for sym_key, pos in (raw_positions or {}).items():
        qty = float(getattr(pos, "quantity", 0.0) or 0.0)
        if qty <= 1e-10:
            continue
        base_coin = sym_key[:-4] if sym_key.endswith("USDT") and len(sym_key) > 4 else sym_key
        if base_coin in _CRYPTO_STABLE_COINS:
            cash_total += qty
            if qty >= 0.01:
                stable_extras.append(f"{base_coin} ${qty:,.2f}")
            continue
        if venue_id == "binance" and base_coin.startswith("LD") and len(base_coin) >= 4:
            earn_dust_notes.append(f"{base_coin} ({qty:.8g})")
            continue
        tradeable_raw[sym_key] = pos

    quotes_map: dict[str, Any] = {}
    if tradeable_raw:
        try:
            quotes_map = client.quotes(list(tradeable_raw.keys())) or {}
        except Exception:  # noqa: BLE001
            quotes_map = {}

    positions: list[dict] = []
    dust_assets: list[str] = []
    for sym, pos in tradeable_raw.items():
        qty = float(getattr(pos, "quantity", 0.0) or 0.0)
        q = quotes_map.get(sym)
        last_px = 0.0
        if q is not None:
            last_px = _f(getattr(q, "last", 0.0) or getattr(q, "mid", 0.0), 0.0)
        if last_px <= 0.0:
            last_px = _f(getattr(pos, "avg_price", 0.0), 0.0)
        mv = qty * last_px if last_px > 0.0 else _f(getattr(pos, "market_value", 0.0), 0.0)
        if mv < 0.01:
            dust_assets.append(f"{sym.replace('USDT', '')} ({qty:.6g})")
            continue
        positions.append({
            "symbol": sym,
            "asset_type": "CRYPTO_SPOT",
            "quantity": round(qty, 6),
            "short_quantity": 0.0,
            "avg_price": round(last_px, 6),
            "last_price": round(last_px, 6),
            "market_value_usd": round(mv, 2),
            "cost_basis_usd": round(mv, 2),
            "open_pnl_usd": 0.0,
            "open_pnl_pct": 0.0,
            "weight_pct": 0.0,
            "eligible_covered_call": False,
            "surface": {
                "symbol": sym, "spot": round(last_px, 4), "iv_30d": None, "iv_90d": None,
                "term_ratio_30_90": None, "skew_25d": None, "put_call_vol_ratio": None,
                "n_contracts": 0, "regime": "CRYPTO_SPOT",
            },
        })

    total_mv = round(sum(p["market_value_usd"] for p in positions), 2)
    liq = round(cash_total + total_mv, 2)
    for p in positions:
        p["weight_pct"] = round((p["market_value_usd"] / liq) * 100.0, 2) if liq > 0 else 0.0
    positions.sort(key=lambda p: (-p["market_value_usd"], p["symbol"]))

    weights = [p["weight_pct"] / 100.0 for p in positions if p["weight_pct"] > 0]
    hhi = sum(w * w for w in weights)
    n_eff = (1.0 / hhi) if hhi > 1e-9 else 0.0
    top1 = positions[0]["weight_pct"] if positions else 0.0
    top3 = round(sum(p["weight_pct"] for p in positions[:3]), 2)

    open_orders_cnt = 0
    try:
        open_orders_cnt = len(client.open_orders() or [])
    except Exception:  # noqa: BLE001
        open_orders_cnt = 0

    account = {
        "account_type": f"{venue_id.upper()}_SPOT",
        "liquidation_value_usd": liq,
        "total_market_value_usd": total_mv,
        "total_cost_basis_usd": total_mv,
        "total_open_pnl_usd": 0.0,
        "total_open_pnl_pct": 0.0,
        "cash_balance_usd": round(cash_total, 2),
        "margin_balance_usd": 0.0,
        "is_borrowing_margin": False,
        "available_funds_margin_usd": 0.0,
        "buying_power_margin_usd": round(cash_total, 2),
        "day_trading_buying_power_usd": round(cash_total, 2),
        "round_trips": 0,
        "is_day_trader": False,
        "pdt_restricted": False,
        "open_orders_count": open_orders_cnt,
        "n_positions": len(positions),
        "effective_holdings_n": round(n_eff, 2),
        "top1_weight_pct": round(top1, 2),
        "top3_weight_pct": top3,
    }

    alerts: list[dict] = []
    if liq < 0.01 and not positions:
        extra_note = ""
        if earn_dust_notes or dust_assets:
            items = ", ".join((earn_dust_notes + dust_assets)[:4])
            extra_note = f"（检测到极微量理财/灰尘余额：{items}，估值低于 $0.01 已自动过滤）"
        alerts.append({
            "level": "info",
            "code": "CRYPTO_SPOT_EMPTY",
            "title": f"{venue_id.upper()} 现货账户当前无持仓 / 可用余额 $0.00",
            "detail": (
                f"API 鉴权已通且为 100% 只读扫描。如你在 {venue_id.upper()} 存有资金，请确认资产已划转至"
                f"「现货账户 / 统一交易账户」，而非停留在资金账户、理财活期或合约账户{extra_note}。"
            ),
        })
    else:
        for p in positions:
            w = p["weight_pct"]
            if w >= 50.0:
                alerts.append({
                    "level": "red",
                    "code": "SINGLE_STOCK_EXTREME",
                    "title": f"单币极端集中：{p['symbol']} 占比 {w:.1f}%",
                    "detail": f"{p['symbol']} 现货估值 ${p['market_value_usd']:,.2f}，超过总净资产 50%，账户有效分散度仅 {n_eff:.1f}。",
                })
            elif w >= 30.0:
                alerts.append({
                    "level": "yellow",
                    "code": "SINGLE_STOCK_CONCENTRATED",
                    "title": f"单币高集中：{p['symbol']} 占比 {w:.1f}%",
                    "detail": f"{p['symbol']} 现货估值 ${p['market_value_usd']:,.2f}，超过 30% 单资产风控参考线。",
                })
        if cash_total < 10.0 and positions:
            alerts.append({
                "level": "yellow",
                "code": "LOW_STABLECOIN_BUFFER",
                "title": f"可用稳定币缓冲偏低 (${cash_total:,.2f})",
                "detail": "当前现货账户稳定币现金较少，建议保留适度 USDT 缓冲以应对剧烈波动。",
            })

    alerts.append({
        "level": "info",
        "code": "SPOT_CASH_ONLY_LOCK",
        "title": f"{venue_id.upper()} 纯现货只读风控已就绪（零杠杆 · 7×24 无 PDT 限制）",
        "detail": (
            f"底层已硬锁纯现货无杠杆（严禁永续/期货/借币）；当前未成交挂单 {open_orders_cnt} 笔。"
            + (f" 含稳定币明细：{', '.join(stable_extras)}。" if stable_extras else "")
        ),
    })

    # 加密综合交易所（Binance / Bybit / OKX）统一通过 PrismCore 协议只读探测永续合约实盘保证金与强平风险
    futures_summary: dict[str, Any] | None = None
    if venue_id in {"binance", "bybit", "okx"}:
        try:
            from quant_system.prism_core.exchanges.registry import get_omni_adapter

            adapter = get_omni_adapter(venue_id, secrets_path=secrets_path, timeout=8.0)
            futures_summary = adapter.account_summary()
            if futures_summary.get("status") == "ready":
                f_pos = futures_summary.get("positions") or []
                f_bal = float(futures_summary.get("margin_balance_usd") or 0.0)
                ex_name = adapter.profile.display_name
                if f_pos or f_bal > 0.01:
                    alerts.append({
                        "level": "yellow" if float(futures_summary.get("margin_ratio_pct") or 0.0) >= 35.0 else "info",
                        "code": f"{venue_id.upper()}_FUTURES_STATUS",
                        "title": f"{ex_name} 永续合约账户已同步：净权益 ${f_bal:,.2f}（{len(f_pos)} 个活跃仓位）",
                        "detail": (
                            f"维持保证金率 {futures_summary.get('margin_ratio_pct', 0):.2f}%，"
                            f"未实现盈亏 ${float(futures_summary.get('unrealized_pnl_usd') or 0.0):+,.2f}。"
                        ),
                    })
                    for fp in f_pos:
                        if str(fp.get("margin_mode")) == "CROSS":
                            alerts.append({
                                "level": "red",
                                "code": "FUTURES_CROSS_MARGIN_WARN",
                                "title": f"全仓保证金风险：{fp['symbol']} 当前为 CROSS 模式",
                                "detail": "建议切换为逐仓 ISOLATED 模式以实现单标的保证金隔离。",
                            })
                        buf = fp.get("liq_buffer_pct")
                        if buf is not None and float(buf) < 5.0:
                            alerts.append({
                                "level": "red",
                                "code": "FUTURES_LIQ_PROXIMITY",
                                "title": f"强平安全边际告急：{fp['symbol']} 距强平仅 {float(buf):.2f}%",
                                "detail": f"标记价 {fp.get('mark_price')}，强平价 {fp.get('liquidation_price')}，请立即补充保证金或减仓。",
                            })
        except Exception:  # noqa: BLE001
            futures_summary = None

    scenarios = compute_deconcentration_scenarios(account, positions)
    return {
        "read_only": True,
        "venue": venue_id,
        "venue_label": v_label,
        "market_track": "crypto_spot",
        "generated_utc": now.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "deepseek_used": False,
        "account": account,
        "futures_account": futures_summary,
        "benchmarks": {},
        "alerts": alerts,
        "positions": positions,
        "deconcentration_scenarios": scenarios,
        "dust_filtered": earn_dust_notes + dust_assets,
    }


def _build_ibkr_radar(
    *,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    venue_client: Any = None,
    now: datetime,
) -> dict:
    """100% 只读构建 IBKR 盈透证券美股实盘持仓风控雷达。"""
    from quant_system.runtime_config import VENUE_PRESETS, load_runtime_config
    from quant_system.venues.factory import create_venue_client

    rt_cfg = load_runtime_config(runtime_config_path)
    client = venue_client or create_venue_client("ibkr", cfg=rt_cfg, secrets_path=secrets_path)
    _acct_id, cash, raw_positions = client.account_snapshot()

    positions: list[dict] = []
    for sym, pos in (raw_positions or {}).items():
        qty = float(getattr(pos, "quantity", 0.0) or 0.0)
        if qty <= 1e-6:
            continue
        avg_px = _f(getattr(pos, "avg_price", 0.0), 0.0)
        mv = _f(getattr(pos, "market_value", qty * avg_px), qty * avg_px)
        cost = qty * avg_px if avg_px > 0 else mv
        pnl = mv - cost
        pnl_pct = (pnl / cost * 100.0) if cost > 0 else 0.0
        positions.append({
            "symbol": sym,
            "asset_type": "EQUITY",
            "quantity": round(qty, 4),
            "short_quantity": 0.0,
            "avg_price": round(avg_px, 4),
            "last_price": round(mv / qty, 4) if qty > 0 else round(avg_px, 4),
            "market_value_usd": round(mv, 2),
            "cost_basis_usd": round(cost, 2),
            "open_pnl_usd": round(pnl, 2),
            "open_pnl_pct": round(pnl_pct, 2),
            "weight_pct": 0.0,
            "eligible_covered_call": bool(qty >= 100.0),
            "surface": {
                "symbol": sym, "spot": None, "iv_30d": None, "iv_90d": None,
                "term_ratio_30_90": None, "skew_25d": None, "put_call_vol_ratio": None,
                "n_contracts": 0, "regime": "NO_OPTIONS",
            },
        })

    total_mv = round(sum(p["market_value_usd"] for p in positions), 2)
    liq = round(float(cash or 0.0) + total_mv, 2)
    for p in positions:
        p["weight_pct"] = round((p["market_value_usd"] / liq) * 100.0, 2) if liq > 0 else 0.0
    positions.sort(key=lambda p: (-p["market_value_usd"], p["symbol"]))
    weights = [p["weight_pct"] / 100.0 for p in positions if p["weight_pct"] > 0]
    hhi = sum(w * w for w in weights)
    n_eff = (1.0 / hhi) if hhi > 1e-9 else 0.0
    total_cost = round(sum(p["cost_basis_usd"] for p in positions), 2)
    total_pnl = round(sum(p["open_pnl_usd"] for p in positions), 2)

    account = {
        "account_type": "IBKR_CLIENT_PORTAL",
        "liquidation_value_usd": liq,
        "total_market_value_usd": total_mv,
        "total_cost_basis_usd": total_cost,
        "total_open_pnl_usd": total_pnl,
        "total_open_pnl_pct": round((total_pnl / total_cost * 100.0), 2) if total_cost > 0 else 0.0,
        "cash_balance_usd": round(float(cash or 0.0), 2),
        "margin_balance_usd": 0.0,
        "is_borrowing_margin": float(cash or 0.0) < -1.0,
        "available_funds_margin_usd": 0.0,
        "buying_power_margin_usd": round(max(0.0, float(cash or 0.0)), 2),
        "day_trading_buying_power_usd": 0.0,
        "round_trips": 0,
        "is_day_trader": False,
        "pdt_restricted": False,
        "n_positions": len(positions),
        "effective_holdings_n": round(n_eff, 2),
        "top1_weight_pct": round(positions[0]["weight_pct"], 2) if positions else 0.0,
        "top3_weight_pct": round(sum(p["weight_pct"] for p in positions[:3]), 2),
    }
    alerts = evaluate_risk_alerts(account, positions, {})
    return {
        "read_only": True,
        "venue": "ibkr",
        "venue_label": str(VENUE_PRESETS.get("ibkr", {}).get("label") or "IBKR"),
        "market_track": "us_equity",
        "generated_utc": now.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "deepseek_used": False,
        "account": account,
        "benchmarks": {},
        "alerts": alerts,
        "positions": positions,
        "deconcentration_scenarios": compute_deconcentration_scenarios(account, positions),
    }


def build_risk_radar_report(
    *,
    include_8k: bool = True,
    use_deepseek: bool = False,
    save_path: Path | None = _DEFAULT_SAVE_SENTINEL,
    account_fetcher: Callable[[], dict] | None = None,
    chain_fetcher: Callable[[str], dict | None] | None = None,
    eight_k_scanner: Callable[[list[str], bool], list[dict]] | None = None,
    now: datetime | None = None,
    venue: str | None = None,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    venue_client: Any = None,
) -> dict:
    """生成完整脱敏实盘持仓风控雷达报告并可选原子落盘（100% 只读，按渠道自动路由，绝不下单）。"""
    ref_now = now or datetime.now(timezone.utc)
    if account_fetcher is not None:
        eff_venue = str(venue or "schwab").strip().lower()
    elif venue is not None:
        eff_venue = str(venue).strip().lower() or "schwab"
    else:
        from quant_system.runtime_config import load_runtime_config

        eff_venue = str(load_runtime_config(runtime_config_path).venue or "schwab").strip().lower()

    if save_path == _DEFAULT_SAVE_SENTINEL:
        target_save: Path | None = radar_path_for_venue(eff_venue)
    else:
        target_save = save_path

    if account_fetcher is None and eff_venue in _CRYPTO_VENUES:
        report = _build_crypto_spot_radar(
            eff_venue,
            runtime_config_path=runtime_config_path,
            secrets_path=secrets_path,
            venue_client=venue_client,
            now=ref_now,
        )
        if target_save is not None:
            _atomic_write_json(target_save, report)
        return report

    if account_fetcher is None and eff_venue == "ibkr":
        report = _build_ibkr_radar(
            runtime_config_path=runtime_config_path,
            secrets_path=secrets_path,
            venue_client=venue_client,
            now=ref_now,
        )
        if target_save is not None:
            _atomic_write_json(target_save, report)
        return report

    raw_account = (account_fetcher or _fetch_schwab_account_live)()
    account, positions = sanitize_account_payload(raw_account)

    get_chain = chain_fetcher or (lambda sym: _fetch_schwab_chain_live(sym, strike_count=24))
    surface_cache: dict[str, dict] = {}

    def _get_surface(sym: str) -> dict:
        s = sym.upper()
        if s in surface_cache:
            return surface_cache[s]
        try:
            payload = get_chain(s)
        except Exception:  # noqa: BLE001
            payload = None
        if not payload:
            res = {
                "symbol": s, "spot": None, "iv_30d": None, "iv_90d": None,
                "term_ratio_30_90": None, "skew_25d": None, "put_call_vol_ratio": None,
                "n_contracts": 0, "regime": "NO_OPTIONS",
            }
            surface_cache[s] = res
            return res
        df = parse_schwab_chain(payload, captured_utc=ref_now.isoformat(timespec="seconds"))
        surf = asdict(summarize_surface(df))
        spot = surf["underlying_price"]
        res = {
            "symbol": s,
            "spot": round(float(spot), 2) if (spot is not None and math.isfinite(float(spot))) else None,
            "iv_30d": round(float(surf["iv_30d"]), 4) if surf["iv_30d"] is not None else None,
            "iv_90d": round(float(surf["iv_90d"]), 4) if surf["iv_90d"] is not None else None,
            "term_ratio_30_90": round(float(surf["term_ratio_30_90"]), 4) if surf["term_ratio_30_90"] is not None else None,
            "skew_25d": round(float(surf["skew_25d"]), 4) if surf["skew_25d"] is not None else None,
            "put_call_vol_ratio": round(float(surf["put_call_vol_ratio"]), 3) if surf["put_call_vol_ratio"] is not None else None,
            "n_contracts": int(surf["n_contracts"]),
            "regime": _surface_regime(surf["iv_30d"], surf["term_ratio_30_90"]),
        }
        surface_cache[s] = res
        return res

    for p in positions:
        p["surface"] = _get_surface(p["symbol"])

    benchmarks = {b: _get_surface(b) for b in BENCHMARK_SYMBOLS}

    # 可选扫描前 5 大持仓最新 SEC 8-K
    if include_8k and positions:
        top_syms = [p["symbol"] for p in positions[:5] if p["asset_type"] == "EQUITY"]
        if top_syms:
            scanner = eight_k_scanner
            if scanner is None:
                from quant_system.altdata.sec_8k_reader import scan_8k_events

                scanner = scan_8k_events
            try:
                rows_8k = scanner(top_syms, bool(use_deepseek))
            except Exception:  # noqa: BLE001
                rows_8k = []
            by_sym = {str(r.get("symbol") or "").upper(): r for r in rows_8k}
            for p in positions:
                rec = by_sym.get(p["symbol"])
                if rec and rec.get("filing"):
                    f = rec["filing"]
                    p["latest_8k"] = {
                        "filing_date": f.get("filing_date"),
                        "items": f.get("items") or [],
                        "url": f.get("url"),
                        "assessment": rec.get("assessment"),
                    }

    alerts = evaluate_risk_alerts(account, positions, benchmarks)
    scenarios = compute_deconcentration_scenarios(account, positions)

    report = {
        "read_only": True,
        "venue": "schwab",
        "venue_label": "嘉信理财 (Charles Schwab · 美股/ETF)",
        "market_track": "us_equity",
        "generated_utc": ref_now.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "deepseek_used": bool(use_deepseek),
        "account": account,
        "benchmarks": benchmarks,
        "alerts": alerts,
        "positions": positions,
        "deconcentration_scenarios": scenarios,
    }
    if target_save is not None:
        _atomic_write_json(target_save, report)
    return report


def format_risk_radar_summary(report: dict) -> str:
    """将风控雷达 JSON 格式化为清晰的中文终端诊断报告（无敏感账号信息）。"""
    acc = report.get("account") or {}
    lines = [
        "=== AI Quant 2.0 实盘持仓风控雷达（100% 只读，零下单，零账号落盘）===",
        f"更新 UTC：{report.get('generated_utc')} ｜ 账户类型：{acc.get('account_type')}",
        (
            f"总权益：${acc.get('liquidation_value_usd', 0):,.2f} ｜ "
            f"总浮动盈亏：{acc.get('total_open_pnl_usd', 0):+,.2f} ({acc.get('total_open_pnl_pct', 0):+.2f}%) ｜ "
            f"自有现金：${acc.get('cash_balance_usd', 0):,.2f} ｜ "
            f"融资余额：${acc.get('margin_balance_usd', 0):,.2f} ｜ "
            f"可用融资额度(勿借)：${acc.get('available_funds_margin_usd', 0):,.2f}"
        ),
        (
            f"持仓数：{acc.get('n_positions', 0)} ｜ 有效分散度 N_eff：{acc.get('effective_holdings_n', 0):.2f} ｜ "
            f"Top1/Top3：{acc.get('top1_weight_pct', 0):.1f}% / {acc.get('top3_weight_pct', 0):.1f}% ｜ "
            f"PDT 往返：{acc.get('round_trips', 0)}"
        ),
        "",
        "--- 风险警报 ---",
    ]
    for al in report.get("alerts") or []:
        tag = {"red": "[红警]", "yellow": "[黄警]", "info": "[提示]"}.get(al.get("level", ""), "[提示]")
        lines.append(f"  {tag} {al.get('title')} — {al.get('detail')}")

    lines += [
        "",
        "--- 持仓与实时波动率曲面 ---",
        f"{'标的':<6} {'权重':>6} {'股数':>7} {'市值($)':>9} {'浮盈亏($)':>10} {'30D IV':>7} {'期限比':>6} {'偏度':>7} {'最新8-K'}",
        "-" * 82,
    ]
    for p in report.get("positions") or []:
        from quant_system.symbol_names import cn_name

        s = p.get("surface") or {}
        iv30 = f"{s['iv_30d']*100:.1f}%" if s.get("iv_30d") is not None else "-"
        tr = f"{s['term_ratio_30_90']:.2f}" if s.get("term_ratio_30_90") is not None else "-"
        sk = f"{s['skew_25d']*100:+.1f}%" if s.get("skew_25d") is not None else "-"
        k8 = p.get("latest_8k") or {}
        k8_txt = f"{k8.get('filing_date', '')} ({','.join(k8.get('items') or [])})" if k8.get("filing_date") else "-"
        nm = cn_name(p["symbol"])
        sym_lbl = f"{p['symbol']} {nm}" if nm else p["symbol"]
        lines.append(
            f"{sym_lbl:<14} {p['weight_pct']:>5.1f}% {p['quantity']:>7.2f} "
            f"{p['market_value_usd']:>9,.2f} {p['open_pnl_usd']:>+10,.2f} "
            f"{iv30:>7} {tr:>6} {sk:>7} {k8_txt}"
        )

    bms = report.get("benchmarks") or {}
    if bms:
        bm_parts = []
        for bsym, bs in bms.items():
            iv = f"{bs['iv_30d']*100:.1f}%" if bs.get("iv_30d") is not None else "-"
            tr = f"{bs['term_ratio_30_90']:.2f}" if bs.get("term_ratio_30_90") is not None else "-"
            bm_parts.append(f"{bsym}: 30D IV {iv} / 期限比 {tr}")
        lines += ["", "大盘基准波动率：" + " ｜ ".join(bm_parts)]

    scens = report.get("deconcentration_scenarios") or []
    if scens:
        lines += ["", "--- 去集中度释放自有现金情景（纯算术参考，绝不自动下单）---"]
        for sc in scens:
            parts = [
                f"降至 {t['target_weight_pct']:.0f}% -> 减约 {t['trim_shares']:.2f} 股，释放纯自有现金 ${t['freed_own_cash_usd']:,.2f}"
                for t in sc["targets"]
            ]
            lines.append(f"  {sc['symbol']}（当前 {sc['current_weight_pct']:.1f}%）：" + "；".join(parts))

    return "\n".join(lines)
