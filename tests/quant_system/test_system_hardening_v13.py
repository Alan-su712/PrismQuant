"""PrismQuant × Lumen OS 系统全量架构加固与研投闭环测试套件。

覆盖 6 大工程模块：
1. SQLite WAL EventIndex 增量索引、截断自愈与超大历史 JSONL 归档；
2. Schwab OAuth2 7 天 Refresh Token 健康度与到期预警；
3. 美股盘前/盘后指数 ETF 代理涨跌标注；
4. 研究台自定义 AST 因子 → 模拟盘前向影跑 → 带 SHA-256 指纹实盘待审候选包全闭环（含 HTTP API）；
5. Dashboard Web 传输层现代化（?v=hash 防缓存注入、gzip 压缩、ETag 304 协商、SSE 事件流）；
6. 前端工程硬守卫（app_panels 拆包体量、CSS !important 上限、.rc-ev-item 防压缩、Apache 2.0 协议统一）。
"""

from __future__ import annotations

import gzip
import http.client
import json
import re
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from quant_system.broker import schwab_oauth
from quant_system.dashboard.server import create_server
from quant_system.engine.event_index import EventIndex, rotate_oversized_jsonl
from quant_system.prism_core.realtime.mtm_service import build_us_market_indices
from quant_system.research_os.service import generate_deterministic_benchmark_candles
from quant_system.research_os.shadow_paper_bridge import ShadowPaperBridge

REPO_ROOT = Path(__file__).resolve().parents[2]
DASHBOARD_DIR = REPO_ROOT / "quant_system" / "dashboard"


def test_event_index_sqlite_wal_incremental_and_rotation(tmp_path: Path) -> None:
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    day1 = logs_dir / "2026-12-01.jsonl"
    entries = [
        {"time": "2026-12-01T10:00:00+00:00", "event": "risk_reject", "data": {"symbol": "SPY", "reason": "spread too wide"}},
        {"time": "2026-12-01T10:05:00+00:00", "event": "error", "data": {"message": "BrokerError timeout"}},
    ]
    day1.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")

    idx = EventIndex(logs_dir)
    assert idx.sync_incremental() == 2
    assert idx.sync_incremental() == 0  # 无新增行不重复写入

    # 追加新行后仅增量写入 1 条
    with day1.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"time": "2026-12-01T10:10:00+00:00", "event": "kill_switch", "data": {"reason": "manual halt"}}) + "\n")
    assert idx.sync_incremental() == 1

    all_rows = idx.query_recent(limit=10, auto_sync=False)
    assert len(all_rows) == 3
    assert all_rows[-1]["event"] == "kill_switch"

    only_rejects = idx.query_recent(limit=10, event_types=["risk_reject"], auto_sync=False)
    assert len(only_rejects) == 1 and only_rejects[0]["data"]["symbol"] == "SPY"

    st = idx.stats()
    assert st["indexed"] is True and st["row_count"] == 3

    # 历史大文件安全压缩归档（且不触碰当日文件）
    archived = rotate_oversized_jsonl(
        logs_dir,
        max_bytes=50,
        now=datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc),
    )
    assert "2026-12-01.jsonl.gz" in archived
    assert not day1.exists()
    assert (logs_dir / "archive" / "2026-12-01.jsonl.gz").is_file()


def test_schwab_oauth_7day_token_health_states(tmp_path: Path, monkeypatch) -> None:
    # Linux CI 无 Windows DPAPI，测试时以恒等变换代替以便全平台稳定验证 7 天寿命逻辑
    monkeypatch.setattr(schwab_oauth, "_dpapi", lambda data, protect=True: data)
    store = tmp_path / "schwab-oauth.dpapi"
    # 1) 未配置
    h0 = schwab_oauth.get_token_health(store)
    assert h0["configured"] is False and h0["status"] == "unconfigured" and h0["needs_reauth"] is False

    # 2) 保存凭据 + 首次签发 token
    schwab_oauth._write_store({"client_id": "cid_test", "client_secret": "csec_test"}, store)
    now = time.time()
    schwab_oauth.save_token(
        {"access_token": "acc_1", "refresh_token": "rt_1", "creation_timestamp": now - 3600},
        store_path=store,
    )
    # 刚签发 1 小时 -> ok
    h_ok = schwab_oauth.get_token_health(store, now_ts=now)
    assert h_ok["configured"] is True
    assert h_ok["status"] == "ok"
    assert h_ok["needs_reauth"] is False
    assert h_ok["hours_remaining"] > 150.0

    # 6.5 天后（剩余 12 小时） -> expiring_soon
    h_soon = schwab_oauth.get_token_health(store, now_ts=now + 6.5 * 86400)
    assert h_soon["status"] == "expiring_soon" and h_soon["needs_reauth"] is True

    # 7.2 天后 -> expired
    h_exp = schwab_oauth.get_token_health(store, now_ts=now + 7.2 * 86400)
    assert h_exp["status"] == "expired" and h_exp["needs_reauth"] is True


def test_us_indices_extended_hours_etf_proxy() -> None:
    ticks = {
        "$COMPX": {"price": 24000.0, "prev_close": 24000.0, "change_pct": 0.0, "net_change": 0.0, "source": "schwab_live"},
        "QQQ": {"price": 640.0, "prev_close": 646.46, "change_pct": -1.0, "net_change": -6.46, "source": "schwab_live"},
        "$SPX": {"price": 7250.0, "prev_close": 7200.0, "change_pct": 0.69, "net_change": 50.0, "source": "schwab_live"},
        "SPY": {"price": 725.0, "prev_close": 720.0, "change_pct": 0.69, "net_change": 5.0, "source": "schwab_live"},
    }
    rows = {r["id"]: r for r in build_us_market_indices(ticks)}
    # 纳指常规点位静止但 QQQ 盘前跌 1% -> 启用透明 ETF 代理涨跌
    assert rows["nasdaq"]["is_etf_proxy_change"] is True
    assert rows["nasdaq"]["display_change_pct"] == -1.0
    assert rows["nasdaq"]["implied_net_change"] == -240.0
    # 标普常规时段已有真实涨跌 -> 不使用代理覆盖
    assert rows["sp500"]["is_etf_proxy_change"] is False
    assert rows["sp500"]["display_change_pct"] == 0.69


def test_research_factor_shadow_deploy_and_live_candidate_promotion(tmp_path: Path) -> None:
    bridge = ShadowPaperBridge(base_dir=tmp_path / "ros", warehouse_path=tmp_path / "ros" / "wh.duckdb")

    # 1) 非法 AST 公式必须安全拦截
    bad = bridge.deploy_factor_strategy({"formula": "__import__('os').system('echo x')", "market": "tradfi", "symbol": "SPY"})
    assert bad["ok"] is False

    # 2) 合法自定义因子一键部署至隔离影跑
    dep = bridge.deploy_factor_strategy({
        "formula": "ts_zscore(ts_ema(orderflow_imbalance, 6), 20)",
        "market": "tradfi",
        "symbol": "SPY",
        "interval": "15m",
        "signal_direction": 1,
        "entry_z": 0.5,
        "exit_z": 0.1,
    })
    assert dep["ok"] is True
    assert dep["recipe"]["strategy_type"] == "factor_ast"
    assert dep["recipe"]["symbol"] == "SPY"

    # 3) 用离线确定性 K 线推进一拍影跑
    bars = generate_deterministic_benchmark_candles(symbol="SPY", interval="15m", count=120)
    stepped = bridge.step_forward_paper(panel_override={"SPY": bars})
    assert stepped["ok"] is True
    assert stepped["step_count"] == 1
    assert stepped["last_signal_z"] is not None
    assert "live_promotion" in stepped

    # 4) 未满 5 步默认拦截，预览 force=True 可生成带 SHA-256 指纹且强制人工确认的实盘候选包
    blocked = bridge.promote_to_live_candidate(note="too early", force=False)
    assert blocked["ok"] is False

    promoted = bridge.promote_to_live_candidate(note="preview export", force=True)
    assert promoted["ok"] is True
    cand = promoted["candidate"]
    assert cand["status"] == "pending_human_approval"
    assert cand["requires_human_unlock"] is True
    assert len(cand["fingerprint_sha256"]) == 16
    assert len(bridge.list_live_candidates()) == 1


def test_dashboard_server_gzip_etag_version_hash_sse_and_shadow_api(tmp_path: Path) -> None:
    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper_ledger.json",
        live_ledger_path=tmp_path / "live_ledger.json",
        runtime_config_path=tmp_path / "user_config.json",
    )
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    port = srv.server_port
    base = f"http://127.0.0.1:{port}"
    try:
        # 1) HTML 自动注入 ?v=<8位hash> 防缓存版本号
        with urllib.request.urlopen(f"{base}/", timeout=5) as resp:
            html = resp.read().decode("utf-8")
            assert re.search(r'/static/styles\.css\?v=[0-9a-f]{8}', html)
            assert re.search(r'/static/risk_center\.js\?v=[0-9a-f]{8}', html)
            assert re.search(r'/static/settings_extras\.js\?v=[0-9a-f]{8}', html)

        # 2) Gzip 压缩 + ETag 304 协商
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request(
                "GET",
                "/static/app_panels.js?v=test1234",
                headers={"Host": f"127.0.0.1:{port}", "Accept-Encoding": "gzip"},
            )
            r1 = conn.getresponse()
            gz_body = r1.read()
            assert r1.status == 200
            assert r1.getheader("Content-Encoding") == "gzip"
            assert r1.getheader("Cache-Control") == "public, max-age=31536000, immutable"
            etag = r1.getheader("ETag") or ""
            assert etag.startswith('W/"')
            plain = gzip.decompress(gz_body)
            assert len(plain) > len(gz_body) * 3
        finally:
            conn.close()

        conn2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn2.request(
                "GET",
                "/static/app_panels.js?v=test1234",
                headers={"Host": f"127.0.0.1:{port}", "If-None-Match": etag},
            )
            r2 = conn2.getresponse()
            r2.read()
            assert r2.status == 304
        finally:
            conn2.close()

        # 3) 统一 SSE 实时事件流端点
        with urllib.request.urlopen(f"{base}/api/stream/events?max_events=2&interval_ms=50", timeout=5) as sse_resp:
            assert sse_resp.status == 200
            assert "text/event-stream" in (sse_resp.headers.get("Content-Type") or "")
            sse_text = sse_resp.read().decode("utf-8")
            assert sse_text.count("event: tick") == 2
            assert '"schwab_token_health"' in sse_text

        # 4) HTTP 端到端测试 /api/research/shadow/deploy-factor & live-candidates
        req_dep = urllib.request.Request(
            f"{base}/api/research/shadow/deploy-factor",
            data=json.dumps({
                "formula": "ts_zscore(ts_ema(orderflow_imbalance, 6), 20)",
                "market": "tradfi",
                "symbol": "NVDA",
                "interval": "15m",
            }).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": base,
                "X-PrismQuant-Token": srv.csrf_token,
            },
            method="POST",
        )
        with urllib.request.urlopen(req_dep, timeout=5) as r_dep:
            dep_data = json.loads(r_dep.read().decode("utf-8"))
            assert dep_data["ok"] is True and dep_data["recipe"]["symbol"] == "NVDA"

        req_pro = urllib.request.Request(
            f"{base}/api/research/shadow/promote-candidate",
            data=json.dumps({"note": "http test", "force": True}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": base,
                "X-PrismQuant-Token": srv.csrf_token,
            },
            method="POST",
        )
        with urllib.request.urlopen(req_pro, timeout=5) as r_pro:
            pro_data = json.loads(r_pro.read().decode("utf-8"))
            assert pro_data["ok"] is True and pro_data["candidate"]["requires_human_unlock"] is True

        with urllib.request.urlopen(f"{base}/api/research/shadow/live-candidates", timeout=5) as r_list:
            lst = json.loads(r_list.read().decode("utf-8"))
            assert lst["ok"] is True and len(lst["live_candidates"]) >= 1
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=3)


def test_frontend_architecture_and_license_hygiene_guards() -> None:
    css = (DASHBOARD_DIR / "styles.css").read_text(encoding="utf-8")
    html = (DASHBOARD_DIR / "index.html").read_text(encoding="utf-8")
    i18n = (DASHBOARD_DIR / "i18n.js").read_text(encoding="utf-8")

    # 1) CSS !important 上限护栏（已从 156 清减至 <= 45，禁止反弹）
    imp_count = css.count("!important")
    assert imp_count <= 45, f"styles.css !important count regressed to {imp_count} (cap=45)"

    # 2) 风控事件流卡片防 Flex 压缩截断护栏
    m_ev = re.search(r"\.rc-ev-item\s*\{([^}]+)\}", css)
    assert m_ev is not None
    ev_block = m_ev.group(1)
    assert "flex-shrink: 0" in ev_block
    assert "overflow: hidden" not in ev_block

    # 3) app_panels.js 拆包体量护栏
    assert (DASHBOARD_DIR / "app_panels.js").stat().st_size < 520_000
    assert (DASHBOARD_DIR / "risk_center.js").stat().st_size > 20_000
    assert (DASHBOARD_DIR / "settings_extras.js").stat().st_size > 20_000

    # 4) Apache License 2.0 全栈协议统一（无 MIT License 误写残留）
    assert "Apache License 2.0" in html and "MIT License" not in html
    assert "MIT License" not in i18n
    assert "function tFmt(" in i18n

    # 5) 5 个外语语言包严守顶层键契约且同步 Apache License 2.0
    for code in ("de", "es", "fr", "ja", "ko"):
        data = json.loads((DASHBOARD_DIR / "locales" / f"{code}.json").read_text(encoding="utf-8"))
        assert set(data.keys()) == {"lang", "keys", "phrases"}
        assert "Apache License 2.0" in data["keys"]["ft_copyright_txt"]
        assert "MIT License" not in data["keys"]["ft_copyright_txt"]
