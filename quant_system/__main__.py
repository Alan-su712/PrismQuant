"""PrismQuant V0.9.0 Preview 统一命令行入口。"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import warnings
from pathlib import Path

# 在导入 numpy / pandas / scipy / duckdb 之前限制 BLAS/OpenMP 默认线程数，
# 防止单个 Python 进程启动即开 40+ 线程并预占 >1.3GB 虚拟/私有内存（允许用户显式环境变量覆盖）。
for _blas_env_key in (
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "BLIS_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
):
    os.environ.setdefault(_blas_env_key, "2")

from quant_system.config import DEFAULT_STRATEGY_MODE, PAPER_DEFAULT_CAPITAL_USD, Settings
from quant_system.dashboard.server import build_status_payload, serve
from quant_system.engine.paper_validation import validate_paper
from quant_system.engine.runner import disable_kill_switch, enable_kill_switch, run
from quant_system.paths import PAPER_VALIDATION_PATH
from quant_system.strategy.registry import AUDIT_REGISTRY, strategy_choices

_ERROR_ALREADY_EXISTS = 183


class SingleInstanceLock:
    """OS 级按 (role, port) 隔离的单实例互斥锁（Windows 优先命名 Mutex，失败回退独占锁文件）。"""

    def __init__(
        self,
        role: str,
        *,
        port: int = 8770,
        scope: str = "",
        lock_dir: Path | None = None,
    ) -> None:
        safe_role = "".join(ch for ch in str(role or "app").lower() if ch.isalnum() or ch in "-_") or "app"
        safe_scope = "".join(ch for ch in str(scope or "") if ch.isalnum() or ch in "-_")
        suffix = f"_{safe_scope}" if safe_scope else ""
        self.role = safe_role
        self.port = int(port)
        self.mutex_name = f"Local\\PrismQuant_{safe_role}_{self.port}{suffix}"
        base_dir = Path(lock_dir) if lock_dir is not None else (Path(tempfile.gettempdir()) / "prismquant_locks")
        self.lock_path = base_dir / f"prismquant_{safe_role}_{self.port}{suffix}.lock"
        self._handle: int | None = None
        self._fd: int | None = None
        self.acquired: bool = False
        self.backend: str = ""

    def acquire(self) -> bool:
        if self.acquired:
            return True
        if os.name == "nt":
            try:
                import ctypes
                from ctypes import wintypes

                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
                kernel32.CreateMutexW.restype = wintypes.HANDLE
                kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
                kernel32.CloseHandle.restype = wintypes.BOOL

                handle = kernel32.CreateMutexW(None, False, self.mutex_name)
                if handle:
                    last_err = ctypes.get_last_error()
                    if last_err == _ERROR_ALREADY_EXISTS:
                        kernel32.CloseHandle(handle)
                        self.acquired = False
                        self.backend = "win32_mutex"
                        return False
                    self._handle = int(handle)
                    self.acquired = True
                    self.backend = "win32_mutex"
                    return True
            except Exception:  # noqa: BLE001
                pass
        return self._acquire_file_lock()

    def _acquire_file_lock(self) -> bool:
        try:
            self.lock_path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR)
        except OSError:
            return False
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                self.backend = "msvcrt_file"
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.backend = "fcntl_file"
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                os.ftruncate(fd, 0)
                os.write(fd, f"{os.getpid()}\n".encode("ascii"))
            except OSError:
                pass
            self._fd = fd
            self.acquired = True
            return True
        except OSError:
            try:
                os.close(fd)
            except OSError:
                pass
            self.acquired = False
            self.backend = "msvcrt_file" if os.name == "nt" else "fcntl_file"
            return False

    def release(self) -> None:
        if self._handle is not None and os.name == "nt":
            handle = self._handle
            self._handle = None
            try:
                import ctypes
                from ctypes import wintypes

                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
                kernel32.CloseHandle.restype = wintypes.BOOL
                kernel32.CloseHandle(wintypes.HANDLE(handle))
            except Exception:  # noqa: BLE001
                pass
        if self._fd is not None:
            fd = self._fd
            self._fd = None
            try:
                if os.name == "nt":
                    import msvcrt

                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass
        self.acquired = False

    def __enter__(self) -> SingleInstanceLock:
        return self

    def __exit__(self, _exc_type, _exc, _tb) -> None:
        self.release()


def acquire_single_instance_lock(
    role: str,
    *,
    port: int = 8770,
    scope: str = "",
    lock_dir: Path | None = None,
) -> SingleInstanceLock:
    lock = SingleInstanceLock(role, port=port, scope=scope, lock_dir=lock_dir)
    lock.acquire()
    return lock

LIVE_CONFIRM_PHRASE = "我确认使用真实资金交易"
STRATEGY_CHOICES = strategy_choices()


def check_live_gate(
    *,
    validation_path: Path | None = None,
    venue: str = "schwab",
    settings: Settings | None = None,
    isatty_fn=None,
    read_line_fn=None,
) -> tuple[bool, str]:
    """实盘启动闸门：3 个月（90 天）模拟盘必须通过 + 资金上限 ≤ $100 + 交互式人工确认。"""
    from quant_system.config import settings_for_strategy
    from quant_system.engine.paper_validation import verified_paper_report
    from quant_system.strategy.registry import STRATEGY_REGISTRY

    cfg = settings or settings_for_strategy(DEFAULT_STRATEGY_MODE, mode="live")
    if type(cfg.capital_usd) not in (int, float) or not 0 < cfg.capital_usd <= 100:
        return False, "拒绝启动实盘：资金配置无效或超过试水上限 $100.00"
    spec = STRATEGY_REGISTRY.get(cfg.strategy_mode)
    if spec is None or spec.paper_only:
        return False, f"拒绝启动实盘：策略 {cfg.strategy_mode} 尚未通过研究验收（仅供模拟盘前向观察）"
    report = verified_paper_report(venue, cfg.strategy_mode, validation_path=validation_path)
    if report is None:
        return False, "拒绝启动实盘：请为当前市场、渠道和策略完成 90 日历日及 60 交易日的模拟盘验收"
    tty_check = isatty_fn or sys.stdin.isatty
    if not tty_check():
        return False, "拒绝启动实盘：非交互式终端禁止开启实盘"
    reader = read_line_fn or input
    typed = reader(f"请输入确认句「{LIVE_CONFIRM_PHRASE}」以开启实盘：").strip()
    if typed != LIVE_CONFIRM_PHRASE:
        return False, "拒绝启动实盘：确认文字不匹配"
    if verified_paper_report(venue, cfg.strategy_mode, validation_path=validation_path) != report:
        return False, "拒绝启动实盘：确认期间模拟盘证据失效或报告已变化"
    return True, "实盘闸门校验通过"


def cmd_smoke() -> int:
    """只读报价冒烟：仅查询一次 SPY 报价，绝不读取账户、绝不下任何单。"""
    from quant_system.broker.base import BrokerError
    from quant_system.broker.schwab_client import SchwabClient

    client = SchwabClient()
    try:
        quotes = client.quotes(["SPY"])
    except BrokerError as error:
        print(f"嘉信只读行情冒烟失败 [{error.category}]：{error}")
        return 1
    spy = quotes.get("SPY")
    if spy is None:
        print("嘉信只读行情冒烟失败：响应中不包含 SPY")
        return 1
    print(f"嘉信只读行情冒烟成功：SPY last={spy.last:.2f} bid={spy.bid:.2f} ask={spy.ask:.2f}")
    return 0


def _print_audit(name: str, res: dict) -> int:
    """只读打印登记回测的六条判定或历史归档证伪结论；不写报告、不写试验台账。"""
    gates = res.get("gates")
    if isinstance(gates, dict):
        print(f"{name} 判定：{'六条全部通过' if gates.get('all_pass') else '未通过'}（只读重算，未写入任何记录）")
        for key in ("a", "b", "c", "d", "e", "f"):
            print(f"({key}) {'通过' if gates[key]['pass'] else '未通过'}  {gates[key]['value']}")
        return 0
    verdict = str(res.get("verdict") or "ARCHIVED")
    passed = int(res.get("gates_passed") or 0)
    total = int(res.get("gates_total") or 6)
    sharpe = res.get("sharpe_note") or res.get("sharpe") or "--"
    cagr = res.get("cagr_note") or res.get("cagr_pct") or "--"
    mdd = res.get("max_drawdown_pct")
    mdd_txt = f"{mdd}%" if mdd is not None else "--"
    print(
        f"{name} 历史证伪档案 [{verdict}] · 门禁 {passed}/{total} · "
        f"Sharpe {sharpe} · CAGR {cagr} · MDD {mdd_txt} · 账本: {res.get('ledger_source', 'falsification_ledger.json')}"
    )
    return 0


def cmd_health() -> int:
    """上线前体检：全部只读，不下任何单，不消耗 LLM Token 额度。"""
    import urllib.request

    from quant_system.calendar import next_session_info
    from quant_system.engine.paper_validation import paper_progress
    from quant_system.engine.runner import is_kill_switch_active
    from quant_system.llm.deepseek_client import DeepSeekClient, api_key
    from quant_system.llm.news import fetch_recent_headlines
    from quant_system.runtime_config import LLM_PROVIDER_PRESETS, VENUE_PRESETS, load_runtime_config
    from quant_system.secrets_store import get_secret_masked
    from quant_system.venues.factory import test_venue_connection

    rt_cfg = load_runtime_config()
    ok_all = True

    def line(ok: bool, text: str) -> None:
        print(("【通过】" if ok else "【失败】") + text, flush=True)

    # 1. 当前激活渠道连通性（0 下单）
    v_meta = VENUE_PRESETS.get(rt_cfg.venue, VENUE_PRESETS["schwab"])
    if rt_cfg.venue == "schwab":
        from quant_system.broker.base import BrokerError
        from quant_system.broker.schwab_client import SchwabClient

        try:
            quotes = SchwabClient().quotes(["SPY"])
            spy = quotes.get("SPY")
            good = spy is not None
            line(good, f"嘉信行情：SPY 最新价 {spy.last:.2f}（买 {spy.bid:.2f} / 卖 {spy.ask:.2f}）" if good else "嘉信行情：响应中没有 SPY")
            ok_all &= good
        except BrokerError as error:
            line(False, f"嘉信行情失败 [{error.category}]：{error}" + ("（请双击 重新授权嘉信.bat 或在 pquant console 切换其他渠道）" if error.category == "auth" else ""))
            ok_all = False
    else:
        vres = test_venue_connection(rt_cfg.venue, rt_cfg)
        good = bool(vres.get("ok"))
        line(good, f"渠道 [{v_meta['label']}]：{vres.get('message')}")
        ok_all &= good

    # 2. LLM大模型网关检查（0 Token 费用）
    p_meta = LLM_PROVIDER_PRESETS.get(rt_cfg.llm_provider, LLM_PROVIDER_PRESETS["deepseek"])
    if not rt_cfg.llm_enabled:
        line(True, "LLM大模型网关：已在操作台中设为关闭（纯量化规则模式运行）")
    elif rt_cfg.llm_provider == "deepseek":
        key = api_key()
        if not key:
            line(False, "DeepSeek：未配置密钥（运行 pquant console 或在看板「⚙ 操作台设置」录入）")
            ok_all = False
        else:
            try:
                from quant_system.venues.base import open_url_live

                req = urllib.request.Request("https://api.deepseek.com/models", headers={"Authorization": f"Bearer {key}"})
                with open_url_live(req, timeout=15) as resp:
                    names = [m.get("id") for m in (json.load(resp).get("data") or [])]
                usage = DeepSeekClient().usage_summary()
                line(True, f"DeepSeek：可连通（模型 {', '.join(str(n) for n in names)}）；预算已用 ${usage.get('spent_usd')} / ${usage.get('cap_usd')}")
            except Exception as error:  # noqa: BLE001
                line(False, f"DeepSeek 连接失败：{type(error).__name__}")
                ok_all = False
    elif not p_meta.get("requires_key", True):
        line(True, f"LLM大模型网关 [{p_meta['label']}]：免密钥本地模式（模型 {rt_cfg.resolved_llm_model()}）")
    else:
        sec_info = get_secret_masked(str(p_meta.get("secret_name") or ""), env_var=str(p_meta.get("env_var") or "") or None)
        good_llm = bool(sec_info.get("configured"))
        line(
            good_llm,
            f"LLM大模型网关 [{p_meta['label']}]："
            + (f"密钥已就绪 ({sec_info.get('masked')}) · 模型 {rt_cfg.resolved_llm_model()}" if good_llm else "尚未配置 API Key"),
        )
        ok_all &= good_llm

    # 3. 新闻流
    probe_syms = ("BTCUSDT", "ETHUSDT") if rt_cfg.market_track == "crypto_spot" else ("SPY", "QQQ")
    for sym in probe_syms:
        items, err = fetch_recent_headlines(sym)
        title = items[0]["title"][:50] if items else (err or "无")
        line(bool(items), f"新闻 {sym}：{len(items)} 条；首条：{title}")

    # 4. 紧急停止与模拟盘进度
    kill = is_kill_switch_active()
    line(not kill, "紧急停止开关：" + ("已开启（需先解除）" if kill else "未开启"))
    ok_all &= not kill
    prog = paper_progress()
    print(f"      模拟盘进度：日历 {prog['calendar_days']}/{prog['min_calendar_days']} 天，交易日 {prog['trading_days']}/{prog['min_trading_days']} 天", flush=True)

    # 5. 交易时间
    info = next_session_info()
    print(f"      现在：美东 {info['now_et']} ｜ 北京 {info['now_bj']}", flush=True)
    if rt_cfg.market_track == "crypto_spot":
        print(f"      当前轨道：7×24 加密现货全天候交易（激活渠道：{v_meta['label']}）", flush=True)
    else:
        state = "交易中" if info["session_open"] else "休市"
        print(f"      美股{state}；开盘 北京时间 {info['current_or_next_open_bj']}，收盘 北京时间 {info['current_or_next_close_bj']}", flush=True)
        for alert in info["upcoming_alerts"]:
            print(f"      提醒：{alert}", flush=True)

    # 6. 安全金库与防篡改哈希审计链（只读）
    from quant_system.secrets_store import default_secrets_path, get_vault_for_secrets_path
    from quant_system.security.audit_chain import TamperEvidentAuditChain

    vault_st = get_vault_for_secrets_path(default_secrets_path()).status()
    chain = TamperEvidentAuditChain().verify_chain()
    if not vault_st.get("enrolled"):
        vault_state_label = "未注册(仅模拟盘)"
    elif vault_st.get("emergency_locked"):
        vault_state_label = "紧急强锁(需MFA恢复)"
    elif vault_st.get("sealed"):
        vault_state_label = "已封存(待解封)"
    else:
        vault_state_label = "已解封(就绪)"
    blocks_n = int(chain.get("entries_checked", 0))
    chain_ok = bool(chain.get("valid"))
    if chain_ok:
        line(True, f"零信任安全中心：金库状态={vault_state_label}，SHA-256 哈希链校验通过 ({blocks_n} 区块)")
    else:
        line(False, f"零信任安全中心：金库状态={vault_state_label}，SHA-256 哈希链校验失败 ({chain.get('error') or '已篡改'})")
        ok_all = False

    print("体检结论：" + ("可以启动模拟盘" if ok_all else "有失败项，请先处理"), flush=True)
    return 0 if ok_all else 1


def _resolve_audit_chain(*, kill_path: Path | None = None, secrets_path: Path | None = None):
    from quant_system.security.audit_chain import TamperEvidentAuditChain

    if kill_path is not None:
        return TamperEvidentAuditChain(kill_path.parent / "security_audit_chain.jsonl")
    if secrets_path is not None:
        return TamperEvidentAuditChain(secrets_path.parent / "security_audit_chain.jsonl")
    return TamperEvidentAuditChain()


def _resolve_runtime_config_path(
    *,
    config_path: Path | None = None,
    kill_path: Path | None = None,
    secrets_path: Path | None = None,
) -> Path | None:
    if config_path is not None:
        return config_path
    base_dir = kill_path.parent if kill_path is not None else (secrets_path.parent if secrets_path is not None else None)
    if base_dir is not None:
        return base_dir / "user_config.json"
    return None


def _downgrade_runtime_to_paper(cfg_path: Path | None) -> None:
    from quant_system.runtime_config import update_runtime_config_atomic

    def _mut(cfg) -> None:
        cfg.execution_mode = "paper"
        cfg.live_auto_trade_enabled = False

    update_runtime_config_atomic(_mut, cfg_path)


def _resolve_cli_factors(args: argparse.Namespace, *, context_label: str) -> tuple[str, str, str, str] | None:
    import getpass

    totp_code = str(getattr(args, "totp", None) or "").strip()
    password = str(getattr(args, "password", None) or "")
    pqkey_raw = str(getattr(args, "pqkey", None) or "").strip()

    if not totp_code or (not password and not pqkey_raw):
        if not sys.stdin.isatty():
            return None
        if not totp_code:
            totp_code = input(f"【{context_label}】请输入 Authenticator 6 位动态码：").strip()
        if not password and not pqkey_raw:
            password = getpass.getpass(f"【{context_label}】请输入交易主密码：")

    if not totp_code or (not password and not pqkey_raw):
        return None

    if pqkey_raw and not password:
        pq_path = Path(pqkey_raw)
        recovery_key = pq_path.read_text(encoding="utf-8") if pq_path.is_file() else pqkey_raw
        return totp_code, "recovery_key", "", recovery_key
    return totp_code, "password", password, ""


def _unseal_vault_with_args(
    *,
    vault,
    args: argparse.Namespace,
    secrets_path: Path,
    kill_path: Path | None,
    cfg_path: Path | None,
    audit,
    source: str,
    is_emergency_recovery: bool,
    denied_event: str,
    context_label: str,
) -> tuple[int, str]:
    from quant_system.engine.journal import sanitize_text
    from quant_system.security.sovereign_vault import VaultError

    vault._audit_chain = audit
    factors = _resolve_cli_factors(args, context_label=context_label)
    if factors is None:
        audit.record(denied_event, "WARNING", {"source": source, "reason": "missing_mfa_or_factor"})
        print(
            f"拒绝{context_label}：紧急强锁/封存保护中，请提供 Authenticator 6 位动态码（--totp）"
            "与交易主密码（--password）或恢复密钥（--pqkey）。"
        )
        return 2, ""

    totp_code, auth_method, master_password, recovery_key = factors
    try:
        vault.unseal(
            totp_code=totp_code,
            auth_method=auth_method,
            master_password=master_password,
            recovery_key=recovery_key,
            is_emergency_recovery=is_emergency_recovery,
        )
        return 0, auth_method
    except (VaultError, ValueError) as err:
        err_code = str(getattr(err, "code", "") or "")
        if err_code in {"VAULT_BRUTE_FORCE_LOCKED", "VAULT_LOCKED"} or "VAULT_BRUTE_FORCE_LOCKED" in str(err):
            _downgrade_runtime_to_paper(cfg_path)
            enable_kill_switch("安全金库连续认证失败触发 3600 秒防爆破严格锁定", path=kill_path)
            print(f"【安全警报】连续认证失败触发 3600 秒严格防爆破锁定（金库密文完好保留）：{sanitize_text(str(err))}")
            return 2, auth_method
        audit.record(
            denied_event,
            "WARNING",
            {"source": source, "auth_method": auth_method, "reason": str(err)},
        )
        print(f"拒绝{context_label}：{sanitize_text(str(err))}")
        return 2, auth_method


def main(argv: list[str] | None = None) -> int:
    for _stream in (sys.stdout, sys.stderr):
        try:
            _enc = getattr(_stream, "encoding", None)
            if _enc and _enc.lower().replace("_", "-") != "utf-8" and hasattr(_stream, "reconfigure"):
                _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    warnings.filterwarnings("ignore", message=r"The httpx module is deprecated.*")
    warnings.filterwarnings("ignore", message=r"schwab-py 2\.0 is coming.*")
    # authlib 导入时会自己加一条 always 过滤器，所以提前在静默状态下导入一次，之后不会再刷屏
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        warnings.showwarning = lambda *_a, **_k: None  # authlib 会强行改成 always，这里直接吞掉输出
        try:
            import schwab.auth  # noqa: F401
            import schwab.client  # noqa: F401
        except Exception:  # noqa: BLE001
            pass
    parser = argparse.ArgumentParser(prog="pquant", description="PrismQuant v0.42.0 Developer Quant CLI")
    parser.add_argument("--version", action="version", version="%(prog)s 0.42.0")
    sub = parser.add_subparsers(dest="command", required=True)

    p_console = sub.add_parser("console", help="Launch PrismQuant Developer Quant CLI (REPL / Live TUI / Trilingual)")
    p_console.add_argument("--simple", action="store_true", help="Launch in Beginner Guided Mode")
    p_console.add_argument("--lang", choices=["en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es"], default=None, help="CLI display language (default: en)")
    p_console.add_argument("-c", "--exec", dest="exec_cmd", default=None, help="Execute a single CLI command non-interactively (e.g. 'params show')")

    p_paper = sub.add_parser("paper", help="运行分钟级实时模拟盘（支持美股与 7×24 加密现货）")
    p_paper.add_argument("--once", action="store_true", help="仅运行一个周期后退出")
    p_paper.add_argument("--fake-data", action="store_true", help="使用离线假行情演练一轮")
    p_paper.add_argument(
        "--capital", type=float, default=None,
        help=f"模拟盘初始虚拟本金（美元，默认读取操作台设置或 {PAPER_DEFAULT_CAPITAL_USD:,.0f}；仅对新建或重置后的模拟账本生效）",
    )
    p_paper.add_argument(
        "--strategy", choices=STRATEGY_CHOICES, default=None,
        help=f"策略模式（默认读取操作台设置或 {DEFAULT_STRATEGY_MODE}）",
    )
    p_paper.add_argument(
        "--venue",
        choices=["schwab", "ibkr", "binance", "bybit", "okx"],
        default=None,
        help="交易与行情渠道（默认读取操作台设置，初始为 schwab）",
    )
    sub.add_parser("reset-paper", help="归档旧模拟盘账本与日志，以便用新本金（默认 $10,000）干净重启模拟盘")

    p_live = sub.add_parser("live", help="运行实盘交易（需先通过 3 个月模拟验收、≤$100 上限与人工确认）")
    p_live.add_argument("--strategy", choices=STRATEGY_CHOICES, default=DEFAULT_STRATEGY_MODE)
    p_live.add_argument(
        "--venue",
        choices=["schwab", "ibkr", "binance", "bybit", "okx"],
        default=None,
        help="实盘执行渠道（默认读取操作台设置，初始为 schwab）",
    )
    p_live.add_argument("--totp", default=None, help="Authenticator 6 位动态码（金库封存时必填）")
    p_live.add_argument("--password", default=None, help="交易主密码（金库封存时与 --pqkey 二选一）")
    p_live.add_argument("--pqkey", default=None, help="恢复密钥内容或 .pqkey 文件路径")
    p_live.add_argument("--secrets-path", default=None, help="自定义加密凭据库路径（默认使用系统配置目录）")

    p_dash = sub.add_parser("dashboard", help="启动本机网页监控看板 (默认 127.0.0.1:8770)")
    p_dash.add_argument(
        "--host",
        default=None,
        help="监听地址（默认读取 PRISMQUANT_BIND_HOST 或 127.0.0.1；容器环境可传 0.0.0.0）",
    )
    p_dash.add_argument("--port", type=int, default=None)
    p_dash.add_argument("--open", action="store_true", help="端口就绪后自动打开默认浏览器")

    p_up = sub.add_parser("up", help="一键同时启动本机看板 (8770) 与模拟盘引擎（替代原批处理一键启动）")
    p_up.add_argument("--port", type=int, default=8770, help="看板监听端口（默认 8770）")
    p_up.add_argument("--no-open", action="store_true", help="启动后不自动弹出浏览器")
    p_up.add_argument("--strategy", default=None, help="覆盖模拟盘运行策略")
    p_up.add_argument("--capital", type=float, default=None, help="覆盖模拟盘虚拟本金")
    p_up.add_argument("--crypto", action="store_true", help="以加密合约 Alpha-X 模拟盘模式启动（单加密模式）")
    p_up.add_argument("--all-markets", action="store_true", help="同时守护看板 + 美股模拟盘 + 7×24 加密模拟盘（双市场并行）")
    p_up.add_argument("--handover-from", type=int, help="仅接管已有双市场服务，等待指定的 Windows 监管进程退出")
    p_up.add_argument("--no-restart", action="store_true", help="看板异常退出时不自动重启（默认最多重启 6 次）")

    p_svc = sub.add_parser("service", help="查看/停止 pquant up 拉起的本地服务（init 进程管理）")
    p_svc.add_argument("action", choices=("status", "stop", "logs"), help="status=查看状态, stop=停止全部角色, logs=查看角色日志")
    p_svc.add_argument("--name", default=None, help="logs 动作的角色名（如 dashboard / paper）")
    p_svc.add_argument("--tail", type=int, default=60, help="logs 动作显示末尾行数（默认 60）")
    p_svc.add_argument("--force", action="store_true", help="stop 时强制结束（Windows taskkill /F）")
    p_svc.add_argument("--json", action="store_true", help="以 JSON 输出")

    p_sched = sub.add_parser("scheduler", help="EDFS 事件驱动漏斗证伪调度器（status / tick / reset）")
    p_sched.add_argument("action", choices=("status", "tick", "reset"), help="status=查看状态与熔断配额, tick=单步驱动, reset=人工备注解除熔断")
    p_sched.add_argument("--policy", default=None, help="自定义 scheduler_policy.yaml 路径")
    p_sched.add_argument("--dry-run", action="store_true", help="tick 时仅定级不执行漏斗")
    p_sched.add_argument("--note", default="", help="reset 解熔断时必填的人工审计备注")
    p_sched.add_argument("--json", action="store_true", help="以 JSON 输出")

    p_soak = sub.add_parser("soak", help="纸交易 soak 证据收集与评估（实盘上线门禁）")
    p_soak.add_argument("action", choices=("collect", "status"), help="collect=记录当日证据, status=评估累计证据")
    p_soak.add_argument("--ledger", default=None, help="collect 时从纸交易账本 JSON 自动收集")
    p_soak.add_argument("--from-json", default=None, help="collect 时从自定义 JSON 快照收集")
    p_soak.add_argument("--equity", type=float, default=None, help="collect 时直接指定权益")
    p_soak.add_argument("--trades", type=int, default=0, help="collect 时当日成交笔数")
    p_soak.add_argument("--positions", type=int, default=0, help="collect 时当日持仓数")
    p_soak.add_argument("--drawdown-pct", type=float, default=0.0, help="collect 时当日最大回撤（百分比）")
    p_soak.add_argument("--kill-events", type=int, default=0, help="collect 时当日 kill 事件数")
    p_soak.add_argument("--date", default=None, help="记录日期（默认 UTC 今天）")
    p_soak.add_argument("--min-days", type=int, default=30, help="status 时要求的最少天数")
    p_soak.add_argument("--json", action="store_true", help="以 JSON 输出")

    p_gl = sub.add_parser("go-live", help="实盘上线门禁检查（密钥/风控/对账/演练/soak）")
    p_gl.add_argument("action", nargs="?", choices=("check",), default="check", help="check=执行门禁检查（默认）")
    p_gl.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_gl.add_argument("--min-soak-days", type=int, default=30, help="soak 最少天数（默认 30）")
    p_gl.add_argument("--config-path", default=None, help="自定义 runtime_config 路径")
    p_gl.add_argument("--secrets-path", default=None, help="自定义加密凭据库路径")
    p_gl.add_argument("--out", default=None, help="证据 JSON 输出路径")

    sub.add_parser("status", help="查看当前系统状态摘要")
    p_kill = sub.add_parser("kill", help="立即激活紧急停止开关 (KILL_SWITCH)")
    p_kill.add_argument("--secrets-path", default=None, help="自定义加密凭据库路径（默认使用系统配置目录）")
    p_kill.add_argument("--kill-path", default=None, help="自定义 KILL_SWITCH 文件路径（默认使用系统运行目录）")
    p_kill.add_argument("--config-path", default=None, help="自定义 runtime_config 路径（默认使用系统配置目录）")

    p_resume = sub.add_parser("resume", help="解除紧急停止开关")
    p_resume.add_argument("--totp", default=None, help="Authenticator 6 位动态码（金库已注册且紧急锁定时必填）")
    p_resume.add_argument("--password", default=None, help="交易主密码（金库已注册且紧急锁定时与 --pqkey 二选一）")
    p_resume.add_argument("--pqkey", default=None, help="恢复密钥内容或 .pqkey 文件路径")
    p_resume.add_argument("--secrets-path", default=None, help="自定义加密凭据库路径（默认使用系统配置目录）")
    p_resume.add_argument("--kill-path", default=None, help="自定义 KILL_SWITCH 文件路径（默认使用系统运行目录）")
    p_bt = sub.add_parser("backtest", help="只读回测（支持纯数学 CTA / H1-H35 审计 / 传统分钟线）")
    p_bt.add_argument(
        "--mode",
        choices=list(AUDIT_REGISTRY.keys()) + ["intraday", "cta"],
        default="h35",
    )
    p_bt.add_argument("--market", choices=["crypto", "tradfi", "tradfi_50"], default="crypto", help="CTA 回测市场池（仅 --mode cta）")
    p_bt.add_argument("--interval", default="15m", help="K 线周期，如 15m/1h/4h（仅 --mode cta）")
    p_bt.add_argument("--limit", type=int, default=1500, help="样本 K 线深度（仅 --mode cta）")
    p_bt.add_argument("--fast", action="store_true", help="轻量模式：跳过 BTC/非BTC 对照基准等报告增强项（仅 --mode cta）")
    p_bt.add_argument("--no-cache", action="store_true", help="禁用回测结果缓存（仅 --mode cta，默认开启）")
    p_validate = sub.add_parser("validate-paper", help="检验是否满足 3 个月（90 日历天 / 60 交易日）模拟盘验收标准")
    source = p_validate.add_mutually_exclusive_group()
    source.add_argument("--strategy", choices=STRATEGY_CHOICES)
    source.add_argument("--terminal", action="store_true", help="单独验收手动交易终端的嘉信或币安现货模拟账户")
    p_validate.add_argument("--venue", choices=["schwab", "ibkr", "binance", "bybit", "okx"])
    sub.add_parser("connect", help="重新授权嘉信 OAuth（打开浏览器完成登录）")
    sub.add_parser("smoke", help="只读查询一次 SPY 报价检查令牌是否有效")
    sub.add_parser("health", help="上线前只读体检（嘉信、DeepSeek、新闻、交易时间）")

    p_opt = sub.add_parser("collect-options", help="只读采集嘉信实时期权链快照并计算波动率曲面与限定风险价差")
    p_opt.add_argument("--symbols", nargs="+", default=None, help="标的列表（默认 SPY/QQQ/IWM 及核心科技股）")
    p_opt.add_argument("--strikes", type=int, default=24, help="每个到期日采集行权价数量")

    p_leaps = sub.add_parser("scan-leaps", help="只读扫描嘉信实时深度实值 LEAPS 看涨替代合约（120-365 DTE, 0.80 Delta, 零融资）")
    p_leaps.add_argument("--symbols", nargs="+", default=["SPY", "QQQ", "IWM"], help="扫描标的列表")

    p_8k = sub.add_parser("scan-8k", help="只读扫描 SEC EDGAR 最新 8-K 重大公告（可选 DeepSeek 结构化解读）")
    p_8k.add_argument("--symbols", nargs="+", default=["SPY", "MU", "NVDA", "GOOGL", "AVGO"], help="美股代码列表")
    p_8k.add_argument("--deepseek", action="store_true", help="调用 DeepSeek 生成结构化风险灯与指引评估（消耗极少额度）")

    p_popt = sub.add_parser("paper-options", help="运行一次限定风险期权模拟盘检查（零融资、绝不实盘下单）")
    p_popt.add_argument("--symbol", default="SPY", help="期权标的（默认 SPY）")
    p_popt.add_argument("--capital", type=float, default=2000.0, help="模拟盘初始自有现金（美元，默认 2000）")

    p_radar = sub.add_parser("risk-radar", help="只读实盘持仓风控雷达（零下单、零账号落盘、实时波动率曲面 + 去集中度情景）")
    p_radar.add_argument("--deepseek", action="store_true", help="对前 5 大持仓最新 8-K 调用 DeepSeek 生成中文风险摘要（默认不消耗额度）")
    p_radar.add_argument("--no-8k", action="store_true", help="跳过 SEC EDGAR 8-K 抓取（仅查嘉信持仓与期权曲面）")
    p_radar.add_argument("--json", action="store_true", help="输出原始脱敏 JSON（默认输出中文诊断报告）")

    p_h19 = sub.add_parser("h19-watchlist", help="生成 H19 四柱学术因子月度选股观察清单（只读、绝不碰 holdout/、绝不下单）")
    p_h19.add_argument("--source", choices=["live", "pre2025"], default="live", help="数据源：live（嘉信最新日线+SEC实时财报）或 pre2025（2024-12-31 封口基线）")
    p_h19.add_argument("--top", type=int, default=20, help="输出前 K 只标的（默认 20）")
    p_h19.add_argument("--symbols", nargs="+", default=None, help="自定义候选美股代码列表（仅 live 模式生效）")
    p_h19.add_argument("--json", action="store_true", help="输出原始 JSON（默认输出中文表格）")

    p_evo = sub.add_parser("evolve-report", help="生成模拟盘交易实测复盘与进化归因诊断报告（只读、不改参数）")
    p_evo.add_argument("--json", action="store_true", help="输出原始 JSON（默认输出中文诊断报告）")

    p_cp = sub.add_parser("crypto-paper", help="启动 PrismCore Alpha-X 7×24 加密永续合约独立模拟进化引擎")
    p_cp.add_argument("--venue", choices=["binance", "bybit", "okx"], default=None, help="目标加密交易所（默认读取当前配置）")
    p_cp.add_argument("--capital", type=float, default=None, help="初始模拟本金 USDT（默认读取用户配置，无配置默认 10000.0）")
    p_cp.add_argument("--profile", choices=["standard", "micro_challenge"], default=None, help="风控配置画像（默认读取用户配置，无配置默认 standard）")
    p_cp.add_argument("--interval", type=int, default=30, help="扫描与盯市周期秒数（默认 30 秒）")
    p_cp.add_argument("--once", action="store_true", help="仅执行一个完整周期后退出")

    p_perp = sub.add_parser("perp", help="加密衍生品 Alpha-X 工具（status / scan / alpha-x / drift / carry / pit / audit）")
    p_perp.add_argument("action", choices=["status", "scan", "alpha-x", "drift", "carry", "pit", "audit"], help="status 只读查看合约模拟盘，alpha-x 会执行一轮")
    p_perp.add_argument("--pool", default="", help="scan 子池（crypto_major / tradfi_perps / binance_alpha）")
    p_perp.add_argument("--symbol", default="BTCUSDT", help="audit 目标合约（默认 BTCUSDT）")
    p_perp.add_argument("--refresh", action="store_true", help="drift 强制重算而非读本地缓存")
    p_perp.add_argument("--json", action="store_true", help="输出原始 JSON")

    p_pred = sub.add_parser("predict", help="预测市场三支柱工具（scan / arb / deribit / gates / ledger）")
    p_pred.add_argument("action", choices=["scan", "arb", "deribit", "gates", "ledger"], help="子命令：scan / arb / deribit / gates / ledger")
    p_pred.add_argument("--refresh", action="store_true", help="arb / deribit 强制实时扫描而非读本地缓存")
    p_pred.add_argument("--llm", action="store_true", help="scan 启用 LLM大模型辅助校准")
    p_pred.add_argument("--json", action="store_true", help="输出原始 JSON")

    p_surv = sub.add_parser("survival", help="生存优先 · 容错边际评分与前向静默观察期管理")
    p_surv.add_argument("action", nargs="?", choices=["status", "observe", "clear"], default="status", help="status=查看容错评分 | observe=开启静默观察期 | clear=清除")
    p_surv.add_argument("--days", type=int, default=14, help="observe 静默观察天数（1-90，默认 14）")
    p_surv.add_argument("--json", action="store_true", help="输出原始 JSON")

    p_vault = sub.add_parser("vault", help="管理零信任实盘安全金库（状态查看 / 立即封存清零 / 销毁重置）")
    p_vault.add_argument(
        "--action",
        choices=["status", "seal", "wipe"],
        default="status",
        help="金库操作：status（查看状态）、seal（立即封存并清零内存密钥）、wipe（销毁金库并重置）",
    )
    p_vault.add_argument(
        "--confirm",
        default="",
        help="执行 wipe 销毁重置时的确认短语（如「销毁实盘金库并重置」或「WIPE VAULT」）",
    )
    p_vault.add_argument("--pqkey", default="", help="执行 wipe 时可选传入离线恢复密钥或 .pqkey 文件路径")
    p_vault.add_argument("--password", default="", help="执行 wipe 时可选传入交易主密码（配合 --totp）")
    p_vault.add_argument("--totp", default="", help="执行 wipe 时可选传入 6 位 TOTP 验证码")

    p_mb = sub.add_parser("make-bench", help="基于本地真实 CLOB L2 快照运行 PrismMake 零未来函数 Logit A-S 因果做市回测")
    p_mb.add_argument("--size", type=float, default=10.0, help="单笔挂单份数（默认 10）")
    p_mb.add_argument("--max-inv", type=float, default=30.0, help="最大单边库存份数（默认 30）")

    p_mcp = sub.add_parser("mcp", help="启动 PrismQuant 标准 Model Context Protocol (MCP stdio JSON-RPC 2.0) 工具服务器")
    p_mcp.add_argument("--allow-paper-write", action="store_true", help="授权 Tier-1 参数热调与插件启停（默认仅 Tier-0 只读；Tier-2 实盘始终仅允许提案或急停）")
    p_mcp.add_argument("--actor", default="agent:mcp", help="写入 HMAC 审计链的 Agent 标识名")

    p_comp = sub.add_parser("compute", help="软硬件协同加速与 CPU/GPU 显存节流阀体检/压测")
    p_comp.add_argument("action", choices=["status", "bench"], help="status=查看本机硬件配额与显存守卫 | bench=运行节流加速基准")
    p_comp.add_argument("--json", action="store_true", help="输出原始 JSON")

    p_plug = sub.add_parser("plugin", help="Microkernel Harness 插件管理（列表/启停/脚手架/权限审计）")
    p_plug.add_argument("action", choices=["list", "enable", "disable", "scaffold", "audit", "sandbox"], help="插件操作")
    p_plug.add_argument("target", nargs="?", default="", help="插件 ID（enable/disable）或名称（scaffold）")
    p_plug.add_argument(
        "--kind",
        choices=["data_feed", "venue_adapter", "compute_backend", "strategy_operator", "risk_hook", "agent_channel"],
        default="strategy_operator",
        help="scaffold 生成的插件类型",
    )
    p_plug.add_argument("--json", action="store_true", help="输出原始 JSON")
    p_plug.add_argument("--path", default="", help="sandbox: 插件目录（须含 plugin.json 与 plugin.py）")
    p_plug.add_argument("--permissions", default="", help="sandbox: 逗号分隔的授权（必须是 plugin.json 声明的子集）")
    p_plug.add_argument("--method", default="health", help="sandbox: health | evaluate_risk | compute_signal")
    p_plug.add_argument("--payload", default="{}", help="sandbox: 方法入参 JSON（对象）")
    p_plug.add_argument("--timeout", type=float, default=5.0, help="sandbox: 单次调用超时秒数")

    p_agent = sub.add_parser("agent", help="一键导出 13 款主流 LLM大模型 Agent 的 MCP 配置与通用 SKILL.md")
    p_agent.add_argument("action", choices=["init"], help="init=导出 MCP 配置与 SKILL.md")
    p_agent.add_argument(
        "--client",
        choices=[
            "all",
            "antigravity",
            "claude-code",
            "cursor",
            "codex",
            "opencode",
            "openclaw",
            "hermes",
            "pi",
            "deepseek-harness",
            "zcode",
            "workbuddy",
            "qoder",
            "kimi-code",
        ],
        default="all",
        help="目标 Agent 客户端（默认全部导出）",
    )
    p_agent.add_argument("--allow-paper-write", action="store_true", help="生成的配置是否附带 --allow-paper-write")
    p_agent.add_argument("--out-dir", default="", help="自定义导出目录（默认 .prismquant/agents）")

    p_net = sub.add_parser("net", help="低延迟网络与云端同机房测速工具")
    p_net.add_argument("action", choices=["bench"], help="bench=实测各交易所 WS 端点 TCP/TLS RTT 与机房选址建议")
    p_net.add_argument("--venue", choices=["all", "binance", "bybit", "okx"], default="all")
    p_net.add_argument("--samples", type=int, default=3, help="每个交易所采样次数（默认 3）")
    p_net.add_argument("--json", action="store_true", help="输出原始 JSON")
    p_doc = sub.add_parser(
        "channel-doctor",
        help="渠道连通性自检：逐域名对比直连/代理可达性（币安/嘉信/Yahoo/Bybit/OKX），定位被墙、451 与代理残留",
    )
    p_doc.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_doc.add_argument("--timeout", type=float, default=3.0, help="单次探测超时秒数（默认 3）")
    p_doc.add_argument("--proxy", default="", help="显式代理 URL（默认自动读取系统/运行时配置）")
    p_doc.add_argument("--no-proxy", action="store_true", help="只测直连，不测代理")
    p_doc.add_argument("--host", action="append", default=[], help="自定义目标 host[:port]，可重复")
    p_ap = sub.add_parser("autopilot", help="查看全站全自动调度中心作业清单与实时状态")
    p_ap.add_argument("--json", action="store_true", help="输出原始 JSON 状态")

    p_ver = sub.add_parser("verify-release", help="校验发布清单的 Ed25519 签名与产物 SHA256（防供应链替换）")
    p_ver.add_argument("--manifest", required=True, help="release_manifest.json 路径")
    p_ver.add_argument("--signature", required=True, help="release_manifest.sig 路径（base64 签名）")
    p_ver.add_argument("--keys", default="", help="受信任公钥 JSON（默认使用内置 release_keys.json）")
    p_ver.add_argument("--artifacts-dir", default="", help="若提供，同时校验产物文件 SHA256 与清单一致")
    p_ver.add_argument("--json", action="store_true", help="输出原始 JSON")

    p_ra = sub.add_parser(
        "release-audit",
        help="发布前脱敏审计：扫描仓库/wheel 是否混入专有数据、训练记录、模型/策略指纹与密钥",
    )
    p_ra.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_ra.add_argument("--wheel", default="", help="可选 wheel 路径；默认自动查找 dist/*.whl")
    p_ra.add_argument("--root", default="", help="仓库根目录；默认当前工作目录")

    p_ev = sub.add_parser(
        "evidence",
        help="生成或导出 Evidence & Falsification Ledger（0/35 证伪账本 JSON / 交互式 HTML / 矢量 SVG 卡片）",
    )
    p_ev.add_argument("--json", action="store_true", help="输出结构化 JSON 摘要")
    p_ev.add_argument("--html", default="", help="导出独立零依赖交互式 HTML 账本路径")
    p_ev.add_argument("--svg", default="", help="导出 1200x640 矢量 SVG 概览卡片路径")
    p_ev.add_argument("--root", default="", help="仓库根目录；默认自动定位仓库根")

    p_data = sub.add_parser(
        "data",
        help="数据 onboarding：一键演示数据仓（--demo）/ 真实行情同步 / 覆盖状态",
    )
    p_data.add_argument("action", choices=["init", "sync", "status"], help="init=写入演示数据；sync=同步真实行情；status=查看覆盖状态")
    p_data.add_argument("--demo", action="store_true", help="init: 写入确定性演示数据（合成，不可作为实盘依据）")
    p_data.add_argument("--market", choices=["crypto", "tradfi", "all"], default="crypto", help="市场（默认 crypto；all=两个市场都处理）")
    p_data.add_argument("--symbols", default="", help="逗号分隔标的；默认使用内置列表")
    p_data.add_argument("--interval", default="15m", help="K 线周期（默认 15m）")
    p_data.add_argument("--bars", type=int, default=1200, help="init: 每个标的数据根数（默认 1200）")
    p_data.add_argument("--limit", type=int, default=1000, help="sync: 每个标的拉取根数（默认 1000）")
    p_data.add_argument("--venue", default="", help="sync: 指定交易所/券商渠道（默认 auto）")
    p_data.add_argument("--db", default="", help="自定义富数据仓 DuckDB 路径")
    p_data.add_argument("--force", action="store_true", help="init: 覆盖已存在的真实数据（默认跳过保护）")
    p_data.add_argument("--json", action="store_true", help="输出结构化 JSON")
    args = parser.parse_args(argv)
    cmd = args.command

    if cmd == "console":
        from quant_system.cli.console import run_cli_console

        return run_cli_console(
            simple_mode=bool(args.simple),
            exec_command=args.exec_cmd,
            initial_lang=args.lang,
        )
    if cmd == "paper":
        return run(
            "paper",
            once=args.once,
            fake_data=args.fake_data,
            strategy=args.strategy,
            capital_usd=args.capital,
            venue=args.venue,
        )
    if cmd == "reset-paper":
        import shutil
        from datetime import datetime
        from quant_system.paths import (
            ALPHA_STATE_PATH,
            LOGS_DIR,
            PAPER_LEDGER_PATH,
            RUNTIME,
            STATUS_PATH,
            SWING_STATE_PATH,
        )
        from quant_system.runtime_config import load_runtime_config

        rt_cfg = load_runtime_config()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        arch_dir = RUNTIME / "paper_archive" / stamp
        moved = []
        if rt_cfg.market_track == "crypto_spot":
            c_root = PAPER_LEDGER_PATH.parents[1] / f"crypto_{rt_cfg.venue}"
            targets = (
                c_root / "paper" / "ledger.json",
                c_root / "status.json",
                c_root / "swing_state.json",
                c_root / "alpha_state.json",
            )
            eff_logs = c_root / "logs"
        else:
            targets = (PAPER_LEDGER_PATH, STATUS_PATH, SWING_STATE_PATH, ALPHA_STATE_PATH, PAPER_VALIDATION_PATH)
            eff_logs = LOGS_DIR
        for src in targets:
            if src.is_file():
                arch_dir.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(arch_dir / src.name))
                moved.append(src.name)
        if eff_logs.is_dir():
            for log_f in sorted(eff_logs.glob("*.jsonl")):
                (arch_dir / "logs").mkdir(parents=True, exist_ok=True)
                shutil.move(str(log_f), str(arch_dir / "logs" / log_f.name))
                moved.append(f"logs/{log_f.name}")
        if moved:
            print(f"已将旧模拟盘文件归档至 {arch_dir}：{', '.join(moved)}")
        else:
            print("当前没有需要清理的旧模拟盘文件。")
        print(f"下次启动模拟盘将按设定虚拟本金 ${rt_cfg.paper_capital_usd:,.0f} 重新开始。")
        return 0
    if cmd == "live":
        from quant_system.config import settings_for_strategy
        from quant_system.secrets_store import default_secrets_path, get_vault_for_secrets_path

        live_cfg = settings_for_strategy(args.strategy, mode="live")
        from quant_system.engine.runner import _live_admission, auto_execution_snapshot
        from quant_system.engine.paper_validation import verified_paper_report

        snapshot = auto_execution_snapshot(args.venue, args.strategy)
        if snapshot is None:
            print("拒绝启动实盘，当前渠道、产品、策略或额度缺少有效的自动执行授权，或已启用演练。")
            return 2
        venue = snapshot[0].venue
        print(f"自动实盘渠道 {venue}，策略 {args.strategy}，资金上限 ${min(live_cfg.capital_usd, snapshot[1]):.2f}")
        report = verified_paper_report(venue, args.strategy)
        ok, msg = check_live_gate(settings=live_cfg, venue=venue)
        print(msg)
        if not ok:
            return 2

        raw_sec = getattr(args, "secrets_path", None)
        sec_path = Path(raw_sec) if raw_sec else default_secrets_path()
        vault = get_vault_for_secrets_path(sec_path)
        if not vault.is_enrolled():
            print("拒绝启动实盘：尚未初始化零信任安全金库与 MFA。请先在网页监控看板或配置中初始化安全金库并绑定 Authenticator。")
            return 2

        vault_st = vault.status()
        if vault_st.get("sealed"):
            audit = _resolve_audit_chain(secrets_path=Path(raw_sec) if raw_sec else None)
            cfg_path = _resolve_runtime_config_path(secrets_path=Path(raw_sec) if raw_sec else None)
            rc, auth_method = _unseal_vault_with_args(
                vault=vault,
                args=args,
                secrets_path=sec_path,
                kill_path=None,
                cfg_path=cfg_path,
                audit=audit,
                source="cli_live",
                is_emergency_recovery=bool(vault_st.get("emergency_locked")),
                denied_event="LIVE_START_UNSEAL_DENIED",
                context_label="实盘金库解封",
            )
            if rc != 0:
                return rc
            audit.record("VAULT_UNSEALED", "INFO", {"source": "cli_live", "auth_method": auth_method})

        if auto_execution_snapshot(venue, args.strategy) != snapshot:
            print("确认期间自动实盘授权已变化，拒绝启动。")
            return 2
        handle = _live_admission.set((venue, args.strategy, sec_path, report, snapshot))
        try:
            return run("live", once=False, fake_data=False, strategy=args.strategy, venue=venue)
        finally:
            _live_admission.reset(handle)
    if cmd == "dashboard":
        from quant_system.runtime_config import load_runtime_config

        eff_port = int(args.port if args.port is not None else load_runtime_config().dashboard_port)
        eff_host = str(args.host or os.environ.get("PRISMQUANT_BIND_HOST") or "127.0.0.1").strip() or "127.0.0.1"
        inst_lock = acquire_single_instance_lock("dashboard", port=eff_port)
        if not inst_lock.acquired:
            print(f"[PrismQuant] 检测到已有活跃的 dashboard 实例正在占用端口 {eff_port}，本次启动已优雅退出。")
            return 0
        with inst_lock:
            return serve(
                port=eff_port,
                host=eff_host,
                allow_non_loopback=(eff_host == "0.0.0.0"),
                open_browser=args.open,
            )
    if cmd == "status":
        from quant_system.cli.telemetry_cmds import _perp_paper
        from quant_system.runtime_config import load_runtime_config

        payload = build_status_payload()
        cfg = load_runtime_config()
        if cfg.market_track == "crypto_spot" and cfg.venue == payload.get("system", {}).get("venue"):
            payload["perp_paper"] = _perp_paper(cfg, payload.get("kill_switch") is True)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if cmd == "kill":
        from quant_system.secrets_store import default_secrets_path, get_vault_for_secrets_path

        kill_path = Path(args.kill_path) if getattr(args, "kill_path", None) else None
        raw_sec = getattr(args, "secrets_path", None)
        sec_path = Path(raw_sec) if raw_sec else default_secrets_path()
        raw_cfg = getattr(args, "config_path", None)
        cfg_path = _resolve_runtime_config_path(
            config_path=Path(raw_cfg) if raw_cfg else None,
            kill_path=kill_path,
            secrets_path=Path(raw_sec) if raw_sec else None,
        )

        path = enable_kill_switch("命令行手动触发紧急停止", path=kill_path)
        vault = get_vault_for_secrets_path(sec_path)
        vault_sealed = False
        if vault.is_enrolled():
            vault.seal_and_zeroize(emergency=True, reason="cli_kill")
            vault_sealed = True

        _downgrade_runtime_to_paper(cfg_path)

        audit = _resolve_audit_chain(
            kill_path=kill_path,
            secrets_path=Path(raw_sec) if raw_sec else None,
        )
        audit.record(
            "KILL_SWITCH_ACTIVATED",
            "CRITICAL",
            {"source": "cli_kill", "vault_emergency_sealed": vault_sealed},
        )
        print(f"紧急停止已激活：{path}")
        return 0
    if cmd == "resume":
        from quant_system.engine.runner import is_kill_switch_active
        from quant_system.secrets_store import default_secrets_path, get_vault_for_secrets_path

        kill_path = Path(args.kill_path) if getattr(args, "kill_path", None) else None
        raw_sec = getattr(args, "secrets_path", None)
        sec_path = Path(raw_sec) if raw_sec else default_secrets_path()
        vault = get_vault_for_secrets_path(sec_path)
        vault_st = vault.status()

        if vault.is_enrolled() and (vault_st.get("emergency_locked") or is_kill_switch_active(kill_path)):
            audit = _resolve_audit_chain(
                kill_path=kill_path,
                secrets_path=Path(raw_sec) if raw_sec else None,
            )
            cfg_path = _resolve_runtime_config_path(
                kill_path=kill_path,
                secrets_path=Path(raw_sec) if raw_sec else None,
            )
            rc, auth_method = _unseal_vault_with_args(
                vault=vault,
                args=args,
                secrets_path=sec_path,
                kill_path=kill_path,
                cfg_path=cfg_path,
                audit=audit,
                source="cli_resume",
                is_emergency_recovery=True,
                denied_event="KILL_SWITCH_RESUME_DENIED",
                context_label="急停恢复",
            )
            if rc != 0:
                return rc
            removed = disable_kill_switch(kill_path)
            audit.record(
                "KILL_SWITCH_RESUMED",
                "INFO",
                {"source": "cli_resume", "auth_method": auth_method, "removed": removed},
            )
            print("已通过双因子认证并解除紧急停止开关。")
            return 0

        removed = disable_kill_switch(kill_path)
        print("已解除紧急停止开关。" if removed else "当前未处于紧急停止状态。")
        return 0
    if cmd == "backtest":
        if args.mode == "cta":
            from quant_system.backtest.runner import run_cta_backtest

            res = run_cta_backtest(
                market=getattr(args, "market", "crypto"),
                interval=getattr(args, "interval", "15m"),
                limit=int(getattr(args, "limit", 1500) or 1500),
                fast=bool(getattr(args, "fast", False)),
                use_cache=not bool(getattr(args, "no_cache", False)),
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("status") == "completed" else 1
        if args.mode in AUDIT_REGISTRY:
            from quant_system.research_os.evidence_ledger import run_archived_audit

            return _print_audit(args.mode.upper(), run_archived_audit(args.mode))
        from quant_system.backtest.runner import run_backtest

        res = run_backtest()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if cmd == "validate-paper":
        from quant_system.engine.paper_validation import MANUAL_STRATEGY
        from quant_system.runtime_config import load_runtime_config

        if args.terminal:
            if args.venue not in (None, "schwab", "binance"):
                return 2
            res = validate_paper(venue=args.venue or "schwab", strategy_mode=MANUAL_STRATEGY)
        else:
            cfg = load_runtime_config()
            res = validate_paper(venue=args.venue or cfg.venue or "schwab", strategy_mode=args.strategy or cfg.strategy_mode)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("pass") else 1
    if cmd == "connect":
        from quant_system.tools.connect_schwab import main as connect_main

        return connect_main()
    if cmd == "up":
        from quant_system.ops.init_supervisor import prepare_handover, run_up

        eff_port = int(args.port or 8770)
        handover = None
        if getattr(args, "handover_from", None) is not None:
            if not args.all_markets or not args.no_open or args.crypto or args.strategy or args.capital is not None:
                raise RuntimeError("交接仅支持 --no-open --all-markets 且不能更改策略或本金")
            handover = prepare_handover(args.handover_from, eff_port)
        inst_lock = acquire_single_instance_lock("up", port=eff_port)
        if not inst_lock.acquired:
            print(f"[PrismQuant] 检测到已有活跃的 up 实例正在托管端口 {eff_port}，本次启动已优雅退出（防重复堆叠）。")
            return 0
        with inst_lock:
            return run_up(
                port=eff_port,
                no_open=bool(getattr(args, "no_open", False)),
                strategy=getattr(args, "strategy", None),
                capital=getattr(args, "capital", None),
                crypto=bool(getattr(args, "crypto", False)),
                all_markets=bool(getattr(args, "all_markets", False)),
                no_restart=bool(getattr(args, "no_restart", False)),
                handover=handover,
            )
    if cmd == "service":
        from quant_system.ops.init_supervisor import cli_service

        return cli_service(args)
    if cmd == "soak":
        from quant_system.ops.soak import (
            build_record,
            collect_from_ledger,
            evaluate_soak,
            load_records,
            record_from_payload,
            status_text,
            write_record,
        )

        if args.action == "status":
            verdict = evaluate_soak(load_records(app_dir=Path.cwd()), min_days=int(args.min_days))
            print(json.dumps(verdict, ensure_ascii=False, indent=2) if args.json else status_text(verdict))
            return 0 if verdict["ok"] else 1
        if args.ledger:
            record = collect_from_ledger(Path(args.ledger))
        elif args.from_json:
            record = record_from_payload(
                json.loads(Path(args.from_json).read_text(encoding="utf-8")),
                trading_date=args.date,
            )
        elif args.equity is not None:
            record = build_record(
                trading_date=args.date,
                equity=float(args.equity),
                positions=int(args.positions),
                trades=int(args.trades),
                kill_events=int(args.kill_events),
                max_drawdown_pct=float(args.drawdown_pct),
                source="cli",
            )
        else:
            print("soak collect 需要 --ledger、--from-json 或 --equity 之一")
            return 2
        path = write_record(record)
        if args.json:
            print(json.dumps({"ok": True, "path": str(path), "record": record.as_dict()}, ensure_ascii=False, indent=2))
        else:
            print(f"soak record written: {path}")
        return 0
    if cmd == "go-live":
        from quant_system.ops.go_live import format_report_text, run_go_live_check

        evidence = run_go_live_check(
            app_dir=Path.cwd(),
            runtime_config_path=args.config_path,
            secrets_path=args.secrets_path,
            min_soak_days=int(args.min_soak_days),
            output_path=args.out,
        )
        print(json.dumps(evidence, ensure_ascii=False, indent=2) if args.json else format_report_text(evidence))
        return 0 if evidence["ok"] else 1
    if cmd == "smoke":
        return cmd_smoke()
    if cmd == "health":
        return cmd_health()
    if cmd == "collect-options":
        from quant_system.options.schwab_chain import DEFAULT_OPTION_WATCHLIST, collect_live_option_snapshots

        syms = args.symbols or list(DEFAULT_OPTION_WATCHLIST)
        snaps = collect_live_option_snapshots(syms, strike_count=args.strikes)
        print(json.dumps(snaps, ensure_ascii=False, indent=2))
        return 0
    if cmd == "scan-leaps":
        from dataclasses import asdict
        from quant_system.broker import schwab_oauth
        from quant_system.options.schwab_chain import parse_schwab_chain, scan_leaps_calls, summarize_surface

        out = []
        for sym in args.symbols:
            s = str(sym).strip().upper()
            resp = None
            err_msg = None
            for attempt in range(2):
                try:
                    resp = schwab_oauth.client().get_option_chain(s, strike_count=30)
                    err_msg = None
                    break
                except Exception as exc:  # noqa: BLE001
                    err_msg = type(exc).__name__
                    if attempt == 0:
                        schwab_oauth.reset_client()
                        continue
            if err_msg is not None or resp is None:
                out.append({"symbol": s, "error": f"连接失败: {err_msg or 'unknown'}"})
                continue
            if int(getattr(resp, "status_code", 0)) != 200:
                out.append({"symbol": s, "error": f"HTTP {getattr(resp, 'status_code', '?')}"})
                continue
            df = parse_schwab_chain(resp.json())
            surf = summarize_surface(df)
            cands = scan_leaps_calls(df, min_dte=120, max_dte=365, target_delta=0.80)
            out.append({
                "symbol": s,
                "spot": surf.underlying_price,
                "term_ratio_30_90": surf.term_ratio_30_90,
                "leaps_candidates": [asdict(c) for c in cands[:3]],
            })
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if cmd == "scan-8k":
        from quant_system.altdata.sec_8k_reader import scan_8k_events

        res = scan_8k_events(args.symbols, use_deepseek=bool(args.deepseek))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if cmd == "paper-options":
        from quant_system.options.paper_options import OptionsPaperBroker
        from quant_system.options.schwab_chain import (
            collect_live_option_snapshots,
            summarize_surface,
        )
        from quant_system.paths import PAPER_DIR

        snaps = collect_live_option_snapshots([args.symbol], strike_count=24)
        s0 = snaps[0] if snaps else {}
        ledger = PAPER_DIR / "options_ledger.json"
        broker = OptionsPaperBroker(ledger, initial_cash_usd=float(args.capital))
        term = s0.get("term_ratio_30_90")
        top_sp = s0.get("top_spread")
        action = "观望（期限结构倒挂/数据不足）"
        if not broker.open_spreads and term is not None and term < 1.0 and top_sp:
            max_risk = float(broker.free_cash_usd) * 0.25
            if float(top_sp["max_loss_usd"]) <= max_risk:
                sp = broker.open_put_credit_spread(
                    symbol=top_sp["symbol"],
                    expiration=top_sp["expiration"],
                    short_strike=float(top_sp["short_strike"]),
                    long_strike=float(top_sp["long_strike"]),
                    qty=1,
                    net_credit_per_share=float(top_sp["net_credit_nat"]),
                )
                broker.save()
                action = f"模拟开仓 1 张限定风险看跌信用价差 {sp.short_strike}/{sp.long_strike} ({sp.expiration})"
            else:
                action = f"观望（单张最大亏损 ${top_sp['max_loss_usd']:.0f} 超出 25% 风险预算 ${max_risk:.0f}）"
        elif broker.open_spreads:
            action = f"已有 {len(broker.open_spreads)} 笔未平仓模拟价差，维持监控"
        out = {
            "symbol": args.symbol.upper(),
            "term_ratio_30_90": term,
            "iv_30d": s0.get("iv_30d"),
            "skew_25d": s0.get("skew_25d"),
            "action": action,
            "free_cash_usd": broker.free_cash_usd,
            "locked_collateral_usd": broker.locked_collateral_usd,
            "open_spreads": len(broker.open_spreads),
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if cmd == "risk-radar":
        from quant_system.risk_radar import build_risk_radar_report, format_risk_radar_summary

        report = build_risk_radar_report(include_8k=not args.no_8k, use_deepseek=bool(args.deepseek))
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(format_risk_radar_summary(report))
        return 0
    if cmd == "h19-watchlist":
        from quant_system.paths import RISK_RADAR_PATH
        from quant_system.strategy.h19_watchlist import (
            format_h19_watchlist_summary,
            generate_h19_watchlist_live,
            generate_h19_watchlist_pre2025,
        )

        if args.source == "pre2025":
            report = generate_h19_watchlist_pre2025(top_k=args.top)
        else:
            report = generate_h19_watchlist_live(symbols=args.symbols, top_k=args.top)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            held_syms: list[str] = []
            if RISK_RADAR_PATH.is_file():
                try:
                    rd = json.loads(RISK_RADAR_PATH.read_text(encoding="utf-8"))
                    held_syms = [str(p.get("symbol") or "") for p in (rd.get("positions") or [])]
                except (OSError, json.JSONDecodeError):
                    held_syms = []
            print(format_h19_watchlist_summary(report, highlight_symbols=held_syms))
        return 0
    if cmd == "evolve-report":
        from quant_system.engine.evolution_report import build_evolution_report, format_evolution_summary

        report = build_evolution_report()
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(format_evolution_summary(report))
        return 0
    if cmd == "crypto-paper":
        from quant_system.prism_core.alpha_x.crypto_runner import run_crypto_paper_daemon

        return run_crypto_paper_daemon(
            venue_id=args.venue,
            capital_usd=args.capital,
            risk_profile=args.profile,
            interval_seconds=args.interval,
            once=bool(args.once),
        )
    if cmd == "vault":
        from quant_system.engine.runner import is_kill_switch_active
        from quant_system.secrets_store import (
            default_secrets_path,
            get_vault_for_secrets_path,
            purge_live_secrets_from_legacy_store,
        )
        from quant_system.security.audit_chain import TamperEvidentAuditChain
        from quant_system.security.sovereign_vault import VaultError

        vault = get_vault_for_secrets_path(default_secrets_path())
        audit = TamperEvidentAuditChain()
        vault._audit_chain = audit
        action = str(args.action or "status").strip().lower()

        if action == "status":
            out = {
                "ok": True,
                "vault": vault.status(),
                "audit_chain": audit.verify_chain(),
            }
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0

        if action == "seal":
            res = vault.seal_and_zeroize(emergency=False, reason="cli_manual_seal")
            _downgrade_runtime_to_paper(None)
            audit.record("VAULT_SEALED", "INFO", {"source": "cli", "reason": "cli_manual_seal"})
            print(json.dumps({"ok": True, **res, "vault": vault.status()}, ensure_ascii=False, indent=2))
            return 0

        if action == "wipe":
            pq_raw = str(getattr(args, "pqkey", "") or "").strip()
            rk_val = Path(pq_raw).read_text(encoding="utf-8") if (pq_raw and Path(pq_raw).is_file()) else pq_raw
            pwd_val = str(getattr(args, "password", "") or "")
            totp_val = str(getattr(args, "totp", "") or "").strip()
            has_cli_auth = bool(rk_val or pwd_val or totp_val)
            try:
                res = vault.factory_wipe_and_reset(
                    confirm_phrase=str(args.confirm or ""),
                    require_auth=has_cli_auth,
                    recovery_key=rk_val,
                    master_password=pwd_val,
                    totp_code=totp_val,
                )
            except VaultError as err:
                print(json.dumps({"ok": False, "error": str(err)}, ensure_ascii=False, indent=2))
                return 2
            purged = purge_live_secrets_from_legacy_store(default_secrets_path())
            _downgrade_runtime_to_paper(None)
            audit.record(
                "VAULT_FACTORY_WIPED",
                "WARNING",
                {
                    "source": "cli",
                    "purged_legacy_keys": purged,
                    "kill_switch_preserved": is_kill_switch_active(),
                },
            )
            print(
                json.dumps(
                    {
                        "ok": True,
                        **res,
                        "kill_switch": is_kill_switch_active(),
                        "vault": vault.status(),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
    if cmd == "make-bench":
        from quant_system.prediction.logit_market_maker import run_causal_maker_backtest

        res = run_causal_maker_backtest(
            order_size_shares=float(args.size),
            max_inventory_shares=float(args.max_inv),
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if cmd == "mcp":
        from quant_system.agent_bridge import PrismQuantMCPServer

        srv = PrismQuantMCPServer(
            allow_paper_write=bool(getattr(args, "allow_paper_write", False)),
            actor=str(getattr(args, "actor", "agent:mcp") or "agent:mcp"),
        )
        return srv.serve_stdio()
    if cmd == "compute":
        from quant_system.compute import HardwareBudgetGovernor, run_compute_benchmark

        gov = HardwareBudgetGovernor.from_runtime_config()
        if args.action == "bench":
            res = run_compute_benchmark(governor=gov)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        snap = gov.probe_hardware()
        route_b, route_r = gov.select_backend(n_elements=250_000, est_vram_mb=256.0, snapshot=snap)
        payload = {"hardware": snap.to_dict(), "sample_large_task_route": {"backend": route_b, "reason": route_r}}
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        print(
            f"PrismQuant Hardware Budget Governor\n"
            f"  CPU     : {snap.allowed_cpu_threads}/{snap.cpu_logical_cores} threads allowed (cap={snap.max_cpu_ratio*100:.0f}%, arch={snap.arch})\n"
            f"  GPU     : {snap.gpu_name or 'None'} | VRAM free {snap.vram_free_mb:.0f} / {snap.vram_total_mb:.0f} MB (guard min_free={snap.min_free_vram_mb} MB)\n"
            f"  Backends: {', '.join(snap.available_backends)} | Large-task route: {route_b} ({route_r})"
        )
        return 0
    if cmd == "plugin":
        from quant_system.harness import discover_and_load_plugins, scaffold_plugin
        from quant_system.runtime_config import load_runtime_config, save_runtime_config

        if args.action == "sandbox":
            from quant_system.harness.plugin_sandbox import run_sandbox_cli

            return run_sandbox_cli(args)
        cfg = load_runtime_config()
        if args.action == "scaffold":
            out_p = scaffold_plugin(args.target or "custom_plugin", kind=str(args.kind))
            print(f"Scaffolded plugin template: {out_p}")
            return 0
        reg = discover_and_load_plugins(runtime_config=cfg)
        if args.action == "audit":
            from quant_system.harness import plugin_security_report

            rows = plugin_security_report()
            if args.json:
                print(json.dumps({"count": len(rows), "plugins": rows}, ensure_ascii=False, indent=2))
                return 0
            print(f"PrismQuant plugin permission audit · {len(rows)} loaded plugins")
            for r in rows:
                perms = ",".join(r.get("declared_permissions") or []) or "-"
                print(
                    f"  {r['plugin_id']:28s} | {r['source']:15s} | "
                    f"trusted={str(r['trusted']).lower():5s} | permissions={perms}"
                )
            return 1 if any(r.get("undeclared_permissions") for r in rows) else 0
        if args.action == "list":
            rows = reg.list_plugins()
            if args.json:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
                return 0
            print(f"PrismQuant Microkernel Harness · {len(rows)} plugins")
            for r in rows:
                state = "ON " if r["enabled"] else "OFF"
                tag = "builtin" if r["builtin"] else "user"
                print(f"  [{state}] {r['plugin_id']:28s} | {r['kind']:18s} | {tag:7s} | {r['name']}")
            return 0
        pid = str(args.target or "").strip()
        if not pid or reg.get(pid) is None:
            print(f"Unknown plugin id: {pid}")
            return 2
        ov = dict(cfg.plugin_overrides or {})
        entry = dict(ov.get(pid) or {})
        entry["enabled"] = args.action == "enable"
        ov[pid] = entry
        cfg.plugin_overrides = ov
        save_runtime_config(cfg)
        print(f"Plugin {pid} set to enabled={entry['enabled']}")
        return 0
    if cmd == "agent":
        from quant_system.agent_bridge import export_agent_configs

        out_dir = Path(args.out_dir) if str(args.out_dir or "").strip() else None
        res = export_agent_configs(
            client=str(args.client),
            output_dir=out_dir,
            allow_paper_write=bool(args.allow_paper_write),
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if cmd == "net":
        from quant_system.cloud import benchmark_venue_latency

        venues = ("binance", "bybit", "okx") if args.venue == "all" else (str(args.venue),)
        res = benchmark_venue_latency(venues=venues, samples=int(args.samples))
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        print("PrismQuant Exchange WS TCP/TLS Latency Benchmark:")
        for v, info in res["venues"].items():
            if info.get("ok"):
                print(
                    f"  - {v:8s} ({info['host']:26s}) | TCP P50={info['tcp_rtt_p50_ms']:6.2f}ms "
                    f"(min={info['tcp_rtt_min_ms']:.2f}ms) | {info['latency_grade']}\n"
                    f"      Co-Region Hint: {info['co_region_recommendation']}"
                )
            else:
                print(f"  - {v:8s} FAILED: {info.get('error')} | Hint: {info.get('co_region_recommendation')}")
        return 0
    if cmd == "channel-doctor":
        from quant_system.net.channel_doctor import (
            format_report_text,
            parse_custom_targets,
            report_json,
            run_channel_doctor,
        )

        custom = parse_custom_targets(list(args.host or [])) if args.host else None
        include_proxy = not bool(args.no_proxy)
        report = run_channel_doctor(
            targets=custom,
            proxy_url=(str(args.proxy).strip() or None) if include_proxy else "",
            timeout=float(args.timeout),
            include_proxy=include_proxy,
        )
        print(report_json(report) if args.json else format_report_text(report))
        return 0
    if cmd == "autopilot":
        from quant_system.dashboard.autopilot_orchestrator import get_autopilot_orchestrator

        orch = get_autopilot_orchestrator(auto_start=False)
        st = orch.get_status()
        if args.json:
            print(json.dumps(st, ensure_ascii=False, indent=2))
            return 0
        print(f"PrismQuant 全自动调度中心 · 注册作业 {st['job_count']} 项（已启用 {st['enabled_count']} 项）")
        for j in st["jobs"]:
            print(f"  - [{j['group']:10s}] {j['id']:28s} | 周期 {j['interval_sec']:4d}s | {j['label_cn']}")
        return 0
    if cmd == "data":
        from quant_system.research_os import onboarding
        from quant_system.research_os.data_warehouse import DEFAULT_WAREHOUSE_PATH as _WH_PATH

        db_path = Path(args.db) if str(args.db or "").strip() else _WH_PATH
        symbols = [s.strip() for s in str(args.symbols or "").split(",") if s.strip()] or None
        markets = ["crypto", "tradfi"] if args.market == "all" else [str(args.market)]
        results = []
        if args.action == "init":
            if not args.demo:
                print("data init 需要 --demo（写入确定性演示数据）；同步真实行情请用 `pquant data sync`。")
                return 2
            for mkt in markets:
                results.append(
                    onboarding.init_demo_warehouse(
                        market=mkt,
                        interval=str(args.interval),
                        bars=int(args.bars),
                        symbols=symbols,
                        db_path=db_path,
                        force=bool(args.force),
                    )
                )
        elif args.action == "sync":
            for mkt in markets:
                results.append(
                    onboarding.sync_rich_warehouse(
                        market=mkt,
                        interval=str(args.interval),
                        limit=int(args.limit),
                        symbols=symbols,
                        venue=(str(args.venue).strip() or None),
                        db_path=db_path,
                    )
                )
        else:
            results.append(
                onboarding.warehouse_summary(
                    market=None if args.market == "all" else str(args.market),
                    interval=str(args.interval),
                    db_path=db_path,
                )
            )
        payload = results if len(results) > 1 else results[0]
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            formatter = {
                "init": onboarding.format_init_text,
                "sync": onboarding.format_sync_text,
                "status": onboarding.format_status_text,
            }[str(args.action)]
            for res in results:
                print(formatter(res))
        return 0 if all(bool(r.get("ok")) for r in results) else 1
    if cmd == "release-audit":
        from quant_system.security.release_audit import audit_repository, format_report_text, report_json

        root = Path(args.root) if str(args.root or "").strip() else Path.cwd()
        report = audit_repository(root, wheel=(str(args.wheel or "").strip() or None))
        print(report_json(report) if args.json else format_report_text(report))
        return 0 if report.get("ok") else 1
    if cmd == "evidence":
        from quant_system.research_os.evidence_ledger import (
            build_evidence_payload,
            render_evidence_html,
            render_evidence_svg_card,
        )

        root = Path(args.root) if str(args.root or "").strip() else None
        payload = build_evidence_payload(root)
        written: list[str] = []
        html_out = str(args.html or "").strip()
        if html_out:
            out_p = Path(html_out)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(render_evidence_html(payload), encoding="utf-8")
            written.append(str(out_p))
        svg_out = str(args.svg or "").strip()
        if svg_out:
            out_p = Path(svg_out)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(render_evidence_svg_card(payload), encoding="utf-8")
            written.append(str(out_p))
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            hl = payload["headline"]
            print(
                f"PrismQuant Evidence & Falsification Ledger (v{payload['version']}): "
                f"{hl['hypotheses_passed']}/{hl['hypotheses_total']} hypotheses passed "
                f"({hl['pass_rate_pct']:.1f}%), {hl['logged_trials']:,} logged trial rows, "
                f"{hl['pinned_ed25519_keys']} pinned Ed25519 key(s)."
            )
            for item in written:
                print(f"Exported: {item}")
        return 0
    if cmd == "verify-release":
        from pathlib import Path as _Path

        from quant_system.security.release_manifest import verify_release_manifest_files

        res = verify_release_manifest_files(
            manifest_path=_Path(args.manifest),
            signature_path=_Path(args.signature),
            keys_path=(_Path(args.keys) if args.keys else None),
            artifacts_dir=(_Path(args.artifacts_dir) if args.artifacts_dir else None),
        )
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif res.get("ok"):
            print(
                f"✅ 发布清单签名有效 · version={res.get('version')} · git_sha={str(res.get('git_sha'))[:12]} "
                f"· key_id={res.get('key_id')} · manifest_sha256={str(res.get('manifest_sha256'))[:16]}…"
            )
        else:
            print(f"❌ 发布清单校验失败：{res.get('reason')} {res.get('error') or ''}".strip())
        return 0 if res.get("ok") else 2
    if cmd == "scheduler":
        from quant_system.research_os.edfs import create_default_edfs_scheduler

        sched = create_default_edfs_scheduler(policy_path=args.policy)
        if args.action == "status":
            st = sched.get_status()
            if args.json:
                print(json.dumps(st, ensure_ascii=False, indent=2))
            else:
                print(
                    f"EDFS [{st['state']}] · mode={st['mode']} · idle_polling={st['allow_idle_polling']} "
                    f"· L1 today={st['daily_l1_trials']}/{st['max_daily_l1_trials']} "
                    f"· tokens={st['daily_tokens']}/{st['max_daily_tokens']} "
                    f"· cumulative_effective_N={st['cumulative_effective_n']:.2f}"
                )
            return 0
        if args.action == "tick":
            out = sched.tick(dry_run=bool(args.dry_run))
            if args.json:
                print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
            else:
                print(f"EDFS tick -> action={out.get('action')} · state={out.get('state')} · records={len(out.get('records') or [])}")
            return 0 if out.get("ok") else 2
        if args.action == "reset":
            note = str(args.note or "").strip()
            if not note:
                print("reset 需要通过 --note 提供非空人工审计备注")
                return 2
            sched.reset_breaker(operator_note=note)
            print(f"EDFS breaker reset -> state={sched.state.value} (note={note})")
            return 0
    if cmd == "perp":
        from quant_system.cli.console import QuantDeveloperConsole

        cli_c = QuantDeveloperConsole(use_rich=False)
        p_args = [args.action]
        if args.action == "scan" and args.pool:
            p_args.append(args.pool)
        elif args.action == "audit" and args.symbol:
            p_args.append(args.symbol)
        if args.refresh:
            p_args.append("--refresh")
        return cli_c._cmd_perp(p_args, bool(args.json))
    if cmd == "predict":
        from quant_system.cli.console import QuantDeveloperConsole

        cli_c = QuantDeveloperConsole(use_rich=False)
        p_args = [args.action]
        if args.refresh:
            p_args.append("--refresh")
        if args.llm:
            p_args.append("--llm")
        return cli_c._cmd_predict(p_args, bool(args.json))
    if cmd == "survival":
        from quant_system.cli.console import QuantDeveloperConsole

        cli_c = QuantDeveloperConsole(use_rich=False)
        s_args = [args.action]
        if args.action == "observe":
            s_args.append(str(args.days))
        return cli_c._cmd_survival(s_args, bool(args.json))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
