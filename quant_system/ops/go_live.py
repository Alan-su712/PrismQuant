"""Go-live readiness gate (M3).

``pquant go-live check`` is intentionally boring: it collects evidence and
refuses to green-light live trading unless every blocking prerequisite is
present. It never flips configuration itself and never places orders.

Blocking checks
---------------
1. exchange credentials present in the secrets store (binance/bybit/okx);
2. operations acknowledgement recorded (``live_manual_acknowledged_at``);
3. capital and drawdown caps no looser than the review thresholds;
4. periodic position reconciliation enabled with a sane interval;
5. kill-switch drill passes on an isolated drill path;
6. paper soak evidence meets the configured window (see ``soak.py``).

A configuration SHA256 is recorded together with the check results as
evidence under ``.runtime/quant_system/go_live_evidence/``.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.ops.soak import DEFAULT_MAX_DRAWDOWN_PCT, evaluate_soak, load_records
from quant_system.runtime_config import DEFAULT_RUNTIME_CONFIG_PATH, load_runtime_config

GO_LIVE_SCHEMA = 1
GO_LIVE_EVIDENCE_DIR = Path(".runtime") / "quant_system" / "go_live_evidence"
SUPPORTED_VENUES = ("binance", "bybit", "okx")
MAX_CAPITAL_CAP_USD = 100.0
MAX_DD_STOP_PCT = 20.0
MAX_RECONCILE_INTERVAL_S = 60.0


@dataclass(frozen=True)
class Check:
    check_id: str
    label: str
    blocking: bool
    ok: bool
    detail: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "check_id": self.check_id,
            "label": self.label,
            "blocking": bool(self.blocking),
            "ok": bool(self.ok),
            "detail": self.detail,
        }


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def config_fingerprint(config_path: Path | None = None) -> dict[str, str]:
    path = Path(config_path) if config_path else Path(DEFAULT_RUNTIME_CONFIG_PATH)
    if not path.is_file():
        return {"path": str(path), "sha256": "", "status": "missing"}
    try:
        return {"path": str(path), "sha256": _sha256_bytes(path.read_bytes()), "status": "present"}
    except OSError as exc:
        return {"path": str(path), "sha256": "", "status": f"unreadable:{exc}"}


def _credential_check(cfg: Any, secrets_path: Path | None) -> Check:
    from quant_system.secrets_store import default_vault_path, get_vault_for_path, has_secret

    # 若安全金库已初始化但仍处于封存状态，直接阻断（不强制要求未启用的第三方交易所密钥）
    try:
        vpath = default_vault_path(secrets_path) if secrets_path is not None else default_vault_path()
        vault = get_vault_for_path(vpath)
        v_st = vault.status() if vault is not None else {}
        if bool(v_st.get("enrolled", False)) and bool(v_st.get("sealed", True)):
            return Check(
                "credentials",
                "交易所凭据与金库就绪",
                True,
                False,
                "安全金库 (PrismVault) 处于封存状态，请先解封后再检查实盘凭据",
            )
    except Exception:
        pass

    # 优先核验当前配置的激活交易所；若未显式指定有效加密所，则检查是否至少有一家受支持交易所凭据齐全
    active_raw = str(getattr(cfg, "crypto_venue", "") or getattr(cfg, "venue", "") or "").strip().lower()
    target_venues = (active_raw,) if active_raw in SUPPORTED_VENUES else SUPPORTED_VENUES

    ready: list[str] = []
    missing_by_venue: dict[str, list[str]] = {}
    for venue in target_venues:
        names = [f"{venue}_api_key", f"{venue}_api_secret"]
        if venue in ("okx", "bitget", "kucoin"):
            names.append(f"{venue}_passphrase")
        missing_here: list[str] = []
        for name in names:
            try:
                ok = bool(has_secret(name, path=secrets_path))
            except (OSError, ValueError):
                ok = False
            if not ok:
                missing_here.append(name)
        if not missing_here:
            ready.append(venue)
        else:
            missing_by_venue[venue] = missing_here

    if active_raw in SUPPORTED_VENUES:
        if ready:
            return Check("credentials", "交易所凭据齐全", True, True, f"当前交易所 {ready[0]} 的 API 凭据已齐全")
        miss = ", ".join(missing_by_venue.get(active_raw, ()))
        return Check("credentials", "交易所凭据齐全", True, False, f"当前交易所 {active_raw} 缺少密钥字段：{miss}")

    if ready:
        return Check("credentials", "交易所凭据齐全", True, True, f"已就绪交易所凭据：{', '.join(ready)}")
    all_miss = sorted({m for items in missing_by_venue.values() for m in items})
    return Check(
        "credentials",
        "交易所凭据齐全",
        True,
        False,
        f"未检测到任何受支持交易所 ({'/'.join(SUPPORTED_VENUES)}) 的完整 API 凭据；缺少：{', '.join(all_miss)}",
    )


def _acknowledgement_check(cfg: Any) -> Check:
    ack = str(getattr(cfg, "live_manual_acknowledged_at", "") or "").strip()
    if not ack:
        return Check("acknowledgement", "实盘人工确认已记录", True, False, "live_manual_acknowledged_at 为空：请先完成人工确认流程")
    return Check("acknowledgement", "实盘人工确认已记录", True, True, f"确认时间：{ack}")


def _risk_caps_check(cfg: Any) -> Check:
    problems: list[str] = []
    cap = float(getattr(cfg, "futures_live_capital_cap_usd", MAX_CAPITAL_CAP_USD) or 0.0)
    dd_stop = float(getattr(cfg, "crypto_live_max_dd_stop_pct", MAX_DD_STOP_PCT) or 0.0)
    if cap > MAX_CAPITAL_CAP_USD + 1e-9:
        problems.append(f"futures_live_capital_cap_usd={cap:.2f} > {MAX_CAPITAL_CAP_USD:.2f}")
    if cap <= 0:
        problems.append("futures_live_capital_cap_usd 未设置")
    if dd_stop <= 0:
        problems.append("crypto_live_max_dd_stop_pct 未设置或 <= 0")
    if dd_stop > MAX_DD_STOP_PCT + 1e-9:
        problems.append(f"crypto_live_max_dd_stop_pct={dd_stop:.2f}% > {MAX_DD_STOP_PCT:.2f}%")
    if problems:
        return Check("risk_caps", "实盘资金与回撤上限合规", True, False, "；".join(problems))
    return Check("risk_caps", "实盘资金与回撤上限合规", True, True, f"资金上限 {cap:.2f} USD，回撤熔断 {dd_stop:.2f}%")


def _reconcile_check(cfg: Any) -> Check:
    enabled = bool(getattr(cfg, "crypto_reconcile_enabled", False))
    interval = float(getattr(cfg, "crypto_reconcile_interval_seconds", 0.0) or 0.0)
    kill_on_critical = getattr(cfg, "crypto_reconcile_kill_on_critical", False) is True
    if not enabled:
        return Check("reconciliation", "周期持仓对账已开启", True, False, "crypto_reconcile_enabled=False：实盘前必须开启周期对账")
    if interval <= 0:
        return Check("reconciliation", "周期持仓对账已开启", True, False, f"对账间隔 {interval:.0f}s 无效（必须 > 0s）")
    if interval > MAX_RECONCILE_INTERVAL_S + 1e-9:
        return Check("reconciliation", "周期持仓对账已开启", True, False, f"对账间隔 {interval:.0f}s 超过 {MAX_RECONCILE_INTERVAL_S:.0f}s")
    if not kill_on_critical:
        return Check("reconciliation", "周期持仓对账已开启", True, False, "crypto_reconcile_kill_on_critical=False：严重漂移必须联动熔断")
    return Check("reconciliation", "周期持仓对账已开启", True, True, f"对账间隔 {interval:.0f}s，熔断联动开关已配置")


def _resolve_go_live_runtime_dir(app_dir: Path | str | None = None) -> Path:
    if app_dir is None:
        from quant_system.paths import ROOT, resolve_runtime_root

        return resolve_runtime_root(ROOT)
    return Path(app_dir) / ".runtime" / "quant_system"


def _kill_switch_check(app_dir: Path | None) -> Check:
    from quant_system.engine.runner import is_kill_switch_active

    drill_dir = _resolve_go_live_runtime_dir(app_dir) / "go_live_drill"
    drill_dir.mkdir(parents=True, exist_ok=True)
    path = drill_dir / "KILL_SWITCH"
    try:
        path.write_text("go-live drill\n", encoding="utf-8")
        engaged = is_kill_switch_active(path)
        path.unlink()
        cleared = not is_kill_switch_active(path)
    except OSError as exc:
        return Check("kill_switch_drill", "KILL_SWITCH 演练", True, False, f"演练失败：{exc}")
    if engaged and cleared:
        return Check("kill_switch_drill", "KILL_SWITCH 演练", True, True, "写入后触发、删除后恢复，演练通过（未触碰实盘 KILL 文件）")
    return Check("kill_switch_drill", "KILL_SWITCH 演练", True, False, f"演练失败：engaged={engaged}, cleared={cleared}")


def _soak_check(app_dir: Path | None, min_soak_days: int, cfg: Any = None) -> Check:
    max_dd = float(DEFAULT_MAX_DRAWDOWN_PCT)
    if cfg is not None:
        cfg_dd = float(getattr(cfg, "crypto_live_max_dd_stop_pct", 0.0) or 0.0)
        if cfg_dd > 0:
            max_dd = min(float(DEFAULT_MAX_DRAWDOWN_PCT), cfg_dd)
    verdict = evaluate_soak(
        load_records(app_dir=app_dir),
        min_days=min_soak_days,
        max_drawdown_pct=max_dd,
        min_trades=20,
        max_kill_events=0,
    )
    detail = (
        f"{verdict['days']} 天 / {verdict['total_trades']} 笔 / 回撤 {verdict['max_drawdown_pct']}%"
        if verdict["ok"]
        else "；".join(verdict["reasons"]) or "soak 证据不足"
    )
    return Check("paper_soak", "纸交易 soak 证据达标", True, bool(verdict["ok"]), detail)


def run_go_live_check(
    *,
    app_dir: Path | str | None = None,
    runtime_config_path: Path | str | None = None,
    secrets_path: Path | str | None = None,
    min_soak_days: int = 30,
    output_path: Path | str | None = None,
    now: datetime | None = None,
    credential_checker: Callable[[Any, Path | None], Check] | None = None,
) -> dict[str, Any]:
    """Run all go-live prerequisites and write an evidence snapshot."""
    base: Path | None = Path(app_dir) if app_dir else None
    rt_dir = _resolve_go_live_runtime_dir(base)
    cfg_path = Path(runtime_config_path) if runtime_config_path else Path(DEFAULT_RUNTIME_CONFIG_PATH)
    secrets = Path(secrets_path) if secrets_path else None
    cfg = load_runtime_config(cfg_path)
    checks: list[Check] = []
    fingerprint = config_fingerprint(cfg_path)
    checks.append(Check("config_snapshot", "配置快照", False, fingerprint["status"] == "present", json.dumps(fingerprint, ensure_ascii=False)))
    if credential_checker is not None:
        checks.append(credential_checker(cfg, secrets))
    else:
        checks.append(_credential_check(cfg, secrets))
    checks.append(_acknowledgement_check(cfg))
    checks.append(_risk_caps_check(cfg))
    checks.append(_reconcile_check(cfg))
    checks.append(_kill_switch_check(base))
    checks.append(_soak_check(base, min_soak_days, cfg))
    blocking_failures = [c.check_id for c in checks if c.blocking and not c.ok]
    ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    evidence = {
        "schema": GO_LIVE_SCHEMA,
        "generated_utc": ts.isoformat(),
        "ok": not blocking_failures,
        "blocking_failures": blocking_failures,
        "config": fingerprint,
        "checks": [c.as_dict() for c in checks],
    }
    target = Path(output_path) if output_path else rt_dir / "go_live_evidence" / f"{ts.date().isoformat()}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".go-live-", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(evidence, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp_name, target)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
    evidence["evidence_path"] = str(target)
    return evidence


def format_report_text(evidence: dict[str, Any]) -> str:
    lines = [f"go-live: {'READY TO REVIEW' if evidence.get('ok') else 'NOT READY'}"]
    for item in evidence.get("checks", []):
        mark = "PASS" if item.get("ok") else ("FAIL" if item.get("blocking") else "INFO")
        lines.append(f"  [{mark}] {item.get('check_id')}: {item.get('detail')}")
    if evidence.get("blocking_failures"):
        lines.append(f"  blocking: {', '.join(evidence['blocking_failures'])}")
    lines.append(f"  evidence: {evidence.get('evidence_path', '-')}")
    return "\n".join(lines)
