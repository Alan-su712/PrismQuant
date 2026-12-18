"""PrismQuant Phase VII (B 路线 · Execution Alpha) 确定性微观执行策略原语（Layer 2 纯数学模块）。

零历史行情拟合参数、零外部依赖（仅 Python 标准库），提供两大机构级执行算法基座：
1. Almgren & Chriss (2001) 闭式最优执行轨迹规划器 (`compute_almgren_chriss_schedule`)：
   - 基于波动率、风险厌恶（紧迫度）与临时/永久市场冲击比，求解离散双曲正弦最优执行曲线；
   - 支持单切片参与率封顶投影（水填充投影 + 最大余额守恒舍入），保证总名义严格守恒。
2. Avellaneda-Stoikov × Cont-Kukanov-Stoikov OFI 五态动态做市/追单状态机 (`compute_adaptive_maker_quote`)：
   - 状态 1 `PROTECTIVE_IOC`：保护性止损/熔断 100% 直通绕过排队；
   - 状态 2 `CROSS_IOC`：尾部时间收敛防踏空或高紧迫窄点差顺向踏空果断吃单；
   - 状态 3 `STEP_BACK_DEFENSIVE`：VPIN/逆向 OFI 毒流检测时被动退让 1~3 ticks 防击穿；
   - 状态 4 `IMPROVE_TICK`：宽点差无毒流且紧迫/排队深时盘口内嵌 1 tick 抢占队列头；
   - 状态 5 `JOIN_BBO`：稳态紧贴买一/卖一被动挂单；
   - 铁律：除 `PROTECTIVE_IOC` / `CROSS_IOC` 外，所有被动挂单强制 `post_only=True` 且严格不跨盘口（BUY < ask, SELL > bid）。
"""

from __future__ import annotations

from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
import math
from typing import Any

MAX_SCHEDULE_SLICES = 24
PROTECTIVE_IOC_SLIPPAGE = 5e-4
_MIN_POS_PRICE = 1e-12


def _safe_float(val: Any, default: float) -> float:
    if isinstance(val, bool) or val is None:
        return default
    try:
        x = float(val)
        return x if math.isfinite(x) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _safe_int(
    val: Any,
    default: int,
    *,
    lo: int | None = None,
    hi: int | None = None,
) -> int:
    if isinstance(val, bool) or val is None:
        out = default
    else:
        try:
            f = float(val)
            out = int(f) if math.isfinite(f) else default
        except (TypeError, ValueError, OverflowError):
            out = default
    if lo is not None:
        out = max(lo, out)
    if hi is not None:
        out = min(hi, out)
    return out


def _clamp(val: float, lo: float, hi: float) -> float:
    return min(hi, max(lo, val))


def _allocate_conserved_units(
    raw_units: list[float],
    target_total: int,
    *,
    cap_units: int | None = None,
) -> list[int]:
    """最大余额法（Hamilton Method）精确分配整数单位，确保总和恒等于 target_total 且不超过 cap_units。"""
    n = len(raw_units)
    if n == 0:
        return []
    if target_total <= 0:
        return [0] * n

    use_cap = cap_units is not None and cap_units >= 0 and (n * cap_units >= target_total)
    floors: list[int] = []
    remainders: list[tuple[float, int]] = []
    for idx, val in enumerate(raw_units):
        clamped = max(0.0, val)
        if use_cap and cap_units is not None:
            clamped = min(float(cap_units), clamped)
        fl = int(math.floor(clamped + 1e-12))
        if use_cap and cap_units is not None:
            fl = min(cap_units, fl)
        floors.append(fl)
        remainders.append((clamped - fl, idx))

    cur_sum = sum(floors)
    deficit = target_total - cur_sum

    if deficit > 0:
        # 按余数降序补差，同余数优先靠前切片（契合前端加速特征）
        remainders.sort(key=lambda item: (-item[0], item[1]))
        for _, idx in remainders:
            if deficit <= 0:
                break
            if use_cap and cap_units is not None and floors[idx] >= cap_units:
                continue
            floors[idx] += 1
            deficit -= 1
        # 若仍因 cap 约束存在残余差额，再线性扫描任意未满切片补齐
        if deficit > 0:
            for idx in range(n):
                if deficit <= 0:
                    break
                if use_cap and cap_units is not None:
                    room = cap_units - floors[idx]
                    if room > 0:
                        add = min(room, deficit)
                        floors[idx] += add
                        deficit -= add
                else:
                    floors[idx] += deficit
                    deficit = 0
    elif deficit < 0:
        # 浮点微偏导致超额时，按余数升序（靠后优先）扣减
        excess = -deficit
        remainders.sort(key=lambda item: (item[0], -item[1]))
        for _, idx in remainders:
            if excess <= 0:
                break
            if floors[idx] > 0:
                floors[idx] -= 1
                excess -= 1

    return floors


def _compute_raw_ac_weights(n_slices: int, kappa: float) -> list[float]:
    """数值稳定的 Almgren-Chriss (2001) 闭式切片权重计算，彻底避免大 kappa*N 时 sinh 上溢。"""
    if n_slices <= 1:
        return [1.0]
    if kappa < 1e-6:
        return [1.0 / float(n_slices)] * n_slices

    # 恒等式：sinh(kappa * (N - k)) / sinh(kappa * N)
    #       = exp(-kappa * k) * (1 - exp(-2 * kappa * (N - k))) / (1 - exp(-2 * kappa * N))
    denom = -math.expm1(-2.0 * kappa * float(n_slices))
    if denom <= 1e-15:
        return [1.0 / float(n_slices)] * n_slices

    rem_ratios: list[float] = [1.0]
    for k in range(1, n_slices):
        numer = math.exp(-kappa * float(k)) * (-math.expm1(-2.0 * kappa * float(n_slices - k)))
        rem_ratios.append(_clamp(numer / denom, 0.0, 1.0))
    rem_ratios.append(0.0)

    weights = [max(0.0, rem_ratios[k - 1] - rem_ratios[k]) for k in range(1, n_slices + 1)]
    w_sum = sum(weights)
    if w_sum <= 1e-15:
        return [1.0 / float(n_slices)] * n_slices
    return [w / w_sum for w in weights]


def _project_capped_notionals(
    total_notional: float,
    raw_weights: list[float],
    cap_notional: float,
) -> list[float]:
    """带单切片上界约束的单纯形水填充投影：保持单调前端加速且严格守恒总名义金额。"""
    n = len(raw_weights)
    if n == 0:
        return []
    if total_notional <= 0.0:
        return [0.0] * n
    if n * cap_notional < total_notional - 1e-9:
        # 即使扩片至上限仍容量不足时，采用最小峰值的均匀分摊以保持精确守恒
        return [total_notional / float(n)] * n

    vals = [total_notional * w for w in raw_weights]
    capped = [False] * n
    for _ in range(n):
        changed = False
        rem_total = total_notional
        for idx in range(n):
            if capped[idx]:
                rem_total -= cap_notional
            elif vals[idx] > cap_notional + 1e-12:
                capped[idx] = True
                vals[idx] = cap_notional
                rem_total -= cap_notional
                changed = True
        if not changed:
            break
        free_idx = [idx for idx in range(n) if not capped[idx]]
        if not free_idx:
            break
        rem_total = max(0.0, rem_total)
        free_w_sum = sum(raw_weights[idx] for idx in free_idx)
        if free_w_sum <= 1e-15:
            even = rem_total / float(len(free_idx))
            for idx in free_idx:
                vals[idx] = even
        else:
            for idx in free_idx:
                vals[idx] = rem_total * (raw_weights[idx] / free_w_sum)

    return vals


def compute_almgren_chriss_schedule(
    total_notional_usd: float,
    n_slices: int,
    *,
    sigma_bar: float = 0.005,
    urgency: float = 0.5,
    eta_bps: float = 4.0,
    gamma_bps: float = 1.5,
    max_slice_notional_usd: float | None = None,
) -> dict[str, Any]:
    """Almgren & Chriss (2001) 闭式最优执行轨迹规划器。

    - urgency 钳位 [0.0, 1.0]，映射风险厌恶系数 lambda_risk（urgency=0 时精确退化均匀 TWAP）；
    - kappa = sqrt(lambda_risk * sigma_bar^2 / max(eta_eff, 1e-8))，其中 eta_eff = max(eta - 0.5*gamma, 0.25*eta, 1e-8)；
    - 剩余库存解析轨迹 x_k = X * sinh(kappa * (N - k)) / sinh(kappa * N)（kappa < 1e-6 线性退化 1 - k/N）；
    - 若传入 max_slice_notional_usd > 0，执行参与率封顶投影（必要时自动增片，最高 24 片），同时确保总名义严格守恒。
    """
    total_notional = _clamp(_safe_float(total_notional_usd, 0.0), 0.0, 1e15)
    total_round = round(total_notional, 2)
    n_req = _safe_int(n_slices, 1, lo=1, hi=MAX_SCHEDULE_SLICES)

    u = _clamp(_safe_float(urgency, 0.5), 0.0, 1.0)
    sigma = max(1e-6, _safe_float(sigma_bar, 0.005))
    eta = max(1e-8, _safe_float(eta_bps, 4.0) * 1e-4)
    gamma = max(0.0, _safe_float(gamma_bps, 1.5) * 1e-4)
    # Almgren-Chriss (2001) 离散有效临时冲击参数 eta_tilde = eta - 0.5 * gamma * tau (tau = 1)
    eta_eff = max(eta - 0.5 * gamma, 0.25 * eta, 1e-8)

    lambda_risk = 0.0 if u <= 0.0 else 10.0 * (u * u)
    kappa = math.sqrt((lambda_risk * sigma * sigma) / max(eta_eff, 1e-8)) if lambda_risk > 0.0 else 0.0

    cap: float | None = None
    if max_slice_notional_usd is not None:
        cap_raw = _safe_float(max_slice_notional_usd, -1.0)
        if cap_raw > 0.0:
            cap = cap_raw

    # 若触发单切片参与率上限，自动增片至满足可行覆盖（硬上限 24 片）
    n_eff = n_req
    cap_cents: int | None = None
    if cap is not None and total_round > 0.0:
        cap_cents_floor = int(math.floor(cap * 100.0 + 1e-9))
        if cap_cents_floor > 0:
            cap_cents = cap_cents_floor
            eff_cap_for_cents = cap_cents_floor / 100.0
            min_needed = int(math.ceil((total_round / eff_cap_for_cents) - 1e-12))
        else:
            min_needed = int(math.ceil((total_notional / cap) - 1e-12))
        n_eff = min(MAX_SCHEDULE_SLICES, max(n_req, min_needed))

    raw_weights = _compute_raw_ac_weights(n_eff, kappa)

    if total_notional > 0.0:
        if cap is not None:
            proj_vals = _project_capped_notionals(total_notional, raw_weights, cap)
        else:
            proj_vals = [total_notional * w for w in raw_weights]
        cont_weights = [v / total_notional for v in proj_vals]
    else:
        proj_vals = [0.0] * n_eff
        cont_weights = list(raw_weights)

    # 最大余额法守恒舍入（金额按 0.01 USD 分精度精确守恒，权重按 1e-6 精度精确守恒）
    total_cents = int(round(total_round * 100.0))
    scale_to_round = (total_round / total_notional) if total_notional > 0.0 else 0.0
    raw_cents = [v * scale_to_round * 100.0 for v in proj_vals]
    alloc_cents = _allocate_conserved_units(raw_cents, total_cents, cap_units=cap_cents)
    slice_notionals = [round(c / 100.0, 2) for c in alloc_cents]

    weight_units = _allocate_conserved_units([w * 1_000_000.0 for w in cont_weights], 1_000_000)
    slice_weights = [round(u_w / 1_000_000.0, 6) for u_w in weight_units]

    rem_cents = total_cents
    remaining_trajectory = [round(rem_cents / 100.0, 2)]
    for c_part in alloc_cents:
        rem_cents = max(0, rem_cents - c_part)
        remaining_trajectory.append(round(rem_cents / 100.0, 2))

    front_load_ratio = round(slice_weights[0] / (1.0 / float(n_eff)), 4)

    return {
        "ok": True,
        "total_notional_usd": total_round,
        "n_slices": n_eff,
        "kappa": round(kappa, 6),
        "front_load_ratio": front_load_ratio,
        "slice_notionals": slice_notionals,
        "slice_weights": slice_weights,
        "remaining_trajectory": remaining_trajectory,
    }


def _price_decimals(tick: float, ref_price: float | None = None) -> int:
    """根据 tick 与参考价格自适应计算有效小数位数，防止微价资产（如 4e-7）舍入归零。"""
    dec = 6
    if tick > 0.0 and math.isfinite(tick):
        dec = max(dec, int(math.ceil(-math.log10(max(tick, 1e-14)))) + 2)
    if ref_price is not None and ref_price > 0.0 and math.isfinite(ref_price):
        dec = max(dec, int(math.ceil(-math.log10(max(ref_price * 1e-4, 1e-14)))) + 2)
    return max(6, min(14, dec))


def _round_positive(raw_price: float, decimals: int) -> float:
    """按自适应精度舍入并确保严格 > 0（绝不对微价币归零）。"""
    safe_raw = max(_MIN_POS_PRICE, _safe_float(raw_price, _MIN_POS_PRICE))
    d = max(6, min(14, int(decimals)))
    val = round(safe_raw, d)
    if val > 0.0:
        return val
    # 极端微价兜底：按数值量级扩展有效数字
    extra_d = min(16, max(d, int(math.ceil(-math.log10(safe_raw))) + 4))
    val2 = round(safe_raw, extra_d)
    return val2 if val2 > 0.0 else safe_raw


def _quantize_to_grid(
    raw_price: float,
    step: Decimal,
    *,
    rounding: str,
) -> float:
    d_raw = Decimal(str(max(_MIN_POS_PRICE, raw_price)))
    steps = int((d_raw / step).to_integral_value(rounding=rounding))
    steps = max(1, steps)
    return float(Decimal(steps) * step)


def _round_post_only_safe(
    raw_price: float,
    *,
    side_u: str,
    bid_f: float,
    ask_f: float,
    decimals: int,
    explicit_tick: float | None = None,
) -> float:
    """对 Post-Only 价格执行网格安全量化，严守 BUY < ask、SELL > bid、严格 > 0 且杜绝 16 位浮点毛刺。

    - 若传入显式 `explicit_tick > 0`，严格按 floor（BUY）/ ceil（SELL）落在 `explicit_tick` 整数倍网格上；
    - 否则按 `10 ** (-decimals)` 干净十进制网格安全截断，永不调用 `math.nextafter`。
    """
    safe_raw = max(_MIN_POS_PRICE, _safe_float(raw_price, _MIN_POS_PRICE))
    safe_bid = max(_MIN_POS_PRICE, _safe_float(bid_f, _MIN_POS_PRICE))
    safe_ask = max(_MIN_POS_PRICE, _safe_float(ask_f, _MIN_POS_PRICE))

    use_explicit = (
        explicit_tick is not None
        and math.isfinite(explicit_tick)
        and explicit_tick > 0.0
    )
    if use_explicit and explicit_tick is not None:
        d_tick = Decimal(str(explicit_tick))
        d_raw = Decimal(str(safe_raw))
        if side_u == "BUY":
            d_ask = Decimal(str(safe_ask))
            n_max = int((d_ask / d_tick).to_integral_value(rounding=ROUND_CEILING)) - 1
            if n_max >= 1:
                n_raw = int((d_raw / d_tick).to_integral_value(rounding=ROUND_FLOOR))
                n_sel = max(1, min(n_raw, n_max))
                cand = float(Decimal(n_sel) * d_tick)
                if 0.0 < cand < safe_ask:
                    return cand
        else:
            d_bid = Decimal(str(safe_bid))
            n_min = int((d_bid / d_tick).to_integral_value(rounding=ROUND_FLOOR)) + 1
            n_raw = int((d_raw / d_tick).to_integral_value(rounding=ROUND_CEILING))
            n_sel = max(1, n_raw, n_min)
            cand = float(Decimal(n_sel) * d_tick)
            if cand > safe_bid:
                return cand

    # 无显式 tick（或极端病理 ask <= explicit_tick）时，按干净十进制网格安全截断
    eff_dec = max(6, min(14, int(decimals)))
    if side_u == "BUY":
        while eff_dec < 14 and safe_ask <= (10.0 ** (-eff_dec)) * 2.0:
            eff_dec += 1
        d_step = Decimal(10) ** (-eff_dec)
        d_ask = Decimal(str(safe_ask))
        d_raw = Decimal(str(safe_raw))
        n_max = int((d_ask / d_step).to_integral_value(rounding=ROUND_CEILING)) - 1
        if n_max >= 1:
            n_raw = int((d_raw / d_step).to_integral_value(rounding=ROUND_FLOOR))
            n_sel = max(1, min(n_raw, n_max))
            cand = float(Decimal(n_sel) * d_step)
            if 0.0 < cand < safe_ask:
                return cand
        return _round_positive(safe_ask * 0.9999, min(14, eff_dec + 2))

    while eff_dec < 14 and safe_bid <= (10.0 ** (-eff_dec)) * 2.0:
        eff_dec += 1
    d_step = Decimal(10) ** (-eff_dec)
    d_bid = Decimal(str(safe_bid))
    d_raw = Decimal(str(safe_raw))
    n_min = int((d_bid / d_step).to_integral_value(rounding=ROUND_FLOOR)) + 1
    n_raw = int((d_raw / d_step).to_integral_value(rounding=ROUND_CEILING))
    n_sel = max(1, n_raw, n_min)
    cand = float(Decimal(n_sel) * d_step)
    if cand > safe_bid:
        return cand
    return _round_positive(safe_bid * 1.0001, min(14, eff_dec + 2))


def compute_adaptive_maker_quote(
    *,
    side: str,
    bid: float,
    ask: float,
    bid_depth_usd: float = 50_000.0,
    ask_depth_usd: float = 50_000.0,
    tick_size: float | None = None,
    ofi: float = 0.0,
    vpin: float = 0.0,
    sigma_bps: float = 15.0,
    remaining_ratio: float = 1.0,
    elapsed_steps: int = 0,
    horizon_steps: int = 6,
    urgency: float = 0.5,
    queue_ahead_usd: float | None = None,
    is_protective_exit: bool = False,
) -> dict[str, Any]:
    """五态 Avellaneda-Stoikov × Cont-Kukanov-Stoikov OFI 动态挂单/追单状态机。

    优先级严格为：
      1. PROTECTIVE_IOC（保护性止损 100% 直通绕过排队）
      2. CROSS_IOC（尾部收敛防踏空 / 高紧迫窄点差顺向踏空 / AS 保留价显著跨越对手盘）
      3. STEP_BACK_DEFENSIVE（倒挂盘口保护 / 逆向毒流或高波保留价外拉按保留价退守，post_only=True）
      4. IMPROVE_TICK（宽点差无毒流且保留价支持内嵌时按保留价激进度内嵌，严守不跨盘口，post_only=True）
      5. JOIN_BBO（稳态紧贴 BBO；锁盘严格按显式 tick 网格退守，post_only=True）
    """
    side_u = "BUY" if str(side).strip().upper() in {"BUY", "LONG", "B"} else "SELL"
    side_sign = 1.0 if side_u == "BUY" else -1.0

    raw_bid_in = _safe_float(bid, -1.0)
    raw_ask_in = _safe_float(ask, -1.0)
    if raw_bid_in <= 0.0 and raw_ask_in <= 0.0:
        raw_bid_f, raw_ask_f = 1.0, 1.0
    elif raw_bid_in <= 0.0:
        raw_bid_f = raw_ask_in
        raw_ask_f = raw_ask_in
    elif raw_ask_in <= 0.0:
        raw_bid_f = raw_bid_in
        raw_ask_f = raw_bid_in
    else:
        raw_bid_f = raw_bid_in
        raw_ask_f = raw_ask_in

    crossed_book = raw_bid_f > raw_ask_f
    mid = 0.5 * (raw_bid_f + raw_ask_f)
    # 严禁静默互换倒挂盘口：倒挂时 spread=0，后续显式标记 crossed_book_detected=True 并采用保守双边边界
    bid_f = raw_bid_f
    ask_f = raw_ask_f
    spread = 0.0 if crossed_book else max(0.0, ask_f - bid_f)
    spread_bps = (spread / max(mid, _MIN_POS_PRICE)) * 1e4

    # 若调用方显式指定正 tick_size 则严格遵循；否则按 mid 相对尺度推导（严禁 1e-6 硬下限毁掉微价资产）
    explicit_tick_raw = _safe_float(tick_size, -1.0) if tick_size is not None else -1.0
    explicit_tick: float | None = explicit_tick_raw if explicit_tick_raw > 0.0 else None
    if explicit_tick is not None:
        tick = explicit_tick
    else:
        default_tick = max(_MIN_POS_PRICE, mid * 1e-4)
        tick = min(default_tick, max(_MIN_POS_PRICE, spread * 0.5)) if spread > 0.0 else default_tick
    decimals = _price_decimals(tick, ref_price=mid)

    bid_d = max(0.0, _safe_float(bid_depth_usd, 50_000.0))
    ask_d = max(0.0, _safe_float(ask_depth_usd, 50_000.0))
    same_side_depth = bid_d if side_u == "BUY" else ask_d

    depth_ofi = (bid_d - ask_d) / max(bid_d + ask_d, 1e-9)
    ofi_c = _clamp(_safe_float(ofi, 0.0), -1.0, 1.0)
    eff_ofi = _clamp(0.6 * ofi_c + 0.4 * depth_ofi, -1.0, 1.0)

    vpin_c = _clamp(_safe_float(vpin, 0.0), 0.0, 1.0)
    sigma_b = _clamp(_safe_float(sigma_bps, 15.0), 0.1, 5_000.0)
    rem_ratio = _clamp(_safe_float(remaining_ratio, 1.0), 0.0, 1.0)
    h_steps = _safe_int(horizon_steps, 6, lo=1, hi=10_000)
    e_steps = _safe_int(elapsed_steps, 0, lo=0, hi=1_000_000)
    rem_steps = h_steps - e_steps
    u = _clamp(_safe_float(urgency, 0.5), 0.0, 1.0)
    queue_ahead = None if queue_ahead_usd is None else max(0.0, _safe_float(queue_ahead_usd, 0.0))

    # Avellaneda-Stoikov (2008) × Cont-Kukanov-Stoikov OFI 风险调整保留价：
    #   r = mid * (1 + [side_sign * gamma * sigma^2 * tau * q_rem + ofi_drift - side_sign * vpin_defense])
    tau = max(0.0, 1.0 - (float(e_steps) / float(h_steps)))
    tau_as = max(0.15, tau)
    sigma = sigma_b * 1e-4
    gamma_as = 2.5 + 17.5 * u
    as_inv_shift_bps = side_sign * (gamma_as * sigma * sigma * tau_as * rem_ratio) * 1e4
    ofi_drift_bps = eff_ofi * (0.30 * spread_bps + 0.16 * sigma_b + 0.004 * sigma_b * sigma_b)
    vpin_defense_bps = -side_sign * max(0.0, vpin_c - 0.50) * (0.60 * sigma_b + 0.015 * sigma_b * sigma_b)
    total_shift_bps = _clamp(as_inv_shift_bps + ofi_drift_bps + vpin_defense_bps, -3_000.0, 3_000.0)
    reservation_price = max(_MIN_POS_PRICE, mid * (1.0 + total_shift_bps * 1e-4))
    res_px_out = _round_positive(reservation_price, decimals)
    mid_px_out = _round_positive(mid, decimals)

    adverse_ofi = (-eff_ofi) if side_u == "BUY" else eff_ofi
    toxic = (vpin_c >= 0.65) or (side_u == "BUY" and eff_ofi <= -0.35) or (side_u == "SELL" and eff_ofi >= 0.35)
    runaway = (side_u == "BUY" and eff_ofi >= 0.45) or (side_u == "SELL" and eff_ofi <= -0.45)

    # 保留价相对盘口的真实偏移量（直接驱动下游状态机与挂单价）
    safe_low_px = min(raw_bid_f, raw_ask_f)
    safe_high_px = max(raw_bid_f, raw_ask_f)
    bbo_price = (safe_low_px if side_u == "BUY" else safe_high_px) if crossed_book else (bid_f if side_u == "BUY" else ask_f)
    opp_price = (safe_high_px if side_u == "BUY" else safe_low_px) if crossed_book else (ask_f if side_u == "BUY" else bid_f)

    res_cross_opp_bps = side_sign * (reservation_price - opp_price) / max(mid, _MIN_POS_PRICE) * 1e4
    res_pullback_ticks = max(0.0, side_sign * (bbo_price - reservation_price) / max(tick, _MIN_POS_PRICE))
    res_aggression_ticks = side_sign * (reservation_price - mid) / max(tick, _MIN_POS_PRICE)

    # 状态 1：PROTECTIVE_IOC（保护性止损铁律——永远第一位 100% 立即绕过排队，微价币绝不归零）
    if is_protective_exit:
        raw_lim = opp_price * (1.0 + PROTECTIVE_IOC_SLIPPAGE) if side_u == "BUY" else opp_price * (1.0 - PROTECTIVE_IOC_SLIPPAGE)
        if explicit_tick is not None and raw_lim > explicit_tick:
            limit_price = _quantize_to_grid(
                raw_lim,
                Decimal(str(explicit_tick)),
                rounding=ROUND_CEILING if side_u == "BUY" else ROUND_FLOOR,
            )
        else:
            limit_price = _round_positive(raw_lim, decimals)
        offset_ticks = side_sign * (limit_price - bbo_price) / max(tick, _MIN_POS_PRICE)
        reasons_prot = ["protective_exit_bypass"]
        if crossed_book:
            reasons_prot.append("crossed_book_detected")
        return {
            "action": "PROTECTIVE_IOC",
            "post_only": False,
            "limit_price": limit_price,
            "reservation_price": res_px_out,
            "mid_price": mid_px_out,
            "spread_bps": round(spread_bps, 4),
            "offset_from_bbo_ticks": round(offset_ticks, 4),
            "expected_fill_prob": 0.99,
            "toxic_flow_detected": bool(toxic),
            "crossed_book_detected": bool(crossed_book),
            "reasons": reasons_prot,
        }

    # 倒挂盘口保护（bid > ask）：显式标记 crossed_book_detected=True 并采用保守 Post-Only 价格，绝不静默互换
    if crossed_book:
        step_k_cb = max(1, min(6, 1 + int(math.floor(res_pullback_ticks / 2.0))))
        if side_u == "BUY":
            raw_lim = safe_low_px - step_k_cb * tick
            if raw_lim <= 0.0:
                raw_lim = safe_low_px * 0.999
        else:
            raw_lim = safe_high_px + step_k_cb * tick
        limit_price = _round_post_only_safe(
            raw_lim,
            side_u=side_u,
            bid_f=safe_high_px,
            ask_f=safe_low_px,
            decimals=decimals,
            explicit_tick=explicit_tick,
        )
        offset_ticks = side_sign * (limit_price - bbo_price) / max(tick, _MIN_POS_PRICE)
        return {
            "action": "STEP_BACK_DEFENSIVE",
            "post_only": True,
            "limit_price": limit_price,
            "reservation_price": res_px_out,
            "mid_price": mid_px_out,
            "spread_bps": 0.0,
            "offset_from_bbo_ticks": round(offset_ticks, 4),
            "expected_fill_prob": 0.25,
            "toxic_flow_detected": bool(toxic),
            "crossed_book_detected": True,
            "reasons": ["crossed_book_defensive", f"defensive_step_back_{step_k_cb}t"],
        }

    # 状态 2：CROSS_IOC（尾部收敛防踏空 / 高紧迫窄点差顺向踏空 / AS 保留价显著跨越对手盘）
    terminal_cross = (rem_steps <= 1) and (rem_ratio > 0.05)
    runaway_cross = (u >= 0.85) and (spread_bps <= 6.0) and runaway
    reservation_cross = (
        (not toxic)
        and (rem_ratio > 0.05)
        and (res_cross_opp_bps >= max(4.0, 0.75 * spread_bps))
        and (u >= 0.30 or res_cross_opp_bps >= max(10.0, 1.5 * spread_bps))
    )
    if terminal_cross or runaway_cross or reservation_cross:
        raw_lim = ask_f if side_u == "BUY" else bid_f
        if explicit_tick is not None and raw_lim > explicit_tick:
            limit_price = _quantize_to_grid(
                raw_lim,
                Decimal(str(explicit_tick)),
                rounding=ROUND_CEILING if side_u == "BUY" else ROUND_FLOOR,
            )
        else:
            limit_price = _round_positive(raw_lim, decimals)
        reasons: list[str] = []
        if terminal_cross:
            reasons.append("terminal_horizon_sweep")
        if runaway_cross:
            reasons.append("urgent_runaway_cross")
        if reservation_cross:
            reasons.append("reservation_price_cross")
        offset_ticks = side_sign * (limit_price - bbo_price) / max(tick, _MIN_POS_PRICE)
        return {
            "action": "CROSS_IOC",
            "post_only": False,
            "limit_price": limit_price,
            "reservation_price": res_px_out,
            "mid_price": mid_px_out,
            "spread_bps": round(spread_bps, 4),
            "offset_from_bbo_ticks": round(offset_ticks, 4),
            "expected_fill_prob": 0.96,
            "toxic_flow_detected": bool(toxic),
            "crossed_book_detected": False,
            "reasons": reasons,
        }

    # 状态 3：STEP_BACK_DEFENSIVE（毒流或高波保留价外拉——由保留价与毒流共同确定退守深度，严格 post_only=True）
    res_defensive_trigger = (vpin_c >= 0.55 or adverse_ofi >= 0.20) and (res_pullback_ticks >= 1.0)
    if toxic or res_defensive_trigger:
        toxic_k = 1
        if vpin_c >= 0.80 or adverse_ofi >= 0.60 or (vpin_c >= 0.65 and adverse_ofi >= 0.35):
            toxic_k = 2
        if vpin_c >= 0.90 or adverse_ofi >= 0.80 or (vpin_c >= 0.85 and adverse_ofi >= 0.55):
            toxic_k = 3
        res_step_k = min(8, int(math.floor(res_pullback_ticks / 2.0))) if res_pullback_ticks >= 1.0 else 0
        step_k = max(toxic_k, res_step_k)

        if side_u == "BUY":
            raw_lim = bid_f - step_k * tick
            if raw_lim <= 0.0:
                raw_lim = bid_f * max(0.5, 1.0 - min(0.05, step_k * 1e-4))
        else:
            raw_lim = ask_f + step_k * tick
        limit_price = _round_post_only_safe(
            raw_lim,
            side_u=side_u,
            bid_f=bid_f,
            ask_f=ask_f,
            decimals=decimals,
            explicit_tick=explicit_tick,
        )
        reasons = []
        if vpin_c >= 0.65:
            reasons.append("high_vpin_toxicity")
        if adverse_ofi >= 0.35:
            reasons.append("adverse_ofi_imbalance")
        if res_step_k > toxic_k or res_defensive_trigger:
            reasons.append("reservation_price_pullback")
        reasons.append(f"defensive_step_back_{step_k}t")
        fill_prob = _clamp(0.36 - 0.06 * min(step_k, 4) - 0.12 * max(0.0, vpin_c - 0.5), 0.05, 0.45)
        offset_ticks = side_sign * (limit_price - bbo_price) / max(tick, _MIN_POS_PRICE)
        return {
            "action": "STEP_BACK_DEFENSIVE",
            "post_only": True,
            "limit_price": limit_price,
            "reservation_price": res_px_out,
            "mid_price": mid_px_out,
            "spread_bps": round(spread_bps, 4),
            "offset_from_bbo_ticks": round(offset_ticks, 4),
            "expected_fill_prob": round(fill_prob, 4),
            "toxic_flow_detected": True,
            "crossed_book_detected": False,
            "reasons": reasons,
        }

    # 状态 4：IMPROVE_TICK（宽点差无毒流且保留价支持内嵌时按保留价激进度内嵌，严守不跨盘口）
    deep_queue = queue_ahead is not None and same_side_depth > 0.0 and (queue_ahead > same_side_depth * 0.6)
    mid_horizon = e_steps >= max(1, h_steps // 2)
    high_urgency = u >= 0.45
    res_allows_improve = (
        (reservation_price >= bid_f + tick - 1e-12)
        if side_u == "BUY"
        else (reservation_price <= ask_f - tick + 1e-12)
    )
    res_drives_improve = res_aggression_ticks >= 1.5
    if (
        spread_bps >= 4.0
        and spread > (2.0 * tick + 1e-12)
        and res_allows_improve
        and (high_urgency or mid_horizon or deep_queue or res_drives_improve)
    ):
        max_safe_improve = max(1, int(math.floor((spread / max(tick, _MIN_POS_PRICE)) - 1.0 - 1e-9)))
        improve_k = min(max_safe_improve, 1 + int(math.floor(max(0.0, res_aggression_ticks) / 2.0)))
        raw_lim = (
            min(ask_f - tick, bid_f + improve_k * tick)
            if side_u == "BUY"
            else max(bid_f + tick, ask_f - improve_k * tick)
        )
        post_only_valid = (raw_lim < ask_f) if side_u == "BUY" else (raw_lim > bid_f)
        if post_only_valid:
            limit_price = _round_post_only_safe(
                raw_lim,
                side_u=side_u,
                bid_f=bid_f,
                ask_f=ask_f,
                decimals=decimals,
                explicit_tick=explicit_tick,
            )
            reasons = ["wide_spread_improve"]
            if high_urgency:
                reasons.append("urgency_queue_jump")
            if mid_horizon:
                reasons.append("mid_horizon_improve")
            if deep_queue:
                reasons.append("deep_queue_jump")
            if res_drives_improve or improve_k > 1:
                reasons.append(f"reservation_improve_{improve_k}t")
            fill_prob = _clamp(0.72 + 0.14 * u - 0.10 * (side_sign * eff_ofi), 0.50, 0.92)
            offset_ticks = side_sign * (limit_price - bbo_price) / max(tick, _MIN_POS_PRICE)
            return {
                "action": "IMPROVE_TICK",
                "post_only": True,
                "limit_price": limit_price,
                "reservation_price": res_px_out,
                "mid_price": mid_px_out,
                "spread_bps": round(spread_bps, 4),
                "offset_from_bbo_ticks": round(offset_ticks, 4),
                "expected_fill_prob": round(fill_prob, 4),
                "toxic_flow_detected": False,
                "crossed_book_detected": False,
                "reasons": reasons,
            }

    # 状态 5：JOIN_BBO（稳态紧贴 BBO；锁盘时严格按 tick 网格退守确保 Post-Only 不跨盘口）
    if spread > 0.0:
        raw_lim = bid_f if side_u == "BUY" else ask_f
    else:
        # 锁盘（bid == ask）：显式 tick 严格退 1 tick 落于网格，无显式 tick 按相对 tick 退 1 步
        guard = explicit_tick if explicit_tick is not None else tick
        if side_u == "BUY":
            raw_lim = ask_f - guard
            if raw_lim <= 0.0:
                raw_lim = ask_f * 0.9999
        else:
            raw_lim = bid_f + guard

    limit_price = _round_post_only_safe(
        raw_lim,
        side_u=side_u,
        bid_f=bid_f,
        ask_f=ask_f,
        decimals=decimals,
        explicit_tick=explicit_tick,
    )
    q_ratio = 0.5 if queue_ahead is None else _clamp(queue_ahead / max(same_side_depth, 1.0), 0.0, 1.0)
    fill_prob = _clamp(0.58 - 0.22 * q_ratio - 0.12 * (side_sign * eff_ofi), 0.18, 0.85)
    offset_ticks = side_sign * (limit_price - bbo_price) / max(tick, _MIN_POS_PRICE)
    return {
        "action": "JOIN_BBO",
        "post_only": True,
        "limit_price": limit_price,
        "reservation_price": res_px_out,
        "mid_price": mid_px_out,
        "spread_bps": round(spread_bps, 4),
        "offset_from_bbo_ticks": round(offset_ticks, 4),
        "expected_fill_prob": round(fill_prob, 4),
        "toxic_flow_detected": False,
        "crossed_book_detected": False,
        "reasons": ["steady_join_bbo"],
    }


__all__ = [
    "MAX_SCHEDULE_SLICES",
    "compute_adaptive_maker_quote",
    "compute_almgren_chriss_schedule",
]
