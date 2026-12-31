"""测试自定义 / 第三方 `.py` 策略插件体系（AST 安全沙箱 + 防未来函数 + HTTP API + CLI）。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from quant_system.cli.console import QuantDeveloperConsole
from quant_system.dashboard.server import create_server
from quant_system.strategy.custom_loader import audit_custom_strategy_source
from quant_system.strategy.registry import (
    STRATEGY_REGISTRY,
    delete_user_strategy,
    get_custom_strategy_template,
    reload_user_strategies,
    save_user_strategy,
)


def test_custom_strategy_ast_blocks_unsafe_and_lookahead():
    unsafe_cases = [
        ("import os\ndef compute_target_weights(bars, held): return {}", "FORBIDDEN_IMPORT"),
        ("import subprocess\ndef compute_target_weights(bars, held): return {}", "FORBIDDEN_IMPORT"),
        ("def compute_target_weights(bars, held):\n    return eval('{}')", "FORBIDDEN_CALL"),
        ("def compute_target_weights(bars, held):\n    open('secret.json')\n    return {}", "FORBIDDEN_CALL"),
        ("def compute_target_weights(bars, held):\n    x = ().__class__.__subclasses__()\n    return {}", "FORBIDDEN_ATTR"),
        ("def compute_target_weights(bars, held):\n    return bars.shift(-1)", "LOOKAHEAD_SHIFT"),
        ("def compute_target_weights(bars, held):\n    return bars.bfill()", "LOOKAHEAD_BFILL"),
        ("def compute_target_weights(bars, held):\n    return bars.fillna(method='bfill')", "LOOKAHEAD_BFILL"),
        ("STRATEGY_META = {'id': 'no_fn'}", "MISSING_ENTRY"),
    ]
    for src, expected_code in unsafe_cases:
        res = audit_custom_strategy_source(src)
        assert res["ok"] is False, f"Expected block for {expected_code}"
        codes = {v["code"] for v in res["violations"]}
        assert expected_code in codes, f"Expected {expected_code} in {codes}"


def test_custom_strategy_template_lifecycle_and_execution(tmp_path: Path):
    user_dir = tmp_path / "user_strategies"
    tpl = get_custom_strategy_template()
    assert audit_custom_strategy_source(tpl)["ok"] is True

    code, res = save_user_strategy("my_demo.py", tpl, user_dir=user_dir)
    assert code == 200
    assert res["ok"] is True
    sid = res["strategy"]["id"]
    assert sid == "custom_vol_momentum_demo"
    assert sid in STRATEGY_REGISTRY

    spec = STRATEGY_REGISTRY[sid]
    assert spec.is_custom is True
    assert spec.paper_only is True
    assert callable(spec.target_fn)

    # 构造 25 根正趋势 K 线，验证返回权重合法归一化
    bars = {
        "SPY": [{"close": 100.0 + i * 0.8} for i in range(25)],
        "QQQ": [{"close": 200.0 + i * 2.5} for i in range(25)],
    }
    weights = spec.target_fn(bars, [])
    assert weights
    assert all(0.0 < w <= 1.0 for w in weights.values())
    assert sum(weights.values()) <= 1.0001

    # 不可删除内置策略
    d_code_builtin, _ = delete_user_strategy("pure_math_cta", user_dir=user_dir)
    assert d_code_builtin == 404

    # 正常删除自定义策略并热卸载
    d_code, d_res = delete_user_strategy(sid, user_dir=user_dir)
    assert d_code == 200
    assert d_res["ok"] is True
    assert sid not in STRATEGY_REGISTRY
    reload_user_strategies()


def test_custom_strategy_http_api_roundtrip(tmp_path: Path):
    cfg_path = tmp_path / "runtime_config.json"
    srv = create_server(
        host="127.0.0.1",
        port=0,
        runtime_config_path=cfg_path,
        secrets_path=tmp_path / "secrets.json",
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{srv.server_port}"
    csrf = srv.csrf_token

    def _get(path: str):
        with urllib.request.urlopen(base + path, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def _post(path: str, payload: dict):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            base + path,
            data=data,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Origin": base,
                "X-PrismQuant-Token": csrf,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    try:
        st, tpl_res = _get("/api/strategies/custom/template")
        assert st == 200 and tpl_res["ok"] is True
        tpl_code = tpl_res["code"]

        status, checked = _post("/api/strategies/custom/check", {"filename": "Sample.py", "code": tpl_code})
        assert status == 200 and checked["ok"] and checked["file"] == "sample.py"
        assert all(item["status"] == "passed" for item in checked["checks"])
        assert not list(tmp_path.rglob("sample.py"))

        # 拒绝恶意代码（并验证返回 6 关结构化安检报告）
        st_bad, bad_res = _post("/api/strategies/custom/upload", {"filename": "evil.py", "code": "import os\ndef compute_target_weights(b, h): return {}"})
        assert st_bad == 400 and bad_res["ok"] is False
        bad_rep = bad_res.get("audit_report") or {}
        assert bad_rep.get("total_count") == 6
        bad_by_key = {c["key"]: c["status"] for c in (bad_rep.get("checks") or [])}
        assert bad_by_key.get("import_whitelist") == "failed"
        assert bad_by_key.get("sandbox_load") == "skipped"

        # 上传合法策略（并验证 6/6 安检报告）
        st_up, up_res = _post("/api/strategies/custom/upload", {"filename": "api_alpha.py", "code": tpl_code})
        assert st_up == 200 and up_res["ok"] is True
        up_rep = up_res.get("audit_report") or {}
        assert up_rep.get("passed_count") == 6 and up_rep.get("total_count") == 6
        assert up_rep.get("line_count", 0) > 10 and len(up_rep.get("sha256", "")) == 64
        sid = up_res["strategy"]["id"]

        # 列表可见
        st_list, list_res = _get("/api/strategies/custom")
        assert st_list == 200
        assert any(item["id"] == sid for item in list_res["loaded"])

        # 查看已上传策略源码与 6 关体检详情 + 路径穿越拦截
        st_src, src_res = _get(f"/api/strategies/custom/source?id={sid}")
        assert st_src == 200 and src_res["ok"] is True
        assert "compute_target_weights" in src_res["code"]
        assert src_res["audit_report"]["passed_count"] == 6
        try:
            _get("/api/strategies/custom/source?id=../../secret.py")
            assert False, "expected HTTP 400 for path traversal"
        except urllib.error.HTTPError as exc:
            assert exc.code == 400

        # 重载
        st_rel, rel_res = _post("/api/strategies/custom/reload", {})
        assert st_rel == 200 and rel_res["loaded_count"] == 1

        # 删除
        st_del, del_res = _post("/api/strategies/custom/delete", {"strategy_id": sid})
        assert st_del == 200 and del_res["ok"] is True
        assert del_res["custom"]["loaded_count"] == 0
    finally:
        srv.shutdown()
        srv.server_close()
        reload_user_strategies()


def test_cli_strategy_import_and_remove(tmp_path: Path):
    cfg_path = tmp_path / "runtime_config.json"
    out_buf: list[str] = []
    console = QuantDeveloperConsole(
        config_path=cfg_path,
        secrets_path=tmp_path / "secrets.json",
        kill_switch_path=tmp_path / "KILL",
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper_ledger.json",
        logs_dir=tmp_path / "logs",
        initial_lang="zh-CN",
        use_rich=False,
        print_fn=lambda text="": out_buf.append(str(text)),
    )
    tpl_file = tmp_path / "demo_cli_strat.py"
    rc_tpl = console.execute_line(f'strategy template "{tpl_file}" --json')
    assert rc_tpl == 0 and tpl_file.exists()

    out_buf.clear()
    rc_imp = console.execute_line(f'strategy import "{tpl_file}" --json')
    assert rc_imp == 0
    imp_data = json.loads("\n".join(out_buf))
    assert imp_data["ok"] is True
    sid = imp_data["strategy"]["id"]

    out_buf.clear()
    rc_rm = console.execute_line(f"strategy remove {sid} --json")
    assert rc_rm == 0
    rm_data = json.loads("\n".join(out_buf))
    assert rm_data["ok"] is True
    reload_user_strategies()


def test_onboarding_cta_guide_no_undefined_snap_reference():
    """防止 populateCtaStrategyGuide 引用未定义 snap 导致设置抽屉后续面板全部空白。"""
    root = Path(__file__).resolve().parents[2]
    ob_js = (root / "quant_system" / "dashboard" / "onboarding.js").read_text(encoding="utf-8")
    panels_js = (root / "quant_system" / "dashboard" / "app_panels.js").read_text(encoding="utf-8")
    start = ob_js.index("window.populateCtaStrategyGuide =")
    end = ob_js.index("window.applyCtaGuidePreset =", start)
    fn_body = ob_js[start:end]
    assert "snap" not in fn_body, "populateCtaStrategyGuide must not reference undefined `snap`"
    assert "populateCtaStrategyGuide(cfg, snap.strategy_catalog)" in panels_js

