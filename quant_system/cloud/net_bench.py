"""交易所低延迟 TCP+TLS 握手测速工具与同机房云部署选址建议（`pquant net bench`）。"""

from __future__ import annotations

import socket
import ssl
import time
from typing import Any, Sequence

VENUE_WS_TARGETS: dict[str, tuple[str, int, str]] = {
    "binance": ("fstream.binance.com", 443, "AWS Tokyo (ap-northeast-1) — typical 1–4 ms RTT"),
    "bybit": ("stream.bybit.com", 443, "AWS Singapore (ap-southeast-1) / Tokyo — typical 2–6 ms RTT"),
    "okx": ("ws.okx.com", 8443, "AWS Hong Kong / Tokyo — typical 2–6 ms RTT"),
    "schwab": ("api.schwabapi.com", 443, "AWS US-East Virginia (us-east-1) / NY — typical 3–12 ms RTT"),
    "polymarket": ("clob.polymarket.com", 443, "AWS US-East (us-east-1) / EU-West — typical 3–10 ms RTT"),
}

ALL_BENCH_VENUES: tuple[str, ...] = ("binance", "bybit", "okx", "schwab", "polymarket")


def measure_tcp_tls_rtt_ms(host: str, port: int, *, timeout_s: float = 5.0) -> dict[str, Any]:
    from http.client import HTTPConnection
    from quant_system.net.market_proxy import market_proxy

    pin = market_proxy()
    t0 = time.perf_counter()
    if pin:
        tunnel = HTTPConnection("127.0.0.1", int(pin.rsplit(":", 1)[1]), timeout=timeout_s)
        tunnel.set_tunnel(host, int(port))
        try:
            tunnel.connect()
            raw_sock = tunnel.sock
        except Exception:
            tunnel.close()
            raise
    else:
        raw_sock = socket.create_connection((host, int(port)), timeout=timeout_s)
    tcp_ms = (time.perf_counter() - t0) * 1000.0
    try:
        ctx = ssl.create_default_context()
        t_tls = time.perf_counter()
        with ctx.wrap_socket(raw_sock, server_hostname=host) as tls_sock:
            tls_ms = (time.perf_counter() - t_tls) * 1000.0
            proto = tls_sock.version() or ""
        return {"ok": True, "via_proxy": bool(pin), "tcp_rtt_ms": round(tcp_ms, 2), "tls_handshake_ms": round(tls_ms, 2), "tls_version": proto}
    finally:
        try:
            raw_sock.close()
        except OSError:
            pass


def benchmark_venue_latency(
    venues: Sequence[str] = ("binance", "bybit", "okx"),
    *,
    samples: int = 3,
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    n_samples = max(1, min(10, int(samples)))
    results: dict[str, Any] = {}
    for v in venues:
        vid = str(v).strip().lower()
        target = VENUE_WS_TARGETS.get(vid)
        if target is None:
            results[vid] = {"ok": False, "error": f"Unknown venue: {vid}"}
            continue
        host, port, colocation_hint = target
        tcp_runs: list[float] = []
        tls_runs: list[float] = []
        last_err = ""
        for _ in range(n_samples):
            try:
                m = measure_tcp_tls_rtt_ms(host, port, timeout_s=timeout_s)
                tcp_runs.append(float(m["tcp_rtt_ms"]))
                tls_runs.append(float(m["tls_handshake_ms"]))
            except Exception as err:  # noqa: BLE001
                last_err = f"{type(err).__name__}: {err}"
        if tcp_runs:
            tcp_sorted = sorted(tcp_runs)
            p50 = tcp_sorted[len(tcp_sorted) // 2]
            tier = "CO_REGION_ULTRA_LOW (<5ms)" if p50 < 5.0 else ("REGIONAL_LOW (<25ms)" if p50 < 25.0 else "CROSS_REGION_HIGH (>=25ms)")
            results[vid] = {
                "ok": True,
                "host": f"{host}:{port}",
                "samples": len(tcp_runs),
                "via_proxy": m.get("via_proxy", False),
                "proxy_connect_p50_ms": round(p50, 2) if m.get("via_proxy") else None,
                "tcp_rtt_min_ms": round(tcp_sorted[0], 2),
                "tcp_rtt_p50_ms": round(p50, 2),
                "tcp_rtt_max_ms": round(tcp_sorted[-1], 2),
                "tls_avg_ms": round(sum(tls_runs) / len(tls_runs), 2),
                "latency_grade": tier,
                "co_region_recommendation": colocation_hint,
            }
        else:
            results[vid] = {"ok": False, "host": f"{host}:{port}", "error": last_err, "co_region_recommendation": colocation_hint}
    return {"venues": results}
