"""PrismQuant 全站 Zero-Click 7×24 后台全自动调度中心（AutopilotOrchestrator）。

设计原则：
- 所有 $0 零 API 费用的扫描、回测、组合套利雷达、三所费率套利、杠杆压测、CLOB 门禁演练、
  只读风控雷达与本地实验引擎全部由本调度中心后台按周期自动运行并落盘/缓存；
- 严格红线：涉及消耗付费 LLM Token 的盲测/辩论/催化复核永不自动轮询，仍保持按需手动触发；
- 单主心跳线程 + 轻量工作线程池（max_workers=2），带单任务并发互斥、异常退避与优雅停机；
- 在离线测试环境（port == 0 或 enable_background_feeds == False）下默认静默不启动，确保 pytest 零干扰。
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.dashboard.status_builder import _read_json as safe_read_json
from quant_system.engine.journal import sanitize_text
from quant_system.paths import (
    PREDICTION_ARB_SCAN_PATH,
    PREDICTION_CALIBRATION_REPORT_PATH,
    PREDICTION_DERIBIT_SCAN_PATH,
    PREDICTION_PAPER_LEDGER_PATH,
    PREDICTION_SCAN_PATH,
    PREDICTION_SLOW_LP_STATE_PATH,
    PRISM_MIND_DIR,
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


_VALID_DOMAINS: tuple[str, ...] = ("tradfi", "crypto", "prediction")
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
    if g in {"prediction", "prism_make", "prism_mind"} or g.startswith("pred"):
        return "prediction"
    return "general"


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
        memory_path: Path | None = None,
        hypothesis_registry_path: Path | None = None,
        superforecaster_arena_path: Path | None = None,
        market_narrative_arena_path: Path | None = None,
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
        self.memory_path = Path(memory_path) if memory_path else None
        self.hypothesis_registry_path = Path(hypothesis_registry_path) if hypothesis_registry_path else None
        self.superforecaster_arena_path = Path(superforecaster_arena_path) if superforecaster_arena_path else None
        self.market_narrative_arena_path = (
            Path(market_narrative_arena_path) if market_narrative_arena_path else None
        )

        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._pool: ThreadPoolExecutor | None = None
        self._jobs: dict[str, _AutopilotJob] = {}
        self._started_utc: str = ""
        self._global_paused: bool = False
        self._domain_paused: dict[str, bool] = {d: False for d in _VALID_DOMAINS}
        self._mind_auto_llm: bool = False
        self._mind_debate_use_llm: bool = False
        # 四重防烧 Token 护栏：单市场 4h 冷却 + 美股 6h 冷却 + 单日自动上限 + 连续失败自动熔断
        self._llm_market_cache: dict[str, tuple[float, float, dict[str, Any]]] = {}
        self._llm_tradfi_cache: dict[str, tuple[float, dict[str, Any]]] = {}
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
        self._manual_ctx = threading.local()
        self._recent_events: deque[dict[str, Any]] = deque(maxlen=60)
        self.prefs_path: Path = (
            Path(runtime_config_path).resolve().parent / "autopilot_prefs.json"
            if runtime_config_path
            else (PRISM_MIND_DIR / "autopilot_prefs.json")
        )

        if auto_register_defaults:
            self._register_default_jobs()
        self._load_prefs()

    def _load_prefs(self) -> None:
        if not self.prefs_path.is_file():
            return
        try:
            raw = json.loads(self.prefs_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(raw, dict):
            return
        with self._lock:
            self._mind_auto_llm = bool(raw.get("mind_auto_llm", False))
            self._mind_debate_use_llm = bool(raw.get("mind_debate_use_llm", False))
            self._global_paused = bool(raw.get("global_paused", False))
            raw_dp = raw.get("domain_paused")
            if isinstance(raw_dp, dict):
                for d in _VALID_DOMAINS:
                    if d in raw_dp:
                        self._domain_paused[d] = bool(raw_dp[d])
            paused_ids = set(str(x) for x in (raw.get("paused_jobs") or []))
            for jid, job in self._jobs.items():
                if jid in paused_ids:
                    job.enabled = False

    def _save_prefs(self) -> None:
        with self._lock:
            doc = {
                "mind_auto_llm": self._mind_auto_llm,
                "mind_debate_use_llm": self._mind_debate_use_llm,
                "global_paused": self._global_paused,
                "domain_paused": dict(self._domain_paused),
                "paused_jobs": [jid for jid, job in self._jobs.items() if not job.enabled],
                "updated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        try:
            self.prefs_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.prefs_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.prefs_path)
        except OSError:
            pass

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
        # 1) 预测市场组合套利雷达（每 90s 全腿 CLOB L2 校验 + 命中短期真套利自动模拟成套建仓）
        self.register_job(
            job_id="pred_arb_radar",
            label_cn="组合套利雷达",
            label_en="Combinatorial Arb Radar",
            interval_sec=90.0,
            initial_delay_sec=6.0,
            fn=self._job_pred_arb_radar,
            group="prediction",
        )
        # 1b) Route A 支柱一：Deribit 实时期权曲面定价与加密门槛盘自动执行（每 90s）
        self.register_job(
            job_id="pred_deribit_surface",
            label_cn="Deribit 期权曲面定价",
            label_en="Deribit Option Surface",
            interval_sec=90.0,
            initial_delay_sec=8.0,
            fn=self._job_pred_deribit_surface,
            group="prediction",
        )
        # 1c) Route A 支柱二：慢速高流动性事件盘官方 LP 双边做市（每 60s 因果撮合与 LP 奖励核算）
        self.register_job(
            job_id="pred_slow_lp_maker",
            label_cn="慢盘官方 LP 双边做市",
            label_en="Slow-Event LP Market Maker",
            interval_sec=60.0,
            initial_delay_sec=10.0,
            fn=self._job_pred_slow_lp_maker,
            group="prediction",
        )
        # 2) 5m Walk-Forward 概率校准实验室（启动 14s 首跑，此后每 15 分钟自动重算）
        self.register_job(
            job_id="pred_calibration_lab",
            label_cn="5m 校准回测实验室",
            label_en="5m Walk-Forward Lab",
            interval_sec=900.0,
            initial_delay_sec=14.0,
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
            initial_delay_sec=18.0,
            fn=self._job_crypto_omni_autopilot,
            group="crypto",
        )
        # 5) 跨三所费率套利扫描（PrismPulse，加密域下每 3 分钟）
        self.register_job(
            job_id="crypto_pulse_arb",
            label_cn="跨三所费率套利雷达",
            label_en="3-Venue Funding Arb Radar",
            interval_sec=180.0,
            initial_delay_sec=26.0,
            fn=self._job_crypto_pulse_arb,
            group="crypto",
        )
        # 6) 杠杆压力测试矩阵（加密域下每 10 分钟）
        self.register_job(
            job_id="crypto_lev_audit",
            label_cn="杠杆压力测试矩阵",
            label_en="Leverage Stress Matrix",
            interval_sec=600.0,
            initial_delay_sec=38.0,
            fn=self._job_crypto_lev_audit,
            group="crypto",
        )
        # 6b) 加密人性情绪与杠杆拥挤侦探（极低频每 4 小时，先结算再挑 1 标的、12h 去重、严控显存）
        self.register_job(
            job_id="crypto_narrative_detective",
            label_cn="加密人性情绪与杠杆拥挤侦探",
            label_en="Crypto Crowd & Narrative Detective",
            interval_sec=14400.0,
            initial_delay_sec=85.0,
            fn=self._job_crypto_narrative_detective,
            group="crypto",
            domain="crypto",
        )
        # 7) 传统金融 · 美股核心主区自动化作业（3 项，严格归属 tradfi 分区）
        self.register_job(
            job_id="tradfi_risk_radar",
            label_cn="嘉信实盘持仓风控雷达 & 期权曲面",
            label_en="Schwab Risk Radar & Vol Surface",
            interval_sec=300.0,
            initial_delay_sec=8.0,
            fn=self._job_tradfi_risk_radar,
            group="tradfi_core",
            domain="tradfi",
        )
        self.register_job(
            job_id="tradfi_dynamic_universe",
            label_cn="20 股动态选股宇宙重扫",
            label_en="20-Stock Dynamic Universe Scan",
            interval_sec=900.0,
            initial_delay_sec=16.0,
            fn=self._job_tradfi_dynamic_universe,
            group="tradfi_core",
            domain="tradfi",
        )
        self.register_job(
            job_id="tradfi_h19_watchlist",
            label_cn="H19 月度基本面+动量观察清单",
            label_en="H19 Monthly Fundamental Watchlist",
            interval_sec=1800.0,
            initial_delay_sec=28.0,
            fn=self._job_tradfi_h19_watchlist,
            group="tradfi_core",
            domain="tradfi",
        )
        # 8) 传统金融 · 美股 V5 前沿实验室 7 大全自动引擎（严格归属 tradfi 分区）
        self.register_job(
            job_id="tradfi_lab_stress",
            label_cn="黑天鹅反事实压力沙盒",
            label_en="Black-Swan Counterfactual Sandbox",
            interval_sec=600.0,
            initial_delay_sec=12.0,
            fn=self._job_tradfi_lab_stress,
            group="tradfi_lab",
            domain="tradfi",
        )
        self.register_job(
            job_id="tradfi_lab_gex",
            label_cn="期权 GEX 与左尾密度",
            label_en="Options GEX & Left-Tail Density",
            interval_sec=300.0,
            initial_delay_sec=10.0,
            fn=self._job_tradfi_lab_gex,
            group="tradfi_lab",
            domain="tradfi",
        )
        self.register_job(
            job_id="tradfi_lab_debate",
            label_cn="红蓝对抗投委会",
            label_en="Red/Blue IC Debate Committee",
            interval_sec=600.0,
            initial_delay_sec=22.0,
            fn=self._job_tradfi_lab_debate,
            group="tradfi_lab",
            domain="tradfi",
        )
        self.register_job(
            job_id="tradfi_lab_rmt",
            label_cn="RMT 黎曼测地突变检测",
            label_en="RMT Fisher-Rao Regime Shift",
            interval_sec=600.0,
            initial_delay_sec=18.0,
            fn=self._job_tradfi_lab_rmt,
            group="tradfi_lab",
            domain="tradfi",
        )
        self.register_job(
            job_id="tradfi_lab_overfit",
            label_cn="抗过拟合审计 (PBO / DSR)",
            label_en="Anti-Overfit Audit (PBO / DSR)",
            interval_sec=900.0,
            initial_delay_sec=26.0,
            fn=self._job_tradfi_lab_overfit,
            group="tradfi_lab",
            domain="tradfi",
        )
        self.register_job(
            job_id="tradfi_lab_prismflow",
            label_cn="PrismFlow 因子评估与符号进化",
            label_en="PrismFlow AST & Symbolic Evolution",
            interval_sec=900.0,
            initial_delay_sec=32.0,
            fn=self._job_tradfi_lab_prismflow,
            group="tradfi_lab",
            domain="tradfi",
        )
        self.register_job(
            job_id="tradfi_lab_hypotheses",
            label_cn="美股假设演化与衰减淘汰",
            label_en="US Equity Hypothesis Evolution",
            interval_sec=900.0,
            initial_delay_sec=36.0,
            fn=self._job_tradfi_lab_hypotheses,
            group="tradfi_lab",
            domain="tradfi",
        )
        self.register_job(
            job_id="tradfi_manifold_evolve",
            label_cn="实验数学流形与 CSEvo 每日收盘演进",
            label_en="Manifold & CSEvo Daily Close Evolution",
            interval_sec=21600.0,
            initial_delay_sec=45.0,
            fn=self._job_tradfi_manifold_evolve,
            group="tradfi_lab",
            domain="tradfi",
        )
        # 7b) 美股人性狂热与宏观叙事侦探（极低频每 6 小时，先结算再挑 1 标的、12h 去重、严控显存）
        self.register_job(
            job_id="tradfi_narrative_detective",
            label_cn="美股人性狂热与宏观叙事侦探",
            label_en="US Equity Macro & Mania Detective",
            interval_sec=21600.0,
            initial_delay_sec=65.0,
            fn=self._job_tradfi_narrative_detective,
            group="tradfi_lab",
            domain="tradfi",
        )
        # 8) PrismMake 双路 WebSocket 常驻拉起与活跃合约自动换绑（每 20s）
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
            initial_delay_sec=4.0,
            fn=self._job_prism_make_quotes_and_arb,
            group="prism_make",
        )
        # 10) PrismMake 真实 L2 快照零未来函数因果做市审计（每 5 分钟）
        self.register_job(
            job_id="prism_make_causal_backtest",
            label_cn="PrismMake 真实 L2 因果回测",
            label_en="PrismMake Causal L2 Audit",
            interval_sec=300.0,
            initial_delay_sec=12.0,
            fn=self._job_prism_make_causal_backtest,
            group="prism_make",
        )
        # 11) PrismMind 防幻觉 5-Agent 自动巡检辩论（每 90s）
        self.register_job(
            job_id="prism_mind_auto_debate",
            label_cn="PrismMind 5-Agent 自动研投",
            label_en="PrismMind 5-Agent Auto Debate",
            interval_sec=90.0,
            initial_delay_sec=8.0,
            fn=self._job_prism_mind_auto_debate,
            group="prism_mind",
        )
        # 12) PrismMind Critic 自动因果记忆沉淀与 AST 策略工坊定期体检（每 10 分钟）
        self.register_job(
            job_id="prism_mind_critic_and_forge",
            label_cn="PrismMind 记忆进化与策略体检",
            label_en="PrismMind Critic & Forge Watch",
            interval_sec=600.0,
            initial_delay_sec=20.0,
            fn=self._job_prism_mind_critic_and_forge,
            group="prism_mind",
        )
        # 13) 三市场全自动假设演化、Benchmark Zoo 对照、DSR 去水分与衰减淘汰（每 15 分钟）
        self.register_job(
            job_id="prism_mind_hypothesis_evolution",
            label_cn="三市场假设演化与衰减淘汰",
            label_en="Cross-Market Hypothesis Evolution",
            interval_sec=900.0,
            initial_delay_sec=25.0,
            fn=self._job_prism_mind_hypothesis_evolution,
            group="prism_mind",
        )
        # 14) Superforecaster 极低频慢盘多轮侦探 & 官方 Gamma Brier 赛马结算（每 4 小时，护显卡不高频抢显存）
        self.register_job(
            job_id="pred_superforecaster_arena",
            label_cn="Superforecaster 慢盘侦探与 Brier 赛马",
            label_en="Superforecaster Detective & Brier Arena",
            interval_sec=14400.0,
            initial_delay_sec=45.0,
            fn=self._job_pred_superforecaster_arena,
            group="prediction",
        )
        # 15) Research OS AI 中央科研调度闭环（美股 L3 + 加密订单流全自动 7 阶段科研巡航，每 60 分钟）
        self.register_job(
            job_id="research_os_central_cycle",
            label_cn="AI 中央科研调度闭环 (7 步全自动)",
            label_en="Research OS AI Central Dispatcher",
            interval_sec=3600.0,
            initial_delay_sec=90.0,
            fn=self._job_research_os_central_cycle,
            group="prism_mind",
        )
        # 16) Research OS 隔离模拟盘前向影跑推进（每 5 分钟推进激活中的冠军配方影盘）
        self.register_job(
            job_id="research_os_shadow_paper",
            label_cn="研究台模拟盘前向影跑 (Shadow Track)",
            label_en="Research OS Shadow Paper Track",
            interval_sec=300.0,
            initial_delay_sec=35.0,
            fn=self._job_research_os_shadow_paper,
            group="prism_mind",
        )
        # 17) DuckDB 富数据仓长期挂机自愈压缩（每 24 小时清理过期逐笔并 CHECKPOINT）
        self.register_job(
            job_id="research_os_warehouse_maintain",
            label_cn="DuckDB 富数据仓日常自愈与压缩",
            label_en="DuckDB Warehouse Maintenance",
            interval_sec=86400.0,
            initial_delay_sec=180.0,
            fn=self._job_research_os_warehouse_maintain,
            group="prism_mind",
        )

    # ---------- 后台自动化作业实现 ----------

    def _job_research_os_shadow_paper(self) -> dict[str, Any]:
        from quant_system.research_os.shadow_paper_bridge import get_shadow_paper_bridge

        base_dir = (self.runtime_config_path.parent / "research_os") if self.runtime_config_path else None
        bridge = get_shadow_paper_bridge(base_dir=base_dir)
        st = bridge.get_status()
        if not self._is_manual_trigger() and not bool(st.get("active")):
            return {"skipped": True, "summary": "模拟盘前向影跑未激活（可在研究台一键部署冠军配方）"}
        res = bridge.step_forward_paper()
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
        )
        is_crypto, _, _ = self._is_crypto_domain()
        mkt = "crypto" if is_crypto else "tradfi"
        if not self._is_manual_trigger() and not bool(disp.get_status().get("config", {}).get("auto_enabled", False)):
            return {"skipped": True, "summary": "AI 中央科研调度台未开启自动巡航（可在研究台一键开启）"}
        rep = disp.run_cycle_sync(market=mkt, trigger="autopilot_center")
        if not rep.get("ok"):
            return {"ok": False, "summary": str(rep.get("error") or "AI 中央科研调度执行跳过")}
        cta = rep.get("cta_optimization") or {}
        audit = rep.get("ai_audit") or {}
        return {
            "ok": True,
            "run_id": rep.get("run_id"),
            "summary": (
                f"[{mkt.upper()}] {audit.get('grade', 'CAUTION')} · {cta.get('selected_recipe', {}).get('label_cn', '')} · "
                f"20% OOS {cta.get('oos_return_pct', 0):+.2f}% (Sharpe {cta.get('oos_sharpe', 0):.2f})"
            ),
        }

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
        exec_ops = [
            o for o in ops
            if o.get("executable")
            and o.get("all_legs_clob_verified")
            and o.get("complete_event_verified", True)
            and (o.get("max_days_to_expiry") is None or float(o["max_days_to_expiry"]) <= 14.0)
        ]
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
            settled_arb_ids = {
                str(b.get("arb_id") or "")
                for b in (ledger.state.get("settled_arb_baskets") or [])
            }
            for o in exec_ops[:1]:
                aid = str(o.get("arb_id") or "")
                if not aid or aid in open_arb_ids or aid in settled_arb_ids:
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
                    end_date=str(o.get("end_date") or ""),
                    leg_slippage_bps=15.0,
                    extra_leg_penalty_bps=5.0,
                    min_seconds_to_expiry=600.0,
                    reject_previously_settled=True,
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

    def _job_pred_deribit_surface(self) -> dict[str, Any]:
        from quant_system.engine.runner import is_kill_switch_active
        from quant_system.prediction.deribit_options_pricer import (
            execute_deribit_surface_paper_entries,
            scan_deribit_crypto_strike_opportunities,
        )
        from quant_system.prediction.prediction_ledger import PredictionPaperLedger

        rt_cfg = load_runtime_config(self.runtime_config_path)
        scan_res = scan_deribit_crypto_strike_opportunities(
            bankroll_usd=rt_cfg.prediction_paper_capital_usd,
            min_edge_pct=max(3.5, min(float(rt_cfg.prediction_auto_min_edge_pct), 6.0)),
            kelly_fraction=rt_cfg.prediction_kelly_fraction,
            fetch_clob_depth=True,
            save_path=self.pred_deribit_path,
            persist=True,
        )
        if not scan_res.get("ok"):
            return {
                "ok": False,
                "error": "; ".join(scan_res.get("errors") or ["Deribit 期权曲面不可用"]),
                "summary": "Deribit 期权曲面暂不可用",
                "payload": scan_res,
            }

        placed: list[dict[str, Any]] = []
        alpha_mode = str(getattr(rt_cfg, "prediction_alpha_mode", "route_a_multi_alpha") or "route_a_multi_alpha").lower()
        kill_active = is_kill_switch_active(self.kill_switch_path) if self.kill_switch_path else is_kill_switch_active()
        if alpha_mode == "route_a_multi_alpha" and bool(rt_cfg.prediction_auto_enabled) and (not kill_active):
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

                auto_st = load_prediction_auto_status(cfg=rt_cfg)
                brier_mult = float(auto_st.get("brier_kelly_mult") or 1.0)
                stake_cap = min(float(rt_cfg.prediction_max_stake_usd), max(10.0, round(init_cap * 0.04, 2)))
                placed = execute_deribit_surface_paper_entries(
                    scan_res,
                    ledger,
                    max_deribit_open=max(2, min(4, int(rt_cfg.prediction_auto_max_open))),
                    max_single_stake_usd=stake_cap,
                    require_clob_l2=bool(rt_cfg.prediction_require_clob_l2),
                    brier_kelly_mult=brier_mult,
                )

        surfs = scan_res.get("surfaces") or {}
        vrp_btc = (surfs.get("BTC") or {}).get("vrp_ratio")
        vrp_tag = f" · VRP={vrp_btc:.2f}" if isinstance(vrp_btc, (int, float)) else ""
        exec_tag = f" · 自动建仓 {len(placed)}" if placed else ""
        return {
            "ok": True,
            "summary": (
                f"Deribit 曲面匹配 {scan_res.get('matched_count', 0)} 场加密门槛盘 · "
                f"可执行 {scan_res.get('actionable_count', 0)}{vrp_tag}{exec_tag}"
            ),
            "payload": {**scan_res, "auto_placed": placed},
        }

    def _job_pred_slow_lp_maker(self) -> dict[str, Any]:
        from quant_system.prediction.slow_lp_maker import step_slow_lp_paper_engine

        rt_cfg = load_runtime_config(self.runtime_config_path)
        cap = max(100.0, float(rt_cfg.prediction_paper_capital_usd or 1000.0))
        quote_notional = max(15.0, min(50.0, round(cap * 0.025, 2)))
        res = step_slow_lp_paper_engine(
            max_markets=6,
            quote_notional_usd=quote_notional,
            max_inventory_usd=round(quote_notional * 3.0, 2),
            state_path=self.pred_slow_lp_path,
            persist=True,
        )
        return {
            "ok": True,
            "summary": (
                f"慢盘 LP 活跃 {res.get('active_markets_count', 0)} 场 (双边 {res.get('two_sided_count', 0)}) · "
                f"累计成交 {res.get('total_fills', 0)} · 点差 ${float(res.get('pure_spread_pnl_usd') or 0):+.2f} · "
                f"LP奖励 ${float(res.get('lp_rewards_accrued_usd') or 0):+.4f}"
            ),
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
        """纯只读刷新加密衍生品行情矩阵（切回美股时继续保鲜，严禁在看板进程调用 Alpha-X 写账本）。"""
        vid, rt_cfg = self._resolve_crypto_autopilot_venue()
        from quant_system.crypto_derivs.omni_scanner import scan_crypto_omni_matrix
        from quant_system.prism_core.exchanges.registry import get_exchange_profile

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
                scan_crypto_omni_matrix(
                    venue=vid,
                    pool_mode=sec_pool,
                    use_llm=False,
                    limit=12,
                    runtime_config_path=self.runtime_config_path,
                    secrets_path=self.secrets_path,
                )
                refreshed_pools.append(sec_pool)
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

    def _job_crypto_pulse_arb(self) -> dict[str, Any]:
        self._resolve_crypto_autopilot_venue()
        from quant_system.dashboard.kernel_handlers import evaluate_crypto_arb_scan

        res = evaluate_crypto_arb_scan({"notional_usd": 1000.0, "allow_network": True}, default_allow_network=True)
        arb = res.get("arb") if isinstance(res.get("arb"), dict) else res
        ops = list(arb.get("opportunities") or []) if isinstance(arb, dict) else []
        opp_cnt = int(arb.get("opportunity_count") if isinstance(arb, dict) and arb.get("opportunity_count") is not None else len(ops))
        act_cnt = int(arb.get("actionable_count") or 0) if isinstance(arb, dict) else 0
        best = arb.get("best_opportunity") if isinstance(arb, dict) else None
        extra = ""
        if act_cnt > 0 and isinstance(best, dict) and best.get("symbol"):
            best_apr = float(best.get("net_apr_pct") or 0.0)
            extra = f"（可执行 {act_cnt} · 最优 {best['symbol']} {best_apr:+.1f}%/年）"
        return {
            "ok": bool(res.get("ok", True)),
            "summary": f"三所费率套利雷达已更新 · 发现 {opp_cnt} 组跨所基差{extra}",
            "payload": res,
        }

    def _job_crypto_lev_audit(self) -> dict[str, Any]:
        vid, _ = self._resolve_crypto_autopilot_venue()
        from quant_system.experimental.leverage_ruin_audit import run_leverage_ruin_audit
        from quant_system.paths import crypto_leverage_audit_path

        res = run_leverage_ruin_audit(symbol="BTCUSDT", venue=vid, save_path=crypto_leverage_audit_path(vid))
        return {
            "ok": True,
            "summary": f"{vid.upper()} BTCUSDT 杠杆压力测试矩阵已自动刷新",
            "payload": res if isinstance(res, dict) else {},
        }

    def _should_skip_tradfi(self, *, require_tradfi_venue: bool = False) -> tuple[bool, Any]:
        is_crypto, _, rt_cfg = self._is_crypto_domain()
        if require_tradfi_venue and is_crypto and not self._is_manual_trigger():
            return True, rt_cfg
        return False, rt_cfg

    def _job_tradfi_risk_radar(self) -> dict[str, Any]:
        skip, rt_cfg = self._should_skip_tradfi(require_tradfi_venue=True)
        if skip:
            return {"skipped": True, "summary": "当前处于加密通道，点击「立即执行」或切回美股即可实时拉取嘉信雷达"}
        from quant_system.paths import RISK_RADAR_PATH
        from quant_system.risk_radar import build_risk_radar_report

        from quant_system.runtime_config import is_tradfi_venue

        venue = str(rt_cfg.venue or "schwab").strip().lower()
        if not is_tradfi_venue(venue):
            venue = "schwab"
        try:
            report = build_risk_radar_report(
                include_8k=True,
                use_deepseek=False,
                save_path=self.risk_radar_path or RISK_RADAR_PATH,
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
        rep = generate_h19_watchlist_pre2025(top_k=20, save_path=save_p)
        holds = list(rep.get("holdings") or [])
        top3 = [str(h.get("symbol") or "") for h in holds[:3]]
        return {
            "ok": True,
            "summary": f"H19 观察清单已生成 · {rep.get('as_of', '-')} · {len(holds)} 只入选 · Top3: {', '.join(top3)}",
            "payload": {"as_of": rep.get("as_of"), "count": len(holds), "top3": top3},
        }

    def _job_tradfi_lab_stress(self) -> dict[str, Any]:
        skip, _ = self._should_skip_tradfi()
        if skip:
            return {"skipped": True, "summary": "当前处于加密分区，黑天鹅压力沙盒待命"}
        from quant_system.experimental.lab_service import run_lab_stress_request

        res = run_lab_stress_request(
            {"scenario": "lehman_2008", "n_paths": 800, "horizon_days": 20},
            runtime_config_path=self.runtime_config_path,
            paper_ledger_path=self.paper_ledger_path,
            risk_radar_path=self.risk_radar_path,
        )
        cvar = float(res.get("cvar_99_pct") or 0.0)
        saved = float(res.get("stop_saved_tail_pct") or 0.0)
        surv = float(res.get("survival_above_85pct_prob") or 0.0)
        return {
            "ok": True,
            "summary": f"雷曼 800 路径推演完成 · CVaR99 {cvar:+.1f}% · 止损挽回 {saved:+.1f}% · 存活率 {surv:.1f}%",
            "payload": res if isinstance(res, dict) else {},
        }

    def _job_tradfi_lab_gex(self) -> dict[str, Any]:
        skip, _ = self._should_skip_tradfi()
        if skip:
            return {"skipped": True, "summary": "当前处于加密分区，期权 GEX 与左尾密度待命"}
        from quant_system.experimental.lab_service import list_available_gex_symbols, run_lab_gex_request
        from quant_system.paths import RUNTIME

        snap_dir = Path(self.options_snapshots_dir) if self.options_snapshots_dir is not None else (RUNTIME / "options_snapshots")
        collected_now = 0
        try:
            today_dir = snap_dir / datetime.now(timezone.utc).strftime("%Y-%m-%d")
            recent_parquets = sorted(today_dir.glob("*.parquet"), key=lambda p: p.stat().st_mtime, reverse=True) if today_dir.is_dir() else []
            age_sec = (time.time() - recent_parquets[0].stat().st_mtime) if recent_parquets else 1e9
            # 盘中每 30 分钟自动通过嘉信免费只读 API 刷新一次真实 OPRA 期权链快照（喂饱美股 GEX 负伽马避险阀）
            if age_sec >= 1800.0:
                from quant_system.options.schwab_chain import DEFAULT_OPTION_WATCHLIST, collect_live_option_snapshots

                snaps = collect_live_option_snapshots(
                    DEFAULT_OPTION_WATCHLIST,
                    strike_count=24,
                    snapshot_dir=snap_dir,
                )
                collected_now = sum(1 for s in (snaps or []) if isinstance(s, dict) and not s.get("error"))
        except Exception:  # noqa: BLE001
            collected_now = 0

        syms = list_available_gex_symbols(self.options_snapshots_dir)
        sym = "SPY" if "SPY" in syms else (syms[0] if syms else "SPY")
        res = run_lab_gex_request(sym, options_snapshots_dir=self.options_snapshots_dir)
        regime = str(res.get("gamma_regime") or res.get("regime") or "NORMAL")
        spot = float(res.get("spot") or 0.0)
        flip = res.get("zero_gamma_flip") or res.get("gamma_flip_strike")
        flip_s = f"${float(flip):.1f}" if flip else "--"
        opra_tag = f" · 新采 OPRA {collected_now} 标的" if collected_now > 0 else ""
        return {
            "ok": True,
            "summary": f"{sym} GEX 已刷新 · Spot ${spot:.2f} · 翻转位 {flip_s} · 体制 {regime}{opra_tag}",
            "payload": res if isinstance(res, dict) else {},
        }

    def _consume_auto_llm_quota(self, *, count: int = 1) -> bool:
        """检查临时冷却窗口并扣减当日后台自动 LLM 配额（冷却/超限自动降级 $0 本地引擎，绝不篡改用户开关）。"""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        now_m = time.monotonic()
        with self._lock:
            if now_m < self._llm_circuit_open_until_mono:
                return False
            if self._llm_daily_day != today:
                self._llm_daily_day = today
                self._llm_daily_calls = 0
            if self._llm_daily_calls + count > self._llm_max_auto_calls_per_day:
                return False
            self._llm_daily_calls += count
            return True

    def _record_auto_llm_outcome(self, *, succeeded: bool) -> bool:
        """记录后台 LLM 调用结果；连续失败 >=3 次进入 15 分钟临时退避冷却（保留用户开关，绝不篡改持久化偏好）。"""
        tripped = False
        now_m = time.monotonic()
        with self._lock:
            if succeeded:
                self._llm_consecutive_failures = 0
                self._llm_circuit_open_until_mono = 0.0
                return False
            self._llm_consecutive_failures += 1
            if self._llm_consecutive_failures >= self._llm_max_consecutive_failures and (
                self._mind_auto_llm or self._mind_debate_use_llm
            ):
                self._llm_circuit_open_until_mono = now_m + self._llm_circuit_cooldown_sec
                self._llm_consecutive_failures = 0
                tripped = True
                mins = max(1, int(round(self._llm_circuit_cooldown_sec / 60.0)))
                self._recent_events.appendleft({
                    "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "job_id": "llm_circuit_breaker",
                    "level": "warn",
                    "message": f"云端 LLM 连续失败 3 次（如超时/限流/未配置），已临时退避冷却 {mins} 分钟并切回 $0 本地引擎（你的开关设置保持不变）",
                })
        return tripped

    def _job_tradfi_lab_debate(self) -> dict[str, Any]:
        skip, rt_cfg = self._should_skip_tradfi()
        if skip:
            return {"skipped": True, "summary": "当前处于加密分区，红蓝对抗投委会待命"}
        from quant_system.experimental.lab_service import list_available_gex_symbols, run_lab_debate_request

        syms = list_available_gex_symbols(self.options_snapshots_dir)
        sym = "NVDA" if "NVDA" in syms else (syms[0] if syms else "SPY")
        with self._lock:
            want_llm = bool(self._mind_auto_llm)
        now_m = time.monotonic()
        if want_llm:
            cached_tf = self._llm_tradfi_cache.get(sym)
            if cached_tf is not None and (now_m - cached_tf[0]) < self._llm_tradfi_cooldown_sec:
                res = cached_tf[1]
                verdict = str(res.get("verdict") or res.get("final_action") or "HOLD")
                cal_p = float(res.get("calibrated_prob") or 0.0)
                conf_pct = cal_p * 100.0 if cal_p <= 1.0 else cal_p
                scale_v = float(res.get("position_scale") or 1.0)
                return {
                    "ok": True,
                    "summary": f"{sym} 红蓝投委会 (LLM 6h缓存省流) · 裁决 {verdict} · 校准胜率 {conf_pct:.0f}% · 仓位 {scale_v:.2f}×",
                    "payload": res if isinstance(res, dict) else {},
                }
            use_llm = self._consume_auto_llm_quota(count=1)
        else:
            use_llm = False

        mode = "llm" if use_llm else "heuristic"
        res = run_lab_debate_request(
            {"symbol": sym, "mode": mode, "lang": rt_cfg.language},
            runtime_config_path=self.runtime_config_path,
            secrets_path=self.secrets_path,
            options_snapshots_dir=self.options_snapshots_dir,
            risk_radar_path=self.risk_radar_path,
            h19_watchlist_path=self.h19_watchlist_path,
        )
        if use_llm:
            llm_ok = bool(res.get("llm_used") or str(res.get("mode") or "").lower() == "llm")
            self._record_auto_llm_outcome(succeeded=llm_ok)
            if llm_ok and isinstance(res, dict):
                self._llm_tradfi_cache[sym] = (now_m, res)
        verdict = str(res.get("verdict") or res.get("final_action") or "HOLD")
        cal_p = float(res.get("calibrated_prob") or 0.0)
        conf_pct = cal_p * 100.0 if cal_p <= 1.0 else cal_p
        scale_v = float(res.get("position_scale") or 1.0)
        return {
            "ok": True,
            "summary": f"{sym} 红蓝投委会 ({'LLM' if use_llm else '$0 规则'}) · 裁决 {verdict} · 校准胜率 {conf_pct:.0f}% · 仓位 {scale_v:.2f}×",
            "payload": res if isinstance(res, dict) else {},
        }

    def _job_tradfi_lab_rmt(self) -> dict[str, Any]:
        skip, _ = self._should_skip_tradfi()
        if skip:
            return {"skipped": True, "summary": "当前处于加密分区，RMT 黎曼测地突变检测待命"}
        from quant_system.experimental.lab_service import compute_lab_rmt_snapshot

        res = compute_lab_rmt_snapshot(
            risk_radar_path=self.risk_radar_path,
            options_dir=self.options_snapshots_dir,
        )
        dist = float(res.get("fisher_rao_distance") or res.get("geodesic_distance") or 0.0)
        regime = str(res.get("regime") or res.get("state") or "NORMAL")
        return {
            "ok": True,
            "summary": f"RMT 谱去噪与黎曼测地刷新 · Fisher-Rao {dist:.3f} · 状态 {regime}",
            "payload": res if isinstance(res, dict) else {},
        }

    def _job_tradfi_lab_overfit(self) -> dict[str, Any]:
        skip, _ = self._should_skip_tradfi()
        if skip:
            return {"skipped": True, "summary": "当前处于加密分区，抗过拟合审计待命"}
        from quant_system.experimental.lab_service import run_lab_overfit_request

        res = run_lab_overfit_request(
            force_run=False,
            runtime_config_path=self.runtime_config_path,
            h19_watchlist_path=self.h19_watchlist_path,
        )
        pbo = res.get("pbo_pct")
        dsr_block = res.get("deflated_sharpe") if isinstance(res.get("deflated_sharpe"), dict) else {}
        haircut_block = res.get("haircut") if isinstance(res.get("haircut"), dict) else {}
        summary_block = res.get("summary") if isinstance(res.get("summary"), dict) else {}
        dsr = res.get("dsr_prob_pct")
        if dsr is None:
            dsr = dsr_block.get("dsr_pct")
        dsr_s = f"{float(dsr):.1f}%" if dsr is not None else "--"
        if pbo is not None:
            summary_txt = f"抗过拟合审计已刷新 · PBO {float(pbo):.1f}% · DSR {dsr_s}"
        else:
            ret_v = haircut_block.get("sharpe_retention_pct")
            plat_v = summary_block.get("avg_plateau_score")
            ret_s = f"{float(ret_v):.1f}%" if ret_v is not None else "--"
            plat_s = f"{float(plat_v):.2f}" if plat_v is not None else "--"
            summary_txt = f"抗过拟合审计已刷新 · DSR {dsr_s} · 夏普保留 {ret_s} · 高原稳健 {plat_s}"
        return {
            "ok": True,
            "summary": summary_txt,
            "payload": res if isinstance(res, dict) else {},
        }

    def _job_tradfi_lab_prismflow(self) -> dict[str, Any]:
        skip, _ = self._should_skip_tradfi()
        if skip:
            return {"skipped": True, "summary": "当前处于加密分区，PrismFlow 因子进化待命"}
        from quant_system.dashboard.kernel_handlers import (
            evaluate_tradfi_kernel_payload,
            evolve_tradfi_kernel_payload,
        )

        ev_res = evaluate_tradfi_kernel_payload({})
        evo_res = evolve_tradfi_kernel_payload({"generations": 3, "population": 12})
        evo_obj = (evo_res.get("evolution") or {}) if isinstance(evo_res, dict) else {}
        oos_ic = float(evo_obj.get("oos_mean_ic") or 0.0)
        oos_t = float(evo_obj.get("oos_ic_tstat") or 0.0)
        best_dsr = float(evo_obj.get("deflated_sharpe_prob") or 0.0)
        passed_n = int(evo_obj.get("passed_count") or 0)
        return {
            "ok": True,
            "summary": f"PrismFlow 3 代进化完成 · OOS IC {oos_ic:+.3f} (t={oos_t:.2f}) · DSR {best_dsr * 100:.0f}% · 通过 {passed_n} 因子",
            "payload": {
                "pf_eval": ev_res if isinstance(ev_res, dict) else {},
                "pf_evolve": evo_res if isinstance(evo_res, dict) else {},
            },
        }

    def _job_tradfi_lab_hypotheses(self) -> dict[str, Any]:
        skip, _ = self._should_skip_tradfi()
        if skip:
            return {"skipped": True, "summary": "当前处于加密分区，美股假设演化待命"}
        from quant_system.prism_mind.hypothesis_registry import HypothesisRegistry

        reg = HypothesisRegistry(
            path=self.hypothesis_registry_path,
            memory_path=self.memory_path,
        )
        res = reg.evolve_domain(
            "tradfi",
            allow_network=bool(self._thread is not None and self._thread.is_alive()),
            use_subprocess_sandbox=True,
        )
        snap = res.get("snapshot") or {}
        cnt = snap.get("counts") or {}
        return {
            "ok": True,
            "summary": (
                f"美股演化 {res.get('evaluated', 0)} 条假设 · "
                f"晋升 {cnt.get('PROMOTED', 0)} · 孵化 {cnt.get('INCUBATING', 0)} · "
                f"淘汰 {cnt.get('DECAYED_RETIRED', 0)}"
            ),
            "payload": snap,
        }

    def _job_tradfi_manifold_evolve(self) -> dict[str, Any]:
        skip, _ = self._should_skip_tradfi()
        if skip:
            return {"skipped": True, "summary": "当前处于加密分区，流形基因舱待命"}
        from quant_system.experimental.lab_service import refresh_manifold_genome_snapshot

        res = refresh_manifold_genome_snapshot()
        if not res.get("ok"):
            return {"ok": False, "summary": f"流形体检跳过：{res.get('error', 'unknown')}", "payload": res}
        return {
            "ok": True,
            "summary": f"流形与 CSEvo 已同步至 {res.get('last_processed_date') or '--'} · 第 {res.get('generation', 0)} 代 ({res.get('symbols_loaded', 0)} 标的)",
            "payload": res,
        }

    def _job_prism_make_ws_sync(self) -> dict[str, Any]:
        from quant_system.prediction.dual_ws_feed import get_global_dual_ws

        scan_doc = safe_read_json(self.pred_scan_path) or {}
        assets: list[str] = []
        for r in scan_doc.get("rows") or []:
            if isinstance(r, dict):
                for k in ("clob_token_yes", "clob_token_no"):
                    tid = str(r.get(k) or "").strip()
                    if tid:
                        assets.append(tid)
        ws = get_global_dual_ws(auto_start=True)
        if assets:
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
            "summary": f"自动报价 {len(quotes)} 场（双边活跃 {active_two_sided}）· 跨期套利 {len(arbs)} 组",
            "payload": {
                "quotes": quotes,
                "cross_duration_arbs": arbs,
                "updated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            },
        }

    def _job_prism_make_causal_backtest(self) -> dict[str, Any]:
        from quant_system.prediction.logit_market_maker import run_causal_maker_backtest

        res = run_causal_maker_backtest(order_size_shares=10.0, max_inventory_shares=30.0)
        return {
            "ok": True,
            "summary": (
                f"因果 L2 审计 {res.get('markets_tested', 0)} 场 ({res.get('total_raw_frames', 0)} 帧) · "
                f"纯点差 ${float(res.get('pure_spread_pnl_usd') or 0):+.2f} · 含返佣 ${float(res.get('total_pnl_with_rebate_usd') or 0):+.2f}"
            ),
            "payload": res,
        }

    def _job_prism_mind_auto_debate(self) -> dict[str, Any]:
        from quant_system.engine.runner import is_kill_switch_active
        from quant_system.prediction.prediction_ledger import PredictionPaperLedger
        from quant_system.prediction.slow_lp_maker import _SPORTS_LIVE_RE
        from quant_system.prediction.superforecaster import binary_fractional_kelly
        from quant_system.prism_mind.agents import PrismMindOrchestrator

        rt_cfg = load_runtime_config(self.runtime_config_path)
        alpha_mode = str(getattr(rt_cfg, "prediction_alpha_mode", "route_a_multi_alpha") or "route_a_multi_alpha").lower()
        scan_doc = safe_read_json(self.pred_scan_path) or {}
        scan_rows = [r for r in (scan_doc.get("rows") or []) if isinstance(r, dict)]

        # Route A 优先研投慢速宏观/事件盘（非 5m/15m 噪声）；若 scan_rows 已含非 5m 候选（如离线测试）则直接使用
        non_short_scan = [r for r in scan_rows if not r.get("is_crypto_short")]
        rows: list[dict[str, Any]] = []
        if non_short_scan:
            rows = list(non_short_scan)
        elif alpha_mode == "route_a_multi_alpha":
            # 1) 先并入已落盘的 Deribit 门槛盘候选（免额外网络）
            der_doc = safe_read_json(self.pred_deribit_path) or {}
            for dr in (der_doc.get("rows") or []):
                if isinstance(dr, dict) and dr.get("market_id"):
                    rows.append({
                        **dr,
                        "is_crypto_short": False,
                        "question_zh": f"[加密门槛] {dr.get('question', '')}",
                    })
            # 2) 再补充拉取高流动性慢速宏观事件盘（<=60d，排除 Up/Down 与体育滚球盘）
            if len(rows) < 3:
                try:
                    from quant_system.prediction.polymarket_client import PolymarketClient

                    pcli = PolymarketClient.from_runtime(secrets_path=self.secrets_path, timeout=6.0)
                    macro_raw = pcli.fetch_active_markets(
                        limit=12,
                        min_liquidity_usd=10_000.0,
                        min_volume_usd=20_000.0,
                        max_days_to_expiry=60.0,
                        max_per_event=1,
                    )
                    seen_mids = {str(x.get("market_id") or "") for x in rows}
                    for mm in macro_raw:
                        q_txt = str(mm.get("question") or "")
                        mid_s = str(mm.get("market_id") or "")
                        m_y = float(mm.get("market_prob_yes") or 0.5)
                        if (
                            not mid_s
                            or mid_s in seen_mids
                            or "up or down" in q_txt.lower()
                            or _SPORTS_LIVE_RE.search(q_txt)
                            or not (0.10 <= m_y <= 0.90)
                        ):
                            continue
                        seen_mids.add(mid_s)
                        rows.append({
                            **mm,
                            "is_crypto_short": False,
                            "calibrated_prob_yes": m_y,
                            "net_edge_pct": 0.0,
                        })
                except Exception:  # noqa: BLE001
                    pass
            if not rows:
                rows = list(scan_rows)
        else:
            rows = list(scan_rows)

        if not rows:
            return {"ok": True, "skipped": True, "summary": "暂无盘口候选，待下轮自动研投"}

        # 选取当前净优势最高（或流动性最高）的 Top 3 合约自动执行 5-Agent 防幻觉辩论
        rows.sort(
            key=lambda r: (
                abs(float(r.get("net_edge_pct") or 0.0)),
                float(r.get("liquidity_usd") or 0.0),
            ),
            reverse=True,
        )
        use_llm = bool(self._mind_auto_llm or self._mind_debate_use_llm)
        orch = PrismMindOrchestrator(
            runtime_config_path=self.runtime_config_path,
            secrets_path=self.secrets_path,
            memory_path=self.memory_path,
        )
        verdicts: list[dict[str, Any]] = []
        actionable = 0
        llm_hits = 0
        auto_executed: list[dict[str, Any]] = []

        kill_active = is_kill_switch_active(self.kill_switch_path) if self.kill_switch_path else is_kill_switch_active()
        can_auto_exec = bool(alpha_mode == "route_a_multi_alpha" and rt_cfg.prediction_auto_enabled and (not kill_active))
        ledger_obj = (
            PredictionPaperLedger(
                ledger_path=self.pred_ledger_path,
                initial_capital=rt_cfg.prediction_paper_capital_usd,
            )
            if can_auto_exec
            else None
        )
        if ledger_obj is not None:
            init_cap = max(50.0, float(ledger_obj.state.get("initial_capital_usd") or rt_cfg.prediction_paper_capital_usd or 1000.0))
            today_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            today_realized = sum(
                float(s.get("pnl_usd") or 0.0)
                for s in (ledger_obj.state.get("settled") or [])
                if str(s.get("settled_utc") or "").startswith(today_prefix)
            )
            max_loss_usd = init_cap * (float(rt_cfg.prediction_daily_loss_cap_pct) / 100.0)
            if (today_realized + float(ledger_obj.state.get("unrealized_pnl_usd") or 0.0)) <= -max_loss_usd:
                can_auto_exec = False

        now_m = time.monotonic()
        cache_hits = 0
        for r in rows[:3]:
            subj = str(r.get("question_zh") or r.get("question") or r.get("market_id") or "")
            m_p = float(r.get("market_prob_yes") or 0.5)
            q_p = float(r.get("calibrated_prob_yes") or m_p)
            mid_s = str(r.get("market_id") or "")

            # 防烧 Token 核心护栏：开启 LLM 时，同一慢速事件 4 小时内且赔率变化 <5% 直接复用缓存，绝不每 90 秒重复烧钱
            cached_entry = self._llm_market_cache.get(mid_s) if (use_llm and mid_s) else None
            if (
                cached_entry is not None
                and (now_m - cached_entry[0]) < self._llm_market_cooldown_sec
                and abs(m_p - cached_entry[1]) < 0.05
            ):
                v = dict(cached_entry[2])
                cache_hits += 1
            else:
                # 若想调云端 LLM，先检查当日自动配额与当前开关状态（防止中途熔断后继续调）
                with self._lock:
                    still_llm = bool(self._mind_auto_llm or self._mind_debate_use_llm)
                allow_cloud_this_call = bool(use_llm and still_llm and self._consume_auto_llm_quota(count=1))
                v = orch.run_debate(
                    subject=subj,
                    domain="prediction",
                    market_prob=m_p,
                    quant_prior_prob=q_p,
                    use_llm=allow_cloud_this_call,
                    fetch_news=False,
                ).to_dict()
                if allow_cloud_this_call:
                    is_llm_ok = str(v.get("engine_mode") or "").upper() == "LLM_VERIFIED"
                    self._record_auto_llm_outcome(succeeded=is_llm_ok)
                    if is_llm_ok and mid_s:
                        self._llm_market_cache[mid_s] = (now_m, m_p, dict(v))

            v["market_id"] = mid_s
            v["end_date"] = str(r.get("end_date") or "")
            v["auto_executed"] = False
            verdicts.append(v)
            act = str(v.get("action") or "HOLD")
            if act in {"BET_YES", "BET_NO"}:
                actionable += 1
            if str(v.get("engine_mode") or "").upper() == "LLM_VERIFIED":
                llm_hits += 1

            # 真正接入模拟盘自动执行：仅对非 5m 慢盘、0 幻觉、共识 >= 0.65、净优势 >= 5.0% 的高确信裁决建仓
            if (
                can_auto_exec
                and ledger_obj is not None
                and mid_s
                and (not r.get("is_crypto_short"))
                and act in {"BET_YES", "BET_NO"}
                and float(v.get("hallucination_rate") or 0.0) == 0.0
                and float(v.get("consensus_score") or 0.0) >= 0.65
                and abs(float(v.get("net_edge_pct") or 0.0)) >= 5.0
            ):
                cur_pos = list(ledger_obj.state.get("positions") or [])
                mind_open = [p for p in cur_pos if str(p.get("strategy_pillar") or "") == "PRISM_MIND_AUTO"]
                blocked = {str(p.get("market_id") or "") for p in cur_pos} | {
                    str(s.get("market_id") or "") for s in (ledger_obj.state.get("settled") or [])
                }
                if len(mind_open) < 3 and mid_s not in blocked:
                    from quant_system.prediction.auto_runner import load_prediction_auto_status
                    from quant_system.prediction.prediction_ledger import (
                        check_correlated_exposure_cap,
                        infer_underlying_symbol,
                    )

                    side_s = "YES" if act == "BET_YES" else "NO"
                    final_yes = float(v.get("final_prob_yes") or m_p)
                    cal_s = final_yes if side_s == "YES" else (1.0 - final_yes)
                    raw_ask_y = float(r.get("entry_price_prob") or r.get("best_ask_yes") or m_p)
                    raw_ask_n = float(r.get("best_ask_no") or max(0.02, 1.0 - float(r.get("best_bid_yes") or m_p)))
                    entry_p = raw_ask_y if side_s == "YES" else raw_ask_n
                    # 严守正凸性赔率走廊 [15¢, 65¢] 且净概率优势 >= 6%（彻底封堵高价区赢3次不够亏1次的负偏度陷阱）
                    if 0.15 <= entry_p <= 0.65 and cal_s >= entry_p + 0.06:
                        auto_st = load_prediction_auto_status(cfg=rt_cfg)
                        brier_mult = max(0.25, min(1.0, float(auto_st.get("brier_kelly_mult") or 1.0)))
                        kw = binary_fractional_kelly(
                            calibrated_prob=cal_s,
                            market_price=entry_p,
                            kelly_fraction=rt_cfg.prediction_kelly_fraction,
                            max_event_cap=0.04,
                        )
                        init_cap = max(50.0, float(ledger_obj.state.get("initial_capital_usd") or rt_cfg.prediction_paper_capital_usd or 1000.0))
                        stake_cap = min(float(rt_cfg.prediction_max_stake_usd), max(10.0, round(init_cap * 0.04, 2)))
                        raw_stake = round(min(stake_cap, init_cap * kw * brier_mult), 2)
                        sym = infer_underlying_symbol(subj, str(r.get("underlying_symbol") or ""))
                        corr = check_correlated_exposure_cap(
                            cur_pos,
                            underlying_symbol=sym,
                            end_date=r.get("end_date"),
                            side=side_s,
                            stake_usd=raw_stake,
                            initial_capital=init_cap,
                            max_symbol_pct=0.06,
                            min_stake_usd=2.0,
                        )
                        stake = float(corr.get("adjusted_stake_usd") or 0.0) if corr.get("ok") else 0.0
                        if stake >= 2.0:
                            placed = ledger_obj.place_paper_bet(
                                market_id=mid_s,
                                question=f"[PrismMind研投] {subj[:140]}",
                                side=side_s,
                                entry_prob=entry_p,
                                calibrated_prob_side=cal_s,
                                stake_usd=stake,
                                extra_meta={
                                    "is_crypto_short": False,
                                    "strategy_pillar": "PRISM_MIND_AUTO",
                                    "entry_mode": "PRISM_MIND_AUTO",
                                    "underlying_symbol": sym,
                                    "raw_model_prob_side": round(cal_s, 4),
                                    "mid_market_prob_side": round(m_p if side_s == "YES" else (1.0 - m_p), 4),
                                    "end_date": r.get("end_date"),
                                    "venue": "polymarket",
                                    "clob_token_yes": r.get("clob_token_yes"),
                                    "clob_token_no": r.get("clob_token_no"),
                                    "clob_token_id": r.get("clob_token_yes" if side_s == "YES" else "clob_token_no"),
                                    "book_source": str(r.get("book_source") or "CLOB_L2"),
                                    "resolution_source": "POLYMARKET_GAMMA_OFFICIAL",
                                },
                            )
                            if placed.get("ok"):
                                v["auto_executed"] = True
                                auto_executed.append({
                                    "market_id": mid_s,
                                    "side": side_s,
                                    "entry_prob": entry_p,
                                    "stake_usd": float(placed["position"]["stake_usd"]),
                                    "net_edge_pct": float(v.get("net_edge_pct") or 0.0),
                                })

        if use_llm and llm_hits > 0:
            mode_lbl = f"LLM({llm_hits}/{len(verdicts)})"
        elif use_llm:
            mode_lbl = "回退$0本地"
        else:
            mode_lbl = "$0本地"
        exec_tag = f" · 自动建仓 {len(auto_executed)}" if auto_executed else ""
        return {
            "ok": True,
            "summary": f"自动研投 Top {len(verdicts)} 候选（可执行 {actionable} · 模式 {mode_lbl} · 0幻觉{exec_tag}）",
            "payload": {
                "verdicts": verdicts,
                "latest": verdicts[0] if verdicts else None,
                "use_llm": use_llm,
                "llm_verified_count": llm_hits,
                "auto_executed": auto_executed,
                "updated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            },
        }

    def _job_prism_mind_critic_and_forge(self) -> dict[str, Any]:
        from quant_system.prism_mind.memory import EpisodicReflectionMemory
        from quant_system.prism_mind.strategy_forge import forge_and_audit_strategy

        mem = EpisodicReflectionMemory(path=self.memory_path)
        existing_ids = {r.record_id for r in mem._load_all()}
        ledger = safe_read_json(self.pred_ledger_path) or {}
        settled = list(ledger.get("settled") or [])
        added = 0
        for s in settled[-60:]:
            if not isinstance(s, dict):
                continue
            mid = str(s.get("market_id") or "").strip()
            s_utc = str(s.get("settled_utc") or s.get("brier_available_utc") or "").strip()
            if not mid or not s_utc:
                continue
            rec_id = f"pred-critic-{mid}-{s_utc}"
            if rec_id in existing_ids:
                continue
            side = str(s.get("side") or "YES").upper()
            won = s.get("expiry_outcome_won")
            if won is None:
                won = s.get("outcome_won")
            if won is None:
                continue
            outcome_yes = bool(won) if side == "YES" else (not bool(won))
            cal_side = float(s.get("calibrated_prob_side") or 0.5)
            mid_side = float(s.get("mid_market_prob_side") or s.get("entry_prob") or 0.5)
            pred_yes = cal_side if side == "YES" else (1.0 - cal_side)
            mkt_yes = mid_side if side == "YES" else (1.0 - mid_side)
            sym = str(s.get("underlying_symbol") or "").replace("USDT", "")
            mem.record_outcome(
                record_id=rec_id,
                subject=str(s.get("question") or f"{sym} {mid}")[:100],
                domain="prediction",
                decided_utc=str(s.get("opened_utc") or s_utc),
                available_utc=str(s.get("brier_available_utc") or s_utc),
                predicted_prob=pred_yes,
                market_prob=mkt_yes,
                outcome_yes=outcome_yes,
                tags=[sym, side, "auto_critic"] if sym else [side, "auto_critic"],
            )
            existing_ids.add(rec_id)
            added += 1

        forge_res = forge_and_audit_strategy("双均线动量突破 + 低波动率过滤")
        mem_sum = mem.summary(limit=15)
        return {
            "ok": True,
            "summary": (
                f"Critic 新增 {added} 条因果记忆（累计 {mem_sum.get('total_records', 0)}）· "
                f"策略工坊零未来验证={'通过' if (forge_res.get('prefix_invariance') or {}).get('passed') else '告警'}"
            ),
            "payload": {
                "critic_added": added,
                "memory_summary": mem_sum,
                "forge_audit": forge_res,
                "updated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            },
        }

    def _job_prism_mind_hypothesis_evolution(self) -> dict[str, Any]:
        from quant_system.prism_mind.hypothesis_registry import HypothesisRegistry

        reg = HypothesisRegistry(
            path=self.hypothesis_registry_path,
            memory_path=self.memory_path,
        )
        res = reg.evolve_domain(
            "all",
            allow_network=bool(self._thread is not None and self._thread.is_alive()),
            use_subprocess_sandbox=True,
        )
        snap = res.get("snapshot") or {}
        cnt = snap.get("counts") or {}
        return {
            "ok": True,
            "summary": (
                f"三市场演化 {res.get('evaluated', 0)} 条假设 · "
                f"晋升 {cnt.get('PROMOTED', 0)} · 孵化 {cnt.get('INCUBATING', 0)} · "
                f"淘汰 {cnt.get('DECAYED_RETIRED', 0)} · 违规拦截 {cnt.get('AUDIT_FAILED', 0)}"
            ),
            "payload": snap,
        }

    def _job_pred_superforecaster_arena(self) -> dict[str, Any]:
        """极低频（每 4 小时）Superforecaster 慢盘侦探与 Brier 赛马闭环：先结算、再挑 1 场新事件，严控显存。"""
        from quant_system.prism_mind.agent_tools import tool_fetch_polymarket_slow_events
        from quant_system.prism_mind.brier_arena import SuperforecasterBrierArena
        from quant_system.prism_mind.superforecaster_agent import SuperforecasterDetectiveAgent

        arena = SuperforecasterBrierArena(
            path=self.superforecaster_arena_path,
            memory_path=self.memory_path,
        )
        # 1) 先向官方 Gamma 核对并结算全部已到期赛马预测（纯 HTTP、0 显存）
        settle_res = arena.settle_open_forecasts()
        newly_settled = int(settle_res.get("newly_settled_count") or 0)

        # 2) 严格去重：跳过已在待结算池或已结算池中的 market_id
        known_ids = {
            str(x.get("market_id") or "").strip()
            for x in (arena.state.get("open_forecasts") or []) + (arena.state.get("settled_forecasts") or [])
            if str(x.get("market_id") or "").strip()
        }
        events = tool_fetch_polymarket_slow_events(limit=10)
        picked = next((e for e in events if str(e.get("market_id") or "").strip() not in known_ids), None)

        if picked is None:
            summ = arena.summary()
            return {
                "ok": True,
                "summary": (
                    f"Brier 赛马官方新结 {newly_settled} 场（待结 {summ['open_count']} / 已结 {summ['settled_count']}）· "
                    f"暂无未侦查慢盘新事件"
                ),
                "payload": {"settled": settle_res, "arena": summ, "investigated": None},
            }

        # 3) 尊重后台 LLM 开关与日配额（平时关着则 0 显存快速归档，夜间打开则自动唤醒本地 27B）
        with self._lock:
            want_llm = bool(self._mind_auto_llm)
        use_llm = bool(want_llm and self._consume_auto_llm_quota(count=1))

        agent = SuperforecasterDetectiveAgent(
            runtime_config_path=self.runtime_config_path,
            secrets_path=self.secrets_path,
            arena_path=self.superforecaster_arena_path,
            memory_path=self.memory_path,
        )
        rep = agent.investigate(
            market_id=str(picked.get("market_id") or ""),
            question=str(picked.get("question") or ""),
            market_prob=float(picked.get("market_prob_yes") or 0.5),
            description=str(picked.get("description") or ""),
            resolution_source=str(picked.get("resolution_source") or ""),
            end_date=str(picked.get("end_date") or ""),
            use_llm=use_llm,
            record_to_arena=True,
        )
        if use_llm:
            self._record_auto_llm_outcome(succeeded=(str(rep.get("engine_mode") or "") == "LLM_VERIFIED"))
            self._release_local_vram_if_ollama(keep_alive="15s")

        summ = rep.get("arena_summary") or arena.summary()
        mode_lbl = "AI/LLM" if str(rep.get("engine_mode") or "") == "LLM_VERIFIED" else "$0规则"
        return {
            "ok": True,
            "summary": (
                f"新结 {newly_settled} 场 · 侦查「{str(picked.get('question') or '')[:26]}」({mode_lbl}) "
                f"-> {rep.get('action')} ({float(rep.get('final_prob_yes') or 0.5)*100:.0f}% vs 盘口 {float(picked.get('market_prob_yes') or 0.5)*100:.0f}%) "
                f"· 赛马池 {summ.get('open_count', 0)} 待结"
            ),
            "payload": {"settled": settle_res, "investigated": rep, "arena": summ},
        }

    def _run_market_narrative_job(
        self,
        *,
        domain: str,
        default_symbols: tuple[str, ...],
        cooldown_hours: float = 12.0,
    ) -> dict[str, Any]:
        """极低频护显卡市场叙事侦探作业：先结算真实行情 -> 12h 单标的去重 -> 尊重 mind_auto_llm 开关。"""
        from quant_system.prism_mind.market_narrative_agent import MarketNarrativeRegimeAgent
        from quant_system.prism_mind.narrative_arena import MarketNarrativeArena

        arena = MarketNarrativeArena(
            path=self.market_narrative_arena_path,
            memory_path=self.memory_path,
        )
        # 1) 先用 1 秒免费 HTTP 结算全部到期真实行情记录（0 显存）
        settle_res = arena.settle_due_assessments(domain=domain)
        newly_settled = int(settle_res.get("newly_settled_count") or 0)

        # 2) 单标的 12 小时严格去重（手动强制触发时放行首个核心标的）
        manual = self._is_manual_trigger()
        picked_sym: str | None = None
        for cand in default_symbols:
            age_h = arena.last_assessment_age_hours(domain, cand)
            if manual or age_h is None or age_h >= cooldown_hours:
                picked_sym = cand
                break

        if picked_sym is None:
            summ = arena.summary(domain=domain)
            return {
                "ok": True,
                "summary": (
                    f"{domain.upper()} 新结 {newly_settled} 笔（待结 {summ['open_count']} / 已结 {summ['settled_count']}）· "
                    f"核心标的 {','.join(default_symbols)} 均在 {int(cooldown_hours)}h 冷却内"
                ),
                "payload": {"settled": settle_res, "arena": summ, "investigated": None},
            }

        # 3) 尊重后台 LLM 开关与日配额（默认关闭跑 $0 零显存；夜间打开唤醒本地 27B）
        with self._lock:
            want_llm = bool(self._mind_auto_llm)
        use_llm = bool(want_llm and self._consume_auto_llm_quota(count=1))

        agent = MarketNarrativeRegimeAgent(
            runtime_config_path=self.runtime_config_path,
            secrets_path=self.secrets_path,
            arena_path=self.market_narrative_arena_path,
            memory_path=self.memory_path,
        )
        rep = agent.investigate(
            domain=domain,
            symbol=picked_sym,
            horizon_days=5,
            use_llm=use_llm,
            record_arena=True,
        )
        if use_llm:
            self._record_auto_llm_outcome(succeeded=(str(rep.get("engine_mode") or "") == "LLM_REACT_VERIFIED"))
            self._release_local_vram_if_ollama(keep_alive="15s")

        summ = rep.get("arena_summary") or arena.summary(domain=domain)
        mode_lbl = "AI/LLM" if str(rep.get("engine_mode") or "") == "LLM_REACT_VERIFIED" else "$0规则"
        return {
            "ok": True,
            "summary": (
                f"新结 {newly_settled} 笔 · 侦查 {picked_sym} ({mode_lbl}) -> {rep.get('narrative_regime')} "
                f"(狂热 {rep.get('crowd_mania_score')}/100 · 下行风险 {float(rep.get('downside_risk_prob') or 0.5)*100:.0f}% · "
                f"仓位乘数 {float(rep.get('risk_multiplier') or 1.0)*100:.0f}%) · 待结 {summ.get('open_count', 0)}"
            ),
            "payload": {"settled": settle_res, "investigated": rep, "arena": summ},
        }

    def _release_local_vram_if_ollama(self, *, keep_alive: str = "15s") -> None:
        """后台调度器跑完本地 Ollama 推理后 15s 自动释放显存，平时静音护卡不影响游戏或办公。"""
        try:
            rt_cfg = load_runtime_config(self.runtime_config_path)
            if str(rt_cfg.llm_provider or "").strip().lower() != "ollama":
                return
            from quant_system.llm.provider_gateway import UnifiedLLMClient

            UnifiedLLMClient(cfg=rt_cfg, secrets_path=self.secrets_path).release_ollama_vram(keep_alive=keep_alive)
        except Exception:  # noqa: BLE001
            pass

    def _job_tradfi_narrative_detective(self) -> dict[str, Any]:
        return self._run_market_narrative_job(domain="tradfi", default_symbols=("SPY", "QQQ"), cooldown_hours=12.0)

    def _job_crypto_narrative_detective(self) -> dict[str, Any]:
        return self._run_market_narrative_job(domain="crypto", default_symbols=("BTCUSDT", "ETHUSDT"), cooldown_hours=12.0)

    # ---------- 调度核心与生命周期 ----------

    def pause_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return {"ok": False, "error": f"未知作业: {job_id}"}
            job.enabled = False
            msg = f"作业「{job.label_cn}」状态已更改为：已暂停"
            self._recent_events.appendleft({
                "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "job_id": job_id,
                "level": "warn",
                "message": msg,
            })
        self._save_prefs()
        return {"ok": True, "job_id": job_id, "enabled": False, "title": "调度设置已更改", "summary": msg}

    def resume_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return {"ok": False, "error": f"未知作业: {job_id}"}
            job.enabled = True
            job.next_run_mono = time.monotonic() + 1.0
            msg = f"作业「{job.label_cn}」状态已更改为：全自动运行中"
            self._recent_events.appendleft({
                "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "job_id": job_id,
                "level": "ok",
                "message": msg,
            })
        self._save_prefs()
        return {"ok": True, "job_id": job_id, "enabled": True, "title": "调度设置已更改", "summary": msg}

    def pause_domain(self, domain: str) -> dict[str, Any]:
        dom = str(domain or "").strip().lower()
        if dom not in _VALID_DOMAINS:
            return {"ok": False, "error": f"未知分区: {domain}"}
        with self._lock:
            self._domain_paused[dom] = True
            lbl = _DOMAIN_LABELS_CN.get(dom, dom)
            msg = f"「{lbl}自动化调度」已更改为：已暂停"
            self._recent_events.appendleft({
                "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "job_id": f"DOMAIN:{dom}",
                "domain": dom,
                "level": "warn",
                "message": msg,
            })
        self._save_prefs()
        return {"ok": True, "domain": dom, "domain_paused": True, "title": "调度设置已更改", "summary": msg}

    def resume_domain(self, domain: str) -> dict[str, Any]:
        dom = str(domain or "").strip().lower()
        if dom not in _VALID_DOMAINS:
            return {"ok": False, "error": f"未知分区: {domain}"}
        with self._lock:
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
        self._save_prefs()
        return {"ok": True, "domain": dom, "domain_paused": False, "title": "调度设置已更改", "summary": msg}

    def pause_all(self) -> dict[str, Any]:
        with self._lock:
            self._global_paused = True
            msg = "「全自动调度总开关」已更改为：全部暂停"
            self._recent_events.appendleft({
                "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "job_id": "ALL",
                "level": "warn",
                "message": msg,
            })
        self._save_prefs()
        return {"ok": True, "global_paused": True, "title": "调度设置已更改", "summary": msg}

    def resume_all(self) -> dict[str, Any]:
        with self._lock:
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
        self._save_prefs()
        return {"ok": True, "global_paused": False, "title": "调度设置已更改", "summary": msg}

    def set_mind_auto_llm(self, enabled: bool) -> dict[str, Any]:
        with self._lock:
            self._mind_auto_llm = bool(enabled)
            if self._mind_auto_llm:
                # 用户主动重新开启时，立即解除退避冷却并清零失败计数
                self._llm_consecutive_failures = 0
                self._llm_circuit_open_until_mono = 0.0
            msg = f"「允许后台自动调大模型」设置已更改为：{'已开启' if self._mind_auto_llm else '已关闭（使用 $0 本地引擎）'}"
            self._recent_events.appendleft({
                "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "job_id": "prism_mind_auto_debate",
                "level": "info",
                "message": msg,
            })
        self._save_prefs()
        return {"ok": True, "mind_auto_llm": self._mind_auto_llm, "title": "设置已更改", "summary": msg}

    def set_mind_debate_llm(self, enabled: bool) -> dict[str, Any]:
        with self._lock:
            self._mind_debate_use_llm = bool(enabled)
            if self._mind_debate_use_llm:
                self._llm_consecutive_failures = 0
                self._llm_circuit_open_until_mono = 0.0
            msg = f"「5-Agent 研投使用云端/Ollama 大模型」设置已更改为：{'已开启' if self._mind_debate_use_llm else '已关闭（使用 $0 本地引擎）'}"
            self._recent_events.appendleft({
                "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "job_id": "prism_mind_debate_desk",
                "level": "info",
                "message": msg,
            })
        self._save_prefs()
        return {"ok": True, "mind_debate_use_llm": self._mind_debate_use_llm, "title": "设置已更改", "summary": msg}

    def run_domain_now(self, domain: str) -> dict[str, Any]:
        """异步触发指定分区内全部已启用作业（不阻塞 HTTP，交由后台 Worker 池并发执行）。"""
        dom = str(domain or "").strip().lower()
        if dom not in _VALID_DOMAINS:
            return {"ok": False, "error": f"未知分区: {domain}"}
        now_m = time.monotonic()
        queued: list[_AutopilotJob] = []
        with self._lock:
            self._domain_paused[dom] = False
            pool = self._pool
            is_running = bool(self._thread is not None and self._thread.is_alive() and not self._stop_evt.is_set())
            for job in self._jobs.values():
                if job.domain == dom and job.enabled and not job.running:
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

    def run_job_now(self, job_id: str) -> dict[str, Any]:
        """同步执行单个已注册作业（供单元测试或手动加速触发，不受当前域守卫跳过）。"""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return {"ok": False, "error": f"未知作业: {job_id}"}
            if job.running:
                return {"ok": False, "error": f"作业 {job_id} 正在运行中"}
            job.running = True
        self._manual_ctx.manual = True
        try:
            return self._execute_job(job)
        finally:
            self._manual_ctx.manual = False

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
                    self._recent_events.appendleft({
                        "ts_utc": ts_iso,
                        "job_id": job.job_id,
                        "domain": job.domain,
                        "duration_ms": dur_ms,
                        "level": "ok",
                        "message": f"{job.label_cn}：{job.last_summary}",
                    })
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
                self._recent_events.appendleft({
                    "ts_utc": ts_iso,
                    "job_id": job.job_id,
                    "domain": job.domain,
                    "duration_ms": dur_ms,
                    "level": "err",
                    "message": f"{job.label_cn} 异常：{err_msg}",
                })
            return {"ok": False, "error": err_msg}

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_evt.clear()
            self._started_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self._pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="pq-autopilot-w")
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
                if not self._global_paused:
                    for job in self._jobs.values():
                        if (
                            job.enabled
                            and (not self._domain_paused.get(job.domain, False))
                            and (not job.running)
                            and now_m >= job.next_run_mono
                        ):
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
            "jobs": jobs_list,
            "recent_events": recent_ev,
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
    auto_start: bool = False,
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
    if auto_start:
        inst.start()
    return inst
