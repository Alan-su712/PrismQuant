"""全面回归单测：覆盖 8 组审计修复缺陷，逐项锁定防回归边界。"""

from __future__ import annotations

import json
import math
import os
import socket
import struct
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from quant_system.backtest import cta_cache
from quant_system.backtest.runner import run_cta_backtest
from quant_system.harness.plugin_sandbox import (
    PluginSandbox,
    SandboxLimits,
    SandboxPermissionError,
)
from quant_system.ops import go_live, init_supervisor as svc, soak
from quant_system.prism_core.alpha_x import live_reconcile as lr
from quant_system.prism_core.alpha_x.queue_sim import QueueAwarePerpSimulator
from quant_system.prism_core.realtime.binance_user_stream import BinanceUserDataStream
from quant_system.prism_core.realtime.ws_private_exec import (
    OrderFillEvent,
    PositionSyncEvent,
    parse_private_ws_event,
)
from quant_system.research_os.hmm_regime import (
    _map_states_to_semantics,
    _rolling_std as hmm_rolling_std,
    fit_hmm_regimes,
)
from quant_system.research_os.orderflow_features import (
    _rolling_shannon_entropy,
    _rolling_std as of_rolling_std,
    extract_microstructure_features,
)
from quant_system.runtime_config import UserRuntimeConfig


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _srv_frame(payload: str | bytes, opcode: int = 0x1, *, fin: bool = True) -> bytes:
    raw = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
    first_byte = (0x80 if fin else 0x00) | (opcode & 0x0F)
    header = bytearray([first_byte])
    n = len(raw)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", n))
    return bytes(header) + raw


HANDSHAKE_OK = b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n"


class _FakeSocket:
    def __init__(self, script: list[bytes]) -> None:
        self._script = list(script)
        self.sent = bytearray()
        self.closed = False

    def settimeout(self, value: float) -> None:
        self.timeout = value

    def sendall(self, data: bytes) -> None:
        self.sent.extend(data)

    def recv(self, n: int) -> bytes:
        if self._script:
            return self._script.pop(0)
        time.sleep(0.01)
        raise socket.timeout("timeout")

    def close(self) -> None:
        self.closed = True


def _make_plugin(tmp_path: Path, *, permissions: tuple[str, ...], imports: str, risk: str) -> Path:
    target = tmp_path / "p_audit"
    target.mkdir(parents=True, exist_ok=True)
    (target / "plugin.json").write_text(
        json.dumps(
            {
                "plugin_id": "audit.demo",
                "name": "AuditDemo",
                "version": "1.0.0",
                "kind": "risk_hook",
                "permissions": list(permissions),
            }
        ),
        encoding="utf-8",
    )
    body = "\n".join(
        [
            imports,
            '_MANIFEST = type("M", (), {"plugin_id": "audit.demo", "kind": "risk_hook"})',
            "class AuditPlugin:",
            "    manifest = _MANIFEST",
            "    def health(self): return {'ok': True}",
            "    def evaluate_risk(self, intent):",
            *[f"        {line}" for line in risk.splitlines()],
            "def register_plugins(registry):",
            "    registry.register(AuditPlugin())",
            "",
        ]
    )
    (target / "plugin.py").write_text(body, encoding="utf-8")
    return target


def _make_candles(n: int = 120, *, seed: int = 42) -> list[dict[str, Any]]:
    rng = np.random.default_rng(seed)
    price = 100.0
    rows: list[dict[str, Any]] = []
    for i in range(n):
        drift = 0.002 if i < n // 3 else (-0.002 if i < 2 * n // 3 else 0.0)
        ret = drift + float(rng.normal(0.0, 0.01))
        nxt = max(1.0, price * math.exp(ret))
        hi = max(price, nxt) * (1.0 + abs(float(rng.normal(0.0, 0.004))))
        lo = min(price, nxt) * max(0.5, 1.0 - abs(float(rng.normal(0.0, 0.004))))
        rows.append(
            {
                "t": 1_700_000_000_000 + i * 900_000,
                "o": price,
                "h": hi,
                "l": lo,
                "c": nxt,
                "v": float(100.0 + rng.uniform(10.0, 500.0)),
            }
        )
        price = nxt
    return rows


# ---------------------------------------------------------------------------
# 1. 沙箱安全 (sandbox_worker.py + plugin_sandbox.py)
# ---------------------------------------------------------------------------
def test_sandbox_blocks_os_open_write_bypass_and_mutation_and_udp_and_listdir(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    victim = app_dir / "victim.txt"
    victim.write_text("keep-me", encoding="utf-8")
    outside_file = outside_dir / "secret.txt"
    outside_file.write_text("top-secret", encoding="utf-8")

    plugin_dir = _make_plugin(
        tmp_path,
        permissions=("market:read",),
        imports="import os, socket",
        risk=f"""
results = {{}}
for name, fn in [
    ("os_open_write", lambda: os.close(os.open({str(app_dir / 'bypass.txt')!r}, os.O_WRONLY | os.O_CREAT))),
    ("os_truncate", lambda: os.truncate({str(victim)!r}, 0)),
    ("os_chmod", lambda: os.chmod({str(victim)!r}, 0o600)),
    ("os_link", lambda: os.link({str(victim)!r}, {str(app_dir / 'linked.txt')!r})),
    ("os_symlink", lambda: os.symlink({str(victim)!r}, {str(app_dir / 'sym.txt')!r})),
    ("socket_sendto", lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b'x', ('127.0.0.1', 9))),
    ("listdir_app", lambda: os.listdir({str(app_dir)!r})),
    ("scandir_outside", lambda: list(os.scandir({str(outside_dir)!r}))),
]:
    try:
        fn()
        results[name] = "ALLOWED"
    except PermissionError:
        results[name] = "DENIED"
    except Exception as exc:
        results[name] = f"OTHER:{{type(exc).__name__}}"
results["listdir_plugin_dir"] = "ALLOWED" if "plugin.py" in os.listdir(os.path.dirname(__file__)) else "BAD"
return results
""",
    )
    sb = PluginSandbox(
        plugin_dir,
        app_dir=app_dir,
        permissions=("market:read",),
        limits=SandboxLimits(invoke_timeout_s=6.0, startup_timeout_s=20.0),
    )
    with sb:
        res = sb.call("evaluate_risk", {})
    for key in (
        "os_open_write",
        "os_truncate",
        "os_chmod",
        "os_link",
        "os_symlink",
        "socket_sendto",
        "listdir_app",
        "scandir_outside",
    ):
        assert res[key] == "DENIED", f"{key} should be DENIED, got {res[key]}"
    assert res["listdir_plugin_dir"] == "ALLOWED"
    assert not (app_dir / "bypass.txt").exists()
    assert victim.read_text(encoding="utf-8") == "keep-me"


def test_sandbox_host_fs_read_text_resolves_relative_to_app_dir(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    docs_dir = app_dir / "docs"
    docs_dir.mkdir(parents=True)
    (docs_dir / "note.txt").write_text("hello-app", encoding="utf-8")
    outside = tmp_path / "escape.txt"
    outside.write_text("forbidden", encoding="utf-8")
    plugin_dir = _make_plugin(
        tmp_path,
        permissions=("market:read", "fs:read"),
        imports="",
        risk="return {'ok': True}",
    )
    sb = PluginSandbox(plugin_dir, app_dir=app_dir, permissions=("market:read", "fs:read"))
    res = sb._default_host_result("fs.read_text", {"path": "docs/note.txt"})  # noqa: SLF001
    assert res["text"] == "hello-app"
    with pytest.raises(SandboxPermissionError):
        sb._default_host_result("fs.read_text", {"path": "../escape.txt"})  # noqa: SLF001


def test_sandbox_kill_worker_waits_and_closes_pipes(tmp_path: Path) -> None:
    plugin_dir = _make_plugin(tmp_path, permissions=("market:read",), imports="", risk="return {}")
    sb = PluginSandbox(plugin_dir, app_dir=tmp_path, permissions=("market:read",))

    class _FakePipe:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    class _FakeProc:
        def __init__(self) -> None:
            self.killed = False
            self.waited_timeout: float | None = None
            self.stdin = _FakePipe()
            self.stdout = _FakePipe()
            self.stderr = _FakePipe()

        def poll(self):
            return None if not self.killed else -9

        def kill(self) -> None:
            self.killed = True

        def wait(self, timeout: float | None = None) -> int:
            self.waited_timeout = timeout
            return -9

    fake = _FakeProc()
    sb._proc = fake  # type: ignore[assignment]  # noqa: SLF001
    sb._kill_worker()  # noqa: SLF001
    assert fake.killed is True
    assert fake.waited_timeout == pytest.approx(2.0)
    assert fake.stdin.closed and fake.stdout.closed and fake.stderr.closed


# ---------------------------------------------------------------------------
# 2. Binance 私有 WS 与实盘对账
# ---------------------------------------------------------------------------
def test_binance_stream_order_update_never_marks_empty_positions_fresh() -> None:
    stream = BinanceUserDataStream(
        api_key="k",
        rest_call=lambda m, p: {"listenKey": "lk-1"},
        connect_fn=lambda h, p, t: _FakeSocket([]),
    )
    now_ms = int(time.time() * 1000)
    stream.apply_events(
        [
            OrderFillEvent(
                venue="binance",
                symbol="BTCUSDT",
                order_id="1001",
                client_order_id="c1",
                side="BUY",
                status="FILLED",
                filled_qty=1.0,
                avg_price=50000.0,
                is_maker=False,
                event_ts_ms=now_ms,
            )
        ]
    )
    assert stream.last_event_ts_ms() == now_ms
    assert stream.positions_synced is False
    assert stream.is_fresh(60.0) is False
    assert stream.is_fresh(60.0, require_synced=True) is False

    # 显式 seed_positions 后才具备仓位基线同步
    stream.seed_positions({"BTCUSDT": {"side": "LONG", "quantity": 1.0}}, ts_ms=now_ms)
    assert stream.positions_synced is True
    assert stream.is_fresh(60.0, require_synced=True) is True


def test_binance_stream_hedge_mode_does_not_overwrite_legs() -> None:
    stream = BinanceUserDataStream(
        api_key="k",
        rest_call=lambda m, p: {"listenKey": "lk-1"},
        connect_fn=lambda h, p, t: _FakeSocket([]),
    )
    # 先开仓，一秒后平掉空仓。两条回报都必须已发生。
    now_ms = int(time.time() * 1000) - 1000
    msg_open = {
        "e": "ACCOUNT_UPDATE",
        "E": now_ms,
        "a": {
            "P": [
                {"s": "BTCUSDT", "pa": "2.0", "ep": "50000", "up": "10", "ps": "LONG"},
                {"s": "BTCUSDT", "pa": "-0.5", "ep": "51000", "up": "5", "ps": "SHORT"},
            ]
        },
    }
    stream.apply_events(parse_private_ws_event("binance", msg_open))
    legs = stream.positions_legs_snapshot()
    assert ("BTCUSDT", "LONG") in legs and ("BTCUSDT", "SHORT") in legs
    assert legs[("BTCUSDT", "LONG")]["quantity"] == pytest.approx(2.0)
    assert legs[("BTCUSDT", "SHORT")]["quantity"] == pytest.approx(0.5)

    # SHORT 腿平仓归零，绝不能覆盖删掉 LONG 腿
    msg_close_short = {
        "e": "ACCOUNT_UPDATE",
        "E": now_ms + 1000,
        "a": {"P": [{"s": "BTCUSDT", "pa": "0", "ep": "0", "up": "0", "ps": "SHORT"}]},
    }
    stream.apply_events(parse_private_ws_event("binance", msg_close_short))
    snap = stream.positions_snapshot()
    assert "BTCUSDT" in snap
    assert snap["BTCUSDT"]["side"] == "LONG"
    assert snap["BTCUSDT"]["quantity"] == pytest.approx(2.0)


def test_binance_stream_handshake_leftover_fragmented_frames_and_listen_key_expired() -> None:
    rest_calls: list[tuple[str, str]] = []
    got_events: list[Any] = []
    got_second = threading.Event()
    now_ms = int(time.time() * 1000) - 2000

    first_payload = json.dumps(
        {
            "e": "ACCOUNT_UPDATE",
            "E": now_ms,
            "a": {"P": [{"s": "ETHUSDT", "pa": "3.0", "ep": "3000", "up": "1"}]},
        }
    ).encode("utf-8")
    part1 = first_payload[:20]
    part2 = first_payload[20:]

    expired_payload = json.dumps({"e": "listenKeyExpired", "E": now_ms + 500})
    second_payload = json.dumps(
        {
            "e": "ACCOUNT_UPDATE",
            "E": now_ms + 2000,
            "a": {"P": [{"s": "SOLUSDT", "pa": "10.0", "ep": "150", "up": "2"}]},
        }
    )

    # 第 1 次连接：101 响应与分片第 1 帧拼在同一个 TCP 包里（测试 leftover），中间穿插 Ping，随后分片终帧，随后 listenKeyExpired
    sock1 = _FakeSocket(
        [
            HANDSHAKE_OK + _srv_frame(part1, opcode=0x1, fin=False),
            _srv_frame(b"hb", opcode=0x9, fin=True),
            _srv_frame(part2, opcode=0x0, fin=True),
            _srv_frame(expired_payload, opcode=0x1, fin=True),
        ]
    )
    sock2 = _FakeSocket([HANDSHAKE_OK + _srv_frame(second_payload, opcode=0x1, fin=True)])
    sockets = [sock1, sock2]
    conn_idx = {"n": 0}

    def rest(method: str, path: str) -> dict[str, Any]:
        rest_calls.append((method, path))
        return {"listenKey": f"lk-{len(rest_calls)}"}

    def connect(host: str, port: int, timeout: float) -> _FakeSocket:
        idx = conn_idx["n"]
        conn_idx["n"] += 1
        return sockets[min(idx, len(sockets) - 1)]

    def on_ev(evs: list[Any]) -> None:
        got_events.extend(evs)
        if any(getattr(e, "symbol", "") == "SOLUSDT" for e in evs):
            got_second.set()

    stream = BinanceUserDataStream(
        api_key="k",
        rest_call=rest,
        connect_fn=connect,
        on_event=on_ev,
        recv_timeout_s=0.05,
        keepalive_seconds=3600.0,
    )
    stream.start()
    try:
        assert got_second.wait(5.0), "listenKeyExpired 后未能重建 listenKey 并重连收到新事件"
        # 验证第 1 次连接的分片帧确实被重组解析过，且断线重连后旧 ETHUSDT 已清空
        assert any(getattr(e, "symbol", "") == "ETHUSDT" for e in got_events)
        snap = stream.positions_snapshot()
        assert "ETHUSDT" not in snap
        assert snap["SOLUSDT"]["quantity"] == pytest.approx(10.0)
        # listenKey 至少 POST 了 2 次（初始 + expired 后重建）
        post_calls = [c for c in rest_calls if c[0] == "POST"]
        assert len(post_calls) >= 2
    finally:
        stream.stop(timeout=2.0)


def test_binance_stream_orders_cache_bounded_evicts_oldest_terminal() -> None:
    stream = BinanceUserDataStream(
        api_key="k",
        rest_call=lambda m, p: {"listenKey": "lk"},
        connect_fn=lambda h, p, t: _FakeSocket([]),
    )
    events = [
        OrderFillEvent(
            venue="binance",
            symbol="BTCUSDT",
            order_id=f"term_{i}",
            client_order_id=f"c_{i}",
            side="BUY",
            status="FILLED",
            filled_qty=1.0,
            avg_price=100.0,
            is_maker=True,
            event_ts_ms=1000 + i,
        )
        for i in range(1050)
    ]
    # 夹入 1 条活跃订单（NEW），不应被已终结订单挤掉
    events.insert(
        0,
        OrderFillEvent(
            venue="binance",
            symbol="BTCUSDT",
            order_id="active_new",
            client_order_id="c_active",
            side="BUY",
            status="NEW",
            filled_qty=0.0,
            avg_price=100.0,
            is_maker=True,
            event_ts_ms=500,
        ),
    )
    stream.apply_events(events)
    orders = stream.orders_snapshot()
    assert len(orders) == 1000
    assert "active_new" in orders
    assert "term_0" not in orders
    assert "term_1049" in orders


def test_live_reconcile_seeds_private_ws_merges_incrementally_and_handles_degraded_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lr.reset_reconcile_throttle()
    stream = BinanceUserDataStream(
        api_key="k",
        rest_call=lambda m, p: {"listenKey": "lk"},
        connect_fn=lambda h, p, t: _FakeSocket([]),
    )
    monkeypatch.setattr(lr, "_get_private_stream", lambda v, k, s: stream)

    # 1) 未同步基线时：先用 REST seed_positions，不整表覆空
    rep1 = lr.maybe_reconcile_live_positions(
        venue="binance",
        account_summary={
            "positions": [
                {"symbol": "BTCUSDT", "side": "LONG", "quantity": 1.0},
                {"symbol": "ETHUSDT", "side": "SHORT", "quantity": 2.0},
            ]
        },
        local_positions={
            "BTCUSDT": {"side": "LONG", "quantity": 1.0},
            "ETHUSDT": {"side": "SHORT", "quantity": 2.0},
        },
        enabled=True,
        private_ws=True,
        api_key="k",
        now=1000.0,
    )
    assert rep1 is not None and rep1["in_sync"] is True
    assert stream.positions_synced is True

    # 2) WS 仅推送 BTCUSDT 增量变更，合并后保留 ETHUSDT 不被清空
    stream.apply_events(
        [
            PositionSyncEvent(
                venue="binance",
                symbol="BTCUSDT",
                side="LONG",
                quantity=1.5,
                entry_price=50000.0,
                unrealized_pnl=0.0,
                event_ts_ms=1_099_000,  # 与两次对账使用同一时钟，落在第 1000 和 1100 秒之间。
            )
        ]
    )
    rep2 = lr.maybe_reconcile_live_positions(
        venue="binance",
        account_summary={
            "positions": [
                {"symbol": "BTCUSDT", "side": "LONG", "quantity": 1.0},
                {"symbol": "ETHUSDT", "side": "SHORT", "quantity": 2.0},
            ]
        },
        local_positions={
            "BTCUSDT": {"side": "LONG", "quantity": 1.5},
            "ETHUSDT": {"side": "SHORT", "quantity": 2.0},
        },
        enabled=True,
        private_ws=True,
        api_key="k",
        now=1100.0,
    )
    assert rep2 is not None
    assert rep2["exchange_source"] == "private_ws"
    assert rep2["in_sync"] is True

    # 3) REST 降级返回缺失 "positions" 键且无私有 WS 时，显式跳过且绝不触发 KILL_SWITCH
    kill_p = tmp_path / "KILL_SWITCH"
    rep3 = lr.maybe_reconcile_live_positions(
        venue="binance",
        account_summary={"status": "degraded", "error": "timeout"},
        local_positions={"BTCUSDT": {"side": "LONG", "quantity": 1.0}},
        kill_switch_path=kill_p,
        enabled=True,
        kill_on_critical=True,
        private_ws=False,
        now=1200.0,
    )
    assert rep3 is not None
    assert rep3["degraded"] is True
    assert rep3["skipped"] is True
    assert rep3["kill_switch_triggered"] is False
    assert not kill_p.exists()


# ---------------------------------------------------------------------------
# 3. 上线门禁与浸泡 (soak.py + go_live.py)
# ---------------------------------------------------------------------------
def test_soak_58pct_equity_drawdown_fails_and_dedup_and_cumulative_trades(tmp_path: Path) -> None:
    # 1) collect_from_ledger 补全 kill_events + reconcile_drifts
    ledger = tmp_path / "ledger.json"
    ledger.write_text(
        json.dumps(
            {
                "equity": 9000.0,
                "trades": 12,
                "kill_switch_events": 2,
                "reconciliation_drifts": 3,
            }
        ),
        encoding="utf-8",
    )
    rec = soak.collect_from_ledger(ledger)
    assert rec.kill_events == 2
    assert rec.reconcile_drifts == 3
    assert rec.trades_cumulative is True

    # 2) 跨日 equity 从 10000 跌至 4200（亏 58%），即使每日上报 max_drawdown_pct=0 也必 FAIL
    dd_records = [
        soak.build_record(
            trading_date=f"2026-11-{i + 1:02d}",
            equity=10_000.0 - i * 200.0,  # 第 30 天 = 4200.0 -> 回撤 58%
            trades=1,
            max_drawdown_pct=0.0,
        )
        for i in range(30)
    ]
    verdict_dd = soak.evaluate_soak(dd_records, min_days=30, max_drawdown_pct=12.0)
    assert verdict_dd["ok"] is False
    assert verdict_dd["max_drawdown_pct"] == pytest.approx(58.0, abs=1e-4)
    assert verdict_dd["criteria"]["max_drawdown"] is False

    # 3) 同日重复记录按 date 去重（取最新一条）
    dup_records = [
        soak.build_record(trading_date="2026-11-01", equity=10_000.0, trades=1),
        soak.build_record(trading_date="2026-11-01", equity=10_100.0, trades=5),
    ]
    verdict_dup = soak.evaluate_soak(dup_records, min_days=2, min_trades=1)
    assert verdict_dup["days"] == 1
    assert verdict_dup["total_trades"] == 5

    # 4) 累计成交快照（1..15）不应被重复求和虚增到 120 笔，应识别为 15 笔 (< 20 FAIL)
    cum_records = [
        soak.build_record(
            trading_date=f"2026-11-{i + 1:02d}",
            equity=10_000.0 + i,
            trades=min(15, 1 + i // 2),
        )
        for i in range(30)
    ]
    verdict_cum = soak.evaluate_soak(cum_records, min_days=30, min_trades=20)
    assert verdict_cum["total_trades"] == 15
    assert verdict_cum["ok"] is False
    assert verdict_cum["criteria"]["min_trades"] is False


def test_go_live_validates_dd_stop_interval_kill_on_critical_and_soak_dd_alignment(tmp_path: Path) -> None:
    cfg = UserRuntimeConfig()
    cfg.crypto_live_max_dd_stop_pct = 0.0
    cfg.futures_live_capital_cap_usd = 50.0
    assert go_live._risk_caps_check(cfg).ok is False  # noqa: SLF001

    cfg.crypto_reconcile_enabled = True
    cfg.crypto_reconcile_interval_seconds = 0.0
    cfg.crypto_reconcile_kill_on_critical = True
    assert go_live._reconcile_check(cfg).ok is False  # noqa: SLF001

    cfg.crypto_reconcile_interval_seconds = 30.0
    cfg.crypto_reconcile_kill_on_critical = False
    assert go_live._reconcile_check(cfg).ok is False  # noqa: SLF001

    # soak 回撤阈值统一为 min(12.0, cfg.crypto_live_max_dd_stop_pct)
    app_dir = tmp_path / "app"
    for i in range(30):
        soak.write_record(
            soak.build_record(
                trading_date=f"2026-11-{i + 1:02d}",
                equity=10_000.0,
                trades=1,
                max_drawdown_pct=15.0,  # 超过 soak.DEFAULT_MAX_DRAWDOWN_PCT=12.0
            ),
            app_dir=app_dir,
        )
    cfg.crypto_live_max_dd_stop_pct = 20.0
    assert go_live._soak_check(app_dir, 30, cfg).ok is False  # noqa: SLF001


# ---------------------------------------------------------------------------
# 4. M1 监督器 (init_supervisor.py)
# ---------------------------------------------------------------------------
def test_init_supervisor_healthy_persist_retry_restart_and_nonblocking_schedule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _FakeProc:
        pid = os.getpid()

        def poll(self):
            return None

        def terminate(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            return 0

    sup = svc.InitSupervisor(app_dir=tmp_path, popen=lambda *a, **kw: _FakeProc())
    spec = svc.ServiceSpec(name="paper", argv=["python", "-c", "pass"])
    sup.start(spec, attach=False)

    # healthy() 不再触发 AttributeError
    assert sup.healthy("paper") is True
    assert sup.healthy("nonexistent") is False

    # restart() 保留递增后的 restarts 与 started_at 并重新落盘
    new_state, delay = sup.restart(spec, timestamp=1_700_000_123.0)
    assert delay == pytest.approx(2.0)
    assert new_state.restarts == 1
    assert new_state.started_at == pytest.approx(1_700_000_123.0)
    persisted = svc.read_state(tmp_path)
    assert persisted["services"]["paper"]["restarts"] == 1
    assert persisted["services"]["paper"]["started_at"] == pytest.approx(1_700_000_123.0)

    # persist() 在瞬时 PermissionError 时自动重试成功
    real_replace = os.replace
    attempts = {"n": 0}

    def flaky_replace(src, dst):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise PermissionError("transient lock")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", flaky_replace)
    sup.persist()
    assert attempts["n"] == 2

    # poll() 捕获 persist OSError 不拖垮主循环
    monkeypatch.setattr(sup, "persist", lambda: (_ for _ in ()).throw(OSError("disk busy")))
    assert len(sup.poll()) == 1

    # 非阻塞退避调度
    scheduled = sup.schedule_restart("paper", now=100.0)
    assert scheduled is not None
    d, deadline = scheduled
    assert d == pytest.approx(4.0)  # restarts == 1 -> 4s
    assert sup.due_restarts(now=102.0) == []
    assert sup.due_restarts(now=deadline) == ["paper"]


# ---------------------------------------------------------------------------
# 5. HMM 因果性与标签语义 (hmm_regime.py)
# ---------------------------------------------------------------------------
def test_hmm_rolling_std_causal_and_causal_only_and_empty_state_and_nan() -> None:
    arr1 = np.array([0.0, 0.01, -0.01, 0.02, -0.015, 0.005, 0.01, -0.01, 0.01, 0.01])
    arr2 = arr1.copy()
    arr2[6:] = np.array([0.8, -0.9, 0.7, -0.8])
    r1 = hmm_rolling_std(arr1, 4, fit_end=6)
    r2 = hmm_rolling_std(arr2, 4, fit_end=6)
    assert np.allclose(r1[:6], r2[:6])

    candles = _make_candles(120, seed=7)
    base = fit_hmm_regimes(candles, interval="15m", causal_only=True)
    assert base["ok"] is True
    assert base["causal_mode"] is True
    fit_end = int(base["train_end_idx"])
    assert 24 <= fit_end < len(candles)

    # 极端扰动后段 OOS 数据，前段 [:fit_end] 体制标签必须完全不变
    perturbed = [dict(c) for c in candles]
    for i in range(fit_end, len(perturbed)):
        perturbed[i]["c"] *= 5.0 if i % 2 == 0 else 0.2
        perturbed[i]["h"] = perturbed[i]["c"] * 1.3
        perturbed[i]["l"] = perturbed[i]["c"] * 0.7
    again = fit_hmm_regimes(perturbed, interval="15m", causal_only=True)
    assert again["regimes"][:fit_end] == base["regimes"][:fit_end]

    # 显式传入 train_end == n（全样本拟合）不得虚假宣称 causal_mode=True
    full = fit_hmm_regimes(candles, interval="15m", train_end=len(candles), causal_only=True)
    assert full["causal_mode"] is False

    # _map_states_to_semantics：空状态绝不抢占 high_vol
    states = np.array([0, 0, 0, 1, 1, 1, 2, 2, 2])  # 状态 3 为空状态
    log_ret = np.array([0.001, 0.002, 0.001, -0.002, -0.003, -0.001, 0.01, -0.012, 0.015])
    rv = np.array([0.002, 0.002, 0.002, 0.003, 0.003, 0.003, 0.05, 0.06, 0.055])
    means = np.array([[0.5, 0.1, 0.1], [-0.5, 0.2, 0.1], [0.0, 1.5, 1.2], [0.0, 9.9, 9.9]])
    sem = _map_states_to_semantics(states, log_ret, rv, means, n_states=4)
    assert sem[2] == "high_vol"
    assert sem[3] != "high_vol"

    # 混入 NaN/Inf K 线不崩溃且无非有限输出
    dirty = [dict(c) for c in candles]
    dirty[10]["c"] = float("nan")
    dirty[11]["h"] = float("inf")
    dirty[12]["l"] = float("-inf")
    res_nan = fit_hmm_regimes(dirty, interval="15m", causal_only=True)
    assert res_nan["ok"] is True
    assert math.isfinite(res_nan["current_prob"])


# ---------------------------------------------------------------------------
# 6. 订单流特征防前视与 NaN 健壮性 (orderflow_features.py)
# ---------------------------------------------------------------------------
def test_orderflow_causal_trade_count_and_nan_and_small_window_entropy() -> None:
    candles = _make_candles(100, seed=11)
    f1 = extract_microstructure_features(candles)["fields"]

    # 极端篡改后 30 根 K 线的成交量与振幅，前 70 根 trade_count / trade_count_z 必须逐位一致
    altered = [dict(c) for c in candles]
    for i in range(70, 100):
        altered[i]["v"] = 1_000_000.0
        altered[i]["h"] = altered[i]["c"] * 2.5
        altered[i]["l"] = altered[i]["c"] * 0.4
    f2 = extract_microstructure_features(altered)["fields"]
    assert np.allclose(f1["trade_count"][:70], f2["trade_count"][:70])
    assert np.allclose(f1["trade_count_z"][:70], f2["trade_count_z"][:70])

    # NaN 健壮性
    dirty = [dict(c) for c in candles]
    dirty[5]["c"] = float("nan")
    dirty[6]["v"] = float("nan")
    dirty[7]["h"] = float("inf")
    f_nan = extract_microstructure_features(dirty)["fields"]
    for name, arr in f_nan.items():
        assert np.all(np.isfinite(arr)), f"field {name} contains non-finite values"

    sd = of_rolling_std(np.array([1.0, float("nan"), 2.0, 3.0, 4.0]), 3)
    assert np.all(np.isfinite(sd))

    # _rolling_shannon_entropy: NaN 不抛 ValueError 且 w <= 3 不覆盖 out[:3]
    ent_nan = _rolling_shannon_entropy(np.array([0.01, float("nan"), -0.02, 0.03, 0.01, -0.01]), w=4, bins=4)
    assert np.all(np.isfinite(ent_nan))
    ent_w2 = _rolling_shannon_entropy(np.array([0.01, -0.01, 0.02, -0.02, 0.03, -0.03]), w=2, bins=4)
    assert np.allclose(ent_w2[:3], 1.0)


# ---------------------------------------------------------------------------
# 7. 队列撮合引擎 (queue_sim.py)
# ---------------------------------------------------------------------------
def test_queue_sim_price_time_priority_thread_safety_and_prune() -> None:
    sim = QueueAwarePerpSimulator(default_adverse_penalty_bps=2.0)
    # 故意乱序提交买单：低价先交、高价后交；同价晚时间先交、早时间后交
    o_low = sim.submit_maker_order(
        symbol="BTCUSDT", side="BUY", limit_price=99.0, order_notional_usd=1000.0, queue_ahead_usd=0.0, created_at_ms=10
    )
    o_high_late = sim.submit_maker_order(
        symbol="BTCUSDT", side="BUY", limit_price=100.0, order_notional_usd=1000.0, queue_ahead_usd=0.0, created_at_ms=20
    )
    o_high_early = sim.submit_maker_order(
        symbol="BTCUSDT", side="BUY", limit_price=100.0, order_notional_usd=1000.0, queue_ahead_usd=0.0, created_at_ms=5
    )

    events = sim.on_trade_flow(
        symbol="BTCUSDT",
        trade_price=98.0,
        trade_notional_usd=1500.0,
        taker_side="SELL",
    )
    assert [e.order_id for e in events] == [o_high_early.order_id, o_high_late.order_id]
    assert o_high_early.status == "FILLED"
    assert o_high_late.filled_notional_usd == pytest.approx(500.0)
    assert o_low.filled_notional_usd == pytest.approx(0.0)

    # 卖单 Price-Time Priority：低价优先于高价
    s_high = sim.submit_maker_order(
        symbol="ETHUSDT", side="SELL", limit_price=201.0, order_notional_usd=500.0, queue_ahead_usd=0.0, created_at_ms=1
    )
    s_low = sim.submit_maker_order(
        symbol="ETHUSDT", side="SELL", limit_price=200.0, order_notional_usd=500.0, queue_ahead_usd=0.0, created_at_ms=10
    )
    s_events = sim.on_trade_flow(
        symbol="ETHUSDT", trade_price=205.0, trade_notional_usd=500.0, taker_side="BUY"
    )
    assert [e.order_id for e in s_events] == [s_low.order_id]
    assert s_low.status == "FILLED" and s_high.status == "OPEN"

    # prune_inactive 清理已终结订单
    pruned = sim.prune_inactive()
    assert pruned == 2
    assert sim.get_order(o_high_early.order_id) is None
    assert sim.get_order(s_low.order_id) is None
    assert sim.get_order(o_high_late.order_id) is not None

    # 多线程并发安全
    errors: list[Exception] = []

    def worker(tid: int) -> None:
        try:
            for k in range(30):
                od = sim.submit_maker_order(
                    symbol="SOLUSDT",
                    side="BUY" if k % 2 == 0 else "SELL",
                    limit_price=100.0 + (k % 5),
                    order_notional_usd=100.0,
                    queue_ahead_usd=10.0,
                    created_at_ms=tid * 1000 + k,
                )
                sim.on_trade_flow(symbol="SOLUSDT", trade_price=95.0, trade_notional_usd=80.0, taker_side="SELL")
                if k % 3 == 0:
                    sim.cancel_order(od.order_id)
                if k % 10 == 0:
                    sim.prune_inactive(symbol="SOLUSDT")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []


# ---------------------------------------------------------------------------
# 8. CTA 缓存并发安全 (cta_cache.py + backtest/runner.py)
# ---------------------------------------------------------------------------
def test_cta_cache_concurrent_store_and_skip_offline_benchmark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    key = "concurrent_key_123456"
    errors: list[Exception] = []

    def writer(i: int) -> None:
        try:
            for j in range(10):
                cta_cache.store_cached_result(key, {"worker": i, "iter": j}, cache_dir=cache_dir)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    loaded = cta_cache.load_cached_result(key, cache_dir=cache_dir)
    assert loaded is not None
    assert not list(cache_dir.glob("*.tmp"))

    # runner.py 跳过缓存 offline_deterministic_benchmark
    calls = {"n": 0}

    def fake_offline_service(**kwargs):
        calls["n"] += 1
        return {
            "ok": True,
            "engine_version": "test",
            "market": "crypto",
            "interval": "15m",
            "universe_size": 4,
            "total_bars": 200,
            "data_meta": {"source": "offline_deterministic_benchmark"},
        }

    monkeypatch.setattr("quant_system.research_os.service.run_pure_math_cta_service", fake_offline_service)
    monkeypatch.delenv(cta_cache.CACHE_ENV, raising=False)
    r1 = run_cta_backtest(limit=300, use_cache=True, cache_dir=cache_dir, output_path=tmp_path / "o1.json")
    r2 = run_cta_backtest(limit=300, use_cache=True, cache_dir=cache_dir, output_path=tmp_path / "o2.json")
    assert r1["cache"]["skipped"] is True
    assert r2["cache"]["hit"] is False
    assert calls["n"] == 2
