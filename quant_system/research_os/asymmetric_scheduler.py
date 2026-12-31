"""PrismQuant Lumen OS 2.0 — 不公平（非均匀择优）AI 中央自进化调度引擎。

核心设计原则（严格守住 4 条防过拟合与资金安全铁律）：
1. 仅使用前 80% 样本内数据 + 跨期 PSI 漂移 + 相关性正交度做不公平打分与淘汰，严禁偷看最后 20% OOS 盲测段；
2. 拒绝暴力 RSI 网格调参：每轮受控孵化 <= 3 条具备明确经济学直觉的全新正交 AST 因子，计入全局 DSR 试验预算；
3. 4 梯队不公平配额：Elite (60–75% 权重) / Challenger (20–30% 探索) / Probation (<=10% 观察, 0% 策略权重) / Pruned (0% 淘汰)；
4. 自动输出面向非量化专业用户的「大白话 24h AI 托管战报」，永不越权触碰实盘下单键。
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from quant_system.io_utils import FileLock, atomic_write_json
from quant_system.paths import RUNTIME
from quant_system.research_os.autopsy_synthesizer import (
    AutopsyGraveyard,
    _long_short_path,
    canonical_ast_hash,
    diagnose_factor_autopsy,
)
from quant_system.research_os.factor_lab import (
    PRESET_FACTORS,
    compile_and_eval_factor,
    compile_and_eval_panel_factor,
    compute_distribution_audit,
    evaluate_factor_expression,
)
from quant_system.research_os.hmm_regime import _bars_per_year
from quant_system.research_os.orderflow_features import _rankdata, extract_microstructure_features
from quant_system.research_os.panel_alpha_algebra import (
    CRYPTO_FORBIDDEN_FIELD_NAMES,
    PanelFeatureBundle,
    build_aligned_feature_panel,
    evaluate_panel_orthogonality_and_ic,
    is_crypto_market,
    verify_formula_prefix_invariance,
)

DEFAULT_ASYMMETRIC_LEDGER_PATH = RUNTIME / "research_os" / "asymmetric_evolution_ledger.json"
_ORIG_EVALUATE_FACTOR_EXPRESSION = evaluate_factor_expression
_PANEL_MAX_ABS_CORR_LIMIT = 0.35
_PANEL_MIN_RESID_HAC_T = 1.8

# 受控经济学假设孵化模板池（严格避开单一 RSI 调参，聚焦时空近期度、集中度、微观流动性、Carry 正交维度）
_ECONOMIC_INCUBATION_BLUEPRINTS: tuple[dict[str, str], ...] = (
    {
        "id": "inc_conc_trend_confirm",
        "name_cn": "时间集中度 × 趋势效率共振",
        "name_en": "Time-Concentration × Trend Efficiency",
        "formula": "ts_zscore(ts_ret(close, 10) * (1.0 - ts_concentration(volume, 6)) * kaufman_er, 24)",
        "rationale_cn": "过滤单根插针脉冲假突破，偏好成交均匀持续推进的真实趋势。",
        "rationale_en": "Filters single-bar spike fakeouts and favors steady, uniform-volume trend progression.",
    },
    {
        "id": "inc_recency_ofi_synergy",
        "name_cn": "成交量近期度 × 订单流净失衡加速",
        "name_en": "Volume-Recency × OFI Acceleration",
        "formula": "ts_zscore(ts_ema(orderflow_imbalance, 4) * (ts_recency(volume, 5) - 1.8), 24)",
        "rationale_cn": "仅在资金重心向近期加速涌入时放大主动买卖失衡，退潮期自动静音。",
        "rationale_en": "Amplifies order-flow imbalance only while volume recency is accelerating into the present.",
    },
    {
        "id": "inc_carry_recency_squeeze",
        "name_cn": "资金费率拥挤 × 量能退潮反向挤压",
        "name_en": "Funding Crowding × Volume Fade Contrarian",
        "formula": "ts_zscore(-funding_pressure * (2.2 - ts_recency(volume, 6)), 24)",
        "rationale_cn": "捕捉多空费率极端拥挤但追高成交已经退潮后的反向踩踏收益。",
        "rationale_en": "Captures contrarian unwind when funding is crowded while fresh buying volume is fading.",
    },
    {
        "id": "inc_oi_recency_breakout",
        "name_cn": "持仓增量 × 价格近期度突破",
        "name_en": "OI Surge × Price-Recency Breakout",
        "formula": "ts_zscore(oi_change_z * sign(ret_5) * (ts_recency(abs(ret_1), 6) - 2.0), 24)",
        "rationale_cn": "识别新增持仓（新钱入场）与近期价格加速共振的真突破行情。",
        "rationale_en": "Identifies genuine breakouts backed by fresh open-interest inflow and recent price acceleration.",
    },
    {
        "id": "inc_entropy_recency_ignition",
        "name_cn": "低熵压缩 × 量价近期度点火",
        "name_en": "Low-Entropy Compression × Recency Ignition",
        "formula": "ts_zscore(-ts_zscore(np_entropy, 20) * sign(ret_5) * (ts_recency(volume, 5) - 2.0), 24)",
        "rationale_cn": "先识别低香农熵横盘蓄势，再等待量能重心前移点火瞬间介入。",
        "rationale_en": "Detects low-entropy consolidation followed by a forward shift in volume recency ignition.",
    },
    {
        "id": "inc_vol_comp_recency_trend",
        "name_cn": "帕金森波动压缩 × 近期度加权动量",
        "name_en": "Parkinson Vol Compression × Recency Trend",
        "formula": "clip((ts_ret(close, 20) / (parkinson_vol + 0.0005)) * (0.4 + 0.2 * ts_recency(volume, 8)), -4.0, 4.0)",
        "rationale_cn": "结合高低价帕金森波动率标准化长周期趋势，并用 8 根量能重心过滤衰竭趋势。",
        "rationale_en": "Normalizes trend via Parkinson range volatility while pruning fading trends via 8-bar recency.",
    },
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_spearman(a: np.ndarray, b: np.ndarray) -> float:
    mask = np.isfinite(a) & np.isfinite(b)
    if int(np.sum(mask)) < 20:
        return 0.0
    xa = a[mask]
    xb = b[mask]
    if float(np.std(xa)) <= 1e-12 or float(np.std(xb)) <= 1e-12:
        return 0.0
    ra = _rankdata(xa)
    rb = _rankdata(xb)
    ra -= float(np.mean(ra))
    rb -= float(np.mean(rb))
    denom = float(np.sqrt(np.sum(ra * ra) * np.sum(rb * rb)))
    return float(np.sum(ra * rb) / denom) if denom > 1e-12 else 0.0


def _classify_regime_slot(fid: str, formula: str, category: str = "") -> str:
    """确定性划分因子的经济学体制槽位：trend（趋势顺风）/ defensive（震荡与防守吸收）/ universal（全天候）。"""
    sig = f"{fid} {formula} {category}".lower()
    defensive_kw = (
        "absorption", "reversal", "carry", "funding", "vwap", "squeeze",
        "contrarian", "concentration", "entropy", "rsi", "illiq", "amihud", "fade",
    )
    trend_kw = (
        "trend", "momentum", "ignition", "breakout", "kaufman", "orderflow",
        "ofi", "oi_change", "oi_recency", "ts_ret", "ret_20", "ret_12",
    )
    is_def = any(k in sig for k in defensive_kw)
    is_tr = any(k in sig for k in trend_kw)
    if is_def and not is_tr:
        return "defensive"
    if is_tr and not is_def:
        return "trend"
    if "absorption" in sig or "funding" in sig or "reversal" in sig:
        return "defensive"
    if "trend" in sig or "momentum" in sig or "ignition" in sig:
        return "trend"
    return "universal"


def _bar_ts(bar: Mapping[str, Any]) -> int | None:
    for k in ("ts", "timestamp", "open_time", "t", "time"):
        v = bar.get(k)
        if v is not None:
            try:
                return int(float(v))
            except Exception:
                continue
    return None


def _bar_last_ts(bars: Sequence[dict[str, Any]]) -> int:
    if not bars:
        return 0
    ts_val = _bar_ts(bars[-1])
    return ts_val if ts_val is not None else len(bars)


def _infer_panel_market(
    panel: Mapping[str, Sequence[dict[str, Any]]] | None,
    explicit_market: str | None = None,
) -> str:
    """推断多标的面板所属市场域（显式参数优先；否则按代码后缀识别 crypto/tradfi）。"""
    if explicit_market is not None and str(explicit_market).strip():
        return "crypto" if is_crypto_market(explicit_market) else "tradfi"
    if panel and isinstance(panel, Mapping):
        syms = [str(k or "").upper() for k in panel.keys()]
        if any(
            s.endswith(("USDT", "USDC", "BUSD", "PERP"))
            or s.startswith(("BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "AVAX", "LINK"))
            for s in syms
        ):
            return "crypto"
    return "tradfi"


def _compute_panel_forward_returns(
    bundle: PanelFeatureBundle,
    horizon: int,
) -> tuple[np.ndarray, np.ndarray]:
    """基于 2D 面板计算严格因果且停牌屏蔽的前向收益矩阵 (h-bar 与 1-bar)。"""
    close = np.asarray(bundle.fields["close"], dtype=np.float64)
    tmask = np.asarray(bundle.tradable_mask, dtype=bool)
    t_len, n_assets = close.shape
    h = max(1, int(horizon))

    fwd_ret = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    if t_len > h:
        c0 = close[:-h]
        ch = close[h:]
        valid_h = (
            tmask[:-h]
            & tmask[h:]
            & np.isfinite(c0)
            & np.isfinite(ch)
            & (c0 > 1e-12)
            & (ch > 1e-12)
        )
        fwd_ret[:-h] = np.where(valid_h, (ch / np.where(valid_h, c0, 1.0)) - 1.0, np.nan)

    raw_1bar = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    if t_len > 1:
        c0_1 = close[:-1]
        c1 = close[1:]
        valid_1 = (
            tmask[:-1]
            & tmask[1:]
            & np.isfinite(c0_1)
            & np.isfinite(c1)
            & (c0_1 > 1e-12)
            & (c1 > 1e-12)
        )
        raw_1bar[:-1] = np.where(valid_1, (c1 / np.where(valid_1, c0_1, 1.0)) - 1.0, np.nan)

    return fwd_ret, raw_1bar


def _safe_row_nanmean(mat: np.ndarray) -> np.ndarray:
    """对 2D (T, N) 矩阵按行计算忽略 NaN 的均值，全 NaN 行返回 NaN 且不触发 RuntimeWarning。"""
    arr = np.asarray(mat, dtype=np.float64)
    if arr.ndim != 2:
        return arr.reshape(-1)
    finite = np.isfinite(arr)
    counts = np.sum(finite, axis=1)
    sums = np.sum(np.where(finite, arr, 0.0), axis=1)
    out = np.full(arr.shape[0], np.nan, dtype=np.float64)
    ok = counts > 0
    out[ok] = sums[ok] / counts[ok]
    return out


def _panel_distribution_audit(mat: np.ndarray, tradable_mask: np.ndarray) -> tuple[float, float]:
    """对 2D 面板因子矩阵计算跨期池化 PSI（消除小样本高估偏置）与单资产中位半衰期（纯样本内）。"""
    valid = np.asarray(tradable_mask, dtype=bool) & np.isfinite(mat)
    arr = np.where(valid, mat, np.nan)

    # 1) 按时间主序展平所有可交易截面样本池化计算跨期 PSI（每段样本量放大 N 倍，避免单列小样本假漂移）
    pooled_fin = arr[valid]
    if pooled_fin.size >= 40:
        pooled_audit = compute_distribution_audit(pooled_fin)
        psi_med = float((pooled_audit.get("psi") or {}).get("psi_median", 0.0))
        if not math.isfinite(psi_med):
            psi_med = 0.0
    else:
        psi_med = 0.0

    # 2) 半衰期属单资产时间轴性质，仍沿各资产列分别估计后取中位数
    hl_vals: list[float] = []
    for j in range(arr.shape[1]):
        col = arr[:, j]
        fin = col[np.isfinite(col)]
        if fin.size < 24:
            continue
        audit = compute_distribution_audit(fin)
        hl_v = float((audit.get("persistence") or {}).get("half_life_bars", 0.0))
        if math.isfinite(hl_v):
            hl_vals.append(hl_v)
    hl_med = float(np.median(hl_vals)) if hl_vals else 0.0
    return round(psi_med, 4), round(hl_med, 2)


def _serialize_panel_orthogonality(
    ortho: Mapping[str, Any] | None,
    *,
    panel_assets: int,
    max_abs_corr_limit: float = _PANEL_MAX_ABS_CORR_LIMIT,
    min_resid_hac_t_limit: float = _PANEL_MIN_RESID_HAC_T,
    mode: str = "2d_panel",
    reason: str = "",
) -> dict[str, Any]:
    """构造可 JSON 序列化的 `panel_orthogonality` 增量诊断字典。"""
    if ortho is None:
        return {
            "evaluated": False,
            "mode": mode,
            "panel_assets": int(panel_assets),
            "orthogonal_passed": None,
            "max_abs_corr_limit": float(max_abs_corr_limit),
            "min_resid_hac_t_limit": float(min_resid_hac_t_limit),
            **({"reason": reason} if reason else {}),
        }
    return {
        "evaluated": True,
        "mode": mode,
        "panel_assets": int(panel_assets),
        "gross_ic_mean": round(float(ortho.get("gross_ic_mean", 0.0)), 6),
        "gross_hac_t": round(float(ortho.get("gross_hac_t", 0.0)), 4),
        "resid_ic_mean": round(float(ortho.get("resid_ic_mean", 0.0)), 6),
        "resid_hac_t": round(float(ortho.get("resid_hac_t", 0.0)), 4),
        "max_abs_corr": round(float(ortho.get("max_abs_corr", 0.0)), 4),
        "mean_abs_pairwise_corr": round(float(ortho.get("mean_abs_pairwise_corr", 0.0)), 4),
        "orthogonal_passed": bool(ortho.get("orthogonal_passed", False)),
        "elite_count_compared": int(ortho.get("elite_count", 0)),
        "n_valid_ic_obs": int(ortho.get("n_valid_ic_obs", 0)),
        "n_valid_resid_ic_obs": int(ortho.get("n_valid_resid_ic_obs", 0)),
        "max_abs_corr_limit": float(max_abs_corr_limit),
        "min_resid_hac_t_limit": float(min_resid_hac_t_limit),
        **({"reason": reason} if reason else {}),
    }


def _formula_uses_crypto_field(formula: str) -> bool:
    low = str(formula or "").lower()
    return any(tok in low for tok in CRYPTO_FORBIDDEN_FIELD_NAMES)


def _compact_autopsy_report(factor_id: str, rep: Mapping[str, Any]) -> dict[str, Any]:
    """提取可持久化且供 LLM 负面清单消费的精简法医尸检报告。"""
    return {
        "factor_id": str(factor_id),
        "formula": str(rep.get("formula") or ""),
        "canonical_hash": str(rep.get("canonical_hash") or ""),
        "cause": str(rep.get("cause") or "TRUE_NULL_NOISE"),
        "gross_ic_mean": float(rep.get("gross_ic_mean", 0.0)),
        "gross_hac_t": float(rep.get("gross_hac_t", 0.0)),
        "net_sharpe_is": rep.get("net_sharpe_is"),
        "unpriced_positions": int(rep.get("unpriced_positions", 0)),
        "ar1": float(rep.get("ar1", 0.0)),
        "sign_consistency": float(rep.get("sign_consistency", 0.0)),
        "cvar_5_std_ratio": float(rep.get("cvar_5_std_ratio", 0.0)),
        "dominant_regime": rep.get("dominant_regime"),
        "repair_formula": rep.get("repair_formula"),
        "additional_trials_cost": float(rep.get("additional_trials_cost", 0.0)),
        "bury_in_graveyard": bool(rep.get("bury_in_graveyard", False)),
        "gp_tau": rep.get("gp_tau"),
        "summary_cn": str(rep.get("summary_cn") or ""),
    }


def _compute_dynamic_budgets(
    tiers: Mapping[str, list[dict[str, Any]]],
    elite_confidence: float,
    current_regime: str,
) -> tuple[float, float, float, float, str]:
    """受控动态不公平配额与 CTA 注入权重计算（带硬上下限，绝不强行重仓矮子）。

    返回: (elite_budget, chal_budget, prob_budget, recommended_elite_blend, mode_tag)
    """
    conf = max(0.0, min(1.0, float(elite_confidence)))
    has_e = bool(tiers.get("elite"))
    has_c = bool(tiers.get("challenger"))
    has_p = bool(tiers.get("probation"))

    if not has_e:
        return 0.0, (70.0 if has_c else 0.0), (30.0 if has_p else 0.0), 0.0, "no_elite_defensive"

    # 弱信号探索倒灌模式：当精英池平均统计置信度 < 0.22，自动收缩 Elite 算力至 25%–35%，把算力倒灌给 Challenger 拓荒，并把 CTA 注入权重收缩为 0%！
    if conf < 0.22:
        mode_tag = "exploration_boost"
        elite_b = 30.0 if has_c else (60.0 if has_p else 100.0)
        chal_b = 55.0 if has_c else 0.0
        prob_b = max(0.0, 100.0 - elite_b - chal_b) if has_p else 0.0
        if not has_p and has_c:
            elite_b, chal_b = 35.0, 65.0
        blend_w = 0.0 if conf < 0.18 else round(0.06 * ((conf - 0.18) / 0.04), 3)
    else:
        mode_tag = "high_conviction" if conf >= 0.55 else "balanced_dynamic"
        # 受控线性映射到 [48%, 74%]
        raw_elite = 48.0 + (conf - 0.22) / 0.78 * 26.0
        raw_elite = max(45.0, min(75.0, raw_elite))
        if has_c and has_p:
            elite_b = round(raw_elite, 1)
            rem = 100.0 - elite_b
            chal_b = round(rem * 0.72, 1)
            prob_b = round(max(0.0, 100.0 - elite_b - chal_b), 1)
        elif has_c:
            elite_b = round(min(78.0, raw_elite + 4.0), 1)
            chal_b = round(100.0 - elite_b, 1)
            prob_b = 0.0
        elif has_p:
            elite_b = round(min(85.0, raw_elite + 10.0), 1)
            chal_b = 0.0
            prob_b = round(100.0 - elite_b, 1)
        else:
            elite_b, chal_b, prob_b = 100.0, 0.0, 0.0

        # CTA 动态注入比例 [0.08, 0.35]，高波体制下额外 ×0.75 防守收缩
        blend_w = 0.08 + ((conf - 0.22) / 0.78) * 0.27
        if current_regime == "high_vol":
            blend_w *= 0.75
        blend_w = round(max(0.0, min(0.35, blend_w)), 3)

    return elite_b, chal_b, prob_b, blend_w, mode_tag


class AsymmetricFactorScheduler:
    """不公平（非均匀择优）因子与策略自进化调度器。"""

    def __init__(self, ledger_path: Path | None = None) -> None:
        self.ledger_path = Path(ledger_path) if ledger_path is not None else DEFAULT_ASYMMETRIC_LEDGER_PATH
        self._lock = threading.RLock()
        self._state: dict[str, Any] = self._load_ledger()

    def _default_ledger(self) -> dict[str, Any]:
        return {
            "version": 2,
            "generation": 0,
            "updated_utc": "",
            "pool": {},
            "manual_overrides": {},
            "incubated_history": [],
            "last_data_meta": {},
            "last_dispatch": {},
            "ast_graveyard": AutopsyGraveyard().to_dict(),
            "cumulative_trials": 0,
            "effective_trials": 0.0,
            "last_autopsy_reports": [],
        }

    def _load_ledger(self) -> dict[str, Any]:
        self._loaded = None
        if not self.ledger_path.exists():
            return self._default_ledger()
        try:
            self._loaded = self.ledger_path.read_bytes()
            raw = json.loads(self._loaded)
            if isinstance(raw, dict) and "generation" in raw and isinstance(raw.get("pool"), dict):
                base = self._default_ledger()
                base.update(raw)
                # 兼容旧账本缺失 ast_graveyard / effective_trials / last_autopsy_reports 字段
                base["ast_graveyard"] = AutopsyGraveyard.from_dict(
                    base.get("ast_graveyard") if isinstance(base.get("ast_graveyard"), Mapping) else None
                ).to_dict()
                cum_t = base["cumulative_trials"]
                eff_t = raw.get("effective_trials", cum_t)
                if (any(type(n) is not int or n < 0 for n in (base["generation"], cum_t))
                        or type(eff_t) not in (int, float) or not 0 <= eff_t < math.inf):
                    raise ValueError("因子账本计数无效")
                base["effective_trials"] = round(float(eff_t or cum_t), 4)
                if not isinstance(base.get("last_autopsy_reports"), list):
                    base["last_autopsy_reports"] = []
                return base
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("因子账本损坏，禁止覆盖或从零计数") from exc
        raise ValueError("因子账本结构无效，禁止覆盖或从零计数")

    def get_graveyard(self) -> AutopsyGraveyard:
        with self._lock:
            return AutopsyGraveyard.from_dict(
                self._state.get("ast_graveyard") if isinstance(self._state.get("ast_graveyard"), Mapping) else None
            )

    def _save_ledger(self, *, commit_guard: Callable[[], None] | None = None) -> None:
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(self.ledger_path.with_suffix(".lock")):
            try:
                current = self.ledger_path.read_bytes() if self.ledger_path.exists() else None
                if current != self._loaded:
                    raise RuntimeError("因子账本已变化，请重新读取后再评估")
                atomic_write_json(self.ledger_path, self._state, before_replace=commit_guard)
                self._loaded = self.ledger_path.read_bytes()
            except Exception:
                self._state = self._load_ledger()
                raise

    def check_history(self, end: int, market: str, interval: str) -> None:
        """在构造模型提示或读取上一代候选之前验证可用范围。"""
        with self._lock:
            meta = self._state["last_data_meta"]
            if not self._state["generation"]:
                return
            if meta.get("market") != market or meta.get("interval") != interval:
                raise ValueError("不同市场、周期或来源不明的因子记忆不能混用")
            if not end or end < int(meta["last_is_ts"]):
                raise ValueError("训练时间倒退，禁止继承未来代")

    def get_snapshot(self) -> dict[str, Any]:
        with self._lock:
            overrides = dict(self._state.get("manual_overrides") or {})
            pool_vals = [
                {**dict(v), "manual_override": overrides.get(str(v.get("id") or ""))}
                for v in (self._state.get("pool") or {}).values()
            ]
            tier_order = {"elite": 0, "challenger": 1, "probation": 2, "pruned": 3}
            pool_vals.sort(key=lambda x: (tier_order.get(str(x.get("tier")), 9), -float(x.get("priority_score", -9.0))))
            last_disp = dict(self._state.get("last_dispatch") or {})
            graveyard = AutopsyGraveyard.from_dict(
                self._state.get("ast_graveyard") if isinstance(self._state.get("ast_graveyard"), Mapping) else None
            )
            return {
                "ok": True,
                "generation": int(self._state.get("generation", 0)),
                "updated_utc": str(self._state.get("updated_utc") or ""),
                "budget_allocation": dict(last_disp.get("budget_allocation") or {}),
                "counts": dict(last_disp.get("counts") or {}),
                "dynamic_telemetry": dict(last_disp.get("dynamic_telemetry") or {}),
                "factors": pool_vals,
                "manual_overrides": overrides,
                "incubated_history": list(self._state.get("incubated_history") or [])[-12:],
                "last_dispatch": last_disp,
                "ast_graveyard": graveyard.to_dict(),
                "graveyard_hashes": sorted(graveyard.hashes()),
                "autopsy_reports": list(self._state.get("last_autopsy_reports") or [])[-20:],
                "cumulative_trials": int(self._state.get("cumulative_trials") or 0),
                "effective_trials": float(self._state.get("effective_trials") or 0.0),
            }

    def apply_manual_action(self, factor_id: str, action: str) -> tuple[int, dict[str, Any]]:
        """用户一键手动干预：prune(强制剔除) / revive(复活重测) / pin_elite(置顶精英) / clear(恢复自动)。"""
        fid = str(factor_id or "").strip()
        act = str(action or "").strip().lower()
        if not fid:
            return 400, {"ok": False, "error": "缺少 factor_id"}
        if act not in {"prune", "revive", "pin_elite", "clear"}:
            return 400, {"ok": False, "error": f"不支持的操作: {act}"}

        with self._lock:
            overrides = dict(self._state.get("manual_overrides") or {})
            pool = dict(self._state.get("pool") or {})
            if act == "prune":
                overrides[fid] = "pruned"
                if fid in pool:
                    pool[fid]["tier"] = "pruned"
                    pool[fid]["budget_share_pct"] = 0.0
                    pool[fid]["strategy_weight_pct"] = 0.0
                    pool[fid]["reason_cn"] = "人工一键封杀剔除（0% 算力与权重）"
                    pool[fid]["reason_en"] = "Manually pruned by operator (0% budget & weight)"
            elif act == "pin_elite":
                if (pool.get(fid) or {}).get("unpriced_positions"):
                    return 409, {"ok": False, "error": "该因子有持仓未能估值，请用完整样本复核"}
                overrides[fid] = "elite"
                if fid in pool:
                    pool[fid]["tier"] = "elite"
                    pool[fid]["reason_cn"] = "人工置顶为 Elite 精英核心"
                    pool[fid]["reason_en"] = "Manually pinned to Elite tier"
            elif act in {"revive", "clear"}:
                overrides.pop(fid, None)
                if fid in pool and pool[fid].get("tier") == "pruned":
                    pool[fid]["tier"] = "challenger"
                    pool[fid]["consecutive_bad_rounds"] = 0
                    pool[fid]["reason_cn"] = "已复活进入 Challenger 挑战池，下轮重新体检"
                    pool[fid]["reason_en"] = "Revived to Challenger tier for next-cycle audit"

            self._state["manual_overrides"] = overrides
            self._state["pool"] = pool
            # 同步重算 4 梯队人数与不公平配额，保证人工点击后顶部进度条与统计胶囊即时更新
            tiers_map: dict[str, list[dict[str, Any]]] = {"elite": [], "challenger": [], "probation": [], "pruned": []}
            for item in pool.values():
                t_key = str(item.get("tier") or "probation")
                tiers_map.setdefault(t_key, []).append(item)
            e_b = 65.0 if tiers_map["challenger"] else (85.0 if tiers_map["probation"] else (100.0 if tiers_map["elite"] else 0.0))
            c_b = 25.0 if tiers_map["challenger"] else 0.0
            p_b = max(0.0, 100.0 - e_b - c_b) if tiers_map["probation"] else 0.0
            if not tiers_map["probation"] and tiers_map["challenger"] and tiers_map["elite"]:
                e_b, c_b = 70.0, 30.0
            for _t_name, grp, tot, is_el in (
                ("elite", tiers_map["elite"], e_b, True),
                ("challenger", tiers_map["challenger"], c_b, False),
                ("probation", tiers_map["probation"], p_b, False),
            ):
                if grp and tot > 0:
                    ws = [max(0.15, float(g.get("priority_score", 0.0)) + 1.0) for g in grp]
                    sw = sum(ws) or 1.0
                    for g, w in zip(grp, ws):
                        g["budget_share_pct"] = round(tot * (w / sw), 1)
                        g["strategy_weight_pct"] = round(100.0 * (w / sw), 1) if is_el else 0.0
                else:
                    for g in grp:
                        g["budget_share_pct"] = 0.0
                        g["strategy_weight_pct"] = 0.0
            for g in tiers_map["pruned"]:
                g["budget_share_pct"] = 0.0
                g["strategy_weight_pct"] = 0.0
            last_disp = dict(self._state.get("last_dispatch") or {})
            last_disp["counts"] = {k: len(v) for k, v in tiers_map.items()}
            last_disp["budget_allocation"] = {
                "elite_pct": round(sum(float(x.get("budget_share_pct", 0.0)) for x in tiers_map["elite"]), 1),
                "challenger_pct": round(sum(float(x.get("budget_share_pct", 0.0)) for x in tiers_map["challenger"]), 1),
                "probation_pct": round(sum(float(x.get("budget_share_pct", 0.0)) for x in tiers_map["probation"]), 1),
                "pruned_pct": 0.0,
            }
            self._state["last_dispatch"] = last_disp
            self._state["updated_utc"] = _utc_now_iso()
            self._save_ledger()
            return 200, {"ok": True, "factor_id": fid, "action": act, "snapshot": self.get_snapshot()}

    def run_asymmetric_cycle(
        self,
        anchor_bars: Sequence[dict[str, Any]],
        *,
        saved_factors: Sequence[dict[str, Any]] | None = None,
        extra_candidate_blueprints: Sequence[dict[str, str]] | None = None,
        forward_horizon: int = 4,
        interval: str = "15m",
        allow_incubation: bool = True,
        max_incubate: int = 2,
        current_regime: str = "range",
        panel: Mapping[str, Sequence[dict[str, Any]]] | None = None,
        force_step: bool = False,
        discount_gamma: float = 0.90,
        market: str | None = None,
        regime_seq_is: Sequence[str] | None = None,
        fee_bps: float = 5.0,
        max_autopsy_repairs: int = 2,
        training_only: bool = False,
        trial_budget: int | None = None,
        persist_memory: bool = True,
        charge_trials: Callable[[float], None] | None = None,
        commit_guard: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """动态不公平调度 2.0（Bounded Dynamic）：2D 面板正交残差门 + AST 墓地 0 算力拦截 + 样本内法医尸检修复。"""
        pending = 0.0

        def count_trial(cost: float = 1.0) -> float:
            nonlocal pending
            if commit_guard is not None:
                commit_guard()
            pending += cost
            return pending

        def settle_trials() -> float:
            # 总账回调可能已经落盘才报错，不能在清理时再扣一次。
            nonlocal pending
            spent, pending = pending, 0.0
            if charge_trials is not None:
                charge_trials(spent)
            return spent

        try:
            return self._evaluate_cycle(
                anchor_bars, saved_factors=saved_factors, extra_candidate_blueprints=extra_candidate_blueprints,
                forward_horizon=forward_horizon, interval=interval, allow_incubation=allow_incubation,
                max_incubate=max_incubate, current_regime=current_regime, panel=panel, force_step=force_step,
                discount_gamma=discount_gamma, market=market, regime_seq_is=regime_seq_is, fee_bps=fee_bps,
                max_autopsy_repairs=max_autopsy_repairs, training_only=training_only, trial_budget=trial_budget,
                persist_memory=persist_memory, count_trial=count_trial, settle_trials=settle_trials,
                commit_guard=commit_guard,
            )
        finally:
            # 评估中断时仅补记消耗。总账回调必须在因子锁外执行，失败的草稿不得继承。
            if pending:
                spent = settle_trials()
                with self._lock:
                    self._state["cumulative_trials"] += int(round(spent))
                    self._state["effective_trials"] = round(self._state["effective_trials"] + spent, 4)
                    self._save_ledger()

    def _evaluate_cycle(
        self, anchor_bars, *, saved_factors, extra_candidate_blueprints, forward_horizon, interval,
        allow_incubation, max_incubate, current_regime, panel, force_step, discount_gamma, market,
        regime_seq_is, fee_bps, max_autopsy_repairs, training_only, trial_budget, persist_memory,
        count_trial, settle_trials, commit_guard,
    ):
        n_total = len(anchor_bars)
        if n_total < 80:
            return {
                "ok": False,
                "error": f"不公平调度至少需要 80 根 K 线，当前仅 {n_total} 根",
                "elite_factors": [],
                "tiers": {"elite": [], "challenger": [], "probation": [], "pruned": []},
            }

        reg_key = str(current_regime or "range").strip().lower()
        if reg_key not in {"trend_up", "trend_down", "range", "high_vol"}:
            reg_key = "range"
        gamma = max(0.75, min(0.98, float(discount_gamma)))
        resolved_market = _infer_panel_market(panel, market)
        is_crypto_dom = is_crypto_market(resolved_market)
        eval_is_mocked = evaluate_factor_expression is not _ORIG_EVALUATE_FACTOR_EXPRESSION

        # 铁律 1：严格切分前 80% 样本内用于打分/淘汰/孵化，绝对禁止触碰最后 20% OOS 盲测集！
        split_idx = n_total if training_only else max(65, int(n_total * 0.80))
        is_bars = list(anchor_bars[:split_idx])
        if training_only:
            stamps = [_bar_ts(b) for b in is_bars]
            if any(t is None for t in stamps) or any(a >= b for a, b in zip(stamps, stamps[1:])):
                raise ValueError("训练时间轴缺失、乱序或重复")
        extracted_is = extract_microstructure_features(is_bars)
        fields_is = extracted_is["fields"]
        last_ts_now = _bar_last_ts(is_bars)

        # P1：准备多标的池样本内切片（严格按锚定标的 IS 截止时间戳截断防跨标的 OOS 泄漏）
        anchor_is_cutoff_ts = _bar_ts(is_bars[-1]) if is_bars else None
        panel_is_all: list[tuple[str, list[dict[str, Any]]]] = []
        if panel and isinstance(panel, Mapping):
            for sym_k, s_bars in panel.items():
                if not s_bars:
                    continue
                if anchor_is_cutoff_ts is not None:
                    has_ts = any(_bar_ts(b) is not None for b in s_bars[:5])
                    if has_ts:
                        sub_is = [
                            b for b in s_bars
                            if (_bar_ts(b) is not None and int(_bar_ts(b) or 0) <= anchor_is_cutoff_ts)
                        ]
                    else:
                        sub_is = list(s_bars[: min(len(s_bars), split_idx)])
                else:
                    sub_is = list(s_bars[: min(len(s_bars), split_idx)])
                if len(sub_is) < 65:
                    continue
                panel_is_all.append((str(sym_k), sub_is))
                if len(panel_is_all) >= 36:
                    break
        panel_is_slices = panel_is_all[:6]
        panel_assets_checked = max(1, len(panel_is_all))

        # 资产数 >= 3 时构建严格因果 2D PanelFeatureBundle 与停牌屏蔽前向收益矩阵
        panel_bundle: PanelFeatureBundle | None = None
        fwd_ret_is: np.ndarray | None = None
        raw_1bar_ret_is: np.ndarray | None = None
        panel_2d_ready = False
        if len(panel_is_all) >= 3:
            try:
                panel_bundle = build_aligned_feature_panel(
                    {sym_k: sub_is for sym_k, sub_is in panel_is_all},
                    market=resolved_market,
                    interval=interval,
                )
                fwd_ret_is, raw_1bar_ret_is = _compute_panel_forward_returns(panel_bundle, forward_horizon)
                panel_2d_ready = bool(len(panel_bundle.symbols) >= 4 and not eval_is_mocked)
            except Exception:
                panel_bundle = None
                fwd_ret_is = None
                raw_1bar_ret_is = None
                panel_2d_ready = False

        with self._lock:
            self.check_history(last_ts_now, resolved_market, interval)
            revision = self._loaded
            gen_prev = int(self._state.get("generation", 0))
            prev_pool: dict[str, dict[str, Any]] = dict(self._state.get("pool") or {})
            overrides: dict[str, str] = dict(self._state.get("manual_overrides") or {})
            prev_meta: dict[str, Any] = dict(self._state.get("last_data_meta") or {})
            prev_cum_trials = int(self._state.get("cumulative_trials") or 0)
            prev_eff_trials = float(self._state.get("effective_trials") or prev_cum_trials)
            graveyard = AutopsyGraveyard.from_dict(
                self._state.get("ast_graveyard") if isinstance(self._state.get("ast_graveyard"), Mapping) else None
            )

        # P0-3：数据增量门控（防止 24h 空转把同一段历史反复嚼烂、导致 UCB 过早僵化）
        prev_ts = int(prev_meta.get("last_is_ts") or 0)
        inputs = [resolved_market, interval, is_bars, panel_is_all, reg_key, forward_horizon,
                  saved_factors, extra_candidate_blueprints, overrides, allow_incubation, max_incubate,
                  gamma, fee_bps, max_autopsy_repairs, list(regime_seq_is[:split_idx]) if regime_seq_is is not None else None]
        signature = hashlib.sha256(json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if trial_budget is not None:
            if trial_budget < 0 or not training_only:
                raise ValueError("限额必须非负且只能使用截断的训练数据")
            if gen_prev and last_ts_now <= prev_ts:
                raise ValueError("跨代训练时间必须严格向前")
        if not force_step and trial_budget is None and prev_meta.get("signature") == signature:
            out = copy.deepcopy(self.get_snapshot())
            out.update(round_trials_evaluated=0, autopsy_additional_trials_cost=0, newly_incubated=[],
                       pruned_this_round=[], autopsy_repaired=[], elite_factors=out["last_dispatch"]["elite_factors"],
                       graveyard_blocked_count=0, graveyard_blocked_formulas=[])
            out["dynamic_telemetry"].update(data_delta_status="stale_window", round_trials_evaluated=0,
                                             generation_advanced=False)
            return out
        prev_len = int(prev_meta.get("is_len") or 0)
        prev_reg = str(prev_meta.get("regime") or "")
        bar_delta = abs(split_idx - prev_len)
        ts_moved = (last_ts_now != prev_ts)
        regime_shifted = bool(prev_reg and prev_reg != reg_key)
        if gen_prev == 0:
            should_advance = True
            data_delta_status = "init"
        elif force_step:
            should_advance = True
            data_delta_status = "forced"
        elif regime_shifted:
            should_advance = True
            data_delta_status = "regime_shift"
        elif ts_moved and (bar_delta >= 4 or (prev_ts > 0 and last_ts_now > prev_ts)):
            should_advance = True
            data_delta_status = "advanced"
        else:
            should_advance = False
            data_delta_status = "stale_window"

        gen_now = (gen_prev + 1) if should_advance else gen_prev
        allow_inc_effective = bool(allow_incubation and should_advance)

        # 1. 汇集候选因子字典（预设 + 已保存 + 历史存活孵化因子）
        cand_map: dict[str, dict[str, Any]] = {}
        for p in PRESET_FACTORS:
            fid = str(p["id"])
            cand_map[fid] = {
                "id": fid,
                "name_cn": str(p["name_cn"]),
                "name_en": str(p["name_en"]),
                "formula": str(p["formula"]),
                "category": str(p.get("category") or "general"),
                "origin": "preset",
                "regime_slot": _classify_regime_slot(fid, str(p["formula"]), str(p.get("category") or "")),
            }
        for fid, rec in prev_pool.items():
            if fid not in cand_map and rec.get("formula"):
                cand_map[fid] = {
                    "id": fid,
                    "name_cn": str(rec.get("name_cn") or fid),
                    "name_en": str(rec.get("name_en") or fid),
                    "formula": str(rec["formula"]),
                    "category": str(rec.get("category") or "incubated"),
                    "origin": str(rec.get("origin") or "ai_incubated"),
                    "regime_slot": str(rec.get("regime_slot") or _classify_regime_slot(fid, str(rec["formula"]), str(rec.get("category") or ""))),
                }
        for sf in (saved_factors or []):
            formula = str(sf.get("formula") or "").strip()
            if not formula:
                continue
            if any(c["formula"] == formula for c in cand_map.values()):
                continue
            sid = f"saved_{str(sf.get('id') or len(cand_map))[:16]}"
            cand_map[sid] = {
                "id": sid,
                "name_cn": str(sf.get("name") or formula[:24]),
                "name_en": str(sf.get("name") or formula[:24]),
                "formula": formula,
                "category": "user_saved",
                "origin": "user_saved",
                "regime_slot": _classify_regime_slot(sid, formula, "user_saved"),
            }

        # 2. 对所有非手动封杀、未命中 AST 墓地的候选因子做 80% 样本内 2D 面板优先联合体检
        evaluated: list[dict[str, Any]] = []
        raw_series_map: dict[str, np.ndarray] = {}
        panel_mat_map: dict[str, np.ndarray] = {}
        round_trials_evaluated = 0.0
        autopsy_additional_trials_cost = 0.0
        graveyard_blocked_count = 0
        graveyard_blocked_formulas: list[str] = []

        for fid, meta in cand_map.items():
            if trial_budget is not None and round_trials_evaluated >= trial_budget:
                break
            prev_rec = prev_pool.get(fid) or {}
            prev_visits = int(prev_rec.get("visits", 0))
            prev_eff_visits = float(prev_rec.get("eff_visits", float(prev_visits)))
            prev_ema_eff = prev_rec.get("ema_eff")
            prev_bad = int(prev_rec.get("consecutive_bad_rounds", 0))
            forced = overrides.get(fid)
            formula_str = str(meta["formula"]).strip()
            canon_h = canonical_ast_hash(formula_str)

            # 0 算力 AST 墓地硬拦截：命中 TRUE_NULL_NOISE 同构拓扑直接跳过评估，不计试验消耗
            if forced != "elite" and graveyard.is_buried(formula_str):
                graveyard_blocked_count += 1
                graveyard_blocked_formulas.append(formula_str)
                evaluated.append({
                    **meta,
                    "canonical_hash": canon_h,
                    "visits": prev_visits,
                    "eff_visits": round(prev_eff_visits * (gamma if should_advance else 1.0), 3),
                    "ema_eff": float(prev_ema_eff) if prev_ema_eff is not None else -0.5,
                    "consecutive_bad_rounds": max(prev_bad, 2),
                    "is_rank_ic": float(prev_rec.get("is_rank_ic", 0.0)),
                    "is_rank_icir": float(prev_rec.get("is_rank_icir", 0.0)),
                    "neff_t_stat": float(prev_rec.get("neff_t_stat", 0.0)),
                    "is_eff": -0.5,
                    "psi_median": float(prev_rec.get("psi_median", 0.0)),
                    "half_life_bars": float(prev_rec.get("half_life_bars", 0.0)),
                    "panel_sign_consistency": float(prev_rec.get("panel_sign_consistency", 0.5)),
                    "panel_assets_checked": int(prev_rec.get("panel_assets_checked", panel_assets_checked)),
                    "panel_orthogonality": _serialize_panel_orthogonality(
                        None,
                        panel_assets=panel_assets_checked,
                        mode="graveyard_blocked",
                        reason=f"AST graveyard hit #{canon_h}",
                    ),
                    "graveyard_blocked": True,
                    "dormant_protected": False,
                    "max_corr_to_elite": float(prev_rec.get("max_corr_to_elite", 0.0)),
                    "priority_score": -9.5,
                    "tier": "pruned",
                    "skipped_saved_compute": True,
                    "direction": str(prev_rec.get("direction") or "positive"),
                    "reason_cn": f"命中 AST 纯噪声同构墓地 (#{canon_h})，0 算力拦截",
                    "reason_en": f"Blocked by AST graveyard (#{canon_h}) with 0 compute",
                })
                continue

            # 若上一轮已自动淘汰且未被人工复活，不公平调度直接跳过节省算力（体制跳变或每 6 代允许抽检 1 次防误杀）
            skip_pruned = (
                forced == "pruned"
                or (
                    prev_rec.get("tier") == "pruned"
                    and forced != "elite"
                    and (not regime_shifted)
                    and (gen_now % 6 != 0)
                )
            )
            if skip_pruned:
                evaluated.append({
                    **meta,
                    "canonical_hash": canon_h,
                    "visits": prev_visits,
                    "eff_visits": round(prev_eff_visits * (gamma if should_advance else 1.0), 3),
                    "ema_eff": float(prev_ema_eff) if prev_ema_eff is not None else float(prev_rec.get("is_eff", -0.1)),
                    "consecutive_bad_rounds": prev_bad,
                    "is_rank_ic": float(prev_rec.get("is_rank_ic", 0.0)),
                    "is_rank_icir": float(prev_rec.get("is_rank_icir", 0.0)),
                    "neff_t_stat": float(prev_rec.get("neff_t_stat", 0.0)),
                    "is_eff": float(prev_rec.get("is_eff", -0.1)),
                    "psi_median": float(prev_rec.get("psi_median", 0.0)),
                    "half_life_bars": float(prev_rec.get("half_life_bars", 0.0)),
                    "panel_sign_consistency": float(prev_rec.get("panel_sign_consistency", 1.0)),
                    "panel_assets_checked": int(prev_rec.get("panel_assets_checked", 1)),
                    "panel_orthogonality": dict(prev_rec.get("panel_orthogonality") or _serialize_panel_orthogonality(
                        None,
                        panel_assets=int(prev_rec.get("panel_assets_checked", 1)),
                        mode="skipped_pruned",
                    )),
                    "graveyard_blocked": bool(prev_rec.get("graveyard_blocked", False)),
                    "dormant_protected": False,
                    "max_corr_to_elite": float(prev_rec.get("max_corr_to_elite", 0.0)),
                    "priority_score": -9.0,
                    "tier": "pruned",
                    "skipped_saved_compute": True,
                    "direction": str(prev_rec.get("direction") or "positive"),
                    "reason_cn": str(prev_rec.get("reason_cn") or "已被不公平调度移入冷宫（0% 算力跳过）"),
                    "reason_en": str(prev_rec.get("reason_en") or "Pruned from compute pool (0% budget skipped)"),
                })
                continue

            # 实际进入评估：严格 1:1 实计入本轮试验预算
            round_trials_evaluated = count_trial()

            # 2A) 资产数 >= 3 时优先执行真 2D 面板因子求值
            f_mat_2d: np.ndarray | None = None
            base_ortho_2d: dict[str, Any] | None = None
            panel_eval_err = ""
            if panel_bundle is not None and fwd_ret_is is not None:
                try:
                    f_mat_2d = compile_and_eval_panel_factor(formula_str, panel_bundle)
                    panel_mat_map[fid] = f_mat_2d
                    base_ortho_2d = evaluate_panel_orthogonality_and_ic(
                        f_mat_2d,
                        [],
                        fwd_ret_is,
                        tradable_mask=panel_bundle.tradable_mask,
                        horizon=forward_horizon,
                        max_abs_corr=_PANEL_MAX_ABS_CORR_LIMIT,
                        min_resid_hac_t=_PANEL_MIN_RESID_HAC_T,
                    )
                except Exception as exc:  # noqa: BLE001
                    panel_eval_err = str(exc)
                    f_mat_2d = None
                    base_ortho_2d = None

            use_2d_primary = bool(
                panel_2d_ready
                and f_mat_2d is not None
                and base_ortho_2d is not None
                and int(base_ortho_2d.get("n_valid_ic_obs", 0)) >= 10
            )

            if use_2d_primary and panel_bundle is not None and f_mat_2d is not None and base_ortho_2d is not None and fwd_ret_is is not None:
                # 真 2D 面板横截面评估主路径（同时兼容仅 2D 可用的跨模态字段与横截面算子）
                try:
                    raw_series_map[fid] = compile_and_eval_factor(formula_str, fields_is)
                except Exception:
                    raw_series_map[fid] = _safe_row_nanmean(f_mat_2d)

                psi_med, hl = _panel_distribution_audit(f_mat_2d, panel_bundle.tradable_mask)
                ric = float(base_ortho_2d.get("gross_ic_mean", 0.0))
                gross_hac_t = float(base_ortho_2d.get("gross_hac_t", 0.0))
                eff_neff = abs(gross_hac_t)

                ic_ser = np.asarray(base_ortho_2d.get("ic_series"), dtype=np.float64)
                eff_end = int(base_ortho_2d.get("effective_eval_end", ic_ser.size))
                ic_fin = ic_ser[:eff_end][np.isfinite(ic_ser[:eff_end])]
                ic_sd = float(np.std(ic_fin, ddof=0)) if ic_fin.size >= 4 else 0.0
                ricir = (ric / ic_sd) if ic_sd > 1e-12 else 0.0
                eff_ricir = abs(ricir)

                # 跨资产同向一致率（基于 2D 因子与前向收益各列 Spearman 方向）
                asset_ics: list[float] = []
                for j_a in range(f_mat_2d.shape[1]):
                    col_f = f_mat_2d[:eff_end, j_a]
                    col_r = fwd_ret_is[:eff_end, j_a]
                    if int(np.sum(np.isfinite(col_f) & np.isfinite(col_r))) >= 20:
                        asset_ics.append(_safe_spearman(col_f, col_r))
                if len(asset_ics) >= 2:
                    pos_n = sum(1 for v in asset_ics if v >= 0.0)
                    neg_n = len(asset_ics) - pos_n
                    panel_sign_consistency = round(max(pos_n, neg_n) / len(asset_ics), 3)
                else:
                    panel_sign_consistency = 1.0
                checked_cnt = len(panel_bundle.symbols)

                churn_pen = 0.25 if hl < 1.3 else (0.08 if hl < 2.2 else 0.0)
                panel_pen = 0.18 if (checked_cnt >= 3 and panel_sign_consistency < 0.55) else 0.0
                is_eff = (
                    0.50 * min(2.0, eff_ricir)
                    + 0.50 * min(2.5, eff_neff / 2.0)
                    - churn_pen
                    - panel_pen
                )
                eff_visits_now = (gamma * prev_eff_visits + 1.0) if should_advance else max(1.0, prev_eff_visits)
                ema_eff_now = is_eff if prev_ema_eff is None else (0.65 * is_eff + 0.35 * float(prev_ema_eff))
                visits_now = prev_visits + (1 if should_advance else 0)
                is_bad_signal = (eff_neff < 1.0) or psi_med >= 0.25
                bad_now = (prev_bad + (1 if should_advance else 0)) if is_bad_signal else 0
                evaluated.append({
                    **meta,
                    "canonical_hash": canon_h,
                    "visits": visits_now,
                    "eff_visits": round(eff_visits_now, 3),
                    "ema_eff": round(ema_eff_now, 4),
                    "consecutive_bad_rounds": bad_now,
                    "is_rank_ic": round(ric, 4),
                    "is_rank_icir": round(ricir, 3),
                    "neff_t_stat": round(eff_neff, 2),
                    "is_eff": round(is_eff, 4),
                    "psi_median": round(psi_med, 4),
                    "half_life_bars": round(hl, 2),
                    "panel_sign_consistency": panel_sign_consistency,
                    "panel_assets_checked": checked_cnt,
                    "panel_orthogonality": _serialize_panel_orthogonality(
                        base_ortho_2d,
                        panel_assets=checked_cnt,
                        mode="2d_panel",
                    ),
                    "graveyard_blocked": False,
                    "dormant_protected": False,
                    "max_corr_to_elite": 0.0,
                    "priority_score": 0.0,
                    "tier": "challenger",
                    "skipped_saved_compute": False,
                    "direction": "positive" if ric >= 0.0 else "negative",
                    "reason_cn": "",
                    "reason_en": "",
                })
                continue

            # 2B) 1D 评估路径（单标的 / <4 资产 / 外部单测桩 / 缺失 2D 专属字段如 buy_notional_duration 回退）
            ev = evaluate_factor_expression(
                is_bars,
                formula_str,
                forward_horizon=forward_horizon,
                interval=interval,
                include_hmm=False,
                include_correlation_profile=False,
            )
            if not ev.get("ok"):
                err_msg = panel_eval_err or str(ev.get("error", ""))
                evaluated.append({
                    **meta,
                    "canonical_hash": canon_h,
                    "visits": prev_visits + (1 if should_advance else 0),
                    "eff_visits": round(prev_eff_visits * gamma + (1.0 if should_advance else 0.0), 3),
                    "ema_eff": -0.5,
                    "consecutive_bad_rounds": prev_bad + (1 if should_advance else 0),
                    "is_rank_ic": 0.0,
                    "is_rank_icir": 0.0,
                    "neff_t_stat": 0.0,
                    "is_eff": -0.5,
                    "psi_median": 1.0,
                    "half_life_bars": 0.0,
                    "panel_sign_consistency": 0.5,
                    "panel_assets_checked": 1,
                    "panel_orthogonality": _serialize_panel_orthogonality(
                        None,
                        panel_assets=panel_assets_checked,
                        mode="eval_failed",
                        reason=err_msg[:160],
                    ),
                    "graveyard_blocked": False,
                    "dormant_protected": False,
                    "max_corr_to_elite": 0.0,
                    "priority_score": -5.0,
                    "tier": "pruned",
                    "skipped_saved_compute": False,
                    "direction": "positive",
                    "reason_cn": f"编译或样本检验失败：{err_msg}",
                    "reason_en": f"Evaluation failed: {err_msg}",
                })
                continue

            try:
                raw_series_map[fid] = compile_and_eval_factor(formula_str, fields_is)
            except Exception:
                pass

            m = ev.get("metrics") or {}
            dist = ev.get("distribution_audit") or {}
            psi_med = float((dist.get("psi") or {}).get("psi_median", 0.0))
            hl = float((dist.get("persistence") or {}).get("half_life_bars", 0.0))
            ric = float(m.get("rank_ic", 0.0))
            ricir = float(m.get("rank_icir", 0.0))
            neff_t = float(m.get("neff_t_stat", 0.0))
            spread_bps = float(m.get("top_bottom_spread_bps", 0.0))

            # P1：多标的池横截面聚合体检（消除单币偶然性偏差）
            panel_sign_consistency = 1.0
            checked_cnt = 1
            eff_ricir = abs(ricir)
            eff_neff = abs(neff_t)
            if len(panel_is_slices) >= 2:
                ic_vals: list[float] = []
                icir_vals: list[float] = []
                neff_vals: list[float] = []
                for _sym, s_is_bars in panel_is_slices:
                    if len(s_is_bars) == len(is_bars) and s_is_bars[0] == is_bars[0] and s_is_bars[-1] == is_bars[-1]:
                        ic_vals.append(ric)
                        icir_vals.append(ricir)
                        neff_vals.append(abs(neff_t))
                        continue
                    ev_s = evaluate_factor_expression(
                        s_is_bars,
                        formula_str,
                        forward_horizon=forward_horizon,
                        interval=interval,
                        include_hmm=False,
                        include_correlation_profile=False,
                    )
                    if ev_s.get("ok"):
                        ms = ev_s.get("metrics") or {}
                        ic_vals.append(float(ms.get("rank_ic", 0.0)))
                        icir_vals.append(float(ms.get("rank_icir", 0.0)))
                        neff_vals.append(abs(float(ms.get("neff_t_stat", 0.0))))
                if len(ic_vals) >= 2:
                    checked_cnt = len(ic_vals)
                    pos_n = sum(1 for v in ic_vals if v >= 0.0)
                    neg_n = len(ic_vals) - pos_n
                    panel_sign_consistency = round(max(pos_n, neg_n) / len(ic_vals), 3)
                    med_icir = float(np.median([abs(v) for v in icir_vals]))
                    med_neff = float(np.median(neff_vals))
                    eff_ricir = 0.65 * med_icir + 0.35 * abs(ricir)
                    eff_neff = 0.65 * med_neff + 0.35 * abs(neff_t)
                    ricir = round(float(np.median(icir_vals)), 3)
                    ric = round(float(np.median(ic_vals)), 4)

            # 扣摩擦 + 跨标的同向一致率惩罚
            churn_pen = 0.25 if hl < 1.3 else (0.08 if hl < 2.2 else 0.0)
            panel_pen = 0.22 if (checked_cnt >= 3 and panel_sign_consistency < 0.58) else 0.0
            is_eff = (
                0.55 * min(2.0, eff_ricir)
                + 0.30 * min(2.5, eff_neff / 2.0)
                + 0.15 * max(-0.5, min(1.0, spread_bps / 25.0))
                - churn_pen
                - panel_pen
            )
            # 非平稳折扣遗忘（Discounted EMA Efficiency & Effective Visits）
            eff_visits_now = (gamma * prev_eff_visits + 1.0) if should_advance else max(1.0, prev_eff_visits)
            ema_eff_now = is_eff if prev_ema_eff is None else (0.65 * is_eff + 0.35 * float(prev_ema_eff))
            visits_now = prev_visits + (1 if should_advance else 0)

            is_bad_signal = (abs(ricir) < 0.12 and eff_neff < 0.9) or psi_med >= 0.25
            bad_now = (prev_bad + (1 if should_advance else 0)) if is_bad_signal else 0
            ortho_meta = _serialize_panel_orthogonality(
                base_ortho_2d,
                panel_assets=len(panel_bundle.symbols) if panel_bundle is not None else checked_cnt,
                mode=("2d_panel_n3" if (panel_bundle is not None and base_ortho_2d is not None) else "1d_fallback"),
                reason=panel_eval_err[:120] if panel_eval_err else "",
            )
            evaluated.append({
                **meta,
                "canonical_hash": canon_h,
                "visits": visits_now,
                "eff_visits": round(eff_visits_now, 3),
                "ema_eff": round(ema_eff_now, 4),
                "consecutive_bad_rounds": bad_now,
                "is_rank_ic": round(ric, 4),
                "is_rank_icir": round(ricir, 3),
                "neff_t_stat": round(eff_neff, 2),
                "is_eff": round(is_eff, 4),
                "psi_median": round(psi_med, 4),
                "half_life_bars": round(hl, 2),
                "panel_sign_consistency": panel_sign_consistency,
                "panel_assets_checked": checked_cnt,
                "panel_orthogonality": ortho_meta,
                "graveyard_blocked": False,
                "dormant_protected": False,
                "max_corr_to_elite": 0.0,
                "priority_score": 0.0,
                "tier": "challenger",
                "skipped_saved_compute": False,
                "direction": (
                    ("positive" if ric >= 0.0 else "negative")
                    if checked_cnt >= 2
                    else str(ev.get("direction") or ("positive" if ric >= 0.0 else "negative"))
                ),
                "reason_cn": "",
                "reason_en": "",
            })

        # P0-1：体制条件保底（仅保护非活跃体制槽中 PSI < 0.20 的 Top 2 预设因子，防止牛市误杀震荡救命因子）
        active_items = [x for x in evaluated if not x.get("skipped_saved_compute") and x.get("tier") != "pruned"]
        is_trend_regime = reg_key in {"trend_up", "trend_down"}
        inactive_slot = "defensive" if is_trend_regime else "trend"
        dormant_pool = [
            x for x in active_items
            if x.get("regime_slot") == inactive_slot
            and float(x.get("psi_median", 1.0)) < 0.20
            and str(x.get("origin") or "preset") == "preset"
        ]
        dormant_pool.sort(key=lambda x: float(x.get("ema_eff", 0.0)) - float(x.get("psi_median", 0.0)), reverse=True)
        protected_ids = {x["id"] for x in dormant_pool[:2]}
        for x in active_items:
            if x["id"] in protected_ids:
                x["dormant_protected"] = True

        # 3. 体制顺风加权 + 折扣 UCB1 + 贪心滞后池化正交残差排序
        total_eff_visits = sum(float(x.get("eff_visits", 1.0)) for x in active_items) + 2.0

        def _regime_bonus(slot: str) -> float:
            if is_trend_regime:
                return 0.18 if slot == "trend" else 0.0
            if slot == "defensive":
                return 0.25
            if slot == "trend":
                return -0.08
            return 0.05

        active_items.sort(
            key=lambda x: (
                1 if overrides.get(x["id"]) == "elite" else 0,
                float(x["ema_eff"])
                + _regime_bonus(str(x.get("regime_slot") or "universal"))
                - 1.5 * float(x["psi_median"])
                + 0.35 * math.sqrt(math.log(total_eff_visits) / (float(x.get("eff_visits", 1.0)) + 1.0)),
            ),
            reverse=True,
        )

        elite_ids: list[str] = []
        elite_mats: list[np.ndarray] = []
        pruned_this_round: list[str] = []
        pre_autopsy_cache: dict[str, dict[str, Any]] = {}
        periods = _bars_per_year(interval, resolved_market)

        def unpriced_positions(mat: np.ndarray) -> int:
            if panel_bundle is None or raw_1bar_ret_is is None:
                return 0
            end = max(0, len(mat) - max(1, int(forward_horizon)))
            return _long_short_path(mat[:end], panel_bundle.tradable_mask[:end], raw_1bar_ret_is[:end])[2]

        reg_seq_pre_arr: np.ndarray | None = None
        if panel_bundle is not None and regime_seq_is is not None:
            t_p_pre = int(panel_bundle.fields["close"].shape[0])
            if len(regime_seq_is) >= t_p_pre:
                reg_seq_pre_arr = np.asarray(list(regime_seq_is)[:t_p_pre], dtype=object)
        for item in active_items:
            fid = item["id"]
            forced = overrides.get(fid)
            slot = str(item.get("regime_slot") or "universal")
            max_corr = 0.0
            ortho_eval_2d: dict[str, Any] | None = None
            enforce_2d_ortho_gate = False

            if panel_bundle is not None and fwd_ret_is is not None and fid in panel_mat_map:
                try:
                    ortho_eval_2d = evaluate_panel_orthogonality_and_ic(
                        panel_mat_map[fid],
                        elite_mats,
                        fwd_ret_is,
                        tradable_mask=panel_bundle.tradable_mask,
                        horizon=forward_horizon,
                        max_abs_corr=_PANEL_MAX_ABS_CORR_LIMIT,
                        min_resid_hac_t=_PANEL_MIN_RESID_HAC_T,
                    )
                    n_valid_2d = int(ortho_eval_2d.get("n_valid_ic_obs", 0))
                    enforce_2d_ortho_gate = bool(panel_2d_ready and n_valid_2d >= 10)
                    item["panel_orthogonality"] = _serialize_panel_orthogonality(
                        ortho_eval_2d,
                        panel_assets=len(panel_bundle.symbols),
                        mode=("2d_panel" if enforce_2d_ortho_gate else "2d_panel_low_obs"),
                    )
                    if elite_mats and enforce_2d_ortho_gate:
                        max_corr = float(ortho_eval_2d.get("max_abs_corr", 0.0))
                except Exception:
                    ortho_eval_2d = None
                    enforce_2d_ortho_gate = False

            if not (enforce_2d_ortho_gate and elite_mats):
                s_cur = raw_series_map.get(fid)
                if s_cur is not None and elite_ids:
                    for eid in elite_ids:
                        s_e = raw_series_map.get(eid)
                        if s_e is not None:
                            c = abs(_safe_spearman(s_cur, s_e))
                            if c > max_corr:
                                max_corr = c
            item["max_corr_to_elite"] = round(max_corr, 4)

            ucb_bonus = 0.35 * math.sqrt(math.log(total_eff_visits) / (float(item.get("eff_visits", 1.0)) + 1.0))
            reg_b = _regime_bonus(slot)
            prio = float(item["ema_eff"]) + reg_b - 1.5 * float(item["psi_median"]) - 0.8 * max_corr + ucb_bonus
            item["priority_score"] = round(prio, 4)

            ortho_corr_blocked = bool(
                enforce_2d_ortho_gate
                and ortho_eval_2d is not None
                and elite_mats
                and float(ortho_eval_2d.get("max_abs_corr", 0.0)) >= _PANEL_MAX_ABS_CORR_LIMIT
            )
            ortho_resid_t_val = float(ortho_eval_2d.get("resid_hac_t", 0.0)) if ortho_eval_2d is not None else 0.0
            ortho_passed_2d = bool(
                enforce_2d_ortho_gate
                and ortho_eval_2d is not None
                and bool(ortho_eval_2d.get("orthogonal_passed", False))
                and (not ortho_corr_blocked)
                and abs(ortho_resid_t_val) >= _PANEL_MIN_RESID_HAC_T
            )
            # 2D 面板模式下缺失 2D 评估的因子亦不允许绕过正交残差门晋升 elite
            missing_2d_in_panel_mode = bool(panel_2d_ready and not enforce_2d_ortho_gate)

            unpriced = unpriced_positions(panel_mat_map[fid]) if fid in panel_mat_map else 0
            friction_killed_pre = False
            if (
                enforce_2d_ortho_gate
                and not unpriced
                and len(elite_ids) < 3
                and item["psi_median"] < 0.18
                and ortho_passed_2d
                and panel_bundle is not None
                and fwd_ret_is is not None
                and fid in panel_mat_map
            ):
                try:
                    pre_aut = diagnose_factor_autopsy(
                        item["formula"],
                        panel_mat_map[fid],
                        fwd_ret_is,
                        raw_1bar_ret_is=raw_1bar_ret_is,
                        regime_seq_is=reg_seq_pre_arr,
                        tradable_mask_is=panel_bundle.tradable_mask,
                        periods_per_year=periods,
                        fee_bps=float(fee_bps),
                        horizon=forward_horizon,
                    )
                    pre_autopsy_cache[fid] = pre_aut
                    if pre_aut.get("cause") == "FRICTION_KILLED":
                        friction_killed_pre = True
                except Exception:
                    friction_killed_pre = False

            if unpriced:
                item["unpriced_positions"] = unpriced
                item["tier"] = "challenger"
                item["reason_cn"] = "非零持仓缺少后续估值，暂停晋级"
                item["reason_en"] = "INCOMPLETE_MARKS"
            elif forced == "elite":
                item["tier"] = "elite"
                item["reason_cn"] = "人工置顶 Elite 精英（享受核心权重倾斜）"
                item["reason_en"] = "Operator-pinned Elite factor"
                elite_ids.append(fid)
                if fid in panel_mat_map:
                    elite_mats.append(panel_mat_map[fid])
            elif item["psi_median"] >= 0.25:
                item["tier"] = "pruned"
                item["reason_cn"] = f"跨期分布严重漂移 (PSI {item['psi_median']:.3f} ≥ 0.25)，自动剔除"
                item["reason_en"] = f"Severe distribution drift (PSI {item['psi_median']:.3f} >= 0.25), pruned"
                pruned_this_round.append(fid)
            elif ortho_corr_blocked:
                item["tier"] = "pruned"
                item["reason_cn"] = (
                    f"2D 面板正交残差门拦截：与精英池高度共线 (|ρ|={max_corr:.2f} ≥ {_PANEL_MAX_ABS_CORR_LIMIT:.2f})"
                )
                item["reason_en"] = (
                    f"Blocked by 2D panel orthogonality gate (|r|={max_corr:.2f} >= {_PANEL_MAX_ABS_CORR_LIMIT:.2f})"
                )
                pruned_this_round.append(fid)
            elif max_corr >= 0.72 and len(elite_ids) >= 1:
                item["tier"] = "pruned"
                item["reason_cn"] = f"与精英因子高度共线冗余 (|ρ|={max_corr:.2f} ≥ 0.72)，剥夺算力"
                item["reason_en"] = f"Redundant with Elite factor (|r|={max_corr:.2f} >= 0.72), pruned"
                pruned_this_round.append(fid)
            elif item["consecutive_bad_rounds"] >= 2 and item["is_eff"] <= 0.12 and not item.get("dormant_protected"):
                item["tier"] = "pruned"
                item["reason_cn"] = f"连续 {item['consecutive_bad_rounds']} 轮扣费效率低迷 ({item['is_eff']:+.2f})，淘汰出局"
                item["reason_en"] = f"Weak net efficiency for {item['consecutive_bad_rounds']} cycles, pruned"
                pruned_this_round.append(fid)
            elif friction_killed_pre:
                item["tier"] = "challenger"
                item["reason_cn"] = "样本内高换手摩擦吞噬净收益 (FRICTION_KILLED)，拦截裸版晋级并移交 GP-2013 闭式修复"
                item["reason_en"] = "High-turnover friction drag (FRICTION_KILLED); routed to GP-2013 closed-form repair"
            elif (
                enforce_2d_ortho_gate
                and len(elite_ids) < 3
                and item["psi_median"] < 0.18
                and ortho_passed_2d
            ):
                item["tier"] = "elite"
                item["reason_cn"] = (
                    f"2D 面板正交残差优胜 (残差 |t|={abs(ortho_resid_t_val):.2f} ≥ {_PANEL_MIN_RESID_HAC_T:.1f} · "
                    f"|ρ|={max_corr:.2f} < {_PANEL_MAX_ABS_CORR_LIMIT:.2f} · PSI {item['psi_median']:.3f})"
                )
                item["reason_en"] = (
                    f"2D panel orthogonal Elite (|t_perp|={abs(ortho_resid_t_val):.2f}, |r|={max_corr:.2f}, PSI {item['psi_median']:.3f})"
                )
                elite_ids.append(fid)
                elite_mats.append(panel_mat_map[fid])
            elif (
                (not enforce_2d_ortho_gate)
                and (not missing_2d_in_panel_mode)
                and len(elite_ids) < 3
                and item["psi_median"] < 0.18
                and float(item["ema_eff"]) >= 0.16
                and max_corr < 0.62
            ):
                item["tier"] = "elite"
                cons_txt = f" · 跨标的同向 {int(round(item['panel_sign_consistency'] * 100))}%" if item["panel_assets_checked"] >= 2 else ""
                item["reason_cn"] = f"体制匹配正交优胜 (效率 {item['ema_eff']:+.2f} · PSI {item['psi_median']:.3f}{cons_txt})"
                item["reason_en"] = f"Regime-aligned orthogonal Elite (Eff {item['ema_eff']:+.2f}, PSI {item['psi_median']:.3f})"
                elite_ids.append(fid)
                if fid in panel_mat_map:
                    elite_mats.append(panel_mat_map[fid])
            elif item.get("dormant_protected"):
                item["tier"] = "challenger"
                slot_cn = "防守/吸收槽" if slot == "defensive" else "趋势槽"
                item["reason_cn"] = f"体制保底豁免（{slot_cn}储备，防周期切换误杀，切市即激活）"
                item["reason_en"] = f"Regime Vault protected ({slot} reserve against regime-shift whipsaw)"
            elif enforce_2d_ortho_gate and abs(ortho_resid_t_val) < _PANEL_MIN_RESID_HAC_T:
                if abs(ortho_resid_t_val) >= 1.0 and item["psi_median"] < 0.22:
                    item["tier"] = "challenger"
                    item["reason_cn"] = (
                        f"2D 正交残差未达精英门槛 (|t_perp|={abs(ortho_resid_t_val):.2f} < {_PANEL_MIN_RESID_HAC_T:.1f})，保留挑战观察"
                    )
                    item["reason_en"] = (
                        f"2D orthogonal residual below Elite gate (|t_perp|={abs(ortho_resid_t_val):.2f} < {_PANEL_MIN_RESID_HAC_T:.1f}) -> Challenger"
                    )
                else:
                    item["tier"] = "probation"
                    item["reason_cn"] = (
                        f"2D 正交残差显著性不足 (|t_perp|={abs(ortho_resid_t_val):.2f} < {_PANEL_MIN_RESID_HAC_T:.1f})，移入法医尸检与冷宫观察"
                    )
                    item["reason_en"] = (
                        f"Insufficient 2D orthogonal residual t-stat ({abs(ortho_resid_t_val):.2f} < {_PANEL_MIN_RESID_HAC_T:.1f}) -> Probation"
                    )
            elif item["psi_median"] < 0.22 and float(item["ema_eff"]) >= 0.05:
                item["tier"] = "challenger"
                item["reason_cn"] = f"进入挑战者队列参与折扣 UCB 探索 (优先级 {prio:+.2f})"
                item["reason_en"] = f"Challenger tier with discounted UCB exploration (score {prio:+.2f})"
            else:
                item["tier"] = "probation"
                item["reason_cn"] = "信号偏弱或轻漂移，降入冷宫观察 (0% 策略权重)"
                item["reason_en"] = "Weak or mild-drift signal demoted to Probation (0% strategy weight)"

        # 3.5 法医尸检（Autopsy）：严格在纯样本内 (0 : train_end - horizon) 诊断非精英候选，
        # 永葬 TRUE_NULL_NOISE 至 ast_graveyard，每轮至多生成 max_autopsy_repairs(<=2) 条确定性单步修复因子并 1:1 实计入试验账！
        autopsy_reports: list[dict[str, Any]] = []
        autopsy_repaired: list[dict[str, Any]] = []
        max_repairs_cap = max(0, min(2, int(max_autopsy_repairs)))
        existing_formulas_all = {str(x["formula"]).strip() for x in evaluated}
        if panel_bundle is not None and fwd_ret_is is not None and len(panel_bundle.symbols) >= 4:
            t_panel = int(panel_bundle.fields["close"].shape[0])
            reg_seq_arr: np.ndarray | None = None
            if regime_seq_is is not None and len(regime_seq_is) >= t_panel:
                reg_seq_arr = np.asarray(list(regime_seq_is)[:t_panel], dtype=object)

            autopsy_candidates = [
                item for item in active_items
                if item.get("tier") != "elite" and item["id"] in panel_mat_map
            ]
            # 优先检查毛信号较强的未晋级因子，确保可抢救（如 FRICTION_KILLED）因子不漏单
            autopsy_candidates.sort(
                key=lambda x: abs(float((x.get("panel_orthogonality") or {}).get("gross_hac_t", 0.0))),
                reverse=True,
            )
            for item in autopsy_candidates:
                fid = item["id"]
                f_mat = panel_mat_map[fid]
                if fid in pre_autopsy_cache:
                    raw_aut = pre_autopsy_cache[fid]
                else:
                    try:
                        raw_aut = diagnose_factor_autopsy(
                            item["formula"],
                            f_mat,
                            fwd_ret_is,
                            raw_1bar_ret_is=raw_1bar_ret_is,
                            regime_seq_is=reg_seq_arr,
                            tradable_mask_is=panel_bundle.tradable_mask,
                            periods_per_year=periods,
                            fee_bps=float(fee_bps),
                            horizon=forward_horizon,
                        )
                    except Exception:
                        continue

                compact_rep = _compact_autopsy_report(fid, raw_aut)
                autopsy_reports.append(compact_rep)
                item["autopsy"] = compact_rep

                if raw_aut.get("cause") == "TRUE_NULL_NOISE" or bool(raw_aut.get("bury_in_graveyard")):
                    if overrides.get(fid) != "elite" and not (
                        str(item.get("origin") or "") == "preset" and bool(item.get("dormant_protected"))
                    ):
                        graveyard.bury(
                            item["formula"],
                            reason=str(raw_aut.get("summary_cn") or "TRUE_NULL_NOISE"),
                            cause="TRUE_NULL_NOISE",
                        )
                    continue

                trial_cost = max(1.0, float(raw_aut.get("additional_trials_cost") or 1.0))
                if trial_budget is not None and round_trials_evaluated + trial_cost > trial_budget:
                    continue
                repair_fml = str(raw_aut.get("repair_formula") or "").strip()
                if (
                    not repair_fml
                    or not should_advance
                    or len(autopsy_repaired) >= max_repairs_cap
                    or repair_fml in existing_formulas_all
                    or graveyard.is_buried(repair_fml, count_hit=False)
                ):
                    continue

                # 严格因果前缀不变性校验
                try:
                    inv = verify_formula_prefix_invariance(repair_fml, panel_bundle, atol=1e-12)
                    if not bool(inv.get("passed")):
                        continue
                except Exception:
                    continue

                # 实际评估修复因子：严格 1:1 实计入 cumulative_trials / effective_trials，严禁打折或免计！
                try:
                    rep_mat = compile_and_eval_panel_factor(repair_fml, panel_bundle)
                except Exception:
                    continue
                round_trials_evaluated = count_trial(trial_cost)
                autopsy_additional_trials_cost += trial_cost

                rep_ortho = evaluate_panel_orthogonality_and_ic(
                    rep_mat,
                    elite_mats,
                    fwd_ret_is,
                    tradable_mask=panel_bundle.tradable_mask,
                    horizon=forward_horizon,
                    max_abs_corr=_PANEL_MAX_ABS_CORR_LIMIT,
                    min_resid_hac_t=_PANEL_MIN_RESID_HAC_T,
                )
                psi_rep, hl_rep = _panel_distribution_audit(rep_mat, panel_bundle.tradable_mask)
                rep_ic = float(rep_ortho.get("gross_ic_mean", 0.0))
                rep_hac_t = float(rep_ortho.get("resid_hac_t", 0.0))
                rep_corr = float(rep_ortho.get("max_abs_corr", 0.0))
                rep_ic_ser = np.asarray(rep_ortho.get("ic_series"), dtype=np.float64)
                rep_end = int(rep_ortho.get("effective_eval_end", rep_ic_ser.size))
                rep_ic_fin = rep_ic_ser[:rep_end][np.isfinite(rep_ic_ser[:rep_end])]
                rep_ic_sd = float(np.std(rep_ic_fin, ddof=0)) if rep_ic_fin.size >= 4 else 0.0
                rep_icir = (rep_ic / rep_ic_sd) if rep_ic_sd > 1e-12 else 0.0
                rep_eff = round(0.50 * min(2.0, abs(rep_icir)) + 0.50 * min(2.5, abs(rep_hac_t) / 2.0), 4)

                rep_passed_ortho = bool(
                    rep_ortho.get("orthogonal_passed", False)
                    and (not (elite_mats and rep_corr >= _PANEL_MAX_ABS_CORR_LIMIT))
                    and abs(rep_hac_t) >= _PANEL_MIN_RESID_HAC_T
                )
                rep_fid = f"autopsy_{fid[:14]}_{str(raw_aut.get('cause', 'fix')).lower()[:8]}_g{gen_now}"
                if any(x["id"] == rep_fid for x in evaluated):
                    rep_fid = f"{rep_fid}_{len(autopsy_repaired) + 1}"

                rep_unpriced = unpriced_positions(rep_mat)
                if rep_unpriced:
                    rep_tier = "challenger"
                    rep_reason_cn = "修复因子仍有持仓无法估值，暂停晋级"
                    rep_reason_en = "INCOMPLETE_MARKS"
                elif rep_passed_ortho and psi_rep < 0.18 and len(elite_ids) < 3:
                    rep_tier = "elite"
                    rep_reason_cn = (
                        f"法医尸检单步修复晋级 Elite ({raw_aut['cause']} · |t_perp|={abs(rep_hac_t):.2f} · |ρ|={rep_corr:.2f})"
                    )
                    rep_reason_en = (
                        f"Autopsy single-step repair promoted to Elite ({raw_aut['cause']}, |t_perp|={abs(rep_hac_t):.2f})"
                    )
                    elite_ids.append(rep_fid)
                    elite_mats.append(rep_mat)
                elif elite_mats and rep_corr >= _PANEL_MAX_ABS_CORR_LIMIT:
                    rep_tier = "pruned"
                    rep_reason_cn = f"法医修复因子与精英池共线 (|ρ|={rep_corr:.2f} ≥ {_PANEL_MAX_ABS_CORR_LIMIT:.2f})，拦截"
                    rep_reason_en = f"Autopsy repair collinear with Elite (|r|={rep_corr:.2f}), pruned"
                else:
                    rep_tier = "challenger" if psi_rep < 0.22 else "probation"
                    rep_reason_cn = f"法医尸检单步修复入列 ({raw_aut['cause']} · |t_perp|={abs(rep_hac_t):.2f} · 试验+1)"
                    rep_reason_en = f"Autopsy single-step repair ({raw_aut['cause']}, |t_perp|={abs(rep_hac_t):.2f}, +1 trial)"

                panel_mat_map[rep_fid] = rep_mat
                raw_series_map[rep_fid] = _safe_row_nanmean(rep_mat)
                rep_rec = {
                    "id": rep_fid,
                    "name_cn": f"法医修复·{str(item.get('name_cn') or fid)[:18]}",
                    "name_en": f"Autopsy Repair · {str(item.get('name_en') or fid)[:20]}",
                    "formula": repair_fml,
                    "canonical_hash": canonical_ast_hash(repair_fml),
                    "category": "autopsy_repaired",
                    "origin": "autopsy_repaired",
                    "parent_factor_id": fid,
                    "autopsy_cause": str(raw_aut.get("cause") or ""),
                    "additional_trials_cost": trial_cost,
                    "regime_slot": _classify_regime_slot(rep_fid, repair_fml, "autopsy_repaired"),
                    "visits": 1,
                    "eff_visits": 1.0,
                    "ema_eff": rep_eff,
                    "consecutive_bad_rounds": 0,
                    "is_rank_ic": round(rep_ic, 4),
                    "is_rank_icir": round(rep_icir, 3),
                    "neff_t_stat": round(abs(rep_hac_t), 2),
                    "is_eff": rep_eff,
                    "psi_median": round(psi_rep, 4),
                    "half_life_bars": round(hl_rep, 2),
                    "panel_sign_consistency": 1.0,
                    "panel_assets_checked": len(panel_bundle.symbols),
                    "panel_orthogonality": _serialize_panel_orthogonality(
                        rep_ortho,
                        panel_assets=len(panel_bundle.symbols),
                        mode="2d_panel_autopsy_repair",
                    ),
                    "graveyard_blocked": False,
                    "dormant_protected": False,
                    "max_corr_to_elite": round(rep_corr, 4),
                    "priority_score": round(rep_eff - 1.5 * psi_rep - 0.8 * rep_corr + 0.35, 4),
                    "tier": rep_tier,
                    "unpriced_positions": rep_unpriced,
                    "skipped_saved_compute": False,
                    "direction": "positive" if rep_ic >= 0.0 else "negative",
                    "reason_cn": rep_reason_cn,
                    "reason_en": rep_reason_en,
                }
                evaluated.append(rep_rec)
                autopsy_repaired.append({
                    "id": rep_fid,
                    "parent_factor_id": fid,
                    "cause": str(raw_aut.get("cause") or ""),
                    "formula": repair_fml,
                    "tier": rep_tier,
                    "resid_hac_t": round(rep_hac_t, 4),
                    "max_abs_corr": round(rep_corr, 4),
                    "additional_trials_cost": trial_cost,
                    "gp_tau": raw_aut.get("gp_tau"),
                })
                existing_formulas_all.add(repair_fml)

        # 兜底：仅在 1D/低截面 (<4 资产) 模式下保留相对最优基线精英；真 2D 面板正交门严守宁缺毋滥（0 假精英）！
        if not elite_ids and active_items and (not panel_2d_ready):
            best_fallback = max(
                [x for x in active_items if x["psi_median"] < 0.25] or active_items,
                key=lambda x: x["priority_score"],
            )
            best_fallback["tier"] = "elite"
            best_fallback["reason_cn"] = "当前市场弱信号阶段相对最优基线精英（动态权重已自动收缩保护）"
            best_fallback["reason_en"] = "Relative best baseline Elite in weak regime (blend dynamically shrunk)"
            elite_ids.append(best_fallback["id"])

        # 4. 受控 AI 新因子孵化（仅在数据窗口推进时执行；先查 AST 墓地 0 算力拦截 + 2D 前缀因果 & 正交残差检验）
        newly_incubated: list[dict[str, Any]] = []
        if allow_inc_effective and max_incubate > 0:
            existing_formulas = set(existing_formulas_all)
            blueprints = list(extra_candidate_blueprints or []) + list(_ECONOMIC_INCUBATION_BLUEPRINTS)
            for bp in blueprints:
                if trial_budget is not None and round_trials_evaluated >= trial_budget:
                    break
                if len(newly_incubated) >= max_incubate:
                    break
                formula = str(bp.get("formula") or "").strip()
                if not formula or formula in existing_formulas:
                    continue
                if (not is_crypto_dom) and _formula_uses_crypto_field(formula):
                    continue
                if graveyard.is_buried(formula):
                    graveyard_blocked_count += 1
                    graveyard_blocked_formulas.append(formula)
                    continue

                if panel_bundle is not None and fwd_ret_is is not None:
                    # 2D 面板模式：先做前缀因果不变性验毒，再做 2D 评估并 1:1 计入试验预算
                    try:
                        inv_inc = verify_formula_prefix_invariance(formula, panel_bundle, atol=1e-12)
                        if not bool(inv_inc.get("passed")):
                            continue
                        mat_new = compile_and_eval_panel_factor(formula, panel_bundle)
                    except Exception:
                        continue
                    round_trials_evaluated = count_trial()
                    psi_new, hl_new = _panel_distribution_audit(mat_new, panel_bundle.tradable_mask)
                    if psi_new >= 0.22:
                        continue
                    ortho_new = evaluate_panel_orthogonality_and_ic(
                        mat_new,
                        elite_mats,
                        fwd_ret_is,
                        tradable_mask=panel_bundle.tradable_mask,
                        horizon=forward_horizon,
                        max_abs_corr=_PANEL_MAX_ABS_CORR_LIMIT,
                        min_resid_hac_t=_PANEL_MIN_RESID_HAC_T,
                    )
                    max_c_new = float(ortho_new.get("max_abs_corr", 0.0))
                    if panel_2d_ready and elite_mats and max_c_new >= _PANEL_MAX_ABS_CORR_LIMIT:
                        continue
                    ric_new = float(ortho_new.get("gross_ic_mean", 0.0))
                    hac_t_new = float(ortho_new.get("resid_hac_t", 0.0))
                    ic_ser_n = np.asarray(ortho_new.get("ic_series"), dtype=np.float64)
                    eff_end_n = int(ortho_new.get("effective_eval_end", ic_ser_n.size))
                    ic_fin_n = ic_ser_n[:eff_end_n][np.isfinite(ic_ser_n[:eff_end_n])]
                    ic_sd_n = float(np.std(ic_fin_n, ddof=0)) if ic_fin_n.size >= 4 else 0.0
                    ricir_new = (ric_new / ic_sd_n) if ic_sd_n > 1e-12 else 0.0
                    eff_new = round(0.50 * min(2.0, abs(ricir_new)) + 0.50 * min(2.5, abs(hac_t_new) / 2.0), 4)
                    fid_new = str(bp.get("id") or f"inc_gen{gen_now}_{len(newly_incubated) + 1}")
                    if any(x["id"] == fid_new for x in evaluated):
                        fid_new = f"{fid_new}_g{gen_now}"
                    rec_new = {
                        "id": fid_new,
                        "name_cn": str(bp.get("name_cn") or fid_new),
                        "name_en": str(bp.get("name_en") or fid_new),
                        "formula": formula,
                        "canonical_hash": canonical_ast_hash(formula),
                        "category": "ai_incubated",
                        "origin": "ai_incubated",
                        "regime_slot": _classify_regime_slot(fid_new, formula, "ai_incubated"),
                        "visits": 1,
                        "eff_visits": 1.0,
                        "ema_eff": eff_new,
                        "consecutive_bad_rounds": 0,
                        "is_rank_ic": round(ric_new, 4),
                        "is_rank_icir": round(ricir_new, 3),
                        "neff_t_stat": round(abs(hac_t_new), 2),
                        "is_eff": eff_new,
                        "psi_median": round(psi_new, 4),
                        "half_life_bars": round(hl_new, 2),
                        "panel_sign_consistency": 1.0,
                        "panel_assets_checked": len(panel_bundle.symbols),
                        "panel_orthogonality": _serialize_panel_orthogonality(
                            ortho_new,
                            panel_assets=len(panel_bundle.symbols),
                            mode="2d_panel_incubated",
                        ),
                        "graveyard_blocked": False,
                        "dormant_protected": False,
                        "max_corr_to_elite": round(max_c_new, 4),
                        "priority_score": round(eff_new - 1.5 * psi_new - 0.8 * max_c_new + 0.35, 4),
                        "tier": "challenger",
                        "skipped_saved_compute": False,
                        "direction": "positive" if ric_new >= 0.0 else "negative",
                        "rationale_cn": str(bp.get("rationale_cn") or "AI 经济学假设正交孵化"),
                        "rationale_en": str(bp.get("rationale_en") or "AI-incubated orthogonal economic hypothesis"),
                        "reason_cn": f"本轮 AI 新孵化过审 (PSI {psi_new:.3f} · 2D 正交 |ρ|={max_c_new:.2f})，入列挑战者",
                        "reason_en": f"Newly AI-incubated (PSI {psi_new:.3f}, 2D |r|={max_c_new:.2f}) -> Challenger",
                    }
                    evaluated.append(rec_new)
                    newly_incubated.append(rec_new)
                    existing_formulas.add(formula)
                    continue

                try:
                    raw_new = compile_and_eval_factor(formula, fields_is)
                except Exception:
                    continue
                dist_new = compute_distribution_audit(raw_new)
                psi_new = float((dist_new.get("psi") or {}).get("psi_median", 1.0))
                if psi_new >= 0.22:
                    continue
                max_c_new = 0.0
                for eid in elite_ids:
                    se = raw_series_map.get(eid)
                    if se is not None:
                        max_c_new = max(max_c_new, abs(_safe_spearman(raw_new, se)))
                if max_c_new >= 0.72:
                    continue

                round_trials_evaluated = count_trial()
                ev_new = evaluate_factor_expression(
                    is_bars,
                    formula,
                    forward_horizon=forward_horizon,
                    interval=interval,
                    include_hmm=False,
                    include_correlation_profile=False,
                )
                if not ev_new.get("ok"):
                    continue
                mn = ev_new.get("metrics") or {}
                hl_new = float((dist_new.get("persistence") or {}).get("half_life_bars", 0.0))
                eff_new = round(0.55 * min(2.0, abs(float(mn.get("rank_icir", 0.0)))) + 0.30 * min(2.5, abs(float(mn.get("neff_t_stat", 0.0))) / 2.0), 4)
                fid_new = str(bp.get("id") or f"inc_gen{gen_now}_{len(newly_incubated) + 1}")
                if any(x["id"] == fid_new for x in evaluated):
                    fid_new = f"{fid_new}_g{gen_now}"
                rec_new = {
                    "id": fid_new,
                    "name_cn": str(bp.get("name_cn") or fid_new),
                    "name_en": str(bp.get("name_en") or fid_new),
                    "formula": formula,
                    "canonical_hash": canonical_ast_hash(formula),
                    "category": "ai_incubated",
                    "origin": "ai_incubated",
                    "regime_slot": _classify_regime_slot(fid_new, formula, "ai_incubated"),
                    "visits": 1,
                    "eff_visits": 1.0,
                    "ema_eff": eff_new,
                    "consecutive_bad_rounds": 0,
                    "is_rank_ic": round(float(mn.get("rank_ic", 0.0)), 4),
                    "is_rank_icir": round(float(mn.get("rank_icir", 0.0)), 3),
                    "neff_t_stat": round(float(mn.get("neff_t_stat", 0.0)), 2),
                    "is_eff": eff_new,
                    "psi_median": round(psi_new, 4),
                    "half_life_bars": round(hl_new, 2),
                    "panel_sign_consistency": 1.0,
                    "panel_assets_checked": 1,
                    "panel_orthogonality": _serialize_panel_orthogonality(None, panel_assets=1, mode="1d_incubated"),
                    "graveyard_blocked": False,
                    "dormant_protected": False,
                    "max_corr_to_elite": round(max_c_new, 3),
                    "priority_score": round(eff_new - 1.5 * psi_new - 0.8 * max_c_new + 0.35, 4),
                    "tier": "challenger",
                    "skipped_saved_compute": False,
                    "direction": str(ev_new.get("direction") or "positive"),
                    "rationale_cn": str(bp.get("rationale_cn") or "AI 经济学假设正交孵化"),
                    "rationale_en": str(bp.get("rationale_en") or "AI-incubated orthogonal economic hypothesis"),
                    "reason_cn": f"本轮 AI 新孵化过审 (PSI {psi_new:.3f} · 正交 |ρ|={max_c_new:.2f})，入列挑战者",
                    "reason_en": f"Newly AI-incubated (PSI {psi_new:.3f}, |r|={max_c_new:.2f}) -> Challenger",
                }
                evaluated.append(rec_new)
                newly_incubated.append(rec_new)
                existing_formulas.add(formula)

        # 5. P0-2：置信度驱动的受控动态不公平配额与 CTA 注入权重收缩（告别写死 65/25/10 与 28%）
        tiers: dict[str, list[dict[str, Any]]] = {"elite": [], "challenger": [], "probation": [], "pruned": []}
        for item in evaluated:
            tiers[str(item.get("tier") or "probation")].append(item)

        if tiers["elite"]:
            t_scores = [min(1.0, abs(float(e.get("neff_t_stat", 0.0))) / 2.2) for e in tiers["elite"]]
            psi_stab = [max(0.0, 1.0 - float(e.get("psi_median", 0.0)) / 0.25) for e in tiers["elite"]]
            cons_vals = [float(e.get("panel_sign_consistency", 1.0)) for e in tiers["elite"]]
            eff_pos = [max(0.0, min(1.0, float(e.get("ema_eff", 0.0)) / 0.65)) for e in tiers["elite"]]
            elite_confidence = round(
                float(np.mean(t_scores)) * 0.40
                + float(np.mean(eff_pos)) * 0.35
                + float(np.mean(psi_stab)) * 0.15
                + max(0.0, (float(np.mean(cons_vals)) - 0.5) * 2.0) * 0.10,
                3,
            )
            elite_confidence = max(0.0, min(1.0, elite_confidence))
        else:
            elite_confidence = 0.0

        elite_budget, chal_budget, prob_budget, rec_blend_w, alloc_mode = _compute_dynamic_budgets(
            tiers, elite_confidence, reg_key
        )

        def _assign_group_budget(group: list[dict[str, Any]], total_pct: float, is_strategy_eligible: bool) -> None:
            if not group or total_pct <= 0.0:
                for g in group:
                    g["budget_share_pct"] = 0.0
                    g["strategy_weight_pct"] = 0.0
                return
            weights = [max(0.15, float(g.get("priority_score", 0.0)) + 1.0) for g in group]
            s_w = sum(weights) or 1.0
            for g, w in zip(group, weights):
                g["budget_share_pct"] = round(total_pct * (w / s_w), 1)
                g["strategy_weight_pct"] = round(100.0 * (w / s_w), 1) if is_strategy_eligible else 0.0

        _assign_group_budget(tiers["elite"], elite_budget, is_strategy_eligible=True)
        _assign_group_budget(tiers["challenger"], chal_budget, is_strategy_eligible=False)
        _assign_group_budget(tiers["probation"], prob_budget, is_strategy_eligible=False)
        for g in tiers["pruned"]:
            g["budget_share_pct"] = 0.0
            g["strategy_weight_pct"] = 0.0

        tier_order = {"elite": 0, "challenger": 1, "probation": 2, "pruned": 3}
        evaluated.sort(key=lambda x: (tier_order.get(str(x.get("tier")), 9), -float(x.get("priority_score", -9.0))))

        elite_payload = [
            {
                "id": e["id"],
                "name_cn": e["name_cn"],
                "formula": e["formula"],
                "weight": round(float(e["strategy_weight_pct"]) / 100.0, 4),
                "sign": 1.0 if e.get("direction", "positive") == "positive" else -1.0,
                "psi_median": e["psi_median"],
                "half_life_bars": e["half_life_bars"],
                "regime_slot": e.get("regime_slot", "universal"),
            }
            for e in tiers["elite"]
        ]

        # 严格按实际评估次数 1:1 实计入 cumulative_trials / effective_trials（严禁打折或免计）
        cumulative_trials_now = prev_cum_trials + int(round(round_trials_evaluated))
        effective_trials_now = round(prev_eff_trials + float(round_trials_evaluated), 4)
        graveyard_dict = graveyard.to_dict()
        graveyard_hashes = sorted(graveyard.hashes())

        dynamic_telemetry = {
            "version": "2.0-bounded-dynamic",
            "active_regime": reg_key,
            "active_slot": "trend" if is_trend_regime else "defensive",
            "protected_slot": inactive_slot,
            "dormant_protected_count": len(protected_ids),
            "elite_confidence": elite_confidence,
            "recommended_elite_blend": rec_blend_w,
            "allocation_mode": alloc_mode,
            "data_delta_status": data_delta_status,
            "discount_gamma": gamma,
            "panel_assets_checked": panel_assets_checked,
            "panel_2d_active": panel_2d_ready,
            "graveyard_size": len(graveyard),
            "graveyard_blocked_count": graveyard_blocked_count,
            "autopsy_diagnosed_count": len(autopsy_reports),
            "autopsy_repaired_count": len(autopsy_repaired),
            "round_trials_evaluated": round(float(round_trials_evaluated), 4),
            "effective_trials": effective_trials_now,
        }

        summary_out = {
            "ok": True,
            "generation": gen_now,
            "updated_utc": _utc_now_iso(),
            "budget_allocation": {
                "elite_pct": round(sum(x["budget_share_pct"] for x in tiers["elite"]), 1),
                "challenger_pct": round(sum(x["budget_share_pct"] for x in tiers["challenger"]), 1),
                "probation_pct": round(sum(x["budget_share_pct"] for x in tiers["probation"]), 1),
                "pruned_pct": 0.0,
            },
            "counts": {k: len(v) for k, v in tiers.items()},
            "dynamic_telemetry": dynamic_telemetry,
            "pruned_this_round": pruned_this_round,
            "newly_incubated": [
                {"id": x["id"], "name_cn": x["name_cn"], "name_en": x["name_en"], "formula": x["formula"], "psi_median": x["psi_median"], "rationale_cn": x.get("rationale_cn", "")}
                for x in newly_incubated
            ],
            "elite_factors": elite_payload,
            "factors": evaluated,
            "autopsy_reports": autopsy_reports,
            "autopsy_repaired": autopsy_repaired,
            "ast_graveyard": graveyard_dict,
            "graveyard_hashes": graveyard_hashes,
            "graveyard_blocked_count": graveyard_blocked_count,
            "graveyard_blocked_formulas": graveyard_blocked_formulas,
            "round_trials_evaluated": round(float(round_trials_evaluated), 4),
            "autopsy_additional_trials_cost": round(float(autopsy_additional_trials_cost), 4),
            "cumulative_trials": cumulative_trials_now,
            "effective_trials": effective_trials_now,
        }

        # 先在总账确认本轮消耗，再发布可继承的因子。回调期间不持有因子锁。
        settle_trials()
        with self._lock:
            if revision != self._loaded:
                raise RuntimeError("评估期间因子账本已变化，拒绝覆盖")
            self._state["cumulative_trials"] = cumulative_trials_now
            self._state["effective_trials"] = effective_trials_now
            # 来源未核实的评估仍消耗检验次数。保留原来可继承的代数、候选和淘汰记录。
            if persist_memory is not True:
                self._save_ledger()
                return summary_out
            if commit_guard is not None:
                # 撤销只阻止发布新一代，已发生的检验次数不能回退。
                self._save_ledger()
            self._state["generation"] = gen_now
            self._state["updated_utc"] = summary_out["updated_utc"]
            self._state["pool"] = {x["id"]: x for x in evaluated}
            self._state["ast_graveyard"] = graveyard_dict
            self._state["last_autopsy_reports"] = autopsy_reports[-20:]
            self._state["last_data_meta"] = {
                "market": resolved_market, "interval": interval, "signature": signature,
                "last_is_ts": last_ts_now,
                "is_len": split_idx,
                "regime": reg_key,
            }
            hist = list(self._state.get("incubated_history") or [])
            for ni in summary_out["newly_incubated"]:
                hist.append({"gen": gen_now, "utc": summary_out["updated_utc"], **ni})
            self._state["incubated_history"] = hist[-24:]
            self._state["last_dispatch"] = {
                "elite_factors": elite_payload,
                "generation": gen_now,
                "budget_allocation": summary_out["budget_allocation"],
                "counts": summary_out["counts"],
                "dynamic_telemetry": dynamic_telemetry,
                "pruned_this_round": pruned_this_round,
                "newly_incubated_count": len(newly_incubated),
                "autopsy_repaired_count": len(autopsy_repaired),
                "graveyard_blocked_count": graveyard_blocked_count,
                "effective_trials": effective_trials_now,
            }
            self._save_ledger(commit_guard=commit_guard)

        return summary_out


def build_plain_language_brief(
    *,
    market: str,
    regime_label_cn: str,
    regime_key: str,
    rec_hv_scale: float,
    top_longs: Sequence[str],
    asymmetric: dict[str, Any],
    cta_recipe_cn: str,
    cta_oos_sharpe: float,
    cta_oos_ret_pct: float,
    passed_oos_gate: bool,
    synthetic_data: bool,
    shadow_synced: bool = False,
) -> dict[str, Any]:
    """把复杂的截面、PSI、半衰期与盲测结果翻译成「看不懂截面分析也能一眼读懂」的大白话 24h 托管战报。"""
    counts = asymmetric.get("counts") or {}
    alloc = asymmetric.get("budget_allocation") or {}
    elites = asymmetric.get("elite_factors") or []
    newly = asymmetric.get("newly_incubated") or []
    tel = asymmetric.get("dynamic_telemetry") or {}
    pruned_cnt = int(counts.get("pruned", 0))
    elite_names_cn = "、".join(str(e.get("name_cn") or e.get("id")) for e in elites[:3]) or "基础动量"
    elite_names_en = ", ".join(str(e.get("id")) for e in elites[:3]) or "baseline momentum"
    leaders_txt = "、".join(list(top_longs)[:3]) if top_longs else ("BTCUSDT" if market == "crypto" else "SPY")
    blend_pct = int(round(float(tel.get("recommended_elite_blend", 0.28)) * 100))
    conf_pct = int(round(float(tel.get("elite_confidence", 0.5)) * 100))
    prot_cnt = int(tel.get("dormant_protected_count", 0))
    panel_n = int(tel.get("panel_assets_checked", 1))
    delta_st = str(tel.get("data_delta_status") or "advanced")

    if regime_key == "high_vol":
        mkt_cn = f"当前市场处于「{regime_label_cn}」高风险阶段，行情剧烈波动，AI 已自动收紧防守降杠至 {rec_hv_scale:.2f}×，防止追高爆损。"
        mkt_en = f"Market is in '{regime_key}' high-volatility stress; AI tightened defensive scaling to {rec_hv_scale:.2f}x to prevent whipsaw."
    elif regime_key == "trend_up":
        mkt_cn = f"当前市场处于「{regime_label_cn}」顺风期，截面最强的领跑标的为 {leaders_txt}，AI 允许正常趋势跟踪仓位。"
        mkt_en = f"Market is in a constructive '{regime_key}' regime led by {leaders_txt}; trend allocation is active."
    else:
        mkt_cn = f"当前市场处于「{regime_label_cn}」阶段（强势观察标的：{leaders_txt}），AI 采取高换手过滤与防守倍率 {rec_hv_scale:.2f}×。"
        mkt_en = f"Market is in '{regime_key}' regime (leaders: {leaders_txt}); turnover filtering and {rec_hv_scale:.2f}x guard active."

    blend_note_cn = (
        "由于当前全池信噪比偏弱，动态引擎已将 CTA 精英注入收缩至 0%（宁缺毋滥）并把算力倒灌给探索池"
        if blend_pct == 0
        else f"精英置信度 {conf_pct}%，动态向 CTA 注入 {blend_pct}% 精英权重"
    )
    blend_note_en = (
        "weak pool SNR triggered 0% CTA elite blend (shrinkage guard) and shifted compute into exploration"
        if blend_pct == 0
        else f"elite confidence {conf_pct}%, dynamically blending {blend_pct}% into CTA"
    )
    if "approved_blend" in asymmetric:
        blend_note_cn = f"增量审核后，入选配方的实际因子融合权重为 {asymmetric['approved_blend']:.1%}"
        blend_note_en = f"CTA {asymmetric['approved_blend']:.1%}"
    prot_cn = f"；同时为 {prot_cnt} 条异体制防守/趋势槽因子开启防误杀保底" if prot_cnt > 0 else ""
    prot_en = f"; {prot_cnt} off-regime reserve factor(s) protected from whipsaw pruning" if prot_cnt > 0 else ""
    asym_cn = (
        f"动态不公平调度（{panel_n} 标的联合体检）淘汰 {pruned_cnt} 个劣质/冗余因子（0% 算力），"
        f"将 {alloc.get('elite_pct', 65):.0f}% 算力倾斜给 {len(elites)} 位正交精英（{elite_names_cn}），"
        f"{blend_note_cn}{prot_cn}。"
    )
    asym_en = (
        f"Dynamic asymmetric scheduler ({panel_n}-asset panel audit) pruned {pruned_cnt} weak/redundant factors (0% budget), "
        f"tilted {alloc.get('elite_pct', 65):.0f}% budget to {len(elites)} Elite factors ({elite_names_en}); "
        f"{blend_note_en}{prot_en}."
    )

    if delta_st == "stale_window":
        inc_cn = "防空转门控生效：距上轮新增真实 K 线不足 4 根且市场体制未变，AI 自动冻结代数与孵化，避免重复咀嚼同一段历史导致过拟合。"
        inc_en = "Data-delta guard active: <4 new bars and unchanged regime; generation & incubation paused to prevent adaptive data-reuse overfitting."
    elif newly:
        inc_names = "、".join(str(x.get("name_cn") or x.get("id")) for x in newly[:2])
        inc_cn = f"本轮 AI 围绕时空近期度/集中度/Carry 逻辑新孵化了 {len(newly)} 条正交因子（{inc_names}），已通过零未来函数与 PSI 安检并进入挑战池。"
        inc_en = f"AI incubated {len(newly)} new orthogonal factor(s) passing zero-lookahead & PSI checks into Challenger tier."
    else:
        inc_cn = "本轮候选因子池覆盖充分，AI 保持对现有挑战者队列的折扣 UCB 80/20 盲测优胜劣汰，杜绝盲目刷参数。"
        inc_en = "Factor pool is well-covered; AI continues disciplined discounted-UCB 80/20 testing without blind grid-searching."

    if synthetic_data:
        cust_cn = "当前为合成演示数据，AI 仅做逻辑演练（严禁晋级冠军或影响模拟/实盘）；同步真实 DuckDB 数据后即可开启 24h 真实自进化。"
        cust_en = "Running on synthetic demo data (promotion locked). Sync real DuckDB data to enable live-grade 24h shadow evolution."
    elif passed_oos_gate:
        sync_tag_cn = "并已自动热同步至模拟盘影跑继续前向验毒" if shadow_synced else "已具备推送模拟盘影跑资格"
        cust_cn = f"优胜策略「{cta_recipe_cn}」通过 20% 样本外盲测（OOS 收益 {cta_oos_ret_pct:+.2f}% · 夏普 {cta_oos_sharpe:.2f}），{sync_tag_cn}；实盘仍严格保持人工审批锁。"
        cust_en = f"Winner '{cta_recipe_cn}' cleared 20% OOS gate (Ret {cta_oos_ret_pct:+.2f}%, Sharpe {cta_oos_sharpe:.2f}); live execution stays human-gated."
    else:
        cust_cn = f"最优方案「{cta_recipe_cn}」尚未全部通过 20% 盲测硬线（OOS 夏普 {cta_oos_sharpe:.2f}），AI 已拦截晋级并继续在后台 24h 进化筛选，不拿本金冒险。"
        cust_en = f"Top candidate '{cta_recipe_cn}' did not clear 20% OOS gate (Sharpe {cta_oos_sharpe:.2f}); AI blocked promotion and continues 24h search."

    return {
        "headline_cn": f"AI 24h 托管结论：淘汰 {pruned_cnt} 劣质因子 · 权重倾斜 {elite_names_cn}",
        "headline_en": f"AI 24h Custody: Pruned {pruned_cnt} weak factors · Concentrated into {elite_names_en}",
        "bullets_cn": [mkt_cn, asym_cn, inc_cn, cust_cn],
        "bullets_en": [mkt_en, asym_en, inc_en, cust_en],
    }
