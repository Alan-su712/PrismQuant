"""PrismQuant V0.9.0 Preview 本机看板与安全操作台 HTTP 服务（默认仅监听 127.0.0.1）。"""

from __future__ import annotations

import gzip
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import webbrowser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from quant_system.dashboard.routes_prediction_lab import (
    PREDICTION_LAB_POST_PATHS,
    handle_prediction_lab_get,
    handle_prediction_lab_post,
)
from quant_system.dashboard.routes_security import (
    SECURITY_POST_PATHS,
    _downgrade_to_paper_atomic,
    _extract_unsealed_venue_creds,
    _offline_pytest_scope_payload,
    _parse_security_qa_input,
    _resolve_unseal_factors,
    handle_security_get,
    handle_security_post,
)
from quant_system.dashboard.routes_trading_settings import (
    TRADING_POST_PATHS,
    handle_trading_get,
    handle_trading_post,
)
from quant_system.dashboard.auth import (
    DashboardAuthManager,
    build_session_cookie_header,
    extract_session_cookie,
)
from quant_system.dashboard.routes_agent_harness import (
    AGENT_HARNESS_POST_PATHS,
    handle_agent_harness_get,
    handle_agent_harness_post,
)
from quant_system.dashboard.routes_research_os import (
    RESEARCH_OS_POST_PATHS,
    handle_research_os_get,
    handle_research_os_post,
)
from quant_system.dashboard.routes_trading_terminal import (
    TRADING_TERMINAL_POST_PATHS,
    handle_trading_terminal_get,
    handle_trading_terminal_post,
)
from quant_system.dashboard.routes_institutional import (
    INSTITUTIONAL_POST_PATHS,
    handle_institutional_get,
    handle_institutional_post,
)
from quant_system.dashboard.status_builder import (
    _CACHE_LOCK,
    _JSON_FILE_CACHE,
    _OPTIONS_SUMMARY_CACHE,
    _SPY_SPOTS_CACHE,
    _build_curves_payload,
    _genome_to_experimental_v45,
    _latest_options_summary,
    _read_json,
    _read_json_cached,
    _resolve_experimental_v45,
    _safe_float,
    _sanitize_json_value,
    _spy_spots_from_options,
    _system_info,
    build_status_payload,
)
from quant_system.engine.runner import enable_kill_switch
from quant_system.paths import (
    CRYPTO_OMNI_SCAN_PATH,
    EVOLUTION_REPORT_PATH,
    FUTURES_PAPER_LEDGER_PATH,
    H19_WATCHLIST_PATH,
    KILL_SWITCH_PATH,
    LEVERAGE_AUDIT_PATH,
    LIVE_LEDGER_PATH,
    LOGS_DIR,
    OPTIONS_SNAPSHOTS_DIR,
    PAPER_LEDGER_PATH,
    PAPER_VALIDATION_PATH,
    PREDICTION_PAPER_LEDGER_PATH,
    PREDICTION_SCAN_PATH,
    RISK_RADAR_PATH,
    RUNTIME,
    STATUS_PATH,
)
from quant_system.runtime_config import DEFAULT_RUNTIME_CONFIG_PATH, load_runtime_config, parse_strict_json
from quant_system.secrets_store import default_secrets_path, default_vault_path, get_vault_for_path
from quant_system.security import HostSecuritySentinel, TamperEvidentAuditChain

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8770
DASHBOARD_DIR = Path(__file__).resolve().parent
HTML_PATH = DASHBOARD_DIR / "index.html"
LOGO_PATH = DASHBOARD_DIR / "logo.svg"
STATIC_ASSET_MAP: dict[str, tuple[Path, str]] = {
    "/static/styles.css": (DASHBOARD_DIR / "styles.css", "css"),
    "/static/i18n.js": (DASHBOARD_DIR / "i18n.js", "js"),
    "/static/kline_chart.js": (DASHBOARD_DIR / "kline_chart.js", "js"),
    "/static/research_os.js": (DASHBOARD_DIR / "research_os.js", "js"),
    "/static/trading_terminal.js": (DASHBOARD_DIR / "trading_terminal.js", "js"),
    "/static/risk_center.js": (DASHBOARD_DIR / "risk_center.js", "js"),
    "/static/app_core.js": (DASHBOARD_DIR / "app_core.js", "js"),
    "/static/settings_extras.js": (DASHBOARD_DIR / "settings_extras.js", "js"),
    "/static/app_panels.js": (DASHBOARD_DIR / "app_panels.js", "js"),
    "/static/onboarding.js": (DASHBOARD_DIR / "onboarding.js", "js"),
    "/static/vendor/lightweight-charts.standalone.production.js": (
        DASHBOARD_DIR / "vendor" / "lightweight-charts.standalone.production.js",
        "js",
    ),
    "/static/locales/ja.json": (DASHBOARD_DIR / "locales" / "ja.json", "json"),
    "/static/locales/ko.json": (DASHBOARD_DIR / "locales" / "ko.json", "json"),
    "/static/locales/de.json": (DASHBOARD_DIR / "locales" / "de.json", "json"),
    "/static/locales/fr.json": (DASHBOARD_DIR / "locales" / "fr.json", "json"),
    "/static/locales/es.json": (DASHBOARD_DIR / "locales" / "es.json", "json"),
    "/static/locales/en_backend_rules.json": (DASHBOARD_DIR / "locales" / "en_backend_rules.json", "json"),
}

_STATIC_CACHE_LOCK = threading.RLock()
# key: asset_path_str -> (mtime_ns, size, etag, raw_bytes, gz_bytes)
_STATIC_CACHE: dict[str, tuple[int, int, str, bytes, bytes]] = {}
_INDEX_HTML_CACHE: dict[tuple, tuple[bytes, bytes]] = {}
_ASSET_TAG_RE = re.compile(r'((?:href|src)=["\'])(/static/[A-Za-z0-9_./-]+\.(?:css|js))(["\'])')


def _load_static_asset_cached(asset_path: Path) -> tuple[str, bytes, bytes]:
    """按文件 (mtime_ns, size) 缓存静态资源原文、ETag 与 gzip 预压缩体，实现 <1ms 零重复压缩。"""
    key = str(asset_path)
    st = asset_path.stat()
    mtime_ns, size = st.st_mtime_ns, st.st_size
    with _STATIC_CACHE_LOCK:
        cached = _STATIC_CACHE.get(key)
        if cached is not None and cached[0] == mtime_ns and cached[1] == size:
            return cached[2], cached[3], cached[4]
    raw = asset_path.read_bytes()
    digest = hashlib.sha1(raw).hexdigest()[:16]
    etag = f'W/"{digest}"'
    gz = gzip.compress(raw, compresslevel=5) if len(raw) >= 512 else b""
    with _STATIC_CACHE_LOCK:
        _STATIC_CACHE[key] = (mtime_ns, size, etag, raw, gz)
    return etag, raw, gz


def _inject_asset_version_hashes(html: str) -> str:
    """在运行时为 index.html 的 /static/*.css|js 自动附加 ?v=<hash>，改代码刷新即生效，无需手动 Ctrl+F5。"""

    def _repl(m: re.Match[str]) -> str:
        prefix, route, suffix = m.group(1), m.group(2), m.group(3)
        entry = STATIC_ASSET_MAP.get(route)
        if entry is None:
            return m.group(0)
        fp = entry[0]
        try:
            st = fp.stat()
            ver = hashlib.sha1(f"{st.st_mtime_ns}:{st.st_size}".encode("ascii")).hexdigest()[:8]
            return f"{prefix}{route}?v={ver}{suffix}"
        except OSError:
            return m.group(0)

    return _ASSET_TAG_RE.sub(_repl, html)


def _load_index_html_cached(csrf_token: str) -> tuple[bytes, bytes]:
    """按 index.html + 全部静态资产签名 + CSRF Token 缓存首页 HTML 原文与 gzip 预压缩体。"""
    st = HTML_PATH.stat()
    asset_sig_list: list[tuple[str, int, int]] = []
    for route, (fp, _) in STATIC_ASSET_MAP.items():
        try:
            fst = fp.stat()
            asset_sig_list.append((route, fst.st_mtime_ns, fst.st_size))
        except OSError:
            continue
    cache_key = (st.st_mtime_ns, st.st_size, tuple(asset_sig_list), csrf_token)
    with _STATIC_CACHE_LOCK:
        cached = _INDEX_HTML_CACHE.get(cache_key)
        if cached is not None:
            return cached
    html = HTML_PATH.read_text(encoding="utf-8").replace("__CSRF_TOKEN__", csrf_token).replace("__AIQ_CSRF_TOKEN__", csrf_token)
    html = _inject_asset_version_hashes(html)
    raw = html.encode("utf-8")
    gz = gzip.compress(raw, compresslevel=5) if len(raw) >= 512 else b""
    with _STATIC_CACHE_LOCK:
        _INDEX_HTML_CACHE.clear()
        _INDEX_HTML_CACHE[cache_key] = (raw, gz)
    return raw, gz


CSP_POLICY = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; font-src 'self' data:; "
    "connect-src 'self' wss://*.binance.com wss://data-stream.binance.vision wss://*.binance.vision wss://*.bybit.com wss://*.okx.com; "
    "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)
LIGHTWEIGHT_CHARTS_VERSION = "5.4.0"
_TV_ADVANCED_CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval' blob:; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
    "font-src 'self' data:; worker-src 'self' blob:; "
    "frame-ancestors 'self'; base-uri 'self'; form-action 'self'"
)
_TV_ADVANCED_MIME: dict[str, str] = {
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".json": "application/json; charset=utf-8",
    ".map": "application/json; charset=utf-8",
}


def _tv_advanced_byol_root(srv: Any) -> Path:
    """定位 BYOL TradingView Advanced Charts 本机目录（位于 .gitignore 忽略的 .runtime/ 下）。"""
    rcp = getattr(srv, "runtime_config_path", None)
    if rcp is not None:
        base = Path(rcp).resolve().parent
        if base != RUNTIME.resolve():
            return base / "tradingview_advanced"
    return RUNTIME / "tradingview_advanced"


def _inspect_tv_advanced_byol(srv: Any) -> dict[str, Any]:
    """只读探测本地 TradingView Lightweight Charts 内置状态与 BYOL Advanced Charts 授权库安装态。"""
    vendor_lc = DASHBOARD_DIR / "vendor" / "lightweight-charts.standalone.production.js"
    byol_root = _tv_advanced_byol_root(srv)
    lib_dir = byol_root / "charting_library"
    candidates = [
        ("charting_library/charting_library.standalone.js", lib_dir / "charting_library.standalone.js"),
        ("charting_library/charting_library.js", lib_dir / "charting_library.js"),
    ]
    entry_rel = ""
    for rel, fp in candidates:
        if fp.is_file():
            entry_rel = rel
            break
    file_count = 0
    if lib_dir.is_dir():
        try:
            file_count = sum(1 for p in lib_dir.rglob("*") if p.is_file())
        except OSError:
            file_count = 0
    cfg_engine = "lightweight"
    try:
        cfg_engine = load_runtime_config(getattr(srv, "runtime_config_path", None)).chart_engine
    except Exception:
        cfg_engine = "lightweight"
    byol_installed = bool(entry_rel)
    effective_engine = cfg_engine
    if effective_engine == "tv_advanced_byol" and not byol_installed:
        effective_engine = "lightweight"
    return {
        "ok": True,
        "lightweight_version": LIGHTWEIGHT_CHARTS_VERSION,
        "lightweight_ready": vendor_lc.is_file(),
        "lightweight_license": "Apache-2.0",
        "byol_installed": byol_installed,
        "byol_entry": f"/tv-advanced/{entry_rel}" if entry_rel else "",
        "byol_library_path": "/tv-advanced/charting_library/",
        "byol_dir": str(lib_dir),
        "byol_file_count": file_count,
        "configured_engine": cfg_engine,
        "effective_engine": effective_engine,
    }


def _resolve_tv_advanced_asset(byol_root: Path, url_path: str) -> tuple[Path | None, str, int]:
    """安全解析 /tv-advanced/<relpath>，先 URL 解码再严格防路径穿越与非法文件扩展名访问。"""
    raw_rel = url_path.removeprefix("/tv-advanced/")
    rel = unquote(raw_rel).lstrip("/")
    if not rel or ".." in rel.split("/") or "\\" in rel or "\x00" in rel or ":" in rel:
        return None, "", 403
    try:
        root_resolved = byol_root.resolve()
        target = (root_resolved / rel).resolve()
        target.relative_to(root_resolved)
    except Exception:
        return None, "", 403
    ext = target.suffix.lower()
    mime = _TV_ADVANCED_MIME.get(ext)
    if not mime:
        return None, "", 403
    if not target.is_file():
        return None, "", 404
    return target, mime, 200


AUTH_POST_PATHS: frozenset[str] = frozenset(
    {
        "/api/auth/setup",
        "/api/auth/login",
        "/api/auth/logout",
        "/api/auth/reset-totp",
        "/api/auth/factory-reset",
        "/api/onboarding/complete",
    }
)

ALLOWED_POST_PATHS: frozenset[str] = (
    SECURITY_POST_PATHS
    | TRADING_POST_PATHS
    | PREDICTION_LAB_POST_PATHS
    | AGENT_HARNESS_POST_PATHS
    | RESEARCH_OS_POST_PATHS
    | TRADING_TERMINAL_POST_PATHS
    | INSTITUTIONAL_POST_PATHS
    | AUTH_POST_PATHS
)


def is_valid_origin(origin_header: str, expected_port: int) -> bool:
    if not origin_header:
        return False
    parsed = urlparse(origin_header.strip())
    return parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost"} and parsed.port == expected_port


def is_valid_host(host_header: str, expected_port: int) -> bool:
    """严格校验 Host 请求头仅允许本机回环地址，彻底阻断 DNS Rebinding 攻击。"""
    raw = str(host_header or "").strip().lower()
    if not raw:
        return False
    allowed = {
        "127.0.0.1",
        "localhost",
        f"127.0.0.1:{expected_port}",
        f"localhost:{expected_port}",
    }
    return raw in allowed


def _is_valid_non_loopback_host(host_header: str, expected_port: int) -> bool:
    raw = str(host_header or "").strip()
    if not raw or any(ch.isspace() for ch in raw):
        return False
    parsed = urlparse(f"http://{raw}")
    return bool(parsed.hostname) and (parsed.port in {None, expected_port})


def _is_valid_non_loopback_origin(origin_header: str, host_header: str, expected_port: int) -> bool:
    if not origin_header:
        return False
    parsed = urlparse(origin_header.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    req_host = urlparse(f"http://{str(host_header or '').strip()}").hostname or ""
    return parsed.hostname.lower() == req_host.lower() and (parsed.port in {None, expected_port})


class DashboardServer(ThreadingHTTPServer):
    """带独立 CSRF Token、Host/CSP 防护、可选访问令牌与路径隔离的高性能低延迟看板服务器。"""

    allow_reuse_address = os.name != "nt"
    daemon_threads = True
    request_queue_size = 128

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        status_path: Path | None = None,
        paper_ledger_path: Path | None = None,
        live_ledger_path: Path | None = None,
        validation_path: Path | None = None,
        kill_switch_path: Path | None = None,
        logs_dir: Path | None = None,
        risk_radar_path: Path | None = None,
        h19_watchlist_path: Path | None = None,
        options_snapshots_dir: Path | None = None,
        evolution_report_path: Path | None = None,
        alpha_state_path: Path | None = None,
        genome_path: Path | None = None,
        runtime_config_path: Path | None = None,
        secrets_path: Path | None = None,
        vault_path: Path | None = None,
        security_audit_path: Path | None = None,
        radar_refresher=None,
        llm_tester=None,
        venue_tester=None,
        webhook_tester=None,
        scope_transport=None,
        api_scope_auditor=None,
        allow_test_permissions_payload: bool = False,
        allow_non_loopback: bool = False,
        dashboard_token: str | None = None,
        enable_background_feeds: bool | None = None,
    ) -> None:
        self.csrf_token = secrets.token_urlsafe(24)
        self.pre_auth_token = secrets.token_urlsafe(24)
        self.allow_test_permissions_payload: bool = bool(allow_test_permissions_payload)
        self.allow_non_loopback: bool = bool(allow_non_loopback)
        raw_dash_token = dashboard_token if dashboard_token is not None else os.environ.get("PRISMQUANT_DASHBOARD_TOKEN", "")
        self.dashboard_token: str = str(raw_dash_token or "").strip()
        self.enable_background_feeds: bool = (server_address[1] != 0) if enable_background_feeds is None else bool(enable_background_feeds)

        self.status_path = Path(status_path) if status_path is not None else None
        self.paper_ledger_path = Path(paper_ledger_path) if paper_ledger_path is not None else None
        self.live_ledger_path = Path(live_ledger_path) if live_ledger_path is not None else None
        self.validation_path = Path(validation_path or PAPER_VALIDATION_PATH)
        self.kill_switch_path = Path(kill_switch_path or KILL_SWITCH_PATH)
        self.logs_dir = Path(logs_dir) if logs_dir is not None else None
        self.risk_radar_path = Path(risk_radar_path) if risk_radar_path is not None else None
        self.h19_watchlist_path = Path(h19_watchlist_path or H19_WATCHLIST_PATH)
        self.options_snapshots_dir = Path(options_snapshots_dir or OPTIONS_SNAPSHOTS_DIR)
        self.evolution_report_path = Path(evolution_report_path or EVOLUTION_REPORT_PATH)
        self.alpha_state_path = Path(alpha_state_path) if alpha_state_path is not None else None
        self.genome_path = Path(genome_path) if genome_path is not None else None
        self.runtime_config_path = Path(runtime_config_path) if runtime_config_path is not None else None

        _effective_secrets = Path(secrets_path) if secrets_path is not None else None
        if _effective_secrets is None and vault_path is None:
            _sandbox_probe = self.runtime_config_path or self.status_path or (Path(kill_switch_path) if kill_switch_path is not None else None)
            if _sandbox_probe is not None:
                try:
                    _sandbox_probe.resolve().relative_to(RUNTIME.resolve())
                except ValueError:
                    _effective_secrets = _sandbox_probe.parent / "app-secrets.dpapi"
        self.secrets_path = _effective_secrets
        self.vault_path = Path(vault_path) if vault_path is not None else default_vault_path(self.secrets_path)
        eff_logs_base = self.logs_dir if self.logs_dir is not None else LOGS_DIR
        self.security_audit_path = Path(security_audit_path) if security_audit_path is not None else (eff_logs_base.parent / "security_audit_chain.jsonl")
        self.security_audit = TamperEvidentAuditChain(self.security_audit_path)
        auth_base_dir = (
            self.security_audit_path.parent
            if (security_audit_path is not None or logs_dir is not None)
            else (self.runtime_config_path.parent if self.runtime_config_path is not None else self.security_audit_path.parent)
        )
        self.auth_manager = DashboardAuthManager(auth_base_dir / "dashboard_auth.json")
        self.host_sentinel = HostSecuritySentinel(pin_store_path=self.security_audit_path.parent / "tls_cert_pins.json")
        self.radar_refresher = radar_refresher
        self.llm_tester = llm_tester
        self.venue_tester = venue_tester
        self.webhook_tester = webhook_tester
        self.scope_transport = scope_transport
        self.api_scope_auditor = api_scope_auditor
        self._security_lock = threading.Lock()
        self._pending_enroll: dict[str, str] | None = None

        def _on_vault_emergency_lock(info: dict[str, Any]) -> None:
            reason = str(info.get("reason") or "vault_emergency_lock")
            enable_kill_switch(f"安全金库紧急锁定触发急停 ({reason})", path=self.kill_switch_path)
            try:
                _downgrade_to_paper_atomic(self.runtime_config_path)
            except Exception:  # noqa: BLE001
                pass
            try:
                self.security_audit.record(
                    "VAULT_EMERGENCY_LOCK",
                    "CRITICAL",
                    {
                        "reason": reason,
                        "failed_attempts": info.get("failed_attempts", 0),
                    },
                )
            except Exception:  # noqa: BLE001
                pass

        self.security_vault = get_vault_for_path(
            self.vault_path,
            on_emergency_lock=_on_vault_emergency_lock,
        )
        self.security_vault._audit_chain = self.security_audit
        super().__init__(server_address, _Handler)

    def resolved_risk_radar_path(self) -> Path:
        if self.risk_radar_path is not None:
            return self.risk_radar_path
        from quant_system.risk_radar import radar_path_for_venue

        cur_cfg = load_runtime_config(self.runtime_config_path)
        return radar_path_for_venue(cur_cfg.venue)


def _strip_volatile_clock_for_etag(safe_payload: Any) -> Any:
    """算弱 ETag 时剥离每秒跳动的纯墙钟字段（响应原文仍完整保留），确保实质无变化时跨秒仍命中 304。"""
    if not isinstance(safe_payload, dict):
        return safe_payload
    changed = False
    out = dict(safe_payload)
    sys_blk = out.get("system")
    if isinstance(sys_blk, dict) and isinstance(sys_blk.get("session_info"), dict):
        sys_copy = dict(sys_blk)
        si_copy = dict(sys_blk["session_info"])
        si_copy.pop("now_et", None)
        si_copy.pop("now_bj", None)
        sys_copy["session_info"] = si_copy
        out["system"] = sys_copy
        changed = True
    sd_blk = out.get("survival_discipline")
    if isinstance(sd_blk, dict) and "as_of_utc" in sd_blk:
        sd_copy = dict(sd_blk)
        sd_copy.pop("as_of_utc", None)
        out["survival_discipline"] = sd_copy
        changed = True
    return out if changed else safe_payload


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 15
    # 启用 TCP_NODELAY，彻底消除 Windows 回环 40~200ms Delayed ACK 延迟
    disable_nagle_algorithm = True

    def address_string(self) -> str:
        # 跳过标准库反向 DNS (getfqdn) 阻塞查表
        return str(self.client_address[0]) if self.client_address else "127.0.0.1"

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def _send_security_headers(self, *, sameorigin_frame: bool = False) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN" if sameorigin_frame else "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", _TV_ADVANCED_CSP if sameorigin_frame else CSP_POLICY)
        cookie_val = getattr(self, "_pending_auth_cookie", "")
        if cookie_val:
            self.send_header(
                "Set-Cookie",
                f"pq_dash_session={cookie_val}; Path=/; HttpOnly; SameSite=Strict",
            )
            self._pending_auth_cookie = ""

    def _accepts_gzip(self) -> bool:
        hdrs = getattr(self, "headers", None)
        if hdrs is None:
            return False
        ae = str(hdrs.get("Accept-Encoding") or "").lower()
        return "gzip" in ae

    def _send_payload_bytes(
        self,
        raw_bytes: bytes,
        *,
        content_type: str,
        status: int = 200,
        cache_control: str = "no-store",
        etag: str = "",
        precompressed_gz: bytes | None = None,
        sameorigin_frame: bool = False,
    ) -> None:
        hdrs = getattr(self, "headers", None)
        req_ver = str(getattr(self, "request_version", "") or "")
        conn_hdr = str((hdrs.get("Connection") if hdrs is not None else "") or "").strip().lower()
        keep_alive = bool(hdrs is not None and req_ver.startswith("HTTP/1.1") and "close" not in conn_hdr
                          and not getattr(self, "close_connection", False))
        try:
            if etag and status == 200:
                inm = str((hdrs.get("If-None-Match") if hdrs is not None else None) or "").strip()
                bare_etag = etag.removeprefix("W/")
                if inm and (inm == etag or inm == bare_etag or etag in {p.strip() for p in inm.split(",")}):
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.send_header("Cache-Control", cache_control)
                    if sameorigin_frame:
                        self._send_security_headers(sameorigin_frame=True)
                    else:
                        self._send_security_headers()
                    if keep_alive:
                        self.send_header("Connection", "keep-alive")
                        self.send_header("Keep-Alive", "timeout=15, max=100")
                        self.close_connection = False
                    else:
                        self.send_header("Connection", "close")
                        self.close_connection = True
                    self.end_headers()
                    return

            use_gzip = self._accepts_gzip() and len(raw_bytes) >= 512
            if use_gzip:
                body = precompressed_gz if precompressed_gz else gzip.compress(raw_bytes, compresslevel=5)
            else:
                body = raw_bytes

            self.send_response(status)
            self.send_header("Content-Type", content_type)
            if use_gzip:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            if etag:
                self.send_header("ETag", etag)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache_control)
            pending_admin_cookie = getattr(self, "_pending_admin_cookie", None)
            if pending_admin_cookie:
                self.send_header("Set-Cookie", pending_admin_cookie)
                self._pending_admin_cookie = None
            if sameorigin_frame:
                self._send_security_headers(sameorigin_frame=True)
            else:
                self._send_security_headers()
            if keep_alive:
                self.send_header("Connection", "keep-alive")
                self.send_header("Keep-Alive", "timeout=15, max=100")
                self.close_connection = False
            else:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True

    def _send_json(
        self,
        payload: dict,
        status: int = 200,
        *,
        enable_etag: bool = False,
        ignore_clock_in_etag: bool = False,
    ) -> None:
        safe_payload = _sanitize_json_value(payload)
        body = json.dumps(safe_payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if enable_etag and status == 200:
            hash_bytes = json.dumps(_strip_volatile_clock_for_etag(safe_payload), ensure_ascii=False, allow_nan=False).encode("utf-8") if ignore_clock_in_etag else body
            etag = f'W/"{hashlib.sha1(hash_bytes).hexdigest()[:16]}"'
        else:
            etag = ""
        self._send_payload_bytes(
            body,
            content_type="application/json; charset=utf-8",
            status=status,
            cache_control="no-store",
            etag=etag,
        )

    def _send_html(self, html: str) -> None:
        body = html.encode("utf-8")
        self._send_payload_bytes(
            body,
            content_type="text/html; charset=utf-8",
            status=200,
            cache_control="no-store",
        )

    def _send_svg(self, svg_bytes: bytes) -> None:
        self._send_payload_bytes(
            svg_bytes,
            content_type="image/svg+xml; charset=utf-8",
            status=200,
            cache_control="public, max-age=3600",
        )

    def _send_css(self, css_bytes: bytes, *, etag: str = "", gz: bytes | None = None, cache_control: str = "no-store") -> None:
        self._send_payload_bytes(
            css_bytes,
            content_type="text/css; charset=utf-8",
            status=200,
            cache_control=cache_control,
            etag=etag,
            precompressed_gz=gz,
        )

    def _send_js(self, js_bytes: bytes, *, etag: str = "", gz: bytes | None = None, cache_control: str = "no-store") -> None:
        self._send_payload_bytes(
            js_bytes,
            content_type="application/javascript; charset=utf-8",
            status=200,
            cache_control=cache_control,
            etag=etag,
            precompressed_gz=gz,
        )

    def _send_raw_json(self, json_bytes: bytes, *, etag: str = "", gz: bytes | None = None, cache_control: str = "no-store") -> None:
        self._send_payload_bytes(
            json_bytes,
            content_type="application/json; charset=utf-8",
            status=200,
            cache_control=cache_control,
            etag=etag,
            precompressed_gz=gz,
        )

    def _handle_sse_stream(self, srv: DashboardServer, qs: dict[str, list[str]]) -> None:
        """统一低开销 SSE 实时事件流（推送引擎心跳、风控告警计数、Schwab 令牌健康态与盯市更新戳）。"""
        try:
            max_events = int((qs.get("max_events") or ["25"])[0])
        except ValueError:
            max_events = 25
        max_events = max(1, min(60, max_events))
        try:
            interval_ms = int((qs.get("interval_ms") or ["2000"])[0])
        except ValueError:
            interval_ms = 2000
        interval_sec = max(0.05, min(10.0, interval_ms / 1000.0))

        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self._send_security_headers()
            self.send_header("Connection", "close")
            self.end_headers()

            from quant_system.broker import schwab_oauth
            from quant_system.engine.runner import is_kill_switch_active

            for seq in range(1, max_events + 1):
                rt_cfg = load_runtime_config(srv.runtime_config_path)
                kill_on = is_kill_switch_active(srv.kill_switch_path)
                try:
                    tok_health = schwab_oauth.get_token_health()
                except Exception:  # noqa: BLE001
                    tok_health = {"configured": False, "status": "unconfigured", "needs_reauth": False}
                status_mtime = 0
                try:
                    if srv.status_path is not None and srv.status_path.is_file():
                        status_mtime = int(srv.status_path.stat().st_mtime_ns // 1_000_000)
                except OSError:
                    status_mtime = 0
                ev_payload = {
                    "seq": seq,
                    "ts_ms": int(time.time() * 1000),
                    "venue": rt_cfg.venue,
                    "active_domain": rt_cfg.active_domain,
                    "execution_mode": rt_cfg.execution_mode,
                    "kill_switch": kill_on,
                    "status_mtime_ms": status_mtime,
                    "schwab_token_health": tok_health,
                }
                chunk = f"event: tick\ndata: {json.dumps(ev_payload, ensure_ascii=False)}\n\n".encode("utf-8")
                self.wfile.write(chunk)
                self.wfile.flush()
                if seq < max_events:
                    time.sleep(interval_sec)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            self.close_connection = True

    def _verify_dashboard_token(self, srv: DashboardServer, qs: dict[str, list[str]]) -> bool:
        expected = srv.dashboard_token
        if not expected:
            return True
        cookie_sig = hmac.new(
            expected.encode("utf-8"),
            b"pq_dash_session_v1",
            hashlib.sha256,
        ).hexdigest()

        auth_hdr = str(self.headers.get("Authorization") or "").strip()
        if auth_hdr.lower().startswith("bearer "):
            cand = auth_hdr[7:].strip()
            if cand and secrets.compare_digest(cand, expected):
                return True

        pq_hdr = str(self.headers.get("X-PrismQuant-Auth") or "").strip()
        if pq_hdr and secrets.compare_digest(pq_hdr, expected):
            return True

        q_tok = str((qs.get("token") or [""])[0] or "").strip()
        if q_tok and secrets.compare_digest(q_tok, expected):
            self._pending_auth_cookie = cookie_sig
            return True

        raw_cookie = self.headers.get("Cookie")
        if raw_cookie:
            try:
                jar = SimpleCookie()
                jar.load(raw_cookie)
                morsel = jar.get("pq_dash_session")
                if morsel is not None and morsel.value:
                    if secrets.compare_digest(morsel.value, cookie_sig) or secrets.compare_digest(morsel.value, expected):
                        return True
            except Exception:  # noqa: BLE001
                pass
        return False

    def _read_body_bytes(self, max_bytes: int = 1_048_576) -> tuple[bytes | None, str | None, int]:
        """长度有歧义时关闭连接，不把残余字节当作下一次请求。"""
        lengths = [value for name, value in self.headers.items() if name.lower() == "content-length"]
        if any(name.lower() == "transfer-encoding" for name in self.headers):
            self.close_connection = True
            return None, "不支持 Transfer-Encoding 分块请求", 400
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]+", lengths[0]):
            self.close_connection = True
            return None, "无效的 Content-Length", 400
        digits = lengths[0].lstrip("0") or "0"
        if len(digits) > len(str(max_bytes)) or int(digits) > max_bytes:
            self.close_connection = True
            return None, "请求体超过上限", 413
        length = int(digits)
        try:
            raw = self.rfile.read(length) if length else b""
        except OSError:
            raw = None
        if raw is None or len(raw) != length:
            self.close_connection = True
            return None, "请求体不完整", 400
        return raw, None, 200

    def _read_json_body(self, max_bytes: int = 1_048_576) -> tuple[dict | None, str | None]:
        raw, error, _ = self._read_body_bytes(max_bytes)
        if raw is None:
            return None, error
        if not raw:
            return {}, None
        try:
            parsed = parse_strict_json(raw)
        except (ValueError, RecursionError):
            return None, "请求体不是合法的 JSON 对象"
        if not isinstance(parsed, dict):
            return None, "请求体必须是 JSON 对象"
        return parsed, None

    def do_GET(self) -> None:
        self._pending_auth_cookie = ""
        self._pending_admin_cookie = None
        srv: DashboardServer = self.server  # type: ignore[assignment]
        parsed_url = urlparse(self.path)
        qs = parse_qs(parsed_url.query)
        host_hdr = self.headers.get("Host", "")

        host_ok = is_valid_host(host_hdr, srv.server_port) or (srv.allow_non_loopback and bool(srv.dashboard_token) and _is_valid_non_loopback_host(host_hdr, srv.server_port))
        if not host_ok:
            self._send_json({"error": "Host 校验失败：仅允许本机 127.0.0.1 / localhost 访问"}, 403)
            return

        if not self._verify_dashboard_token(srv, qs):
            self._send_json(
                {
                    "ok": False,
                    "code": "UNAUTHORIZED",
                    "error": "未授权访问：请提供有效的 Dashboard 访问令牌 (Bearer / X-PrismQuant-Auth / ?token=)",
                },
                401,
            )
            return

        path = parsed_url.path
        sec_site = str(self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_site == "cross-site" and path.startswith("/api/"):
            self._send_json({"error": "禁止跨站页面读取本机看板 API"}, 403)
            return

        admin_tok = extract_session_cookie(self.headers.get("Cookie"))
        if path in {"/", "/index.html"}:
            bootstrap_tok = srv.pre_auth_token if (srv.auth_manager.is_enabled() and not srv.auth_manager.is_authenticated(admin_tok)) else srv.csrf_token
            raw_html, gz_html = _load_index_html_cached(bootstrap_tok)
            self._send_payload_bytes(
                raw_html,
                content_type="text/html; charset=utf-8",
                status=200,
                cache_control="no-store",
                precompressed_gz=gz_html,
            )
            return
        if path == "/api/ping":
            self._send_json({"ok": True, "ts_ms": int(time.time() * 1000), "tcp_nodelay": True}, 200)
            return
        if path == "/api/auth/status":
            eff_rt_cfg = srv.runtime_config_path if srv.runtime_config_path is not None else DEFAULT_RUNTIME_CONFIG_PATH
            eff_sec = srv.secrets_path if srv.secrets_path is not None else default_secrets_path()
            is_fresh = not (
                eff_rt_cfg.is_file()
                or eff_sec.is_file()
                or (srv.vault_path is not None and srv.vault_path.is_file())
            )
            totp_on = False
            try:
                totp_on = srv.security_vault.is_enrolled()
            except Exception:
                totp_on = False
            st_payload = srv.auth_manager.status(admin_tok, is_fresh_workspace=is_fresh, totp_enrolled=totp_on)
            st_payload["login_mfa_required"] = False
            if isinstance(st_payload, dict):
                if srv.auth_manager.is_enabled() and not srv.auth_manager.is_authenticated(admin_tok):
                    st_payload["pre_auth_token"] = srv.pre_auth_token
                else:
                    st_payload["csrf_token"] = srv.csrf_token
            self._send_json(st_payload, 200)
            return
        if path.startswith("/api/") and srv.auth_manager.is_enabled() and not srv.auth_manager.is_authenticated(admin_tok):
            self._send_json(
                {
                    "ok": False,
                    "code": "ADMIN_AUTH_REQUIRED",
                    "error": "本地管理员登录保护已启用，请先登录管理员账户",
                },
                401,
            )
            return
        if path == "/api/chart/tv-advanced/status":
            self._send_json(_inspect_tv_advanced_byol(srv), 200)
            return
        if path.startswith("/tv-advanced/"):
            if srv.auth_manager.is_enabled() and not srv.auth_manager.is_authenticated(admin_tok):
                self._send_json(
                    {
                        "ok": False,
                        "code": "ADMIN_AUTH_REQUIRED",
                        "error": "本地管理员登录保护已启用，请先登录管理员账户",
                    },
                    401,
                )
                return
            target, mime, status_code = _resolve_tv_advanced_asset(_tv_advanced_byol_root(srv), path)
            if target is None:
                self._send_json({"ok": False, "error": "TradingView 专业版静态资产不可访问或不存在"}, status_code)
                return
            try:
                etag, raw_bytes, gz_bytes = _load_static_asset_cached(target)
            except OSError:
                self._send_json({"ok": False, "error": "TradingView 专业版静态资产读取失败"}, 404)
                return
            self._send_payload_bytes(
                raw_bytes,
                content_type=mime,
                status=200,
                cache_control="no-cache",
                etag=etag,
                precompressed_gz=gz_bytes,
                sameorigin_frame=True,
            )
            return
        if path == "/api/stream/events":
            self._handle_sse_stream(srv, qs)
            return
        static_entry = STATIC_ASSET_MAP.get(path)
        if static_entry is not None:
            asset_path, asset_kind = static_entry
            if asset_path.is_file():
                etag, raw_bytes, gz_bytes = _load_static_asset_cached(asset_path)
                # 带内容指纹 ?v= 的资产采用 immutable 强缓存（改文件自动换哈希，零多余往返）；裸路径保持 no-store 兼容旧契约
                cc = "public, max-age=31536000, immutable" if qs.get("v") else "no-store"
                if asset_kind == "css":
                    self._send_css(raw_bytes, etag=etag, gz=gz_bytes, cache_control=cc)
                elif asset_kind == "json":
                    self._send_raw_json(raw_bytes, etag=etag, gz=gz_bytes, cache_control=cc)
                else:
                    self._send_js(raw_bytes, etag=etag, gz=gz_bytes, cache_control=cc)
            else:
                self._send_json({"error": "未找到静态资源"}, 404)
            return
        if path in {"/logo.svg", "/favicon.ico"}:
            if LOGO_PATH.is_file():
                self._send_svg(LOGO_PATH.read_bytes())
            else:
                self._send_json({"error": "未找到图标资源"}, 404)
            return
        if path in {"/evidence", "/evidence/"}:
            if srv.auth_manager.is_enabled() and not srv.auth_manager.is_authenticated(admin_tok):
                self._send_json(
                    {
                        "ok": False,
                        "code": "ADMIN_AUTH_REQUIRED",
                        "error": "本地管理员登录保护已启用，请先登录管理员账户",
                    },
                    401,
                )
                return
            from quant_system.research_os.evidence_ledger import build_evidence_payload, render_evidence_html

            self._send_html(render_evidence_html(build_evidence_payload()))
            return
        if path == "/api/evidence/ledger":
            from quant_system.research_os.evidence_ledger import build_evidence_payload

            self._send_json(build_evidence_payload())
            return
        if path == "/api/risk/overview":
            try:
                from quant_system.dashboard.risk_overview import build_risk_center_payload

                req_venue = str((qs.get("venue") or [""])[0] or "").strip().lower() or None
                payload = build_risk_center_payload(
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
                    venue_override=req_venue,
                )
                self._send_json(payload, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"error": f"风控中心聚合失败：{type(err).__name__}: {err}"}, 500)
            return

        if handle_security_get(self, srv, path, qs):
            return
        if handle_trading_get(self, srv, path, qs):
            return
        if handle_prediction_lab_get(self, srv, path, qs):
            return
        if handle_agent_harness_get(self, srv, path, qs):
            return
        if handle_research_os_get(self, srv, path, qs):
            return
        if handle_trading_terminal_get(self, srv, path, qs):
            return
        if handle_institutional_get(self, srv, path, qs):
            return

        self._send_json({"error": "未找到接口"}, 404)

    def do_POST(self) -> None:
        self._pending_auth_cookie = ""
        self._pending_admin_cookie = None
        srv: DashboardServer = self.server  # type: ignore[assignment]
        parsed_url = urlparse(self.path)
        qs = parse_qs(parsed_url.query)
        host_hdr = self.headers.get("Host", "")

        host_ok = is_valid_host(host_hdr, srv.server_port) or (srv.allow_non_loopback and bool(srv.dashboard_token) and _is_valid_non_loopback_host(host_hdr, srv.server_port))
        if not host_ok:
            self._send_json({"error": "Host 校验失败：仅允许本机 127.0.0.1 / localhost 访问"}, 403)
            return

        path = parsed_url.path
        if path == "/api/system/github-webhook":
            raw_bytes, error, status = self._read_body_bytes()
            if not raw_bytes:
                self._send_json({"ok": False, "error": error or "Webhook 请求体为空"}, status if error else 400)
                return
            names = [name.lower() for name in self.headers]
            if names.count("x-github-event") > 1 or names.count("x-hub-signature-256") > 1:
                self._send_json({"ok": False, "error": "Webhook 事件或签名重复"}, 400)
                return
            try:
                from quant_system.github_updater import handle_github_webhook_event

                st_code, wh_res = handle_github_webhook_event(
                    raw_body=raw_bytes,
                    event_type=self.headers.get("X-GitHub-Event", ""),
                    signature_header=self.headers.get("X-Hub-Signature-256", ""),
                    config_path=srv.runtime_config_path,
                    secrets_path=srv.secrets_path,
                )
                self._send_json(wh_res, st_code)
            except Exception:  # noqa: BLE001
                self._send_json({"ok": False, "error": "Webhook 处理失败"}, 500)
            return

        if not self._verify_dashboard_token(srv, qs):
            self._send_json(
                {
                    "ok": False,
                    "code": "UNAUTHORIZED",
                    "error": "未授权访问：请提供有效的 Dashboard 访问令牌 (Bearer / X-PrismQuant-Auth)",
                },
                401,
            )
            return

        if path not in ALLOWED_POST_PATHS:
            self._send_json({"error": "未找到接口"}, 404)
            return

        origin = self.headers.get("Origin", "")
        origin_ok = is_valid_origin(origin, srv.server_port) or (
            srv.allow_non_loopback and bool(srv.dashboard_token) and _is_valid_non_loopback_origin(origin, host_hdr, srv.server_port)
        )
        if not origin_ok:
            self._send_json({"error": "Origin 校验失败：仅允许本机看板同端口请求"}, 403)
            return

        token = self.headers.get("X-PrismQuant-Token") or self.headers.get("X-AIQ-Token") or ""
        allow_pre_auth_token = path in {"/api/auth/login", "/api/auth/reset-totp", "/api/auth/factory-reset"} or (path == "/api/auth/setup" and not srv.auth_manager.is_enabled())
        token_ok = bool(token) and (secrets.compare_digest(token, srv.csrf_token) or (allow_pre_auth_token and secrets.compare_digest(token, srv.pre_auth_token)))
        if not token_ok:
            self._send_json({"ok": False, "code": "CSRF_INVALID", "error": "安全令牌缺失或无效"}, 403)
            return

        body, body_err = self._read_json_body()
        if body_err is not None or body is None:
            self._send_json({"ok": False, "error": body_err or "请求体无效"}, 400)
            return

        admin_tok = extract_session_cookie(self.headers.get("Cookie"))
        if path == "/api/auth/login":
            st_code, payload, new_tok = srv.auth_manager.login(
                username=str(body.get("username", "")),
                password=str(body.get("password", "")),
            )
            if st_code == 200:
                if new_tok:
                    self._pending_admin_cookie = build_session_cookie_header(new_tok)
                if isinstance(payload, dict):
                    payload["csrf_token"] = srv.csrf_token
            self._send_json(payload, st_code)
            return
        if path == "/api/auth/logout":
            payload = srv.auth_manager.logout(admin_tok)
            self._pending_admin_cookie = build_session_cookie_header("", clear=True)
            self._send_json(payload, 200)
            return
        if path == "/api/auth/reset-totp":
            st_code, payload, new_tok = srv.auth_manager.reset_password_with_totp(
                username=str(body.get("username", "")),
                totp_code=str(body.get("totp_code", "")),
                new_password=str(body.get("new_password", "")),
                verify_totp_fn=lambda code: srv.security_vault.verify_totp_for_admin_reset(code),
            )
            if st_code == 200 and new_tok:
                self._pending_admin_cookie = build_session_cookie_header(new_tok)
                if isinstance(payload, dict):
                    payload["csrf_token"] = srv.csrf_token
                try:
                    srv.security_audit.record("ADMIN_PASSWORD_RESET_TOTP", "WARN", {"username": payload.get("username", "")})
                except Exception:
                    pass
            self._send_json(payload, st_code)
            return
        if path == "/api/auth/factory-reset":
            # 认证守卫与短语校验全部通过后，再激活 KILL 并清零内存金库、清空敏感密钥与配置
            confirm_phrase = str(body.get("confirm_phrase", ""))
            totp_code = str(body.get("totp_code", "")).strip()
            recovery_key = str(body.get("recovery_key", "")).strip()

            def _pre_wipe_hook() -> None:
                try:
                    enable_kill_switch("管理员触发恢复出厂设置", path=srv.kill_switch_path)
                except Exception:
                    pass
                try:
                    srv.security_vault.seal_and_zeroize(reason="admin_factory_reset")
                except Exception:
                    pass

            def _verify_recovery_key(rk: str) -> bool:
                if not rk or not srv.security_vault.is_enrolled():
                    return False
                return bool(srv.security_vault.verify_wipe_credentials(recovery_key=rk))

            # 金库已注册：无论是否开启管理员登录，必须先通过金库 TOTP 或离线恢复密钥校验，否则硬拒（Fail-Closed）
            vault_enrolled = srv.vault_path is not None and srv.vault_path.is_file()
            if vault_enrolled:
                vault_verified = False
                if totp_code:
                    try:
                        vault_verified = bool(srv.security_vault.verify_totp_for_admin_reset(totp_code))
                    except Exception:
                        vault_verified = False
                if not vault_verified and recovery_key:
                    vault_verified = _verify_recovery_key(recovery_key)
                if not vault_verified:
                    try:
                        srv.security_audit.record(
                            "ADMIN_FACTORY_RESET_DENIED",
                            "WARNING",
                            {"code": "FACTORY_RESET_VAULT_AUTH_REQUIRED", "status": 403},
                        )
                    except Exception:
                        pass
                    self._send_json(
                        {
                            "ok": False,
                            "code": "FACTORY_RESET_VAULT_AUTH_REQUIRED",
                            "error": "安全金库已注册，恢复出厂设置必须提供有效的金库 TOTP 动态码或离线恢复密钥",
                        },
                        403,
                    )
                    return

            wipe_list = [
                srv.secrets_path,
                srv.vault_path,
                srv.runtime_config_path,
                srv.security_audit_path.parent / "schwab_tokens.json",
                srv.security_audit_path.parent / "secrets.json",
            ]
            st_code, payload = srv.auth_manager.factory_reset(
                confirm_phrase=confirm_phrase,
                wipe_paths=[p for p in wipe_list if p is not None],
                session_token=admin_tok,
                totp_code=totp_code,
                recovery_key=recovery_key,
                # 金库因子已在上方校验并消费（TOTP 防重放），此处不再二次校验
                verify_totp_fn=(lambda _code: True) if vault_enrolled else None,
                verify_recovery_fn=(lambda _rk: True) if vault_enrolled else None,
                require_auth=srv.auth_manager.is_enabled(),
                pre_wipe_hook=_pre_wipe_hook,
            )
            if st_code == 200:
                self._pending_admin_cookie = build_session_cookie_header("", clear=True)
                try:
                    srv.security_audit.record("ADMIN_FACTORY_RESET", "CRITICAL", {"wiped": payload.get("wiped_files", [])})
                except Exception:
                    pass
            elif st_code in {403, 429}:
                try:
                    srv.security_audit.record(
                        "ADMIN_FACTORY_RESET_DENIED",
                        "WARNING",
                        {"code": payload.get("code", ""), "status": st_code},
                    )
                except Exception:
                    pass
            self._send_json(payload, st_code)
            return
        if path == "/api/auth/setup":
            st_code, payload, new_tok = srv.auth_manager.setup_account(
                enabled=bool(body.get("enabled", False)),
                username=body.get("username"),
                display_name=body.get("display_name"),
                password=body.get("password"),
                current_password=body.get("current_password"),
                session_token=admin_tok,
            )
            if st_code == 200:
                if new_tok:
                    self._pending_admin_cookie = build_session_cookie_header(new_tok)
                elif not payload.get("enabled"):
                    self._pending_admin_cookie = build_session_cookie_header("", clear=True)
            self._send_json(payload, st_code)
            return
        original_auth = srv.auth_manager
        login_required = original_auth.is_enabled()
        if login_required and not original_auth.is_authenticated(admin_tok):
            self._send_json(
                {
                    "ok": False,
                    "code": "ADMIN_AUTH_REQUIRED",
                    "error": "本地管理员登录保护已启用，请先登录管理员账户",
                },
                401,
            )
            return
        if path == "/api/onboarding/complete":
            payload = srv.auth_manager.update_onboarding(
                completed=bool(body.get("completed", True)),
                launch_mode=str(body.get("launch_mode") or "").strip().lower() or None,
            )
            self._send_json(payload, 200)
            return

        if handle_security_post(self, srv, path, body):
            return
        if handle_trading_post(self, srv, path, body):
            return
        if handle_prediction_lab_post(self, srv, path, body):
            return
        if handle_agent_harness_post(self, srv, path, body):
            return
        if handle_research_os_post(self, srv, path, body):
            return

        def original_session() -> bool:
            # 只核验入口处的登录会话，重新登录不能延续旧请求的确认。
            return bool(login_required and admin_tok and original_auth.is_authenticated(admin_tok)
                        and original_auth.is_enabled() and srv.auth_manager is original_auth)

        def session_current() -> bool:
            return srv.auth_manager is original_auth and original_auth.session_current(admin_tok)

        if handle_trading_terminal_post(self, srv, path, body, session_check=original_session, session_current=session_current):
            return
        if handle_institutional_post(self, srv, path, body):
            return

        self._send_json({"error": "未找到接口"}, 404)


def create_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    allow_non_loopback: bool = False,
    dashboard_token: str | None = None,
    **kwargs,
) -> DashboardServer:
    if not allow_non_loopback and host not in {"127.0.0.1", "localhost"}:
        raise ValueError("安全限制：看板只允许绑定本机回环地址 127.0.0.1")
    return DashboardServer(
        (host, port),
        allow_non_loopback=allow_non_loopback,
        dashboard_token=dashboard_token,
        **kwargs,
    )


def serve(
    port: int = DEFAULT_PORT,
    *,
    host: str = DEFAULT_HOST,
    allow_non_loopback: bool = False,
    dashboard_token: str | None = None,
    open_browser: bool = False,
) -> int:
    if os.name == "nt":
        from quant_system.net.dashboard_egress import install_dashboard_egress

        install_dashboard_egress(host, port)
    try:
        server = create_server(
            host,
            port,
            allow_non_loopback=allow_non_loopback,
            dashboard_token=dashboard_token,
            enable_background_feeds=True,
        )
    except OSError as err:
        print(
            f"启动失败：端口 {port} 已被另一个 PrismQuant 看板进程占用（{err}）。请先关闭旧的看板终端窗口后再重新启动。",
            flush=True,
        )
        return 1
    display_host = DEFAULT_HOST if host == "0.0.0.0" else host
    url = f"http://{display_host}:{server.server_port}/"
    print(f"PrismQuant v0.42.0 看板与操作台已启动：{url} (bind={host})", flush=True)
    try:
        from quant_system.broker import schwab_oauth

        schwab_oauth.warmup_client_async()
    except Exception:  # noqa: BLE001
        pass
    pred_runner = None
    try:
        from quant_system.prediction.auto_runner import get_prediction_auto_runner

        rt_cfg_boot = load_runtime_config(server.runtime_config_path)
        pred_runner = get_prediction_auto_runner(
            runtime_config_path=server.runtime_config_path,
            kill_switch_path=server.kill_switch_path,
            secrets_path=server.secrets_path,
        )
        if rt_cfg_boot.prediction_auto_enabled:
            pred_runner.sync_with_config(rt_cfg_boot)
    except Exception:  # noqa: BLE001
        pred_runner = None
    autopilot = None
    try:
        if server.enable_background_feeds:
            from quant_system.dashboard.autopilot_orchestrator import get_autopilot_orchestrator

            autopilot = get_autopilot_orchestrator(
                runtime_config_path=server.runtime_config_path,
                secrets_path=server.secrets_path,
                kill_switch_path=server.kill_switch_path,
                # 只传显式指定的路径。定时任务会按实际券商单独选址。
                risk_radar_path=server.risk_radar_path,
                options_snapshots_dir=server.options_snapshots_dir,
                paper_ledger_path=server.paper_ledger_path,
                h19_watchlist_path=server.h19_watchlist_path,
            )
            autopilot.start()
            from quant_system.github_updater import ensure_github_update_watcher

            ensure_github_update_watcher(
                config_path=server.runtime_config_path,
                secrets_path=server.secrets_path,
            )
    except Exception:  # noqa: BLE001
        autopilot = None
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("看板已停止。", flush=True)
    finally:
        if autopilot is not None:
            try:
                autopilot.stop()
            except Exception:  # noqa: BLE001
                pass
        if pred_runner is not None:
            try:
                pred_runner._stop_evt.set()
                pred_runner._wake_evt.set()
            except Exception:  # noqa: BLE001
                pass
        server.server_close()
    return 0


__all__ = [
    "ALLOWED_POST_PATHS",
    "CRYPTO_OMNI_SCAN_PATH",
    "CSP_POLICY",
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "DashboardServer",
    "EVOLUTION_REPORT_PATH",
    "FUTURES_PAPER_LEDGER_PATH",
    "H19_WATCHLIST_PATH",
    "HTML_PATH",
    "KILL_SWITCH_PATH",
    "LEVERAGE_AUDIT_PATH",
    "LIVE_LEDGER_PATH",
    "LOGO_PATH",
    "LOGS_DIR",
    "OPTIONS_SNAPSHOTS_DIR",
    "PAPER_LEDGER_PATH",
    "PAPER_VALIDATION_PATH",
    "PREDICTION_PAPER_LEDGER_PATH",
    "PREDICTION_SCAN_PATH",
    "RISK_RADAR_PATH",
    "RUNTIME",
    "STATUS_PATH",
    "_CACHE_LOCK",
    "_JSON_FILE_CACHE",
    "_OPTIONS_SUMMARY_CACHE",
    "_SPY_SPOTS_CACHE",
    "_build_curves_payload",
    "_extract_unsealed_venue_creds",
    "_genome_to_experimental_v45",
    "_latest_options_summary",
    "_offline_pytest_scope_payload",
    "_parse_security_qa_input",
    "_read_json",
    "_read_json_cached",
    "_resolve_experimental_v45",
    "_resolve_unseal_factors",
    "_safe_float",
    "_sanitize_json_value",
    "_spy_spots_from_options",
    "_system_info",
    "build_status_payload",
    "create_server",
    "is_valid_host",
    "is_valid_origin",
    "serve",
]
