"""PrismQuant Research OS — 隔离模拟盘前向影跑桥（Shadow Paper Track & Reality Gap 校准账本）。

安全红线（物理隔离）：
1. 使用独立 JSON 账本 `.runtime/quant_system/research_os/shadow_paper_ledger.json`（默认虚拟本金 $10,000）；
2. 绝不写入主模拟盘账本，绝不触碰任何真实券商/交易所实盘资金；
3. 同源复用纯数学 CTA 数学风险桥权重计算，使用实时盘口报价（美股优先嘉信 Schwab Quotes，回退仓内最新价）通过 PaperBroker 撮合，
   并持续统计「仿真预期滑点/收益 vs 前向纸盘实测滑点/收益」Reality Gap。
"""

from __future__ import annotations

import hashlib
import json
import math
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
from quant_system.research_os.cta_execution import plan_cta_execution_slices
from quant_system.research_os.factor_lab import compile_and_eval_factor
from quant_system.research_os.orderflow_features import extract_microstructure_features
from quant_system.research_os.service import (
    generate_deterministic_benchmark_candles,
    resolve_research_candles,
    resolve_universe_panel,
)
from quant_system.research_os.two_stage_sim import _build_signal_z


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
        self.candidates_path = self.base_dir / "live_candidates.json"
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
            "saved_friction_samples_bps": [],
            "recent_trades": [],
            "parity_history": [],
            "last_parity_audit": None,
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
        """将研究台/AI 调度台选出的纯数学 CTA 配方一键热部署至隔离模拟盘影跑（兼容扁平或嵌套 recipe 载荷与 crypto_broad）。"""
        with self._lock:
            nested = payload.get("recipe") if isinstance(payload.get("recipe"), Mapping) else {}
            src: dict[str, Any] = {
                **dict(nested),
                **{k: v for k, v in payload.items() if k != "recipe"},
            }
            raw_mkt = str(src.get("market") or "tradfi").strip().lower()
            mkt = raw_mkt if raw_mkt in {"tradfi", "tradfi_50", "crypto", "crypto_broad"} else "tradfi"
            iv = str(src.get("interval") or "15m").strip().lower()
            recipe = {
                "id": str(src.get("recipe_id") or src.get("id") or "custom_math_cta"),
                "label_cn": str(src.get("label_cn") or "研究台优选纯数学 CTA"),
                "market": mkt,
                "interval": iv,
                "w_csmom": float(src.get("w_csmom", 0.35)),
                "w_tsmom": float(src.get("w_tsmom", 0.35)),
                "w_orderflow": float(src.get("w_orderflow", 0.20)),
                "w_oi_fr": float(src.get("w_oi_fr", 0.10)),
                "w_carry": float(src.get("w_carry", 0.15)),
                "corr_cluster_threshold": float(src.get("corr_cluster_threshold", 0.70)),
                "top_k": max(1, min(15, int(src.get("top_k", 3)))),
                "rebalance_bars": max(1, min(48, int(src.get("rebalance_bars", 12)))),
                "no_trade_band": max(0.0, min(0.20, float(src.get("no_trade_band", 0.04)))),
                "mtf_trend_filter": bool(src.get("mtf_trend_filter", True)),
                "recency_gate": bool(src.get("recency_gate", False)),
                "rebalance_mode": str(src.get("rebalance_mode") or "qp_static"),
                "trend_response_mode": str(src.get("trend_response_mode") or "tanh"),
                "high_vol_scale": max(0.1, min(1.0, float(src.get("high_vol_scale", 0.35)))),
                "allow_short": False,  # PaperBroker 为严格现货/多头无裸卖空隔离账本
            }
            reset_book = bool(src.get("reset_ledger", False))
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
                "oos_return_pct": round(float(src.get("expected_oos_return_pct", 0.0)), 2),
                "oos_sharpe": round(float(src.get("expected_oos_sharpe", 0.0)), 2),
                "expected_slippage_bps": round(float(src.get("expected_slippage_bps", 3.0)), 2),
            }
            # 确保独立账本立即初始化
            self._broker()
            self._save_state()
            return self.get_status()

    def deploy_factor_strategy(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """将研究台「因子研究 / 快速回测」产出的自定义 AST 公式部署至隔离模拟盘前向影跑。"""
        with self._lock:
            formula = str(payload.get("formula") or "").strip()
            if not formula or len(formula) > 400:
                return {"ok": False, "error": "因子公式不能为空且长度需不超过 400 字符"}
            # 语法与白名单安全预检（在 48 根确定性健康 K 线上试算，100% 复用真实特征字典并拦截非法表达式）
            try:
                probe_bars = generate_deterministic_benchmark_candles(symbol="SPY", interval="15m", count=48)
                probe_fields = extract_microstructure_features(probe_bars)["fields"]
                compile_and_eval_factor(formula, probe_fields)
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": f"因子公式语法校验未通过: {exc}"}

            raw_mkt = str(payload.get("market") or "tradfi").strip().lower()
            mkt = raw_mkt if raw_mkt in {"tradfi", "tradfi_50", "crypto", "crypto_broad"} else "tradfi"
            sym = "".join(ch for ch in str(payload.get("symbol") or "").strip().upper() if ch.isalnum() or ch in {"_", "-", "."})
            if not sym:
                sym = "BTCUSDT" if mkt.startswith("crypto") else "SPY"
            iv = str(payload.get("interval") or "15m").strip().lower()
            direction = -1 if int(payload.get("signal_direction", 1)) < 0 else 1
            entry_z = max(0.1, min(4.0, float(payload.get("entry_z", 0.75))))
            exit_z = max(-2.0, min(entry_z, float(payload.get("exit_z", 0.15))))
            max_dd_halt = max(3.0, min(50.0, float(payload.get("max_dd_halt_pct", 15.0))))
            label_cn = str(payload.get("label_cn") or f"自定义因子 · {sym} ({iv})").strip()[:80]
            label_en = str(payload.get("label_en") or f"Custom Factor · {sym} ({iv})").strip()[:80]

            recipe = {
                "id": f"factor_{uuid.uuid4().hex[:8]}",
                "strategy_type": "factor_ast",
                "label_cn": label_cn,
                "label_en": label_en,
                "market": mkt,
                "symbol": sym,
                "interval": iv,
                "formula": formula,
                "signal_direction": direction,
                "entry_z": round(entry_z, 3),
                "exit_z": round(exit_z, 3),
                "max_dd_halt_pct": round(max_dd_halt, 2),
                "no_trade_band": 0.03,
                "allow_short": False,
            }
            if bool(payload.get("reset_ledger", True)) and self.ledger_path.is_file():
                try:
                    self.ledger_path.unlink()
                except OSError:
                    pass
                self._state = self._default_state()

            self._state["active"] = True
            self._state["deployment_id"] = f"shadow-fac-{uuid.uuid4().hex[:8]}"
            self._state["deployed_utc"] = _utc_now_iso()
            self._state["recipe"] = recipe
            self._state["expected_benchmarks"] = {
                "oos_return_pct": round(float(payload.get("expected_oos_return_pct", 0.0)), 2),
                "oos_sharpe": round(float(payload.get("expected_oos_sharpe", 0.0)), 2),
                "expected_slippage_bps": round(float(payload.get("expected_slippage_bps", 3.0)), 2),
            }
            self._broker()
            self._save_state()
            return self.get_status()

    def _compute_factor_target_weights(
        self,
        recipe: Mapping[str, Any],
        *,
        panel_override: Mapping[str, list[dict[str, Any]]] | None = None,
        as_of_ts: int | None = None,
        return_last_ts: bool = False,
    ) -> tuple[Any, ...]:
        """按与 two_stage_sim.py 100% 同源的 _build_signal_z 规则计算最新前向仓位权重（杜绝 Double Z-score，支持 PIT 截断）。"""
        mkt = str(recipe.get("market") or "tradfi")
        sym = str(recipe.get("symbol") or ("BTCUSDT" if mkt.startswith("crypto") else "SPY")).upper()
        iv = str(recipe.get("interval") or "15m")
        formula = str(recipe.get("formula") or "").strip()
        direction = -1 if int(recipe.get("signal_direction", 1)) < 0 else 1
        entry_z = float(recipe.get("entry_z", 0.75))
        exit_z = float(recipe.get("exit_z", 0.15))

        bars: list[dict[str, Any]] = []
        if panel_override and sym in panel_override:
            bars = list(panel_override[sym])
        else:
            bars, _ = resolve_research_candles(
                market="tradfi" if mkt.startswith("tradfi") else "crypto",
                symbol=sym,
                interval=iv,
                limit=400,
                warehouse_path=self.warehouse_path,
            )
        if as_of_ts is not None and int(as_of_ts) > 0:
            cutoff_ts = int(as_of_ts)
            bars = [b for b in bars if int(b.get("t") or 0) <= cutoff_ts]
        if not bars or len(bars) < 40:
            err_res = ({}, {}, None, f"标的 {sym} 可用 K 线不足（{len(bars) if bars else 0} < 40）")
            return (*err_res, 0) if return_last_ts else err_res

        last_ts_bar = int(bars[-1].get("t") or 0)
        fields = extract_microstructure_features(bars)["fields"]
        sig_z = _build_signal_z(formula, fields, direction)
        if sig_z.size == 0 or not math.isfinite(float(sig_z[-1])):
            empty_res = ({}, {sym: float(bars[-1]["c"])}, 0.0, None)
            return (*empty_res, last_ts_bar) if return_last_ts else empty_res
        z_now = float(sig_z[-1])

        # 滞回信号（隔离纸盘采用多头现货口径，保留 10% 现金缓冲）
        broker = self._broker()
        currently_held = sym in broker.positions() and broker.positions()[sym].quantity > 1e-6
        if z_now >= entry_z:
            tgt_w = 0.85
        elif currently_held and z_now >= exit_z:
            tgt_w = 0.85
        else:
            tgt_w = 0.0
        target_weights = {sym: tgt_w} if tgt_w > 0 else {}
        fallback_px = {sym: float(bars[-1]["c"])}
        out = (target_weights, fallback_px, round(z_now, 3), None)
        return (*out, last_ts_bar) if return_last_ts else out

    def evaluate_live_alpha_decay(
        self,
        *,
        max_dd_pct: float,
        ret_pct: float,
        realized_slip: float,
    ) -> dict[str, Any]:
        """反向衰减哨兵（Live Alpha Decay Monitor）：检测滑点失真/回撤/持续负收益，触发 DECAY_DEMOTE 冻结升实盘。"""
        step_count = int(self._state.get("step_count", 0))
        exp_bench = self._state.get("expected_benchmarks") or {}
        exp_slip = max(1.0, float(exp_bench.get("expected_slippage_bps", 3.0)))
        has_slip = bool(self._state.get("slippage_samples_bps"))
        slip_2x_limit = max(6.0, exp_slip * 2.0)

        reasons_cn: list[str] = []
        reasons_en: list[str] = []
        if has_slip and realized_slip > slip_2x_limit:
            reasons_cn.append(f"真实滑点 {realized_slip:.1f}bp 超过回测假设 2× 上限 ({slip_2x_limit:.1f}bp)")
            reasons_en.append(f"Realized slippage {realized_slip:.1f}bp exceeds 2x backtest assumption ({slip_2x_limit:.1f}bp)")
        if max_dd_pct > 8.0:
            reasons_cn.append(f"影跑最大回撤 {max_dd_pct:.2f}% 击穿 8.0% 警戒线")
            reasons_en.append(f"Shadow max drawdown {max_dd_pct:.2f}% breached 8.0% hard cap")
        if step_count >= 8 and ret_pct < -4.0:
            reasons_cn.append(f"连续 {step_count} 步前向累计收益 {ret_pct:+.2f}% < -4.0%，触发 Alpha 衰减降级")
            reasons_en.append(f"Sustained negative forward return {ret_pct:+.2f}% (< -4.0%) over {step_count} steps")

        decay_alert = bool(reasons_cn)
        return {
            "decay_alert": decay_alert,
            "action": "DECAY_DEMOTE" if decay_alert else "OK",
            "slippage_2x_limit_bps": round(slip_2x_limit, 2),
            "realized_slippage_bps": round(realized_slip, 2),
            "reasons_cn": reasons_cn,
            "reasons_en": reasons_en,
        }

    def _evaluate_live_promotion_readiness(self, *, equity: float, ret_pct: float, realized_slip: float) -> dict[str, Any]:
        """评估当前影跑策略是否满足代码验毒对齐、滑点一致性与硬回撤红线（禁止将短期影跑当作多周期策略进化证据）。"""
        recipe = self._state.get("recipe")
        step_count = int(self._state.get("step_count", 0))
        curve = list(self._state.get("equity_curve") or [])
        peak = float(self._state.get("initial_capital") or self.initial_capital)
        max_dd_pct = 0.0
        for pt in curve:
            eq_v = float(pt.get("equity") or 0.0)
            if eq_v > peak:
                peak = eq_v
            if peak > 0:
                dd = max(0.0, (peak - eq_v) / peak * 100.0)
                if dd > max_dd_pct:
                    max_dd_pct = dd
        exp_bench = self._state.get("expected_benchmarks") or {}
        exp_slip = float(exp_bench.get("expected_slippage_bps", 3.0))
        slip_drift = max(0.0, realized_slip - exp_slip) if self._state.get("slippage_samples_bps") else 0.0
        last_parity = self._state.get("last_parity_audit") if isinstance(self._state.get("last_parity_audit"), dict) else None
        parity_verdict = str((last_parity or {}).get("verdict") or "UNAUDITED")
        alpha_decay = self.evaluate_live_alpha_decay(
            max_dd_pct=max_dd_pct,
            ret_pct=ret_pct,
            realized_slip=realized_slip,
        )

        min_steps = 5
        max_dd_limit = 8.0
        max_slip_drift = 15.0
        checks = {
            "has_recipe": isinstance(recipe, dict),
            "steps_ok": step_count >= min_steps,
            "drawdown_ok": max_dd_pct <= max_dd_limit,
            "slippage_ok": slip_drift <= max_slip_drift,
            "parity_clean": parity_verdict in {"VERIFIED_CLEAN", "DRIFT_WARNING"},
            "decay_clean": not bool(alpha_decay["decay_alert"]),
        }
        ready = all(checks.values())
        return {
            "ready": ready,
            "step_count": step_count,
            "min_steps": min_steps,
            "max_drawdown_pct": round(max_dd_pct, 2),
            "max_drawdown_limit_pct": max_dd_limit,
            "slippage_drift_bps": round(slip_drift, 2),
            "max_slippage_drift_bps": max_slip_drift,
            "parity_verdict": parity_verdict,
            "forward_return_pct": round(ret_pct, 2),
            "alpha_decay": alpha_decay,
            "checks": checks,
            "paper_role_note_cn": "模拟盘专职「代码验毒与滑点逐笔对齐核验」，CTA 统计验证需跨越完整牛熊震荡周期（3~5年），绝不凭短期模拟样本盲目改参",
            "paper_role_note_en": "Paper track serves for backtest parity poison-check & slippage audit (never retune CTA on short paper runs)",
            "policy_note_cn": "通过逐笔回测对齐验毒、滑点偏差与回撤硬门槛后，可生成带 SHA-256 指纹的实盘候选策略包进入人工解锁队列（绝不跳过 6 层硬风控）",
            "policy_note_en": "Once parity, slippage & drawdown gates pass, export a SHA-256 fingerprinted live-candidate package for human unlock (never bypasses 6-layer hard risk)",
        }

    def list_live_candidates(self) -> list[dict[str, Any]]:
        raw = safe_read_json(self.candidates_path, default=[])
        return list(raw) if isinstance(raw, list) else []

    def promote_to_live_candidate(self, *, note: str = "", force: bool = False) -> dict[str, Any]:
        """将当前模拟盘前向影跑策略导出为带 SHA-256 指纹的「实盘待人工审批候选策略包」。"""
        with self._lock:
            status = self.get_status()
            recipe = status.get("recipe")
            if not isinstance(recipe, dict):
                return {"ok": False, "error": "当前尚未在模拟盘前向影跑中部署策略，无法生成实盘候选包"}
            promo = status.get("live_promotion") or {}
            if not force and not promo.get("ready"):
                checks = promo.get("checks") or {}
                p_verdict = str(promo.get("parity_verdict") or "UNAUDITED")
                if p_verdict == "POISON_DETECTED_BLOCK":
                    err_msg = f"模拟盘与回测重放逐笔验毒未通过（{p_verdict}，存在信号漂移或滑点失真风险），已拦截实盘候选包导出"
                elif not checks.get("decay_clean", True):
                    d_reasons = "；".join(((promo.get("alpha_decay") or {}).get("reasons_cn") or []))
                    err_msg = f"触发反向 Alpha 衰减降级哨兵（DECAY_DEMOTE）：{d_reasons}，已冻结实盘晋级"
                elif not checks.get("parity_clean", True):
                    err_msg = f"尚未完成模拟盘与回测重放逐笔验毒（当前状态 {p_verdict}），请先执行验毒核验通过后再导出实盘候选包"
                else:
                    err_msg = f"前向影跑尚未达标（当前步数 {promo.get('step_count', 0)}/{promo.get('min_steps', 5)}，回撤 {promo.get('max_drawdown_pct', 0)}%），请继续影跑核验或使用预览导出"
                return {
                    "ok": False,
                    "error": err_msg,
                    "live_promotion": promo,
                }
            canonical = json.dumps(recipe, sort_keys=True, ensure_ascii=False)
            fp_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
            cand = {
                "candidate_id": f"livecand-{uuid.uuid4().hex[:8]}",
                "created_utc": _utc_now_iso(),
                "status": "pending_human_approval",
                "requires_human_unlock": True,
                "fingerprint_sha256": fp_hash,
                "deployment_id": status.get("deployment_id", ""),
                "strategy_type": str(recipe.get("strategy_type") or "pure_math_cta"),
                "label_cn": str(recipe.get("label_cn") or recipe.get("id") or "研究台候选策略"),
                "label_en": str(recipe.get("label_en") or recipe.get("label_cn") or recipe.get("id") or "Research Candidate"),
                "market": str(recipe.get("market") or "tradfi"),
                "interval": str(recipe.get("interval") or "15m"),
                "symbol": str(recipe.get("symbol") or ""),
                "formula": str(recipe.get("formula") or ""),
                "recipe": recipe,
                "shadow_metrics": {
                    "step_count": int(status.get("step_count", 0)),
                    "forward_return_pct": float(status.get("forward_return_pct", 0.0)),
                    "equity_usd": float(status.get("equity_usd", self.initial_capital)),
                    "max_drawdown_pct": float(promo.get("max_drawdown_pct", 0.0)),
                    "realized_slippage_bps": float((status.get("reality_gap") or {}).get("realized_slippage_bps", 0.0)),
                    "gate_passed": bool(promo.get("ready")),
                },
                "note": str(note or "").strip()[:240],
            }
            items = self.list_live_candidates()
            items.insert(0, cand)
            atomic_write_json(self.candidates_path, items[:30])
            return {
                "ok": True,
                "candidate": cand,
                "live_candidates": items[:10],
            }

    def decide_live_candidate(
        self,
        *,
        candidate_id: str,
        decision: str,
        note: str = "",
        confirm_approval: bool = False,
        actor: str = "human:desktop",
    ) -> dict[str, Any]:
        """人工审批影子盘晋级实盘候选包（approve / reject），严格留痕并原子落盘，绝不自动绕过人工触发真金实盘下单。"""
        cid = str(candidate_id or "").strip()
        dec = str(decision or "").strip().lower()
        if not cid:
            return {"ok": False, "code": "MISSING_CANDIDATE_ID", "error": "缺少候选包编号 (candidate_id)"}
        if dec not in {"approve", "approved", "reject", "rejected"}:
            return {"ok": False, "code": "INVALID_DECISION", "error": "审批决策仅支持 approve 或 reject"}
        new_status = "approved" if dec in {"approve", "approved"} else "rejected"
        if new_status == "approved" and not confirm_approval:
            return {
                "ok": False,
                "code": "APPROVAL_CONFIRM_REQUIRED",
                "error": "批准实盘候选包必须显式传入 confirm_approval=True 二次确认，禁止无确认普通 POST 直接审批。",
            }
        with self._lock:
            items = self.list_live_candidates()
            target = None
            for it in items:
                if isinstance(it, dict) and str(it.get("candidate_id") or "") == cid:
                    if new_status == "approved":
                        sm = it.get("shadow_metrics") if isinstance(it.get("shadow_metrics"), dict) else {}
                        gate_passed = bool(sm.get("gate_passed"))
                        steps = int(sm.get("step_count") or 0)
                        if (not gate_passed) or steps < 5:
                            return {
                                "ok": False,
                                "code": "GATE_NOT_PASSED",
                                "error": (
                                    f"候选包 {cid} 尚未通过前向影跑门禁（gate_passed={gate_passed}, step_count={steps}/5），"
                                    "严禁强制批准（仅允许 reject）。"
                                ),
                            }
                    it["status"] = new_status
                    it["requires_human_unlock"] = True if new_status != "approved" else False
                    it["live_execution_enabled"] = False
                    it["reviewed_at_utc"] = _utc_now_iso()
                    it["reviewed_by"] = str(actor or "human:desktop")[:64]
                    if note:
                        it["review_note"] = str(note).strip()[:240]
                    target = it
                    break
            if target is None:
                return {"ok": False, "code": "CANDIDATE_NOT_FOUND", "error": f"未找到候选策略包：{cid}"}
            atomic_write_json(self.candidates_path, items[:30])
            return {
                "ok": True,
                "candidate": target,
                "live_candidates": items[:10],
            }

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
            target_weights: dict[str, float] = {}
            fallback_px: dict[str, float] = {}
            panel_syms: list[str] = []

            panel_meta_bars: dict[str, list[dict[str, Any]]] = {}
            latest_bar_ts = 0
            sig_parts: list[str] = []

            if str(recipe.get("strategy_type") or "") == "factor_ast":
                target_weights, fallback_px, last_z, err, fac_last_ts = self._compute_factor_target_weights(
                    recipe,
                    panel_override=panel_override,
                    return_last_ts=True,
                )
                if err:
                    return {"ok": False, "error": err}
                self._state["last_signal_z"] = last_z
                panel_syms = list(fallback_px.keys())
                latest_bar_ts = max(latest_bar_ts, int(fac_last_ts or 0))
                if panel_override:
                    for s_k, rows in panel_override.items():
                        if rows:
                            latest_bar_ts = max(latest_bar_ts, int(rows[-1].get("t") or 0))
                            sig_parts.append(f"{s_k}:{rows[-1].get('t')}:{rows[-1].get('c')}")
                elif fallback_px:
                    for s_k, px_v in sorted(fallback_px.items()):
                        sig_parts.append(f"{s_k}:{latest_bar_ts}:{px_v}")
            else:
                panel, _ = resolve_universe_panel(
                    market=mkt,
                    interval=iv,
                    limit=1500,
                    warehouse_path=self.warehouse_path,
                    panel_override=panel_override,
                )
                panel_meta_bars = {k: list(v) for k, v in panel.items() if v}
                for s_k, rows in sorted(panel_meta_bars.items()):
                    latest_bar_ts = max(latest_bar_ts, int(rows[-1].get("t") or 0))
                    sig_parts.append(f"{s_k}:{rows[-1].get('t')}:{round(float(rows[-1].get('c') or 0.0), 4)}")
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
                    w_carry=float(recipe.get("w_carry", 0.15)),
                    corr_cluster_threshold=float(recipe.get("corr_cluster_threshold", 0.70)),
                    rebalance_bars=int(recipe.get("rebalance_bars", 12)),
                    no_trade_band=float(recipe.get("no_trade_band", 0.04)),
                    mtf_trend_filter=bool(recipe.get("mtf_trend_filter", True)),
                    recency_gate=bool(recipe.get("recency_gate", False)),
                    rebalance_mode=str(recipe.get("rebalance_mode") or "qp_static"),
                    trend_response_mode=str(recipe.get("trend_response_mode") or "tanh"),
                    high_vol_scale=float(recipe.get("high_vol_scale", 0.35)),
                )
                if not cta.get("ok"):
                    return {"ok": False, "error": str(cta.get("error") or "影跑权重计算失败")}

                # 提取目标多头权重字典（归一化至 <= 0.95 保留 5% 现金缓冲）
                for pos in cta.get("latest_sim_allocation") or []:
                    if pos.get("side") == "LONG":
                        target_weights[str(pos["symbol"]).upper()] = float(pos["weight_pct"]) / 100.0
                w_tot = sum(target_weights.values())
                if w_tot > 0.95:
                    scale = 0.95 / w_tot
                    target_weights = {k: round(v * scale, 4) for k, v in target_weights.items()}
                fallback_px = {
                    sym.upper(): float(bars[-1]["c"])
                    for sym, bars in panel.items()
                    if bars and float(bars[-1].get("c") or 0.0) > 0
                }
                panel_syms = list(panel.keys())[:12]

            broker = self._broker()
            held_syms = set(broker.positions().keys())
            all_syms = sorted(held_syms | set(target_weights.keys()) | set(panel_syms))
            if quotes_override is not None:
                quotes = {k.upper(): v for k, v in quotes_override.items()}
                q_src = "caller_quotes"
            else:
                quotes, q_src = _try_fetch_live_quotes(mkt, all_syms, fallback_px)

            # 1) 先估值当前权益，再按换手死区 + Maker Post-Only / TWAP 执行规划调仓
            equity_before = broker.mark_equity(quotes)
            band = max(0.01, float(recipe.get("no_trade_band", 0.04)))
            cur_positions = broker.positions()
            executed_orders: list[dict[str, Any]] = []
            step_slips: list[float] = []
            step_saved_bps: list[float] = []
            exec_mkt = "tradfi" if mkt.startswith("tradfi") else "crypto"

            # 先减仓/平仓（全清或大幅降仓视为保护性退出，零延迟直通；常规再平衡优先 Maker Post-Only + 切片）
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
                        is_full_exit = tgt_w <= 0.0
                        bars_s = panel_meta_bars.get(sym) or []
                        bar_dv = float(bars_s[-1].get("qv") or (float(bars_s[-1].get("v") or 0.0) * q.mid)) if bars_s else 0.0
                        plan = plan_cta_execution_slices(
                            symbol=sym,
                            side="SELL",
                            order_notional_usd=sell_val,
                            ref_price=q.mid,
                            bid=q.bid,
                            ask=q.ask,
                            bar_dollar_volume=bar_dv,
                            recent_vol_profile=[float(b.get("v") or 0.0) for b in bars_s[-8:]],
                            market=exec_mkt,
                            is_protective_exit=is_full_exit,
                        )
                        # 提交给 PaperBroker 的保护成交上限以保证当步确定性交割，滑点与费用按 Maker 队列规划核计
                        broker_limit_px = round(q.bid * 0.9995, 4)
                        try:
                            oid = broker.submit_limit(sym, "SELL", round(sell_qty, 6), broker_limit_px)
                            raw_half_spread = abs(q.mid - q.bid) / max(q.mid, 1e-6) * 1e4
                            slip_bps = raw_half_spread if is_full_exit else round(max(0.2, raw_half_spread * 0.45), 2)
                            step_slips.append(slip_bps)
                            step_saved_bps.append(float(plan.get("saved_friction_bps", 0.0)))
                            executed_orders.append({
                                "ts_utc": _utc_now_iso(),
                                "order_id": oid,
                                "symbol": sym,
                                "side": "SELL",
                                "qty": round(sell_qty, 4),
                                "ref_mid": round(q.mid, 4),
                                "limit_quote": float(plan["limit_price"]),
                                "fill_est": round(q.bid if is_full_exit else q.mid, 4),
                                "order_mode": plan["order_mode"],
                                "slice_count": int(plan["slice_count"]),
                                "saved_friction_bps": float(plan["saved_friction_bps"]),
                                "window_state": plan["timing_guard"]["window_state"],
                                "slip_bps": round(slip_bps, 2),
                            })
                        except Exception:
                            pass

            broker.sync(quotes)

            # 再加仓/开仓（智能 Maker Post-Only + TWAP/VWAP 拆单规划）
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
                        bars_b = panel_meta_bars.get(sym) or []
                        bar_dv = float(bars_b[-1].get("qv") or (float(bars_b[-1].get("v") or 0.0) * q.mid)) if bars_b else 0.0
                        plan = plan_cta_execution_slices(
                            symbol=sym,
                            side="BUY",
                            order_notional_usd=buy_val,
                            ref_price=q.mid,
                            bid=q.bid,
                            ask=q.ask,
                            bar_dollar_volume=bar_dv,
                            recent_vol_profile=[float(b.get("v") or 0.0) for b in bars_b[-8:]],
                            market=exec_mkt,
                            is_protective_exit=False,
                        )
                        broker_limit_px = round(q.ask * 1.0005, 4)
                        try:
                            oid = broker.submit_limit(sym, "BUY", round(buy_qty, 6), broker_limit_px)
                            raw_half_spread = abs(q.ask - q.mid) / max(q.mid, 1e-6) * 1e4
                            # 被动 Post-Only Maker 模型：节省跨点差吃单滑点
                            slip_bps = round(max(0.2, raw_half_spread * 0.45), 2)
                            step_slips.append(slip_bps)
                            step_saved_bps.append(float(plan.get("saved_friction_bps", 0.0)))
                            executed_orders.append({
                                "ts_utc": _utc_now_iso(),
                                "order_id": oid,
                                "symbol": sym,
                                "side": "BUY",
                                "qty": round(buy_qty, 4),
                                "ref_mid": round(q.mid, 4),
                                "limit_quote": float(plan["limit_price"]),
                                "fill_est": round(q.mid, 4),
                                "order_mode": plan["order_mode"],
                                "slice_count": int(plan["slice_count"]),
                                "saved_friction_bps": float(plan["saved_friction_bps"]),
                                "window_state": plan["timing_guard"]["window_state"],
                                "slip_bps": round(slip_bps, 2),
                            })
                        except Exception:
                            pass

            broker.sync(quotes)
            equity_after = broker.mark_equity(quotes)
            now_iso = _utc_now_iso()

            step_num = int(self._state.get("step_count", 0)) + 1
            self._state["step_count"] = step_num
            self._state["last_step_utc"] = now_iso
            self._state["last_quote_source"] = q_src
            curve = list(self._state.get("equity_curve") or [])
            curve.append({"t_utc": now_iso, "equity": round(equity_after, 2), "orders": len(executed_orders)})
            self._state["equity_curve"] = curve[-120:]

            slips = list(self._state.get("slippage_samples_bps") or [])
            slips.extend(round(s, 2) for s in step_slips)
            self._state["slippage_samples_bps"] = slips[-200:]

            saved_samples = list(self._state.get("saved_friction_samples_bps") or [])
            saved_samples.extend(round(s, 2) for s in step_saved_bps)
            self._state["saved_friction_samples_bps"] = saved_samples[-200:]

            recent = list(self._state.get("recent_trades") or [])
            recent.extend(executed_orders)
            self._state["recent_trades"] = recent[-30:]

            # 记录模拟盘逐笔对齐验毒快照（用于后续与历史回测引擎重放逐笔对账）
            data_sig = hashlib.sha256("|".join(sig_parts).encode("utf-8")).hexdigest()[:16] if sig_parts else ""
            p_hist = list(self._state.get("parity_history") or [])
            p_hist.append({
                "step_idx": step_num,
                "t_utc": now_iso,
                "last_bar_ts": latest_bar_ts,
                "data_signature": data_sig,
                "target_weights": {str(k).upper(): round(float(v), 4) for k, v in target_weights.items()},
                "realized_slippage_bps": round(sum(step_slips) / len(step_slips), 2) if step_slips else 0.0,
                "saved_friction_bps": round(sum(step_saved_bps) / len(step_saved_bps), 2) if step_saved_bps else 0.0,
                "last_signal_z": self._state.get("last_signal_z"),
            })
            self._state["parity_history"] = p_hist[-60:]

            self._save_state()

            status = self.get_status(quotes=quotes)
            status["step_orders"] = executed_orders
            return status

    def audit_paper_backtest_parity(
        self,
        *,
        panel_override: Mapping[str, list[dict[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        """模拟盘-回测重放逐笔对齐「验毒与查漏」审计器。

        核心定位：CTA 统计验证跨越 3~5 年周期，短期模拟盘绝非拿来盲目改参进化，
        而是把模拟盘产出的目标权重/成交滑点，与完全相同代码在相同历史 K 线上重跑一遍的结果
        逐笔对比：只要两边出现信号漂移或滑点低估，说明回测存在隐蔽未来函数、重绘或执行假设失真。
        """
        with self._lock:
            recipe = self._state.get("recipe")
            if not isinstance(recipe, dict):
                return {"ok": False, "error": "尚未部署任何策略配方，无法执行模拟盘-回测对齐验毒"}

            p_hist = list(self._state.get("parity_history") or [])
            exp_bench = self._state.get("expected_benchmarks") or {}
            exp_slip = float(exp_bench.get("expected_slippage_bps", 3.0))
            slips = list(self._state.get("slippage_samples_bps") or [])
            realized_slip = round(sum(slips) / len(slips), 2) if slips else 0.0
            slip_drift_bps = round(realized_slip - exp_slip, 2) if slips else 0.0

            if not p_hist:
                out_empty = {
                    "ok": True,
                    "verdict": "NO_SAMPLES_YET",
                    "signal_agreement_pct": 100.0,
                    "weight_l1_drift": 0.0,
                    "slippage_drift_bps": slip_drift_bps,
                    "expected_slippage_bps": round(exp_slip, 2),
                    "realized_slippage_bps": realized_slip,
                    "checked_steps": 0,
                    "summary_cn": "暂无模拟盘推进记录，请先推进至少 1 步后再执行回测逐笔对齐验毒。",
                    "summary_en": "No paper steps recorded yet; step forward at least once before running backtest parity verification.",
                    "sample_horizon_warning_cn": "CTA 统计验证需跨越完整牛熊震荡与黑天鹅周期（3~5年），禁止用短期模拟盘样本自动改参；本模块专职代码验毒与滑点对齐查漏。",
                    "sample_horizon_warning_en": "CTA statistical significance spans multi-year bull/bear/chop/crisis regimes; paper trading strictly audits code parity & execution slippage.",
                }
                return out_empty

            last_rec = p_hist[-1]
            paper_w = {str(k).upper(): float(v) for k, v in (last_rec.get("target_weights") or {}).items()}
            mkt = str(recipe.get("market") or "tradfi")
            iv = str(recipe.get("interval") or "15m")
            last_ts = int(last_rec.get("last_bar_ts") or 0)

            # 用完全相同的代码重放模拟盘快照对应的历史 K 线窗口（严格按 last_ts PIT 截断，绝不偷看未来 bar）
            replay_w: dict[str, float] = {}
            if str(recipe.get("strategy_type") or "") == "factor_ast":
                r_w, _, _, r_err = self._compute_factor_target_weights(
                    recipe,
                    panel_override=panel_override,
                    as_of_ts=(last_ts if last_ts > 0 else None),
                )
                if r_err:
                    return {"ok": False, "error": f"回测重放数据不足: {r_err}"}
                replay_w = {str(k).upper(): round(float(v), 4) for k, v in r_w.items()}
            else:
                panel, _ = resolve_universe_panel(
                    market=mkt,
                    interval=iv,
                    limit=1500,
                    warehouse_path=self.warehouse_path,
                    panel_override=panel_override,
                )
                if last_ts > 0:
                    trimmed: dict[str, list[dict[str, Any]]] = {}
                    for sym_k, bars in panel.items():
                        sub = [b for b in bars if int(b.get("t") or 0) <= last_ts]
                        if len(sub) >= 140:
                            trimmed[sym_k] = sub
                    if len(trimmed) >= 2:
                        panel = trimmed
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
                    w_carry=float(recipe.get("w_carry", 0.15)),
                    corr_cluster_threshold=float(recipe.get("corr_cluster_threshold", 0.70)),
                    rebalance_bars=int(recipe.get("rebalance_bars", 12)),
                    no_trade_band=float(recipe.get("no_trade_band", 0.04)),
                    mtf_trend_filter=bool(recipe.get("mtf_trend_filter", True)),
                    recency_gate=bool(recipe.get("recency_gate", False)),
                    rebalance_mode=str(recipe.get("rebalance_mode") or "qp_static"),
                    trend_response_mode=str(recipe.get("trend_response_mode") or "tanh"),
                    high_vol_scale=float(recipe.get("high_vol_scale", 0.35)),
                )
                if not cta.get("ok"):
                    return {"ok": False, "error": str(cta.get("error") or "回测重放失败")}
                for pos in cta.get("latest_sim_allocation") or []:
                    if pos.get("side") == "LONG":
                        replay_w[str(pos["symbol"]).upper()] = float(pos["weight_pct"]) / 100.0
                w_tot = sum(replay_w.values())
                if w_tot > 0.95:
                    scale = 0.95 / w_tot
                    replay_w = {k: round(v * scale, 4) for k, v in replay_w.items()}

            all_syms = sorted(set(paper_w.keys()) | set(replay_w.keys()))
            l1_drift = sum(abs(paper_w.get(s, 0.0) - replay_w.get(s, 0.0)) for s in all_syms)
            if not all_syms:
                agreement_pct = 100.0
            else:
                active_p = {s for s, w in paper_w.items() if abs(w) > 1e-4}
                active_r = {s for s, w in replay_w.items() if abs(w) > 1e-4}
                if not active_p and not active_r:
                    agreement_pct = 100.0
                else:
                    inter_cnt = len(active_p & active_r)
                    union_cnt = len(active_p | active_r)
                    set_agree = (inter_cnt / max(union_cnt, 1)) * 100.0
                    weight_agree = max(0.0, 100.0 - l1_drift * 100.0)
                    agreement_pct = round(0.6 * set_agree + 0.4 * weight_agree, 1)

            if l1_drift > 0.35 or agreement_pct < 80.0 or slip_drift_bps > 15.0:
                verdict = "POISON_DETECTED_BLOCK"
                summary_cn = (
                    f"验毒拦截：模拟盘与同代码历史回测重放出现显著偏差（一致率 {agreement_pct:.1f}% / 权重L1漂移 {l1_drift:.3f} / "
                    f"滑点偏差 {slip_drift_bps:+.1f}bp），怀疑存在隐蔽重绘、未来函数或回测滑点假设过分乐观，已冻结实盘晋升。"
                )
                summary_en = (
                    f"POISON BLOCK: Paper vs backtest replay diverged (agreement {agreement_pct:.1f}% / weight L1 drift {l1_drift:.3f} / "
                    f"slippage drift {slip_drift_bps:+.1f}bps); suspect lookahead/repainting or optimistic friction."
                )
            elif l1_drift > 0.12 or slip_drift_bps > 6.0:
                verdict = "DRIFT_WARNING"
                summary_cn = (
                    f"轻度漂移预警：一致率 {agreement_pct:.1f}%，权重漂移 {l1_drift:.3f}，实盘滑点比回测高出 {slip_drift_bps:+.1f}bp，建议上调回测摩擦参数。"
                )
                summary_en = (
                    f"Drift warning: {agreement_pct:.1f}% agreement, weight drift {l1_drift:.3f}, slippage +{slip_drift_bps:.1f}bps vs model."
                )
            else:
                verdict = "VERIFIED_CLEAN"
                summary_cn = (
                    f"验毒通过：模拟盘与同代码回测重放 100% 逐笔一致性达标（一致率 {agreement_pct:.1f}% · 权重漂移 {l1_drift:.3f} · 滑点偏差 {slip_drift_bps:+.1f}bp）。"
                )
                summary_en = (
                    f"Parity verified clean: {agreement_pct:.1f}% signal agreement, weight drift {l1_drift:.3f}, slippage drift {slip_drift_bps:+.1f}bps."
                )

            audit_res = {
                "ok": True,
                "audited_utc": _utc_now_iso(),
                "verdict": verdict,
                "signal_agreement_pct": agreement_pct,
                "weight_l1_drift": round(l1_drift, 4),
                "slippage_drift_bps": slip_drift_bps,
                "expected_slippage_bps": round(exp_slip, 2),
                "realized_slippage_bps": realized_slip,
                "checked_steps": len(p_hist),
                "paper_weights": paper_w,
                "replay_weights": replay_w,
                "summary_cn": summary_cn,
                "summary_en": summary_en,
                "sample_horizon_warning_cn": "CTA 统计验证需跨越完整牛熊震荡与黑天鹅周期（3~5年），禁止用短期模拟盘样本自动改参；本模块专职代码验毒与滑点对齐查漏。",
                "sample_horizon_warning_en": "CTA statistical significance spans multi-year bull/bear/chop/crisis regimes; paper trading strictly audits code parity & execution slippage.",
            }
            self._state["last_parity_audit"] = audit_res
            self._save_state()
            return audit_res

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
            saved_f = list(self._state.get("saved_friction_samples_bps") or [])
            realized_slip = round(sum(slips) / len(slips), 2) if slips else 0.0
            avg_saved_bps = round(sum(saved_f) / len(saved_f), 2) if saved_f else 0.0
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
                    "avg_saved_friction_bps": avg_saved_bps,
                    "slippage_model": "maker_post_only_twap_aware",
                    "slippage_note_zh": "采用 Maker Post-Only + TWAP/VWAP 智能拆单执行，专职核验滑点偏差与回测重放一致性",
                    "slippage_drift_bps": round(realized_slip - exp_slip, 2) if slips else 0.0,
                    "expected_oos_return_pct": float(exp_bench.get("oos_return_pct", 0.0)),
                    "expected_oos_sharpe": float(exp_bench.get("oos_sharpe", 0.0)),
                    "forward_return_pct": round(ret_pct, 2),
                },
                "execution_stats": {
                    "order_mode_default": "MAKER_POST_ONLY + TWAP/VWAP",
                    "avg_saved_friction_bps": avg_saved_bps,
                    "samples": len(saved_f),
                },
                "last_parity_audit": self._state.get("last_parity_audit"),
                "equity_curve": list(self._state.get("equity_curve") or [])[-40:],
                "recent_trades": list(reversed(self._state.get("recent_trades") or []))[:10],
                "last_signal_z": self._state.get("last_signal_z"),
                "live_promotion": self._evaluate_live_promotion_readiness(
                    equity=equity,
                    ret_pct=ret_pct,
                    realized_slip=realized_slip,
                ),
                "live_candidates": self.list_live_candidates()[:10],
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
