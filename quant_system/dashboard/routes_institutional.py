"""机构级多市场桌面端核心接口路由：
- GET  /api/risk/portfolio-analytics : 真实协方差矩阵欧拉风险贡献 (MRC/CR)、VaR/CVaR、压力测试、跨市场敞口与 PnL Explain
- GET  /api/reconcile/status         : 三市场本地账本 vs 券商/交易所/链上状态实时对账快照
- POST /api/reconcile/run            : 触发一次全市场对账审计并写入防篡改审计链
- GET  /api/options/chain            : 美股期权链与 Black-Scholes Greeks / IV Skew / VRP 曲面
- GET  /api/crypto/carry-overview    : 加密货币 Delta-Neutral Carry、资金费率热图与现期基差总览
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import re
import threading
import time
import urllib.error
import urllib.request
from collections import Counter, OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from quant_system.engine.journal import sanitize_text

INSTITUTIONAL_GET_PATHS: frozenset[str] = frozenset(
    {
        "/api/risk/portfolio-analytics",
        "/api/reconcile/status",
        "/api/options/chain",
        "/api/crypto/carry-overview",
    }
)

INSTITUTIONAL_POST_PATHS: frozenset[str] = frozenset(
    {
        "/api/reconcile/run",
        "/api/copilot/chat",
    }
)

_OPT_CHAIN_CACHE_LOCK = threading.Lock()
_OPT_CHAIN_CACHE: OrderedDict[tuple, tuple[float, dict[str, Any]]] = OrderedDict()
_OPT_CHAIN_TTL_SEC = 120.0
_MAX_OPT_CHAIN_CACHE_ENTRIES = 64
_OPTION_SYMBOL_RE = re.compile(r"^[A-Z0-9._^-]{1,16}$")
_THINK_TAG_RE = re.compile(r"<think>.*?</think>", flags=re.DOTALL | re.IGNORECASE)


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_json_safe(path: Path | None) -> dict[str, Any]:
    if path is None or not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        v = float(val)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def _resolve_runtime_file(srv: Any, attr_name: str, default_path: Path) -> Path:
    """读取 DashboardServer 上的显式路径；生产默认 None 时回落到标准运行时文件。"""
    val = getattr(srv, attr_name, None)
    if isinstance(val, (str, Path)):
        return Path(val)
    return default_path


def _resolve_radar_path(srv: Any) -> Path | None:
    """解析嘉信理财 (Charles Schwab) 真实实盘只读快照路径（显式路径优先以保留测试隔离；生产默认优先读 risk_radar.json，避免主渠道为 binance 时读到空的 risk_radar_binance.json）。"""
    explicit = getattr(srv, "risk_radar_path", None)
    if isinstance(explicit, (str, Path)):
        return Path(explicit)
    try:
        from quant_system.paths import RISK_RADAR_PATH

        if RISK_RADAR_PATH.is_file():
            doc = _read_json_safe(RISK_RADAR_PATH)
            raw_acct = doc.get("account")
            acct: dict[str, Any] = raw_acct if isinstance(raw_acct, dict) else {}
            if _safe_float(acct.get("liquidation_value_usd"), 0.0) > 0.0 or bool(doc.get("positions")):
                return RISK_RADAR_PATH
    except Exception:  # noqa: BLE001
        pass
    resolver = getattr(srv, "resolved_risk_radar_path", None)
    if callable(resolver):
        try:
            raw_p = resolver()
            if isinstance(raw_p, (str, Path)):
                cand = Path(raw_p)
                if cand.is_file():
                    return cand
        except Exception:  # noqa: BLE001
            pass
    try:
        from quant_system.paths import RISK_RADAR_PATH

        if RISK_RADAR_PATH.is_file():
            return RISK_RADAR_PATH
    except Exception:  # noqa: BLE001
        pass
    return None


def _load_core_docs(srv: Any) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    from quant_system.paths import PAPER_LEDGER_PATH, RUNTIME, STATUS_PATH

    status_doc = _read_json_safe(_resolve_runtime_file(srv, "status_path", STATUS_PATH))
    paper_doc = _read_json_safe(_resolve_runtime_file(srv, "paper_ledger_path", PAPER_LEDGER_PATH))
    radar_doc = _read_json_safe(_resolve_radar_path(srv))
    alpha_doc = _read_json_safe(_resolve_runtime_file(srv, "alpha_state_path", RUNTIME / "alpha_x_state.json"))
    return status_doc, paper_doc, radar_doc, alpha_doc


def _account_source_matches(doc: dict[str, Any], market: str, *, paper_venue: str = "") -> bool:
    """检查文件与账户、持仓行的显式身份。内层允许省略，不能与上层冲突。"""
    from quant_system.risk_radar import radar_source_matches
    from quant_system.runtime_config import is_crypto_venue

    venue = paper_venue or doc.get("venue")
    if not isinstance(venue, str):
        return False
    if market == "tradfi":
        if not paper_venue and not radar_source_matches(doc, venue, "us_equity"):
            return False
        mode, track, product = "paper" if paper_venue else "live", "us_equity", "equity"
    elif market == "crypto" and is_crypto_venue(venue):
        mode = doc.get("execution_mode", doc.get("mode"))
        if mode not in ("paper", "live"):
            return False
        track, product = "crypto_perp", "perpetual"
    elif market == "prediction" and venue == "polymarket_paper":
        mode, track, product = "paper", "prediction", "prediction"
    else:
        return False
    expected = {"venue": venue, "venue_id": venue, "broker": venue, "mode": mode, "execution_mode": mode,
                "market": track if paper_venue else market, "market_track": track, "product_type": product}
    positions = doc.get("positions", {})
    if not isinstance(positions, (dict, list)):
        return False

    def matches(row):
        return (isinstance(row, dict) and _valid_snapshot_time(row)
                and all(row.get(k, v) == v for k, v in expected.items()))

    if not matches(doc) or not matches(doc.get("account", {})):
        return False
    if market == "prediction":
        # 顶层标识模拟账本，持仓行记录实际市场。
        expected.update(venue="polymarket", venue_id="polymarket", broker="polymarket")
    rows = positions.values() if isinstance(positions, dict) else positions
    return all(matches(row) for row in rows)


def _account_snapshots(srv: Any, selected: str = ""):
    """从单一文件取得整份快照，不跨账户回填缺失字段。"""
    from quant_system.engine.paper_validation import paper_scope
    from quant_system.paths import PAPER_LEDGER_PATH, PREDICTION_PAPER_LEDGER_PATH, STATUS_PATH, crypto_alpha_state_path
    from quant_system.risk_radar import radar_path_for_venue
    from quant_system.runtime_config import DEFAULT_RUNTIME_CONFIG_PATH, is_crypto_venue

    def read(name: str, default: Path) -> dict[str, Any]:
        return _read_json_safe(_resolve_runtime_file(srv, name, default))

    cfg = _read_json_safe(_resolve_runtime_file(srv, "runtime_config_path", DEFAULT_RUNTIME_CONFIG_PATH))
    active = selected or str(cfg.get("venue") or "").strip().lower()
    paper = read("paper_ledger_path", PAPER_LEDGER_PATH)
    status = read("status_path", STATUS_PATH)
    for doc in (status, paper):
        scope = doc.get("paper_scope")
        if (not isinstance(scope, dict) or not isinstance(scope.get("paper_id"), str)
                or not re.fullmatch("[a-f0-9]{32}", scope["paper_id"])):
            continue
        venue, strategy = scope.get("venue"), scope.get("strategy_mode")
        if not isinstance(venue, str) or not isinstance(strategy, str) or not strategy.strip():
            continue
        try:
            expected = paper_scope(venue, strategy)
        except ValueError:
            continue
        if (expected["market"] != "us_equity" or selected and selected != venue
                or not _account_source_matches(doc, "tradfi", paper_venue=venue)
                or any(scope.get(k) != v or doc.get(k, v) != v for k, v in expected.items())
                or doc is status and (doc.get("mode") != "paper" or paper.get("paper_scope", scope) != scope)):
            continue
        yield "tradfi", venue, "paper", "tradfi_paper", doc
        break

    if active in {"schwab", "ibkr"} or getattr(srv, "risk_radar_path", None):
        radar = read("risk_radar_path", radar_path_for_venue(active))
        venue = radar.get("venue")
        if (not active or active == venue) and _account_source_matches(radar, "tradfi"):
            yield "tradfi", venue, "live", f"{venue}_live", radar

    if is_crypto_venue(active) or getattr(srv, "alpha_state_path", None):
        alpha = read("alpha_state_path", crypto_alpha_state_path(active))
        venue = alpha.get("venue")
        mode = alpha.get("execution_mode", alpha.get("mode"))
        if ((not selected and not is_crypto_venue(active) or active == venue)
                and _account_source_matches(alpha, "crypto")):
            yield "crypto", venue, mode, "alpha_x", alpha

    if not selected or selected == "polymarket":
        pred = read("prediction_paper_ledger_path", PREDICTION_PAPER_LEDGER_PATH)
        if _account_source_matches(pred, "prediction"):
            yield "prediction", "polymarket", "paper", "polymarket_paper", pred


def _sum_known(values):
    items = list(values)
    return sum(items) if items and None not in items else None


def _collect_unified_positions(srv: Any) -> tuple[list[dict[str, Any]], float | None, dict[str, Any]]:
    """保留各账户持仓和净值，缺失的数据不能用虚拟初始资金或开仓成本补足。"""
    positions, accounts = [], []
    meta = {"crypto_fees_usd": None, "crypto_funding_usd": None}
    for market, venue, mode, source, doc in _account_snapshots(srv):
        account = doc.get("account") if market == "tradfi" and mode == "live" else doc
        if not isinstance(account, dict):
            continue
        nav_key = ("liquidation_value_usd" if mode == "live" else "equity") if market == "tradfi" else "equity_usd"
        cash_key = ("cash_balance_usd" if mode == "live" else "cash") if market == "tradfi" else "cash_usd"
        nav, cash = _reconcile_number(account.get(nav_key)), _reconcile_number(account.get(cash_key))
        if market == "crypto":
            meta["crypto_fees_usd"] = _reconcile_number(doc.get("fees_paid_usd", doc.get("total_fees_usd")))
            meta["crypto_funding_usd"] = _reconcile_number(doc.get("funding_net_usd", doc.get("total_funding_usd")))
        raw = doc.get("positions")
        by_symbol = market == "crypto" or source == "tradfi_paper"
        complete = isinstance(raw, dict if by_symbol else list)
        if market == "prediction" and doc.get("arb_baskets"):
            complete = False
        items = raw.items() if isinstance(raw, dict) else list(enumerate(raw)) if isinstance(raw, list) else ()
        counts = Counter(str(row.get("symbol", key)).strip().upper() for key, row in items
                         if market != "prediction" and isinstance(row, dict))
        values = []
        identity = dict(market=market, venue=venue, mode=mode, source=source)
        for key, p in items:
            if not isinstance(p, dict) or (by_symbol and p.get("symbol", key) != key):
                complete = False
                continue
            if market == "prediction":
                symbol = p.get("market_id")
                qty = _reconcile_number(p.get("shares"))
                price = _reconcile_number(p.get("current_prob"))
                side = p.get("side")
                value = qty * price if qty is not None and price is not None and 0 <= price <= 1 else None
                if side not in ("YES", "NO") or qty is None or qty <= 0:
                    complete = False
                    continue
            else:
                symbol = p.get("symbol", key)
                qty = _reconcile_number(p.get("quantity", p.get("qty")))
                short = _reconcile_number(p.get("short_quantity", 0))
                if (qty is None or ("qty" in p and _reconcile_number(p["qty"]) != qty)
                        or short is None or short < 0 or short and (qty or market != "tradfi")
                        or not isinstance(symbol, str) or counts[symbol.strip().upper()] != 1):
                    complete = False
                    continue
                if short:
                    qty = -short
                side = p.get("side", "SHORT" if qty < 0 else "LONG")
                amounts = [_reconcile_number(p[k]) for k in ("market_value_usd", "market_value", "notional_usd") if k in p]
                value = amounts[0] if amounts else None
                price = _reconcile_number(p.get("mark_price", p.get("last_price")))
                if (len(set(amounts)) > 1 or side not in ("LONG", "SHORT")
                        or (price is not None and price <= 0)
                        or (market == "tradfi" and ((side == "SHORT") != (qty < 0)
                            or value is not None and (value < 0) != (qty < 0)))
                        or (market == "crypto" and (qty < 0 or value is not None and value < 0))
                        or (qty == 0 and value not in (None, 0))):
                    complete = False
                    continue
                if value is None and price is not None:
                    value = price * qty
            if not isinstance(symbol, str) or not symbol.strip() or qty is None:
                complete = False
                continue
            if qty == 0 and value in (0, None):
                continue
            if value is None or not math.isfinite(value):
                complete = False
                value = None
            else:
                value = -abs(value) if side in ("SHORT", "NO") else abs(value)
                values.append(value)
            positions.append({
                **identity, "symbol": symbol, "side": side, "qty": qty, "nav_usd": nav,
                "signed_notional_usd": value, "abs_notional_usd": abs(value) if value is not None else None,
                "unrealized_pnl_usd": _reconcile_number(p.get("open_pnl_usd", p.get("unrealized_pnl_usd"))),
            })
        accounts.append({**identity, "nav_usd": nav, "cash_usd": cash,
                         "gross_usd": sum(map(abs, values)) if complete else None,
                         "net_usd": sum(values) if complete else None})

    for market in ("tradfi", "crypto", "prediction"):
        group = [a for a in accounts if a["market"] == market]
        meta[f"{market}_nav_usd"] = group[0]["nav_usd"] if len(group) == 1 else None
        if market == "tradfi":
            meta["tradfi_cash_usd"] = group[0]["cash_usd"] if len(group) == 1 else None
    one_mode = len({a["mode"] for a in accounts}) == 1
    total = _sum_known(a["nav_usd"] for a in accounts) if one_mode else None
    return positions, total, {**meta, "accounts": accounts, "total_nav_usd": total}


def build_portfolio_analytics_payload(srv: Any) -> dict[str, Any]:
    """账户独立展示；只有同一模式且字段完整时才汇总。"""
    positions, total_nav, nav_meta = _collect_unified_positions(srv)
    accounts = nav_meta.pop("accounts", [])
    gross_usd = net_usd = None
    if total_nav is not None:
        gross_usd = _sum_known(a["gross_usd"] for a in accounts) if accounts else _sum_known(p["abs_notional_usd"] for p in positions)
        net_usd = _sum_known(a["net_usd"] for a in accounts) if accounts else _sum_known(p["signed_notional_usd"] for p in positions)

    euler_rows = []
    for p in sorted(positions, key=lambda x: x["abs_notional_usd"] or 0, reverse=True):
        nav = p.get("nav_usd", total_nav)
        value = p["signed_notional_usd"]
        weight = value / nav * 100 if nav is not None and nav > 0 and value is not None else None
        euler_rows.append({
            "symbol": p["symbol"], "market": p["market"], "source": p["source"], "side": p["side"],
            "venue": p.get("venue"), "mode": p.get("mode"),
            "weight_pct": round(abs(weight), 2) if weight is not None else None,
            "signed_weight_pct": round(weight, 2) if weight is not None else None,
            "annual_vol_pct": None, "beta": None, "marginal_risk_pct": None,
            "risk_contribution_pct": None, "component_var_95_usd": None,
            "unrealized_pnl_usd": p["unrealized_pnl_usd"],
        })

    # 账户级收费和资金费不再重复叠加持仓字段。缺少同期完整成本时不推算净盈亏。
    price_pnl = _sum_known(p["unrealized_pnl_usd"] for p in positions) if gross_usd is not None else None
    fees = nav_meta["crypto_fees_usd"] if total_nav is not None else None
    pnl_explain = {
        "price_delta_usd": price_pnl,
        "funding_carry_usd": nav_meta["crypto_funding_usd"] if total_nav is not None else None,
        "fees_usd": -abs(fees) if fees is not None else None,
        "est_slippage_usd": None,
        "net_total_usd": None,
    }

    cov_reason = "未接入对齐的历史多资产日收益矩阵，已禁用硬编码协方差/相关性先验，仅展示真实账本敞口与实际盈亏。"
    return {
        "ok": True,
        "source": "actual_ledger_only",
        "risk_model_available": False,
        "cov_available": False,
        "unavailable_reason": cov_reason,
        "methodology": "Actual Ledger Exposure Only (Synthetic Covariance Disabled)",
        "updated_at": _utc_iso(),
        "nav": nav_meta,
        "accounts": accounts,
        "exposure": {
            "gross_usd": round(gross_usd, 2) if gross_usd is not None else None,
            "net_usd": round(net_usd, 2) if net_usd is not None else None,
            "beta_adjusted_usd": None,
            "gross_leverage": round(gross_usd / total_nav, 3) if gross_usd is not None and total_nav > 0 else None,
            "net_leverage": round(net_usd / total_nav, 3) if net_usd is not None and total_nav > 0 else None,
            "portfolio_beta": None,
            "diversification_ratio": None,
        },
        "risk_metrics": {
            "available": False,
            "reason": cov_reason,
            "annualized_vol_pct": None,
            "var_95_1d_usd": None,
            "var_95_1d_pct": None,
            "var_99_1d_usd": None,
            "var_99_1d_pct": None,
            "cvar_95_1d_usd": None,
            "cvar_95_1d_pct": None,
            "cvar_99_1d_usd": None,
            "cvar_99_1d_pct": None,
        },
        "euler_risk_contributions": euler_rows,
        "correlation_matrix": {
            "available": False,
            "labels": [],
            "values": [],
        },
        "stress_tests": [],
        "pnl_explain": pnl_explain,
    }


def _reconcile_number(value: Any) -> float | None:
    if type(value) not in (int, float):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except OverflowError:
        return None


def _position_snapshot(doc: dict[str, Any]) -> dict[str, tuple[float, float | None]] | None:
    raw = doc.get("positions")
    if not isinstance(raw, dict):
        return None
    holdings = {}
    for symbol, pos in raw.items():
        if not symbol.strip() or not isinstance(pos, dict) or pos.get("symbol", symbol) != symbol:
            return None
        qty = _reconcile_number(pos.get("quantity", pos.get("qty")))
        cost = _reconcile_number(pos.get("avg_price"))
        if qty is None or ("qty" in pos and _reconcile_number(pos["qty"]) != qty):
            return None
        if "avg_price" in pos and cost is None:
            return None
        if doc.get("paper_scope"):
            # 美股模拟只持多头。即使两份快照写得相同，也不能把内部自相矛盾的记录判为一致。
            if qty < 0 or (qty and pos.get("side", "LONG") != "LONG"):
                return None
            values = [_reconcile_number(pos[k]) for k in ("market_value", "notional_usd", "market_value_usd") if k in pos]
            if (any(v is None or v < 0 or not qty and v != 0 for v in values)
                    or len(set(values)) > 1 or (cost is not None and cost < 0)):
                return None
        if qty:
            holdings[symbol] = (qty, cost)
    return holdings


def _valid_snapshot_time(doc: dict[str, Any]) -> bool:
    """逐个核对显式时点。未声明时点的旧文件不具备实时性证明。"""
    from quant_system.engine.paper_validation import evidence_time

    now = datetime.now(timezone.utc)
    for field in ("updated_at", "updated_utc", "generated_utc"):
        if field in doc:
            value = doc[field]
            if not isinstance(value, str):
                return False
            try:
                if evidence_time(value) > now:
                    return False
            except (ValueError, OverflowError):
                return False
    return True


def _same_paper_run(srv: Any, ledger: dict[str, Any], status: dict[str, Any]) -> bool:
    from quant_system.engine.paper_validation import paper_scope
    from quant_system.paths import PAPER_LEDGER_PATH, STATUS_PATH

    scope = ledger.get("paper_scope")
    if (not isinstance(scope, dict) or scope != status.get("paper_scope")
            or scope.get("market") != "us_equity"
            or not all(isinstance(scope.get(k), str) and scope[k].strip() for k in ("paper_id", "venue", "strategy_mode"))
            or not re.fullmatch(r"[0-9a-f]{32}", scope["paper_id"])
            or status.get("mode") != "paper" or not _valid_snapshot_time(status) or not _valid_snapshot_time(ledger)):
        return False
    for doc in (ledger, status):
        positions = doc.get("positions")
        if not isinstance(positions, dict) or not _account_source_matches(doc, "tradfi", paper_venue=scope["venue"]):
            return False
        for row in (doc, *positions.values()):
            if any(row.get(k, v) != v for k, v in scope.items()):
                return False
    try:
        expected = paper_scope(scope["venue"], scope["strategy_mode"])
        ledger_path = _resolve_runtime_file(srv, "paper_ledger_path", PAPER_LEDGER_PATH)
        status_path = _resolve_runtime_file(srv, "status_path", STATUS_PATH)
        return scope == {**expected, "paper_id": scope["paper_id"]} and not ledger_path.samefile(status_path)
    except (KeyError, TypeError, ValueError, OSError):
        return False


def build_reconcile_payload(srv: Any, *, record_audit: bool = False) -> dict[str, Any]:
    """只比较同一模拟账户的独立文件。单边快照不构成与券商的对账。"""
    from quant_system.paths import PREDICTION_PAPER_LEDGER_PATH

    status, paper, radar, alpha = _load_core_docs(srv)
    pred = _read_json_safe(_resolve_runtime_file(srv, "prediction_paper_ledger_path", PREDICTION_PAPER_LEDGER_PATH))
    rows: list[dict[str, Any]] = []

    def snapshot(domain: str, venue: str, nav: Any, positions: Any, *, external: bool = False,
                 account_venue: str | None = None, mode: str | None = None) -> dict[str, Any]:
        amount = _reconcile_number(nav)
        count = len(positions) if isinstance(positions, (list, dict)) else None
        present = amount is not None or bool(count)
        row = {
            "domain": domain, "venue": venue, "local_nav_usd": None, "venue_nav_usd": None,
            "account_venue": account_venue if present else None, "mode": mode if present else None,
            "diff_usd": None, "drift_bps": None, "local_positions": None, "venue_positions": None,
            "status": "UNVERIFIED" if present else "UNAVAILABLE",
            "note": "仅有单边快照，无法核对" if present else "无有效快照",
        }
        side = "venue" if external else "local"
        row[f"{side}_nav_usd"] = round(amount, 2) if amount is not None else None
        row[f"{side}_positions"] = count
        rows.append(row)
        return row

    if not _valid_snapshot_time(paper):
        paper = {}
    if not _account_source_matches(alpha, "crypto"):
        alpha = {}
    if not _account_source_matches(pred, "prediction"):
        pred = {}
    local_pos = _position_snapshot(paper)
    local = _reconcile_number(paper.get("equity"))
    row = snapshot("US Equities (Paper)", "Local Paper Engine", local, local_pos)
    if _same_paper_run(srv, paper, status):
        row.update(account_venue=paper["paper_scope"]["venue"], mode="paper")
        engine_pos = _position_snapshot(status)
        engine = _reconcile_number(status.get("equity"))
        row.update(venue_nav_usd=round(engine, 2) if engine is not None else None,
                   venue_positions=len(engine_pos) if engine_pos is not None else None,
                   status="UNVERIFIED", note="模拟账户的权益、现金或持仓证据不完整")
        diffs = []
        cash = _reconcile_number(paper.get("cash"))
        st_cash = _reconcile_number(status.get("cash"))
        if cash is not None and st_cash is not None and round(cash, 4) != round(st_cash, 4):
            diffs.append("现金")
        if local_pos is not None and engine_pos is not None:
            if local_pos.keys() != engine_pos.keys() or any(
                qty != engine_pos[s][0] or (cost is not None and engine_pos[s][1] is not None and cost != engine_pos[s][1])
                for s, (qty, cost) in local_pos.items()
            ):
                diffs.append("持仓")
        if local is not None and engine is not None:
            diff = engine - local
            bps = abs(diff) / abs(local) * 10000 if local else None
            row["diff_usd"] = _reconcile_number(round(diff, 2))
            row["drift_bps"] = _reconcile_number(round(bps, 2)) if bps is not None else None
            if abs(diff) > abs(local) * 0.0005:
                diffs.append("权益")
        if diffs:
            row.update(status="DRIFT", note="模拟账本与状态文件存在差异（" + "、".join(diffs) + "）")
        elif (local is not None and local > 0 and engine is not None
              and None not in (cash, st_cash, local_pos, engine_pos)
              and all(cost is not None and cost > 0 for book in (local_pos, engine_pos) for _, cost in book.values())):
            row.update(status="MATCHED", note="两份模拟快照的现金、持仓和权益在容差内一致，不含挂单")

    venue = radar.get("venue")
    if not _account_source_matches(radar, "tradfi"):
        radar, venue = {}, ""
    account = radar.get("account")
    snapshot("US Equities (Live)", venue.upper(),
             account.get("liquidation_value_usd") if isinstance(account, dict) else None,
             radar.get("positions"), external=True, account_venue=venue, mode="live")
    snapshot("Crypto Perps", "Alpha-X", alpha.get("equity_usd"), _position_snapshot(alpha),
             account_venue=alpha.get("venue"), mode=alpha.get("execution_mode", alpha.get("mode")))
    snapshot("Prediction Markets", "本地预测模拟账本", pred.get("equity_usd"), pred.get("positions"),
             account_venue=pred.get("venue"), mode="paper")

    drift_count = sum(r["status"] == "DRIFT" for r in rows)
    checked = sum(r["status"] in ("MATCHED", "DRIFT") for r in rows)
    seen = sum(r["status"] != "UNAVAILABLE" for r in rows)
    overall = "UNVERIFIED" if seen else "UNAVAILABLE"
    if drift_count:
        overall = "DRIFT_DETECTED"
    elif checked == len(rows):
        overall = "RECONCILED"
    summary = {
        "overall_status": overall, "drift_count": drift_count, "domains_checked": checked,
        "domains_seen": seen, "unverified_count": len(rows) - checked,
    }
    if record_audit:
        try:
            from quant_system.security.audit_chain import TamperEvidentAuditChain

            TamperEvidentAuditChain().append(
                "RECONCILE_RUN", {**summary, "domains": len(rows), "source": "desktop_institutional"},
            )
        except Exception:  # noqa: BLE001
            pass

    return {"ok": True, "updated_at": _utc_iso(), **summary, "rows": rows}


def _is_valid_option_symbol(sym: str) -> bool:
    return bool(sym) and ".." not in sym and bool(_OPTION_SYMBOL_RE.match(sym))


def _snapshot_child(path: Path) -> bool:
    """根目录已规范化。逐级拒绝重定向，不能跟随链接枚举外部文件。"""
    try:
        return path.resolve(strict=True) == path
    except (OSError, RuntimeError):
        return False


def _opra_candidates(root: Path, sym: str, now: datetime) -> tuple[list[tuple[Path, str]], list[str]]:
    """后续采集按世界时时分秒逆序。顶层首份最后尝试，不能改时覆盖同日后份。"""
    from quant_system.calendar import ET
    from quant_system.research_os.availability import iso_day

    if not root.is_dir() or not _is_valid_option_symbol(sym):
        return [], []
    days = sorted((d for d in root.iterdir() if iso_day(d.name) == d.name and d.name <= str(now.date())
                   and _snapshot_child(d) and d.is_dir()), reverse=True)
    files, names = [], set()
    for day in days[:7]:
        extra = day / "captures"
        folders = []
        if _snapshot_child(extra) and extra.is_dir():
            # 美东午夜对应世界时 04 或 05 点，低于分界的目录实际属于世界时次日。
            cut = datetime.fromisoformat(day.name).replace(tzinfo=ET).astimezone(timezone.utc).strftime("%H")
            folders = sorted((f for f in extra.iterdir() if re.fullmatch(r"[0-9]{12}", f.name)
                              and _snapshot_child(f) and f.is_dir()),
                             key=lambda f: (f.name[:2] < cut, f.name), reverse=True)
        for folder in [*folders, day]:
            if day == days[0]:
                names.update(p.stem.upper() for p in folder.glob("*.parquet")
                             if _is_valid_option_symbol(p.stem.upper()) and _snapshot_child(p) and p.is_file())
            path = folder / f"{sym}.parquet"
            if _snapshot_child(path) and path.is_file():
                files.append((path, day.name))
    return files, sorted(names)


def _opra_preview(raw: bytes, folder: str, day: str, sym: str, now: datetime) -> list[dict]:
    """仅核验展示时点、标的及来源。研究资格由独立的入库流程判断。"""
    import pandas as pd

    from quant_system.calendar import to_et
    from quant_system.research_os.availability import capture_key, snapshot_available_ts

    frame = pd.read_parquet(io.BytesIO(raw))
    key = capture_key(frame["captured_utc"].iloc[0])
    if not key:
        return []
    stamp = datetime.fromisoformat(key.replace("Z", "+00:00"))
    eastern = to_et(stamp).date().isoformat()
    if folder == day:
        # 旧版首份按世界时归档，新版按美东日期归档。
        if day not in (eastern, stamp.date().isoformat()):
            return []
    elif (day != eastern or folder != stamp.strftime("%H%M%S%f") or key != capture_key(stamp.isoformat())):
        return []
    clocks = [k for k in ("captured_utc", "as_of_date", "received_ts", "available_date", "available_ts") if k in frame]
    bounds = [snapshot_available_ts(row) for row in frame[clocks].drop_duplicates().to_dict("records")]
    if None in bounds or max(bounds) > now.timestamp():
        return []
    stamp_ms = int(stamp.timestamp()) * 1000 + stamp.microsecond // 1000
    if any((frame[k].dropna() > stamp_ms).any() for k in ("quote_ms", "spot_quote_ms") if k in frame):
        return []
    rows = frame.to_dict("records")
    return rows if _matching_chain(rows, sym) else []


def _compute_rv20_from_klines(srv: Any, sym: str, captured_utc: str) -> float | None:
    try:
        from quant_system.dashboard.routes_trading_terminal import _service_for

        # 旧快照缺少同一采集时点的日线版本，禁止用今天拉取的修订价回填。
        captured = datetime.fromisoformat(captured_utc.replace("Z", "+00:00")).astimezone(timezone.utc)
        if captured.date() != datetime.now(timezone.utc).date():
            return None
        svc = _service_for(srv)
        kl = svc.get_klines(market="tradfi", symbol=sym, interval="1d", limit=35,
                            venue="schwab", product_type="equity")
        candles = kl.get("candles") if isinstance(kl, dict) else None
        if not isinstance(candles, list) or len(candles) < 21:
            return None
        # 以开柱秒数保守滞后整日，确保 20 段收益只来自已经收盘的日线。
        cutoff = int(captured.timestamp()) - 86400
        pairs = [(int(c["t"]), _safe_float(c.get("c", c.get("close")))) for c in candles]
        completed = [(t, c) for t, c in pairs if 0 < t <= cutoff][-21:]
        days = [t // 86400 for t, _ in completed]
        closes = [c for _, c in completed]
        if len(closes) != 21 or days != sorted(set(days)) or min(closes) <= 0:
            return None
        rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
        mean_r = sum(rets) / len(rets)
        var = sum((r - mean_r) ** 2 for r in rets) / max(1, len(rets) - 1)
        return round(math.sqrt(var * 252.0) * 100.0, 2)
    except Exception:  # noqa: BLE001
        return None


def _matching_chain(records: list[dict[str, Any]], symbol: str) -> bool:
    """核对整条期权链的来源、标的及单次采集时间，不以文件名替代记录核实。"""
    if not records:
        return False
    try:
        captured = str(records[0]["captured_utc"])
        stamp = datetime.fromisoformat(captured.replace("Z", "+00:00"))
        if stamp.tzinfo is None or stamp > datetime.now(timezone.utc):
            return False
        for row in records:
            if (str(row["underlying"]).strip().upper() != symbol
                    or str(row["captured_utc"]) != captured
                    or row.get("data_source", "schwab_opra") not in {
                        "schwab_opra", "schwab_opra_live", "schwab_opra_snapshot",
                        "schwab_opra_parquet", "schwab_opra_parquet_backfill",
                    }
                    or row["put_call"] not in {"CALL", "PUT"} or _safe_float(row["strike"]) <= 0):
                return False
            datetime.strptime(str(row["expiration"]), "%Y-%m-%d")
    except (ValueError, TypeError, KeyError):
        return False
    return True


def build_options_chain_payload(srv: Any, symbol: str = "SPY", dte_days: int = 30) -> dict[str, Any]:
    """返回美股期权链真实 OPRA 快照（优先读本地嘉信 Parquet 快照，次选只读实时嘉信拉取，严禁 BS 假报价）。"""
    sym = (symbol or "SPY").strip().upper()
    dte = max(1, min(365, int(dte_days)))
    if not _is_valid_option_symbol(sym):
        return {
            "ok": False,
            "code": "INVALID_SYMBOL",
            "symbol": "",
            "dte_days": dte,
            "source": "invalid_symbol",
            "chain": [],
            "available_symbols": [],
            "error": "期权标的格式非法（仅允许 1-16 位大写字母、数字及 ._^-，禁止路径分隔符与 ..）",
        }

    from quant_system.paths import OPTIONS_SNAPSHOTS_DIR

    snap_root = Path(getattr(srv, "options_snapshots_dir", None) or OPTIONS_SNAPSHOTS_DIR).resolve()
    now = datetime.now(timezone.utc)
    now_mono = time.monotonic()
    files, avail_syms = _opra_candidates(snap_root, sym, now)
    records = []
    # 先检查是否出现新原件，再使用缓存。读取和摘要指向同一份内容。
    for path, snap_date in [*files, (None, "")]:
        try:
            raw = path.read_bytes() if path else b""
            if path is None and sym in avail_syms:
                avail_syms.remove(sym)
            cache_key = (sym, dte, snap_root, path, hashlib.sha256(raw).digest(), tuple(avail_syms))
            with _OPT_CHAIN_CACHE_LOCK:
                hit = _OPT_CHAIN_CACHE.get(cache_key)
                if (hit and now_mono - hit[0] <= _OPT_CHAIN_TTL_SEC
                        and datetime.fromisoformat(hit[1]["updated_at"]) <= now):
                    _OPT_CHAIN_CACHE.move_to_end(cache_key)
                    return hit[1]
            if path is None:
                break
            records = _opra_preview(raw, path.parent.name, snap_date, sym, now)
            if records:
                break
        except Exception:  # noqa: BLE001 - 单份文件或其压缩格式不可读时，继续尝试较早的原件。
            continue

    source = "schwab_opra_snapshot" if records else "unavailable"
    captured_utc = str(records[0]["captured_utc"]) if records else ""

    # 若本地没有该标的快照，尝试用嘉信只读 get_option_chain 实时拉取（仅读，不下单）
    if not records:
        try:
            from quant_system.broker import schwab_oauth
            from quant_system.options.schwab_chain import parse_schwab_chain

            if schwab_oauth.ready():
                resp = schwab_oauth.client().get_option_chain(sym, strike_count=20)
                if getattr(resp, "status_code", 0) == 200:
                    parsed = parse_schwab_chain(resp.json())
                    fresh = [dict(r) for r in parsed.to_dict(orient="records")]
                    if _matching_chain(fresh, sym):
                        records = fresh
                        source = "schwab_opra_live"
                        captured_utc = str(records[0].get("captured_utc") or _utc_iso())
        except Exception:  # noqa: BLE001
            pass

    if not records:
        spot: float | None = None
        try:
            from quant_system.dashboard.routes_trading_terminal import _service_for

            svc = _service_for(srv)
            book = svc.get_book_and_trades("tradfi", sym, force=False, venue="schwab", product_type="equity")
            feed_src = str(book.get("feed_source") or "").strip().lower()
            px = _safe_float(book.get("last_price") or book.get("mid_price"), 0.0)
            if px > 0.0 and feed_src == "schwab_l1_live" and book.get("healthy"):
                spot = round(px, 2)
        except Exception:  # noqa: BLE001
            spot = None

        hint_syms = ", ".join(avail_syms) if avail_syms else "SPY, QQQ, NVDA"
        return {
            "ok": True,
            "available": False,
            "source": "unavailable",
            "symbol": sym,
            "spot": spot,
            "expiry": "",
            "dte": dte,
            "available_symbols": avail_syms,
            "pricing_model": "OPRA Live Chain Required (Synthetic BS Disabled)",
            "atm_iv_pct": None,
            "rv20_pct": None,
            "vrp_pts": None,
            "skew_25d_pts": None,
            "term_structure": [],
            "chain": [],
            "reason": f"暂未采集到 {sym} 的真实 OPRA 期权链快照；当前已有真实 OPRA 快照标的：{hint_syms}。",
            "updated_at": _utc_iso(),
        }

    # 解析真实 OPRA 合约表（纯 Python 字典聚合，毫秒级完成）
    spot = 0.0
    for r in records:
        upx = _safe_float(r.get("underlying_price"), 0.0)
        if upx > 0.0:
            spot = upx
            break
    total_contracts = len(records)

    active_recs = [r for r in records if _safe_float(r.get("dte"), 0.0) >= 1.0]
    if not active_recs:
        active_recs = records

    exp_dte_map: dict[str, int] = {}
    for r in active_recs:
        exp_str = str(r.get("expiration") or "")
        if exp_str and exp_str not in exp_dte_map:
            exp_dte_map[exp_str] = int(_safe_float(r.get("dte"), dte))
    exp_groups = sorted(exp_dte_map.items(), key=lambda kv: kv[1])

    chosen_exp, chosen_dte = min(exp_groups, key=lambda kv: abs(kv[1] - dte))
    exp_recs = [r for r in active_recs if str(r.get("expiration") or "") == chosen_exp]

    call_map: dict[float, dict[str, Any]] = {}
    put_map: dict[float, dict[str, Any]] = {}
    strikes_set: set[float] = set()
    for r in exp_recs:
        k = _safe_float(r.get("strike"), 0.0)
        if k <= 0.0:
            continue
        strikes_set.add(k)
        pc = str(r.get("put_call") or "").upper()
        if pc == "CALL":
            call_map[k] = r
        elif pc == "PUT":
            put_map[k] = r

    strikes_all = sorted(strikes_set)
    atm_strike = min(strikes_all, key=lambda s: abs(s - spot)) if strikes_all and spot > 0 else (strikes_all[len(strikes_all) // 2] if strikes_all else 0.0)
    atm_idx = strikes_all.index(atm_strike) if atm_strike in strikes_all else 0
    selected_strikes = strikes_all[max(0, atm_idx - 7) : min(len(strikes_all), atm_idx + 8)]

    chain_rows: list[dict[str, Any]] = []
    for k in selected_strikes:
        c = call_map.get(k, {})
        p = put_map.get(k, {})
        c_iv = _safe_float(c.get("iv"), 0.0) * 100.0
        p_iv = _safe_float(p.get("iv"), 0.0) * 100.0
        gamma = _safe_float(c.get("gamma"), _safe_float(p.get("gamma"), 0.0))
        vega = _safe_float(c.get("vega"), _safe_float(p.get("vega"), 0.0))
        chain_rows.append(
            {
                "strike": round(k, 2),
                "is_atm": abs(k - atm_strike) < 1e-6,
                "call_bid": round(_safe_float(c.get("bid"), 0.0), 2),
                "call_ask": round(_safe_float(c.get("ask"), 0.0), 2),
                "call_iv_pct": round(c_iv, 2),
                "call_delta": round(_safe_float(c.get("delta"), 0.0), 3),
                "call_oi": int(_safe_float(c.get("open_interest"), 0.0)),
                "call_vol": int(_safe_float(c.get("volume"), 0.0)),
                "put_bid": round(_safe_float(p.get("bid"), 0.0), 2),
                "put_ask": round(_safe_float(p.get("ask"), 0.0), 2),
                "put_iv_pct": round(p_iv, 2),
                "put_delta": round(_safe_float(p.get("delta"), 0.0), 3),
                "put_oi": int(_safe_float(p.get("open_interest"), 0.0)),
                "put_vol": int(_safe_float(p.get("volume"), 0.0)),
                "gamma": round(gamma, 4),
                "vega": round(vega, 3),
            }
        )

    atm_c_iv = _safe_float(call_map.get(atm_strike, {}).get("iv"), 0.0) * 100.0
    atm_p_iv = _safe_float(put_map.get(atm_strike, {}).get("iv"), 0.0) * 100.0
    atm_vals = [v for v in (atm_c_iv, atm_p_iv) if v > 0.1]
    atm_iv_pct = round(sum(atm_vals) / len(atm_vals), 2) if atm_vals else None

    skew_25d_pts: float | None = None
    try:
        c25_rows = [r for r in call_map.values() if 0.15 <= _safe_float(r.get("delta"), -1.0) <= 0.35 and _safe_float(r.get("iv"), 0.0) > 0.01]
        p25_rows = [r for r in put_map.values() if -0.35 <= _safe_float(r.get("delta"), 1.0) <= -0.15 and _safe_float(r.get("iv"), 0.0) > 0.01]
        if c25_rows and p25_rows:
            c25 = min(c25_rows, key=lambda r: abs(_safe_float(r.get("delta"), 0.0) - 0.25))
            p25 = min(p25_rows, key=lambda r: abs(_safe_float(r.get("delta"), 0.0) + 0.25))
            skew_25d_pts = round((_safe_float(p25.get("iv")) - _safe_float(c25.get("iv"))) * 100.0, 2)
    except Exception:  # noqa: BLE001
        skew_25d_pts = None

    # Term structure across representative real expirations
    by_exp: dict[str, list[dict[str, Any]]] = {}
    for r in active_recs:
        ex = str(r.get("expiration") or "")
        iv_v = _safe_float(r.get("iv"), 0.0)
        if ex and 0.01 < iv_v < 4.0:
            by_exp.setdefault(ex, []).append(r)

    term_structure: list[dict[str, Any]] = []
    seen_buckets: set[int] = set()
    for exp_str, ed in exp_groups:
        if ed < 2 or ed > 260:
            continue
        bucket = ed if ed <= 14 else (ed // 10) * 10
        if bucket in seen_buckets:
            continue
        sub = by_exp.get(exp_str) or []
        if not sub:
            continue
        sub_sorted = sorted(sub, key=lambda r: abs(_safe_float(r.get("strike"), 0.0) - spot))[:4]
        ivs = sorted(_safe_float(r.get("iv"), 0.0) * 100.0 for r in sub_sorted)
        med_iv = ivs[len(ivs) // 2] if ivs else 0.0
        if med_iv > 0.5:
            seen_buckets.add(bucket)
            term_structure.append({"dte": ed, "expiry": exp_str, "iv_pct": round(med_iv, 2)})
        if len(term_structure) >= 7:
            break

    rv20_pct = _compute_rv20_from_klines(srv, sym, captured_utc)
    vrp_pts = round(atm_iv_pct - rv20_pct, 2) if (atm_iv_pct is not None and rv20_pct is not None) else None

    result = {
        "ok": True,
        "available": True,
        "source": source,
        "snapshot_date": snap_date,
        "captured_utc": captured_utc,
        "total_contracts": total_contracts,
        "available_symbols": avail_syms,
        "symbol": sym,
        "spot": round(spot, 2),
        "expiry": chosen_exp,
        "dte": chosen_dte,
        "pricing_model": f"OPRA 真实期权链 ({snap_date or 'Live'} · {total_contracts} 合约)",
        "atm_iv_pct": atm_iv_pct,
        "rv20_pct": rv20_pct,
        "vrp_pts": vrp_pts,
        "skew_25d_pts": skew_25d_pts,
        "term_structure": term_structure,
        "chain": chain_rows,
        "updated_at": _utc_iso(),
    }
    with _OPT_CHAIN_CACHE_LOCK:
        _OPT_CHAIN_CACHE[cache_key] = (now_mono, result)
        _OPT_CHAIN_CACHE.move_to_end(cache_key)
        while len(_OPT_CHAIN_CACHE) > _MAX_OPT_CHAIN_CACHE_ENTRIES:
            _OPT_CHAIN_CACHE.popitem(last=False)
    return result


def _build_copilot_live_context(srv: Any, active_view: str, active_venue: str) -> tuple[str, dict[str, Any]]:
    """仅供本机界面显示已选渠道快照，不放入模型的聊天消息。"""
    venue = active_venue.strip().lower()
    meta = {"has_live_schwab": False, "schwab_live_nav": None, "schwab_positions_count": None}
    lines = []
    if venue:
        for market, name, mode, source, doc in _account_snapshots(srv, venue):
            acct = doc.get("account") if market == "tradfi" and mode == "live" else doc
            if not isinstance(acct, dict):
                continue
            field = ("liquidation_value_usd" if mode == "live" else "equity") if market == "tradfi" else "equity_usd"
            nav = _reconcile_number(acct.get(field))
            raw = doc.get("positions")
            count = len(raw) if isinstance(raw, (dict, list)) else None
            if source == "schwab_live":
                meta.update(has_live_schwab=nav is not None or bool(count),
                            schwab_live_nav=nav, schwab_positions_count=count)
            label = "实盘" if mode == "live" else "模拟盘"
            amount = f"${nav:,.2f}" if nav is not None else "未知"
            lines.append(f"{name} {label}快照，净值 {amount}，持仓 {count if count is not None else '未知'}")
    return "\n".join(lines) or "所选渠道暂无可核对的账户快照。", meta


def _post_json_smart_proxy(url: str, headers: dict[str, str], payload: dict[str, Any], timeout_sec: float) -> dict[str, Any]:
    """发送 LLM HTTP POST，本机回环地址自动绕过系统代理，外部地址继承系统代理。"""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    is_loopback = host in {"127.0.0.1", "localhost", "::1"}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) if is_loopback else urllib.request.build_opener()
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with opener.open(req, timeout=timeout_sec) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw)


def build_copilot_chat_payload(srv: Any, body: dict[str, Any]) -> dict[str, Any]:
    """真正调用用户配置的大模型网关（Ollama / DeepSeek / OpenAI / Gemini / Qwen / OpenRouter 等）进行多轮量化对话。"""
    from quant_system.llm.provider_gateway import _resolve_provider_key
    from quant_system.runtime_config import LLM_PROVIDER_PRESETS, load_runtime_config

    rt_cfg_path = getattr(srv, "runtime_config_path", None)
    sec_path = getattr(srv, "secrets_path", None)
    cfg = load_runtime_config(rt_cfg_path)
    provider = str(cfg.llm_provider or "ollama").strip().lower()
    preset = LLM_PROVIDER_PRESETS.get(provider, LLM_PROVIDER_PRESETS["deepseek"])
    label = str(preset.get("label") or provider)
    api_url = cfg.resolved_llm_base_url()
    model = cfg.resolved_llm_model()
    requires_key = bool(preset.get("requires_key", True))
    api_key = _resolve_provider_key(provider, secrets_path=sec_path)

    if not api_url or not model:
        return {
            "ok": False,
            "provider": provider,
            "model": model,
            "error": f"尚未配置有效的 {label} 模型或 Base URL，请前往「设置 → LLM 大模型网关」完成配置。",
        }
    if requires_key and not api_key:
        return {
            "ok": False,
            "provider": provider,
            "model": model,
            "error": f"当前大模型提供商 {label} ({model}) 尚未填写 API Key，请前往「设置 → LLM 大模型网关」填写后重试（或切换为本机 Ollama 免费模型）。",
        }

    # 回环地址也可能转发到云端。模型只接收本次会话的用户输入，不自动附加本地资产。
    system_prompt = (
        "你是 PrismQuant 量化研究助手。只依据用户提供的内容回答，不具备交易权限。"
        "你无法访问本地账户、持仓、资金或行情，缺少必要资料时明确说明未知，不编造数值。"
    )

    raw_msgs = body.get("messages")
    chat_msgs: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    if isinstance(raw_msgs, list) and raw_msgs:
        for m in raw_msgs[-12:]:
            if not isinstance(m, dict):
                continue
            role = str(m.get("role") or "").strip().lower()
            content = str(m.get("content") or "").strip()
            if role in {"user", "assistant"} and content:
                chat_msgs.append({"role": role, "content": content[:4000]})
    prompt = str(body.get("prompt") or body.get("question") or "").strip()
    if prompt and (len(chat_msgs) == 1 or chat_msgs[-1]["role"] != "user" or chat_msgs[-1]["content"] != prompt):
        chat_msgs.append({"role": "user", "content": prompt[:4000]})

    if len(chat_msgs) <= 1:
        return {"ok": False, "provider": provider, "model": model, "error": "消息内容为空"}

    t0 = time.perf_counter()
    timeout_sec = max(45.0, float(getattr(cfg, "llm_timeout_seconds", 60.0) or 60.0))

    try:
        reply_text = ""
        if provider == "ollama":
            # 直连 Ollama 原生 /api/chat，显式关闭隐藏 <think> 漫长思考以实现 1~5 秒流畅响应
            native_url = api_url.split("/v1/chat/completions", 1)[0].rstrip("/") + "/api/chat" if "/v1/chat/completions" in api_url else api_url
            ollama_payload: dict[str, Any] = {
                "model": model,
                "messages": chat_msgs,
                "stream": False,
                "think": False,
                "keep_alive": "10m",
                "options": {
                    "temperature": max(0.2, min(0.85, float(getattr(cfg, "llm_temperature", 0.35) or 0.35))),
                    "num_predict": 1024,
                },
            }
            try:
                resp = _post_json_smart_proxy(native_url, {"Content-Type": "application/json"}, ollama_payload, timeout_sec)
            except urllib.error.HTTPError as herr:
                if herr.code in {400, 422}:
                    ollama_payload.pop("think", None)
                    resp = _post_json_smart_proxy(native_url, {"Content-Type": "application/json"}, ollama_payload, timeout_sec)
                else:
                    raise
            msg_obj = resp.get("message") if isinstance(resp, dict) else None
            if isinstance(msg_obj, dict):
                reply_text = str(msg_obj.get("content") or "").strip()
        else:
            headers: dict[str, str] = {"Content-Type": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            if provider == "openrouter":
                headers["X-Title"] = "PrismQuant"
            oai_payload: dict[str, Any] = {
                "model": model,
                "messages": chat_msgs,
                "temperature": max(0.2, min(0.85, float(getattr(cfg, "llm_temperature", 0.35) or 0.35))),
                "max_tokens": min(1600, max(512, int(getattr(cfg, "llm_max_tokens", 1024) or 1024))),
            }
            resp = _post_json_smart_proxy(api_url, headers, oai_payload, timeout_sec)
            choices = resp.get("choices") if isinstance(resp, dict) else None
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                msg_obj = choices[0].get("message")
                if isinstance(msg_obj, dict):
                    reply_text = str(msg_obj.get("content") or "").strip()

        reply_text = _THINK_TAG_RE.sub("", reply_text).strip()
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        if not reply_text:
            return {
                "ok": False,
                "provider": provider,
                "model": model,
                "latency_ms": latency_ms,
                "error": f"{label} ({model}) 返回空内容，请检查模型是否已完整加载。",
            }
        # 此处只返回给本机界面，不参与模型请求或重试。
        _, ctx_meta = _build_copilot_live_context(
            srv, str(body.get("active_view") or ""), str(body.get("active_venue") or "")
        )
        return {
            "ok": True,
            "provider": provider,
            "provider_label": label,
            "model": model,
            "latency_ms": latency_ms,
            "reply": reply_text,
            **ctx_meta,
        }
    except urllib.error.HTTPError as herr:
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return {
            "ok": False,
            "provider": provider,
            "model": model,
            "latency_ms": latency_ms,
            "error": f"{label} ({model}) 接口拒绝请求 (HTTP {herr.code})，请检查 API Key 或模型名称。",
        }
    except Exception as err:  # noqa: BLE001
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return {
            "ok": False,
            "provider": provider,
            "model": model,
            "latency_ms": latency_ms,
            "error": sanitize_text(f"调用 {label} ({model}) 失败：{type(err).__name__}: {err}"),
        }


def build_crypto_carry_payload(srv: Any, *, venue: str = "", pool: str = "") -> dict[str, Any]:
    """只读所选永续合约缓存。只在结算周期有依据时计算年化。"""
    from quant_system.engine.paper_validation import evidence_time
    from quant_system.paths import crypto_scan_path
    from quant_system.runtime_config import DEFAULT_RUNTIME_CONFIG_PATH, is_crypto_venue

    cfg = {} if venue and pool else _read_json_safe(_resolve_runtime_file(srv, "runtime_config_path", DEFAULT_RUNTIME_CONFIG_PATH))
    venue = str(venue or cfg.get("venue") or "").strip().lower()
    pool = str(pool or cfg.get("crypto_scan_pool") or "crypto_major").strip().lower()
    asset = {"crypto_major": "CRYPTO_PERP", "tradfi_perps": "TRADFI_PERP"}.get(pool)
    cached = _read_json_safe(crypto_scan_path(venue, pool)) if is_crypto_venue(venue) and asset else {}
    origin = str(cached.get("venue") or "").strip().lower()
    feed = str(cached.get("effective_feed_venue", origin) or "").strip().lower()
    scan_rows = cached.get("rows")
    generated = cached.get("generated_utc", cached.get("updated_at", cached.get("updated_utc")))
    age = None
    try:
        clocks = [evidence_time(cached[k]) for k in ("generated_utc", "updated_at", "updated_utc") if k in cached]
        if clocks:
            now = datetime.now(timezone.utc)
            if max(clocks) > now:
                scan_rows = []
            age = (now - min(clocks)).total_seconds()
    except (TypeError, ValueError, OverflowError):
        scan_rows = []

    def matches(row):
        return (all(str(row.get(k, venue)).strip().lower() == venue
                    for k in ("venue", "venue_id", "effective_feed_venue", "feed_source"))
                and (not is_crypto_venue(row.get("source")) or str(row["source"]).lower() == venue)
                and row.get("asset_class", asset) == asset and row.get("pool_mode", pool) == pool
                and row.get("product_type", "perpetual") == "perpetual"
                and str(row.get("contract_type", "perpetual")).lower() in ("perpetual", "linearperpetual", "swap")
                and row.get("market_track") != "crypto_spot")

    if (not isinstance(scan_rows, list) or not origin or origin != venue or feed != venue
            or cached.get("pool_mode", "crypto_major") != pool or not matches(cached)
            or cached.get("supported", True) is not True or cached.get("fallback_notice")):
        scan_rows = []

    rows: list[dict[str, Any]] = []
    counts = Counter(str(r.get("symbol") or "").strip().upper() for r in scan_rows if isinstance(r, dict))
    for row in scan_rows:
        if not isinstance(row, dict):
            continue
        sym = str(row.get("symbol") or "").strip().upper()
        pair = re.fullmatch(r"([A-Z0-9_.]{1,32})(USDT|USDC)", sym)
        if (not pair or counts[sym] != 1 or not matches(row)
                or str(row.get("base_currency", pair[1])).upper() != pair[1]
                or str(row.get("quote_currency", pair[2])).upper() != pair[2]):
            continue

        seconds = row.get("funding_interval_sec")
        if "funding_rate_verified" in row:
            if row["funding_rate_verified"] is not True or not generated:
                continue
            rate = _reconcile_number(row.get("observed_funding_pct"))
        else:
            # 旧扫描器会把缺报写作零，且年化可能来自默认周期，不能反推真实期次。
            if "funding_rate_8h_pct" in row or "funding_8h_pct" in row:
                if seconds not in (None, 28800):
                    continue
                seconds = 28800
                rate = _reconcile_number(row.get("funding_rate_8h_pct", row.get("funding_8h_pct")))
            else:
                rate = _reconcile_number(row.get("funding_rate_pct"))
            if rate == 0:
                continue
        if rate is None:
            continue
        if any(seconds != 28800 or _reconcile_number(row[key]) != rate
               for key in ("funding_rate_8h_pct", "funding_8h_pct") if key in row):
            continue
        if type(seconds) is not int or seconds not in (3600, 7200, 14400, 28800):
            seconds = None
        apr = _reconcile_number(rate * 365 * 86400 / seconds) if seconds else None
        net = apr - 2.4 if apr is not None else None
        action = "UNAVAILABLE"
        mark = _reconcile_number(row.get("observed_mark_price", row.get("mark_price")))
        if mark is not None and mark <= 0:
            mark = None
        if apr is not None and mark is not None and age is not None and age < seconds:
            action = "LONG_SPOT_SHORT_PERP" if net >= 8.0 else ("REVERSE_CARRY" if apr <= -8.0 else "NEUTRAL")
        oi = _reconcile_number(row.get("observed_open_interest_usd", row.get("open_interest_usd")))
        rows.append({
            "symbol": sym, "venue": venue.upper(),
            "mark_price": mark,
            "funding_rate_pct": rate, "funding_interval_sec": seconds,
            "funding_8h_pct": rate if seconds == 28800 else None,
            "funding_apr_pct": round(apr, 2) if apr is not None else None,
            "annualized_funding_pct": round(apr, 2) if apr is not None else None,
            "basis_bps": _reconcile_number(row.get("observed_basis_bps", row.get("basis_bps"))),
            "open_interest_m": round(oi / 1e6, 2) if oi is not None and oi >= 0 else None,
            "net_carry_apr_pct": round(net, 2) if net is not None else None,
            "carry_signal": action,
        })

    rows.sort(key=lambda x: abs(x["funding_apr_pct"]) if x["funding_apr_pct"] is not None else -1, reverse=True)
    rates = [x["funding_apr_pct"] for x in rows if x["funding_apr_pct"] is not None]
    return {
        "ok": True, "available": bool(rows),
        "reference_only": True, "execution_enabled": False,
        "venue": venue, "pool_mode": pool, "effective_feed_venue": feed,
        "source": "omni_cache" if rows else "no_live_scan_cache",
        "reason": "" if rows else "所选渠道暂无可验证的永续资金费率。",
        "avg_funding_apr_pct": round(sum(rates) / len(rates), 2) if rates else None,
        "top_symbol": rows[0]["symbol"] if rates else "--",
        "top_apr_pct": rates[0] if rates else None,
        "actionable_count": sum(x["carry_signal"] in {"LONG_SPOT_SHORT_PERP", "REVERSE_CARRY"} for x in rows),
        "rows": rows[:24],
        "updated_at": generated if rows else None,
    }


def handle_institutional_get(handler: Any, srv: Any, path: str, qs: dict[str, list[str]]) -> bool:
    if path not in INSTITUTIONAL_GET_PATHS:
        return False
    try:
        if path == "/api/risk/portfolio-analytics":
            handler._send_json(build_portfolio_analytics_payload(srv), 200)
            return True
        if path == "/api/reconcile/status":
            handler._send_json(build_reconcile_payload(srv, record_audit=False), 200)
            return True
        if path == "/api/options/chain":
            from quant_system.trading_terminal.market_sources import query_venue, request_parameters

            try:
                venue = query_venue(request_parameters(handler, qs))
            except ValueError as err:
                handler._send_json({"ok": False, "error": str(err), "chain": []}, 400)
                return True
            sym = str((qs.get("symbol") or ["SPY"])[0] or "SPY").strip().upper()
            if not _is_valid_option_symbol(sym):
                handler._send_json(
                    {
                        "ok": False,
                        "code": "INVALID_SYMBOL",
                        "error": "期权标的格式非法（仅允许 1-16 位大写字母、数字及 ._^-，禁止路径分隔符与 ..）",
                    },
                    400,
                )
                return True
            try:
                dte = int((qs.get("dte") or ["30"])[0] or 30)
            except (TypeError, ValueError):
                dte = 30
            if venue and venue != "schwab":
                handler._send_json({"ok": True, "available": False, "symbol": sym, "venue": venue,
                                    "source": "unavailable", "chain": [], "reason": "当前渠道未接入期权链"}, 200)
                return True
            payload = build_options_chain_payload(srv, symbol=sym, dte_days=dte)
            handler._send_json({**payload, "venue": "schwab"}, 200)
            return True
        if path == "/api/crypto/carry-overview":
            from quant_system.trading_terminal.market_sources import query_venue, request_parameters

            params = request_parameters(handler, qs)
            try:
                venue = query_venue(params)
                pools = params.get("pool", [""])
                if len(pools) != 1 or ("pool" in params and not pools[0].strip()):
                    raise ValueError("扫描池无效或重复")
                if any(v.strip().lower() != "perpetual" for k in ("product", "product_type") for v in params.get(k, [])):
                    raise ValueError("资金费率只适用于永续合约")
            except ValueError as err:
                handler._send_json({"ok": False, "error": str(err), "rows": []}, 400)
                return True
            handler._send_json(build_crypto_carry_payload(srv, venue=venue, pool=pools[0]), 200)
            return True
    except Exception as err:  # noqa: BLE001
        handler._send_json({"ok": False, "error": sanitize_text(f"机构级接口执行失败: {type(err).__name__}: {err}")}, 500)
        return True
    return False


def handle_institutional_post(handler: Any, srv: Any, path: str, body: dict[str, Any]) -> bool:
    if path not in INSTITUTIONAL_POST_PATHS:
        return False
    try:
        if path == "/api/reconcile/run":
            handler._send_json(build_reconcile_payload(srv, record_audit=True), 200)
            return True
        if path == "/api/copilot/chat":
            res = build_copilot_chat_payload(srv, body)
            handler._send_json(res, 200)
            return True
    except Exception as err:  # noqa: BLE001
        handler._send_json({"ok": False, "error": sanitize_text(f"机构级 POST 接口失败: {type(err).__name__}: {err}")}, 500)
        return True
    return False
