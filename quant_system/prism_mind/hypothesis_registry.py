"""PrismMind 跨市场全自动假设生命周期注册表（HypothesisRegistry）。

吸收 HKUDS/Vibe-Trading 的核心精华（持久化假设台账），并叠加 PrismQuant 铁血红线：
1. 覆盖三大市场域：美股传统金融（tradfi）、加密衍生品（crypto）、预测市场（prediction），物理隔离互不干扰；
2. 每条假设必须依次通过：双重 AST 审计 -> 跨平台受限子进程沙盒 -> Prefix Invariance 物理零未来函数验证
   -> 60/40 Purged Walk-Forward -> Benchmark Zoo 三基准对照 -> DSR 去水分概率（计入全站累计试验数）；
3. 全自动状态机演化：
   PROPOSED -> AUDIT_FAILED (一票否决)
   PROPOSED -> INCUBATING (通过物理零未来与 OOS 门槛)
   INCUBATING -> PROMOTED (连续 OOS 跑赢基准且 DSR 达标)
   INCUBATING / PROMOTED -> DECAYED_RETIRED (样本外衰减/连续亏损自动退役，并将教训以严格因果时间戳反哺 EpisodicReflectionMemory)；
4. 100% 原子落盘（tmp -> os.replace）与线程互斥锁，绝不触碰任何实盘/模拟盘交易账本。
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.paths import HYPOTHESIS_REGISTRY_PATH
from quant_system.prism_mind.market_data_adapter import (
    VALID_DOMAINS,
    DomainMarketSpec,
    load_domain_market_spec,
    normalize_domain,
)
from quant_system.prism_mind.memory import EpisodicReflectionMemory
from quant_system.prism_mind.strategy_forge import (
    _BUILTIN_TEMPLATES,
    forge_and_audit_strategy,
)

STATUS_PROPOSED = "PROPOSED"
STATUS_INCUBATING = "INCUBATING"
STATUS_PROMOTED = "PROMOTED"
STATUS_DECAYED_RETIRED = "DECAYED_RETIRED"
STATUS_AUDIT_FAILED = "AUDIT_FAILED"

_SEED_HYPOTHESES: tuple[dict[str, str], ...] = (
    {
        "hypothesis_id": "hyp-tradfi-regime-trend",
        "domain": "tradfi",
        "symbol": "SPY",
        "title": _BUILTIN_TEMPLATES["tradfi_regime_trend"][0],
        "thesis": "美股日线长短周期趋势跟随叠加 20 日波动率回撤盾，避免高波剧震期假突破。",
        "code": _BUILTIN_TEMPLATES["tradfi_regime_trend"][1],
    },
    {
        "hypothesis_id": "hyp-tradfi-zscore-mr",
        "domain": "tradfi",
        "symbol": "QQQ",
        "title": _BUILTIN_TEMPLATES["mean_reversion"][0],
        "thesis": "美股大盘 ETF 20 日滚动 Z-Score 极端超跌均值回归，测试震荡市样本外收益。",
        "code": _BUILTIN_TEMPLATES["mean_reversion"][1],
    },
    {
        "hypothesis_id": "hyp-crypto-donchian-24h",
        "domain": "crypto",
        "symbol": "BTCUSDT",
        "title": _BUILTIN_TEMPLATES["crypto_donchian_breakout"][0],
        "thesis": "加密永续 1h 唐奇安 24 周期通道突破，扣除双边 12bps 手续费与永续资金费率。",
        "code": _BUILTIN_TEMPLATES["crypto_donchian_breakout"][1],
    },
    {
        "hypothesis_id": "hyp-crypto-mom-vol",
        "domain": "crypto",
        "symbol": "ETHUSDT",
        "title": _BUILTIN_TEMPLATES["momentum_vol"][0],
        "thesis": "加密永续双均线动量突破叠加波动率上限门控，拦截插针后的高波反转行情。",
        "code": _BUILTIN_TEMPLATES["momentum_vol"][1],
    },
    {
        "hypothesis_id": "hyp-pred-prob-drift",
        "domain": "prediction",
        "symbol": "POLY-5M-L2",
        "title": _BUILTIN_TEMPLATES["prediction_prob_drift"][0],
        "thesis": "Polymarket 真实 L2 中间价概率短周期漂移滤波，回避两端 <12% / >88% 极端赔率区。",
        "code": _BUILTIN_TEMPLATES["prediction_prob_drift"][1],
    },
    {
        "hypothesis_id": "hyp-pred-zscore-reversion",
        "domain": "prediction",
        "symbol": "POLY-5M-L2",
        "title": "预测市场二元概率过度反应均值回归（严格因果）",
        "thesis": "检测二元预测盘口短期情绪过冲（|Z|>=1.35）后的均值回归机会，检验扣费后样本外稳健性。",
        "code": _BUILTIN_TEMPLATES["mean_reversion"][1],
    },
)


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class HypothesisRecord:
    hypothesis_id: str
    domain: str
    symbol: str
    title: str
    thesis: str
    source_code: str
    status: str = STATUS_PROPOSED
    created_utc: str = ""
    updated_utc: str = ""
    eval_count: int = 0
    consecutive_oos_pass: int = 0
    consecutive_oos_fail: int = 0
    prefix_invariance_passed: bool = False
    latest_oos_return_pct: float | None = None
    latest_oos_sharpe: float | None = None
    latest_oos_max_dd_pct: float | None = None
    latest_dsr_prob: float | None = None
    beats_buy_hold: bool = False
    excess_return_vs_bh_pct: float | None = None
    bar_source: str = ""
    overfit_verdict: str = "PENDING"
    retirement_reason: str = ""
    critic_recorded: bool = False
    benchmarks: dict[str, Any] = field(default_factory=dict)
    history: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self, *, include_code: bool = False) -> dict[str, Any]:
        out: dict[str, Any] = {
            "hypothesis_id": self.hypothesis_id,
            "domain": self.domain,
            "symbol": self.symbol,
            "title": self.title,
            "thesis": self.thesis,
            "status": self.status,
            "created_utc": self.created_utc,
            "updated_utc": self.updated_utc,
            "eval_count": self.eval_count,
            "consecutive_oos_pass": self.consecutive_oos_pass,
            "consecutive_oos_fail": self.consecutive_oos_fail,
            "prefix_invariance_passed": self.prefix_invariance_passed,
            "latest_oos_return_pct": self.latest_oos_return_pct,
            "latest_oos_sharpe": self.latest_oos_sharpe,
            "latest_oos_max_dd_pct": self.latest_oos_max_dd_pct,
            "latest_dsr_prob": self.latest_dsr_prob,
            "beats_buy_hold": self.beats_buy_hold,
            "excess_return_vs_bh_pct": self.excess_return_vs_bh_pct,
            "bar_source": self.bar_source,
            "overfit_verdict": self.overfit_verdict,
            "retirement_reason": self.retirement_reason,
            "critic_recorded": self.critic_recorded,
            "benchmarks": self.benchmarks,
            "history": self.history[-12:],
        }
        if include_code:
            out["source_code"] = self.source_code
        return out

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> HypothesisRecord:
        return cls(
            hypothesis_id=str(raw.get("hypothesis_id") or ""),
            domain=normalize_domain(raw.get("domain")),
            symbol=str(raw.get("symbol") or "SPY"),
            title=str(raw.get("title") or ""),
            thesis=str(raw.get("thesis") or ""),
            source_code=str(raw.get("source_code") or ""),
            status=str(raw.get("status") or STATUS_PROPOSED),
            created_utc=str(raw.get("created_utc") or ""),
            updated_utc=str(raw.get("updated_utc") or ""),
            eval_count=int(raw.get("eval_count") or 0),
            consecutive_oos_pass=int(raw.get("consecutive_oos_pass") or 0),
            consecutive_oos_fail=int(raw.get("consecutive_oos_fail") or 0),
            prefix_invariance_passed=bool(raw.get("prefix_invariance_passed", False)),
            latest_oos_return_pct=raw.get("latest_oos_return_pct"),
            latest_oos_sharpe=raw.get("latest_oos_sharpe"),
            latest_oos_max_dd_pct=raw.get("latest_oos_max_dd_pct"),
            latest_dsr_prob=raw.get("latest_dsr_prob"),
            beats_buy_hold=bool(raw.get("beats_buy_hold", False)),
            excess_return_vs_bh_pct=raw.get("excess_return_vs_bh_pct"),
            bar_source=str(raw.get("bar_source") or ""),
            overfit_verdict=str(raw.get("overfit_verdict") or "PENDING"),
            retirement_reason=str(raw.get("retirement_reason") or ""),
            critic_recorded=bool(raw.get("critic_recorded", False)),
            benchmarks=dict(raw.get("benchmarks") or {}),
            history=list(raw.get("history") or [])[-12:],
        )


class HypothesisRegistry:
    """三市场持久化假设生命周期管理器（原子落盘 + 线程安全 + 自动晋升/衰减淘汰）。"""

    _FILE_LOCK = threading.Lock()

    def __init__(
        self,
        *,
        path: Path | None = None,
        memory_path: Path | None = None,
        seed_defaults: bool = True,
    ) -> None:
        self.path = Path(path) if path else HYPOTHESIS_REGISTRY_PATH
        self.memory_path = Path(memory_path) if memory_path else None
        self._records: dict[str, HypothesisRecord] = {}
        self._total_trials_by_domain: dict[str, int] = {d: 0 for d in VALID_DOMAINS}
        self._last_evolution_utc: str = ""
        self._load()
        if seed_defaults and not self._records:
            self._seed_defaults()

    def _load(self) -> None:
        with self._FILE_LOCK:
            if not self.path.is_file():
                return
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return
            if not isinstance(raw, dict):
                return
            self._last_evolution_utc = str(raw.get("last_evolution_utc") or "")
            trials = raw.get("total_trials_by_domain") or {}
            for d in VALID_DOMAINS:
                self._total_trials_by_domain[d] = int(trials.get(d) or 0)
            for item in raw.get("hypotheses") or []:
                if isinstance(item, dict) and item.get("hypothesis_id"):
                    rec = HypothesisRecord.from_dict(item)
                    self._records[rec.hypothesis_id] = rec

    def _save(self) -> None:
        with self._FILE_LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            doc = {
                "schema_version": 1,
                "last_evolution_utc": self._last_evolution_utc,
                "total_trials_by_domain": dict(self._total_trials_by_domain),
                "hypotheses": [r.to_dict(include_code=True) for r in self._records.values()],
            }
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)

    def _seed_defaults(self) -> None:
        now = _now_utc_iso()
        for item in _SEED_HYPOTHESES:
            hid = item["hypothesis_id"]
            if hid in self._records:
                continue
            self._records[hid] = HypothesisRecord(
                hypothesis_id=hid,
                domain=item["domain"],
                symbol=item["symbol"],
                title=item["title"],
                thesis=item["thesis"],
                source_code=item["code"],
                status=STATUS_PROPOSED,
                created_utc=now,
                updated_utc=now,
            )
        self._save()

    def propose(
        self,
        *,
        domain: str,
        title: str = "",
        prompt: str = "",
        custom_code: str | None = None,
        symbol: str | None = None,
        evaluate_now: bool = True,
        allow_network: bool = False,
        use_subprocess_sandbox: bool = True,
        bars_override: list[dict[str, float]] | None = None,
    ) -> dict[str, Any]:
        """提出一条新假设，可选立即走隔离沙盒与零未来函数审计入库。"""
        dom = normalize_domain(domain)
        from quant_system.prism_mind.strategy_forge import resolve_strategy_template

        if custom_code and str(custom_code).strip():
            resolved_title = str(title or prompt or f"{dom.upper()} 自定义假设").strip()[:80]
            code = str(custom_code).strip()
        else:
            tpl_title, code = resolve_strategy_template(prompt or title, domain=dom)
            resolved_title = str(title or tpl_title).strip()[:80]

        now = _now_utc_iso()
        digest = hashlib.sha256(f"{dom}|{resolved_title}|{code}|{now}".encode("utf-8")).hexdigest()[:10]
        hid = f"hyp-{dom}-{digest}"
        default_sym = {"tradfi": "SPY", "crypto": "BTCUSDT", "prediction": "POLY-5M-L2"}[dom]
        rec = HypothesisRecord(
            hypothesis_id=hid,
            domain=dom,
            symbol=str(symbol or default_sym).upper(),
            title=resolved_title,
            thesis=str(prompt or resolved_title).strip()[:200],
            source_code=code,
            status=STATUS_PROPOSED,
            created_utc=now,
            updated_utc=now,
        )
        self._records[hid] = rec
        audit_res: dict[str, Any] | None = None
        if evaluate_now:
            spec = load_domain_market_spec(dom, symbol=rec.symbol, allow_network=allow_network)
            if bars_override:
                spec = DomainMarketSpec(
                    domain=spec.domain,
                    symbol=spec.symbol,
                    bar_source="custom_bars_override",
                    bars=list(bars_override),
                    fee_bps_roundtrip=spec.fee_bps_roundtrip,
                    funding_bps_per_bar=spec.funding_bps_per_bar,
                    periods_per_year=spec.periods_per_year,
                    purge_gap=spec.purge_gap,
                )
            audit_res = self._evaluate_record(rec, spec, use_subprocess_sandbox=use_subprocess_sandbox)
        self._save()
        return {
            "ok": True,
            "hypothesis": rec.to_dict(include_code=False),
            "audit": audit_res,
        }

    def _record_retirement_lesson(self, rec: HypothesisRecord, *, as_of_utc: str) -> None:
        """假设因样本外衰减退役时，以严格因果时间戳将教训反哺进 EpisodicReflectionMemory。"""
        if rec.critic_recorded:
            return
        try:
            mem = EpisodicReflectionMemory(path=self.memory_path)
            mem_domain = "equity" if rec.domain == "tradfi" else rec.domain
            mem.record_outcome(
                record_id=f"hyp-retire-{rec.hypothesis_id}-{rec.eval_count}",
                subject=f"[{rec.domain.upper()}] {rec.title} ({rec.symbol})",
                domain=mem_domain,
                decided_utc=rec.created_utc or as_of_utc,
                available_utc=as_of_utc,
                predicted_prob=0.62,
                market_prob=0.50,
                outcome_yes=False,
                lesson=f"假设 {rec.hypothesis_id} 样本外衰减自动退役：{rec.retirement_reason}（OOS Sharpe={rec.latest_oos_sharpe}, DSR={rec.latest_dsr_prob}）。",
                tags=[rec.domain, rec.symbol, "hypothesis_retired"],
            )
            rec.critic_recorded = True
        except Exception:  # noqa: BLE001
            pass

    def _evaluate_record(
        self,
        rec: HypothesisRecord,
        spec: DomainMarketSpec,
        *,
        use_subprocess_sandbox: bool = True,
    ) -> dict[str, Any]:
        """对单条假设执行全套零未来函数 + 隔离沙盒 + Benchmark Zoo + DSR 审计并推进状态机。"""
        now = _now_utc_iso()
        self._total_trials_by_domain[rec.domain] = int(self._total_trials_by_domain.get(rec.domain) or 0) + 1
        trials_n = max(1, self._total_trials_by_domain[rec.domain])

        res = forge_and_audit_strategy(
            prompt=rec.title,
            custom_code=rec.source_code,
            bars=spec.bars,
            domain=rec.domain,
            purge_gap=spec.purge_gap,
            fee_bps_roundtrip=spec.fee_bps_roundtrip,
            funding_bps_per_bar=spec.funding_bps_per_bar,
            periods_per_year=spec.periods_per_year,
            total_trials=trials_n,
            use_subprocess_sandbox=use_subprocess_sandbox,
        )

        rec.eval_count += 1
        rec.updated_utc = now
        rec.bar_source = spec.bar_source
        rec.overfit_verdict = str(res.get("overfit_verdict") or "UNKNOWN")

        # 一票否决：AST 违规 / 沙盒报错超时 / Prefix Invariance 未来函数捕获
        if not res.get("ok"):
            rec.prefix_invariance_passed = False
            rec.status = STATUS_AUDIT_FAILED
            rec.retirement_reason = f"审计一票否决：{res.get('stage_failed')} ({rec.overfit_verdict})"
            rec.consecutive_oos_pass = 0
            rec.consecutive_oos_fail += 1
            rec.history.append({
                "ts_utc": now,
                "status": rec.status,
                "verdict": rec.overfit_verdict,
                "bar_source": spec.bar_source,
            })
            return res

        wf = res.get("walk_forward") or {}
        oos = wf.get("out_of_sample_40pct") or {}
        bench = res.get("benchmarks") or {}

        oos_ret = float(oos.get("total_return_pct") or 0.0)
        oos_sr = float(oos.get("sharpe") or 0.0)
        oos_dd = float(oos.get("max_drawdown_pct") or 0.0)
        oos_trades = int(oos.get("trades") or 0)
        dsr_p = float(res.get("dsr_prob") or 0.0)
        beats_bh = bool(bench.get("beats_buy_hold", False))
        excess_bh = float(bench.get("excess_return_vs_bh_pct") or 0.0)

        rec.prefix_invariance_passed = bool((res.get("prefix_invariance") or {}).get("passed", False))
        rec.latest_oos_return_pct = oos_ret
        rec.latest_oos_sharpe = oos_sr
        rec.latest_oos_max_dd_pct = oos_dd
        rec.latest_dsr_prob = dsr_p
        rec.beats_buy_hold = beats_bh
        rec.excess_return_vs_bh_pct = excess_bh
        rec.benchmarks = {
            "buy_and_hold_pct": (bench.get("buy_and_hold") or {}).get("total_return_pct"),
            "ema_trend_pct": (bench.get("ema_trend_20_60") or {}).get("total_return_pct"),
            "vol_mom_pct": (bench.get("vol_target_mom") or {}).get("total_return_pct"),
            "excess_sharpe_vs_best": bench.get("excess_sharpe_vs_best_bench"),
        }

        # 严格抗过拟合生命周期状态转移
        is_strong_pass = (
            rec.prefix_invariance_passed
            and oos_trades >= 2
            and oos_sr >= 0.35
            and dsr_p >= 0.55
            and oos_dd > -25.0
        )
        is_clear_decay = (
            oos_sr < 0.0
            or oos_dd <= -30.0
            or (rec.overfit_verdict in {"RED_OVERFIT_DECAY", "RED_OOS_NEGATIVE"})
        )

        if is_strong_pass:
            rec.consecutive_oos_pass += 1
            rec.consecutive_oos_fail = 0
            rec.retirement_reason = ""
            if rec.consecutive_oos_pass >= 2 and (beats_bh or oos_sr >= 0.8) and dsr_p >= 0.65:
                rec.status = STATUS_PROMOTED
            else:
                rec.status = STATUS_INCUBATING
        elif is_clear_decay:
            rec.consecutive_oos_fail += 1
            rec.consecutive_oos_pass = 0
            if rec.consecutive_oos_fail >= 2 or rec.overfit_verdict == "RED_OVERFIT_DECAY":
                rec.status = STATUS_DECAYED_RETIRED
                rec.retirement_reason = (
                    f"连续 {rec.consecutive_oos_fail} 轮样本外衰减 (OOS {oos_ret:+.2f}%, SR {oos_sr:.2f}, DSR {dsr_p:.2f})"
                )
                self._record_retirement_lesson(rec, as_of_utc=now)
            else:
                rec.status = STATUS_INCUBATING
        else:
            rec.consecutive_oos_pass = 0
            rec.status = STATUS_INCUBATING

        rec.history.append({
            "ts_utc": now,
            "status": rec.status,
            "oos_ret": oos_ret,
            "oos_sr": oos_sr,
            "dsr": dsr_p,
            "beats_bh": beats_bh,
            "verdict": rec.overfit_verdict,
        })
        rec.history = rec.history[-12:]
        return res

    def evolve_domain(
        self,
        domain: str = "all",
        *,
        allow_network: bool = False,
        use_subprocess_sandbox: bool = True,
        bars_by_domain: dict[str, list[dict[str, float]]] | None = None,
        include_retired: bool = False,
    ) -> dict[str, Any]:
        """对指定市场域（或全部三大市场域）运行一轮全自动假设演化、晋升与衰减淘汰。"""
        targets = VALID_DOMAINS if str(domain).strip().lower() == "all" else (normalize_domain(domain),)
        spec_cache: dict[tuple[str, str], DomainMarketSpec] = {}
        evaluated = 0
        promoted = 0
        retired = 0
        failed = 0

        for rec in list(self._records.values()):
            if rec.domain not in targets:
                continue
            if rec.status == STATUS_AUDIT_FAILED:
                continue
            if rec.status == STATUS_DECAYED_RETIRED and not include_retired:
                continue

            cache_key = (rec.domain, rec.symbol)
            spec = spec_cache.get(cache_key)
            if spec is None:
                spec = load_domain_market_spec(rec.domain, symbol=rec.symbol, allow_network=allow_network)
                if bars_by_domain and rec.domain in bars_by_domain:
                    spec = DomainMarketSpec(
                        domain=spec.domain,
                        symbol=spec.symbol,
                        bar_source="custom_bars_override",
                        bars=list(bars_by_domain[rec.domain]),
                        fee_bps_roundtrip=spec.fee_bps_roundtrip,
                        funding_bps_per_bar=spec.funding_bps_per_bar,
                        periods_per_year=spec.periods_per_year,
                        purge_gap=spec.purge_gap,
                    )
                spec_cache[cache_key] = spec

            self._evaluate_record(rec, spec, use_subprocess_sandbox=use_subprocess_sandbox)
            evaluated += 1
            if rec.status == STATUS_PROMOTED:
                promoted += 1
            elif rec.status == STATUS_DECAYED_RETIRED:
                retired += 1
            elif rec.status == STATUS_AUDIT_FAILED:
                failed += 1

        self._last_evolution_utc = _now_utc_iso()
        self._save()
        return {
            "ok": True,
            "domains": list(targets),
            "evaluated": evaluated,
            "promoted": promoted,
            "retired": retired,
            "audit_failed": failed,
            "last_evolution_utc": self._last_evolution_utc,
            "snapshot": self.snapshot(domain=domain),
        }

    def snapshot(self, *, domain: str = "all") -> dict[str, Any]:
        dom_filter = str(domain or "all").strip().lower()
        norm_dom = None if dom_filter == "all" else normalize_domain(dom_filter)

        items: list[dict[str, Any]] = []
        counts = {
            STATUS_PROMOTED: 0,
            STATUS_INCUBATING: 0,
            STATUS_PROPOSED: 0,
            STATUS_DECAYED_RETIRED: 0,
            STATUS_AUDIT_FAILED: 0,
        }
        for rec in self._records.values():
            if norm_dom is not None and rec.domain != norm_dom:
                continue
            counts[rec.status] = counts.get(rec.status, 0) + 1
            items.append(rec.to_dict(include_code=False))

        rank_order = {
            STATUS_PROMOTED: 0,
            STATUS_INCUBATING: 1,
            STATUS_PROPOSED: 2,
            STATUS_DECAYED_RETIRED: 3,
            STATUS_AUDIT_FAILED: 4,
        }
        items.sort(
            key=lambda x: (
                rank_order.get(str(x.get("status")), 9),
                -(float(x.get("latest_dsr_prob") or 0.0)),
                -(float(x.get("latest_oos_sharpe") or -9.0)),
            )
        )
        return {
            "ok": True,
            "domain": norm_dom or "all",
            "total": len(items),
            "counts": counts,
            "total_trials_by_domain": dict(self._total_trials_by_domain),
            "last_evolution_utc": self._last_evolution_utc,
            "hypotheses": items,
        }
