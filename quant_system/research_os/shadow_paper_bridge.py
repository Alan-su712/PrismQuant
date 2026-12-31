"""PrismQuant Research OS — 隔离模拟盘前向影跑桥（Shadow Paper Track & Reality Gap 校准账本）。

安全红线（物理隔离）：
1. 使用独立 JSON 账本 `.runtime/quant_system/research_os/shadow_paper_ledger.json`（默认虚拟本金 $10,000）；
2. 绝不写入主模拟盘账本，绝不触碰任何真实券商/交易所实盘资金；
3. 同源复用纯数学 CTA 数学风险桥权重计算，使用实时盘口报价（美股优先嘉信 Schwab Quotes，回退仓内最新价）通过 PaperBroker 撮合，
   并持续统计「仿真预期滑点/收益 vs 前向纸盘实测滑点/收益」Reality Gap。
"""

from __future__ import annotations

import ast
import copy
import hashlib
import json
import math
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

import numpy as np

from quant_system.broker.base import Quote
from quant_system.broker.paper_broker import PaperBroker
from quant_system.io_utils import FileLock, atomic_write_json, safe_read_json
from quant_system.paths import RUNTIME
from quant_system.research_os.cta_engine import run_pure_math_cta_pipeline
from quant_system.research_os.cta_execution import plan_cta_execution_slices
from quant_system.research_os.data_warehouse import _INTERVAL_SEC, check_panel_timing, load_rich_bars_many
from quant_system.research_os.factor_lab import compile_and_eval_factor
from quant_system.research_os.orderflow_features import extract_microstructure_features
from quant_system.research_os.purged_validation import ledoit_wolf_sharpe_diff_test
from quant_system.research_os.service import (
    generate_deterministic_benchmark_candles,
    resolve_research_candles,
    resolve_universe_panel,
)
from quant_system.research_os.two_stage_sim import _build_signal_z
from quant_system.runtime_config import RuntimeConfigConflict, read_strict_settings_json


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _arena_domain(recipe: Mapping[str, Any]) -> tuple[str, str]:
    market = str(recipe.get("market") or "tradfi")
    return market.removesuffix("_50").removesuffix("_broad"), str(recipe.get("interval") or "15m")


def _cross_section_required(formula: str) -> bool:
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id.startswith("cs_")
               for n in ast.walk(ast.parse(formula, mode="eval")))


def _try_fetch_live_quotes(market: str, symbols: list[str], fallback_prices: Mapping[str, float]) -> tuple[dict[str, Quote], str]:
    """获取前向影跑实时盘口报价（美股优先本机嘉信 Schwab，失败透明回退仓内最新价）。"""
    now = datetime.now(timezone.utc)
    quotes: dict[str, Quote] = {}
    src = "warehouse_last_close"

    if market in {"tradfi", "tradfi_50"}:
        try:
            from quant_system.broker.schwab_client import SchwabClient

            sc = SchwabClient()
            live = sc.quotes(symbols[:25], require_realtime=True)
            now = datetime.now(timezone.utc)
            if live:
                for sym, q in live.items():
                    px = float(q.last or q.mid or 0.0)
                    if (px > 0 and math.isfinite(px) and q.symbol == sym.upper() and 0 < q.bid <= q.ask and math.isfinite(q.ask)
                            and q.timestamp.tzinfo is not None and 0 <= (now - q.timestamp).total_seconds() <= 15):
                        quotes[sym.upper()] = q
                if quotes and all(s.upper() in quotes for s in symbols):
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
        self.state_generation_path = self.base_dir / "shadow_state_generation.json"
        self.candidates_path = self.base_dir / "live_candidates.json"
        self.review_steps_path = self.base_dir / "shadow_review_steps.json"
        self.arena_state_path = self.base_dir / "shadow_arena_state.json"
        self._state_lock_path = self.base_dir / ".shadow_paper_state.lock"
        self._arena_lock_path = self.base_dir / ".shadow_arena_state.lock"
        self._candidates_lock_path = self.base_dir / ".live_candidates.lock"
        self.initial_capital = float(initial_capital)
        self._lock = threading.RLock()
        self._state: dict[str, Any] = self._load_state()
        self._arena_state: dict[str, Any] = self._load_arena_state()

    def _default_state(self) -> dict[str, Any]:
        return {
            "active": False,
            "deployment_id": "",
            "deployed_utc": "",
            "last_step_utc": "",
            "last_quote_source": "",
            "step_count": 0,
            "last_step_bar_ts": 0,
            "initial_capital": self.initial_capital,
            "peak_equity_usd": self.initial_capital,
            "max_drawdown_pct": 0.0,
            "recipe": None,
            "equity_curve": [],
            "slippage_samples_bps": [],
            "recent_trades": [],
            "last_step_errors": [],
            "parity_history": [],
            "deployment_start_step": 0,
            "activation_seq": 0,
            "approved_step": None,
            "rejected_step": None,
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
        self._saved_state_id = self._evidence_id(raw)
        self._state_generation = raw.get("state_generation", 0) if isinstance(raw, dict) else None
        if isinstance(raw, dict):
            for k in st:
                if k in raw:
                    st[k] = raw[k]
        return st

    def _check_expected(self, expected: Mapping[str, Any] | None) -> None:
        if expected is None:
            return
        if (not isinstance(expected, Mapping) or set(expected) != {"deployment_id", "state_generation"}
                or not isinstance(expected["deployment_id"], str) or not expected["deployment_id"].strip()
                or type(expected["state_generation"]) is not int or expected["state_generation"] < 0):
            raise ValueError("影跑部署条件无效")
        if (expected["deployment_id"] != self._state["deployment_id"]
                or expected["state_generation"] != self._state_generation or not self._state_is_current()):
            raise RuntimeConfigConflict("影跑部署或代次已变化，请刷新后重新确认")

    @contextmanager
    def _updating_state(self, expected: Mapping[str, Any] | None = None):
        # 在动账前核对版本，整拍串行，避免旧实例回写覆盖新部署或新审核。
        with self._lock, FileLock(self._state_lock_path):
            self._check_expected(expected)
            if expected is None and not self._state_is_current():
                raise RuntimeError("影跑状态已被其他实例更新，请重新加载")
            yield

    def _save_state(self, *, commit_guard: Callable[[], None] | None = None) -> None:
        generation = self._state_generation + 1
        payload = dict(self._state, state_generation=generation)
        state_id = self._evidence_id(payload)
        marker = {key: payload[key] for key in ("state_generation", "deployment_id", "step_count", "activation_seq")}
        # 先写独立代次。中途断电或只恢复一份文件时，旧状态只能查看，不能审批。
        try:
            previous = safe_read_json(self.state_generation_path, default=None) if commit_guard is not None else None
            try:
                atomic_write_json(self.state_generation_path, dict(marker, state_id=state_id), before_replace=commit_guard)
            except OSError:
                if self._state["active"]:
                    raise
            try:
                atomic_write_json(self.state_path, payload, before_replace=commit_guard)
            except RuntimeConfigConflict:
                # 整段持有状态文件锁。仅撤回本次已写入、但部署未提交的代次。
                if previous is None:
                    self.state_generation_path.unlink(missing_ok=True)
                else:
                    atomic_write_json(self.state_generation_path, previous)
                raise
        except Exception:
            # 不让未写入的启用、部署或裁决在当前进程继续生效。
            self._state = self._load_state()
            raise
        self._saved_state_id = state_id
        self._state_generation = generation

    def _state_is_current(self) -> bool:
        raw = safe_read_json(self.state_path, default=None) if self.state_path.exists() else {}
        if not isinstance(raw, dict) or self._saved_state_id != self._evidence_id(raw):
            return False
        if not self.state_generation_path.exists():
            # 首次建账和旧版仅在下一次正常写入时升级，不在读取时追认缺失的代次。
            return "state_generation" not in raw
        head = safe_read_json(self.state_generation_path, default=None)
        return (isinstance(head, dict)
                and all(type(head.get(k)) is int and type(raw.get(k)) is int and head[k] == raw[k]
                        for k in ("state_generation", "activation_seq", "step_count"))
                and self._state_generation > 0 and head.get("deployment_id") == raw.get("deployment_id")
                and head.get("state_id") == self._saved_state_id)

    def _broker(self) -> PaperBroker:
        return PaperBroker(
            ledger_path=self.ledger_path,
            initial_capital=self.initial_capital,
            max_gross_leverage=1.0,
            fee_bps=3.0,
            clock=lambda: datetime.now(timezone.utc),
        )

    def _archive_ledger(self) -> bool:
        if not self.ledger_path.is_file():
            return True
        folder = self.base_dir / "archive" / uuid.uuid4().hex
        try:
            folder.mkdir(parents=True)
            self.ledger_path.rename(folder / self.ledger_path.name)
        except OSError:
            return False
        return True

    def deploy_recipe(
        self, payload: Mapping[str, Any], *, commit_guard: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """将研究台/AI 调度台选出的纯数学 CTA 配方一键热部署至隔离模拟盘影跑（兼容扁平或嵌套 recipe 载荷与 crypto_broad）。"""
        with self._updating_state():
            if commit_guard is not None:
                commit_guard()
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
                "elite_factor_formulas": [dict(f) for f in src.get("elite_factor_formulas") or []],
                "elite_blend_weight": float(src.get("elite_blend_weight", 0.28)),
                "rebalance_mode": str(src.get("rebalance_mode") or "qp_static"),
                "trend_response_mode": str(src.get("trend_response_mode") or "tanh"),
                "high_vol_scale": max(0.1, min(1.0, float(src.get("high_vol_scale", 0.35)))),
                "allow_short": False,  # PaperBroker 为严格现货/多头无裸卖空隔离账本
            }
            reset_book = src.get("reset_ledger", False)
            if type(reset_book) is not bool:
                return {"ok": False, "error": "重置选项必须为布尔值"}
            if reset_book:
                if commit_guard is not None:
                    return {"ok": False, "error": "自动部署不能重置已有模拟账本"}
                if not self._archive_ledger():
                    return {"ok": False, "error": "原模拟账本归档失败，未切换配方"}
                self._state = self._default_state()

            self._state["active"] = True
            self._state["deployment_id"] = f"shadow-{uuid.uuid4().hex[:8]}"
            self._state.update(parity_history=[], last_parity_audit=None, deployment_start_step=self._state["step_count"])
            self._state["deployed_utc"] = _utc_now_iso()
            self._state["recipe"] = recipe
            self._state["expected_benchmarks"] = {
                "oos_return_pct": round(float(src.get("expected_oos_return_pct", 0.0)), 2),
                "oos_sharpe": round(float(src.get("expected_oos_sharpe", 0.0)), 2),
                "expected_slippage_bps": round(float(src.get("expected_slippage_bps", 3.0)), 2),
            }
            # 确保独立账本立即初始化
            self._broker()
            self._save_state(commit_guard=commit_guard)
            return self.get_status()

    def deploy_factor_strategy(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """将研究台「因子研究 / 快速回测」产出的自定义 AST 公式部署至隔离模拟盘前向影跑。"""
        with self._updating_state():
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
            reset_book = payload.get("reset_ledger", True)
            if type(reset_book) is not bool:
                return {"ok": False, "error": "重置选项必须为布尔值"}
            if reset_book:
                if not self._archive_ledger():
                    return {"ok": False, "error": "原模拟账本归档失败，未切换配方"}
                self._state = self._default_state()

            self._state["active"] = True
            self._state["deployment_id"] = f"shadow-fac-{uuid.uuid4().hex[:8]}"
            self._state.update(parity_history=[], last_parity_audit=None, deployment_start_step=self._state["step_count"])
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

    @staticmethod
    def _cta_weights(recipe, panel) -> dict[str, float]:
        """两条路径始终使用同一份计算和仓位上限。"""
        mkt, iv = recipe["market"], recipe["interval"]
        target_weights = {}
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
            elite_factor_formulas=recipe.get("elite_factor_formulas"),
            elite_blend_weight=float(recipe.get("elite_blend_weight", 0.28)),
            rebalance_mode=str(recipe.get("rebalance_mode") or "qp_static"),
            trend_response_mode=str(recipe.get("trend_response_mode") or "tanh"),
            high_vol_scale=float(recipe.get("high_vol_scale", 0.35)),
        )
        if not cta.get("ok"):
            raise ValueError(str(cta.get("error") or "影跑权重计算失败"))

        # 提取目标多头权重字典（归一化至 <= 0.95 保留 5% 现金缓冲）
        for pos in cta.get("latest_sim_allocation") or []:
            if pos.get("side") == "LONG":
                target_weights[str(pos["symbol"]).upper()] = float(pos["weight_pct"]) / 100.0
        w_tot = sum(target_weights.values())
        if w_tot > 0.95:
            scale = 0.95 / w_tot
            target_weights = {k: round(v * scale, 4) for k, v in target_weights.items()}
        return target_weights

    @staticmethod
    def _evidence_id(value: Any) -> str:
        raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _audit_id(self, state: Mapping[str, Any]) -> str:
        fields = [state.get(k) for k in (
            "active", "activation_seq",
            "deployment_id", "recipe", "step_count", "parity_history", "expected_benchmarks",
            "slippage_samples_bps", "last_step_bar_ts", "deployment_start_step",
            "max_drawdown_pct", "equity_curve", "peak_equity_usd", "initial_capital",
        )]
        return self._evidence_id([fields, safe_read_json(self.ledger_path, default=None)])

    def _compute_factor_target_weights(
        self,
        recipe: Mapping[str, Any],
        *,
        panel_override: Mapping[str, list[dict[str, Any]]] | None = None,
        as_of_ts: int | None = None,
        return_last_ts: bool = False,
        held_at_step: bool | None = None,
        captured_panel: dict | None = None,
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
        if captured_panel is not None:
            captured_panel[sym] = bars
        fields = extract_microstructure_features(bars)["fields"]
        sig_z = _build_signal_z(formula, fields, direction)
        if sig_z.size == 0 or not math.isfinite(float(sig_z[-1])):
            empty_res = ({}, {sym: float(bars[-1]["c"])}, 0.0, None)
            return (*empty_res, last_ts_bar) if return_last_ts else empty_res
        z_now = float(sig_z[-1])

        # 滞回信号（隔离纸盘采用多头现货口径，保留 10% 现金缓冲）
        if held_at_step is None:
            positions = self._broker().positions()
            held_at_step = sym in positions and positions[sym].quantity > 1e-6
        if z_now >= entry_z:
            tgt_w = 0.85
        elif held_at_step and z_now >= exit_z:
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
        state: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """反向衰减哨兵（Live Alpha Decay Monitor）：检测滑点失真/回撤/持续负收益，触发 DECAY_DEMOTE 冻结升实盘。"""
        src = state if state is not None else self._state
        step_count = int(src.get("step_count", 0))
        exp_bench = src.get("expected_benchmarks") if isinstance(src.get("expected_benchmarks"), Mapping) else {}
        exp_slip = max(1.0, float(src.get("expected_slippage_bps", exp_bench.get("expected_slippage_bps", 3.0))))
        has_slip = bool(src.get("slippage_samples_bps"))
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

    def _update_equity_drawdown(self, container: dict[str, Any], equity: float) -> tuple[float, float]:
        init_cap = max(1.0, float(container.get("initial_capital") or self.initial_capital))
        eq = float(equity)
        persisted_peak = float(container.get("peak_equity_usd") or 0.0)
        max_dd = max(0.0, float(container.get("max_drawdown_pct") or 0.0))
        # 按时间正序扫描历史曲线（严禁用当前/未来最新净值预置 peak 去回除历史低点）
        hist_peak = init_cap
        for pt in container.get("equity_curve") or []:
            if isinstance(pt, Mapping):
                pt_eq = float(pt.get("equity") or 0.0)
                if pt_eq > hist_peak:
                    hist_peak = pt_eq
                if hist_peak > 0.0:
                    pt_dd = max(0.0, (hist_peak - pt_eq) / hist_peak * 100.0)
                    if pt_dd > max_dd:
                        max_dd = pt_dd
        peak = max(init_cap, persisted_peak, hist_peak, eq)
        cur_dd = max(0.0, (peak - eq) / peak * 100.0) if peak > 0.0 else 0.0
        max_dd = max(max_dd, cur_dd)
        container["peak_equity_usd"] = round(peak, 6)
        container["max_drawdown_pct"] = round(max_dd, 4)
        return peak, max_dd

    def _compute_all_time_max_dd_pct(self, container: Mapping[str, Any], current_equity: float | None = None) -> float:
        init_cap = max(1.0, float(container.get("initial_capital") or self.initial_capital))
        persisted_peak = float(container.get("peak_equity_usd") or 0.0)
        max_dd = max(0.0, float(container.get("max_drawdown_pct") or 0.0))
        hist_peak = init_cap
        for pt in container.get("equity_curve") or []:
            if not isinstance(pt, Mapping):
                continue
            eq_v = float(pt.get("equity") or 0.0)
            if eq_v > hist_peak:
                hist_peak = eq_v
            if hist_peak > 0.0:
                dd = max(0.0, (hist_peak - eq_v) / hist_peak * 100.0)
                if dd > max_dd:
                    max_dd = dd
        peak = max(init_cap, persisted_peak, hist_peak)
        if current_equity is not None:
            eq_now = float(current_equity)
            if eq_now > peak:
                peak = eq_now
            if peak > 0.0:
                dd_now = max(0.0, (peak - eq_now) / peak * 100.0)
                if dd_now > max_dd:
                    max_dd = dd_now
        return round(max_dd, 4)

    def _evaluate_live_promotion_readiness(
        self,
        *,
        equity: float,
        ret_pct: float,
        realized_slip: float,
        slot: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """评估当前影跑策略是否满足代码验毒对齐、滑点一致性与硬回撤红线（禁止将短期影跑当作多周期策略进化证据）。"""
        src: Mapping[str, Any] = slot if slot is not None else self._state
        recipe = src.get("recipe")
        step_count = int(src.get("step_count", 0))
        max_dd_pct = self._compute_all_time_max_dd_pct(src, current_equity=equity)
        exp_bench = src.get("expected_benchmarks") if isinstance(src.get("expected_benchmarks"), Mapping) else {}
        exp_slip = float(src.get("expected_slippage_bps", exp_bench.get("expected_slippage_bps", 3.0)))
        slip_drift = max(0.0, realized_slip - exp_slip) if src.get("slippage_samples_bps") else 0.0
        last_parity = src.get("last_parity_audit") if isinstance(src.get("last_parity_audit"), dict) else None
        parity_verdict = str((last_parity or {}).get("verdict") or "UNAUDITED")
        alpha_decay = self.evaluate_live_alpha_decay(
            max_dd_pct=max_dd_pct,
            ret_pct=ret_pct,
            realized_slip=realized_slip,
            state=src,
        )

        min_steps = 5
        max_dd_limit = 8.0
        max_slip_drift = 15.0
        checks = {
            "has_recipe": isinstance(recipe, dict),
            "active": src.get("active") is True,
            "steps_ok": step_count >= min_steps,
            "fills_observed": any(r.get("orders", 0) > 0 for r in (src.get("parity_history") or [])),
            "drawdown_ok": max_dd_pct <= max_dd_limit,
            "slippage_ok": slip_drift <= max_slip_drift,
            "parity_clean": parity_verdict == "VERIFIED_CLEAN" and (last_parity or {}).get("weight_l1_drift") == 0,
            "timing_verified": (
                (last_parity or {}).get("timing_verified") is True
                and last_parity.get("checked_steps", 0) == len(src.get("parity_history") or []) >= min_steps
                and last_parity.get("evidence_id") == self._audit_id(src)
            ),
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

    def review_queue(self, verify_id: str = "") -> list[dict[str, Any]]:
        """只向展示副本补充可操作状态，原始凭证不参与任何改写。"""
        with self._lock:
            items = self.list_live_candidates()
            current = self._state_is_current()
            audit = self._state.get("last_parity_audit") or {}
            result = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                metrics = item.get("shadow_metrics") if isinstance(item.get("shadow_metrics"), dict) else {}
                steps = metrics.get("step_count")
                reason = "LEGACY" if item.get("status") == "pending_approval" else ""
                if item.get("status") == "pending_human_approval":
                    if item.get("preview_only") is True:
                        reason = "PREVIEW"
                    elif item.get("preview_only") is not False or not item.get("package_id") or not item.get("evidence_id"):
                        reason = "LEGACY"
                    elif metrics.get("gate_passed") is not True or type(steps) is not int or steps < 5:
                        reason = "GATE_NOT_PASSED"
                    elif (not current or steps != self._state.get("step_count")
                          or item.get("deployment_id") != self._state.get("deployment_id")
                          or item.get("recipe") != self._state.get("recipe")
                          or item.get("evidence_id") != audit.get("evidence_id")
                          or item["package_id"] != self._evidence_id({k: v for k, v in item.items() if k != "package_id"})
                          or self._evidence_reviewed(items)):
                        reason = "STALE_EVIDENCE"
                    elif verify_id and item.get("candidate_id") == verify_id:
                        if not self.get_status()["live_promotion"]["ready"]:
                            reason = "GATE_NOT_PASSED"
                        elif not self._approval_proof_current():
                            reason = "STALE_EVIDENCE"
                result.append(dict(item, review_block=reason))
            return result

    def _review_steps(self, items: list[dict[str, Any]]) -> dict[str, int]:
        """仅保留每个部署已裁决的最大步数，独立于预览滚动和暂停次数。"""
        steps = safe_read_json(self.review_steps_path, default=None) if self.review_steps_path.exists() else {}
        if not isinstance(steps, dict) or any(type(v) is not int or v < 5 for v in steps.values()):
            raise ValueError("影跑审批记录不完整，禁止重新审批")
        for item in items:
            if (not isinstance(item, dict) or item.get("preview_only") is not False
                    or item.get("status") not in ("approved", "rejected")):
                continue
            deployment = item.get("deployment_id")
            count = (item.get("shadow_metrics") or {}).get("step_count")
            if deployment and type(count) is int and count >= 5:
                steps[deployment] = max(steps.get(deployment, 0), count)
        return steps

    def _save_candidates(self, items: list[dict[str, Any]]) -> None:
        steps = self._review_steps(items)
        if steps:
            atomic_write_json(self.review_steps_path, steps)
        atomic_write_json(self.candidates_path, items[:30])

    def _evidence_reviewed(self, items: list[dict[str, Any]]) -> bool:
        """同时核对两份记录，避免只恢复其中一份就能重复审批。"""
        step = self._state["step_count"]
        if (step in (self._state.get("approved_step"), self._state.get("rejected_step"))
                or step <= self._review_steps(items).get(self._state["deployment_id"], -1)):
            return True
        evidence = (self._state.get("last_parity_audit") or {}).get("evidence_id")
        return bool(evidence) and any(
            isinstance(item, dict) and item.get("evidence_id") == evidence
            and item.get("preview_only") is False and item.get("status") in ("approved", "rejected")
            for item in items
        )

    def promote_to_live_candidate(
        self, *, note: str = "", force: bool = False, expected: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """将当前模拟盘前向影跑策略导出为带 SHA-256 指纹的「实盘待人工审批候选策略包」。"""
        with self._lock, FileLock(self._state_lock_path), FileLock(self._candidates_lock_path):
            self._check_expected(expected)
            if expected is None and not self._state_is_current():
                return {"ok": False, "code": "STALE_STATE", "error": "影跑状态已更新，请重新加载"}
            status = self.get_status()
            recipe = status.get("recipe")
            if not isinstance(recipe, dict):
                return {"ok": False, "error": "当前尚未在模拟盘前向影跑中部署策略，无法生成实盘候选包"}
            promo = status.get("live_promotion") or {}
            if type(force) is not bool:
                return {"ok": False, "error": "预览选项必须为布尔值"}
            items = self.list_live_candidates()
            if not force and self._evidence_reviewed(items):
                return {"ok": False, "code": "ALREADY_REVIEWED", "error": "当前影跑证据已审批"}
            if promo.get("ready") and not self._approval_proof_current():
                return {"ok": False, "code": "STALE_EVIDENCE", "error": "原始凭证无法复验，请重新审核"}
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
                "preview_only": force is True or not promo.get("ready"),
                "live_execution_enabled": False,
                "evidence_id": (self._state.get("last_parity_audit") or {}).get("evidence_id"),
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
            cand["package_id"] = self._evidence_id(cand)
            items.insert(0, cand)
            self._save_candidates(items)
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
        if new_status == "approved" and confirm_approval is not True:
            return {
                "ok": False,
                "code": "APPROVAL_CONFIRM_REQUIRED",
                "error": "批准实盘候选包必须显式传入 confirm_approval=True 二次确认，禁止无确认普通 POST 直接审批。",
            }
        with self._lock, FileLock(self._state_lock_path), FileLock(self._candidates_lock_path):
            items = self.list_live_candidates()
            target = None
            for it in items:
                if isinstance(it, dict) and str(it.get("candidate_id") or "") == cid:
                    if it.get("status") != "pending_human_approval":
                        return {"ok": False, "code": "ALREADY_REVIEWED", "error": "该候选已经完成审批"}
                    if new_status == "approved":
                        sm = it.get("shadow_metrics") if isinstance(it.get("shadow_metrics"), dict) else {}
                        gate_passed = sm.get("gate_passed") is True
                        steps = sm.get("step_count")
                        audit = self._state.get("last_parity_audit") or {}
                        if (not gate_passed or type(steps) is not int or steps < 5
                                or self._evidence_reviewed(items)
                                or not self._state_is_current()
                                or it.get("package_id") != self._evidence_id({k: v for k, v in it.items() if k != "package_id"})
                                or it.get("preview_only") is not False
                                or it.get("deployment_id") != self._state.get("deployment_id")
                                or it.get("recipe") != self._state.get("recipe")
                                or steps != self._state.get("step_count")
                                or it.get("evidence_id") != audit.get("evidence_id")
                                or not self.get_status()["live_promotion"]["ready"]
                                or not self._approval_proof_current()):
                            return {
                                "ok": False,
                                "code": "GATE_NOT_PASSED",
                                "error": (
                                    f"候选包 {cid} 尚未通过前向影跑门禁（gate_passed={gate_passed}, step_count={steps}/5），"
                                    "严禁强制批准（仅允许 reject）。"
                                ),
                            }
                        self._state["approved_step"] = steps
                        self._save_state()
                    elif it.get("preview_only") is False:
                        steps = (it.get("shadow_metrics") or {}).get("step_count")
                        if (not self._state_is_current() or it.get("deployment_id") != self._state["deployment_id"]
                                or type(steps) is not int or steps != self._state["step_count"] or steps < 5
                                or it.get("package_id") != self._evidence_id({k: v for k, v in it.items() if k != "package_id"})
                                or self._evidence_reviewed(items)):
                            return {"ok": False, "code": "STALE_EVIDENCE", "error": "影跑证据已变更或已经审批"}
                        self._state["rejected_step"] = steps
                        self._save_state()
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
            self._save_candidates(items)
            return {
                "ok": True,
                "candidate": target,
                "live_candidates": items[:10],
            }

    def toggle_active(self, enabled: bool, *, expected: Mapping[str, Any] | None = None) -> dict[str, Any]:
        with self._lock, FileLock(self._state_lock_path):
            self._check_expected(expected)
            if type(enabled) is not bool:
                return {"ok": False, "error": "影跑开关必须为布尔值"}
            if not enabled and expected is None:
                # 即使从旧窗口发起暂停，也只操作最新部署。
                self._state = self._load_state()
            stale = not self._state_is_current()
            if stale:
                if enabled:
                    return {"ok": False, "code": "STALE_STATE", "error": "影跑状态与代次不符，禁止启用"}
                head = safe_read_json(self.state_generation_path, default=None)
                if (not isinstance(head, dict) or type(self._state_generation) is not int
                        or any(type(head.get(k)) is not int for k in ("state_generation", "activation_seq"))
                        or any(head.get(k) != self._state[k] for k in ("deployment_id", "step_count"))):
                    return self.get_status()
                # 仅同一部署、同一步数允许显式暂停后重新核验，不回拨代次或启停序号。
                self._state_generation = max(self._state_generation, head["state_generation"])
                self._state["activation_seq"] = max(self._state["activation_seq"], head["activation_seq"])
            if enabled and not self._state.get("recipe"):
                return {"ok": False, "error": "尚未部署任何研究台配方，请先一键部署冠军配方"}
            if stale or enabled is not self._state["active"]:
                self._state["last_parity_audit"] = None
                self._state["activation_seq"] += 1
                self._state["active"] = enabled
            self._save_state()
            return self.get_status()

    def reset_ledger(self) -> dict[str, Any]:
        with self._updating_state():
            if not self._archive_ledger():
                return {"ok": False, "error": "原模拟账本归档失败，未重置"}
            recipe_keep = self._state.get("recipe")
            bench_keep = self._state.get("expected_benchmarks")
            self._state = self._default_state()
            if recipe_keep:
                self._state["recipe"] = recipe_keep
                self._state["deployment_id"] = f"shadow-{uuid.uuid4().hex[:8]}"
                self._state["expected_benchmarks"] = bench_keep
            self._broker()
            self._save_state()
            return self.get_status()

    def step_forward_paper(
        self,
        *,
        expected: Mapping[str, Any] | None = None,
        quotes_override: Mapping[str, Quote] | None = None,
        panel_override: Mapping[str, list[dict[str, Any]]] | None = None,
        commit_guard: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """推进一拍前向模拟盘影跑：重算目标权重 → 按实时盘口执行隔离 PaperBroker 调仓 → 更新 Reality Gap。"""
        with self._updating_state(expected):
            recipe = self._state.get("recipe")
            if not isinstance(recipe, dict):
                return {"ok": False, "error": "影跑尚未部署配方，请先部署冠军或自定义纯数学 CTA 配方"}
            if self._state["active"] is not True:
                return {"ok": False, "code": "INACTIVE", "error": "影跑已暂停"}
            history = self._state["parity_history"]
            if history and history[-1].get("ledger_id") != self._evidence_id(safe_read_json(self.ledger_path, default=None)):
                return {"ok": False, "code": "LEDGER_CHANGED", "error": "模拟账本与上一步不符，拒绝推进"}

            mkt = str(recipe.get("market") or "tradfi")
            iv = str(recipe.get("interval") or "15m")
            target_weights: dict[str, float] = {}
            fallback_px: dict[str, float] = {}
            panel_syms: list[str] = []

            panel_meta_bars: dict[str, list[dict[str, Any]]] = {}
            latest_bar_ts = 0
            decision_ts = int(datetime.now(timezone.utc).timestamp())
            held_at_step = False
            factor_step = str(recipe.get("strategy_type") or "") == "factor_ast"
            if factor_step:
                pos = self._broker().positions().get(recipe["symbol"])
                held_at_step = pos is not None and pos.quantity > 1e-6
                target_weights, fallback_px, last_z, err, latest_bar_ts = self._compute_factor_target_weights(
                    recipe,
                    panel_override=panel_override,
                    return_last_ts=True,
                    held_at_step=held_at_step,
                    captured_panel=panel_meta_bars,
                )
                if err:
                    return {"ok": False, "error": err}
                panel_syms = list(fallback_px.keys())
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
                try:
                    target_weights = self._cta_weights(recipe, panel)
                except ValueError as err:
                    return {"ok": False, "error": str(err)}
                fallback_px = {
                    sym.upper(): float(bars[-1]["c"])
                    for sym, bars in panel.items()
                    if bars and float(bars[-1].get("c") or 0.0) > 0
                }
                panel_syms = list(panel.keys())[:12]

            broker = self._broker()
            if latest_bar_ts <= 0:
                return {
                    "ok": False,
                    "code": "MISSING_BAR_TIMESTAMP",
                    "error": "当前 K 线缺少有效时间戳 (latest_bar_ts <= 0)，拒绝计步",
                    "step_count": int(self._state.get("step_count", 0)),
                }
            prev_bar_ts = int(self._state.get("last_step_bar_ts") or 0)
            if prev_bar_ts == 0:
                p_hist_prev = self._state.get("parity_history") or []
                if p_hist_prev and isinstance(p_hist_prev[-1], Mapping):
                    prev_bar_ts = int(p_hist_prev[-1].get("last_bar_ts") or 0)
            if prev_bar_ts > 0 and latest_bar_ts <= prev_bar_ts:
                return {
                    "ok": False,
                    "code": "DUPLICATE_BAR_TIMESTAMP",
                    "error": f"K 线时间戳未推进（latest_bar_ts={latest_bar_ts} <= last_step_bar_ts={prev_bar_ts}），拒绝重复计步",
                    "latest_bar_ts": latest_bar_ts,
                    "last_step_bar_ts": prev_bar_ts,
                    "step_count": int(self._state.get("step_count", 0)),
                }
            try:
                data_sig = self._evidence_id(panel_meta_bars)
                recipe_id = self._evidence_id(recipe)
                receipts_id = None
                if panel_override is None:
                    receipts_id = check_panel_timing(
                        panel_meta_bars, mkt, iv, db_path=self.warehouse_path,
                        as_of_ts=decision_ts, include_receipts=True,
                    )["receipts_id"]
                    if not receipts_id:
                        return {"ok": False, "code": "UNVERIFIED_PANEL", "error": "无法证明本次行情在决策时可得，拒绝动账"}
            except (TypeError, ValueError, OverflowError):
                return {"ok": False, "code": "INVALID_PANEL", "error": "影跑行情或配方无效，拒绝动账"}
            held_syms = set(broker.positions().keys())
            all_syms = sorted(held_syms | set(target_weights.keys()) | set(panel_syms))
            if quotes_override is not None:
                quotes = {k.upper(): v for k, v in quotes_override.items()}
                q_src = "caller_quotes"
            else:
                quotes, q_src = _try_fetch_live_quotes(mkt, all_syms, fallback_px)

            if commit_guard is not None:
                commit_guard()
            if factor_step:
                self._state["last_signal_z"] = last_z
            for stale_order in list(broker.open_orders()):
                broker.cancel(stale_order.order_id)

            # 1) 先估值当前权益，再按换手死区提交 PaperBroker 调仓，滑点严格按真实成交价相对下单前 mid 核计
            equity_before = broker.mark_equity(quotes)
            self._update_equity_drawdown(self._state, equity_before)
            band = max(0.01, float(recipe.get("no_trade_band", 0.04)))
            cur_positions = broker.positions()
            executed_orders: list[dict[str, Any]] = []
            step_slips: list[float] = []
            step_errors: list[dict[str, Any]] = []
            pending_meta: dict[str, dict[str, Any]] = {}
            exec_mkt = "tradfi" if mkt.startswith("tradfi") else "crypto"
            revoked = False

            def submit(symbol: str, side: str, qty: float, price: float) -> str | None:
                # 已成交的卖单必须完成对账，撤销后不再发出本轮后续委托。
                nonlocal revoked
                if revoked:
                    return None
                try:
                    if commit_guard is not None:
                        commit_guard()
                        return broker.submit_limit(symbol, side, qty, price, commit_guard=commit_guard)
                    return broker.submit_limit(symbol, side, qty, price)
                except RuntimeConfigConflict:
                    revoked = True
                    step_errors.append({"error": "影跑调度已撤销，取消后续委托"})
                    return None

            # 先减仓/平仓（全清或大幅降仓视为保护性退出）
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
                        raw_limit_s = q.bid * 0.9995
                        broker_limit_px = round(raw_limit_s, 8 if raw_limit_s < 1.0 else 4)
                        try:
                            oid = submit(sym, "SELL", round(sell_qty, 6), broker_limit_px)
                            if oid is None:
                                break
                            pending_meta[oid] = {
                                "symbol": sym,
                                "side": "SELL",
                                "req_qty": sell_qty,
                                "ref_mid": float(q.mid),
                                "limit_quote": float(plan["limit_price"]),
                                "order_mode": plan["order_mode"],
                                "slice_count": int(plan["slice_count"]),
                                "window_state": plan["timing_guard"]["window_state"],
                            }
                        except Exception as exc:
                            step_errors.append({
                                "symbol": sym,
                                "side": "SELL",
                                "qty": round(sell_qty, 6),
                                "limit_price": broker_limit_px,
                                "error": f"{type(exc).__name__}: {exc}",
                            })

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
                        raw_limit_b = q.ask * 1.0005
                        broker_limit_px = round(raw_limit_b, 8 if raw_limit_b < 1.0 else 4)
                        try:
                            oid = submit(sym, "BUY", round(buy_qty, 6), broker_limit_px)
                            if oid is None:
                                break
                            pending_meta[oid] = {
                                "symbol": sym,
                                "side": "BUY",
                                "req_qty": buy_qty,
                                "ref_mid": float(q.mid),
                                "limit_quote": float(plan["limit_price"]),
                                "order_mode": plan["order_mode"],
                                "slice_count": int(plan["slice_count"]),
                                "window_state": plan["timing_guard"]["window_state"],
                            }
                        except Exception as exc:
                            step_errors.append({
                                "symbol": sym,
                                "side": "BUY",
                                "qty": round(buy_qty, 6),
                                "limit_price": broker_limit_px,
                                "error": f"{type(exc).__name__}: {exc}",
                            })

            broker.sync(quotes)
            fills_by_oid = {
                str(f.get("order_id") or ""): f
                for f in broker.fills()
                if isinstance(f, Mapping) and f.get("order_id")
            }
            for oid, meta in pending_meta.items():
                fill_row = fills_by_oid.get(oid)
                if fill_row is None:
                    step_errors.append({
                        "order_id": oid,
                        "symbol": meta["symbol"],
                        "side": meta["side"],
                        "error": "订单提交后未在本拍 PaperBroker.sync 中成交",
                    })
                    continue
                fill_px = float(fill_row.get("price") or 0.0)
                ref_mid = float(meta["ref_mid"])
                if fill_px <= 0.0 or ref_mid <= 0.0:
                    step_errors.append({
                        "order_id": oid,
                        "symbol": meta["symbol"],
                        "side": meta["side"],
                        "error": f"成交价或参考中间价无效 (fill_price={fill_px}, ref_mid={ref_mid})",
                    })
                    continue
                slip_bps = abs(fill_px - ref_mid) / ref_mid * 1e4
                step_slips.append(slip_bps)
                executed_orders.append({
                    "ts_utc": _utc_now_iso(),
                    "order_id": oid,
                    "symbol": meta["symbol"],
                    "side": meta["side"],
                    "qty": round(float(fill_row.get("quantity") or meta["req_qty"]), 6),
                    "ref_mid": round(ref_mid, 8 if ref_mid < 1.0 else 4),
                    "limit_quote": meta["limit_quote"],
                    "fill_price": fill_px,
                    "order_mode": meta["order_mode"],
                    "slice_count": meta["slice_count"],
                    "window_state": meta["window_state"],
                    "slip_bps": round(slip_bps, 4),
                })

            equity_after = broker.mark_equity(quotes)
            now_iso = _utc_now_iso()

            step_num = int(self._state.get("step_count", 0)) + 1
            self._state["step_count"] = step_num
            self._state["last_step_bar_ts"] = latest_bar_ts
            self._state["last_step_utc"] = now_iso
            self._state["last_quote_source"] = q_src
            self._state["last_step_errors"] = step_errors[-20:]
            self._update_equity_drawdown(self._state, equity_after)
            curve = list(self._state.get("equity_curve") or [])
            curve.append({"t_utc": now_iso, "equity": round(equity_after, 2), "orders": len(executed_orders)})
            self._state["equity_curve"] = curve[-120:]

            slips = list(self._state.get("slippage_samples_bps") or [])
            slips.extend(round(s, 4) for s in step_slips)
            self._state["slippage_samples_bps"] = slips[-200:]

            recent = list(self._state.get("recent_trades") or [])
            recent.extend(executed_orders)
            self._state["recent_trades"] = recent[-30:]

            # 记录模拟盘逐笔对齐验毒快照（用于后续与历史回测引擎重放逐笔对账）
            p_hist = list(self._state.get("parity_history") or [])
            p_hist.append({
                "step_idx": step_num,
                "t_utc": now_iso,
                "last_bar_ts": latest_bar_ts,
                "decision_ts": decision_ts,
                "data_signature": data_sig,
                "window": {s: [rows[0]["t"], rows[-1]["t"], len(rows)] for s, rows in panel_meta_bars.items()},
                "held_at_step": held_at_step,
                "recipe_id": recipe_id,
                "receipts_id": receipts_id,
                "source_verified": bool(receipts_id) and q_src == "schwab_live_quotes" and not step_errors,
                "orders": len(executed_orders),
                "fill_ids": [order["order_id"] for order in executed_orders],
                "ledger_id": self._evidence_id(safe_read_json(self.ledger_path, default=None)),
                "target_weights": {str(k).upper(): round(float(v), 4) for k, v in target_weights.items()},
                "realized_slippage_bps": round(sum(step_slips) / len(step_slips), 4) if step_slips else 0.0,
                "last_signal_z": self._state.get("last_signal_z"),
            })
            self._state["parity_history"] = p_hist[-60:]
            self._state["last_parity_audit"] = None

            # 即使无成交，模拟账本同步也已更新日权益和修订号。撤回后只保留对账，不能作为审批证据。
            reconciled = self._state
            try:
                self._save_state(commit_guard=None if revoked else commit_guard)
            except RuntimeConfigConflict:
                # 保存失败会重载上一步。确认代次完整后，按本拍实际账本保存未获授权的记录。
                if not self._state_is_current():
                    raise
                revoked = True
                step_errors.append({"error": "影跑调度已撤销，仅保留本拍对账"})
                reconciled["last_step_errors"] = step_errors[-20:]
                reconciled["parity_history"][-1]["source_verified"] = False
                self._state = reconciled
                self._save_state()

            status = self.get_status(quotes=quotes)
            status["step_orders"] = executed_orders
            status["step_errors"] = step_errors
            if revoked:
                status["ok"] = False
                status["error"] = "影跑调度已撤销，仅保留已提交委托的对账结果"
            elif step_errors and not executed_orders:
                status["ok"] = False
                status["error"] = f"本拍存在 {len(step_errors)} 笔订单被拒或未成交: {step_errors[0]['error']}"
            return status

    def audit_paper_backtest_parity(
        self,
        *,
        expected: Mapping[str, Any] | None = None,
        panel_override: Mapping[str, list[dict[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        """模拟盘-回测重放逐笔对齐「验毒与查漏」审计器。

        核心定位：CTA 统计验证跨越 3~5 年周期，短期模拟盘绝非拿来盲目改参进化，
        而是把模拟盘产出的目标权重/成交滑点，与完全相同代码在相同历史 K 线上重跑一遍的结果
        逐笔对比：只要两边出现信号漂移或滑点低估，说明回测存在隐蔽未来函数、重绘或执行假设失真。
        """
        with self._updating_state(expected):
            self._state["last_parity_audit"] = None
            self._save_state()
            result = self._replay_audit(panel_override)
            if result.get("ok"):
                self._state["last_parity_audit"] = result
                self._save_state()
            return result

    def _approval_proof_current(self) -> bool:
        # 仅在导出和审批时重新读取历史凭证，避免状态轮询反复计算。
        try:
            audit = self._replay_audit(None)
        except Exception:
            return False
        return (audit.get("timing_verified") is True and audit.get("verdict") == "VERIFIED_CLEAN"
                and audit.get("evidence_id") == self._state["last_parity_audit"].get("evidence_id"))

    def _replay_audit(self, panel_override) -> dict[str, Any]:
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

        checked = 0
        mkt, iv = recipe["market"], recipe["interval"]
        factor = recipe.get("strategy_type") == "factor_ast"
        recipe_id = self._evidence_id(recipe)
        previous_ts = 0
        previous_decision = 0
        verified = panel_override is None
        l1_drift, agreement_pct = 0.0, 100.0
        paper_w, replay_w = {}, {}
        try:
            if not math.isfinite(exp_slip) or not all(math.isfinite(float(s)) for s in slips):
                raise ValueError("无效滑点")
            if len(p_hist) != min(60, self._state["step_count"] - self._state["deployment_start_step"]):
                raise ValueError("逐步记录缺失")
            ledger = safe_read_json(self.ledger_path, default=None)
            if not isinstance(ledger, dict) or self._evidence_id(ledger) != p_hist[-1].get("ledger_id"):
                raise ValueError("账本已变化，不能用新账本为旧步骤背书")
            fills = [f["order_id"] for f in ledger["fills"]]
            ids = [oid for rec in p_hist for oid in rec["fill_ids"]]
            if (len(fills) != len(set(fills)) or (ids and fills[-len(ids):] != ids)
                    or any(len(rec["fill_ids"]) != rec["orders"] for rec in p_hist)):
                raise ValueError("逐步成交凭证与账本不一致")
            for rec in p_hist:
                last_ts = rec["last_bar_ts"]
                decision = rec["decision_ts"]
                completed = datetime.fromisoformat(rec["t_utc"])
                if (type(decision) is not int or decision <= 0 or decision < previous_decision
                        or not completed.tzinfo or not decision <= completed.timestamp() <= datetime.now(timezone.utc).timestamp()):
                    raise ValueError("决策时点无效")
                previous_decision = decision
                if (type(last_ts) is not int or last_ts <= previous_ts or rec["recipe_id"] != recipe_id
                        or type(rec["held_at_step"]) is not bool or not rec["window"]
                        or rec["step_idx"] != self._state["step_count"]-len(p_hist)+checked+1):
                    raise ValueError("缺少有效的逐步时点或配方不符")
                previous_ts = last_ts
                windows = rec["window"]
                if (factor and set(windows) != {recipe["symbol"]}) or (not factor and len(windows) < 2):
                    raise ValueError("标的集合不符")
                source = panel_override
                if source is None:
                    source = load_rich_bars_many(
                        mkt, list(windows), iv, limit=400 if factor else 1500, db_path=self.warehouse_path,
                        as_of_ts=rec["decision_ts"],
                    )
                aligned = {}
                for symbol, (first, last, count) in windows.items():
                    if last > last_ts or first <= 0 or count < (40 if factor else 140):
                        raise ValueError("回放窗口不足")
                    series = [b for b in source[symbol] if first <= b["t"] <= last]
                    if (len(series) != count or series[0]["t"] != first or series[-1]["t"] != last
                            or any(a["t"] >= b["t"] for a, b in zip(series, series[1:]))):
                        raise ValueError("回放窗口不完整")
                    aligned[symbol] = series
                if (max(r[-1]["t"] for r in aligned.values()) != last_ts
                        or self._evidence_id(aligned) != rec["data_signature"]):
                    raise ValueError("逐步行情版本不一致")
                if verified and rec.get("source_verified") is True:
                    proof = check_panel_timing(aligned, mkt, iv, db_path=self.warehouse_path,
                                               as_of_ts=decision, include_receipts=True)
                    if not proof["verified"] or proof["receipts_id"] != rec.get("receipts_id"):
                        raise ValueError("首次可得版本不一致")
                else:
                    verified = False
                if factor:
                    recalculated, _, _, error = self._compute_factor_target_weights(
                        recipe, panel_override=aligned, held_at_step=rec["held_at_step"],
                    )
                    if error:
                        raise ValueError("单因子回放失败")
                else:
                    recalculated = self._cta_weights(recipe, aligned)
                saved = rec["target_weights"]
                current = {k: round(v, 4) for k, v in recalculated.items()}
                if not isinstance(saved, dict) or not all(math.isfinite(v) for v in (*saved.values(), *current.values())):
                    raise ValueError("无效的历史权重")
                drift = sum(abs(saved.get(s, 0.0)-current.get(s, 0.0)) for s in saved.keys() | current.keys())
                active_p = {s for s, w in saved.items() if abs(w)>1e-4}
                active_r = {s for s, w in current.items() if abs(w)>1e-4}
                union = active_p | active_r
                overlap = len(active_p & active_r) / len(union) if union else 1.0
                pct = round(60 * overlap + 40 * max(0.0, 1.0-drift), 1)
                if drift >= l1_drift:
                    paper_w, replay_w = saved, current
                l1_drift = max(l1_drift, drift)
                agreement_pct = min(agreement_pct, pct)
                checked += 1
            if previous_ts != self._state["last_step_bar_ts"]:
                raise ValueError("末步与状态不一致")
        except (KeyError, TypeError, ValueError, IndexError, OverflowError, AttributeError):
            return {"ok": False, "verdict": "UNVERIFIED", "checked_steps": checked,
                    "timing_verified": False, "error": "缺少完整、同版本且可按当时复现的逐步记录，禁止晋级"}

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
            verdict = "VERIFIED_CLEAN" if verified and l1_drift == 0 else "DIAGNOSTIC_ONLY"
            summary_cn = (
                f"已逐步复核 {checked} 步，最低一致率 {agreement_pct:.1f}%，最大权重漂移 {l1_drift:.3f}，"
                f"滑点偏差 {slip_drift_bps:+.1f}bp。"
                + ("" if verdict == "VERIFIED_CLEAN" else "缺少当时可得的凭证或存在权重偏差，只供诊断。")
            )
            summary_en = summary_cn if verdict == "DIAGNOSTIC_ONLY" else (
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
            "checked_steps": checked,
            "timing_verified": verified,
            "evidence_id": self._audit_id(self._state),
            "paper_weights": paper_w,
            "replay_weights": replay_w,
            "summary_cn": summary_cn,
            "summary_en": summary_en,
            "sample_horizon_warning_cn": "CTA 统计验证需跨越完整牛熊震荡与黑天鹅周期（3~5年），禁止用短期模拟盘样本自动改参；本模块专职代码验毒与滑点对齐查漏。",
            "sample_horizon_warning_en": "CTA statistical significance spans multi-year bull/bear/chop/crisis regimes; paper trading strictly audits code parity & execution slippage.",
        }
        return audit_res

    def get_status(self, *, quotes: Mapping[str, Quote] | None = None) -> dict[str, Any]:
        with self._lock:
            current = self._state_is_current()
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

            promotion = self._evaluate_live_promotion_readiness(equity=equity, ret_pct=ret_pct, realized_slip=realized_slip)
            if not current:
                promotion["ready"] = False
                promotion["checks"]["state_current"] = False
            return {
                "ok": True,
                "active": current and bool(self._state.get("active")),
                "state_current": current,
                "state_generation": self._state_generation,
                "deployment_id": self._state.get("deployment_id", ""),
                "deployed_utc": self._state.get("deployed_utc", ""),
                "last_step_utc": self._state.get("last_step_utc", ""),
                "last_step_bar_ts": int(self._state.get("last_step_bar_ts") or 0),
                "last_quote_source": self._state.get("last_quote_source", ""),
                "step_count": int(self._state.get("step_count", 0)),
                "recipe": self._state.get("recipe"),
                "equity_usd": round(equity, 2),
                "peak_equity_usd": round(max(init_cap, float(self._state.get("peak_equity_usd") or 0.0), equity), 2),
                "max_drawdown_pct": self._compute_all_time_max_dd_pct(self._state, current_equity=equity),
                "cash_usd": round(broker.cash(), 2),
                "fees_paid_usd": round(broker.fees_paid(), 2),
                "forward_return_pct": round(ret_pct, 2),
                "fill_count": len(broker.fills()),
                "positions": pos_list,
                "reality_gap": {
                    "expected_slippage_bps": round(exp_slip, 2),
                    "realized_slippage_bps": realized_slip,
                    "slippage_model": "paper_broker_actual_fill",
                    "slippage_note_zh": "按 PaperBroker 实际成交价相对下单前盘口中间价计算真实滑点",
                    "slippage_drift_bps": round(realized_slip - exp_slip, 2) if slips else 0.0,
                    "expected_oos_return_pct": float(exp_bench.get("oos_return_pct", 0.0)),
                    "expected_oos_sharpe": float(exp_bench.get("oos_sharpe", 0.0)),
                    "forward_return_pct": round(ret_pct, 2),
                },
                "execution_stats": {
                    "order_mode_default": "PAPER_BROKER_ACTUAL_FILL",
                    "samples": len(slips),
                },
                "last_step_errors": list(self._state.get("last_step_errors") or []),
                "last_parity_audit": self._state.get("last_parity_audit"),
                "equity_curve": list(self._state.get("equity_curve") or [])[-40:],
                "recent_trades": list(reversed(self._state.get("recent_trades") or []))[:10],
                "last_signal_z": self._state.get("last_signal_z"),
                "live_promotion": promotion,
                "live_candidates": self.list_live_candidates()[:10],
            }

    # ------------------------------------------------------------------
    # 多槽位隔离前向竞技场（Shadow Arena: slot_1..slot_3 + benchmark）
    # ------------------------------------------------------------------
    def _default_arena_slot(
        self,
        *,
        slot_id: str,
        fingerprint: str,
        recipe: dict[str, Any],
        enrolled_at_utc: str,
        expected_slippage_bps: float = 3.0,
    ) -> dict[str, Any]:
        return {
            "slot_id": slot_id,
            "fingerprint": fingerprint,
            "enrolled_at_utc": enrolled_at_utc,
            "last_step_utc": "",
            "recipe": recipe,
            "initial_capital": self.initial_capital,
            "cash": self.initial_capital,
            "last_equity": self.initial_capital,
            "peak_equity_usd": self.initial_capital,
            "max_drawdown_pct": 0.0,
            "positions": {},
            "fees_paid_usd": 0.0,
            "fill_count": 0,
            "step_count": 0,
            "last_step_bar_ts": 0,
            "expected_slippage_bps": round(float(expected_slippage_bps), 2),
            "step_returns": [],
            "step_records": [],
            "equity_curve": [],
            "slippage_samples_bps": [],
            "recent_trades": [],
            "last_target_weights": {},
            "last_signal_z": None,
        }

    def _default_arena_state(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "max_slots": 3,
            "global_step_id": 0,
            "last_step_bar_ts": 0,
            "last_quotes_snapshot": {},
            "last_step_utc": "",
            "last_quote_source": "",
            "slots": {},
            "benchmark": None,
            "evicted_history": [],
        }

    def _load_arena_state(self) -> dict[str, Any]:
        # 竞技场损坏只阻断竞技场，不得重建空账或连带清空主模拟盘。
        self._arena_version = None
        try:
            raw = read_strict_settings_json(self.arena_state_path)
        except FileNotFoundError:
            return self._default_arena_state()
        except (OSError, ValueError):
            raw = None
        if not self._valid_arena(raw):
            self._arena_version = "invalid"
            return self._default_arena_state()
        self._arena_version = self._evidence_id(raw)
        return {**self._default_arena_state(), **raw}

    @staticmethod
    def _valid_arena(raw: Any) -> bool:
        from quant_system.engine.paper_validation import evidence_time

        if (not isinstance(raw, dict) or type(raw.get("schema_version")) is not int or raw["schema_version"] != 1
                or type(raw.get("global_step_id")) is not int or raw["global_step_id"] < 0
                or not isinstance(raw.get("last_quotes_snapshot", {}), dict)
                or not isinstance(raw.get("slots"), dict) or not isinstance(raw.get("evicted_history", []), list)):
            return False
        for snap in raw.get("last_quotes_snapshot", {}).values():
            if (not isinstance(snap, list) or len(snap) not in (3, 4) or
                    any(type(x) not in (int, float) or not 0 < x < math.inf for x in snap[:3]) or snap[0] > snap[1]):
                return False
            if len(snap) == 4:
                try:
                    evidence_time(snap[3])
                except (TypeError, ValueError):
                    return False
        steps = raw["global_step_id"]
        slots = raw["slots"]
        if not slots or not slots.keys() <= {"slot_1", "slot_2", "slot_3"}:
            return False
        for sid, slot in [*slots.items(), ("benchmark", raw.get("benchmark"))]:
            if (not isinstance(slot, dict) or slot.get("slot_id") != sid or not isinstance(slot.get("recipe"), dict)
                    or not isinstance(slot.get("positions"), dict)
                    or type(slot.get("step_count")) is not int or not 0 <= slot["step_count"] <= steps
                    or sid == "benchmark" and slot["step_count"] != steps):
                return False
            for key in ("cash", "initial_capital", "last_equity"):
                if type(slot.get(key)) not in (float, int) or not math.isfinite(slot[key]):
                    return False
            records = slot.get("step_records")
            if not isinstance(records, list) or len(records) != min(500, slot["step_count"]):
                return False
            for index, rec in enumerate(records, steps - len(records) + 1):
                if (not isinstance(rec, dict) or type(rec.get("step_id")) is not int or rec["step_id"] != index
                        or type(rec.get("return")) not in (int, float) or not math.isfinite(rec["return"])):
                    return False
            for position in slot["positions"].values():
                if not isinstance(position, dict) or any(
                    type(position.get(k)) not in (int, float) or not 0 < position[k] < math.inf for k in ("quantity", "avg_price")
                ):
                    return False
        return True

    def _arena_current(self) -> bool:
        try:
            raw = read_strict_settings_json(self.arena_state_path)
        except FileNotFoundError:
            return self._arena_version is None
        except (OSError, ValueError):
            return False
        return self._arena_version == self._evidence_id(raw)

    def _save_arena_state(self, state: dict, *, commit_guard: Callable[[], None] | None = None) -> bool:
        # 取行情时不占用跨进程文件锁。整拍成功后核对旧版本，再一起发布基准与挑战者。
        with FileLock(self._arena_lock_path):
            if not self._arena_current() or not self._valid_arena(state):
                return False
            version = self._evidence_id(state)
            atomic_write_json(self.arena_state_path, state, before_replace=commit_guard)
            self._arena_version = version
            self._arena_state = state
            return True

    def _normalize_arena_recipe(self, recipe_payload: Mapping[str, Any]) -> tuple[dict[str, Any], str, float]:
        nested = recipe_payload.get("recipe") if isinstance(recipe_payload.get("recipe"), Mapping) else {}
        src: dict[str, Any] = {
            **dict(nested),
            **{k: v for k, v in recipe_payload.items() if k != "recipe"},
        }
        raw_mkt = str(src.get("market") or "tradfi").strip().lower()
        mkt = raw_mkt if raw_mkt in {"tradfi", "tradfi_50", "crypto", "crypto_broad"} else "tradfi"
        iv = str(src.get("interval") or "15m").strip().lower()
        formula = str(src.get("formula") or "").strip()
        raw_tw = src.get("target_weights")
        clean_tw: dict[str, float] = {}
        if isinstance(raw_tw, Mapping):
            for k, v in raw_tw.items():
                sym = str(k or "").strip().upper()
                try:
                    w = float(v)
                except (TypeError, ValueError):
                    continue
                if sym and math.isfinite(w) and w > 0.0:
                    clean_tw[sym] = round(w, 6)

        if formula or str(src.get("strategy_type") or "") == "factor_ast":
            sym = "".join(
                ch for ch in str(src.get("symbol") or "").strip().upper() if ch.isalnum() or ch in {"_", "-", "."}
            )
            if not sym:
                sym = "BTCUSDT" if mkt.startswith("crypto") else "SPY"
            recipe: dict[str, Any] = {
                "id": str(src.get("recipe_id") or src.get("id") or f"factor_{sym.lower()}"),
                "strategy_type": "factor_ast",
                "label_cn": str(src.get("label_cn") or f"竞技场因子 · {sym} ({iv})")[:80],
                "label_en": str(src.get("label_en") or f"Arena Factor · {sym} ({iv})")[:80],
                "market": mkt,
                "symbol": sym,
                "interval": iv,
                "formula": formula,
                "signal_direction": -1 if int(src.get("signal_direction", 1)) < 0 else 1,
                "entry_z": round(max(0.1, min(4.0, float(src.get("entry_z", 0.75)))), 3),
                "exit_z": round(max(-2.0, min(4.0, float(src.get("exit_z", 0.15)))), 3),
                "no_trade_band": round(max(0.0, min(0.20, float(src.get("no_trade_band", 0.03)))), 4),
                "allow_short": False,
            }
            if clean_tw:
                recipe["target_weights"] = clean_tw
            fp_basis = {
                "strategy_type": "factor_ast",
                "market": mkt,
                "symbol": sym,
                "interval": iv,
                "formula": formula,
                "signal_direction": recipe["signal_direction"],
                "entry_z": recipe["entry_z"],
                "exit_z": recipe["exit_z"],
                "target_weights": clean_tw,
            }
        else:
            recipe = {
                "id": str(src.get("recipe_id") or src.get("id") or "arena_math_cta"),
                "strategy_type": "static_weights" if clean_tw else "pure_math_cta",
                "label_cn": str(src.get("label_cn") or src.get("id") or "竞技场挑战者 CTA")[:80],
                "label_en": str(src.get("label_en") or src.get("label_cn") or src.get("id") or "Arena Challenger CTA")[:80],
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
                "no_trade_band": round(max(0.0, min(0.20, float(src.get("no_trade_band", 0.04)))), 4),
                "mtf_trend_filter": bool(src.get("mtf_trend_filter", True)),
                "recency_gate": bool(src.get("recency_gate", False)),
                "elite_factor_formulas": [dict(f) for f in src.get("elite_factor_formulas") or []],
                "elite_blend_weight": float(src.get("elite_blend_weight", 0.28)),
                "rebalance_mode": str(src.get("rebalance_mode") or "qp_static"),
                "trend_response_mode": str(src.get("trend_response_mode") or "tanh"),
                "high_vol_scale": max(0.1, min(1.0, float(src.get("high_vol_scale", 0.35)))),
                "allow_short": False,
            }
            if clean_tw:
                recipe["target_weights"] = clean_tw
            fp_basis = {
                "strategy_type": recipe["strategy_type"],
                "id": recipe["id"],
                "market": mkt,
                "interval": iv,
                "w_csmom": recipe["w_csmom"],
                "w_tsmom": recipe["w_tsmom"],
                "w_orderflow": recipe["w_orderflow"],
                "w_oi_fr": recipe["w_oi_fr"],
                "w_carry": recipe["w_carry"],
                "top_k": recipe["top_k"],
                "rebalance_bars": recipe["rebalance_bars"],
                "no_trade_band": recipe["no_trade_band"],
                "mtf_trend_filter": recipe["mtf_trend_filter"],
                "recency_gate": recipe["recency_gate"],
                "elite_factor_formulas": recipe["elite_factor_formulas"],
                "elite_blend_weight": recipe["elite_blend_weight"],
                "rebalance_mode": recipe["rebalance_mode"],
                "trend_response_mode": recipe["trend_response_mode"],
                "high_vol_scale": recipe["high_vol_scale"],
                "target_weights": clean_tw,
            }

        explicit_fp = str(src.get("fingerprint") or "").strip()
        if explicit_fp:
            fingerprint = explicit_fp[:120]
        else:
            canonical = json.dumps(fp_basis, sort_keys=True, ensure_ascii=False)
            fingerprint = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

        exp_slip = max(0.0, float(src.get("expected_slippage_bps", 3.0)))
        return recipe, fingerprint, exp_slip

    def _slot_strength_key(self, slot: Mapping[str, Any]) -> tuple[float, float, int, str]:
        """计算槽位综合强度排序键（升序排第一者为最弱槽）。"""
        init_cap = max(1.0, float(slot.get("initial_capital") or self.initial_capital))
        eq = float(slot.get("last_equity") or init_cap)
        ret_pct = (eq / init_cap - 1.0) * 100.0
        rets = [float(x) for x in (slot.get("step_returns") or []) if math.isfinite(float(x))]
        step_cnt = int(slot.get("step_count") or 0)
        if len(rets) >= 2:
            arr = np.asarray(rets, dtype=np.float64)
            sd = float(np.std(arr, ddof=1))
            primary_score = (float(np.mean(arr)) / sd) if sd > 1e-12 else ret_pct
        else:
            primary_score = ret_pct
        return (primary_score, ret_pct, step_cnt, str(slot.get("enrolled_at_utc") or ""))

    def _arena_coerce_quote(self, sym: str, val: Any, now: datetime) -> Quote | None:
        from quant_system.engine.paper_validation import evidence_time

        u = str(sym or "").strip().upper()
        if not u:
            return None
        if isinstance(val, Quote):
            return val
        if isinstance(val, Mapping):
            if str(val.get("symbol", u)).strip().upper() != u:
                return None
            stamp = val.get("timestamp")
            if isinstance(stamp, str):
                stamp = evidence_time(stamp)
            if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
                return None
            prices = [val[k] for k in ("last", "price", "mid", "bid", "ask") if k in val]
            if any(type(x) not in (float, int) or not 0 < x < math.inf for x in prices):
                return None
            if "last" in val and "price" in val and val["last"] != val["price"]:
                return None
            last_px = float(val.get("last") or val.get("price") or val.get("mid") or 0.0)
            bid = float(val.get("bid") or 0.0)
            ask = float(val.get("ask") or 0.0)
            spread_bps = val.get("spread_bps", 0.0)
            if type(spread_bps) not in (float, int) or not 0 <= spread_bps < math.inf:
                return None
            if last_px <= 0.0 and bid > 0.0 and ask > 0.0:
                last_px = 0.5 * (bid + ask)
            if last_px <= 0.0:
                return None
            half_ratio = (max(0.0, spread_bps) / 20_000.0) if spread_bps > 0.0 else 0.00015
            if bid <= 0.0:
                bid = round(last_px * (1.0 - half_ratio), 6)
            if ask <= 0.0:
                ask = round(last_px * (1.0 + half_ratio), 6)
            return Quote(symbol=u, bid=bid, ask=ask, last=last_px, timestamp=stamp)
        if type(val) not in (float, int) or not 0 < val < math.inf:
            return None
        px = float(val)
        return Quote(
            symbol=u,
            bid=round(px * 0.99985, 6),
            ask=round(px * 1.00015, 6),
            last=px,
            timestamp=now,
        )

    def _compute_arena_slot_target_weights(
        self,
        slot: Mapping[str, Any],
        *,
        panel_override: Mapping[str, Any] | None,
        panel_cache: dict[tuple[str, str, str], dict[str, list[dict[str, Any]]]],
        decision_ts: int,
    ) -> tuple[dict[str, float], dict[str, float], float | None]:
        """计算单个竞技场槽位的目标多头权重，完全隔离不读取主模拟盘或单槽 PaperBroker。"""
        recipe = slot.get("recipe") if isinstance(slot.get("recipe"), Mapping) else {}
        explicit_tw = recipe.get("target_weights")
        if isinstance(explicit_tw, Mapping) and explicit_tw:
            weights: dict[str, float] = {}
            for k, v in explicit_tw.items():
                sym = str(k or "").strip().upper()
                try:
                    w = float(v)
                except (TypeError, ValueError):
                    continue
                if sym and math.isfinite(w) and w > 0.0:
                    weights[sym] = w
            w_sum = sum(weights.values())
            if w_sum > 1.0:
                weights = {k: round(v / w_sum, 6) for k, v in weights.items()}
            return weights, {}, None

        mkt = str(recipe.get("market") or "tradfi")
        iv = str(recipe.get("interval") or "15m")
        strat_type = str(recipe.get("strategy_type") or "pure_math_cta")

        if strat_type == "factor_ast":
            sym = str(recipe.get("symbol") or ("BTCUSDT" if mkt.startswith("crypto") else "SPY")).upper()
            formula = str(recipe.get("formula") or "").strip()
            direction = -1 if int(recipe.get("signal_direction", 1)) < 0 else 1
            entry_z = float(recipe.get("entry_z", 0.75))
            exit_z = float(recipe.get("exit_z", 0.15))

            key = (mkt, iv, sym)
            if key not in panel_cache:
                panel_cache[key] = (
                    {sym: list(panel_override.get(sym) or [])} if panel_override is not None
                    else load_rich_bars_many(mkt, [sym], iv, limit=400, as_of_ts=decision_ts, db_path=self.warehouse_path)
                )
            bars = panel_cache[key].get(sym)
            if not bars or len(bars) < 40 or not formula or _cross_section_required(formula):
                raise ValueError("缺少单标的因子的可用历史或公式依赖截面")

            fields = extract_microstructure_features(bars)["fields"]
            sig_z = _build_signal_z(formula, fields, direction)
            fallback_px = {sym: float(bars[-1]["c"])}
            if sig_z.size == 0 or not math.isfinite(float(sig_z[-1])):
                return {}, fallback_px, 0.0
            z_now = float(sig_z[-1])
            slot_pos = slot.get("positions") if isinstance(slot.get("positions"), Mapping) else {}
            pos_row = slot_pos.get(sym) if isinstance(slot_pos.get(sym), Mapping) else {}
            currently_held = float(pos_row.get("quantity") or 0.0) > 1e-6
            if z_now >= entry_z or (currently_held and z_now >= exit_z):
                return {sym: 0.85}, fallback_px, round(z_now, 3)
            return {}, fallback_px, round(z_now, 3)

        cache_key = (mkt, iv, "")
        if cache_key not in panel_cache:
            panel, meta = resolve_universe_panel(
                market=mkt,
                interval=iv,
                limit=1500,
                warehouse_path=self.warehouse_path,
                panel_override=panel_override,
                allow_synthetic_fallback=False,
            )
            if not panel or meta.get("is_synthetic_fallback"):
                raise ValueError("缺少真实行情面板")
            panel_cache[cache_key] = panel
        panel = panel_cache[cache_key]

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
            elite_factor_formulas=recipe.get("elite_factor_formulas"),
            elite_blend_weight=float(recipe.get("elite_blend_weight", 0.28)),
            rebalance_mode=str(recipe.get("rebalance_mode") or "qp_static"),
            trend_response_mode=str(recipe.get("trend_response_mode") or "tanh"),
            high_vol_scale=float(recipe.get("high_vol_scale", 0.35)),
        )
        fallback_px = {
            sym.upper(): float(bars[-1]["c"])
            for sym, bars in panel.items()
            if bars and float(bars[-1].get("c") or 0.0) > 0.0
        }
        if not cta.get("ok"):
            raise ValueError("信号计算失败")

        target_weights: dict[str, float] = {}
        for pos in cta.get("latest_sim_allocation") or []:
            if pos.get("side") == "LONG":
                target_weights[str(pos["symbol"]).upper()] = float(pos["weight_pct"]) / 100.0
        w_tot = sum(target_weights.values())
        if w_tot > 0.95:
            scale = 0.95 / w_tot
            target_weights = {k: round(v * scale, 4) for k, v in target_weights.items()}
        return target_weights, fallback_px, None

    def _mark_virtual_slot_equity(self, slot: Mapping[str, Any], quotes: Mapping[str, Quote]) -> float:
        cash = float(slot.get("cash") or 0.0)
        pos_val = 0.0
        positions = slot.get("positions") if isinstance(slot.get("positions"), Mapping) else {}
        for sym, row in positions.items():
            if not isinstance(row, Mapping):
                continue
            qty = float(row.get("quantity") or 0.0)
            if qty <= 1e-8:
                continue
            q = quotes.get(sym)
            mark = float(q.mid) if (q is not None and q.mid > 0.0) else float(row.get("avg_price") or 0.0)
            pos_val += qty * mark
        return cash + pos_val

    def _execute_virtual_slot_step(
        self,
        slot: dict[str, Any],
        target_weights: Mapping[str, float],
        quotes: Mapping[str, Quote],
        *,
        fee_bps: float,
        no_trade_band: float,
        now_iso: str,
        step_id: int,
    ) -> dict[str, Any]:
        """在完全内存隔离的虚拟账户中推进一拍撮合并记录滑点 Reality Gap 与单步收益。"""
        fee_rate = max(0.0, float(fee_bps)) / 10_000.0
        band = max(0.0, float(no_trade_band))
        cash = float(slot.get("cash") or 0.0)
        positions: dict[str, dict[str, float]] = {}
        for sym, row in (slot.get("positions") or {}).items():
            if isinstance(row, Mapping) and float(row.get("quantity") or 0.0) > 1e-8:
                positions[str(sym).upper()] = {
                    "quantity": float(row["quantity"]),
                    "avg_price": float(row.get("avg_price") or 0.0),
                }

        prev_equity = float(slot.get("last_equity") or slot.get("initial_capital") or self.initial_capital)
        slot["positions"] = positions
        equity_before = self._mark_virtual_slot_equity(slot, quotes)
        self._update_equity_drawdown(slot, equity_before)

        step_orders: list[dict[str, Any]] = []
        step_slips: list[float] = []
        step_fees = 0.0

        # 1) 先减仓/平仓
        for sym in list(positions.keys()):
            q = quotes.get(sym)
            if q is None or q.mid <= 0.0 or q.bid <= 0.0:
                continue
            qty = float(positions[sym]["quantity"])
            cur_w = (qty * q.mid) / max(equity_before, 1e-6)
            tgt_w = max(0.0, float(target_weights.get(sym, 0.0)))
            if (cur_w - tgt_w) >= band or (tgt_w <= 1e-8 and cur_w > 0.005):
                sell_val = max(0.0, (cur_w - tgt_w) * equity_before)
                sell_qty = min(qty, sell_val / max(q.bid, 1e-9))
                if sell_qty > 1e-6:
                    fill_px = float(q.bid)
                    proceeds = sell_qty * fill_px
                    fee = proceeds * fee_rate
                    cash += proceeds - fee
                    step_fees += fee
                    left_qty = qty - sell_qty
                    if left_qty <= 1e-6:
                        positions.pop(sym, None)
                    else:
                        positions[sym]["quantity"] = round(left_qty, 8)
                    slip_bps = abs(q.mid - fill_px) / max(q.mid, 1e-9) * 1e4
                    step_slips.append(slip_bps)
                    step_orders.append(
                        {
                            "step_id": step_id,
                            "ts_utc": now_iso,
                            "symbol": sym,
                            "side": "SELL",
                            "qty": round(sell_qty, 6),
                            "ref_mid": round(q.mid, 6),
                            "fill_price": round(fill_px, 6),
                            "fee_usd": round(fee, 6),
                            "slip_bps": round(slip_bps, 2),
                        }
                    )

        slot["cash"] = cash
        slot["positions"] = positions
        equity_mid = self._mark_virtual_slot_equity(slot, quotes)

        # 2) 再加仓/开仓
        for sym, raw_tgt_w in sorted(target_weights.items()):
            tgt_w = max(0.0, float(raw_tgt_w))
            if tgt_w <= 1e-8:
                continue
            q = quotes.get(sym)
            if q is None or q.mid <= 0.0 or q.ask <= 0.0:
                continue
            held_qty = float(positions.get(sym, {}).get("quantity") or 0.0)
            cur_w = (held_qty * q.mid) / max(equity_mid, 1e-6)
            if (tgt_w - cur_w) >= band:
                desired_val = (tgt_w - cur_w) * equity_mid
                max_buy_notional = (cash / (1.0 + fee_rate)) * 0.999
                buy_val = min(desired_val, max_buy_notional)
                if buy_val >= 1.0:
                    fill_px = float(q.ask)
                    buy_qty = buy_val / max(fill_px, 1e-9)
                    fee = buy_val * fee_rate
                    cash = max(0.0, cash - buy_val - fee)
                    step_fees += fee
                    prev_row = positions.get(sym)
                    if prev_row is not None:
                        old_qty = float(prev_row["quantity"])
                        old_avg = float(prev_row["avg_price"])
                        new_qty = old_qty + buy_qty
                        new_avg = ((old_qty * old_avg) + (buy_qty * fill_px)) / max(new_qty, 1e-9)
                    else:
                        new_qty = buy_qty
                        new_avg = fill_px
                    positions[sym] = {
                        "quantity": round(new_qty, 8),
                        "avg_price": round(new_avg, 6),
                    }
                    slip_bps = abs(fill_px - q.mid) / max(q.mid, 1e-9) * 1e4
                    step_slips.append(slip_bps)
                    step_orders.append(
                        {
                            "step_id": step_id,
                            "ts_utc": now_iso,
                            "symbol": sym,
                            "side": "BUY",
                            "qty": round(buy_qty, 6),
                            "ref_mid": round(q.mid, 6),
                            "fill_price": round(fill_px, 6),
                            "fee_usd": round(fee, 6),
                            "slip_bps": round(slip_bps, 2),
                        }
                    )

        slot["cash"] = round(cash, 6)
        slot["positions"] = positions
        equity_after = self._mark_virtual_slot_equity(slot, quotes)
        step_ret = ((equity_after / prev_equity) - 1.0) if prev_equity > 1e-9 else 0.0

        slot["last_equity"] = round(equity_after, 6)
        self._update_equity_drawdown(slot, equity_after)
        slot["fees_paid_usd"] = round(float(slot.get("fees_paid_usd") or 0.0) + step_fees, 6)
        slot["fill_count"] = int(slot.get("fill_count") or 0) + len(step_orders)
        slot["step_count"] = int(slot.get("step_count") or 0) + 1
        slot["last_step_utc"] = now_iso
        slot["last_target_weights"] = {str(k).upper(): round(float(v), 6) for k, v in target_weights.items()}

        step_avg_slip = (sum(step_slips) / len(step_slips)) if step_slips else 0.0
        recs = list(slot.get("step_records") or [])
        recs.append(
            {
                "step_id": int(step_id),
                "t_utc": now_iso,
                "return": round(float(step_ret), 8),
                "equity": round(float(equity_after), 4),
                "orders": len(step_orders),
                "slip_bps": round(float(step_avg_slip), 2),
            }
        )
        slot["step_records"] = recs[-500:]

        rets = list(slot.get("step_returns") or [])
        rets.append(round(float(step_ret), 8))
        slot["step_returns"] = rets[-500:]

        curve = list(slot.get("equity_curve") or [])
        curve.append({"step_id": int(step_id), "t_utc": now_iso, "equity": round(float(equity_after), 4)})
        slot["equity_curve"] = curve[-200:]

        slips = list(slot.get("slippage_samples_bps") or [])
        slips.extend(round(float(s), 2) for s in step_slips)
        slot["slippage_samples_bps"] = slips[-300:]

        recent = list(slot.get("recent_trades") or [])
        recent.extend(step_orders)
        slot["recent_trades"] = recent[-40:]

        init_cap = max(1.0, float(slot.get("initial_capital") or self.initial_capital))
        fwd_ret_pct = (equity_after / init_cap - 1.0) * 100.0
        realized_slip = (sum(slips) / len(slips)) if slips else 0.0
        exp_slip = float(slot.get("expected_slippage_bps") or 3.0)
        return {
            "slot_id": str(slot.get("slot_id") or ""),
            "fingerprint": str(slot.get("fingerprint") or ""),
            "step_count": int(slot["step_count"]),
            "step_return": round(float(step_ret), 8),
            "equity_usd": round(float(equity_after), 4),
            "forward_return_pct": round(float(fwd_ret_pct), 4),
            "orders_executed": len(step_orders),
            "realized_slippage_bps": round(float(realized_slip), 2),
            "expected_slippage_bps": round(exp_slip, 2),
            "slippage_reality_gap_bps": round(float(realized_slip - exp_slip), 2) if slips else 0.0,
        }

    @staticmethod
    def _arena_symbols_match(market: str, symbols) -> bool:
        # 只拒绝明确的币对冲突。人工报价对照允许自定义简称。
        pairs = [str(symbol).upper().endswith(("USDT", "USDC", "BUSD")) for symbol in symbols]
        return not any(pairs) or (market == "crypto" and all(pairs))

    def enroll_arena_challenger(
        self,
        recipe_payload: dict[str, Any],
        *,
        max_slots: int = 3,
        commit_guard: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """将候选配方/因子按指纹去重入驻多槽位前向竞技场（最多 `slot_1..slot_3`；满槽时淘汰最弱槽）。"""
        if not isinstance(recipe_payload, Mapping):
            return {"ok": False, "error": "recipe_payload 必须为字典对象"}

        eff_max = max(1, min(3, int(max_slots)))
        with self._lock:
            if not self._arena_current():
                return {"ok": False, "code": "ARENA_STATE_CONFLICT", "error": "竞技场账本异常或已变化，请重新读取"}
            recipe, fingerprint, exp_slip = self._normalize_arena_recipe(recipe_payload)
            symbols = set(recipe.get("target_weights", {}))
            if recipe.get("symbol"):
                symbols.add(recipe["symbol"])
            if not self._arena_symbols_match(_arena_domain(recipe)[0], symbols):
                return {"ok": False, "code": "INCOMPATIBLE_ARENA", "error": "标的与竞技场市场域不符"}
            if any(_arena_domain(slot["recipe"]) != _arena_domain(recipe)
                   for slot in self._arena_state["slots"].values() if isinstance(slot, dict)):
                return {"ok": False, "code": "INCOMPATIBLE_ARENA", "error": "同一竞技场只允许相同市场域和周期"}
            if recipe.get("strategy_type") == "factor_ast" and recipe.get("formula"):
                try:
                    if _cross_section_required(recipe["formula"]):
                        return {"ok": False, "code": "CROSS_SECTION_REQUIRED", "error": "截面公式不能改作单标的信号"}
                    probe_bars = generate_deterministic_benchmark_candles(symbol="SPY", interval="15m", count=48)
                    probe_fields = extract_microstructure_features(probe_bars)["fields"]
                    compile_and_eval_factor(str(recipe["formula"]), probe_fields)
                except Exception as exc:  # noqa: BLE001
                    return {"ok": False, "error": f"因子公式语法校验未通过: {exc}"}

            now_iso = _utc_now_iso()
            state = copy.deepcopy(self._arena_state)
            slots: dict[str, dict[str, Any]] = state.setdefault("slots", {})
            state["max_slots"] = eff_max

            # 确保基准对照槽已初始化
            if not isinstance(state.get("benchmark"), dict):
                state["benchmark"] = self._default_arena_slot(
                    slot_id="benchmark",
                    fingerprint="arena_equal_weight_benchmark",
                    recipe={
                        "id": "arena_equal_weight_benchmark",
                        "strategy_type": "benchmark_equal_weight",
                        "label_cn": "等权买入持有基准槽",
                        "label_en": "Equal-Weight Buy-and-Hold Benchmark",
                        "no_trade_band": 0.15,
                    },
                    enrolled_at_utc=now_iso,
                    expected_slippage_bps=1.5,
                )

            slot_names = [f"slot_{i}" for i in range(1, eff_max + 1)]
            # 1) 指纹去重
            for sid in slot_names:
                existing = slots.get(sid)
                if isinstance(existing, dict) and str(existing.get("fingerprint") or "") == fingerprint:
                    return {
                        "ok": True,
                        "action": "deduplicated",
                        "slot_id": sid,
                        "fingerprint": fingerprint,
                        "enrolled_at_utc": str(existing.get("enrolled_at_utc") or ""),
                        "active_slots": [s for s in slot_names if isinstance(slots.get(s), dict)],
                        "slot": dict(existing),
                    }

            # 2) 寻找空闲槽位
            free_sid = next((sid for sid in slot_names if not isinstance(slots.get(sid), dict)), None)
            evicted_info: dict[str, Any] | None = None
            if free_sid is not None:
                target_sid = free_sid
                action = "enrolled"
            else:
                # 3) 槽位已满，按前向绩效淘汰最弱槽
                active_candidates = [(sid, slots[sid]) for sid in slot_names if isinstance(slots.get(sid), dict)]
                weakest_sid, weakest_slot = min(active_candidates, key=lambda pair: self._slot_strength_key(pair[1]))
                target_sid = weakest_sid
                action = "evicted_and_enrolled"
                init_cap = max(1.0, float(weakest_slot.get("initial_capital") or self.initial_capital))
                evicted_info = {
                    "evicted_at_utc": now_iso,
                    "slot_id": weakest_sid,
                    "fingerprint": str(weakest_slot.get("fingerprint") or ""),
                    "step_count": int(weakest_slot.get("step_count") or 0),
                    "forward_return_pct": round(
                        (float(weakest_slot.get("last_equity") or init_cap) / init_cap - 1.0) * 100.0,
                        4,
                    ),
                    "replaced_by_fingerprint": fingerprint,
                }
                hist = list(state.get("evicted_history") or [])
                hist.append(evicted_info)
                state["evicted_history"] = hist[-20:]

            new_slot = self._default_arena_slot(
                slot_id=target_sid,
                fingerprint=fingerprint,
                recipe=recipe,
                enrolled_at_utc=now_iso,
                expected_slippage_bps=exp_slip,
            )
            slots[target_sid] = new_slot
            if not self._save_arena_state(state, commit_guard=commit_guard):
                return {"ok": False, "code": "ARENA_STATE_CONFLICT", "error": "竞技场写入前状态已变化，入驻已取消"}

            res: dict[str, Any] = {
                "ok": True,
                "action": action,
                "slot_id": target_sid,
                "fingerprint": fingerprint,
                "enrolled_at_utc": now_iso,
                "active_slots": [s for s in slot_names if isinstance(slots.get(s), dict)],
                "slot": copy.deepcopy(new_slot),
            }
            if evicted_info is not None:
                res["evicted"] = evicted_info
            return res

    def step_arena_forward(
        self,
        *,
        quotes_override: dict[str, float] | None = None,
        panel_override: dict[str, Any] | None = None,
        fee_bps: float = 4.0,
    ) -> dict[str, Any]:
        """在同一时刻、同一组报价下同步推进所有活跃挑战者槽位及基准槽的隔离虚拟撮合。"""
        with self._lock:
            if not self._arena_current():
                return {"ok": False, "code": "ARENA_STATE_CONFLICT", "error": "竞技场账本异常或已变化，请重新读取"}
            state = copy.deepcopy(self._arena_state)
            slots: dict[str, dict[str, Any]] = state.setdefault("slots", {})
            active_ids = [sid for sid in ("slot_1", "slot_2", "slot_3") if isinstance(slots.get(sid), dict)]
            if not active_ids:
                return {"ok": False, "error": "竞技场暂无已入驻的挑战者槽位，请先调用 enroll_arena_challenger"}

            now = datetime.now(timezone.utc)
            now_iso = now.isoformat(timespec="seconds")
            if not isinstance(state.get("benchmark"), dict):
                state["benchmark"] = self._default_arena_slot(
                    slot_id="benchmark",
                    fingerprint="arena_equal_weight_benchmark",
                    recipe={
                        "id": "arena_equal_weight_benchmark",
                        "strategy_type": "benchmark_equal_weight",
                        "label_cn": "等权买入持有基准槽",
                        "label_en": "Equal-Weight Buy-and-Hold Benchmark",
                        "no_trade_band": 0.15,
                    },
                    enrolled_at_utc=now_iso,
                    expected_slippage_bps=1.5,
                )
            bench_slot: dict[str, Any] = state["benchmark"]

            # 每个槽位以同一决策时点取数。计步只使用实际参与计算的这份面板。
            domains = {_arena_domain(slots[sid]["recipe"]) for sid in active_ids}
            if len(domains) != 1:
                return {"ok": False, "code": "INCOMPATIBLE_ARENA", "error": "槽位市场域或周期不同，不能共享基准"}
            market, iv = domains.pop()
            period = _INTERVAL_SEC.get(iv)
            decision_ts = int(now.timestamp())
            panel_cache: dict[tuple[str, str, str], dict[str, list[dict[str, Any]]]] = {}
            target_weights_by_slot = {}
            signals = {}
            fallback_px = {}
            all_syms = set(bench_slot.get("positions") or {})
            override = panel_override is not None or quotes_override is not None
            invalid_panel = {"ok": False, "code": "UNVERIFIED_PANEL", "error": "信号数据不足、收盘时间不齐或来源与接收时间未核实"}
            if not period or market not in ("tradfi", "crypto") or (panel_override is not None and quotes_override is None):
                return invalid_panel
            try:
                for sid in active_ids:
                    slot = slots[sid]
                    tw, fb, signals[sid] = self._compute_arena_slot_target_weights(
                        slot, panel_override=panel_override, panel_cache=panel_cache, decision_ts=decision_ts,
                    )
                    target_weights_by_slot[sid] = tw
                    all_syms.update(tw)
                    all_syms.update(slot.get("positions") or {})
                    all_syms.update(fb)
                    fallback_px.update(fb)
                ends = set()
                panels = [panel_override] if panel_override is not None else panel_cache.values()
                for panel in panels:
                    for sym, rows in panel.items():
                        ticks = [r["t"] for r in rows]
                        if (not ticks or any(type(t) is not int or t <= 0 for t in ticks)
                                or ticks != sorted(set(ticks)) or ticks[-1] + period > decision_ts):
                            return invalid_panel
                        last = rows[-1]
                        if (last.get("halted") or last.get("suspended") or last.get("tradable", True) is not True
                                or (panel_override is None and "v" not in last)
                                or any(type(last[k]) not in (float, int) or not 0 < last[k] < math.inf
                                       for k in ("v", "volume") if k in last)):
                            return invalid_panel
                        ends.add(ticks[-1])
                        all_syms.add(str(sym).upper())
                    if panel_override is None and not check_panel_timing(
                        panel, market, iv, db_path=self.warehouse_path, as_of_ts=decision_ts, include_receipts=True,
                    ).get("receipts_id"):
                        return invalid_panel
                if len(ends) > 1:
                    return invalid_panel
                latest_bar_ts = next(iter(ends), 0)
                if latest_bar_ts and not override and latest_bar_ts + 2 * period <= decision_ts:
                    return invalid_panel
            except (ValueError, KeyError, TypeError, OverflowError, SyntaxError):
                return invalid_panel

            # 报价缺失不得以成本价填充。部分实时行情不能标成全量实时或全量收盘价。
            incomplete = {"ok": False, "code": "INCOMPLETE_QUOTES", "error": "持仓或基准报价不全，拒绝推进"}
            unified_quotes: dict[str, Quote] = {}
            quote_snap: dict[str, Any] = {}
            if quotes_override is not None:
                for raw_sym, raw_val in quotes_override.items():
                    sym = str(raw_sym).strip().upper()
                    try:
                        quote = self._arena_coerce_quote(sym, raw_val, now)
                    except (TypeError, ValueError, OverflowError):
                        return incomplete
                    if quote is None or sym in unified_quotes:
                        return incomplete
                    unified_quotes[sym] = quote
                    all_syms.add(sym)
                    quote_snap[sym] = [quote.bid, quote.ask, quote.last]
                    if isinstance(raw_val, (Quote, Mapping)) and isinstance(quote.timestamp, datetime):
                        quote_snap[sym].append(quote.timestamp.isoformat())
                q_src = "caller_quotes_override"
            elif latest_bar_ts > 0:
                unified_quotes, q_src = _try_fetch_live_quotes(market, sorted(all_syms), fallback_px)
                if q_src == "warehouse_last_close":
                    unified_quotes = {s: self._arena_coerce_quote(s, px, now) for s, px in fallback_px.items()}
                elif q_src != "schwab_live_quotes" or market != "tradfi":
                    return incomplete
            else:
                q_src = ""
            checked_at = datetime.now(timezone.utc)
            if not self._arena_symbols_match(market, all_syms):
                return incomplete
            if unified_quotes and (set(unified_quotes) != all_syms or any(
                q is None or q.symbol != sym or any(type(x) not in (float, int) for x in (q.bid, q.ask, q.last))
                or not (0 < q.bid <= q.ask < math.inf and 0 < q.last < math.inf)
                or not isinstance(q.timestamp, datetime) or q.timestamp.utcoffset() is None
                or not 0 <= (checked_at - q.timestamp).total_seconds() <= 15
                or (latest_bar_ts and q.timestamp.timestamp() < latest_bar_ts + period)
                for sym, q in unified_quotes.items()
            )):
                return incomplete
            if q_src == "schwab_live_quotes":
                quote_snap = {sym: [q.bid, q.ask, q.last, q.timestamp.isoformat()] for sym, q in unified_quotes.items()}
            for sym, snap in quote_snap.items():
                previous = state["last_quotes_snapshot"].get(sym)
                if previous and len(previous) == 4 and len(snap) == 4:
                    if unified_quotes[sym].timestamp <= datetime.fromisoformat(previous[3]):
                        return incomplete
            if not override and latest_bar_ts and latest_bar_ts + 2 * period <= checked_at.timestamp():
                return invalid_panel
            now_iso = checked_at.isoformat(timespec="seconds")

            if latest_bar_ts <= 0:
                if quotes_override is None or not quote_snap:
                    return {
                        "ok": False,
                        "code": "MISSING_BAR_TIMESTAMP",
                        "error": "竞技场缺少有效 K 线时间戳且未提供显式报价快照，拒绝计步",
                        "global_step_id": int(self._arena_state.get("global_step_id") or 0),
                    }
                prev_snap = self._arena_state.get("last_quotes_snapshot")
                if isinstance(prev_snap, dict) and prev_snap and prev_snap == quote_snap:
                    return {
                        "ok": False,
                        "code": "DUPLICATE_BAR_TIMESTAMP",
                        "error": "显式报价快照未变化，拒绝重复计步",
                        "global_step_id": int(self._arena_state.get("global_step_id") or 0),
                    }
            else:
                prev_bar_ts = int(self._arena_state.get("last_step_bar_ts") or 0)
                if prev_bar_ts > 0 and latest_bar_ts <= prev_bar_ts:
                    return {
                        "ok": False,
                        "code": "DUPLICATE_BAR_TIMESTAMP",
                        "error": f"K 线时间戳未推进（latest_bar_ts={latest_bar_ts} <= last_step_bar_ts={prev_bar_ts}），拒绝重复计步",
                        "latest_bar_ts": latest_bar_ts,
                        "last_step_bar_ts": prev_bar_ts,
                        "global_step_id": int(self._arena_state.get("global_step_id") or 0),
                    }

            if not unified_quotes:
                return {"ok": False, "error": "本步未能获取任何有效标的报价，无法推进竞技场虚拟撮合"}

            # 3) 同一 step_id、同一报价同步推进 benchmark 与全部挑战者槽位
            next_step_id = int(self._arena_state.get("global_step_id") or 0) + 1
            state["global_step_id"] = next_step_id
            if latest_bar_ts > 0:
                state["last_step_bar_ts"] = latest_bar_ts
            if quote_snap:
                state["last_quotes_snapshot"] = quote_snap
            state["last_step_utc"] = now_iso
            state["last_quote_source"] = q_src

            bench_syms = sorted(sym for sym, q in unified_quotes.items() if q.mid > 0.0)
            bench_tw = {sym: round(0.95 / float(len(bench_syms)), 6) for sym in bench_syms} if bench_syms else {}
            bench_band = float((bench_slot.get("recipe") or {}).get("no_trade_band", 0.15))
            bench_summary = self._execute_virtual_slot_step(
                bench_slot,
                bench_tw,
                unified_quotes,
                fee_bps=fee_bps,
                no_trade_band=bench_band,
                now_iso=now_iso,
                step_id=next_step_id,
            )
            bench_slot["last_step_bar_ts"] = latest_bar_ts

            slot_summaries: dict[str, dict[str, Any]] = {}
            for sid in active_ids:
                slot = slots[sid]
                slot["last_signal_z"] = signals[sid]
                rcp = slot.get("recipe") if isinstance(slot.get("recipe"), Mapping) else {}
                band = float(rcp.get("no_trade_band", 0.04))
                slot_summaries[sid] = self._execute_virtual_slot_step(
                    slot,
                    target_weights_by_slot[sid],
                    unified_quotes,
                    fee_bps=fee_bps,
                    no_trade_band=band,
                    now_iso=now_iso,
                    step_id=next_step_id,
                )
                slot["last_step_bar_ts"] = latest_bar_ts

            if not self._save_arena_state(state):
                return {"ok": False, "code": "ARENA_STATE_CONFLICT", "error": "竞技场写入前状态已变化，本拍未提交"}
            return {
                "ok": True,
                "global_step_id": next_step_id,
                "last_step_bar_ts": latest_bar_ts,
                "t_utc": now_iso,
                "quote_source": q_src,
                "data_source": "caller_override" if override else "warehouse_duckdb",
                "source_verified": not override and q_src == "schwab_live_quotes",
                "simulation_only": True,
                "fee_bps": round(float(fee_bps), 2),
                "symbols_quoted": sorted(unified_quotes.keys()),
                "benchmark": bench_summary,
                "slots": slot_summaries,
            }

    def evaluate_arena_leaderboard(
        self,
        *,
        min_steps: int = 10,
        max_slippage_budget_bps: float = 25.0,
        min_lw_z: float = 1.65,
        auto_promote: bool = False,
    ) -> dict[str, Any]:
        """评估多槽位前向竞技场排行榜，使用 Ledoit-Wolf (2008) HAC 检验相对基准槽的超额夏普显著性。"""
        with self._lock:
            now_iso = _utc_now_iso()
            min_steps_req = max(2, int(min_steps))
            max_slip = max(0.0, float(max_slippage_budget_bps))
            min_z = float(min_lw_z)

            if not self._arena_current():
                if not self.arena_state_path.is_file():
                    return {"ok": False, "code": "ARENA_STATE_CONFLICT", "error": "竞技场记录缺失"}
                self._arena_state = self._load_arena_state()
                if self._arena_version == "invalid":
                    return {"ok": False, "code": "ARENA_STATE_CONFLICT", "error": "竞技场账本异常"}
            slots: dict[str, dict[str, Any]] = self._arena_state.get("slots") or {}
            bench_slot = self._arena_state.get("benchmark") if isinstance(self._arena_state.get("benchmark"), dict) else None
            bench_ret_by_step: dict[int, float] = {}
            if bench_slot is not None:
                for rec in bench_slot.get("step_records") or []:
                    if isinstance(rec, Mapping) and "step_id" in rec:
                        bench_ret_by_step[int(rec["step_id"])] = float(rec.get("return") or 0.0)

            bench_summary: dict[str, Any] | None = None
            if bench_slot is not None:
                b_init = max(1.0, float(bench_slot.get("initial_capital") or self.initial_capital))
                b_eq = float(bench_slot.get("last_equity") or b_init)
                b_slips = [float(x) for x in (bench_slot.get("slippage_samples_bps") or [])]
                bench_summary = {
                    "slot_id": "benchmark",
                    "step_count": int(bench_slot.get("step_count") or 0),
                    "equity_usd": round(b_eq, 4),
                    "forward_return_pct": round((b_eq / b_init - 1.0) * 100.0, 4),
                    "max_drawdown_pct": self._compute_all_time_max_dd_pct(bench_slot, current_equity=b_eq),
                    "realized_slippage_bps": round(sum(b_slips) / len(b_slips), 2) if b_slips else 0.0,
                }

            entries: list[dict[str, Any]] = []
            promoted_candidates: list[dict[str, Any]] = []

            for sid in ("slot_1", "slot_2", "slot_3"):
                slot = slots.get(sid)
                if not isinstance(slot, dict):
                    continue
                init_cap = max(1.0, float(slot.get("initial_capital") or self.initial_capital))
                eq_usd = float(slot.get("last_equity") or init_cap)
                fwd_ret_pct = (eq_usd / init_cap - 1.0) * 100.0
                step_count = int(slot.get("step_count") or 0)
                max_dd_pct = self._compute_all_time_max_dd_pct(slot, current_equity=eq_usd)
                slips = [float(x) for x in (slot.get("slippage_samples_bps") or [])]
                realized_slip = (sum(slips) / len(slips)) if slips else 0.0
                exp_slip = float(slot.get("expected_slippage_bps") or 3.0)

                # 按 step_id 严格对齐挑战者与基准的同步前向收益序列
                aligned_slot_rets: list[float] = []
                aligned_bench_rets: list[float] = []
                for rec in slot.get("step_records") or []:
                    if not isinstance(rec, Mapping) or "step_id" not in rec:
                        continue
                    step_k = int(rec["step_id"])
                    if step_k in bench_ret_by_step:
                        aligned_slot_rets.append(float(rec.get("return") or 0.0))
                        aligned_bench_rets.append(bench_ret_by_step[step_k])

                if len(aligned_slot_rets) >= 2:
                    lw = ledoit_wolf_sharpe_diff_test(
                        np.asarray(aligned_slot_rets, dtype=np.float64),
                        np.asarray(aligned_bench_rets, dtype=np.float64),
                    )
                else:
                    lw = {
                        "ok": False,
                        "n_obs": len(aligned_slot_rets),
                        "sharpe_challenger": 0.0,
                        "sharpe_benchmark": 0.0,
                        "sharpe_diff": 0.0,
                        "hac_se": 0.0,
                        "z_score": 0.0,
                        "p_value": 0.5,
                    }

                z_score = float(lw.get("z_score") or 0.0)
                recipe = slot.get("recipe") if isinstance(slot.get("recipe"), dict) else {}
                promo_gate = self._evaluate_live_promotion_readiness(
                    equity=eq_usd,
                    ret_pct=fwd_ret_pct,
                    realized_slip=realized_slip,
                    slot=slot,
                )
                promo_checks = promo_gate["checks"]
                steps_ok = step_count >= min_steps_req and len(aligned_slot_rets) >= min_steps_req
                net_return_ok = fwd_ret_pct > 0.0
                drawdown_ok = bool(promo_checks["drawdown_ok"])
                slippage_ok = realized_slip <= max_slip and bool(promo_checks["slippage_ok"])
                parity_clean = bool(promo_checks["parity_clean"] and promo_checks["timing_verified"])
                decay_clean = bool(promo_checks["decay_clean"])
                lw_z_ok = bool(lw.get("ok")) and math.isfinite(z_score) and z_score >= min_z

                block_reasons: list[str] = []
                if not steps_ok:
                    block_reasons.append("INSUFFICIENT_ARENA_STEPS")
                if not net_return_ok:
                    block_reasons.append("NONPOSITIVE_FORWARD_RETURN")
                if not drawdown_ok:
                    block_reasons.append("MAX_DRAWDOWN_EXCEEDED")
                if not slippage_ok:
                    block_reasons.append("SLIPPAGE_EXCEEDS_BUDGET")
                if not parity_clean:
                    block_reasons.append("PARITY_UNVERIFIED")
                if not decay_clean:
                    block_reasons.append("ALPHA_DECAY_DEMOTE")
                if not lw_z_ok:
                    block_reasons.append("INSUFFICIENT_LEDOIT_WOLF_Z")

                eligible = bool(
                    steps_ok
                    and net_return_ok
                    and drawdown_ok
                    and slippage_ok
                    and parity_clean
                    and decay_clean
                    and lw_z_ok
                )

                entry = {
                    "slot_id": sid,
                    "fingerprint": str(slot.get("fingerprint") or ""),
                    "enrolled_at_utc": str(slot.get("enrolled_at_utc") or ""),
                    "last_step_utc": str(slot.get("last_step_utc") or ""),
                    "label_cn": str(recipe.get("label_cn") or recipe.get("id") or sid),
                    "strategy_type": str(recipe.get("strategy_type") or "pure_math_cta"),
                    "step_count": step_count,
                    "aligned_steps": len(aligned_slot_rets),
                    "equity_usd": round(eq_usd, 4),
                    "forward_return_pct": round(fwd_ret_pct, 4),
                    "max_drawdown_pct": max_dd_pct,
                    "realized_slippage_bps": round(realized_slip, 2),
                    "expected_slippage_bps": round(exp_slip, 2),
                    "slippage_reality_gap_bps": round(realized_slip - exp_slip, 2) if slips else 0.0,
                    "fees_paid_usd": round(float(slot.get("fees_paid_usd") or 0.0), 4),
                    "fill_count": int(slot.get("fill_count") or 0),
                    "z_score": round(z_score, 6),
                    "lw_p_value": float(lw.get("p_value") or 0.5),
                    "sharpe_diff": float(lw.get("sharpe_diff") or 0.0),
                    "ledoit_wolf": lw,
                    "alpha_decay": promo_gate["alpha_decay"],
                    "checks": {
                        "steps_ok": steps_ok,
                        "net_return_ok": net_return_ok,
                        "drawdown_ok": drawdown_ok,
                        "slippage_ok": slippage_ok,
                        "parity_clean": parity_clean,
                        "decay_clean": decay_clean,
                        "lw_z_ok": lw_z_ok,
                    },
                    "block_reasons": block_reasons,
                    "eligible_for_live_candidate": eligible,
                    "live_execution_enabled": False,
                }
                entries.append(entry)

            entries.sort(
                key=lambda item: (
                    1 if item["eligible_for_live_candidate"] else 0,
                    float(item["z_score"]),
                    float(item["forward_return_pct"]),
                ),
                reverse=True,
            )
            for idx, item in enumerate(entries, start=1):
                item["rank"] = idx

            if auto_promote:
                items = self.list_live_candidates()
                prior_items = list(items)
                existing_pending_fps = {
                    str(it.get("fingerprint_sha256") or "")
                    for it in items
                    if isinstance(it, dict) and str(it.get("status") or "") == "pending_human_approval"
                }
                changed = False
                for item in entries:
                    if not item["eligible_for_live_candidate"]:
                        continue
                    slot = slots[item["slot_id"]]
                    recipe = slot.get("recipe") if isinstance(slot.get("recipe"), dict) else {}
                    canonical = json.dumps(recipe, sort_keys=True, ensure_ascii=False)
                    fp_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
                    if fp_hash in existing_pending_fps:
                        continue
                    cand = {
                        "candidate_id": f"arenacand-{uuid.uuid4().hex[:8]}",
                        "created_utc": now_iso,
                        "source": "shadow_arena_leaderboard",
                        "arena_slot_id": item["slot_id"],
                        "enrolled_at_utc": item["enrolled_at_utc"],
                        "status": "pending_human_approval",
                        "requires_human_unlock": True,
                        "live_execution_enabled": False,
                        "fingerprint_sha256": fp_hash,
                        "arena_fingerprint": item["fingerprint"],
                        "strategy_type": str(recipe.get("strategy_type") or "pure_math_cta"),
                        "label_cn": str(recipe.get("label_cn") or recipe.get("id") or item["slot_id"]),
                        "label_en": str(recipe.get("label_en") or recipe.get("label_cn") or item["slot_id"]),
                        "market": str(recipe.get("market") or "tradfi"),
                        "interval": str(recipe.get("interval") or "15m"),
                        "symbol": str(recipe.get("symbol") or ""),
                        "formula": str(recipe.get("formula") or ""),
                        "recipe": recipe,
                        "shadow_metrics": {
                            "step_count": int(item["step_count"]),
                            "forward_return_pct": float(item["forward_return_pct"]),
                            "equity_usd": float(item["equity_usd"]),
                            "max_drawdown_pct": float(item["max_drawdown_pct"]),
                            "realized_slippage_bps": float(item["realized_slippage_bps"]),
                            "lw_z_score": float(item["z_score"]),
                            "gate_passed": True,
                        },
                        "note": (
                            f"Shadow Arena {item['slot_id']} passed Ledoit-Wolf z={item['z_score']:.2f} "
                            f"(>= {min_z:.2f}) over {item['step_count']} OOT steps"
                        ),
                    }
                    items.insert(0, cand)
                    existing_pending_fps.add(fp_hash)
                    promoted_candidates.append(cand)
                    changed = True
                if changed:
                    with FileLock(self._candidates_lock_path):
                        if prior_items != self.list_live_candidates():
                            raise RuntimeError("候选审批队列已更新，请重新载入")
                        self._save_candidates(items)

            return {
                "ok": True,
                "evaluated_at_utc": now_iso,
                "global_step_id": int(self._arena_state.get("global_step_id") or 0),
                "benchmark": bench_summary,
                "leaderboard": entries,
                "eligible_slots": [e["slot_id"] for e in entries if e["eligible_for_live_candidate"]],
                "promoted_candidates": promoted_candidates,
                "live_execution_enabled": False,
                "thresholds": {
                    "min_steps": min_steps_req,
                    "max_slippage_budget_bps": max_slip,
                    "min_lw_z": min_z,
                    "auto_promote": bool(auto_promote),
                },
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
