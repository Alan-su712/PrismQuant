"""PrismQuant Research OS — 隔离模拟盘前向影跑桥（Shadow Paper Track & Reality Gap 校准账本）。

安全红线（物理隔离）：
1. 使用独立 JSON 账本 `.runtime/quant_system/research_os/shadow_paper_ledger.json`（默认虚拟本金 $10,000）；
2. 绝不写入主模拟盘账本，绝不触碰任何真实券商/交易所实盘资金；
3. 同源复用纯数学 CTA 数学风险桥权重计算，使用实时盘口报价（美股优先嘉信 Schwab Quotes，回退仓内最新价）通过 PaperBroker 撮合，
   并持续统计「仿真预期滑点/收益 vs 前向纸盘实测滑点/收益」Reality Gap。
"""

from __future__ import annotations

import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from quant_system.broker.base import Quote
from quant_system.broker.paper_broker import PaperBroker
from quant_system.io_utils import atomic_write_json, safe_read_json
from quant_system.paths import RUNTIME
from quant_system.research_os.cta_engine import run_pure_math_cta_pipeline
from quant_system.research_os.data_warehouse import DEFAULT_WAREHOUSE_PATH
from quant_system.research_os.service import resolve_universe_panel


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _try_fetch_live_quotes(market: str, symbols: list[str], fallback_prices: Mapping[str, float]) -> tuple[dict[str, Quote], str]:
    """获取前向影跑实时盘口报价（美股优先本机嘉信 Schwab，失败透明回退仓内最新价）。"""
    now = datetime.now(timezone.utc)
    quotes: dict[str, Quote] = {}
    src = "warehouse_last_close"

    if market in {"tradfi", "tradfi_50"}:
        try:
            from quant_system.broker.schwab_client import SchwabClient

            sc = SchwabClient()
            live = sc.quotes(symbols[:25])
            if live:
                for sym, q in live.items():
                    px = float(q.last or q.mid or 0.0)
                    if px > 0:
                        bid = float(q.bid) if float(q.bid or 0.0) > 0 else px * 0.9998
                        ask = float(q.ask) if float(q.ask or 0.0) > 0 else px * 1.0002
                        quotes[sym.upper()] = Quote(symbol=sym.upper(), bid=bid, ask=ask, last=px, timestamp=now)
                if quotes:
                    src = "schwab_live_quotes"
        except Exception:
            pass

    # 补齐未拿到实盘报价的标的（构造带保守 3bps 点差的模拟盘口，绝不伪装成零滑点）
    for sym in symbols:
        u = sym.upper()
        if u in quotes:
            continue
        px = float(fallback_prices.get(u) or 0.0)
        if px > 0:
            quotes[u] = Quote(symbol=u, bid=round(px * 0.99985, 6), ask=round(px * 1.00015, 6), last=px, timestamp=now)
    return quotes, src


class ShadowPaperBridge:
    """研究台 → 模拟盘前向影跑控制器（独立账本 + 实测滑点 Reality Gap 追踪）。"""

    def __init__(
        self,
        *,
        base_dir: Path | None = None,
        warehouse_path: Path | None = None,
        initial_capital: float = 10000.0,
    ) -> None:
        self.base_dir = Path(base_dir) if base_dir is not None else (RUNTIME / "research_os")
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.warehouse_path = Path(warehouse_path) if warehouse_path is not None else (self.base_dir / "market_warehouse.duckdb")
        self.ledger_path = self.base_dir / "shadow_paper_ledger.json"
        self.state_path = self.base_dir / "shadow_paper_state.json"
        self.initial_capital = float(initial_capital)
        self._lock = threading.RLock()
        self._state: dict[str, Any] = self._load_state()

    def _default_state(self) -> dict[str, Any]:
        return {
            "active": False,
            "deployment_id": "",
            "deployed_utc": "",
            "last_step_utc": "",
            "last_quote_source": "",
            "step_count": 0,
            "initial_capital": self.initial_capital,
            "recipe": None,
            "equity_curve": [],
            "slippage_samples_bps": [],
            "recent_trades": [],
            "expected_benchmarks": {
                "oos_return_pct": 0.0,
                "oos_sharpe": 0.0,
                "expected_slippage_bps": 3.0,
            },
        }

    def _load_state(self) -> dict[str, Any]:
        st = self._default_state()
        raw = safe_read_json(self.state_path, default={})
        if isinstance(raw, dict):
            for k in st:
                if k in raw:
                    st[k] = raw[k]
        return st

    def _save_state(self) -> None:
        atomic_write_json(self.state_path, self._state)

    def _broker(self) -> PaperBroker:
        return PaperBroker(
            ledger_path=self.ledger_path,
            initial_capital=self.initial_capital,
            max_gross_leverage=1.0,
            fee_bps=3.0,
        )

    def deploy_recipe(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """将研究台/AI 调度台选出的纯数学 CTA 配方一键热部署至隔离模拟盘影跑。"""
        with self._lock:
            raw_mkt = str(payload.get("market") or "tradfi").strip().lower()
            mkt = raw_mkt if raw_mkt in {"tradfi", "tradfi_50", "crypto"} else "tradfi"
            iv = str(payload.get("interval") or "15m").strip().lower()
            recipe = {
                "id": str(payload.get("recipe_id") or payload.get("id") or "custom_math_cta"),
                "label_cn": str(payload.get("label_cn") or "研究台优选纯数学 CTA"),
                "market": mkt,
                "interval": iv,
                "w_csmom": float(payload.get("w_csmom", 0.35)),
                "w_tsmom": float(payload.get("w_tsmom", 0.35)),
                "w_orderflow": float(payload.get("w_orderflow", 0.20)),
                "w_oi_fr": float(payload.get("w_oi_fr", 0.10)),
                "top_k": max(1, min(15, int(payload.get("top_k", 3)))),
                "rebalance_bars": max(1, min(48, int(payload.get("rebalance_bars", 12)))),
                "no_trade_band": max(0.0, min(0.20, float(payload.get("no_trade_band", 0.04)))),
                "mtf_trend_filter": bool(payload.get("mtf_trend_filter", True)),
                "high_vol_scale": max(0.1, min(1.0, float(payload.get("high_vol_scale", 0.35)))),
                "allow_short": False,  # PaperBroker 为严格现货/多头无裸卖空隔离账本
            }
            reset_book = bool(payload.get("reset_ledger", False))
            if reset_book and self.ledger_path.is_file():
                try:
                    self.ledger_path.unlink()
                except OSError:
                    pass
                self._state = self._default_state()

            self._state["active"] = True
            self._state["deployment_id"] = f"shadow-{uuid.uuid4().hex[:8]}"
            self._state["deployed_utc"] = _utc_now_iso()
            self._state["recipe"] = recipe
            self._state["expected_benchmarks"] = {
                "oos_return_pct": round(float(payload.get("expected_oos_return_pct", 0.0)), 2),
                "oos_sharpe": round(float(payload.get("expected_oos_sharpe", 0.0)), 2),
                "expected_slippage_bps": round(float(payload.get("expected_slippage_bps", 3.0)), 2),
            }
            # 确保独立账本立即初始化
            self._broker()
            self._save_state()
            return self.get_status()

    def toggle_active(self, enabled: bool) -> dict[str, Any]:
        with self._lock:
            if enabled and not self._state.get("recipe"):
                return {"ok": False, "error": "尚未部署任何研究台配方，请先一键部署冠军配方"}
            self._state["active"] = bool(enabled)
            self._save_state()
            return self.get_status()

    def reset_ledger(self) -> dict[str, Any]:
        with self._lock:
            if self.ledger_path.is_file():
                try:
                    self.ledger_path.unlink()
                except OSError:
                    pass
            recipe_keep = self._state.get("recipe")
            bench_keep = self._state.get("expected_benchmarks")
            self._state = self._default_state()
            if recipe_keep:
                self._state["recipe"] = recipe_keep
                self._state["expected_benchmarks"] = bench_keep
            self._broker()
            self._save_state()
            return self.get_status()

    def step_forward_paper(
        self,
        *,
        quotes_override: Mapping[str, Quote] | None = None,
        panel_override: Mapping[str, list[dict[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        """推进一拍前向模拟盘影跑：重算目标权重 → 按实时盘口执行隔离 PaperBroker 调仓 → 更新 Reality Gap。"""
        with self._lock:
            recipe = self._state.get("recipe")
            if not isinstance(recipe, dict):
                return {"ok": False, "error": "影跑尚未部署配方，请先部署冠军或自定义纯数学 CTA 配方"}

            mkt = str(recipe.get("market") or "tradfi")
            iv = str(recipe.get("interval") or "15m")
            panel, _ = resolve_universe_panel(
                market=mkt,
                interval=iv,
                limit=1500,
                warehouse_path=self.warehouse_path,
                panel_override=panel_override,
            )
            cta = run_pure_math_cta_pipeline(
                panel,
                market="tradfi" if mkt.startswith("tradfi") else "crypto",
                interval=iv,
                top_k=int(recipe.get("top_k", 3)),
                allow_short=False,
                w_csmom=float(recipe.get("w_csmom", 0.35)),
                w_tsmom=float(recipe.get("w_tsmom", 0.35)),
                w_orderflow=float(recipe.get("w_orderflow", 0.20)),
                w_oi_fr=float(recipe.get("w_oi_fr", 0.10)),
                rebalance_bars=int(recipe.get("rebalance_bars", 12)),
                no_trade_band=float(recipe.get("no_trade_band", 0.04)),
                mtf_trend_filter=bool(recipe.get("mtf_trend_filter", True)),
                high_vol_scale=float(recipe.get("high_vol_scale", 0.35)),
            )
            if not cta.get("ok"):
                return {"ok": False, "error": str(cta.get("error") or "影跑权重计算失败")}

            # 提取目标多头权重字典（归一化至 <= 0.95 保留 5% 现金缓冲）
            target_weights: dict[str, float] = {}
            for pos in cta.get("latest_sim_allocation") or []:
                if pos.get("side") == "LONG":
                    target_weights[str(pos["symbol"]).upper()] = float(pos["weight_pct"]) / 100.0
            w_tot = sum(target_weights.values())
            if w_tot > 0.95:
                scale = 0.95 / w_tot
                target_weights = {k: round(v * scale, 4) for k, v in target_weights.items()}

            broker = self._broker()
            held_syms = set(broker.positions().keys())
            all_syms = sorted(held_syms | set(target_weights.keys()) | set(list(panel.keys())[:12]))
            fallback_px = {
                sym.upper(): float(bars[-1]["c"])
                for sym, bars in panel.items()
                if bars and float(bars[-1].get("c") or 0.0) > 0
            }
            if quotes_override is not None:
                quotes = {k.upper(): v for k, v in quotes_override.items()}
                q_src = "caller_quotes"
            else:
                quotes, q_src = _try_fetch_live_quotes(mkt, all_syms, fallback_px)

            # 1) 先估值当前权益，再按换手死区执行先卖后买调仓
            equity_before = broker.mark_equity(quotes)
            band = max(0.01, float(recipe.get("no_trade_band", 0.04)))
            cur_positions = broker.positions()
            executed_orders: list[dict[str, Any]] = []
            step_slips: list[float] = []

            # 先减仓/平仓
            for sym, pos in list(cur_positions.items()):
                q = quotes.get(sym)
                if not q or q.mid <= 0:
                    continue
                cur_w = (pos.quantity * q.mid) / max(equity_before, 1.0)
                tgt_w = float(target_weights.get(sym, 0.0))
                if cur_w - tgt_w >= band or (tgt_w == 0.0 and cur_w > 0.01):
                    sell_val = max(0.0, (cur_w - tgt_w) * equity_before)
                    sell_qty = min(pos.quantity, sell_val / max(q.bid, 1e-6))
                    if sell_qty > 1e-5:
                        limit_px = round(q.bid * 0.9995, 4)
                        try:
                            oid = broker.submit_limit(sym, "SELL", round(sell_qty, 6), limit_px)
                            slip_bps = abs(q.mid - q.bid) / max(q.mid, 1e-6) * 1e4
                            step_slips.append(slip_bps)
                            executed_orders.append({
                                "ts_utc": _utc_now_iso(),
                                "order_id": oid,
                                "symbol": sym,
                                "side": "SELL",
                                "qty": round(sell_qty, 4),
                                "ref_mid": round(q.mid, 4),
                                "fill_est": round(q.bid, 4),
                                "slip_bps": round(slip_bps, 2),
                            })
                        except Exception:
                            pass

            broker.sync(quotes)

            # 再加仓/开仓
            equity_mid = broker.mark_equity(quotes)
            cur_positions = broker.positions()
            for sym, tgt_w in target_weights.items():
                q = quotes.get(sym)
                if not q or q.ask <= 0:
                    continue
                pos = cur_positions.get(sym)
                cur_val = (pos.quantity * q.mid) if pos else 0.0
                cur_w = cur_val / max(equity_mid, 1.0)
                if tgt_w - cur_w >= band:
                    buy_val = min(broker.available_cash() * 0.98, (tgt_w - cur_w) * equity_mid)
                    if buy_val >= 25.0:
                        buy_qty = buy_val / max(q.ask, 1e-6)
                        limit_px = round(q.ask * 1.0005, 4)
                        try:
                            oid = broker.submit_limit(sym, "BUY", round(buy_qty, 6), limit_px)
                            slip_bps = abs(q.ask - q.mid) / max(q.mid, 1e-6) * 1e4
                            step_slips.append(slip_bps)
                            executed_orders.append({
                                "ts_utc": _utc_now_iso(),
                                "order_id": oid,
                                "symbol": sym,
                                "side": "BUY",
                                "qty": round(buy_qty, 4),
                                "ref_mid": round(q.mid, 4),
                                "fill_est": round(q.ask, 4),
                                "slip_bps": round(slip_bps, 2),
                            })
                        except Exception:
                            pass

            broker.sync(quotes)
            equity_after = broker.mark_equity(quotes)
            now_iso = _utc_now_iso()

            self._state["step_count"] = int(self._state.get("step_count", 0)) + 1
            self._state["last_step_utc"] = now_iso
            self._state["last_quote_source"] = q_src
            curve = list(self._state.get("equity_curve") or [])
            curve.append({"t_utc": now_iso, "equity": round(equity_after, 2), "orders": len(executed_orders)})
            self._state["equity_curve"] = curve[-120:]

            slips = list(self._state.get("slippage_samples_bps") or [])
            slips.extend(round(s, 2) for s in step_slips)
            self._state["slippage_samples_bps"] = slips[-200:]

            recent = list(self._state.get("recent_trades") or [])
            recent.extend(executed_orders)
            self._state["recent_trades"] = recent[-30:]
            self._save_state()

            status = self.get_status(quotes=quotes)
            status["step_orders"] = executed_orders
            return status

    def get_status(self, *, quotes: Mapping[str, Quote] | None = None) -> dict[str, Any]:
        with self._lock:
            broker = self._broker()
            positions = broker.positions()
            q_map = dict(quotes) if quotes is not None else {}
            if positions and not q_map:
                # 无外部报价时用持仓成本价作为保底估值，避免页面查询阻塞外网
                now = datetime.now(timezone.utc)
                for sym, pos in positions.items():
                    px = float(pos.avg_price or 0.0)
                    if px > 0:
                        q_map[sym] = Quote(symbol=sym, bid=px, ask=px, last=px, timestamp=now)
            equity = broker.mark_equity(q_map) if q_map else broker.cash()
            init_cap = max(1.0, float(self._state.get("initial_capital") or self.initial_capital))
            ret_pct = (equity / init_cap - 1.0) * 100.0
            slips = list(self._state.get("slippage_samples_bps") or [])
            realized_slip = round(sum(slips) / len(slips), 2) if slips else 0.0
            exp_bench = self._state.get("expected_benchmarks") or {}
            exp_slip = float(exp_bench.get("expected_slippage_bps", 3.0))
            pos_list = []
            for sym, pos in sorted(positions.items()):
                px = float(q_map[sym].mid) if sym in q_map else float(pos.avg_price or 0.0)
                mv = pos.quantity * px
                pos_list.append({
                    "symbol": sym,
                    "qty": round(pos.quantity, 4),
                    "avg_cost": round(float(pos.avg_price or 0.0), 4),
                    "market_value": round(mv, 2),
                    "weight_pct": round(mv / max(equity, 1.0) * 100.0, 1),
                })

            return {
                "ok": True,
                "active": bool(self._state.get("active")),
                "deployment_id": self._state.get("deployment_id", ""),
                "deployed_utc": self._state.get("deployed_utc", ""),
                "last_step_utc": self._state.get("last_step_utc", ""),
                "last_quote_source": self._state.get("last_quote_source", ""),
                "step_count": int(self._state.get("step_count", 0)),
                "recipe": self._state.get("recipe"),
                "equity_usd": round(equity, 2),
                "cash_usd": round(broker.cash(), 2),
                "fees_paid_usd": round(broker.fees_paid(), 2),
                "forward_return_pct": round(ret_pct, 2),
                "fill_count": len(broker.fills()),
                "positions": pos_list,
                "reality_gap": {
                    "expected_slippage_bps": round(exp_slip, 2),
                    "realized_slippage_bps": realized_slip,
                    "slippage_model": "half_spread_estimate",
                    "slippage_note_zh": "按盘口半价差估算，未计真实成交冲击与排队损失，并非成交回报实测",
                    "slippage_drift_bps": round(realized_slip - exp_slip, 2) if slips else 0.0,
                    "expected_oos_return_pct": float(exp_bench.get("oos_return_pct", 0.0)),
                    "expected_oos_sharpe": float(exp_bench.get("oos_sharpe", 0.0)),
                    "forward_return_pct": round(ret_pct, 2),
                },
                "equity_curve": list(self._state.get("equity_curve") or [])[-40:],
                "recent_trades": list(reversed(self._state.get("recent_trades") or []))[:10],
            }


_SHADOW_LOCK = threading.Lock()
_SHADOW_BRIDGES: dict[str, ShadowPaperBridge] = {}


def get_shadow_paper_bridge(
    *,
    base_dir: Path | None = None,
    warehouse_path: Path | None = None,
) -> ShadowPaperBridge:
    root = Path(base_dir) if base_dir is not None else (RUNTIME / "research_os")
    key = str(root.resolve())
    with _SHADOW_LOCK:
        inst = _SHADOW_BRIDGES.get(key)
        if inst is None:
            inst = ShadowPaperBridge(
                base_dir=root,
                warehouse_path=warehouse_path or (root / "market_warehouse.duckdb"),
            )
            _SHADOW_BRIDGES[key] = inst
        return inst
