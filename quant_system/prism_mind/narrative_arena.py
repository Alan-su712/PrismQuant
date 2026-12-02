"""美股 & 加密货币人性叙事侦探事后真实行情验真账本（MarketNarrativeArena）。

设计目标（科学证伪，拒绝拍脑袋）：
1. 每次美股（TradFi）或加密（Crypto）叙事侦探输出体制判定与下行风险概率（downside_risk_prob）时，
   自动冻结当时的客观收盘价 entry_price、人性狂热评分 crowd_mania_score 与评估窗口 horizon_days（默认 5 天）；
2. 窗口到期后自动向免费零密钥 Yahoo Finance（美股）或 Binance Spot Klines（加密）核对真实收盘价与
   窗口内最大不利回撤，客观判定下行/风险事件是否真实发生；
3. 计算分域（tradfi / crypto）与全局的预警命中率、Agent Brier 分数、基准 Brier（0.25）及 Brier Skill Score；
4. 每次结算自动把复盘教训（特别是“误报泡沫踏空”或“漏报暴跌接飞刀”）写入对应域的 EpisodicReflectionMemory。
"""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.paths import MARKET_NARRATIVE_ARENA_PATH
from quant_system.prism_mind.memory import EpisodicReflectionMemory

_HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) PrismQuant-NarrativeArena/0.10",
    "Accept": "application/json, */*",
}


def _now_utc_dt() -> datetime:
    return datetime.now(timezone.utc)


def _now_utc_iso() -> str:
    return _now_utc_dt().isoformat(timespec="seconds")


def _parse_iso(ts: str | None) -> datetime | None:
    raw = str(ts or "").strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _default_fetch_json(url: str, timeout: float = 10.0) -> Any:
    from quant_system.venues.base import open_url_live

    req = urllib.request.Request(url, headers=_HTTP_HEADERS)
    with open_url_live(req, timeout=timeout) as resp:
        return json.loads(resp.read(2 * 1024 * 1024).decode("utf-8", errors="ignore"))


def _default_price_resolver(
    domain: str,
    symbol: str,
    decided_utc: str,
    horizon_days: int,
) -> dict[str, Any]:
    """零密钥查询美股（Yahoo Finance）或加密（Binance Spot）在评估窗口内的真实收盘价轨迹。"""
    dom = str(domain or "").strip().lower()
    sym = str(symbol or "").strip().upper()
    start_dt = _parse_iso(decided_utc)
    if not sym or start_dt is None:
        return {"resolved": False}
    due_dt = start_dt + timedelta(days=max(1, int(horizon_days)))
    if _now_utc_dt() < due_dt:
        return {"resolved": False}

    try:
        if dom == "crypto":
            start_ms = int(start_dt.timestamp() * 1000)
            url = (
                "https://api.binance.com/api/v3/klines"
                f"?symbol={urllib.parse.quote(sym)}&interval=1d&startTime={start_ms}&limit={max(10, int(horizon_days) + 5)}"
            )
            rows = _default_fetch_json(url)
            if not isinstance(rows, list) or len(rows) < 2:
                return {"resolved": False}
            now_ms = int(_now_utc_dt().timestamp() * 1000)
            closed_closes: list[float] = []
            for r in rows:
                if not isinstance(r, list) or len(r) < 7:
                    continue
                close_time_ms = int(r[6])
                px = float(r[4])
                if close_time_ms <= now_ms and px > 0:
                    closed_closes.append(px)
            if not closed_closes:
                return {"resolved": False}
            idx = min(len(closed_closes) - 1, max(0, int(horizon_days) - 1))
            window_px = closed_closes[: idx + 1]
            return {
                "resolved": True,
                "exit_price": round(window_px[-1], 4),
                "min_close_in_window": round(min(window_px), 4),
                "max_close_in_window": round(max(window_px), 4),
                "source": "binance_spot_daily",
            }

        # TradFi: Yahoo Finance v8 chart
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range=1mo&interval=1d"
        doc = _default_fetch_json(url)
        res = ((doc or {}).get("chart") or {}).get("result") or []
        if not res:
            return {"resolved": False}
        timestamps = res[0].get("timestamp") or []
        quotes = ((res[0].get("indicators") or {}).get("quote") or [{}])[0]
        closes = quotes.get("close") or []
        window_px = [
            float(c)
            for ts_i, c in zip(timestamps, closes)
            if c is not None and float(c) > 0 and datetime.fromtimestamp(int(ts_i), tz=timezone.utc) >= start_dt
        ]
        if not window_px:
            return {"resolved": False}
        return {
            "resolved": True,
            "exit_price": round(window_px[-1], 4),
            "min_close_in_window": round(min(window_px), 4),
            "max_close_in_window": round(max(window_px), 4),
            "source": "yahoo_finance_daily",
        }
    except Exception:  # noqa: BLE001
        return {"resolved": False}


class MarketNarrativeArena:
    """美股 & 加密货币人性叙事侦探赛马验真账本（原子持久化 + 分域错题反哺）。"""

    def __init__(
        self,
        *,
        path: Path | None = None,
        memory_path: Path | None = None,
    ) -> None:
        self.path = Path(path) if path is not None else MARKET_NARRATIVE_ARENA_PATH
        self.memory_path = memory_path
        self.state = self._load()

    def _load(self) -> dict[str, Any]:
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    raw.setdefault("open_assessments", [])
                    raw.setdefault("settled_assessments", [])
                    raw.setdefault("latest_reports", {})
                    return raw
            except (OSError, json.JSONDecodeError):
                pass
        return {
            "version": 1,
            "updated_utc": _now_utc_iso(),
            "open_assessments": [],
            "settled_assessments": [],
            "latest_reports": {},
        }

    def _save(self) -> None:
        self.state["updated_utc"] = _now_utc_iso()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def record_assessment(self, report: dict[str, Any]) -> dict[str, Any]:
        """登记一次美股/加密人性叙事侦查结果，并刷新对应域最新看板快照。"""
        dom = str(report.get("domain") or "tradfi").strip().lower()
        if dom not in {"tradfi", "crypto"}:
            dom = "tradfi"
        sym = str(report.get("symbol") or ("SPY" if dom == "tradfi" else "BTCUSDT")).strip().upper()
        decided = str(report.get("decided_utc") or _now_utc_iso())
        horizon_days = max(1, min(30, int(report.get("horizon_days") or 5)))
        start_dt = _parse_iso(decided) or _now_utc_dt()
        due_utc = (start_dt + timedelta(days=horizon_days)).isoformat(timespec="seconds")

        entry_px = report.get("entry_price")
        entry_val = round(float(entry_px), 4) if (entry_px is not None and float(entry_px) > 0) else None
        aid = f"mn_{dom}_{sym}_{decided.replace(':', '').replace('-', '')[:15]}"

        rec = {
            "assessment_id": aid,
            "domain": dom,
            "symbol": sym,
            "decided_utc": decided,
            "due_utc": due_utc,
            "horizon_days": horizon_days,
            "entry_price": entry_val,
            "narrative_regime": str(report.get("narrative_regime") or "RATIONAL_RANGE"),
            "crowd_mania_score": int(report.get("crowd_mania_score") or 50),
            "downside_risk_prob": round(float(report.get("downside_risk_prob") or 0.5), 4),
            "risk_multiplier": round(float(report.get("risk_multiplier") or 1.0), 3),
            "pairs_cap_suggestion": round(float(report.get("pairs_cap_suggestion") or 0.5), 3),
            "hallucination_rate": round(float(report.get("hallucination_rate") or 0.0), 4),
            "engine_mode": str(report.get("engine_mode") or "DETERMINISTIC_LOCAL"),
            "tool_calls_used": int(report.get("tool_calls_used") or 0),
            "invalidation_trigger": str(report.get("invalidation_trigger") or "")[:180],
            "headline_zh": str(report.get("headline_zh") or "")[:200],
        }

        open_list = list(self.state.get("open_assessments") or [])
        # 同 (domain, symbol) 在同一天内若重复侦查，保留较新报告且保留首笔入场锚点价避免事后改价
        day_prefix = decided[:10]
        existing = next(
            (
                x
                for x in open_list
                if str(x.get("domain") or "") == dom
                and str(x.get("symbol") or "") == sym
                and str(x.get("decided_utc") or "")[:10] == day_prefix
            ),
            None,
        )
        if existing is not None:
            if existing.get("entry_price") is not None:
                rec["entry_price"] = existing["entry_price"]
            rec["first_decided_utc"] = existing.get("first_decided_utc") or existing.get("decided_utc")
            open_list = [x for x in open_list if x is not existing]

        open_list.insert(0, rec)
        self.state["open_assessments"] = open_list[:80]

        # 保存完整最新侦探报告（供看板秒开回显，不阻塞加载）
        latest = dict(self.state.get("latest_reports") or {})
        latest[dom] = {
            "domain": dom,
            "symbol": sym,
            "decided_utc": decided,
            "due_utc": due_utc,
            "horizon_days": horizon_days,
            "entry_price": entry_val,
            "narrative_regime": rec["narrative_regime"],
            "crowd_mania_score": rec["crowd_mania_score"],
            "crowd_emotion_label": str(report.get("crowd_emotion_label") or ""),
            "downside_risk_prob": rec["downside_risk_prob"],
            "risk_multiplier": rec["risk_multiplier"],
            "pairs_cap_suggestion": rec["pairs_cap_suggestion"],
            "hallucination_rate": rec["hallucination_rate"],
            "engine_mode": rec["engine_mode"],
            "tool_calls_used": rec["tool_calls_used"],
            "invalidation_trigger": rec["invalidation_trigger"],
            "headline_zh": rec["headline_zh"],
            "macro_snapshot": report.get("macro_snapshot") or {},
            "sub_questions": list(report.get("sub_questions") or [])[:4],
            "research_trace": list(report.get("research_trace") or [])[:12],
            "bull_opinion": report.get("bull_opinion") or {},
            "skeptic_opinion": report.get("skeptic_opinion") or {},
            "bl_views": report.get("bl_views") or {},
        }
        self.state["latest_reports"] = latest
        self._save()
        return rec

    def last_assessment_age_hours(self, domain: str, symbol: str, *, now_utc: datetime | None = None) -> float | None:
        """查询同一 (domain, symbol) 最近一次侦查距今小时数（用于中央调度器 12h 严格去重）。"""
        dom = str(domain or "").strip().lower()
        sym = str(symbol or "").strip().upper()
        now_dt = now_utc or _now_utc_dt()
        candidates = list(self.state.get("open_assessments") or []) + list(self.state.get("settled_assessments") or [])
        best_dt: datetime | None = None
        for item in candidates:
            if str(item.get("domain") or "").lower() != dom or str(item.get("symbol") or "").upper() != sym:
                continue
            dt = _parse_iso(str(item.get("decided_utc") or ""))
            if dt is not None and (best_dt is None or dt > best_dt):
                best_dt = dt
        if best_dt is None:
            return None
        return max(0.0, (now_dt - best_dt).total_seconds() / 3600.0)

    def settle_due_assessments(
        self,
        *,
        domain: str = "all",
        price_resolver: Callable[[str, str, str, int], dict[str, Any]] | None = None,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """核对已到期的美股/加密侦查记录，用真实行情结算 Brier 分数并反哺分域错题本。"""
        dom_filter = str(domain or "all").strip().lower()
        resolver = price_resolver or _default_price_resolver
        now_dt = now_utc or _now_utc_dt()
        now_iso = now_dt.isoformat(timespec="seconds")

        open_list = list(self.state.get("open_assessments") or [])
        settled_list = list(self.state.get("settled_assessments") or [])
        remaining: list[dict[str, Any]] = []
        newly_settled: list[dict[str, Any]] = []
        mem = EpisodicReflectionMemory(path=self.memory_path)

        for item in open_list:
            item_dom = str(item.get("domain") or "tradfi").lower()
            if dom_filter in {"tradfi", "crypto"} and item_dom != dom_filter:
                remaining.append(item)
                continue

            entry_px = item.get("entry_price")
            due_dt = _parse_iso(str(item.get("due_utc") or ""))
            if entry_px is None or float(entry_px) <= 0 or (due_dt is not None and now_dt < due_dt):
                remaining.append(item)
                continue

            sym = str(item.get("symbol") or "").upper()
            decided = str(item.get("decided_utc") or "")
            h_days = int(item.get("horizon_days") or 5)
            try:
                res = resolver(item_dom, sym, decided, h_days) or {}
            except Exception:  # noqa: BLE001
                remaining.append(item)
                continue

            if not res.get("resolved") or res.get("exit_price") is None:
                remaining.append(item)
                continue

            exit_px = float(res["exit_price"])
            min_px = float(res.get("min_close_in_window") or exit_px)
            ret_pct = ((exit_px / float(entry_px)) - 1.0) * 100.0
            max_dd_pct = ((min_px / float(entry_px)) - 1.0) * 100.0

            # 风险事件定义：美股窗口下跌 >=1.5% 或最大回撤 <=-2.5%；加密窗口下跌 >=4.0% 或最大回撤 <=-6.0%
            drop_th = -1.5 if item_dom == "tradfi" else -4.0
            dd_th = -2.5 if item_dom == "tradfi" else -6.0
            risk_occurred = bool(ret_pct <= drop_th or max_dd_pct <= dd_th)

            y = 1.0 if risk_occurred else 0.0
            p_agent = max(0.05, min(0.95, float(item.get("downside_risk_prob") or 0.5)))
            p_base = 0.50
            b_agent = round((p_agent - y) ** 2, 5)
            b_base = round((p_base - y) ** 2, 5)
            b_gain = round(b_base - b_agent, 5)
            direction_hit = bool((p_agent >= 0.5 and risk_occurred) or (p_agent < 0.5 and not risk_occurred))

            settled_rec = {
                **item,
                "settled_utc": now_iso,
                "exit_price": round(exit_px, 4),
                "realized_return_pct": round(ret_pct, 2),
                "max_adverse_move_pct": round(max_dd_pct, 2),
                "risk_event_occurred": risk_occurred,
                "agent_brier": b_agent,
                "baseline_brier": b_base,
                "brier_gain": b_gain,
                "direction_hit": direction_hit,
                "price_source": str(res.get("source") or "real_market_close"),
            }
            settled_list.insert(0, settled_rec)
            newly_settled.append(settled_rec)

            # 反哺对应市场域的因果错题本
            reg = str(item.get("narrative_regime") or "RATIONAL_RANGE")
            if direction_hit:
                lesson = (
                    f"{sym} 叙事体制 {reg} 预警命中：5日收益 {ret_pct:+.2f}%（最大不利 {max_dd_pct:+.2f}%），"
                    f"Brier {b_agent:.3f} 优于基准 {b_base:.3f}。"
                )
            elif p_agent >= 0.5 and not risk_occurred:
                lesson = (
                    f"{sym} 误报风险（原判 {reg} 下行概率 {p_agent*100:.0f}%，实际 {ret_pct:+.2f}%）："
                    "警惕在顺风趋势中过早把高波动/高关注度误判为见顶泡沫。"
                )
            else:
                lesson = (
                    f"{sym} 漏报回撤风险（原判 {reg} 下行概率 {p_agent*100:.0f}%，实际 {ret_pct:+.2f}% / 最大不利 {max_dd_pct:+.2f}%）："
                    "警惕情绪狂热或宏观裂痕初期盲目乐观导致接飞刀。"
                )
            try:
                mem.record_outcome(
                    record_id=str(item.get("assessment_id") or f"mn_{item_dom}_{sym}"),
                    subject=f"{sym} {reg} 市场叙事与人性体制",
                    domain=item_dom,
                    decided_utc=decided,
                    available_utc=now_iso,
                    predicted_prob=p_agent,
                    market_prob=p_base,
                    outcome_yes=risk_occurred,
                    lesson=lesson,
                )
            except Exception:  # noqa: BLE001
                pass

        self.state["open_assessments"] = remaining[:80]
        self.state["settled_assessments"] = settled_list[:200]
        self._save()
        return {
            "ok": True,
            "domain": dom_filter,
            "newly_settled_count": len(newly_settled),
            "newly_settled": newly_settled,
            "summary": self.summary(domain=dom_filter),
        }

    def _stats_for(self, open_rows: list[dict[str, Any]], settled_rows: list[dict[str, Any]]) -> dict[str, Any]:
        n_s = len(settled_rows)
        if n_s > 0:
            avg_agent = sum(float(x.get("agent_brier") or 0.25) for x in settled_rows) / n_s
            avg_base = sum(float(x.get("baseline_brier") or 0.25) for x in settled_rows) / n_s
            hits = sum(1 for x in settled_rows if x.get("direction_hit"))
            hit_rate = (hits / n_s) * 100.0
            skill = ((avg_base - avg_agent) / max(1e-6, avg_base)) * 100.0
            verdict = (
                "OUTPERFORMING_BASELINE"
                if skill > 3.0
                else ("UNDERPERFORMING_BASELINE" if skill < -3.0 else "NECK_AND_NECK")
            )
        else:
            avg_agent = None
            avg_base = None
            hit_rate = None
            skill = None
            verdict = "INSUFFICIENT_SETTLED_SAMPLES"

        return {
            "open_count": len(open_rows),
            "settled_count": n_s,
            "avg_agent_brier": round(avg_agent, 4) if avg_agent is not None else None,
            "avg_baseline_brier": round(avg_base, 4) if avg_base is not None else None,
            "brier_skill_vs_baseline_pct": round(skill, 2) if skill is not None else None,
            "direction_hit_rate_pct": round(hit_rate, 1) if hit_rate is not None else None,
            "arena_verdict": verdict,
        }

    def summary(self, *, domain: str = "all") -> dict[str, Any]:
        dom = str(domain or "all").strip().lower()
        all_open = list(self.state.get("open_assessments") or [])
        all_settled = list(self.state.get("settled_assessments") or [])
        latest = dict(self.state.get("latest_reports") or {})

        by_domain: dict[str, Any] = {}
        for d in ("tradfi", "crypto"):
            d_open = [x for x in all_open if str(x.get("domain") or "").lower() == d]
            d_settled = [x for x in all_settled if str(x.get("domain") or "").lower() == d]
            by_domain[d] = {
                **self._stats_for(d_open, d_settled),
                "latest_report": latest.get(d),
                "open_assessments": d_open[:10],
                "settled_assessments": d_settled[:10],
            }

        if dom in {"tradfi", "crypto"}:
            scoped_open = [x for x in all_open if str(x.get("domain") or "").lower() == dom]
            scoped_settled = [x for x in all_settled if str(x.get("domain") or "").lower() == dom]
        else:
            scoped_open = all_open
            scoped_settled = all_settled

        return {
            "ok": True,
            "domain": dom,
            "updated_utc": str(self.state.get("updated_utc") or ""),
            **self._stats_for(scoped_open, scoped_settled),
            "by_domain": by_domain,
            "latest_reports": latest,
            "open_assessments": scoped_open[:12],
            "settled_assessments": scoped_settled[:12],
        }
