"""统一推导项目与运行期目录路径，禁止硬编码绝对盘符。"""

from __future__ import annotations

import os
from pathlib import Path


def resolve_runtime_root(pkg_root: Path) -> Path:
    """推导运行态根目录：优先读取 PRISMQUANT_RUNTIME_DIR，安装于 site-packages 时自动回退用户主目录。"""
    env_override = os.environ.get("PRISMQUANT_RUNTIME_DIR", "").strip()
    if env_override:
        base = Path(env_override).expanduser().resolve()
        return base if base.name == "quant_system" else (base / "quant_system")

    parts_lower = {p.lower() for p in pkg_root.parts}
    is_installed_pkg = bool(parts_lower & {"site-packages", "dist-packages"})
    is_repo_checkout = (pkg_root / "pyproject.toml").is_file() or (pkg_root / ".git").exists()
    if (not is_installed_pkg) and is_repo_checkout and os.access(pkg_root, os.W_OK):
        return pkg_root / ".runtime" / "quant_system"

    return Path.home() / ".prismquant" / "runtime" / "quant_system"


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = resolve_runtime_root(ROOT)
PAPER_DIR = RUNTIME / "paper"
PAPER_LEDGER_PATH = PAPER_DIR / "ledger.json"
LIVE_DIR = RUNTIME / "live"
LIVE_LEDGER_PATH = LIVE_DIR / "ledger.json"
LOGS_DIR = RUNTIME / "logs"
CACHE_DIR = RUNTIME / "cache"
BAR_CACHE_DIR = CACHE_DIR / "bars"
CROSS_ASSET_DAILY_DIR = CACHE_DIR / "cross_asset_daily"
LLM_DIR = RUNTIME / "llm"
LLM_USAGE_PATH = LLM_DIR / "usage.json"
LLM_LOCK_PATH = LLM_DIR / "usage.lock"
STATUS_PATH = RUNTIME / "status.json"
PAPER_VALIDATION_PATH = RUNTIME / "paper_validation.json"
KILL_SWITCH_PATH = RUNTIME / "KILL_SWITCH"
SWING_STATE_PATH = RUNTIME / "swing_state.json"
ALPHA_STATE_PATH = RUNTIME / "alpha_state.json"
PAPER_LOCK_PATH = RUNTIME / "paper.lock"
MINUTE_HISTORY_DIR = ROOT / "data_clean" / "pre2025" / "schwab" / "minute"
DOCS_DIR = ROOT / "docs"
BACKTEST_DIR = RUNTIME / "backtest"
RISK_RADAR_PATH = RUNTIME / "risk_radar.json"
H19_WATCHLIST_PATH = RUNTIME / "h19_watchlist.json"
OPTIONS_SNAPSHOTS_DIR = RUNTIME / "options_snapshots"
SEC_FACTS_CACHE_DIR = CACHE_DIR / "sec_facts"
CBOE_LIVE_VOL_CACHE_PATH = CACHE_DIR / "cboe_live_vol.json"
EVOLUTION_REPORT_PATH = RUNTIME / "evolution_report.json"
DYNAMIC_UNIVERSE_PATH = RUNTIME / "dynamic_universe.json"
OVERFITTING_AUDIT_PATH = BACKTEST_DIR / "overfitting_audit_report.json"

# 三大独立业务分区运行期隔离路径（加密与综合衍生品 + 预测交易专区）
CRYPTO_DERIVS_DIR = RUNTIME / "crypto_derivs"
FUTURES_PAPER_LEDGER_PATH = CRYPTO_DERIVS_DIR / "futures_paper_ledger.json"
FUTURES_LIVE_LEDGER_PATH = CRYPTO_DERIVS_DIR / "futures_live_ledger.json"
CRYPTO_OMNI_SCAN_PATH = CRYPTO_DERIVS_DIR / "omni_scan_snapshot.json"
LEVERAGE_AUDIT_PATH = BACKTEST_DIR / "leverage_ruin_audit.json"

PREDICTION_DIR = RUNTIME / "prediction"
PREDICTION_SCAN_PATH = PREDICTION_DIR / "prediction_scan.json"
PREDICTION_PAPER_LEDGER_PATH = PREDICTION_DIR / "prediction_paper_ledger.json"
PREDICTION_AUTO_STATUS_PATH = PREDICTION_DIR / "prediction_auto_status.json"
PREDICTION_CALIBRATION_REPORT_PATH = PREDICTION_DIR / "calibration_report.json"
PREDICTION_ARB_SCAN_PATH = PREDICTION_DIR / "combinatorial_arb_scan.json"
PREDICTION_DERIBIT_SCAN_PATH = PREDICTION_DIR / "deribit_surface_scan.json"
PREDICTION_SLOW_LP_STATE_PATH = PREDICTION_DIR / "slow_lp_state.json"
PREDICTION_TAIL_CARRY_SCAN_PATH = PREDICTION_DIR / "tail_carry_scan.json"
PREDICTION_L2_SNAPSHOTS_DIR = PREDICTION_DIR / "l2_snapshots"
PREDICTION_ARCHIVE_DIR = PREDICTION_DIR / "archive"

# PrismCore v2 物理域与交易所级隔离路径路由
TRADFI_DIR = RUNTIME / "tradfi"
CRYPTO_ROOT_DIR = RUNTIME / "crypto"
ALPHA_X_PAPER_DRIFT_PATH = CRYPTO_ROOT_DIR / "paper_drift_audit.json"
ALPHA_X_CARRY_SHADOW_PATH = CRYPTO_ROOT_DIR / "carry_shadow_ledger.json"
CRYPTO_PIT_SNAPSHOTS_PATH = CRYPTO_ROOT_DIR / "pit_contract_snapshots.jsonl"
PRISM_MIND_DIR = RUNTIME / "prism_mind"
HYPOTHESIS_REGISTRY_PATH = PRISM_MIND_DIR / "hypothesis_registry.json"
SUPERFORECASTER_ARENA_PATH = PRISM_MIND_DIR / "superforecaster_arena.json"
MARKET_NARRATIVE_ARENA_PATH = PRISM_MIND_DIR / "market_narrative_arena.json"
INDUSTRIAL_DIR = RUNTIME / "industrial"
KNOWLEDGE_VAULT_DIR = RUNTIME / "knowledge_vault"
REGIME_GATE_AUDIT_PATH = INDUSTRIAL_DIR / "regime_gate_history.jsonl"


def _norm_slug(raw: str, default: str) -> str:
    clean = "".join(ch for ch in str(raw or "").strip().lower() if ch.isalnum() or ch in {"_", "-"})
    return clean or default


def tradfi_venue_dir(venue: str = "schwab") -> Path:
    return TRADFI_DIR / _norm_slug(venue, "schwab")


def crypto_venue_dir(venue: str = "binance") -> Path:
    return CRYPTO_ROOT_DIR / _norm_slug(venue, "binance")


def crypto_scan_path(venue: str = "binance", pool_mode: str = "crypto_major") -> Path:
    return crypto_venue_dir(venue) / f"scan_{_norm_slug(pool_mode, 'crypto_major')}.json"


def crypto_futures_paper_path(venue: str = "binance") -> Path:
    return crypto_venue_dir(venue) / "futures_paper_ledger.json"


def crypto_alpha_state_path(venue: str = "binance", *, mode: str = "paper") -> Path:
    if str(mode or "paper").strip().lower() == "live":
        return crypto_venue_dir(venue) / "alpha_x_live_state.json"
    return crypto_venue_dir(venue) / "alpha_x_state.json"


def spot_cost_basis_path(venue: str = "binance", *, mode: str = "live") -> Path:
    suffix = "live" if str(mode or "live").strip().lower() == "live" else "paper"
    return tradfi_venue_dir(venue) / f"spot_cost_basis_{suffix}.json"


def crypto_attribution_path(venue: str = "binance") -> Path:
    return crypto_venue_dir(venue) / "attribution_report.json"


def crypto_leverage_audit_path(venue: str = "binance") -> Path:
    return crypto_venue_dir(venue) / "leverage_stress_audit.json"
