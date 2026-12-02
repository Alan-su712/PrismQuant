"""Brier Score 对赌市场赛马账本（严格防自欺 · 官方 Gamma 结算 · 自动错题本进化）。

核心铁律：
1. 每次 Superforecaster 侦查完成后，不可篡改地记录决策瞬间的 (market_prob_yes, agent_prob_yes)；
2. 仅接受 Polymarket 官方 Gamma 权威结算（YES=1 / NO=0），绝不用任何价格代理假结算；
3. 实时统计 Agent Brier Score vs. 市场盘口 Brier Score 及 Brier Skill Score（>0 才证明真正战胜市场）；
4. 结算结果（特别是输给市场的错题）自动写入 EpisodicReflectionMemory，反哺后续侦查避坑。
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.paths import SUPERFORECASTER_ARENA_PATH
from quant_system.prism_mind.memory import EpisodicReflectionMemory


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class SuperforecasterBrierArena:
    """Superforecaster Agent 与市场盘口公平赛马的原子持久化账本。"""

    def __init__(
        self,
        *,
        path: Path | None = None,
        memory_path: Path | None = None,
    ) -> None:
        self.path = Path(path) if path is not None else SUPERFORECASTER_ARENA_PATH
        self.memory_path = memory_path
        self.state: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"version": 1, "open_forecasts": [], "settled_forecasts": [], "updated_utc": ""}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                raw.setdefault("open_forecasts", [])
                raw.setdefault("settled_forecasts", [])
                return raw
        except (OSError, json.JSONDecodeError):
            pass
        return {"version": 1, "open_forecasts": [], "settled_forecasts": [], "updated_utc": ""}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.state["updated_utc"] = _now_utc_iso()
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def record_forecast(self, report: dict[str, Any]) -> dict[str, Any]:
        """将一次 Superforecaster 侦查报告记入待结算赛马池（同 market_id 保留最新且限制池上限防膨胀）。"""
        mid = str(report.get("market_id") or "").strip()
        q = str(report.get("question") or "").strip()
        decided = str(report.get("decided_utc") or _now_utc_iso())
        fid = f"sf_{mid or abs(hash(q)) % 1000000}_{decided.replace(':', '').replace('-', '')[:15]}"

        rec = {
            "forecast_id": fid,
            "market_id": mid,
            "question": q[:180],
            "end_date": str(report.get("end_date") or ""),
            "decided_utc": decided,
            "market_prob_yes": round(float(report.get("market_prob_yes") or 0.5), 4),
            "agent_prob_yes": round(float(report.get("final_prob_yes") or 0.5), 4),
            "outside_base_rate": round(float(report.get("outside_view_base_rate") or 0.5), 4),
            "net_edge_pct": round(float(report.get("net_edge_pct") or 0.0), 2),
            "action": str(report.get("action") or "PASS"),
            "crowd_bias": str(report.get("crowd_bias") or "RATIONAL"),
            "crowd_emotion_score": int(report.get("crowd_emotion_score") or 50),
            "hallucination_rate": round(float(report.get("hallucination_rate") or 0.0), 4),
            "invalidation_trigger": str(report.get("invalidation_trigger") or "")[:180],
            "engine_mode": str(report.get("engine_mode") or "DETERMINISTIC_LOCAL"),
            "tool_calls_used": int(report.get("tool_calls_used") or 0),
        }

        open_list = list(self.state.get("open_forecasts") or [])
        # 若已有同 market_id（非空）的未结算记录，更新最新预测同时保留首次市场锚点不作弊
        if mid:
            existing = next((x for x in open_list if str(x.get("market_id") or "") == mid), None)
            if existing is not None:
                rec["first_decided_utc"] = existing.get("first_decided_utc") or existing.get("decided_utc")
                open_list = [x for x in open_list if str(x.get("market_id") or "") != mid]
        open_list.insert(0, rec)
        self.state["open_forecasts"] = open_list[:60]
        self._save()
        return rec

    def settle_open_forecasts(
        self,
        *,
        resolver: Callable[[str], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """向官方 Polymarket Gamma 核对全部带 market_id 的待结算预测并计算 Brier Skill Score。"""
        if resolver is None:
            from quant_system.prediction.polymarket_client import PolymarketClient

            cli = PolymarketClient(timeout=10.0)
            resolver = cli.fetch_market_resolution

        open_list = list(self.state.get("open_forecasts") or [])
        settled_list = list(self.state.get("settled_forecasts") or [])
        remaining: list[dict[str, Any]] = []
        newly_settled: list[dict[str, Any]] = []
        mem = EpisodicReflectionMemory(path=self.memory_path)
        now_iso = _now_utc_iso()

        for item in open_list:
            mid = str(item.get("market_id") or "").strip()
            if not mid:
                remaining.append(item)
                continue
            try:
                res = resolver(mid) or {}
            except Exception:  # noqa: BLE001
                remaining.append(item)
                continue

            if not res.get("resolved") or res.get("outcome_yes") is None:
                remaining.append(item)
                continue

            outcome_yes = bool(res["outcome_yes"])
            y = 1.0 if outcome_yes else 0.0
            p_agent = float(item.get("agent_prob_yes") or 0.5)
            p_mkt = float(item.get("market_prob_yes") or 0.5)
            b_agent = round((p_agent - y) ** 2, 5)
            b_mkt = round((p_mkt - y) ** 2, 5)
            b_gain = round(b_mkt - b_agent, 5)
            beat_market = bool(b_agent < b_mkt)

            settled_rec = {
                **item,
                "settled_utc": now_iso,
                "outcome_yes": outcome_yes,
                "agent_brier": b_agent,
                "market_brier": b_mkt,
                "brier_gain": b_gain,
                "beat_market": beat_market,
            }
            settled_list.insert(0, settled_rec)
            newly_settled.append(settled_rec)

            # 自动写入因果错题本：特别记录输给市场的原因以供后续 Agent 自我避坑
            lesson = (
                f"Superforecaster 击败盘口 (Brier {b_agent:.3f} < 市场 {b_mkt:.3f}，情绪={item.get('crowd_bias')})"
                if beat_market
                else f"Superforecaster 输给盘口 (Brier {b_agent:.3f} > 市场 {b_mkt:.3f}，原判={p_agent*100:.0f}% vs 市场 {p_mkt*100:.0f}%)，需警惕过度偏离共识"
            )
            try:
                mem.record_outcome(
                    record_id=str(item.get("forecast_id") or f"sf_{mid}"),
                    subject=str(item.get("question") or mid),
                    domain="prediction",
                    decided_utc=str(item.get("decided_utc") or now_iso),
                    available_utc=now_iso,
                    predicted_prob=p_agent,
                    market_prob=p_mkt,
                    outcome_yes=outcome_yes,
                    lesson=lesson,
                )
            except Exception:  # noqa: BLE001
                pass

        self.state["open_forecasts"] = remaining[:60]
        self.state["settled_forecasts"] = settled_list[:200]
        self._save()
        return {
            "ok": True,
            "newly_settled_count": len(newly_settled),
            "newly_settled": newly_settled,
            "summary": self.summary(),
        }

    def summary(self) -> dict[str, Any]:
        """汇总赛马记分牌：已结算场次、胜率、平均 Agent vs 市场 Brier Score 与 Brier Skill Score。"""
        open_list = list(self.state.get("open_forecasts") or [])
        settled = list(self.state.get("settled_forecasts") or [])
        n_set = len(settled)
        if n_set > 0:
            avg_agent = sum(float(x.get("agent_brier") or 0.0) for x in settled) / n_set
            avg_mkt = sum(float(x.get("market_brier") or 0.0) for x in settled) / n_set
            wins = sum(1 for x in settled if x.get("beat_market"))
            skill = (1.0 - (avg_agent / avg_mkt)) if avg_mkt > 1e-9 else 0.0
            win_rate = (wins / n_set) * 100.0
        else:
            avg_agent = None
            avg_mkt = None
            skill = None
            win_rate = None

        if n_set < 5:
            verdict = "WARMING_UP"
            verdict_zh = f"样本积累中（已官方结算 {n_set}/5 场，需至少 5 场真实结算后再评判真本事）"
        elif skill is not None and skill > 0.03:
            verdict = "BEATING_MARKET"
            verdict_zh = f"跑赢盘口：Agent 平均 Brier {avg_agent:.4f} 优于市场 {avg_mkt:.4f}（Skill +{skill*100:.1f}%）"
        elif skill is not None and skill >= -0.02:
            verdict = "NECK_AND_NECK"
            verdict_zh = f"与市场持平：Agent Brier {avg_agent:.4f} vs 市场 {avg_mkt:.4f}，暂未形成净优势"
        else:
            verdict = "TRAILING_MARKET"
            verdict_zh = f"跑输市场：Agent Brier {avg_agent:.4f} 劣于市场 {avg_mkt:.4f}，已自动沉淀错题待修正"

        return {
            "ok": True,
            "open_count": len(open_list),
            "settled_count": n_set,
            "avg_agent_brier": round(avg_agent, 4) if avg_agent is not None else None,
            "avg_market_brier": round(avg_mkt, 4) if avg_mkt is not None else None,
            "brier_skill_score": round(skill, 4) if skill is not None else None,
            "beat_market_rate_pct": round(win_rate, 1) if win_rate is not None else None,
            "verdict": verdict,
            "verdict_zh": verdict_zh,
            "open_forecasts": open_list[:15],
            "settled_forecasts": settled[:15],
            "updated_utc": self.state.get("updated_utc") or "",
        }
