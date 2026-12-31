"""TradingRunner 辅助设施：单实例文件锁、行情测试替身、看板格式化与双域伴生线程工具。"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import sys
import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from quant_system.broker.base import Quote
from quant_system.broker.paper_broker import PaperBroker
from quant_system.calendar import ET
from quant_system.config import (
    DEFAULT_STRATEGY_MODE,
    PAPER_DEFAULT_CAPITAL_USD,
    Settings,
    settings_for_strategy,
)
from quant_system.data.bars import Bar
from quant_system.engine.journal import Journal
from quant_system.engine.paper_validation import paper_scope
from quant_system.io_utils import FileLock, atomic_write_json
from quant_system.llm.risk_filter import LLMRiskFilter
from quant_system.options.live_vol_signal import LiveVolMonitor
from quant_system.paths import (
    ALPHA_STATE_PATH,
    KILL_SWITCH_PATH,
    LIVE_DIR,
    LOGS_DIR,
    PAPER_LEDGER_PATH,
    PAPER_LOCK_PATH,
    STATUS_PATH,
    STATUS_PATH as _DEFAULT_STATUS_PATH,
    SWING_STATE_PATH,
)

logger = logging.getLogger(__name__)


def _rm(name: str, default: Any) -> Any:
    """Resolve attributes dynamically from runner module so test monkeypatches apply."""
    mod = sys.modules.get("quant_system.engine.runner")
    return getattr(mod, name, default) if mod is not None else default


def _atomic_write_json(path: Path, payload: dict) -> None:
    try:
        atomic_write_json(path, payload)
    except OSError:
        pass


class FakeMarketFeed:
    """离线演练用假行情生成器（仅用于 --fake-data 端到端测试）。"""

    def __init__(self, symbols: tuple[str, ...]) -> None:
        self._symbols = symbols

    def quotes(self, symbols) -> dict[str, Quote]:
        now = datetime.now(timezone.utc)
        out: dict[str, Quote] = {}
        for i, sym in enumerate(symbols):
            base = 100.0 + i * 25.0
            out[sym] = Quote(
                symbol=sym,
                bid=round(base - 0.01, 2),
                ask=round(base + 0.01, 2),
                last=base,
                timestamp=now,
            )
        return out

    def minute_bars(self, symbol: str, start: datetime, end: datetime) -> list[Bar]:
        idx = self._symbols.index(symbol) if symbol in self._symbols else 0
        base = 100.0 + idx * 25.0
        cur = end.replace(second=0, microsecond=0) - timedelta(minutes=30)
        bars: list[Bar] = []
        for step in range(30):
            ts = cur + timedelta(minutes=step)
            price = round(base + math.sin(step * 0.25) * 0.4 + step * 0.03, 2)
            bars.append(
                Bar(
                    symbol=symbol,
                    timestamp=ts,
                    open=price - 0.05,
                    high=price + 0.12,
                    low=price - 0.10,
                    close=price,
                    volume=1500.0 + step * 20,
                )
            )
        return bars

    def daily_bars(self, symbol: str, start: datetime, end: datetime) -> list[Bar]:
        """300 根确定性日线（止于昨天，美东）；风险 ETF 漂移高于 SHY，供离线演练。"""
        idx = self._symbols.index(symbol) if symbol in self._symbols else 0
        drift = 0.00005 if symbol == "SHY" else 0.0002 + 0.00003 * idx
        last_day = end.astimezone(ET).date() - timedelta(days=1)
        px = 100.0
        bars: list[Bar] = []
        for step in range(300):
            day = last_day - timedelta(days=299 - step)
            px *= 1.0 + drift
            ts = datetime(day.year, day.month, day.day, 5, tzinfo=timezone.utc)
            bars.append(Bar(symbol=symbol, timestamp=ts, open=px, high=px, low=px, close=px, volume=1000.0))
        return bars




def format_startup_banner(
    *,
    mode: str,
    venue: str,
    market_track: str,
    strategy_mode: str,
    capital_usd: float,
    loop_seconds: int,
    llm_enabled: bool,
    llm_provider: str,
    llm_model: str,
) -> str:
    """生成 PrismQuant v0.42.0 引擎启动摘要，便于终端一目了然核对生效配置。"""
    mode_cn = "实盘" if mode == "live" else "模拟盘"
    track_cn = "7×24 加密现货" if market_track == "crypto_spot" else "美股常规证券"
    llm_desc = f"{llm_provider} / {llm_model}" if llm_enabled else "已关闭 (纯量化规则)"
    return "\n".join([
        "------------------------------------------------------------",
        f"  PrismQuant v0.42.0 · {mode_cn}引擎已就绪",
        f"  渠道轨道 : {venue.upper()} ({track_cn})",
        f"  运行策略 : {strategy_mode} · 扫描周期 {int(loop_seconds)}s",
        f"  AI 网关  : {llm_desc}",
        f"  初始本金 : ${float(capital_usd):,.2f} · 看板 http://127.0.0.1:8770/",
        "------------------------------------------------------------",
    ])


def format_status_line(status: dict) -> str:
    """每个周期一行中文摘要，方便不看代码的人确认系统在正常工作。"""
    mode = "实盘" if status.get("mode") == "live" else "模拟盘"
    phase = str(status.get("session_phase") or "").strip().lower()
    s_mode = str(status.get("us_session_mode") or "").strip().lower()
    phase_labels = {
        "regular": "常规盘",
        "pre_market": "盘前",
        "after_hours": "盘后",
        "overnight": "夜盘",
        "maintenance": "清算维护",
        "crypto_24_7": "7×24",
    }
    if status.get("session_open"):
        p_txt = phase_labels.get(phase, "")
        m_tag = f"/{s_mode}" if (s_mode in {"23h", "extended"} and phase != "crypto_24_7") else ""
        sess = f"交易中({p_txt}{m_tag})" if p_txt else "交易中"
    else:
        sess = "休市(清算维护)" if phase == "maintenance" else "休市"
    kill = "｜⚠紧急停止已开启" if status.get("kill_switch") else ""
    err = f"｜连续异常{status.get('consecutive_errors')}次" if status.get("consecutive_errors") else ""
    paused = "｜已安全暂停" if status.get("safe_paused") else ""
    err_detail = f"（{str(status.get('last_error') or '')[:80]}）" if (status.get("consecutive_errors") and status.get("last_error")) else ""
    return (
        f"[{status.get('updated_et', '')}] {mode}/{status.get('strategy_mode', '')} {sess}"
        f"｜权益 ${float(status.get('equity', 0.0)):.2f}｜现金 ${float(status.get('cash', 0.0)):.2f}"
        f"｜持仓 {len(status.get('positions') or {})} 只｜挂单 {len(status.get('open_orders') or [])} 笔"
        f"{kill}{err}{paused}{err_detail}"
    )


def resolve_runner_lock_path(mode: str, venue: str, *, is_crypto_track: bool = False) -> Path:
    """统一计算实盘与模拟盘单实例文件锁路径（与 run_crypto_paper_daemon 共享同一加密模拟锁）。"""
    clean_venue = str(venue or "schwab").strip().lower()
    if str(mode or "").strip().lower() == "live":
        return Path(_rm("LIVE_DIR", LIVE_DIR)) / f"live_{clean_venue}.lock"
    if is_crypto_track:
        from quant_system.prism_core.alpha_x.crypto_runner import crypto_paper_lock_path

        return crypto_paper_lock_path(clean_venue, base_lock_path=_rm("PAPER_LOCK_PATH", PAPER_LOCK_PATH))
    return Path(_rm("PAPER_LOCK_PATH", PAPER_LOCK_PATH))


def _acquire_single_instance_lock(lock_path: Path):
    """基于跨平台 FileLock 获取进程级独占文件锁，防止双开模拟盘或实盘进程互相污染账本或重复发单。"""
    stack = contextlib.ExitStack()
    try:
        stack.enter_context(FileLock(lock_path, timeout_s=0.1, poll_s=0.01))
    except (TimeoutError, OSError):
        stack.close()
        return None
    return stack


def _release_single_instance_lock(fh) -> None:
    if fh is None:
        return
    if isinstance(fh, contextlib.ExitStack):
        fh.close()
        return
    try:
        fh.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        try:
            fh.close()
        except OSError:
            pass


def should_hot_reload_paper(
    *,
    mode: str,
    fake_data: bool,
    once: bool,
    pinned_venue: str | None,
    pinned_strategy: str | None,
    custom_settings: Settings | None,
    current_venue: str,
    current_strategy: str,
    latest_venue: str,
    latest_strategy: str,
    current_crypto_exec_mode: str = "",
    latest_crypto_exec_mode: str = "",
    current_llm_sig: tuple[object, ...] = (),
    latest_llm_sig: tuple[object, ...] = (),
    current_session_sig: tuple[object, ...] = (),
    latest_session_sig: tuple[object, ...] = (),
) -> bool:
    """判断模拟盘是否应在检测到网页配置变更后自动无感热切渠道/策略/AI模型/美股时段（实盘永久禁止）。"""
    if mode != "paper" or fake_data or once or custom_settings is not None:
        return False
    if not pinned_venue and latest_venue and latest_venue != current_venue:
        return True
    if not pinned_strategy and latest_strategy and latest_strategy != current_strategy:
        return True
    if (
        not pinned_strategy
        and current_crypto_exec_mode
        and latest_crypto_exec_mode
        and current_crypto_exec_mode != latest_crypto_exec_mode
    ):
        return True
    if current_llm_sig and latest_llm_sig and current_llm_sig != latest_llm_sig:
        return True
    if current_session_sig and latest_session_sig and current_session_sig != latest_session_sig:
        return True
    return False


def _resolve_sidecar_crypto_venue(rt_cfg: object) -> str:
    """在主守护切换至传统金融时，挑选需要保持 7×24 伴生盯市的加密永续渠道。"""
    from quant_system.io_utils import safe_read_json
    from quant_system.paths import crypto_alpha_state_path
    from quant_system.runtime_config import CRYPTO_VENUE_IDS

    candidates = ("binance", "bybit", "okx", *sorted(v for v in CRYPTO_VENUE_IDS if v not in {"binance", "bybit", "okx"}))
    first_existing = ""
    for vid in candidates:
        sp = crypto_alpha_state_path(vid)
        if sp.is_file():
            if not first_existing:
                first_existing = vid
            raw = safe_read_json(sp, default=None)
            if isinstance(raw, dict) and (raw.get("positions") or {}):
                return vid
    if first_existing:
        return first_existing
    if str(getattr(rt_cfg, "crypto_exec_mode", "") or "").strip().lower() == "usdm_futures":
        return "binance"
    return ""


def _resolve_sidecar_crypto_targets(
    rt_cfg: object,
    *,
    exclude_venue: str = "",
    include_idle_existing: bool = True,
) -> list[tuple[str, str]]:
    """解析需要后台并行守护的加密交易所与执行轨道列表 [(venue_id, exec_mode), ...]。"""
    from quant_system.io_utils import safe_read_json
    from quant_system.paths import crypto_alpha_state_path

    excl = str(exclude_venue or "").strip().lower()
    pref_mode = str(getattr(rt_cfg, "crypto_exec_mode", "usdm_futures") or "usdm_futures").strip().lower()
    if pref_mode not in {"usdm_futures", "spot"}:
        pref_mode = "usdm_futures"

    targets: list[tuple[str, str]] = []
    seen_venues: set[str] = set()
    existing_idle: list[tuple[str, str]] = []

    from quant_system.runtime_config import CRYPTO_VENUE_IDS

    ordered_crypto = ("binance", "bybit", "okx", *sorted(v for v in CRYPTO_VENUE_IDS if v not in {"binance", "bybit", "okx"}))
    for vid in ordered_crypto:
        if vid == excl:
            continue
        try:
            sp = crypto_alpha_state_path(vid)
        except KeyError:
            continue
        spot_lp = Path(_rm("PAPER_LEDGER_PATH", PAPER_LEDGER_PATH)).parents[1] / f"crypto_{vid}" / "paper" / "ledger.json"

        has_perp_pos = False
        has_perp_file = sp.is_file()
        if has_perp_file:
            raw = safe_read_json(sp, default=None)
            if isinstance(raw, dict) and (raw.get("positions") or {}):
                has_perp_pos = True

        has_spot_pos = False
        has_spot_file = spot_lp.is_file()
        if has_spot_file:
            sraw = safe_read_json(spot_lp, default=None)
            if isinstance(sraw, dict) and (sraw.get("positions") or {}):
                has_spot_pos = True

        if has_perp_pos:
            targets.append((vid, "usdm_futures"))
            seen_venues.add(vid)
        elif has_spot_pos:
            targets.append((vid, "spot"))
            seen_venues.add(vid)
        elif include_idle_existing:
            if pref_mode == "spot" and has_spot_file:
                existing_idle.append((vid, "spot"))
            elif has_perp_file:
                existing_idle.append((vid, "usdm_futures"))
            elif has_spot_file:
                existing_idle.append((vid, "spot"))

    if include_idle_existing:
        for vid, mode_s in existing_idle:
            if vid not in seen_venues:
                targets.append((vid, mode_s))
                seen_venues.add(vid)
        if not targets and not excl:
            targets.append(("binance", pref_mode))

    return targets


def _resolve_sidecar_tradfi_venue(rt_cfg: object) -> str:
    """在主守护位于加密渠道时，选取后台并行守护的美股模拟盘券商（支持全部传统美股券商）。"""
    from quant_system.runtime_config import is_tradfi_venue

    cur_v = str(getattr(rt_cfg, "venue", "") or "").strip().lower()
    if is_tradfi_venue(cur_v):
        return cur_v
    ibkr_host = str(getattr(rt_cfg, "ibkr_host", "") or "").strip()
    if bool(getattr(rt_cfg, "ibkr_enabled", False)) and ibkr_host:
        return "ibkr"
    return "schwab"


def _start_crypto_alpha_x_sidecar(
    *,
    stop_event: threading.Event,
    rt_cfg: object,
    venue_id: str | None = None,
) -> threading.Thread | None:
    """启动加密 Alpha-X 后台伴生守护线程，确保跨渠道切换期间 7×24 杠杆持仓永不裸奔。"""
    from quant_system.runtime_config import is_crypto_venue

    cry_venue = str(venue_id or _resolve_sidecar_crypto_venue(rt_cfg) or "").strip().lower()
    if not is_crypto_venue(cry_venue):
        return None
    c_lock_path = resolve_runner_lock_path("paper", cry_venue, is_crypto_track=True)
    lock_ready = threading.Event()
    lock_ok = {"acquired": False}

    def _worker() -> None:
        c_lock_fh = _acquire_single_instance_lock(c_lock_path)
        lock_ok["acquired"] = c_lock_fh is not None
        lock_ready.set()
        if c_lock_fh is None:
            return
        from quant_system.crypto_derivs.omni_scanner import scan_crypto_omni_matrix
        from quant_system.prism_core.alpha_x.crypto_runner import (
            run_alpha_x_cycle,
            step_ws_fast_positions,
        )
        from quant_system.venues.perps.registry import get_exchange_profile
        from quant_system.prism_core.realtime.ws_stream import get_realtime_feed
        from quant_system.runtime_config import MICRO_CHALLENGE_UNIVERSE, load_runtime_config

        c_root = Path(_rm("PAPER_LEDGER_PATH", PAPER_LEDGER_PATH)).parents[1] / f"crypto_{cry_venue}"
        c_status_path = c_root / "status.json"
        ws_feed = None
        if bool(getattr(rt_cfg, "crypto_ws_fast_mode", True)):
            try:
                ws_feed = get_realtime_feed(cry_venue, MICRO_CHALLENGE_UNIVERSE, auto_start=True)
            except Exception:  # noqa: BLE001
                ws_feed = None

        print(
            f"[双域并行守护] 传统金融运行中，后台伴生线程持续守护 {cry_venue.upper()} Alpha-X 7×24 合约盯市与风控",
            flush=True,
        )
        cycle_idx = 0
        try:
            prof = get_exchange_profile(cry_venue)
            pools_to_keep = ["crypto_major"]
            if bool(getattr(prof, "supports_tradfi_perps", False)):
                pools_to_keep.append("tradfi_perps")
            if cry_venue == "binance":
                pools_to_keep.append("binance_alpha")
        except Exception:  # noqa: BLE001
            pools_to_keep = ["crypto_major"]

        try:
            while not stop_event.is_set():
                try:
                    ax_res = run_alpha_x_cycle(
                        venue_id=cry_venue,
                        allow_live_execution=False,
                    )
                    ax_st = ax_res["state"]
                    ax_att = ax_res["attribution"]
                    ax_strat = str(ax_res.get("strategy_mode") or "prism_alpha_x")
                    now_utc = datetime.now(timezone.utc)
                    _atomic_write_json(
                        c_status_path,
                        {
                            "mode": ax_res.get("execution_mode", "paper"),
                            "strategy_mode": ax_strat,
                            "updated_at": now_utc.isoformat(),
                            "updated_et": now_utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
                            "session_open": True,
                            "kill_switch": bool(ax_res.get("kill_switch")),
                            "safe_paused": False,
                            "consecutive_errors": 0,
                            "last_error": "",
                            "cash": float(ax_st.get("available_balance_usd") or 0.0),
                            "equity": float(ax_st.get("equity_usd") or 0.0),
                            "daily_pnl": float(ax_st.get("realized_pnl_usd") or 0.0)
                            + float(ax_st.get("unrealized_pnl_usd") or 0.0),
                            "positions": ax_st.get("positions") or {},
                            "open_orders": [],
                            "signals": {
                                s["symbol"]: s["action"]
                                for s in (ax_st.get("last_signals") or [])
                                if "symbol" in s
                            },
                            "llm": {
                                "fresh": True,
                                "last_refresh_at": now_utc.isoformat(),
                                "last_error": "",
                                "lights": {},
                                "usage": {},
                            },
                        },
                    )
                    tag_lbl = "纯数学CTA" if ax_strat == "pure_math_cta" else "Alpha-X"
                    print(
                        f"[伴生 {tag_lbl} {cry_venue.upper()}] 净值=${float(ax_st.get('equity_usd') or 0.0):.2f} "
                        f"({float(ax_att.get('total_return_pct') or 0.0):+.2f}%) | "
                        f"实时回撤={float(ax_st.get('current_drawdown_pct') or 0.0):.2f}% | "
                        f"持仓={len(ax_st.get('positions') or {})}",
                        flush=True,
                    )
                except Exception as ax_err:  # noqa: BLE001
                    print(f"[伴生 Alpha-X 异常] {type(ax_err).__name__}: {ax_err}", flush=True)

                # 启动首轮及每 10 个周期（约 5 分钟）轮询只读保鲜扫描池，防止副池陈旧
                if (cycle_idx == 0 or cycle_idx % 10 == 0) and not stop_event.is_set():
                    target_pools = pools_to_keep if cycle_idx == 0 else [pools_to_keep[(cycle_idx // 10) % len(pools_to_keep)]]
                    for pm in target_pools:
                        if stop_event.is_set():
                            break
                        try:
                            scan_crypto_omni_matrix(venue=cry_venue, pool_mode=pm, use_llm=False, limit=12)
                        except Exception:  # noqa: BLE001
                            pass
                cycle_idx += 1

                for _ in range(30):
                    if stop_event.wait(1.0):
                        break
                    if ws_feed is not None:
                        try:
                            fast_res = step_ws_fast_positions(
                                cry_venue,
                                ws_feed,
                                allow_live_execution=False,
                            )
                            if fast_res.get("events"):
                                print(f"[伴生 WS 1s 快通道触发] {fast_res['events']}", flush=True)
                        except Exception:  # noqa: BLE001
                            pass
                # 周期末尾刷新 WS 开关配置（防无感禁用后继续持流）
                try:
                    cur_cfg = load_runtime_config()
                    if not cur_cfg.crypto_ws_fast_mode and ws_feed is not None:
                        ws_feed.stop()
                        ws_feed = None
                except Exception:  # noqa: BLE001
                    pass
        finally:
            # 保留健康 WS 单例供主循环或再次切换复用，严禁暴力 stop() 引发竞态断连；同线程释放 RLock
            _release_single_instance_lock(c_lock_fh)

    t = threading.Thread(target=_worker, name=f"alpha-x-sidecar-{cry_venue}", daemon=True)
    t.start()
    lock_ready.wait(timeout=2.0)
    return t if lock_ok["acquired"] else None


def _start_crypto_spot_sidecar(
    *,
    venue_id: str,
    stop_event: threading.Event,
    rt_cfg: object,
) -> threading.Thread | None:
    """启动加密现货模拟盘后台伴生线程（支持全部加密渠道），切回美股不再停摆。"""
    from quant_system.runtime_config import is_crypto_venue

    cry_venue = str(venue_id or "").strip().lower()
    if not is_crypto_venue(cry_venue):
        return None
    c_lock_path = resolve_runner_lock_path("paper", cry_venue, is_crypto_track=True)
    lock_ready = threading.Event()
    lock_ok = {"acquired": False}

    def _worker() -> None:
        c_lock_fh = _acquire_single_instance_lock(c_lock_path)
        lock_ok["acquired"] = c_lock_fh is not None
        lock_ready.set()
        if c_lock_fh is None:
            return
        from quant_system.engine.runner import TradingRunner
        from quant_system.llm.provider_gateway import UnifiedLLMClient
        from quant_system.runtime_config import apply_developer_overrides_to_settings
        from quant_system.venues.factory import create_venue_client

        try:
            eff_s = str(getattr(rt_cfg, "strategy_mode", "alpha_stock_swing") or "alpha_stock_swing")
            if eff_s not in {"core_index", "alpha_stock_swing"}:
                eff_s = "alpha_stock_swing"
            cap = float(getattr(rt_cfg, "crypto_paper_capital_usd", 10_000.0) or 10_000.0)
            cfg = settings_for_strategy(eff_s, capital_usd=cap, mode="paper")
            c_uni = tuple(getattr(rt_cfg, "crypto_universe", ()) or ("BTCUSDT", "ETHUSDT"))
            crypto_uni = tuple(x for x in ("BTCUSDT", "ETHUSDT") if x in c_uni) or c_uni[:2] if eff_s == "core_index" else c_uni
            cfg = apply_developer_overrides_to_settings(cfg, rt_cfg)
            cfg = replace(
                cfg,
                universe=crypto_uni,
                max_positions=max(cfg.max_positions, 2) if eff_s == "core_index" else cfg.max_positions,
                allow_extended_hours_orders=True,
                allow_fractional=True,
                qty_decimals=6,
                max_spread_bps=max(cfg.max_spread_bps, 60.0),
                paper_calm_bull_margin_enabled=False,
                paper_max_gross_leverage=1.0,
            )
            c_root = Path(_rm("PAPER_LEDGER_PATH", PAPER_LEDGER_PATH)).parents[1] / f"crypto_{cry_venue}"
            client = create_venue_client(cry_venue, rt_cfg)
            llm_client = UnifiedLLMClient(rt_cfg, cap_usd=cfg.llm_cost_cap_usd)
            risk_filter = LLMRiskFilter(llm_client, settings=cfg, enabled=bool(getattr(rt_cfg, "llm_enabled", False)))
            broker = PaperBroker(
                c_root / "paper" / "ledger.json",
                paper_scope=paper_scope(cry_venue, cfg.strategy_mode),
                initial_capital=cfg.capital_usd,
                max_gross_leverage=1.0,
                margin_rate_annual=cfg.paper_margin_rate_annual,
                fee_bps=10.0,
            )
            sub_runner = TradingRunner(
                mode="paper",
                broker=broker,
                market_client=client,
                risk_filter=risk_filter,
                settings=cfg,
                journal=Journal(c_root / "logs"),
                status_path=c_root / "status.json",
                kill_switch_path=_rm("KILL_SWITCH_PATH", KILL_SWITCH_PATH),
                swing_state_path=c_root / "swing_state.json",
                alpha_state_path=c_root / "alpha_state.json",
                vol_monitor=LiveVolMonitor(allow_network=True),
                alpha_overrides=getattr(rt_cfg, "strategy_overrides", None),
                dry_run_orders=bool(getattr(rt_cfg, "dry_run_orders", False)),
            )
            print(f"[双域并行守护] 后台伴生线程持续守护 {cry_venue.upper()} 现货模拟盘 ({eff_s})", flush=True)
            while not stop_event.is_set():
                try:
                    sub_runner.run_cycle(force_active=False)
                except Exception as err:  # noqa: BLE001
                    print(f"[伴生现货 {cry_venue.upper()} 异常] {type(err).__name__}: {err}", flush=True)
                sleep_s = max(15, int(cfg.loop_seconds))
                for _ in range(sleep_s):
                    if stop_event.wait(1.0):
                        break
        finally:
            _release_single_instance_lock(c_lock_fh)

    t = threading.Thread(target=_worker, name=f"crypto-spot-sidecar-{cry_venue}", daemon=True)
    t.start()
    lock_ready.wait(timeout=2.0)
    return t if lock_ok["acquired"] else None


def _start_tradfi_paper_sidecar(
    *,
    stop_event: threading.Event,
    rt_cfg: object,
) -> threading.Thread | None:
    """在主守护位于加密渠道时，后台并行守护传统美股模拟盘（嘉信/盈透），美股开盘绝不漏单。"""
    tf_venue = _resolve_sidecar_tradfi_venue(rt_cfg)
    tf_lock_path = resolve_runner_lock_path("paper", tf_venue, is_crypto_track=False)
    lock_ready = threading.Event()
    lock_ok = {"acquired": False}

    def _worker() -> None:
        tf_lock_fh = _acquire_single_instance_lock(tf_lock_path)
        lock_ok["acquired"] = tf_lock_fh is not None
        lock_ready.set()
        if tf_lock_fh is None:
            return
        from quant_system.engine.runner import TradingRunner
        from quant_system.llm.provider_gateway import UnifiedLLMClient
        from quant_system.runtime_config import apply_developer_overrides_to_settings

        try:
            eff_s = str(getattr(rt_cfg, "strategy_mode", DEFAULT_STRATEGY_MODE) or DEFAULT_STRATEGY_MODE)
            paper_cap = float(getattr(rt_cfg, "paper_capital_usd", PAPER_DEFAULT_CAPITAL_USD) or PAPER_DEFAULT_CAPITAL_USD)
            cfg = settings_for_strategy(eff_s, capital_usd=paper_cap, mode="paper")
            cfg = apply_developer_overrides_to_settings(cfg, rt_cfg)
            if tf_venue == "schwab":
                from quant_system.broker.schwab_client import SchwabClient

                client = SchwabClient()
            else:
                from quant_system.venues.factory import create_venue_client

                client = create_venue_client(tf_venue, rt_cfg)
            llm_client = UnifiedLLMClient(rt_cfg, cap_usd=cfg.llm_cost_cap_usd)
            risk_filter = LLMRiskFilter(llm_client, settings=cfg, enabled=bool(getattr(rt_cfg, "llm_enabled", False)))
            broker = PaperBroker(
                _rm("PAPER_LEDGER_PATH", PAPER_LEDGER_PATH),
                paper_scope=paper_scope(tf_venue, cfg.strategy_mode),
                initial_capital=cfg.capital_usd,
                max_gross_leverage=(
                    cfg.paper_max_gross_leverage if cfg.paper_calm_bull_margin_enabled else 1.0
                ),
                margin_rate_annual=cfg.paper_margin_rate_annual,
                fee_bps=0.0,
                extended_extra_slip_bps=cfg.extended_paper_extra_slip_bps,
                overnight_extra_slip_bps=cfg.overnight_paper_extra_slip_bps,
            )
            tf_runner = TradingRunner(
                mode="paper",
                broker=broker,
                market_client=client,
                risk_filter=risk_filter,
                settings=cfg,
                journal=Journal(_rm("LOGS_DIR", LOGS_DIR)),
                status_path=_rm("STATUS_PATH", STATUS_PATH),
                kill_switch_path=_rm("KILL_SWITCH_PATH", KILL_SWITCH_PATH),
                swing_state_path=_rm("SWING_STATE_PATH", SWING_STATE_PATH),
                alpha_state_path=_rm("ALPHA_STATE_PATH", ALPHA_STATE_PATH),
                vol_monitor=LiveVolMonitor(allow_network=True),
                alpha_overrides=getattr(rt_cfg, "strategy_overrides", None),
                dry_run_orders=bool(getattr(rt_cfg, "dry_run_orders", False)),
            )
            print(
                f"[双域并行守护] 加密渠道运行中，后台伴生线程持续守护美股 {tf_venue.upper()} ({eff_s})",
                flush=True,
            )
            while not stop_event.is_set():
                sess_open = False
                try:
                    st = tf_runner.run_cycle(force_active=False)
                    sess_open = bool((st or {}).get("session_open"))
                except Exception as err:  # noqa: BLE001
                    print(f"[伴生美股 {tf_venue.upper()} 异常] {type(err).__name__}: {err}", flush=True)
                # 美股休市时降频至 10s 心跳省 CPU，开盘期间严格按策略周期运行
                wait_sec = max(1, int(cfg.loop_seconds)) if sess_open else 10
                for _ in range(wait_sec):
                    if stop_event.wait(1.0):
                        break
        finally:
            _release_single_instance_lock(tf_lock_fh)

    t = threading.Thread(target=_worker, name=f"tradfi-sidecar-{tf_venue}", daemon=True)
    t.start()
    lock_ready.wait(timeout=2.0)
    return t if lock_ok["acquired"] else None


def _should_skip_crypto_sidecars(*, services_path: Path | None = None) -> bool:
    """若显式禁用或独立 crypto_paper 服务已处于 running，跳过在美股 paper 进程里拉起重复加密 sidecar。"""
    if str(os.environ.get("PRISMQUANT_DISABLE_PAPER_SIDECAR", "")).strip().lower() in {"1", "true", "yes", "on"}:
        return True
    if services_path is None:
        cur_status = Path(_rm("STATUS_PATH", STATUS_PATH))
        def_status = Path(_rm("_DEFAULT_STATUS_PATH", _DEFAULT_STATUS_PATH))
        # 防止在实机运行中的 pytest 单测（未隔离 STATUS_PATH 时）被宿主机生产 services.json 污染
        if os.environ.get("PYTEST_CURRENT_TEST") and cur_status == def_status:
            return False
        svc_file = cur_status.parent / "services.json"
    else:
        svc_file = Path(services_path)
    if not svc_file.is_file():
        return False
    try:
        raw = json.loads(svc_file.read_text(encoding="utf-8"))
        services = raw.get("services") if isinstance(raw, dict) else None
        cp = services.get("crypto_paper") if isinstance(services, dict) else None
        if not isinstance(cp, dict):
            return False
        if str(cp.get("status") or "").strip().lower() != "running":
            return False
        pid = cp.get("pid")
        if pid is None or pid == "":
            return True
        from quant_system.ops.init_supervisor import pid_alive

        return pid_alive(pid)
    except Exception:  # noqa: BLE001
        return False


