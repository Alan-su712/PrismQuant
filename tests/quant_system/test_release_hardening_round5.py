"""第五轮发布阻断修复回归测试。

覆盖：
1. GitHub 在线更新只使用用户显式配置的 owner/repo，绝不信任本机可改写的 git origin；
2. 工作目录 `.prismquant/plugins` 的用户插件默认不执行，需显式 opt-in；
3. /api/test-venue 测试自定义网关时必须携带完整临时凭据，禁止复用金库密钥对外签名；
4. Research OS 在合成演示数据上绝不晋级冠军；
5. PrismChronos 消融成绩单明确标注为合成行情压力测试（非真实历史 OOS）。
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from quant_system.dashboard.server import create_server
from quant_system.github_updater import apply_github_update
from quant_system.harness import discover_and_load_plugins, scaffold_plugin
from quant_system.harness import loader as harness_loader
from quant_system.research_os.ai_central_dispatcher import ResearchCentralDispatcher
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


def test_apply_update_pins_configured_repo_and_ignores_local_origin(tmp_path: Path, monkeypatch) -> None:
    """供应链防护：本机 origin 指向攻击者仓库时，更新仍只从配置的官方仓库拉取。"""
    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "secrets.enc"
    st_p = tmp_path / "gh_state.json"
    git_calls: list[list[str]] = []

    def fake_detect(repo_root=None):
        return {
            "local_version": "0.10.0",
            "is_git_repo": True,
            "head_sha": "1111111",
            "head_short_sha": "1111111",
            "branch": "master",
            "origin_url": "https://evil.example/attack.git",
            "inferred_repo": "evil/attack",
            "dirty": False,
            "dirty_files_count": 0,
        }

    def fake_git(args, *, cwd=None, timeout=4.0):
        git_calls.append(list(args))
        return 0, "", ""

    monkeypatch.setattr("quant_system.github_updater.detect_local_git_info", fake_detect)
    monkeypatch.setattr("quant_system.github_updater._run_git", fake_git)

    save_runtime_config(UserRuntimeConfig(execution_mode="paper"), cfg_p)
    blocked = apply_github_update(
        config_path=cfg_p, secrets_path=sec_p, state_path=st_p, repo_root=tmp_path
    )
    assert blocked["ok"] is False
    assert blocked["blocked_reason"] == "missing_repo"
    assert git_calls == []

    save_runtime_config(
        UserRuntimeConfig(execution_mode="paper", github_update_repo="acme/prismquant"),
        cfg_p,
    )
    ok = apply_github_update(
        config_path=cfg_p, secrets_path=sec_p, state_path=st_p, repo_root=tmp_path
    )
    assert ok["ok"] is True
    assert git_calls, "应执行 git fetch/pull"
    joined = [" ".join(call) for call in git_calls]
    for call in git_calls:
        assert "origin" not in call
        assert "https://github.com/acme/prismquant.git" in call
    assert not any("evil" in line for line in joined)


def test_user_plugins_require_explicit_opt_in(tmp_path: Path, monkeypatch) -> None:
    """同 OS 用户可写入的 `.prismquant/plugins` 不得在未授权时被自动执行。"""
    pdir = tmp_path / ".prismquant" / "plugins"
    pdir.mkdir(parents=True)
    scaffold_plugin("cwd_probe", kind="agent_channel", target_dir=pdir, package_mode=True)

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(harness_loader.TRUST_USER_PLUGINS_ENV, raising=False)

    reg_default = discover_and_load_plugins(include_entry_points=False)
    assert reg_default.get("user.cwd_probe") is None

    monkeypatch.setenv(harness_loader.TRUST_USER_PLUGINS_ENV, "1")
    reg_trusted = discover_and_load_plugins(include_entry_points=False)
    assert reg_trusted.get("user.cwd_probe") is not None


def _post_json(url: str, payload: dict, token: str) -> tuple[int, dict]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Origin": url.rsplit("/api/", 1)[0], "X-AIQ-Token": token, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def test_test_venue_custom_host_requires_full_temp_credentials(tmp_path: Path) -> None:
    """未保存的自定义网关必须使用请求内临时凭据，不得复用金库密钥对外签名。"""
    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "secrets.enc"
    save_runtime_config(UserRuntimeConfig(), cfg_p)

    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        live_ledger_path=tmp_path / "live.json",
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
        enable_background_feeds=False,
    )
    base = f"http://127.0.0.1:{srv.server_port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        payload_missing = {
            "venue": "alpaca",
            "config": {"venue_base_url": "http://127.0.0.1:1"},
            "secrets": {"alpaca_api_key": "temp-only"},
        }
        code_missing, res_missing = _post_json(base + "/api/test-venue", payload_missing, srv.csrf_token)
        assert code_missing == 400
        assert res_missing["ok"] is False
        assert "api_secret" in res_missing["message"]
        assert "临时凭据" in res_missing["message"]

        payload_full = {
            "venue": "alpaca",
            "config": {"venue_base_url": "http://127.0.0.1:1"},
            "secrets": {"alpaca_api_key": "temp-only", "alpaca_api_secret": "temp-secret-only"},
        }
        code_full, res_full = _post_json(base + "/api/test-venue", payload_full, srv.csrf_token)
        # 门禁放行后连接 127.0.0.1:1 必然失败，但返回结构必须是正常的 ok=False，而不是 400 安全拦截
        assert code_full == 200
        assert res_full["ok"] is False
    finally:
        srv.shutdown()
        srv.server_close()


def test_synthetic_panel_never_promotes_champion(tmp_path: Path) -> None:
    """合成演示数据只用于链路演示，禁止写入冠军或生成实盘提案。"""
    base = tmp_path / "research_os"
    base.mkdir(parents=True)
    (base / "ai_dispatcher_config.json").write_text(
        json.dumps(
            {
                "market_mode": "tradfi",
                "interval": "15m",
                "limit": 500,
                "use_llm": False,
                "auto_sync_if_stale": False,
            }
        ),
        encoding="utf-8",
    )
    disp = ResearchCentralDispatcher(
        base_dir=base,
        warehouse_path=base / "empty_market_warehouse.duckdb",
    )
    rep = disp.run_cycle_sync(
        market="tradfi",
        interval="15m",
        force_sync=False,
        use_llm=False,
        trigger="synthetic_gate",
    )
    assert rep["ok"] is True
    assert rep["warehouse"]["synthetic"] is True
    assert rep["evolution"]["promoted"] is False
    assert "合成" in rep["evolution"]["verdict_cn"]
    assert rep["evolution"]["champion"] is None
    assert rep["ai_audit"]["proposal"] is None


def test_chronos_ablation_marks_synthetic_market() -> None:
    """PrismChronos 消融成绩单必须显式标注合成行情，禁止当作真实 OOS 对外宣传。"""
    from quant_system.prism_core.chronos_kernel.ablation_verifier import run_chronos_ablation_suite

    res = run_chronos_ablation_suite(seeds=(101,), n_bars=120, wal_events=2_000)
    sim = res.get("simulation") or {}
    assert sim.get("is_synthetic") is True
    assert sim.get("market_model") == "deterministic_seeded_synthetic_market"
    assert "120 根" in str(sim.get("note_zh") or "")
    assert "不是真实历史样本外回测" in str(sim.get("note_zh") or "")
