"""交易状态快照、设置与连通性测试、加密衍生品与秒级盯市路由处理器。"""

from __future__ import annotations

import ipaddress
import json
import math
import socket
import threading
import time
import urllib.request
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from quant_system.settings_service import (
    OFFICIAL_LLM_HOSTS,
    OFFICIAL_VENUE_HOSTS,
    _extract_url_hostname,
    apply_settings_update,
    build_settings_snapshot,
    build_strategy_catalog,
)
from quant_system.dashboard.status_builder import (
    _read_json,
    _read_json_cached,
    _safe_float,
    _tradfi_paper_snapshot,
    build_status_payload,
)
from quant_system.engine.journal import sanitize_text
from quant_system.llm.provider_gateway import test_llm_connection
from quant_system.paths import (
    CRYPTO_OMNI_SCAN_PATH,
    LEVERAGE_AUDIT_PATH,
    PAPER_LEDGER_PATH,
    RUNTIME,
    STATUS_PATH,
)
from quant_system.runtime_config import (
    LLM_PROVIDER_PRESETS,
    RuntimeConfigConflict,
    VENUE_PRESETS,
    UserRuntimeConfig,
    load_runtime_config,
    read_strict_settings_json,
    update_runtime_config_atomic,
)
from quant_system.secrets_store import (
    SecretStoreError,
    get_secret,
)
from quant_system.venues.factory import test_venue_connection

# /api/status 非阻塞 SWR 内存快照缓存（仅在后台 feed 开启的常驻服务模式下启用，毫秒级响应不阻塞交易通道）
_STATUS_SWR_LOCK = threading.Lock()
_STATUS_SWR_CACHE: OrderedDict[tuple[int, str], tuple[float, dict[str, Any]]] = OrderedDict()
_STATUS_SWR_INFLIGHT: set[tuple[int, str]] = set()
_STATUS_SWR_TTL_SEC = 2.5
_MAX_STATUS_SWR_ENTRIES = 64


def _set_status_swr_cache_locked(key: tuple[int, str], value: tuple[float, dict[str, Any]]) -> None:
    _STATUS_SWR_CACHE[key] = value
    _STATUS_SWR_CACHE.move_to_end(key)
    while len(_STATUS_SWR_CACHE) > _MAX_STATUS_SWR_ENTRIES:
        _STATUS_SWR_CACHE.popitem(last=False)

# 未保存/非官方网关的连通性测试必须由本次请求提供完整临时凭据，禁止复用金库密钥对
# 任意 host 签名（否则 /api/test-venue 会变成签名预言机，把已存密钥外发）。
_REQUIRED_TEST_VENUE_CREDS: dict[str, tuple[str, ...]] = {
    "binance": ("api_key", "api_secret"),
    "bybit": ("api_key", "api_secret"),
    "okx": ("api_key", "api_secret", "passphrase"),
    "bitget": ("api_key", "api_secret", "passphrase"),
    "gateio": ("api_key", "api_secret"),
    "kucoin": ("api_key", "api_secret", "passphrase"),
    "alpaca": ("api_key", "api_secret"),
    "tradier": ("access_token", "account_id"),
    "hyperliquid": ("wallet_address", "private_key"),
}

TRADING_GET_PATHS: frozenset[str] = frozenset(
    {
        "/api/health",
        "/api/status",
        "/api/state",
        "/api/settings",
        "/api/strategies",
        "/api/strategies/custom",
        "/api/strategies/custom/template",
        "/api/strategies/custom/source",
        "/api/crypto/omni",
        "/api/crypto/attribution",
        "/api/crypto/ws-status",
        "/api/crypto/chronos",
        "/api/realtime/mtm",
        "/api/survival/discipline",
        "/api/system/update-status",
    }
)

TRADING_POST_PATHS: frozenset[str] = frozenset(
    {
        "/api/settings",
        "/api/strategies/custom/check",
        "/api/strategies/custom/upload",
        "/api/strategies/custom/reload",
        "/api/strategies/custom/delete",
        "/api/test-llm",
        "/api/test-venue",
        "/api/test-webhook",
        "/api/test-kline-source",
        "/api/refresh-radar",
        "/api/crypto/scan",
        "/api/crypto/paper-step",
        "/api/crypto/alpha-x/step",
        "/api/crypto/leverage-audit",
        "/api/survival/observation",
        "/api/system/update/check",
        "/api/system/update/apply",
        "/api/system/github-webhook",
    }
)


def _parse_iso_utc_safe(raw: Any) -> datetime | None:
    from quant_system.engine.paper_validation import evidence_time

    txt = str(raw or "").strip()
    if not txt:
        return None
    try:
        return evidence_time(txt).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


_PAPER_COST_ZERO_GUARD_KEYS: frozenset[str] = frozenset(
    {
        "paper_fee_bps",
        "paper_slippage_bps",
        "extended_paper_extra_slip_bps",
        "overnight_paper_extra_slip_bps",
        "taker_fee_bps",
        "maker_fee_bps",
        "slippage_bps",
        "commission_bps",
    }
)


def _check_left_track_freeze_guard(
    body: dict[str, Any],
    *,
    config_path: Path | None = None,
    now_utc: datetime | None = None,
) -> tuple[bool, str]:
    """只读检查 paper_freeze_baseline.json：90 天左轨冻结期内禁止改锁定策略、切 live 或将模拟盘成本归零。"""
    if not isinstance(body, dict):
        return True, ""
    cfg_patch = body.get("config") if isinstance(body.get("config"), dict) else body
    if not isinstance(cfg_patch, dict):
        cfg_patch = {}

    rt_dir = Path(config_path).resolve().parent if config_path is not None else RUNTIME
    baseline_path = rt_dir / "paper_freeze_baseline.json"
    if not baseline_path.is_file():
        return True, ""

    def uncertain() -> tuple[bool, str]:
        # 不能证明已解冻时只阻断受保护的操作，不影响关闭实盘和普通设置。
        if ("strategy_mode" in cfg_patch or "crypto_strategy_mode" in cfg_patch
                or str(cfg_patch.get("execution_mode") or "").strip().lower() == "live"
                or cfg_patch.get("live_auto_trade_enabled") or cfg_patch.get("prediction_live_enabled")):
            return False, "冻结基线损坏或时间不明确，无法确认解冻"
        return True, ""

    try:
        doc = read_strict_settings_json(baseline_path)
    except (OSError, ValueError, RecursionError):
        return uncertain()
    if not isinstance(doc, dict):
        return uncertain()

    now_dt = now_utc if now_utc is not None else datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    else:
        now_dt = now_dt.astimezone(timezone.utc)

    frozen_dt = _parse_iso_utc_safe(doc.get("frozen_utc"))
    targets = [_parse_iso_utc_safe(doc[key]) for key in ("gate_90d_target_utc", "gate_target_utc") if key in doc]
    if any(value is None for value in targets) or ("frozen_utc" in doc and frozen_dt is None):
        return uncertain()
    if frozen_dt is not None:
        from datetime import timedelta

        try:
            targets.append(frozen_dt + timedelta(days=90))
        except OverflowError:
            return uncertain()
    if not targets:
        return (True, "") if doc.get("frozen") is False else uncertain()
    target_dt = max(targets)
    if now_dt >= target_dt:
        return True, ""

    rem_days = max(1, int(math.ceil((target_dt - now_dt).total_seconds() / 86400.0)))
    target_txt = target_dt.isoformat(timespec="seconds")

    # 1) 禁止 paper -> live 或开启实盘自动交易
    req_exec = str(cfg_patch.get("execution_mode") or "").strip().lower()
    if req_exec == "live" or bool(cfg_patch.get("live_auto_trade_enabled")) or bool(cfg_patch.get("prediction_live_enabled")):
        return (
            False,
            f"左轨 90 天实盘模拟冻结期生效中（剩余约 {rem_days} 天，解冻目标 {target_txt}），禁止由 paper 切换至 live 或开启实盘自动下单。",
        )

    # 2) 禁止修改被锁定的美股/加密左轨策略
    tradfi_locked = str(doc.get("tradfi_strategy_locked") or "").strip()
    if "strategy_mode" in cfg_patch and not tradfi_locked and not str(doc.get("crypto_strategy_locked") or "").strip():
        return uncertain()
    if tradfi_locked and "strategy_mode" in cfg_patch:
        req_strat = str(cfg_patch.get("strategy_mode") or "").strip()
        if req_strat and req_strat != tradfi_locked:
            return (
                False,
                f"左轨冻结期禁止修改美股锁定策略：当前锁定 {tradfi_locked}，拒绝改为 {req_strat}（剩余约 {rem_days} 天，解冻目标 {target_txt}）。",
            )

    crypto_locked = str(doc.get("crypto_strategy_locked") or "").strip().lower()
    if crypto_locked and "crypto_strategy_mode" in cfg_patch:
        req_cstrat = str(cfg_patch.get("crypto_strategy_mode") or "").strip().lower()
        if req_cstrat and req_cstrat != crypto_locked:
            return (
                False,
                f"左轨冻结期禁止修改加密锁定策略：当前锁定 {crypto_locked}，拒绝改为 {req_cstrat}（剩余约 {rem_days} 天，解冻目标 {target_txt}）。",
            )

    # 3) 禁止将模拟盘摩擦成本（手续费/滑点）归零或设为负数
    containers: list[dict[str, Any]] = [cfg_patch]
    for ov_field in ("risk_overrides", "strategy_overrides", "alpha_x_overrides"):
        sub = cfg_patch.get(ov_field)
        if isinstance(sub, dict):
            containers.append(sub)
    for container in containers:
        for k in _PAPER_COST_ZERO_GUARD_KEYS:
            if k not in container:
                continue
            raw_v = container.get(k)
            if raw_v in (None, "") or isinstance(raw_v, bool):
                continue
            try:
                fval = float(raw_v)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(fval) or fval <= 0.0:
                return (
                    False,
                    f"左轨冻结期禁止将模拟盘摩擦成本参数 {k} 归零或设为非正值（收到 {raw_v!r}），以防虚增纸面净值（剩余约 {rem_days} 天，解冻目标 {target_txt}）。",
                )

    return True, ""


def _custom_strategies_dir_for_server(srv: Any) -> Path | None:
    """单测隔离：若 server 指定了独立临时 runtime_config_path，则自定义策略目录落于其同级目录。"""
    rcp = getattr(srv, "runtime_config_path", None)
    if rcp is not None:
        from quant_system.paths import RUNTIME

        p = Path(rcp).resolve().parent
        if p != RUNTIME.resolve():
            return p / "user_strategies"
    return None


def handle_trading_get(handler: Any, srv: Any, path: str, qs: dict[str, list[str]]) -> bool:
    bg_feeds = bool(getattr(srv, "enable_background_feeds", False))

    if path == "/api/health":
        handler._send_json(
            {
                "ok": True,
                "service": "PrismQuant",
                "kernels": ["PrismFlow-TradFi", "PrismPulse-Crypto"],
            },
            200,
        )
        return True

    if path in {"/api/status", "/api/state"}:
        try:
            from quant_system.trading_terminal.market_sources import query_venue, request_parameters

            try:
                params = request_parameters(handler, qs)
                req_venue = query_venue(params) or None
                if params.get("fresh", ["0"]) not in (["1"], ["0"]):
                    raise ValueError("刷新标记无效或重复")
                fresh = params.get("fresh") == ["1"]
                if req_venue and req_venue not in VENUE_PRESETS:
                    raise ValueError("未识别的状态渠道")
            except ValueError as err:
                handler._send_json({"ok": False, "error": str(err)}, 400)
                return True

            def _build_fresh_status() -> dict[str, Any]:
                return build_status_payload(
                    status_path=srv.status_path,
                    paper_ledger_path=srv.paper_ledger_path,
                    live_ledger_path=srv.live_ledger_path,
                    validation_path=srv.validation_path,
                    kill_switch_path=srv.kill_switch_path,
                    logs_dir=srv.logs_dir,
                    risk_radar_path=srv.risk_radar_path,
                    h19_watchlist_path=srv.h19_watchlist_path,
                    options_snapshots_dir=srv.options_snapshots_dir,
                    evolution_report_path=srv.evolution_report_path,
                    alpha_state_path=srv.alpha_state_path,
                    genome_path=srv.genome_path,
                    runtime_config_path=srv.runtime_config_path,
                    secrets_path=srv.secrets_path,
                    security_vault=srv.security_vault,
                    auto_start_feeds=bg_feeds,
                    venue_override=req_venue,
                    fresh=fresh,
                )

            if bg_feeds:
                # 设置切换后，即使请求中的渠道相同，共享账户目录的归属也可能变化。
                configured_venue = load_runtime_config(srv.runtime_config_path).venue
                swr_key = (id(srv), f"{configured_venue}:{req_venue or ''}")
                now_mono = time.perf_counter()
                cached_payload: dict[str, Any] | None = None
                needs_refresh = False
                with _STATUS_SWR_LOCK:
                    hit = None if fresh else _STATUS_SWR_CACHE.get(swr_key)
                    if hit is not None:
                        _STATUS_SWR_CACHE.move_to_end(swr_key)
                        age = now_mono - hit[0]
                        if age <= 15.0:
                            cached_payload = hit[1]
                            if age > _STATUS_SWR_TTL_SEC and swr_key not in _STATUS_SWR_INFLIGHT:
                                _STATUS_SWR_INFLIGHT.add(swr_key)
                                needs_refresh = True
                if cached_payload is not None:
                    if needs_refresh:

                        def _bg_refresh_status(k: tuple[int, str] = swr_key) -> None:
                            try:
                                refreshed = _build_fresh_status()
                                with _STATUS_SWR_LOCK:
                                    # 较早开始的后台读取不得覆盖随后强制刷新的结果。
                                    if _STATUS_SWR_CACHE.get(k) is hit:
                                        _set_status_swr_cache_locked(k, (now_mono, refreshed))
                            except Exception:  # noqa: BLE001
                                pass
                            finally:
                                with _STATUS_SWR_LOCK:
                                    _STATUS_SWR_INFLIGHT.discard(k)

                        threading.Thread(target=_bg_refresh_status, daemon=True, name="pq-status-swr").start()
                    handler._send_json(cached_payload, 200, enable_etag=True, ignore_clock_in_etag=True)
                    return True

                payload = _build_fresh_status()
                with _STATUS_SWR_LOCK:
                    current = _STATUS_SWR_CACHE.get(swr_key)
                    if current is None or current[0] <= now_mono:
                        _set_status_swr_cache_locked(swr_key, (now_mono, payload))
            else:
                payload = _build_fresh_status()

            handler._send_json(payload, 200, enable_etag=not fresh, ignore_clock_in_etag=True)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"error": sanitize_text(f"读取状态异常：{type(err).__name__}: {err}")}, 500)
        return True

    if path == "/api/settings":
        try:
            snap = build_settings_snapshot(
                config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
            )
            snap["security_vault"] = srv.security_vault.status()
            handler._send_json(snap, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"error": sanitize_text(f"读取设置异常：{type(err).__name__}: {err}")}, 500)
        return True

    if path == "/api/strategies":
        from quant_system.strategy.registry import reload_user_strategies

        reload_user_strategies(user_dir=_custom_strategies_dir_for_server(srv))
        handler._send_json({"strategies": build_strategy_catalog()}, 200)
        return True

    if path == "/api/strategies/custom":
        from quant_system.strategy.registry import reload_user_strategies

        snap = reload_user_strategies(user_dir=_custom_strategies_dir_for_server(srv))
        handler._send_json({"ok": True, **snap, "strategies": build_strategy_catalog()}, 200)
        return True

    if path == "/api/strategies/custom/template":
        from quant_system.strategy.registry import get_custom_strategy_template

        handler._send_json(
            {
                "ok": True,
                "filename": "custom_vol_momentum_demo.py",
                "code": get_custom_strategy_template(),
            },
            200,
        )
        return True

    if path == "/api/strategies/custom/source":
        from quant_system.strategy.registry import read_user_strategy_source, reload_user_strategies

        u_dir = _custom_strategies_dir_for_server(srv)
        reload_user_strategies(user_dir=u_dir)
        ident = str((qs.get("id") or qs.get("file") or [""])[0] or "").strip()
        code_status, res = read_user_strategy_source(ident, user_dir=u_dir)
        handler._send_json(res, code_status)
        return True

    if path == "/api/crypto/omni":
        try:
            from quant_system.crypto_derivs.futures_paper_broker import load_futures_paper_ledger
            from quant_system.paths import (
                crypto_alpha_state_path,
                crypto_attribution_path,
                crypto_futures_paper_path,
                crypto_leverage_audit_path,
                crypto_scan_path,
            )
            from quant_system.prism_core.alpha_x.execution_fsm import (
                build_attribution_report,
                load_alpha_x_state,
            )
            from quant_system.venues.perps.registry import get_exchange_profile

            from quant_system.runtime_config import is_crypto_venue

            rt_cfg = load_runtime_config(srv.runtime_config_path)
            req_venue = str((qs.get("venue") or [""])[0] or rt_cfg.venue or "binance").strip().lower()
            if not is_crypto_venue(req_venue):
                req_venue = "binance"
            ex_prof = get_exchange_profile(req_venue)
            req_pool = str((qs.get("pool") or [""])[0] or rt_cfg.crypto_scan_pool or "crypto_major").strip().lower()
            if req_pool == "tradfi_perps" and not ex_prof.supports_tradfi_perps:
                req_pool = "crypto_major"
            if req_pool == "binance_alpha" and not ex_prof.supports_alpha_pool:
                req_pool = "crypto_major"

            scan_p = crypto_scan_path(req_venue, req_pool)
            scan_data = _read_json(scan_p)
            if scan_data is None and req_venue == "binance" and req_pool == "crypto_major":
                legacy_scan = _read_json(CRYPTO_OMNI_SCAN_PATH)
                if isinstance(legacy_scan, dict) and str(legacy_scan.get("venue") or "").lower() == "binance":
                    scan_data = legacy_scan

            audit_data = _read_json(crypto_leverage_audit_path(req_venue)) or _read_json(LEVERAGE_AUDIT_PATH)
            f_ledger = load_futures_paper_ledger(
                path=crypto_futures_paper_path(req_venue),
                initial_capital=rt_cfg.crypto_paper_capital_usd,
            )
            ax_state = load_alpha_x_state(
                req_venue,
                state_path=crypto_alpha_state_path(req_venue),
                initial_capital_usd=rt_cfg.crypto_paper_capital_usd,
                risk_profile=rt_cfg.crypto_risk_profile,
            )
            tf_ref_set = {str(s).strip().upper() for s in (rt_cfg.tradfi_perp_universe or ())}
            if isinstance(ax_state, dict) and isinstance(ax_state.get("positions"), dict):
                for pk_sym, pv_pos in ax_state["positions"].items():
                    if isinstance(pv_pos, dict) and not pv_pos.get("asset_class"):
                        pv_pos["asset_class"] = "TRADFI_PERP" if str(pk_sym).upper() in tf_ref_set else "CRYPTO_PERP"
            ax_attr = _read_json(crypto_attribution_path(req_venue)) or build_attribution_report(ax_state)
            ws_status: dict[str, Any] = {
                "venue": req_venue,
                "connected": False,
                "fresh_symbols": 0,
                "avg_latency_ms": None,
            }
            ws_ticks: dict[str, Any] = {}
            mtm_summary: dict[str, Any] | None = None
            if rt_cfg.crypto_ws_fast_mode:
                try:
                    from quant_system.prism_core.realtime.mtm_service import overlay_crypto_realtime_mtm
                    from quant_system.prism_core.realtime.ws_stream import get_realtime_feed

                    sub_syms: list[str] = []
                    if isinstance(ax_state, dict) and isinstance(ax_state.get("positions"), dict):
                        sub_syms.extend(str(k).upper() for k in ax_state["positions"].keys())
                    sub_syms.extend(str(s).upper() for s in list(rt_cfg.crypto_universe)[:6])
                    if isinstance(scan_data, dict) and isinstance(scan_data.get("rows"), list):
                        for row in scan_data["rows"][:12]:
                            if isinstance(row, dict) and row.get("symbol"):
                                sub_syms.append(str(row["symbol"]).upper())
                    sub_syms = list(dict.fromkeys(s for s in sub_syms if s))[:120]
                    feed = get_realtime_feed(
                        req_venue,
                        symbols=sub_syms if sub_syms else None,
                        auto_start=bg_feeds,
                    )
                    if feed is not None:
                        ws_status = feed.status()
                        ws_ticks = feed.all_snapshots()
                        ax_state, f_ledger, scan_data, mtm_summary = overlay_crypto_realtime_mtm(ax_state, f_ledger, scan_data, ws_ticks)
                except Exception:  # noqa: BLE001
                    pass

            pulse_arb_cached = None
            autopilot_st = None
            paper_drift_data = None
            carry_shadow_data = None
            try:
                from quant_system.prism_core.alpha_x.carry_shadow_ledger import load_carry_shadow_state
                from quant_system.prism_core.alpha_x.paper_drift_audit import load_alpha_x_paper_drift

                paper_drift_data = load_alpha_x_paper_drift()
                carry_shadow_data = load_carry_shadow_state()
            except Exception:  # noqa: BLE001
                pass
            try:
                from quant_system.dashboard.autopilot_orchestrator import get_autopilot_orchestrator

                orch = get_autopilot_orchestrator(
                    runtime_config_path=srv.runtime_config_path,
                    secrets_path=srv.secrets_path,
                    kill_switch_path=srv.kill_switch_path,
                )
                pulse_arb_cached = orch.get_cached_payload("crypto_pulse_arb")
                autopilot_st = orch.get_status()
            except Exception:  # noqa: BLE001
                pass

            handler._send_json(
                {
                    "ok": True,
                    "venue": req_venue,
                    "exchange_profile": ex_prof.to_dict(),
                    "config": {
                        "active_domain": rt_cfg.active_domain,
                        "workspace_partition": rt_cfg.workspace_partition,
                        "venue": req_venue,
                        "execution_mode": rt_cfg.execution_mode,
                        "live_auto_trade_enabled": rt_cfg.live_auto_trade_enabled,
                        "crypto_ws_fast_mode": rt_cfg.crypto_ws_fast_mode,
                        "crypto_sub_tab": rt_cfg.crypto_sub_tab,
                        "crypto_exec_mode": rt_cfg.crypto_exec_mode,
                        "crypto_scan_pool": req_pool,
                        "crypto_trade_scope": rt_cfg.crypto_trade_scope,
                        "crypto_leverage_mode": rt_cfg.crypto_leverage_mode,
                        "crypto_risk_profile": rt_cfg.crypto_risk_profile,
                        "crypto_paper_capital_usd": rt_cfg.crypto_paper_capital_usd,
                        "crypto_maker_only_entry": rt_cfg.crypto_maker_only_entry,
                        "crypto_breakeven_r": rt_cfg.crypto_breakeven_r,
                        "crypto_trailing_atr_mult": rt_cfg.crypto_trailing_atr_mult,
                        "crypto_live_max_dd_stop_pct": rt_cfg.crypto_live_max_dd_stop_pct,
                        "futures_leverage": rt_cfg.futures_leverage,
                        "futures_allow_high_leverage_sandbox": rt_cfg.futures_allow_high_leverage_sandbox,
                        "futures_margin_mode": rt_cfg.futures_margin_mode,
                        "futures_max_risk_per_trade_pct": rt_cfg.futures_max_risk_per_trade_pct,
                        "futures_live_capital_cap_usd": rt_cfg.futures_live_capital_cap_usd,
                    },
                    "scan": scan_data,
                    "futures_ledger": f_ledger,
                    "alpha_x": ax_state,
                    "attribution": ax_attr,
                    "leverage_audit": audit_data,
                    "paper_drift": paper_drift_data,
                    "carry_shadow": carry_shadow_data,
                    "cta_hard_leverage_cap": 3,
                    "pulse_arb": pulse_arb_cached,
                    "autopilot_status": autopilot_st,
                    "ws_realtime": {"status": ws_status, "ticks": ws_ticks, "mtm": mtm_summary},
                },
                200,
                enable_etag=True,
            )
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"读取加密衍生品状态异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/crypto/attribution":
        try:
            from quant_system.paths import crypto_alpha_state_path, crypto_attribution_path
            from quant_system.prism_core.alpha_x.execution_fsm import build_attribution_report, load_alpha_x_state

            from quant_system.runtime_config import is_crypto_venue

            rt_cfg = load_runtime_config(srv.runtime_config_path)
            vid = rt_cfg.venue if is_crypto_venue(rt_cfg.venue) else "binance"
            st = load_alpha_x_state(
                vid,
                state_path=crypto_alpha_state_path(vid),
                initial_capital_usd=rt_cfg.crypto_paper_capital_usd,
                risk_profile=rt_cfg.crypto_risk_profile,
            )
            att = _read_json(crypto_attribution_path(vid)) or build_attribution_report(st)
            handler._send_json({"ok": True, "venue": vid, "alpha_x": st, "attribution": att}, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"读取归因诊断异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/crypto/ws-status":
        try:
            from quant_system.prism_core.realtime.ws_stream import get_realtime_feed

            from quant_system.runtime_config import is_crypto_venue

            rt_cfg = load_runtime_config(srv.runtime_config_path)
            vid = str((qs.get("venue") or [""])[0] or rt_cfg.venue or "binance").strip().lower()
            if not is_crypto_venue(vid):
                vid = "binance"
            feed = get_realtime_feed(vid, auto_start=(rt_cfg.crypto_ws_fast_mode and bg_feeds))
            handler._send_json(
                {
                    "ok": True,
                    "venue": vid,
                    "status": feed.status() if feed is not None else {"connected": False},
                    "ticks": feed.all_snapshots() if feed is not None else {},
                },
                200,
            )
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"读取实时流异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/crypto/chronos":
        try:
            from quant_system.paths import crypto_scan_path
            from quant_system.prism_core.realtime.ws_stream import get_realtime_feed
            from quant_system.runtime_config import is_crypto_venue

            rt_cfg = load_runtime_config(srv.runtime_config_path)
            vid = str((qs.get("venue") or [""])[0] or rt_cfg.venue or "binance").strip().lower()
            if not is_crypto_venue(vid):
                vid = "binance"
            scan_data = _read_json_cached(crypto_scan_path(vid, "crypto_major")) or _read_json_cached(CRYPTO_OMNI_SCAN_PATH) or {}
            raw_rows = scan_data.get("rows") if isinstance(scan_data.get("rows"), list) else scan_data.get("items")
            scan_rows = raw_rows if isinstance(raw_rows, list) else []
            ws_map: dict[str, dict[str, Any]] = {}
            if bg_feeds:
                for v_cand in tuple(dict.fromkeys((vid, "binance", "bybit", "okx"))):
                    f_obj = get_realtime_feed(
                        v_cand,
                        auto_start=(v_cand == vid and rt_cfg.crypto_ws_fast_mode),
                    )
                    if f_obj is not None:
                        ws_map[v_cand] = f_obj.all_snapshots()
            payload = {
                "ok": True,
                "target_venue": vid,
                "symbols": [
                    {
                        "symbol": str(r.get("symbol") or ""),
                        "mark_price": _safe_float(r.get("mark_price") or r.get("last_price")),
                        "funding_rate_pct": _safe_float(r.get("funding_rate_pct")),
                        "spread_bps": _safe_float((ws_map.get(vid) or {}).get(str(r.get("symbol") or ""), {}).get("spread_bps")),
                    }
                    for r in scan_rows[:8]
                    if isinstance(r, dict)
                ],
                "ws_venues": sorted(ws_map.keys()),
            }
            handler._send_json(payload, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"实时行情遥测异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/realtime/mtm":
        try:
            from quant_system.prism_core.realtime.mtm_service import (
                DEFAULT_TRADFI_WATCH_SYMBOLS,
                get_tradfi_realtime_feed,
                overlay_crypto_realtime_mtm,
                overlay_tradfi_realtime_mtm,
            )

            rt_cfg = load_runtime_config(srv.runtime_config_path)
            from quant_system.trading_terminal.market_sources import query_venue, request_parameters
            from quant_system.runtime_config import is_crypto_venue, is_tradfi_venue

            try:
                params = request_parameters(handler, qs)
                requested = query_venue(params)
                inferred = ("crypto" if is_crypto_venue(requested) else "tradfi") if requested else rt_cfg.active_domain
                domains = params.get("domain", [inferred])
                domain = str(domains[0]).strip().lower() if len(domains) == 1 else ""
                if domain not in ("tradfi", "crypto") or (requested and (
                        not is_tradfi_venue(requested) if domain == "tradfi" else not is_crypto_venue(requested))):
                    raise ValueError("行情市场和渠道不一致")
            except ValueError as err:
                handler._send_json({"ok": False, "error": str(err)}, 400)
                return True
            raw_kline_sym = str((qs.get("kline_sym") or [""])[0] or "").strip().upper()
            kline_sym = raw_kline_sym if (raw_kline_sym and all(ch.isalnum() or ch in "._-" for ch in raw_kline_sym) and len(raw_kline_sym) <= 24) else ""
            raw_extra_syms = str((qs.get("symbols") or [""])[0] or "").strip()
            extra_syms = [s.strip().upper() for s in raw_extra_syms.split(",") if s.strip() and all(ch.isalnum() or ch in "._-" for ch in s.strip()) and len(s.strip()) <= 24][:40]
            now_iso = datetime.now(timezone.utc).isoformat()

            if domain == "crypto":
                from quant_system.crypto_derivs.futures_paper_broker import load_futures_paper_ledger
                from quant_system.paths import (
                    crypto_alpha_state_path,
                    crypto_futures_paper_path,
                    crypto_scan_path,
                )
                from quant_system.prism_core.alpha_x.execution_fsm import load_alpha_x_state
                from quant_system.prism_core.realtime.ws_stream import get_realtime_feed
                from quant_system.runtime_config import is_crypto_venue

                vid = requested or rt_cfg.venue
                if not is_crypto_venue(vid):
                    vid = "binance"
                req_pool = str((qs.get("pool") or [""])[0] or rt_cfg.crypto_scan_pool or "crypto_major").strip().lower()
                ax_state = load_alpha_x_state(
                    vid,
                    state_path=crypto_alpha_state_path(vid),
                    initial_capital_usd=rt_cfg.crypto_paper_capital_usd,
                    risk_profile=rt_cfg.crypto_risk_profile,
                )
                f_ledger = load_futures_paper_ledger(
                    path=crypto_futures_paper_path(vid),
                    initial_capital=rt_cfg.crypto_paper_capital_usd,
                )
                scan_data = _read_json_cached(crypto_scan_path(vid, req_pool))
                sub_syms_mtm: list[str] = []
                if kline_sym:
                    sub_syms_mtm.append(kline_sym)
                if extra_syms:
                    sub_syms_mtm.extend(extra_syms)
                if isinstance(ax_state, dict) and isinstance(ax_state.get("positions"), dict):
                    sub_syms_mtm.extend(str(k).upper() for k in ax_state["positions"].keys())
                sub_syms_mtm.extend(str(s).upper() for s in list(rt_cfg.crypto_universe)[:6])
                if isinstance(scan_data, dict) and isinstance(scan_data.get("rows"), list):
                    for row in scan_data["rows"][:12]:
                        if isinstance(row, dict) and row.get("symbol"):
                            sub_syms_mtm.append(str(row["symbol"]).upper())
                sub_syms_mtm = list(dict.fromkeys(s for s in sub_syms_mtm if s))[:120]
                feed = get_realtime_feed(
                    vid,
                    symbols=sub_syms_mtm if sub_syms_mtm else None,
                    auto_start=(rt_cfg.crypto_ws_fast_mode and bg_feeds),
                )
                ws_status = feed.status() if feed is not None else {"venue": vid, "connected": False}
                ws_ticks = feed.all_snapshots() if feed is not None else {}
                _, _, _, mtm = overlay_crypto_realtime_mtm(ax_state, f_ledger, scan_data, ws_ticks)
                live_quotes: dict[str, dict[str, Any]] = {}
                for qsym, qsnap in (ws_ticks or {}).items():
                    qdict = qsnap.to_dict() if hasattr(qsnap, "to_dict") else (qsnap if isinstance(qsnap, dict) else {})
                    qpx = _safe_float(qdict.get("mark_price") or qdict.get("price") or 0.0)
                    if qpx > 0.0:
                        live_quotes[str(qsym).upper()] = {
                            "price": qpx,
                            "ts_ms": int(qdict.get("updated_ms") or qdict.get("ts_ms") or 0),
                        }
                handler._send_json(
                    {
                        "ok": True,
                        "domain": "crypto",
                        "venue": vid,
                        "server_utc": now_iso,
                        "ws_status": ws_status,
                        "mtm": mtm,
                        "quotes": live_quotes,
                    },
                    200,
                )
            else:
                vid = requested or (rt_cfg.venue if is_tradfi_venue(rt_cfg.venue) else "schwab")
                eff_status_p = Path(srv.status_path or STATUS_PATH)
                if eff_status_p.parent.name.startswith("crypto_") and eff_status_p.parent.name[7:] in VENUE_PRESETS:
                    root = eff_status_p.parent.parent
                    eff_status_p = root / "status.json"
                raw_status = _read_json_cached(eff_status_p)
                status_data = _tradfi_paper_snapshot(raw_status, vid)
                # 旧嘉信同渠道状态允许没有归属字段，但不得借用其他渠道或实盘的数据。
                if vid == rt_cfg.venue == "schwab" and isinstance(raw_status, dict) and not raw_status.get("venue"):
                    from quant_system.dashboard.routes_institutional import _account_source_matches

                    if (raw_status.get("domain", "tradfi") == "tradfi" and not raw_status.get("paper_scope")
                            and _account_source_matches(raw_status, "tradfi", paper_venue=vid)):
                        status_data = raw_status
                account_source = "paper_snapshot" if status_data else "unavailable"
                pos_syms: list[str] = []
                if isinstance(status_data, dict) and isinstance(status_data.get("positions"), dict):
                    pos_syms.extend(str(k).upper() for k in status_data["positions"].keys())
                sig_syms: list[str] = []
                if isinstance(status_data, dict) and isinstance(status_data.get("signals"), dict):
                    sig_syms.extend(str(k).upper() for k in list(status_data["signals"])[:12] if not str(k).startswith("_"))
                lead_syms = [kline_sym] if kline_sym else []
                watch_syms = list(dict.fromkeys([*lead_syms, *extra_syms, *pos_syms, *sig_syms, *DEFAULT_TRADFI_WATCH_SYMBOLS]))[:200]
                t_feed = get_tradfi_realtime_feed(vid, symbols=watch_syms, auto_start=bg_feeds)
                t_ticks = {sym: row for sym, row in t_feed.all_snapshots().items()
                           if isinstance(row, dict) and row.get("venue", vid) == vid and row.get("symbol", sym) == sym}
                _, mtm = overlay_tradfi_realtime_mtm(status_data, None, t_ticks)
                if not status_data:
                    mtm = {k: mtm[k] for k in ("indices", "sectors", "quotes", "market_session")}
                live_quotes = {}
                for qsym, qsnap in (t_ticks or {}).items():
                    if isinstance(qsnap, dict):
                        qpx = _safe_float(qsnap.get("price") or qsnap.get("last") or 0.0)
                        if qpx > 0.0:
                            live_quotes[str(qsym).upper()] = {
                                "price": qpx,
                                "ts_ms": int(qsnap.get("quote_time_ms") or 0),
                                "received_ms": int(qsnap.get("updated_ms") or 0),
                                "source": qsnap.get("source"),
                                "prev_close": qsnap.get("prev_close"),
                                "change_pct": qsnap.get("change_pct"),
                            }
                handler._send_json(
                    {
                        "ok": True,
                        "domain": "tradfi",
                        "venue": vid,
                        "server_utc": now_iso,
                        "account_source": account_source,
                        "account_updated_at": (status_data or {}).get("updated_at"),
                        "feed_status": t_feed.status(),
                        "mtm": mtm,
                        "quotes": live_quotes,
                    },
                    200,
                )
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"读取秒级实时盯市异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/market/klines":
        try:
            from quant_system.dashboard.kline_service import fetch_market_klines

            mkt = str((qs.get("market") or ["crypto"])[0] or "crypto").strip().lower()
            sym = str((qs.get("symbol") or [""])[0] or "").strip().upper()
            iv = str((qs.get("interval") or ["15m"])[0] or "15m").strip().lower()
            venue_q = str((qs.get("venue") or [""])[0] or "").strip().lower() or None
            raw_lim = (qs.get("limit") or ["600"])[0]
            try:
                lim = max(30, min(1000, int(raw_lim)))
            except (TypeError, ValueError):
                lim = 600
            force_refresh = str((qs.get("refresh") or [""])[0]).strip().lower() in {"1", "true", "yes"}

            out = fetch_market_klines(
                market=mkt,
                symbol=sym or ("BTCUSDT" if mkt == "crypto" else "SPY"),
                interval=iv,
                venue=venue_q,
                limit=lim,
                runtime_config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
                paper_ledger_path=srv.paper_ledger_path,
                bypass_cache=force_refresh,
            )
            status_code = 200 if out.get("ok") else (400 if "非法" in str(out.get("error") or "") else 200)
            handler._send_json(out, status_code)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"读取 K 线数据异常：{type(err).__name__}: {err}"), "candles": []},
                500,
            )
        return True

    if path == "/api/system/update-status":
        try:
            from quant_system.github_updater import get_update_status

            st = get_update_status(
                config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
            )
            handler._send_json(st, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"读取 GitHub 更新状态失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/survival/discipline":
        try:
            from quant_system.survival_discipline import compute_survival_discipline_report

            eff_ledger_p = Path(srv.paper_ledger_path or PAPER_LEDGER_PATH)
            rep = compute_survival_discipline_report(
                runtime_config_path=srv.runtime_config_path,
                tradfi_ledger=_read_json_cached(eff_ledger_p),
            )
            handler._send_json(rep, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"读取生存与行为纪律指标失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    return False


class _SettingsBlocked(Exception):
    """本机急停或冻结期禁止本次配置变更。"""


def handle_trading_post(handler: Any, srv: Any, path: str, body: dict[str, Any]) -> bool:
    if path == "/api/settings":
        try:
            patch = body["config"] if isinstance(body.get("config"), dict) else body
            strategy_request = "expected" in body or "expected_settings" in body or "strategy_mode" in patch

            def check_guards(*, check_kill: bool = True) -> None:
                if check_kill:
                    from quant_system.engine.runner import is_kill_switch_active

                    if is_kill_switch_active(srv.kill_switch_path):
                        raise _SettingsBlocked("KILL_SWITCH_ACTIVE", "本机急停生效中，禁止本次设置变更")
                # 旧设置页面会连同未变的策略一起提交。实际切换时由配置更新回调复查。
                checked = body if check_kill else {"config": {k: v for k, v in patch.items() if k != "strategy_mode"}}
                freeze_ok, reason = _check_left_track_freeze_guard(checked, config_path=srv.runtime_config_path)
                if not freeze_ok:
                    raise _SettingsBlocked("LEFT_TRACK_FROZEN", reason)

            # 条件切换在配置锁内检查，避免排队期间急停或冻结已经生效。
            if "expected" not in body and "expected_settings" not in body:
                check_guards(check_kill=False)

            # 安全金库 MFA 改为自愿可选增强：
            # - 未注册金库时，实盘凭据通过本机 OS 硬件加密（DPAPI）保存；
            # - 一旦用户主动初始化了安全金库，则由 secrets_store.set_secret() 强制校验解封态（封存时抛 SecretStoreError -> 403 VAULT_SEALED）。
            snap = apply_settings_update(
                body,
                config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
                **({"strategy_guard": check_guards} if strategy_request else {}),
            )
            snap["security_vault"] = srv.security_vault.status()
            handler._send_json({"ok": True, "settings": snap}, 200)
        except _SettingsBlocked as err:
            code, reason = err.args
            handler._send_json({"ok": False, "code": code, "error": sanitize_text(reason)}, 403)
        except RuntimeConfigConflict:
            handler._send_json({"ok": False, "code": "SETTINGS_CONFLICT", "error": "当前设置与预期不符，请刷新后重试"}, 409)
        except SecretStoreError as err:
            handler._send_json(
                {"ok": False, "code": "VAULT_SEALED", "error": sanitize_text(str(err))},
                403,
            )
        except ValueError as err:
            handler._send_json(
                {"ok": False, "code": "INVALID_SETTINGS", "error": sanitize_text(str(err))},
                400,
            )
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"保存配置失败：{type(err).__name__}: {err}")}, 500)
        return True

    if path == "/api/test-kline-source":
        try:
            import time as _t
            from quant_system.dashboard.kline_service import fetch_market_klines
            from quant_system.settings_service import validate_custom_kline_url

            saved_cfg = load_runtime_config(srv.runtime_config_path)
            mkt = str(body.get("market") or "tradfi").strip().lower()
            if mkt not in {"tradfi", "crypto"}:
                mkt = "tradfi"
            src = str(body.get("source") or "auto").strip().lower()
            c_url = str(body.get("custom_url") or "").strip()
            c_fmt = str(body.get("custom_format") or "auto").strip().lower()
            c_ah = str(body.get("custom_auth_header") or "Authorization").strip()
            raw_key = str(body.get("api_key") or "").strip()
            test_sym = str(body.get("symbol") or ("SPY" if mkt == "tradfi" else "BTCUSDT")).strip().upper()
            test_iv = str(body.get("interval") or "15m").strip().lower()

            if src == "custom":
                ok_u, err_u = validate_custom_kline_url(c_url)
                if not ok_u:
                    handler._send_json({"ok": False, "error": err_u}, 400)
                    return True
                if not c_url:
                    handler._send_json({"ok": False, "error": "请先填写自定义 K 线端点 URL"}, 400)
                    return True

            # 防密钥外带：若修改了自定义域名且未显式提供待测 Key，则不自动外发本机已保存密钥
            saved_url = saved_cfg.tradfi_kline_custom_url if mkt == "tradfi" else saved_cfg.crypto_kline_custom_url
            eff_key_override: str | None = raw_key if raw_key else None
            if src == "custom" and not raw_key and _extract_url_hostname(c_url) != _extract_url_hostname(saved_url):
                eff_key_override = ""

            t0 = _t.monotonic()
            out = fetch_market_klines(
                market=mkt,
                symbol=test_sym,
                interval=test_iv,
                limit=60,
                runtime_config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
                source_override=src,
                custom_url_override=c_url if src == "custom" else None,
                custom_format_override=c_fmt,
                custom_auth_header_override=c_ah,
                api_key_override=eff_key_override,
                fallback_override=False,
                bypass_cache=True,
            )
            lat_ms = round((_t.monotonic() - t0) * 1000.0, 1)
            handler._send_json(
                {
                    "ok": bool(out.get("ok")),
                    "market": mkt,
                    "source": out.get("source"),
                    "symbol": out.get("symbol"),
                    "interval": out.get("interval"),
                    "count": int(out.get("count") or 0),
                    "last_price": out.get("last_price"),
                    "latency_ms": lat_ms,
                    "error": sanitize_text(str(out.get("error") or "")),
                },
                200,
            )
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"测试 K 线数据源失败：{type(err).__name__}: {err}")}, 500)
        return True

    if path == "/api/test-llm":
        try:
            saved_cfg = load_runtime_config(srv.runtime_config_path)
            merged = saved_cfg.to_dict()
            cfg_in = body.get("config") if isinstance(body.get("config"), dict) else body
            for k in ("llm_provider", "llm_model", "llm_base_url", "llm_enabled", "llm_cost_cap_usd"):
                if k in cfg_in:
                    merged[k] = cfg_in[k]
            if "llm_provider" in cfg_in and not str(cfg_in.get("llm_model") or "").strip():
                merged["llm_model"] = ""
            tmp_cfg = UserRuntimeConfig.from_dict(merged)
            key_override = str(body.get("api_key") or "").strip() or None

            custom_url = str(cfg_in.get("llm_base_url") or "").strip()
            requires_key = bool(LLM_PROVIDER_PRESETS.get(tmp_cfg.llm_provider, {}).get("requires_key", True))
            eff_host = _extract_url_hostname(tmp_cfg.resolved_llm_base_url())
            saved_host = _extract_url_hostname(saved_cfg.resolved_llm_base_url()) if saved_cfg.llm_provider == tmp_cfg.llm_provider else ""
            trusted_hosts = OFFICIAL_LLM_HOSTS.get(tmp_cfg.llm_provider, frozenset())
            untrusted_host_change = bool(requires_key and eff_host and eff_host not in trusted_hosts and eff_host != saved_host)
            if ((custom_url and custom_url != saved_cfg.llm_base_url) or untrusted_host_change) and key_override is None and srv.llm_tester is None:
                handler._send_json(
                    {
                        "ok": False,
                        "message": ("安全限制：修改自定义模型接口地址进行未保存测试时，请显式输入待测 API Key（禁止自动外发本机已保存密钥）。"),
                    },
                    400,
                )
                return True

            if srv.llm_tester is not None:
                res = srv.llm_tester(tmp_cfg, api_key_override=key_override)
            else:
                res = test_llm_connection(
                    tmp_cfg,
                    api_key_override=key_override,
                    secrets_path=srv.secrets_path,
                )
            handler._send_json(res, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "message": sanitize_text(f"测试模型连接异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/test-venue":
        try:
            saved_cfg = load_runtime_config(srv.runtime_config_path)
            merged = saved_cfg.to_dict()
            cfg_in = body.get("config") if isinstance(body.get("config"), dict) else body
            if (cfg_in is not body and any(
                field in body and body[field] != cfg_in.get(field)
                for field in ("ibkr_gateway_url", "ibkr_verify_ssl", "venue_base_url")
            )):
                handler._send_json({"ok": False, "message": "网关配置位置冲突，请核实渠道"}, 400)
                return True
            venues = {str(src["venue"]).strip().lower() for src in (body, cfg_in) if "venue" in src}
            venue_id = next(iter(venues), saved_cfg.venue)
            if len(venues) > 1 or venue_id not in VENUE_PRESETS:
                handler._send_json({"ok": False, "message": "交易渠道无效或冲突"}, 400)
                return True
            if venue_id != saved_cfg.venue:
                merged["venue_base_url"] = ""
            for k in ("venue", "ibkr_gateway_url", "ibkr_verify_ssl", "venue_base_url"):
                if k in cfg_in:
                    merged[k] = cfg_in[k]
            merged["venue"] = venue_id
            tmp_cfg = UserRuntimeConfig.from_dict(merged)

            extra_kwargs: dict[str, str] = {}
            sec_in = body.get("secrets")
            if isinstance(sec_in, dict):
                prefix = f"{venue_id}_"
                if sec_in.get(f"{prefix}api_key"):
                    extra_kwargs["api_key"] = str(sec_in[f"{prefix}api_key"]).strip()
                if sec_in.get(f"{prefix}api_secret"):
                    extra_kwargs["api_secret"] = str(sec_in[f"{prefix}api_secret"]).strip()
                if sec_in.get(f"{prefix}api_passphrase"):
                    extra_kwargs["passphrase"] = str(sec_in[f"{prefix}api_passphrase"]).strip()
                if venue_id == "ibkr" and sec_in.get("ibkr_account_id"):
                    extra_kwargs["account_id"] = str(sec_in["ibkr_account_id"]).strip()
                if venue_id == "moomoo":
                    if sec_in.get("moomoo_account_id"):
                        extra_kwargs["account_id"] = str(sec_in["moomoo_account_id"]).strip()
                    if sec_in.get("moomoo_unlock_pwd"):
                        extra_kwargs["unlock_pwd"] = str(sec_in["moomoo_unlock_pwd"]).strip()
                if venue_id == "tradier":
                    for field in ("access_token", "account_id"):
                        if sec_in.get(f"{prefix}{field}"):
                            extra_kwargs[field] = str(sec_in[f"{prefix}{field}"]).strip()
                if venue_id == "hyperliquid":
                    for field in ("wallet_address", "private_key"):
                        if sec_in.get(f"{prefix}{field}"):
                            extra_kwargs[field] = str(sec_in[f"{prefix}{field}"]).strip()

            custom_vurl = str(cfg_in.get("venue_base_url") or "").strip()
            default_vurl = str(VENUE_PRESETS.get(venue_id, {}).get("default_base_url") or "")
            eff_vhost = _extract_url_hostname(tmp_cfg.venue_base_url or default_vurl)
            saved_default_vurl = str(VENUE_PRESETS.get(saved_cfg.venue, {}).get("default_base_url") or "")
            saved_vhost = _extract_url_hostname(saved_cfg.venue_base_url or saved_default_vurl) if saved_cfg.venue == venue_id else ""
            trusted_vhosts = OFFICIAL_VENUE_HOSTS.get(venue_id, frozenset())
            untrusted_vhost_change = bool(eff_vhost and eff_vhost not in trusted_vhosts and eff_vhost != saved_vhost)
            untrusted_host = bool((custom_vurl and custom_vurl != saved_cfg.venue_base_url) or untrusted_vhost_change)
            if untrusted_host and venue_id in VENUE_PRESETS and venue_id not in {"schwab", "ibkr", "moomoo"} and srv.venue_tester is None:
                required_creds = _REQUIRED_TEST_VENUE_CREDS.get(venue_id, ("api_key", "api_secret"))
                missing = [field for field in required_creds if not str(extra_kwargs.get(field) or "").strip()]
                if missing:
                    handler._send_json(
                        {
                            "ok": False,
                            "message": (
                                f"安全限制：测试未保存的自定义网关时，必须在本请求中提供完整的临时凭据（缺失：{', '.join(missing)}）。禁止复用金库内已保存的密钥对外签名。"
                            ),
                        },
                        400,
                    )
                    return True

            if srv.venue_tester is not None:
                res = srv.venue_tester(venue_id, tmp_cfg, **extra_kwargs)
            else:
                res = test_venue_connection(
                    venue_id,
                    tmp_cfg,
                    secrets_path=srv.secrets_path,
                    **extra_kwargs,
                )
            handler._send_json(res, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "message": sanitize_text(f"测试渠道连接异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/test-webhook":
        try:
            raw_url = str(body.get("webhook_url") or "").strip()
            if not raw_url:
                raw_url = get_secret("alert_webhook_url", env_var="PRISMQUANT_WEBHOOK_URL", path=srv.secrets_path)
            if not raw_url:
                handler._send_json({"ok": False, "message": "未配置合法的 Webhook URL（需以 https:// 或 http:// 开头）"}, 200)
                return True
            if not (raw_url.startswith("https://") or raw_url.startswith("http://")):
                handler._send_json({"ok": False, "message": "安全拦截：Webhook URL 仅允许 https:// 或 http:// 协议"}, 400)
                return True
            if srv.webhook_tester is not None:
                res = srv.webhook_tester(raw_url)
            else:
                parsed_wh = urlparse(raw_url)
                wh_host = str(parsed_wh.hostname or "").strip().lower()
                if not wh_host or wh_host in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}:
                    handler._send_json({"ok": False, "message": "安全拦截：Webhook URL 禁止指向本机回环或内网保留地址"}, 400)
                    return True
                try:
                    try:
                        addresses = [ipaddress.ip_address(wh_host)]
                    except ValueError:
                        # 虚拟网卡模式由同一隧道解析并检查实际目标，禁止额外的系统解析。
                        from quant_system.net.market_proxy import read_pin, tunnel_port
                        try:
                            tunnel = tunnel_port(read_pin())
                        except ConnectionError:
                            tunnel = 0
                        addresses = [] if tunnel else [
                            ipaddress.ip_address(info[4][0])
                            for info in socket.getaddrinfo(wh_host, parsed_wh.port or 443, proto=socket.IPPROTO_TCP)
                        ]
                    for ip_obj in addresses:
                        if ip_obj.is_loopback or ip_obj.is_private or ip_obj.is_link_local or ip_obj.is_reserved:
                            handler._send_json(
                                {"ok": False, "message": "安全拦截：Webhook 目标解析到内网/链路本地保留网段（SSRF 防护）"},
                                400,
                            )
                            return True
                except socket.gaierror:
                    pass
                msg_payload = json.dumps(
                    {
                        "text": "PrismQuant v0.11.0 · Webhook 告警通道连通性测试成功",
                        "content": "PrismQuant v0.11.0 · Webhook 告警通道连通性测试成功",
                        "msg_type": "text",
                    }
                ).encode("utf-8")
                from quant_system.venues.base import open_url_live

                req = urllib.request.Request(
                    raw_url,
                    data=msg_payload,
                    headers={"Content-Type": "application/json", "User-Agent": "PrismQuant/0.11.0"},
                    method="POST",
                )
                with open_url_live(req, timeout=8.0) as resp:
                    code = getattr(resp, "status", 200)
                res = {"ok": 200 <= int(code) < 300, "message": f"Webhook 推送测试成功 (HTTP {code})"}
            handler._send_json(res, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "message": sanitize_text(f"Webhook 测试失败：{type(err).__name__}: {err}")},
                200,
            )
        return True

    if path == "/api/crypto/scan":
        try:
            from quant_system.crypto_derivs.omni_scanner import scan_crypto_omni_matrix

            from quant_system.runtime_config import is_crypto_venue

            rt_cfg = load_runtime_config(srv.runtime_config_path)
            vid = str(body.get("venue") or rt_cfg.venue or "binance").strip().lower()
            if not is_crypto_venue(vid):
                vid = "binance"
            pool_mode = str(body.get("pool_mode") or rt_cfg.crypto_scan_pool or "crypto_major").strip().lower()
            use_llm = bool(body.get("use_llm", False))
            limit = max(1, min(60, int(_safe_float(body.get("limit"), 12.0) or 12)))
            res = scan_crypto_omni_matrix(
                venue=vid,
                pool_mode=pool_mode,
                use_llm=use_llm,
                limit=limit,
                runtime_config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
            )
            handler._send_json({"ok": True, "scan": res}, 200)
        except (ValueError, TypeError) as err:
            handler._send_json({"ok": False, "error": sanitize_text(f"扫描参数无效：{err}")}, 400)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"衍生品扫描失败：{type(err).__name__}: {err}")}, 500)
        return True

    if path in {"/api/crypto/paper-step", "/api/crypto/alpha-x/step"}:
        try:
            from quant_system.paths import crypto_alpha_state_path, crypto_attribution_path
            from quant_system.prism_core.alpha_x.crypto_runner import run_alpha_x_cycle
            from quant_system.prism_core.alpha_x.execution_fsm import (
                ConvexityExecutionFSM,
                alpha_x_state_lock,
                build_attribution_report,
            )

            from quant_system.runtime_config import is_crypto_venue

            rt_cfg = load_runtime_config(srv.runtime_config_path)
            vid = str(body.get("venue") or rt_cfg.venue or "binance").strip().lower()
            if not is_crypto_venue(vid):
                vid = "binance"
            action = str(body.get("action") or "step").strip().lower()
            raw_cap = body.get("capital_usd")
            if raw_cap is not None and str(raw_cap).strip() != "":
                parsed_c = float(raw_cap)
                if not math.isfinite(parsed_c):
                    raise ValueError("capital_usd 必须为有限实数")
                cap = round(min(1_000_000.0, max(20.0, parsed_c)), 2)
            else:
                cap = float(rt_cfg.crypto_paper_capital_usd)
            prof = str(body.get("risk_profile") or rt_cfg.crypto_risk_profile).strip().lower()
            if prof not in {"standard", "micro_challenge"}:
                prof = rt_cfg.crypto_risk_profile
            st_path = crypto_alpha_state_path(vid)
            if action == "reset":
                if raw_cap is not None and str(raw_cap).strip() != "":
                    req_prof = body.get("risk_profile")

                    def _reset_crypto_mut(cfg: UserRuntimeConfig) -> None:
                        cfg.crypto_paper_capital_usd = cap
                        if req_prof in {"standard", "micro_challenge"}:
                            cfg.crypto_risk_profile = prof

                    update_runtime_config_atomic(_reset_crypto_mut, srv.runtime_config_path)
                with alpha_x_state_lock(st_path):
                    fsm = ConvexityExecutionFSM(
                        vid,
                        state_path=st_path,
                        attribution_path=crypto_attribution_path(vid),
                        initial_capital_usd=cap,
                        risk_profile=prof,
                    )
                    st = fsm.reset(initial_capital_usd=cap, risk_profile=prof)
                handler._send_json(
                    {
                        "ok": True,
                        "venue": vid,
                        "capital_usd": cap,
                        "state": st,
                        "attribution": build_attribution_report(st),
                        "opened": [],
                        "step_events": [],
                    },
                    200,
                )
                return True
            lev_in = body.get("leverage")
            req_lev_mode = str(body.get("leverage_mode") or rt_cfg.crypto_leverage_mode or "auto").strip().lower()
            if str(lev_in or "").strip().lower() == "auto":
                req_lev_mode = "auto"
                eff_lev_override = None
            elif lev_in is not None and str(lev_in).strip() != "":
                req_lev_mode = "fixed"
                eff_lev_override = max(1, min(20, int(float(lev_in))))
            else:
                eff_lev_override = None if req_lev_mode == "auto" else int(rt_cfg.futures_leverage)

            req_scope = str(body.get("trade_scope") or rt_cfg.crypto_trade_scope or "crypto_major").strip().lower()
            if req_scope not in {"crypto_major", "tradfi_perps", "both"}:
                req_scope = rt_cfg.crypto_trade_scope

            if str(getattr(rt_cfg, "crypto_strategy_mode", "") or "").strip().lower() == "pure_math_cta":
                # 纯数学 CTA 内部会在拉完外部行情后再细粒度加锁，避免持锁阻塞 1s WS
                res = run_alpha_x_cycle(
                    venue_id=vid,
                    trade_scope=req_scope,
                    capital_usd=cap,
                    risk_profile=prof,
                    leverage_override=eff_lev_override,
                    leverage_mode=req_lev_mode,
                    runtime_config_path=srv.runtime_config_path,
                    secrets_path=srv.secrets_path,
                    kill_switch_path=srv.kill_switch_path,
                )
            else:
                with alpha_x_state_lock(st_path):
                    res = run_alpha_x_cycle(
                        venue_id=vid,
                        trade_scope=req_scope,
                        capital_usd=cap,
                        risk_profile=prof,
                        leverage_override=eff_lev_override,
                        leverage_mode=req_lev_mode,
                        runtime_config_path=srv.runtime_config_path,
                        secrets_path=srv.secrets_path,
                        kill_switch_path=srv.kill_switch_path,
                    )
            handler._send_json(res, 200)
        except (ValueError, TypeError) as err:
            handler._send_json({"ok": False, "error": sanitize_text(f"Alpha-X 参数无效：{err}")}, 400)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"Alpha-X 执行周期失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/crypto/leverage-audit":
        try:
            from quant_system.crypto_derivs.futures_risk_guard import run_leverage_ruin_audit
            from quant_system.paths import crypto_leverage_audit_path

            from quant_system.runtime_config import is_crypto_venue

            rt_cfg = load_runtime_config(srv.runtime_config_path)
            req_v = str(body.get("venue") or rt_cfg.venue or "binance").strip().lower()
            vid = req_v if is_crypto_venue(req_v) else "binance"
            sym = str(body.get("symbol") or "BTCUSDT").strip().upper()[:16]
            res = run_leverage_ruin_audit(symbol=sym, venue=vid, save_path=crypto_leverage_audit_path(vid))
            handler._send_json({"ok": True, "audit": res}, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"杠杆压力测试失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/refresh-radar":
        try:
            from quant_system.risk_radar import build_risk_radar_report, radar_path_for_venue, radar_source_matches

            req_venue_raw = str(body.get("venue") or "").strip().lower()
            cur_cfg = load_runtime_config(srv.runtime_config_path)
            target_venue = req_venue_raw if "venue" in body else cur_cfg.venue
            target_track = VENUE_PRESETS.get(target_venue, {}).get("market_track", "")
            if not radar_source_matches(body, target_venue, target_track, request=True):
                handler._send_json({"ok": False, "error": "不支持的雷达渠道或产品不匹配"}, 400)
                return True
            include_8k_flag = bool(body.get("include_8k", False))
            if srv.radar_refresher is not None and not req_venue_raw:
                report = srv.radar_refresher()
            else:
                # 按目标券商独立落盘，杜绝加密/美股双通道互相串台覆盖
                base_override = srv.risk_radar_path if (srv.risk_radar_path is not None and not req_venue_raw) else None
                target_radar_p = radar_path_for_venue(target_venue, base_override)
                report = build_risk_radar_report(
                    include_8k=include_8k_flag,
                    account_only=req_venue_raw == "schwab" and body.get("account_only") is True and not include_8k_flag,
                    use_deepseek=False,
                    save_path=target_radar_p,
                    venue=target_venue,
                    runtime_config_path=srv.runtime_config_path,
                    secrets_path=srv.secrets_path,
                )
            if not radar_source_matches(report, target_venue, target_track):
                handler._send_json({"ok": False, "error": "雷达快照来源不可核实"}, 502)
                return True
            # 实盘快照刷新完成后立即失效 /api/status SWR 缓存，确保紧随查询 100% 返回最新净值与持仓
            with _STATUS_SWR_LOCK:
                _STATUS_SWR_CACHE.clear()
            handler._send_json({"ok": True, "risk_radar": report}, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"刷新风控雷达失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/system/update/check":
        try:
            from quant_system.github_updater import check_github_updates

            repo_ovr = body.get("repo") if isinstance(body.get("repo"), str) and str(body.get("repo")).strip() else None
            ch_ovr = body.get("channel") if isinstance(body.get("channel"), str) and str(body.get("channel")).strip() else None
            br_ovr = body.get("branch") if isinstance(body.get("branch"), str) and str(body.get("branch")).strip() else None
            force_flag = bool(body.get("force", True))
            res = check_github_updates(
                config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
                repo_override=repo_ovr,
                channel_override=ch_ovr,
                branch_override=br_ovr,
                force=force_flag,
            )
            handler._send_json(res, 200 if res.get("ok") else 400)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"检查 GitHub 更新失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/system/update/apply":
        try:
            from quant_system.github_updater import apply_github_update

            if body.get("confirm") is not True:
                handler._send_json({"ok": False, "error": "缺少用户确认标记 (confirm=true)，已拒绝执行代码更新"}, 400)
                return True
            res = apply_github_update(
                config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
            )
            handler._send_json(res, 200 if res.get("ok") else 409)
        except Exception:  # noqa: BLE001
            handler._send_json({"ok": False, "error": "执行 GitHub 安全更新失败，请核查本地状态"}, 500)
        return True

    if path == "/api/survival/observation":
        try:
            from quant_system.survival_discipline import compute_survival_discipline_report

            action = str(body.get("action") or "start").strip().lower()
            days = max(1, min(90, int(_safe_float(body.get("days"), 14.0) or 14)))
            note = str(body.get("note") or "").strip()[:160]
            now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

            def _obs_mut(cfg: UserRuntimeConfig) -> None:
                if action in {"clear", "stop", "reset"}:
                    cfg.observation_started_utc = ""
                    cfg.observation_note = ""
                else:
                    cfg.observation_started_utc = now_iso
                    cfg.observation_window_days = days
                    cfg.observation_note = note or f"前向静默观察 {days} 天 · 管住手让样本外时间验证"
                cfg.__post_init__()

            updated = update_runtime_config_atomic(_obs_mut, srv.runtime_config_path)
            eff_ledger_p = Path(srv.paper_ledger_path or PAPER_LEDGER_PATH)
            rep = compute_survival_discipline_report(
                cfg=updated,
                tradfi_ledger=_read_json_cached(eff_ledger_p),
            )
            handler._send_json({"ok": True, "survival_discipline": rep}, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"更新前向静默观察期失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/strategies/custom/check":
        from quant_system.strategy.custom_loader import audit_custom_strategy_source, sanitize_strategy_filename

        report = audit_custom_strategy_source(body.get("code", ""))
        handler._send_json({
            "ok": report["ok"],
            "file": sanitize_strategy_filename(body.get("filename") or ""),
            "checks": report["checks"],
            "violations": report["violations"][:10],
        })
        return True

    if path == "/api/strategies/custom/upload":
        from quant_system.strategy.registry import save_user_strategy

        filename = str(body.get("filename") or "custom_strategy.py").strip()
        code = str(body.get("code") or "")
        code_status, res = save_user_strategy(
            filename,
            code,
            user_dir=_custom_strategies_dir_for_server(srv),
        )
        if code_status == 200:
            res["strategies"] = build_strategy_catalog()
        handler._send_json(res, code_status)
        return True

    if path == "/api/strategies/custom/reload":
        from quant_system.strategy.registry import reload_user_strategies

        snap = reload_user_strategies(user_dir=_custom_strategies_dir_for_server(srv))
        handler._send_json({"ok": True, **snap, "strategies": build_strategy_catalog()}, 200)
        return True

    if path == "/api/strategies/custom/delete":
        from quant_system.strategy.registry import delete_user_strategy

        if "expected" in body and not isinstance(body["expected"], dict):
            handler._send_json({"ok": False, "error": "删除条件必须包含文件名和版本"}, 400)
            return True
        sid = str(body.get("strategy_id") or body.get("id") or "").strip()
        code_status, res = delete_user_strategy(
            sid,
            user_dir=_custom_strategies_dir_for_server(srv),
            expected=body.get("expected"),
        )
        if code_status == 200:
            res["strategies"] = build_strategy_catalog()
        handler._send_json(res, code_status)
        return True

    return False


__all__ = [
    "TRADING_GET_PATHS",
    "TRADING_POST_PATHS",
    "handle_trading_get",
    "handle_trading_post",
]
