"""L3 离线本地知识库 AI 研究流水线（Knowledge Vault -> 四重防过拟合绞肉机 -> HypothesisRegistry）。

核心思路（结合 Anson Tan 10分钟研究自动化 + PrismQuant 铁血防自欺）：
1. 用户把研报段落、推特思路或交易笔记存进本地知识库目录（Markdown/TXT）；
2. 流水线自动解析笔记，生成因果候选策略代码，并强制送入四重绞肉机：
   (1) AST 安全审计 -> (2) Prefix Invariance 物理零未来证明 ->
   (3) Purged Walk-Forward + Benchmark Zoo + DSR 多重检验惩罚 ->
   (4) 50ms-2000ms 延迟敏感度衰减压测（一票否决伪高频）；
3. 审计结果自动登记至 HypothesisRegistry，被淘汰的假设自动将死因写入 EpisodicReflectionMemory，
   既实现高速研究迭代，又彻底杜绝“10 分钟量产过拟合假曲线”。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.industrial.regime_gate import DEFAULT_KNOWLEDGE_VAULT_DIR, ensure_knowledge_vault


def _slugify_filename(title: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff_-]+", "_", str(title or "").strip()).strip("_")
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    prefix = (cleaned[:36] or "research_note")
    return f"{ts}_{prefix}.md"


def _infer_domain_from_text(text: str, explicit_domain: str | None = None) -> str:
    if explicit_domain and str(explicit_domain).strip().lower() in {"tradfi", "crypto", "prediction"}:
        return str(explicit_domain).strip().lower()
    low = str(text or "").lower()
    if any(k in low for k in ("polymarket", "预测市场", "clob", "twap", "event", "lp")):
        return "prediction"
    if any(k in low for k in ("btc", "eth", "crypto", "永续", "资金费率", "链上", "coinglass", "glassnode", "deribit")):
        return "crypto"
    return "tradfi"


def list_knowledge_notes(vault_dir: Path | None = None) -> list[dict[str, Any]]:
    """列出本地知识库中所有 Markdown/TXT 研究笔记。"""
    root = ensure_knowledge_vault(vault_dir)
    notes: list[dict[str, Any]] = []
    for fp in sorted(root.iterdir()):
        if not fp.is_file() or fp.suffix.lower() not in {".md", ".txt"}:
            continue
        try:
            raw = fp.read_text(encoding="utf-8", errors="ignore").strip()
            stat = fp.stat()
        except OSError:
            continue
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        title = lines[0].lstrip("#").strip() if lines else fp.stem
        preview = " ".join(lines[1:3])[:180] if len(lines) > 1 else raw[:180]
        notes.append(
            {
                "filename": fp.name,
                "title": title[:80],
                "domain_hint": _infer_domain_from_text(raw),
                "chars": len(raw),
                "updated_utc": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(timespec="seconds"),
                "preview": preview,
            }
        )
    return notes


def ingest_note_and_research(
    *,
    title: str,
    content: str,
    domain: str | None = None,
    custom_code: str | None = None,
    vault_dir: Path | None = None,
    registry_path: Path | None = None,
    memory_path: Path | None = None,
    allow_network: bool = False,
    use_subprocess_sandbox: bool = False,
    local_infra_latency_ms: int = 500,
) -> dict[str, Any]:
    """写入本地知识库笔记并立即触发四重防过拟合绞肉机审计 + 登记假设台账。"""
    clean_title = str(title or "").strip()[:80] or "未命名研究笔记"
    clean_body = str(content or "").strip()
    if not clean_body:
        return {"ok": False, "error": "笔记内容不能为空"}

    root = ensure_knowledge_vault(vault_dir)
    fname = _slugify_filename(clean_title)
    note_path = root / fname
    resolved_domain = _infer_domain_from_text(f"{clean_title}\n{clean_body}", explicit_domain=domain)

    md_text = f"# {clean_title}\n\n- 归属市场：{resolved_domain}\n- 入库时间：{datetime.now(timezone.utc).isoformat(timespec='seconds')}\n\n{clean_body}\n"
    note_path.write_text(md_text, encoding="utf-8")

    # 读取该域真实历史（严格无网络兜底不中断）
    from quant_system.prism_mind.hypothesis_registry import HypothesisRegistry
    from quant_system.prism_mind.market_data_adapter import load_domain_market_spec
    from quant_system.prism_mind.strategy_forge import forge_and_audit_strategy

    spec = load_domain_market_spec(resolved_domain, allow_network=allow_network)

    # 先独立跑一遍包含延迟压测的四重绞肉机
    audit = forge_and_audit_strategy(
        prompt=f"{clean_title} | {clean_body[:240]}",
        custom_code=custom_code,
        bars=spec.bars,
        domain=resolved_domain,
        fee_bps_roundtrip=spec.fee_bps_roundtrip,
        funding_bps_per_bar=spec.funding_bps_per_bar,
        periods_per_year=spec.periods_per_year,
        total_trials=1,
        use_subprocess_sandbox=use_subprocess_sandbox,
        local_infra_latency_ms=local_infra_latency_ms,
    )

    # 同步登记进现有跨市场 HypothesisRegistry，淘汰教训自动写入 EpisodicReflectionMemory
    reg = HypothesisRegistry(path=registry_path, memory_path=memory_path)
    reg_res = reg.propose(
        domain=resolved_domain,
        title=f"[KB] {clean_title}",
        prompt=f"{clean_title} | {clean_body[:240]}",
        custom_code=custom_code,
        symbol=spec.symbol,
        evaluate_now=True,
        allow_network=allow_network,
        use_subprocess_sandbox=use_subprocess_sandbox,
    )

    lat = audit.get("latency_audit") or {}
    oos = ((audit.get("walk_forward") or {}).get("out_of_sample_40pct")) or {}
    return {
        "ok": True,
        "note": {
            "filename": fname,
            "path": str(note_path),
            "title": clean_title,
            "domain": resolved_domain,
        },
        "data_source": spec.bar_source,
        "symbol": spec.symbol,
        "approved": bool(audit.get("approved")),
        "overfit_verdict": audit.get("overfit_verdict"),
        "dsr_prob": audit.get("dsr_prob"),
        "oos_sharpe": oos.get("sharpe"),
        "oos_return_pct": oos.get("total_return_pct"),
        "oos_max_drawdown_pct": oos.get("max_drawdown_pct"),
        "latency_verdict": lat.get("verdict"),
        "latency_retention_pct": lat.get("sharpe_retention_at_local_pct"),
        "latency_reason_zh": lat.get("reason_zh"),
        "audit": audit,
        "registry_record": reg_res.get("hypothesis"),
    }


def run_vault_batch_audit(
    *,
    vault_dir: Path | None = None,
    limit: int = 5,
    local_infra_latency_ms: int = 500,
) -> dict[str, Any]:
    """对本地知识库前 N 份笔记执行批量只读四重绞肉机体检（零外部网络依赖）。"""
    from quant_system.prism_mind.market_data_adapter import load_domain_market_spec
    from quant_system.prism_mind.strategy_forge import forge_and_audit_strategy

    notes = list_knowledge_notes(vault_dir)
    root = ensure_knowledge_vault(vault_dir)
    results: list[dict[str, Any]] = []
    passed_count = 0

    for item in notes[: max(1, int(limit))]:
        fp = root / item["filename"]
        try:
            body = fp.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        dom = item["domain_hint"]
        spec = load_domain_market_spec(dom, allow_network=False)
        audit = forge_and_audit_strategy(
            prompt=f"{item['title']} | {body[:260]}",
            bars=spec.bars,
            domain=dom,
            fee_bps_roundtrip=spec.fee_bps_roundtrip,
            funding_bps_per_bar=spec.funding_bps_per_bar,
            periods_per_year=spec.periods_per_year,
            total_trials=max(1, len(notes)),
            use_subprocess_sandbox=False,
            local_infra_latency_ms=local_infra_latency_ms,
        )
        ok_pass = bool(audit.get("approved"))
        if ok_pass:
            passed_count += 1
        oos = ((audit.get("walk_forward") or {}).get("out_of_sample_40pct")) or {}
        lat = audit.get("latency_audit") or {}
        results.append(
            {
                "filename": item["filename"],
                "title": item["title"],
                "domain": dom,
                "approved": ok_pass,
                "overfit_verdict": audit.get("overfit_verdict"),
                "dsr_prob": audit.get("dsr_prob"),
                "oos_sharpe": oos.get("sharpe"),
                "oos_max_drawdown_pct": oos.get("max_drawdown_pct"),
                "latency_verdict": lat.get("verdict"),
                "latency_retention_pct": lat.get("sharpe_retention_at_local_pct"),
            }
        )

    return {
        "ok": True,
        "vault_dir": str(root),
        "total_notes": len(notes),
        "audited_count": len(results),
        "passed_count": passed_count,
        "notes": notes,
        "audits": results,
    }
