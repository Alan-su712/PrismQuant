"""PrismQuant「剃刀计划（Project Razor）」性能优化全离线验收测试套件。"""

from __future__ import annotations

import gzip
import http.client
import json
import re
import threading
import time
from datetime import date, datetime, timezone
from pathlib import Path

from quant_system.calendar import is_trading_day, nyse_holidays
from quant_system.dashboard.server import STATIC_ASSET_MAP, create_server
from quant_system.engine.journal import Journal

REPO_ROOT = Path(__file__).resolve().parents[2]
DASHBOARD_DIR = REPO_ROOT / "quant_system" / "dashboard"


def test_nyse_holidays_cached_and_mutation_safe() -> None:
    """nyse_holidays 返回可变拷贝防污染，且高频 is_trading_day 调用命中 LRU 缓存。"""
    h1 = nyse_holidays(2026)
    fake_day = date(2026, 7, 15)
    h1.add(fake_day)
    h2 = nyse_holidays(2026)
    assert fake_day not in h2
    assert is_trading_day(fake_day) is True

    t0 = time.perf_counter()
    hits = 0
    for _ in range(5000):
        if is_trading_day(fake_day):
            hits += 1
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert hits == 5000
    assert elapsed_ms < 250.0


def test_journal_recent_cache_invalidates_on_append(tmp_path: Path) -> None:
    """Journal.recent_events / recent_trade_events 命中只读缓存，文件追加写入后立即失效。"""
    logs_dir = tmp_path / "logs"
    j = Journal(logs_dir)
    t0 = datetime(2026, 12, 12, 14, 0, 0, tzinfo=timezone.utc)
    j.record("fill", {"symbol": "SPY", "qty": 1}, now=t0)
    j.record("heartbeat", {"ok": True}, now=t0)

    ev1 = j.recent_events(limit=10)
    ev2 = j.recent_events(limit=10)
    assert len(ev1) == 2
    assert ev2 == ev1

    tr1 = j.recent_trade_events(limit=10)
    assert len(tr1) == 1 and tr1[0]["event"] == "fill"

    # 追加一条新成交，必须穿透缓存立即返回最新 2 条成交
    t1 = datetime(2026, 12, 12, 14, 5, 0, tzinfo=timezone.utc)
    j.record("order", {"symbol": "QQQ", "qty": 2}, now=t1)
    tr2 = j.recent_trade_events(limit=10)
    ev3 = j.recent_events(limit=10)
    assert len(tr2) == 2 and tr2[-1]["event"] == "order"
    assert len(ev3) == 3 and ev3[-1]["event"] == "order"


def test_server_html_precache_immutable_assets_keepalive_and_etag_304(tmp_path: Path) -> None:
    """验证首页预缓存、?v= immutable 强缓存（裸路径保留 no-store）、HTTP/1.1 Keep-Alive 与 /api/status 304。"""
    st_p = tmp_path / "status.json"
    pl_p = tmp_path / "paper_ledger.json"
    ll_p = tmp_path / "live_ledger.json"
    st_p.write_text(json.dumps({"mode": "paper", "equity": 10000.0}), encoding="utf-8")
    pl_p.write_text(json.dumps({"initial_capital": 10000.0, "cash": 10000.0}), encoding="utf-8")

    srv = create_server(
        "127.0.0.1",
        0,
        status_path=st_p,
        paper_ledger_path=pl_p,
        live_ledger_path=ll_p,
        logs_dir=tmp_path / "logs",
        runtime_config_path=tmp_path / "rt.json",
        secrets_path=tmp_path / "sec.bin",
        enable_background_feeds=False,
    )
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    port = srv.server_port
    host_hdr = f"127.0.0.1:{port}"
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        # 1) 首页预缓存 + gzip + Keep-Alive
        conn.request("GET", "/", headers={"Host": host_hdr, "Accept-Encoding": "gzip"})
        r_root = conn.getresponse()
        raw_root = r_root.read()
        assert r_root.status == 200
        assert r_root.getheader("Content-Encoding") == "gzip"
        assert r_root.getheader("Cache-Control") == "no-store"
        assert (r_root.getheader("Connection") or "").lower() == "keep-alive"
        sock_after_first = conn.sock
        html_txt = gzip.decompress(raw_root).decode("utf-8")
        assert srv.csrf_token in html_txt

        # 2) 带内容指纹 ?v= 的资产在同一 TCP 连接上复用，且返回 immutable 强缓存
        conn.request("GET", "/static/styles.css?v=deadbeef", headers={"Host": host_hdr, "Accept-Encoding": "gzip"})
        r_imm = conn.getresponse()
        _ = r_imm.read()
        assert r_imm.status == 200
        assert conn.sock is sock_after_first
        assert r_imm.getheader("Cache-Control") == "public, max-age=31536000, immutable"

        # 3) 裸路径保留 no-store 契约
        conn.request("GET", "/static/styles.css", headers={"Host": host_hdr, "Accept-Encoding": "gzip"})
        r_bare = conn.getresponse()
        _ = r_bare.read()
        assert r_bare.status == 200
        assert conn.sock is sock_after_first
        assert r_bare.getheader("Cache-Control") == "no-store"

        # 4) /api/status 返回弱 ETag，再次请求携 If-None-Match 命中 304 零字节体
        conn.request("GET", "/api/status", headers={"Host": host_hdr, "Accept-Encoding": "gzip"})
        r_st1 = conn.getresponse()
        body_st1 = r_st1.read()
        etag = r_st1.getheader("ETag") or ""
        assert r_st1.status == 200
        assert etag.startswith('W/"')
        assert len(body_st1) > 100

        conn.request("GET", "/api/status", headers={"Host": host_hdr, "If-None-Match": etag})
        r_st2 = conn.getresponse()
        body_st2 = r_st2.read()
        assert r_st2.status == 304
        assert body_st2 == b""
        assert conn.sock is sock_after_first
    finally:
        conn.close()
        srv.shutdown()
        srv.server_close()
        th.join(timeout=3)


def test_frontend_defer_and_visibility_throttling_guards() -> None:
    """验证死资源清理、9 枚核心脚本全部 defer、后台休眠/304/可见域剪枝与 CSS 隔离约束。"""
    assert "/static/frontier_lab.js" not in STATIC_ASSET_MAP

    html = (DASHBOARD_DIR / "index.html").read_text(encoding="utf-8")
    external_scripts = re.findall(r'<script([^>]+src="/static/[^"]+\.js"[^>]*)>', html)
    assert len(external_scripts) == 9
    assert all("defer" in tag for tag in external_scripts)
    assert '<link rel="preload" href="/static/styles.css" as="style">' in html

    app_core = (DASHBOARD_DIR / "app_core.js").read_text(encoding="utf-8")
    assert "document.hidden" in app_core
    assert "'If-None-Match': _lastStatusEtag" in app_core
    assert "res.status === 304" in app_core
    assert "window.pqFlushDeferredUsRender" in app_core

    css = (DASHBOARD_DIR / "styles.css").read_text(encoding="utf-8")
    assert css.count("!" + "important") <= 45
    assert "content-visibility: auto;" in css
    assert ".settings-pane:not(.active)" in css
