"""PrismQuant 多机构量化科研预注册经济学假说库（Hypothesis Registry）与 EDFS / 因果证伪闭环。

核心契约：
1. L2 研究层纯模块：严禁 import dashboard / engine / backtest / __main__；
2. 先预注册经济学机制、对手盘、所需数据与硬证伪标准（Kill Criteria），再执行检验；
3. 自由参数严格限制 1 <= free_params <= 4，与 EDFS L0 静态物理门禁一致；
4. 数据未达标（如 OPRA 曲面快照 < 60 交易日、预测市场在线校准轨道或本地仓深度不足）
   一律如实标记 DATA_BUILDING，绝不伪造合成样本或美化指标；
5. 按 evaluation_mode 严格分流：
   - cross_sectional：调用因果 `run_cross_sectional_study(..., rebalance_mode="gp_dynamic")`；
   - institutional_portfolio：调用多机构组合回测引擎（HRP + 正交化 + 元标签 + DSR + CSCV/PBO + 2× 滑点压力），
     逐项严审 kill_criteria 如实给出 SURVIVED / FALSIFIED，且 HTTP JSON 严禁透出庞大权重矩阵。
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

import yaml

from quant_system.paths import ROOT, RUNTIME
from quant_system.research_os.cross_sectional import (
    CS_FACTOR_SPECS,
    run_cross_sectional_momentum_analysis,
)
from quant_system.research_os.data_warehouse import (
    DEFAULT_WAREHOUSE_PATH,
    has_synthetic_bars,
    load_rich_bars_many,
    warehouse_connection,
)
from quant_system.research_os.edfs.ledger import (
    AppendOnlyTrialLedger,
    TrialLedgerStore,
)
from quant_system.research_os.edfs.models import (
    AirGapMode,
    FunnelStage,
    HypothesisTask,
    TrialRecord,
    TrialStatus,
    TriggerEventType,
    reentrant_file_lock,
    validate_hypothesis_task_strict,
)
from quant_system.research_os.institutional_portfolio_engine import (
    INSTITUTIONAL_STRATEGY_PRESETS,
    run_institutional_portfolio_backtest,
    run_multi_pod_risk_parity_allocator,
    select_orthogonal_pods,
)

DEFAULT_REGISTRY_PATH: Path = ROOT / "configs" / "hypothesis_registry.yaml"
DEFAULT_EDFS_LEDGER_PATH: Path = ROOT / "research" / "edfs_trials.csv"
DEFAULT_SHADOW_PROPOSALS_PATH: Path = RUNTIME / "research_os" / "survivor_shadow_proposals.json"
ALLOWED_MARKET_TRACKS: frozenset[str] = frozenset({"tradfi", "crypto", "prediction", "tradfi_shadow_perp"})
ALLOWED_EVALUATION_MODES: frozenset[str] = frozenset({"cross_sectional", "institutional_portfolio"})
ALLOWED_EXECUTION_FEE_MODES: frozenset[str] = frozenset({"taker", "maker_mixed"})
EXTRA_INSTITUTIONAL_STRATEGY_PRESETS: tuple[str, ...] = (
    "delta_neutral_funding_carry",
    "sec_event_pead_insider",
)
# H_MS08 (delta_neutral_funding_carry) 与 H_MS09 (sec_event_pead_insider) 专用引擎不消费 rebalance_bars / vol_target_ann，
# 严禁在审计结果与指标中回显未消费的幽灵参数
_NON_REBAL_VOL_PRESETS: frozenset[str] = frozenset(EXTRA_INSTITUTIONAL_STRATEGY_PRESETS)
ALLOWED_INSTITUTIONAL_STRATEGY_PRESETS: tuple[str, ...] = (
    *INSTITUTIONAL_STRATEGY_PRESETS,
    *EXTRA_INSTITUTIONAL_STRATEGY_PRESETS,
)
_ALLOWED_INSTITUTIONAL_PRESET_SET: frozenset[str] = frozenset(ALLOWED_INSTITUTIONAL_STRATEGY_PRESETS)
ALLOWED_SIGNAL_DIRECTIONS: frozenset[int] = frozenset({-1, 1})
MAX_FREE_PARAMS: int = 4
OPRA_REQUIRED_DAYS: int = 60
SHADOW_PERP_REQUIRED_DAYS: int = 60
SEC_EVENT_REQUIRED_EVENTS: int = 20
DEFAULT_LOAD_LIMIT: int = 6000
DEFAULT_REBALANCE_BARS: int = 5
MIN_REBALANCE_BARS: int = 1
MAX_REBALANCE_BARS: int = 60
DEFAULT_VOL_TARGET_ANN: float = 0.12
MIN_VOL_TARGET_ANN: float = 0.02
MAX_VOL_TARGET_ANN: float = 0.60
DEFAULT_EXECUTION_FEE_MODE: str = "taker"
REQUIRED_PAPER_SOAK_DAYS: int = 90
_RESERVED_PARAM_PREFIXES: tuple[str, ...] = ("_l1_", "_l2_", "_l3_")
_VALID_CS_FACTORS: frozenset[str] = frozenset(spec["id"] for spec in CS_FACTOR_SPECS)
_HEAVY_SERIES_KEYS: frozenset[str] = frozenset({
    "net_returns_series",
    "timestamps_series",
    "target_weights_history",
    "net_returns",
    "equity_curve",
    "weights_history",
    "pod_weights_history",
})


@dataclass(frozen=True)
class PreRegisteredHypothesis:
    """不可变预注册经济学假说实体。"""

    hypothesis_id: str
    title_cn: str
    title_en: str
    market_track: str
    universe: str
    interval: str
    economic_mechanism: str
    counterparty: str
    required_data: tuple[str, ...]
    formula_or_factor: str
    signal_direction: int
    expected_half_life_bars: int
    free_params: int
    kill_criteria: Mapping[str, Any]
    status: str
    forward_horizon: int = 8
    min_opra_days: int = 0
    min_symbols: int = 4
    min_bars_per_symbol: int = 120
    default_params: Mapping[str, Any] = field(default_factory=dict)
    notes_cn: str = ""
    notes_en: str = ""
    institution_lineage: str = "Institutional QIS"
    evaluation_mode: str = "cross_sectional"
    strategy_preset: str = ""
    load_limit: int = DEFAULT_LOAD_LIMIT
    rebalance_bars: int = DEFAULT_REBALANCE_BARS
    vol_target_ann: float = DEFAULT_VOL_TARGET_ANN
    execution_fee_mode: str = DEFAULT_EXECUTION_FEE_MODE
    use_macro_pit: bool = False
    min_required_days: int = 0
    min_required_events: int = 0
    status_hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "hypothesis_id": self.hypothesis_id,
            "title_cn": self.title_cn,
            "title_en": self.title_en,
            "institution_lineage": self.institution_lineage,
            "market_track": self.market_track,
            "universe": self.universe,
            "interval": self.interval,
            "evaluation_mode": self.evaluation_mode,
            "strategy_preset": self.strategy_preset,
            "load_limit": int(self.load_limit),
            "rebalance_bars": int(self.rebalance_bars),
            "vol_target_ann": float(self.vol_target_ann),
            "execution_fee_mode": self.execution_fee_mode,
            "use_macro_pit": bool(self.use_macro_pit),
            "min_required_days": int(self.min_required_days),
            "min_required_events": int(self.min_required_events),
            "status_hint": self.status_hint,
            "economic_mechanism": self.economic_mechanism,
            "counterparty": self.counterparty,
            "required_data": list(self.required_data),
            "formula_or_factor": self.formula_or_factor,
            "signal_direction": int(self.signal_direction),
            "expected_half_life_bars": int(self.expected_half_life_bars),
            "free_params": int(self.free_params),
            "kill_criteria": copy.deepcopy(dict(self.kill_criteria)),
            "status": self.status,
            "forward_horizon": int(self.forward_horizon),
            "min_opra_days": int(self.min_opra_days),
            "min_symbols": int(self.min_symbols),
            "min_bars_per_symbol": int(self.min_bars_per_symbol),
            "default_params": copy.deepcopy(dict(self.default_params)),
            "notes_cn": self.notes_cn,
            "notes_en": self.notes_en,
        }


def _require_non_empty_str(raw: Mapping[str, Any], key: str) -> str:
    val = raw.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"预注册假说缺少必填非空文本字段: '{key}'")
    return val.strip()


def _require_strict_int(raw: Mapping[str, Any], key: str) -> int:
    if key not in raw or raw.get(key) is None:
        raise ValueError(f"预注册假说缺少必填整数字段: '{key}'")
    val = raw.get(key)
    if isinstance(val, bool):
        raise ValueError(f"字段 '{key}' 必须为整数，拒绝布尔值")
    try:
        iv = int(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"字段 '{key}' 无法解析为整数: {val!r}") from exc
    if isinstance(val, float) and not val.is_integer():
        raise ValueError(f"字段 '{key}' 必须为整数，拒绝小数: {val!r}")
    return iv


def _normalize_required_data(raw_val: Any) -> tuple[str, ...]:
    if raw_val is None:
        raise ValueError("预注册假说缺少必填字段: 'required_data'")
    if isinstance(raw_val, str):
        cleaned = raw_val.strip()
        if not cleaned:
            raise ValueError("字段 'required_data' 不能为空")
        return (cleaned,)
    if isinstance(raw_val, (list, tuple)):
        items = [str(x).strip() for x in raw_val if isinstance(x, str) and x.strip()]
        if not items:
            raise ValueError("字段 'required_data' 至少需要 1 条非空数据依赖声明")
        return tuple(items)
    raise ValueError("字段 'required_data' 必须为非空字符串列表")


def _normalize_kill_criteria(raw_val: Any) -> dict[str, Any]:
    if not isinstance(raw_val, Mapping) or len(raw_val) == 0:
        raise ValueError("预注册假说缺少必填非空字典字段: 'kill_criteria'")
    out: dict[str, Any] = {}
    for k, v in raw_val.items():
        if not isinstance(k, str) or not k.strip():
            raise ValueError("kill_criteria 键必须为非空字符串")
        out[k.strip()] = copy.deepcopy(v)
    return out


def _normalize_default_params(
    raw_params: Any,
    *,
    free_params: int,
    expected_half_life_bars: int,
    forward_horizon: int,
    signal_direction: int,
) -> dict[str, Any]:
    if raw_params is None:
        base_candidates: list[tuple[str, Any]] = [
            ("expected_half_life_bars", int(expected_half_life_bars)),
            ("forward_horizon", int(forward_horizon)),
            ("signal_direction", int(signal_direction)),
            ("vol_target_ann", 0.20),
        ]
        return dict(base_candidates[:free_params])

    if not isinstance(raw_params, Mapping):
        raise ValueError("default_params 必须为字典对象")
    clean: dict[str, Any] = {}
    for k, v in raw_params.items():
        if not isinstance(k, str) or not k.strip():
            raise ValueError("default_params 键必须为非空字符串")
        key_clean = k.strip()
        if any(key_clean.lower().startswith(pfx) for pfx in _RESERVED_PARAM_PREFIXES):
            raise ValueError(f"default_params 禁止使用 EDFS 保留前缀: {key_clean!r}")
        if isinstance(v, float) and not math.isfinite(v):
            raise ValueError(f"default_params[{key_clean!r}] 必须为有限数值")
        if not isinstance(v, (int, float, str, bool)):
            raise ValueError(f"default_params[{key_clean!r}] 仅允许标量 JSON 原生值")
        clean[key_clean] = v
    if len(clean) > free_params:
        raise ValueError(
            f"default_params 参数个数 ({len(clean)}) 超过声明的 free_params ({free_params})"
        )
    return clean


def validate_hypothesis_entry(raw: Mapping[str, Any]) -> PreRegisteredHypothesis:
    """严格校验单条预注册经济学假说条目，不合规即抛出 ValueError。"""
    if not isinstance(raw, Mapping):
        raise ValueError("预注册假说条目必须为字典对象")

    hypothesis_id = _require_non_empty_str(raw, "hypothesis_id")
    title_cn = _require_non_empty_str(raw, "title_cn")
    title_en = _require_non_empty_str(raw, "title_en")
    market_track = _require_non_empty_str(raw, "market_track").lower()
    if market_track not in ALLOWED_MARKET_TRACKS:
        raise ValueError(
            f"假说 {hypothesis_id}: market_track={market_track!r} 非法，仅允许 {sorted(ALLOWED_MARKET_TRACKS)}"
        )

    universe = _require_non_empty_str(raw, "universe")
    interval = _require_non_empty_str(raw, "interval").lower()
    economic_mechanism = _require_non_empty_str(raw, "economic_mechanism")
    counterparty = _require_non_empty_str(raw, "counterparty")
    required_data = _normalize_required_data(raw.get("required_data"))
    formula_or_factor = _require_non_empty_str(raw, "formula_or_factor")
    raw_status_hint = raw.get("status_hint")
    if raw_status_hint is not None and not isinstance(raw_status_hint, str):
        raise ValueError(f"假说 {hypothesis_id}: status_hint 必须为字符串")
    status_hint = str(raw_status_hint or "").strip().upper()
    if raw.get("status") is None and status_hint:
        status = status_hint
    else:
        status = _require_non_empty_str(raw, "status").upper()

    signal_direction = _require_strict_int(raw, "signal_direction")
    if signal_direction not in ALLOWED_SIGNAL_DIRECTIONS:
        raise ValueError(
            f"假说 {hypothesis_id}: signal_direction={signal_direction} 非法，仅允许 -1 或 1"
        )

    expected_half_life_bars = _require_strict_int(raw, "expected_half_life_bars")
    if expected_half_life_bars < 1:
        raise ValueError(
            f"假说 {hypothesis_id}: expected_half_life_bars={expected_half_life_bars} 必须 >= 1"
        )

    free_params = _require_strict_int(raw, "free_params")
    if not (1 <= free_params <= MAX_FREE_PARAMS):
        raise ValueError(
            f"假说 {hypothesis_id}: free_params={free_params} 违反 EDFS L0 铁律（必须满足 1 <= free_params <= {MAX_FREE_PARAMS}）"
        )

    kill_criteria = _normalize_kill_criteria(raw.get("kill_criteria"))

    raw_horizon = raw.get("forward_horizon")
    forward_horizon = (
        max(1, min(48, int(raw_horizon)))
        if raw_horizon is not None and not isinstance(raw_horizon, bool)
        else (5 if interval == "1d" else 16)
    )

    raw_opra = raw.get("min_opra_days")
    if raw_opra is None:
        raw_opra = kill_criteria.get("min_opra_days", 0)
    min_opra_days = (
        max(0, int(raw_opra))
        if raw_opra is not None and not isinstance(raw_opra, bool)
        else 0
    )
    if min_opra_days == 0 and any("options_surface_snapshots" in item.lower() or "opra" in item.lower() for item in required_data):
        min_opra_days = OPRA_REQUIRED_DAYS

    raw_min_syms = raw.get("min_symbols")
    min_symbols = (
        max(1, int(raw_min_syms))
        if raw_min_syms is not None and not isinstance(raw_min_syms, bool)
        else (1 if market_track == "prediction" else 6)
    )

    raw_min_bars = raw.get("min_bars_per_symbol")
    min_bars_per_symbol = (
        max(1, int(raw_min_bars))
        if raw_min_bars is not None and not isinstance(raw_min_bars, bool)
        else (1 if market_track == "prediction" else 160)
    )

    default_params = _normalize_default_params(
        raw.get("default_params"),
        free_params=free_params,
        expected_half_life_bars=expected_half_life_bars,
        forward_horizon=forward_horizon,
        signal_direction=signal_direction,
    )

    notes_cn = str(raw.get("notes_cn") or "").strip()
    notes_en = str(raw.get("notes_en") or "").strip()

    raw_lineage = raw.get("institution_lineage")
    if raw_lineage is not None and not isinstance(raw_lineage, str):
        raise ValueError(f"假说 {hypothesis_id}: institution_lineage 必须为字符串")
    institution_lineage = str(raw_lineage or "").strip() or "Institutional QIS"

    raw_eval_mode = raw.get("evaluation_mode")
    if raw_eval_mode is not None and not isinstance(raw_eval_mode, str):
        raise ValueError(f"假说 {hypothesis_id}: evaluation_mode 必须为字符串")
    evaluation_mode = str(raw_eval_mode or "cross_sectional").strip().lower() or "cross_sectional"
    if evaluation_mode not in ALLOWED_EVALUATION_MODES:
        raise ValueError(
            f"假说 {hypothesis_id}: evaluation_mode={evaluation_mode!r} 非法，仅允许 {sorted(ALLOWED_EVALUATION_MODES)}"
        )

    raw_preset = raw.get("strategy_preset")
    if raw_preset is not None and not isinstance(raw_preset, str):
        raise ValueError(f"假说 {hypothesis_id}: strategy_preset 必须为字符串")
    strategy_preset = str(raw_preset or "").strip()
    if evaluation_mode == "institutional_portfolio" and not strategy_preset:
        strategy_preset = formula_or_factor
    if evaluation_mode == "institutional_portfolio":
        if strategy_preset not in _ALLOWED_INSTITUTIONAL_PRESET_SET:
            raise ValueError(
                f"假说 {hypothesis_id}: strategy_preset={strategy_preset!r} 非法，"
                f"仅允许 {list(ALLOWED_INSTITUTIONAL_STRATEGY_PRESETS)}"
            )
    elif strategy_preset and strategy_preset not in _ALLOWED_INSTITUTIONAL_PRESET_SET:
        raise ValueError(
            f"假说 {hypothesis_id}: strategy_preset={strategy_preset!r} 非法，"
            f"仅允许 {list(ALLOWED_INSTITUTIONAL_STRATEGY_PRESETS)}"
        )

    raw_load_limit = raw.get("load_limit")
    if raw_load_limit is None:
        load_limit = DEFAULT_LOAD_LIMIT
    elif isinstance(raw_load_limit, bool):
        raise ValueError(f"假说 {hypothesis_id}: load_limit 必须为正整数，拒绝布尔值")
    else:
        try:
            load_limit = int(raw_load_limit)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"假说 {hypothesis_id}: load_limit 无法解析为整数: {raw_load_limit!r}") from exc
        if isinstance(raw_load_limit, float) and not raw_load_limit.is_integer():
            raise ValueError(f"假说 {hypothesis_id}: load_limit 必须为整数，拒绝小数: {raw_load_limit!r}")
        if load_limit < 1:
            raise ValueError(f"假说 {hypothesis_id}: load_limit={load_limit} 必须 >= 1")

    raw_rebal = raw.get("rebalance_bars")
    if raw_rebal is None:
        rebalance_bars = DEFAULT_REBALANCE_BARS
    elif isinstance(raw_rebal, bool):
        raise ValueError(f"假说 {hypothesis_id}: rebalance_bars 必须为整数，拒绝布尔值")
    else:
        try:
            rebalance_bars = int(raw_rebal)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"假说 {hypothesis_id}: rebalance_bars 无法解析为整数: {raw_rebal!r}"
            ) from exc
        if isinstance(raw_rebal, float) and not raw_rebal.is_integer():
            raise ValueError(
                f"假说 {hypothesis_id}: rebalance_bars 必须为整数，拒绝小数: {raw_rebal!r}"
            )
        if not (MIN_REBALANCE_BARS <= rebalance_bars <= MAX_REBALANCE_BARS):
            raise ValueError(
                f"假说 {hypothesis_id}: rebalance_bars={rebalance_bars} 超出允许范围 "
                f"[{MIN_REBALANCE_BARS}, {MAX_REBALANCE_BARS}]"
            )

    raw_vol = raw.get("vol_target_ann")
    if raw_vol is None:
        vol_target_ann = DEFAULT_VOL_TARGET_ANN
    elif isinstance(raw_vol, bool):
        raise ValueError(f"假说 {hypothesis_id}: vol_target_ann 必须为有限浮点数，拒绝布尔值")
    else:
        try:
            vol_target_ann = float(raw_vol)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"假说 {hypothesis_id}: vol_target_ann 无法解析为浮点数: {raw_vol!r}"
            ) from exc
        if not math.isfinite(vol_target_ann) or not (MIN_VOL_TARGET_ANN <= vol_target_ann <= MAX_VOL_TARGET_ANN):
            raise ValueError(
                f"假说 {hypothesis_id}: vol_target_ann={vol_target_ann!r} 超出允许范围 "
                f"[{MIN_VOL_TARGET_ANN}, {MAX_VOL_TARGET_ANN}]"
            )

    raw_fee_mode = raw.get("execution_fee_mode")
    if raw_fee_mode is None:
        execution_fee_mode = DEFAULT_EXECUTION_FEE_MODE
    elif not isinstance(raw_fee_mode, str):
        raise ValueError(f"假说 {hypothesis_id}: execution_fee_mode 必须为字符串")
    else:
        execution_fee_mode = raw_fee_mode.strip().lower()
        if execution_fee_mode not in ALLOWED_EXECUTION_FEE_MODES:
            raise ValueError(
                f"假说 {hypothesis_id}: execution_fee_mode={execution_fee_mode!r} 非法，"
                f"仅允许 {sorted(ALLOWED_EXECUTION_FEE_MODES)}"
            )

    raw_use_macro = raw.get("use_macro_pit")
    if raw_use_macro is None:
        use_macro_pit = False
    elif isinstance(raw_use_macro, bool):
        use_macro_pit = raw_use_macro
    else:
        raise ValueError(f"假说 {hypothesis_id}: use_macro_pit 必须为布尔值，收到 {raw_use_macro!r}")

    raw_min_req_days = raw.get("min_required_days")
    if raw_min_req_days is None:
        raw_min_req_days = kill_criteria.get("min_required_days")
    if raw_min_req_days is None:
        min_required_days = SHADOW_PERP_REQUIRED_DAYS if market_track == "tradfi_shadow_perp" else 0
    elif isinstance(raw_min_req_days, (bool, str)):
        raise ValueError(f"假说 {hypothesis_id}: min_required_days 必须为非负整数，拒绝布尔值或字符串")
    else:
        try:
            min_required_days = int(raw_min_req_days)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"假说 {hypothesis_id}: min_required_days 无法解析为整数: {raw_min_req_days!r}"
            ) from exc
        if isinstance(raw_min_req_days, float) and not raw_min_req_days.is_integer():
            raise ValueError(
                f"假说 {hypothesis_id}: min_required_days 必须为整数，拒绝小数: {raw_min_req_days!r}"
            )
        if min_required_days < 0:
            raise ValueError(f"假说 {hypothesis_id}: min_required_days={min_required_days} 必须 >= 0")

    raw_min_req_events = raw.get("min_required_events")
    if raw_min_req_events is None:
        raw_min_req_events = kill_criteria.get("min_required_events")
    if raw_min_req_events is None:
        min_required_events = (
            SEC_EVENT_REQUIRED_EVENTS if strategy_preset == "sec_event_pead_insider" else 0
        )
    elif isinstance(raw_min_req_events, (bool, str)):
        raise ValueError(
            f"假说 {hypothesis_id}: min_required_events 必须为非负整数，拒绝布尔值或字符串"
        )
    else:
        try:
            min_required_events = int(raw_min_req_events)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"假说 {hypothesis_id}: min_required_events 无法解析为整数: {raw_min_req_events!r}"
            ) from exc
        if isinstance(raw_min_req_events, float) and not raw_min_req_events.is_integer():
            raise ValueError(
                f"假说 {hypothesis_id}: min_required_events 必须为整数，拒绝小数: {raw_min_req_events!r}"
            )
        if min_required_events < 0:
            raise ValueError(
                f"假说 {hypothesis_id}: min_required_events={min_required_events} 必须 >= 0"
            )

    return PreRegisteredHypothesis(
        hypothesis_id=hypothesis_id,
        title_cn=title_cn,
        title_en=title_en,
        market_track=market_track,
        universe=universe,
        interval=interval,
        economic_mechanism=economic_mechanism,
        counterparty=counterparty,
        required_data=required_data,
        formula_or_factor=formula_or_factor,
        signal_direction=signal_direction,
        expected_half_life_bars=expected_half_life_bars,
        free_params=free_params,
        kill_criteria=kill_criteria,
        status=status,
        forward_horizon=forward_horizon,
        min_opra_days=min_opra_days,
        min_symbols=min_symbols,
        min_bars_per_symbol=min_bars_per_symbol,
        default_params=default_params,
        notes_cn=notes_cn,
        notes_en=notes_en,
        institution_lineage=institution_lineage,
        evaluation_mode=evaluation_mode,
        strategy_preset=strategy_preset,
        load_limit=load_limit,
        rebalance_bars=rebalance_bars,
        vol_target_ann=vol_target_ann,
        execution_fee_mode=execution_fee_mode,
        use_macro_pit=use_macro_pit,
        min_required_days=min_required_days,
        min_required_events=min_required_events,
        status_hint=status_hint,
    )


def load_hypothesis_registry(path: Path | None = None) -> list[PreRegisteredHypothesis]:
    """加载并严格校验 YAML 预注册假说库。"""
    target = Path(path) if path is not None else DEFAULT_REGISTRY_PATH
    if not target.is_file():
        raise FileNotFoundError(f"预注册假说库文件不存在: {target}")

    loaded = yaml.safe_load(target.read_text(encoding="utf-8"))
    if isinstance(loaded, Mapping):
        entries = loaded.get("hypotheses")
    elif isinstance(loaded, list):
        entries = loaded
    else:
        raise ValueError("预注册假说库 YAML 根节点必须为含 'hypotheses' 列表的映射或直接列表")

    if not isinstance(entries, list) or not entries:
        raise ValueError("预注册假说库 'hypotheses' 必须为非空列表")

    seen_ids: set[str] = set()
    out: list[PreRegisteredHypothesis] = []
    for idx, item in enumerate(entries):
        try:
            hyp = validate_hypothesis_entry(item)
        except ValueError as exc:
            raise ValueError(f"假说库第 {idx + 1} 条校验失败: {exc}") from exc
        if hyp.hypothesis_id in seen_ids:
            raise ValueError(f"假说库存在重复 hypothesis_id: {hyp.hypothesis_id!r}")
        seen_ids.add(hyp.hypothesis_id)
        out.append(hyp)
    return out


def _build_edfs_strategy_code(hyp: PreRegisteredHypothesis) -> str:
    """生成通过 EDFS L0 AST 零未来函数扫描且携带唯一语义指纹的因果策略骨架代码。"""
    return (
        f"HYPOTHESIS_ID = {hyp.hypothesis_id!r}\n"
        f"MARKET_TRACK = {hyp.market_track!r}\n"
        f"FACTOR_NAME = {hyp.formula_or_factor!r}\n"
        f"SIGNAL_DIRECTION = {int(hyp.signal_direction)}\n"
        "\n"
        "def generate_causal_signal(series, params):\n"
        "    \"\"\"Pre-registered strictly causal hypothesis entry (t-1 signal -> t execution).\"\"\"\n"
        "    scale = float(SIGNAL_DIRECTION)\n"
        f"    half_life = max(1, int(params.get('expected_half_life_bars', {int(hyp.expected_half_life_bars)})))\n"
        "    out = []\n"
        "    prev = 0.0\n"
        "    decay = 1.0 - (1.0 / float(half_life + 1))\n"
        "    for val in series:\n"
        "        prev = decay * prev + (1.0 - decay) * float(val)\n"
        "        out.append(scale * prev)\n"
        "    return out\n"
    )


def build_edfs_tasks_from_registry(
    market_track: str | None = None,
    path: Path | None = None,
    *,
    batch_id: str | None = None,
    data_end_date: str | None = None,
    air_gap_mode: AirGapMode = AirGapMode.ROLLING,
) -> list[HypothesisTask]:
    """将预注册假说库编译为标准 EDFS HypothesisTask 列表（100% 通过严格校验与 L0 门禁）。"""
    track_filter: str | None = None
    if market_track is not None and str(market_track).strip():
        track_filter = str(market_track).strip().lower()
        if track_filter not in ALLOWED_MARKET_TRACKS:
            raise ValueError(
                f"无效 market_track={market_track!r}，仅允许 {sorted(ALLOWED_MARKET_TRACKS)}"
            )

    hyps = load_hypothesis_registry(path=path)
    if track_filter is not None:
        hyps = [h for h in hyps if h.market_track == track_filter]

    now_utc = datetime.now(timezone.utc)
    eff_batch = str(batch_id or f"gs_reg_{now_utc.strftime('%Y%m%d')}").strip()
    if data_end_date is not None and str(data_end_date).strip():
        eff_end_date = str(data_end_date).strip()[:10]
    elif air_gap_mode == AirGapMode.ARCHIVE:
        eff_end_date = "2024-12-31"
    else:
        eff_end_date = (now_utc - timedelta(days=35)).strftime("%Y-%m-%d")

    tasks: list[HypothesisTask] = []
    for hyp in hyps:
        raw_params = dict(hyp.default_params)
        if not raw_params:
            raw_params = {"expected_half_life_bars": int(hyp.expected_half_life_bars)}
        # 严格确保参数数量不超过假说声明的 free_params 与 EDFS L0 上限 4
        max_k = min(int(hyp.free_params), MAX_FREE_PARAMS)
        bounded_params: dict[str, Any] = {}
        for idx, (k, v) in enumerate(raw_params.items()):
            if idx >= max_k:
                break
            bounded_params[str(k)] = v

        task = HypothesisTask(
            trial_id=f"{eff_batch}__{hyp.hypothesis_id}",
            batch_id=eff_batch,
            hypothesis_id=hyp.hypothesis_id,
            trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
            strategy_code=_build_edfs_strategy_code(hyp),
            params=bounded_params,
            data_end_date=eff_end_date,
            parent_trial_id=None,
            mutation_depth=0,
            air_gap_mode=air_gap_mode,
            data_path="",
        )
        validate_hypothesis_task_strict(task, allow_none_params=False)
        tasks.append(task)
    return tasks


def _query_warehouse_readiness_stats(
    db_path: Path,
    *,
    db_market: str | None = None,
    interval: str | None = None,
    include_opra: bool = True,
) -> dict[str, Any]:
    """只读统计 DuckDB rich_bars 与 options_surface_snapshots 覆盖率（文件不存在时绝不建库）。"""
    empty: dict[str, Any] = {
        "warehouse_exists": False,
        "symbols_bars": {},
        "latest_bar_ts": None,
        "opra_days": 0,
        "opra_symbols": 0,
        "opra_stored_days": 0,
        "opra_gap_date": None,
        "opra_first_date": None,
        "opra_latest_date": None,
    }
    if not db_path.is_file():
        return empty

    out = dict(empty)
    out["warehouse_exists"] = True
    symbols_bars: dict[str, int] = {}
    latest_ts: int | None = None

    with warehouse_connection(db_path) as con:
        if db_market and interval and not include_opra:
            rows = con.execute(
                """
                SELECT symbol, COUNT(*) AS cnt, MAX(ts) AS max_ts
                FROM rich_bars
                WHERE market = ? AND interval = ?
                GROUP BY symbol
                """,
                [db_market, interval],
            ).fetchall()
            for sym, cnt, m_ts in rows:
                symbols_bars[str(sym).upper()] = int(cnt or 0)
                if m_ts is not None:
                    ts_i = int(m_ts)
                    if latest_ts is None or ts_i > latest_ts:
                        latest_ts = ts_i

        if include_opra:
            from quant_system.research_os.opra_defense import read_panel, stock_coverage

            now = datetime.now(timezone.utc)
            panel, progress = read_panel(con, now)
            if db_market == "tradfi" and interval == "1d":
                symbols_bars, latest_ts = stock_coverage(con, panel, now)
            out.update(progress)

    out["symbols_bars"] = symbols_bars
    out["latest_bar_ts"] = latest_ts
    return out


def assess_hypothesis_data_readiness(
    hyp: PreRegisteredHypothesis,
    *,
    warehouse_path: Path | None = None,
) -> dict[str, Any]:
    """只读检查单条预注册假说在本地 DuckDB 中的真实数据就绪度。"""
    db_path = Path(warehouse_path) if warehouse_path is not None else DEFAULT_WAREHOUSE_PATH

    if hyp.market_track == "tradfi_shadow_perp" or hyp.universe == "tradfi_shadow_perp":
        required_days = max(
            1,
            int(
                hyp.min_required_days
                or hyp.kill_criteria.get("min_required_days")
                or SHADOW_PERP_REQUIRED_DAYS
            ),
        )
        warehouse_exists = db_path.is_file()
        collected_days = 0
        shadow_rows = 0
        shadow_non_rth_rows = 0
        shadow_symbols = 0
        latest_captured_utc: str | None = None
        if warehouse_exists:
            try:
                from quant_system.research_os import data_warehouse as _dw_mod

                query_fn = getattr(_dw_mod, "query_tradfi_shadow_perp_snapshots", None)
                if callable(query_fn):
                    snap = query_fn(db_path=db_path)
                    if isinstance(snap, Mapping) and snap.get("ok") is not False:
                        collected_days = max(0, int(snap.get("distinct_dates") or 0))
                        raw_rows = snap.get("rows")
                        shadow_rows = len(raw_rows) if isinstance(raw_rows, Sequence) and not isinstance(raw_rows, (str, bytes)) else 0
                        shadow_non_rth_rows = max(0, int(snap.get("non_rth_rows") or 0))
                        raw_syms = snap.get("symbols")
                        shadow_symbols = len(raw_syms) if isinstance(raw_syms, Sequence) and not isinstance(raw_syms, (str, bytes)) else 0
                        if snap.get("latest_captured_utc"):
                            latest_captured_utc = str(snap.get("latest_captured_utc"))
            except Exception:  # noqa: BLE001
                collected_days = 0

        ready = bool(collected_days >= required_days)
        progress_pct = round(min(100.0, (float(collected_days) / float(required_days)) * 100.0), 1)
        gap_cn = (
            ""
            if ready
            else (
                f"美股 7x24 影子永续 L2/基差探针仅沉淀 {collected_days}/{required_days} 个独立交易日"
                f" ({progress_pct}%)，未满 {required_days} 天严格保持 DATA_BUILDING 绝不伪造回测"
            )
        )
        gap_en = (
            ""
            if ready
            else (
                f"TradFi 7x24 shadow-perp L2/basis snapshots collected {collected_days}/{required_days} distinct days"
                f" ({progress_pct}%); stays DATA_BUILDING until >= {required_days} days."
            )
        )
        return {
            "ready": ready,
            "status": "READY" if ready else "DATA_BUILDING",
            "market_track": hyp.market_track,
            "db_market": "tradfi_shadow_perp",
            "interval": hyp.interval,
            "warehouse_exists": warehouse_exists,
            "symbols_count": shadow_symbols,
            "qualified_symbols": shadow_symbols if ready else 0,
            "min_symbols_required": int(hyp.min_symbols),
            "min_bars_required": required_days,
            "min_bars": collected_days,
            "median_bars": collected_days,
            "max_bars": collected_days,
            "total_bars": shadow_rows,
            "latest_bar_date": latest_captured_utc[:10] if latest_captured_utc else None,
            "opra_required": False,
            "opra_days": 0,
            "opra_target_days": 0,
            "opra_progress_pct": 0.0,
            "opra_symbols": 0,
            "opra_latest_date": None,
            "collected_days": collected_days,
            "required_days": required_days,
            "shadow_perp_rows": shadow_rows,
            "shadow_perp_non_rth_rows": shadow_non_rth_rows,
            "latest_captured_utc": latest_captured_utc,
            "readiness_pct": progress_pct,
            "gap_reason": gap_cn,
            "gap_reason_en": gap_en,
        }

    if hyp.market_track == "prediction":
        opra_stats = _query_warehouse_readiness_stats(db_path, include_opra=False)
        return {
            "ready": False,
            "status": "DATA_BUILDING",
            "market_track": hyp.market_track,
            "db_market": "prediction",
            "interval": hyp.interval,
            "warehouse_exists": bool(opra_stats["warehouse_exists"]),
            "symbols_count": 0,
            "qualified_symbols": 0,
            "min_symbols_required": int(hyp.min_symbols),
            "min_bars_required": int(hyp.min_bars_per_symbol),
            "min_bars": 0,
            "median_bars": 0,
            "max_bars": 0,
            "total_bars": 0,
            "latest_bar_date": None,
            "opra_required": False,
            "opra_days": 0,
            "opra_target_days": 0,
            "opra_progress_pct": 0.0,
            "opra_symbols": 0,
            "opra_latest_date": None,
            "readiness_pct": 0.0,
            "gap_reason": "预测市场轨道强依赖在线 Brier 校准门禁与组合套利腿实时校验，当前处于在线数据沉淀期（DATA_BUILDING）",
            "gap_reason_en": "Prediction track requires online Brier calibration gate and live combinatorial arb leg verification (DATA_BUILDING).",
        }

    db_market = "tradfi" if hyp.market_track == "tradfi" else "crypto"
    stats = _query_warehouse_readiness_stats(
        db_path, db_market=db_market, interval=hyp.interval, include_opra=bool(hyp.min_opra_days),
    )
    sym_bars: dict[str, int] = stats["symbols_bars"]
    bar_counts = sorted(sym_bars.values())
    symbols_count = len(bar_counts)
    qualified_symbols = sum(1 for c in bar_counts if c >= hyp.min_bars_per_symbol)
    min_bars = bar_counts[0] if bar_counts else 0
    max_bars = bar_counts[-1] if bar_counts else 0
    median_bars = bar_counts[symbols_count // 2] if bar_counts else 0
    total_bars = sum(bar_counts)

    latest_bar_date: str | None = None
    if stats["latest_bar_ts"]:
        try:
            latest_bar_date = datetime.fromtimestamp(int(stats["latest_bar_ts"]), tz=timezone.utc).strftime("%Y-%m-%d")
        except (OSError, OverflowError, ValueError):
            latest_bar_date = None

    opra_required = int(hyp.min_opra_days) > 0
    opra_days = int(stats["opra_days"])
    opra_target = max(OPRA_REQUIRED_DAYS, int(hyp.min_opra_days)) if opra_required else 0
    opra_progress_pct = (
        round(min(100.0, (float(opra_days) / float(opra_target)) * 100.0), 1)
        if opra_required and opra_target > 0
        else 0.0
    )

    sym_ratio = min(1.0, float(qualified_symbols) / float(max(1, hyp.min_symbols)))
    bar_ratio = min(1.0, float(max_bars) / float(max(1, hyp.min_bars_per_symbol)))
    bars_ready = bool(qualified_symbols >= hyp.min_symbols and max_bars >= hyp.min_bars_per_symbol)

    gaps_cn: list[str] = []
    gaps_en: list[str] = []
    if not stats["warehouse_exists"]:
        gaps_cn.append(f"本地 DuckDB 仓尚未初始化 ({db_path.name})")
        gaps_en.append(f"Local DuckDB warehouse not initialized ({db_path.name})")
    elif not bars_ready:
        gaps_cn.append(
            f"{db_market}/{hyp.interval} 达标标的仅 {qualified_symbols}/{hyp.min_symbols} 个（要求单标的 >= {hyp.min_bars_per_symbol} 根，当前最高 {max_bars} 根）"
        )
        gaps_en.append(
            f"{db_market}/{hyp.interval} qualified symbols {qualified_symbols}/{hyp.min_symbols} (need >= {hyp.min_bars_per_symbol} bars, max {max_bars})"
        )

    sec_events_required = bool(
        hyp.strategy_preset == "sec_event_pead_insider" or int(hyp.min_required_events) > 0
    )
    collected_events = 0
    required_events = (
        max(1, int(hyp.min_required_events or SEC_EVENT_REQUIRED_EVENTS))
        if sec_events_required
        else 0
    )
    if sec_events_required:
        sec_rows = _load_sec_structured_events_readonly(db_path)
        collected_events = len(sec_rows)
        events_ready = collected_events >= required_events
        ev_progress = min(1.0, float(collected_events) / float(max(1, required_events)))
        if not events_ready:
            gaps_cn.append(
                f"SEC 结构化事件仅沉淀 {collected_events}/{required_events} 条，"
                f"未满 {required_events} 条严格保持 DATA_BUILDING 绝不伪造回测"
            )
            gaps_en.append(
                f"SEC structured events collected {collected_events}/{required_events}; "
                f"stays DATA_BUILDING until >= {required_events} events."
            )
    else:
        events_ready = True
        ev_progress = 1.0

    if opra_required:
        opra_ready = opra_days >= opra_target
        if not opra_ready:
            gaps_cn.append(
                f"OPRA 连续曲面快照仅 {opra_days}/{opra_target} 交易日 ({opra_progress_pct}%)，需满 {opra_target} 天方可进入 L3 正式显著性检验"
            )
            gaps_en.append(
                f"OPRA surface snapshots {opra_days}/{opra_target} trading days ({opra_progress_pct}%), need {opra_target} days for L3 testing"
            )
        ready = bool(bars_ready and opra_ready and events_ready)
        readiness_pct = round(min(100.0, (0.7 * (opra_progress_pct / 100.0) + 0.3 * sym_ratio) * 100.0), 1)
    elif sec_events_required:
        ready = bool(bars_ready and events_ready)
        readiness_pct = round(min(100.0, (0.6 * ev_progress + 0.4 * sym_ratio) * 100.0), 1)
    else:
        ready = bars_ready
        readiness_pct = round(min(100.0, (0.6 * sym_ratio + 0.4 * bar_ratio) * 100.0), 1)

    readiness_payload: dict[str, Any] = {
        "ready": ready,
        "bars_ready": bars_ready,
        "status": "READY" if ready else "DATA_BUILDING",
        "market_track": hyp.market_track,
        "db_market": db_market,
        "interval": hyp.interval,
        "warehouse_exists": bool(stats["warehouse_exists"]),
        "symbols_count": symbols_count,
        "qualified_symbols": qualified_symbols,
        "min_symbols_required": int(hyp.min_symbols),
        "min_bars_required": int(hyp.min_bars_per_symbol),
        "min_bars": min_bars,
        "median_bars": median_bars,
        "max_bars": max_bars,
        "total_bars": total_bars,
        "latest_bar_date": latest_bar_date,
        "opra_required": opra_required,
        "opra_days": opra_days,
        "opra_stored_days": stats["opra_stored_days"],
        "opra_gap_date": stats["opra_gap_date"],
        "opra_target_days": opra_target,
        "opra_progress_pct": opra_progress_pct,
        "opra_symbols": int(stats["opra_symbols"]),
        "opra_latest_date": stats["opra_latest_date"],
        "readiness_pct": readiness_pct,
        "gap_reason": "；".join(gaps_cn) if gaps_cn else "",
        "gap_reason_en": "; ".join(gaps_en) if gaps_en else "",
    }
    if sec_events_required:
        readiness_payload["collected_events"] = collected_events
        readiness_payload["required_events"] = required_events
    return readiness_payload


def _load_warehouse_panel_readonly(
    *,
    db_market: str,
    interval: str,
    warehouse_path: Path,
    limit: int = DEFAULT_LOAD_LIMIT,
    min_bars: int = 120,
) -> dict[str, list[dict[str, Any]]]:
    """严格只读从本地 DuckDB 加载多标的面板，绝不触发外网或合成假数据兜底。"""
    if not warehouse_path.is_file():
        return {}
    with warehouse_connection(warehouse_path) as con:
        rows = con.execute(
            """
            SELECT symbol, COUNT(*) AS cnt
            FROM rich_bars
            WHERE market = ? AND interval = ?
            GROUP BY symbol
            HAVING COUNT(*) >= ?
            ORDER BY cnt DESC, symbol ASC
            """,
            [db_market, interval, max(1, int(min_bars))],
        ).fetchall()
    symbols = [str(r[0]).upper() for r in rows]
    if not symbols:
        return {}
    loaded = load_rich_bars_many(
        market=db_market,
        symbols=symbols,
        interval=interval,
        limit=limit,
        db_path=warehouse_path,
    )
    return {s: rows for s, rows in loaded.items() if not has_synthetic_bars(rows)}


def run_cross_sectional_study(
    *,
    market: str,
    interval: str,
    factor_id: str,
    forward_horizon: int = 8,
    oos_ratio: float = 0.20,
    rebalance_mode: str = "gp_dynamic",
    fee_bps_one_way: float | None = None,
    limit: int = DEFAULT_LOAD_LIMIT,
    min_bars_per_symbol: int = 120,
    warehouse_path: Path = DEFAULT_WAREHOUSE_PATH,
    panel_override: Mapping[str, Sequence[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """执行严格因果横截面证伪研究（默认强制 GP 动态平滑调仓 + 80/20 盲测 + Newey-West HAC）。"""
    eff_mode = str(rebalance_mode or "gp_dynamic").strip().lower()
    if eff_mode != "gp_dynamic":
        eff_mode = "gp_dynamic"

    db_market = "tradfi" if str(market).strip().lower().startswith("tradfi") else "crypto"
    if fee_bps_one_way is None:
        # 美股采用真实 0 佣金 + 盘口点差/微费单边 1.5 bps，加密采用 VIP0 Taker 5.0 bps
        eff_fee = 1.5 if db_market == "tradfi" else 5.0
    else:
        eff_fee = float(fee_bps_one_way)

    if panel_override is not None:
        panel = {str(k).upper(): list(v) for k, v in panel_override.items() if v and not has_synthetic_bars(v)}
    else:
        panel = _load_warehouse_panel_readonly(
            db_market=db_market,
            interval=interval,
            warehouse_path=Path(warehouse_path),
            limit=limit,
            min_bars=min_bars_per_symbol,
        )

    if len(panel) < 4:
        return {
            "ok": False,
            "error": f"本地仓 {db_market}/{interval} 有效标的仅 {len(panel)} 个（至少需要 4 个）",
            "rebalance_mode": eff_mode,
        }

    raw = run_cross_sectional_momentum_analysis(
        panel,
        factor_id=factor_id,
        forward_horizon=forward_horizon,
        interval=interval,
        market=market,
        oos_ratio=oos_ratio,
        fee_bps_one_way=eff_fee,
    )
    if not raw.get("ok"):
        raw["rebalance_mode"] = eff_mode
        return raw
    if raw.get("settlement_complete") is not True or raw.get("unsettled_positions") or raw.get("irregular_periods"):
        return {**raw, "ok": False, "rebalance_mode": eff_mode, "error": "持仓未结清或延迟结算，无法进行等期风险比较"}

    summary = raw.get("summary") or {}
    gp = summary.get("gp_comparison") or {}
    solv = summary.get("solvency_audit") or {}

    oos_rank_ic = float(summary.get("oos_mean_ic") or 0.0)
    raw_t = summary.get("oos_t_stat")
    oos_t_stat = float(raw_t) if raw_t is not None and math.isfinite(float(raw_t)) else None
    oos_t_stat_valid = bool(summary.get("oos_t_stat_valid", False)) and oos_t_stat is not None
    cta_net_return_pct = float(summary.get("cta_top_total_ret_pct") or 0.0)
    oos_sharpe = float(gp.get("gp_sharpe_oos") or 0.0)

    return {
        "ok": True,
        "market": market,
        "db_market": db_market,
        "interval": interval,
        "factor_id": raw.get("factor_id", factor_id),
        "rebalance_mode": eff_mode,
        "oos_ratio": float(raw.get("oos_ratio", oos_ratio)),
        "fee_bps_one_way": eff_fee,
        "universe_size": int(raw.get("universe_size", len(panel))),
        "aligned_bars": int(raw.get("aligned_bars", 0)),
        "oos_rank_ic": round(oos_rank_ic, 5),
        "oos_t_stat": round(oos_t_stat, 3) if oos_t_stat is not None else None,
        "oos_t_stat_valid": oos_t_stat_valid,
        "oos_hac_status": str(summary.get("oos_hac_status") or ""),
        "cta_net_return_pct": round(cta_net_return_pct, 2),
        "oos_sharpe": round(oos_sharpe, 2),
        "ls_sharpe_oos": round(float(summary.get("ls_sharpe_oos") or 0.0), 2),
        "gp_net_return_pct": round(float(gp.get("gp_net_total_ret_pct") or 0.0), 2),
        "turnover_reduction_pct": round(float(gp.get("turnover_reduction_pct") or 0.0), 1),
        "is_mean_ic": round(float(summary.get("is_mean_ic") or 0.0), 5),
        "direction": str(summary.get("direction") or "momentum"),
        "solvency_audit": solv,
    }


def _evaluate_kill_criteria(
    hyp: PreRegisteredHypothesis,
    study: Mapping[str, Any],
) -> tuple[str, list[dict[str, Any]], list[str]]:
    """逐项核对真实样本外指标与预注册 kill_criteria，零美化如实裁决 SURVIVED / FALSIFIED。"""
    kc = hyp.kill_criteria
    checks: list[dict[str, Any]] = []
    failed: list[str] = []

    oos_ic = float(study.get("oos_rank_ic") or 0.0)
    oos_t = study.get("oos_t_stat")
    oos_t_valid = bool(study.get("oos_t_stat_valid", False)) and oos_t is not None
    oos_sharpe = float(study.get("oos_sharpe") or 0.0)
    cta_ret = float(study.get("cta_net_return_pct") or 0.0)
    solv = study.get("solvency_audit") if isinstance(study.get("solvency_audit"), Mapping) else {}

    if "min_oos_rank_ic" in kc:
        thr = float(kc["min_oos_rank_ic"])
        ok = math.isfinite(oos_ic) and oos_ic >= thr
        checks.append({"metric": "oos_rank_ic", "actual": oos_ic, "threshold": thr, "op": ">=", "passed": ok})
        if not ok:
            failed.append(f"oos_rank_ic ({oos_ic:.4f}) < {thr:.4f}")

    if "min_oos_t_stat" in kc:
        thr = float(kc["min_oos_t_stat"])
        ok = oos_t_valid and math.isfinite(float(oos_t)) and float(oos_t) >= thr
        checks.append({
            "metric": "oos_t_stat",
            "actual": float(oos_t) if oos_t is not None else None,
            "threshold": thr,
            "op": ">=",
            "passed": ok,
            "valid": oos_t_valid,
        })
        if not ok:
            actual_txt = f"{float(oos_t):.2f}" if oos_t is not None else "invalid/None"
            failed.append(f"oos_t_stat ({actual_txt}) < {thr:.2f}")

    if "min_oos_sharpe" in kc:
        thr = float(kc["min_oos_sharpe"])
        ok = math.isfinite(oos_sharpe) and oos_sharpe >= thr
        checks.append({"metric": "oos_sharpe", "actual": oos_sharpe, "threshold": thr, "op": ">=", "passed": ok})
        if not ok:
            failed.append(f"oos_sharpe ({oos_sharpe:.2f}) < {thr:.2f}")

    if "min_cta_net_return_pct" in kc:
        thr = float(kc["min_cta_net_return_pct"])
        ok = math.isfinite(cta_ret) and (cta_ret > thr if thr == 0.0 else cta_ret >= thr)
        checks.append({
            "metric": "cta_net_return_pct",
            "actual": cta_ret,
            "threshold": thr,
            "op": ">" if thr == 0.0 else ">=",
            "passed": ok,
        })
        if not ok:
            op_s = "<=" if thr == 0.0 else "<"
            failed.append(f"cta_net_return_pct ({cta_ret:.2f}%) {op_s} {thr:.2f}%")

    if bool(solv.get("gp_ls_bankrupt")) or bool(solv.get("cta_bankrupt")):
        checks.append({"metric": "solvency", "actual": "BANKRUPT", "threshold": "SOLVENT", "op": "==", "passed": False})
        failed.append("solvency_breach (bankrupt)")

    verdict = "SURVIVED" if (checks and not failed) else "FALSIFIED"
    return verdict, checks, failed


def _finite_float_or_none(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        fv = float(val)
    except (TypeError, ValueError):
        return None
    return fv if math.isfinite(fv) else None


def _evaluate_institutional_kill_criteria(
    hyp: PreRegisteredHypothesis,
    report: Mapping[str, Any],
    *,
    fallback_universe_size: int = 0,
    n_trials_audit: int | None = None,
) -> tuple[str, list[dict[str, Any]], list[str], dict[str, Any]]:
    """逐项严审多机构组合回测的三重防过拟合红线（OOS 夏普 / DSR / CSCV-PBO / 2×滑点 / 回撤 / 偿付能力）。

    绝不放水：任何必需统计量缺失、为 NaN/Inf 或子审计失败（如 cscv_pbo.ok=False）一律判未通过。
    """
    kc = hyp.kill_criteria
    summary = report.get("summary") if isinstance(report.get("summary"), Mapping) else {}
    dsr = report.get("dsr") if isinstance(report.get("dsr"), Mapping) else {}
    cscv_pbo = report.get("cscv_pbo") if isinstance(report.get("cscv_pbo"), Mapping) else {}
    stress_2x = report.get("stress_2x") if isinstance(report.get("stress_2x"), Mapping) else {}

    oos_sharpe = _finite_float_or_none(
        summary.get("oos_sharpe") if "oos_sharpe" in summary else report.get("oos_sharpe")
    )
    is_sharpe = _finite_float_or_none(
        summary.get("is_sharpe") if "is_sharpe" in summary else report.get("is_sharpe")
    )
    oos_net_return_pct = _finite_float_or_none(
        summary.get("oos_net_return_pct")
        if "oos_net_return_pct" in summary
        else report.get("oos_net_return_pct")
    )
    raw_oos_dd = _finite_float_or_none(
        summary.get("oos_max_dd_pct")
        if "oos_max_dd_pct" in summary
        else report.get("oos_max_dd_pct")
    )
    oos_max_dd_pct = abs(raw_oos_dd) if raw_oos_dd is not None else None
    oos_calmar = _finite_float_or_none(
        summary.get("oos_calmar") if "oos_calmar" in summary else report.get("oos_calmar")
    )
    hrp_avg_effective_n = _finite_float_or_none(
        summary.get("hrp_avg_effective_n")
        if "hrp_avg_effective_n" in summary
        else report.get("hrp_avg_effective_n")
    )
    ortho_corr_before = _finite_float_or_none(
        summary.get("ortho_corr_before")
        if "ortho_corr_before" in summary
        else report.get("ortho_corr_before")
    )
    ortho_corr_after = _finite_float_or_none(
        summary.get("ortho_corr_after")
        if "ortho_corr_after" in summary
        else report.get("ortho_corr_after")
    )
    meta_avg_bet_size = _finite_float_or_none(
        summary.get("meta_avg_bet_size")
        if "meta_avg_bet_size" in summary
        else report.get("meta_avg_bet_size")
    )
    avg_safe_haven_weight = _finite_float_or_none(
        summary.get("avg_safe_haven_weight")
        if "avg_safe_haven_weight" in summary
        else report.get("avg_safe_haven_weight")
    )

    dsr_usable = dsr.get("ok") is not False
    dsr_prob = _finite_float_or_none(dsr.get("dsr_prob")) if dsr_usable else None
    dsr_pct = _finite_float_or_none(dsr.get("dsr_pct")) if dsr_usable else None
    if dsr_pct is None and dsr_prob is not None:
        dsr_pct = round(dsr_prob * 100.0, 2)

    pbo_usable = cscv_pbo.get("ok") is not False
    pbo = _finite_float_or_none(cscv_pbo.get("pbo")) if pbo_usable else None
    pbo_pct = _finite_float_or_none(cscv_pbo.get("pbo_pct")) if pbo_usable else None
    if pbo_pct is None and pbo is not None:
        pbo_pct = round(pbo * 100.0, 2)

    stress_2x_oos_ret = _finite_float_or_none(stress_2x.get("oos_net_return_pct"))
    stress_2x_oos_sharpe = _finite_float_or_none(stress_2x.get("oos_sharpe"))
    stress_2x_bankrupt = bool(stress_2x.get("bankrupt"))
    bankrupt = bool(summary.get("bankrupt")) or bool(report.get("bankrupt"))

    checks: list[dict[str, Any]] = []
    failed: list[str] = []

    if "min_oos_sharpe" in kc:
        thr = float(kc["min_oos_sharpe"])
        ok = oos_sharpe is not None and oos_sharpe >= thr
        checks.append({
            "metric": "oos_sharpe",
            "actual": round(oos_sharpe, 3) if oos_sharpe is not None else None,
            "threshold": thr,
            "op": ">=",
            "passed": ok,
        })
        if not ok:
            actual_txt = f"{oos_sharpe:.2f}" if oos_sharpe is not None else "unavailable"
            failed.append(f"oos_sharpe ({actual_txt}) < {thr:.2f}")

    if "min_dsr_prob" in kc:
        thr = float(kc["min_dsr_prob"])
        ok = dsr_prob is not None and dsr_prob >= thr
        checks.append({
            "metric": "dsr_prob",
            "actual": round(dsr_prob, 4) if dsr_prob is not None else None,
            "threshold": thr,
            "op": ">=",
            "passed": ok,
        })
        if not ok:
            actual_txt = f"{dsr_prob:.4f}" if dsr_prob is not None else "unavailable"
            failed.append(f"dsr_prob ({actual_txt}) < {thr:.2f}")

    if "max_pbo" in kc:
        thr = float(kc["max_pbo"])
        ok = pbo is not None and pbo <= thr
        checks.append({
            "metric": "pbo",
            "actual": round(pbo, 4) if pbo is not None else None,
            "threshold": thr,
            "op": "<=",
            "passed": ok,
        })
        if not ok:
            actual_txt = f"{pbo:.4f}" if pbo is not None else "unavailable"
            failed.append(f"pbo ({actual_txt}) > {thr:.2f}")

    if bool(kc.get("require_stress_2x_positive")):
        ok = stress_2x_oos_ret is not None and stress_2x_oos_ret > 0.0 and not stress_2x_bankrupt
        checks.append({
            "metric": "stress_2x_oos_net_return_pct",
            "actual": round(stress_2x_oos_ret, 2) if stress_2x_oos_ret is not None else None,
            "threshold": 0.0,
            "op": ">",
            "passed": ok,
        })
        if not ok:
            actual_txt = f"{stress_2x_oos_ret:.2f}%" if stress_2x_oos_ret is not None else "unavailable"
            suffix = " [bankrupt]" if stress_2x_bankrupt else ""
            failed.append(f"stress_2x_oos_net_return_pct ({actual_txt}{suffix}) <= 0.00%")

    if "max_oos_dd_pct" in kc:
        thr = float(kc["max_oos_dd_pct"])
        ok = oos_max_dd_pct is not None and oos_max_dd_pct <= thr
        checks.append({
            "metric": "oos_max_dd_pct",
            "actual": round(oos_max_dd_pct, 2) if oos_max_dd_pct is not None else None,
            "threshold": thr,
            "op": "<=",
            "passed": ok,
        })
        if not ok:
            actual_txt = f"{oos_max_dd_pct:.2f}%" if oos_max_dd_pct is not None else "unavailable"
            failed.append(f"oos_max_dd_pct ({actual_txt}) > {thr:.2f}%")

    if bankrupt:
        checks.append({
            "metric": "solvency",
            "actual": "BANKRUPT",
            "threshold": "SOLVENT",
            "op": "==",
            "passed": False,
        })
        failed.append("solvency_breach (bankrupt)")

    verdict = "SURVIVED" if (checks and not failed) else "FALSIFIED"

    # 显式构建轻量标量 metrics，物理剥离 target_weights_history / net_returns_series / timestamps_series 等大序列
    eff_preset = str(
        report.get("strategy_preset") or hyp.strategy_preset or hyp.formula_or_factor or ""
    ).strip().lower()
    uses_rebal_vol = eff_preset not in _NON_REBAL_VOL_PRESETS
    eff_fee_mode = str(report.get("execution_fee_mode") or hyp.execution_fee_mode).strip().lower()
    eff_rebal = (
        int(report.get("rebalance_bars"))
        if report.get("rebalance_bars") is not None and not isinstance(report.get("rebalance_bars"), bool)
        else (int(hyp.rebalance_bars) if uses_rebal_vol else None)
    )
    raw_rep_vol = _finite_float_or_none(report.get("vol_target_ann"))
    eff_vol_target = (
        raw_rep_vol
        if raw_rep_vol is not None
        else (float(hyp.vol_target_ann) if uses_rebal_vol else None)
    )
    raw_dsr_trials = dsr.get("n_trials")
    eff_n_trials_val = (
        int(raw_dsr_trials)
        if raw_dsr_trials is not None and not isinstance(raw_dsr_trials, bool)
        else (int(n_trials_audit) if n_trials_audit is not None else None)
    )

    metrics: dict[str, Any] = {
        "oos_sharpe": round(oos_sharpe, 3) if oos_sharpe is not None else None,
        "is_sharpe": round(is_sharpe, 3) if is_sharpe is not None else None,
        "oos_net_return_pct": round(oos_net_return_pct, 2) if oos_net_return_pct is not None else None,
        "oos_max_dd_pct": round(oos_max_dd_pct, 2) if oos_max_dd_pct is not None else None,
        "oos_calmar": round(oos_calmar, 3) if oos_calmar is not None else None,
        "dsr_prob": round(dsr_prob, 4) if dsr_prob is not None else None,
        "dsr_pct": round(dsr_pct, 2) if dsr_pct is not None else None,
        "pbo": round(pbo, 4) if pbo is not None else None,
        "pbo_pct": round(pbo_pct, 2) if pbo_pct is not None else None,
        "pbo_verdict": str(cscv_pbo.get("verdict") or ""),
        "stress_2x_oos_net_return_pct": round(stress_2x_oos_ret, 2) if stress_2x_oos_ret is not None else None,
        "stress_2x_oos_sharpe": round(stress_2x_oos_sharpe, 3) if stress_2x_oos_sharpe is not None else None,
        "stress_2x_passed": bool(
            stress_2x_oos_ret is not None and stress_2x_oos_ret > 0.0 and not stress_2x_bankrupt
        ),
        "hrp_avg_effective_n": round(hrp_avg_effective_n, 2) if hrp_avg_effective_n is not None else None,
        "bankrupt": bankrupt,
        "aligned_bars": int(report.get("aligned_bars") or 0),
        "oos_bars": int(report.get("oos_bars") or 0),
        "universe_size": int(report.get("universe_size") or fallback_universe_size),
        "fee_bps_one_way": _finite_float_or_none(report.get("fee_bps_one_way")),
        "execution_fee_mode": eff_fee_mode,
    }
    if eff_rebal is not None:
        metrics["rebalance_bars"] = eff_rebal
    if eff_vol_target is not None:
        metrics["vol_target_ann"] = round(eff_vol_target, 4)
    # 诚实回显 H_MS08 / H_MS09 专用引擎实际消费的参数
    for engine_param_key in (
        "max_open_pairs",
        "safety_margin_pct",
        "funding_ma_bars",
        "neg_exit_streak",
        "capital_multiplier",
        "hold_bars",
        "cluster_window_days",
        "min_cluster_buyers",
        "min_single_buy_usd",
    ):
        if engine_param_key in report and report[engine_param_key] is not None:
            metrics[engine_param_key] = _to_lightweight_json(report[engine_param_key])
    if eff_n_trials_val is not None:
        metrics["n_trials_audit"] = eff_n_trials_val
    if avg_safe_haven_weight is not None:
        metrics["avg_safe_haven_weight"] = round(avg_safe_haven_weight, 4)
    if ortho_corr_before is not None:
        metrics["ortho_corr_before"] = round(ortho_corr_before, 4)
    if ortho_corr_after is not None:
        metrics["ortho_corr_after"] = round(ortho_corr_after, 4)
    if meta_avg_bet_size is not None:
        metrics["meta_avg_bet_size"] = round(meta_avg_bet_size, 3)

    oi_cov = _finite_float_or_none(
        summary.get("oi_coverage_pct")
        if "oi_coverage_pct" in summary
        else report.get("oi_coverage_pct")
    )
    if oi_cov is not None:
        metrics["oi_coverage_pct"] = round(oi_cov, 2)
    if "oi_crowding_enabled" in report or "oi_crowding_enabled" in summary:
        metrics["oi_crowding_enabled"] = bool(
            summary.get("oi_crowding_enabled")
            if "oi_crowding_enabled" in summary
            else report.get("oi_crowding_enabled")
        )
    if "macro_pit_active" in report or "macro_pit_active" in summary:
        metrics["macro_pit_active"] = bool(
            summary.get("macro_pit_active")
            if "macro_pit_active" in summary
            else report.get("macro_pit_active")
        )
    macro_ratio = _finite_float_or_none(
        summary.get("macro_stress_bar_ratio")
        if "macro_stress_bar_ratio" in summary
        else report.get("macro_stress_bar_ratio")
    )
    if macro_ratio is not None:
        metrics["macro_stress_bar_ratio"] = round(macro_ratio, 4)
    if report.get("strategy_family"):
        metrics["strategy_family"] = str(report["strategy_family"])
    if "collected_events" in report and not isinstance(report.get("collected_events"), bool):
        try:
            metrics["collected_events"] = int(report["collected_events"])
        except (TypeError, ValueError):
            pass

    return verdict, checks, failed, metrics


def _load_sec_structured_events_readonly(
    db_path: Path,
    *,
    limit: int = 5000,
) -> list[dict[str, Any]]:
    """只读懒导入查询 DuckDB sec_structured_events；文件/表缺失或查询异常时优雅返回空列表。"""
    if not db_path.is_file():
        return []
    try:
        from quant_system.research_os import data_warehouse as _dw_mod

        query_fn = getattr(_dw_mod, "query_sec_structured_events", None)
        if not callable(query_fn):
            return []
        raw = query_fn(limit=limit, db_path=db_path)
        if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
            return []
        return [dict(r) for r in raw if isinstance(r, Mapping)]
    except Exception:  # noqa: BLE001
        return []


def _load_macro_pit_series_readonly(
    db_path: Path,
) -> dict[str, list[dict[str, Any]]] | None:
    """只读懒导入查询 DuckDB macro_pit_series；表缺失、为空或查询异常时优雅降级返回 None。"""
    if not db_path.is_file():
        return None
    try:
        from quant_system.research_os import data_warehouse as _dw_mod

        query_fn = getattr(_dw_mod, "query_macro_pit_series", None)
        if not callable(query_fn):
            return None
        raw = query_fn(db_path=db_path, include_revisions=True)
        if not isinstance(raw, Mapping):
            return None
        cleaned: dict[str, list[dict[str, Any]]] = {}
        for sid, rows in raw.items():
            if isinstance(rows, Sequence) and not isinstance(rows, (str, bytes)):
                valid_rows = [dict(r) for r in rows if isinstance(r, Mapping)]
                if valid_rows:
                    cleaned[str(sid)] = valid_rows
        return cleaned if cleaned else None
    except Exception:  # noqa: BLE001
        return None


def _resolve_honest_n_trials_audit(
    total_registry_hypotheses: int,
    *,
    ledger_path: Path | None = None,
) -> int:
    """诚实计算多重检验试错次数：至少 max(12, 全假说库条数 * 3)，并与 EDFS 账本累计有效试错取大值。"""
    base_n = max(12, int(total_registry_hypotheses) * 3)
    eff_ledger_path = Path(ledger_path) if ledger_path is not None else DEFAULT_EDFS_LEDGER_PATH
    ledger_n = 0
    if eff_ledger_path.is_file():
        store: TrialLedgerStore = AppendOnlyTrialLedger(eff_ledger_path)
        cum_n = float(store.get_cumulative_effective_n())
        if math.isfinite(cum_n) and cum_n > 0.0:
            ledger_n = int(cum_n)
    return max(base_n, ledger_n)


def _to_lightweight_json(obj: Any) -> Any:
    """将统计摘要转换为纯原生轻量 JSON 值，并物理剥离任何重型时间序列/权重矩阵字段。"""
    if obj is None or isinstance(obj, bool):
        return obj
    if isinstance(obj, int):
        return int(obj)
    if isinstance(obj, float):
        return float(obj) if math.isfinite(obj) else None
    if isinstance(obj, str):
        return obj
    if isinstance(obj, Mapping):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            ks = str(k)
            if ks in _HEAVY_SERIES_KEYS:
                continue
            out[ks] = _to_lightweight_json(v)
        return out
    if isinstance(obj, (list, tuple)):
        return [_to_lightweight_json(x) for x in obj]
    # 兼容 NumPy 标量（不引入 numpy 硬依赖）
    item_fn = getattr(obj, "item", None)
    if callable(item_fn) and not hasattr(obj, "__len__"):
        return _to_lightweight_json(item_fn())
    return str(obj)


def _sanitize_multi_pod_summary(
    mp_raw: Any,
    fallback_pod_ids: Sequence[str],
) -> dict[str, Any]:
    """将 Multi-Pod 风险平价母组合输出消毒为纯轻量 JSON 摘要（ok, pod_ids, summary, dsr, cscv_pbo）。"""
    base_pods = [str(p) for p in fallback_pod_ids]
    if not isinstance(mp_raw, Mapping) or not mp_raw.get("ok"):
        err_msg = (
            str(mp_raw.get("error") or "Multi-Pod 风险平价母组合计算失败")
            if isinstance(mp_raw, Mapping)
            else "Multi-Pod 引擎返回异常格式"
        )
        return {
            "ok": False,
            "pod_ids": list(mp_raw.get("pod_ids") or base_pods) if isinstance(mp_raw, Mapping) else base_pods,
            "error": err_msg,
            "summary": {},
            "dsr": {},
            "cscv_pbo": {},
        }

    raw_pods = mp_raw.get("pod_ids")
    pod_ids = (
        [str(x) for x in raw_pods]
        if isinstance(raw_pods, Sequence) and not isinstance(raw_pods, (str, bytes))
        else base_pods
    )

    raw_summary = mp_raw.get("summary") if isinstance(mp_raw.get("summary"), Mapping) else {}
    clean_summary: dict[str, Any] = _to_lightweight_json(raw_summary)

    # 兼容引擎将部分核心指标直接置于顶层的情况，统一补齐到 summary
    for top_key in (
        "diversification_ratio",
        "avg_pod_weights",
        "pod_correlation_matrix",
        "oos_sharpe",
        "is_sharpe",
        "oos_net_return_pct",
        "oos_max_dd_pct",
        "full_net_return_pct",
        "full_max_dd_pct",
        "aligned_days",
        "oos_days",
        "alignment_mode",
    ):
        if top_key in mp_raw and top_key not in clean_summary:
            clean_summary[top_key] = _to_lightweight_json(mp_raw[top_key])

    raw_dsr = mp_raw.get("dsr") if isinstance(mp_raw.get("dsr"), Mapping) else {}
    raw_pbo = mp_raw.get("cscv_pbo") if isinstance(mp_raw.get("cscv_pbo"), Mapping) else {}

    return {
        "ok": True,
        "pod_ids": pod_ids,
        "summary": clean_summary,
        "dsr": _to_lightweight_json(raw_dsr),
        "cscv_pbo": _to_lightweight_json(raw_pbo),
    }


def _extract_valid_float_series(raw: Any) -> list[float] | None:
    if raw is None or isinstance(raw, (str, bytes)):
        return None
    if not isinstance(raw, Sequence):
        tolist_fn = getattr(raw, "tolist", None)
        if callable(tolist_fn):
            raw = tolist_fn()
        else:
            return None
    if not isinstance(raw, Sequence) or len(raw) < 2:
        return None
    out: list[float] = []
    for x in raw:
        fv = _finite_float_or_none(x)
        if fv is None:
            return None
        out.append(fv)
    return out


def _extract_valid_int_series(raw: Any, expected_len: int) -> list[int] | None:
    if raw is None or isinstance(raw, (str, bytes)):
        return None
    if not isinstance(raw, Sequence):
        tolist_fn = getattr(raw, "tolist", None)
        if callable(tolist_fn):
            raw = tolist_fn()
        else:
            return None
    if not isinstance(raw, Sequence) or len(raw) != expected_len:
        return None
    out: list[int] = []
    for x in raw:
        if isinstance(x, bool):
            return None
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            return None
    return out


def _infer_dynamic_periods_per_year(
    pod_timestamps_map: Mapping[str, Sequence[int]] | None,
    *,
    market_tracks: Sequence[str] = (),
) -> float:
    """根据对齐后日历是否包含周六/周日动态判定年化周期数：含周末（7日/加密日历）返回 365.0，纯交易日返回 252.0。"""
    saw_valid_ts = False
    if isinstance(pod_timestamps_map, Mapping):
        for ts_seq in pod_timestamps_map.values():
            if not isinstance(ts_seq, Sequence) or isinstance(ts_seq, (str, bytes)):
                continue
            for raw_ts in ts_seq:
                if isinstance(raw_ts, bool):
                    continue
                try:
                    ts_sec = int(raw_ts)
                except (TypeError, ValueError):
                    continue
                if abs(ts_sec) >= 1_000_000_000_000:
                    ts_sec //= 1000
                if ts_sec <= 0:
                    continue
                saw_valid_ts = True
                if datetime.fromtimestamp(ts_sec, tz=timezone.utc).weekday() >= 5:
                    return 365.0
    if saw_valid_ts:
        return 252.0
    for track in market_tracks:
        if "crypto" in str(track or "").strip().lower():
            return 365.0
    return 252.0


def _compute_is_only_sharpe(
    rets: Sequence[float],
    *,
    oos_ratio: float = 0.20,
    periods_per_year: float = 252.0,
    oos_split_idx: int | None = None,
) -> float:
    """严格仅基于前 (1 - oos_ratio) 样本内片段计算年化 Sharpe，零 OOS 泄漏。"""
    n = len(rets)
    if n < 2:
        return 0.0
    default_cut = max(2, min(n - 1, int(n * (1.0 - max(0.05, min(0.50, float(oos_ratio)))))))
    cut = (
        min(default_cut, max(2, int(oos_split_idx)))
        if (oos_split_idx is not None and not isinstance(oos_split_idx, bool) and int(oos_split_idx) > 0)
        else default_cut
    )
    sample = [float(x) for x in rets[:cut] if isinstance(x, (int, float)) and math.isfinite(float(x))]
    if len(sample) < 2:
        return 0.0
    mean_r = sum(sample) / float(len(sample))
    var_r = sum((x - mean_r) ** 2 for x in sample) / float(len(sample) - 1)
    if not math.isfinite(var_r) or var_r <= 1e-24:
        return 0.0
    sd = math.sqrt(var_r)
    if sd <= 1e-12:
        return 0.0
    ppy = float(periods_per_year) if math.isfinite(float(periods_per_year)) and float(periods_per_year) > 0.0 else 252.0
    val = (mean_r / sd) * math.sqrt(ppy)
    return float(val) if math.isfinite(val) else 0.0


def _slice_pods_to_is_only(
    pod_returns_map: Mapping[str, Sequence[float]],
    pod_timestamps_map: Mapping[str, Sequence[int]] | None,
    *,
    oos_ratio: float = 0.20,
    pod_oos_split_map: Mapping[str, int] | None = None,
) -> tuple[dict[str, list[float]], dict[str, list[int]] | None]:
    """将各 Pod 收益与时间戳严格截断至前 (1 - oos_ratio) IS 样本，供正交去共线选择使用，彻底阻断 OOS 前视。"""
    eff_oos = max(0.05, min(0.50, float(oos_ratio)))
    split_lookup = pod_oos_split_map or {}

    if pod_timestamps_map is not None and len(pod_returns_map) >= 2:
        # 复现 _align_multi_pod_returns 的并集对齐日历 [sorted_starts[1], sorted_ends[-2]]，
        # 按母组合对齐后前 (1 - oos_ratio) 天的最后一日作为统一 IS 截止日，防止异步跨市场（如 340d 美股 + 70d 加密）
        # 各自独立切 80% 时把真实跨市场 IS 重叠期误砍至 < 10 天，同时对母组合 OOS 期绝对零窥视。
        pod_day_sets: dict[str, set[int]] = {}
        first_days: list[int] = []
        last_days: list[int] = []
        for pid, rets in pod_returns_map.items():
            tss = pod_timestamps_map.get(pid)
            if not tss or len(tss) != len(rets):
                continue
            dset: set[int] = set()
            for raw_ts in tss:
                ts_int = int(raw_ts)
                if abs(ts_int) >= 1_000_000_000_000:
                    ts_int //= 1000
                dset.add(ts_int // 86400)
            if dset:
                pod_day_sets[pid] = dset
                first_days.append(min(dset))
                last_days.append(max(dset))

        if len(first_days) >= 2:
            start_day = sorted(first_days)[1]
            end_day = sorted(last_days)[-2]
            if start_day <= end_day:
                aligned_days = sorted(
                    {d for dset in pod_day_sets.values() for d in dset if start_day <= d <= end_day}
                )
                if len(aligned_days) >= 2:
                    mp_split = max(1, min(len(aligned_days) - 1, int(len(aligned_days) * (1.0 - eff_oos))))
                    is_cutoff_day = aligned_days[mp_split - 1]
                    is_rets_aligned: dict[str, list[float]] = {}
                    is_ts_aligned: dict[str, list[int]] = {}
                    all_ok = True
                    for pid, rets in pod_returns_map.items():
                        tss = pod_timestamps_map.get(pid)
                        if tss is None or len(tss) != len(rets):
                            all_ok = False
                            break
                        kept_r: list[float] = []
                        kept_t: list[int] = []
                        for raw_t, raw_r in zip(tss, rets):
                            t_sec = int(raw_t)
                            t_norm = t_sec // 1000 if abs(t_sec) >= 1_000_000_000_000 else t_sec
                            if (t_norm // 86400) <= is_cutoff_day:
                                kept_r.append(float(raw_r))
                                kept_t.append(t_sec)
                        if not kept_r:
                            all_ok = False
                            break
                        is_rets_aligned[pid] = kept_r
                        is_ts_aligned[pid] = kept_t
                    if all_ok:
                        return is_rets_aligned, is_ts_aligned

    is_rets: dict[str, list[float]] = {}
    is_ts: dict[str, list[int]] | None = {} if pod_timestamps_map is not None else None
    for pid, rets in pod_returns_map.items():
        n = len(rets)
        default_cut = max(2, min(n - 1, int(n * (1.0 - eff_oos)))) if n >= 3 else n
        raw_split = split_lookup.get(pid)
        cut = (
            min(default_cut, max(2, int(raw_split)))
            if (raw_split is not None and not isinstance(raw_split, bool) and int(raw_split) > 0)
            else default_cut
        )
        is_rets[pid] = [float(x) for x in rets[:cut]]
        if is_ts is not None and pod_timestamps_map is not None and pid in pod_timestamps_map:
            is_ts[pid] = [int(t) for t in pod_timestamps_map[pid][:cut]]
    return is_rets, is_ts


def _compute_audit_item_params_hash(item: Mapping[str, Any]) -> str:
    """对审计条目的策略参数与代码指纹做规范化哈希，杜绝同日换参重跑被吞 trial_id 的 DSR 刷分漏洞。"""
    metrics = item.get("metrics") if isinstance(item.get("metrics"), Mapping) else {}
    canonical: dict[str, Any] = {}
    for key in (
        "evaluation_mode",
        "strategy_preset",
        "formula_or_factor",
        "market_track",
        "universe",
        "interval",
        "rebalance_bars",
        "vol_target_ann",
        "execution_fee_mode",
        "use_macro_pit",
        "rebalance_mode",
        "free_params",
        "forward_horizon",
        "default_params",
        "params",
        "code_hash",
        "code_fingerprint",
    ):
        if key in item and item[key] is not None:
            canonical[key] = _to_lightweight_json(item[key])
    metrics_params: dict[str, Any] = {}
    for mkey in (
        "execution_fee_mode",
        "rebalance_bars",
        "vol_target_ann",
        "fee_bps_one_way",
        "slippage_mult",
        "max_open_pairs",
        "safety_margin_pct",
        "funding_ma_bars",
        "neg_exit_streak",
        "capital_multiplier",
        "hold_bars",
        "cluster_window_days",
        "min_cluster_buyers",
        "min_single_buy_usd",
    ):
        if mkey in metrics and metrics[mkey] is not None:
            metrics_params[mkey] = _to_lightweight_json(metrics[mkey])
    if metrics_params:
        canonical["metrics_params"] = metrics_params
    encoded = json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]


def record_audit_to_edfs_ledger(
    audit_report: Mapping[str, Any],
    *,
    ledger_path: Path | None = None,
) -> dict[str, Any]:
    """将预注册假说审计中实际执行过的 SURVIVED/FALSIFIED 试错无偏追加至 EDFS Append-Only 账本。

    铁律：
    - 仅记账真实执行过的 SURVIVED / FALSIFIED 条目（跳过 DATA_BUILDING）；
    - 使用 (hypothesis_id + audit_day + aligned_bars + params_hash) 的确定性哈希作为幂等 trial_id，
      相同配置同日重复写入幂等去重，但同日换参/改代码重跑必生成独立 trial_id 绝不吞并计数；
    - 复用 TrialLedgerStore / AppendOnlyTrialLedger，严禁删除或覆写历史试错。
    """
    eff_path = Path(ledger_path) if ledger_path is not None else DEFAULT_EDFS_LEDGER_PATH
    store: TrialLedgerStore = AppendOnlyTrialLedger(eff_path)

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    audit_utc = str(audit_report.get("audit_utc") or now_iso).strip() or now_iso
    audit_day = audit_utc[:10] if len(audit_utc) >= 10 else now_iso[:10]
    batch_id = f"registry_audit_{audit_day.replace('-', '')}"

    raw_results = audit_report.get("results")
    entries = raw_results if isinstance(raw_results, Sequence) and not isinstance(raw_results, (str, bytes)) else []

    recorded = 0
    skipped_duplicate = 0
    for item in entries:
        if not isinstance(item, Mapping):
            continue
        verdict = str(item.get("verdict") or "").strip().upper()
        if verdict not in {"SURVIVED", "FALSIFIED"}:
            continue
        hypothesis_id = str(item.get("hypothesis_id") or "").strip()
        if not hypothesis_id:
            continue

        metrics = item.get("metrics") if isinstance(item.get("metrics"), Mapping) else {}
        raw_bars = metrics.get("aligned_bars")
        try:
            aligned_bars = int(raw_bars) if raw_bars is not None and not isinstance(raw_bars, bool) else 0
        except (TypeError, ValueError):
            aligned_bars = 0

        params_hash = _compute_audit_item_params_hash(item)
        seed = f"{hypothesis_id}|{audit_day}|{aligned_bars}|{params_hash}"
        digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]
        trial_id = f"reg_{digest}"

        if store.has_trial_id(trial_id):
            skipped_duplicate += 1
            continue

        failed_checks = item.get("failed_checks")
        if verdict == "SURVIVED":
            status_val = TrialStatus.CANDIDATE_PAPER.value
            kill_code = ""
        else:
            status_val = TrialStatus.KILLED_L3.value
            if isinstance(failed_checks, Sequence) and not isinstance(failed_checks, (str, bytes)) and failed_checks:
                kill_code = "; ".join(str(x) for x in failed_checks)[:160]
            else:
                kill_code = "FALSIFIED_KILL_CRITERIA"

        sharpe_raw = _finite_float_or_none(metrics.get("oos_sharpe"))
        dsr_score = _finite_float_or_none(metrics.get("dsr_prob"))
        fp_src = (
            f"{hypothesis_id}|{item.get('evaluation_mode', '')}|"
            f"{item.get('strategy_preset', '')}|{item.get('formula_or_factor', '')}|{params_hash}"
        )
        code_fp = hashlib.sha256(fp_src.encode("utf-8")).hexdigest()[:16]

        record = TrialRecord(
            trial_id=trial_id,
            batch_id=batch_id,
            trigger_event=TriggerEventType.MANUAL_HYPOTHESIS.value,
            hypothesis_id=hypothesis_id,
            parent_trial_id="",
            mutation_depth=0,
            max_stage_reached=FunnelStage.L3_REDTEAM.value,
            status=status_val,
            kill_reason_code=kill_code,
            effective_n_weight=1.0,
            sharpe_raw=sharpe_raw,
            dsr_score=dsr_score,
            token_cost=0,
            timestamp_utc=audit_utc,
            code_fingerprint=code_fp,
        )
        store.append(record)
        recorded += 1

    return {
        "ok": True,
        "ledger_path": str(eff_path),
        "recorded": recorded,
        "skipped_duplicate": skipped_duplicate,
        "cumulative_effective_n": float(store.get_cumulative_effective_n()),
    }


def _fail_closed_promotion(reason: str) -> dict[str, Any]:
    return {
        "ok": False,
        "error": "FAIL_CLOSED_NOT_SURVIVED",
        "reason": reason,
    }


def _reverify_metrics_against_kill_criteria(
    reg_hyp: PreRegisteredHypothesis,
    metrics: Mapping[str, Any],
) -> str | None:
    """独立回查预注册假说 kill_criteria，对 metrics 数值做 Fail-Closed 硬核重验。"""
    if reg_hyp.min_opra_days:
        return "期权防御只作研究，未开放自动晋级"
    kc = reg_hyp.kill_criteria
    if not isinstance(kc, Mapping) or not kc:
        return f"注册表假说 {reg_hyp.hypothesis_id} 缺少 kill_criteria，拒绝晋级"

    if "min_oos_sharpe" in kc:
        thr = float(kc["min_oos_sharpe"])
        actual = _finite_float_or_none(metrics.get("oos_sharpe"))
        if actual is None or actual < thr:
            return f"注册表重验失败: oos_sharpe ({actual}) < min_oos_sharpe ({thr})"

    if "min_dsr_prob" in kc:
        thr = float(kc["min_dsr_prob"])
        actual = _finite_float_or_none(metrics.get("dsr_prob"))
        if actual is None or actual < thr:
            return f"注册表重验失败: dsr_prob ({actual}) < min_dsr_prob ({thr})"

    if "max_pbo" in kc:
        thr = float(kc["max_pbo"])
        actual = _finite_float_or_none(metrics.get("pbo"))
        if actual is None or actual > thr:
            return f"注册表重验失败: pbo ({actual}) > max_pbo ({thr})"

    if bool(kc.get("require_stress_2x_positive")):
        if metrics.get("stress_2x_passed") is not True:
            return "注册表重验失败: require_stress_2x_positive 要求 stress_2x_passed=True"
        s2_ret = _finite_float_or_none(metrics.get("stress_2x_oos_net_return_pct"))
        if s2_ret is not None and s2_ret <= 0.0:
            return f"注册表重验失败: stress_2x_oos_net_return_pct ({s2_ret}) <= 0.0"

    if "max_oos_dd_pct" in kc:
        thr = float(kc["max_oos_dd_pct"])
        raw_dd = _finite_float_or_none(metrics.get("oos_max_dd_pct"))
        if raw_dd is None or abs(raw_dd) > thr:
            return f"注册表重验失败: oos_max_dd_pct ({raw_dd}) > max_oos_dd_pct ({thr})"

    if "min_oos_rank_ic" in kc:
        thr = float(kc["min_oos_rank_ic"])
        actual = _finite_float_or_none(metrics.get("oos_rank_ic"))
        if actual is None or actual < thr:
            return f"注册表重验失败: oos_rank_ic ({actual}) < min_oos_rank_ic ({thr})"

    if "min_oos_t_stat" in kc:
        thr = float(kc["min_oos_t_stat"])
        actual = _finite_float_or_none(metrics.get("oos_t_stat"))
        if actual is None or actual < thr or metrics.get("oos_t_stat_valid") is False:
            return f"注册表重验失败: oos_t_stat ({actual}) < min_oos_t_stat ({thr})"

    if "min_cta_net_return_pct" in kc:
        thr = float(kc["min_cta_net_return_pct"])
        actual = _finite_float_or_none(metrics.get("cta_net_return_pct"))
        if actual is None or actual <= thr:
            return f"注册表重验失败: cta_net_return_pct ({actual}) <= min_cta_net_return_pct ({thr})"

    return None


def promote_survivor_to_shadow_proposal(
    audit_entry: Mapping[str, Any],
    *,
    proposals_path: Path | None = None,
    registry_path: Path | None = None,
) -> dict[str, Any]:
    """Fail-Closed 幸存者影跑晋级桥：仅允许真 SURVIVED 假说生成只读 Paper-Only 影跑观察草案。

    绝对红线：
    - 严守 Fail-Closed：verdict、kill_checks 全绿、failed_checks 为空、未破产，
      且回查预注册假说库独立重验 pbo <= max_pbo / dsr_prob >= min_dsr_prob / oos_sharpe / 回撤 / 2× 压测硬门槛；
    - 任何一条门禁未通过立即返回 {"ok": False, "error": "FAIL_CLOSED_NOT_SURVIVED", "reason": ...}；
    - 仅原子写入 paper_only=True, live_unlock_allowed=False, status="PENDING_PAPER_SOAK",
      required_paper_days=90 的影跑观察草案，绝不触发任何实盘下单。
    """
    if not isinstance(audit_entry, Mapping):
        return _fail_closed_promotion("审计条目必须为字典映射对象")

    hypothesis_id = str(audit_entry.get("hypothesis_id") or "").strip()
    if not hypothesis_id:
        return _fail_closed_promotion("缺少必填字段 hypothesis_id")

    verdict = str(audit_entry.get("verdict") or "").strip().upper()
    if verdict != "SURVIVED":
        return _fail_closed_promotion(f"裁决 verdict={verdict or 'MISSING'} 非 SURVIVED，拒绝晋级影跑")

    kill_checks = audit_entry.get("kill_checks")
    if not isinstance(kill_checks, list) or len(kill_checks) == 0:
        return _fail_closed_promotion("kill_checks 缺失或为空，无法验证证伪门禁")

    for idx, chk in enumerate(kill_checks):
        if not isinstance(chk, Mapping) or chk.get("passed") is not True:
            metric_nm = str(chk.get("metric") or f"check_{idx}") if isinstance(chk, Mapping) else f"check_{idx}"
            return _fail_closed_promotion(f"kill_checks[{idx}] ({metric_nm}) 未严格通过 (passed != True)")

    failed_checks = audit_entry.get("failed_checks")
    if not isinstance(failed_checks, (list, tuple)) or len(failed_checks) > 0:
        return _fail_closed_promotion(f"failed_checks 非空或格式无效: {failed_checks!r}")

    metrics = audit_entry.get("metrics")
    if not isinstance(metrics, Mapping) or len(metrics) == 0:
        return _fail_closed_promotion("metrics 缺失或为空，拒绝无实证晋级")

    if metrics.get("bankrupt") is True or bool(metrics.get("bankrupt")):
        return _fail_closed_promotion("策略在回测或压测中触发破产 (metrics.bankrupt=True)")

    solv = metrics.get("solvency_audit")
    if isinstance(solv, Mapping) and (bool(solv.get("gp_ls_bankrupt")) or bool(solv.get("cta_bankrupt"))):
        return _fail_closed_promotion("solvency_audit 存在破产记录")

    eval_mode = str(audit_entry.get("evaluation_mode") or "").strip().lower()
    if eval_mode and eval_mode not in ALLOWED_EVALUATION_MODES:
        return _fail_closed_promotion(f"无效 evaluation_mode={eval_mode!r}，拒绝晋级影跑")
    preset_str = str(audit_entry.get("strategy_preset") or "").strip()
    has_inst_preset = bool(preset_str)
    if eval_mode == "institutional_portfolio" or (not eval_mode and has_inst_preset):
        if metrics.get("stress_2x_passed") is not True:
            return _fail_closed_promotion("institutional_portfolio 缺少有效 2× 滑点压力通过证明 (stress_2x_passed != True)")
        if _finite_float_or_none(metrics.get("pbo")) is None:
            return _fail_closed_promotion("institutional_portfolio 缺少有效有限 CSCV/PBO 指标 (pbo is None)")
        if _finite_float_or_none(metrics.get("dsr_prob")) is None:
            return _fail_closed_promotion("institutional_portfolio 缺少有效有限 DSR 置信度 (dsr_prob is None)")

    # 强制回查预注册假说库，独立重验 kill_criteria 硬门槛（堵死伪造 kill_checks 绕过 PBO/DSR/夏普/回撤红线）
    try:
        reg_hyps = load_hypothesis_registry(path=registry_path)
    except Exception as err:  # noqa: BLE001
        return _fail_closed_promotion(f"预注册假说库加载失败，无法校验 kill_criteria: {type(err).__name__}")
    reg_by_id = {h.hypothesis_id: h for h in reg_hyps}
    reg_hyp = reg_by_id.get(hypothesis_id)
    if reg_hyp is None:
        return _fail_closed_promotion(f"未在预注册假说库中找到 hypothesis_id={hypothesis_id!r}，拒绝晋级影跑")
    reverify_err = _reverify_metrics_against_kill_criteria(reg_hyp, metrics)
    if reverify_err is not None:
        return _fail_closed_promotion(reverify_err)

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    clean_metrics: dict[str, Any] = {}
    for k, v in metrics.items():
        ks = str(k)
        if ks in _HEAVY_SERIES_KEYS:
            continue
        if isinstance(v, (list, tuple)):
            continue
        clean_metrics[ks] = _to_lightweight_json(v)

    eff_preset_l = (preset_str or reg_hyp.strategy_preset or "").strip().lower()
    uses_rebal_vol = eff_preset_l not in _NON_REBAL_VOL_PRESETS
    eff_fee_mode = str(
        metrics.get("execution_fee_mode")
        or audit_entry.get("execution_fee_mode")
        or DEFAULT_EXECUTION_FEE_MODE
    ).strip().lower()

    proposal: dict[str, Any] = {
        "proposal_id": f"shadow_{hypothesis_id}",
        "hypothesis_id": hypothesis_id,
        "title_cn": str(audit_entry.get("title_cn") or ""),
        "title_en": str(audit_entry.get("title_en") or ""),
        "institution_lineage": str(audit_entry.get("institution_lineage") or ""),
        "market_track": str(audit_entry.get("market_track") or ""),
        "universe": str(audit_entry.get("universe") or ""),
        "interval": str(audit_entry.get("interval") or ""),
        "evaluation_mode": eval_mode or reg_hyp.evaluation_mode or "cross_sectional",
        "strategy_preset": preset_str or reg_hyp.strategy_preset,
        "formula_or_factor": str(audit_entry.get("formula_or_factor") or reg_hyp.formula_or_factor),
        "execution_fee_mode": eff_fee_mode,
        "verdict": "SURVIVED",
        "paper_only": True,
        "live_unlock_allowed": False,
        "status": "PENDING_PAPER_SOAK",
        "required_paper_days": REQUIRED_PAPER_SOAK_DAYS,
        "kill_checks_passed": len(kill_checks),
        "created_utc": now_iso,
        "updated_utc": now_iso,
        "metrics_snapshot": clean_metrics,
    }
    if uses_rebal_vol:
        raw_rebal = metrics.get("rebalance_bars") if "rebalance_bars" in metrics else audit_entry.get("rebalance_bars")
        eff_rebal = (
            int(raw_rebal)
            if raw_rebal is not None and not isinstance(raw_rebal, bool)
            else DEFAULT_REBALANCE_BARS
        )
        raw_vol = _finite_float_or_none(
            metrics.get("vol_target_ann") if "vol_target_ann" in metrics else audit_entry.get("vol_target_ann")
        )
        eff_vol = round(raw_vol, 4) if raw_vol is not None else DEFAULT_VOL_TARGET_ANN
        proposal["rebalance_bars"] = eff_rebal
        proposal["vol_target_ann"] = eff_vol

    target = Path(proposals_path) if proposals_path is not None else DEFAULT_SHADOW_PROPOSALS_PATH
    lock_path = target.with_suffix(target.suffix + ".lock")
    target.parent.mkdir(parents=True, exist_ok=True)

    with reentrant_file_lock(lock_path):
        existing: list[dict[str, Any]] = []
        if target.is_file():
            try:
                loaded = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    existing = [dict(x) for x in loaded if isinstance(x, Mapping)]
            except Exception:  # noqa: BLE001
                existing = []

        updated_existing = False
        new_list: list[dict[str, Any]] = []
        for item in existing:
            if str(item.get("hypothesis_id") or "").strip() == hypothesis_id:
                proposal["created_utc"] = str(item.get("created_utc") or now_iso)
                new_list.append(proposal)
                updated_existing = True
            else:
                new_list.append(item)
        if not updated_existing:
            new_list.append(proposal)

        encoded = json.dumps(new_list, ensure_ascii=False, indent=2)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=target.parent,
                prefix=".shadow-prop-",
                suffix=".tmp",
                delete=False,
            ) as fh:
                tmp_path = Path(fh.name)
                fh.write(encoded)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, target)
            tmp_path = None
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    return {
        "ok": True,
        "proposals_path": str(target),
        "paper_only": True,
        "live_unlock_allowed": False,
        "status": "PENDING_PAPER_SOAK",
        "required_paper_days": REQUIRED_PAPER_SOAK_DAYS,
        "updated_existing": updated_existing,
        "total_proposals": len(new_list),
        "proposal": proposal,
    }


def _opra_audit(hyp: PreRegisteredHypothesis, db_path: Path) -> dict[str, Any]:
    """只做独立证伪，原来的通用因子复核不能代替期权对照。"""
    from quant_system.research_os.opra_defense import DAILY_HISTORY, PARAMS, REQUIRED_DAYS, STEP, SYMBOLS, evaluate

    checks = []
    metrics = {}
    if (hyp.market_track != "tradfi" or hyp.interval != "1d" or hyp.forward_horizon != STEP
            or hyp.min_opra_days != REQUIRED_DAYS or hyp.min_bars_per_symbol != DAILY_HISTORY
            or hyp.min_symbols != len(SYMBOLS) or hyp.default_params != PARAMS
            or hyp.kill_criteria.get("min_oos_sharpe") != 0.40
            or hyp.kill_criteria.get("min_dd_reduction_pct") != 15.0):
        reason = "研究设置与预登记不符，禁止用变更的参数替换原实验"
    else:
        metrics = evaluate(db_path)
        reason = metrics["reason"]
        if metrics["enough_for_rejection"]:
            for name in ("oos_sharpe", "dd_reduction_pct"):
                actual = metrics[name]
                threshold = hyp.kill_criteria["min_" + name]
                checks.append({"metric": name, "actual": actual, "threshold": threshold,
                               "op": ">=", "passed": actual >= threshold})
            reason = "通过预设淘汰条件，仍需全新样本独立复核，不自动晋级"
    failed = [c["metric"] for c in checks if not c["passed"]]
    verdict = "FALSIFIED" if failed else "DATA_BUILDING"
    if failed:
        reason = "未达预设条件，停止该假说。未达标指标为 " + "、".join(failed)
    return {"verdict": verdict, "status": verdict, "reason": reason, "metrics": metrics,
            "kill_checks": checks, "failed_checks": failed}


def run_registry_falsification_audit(
    *,
    warehouse_path: Path | None = None,
    market_track: str | None = None,
    hypothesis_ids: Sequence[str] | None = None,
    evaluation_mode: str | None = None,
    path: Path | None = None,
    include_multi_pod: bool = False,
    record_edfs_ledger: bool = False,
    ledger_path: Path | None = None,
) -> dict[str, Any]:
    """对预注册假说库执行零未来函数、零美化的证伪审计。"""
    db_path = Path(warehouse_path) if warehouse_path is not None else DEFAULT_WAREHOUSE_PATH
    all_registry_hyps = load_hypothesis_registry(path=path)
    honest_n_trials = _resolve_honest_n_trials_audit(
        len(all_registry_hyps),
        ledger_path=ledger_path,
    )
    hyps = list(all_registry_hyps)

    if market_track is not None and str(market_track).strip():
        track = str(market_track).strip().lower()
        if track not in ALLOWED_MARKET_TRACKS:
            raise ValueError(f"无效 market_track={market_track!r}，仅允许 {sorted(ALLOWED_MARKET_TRACKS)}")
        hyps = [h for h in hyps if h.market_track == track]

    if evaluation_mode is not None and str(evaluation_mode).strip():
        mode = str(evaluation_mode).strip().lower()
        if mode not in ALLOWED_EVALUATION_MODES:
            raise ValueError(
                f"无效 evaluation_mode={evaluation_mode!r}，仅允许 {sorted(ALLOWED_EVALUATION_MODES)}"
            )
        hyps = [h for h in hyps if h.evaluation_mode == mode]

    if hypothesis_ids is not None:
        wanted = {str(x).strip() for x in hypothesis_ids if str(x).strip()}
        if wanted:
            hyps = [h for h in hyps if h.hypothesis_id in wanted]

    results: list[dict[str, Any]] = []
    counts = {"total": 0, "survived": 0, "falsified": 0, "data_building": 0}
    pod_returns_map: dict[str, list[float]] = {}
    pod_timestamps_map: dict[str, list[int]] = {}
    pod_is_scores: dict[str, float] = {}
    pod_oos_split_map: dict[str, int] = {}
    pod_tracks_map: dict[str, str] = {}
    excluded_multi_pods: list[dict[str, Any]] = []

    for hyp in hyps:
        counts["total"] += 1
        readiness = assess_hypothesis_data_readiness(hyp, warehouse_path=db_path)
        preset_eff = hyp.strategy_preset or hyp.formula_or_factor
        uses_rebal_vol = str(preset_eff or "").strip().lower() not in _NON_REBAL_VOL_PRESETS
        base_entry: dict[str, Any] = {
            "hypothesis_id": hyp.hypothesis_id,
            "title_cn": hyp.title_cn,
            "title_en": hyp.title_en,
            "institution_lineage": hyp.institution_lineage,
            "market_track": hyp.market_track,
            "universe": hyp.universe,
            "interval": hyp.interval,
            "evaluation_mode": hyp.evaluation_mode,
            "strategy_preset": hyp.strategy_preset,
            "formula_or_factor": hyp.formula_or_factor,
            "free_params": int(hyp.free_params),
            "default_params": copy.deepcopy(dict(hyp.default_params)),
            "execution_fee_mode": hyp.execution_fee_mode,
            "use_macro_pit": bool(hyp.use_macro_pit),
            "rebalance_mode": "gp_dynamic",
            "readiness": readiness,
        }
        opra_study = hyp.formula_or_factor == "opra_skew_gex_defense"
        if opra_study:
            base_entry.update(rebalance_mode="fixed", rebalance_bars=5)
        elif uses_rebal_vol:
            base_entry["rebalance_bars"] = int(hyp.rebalance_bars)
            base_entry["vol_target_ann"] = float(hyp.vol_target_ann)

        defer_sec_event_to_engine = (
            hyp.evaluation_mode == "institutional_portfolio"
            and preset_eff == "sec_event_pead_insider"
            and bool(readiness.get("bars_ready"))
        )
        if not readiness["ready"] and not defer_sec_event_to_engine:
            counts["data_building"] += 1
            building_entry: dict[str, Any] = {
                **base_entry,
                "status": "DATA_BUILDING",
                "verdict": "DATA_BUILDING",
                "metrics": {},
                "kill_checks": [],
                "failed_checks": [],
                "reason": readiness.get("gap_reason") or "数据尚未达标，严禁强行回测",
            }
            if "collected_days" in readiness and "required_days" in readiness:
                building_entry["collected_days"] = int(readiness["collected_days"])
                building_entry["required_days"] = int(readiness["required_days"])
                building_entry["metrics"] = {
                    "collected_days": int(readiness["collected_days"]),
                    "required_days": int(readiness["required_days"]),
                }
            if "collected_events" in readiness and "required_events" in readiness:
                building_entry["collected_events"] = int(readiness["collected_events"])
                building_entry["required_events"] = int(readiness["required_events"])
                building_entry["metrics"] = {
                    **building_entry["metrics"],
                    "collected_events": int(readiness["collected_events"]),
                    "required_events": int(readiness["required_events"]),
                }
            results.append(building_entry)
            continue

        if opra_study:
            evaluation = _opra_audit(hyp, db_path)
            counts[evaluation["verdict"].lower()] += 1
            results.append({**base_entry, **evaluation})
            continue

        if hyp.evaluation_mode == "institutional_portfolio":
            preset = preset_eff
            db_market = "tradfi" if hyp.market_track == "tradfi" else "crypto"
            panel = _load_warehouse_panel_readonly(
                db_market=db_market,
                interval=hyp.interval,
                warehouse_path=db_path,
                limit=hyp.load_limit,
                min_bars=hyp.min_bars_per_symbol,
            )
            if len(panel) < hyp.min_symbols:
                counts["data_building"] += 1
                results.append(
                    {
                        **base_entry,
                        "status": "DATA_BUILDING",
                        "verdict": "DATA_BUILDING",
                        "metrics": {},
                        "kill_checks": [],
                        "failed_checks": [],
                        "reason": (
                            f"本地仓 {db_market}/{hyp.interval} 有效标的仅 {len(panel)} 个"
                            f"（要求 >= {hyp.min_symbols} 个）"
                        ),
                    }
                )
                continue

            if preset == "delta_neutral_funding_carry":
                from quant_system.research_os import delta_neutral_carry_engine as _dn_mod

                dn_kwargs: dict[str, Any] = {
                    "interval": hyp.interval,
                    "run_pbo_audit": True,
                    "run_stress_2x": True,
                    "n_trials_audit": honest_n_trials,
                }
                if "max_open_pairs" in hyp.default_params:
                    dn_kwargs["max_open_pairs"] = int(hyp.default_params["max_open_pairs"])
                if "safety_margin_pct" in hyp.default_params:
                    dn_kwargs["safety_margin_pct"] = float(hyp.default_params["safety_margin_pct"])
                if "funding_ma_bars" in hyp.default_params:
                    dn_kwargs["funding_ma_bars"] = int(hyp.default_params["funding_ma_bars"])
                if "neg_exit_streak" in hyp.default_params:
                    dn_kwargs["neg_exit_streak"] = int(hyp.default_params["neg_exit_streak"])
                report = _dn_mod.run_delta_neutral_carry_backtest(panel, **dn_kwargs)
            elif preset == "sec_event_pead_insider":
                from quant_system.research_os import sec_event_alpha_engine as _sec_mod

                eff_min_events = max(1, int(hyp.min_required_events or SEC_EVENT_REQUIRED_EVENTS))
                sec_events = _load_sec_structured_events_readonly(db_path)
                sec_kwargs: dict[str, Any] = {
                    "interval": hyp.interval,
                    "min_required_events": eff_min_events,
                    "run_pbo_audit": True,
                    "run_stress_2x": True,
                    "n_trials_audit": honest_n_trials,
                }
                if "hold_bars" in hyp.default_params:
                    sec_kwargs["hold_bars"] = int(hyp.default_params["hold_bars"])
                if "cluster_window_days" in hyp.default_params:
                    sec_kwargs["cluster_window_days"] = int(hyp.default_params["cluster_window_days"])
                if "min_cluster_buyers" in hyp.default_params:
                    sec_kwargs["min_cluster_buyers"] = int(hyp.default_params["min_cluster_buyers"])
                if "min_single_buy_usd" in hyp.default_params:
                    sec_kwargs["min_single_buy_usd"] = float(hyp.default_params["min_single_buy_usd"])
                report = _sec_mod.run_sec_event_alpha_backtest(panel, sec_events, **sec_kwargs)
            else:
                eff_market = (
                    hyp.universe
                    if hyp.universe in {"tradfi", "tradfi_50", "crypto", "crypto_broad"}
                    else hyp.market_track
                )
                bt_kwargs: dict[str, Any] = {
                    "strategy_preset": preset,
                    "market": eff_market,
                    "interval": hyp.interval,
                    "rebalance_bars": hyp.rebalance_bars,
                    "vol_target_ann": hyp.vol_target_ann,
                    "execution_fee_mode": hyp.execution_fee_mode,
                    "use_hrp": True,
                    "use_meta_labeling": (preset == "lopez_meta_crypto_carry_trend"),
                    "run_pbo_audit": True,
                    "run_stress_2x": True,
                    "n_trials_audit": honest_n_trials,
                }
                if hyp.use_macro_pit:
                    bt_kwargs["macro_pit_series"] = _load_macro_pit_series_readonly(db_path)
                report = run_institutional_portfolio_backtest(panel, **bt_kwargs)

            report_status = (
                str(report.get("status") or "").strip().upper()
                if isinstance(report, Mapping)
                else ""
            )
            if not isinstance(report, Mapping) or not report.get("ok") or report_status == "DATA_BUILDING":
                counts["data_building"] += 1
                err_msg = (
                    str(report.get("error") or "多机构组合样本不足，无法执行三重防过拟合审计")
                    if isinstance(report, Mapping)
                    else "多机构组合引擎返回异常格式"
                )
                building_rec: dict[str, Any] = {
                    **base_entry,
                    "status": "DATA_BUILDING",
                    "verdict": "DATA_BUILDING",
                    "metrics": {},
                    "kill_checks": [],
                    "failed_checks": [],
                    "reason": err_msg,
                }
                if isinstance(report, Mapping) and (
                    "collected_events" in report or "required_events" in report
                ):
                    c_ev = int(report.get("collected_events") or 0)
                    r_ev = int(
                        report.get("required_events")
                        or (hyp.min_required_events or SEC_EVENT_REQUIRED_EVENTS)
                    )
                    building_rec["collected_events"] = c_ev
                    building_rec["required_events"] = r_ev
                    building_rec["metrics"] = {
                        "collected_events": c_ev,
                        "required_events": r_ev,
                    }
                elif preset == "sec_event_pead_insider":
                    c_ev = int(readiness.get("collected_events") or 0)
                    r_ev = int(
                        readiness.get("required_events")
                        or (hyp.min_required_events or SEC_EVENT_REQUIRED_EVENTS)
                    )
                    building_rec["collected_events"] = c_ev
                    building_rec["required_events"] = r_ev
                    building_rec["metrics"] = {
                        "collected_events": c_ev,
                        "required_events": r_ev,
                    }
                results.append(building_rec)
                continue

            verdict, kill_checks, failed_checks, metrics = _evaluate_institutional_kill_criteria(
                hyp,
                report,
                fallback_universe_size=len(panel),
                n_trials_audit=honest_n_trials,
            )
            if verdict == "SURVIVED":
                counts["survived"] += 1
                reason = "通过全部 80/20 OOS 盲测、DSR、CSCV/PBO、2× 滑点压力与回撤偿付门禁"
            else:
                counts["falsified"] += 1
                reason = "证伪淘汰: " + "; ".join(failed_checks)

            if include_multi_pod:
                if verdict == "SURVIVED" and not bool(metrics.get("bankrupt")):
                    raw_pod_rets = (
                        report.get("net_returns_series")
                        if report.get("net_returns_series") is not None
                        else report.get("net_returns")
                    )
                    pod_rets = _extract_valid_float_series(raw_pod_rets)
                    if pod_rets is not None:
                        pod_returns_map[hyp.hypothesis_id] = pod_rets
                        pod_tracks_map[hyp.hypothesis_id] = str(hyp.market_track)
                        pod_ts = _extract_valid_int_series(report.get("timestamps_series"), len(pod_rets))
                        if pod_ts is not None:
                            pod_timestamps_map[hyp.hypothesis_id] = pod_ts
                        raw_split = report.get("oos_split_idx")
                        split_int = (
                            int(raw_split)
                            if raw_split is not None and not isinstance(raw_split, bool)
                            else None
                        )
                        if split_int is not None and split_int > 0:
                            pod_oos_split_map[hyp.hypothesis_id] = split_int
                        # 严格 IS-only 排序分（绝不偷看 oos_sharpe / full_sharpe）
                        is_sh = _finite_float_or_none(metrics.get("is_sharpe"))
                        if is_sh is None:
                            pod_ppy = _finite_float_or_none(report.get("periods_per_year")) or (
                                365.0 if hyp.market_track == "crypto" else 252.0
                            )
                            is_sh = _compute_is_only_sharpe(
                                pod_rets,
                                oos_ratio=0.20,
                                periods_per_year=pod_ppy,
                                oos_split_idx=split_int,
                            )
                        pod_is_scores[hyp.hypothesis_id] = float(is_sh)
                else:
                    excluded_multi_pods.append({
                        "hypothesis_id": hyp.hypothesis_id,
                        "verdict": verdict,
                        "bankrupt": bool(metrics.get("bankrupt")),
                        "failed_checks": list(failed_checks),
                        "reason": reason,
                    })

            results.append(
                {
                    **base_entry,
                    "verdict": verdict,
                    "metrics": metrics,
                    "kill_checks": kill_checks,
                    "failed_checks": failed_checks,
                    "reason": reason,
                }
            )
            continue

        if hyp.formula_or_factor not in _VALID_CS_FACTORS:
            # 未实现专用评估器的假说保持数据建设状态。
            counts["data_building"] += 1
            extra_metrics: dict[str, Any] = {
                "opra_days": readiness.get("opra_days", 0),
                "opra_target_days": readiness.get("opra_target_days", OPRA_REQUIRED_DAYS),
            }
            if "collected_days" in readiness and "required_days" in readiness:
                extra_metrics["collected_days"] = int(readiness["collected_days"])
                extra_metrics["required_days"] = int(readiness["required_days"])
            results.append(
                {
                    **base_entry,
                    "status": "DATA_BUILDING",
                    "verdict": "DATA_BUILDING",
                    "metrics": extra_metrics,
                    "kill_checks": [],
                    "failed_checks": [],
                    "reason": f"因子 {hyp.formula_or_factor} 需专用评估器，当前仅完成基础数据核验",
                }
            )
            continue

        study = run_cross_sectional_study(
            market=hyp.universe if hyp.universe in {"tradfi", "tradfi_50", "crypto", "crypto_broad"} else hyp.market_track,
            interval=hyp.interval,
            factor_id=hyp.formula_or_factor,
            forward_horizon=hyp.forward_horizon,
            oos_ratio=0.20,
            rebalance_mode="gp_dynamic",
            limit=hyp.load_limit,
            min_bars_per_symbol=hyp.min_bars_per_symbol,
            warehouse_path=db_path,
        )

        if not study.get("ok"):
            counts["data_building"] += 1
            results.append(
                {
                    **base_entry,
                    "verdict": "DATA_BUILDING",
                    "metrics": {},
                    "kill_checks": [],
                    "failed_checks": [],
                    "reason": str(study.get("error") or "样本对齐不足，无法执行严格 OOS 盲测"),
                }
            )
            continue

        verdict, kill_checks, failed_checks = _evaluate_kill_criteria(hyp, study)
        if verdict == "SURVIVED":
            counts["survived"] += 1
            reason = "通过全部 80/20 OOS 盲测、Newey-West HAC 与 GP 动态净收益门禁"
        else:
            counts["falsified"] += 1
            reason = "证伪淘汰: " + "; ".join(failed_checks)

        results.append(
            {
                **base_entry,
                "verdict": verdict,
                "metrics": {
                    "oos_rank_ic": study["oos_rank_ic"],
                    "oos_t_stat": study["oos_t_stat"],
                    "oos_t_stat_valid": study["oos_t_stat_valid"],
                    "oos_hac_status": study["oos_hac_status"],
                    "cta_net_return_pct": study["cta_net_return_pct"],
                    "oos_sharpe": study["oos_sharpe"],
                    "ls_sharpe_oos": study["ls_sharpe_oos"],
                    "gp_net_return_pct": study["gp_net_return_pct"],
                    "turnover_reduction_pct": study["turnover_reduction_pct"],
                    "is_mean_ic": study["is_mean_ic"],
                    "aligned_bars": study["aligned_bars"],
                    "universe_size": study["universe_size"],
                    "fee_bps_one_way": study["fee_bps_one_way"],
                },
                "kill_checks": kill_checks,
                "failed_checks": failed_checks,
                "reason": reason,
            }
        )

    audit_report: dict[str, Any] = {
        "ok": True,
        "audit_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "warehouse_path": str(db_path),
        "rebalance_mode": "gp_dynamic",
        "oos_ratio": 0.20,
        "n_trials_audit": honest_n_trials,
        "summary": counts,
        "results": results,
    }

    if include_multi_pod:
        if len(pod_timestamps_map) >= 2:
            usable_pods = [pid for pid in pod_returns_map if pid in pod_timestamps_map]
            usable_rets = {pid: pod_returns_map[pid] for pid in usable_pods}
            usable_ts: dict[str, list[int]] | None = {pid: pod_timestamps_map[pid] for pid in usable_pods}
            usable_scores = {pid: pod_is_scores.get(pid, 0.0) for pid in usable_pods}
        else:
            usable_pods = list(pod_returns_map.keys())
            usable_rets = dict(pod_returns_map)
            usable_ts = None
            usable_scores = {pid: pod_is_scores.get(pid, 0.0) for pid in usable_pods}

        if len(usable_pods) < 2:
            audit_report["multi_pod_portfolio"] = {
                "ok": False,
                "pod_ids": usable_pods,
                "excluded_pods": excluded_multi_pods,
                "dropped_collinear_pods": [],
                "selection_sample_mode": "is_only",
                "error": f"通过证伪与偿付校验的幸存机构组合 Pod 仅 {len(usable_pods)} 个（至少需要 2 个）",
                "summary": {},
                "dsr": {},
                "cscv_pbo": {},
            }
        elif run_multi_pod_risk_parity_allocator is None:
            audit_report["multi_pod_portfolio"] = {
                "ok": False,
                "pod_ids": usable_pods,
                "excluded_pods": excluded_multi_pods,
                "dropped_collinear_pods": [],
                "selection_sample_mode": "is_only",
                "error": "Multi-Pod 风险平价母组合引擎尚未就绪",
                "summary": {},
                "dsr": {},
                "cscv_pbo": {},
            }
        else:
            try:
                is_rets, is_ts = _slice_pods_to_is_only(
                    usable_rets,
                    usable_ts,
                    oos_ratio=0.20,
                    pod_oos_split_map=pod_oos_split_map,
                )
                ortho = select_orthogonal_pods(
                    is_rets,
                    pod_timestamps_map=is_ts,
                    pod_scores=usable_scores,
                    max_corr=0.55,
                )
                if not isinstance(ortho, Mapping) or not ortho.get("ok"):
                    audit_report["multi_pod_portfolio"] = {
                        "ok": False,
                        "pod_ids": [],
                        "excluded_pods": excluded_multi_pods,
                        "dropped_collinear_pods": [],
                        "selection_sample_mode": "is_only",
                        "error": str(ortho.get("error") or "IS-only 正交去共线筛选失败")
                        if isinstance(ortho, Mapping)
                        else "IS-only 正交去共线筛选返回异常格式",
                        "summary": {},
                        "dsr": {},
                        "cscv_pbo": {},
                    }
                else:
                    raw_sel = ortho.get("selected_pod_ids")
                    selected_pods = (
                        [str(pid) for pid in raw_sel if str(pid) in usable_rets]
                        if isinstance(raw_sel, Sequence) and not isinstance(raw_sel, (str, bytes))
                        else []
                    )
                    dropped_collinear = (
                        _to_lightweight_json(list(ortho.get("dropped_collinear_pods") or []))
                        if isinstance(ortho.get("dropped_collinear_pods"), Sequence)
                        else []
                    )
                    if len(selected_pods) < 2:
                        audit_report["multi_pod_portfolio"] = {
                            "ok": False,
                            "pod_ids": selected_pods,
                            "excluded_pods": excluded_multi_pods,
                            "dropped_collinear_pods": dropped_collinear,
                            "selection_sample_mode": "is_only",
                            "error": f"IS-only 正交去共线后剩余幸存 Pod 仅 {len(selected_pods)} 个（至少需要 2 个）",
                            "summary": {},
                            "dsr": {},
                            "cscv_pbo": {},
                        }
                    else:
                        sel_rets = {pid: usable_rets[pid] for pid in selected_pods}
                        sel_ts = (
                            {pid: usable_ts[pid] for pid in selected_pods}
                            if usable_ts is not None
                            else None
                        )
                        dynamic_ppy = _infer_dynamic_periods_per_year(
                            sel_ts,
                            market_tracks=[pod_tracks_map.get(pid, "") for pid in selected_pods],
                        )
                        mp_raw = run_multi_pod_risk_parity_allocator(
                            sel_rets,
                            pod_timestamps_map=sel_ts,
                            rebalance_bars=5,
                            vol_window=30,
                            oos_ratio=0.20,
                            periods_per_year=dynamic_ppy,
                            n_trials_audit=honest_n_trials,
                        )
                        mp_clean = _sanitize_multi_pod_summary(mp_raw, selected_pods)
                        mp_clean["periods_per_year"] = round(float(dynamic_ppy), 2)
                        mp_clean["selection_sample_mode"] = "is_only"
                        mp_clean["dropped_collinear_pods"] = dropped_collinear
                        mp_clean["excluded_pods"] = excluded_multi_pods
                        audit_report["multi_pod_portfolio"] = mp_clean
            except Exception as exc:  # noqa: BLE001
                audit_report["multi_pod_portfolio"] = {
                    "ok": False,
                    "pod_ids": usable_pods,
                    "excluded_pods": excluded_multi_pods,
                    "dropped_collinear_pods": [],
                    "selection_sample_mode": "is_only",
                    "error": f"{type(exc).__name__}: {exc}",
                    "summary": {},
                    "dsr": {},
                    "cscv_pbo": {},
                }

    if record_edfs_ledger:
        audit_report["edfs_ledger_recorded"] = record_audit_to_edfs_ledger(
            audit_report,
            ledger_path=ledger_path,
        )

    return audit_report


def get_hypothesis_registry_snapshot(
    *,
    warehouse_path: Path | None = None,
    market_track: str | None = None,
    evaluation_mode: str | None = None,
    path: Path | None = None,
) -> dict[str, Any]:
    """返回全部预注册假说与实时只读数据就绪度（供 GET /api/research/hypotheses 使用）。"""
    db_path = Path(warehouse_path) if warehouse_path is not None else DEFAULT_WAREHOUSE_PATH
    target_path = Path(path) if path is not None else DEFAULT_REGISTRY_PATH
    hyps = load_hypothesis_registry(path=target_path)

    if market_track is not None and str(market_track).strip():
        track = str(market_track).strip().lower()
        if track not in ALLOWED_MARKET_TRACKS:
            raise ValueError(f"无效 market_track={market_track!r}，仅允许 {sorted(ALLOWED_MARKET_TRACKS)}")
        hyps = [h for h in hyps if h.market_track == track]

    if evaluation_mode is not None and str(evaluation_mode).strip():
        mode = str(evaluation_mode).strip().lower()
        if mode not in ALLOWED_EVALUATION_MODES:
            raise ValueError(
                f"无效 evaluation_mode={evaluation_mode!r}，仅允许 {sorted(ALLOWED_EVALUATION_MODES)}"
            )
        hyps = [h for h in hyps if h.evaluation_mode == mode]

    opra_stats = _query_warehouse_readiness_stats(db_path)
    opra_days = int(opra_stats["opra_days"])
    opra_pct = round(min(100.0, (float(opra_days) / float(OPRA_REQUIRED_DAYS)) * 100.0), 1)

    items: list[dict[str, Any]] = []
    ready_cnt = 0
    building_cnt = 0
    for hyp in hyps:
        rd = assess_hypothesis_data_readiness(hyp, warehouse_path=db_path)
        if rd["ready"]:
            ready_cnt += 1
        else:
            building_cnt += 1
        entry = hyp.to_dict()
        entry["readiness"] = rd
        items.append(entry)

    return {
        "ok": True,
        "registry_path": str(target_path),
        "warehouse_path": str(db_path),
        "total": len(items),
        "institutional_presets": list(ALLOWED_INSTITUTIONAL_STRATEGY_PRESETS),
        "opra_progress": {
            "db_exists": opra_stats["warehouse_exists"],
            "opra_days": opra_days,
            "opra_stored_days": opra_stats["opra_stored_days"],
            "opra_gap_date": opra_stats["opra_gap_date"],
            "target_days": OPRA_REQUIRED_DAYS,
            "progress_pct": opra_pct,
            "opra_symbols": int(opra_stats["opra_symbols"]),
            "latest_date": opra_stats["opra_latest_date"],
        },
        "summary": {
            "total": len(items),
            "ready": ready_cnt,
            "data_building": building_cnt,
        },
        "hypotheses": items,
    }
