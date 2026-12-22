"""AlphaForge 防过拟合/零未来函数 & 3 槽位影子竞技场 Dashboard HTTP API 端到端测试。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from quant_system.dashboard.server import DashboardServer


def _http_json(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    body: dict | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req_headers = {"Accept": "application/json", "Origin": base_url}
    if data is not None:
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(f"{base_url}{path}", data=data, method=method, headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"raw": raw}
        return int(err.code), parsed


@pytest.fixture()
def rigor_server(tmp_path: Path):
    srv = DashboardServer(
        ("127.0.0.1", 0),
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper_ledger.json",
        kill_switch_path=tmp_path / "kill.flag",
        runtime_config_path=tmp_path / "runtime_config.json",
        secrets_path=tmp_path / "secrets.json",
        enable_background_feeds=False,
    )
    srv.research_saved_runs_path = tmp_path / "saved_runs.json"
    srv.research_warehouse_path = tmp_path / "warehouse.duckdb"
    port = srv.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        yield srv, base_url
    finally:
        srv.shutdown()
        srv.server_close()


def test_rigor_overview_and_prefix_invariance_causal_vs_lookahead(rigor_server):
    srv, base_url = rigor_server
    csrf = {"X-PrismQuant-Token": srv.csrf_token}

    # 1. GET /api/research/rigor/overview
    code, ov = _http_json(base_url, "/api/research/rigor/overview")
    assert code == 200
    assert ov["ok"] is True
    assert ov["paper_only"] is True
    assert ov["live_unlock_allowed"] is False
    assert ov["stage6_gates"]["cpcv_pbo_max"] == 0.25
    assert ov["stage6_gates"]["arena_max_slots"] == 3
    assert "graveyard" in ov and "arena" in ov

    # 2. 严格因果公式应通过前缀不变性校验
    code_ok, res_ok = _http_json(
        base_url,
        "/api/research/rigor/verify-formula",
        method="POST",
        headers=csrf,
        body={"formula": "cs_zscore(ret_5)", "market": "tradfi", "interval": "1h", "n_bars": 120},
    )
    assert code_ok == 200
    assert res_ok["ok"] is True
    assert res_ok["prefix_invariance"]["passed"] is True
    assert float(res_ok["prefix_invariance"]["max_abs_diff"] or 0.0) <= 1e-10
    assert res_ok["verdict"] != "LEAKAGE_BLOCKED"
    assert isinstance(res_ok["gp2013_tau"]["tau_gp"], int)

    # 3. 含未来函数 / 非法前瞻算子公式必须被拦截（编译拒绝或前缀漂移拦截）
    code_bad, res_bad = _http_json(
        base_url,
        "/api/research/rigor/verify-formula",
        method="POST",
        headers=csrf,
        body={"formula": "ts_delay(ret_1, -1)", "market": "tradfi", "interval": "1h", "n_bars": 120},
    )
    assert code_bad == 200
    assert (not res_bad.get("ok")) or (res_bad.get("verdict") in {"LEAKAGE_BLOCKED", "COMPILE_ERROR"})


def test_rigor_autopsy_and_gp2013_tau(rigor_server):
    srv, base_url = rigor_server
    csrf = {"X-PrismQuant-Token": srv.csrf_token}
    code, res = _http_json(
        base_url,
        "/api/research/rigor/autopsy",
        method="POST",
        headers=csrf,
        body={"formula": "cs_rank(ret_1)", "market": "tradfi", "interval": "1h", "fee_bps": 5.0, "n_bars": 140},
    )
    assert code == 200
    assert res["ok"] is True
    assert res["report"]["cause"]
    assert res["report"]["canonical_hash"]
    assert 3 <= int(res["gp2013_tau"]["tau_gp"]) <= 48


def test_arena_enroll_step_evaluate_and_auth_protection(rigor_server):
    srv, base_url = rigor_server
    csrf = {"X-PrismQuant-Token": srv.csrf_token}

    # 1. 入驻 1 个合法因果挑战者
    c1, r1 = _http_json(
        base_url,
        "/api/research/arena/enroll",
        method="POST",
        headers=csrf,
        body={
            "formula": "cs_zscore(ret_5)",
            "market": "tradfi",
            "interval": "1h",
            "label_cn": "因果动量挑战者A",
        },
    )
    assert c1 == 200
    assert r1["ok"] is True
    assert r1["slot_id"] == "slot_1"
    assert r1["live_unlock_allowed"] is False

    # 2. 影子步进 1 步
    c2, r2 = _http_json(base_url, "/api/research/arena/step", method="POST", headers=csrf, body={"fee_bps": 4.0})
    assert c2 == 200
    assert r2["ok"] is True
    assert r2["paper_only"] is True

    # 3. 排行榜只读评估（强制禁止自动实盘晋升）
    c3, r3 = _http_json(base_url, "/api/research/arena/status")
    assert c3 == 200
    assert r3["ok"] is True
    assert r3["live_unlock_allowed"] is False

    c4, r4 = _http_json(base_url, "/api/research/arena/evaluate", method="POST", headers=csrf, body={"min_steps": 5})
    assert c4 == 200
    assert r4["ok"] is True
    assert r4["live_unlock_allowed"] is False

    # 4. 开启本地管理员密码保护后，未携带会话 Cookie 必须返回 401
    st_auth, _, _ = srv.auth_manager.setup_account(
        enabled=True,
        username="admin",
        password="StrongPassword!123",
        display_name="Admin",
    )
    assert st_auth == 200
    c_unauth, r_unauth = _http_json(base_url, "/api/research/rigor/overview")
    assert c_unauth == 401
    assert r_unauth["code"] == "ADMIN_AUTH_REQUIRED"
