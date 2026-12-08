"""PrismQuant V0.9.0 Preview 本机看板与安全操作台 HTTP 服务（默认仅监听 127.0.0.1）。"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import webbrowser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from quant_system.dashboard.kernel_handlers import (
    _parse_tradfi_formulas,
    build_kernels_overview_payload,
    evaluate_crypto_arb_scan,
    evaluate_crypto_kernel_telemetry,
    evaluate_tradfi_kernel_payload,
    evolve_tradfi_kernel_payload,
    generate_synthetic_tradfi_bars,
)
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
from quant_system.dashboard.routes_dual_engine import (
    DUAL_ENGINE_POST_PATHS,
    handle_dual_engine_get,
    handle_dual_engine_post,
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
from quant_system.runtime_config import load_runtime_config
from quant_system.secrets_store import default_vault_path, get_vault_for_path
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
    "/static/app_panels.js": (DASHBOARD_DIR / "app_panels.js", "js"),
    "/static/locales/ja.json": (DASHBOARD_DIR / "locales" / "ja.json", "json"),
    "/static/locales/ko.json": (DASHBOARD_DIR / "locales" / "ko.json", "json"),
    "/static/locales/de.json": (DASHBOARD_DIR / "locales" / "de.json", "json"),
    "/static/locales/fr.json": (DASHBOARD_DIR / "locales" / "fr.json", "json"),
    "/static/locales/es.json": (DASHBOARD_DIR / "locales" / "es.json", "json"),
}

CSP_POLICY = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; font-src 'self' data:; "
    "connect-src 'self' wss://*.binance.com wss://data-stream.binance.vision wss://*.binance.vision wss://*.bybit.com wss://*.okx.com; "
    "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)

ALLOWED_POST_PATHS: frozenset[str] = (
    SECURITY_POST_PATHS
    | TRADING_POST_PATHS
    | PREDICTION_LAB_POST_PATHS
    | DUAL_ENGINE_POST_PATHS
    | AGENT_HARNESS_POST_PATHS
    | RESEARCH_OS_POST_PATHS
    | TRADING_TERMINAL_POST_PATHS
)


def is_valid_origin(origin_header: str, expected_port: int) -> bool:
    if not origin_header:
        return False
    parsed = urlparse(origin_header.strip())
    return (
        parsed.scheme == "http"
        and parsed.hostname in {"127.0.0.1", "localhost"}
        and parsed.port == expected_port
    )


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
    """带独立 CSRF Token、Host/CSP 防护、可选访问令牌与路径隔离的看板服务器。"""

    allow_reuse_address = os.name != "nt"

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
        self.allow_test_permissions_payload: bool = bool(allow_test_permissions_payload)
        self.allow_non_loopback: bool = bool(allow_non_loopback)
        raw_dash_token = (
            dashboard_token
            if dashboard_token is not None
            else os.environ.get("PRISMQUANT_DASHBOARD_TOKEN", "")
        )
        self.dashboard_token: str = str(raw_dash_token or "").strip()
        self.enable_background_feeds: bool = (
            (server_address[1] != 0)
            if enable_background_feeds is None
            else bool(enable_background_feeds)
        )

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
            _sandbox_probe = self.runtime_config_path or self.status_path or (
                Path(kill_switch_path) if kill_switch_path is not None else None
            )
            if _sandbox_probe is not None:
                try:
                    _sandbox_probe.resolve().relative_to(RUNTIME.resolve())
                except ValueError:
                    _effective_secrets = _sandbox_probe.parent / "app-secrets.dpapi"
        self.secrets_path = _effective_secrets
        self.vault_path = Path(vault_path) if vault_path is not None else default_vault_path(self.secrets_path)
        eff_logs_base = self.logs_dir if self.logs_dir is not None else LOGS_DIR
        self.security_audit_path = (
            Path(security_audit_path)
            if security_audit_path is not None
            else (eff_logs_base.parent / "security_audit_chain.jsonl")
        )
        self.security_audit = TamperEvidentAuditChain(self.security_audit_path)
        self.host_sentinel = HostSecuritySentinel(
            pin_store_path=self.security_audit_path.parent / "tls_cert_pins.json"
        )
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


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 15

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def _send_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", CSP_POLICY)
        cookie_val = getattr(self, "_pending_auth_cookie", "")
        if cookie_val:
            self.send_header(
                "Set-Cookie",
                f"pq_dash_session={cookie_val}; Path=/; HttpOnly; SameSite=Strict",
            )

    def _send_json(self, payload: dict, status: int = 200) -> None:
        safe_payload = _sanitize_json_value(payload)
        body = json.dumps(safe_payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        finally:
            self.close_connection = True

    def _send_html(self, html: str) -> None:
        body = html.encode("utf-8")
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        finally:
            self.close_connection = True

    def _send_svg(self, svg_bytes: bytes) -> None:
        try:
            self.send_response(200)
            self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
            self.send_header("Content-Length", str(len(svg_bytes)))
            self.send_header("Cache-Control", "public, max-age=3600")
            self._send_security_headers()
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(svg_bytes)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        finally:
            self.close_connection = True

    def _send_css(self, css_bytes: bytes) -> None:
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/css; charset=utf-8")
            self.send_header("Content-Length", str(len(css_bytes)))
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(css_bytes)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        finally:
            self.close_connection = True

    def _send_js(self, js_bytes: bytes) -> None:
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(js_bytes)))
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(js_bytes)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        finally:
            self.close_connection = True

    def _send_raw_json(self, json_bytes: bytes) -> None:
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(json_bytes)))
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(json_bytes)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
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
                    if secrets.compare_digest(morsel.value, cookie_sig) or secrets.compare_digest(
                        morsel.value, expected
                    ):
                        return True
            except Exception:  # noqa: BLE001
                pass
        return False

    def _read_json_body(self, max_bytes: int = 1_048_576) -> tuple[dict | None, str | None]:
        """受限读取并解析 POST JSON 请求体，同时拒绝未声明长度的分块流。"""
        if self.headers.get("Transfer-Encoding"):
            return None, "不支持 Transfer-Encoding 分块请求，请提供明确 Content-Length"
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            return {}, None
        try:
            length = int(raw_len)
        except ValueError:
            return None, "无效的 Content-Length"
        if length < 0:
            return None, "无效的 Content-Length"
        if length == 0:
            return {}, None
        if length > max_bytes:
            return None, f"请求体超过上限 ({max_bytes} bytes)"
        raw = self.rfile.read(length)
        text = raw.decode("utf-8", errors="replace").strip()
        if not text:
            return {}, None
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return None, "请求体不是合法的 JSON 对象"
        if not isinstance(parsed, dict):
            return None, "请求体必须是 JSON 对象"
        return parsed, None

    def do_GET(self) -> None:
        srv: DashboardServer = self.server  # type: ignore[assignment]
        parsed_url = urlparse(self.path)
        qs = parse_qs(parsed_url.query)
        host_hdr = self.headers.get("Host", "")

        host_ok = is_valid_host(host_hdr, srv.server_port) or (
            srv.allow_non_loopback
            and bool(srv.dashboard_token)
            and _is_valid_non_loopback_host(host_hdr, srv.server_port)
        )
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

        sec_site = str(self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_site == "cross-site" and self.path.startswith("/api/"):
            self._send_json({"error": "禁止跨站页面读取本机看板 API"}, 403)
            return

        path = parsed_url.path
        if path in {"/", "/index.html"}:
            html = (
                HTML_PATH.read_text(encoding="utf-8")
                .replace("__CSRF_TOKEN__", srv.csrf_token)
                .replace("__AIQ_CSRF_TOKEN__", srv.csrf_token)
            )
            self._send_html(html)
            return
        static_entry = STATIC_ASSET_MAP.get(path)
        if static_entry is not None:
            asset_path, asset_kind = static_entry
            if asset_path.is_file():
                raw_bytes = asset_path.read_bytes()
                if asset_kind == "css":
                    self._send_css(raw_bytes)
                elif asset_kind == "json":
                    self._send_raw_json(raw_bytes)
                else:
                    self._send_js(raw_bytes)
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
        if handle_dual_engine_get(self, srv, path, qs):
            return
        if handle_agent_harness_get(self, srv, path, qs):
            return
        if handle_research_os_get(self, srv, path, qs):
            return
        if handle_trading_terminal_get(self, srv, path, qs):
            return

        self._send_json({"error": "未找到接口"}, 404)

    def do_POST(self) -> None:
        srv: DashboardServer = self.server  # type: ignore[assignment]
        parsed_url = urlparse(self.path)
        qs = parse_qs(parsed_url.query)
        host_hdr = self.headers.get("Host", "")

        host_ok = is_valid_host(host_hdr, srv.server_port) or (
            srv.allow_non_loopback
            and bool(srv.dashboard_token)
            and _is_valid_non_loopback_host(host_hdr, srv.server_port)
        )
        if not host_ok:
            self._send_json({"error": "Host 校验失败：仅允许本机 127.0.0.1 / localhost 访问"}, 403)
            return

        path = parsed_url.path
        if path == "/api/system/github-webhook":
            try:
                raw_len = int(self.headers.get("Content-Length", "0") or "0")
            except ValueError:
                self._send_json({"ok": False, "error": "无效的 Content-Length"}, 400)
                return
            if raw_len < 0 or raw_len > 1_048_576:
                self._send_json({"ok": False, "error": "Webhook 负载体积超限（上限 1MB）"}, 413)
                return
            raw_bytes = self.rfile.read(raw_len) if raw_len > 0 else b"{}"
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
            except Exception as err:  # noqa: BLE001
                from quant_system.engine.journal import sanitize_text

                self._send_json({"ok": False, "error": sanitize_text(f"Webhook 处理失败：{type(err).__name__}: {err}")}, 500)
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
            srv.allow_non_loopback
            and bool(srv.dashboard_token)
            and _is_valid_non_loopback_origin(origin, host_hdr, srv.server_port)
        )
        if not origin_ok:
            self._send_json({"error": "Origin 校验失败：仅允许本机看板同端口请求"}, 403)
            return

        token = self.headers.get("X-PrismQuant-Token") or self.headers.get("X-AIQ-Token") or ""
        if not token or not secrets.compare_digest(token, srv.csrf_token):
            self._send_json({"ok": False, "code": "CSRF_INVALID", "error": "安全令牌缺失或无效"}, 403)
            return

        body, body_err = self._read_json_body()
        if body_err is not None or body is None:
            self._send_json({"ok": False, "error": body_err or "请求体无效"}, 400)
            return

        if handle_security_post(self, srv, path, body):
            return
        if handle_trading_post(self, srv, path, body):
            return
        if handle_prediction_lab_post(self, srv, path, body):
            return
        if handle_dual_engine_post(self, srv, path, body):
            return
        if handle_agent_harness_post(self, srv, path, body):
            return
        if handle_research_os_post(self, srv, path, body):
            return
        if handle_trading_terminal_post(self, srv, path, body):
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
            f"启动失败：端口 {port} 已被另一个 PrismQuant 看板进程占用（{err}）。"
            "请先关闭旧的看板终端窗口后再重新启动。",
            flush=True,
        )
        return 1
    display_host = DEFAULT_HOST if host == "0.0.0.0" else host
    url = f"http://{display_host}:{server.server_port}/"
    print(f"PrismQuant v0.12.0 看板与操作台已启动：{url} (bind={host})", flush=True)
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
                risk_radar_path=server.resolved_risk_radar_path(),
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
    "ALLOWED_POST_PATHS", "CRYPTO_OMNI_SCAN_PATH", "CSP_POLICY", "DEFAULT_HOST", "DEFAULT_PORT",
    "DashboardServer", "EVOLUTION_REPORT_PATH", "FUTURES_PAPER_LEDGER_PATH", "H19_WATCHLIST_PATH",
    "HTML_PATH", "KILL_SWITCH_PATH", "LEVERAGE_AUDIT_PATH", "LIVE_LEDGER_PATH", "LOGO_PATH",
    "LOGS_DIR", "OPTIONS_SNAPSHOTS_DIR", "PAPER_LEDGER_PATH", "PAPER_VALIDATION_PATH",
    "PREDICTION_PAPER_LEDGER_PATH", "PREDICTION_SCAN_PATH", "RISK_RADAR_PATH", "RUNTIME", "STATUS_PATH",
    "_CACHE_LOCK", "_JSON_FILE_CACHE", "_OPTIONS_SUMMARY_CACHE", "_SPY_SPOTS_CACHE",
    "_build_curves_payload", "_extract_unsealed_venue_creds", "_genome_to_experimental_v45",
    "_latest_options_summary", "_offline_pytest_scope_payload", "_parse_security_qa_input",
    "_parse_tradfi_formulas", "_read_json", "_read_json_cached", "_resolve_experimental_v45",
    "_resolve_unseal_factors", "_safe_float", "_sanitize_json_value", "_spy_spots_from_options",
    "_system_info", "build_kernels_overview_payload", "build_status_payload", "create_server",
    "evaluate_crypto_arb_scan", "evaluate_crypto_kernel_telemetry", "evaluate_tradfi_kernel_payload",
    "evolve_tradfi_kernel_payload", "generate_synthetic_tradfi_bars", "is_valid_host",
    "is_valid_origin", "serve",
]
