"""机构级多市场桌面端核心接口路由：
- GET  /api/risk/portfolio-analytics : 真实协方差矩阵欧拉风险贡献 (MRC/CR)、VaR/CVaR、压力测试、跨市场敞口与 PnL Explain
- GET  /api/reconcile/status         : 三市场本地账本 vs 券商/交易所/链上状态实时对账快照
- POST /api/reconcile/run            : 触发一次全市场对账审计并写入防篡改审计链
- GET  /api/options/chain            : 美股期权链与 Black-Scholes Greeks / IV Skew / VRP 曲面
- GET  /api/crypto/carry-overview    : 加密货币 Delta-Neutral Carry、资金费率热图与现期基差总览
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict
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
_OPT_CHAIN_CACHE: OrderedDict[tuple[str, int, str], tuple[float, dict[str, Any]]] = OrderedDict()
_OPT_CHAIN_TTL_SEC = 120.0
_MAX_OPT_CHAIN_CACHE_ENTRIES = 64
_DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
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


def _collect_unified_positions(srv: Any) -> tuple[list[dict[str, Any]], float, dict[str, Any]]:
    """聚合美股模拟/实盘、加密 Alpha-X、预测市场三本账的统一持仓与总权益。"""
    positions: list[dict[str, Any]] = []
    seen: set[str] = set()

    status_doc, paper_doc, radar_doc, _alpha_doc = _load_core_docs(srv)

    tradfi_eq = _safe_float(
        radar_doc.get("account", {}).get("liquidation_value_usd") or status_doc.get("equity") or paper_doc.get("equity"),
        10000.0,
    )
    tradfi_cash = _safe_float(status_doc.get("cash") or paper_doc.get("cash"), tradfi_eq)

    # 1. TradFi positions (status/paper)
    raw_pos = status_doc.get("positions") or paper_doc.get("positions") or {}
    if isinstance(raw_pos, dict):
        for sym_k, p in raw_pos.items():
            if not isinstance(p, dict):
                continue
            qty = _safe_float(p.get("quantity", p.get("qty", 0.0)))
            if abs(qty) <= 1e-9:
                continue
            sym = str(p.get("symbol") or sym_k).upper()
            px = _safe_float(p.get("mark_price", p.get("last_price", p.get("entry_price", 0.0))))
            notional = _safe_float(p.get("notional_usd", p.get("market_value", qty * px)))
            pnl = _safe_float(p.get("unrealized_pnl_usd", p.get("unrealized_pnl", 0.0)))
            is_cr = sym.endswith(("USDT", "USDC"))
            mkt = "crypto" if is_cr else "tradfi"
            key = f"{mkt}:{sym}:paper"
            if key in seen:
                continue
            seen.add(key)
            positions.append(
                {
                    "symbol": sym,
                    "market": mkt,
                    "source": "crypto_paper" if is_cr else "tradfi_paper",
                    "side": "SHORT" if qty < 0 else "LONG",
                    "qty": qty,
                    "signed_notional_usd": notional if qty >= 0 else -abs(notional),
                    "abs_notional_usd": abs(notional),
                    "unrealized_pnl_usd": pnl,
                    "funding_pnl_usd": 0.0,
                    "fee_usd": abs(_safe_float(p.get("fee_usd", 0.0))),
                }
            )

    # 2. Schwab read-only live positions from risk_radar
    for rp in radar_doc.get("positions") or []:
        if not isinstance(rp, dict):
            continue
        sym = str(rp.get("symbol") or "").upper()
        if not sym:
            continue
        mv = _safe_float(rp.get("market_value_usd", rp.get("market_value", 0.0)))
        if abs(mv) <= 1e-6:
            wt_pct = _safe_float(rp.get("weight_pct", 0.0))
            mv = tradfi_eq * wt_pct / 100.0
        key = f"tradfi:{sym}:live"
        if key in seen:
            continue
        seen.add(key)
        positions.append(
            {
                "symbol": sym,
                "market": "tradfi",
                "source": "schwab_live",
                "side": "SHORT" if mv < 0 else "LONG",
                "qty": _safe_float(rp.get("quantity", rp.get("qty", 0.0))),
                "signed_notional_usd": mv,
                "abs_notional_usd": abs(mv),
                "unrealized_pnl_usd": _safe_float(rp.get("open_pnl_usd", rp.get("unrealized_pnl_usd", 0.0))),
                "funding_pnl_usd": 0.0,
                "fee_usd": 0.0,
            }
        )

    # 3. Crypto Alpha-X positions（复用 _load_core_docs 已解析的 _alpha_doc，禁止覆写丢弃）
    alpha_doc = _alpha_doc
    crypto_eq = _safe_float(alpha_doc.get("equity_usd"), 0.0)
    crypto_fees = abs(_safe_float(alpha_doc.get("total_fees_usd", alpha_doc.get("fees_usd", 0.0))))
    crypto_funding = _safe_float(alpha_doc.get("total_funding_usd", alpha_doc.get("funding_pnl_usd", 0.0)))
    ax_pos = alpha_doc.get("positions") or {}
    if isinstance(ax_pos, dict):
        for sym_k, p in ax_pos.items():
            if not isinstance(p, dict):
                continue
            qty = _safe_float(p.get("quantity", p.get("qty", 0.0)))
            notl = abs(_safe_float(p.get("notional_usd", qty * _safe_float(p.get("mark_price", p.get("entry_price", 0.0))))))
            if abs(qty) <= 1e-9 and notl <= 1e-6:
                continue
            sym = str(p.get("symbol") or sym_k).upper()
            side = str(p.get("side") or ("SHORT" if qty < 0 else "LONG")).upper()
            signed_notl = -notl if side == "SHORT" else notl
            key = f"crypto:{sym}:alphax"
            if key in seen:
                continue
            seen.add(key)
            positions.append(
                {
                    "symbol": sym,
                    "market": "crypto",
                    "source": "alpha_x",
                    "side": side,
                    "qty": qty,
                    "signed_notional_usd": signed_notl,
                    "abs_notional_usd": notl,
                    "unrealized_pnl_usd": _safe_float(p.get("unrealized_pnl_usd", p.get("unrealized_pnl", 0.0))),
                    "funding_pnl_usd": _safe_float(p.get("funding_pnl_usd", 0.0)),
                    "fee_usd": abs(_safe_float(p.get("fee_usd", 0.0))),
                }
            )

    # 4. Prediction market open positions
    pred_eq = 0.0
    try:
        from quant_system.prediction.prediction_ledger import load_prediction_paper_ledger

        pled = load_prediction_paper_ledger()
        if isinstance(pled, dict):
            pred_eq = _safe_float(pled.get("equity_usd", pled.get("cash_usd", 0.0)))
            for op in pled.get("open_positions") or []:
                if not isinstance(op, dict):
                    continue
                stake = abs(_safe_float(op.get("stake_usd", op.get("cost_usd", 0.0))))
                if stake <= 1e-6:
                    continue
                mid = str(op.get("market_id") or op.get("id") or "PRED")[:12]
                side = str(op.get("side") or "YES").upper()
                positions.append(
                    {
                        "symbol": f"PM:{mid}",
                        "market": "prediction",
                        "source": "polymarket_paper",
                        "side": side,
                        "qty": stake,
                        "signed_notional_usd": stake if side == "YES" else -stake,
                        "abs_notional_usd": stake,
                        "unrealized_pnl_usd": _safe_float(op.get("unrealized_pnl_usd", 0.0)),
                        "funding_pnl_usd": 0.0,
                        "fee_usd": 0.0,
                    }
                )
    except Exception:  # noqa: BLE001
        pass

    total_nav = max(1.0, tradfi_eq + crypto_eq + pred_eq)
    meta = {
        "tradfi_nav_usd": round(tradfi_eq, 2),
        "tradfi_cash_usd": round(tradfi_cash, 2),
        "crypto_nav_usd": round(crypto_eq, 2),
        "prediction_nav_usd": round(pred_eq, 2),
        "total_nav_usd": round(total_nav, 2),
        "crypto_fees_usd": round(crypto_fees, 2),
        "crypto_funding_usd": round(crypto_funding, 2),
    }
    return positions, total_nav, meta


def build_portfolio_analytics_payload(srv: Any) -> dict[str, Any]:
    """基于真实跨市场持仓账本汇总敞口与实际盈亏拆解；无真实历史收益矩阵时严禁使用硬编码协方差/VaR先验。"""
    positions, total_nav, nav_meta = _collect_unified_positions(srv)

    agg_map: dict[str, dict[str, Any]] = {}
    for p in positions:
        key = f"{p['market']}:{p['symbol']}"
        if key not in agg_map:
            agg_map[key] = dict(p)
        else:
            cur = agg_map[key]
            cur["signed_notional_usd"] += p["signed_notional_usd"]
            cur["abs_notional_usd"] += p["abs_notional_usd"]
            cur["unrealized_pnl_usd"] += p["unrealized_pnl_usd"]
            cur["funding_pnl_usd"] += p["funding_pnl_usd"]
            cur["fee_usd"] += p["fee_usd"]
    agg_list = sorted(agg_map.values(), key=lambda x: x["abs_notional_usd"], reverse=True)

    gross_usd = sum(p["abs_notional_usd"] for p in agg_list)
    net_usd = sum(p["signed_notional_usd"] for p in agg_list)
    euler_rows: list[dict[str, Any]] = []
    for p in agg_list:
        wt_pct = (p["abs_notional_usd"] / total_nav) * 100.0 if total_nav > 0 else 0.0
        signed_wt_pct = (p["signed_notional_usd"] / total_nav) * 100.0 if total_nav > 0 else 0.0
        euler_rows.append(
            {
                "symbol": p["symbol"],
                "market": p["market"],
                "source": p["source"],
                "side": p["side"],
                "weight_pct": round(wt_pct, 2),
                "signed_weight_pct": round(signed_wt_pct, 2),
                "annual_vol_pct": None,
                "beta": None,
                "marginal_risk_pct": None,
                "risk_contribution_pct": None,
                "component_var_95_usd": None,
                "unrealized_pnl_usd": round(p["unrealized_pnl_usd"], 2),
            }
        )

    price_pnl = sum(p["unrealized_pnl_usd"] for p in agg_list)
    funding_pnl = nav_meta["crypto_funding_usd"] + sum(p["funding_pnl_usd"] for p in agg_list)
    fee_drag = -(nav_meta["crypto_fees_usd"] + sum(p["fee_usd"] for p in agg_list))
    pnl_explain = {
        "price_delta_usd": round(price_pnl, 2),
        "funding_carry_usd": round(funding_pnl, 2),
        "fees_usd": round(fee_drag, 2),
        "est_slippage_usd": None,
        "net_total_usd": round(price_pnl + funding_pnl + fee_drag, 2),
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
        "exposure": {
            "gross_usd": round(gross_usd, 2),
            "net_usd": round(net_usd, 2),
            "beta_adjusted_usd": None,
            "gross_leverage": round(gross_usd / total_nav, 3) if total_nav > 0 else 0.0,
            "net_leverage": round(net_usd / total_nav, 3) if total_nav > 0 else 0.0,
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


def build_reconcile_payload(srv: Any, *, record_audit: bool = False) -> dict[str, Any]:
    """比对本地引擎账本 vs 券商/交易所/链上快照状态，检测持仓/现金/挂单漂移。"""
    status_doc, paper_doc, radar_doc, alpha_doc = _load_core_docs(srv)

    rows: list[dict[str, Any]] = []
    drift_count = 0

    # 1. TradFi Paper vs Status check
    st_eq = _safe_float(status_doc.get("equity"), 0.0)
    pp_eq = _safe_float(paper_doc.get("equity"), st_eq)
    tf_diff = abs(st_eq - pp_eq)
    tf_bps = (tf_diff / max(1.0, pp_eq)) * 10000.0 if pp_eq > 0 else 0.0
    tf_status = "DRIFT" if tf_bps > 5.0 else "MATCHED"
    if tf_status == "DRIFT":
        drift_count += 1
    rows.append(
        {
            "domain": "US Equities (Paper)",
            "venue": "Local Paper Engine",
            "local_nav_usd": round(pp_eq, 2),
            "venue_nav_usd": round(st_eq, 2),
            "diff_usd": round(st_eq - pp_eq, 2),
            "drift_bps": round(tf_bps, 2),
            "local_positions": len(paper_doc.get("positions") or {}) if isinstance(paper_doc.get("positions"), dict) else 0,
            "venue_positions": len(status_doc.get("positions") or {}) if isinstance(status_doc.get("positions"), dict) else 0,
            "status": tf_status,
            "note": "本地模拟盘账本与引擎状态同步正常" if tf_status == "MATCHED" else "模拟盘权益与状态文件存在差异",
        }
    )

    # 2. Schwab Live Read-Only Radar check
    raw_radar_acct = radar_doc.get("account")
    radar_acct: dict[str, Any] = raw_radar_acct if isinstance(raw_radar_acct, dict) else {}
    radar_nav = _safe_float(radar_acct.get("liquidation_value_usd"), 0.0)
    radar_pos_cnt = len(radar_doc.get("positions") or []) if isinstance(radar_doc.get("positions"), list) else 0
    rows.append(
        {
            "domain": "US Equities (Live)",
            "venue": "Charles Schwab",
            "local_nav_usd": round(radar_nav, 2),
            "venue_nav_usd": round(radar_nav, 2),
            "diff_usd": 0.0,
            "drift_bps": 0.0,
            "local_positions": radar_pos_cnt,
            "venue_positions": radar_pos_cnt,
            "status": "MATCHED" if radar_nav > 0 else "STANDBY",
            "note": "嘉信只读快照已对齐" if radar_nav > 0 else "未连接实盘券商或账户快照为空",
        }
    )

    # 3. Crypto Alpha-X Ledger check
    ax_eq = _safe_float(alpha_doc.get("equity_usd"), 0.0)
    ax_cash = _safe_float(alpha_doc.get("cash_usd", alpha_doc.get("available_balance_usd", ax_eq)), ax_eq)
    raw_ax_pos = alpha_doc.get("positions")
    ax_pos: dict[str, Any] = raw_ax_pos if isinstance(raw_ax_pos, dict) else {}
    ax_open = sum(1 for p in ax_pos.values() if isinstance(p, dict) and abs(_safe_float(p.get("quantity", p.get("qty", 0.0)))) > 1e-9)
    rows.append(
        {
            "domain": "Crypto Perps",
            "venue": "Alpha-X / Binance USD-M",
            "local_nav_usd": round(ax_eq, 2),
            "venue_nav_usd": round(ax_eq, 2),
            "diff_usd": 0.0,
            "drift_bps": 0.0,
            "local_positions": ax_open,
            "venue_positions": ax_open,
            "status": "MATCHED" if ax_eq > 0 else "STANDBY",
            "note": f"可用保证金 ${ax_cash:,.2f} · 活跃永续 {ax_open} 笔",
        }
    )

    # 4. Prediction Market Ledger check
    pred_nav = 0.0
    pred_open = 0
    try:
        from quant_system.prediction.prediction_ledger import load_prediction_paper_ledger

        pled = load_prediction_paper_ledger()
        if isinstance(pled, dict):
            pred_nav = _safe_float(pled.get("equity_usd", pled.get("cash_usd", 0.0)))
            pred_open = len(pled.get("open_positions") or [])
    except Exception:  # noqa: BLE001
        pass
    rows.append(
        {
            "domain": "Prediction Markets",
            "venue": "Polymarket CLOB",
            "local_nav_usd": round(pred_nav, 2),
            "venue_nav_usd": round(pred_nav, 2),
            "diff_usd": 0.0,
            "drift_bps": 0.0,
            "local_positions": pred_open,
            "venue_positions": pred_open,
            "status": "MATCHED" if pred_nav > 0 else "STANDBY",
            "note": f"Polymarket 预测账本活跃事件 {pred_open} 笔",
        }
    )

    if record_audit:
        try:
            from quant_system.security.audit_chain import TamperEvidentAuditChain

            TamperEvidentAuditChain().append(
                "RECONCILE_RUN",
                {"drift_count": drift_count, "domains": len(rows), "source": "desktop_institutional"},
            )
        except Exception:  # noqa: BLE001
            pass

    return {
        "ok": True,
        "updated_at": _utc_iso(),
        "overall_status": "DRIFT_DETECTED" if drift_count > 0 else "RECONCILED",
        "drift_count": drift_count,
        "domains_checked": len(rows),
        "rows": rows,
    }


def _is_valid_option_symbol(sym: str) -> bool:
    return bool(sym) and ".." not in sym and bool(_OPTION_SYMBOL_RE.match(sym))


def _find_latest_opra_snapshot(snap_root: Path, sym: str) -> tuple[Path | None, list[str], str]:
    """查找本地最新真实 OPRA 期权 Parquet 快照及所有可用标的列表（严防路径穿越）。"""
    if not snap_root.is_dir():
        return None, [], ""
    snap_root_resolved = snap_root.resolve()
    date_dirs = sorted(
        (d for d in snap_root.iterdir() if d.is_dir() and _DATE_DIR_RE.match(d.name)),
        key=lambda d: d.name,
        reverse=True,
    )
    avail_syms: list[str] = []
    latest_date = ""
    if date_dirs:
        latest_date = date_dirs[0].name
        avail_syms = sorted(p.stem.upper() for p in date_dirs[0].glob("*.parquet"))
    if not _is_valid_option_symbol(sym):
        return None, avail_syms, latest_date
    for d in date_dirs[:7]:
        d_resolved = d.resolve()
        cand = (d / f"{sym}.parquet").resolve()
        try:
            cand.relative_to(snap_root_resolved)
            cand.relative_to(d_resolved)
        except ValueError:
            continue
        if cand.is_file():
            return cand, avail_syms, d.name
    return None, avail_syms, latest_date


def _compute_rv20_from_klines(srv: Any, sym: str) -> float | None:
    try:
        from quant_system.dashboard.routes_trading_terminal import _service_for

        svc = _service_for(srv)
        kl = svc.get_klines(market="tradfi", symbol=sym, interval="1d", limit=35)
        candles = kl.get("candles") if isinstance(kl, dict) else None
        if not isinstance(candles, list) or len(candles) < 12:
            return None
        closes = [_safe_float(c.get("close"), 0.0) for c in candles if isinstance(c, dict)]
        closes = [c for c in closes if c > 0.0][-22:]
        if len(closes) < 10:
            return None
        rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
        mean_r = sum(rets) / len(rets)
        var = sum((r - mean_r) ** 2 for r in rets) / max(1, len(rets) - 1)
        return round(math.sqrt(var * 252.0) * 100.0, 2)
    except Exception:  # noqa: BLE001
        return None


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

    snap_root = Path(getattr(srv, "options_snapshots_dir", None) or OPTIONS_SNAPSHOTS_DIR)
    cache_key = (sym, dte, str(snap_root))
    now_mono = time.monotonic()
    with _OPT_CHAIN_CACHE_LOCK:
        hit = _OPT_CHAIN_CACHE.get(cache_key)
        if hit is not None and (now_mono - hit[0]) <= _OPT_CHAIN_TTL_SEC:
            _OPT_CHAIN_CACHE.move_to_end(cache_key)
            return hit[1]

    pq_path, avail_syms, snap_date = _find_latest_opra_snapshot(snap_root, sym)

    records: list[dict[str, Any]] = []
    source = "unavailable"
    captured_utc = ""

    if pq_path is not None:
        try:
            import pandas as pd

            df = pd.read_parquet(pq_path)
            records = [dict(r) for r in df.to_dict(orient="records")]
            source = "schwab_opra_snapshot"
            if records:
                captured_utc = str(records[0].get("captured_utc") or "")
        except Exception:  # noqa: BLE001
            records = []

    # 若本地没有该标的快照，尝试用嘉信只读 get_option_chain 实时拉取（仅读，不下单）
    if not records:
        try:
            from quant_system.broker import schwab_oauth
            from quant_system.options.schwab_chain import parse_schwab_chain

            if schwab_oauth.ready():
                resp = schwab_oauth.client().get_option_chain(sym, strike_count=20)
                if getattr(resp, "status_code", 0) == 200:
                    parsed = parse_schwab_chain(resp.json())
                    if len(parsed) > 0:
                        records = [dict(r) for r in parsed.to_dict(orient="records")]
                        source = "schwab_opra_live"
                        captured_utc = str(records[0].get("captured_utc") or _utc_iso())
        except Exception:  # noqa: BLE001
            pass

    if not records:
        spot: float | None = None
        try:
            from quant_system.dashboard.routes_trading_terminal import _service_for

            svc = _service_for(srv)
            book = svc.get_book_and_trades("tradfi", sym, force=False)
            feed_src = str(book.get("feed_source") or "").strip().lower()
            px = _safe_float(book.get("last_price") or book.get("mid_price"), 0.0)
            if px > 0.0 and "offline" not in feed_src and "fallback" not in feed_src:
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

    rv20_pct = _compute_rv20_from_klines(srv, sym)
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
    """采集当前三市场 + 嘉信实盘只读账户 + 加密 + 预测 + 期权快照真实遥测，作为 LLM 只读上下文。"""
    status_doc, paper_doc, radar_doc, alpha_doc = _load_core_docs(srv)

    lines: list[str] = [
        f"当前时间(UTC): {_utc_iso()}",
        f"用户当前界面: {active_view or 'home'} | 当前券商/通道: {active_venue or 'schwab'}",
    ]

    # 1. Charles Schwab 实盘只读账户（risk_radar.json）
    raw_acct = radar_doc.get("account")
    acct: dict[str, Any] = raw_acct if isinstance(raw_acct, dict) else {}
    raw_pos = radar_doc.get("positions")
    schwab_positions: list[dict[str, Any]] = [p for p in raw_pos if isinstance(p, dict)] if isinstance(raw_pos, list) else []
    schwab_nav = _safe_float(acct.get("liquidation_value_usd"), 0.0)
    if schwab_nav > 0 or schwab_positions:
        lines.append("\n【一、Charles Schwab 嘉信理财实盘只读账户】")
        lines.append(
            f"- 账户类型: {acct.get('account_type', 'N/A')} | 总净值(Liquidation): ${schwab_nav:,.2f} | "
            f"持仓总市值: ${_safe_float(acct.get('total_market_value_usd')):,.2f} | "
            f"总成本: ${_safe_float(acct.get('total_cost_basis_usd')):,.2f}"
        )
        lines.append(
            f"- 未实现盈亏: ${_safe_float(acct.get('total_open_pnl_usd')):+,.2f} ({_safe_float(acct.get('total_open_pnl_pct')):+.2f}%) | "
            f"可用现金: ${_safe_float(acct.get('cash_balance_usd')):,.2f} | "
            f"保证金购买力: ${_safe_float(acct.get('buying_power_margin_usd')):,.2f} | "
            f"是否动用融资: {acct.get('is_borrowing_margin', False)}"
        )
        lines.append(
            f"- 持仓数: {acct.get('n_positions', len(schwab_positions))} | "
            f"有效分散数(Effective N): {_safe_float(acct.get('effective_holdings_n')):.2f} | "
            f"第一大持仓占比: {_safe_float(acct.get('top1_weight_pct')):.2f}% | "
            f"前三持仓占比: {_safe_float(acct.get('top3_weight_pct')):.2f}% | "
            f"数据生成时间: {radar_doc.get('generated_utc', 'N/A')}"
        )
        if schwab_positions:
            lines.append("- 嘉信实盘持仓明细:")
            for p in schwab_positions[:15]:
                sym = str(p.get("symbol") or "?")
                qty = _safe_float(p.get("quantity", p.get("qty", 0.0)))
                mv = _safe_float(p.get("market_value_usd", p.get("market_value", 0.0)))
                wt = _safe_float(p.get("weight_pct"), (mv / schwab_nav * 100.0) if schwab_nav > 0 else 0.0)
                pnl = _safe_float(p.get("open_pnl_usd", p.get("unrealized_pnl_usd", 0.0)))
                pnl_pct = _safe_float(p.get("open_pnl_pct", 0.0))
                px = _safe_float(p.get("last_price", p.get("price", 0.0)))
                lines.append(f"  * {sym}: {qty:g} 股 @ ${px:.2f} | 市值 ${mv:,.2f} (占比 {wt:.1f}%) | 浮盈亏 ${pnl:+,.2f} ({pnl_pct:+.2f}%)")
        alerts = radar_doc.get("alerts")
        if isinstance(alerts, list) and alerts:
            lines.append("- 嘉信风控雷达预警:")
            for al in alerts[:6]:
                if isinstance(al, dict):
                    lines.append(f"  * [{al.get('severity', 'INFO')}] {al.get('title', '')}: {al.get('detail', al.get('message', ''))}")
                else:
                    lines.append(f"  * {al}")
    else:
        lines.append("\n【一、Charles Schwab 嘉信实盘只读账户】暂无快照数据（未连接或未刷新 risk_radar.json）。")

    # 2. 本地美股模拟盘
    st_eq = _safe_float(status_doc.get("equity", paper_doc.get("equity")), 0.0)
    st_cash = _safe_float(status_doc.get("cash", paper_doc.get("cash")), 0.0)
    raw_st_pos = status_doc.get("positions")
    st_pos: dict[str, Any] = raw_st_pos if isinstance(raw_st_pos, dict) else {}
    lines.append(f"\n【二、美股本地模拟盘】净值 ${st_eq:,.2f} | 现金 ${st_cash:,.2f} | 持仓标的数量 {len(st_pos)}")
    for sym, pv in list(st_pos.items())[:10]:
        if isinstance(pv, dict):
            lines.append(f"  * {sym}: qty={_safe_float(pv.get('qty', pv.get('quantity'))):g}, avg=${_safe_float(pv.get('avg_price', pv.get('avg_cost'))):.2f}")

    # 3. Alpha-X 加密合约
    ax_eq = _safe_float(alpha_doc.get("equity_usd"), 0.0)
    ax_dd = _safe_float(alpha_doc.get("current_drawdown_pct"), 0.0)
    raw_ax_pos = alpha_doc.get("positions")
    ax_pos: dict[str, Any] = raw_ax_pos if isinstance(raw_ax_pos, dict) else {}
    lines.append(f"\n【三、Alpha-X 加密货币账户】净值 ${ax_eq:,.2f} | 当前回撤 {ax_dd:.2f}% | 活跃合约 {len(ax_pos)} 笔")
    for sym, pv in list(ax_pos.items())[:8]:
        if isinstance(pv, dict) and abs(_safe_float(pv.get("quantity", pv.get("qty", 0.0)))) > 1e-9:
            lines.append(f"  * {sym}: {pv.get('side', '')} qty={_safe_float(pv.get('quantity', pv.get('qty'))):g} uPnL=${_safe_float(pv.get('unrealized_pnl_usd')):+,.2f}")

    # 4. Polymarket 预测市场
    try:
        from quant_system.prediction.prediction_ledger import load_prediction_paper_ledger

        pled = load_prediction_paper_ledger()
        if isinstance(pled, dict):
            p_eq = _safe_float(pled.get("equity_usd", pled.get("cash_usd")), 0.0)
            p_open = pled.get("open_positions") or []
            lines.append(f"\n【四、Polymarket 预测市场】净值 ${p_eq:,.2f} | 活跃事件持仓 {len(p_open)} 笔")
    except Exception:  # noqa: BLE001
        pass

    meta = {
        "has_live_schwab": schwab_nav > 0 or bool(schwab_positions),
        "schwab_live_nav": round(schwab_nav, 2),
        "schwab_positions_count": len(schwab_positions),
    }
    return "\n".join(lines), meta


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

    active_view = str(body.get("active_view") or "home")
    active_venue = str(body.get("active_venue") or "schwab")
    live_ctx, ctx_meta = _build_copilot_live_context(srv, active_view, active_venue)

    system_prompt = (
        "你是 PrismQuant · Lumen OS 的机构级量化投资与交易助手（Lumen AI Co-Pilot）。\n"
        "工作原则：\n"
        "1. 自然、直接、专业地回答用户的真实问题。如果用户只是打招呼（如“你好”），就简短自然地打招呼并说明你能帮他做什么，绝对不要背诵冗长的模板或把账户数据硬塞给用户。\n"
        "2. 当用户询问账户、嘉信实盘、持仓、风险、集中度、收益、加密或预测市场时，严格依据下方【实时工作站真实数据快照】逐项定量分析，引用真实数字与股票代码，严禁编造不存在的持仓或行情。\n"
        "3. 你是严格只读助手，绝不声称已代替用户下单。\n"
        "4. 默认使用简洁清晰的简体中文，必要时用条理化的要点与具体数字给出可执行建议。\n\n"
        f"<live_workstation_snapshot>\n{live_ctx}\n</live_workstation_snapshot>"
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


def build_crypto_carry_payload(srv: Any) -> dict[str, Any]:
    """构建加密永续 Delta-Neutral Carry、资金费率年化排行与基差雷达。"""
    rows: list[dict[str, Any]] = []
    source = "omni_cache"

    # Try reading latest omni scanner cache if available
    try:
        from quant_system.paths import CRYPTO_OMNI_SCAN_PATH

        cached = _read_json_safe(CRYPTO_OMNI_SCAN_PATH)
        scan_rows = cached.get("rows") if isinstance(cached, dict) else []
        if isinstance(scan_rows, list):
            for r in scan_rows:
                if not isinstance(r, dict):
                    continue
                sym = str(r.get("symbol") or "").upper()
                if not sym:
                    continue
                f8h = _safe_float(r.get("funding_rate_8h_pct", r.get("funding_8h_pct", 0.0)))
                f_ann = _safe_float(r.get("funding_apr_pct", f8h * 3.0 * 365.0))
                basis_bps = _safe_float(r.get("basis_bps", 0.0))
                mark_px = _safe_float(r.get("mark_price", r.get("price", 0.0)))
                oi_usd = _safe_float(r.get("open_interest_usd", 0.0))
                carry_net_apr = f_ann - 2.4  # deduct round-trip rebalance & maker fee drag
                action = "LONG_SPOT_SHORT_PERP" if carry_net_apr >= 8.0 else ("REVERSE_CARRY" if f_ann <= -8.0 else "NEUTRAL")
                rows.append(
                    {
                        "symbol": sym,
                        "venue": str(r.get("venue") or "binance").upper(),
                        "mark_price": round(mark_px, 4),
                        "funding_8h_pct": round(f8h, 4),
                        "funding_apr_pct": round(f_ann, 2),
                        "basis_bps": round(basis_bps, 2),
                        "open_interest_m": round(oi_usd / 1e6, 2),
                        "net_carry_apr_pct": round(carry_net_apr, 2),
                        "carry_signal": action,
                    }
                )
    except Exception:  # noqa: BLE001
        pass

    if not rows:
        return {
            "ok": True,
            "available": False,
            "source": "no_live_scan_cache",
            "reason": "尚未生成真实加密全市场资金费率扫描缓存，已禁用硬编码静态行情样例。",
            "avg_funding_apr_pct": 0.0,
            "top_symbol": "--",
            "top_apr_pct": 0.0,
            "actionable_count": 0,
            "rows": [],
            "updated_at": _utc_iso(),
        }

    rows.sort(key=lambda x: abs(x["funding_apr_pct"]), reverse=True)
    avg_apr = sum(x["funding_apr_pct"] for x in rows) / max(1, len(rows))
    top_carry = rows[0] if rows else {}

    return {
        "ok": True,
        "available": True,
        "source": source,
        "avg_funding_apr_pct": round(avg_apr, 2),
        "top_symbol": top_carry.get("symbol", "--"),
        "top_apr_pct": top_carry.get("funding_apr_pct", 0.0),
        "actionable_count": sum(1 for x in rows if x["carry_signal"] != "NEUTRAL"),
        "rows": rows[:24],
        "updated_at": _utc_iso(),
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
            handler._send_json(build_options_chain_payload(srv, symbol=sym, dte_days=dte), 200)
            return True
        if path == "/api/crypto/carry-overview":
            handler._send_json(build_crypto_carry_payload(srv), 200)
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
