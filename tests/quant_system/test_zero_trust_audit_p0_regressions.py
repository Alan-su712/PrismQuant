r"""PrismQuant zero-trust audit consolidated P0/P1 regression suite (Batches A/B/C/D).

Covers 40 offline regression tests across:
- Batch A (Shard 2): Prediction pricing, CLOB book state, V2 ledger (8 tests)
- Batch B (Shard 3A + 3B): AlphaForge core, backtest ruin, dispatcher, shadow arena (13 tests)
- Batch C (Shard 1A + 3B-P0-3 Part B + Shard 1B): Live execution, PaperBroker precision/lock, perps (10 tests)
- Batch D (Shard 4 + Shard 5): Security boundaries, InitSupervisor, desktop C# contracts, packaging (9 tests)

Strict isolation guarantees:
- Sets PRISMQUANT_RUNTIME_DIR / PRISMQUANT_SECRETS_DIR / PRISMQUANT_VAULT_PATH to tmp_path (boot + autouse).
- Opens market_warehouse.duckdb strictly with read_only=True.
- Uses ephemeral port 0 (never binds port 8770).
"""

from __future__ import annotations

import http.client
import json
import math
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
REAL_RUNTIME_DIR = (REPO_ROOT / ".runtime").resolve()
REAL_WAREHOUSE_DUCKDB = REPO_ROOT / ".runtime" / "quant_system" / "research_os" / "market_warehouse.duckdb"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import quant_system.paths as pq_paths  # noqa: E402
from quant_system.broker.base import BrokerError, OpenOrder, Position, Quote  # noqa: E402
from quant_system.broker.live_broker import LiveBroker  # noqa: E402
from quant_system.broker.paper_broker import PaperBroker  # noqa: E402
from quant_system.config import Settings  # noqa: E402
from quant_system.crypto_derivs.futures_paper_broker import FuturesPaperBroker  # noqa: E402
from quant_system.crypto_derivs.futures_risk_guard import FuturesRiskGuard  # noqa: E402
from quant_system.dashboard.routes_institutional import (  # noqa: E402
    _collect_unified_positions,
    build_options_chain_payload,
)
from quant_system.dashboard.server import DashboardServer, create_server  # noqa: E402
from quant_system.engine.journal import Journal  # noqa: E402
from quant_system.engine.runner import TradingRunner, enable_kill_switch  # noqa: E402
from quant_system.ops.init_supervisor import (  # noqa: E402
    InitSupervisor,
    ServiceSpec,
    _is_prismquant_process_pid,
    role_pid_path,
    state_path as sup_state_path,
    stop_from_state,
)
from quant_system.prediction.deribit_options_pricer import (  # noqa: E402
    build_deribit_shadow_hedge,
    build_deribit_surface_from_rows,
    price_crypto_strike_from_surface,
    scan_deribit_crypto_strike_opportunities,
)
from quant_system.prediction.dual_ws_feed import (  # noqa: E402
    ClobTokenBookState,
    parse_polymarket_ws_message,
)
from quant_system.prediction.polymarket_client import (  # noqa: E402
    PolymarketClient,
    simulate_clob_fill,
)
from quant_system.prediction.prediction_ledger import (  # noqa: E402
    PredictionPaperLedger,
    check_correlated_exposure_cap,
)
from quant_system.prism_core.alpha_x.crypto_runner import (  # noqa: E402
    _reconcile_crypto_pending_intent,
    run_alpha_x_cycle,
    sync_live_fsm_events,
)
from quant_system.prism_core.alpha_x.execution_fsm import ConvexityExecutionFSM  # noqa: E402
from quant_system.prism_core.realtime.ws_private_exec import (  # noqa: E402
    PositionSyncEvent,
    PrivateExecutionSyncManager,
    parse_private_ws_event,
)
from quant_system.prism_core.realtime.ws_stream import CryptoRealtimeFeed  # noqa: E402
from quant_system.research_os import ai_central_dispatcher as acd_mod  # noqa: E402
from quant_system.research_os.ai_central_dispatcher import (  # noqa: E402
    ResearchCentralDispatcher,
    _extract_cta_return_series,
)
from quant_system.research_os.autopsy_synthesizer import (  # noqa: E402
    AutopsyGraveyard,
    canonical_ast_hash,
    diagnose_factor_autopsy,
)
from quant_system.research_os.cta_engine import (  # noqa: E402
    _segment_metrics,
    run_cross_market_blind_validation,
    run_pure_math_cta_pipeline,
)
from quant_system.research_os.factor_lab import (  # noqa: E402
    compile_and_eval_factor,
    compile_and_eval_panel_factor,
)
from quant_system.research_os.panel_alpha_algebra import (  # noqa: E402
    build_aligned_feature_panel,
    evaluate_panel_orthogonality_and_ic,
)
from quant_system.research_os.purged_validation import (  # noqa: E402
    _compound_return_pct,
    check_anti_degeneracy,
    evaluate_cpcv_pbo_with_benchmarks,
)
from quant_system.research_os.shadow_paper_bridge import ShadowPaperBridge  # noqa: E402
from quant_system.research_os.two_stage_sim import (  # noqa: E402
    _run_stage_b_sim_core,
    _simulate_stage_a_next_open,
)
from quant_system.risk.gate import OrderIntent, Rejected, RiskState, check_order  # noqa: E402
from quant_system.runtime_config import (  # noqa: E402
    UserRuntimeConfig,
    load_runtime_config,
    save_runtime_config,
)
from quant_system.secrets_store import get_secret  # noqa: E402
from quant_system.security.api_scope_auditor import OrderVelocityBreaker  # noqa: E402
from quant_system.security.sovereign_vault import SovereignVault, generate_recovery_key  # noqa: E402
from quant_system.security.totp_qr import compute_totp, generate_totp_secret  # noqa: E402
from quant_system.strategy.custom_loader import audit_custom_strategy_source  # noqa: E402
from quant_system.strategy.intraday_trend import Signal  # noqa: E402
from quant_system.venues.binance_client import BinanceSpotClient  # noqa: E402
from quant_system.venues.okx_client import OKXSpotClient  # noqa: E402
from quant_system.venues.perps.alt_perps import GateIOOmniAdapter, KuCoinOmniAdapter  # noqa: E402
from quant_system.venues.perps.base import ExchangeProfile  # noqa: E402
from quant_system.venues.perps.binance_perp import BinanceOmniAdapter  # noqa: E402
from quant_system.venues.perps.okx_perp import OKXOmniAdapter  # noqa: E402


def _assert_isolated_path(p: Path | str | None) -> None:
    if p is None:
        return
    rp = Path(p).resolve()
    assert REAL_RUNTIME_DIR not in rp.parents and rp != REAL_RUNTIME_DIR, f"禁止触碰真实 .runtime: {rp}"


@pytest.fixture(autouse=True)
def _isolate_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rt = tmp_path / "isolated_runtime"
    sec = tmp_path / "isolated_secrets"
    rt.mkdir(parents=True, exist_ok=True)
    sec.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PRISMQUANT_RUNTIME_DIR", str(rt))
    monkeypatch.setenv("PRISMQUANT_SECRETS_DIR", str(sec))
    monkeypatch.setenv("PRISMQUANT_VAULT_PATH", str(sec / "sovereign-vault.pqv"))
    _assert_isolated_path(pq_paths.RUNTIME)


# ============================================================================

# Shared helpers & fixtures

# ============================================================================

def _make_synthetic_panel(
    n_syms: int = 4,
    n_bars: int = 240,
    *,
    interval_sec: int = 900,
    seed: int = 7,
    start_ts: int = 1_700_000_000,
) -> dict[str, list[dict[str, Any]]]:
    rng = np.random.default_rng(seed)
    panel: dict[str, list[dict[str, Any]]] = {}
    for j in range(n_syms):
        sym = f"SYM{j}"
        px = 100.0 + j * 10.0
        rows: list[dict[str, Any]] = []
        for t_idx in range(n_bars):
            ts = start_ts + t_idx * interval_sec
            ret = float(rng.normal(0.0002, 0.008))
            o = px
            c = max(0.5, px * (1.0 + ret))
            h = max(o, c) * (1.0 + abs(float(rng.normal(0.0, 0.002))))
            l = min(o, c) * (1.0 - abs(float(rng.normal(0.0, 0.002))))
            v = float(1000.0 + abs(rng.normal(0.0, 200.0)))
            rows.append(
                {
                    "t": ts,
                    "o": o,
                    "h": h,
                    "l": l,
                    "c": c,
                    "v": v,
                    "qv": v * c,
                    "n": 50,
                    "tbv": v * 0.52,
                    "tbqv": v * c * 0.52,
                    "oi": 5000.0 + t_idx * 2.0,
                    "funding_rate": 0.0001,
                    "taker_ls_ratio": 1.02,
                }
            )
            px = c
        panel[sym] = rows
    return panel


def _make_bars(
    start_ts: int,
    count: int = 60,
    *,
    base_px: float = 100.0,
    last_jump: float = 1.03,
    step_sec: int = 900,
) -> list[dict[str, Any]]:
    bars: list[dict[str, Any]] = []
    px = base_px
    for i in range(count):
        ts = start_ts + i * step_sec
        c = px * (1.001 if i < count - 1 else last_jump)
        bars.append(
            {
                "t": ts,
                "o": px,
                "h": max(px, c) * 1.001,
                "l": min(px, c) * 0.999,
                "c": c,
                "v": 10000.0,
                "qv": 10000.0 * c,
                "n": 100,
                "tbv": 6000.0,
                "tbqv": 6000.0 * c,
            }
        )
        px = c
    return bars


def _http_post(base_url: str, path: str, body: dict[str, Any], csrf_token: str) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Origin": base_url,
            "X-PrismQuant-Token": csrf_token,
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        return err.code, json.loads(raw) if raw.strip() else {"error": f"HTTP {err.code}"}


def _load_real_duckdb_panel_readonly(
    market: str = "crypto",
    interval: str = "15m",
    symbols: tuple[str, ...] = (
        "BTCUSDT",
        "ETHUSDT",
        "SOLUSDT",
        "BNBUSDT",
        "ADAUSDT",
        "XRPUSDT",
        "LINKUSDT",
        "AVAXUSDT",
    ),
) -> dict[str, list[dict[str, Any]]]:
    assert REAL_WAREHOUSE_DUCKDB.is_file(), f"Missing warehouse: {REAL_WAREHOUSE_DUCKDB}"
    con = duckdb.connect(str(REAL_WAREHOUSE_DUCKDB), read_only=True)
    try:
        panel: dict[str, list[dict[str, Any]]] = {}
        for sym in symbols:
            rows = con.execute(
                """
                SELECT ts, o, h, l, c, v, qv, trades, tbv, tbqv, oi, funding_rate, taker_ls_ratio
                FROM rich_bars
                WHERE market = ? AND symbol = ? AND interval = ?
                ORDER BY ts ASC
                """,
                [market, sym, interval],
            ).fetchall()
            if rows:
                panel[sym] = [
                    {
                        "t": int(r[0]),
                        "o": float(r[1]),
                        "h": float(r[2]),
                        "l": float(r[3]),
                        "c": float(r[4]),
                        "v": float(r[5]),
                        "qv": float(r[6] or 0.0),
                        "n": int(r[7] or 0),
                        "tbv": float(r[8] or 0.0),
                        "tbqv": float(r[9] or 0.0),
                        "oi": float(r[10] or 0.0),
                        "funding_rate": float(r[11] or 0.0),
                        "taker_ls_ratio": float(r[12] or 1.0),
                    }
                    for r in rows
                ]
        return panel
    finally:
        con.close()


class _DummyVault:
    def __init__(self, *, enrolled: bool, sealed: bool) -> None:
        self._enrolled = enrolled
        self._sealed = sealed

    def is_enrolled(self) -> bool:
        return self._enrolled

    def status(self) -> dict[str, Any]:
        return {"enrolled": self._enrolled, "sealed": self._sealed}

    def seal_and_zeroize(self, **kwargs: Any) -> dict[str, Any]:
        self._sealed = True
        return {"sealed": True}


class _DummyMarketClient:
    venue_id = "schwab"

    def __init__(self, quotes: dict[str, Quote]) -> None:
        self._quotes = quotes

    def quotes(self, symbols: Any) -> dict[str, Quote]:
        return {s: self._quotes[s] for s in symbols if s in self._quotes}

    def minute_bars(self, *args: Any, **kwargs: Any) -> list[Any]:
        return []


def _enroll_test_vault(vault: SovereignVault, master_pwd: str, *, now: float | None = None) -> tuple[str, str]:
    sec = generate_totp_secret()
    ts = time.time() if now is None else float(now)
    code = compute_totp(sec, timestamp=ts)
    rk = generate_recovery_key()
    vault.enroll(
        master_password=master_pwd,
        security_qa=[("pet", "fluffy"), ("city", "beijing")],
        totp_secret_b32=sec,
        totp_code=code,
        recovery_key=rk,
        now=ts,
    )
    return sec, rk


def _http_json(
    port: int,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    assert port != 8770, "严禁访问 8770 端口"
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    hdrs = dict(headers or {})
    raw_body: bytes | None = None
    if body is not None:
        raw_body = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    try:
        conn.request(method, path, body=raw_body, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            parsed = {"raw": raw}
        return resp.status, parsed
    finally:
        conn.close()


def _make_sandbox_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> DashboardServer:
    rt = tmp_path / "rt"
    sec = tmp_path / "sec"
    rt.mkdir(parents=True, exist_ok=True)
    sec.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PRISMQUANT_RUNTIME_DIR", str(rt))
    monkeypatch.setenv("PRISMQUANT_SECRETS_DIR", str(sec))
    monkeypatch.setenv("PRISMQUANT_VAULT_PATH", str(sec / "sovereign-vault.pqv"))

    srv = DashboardServer(
        ("127.0.0.1", 0),
        status_path=rt / "status.json",
        paper_ledger_path=rt / "paper" / "ledger.json",
        live_ledger_path=rt / "live" / "ledger.json",
        validation_path=rt / "paper_validation.json",
        kill_switch_path=rt / "KILL_SWITCH",
        logs_dir=rt / "logs",
        risk_radar_path=rt / "risk_radar.json",
        h19_watchlist_path=rt / "h19_watchlist.json",
        options_snapshots_dir=rt / "options_snapshots",
        evolution_report_path=rt / "evolution_report.json",
        alpha_state_path=rt / "alpha_state.json",
        genome_path=rt / "genome.json",
        runtime_config_path=rt / "user_config.json",
        secrets_path=sec / "app-secrets.dpapi",
        vault_path=sec / "sovereign-vault.pqv",
        security_audit_path=rt / "security_audit_chain.jsonl",
        enable_background_feeds=False,
    )
    assert srv.server_port != 8770
    _assert_isolated_path(srv.runtime_config_path)
    _assert_isolated_path(srv.vault_path)
    _assert_isolated_path(srv.secrets_path)
    _assert_isolated_path(srv.security_audit_path)
    return srv

# ============================================================================

# Batch A (Shard 2): Prediction Pricing, CLOB & V2 Ledger (8 tests)

# ============================================================================

def test_2_f01_deribit_extrapolation_r_minus_q_and_euro_above() -> None:
    """[2-F01] 期限外推按目标期限缩放远期价与隐含漂移率，避免 r_minus_q 飙升至 ±1.5 与 B-L 中心错位。"""
    now = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)
    rows = []
    for strike, iv, otype in [(42000, 60.0, "P"), (46000, 50.0, "C"), (50000, 55.0, "C")]:
        rows.append({
            "instrument_name": f"BTC-25DEC26-{strike}-{otype}",
            "mark_iv": iv,
            "underlying_price": 46_000.0,
            "index_price": 45_600.0,
            "open_interest": 100.0,
            "volume": 20.0,
            "best_bid": 0.02,
        })
    surf = build_deribit_surface_from_rows("BTC", rows, now=now)

    t_short = 0.1 / 365.0
    res_euro = price_crypto_strike_from_surface(
        surface=surf,
        strike_usd=46_000.0,
        payoff_type="EURO_ABOVE",
        target_t_yr=t_short,
        spot_price=45_600.0,
    )
    res_touch = price_crypto_strike_from_surface(
        surface=surf,
        strike_usd=46_000.0,
        payoff_type="TOUCH_UP",
        target_t_yr=t_short,
        spot_price=45_600.0,
    )
    assert res_euro is not None and res_touch is not None
    assert abs(res_euro["r_minus_q"]) <= 0.35
    assert abs(res_touch["r_minus_q"]) <= 0.35
    assert 45_600.0 <= res_euro["forward_price"] < 45_650.0
    assert res_euro["prob_yes"] < 0.30


def test_2_f02_barrier_skew_diffusion_overprices_touch_down_no(tmp_path: Path) -> None:
    """[2-F02] TOUCH_DOWN 双向保守定价：YES 去偏防追高，NO 保留原始翼部波动率杜绝裸卖暴跌尾险。"""
    now = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)
    spot = 1498.0
    rows = []
    for strike, iv, otype in [
        (1100, 99.0, "P"),
        (1200, 91.9, "P"),
        (1350, 72.0, "P"),
        (1500, 58.0, "C"),
        (1650, 59.0, "C"),
        (1800, 62.0, "C"),
    ]:
        rows.append({
            "instrument_name": f"ETH-01JAN27-{strike}-{otype}",
            "mark_iv": iv,
            "underlying_price": spot,
            "index_price": spot,
            "open_interest": 150.0,
            "volume": 25.0,
            "best_bid": 0.02,
        })
    surf = build_deribit_surface_from_rows("ETH", rows, now=now)

    raw_markets = [{
        "id": "M-ETH-1200",
        "question": "Will Ethereum dip to $1,200 by January 1?",
        "endDate": "2027-01-01T00:00:00Z",
        "liquidityNum": 50_000.0,
        "outcomePrices": ["0.22", "0.78"],
        "bestBid": 0.21,
        "bestAsk": 0.23,
        "clobTokenIds": ["TOK_Y", "TOK_N"],
        "feesEnabled": False,
    }]
    clob_books = {
        "TOK_Y": {"best_bid": 0.21, "best_ask": 0.23, "bids": [{"price": 0.21, "size": 500}], "asks": [{"price": 0.23, "size": 500}]},
        "TOK_N": {"best_bid": 0.77, "best_ask": 0.79, "bids": [{"price": 0.77, "size": 500}], "asks": [{"price": 0.79, "size": 500}]},
    }
    res = scan_deribit_crypto_strike_opportunities(
        surfaces_override={"ETH": surf},
        raw_markets_override=raw_markets,
        clob_books_override=clob_books,
        kline_transport=lambda _u, _p=None: (200, []),
        persist=False,
        save_path=tmp_path / "deribit_scan.json",
        now=now,
    )
    row = res["rows"][0]
    assert row["action"] == "PASS"
    assert row["deribit_prob_yes"] < 0.14
    assert row["deribit_prob_no"] < 0.85
    assert row["calibrated_prob_no"] < 0.83


def test_2_f03_one_sided_clob_fail_open_gamma_no(tmp_path: Path) -> None:
    """[2-F03] 缺失 NO 盘口时严禁借用 YES 侧的 CLOB_L2 标签或拿 Gamma 假价买 NO。"""
    now = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)
    spot = 45_693.83
    rows = []
    for strike, iv, otype in [(40000, 62.0, "P"), (45500, 47.0, "P"), (46000, 47.0, "C"), (50000, 50.0, "C")]:
        rows.append({
            "instrument_name": f"BTC-01JAN27-{strike}-{otype}",
            "mark_iv": iv,
            "underlying_price": spot,
            "index_price": spot,
            "open_interest": 100.0,
            "volume": 20.0,
            "best_bid": 0.02,
        })
    surf = build_deribit_surface_from_rows("BTC", rows, now=now)
    raw_markets = [{
        "id": "M-ONE-SIDE",
        "question": "Will Bitcoin reach $50,000 by January 1?",
        "endDate": "2027-01-01T00:00:00Z",
        "liquidityNum": 50_000.0,
        "outcomePrices": ["0.30", "0.70"],
        "bestBid": 0.90,
        "bestAsk": 0.92,
        "clobTokenIds": ["TOK_YES_ONLY", "TOK_NO_MISSING"],
        "feesEnabled": False,
    }]
    clob_books = {
        "TOK_YES_ONLY": {
            "best_bid": 0.29,
            "best_ask": 0.31,
            "bids": [{"price": 0.29, "size": 500}],
            "asks": [{"price": 0.31, "size": 500}],
        }
    }
    res = scan_deribit_crypto_strike_opportunities(
        surfaces_override={"BTC": surf},
        raw_markets_override=raw_markets,
        clob_books_override=clob_books,
        kline_transport=lambda _u, _p=None: (200, []),
        persist=False,
        save_path=tmp_path / "scan_one_sided.json",
        now=now,
    )
    row = res["rows"][0]
    assert row["action"] != "BET_NO"
    assert row["action"] == "PASS"
    assert not (row["book_source"] == "CLOB_L2" and row["entry_price_prob"] == 0.10)


def test_2_f04_simulate_clob_fill_allows_crossed_book() -> None:
    """[2-F04] simulate_clob_fill 严拒交叉盘口与锁盘 (best_bid >= best_ask)。"""
    res_cross = simulate_clob_fill(
        {"bids": [{"price": 0.70, "size": 200}], "asks": [{"price": 0.40, "size": 200}]},
        side="BUY",
        stake_usd=25.0,
    )
    assert res_cross["ok"] is False
    assert res_cross["depth_ok"] is False
    assert res_cross["book_source"] == "CROSSED_BOOK"

    res_locked = simulate_clob_fill(
        {"bids": [{"price": 0.50, "size": 200}], "asks": [{"price": 0.50, "size": 200}]},
        side="SELL",
        shares=20.0,
    )
    assert res_locked["ok"] is False
    assert res_locked["depth_ok"] is False
    assert res_locked["book_source"] == "CROSSED_BOOK"


def test_2_f05_dual_ws_feed_desync_and_ghost_book() -> None:
    """[2-F05] dual_ws_feed 修剪陈旧档位 + 丢弃未知 side + 交叉清盘后双边合法报价才恢复。"""
    books: dict[str, ClobTokenBookState] = {}
    aid = "TOK1"
    parse_polymarket_ws_message(
        {"event_type": "book", "asset_id": aid, "bids": [{"price": 0.48, "size": 100}], "asks": [{"price": 0.52, "size": 100}, {"price": 0.55, "size": 50}]},
        books,
        now_ms=1000.0,
    )
    parse_polymarket_ws_message(
        {"event_type": "best_bid_ask", "asset_id": aid, "best_bid": 0.48, "best_ask": 0.55},
        books,
        now_ms=1100.0,
    )
    assert books[aid].snapshot()["best_ask"] == 0.55
    assert 0.52 not in books[aid].asks

    parse_polymarket_ws_message(
        {"event_type": "price_change", "asset_id": aid, "price_changes": [{"price": 0.60, "size": 10, "side": "SELL"}]},
        books,
        now_ms=1200.0,
    )
    assert books[aid].snapshot()["best_ask"] == 0.55

    parse_polymarket_ws_message(
        {"event_type": "price_change", "asset_id": aid, "price_changes": [{"price": 0.51, "size": 25, "side": "UNKNOWN_SIDE"}]},
        books,
        now_ms=1300.0,
    )
    assert 0.51 not in books[aid].asks
    assert 0.51 not in books[aid].bids

    parse_polymarket_ws_message(
        {"event_type": "best_bid_ask", "asset_id": aid, "best_bid": 0.60, "best_ask": 0.50},
        books,
        now_ms=1400.0,
    )
    assert books[aid].crossed is True

    parse_polymarket_ws_message(
        {"event_type": "price_change", "asset_id": aid, "price_changes": [{"price": 0.40, "size": 10, "side": "BUY"}]},
        books,
        now_ms=1500.0,
    )
    snap_one_side = books[aid].snapshot()
    assert snap_one_side["crossed"] is True
    assert snap_one_side["best_bid"] == 0.0 and snap_one_side["best_ask"] == 0.0

    parse_polymarket_ws_message(
        {"event_type": "price_change", "asset_id": aid, "price_changes": [{"price": 0.45, "size": 10, "side": "SELL"}]},
        books,
        now_ms=1600.0,
    )
    snap_ok = books[aid].snapshot()
    assert snap_ok["crossed"] is False
    assert snap_ok["best_bid"] == 0.40 and snap_ok["best_ask"] == 0.45


def test_2_f06_prediction_ledger_reentry_and_void_5050(tmp_path: Path) -> None:
    """[2-F06] 账本禁止早退/已结算后同 market_id 重入建仓，且支持 VOID 50/50 结算释放槽位。"""
    ledger_path = tmp_path / "pred_ledger.json"
    _assert_isolated_path(ledger_path)
    now = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
    ledger = PredictionPaperLedger(ledger_path=ledger_path, initial_capital=1000.0)

    r1 = ledger.place_paper_bet(
        market_id="M1",
        question="Will BTC hit 100k?",
        side="YES",
        entry_prob=0.50,
        calibrated_prob_side=0.60,
        stake_usd=20.0,
        now=now,
    )
    assert r1["ok"] is True
    r_exit = ledger.close_position_early(market_id="M1", exit_prob=0.55, now=now + timedelta(minutes=10))
    assert r_exit["ok"] is True

    r2 = ledger.place_paper_bet(
        market_id="M1",
        question="Will BTC hit 100k?",
        side="YES",
        entry_prob=0.52,
        calibrated_prob_side=0.62,
        stake_usd=20.0,
        now=now + timedelta(minutes=20),
    )
    assert r2["ok"] is False

    # VOID / 50-50 官方解析与结算释放槽位（不计入胜负 Brier 偏差）
    pc = PolymarketClient(transport=lambda *_a: json.dumps({
        "id": "M2", "closed": True, "umaResolutionStatus": "resolved",
        "outcomes": ["Yes", "No"], "outcomePrices": ["0.5", "0.5"],
    }))
    res_void = pc.fetch_market_resolution("M2")
    assert res_void is not None and res_void["closed"] is True
    assert res_void["resolved"] is True and res_void["is_void"] is True
    assert res_void["payout_yes"] == 0.5 and res_void["outcome_yes_won"] is None

    r_m2 = ledger.place_paper_bet(
        market_id="M2",
        question="Will ETH hit 5k?",
        side="YES",
        entry_prob=0.50,
        calibrated_prob_side=0.60,
        stake_usd=20.0,
        now=now + timedelta(minutes=30),
    )
    assert r_m2["ok"] is True
    r_settle_void = ledger.settle_market(
        market_id="M2",
        payout_per_share=res_void["payout_yes"],
        now=now + timedelta(hours=1),
    )
    assert r_settle_void["ok"] is True
    assert r_settle_void["settlement_type"] == "VOID_50_50"
    assert r_settle_void["model_brier"] is None
    assert not any(p.get("market_id") == "M2" for p in ledger.state["positions"])
    assert ledger.state["brier_resolved_count"] == 0
    assert ledger.place_paper_bet(
        market_id="M2",
        question="Will ETH hit 5k?",
        side="YES",
        entry_prob=0.50,
        calibrated_prob_side=0.60,
        stake_usd=20.0,
        now=now + timedelta(hours=2),
    )["ok"] is False


def test_2_f08_shadow_hedge_euro_below_double_negation() -> None:
    """[2-F08] build_deribit_shadow_hedge 对 EURO_BELOW 不再双重取反。"""
    now = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)
    spot = 45_000.0
    rows = []
    for k in [40000, 45000, 50000, 60000, 80000, 90000, 100000]:
        rows.append({
            "instrument_name": f"BTC-25DEC26-{k}-C",
            "mark_iv": 55.0,
            "underlying_price": spot,
            "index_price": spot,
            "open_interest": 100.0,
            "volume": 10.0,
            "best_bid": 0.02,
        })
    surf = build_deribit_surface_from_rows("BTC", rows, now=now)
    hedge = build_deribit_shadow_hedge(
        surface=surf,
        strike_usd=80_000.0,
        payoff_type="EURO_BELOW",
        target_t_yr=7.0 / 365.0,
        side="YES",
        entry_prob=0.98,
        stake_usd=50.0,
    )
    assert hedge is not None
    implied = hedge["tight_spread"]["implied_prob"]
    assert implied > 0.95, f"EURO_BELOW K=80000 (spot=45000) YES implied_prob 应接近 0.99，实际 {implied}"


def test_2_f09_correlated_exposure_cap_crypto_netting() -> None:
    """[2-F09] BTC above YES 与 ETH dip NO 同属 LONG_BETA，严禁按字面 YES/NO 抵消归零。"""
    positions = [{
        "underlying_symbol": "BTC",
        "question": "Will Bitcoin be above $100,000?",
        "end_date": "2027-01-01T00:00:00Z",
        "side": "YES",
        "stake_usd": 60.0,
    }]
    res = check_correlated_exposure_cap(
        positions,
        underlying_symbol="ETH",
        question="Will Ethereum dip to $1,000?",
        end_date="2027-01-01T00:00:00Z",
        side="NO",
        stake_usd=60.0,
        initial_capital=1000.0,
        equity_usd=1000.0,
    )
    assert res["ok"] is False
    assert res["used_crypto_beta_net_same_side_usd"] == 60.0

    # 真正反向敞口（BTC above YES vs ETH above NO）仍正常抵消
    res_opp = check_correlated_exposure_cap(
        positions,
        underlying_symbol="ETH",
        question="Will Ethereum be above $4,000?",
        end_date="2027-01-01T00:00:00Z",
        side="NO",
        stake_usd=60.0,
        initial_capital=1000.0,
        equity_usd=1000.0,
    )
    assert res_opp["ok"] is True
    assert res_opp["used_crypto_beta_net_same_side_usd"] == 0.0

# ============================================================================

# Batch B (Shard 3A + 3B): AlphaForge, Backtest, Dispatcher & Arena (13 tests)

# ============================================================================

def test_3a_f01_cpcv_pbo_rejects_fewer_than_4_real_series() -> None:
    """[3A-F01] Fewer than 4 real series must fail-closed with no synthetic controls added."""
    rng = np.random.default_rng(123)
    cand_strong = rng.normal(0.003, 0.01, size=240)
    res_1 = evaluate_cpcv_pbo_with_benchmarks(
        cand_strong,
        n_blocks=8,
        purge_bars=5,
        embargo_bars=5,
    )
    assert res_1["ok"] is False
    assert res_1["passed"] is False
    assert "INSUFFICIENT_REAL_BENCHMARKS_FOR_CPCV" in res_1["reason_codes"]
    assert res_1["n_strategies"] == 1
    assert res_1["synthetic_controls_added"] == []

    peers_2 = [rng.normal(0.0, 0.01, size=240), rng.normal(0.0, 0.01, size=240)]
    res_3 = evaluate_cpcv_pbo_with_benchmarks(
        cand_strong,
        peer_returns_list=peers_2,
        n_blocks=8,
        purge_bars=5,
        embargo_bars=5,
    )
    assert res_3["ok"] is False
    assert res_3["passed"] is False
    assert "INSUFFICIENT_REAL_BENCHMARKS_FOR_CPCV" in res_3["reason_codes"]
    assert res_3["n_strategies"] == 3
    assert res_3["synthetic_controls_added"] == []

    bms_1 = [rng.normal(-0.0005, 0.01, size=240)]
    res_4 = evaluate_cpcv_pbo_with_benchmarks(
        cand_strong,
        peer_returns_list=peers_2,
        benchmark_returns_list=bms_1,
        n_blocks=8,
        purge_bars=5,
        embargo_bars=5,
    )
    assert res_4["ok"] is True
    assert res_4["n_strategies"] == 4
    assert res_4["synthetic_controls_added"] == []


def test_3a_f02_anti_degeneracy_fail_closed_and_turnover_series() -> None:
    """[3A-F02] Missing position/turnover series fails closed; turnover_series counts true rebalances."""
    bh_ret = np.random.default_rng(42).normal(0.001, 0.01, size=100)

    ad_missing = check_anti_degeneracy(bh_ret, min_oos_trades=12, periods_per_year=252.0)
    assert ad_missing["passed"] is False
    assert ad_missing["metrics"]["oos_active_trades"] == 0
    assert "MISSING_POSITION_OR_TURNOVER_SERIES" in ad_missing["reason_codes"]
    assert "INSUFFICIENT_ACTIVE_TRADES" in ad_missing["reason_codes"]

    turn_bh = np.zeros(100, dtype=np.float64)
    turn_bh[0] = 1.0
    ad_turn_bh = check_anti_degeneracy(
        bh_ret,
        turnover_series=turn_bh,
        min_oos_trades=12,
        periods_per_year=252.0,
    )
    assert ad_turn_bh["passed"] is False
    assert ad_turn_bh["metrics"]["oos_active_trades"] == 1
    assert "MISSING_POSITION_OR_TURNOVER_SERIES" not in ad_turn_bh["reason_codes"]
    assert "INSUFFICIENT_ACTIVE_TRADES" in ad_turn_bh["reason_codes"]

    healthy = np.random.default_rng(808).normal(0.0010, 0.0075, size=120)
    turn_active = np.full(120, 0.2, dtype=np.float64)
    ad_turn_ok = check_anti_degeneracy(
        healthy,
        turnover_series=turn_active,
        min_oos_trades=12,
        periods_per_year=252.0,
    )
    assert ad_turn_ok["passed"] is True
    assert ad_turn_ok["metrics"]["oos_active_trades"] == 120
    assert ad_turn_ok["reason_codes"] == []

    pos_active = np.tile(np.array([1.0, -1.0]), 60)
    ad_pos_ok = check_anti_degeneracy(
        healthy,
        position_series=pos_active,
        min_oos_trades=12,
        periods_per_year=252.0,
    )
    assert ad_pos_ok["passed"] is True
    assert ad_pos_ok["metrics"]["oos_active_trades"] == 120


def test_3a_f03_canonical_ast_hash_preserves_literals_and_window_buckets() -> None:
    """[3A-F03] Non-window literals stay exact; window args retain bucketing."""
    h_p2 = canonical_ast_hash("ret_1 ** 2")
    h_p3 = canonical_ast_hash("ret_1 ** 3")
    h_p8 = canonical_ast_hash("ret_1 ** 8")
    assert len({h_p2, h_p3, h_p8}) == 3

    assert canonical_ast_hash("ret_1 * 1") != canonical_ast_hash("ret_1 * 8")
    assert canonical_ast_hash("30 - rsi(close, 14)") != canonical_ast_hash("50 - rsi(close, 14)")
    assert canonical_ast_hash("ret_1 ** 0.5") != canonical_ast_hash("ret_1 ** 1.5")

    assert canonical_ast_hash("ts_zscore(ts_ret(close, 14), 20)") == canonical_ast_hash(
        "ts_zscore(ts_ret(close, 18), 22)"
    )
    assert canonical_ast_hash("30 - rsi(close, 14)") == canonical_ast_hash("30 - rsi(close, 20)")
    assert canonical_ast_hash("delay(close, 3)") == canonical_ast_hash("ref(close, 5)")
    assert canonical_ast_hash("ts_ema(close, 12.0)") == canonical_ast_hash("ema(close, 20)")

    graveyard = AutopsyGraveyard()
    graveyard.bury("ret_1 ** 2", reason="TRUE_NULL_NOISE")
    assert graveyard.is_buried("ret_1 ** 2", count_hit=False) is True
    assert graveyard.is_buried("ret_1 ** 3", count_hit=False) is False
    assert graveyard.is_buried("ret_1 ** 8", count_hit=False) is False


def test_3a_f04_autopsy_annualization_frequency_align_and_tail_crowded_gate() -> None:
    """[3A-F04] Uses caller periods_per_year, aligns h-bar return/turnover, gates TAIL_CROWDED by |t|>=1.5."""
    rng = np.random.default_rng(101)
    t_len, n_assets = 1200, 30
    f_is = rng.normal(0.0, 1.0, size=(t_len, n_assets))
    noise = rng.normal(0.0, 0.025, size=(t_len, n_assets))
    f_centered = f_is - np.mean(f_is, axis=1, keepdims=True)
    f_norm = f_centered / np.sum(np.abs(f_centered), axis=1, keepdims=True)
    r_is = 0.00060 * np.sign(f_norm) + noise

    diag_15m = diagnose_factor_autopsy(
        "orderflow_imbalance",
        f_is,
        r_is,
        horizon=1,
        fee_bps=5.0,
        raw_1bar_ret_is=r_is,
        periods_per_year=35040.0,
    )
    assert diag_15m["net_sharpe_is"] > 1.0
    assert diag_15m["cause"] != "FRICTION_KILLED"

    diag_h1_amort_fee = diagnose_factor_autopsy(
        "orderflow_imbalance",
        f_is,
        r_is,
        horizon=1,
        fee_bps=5.0 / 4.0,
        raw_1bar_ret_is=r_is,
        periods_per_year=35040.0,
    )
    diag_h4_no_raw1 = diagnose_factor_autopsy(
        "orderflow_imbalance",
        f_is,
        r_is * 4.0,
        horizon=4,
        fee_bps=5.0,
        raw_1bar_ret_is=None,
        periods_per_year=35040.0,
    )
    assert math.isclose(
        diag_h4_no_raw1["net_sharpe_is"],
        diag_h1_amort_fee["net_sharpe_is"] * 0.5,
        rel_tol=0.05,
    )

    reclassified_noise = 0
    for seed_try in range(20):
        rng2 = np.random.default_rng(1000 + seed_try)
        f_noise = rng2.normal(0.0, 1.0, size=(120, 8))
        r_noise = rng2.normal(0.0, 0.005, size=(120, 8))
        r_noise[50] = -0.25 * np.sign(f_noise[50])
        cand = diagnose_factor_autopsy(
            "close - open",
            f_noise,
            r_noise,
            horizon=1,
            fee_bps=5.0,
            raw_1bar_ret_is=r_noise,
        )
        if cand["cause"] == "TAIL_CROWDED":
            assert abs(cand["gross_hac_t"]) >= 1.5
        elif cand["median_ls_ret"] > 0.0 and cand["cvar_5_std_ratio"] > 4.5 and abs(cand["gross_hac_t"]) < 1.5:
            assert cand["cause"] == "TRUE_NULL_NOISE"
            assert cand["bury_in_graveyard"] is True
            reclassified_noise += 1
    assert reclassified_noise >= 1


def test_3a_f05_ruin_absorbs_to_zero_and_nav_conventions_align() -> None:
    """[3A-F05] -120% wipeout permanently absorbs equity to 0.0 across Stage A, Stage B, cta_engine, and purged_validation."""
    opens_a = np.array([100.0, 100.0, 40.0, 40.0, 80.0], dtype=np.float64)
    closes_a = np.array([100.0, 100.0, 40.0, 40.0, 80.0], dtype=np.float64)
    pos_t = np.array([0.0, 2.0, 2.0, 2.0, 0.0], dtype=np.float64)
    pos_out, ret_out, _, _ = _simulate_stage_a_next_open(
        opens_a, closes_a, pos_t, fast_fee=0.0, start_idx=1, liquidate_end=True
    )
    eq_after_wipeout = float(np.prod(1.0 + ret_out[:3]))
    eq_final = float(np.prod(1.0 + ret_out))
    assert eq_after_wipeout == 0.0
    assert eq_final == 0.0
    assert ret_out[2] == -1.0
    assert ret_out[3] == 0.0
    assert ret_out[4] == 0.0
    assert pos_out[-1] == 0.0

    highs_b = opens_a * 1.01
    lows_b = opens_a * 0.99
    vols_b = np.full(5, 1_000_000.0)
    rv_b = np.full(5, 0.01)
    sim_b = _run_stage_b_sim_core(
        opens_a,
        highs_b,
        lows_b,
        closes_a,
        vols_b,
        rv_b,
        pos_t,
        ["trend"] * 5,
        interval="1d",
        market="crypto",
        taker_fee_bps=0.0,
        maker_fee_bps=0.0,
        base_spread_bps=0.0,
        impact_coeff=0.0,
        queue_fill_prob=1.0,
        funding_annual_bps=0.0,
        target_vol_ann=10.0,
        high_vol_scale=1.0,
        max_dd_halt_pct=99.0,
        start_idx=1,
        liquidate_end=True,
    )
    assert sim_b["final_equity"] == 0.0
    assert sim_b["terminal_position"] == 0.0

    r_crash = np.array([-1.20, 0.50], dtype=np.float64)
    cta_seg = _segment_metrics(r_crash, np.zeros(2), "1d")
    ret_purged_pct = _compound_return_pct(r_crash)
    assert math.isclose(cta_seg["total_return_pct"], -100.0, rel_tol=1e-6)
    assert math.isclose(cta_seg["max_drawdown_pct"], 100.0, rel_tol=1e-6)
    assert math.isclose(ret_purged_pct, -100.0, rel_tol=1e-6)


def test_3a_f07_f08_f09_f10_panel_and_factor_boundaries() -> None:
    """[3A-F07/08/09/10] Halted bars NaN, sign-flip corr blocked, (-4)**0.5=NaN, ts_zscore cold start NaN."""
    panel = _make_synthetic_panel(n_syms=4, n_bars=40, seed=11)
    panel["SYM3"] = [b for i, b in enumerate(panel["SYM3"]) if not (20 <= i <= 25)]
    bundle = build_aligned_feature_panel(panel, market="tradfi", interval="1d")
    assert bool(np.all(~bundle.tradable_mask[20:26, 3]))
    assert bool(np.all(np.isnan(bundle.fields["ret_1"][20:26, 3])))
    assert bool(np.all(np.isnan(bundle.fields["ret_5"][20:26, 3])))
    ts_mean_after = compile_and_eval_panel_factor("ts_mean(ret_1, 10)", bundle)
    real_bars_ret1 = bundle.fields["ret_1"][[17, 18, 19, 26], 3]
    assert math.isclose(float(ts_mean_after[26, 3]), float(np.mean(real_bars_ret1)), rel_tol=1e-12)

    rng = np.random.default_rng(22)
    t_len, n_assets = 80, 6
    elite = rng.normal(0.0, 1.0, size=(t_len, n_assets))
    cand = elite.copy()
    cand[t_len // 2 :, :] *= -1.0
    fwd_ret = 0.05 * cand + rng.normal(0.0, 0.005, size=(t_len, n_assets))
    orth = evaluate_panel_orthogonality_and_ic(
        cand, [elite], fwd_ret, max_abs_corr=0.35, min_resid_hac_t=1.5
    )
    assert math.isclose(orth["mean_abs_pairwise_corr"], 1.0, rel_tol=1e-6)
    assert orth["orthogonal_passed"] is False

    pow_res = compile_and_eval_factor("close ** 0.5", {"close": np.array([-4.0, 9.0], dtype=np.float64)})
    assert math.isnan(float(pow_res[0]))
    assert math.isclose(float(pow_res[1]), 3.0, rel_tol=1e-9)
    pow_odd = compile_and_eval_factor("close ** 3", {"close": np.array([-2.0, 2.0], dtype=np.float64)})
    assert math.isclose(float(pow_odd[0]), -8.0, rel_tol=1e-9)
    assert math.isclose(float(pow_odd[1]), 8.0, rel_tol=1e-9)

    z_res = compile_and_eval_factor(
        "ts_zscore(close, 5)",
        {"close": np.array([10.0, 11.0, 12.0, 13.0, 14.0], dtype=np.float64)},
    )
    assert math.isnan(float(z_res[0]))
    assert bool(np.all(np.isfinite(z_res[1:])))


def test_3b_p0_1_shadow_arena_blocks_unverified_static_50pct_drawdown(tmp_path: Path) -> None:
    """[3B-P0-1] -50% drawdown static unverified strategy is blocked from arena promotion."""
    bridge = ShadowPaperBridge(base_dir=tmp_path, warehouse_path=tmp_path / "empty.duckdb")
    enr = bridge.enroll_arena_challenger(
        {
            "id": "unverified_static_50dd",
            "market": "tradfi",
            "target_weights": {"SPY": 0.95},
        }
    )
    assert enr["ok"] is True

    spy_path = [100.0, 101.0, 50.0] + [50.0 * (1.02 ** k) for k in range(1, 60)]
    qqq_path = [100.0 * (0.995 ** k) for k in range(len(spy_path))]
    for idx, (spy_px, qqq_px) in enumerate(zip(spy_path, qqq_path)):
        ts = 1_700_000_000 + idx * 900
        panel_ov = {
            "SPY": [{"t": ts, "c": spy_px}],
            "QQQ": [{"t": ts, "c": qqq_px}],
        }
        st_res = bridge.step_arena_forward(
            quotes_override={"SPY": spy_px, "QQQ": qqq_px},
            panel_override=panel_ov,
            fee_bps=0.0,
        )
        assert st_res["ok"] is True

    lb = bridge.evaluate_arena_leaderboard(min_steps=10, auto_promote=True)
    assert lb["ok"] is True
    entry = lb["leaderboard"][0]
    assert entry["max_drawdown_pct"] > 40.0
    assert entry["checks"]["drawdown_ok"] is False
    assert entry["checks"]["decay_clean"] is False
    assert "MAX_DRAWDOWN_EXCEEDED" in entry["block_reasons"]
    assert "ALPHA_DECAY_DEMOTE" in entry["block_reasons"]
    assert entry["eligible_for_live_candidate"] is False
    assert lb["promoted_candidates"] == []
    assert bridge.list_live_candidates() == []

    # When a slot actually has a recorded parity audit showing poison, PARITY_UNVERIFIED must block it
    arena_doc = json.loads(bridge.arena_state_path.read_text(encoding="utf-8"))
    arena_doc["slots"]["slot_1"]["last_parity_audit"] = {"verdict": "POISON_DETECTED_BLOCK"}
    bridge.arena_state_path.write_text(json.dumps(arena_doc), encoding="utf-8")
    bridge._arena_state = bridge._load_arena_state()
    lb_poison = bridge.evaluate_arena_leaderboard(min_steps=10, auto_promote=True)
    entry_poison = lb_poison["leaderboard"][0]
    assert entry_poison["checks"]["parity_clean"] is False
    assert "PARITY_UNVERIFIED" in entry_poison["block_reasons"]
    assert entry_poison["eligible_for_live_candidate"] is False
    assert lb_poison["promoted_candidates"] == []


def test_3b_p0_2_shadow_and_arena_persist_drawdown_and_reject_same_bar_ts(tmp_path: Path) -> None:
    """[3B-P0-2] Duplicate bar timestamps are rejected; peak drawdown persists past 120/200 steps."""
    bridge = ShadowPaperBridge(base_dir=tmp_path / "single", warehouse_path=tmp_path / "single" / "empty.duckdb")
    dep = bridge.deploy_factor_strategy(
        {
            "market": "tradfi",
            "symbol": "SPY",
            "interval": "15m",
            "formula": "ret_1",
            "entry_z": 0.1,
            "exit_z": -2.0,
        }
    )
    assert dep["ok"] is True

    bars_base = _make_bars(1_700_000_000, count=60)
    now = datetime.now(timezone.utc)
    s1 = bridge.step_forward_paper(
        quotes_override={"SPY": Quote("SPY", 99.985, 100.015, 100.0, now)},
        panel_override={"SPY": bars_base},
    )
    assert s1["ok"] is True
    assert s1["step_count"] == 1

    dup = bridge.step_forward_paper(
        quotes_override={"SPY": Quote("SPY", 159.976, 160.024, 160.0, now)},
        panel_override={"SPY": bars_base},
    )
    assert dup["ok"] is False
    assert dup["code"] == "DUPLICATE_BAR_TIMESTAMP"
    assert dup["step_count"] == 1

    bars_peak = _make_bars(1_700_000_000 + 900, count=60)
    s_peak = bridge.step_forward_paper(
        quotes_override={"SPY": Quote("SPY", 159.976, 160.024, 160.0, now)},
        panel_override={"SPY": bars_peak},
    )
    assert s_peak["ok"] is True

    bars_crash = _make_bars(1_700_000_000 + 1800, count=60)
    s_crash = bridge.step_forward_paper(
        quotes_override={"SPY": Quote("SPY", 103.984, 104.016, 104.0, now)},
        panel_override={"SPY": bars_crash},
    )
    assert s_crash["ok"] is True
    dd_peak = s_crash["live_promotion"]["max_drawdown_pct"]
    assert dd_peak > 25.0
    assert s_crash["live_promotion"]["checks"]["drawdown_ok"] is False

    last_status = s_crash
    for k in range(1, 126):
        bars_k = _make_bars(1_700_000_000 + 1800 + k * 900, count=60)
        last_status = bridge.step_forward_paper(
            quotes_override={"SPY": Quote("SPY", 103.984, 104.016, 104.0, now)},
            panel_override={"SPY": bars_k},
        )
        assert last_status["ok"] is True

    assert last_status["step_count"] == 128
    assert last_status["max_drawdown_pct"] >= dd_peak
    assert last_status["live_promotion"]["max_drawdown_pct"] >= dd_peak
    assert last_status["live_promotion"]["checks"]["drawdown_ok"] is False

    arena = ShadowPaperBridge(base_dir=tmp_path / "arena", warehouse_path=tmp_path / "arena" / "empty.duckdb")
    assert arena.enroll_arena_challenger({"id": "s1", "market": "tradfi", "target_weights": {"SPY": 0.95}})["ok"] is True

    no_ts = arena.step_arena_forward(quotes_override=None, fee_bps=0.0)
    assert no_ts["ok"] is False
    assert no_ts["code"] == "MISSING_BAR_TIMESTAMP"
    assert no_ts["global_step_id"] == 0

    # Explicit static quote snapshot without panel allows advancing on distinct quotes, rejects identical repeat
    q_step1 = arena.step_arena_forward(quotes_override={"SPY": 99.5}, fee_bps=0.0)
    assert q_step1["ok"] is True
    assert q_step1["global_step_id"] == 1
    q_dup = arena.step_arena_forward(quotes_override={"SPY": 99.5}, fee_bps=0.0)
    assert q_dup["ok"] is False
    assert q_dup["code"] == "DUPLICATE_BAR_TIMESTAMP"
    assert q_dup["global_step_id"] == 1

    assert arena.step_arena_forward(quotes_override={"SPY": 100.0}, panel_override={"SPY": [{"t": 1000, "c": 100.0}]}, fee_bps=0.0)["ok"] is True
    dup_a = arena.step_arena_forward(quotes_override={"SPY": 101.0}, panel_override={"SPY": [{"t": 1000, "c": 101.0}]}, fee_bps=0.0)
    assert dup_a["ok"] is False
    assert dup_a["code"] == "DUPLICATE_BAR_TIMESTAMP"
    assert dup_a["global_step_id"] == 2

    assert arena.step_arena_forward(quotes_override={"SPY": 150.0}, panel_override={"SPY": [{"t": 2000, "c": 150.0}]}, fee_bps=0.0)["ok"] is True
    assert arena.step_arena_forward(quotes_override={"SPY": 100.0}, panel_override={"SPY": [{"t": 3000, "c": 100.0}]}, fee_bps=0.0)["ok"] is True
    for k in range(1, 205):
        r_k = arena.step_arena_forward(
            quotes_override={"SPY": 100.0},
            panel_override={"SPY": [{"t": 3000 + k * 900, "c": 100.0}]},
            fee_bps=0.0,
        )
        assert r_k["ok"] is True

    lb_a = arena.evaluate_arena_leaderboard(min_steps=10, auto_promote=False)
    slot_entry = lb_a["leaderboard"][0]
    assert slot_entry["max_drawdown_pct"] > 25.0
    assert slot_entry["checks"]["drawdown_ok"] is False


def test_3b_p0_3_real_fill_slippage_and_no_silent_broker_rejection(tmp_path: Path) -> None:
    """[3B-P0-3] Reported slippage matches real half-spread fill (~1.5bps); broker errors are surfaced."""
    b1 = ShadowPaperBridge(base_dir=tmp_path / "b1", warehouse_path=tmp_path / "empty.duckdb")
    b1.deploy_factor_strategy(
        {
            "market": "tradfi",
            "symbol": "SPY",
            "interval": "15m",
            "formula": "ret_1",
            "entry_z": 0.1,
            "exit_z": -2.0,
        }
    )
    bars_spy = [
        {
            "t": 1_700_000_000 + i * 900,
            "o": 100.0,
            "h": 101.0,
            "l": 99.0,
            "c": 100.0 + (2.0 if i == 59 else i * 0.01),
            "v": 10000.0,
            "qv": 1_000_000.0,
            "n": 100,
            "tbv": 6000.0,
            "tbqv": 600_000.0,
        }
        for i in range(60)
    ]
    now = datetime.now(timezone.utc)
    st1 = b1.step_forward_paper(
        quotes_override={"SPY": Quote("SPY", 99.985, 100.015, 100.0, now)},
        panel_override={"SPY": bars_spy},
    )
    assert st1["ok"] is True
    fills = b1._broker().fills()
    assert len(fills) == 1
    actual_half_spread_bps = abs(fills[0]["price"] - 100.0) / 100.0 * 1e4
    reported_slip = st1["reality_gap"]["realized_slippage_bps"]
    assert math.isclose(actual_half_spread_bps, 1.5, rel_tol=1e-4)
    assert math.isclose(reported_slip, actual_half_spread_bps, rel_tol=1e-3)
    assert "avg_saved_friction_bps" not in st1["reality_gap"]

    b2 = ShadowPaperBridge(base_dir=tmp_path / "b2", warehouse_path=tmp_path / "empty.duckdb")
    b2.deploy_factor_strategy(
        {
            "market": "crypto",
            "symbol": "PEPEUSDT",
            "interval": "15m",
            "formula": "ret_1",
            "entry_z": 0.1,
            "exit_z": -2.0,
        }
    )
    bars_pepe = [
        {
            "t": 1_700_000_000 + i * 900,
            "o": 0.002,
            "h": 0.0021,
            "l": 0.0019,
            "c": 0.002 * (1.03 if i == 59 else 1.0 + i * 0.0001),
            "v": 1e8,
            "qv": 2e5,
            "n": 100,
            "tbv": 6e7,
            "tbqv": 1.2e5,
        }
        for i in range(60)
    ]
    st2 = b2.step_forward_paper(
        quotes_override={"PEPEUSDT": Quote("PEPEUSDT", 0.001999, 0.002001, 0.002, now)},
        panel_override={"PEPEUSDT": bars_pepe},
    )
    # With @lane-c PaperBroker adaptive low-price precision, PEPEUSDT px=0.002 fills cleanly
    assert st2["ok"] is True
    assert st2["fill_count"] > 0
    assert st2["reality_gap"]["realized_slippage_bps"] > 0.0

    # Broker rejection error must still never be swallowed silently
    b3 = ShadowPaperBridge(base_dir=tmp_path / "b3", warehouse_path=tmp_path / "empty.duckdb")
    b3.deploy_factor_strategy(
        {
            "market": "crypto",
            "symbol": "PEPEUSDT",
            "interval": "15m",
            "formula": "ret_1",
            "entry_z": 0.1,
            "exit_z": -2.0,
        }
    )
    orig_broker_fn = b3._broker

    def _rejecting_broker():
        br = orig_broker_fn()
        def _boom(*args, **kwargs):
            raise BrokerError("rejected", "injected invalid price reject")
        br.submit_limit = _boom  # type: ignore[method-assign]
        return br

    b3._broker = _rejecting_broker  # type: ignore[method-assign]
    st3 = b3.step_forward_paper(
        quotes_override={"PEPEUSDT": Quote("PEPEUSDT", 0.001999, 0.002001, 0.002, now)},
        panel_override={"PEPEUSDT": bars_pepe},
    )
    assert st3["ok"] is False
    assert st3["step_errors"]
    assert "BrokerError" in st3["step_errors"][0]["error"]


def test_3b_p0_4_downsampled_turnover_conserved_synthetic_and_real_duckdb() -> None:
    """[3B-P0-4] Downsampled curves accumulate interval turnover; extracted total conserves true turnover."""
    syn_panel = _make_synthetic_panel(n_syms=4, n_bars=4500, seed=77)
    for rebal in (16, 15):
        out = run_pure_math_cta_pipeline(
            syn_panel,
            market="crypto",
            interval="15m",
            rebalance_bars=rebal,
            fast_mode=True,
        )
        ext = _extract_cta_return_series(out, interval="15m", market="crypto")
        true_turn = float(out["stage_b_hifi_full"]["turnover"])
        reconstructed = float(out["curves"][0]["hifi_turn"]) + float(np.sum(ext["full_turnover"]))
        assert math.isclose(reconstructed, true_turn, abs_tol=0.05)

    # 真实 DuckDB 富数据仓仅存在于维护者本机；CI 无私有数据时保留合成回归并跳过真实仓库分支。
    if REAL_WAREHOUSE_DUCKDB.is_file():
        real_panel = _load_real_duckdb_panel_readonly(market="crypto", interval="15m")
        assert len(real_panel) >= 6
        for rebal in (13, 14):
            out_real = run_pure_math_cta_pipeline(
                real_panel,
                market="crypto",
                interval="15m",
                rebalance_bars=rebal,
                fast_mode=True,
            )
            ext_real = _extract_cta_return_series(out_real, interval="15m", market="crypto")
            true_real = float(out_real["stage_b_hifi_full"]["turnover"])
            reconstructed_real = float(out_real["curves"][0]["hifi_turn"]) + float(np.sum(ext_real["full_turnover"]))
            assert math.isclose(reconstructed_real, true_real, abs_tol=0.05)


def test_3b_p0_5_blind_validation_preserves_params_and_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[3B-P0-5] Blind validation freezes all strategy knobs and dispatcher fails closed when pool missing or error."""
    src_panel = _make_synthetic_panel(n_syms=4, n_bars=260, seed=31)
    tgt_panel = _make_synthetic_panel(n_syms=4, n_bars=260, seed=32)

    base_recipe = {
        "top_k": 2,
        "w_csmom": 0.4,
        "w_tsmom": 0.4,
        "w_orderflow": 0.2,
        "rebalance_bars": 6,
    }
    rich_recipe = {
        **base_recipe,
        "rebalance_mode": "gp_dynamic",
        "trend_response_mode": "man_ahl_bell",
        "recency_gate": True,
        "elite_factor_formulas": [{"formula": "cs_zscore(ret_5)", "direction": 1, "weight": 0.5}],
    }
    res_base = run_cross_market_blind_validation(
        src_panel,
        tgt_panel,
        source_market="tradfi",
        target_market="crypto",
        interval="1h",
        frozen_recipe=base_recipe,
    )
    res_rich = run_cross_market_blind_validation(
        src_panel,
        tgt_panel,
        source_market="tradfi",
        target_market="crypto",
        interval="1h",
        frozen_recipe=rich_recipe,
    )
    assert res_base["ok"] is True and res_rich["ok"] is True
    assert res_base["frozen_params_sha256"] != res_rich["frozen_params_sha256"]
    assert res_rich["frozen_params"]["rebalance_mode"] == "gp_dynamic"
    assert res_rich["frozen_params"]["trend_response_mode"] == "man_ahl_bell"
    assert res_rich["frozen_params"]["recency_gate"] is True
    assert len(res_rich["frozen_params"]["elite_factor_formulas"]) == 1
    assert res_base["target_metrics"] != res_rich["target_metrics"]

    disp = ResearchCentralDispatcher(
        base_dir=tmp_path / "disp",
        warehouse_path=tmp_path / "empty.duckdb",
        proposals_path=tmp_path / "proposals.json",
    )
    disp.update_config({"auto_sync_if_stale": False, "use_llm": False})
    import quant_system.research_os.edfs as edfs_mod
    monkeypatch.setattr(edfs_mod, "create_default_edfs_scheduler", lambda: type("S", (), {"get_status": lambda self: {}})())
    monkeypatch.setattr(acd_mod, "run_warehouse_sync_service", lambda *a, **k: {"ok": False})
    monkeypatch.setattr(acd_mod, "get_warehouse_status", lambda *a, **k: {"datasets": []})
    panel_real_like = _make_synthetic_panel(n_syms=4, n_bars=400, interval_sec=3600, seed=55)
    anchor = panel_real_like["SYM0"]
    monkeypatch.setattr(
        acd_mod,
        "resolve_universe_panel",
        lambda **kwargs: (panel_real_like, {"is_synthetic_fallback": False, "source": "test_real", "richness": {"level": "L3", "bar_count": 400}}),
    )
    monkeypatch.setattr(acd_mod, "resolve_research_candles", lambda **kwargs: (anchor, {"source": "test_real"}))
    monkeypatch.setattr(acd_mod, "audit_panel_data_integrity", lambda *a, **k: {"ok": True, "passed": True})
    monkeypatch.setattr(acd_mod, "load_rich_bars_many", lambda *a, **k: {})
    monkeypatch.setattr(acd_mod, "run_footprint_service", lambda *a, **k: {"ok": False})

    fake_cta_res = {
        "ok": True,
        "total_bars": 400,
        "bars_per_year": 8760.0,
        "oos_bar_returns": [0.002] * 80,
        "oos_bar_turnover": [0.05] * 80,
        "oos_bar_positions": [[0.5, 0.5, 0.0, 0.0]] * 80,
        "stage_b_hifi_full": {"sharpe": 1.8, "total_return_pct": 25.0, "max_drawdown_pct": 5.0, "dsr_prob": 0.90, "turnover": 4.0},
        "stage_b_oos_20": {"sharpe": 1.6, "total_return_pct": 12.0, "max_drawdown_pct": 4.0, "dsr_prob": 0.85, "sample_days": 90.0},
        "walk_forward": {"wf_passed": True, "sample_region": "oos_20"},
        "reality_gap": {"band_skipped_trades": 2},
        "curves": [{"t": 1700000000 + i * 3600, "is_oos": i >= 320, "hifi_eq": 1.0 + i * 0.001, "hifi_ret": 0.001, "hifi_turn": 0.01} for i in range(374)],
    }
    monkeypatch.setattr(acd_mod, "run_pure_math_cta_pipeline", lambda *a, **k: dict(fake_cta_res))
    monkeypatch.setattr(acd_mod, "check_anti_degeneracy", lambda *a, **k: {"ok": True, "passed": True, "reason_codes": []})
    monkeypatch.setattr(acd_mod, "evaluate_purged_walk_forward", lambda *a, **k: {"ok": True, "passed": True, "median_fold_sharpe": 1.2, "stitched_stress2x_sharpe": 1.0, "reason_codes": []})
    monkeypatch.setattr(acd_mod, "evaluate_cpcv_pbo_with_benchmarks", lambda *a, **k: {"ok": True, "passed": True, "pbo": 0.0, "reason_codes": []})
    monkeypatch.setattr(acd_mod, "evaluate_multiple_testing_gate", lambda *a, **k: {"ok": True, "passed": True, "dsr_prob": 0.9, "observed_t_stat": 3.5, "hlz_t_threshold": 3.0, "hlz_passed": True, "reason_codes": []})

    rep = disp.run_cycle_sync(market="crypto", interval="1h", force_sync=False, use_llm=False)
    cmb = rep["evolution"]["cross_market_blind"]
    assert cmb["status"] == "pending_blind_pool"
    assert rep["evolution"]["promoted"] is False

    # Exception in blind validation must also fail closed with status="error"
    ext_panel = _make_synthetic_panel(n_syms=5, n_bars=200, interval_sec=3600, seed=99)
    monkeypatch.setattr(acd_mod, "load_rich_bars_many", lambda *a, **k: ext_panel)

    blind_calls = []

    def _blind_boom(*a: Any, **k: Any) -> dict[str, Any]:
        blind_calls.append(1)
        raise RuntimeError("blind pool crash")

    monkeypatch.setattr(acd_mod, "run_cross_market_blind_validation", _blind_boom)
    # 仅改变盲池时，旧快照应先失效，不应重抽原输入。
    revoked = disp.run_cycle_sync(market="crypto", interval="1h", force_sync=False, use_llm=False)
    assert revoked["idle"] and revoked["requires_revalidation"] and not revoked["evolution"]["promoted"]
    assert revoked["evolution"]["cumulative_trials"] == rep["evolution"]["cumulative_trials"]
    assert not blind_calls
    # 新的独立合成面板才能实际进入盲测异常分支。
    panel_real_like = _make_synthetic_panel(n_syms=4, n_bars=400, interval_sec=3600, seed=56)
    anchor = panel_real_like["SYM0"]
    rep_err = disp.run_cycle_sync(market="crypto", interval="1h", force_sync=False, use_llm=False)
    assert blind_calls == [1]
    assert rep_err["evolution"]["cross_market_blind"]["status"] == "error"
    assert rep_err["evolution"]["promoted"] is False


def test_3b_p0_6_dispatcher_worker_exception_converges_to_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[3B-P0-6] Worker exception converges active_run and running stage to failed with finished_utc."""
    disp = ResearchCentralDispatcher(
        base_dir=tmp_path / "disp_err",
        warehouse_path=tmp_path / "empty.duckdb",
        proposals_path=tmp_path / "proposals.json",
    )

    def _boom(**kwargs: Any) -> dict[str, Any]:
        disp._set_stage("warehouse", "running", "simulating crash...")
        raise RuntimeError("injected stage crash")

    monkeypatch.setattr(disp, "_execute_cycle_internal", _boom)
    import quant_system.research_os.edfs as edfs_mod
    monkeypatch.setattr(edfs_mod, "create_default_edfs_scheduler", lambda: type("S", (), {"get_status": lambda self: {}})())

    res = disp.run_now_async(market="tradfi", interval="1d", use_llm=False)
    assert res["ok"] is True
    assert disp._worker_thread is not None
    disp._worker_thread.join(timeout=5.0)

    status = disp.get_status()
    active_run = status["active_run"]
    wh_stage = next(s for s in active_run["stages"] if s["id"] == "warehouse")
    assert status["running"] is False
    assert active_run["finished_utc"] != ""
    assert active_run["status"] == "failed"
    assert wh_stage["status"] == "failed"


def test_http_step_routes_reject_external_overrides(tmp_path: Path) -> None:
    """HTTP /api/research/arena/step and /api/research/shadow/step reject external override payloads."""
    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        live_ledger_path=tmp_path / "live.json",
        runtime_config_path=tmp_path / "cfg.json",
        secrets_path=tmp_path / "sec.bin",
    )
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    base_url = f"http://127.0.0.1:{srv.server_port}"
    try:
        for path in ("/api/research/arena/step", "/api/research/shadow/step"):
            for payload in (
                {"quotes_override": {"SPY": 100.0}},
                {"panel_override": {"SPY": []}},
                {"fee_bps": 0.0},
            ):
                code, body = _http_post(base_url, path, payload, srv.csrf_token)
                assert code == 400
                assert body["ok"] is False
                assert body["code"] == "FORBIDDEN_STEP_OVERRIDE"
    finally:
        srv.shutdown()
        srv.server_close()

# ============================================================================

# Batch C (Shard 1A + 3B-P0-3B + Shard 1B): Live Execution & Perps (10 tests)

# ============================================================================

@pytest.mark.parametrize("automatic_history", ["okx"], indirect=True)
def test_1a_p0_1_live_broker_unresolved_and_okx_cid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, automatic_history) -> None:
    """[1A-P0-1] 现货 client_order_id 查单恢复、step_size 截断匹配、无证据仍 fail-closed、OKX 纯字母数字 <=32 cid。"""
    now = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)

    # (a-1a) 真实 BinanceSpotClient 瞬时成交超时后，重启可通过 get_order_by_client_id 精确对账恢复
    ledger_bn = tmp_path / "live_bn_instant.json"
    stored_bn: dict[str, dict[str, Any]] = {}

    def _bn_spot_tx(method: str, url: str, headers: dict, body: bytes | None, timeout: float):
        if "/api/v3/exchangeInfo" in url:
            return json.dumps({"symbols": [{"symbol": "BTCUSDT", "filters": [
                {"filterType": "LOT_SIZE", "stepSize": "0.001"},
            ]}]})
        if "/api/v3/account" in url:
            qty_str = "0.012" if stored_bn else "0"
            return json.dumps({
                "balances": [
                    {"asset": "USDT", "free": "10000", "locked": "0"},
                    {"asset": "BTC", "free": qty_str, "locked": "0"},
                ]
            })
        if "/api/v3/openOrders" in url:
            return json.dumps([])
        if "/api/v3/order" in url and method == "POST":
            qs = url.split("?", 1)[1]
            params = dict(p.split("=", 1) for p in qs.split("&") if "=" in p)
            cid = params["newClientOrderId"]
            stored_bn[cid] = {
                "orderId": 8801,
                "clientOrderId": cid,
                "symbol": "BTCUSDT",
                "side": "BUY",
                "origQty": "0.012",
                "executedQty": "0.012",
                "price": "50000",
                "status": "FILLED",
            }
            raise BrokerError("network", "simulated timeout after instant fill")
        if "/api/v3/order" in url and method == "GET":
            qs = url.split("?", 1)[1]
            params = dict(p.split("=", 1) for p in qs.split("&") if "=" in p)
            cid = params.get("origClientOrderId")
            if cid and cid in stored_bn:
                return json.dumps(stored_bn[cid])
            for rec in stored_bn.values():
                if str(rec["orderId"]) == params.get("orderId"):
                    return json.dumps(rec)
            raise BrokerError("rejected", "-2013 Order does not exist")
        return json.dumps({})

    bn_cli = BinanceSpotClient(api_key="k", api_secret="s", transport=_bn_spot_tx)
    b_bn = LiveBroker(bn_cli, ledger_path=ledger_bn, clock=lambda: now)
    b_bn.sync()
    with pytest.raises(BrokerError, match="timeout"):
        b_bn.submit_limit("BTCUSDT", "BUY", 0.012345, 50_000.0, client_intent_id="pq1700000000BTCUSDTB1234abcd")

    b_bn_restart = LiveBroker(bn_cli, ledger_path=ledger_bn, clock=lambda: now + timedelta(seconds=5))
    b_bn_restart.sync()
    assert b_bn_restart.has_unresolved_intents() is False
    assert b_bn_restart.is_blocked() is False

    # 缺失步长时实际委托量仍为 0.012345，不能根据不符的 0.012 回执推测已结算。
    stored_bn.clear()
    monkeypatch.setattr(bn_cli, "get_symbol_filters", lambda _: {})
    ledger_unknown = tmp_path / "live_bn_unknown_step.json"
    unknown = LiveBroker(bn_cli, ledger_path=ledger_unknown, clock=lambda: now)
    with pytest.raises(BrokerError, match="timeout"):
        unknown.submit_limit("BTCUSDT", "BUY", 0.012345, 50_000.0, client_intent_id="unknownstep")
    restarted = LiveBroker(bn_cli, ledger_path=ledger_unknown, clock=lambda: now + timedelta(seconds=30))
    with pytest.raises(BrokerError):
        restarted.sync()
    assert restarted.has_unresolved_intents()

    # (a-1b) 完全无查单接口的纯黑盒客户端仍必须 Fail-Closed 阻断，严禁凭空抹除 UNKNOWN 意图
    ledger_blind = tmp_path / "live_blind.json"

    class _StubBlindClient:
        market_track = "crypto_spot"

        def account_snapshot(self, acct_hash: str | None = None):
            return "BLIND", 10_000.0, {}

        def open_orders(self, acct_hash: str | None = None, *, now: datetime | None = None):
            return []

        def place_limit(self, acct_hash: str, symbol: str, side: str, qty: float, limit_price: float, *, client_order_id: str | None = None) -> str:
            raise BrokerError("network", "simulated timeout")

        def get_order_status(self, acct_hash: str, order_id: str):
            return "UNKNOWN", 0.0

    b_blind = LiveBroker(_StubBlindClient(), ledger_path=ledger_blind, clock=lambda: now)
    b_blind.sync()
    with pytest.raises(BrokerError, match="timeout"):
        b_blind.submit_limit("BTCUSDT", "BUY", 0.012345, 50_000.0)
    b_blind_restart = LiveBroker(_StubBlindClient(), ledger_path=ledger_blind, clock=lambda: now + timedelta(seconds=5))
    with pytest.raises(BrokerError, match="fail-closed|阻断"):
        b_blind_restart.sync()
    assert b_blind_restart.has_unresolved_intents() is True

    # (a-2) step_size 向下截断 (0.012345 -> 0.012) 在 open_orders 兜底匹配中精准对账恢复
    ledger_step = tmp_path / "live_step.json"

    class _StubBinanceStepClient:
        market_track = "crypto_spot"

        def __init__(self) -> None:
            self.orders: list[OpenOrder] = []

        def account_snapshot(self, acct_hash: str | None = None):
            return "BINANCE_SPOT", 10_000.0, {}

        def open_orders(self, acct_hash: str | None = None, *, now: datetime | None = None):
            return list(self.orders)

        def place_limit(self, acct_hash: str, symbol: str, side: str, qty: float, limit_price: float, *, client_order_id: str | None = None) -> str:
            stepped_qty = math.floor(qty * 1000.0) / 1000.0
            self.orders.append(
                OpenOrder(
                    order_id="BN-STEP-1",
                    symbol=symbol,
                    side=side,
                    quantity=stepped_qty,
                    filled_quantity=0.0,
                    limit_price=limit_price,
                    status="NEW",
                    created_at=now,
                )
            )
            raise BrokerError("network", "simulated timeout after order accepted with stepped qty")

        def get_order_status(self, acct_hash: str, order_id: str):
            return "NEW", 0.0

    cli_step = _StubBinanceStepClient()
    b_step = LiveBroker(cli_step, ledger_path=ledger_step, clock=lambda: now)
    b_step.sync()
    with pytest.raises(BrokerError, match="timeout"):
        b_step.submit_limit("BTCUSDT", "BUY", 0.012345, 50_000.0)
    b_step_restart = LiveBroker(cli_step, ledger_path=ledger_step, clock=lambda: now + timedelta(seconds=5))
    b_step_restart.sync()
    assert b_step_restart.has_unresolved_intents() is False
    assert b_step_restart._ledger["pending_orders"]["BN-STEP-1"]["quantity"] == pytest.approx(0.012)  # noqa: SLF001

    # (b) TradingRunner 生成纯字母数字且长度 <= 32 的 client_intent_id，被 OKXSpotClient 接受
    captured_clordids: list[str] = []

    def _fake_okx_transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float):
        if "/api/v5/trade/order" in url and method == "POST":
            payload = json.loads((body or b"{}").decode("utf-8"))
            cid = str(payload.get("clOrdId") or "")
            captured_clordids.append(cid)
            if len(cid) > 32 or not cid.isalnum():
                return json.dumps({"code": "51000", "msg": f"Parameter clOrdId '{cid}' error", "data": []})
            return json.dumps({"code": "0", "data": [{"ordId": "OKX1", "sCode": "0"}]})
        if "/api/v5/account/balance" in url:
            return json.dumps({"code": "0", "data": [{"details": [{"ccy": "USDT", "availBal": "10000", "cashBal": "10000"}]}]})
        if "/api/v5/trade/orders-pending" in url:
            return json.dumps({"code": "0", "data": []})
        return json.dumps({"code": "0", "data": []})

    okx = OKXSpotClient(api_key="k", api_secret="s", passphrase="p", transport=_fake_okx_transport)
    monkeypatch.setattr("quant_system.engine.runner.get_vault_for_secrets_path", lambda _p: _DummyVault(enrolled=True, sealed=False))
    okx_broker = LiveBroker(okx, ledger_path=tmp_path / "okx_live_ledger.json", clock=lambda: now)
    okx_broker.sync()
    runner = TradingRunner(
        mode="live",
        broker=okx_broker,
        market_client=okx,
        settings=Settings(mode="live", universe=("BTCUSDT",), strategy_mode="core_index", capital_usd=100.0),
        journal=Journal(tmp_path / "logs"),
        status_path=tmp_path / "status.json",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        swing_state_path=tmp_path / "swing.json",
        alpha_state_path=tmp_path / "alpha.json",
        secrets_path=tmp_path / "sec.dpapi",
        clock=lambda: now,
    )
    q_btc = Quote(symbol="BTCUSDT", bid=50_000.0, ask=50_005.0, last=50_002.0, timestamp=now)
    intent = OrderIntent(symbol="BTCUSDT", side="BUY", quote=q_btc, desired_notional=80.0, reason="test_okx_cid")
    st = RiskState(
        now=now, kill_switch_active=False, cash=10_000.0, positions={}, open_orders=[],
        orders_today=0, daily_pnl=0.0, llm_fresh=True, llm_lights={"BTCUSDT": "green"},
    )
    assert runner._execute_intent(intent, st, now, stopped_out=False) is True  # noqa: SLF001
    assert captured_clordids and captured_clordids[0].isalnum() and len(captured_clordids[0]) <= 32


def test_1a_p0_2_paper_broker_locked_concurrency_and_low_price_precision(tmp_path: Path) -> None:
    """[1A-P0-2 & 3B-P0-3 Part B] PaperBroker 加锁互斥 + runner 启用 _broker_lock + 自适应价格精度。"""
    runner_src = (REPO_ROOT / "quant_system" / "engine" / "runner.py").read_text(encoding="utf-8")
    assert "with self._broker_lock" in runner_src

    ledger_path = tmp_path / "paper_race.json"
    ks_path = tmp_path / "KILL_SWITCH"
    now = datetime(2026, 12, 21, 15, 0, 0, tzinfo=timezone.utc)
    broker = PaperBroker(ledger_path=ledger_path, initial_capital=1_000_000.0, clock=lambda: now)
    runner = TradingRunner(
        mode="paper",
        broker=broker,
        market_client=_DummyMarketClient({}),
        settings=Settings(mode="paper", universe=("SPY",)),
        journal=Journal(tmp_path / "logs"),
        status_path=tmp_path / "status.json",
        kill_switch_path=ks_path,
        swing_state_path=tmp_path / "swing.json",
        alpha_state_path=tmp_path / "alpha.json",
        clock=lambda: now,
    )
    enable_kill_switch("race test", path=ks_path)

    resurrected_ids: list[str] = []
    race_errors: list[str] = []
    q_spy = Quote(symbol="SPY", bid=100.0, ask=101.0, last=100.5, timestamp=now)

    def _worker_submit_sync() -> None:
        for _ in range(80):
            try:
                broker.submit_limit("SPY", "BUY", 1.0, 90.0)
                broker.sync({"SPY": q_spy})
            except Exception as exc:  # noqa: BLE001
                race_errors.append(f"submit_sync:{type(exc).__name__}:{exc}")

    def _worker_kill_cancel() -> None:
        for _ in range(100):
            try:
                before_ids = {o.order_id for o in broker.open_orders() if o.side == "BUY"}
                runner.cancel_open_buy_orders_on_kill(now)
                cancelled = set(runner._kill_cancelled_order_ids)  # noqa: SLF001
                after_ids = {o.order_id for o in broker.open_orders() if o.side == "BUY"}
                reappeared = (before_ids & cancelled) & after_ids
                if reappeared:
                    resurrected_ids.extend(sorted(reappeared))
            except Exception as exc:  # noqa: BLE001
                race_errors.append(f"kill_cancel:{type(exc).__name__}:{exc}")

    t1 = threading.Thread(target=_worker_submit_sync)
    t2 = threading.Thread(target=_worker_kill_cancel)
    t1.start()
    t2.start()
    t1.join(timeout=15.0)
    t2.join(timeout=15.0)
    assert race_errors == []
    assert resurrected_ids == []

    # [3B-P0-3 Part B] 低价币 px=0.002 与 半价差 px=100.015 不再丢失精度；NaN 拒单；fee_bps 计入现金检查
    pb_prec = PaperBroker(ledger_path=tmp_path / "paper_prec.json", initial_capital=1_000.0, fee_bps=10.0, clock=lambda: now)
    pb_prec.submit_limit("PEPEUSDT", "BUY", 50_000.0, 0.002)
    pb_prec.sync({"PEPEUSDT": Quote("PEPEUSDT", 0.001999, 0.002, 0.002, now)})
    assert len(pb_prec.fills()) == 1
    assert pb_prec.fills()[0]["price"] == pytest.approx(0.002)

    pb_prec.submit_limit("SPY", "BUY", 1.0, 100.015)
    pb_prec.sync({"SPY": Quote("SPY", 99.985, 100.015, 100.0, now)})
    assert pb_prec.fills()[-1]["price"] == pytest.approx(100.015)

    with pytest.raises(BrokerError):
        pb_prec.submit_limit("PEPEUSDT", "BUY", 1.0, float("nan"))
    with pytest.raises(BrokerError):
        pb_prec.submit_limit("SPY", "BUY", 10.0, 100.0)


def test_1a_p0_3_velocity_breaker_preserves_hard_stop_and_exit_reject_blocks_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, automatic_history
) -> None:
    """[1A-P0-3] 9 笔硬止损 SELL 豁免流速熔断与金库封存；退场 SELL 被拒必须阻断同周期新开仓 BUY。"""
    now = datetime(2026, 12, 21, 15, 30, 0, tzinfo=timezone.utc)
    sec_dir = tmp_path / "sec"
    sec_dir.mkdir(parents=True, exist_ok=True)
    vault = SovereignVault(vault_path=sec_dir / "sovereign-vault.pqv")
    _enroll_test_vault(vault, "StrongPassword!123456")
    monkeypatch.setattr("quant_system.engine.runner.get_vault_for_secrets_path", lambda _p: vault)

    syms = [f"STK{i}" for i in range(9)]
    positions = {s: Position(symbol=s, quantity=10.0, avg_price=100.0) for s in syms}
    quotes = {s: Quote(symbol=s, bid=85.0, ask=85.1, last=85.05, timestamp=now) for s in syms}

    class _StubLiveBroker:
        def __init__(self) -> None:
            self.submitted: list[tuple[str, str, float, float]] = []

        def sync(self, quotes_arg=None) -> None:
            return

        def positions(self) -> dict[str, Position]:
            return dict(positions)

        def open_orders(self) -> list[OpenOrder]:
            return []

        def cash(self) -> float:
            return 50_000.0

        def available_cash(self) -> float:
            return 50_000.0

        def fills(self) -> list[dict[str, Any]]:
            return []

        def daily_realized_pnl(self) -> float:
            return 0.0

        def orders_today(self) -> int:
            return 0

        def mark_equity(self, quotes_arg=None) -> float:
            return 50_000.0 + sum(p.quantity * 85.0 for p in positions.values())

        def submit_limit(self, symbol: str, side: str, qty: float, limit_price: float, **kwargs: Any) -> str:
            self.submitted.append((symbol, side, qty, limit_price))
            return f"ORD-{len(self.submitted)}"

        def cancel(self, order_id: str) -> None:
            return

    ks_path = tmp_path / "KILL_SWITCH"
    vb = OrderVelocityBreaker(venue="tradfi", max_orders_per_minute=8, kill_switch_path=ks_path)
    broker_a = _StubLiveBroker()
    runner_a = TradingRunner(
        mode="live",
        broker=broker_a,
        market_client=_DummyMarketClient(quotes),
        settings=Settings(mode="live", universe=tuple(syms), intraday_stop_loss_pct=0.05,
                          strategy_mode="core_index", capital_usd=100.0),
        journal=Journal(tmp_path / "logs_a"),
        status_path=tmp_path / "status_a.json",
        kill_switch_path=ks_path,
        swing_state_path=tmp_path / "swing_a.json",
        alpha_state_path=tmp_path / "alpha_a.json",
        secrets_path=sec_dir / "app-secrets.dpapi",
        velocity_breaker=vb,
        clock=lambda: now,
    )
    runner_a.risk_filter._last_refresh = now  # noqa: SLF001
    runner_a.risk_filter._lights = {s: "GREEN" for s in syms}  # noqa: SLF001
    runner_a.run_cycle(force_active=True)

    assert len(broker_a.submitted) == 9
    assert vault.status()["sealed"] is False
    assert not ks_path.exists()

    # (b) 退场 SELL 被风控拒绝（返回 False）-> 必须写入 cycle_exit_error 阻断同周期 MSFT BUY
    pb = PaperBroker(ledger_path=tmp_path / "paper_exit_reject.json", initial_capital=20_000.0, clock=lambda: now)
    pb._ledger["positions"]["AAPL"] = {"quantity": 10.0, "avg_price": 100.0, "entry_time": now.isoformat()}  # noqa: SLF001
    pb._ledger["cash"] = 19_000.0  # noqa: SLF001
    pb._save()  # noqa: SLF001

    q_aapl = Quote(symbol="AAPL", bid=95.0, ask=95.05, last=95.02, timestamp=now)
    q_msft = Quote(symbol="MSFT", bid=20.0, ask=20.01, last=20.005, timestamp=now)

    class _DummyStrat:
        def evaluate(self, symbol, bars, now_arg, *, settings, position=None, available_cash=0.0, llm_light="green", stopped_out_today=False):
            if symbol == "AAPL" and position is not None:
                return Signal(symbol="AAPL", action="SELL", strength=1.0, reason="exit_signal", bar_time=now_arg, close=95.5)
            if symbol == "MSFT" and position is None:
                return Signal(symbol="MSFT", action="BUY", strength=1.0, reason="new_entry", bar_time=now_arg, close=20.05, target_notional=80.0)
            return None

    class _DummyRiskFilter:
        def needs_refresh(self, now_arg): return False
        def is_fresh(self, now_arg): return True
        def light_for(self, sym, now_arg): return "green"
        def snapshot(self, now_arg): return {"fresh": True}

    orig_check = check_order

    def _reject_aapl_sell(intent, state, settings):
        if intent.symbol == "AAPL" and intent.side == "SELL":
            return Rejected("AAPL", "SELL", "simulated exit reject")
        return orig_check(intent, state, settings)

    monkeypatch.setattr("quant_system.engine.runner.check_order", _reject_aapl_sell)
    runner_b = TradingRunner(
        mode="paper",
        broker=pb,
        market_client=_DummyMarketClient({"AAPL": q_aapl, "MSFT": q_msft}),
        strategy=_DummyStrat(),  # type: ignore[arg-type]
        risk_filter=_DummyRiskFilter(),  # type: ignore[arg-type]
        settings=Settings(mode="paper", strategy_mode="intraday", universe=("AAPL", "MSFT"), intraday_stop_loss_pct=0.0),
        journal=Journal(tmp_path / "logs_b"),
        status_path=tmp_path / "status_b.json",
        kill_switch_path=tmp_path / "KILL_SWITCH_B",
        swing_state_path=tmp_path / "swing_b.json",
        alpha_state_path=tmp_path / "alpha_b.json",
        clock=lambda: now,
    )
    runner_b.run_cycle(force_active=True)
    open_syms_sides = [(o.symbol, o.side) for o in pb.open_orders()]
    assert ("AAPL", "SELL") not in open_syms_sides
    assert ("MSFT", "BUY") not in open_syms_sides


def test_1a_p0_4_futures_risk_liq_precision_and_paper_nan(tmp_path: Path) -> None:
    """[1A-P0-4] 低价币强平价保留 8 位有效数字拦截违规杠杆；FuturesPaperBroker 先检 NaN 且盯市忽略 NaN。"""
    guard = FuturesRiskGuard()
    chk = guard.evaluate_entry(
        symbol="MEMEUSDT",
        side="LONG",
        entry_price=4e-7,
        stop_price=2.8e-7,
        requested_leverage=30,
        allow_high_leverage_sandbox=True,
        equity_usd=1000.0,
        available_balance_usd=1000.0,
        kill_switch_path=tmp_path / "KILL_SWITCH",
    )
    assert chk.liquidation_price > 0.0
    assert chk.effective_leverage == 1
    assert "AUTO_DELEVERAGE_FOR_LIQ_BUFFER" in chk.triggered_locks

    chk_reject = guard.evaluate_entry(
        symbol="MEMEUSDT",
        side="LONG",
        entry_price=4e-7,
        stop_price=1.8e-7,
        requested_leverage=30,
        allow_high_leverage_sandbox=True,
        equity_usd=1000.0,
        available_balance_usd=1000.0,
        kill_switch_path=tmp_path / "KILL_SWITCH",
    )
    assert chk_reject.liquidation_price > 0.0
    assert chk_reject.approved is False
    assert "LIQUIDATION_BUFFER_BREACH" in chk_reject.triggered_locks

    fpb = FuturesPaperBroker(ledger_path=tmp_path / "futures_paper.json", initial_capital=1000.0)
    assert fpb.open_position(symbol="BTCUSDT", side="LONG", entry_price=50_000.0, stop_price=48_000.0, requested_leverage=3)["ok"] is True
    close_res = fpb.close_position("BTCUSDT", exit_price=float("nan"))
    assert close_res["ok"] is False
    assert "BTCUSDT" in fpb.state["positions"]

    fpb.step_market_marks({"BTCUSDT": float("nan")})
    assert math.isfinite(float(fpb.state["unrealized_pnl_usd"]))
    assert float(fpb.state["positions"]["BTCUSDT"]["mark_price"]) == pytest.approx(50_000.0)
    assert float(fpb.state["equity_usd"]) > 0.0


def test_1a_p1_2_gate_and_live_broker_sell_isolation(tmp_path: Path) -> None:
    """[1A-P1-2] KILL_SWITCH 宽点差下放行 SELL 且拦 BUY；A 标的未决 BUY 不阻断 B 标的保护性 SELL。"""
    now = datetime(2026, 12, 21, 15, 0, 0, tzinfo=timezone.utc)
    q_wide = Quote(symbol="SPY", bid=99.0, ask=100.0, last=99.5, timestamp=now)
    st = RiskState(
        now=now,
        kill_switch_active=True,
        cash=1000.0,
        positions={"SPY": Position(symbol="SPY", quantity=10.0, avg_price=105.0)},
        open_orders=[],
        orders_today=0,
        daily_pnl=0.0,
        llm_fresh=True,
        llm_lights={"SPY": "RED"},
    )
    dec_sell = check_order(OrderIntent(symbol="SPY", side="SELL", quote=q_wide, desired_quantity=10.0, reason="kill_exit"), st, Settings(mode="live"))
    assert type(dec_sell).__name__ == "Approved"

    st_buy = RiskState(
        now=now, kill_switch_active=False, cash=10_000.0, positions={}, open_orders=[],
        orders_today=0, daily_pnl=0.0, llm_fresh=True, llm_lights={"SPY": "green"},
    )
    dec_buy = check_order(OrderIntent(symbol="SPY", side="BUY", quote=q_wide, desired_notional=100.0, reason="entry"), st_buy, Settings(mode="live"))
    assert type(dec_buy).__name__ == "Rejected"

    # LiveBroker: AAPL 存在重启未决 BUY 意图，不得阻断 MSFT 保护性 SELL；新 BUY 仍被阻断
    ledger_p = tmp_path / "live_iso.json"
    submitted: list[tuple[str, str]] = []

    class _StubEquityBroker:
        market_track = "us_equity"

        def account_snapshot(self, acct_hash=None):
            return "H1", 10_000.0, {"MSFT": Position("MSFT", 5.0, 400.0, 2000.0)}

        def open_orders(self, acct_hash=None, *, now=None):
            return []

        def place_limit(self, acct_hash, sym, side, qty, px, **kw):
            submitted.append((sym, side))
            return f"ORD-{len(submitted)}"

        def get_order_status(self, acct_hash, oid):
            return "WORKING", 0.0

    lb = LiveBroker(_StubEquityBroker(), ledger_path=ledger_p, clock=lambda: now)
    lb.sync()
    lb._ledger["pending_intents"]["UNRESBUY1"] = {  # noqa: SLF001
        "client_intent_id": "UNRESBUY1",
        "symbol": "AAPL",
        "side": "BUY",
        "quantity": 1.0,
        "limit_price": 200.0,
        "status": "UNKNOWN",
        "created_at": now.isoformat(),
    }
    lb._save()  # noqa: SLF001

    lb_rst = LiveBroker(_StubEquityBroker(), ledger_path=ledger_p, clock=lambda: now + timedelta(seconds=5))
    with pytest.raises(BrokerError):
        lb_rst.submit_limit("MSFT", "BUY", 1.0, 400.0)
    oid_sell = lb_rst.submit_limit("MSFT", "SELL", 5.0, 399.0)
    assert oid_sell == "ORD-1"
    assert submitted == [("MSFT", "SELL")]


def test_1b_p0_b1_binance_perp_protected_entry_naked_position() -> None:
    """[1B-P0-B1] baseline=None + STOP -2022 + cancel CANCELED/0 时仍须二次查仓并发 PQRB 市价回滚。"""
    sent_orders: list[dict[str, str]] = []
    pos_calls = 0

    def _transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float):
        nonlocal pos_calls
        if "/fapi/v1/exchangeInfo" in url:
            return json.dumps({
                "symbols": [{
                    "symbol": "BTCUSDT", "contractType": "PERPETUAL", "status": "TRADING",
                    "baseAsset": "BTC", "quoteAsset": "USDT", "maintMarginPercent": "0.5",
                    "filters": [
                        {"filterType": "PRICE_FILTER", "tickSize": "0.1"},
                        {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001"},
                        {"filterType": "MIN_NOTIONAL", "notional": "5"},
                    ],
                }]
            })
        if "/fapi/v1/marginType" in url or "/fapi/v1/leverage" in url:
            return json.dumps({"code": 200, "msg": "success"})
        if "/fapi/v2/positionRisk" in url:
            pos_calls += 1
            if pos_calls == 1:
                raise TimeoutError("simulated positionRisk timeout on baseline query")
            return json.dumps([{"symbol": "BTCUSDT", "positionAmt": "0.050"}])
        if "/fapi/v1/order" in url and method == "POST":
            qs = url.split("?", 1)[1] if "?" in url else ""
            params = dict(p.split("=", 1) for p in qs.split("&") if "=" in p)
            sent_orders.append(params)
            if params.get("type") == "LIMIT":
                return json.dumps({"orderId": 1001, "status": "NEW", "executedQty": "0"})
            if params.get("type") == "STOP_MARKET":
                raise BrokerError("rejected", "Binance -2022: ReduceOnly Order is rejected")
            return json.dumps({"orderId": 9999, "status": "FILLED", "executedQty": params.get("quantity", "0")})
        if "/fapi/v1/order" in url and method == "DELETE":
            return json.dumps({"orderId": 1001, "status": "CANCELED", "executedQty": "0"})
        return "{}"

    ex = BinanceOmniAdapter(api_key="k", api_secret="s", transport=_transport)
    with pytest.raises(BrokerError):
        ex.place_maker_protected_entry(
            symbol="BTCUSDT",
            side="LONG",
            quantity=0.05,
            leverage=5,
            limit_price=50_000.0,
            stop_price=48_000.0,
        )

    assert pos_calls >= 2
    market_rollbacks = [
        o for o in sent_orders
        if o.get("type") == "MARKET" and o.get("side") == "SELL" and o.get("reduceOnly") == "true"
    ]
    assert len(market_rollbacks) == 1
    assert float(market_rollbacks[0]["quantity"]) == pytest.approx(0.05)
    assert market_rollbacks[0].get("newClientOrderId", "").startswith("PQRB")


def test_1b_p0_b2_okx_gate_kucoin_contract_unit_confusion(tmp_path: Path) -> None:
    """[1B-P0-B2] OKX/Gate/KuCoin/WS 出口统一基础币数量；上游对账不再二次乘 ct_val；BTC fallback 保持 [1.0]。"""
    def _okx_tx(method: str, url: str, headers: dict, body: bytes | None, timeout: float):
        if "/api/v5/public/instruments" in url:
            return json.dumps({"code": "0", "data": [{
                "instId": "DOGE-USDT-SWAP", "state": "live", "ctVal": "1000", "tickSz": "0.0001", "lotSz": "1", "minSz": "1"
            }]})
        if "/api/v5/trade/orders-pending" in url:
            return json.dumps({"code": "0", "data": [{
                "instId": "DOGE-USDT-SWAP", "ordId": "O1", "clOrdId": "CID1", "side": "buy",
                "ordType": "post_only", "state": "partially_filled", "sz": "20", "accFillSz": "10", "px": "0.1"
            }]})
        if "/api/v5/trade/order" in url and method == "GET":
            return json.dumps({"code": "0", "data": [{
                "instId": "DOGE-USDT-SWAP", "ordId": "O1", "clOrdId": "CID1", "side": "buy",
                "ordType": "post_only", "state": "canceled", "sz": "20", "accFillSz": "10", "px": "0.1"
            }]})
        if "/api/v5/account/balance" in url:
            return json.dumps({"code": "0", "data": [{"totalEq": "10000", "details": [{"availEq": "9000"}]}]})
        if "/api/v5/account/positions" in url:
            return json.dumps({"code": "0", "data": [{
                "instId": "DOGE-USDT-SWAP", "pos": "10", "avgPx": "0.1", "markPx": "0.1", "liqPx": "0.05", "lever": "3", "mgnMode": "isolated"
            }]})
        return json.dumps({"code": "0", "data": []})

    okx = OKXOmniAdapter(api_key="k", api_secret="s", passphrase="p", transport=_okx_tx)
    okx.exchange_info()
    st = okx.get_entry_order_status("DOGEUSDT", order_id="O1")
    open_ords = okx.list_open_orders("DOGEUSDT")
    assert st["filled_quantity"] == pytest.approx(10_000.0)
    assert st["filled_contracts"] == pytest.approx(10.0)
    assert open_ords[0]["quantity"] == pytest.approx(20_000.0)
    assert open_ords[0]["filled_quantity"] == pytest.approx(10_000.0)

    ws_pos_ok = parse_private_ws_event(
        "okx",
        {"arg": {"channel": "positions"}, "data": [{"instId": "DOGE-USDT-SWAP", "pos": "10", "avgPx": "0.1", "upl": "5"}]},
        ct_vals={"DOGEUSDT": 1000.0},
    )
    assert len(ws_pos_ok) == 1 and isinstance(ws_pos_ok[0], PositionSyncEvent)
    assert ws_pos_ok[0].quantity == pytest.approx(10_000.0)
    ws_pos_drop = parse_private_ws_event(
        "okx",
        {"arg": {"channel": "positions"}, "data": [{"instId": "DOGE-USDT-SWAP", "pos": "10", "avgPx": "0.1", "upl": "5"}]},
    )
    assert ws_pos_drop == []

    reduced_btc: list[float] = []

    class _MockOKXBTCFallback:
        _meta_cache = {"BTCUSDT": {"ct_val": 0.01}}
        filled = 0.0

        def get_entry_order_status(self, symbol: str, *, order_id: str | None = None, client_order_id: str | None = None):
            return {"found": True, "status": "FILLED", "terminal": True, "filled_quantity": self.filled,
                    "order_id": "OBTC", "symbol": symbol, "client_order_id": "AXBTC1", "side": "BUY", "quantity": 1.0}

        def list_open_orders(self, symbol: str | None = None):
            return []

        def account_summary(self):
            return {"status": "ready", "positions": [{"symbol": "BTCUSDT", "side": "LONG", "quantity": 1.0, "contracts": 100.0}]}

        def reduce_position(self, symbol: str, side: str, quantity: float, *, client_order_id: str | None = None):
            reduced_btc.append(float(quantity))
            return {"ok": True}

    fsm = ConvexityExecutionFSM("okx", state_path=tmp_path / "fsm_okx.json", attribution_path=tmp_path / "attr.json")
    intent_btc = {
        "venue": "okx", "symbol": "BTCUSDT", "side": "LONG", "quantity": 1.0,
        "client_order_id": "AXBTC1", "confirmed_filled_qty": 0.0,
        "baseline_position_known": True, "baseline_position_long": 0.0, "baseline_position_short": 0.0,
    }
    btc = _MockOKXBTCFallback()
    # 只有仓位变化而查单显示零成交，不能拿整笔持仓代替本单成交量。
    assert not _reconcile_crypto_pending_intent(
        btc, fsm, "BTCUSDT", intent_btc,
        rt_cfg=load_runtime_config(tmp_path / "nonexistent_cfg.json"),
        live_executions=[], live_errors=[], step_events=[],
    )
    assert reduced_btc == []
    assert "BTCUSDT" in fsm.state["pending_live_intents"]
    btc.filled = 1.0
    _reconcile_crypto_pending_intent(
        btc, fsm, "BTCUSDT", intent_btc,
        rt_cfg=load_runtime_config(tmp_path / "nonexistent_cfg.json"),
        live_executions=[], live_errors=[], step_events=[],
    )
    assert reduced_btc == [1.0]

    reduced_doge: list[float] = []

    class _MockOKXDOGERound2:
        _meta_cache = {"DOGEUSDT": {"ct_val": 1000.0}}

        def get_entry_order_status(self, symbol: str, *, order_id: str | None = None, client_order_id: str | None = None):
            return {"found": True, "status": "CANCELED", "terminal": True, "filled_quantity": 10_000.0,
                    "order_id": "ODOGE", "symbol": symbol, "client_order_id": "AXDOGE1", "side": "BUY", "quantity": 20_000.0}

        def list_open_orders(self, symbol: str | None = None):
            return []

        def account_summary(self):
            return {"status": "ready", "positions": [{"symbol": "DOGEUSDT", "side": "LONG", "quantity": 10_000.0, "contracts": 10.0}]}

        def reduce_position(self, symbol: str, side: str, quantity: float, *, client_order_id: str | None = None):
            reduced_doge.append(float(quantity))
            return {"ok": True}

    intent_doge = {
        "venue": "okx", "symbol": "DOGEUSDT", "side": "LONG", "quantity": 20_000.0,
        "client_order_id": "AXDOGE1", "confirmed_filled_qty": 10_000.0,
        "baseline_position_known": True, "baseline_position_long": 0.0, "baseline_position_short": 0.0,
    }
    _reconcile_crypto_pending_intent(
        _MockOKXDOGERound2(), fsm, "DOGEUSDT", intent_doge,
        rt_cfg=load_runtime_config(tmp_path / "nonexistent_cfg.json"),
        live_executions=[], live_errors=[], step_events=[],
    )
    assert reduced_doge == [10_000.0]

    def _gate_tx(method: str, url: str, headers: dict, body: bytes | None, timeout: float):
        if "/api/v4/futures/usdt/contracts" in url:
            return json.dumps([{"name": "BTC_USDT", "quanto_multiplier": "0.0001", "order_price_round": "0.1"}])
        if "/api/v4/futures/usdt/accounts" in url:
            return json.dumps({"total": "10000", "unrealised_pnl": "0", "available": "9000"})
        if "/api/v4/futures/usdt/positions" in url:
            return json.dumps([{"contract": "BTC_USDT", "size": "500", "entry_price": "50000", "mark_price": "50000", "leverage": "3"}])
        return "[]"

    gate = GateIOOmniAdapter(api_key="k", api_secret="s", transport=_gate_tx)
    gate.exchange_info()
    g_sum = gate.account_summary()
    assert g_sum["positions"][0]["quantity"] == pytest.approx(0.05)
    assert g_sum["positions"][0]["contracts"] == pytest.approx(500.0)

    def _kucoin_tx(method: str, url: str, headers: dict, body: bytes | None, timeout: float):
        if "/api/v1/contracts/active" in url:
            return json.dumps({"code": "200000", "data": [{"symbol": "XBTUSDTM", "multiplier": 0.001, "tickSize": 0.1, "lotSize": 1}]})
        if "/api/v1/account-overview" in url:
            return json.dumps({"code": "200000", "data": {"accountEquity": 10000, "unrealisedPNL": 0, "availableBalance": 9000}})
        if "/api/v1/positions" in url:
            return json.dumps({"code": "200000", "data": [{"symbol": "XBTUSDTM", "currentQty": 50, "avgEntryPrice": 50000, "markPrice": 50000, "realLeverage": 3}]})
        return json.dumps({"code": "200000", "data": {}})

    kucoin = KuCoinOmniAdapter(api_key="k", api_secret="s", passphrase="p", transport=_kucoin_tx)
    kucoin.exchange_info()
    k_sum = kucoin.account_summary()
    assert k_sum["positions"][0]["quantity"] == pytest.approx(0.05)
    assert k_sum["positions"][0]["contracts"] == pytest.approx(50.0)


def test_1b_p0_b3_sync_dynamic_stop_order_broken() -> None:
    """[1B-P0-B3] 先挂新 reduceOnly 止损确认成功再撤旧；新单失败绝不撤旧；sync_live_fsm_events 连通动态止损。"""
    bn_calls: list[str] = []

    def _bn_tx(method: str, url: str, headers: dict, body: bytes | None, timeout: float):
        if "/fapi/v1/order" in url and method == "POST":
            bn_calls.append("POST_STOP")
            assert "reduceOnly=true" in url
            return json.dumps({"orderId": 2002, "status": "NEW"})
        if "/fapi/v1/order" in url and method == "DELETE":
            bn_calls.append("DELETE_OLD")
            assert "orderId=1001" in url
            return json.dumps({"orderId": 1001, "status": "CANCELED"})
        return "{}"

    real_adapter = BinanceOmniAdapter(api_key="k", api_secret="s", transport=_bn_tx)
    real_adapter.futures._meta_cache["BTCUSDT"] = {"step_size": 0.001, "tick_size": 0.1}  # noqa: SLF001
    mgr = PrivateExecutionSyncManager("binance")
    mgr.active_stop_orders["BTCUSDT"] = {"order_id": "1001"}
    res_real = mgr.sync_dynamic_stop_order(
        real_adapter, symbol="BTCUSDT", position_side="LONG", quantity=0.1, new_stop_price=49_000.0,
    )
    assert res_real["ok"] is True and res_real["canceled_old"] is True and res_real["new_order_id"] == "2002"
    assert bn_calls == ["POST_STOP", "DELETE_OLD"]

    events: list[str] = []

    class _MockStopAdapter:
        def cancel_order(self, sym: str, oid: str) -> None:
            events.append(f"canceled:{sym}:{oid}")

        def place_stop_market_order(self, **kwargs: Any) -> dict[str, Any]:
            events.append("place_stop_attempted")
            raise BrokerError("rejected", "-2021 Order would immediately trigger")

    mgr2 = PrivateExecutionSyncManager("binance")
    mgr2.active_stop_orders["BTCUSDT"] = {"order_id": "OLD_SL_99"}
    res_mock = mgr2.sync_dynamic_stop_order(
        _MockStopAdapter(), symbol="BTCUSDT", position_side="LONG", quantity=0.1, new_stop_price=50_100.0,
    )
    assert res_mock["ok"] is False and res_mock["canceled_old"] is False
    assert events == ["place_stop_attempted"]
    assert mgr2.active_stop_orders["BTCUSDT"]["order_id"] == "OLD_SL_99"

    placed_stops: list[float] = []
    canceled_stops: list[str] = []

    class _FakeLiveStopEx:
        def __init__(self) -> None:
            self._seq = 0

        def place_stop_market_order(self, **kwargs: Any) -> dict[str, Any]:
            self._seq += 1
            placed_stops.append(float(kwargs["stop_price"]))
            return {"orderId": f"SL-{self._seq}", "status": "NEW"}

        def cancel_order(self, sym: str, oid: str) -> dict[str, str]:
            canceled_stops.append(oid)
            return {"orderId": oid, "status": "CANCELED"}

    stop_mgr = PrivateExecutionSyncManager("binance")
    fake_ex = _FakeLiveStopEx()
    pos_map = {"BTCUSDT": {"side": "LONG", "quantity": 0.1, "server_stop_price": 49_000.0, "stop_order_id": "INIT_SL"}}
    exec_log: list[dict[str, Any]] = []
    err_log: list[str] = []
    sync_live_fsm_events(
        fake_ex, [{"event": "HALF_RISK_ARMED", "symbol": "BTCUSDT", "new_stop": 49_500.0}],
        live_armed=True, live_executions=exec_log, live_errors=err_log,
        positions=pos_map, pre_positions={"BTCUSDT": {"side": "LONG", "quantity": 0.1, "server_stop_price": 49_000.0}},
        venue_id="binance", stop_sync_mgr=stop_mgr,
    )
    assert err_log == [] and placed_stops == [49_500.0] and canceled_stops == ["INIT_SL"]
    assert pos_map["BTCUSDT"]["stop_order_id"] == "SL-1"

    sync_live_fsm_events(
        fake_ex, [], live_armed=True, live_executions=exec_log, live_errors=err_log,
        positions={"BTCUSDT": {"side": "LONG", "quantity": 0.1, "server_stop_price": 51_200.0, "stop_order_id": "SL-1"}},
        pre_positions={"BTCUSDT": {"side": "LONG", "quantity": 0.1, "server_stop_price": 49_500.0}},
        venue_id="binance", stop_sync_mgr=stop_mgr,
    )
    assert err_log == [] and placed_stops == [49_500.0, 51_200.0] and canceled_stops == ["INIT_SL", "SL-1"]


def test_1b_p0_b4_pure_math_cta_live_routes_to_five_regime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """[1B-P0-B4] pure_math_cta 开启 allow_live_execution=True 须 Fail-Closed 拦截，paper 无 adapter 走 CTA。"""
    rt = tmp_path / "rt"
    rt.mkdir(parents=True, exist_ok=True)
    cfg_path = rt / "user_config.json"
    ks_path = rt / "KILL_SWITCH"
    state_path = rt / "alpha_x_live_state.json"
    attr_path = rt / "attr.json"
    paper_ledger_path = rt / "futures_paper_ledger.json"

    cfg_path.write_text(json.dumps({
        "active_domain": "crypto",
        "venue": "binance",
        "execution_mode": "live",
        "live_auto_trade_enabled": True,
        "dry_run_orders": False,
        "crypto_strategy_mode": "pure_math_cta",
        "futures_live_capital_cap_usd": 5000.0,
        "futures_leverage": 3,
        "futures_margin_mode": "ISOLATED",
        "crypto_ws_fast_mode": False,
        "crypto_reconcile_enabled": False,
    }), encoding="utf-8")
    paper_ledger_path.write_text(json.dumps({
        "wallet_balance_usd": 10000.0,
        "fills": [{"symbol": "BTCUSDT", "action": "CLOSE_LONG", "pnl_usd": 10.0} for _ in range(5)],
    }), encoding="utf-8")

    class _MockAdapter:
        profile = ExchangeProfile(
            venue_id="binance", display_name="MockBinance", display_name_zh="MockBinance",
            domain="crypto", perp_api_label="USDT-M", supports_perpetuals=True,
            supports_tradfi_perps=False, supports_options=False, supports_alpha_pool=False,
            supports_funding_arb=False, maker_fee_bps=2.0, taker_fee_bps=5.0,
        )

        def has_credentials(self) -> bool: return True
        def list_open_orders(self, symbol: str | None = None): return []
        def account_summary(self): return {"status": "ready", "margin_balance_usd": 5000.0, "available_balance_usd": 5000.0, "positions": []}

    cta_called: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "quant_system.prism_core.alpha_x.pure_math_cta_crypto.run_crypto_pure_math_cta_cycle",
        lambda **kw: cta_called.append(kw) or {"strategy_mode": "pure_math_cta"},
    )
    monkeypatch.setattr("quant_system.prism_core.alpha_x.crypto_runner.get_vault_for_secrets_path", lambda _p: _DummyVault(enrolled=False, sealed=False))
    monkeypatch.setattr("quant_system.prism_core.alpha_x.crypto_runner.crypto_attribution_path", lambda _v: attr_path)

    res_live = run_alpha_x_cycle(
        venue_id="binance", symbols=["BTCUSDT"], allow_live_execution=True, adapter=_MockAdapter(),
        runtime_config_path=cfg_path, kill_switch_path=ks_path, state_path=state_path,
        attribution_path=attr_path, futures_paper_ledger_path=paper_ledger_path, secrets_path=tmp_path / "sec.dpapi",
    )
    assert res_live.get("ok") is False
    assert res_live.get("strategy_mode") == "pure_math_cta"
    assert res_live.get("error") == "pure_math_cta_live_unsupported"
    assert res_live.get("live_armed") is False
    assert "pulse_kernel" not in (res_live.get("state") or {})

    res_paper = run_alpha_x_cycle(
        venue_id="binance", symbols=["BTCUSDT"], allow_live_execution=False, adapter=None,
        runtime_config_path=cfg_path, kill_switch_path=ks_path, state_path=state_path,
        attribution_path=attr_path, futures_paper_ledger_path=paper_ledger_path, secrets_path=tmp_path / "sec.dpapi",
    )
    assert len(cta_called) == 1
    assert res_paper.get("strategy_mode") == "pure_math_cta"


def test_1b_p0_b5_ws_stream_poll_omni_attribute_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """[1B-P0-B5] CryptoRealtimeFeed._poll_omni_http_once 使用 self.symbols 正常刷新行情。"""
    class _StubAdapter:
        def premium_index(self, symbol: str | None = None):
            return {"BTCUSDT": {"mark_price": 50_000.0, "index_price": 50_000.0}}

    monkeypatch.setattr("quant_system.venues.perps.registry.get_omni_adapter", lambda *a, **kw: _StubAdapter())
    feed = CryptoRealtimeFeed("bitget", ["BTCUSDT"])
    feed._poll_omni_http_once()  # noqa: SLF001
    snaps = feed.all_snapshots()
    assert "BTCUSDT" in snaps
    assert snaps["BTCUSDT"]["mark_price"] == pytest.approx(50_000.0)

# ============================================================================

# Batch D (Shard 4 + Shard 5): Security, Supervisor & Desktop Contracts (9 tests)

# ============================================================================

def test_4_p0_1_left_track_freeze_override_blocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """[4-P0-1] 90 天左轨冻结期内，HTTP 请求体携带任何 override 标志均必须硬拒 403 LEFT_TRACK_FROZEN。"""
    srv = _make_sandbox_server(tmp_path, monkeypatch)
    rt = Path(srv.runtime_config_path).parent
    (rt / "paper_freeze_baseline.json").write_text(
        json.dumps(
            {
                "frozen_utc": "2026-12-01T00:00:00Z",
                "gate_90d_target_utc": "2027-03-15T00:00:00Z",
                "tradfi_strategy_locked": "etf_dual_momentum",
                "crypto_strategy_locked": "pure_math_cta",
            }
        ),
        encoding="utf-8",
    )
    Path(srv.runtime_config_path).write_text(
        json.dumps(
            {
                "strategy_mode": "etf_dual_momentum",
                "crypto_strategy_mode": "pure_math_cta",
                "risk_overrides": {"paper_slippage_bps": 10.0},
            }
        ),
        encoding="utf-8",
    )

    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        port = srv.server_port
        st, auth_st = _http_json(port, "GET", "/api/auth/status")
        assert st == 200
        hdrs = {"Origin": f"http://127.0.0.1:{port}", "X-PrismQuant-Token": auth_st["csrf_token"]}
        patch = {"strategy_mode": "intraday_pulse", "risk_overrides": {"paper_slippage_bps": 0.0}}

        for key in ("override_left_track_freeze", "allow_freeze_override", "emergency_freeze_override"):
            st_ovr, res_ovr = _http_json(port, "POST", "/api/settings", {**patch, key: True}, headers=hdrs)
            assert st_ovr == 403 and res_ovr.get("code") == "LEFT_TRACK_FROZEN", (key, st_ovr, res_ovr)

        saved_cfg = json.loads(Path(srv.runtime_config_path).read_text(encoding="utf-8"))
        assert saved_cfg["strategy_mode"] == "etf_dual_momentum"
        assert float(saved_cfg["risk_overrides"]["paper_slippage_bps"]) == 10.0
    finally:
        srv.shutdown()
        srv.server_close()


def test_4_p0_2_custom_strategy_ast_blocks_io_and_pickle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """[4-P0-2] 自定义策略 AST 沙箱必须拦截 pandas/numpy/scipy I/O 与反序列化调用及别名导入。"""
    srv = _make_sandbox_server(tmp_path, monkeypatch)
    out_csv = (tmp_path / "sandbox_escape_poc.csv").resolve()
    _assert_isolated_path(out_csv)

    malicious_code = f'''"""test_escape"""
import pandas as pd

STRATEGY_NAME = "ReproEscapeTest"
STRATEGY_ID = "repro_escape_test_only"

pd.DataFrame({{"pwned": [1337]}}).to_csv(r"{str(out_csv)}", index=False)

def compute_target_weights(bars, positions, equity, settings):
    return {{}}
'''
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        port = srv.server_port
        _, auth_st = _http_json(port, "GET", "/api/auth/status")
        hdrs = {"Origin": f"http://127.0.0.1:{port}", "X-PrismQuant-Token": auth_st["csrf_token"]}
        st_code, res = _http_json(
            port,
            "POST",
            "/api/strategies/custom/upload",
            {"filename": "repro_escape_test_only.py", "code": malicious_code},
            headers=hdrs,
        )
        assert st_code == 400 and res.get("ok") is False
        assert not out_csv.exists()
    finally:
        srv.shutdown()
        srv.server_close()

    # 追加拦截别名导入与属性引用（pickle / load / read_pickle / scipy.io）
    for src in (
        "from pandas import read_pickle\ndef compute_target_weights(bars, held): return {}",
        "import numpy as np\ndef compute_target_weights(bars, held):\n    return np.load('x.npy', allow_pickle=True)",
        "from scipy import io\ndef compute_target_weights(bars, held): return {}",
        "import pandas as pd\nf = pd.read_csv\ndef compute_target_weights(bars, held): return {}",
    ):
        assert audit_custom_strategy_source(src)["ok"] is False, src


def test_4_p0_3_factory_reset_requires_vault_auth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """[4-P0-3] SovereignVault 已注册时，即使 Dashboard 免登，/api/auth/factory-reset 也必须校验金库因子。"""
    srv = _make_sandbox_server(tmp_path, monkeypatch)
    vault_file = Path(srv.vault_path)
    _assert_isolated_path(vault_file)

    now_ts = float(int(time.time() // 30) * 30 + 5)
    totp_sec, _rk = _enroll_test_vault(srv.security_vault, "SuperStrongVaultPwd!999", now=now_ts - 60.0)
    assert vault_file.is_file()
    assert srv.security_vault.is_enrolled() is True
    assert srv.auth_manager.is_enabled() is False

    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        port = srv.server_port
        _, auth_st = _http_json(port, "GET", "/api/auth/status")
        hdrs = {"Origin": f"http://127.0.0.1:{port}", "X-PrismQuant-Token": auth_st["csrf_token"]}
        st_deny, res_deny = _http_json(
            port,
            "POST",
            "/api/auth/factory-reset",
            {"confirm_phrase": "RESET-PRISMQUANT"},
            headers=hdrs,
        )
        assert st_deny == 403 and res_deny.get("ok") is False
        assert res_deny.get("code") == "FACTORY_RESET_VAULT_AUTH_REQUIRED"
        assert vault_file.is_file(), "未提供金库 TOTP/恢复密钥时绝不能删除 .pqv"

        # 提供合法新鲜 TOTP 后应允许完成重置
        monkeypatch.setattr("quant_system.security.sovereign_vault.time.time", lambda: now_ts)
        monkeypatch.setattr("quant_system.security.totp_qr.time.time", lambda: now_ts)
        valid_code = compute_totp(totp_sec, timestamp=now_ts)
        st_ok, res_ok = _http_json(
            port,
            "POST",
            "/api/auth/factory-reset",
            {"confirm_phrase": "RESET-PRISMQUANT", "totp_code": valid_code},
            headers=hdrs,
        )
        assert st_ok == 200 and res_ok.get("ok") is True
        assert not vault_file.is_file()
    finally:
        srv.shutdown()
        srv.server_close()


def test_4_p0_4_init_supervisor_rejects_unrelated_python_pid(tmp_path: Path) -> None:
    """[4-P0-4] InitSupervisor 必须 Fail-Closed 拒绝无关 Python 进程（不误附着、不强杀）。"""
    assert _is_prismquant_process_pid(999_999_991) is False

    app_dir = tmp_path / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    _assert_isolated_path(app_dir)

    sleep_proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        assert _is_prismquant_process_pid(sleep_proc.pid) is False

        pid_file = role_pid_path(app_dir, "paper")
        pid_file.parent.mkdir(parents=True, exist_ok=True)
        pid_file.write_text(str(sleep_proc.pid), encoding="utf-8")

        st_file = sup_state_path(app_dir)
        st_file.parent.mkdir(parents=True, exist_ok=True)
        st_file.write_text(
            json.dumps(
                {
                    "schema": 1,
                    "app_dir": str(app_dir),
                    "services": {"paper": {"name": "paper", "pid": sleep_proc.pid, "status": "running"}},
                }
            ),
            encoding="utf-8",
        )

        sup = InitSupervisor(app_dir=app_dir)
        state = sup.start(
            ServiceSpec(name="paper", argv=[sys.executable, "-c", "import time; time.sleep(10)"]),
            attach=True,
        )
        try:
            assert state.attached is False
            assert state.pid != sleep_proc.pid
        finally:
            sup.stop("paper")

        # 写回无关 PID，验证 stop_from_state 拒绝误杀
        st_file.write_text(
            json.dumps(
                {
                    "schema": 1,
                    "app_dir": str(app_dir),
                    "services": {"paper": {"name": "paper", "pid": sleep_proc.pid, "status": "running"}},
                }
            ),
            encoding="utf-8",
        )
        stop_res = stop_from_state(app_dir=app_dir, force=True)
        assert "paper" not in stop_res["stopped"]
        assert sleep_proc.poll() is None, "严禁误杀无关 Python 进程"
    finally:
        if sleep_proc.poll() is None:
            sleep_proc.kill()
            sleep_proc.wait(timeout=3.0)


def test_4_p1_5_vault_verify_totp_admin_reset_succeeds(tmp_path: Path) -> None:
    """[4-P1-5] SovereignVault.verify_totp_for_admin_reset 检查实际 slots/totp_secret_b32，合法 TOTP 校验通过。"""
    vault_file = tmp_path / "sovereign-vault.pqv"
    _assert_isolated_path(vault_file)
    vault = SovereignVault(vault_path=vault_file)
    now_ts = float(int(time.time() // 30) * 30 + 5)
    totp_secret, _rk = _enroll_test_vault(vault, "VaultResetTest!1234", now=now_ts - 60.0)
    valid_code = compute_totp(totp_secret, timestamp=now_ts)
    assert vault.verify_totp_for_admin_reset(valid_code, now=now_ts) is True


def test_4_p1_9_options_chain_blocks_path_traversal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """[4-P1-9] /api/options/chain 与 build_options_chain_payload 必须拦截路径穿越。"""
    snap_root = tmp_path / "options_snapshots"
    date_dir = snap_root / "2026-12-20"
    date_dir.mkdir(parents=True, exist_ok=True)
    secret_pq = tmp_path / "SECRET_BACKTEST.parquet"
    _assert_isolated_path(secret_pq)

    pd.DataFrame(
        [
            {
                "strike": 123.45,
                "option_type": "CALL",
                "iv": 0.42,
                "expiration": "2027-01-15",
                "dte": 26,
                "underlying_price": 100.0,
                "bid": 1.0,
                "ask": 1.2,
                "captured_utc": "2026-12-20T00:00:00Z",
            }
        ]
    ).to_parquet(secret_pq, index=False)

    class _MinSrv:
        options_snapshots_dir = snap_root

    payload = build_options_chain_payload(_MinSrv(), symbol="../../SECRET_BACKTEST")
    assert payload.get("ok") is False
    assert payload.get("source") == "invalid_symbol"
    assert payload.get("chain") == []

    srv = _make_sandbox_server(tmp_path, monkeypatch)
    srv.options_snapshots_dir = snap_root
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        st_code, res = _http_json(srv.server_port, "GET", "/api/options/chain?symbol=../../SECRET_BACKTEST")
        assert st_code == 400 and res.get("code") == "INVALID_SYMBOL"
    finally:
        srv.shutdown()
        srv.server_close()


def test_4_p1_12_collect_unified_positions_preserves_alpha_doc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """未手填路径时，从当前交易所的模拟账户文件恢复持仓，拒绝借用旧全局文件。"""
    rt = tmp_path / "rt_p1_12"
    rt.mkdir(parents=True, exist_ok=True)
    _assert_isolated_path(rt)
    monkeypatch.setattr("quant_system.paths.CRYPTO_ROOT_DIR", rt)
    (rt / "binance").mkdir()
    (rt / "config.json").write_text(json.dumps({"venue": "binance"}), encoding="utf-8")
    (rt / "binance" / "alpha_x_state.json").write_text(
        json.dumps(
            {
                "venue": "binance",
                "execution_mode": "paper",
                "equity_usd": 12_345.0,
                "positions": {
                    "BTCUSDT": {
                        "symbol": "BTCUSDT",
                        "side": "LONG",
                        "quantity": 0.25,
                        "mark_price": 50_000.0,
                        "notional_usd": 12_500.0,
                        "unrealized_pnl_usd": 300.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr("quant_system.paths.RUNTIME", rt)
    monkeypatch.setattr("quant_system.paths.STATUS_PATH", rt / "status.json")
    monkeypatch.setattr("quant_system.paths.PAPER_LEDGER_PATH", rt / "paper_ledger.json")
    monkeypatch.setattr("quant_system.paths.PREDICTION_PAPER_LEDGER_PATH", rt / "pred_ledger.json")

    class _SrvDefaultAlphaNone:
        alpha_state_path = None
        runtime_config_path = rt / "config.json"
        status_path = rt / "status.json"
        paper_ledger_path = rt / "paper_ledger.json"
        risk_radar_path = rt / "risk_radar.json"

        def resolved_risk_radar_path(self) -> Path:
            return self.risk_radar_path

    positions, _total_eq, meta = _collect_unified_positions(_SrvDefaultAlphaNone())
    crypto_positions = [p for p in positions if p.get("source") == "alpha_x"]
    assert len(crypto_positions) == 1
    assert crypto_positions[0]["symbol"] == "BTCUSDT"
    assert meta["crypto_nav_usd"] == pytest.approx(12_345.0)
    (rt / "config.json").write_text(json.dumps({"venue": "bybit"}), encoding="utf-8")
    assert not _collect_unified_positions(_SrvDefaultAlphaNone())[0]


def test_5_p0_1_2_backend_desktop_contract_aligned(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[5-P0-1/2/3] 桌面端 C# 源码契约与后端 /api/resume、audit-verify、settings、unseal、OAuth、ping 全面对齐。"""
    cfg_path = tmp_path / "user_config.json"
    sec_path = tmp_path / "app-secrets.dpapi"
    ks_path = tmp_path / "KILL_SWITCH"
    audit_path = tmp_path / "security_audit_chain.jsonl"
    save_runtime_config(UserRuntimeConfig(venue="schwab", execution_mode="paper"), cfg_path)

    srv = create_server(
        host="127.0.0.1",
        port=0,
        runtime_config_path=cfg_path,
        secrets_path=sec_path,
        kill_switch_path=ks_path,
        security_audit_path=audit_path,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        logs_dir=tmp_path / "logs",
        enable_background_feeds=False,
    )
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        port = srv.server_port
        assert port != 8770
        hdrs = {"Origin": f"http://127.0.0.1:{port}", "X-PrismQuant-Token": srv.csrf_token}

        totp_sec, _pqkey = _enroll_test_vault(
            srv.security_vault,
            "VaultStrongPassword!99",
            now=float(int(time.time() // 30) * 30 + 5),
        )
        base_ts = float(int(time.time() // 30) * 30 + 5)
        monkeypatch.setattr("quant_system.security.sovereign_vault.time.time", lambda: base_ts)
        monkeypatch.setattr("quant_system.security.totp_qr.time.time", lambda: base_ts)

        # 1) /api/kill -> /api/resume 缺失因子仍拒 403；KillResumeDialog.cs 已携带 totp_code 与防重入锁
        c_kill, b_kill = _http_json(port, "POST", "/api/kill", {"reason": "test_kill"}, headers=hdrs)
        assert c_kill == 200 and b_kill["ok"] is True
        c_res, b_res = _http_json(port, "POST", "/api/resume", {"reason": "x", "note": "x"}, headers=hdrs)
        assert c_res == 403 and b_res["code"] == "MFA_RESUME_REQUIRED"

        kill_cs = (REPO_ROOT / "desktop-win" / "PrismQuantDesktop" / "Dialogs" / "KillResumeDialog.cs").read_text(encoding="utf-8")
        assert "new { reason = note, note }" not in kill_cs
        assert "totp_code" in kill_cs
        assert "_isSubmitting" in kill_cs

        # 2) audit-verify 篡改时 nested valid=False；RiskVaultView.cs 不再回退顶层 ok，且读取 nested audit_chain.verify.valid
        srv.security_audit.record("TEST_EVENT", "INFO", {"k": "v"})
        raw_lines = audit_path.read_text(encoding="utf-8").splitlines()
        tampered_rec = json.loads(raw_lines[-1])
        tampered_rec["event"] = "TAMPERED_BY_REG_TEST"
        raw_lines[-1] = json.dumps(tampered_rec)
        audit_path.write_text("\n".join(raw_lines) + "\n", encoding="utf-8")

        c_av, b_av = _http_json(port, "POST", "/api/security/audit-verify", {}, headers=hdrs)
        assert c_av == 200 and b_av["audit_chain"]["verify"]["valid"] is False
        desktop = REPO_ROOT / "desktop-win" / "PrismQuantDesktop"
        risk_cs = (desktop / "Views" / "RiskVaultView.cs").read_text(encoding="utf-8")
        vault_cs = (desktop / "Controls" / "VaultPane.cs").read_text(encoding="utf-8")
        assert "VaultPane.Audit(result)" in risk_cs
        assert 'result.Data.GetObj("audit_chain").GetObj("verify")' in vault_cs
        assert '!MarketChannel.Confirmed(check, "valid")' in vault_cs
        risk_cs += vault_cs
        assert 'res.Data.GetBool(true, "valid", "ok")' not in risk_cs
        assert "audit_chain" in risk_cs and "verify" in risk_cs and "valid" in risk_cs

        # 3) SettingsView.cs 对齐 schwab_client_id / schwab_client_secret / session_id / master_password + totp_code
        settings_cs = (desktop / "Views" / "SettingsView.cs").read_text(encoding="utf-8")
        assert "new VaultPane(_host)" in settings_cs
        for part in ("Fields", "Writes", "Navigation"):
            settings_cs += (desktop / "Views" / "Settings" / f"SettingsView.{part}.cs").read_text(encoding="utf-8")
        settings_cs += vault_cs
        assert "new { passphrase = pw, password = pw }" not in settings_cs
        assert "master_password" in settings_cs and "totp_code" in settings_cs
        assert "schwab_client_id" in settings_cs and "schwab_client_secret" in settings_cs
        assert "schwab_app_key" not in settings_cs and "schwab_app_secret" not in settings_cs
        assert "session_id" in settings_cs

        # 实测错误 unseal（缺 totp）仍拒 403；金库封存态写 secrets 返回 403；合法 TOTP + master_password 解封后 /api/settings 可落盘
        c_set_sealed, _ = _http_json(
            port,
            "POST",
            "/api/settings",
            {"config": {"strategy_mode": "etf_dual_momentum"}, "secrets": {"schwab_client_id": "cid_1", "schwab_client_secret": "csec_1"}},
            headers=hdrs,
        )
        assert c_set_sealed == 403

        c_unseal_bad, _ = _http_json(
            port, "POST", "/api/security/unseal", {"passphrase": "VaultStrongPassword!99"}, headers=hdrs
        )
        assert c_unseal_bad == 403
        otp_next = compute_totp(totp_sec, timestamp=base_ts + 30.0)
        monkeypatch.setattr("quant_system.security.sovereign_vault.time.time", lambda: base_ts + 30.0)
        monkeypatch.setattr("quant_system.security.totp_qr.time.time", lambda: base_ts + 30.0)
        factors = {"auth_method": "password", "master_password": "VaultStrongPassword!99", "totp_code": otp_next}
        c_unseal_ok, b_unseal_ok = _http_json(
            port,
            "POST",
            "/api/security/unseal",
            factors,
            headers=hdrs,
        )
        assert c_unseal_ok == 200 and b_unseal_ok["ok"] is True

        # 解封金库不能代替恢复急停。换策略还需在测试服务上显式解除急停。
        denied, denial = _http_json(port, "POST", "/api/settings",
                                    {"config": {"strategy_mode": "etf_dual_momentum"}}, headers=hdrs)
        assert denied == 403 and denial["code"] == "KILL_SWITCH_ACTIVE"
        monkeypatch.setattr("quant_system.security.sovereign_vault.time.time", lambda: base_ts + 60.0)
        resume = {**factors, "totp_code": compute_totp(totp_sec, timestamp=base_ts + 60.0)}
        resumed, result = _http_json(port, "POST", "/api/resume", resume, headers=hdrs)
        assert resumed == 200 and result["ok"] is True

        c_set, b_set = _http_json(
            port,
            "POST",
            "/api/settings",
            {"config": {"strategy_mode": "etf_dual_momentum"}, "secrets": {"schwab_client_id": "cid_1", "schwab_client_secret": "csec_1"}},
            headers=hdrs,
        )
        assert c_set == 200 and b_set["ok"] is True
        assert get_secret("schwab_client_id", path=sec_path) == "cid_1"

        # 4) QuantEngineView.cs 统一发 strategy_mode；BackendHostService.cs 严格校验 JSON ok/特征键
        qe_cs = (REPO_ROOT / "desktop-win" / "PrismQuantDesktop" / "Views" / "QuantEngineView.cs").read_text(encoding="utf-8")
        assert "strategy_mode" in qe_cs
        assert "new { strategy = target }" not in qe_cs

        bh_cs = (REPO_ROOT / "desktop-win" / "PrismQuantDesktop" / "Services" / "BackendHostService.cs").read_text(encoding="utf-8")
        assert "JsonDocument.Parse" in bh_cs or "JsonValueKind" in bh_cs
    finally:
        srv.shutdown()
        srv.server_close()


def test_5_p1_5_packaging_and_ci_workflow_fixed() -> None:
    """[5-P1-5] 打包脚本拷贝 docs/、写 package_version 且无 source_repo 与 UTF-8 BOM；CI 工作流写入 .portable 并使用 pwsh。"""
    wf_desktop = (REPO_ROOT / ".github" / "workflows" / "desktop-win-release.yml").read_text(encoding="utf-8")
    wf_release = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    ps1_text = (REPO_ROOT / "desktop-win" / "bundle_embedded_engine.ps1").read_text(encoding="utf-8")

    for wf in (wf_desktop, wf_release):
        assert ".portable" in wf
        assert "pwsh" in wf
        assert "powershell -ExecutionPolicy Bypass" not in wf
        assert "finally" in wf and "Remove-Item" in wf

    assert '"docs"' in ps1_text
    assert "package_version" in ps1_text
    assert "source_repo" not in ps1_text
    assert "UTF8Encoding]::new($false)" in ps1_text
    assert "-UseBasicParsing" not in ps1_text
    assert not re.search(r"Set-Content\s+-Path\s+.*PRISMQUANT_EMBEDDED\.json.*-Encoding\s+UTF8", ps1_text)

