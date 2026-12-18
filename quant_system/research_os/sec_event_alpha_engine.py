"""SEC 结构化事件驱动 Alpha 回测引擎（Form 4 集群/大额真买入 + 8-K PEAD，严格 PIT 零前视）。

核心设计铁律：
1. L2 纯研究层模块：仅依赖标准库、NumPy 与 `quant_system.research_os.*`，0 架构倒流；
2. 强因果 PIT（Point-in-Time）零前视：
   - 仅消费 `available_ts <= bar_ts[t]` 的历史结构化事件构建时刻 `t` 的信号，并在 `t+1` 生效执行；
   - 严禁读取未公告的 Form 4 `transactionDate`；若事件缺失 `available_ts` / `available_date`，强制 `filed_date + 1 天`；
   - 篡改任意 `t >= cut` 的未来价格或未来事件，对 `t < cut` 的权重与收益产生绝对 0 影响（max abs diff == 0.0）；
3. 诚实数据门禁：有效事件数 `< min_required_events` 时绝不伪造回测，诚实返回 `status="DATA_BUILDING"`；
4. 仅纯多头（避免散户做空借券与逼空风险）：
   - 触发后持有 `hold_bars`（默认 20 交易日），活跃事件标的按严格因果 `1 / vol_20` 逆波动率等风险加权；
   - 单票硬上限 `0.20`，组合总敞口 `<= 1.0`，无活跃事件时安全持现金；
5. 四重机构防过拟合审计：
   - 80/20 硬锁 OOS（IS / OOS / Full 完整统计）；
   - Pure-OOS Deflated Sharpe Ratio（使用真实 `n_trials_audit`）；
   - 9 邻域 `(hold_bars × min_single_buy_usd)` CSCV/PBO（带 Purge + Embargo）；
   - 2× 美股执行摩擦压测（默认 1.5 bps 单边 taker → 3.0 bps 压测）。
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import numpy as np

from quant_system.research_os.hmm_regime import _bars_per_year
from quant_system.research_os.institutional_math import compute_cscv_pbo_and_cpcv
from quant_system.research_os.institutional_portfolio_engine import (
    _align_institutional_panel,
    _canonical_base_symbol,
    _compute_segment_metrics,
    _rolling_std_causal,
    resolve_execution_fee_bps,
)
from quant_system.research_os.overfit_metrics import compute_deflated_sharpe_ratio

STRATEGY_PRESET_ID = "sec_event_pead_insider"
STRATEGY_FAMILY_ID = "SEC_EVENT_ALPHA"

_BANKRUPTCY_NAV_FLOOR: float = 0.05
_MAX_SINGLE_WEIGHT: float = 0.20
_MAX_GROSS_EXPOSURE: float = 1.0
_VOL_WINDOW_BARS: int = 20
_VOL_FLOOR: float = 1e-4
_DEFAULT_FALLBACK_DAILY_VOL: float = 0.02
_NEGATIVE_EXCLUSION_DAYS: int = 10
_PEAD_MAX_CALENDAR_LAG_DAYS: int = 7
_MIN_CLUSTER_BUY_USD: float = 25_000.0

_INSIDER_BUY_EVENT = "INSIDER_OPEN_BUY"
_EARNINGS_RELEASE_EVENT = "EARNINGS_RELEASE"
# Item 1.01 (MATERIAL_AGREEMENT) 包含融资稀释/债务展期等非纯正向协议，已从自动直买列表移除
_POSITIVE_8K_DIRECT_EVENTS: frozenset[str] = frozenset(
    ("EARNINGS_BEAT", "GUIDANCE_RAISE", "BUYBACK")
)
_NEGATIVE_RISK_EVENTS: frozenset[str] = frozenset(
    ("RESTATEMENT", "EXEC_DEPARTURE", "GUIDANCE_CUT", "EARNINGS_MISS")
)

_RE_SUMMARY_OWNER_CIK = re.compile(r"\[owner_cik=([0-9A-Za-z_-]+)\]", re.IGNORECASE)
_RE_SUMMARY_OWNER_NAME = re.compile(r"\[owner=([^\]]+)\]", re.IGNORECASE)


@dataclass(frozen=True)
class _NormalizedEvent:
    symbol: str
    event_type: str
    available_ts: int
    net_insider_usd: float
    polarity: float
    confidence: float
    form_type: str = ""
    filed_day: str = ""
    owner_identity: str = ""
    is_amendment: bool = False


def _opt_finite_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        v = float(val)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _iso_date_to_utc_ts(raw: Any) -> int | None:
    if raw is None:
        return None
    txt = str(raw).strip()
    if len(txt) < 10:
        return None
    try:
        d = date.fromisoformat(txt[:10])
    except ValueError:
        return None
    return int(datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp())


def _resolve_event_available_ts(ev: Mapping[str, Any]) -> int | None:
    """严格 PIT 解析事件生效 UTC 整秒时间戳（严禁使用 transactionDate，且强制 >= filed_ts + 86400）。"""
    raw_filed = ev.get("filed_date") or ev.get("filing_date")
    filed_ts = _iso_date_to_utc_ts(raw_filed)
    min_legal_avail_ts = (filed_ts + 86400) if (filed_ts is not None and filed_ts > 0) else None

    resolved_ts: int | None = None
    raw_ts = ev.get("available_ts")
    if raw_ts is not None and not isinstance(raw_ts, bool):
        try:
            ts_int = int(float(raw_ts))
            if ts_int > 0:
                resolved_ts = ts_int
        except (TypeError, ValueError):
            pass

    if resolved_ts is None:
        avail_ts = _iso_date_to_utc_ts(ev.get("available_date"))
        if avail_ts is not None and avail_ts > 0:
            resolved_ts = avail_ts

    if resolved_ts is None:
        if min_legal_avail_ts is not None:
            return min_legal_avail_ts
        if raw_filed is not None:
            txt = str(raw_filed).strip()
            if len(txt) >= 10:
                try:
                    d = date.fromisoformat(txt[:10]) + timedelta(days=1)
                    return int(datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp())
                except ValueError:
                    return None
        return None

    # 消费端强 PIT 防线：同时含 filed_date 时强制 effective_avail_ts = max(avail_ts, filed_ts + 86400)
    if min_legal_avail_ts is not None:
        return max(resolved_ts, min_legal_avail_ts)
    return resolved_ts


def _extract_owner_identity(ev: Mapping[str, Any]) -> str:
    """提取 Form 4 高管唯一身份键（优先 CIK，其次标准化姓名，最后兼容 summary 标签）。"""
    meta = ev.get("metadata") if isinstance(ev.get("metadata"), Mapping) else {}
    raw_cik = (
        ev.get("reporting_owner_cik")
        or ev.get("owner_cik")
        or meta.get("reporting_owner_cik")
        or meta.get("owner_cik")
        or ""
    )
    cik_s = str(raw_cik).strip()
    if not cik_s:
        summary_s = str(ev.get("summary") or "")
        m_cik = _RE_SUMMARY_OWNER_CIK.search(summary_s)
        if m_cik:
            cik_s = m_cik.group(1).strip()
    if cik_s:
        digits = re.sub(r"\D+", "", cik_s)
        norm_cik = digits.zfill(10) if digits else cik_s.upper()
        return f"cik:{norm_cik}"

    raw_name = (
        ev.get("reporting_owner_name")
        or ev.get("owner_name")
        or meta.get("reporting_owner_name")
        or meta.get("owner_name")
        or ""
    )
    name_s = str(raw_name).strip()
    if not name_s:
        summary_s = str(ev.get("summary") or "")
        m_name = _RE_SUMMARY_OWNER_NAME.search(summary_s)
        if m_name:
            name_s = m_name.group(1).strip()
    if name_s:
        norm_name = re.sub(r"\s+", " ", name_s).upper()
        return f"name:{norm_name}"
    return ""


def _normalize_structured_events(
    structured_events: Sequence[Mapping[str, Any]] | None,
) -> list[_NormalizedEvent]:
    if not structured_events:
        return []
    out: list[_NormalizedEvent] = []
    for ev in structured_events:
        if not isinstance(ev, Mapping):
            continue
        sym = str(ev.get("symbol") or "").strip().upper()
        ev_type = str(ev.get("event_type") or "").strip().upper()
        avail_ts = _resolve_event_available_ts(ev)
        if not sym or not ev_type or avail_ts is None:
            continue
        net_usd = _opt_finite_float(ev.get("net_insider_usd"))
        if net_usd is None:
            net_usd = _opt_finite_float(ev.get("net_open_market_usd"))
        pol = _opt_finite_float(ev.get("polarity"))
        conf = _opt_finite_float(ev.get("confidence"))
        form_type = str(ev.get("form_type") or "").strip().upper()
        raw_filed = str(ev.get("filed_date") or ev.get("filing_date") or "").strip()[:10]
        if len(raw_filed) < 10:
            raw_filed = datetime.fromtimestamp(max(0, int(avail_ts) - 86400), tz=UTC).strftime("%Y-%m-%d")
        owner_id = _extract_owner_identity(ev)
        is_amendment = form_type.endswith("/A")
        out.append(
            _NormalizedEvent(
                symbol=sym,
                event_type=ev_type,
                available_ts=int(avail_ts),
                net_insider_usd=float(net_usd) if net_usd is not None else 0.0,
                polarity=max(-1.0, min(1.0, float(pol))) if pol is not None else 0.0,
                confidence=max(0.0, min(1.0, float(conf))) if conf is not None else 0.5,
                form_type=form_type,
                filed_day=raw_filed,
                owner_identity=owner_id,
                is_amendment=is_amendment,
            )
        )
    out.sort(key=lambda e: (e.available_ts, e.symbol, e.event_type))
    return out


def _index_events_by_panel_columns(
    events: Sequence[_NormalizedEvent],
    panel_symbols: Sequence[str],
    min_panel_ts: int,
    max_panel_ts: int,
    cluster_window_sec: int,
) -> tuple[list[list[_NormalizedEvent]], int]:
    """将标准化事件映射到对齐面板列索引，严格过滤面板之后与早于面板新鲜度窗的陈旧事件。"""
    exact_map: dict[str, int] = {}
    base_map: dict[str, int] = {}
    for j, sym in enumerate(panel_symbols):
        u = str(sym).strip().upper()
        exact_map[u] = j
        b = _canonical_base_symbol(u)
        if b and b not in base_map:
            base_map[b] = j

    eff_cluster_sec = max(86400, int(cluster_window_sec))
    min_fresh_form4_ts = int(min_panel_ts) - eff_cluster_sec
    min_fresh_8k_ts = int(min_panel_ts) - max(_NEGATIVE_EXCLUSION_DAYS, _PEAD_MAX_CALENDAR_LAG_DAYS) * 86400

    by_col: list[list[_NormalizedEvent]] = [[] for _ in panel_symbols]
    matched_count = 0
    for ev in events:
        col = exact_map.get(ev.symbol)
        if col is None:
            col = base_map.get(_canonical_base_symbol(ev.symbol))
        if col is None:
            continue
        if ev.available_ts > max_panel_ts:
            continue
        is_form4_ev = (
            ev.event_type == _INSIDER_BUY_EVENT
            or ev.event_type.startswith("INSIDER_")
            or ev.form_type in {"4", "4/A", "FORM 4", "FORM 4/A"}
        )
        # 彻底过滤早于面板起始新鲜度窗的陈旧事件，防 5 年前事件在 t=0 诈尸满仓或虚增 collected_events
        if is_form4_ev:
            if ev.available_ts < min_fresh_form4_ts:
                continue
        elif ev.available_ts < min_fresh_8k_ts:
            continue
        by_col[col].append(ev)
        matched_count += 1

    for col_evs in by_col:
        col_evs.sort(key=lambda e: e.available_ts)
    return by_col, matched_count


def _allocate_capped_inverse_vol(
    active_cols: Sequence[int],
    vol_row: np.ndarray,
    *,
    max_single_weight: float,
    max_total_weight: float,
) -> dict[int, float]:
    """对活跃标的按 1/vol_20 逆波动率等风险加权，并严格执行单票上限与总敞口封顶（水填充）。"""
    if not active_cols or max_total_weight <= 1e-12:
        return {}
    n_act = len(active_cols)
    target_budget = min(float(max_total_weight), float(n_act) * float(max_single_weight))
    if target_budget <= 1e-12:
        return {}

    scores: dict[int, float] = {}
    for j in active_cols:
        v = float(vol_row[j])
        if (not math.isfinite(v)) or v <= 0.0:
            v = _DEFAULT_FALLBACK_DAILY_VOL
        scores[j] = 1.0 / max(v, _VOL_FLOOR)

    weights: dict[int, float] = {j: 0.0 for j in active_cols}
    free_cols = list(active_cols)
    remaining = target_budget

    for _ in range(n_act + 1):
        if not free_cols or remaining <= 1e-12:
            break
        score_sum = sum(scores[j] for j in free_cols)
        if score_sum <= 1e-15:
            break
        capped_any = False
        next_free: list[int] = []
        used_this_round = 0.0
        for j in free_cols:
            alloc = remaining * (scores[j] / score_sum)
            cand = weights[j] + alloc
            if cand >= max_single_weight - 1e-12:
                delta = max(0.0, max_single_weight - weights[j])
                weights[j] = max_single_weight
                used_this_round += delta
                capped_any = True
            else:
                next_free.append(j)
        if capped_any:
            remaining = max(0.0, remaining - used_this_round)
            free_cols = next_free
        else:
            for j in free_cols:
                weights[j] += remaining * (scores[j] / score_sum)
            remaining = 0.0
            break

    # 浮点安全护栏
    total_w = sum(weights.values())
    if total_w > max_total_weight and total_w > 1e-12:
        scale = max_total_weight / total_w
        for j in weights:
            weights[j] *= scale
    for j, w_cur in weights.items():
        weights[j] = min(max_single_weight, max(0.0, w_cur))
    return weights


def _simulate_sec_event_ledger(
    aligned: Mapping[str, Any],
    events_by_col: Sequence[Sequence[_NormalizedEvent]],
    vol_20: np.ndarray,
    *,
    hold_bars: int,
    cluster_window_days: int,
    min_cluster_buyers: int,
    min_single_buy_usd: float,
    exec_fee_rate: float,
) -> dict[str, Any]:
    """严格因果事件驱动纯多头组合账本模拟（t 决策、t+1 执行，0 前视，2x 摩擦路径同构单调）。"""
    ts_arr: np.ndarray = aligned["ts"]
    ret_1: np.ndarray = aligned["ret_1"]
    listed_mask: np.ndarray = aligned["listed_mask"]
    observed_mask: np.ndarray = aligned["observed_mask"]
    t_len = int(aligned["T"])
    n_cols = int(aligned["N"])

    ret_clean = np.where(np.isfinite(ret_1), ret_1, 0.0)
    eff_hold = max(1, int(hold_bars))
    cluster_window_sec = max(1, int(cluster_window_days)) * 86400
    neg_window_sec = _NEGATIVE_EXCLUSION_DAYS * 86400
    pead_max_lag_sec = _PEAD_MAX_CALENDAR_LAG_DAYS * 86400
    eff_min_cluster = max(1, int(min_cluster_buyers))
    eff_min_usd = max(0.0, float(min_single_buy_usd))
    eff_min_cluster_buy_usd = min(_MIN_CLUSTER_BUY_USD, eff_min_usd) if eff_min_usd > 0.0 else _MIN_CLUSTER_BUY_USD
    fee_rate = max(0.0, float(exec_fee_rate))

    weights_hist = np.zeros((t_len, n_cols), dtype=np.float64)
    net_returns = np.zeros(t_len, dtype=np.float64)
    gross_returns = np.zeros(t_len, dtype=np.float64)
    turnovers = np.zeros(t_len, dtype=np.float64)
    fee_drags = np.zeros(t_len, dtype=np.float64)
    equity_curve = np.ones(t_len, dtype=np.float64)

    # 每个标的严格因果事件指针与已见事件队列：(avail_ts, first_seen_bar, event_type, net_insider_usd, owner_id, filed_day, is_amendment)
    ptrs = [0] * n_cols
    seen_events: list[list[tuple[int, int, str, float, str, str, bool]]] = [[] for _ in range(n_cols)]
    active_until = [-1] * n_cols

    w_prev = np.zeros(n_cols, dtype=np.float64)
    nav = 1.0
    bankrupt = False
    triggered_signals = 0
    active_bars = 0

    for t in range(t_len):
        cur_ts = int(ts_arr[t])

        if bankrupt:
            weights_hist[t] = 0.0
            net_returns[t] = 0.0
            equity_curve[t] = nav
            continue

        # 1) 结算 [t-1, t] 的持仓收益与漂移权重（独立于 fee_rate，保证 2x 压测单调性）
        if t > 0:
            r_t = ret_clean[t]
            gross_ret_t = float(np.dot(w_prev, r_t))
            gross_end = 1.0 + gross_ret_t
            if (not math.isfinite(gross_end)) or gross_end <= 1e-6 or (nav * gross_end) <= _BANKRUPTCY_NAV_FLOOR:
                if (not math.isfinite(gross_end)) or gross_end <= 1e-6:
                    realized_ret = -1.0
                    nav = 0.0
                else:
                    realized_ret = max(-0.999999, gross_ret_t)
                    nav = max(0.0, nav * (1.0 + realized_ret))
                bankrupt = True
                net_returns[t] = realized_ret
                gross_returns[t] = gross_ret_t
                equity_curve[t] = nav
                w_prev = np.zeros(n_cols, dtype=np.float64)
                weights_hist[t] = 0.0
                continue

            w_drifted = (w_prev * (1.0 + r_t)) / gross_end
            if not np.all(np.isfinite(w_drifted)):
                bankrupt = True
                w_prev = np.zeros(n_cols, dtype=np.float64)
                equity_curve[t] = nav
                continue
        else:
            gross_ret_t = 0.0
            w_drifted = np.zeros(n_cols, dtype=np.float64)

        # 2) 严格因果推进：仅消费 available_ts <= cur_ts 的历史事件
        for j in range(n_cols):
            col_evs = events_by_col[j]
            p = ptrs[j]
            n_col_ev = len(col_evs)
            new_arrivals: list[tuple[int, int, str, float, str, str, bool]] = []
            while p < n_col_ev and col_evs[p].available_ts <= cur_ts:
                ev = col_evs[p]
                rec = (
                    ev.available_ts,
                    t,
                    ev.event_type,
                    ev.net_insider_usd,
                    ev.owner_identity,
                    ev.filed_day,
                    ev.is_amendment,
                )
                seen_events[j].append(rec)
                new_arrivals.append(rec)
                p += 1
            ptrs[j] = p

            if not seen_events[j]:
                continue

            # 检查过去 10 日是否存在负面避险事件（RESTATEMENT / EXEC_DEPARTURE / GUIDANCE_CUT / EARNINGS_MISS）
            neg_cutoff = cur_ts - neg_window_sec
            has_neg_10d = False
            for ev_ts, _seen_bar, ev_type, _usd, _oid, _fday, _is_amd in reversed(seen_events[j]):
                if ev_ts < neg_cutoff:
                    break
                if ev_type in _NEGATIVE_RISK_EVENTS:
                    has_neg_10d = True
                    break

            if has_neg_10d:
                # 负面避险事件屏蔽入场并立即退出已有持仓
                active_until[j] = -1
                continue

            # (a) Form 4 集群/大额真买入触发（仅在本 bar 新到达且位于 cluster_window_sec 新鲜窗口内的 INSIDER_OPEN_BUY）
            cluster_cutoff = cur_ts - cluster_window_sec
            new_insider_buys = [
                rec
                for rec in new_arrivals
                if rec[2] == _INSIDER_BUY_EVENT and rec[0] >= cluster_cutoff
            ]
            if new_insider_buys:
                distinct_buyers: set[str] = set()
                for ev_ts, _seen_bar, ev_type, usd_val, owner_id, filed_day, is_amendment in reversed(seen_events[j]):
                    if ev_ts < cluster_cutoff:
                        break
                    if ev_type != _INSIDER_BUY_EVENT:
                        continue
                    # 单笔买入必须达最低金额门槛（默认 >= $25,000），堵死 $1 拆单绕过 $250k 门禁
                    if usd_val < eff_min_cluster_buy_usd:
                        continue
                    if owner_id:
                        # 优先按不同高管身份（CIK/Name）去重，同高管多笔拆单或 4/A 修正单仅计 1 人
                        distinct_buyers.add(owner_id)
                    else:
                        # 无高管身份时：4/A 修正单不得作为独立新买家重复计数，普通 Form 4 按不同申报日期去重
                        if is_amendment:
                            continue
                        day_key = filed_day or str(ev_ts // 86400)
                        distinct_buyers.add(f"anon_day:{day_key}")
                cluster_count = len(distinct_buyers)
                max_new_buy_usd = max(rec[3] for rec in new_insider_buys)
                if cluster_count >= eff_min_cluster or max_new_buy_usd >= eff_min_usd:
                    target_end = t + eff_hold - 1
                    if target_end > active_until[j]:
                        active_until[j] = target_end
                        triggered_signals += 1

            # (b) 8-K 正向事件 / PEAD：过去 2 个交易日内出现正向事件（first_seen_bar in {t, t-1}）
            pead_ts_cutoff = cur_ts - pead_max_lag_sec
            for ev_ts, seen_bar, ev_type, _usd, _oid, _fday, _is_amd in reversed(seen_events[j]):
                if ev_ts < pead_ts_cutoff and (t - seen_bar) > 1:
                    break
                if (t - seen_bar) > 1 or ev_ts < pead_ts_cutoff:
                    continue
                if ev_type in _POSITIVE_8K_DIRECT_EVENTS:
                    target_end = seen_bar + eff_hold - 1
                    if target_end > active_until[j]:
                        active_until[j] = target_end
                        triggered_signals += 1
                elif ev_type == _EARNINGS_RELEASE_EVENT:
                    # 公告后次日收盘收益（seen_bar <= t 严格因果已知）> 0 确认正向惊喜
                    post_ret = float(ret_1[seen_bar, j])
                    if math.isfinite(post_ret) and post_ret > 0.0:
                        target_end = seen_bar + eff_hold - 1
                        if target_end > active_until[j]:
                            active_until[j] = target_end
                            triggered_signals += 1

        # 3) 构建目标权重（仅纯多头、1/vol_20 逆波动率等风险加权、单票 <= 0.20、总敞口 <= 1.0、无事件持现金）
        tradable_t = listed_mask[t] & observed_mask[t]
        halted_t = listed_mask[t] & (~observed_mask[t])

        w_new = np.zeros(n_cols, dtype=np.float64)
        w_new[halted_t] = np.maximum(0.0, w_drifted[halted_t])
        halted_gross = float(np.sum(w_new[halted_t]))
        avail_gross = max(0.0, _MAX_GROSS_EXPOSURE - halted_gross)

        active_cols = [j for j in range(n_cols) if tradable_t[j] and active_until[j] >= t]
        if active_cols and avail_gross > 1e-12:
            alloc_map = _allocate_capped_inverse_vol(
                active_cols,
                vol_20[t],
                max_single_weight=_MAX_SINGLE_WEIGHT,
                max_total_weight=avail_gross,
            )
            for j, w_val in alloc_map.items():
                w_new[j] = w_val
            active_bars += 1

        # 4) 按漂移后实际权重变化扣除美股真实摩擦
        turnover_t = float(np.sum(np.abs(w_new - w_drifted)))
        fee_cost_t = turnover_t * fee_rate
        net_ret_t = gross_ret_t - fee_cost_t

        next_nav = nav * (1.0 + net_ret_t)
        if (not math.isfinite(next_nav)) or next_nav <= _BANKRUPTCY_NAV_FLOOR:
            nav = max(0.0, next_nav) if math.isfinite(next_nav) else 0.0
            bankrupt = True
            w_new = np.zeros(n_cols, dtype=np.float64)
        else:
            nav = float(next_nav)

        w_prev = w_new
        weights_hist[t] = w_new
        net_returns[t] = net_ret_t
        gross_returns[t] = gross_ret_t
        turnovers[t] = turnover_t
        fee_drags[t] = fee_cost_t
        equity_curve[t] = nav

    return {
        "weights_hist": weights_hist,
        "net_returns": net_returns,
        "gross_returns": gross_returns,
        "turnovers": turnovers,
        "fee_drags": fee_drags,
        "equity_curve": equity_curve,
        "bankrupt": bankrupt,
        "final_nav": float(nav),
        "triggered_signals": int(triggered_signals),
        "active_bars": int(active_bars),
    }


def _build_sec_neighborhood_grid(
    hold_bars: int,
    min_single_buy_usd: float,
) -> list[tuple[int, float]]:
    """构造 9 邻域 (hold_bars × min_single_buy_usd) 网格供 CSCV/PBO 防过拟合审计。"""
    h0 = max(1, int(hold_bars))
    h_low = max(5, round(h0 * 0.5))
    if h_low == h0:
        h_low = max(1, h0 - 5) if h0 > 5 else max(1, h0 - 1)
    h_high = max(h0 + 5, round(h0 * 1.5))
    holds: list[int] = []
    for h in (h_low, h0, h_high):
        if h not in holds:
            holds.append(h)
    while len(holds) < 3:
        holds.append(holds[-1] + 5)

    u0 = max(10_000.0, float(min_single_buy_usd))
    u_low = max(5_000.0, round(u0 * 0.5, 2))
    u_high = round(u0 * 2.0, 2)
    usds: list[float] = []
    for u in (u_low, u0, u_high):
        if u not in usds:
            usds.append(u)
    while len(usds) < 3:
        usds.append(round(usds[-1] * 1.5, 2))

    return [(h, u) for h in holds[:3] for u in usds[:3]]


def _data_building_response(
    *,
    interval: str,
    collected_events: int,
    required_events: int,
) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "DATA_BUILDING",
        "strategy_preset": STRATEGY_PRESET_ID,
        "strategy_family": STRATEGY_FAMILY_ID,
        "market": "tradfi_50",
        "db_market": "tradfi",
        "interval": interval,
        "collected_events": int(collected_events),
        "required_events": int(required_events),
        "error": "insufficient_structured_events",
    }


def run_sec_event_alpha_backtest(
    panel: Mapping[str, Sequence[Mapping[str, Any]]],
    structured_events: Sequence[Mapping[str, Any]],
    *,
    interval: str = "1d",
    oos_ratio: float = 0.20,
    hold_bars: int = 20,
    cluster_window_days: int = 30,
    min_cluster_buyers: int = 2,
    min_single_buy_usd: float = 250_000.0,
    min_required_events: int = 20,
    fee_bps_one_way: float | None = None,
    slippage_mult: float = 1.0,
    run_pbo_audit: bool = True,
    run_stress_2x: bool = True,
    n_trials_audit: int = 14,
) -> dict[str, Any]:
    """执行 SEC Form 4 高管集群真买入 + 8-K PEAD 严格 PIT 组合回测与四重防过拟合审计。"""
    eff_interval = str(interval or "1d").strip().lower()
    eff_min_required = max(1, int(min_required_events))
    eff_hold = max(1, int(hold_bars))
    eff_cluster_days = max(1, int(cluster_window_days))
    eff_min_cluster = max(1, int(min_cluster_buyers))
    eff_min_buy_usd = max(0.0, float(min_single_buy_usd))
    eff_oos_ratio = max(0.05, min(0.50, float(oos_ratio)))
    eff_slippage_mult = max(0.0, float(slippage_mult))

    normalized_events = _normalize_structured_events(structured_events)
    if len(normalized_events) < eff_min_required:
        return _data_building_response(
            interval=eff_interval,
            collected_events=len(normalized_events),
            required_events=eff_min_required,
        )

    aligned = _align_institutional_panel(panel)
    if not aligned.get("ok"):
        return {
            "ok": False,
            "status": "ERROR",
            "error": str(aligned.get("error", "面板对齐失败")),
            "strategy_preset": STRATEGY_PRESET_ID,
            "strategy_family": STRATEGY_FAMILY_ID,
            "market": "tradfi_50",
            "db_market": "tradfi",
            "interval": eff_interval,
            "execution_fee_mode": "taker",
        }

    t_len = int(aligned["T"])
    n_syms = int(aligned["N"])
    min_panel_ts = int(aligned["ts"][0])
    max_panel_ts = int(aligned["ts"][-1])
    events_by_col, matched_events = _index_events_by_panel_columns(
        normalized_events,
        aligned["symbols"],
        min_panel_ts=min_panel_ts,
        max_panel_ts=max_panel_ts,
        cluster_window_sec=eff_cluster_days * 86400,
    )
    if matched_events < eff_min_required:
        return _data_building_response(
            interval=eff_interval,
            collected_events=matched_events,
            required_events=eff_min_required,
        )

    db_market = "tradfi"
    ppy = float(_bars_per_year(eff_interval, market=db_market))
    eff_fee_bps = (
        float(resolve_execution_fee_bps("tradfi", "taker"))
        if fee_bps_one_way is None
        else max(0.0, float(fee_bps_one_way))
    )
    exec_fee_rate = eff_fee_bps * 1e-4 * eff_slippage_mult

    oos_split_idx = max(1, min(t_len - 1, int(t_len * (1.0 - eff_oos_ratio))))
    oos_bars = t_len - oos_split_idx

    # 严格因果 20 日滚动波动率（PBO 9 邻域与 2x 压测共享，零未来函数）
    vol_20 = _rolling_std_causal(
        aligned["ret_1"],
        _VOL_WINDOW_BARS,
        min_periods=5,
        valid_mask=aligned["listed_mask"],
    )

    main_ledger = _simulate_sec_event_ledger(
        aligned,
        events_by_col,
        vol_20,
        hold_bars=eff_hold,
        cluster_window_days=eff_cluster_days,
        min_cluster_buyers=eff_min_cluster,
        min_single_buy_usd=eff_min_buy_usd,
        exec_fee_rate=exec_fee_rate,
    )

    net_rets: np.ndarray = main_ledger["net_returns"]
    turnovers: np.ndarray = main_ledger["turnovers"]
    weights_hist: np.ndarray = main_ledger["weights_hist"]

    is_stats = _compute_segment_metrics(net_rets[:oos_split_idx], turnovers[:oos_split_idx], ppy)
    oos_stats = _compute_segment_metrics(net_rets[oos_split_idx:], turnovers[oos_split_idx:], ppy)
    full_stats = _compute_segment_metrics(net_rets, turnovers, ppy)

    # 9 邻域 (hold_bars × min_single_buy_usd) CSCV / PBO 审计
    variant_grid = _build_sec_neighborhood_grid(eff_hold, eff_min_buy_usd)
    if run_pbo_audit:
        variant_returns: list[np.ndarray] = []
        for h_v, u_v in variant_grid:
            if h_v == eff_hold and abs(u_v - eff_min_buy_usd) <= 1e-6:
                variant_returns.append(net_rets)
                continue
            led_v = _simulate_sec_event_ledger(
                aligned,
                events_by_col,
                vol_20,
                hold_bars=h_v,
                cluster_window_days=eff_cluster_days,
                min_cluster_buyers=eff_min_cluster,
                min_single_buy_usd=u_v,
                exec_fee_rate=exec_fee_rate,
            )
            variant_returns.append(led_v["net_returns"])

        ret_matrix = np.column_stack(variant_returns)
        max_safe_pe = max(5, (t_len // 4 - 8) // 2)
        pe_bars = min(eff_hold, max_safe_pe)
        cscv_raw = compute_cscv_pbo_and_cpcv(
            ret_matrix,
            n_blocks=8,
            purge_bars=pe_bars,
            embargo_bars=pe_bars,
            periods_per_year=ppy,
        )
        cscv_pbo: dict[str, Any] = {
            k: (float(v) if isinstance(v, np.floating) else (int(v) if isinstance(v, np.integer) else v))
            for k, v in cscv_raw.items()
        }
        cscv_pbo["n_variants"] = len(variant_returns)
    else:
        cscv_pbo = {
            "ok": False,
            "skipped": True,
            "pbo": None,
            "pbo_pct": None,
            "verdict": "SKIPPED",
            "n_variants": 0,
        }

    # Pure-OOS Deflated Sharpe Ratio（严格基于纯 OOS 收益偏度/峰度与真实试验次数）
    eff_n_trials = max(1, int(n_trials_audit), len(variant_grid) if run_pbo_audit else 1)
    if oos_stats["n_obs"] >= 2:
        dsr_res = compute_deflated_sharpe_ratio(
            oos_stats["sharpe"],
            n_obs=int(oos_stats["n_obs"]),
            n_trials=eff_n_trials,
            skewness=oos_stats["skewness"],
            kurtosis=oos_stats["kurtosis"],
            periods_per_year=ppy,
            is_annualized=True,
        )
    else:
        dsr_res = {
            "dsr_prob": 0.0,
            "dsr_pct": 0.0,
            "z_score": 0.0,
            "observed_sharpe": 0.0,
            "n_trials": eff_n_trials,
            "n_obs": int(oos_stats["n_obs"]),
            "verdict": "INSUFFICIENT_OOS",
        }

    # 2× 摩擦压力测试
    if run_stress_2x:
        exec_fee_rate_2x = eff_fee_bps * 1e-4 * (2.0 * eff_slippage_mult)
        s2_ledger = _simulate_sec_event_ledger(
            aligned,
            events_by_col,
            vol_20,
            hold_bars=eff_hold,
            cluster_window_days=eff_cluster_days,
            min_cluster_buyers=eff_min_cluster,
            min_single_buy_usd=eff_min_buy_usd,
            exec_fee_rate=exec_fee_rate_2x,
        )
        s2_net = s2_ledger["net_returns"]
        s2_tv = s2_ledger["turnovers"]
        s2_oos = _compute_segment_metrics(s2_net[oos_split_idx:], s2_tv[oos_split_idx:], ppy)
        s2_full = _compute_segment_metrics(s2_net, s2_tv, ppy)
        stress_2x: dict[str, Any] = {
            "slippage_mult": round(2.0 * eff_slippage_mult, 4),
            "effective_fee_bps": round(eff_fee_bps * 2.0 * eff_slippage_mult, 4),
            "oos_net_return_pct": round(s2_oos["net_return_pct"], 2),
            "oos_sharpe": round(s2_oos["sharpe"], 3),
            "oos_max_dd_pct": round(s2_oos["max_dd_pct"], 2),
            "full_net_return_pct": round(s2_full["net_return_pct"], 2),
            "full_sharpe": round(s2_full["sharpe"], 3),
            "bankrupt": bool(s2_ledger["bankrupt"]),
            "passed": bool(
                (not bool(s2_ledger["bankrupt"]))
                and s2_oos["net_return_pct"] > 0.0
                and s2_oos["sharpe"] > 0.0
            ),
        }
    else:
        stress_2x = {
            "skipped": True,
            "slippage_mult": round(2.0 * eff_slippage_mult, 4),
            "effective_fee_bps": round(eff_fee_bps * 2.0 * eff_slippage_mult, 4),
            "oos_net_return_pct": None,
            "oos_sharpe": None,
            "oos_max_dd_pct": None,
            "full_net_return_pct": None,
            "full_sharpe": None,
            "bankrupt": False,
            "passed": None,
        }

    gross_series = np.sum(np.abs(weights_hist), axis=1)
    summary: dict[str, Any] = {
        "is_sharpe": round(is_stats["sharpe"], 3),
        "is_net_return_pct": round(is_stats["net_return_pct"], 2),
        "is_cagr_pct": round(is_stats["cagr_pct"], 2),
        "is_max_dd_pct": round(is_stats["max_dd_pct"], 2),
        "is_calmar": round(is_stats["calmar"], 3),
        "is_annual_turnover": round(is_stats["annual_turnover"], 2),
        "oos_sharpe": round(oos_stats["sharpe"], 3),
        "oos_net_return_pct": round(oos_stats["net_return_pct"], 2),
        "oos_cagr_pct": round(oos_stats["cagr_pct"], 2),
        "oos_max_dd_pct": round(oos_stats["max_dd_pct"], 2),
        "oos_calmar": round(oos_stats["calmar"], 3),
        "oos_annual_turnover": round(oos_stats["annual_turnover"], 2),
        "oos_skewness": round(oos_stats["skewness"], 3),
        "oos_kurtosis": round(oos_stats["kurtosis"], 3),
        "full_sharpe": round(full_stats["sharpe"], 3),
        "full_net_return_pct": round(full_stats["net_return_pct"], 2),
        "full_cagr_pct": round(full_stats["cagr_pct"], 2),
        "full_max_dd_pct": round(full_stats["max_dd_pct"], 2),
        "full_calmar": round(full_stats["calmar"], 3),
        "full_annual_turnover": round(full_stats["annual_turnover"], 2),
        "total_turnover": round(float(np.sum(turnovers)), 3),
        "total_fee_drag_pct": round(float(np.sum(main_ledger["fee_drags"])) * 100.0, 2),
        "avg_gross_exposure": round(float(np.mean(gross_series)), 4),
        "max_gross_exposure": round(float(np.max(gross_series)), 4),
        "min_weight_actual": round(float(np.min(weights_hist)), 6),
        "max_weight_actual": round(float(np.max(weights_hist)), 6),
        "active_bar_ratio": round(float(main_ledger["active_bars"]) / float(max(1, t_len)), 4),
        "triggered_signals": int(main_ledger["triggered_signals"]),
        "collected_events": int(matched_events),
        "bankrupt": bool(main_ledger["bankrupt"]),
    }

    net_returns_list = [float(x) for x in net_rets]
    timestamps_list = [int(x) for x in aligned["timestamps"]]

    return {
        "ok": True,
        "status": "READY",
        "strategy_preset": STRATEGY_PRESET_ID,
        "strategy_family": STRATEGY_FAMILY_ID,
        "market": "tradfi_50",
        "db_market": db_market,
        "interval": eff_interval,
        "periods_per_year": round(ppy, 2),
        "universe_size": n_syms,
        "symbols": list(aligned["symbols"]),
        "aligned_bars": t_len,
        "oos_split_idx": oos_split_idx,
        "oos_bars": oos_bars,
        "fee_bps_one_way": round(eff_fee_bps, 4),
        "execution_fee_mode": "taker",
        "slippage_mult": round(eff_slippage_mult, 4),
        "hold_bars": eff_hold,
        "cluster_window_days": eff_cluster_days,
        "min_cluster_buyers": eff_min_cluster,
        "min_single_buy_usd": round(eff_min_buy_usd, 2),
        "collected_events": int(matched_events),
        "required_events": eff_min_required,
        "triggered_signals": int(main_ledger["triggered_signals"]),
        "bankrupt": bool(main_ledger["bankrupt"]),
        "summary": summary,
        "dsr": dsr_res,
        "cscv_pbo": cscv_pbo,
        "stress_2x": stress_2x,
        "net_returns": net_returns_list,
        "net_returns_series": list(net_returns_list),
        "timestamps_series": timestamps_list,
        "equity_curve": [float(x) for x in main_ledger["equity_curve"]],
        "target_weights_history": weights_hist,
    }
