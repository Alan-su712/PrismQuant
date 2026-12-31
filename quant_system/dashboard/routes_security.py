"""零信任安全金库、MFA 解封/封存、紧急停止 (KILL/RESUME) 与实盘双保险门禁路由。"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.engine.journal import sanitize_text
from quant_system.engine.runner import disable_kill_switch, enable_kill_switch, is_kill_switch_active
from quant_system.paths import RUNTIME
from quant_system.runtime_config import DEFAULT_RUNTIME_CONFIG_PATH, RuntimeConfigConflict, load_runtime_config, update_runtime_config_atomic
from quant_system.secrets_store import (
    default_secrets_path,
    extract_live_secrets_for_vault,
    get_secret,
    purge_live_secrets_from_legacy_store,
)
from quant_system.security import (
    VaultError,
    VaultSealedError,
    VaultSecurityError,
    audit_exchange_api_permissions,
    build_otpauth_uri,
    generate_recovery_key,
    generate_totp_secret,
    render_qr_svg,
)

SECURITY_GET_PATHS: frozenset[str] = frozenset({
    "/api/security/status",
    "/api/docs/manuals",
})

SECURITY_POST_PATHS: frozenset[str] = frozenset({
    "/api/security/enroll-init",
    "/api/security/enroll-confirm",
    "/api/security/unseal",
    "/api/security/session-policy",
    "/api/security/seal",
    "/api/security/audit-verify",
    "/api/security/factory-wipe",
    "/api/kill",
    "/api/resume",
    "/api/execution-mode",
    "/api/prediction/live-mode",
    "/api/schwab/oauth/start",
    "/api/schwab/oauth/complete",
})

ALLOWED_TLS_AUDIT_HOSTS: frozenset[str] = frozenset({
    "api.schwabapi.com",
    "api.binance.com",
    "api1.binance.com",
    "api2.binance.com",
    "api3.binance.com",
    "api4.binance.com",
    "fapi.binance.com",
    "api.binance.us",
    "api.bybit.com",
    "api.bytick.com",
    "www.okx.com",
    "aws.okx.com",
    "okx.com",
    "api.bitget.com",
    "api.gateio.ws",
    "api-futures.kucoin.com",
    "api.hyperliquid.xyz",
    "clob.polymarket.com",
})


def _check_paper_freeze_guard(runtime_config_path: Path | None, *, now_utc: datetime | None = None) -> tuple[bool, dict[str, Any]]:
    """读取对应运行目录下的 paper_freeze_baseline.json；若冻结期未满则返回 (True, status_dict) 阻断切 live。"""
    rt_dir = Path(runtime_config_path).resolve().parent if runtime_config_path is not None else RUNTIME
    baseline_path = rt_dir / "paper_freeze_baseline.json"
    if not baseline_path.is_file():
        return False, {"frozen": False, "remaining_days": 0}
    try:
        doc = json.loads(baseline_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        # 冻结基线文件存在但损坏：按 Fail-Closed 阻断切 live
        return True, {
            "frozen": True,
            "remaining_days": 90,
            "error": f"paper_freeze_baseline.json 读取失败: {type(err).__name__}",
        }
    if not isinstance(doc, dict):
        return True, {"frozen": True, "remaining_days": 90, "error": "paper_freeze_baseline.json 格式无效"}
    if doc.get("frozen") is False:
        return False, {"frozen": False, "remaining_days": 0}

    now = now_utc if now_utc is not None else datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)

    def _parse_iso(raw: Any) -> datetime | None:
        txt = str(raw or "").strip()
        if not txt:
            return None
        if txt.endswith("Z"):
            txt = txt[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(txt)
        except ValueError:
            return None
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)

    target_dt = _parse_iso(doc.get("gate_90d_target_utc") or doc.get("gate_target_utc"))
    frozen_dt = _parse_iso(doc.get("frozen_utc"))
    if target_dt is None and frozen_dt is not None:
        from datetime import timedelta

        target_dt = frozen_dt + timedelta(days=90)
    if target_dt is None:
        return True, {
            "frozen": True,
            "remaining_days": 90,
            "error": "paper_freeze_baseline.json 缺少有效解冻时间戳",
        }
    remaining_sec = (target_dt - now).total_seconds()
    if remaining_sec > 0.0:
        remaining_days = max(1, int(math.ceil(remaining_sec / 86400.0)))
        return True, {
            "frozen": True,
            "release_version": str(doc.get("release_version") or ""),
            "frozen_utc": str(doc.get("frozen_utc") or ""),
            "gate_90d_target_utc": target_dt.isoformat(),
            "remaining_days": remaining_days,
        }
    return False, {
        "frozen": False,
        "release_version": str(doc.get("release_version") or ""),
        "gate_90d_target_utc": target_dt.isoformat(),
        "remaining_days": 0,
    }


def _parse_security_qa_input(raw_qa: Any) -> list[tuple[str, str]]:
    """兼容 [{question, answer}] 与 [[question, answer]] 两种安全问答输入格式。"""
    if not isinstance(raw_qa, list):
        return []
    pairs: list[tuple[str, str]] = []
    for item in raw_qa:
        if isinstance(item, dict):
            pairs.append((str(item.get("question") or ""), str(item.get("answer") or "")))
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            pairs.append((str(item[0] or ""), str(item[1] or "")))
    return pairs


def _resolve_unseal_factors(body: dict[str, Any]) -> tuple[str, str, str, list[str] | None, str]:
    """解析请求体中的 TOTP 动态码与三选一主解封因子。"""
    totp_code = str(body.get("totp_code") or "").strip()
    auth_method = str(body.get("auth_method") or "").strip().lower()
    master_password = str(body.get("master_password") or "")
    raw_answers = body.get("security_answers")
    security_answers = [str(x or "") for x in raw_answers] if isinstance(raw_answers, list) else None
    recovery_key = str(body.get("recovery_key") or "")
    if not auth_method:
        if recovery_key.strip():
            auth_method = "recovery_key"
        elif master_password:
            auth_method = "password"
        elif security_answers:
            auth_method = "questions"
    return totp_code, auth_method, master_password, security_answers, recovery_key


def _extract_unsealed_venue_creds(venue: str, *, secrets_path: Path | None) -> tuple[bool, dict[str, str]]:
    """在金库已解封状态下提取当前渠道实盘 API 凭据并检验完整性。"""
    v = str(venue or "").strip().lower()
    if v == "binance":
        ak = get_secret("binance_api_key", env_var="BINANCE_API_KEY", path=secrets_path)
        sec = get_secret("binance_api_secret", env_var="BINANCE_API_SECRET", path=secrets_path)
        return bool(ak and sec), {"api_key": ak, "api_secret": sec}
    if v == "bybit":
        ak = get_secret("bybit_api_key", env_var="BYBIT_API_KEY", path=secrets_path)
        sec = get_secret("bybit_api_secret", env_var="BYBIT_API_SECRET", path=secrets_path)
        if not (ak and sec):
            try:
                from quant_system.venues.bybit_client import load_bybit_oauth_credentials

                oauth = load_bybit_oauth_credentials()
                ak = str(oauth.get("api_key") or "").strip()
                sec = str(oauth.get("api_secret") or "").strip()
            except Exception:  # noqa: BLE001
                pass
        return bool(ak and sec), {"api_key": ak, "api_secret": sec}
    if v == "okx":
        ak = get_secret("okx_api_key", env_var="OKX_API_KEY", path=secrets_path)
        sec = get_secret("okx_api_secret", env_var="OKX_API_SECRET", path=secrets_path)
        pp = get_secret("okx_api_passphrase", env_var="OKX_API_PASSPHRASE", path=secrets_path)
        return bool(ak and sec and pp), {"api_key": ak, "api_secret": sec, "passphrase": pp}
    if v == "schwab":
        try:
            from quant_system.broker import schwab_oauth

            ready = bool(schwab_oauth.ready())
        except Exception:  # noqa: BLE001
            ready = False
        return ready, {}
    if v == "ibkr":
        acc = str(get_secret("ibkr_account_id", env_var="IBKR_ACCOUNT_ID", path=secrets_path) or "").strip()
        return bool(acc), {"account_id": acc}
    return False, {}


def _offline_pytest_scope_payload(venue: str) -> dict[str, Any] | None:
    """仅在显式开启 allow_test_permissions_payload=True 的沙箱测试实例中提供离线权限桩。"""
    if venue == "binance":
        return {
            "enableWithdrawals": False,
            "enableInternalTransfer": False,
            "permitsUniversalTransfer": False,
            "enableSpotAndMarginTrading": True,
            "enableReading": True,
        }
    if venue == "bybit":
        return {"retCode": 0, "result": {"permissions": {"Spot": ["SpotTrade"], "Wallet": []}}}
    if venue == "okx":
        return {"code": "0", "data": [{"perm": "read_only,trade"}]}
    return None


_LIVE_SETTINGS = (
    "venue", "execution_mode", "strategy_mode", "crypto_strategy_mode", "live_auto_trade_enabled",
    "live_unlock_all_strategies", "live_tradfi_capital_cap_usd", "futures_live_capital_cap_usd", "updated_at",
)


def _config_revision(path):
    # 即使另一窗口再次选择模拟、内容不变，也要取消尚未完成的实盘授权。
    try:
        st = Path(path or DEFAULT_RUNTIME_CONFIG_PATH).stat()
    except FileNotFoundError:
        return None
    return st.st_ino, st.st_mtime_ns, st.st_size


def _downgrade_to_paper_atomic(runtime_config_path: Path | None) -> tuple[bool, str]:
    """在文件锁保护下原子将运行模式降级回 paper 并关闭实盘自动交易。"""
    reverted = [False]

    def _mut(cfg) -> None:
        if cfg.execution_mode != "paper" or cfg.live_auto_trade_enabled or getattr(cfg, "prediction_live_enabled", False):
            cfg.execution_mode = "paper"
            cfg.live_auto_trade_enabled = False
            cfg.prediction_live_enabled = False
            reverted[0] = True

    updated = update_runtime_config_atomic(_mut, runtime_config_path)
    return reverted[0], updated.execution_mode


def _handle_brute_force_lockout(
    handler: Any,
    srv: Any,
    err: VaultError,
    *,
    source: str,
    auth_method: str,
) -> None:
    """统一处理 >=6 次认证失败触发的非破坏性 3600s 防爆破严格锁定（完好保留 .pqv 金库密文）。"""
    try:
        _downgrade_to_paper_atomic(srv.runtime_config_path)
    except Exception:  # noqa: BLE001
        pass
    enable_kill_switch(
        reason="安全金库连续认证失败触发 3600 秒防爆破严格锁定",
        path=srv.kill_switch_path,
    )
    if getattr(srv.security_vault, "_audit_chain", None) is None:
        try:
            srv.security_audit.record(
                "VAULT_BRUTE_FORCE_LOCKED",
                "CRITICAL",
                {
                    "source": source,
                    "auth_method": auth_method,
                    "vault_preserved": True,
                    "reason": str(err),
                },
            )
        except Exception:  # noqa: BLE001
            pass
    v_status = srv.security_vault.status()
    handler._send_json(
        {
            "ok": False,
            "code": "VAULT_BRUTE_FORCE_LOCKED",
            "brute_force_locked": True,
            "vault_preserved": True,
            "attempts": max(
                int(v_status.get("failed_attempts", 0)),
                int(v_status.get("emergency_failed_attempts", 0)),
            ),
            "lockout_until": v_status.get("lockout_until", 0.0),
            "error": sanitize_text(str(err)),
            "detail": sanitize_text(str(err)),
            "vault": v_status,
        },
        403,
    )


def _is_brute_force_locked_error(err: BaseException) -> bool:
    code = str(getattr(err, "code", "") or "")
    return code in {"VAULT_BRUTE_FORCE_LOCKED", "VAULT_LOCKED"} or "VAULT_BRUTE_FORCE_LOCKED" in str(err)


def _load_project_manuals() -> dict[str, Any]:
    """读取项目根目录中英文使用手册、新手教程、实盘交易手册及双语 CLI 速查表。"""
    repo_root = Path(__file__).resolve().parents[2]
    user_path = repo_root / "docs" / "USER_MANUAL.md"
    live_path = repo_root / "docs" / "LIVE_TRADING_MANUAL.md"
    live_en_path = repo_root / "docs" / "LIVE_TRADING_MANUAL_EN.md"
    tut_path = repo_root / "docs" / "BEGINNER_TUTORIAL.md"
    tut_en_path = repo_root / "docs" / "BEGINNER_TUTORIAL_EN.md"
    quant_guide_path = repo_root / "docs" / "QUANT_BEGINNER_GUIDE.md"
    user_md = user_path.read_text(encoding="utf-8") if user_path.is_file() else ""
    live_md = live_path.read_text(encoding="utf-8") if live_path.is_file() else ""
    live_md_en = live_en_path.read_text(encoding="utf-8") if live_en_path.is_file() else live_md
    tut_md = tut_path.read_text(encoding="utf-8") if tut_path.is_file() else ""
    tut_md_en = tut_en_path.read_text(encoding="utf-8") if tut_en_path.is_file() else tut_md
    quant_guide_md = quant_guide_path.read_text(encoding="utf-8") if quant_guide_path.is_file() else ""
    root_str = str(repo_root)
    cli_exe = repo_root / ".venv" / "Scripts" / "prismquant.exe"
    cli_installed = cli_exe.is_file()

    def _w(subcmd: str) -> str:
        return f'Set-Location "{root_str}"; .\\.venv\\Scripts\\python.exe -m prismquant {subcmd}'

    cli_commands = [
        {
            "group": "核心启动 (Launch)",
            "group_en": "Core Launch",
            "items": [
                {"label": "一键启动看板 + 模拟盘", "label_en": "Launch Dashboard + Paper Engine", "cmd": "prismquant up", "win_cmd": _w("up"), "desc": "同时拉起 8770 看板、自动打开浏览器并运行模拟盘", "desc_en": "Starts the 8770 dashboard, opens browser, and runs the paper engine together"},
                {"label": "一键启动看板 + 加密合约模拟盘", "label_en": "Launch Dashboard + Crypto Perps Paper", "cmd": "prismquant up --crypto", "win_cmd": _w("up --crypto"), "desc": "同时拉起 8770 看板与 Alpha-X 7×24 永续合约模拟盘", "desc_en": "Starts the 8770 dashboard alongside the 7x24 Alpha-X perpetuals paper engine"},
                {"label": "仅启动本机网页看板", "label_en": "Launch Web Dashboard Only", "cmd": "prismquant dashboard --open", "win_cmd": _w("dashboard --open"), "desc": "监听 127.0.0.1:8770（含预测市场 1s 自治巡检）", "desc_en": "Listens on 127.0.0.1:8770 (includes 1s Prediction Market autopilot)"},
                {"label": "仅启动模拟盘引擎", "label_en": "Run Paper Engine Only", "cmd": "prismquant paper", "win_cmd": _w("paper"), "desc": "按当前所选渠道/策略运行模拟盘", "desc_en": "Runs the paper trading engine for the active venue and strategy"},
                {"label": "启动 7×24 加密合约模拟盘", "label_en": "Run 7x24 Crypto Perps Paper", "cmd": "prismquant crypto-paper --interval 30", "win_cmd": _w("crypto-paper --interval 30"), "desc": "Alpha-X 逐仓多空模拟引擎", "desc_en": "Alpha-X isolated-margin long/short perpetuals simulation engine"},
                {"label": "一键启动看板 + 全市场模拟盘", "label_en": "Launch Dashboard + All-Markets Paper", "cmd": "prismquant up --all-markets", "win_cmd": _w("up --all-markets"), "desc": "同时启动 8770 看板、美股与加密模拟盘（零 API 亦可直接体验）", "desc_en": "Starts the 8770 dashboard with both US Equities and Crypto paper engines (zero-API ready)"},
                {"label": "启动本地 AI Agent MCP 桥接", "label_en": "Start Local AI Agent STDIO MCP Bridge", "cmd": "prismquant mcp", "win_cmd": _w("mcp"), "desc": "为 Antigravity / Claude Code / Cursor / OpenClaw / Hermes / ZCode / WorkBuddy / Qoder / Kimi Code 等 13 端提供标准 JSON-RPC 2.0 MCP 服务", "desc_en": "Standard JSON-RPC 2.0 STDIO MCP bridge for all 13 local AI Agent clients"},
                {"label": "导出 11 端 Agent MCP 配置与 SKILL.md", "label_en": "Export 11-Client MCP Configs & SKILL.md", "cmd": "prismquant agent init --client all", "win_cmd": _w("agent init --client all"), "desc": "一键生成全部 11 款本地 AI 编程客户端 MCP 配置包与指令集", "desc_en": "Exports MCP config bundles and SKILL.md for all 11 local AI Agent clients"},
                {"label": "打开交互式 CLI 操作台", "label_en": "Open Interactive CLI Console", "cmd": "prismquant console", "win_cmd": _w("console"), "desc": "REPL + Live TUI 开发者终端（内置 commands / schwab auth / live-manual）", "desc_en": "REPL + Live TUI developer console (built-in commands / schwab auth / live-manual)"},
            ],
        },
        {
            "group": "嘉信授权与只读诊断 (Auth & Diagnostics)",
            "group_en": "Auth & Read-Only Diagnostics",
            "items": [
                {"label": "重新授权嘉信 OAuth2", "label_en": "Re-Authorize Schwab OAuth2", "cmd": "prismquant connect", "win_cmd": _w("connect"), "desc": "每 7 天浏览器重新授权嘉信令牌（亦可直接在网页看板操作）", "desc_en": "Renews Schwab 7-day OAuth2 token in browser (also available in Dashboard Settings)"},
                {"label": "只读检测嘉信令牌连通性", "label_en": "Verify Schwab Connectivity (Smoke)", "cmd": "prismquant smoke", "win_cmd": _w("smoke"), "desc": "只读查询一次 SPY 报价检验 OAuth 是否有效", "desc_en": "Read-only SPY quote probe to confirm Schwab OAuth token validity"},
                {"label": "全项只读系统体检 ($0)", "label_en": "Full Read-Only Health Check ($0)", "cmd": "prismquant health", "win_cmd": _w("health"), "desc": "检查券商、AI 网关、新闻源与交易时段", "desc_en": "Checks broker connectivity, AI gateway, news feeds, and market session"},
                {"label": "实盘持仓风控雷达 (只读)", "label_en": "Live Portfolio Risk Radar (Read-Only)", "cmd": "prismquant risk-radar", "win_cmd": _w("risk-radar"), "desc": "100% 只读扫描真实持仓风险、期权曲面与 8-K 公告", "desc_en": "100% read-only scan of live holdings concentration, option IV surface, and SEC 8-K filings"},
                {"label": "采集 OPRA 期权链快照", "label_en": "Collect OPRA Options Chain Snapshots", "cmd": "prismquant collect-options", "win_cmd": _w("collect-options"), "desc": "抓取实时期权链用于 GEX / RND 分析", "desc_en": "Captures live option chain snapshots for GEX and left-tail density analysis"},
                {"label": "生成 H19 学术因子选股清单", "label_en": "Generate H19 Factor Watchlist", "cmd": "prismquant h19-watchlist --top 20", "win_cmd": _w("h19-watchlist --top 20"), "desc": "只读月度四柱因子观察清单", "desc_en": "Read-only monthly 4-pillar fundamental + momentum forward watchlist"},
                {"label": "模型复盘与进化报告", "label_en": "Attribution & Evolution Report", "cmd": "prismquant evolve-report", "win_cmd": _w("evolve-report"), "desc": "模拟盘实测归因与进化诊断报告", "desc_en": "Paper trading closed-trade attribution and diagnostic evolution report"},
            ],
        },
        {
            "group": "安全急停、重置与实盘 (Safety & Live)",
            "group_en": "Safety, Reset & Live Execution",
            "items": [
                {"label": "重置美股模拟盘为 $10,000", "label_en": "Reset US Paper Ledger to $10,000", "cmd": "prismquant reset-paper", "win_cmd": _w("reset-paper"), "desc": "先自动备份旧账本再重置为 $10,000（需先停模拟盘）", "desc_en": "Archives existing ledger before resetting to $10,000 (stop paper engine first)"},
                {"label": "紧急停止并封存金库 (KILL)", "label_en": "Emergency Stop & Seal Vault (KILL)", "cmd": "prismquant kill", "win_cmd": _w("kill"), "desc": "毫秒级冻结开仓、切回模拟盘并清零内存解密密钥", "desc_en": "Halts entries in milliseconds, reverts to Paper Mode, and zeroes keys in RAM"},
                {"label": "MFA 强认证解除急停", "label_en": "Resume from KILL with MFA", "cmd": "prismquant resume", "win_cmd": _w("resume"), "desc": "输入 6 位动态码 + 恢复因子解除 KILL_SWITCH", "desc_en": "Clears KILL_SWITCH after 6-digit Authenticator code + recovery verification"},
                {"label": "启动受控实盘主循环", "label_en": "Start Guarded Live Loop", "cmd": "prismquant live", "win_cmd": _w("live"), "desc": "须先完整阅读《实盘交易手册》并通过金库 + 2FA 校验", "desc_en": "Requires Live Trading Manual acknowledgment plus PrismVault & 2FA verification"},
            ],
        },
    ]
    return {
        "user_manual_path": "docs/USER_MANUAL.md",
        "tutorial_path": "docs/BEGINNER_TUTORIAL.md",
        "tutorial_path_en": "docs/BEGINNER_TUTORIAL_EN.md",
        "quant_guide_path": "docs/QUANT_BEGINNER_GUIDE.md",
        "live_manual_path": "docs/LIVE_TRADING_MANUAL.md",
        "live_manual_path_en": "docs/LIVE_TRADING_MANUAL_EN.md",
        "user_manual_md": user_md,
        "tutorial_md": tut_md,
        "tutorial_md_en": tut_md_en,
        "quant_guide_md": quant_guide_md,
        "live_manual_md": live_md,
        "live_manual_md_en": live_md_en,
        "cli_commands": cli_commands,
        "repo_root": root_str,
        "cli_installed": cli_installed,
    }


def handle_security_get(handler: Any, srv: Any, path: str, _qs: dict[str, list[str]]) -> bool:
    if path == "/api/docs/manuals":
        try:
            docs_payload = _load_project_manuals()
            rt_cfg = load_runtime_config(srv.runtime_config_path)
            handler._send_json(
                {
                    "ok": True,
                    **docs_payload,
                    "live_manual_acknowledged_at": rt_cfg.live_manual_acknowledged_at,
                },
                200,
            )
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"读取手册文档失败：{type(err).__name__}: {err}")},
                500,
            )
        return True
    if path != "/api/security/status":
        return False
    try:
        vault_status = srv.security_vault.status()
        chain_verify = srv.security_audit.verify_chain()
        recent_entries = srv.security_audit.recent_entries(limit=15)
        secrets_dir = (
            srv.secrets_path.parent
            if srv.secrets_path is not None
            else default_secrets_path().parent
        )
        posture = srv.host_sentinel.inspect_host_posture(
            secrets_dir=secrets_dir,
            check_network_clock=False,
        )
        handler._send_json(
            {
                "ok": True,
                "vault": vault_status,
                "security_vault": vault_status,
                "audit_chain": {
                    "verify": chain_verify,
                    "recent": recent_entries,
                },
                "host_posture": posture,
            },
            200,
        )
    except Exception as err:  # noqa: BLE001
        handler._send_json(
            {"ok": False, "error": sanitize_text(f"读取安全中心状态异常：{type(err).__name__}: {err}")},
            500,
        )
    return True


def handle_security_post(handler: Any, srv: Any, path: str, body: dict[str, Any]) -> bool:
    if path == "/api/security/enroll-init":
        try:
            if srv.security_vault.is_enrolled():
                handler._send_json(
                    {"ok": False, "error": "实盘安全金库已完成初始化，如需重新绑定请先执行销毁重置。"},
                    400,
                )
                return True
            totp_secret = generate_totp_secret()
            account = str(body.get("account") or "LiveVault").strip()[:24] or "LiveVault"
            issuer = str(body.get("issuer") or "PrismQuant").strip()[:18] or "PrismQuant"
            otpauth_uri = build_otpauth_uri(totp_secret, account=account, issuer=issuer)
            try:
                qr_svg = render_qr_svg(otpauth_uri)
            except ValueError:
                otpauth_uri = build_otpauth_uri(totp_secret, account="LiveVault", issuer="PrismQuant")
                qr_svg = render_qr_svg(otpauth_uri)
            recovery_key = generate_recovery_key()
            pqkey_content = json.dumps(
                {
                    "app": "PrismQuant",
                    "type": "SovereignVaultRecoveryKey",
                    "recovery_key": recovery_key,
                    "note": "请离线妥善保存此 .pqkey 文件，切勿上传网盘或发送给他人。",
                },
                ensure_ascii=False,
                indent=2,
            )
            with srv._security_lock:
                srv._pending_enroll = {
                    "totp_secret": totp_secret,
                    "recovery_key": recovery_key,
                }
            handler._send_json(
                {
                    "ok": True,
                    "totp_secret": totp_secret,
                    "otpauth_uri": otpauth_uri,
                    "qr_svg": qr_svg,
                    "recovery_key": recovery_key,
                    "pqkey_filename": "prismquant-recovery.pqkey",
                    "pqkey_content": pqkey_content,
                },
                200,
            )
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"初始化安全金库参数失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/security/enroll-confirm":
        try:
            if srv.security_vault.is_enrolled():
                handler._send_json(
                    {"ok": False, "error": "实盘安全金库已初始化，请先解锁或执行销毁重置。"},
                    400,
                )
                return True
            if not bool(body.get("ack_saved_key")):
                handler._send_json(
                    {"ok": False, "error": "请先确认已离线保存本地 .pqkey 安全恢复密钥。"},
                    400,
                )
                return True
            with srv._security_lock:
                pending = dict(srv._pending_enroll or {})
            totp_secret = str(pending.get("totp_secret") or "").strip()
            recovery_key = str(pending.get("recovery_key") or "").strip()
            if not totp_secret or not recovery_key:
                handler._send_json(
                    {"ok": False, "error": "未检测到待绑定的 TOTP 密钥或恢复密钥，请先执行初始化生成步骤。"},
                    400,
                )
                return True

            qa_pairs = _parse_security_qa_input(body.get("security_qa"))
            master_password = str(body.get("master_password") or "")
            totp_code = str(body.get("totp_code") or "").strip()

            initial_live_secrets = extract_live_secrets_for_vault(srv.secrets_path)
            extra_live = body.get("initial_live_secrets")
            if isinstance(extra_live, dict):
                for ek, ev in extra_live.items():
                    ek_s = str(ek or "").strip()
                    ev_s = str(ev or "").strip()
                    if ek_s and ev_s:
                        initial_live_secrets[ek_s] = ev_s

            raw_enroll_ttl = body.get("ttl_seconds", 86_400)
            try:
                req_enroll_ttl = int(raw_enroll_ttl)
            except (TypeError, ValueError):
                req_enroll_ttl = 86_400
            enroll_perm = bool(body.get("persist_permanent", False))
            enroll_ext = bool(body.get("allow_extended_ttl", req_enroll_ttl > 86_400))
            eff_enroll_ttl = 0 if (enroll_perm or req_enroll_ttl <= 0) else max(3600, min(30 * 86_400, req_enroll_ttl))

            enroll_res = srv.security_vault.enroll(
                master_password=master_password,
                security_qa=qa_pairs,
                totp_secret_b32=totp_secret,
                totp_code=totp_code,
                recovery_key=recovery_key,
                initial_live_secrets=initial_live_secrets,
                ttl_seconds=eff_enroll_ttl,
                persist_permanent=enroll_perm,
                allow_extended_ttl=enroll_ext,
            )
            migrated_keys = purge_live_secrets_from_legacy_store(srv.secrets_path)
            with srv._security_lock:
                srv._pending_enroll = None
            srv.security_audit.record(
                "VAULT_ENROLLED",
                "INFO",
                {
                    "migrated_keys": migrated_keys,
                    "recovery_key_hint": enroll_res.get("recovery_key_hint", ""),
                    "qa_count": len(qa_pairs),
                },
            )
            handler._send_json(
                {
                    "ok": True,
                    "vault": srv.security_vault.status(),
                    "migrated_keys": migrated_keys,
                    "recovery_key_hint": enroll_res.get("recovery_key_hint", ""),
                    "ttl_seconds": enroll_res.get("ttl_seconds", 86_400),
                    "masked_keys": enroll_res.get("masked_keys", {}),
                },
                200,
            )
        except (VaultError, ValueError) as err:
            try:
                srv.security_audit.record(
                    "VAULT_ENROLL_FAILED",
                    "WARNING",
                    {"reason": str(err)},
                )
            except Exception:  # noqa: BLE001
                pass
            handler._send_json({"ok": False, "error": sanitize_text(str(err))}, 400)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"绑定安全金库失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/security/unseal":
        totp_code, auth_method, master_password, security_answers, recovery_key = _resolve_unseal_factors(body)
        raw_ttl = body.get("ttl_seconds", 86_400)
        try:
            req_ttl = int(raw_ttl)
        except (TypeError, ValueError):
            req_ttl = 86_400
        persist_permanent = bool(body.get("persist_permanent", False))
        allow_extended_ttl = bool(body.get("allow_extended_ttl", req_ttl > 86_400))
        # persist_permanent=True：用户显式选择本机硬件锁永久解封（跨重启永不回锁）；
        # persist_permanent=False 且 ttl<=0：纯内存态解封（绝不写入磁盘 .session）
        eff_ttl = (
            0
            if (persist_permanent or req_ttl <= 0)
            else max(3600, min(30 * 86_400 if allow_extended_ttl else 86_400, req_ttl))
        )
        try:
            res = srv.security_vault.unseal(
                totp_code=totp_code,
                auth_method=auth_method,
                master_password=master_password,
                security_answers=security_answers,
                recovery_key=recovery_key,
                ttl_seconds=eff_ttl,
                persist_permanent=persist_permanent,
                allow_extended_ttl=allow_extended_ttl,
            )
            srv.security_audit.record(
                "VAULT_UNSEALED",
                "INFO",
                {
                    "auth_method": auth_method,
                    "ttl_seconds": eff_ttl,
                    "persist_permanent": bool(res.get("persist_permanent")),
                    "memory_only": bool(res.get("memory_only")),
                },
            )
            handler._send_json(
                {
                    "ok": True,
                    "vault": srv.security_vault.status(),
                    "ttl_seconds": res.get("ttl_seconds", eff_ttl),
                    "never_expire": bool(res.get("never_expire")),
                    "persist_permanent": bool(res.get("persist_permanent")),
                    "memory_only": bool(res.get("memory_only")),
                },
                200,
            )
        except (VaultError, ValueError) as err:
            if isinstance(err, VaultError) and _is_brute_force_locked_error(err):
                _handle_brute_force_lockout(
                    handler,
                    srv,
                    err,
                    source="/api/security/unseal",
                    auth_method=auth_method,
                )
                return True
            try:
                srv.security_audit.record(
                    "VAULT_AUTH_FAILED",
                    "WARNING",
                    {"auth_method": auth_method, "reason": str(err)},
                )
            except Exception:  # noqa: BLE001
                pass
            handler._send_json(
                {
                    "ok": False,
                    "code": "VAULT_AUTH_FAILED",
                    "error": sanitize_text(str(err)),
                    "vault": srv.security_vault.status(),
                },
                403,
            )
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"解封金库异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/security/session-policy":
        persist_permanent = bool(body.get("persist_permanent", False))
        raw_ttl = body.get("ttl_seconds", 86_400)
        try:
            req_ttl = int(raw_ttl)
        except (TypeError, ValueError):
            req_ttl = 86_400
        eff_ttl = 0 if (persist_permanent or req_ttl <= 0) else max(3600, min(30 * 86_400, req_ttl))
        try:
            res = srv.security_vault.switch_session_policy(
                persist_permanent=persist_permanent,
                ttl_seconds=eff_ttl,
                allow_extended_ttl=True,
            )
            srv.security_audit.record(
                "VAULT_SESSION_POLICY_UPDATED",
                "INFO",
                {
                    "persist_permanent": bool(res.get("persist_permanent")),
                    "ttl_seconds": int(res.get("ttl_seconds", 0)),
                    "memory_only": bool(res.get("memory_only")),
                },
            )
            handler._send_json(
                {
                    "ok": True,
                    "vault": srv.security_vault.status(),
                    "persist_permanent": bool(res.get("persist_permanent")),
                    "never_expire": bool(res.get("never_expire")),
                    "ttl_seconds": int(res.get("ttl_seconds", 0)),
                },
                200,
            )
        except VaultSealedError as err:
            handler._send_json({"ok": False, "code": "VAULT_SEALED", "error": sanitize_text(str(err))}, 403)
        except (VaultError, ValueError) as err:
            handler._send_json({"ok": False, "error": sanitize_text(str(err))}, 400)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"更新金库租期策略失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/security/seal":
        try:
            seal_res = srv.security_vault.seal_and_zeroize(emergency=False, reason="manual_lock")
            reverted = False
            eff_mode = "unknown"
            downgrade_err: str | None = None
            try:
                reverted, eff_mode = _downgrade_to_paper_atomic(srv.runtime_config_path)
            except Exception as dg_err:  # noqa: BLE001
                downgrade_err = sanitize_text(f"{type(dg_err).__name__}: {dg_err}")
                try:
                    eff_mode = str(load_runtime_config(srv.runtime_config_path).execution_mode or "unknown")
                except Exception:  # noqa: BLE001
                    eff_mode = "unknown"
            try:
                srv.security_audit.record(
                    "VAULT_SEALED",
                    "CRITICAL" if downgrade_err else "INFO",
                    {
                        "reason": "manual_lock",
                        "reverted_to_paper": reverted,
                        "execution_mode": eff_mode,
                        **({"downgrade_error": downgrade_err} if downgrade_err else {}),
                    },
                )
            except Exception:  # noqa: BLE001
                pass
            if downgrade_err is not None:
                handler._send_json(
                    {
                        "ok": False,
                        "code": "DOWNGRADE_TO_PAPER_FAILED",
                        "sealed": True,
                        "execution_mode": eff_mode,
                        "reverted_to_paper": False,
                        "error": f"金库已封存清零，但降级运行模式至 paper 失败：{downgrade_err}",
                        "vault": srv.security_vault.status(),
                        "detail": seal_res,
                    },
                    500,
                )
                return True
            handler._send_json(
                {
                    "ok": True,
                    "sealed": True,
                    "execution_mode": eff_mode,
                    "reverted_to_paper": reverted,
                    "vault": srv.security_vault.status(),
                    "detail": seal_res,
                },
                200,
            )
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"封存金库失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/security/audit-verify":
        try:
            chain_verify = srv.security_audit.verify_chain()
            secrets_dir = (
                srv.secrets_path.parent
                if srv.secrets_path is not None
                else default_secrets_path().parent
            )
            posture = srv.host_sentinel.inspect_host_posture(
                secrets_dir=secrets_dir,
                check_network_clock=bool(body.get("check_network_clock", False)),
            )
            tls_results: list[dict[str, Any]] = []
            if bool(body.get("check_tls", False)):
                raw_hosts = body.get("tls_hosts")
                if isinstance(raw_hosts, list) and raw_hosts:
                    targets = [str(h).strip().lower() for h in raw_hosts if str(h).strip()][:6]
                    disallowed = [h for h in targets if h not in ALLOWED_TLS_AUDIT_HOSTS]
                    if disallowed:
                        handler._send_json(
                            {
                                "ok": False,
                                "code": "INVALID_TLS_HOST",
                                "error": sanitize_text(
                                    f"安全拦截：TLS 巡检仅允许官方交易所主机名白名单，已拒绝非法目标 ({', '.join(disallowed)})"
                                ),
                            },
                            400,
                        )
                        return True
                else:
                    rt_cfg = load_runtime_config(srv.runtime_config_path)
                    v_map = {
                        "schwab": "api.schwabapi.com",
                        "binance": "api.binance.com",
                        "bybit": "api.bybit.com",
                        "okx": "www.okx.com",
                    }
                    primary = v_map.get(str(rt_cfg.venue or "schwab").strip().lower(), "api.binance.com")
                    targets = [primary]
                for host in targets:
                    tls_results.append(srv.host_sentinel.inspect_tls_endpoint(host, 443, timeout=4.0))
            handler._send_json(
                {
                    "ok": True,
                    "audit_chain": {
                        "verify": chain_verify,
                        "recent": srv.security_audit.recent_entries(limit=30),
                    },
                    "host_posture": posture,
                    "tls_endpoints": tls_results,
                    "vault": srv.security_vault.status(),
                },
                200,
            )
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"安全审计体检失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/security/factory-wipe":
        try:
            confirm_phrase = str(body.get("confirm_phrase") or "")
            recovery_key = str(body.get("recovery_key") or "")
            master_password = str(body.get("master_password") or "")
            totp_code = str(body.get("totp_code") or "").strip()

            wipe_res = srv.security_vault.factory_wipe_and_reset(
                confirm_phrase=confirm_phrase,
                require_auth=srv.security_vault.is_enrolled(),
                recovery_key=recovery_key,
                master_password=master_password,
                totp_code=totp_code,
            )
            purged = purge_live_secrets_from_legacy_store(srv.secrets_path)
            with srv._security_lock:
                srv._pending_enroll = None

            _downgrade_to_paper_atomic(srv.runtime_config_path)
            # 严禁通过 factory-wipe 清除已激活的紧急停止开关 KILL_SWITCH！
            current_kill_switch = is_kill_switch_active(srv.kill_switch_path)

            srv.security_audit.record(
                "VAULT_FACTORY_WIPED",
                "WARNING",
                {"purged_legacy_keys": purged, "kill_switch_preserved": current_kill_switch},
            )
            handler._send_json(
                {
                    "ok": True,
                    "wiped": bool(wipe_res.get("wiped", True)),
                    "purged_legacy_keys": purged,
                    "execution_mode": "paper",
                    "live_auto_trade_enabled": False,
                    "kill_switch": current_kill_switch,
                    "vault": srv.security_vault.status(),
                },
                200,
            )
        except VaultSecurityError as err:
            err_code = str(getattr(err, "code", "") or "")
            try:
                srv.security_audit.record(
                    "VAULT_WIPE_REJECTED",
                    "WARNING",
                    {"code": err_code or "INVALID_CONFIRM_PHRASE", "reason": str(err)},
                )
            except Exception:  # noqa: BLE001
                pass
            if err_code == "VAULT_WIPE_AUTH_REQUIRED":
                handler._send_json(
                    {
                        "ok": False,
                        "code": "VAULT_WIPE_AUTH_REQUIRED",
                        "error": sanitize_text(str(err)),
                    },
                    403,
                )
            else:
                handler._send_json(
                    {
                        "ok": False,
                        "code": err_code or "INVALID_CONFIRM_PHRASE",
                        "error": sanitize_text(str(err)),
                    },
                    400,
                )
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"重置安全金库失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/kill":
        enable_kill_switch("网页看板手动触发紧急停止", path=srv.kill_switch_path)
        reverted = False
        eff_mode = "unknown"
        downgrade_err: str | None = None
        try:
            reverted, eff_mode = _downgrade_to_paper_atomic(srv.runtime_config_path)
        except Exception as dg_err:  # noqa: BLE001
            downgrade_err = sanitize_text(f"{type(dg_err).__name__}: {dg_err}")
            try:
                eff_mode = str(load_runtime_config(srv.runtime_config_path).execution_mode or "unknown")
            except Exception:  # noqa: BLE001
                eff_mode = "unknown"
        srv.security_vault.seal_and_zeroize(
            emergency=True,
            reason="kill_switch_activated",
        )
        try:
            srv.security_audit.record(
                "KILL_SWITCH_ACTIVATED",
                "CRITICAL",
                {
                    "source": "dashboard",
                    "vault_emergency_sealed": True,
                    "reverted_to_paper": reverted,
                    "execution_mode": eff_mode,
                    **({"downgrade_error": downgrade_err} if downgrade_err else {}),
                },
            )
        except Exception:  # noqa: BLE001
            pass
        if downgrade_err is not None:
            handler._send_json(
                {
                    "ok": False,
                    "code": "DOWNGRADE_TO_PAPER_FAILED",
                    "kill_switch": True,
                    "execution_mode": eff_mode,
                    "reverted_to_paper": False,
                    "error": f"紧急停止 (KILL) 与金库封存已生效，但降级运行模式至 paper 失败：{downgrade_err}",
                    "vault": srv.security_vault.status(),
                },
                500,
            )
            return True
        handler._send_json(
            {
                "ok": True,
                "kill_switch": True,
                "execution_mode": eff_mode,
                "vault": srv.security_vault.status(),
            },
            200,
        )
        return True

    if path == "/api/resume":
        vault_enrolled = srv.security_vault.is_enrolled()
        vault_st = srv.security_vault.status()
        if vault_enrolled and (
            vault_st.get("emergency_locked") or is_kill_switch_active(srv.kill_switch_path)
        ):
            totp_code, auth_method, master_password, security_answers, recovery_key = _resolve_unseal_factors(body)
            if not totp_code or not auth_method:
                try:
                    srv.security_audit.record(
                        "KILL_SWITCH_RESUME_DENIED",
                        "WARNING",
                        {"reason": "missing_mfa_or_factor"},
                    )
                except Exception:  # noqa: BLE001
                    pass
                handler._send_json(
                    {
                        "ok": False,
                        "code": "MFA_RESUME_REQUIRED",
                        "error": (
                            "紧急停止强锁保护中：恢复系统与实盘 API 数据必须验证 Authenticator 6 位动态码"
                            " +（交易密码 / 安全问题 / 本地 .pqkey 安全密钥 三选一）。"
                        ),
                    },
                    403,
                )
                return True
            try:
                srv.security_vault.unseal(
                    totp_code=totp_code,
                    auth_method=auth_method,
                    master_password=master_password,
                    security_answers=security_answers,
                    recovery_key=recovery_key,
                    is_emergency_recovery=True,
                )
            except (VaultError, ValueError) as err:
                if isinstance(err, VaultError) and _is_brute_force_locked_error(err):
                    _handle_brute_force_lockout(
                        handler,
                        srv,
                        err,
                        source="/api/resume",
                        auth_method=auth_method,
                    )
                    return True
                try:
                    srv.security_audit.record(
                        "KILL_SWITCH_RESUME_DENIED",
                        "WARNING",
                        {"auth_method": auth_method, "reason": str(err)},
                    )
                except Exception:  # noqa: BLE001
                    pass
                handler._send_json(
                    {
                        "ok": False,
                        "code": "MFA_RESUME_REQUIRED",
                        "error": (
                            "紧急停止强锁保护中：恢复系统与实盘 API 数据必须验证 Authenticator 6 位动态码"
                            " +（交易密码 / 安全问题 / 本地 .pqkey 安全密钥 三选一）；连续输错超过 5 次将进入 3600 秒严格防爆破锁定。"
                        ),
                        "detail": sanitize_text(str(err)),
                        "vault": srv.security_vault.status(),
                    },
                    403,
                )
                return True

        removed = disable_kill_switch(path=srv.kill_switch_path)
        try:
            srv.security_audit.record(
                "KILL_SWITCH_RESUMED",
                "INFO",
                {"removed": removed, "mfa_verified": vault_enrolled},
            )
        except Exception:  # noqa: BLE001
            pass
        handler._send_json(
            {
                "ok": True,
                "kill_switch": False,
                "vault": srv.security_vault.status(),
            },
            200,
        )
        return True

    if path == "/api/execution-mode":
        from quant_system.dashboard.routes_trading_settings import _check_left_track_freeze_guard

        try:
            req_mode = str(body.get("mode") or "paper").strip().lower()
            if req_mode == "paper":
                cur_cfg = load_runtime_config(srv.runtime_config_path)
                _downgrade_to_paper_atomic(srv.runtime_config_path)
                try:
                    srv.security_audit.record(
                        "LIVE_TRADING_DISARMED",
                        "INFO",
                        {"venue": cur_cfg.venue},
                    )
                except Exception:  # noqa: BLE001
                    pass
                handler._send_json(
                    {
                        "ok": True,
                        "execution_mode": "paper",
                        "live_auto_trade_enabled": False,
                        "message": "已安全切换回模拟盘模式（虚拟资金，绝不触碰真实账户）。",
                    },
                    200,
                )
                return True

            if req_mode != "live":
                handler._send_json({"ok": False, "error": "仅支持切换至 paper 或 live 模式"}, 400)
                return True

            # 0. 严禁生产环境客户端请求体注入伪造 permissions_payload（零环境变量后门）
            allow_mock_payload = bool(getattr(srv, "allow_test_permissions_payload", False))
            if (not allow_mock_payload) and (
                "permissions_payload" in body and body.get("permissions_payload") is not None
            ):
                handler._send_json(
                    {
                        "ok": False,
                        "code": "FORBIDDEN_MOCK_SCOPE",
                        "error": "安全拦截：生产环境严禁通过客户端请求体注入 permissions_payload 绕过真实交易所权限探测。",
                    },
                    403,
                )
                return True

            # 1. 双保险校验：90天模拟盘冻结期守卫、急停、风险声明、确认短语
            if "expected" in body and (
                not isinstance(body["expected"], dict) or set(body["expected"]) != set(_LIVE_SETTINGS)
            ):
                handler._send_json({"ok": False, "error": "缺少原渠道、模式、策略、授权范围或限额"}, 400)
                return True
            revision = _config_revision(srv.runtime_config_path)
            expected = body.get("expected", {"execution_mode": "paper"})
            if expected["execution_mode"] != "paper":
                raise RuntimeConfigConflict()
            cur_cfg = load_runtime_config(srv.runtime_config_path, expected=expected, strict_live=True)
            confirmed = {key: getattr(cur_cfg, key) for key in _LIVE_SETTINGS}
            if _config_revision(srv.runtime_config_path) != revision:
                raise RuntimeConfigConflict()
            freeze_blocked, freeze_info = _check_paper_freeze_guard(srv.runtime_config_path)
            def check_switches():
                if is_kill_switch_active(srv.kill_switch_path):
                    raise RuntimeConfigConflict("KILL_SWITCH_ACTIVE")
                allowed, _ = _check_left_track_freeze_guard({"execution_mode": "live"}, config_path=srv.runtime_config_path)
                if not allowed:
                    raise RuntimeConfigConflict("PAPER_FREEZE_ACTIVE")

            if freeze_blocked:
                try:
                    srv.security_audit.record(
                        "LIVE_UNLOCK_DENIED",
                        "WARNING",
                        {"reason": "PAPER_FREEZE_ACTIVE", "venue": cur_cfg.venue, "freeze": freeze_info},
                    )
                except Exception:  # noqa: BLE001
                    pass
                handler._send_json(
                    {
                        "ok": False,
                        "code": "PAPER_FREEZE_ACTIVE",
                        "error": (
                            f"模拟盘验证冻结期尚未届满（剩余 {freeze_info.get('remaining_days', 90)} 天，"
                            f"解冻目标 {freeze_info.get('gate_90d_target_utc') or '未知'}），禁止切换至实盘模式。"
                        ),
                        "paper_freeze": freeze_info,
                    },
                    403,
                )
                return True
            check_switches()
            if body.get("acknowledge_risk") is not True:
                handler._send_json({"ok": False, "error": "请先勾选实盘资金风险确认声明。"}, 400)
                return True
            raw_manual_read = body.get("live_manual_read")
            if raw_manual_read is not True and not (allow_mock_payload and "live_manual_read" not in body):
                handler._send_json(
                    {
                        "ok": False,
                        "code": "LIVE_MANUAL_REQUIRED",
                        "error": "开启实盘前必须先点击打开并完整阅读《实盘交易手册》（docs/LIVE_TRADING_MANUAL.md）并确认已读。",
                    },
                    400,
                )
                return True
            phrase = str(body.get("confirm_phrase") or "").strip()
            if phrase not in {"确认实盘", "確認實盤"} and phrase.upper() != "CONFIRM LIVE":
                handler._send_json(
                    {"ok": False, "error": "确认短语不匹配：请输入「确认实盘」或「CONFIRM LIVE」以解锁实盘自动下单。"},
                    400,
                )
                return True

            # 2. 提前校验 live_capital_cap_usd 参数，防止无效数值在解封金库后提前烧毁 TOTP
            parsed_live_cap: float | None = None
            if "unlock_all_strategies" in body and not isinstance(body["unlock_all_strategies"], bool):
                handler._send_json({"ok": False, "error": "策略解锁选项必须为布尔值"}, 400)
                return True
            if "live_capital_cap_usd" in body:
                raw_cap = body["live_capital_cap_usd"]
                try:
                    parsed_live_cap = float(raw_cap)
                except (TypeError, ValueError, OverflowError):
                    handler._send_json({"ok": False, "error": "实盘资金硬上限必须为有效数字"}, 400)
                    return True
                if (type(raw_cap) not in (int, float) or not 1 <= parsed_live_cap < math.inf
                        or round(parsed_live_cap, 2) != raw_cap):
                    handler._send_json({"ok": False, "error": "资金上限须至少为一美元，最多两位小数"}, 400)
                    return True

            # 3. 双档自选安全护盾：
            #    - 若用户已主动启用安全金库与 MFA -> 严格校验解封态与 Step-Up TOTP 动态码；
            #    - 若用户未启用安全金库 -> 直接走本机 OS 硬件加密（DPAPI）基础模式，继续校验凭据与提币权限审计。
            enrolled = srv.security_vault.is_enrolled()
            if enrolled:
                totp_code, auth_method, master_password, security_answers, recovery_key = _resolve_unseal_factors(body)
                if not totp_code:
                    try:
                        srv.security_audit.record(
                            "LIVE_UNLOCK_DENIED",
                            "WARNING",
                            {"reason": "MFA_CODE_REQUIRED", "venue": cur_cfg.venue},
                        )
                    except Exception:  # noqa: BLE001
                        pass
                    handler._send_json(
                        {
                            "ok": False,
                            "code": "MFA_CODE_REQUIRED",
                            "error": "开启实盘必须提供 Google / Microsoft Authenticator 6 位动态验证码。",
                        },
                        403,
                    )
                    return True

                vault_st = srv.security_vault.status()
                try:
                    if vault_st.get("sealed"):
                        srv.security_vault.unseal(
                            totp_code=totp_code,
                            auth_method=auth_method,
                            master_password=master_password,
                            security_answers=security_answers,
                            recovery_key=recovery_key,
                        )
                    else:
                        srv.security_vault.verify_step_up_mfa(totp_code)
                except (VaultError, ValueError) as err:
                    if isinstance(err, VaultError) and _is_brute_force_locked_error(err):
                        _handle_brute_force_lockout(
                            handler,
                            srv,
                            err,
                            source="/api/execution-mode",
                            auth_method=auth_method,
                        )
                        return True
                    try:
                        srv.security_audit.record(
                            "LIVE_UNLOCK_DENIED",
                            "WARNING",
                            {"reason": "MFA_AUTH_FAILED", "venue": cur_cfg.venue, "detail": str(err)},
                        )
                    except Exception:  # noqa: BLE001
                        pass
                    handler._send_json(
                        {
                            "ok": False,
                            "code": "MFA_AUTH_FAILED",
                            "error": sanitize_text(str(err)),
                            "vault": srv.security_vault.status(),
                        },
                        403,
                    )
                    return True

            # 4. 校验解封后当前渠道实盘凭据确实就绪 + 提币权限审计
            creds_ready, venue_creds = _extract_unsealed_venue_creds(
                cur_cfg.venue, secrets_path=srv.secrets_path
            )
            if not creds_ready:
                handler._send_json(
                    {
                        "ok": False,
                        "error": (
                            f"当前渠道 ({cur_cfg.venue.upper()}) 尚未配置可用的实盘 API 密钥/授权，"
                            "请先前往「操作台设置 → 交易渠道与向导」完成授权。"
                        ),
                    },
                    400,
                )
                return True

            explicit_payload = body.get("permissions_payload") if allow_mock_payload else None
            if srv.api_scope_auditor is not None:
                scope_res = srv.api_scope_auditor(
                    cur_cfg.venue,
                    api_key=venue_creds.get("api_key", ""),
                    api_secret=venue_creds.get("api_secret", ""),
                    passphrase=venue_creds.get("passphrase", ""),
                    base_url=cur_cfg.venue_base_url,
                    permissions_payload=explicit_payload,
                    transport=srv.scope_transport,
                    audit_chain=srv.security_audit,
                )
            else:
                eff_payload = explicit_payload
                if eff_payload is None and srv.scope_transport is None and allow_mock_payload:
                    eff_payload = _offline_pytest_scope_payload(cur_cfg.venue)
                scope_res = audit_exchange_api_permissions(
                    cur_cfg.venue,
                    api_key=venue_creds.get("api_key", ""),
                    api_secret=venue_creds.get("api_secret", ""),
                    passphrase=venue_creds.get("passphrase", ""),
                    base_url=cur_cfg.venue_base_url,
                    permissions_payload=eff_payload,
                    transport=srv.scope_transport,
                    audit_chain=srv.security_audit,
                )

            if (scope_res.get("withdraw_enabled") is not False or scope_res.get("safe_for_live") is not True
                    or scope_res.get("venue", cur_cfg.venue) != cur_cfg.venue):
                handler._send_json(
                    {
                        "ok": False,
                        "code": "API_SCOPE_BLOCKED",
                        "error": sanitize_text(
                            f"实盘权限审计阻断：{scope_res.get('reason') or '检测到高危提币权限或缺少交易权限'}"
                        ),
                        "scope_audit": scope_res,
                    },
                    403,
                )
                return True

            has_unlock_all = "unlock_all_strategies" in body
            unlock_all_val = bool(body.get("unlock_all_strategies"))

            def check_authority():
                if (srv.security_vault.is_enrolled() != enrolled
                        or enrolled and srv.security_vault.status().get("sealed") is not False
                        or _extract_unsealed_venue_creds(cur_cfg.venue, secrets_path=srv.secrets_path) != (True, venue_creds)):
                    raise RuntimeConfigConflict("AUTHORIZATION_CHANGED")
                check_switches()

            def _arm_live_mut(cfg) -> None:
                # 权限查询期间可切换窗口、渠道或急停。提交前在配置锁内重新核实。
                if _config_revision(srv.runtime_config_path) != revision or cfg.to_dict() != cur_cfg.to_dict():
                    raise RuntimeConfigConflict()
                check_authority()
                if parsed_live_cap is not None:
                    if cfg.active_domain == "crypto":
                        cfg.futures_live_capital_cap_usd = round(max(1.0, parsed_live_cap), 2)
                    else:
                        cfg.live_tradfi_capital_cap_usd = round(max(1.0, parsed_live_cap), 2)
                if has_unlock_all:
                    cfg.live_unlock_all_strategies = unlock_all_val
                cfg.execution_mode = "live"
                cfg.live_auto_trade_enabled = True
                if bool(body.get("live_manual_read")):
                    cfg.live_manual_acknowledged_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

            saved_cfg = update_runtime_config_atomic(
                _arm_live_mut, srv.runtime_config_path, expected=confirmed, strict_live=True, commit_guard=check_authority,
            )
            eff_cap = (
                saved_cfg.futures_live_capital_cap_usd
                if saved_cfg.active_domain == "crypto"
                else saved_cfg.live_tradfi_capital_cap_usd
            )
            try:
                srv.security_audit.record(
                    "LIVE_TRADING_ARMED",
                    "INFO",
                    {
                        "venue": saved_cfg.venue,
                        "live_capital_cap_usd": eff_cap,
                        "unlock_all_strategies": saved_cfg.live_unlock_all_strategies,
                        "scope_safe": True,
                    },
                )
            except Exception:  # noqa: BLE001
                pass
            handler._send_json(
                {
                    "ok": True,
                    "venue": saved_cfg.venue,
                    "execution_mode": "live",
                    "live_auto_trade_enabled": True,
                    "live_capital_cap_usd": eff_cap,
                    "live_unlock_all_strategies": saved_cfg.live_unlock_all_strategies,
                    "scope_audit": scope_res,
                    "vault": srv.security_vault.status(),
                    "message": (
                        f"实盘自动下单已解锁（渠道 {saved_cfg.venue.upper()} · "
                        f"资金硬上限 ${eff_cap:,.2f} · 随时可点 KILL 熔断）。"
                    ),
                },
                200,
            )
        except RuntimeConfigConflict as err:
            if str(err) in {"KILL_SWITCH_ACTIVE", "PAPER_FREEZE_ACTIVE", "AUTHORIZATION_CHANGED"}:
                handler._send_json({"ok": False, "code": str(err), "error": "急停、模拟冻结或授权状态变化，未开启实盘"}, 403)
            else:
                handler._send_json({"ok": False, "code": "EXECUTION_MODE_CONFLICT", "error": "配置已变化或无法核实，请刷新并重新确认"}, 409)
        except Exception:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": "切换执行模式失败，请核对当前状态"},
                500,
            )
        return True

    if path == "/api/prediction/live-mode":

        try:
            from quant_system.dashboard.routes_trading_settings import _check_left_track_freeze_guard
            from quant_system.prediction.auto_runner import get_prediction_auto_runner
            from quant_system.prediction.clob_live_executor import (
                HARD_SINGLE_ORDER_CAP_USD,
                evaluate_prediction_live_gate,
            )
            from quant_system.prediction.prediction_ledger import load_prediction_paper_ledger

            req_mode = str(body.get("mode") or "").strip().lower()
            if req_mode == "paper":
                def _pred_paper_mut(cfg) -> None:
                    cfg.prediction_live_enabled = False

                update_runtime_config_atomic(_pred_paper_mut, srv.runtime_config_path, strict_prediction=True)
                try:
                    srv.security_audit.record("PREDICTION_LIVE_DISARMED", "INFO", {"source": "/api/prediction/live-mode"})
                except Exception:  # noqa: BLE001
                    pass
                handler._send_json(
                    {
                        "ok": True,
                        "prediction_live_enabled": False,
                        "message": "预测市场已安全切回模拟盘模式（Polymarket Paper 虚拟资金）。",
                    },
                    200,
                )
                return True

            if req_mode != "live":
                handler._send_json({"ok": False, "error": "仅支持切换至 paper 或 live 模式"}, 400)
                return True

            def _guard_prediction_live() -> None:
                if is_kill_switch_active(srv.kill_switch_path):
                    raise RuntimeConfigConflict("KILL_SWITCH_ACTIVE")
                allowed, _ = _check_left_track_freeze_guard({"prediction_live_enabled": True}, config_path=srv.runtime_config_path)
                if not allowed:
                    raise RuntimeConfigConflict("LEFT_TRACK_FROZEN")

            if is_kill_switch_active(srv.kill_switch_path):
                raise RuntimeConfigConflict("KILL_SWITCH_ACTIVE")
            if body.get("live_manual_read") is not True:
                handler._send_json(
                    {
                        "ok": False,
                        "code": "LIVE_MANUAL_REQUIRED",
                        "error": "开启预测市场实盘前必须先完整阅读《实盘交易手册》（docs/LIVE_TRADING_MANUAL.md）并确认已读。",
                    },
                    400,
                )
                return True
            if body.get("acknowledge_risk") is not True:
                handler._send_json({"ok": False, "error": "请先勾选实盘资金风险确认声明。"}, 400)
                return True
            phrase = str(body.get("confirm_phrase") or "").strip()
            if phrase not in {"确认实盘", "確認實盤"} and phrase.upper() != "CONFIRM LIVE":
                handler._send_json(
                    {"ok": False, "error": "确认短语不匹配：请输入「确认实盘」或「CONFIRM LIVE」。"},
                    400,
                )
                return True

            rt_cfg = load_runtime_config(srv.runtime_config_path, strict_prediction=True)
            if rt_cfg.prediction_auto_enabled:
                raise RuntimeConfigConflict()
            effective_prov = str(body.get("prediction_live_provider", rt_cfg.prediction_live_provider)).strip().lower()
            if effective_prov not in {"polymarket", "binance_prediction"}:
                handler._send_json({"ok": False, "error": "不支持的预测交易渠道"}, 400)
                return True
            # 网页会同时发送新旧额度字段，两者必须指向同一笔可精确到分的限额。
            caps = [body[key] for key in ("prediction_max_stake_usd", "live_capital_cap_usd") if key in body]
            parsed_pred_cap = caps[0] if caps else rt_cfg.prediction_max_stake_usd
            if (
                any(not isinstance(cap, (int, float)) or isinstance(cap, bool) or cap != parsed_pred_cap for cap in caps)
                or not 1 <= parsed_pred_cap <= HARD_SINGLE_ORDER_CAP_USD
                or round(parsed_pred_cap, 2) != parsed_pred_cap
            ):
                handler._send_json(
                    {"ok": False, "code": "PREDICTION_STAKE_CAP_EXCEEDED",
                     "error": f"预测单笔实盘上限必须一致，精确到分且落在 [$1, ${HARD_SINGLE_ORDER_CAP_USD:.0f}] 之间"},
                    400,
                )
                return True

            p_ledger = load_prediction_paper_ledger(initial_capital=rt_cfg.prediction_paper_capital_usd)
            auto_st = get_prediction_auto_runner(
                runtime_config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
            ).get_status(rt_cfg)
            if auto_st.get("running") or auto_st.get("enabled"):
                raise RuntimeConfigConflict()
            live_gate = evaluate_prediction_live_gate(
                ledger_state=p_ledger,
                auto_status=auto_st,
                cfg=rt_cfg,
                secrets_path=srv.secrets_path,
                provider=effective_prov,
            )
            if live_gate.get("live_unlocked") is not True:
                try:
                    srv.security_audit.record(
                        "PREDICTION_LIVE_UNLOCK_DENIED",
                        "WARNING",
                        {
                            "source": "/api/prediction/live-mode",
                            "prediction_live_provider": effective_prov,
                            "live_gate": live_gate,
                        },
                    )
                except Exception:  # noqa: BLE001
                    pass
                handler._send_json(
                    {
                        "ok": False,
                        "code": "PREDICTION_LIVE_GATE_BLOCKED",
                        "error": "预测市场实盘准入门禁尚未解锁（请先满足模拟盘校准、Brier/盈亏及凭据要求），严禁开启预测实盘。",
                        "live_gate": live_gate,
                    },
                    403,
                )
                return True

            _guard_prediction_live()
            # 若用户主动启用了安全金库 MFA，强制执行解封与 Step-Up TOTP 校验；否则允许本机基础加密模式直接解锁
            if srv.security_vault.is_enrolled():
                totp_code, auth_method, master_password, security_answers, recovery_key = _resolve_unseal_factors(body)
                if not totp_code:
                    handler._send_json(
                        {
                            "ok": False,
                            "code": "MFA_CODE_REQUIRED",
                            "error": "开启预测市场实盘必须提供 Authenticator 6 位动态验证码。",
                        },
                        403,
                    )
                    return True
                vault_st = srv.security_vault.status()
                try:
                    if vault_st.get("sealed"):
                        srv.security_vault.unseal(
                            totp_code=totp_code,
                            auth_method=auth_method,
                            master_password=master_password,
                            security_answers=security_answers,
                            recovery_key=recovery_key,
                        )
                    else:
                        srv.security_vault.verify_step_up_mfa(totp_code)
                except (VaultError, ValueError) as err:
                    if isinstance(err, VaultError) and _is_brute_force_locked_error(err):
                        _handle_brute_force_lockout(
                            handler,
                            srv,
                            err,
                            source="/api/prediction/live-mode",
                            auth_method=auth_method,
                        )
                        return True
                    handler._send_json(
                        {"ok": False, "code": "MFA_AUTH_FAILED", "error": sanitize_text(str(err))},
                        403,
                    )
                    return True

            def _pred_live_mut(cfg) -> None:
                # 准入核验与二次授权期间可能有另一客户端切换配置或触发急停。
                if cfg != rt_cfg or cfg.prediction_auto_enabled:
                    raise RuntimeConfigConflict()
                _guard_prediction_live()
                cfg.prediction_max_stake_usd = parsed_pred_cap
                cfg.prediction_live_provider = effective_prov
                cfg.prediction_live_enabled = True
                cfg.live_manual_acknowledged_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

            saved_pcfg = update_runtime_config_atomic(_pred_live_mut, srv.runtime_config_path, strict_prediction=True)
            prov_label = (
                "币安 Web3 预测交易 (SAPI)"
                if saved_pcfg.prediction_live_provider == "binance_prediction"
                else "Polymarket CLOB"
            )
            try:
                srv.security_audit.record(
                    "PREDICTION_LIVE_ARMED",
                    "INFO",
                    {
                        "source": "/api/prediction/live-mode",
                        "prediction_live_provider": saved_pcfg.prediction_live_provider,
                        "prediction_max_stake_usd": saved_pcfg.prediction_max_stake_usd,
                        "live_gate_unlocked": bool(live_gate.get("live_unlocked")),
                    },
                )
            except Exception:  # noqa: BLE001
                pass
            handler._send_json(
                {
                    "ok": True,
                    "prediction_live_enabled": True,
                    "prediction_live_provider": saved_pcfg.prediction_live_provider,
                    "prediction_max_stake_usd": saved_pcfg.prediction_max_stake_usd,
                    "live_gate": live_gate,
                    "message": f"{prov_label} 预测市场实盘开关已启用（单笔上限 ${saved_pcfg.prediction_max_stake_usd:,.0f} · 随时可切回模拟盘或按 KILL 急停）。",
                },
                200,
            )
        except RuntimeConfigConflict as err:
            code = str(err)
            if code in {"KILL_SWITCH_ACTIVE", "LEFT_TRACK_FROZEN"}:
                handler._send_json({"ok": False, "code": code, "error": "急停或冻结期间不能开启预测实盘"}, 400 if code == "KILL_SWITCH_ACTIVE" else 403)
            else:
                handler._send_json({"ok": False, "code": "PREDICTION_MODE_CONFLICT", "error": "预测配置冲突，请刷新并确认模拟自动运行已停止"}, 409)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"切换预测市场实盘状态失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/schwab/oauth/start":
        try:
            from quant_system.broker import schwab_oauth

            cid = str(body.get("client_id") or "").strip() or None
            csec = str(body.get("client_secret") or "").strip() or None
            out = schwab_oauth.begin_web_oauth_session(client_id=cid, client_secret=csec)
            handler._send_json(out, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"启动嘉信 OAuth 授权失败：{err}")},
                400,
            )
        return True

    if path == "/api/schwab/oauth/complete":
        try:
            from quant_system.broker import schwab_oauth

            sid = str(body.get("session_id") or "").strip()
            cb_url = str(body.get("callback_url") or "").strip()
            verify = bool(body.get("verify_connectivity", True))
            out = schwab_oauth.complete_web_oauth_session(
                session_id=sid,
                callback_url=cb_url,
                verify_connectivity=verify,
            )
            try:
                srv.security_audit.record(
                    "SCHWAB_OAUTH_REAUTHORIZED",
                    "INFO",
                    {"source": "/api/schwab/oauth/complete", "verified": bool(out.get("verified"))},
                )
            except Exception:  # noqa: BLE001
                pass
            handler._send_json(out, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(str(err))},
                400,
            )
        return True

    return False


__all__ = [
    "SECURITY_GET_PATHS",
    "SECURITY_POST_PATHS",
    "_downgrade_to_paper_atomic",
    "_extract_unsealed_venue_creds",
    "_offline_pytest_scope_payload",
    "_parse_security_qa_input",
    "_resolve_unseal_factors",
    "handle_security_get",
    "handle_security_post",
]
