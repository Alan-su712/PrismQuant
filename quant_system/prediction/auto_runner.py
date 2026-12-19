"""7×24 预测市场秒级自治守护引擎（CLOB L2 扣滑点建仓 + 盘中自动止盈/反转保护 + 到期自动结算）。

设计原则：
- 与传统金融模拟盘完全物理隔离，仅操作独立的预测市场模拟账本 (`PREDICTION_PAPER_LEDGER_PATH`)；
- 单轮闭环逻辑封装在纯同步方法 `run_once()` 中，便于确定性离线单测与故障排查；
- 后台采用可毫秒级唤醒退出的守护线程，带单日亏损熔断、最大并发持仓数与同事件防重入护栏。
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from quant_system.io_utils import atomic_write_json
from quant_system.paths import (
    PREDICTION_AUTO_STATUS_PATH,
    PREDICTION_L2_SNAPSHOTS_DIR,
    PREDICTION_PAPER_LEDGER_PATH,
    PREDICTION_SCAN_PATH,
)
from quant_system.prediction import l2_tick_recorder as _l2_rec_mod
from quant_system.prediction.l2_tick_recorder import (
    record_prediction_l2_snapshot,
    summarize_l2_recorder_status,
)
from quant_system.prediction.polymarket_client import PolymarketClient, simulate_clob_fill
from quant_system.prediction.prediction_ledger import PredictionPaperLedger
from quant_system.prediction.superforecaster import scan_prediction_opportunities
from quant_system.runtime_config import UserRuntimeConfig, load_runtime_config

logger = logging.getLogger(__name__)


def _parse_iso_utc(raw: str | None) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def compute_loss_streak_guard(
    ledger_state: dict[str, Any] | None,
    *,
    now: datetime | None = None,
    init_cap: float = 1000.0,
    cooldown_sec: int = 180,
) -> dict[str, Any]:
    """Hawkes 自激连败冷静熔断器：显著连亏（2笔亏>=3%本金 或 3笔亏>=1.5%本金）或15m回撤超4%时冷静3m，避免微亏锁死开仓。"""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    settled = list((ledger_state or {}).get("settled") or [])
    if not settled:
        return {
            "in_cooldown": False,
            "consecutive_losses": 0,
            "rolling_15m_pnl_usd": 0.0,
            "cooldown_until_utc": "",
            "cooldown_remaining_sec": 0,
            "probe_scale_mult": 1.0,
            "reason": "",
        }

    # 按 settled_utc 排序确保时序正确
    ordered = sorted(settled, key=lambda x: str(x.get("settled_utc") or ""))
    consec_losses = 0
    consec_loss_usd = 0.0
    last_loss_dt: datetime | None = None
    for rec in reversed(ordered):
        pnl_r = float(rec.get("pnl_usd") or 0.0)
        if pnl_r <= 0.0:
            consec_losses += 1
            consec_loss_usd += abs(pnl_r)
            if last_loss_dt is None:
                last_loss_dt = _parse_iso_utc(rec.get("settled_utc"))
        else:
            break

    win_15m_start = ref_now - timedelta(minutes=15)
    rolling_15m_pnl = 0.0
    last_15m_loss_dt: datetime | None = None
    for rec in ordered:
        dt = _parse_iso_utc(rec.get("settled_utc"))
        if dt is not None and dt >= win_15m_start:
            pnl_v = float(rec.get("pnl_usd") or 0.0)
            rolling_15m_pnl += pnl_v
            if pnl_v <= 0.0:
                last_15m_loss_dt = dt

    rolling_15m_pnl = round(rolling_15m_pnl, 2)
    cap_f = max(100.0, float(init_cap))
    dd_cap = max(20.0, cap_f * 0.04)
    dd_triggered = rolling_15m_pnl <= -dd_cap
    # 2 连亏且累计亏 >= 3% 本金，或 3 连亏且累计亏 >= 1.5% 本金才触发冷静期，避免几美元小止损把 5m 引擎锁死
    streak_triggered = (
        (consec_losses >= 2 and consec_loss_usd >= max(25.0, cap_f * 0.03))
        or (consec_losses >= 3 and consec_loss_usd >= max(15.0, cap_f * 0.015))
    )

    in_cooldown = False
    cd_rem = 0
    cd_until_iso = ""
    reason = ""
    anchor_dt = last_loss_dt or last_15m_loss_dt
    if (streak_triggered or dd_triggered) and anchor_dt is not None:
        cd_until = anchor_dt + timedelta(seconds=max(60, int(cooldown_sec)))
        rem = int((cd_until - ref_now).total_seconds())
        if rem > 0:
            in_cooldown = True
            cd_rem = rem
            cd_until_iso = cd_until.isoformat(timespec="seconds")
            reason = (
                f"连续亏损 {consec_losses} 笔(-${consec_loss_usd:.1f})触发 Hawkes 冷静期"
                if streak_triggered
                else f"15分钟滚动回撤 {rolling_15m_pnl:+.2f} USD 触发 Hawkes 冷静期"
            )

    # 冷静期刚结束但尚未录得新一笔盈利时，自动半仓 (0.5x) 试探恢复
    probe_mult = 1.0
    if not in_cooldown and (streak_triggered or dd_triggered):
        probe_mult = 0.5

    return {
        "in_cooldown": in_cooldown,
        "consecutive_losses": consec_losses,
        "rolling_15m_pnl_usd": rolling_15m_pnl,
        "cooldown_until_utc": cd_until_iso,
        "cooldown_remaining_sec": cd_rem,
        "probe_scale_mult": probe_mult,
        "reason": reason,
    }


def _default_auto_status(cfg: UserRuntimeConfig | None = None) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "enabled": bool(cfg.prediction_auto_enabled) if cfg else False,
        "running": False,
        "interval_sec": int(cfg.prediction_auto_interval_sec) if cfg else 1,
        "min_edge_pct": float(cfg.prediction_auto_min_edge_pct) if cfg else 5.0,
        "max_open_positions": int(cfg.prediction_auto_max_open) if cfg else 4,
        "early_tp_prob": float(cfg.prediction_early_tp_prob) if cfg else 0.86,
        "daily_loss_cap_pct": float(cfg.prediction_daily_loss_cap_pct) if cfg else 15.0,
        "require_clob_l2": bool(cfg.prediction_require_clob_l2) if cfg else True,
        "clob_health": {"status": "UNKNOWN", "ok": True, "clob_l2_count": 0, "message": ""},
        "brier_guard_status": "WARMUP",
        "brier_kelly_mult": 1.0,
        "brier_edge_penalty_pct": 0.0,
        "streak_guard": {
            "in_cooldown": False,
            "consecutive_losses": 0,
            "rolling_15m_pnl_usd": 0.0,
            "cooldown_until_utc": "",
            "cooldown_remaining_sec": 0,
            "probe_scale_mult": 1.0,
            "reason": "",
        },
        "online_temp": 1.07,
        "online_pool_weight": 0.75,
        "primary_focus_pillar": "DERIBIT_SURFACE",
        "prism_mind_offline_blocked": True,
        "l2_recorder": {"recorded_last": 0, "barrier_recorded_last": 0, "files_count": 0, "total_bytes": 0, "latest_file": ""},
        "cycle_count": 0,
        "auto_entries": 0,
        "early_exits": 0,
        "auto_settlements": 0,
        "daily_pnl_usd": 0.0,
        "daily_loss_halted": False,
        "last_cycle_utc": "",
        "next_cycle_utc": "",
        "last_summary": "预测自治引擎待命中（可一键开启 7×24 5m/15m 自动盯盘）",
        "last_error": "",
        "recent_events": [],
    }


def load_prediction_auto_status(
    path: Path | None = None,
    *,
    cfg: UserRuntimeConfig | None = None,
) -> dict[str, Any]:
    target = Path(path or PREDICTION_AUTO_STATUS_PATH)
    base = _default_auto_status(cfg)
    if target.is_file():
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                base.update(raw)
        except Exception as err:  # noqa: BLE001
            logger.warning("读取预测自治状态文件失败 (%s): %s", target, err)
    if cfg is not None:
        base["enabled"] = bool(cfg.prediction_auto_enabled)
        base["interval_sec"] = int(cfg.prediction_auto_interval_sec)
        base["min_edge_pct"] = float(cfg.prediction_auto_min_edge_pct)
        base["max_open_positions"] = int(cfg.prediction_auto_max_open)
        base["early_tp_prob"] = float(cfg.prediction_early_tp_prob)
        base["daily_loss_cap_pct"] = float(cfg.prediction_daily_loss_cap_pct)
    return base


class PredictionAutoRunner:
    """预测市场 7×24 自治交易与风控引擎（仅作用于独立预测模拟盘）。"""

    def __init__(
        self,
        *,
        runtime_config_path: Path | None = None,
        secrets_path: Path | None = None,
        scan_path: Path | None = PREDICTION_SCAN_PATH,
        ledger_path: Path | None = PREDICTION_PAPER_LEDGER_PATH,
        status_path: Path | None = PREDICTION_AUTO_STATUS_PATH,
        snapshots_dir: Path | None = None,
        client: PolymarketClient | None = None,
        kline_transport: Any = None,
    ) -> None:
        self.runtime_config_path = runtime_config_path
        self.secrets_path = secrets_path
        self.scan_path = Path(scan_path) if scan_path is not None else None
        self.ledger_path = Path(ledger_path or PREDICTION_PAPER_LEDGER_PATH)
        self.status_path = Path(status_path or PREDICTION_AUTO_STATUS_PATH)
        if snapshots_dir is not None:
            self.snapshots_dir = Path(snapshots_dir)
        elif self.ledger_path.resolve() == PREDICTION_PAPER_LEDGER_PATH.resolve():
            self.snapshots_dir = PREDICTION_L2_SNAPSHOTS_DIR
        else:
            self.snapshots_dir = self.ledger_path.parent / "l2_snapshots"
        self._client = client
        self._kline_transport = kline_transport

        self._lock = threading.RLock()
        self._run_lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._wake_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._peak_bids: dict[str, float] = {}
        self._status = load_prediction_auto_status(self.status_path)

    def _append_event(self, ts_iso: str, kind: str, message: str, market_id: str = "") -> None:
        ev = {
            "ts_utc": ts_iso,
            "kind": kind,
            "market_id": str(market_id or ""),
            "message": str(message)[:240],
        }
        evs = list(self._status.get("recent_events") or [])
        evs.insert(0, ev)
        self._status["recent_events"] = evs[:30]

    def _save_status(self) -> None:
        try:
            atomic_write_json(self.status_path, self._status)
        except Exception as err:  # noqa: BLE001
            logger.warning("持久化预测自治状态失败 (%s): %s", self.status_path, err)

    def get_status(self, cfg: UserRuntimeConfig | None = None) -> dict[str, Any]:
        with self._lock:
            snap = dict(self._status)
            snap["running"] = bool(self._thread is not None and self._thread.is_alive() and not self._stop_evt.is_set())
            if cfg is not None:
                snap["enabled"] = bool(cfg.prediction_auto_enabled)
                snap["interval_sec"] = int(cfg.prediction_auto_interval_sec)
                snap["min_edge_pct"] = float(cfg.prediction_auto_min_edge_pct)
                snap["max_open_positions"] = int(cfg.prediction_auto_max_open)
                snap["early_tp_prob"] = float(cfg.prediction_early_tp_prob)
                snap["daily_loss_cap_pct"] = float(cfg.prediction_daily_loss_cap_pct)
            snap["recent_events"] = list(self._status.get("recent_events") or [])
            return snap

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                self._wake_evt.set()
                return
            self._stop_evt.clear()
            self._wake_evt.clear()
            self._status["enabled"] = True
            self._status["running"] = True
            self._status["last_error"] = ""
            self._save_status()
            self._thread = threading.Thread(
                target=self._loop,
                name="PrismQuant-PredictionAutoRunner",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stop_evt.set()
            self._wake_evt.set()
            th = self._thread
            self._status["enabled"] = False
            self._status["running"] = False
            self._status["next_cycle_utc"] = ""
            self._status["last_summary"] = "预测自治引擎已安全暂停（现有持仓可随时手动平仓或等待结算）"
            self._save_status()
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=2.0)

    def sync_with_config(self, cfg: UserRuntimeConfig | None = None) -> dict[str, Any]:
        rt_cfg = cfg or load_runtime_config(self.runtime_config_path)
        with self._lock:
            self._status["enabled"] = bool(rt_cfg.prediction_auto_enabled)
            self._status["interval_sec"] = int(rt_cfg.prediction_auto_interval_sec)
            self._status["min_edge_pct"] = float(rt_cfg.prediction_auto_min_edge_pct)
            self._status["max_open_positions"] = int(rt_cfg.prediction_auto_max_open)
            self._status["early_tp_prob"] = float(rt_cfg.prediction_early_tp_prob)
            self._status["daily_loss_cap_pct"] = float(rt_cfg.prediction_daily_loss_cap_pct)
            self._save_status()
        if rt_cfg.prediction_auto_enabled:
            self.start()
        else:
            self.stop()
        return self.get_status(rt_cfg)

    def _loop(self) -> None:
        while not self._stop_evt.is_set():
            rt_cfg = load_runtime_config(self.runtime_config_path)
            if not rt_cfg.prediction_auto_enabled:
                with self._lock:
                    self._status["running"] = False
                    self._status["enabled"] = False
                    self._save_status()
                break
            interval = max(1, min(60, int(rt_cfg.prediction_auto_interval_sec or 1)))
            try:
                self.run_once(cfg=rt_cfg)
            except Exception as err:  # noqa: BLE001
                now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
                with self._lock:
                    self._status["last_error"] = f"{type(err).__name__}: {err}"
                    self._append_event(now_iso, "ERROR", f"自治轮询异常：{err}")
                    self._save_status()
            next_dt = datetime.now(timezone.utc) + timedelta(seconds=interval)
            with self._lock:
                self._status["next_cycle_utc"] = next_dt.isoformat(timespec="seconds")
                self._save_status()
            self._wake_evt.wait(timeout=float(interval))
            self._wake_evt.clear()

    def run_once(
        self,
        *,
        cfg: UserRuntimeConfig | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """执行单轮完整自治闭环（全程非阻塞重入锁保护，防止并发穿透 max_open 或竞态污染 _peak_bids）。"""
        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        ts_iso = ref_now.isoformat(timespec="seconds")
        rt_cfg = cfg or load_runtime_config(self.runtime_config_path)
        if not self._run_lock.acquire(blocking=False):
            logger.info("PredictionAutoRunner.run_once 检测到并发重入，已跳过本次调用 (%s)", ts_iso)
            return {
                "ok": False,
                "skipped": True,
                "reason": "RUN_ONCE_ALREADY_IN_PROGRESS",
                "cycle_utc": ts_iso,
                "primary_focus_pillar": "DERIBIT_SURFACE",
                "entries": [],
                "shadow_entries": [],
                "early_exits": [],
                "settled": [],
                "status": self.get_status(rt_cfg),
            }
        try:
            return self._run_once_locked(rt_cfg=rt_cfg, ref_now=ref_now, ts_iso=ts_iso)
        finally:
            self._run_lock.release()

    def _run_once_locked(
        self,
        *,
        rt_cfg: UserRuntimeConfig,
        ref_now: datetime,
        ts_iso: str,
    ) -> dict[str, Any]:
        """持锁执行的单轮自治闭环：到期结算 -> CLOB L2/障碍录制 -> 真实卖盘滑点退出 -> 聚焦 Deribit/影子对照。"""
        # 1) 仅当主扫描当前就在加密超短盘（或扫描文件不存在）时回写主 scan_path，避免覆盖用户正在浏览的宏观搜索结果
        should_write_main = True
        if self.scan_path is not None and self.scan_path.is_file():
            try:
                cur_doc = json.loads(self.scan_path.read_text(encoding="utf-8"))
                cur_hor = str(cur_doc.get("horizon") or "")
                cur_q = str(cur_doc.get("query") or "")
                if cur_hor not in {"", "crypto_5m15m"} or cur_q:
                    should_write_main = False
            except Exception as err:  # noqa: BLE001
                logger.warning("读取现有预测扫描文件失败，将回写新扫描结果 (%s): %s", self.scan_path, err)
                should_write_main = True

        scan_res = scan_prediction_opportunities(
            limit=16,
            use_llm=False,
            horizon="crypto_5m15m",
            query="",
            fetch_clob_depth=True,
            save_path=self.scan_path if should_write_main else None,
            runtime_config_path=self.runtime_config_path,
            secrets_path=self.secrets_path,
            client=self._client,
            kline_transport=self._kline_transport,
            ledger_path=self.ledger_path,
            now=ref_now,
        )

        settled_now = list(scan_res.get("auto_settled") or [])
        rows = list(scan_res.get("rows") or [])
        row_by_id = {str(r.get("market_id") or ""): r for r in rows}

        # 轻量录制真实 CLOB L2 + 障碍 5 档 L2 快照（按日 gzip 压缩，供后续零未来回测）
        l2_rec_summary: dict[str, Any] = {
            "recorded_last": 0,
            "barrier_recorded_last": 0,
            "files_count": 0,
            "total_bytes": 0,
            "latest_file": "",
        }
        try:
            rec_out = record_prediction_l2_snapshot(rows, now=ref_now, snapshots_dir=self.snapshots_dir)
            meta_out = summarize_l2_recorder_status(self.snapshots_dir)
            barrier_recorded = 0
            barrier_fn = getattr(_l2_rec_mod, "record_barrier_l2_snapshots", None)
            if callable(barrier_fn):
                barrier_rows = [
                    r for r in rows
                    if isinstance(r, dict)
                    and (not r.get("is_crypto_short") or r.get("payoff_type") or r.get("strike_usd") is not None)
                    and any(
                        bool(r.get(k))
                        for k in ("clob_bids_yes", "clob_asks_yes", "bids_yes", "asks_yes", "bids", "asks", "clob_book_yes")
                    )
                ]
                if barrier_rows:
                    b_out = barrier_fn(
                        barrier_rows,
                        surfaces=scan_res.get("surfaces") if isinstance(scan_res.get("surfaces"), dict) else None,
                        base_dir=self.snapshots_dir,
                        now_utc=ref_now,
                    )
                    if isinstance(b_out, dict):
                        barrier_recorded = int(b_out.get("recorded") or 0)
            l2_rec_summary = {
                "recorded_last": int(rec_out.get("recorded") or 0),
                "barrier_recorded_last": barrier_recorded,
                **meta_out,
            }
        except Exception as err:  # noqa: BLE001
            logger.warning("录制 CLOB/障碍 L2 点时快照失败: %s", err)

        ledger = PredictionPaperLedger(
            ledger_path=self.ledger_path,
            initial_capital=rt_cfg.prediction_paper_capital_usd,
        )

        # 2) 计算 UTC 当日总盈亏并校验单日亏损熔断闸门
        today_prefix = ref_now.strftime("%Y-%m-%d")
        today_realized = sum(
            float(s.get("pnl_usd") or 0.0)
            for s in (ledger.state.get("settled") or [])
            if str(s.get("settled_utc") or "").startswith(today_prefix)
        )
        unrealized = float(ledger.state.get("unrealized_pnl_usd") or 0.0)
        daily_pnl = round(today_realized + unrealized, 2)
        init_cap = max(50.0, float(ledger.state.get("initial_capital_usd") or rt_cfg.prediction_paper_capital_usd or 1000.0))
        max_loss_usd = init_cap * (float(rt_cfg.prediction_daily_loss_cap_pct) / 100.0)
        daily_halted = bool(daily_pnl <= -max_loss_usd)

        # 3) 盘中盯市、尾段锁利（Early TP）与可选盘中止损（默认 Route A 关闭负期望毛刺割肉，仅保尾盘高价锁利）
        early_exits_now: list[dict[str, Any]] = []
        tp_prob = float(rt_cfg.prediction_early_tp_prob)
        allow_mid_sl = bool(getattr(rt_cfg, "prediction_allow_mid_sl", False))
        alpha_mode = str(getattr(rt_cfg, "prediction_alpha_mode", "route_a_multi_alpha") or "route_a_multi_alpha").strip().lower()
        active_positions = list(ledger.state.get("positions") or [])
        active_mids = {str(p.get("market_id") or "") for p in active_positions}
        for stale_mid in list(self._peak_bids.keys()):
            if stale_mid not in active_mids:
                self._peak_bids.pop(stale_mid, None)

        extra_mtm_updates: dict[str, dict[str, Any]] = {}
        for pos in active_positions:
            mid = str(pos.get("market_id") or "")
            side = str(pos.get("side") or "YES").upper()
            entry_p = float(pos.get("entry_prob") or 0.5)
            row = row_by_id.get(mid)
            bid_depth = 100.0
            fetched_book: dict[str, Any] | None = None
            tok_id = str(
                pos.get("clob_token_id")
                or (pos.get("clob_token_yes") if side == "YES" else pos.get("clob_token_no"))
                or (
                    (row.get("clob_token_yes") if side == "YES" else row.get("clob_token_no"))
                    if isinstance(row, dict)
                    else ""
                )
                or ""
            ).strip()
            if row is not None:
                bk_src = str(row.get("book_source") or "GAMMA_FALLBACK")
                bid_key = "clob_best_bid_yes" if side == "YES" else "clob_best_bid_no"
                depth_key = "clob_bid_depth_yes_usd" if side == "YES" else "clob_bid_depth_no_usd"
                raw_bid = row.get(bid_key)
                bid_depth = float(row.get(depth_key) or 0.0)
                book_key = "clob_book_yes" if side == "YES" else "clob_book_no"
                if isinstance(row.get(book_key), dict):
                    fetched_book = row.get(book_key)
                elif isinstance(row.get("clob_book"), dict):
                    fetched_book = row.get("clob_book")
                if bk_src == "CLOB_L2":
                    # 只有真实买盘存在（>= 3c 且至少有 $2 承接深度）才允许盘中止损/平仓，严禁把 0.0 买盘回退为 Gamma 50c！
                    if raw_bid is None or float(raw_bid) < 0.03 or bid_depth < 2.0:
                        continue
                    exit_bid = float(raw_bid)
                else:
                    exit_bid = float(raw_bid) if (raw_bid is not None and float(raw_bid) >= 0.01) else float(pos.get("current_prob") or entry_p)
                sec_rem = int(row.get("seconds_to_expiry") or pos.get("seconds_to_expiry") or 999)
                cal_yes = float(row.get("calibrated_prob_yes") or 0.5)
                live_model_side = cal_yes if side == "YES" else (1.0 - cal_yes)
            else:
                # 兜底盯市：对 Deribit 门槛盘 / 慢盘 / 掉出 Top-16 的持仓，主动补拉 CLOB 买一盘口刷新浮盈亏
                exit_bid = float(pos.get("current_prob") or entry_p)
                bk_src = str(pos.get("mtm_book_source") or "GAMMA_FALLBACK")
                if tok_id and self._client is not None:
                    try:
                        bk = self._client.fetch_clob_book(tok_id, timeout=1.8)
                        if isinstance(bk, dict):
                            fetched_book = bk
                        if isinstance(bk, dict) and bk.get("best_bid") is not None and float(bk["best_bid"]) >= 0.02:
                            exit_bid = float(bk["best_bid"])
                            bid_depth = float(bk.get("bid_depth_usd") or bid_depth)
                            bk_src = "CLOB_L2"
                            extra_mtm_updates[mid] = {
                                "exit_prob_yes": exit_bid if side == "YES" else max(0.01, round(1.0 - float(bk.get("best_ask") or (1.0 - exit_bid)), 4)),
                                "exit_prob_no": exit_bid if side == "NO" else max(0.01, round(1.0 - float(bk.get("best_ask") or (1.0 - exit_bid)), 4)),
                                "book_source": "CLOB_L2",
                            }
                    except Exception as err:  # noqa: BLE001
                        logger.warning("兜底拉取持仓 %s CLOB 盘口失败 (token=%s): %s", mid, tok_id, err)
                end_dt = _parse_iso_utc(pos.get("end_date"))
                sec_rem = (
                    max(0, int((end_dt - ref_now).total_seconds()))
                    if end_dt is not None
                    else int(pos.get("seconds_to_expiry") or 999)
                )
                live_model_side = float(pos.get("live_model_prob_side") or pos.get("calibrated_prob_side") or 0.5)

            peak_bid = max(self._peak_bids.get(mid, entry_p), exit_bid)
            self._peak_bids[mid] = peak_bid
            ret_pct = ((exit_bid - entry_p) / max(0.01, entry_p)) * 100.0
            raw_z = float((row.get("z_price") if row is not None else pos.get("z_price")) or 0.0)
            z_adverse = (-raw_z) if side == "YES" else raw_z
            opened_dt = _parse_iso_utc(pos.get("opened_utc"))
            held_sec = max(0, int((ref_now - opened_dt).total_seconds())) if opened_dt is not None else 999
            past_noise_grace = held_sec >= 45 or sec_rem <= 180
            eff_tp_prob = max(0.92, float(tp_prob or 0.95))
            is_short = bool(pos.get("is_crypto_short"))
            close_reason = ""

            # 1) 尾段锁利：卖一 >= 95¢ 且买盘深度充足时提前落袋（同时适用于 5m 与慢盘高盈利落袋）
            if exit_bid >= eff_tp_prob and ret_pct >= 10.0 and (bk_src != "CLOB_L2" or bid_depth >= 10.0):
                close_reason = f"AUTO_EARLY_TP (卖一 {exit_bid*100:.1f}¢ / 浮盈 +{ret_pct:.1f}%)"
            # 2) 仅当用户显式开启 prediction_allow_mid_sl=True 时，才执行 5m 盘中止损（659 场实测表明 5m 盘中割肉系负期望）
            elif allow_mid_sl and is_short:
                if (
                    sec_rem >= 5
                    and peak_bid >= max(0.86, entry_p + 0.14)
                    and exit_bid >= entry_p * 1.03
                    and (peak_bid - exit_bid) >= (peak_bid - entry_p) * 0.60
                    and live_model_side <= 0.62
                ):
                    close_reason = (
                        f"AUTO_PROFIT_PROTECT (高点{peak_bid*100:.1f}¢回落至{exit_bid*100:.1f}¢ · 锁定浮盈 +{ret_pct:.1f}%)"
                    )
                elif (
                    sec_rem >= 5
                    and past_noise_grace
                    and 0.05 <= exit_bid <= 0.42
                    and live_model_side <= 0.38
                    and exit_bid >= (live_model_side + 0.02)
                ):
                    close_reason = (
                        f"AUTO_MID_EV_CUT (剩{sec_rem}s · 模型胜率{live_model_side*100:.1f}% < 卖一{exit_bid*100:.1f}¢ · 截断止损)"
                    )
                elif (
                    sec_rem >= 5
                    and past_noise_grace
                    and 0.05 <= exit_bid <= 0.40
                    and z_adverse >= 0.30
                    and ret_pct <= -30.0
                    and live_model_side <= 0.42
                ):
                    close_reason = (
                        f"AUTO_MID_EV_CUT (剩{sec_rem}s · 反穿z={z_adverse:.2f} · 卖一{exit_bid*100:.1f}¢ · 截断止损)"
                    )
                elif (
                    sec_rem >= 3
                    and exit_bid >= 0.03
                    and (
                        (exit_bid <= 0.32 and ret_pct <= -45.0 and live_model_side < 0.38)
                        or exit_bid <= 0.22
                        or (sec_rem <= 45 and exit_bid <= 0.36 and ret_pct <= -50.0)
                    )
                ):
                    close_reason = (
                        f"AUTO_HARD_TAIL_SL (剩{sec_rem}s · 回撤{ret_pct:.1f}% · 卖一{exit_bid*100:.1f}¢ · 硬止损防归零)"
                    )
                elif (
                    3 <= sec_rem <= 75
                    and exit_bid >= 0.04
                    and (live_model_side <= 0.34 or (z_adverse >= 0.22 and exit_bid <= 0.38 and ret_pct <= -25.0))
                ):
                    close_reason = f"AUTO_LATE_REVERSAL_GUARD (剩{sec_rem}s · 模型胜率{live_model_side*100:.1f}% · 残值{exit_bid*100:.1f}¢)"

            if close_reason:
                pos_shares = max(0.01, float(pos.get("shares") or 0.0))
                sell_book = fetched_book
                if sell_book is None and tok_id and self._client is not None:
                    try:
                        bk_sell = self._client.fetch_clob_book(tok_id, timeout=1.8)
                        if isinstance(bk_sell, dict):
                            sell_book = bk_sell
                    except Exception as err:  # noqa: BLE001
                        logger.warning("Early Exit 拉取卖盘 L2 深度失败 (%s, token=%s): %s", mid, tok_id, err)

                exit_prob_for_close = exit_bid
                exit_slippage_bps = float((row.get("exit_slippage_bps") if isinstance(row, dict) else 0.0) or 0.0)
                if isinstance(sell_book, dict) and sell_book.get("bids"):
                    sim_sell = simulate_clob_fill(sell_book, side="SELL", shares=pos_shares)
                    if sim_sell.get("ok") and float(sim_sell.get("best_bid") or 0.0) >= 0.01:
                        exit_prob_for_close = float(sim_sell["best_bid"])
                        exit_slippage_bps = float(sim_sell.get("slippage_bps") or 0.0)
                        bk_src = str(sim_sell.get("book_source") or bk_src)
                    elif str(sim_sell.get("book_source") or "") == "EMPTY_BIDS":
                        logger.warning("市场 %s 卖盘买单深度为空 (EMPTY_BIDS)，跳过本次提前平仓", mid)
                        continue

                res_ex = ledger.close_position_early(
                    market_id=mid,
                    exit_prob=exit_prob_for_close,
                    reason=close_reason,
                    exit_slippage_bps=exit_slippage_bps,
                    book_source=bk_src,
                    now=ref_now,
                )
                if res_ex.get("ok"):
                    self._peak_bids.pop(mid, None)
                    extra_mtm_updates.pop(mid, None)
                    early_exits_now.append({
                        "market_id": mid,
                        "side": side,
                        "exit_prob": float(res_ex.get("effective_exit_prob") or exit_prob_for_close),
                        "exit_slippage_bps": round(exit_slippage_bps, 1),
                        "pnl_usd": float(res_ex["pnl_usd"]),
                        "reason": close_reason,
                    })

        if extra_mtm_updates:
            try:
                ledger.mark_positions_to_market(extra_mtm_updates, now=ref_now)
            except Exception as err:  # noqa: BLE001
                logger.warning("回写活跃持仓 CLOB 盯市快照失败: %s", err)

        # 4) 自动建仓（CLOB L2 真度铁闸 + Brier 缩仓 + Hawkes 连败冷静期 + 相关性 Beta 聚类封顶）
        from quant_system.prediction.calibration_engine import compute_online_brier_guard
        from quant_system.prediction.superforecaster import polymarket_dynamic_taker_fee_prob

        brier_guard = compute_online_brier_guard(ledger.state, as_of_utc=ref_now)
        streak_guard = compute_loss_streak_guard(ledger.state, now=ref_now, init_cap=init_cap)
        require_clob = bool(rt_cfg.prediction_require_clob_l2)
        kelly_mult = float(brier_guard.get("kelly_scale_mult") or 1.0)
        probe_mult = float(streak_guard.get("probe_scale_mult") or 1.0)
        edge_penalty = float(brier_guard.get("edge_penalty_pct") or 0.0)
        clob_health = scan_res.get("clob_health") or {"status": "UNKNOWN", "ok": False, "clob_l2_count": 0, "message": ""}

        entries_now: list[dict[str, Any]] = []
        shadow_entries_now: list[dict[str, Any]] = []
        skipped_no_clob = 0
        skipped_beta_cluster = 0
        min_edge = float(rt_cfg.prediction_auto_min_edge_pct)
        eff_min_edge = min_edge + edge_penalty
        max_open = int(rt_cfg.prediction_auto_max_open)
        cur_positions = list(ledger.state.get("positions") or [])
        held_ids = {str(p.get("market_id") or "") for p in cur_positions}
        settled_ids = {str(s.get("market_id") or "") for s in (ledger.state.get("settled") or [])}
        blocked_ids = held_ids | settled_ids
        held_syms = {str(p.get("underlying_symbol") or "").upper() for p in cur_positions if p.get("underlying_symbol")}
        # 动态相关性 Beta 聚类账本：追踪同方向同到期窗与同方向跨窗持仓数（根治同秒 3-5 连爆）
        held_side_end: set[tuple[str, str]] = {
            (str(p.get("side") or "").upper(), str(p.get("end_date") or "")[:16])
            for p in cur_positions
            if p.get("is_crypto_short") and p.get("end_date")
        }
        held_side_count: dict[str, int] = {"YES": 0, "NO": 0}
        for p in cur_positions:
            if p.get("is_crypto_short"):
                ps = str(p.get("side") or "").upper()
                if ps in held_side_count:
                    held_side_count[ps] += 1

        # 候选信号按全成本扣费期望 ROI 降序排序（叠加流动性龙头微权重），同向永远只打最强 Top-1！
        sym_quality_w = {"BTCUSDT": 1.08, "ETHUSDT": 1.05, "SOLUSDT": 0.96, "XRPUSDT": 0.95}

        def _rank_key(row_item: dict[str, Any]) -> float:
            ep = max(0.10, min(0.95, float(row_item.get("entry_price_prob") or 0.5)))
            eff_cost_pct = max(20.0, (ep + polymarket_dynamic_taker_fee_prob(ep)) * 100.0)
            ev_roi = max(0.0, float(row_item.get("net_edge_pct") or 0.0)) / eff_cost_pct
            lw = sym_quality_w.get(str(row_item.get("underlying_symbol") or "").upper(), 0.95)
            return -(ev_roi * lw)

        ranked_rows = sorted(rows, key=_rank_key)

        # 主资金默认聚焦 DERIBIT_SURFACE，屏蔽离线拍脑袋 PRISM_MIND_AUTO 无 LLM 盲开与默认 5m/15m 自动下单
        allow_5m_taker = alpha_mode == "legacy_5m_twap"
        if allow_5m_taker and (not daily_halted) and (not streak_guard["in_cooldown"]) and len(cur_positions) < max_open:
            for r in ranked_rows:
                if len(cur_positions) + len(entries_now) >= max_open:
                    break
                mid = str(r.get("market_id") or "")
                if not mid or mid in blocked_ids:
                    continue
                pillar_r = str(r.get("strategy_pillar") or "").strip().upper()
                model_src_r = str(r.get("model_source") or "").strip().upper()
                if pillar_r == "PRISM_MIND_AUTO" or model_src_r == "MARKET_BASELINE_NO_LLM":
                    continue
                if not r.get("is_crypto_short") or not r.get("window_started", True):
                    continue
                sec_rem = int(r.get("seconds_to_expiry") or 0)
                iv_sec = max(300, int(r.get("short_interval_sec") or 300))
                max_entry_sec = min(iv_sec - 15, 840)
                if not (40 <= sec_rem <= max_entry_sec):
                    continue
                act = str(r.get("action") or "PASS")
                if act not in {"BET_YES", "BET_NO"}:
                    continue
                if require_clob and str(r.get("book_source") or "") != "CLOB_L2":
                    skipped_no_clob += 1
                    continue
                jv = r.get("jury_verdict")
                if isinstance(jv, dict) and not bool(jv.get("passed", True)):
                    continue
                entry_p = float(r.get("entry_price_prob") or 0.5)
                strat_prof = str(getattr(rt_cfg, "prediction_strategy_profile", "sniper_85") or "sniper_85").strip().lower()
                is_conv_track = isinstance(jv, dict) and str(jv.get("track") or "") == "CONVERGENCE_LOCK"
                min_entry_p = 0.46 if strat_prof == "sniper_85" else 0.42
                max_entry_p = 0.90 if is_conv_track else (0.74 if strat_prof == "sniper_85" else 0.78)
                if not (min_entry_p <= entry_p <= max_entry_p):
                    continue
                # v3 已启用在线残差温度校准 + 4-Judge + Hawkes 冷静期；高价位(>70¢)强制净 Edge >= 3.0%，拒绝 +1.6% 蝇头微利追贵单
                sniper_edge_pen = min(edge_penalty, 0.8)
                row_edge_req = (
                    float(jv.get("min_edge_required_pct") or 1.5) + sniper_edge_pen
                    if (isinstance(jv, dict) and bool(jv.get("passed")))
                    else eff_min_edge
                )
                if entry_p > 0.70:
                    row_edge_req = max(row_edge_req, 3.0 + sniper_edge_pen)
                if float(r.get("net_edge_pct") or 0.0) < row_edge_req:
                    continue
                if not bool(r.get("clob_depth_ok", True)):
                    continue
                if float(r.get("entry_slippage_bps") or 0.0) > 250.0:
                    continue
                sym = str(r.get("underlying_symbol") or "").upper()
                if sym and sym in held_syms:
                    continue

                side_s = "YES" if act == "BET_YES" else "NO"
                end_bucket = str(r.get("end_date") or "")[:16]
                # 相关性 Beta 聚类硬闸门：
                # 1) 同到期窗同方向最多 1 笔主仓，绝不允许同秒买 3 个高相关币种被一根插针团灭；
                # 2) 全局跨窗口同方向最多 2 笔，且第 2 笔仓位强制按 0.55x 相关性去重衰减
                if end_bucket and (side_s, end_bucket) in held_side_end:
                    skipped_beta_cluster += 1
                    continue
                same_side_open = held_side_count.get(side_s, 0)
                if same_side_open >= 2:
                    skipped_beta_cluster += 1
                    continue
                beta_cluster_mult = 0.55 if same_side_open >= 1 else 1.0

                cal_side = float(r.get("calibrated_prob_yes") or 0.5) if side_s == "YES" else float(r.get("calibrated_prob_no") or 0.5)
                raw_yes = r.get("raw_model_prob_yes")
                if raw_yes is None:
                    raw_yes = r.get("blind_prior_yes")
                raw_side = (
                    (float(raw_yes) if side_s == "YES" else (1.0 - float(raw_yes)))
                    if raw_yes is not None
                    else cal_side
                )
                mid_side = (
                    float(r.get("market_prob_yes") or entry_p)
                    if side_s == "YES"
                    else float(r.get("market_prob_no") or entry_p)
                )
                min_conf_side = 0.76 if strat_prof == "sniper_85" else 0.68
                if cal_side < min_conf_side:
                    continue
                # 赔率-风险等权衰减：高价低赔率单（如 75¢ 博 25¢）自动降仓，杜绝“赚小钱亏大钱、一笔干爆熔断”
                if entry_p > 0.74:
                    odds_risk_mult = 0.60
                elif entry_p > 0.70:
                    odds_risk_mult = 0.78
                else:
                    odds_risk_mult = 1.0
                eff_mult = kelly_mult * probe_mult * beta_cluster_mult * odds_risk_mult
                user_max_stake = max(1.0, float(getattr(rt_cfg, "prediction_max_stake_usd", 50.0) or 50.0))
                # 单笔最高名义仓位同步受 4% 本金上限约束（与 4% 滚动回撤熔断严格解耦，单笔止损最多亏 0.5%~1.4% 本金）
                safe_stake_cap = min(user_max_stake, max(10.0, round(init_cap * 0.04, 2)))
                stake = round(min(safe_stake_cap, float(r.get("suggested_stake_usd") or 0.0) * eff_mult), 2)
                if stake < 2.0:
                    continue

                bet_res = ledger.place_paper_bet(
                    market_id=mid,
                    question=str(r.get("question_zh") or r.get("question") or mid),
                    side=side_s,
                    entry_prob=entry_p,
                    calibrated_prob_side=cal_side,
                    stake_usd=stake,
                    extra_meta={
                        "is_crypto_short": True,
                        "raw_model_prob_side": round(max(0.01, min(0.99, raw_side)), 4),
                        "mid_market_prob_side": round(max(0.01, min(0.99, mid_side)), 4),
                        "event_start_utc": r.get("event_start_utc"),
                        "end_date": r.get("end_date"),
                        "underlying_symbol": sym,
                        "short_interval_sec": iv_sec,
                        "outcome_yes": r.get("outcome_yes"),
                        "outcome_no": r.get("outcome_no"),
                        "venue": r.get("venue"),
                        "clob_token_yes": r.get("clob_token_yes"),
                        "clob_token_no": r.get("clob_token_no"),
                        "clob_token_id": r.get("clob_token_yes" if side_s == "YES" else "clob_token_no"),
                        "book_source": r.get("book_source"),
                        "entry_slippage_bps": r.get("entry_slippage_bps"),
                        "strategy_pillar": "LEGACY_5M",
                        "entry_mode": "AUTO_PILOT",
                    },
                    now=ref_now,
                )
                if bet_res.get("ok"):
                    blocked_ids.add(mid)
                    if sym:
                        held_syms.add(sym)
                    if end_bucket:
                        held_side_end.add((side_s, end_bucket))
                    held_side_count[side_s] = same_side_open + 1
                    entries_now.append({
                        "market_id": mid,
                        "symbol": sym,
                        "side": side_s,
                        "entry_prob": entry_p,
                        "stake_usd": float(bet_res["position"]["stake_usd"]),
                        "net_edge_pct": float(r.get("net_edge_pct") or 0.0),
                        "book_source": str(r.get("book_source") or "GAMMA_FALLBACK"),
                        "beta_scale": beta_cluster_mult,
                    })
        elif (not allow_5m_taker) and bool(getattr(rt_cfg, "prediction_short_shadow_only", True)):
            # 支柱 E：5m/15m 降级为零资金影子对照组（仅记录模型 vs 市场概率对照 Brier，不花费模拟盘现金）
            shadow_seen_ids = {
                str(x.get("market_id") or "")
                for x in ((ledger.state.get("shadow_5m_open") or []) + (ledger.state.get("shadow_5m_settled") or []))
                if isinstance(x, dict)
            }
            for r in ranked_rows:
                if len(shadow_entries_now) >= 3:
                    break
                mid = str(r.get("market_id") or "")
                if not mid or mid in blocked_ids or mid in shadow_seen_ids:
                    continue
                if not r.get("is_crypto_short") or not r.get("window_started", True):
                    continue
                sec_rem = int(r.get("seconds_to_expiry") or 0)
                iv_sec = max(300, int(r.get("short_interval_sec") or 300))
                max_entry_sec = min(iv_sec - 15, 840)
                if not (40 <= sec_rem <= max_entry_sec):
                    continue
                act = str(r.get("action") or "PASS")
                if act not in {"BET_YES", "BET_NO"}:
                    continue
                if require_clob and str(r.get("book_source") or "") != "CLOB_L2":
                    skipped_no_clob += 1
                    continue
                entry_p = float(r.get("entry_price_prob") or 0.5)
                side_s = "YES" if act == "BET_YES" else "NO"
                cal_side = float(r.get("calibrated_prob_yes") or 0.5) if side_s == "YES" else float(r.get("calibrated_prob_no") or 0.5)
                mid_side = (
                    float(r.get("market_prob_yes") or entry_p)
                    if side_s == "YES"
                    else float(r.get("market_prob_no") or entry_p)
                )
                sym = str(r.get("underlying_symbol") or "").upper()
                sh_res = ledger.record_shadow_observation(
                    market_id=mid,
                    question=str(r.get("question_zh") or r.get("question") or mid),
                    side=side_s,
                    entry_prob=entry_p,
                    calibrated_prob_side=cal_side,
                    mid_market_prob_side=mid_side,
                    extra_meta={
                        "underlying_symbol": sym,
                        "end_date": r.get("end_date"),
                        "event_start_utc": r.get("event_start_utc"),
                        "outcome_yes": r.get("outcome_yes"),
                        "outcome_no": r.get("outcome_no"),
                        "short_interval_sec": iv_sec,
                        "book_source": r.get("book_source"),
                    },
                    now=ref_now,
                )
                if sh_res.get("ok"):
                    shadow_seen_ids.add(mid)
                    shadow_entries_now.append({
                        "market_id": mid,
                        "symbol": sym,
                        "side": side_s,
                        "entry_prob": entry_p,
                        "calibrated_prob_side": cal_side,
                        "net_edge_pct": float(r.get("net_edge_pct") or 0.0),
                    })

        # 5) 汇总日志与持久化状态
        with self._lock:
            self._status["enabled"] = bool(rt_cfg.prediction_auto_enabled)
            self._status["interval_sec"] = int(rt_cfg.prediction_auto_interval_sec)
            self._status["min_edge_pct"] = min_edge
            self._status["max_open_positions"] = max_open
            self._status["early_tp_prob"] = tp_prob
            self._status["alpha_mode"] = alpha_mode
            self._status["primary_focus_pillar"] = "DERIBIT_SURFACE"
            self._status["prism_mind_offline_blocked"] = True
            self._status["allow_mid_sl"] = allow_mid_sl
            self._status["daily_loss_cap_pct"] = float(rt_cfg.prediction_daily_loss_cap_pct)
            self._status["require_clob_l2"] = require_clob
            self._status["clob_health"] = clob_health
            self._status["brier_guard_status"] = str(brier_guard.get("status") or "WARMUP")
            self._status["brier_kelly_mult"] = kelly_mult
            self._status["brier_edge_penalty_pct"] = edge_penalty
            self._status["streak_guard"] = streak_guard
            self._status["online_temp"] = float(brier_guard.get("online_temp") or 1.07)
            self._status["online_pool_weight"] = float(brier_guard.get("online_pool_weight") or 0.75)
            self._status["l2_recorder"] = l2_rec_summary
            self._status["cycle_count"] = int(self._status.get("cycle_count") or 0) + 1
            self._status["auto_entries"] = int(self._status.get("auto_entries") or 0) + len(entries_now)
            self._status["early_exits"] = int(self._status.get("early_exits") or 0) + len(early_exits_now)
            self._status["auto_settlements"] = int(self._status.get("auto_settlements") or 0) + len(settled_now)
            self._status["daily_pnl_usd"] = daily_pnl
            self._status["daily_loss_halted"] = daily_halted
            self._status["last_cycle_utc"] = ts_iso
            self._status["last_error"] = ""

            for st_item in settled_now:
                pnl_s = float(st_item.get("pnl_usd") or 0.0)
                self._append_event(
                    ts_iso,
                    "SETTLE",
                    f"到期自动结算 {st_item.get('symbol', '')} {'胜' if pnl_s > 0 else '负'} {pnl_s:+.2f} USD",
                    str(st_item.get("market_id") or ""),
                )
            for ex_item in early_exits_now:
                rsn = str(ex_item.get("reason") or "")
                kind = "EARLY_TP" if ("TP" in rsn or "PROFIT_PROTECT" in rsn) else "EARLY_SL"
                self._append_event(
                    ts_iso,
                    kind,
                    f"盘中自动平仓 [{ex_item['side']}] {ex_item['pnl_usd']:+.2f} USD · {ex_item['reason']}",
                    ex_item["market_id"],
                )
            for en_item in entries_now:
                lbl = "UP" if en_item["side"] == "YES" else "DOWN"
                self._append_event(
                    ts_iso,
                    "ENTRY",
                    f"自动建仓 {en_item['symbol']} 买 {lbl} @ {en_item['entry_prob']*100:.1f}¢ · ${en_item['stake_usd']:.2f} (净Edge +{en_item['net_edge_pct']:.2f}% · {en_item['book_source']})",
                    en_item["market_id"],
                )
            if daily_halted:
                self._append_event(
                    ts_iso,
                    "HALT",
                    f"触发单日亏损熔断 ({daily_pnl:+.2f} USD <= -{max_loss_usd:.2f} USD)，已暂停新开仓",
                )
                self._status["last_summary"] = f"已触发单日亏损熔断（{daily_pnl:+.2f} USD），仅保留盯市与平仓结算"
            elif streak_guard["in_cooldown"]:
                mm_cd, ss_cd = divmod(max(0, int(streak_guard["cooldown_remaining_sec"])), 60)
                self._status["last_summary"] = (
                    f"Hawkes 连败冷静保护中（剩 {mm_cd:02d}:{ss_cd:02d} · {streak_guard['reason']}）· 暂停新开仓"
                )
            elif entries_now or early_exits_now or settled_now:
                self._status["last_summary"] = (
                    f"本轮动作：建仓 {len(entries_now)} · 提前平仓 {len(early_exits_now)} · 到期结算 {len(settled_now)}"
                )
            elif require_clob and int(scan_res.get("clob_l2_count") or 0) == 0:
                self._status["last_summary"] = (
                    f"Polymarket CLOB L2 暂不可达 · 真度铁闸已暂停自动开仓（已拦 {skipped_no_clob} 笔滞后 Gamma 快照 · 持仓 {len(ledger.state.get('positions') or [])}/{max_open}）"
                )
            elif not allow_5m_taker:
                sh_cnt = len(ledger.state.get("shadow_5m_open") or [])
                sh_add = len(shadow_entries_now)
                sh_note = f" · 影子对照+{sh_add}(待结{sh_cnt})" if (sh_add > 0 or sh_cnt > 0) else ""
                self._status["last_summary"] = (
                    f"主资金聚焦 DERIBIT_SURFACE（已屏蔽 5m/15m 与离线 PrismMind 盲开{sh_note}）· "
                    f"持仓 {len(ledger.state.get('positions') or [])}/{max_open} · CLOB: {scan_res.get('clob_l2_count', 0)}"
                )
            else:
                cd_tag = f" · 试探{probe_mult:.1f}×" if probe_mult < 0.99 else ""
                beta_tag = f" · 同向聚类拦截 {skipped_beta_cluster}" if skipped_beta_cluster > 0 else ""
                self._status["last_summary"] = (
                    f"盯盘正常 · 扫描 {len(rows)} 场 5m/15m（CLOB: {scan_res.get('clob_l2_count', 0)}）· "
                    f"持仓 {len(ledger.state.get('positions') or [])}/{max_open} · T={float(brier_guard.get('online_temp') or 1.08):.2f}{cd_tag}{beta_tag}"
                )
            self._save_status()

        return {
            "ok": True,
            "cycle_utc": ts_iso,
            "primary_focus_pillar": "DERIBIT_SURFACE",
            "prism_mind_offline_blocked": True,
            "scanned": len(rows),
            "clob_l2_count": int(scan_res.get("clob_l2_count") or 0),
            "clob_health": clob_health,
            "skipped_no_clob": skipped_no_clob,
            "skipped_beta_cluster": skipped_beta_cluster,
            "brier_guard": brier_guard,
            "streak_guard": streak_guard,
            "entries": entries_now,
            "shadow_entries": shadow_entries_now,
            "early_exits": early_exits_now,
            "settled": settled_now,
            "daily_pnl_usd": daily_pnl,
            "daily_loss_halted": daily_halted,
            "status": self.get_status(rt_cfg),
        }


_GLOBAL_RUNNER_LOCK = threading.Lock()
_GLOBAL_RUNNERS: dict[str, PredictionAutoRunner] = {}


def get_prediction_auto_runner(
    *,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
) -> PredictionAutoRunner:
    """按 runtime_config_path 维度获取线程安全的预测自治引擎单例。"""
    key = str(Path(runtime_config_path).resolve()) if runtime_config_path else "__default__"
    with _GLOBAL_RUNNER_LOCK:
        runner = _GLOBAL_RUNNERS.get(key)
        if runner is None:
            runner = PredictionAutoRunner(
                runtime_config_path=runtime_config_path,
                secrets_path=secrets_path,
            )
            _GLOBAL_RUNNERS[key] = runner
        return runner
