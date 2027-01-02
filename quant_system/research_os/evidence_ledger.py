"""Read-only Evidence & Falsification Ledger aggregator and visual renderer.

Builds deterministic, zero-external-dependency evidence artifacts directly from
repository-tracked public records:
- ``docs/research/falsification_ledger.json`` (35 pre-registered hypotheses, 0/35 survived)
- ``research/trials.csv`` (7,977 logged research trial rows)
- ``docs/CLAIMS.md`` (claims-to-evidence boundary table)
- ``quant_system/security/release_keys.json`` (pinned Ed25519 public keys)

Produces:
1. Structured JSON payload (``GET /api/evidence/ledger`` & ``pquant evidence --json``)
2. Standalone zero-CDN interactive HTML ledger (``GET /evidence`` & ``pquant evidence --html``)
3. High-DPI vector SVG summary card (``pquant evidence --svg`` for README / social sharing)
"""

from __future__ import annotations

import csv
import html
import json
import math
from collections import Counter
from pathlib import Path
from typing import Any

from quant_system import __version__ as _PKG_VERSION

_EULER_GAMMA = 0.5772156649015329

FAMILY_LABELS: dict[str, str] = {
    "causal_machine_learning": "Causal Machine Learning",
    "options_convexity_and_altdata": "Options & Alt-Data",
    "momentum_trend_rotation": "Momentum & Trend",
    "fundamentals_quality_multifactor": "Fundamentals & Quality",
    "defensive_vol_credit_overlay": "Defensive & Vol Overlay",
    "daily_short_term_reversal": "Short-Term Reversal",
}

FAMILY_COLORS: dict[str, str] = {
    "causal_machine_learning": "#818cf8",
    "options_convexity_and_altdata": "#38bdf8",
    "momentum_trend_rotation": "#34d399",
    "fundamentals_quality_multifactor": "#fbbf24",
    "defensive_vol_credit_overlay": "#f472b6",
    "daily_short_term_reversal": "#fb7185",
}


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def bundled_falsification_ledger_path() -> Path:
    return Path(__file__).resolve().parent / "data" / "falsification_ledger.json"


def bundled_trials_summary_path() -> Path:
    return Path(__file__).resolve().parent / "data" / "trials_summary.json"


def run_archived_audit(mode: str, *, repo_root: Path | None = None) -> dict[str, Any]:
    """Return the pre-registered archived falsification record for hypothesis H1–H35."""
    target_id = str(mode or "").strip().upper()
    if target_id and not target_id.startswith("H"):
        target_id = f"H{target_id}"
    payload = build_evidence_payload(repo_root=repo_root)
    fals = payload.get("falsification") or {}
    hyps = list(fals.get("hypotheses") or [])
    matched = next((dict(h) for h in hyps if str(h.get("id") or "").upper() == target_id), None)
    if matched is None:
        return {"id": target_id or "H?", "archived": True, "verdict": "ARCHIVED_NOT_FOUND"}
    matched["archived"] = True
    matched["pass"] = str(matched.get("verdict") or "").upper() == "PASSED"
    matched["ledger_source"] = fals.get("source", "docs/research/falsification_ledger.json")
    return matched


__all__ = ["build_evidence_payload", "run_archived_audit"]


def _norm_cdf(x: float) -> float:

    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_ppf(p: float) -> float:
    """Acklam's rational approximation to the standard normal inverse CDF."""
    p = min(max(float(p), 1e-12), 1.0 - 1e-12)
    a = (
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    )
    plow = 0.02425
    phigh = 1.0 - plow
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    if p > phigh:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    q = p - 0.5
    r = q * q
    return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (
        ((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0
    )


def deflated_sharpe_probability(
    observed_annual_sr: float,
    n_trials: int,
    *,
    n_obs: int = 1260,
    sr_std_annual: float = 0.45,
) -> float:
    """Bailey & Lopez de Prado (2014) Deflated Sharpe Ratio probability in [0, 1].

    Uses annualized Sharpe inputs scaled to daily return frequency (252 trading days/yr).
    """
    n_trials = max(1, int(n_trials))
    sr_daily = float(observed_annual_sr) / math.sqrt(252.0)
    if n_trials <= 1:
        sr0_daily = 0.0
    else:
        z1 = _norm_ppf(1.0 - 1.0 / n_trials)
        z2 = _norm_ppf(1.0 - 1.0 / (n_trials * math.e))
        e_max_z = (1.0 - _EULER_GAMMA) * z1 + _EULER_GAMMA * z2
        sr0_daily = (float(sr_std_annual) / math.sqrt(252.0)) * e_max_z
    denom = math.sqrt(max(1e-12, (1.0 + 0.5 * sr_daily * sr_daily) / max(2, n_obs - 1)))
    z = (sr_daily - sr0_daily) / denom
    return float(_norm_cdf(z))


def _load_falsification_ledger(
    repo_root: Path,
    *,
    allow_bundled_fallback: bool = True,
) -> dict[str, Any]:
    path = repo_root / "docs" / "research" / "falsification_ledger.json"
    source_label = "docs/research/falsification_ledger.json"
    if not path.is_file() and allow_bundled_fallback:
        bundled = bundled_falsification_ledger_path()
        if bundled.is_file():
            path = bundled
            source_label = "bundled:quant_system/research_os/data/falsification_ledger.json"
    if not path.is_file():
        return {
            "available": False,
            "source": str(path),
            "evaluation_window": {},
            "benchmarks": {},
            "summary": {
                "total_pre_registered_hypotheses": 0,
                "passed_all_6_gates": 0,
                "rejected": 0,
                "pass_rate": 0.0,
                "logged_trial_rows": 0,
            },
            "gate_funnel": [],
            "family_summary": [],
            "hypotheses": [],
        }

    raw = json.loads(path.read_text(encoding="utf-8"))
    hyps = list(raw.get("hypotheses") or [])
    total = len(hyps)

    gate_counts = Counter(int(h.get("gates_passed", 0)) for h in hyps)
    gate_funnel = []
    for g in range(7):
        cnt = int(gate_counts.get(g, 0))
        gate_funnel.append(
            {
                "gates": g,
                "label": f"{g}/6 gates",
                "count": cnt,
                "pct": round((cnt / total * 100.0) if total else 0.0, 1),
            }
        )

    fam_groups: dict[str, list[dict[str, Any]]] = {}
    for h in hyps:
        fam = str(h.get("family") or "other")
        fam_groups.setdefault(fam, []).append(h)

    family_summary = []
    for fam, items in sorted(fam_groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        sharpes = [float(x["sharpe"]) for x in items if isinstance(x.get("sharpe"), (int, float))]
        mdds = [float(x["max_drawdown_pct"]) for x in items if isinstance(x.get("max_drawdown_pct"), (int, float))]
        max_gates = max((int(x.get("gates_passed", 0)) for x in items), default=0)
        passed = sum(1 for x in items if str(x.get("verdict", "")).upper() == "PASSED")
        family_summary.append(
            {
                "family": fam,
                "label": FAMILY_LABELS.get(fam, fam.replace("_", " ").title()),
                "color": FAMILY_COLORS.get(fam, "#94a3b8"),
                "count": len(items),
                "passed": passed,
                "max_sharpe": round(max(sharpes), 3) if sharpes else None,
                "median_sharpe": round(sorted(sharpes)[len(sharpes) // 2], 3) if sharpes else None,
                "avg_mdd_pct": round(sum(mdds) / len(mdds), 1) if mdds else None,
                "max_gates_passed": max_gates,
            }
        )

    return {
        "available": True,
        "source": source_label,
        "release": str(raw.get("release") or "v0.35.0"),
        "evaluation_window": dict(raw.get("evaluation_window") or {}),
        "benchmarks": dict(raw.get("benchmarks_2010_2024") or {}),
        "summary": dict(raw.get("summary") or {}),
        "gate_funnel": gate_funnel,
        "family_summary": family_summary,
        "hypotheses": hyps,
    }


def _load_trials_summary(
    repo_root: Path,
    *,
    allow_bundled_fallback: bool = True,
) -> dict[str, Any]:
    path = repo_root / "research" / "trials.csv"
    if not path.is_file():
        if allow_bundled_fallback:
            bundled = bundled_trials_summary_path()
            if bundled.is_file():
                try:
                    cached = json.loads(bundled.read_text(encoding="utf-8"))
                    if isinstance(cached, dict) and cached.get("available"):
                        result = dict(cached)
                        result["source"] = "bundled:quant_system/research_os/data/trials_summary.json"
                        return result
                except Exception:  # noqa: BLE001
                    pass
        return {
            "available": False,
            "source": "research/trials.csv",
            "total_rows": 0,
            "unreliable_rows": 0,
            "pre_registered_rows": 0,
            "valid_sharpe_count": 0,
            "sharpe_min": None,
            "sharpe_max": None,
            "sharpe_histogram": [],
            "dsr_decay_curve": [],
        }

    total_rows = 0
    cred_counts: Counter[str] = Counter()
    sharpes: list[float] = []
    with path.open("r", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            total_rows += 1
            cred_counts[str(row.get("可信度") or "").strip()] += 1
            raw_sr = str(row.get("全样本夏普") or "").strip()
            if raw_sr:
                try:
                    val = float(raw_sr)
                    if math.isfinite(val):
                        sharpes.append(val)
                except ValueError:
                    pass

    edges = [-1.2, -0.6, -0.2, 0.0, 0.2, 0.4, 0.6, 0.8, 1.0, 1.4]
    hist = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        cnt = sum(1 for v in sharpes if lo <= v < hi)
        hist.append({"range": f"{lo:+.1f}..{hi:+.1f}", "lo": lo, "hi": hi, "count": cnt})

    # Reproducible DSR decay curve (observed Sharpe 1.15 over 5y daily = 1,260 bars)
    trial_grid = [1, 5, 25, 100, 500, 2000, 7974]
    dsr_curve = [
        {
            "n_trials": n,
            "dsr_pct": round(deflated_sharpe_probability(1.15, n, n_obs=1260, sr_std_annual=0.45) * 100.0, 1),
        }
        for n in trial_grid
    ]

    return {
        "available": True,
        "source": "research/trials.csv",
        "total_rows": total_rows,
        "unreliable_rows": int(cred_counts.get("不可采信", 0)),
        "pre_registered_rows": int(cred_counts.get("登记在先，已运行", 0)),
        "valid_sharpe_count": len(sharpes),
        "sharpe_min": round(min(sharpes), 3) if sharpes else None,
        "sharpe_max": round(max(sharpes), 3) if sharpes else None,
        "sharpe_histogram": hist,
        "dsr_decay_curve": dsr_curve,
    }


def _load_signing_and_audit(repo_root: Path) -> dict[str, Any]:
    keys_path = repo_root / "quant_system" / "security" / "release_keys.json"
    if not keys_path.is_file():
        bundled_keys = Path(__file__).resolve().parents[1] / "security" / "release_keys.json"
        if bundled_keys.is_file():
            keys_path = bundled_keys
    pinned_keys: list[dict[str, str]] = []
    if keys_path.is_file():
        try:
            raw = json.loads(keys_path.read_text(encoding="utf-8"))
            for item in raw.get("keys") or []:
                if isinstance(item, dict) and item.get("key_id"):
                    pinned_keys.append(
                        {
                            "key_id": str(item["key_id"]),
                            "algorithm": "Ed25519 (RFC 8032)",
                            "note": str(item.get("note") or ""),
                        }
                    )
        except Exception:  # noqa: BLE001
            pass

    audit_path = repo_root / ".runtime" / "quant_system" / "audit_chain.jsonl"
    audit_entries = 0
    if audit_path.is_file():
        try:
            with audit_path.open("r", encoding="utf-8", errors="replace") as f:
                audit_entries = sum(1 for line in f if line.strip())
        except Exception:  # noqa: BLE001
            audit_entries = 0

    claims_path = repo_root / "docs" / "CLAIMS.md"
    return {
        "pinned_ed25519_keys": pinned_keys,
        "pinned_key_count": len(pinned_keys),
        "audit_chain_entries": audit_entries,
        "audit_chain_present": audit_path.is_file(),
        "claims_doc_present": claims_path.is_file(),
        "claims_doc_path": "docs/CLAIMS.md",
    }


def _reproducibility_matrix() -> list[dict[str, str]]:
    return [
        {
            "category": "Zero-Key Math, PIT Gate & Queue Simulator",
            "scope": "Public Offline (30s)",
            "reproducible_offline": "YES",
            "command": "python examples/quickstart_demo.py",
            "boundary": "Deterministic synthetic series; verifies Causal Gaussian HMM, DSR collapse, parameter plateau scoring, and queue-aware partial fills.",
        },
        {
            "category": "Lumen OS Demo Warehouse & CTA Backtest",
            "scope": "Public Offline (60s)",
            "reproducible_offline": "YES",
            "command": "pquant data init --demo --market all && pquant backtest --mode cta --market crypto --interval 1h --limit 500",
            "boundary": "Uses offline_deterministic_benchmark synthetic bars; never promoted to live proposals.",
        },
        {
            "category": "0/35 Falsification Ledger & Evidence Card",
            "scope": "Public Offline (5s)",
            "reproducible_offline": "YES",
            "command": "pquant evidence --json && pquant evidence --html evidence.html",
            "boundary": "Reads tracked docs/research/falsification_ledger.json (35 hypotheses) and research/trials.csv (7,977 rows).",
        },
        {
            "category": "Security Gates, Plugin Sandbox & M1-M3 Ops",
            "scope": "Public Offline (CI)",
            "reproducible_offline": "YES",
            "command": "pytest tests -q && pquant release-audit --json",
            "boundary": "920+ hermetic regression tests, module contract AST gate, Ed25519 RFC 8032 verification, and subprocess plugin sandbox.",
        },
        {
            "category": "H1-H35 Historical US Equity & Options Re-Runs (2010-2024)",
            "scope": "Private Warehouse Only",
            "reproducible_offline": "NO",
            "command": "See docs/research/DATA_LAYER_ACCEPTANCE.md",
            "boundary": "Original PIT price/SEC/options warehouse is excluded from the public repo (license & size); summary metrics and rejection proofs are audited in falsification_ledger.json & trials.csv.",
        },
    ]


def build_evidence_payload(repo_root: Path | None = None) -> dict[str, Any]:
    """Build complete, deterministic Evidence & Falsification Ledger JSON payload."""
    root = Path(repo_root) if repo_root is not None else _default_repo_root()
    falsification = _load_falsification_ledger(root)
    trials = _load_trials_summary(root)
    signing = _load_signing_and_audit(root)

    summary = falsification.get("summary") or {}
    total_h = int(summary.get("total_pre_registered_hypotheses") or len(falsification.get("hypotheses") or []))
    passed_h = int(summary.get("passed_all_6_gates") or 0)
    pass_rate = float(summary.get("pass_rate") or 0.0)

    return {
        "schema_version": 1,
        "project": "PrismQuant",
        "surface": "Lumen OS 2.0",
        "version": _PKG_VERSION,
        "headline": {
            "title": "Evidence & Falsification Ledger",
            "tagline": "A local-first quant OS that publishes its 0/35 failed hypotheses, 7,977 logged trials, and Ed25519-signed release proofs.",
            "hypotheses_total": total_h,
            "hypotheses_passed": passed_h,
            "pass_rate_pct": round(pass_rate * 100.0, 1),
            "logged_trials": int(trials.get("total_rows") or summary.get("logged_trial_rows") or 0),
            "holdout_embargo": str((falsification.get("evaluation_window") or {}).get("holdout_embargo") or "2025-01-01+ strictly sealed"),
            "pinned_ed25519_keys": int(signing.get("pinned_key_count") or 0),
        },
        "falsification": falsification,
        "trials": trials,
        "signing_and_audit": signing,
        "reproducibility_matrix": _reproducibility_matrix(),
    }


def render_evidence_svg_card(payload: dict[str, Any]) -> str:
    """Render a crisp 1200x640 obsidian-aurora vector SVG card for README & social previews."""
    hl = payload.get("headline") or {}
    fals = payload.get("falsification") or {}
    trials = payload.get("trials") or {}
    signing = payload.get("signing_and_audit") or {}

    total_h = int(hl.get("hypotheses_total") or 35)
    passed_h = int(hl.get("hypotheses_passed") or 0)
    logged_trials = int(hl.get("logged_trials") or 7977)
    pinned_keys = signing.get("pinned_ed25519_keys") or []
    key_id = str(pinned_keys[0]["key_id"]) if pinned_keys else "ed25519-pinned"

    funnel = fals.get("gate_funnel") or []
    families = fals.get("family_summary") or []
    hyps = fals.get("hypotheses") or []
    benchmarks = fals.get("benchmarks") or {}
    spy_sr = float((benchmarks.get("SPY_buy_and_hold") or {}).get("sharpe") or 0.844)
    ew_sr = float((benchmarks.get("PIT_SP500_equal_weight") or {}).get("sharpe") or 0.740)
    qqq_sr = float((benchmarks.get("QQQ_buy_and_hold_reference") or {}).get("sharpe") or 0.936)

    dsr_curve = trials.get("dsr_decay_curve") or [
        {"n_trials": 1, "dsr_pct": 99.5},
        {"n_trials": 7974, "dsr_pct": 10.5},
    ]
    dsr_start = dsr_curve[0]["dsr_pct"] if dsr_curve else 99.5
    dsr_end = dsr_curve[-1]["dsr_pct"] if dsr_curve else 10.5

    # Build 6-gate funnel bars (left panel: x=54..566, y=282..552)
    funnel_svg: list[str] = []
    max_cnt = max((int(item.get("count", 0)) for item in funnel), default=1) or 1
    bar_colors = ["#ef4444", "#f97316", "#f59e0b", "#eab308", "#22c55e", "#10b981", "#38bdf8"]
    for idx, item in enumerate(funnel[:7]):
        y = 304 + idx * 31
        cnt = int(item.get("count", 0))
        pct = float(item.get("pct", 0.0))
        bar_w = max(4.0, (cnt / max_cnt) * 320.0) if cnt > 0 else 4.0
        col = bar_colors[idx % len(bar_colors)]
        opacity = "0.92" if cnt > 0 else "0.28"
        label = html.escape(str(item.get("label", f"{idx}/6")))
        funnel_svg.append(
            f'<text x="64" y="{y + 13}" fill="#cbd5e1" font-size="12" font-family="ui-monospace,SFMono-Regular,Consolas,monospace">{label}</text>'
            f'<rect x="148" y="{y}" width="320" height="17" rx="4" fill="#1e293b"/>'
            f'<rect x="148" y="{y}" width="{bar_w:.1f}" height="17" rx="4" fill="{col}" fill-opacity="{opacity}"/>'
            f'<text x="478" y="{y + 13}" fill="#f8fafc" font-size="12" font-weight="600" font-family="ui-monospace,SFMono-Regular,Consolas,monospace">{cnt:>2} ({pct:>4.1f}%)</text>'
        )

    # Family pills under funnel (compact 2 rows)
    fam_svg: list[str] = []
    for idx, fam in enumerate(families[:6]):
        col_idx = idx % 2
        row_idx = idx // 2
        fx = 64 + col_idx * 255
        fy = 532 + row_idx * 18
        fc = html.escape(str(fam.get("color") or "#38bdf8"))
        fl = html.escape(str(fam.get("label") or fam.get("family") or ""))
        fcnt = int(fam.get("count") or 0)
        fam_svg.append(
            f'<circle cx="{fx}" cy="{fy - 4}" r="4" fill="{fc}"/>'
            f'<text x="{fx + 10}" y="{fy}" fill="#94a3b8" font-size="11" font-family="system-ui,-apple-system,Segoe UI,sans-serif">{fl}: '
            f'<tspan fill="#e2e8f0" font-weight="600">{fcnt}</tspan> (0 passed)</text>'
        )

    # Build Sharpe vs Max Drawdown scatter plot (right panel: x=636..1136, y=300..520)
    # X-axis: Max Drawdown % from -72% (left) to -10% (right)
    # Y-axis: Sharpe from -0.10 (bottom) to 1.05 (top)
    px0, px1 = 668.0, 1134.0
    py0, py1 = 500.0, 304.0

    def _sx(mdd_pct: float) -> float:
        clamped = min(max(mdd_pct, -72.0), -10.0)
        return px0 + (clamped - (-72.0)) / (62.0) * (px1 - px0)

    def _sy(sr: float) -> float:
        clamped = min(max(sr, -0.10), 1.05)
        return py0 - (clamped - (-0.10)) / (1.15) * (py0 - py1)

    grid_svg: list[str] = []
    for sr_tick in (0.0, 0.25, 0.50, 0.75, 1.0):
        gy = _sy(sr_tick)
        grid_svg.append(
            f'<line x1="{px0:.1f}" y1="{gy:.1f}" x2="{px1:.1f}" y2="{gy:.1f}" stroke="#1e293b" stroke-width="1"/>'
            f'<text x="{px0 - 8:.1f}" y="{gy + 4:.1f}" text-anchor="end" fill="#64748b" font-size="10" font-family="ui-monospace,Consolas,monospace">{sr_tick:.2f}</text>'
        )
    for mdd_tick in (-70, -55, -40, -25, -10):
        gx = _sx(float(mdd_tick))
        grid_svg.append(
            f'<line x1="{gx:.1f}" y1="{py1:.1f}" x2="{gx:.1f}" y2="{py0:.1f}" stroke="#1e293b" stroke-width="1"/>'
            f'<text x="{gx:.1f}" y="{py0 + 16:.1f}" text-anchor="middle" fill="#64748b" font-size="10" font-family="ui-monospace,Consolas,monospace">{mdd_tick}%</text>'
        )

    # Benchmark reference lines (SPY & QQQ)
    spy_y = _sy(spy_sr)
    qqq_y = _sy(qqq_sr)
    ew_y = _sy(ew_sr)
    bench_svg = (
        f'<line x1="{px0:.1f}" y1="{qqq_y:.1f}" x2="{px1:.1f}" y2="{qqq_y:.1f}" stroke="#38bdf8" stroke-width="1.2" stroke-dasharray="5 4" stroke-opacity="0.7"/>'
        f'<text x="{px1 - 4:.1f}" y="{qqq_y - 5:.1f}" text-anchor="end" fill="#7dd3fc" font-size="10" font-family="ui-monospace,Consolas,monospace">QQQ Ref ({qqq_sr:.3f})</text>'
        f'<line x1="{px0:.1f}" y1="{spy_y:.1f}" x2="{px1:.1f}" y2="{spy_y:.1f}" stroke="#22c55e" stroke-width="1.4" stroke-dasharray="5 4" stroke-opacity="0.85"/>'
        f'<text x="{px1 - 4:.1f}" y="{spy_y - 5:.1f}" text-anchor="end" fill="#86efac" font-size="10" font-family="ui-monospace,Consolas,monospace">SPY B&amp;H ({spy_sr:.3f})</text>'
        f'<line x1="{px0:.1f}" y1="{ew_y:.1f}" x2="{px1:.1f}" y2="{ew_y:.1f}" stroke="#fbbf24" stroke-width="1.1" stroke-dasharray="3 4" stroke-opacity="0.7"/>'
        f'<text x="{px0 + 6:.1f}" y="{ew_y - 5:.1f}" fill="#fde68a" font-size="10" font-family="ui-monospace,Consolas,monospace">PIT SP500 EW ({ew_sr:.3f})</text>'
    )

    dots_svg: list[str] = []
    for h in hyps:
        sr = h.get("sharpe")
        mdd = h.get("max_drawdown_pct")
        if not isinstance(sr, (int, float)) or not isinstance(mdd, (int, float)):
            continue
        cx = _sx(float(mdd))
        cy = _sy(float(sr))
        fam = str(h.get("family") or "")
        col = FAMILY_COLORS.get(fam, "#94a3b8")
        gates = int(h.get("gates_passed") or 0)
        r = 5.6 if gates >= 2 else (4.6 if gates == 1 else 3.8)
        hid = html.escape(str(h.get("id") or ""))
        dots_svg.append(
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="{col}" fill-opacity="0.88" stroke="#0b1120" stroke-width="1.2"/>'
        )
        if hid in {"H19", "H23", "H5"}:
            dx, dy = {"H19": (-36, 2), "H23": (10, 4), "H5": (8, 12)}[hid]
            dots_svg.append(
                f'<text x="{cx + dx:.1f}" y="{cy + dy:.1f}" stroke="#0f172a" stroke-width="3" paint-order="stroke" fill="#e2e8f0" font-size="10" font-weight="600" font-family="ui-monospace,Consolas,monospace">{hid}</text>'
            )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="640" viewBox="0 0 1200 640" role="img" aria-label="PrismQuant 0/35 Evidence and Falsification Ledger">
  <defs>
    <linearGradient id="bgGrad" x1="0" y1="0" x2="1200" y2="640" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#070b14"/>
      <stop offset="52%" stop-color="#0d1526"/>
      <stop offset="100%" stop-color="#09101d"/>
    </linearGradient>
    <radialGradient id="aurora1" cx="16%" cy="14%" r="48%">
      <stop offset="0%" stop-color="#0ea5e9" stop-opacity="0.22"/>
      <stop offset="100%" stop-color="#0ea5e9" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="aurora2" cx="86%" cy="18%" r="44%">
      <stop offset="0%" stop-color="#6366f1" stop-opacity="0.20"/>
      <stop offset="100%" stop-color="#6366f1" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="aurora3" cx="50%" cy="95%" r="46%">
      <stop offset="0%" stop-color="#10b981" stop-opacity="0.14"/>
      <stop offset="100%" stop-color="#10b981" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="topAccent" x1="0" y1="0" x2="1200" y2="0" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#38bdf8"/>
      <stop offset="50%" stop-color="#818cf8"/>
      <stop offset="100%" stop-color="#34d399"/>
    </linearGradient>
  </defs>

  <rect width="1200" height="640" rx="22" fill="url(#bgGrad)"/>
  <rect width="1200" height="640" rx="22" fill="url(#aurora1)"/>
  <rect width="1200" height="640" rx="22" fill="url(#aurora2)"/>
  <rect width="1200" height="640" rx="22" fill="url(#aurora3)"/>
  <rect x="1" y="1" width="1198" height="638" rx="21" fill="none" stroke="#334155" stroke-opacity="0.55" stroke-width="1.5"/>
  <rect x="40" y="0" width="1120" height="3" rx="1.5" fill="url(#topAccent)" fill-opacity="0.9"/>

  <!-- Header -->
  <g transform="translate(42, 28) scale(1.38)">
    <path d="M16 1C27.75 1 31 4.25 31 16C31 27.75 27.75 31 16 31C4.25 31 1 27.75 1 16C1 4.25 4.25 1 16 1Z" fill="#FFFFFF" stroke="#E2E8F0" stroke-width="0.85"/>
    <g transform="translate(4.8, 5.2) scale(0.70)">
      <path d="M15.2 3.2L3.8 24.8H9.8L15.2 14.6V3.2Z" fill="#0F172A"/>
      <path d="M17.0 3.2L23.5 15.5H17.0V3.2Z" fill="#64748B"/>
      <path d="M16.1 17.6H24.6L28.4 24.8H12.3L16.1 17.6Z" fill="#2563EB"/>
    </g>
  </g>
  <text x="98" y="48" fill="#38bdf8" font-size="12" font-weight="700" letter-spacing="1.8" font-family="ui-monospace,SFMono-Regular,Consolas,monospace">PRISMQUANT · LUMEN OS 2.0 · FALSIFICATION LEDGER</text>
  <text x="98" y="74" fill="#f8fafc" font-size="22" font-weight="700" font-family="system-ui,-apple-system,Segoe UI,sans-serif">{passed_h} of {total_h} hypotheses passed all six tests</text>

  <!-- Right Status Pills -->
  <rect x="854" y="34" width="144" height="28" rx="14" fill="#0f172a" stroke="#f59e0b" stroke-opacity="0.55"/>
  <circle cx="870" cy="48" r="4" fill="#f59e0b"/>
  <text x="881" y="52" fill="#fde68a" font-size="11" font-weight="600" font-family="ui-monospace,Consolas,monospace">2025+ SEALED</text>

  <rect x="1008" y="34" width="148" height="28" rx="14" fill="#0f172a" stroke="#10b981" stroke-opacity="0.55"/>
  <circle cx="1024" cy="48" r="4" fill="#10b981"/>
  <text x="1035" y="52" fill="#a7f3d0" font-size="11" font-weight="600" font-family="ui-monospace,Consolas,monospace">Ed25519 SIGNED</text>

  <!-- 4 KPI Cards -->
  <g font-family="system-ui,-apple-system,Segoe UI,sans-serif">
    <!-- KPI 1 -->
    <rect x="44" y="102" width="268" height="114" rx="14" fill="#0f172a" fill-opacity="0.82" stroke="#334155" stroke-opacity="0.7"/>
    <text x="64" y="128" fill="#94a3b8" font-size="11" font-weight="600" letter-spacing="0.8">PRE-REGISTERED SURVIVAL</text>
    <text x="64" y="172" fill="#fb7185" font-size="38" font-weight="800" font-family="ui-monospace,Consolas,monospace">{passed_h} / {total_h}</text>
    <text x="64" y="198" fill="#cbd5e1" font-size="12">0.0% passed all 6 statistical gates</text>

    <!-- KPI 2 -->
    <rect x="326" y="102" width="268" height="114" rx="14" fill="#0f172a" fill-opacity="0.82" stroke="#334155" stroke-opacity="0.7"/>
    <text x="346" y="128" fill="#94a3b8" font-size="11" font-weight="600" letter-spacing="0.8">PUBLIC TRIAL AUDIT LOG</text>
    <text x="346" y="172" fill="#38bdf8" font-size="38" font-weight="800" font-family="ui-monospace,Consolas,monospace">{logged_trials:,}</text>
    <text x="346" y="198" fill="#cbd5e1" font-size="12">rows tracked in research/trials.csv</text>

    <!-- KPI 3 -->
    <rect x="608" y="102" width="268" height="114" rx="14" fill="#0f172a" fill-opacity="0.82" stroke="#334155" stroke-opacity="0.7"/>
    <text x="628" y="128" fill="#94a3b8" font-size="11" font-weight="600" letter-spacing="0.8">DSR AFTER MULTIPLE TESTS</text>
    <text x="628" y="172" fill="#fbbf24" font-size="28" textLength="220" lengthAdjust="spacingAndGlyphs" font-weight="800" font-family="ui-monospace,Consolas,monospace">{dsr_start:.1f}% &#8594; {dsr_end:.1f}%</text>
    <text x="628" y="198" fill="#cbd5e1" font-size="12">SR 1.15 over N=1 vs. N=7,974 trials</text>

    <!-- KPI 4 -->
    <rect x="890" y="102" width="266" height="114" rx="14" fill="#0f172a" fill-opacity="0.82" stroke="#334155" stroke-opacity="0.7"/>
    <text x="910" y="128" fill="#94a3b8" font-size="11" font-weight="600" letter-spacing="0.8">VERIFIABLE SUPPLY CHAIN</text>
    <text x="910" y="170" fill="#34d399" font-size="24" textLength="202" lengthAdjust="spacingAndGlyphs" font-weight="800" font-family="ui-monospace,Consolas,monospace">RFC 8032 + HMAC</text>
    <text x="910" y="198" fill="#cbd5e1" font-size="11.5" font-family="ui-monospace,Consolas,monospace">Key: {html.escape(key_id[:24])}</text>
  </g>

  <!-- Left Panel: 6-Gate Falsification Funnel -->
  <rect x="44" y="236" width="550" height="346" rx="16" fill="#0f172a" fill-opacity="0.78" stroke="#334155" stroke-opacity="0.65"/>
  <text x="64" y="266" fill="#f8fafc" font-size="15" font-weight="700" font-family="system-ui,-apple-system,Segoe UI,sans-serif">Tests passed per hypothesis · H1&#8211;H35</text>
  <text x="64" y="286" fill="#94a3b8" font-size="11.5" font-family="system-ui,-apple-system,Segoe UI,sans-serif">2010&#8211;2024 · 5 bps per side · Execution at the next close</text>
  {"".join(funnel_svg)}
  {"".join(fam_svg)}

  <!-- Right Panel: Sharpe vs Max Drawdown Scatter -->
  <rect x="610" y="236" width="546" height="346" rx="16" fill="#0f172a" fill-opacity="0.78" stroke="#334155" stroke-opacity="0.65"/>
  <text x="630" y="266" fill="#f8fafc" font-size="15" font-weight="700" font-family="system-ui,-apple-system,Segoe UI,sans-serif">Sharpe ratio vs. maximum drawdown</text>
  <text x="630" y="286" fill="#94a3b8" font-size="11.5" font-family="system-ui,-apple-system,Segoe UI,sans-serif">H19 (0.867) and H23 (0.815) fell short of the full test criteria.</text>
  {"".join(grid_svg)}
  {bench_svg}
  {"".join(dots_svg)}
  <text x="900" y="538" text-anchor="middle" fill="#64748b" font-size="11" font-family="system-ui,-apple-system,Segoe UI,sans-serif">Max Drawdown (%) — less negative is to the right</text>
  <text x="630" y="564" fill="#94a3b8" font-size="11" font-family="ui-monospace,Consolas,monospace">Source: docs/research/falsification_ledger.json · docs/CLAIMS.md</text>

  <!-- Footer Command Bar -->
  <rect x="44" y="594" width="1112" height="30" rx="8" fill="#111827" stroke="#1e293b"/>
  <text x="60" y="613" fill="#38bdf8" font-size="11.5" font-weight="600" font-family="ui-monospace,SFMono-Regular,Consolas,monospace">$ python examples/quickstart_demo.py &amp;&amp; pquant evidence --html evidence.html</text>
  <text x="1140" y="613" text-anchor="end" fill="#94a3b8" font-size="11" font-family="system-ui,-apple-system,Segoe UI,sans-serif">No API keys required · Apache-2.0 · PrismQuant v{html.escape(str(payload.get("version", "0.35.0")))}</text>
</svg>
'''


def render_evidence_html(payload: dict[str, Any]) -> str:
    """Render a standalone, zero-CDN interactive Evidence & Falsification Ledger HTML page."""
    hl = payload.get("headline") or {}
    fals = payload.get("falsification") or {}
    trials = payload.get("trials") or {}
    signing = payload.get("signing_and_audit") or {}
    repro = payload.get("reproducibility_matrix") or []
    hyps = fals.get("hypotheses") or []
    families = fals.get("family_summary") or []
    funnel = fals.get("gate_funnel") or []
    dsr_curve = trials.get("dsr_decay_curve") or []

    svg_card = render_evidence_svg_card(payload)

    # Safe embedded JSON for interactive filtering (escape </script> sequence)
    safe_hyps_json = json.dumps(hyps, ensure_ascii=False).replace("</", "<\\/")
    safe_fam_json = json.dumps(FAMILY_LABELS, ensure_ascii=False).replace("</", "<\\/")

    fam_options = ['<option value="all">All Strategy Families (35)</option>']
    for fam in families:
        f_key = html.escape(str(fam.get("family") or ""))
        f_lbl = html.escape(str(fam.get("label") or f_key))
        f_cnt = int(fam.get("count") or 0)
        fam_options.append(f'<option value="{f_key}">{f_lbl} ({f_cnt})</option>')

    dsr_rows = []
    for pt in dsr_curve:
        n_val = int(pt["n_trials"])
        pct = float(pt["dsr_pct"])
        bar_col = "#10b981" if pct >= 55 else ("#f59e0b" if pct >= 25 else "#ef4444")
        dsr_rows.append(
            f'<div class="dsr-row">'
            f'<span class="mono dsr-n">N = {n_val:,}</span>'
            f'<div class="dsr-track"><div class="dsr-fill" style="width:{max(2.0, pct):.1f}%;background:{bar_col}"></div></div>'
            f'<span class="mono dsr-pct">{pct:.1f}%</span>'
            f"</div>"
        )

    funnel_rows = []
    max_f = max((int(item.get("count", 0)) for item in funnel), default=1) or 1
    for item in funnel:
        cnt = int(item.get("count", 0))
        pct = float(item.get("pct", 0.0))
        w = (cnt / max_f * 100.0) if cnt > 0 else 1.5
        funnel_rows.append(
            f'<div class="dsr-row">'
            f'<span class="mono dsr-n">{html.escape(str(item.get("label", "")))}</span>'
            f'<div class="dsr-track"><div class="dsr-fill" style="width:{w:.1f}%;background:{"#38bdf8" if cnt > 0 else "#334155"}"></div></div>'
            f'<span class="mono dsr-pct">{cnt} ({pct:.1f}%)</span>'
            f"</div>"
        )

    repro_rows = []
    for r in repro:
        ok_flag = str(r.get("reproducible_offline", "")).upper() == "YES"
        badge_cls = "badge-ok" if ok_flag else "badge-warn"
        badge_txt = "Offline Reproducible" if ok_flag else "Private Warehouse Only"
        repro_rows.append(
            "<tr>"
            f'<td><strong>{html.escape(str(r.get("category", "")))}</strong><div class="sub">{html.escape(str(r.get("boundary", "")))}</div></td>'
            f'<td><span class="badge {badge_cls}">{badge_txt}</span></td>'
            f'<td><code class="cmd">{html.escape(str(r.get("command", "")))}</code></td>'
            "</tr>"
        )

    key_items = []
    for k in signing.get("pinned_ed25519_keys") or []:
        key_items.append(
            f'<li><span class="mono">{html.escape(str(k.get("key_id", "")))}</span> · {html.escape(str(k.get("algorithm", "")))}</li>'
        )
    keys_html = "".join(key_items) or '<li class="sub">No pinned keys loaded</li>'

    return f'''<!doctype html>
<html lang="en" data-theme="dark">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>PrismQuant · Evidence &amp; Falsification Ledger (0/35)</title>
  <style>
    :root {{
      --bg: #070b14;
      --card: rgba(15, 23, 42, 0.86);
      --border: rgba(148, 163, 184, 0.18);
      --ink: #f8fafc;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --ok: #34d399;
      --warn: #fbbf24;
      --danger: #fb7185;
      --input-bg: #0f172a;
      --row-hover: rgba(56, 189, 248, 0.08);
    }}
    html[data-theme="light"] {{
      --bg: #eef2f7;
      --card: rgba(255, 255, 255, 0.92);
      --border: rgba(15, 23, 42, 0.12);
      --ink: #0f172a;
      --muted: #475569;
      --accent: #0284c7;
      --ok: #059669;
      --warn: #d97706;
      --danger: #e11d48;
      --input-bg: #f8fafc;
      --row-hover: rgba(2, 132, 199, 0.06);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--ink);
      font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      line-height: 1.5;
    }}
    .wrap {{ max-width: 1220px; margin: 0 auto; padding: 28px 20px 64px; }}
    .topbar {{
      display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
      gap: 12px; margin-bottom: 22px;
    }}
    .brand-kicker {{ font-size: 12px; font-weight: 700; letter-spacing: 0.1em; color: var(--accent); text-transform: uppercase; }}
    h1 {{ margin: 4px 0 6px; font-size: 28px; letter-spacing: -0.02em; }}
    .lead {{ margin: 0; color: var(--muted); max-width: 780px; }}
    .actions {{ display: flex; gap: 10px; align-items: center; }}
    .btn {{
      border: 1px solid var(--border); background: var(--card); color: var(--ink);
      padding: 8px 14px; border-radius: 10px; font-size: 13px; font-weight: 600;
      cursor: pointer; text-decoration: none;
    }}
    .btn:hover {{ border-color: var(--accent); }}
    .hero-svg {{
      width: 100%; border-radius: 18px; overflow: hidden;
      border: 1px solid var(--border); margin-bottom: 22px; background: #070b14;
    }}
    .hero-svg svg {{ display: block; width: 100%; height: auto; }}
    .grid-2 {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 18px; margin-bottom: 22px; }}
    .card {{
      background: var(--card); border: 1px solid var(--border);
      border-radius: 16px; padding: 18px 20px; margin-bottom: 18px;
    }}
    .card h2 {{ margin: 0 0 6px; font-size: 17px; }}
    .sub {{ color: var(--muted); font-size: 12.5px; margin-top: 2px; }}
    .mono {{ font-family: ui-monospace, SFMono-Regular, Consolas, monospace; }}
    .dsr-row {{ display: grid; grid-template-columns: 96px 1fr 92px; gap: 10px; align-items: center; margin: 9px 0; font-size: 12.5px; }}
    .dsr-track {{ height: 12px; border-radius: 999px; background: rgba(148,163,184,0.16); overflow: hidden; }}
    .dsr-fill {{ height: 100%; border-radius: 999px; }}
    .dsr-pct {{ text-align: right; font-weight: 600; }}
    .controls {{ display: flex; flex-wrap: wrap; gap: 10px; margin: 14px 0; }}
    input, select {{
      background: var(--input-bg); color: var(--ink); border: 1px solid var(--border);
      border-radius: 10px; padding: 8px 12px; font-size: 13px;
    }}
    input {{ flex: 1; min-width: 220px; }}
    .table-wrap {{ overflow-x: auto; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th, td {{ text-align: left; padding: 10px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }}
    th {{ color: var(--muted); font-size: 11.5px; text-transform: uppercase; letter-spacing: 0.05em; }}
    tbody tr:hover {{ background: var(--row-hover); }}
    .badge {{
      display: inline-block; padding: 2px 8px; border-radius: 999px;
      font-size: 11px; font-weight: 700; white-space: nowrap;
    }}
    .badge-rej {{ background: rgba(251, 113, 133, 0.16); color: var(--danger); }}
    .badge-ok {{ background: rgba(52, 211, 153, 0.16); color: var(--ok); }}
    .badge-warn {{ background: rgba(251, 191, 36, 0.16); color: var(--warn); }}
    .cmd {{
      display: inline-block; padding: 3px 7px; border-radius: 6px;
      background: rgba(56, 189, 248, 0.10); font-size: 11.5px; word-break: break-all;
    }}
    .pill-list {{ margin: 8px 0 0; padding-left: 18px; font-size: 13px; }}
    footer {{ text-align: center; color: var(--muted); font-size: 12px; margin-top: 28px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="topbar">
      <div>
        <div class="brand-kicker">PrismQuant v{html.escape(str(payload.get("version", "0.35.0")))} · Lumen OS 2.0</div>
        <h1>Evidence &amp; Falsification Ledger</h1>
        <p class="lead">{html.escape(str(hl.get("tagline", "")))}</p>
      </div>
      <div class="actions">
        <a class="btn" href="/">Back to Dashboard</a>
        <a class="btn" href="/api/evidence/ledger" target="_blank" rel="noopener noreferrer">Raw JSON</a>
        <button class="btn" id="btnToggleTheme" type="button">Switch Theme</button>
      </div>
    </div>

    <div class="hero-svg">{svg_card}</div>

    <div class="grid-2">
      <div class="card">
        <h2>6-Gate Survival Funnel (0 / {int(hl.get("hypotheses_total") or 35)})</h2>
        <div class="sub">Evaluation window: 2010-01-01 to 2024-12-31 · 5 bps/side · t+1 close · Holdout 2025+ sealed</div>
        <div style="margin-top:12px">{"".join(funnel_rows)}</div>
      </div>

      <div class="card">
        <h2>Bailey&#8211;L&#243;pez de Prado DSR Multiple-Testing Collapse</h2>
        <div class="sub">Probability that an observed Sharpe of 1.15 (5y daily) is genuine as trial count N grows to 7,974</div>
        <div style="margin-top:12px">{"".join(dsr_rows)}</div>
      </div>
    </div>

    <div class="card">
      <h2>Public vs. Private Reproducibility Matrix</h2>
      <div class="sub">Explicitly separates what any reader can reproduce offline in 60 seconds from historical studies tied to the private data warehouse.</div>
      <div class="table-wrap" style="margin-top:12px">
        <table>
          <thead><tr><th>Capability / Claim</th><th>Reproducibility</th><th>Verification Command</th></tr></thead>
          <tbody>{"".join(repro_rows)}</tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <h2>Pre-Registered Hypotheses Ledger (H1&#8211;H35)</h2>
      <div class="sub">Filter all 35 pre-registered research hypotheses stored in <span class="mono">docs/research/falsification_ledger.json</span>.</div>
      <div class="controls">
        <input id="hypSearch" type="search" placeholder="Search by ID (H19), name, universe, or family...">
        <select id="hypFamily">{"".join(fam_options)}</select>
        <select id="hypSort">
          <option value="number">Sort: Hypothesis # (H1..H35)</option>
          <option value="sharpe">Sort: Highest Sharpe</option>
          <option value="gates">Sort: Most Gates Passed</option>
          <option value="mdd">Sort: Shallowest Drawdown</option>
        </select>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>ID</th><th>Hypothesis &amp; Universe</th><th>Family</th><th>CAGR</th><th>Sharpe</th><th>Max DD</th><th>Gates</th><th>Verdict</th>
            </tr>
          </thead>
          <tbody id="hypBody"></tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <h2>Supply-Chain Signing &amp; Audit Integrity</h2>
      <div class="sub">Pinned Ed25519 public keys shipped in <span class="mono">quant_system/security/release_keys.json</span> for offline <span class="mono">pquant verify-release</span>.</div>
      <ul class="pill-list">{keys_html}</ul>
      <div class="sub" style="margin-top:10px">
        Local HMAC Audit Chain: <span class="mono">{"active (" + str(signing.get("audit_chain_entries", 0)) + " entries)" if signing.get("audit_chain_present") else "clean environment (not initialized)"}</span> ·
        Claims Ledger: <span class="mono">{html.escape(str(signing.get("claims_doc_path", "docs/CLAIMS.md")))}</span>
      </div>
    </div>

    <footer>PrismQuant v{html.escape(str(payload.get("version", "0.35.0")))} · Evidence-First Open-Source Quant Research OS · No profit promises · Zero external CDN dependencies</footer>
  </div>

  <script>
    (function () {{
      var HYPS = {safe_hyps_json};
      var FAM_LABELS = {safe_fam_json};
      var tbody = document.getElementById("hypBody");
      var qInput = document.getElementById("hypSearch");
      var famSel = document.getElementById("hypFamily");
      var sortSel = document.getElementById("hypSort");

      function esc(s) {{
        return String(s == null ? "" : s)
          .replace(/&/g, "&amp;").replace(/</g, "&lt;")
          .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
      }}

      function render() {{
        var q = (qInput.value || "").trim().toLowerCase();
        var fam = famSel.value || "all";
        var sortBy = sortSel.value || "number";
        var rows = HYPS.filter(function (h) {{
          if (fam !== "all" && h.family !== fam) return false;
          if (!q) return true;
          var blob = [h.id, h.name, h.universe, h.family, FAM_LABELS[h.family] || ""].join(" ").toLowerCase();
          return blob.indexOf(q) !== -1;
        }});
        rows.sort(function (a, b) {{
          if (sortBy === "sharpe") return (Number(b.sharpe) || -99) - (Number(a.sharpe) || -99);
          if (sortBy === "gates") return (Number(b.gates_passed) || 0) - (Number(a.gates_passed) || 0) || (Number(b.sharpe) || -99) - (Number(a.sharpe) || -99);
          if (sortBy === "mdd") return (Number(b.max_drawdown_pct) || -999) - (Number(a.max_drawdown_pct) || -999);
          return (Number(a.number) || 0) - (Number(b.number) || 0);
        }});
        tbody.innerHTML = rows.map(function (h) {{
          var sr = (typeof h.sharpe === "number") ? h.sharpe.toFixed(3) : esc(h.sharpe_note || "--");
          var cagr = esc(h.cagr_note || (typeof h.cagr_pct === "number" ? h.cagr_pct.toFixed(2) + "%" : "--"));
          var mdd = (typeof h.max_drawdown_pct === "number") ? h.max_drawdown_pct.toFixed(1) + "%" : "--";
          var gates = esc(String(h.gates_passed || 0) + " / " + String(h.gates_total || 6));
          return "<tr>"
            + "<td class=\\"mono\\"><strong>" + esc(h.id) + "</strong></td>"
            + "<td><strong>" + esc(h.name) + "</strong><div class=\\"sub\\">" + esc(h.universe) + " · " + esc(h.report_doc || "") + "</div></td>"
            + "<td>" + esc(FAM_LABELS[h.family] || h.family) + "</td>"
            + "<td class=\\"mono\\">" + cagr + "</td>"
            + "<td class=\\"mono\\">" + sr + "</td>"
            + "<td class=\\"mono\\">" + mdd + "</td>"
            + "<td class=\\"mono\\">" + gates + "</td>"
            + "<td><span class=\\"badge badge-rej\\">" + esc(h.verdict || "REJECTED") + "</span></td>"
            + "</tr>";
        }}).join("");
      }}

      qInput.addEventListener("input", render);
      famSel.addEventListener("change", render);
      sortSel.addEventListener("change", render);
      document.getElementById("btnToggleTheme").addEventListener("click", function () {{
        var root = document.documentElement;
        root.setAttribute("data-theme", root.getAttribute("data-theme") === "light" ? "dark" : "light");
      }});
      render();
    }})();
  </script>
</body>
</html>
'''
