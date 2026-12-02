"""PrismQuant 实盘零信任金库、MFA、提币红灯阻断、急停清零恢复与防爆破审计全链路红蓝 E2E 测试。"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from quant_system.dashboard.server import create_server
from quant_system.engine.runner import is_kill_switch_active
from quant_system.runtime_config import UserRuntimeConfig, load_runtime_config, save_runtime_config
from quant_system.secrets_store import default_vault_path, get_secret, get_secret_masked, set_secret
from quant_system.security import compute_totp, parse_pqkey_content


def test_live_security_red_blue_e2e_lifecycle(tmp_path: Path, monkeypatch) -> None:
    """完整端到端攻防演练：未注册拦截 -> 四要素注册 -> 盗读隔离 -> 提币红灯 -> 急停清零 -> 双路径恢复 -> 重放/爆破 -> 销毁与哈希链校验。"""
    cfg_path = tmp_path / "user_config.json"
    sec_path = tmp_path / "app-secrets.dpapi"
    vault_path = default_vault_path(sec_path)
    ks_path = tmp_path / "KILL_SWITCH"
    audit_path = tmp_path / "security_audit_chain.jsonl"
    logs_dir = tmp_path / "logs"

    cfg = UserRuntimeConfig(
        venue="binance",
        execution_mode="paper",
        live_auto_trade_enabled=False,
    )
    save_runtime_config(cfg, cfg_path)

    # 预先写入旧加密存储中的实盘 API Key 与普通 AI Key
    set_secret("binance_api_key", "live_binance_key_9981", path=sec_path)
    set_secret("binance_api_secret", "live_binance_sec_7742", path=sec_path)
    set_secret("deepseek_api_key", "sk-paper-ai-nonlive-001", path=sec_path)

    # 虚拟时钟（对齐到 30s 窗口起点 +5s，确保同一窗口内重复使用 TOTP 不会跨步）
    base_ts = float(int(time.time() // 30) * 30 + 5)
    virtual_now = [base_ts]
    monkeypatch.setattr("quant_system.security.sovereign_vault.time.time", lambda: virtual_now[0])
    monkeypatch.setattr("quant_system.security.totp_qr.time.time", lambda: virtual_now[0])

    srv = create_server(
        host="127.0.0.1",
        port=0,
        runtime_config_path=cfg_path,
        secrets_path=sec_path,
        kill_switch_path=ks_path,
        security_audit_path=audit_path,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        logs_dir=logs_dir,
        allow_test_permissions_payload=True,
    )
    port = srv.server_port
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()

    def _post(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": f"http://127.0.0.1:{port}",
                "X-PrismQuant-Token": srv.csrf_token,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def _get(path: str) -> tuple[int, dict[str, Any]]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            headers={"Host": f"127.0.0.1:{port}"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    try:
        # 校验前端 HTML 包含零信任金库面板与强认证弹窗挂载点
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5.0) as html_resp:
            html_body = html_resp.read().decode("utf-8")
        for marker in (
            'id="btnVaultBadge"',
            'id="pane-security-vault"',
            'id="liveArmBackdrop"',
            'id="killResumeModalBackdrop"',
            'data-tab="security-vault"',
        ):
            assert marker in html_body

        # --------------------------------------------------------------
        # 1. 未注册金库（基础硬件加密模式）：允许免 MFA 直接解锁实盘，随后切回模拟盘进入 MFA 金库升级验证
        # --------------------------------------------------------------
        c_no_vault, d_no_vault = _post(
            "/api/execution-mode",
            {
                "mode": "live",
                "acknowledge_risk": True,
                "confirm_phrase": "确认实盘",
                "live_capital_cap_usd": 55.0,
            },
        )
        assert c_no_vault == 200
        assert d_no_vault["ok"] is True
        c_back_paper, d_back_paper = _post("/api/execution-mode", {"mode": "paper"})
        assert c_back_paper == 200 and d_back_paper["ok"] is True

        # --------------------------------------------------------------
        # 2. enroll-init + enroll-confirm 四要素激活，迁入密钥并验证封存防偷读
        # --------------------------------------------------------------
        ci, di = _post("/api/security/enroll-init", {"account": "LiveVault", "issuer": "PrismQuant"})
        assert ci == 200 and di["ok"] is True
        totp_secret = di["totp_secret"]
        recovery_key = di["recovery_key"]
        pqkey_content = di["pqkey_content"]
        assert "<svg" in di["qr_svg"] and "</svg>" in di["qr_svg"]
        assert recovery_key.startswith("PQSK-")
        assert parse_pqkey_content(pqkey_content) == recovery_key
        assert "otpauth://totp/" in di["otpauth_uri"]

        code_enroll = compute_totp(totp_secret, timestamp=virtual_now[0])
        cc, dc = _post(
            "/api/security/enroll-confirm",
            {
                "master_password": "PrismLive2026!Secure",
                "security_qa": [
                    {"question": "你的第一笔实盘交易年份与纪念代号？", "answer": "2026 Alpha"},
                    {"question": "你最信任的硬件冷钱包或安全密语标识？", "answer": "LedgerVault9"},
                ],
                "totp_code": code_enroll,
                "ack_saved_key": True,
            },
        )
        assert cc == 200 and dc["ok"] is True
        assert set(dc["migrated_keys"]) >= {"binance_api_key", "binance_api_secret"}
        assert vault_path.exists()

        # 手动封存后，同机恶意脚本即便直接调用 get_secret 或注入环境变量也无法偷读实盘 API Key
        cs, ds = _post("/api/security/seal", {})
        assert cs == 200 and ds["sealed"] is True
        monkeypatch.setenv("BINANCE_API_KEY", "spoofed_env_key")
        assert get_secret("binance_api_key", env_var="BINANCE_API_KEY", path=sec_path) == ""
        assert get_secret("binance_api_secret", env_var="BINANCE_API_SECRET", path=sec_path) == ""
        masked_ak = get_secret_masked("binance_api_key", env_var="BINANCE_API_KEY", path=sec_path)
        assert masked_ak["configured"] is True and masked_ak["sealed"] is True
        # 普通非交易 AI 密钥不受影响
        assert get_secret("deepseek_api_key", path=sec_path) == "sk-paper-ai-nonlive-001"

        # --------------------------------------------------------------
        # 3. 提币权限红灯阻断 -> 关闭提币权限后 MFA + 密码成功开启 live
        # --------------------------------------------------------------
        virtual_now[0] += 35.0
        code_scope_fail = compute_totp(totp_secret, timestamp=virtual_now[0])
        c_bad_scope, d_bad_scope = _post(
            "/api/execution-mode",
            {
                "mode": "live",
                "acknowledge_risk": True,
                "confirm_phrase": "CONFIRM LIVE",
                "totp_code": code_scope_fail,
                "auth_method": "password",
                "master_password": "PrismLive2026!Secure",
                "live_capital_cap_usd": 55.0,
                "permissions_payload": {
                    "enableWithdrawals": True,
                    "enableSpotAndMarginTrading": True,
                    "enableReading": True,
                },
            },
        )
        assert c_bad_scope == 403
        assert d_bad_scope["code"] == "API_SCOPE_BLOCKED"
        assert d_bad_scope["scope_audit"]["withdraw_enabled"] is True
        assert load_runtime_config(cfg_path).execution_mode == "paper"

        # 重新封存金库，并用全新 TOTP + 密码在无提币权限下开启 live
        _post("/api/security/seal", {})
        virtual_now[0] += 35.0
        code_live_ok = compute_totp(totp_secret, timestamp=virtual_now[0])
        c_live_ok, d_live_ok = _post(
            "/api/execution-mode",
            {
                "mode": "live",
                "acknowledge_risk": True,
                "confirm_phrase": "确认实盘",
                "totp_code": code_live_ok,
                "auth_method": "password",
                "master_password": "PrismLive2026!Secure",
                "live_capital_cap_usd": 88.0,
                "unlock_all_strategies": True,
                "permissions_payload": {
                    "enableWithdrawals": False,
                    "enableInternalTransfer": False,
                    "permitsUniversalTransfer": False,
                    "enableSpotAndMarginTrading": True,
                    "enableReading": True,
                },
            },
        )
        assert c_live_ok == 200 and d_live_ok["ok"] is True
        assert d_live_ok["execution_mode"] == "live"
        assert d_live_ok["live_capital_cap_usd"] == 88.0
        assert load_runtime_config(cfg_path).execution_mode == "live"
        assert get_secret("binance_api_key", path=sec_path) == "live_binance_key_9981"

        # --------------------------------------------------------------
        # 4. /api/kill 急停：退回 paper + emergency_locked + 清零 + 无 MFA resume 必 403
        # --------------------------------------------------------------
        ck, dk = _post("/api/kill", {})
        assert ck == 200 and dk["kill_switch"] is True and dk["execution_mode"] == "paper"
        assert is_kill_switch_active(ks_path) is True
        assert load_runtime_config(cfg_path).execution_mode == "paper"
        assert srv.security_vault.status()["emergency_locked"] is True
        assert srv.security_vault.status()["sealed"] is True
        assert get_secret("binance_api_key", path=sec_path) == ""

        cr_denied, dr_denied = _post("/api/resume", {})
        assert cr_denied == 403 and dr_denied["code"] == "MFA_RESUME_REQUIRED"

        # --------------------------------------------------------------
        # 5. 双路径强认证恢复：MFA + 安全问答 / MFA + .pqkey 文件内容
        # --------------------------------------------------------------
        # 5a) MFA + 安全问题答案恢复（测试大小写与首尾空白规范化）
        virtual_now[0] += 35.0
        code_qa_resume = compute_totp(totp_secret, timestamp=virtual_now[0])
        cr_qa, dr_qa = _post(
            "/api/resume",
            {
                "totp_code": code_qa_resume,
                "auth_method": "questions",
                "security_answers": ["  2026   alpha ", " LEDGERVAULT9 "],
            },
        )
        assert cr_qa == 200 and dr_qa["ok"] is True and dr_qa["kill_switch"] is False
        assert srv.security_vault.status()["emergency_locked"] is False
        assert srv.security_vault.status()["sealed"] is False
        assert get_secret("binance_api_key", path=sec_path) == "live_binance_key_9981"

        # 5b) 再次触发急停，并用 MFA + 完整 .pqkey JSON 文件内容恢复
        ck2, _ = _post("/api/kill", {})
        assert ck2 == 200 and srv.security_vault.status()["emergency_locked"] is True
        virtual_now[0] += 35.0
        code_pq_resume = compute_totp(totp_secret, timestamp=virtual_now[0])
        cr_pq, dr_pq = _post(
            "/api/resume",
            {
                "totp_code": code_pq_resume,
                "auth_method": "recovery_key",
                "recovery_key": pqkey_content,
            },
        )
        assert cr_pq == 200 and dr_pq["ok"] is True and dr_pq["kill_switch"] is False
        assert srv.security_vault.status()["emergency_locked"] is False
        assert srv.security_vault.status()["sealed"] is False

        # --------------------------------------------------------------
        # 6. 同窗口 TOTP 重放拦截 + 连续 5 次爆破锁死 + factory-wipe + 审计哈希链校验
        # --------------------------------------------------------------
        # 6a) 同一 30s 窗口内先成功解封一次，封存后立即重放相同 TOTP 码必须被拒绝
        _post("/api/security/seal", {})
        virtual_now[0] += 35.0
        replay_code = compute_totp(totp_secret, timestamp=virtual_now[0])
        cu_ok, _ = _post(
            "/api/security/unseal",
            {
                "totp_code": replay_code,
                "auth_method": "password",
                "master_password": "PrismLive2026!Secure",
            },
        )
        assert cu_ok == 200
        _post("/api/security/seal", {})
        # 同一 30s 窗口不推时间直接重放 replay_code
        cu_replay, du_replay = _post(
            "/api/security/unseal",
            {
                "totp_code": replay_code,
                "auth_method": "password",
                "master_password": "PrismLive2026!Secure",
            },
        )
        assert cu_replay == 403 and du_replay["code"] == "VAULT_AUTH_FAILED"

        # 6b) 连续输错累计达 5 次触发防爆破锁死（前面重放已记第 1 次失败，再错 4 次即第 5 次）
        for attempt in range(2, 6):
            virtual_now[0] += 35.0
            valid_code = compute_totp(totp_secret, timestamp=virtual_now[0])
            c_fail, d_fail = _post(
                "/api/security/unseal",
                {
                    "totp_code": valid_code,
                    "auth_method": "password",
                    "master_password": f"WrongPasswordAttempt{attempt}!",
                },
            )
            assert c_fail == 403 and d_fail["code"] == "VAULT_AUTH_FAILED"
            if attempt == 3:
                # 第 3 次触发 15s 冷却，推进 16s 让第 4 次可继续测至第 5 次阈值
                virtual_now[0] += 16.0
            elif attempt == 4:
                # 第 4 次触发 60s 冷却，推进 61s 让第 5 次命中 >=5 急停熔断阈值
                virtual_now[0] += 61.0

        st_locked = srv.security_vault.status()
        assert st_locked["failed_attempts"] >= 5
        assert st_locked["lockout_until"] > virtual_now[0]
        assert st_locked["emergency_locked"] is True
        assert is_kill_switch_active(ks_path) is True

        # 冷却期内即使拿正确凭证也必须被拒
        virtual_now[0] += 35.0
        code_during_lock = compute_totp(totp_secret, timestamp=virtual_now[0])
        c_cool, d_cool = _post(
            "/api/security/unseal",
            {
                "totp_code": code_during_lock,
                "auth_method": "password",
                "master_password": "PrismLive2026!Secure",
            },
        )
        assert c_cool == 403 and d_cool["ok"] is False

        # 6c) factory-wipe 身份认证保护与紧急停止 KILL_SWITCH 保留不变量校验
        cw_no_auth, dw_no_auth = _post("/api/security/factory-wipe", {"confirm_phrase": "WIPE VAULT"})
        assert cw_no_auth == 403
        assert dw_no_auth["code"] == "VAULT_WIPE_AUTH_REQUIRED"
        assert vault_path.exists()

        cw_bad_ph, _ = _post(
            "/api/security/factory-wipe",
            {"confirm_phrase": "WRONG PHRASE", "recovery_key": recovery_key},
        )
        assert cw_bad_ph == 400

        cw, dw = _post(
            "/api/security/factory-wipe",
            {"confirm_phrase": "WIPE VAULT", "recovery_key": recovery_key},
        )
        assert cw == 200 and dw["ok"] is True and dw["wiped"] is True
        assert not vault_path.exists()
        assert dw["vault"]["enrolled"] is False
        assert dw["execution_mode"] == "paper"
        # 活跃的紧急停止开关 KILL_SWITCH 严禁被 factory-wipe 清除
        assert dw["kill_switch"] is True
        assert is_kill_switch_active(ks_path) is True
        assert get_secret("binance_api_key", path=sec_path) == ""

        cv, dv = _post("/api/security/audit-verify", {"check_network_clock": False})
        assert cv == 200 and dv["ok"] is True
        assert dv["audit_chain"]["verify"]["valid"] is True
        assert dv["audit_chain"]["verify"]["entries_checked"] >= 8
        event_names = {entry["event"] for entry in dv["audit_chain"]["recent"]}
        assert {
            "VAULT_ENROLLED",
            "API_SCOPE_AUDIT",
            "LIVE_TRADING_ARMED",
            "KILL_SWITCH_ACTIVATED",
            "KILL_SWITCH_RESUMED",
            "VAULT_EMERGENCY_LOCK",
            "VAULT_FACTORY_WIPED",
        }.issubset(event_names)

        # GET /api/status 中也包含脱敏后的 security_vault 字段
        gs, gd = _get("/api/status")
        assert gs == 200 and gd["system"]["security_vault"]["enrolled"] is False
    finally:
        srv.shutdown()
        srv.server_close()


def test_dashboard_js_boot_no_tdz_or_reference_error() -> None:
    """确保 index.html 与模块化前端脚本按浏览器真实加载顺序引导及三语热切换时零 TDZ ReferenceError。"""
    import re
    import shutil
    import subprocess
    from pathlib import Path

    node_bin = shutil.which("node")
    if not node_bin:
        import pytest
        pytest.skip("Node.js not installed")

    dash_dir = Path(__file__).resolve().parents[2] / "quant_system" / "dashboard"
    html_path = dash_dir / "index.html"
    html = html_path.read_text(encoding="utf-8")
    script_tags = re.findall(r"<script([^>]*)>([\s\S]*?)</script>", html, flags=re.I)
    assert len(script_tags) >= 4, f"Expected inline CSRF bootstrap + modular <script src=...> tags in index.html, got {len(script_tags)}"

    harness = r"""
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const htmlPath = process.argv[1];
const dashDir = path.dirname(htmlPath);
const html = fs.readFileSync(htmlPath, 'utf8');

const scriptRe = /<script([^>]*)>([\s\S]*?)<\/script>/gi;
const scripts = [];
let m;
while ((m = scriptRe.exec(html)) !== null) {
  const attrs = m[1] || '';
  const body = m[2] || '';
  const srcMatch = attrs.match(/\bsrc=["']\/static\/([^"']+)["']/i);
  if (srcMatch) {
    const assetPath = path.join(dashDir, srcMatch[1]);
    if (!fs.existsSync(assetPath)) {
      throw new Error('Missing static JS asset: ' + assetPath);
    }
    const code = fs.readFileSync(assetPath, 'utf8');
    new Function(code);
    scripts.push({ name: srcMatch[1], code });
  } else {
    new Function(body);
    scripts.push({ name: 'inline-bootstrap.js', code: body });
  }
}
if (scripts.length < 4) {
  throw new Error('Expected at least 4 scripts in index.html, got ' + scripts.length);
}

const dummyEl = () => ({
  style: {},
  dataset: {},
  files: [],
  classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
  setAttribute() {},
  getAttribute() { return ''; },
  querySelector() { return dummyEl(); },
  querySelectorAll() { return []; },
  addEventListener() {},
  remove() {},
  click() {},
  textContent: '',
  innerHTML: '',
  value: '',
  checked: false,
});
const ctx = {
  window: {
    addEventListener() {},
    removeEventListener() {},
    matchMedia: () => ({ matches: false, addEventListener() {} }),
  },
  matchMedia: () => ({ matches: false, addEventListener() {} }),
  document: {
    documentElement: dummyEl(),
    body: { appendChild() {}, removeChild() {} },
    getElementById: () => dummyEl(),
    querySelector: () => dummyEl(),
    querySelectorAll: () => [],
    addEventListener() {},
    createElement: () => dummyEl(),
  },
  localStorage: { getItem: () => null, setItem() {} },
  fetch: () => Promise.resolve({ ok: true, json: () => Promise.resolve({ ok: true }) }),
  setInterval: () => 1,
  clearInterval() {},
  setTimeout: () => 1,
  clearTimeout() {},
  console,
  Blob: class { constructor() {} },
  URL: { createObjectURL: () => '', revokeObjectURL() {} },
  navigator: { clipboard: { writeText: () => Promise.resolve() } },
  alert() {},
  confirm: () => true,
};
const vmCtx = vm.createContext(ctx);
for (const s of scripts) {
  vm.runInContext(s.code, vmCtx, { filename: s.name });
}
vm.runInContext("setLanguage('en', false); setLanguage('zh-TW', false); setLanguage('zh-CN', false); pollRealtimeMtm();", vmCtx);
console.log('BOOT_OK');
"""
    proc = subprocess.run(
        [node_bin, "-e", harness, str(html_path)],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, f"Dashboard JS boot failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "BOOT_OK" in proc.stdout


def test_chinese_qa_answers_and_ux_security_controls(tmp_path: Path) -> None:
    """验证中文安全问题答案全链路解封与前端 UX 控件（无密码框禁中文 IME、KILL 二次确认弹窗、单层金库按钮）。"""
    import time

    html_path = Path(__file__).resolve().parents[2] / "quant_system" / "dashboard" / "index.html"
    html = html_path.read_text(encoding="utf-8")

    # 1. 所有安全问题答案框必须是 type="text"（支持中文输入法 IME）且具备眼睛隐藏切换按钮
    for qa_id in ("vaultQaAns1", "vaultQaAns2", "vaultUnsealQa1", "vaultUnsealQa2", "liveModalQa1", "liveModalQa2", "killResumeQa1", "killResumeQa2"):
        assert f'type="text" id="{qa_id}"' in html, f"{qa_id} must be type=text to allow Chinese IME"
        assert f"toggleQaMask('{qa_id}'" in html, f"{qa_id} missing eye mask toggle"

    # 2. 顶栏 KILL 按钮必须先弹出二次确认弹窗，顶栏金库按钮不得双层 pill 套娃
    assert 'onclick="openKillConfirmModal()"' in html
    assert 'id="killConfirmModalBackdrop"' in html
    assert 'id="btnVaultBadge" class="vault-top-btn' in html

    # 3. 后端中文安全问题与中文答案（含首尾空格/全角空格）完整注册 -> 封存 -> MFA+中文答案解封
    from quant_system.security import SovereignVault, generate_recovery_key, generate_totp_secret

    vault = SovereignVault(vault_path=tmp_path / "cn_vault.json")
    t0 = 1_760_000_000.0
    secret_b32 = generate_totp_secret()
    rk = generate_recovery_key()
    res = vault.enroll(
        master_password="StrongPassword2026!",
        security_qa=[
            ("你最喜欢的量化城市是哪里？", "  上海陆家嘴  "),
            ("你的第一本金融书籍？", "海龟交易法则"),
        ],
        totp_secret_b32=secret_b32,
        totp_code=compute_totp(secret_b32, timestamp=t0),
        recovery_key=rk,
        now=t0,
    )
    assert res["ok"] is True
    assert vault.status()["enrolled"] is True
    vault.seal_and_zeroize(emergency=True, reason="test_cn_qa_recovery")
    assert vault.status()["sealed"] is True

    # 用中文答案（含全角空格测试 NFKC 归一化）+ 下一时间片 TOTP 成功解封
    unseal_res = vault.unseal(
        totp_code=compute_totp(secret_b32, timestamp=t0 + 35.0),
        auth_method="questions",
        security_answers=["上海陆家嘴\u3000", " 海龟交易法则 "],
        now=t0 + 35.0,
    )
    assert unseal_res["ok"] is True
    assert vault.status(now=t0 + 40.0)["sealed"] is False


def test_emergency_recovery_over_five_failures_auto_shreds_all_vault_api_keys(tmp_path: Path, monkeypatch) -> None:
    """急停后恢复时交易密码或 TOTP 输入错误超过 5 次（第 6 次）必须直接自动注销金库所有实盘 API 密钥并留存审计链。"""
    cfg_path = tmp_path / "user_config.json"
    sec_path = tmp_path / "app-secrets.dpapi"
    vault_path = default_vault_path(sec_path)
    ks_path = tmp_path / "KILL_SWITCH"
    audit_path = tmp_path / "security_audit_chain.jsonl"
    logs_dir = tmp_path / "logs"

    save_runtime_config(UserRuntimeConfig(venue="binance", execution_mode="paper"), cfg_path)
    set_secret("binance_api_key", "shred_me_key_1234", path=sec_path)
    set_secret("binance_api_secret", "shred_me_sec_5678", path=sec_path)

    base_ts = float(int(time.time() // 30) * 30 + 5)
    virtual_now = [base_ts]
    monkeypatch.setattr("quant_system.security.sovereign_vault.time.time", lambda: virtual_now[0])
    monkeypatch.setattr("quant_system.security.totp_qr.time.time", lambda: virtual_now[0])

    srv = create_server(
        host="127.0.0.1",
        port=0,
        kill_switch_path=ks_path,
        logs_dir=logs_dir,
        runtime_config_path=cfg_path,
        secrets_path=sec_path,
        security_audit_path=audit_path,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        venue_tester=lambda *a, **kw: {"ok": True},
        llm_tester=lambda *a, **kw: {"ok": True},
    )
    port = srv.server_address[1]
    base = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()

    def _post(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        req = urllib.request.Request(
            base + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Origin": base, "X-AIQ-Token": srv.csrf_token, "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    try:
        # 1. 初始化金库（迁移两项实盘 API 密钥）
        ci, di = _post("/api/security/enroll-init", {"account": "ShredGuard"})
        assert ci == 200 and di["ok"] is True
        totp_secret = di["totp_secret"]
        recovery_key = di["recovery_key"]
        cc, dc = _post(
            "/api/security/enroll-confirm",
            {
                "master_password": "VaultShred2026!Ok",
                "security_qa": [
                    {"question": "城市", "answer": "上海"},
                    {"question": "密语", "answer": "量化"},
                ],
                "totp_code": compute_totp(totp_secret, timestamp=virtual_now[0]),
                "ack_saved_key": True,
            },
        )
        assert cc == 200 and dc["ok"] is True
        assert vault_path.exists()

        # 2. 触发 KILL 紧急停止
        ck, dk = _post("/api/kill", {})
        assert ck == 200 and dk["kill_switch"] is True

        # 3. 急停后恢复：前 5 次交替输错 TOTP 动态码与交易密码，必须拦截并递增计数
        for idx in range(1, 6):
            virtual_now[0] += 35.0
            if idx % 2 == 1:
                bad_payload = {
                    "totp_code": "000000",
                    "auth_method": "password",
                    "master_password": "VaultShred2026!Ok",
                }
            else:
                bad_payload = {
                    "totp_code": compute_totp(totp_secret, timestamp=virtual_now[0]),
                    "auth_method": "password",
                    "master_password": f"WrongPassword_{idx}",
                }
            code, data = _post("/api/resume", bad_payload)
            assert code == 403 and data["ok"] is False
            assert data["code"] == "MFA_RESUME_REQUIRED"
            assert data["vault"]["enrolled"] is True
            assert data["vault"]["emergency_failed_attempts"] == idx
            assert vault_path.exists()

        # 4. 第 6 次失败（超过 5 次）：触发非破坏性 3600s 严格防爆破锁定（金库密文与 API 密钥完好保留，防本地 DoS 删库！）
        virtual_now[0] += 35.0
        code6, data6 = _post(
            "/api/resume",
            {
                "totp_code": "999999",
                "auth_method": "password",
                "master_password": "WrongPassword_6",
            },
        )
        assert code6 == 403 and data6["ok"] is False
        assert data6["code"] == "VAULT_BRUTE_FORCE_LOCKED"
        assert data6["brute_force_locked"] is True
        assert data6["vault"]["enrolled"] is True
        assert data6["vault"]["emergency_locked"] is True
        assert data6["vault"]["lockout_until"] >= virtual_now[0] + 3599.0
        assert srv.security_vault.is_enrolled() is True
        assert vault_path.exists()
        assert is_kill_switch_active(ks_path) is True
        assert get_secret("binance_api_key", path=sec_path) == ""

        # 5. 防篡改审计哈希链必须记录 CRITICAL 级 VAULT_BRUTE_FORCE_LOCKED 且整链 VALID
        cv, dv = _post("/api/security/audit-verify", {"check_network_clock": False})
        assert cv == 200 and dv["audit_chain"]["verify"]["valid"] is True
        ev_names = [e["event"] for e in dv["audit_chain"]["recent"]]
        assert "VAULT_BRUTE_FORCE_LOCKED" in ev_names

        # 6. 3600s 冷却结束后：主密码解锁被拒，使用离线恢复密钥 + 新 TOTP 恢复后原 API 密钥完好无损
        virtual_now[0] += 3605.0
        c_pwd_blocked, _ = _post(
            "/api/resume",
            {
                "totp_code": compute_totp(totp_secret, timestamp=virtual_now[0]),
                "auth_method": "password",
                "master_password": "VaultShred2026!Ok",
            },
        )
        assert c_pwd_blocked == 403
        virtual_now[0] += 3605.0
        c_rk_ok, d_rk_ok = _post(
            "/api/resume",
            {
                "totp_code": compute_totp(totp_secret, timestamp=virtual_now[0]),
                "auth_method": "recovery_key",
                "recovery_key": recovery_key,
            },
        )
        assert c_rk_ok == 200 and d_rk_ok["ok"] is True
        assert get_secret("binance_api_key", path=sec_path) == "shred_me_key_1234"
        assert get_secret("binance_api_secret", path=sec_path) == "shred_me_sec_5678"
    finally:
        srv.shutdown()
        srv.server_close()



