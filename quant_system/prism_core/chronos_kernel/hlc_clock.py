"""PrismChronos 64-bit 混合逻辑时钟（HLC）与跨交易所时钟偏置因果校准器。

解决痛点：
Binance / Bybit / OKX 各自撮合引擎的物理时钟存在数毫秒至数十毫秒的相对漂移（Clock Skew）与网络抖动。
若直接按交易所原始毫秒时间戳合并回放，会产生严重的“跨所时钟错位未来函数（Clock-Skew Lookahead）”。

编码规范（无符号 uint64 严格全序）：
- 高 50 bit：相对于 2020-01-01T00:00:00Z 纪元的微秒偏移（可覆盖至 2055 年，精度 1 μs）
- 低 14 bit：同一微秒内的单调因果逻辑序号（0..16383）
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Dict, Iterable, Sequence

# 2020-01-01T00:00:00Z Unix 微秒纪元起点；50-bit 微秒可无溢出覆盖约 35.68 年（至 2055 年）
CHRONOS_EPOCH_OFFSET_US: int = 1_577_836_800_000_000
HLC_LOGICAL_BITS: int = 14
HLC_MAX_LOGICAL: int = (1 << HLC_LOGICAL_BITS) - 1  # 16383
HLC_MAX_REL_US: int = (1 << 50) - 1

VENUE_CODE_MAP: Dict[str, int] = {
    "unknown": 0,
    "binance": 1,
    "bybit": 2,
    "okx": 3,
    "schwab": 4,
    "ibkr": 5,
    "synthetic": 6,
}
CODE_VENUE_MAP: Dict[int, str] = {v: k for k, v in VENUE_CODE_MAP.items()}


def encode_venue_code(venue_id: str | int) -> int:
    if isinstance(venue_id, int):
        return max(0, min(255, venue_id))
    return VENUE_CODE_MAP.get(str(venue_id or "").strip().lower(), 0)


def decode_venue_code(code: int) -> str:
    return CODE_VENUE_MAP.get(int(code), "unknown")


def symbol_fnv1a_u32(symbol: str) -> int:
    """确定性 32-bit FNV-1a 标的符号哈希（跨平台、跨进程 100% 恒定，不像内置 hash 随机盐）。"""
    h = 0x811C9DC5
    for b in str(symbol or "").strip().upper().encode("ascii", errors="ignore"):
        h ^= b
        h = (h * 0x01000193) & 0xFFFFFFFF
    return h


def pack_hlc(unix_us: int, logical: int = 0) -> int:
    """将 Unix 微秒与 14-bit 逻辑计数器打包为单调可比较的 uint64 HLC 标量。"""
    rel_us = max(0, min(HLC_MAX_REL_US, int(unix_us) - CHRONOS_EPOCH_OFFSET_US))
    seq = max(0, min(HLC_MAX_LOGICAL, int(logical)))
    return (rel_us << HLC_LOGICAL_BITS) | seq


def unpack_hlc(hlc_val: int) -> tuple[int, int]:
    """从 uint64 HLC 标量解包出 (unix_us, logical_seq)。"""
    v = int(hlc_val)
    rel_us = (v >> HLC_LOGICAL_BITS) & HLC_MAX_REL_US
    seq = v & HLC_MAX_LOGICAL
    return rel_us + CHRONOS_EPOCH_OFFSET_US, seq


@dataclass(frozen=True)
class HLCTimestamp:
    """结构化 HLC 时间戳视图。"""

    raw: int
    unix_us: int
    logical: int

    @classmethod
    def from_raw(cls, raw: int) -> "HLCTimestamp":
        us, seq = unpack_hlc(raw)
        return cls(raw=int(raw), unix_us=us, logical=seq)


class HybridLogicalClock:
    """线程安全单调混合逻辑时钟（保证每次本地生成或跨所见证均严格递增 `hlc_next > hlc_prev`）。"""

    def __init__(self, *, initial_unix_us: int | None = None) -> None:
        self._lock = threading.Lock()
        init_us = int(initial_unix_us) if initial_unix_us is not None else CHRONOS_EPOCH_OFFSET_US
        self._last_us: int = max(init_us, CHRONOS_EPOCH_OFFSET_US)
        self._logical: int = 0

    @staticmethod
    def wall_unix_us() -> int:
        return time.time_ns() // 1_000

    def now(self, *, wall_us: int | None = None) -> int:
        """基于本机物理时钟推进并返回严格递增的 64-bit HLC 值。"""
        pt = int(wall_us) if wall_us is not None else self.wall_unix_us()
        with self._lock:
            if pt > self._last_us:
                self._last_us = pt
                self._logical = 0
            else:
                if self._logical < HLC_MAX_LOGICAL:
                    self._logical += 1
                else:
                    # 同一微秒超过 16,383 个事件时安全进位 1 微秒，绝不回退或碰撞
                    self._last_us += 1
                    self._logical = 0
            return pack_hlc(self._last_us, self._logical)

    def witness(self, remote_us: int, *, local_recv_us: int | None = None, max_future_drift_us: int = 500_000) -> int:
        """见证远端交易所事件时间并融合本地接收时钟，钳制异常未来漂移后输出严格单调 HLC。"""
        pt = int(local_recv_us) if local_recv_us is not None else self.wall_unix_us()
        # 严防远端服务器时钟超前超过安全窗口（默认 500ms）造成未来时间污染
        clamped_remote = min(int(remote_us), pt + max(0, int(max_future_drift_us)))
        candidate_us = max(pt, clamped_remote)
        with self._lock:
            if candidate_us > self._last_us:
                self._last_us = candidate_us
                self._logical = 0
            else:
                if self._logical < HLC_MAX_LOGICAL:
                    self._logical += 1
                else:
                    self._last_us += 1
                    self._logical = 0
            return pack_hlc(self._last_us, self._logical)

    def witness_batch_deterministic(self, aligned_us_list: Sequence[int]) -> list[int]:
        """对已对齐微秒时间序列进行高速确定性批量 HLC 编码（严格递增，零锁竞争）。"""
        out: list[int] = []
        with self._lock:
            last_us = self._last_us
            logical = self._logical
            for raw_us in aligned_us_list:
                pt = int(raw_us)
                if pt > last_us:
                    last_us = pt
                    logical = 0
                else:
                    if logical < HLC_MAX_LOGICAL:
                        logical += 1
                    else:
                        last_us += 1
                        logical = 0
                out.append(pack_hlc(last_us, logical))
            self._last_us = last_us
            self._logical = logical
        return out


class CrossVenueClockSkewCalibrator:
    """跨交易所时钟偏置在线下包络校准器（Minimum-Delay Lower-Envelope Estimator）。

    原理：
    观测差值 `d_i = recv_us - exchange_us = one_way_latency_i - clock_offset`。
    由于物理网络单向延迟恒为正且偶有排队尖峰，而短期晶振频偏平滑缓慢变化，
    追踪滑动窗口下分位包络（Lower Envelope）即可稳健剥离各所相对本机的时钟偏置，
    将 Binance / Bybit / OKX 异构时间戳对齐到同一本机因果参考系。
    """

    def __init__(self, *, decay_alpha: float = 0.02, upward_creep_alpha: float = 0.002) -> None:
        self._decay_alpha = float(decay_alpha)
        self._upward_creep_alpha = float(upward_creep_alpha)
        self._lock = threading.Lock()
        # venue_code -> 估计的下包络基线 min(recv_us - exch_us)
        self._baseline_diff_us: Dict[int, float] = {}
        self._samples: Dict[int, int] = {}

    def align_to_local_us(self, venue_id: str | int, exchange_us: int, recv_us: int) -> int:
        """校准交易所时间戳至本机因果参考系，保证绝不超越 `recv_us`（零未来泄漏）。"""
        vcode = encode_venue_code(venue_id)
        ex_u = int(exchange_us)
        rc_u = int(recv_us)
        if ex_u <= 0:
            return rc_u
        diff = float(rc_u - ex_u)
        with self._lock:
            n = self._samples.get(vcode, 0) + 1
            self._samples[vcode] = n
            if vcode not in self._baseline_diff_us:
                base = diff
            else:
                prev = self._baseline_diff_us[vcode]
                if diff < prev:
                    # 遇到更小延迟样本：快速向真实物理下包络收敛
                    base = prev + self._decay_alpha * 4.0 * (diff - prev)
                else:
                    # 延迟正常或偏高：极慢漂移跟随晶振温漂，不被网络抖动尖峰带偏
                    base = prev + self._upward_creep_alpha * (diff - prev)
            self._baseline_diff_us[vcode] = base
        # 对齐后的事件发生时刻估计 = ex_u + base；硬上界不超过本机实际收到时刻 rc_u
        aligned = int(round(ex_u + base))
        return min(rc_u, max(CHRONOS_EPOCH_OFFSET_US, aligned))

    def estimated_offsets_ms(self) -> Dict[str, float]:
        with self._lock:
            return {
                decode_venue_code(vc): round(val / 1000.0, 3)
                for vc, val in sorted(self._baseline_diff_us.items())
            }


def merge_causal_multivenue_events(events: Iterable[dict]) -> list[dict]:
    """将多交易所原始乱序事件按本机接收因果序校准并赋予确定性 HLC 全序标签。"""
    cal = CrossVenueClockSkewCalibrator()
    clock = HybridLogicalClock()
    # 先按物理接收时间 + 交易所代码确定性排序，杜绝字典遍历非确定性
    staged = sorted(
        events,
        key=lambda e: (
            int(e.get("recv_us") or e.get("exchange_us") or 0),
            encode_venue_code(e.get("venue", "unknown")),
            int(e.get("seq", 0)),
        ),
    )
    merged: list[dict] = []
    for ev in staged:
        recv_us = int(ev.get("recv_us") or ev.get("exchange_us") or CHRONOS_EPOCH_OFFSET_US)
        exch_us = int(ev.get("exchange_us") or recv_us)
        venue = ev.get("venue", "unknown")
        aligned_us = cal.align_to_local_us(venue, exch_us, recv_us)
        hlc = clock.witness(aligned_us, local_recv_us=recv_us, max_future_drift_us=0)
        item = dict(ev)
        item["aligned_us"] = aligned_us
        item["hlc"] = hlc
        merged.append(item)
    return merged
