"""PrismMind 因果情景反思记忆库（Causal Episodic Reflection Memory）。

零未来函数铁律：
- 每条记忆必须记录 `available_utc`（该事件真正到期/结果揭晓的 UTC 时间）；
- `query(..., as_of_utc=T)` 物理过滤掉所有 `available_utc > T` 的未来记忆，
  确保任何历史回测或前向研投都不可能偷看到未来结算教训。
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.paths import RUNTIME
from quant_system.prism_mind.schemas import EpisodicRecord

DEFAULT_MEMORY_PATH = RUNTIME / "prism_mind" / "episodic_memory.jsonl"
_TOKEN_RE = re.compile(r"[a-zA-Z0-9\u4e00-\u9fff]{2,}")


def _parse_iso(ts: str | None) -> datetime | None:
    s = str(ts or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _tokenize(text: str) -> set[str]:
    return {m.lower() for m in _TOKEN_RE.findall(str(text or ""))}


class EpisodicReflectionMemory:
    """持久化 JSONL 因果情景记忆库（线程安全只追加 + 严格时点过滤）。"""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or DEFAULT_MEMORY_PATH

    def _load_all(self) -> list[EpisodicRecord]:
        if not self.path.is_file():
            return []
        out: list[EpisodicRecord] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                raw = json.loads(line)
                out.append(EpisodicRecord(
                    record_id=str(raw.get("record_id") or ""),
                    subject=str(raw.get("subject") or ""),
                    domain=str(raw.get("domain") or "prediction"),
                    decided_utc=str(raw.get("decided_utc") or ""),
                    available_utc=str(raw.get("available_utc") or ""),
                    predicted_prob=float(raw.get("predicted_prob") or 0.5),
                    market_prob=float(raw.get("market_prob") or 0.5),
                    outcome_yes=bool(raw.get("outcome_yes")),
                    model_brier=float(raw.get("model_brier") or 0.25),
                    market_brier=float(raw.get("market_brier") or 0.25),
                    lesson=str(raw.get("lesson") or ""),
                    tags=list(raw.get("tags") or []),
                ))
            except Exception:  # noqa: BLE001
                continue
        return out

    def record_outcome(
        self,
        *,
        record_id: str,
        subject: str,
        domain: str,
        decided_utc: str,
        available_utc: str,
        predicted_prob: float,
        market_prob: float,
        outcome_yes: bool,
        lesson: str = "",
        tags: list[str] | None = None,
    ) -> EpisodicRecord:
        y = 1.0 if outcome_yes else 0.0
        p_mod = max(0.01, min(0.99, float(predicted_prob)))
        p_mkt = max(0.01, min(0.99, float(market_prob)))
        b_mod = round((p_mod - y) ** 2, 4)
        b_mkt = round((p_mkt - y) ** 2, 4)
        if not lesson:
            delta_b = b_mod - b_mkt
            if delta_b <= -0.02:
                lesson = f"模型显著跑赢市场 (Brier {b_mod:.3f} vs {b_mkt:.3f})，同类证据结构具备正期望。"
            elif delta_b >= 0.03:
                bias = "过度乐观" if p_mod > y else "过度悲观"
                lesson = f"模型输给市场 (Brier {b_mod:.3f} vs {b_mkt:.3f})，存在{bias}偏差，同类事件需收紧置信度并加大市场共识权重。"
            else:
                lesson = f"模型与市场接近 (Brier {b_mod:.3f} vs {b_mkt:.3f})，应仅在更大扣费净优势下出手。"

        rec = EpisodicRecord(
            record_id=str(record_id),
            subject=str(subject),
            domain=str(domain or "prediction"),
            decided_utc=str(decided_utc),
            available_utc=str(available_utc),
            predicted_prob=round(p_mod, 4),
            market_prob=round(p_mkt, 4),
            outcome_yes=bool(outcome_yes),
            model_brier=b_mod,
            market_brier=b_mkt,
            lesson=lesson,
            tags=list(tags or []),
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec.to_dict(), ensure_ascii=False) + "\n")
        return rec

    def query(
        self,
        subject: str,
        *,
        domain: str | None = None,
        as_of_utc: str | None = None,
        limit: int = 5,
    ) -> list[EpisodicRecord]:
        """严格因果检索：仅返回 available_utc <= as_of_utc 的历史结算反思，绝对防未来函数。"""
        cutoff = _parse_iso(as_of_utc) or datetime.now(timezone.utc)
        q_tokens = _tokenize(subject)
        records = self._load_all()
        scored: list[tuple[float, EpisodicRecord]] = []

        for r in records:
            avail_dt = _parse_iso(r.available_utc)
            if avail_dt is None or avail_dt > cutoff:
                # 严格因果闸门：未来结算或无时间戳的记忆一律物理屏蔽
                continue
            if domain and r.domain != domain:
                continue
            r_tokens = _tokenize(r.subject + " " + " ".join(r.tags))
            overlap = len(q_tokens & r_tokens) / max(1, len(q_tokens | r_tokens)) if q_tokens else 0.0
            # Brier 误差大的历史教训赋予更高提醒权重
            mistake_bonus = min(0.35, max(0.0, r.model_brier - r.market_brier) * 2.0)
            score = overlap + mistake_bonus
            scored.append((score, r))

        scored.sort(key=lambda pair: (pair[0], pair[1].available_utc), reverse=True)
        return [r for _, r in scored[: max(1, int(limit))]]

    def summary(self, *, as_of_utc: str | None = None, limit: int = 20) -> dict[str, Any]:
        cutoff = _parse_iso(as_of_utc) or datetime.now(timezone.utc)
        valid: list[EpisodicRecord] = []
        for r in self._load_all():
            dt = _parse_iso(r.available_utc)
            if dt is not None and dt <= cutoff:
                valid.append(r)
        n = len(valid)
        avg_mod = round(sum(r.model_brier for r in valid) / n, 4) if n else None
        avg_mkt = round(sum(r.market_brier for r in valid) / n, 4) if n else None
        return {
            "total_records": n,
            "avg_model_brier": avg_mod,
            "avg_market_brier": avg_mkt,
            "outperforming_market": bool(avg_mod is not None and avg_mkt is not None and avg_mod < avg_mkt),
            "recent": [r.to_dict() for r in valid[-limit:][::-1]],
        }

    def archive_and_clear(self, *, tag: str = "reset") -> Path | None:
        """将当前情景记忆库归档至同级 archive/ 目录并清空活动文件（用于模拟盘重置防旧污点污染）。"""
        if not self.path.is_file():
            return None
        try:
            raw = self.path.read_text(encoding="utf-8")
        except OSError:
            return None
        if not raw.strip():
            return None
        ts_tag = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        arch_dir = self.path.parent / "archive"
        arch_dir.mkdir(parents=True, exist_ok=True)
        safe_tag = re.sub(r"[^a-zA-Z0-9_-]", "_", str(tag or "reset"))[:24]
        arch_path = arch_dir / f"{self.path.stem}_{safe_tag}_{ts_tag}{self.path.suffix}"
        arch_path.write_text(raw, encoding="utf-8")
        self.path.write_text("", encoding="utf-8")
        return arch_path
