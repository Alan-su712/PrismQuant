"""统一推导项目与运行期目录路径，禁止硬编码绝对盘符。"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / ".runtime" / "quant_system"
PAPER_DIR = RUNTIME / "paper"
PAPER_LEDGER_PATH = PAPER_DIR / "ledger.json"
LIVE_DIR = RUNTIME / "live"
LIVE_LEDGER_PATH = LIVE_DIR / "ledger.json"
LOGS_DIR = RUNTIME / "logs"
CACHE_DIR = RUNTIME / "cache"
BAR_CACHE_DIR = CACHE_DIR / "bars"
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
