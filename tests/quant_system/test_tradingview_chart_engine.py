"""TradingView 双内核（Lightweight Charts v5 离线内置 + Advanced Charts BYOL 安全托管）单元测试。"""

from __future__ import annotations

import http.client
import json
import threading
import urllib.request
from pathlib import Path

from quant_system.dashboard.server import DASHBOARD_DIR, create_server
from quant_system.runtime_config import UserRuntimeConfig, load_runtime_config, save_runtime_config


def test_vendor_lightweight_charts_bundle_and_license_present() -> None:
    vendor_dir = DASHBOARD_DIR / "vendor"
    js_file = vendor_dir / "lightweight-charts.standalone.production.js"
    lic_file = vendor_dir / "LIGHTWEIGHT_CHARTS_LICENSE.txt"
    assert js_file.is_file() and js_file.stat().st_size > 100_000
    assert lic_file.is_file()
    assert "Apache License" in lic_file.read_text(encoding="utf-8")


def test_runtime_config_chart_engine_validation_and_persistence(tmp_path: Path) -> None:
    cfg_path = tmp_path / "runtime_config.json"
    cfg = UserRuntimeConfig(chart_engine="tv_advanced_byol")
    assert cfg.chart_engine == "tv_advanced_byol"
    save_runtime_config(cfg, cfg_path)
    loaded = load_runtime_config(cfg_path)
    assert loaded.chart_engine == "tv_advanced_byol"

    bad = UserRuntimeConfig(chart_engine="evil_unknown_engine")
    assert bad.chart_engine == "lightweight"


def test_tv_lightweight_static_and_byol_security_boundaries(tmp_path: Path) -> None:
    cfg_path = tmp_path / "runtime_config.json"
    save_runtime_config(UserRuntimeConfig(chart_engine="tv_advanced_byol"), cfg_path)
    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper_ledger.json",
        live_ledger_path=tmp_path / "live_ledger.json",
        runtime_config_path=cfg_path,
    )
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        # 1. 离线 Lightweight Charts v5 资产正常返回
        with urllib.request.urlopen(f"{base}/static/vendor/lightweight-charts.standalone.production.js", timeout=5) as resp:
            assert resp.status == 200
            assert resp.headers.get("Content-Type") == "application/javascript; charset=utf-8"
            assert len(resp.read()) > 100_000

        # 2. 未安装 BYOL 时，即使配置了 tv_advanced_byol，effective_engine 仍安全回退 lightweight
        with urllib.request.urlopen(f"{base}/api/chart/tv-advanced/status", timeout=5) as resp:
            st = json.loads(resp.read().decode("utf-8"))
            assert st["ok"] is True
            assert st["lightweight_ready"] is True
            assert st["byol_installed"] is False
            assert st["configured_engine"] == "tv_advanced_byol"
            assert st["effective_engine"] == "lightweight"

        # 3. 模拟用户本机放入官方 charting_library/
        byol_lib = tmp_path / "tradingview_advanced" / "charting_library"
        byol_lib.mkdir(parents=True, exist_ok=True)
        (byol_lib / "charting_library.standalone.js").write_text("window.TradingView={widget:function(){}};", encoding="utf-8")
        (byol_lib / "evil.py").write_text("print('nope')", encoding="utf-8")
        (tmp_path / "secret.js").write_text("SECRET=1", encoding="utf-8")

        with urllib.request.urlopen(f"{base}/api/chart/tv-advanced/status", timeout=5) as resp:
            st2 = json.loads(resp.read().decode("utf-8"))
            assert st2["byol_installed"] is True
            assert st2["effective_engine"] == "tv_advanced_byol"
            assert st2["byol_entry"] == "/tv-advanced/charting_library/charting_library.standalone.js"
            assert st2["byol_file_count"] >= 1

        # 4. 合法 BYOL 资产返回 200 且允许同源 iframe 嵌入
        with urllib.request.urlopen(f"{base}/tv-advanced/charting_library/charting_library.standalone.js", timeout=5) as resp:
            assert resp.status == 200
            assert resp.headers.get("X-Frame-Options") == "SAMEORIGIN"
            assert "frame-ancestors 'self'" in (resp.headers.get("Content-Security-Policy") or "")
            assert b"TradingView" in resp.read()

        # 5. 安全红线：阻断路径穿越（含 URL 编码 %2e%2e）与非法扩展名
        for bad_path in (
            "/tv-advanced/../secret.js",
            "/tv-advanced/%2e%2e/secret.js",
            "/tv-advanced/charting_library/../../secret.js",
            "/tv-advanced/charting_library/evil.py",
        ):
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
            try:
                conn.request("GET", bad_path, headers={"Host": f"127.0.0.1:{srv.server_port}"})
                r = conn.getresponse()
                r.read()
                assert r.status == 403, f"Expected 403 for {bad_path}, got {r.status}"
            finally:
                conn.close()
    finally:
        srv.shutdown()
        srv.server_close()
