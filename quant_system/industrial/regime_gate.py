"""L4 在线低频体制守门人（Regime Gate）：量化微观体制特征 + 本地知识库轻量化 RAG + 防接飞刀权限阀门。

核心边界（严防 AI 失控）：
1. Agent 绝不直接发高频单或突破 L1 Survival 底线加杠杆；
2. 仅在低频（日/周级）输出离散体制标签（RANGE / TREND_UP / TREND_DOWN / CRISIS）与策略仓位上限乘数；
3. 当单边暴跌或危机体制触发时，自动将均值回归/配对套利上限压至 0.0~0.15，从物理上阻断“一路接飞刀”；
4. 输出可直接喂给 L2 Black-Litterman 组合优化器的结构化观点字典，并把每次判定落盘记分以供事后证伪。
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from quant_system.paths import KNOWLEDGE_VAULT_DIR, REGIME_GATE_AUDIT_PATH

DEFAULT_KNOWLEDGE_VAULT_DIR: Path = KNOWLEDGE_VAULT_DIR
DEFAULT_REGIME_AUDIT_LOG: Path = REGIME_GATE_AUDIT_PATH

_BUILTIN_KNOWLEDGE_CARDS: tuple[dict[str, str], ...] = (
    {
        "id": "card_01_turtle_atr",
        "title": "01 · 海龟交易与 ATR 波动率定容法则",
        "filename": "01_turtle_atr_trend.md",
        "content": (
            "# 海龟交易与 ATR 波动率定容法则\n"
            "核心逻辑：使用严格滞后 t-1 的 Donchian 通道突破捕捉单边趋势，配合 Wilder ATR（N 值）按波动率倒数定容，"
            "强制执行 2N 止损。该策略自由度极低、对 500ms-2000ms 本地网络延迟天然免疫，最适合单边趋势体制（TREND_UP / TREND_DOWN）。\n"
            "适用域名：tradfi / crypto | 推荐模式：trend_breakout | 关键风控：震荡市缩减仓位，单边市完整放行。\n"
        ),
    },
    {
        "id": "card_02_pairs_anti_knife",
        "title": "02 · 协整配对与防单边接飞刀铁律",
        "filename": "02_pairs_coint_antifallingknife.md",
        "content": (
            "# 协整配对与防单边接飞刀铁律\n"
            "核心逻辑：通过滚动因果 OLS 对冲比率构建市场中性（近零 Beta）价差均值回归策略，仅在 AR(1) 半衰期达标时入场。\n"
            "血泪教训（可乐AI实盘复盘）：震荡行情下均值回归胜率极高，但一旦遭遇单边暴跌或基本面脱轨，死扛会一路接飞刀亏光本金。\n"
            "铁律：必须设置开仓冻结基准 Z-Score 硬熔断，并在 Regime Gate 判定 TREND_DOWN / CRISIS 时强制将均值回归仓位压至 0~15%。\n"
            "适用域名：tradfi / crypto | 推荐模式：mean_reversion_pairs\n"
        ),
    },
    {
        "id": "card_03_infra_latency_vrp",
        "title": "03 · Infra > Data > Model 与波动率风险溢价（VRP）",
        "filename": "03_vol_risk_premium_and_latency.md",
        "content": (
            "# Infra > Data > Model 与波动率风险溢价\n"
            "核心逻辑（硅谷101 E259）：量化护城河排序为 Infra > Data > Model；中频看趋势，高频看波动。\n"
            "没有机房托管与微秒级行情，绝不参与 5m 高频吃单内卷。个人本地终端应聚焦日线/小时级低换手策略、跨市场 Deribit 期权曲面定价与慢盘官方 LP。\n"
            "所有新研究思路必须先通过 50ms-2000ms 延迟衰减闸门与 DSR 多重检验审计，严禁被样本内高夏普欺骗。\n"
            "适用域名：prediction / crypto / tradfi | 推荐模式：vol_managed_momentum\n"
        ),
    },
)


def ensure_knowledge_vault(vault_dir: Path | None = None) -> Path:
    """确保本地知识库目录存在，并在目录为空时写入 3 份经典中文结构化研报卡片。"""
    target = Path(vault_dir) if vault_dir is not None else DEFAULT_KNOWLEDGE_VAULT_DIR
    target.mkdir(parents=True, exist_ok=True)
    existing = [p for p in target.iterdir() if p.is_file() and p.suffix.lower() in {".md", ".txt"}]
    if not existing:
        for card in _BUILTIN_KNOWLEDGE_CARDS:
            fp = target / card["filename"]
            if not fp.exists():
                fp.write_text(card["content"], encoding="utf-8")
    return target


def _tokenize_bilingual(text: str) -> set[str]:
    """轻量中英文分词：英文按词切分，中文按 2-gram + 单字关键词切分，零外部依赖。"""
    s = str(text or "").lower()
    en_tokens = set(re.findall(r"[a-z0-9_]{2,}", s))
    zh_chars = re.findall(r"[\u4e00-\u9fff]+", s)
    zh_tokens: set[str] = set()
    for seg in zh_chars:
        if len(seg) == 1:
            zh_tokens.add(seg)
        else:
            for i in range(len(seg) - 1):
                zh_tokens.add(seg[i : i + 2])
    return en_tokens | zh_tokens


def retrieve_knowledge_evidence(
    query: str,
    *,
    vault_dir: Path | None = None,
    top_k: int = 3,
) -> list[dict[str, Any]]:
    """从本地知识库目录检索与当前体制/研究问题最相关的 Markdown/TXT 证据卡片。"""
    root = ensure_knowledge_vault(vault_dir)
    q_toks = _tokenize_bilingual(query)
    scored: list[tuple[float, dict[str, Any]]] = []

    for fp in sorted(root.iterdir()):
        if not fp.is_file() or fp.suffix.lower() not in {".md", ".txt"}:
            continue
        try:
            raw = fp.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            continue
        if not raw:
            continue
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        title = lines[0].lstrip("#").strip() if lines else fp.stem
        doc_toks = _tokenize_bilingual(raw)
        overlap = len(q_toks & doc_toks)
        score = float(overlap) / max(1.0, math.sqrt(float(len(doc_toks) + 1)))
        excerpt = " ".join(lines[1:4])[:220] if len(lines) > 1 else raw[:220]
        scored.append(
            (
                score,
                {
                    "evidence_id": f"KB:{fp.stem}",
                    "filename": fp.name,
                    "title": title[:80],
                    "score": round(score, 4),
                    "excerpt": excerpt,
                },
            )
        )

    scored.sort(key=lambda item: (-item[0], item[1]["filename"]))
    return [item[1] for item in scored[: max(1, int(top_k))]]


def _append_regime_audit_log(record: dict[str, Any], log_path: Path | None = None) -> None:
    target = Path(log_path) if log_path is not None else DEFAULT_REGIME_AUDIT_LOG
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def load_recent_regime_history(log_path: Path | None = None, limit: int = 10) -> list[dict[str, Any]]:
    target = Path(log_path) if log_path is not None else DEFAULT_REGIME_AUDIT_LOG
    if not target.exists():
        return []
    out: list[dict[str, Any]] = []
    try:
        for line in target.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if not s:
                continue
            try:
                out.append(json.loads(s))
            except json.JSONDecodeError:
                continue
    except OSError:
        return []
    return out[-max(1, int(limit)) :]


def evaluate_regime_gate(
    bars: Sequence[dict[str, float]],
    *,
    symbol: str = "SPY",
    vix_level: float | None = None,
    vix_term_ratio: float | None = None,
    vault_dir: Path | None = None,
    audit_log_path: Path | None = None,
    record_audit: bool = True,
    now_utc: str | None = None,
) -> dict[str, Any]:
    """低频市场体制判定与防接飞刀权限阀门（严格因果，受 L1 生存底线约束）。"""
    ts = now_utc or datetime.now(timezone.utc).isoformat(timespec="seconds")
    closes = [float(b.get("close") or 0.0) for b in bars if float(b.get("close") or 0.0) > 0.0]
    n = len(closes)
    if n < 25:
        return {
            "ok": False,
            "symbol": symbol,
            "regime": "RANGE",
            "confidence": 0.35,
            "reason_zh": "历史 bar 数量不足 25 根，保守默认 RANGE 观察状态。",
            "strategy_caps": {
                "turtle_cta": 0.5,
                "pairs_stat_arb": 0.5,
                "slow_lp_maker": 0.5,
                "cash_buffer_min": 0.3,
            },
            "bl_views": {},
            "evidence": [],
        }

    # 1) 严格因果客观微观特征
    win_fast = min(20, n - 1)
    win_slow = min(60, n - 1)
    ret_20d = (closes[-1] / closes[-1 - win_fast]) - 1.0
    ret_60d = (closes[-1] / closes[-1 - win_slow]) - 1.0

    # Kaufman 趋势效率比 ER = 净位移 / 路径总长度
    net_move = abs(closes[-1] - closes[-1 - win_fast])
    path_len = sum(abs(closes[i] - closes[i - 1]) for i in range(n - win_fast, n))
    efficiency_ratio = (net_move / path_len) if path_len > 1e-12 else 0.0

    # 20 日年化波动率与相对 60 日高点回撤
    rets = [(closes[i] / closes[i - 1]) - 1.0 for i in range(n - win_fast, n)]
    mu_r = sum(rets) / len(rets)
    var_r = sum((r - mu_r) ** 2 for r in rets) / max(1, len(rets) - 1)
    ann_vol = math.sqrt(max(0.0, var_r)) * math.sqrt(252.0)

    peak_60 = max(closes[-win_slow - 1 :])
    dd_from_60d_peak = (closes[-1] / peak_60) - 1.0 if peak_60 > 0 else 0.0

    vix_stressed = (vix_level is not None and float(vix_level) >= 30.0) or (
        vix_term_ratio is not None and float(vix_term_ratio) >= 1.08
    )

    # 2) 四态离散体制判定 + 防接飞刀策略权限上限
    if dd_from_60d_peak <= -0.12 or ann_vol >= 0.42 or vix_stressed:
        regime = "CRISIS"
        confidence = 0.85
        caps = {
            "turtle_cta": 0.35,
            "pairs_stat_arb": 0.0,  # 铁律：危机暴跌期彻底禁止均值回归接飞刀！
            "slow_lp_maker": 0.20,
            "cash_buffer_min": 0.65,
        }
        bl_views = {
            "turtle_cta": (0.04, 0.55),
            "pairs_stat_arb": (-0.15, 0.85),
        }
        query_hint = "危机 暴跌 接飞刀 生存 防守 波动率 CRISIS"
        reason_zh = (
            f"触发 CRISIS 危机防守体制（60日回撤 {dd_from_60d_peak*100:.1f}%，20日年化波动 {ann_vol*100:.1f}%）："
            f"已将均值回归/配对套利上限强制归零，物理阻断暴跌接飞刀，强制保留 >=65% 现金缓冲。"
        )
    elif ret_20d <= -0.05 and efficiency_ratio >= 0.35:
        regime = "TREND_DOWN"
        confidence = round(min(0.85, 0.55 + efficiency_ratio * 0.4), 2)
        caps = {
            "turtle_cta": 1.0,
            "pairs_stat_arb": 0.15,  # 单边下行大幅收紧均值回归防接飞刀
            "slow_lp_maker": 0.45,
            "cash_buffer_min": 0.40,
        }
        bl_views = {
            "turtle_cta": (0.14, 0.70),
            "pairs_stat_arb": (-0.06, 0.70),
        }
        query_hint = "单边下跌 趋势 海龟 止损 防接飞刀 TREND_DOWN"
        reason_zh = (
            f"判定为 TREND_DOWN 单边下行趋势（20日收益 {ret_20d*100:.1f}%，效率比 ER={efficiency_ratio:.2f}）："
            f"放行海龟趋势/防守机制，并将均值回归/配对套利权限收缩至 15%，防止逆势接飞刀。"
        )
    elif ret_20d >= 0.05 and efficiency_ratio >= 0.35:
        regime = "TREND_UP"
        confidence = round(min(0.85, 0.55 + efficiency_ratio * 0.4), 2)
        caps = {
            "turtle_cta": 1.0,
            "pairs_stat_arb": 0.55,
            "slow_lp_maker": 0.85,
            "cash_buffer_min": 0.15,
        }
        bl_views = {
            "turtle_cta": (0.18, 0.75),
            "pairs_stat_arb": (0.04, 0.45),
        }
        query_hint = "单边上涨 海龟 突破 趋势 波动率定容 TREND_UP"
        reason_zh = (
            f"判定为 TREND_UP 顺风趋势体制（20日收益 +{ret_20d*100:.1f}%，效率比 ER={efficiency_ratio:.2f}）："
            f"海龟 CTA 100% 放行，均值回归配对限额 55% 以免误空强势领涨腿。"
        )
    else:
        regime = "RANGE"
        confidence = round(max(0.50, 0.80 - efficiency_ratio * 0.5), 2)
        caps = {
            "turtle_cta": 0.45,
            "pairs_stat_arb": 1.0,
            "slow_lp_maker": 1.0,
            "cash_buffer_min": 0.20,
        }
        bl_views = {
            "turtle_cta": (0.03, 0.45),
            "pairs_stat_arb": (0.14, 0.72),
        }
        query_hint = "震荡 均值回归 协整 配对套利 慢盘 做市 RANGE"
        reason_zh = (
            f"判定为 RANGE 震荡盘整体制（20日收益 {ret_20d*100:+.1f}%，效率比 ER={efficiency_ratio:.2f}，年化波动 {ann_vol*100:.1f}%）："
            f"市场中性协整配对与慢盘官方 LP 全速放行，海龟趋势收缩至 45% 减少震荡磨损。"
        )

    evidence = retrieve_knowledge_evidence(query_hint, vault_dir=vault_dir, top_k=3)

    result = {
        "ok": True,
        "timestamp_utc": ts,
        "symbol": symbol,
        "regime": regime,
        "confidence": confidence,
        "metrics": {
            "ret_20d_pct": round(ret_20d * 100.0, 2),
            "ret_60d_pct": round(ret_60d * 100.0, 2),
            "efficiency_ratio": round(efficiency_ratio, 3),
            "ann_vol_20d_pct": round(ann_vol * 100.0, 2),
            "drawdown_60d_pct": round(dd_from_60d_peak * 100.0, 2),
            "vix_level": float(vix_level) if vix_level is not None else None,
            "vix_term_ratio": float(vix_term_ratio) if vix_term_ratio is not None else None,
        },
        "strategy_caps": caps,
        "bl_views": bl_views,
        "evidence": evidence,
        "reason_zh": reason_zh,
        "constitution_note": "受 L1 生存宪法约束：Regime Gate 仅有降风险与体制切换建议权，严禁自动加杠杆或越权下实盘单。",
    }
    if record_audit:
        _append_regime_audit_log(
            {
                "timestamp_utc": ts,
                "symbol": symbol,
                "regime": regime,
                "confidence": confidence,
                "ret_20d_pct": result["metrics"]["ret_20d_pct"],
                "ann_vol_20d_pct": result["metrics"]["ann_vol_20d_pct"],
                "pairs_cap": caps["pairs_stat_arb"],
                "cta_cap": caps["turtle_cta"],
            },
            log_path=audit_log_path,
        )
    return result
