"""PrismQuant 全站 Zero-Click 7×24 后台全自动调度中心（AutopilotOrchestrator）。

设计原则：
- 所有 $0 零 API 费用的扫描、回测、组合套利雷达、三所费率套利、杠杆压测、CLOB 门禁演练、
  只读风控雷达与本地实验引擎全部由本调度中心后台按周期自动运行并落盘/缓存；
- 严格红线：涉及消耗付费 LLM Token 的盲测/辩论/催化复核永不自动轮询，仍保持按需手动触发；
- 单主心跳线程 + 轻量工作线程池（max_workers=2），带单任务并发互斥、异常退避与优雅停机；
- 在离线测试环境（port == 0 或 enable_background_feeds == False）下默认静默不启动，确保 pytest 零干扰。
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.engine.journal import sanitize_text
from quant_system.paths import (
    CRYPTO_OMNI_SCAN_PATH,
    PREDICTION_ARB_SCAN_PATH,
    PREDICTION_CALIBRATION_REPORT_PATH,
    PREDICTION_PAPER_LEDGER_PATH,
    PREDICTION_SCAN_PATH,
)
from quant_system.runtime_config import load_runtime_config


@dataclass
class _AutopilotJob:
    job_id: str
    label_cn: str
    label_en: str
    interval_sec: float
    initial_delay_sec: float
    fn: Callable[[], dict[str, Any]]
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

        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._pool: ThreadPoolExecutor | None = None
        self._jobs: dict[str, _AutopilotJob] = {}
        self._started_utc: str = ""

        if auto_register_defaults:
            self._register_default_jobs()

    def register_job(
        self,
        *,
        job_id: str,
        label_cn: str,
        label_en: str,
        interval_sec: float,
        initial_delay_sec: float,
        fn: Callable[[], dict[str, Any]],
    ) -> None:
        now_m = time.monotonic()
        with self._lock:
            self._jobs[job_id] = _AutopilotJob(
                job_id=job_id,
                label_cn=label_cn,
                label_en=label_en,
                interval_sec=max(5.0, float(interval_sec)),
                initial_delay_sec=max(0.0, float(initial_delay_sec)),
                fn=fn,
                next_run_mono=now_m + max(0.0, float(initial_delay_sec)),
            )

    def _is_crypto_domain(self) -> tuple[bool, str, Any]:
        rt_cfg = load_runtime_config(self.runtime_config_path)
        venue = str(rt_cfg.venue or "binance").strip().lower()
        is_crypto = venue in {"binance", "bybit", "okx"}
        return is_crypto, (venue if is_crypto else "binance"), rt_cfg

    def _register_default_jobs(self) -> None:
        # 1) 预测市场组合套利雷达（每 90s 全腿 CLOB L2 校验 + 命中真套利自动模拟成套建仓）
        self.register_job(
            job_id="pred_arb_radar",
            label_cn="组合套利雷达",
            label_en="Combinatorial Arb Radar",
            interval_sec=90.0,
            initial_delay_sec=6.0,
            fn=self._job_pred_arb_radar,
        )
        # 2) 5m Walk-Forward 概率校准实验室（启动 14s 首跑，此后每 15 分钟自动重算）
        self.register_job(
            job_id="pred_calibration_lab",
            label_cn="5m 校准回测实验室",
            label_en="5m Walk-Forward Lab",
            interval_sec=900.0,
            initial_delay_sec=14.0,
            fn=self._job_pred_calibration_lab,
        )
        # 3) CLOB 实盘 5 重门禁 & EIP-712 Maker Post-Only 演练载荷（每 60s 自动预热）
        self.register_job(
            job_id="pred_clob_preview",
            label_cn="CLOB 门禁与 EIP-712 预览",
            label_en="CLOB Gate & EIP-712 Preview",
            interval_sec=60.0,
            initial_delay_sec=4.0,
            fn=self._job_pred_clob_preview,
        )
        # 4) 加密衍生品行情矩阵 & Alpha-X 周期自动推进（加密域下每 75s）
        self.register_job(
            job_id="crypto_omni_autopilot",
            label_cn="衍生品矩阵与 Alpha-X",
            label_en="Crypto Matrix & Alpha-X",
            interval_sec=75.0,
            initial_delay_sec=18.0,
            fn=self._job_crypto_omni_autopilot,
        )
        # 5) 跨三所费率套利扫描（PrismPulse，加密域下每 3 分钟）
        self.register_job(
            job_id="crypto_pulse_arb",
            label_cn="跨三所费率套利雷达",
            label_en="3-Venue Funding Arb Radar",
            interval_sec=180.0,
            initial_delay_sec=26.0,
            fn=self._job_crypto_pulse_arb,
        )
        # 6) 杠杆压力测试矩阵（加密域下每 10 分钟）
        self.register_job(
            job_id="crypto_lev_audit",
            label_cn="杠杆压力测试矩阵",
            label_en="Leverage Stress Matrix",
            interval_sec=600.0,
            initial_delay_sec=38.0,
            fn=self._job_crypto_lev_audit,
        )
        # 7) 传统金融 $0 本地实验引擎（GEX / 压力沙盒 / 过拟合，传统域下每 10 分钟）
        self.register_job(
            job_id="tradfi_labs_zero_cost",
            label_cn="传统金融 $0 实验舱",
            label_en="TradFi Zero-Cost Labs",
            interval_sec=600.0,
            initial_delay_sec=30.0,
            fn=self._job_tradfi_labs,
        )

    # ---------- 后台自动化作业实现 ----------

    def _job_pred_arb_radar(self) -> dict[str, Any]:
        is_crypto, _, rt_cfg = self._is_crypto_domain()
        if not is_crypto:
            return {"skipped": True, "summary": "当前为传统金融域，暂跳过 Polymarket 套利雷达"}
        from quant_system.engine.runner import is_kill_switch_active
        from quant_system.prediction.combinatorial_arb import scan_combinatorial_arbitrage
        from quant_system.prediction.prediction_ledger import PredictionPaperLedger

        res = scan_combinatorial_arbitrage(
            max_events=40,
            target_stake_usd=100.0,
            fee_bps=40.0,
            fetch_clob_depth=True,
            require_clob_all_legs=True,
            save_path=self.pred_arb_path,
            persist=True,
            secrets_path=self.secrets_path,
        )
        ops = list(res.get("opportunities") or [])
        exec_ops = [o for o in ops if o.get("executable") and o.get("all_legs_clob_verified")]
        ledger = PredictionPaperLedger(
            ledger_path=self.pred_ledger_path,
            initial_capital=rt_cfg.prediction_paper_capital_usd,
        )
        settled_baskets = ledger.settle_expired_arb_baskets()
        kill_active = is_kill_switch_active(self.kill_switch_path) if self.kill_switch_path else is_kill_switch_active()
        today_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        today_realized = sum(
            float(s.get("pnl_usd") or 0.0)
            for s in (ledger.state.get("settled") or [])
            if str(s.get("settled_utc") or "").startswith(today_prefix)
        )
        init_cap = max(50.0, float(ledger.state.get("initial_capital_usd") or rt_cfg.prediction_paper_capital_usd or 1000.0))
        max_loss_usd = init_cap * (float(rt_cfg.prediction_daily_loss_cap_pct) / 100.0)
        daily_halted = bool((today_realized + float(ledger.state.get("unrealized_pnl_usd") or 0.0)) <= -max_loss_usd)

        auto_built = 0
        if exec_ops and bool(rt_cfg.prediction_auto_enabled) and (not kill_active) and (not daily_halted):
            open_arb_ids = {
                str(b.get("arb_id") or "")
                for b in (ledger.state.get("arb_baskets") or [])
                if str(b.get("status") or "OPEN") == "OPEN"
            }
            for o in exec_ops[:1]:
                aid = str(o.get("arb_id") or "")
                if not aid or aid in open_arb_ids:
                    continue
                cost_u = float(o.get("cost_per_unit") or 1.0)
                stake = min(50.0, float(o.get("capacity_usd") or 0.0) * 0.5)
                if stake < 10.0 or cost_u <= 0.05:
                    continue
                units = round(stake / cost_u, 4)
                placed = ledger.place_paper_arb_basket(
                    arb_id=aid,
                    arb_type=str(o.get("arb_type") or "COMPLETE_SET_YES"),
                    title=str(o.get("title") or aid),
                    legs=list(o.get("legs") or []),
                    bundle_units=units,
                    guaranteed_payout_per_unit=float(o.get("guaranteed_payout_per_unit") or 1.0),
                )
                if placed.get("ok"):
                    auto_built += 1
        return {
            "ok": True,
            "summary": f"已扫描 {res.get('events_scanned', 0)} 事件 · CLOB {res.get('clob_books_loaded', 0)} · 真套利 {len(exec_ops)}"
            + (f" · 自动成套 {auto_built}" if auto_built else "")
            + (f" · 到期释放 {len(settled_baskets)}" if settled_baskets else ""),
            "payload": res,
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
        """纯只读刷新加密衍生品行情矩阵（严禁在网页看板进程内未经授权调用 Alpha-X 写账本或与独立守护进程竞争）。"""
        is_crypto, vid, rt_cfg = self._is_crypto_domain()
        if not is_crypto:
            return {"skipped": True, "summary": "传统金融域跳过衍生品矩阵"}
        from quant_system.crypto_derivs.omni_scanner import scan_crypto_omni_matrix

        pool_mode = str(rt_cfg.crypto_scan_pool or "crypto_major").strip().lower()
        scan_res = scan_crypto_omni_matrix(
            venue=vid,
            pool_mode=pool_mode,
            use_llm=False,
            limit=12,
            runtime_config_path=self.runtime_config_path,
            secrets_path=self.secrets_path,
        )
        n_rows = len(scan_res.get("rows") or []) if isinstance(scan_res, dict) else 0
        return {
            "ok": True,
            "summary": f"{vid.upper()} 行情矩阵 {n_rows} 标的已只读刷新（交易执行由独立模拟/实盘进程托管）",
            "payload": {"venue": vid, "rows": n_rows, "read_only": True},
        }

    def _job_crypto_pulse_arb(self) -> dict[str, Any]:
        is_crypto, _, _ = self._is_crypto_domain()
        if not is_crypto:
            return {"skipped": True, "summary": "传统金融域跳过跨三所费率套利"}
        from quant_system.dashboard.kernel_handlers import evaluate_crypto_arb_scan

        res = evaluate_crypto_arb_scan({"notional_usd": 1000.0, "allow_network": True}, default_allow_network=True)
        ops = res.get("opportunities") or []
        return {
            "ok": bool(res.get("ok", True)),
            "summary": f"三所费率套利雷达已更新 · 发现 {len(ops)} 组跨所基差",
            "payload": res,
        }

    def _job_crypto_lev_audit(self) -> dict[str, Any]:
        is_crypto, vid, _ = self._is_crypto_domain()
        if not is_crypto:
            return {"skipped": True, "summary": "传统金融域跳过杠杆压测"}
        from quant_system.experimental.leverage_ruin_audit import run_leverage_ruin_audit
        from quant_system.paths import crypto_leverage_audit_path

        res = run_leverage_ruin_audit(symbol="BTCUSDT", save_path=crypto_leverage_audit_path(vid))
        return {
            "ok": True,
            "summary": f"{vid.upper()} BTCUSDT 杠杆压力测试矩阵已自动刷新",
            "payload": res if isinstance(res, dict) else {},
        }

    def _job_tradfi_labs(self) -> dict[str, Any]:
        is_crypto, _, _ = self._is_crypto_domain()
        if is_crypto:
            return {"skipped": True, "summary": "当前为加密域，跳过传统金融实验舱"}
        from quant_system.experimental.lab_service import run_lab_gex_request, run_lab_overfit_request

        gex = run_lab_gex_request("SPY", options_snapshots_dir=self.options_snapshots_dir)
        ov = run_lab_overfit_request(
            force_run=False,
            runtime_config_path=self.runtime_config_path,
            h19_watchlist_path=self.h19_watchlist_path,
        )
        return {
            "ok": True,
            "summary": "传统金融 $0 GEX 与抗过拟合审计已自动刷新",
            "payload": {"gex_ok": bool(gex), "overfit_ok": bool(ov)},
        }

    # ---------- 调度核心与生命周期 ----------

    def run_job_now(self, job_id: str) -> dict[str, Any]:
        """同步执行单个已注册作业（供单元测试或手动加速触发）。"""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return {"ok": False, "error": f"未知作业: {job_id}"}
            if job.running:
                return {"ok": False, "error": f"作业 {job_id} 正在运行中"}
            job.running = True
        return self._execute_job(job)

    def _execute_job(self, job: _AutopilotJob) -> dict[str, Any]:
        t0 = time.monotonic()
        ts_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        try:
            res = job.fn() or {}
            dur_ms = int((time.monotonic() - t0) * 1000)
            skipped = bool(res.get("skipped"))
            with self._lock:
                job.running = False
                job.last_run_utc = ts_iso
                job.last_duration_ms = dur_ms
                job.last_summary = sanitize_text(str(res.get("summary") or "完成"))[:160]
                job.last_error = ""
                if skipped:
                    job.skip_count += 1
                    job.next_run_mono = time.monotonic() + job.interval_sec
                else:
                    job.run_count += 1
                    job.ok_count += 1
                    job.fail_streak = 0
                    if isinstance(res.get("payload"), dict):
                        job.last_payload = res["payload"]
                    job.next_run_mono = time.monotonic() + job.interval_sec
            return {"ok": True, "skipped": skipped, "summary": job.last_summary}
        except Exception as err:  # noqa: BLE001
            dur_ms = int((time.monotonic() - t0) * 1000)
            err_msg = sanitize_text(f"{type(err).__name__}: {err}")[:160]
            with self._lock:
                job.running = False
                job.run_count += 1
                job.fail_streak += 1
                job.last_run_utc = ts_iso
                job.last_duration_ms = dur_ms
                job.last_error = err_msg
                # 失败指数退避（最多退避至 3× 周期，绝不打爆 CPU 或代理）
                backoff = min(job.interval_sec * 3.0, job.interval_sec * (1.5 ** min(job.fail_streak, 3)))
                job.next_run_mono = time.monotonic() + backoff
            return {"ok": False, "error": err_msg}

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_evt.clear()
            self._started_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pq-autopilot-w")
            self._thread = threading.Thread(
                target=self._loop,
                name="pq-autopilot-master",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop_evt.set()
        th = self._thread
        if th is not None and th.is_alive():
            th.join(timeout=2.0)
        pool = self._pool
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None

    def _loop(self) -> None:
        while not self._stop_evt.is_set():
            now_m = time.monotonic()
            due: list[_AutopilotJob] = []
            with self._lock:
                for job in self._jobs.values():
                    if (not job.running) and now_m >= job.next_run_mono:
                        job.running = True
                        due.append(job)
            pool = self._pool
            for job in due:
                if self._stop_evt.is_set() or pool is None:
                    with self._lock:
                        job.running = False
                    break
                try:
                    pool.submit(self._execute_job, job)
                except RuntimeError:
                    with self._lock:
                        job.running = False
            self._stop_evt.wait(timeout=1.5)

    def get_cached_payload(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or not isinstance(job.last_payload, dict):
                return None
            return dict(job.last_payload)

    def get_status(self) -> dict[str, Any]:
        now_m = time.monotonic()
        with self._lock:
            running_flag = bool(self._thread is not None and self._thread.is_alive() and not self._stop_evt.is_set())
            jobs_list: list[dict[str, Any]] = []
            for j in self._jobs.values():
                next_in = max(0, int(round(j.next_run_mono - now_m))) if running_flag else 0
                jobs_list.append({
                    "id": j.job_id,
                    "label_cn": j.label_cn,
                    "label_en": j.label_en,
                    "interval_sec": int(j.interval_sec),
                    "running": j.running,
                    "run_count": j.run_count,
                    "ok_count": j.ok_count,
                    "last_run_utc": j.last_run_utc,
                    "next_in_sec": next_in,
                    "last_duration_ms": j.last_duration_ms,
                    "last_summary": j.last_summary,
                    "last_error": j.last_error,
                })
        return {
            "ok": True,
            "running": running_flag,
            "started_utc": self._started_utc,
            "job_count": len(jobs_list),
            "jobs": jobs_list,
        }


_ORCH_LOCK = threading.Lock()
_ORCH_INSTANCES: dict[str, AutopilotOrchestrator] = {}


def get_autopilot_orchestrator(
    *,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    kill_switch_path: Path | None = None,
    risk_radar_path: Path | None = None,
    options_snapshots_dir: Path | None = None,
    paper_ledger_path: Path | None = None,
    h19_watchlist_path: Path | None = None,
) -> AutopilotOrchestrator:
    key = str(Path(runtime_config_path).resolve()) if runtime_config_path else "__default__"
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
        return inst
