"""PrismQuant Research OS — 因子法医尸检（Autopsy）与确定性修复公式合成引擎。

核心职责（严格样本内闭环、零 OOS 泄漏、零网格挑优）：
1. `canonical_ast_hash(formula)`：基于 Python AST 的结构拓扑指纹，将整数/窗口常量归桶
   （W_TINY / W_SHORT / W_MED / W_LONG）与浮点常量归一为 CONST_NUM，0 算力拦截仅微调窗口的同构克隆噪声；
2. `AutopsyGraveyard`：线程安全、可 JSON/dict 序列化的 `TRUE_NULL_NOISE` 拓扑墓地，记录失败原因与拦截命中次数；
3. `derive_gp2013_closed_form_tau(...)`：复用 `gp_rebalancer` 单一事实源，由纯样本内 AR(1) 衰减与单边费率 κ
   闭式唯一导出最优指数平滑周期 `tau_gp`（严禁 {6, 12, 24} 网格挑优）；
4. `diagnose_factor_autopsy(...)`：严格在纯样本内训练折 `[0, T_IS - horizon)` 且屏蔽 `~tradable_mask_is` 下计算四维法医向量，
   精准分类为 `FRICTION_KILLED` / `REGIME_INVERTED` / `TAIL_CROWDED` / `TRUE_NULL_NOISE` 并确定性合成单步修复公式。
"""

from __future__ import annotations

import ast
import hashlib
import json
import math
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

import numpy as np

from quant_system.io_utils import atomic_write_json, safe_read_json
from quant_system.research_os.cross_sectional import _compute_newey_west_tstat, _spearman_1d
from quant_system.research_os.gp_rebalancer import (
    compute_aim_decay_discount,
    compute_gp_trading_rate,
    derive_kappa_from_fee_bps,
    estimate_is_ar1_decay,
)

# 算子别名归一表：确保等价别名（如 ema vs ts_ema）生成同一 AST 拓扑指纹
_CANONICAL_OP_ALIASES: dict[str, str] = {
    "ref": "delay",
    "delta": "ts_delta",
    "ret": "ts_ret",
    "mean": "ts_mean",
    "std": "ts_std",
    "zscore": "ts_zscore",
    "ema": "ts_ema",
    "recency": "ts_recency",
    "hhi": "ts_concentration",
}

# 已知窗口算子的窗口参数位置索引（用于将浮点整数窗口如 ts_ema(x, 20.0) 也归一化为窗口桶）
_WINDOW_ARG_INDEX: dict[str, int] = {
    "delay": 1,
    "ts_delta": 1,
    "ts_ret": 1,
    "ts_mean": 1,
    "ts_sum": 1,
    "ts_std": 1,
    "ts_zscore": 1,
    "ts_rank": 1,
    "ts_max": 1,
    "ts_min": 1,
    "ts_ema": 1,
    "ts_slope": 1,
    "ts_skew": 1,
    "ts_recency": 1,
    "ts_concentration": 1,
    "rsi": 1,
    "kaufman_er": 1,
    "ts_corr": 2,
}

# 趋势型体制关键词（其余视为震荡/非趋势态）
_TREND_REGIME_KEYWORDS: tuple[str, ...] = (
    "trend",
    "bull",
    "bear",
    "momentum",
    "breakout",
)
_NON_TREND_REGIME_KEYWORDS: tuple[str, ...] = (
    "range",
    "chop",
    "sideways",
    "mean_rev",
    "high_vol",
    "non_trend",
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _bucket_window_value(val: int | float) -> str:
    """将窗口/整数常量映射为稳定语义桶标签。"""
    iv = int(round(float(val)))
    if iv <= 8:
        return "W_TINY"
    if iv <= 24:
        return "W_SHORT"
    if iv <= 64:
        return "W_MED"
    return "W_LONG"


def _canonicalize_ast_node(node: ast.AST, *, is_window_arg: bool = False) -> str:
    """递归将公式 AST 规范化为结构签名表达式（屏蔽微小窗口与浮点阈值微调）。"""
    if isinstance(node, ast.Expression):
        return _canonicalize_ast_node(node.body, is_window_arg=False)

    if isinstance(node, ast.Constant):
        val = node.value
        if isinstance(val, bool):
            return f"BOOL({val})"
        if isinstance(val, int):
            if is_window_arg and val > 0:
                return _bucket_window_value(val)
            return f"INT({val})"
        if isinstance(val, float):
            if not math.isfinite(val):
                return "CONST_NONFINITE"
            if is_window_arg and val > 0.0 and abs(val - round(val)) <= 1e-6:
                return _bucket_window_value(val)
            return f"NUM({val:.12g})"
        return f"LIT({val!r})"

    if isinstance(node, ast.Name):
        return f"VAR({node.id.strip().lower()})"

    if isinstance(node, ast.UnaryOp):
        inner = _canonicalize_ast_node(node.operand, is_window_arg=False)
        if isinstance(node.op, ast.UAdd):
            return inner
        if isinstance(node.op, ast.USub):
            return f"NEG({inner})"
        return f"UNARY({type(node.op).__name__},{inner})"

    if isinstance(node, ast.BinOp):
        lhs = _canonicalize_ast_node(node.left, is_window_arg=False)
        rhs = _canonicalize_ast_node(node.right, is_window_arg=False)
        if isinstance(node.op, ast.Add):
            a, b = sorted((lhs, rhs))
            return f"ADD({a},{b})"
        if isinstance(node.op, ast.Mult):
            a, b = sorted((lhs, rhs))
            return f"MUL({a},{b})"
        if isinstance(node.op, ast.Sub):
            return f"SUB({lhs},{rhs})"
        if isinstance(node.op, ast.Div):
            return f"DIV({lhs},{rhs})"
        if isinstance(node.op, ast.Pow):
            return f"POW({lhs},{rhs})"
        return f"BIN({type(node.op).__name__},{lhs},{rhs})"

    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name):
            raw_fn = node.func.id.strip().lower()
            fn_name = _CANONICAL_OP_ALIASES.get(raw_fn, raw_fn)
        else:
            fn_name = _canonicalize_ast_node(node.func, is_window_arg=False)
        win_idx = _WINDOW_ARG_INDEX.get(fn_name, -1)
        args_repr = [
            _canonicalize_ast_node(arg, is_window_arg=(i == win_idx))
            for i, arg in enumerate(node.args)
        ]
        if node.keywords:
            is_win_op = fn_name in _WINDOW_ARG_INDEX
            kw_parts = sorted(
                f"{(kw.arg or '**')}={_canonicalize_ast_node(kw.value, is_window_arg=(is_win_op and kw.arg in {'w', 'window', 'span', 'd', 'period'}))}"
                for kw in node.keywords
            )
            args_repr.extend(kw_parts)
        return f"CALL({fn_name};" + ",".join(args_repr) + ")"

    # 兜底支持任意合法 AST 节点，避免未预料语法崩溃
    children = ",".join(_canonicalize_ast_node(ch) for ch in ast.iter_child_nodes(node))
    return f"NODE({type(node).__name__};{children})"


def canonical_ast_hash(formula: str) -> str:
    """计算公式的规范化 AST 拓扑结构 SHA-256 前 16 位指纹。

    同构公式（例如仅把均线/滚动窗口从 18 改为 22、或把截尾阈值从 3.0 改为 3.5）
    会稳定映射到同一 16 位十六进制指纹，用于 `AutopsyGraveyard` 零算力拦截克隆噪声。
    """
    clean = str(formula or "").strip()
    if not clean:
        return hashlib.sha256(b"EMPTY_FORMULA").hexdigest()[:16]
    try:
        tree = ast.parse(clean, mode="eval")
        canonical_repr = _canonicalize_ast_node(tree)
    except SyntaxError:
        norm = " ".join(clean.lower().split())
        canonical_repr = f"RAW_SYNTAX_ERR:{norm}"
    return hashlib.sha256(canonical_repr.encode("utf-8")).hexdigest()[:16]


def _looks_like_canonical_hash(text: str) -> bool:
    s = str(text or "").strip().lower()
    if len(s) != 16:
        return False
    return all(ch in "0123456789abcdef" for ch in s)


class AutopsyGraveyard:
    """`TRUE_NULL_NOISE` AST 拓扑墓地（线程安全，支持 dict/JSON 持久化）。

    核心职责：
    - 对已判定为真随机噪声的因子按 `canonical_ast_hash` 埋葬；
    - 后续候选若命中同一规范化拓扑哈希，0 算力直接拦截并累计 `hit_count`。
    """

    def __init__(self, entries: Mapping[str, Any] | None = None) -> None:
        self._lock = threading.RLock()
        self._entries: dict[str, dict[str, Any]] = {}
        if entries:
            for raw_hash, raw_rec in entries.items():
                h = str(raw_hash or "").strip().lower()
                if not h:
                    continue
                if isinstance(raw_rec, Mapping):
                    self._entries[h] = {
                        "canonical_hash": h,
                        "sample_formula": str(raw_rec.get("sample_formula") or raw_rec.get("formula") or "")[:200],
                        "reason": str(raw_rec.get("reason") or "TRUE_NULL_NOISE")[:240],
                        "cause": str(raw_rec.get("cause") or "TRUE_NULL_NOISE")[:48],
                        "hit_count": max(0, int(raw_rec.get("hit_count") or 0)),
                        "bury_count": max(1, int(raw_rec.get("bury_count") or 1)),
                        "buried_at_utc": str(raw_rec.get("buried_at_utc") or _utc_now_iso()),
                        "last_hit_at_utc": raw_rec.get("last_hit_at_utc"),
                    }
                else:
                    self._entries[h] = {
                        "canonical_hash": h,
                        "sample_formula": "",
                        "reason": str(raw_rec or "TRUE_NULL_NOISE")[:240],
                        "cause": "TRUE_NULL_NOISE",
                        "hit_count": 0,
                        "bury_count": 1,
                        "buried_at_utc": _utc_now_iso(),
                        "last_hit_at_utc": None,
                    }

    def _resolve_key(self, formula_or_hash: str) -> str:
        raw = str(formula_or_hash or "").strip()
        low = raw.lower()
        if low in self._entries:
            return low
        if _looks_like_canonical_hash(low):
            return low
        return canonical_ast_hash(raw)

    def is_buried(self, formula: str, *, count_hit: bool = True) -> bool:
        """检查公式（或其规范化哈希）是否已埋葬；命中时默认累加 `hit_count`。"""
        with self._lock:
            key = self._resolve_key(formula)
            rec = self._entries.get(key)
            if rec is None:
                return False
            if count_hit:
                rec["hit_count"] = int(rec.get("hit_count", 0)) + 1
                rec["last_hit_at_utc"] = _utc_now_iso()
            return True

    def bury(
        self,
        formula: str,
        reason: str = "TRUE_NULL_NOISE",
        *,
        cause: str = "TRUE_NULL_NOISE",
    ) -> dict[str, Any]:
        """将失败公式按规范化 AST 哈希埋葬至墓地，并返回记录副本。"""
        clean_formula = str(formula or "").strip()
        h = clean_formula.lower() if _looks_like_canonical_hash(clean_formula) else canonical_ast_hash(clean_formula)
        now = _utc_now_iso()
        clean_reason = str(reason or "TRUE_NULL_NOISE").strip()[:240] or "TRUE_NULL_NOISE"
        clean_cause = str(cause or "TRUE_NULL_NOISE").strip()[:48] or "TRUE_NULL_NOISE"

        with self._lock:
            existing = self._entries.get(h)
            if existing is not None:
                existing["bury_count"] = int(existing.get("bury_count", 1)) + 1
                existing["reason"] = clean_reason
                existing["cause"] = clean_cause
                if clean_formula and not _looks_like_canonical_hash(clean_formula) and not existing.get("sample_formula"):
                    existing["sample_formula"] = clean_formula[:200]
                return dict(existing)

            rec: dict[str, Any] = {
                "canonical_hash": h,
                "sample_formula": "" if _looks_like_canonical_hash(clean_formula) else clean_formula[:200],
                "reason": clean_reason,
                "cause": clean_cause,
                "hit_count": 0,
                "bury_count": 1,
                "buried_at_utc": now,
                "last_hit_at_utc": None,
            }
            self._entries[h] = rec
            return dict(rec)

    def hashes(self) -> set[str]:
        """返回全部已埋葬规范化哈希集合。"""
        with self._lock:
            return set(self._entries.keys())

    def get_entry(self, formula_or_hash: str) -> dict[str, Any] | None:
        """查询单条墓地记录（不递增 hit_count）。"""
        with self._lock:
            key = self._resolve_key(formula_or_hash)
            rec = self._entries.get(key)
            return dict(rec) if rec is not None else None

    @property
    def total_hits(self) -> int:
        with self._lock:
            return sum(int(r.get("hit_count", 0)) for r in self._entries.values())

    def summary(self, limit: int = 20) -> list[dict[str, Any]]:
        """返回按拦截命中次数与埋葬次数降序排列的精简摘要。"""
        with self._lock:
            ordered = sorted(
                self._entries.values(),
                key=lambda r: (int(r.get("hit_count", 0)), int(r.get("bury_count", 0))),
                reverse=True,
            )
            return [dict(r) for r in ordered[: max(0, int(limit))]]

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def __contains__(self, formula_or_hash: object) -> bool:
        if not isinstance(formula_or_hash, str):
            return False
        return self.is_buried(formula_or_hash, count_hit=False)

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "version": 1,
                "total_buried": len(self._entries),
                "total_hits": sum(int(r.get("hit_count", 0)) for r in self._entries.values()),
                "entries": {k: dict(v) for k, v in sorted(self._entries.items())},
            }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> AutopsyGraveyard:
        if not isinstance(data, Mapping):
            return cls()
        if isinstance(data.get("entries"), Mapping):
            return cls(data["entries"])
        if isinstance(data.get("hashes"), (list, tuple, set)):
            raw = {str(h): {"reason": "TRUE_NULL_NOISE"} for h in data["hashes"] if str(h).strip()}
            return cls(raw)
        # 兼容直接传入 {hash: record} 映射
        filtered = {
            k: v
            for k, v in data.items()
            if k not in {"version", "total_buried", "total_hits"} and _looks_like_canonical_hash(str(k))
        }
        return cls(filtered)

    def to_json(self, *, indent: int | None = None) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, indent=indent)

    @classmethod
    def from_json(cls, raw: str) -> AutopsyGraveyard:
        text = str(raw or "").strip()
        if not text:
            return cls()
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return cls()
        return cls.from_dict(parsed if isinstance(parsed, Mapping) else None)

    def save(self, path: Path | str) -> None:
        atomic_write_json(Path(path), self.to_dict())

    @classmethod
    def load(cls, path: Path | str) -> AutopsyGraveyard:
        raw = safe_read_json(Path(path), default={})
        return cls.from_dict(raw if isinstance(raw, Mapping) else None)


def derive_gp2013_closed_form_tau(
    factor_mat_is: np.ndarray,
    *,
    fee_bps: float = 5.0,
    min_tau: int = 3,
    max_tau: int = 48,
) -> dict[str, Any]:
    """基于 Gârleanu & Pedersen (2013) 闭式解，由样本内因子 AR(1) 衰减与单边费率唯一导出最优 EMA 周期 `tau_gp`。

    严格杜绝 `{6, 12, 24}` 样本内收益网格挑优：
    1. 复用 `gp_rebalancer.estimate_is_ar1_decay` 估计纯样本内一阶自相关 ρ_1 与衰减速率 φ = 1 - max(0, ρ_1)；
    2. 复用 `gp_rebalancer.derive_kappa_from_fee_bps` 与 `compute_gp_trading_rate` 解出 Riccati 稳态系数 a 与追踪速率 α_gp = 1/(1+a)；
    3. 结合 Eq.(22) 瞄准点权重折扣 w_aim = 1/(1 + φ*a)，有效单步平滑率 α_eff = α_gp * w_aim = 1/((1+a)*(1+φ*a))；
    4. 与标准 `ts_ema(x, tau)` 权重 λ = 2/(tau+1) 闭式匹配得 tau_raw = 2/α_eff - 1，夹紧至整数 `[min_tau, max_tau]`。
    """
    arr = np.asarray(factor_mat_is, dtype=np.float64)
    if arr.ndim == 1:
        arr = arr[:, None]
    is_len = int(arr.shape[0]) if arr.ndim >= 2 else 0

    decay = estimate_is_ar1_decay(arr, is_end_idx=is_len, step=1)
    kappa = derive_kappa_from_fee_bps(fee_bps)
    alpha_gp, a_coeff = compute_gp_trading_rate(kappa)
    aim_discount = compute_aim_decay_discount(decay["phi"], a_coeff)

    eff_alpha = alpha_gp * aim_discount
    if not math.isfinite(eff_alpha) or eff_alpha <= 1e-6:
        eff_alpha = 1e-6
    elif eff_alpha > 1.0:
        eff_alpha = 1.0

    tau_raw = (2.0 / eff_alpha) - 1.0
    lo = max(1, int(min_tau))
    hi = max(lo, int(max_tau))
    tau_gp = max(lo, min(hi, int(round(tau_raw))))

    return {
        "tau_gp": tau_gp,
        "tau_raw": round(float(tau_raw), 4),
        "rho_1": float(decay["rho_1"]),
        "phi": float(decay["phi"]),
        "half_life_bars": float(decay["half_life_bars"]),
        "valid_series": float(decay["valid_series"]),
        "kappa": round(float(kappa), 6),
        "alpha_gp": round(float(alpha_gp), 6),
        "a_coeff": round(float(a_coeff), 6),
        "aim_discount": round(float(aim_discount), 6),
        "effective_alpha": round(float(eff_alpha), 6),
        "fee_bps": float(max(0.0, float(fee_bps))),
        "min_tau": lo,
        "max_tau": hi,
    }


def _is_trend_regime_label(regime_label: str) -> bool:
    low = str(regime_label or "").strip().lower()
    if any(tok in low for tok in _NON_TREND_REGIME_KEYWORDS):
        return False
    return any(tok in low for tok in _TREND_REGIME_KEYWORDS)


def _compute_sign_consistency(ic_valid: np.ndarray, gross_ic_mean: float) -> float:
    """按连续时间子折衡量样本内方向一致性，防止单段暴击伪装成稳定 Alpha。"""
    n = int(ic_valid.size)
    if n == 0 or not math.isfinite(gross_ic_mean) or abs(gross_ic_mean) <= 1e-12:
        return 0.0
    dom_sign = 1.0 if gross_ic_mean > 0.0 else -1.0
    if n < 15:
        return float(np.mean((dom_sign * ic_valid) > 0.0))
    chunks = np.array_split(ic_valid, 5)
    consistent = 0
    valid_chunks = 0
    for ch in chunks:
        if ch.size == 0:
            continue
        valid_chunks += 1
        if dom_sign * float(np.mean(ch)) > 0.0:
            consistent += 1
    return float(consistent / valid_chunks) if valid_chunks > 0 else 0.0


def _compute_cvar5_std_ratio(ls_returns: np.ndarray) -> tuple[float, float, float]:
    """计算中位多空收益、5% CVaR 以及相对稳健主体波动率的左尾损失倍数。

    采用 MAD/IQR 主体稳健标准差作为分母（对正态分布一致收敛至 σ，此时比值约 2.06），
    彻底规避全样本方差受尾部极端值拉大导致 Cauchy-Schwarz 上界 √19 ≈ 4.36 无法突破 4.5 的数学死角。
    """
    arr = ls_returns[np.isfinite(ls_returns)]
    if arr.size < 10:
        return 0.0, 0.0, 0.0
    med = float(np.median(arr))
    q05 = float(np.quantile(arr, 0.05))
    tail = arr[arr <= q05]
    if tail.size == 0:
        tail = np.array([float(np.min(arr))], dtype=np.float64)
    cvar_5 = float(np.mean(tail))
    cvar_loss = max(0.0, -cvar_5)

    mad_std = float(np.median(np.abs(arr - med))) * 1.4826
    q75 = float(np.quantile(arr, 0.75))
    q25 = float(np.quantile(arr, 0.25))
    iqr_std = (q75 - q25) / 1.3489795
    raw_std = float(np.std(arr))

    if mad_std > 1e-12:
        scale = mad_std
    elif iqr_std > 1e-12:
        scale = iqr_std
    elif raw_std > 1e-12:
        q95 = float(np.quantile(arr, 0.95))
        core = arr[(arr >= q05) & (arr <= q95)]
        trim_std = (float(np.std(core)) / 0.7892) if core.size >= 4 else raw_std
        scale = trim_std if trim_std > 1e-12 else (raw_std * 0.2)
    else:
        scale = 0.0

    ratio = (cvar_loss / scale) if scale > 1e-12 else 0.0
    return med, cvar_5, float(ratio)


def diagnose_factor_autopsy(
    formula: str,
    factor_mat_is: np.ndarray,
    fwd_ret_is: np.ndarray,
    *,
    raw_1bar_ret_is: np.ndarray | None = None,
    regime_seq_is: np.ndarray | None = None,
    tradable_mask_is: np.ndarray | None = None,
    fee_bps: float = 5.0,
    horizon: int = 1,
    periods_per_year: float = 252.0,
) -> dict[str, Any]:
    """对样本内淘汰/弱势因子执行四维法医尸检，确定性生成单步修复公式或移入 AST 墓地。

    红队防泄漏铁律：
    - 严格截断至纯样本内有效段 `0 : T_IS - horizon`，绝不触碰任何 OOS 未来标签；
    - 严格屏蔽 `~tradable_mask_is`（置为 NaN），防止停牌/未上市资产污染横截面 IC 与换手；
    - 仅输出最多 1 条闭式/确定性修复公式（`additional_trials_cost = 1.0`），严禁多参数网格搜索；
    - 命中 `TRUE_NULL_NOISE` 时设置 `bury_in_graveyard = True`, `additional_trials_cost = 0.0`。
    """
    clean_formula = str(formula or "").strip()
    canon_hash = canonical_ast_hash(clean_formula)
    h = max(1, int(horizon))
    ppy = float(periods_per_year)
    if not math.isfinite(ppy) or ppy <= 0.0:
        raise ValueError(f"periods_per_year 必须为正有限数值，收到: {periods_per_year!r}")
    fee_rate = max(0.0, float(fee_bps)) * 1e-4

    f_raw = np.asarray(factor_mat_is, dtype=np.float64)
    r_raw = np.asarray(fwd_ret_is, dtype=np.float64)
    if f_raw.ndim == 1:
        f_raw = f_raw[:, None]
    if r_raw.ndim == 1:
        r_raw = r_raw[:, None]

    t_total = min(int(f_raw.shape[0]), int(r_raw.shape[0]))
    n_assets = min(int(f_raw.shape[1]), int(r_raw.shape[1])) if f_raw.ndim == 2 and r_raw.ndim == 2 else 0
    t_eff = max(0, t_total - h)

    if t_eff < 10 or n_assets < 4:
        return {
            "cause": "TRUE_NULL_NOISE",
            "canonical_hash": canon_hash,
            "formula": clean_formula,
            "gross_ic_mean": 0.0,
            "gross_hac_t": 0.0,
            "net_sharpe_is": 0.0,
            "ar1": 0.0,
            "sign_consistency": 0.0,
            "cvar_5_std_ratio": 0.0,
            "dominant_regime": None,
            "repair_formula": None,
            "additional_trials_cost": 0.0,
            "bury_in_graveyard": True,
            "summary_cn": f"样本内有效观测不足（T_eff={t_eff}, N={n_assets}），归入 TRUE_NULL_NOISE 墓地。",
            "is_bars_evaluated": t_eff,
            "valid_ic_bars": 0,
            "median_ls_ret": 0.0,
            "gp_tau": None,
            "regime_stats": {},
        }

    f_slice = f_raw[:t_eff, :n_assets]
    r_slice = r_raw[:t_eff, :n_assets]
    if tradable_mask_is is not None:
        raw_mask = np.asarray(tradable_mask_is, dtype=bool)
        if raw_mask.ndim == 1:
            raw_mask = raw_mask[:, None]
        t_m = min(t_eff, int(raw_mask.shape[0]))
        n_m = min(n_assets, int(raw_mask.shape[1]))
        mask = np.zeros((t_eff, n_assets), dtype=bool)
        mask[:t_m, :n_m] = raw_mask[:t_m, :n_m]
    else:
        mask = np.isfinite(f_slice) & np.isfinite(r_slice)

    f_is = np.where(mask, f_slice, np.nan)
    r_is = np.where(mask, r_slice, np.nan)

    ret1_is: np.ndarray | None = None
    if raw_1bar_ret_is is not None:
        raw1 = np.asarray(raw_1bar_ret_is, dtype=np.float64)
        if raw1.ndim == 1:
            raw1 = raw1[:, None]
        if raw1.shape[0] >= t_eff and raw1.shape[1] >= n_assets:
            ret1_is = np.where(mask, raw1[:t_eff, :n_assets], np.nan)

    # 1) 逐期截面 RankIC 序列与 Newey-West HAC t-stat（严格仅在 tradable_mask_is 内计算）
    ic_series = np.full(t_eff, np.nan, dtype=np.float64)
    for t in range(t_eff):
        row_m = mask[t] & np.isfinite(f_is[t]) & np.isfinite(r_is[t])
        if int(np.sum(row_m)) < 4:
            continue
        ic_val = _spearman_1d(f_is[t, row_m], r_is[t, row_m])
        if math.isfinite(ic_val):
            ic_series[t] = ic_val

    ic_valid = ic_series[np.isfinite(ic_series)]
    valid_ic_bars = int(ic_valid.size)
    if valid_ic_bars > 0:
        gross_ic_mean = float(np.mean(ic_valid))
        nw = _compute_newey_west_tstat(ic_valid, horizon=h)
        gross_hac_t = float(nw["t_stat"]) if (nw.get("t_stat_valid") and nw.get("t_stat") is not None) else 0.0
        sign_consistency = _compute_sign_consistency(ic_valid, gross_ic_mean)
    else:
        gross_ic_mean = 0.0
        gross_hac_t = 0.0
        sign_consistency = 0.0

    # 2) 纯样本内一阶自相关 AR(1)（复用 gp_rebalancer 单一事实源）
    ar1_info = estimate_is_ar1_decay(f_is, is_end_idx=t_eff, step=1)
    ar1 = float(ar1_info["rho_1"])

    # 3) 截面美元中性多空组合：计算扣费净夏普与左尾 5% CVaR/std 比值
    dir_sign = 1.0 if gross_ic_mean >= 0.0 else -1.0
    ret_for_ls = ret1_is if ret1_is is not None else r_is
    step_scale = 1.0 if (ret1_is is not None or h == 1) else (1.0 / float(h))

    ls_raw_list: list[float] = []
    ls_net_list: list[float] = []
    prev_w_dir = np.zeros(n_assets, dtype=np.float64)

    for t in range(t_eff):
        row_m = mask[t] & np.isfinite(f_is[t]) & np.isfinite(ret_for_ls[t])
        if int(np.sum(row_m)) < 4:
            # 不可交易或截面不足时清空持仓并计入同频平仓换手费
            if float(np.sum(np.abs(prev_w_dir))) > 0.0:
                close_cost = float(np.sum(np.abs(prev_w_dir))) * fee_rate * step_scale
                ls_raw_list.append(0.0)
                ls_net_list.append(-close_cost)
                prev_w_dir = np.zeros(n_assets, dtype=np.float64)
            continue
        vals = f_is[t, row_m]
        centered = vals - float(np.mean(vals))
        l1 = float(np.sum(np.abs(centered)))
        if l1 <= 1e-12:
            continue
        w_raw = np.zeros(n_assets, dtype=np.float64)
        w_raw[row_m] = centered / l1
        w_dir = dir_sign * w_raw

        rets_t = ret_for_ls[t]
        raw_ret_t = float(np.dot(w_raw[row_m], rets_t[row_m])) * step_scale
        gross_dir_t = float(np.dot(w_dir[row_m], rets_t[row_m])) * step_scale
        turnover_t = float(np.sum(np.abs(w_dir - prev_w_dir)))
        net_dir_t = gross_dir_t - turnover_t * fee_rate * step_scale
        prev_w_dir = w_dir

        if math.isfinite(raw_ret_t):
            ls_raw_list.append(raw_ret_t)
        if math.isfinite(net_dir_t):
            ls_net_list.append(net_dir_t)

    ls_raw_arr = np.asarray(ls_raw_list, dtype=np.float64)
    ls_net_arr = np.asarray(ls_net_list, dtype=np.float64)

    if ls_net_arr.size >= 5:
        net_mu = float(np.mean(ls_net_arr))
        net_sd = float(np.std(ls_net_arr))
        if net_sd > 1e-12:
            eff_ppy = ppy if (ret1_is is not None or h == 1) else (ppy / float(h))
            net_sharpe_is = float((net_mu / net_sd) * math.sqrt(eff_ppy))
        elif net_mu < -1e-12:
            net_sharpe_is = -10.0
        else:
            net_sharpe_is = 0.0
    else:
        net_sharpe_is = 0.0

    median_ls_ret, _cvar_5, cvar_5_std_ratio = _compute_cvar5_std_ratio(ls_raw_arr)

    # 4) 分体制条件 HAC t-stat 诊断（严格基于因果 regime_seq_is[:t_eff]）
    regime_stats: dict[str, dict[str, Any]] = {}
    regime_inverted = False
    dominant_regime: str | None = None
    if regime_seq_is is not None:
        reg_arr = np.asarray(regime_seq_is, dtype=object)
        if reg_arr.ndim >= 1 and reg_arr.size >= t_eff:
            reg_slice = reg_arr[:t_eff]
            grouped: dict[str, list[float]] = {}
            total_reg_ic = 0
            for t in range(t_eff):
                if not math.isfinite(float(ic_series[t])):
                    continue
                r_lbl = reg_slice[t]
                if r_lbl is None:
                    continue
                lbl = str(r_lbl).strip()
                if not lbl or lbl.lower() == "nan":
                    continue
                grouped.setdefault(lbl, []).append(float(ic_series[t]))
                total_reg_ic += 1

            if total_reg_ic >= 20 and len(grouped) >= 2:
                for lbl, vals_list in grouped.items():
                    arr_s = np.asarray(vals_list, dtype=np.float64)
                    share = float(arr_s.size / total_reg_ic)
                    mean_s = float(np.mean(arr_s))
                    nw_s = _compute_newey_west_tstat(arr_s, horizon=h)
                    t_s = float(nw_s["t_stat"]) if (nw_s.get("t_stat_valid") and nw_s.get("t_stat") is not None) else None
                    regime_stats[lbl] = {
                        "count": int(arr_s.size),
                        "share": round(share, 4),
                        "mean_ic": round(mean_s, 5),
                        "hac_t": round(t_s, 4) if t_s is not None else None,
                    }

                if abs(gross_hac_t) < 1.8:
                    # 筛选占比 >= 20% 且条件 |t_s| >= 2.4 的候选主导状态；优先正向显著（与非负门控乘法方向一致）
                    qual_pos: list[tuple[str, float, float]] = []
                    qual_any: list[tuple[str, float, float]] = []
                    for lbl, st in regime_stats.items():
                        t_val = st["hac_t"]
                        if st["share"] >= 0.20 and t_val is not None and abs(t_val) >= 2.4:
                            qual_any.append((lbl, float(t_val), float(st["mean_ic"])))
                            if t_val >= 2.4:
                                qual_pos.append((lbl, float(t_val), float(st["mean_ic"])))

                    chosen_pool = qual_pos if qual_pos else qual_any
                    if chosen_pool:
                        best_lbl, best_t, best_mean = max(chosen_pool, key=lambda x: abs(x[1]))
                        # 检查另一状态是否存在反向或近零表现
                        has_opposite_or_near_zero = False
                        for other_lbl, ost in regime_stats.items():
                            if other_lbl == best_lbl or ost["count"] < 5:
                                continue
                            ot = ost["hac_t"]
                            om = float(ost["mean_ic"])
                            is_opposite = (om * best_mean < 0.0) or (ot is not None and ot * best_t < 0.0)
                            is_near_zero = (
                                (ot is not None and abs(ot) <= 0.8)
                                or (abs(best_mean) > 1e-9 and abs(om) <= 0.25 * abs(best_mean))
                            )
                            if is_opposite or is_near_zero:
                                has_opposite_or_near_zero = True
                                break
                        if has_opposite_or_near_zero:
                            regime_inverted = True
                            dominant_regime = best_lbl

    # 5) 四类法医归因与确定性单步修复公式合成
    cause = "TRUE_NULL_NOISE"
    repair_formula: str | None = None
    additional_trials_cost = 0.0
    bury_in_graveyard = True
    gp_details: dict[str, Any] | None = None
    gp_tau: int | None = None

    if abs(gross_hac_t) >= 2.0 and sign_consistency >= 0.60 and ar1 < 0.70 and net_sharpe_is <= 0.15:
        cause = "FRICTION_KILLED"
        gp_details = derive_gp2013_closed_form_tau(f_is, fee_bps=fee_bps)
        gp_tau = int(gp_details["tau_gp"])
        repair_formula = f"cs_zscore(ts_ema({clean_formula}, {gp_tau}))"
        additional_trials_cost = 1.0
        bury_in_graveyard = False
        summary_cn = (
            f"[FRICTION_KILLED] 样本内毛信号显著(|t|={abs(gross_hac_t):.2f}, 一致性={sign_consistency:.0%})，"
            f"但一阶自相关 AR(1)={ar1:.2f}<0.70 导致换手吞噬净收益(净夏普={net_sharpe_is:.2f})；"
            f"已按 GP-2013 闭式导出唯一平滑周期 tau={gp_tau} 合成单步修复公式。"
        )
    elif regime_inverted and dominant_regime is not None:
        cause = "REGIME_INVERTED"
        if _is_trend_regime_label(dominant_regime):
            repair_formula = f"kaufman_er(close, 16) * ({clean_formula})"
            gate_desc = "趋势态门控 kaufman_er(close, 16)"
        else:
            repair_formula = f"(1.0 - kaufman_er(close, 16)) * ({clean_formula})"
            gate_desc = "震荡态门控 (1.0 - kaufman_er(close, 16))"
        additional_trials_cost = 1.0
        bury_in_graveyard = False
        dom_t = regime_stats.get(dominant_regime, {}).get("hac_t", 0.0)
        summary_cn = (
            f"[REGIME_INVERTED] 全样本 |t|={abs(gross_hac_t):.2f}<1.8 被体制对冲掩盖，"
            f"但在主导状态 `{dominant_regime}` 内条件 t={dom_t} 且对立状态反向/近零；"
            f"已合成因果{gate_desc}单步修复公式。"
        )
    elif abs(gross_hac_t) >= 1.5 and median_ls_ret > 0.0 and cvar_5_std_ratio > 4.5:
        cause = "TAIL_CROWDED"
        repair_formula = f"({clean_formula}) / (1.0 + clip(cs_zscore(rv_14), 0.0, 3.0))"
        additional_trials_cost = 1.0
        bury_in_graveyard = False
        summary_cn = (
            f"[TAIL_CROWDED] 毛信号具备初步显著性(|t|={abs(gross_hac_t):.2f}>=1.5)且中位多空收益为正({median_ls_ret:+.4%})，"
            f"但样本内 5% CVaR 损失高达 {cvar_5_std_ratio:.2f}x 稳健波动率(>4.5x)，存在拥挤踩踏左尾风险；"
            f"已合成高波阻尼包裹修复公式。"
        )
    else:
        cause = "TRUE_NULL_NOISE"
        dominant_regime = None
        repair_formula = None
        additional_trials_cost = 0.0
        bury_in_graveyard = True
        summary_cn = (
            f"[TRUE_NULL_NOISE] 样本内毛 |t|={abs(gross_hac_t):.2f}、净夏普={net_sharpe_is:.2f}、"
            f"AR(1)={ar1:.2f}、尾部 CVaR/std={cvar_5_std_ratio:.2f} 均无结构可救特征，"
            f"已签发拓扑指纹 #{canon_hash} 移入 AST 墓地，拒绝同构克隆。"
        )

    return {
        "cause": cause,
        "canonical_hash": canon_hash,
        "formula": clean_formula,
        "gross_ic_mean": round(float(gross_ic_mean), 6),
        "gross_hac_t": round(float(gross_hac_t), 4),
        "net_sharpe_is": round(float(net_sharpe_is), 4),
        "ar1": round(float(ar1), 4),
        "sign_consistency": round(float(sign_consistency), 4),
        "cvar_5_std_ratio": round(float(cvar_5_std_ratio), 4),
        "dominant_regime": dominant_regime,
        "repair_formula": repair_formula,
        "additional_trials_cost": float(additional_trials_cost),
        "bury_in_graveyard": bool(bury_in_graveyard),
        "summary_cn": summary_cn,
        "is_bars_evaluated": t_eff,
        "valid_ic_bars": valid_ic_bars,
        "median_ls_ret": round(float(median_ls_ret), 6),
        "gp_tau": gp_tau,
        "gp_details": gp_details,
        "regime_stats": regime_stats,
    }
