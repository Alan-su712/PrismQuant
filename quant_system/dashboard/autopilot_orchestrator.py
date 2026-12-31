"""PrismQuant 全站 Zero-Click 7×24 后台全自动调度中心（AutopilotOrchestrator）。

设计原则：
- 所有 $0 零 API 费用的扫描、回测、组合套利雷达、三所费率套利、杠杆压测、CLOB 门禁演练、
  只读风控雷达与本地实验引擎全部由本调度中心后台按周期自动运行并落盘/缓存；
- 严格红线：涉及消耗付费 LLM Token 的盲测/辩论/催化复核永不自动轮询，仍保持按需手动触发；
- 单主心跳线程 + 轻量工作线程池（max_workers=3，硬上限 <=3），带单任务并发互斥、异常退避、重型科研任务内存水位守卫 + gc.collect() 与优雅停机；
- 在离线测试环境（port == 0 或 enable_background_feeds == False）下默认静默不启动，确保 pytest 零干扰。
"""

from __future__ import annotations

import gc
import gzip
import json
import logging
import math
import os
import threading
import time
from collections import OrderedDict, deque
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.dashboard.status_builder import _read_json as safe_read_json
from quant_system.engine.journal import sanitize_text
from quant_system.io_utils import FileLock
from quant_system.paths import (
    PREDICTION_ARB_SCAN_PATH,
    PREDICTION_CALIBRATION_REPORT_PATH,
    PREDICTION_DERIBIT_SCAN_PATH,
    PREDICTION_PAPER_LEDGER_PATH,
    PREDICTION_SCAN_PATH,
    PREDICTION_SLOW_LP_STATE_PATH,
    PREDICTION_TAIL_CARRY_SCAN_PATH,
    RUNTIME,
)
from quant_system.runtime_config import DEFAULT_RUNTIME_CONFIG_PATH, RuntimeConfigConflict, load_runtime_config, parse_strict_json, read_strict_settings_json

logger = logging.getLogger(__name__)


@dataclass
class _AutopilotJob:
    job_id: str
    label_cn: str
    label_en: str
    interval_sec: float
    initial_delay_sec: float
    fn: Callable[[], dict[str, Any]]
    group: str = "general"
    domain: str = "general"
    enabled: bool = True
    next_run_mono: float = 0.0
    running: bool = False
    run_count: int = 0
    ok_count: int = 0
    skip_count: int = 0
    fail_streak: int = 0
    last_run_utc: str = ""
    last_duration_ms: int = 0
    last_summary: str = ""
    last_error: str = ""
    last_payload: dict[str, Any] | None = None
    command_guard: _ControlGuard | None = None
    cancelled: bool = False


_VALID_DOMAINS: tuple[str, ...] = ("tradfi", "crypto", "prediction")
_ControlGuard = Callable[[str, bool], str | None]
_MAX_AUTOPILOT_WORKERS = 3
_MAX_LLM_CACHE_ENTRIES = 128
_DEFAULT_HEAVY_JOB_MAX_RSS_MB = 1024.0
_HEAVY_MEMORY_RETRY_DELAY_SEC = 120.0
_CAUSAL_BT_MAX_RAW_FRAMES = 2000
_CAUSAL_BT_MAX_MARKETS = 40
_CAUSAL_BT_MAX_FRAMES_PER_MARKET = 120
_CAUSAL_BT_MAX_READ_SEC = 3.0
_HEAVY_MEMORY_JOBS: frozenset[str] = frozenset(
    {
        "research_os_central_cycle",
        "research_os_warehouse_maintain",
        "execution_alpha_shadow_bench",
        "dual_domain_paper_drift_daily",
        "pred_calibration_lab",
        "prism_make_causal_backtest",
    }
)


def _get_process_rss_mb() -> float | None:
    """读取当前进程 RSS 物理内存（MB）；不可用时静默返回 None。"""
    try:
        import psutil

        return float(psutil.Process().memory_info().rss) / (1024.0 * 1024.0)
    except Exception:  # noqa: BLE001
        pass
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            pmc = _PROCESS_MEMORY_COUNTERS()
            pmc.cb = ctypes.sizeof(pmc)
            kernel32 = ctypes.windll.kernel32
            psapi = ctypes.windll.psapi
            if psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
                return float(pmc.WorkingSetSize) / (1024.0 * 1024.0)
        except Exception:  # noqa: BLE001
            return None
    return None


def _resolve_heavy_job_max_rss_mb() -> float:
    raw = os.environ.get("PRISMQUANT_HEAVY_JOB_MAX_RSS_MB", "").strip()
    if raw:
        try:
            val = float(raw)
            if math.isfinite(val) and val >= 128.0:
                return val
        except ValueError:
            pass
    return _DEFAULT_HEAVY_JOB_MAX_RSS_MB


def _resolve_max_autopilot_workers() -> int:
    raw = os.environ.get("PRISMQUANT_AUTOPILOT_WORKERS", "").strip()
    if raw:
        try:
            return max(1, min(_MAX_AUTOPILOT_WORKERS, int(raw)))
        except ValueError:
            pass
    return _MAX_AUTOPILOT_WORKERS


def _load_bounded_l2_frames(
    snap_dir: Path,
    *,
    max_raw_frames: int = _CAUSAL_BT_MAX_RAW_FRAMES,
    max_markets: int = _CAUSAL_BT_MAX_MARKETS,
    max_frames_per_market: int = _CAUSAL_BT_MAX_FRAMES_PER_MARKET,
    max_read_sec: float = _CAUSAL_BT_MAX_READ_SEC,
) -> tuple[dict[str, list[dict[str, Any]]], str, tuple[str, int, int] | None, int]:
    """流式读取最新一份超短快照，仅保留回放必需的标量和有界档位。"""
    from quant_system.prediction.l2_tick_recorder import ReplaySeries, append_replay_line
    if not snap_dir.is_dir():
        return {}, "", None, 0
    files = sorted(snap_dir.glob("l2_ticks_*.jsonl.gz"), key=lambda p: p.name, reverse=True)
    if not files:
        return {}, "", None, 0

    latest_fp = files[0]
    try:
        st = latest_fp.stat()
        sig: tuple[str, int, int] = (latest_fp.name, int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return {}, latest_fp.name, None, 0

    mkt_series = ReplaySeries()
    if len(files) > 1:
        mkt_series.limits.add("latest_file_only")
    raw_frames = 0
    t0 = time.monotonic()
    with gzip.open(latest_fp, "rt", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if raw_frames >= max_raw_frames:
                mkt_series.limits.add("raw_frames")
                break
            if (time.monotonic() - t0) >= max_read_sec:
                mkt_series.limits.add("read_time")
                break
            raw_frames += 1
            append_replay_line(mkt_series, line, max_markets=max_markets, max_frames=max_frames_per_market)
    return mkt_series, latest_fp.name, sig, raw_frames


def _trim_heavy_payload(payload: dict[str, Any], *, max_list_len: int = 200) -> dict[str, Any]:
    """保留重型任务缓存摘要字段，防止大列表/原始行情帧常驻内存。"""
    trimmed: dict[str, Any] = {}
    for k, v in payload.items():
        if isinstance(v, (bytes, bytearray, memoryview)):
            continue
        if isinstance(v, list) and len(v) > max_list_len:
            trimmed[k] = list(v[-max_list_len:])
        elif isinstance(v, dict):
            trimmed[k] = _trim_heavy_payload(v, max_list_len=max_list_len)
        else:
            trimmed[k] = v
    return trimmed
_DOMAIN_LABELS_CN: dict[str, str] = {
    "tradfi": "传统金融 · 美股",
    "crypto": "加密货币衍生品",
    "prediction": "预测市场",
}
_DOMAIN_LABELS_EN: dict[str, str] = {
    "tradfi": "TradFi · US Equities",
    "crypto": "Crypto Derivatives",
    "prediction": "Prediction Markets",
}


def _infer_domain_from_group(group: str) -> str:
    g = str(group or "").strip().lower()
    if g.startswith("tradfi"):
        return "tradfi"
    if g.startswith("crypto"):
        return "crypto"
    if g in {"prediction", "prism_make"} or g.startswith("pred"):
        return "prediction"
    return "general"


def _nth_weekday_of_month(year: int, month: int, weekday: int, n: int) -> int:
    first = datetime(year, month, 1, tzinfo=timezone.utc)
    delta = (weekday - first.weekday()) % 7
    return 1 + delta + (n - 1) * 7


def _to_us_eastern(dt_utc: datetime) -> datetime:
    """将 UTC 时间转换为美东时间 America/New_York（缺 tzdata 时降级至官方夏令时规则）。"""
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=timezone.utc)
    try:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        return dt_utc.astimezone(ZoneInfo("America/New_York"))
    except (ImportError, ZoneInfoNotFoundError, KeyError):
        y = dt_utc.year
        dst_start = datetime(y, 3, _nth_weekday_of_month(y, 3, 6, 2), 7, 0, tzinfo=timezone.utc)
        dst_end = datetime(y, 11, _nth_weekday_of_month(y, 11, 6, 1), 6, 0, tzinfo=timezone.utc)
        offset = timedelta(hours=-4 if dst_start <= dt_utc < dst_end else -5)
        return dt_utc.astimezone(timezone(offset))


def _is_us_equity_opra_window(dt_et: datetime) -> bool:
    """按美东交易日历，开盘十五分钟后至股票收盘前。"""
    from quant_system.calendar import session_bounds

    bounds = session_bounds(dt_et.date())
    return bool(bounds and bounds[0] + timedelta(minutes=15) <= dt_et < bounds[1])


def _opra_delay(now: datetime, interval: float) -> float:
    """保留原小时轮询，临近收盘时对齐研究窗口，给残缺批次留下补采机会。"""
    from quant_system.calendar import session_bounds, to_et
    from quant_system.options.opra import CLOSE_WINDOW

    et = to_et(now)
    bounds = session_bounds(et.date())
    if not bounds or et >= bounds[1]:
        return interval
    until_window = (bounds[1] - CLOSE_WINDOW - et).total_seconds()
    if until_window > 0:
        return min(interval, until_window)
    # 一般三分钟复查，最后预留半分钟补采。已进入最后半分钟不再密集重试。
    until_last = (bounds[1] - et).total_seconds() - 30.0
    if 0 < until_last < 180.0:
        return min(interval, max(5.0, until_last))
    return min(interval, 180.0)


def _check_ledger_write(scheduler) -> None:
    from quant_system.engine.runner import is_kill_switch_active

    if getattr(scheduler, "_manual_ctx", None) is not None:
        scheduler._check_running_command()
    if is_kill_switch_active(scheduler.kill_switch_path):
        raise RuntimeConfigConflict("KILL_SWITCH_ACTIVE")


@contextmanager
def _prediction_write_guard(scheduler, cfg):
    from quant_system.prediction.auto_runner import prediction_paper_write_guard

    # 等配置和账本锁时不占用调度锁。取得锁和原子替换前均复核暂停及急停。
    with prediction_paper_write_guard(cfg, scheduler.runtime_config_path, scheduler.kill_switch_path):
        _check_ledger_write(scheduler)
        yield lambda: _check_ledger_write(scheduler)


class AutopilotOrchestrator:
    """全站 $0 零点击后台全自动调度中心。"""

    def __init__(
        self,
        *,
        runtime_config_path: Path | None = None,
        secrets_path: Path | None = None,
        kill_switch_path: Path | None = None,
        risk_radar_path: Path | None = None,
        options_snapshots_dir: Path | None = None,
        paper_ledger_path: Path | None = None,
        h19_watchlist_path: Path | None = None,
        pred_scan_path: Path | None = None,
        pred_ledger_path: Path | None = None,
        pred_arb_path: Path | None = None,
        pred_cal_path: Path | None = None,
        pred_deribit_path: Path | None = None,
        pred_slow_lp_path: Path | None = None,
        pred_tail_carry_path: Path | None = None,
        memory_path: Path | None = None,
        hypothesis_registry_path: Path | None = None,
        superforecaster_arena_path: Path | None = None,
        market_narrative_arena_path: Path | None = None,
        edfs_scheduler: Any | None = None,
        auto_register_defaults: bool = True,
    ) -> None:
        self.runtime_config_path = runtime_config_path
        self.secrets_path = secrets_path
        self.kill_switch_path = kill_switch_path
        self.risk_radar_path = risk_radar_path
        self.options_snapshots_dir = options_snapshots_dir
        self.paper_ledger_path = paper_ledger_path
        self.h19_watchlist_path = h19_watchlist_path
        self.pred_scan_path = Path(pred_scan_path) if pred_scan_path else PREDICTION_SCAN_PATH
        self.pred_ledger_path = Path(pred_ledger_path) if pred_ledger_path else PREDICTION_PAPER_LEDGER_PATH
        self.pred_arb_path = Path(pred_arb_path) if pred_arb_path else PREDICTION_ARB_SCAN_PATH
        self.pred_cal_path = Path(pred_cal_path) if pred_cal_path else PREDICTION_CALIBRATION_REPORT_PATH
        self.pred_deribit_path = Path(pred_deribit_path) if pred_deribit_path else PREDICTION_DERIBIT_SCAN_PATH
        self.pred_slow_lp_path = Path(pred_slow_lp_path) if pred_slow_lp_path else PREDICTION_SLOW_LP_STATE_PATH
        self.pred_tail_carry_path = Path(pred_tail_carry_path) if pred_tail_carry_path else PREDICTION_TAIL_CARRY_SCAN_PATH
        self.memory_path = Path(memory_path) if memory_path else None
        self.hypothesis_registry_path = Path(hypothesis_registry_path) if hypothesis_registry_path else None
        self.superforecaster_arena_path = Path(superforecaster_arena_path) if superforecaster_arena_path else None
        self.market_narrative_arena_path = (
            Path(market_narrative_arena_path) if market_narrative_arena_path else None
        )
        self.edfs_scheduler: Any | None = edfs_scheduler
        self._edfs_init_lock = threading.Lock()

        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._pool: ThreadPoolExecutor | None = None
        self._jobs: dict[str, _AutopilotJob] = {}
        self._started_utc: str = ""
        self._global_paused: bool = False
        self._prefs_version: bytes | None = None
        self._paused_ids: set[str] = set()
        self._domain_paused: dict[str, bool] = {d: False for d in _VALID_DOMAINS}
        self._mind_auto_llm: bool = False
        self._mind_debate_use_llm: bool = False
        # 四重防烧 Token 护栏：单市场 4h 冷却 + 美股 6h 冷却 + 单日自动上限 + 连续失败自动熔断
        self._llm_market_cache: OrderedDict[str, tuple[float, float, dict[str, Any]]] = OrderedDict()
        self._llm_tradfi_cache: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
        self._max_workers: int = _resolve_max_autopilot_workers()
        self._heavy_job_max_rss_mb: float = _resolve_heavy_job_max_rss_mb()
        self._memory_skip_count: int = 0
        self._last_gc_utc: str = ""
        self._llm_daily_day: str = ""
        self._llm_daily_calls: int = 0
        self._llm_consecutive_failures: int = 0
        self._llm_circuit_open_until_mono: float = 0.0
        self._llm_circuit_cooldown_sec: float = 900.0   # 连续失败 3 次后临时冷却 15 分钟（仅降级本地，绝不篡改用户开关）
        self._llm_market_cooldown_sec: float = 14400.0  # 同一慢速预测事件 4 小时内不重复烧 LLM（除非赔率跳变 >=5%）
        self._llm_tradfi_cooldown_sec: float = 21600.0  # 同一美股标的 6 小时内不重复烧 LLM
        self._llm_max_auto_calls_per_day: int = 12      # 后台自动任务全天最多 12 次云端 LLM 调用
        self._llm_max_consecutive_failures: int = 3     # 连续失败 3 次进入临时退避冷却（不覆写用户持久化偏好）
        self._crypto_sec_pool_idx: int = 0
        self._macro_sec_last_sync_day: str = ""
        self._sec_structured_last_sync_day: str = ""
        self._exec_alpha_last_bench_day: str = ""
        self._causal_bt_last_sig: tuple[str, int, int] | None = None
        self._manual_ctx = threading.local()
        self._recent_events: deque[dict[str, Any]] = deque(maxlen=60)
        self.prefs_path: Path = (
            Path(runtime_config_path).resolve().parent / "autopilot_prefs.json"
            if runtime_config_path
            else (RUNTIME / "autopilot_prefs.json")
        )

        if auto_register_defaults:
            self._register_default_jobs()
        self._load_prefs()

    def _load_prefs(self) -> None:
        try:
            self._prefs_version = self.prefs_path.read_bytes()
            raw = read_strict_settings_json(self.prefs_path)
            flags = ("global_paused", "mind_auto_llm", "mind_debate_use_llm")
            if not isinstance(raw, dict) or any(type(raw.get(key, False)) is not bool for key in flags):
                raise ValueError
            domains = raw.get("domain_paused", {})
            paused = raw.get("paused_jobs", [])
            if (not isinstance(domains, dict) or any(type(v) is not bool for v in domains.values())
                    or not isinstance(paused, list) or any(not isinstance(v, str) for v in paused)
                    or not self._prefs_unchanged()):
                raise ValueError
        except FileNotFoundError:
            self._global_paused = self._prefs_version is not None
            return
        except (OSError, ValueError):
            self._global_paused = True
            return
        with self._lock:
            self._mind_auto_llm = raw.get("mind_auto_llm", False)
            self._mind_debate_use_llm = raw.get("mind_debate_use_llm", False)
            self._global_paused = raw.get("global_paused", False)
            raw_dp = raw.get("domain_paused")
            if isinstance(raw_dp, dict):
                for d in _VALID_DOMAINS:
                    if d in raw_dp:
                        self._domain_paused[d] = bool(raw_dp[d])
            self._paused_ids = set(paused)
            for jid, job in self._jobs.items():
                if jid in self._paused_ids:
                    job.enabled = False

    def _prefs_unchanged(self) -> bool:
        try:
            return self.prefs_path.read_bytes() == self._prefs_version
        except FileNotFoundError:
            return self._prefs_version is None
        except OSError:
            return False

    def _save_prefs(self) -> bool:
        """调用方持调度锁。仅在本机偏好文件仍属已读版本时保存。"""
        try:
            with FileLock(self.prefs_path.with_suffix(".lock")):
                if not self._prefs_unchanged():
                    raise RuntimeConfigConflict()
                paused = (self._paused_ids - self._jobs.keys()) | {jid for jid, job in self._jobs.items() if not job.enabled}
                doc = {
                    "mind_auto_llm": self._mind_auto_llm,
                    "mind_debate_use_llm": self._mind_debate_use_llm,
                    "global_paused": self._global_paused,
                    "domain_paused": dict(self._domain_paused),
                    "paused_jobs": sorted(paused),
                    "updated_utc": datetime.now(timezone.utc).isoformat(),
                }
                tmp = self.prefs_path.with_suffix(".tmp")
                encoded = json.dumps(doc, ensure_ascii=False, indent=2)
                tmp.write_text(encoded, encoding="utf-8", newline="\n")
                os.replace(tmp, self.prefs_path)
                self._prefs_version = encoded.encode("utf-8")
                self._paused_ids = paused
                return True
        except (OSError, RuntimeConfigConflict):
            self._global_paused = True
            self._cancel_pending_locked()
            return False

    def register_job(
        self,
        *,
        job_id: str,
        label_cn: str,
        label_en: str,
        interval_sec: float,
        initial_delay_sec: float,
        fn: Callable[[], dict[str, Any]],
        group: str = "general",
        domain: str | None = None,
    ) -> None:
        now_m = time.monotonic()
        eff_group = str(group or "general")
        eff_domain = str(domain or _infer_domain_from_group(eff_group)).strip().lower()
        with self._lock:
            self._jobs[job_id] = _AutopilotJob(
                job_id=job_id,
                enabled=job_id not in self._paused_ids,
                label_cn=label_cn,
                label_en=label_en,
                interval_sec=max(5.0, float(interval_sec)),
                initial_delay_sec=max(0.0, float(initial_delay_sec)),
                fn=fn,
                group=eff_group,
                domain=eff_domain,
                next_run_mono=now_m + max(0.0, float(initial_delay_sec)),
            )

    def _is_manual_trigger(self) -> bool:
        return bool(getattr(self._manual_ctx, "manual", False))

    def _is_crypto_domain(self) -> tuple[bool, str, Any]:
        from quant_system.runtime_config import is_crypto_venue

        rt_cfg = load_runtime_config(self.runtime_config_path)
        self._check_running_command(rt_cfg.venue)
        venue = str(rt_cfg.venue or "binance").strip().lower()
        is_crypto = is_crypto_venue(venue)
        return is_crypto, (venue if is_crypto else "binance"), rt_cfg

    def _resolve_crypto_autopilot_venue(self) -> tuple[str, Any]:
        """解析只读加密调度任务的目标交易所：切回美股时自动保鲜活跃加密所，永不中断停摆。"""
        is_crypto, vid, rt_cfg = self._is_crypto_domain()
        if is_crypto:
            return vid, rt_cfg
        from quant_system.paths import crypto_alpha_state_path
        from quant_system.runtime_config import CRYPTO_VENUE_IDS

        first_existing = ""
        for cand in ("binance", "bybit", "okx", *sorted(v for v in CRYPTO_VENUE_IDS if v not in {"binance", "bybit", "okx"})):
            sp = crypto_alpha_state_path(cand)
            if sp.is_file():
                if not first_existing:
                    first_existing = cand
                raw = safe_read_json(sp)
                if isinstance(raw, dict) and (raw.get("positions") or {}):
                    return cand, rt_cfg
        return (first_existing or "binance"), rt_cfg

    def _register_default_jobs(self) -> None:
        from quant_system.options.opra import close_window
        from quant_system.trading_terminal.chart_history import refresh_history

        root = Path(self.paper_ledger_path).resolve().parent if self.paper_ledger_path else RUNTIME
        if root.name.lower() in {"paper", "live"}:
            root = root.parent
        history = root / "trading_terminal" / "robinhood_24_5"
        self.register_job(
            job_id="tradfi_chart_history",
            label_cn="美股夜盘图表归档",
            label_en="US overnight chart archive",
            interval_sec=3600.0,
            initial_delay_sec=32.5,
            fn=lambda: refresh_history(history, self._check_running_command),
            group="tradfi",
        )

        # 1) 预测市场组合套利雷达（每 90s 全腿 CLOB L2 校验 + 命中短期真套利自动模拟成套建仓）
        self.register_job(
            job_id="pred_arb_radar",
            label_cn="组合套利雷达",
            label_en="Combinatorial Arb Radar",
            interval_sec=90.0,
            initial_delay_sec=7.0,
            fn=self._job_pred_arb_radar,
            group="prediction",
        )
        # 1b) Route A 支柱一：Deribit 实时期权曲面定价与加密门槛盘自动执行（每 90s）
        self.register_job(
            job_id="pred_deribit_surface",
            label_cn="Deribit 期权曲面定价",
            label_en="Deribit Option Surface",
            interval_sec=90.0,
            initial_delay_sec=9.0,
            fn=self._job_pred_deribit_surface,
            group="prediction",
        )
        # 1c) Route A 支柱二：慢速高流动性事件盘官方 LP 双边做市（每 60s 因果撮合与 LP 奖励核算）
        self.register_job(
            job_id="pred_slow_lp_maker",
            label_cn="慢盘官方 LP 双边做市",
            label_en="Slow-Event LP Market Maker",
            interval_sec=60.0,
            initial_delay_sec=11.0,
            fn=self._job_pred_slow_lp_maker,
            group="prediction",
        )
        # 1d) Route A 支柱三：尾盘高确定性债息搬砖（客观结算源 + 无风险年化超额校验，每 120s 巡检）
        self.register_job(
            job_id="pred_tail_carry",
            label_cn="尾盘债息搬砖雷达",
            label_en="Tail Bond Carry Radar",
            interval_sec=120.0,
            initial_delay_sec=15.0,
            fn=self._job_pred_tail_carry,
            group="prediction",
        )
        # 2) 5m Walk-Forward 概率校准实验室（启动 23s 首跑，此后每 15 分钟自动重算）
        self.register_job(
            job_id="pred_calibration_lab",
            label_cn="5m 校准回测实验室",
            label_en="5m Walk-Forward Lab",
            interval_sec=900.0,
            initial_delay_sec=23.0,
            fn=self._job_pred_calibration_lab,
            group="prediction",
        )
        # 3) CLOB 实盘 5 重门禁 & EIP-712 Maker Post-Only 演练载荷（每 60s 自动预热）
        self.register_job(
            job_id="pred_clob_preview",
            label_cn="CLOB 门禁与 EIP-712 预览",
            label_en="CLOB Gate & EIP-712 Preview",
            interval_sec=60.0,
            initial_delay_sec=4.0,
            fn=self._job_pred_clob_preview,
            group="prediction",
        )
        # 4) 加密衍生品行情矩阵 & Alpha-X 周期自动推进（加密域下每 75s）
        self.register_job(
            job_id="crypto_omni_autopilot",
            label_cn="衍生品矩阵与 Alpha-X",
            label_en="Crypto Matrix & Alpha-X",
            interval_sec=75.0,
            initial_delay_sec=19.0,
            fn=self._job_crypto_omni_autopilot,
            group="crypto",
        )
        # 5) 杠杆压力测试矩阵（加密域下每 10 分钟）
        self.register_job(
            job_id="crypto_lev_audit",
            label_cn="杠杆压力测试矩阵",
            label_en="Leverage Stress Matrix",
            interval_sec=600.0,
            initial_delay_sec=39.0,
            fn=self._job_crypto_lev_audit,
            group="crypto",
        )
        # 5b) Phase 1 G2：加密交易所合约列表每日 PIT 快照（$0 只读追加，永不覆盖）
        self.register_job(
            job_id="crypto_pit_snapshot",
            label_cn="合约宇宙 PIT 每日快照",
            label_en="Crypto PIT Universe Snapshot",
            interval_sec=86400.0,
            initial_delay_sec=47.0,
            fn=self._job_crypto_pit_snapshot,
            group="crypto",
        )
        # 5c) Phase 0 G5：Alpha-X 模拟盘 vs 回测偏差审计（$0 只读，触发 EDFS PAPER_DRIFT）
        self.register_job(
            job_id="crypto_paper_drift_audit",
            label_cn="模拟盘偏差与成本对账",
            label_en="Paper-vs-Backtest Drift Audit",
            interval_sec=21600.0,
            initial_delay_sec=43.0,
            fn=self._job_crypto_paper_drift_audit,
            group="crypto",
        )
        # 5d) Phase 2：期现套息（Carry）零下单影子账本（独立状态文件，不碰 Alpha-X 账本）
        self.register_job(
            job_id="crypto_carry_shadow",
            label_cn="期现套息零下单影子账本",
            label_en="Spot-Perp Carry Shadow Ledger",
            interval_sec=900.0,
            initial_delay_sec=27.0,
            fn=self._job_crypto_carry_shadow,
            group="crypto",
        )
        # 6) 传统金融 · 美股核心主区自动化作业（4 项，严格归属 tradfi 分区）
        self.register_job(
            job_id="tradfi_risk_radar",
            label_cn="嘉信实盘持仓风控雷达 & 期权曲面",
            label_en="Schwab Risk Radar & Vol Surface",
            interval_sec=300.0,
            initial_delay_sec=13.0,
            fn=self._job_tradfi_risk_radar,
            group="tradfi_core",
            domain="tradfi",
        )
        self.register_job(
            job_id="tradfi_dynamic_universe",
            label_cn="20 股动态选股宇宙重扫",
            label_en="20-Stock Dynamic Universe Scan",
            interval_sec=900.0,
            initial_delay_sec=17.0,
            fn=self._job_tradfi_dynamic_universe,
            group="tradfi_core",
            domain="tradfi",
        )
        self.register_job(
            job_id="tradfi_opra_options_sync",
            label_cn="嘉信 OPRA 期权曲面每日同步",
            label_en="Schwab OPRA Vol & GEX Daily Sync",
            interval_sec=3600.0,
            initial_delay_sec=0.0 if close_window(self._current_utc_now()) else 25.0,
            fn=self._job_tradfi_opra_options_sync,
            group="tradfi_core",
            domain="tradfi",
        )
        self.register_job(
            job_id="tradfi_h19_watchlist",
            label_cn="H19 月度基本面+动量观察清单",
            label_en="H19 Monthly Fundamental Watchlist",
            interval_sec=1800.0,
            initial_delay_sec=30.0,
            fn=self._job_tradfi_h19_watchlist,
            group="tradfi_core",
            domain="tradfi",
        )
        # 6b) Phase V：币安/OKX 12 只美股永续 7×24 影子 L2 失衡/基差/费率探针（每 15 分钟只读录制）
        self.register_job(
            job_id="tradfi_shadow_perp_l2_probe",
            label_cn="美股永续 7×24 影子 L2 探针",
            label_en="TradFi 7x24 Shadow-Perp L2 Probe",
            interval_sec=900.0,
            initial_delay_sec=35.0,
            fn=self._job_tradfi_shadow_perp_l2_probe,
            group="tradfi_core",
            domain="tradfi",
        )
        # 6c) Phase V：FRED T+1 宏观曲线/HY 利差与 SEC EDGAR 8-K/Form4 PIT 每日只读同步（同日去重）
        self.register_job(
            job_id="tradfi_macro_sec_pit_sync",
            label_cn="FRED 宏观曲线 & SEC PIT 同步",
            label_en="FRED Macro & SEC EDGAR PIT Sync",
            interval_sec=21600.0,
            initial_delay_sec=70.0,
            fn=self._job_tradfi_macro_sec_pit_sync,
            group="tradfi_core",
            domain="tradfi",
        )
        # 6d) Phase VI (Route A)：SEC Form 4 XML 高管真买入 & 8-K 结构化事件每日只读同步（同日去重，零 LLM 费用）
        self.register_job(
            job_id="sec_structured_events_sync",
            label_cn="SEC Form 4 / 8-K 结构化事件同步",
            label_en="SEC Form 4 & 8-K Structured Events Sync",
            interval_sec=21600.0,
            initial_delay_sec=85.0,
            fn=self._job_sec_structured_events_sync,
            group="tradfi_core",
            domain="tradfi",
        )
        # 7) PrismMake 双路 WebSocket 常驻拉起与活跃合约自动换绑（每 20s）
        self.register_job(
            job_id="prism_make_ws_sync",
            label_cn="PrismMake 双路 WS 流同步",
            label_en="PrismMake Dual-WS Sync",
            interval_sec=20.0,
            initial_delay_sec=2.0,
            fn=self._job_prism_make_ws_sync,
            group="prism_make",
        )
        # 9) PrismMake Logit A-S 实时双边做市报价与 5m/15m 跨期套利（每 15s）
        self.register_job(
            job_id="prism_make_quotes_and_arb",
            label_cn="PrismMake 实时做市与跨期套利",
            label_en="PrismMake Quotes & Cross-Arb",
            interval_sec=15.0,
            initial_delay_sec=5.5,
            fn=self._job_prism_make_quotes_and_arb,
            group="prism_make",
        )
        # 10) PrismMake 真实 L2 快照零未来函数因果做市审计（错开启动风暴；有界窗口每小时审计一次）
        self.register_job(
            job_id="prism_make_causal_backtest",
            label_cn="PrismMake 真实 L2 因果回测",
            label_en="PrismMake Causal L2 Audit",
            interval_sec=3600.0,
            initial_delay_sec=300.0,
            fn=self._job_prism_make_causal_backtest,
            group="prism_make",
        )
        # 10) Research OS AI 中央科研调度闭环（美股 L3 + 加密订单流全自动 7 阶段科研巡航，每 60 分钟）
        self.register_job(
            job_id="research_os_central_cycle",
            label_cn="AI 中央科研调度闭环 (7 步全自动)",
            label_en="Research OS AI Central Dispatcher",
            interval_sec=3600.0,
            initial_delay_sec=92.0,
            fn=self._job_research_os_central_cycle,
            group="research_os",
        )
        # 11) Research OS 隔离模拟盘前向影跑推进（每 5 分钟推进激活中的冠军配方影盘）
        self.register_job(
            job_id="research_os_shadow_paper",
            label_cn="研究台模拟盘前向影跑 (Shadow Track)",
            label_en="Research OS Shadow Paper Track",
            interval_sec=300.0,
            initial_delay_sec=56.0,
            fn=self._job_research_os_shadow_paper,
            group="research_os",
        )
        # 12) DuckDB 富数据仓长期挂机自愈压缩（每 24 小时清理过期逐笔并 CHECKPOINT）
        self.register_job(
            job_id="research_os_warehouse_maintain",
            label_cn="DuckDB 富数据仓日常自愈与压缩",
            label_en="DuckDB Warehouse Maintenance",
            interval_sec=86400.0,
            initial_delay_sec=180.0,
            fn=self._job_research_os_warehouse_maintain,
            group="research_os",
        )
        # 13) Phase V：美股 + 加密双域模拟盘 Paper-vs-Backtest 漂移审计与缓存（每小时只读对账）
        self.register_job(
            job_id="dual_domain_paper_drift_daily",
            label_cn="美股+加密双域模拟盘漂移审计",
            label_en="Dual-Domain Paper Drift Audit",
            interval_sec=3600.0,
            initial_delay_sec=50.0,
            fn=self._job_dual_domain_paper_drift_daily,
            group="research_os",
            domain="research",
        )
        # 14) Phase VII (B 路线)：双域四算法 Execution Alpha 执行降本只读基准（每 6 小时同日去重，缓存 JSON）
        self.register_job(
            job_id="execution_alpha_shadow_bench",
            label_cn="右轨 B · Execution Alpha 执行降本基准",
            label_en="Route B Execution Alpha Benchmark",
            interval_sec=21600.0,
            initial_delay_sec=100.0,
            fn=self._job_execution_alpha_shadow_bench,
            group="research_os",
            domain="research",
        )

    # ---------- 后台自动化作业实现 ----------

    def _resolve_warehouse_path(self) -> Path:
        from quant_system.research_os.data_warehouse import DEFAULT_WAREHOUSE_PATH

        if self.runtime_config_path:
            return Path(self.runtime_config_path).parent / "research_os" / "market_warehouse.duckdb"
        return DEFAULT_WAREHOUSE_PATH

    def _resolve_cross_venue_scan_cache_path(self) -> Path:
        if self.runtime_config_path:
            return Path(self.runtime_config_path).parent / "research_os" / "cross_venue_carry_scan_cache.json"
        return RUNTIME / "research_os" / "cross_venue_carry_scan_cache.json"

    def _resolve_execution_alpha_report_path(self) -> Path:
        if self.runtime_config_path:
            return Path(self.runtime_config_path).parent / "research_os" / "execution_alpha_report.json"
        return RUNTIME / "research_os" / "execution_alpha_report.json"

    def _job_tradfi_shadow_perp_l2_probe(self) -> dict[str, Any]:
        """7×24 只读录制 12 只美股永续 L2 OFI、基差与费率快照至 DuckDB（异常优雅降级）。"""
        try:
            from quant_system.altdata.pit_non_kline_sync import capture_tradfi_shadow_perp_l2_snapshot

            db_path = self._resolve_warehouse_path()
            now_utc = self._current_utc_now()
            if now_utc.tzinfo is None:
                now_utc = now_utc.replace(tzinfo=timezone.utc)
            res = capture_tradfi_shadow_perp_l2_snapshot(
                venue="binance",
                db_path=db_path,
                now_utc=now_utc,
            )
            payload = dict(res) if isinstance(res, dict) else {"ok": False, "error": "invalid_probe_result"}
            ok = bool(payload.get("ok", True))
            n_rows = int(
                payload.get("upserted")
                or payload.get("rows_upserted")
                or payload.get("captured_count")
                or payload.get("captured")
                or payload.get("count")
                or 0
            )
            phase = str(payload.get("session_phase") or "UNKNOWN")
            venue = str(payload.get("venue") or "binance").upper()
            if not ok:
                err_txt = sanitize_text(str(payload.get("error") or "capture_failed"))[:100]
                return {
                    "ok": False,
                    "summary": f"{venue} 美股永续 L2 探针降级 ({phase}) · {err_txt}",
                    "payload": payload,
                }
            return {
                "ok": True,
                "summary": f"{venue} 美股永续 L2 探针入库 {n_rows} 条 · 相位 {phase}",
                "payload": payload,
            }
        except Exception as err:  # noqa: BLE001
            err_txt = sanitize_text(f"{type(err).__name__}: {err}")[:120]
            return {
                "ok": False,
                "summary": f"美股永续 L2 探针降级跳过: {err_txt}",
                "payload": {"ok": False, "error": err_txt},
            }

    def _job_tradfi_macro_sec_pit_sync(self) -> dict[str, Any]:
        """FRED T+1 宏观利率/HY 利差与 SEC EDGAR PIT 公告只读同步（同日去重，手动触发可穿透）。"""
        now_utc = self._current_utc_now()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)
        day_str = now_utc.strftime("%Y-%m-%d")
        manual = self._is_manual_trigger()
        if (not manual) and self._macro_sec_last_sync_day == day_str:
            return {
                "skipped": True,
                "summary": f"今日 ({day_str}) FRED 宏观与 SEC PIT 已同步，跳过重复拉取",
                "payload": {"skipped": True, "day": day_str, "reason": "same_day_dedup"},
            }

        try:
            db_path = self._resolve_warehouse_path()
        except Exception as err:  # noqa: BLE001
            err_txt = sanitize_text(f"{type(err).__name__}: {err}")[:120]
            return {
                "ok": False,
                "summary": f"FRED/SEC PIT 同步降级: {err_txt}",
                "payload": {"ok": False, "day": day_str, "error": err_txt},
            }

        fred_res: dict[str, Any]
        try:
            from quant_system.altdata.pit_non_kline_sync import sync_fred_macro_pit_to_warehouse

            raw_fred = sync_fred_macro_pit_to_warehouse(db_path=db_path)
            fred_res = dict(raw_fred) if isinstance(raw_fred, dict) else {"ok": False, "error": "invalid_fred_result"}
        except Exception as err:  # noqa: BLE001
            fred_res = {"ok": False, "error": sanitize_text(f"{type(err).__name__}: {err}")[:120]}

        sec_res: dict[str, Any]
        try:
            from quant_system.altdata.pit_non_kline_sync import sync_sec_edgar_pit_to_warehouse

            raw_sec = sync_sec_edgar_pit_to_warehouse(db_path=db_path)
            sec_res = dict(raw_sec) if isinstance(raw_sec, dict) else {"ok": False, "error": "invalid_sec_result"}
        except Exception as err:  # noqa: BLE001
            sec_res = {"ok": False, "error": sanitize_text(f"{type(err).__name__}: {err}")[:120]}

        fred_ok = bool(fred_res.get("ok", "error" not in fred_res))
        sec_ok = bool(sec_res.get("ok", "error" not in sec_res))
        if fred_ok and sec_ok:
            self._macro_sec_last_sync_day = day_str

        fred_rows = int(fred_res.get("rows_upserted") or fred_res.get("upserted") or fred_res.get("total_rows") or 0)
        sec_rows = int(sec_res.get("rows_upserted") or sec_res.get("upserted") or sec_res.get("filings_upserted") or 0)
        overall_ok = bool(fred_ok or sec_ok)
        return {
            "ok": overall_ok,
            "summary": (
                f"FRED PIT {fred_rows} 条 ({'OK' if fred_ok else '降级'}) · "
                f"SEC PIT {sec_rows} 条 ({'OK' if sec_ok else '降级'}) · {day_str}"
            ),
            "payload": {
                "ok": bool(fred_ok and sec_ok),
                "day": day_str,
                "manual": manual,
                "fred": fred_res,
                "sec": sec_res,
            },
        }

    def _job_sec_structured_events_sync(self) -> dict[str, Any]:
        """SEC Form 4 XML 高管真买入与 8-K 结构化事件只读同步（同日去重，手动触发可穿透，默认关闭 LLM）。"""
        now_utc = self._current_utc_now()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)
        day_str = now_utc.strftime("%Y-%m-%d")
        manual = self._is_manual_trigger()
        if (not manual) and self._sec_structured_last_sync_day == day_str:
            return {
                "skipped": True,
                "summary": f"今日 ({day_str}) SEC Form 4 / 8-K 结构化事件已同步，跳过重复拉取",
                "payload": {"skipped": True, "day": day_str, "reason": "same_day_dedup"},
            }

        try:
            db_path = self._resolve_warehouse_path()
            from quant_system.altdata.sec_event_extractor import sync_sec_structured_events_to_warehouse

            raw_res = sync_sec_structured_events_to_warehouse(db_path=db_path, enable_llm=False)
            payload = (
                dict(raw_res)
                if isinstance(raw_res, dict)
                else {"ok": False, "error": "invalid_sec_structured_result"}
            )
            ok = bool(payload.get("ok", "error" not in payload))
            if ok:
                self._sec_structured_last_sync_day = day_str
            n_rows = int(
                payload.get("rows_upserted")
                or payload.get("upserted")
                or payload.get("events_upserted")
                or payload.get("total_events")
                or payload.get("count")
                or 0
            )
            payload["ok"] = ok
            payload["day"] = day_str
            payload["manual"] = manual
            payload["enable_llm"] = False
            payload["paper_only"] = True
            payload["shadow_only"] = True
            if not ok:
                err_txt = sanitize_text(str(payload.get("error") or "sync_failed"))[:100]
                return {
                    "ok": False,
                    "summary": f"SEC 结构化事件同步降级 ({day_str}) · {err_txt}",
                    "payload": payload,
                }
            return {
                "ok": True,
                "summary": f"SEC Form 4 / 8-K 结构化事件入库 {n_rows} 条 · {day_str}",
                "payload": payload,
            }
        except Exception as err:  # noqa: BLE001
            err_txt = sanitize_text(f"{type(err).__name__}: {err}")[:120]
            return {
                "ok": False,
                "summary": f"SEC 结构化事件同步降级: {err_txt}",
                "payload": {
                    "ok": False,
                    "day": day_str,
                    "manual": manual,
                    "enable_llm": False,
                    "paper_only": True,
                    "shadow_only": True,
                    "error": err_txt,
                },
            }

    def _job_dual_domain_paper_drift_daily(self) -> dict[str, Any]:
        """美股 + 加密双域模拟盘 Paper-vs-Backtest 只读漂移审计与落盘缓存（异常优雅降级）。"""
        try:
            from quant_system.research_os.dual_paper_drift import compute_dual_domain_paper_drift

            rt_dir = Path(self.runtime_config_path).parent if self.runtime_config_path else None
            db_path = (rt_dir / "research_os" / "market_warehouse.duckdb") if rt_dir is not None else None
            try:
                vid, _ = self._resolve_crypto_autopilot_venue()
            except Exception:  # noqa: BLE001
                vid = "binance"
            report = compute_dual_domain_paper_drift(
                runtime_dir=rt_dir,
                db_path=db_path,
                venue=vid,
                persist=True,
            )
            payload = dict(report) if isinstance(report, dict) else {"ok": False, "error": "invalid_drift_result"}
            payload["paper_only"] = True
            overall = str(payload.get("overall_status") or "WARMING_UP")
            tf_st = str((payload.get("tradfi") or {}).get("status") or "WARMING_UP")
            cr_st = str((payload.get("crypto") or {}).get("status") or "WARMING_UP")
            return {
                "ok": bool(payload.get("ok", True)),
                "summary": f"双域模拟盘漂移 {overall} · 美股 {tf_st} / 加密 {cr_st} (Paper-Only)",
                "payload": payload,
            }
        except Exception as err:  # noqa: BLE001
            err_txt = sanitize_text(f"{type(err).__name__}: {err}")[:120]
            return {
                "ok": False,
                "summary": f"双域模拟盘漂移审计降级: {err_txt}",
                "payload": {"ok": False, "paper_only": True, "error": err_txt},
            }

    def _job_execution_alpha_shadow_bench(self) -> dict[str, Any]:
        """双域四算法 Execution Alpha 执行降本只读基准与落盘缓存（同日去重，手动触发可穿透，异常不锁去重）。"""
        now_utc = self._current_utc_now()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)
        day_str = now_utc.strftime("%Y-%m-%d")
        manual = self._is_manual_trigger()
        if (not manual) and self._exec_alpha_last_bench_day == day_str:
            return {
                "skipped": True,
                "summary": f"今日 ({day_str}) Execution Alpha 执行降本基准已生成，跳过重复计算",
                "payload": {
                    "skipped": True,
                    "day": day_str,
                    "reason": "same_day_dedup",
                    "paper_only": True,
                    "shadow_only": True,
                    "live_unlock_allowed": False,
                },
            }

        try:
            db_path = self._resolve_warehouse_path()
            report_path = self._resolve_execution_alpha_report_path()
            from quant_system.research_os.execution_alpha_bench import run_warehouse_execution_alpha_report

            raw_res = run_warehouse_execution_alpha_report(
                db_path=db_path,
                persist_path=report_path,
                persist=True,
            )
            payload = (
                dict(raw_res)
                if isinstance(raw_res, dict)
                else {"ok": False, "error": "invalid_execution_alpha_result"}
            )
            ok = bool(payload.get("ok", "error" not in payload))
            if ok:
                self._exec_alpha_last_bench_day = day_str
            payload["ok"] = ok
            payload["day"] = day_str
            payload["manual"] = manual
            payload["paper_only"] = True
            payload["shadow_only"] = True
            payload["live_unlock_allowed"] = False

            if not ok:
                err_txt = sanitize_text(str(payload.get("error") or payload.get("reason") or "benchmark_failed"))[:100]
                return {
                    "ok": False,
                    "summary": f"Execution Alpha 基准降级 ({day_str}) · {err_txt}",
                    "payload": payload,
                }

            algos = payload.get("algorithms") if isinstance(payload.get("algorithms"), dict) else {}
            if not algos and isinstance(payload.get("overall"), dict):
                algos = payload["overall"].get("algorithms") or {}
            adaptive = algos.get("ADAPTIVE_AS_OFI_MAKER") if isinstance(algos.get("ADAPTIVE_AS_OFI_MAKER"), dict) else {}
            saved_bps = payload.get("adaptive_vs_taker_saved_bps")
            if saved_bps is None:
                saved_bps = adaptive.get("saved_vs_taker_bps")
            ann_gain = payload.get("estimated_annual_alpha_gain_pct")
            if ann_gain is None:
                ann_gain = adaptive.get("estimated_annual_alpha_gain_pct")
            metric_bits: list[str] = []
            if isinstance(saved_bps, (int, float)):
                metric_bits.append(f"省 {float(saved_bps):+.2f} bps")
            if isinstance(ann_gain, (int, float)):
                metric_bits.append(f"预估年化 {float(ann_gain):+.2f}%")
            tail = f" · {' / '.join(metric_bits)}" if metric_bits else ""
            return {
                "ok": True,
                "summary": f"Execution Alpha 双域四算法基准已刷新 ({day_str}){tail} (Shadow)",
                "payload": payload,
            }
        except Exception as err:  # noqa: BLE001
            err_txt = sanitize_text(f"{type(err).__name__}: {err}")[:120]
            return {
                "ok": False,
                "summary": f"Execution Alpha 基准降级: {err_txt}",
                "payload": {
                    "ok": False,
                    "day": day_str,
                    "manual": manual,
                    "paper_only": True,
                    "shadow_only": True,
                    "live_unlock_allowed": False,
                    "error": err_txt,
                },
            }

    def _job_research_os_shadow_paper(self) -> dict[str, Any]:
        from quant_system.research_os.shadow_paper_bridge import get_shadow_paper_bridge

        base_dir = (self.runtime_config_path.parent / "research_os") if self.runtime_config_path else None
        bridge = get_shadow_paper_bridge(base_dir=base_dir)
        st = bridge.get_status()
        if not self._is_manual_trigger() and not bool(st.get("active")):
            return {"skipped": True, "summary": "模拟盘前向影跑未激活（可在研究台一键部署冠军配方）"}
        _check_ledger_write(self)
        res = bridge.step_forward_paper(commit_guard=lambda: _check_ledger_write(self))
        if not res.get("ok"):
            return {"ok": False, "summary": str(res.get("error") or "影跑推进跳过")}
        gap = res.get("reality_gap") or {}
        return {
            "ok": True,
            "summary": (
                f"影盘净值 ${res.get('equity_usd', 10000):.2f} ({res.get('forward_return_pct', 0):+.2f}%) · "
                f"估算滑点(半价差) {gap.get('realized_slippage_bps', 0):.1f}bp vs 预期 {gap.get('expected_slippage_bps', 3):.1f}bp"
            ),
        }

    def _job_research_os_warehouse_maintain(self) -> dict[str, Any]:
        from quant_system.research_os.data_warehouse import DEFAULT_WAREHOUSE_PATH, maintain_warehouse

        wh = (self.runtime_config_path.parent / "research_os" / "market_warehouse.duckdb") if self.runtime_config_path else DEFAULT_WAREHOUSE_PATH
        res = maintain_warehouse(db_path=wh, max_agg_age_days=7)
        return {
            "ok": bool(res.get("ok")),
            "summary": f"清理过期逐笔 {res.get('deleted_expired_ticks', 0)} 条 · 体积 {res.get('size_before_mb', 0)}MB → {res.get('size_after_mb', 0)}MB",
        }

    def _job_research_os_central_cycle(self) -> dict[str, Any]:
        from quant_system.research_os.ai_central_dispatcher import get_research_dispatcher

        base_dir = (self.runtime_config_path.parent / "research_os") if self.runtime_config_path else None
        disp = get_research_dispatcher(
            base_dir=base_dir,
            runtime_config_path=self.runtime_config_path,
            secrets_path=self.secrets_path,
            kill_switch_path=self.kill_switch_path,
        )
        status = disp.get_status()
        revision = status.get("config_revision")
        if not isinstance(revision, str) or not revision:
            return {"ok": False, "summary": "科研调度配置无法确认，已取消本轮"}
        timed = not self._is_manual_trigger()
        if timed and status["config"]["auto_enabled"] is not True:
            return {"skipped": True, "summary": "AI 中央科研调度台未开启自动巡航（可在研究台一键开启）"}
        _check_ledger_write(self)
        rep = disp.run_cycle_sync(trigger="autopilot_center", honor_timer=timed, expected_revision=revision,
                                  commit_guard=lambda: _check_ledger_write(self))
        if rep.get("not_due"):
            return {"skipped": True, "summary": "未到下一次科研检查时间"}
        mkt = str(rep.get("market") or status["config"]["market_mode"])
        if not rep.get("ok"):
            return {"ok": False, "summary": str(rep.get("error") or "AI 中央科研调度执行跳过")}
        cta = rep.get("cta_optimization") or {}
        audit = rep.get("ai_audit") or {}
        if rep.get("idle"):
            reason = "验证凭证变化，等待复核" if rep.get("requires_revalidation") else "输入未变，未重复评估"
            if rep.get("stale"):
                reason = "最新收盘行情尚未收齐，未试验"
            return {"ok": True, "run_id": rep.get("run_id"), "summary": f"[{mkt.upper()}] {reason}"}
        ret, sharpe = cta.get("oos_return_pct"), cta.get("oos_sharpe")
        if (cta.get("has_valid_candidate") is False or not cta.get("selected_recipe")
                or not all(type(x) in (int, float) and math.isfinite(x) for x in (ret, sharpe))):
            return {"ok": True, "run_id": rep.get("run_id"), "summary": f"[{mkt.upper()}] 本轮无可评估的候选配方"}
        return {
            "ok": True,
            "run_id": rep.get("run_id"),
            "summary": (
                f"[{mkt.upper()}] {audit.get('grade', 'CAUTION')} · {cta.get('selected_recipe', {}).get('label_cn', '')} · "
                f"20% OOS {ret:+.2f}% (Sharpe {sharpe:.2f})"
            ),
        }

    def _job_pred_arb_radar(self) -> dict[str, Any]:
        is_crypto, _, rt_cfg = self._is_crypto_domain()
        if not is_crypto:
            return {"skipped": True, "summary": "当前为传统金融域，暂跳过 Polymarket 套利雷达"}
        from quant_system.prediction.combinatorial_arb import scan_combinatorial_arbitrage

        res = scan_combinatorial_arbitrage(
            max_events=40,
            target_stake_usd=100.0,
            fee_bps=40.0,
            fetch_clob_depth=True,
            require_clob_all_legs=True,
            save_path=self.pred_arb_path,
            persist=True,
            secrets_path=self.secrets_path,
            risk_free_apy_pct=float(getattr(rt_cfg, "prediction_risk_free_rate_pct", 4.5) or 4.5),
        )
        ops = list(res.get("opportunities") or [])
        exec_ops = [
            o for o in ops
            if o.get("executable")
            and o.get("all_legs_clob_verified")
            and o.get("complete_event_verified", True)
            and (o.get("max_days_to_expiry") is None or float(o["max_days_to_expiry"]) <= 14.0)
        ]
        # Phase IX 硬锁：组合套利雷达后台任务锁定为纯只读观察，严禁自动调用 place_paper_arb_basket 或盲结写入账本
        return {
            "ok": True,
            "summary": (
                f"已扫描 {res.get('events_scanned', 0)} 事件 · CLOB {res.get('clob_books_loaded', 0)} · "
                f"候选 {len(exec_ops)}（只读观察）"
            ),
            "payload": {**res, "observe_only": True, "auto_built": 0},
        }

    def _job_pred_deribit_surface(self) -> dict[str, Any]:
        from quant_system.prediction import l2_tick_recorder as _l2_rec_mod
        from quant_system.prediction.auto_runner import prediction_paper_allowed
        from quant_system.prediction.deribit_options_pricer import (
            execute_deribit_surface_paper_entries,
            scan_deribit_crypto_strike_opportunities,
        )
        from quant_system.prediction.prediction_ledger import PredictionPaperLedger

        try:
            rt_cfg = load_runtime_config(self.runtime_config_path, strict_prediction=True)
        except (OSError, ValueError, TypeError, OverflowError):
            return {"ok": False, "skipped": True, "summary": "配置不可用，跳过预测模拟交易"}
        scan_res = scan_deribit_crypto_strike_opportunities(
            bankroll_usd=rt_cfg.prediction_paper_capital_usd,
            min_edge_pct=max(3.5, min(float(rt_cfg.prediction_auto_min_edge_pct), 6.0)),
            kelly_fraction=rt_cfg.prediction_kelly_fraction,
            fetch_clob_depth=True,
            save_path=self.pred_deribit_path,
            persist=True,
            risk_free_apy_pct=float(getattr(rt_cfg, "prediction_risk_free_rate_pct", 4.5) or 4.5),
        )
        if not scan_res.get("ok"):
            return {
                "ok": False,
                "error": "; ".join(scan_res.get("errors") or ["Deribit 期权曲面不可用"]),
                "summary": "Deribit 期权曲面暂不可用",
                "payload": scan_res,
            }

        # 同步触发障碍 5 档 L2 快照录制（安全 getattr 兼容跨车道导入顺序）
        barrier_l2_recorded = 0
        barrier_rec_fn = getattr(_l2_rec_mod, "record_barrier_l2_snapshots", None)
        if callable(barrier_rec_fn):
            try:
                rec_rows = list(scan_res.get("rows") or [])
                if rec_rows:
                    b_out = barrier_rec_fn(
                        rec_rows,
                        surfaces=scan_res.get("surfaces") if isinstance(scan_res.get("surfaces"), dict) else None,
                        now_utc=datetime.now(timezone.utc),
                    )
                    if isinstance(b_out, dict):
                        barrier_l2_recorded = int(b_out.get("recorded") or 0)
            except Exception as err:  # noqa: BLE001
                logger.warning("Deribit 扫描触发障碍 5 档 L2 录制失败: %s", err)

        placed: list[dict[str, Any]] = []
        alpha_mode = str(getattr(rt_cfg, "prediction_alpha_mode", "route_a_multi_alpha") or "route_a_multi_alpha").lower()
        if alpha_mode == "route_a_multi_alpha" and prediction_paper_allowed(rt_cfg, self.kill_switch_path):
            ledger = PredictionPaperLedger(
                ledger_path=self.pred_ledger_path,
                initial_capital=rt_cfg.prediction_paper_capital_usd,
            )
            init_cap = max(50.0, float(ledger.state.get("initial_capital_usd") or rt_cfg.prediction_paper_capital_usd or 1000.0))
            today_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            today_realized = sum(
                float(s.get("pnl_usd") or 0.0)
                for s in (ledger.state.get("settled") or [])
                if str(s.get("settled_utc") or "").startswith(today_prefix)
            )
            max_loss_usd = init_cap * (float(rt_cfg.prediction_daily_loss_cap_pct) / 100.0)
            daily_halted = bool((today_realized + float(ledger.state.get("unrealized_pnl_usd") or 0.0)) <= -max_loss_usd)
            if not daily_halted:
                from quant_system.prediction.auto_runner import load_prediction_auto_status
                from quant_system.prediction.calibration_engine import compute_online_brier_guard

                auto_st = load_prediction_auto_status(cfg=rt_cfg)
                guard = compute_online_brier_guard(ledger.state, strategy_pillar="DERIBIT_SURFACE")
                scales = (auto_st.get("brier_kelly_mult"), guard.get("kelly_scale_mult"))
                if (not guard.get("circuit_breaker_tripped") and guard.get("status") != "CIRCUIT_BREAKER_HALT"
                        and auto_st.get("brier_guard_status") != "CIRCUIT_BREAKER_HALT"
                        and all(type(s) in (int, float) and 0 < s <= 1 for s in scales)):
                    try:
                        with _prediction_write_guard(self, rt_cfg) as check:
                            placed = execute_deribit_surface_paper_entries(
                                scan_res,
                                ledger,
                                commit_guard=check,
                                max_deribit_open=max(2, min(4, int(rt_cfg.prediction_auto_max_open))),
                                max_single_stake_usd=float(rt_cfg.prediction_max_stake_usd),
                                require_clob_l2=bool(rt_cfg.prediction_require_clob_l2),
                                brier_kelly_mult=min(scales),
                            )
                    except RuntimeConfigConflict:
                        return {"ok": False, "skipped": True, "summary": "模拟授权已变更，取消预测建仓", "payload": {**scan_res, "auto_placed": []}}

        surfs = scan_res.get("surfaces") or {}
        vrp_btc = (surfs.get("BTC") or {}).get("vrp_ratio")
        vrp_tag = f" · VRP={vrp_btc:.2f}" if isinstance(vrp_btc, (int, float)) else ""
        exec_tag = f" · 自动建仓 {len(placed)}" if placed else ""
        l2_tag = f" · L2录制 {barrier_l2_recorded}" if barrier_l2_recorded else ""
        return {
            "ok": True,
            "summary": (
                f"Deribit 曲面匹配 {scan_res.get('matched_count', 0)} 场加密门槛盘 · "
                f"可执行 {scan_res.get('actionable_count', 0)}{vrp_tag}{exec_tag}{l2_tag}"
            ),
            "payload": {**scan_res, "auto_placed": placed, "barrier_l2_recorded": barrier_l2_recorded},
        }

    def _job_pred_slow_lp_maker(self) -> dict[str, Any]:
        from quant_system.prediction.auto_runner import prediction_paper_allowed
        from quant_system.prediction.slow_lp_maker import step_slow_lp_paper_engine

        try:
            rt_cfg = load_runtime_config(self.runtime_config_path, strict_prediction=True)
        except (OSError, ValueError, TypeError, OverflowError):
            return {"ok": False, "skipped": True, "summary": "配置不可用，跳过预测模拟做市"}
        if not prediction_paper_allowed(rt_cfg, self.kill_switch_path):
            return {"ok": True, "skipped": True, "summary": "未授权预测模拟做市"}
        cap = max(100.0, float(rt_cfg.prediction_paper_capital_usd or 1000.0))
        quote_notional = max(15.0, min(50.0, round(cap * 0.025, 2)))
        try:
            res = step_slow_lp_paper_engine(
                max_markets=6,
                quote_notional_usd=quote_notional,
                max_inventory_usd=round(quote_notional * 3.0, 2),
                state_path=self.pred_slow_lp_path,
                persist=True,
                write_guard=lambda: _prediction_write_guard(self, rt_cfg),
            )
        except RuntimeConfigConflict:
            return {"ok": False, "skipped": True, "summary": "模拟授权已变更，取消模拟做市写入"}
        if res.get("ok") is not True:
            return {"ok": False, "summary": "慢盘模拟做市未完成", "payload": res}
        return {
            "ok": True,
            "summary": (
                f"慢盘 LP 活跃 {res.get('active_markets_count', 0)} 场 (双边 {res.get('two_sided_count', 0)}) · "
                f"模拟成交 {res.get('total_fills', 0)} · 模拟盯市 ${float(res.get('pure_spread_pnl_usd') or 0):+.2f} · "
                f"奖励估算 ${float(res.get('lp_rewards_accrued_usd') or 0):+.4f}"
            ),
            "payload": res,
        }

    def _job_pred_tail_carry(self) -> dict[str, Any]:
        from quant_system.prediction.tail_carry import scan_tail_carry_opportunities

        rt_cfg = load_runtime_config(self.runtime_config_path)
        rf_pct = float(getattr(rt_cfg, "prediction_risk_free_rate_pct", 4.5) or 4.5)
        scan_res = scan_tail_carry_opportunities(
            bankroll_usd=rt_cfg.prediction_paper_capital_usd,
            risk_free_apy_pct=rf_pct,
            safety_margin_pct=2.5,
            fetch_clob_depth=True,
            require_clob_l2=bool(rt_cfg.prediction_require_clob_l2),
            save_path=self.pred_tail_carry_path,
            persist=True,
        )
        # Phase IX 硬锁：tail_carry 后台任务锁定为只读观察，禁止自动写入模拟账本
        return {
            "ok": bool(scan_res.get("ok")),
            "summary": (
                f"尾盘债息扫描 {scan_res.get('scanned_count', 0)} 场 · 过三门 {scan_res.get('qualified_count', 0)} · "
                f"可执行 {scan_res.get('executable_count', 0)} (RF>{rf_pct:.1f}% · 只读观察)"
            ),
            "payload": {**scan_res, "observe_only": True, "auto_placed": []},
        }

    def _job_pred_calibration_lab(self) -> dict[str, Any]:
        is_crypto, _, rt_cfg = self._is_crypto_domain()
        if not is_crypto:
            return {"skipped": True, "summary": "当前为传统金融域，跳过 5m 校准实验室"}
        from quant_system.prediction.calibration_engine import run_crypto_5m_walkforward_backtest

        report = run_crypto_5m_walkforward_backtest(
            symbol="BTCUSDT",
            windows=240,
            min_edge_pct=max(1.5, float(rt_cfg.prediction_auto_min_edge_pct or 5.0)),
            slippage_bps=120.0,
            kelly_fraction=float(rt_cfg.prediction_kelly_fraction or 0.25),
            initial_capital_usd=float(rt_cfg.prediction_paper_capital_usd or 1000.0),
            save_path=self.pred_cal_path,
        )
        m = report.get("metrics") or {}
        return {
            "ok": bool(report.get("ok")),
            "summary": f"BTCUSDT 240场 Walk-Forward 已更新 · Brier {m.get('student_t_brier', '-')} · 胜率 {m.get('win_rate_pct', '-')}%",
            "payload": report,
        }

    def _job_pred_clob_preview(self) -> dict[str, Any]:
        is_crypto, _, _ = self._is_crypto_domain()
        if not is_crypto:
            return {"skipped": True, "summary": "当前为传统金融域，跳过 CLOB 演练预览"}
        from quant_system.dashboard.status_builder import _read_json
        from quant_system.prediction.clob_live_executor import preview_or_submit_clob_maker_order

        scan_doc = _read_json(self.pred_scan_path) or {}
        rows = list(scan_doc.get("rows") or [])
        row = next((r for r in rows if r.get("book_source") == "CLOB_L2"), rows[0] if rows else None)
        token_id = str((row.get("clob_token_yes") if isinstance(row, dict) else "") or "0")
        best_bid = float((row.get("clob_best_bid_yes") if isinstance(row, dict) else 0.49) or 0.49)
        best_ask = float((row.get("clob_best_ask_yes") if isinstance(row, dict) else 0.51) or 0.51)
        out = preview_or_submit_clob_maker_order(
            token_id=token_id,
            side="BUY",
            best_bid=max(0.02, min(0.97, best_bid)),
            best_ask=max(0.03, min(0.98, max(best_ask, best_bid + 0.01))),
            stake_usd=10.0,
            post_only=True,
            dry_run=True,
            runtime_config_path=self.runtime_config_path,
            secrets_path=self.secrets_path,
        )
        gate = out.get("gate") or {}
        return {
            "ok": True,
            "summary": f"5重门禁已自动核验 ({gate.get('passed_count', 0)}/{gate.get('total_checks', 5)}) · EIP-712 预览已就绪",
            "payload": out,
        }

    def _job_crypto_omni_autopilot(self) -> dict[str, Any]:
        """纯只读刷新加密衍生品行情矩阵（切回美股时继续保鲜，严禁在看板进程调用 Alpha-X 写账本）。"""
        vid, rt_cfg = self._resolve_crypto_autopilot_venue()
        from quant_system.crypto_derivs.omni_scanner import scan_crypto_omni_matrix
        from quant_system.venues.perps.registry import get_exchange_profile

        pool_mode = str(rt_cfg.crypto_scan_pool or "crypto_major").strip().lower()
        self._check_running_command()
        scan_res = scan_crypto_omni_matrix(
            venue=vid,
            pool_mode=pool_mode,
            use_llm=False,
            limit=12,
            runtime_config_path=self.runtime_config_path,
            secrets_path=self.secrets_path,
        )
        n_rows = len(scan_res.get("rows") or []) if isinstance(scan_res, dict) else 0
        refreshed_pools: list[str] = [pool_mode]

        # 按轮次只读保鲜一个副扫描池，避免 tradfi_perps / binance_alpha 长期停滞不更新
        try:
            prof = get_exchange_profile(vid)
            supported_pools = ["crypto_major"]
            if bool(getattr(prof, "supports_tradfi_perps", False)):
                supported_pools.append("tradfi_perps")
            if vid == "binance":
                supported_pools.append("binance_alpha")
            sec_pools = [p for p in supported_pools if p != pool_mode]
            if sec_pools:
                sec_pool = sec_pools[self._crypto_sec_pool_idx % len(sec_pools)]
                self._crypto_sec_pool_idx += 1
                self._check_running_command()
                scan_crypto_omni_matrix(
                    venue=vid,
                    pool_mode=sec_pool,
                    use_llm=False,
                    limit=12,
                    runtime_config_path=self.runtime_config_path,
                    secrets_path=self.secrets_path,
                )
                refreshed_pools.append(sec_pool)
        except RuntimeConfigConflict:
            raise
        except Exception:  # noqa: BLE001
            pass

        return {
            "ok": True,
            "summary": f"{vid.upper()} 行情矩阵 {n_rows} 标的已只读刷新（交易执行由独立模拟/实盘进程托管）",
            "payload": {
                "venue": vid,
                "rows": n_rows,
                "read_only": True,
                "refreshed_pools": refreshed_pools,
            },
        }

    def _job_crypto_lev_audit(self) -> dict[str, Any]:
        vid, _ = self._resolve_crypto_autopilot_venue()
        from quant_system.crypto_derivs.futures_risk_guard import run_leverage_ruin_audit
        from quant_system.paths import crypto_leverage_audit_path

        res = run_leverage_ruin_audit(symbol="BTCUSDT", venue=vid, save_path=crypto_leverage_audit_path(vid))
        return {
            "ok": True,
            "summary": f"{vid.upper()} BTCUSDT 杠杆压力测试矩阵已自动刷新",
            "payload": res if isinstance(res, dict) else {},
        }

    def _job_crypto_pit_snapshot(self) -> dict[str, Any]:
        vid, _ = self._resolve_crypto_autopilot_venue()
        from quant_system.research_os.crypto_pit_universe import snapshot_exchange_contracts

        snap = snapshot_exchange_contracts(venue=vid)
        n_active = int(snap.get("trading_count") or 0)
        return {
            "ok": bool(snap.get("ok", True)),
            "summary": f"{vid.upper()} PIT 合约快照已追加（在线 {n_active} 个永续合约）",
            "payload": {
                "venue": vid,
                "trading_count": n_active,
                "snapshot_date_utc": snap.get("snapshot_date_utc"),
            },
        }

    def _resolve_edfs_scheduler(self) -> Any | None:
        """安全获取 EDFS 调度器实例（优先复用外部注入实例，缺失时 lazy 初始化默认实例）。"""
        with self._edfs_init_lock:
            if self.edfs_scheduler is None:
                try:
                    from quant_system.research_os.edfs import create_default_edfs_scheduler

                    self.edfs_scheduler = create_default_edfs_scheduler()
                except Exception:
                    return None
            return self.edfs_scheduler

    def _process_edfs_event(self, scheduler: Any, event_id: str) -> str:
        """只在现有事件入队后处理一步。没有核准假设时不产生试验。"""
        if not callable(getattr(scheduler, "tick", None)):
            return ""
        _check_ledger_write(self)
        outcome = scheduler.tick()
        if not event_id or (outcome.get("event") or {}).get("event_id") != event_id:
            return ""
        return str(outcome.get("action") or "")

    def _job_crypto_paper_drift_audit(self) -> dict[str, Any]:
        vid, _ = self._resolve_crypto_autopilot_venue()
        from quant_system.prism_core.alpha_x.paper_drift_audit import audit_alpha_x_paper_drift

        edfs_sched = self._resolve_edfs_scheduler()
        report = audit_alpha_x_paper_drift(venue=vid, persist=True, edfs_scheduler=edfs_sched)
        if report.get("edfs_enqueued") is True:
            event_id = (report.get("edfs_event") or {}).get("event_id")
            report["edfs_action"] = self._process_edfs_event(edfs_sched, event_id)
        drifted = bool(report.get("drift_detected"))
        n_tr = int(report.get("total_closed_trades") or 0)
        reasons = report.get("drift_reasons") or []
        return {
            "ok": True,
            "summary": (
                f"{vid.upper()} 纸面对账发现漂移（{', '.join(str(r) for r in reasons[:2])}）"
                if drifted
                else f"{vid.upper()} 纸面对账正常（累计 {n_tr} 笔闭环，成本在容差内）"
            ),
            "payload": report if isinstance(report, dict) else {},
        }

    @staticmethod
    def _build_carry_market_snapshots(
        ax_state: dict[str, Any],
        *,
        prem_map: dict[str, Any] | None = None,
        ws_snapshots: dict[str, Any] | None = None,
        scan_rows: list[dict[str, Any]] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """构造 Carry 影子账本行情快照：严格区分独立现货参考价(index/spot)与永续价(mark/perp)。"""

        def _pos_px(val: Any) -> float:
            try:
                f = float(val)
                return f if math.isfinite(f) and f > 0.0 else 0.0
            except (TypeError, ValueError):
                return 0.0

        def _as_dict(obj: Any) -> dict[str, Any]:
            if isinstance(obj, dict):
                return obj
            if hasattr(obj, "to_dict") and callable(obj.to_dict):
                d = obj.to_dict()
                return d if isinstance(d, dict) else {}
            return {}

        cta_meta = ax_state.get("cta_meta") if isinstance(ax_state, dict) else {}
        if not isinstance(cta_meta, dict):
            cta_meta = {}
        fr_pct_map = cta_meta.get("live_funding_rates_pct") or {}
        iv_map = cta_meta.get("live_funding_intervals_sec") or {}
        pos_map = ax_state.get("positions") if isinstance(ax_state, dict) else {}
        sig_list = ax_state.get("last_signals") if isinstance(ax_state, dict) else []

        # 汇总各源按 symbol 索引的快照（不修改原始结构）
        prem_by_sym: dict[str, dict[str, Any]] = {}
        if isinstance(prem_map, dict):
            for k, v in prem_map.items():
                d = _as_dict(v)
                if d:
                    prem_by_sym[str(k).strip().upper()] = d

        meta_snap_by_sym: dict[str, dict[str, Any]] = {}
        for snap_key in ("premium_snapshots", "market_snapshots", "tickers"):
            raw_snaps = cta_meta.get(snap_key)
            if isinstance(raw_snaps, dict):
                for k, v in raw_snaps.items():
                    su = str(k).strip().upper()
                    d = _as_dict(v)
                    if su and d and su not in meta_snap_by_sym:
                        meta_snap_by_sym[su] = d

        ws_by_sym: dict[str, dict[str, Any]] = {}
        if isinstance(ws_snapshots, dict):
            for k, v in ws_snapshots.items():
                d = _as_dict(v)
                if d:
                    ws_by_sym[str(k).strip().upper()] = d

        scan_by_sym: dict[str, dict[str, Any]] = {}
        if isinstance(scan_rows, list):
            for row in scan_rows:
                if isinstance(row, dict):
                    su = str(row.get("symbol") or "").strip().upper()
                    if su and su not in scan_by_sym:
                        scan_by_sym[su] = row

        pos_by_sym: dict[str, dict[str, Any]] = {}
        if isinstance(pos_map, dict):
            for k, v in pos_map.items():
                if isinstance(v, dict):
                    pos_by_sym[str(k).strip().upper()] = v

        sig_by_sym: dict[str, dict[str, Any]] = {}
        if isinstance(sig_list, list):
            for s in sig_list:
                if isinstance(s, dict):
                    su = str(s.get("symbol") or "").strip().upper()
                    if su and su not in sig_by_sym:
                        sig_by_sym[su] = s

        def _meta_price_from_maps(sym: str, map_keys: tuple[str, ...]) -> float:
            for mk in map_keys:
                mp = cta_meta.get(mk)
                if isinstance(mp, dict):
                    px = _pos_px(mp.get(sym))
                    if px > 0.0:
                        return px
            return 0.0

        snaps: dict[str, dict[str, Any]] = {}
        if not isinstance(fr_pct_map, dict):
            return snaps

        for sym_raw, fr_pct in fr_pct_map.items():
            sym = str(sym_raw).strip().upper()
            if not sym:
                continue
            try:
                fr_dec = float(fr_pct) / 100.0
                if not math.isfinite(fr_dec):
                    continue
            except (TypeError, ValueError):
                continue

            sources = [
                src
                for src in (
                    prem_by_sym.get(sym),
                    meta_snap_by_sym.get(sym),
                    ws_by_sym.get(sym),
                    scan_by_sym.get(sym),
                    pos_by_sym.get(sym),
                    sig_by_sym.get(sym),
                )
                if isinstance(src, dict)
            ]

            # 1) 优先读取独立现货参考价 index_price / spot_price
            spot_px = 0.0
            for src in sources:
                spot_px = _pos_px(src.get("index_price")) or _pos_px(src.get("spot_price"))
                if spot_px > 0.0:
                    break
            if spot_px <= 0.0:
                spot_px = _meta_price_from_maps(sym, ("live_index_prices", "index_prices", "spot_prices"))

            # 2) 优先读取永续价 mark_price / perp_price
            perp_px = 0.0
            has_independent_perp = False
            for src in sources:
                perp_px = _pos_px(src.get("mark_price")) or _pos_px(src.get("perp_price"))
                if perp_px > 0.0:
                    has_independent_perp = True
                    break
            if perp_px <= 0.0:
                perp_px = _meta_price_from_maps(sym, ("live_mark_prices", "mark_prices", "perp_prices"))
                if perp_px > 0.0:
                    has_independent_perp = True
            if perp_px <= 0.0:
                for src in sources:
                    perp_px = _pos_px(src.get("last_price")) or _pos_px(src.get("mid")) or _pos_px(src.get("entry_price"))
                    if perp_px > 0.0:
                        break

            # 3) 若未直接提供 index_price，但行情快照带有真实非零 basis_bps 与 mark_price，则按基差公式还原独立现货价
            if spot_px <= 0.0 and perp_px > 0.0:
                for src in sources:
                    raw_bps = src.get("basis_bps")
                    if raw_bps is None:
                        continue
                    try:
                        bps_f = float(raw_bps)
                    except (TypeError, ValueError):
                        continue
                    if math.isfinite(bps_f) and abs(bps_f) > 1e-9:
                        denom = 1.0 + bps_f / 10_000.0
                        if denom > 0.1:
                            ref_mark = _pos_px(src.get("mark_price")) or perp_px
                            spot_px = ref_mark / denom
                            break

            has_independent_spot = spot_px > 0.0
            if not has_independent_spot and perp_px <= 0.0:
                continue

            if not has_independent_spot:
                spot_px = perp_px
                basis_estimated = False
            elif perp_px <= 0.0:
                perp_px = spot_px
                basis_estimated = False
            else:
                basis_estimated = bool(has_independent_spot and (has_independent_perp or abs(perp_px - spot_px) > 1e-12))

            iv_sec = int(iv_map.get(sym) or 28_800) if isinstance(iv_map, dict) else 28_800
            snaps[sym] = {
                "spot_price": round(spot_px, 6),
                "perp_price": round(perp_px, 6),
                "index_price": round(spot_px, 6) if has_independent_spot else 0.0,
                "mark_price": round(perp_px, 6),
                "funding_rate": fr_dec,
                "funding_interval_sec": iv_sec,
                "basis_estimated": basis_estimated,
            }
        return snaps

    def _resolve_carry_shadow_path(self) -> Path | None:
        if self.runtime_config_path is not None:
            return Path(self.runtime_config_path).parent / "crypto" / "carry_shadow_ledger.json"
        return None

    def _job_crypto_carry_shadow(self) -> dict[str, Any]:
        vid, rt_cfg = self._resolve_crypto_autopilot_venue()
        from quant_system.paths import crypto_alpha_state_path, crypto_scan_path
        from quant_system.prism_core.alpha_x.carry_shadow_ledger import step_carry_shadow_ledger
        from quant_system.prism_core.alpha_x.execution_fsm import load_alpha_x_state

        ax_state = load_alpha_x_state(vid, state_path=crypto_alpha_state_path(vid))
        ws_snaps: dict[str, Any] = {}
        try:
            from quant_system.prism_core.realtime.ws_stream import get_realtime_feed

            feed = get_realtime_feed(vid, auto_start=False)
            if feed is not None and hasattr(feed, "snapshots"):
                raw_ws = feed.snapshots()
                if isinstance(raw_ws, dict):
                    ws_snaps = raw_ws
        except Exception:  # noqa: BLE001
            pass

        scan_rows: list[dict[str, Any]] = []
        pool_mode = str(getattr(rt_cfg, "crypto_scan_pool", None) or "crypto_major").strip().lower()
        for pm in dict.fromkeys((pool_mode, "crypto_major")):
            try:
                doc = safe_read_json(crypto_scan_path(vid, pm))
                if isinstance(doc, dict) and isinstance(doc.get("rows"), list):
                    scan_rows.extend(r for r in doc["rows"] if isinstance(r, dict))
            except Exception:  # noqa: BLE001
                continue

        snaps = self._build_carry_market_snapshots(
            ax_state if isinstance(ax_state, dict) else {},
            ws_snapshots=ws_snaps,
            scan_rows=scan_rows,
        )
        carry_state_path = self._resolve_carry_shadow_path()
        st: dict[str, Any] = {}
        payload: dict[str, Any]
        if snaps:
            step_kwargs: dict[str, Any] = {"market_snapshots": snaps, "persist": True}
            if carry_state_path is not None:
                step_kwargs["state_path"] = carry_state_path
            _check_ledger_write(self)
            res = step_carry_shadow_ledger(**step_kwargs, commit_guard=lambda: _check_ledger_write(self))
            st = res.get("state") or {} if isinstance(res, dict) else {}
            payload = {**res, "market_snapshots": snaps} if isinstance(res, dict) else {"market_snapshots": snaps}
        else:
            payload = {
                "ok": True,
                "shadow_only": True,
                "ledger_skipped": True,
                "market_snapshots": {},
            }

        cross_venue_scan: dict[str, Any] | None = None
        cv_suffix = ""
        try:
            from quant_system.prism_core.alpha_x.cross_venue_funding_arb import (
                scan_cross_venue_funding_opportunities,
            )

            raw_cv = scan_cross_venue_funding_opportunities(top_n=5)
            if isinstance(raw_cv, dict):
                cc_top = [r for r in (raw_cv.get("cash_and_carry_top") or []) if isinstance(r, dict)][:5]
                sp_top = [r for r in (raw_cv.get("cross_venue_spread_top") or []) if isinstance(r, dict)][:5]
                cc_elig = int(
                    raw_cv["cash_and_carry_eligible_count"]
                    if raw_cv.get("cash_and_carry_eligible_count") is not None
                    else sum(1 for r in cc_top if bool(r.get("eligible")))
                )
                sp_elig = int(
                    raw_cv["cross_venue_spread_eligible_count"]
                    if raw_cv.get("cross_venue_spread_eligible_count") is not None
                    else sum(1 for r in sp_top if bool(r.get("eligible")))
                )
                now_dt = self._current_utc_now()
                if now_dt.tzinfo is None:
                    now_dt = now_dt.replace(tzinfo=timezone.utc)
                else:
                    now_dt = now_dt.astimezone(timezone.utc)
                cross_venue_scan = {
                    "ok": bool(raw_cv.get("ok", True)),
                    "shadow_only": True,
                    "scanned_utc": str(raw_cv.get("scanned_utc") or now_dt.isoformat(timespec="seconds")),
                    "cash_and_carry_top": cc_top,
                    "cross_venue_spread_top": sp_top,
                    "cash_and_carry_count": len(cc_top),
                    "cross_venue_spread_count": len(sp_top),
                    "eligible_cash_and_carry_count": cc_elig,
                    "eligible_cross_venue_count": sp_elig,
                    "venue_errors": dict(raw_cv.get("venue_errors") or {}),
                }
                cv_suffix = f" · 跨所套息 现永{cc_elig}/{len(cc_top)} 价差{sp_elig}/{len(sp_top)}"
                try:
                    from quant_system.io_utils import atomic_write_json

                    cache_p = self._resolve_cross_venue_scan_cache_path()
                    cache_p.parent.mkdir(parents=True, exist_ok=True)
                    atomic_write_json(cache_p, cross_venue_scan, before_replace=lambda: _check_ledger_write(self))
                except RuntimeConfigConflict:
                    raise
                except Exception:  # noqa: BLE001
                    pass
        except RuntimeConfigConflict:
            raise
        except Exception as err:  # noqa: BLE001
            cross_venue_scan = {
                "ok": False,
                "shadow_only": True,
                "error": sanitize_text(f"{type(err).__name__}: {err}")[:120],
                "cash_and_carry_top": [],
                "cross_venue_spread_top": [],
                "cash_and_carry_count": 0,
                "cross_venue_spread_count": 0,
                "eligible_cash_and_carry_count": 0,
                "eligible_cross_venue_count": 0,
                "venue_errors": {},
            }

        if isinstance(payload, dict) and cross_venue_scan is not None:
            payload["cross_venue_scan"] = cross_venue_scan

        if not snaps:
            cv_ok = bool(isinstance(cross_venue_scan, dict) and cross_venue_scan.get("ok"))
            if cv_ok:
                return {
                    "ok": True,
                    "summary": f"{vid.upper()} 暂无本地资金费快照，已完成跨所扫盘{cv_suffix}",
                    "payload": payload,
                }
            err_msg = str((cross_venue_scan or {}).get("error") or "跨所套息扫盘失败")
            return {
                "ok": False,
                "error": err_msg,
                "summary": f"{vid.upper()} 暂无本地资金费快照且跨所扫盘失败：{err_msg[:80]}",
                "payload": payload,
            }

        return {
            "ok": True,
            "summary": (
                f"{vid.upper()} 期现套息影子净值 ${float(st.get('equity_usd') or 10000.0):,.2f} · "
                f"在手 {len(st.get('positions') or {})} 对 · 累计收息 ${float(st.get('funding_earned_usd') or 0.0):.2f}"
                f"{cv_suffix}"
            ),
            "payload": payload,
        }

    def _should_skip_tradfi(self, *, require_tradfi_venue: bool = False) -> tuple[bool, Any]:
        is_crypto, _, rt_cfg = self._is_crypto_domain()
        if require_tradfi_venue and is_crypto and not self._is_manual_trigger():
            return True, rt_cfg
        return False, rt_cfg

    def _job_tradfi_risk_radar(self) -> dict[str, Any]:
        rt_cfg = load_runtime_config(self.runtime_config_path)
        from quant_system.broker import schwab_oauth
        from quant_system.paths import RISK_RADAR_PATH
        from quant_system.risk_radar import build_risk_radar_report, radar_path_for_venue
        from quant_system.runtime_config import is_tradfi_venue

        cfg_venue = str(rt_cfg.venue or "").strip().lower()
        if is_tradfi_venue(cfg_venue):
            venue = cfg_venue
        elif schwab_oauth.ready():
            # 即使用户前台切到了加密分区，只要已授权嘉信 OAuth 也应持续后台刷新美股实盘雷达，避免持仓停更数日
            venue = "schwab"
        else:
            return {"skipped": True, "summary": "当前处于加密通道且未配置美股券商实盘授权，已跳过美股实盘雷达"}
        try:
            target_save = self.risk_radar_path if (self.risk_radar_path is not None and venue == "schwab") else radar_path_for_venue(venue)
            report = build_risk_radar_report(
                include_8k=True,
                use_deepseek=False,
                save_path=target_save or RISK_RADAR_PATH,
                venue=venue,
                runtime_config_path=self.runtime_config_path,
                secrets_path=self.secrets_path,
            )
        except Exception as err:  # noqa: BLE001
            # 未配置/未授权嘉信凭证时优雅跳过，不报红警刷屏
            msg = sanitize_text(str(err))[:100]
            if any(k in msg.lower() for k in ("token", "auth", "secret", "key", "credential", "授权", "凭证", "未配置")):
                return {"skipped": True, "summary": f"嘉信未就绪或待重新授权：{msg}"}
            raise
        acc = report.get("account") or {}
        alerts = report.get("alerts") or []
        return {
            "ok": True,
            "summary": (
                f"{venue.upper()} 只读雷达已刷新 · 净资产 ${float(acc.get('liquidation_value_usd') or 0):,.0f} · "
                f"{int(acc.get('n_positions') or 0)} 持仓 · {len(alerts)} 条警报"
            ),
            "payload": {
                "generated_utc": report.get("generated_utc", ""),
                "venue": venue,
                "n_positions": int(acc.get("n_positions") or 0),
                "alert_count": len(alerts),
            },
        }

    def _job_tradfi_dynamic_universe(self) -> dict[str, Any]:
        skip, _ = self._should_skip_tradfi()
        if skip:
            return {"skipped": True, "summary": "当前处于加密分区，美股动态选股宇宙待命"}
        from quant_system.strategy.dynamic_universe import resolve_active_dynamic_universe

        dyn = resolve_active_dynamic_universe()
        eff = list(dyn.get("effective_universe") or ())
        src = str(dyn.get("source") or "local_closed_bars")
        return {
            "ok": True,
            "summary": f"动态宇宙已重扫 · 有效标的 {len(eff)} 只 · Top3: {', '.join(eff[:3]) or '-'} ({src})",
            "payload": dyn if isinstance(dyn, dict) else {"effective_universe": eff},
        }

    def _current_utc_now(self) -> datetime:
        return datetime.now(timezone.utc)

    def _job_tradfi_opra_options_sync(self) -> dict[str, Any]:
        """嘉信只读 OPRA 期权曲面离线历史回灌 + 美股交易时段每日增量同步 + EDFS 数据落盘通知。"""
        from quant_system.options.schwab_chain import (
            backfill_options_snapshots_to_warehouse,
            collect_live_option_snapshots,
        )
        from quant_system.paths import OPTIONS_SNAPSHOTS_DIR
        from quant_system.options.opra import close_window, eligible_snapshot
        from quant_system.research_os.data_warehouse import opra_warehouse_nowait, warehouse_connection
        from quant_system.research_os.opra_defense import SYMBOLS, missing_daily

        db_path = self._resolve_warehouse_path()
        default_dir = db_path.parent.parent / "options_snapshots" if self.runtime_config_path else OPTIONS_SNAPSHOTS_DIR
        snap_dir = Path(self.options_snapshots_dir) if self.options_snapshots_dir else default_dir

        def clock() -> datetime:
            stamp = self._current_utc_now()
            return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)

        now_utc = clock()
        day_str = _to_us_eastern(now_utc).date().isoformat()
        manual = self._is_manual_trigger()

        # 回灌前先记录当日 summary.json 既有修改时间，避免离线补建 summary.json 误触发 3h 去重
        today_summary_path = snap_dir / day_str / "summary.json"
        pre_backfill_mtime: float | None = None
        if today_summary_path.is_file():
            try:
                pre_backfill_mtime = float(today_summary_path.stat().st_mtime)
            except OSError:
                pre_backfill_mtime = None

        backfill_res: dict[str, Any] = {
            "ok": False,
            "days_scanned": 0,
            "days_backfilled": 0,
            "rows_upserted": 0,
            "latest_date": None,
        }
        closing = not manual and close_window(now_utc)
        try:
            with opra_warehouse_nowait() if closing else nullcontext():
                bf = backfill_options_snapshots_to_warehouse(
                    snapshot_dir=snap_dir, warehouse_db_path=db_path, incremental=True,
                    session_day=day_str if closing else None,
                )
            if isinstance(bf, dict):
                backfill_res = bf
        except Exception as err:  # noqa: BLE001
            backfill_res = {
                "ok": False,
                "days_scanned": 0,
                "days_backfilled": 0,
                "rows_upserted": 0,
                "latest_date": None,
                "error": sanitize_text(str(err))[:100],
            }

        bf_tag = (
            f"离线回灌 {int(backfill_res.get('days_backfilled') or 0)} 日/"
            f"{int(backfill_res.get('rows_upserted') or 0)} 条"
        )
        # 回灌可能横跨收盘窗口，不能沿用回灌前的盘中去重和档数。
        now_utc = clock()
        now_et = _to_us_eastern(now_utc)
        if day_str != now_et.date().isoformat():
            day_str = now_et.date().isoformat()
            pre_backfill_mtime = None
        if (not manual) and (not _is_us_equity_opra_window(now_et)):
            return {
                "skipped": True,
                "summary": f"非美股常规交易时段 (ET {now_et.strftime('%a %H:%M')})，跳过实时采集 · {bf_tag}",
                "payload": {
                    "reason": "outside_us_rth",
                    "et_time": now_et.isoformat(timespec="seconds"),
                    "backfill": backfill_res,
                },
            }

        # 盘中摘要不能挤掉收盘批次。缺失或不合格的标的可在窗口内单独重试。
        remaining = None
        retry_daily = []
        archive_only = False
        if not manual and close_window(now_utc):
            from quant_system.options.schwab_chain import DEFAULT_OPTION_WATCHLIST
            from quant_system.research_os.opra_defense import sync_daily, verified_sessions

            daily = {}
            archive_only = backfill_res.get("ok") is False
            if not archive_only and db_path.is_file():
                try:
                    with opra_warehouse_nowait(), warehouse_connection(db_path) as con:
                        # 排队时已有其它写入完成，按取得锁后的时点核对，避免重复请求。
                        now_utc = clock()
                        daily = verified_sessions(con, now_utc, now_et.date()).get(now_et.date(), {})
                        retry_daily = missing_daily(con, daily, now_et.date(), now_utc)
                except Exception:
                    # 读库失败不能错过当日原件。未能核实入库前不发送研究通知。
                    archive_only = True
            if not close_window(clock()):
                return {"skipped": True, "summary": "读库期间收盘，停止采集", "payload": {"reason": "outside_us_rth"}}
            remaining = [s for s in DEFAULT_OPTION_WATCHLIST if s not in daily]
            if not remaining and not retry_daily and not archive_only:
                return {"skipped": True, "summary": "当日收盘样本已齐",
                        "payload": {"reason": "close_complete", "close_sample_ready": all(s in daily for s in SYMBOLS)}}
        elif not manual and pre_backfill_mtime is not None:
            age_real = time.time() - pre_backfill_mtime
            age_ref = now_utc.timestamp() - pre_backfill_mtime
            recent_ages = [max(0.0, a) for a in (age_real, age_ref) if -5.0 <= a < 10_800.0]
            if recent_ages:
                age_sec = min(recent_ages)
                return {
                    "skipped": True,
                    "summary": (
                        f"当日 ({day_str}) OPRA 曲面快照已于 {int(age_sec // 60)} 分钟前更新 (<3h 去重) · {bf_tag}"
                    ),
                    "payload": {
                        "reason": "recent_snapshot_exists",
                        "as_of_date": day_str,
                        "age_sec": round(age_sec, 1),
                        "backfill": backfill_res,
                    },
                }

        self._check_running_command()
        try:
            def collect(targets):
                if targets == []:
                    return []
                return collect_live_option_snapshots(
                    snapshot_dir=snap_dir, persist_warehouse=not archive_only, warehouse_db_path=db_path,
                    **({"symbols": targets, "strike_count": None} if targets else {}),
                )

            # 先收尚缺的核心期权，再补核心日线，最后才轮到额外标的。
            core = [s for s in remaining if s in SYMBOLS] if retry_daily else []
            recs = collect(core) or []
            if retry_daily and close_window(clock()):
                from quant_system.broker import schwab_oauth

                try:
                    with opra_warehouse_nowait():
                        client = schwab_oauth.client()
                        stamp = clock()
                        if close_window(stamp) and _to_us_eastern(stamp).date() == now_et.date():
                            sync_daily(client, retry_daily, stamp, db_path)
                except Exception:
                    # 未授权、请求或写库失败保留缺口，下一轮只重试缺失项。
                    pass
            extra = [s for s in remaining if s not in SYMBOLS] if retry_daily else remaining
            stamp = clock()
            if not retry_daily or (close_window(stamp) and _to_us_eastern(stamp).date() == now_et.date()):
                recs.extend(collect(extra) or [])
        except Exception as err:  # noqa: BLE001
            # 未配置/未授权嘉信凭证时按 _job_tradfi_risk_radar 同款风格优雅跳过，不刷红警
            msg = sanitize_text(str(err))[:100]
            err_sig = f"{type(err).__name__} {msg}".lower()
            if isinstance(err, (FileNotFoundError, PermissionError)) or any(
                k in err_sig
                for k in (
                    "token",
                    "auth",
                    "oauth",
                    "schwab",
                    "secret",
                    "key",
                    "credential",
                    "授权",
                    "凭证",
                    "未配置",
                    "未登录",
                )
            ):
                return {
                    "skipped": True,
                    "summary": f"嘉信未就绪或待重新授权：{msg} · {bf_tag}",
                    "payload": {
                        "reason": "schwab_auth_unavailable",
                        "backfill": backfill_res,
                    },
                }
            raise

        completed = clock()
        available_at = datetime.fromtimestamp(math.ceil(completed.timestamp()), timezone.utc)
        archived = [r for r in (recs or []) if isinstance(r, dict) and not r.get("error")
                    and r.get("symbol") and r.get("data_source") != "unavailable"]
        if archive_only:
            return {
                "ok": False, "skipped": False,
                "summary": f"研究库暂不可用，已保存 {len(archived)} 份期权原件，待补录核验",
                "payload": {"reason": "warehouse_unavailable", "archived_count": len(archived),
                            "symbols_count": 0, "failed_count": len(recs or []) - len(archived),
                            "edfs_enqueued": False},
            }
        valid_recs = [r for r in archived if r.get("quality") == "verified"
                      and eligible_snapshot(r, r["symbol"], day_str, available_at)]
        symbols = [r["symbol"] for r in valid_recs]
        symbols_count = len(symbols)
        preview_count = len(archived) - symbols_count
        failed_count = len(recs or []) - len(archived)
        # 回应行数不能证明昨天在内的连续历史。新收和补收共用同一套落库检查。
        requested = [s for s in SYMBOLS if s in symbols or s in retry_daily]
        bars_missing = len(requested)
        if requested and db_path.is_file():
            try:
                with opra_warehouse_nowait() if remaining is not None else nullcontext():
                    with warehouse_connection(db_path) as con:
                        checked_at = clock()
                        if remaining is not None:
                            daily = verified_sessions(con, checked_at, now_et.date()).get(now_et.date(), {})
                            requested = [s for s in SYMBOLS if s in daily or s in requested]
                        bars_missing = len(missing_daily(con, requested, now_et.date(), checked_at))
            except Exception:
                # 未能复核时仍视为缺失，不发完成回执。
                pass
        if remaining == [] and retry_daily:
            return {
                "ok": not bars_missing, "skipped": False,
                "summary": f"收盘期权已齐，日线仍不足 {bars_missing} 个标的",
                "payload": {"reason": "daily_missing" if bars_missing else "close_complete",
                            "daily_missing": bars_missing, "edfs_enqueued": False,
                            "close_sample_ready": not bars_missing and all(s in daily for s in SYMBOLS)},
            }
        # 通知表示新截面入库。收盘研究齐备另看固定八只及其连续日线。
        close_ready = None
        if remaining is not None:
            close_ready = not bars_missing and all(s in daily for s in SYMBOLS)
        as_of_date = day_str

        edfs_enqueued = False
        edfs_note = ""
        edfs_action = ""
        scheduler = self._resolve_edfs_scheduler() if symbols_count >= 1 else None
        # 收件数量可先报告。研究通知须等到入库的整秒，并以当下时钟复核。
        if scheduler is not None:
            delay = (available_at - clock()).total_seconds()
            if 0 < delay < 1:
                time.sleep(delay)
            if clock() < available_at:
                edfs_note = "尚未到研究可用时间"
                scheduler = None
        if scheduler is not None and hasattr(scheduler, "enqueue_event"):
            try:
                from quant_system.research_os.edfs.models import TriggerEvent, TriggerEventType

                ev = TriggerEvent(
                    event_id=f"opra_sync_{as_of_date}_{'_'.join(sorted(symbols))}",
                    event_type=TriggerEventType.DATA_INGESTED,
                    priority=1,
                    timestamp_utc=available_at,
                    payload={
                        "source": "schwab_opra_options_sync",
                        "as_of_date": as_of_date,
                        "symbols_count": symbols_count,
                        "symbols": symbols,
                    },
                )
                _check_ledger_write(self)
                res_q = scheduler.enqueue_event(ev)
                if isinstance(res_q, tuple) and len(res_q) >= 1:
                    edfs_enqueued = bool(res_q[0])
                    edfs_note = str(res_q[1]) if len(res_q) >= 2 else ""
                else:
                    edfs_enqueued = True
                if edfs_enqueued:
                    edfs_action = self._process_edfs_event(scheduler, ev.event_id)
            except RuntimeConfigConflict:
                raise
            except Exception as err:  # noqa: BLE001
                edfs_note = sanitize_text(str(err))[:80]

        return {
            "ok": True,
            "skipped": not archived,
            "summary": (
                f"嘉信期权合格 {symbols_count}，仅预览 {preview_count}，失败 {failed_count}，"
                f"日线待核或不足 {bars_missing} ({as_of_date}) · {bf_tag}"
                + (" · 收盘研究样本未齐" if close_ready is False else "")
                + (" · 已推送 EDFS" if edfs_enqueued else "")
            ),
            "payload": {
                "as_of_date": as_of_date,
                "symbols_count": symbols_count,
                "preview_count": preview_count,
                "failed_count": failed_count,
                "daily_missing": bars_missing,
                "close_sample_ready": close_ready,
                "symbols": symbols,
                "backfill": backfill_res,
                "edfs_enqueued": edfs_enqueued,
                "edfs_action": edfs_action,
                "edfs_note": edfs_note,
            },
        }

    def _job_tradfi_h19_watchlist(self) -> dict[str, Any]:
        skip, _ = self._should_skip_tradfi()
        if skip:
            return {"skipped": True, "summary": "当前处于加密分区，H19 观察清单待命"}
        from quant_system.paths import H19_WATCHLIST_PATH
        from quant_system.strategy.h19_watchlist import generate_h19_watchlist_pre2025

        save_p = self.h19_watchlist_path or H19_WATCHLIST_PATH
        existing = safe_read_json(save_p)
        cache_fresh = False
        if save_p.is_file():
            try:
                cache_fresh = (time.time() - save_p.stat().st_mtime) < 86_400.0
            except OSError:
                cache_fresh = False
        if cache_fresh and existing and isinstance(existing.get("holdings"), list) and len(existing["holdings"]) > 0:
            top3 = [str(h.get("symbol") or "") for h in existing["holdings"][:3]]
            return {
                "ok": True,
                "summary": (
                    f"H19 观察清单校验就绪 · {existing.get('as_of', '-')} · "
                    f"{len(existing['holdings'])} 只入选 · Top3: {', '.join(top3)}"
                ),
                "payload": {"as_of": existing.get("as_of"), "count": len(existing["holdings"]), "top3": top3},
            }
        self._check_running_command()
        rep = generate_h19_watchlist_pre2025(top_k=20, save_path=save_p)
        holds = list(rep.get("holdings") or [])
        top3 = [str(h.get("symbol") or "") for h in holds[:3]]
        return {
            "ok": True,
            "summary": f"H19 观察清单已生成 · {rep.get('as_of', '-')} · {len(holds)} 只入选 · Top3: {', '.join(top3)}",
            "payload": {"as_of": rep.get("as_of"), "count": len(holds), "top3": top3},
        }

    def _job_prism_make_ws_sync(self) -> dict[str, Any]:
        from quant_system.prediction.dual_ws_feed import get_global_dual_ws

        scan_doc = safe_read_json(self.pred_scan_path) or {}
        assets: list[str] = []
        for r in scan_doc.get("rows") or []:
            if isinstance(r, dict):
                yes, no = (str(r.get(k) or "").strip() for k in ("clob_token_yes", "clob_token_no"))
                if yes and no and yes != no and yes not in assets and no not in assets:
                    assets.extend((yes, no))
                    if len(assets) == 80:
                        break
        ws = get_global_dual_ws(auto_start=True)
        ws.update_clob_assets(assets)
        snap = ws.snapshot()
        return {
            "ok": True,
            "summary": (
                f"Binance WS={'在线' if snap.get('binance_connected') else '重连中'} · "
                f"CLOB WS={'在线' if snap.get('clob_connected') else '等待订阅'} ({len(assets)} 资产)"
            ),
            "payload": {"ws": snap},
        }

    def _job_prism_make_quotes_and_arb(self) -> dict[str, Any]:
        from quant_system.prediction.dual_ws_feed import get_global_dual_ws
        from quant_system.prediction.logit_market_maker import (
            compute_logit_as_quotes,
            detect_cross_duration_arbitrage,
        )

        scan_doc = safe_read_json(self.pred_scan_path) or {}
        rows = list(scan_doc.get("rows") or [])
        ws_snap = get_global_dual_ws(auto_start=False).snapshot()
        spots_ws = ws_snap.get("spots") or {}
        books_ws = ws_snap.get("books") or {}

        quotes: list[dict[str, Any]] = []
        active_two_sided = 0
        for r in rows[:16]:
            if not isinstance(r, dict) or not r.get("is_crypto_short"):
                continue
            sym = str(r.get("underlying_symbol") or "").upper()
            tok_yes = str(r.get("clob_token_yes") or "")
            ws_b = books_ws.get(tok_yes) or {}
            ws_s = spots_ws.get(sym) or {}
            m_bid = float(ws_b.get("best_bid") or r.get("clob_best_bid_yes") or 0.0)
            m_ask = float(ws_b.get("best_ask") or r.get("clob_best_ask_yes") or 0.0)
            fair_p = float(r.get("calibrated_prob_yes") or r.get("market_prob_yes") or 0.5)
            sec_rem = float(r.get("seconds_to_expiry") or 0.0)
            iv = float(r.get("short_interval_sec") or 300.0)
            sigma_1m = float(r.get("sigma_1m_pct") or 0.15)
            q = compute_logit_as_quotes(
                fair_prob=fair_p,
                market_bid=m_bid,
                market_ask=m_ask,
                seconds_remaining=sec_rem,
                interval_sec=iv,
                belief_vol_logit_per_sqrt_min=max(0.25, min(1.20, sigma_1m * 2.4)),
                tick_size=float(ws_b.get("tick_size") or 0.01),
                spot_pulse_bps=float(ws_s.get("pulse_250ms_bps") or 0.0),
                ofi_imbalance=float(ws_s.get("ofi_imbalance") or 0.0),
            )
            if q.bid_active and q.ask_active:
                active_two_sided += 1
            quotes.append({
                "market_id": str(r.get("market_id") or ""),
                "symbol": sym.replace("USDT", ""),
                "interval_min": max(1, int(iv) // 60),
                "seconds_to_expiry": int(sec_rem),
                "market_bid": round(m_bid, 4),
                "market_ask": round(m_ask, 4),
                **q.to_dict(),
            })

        arbs = detect_cross_duration_arbitrage(rows)
        return {
            "ok": True,
            "summary": f"自动报价 {len(quotes)} 场（双边活跃 {active_two_sided}）· 价差观察 {len(arbs)} 组（仅供研究）",
            "payload": {
                "quotes": quotes,
                "cross_duration_arbs": arbs,
                "updated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            },
        }

    def _job_prism_make_causal_backtest(self) -> dict[str, Any]:
        from quant_system.paths import PREDICTION_L2_SNAPSHOTS_DIR
        from quant_system.prediction.logit_market_maker import run_causal_maker_backtest

        snap_dir = (
            self.pred_scan_path.parent / "l2_snapshots"
            if self.runtime_config_path is not None
            else PREDICTION_L2_SNAPSHOTS_DIR
        )
        if not snap_dir.is_dir():
            return {"ok": True, "skipped": True, "summary": "暂无本地 L2 快照目录，跳过因果做市审计"}
        latest_files = sorted(snap_dir.glob("l2_ticks_*.jsonl.gz"), key=lambda p: p.name, reverse=True)
        if not latest_files:
            return {"ok": True, "skipped": True, "summary": "暂无本地 L2 快照文件，跳过因果做市审计"}
        try:
            st = latest_files[0].stat()
            cur_sig: tuple[str, int, int] = (latest_files[0].name, int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            return {"ok": True, "skipped": True, "summary": "L2 快照文件不可读，跳过因果做市审计"}
        if (not self._is_manual_trigger()) and self._causal_bt_last_sig == cur_sig:
            return {
                "ok": True,
                "skipped": True,
                "summary": f"L2 快照 {cur_sig[0]} 未变化，跳过重复因果做市审计",
                "payload": {"skipped": True, "reason": "snapshot_unchanged", "source_file": cur_sig[0]},
            }

        frames_by_market: dict[str, list[dict[str, Any]]] | None = None
        try:
            frames_by_market, src_name, sig, raw_frames = _load_bounded_l2_frames(snap_dir)
            if not frames_by_market and not raw_frames and not getattr(frames_by_market, "limits", None):
                return {"ok": True, "skipped": True, "summary": f"L2 快照 {src_name or '-'} 无有效帧，跳过审计"}
            res = run_causal_maker_backtest(
                frames_by_market=frames_by_market,
                order_size_shares=10.0,
                max_inventory_shares=30.0,
            )
            if sig is not None:
                self._causal_bt_last_sig = sig
            res["bounded_window"] = True
            res["source_file"] = src_name
            res["sampled_raw_frames"] = raw_frames
            return {
                "ok": True,
                "summary": ("截取部分样本，" if res.get("truncated") else "") + (
                    f"盘口回放 ({src_name}) {res['markets_tested']} 场 ({raw_frames} 帧) · "
                    f"模拟盯市 ${res['pure_spread_pnl_usd']:+.2f}，无正式结算"
                    if res["zero_lookahead_verified"] else "快照时序、来源或深度证据不足，仅供诊断"
                ),
                "payload": res,
            }
        finally:
            if isinstance(frames_by_market, dict):
                frames_by_market.clear()
            frames_by_market = None
            gc.collect()

    # ---------- 调度核心与生命周期 ----------

    def _check_control_locked(self, guard: _ControlGuard | None, domain: str, *, resume=False, run=False) -> str | None:
        if guard is None:
            return
        running = self._thread is not None and self._thread.is_alive() and not self._stop_evt.is_set()
        venue = guard(domain, running)
        if ((resume or run) and self._global_paused) or (run and self._domain_paused.get(domain, False)):
            raise RuntimeConfigConflict("AUTOPILOT_PAUSED")
        return venue

    def _check_running_command(self, loaded_venue: str | None = None) -> None:
        """自动与手动任务都复核撤销状态，手动指令另核对原账户条件。"""
        control = getattr(self._manual_ctx, "control", None)
        if control is not None:
            job, guard = control
            with self._lock:
                venue = self._check_control_locked(guard, job.domain, run=True)
                if (job.cancelled or not job.enabled or self._stop_evt.is_set() or self._global_paused
                        or not self._prefs_unchanged()
                        or self._domain_paused.get(job.domain, False)
                        or (guard is not None and loaded_venue and loaded_venue != venue)):
                    raise RuntimeConfigConflict()

    def _cancel_pending_locked(self, domain: str | None = None) -> None:
        # 恢复只允许新一轮作业，不复活暂停前已排队或尚未写账的指令。
        for job in self._jobs.values():
            if domain is None or job.domain == domain:
                job.cancelled = True

    def pause_job(self, job_id: str, *, guard: _ControlGuard | None = None) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return {"ok": False, "error": f"未知作业: {job_id}"}
            self._check_control_locked(guard, job.domain)
            job.enabled = False
            job.cancelled = True
            msg = f"作业「{job.label_cn}」状态已更改为：已暂停"
            self._recent_events.appendleft({
                "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "job_id": job_id,
                "level": "warn",
                "message": msg,
            })
            if self._save_prefs() is False:
                return {"ok": False, "error": "调度偏好未保存，已在本进程暂停，请检查文件后重新加载"}
        return {"ok": True, "job_id": job_id, "enabled": False, "title": "调度设置已更改", "summary": msg}

    def resume_job(self, job_id: str, *, guard: _ControlGuard | None = None) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return {"ok": False, "error": f"未知作业: {job_id}"}
            self._check_control_locked(guard, job.domain, resume=True)
            job.enabled = True
            job.next_run_mono = time.monotonic() + 1.0
            msg = f"作业「{job.label_cn}」状态已更改为：全自动运行中"
            self._recent_events.appendleft({
                "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "job_id": job_id,
                "level": "ok",
                "message": msg,
            })
            if self._save_prefs() is False:
                job.enabled = False
                return {"ok": False, "error": "调度偏好未保存，已在本进程暂停，请检查文件后重新加载"}
        return {"ok": True, "job_id": job_id, "enabled": True, "title": "调度设置已更改", "summary": msg}

    def pause_domain(self, domain: str, *, guard: _ControlGuard | None = None) -> dict[str, Any]:
        dom = str(domain or "").strip().lower()
        if dom not in _VALID_DOMAINS:
            return {"ok": False, "error": f"未知分区: {domain}"}
        with self._lock:
            self._check_control_locked(guard, dom)
            self._domain_paused[dom] = True
            self._cancel_pending_locked(dom)
            lbl = _DOMAIN_LABELS_CN.get(dom, dom)
            msg = f"「{lbl}自动化调度」已更改为：已暂停"
            self._recent_events.appendleft({
                "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "job_id": f"DOMAIN:{dom}",
                "domain": dom,
                "level": "warn",
                "message": msg,
            })
            if self._save_prefs() is False:
                return {"ok": False, "error": "调度偏好未保存，已在本进程暂停，请检查文件后重新加载"}
        return {"ok": True, "domain": dom, "domain_paused": True, "title": "调度设置已更改", "summary": msg}

    def resume_domain(self, domain: str, *, guard: _ControlGuard | None = None) -> dict[str, Any]:
        dom = str(domain or "").strip().lower()
        if dom not in _VALID_DOMAINS:
            return {"ok": False, "error": f"未知分区: {domain}"}
        with self._lock:
            self._check_control_locked(guard, dom, resume=True)
            self._domain_paused[dom] = False
            now_m = time.monotonic()
            for j in self._jobs.values():
                if j.domain == dom and j.enabled and not j.running:
                    j.next_run_mono = min(j.next_run_mono, now_m + 3.0)
            lbl = _DOMAIN_LABELS_CN.get(dom, dom)
            msg = f"「{lbl}自动化调度」已更改为：全自动运行中"
            self._recent_events.appendleft({
                "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "job_id": f"DOMAIN:{dom}",
                "domain": dom,
                "level": "ok",
                "message": msg,
            })
            if self._save_prefs() is False:
                self._domain_paused[dom] = True
                return {"ok": False, "error": "调度偏好未保存，已在本进程暂停，请检查文件后重新加载"}
        return {"ok": True, "domain": dom, "domain_paused": False, "title": "调度设置已更改", "summary": msg}

    def pause_all(self) -> dict[str, Any]:
        with self._lock:
            self._global_paused = True
            self._cancel_pending_locked()
            msg = "「全自动调度总开关」已更改为：全部暂停"
            self._recent_events.appendleft({
                "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "job_id": "ALL",
                "level": "warn",
                "message": msg,
            })
            if self._save_prefs() is False:
                return {"ok": False, "error": "调度偏好未保存，已在本进程暂停，请检查文件后重新加载"}
        return {"ok": True, "global_paused": True, "title": "调度设置已更改", "summary": msg}

    def resume_all(self, *, guard: _ControlGuard | None = None) -> dict[str, Any]:
        with self._lock:
            self._check_control_locked(guard, "")
            self._global_paused = False
            now_m = time.monotonic()
            for j in self._jobs.values():
                if j.enabled and not j.running:
                    j.next_run_mono = min(j.next_run_mono, now_m + 3.0)
            msg = "「全自动调度总开关」已更改为：全部恢复运行"
            self._recent_events.appendleft({
                "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "job_id": "ALL",
                "level": "ok",
                "message": msg,
            })
            if self._save_prefs() is False:
                return {"ok": False, "error": "调度偏好未保存，已在本进程暂停，请检查文件后重新加载"}
        return {"ok": True, "global_paused": False, "title": "调度设置已更改", "summary": msg}

    def set_mind_auto_llm(self, enabled: bool) -> dict[str, Any]:
        if type(enabled) is not bool:
            return {"ok": False, "error": "模型开关必须传入布尔值"}
        with self._lock:
            self._mind_auto_llm = enabled
            if self._mind_auto_llm:
                # 用户主动重新开启时，立即解除退避冷却并清零失败计数
                self._llm_consecutive_failures = 0
                self._llm_circuit_open_until_mono = 0.0
            msg = f"「允许后台自动调大模型」设置已更改为：{'已开启' if self._mind_auto_llm else '已关闭（使用 $0 本地引擎）'}"
            self._recent_events.appendleft({
                "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "job_id": "autopilot_llm",
                "level": "info",
                "message": msg,
            })
            if self._save_prefs() is False:
                self._mind_auto_llm = False
                return {"ok": False, "error": "调度偏好未保存，已在本进程暂停，请检查文件后重新加载"}
        return {"ok": True, "mind_auto_llm": self._mind_auto_llm, "title": "设置已更改", "summary": msg}

    def set_mind_debate_llm(self, enabled: bool) -> dict[str, Any]:
        if type(enabled) is not bool:
            return {"ok": False, "error": "模型开关必须传入布尔值"}
        with self._lock:
            self._mind_debate_use_llm = enabled
            if self._mind_debate_use_llm:
                self._llm_consecutive_failures = 0
                self._llm_circuit_open_until_mono = 0.0
            msg = f"「5-Agent 研投使用云端/Ollama 大模型」设置已更改为：{'已开启' if self._mind_debate_use_llm else '已关闭（使用 $0 本地引擎）'}"
            self._recent_events.appendleft({
                "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "job_id": "autopilot_llm",
                "level": "info",
                "message": msg,
            })
            if self._save_prefs() is False:
                self._mind_debate_use_llm = False
                return {"ok": False, "error": "调度偏好未保存，已在本进程暂停，请检查文件后重新加载"}
        return {"ok": True, "mind_debate_use_llm": self._mind_debate_use_llm, "title": "设置已更改", "summary": msg}

    def run_domain_now(self, domain: str, *, guard: _ControlGuard | None = None) -> dict[str, Any]:
        """异步触发指定分区内全部已启用作业（不阻塞 HTTP，交由后台 Worker 池并发执行）。"""
        dom = str(domain or "").strip().lower()
        if dom not in _VALID_DOMAINS:
            return {"ok": False, "error": f"未知分区: {domain}"}
        now_m = time.monotonic()
        queued: list[_AutopilotJob] = []
        with self._lock:
            self._check_control_locked(guard, dom, run=True)
            pool = self._pool
            is_running = bool(self._thread is not None and self._thread.is_alive() and not self._stop_evt.is_set())
            for job in self._jobs.values():
                if job.domain == dom and job.enabled and not job.running:
                    job.command_guard = guard
                    job.cancelled = False
                    job.next_run_mono = now_m
                    if not is_running:
                        job.running = True
                    queued.append(job)
            lbl = _DOMAIN_LABELS_CN.get(dom, dom)
            msg = f"「{lbl}」已触发全区点火（并发调度 {len(queued)} 项引擎）"
            self._recent_events.appendleft({
                "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "job_id": f"DOMAIN:{dom}",
                "domain": dom,
                "level": "info",
                "message": msg,
            })
        if queued and (not is_running):
            def _bg_fire(jobs_batch: list[_AutopilotJob]) -> None:
                for jb in jobs_batch:
                    self._manual_ctx.manual = True
                    try:
                        self._execute_job(jb)
                    except RuntimeConfigConflict:
                        continue
                    finally:
                        self._manual_ctx.manual = False
            threading.Thread(target=_bg_fire, args=(queued,), daemon=True, name=f"pq-fire-{dom}").start()
        elif queued and pool is not None:
            # 唤醒调度主循环，最多等待 <1.5s 立即被 3 Workers 拉起
            pass
        return {
            "ok": True,
            "domain": dom,
            "queued_count": len(queued),
            "title": "全区调度已点火",
            "summary": msg,
        }

    def run_job_now(self, job_id: str, *, guard: _ControlGuard | None = None) -> dict[str, Any]:
        """手动调度在占用作业前复核账户、分区和暂停状态。"""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return {"ok": False, "error": f"未知作业: {job_id}"}
            if job.running:
                return {"ok": False, "error": f"作业 {job_id} 正在运行中"}
            self._check_control_locked(guard, job.domain, run=True)
            if guard is not None and not job.enabled:
                raise RuntimeConfigConflict("AUTOPILOT_PAUSED")
            job.command_guard = guard
            job.cancelled = False
            job.running = True
        self._manual_ctx.manual = True
        try:
            return self._execute_job(job)
        finally:
            self._manual_ctx.manual = False

    def _trim_llm_caches_locked(self) -> None:
        while len(self._llm_market_cache) > _MAX_LLM_CACHE_ENTRIES:
            self._llm_market_cache.popitem(last=False)
        while len(self._llm_tradfi_cache) > _MAX_LLM_CACHE_ENTRIES:
            self._llm_tradfi_cache.popitem(last=False)

    def _execute_job(self, job: _AutopilotJob) -> dict[str, Any]:
        with self._lock:
            guard, job.command_guard = job.command_guard, None
        self._manual_ctx.control = (job, guard)
        t0 = time.monotonic()
        ts_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        is_heavy = job.job_id in _HEAVY_MEMORY_JOBS
        is_opra = job.job_id == "tradfi_opra_options_sync"
        res: dict[str, Any] | None = None
        cached_payload: dict[str, Any] | None = None
        try:
            if is_heavy:
                rss_mb = _get_process_rss_mb()
                if rss_mb is not None and rss_mb >= self._heavy_job_max_rss_mb:
                    gc.collect()
                    rss_mb = _get_process_rss_mb()
                    if rss_mb is not None and rss_mb >= self._heavy_job_max_rss_mb:
                        retry_delay = max(min(job.interval_sec, _HEAVY_MEMORY_RETRY_DELAY_SEC), 5.0)
                        summary_txt = sanitize_text(
                            f"内存水位过高 ({rss_mb:.0f}MB >= {self._heavy_job_max_rss_mb:.0f}MB)，已跳过/延后并触发 gc.collect()"
                        )[:160]
                        with self._lock:
                            job.running = False
                            job.skip_count += 1
                            job.last_run_utc = ts_iso
                            job.last_duration_ms = 0
                            job.last_summary = summary_txt
                            job.last_error = ""
                            job.next_run_mono = time.monotonic() + retry_delay
                            self._memory_skip_count += 1
                            self._last_gc_utc = ts_iso
                            self._recent_events.appendleft({
                                "ts_utc": ts_iso,
                                "job_id": job.job_id,
                                "domain": job.domain,
                                "duration_ms": 0,
                                "level": "warn",
                                "message": f"{job.label_cn}：{summary_txt}",
                            })
                        return {
                            "ok": True,
                            "skipped": True,
                            "reason": "memory_watermark",
                            "rss_mb": round(rss_mb, 1),
                            "threshold_mb": round(self._heavy_job_max_rss_mb, 1),
                            "summary": summary_txt,
                        }

            self._check_running_command()
            res = job.fn() or {}
            dur_ms = int((time.monotonic() - t0) * 1000)
            skipped = bool(res.get("skipped")) if isinstance(res, dict) else False
            biz_failed = isinstance(res, dict) and (res.get("ok") is False) and (not skipped)
            raw_payload = res.get("payload") if isinstance(res, dict) else None
            if isinstance(raw_payload, dict):
                cached_payload = _trim_heavy_payload(raw_payload) if is_heavy else raw_payload
                # 采集器的 skipped 也表示无可用原件。全批请求失败必须更新本轮错误及缓存。
                if is_opra and skipped and raw_payload.get("failed_count"):
                    biz_failed = True
            if biz_failed:
                err_src = res.get("error") or res.get("summary") or "作业返回 ok=False"
                err_msg = sanitize_text(str(err_src))[:160]
                summary_txt = sanitize_text(str(res.get("summary") or err_msg))[:160]
                with self._lock:
                    job.running = False
                    job.run_count += 1
                    job.fail_streak += 1
                    job.last_run_utc = ts_iso
                    job.last_duration_ms = dur_ms
                    job.last_summary = summary_txt
                    job.last_error = err_msg
                    if cached_payload is not None:
                        job.last_payload = cached_payload
                    elif is_heavy:
                        job.last_payload = None
                    self._trim_llm_caches_locked()
                    backoff = min(job.interval_sec * 3.0, job.interval_sec * (1.5 ** min(job.fail_streak, 3)))
                    job.next_run_mono = time.monotonic() + backoff
                    self._recent_events.appendleft({
                        "ts_utc": ts_iso,
                        "job_id": job.job_id,
                        "domain": job.domain,
                        "duration_ms": dur_ms,
                        "level": "err",
                        "message": f"{job.label_cn} 失败：{err_msg}",
                    })
                return {"ok": False, "skipped": False, "error": err_msg, "summary": summary_txt}
            with self._lock:
                job.running = False
                job.last_run_utc = ts_iso
                job.last_duration_ms = dur_ms
                job.last_summary = sanitize_text(str(res.get("summary") or "完成"))[:160]
                job.last_error = ""
                if skipped:
                    job.skip_count += 1
                    if is_opra:
                        job.last_payload = cached_payload
                    job.next_run_mono = time.monotonic() + job.interval_sec
                else:
                    job.run_count += 1
                    job.ok_count += 1
                    job.fail_streak = 0
                    if cached_payload is not None:
                        job.last_payload = cached_payload
                    elif is_heavy:
                        job.last_payload = None
                    self._trim_llm_caches_locked()
                    job.next_run_mono = time.monotonic() + job.interval_sec
                    self._recent_events.appendleft({
                        "ts_utc": ts_iso,
                        "job_id": job.job_id,
                        "domain": job.domain,
                        "duration_ms": dur_ms,
                        "level": "ok",
                        "message": f"{job.label_cn}：{job.last_summary}",
                    })
                summary_out = job.last_summary
            return {"ok": res.get("ok") is not False, "skipped": skipped, "summary": summary_out}
        except Exception as err:  # noqa: BLE001
            if isinstance(err, RuntimeConfigConflict):
                with self._lock:
                    job.running = False
                    job.skip_count += 1
                    job.next_run_mono = time.monotonic() + job.interval_sec
                if guard is not None and self._is_manual_trigger():
                    raise
                return {"ok": False, "skipped": True, "summary": "调度条件已变化，取消排队指令"}
            dur_ms = int((time.monotonic() - t0) * 1000)
            err_msg = sanitize_text(f"{type(err).__name__}: {err}")[:160]
            with self._lock:
                job.running = False
                job.run_count += 1
                job.fail_streak += 1
                job.last_run_utc = ts_iso
                job.last_duration_ms = dur_ms
                job.last_error = err_msg
                if is_opra:
                    job.last_payload = None
                    job.last_summary = err_msg
                # 失败指数退避（最多退避至 3× 周期，绝不打爆 CPU 或代理）
                backoff = min(job.interval_sec * 3.0, job.interval_sec * (1.5 ** min(job.fail_streak, 3)))
                job.next_run_mono = time.monotonic() + backoff
                self._recent_events.appendleft({
                    "ts_utc": ts_iso,
                    "job_id": job.job_id,
                    "domain": job.domain,
                    "duration_ms": dur_ms,
                    "level": "err",
                    "message": f"{job.label_cn} 异常：{err_msg}",
                })
            return {"ok": False, "error": err_msg}
        finally:
            self._manual_ctx.control = None
            if is_opra:
                delay = _opra_delay(self._current_utc_now(), job.interval_sec)
                with self._lock:
                    job.next_run_mono = min(job.next_run_mono, time.monotonic() + delay)
            if is_heavy:
                res = None
                cached_payload = None
                gc.collect()
                with self._lock:
                    self._last_gc_utc = ts_iso

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_evt.clear()
            self._started_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self._pool = ThreadPoolExecutor(max_workers=self._max_workers, thread_name_prefix="pq-autopilot-w")
            self._thread = threading.Thread(
                target=self._loop,
                name="pq-autopilot-master",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop_evt.set()
        with self._lock:
            self._cancel_pending_locked()
            th = self._thread
        if th is not None and th.is_alive():
            th.join(timeout=2.0)
        with self._lock:
            pool = self._pool
            self._pool = None
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)

    def _loop(self) -> None:
        while not self._stop_evt.is_set():
            now_m = time.monotonic()
            due: list[_AutopilotJob] = []
            with self._lock:
                pool = self._pool
                if not self._global_paused and pool is not None:
                    for job in self._jobs.values():
                        if (
                            job.enabled
                            and (not self._domain_paused.get(job.domain, False))
                            and (not job.running)
                            and now_m >= job.next_run_mono
                        ):
                            if job.command_guard is None:
                                job.cancelled = False
                            job.running = True
                            due.append(job)
            for idx, job in enumerate(due):
                with self._lock:
                    cur_pool = self._pool
                if self._stop_evt.is_set() or cur_pool is None:
                    with self._lock:
                        for rem in due[idx:]:
                            rem.running = False
                    break
                try:
                    task = cur_pool.submit(self._execute_job, job)
                    if isinstance(task, Future):
                        def release_cancelled(done, queued=job):
                            if done.cancelled():
                                with self._lock:
                                    queued.running = False
                                    queued.command_guard = None
                                    queued.skip_count += 1
                        task.add_done_callback(release_cancelled)
                except RuntimeError:
                    with self._lock:
                        for rem in due[idx:]:
                            rem.running = False
                    break
            self._stop_evt.wait(timeout=1.5)

    def get_cached_payload(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or not isinstance(job.last_payload, dict):
                return None
            return dict(job.last_payload)

    def get_status(self, domain: str | None = None) -> dict[str, Any]:
        now_m = time.monotonic()
        filter_dom = str(domain or "").strip().lower()
        if filter_dom not in _VALID_DOMAINS:
            filter_dom = ""
        with self._lock:
            running_flag = bool(self._thread is not None and self._thread.is_alive() and not self._stop_evt.is_set())
            jobs_list: list[dict[str, Any]] = []
            active_enabled = 0
            total_runs = 0
            domains_summary: dict[str, dict[str, Any]] = {
                d: {
                    "domain": d,
                    "label_cn": _DOMAIN_LABELS_CN[d],
                    "label_en": _DOMAIN_LABELS_EN[d],
                    "paused": bool(self._global_paused or self._domain_paused.get(d, False)),
                    "domain_paused": bool(self._domain_paused.get(d, False)),
                    "job_count": 0,
                    "enabled_count": 0,
                    "total_runs": 0,
                }
                for d in _VALID_DOMAINS
            }
            for j in self._jobs.values():
                if j.domain in domains_summary:
                    ds = domains_summary[j.domain]
                    ds["job_count"] += 1
                    if j.enabled:
                        ds["enabled_count"] += 1
                    ds["total_runs"] += j.run_count
                if filter_dom and j.domain != filter_dom:
                    continue
                if j.enabled:
                    active_enabled += 1
                total_runs += j.run_count
                dom_paused_j = bool(self._global_paused or self._domain_paused.get(j.domain, False))
                next_in = (
                    max(0, int(round(j.next_run_mono - now_m)))
                    if (running_flag and j.enabled and not dom_paused_j)
                    else 0
                )
                jobs_list.append({
                    "id": j.job_id,
                    "domain": j.domain,
                    "group": j.group,
                    "label_cn": j.label_cn,
                    "label_en": j.label_en,
                    "interval_sec": int(j.interval_sec),
                    "enabled": j.enabled,
                    "running": j.running,
                    "run_count": j.run_count,
                    "ok_count": j.ok_count,
                    "last_run_utc": j.last_run_utc,
                    "next_in_sec": next_in,
                    "last_duration_ms": j.last_duration_ms,
                    "last_summary": j.last_summary,
                    "last_error": j.last_error,
                })
            if filter_dom:
                recent_ev = [
                    ev for ev in self._recent_events
                    if ev.get("domain") == filter_dom
                    or (not ev.get("domain") and ev.get("job_id") in {"ALL"})
                ][:20]
            else:
                recent_ev = list(self._recent_events)[:20]
            dp_map = dict(self._domain_paused)
        return {
            "ok": True,
            "running": running_flag,
            "domain": filter_dom or "all",
            "global_paused": self._global_paused,
            "domain_paused": bool(dp_map.get(filter_dom, False)) if filter_dom else self._global_paused,
            "domain_paused_map": dp_map,
            "domains": domains_summary,
            "mind_auto_llm": self._mind_auto_llm,
            "mind_debate_use_llm": self._mind_debate_use_llm,
            "llm_circuit_open": bool(time.monotonic() < self._llm_circuit_open_until_mono),
            "llm_cooldown_remaining_sec": max(0, int(round(self._llm_circuit_open_until_mono - time.monotonic()))),
            "started_utc": self._started_utc,
            "job_count": len(jobs_list),
            "enabled_count": active_enabled,
            "total_runs": total_runs,
            "max_workers": self._max_workers,
            "rss_mb": round(cur_rss, 1) if (cur_rss := _get_process_rss_mb()) is not None else None,
            "heavy_job_max_rss_mb": round(self._heavy_job_max_rss_mb, 1),
            "memory_skip_count": self._memory_skip_count,
            "last_gc_utc": self._last_gc_utc,
            "jobs": jobs_list,
            "recent_events": recent_ev,
        }


_ORCH_LOCK = threading.Lock()
_ORCH_INSTANCES: dict[str, AutopilotOrchestrator] = {}


def peek_existing_orchestrator(
    runtime_config_path: Path | str | None = None,
) -> AutopilotOrchestrator | None:
    """只读探测已创建的 AutopilotOrchestrator 实例（绝不懒创建新实例）。"""
    key = str(Path(runtime_config_path or DEFAULT_RUNTIME_CONFIG_PATH).resolve())
    with _ORCH_LOCK:
        return _ORCH_INSTANCES.get(key)


def research_timer_guard(runtime_config_path: Path | None, prefs_dir: Path) -> Callable[[], None]:
    """内部科研轮询与中央作业共用暂停状态，不创建额外的调度实例。"""
    job_id = "research_os_central_cycle"
    prefs = prefs_dir / "autopilot_prefs.json"

    def current() -> bytes | None:
        active = peek_existing_orchestrator(runtime_config_path)
        if active is not None and active.prefs_path.resolve() == prefs.resolve():
            with active._lock:
                job = active._jobs.get(job_id)
                if (active._global_paused or active._stop_evt.is_set() or job_id in active._paused_ids
                        or (job is not None and not job.enabled) or not active._prefs_unchanged()):
                    raise RuntimeConfigConflict("AUTOPILOT_PAUSED")
                raw = active._prefs_version
        else:
            try:
                raw = prefs.read_bytes()
            except FileNotFoundError:
                return None
            except OSError:
                raise RuntimeConfigConflict("AUTOPILOT_PAUSED") from None
        if raw is not None:
            try:
                data = parse_strict_json(raw)
            except (ValueError, RecursionError):
                raise RuntimeConfigConflict("AUTOPILOT_PAUSED") from None
            if (not isinstance(data, dict) or data.get("global_paused") is not False
                    or not isinstance(data.get("paused_jobs"), list)
                    or any(not isinstance(v, str) for v in data["paused_jobs"]) or job_id in data["paused_jobs"]):
                raise RuntimeConfigConflict("AUTOPILOT_PAUSED")
        return raw

    version = current()

    def check() -> None:
        # 暂停后又恢复只允许新一轮，旧轮次不能沿用之前的授权。
        if current() != version:
            raise RuntimeConfigConflict("AUTOPILOT_PAUSED")

    return check


def get_autopilot_orchestrator(
    *,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    kill_switch_path: Path | None = None,
    risk_radar_path: Path | None = None,
    options_snapshots_dir: Path | None = None,
    paper_ledger_path: Path | None = None,
    h19_watchlist_path: Path | None = None,
    auto_start: bool = False,
) -> AutopilotOrchestrator:
    key = str(Path(runtime_config_path or DEFAULT_RUNTIME_CONFIG_PATH).resolve())
    with _ORCH_LOCK:
        inst = _ORCH_INSTANCES.get(key)
        if inst is None:
            inst = AutopilotOrchestrator(
                runtime_config_path=runtime_config_path,
                secrets_path=secrets_path,
                kill_switch_path=kill_switch_path,
                risk_radar_path=risk_radar_path,
                options_snapshots_dir=options_snapshots_dir,
                paper_ledger_path=paper_ledger_path,
                h19_watchlist_path=h19_watchlist_path,
            )
            _ORCH_INSTANCES[key] = inst
        elif kill_switch_path is not None:
            if inst.kill_switch_path is not None and Path(inst.kill_switch_path).resolve() != Path(kill_switch_path).resolve():
                raise RuntimeConfigConflict()
            inst.kill_switch_path = kill_switch_path
    if auto_start:
        inst.start()
    return inst
