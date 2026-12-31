"""渠道连通性自检：逐域名对比「直连」与「代理」两条路径的可达性。

用途：当出现「关掉代理后嘉信/币安连不上」时，一条命令看清是网络被阻断、
代理节点被交易所限制（HTTP 451）、还是应用侧代理配置残留。纯标准库实现。

用法::

    pquant channel-doctor
    pquant channel-doctor --json
    pquant channel-doctor --timeout 5 --proxy http://127.0.0.1:7892
    pquant channel-doctor --no-proxy                # 只测直连
    pquant channel-doctor --host api.binance.com:443

注意：本命令只做只读网络探测，不下单、不读取任何密钥。
"""

from __future__ import annotations

import json
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Sequence

from quant_system.net.market_proxy import market_proxy

DEFAULT_TIMEOUT_S = 3.0


@dataclass(frozen=True)
class ProbeTarget:
    """单个探测目标。kind: https（HTTP GET）| tcp（TCP+TLS 握手，用于 WS 端点）。"""

    name: str
    host: str
    port: int = 443
    kind: str = "https"
    path: str = "/"
    hint: str = ""


DEFAULT_TARGETS: tuple[ProbeTarget, ...] = (
    ProbeTarget(
        name="schwab_api",
        host="api.schwabapi.com",
        port=443,
        path="/",
        hint="嘉信 REST；401 属正常（未鉴权），代表链路可达",
    ),
    ProbeTarget(
        name="yahoo_chart",
        host="query1.finance.yahoo.com",
        port=443,
        path="/v8/finance/chart/SPY",
        hint="美股 L1 代理行情源",
    ),
    ProbeTarget(name="binance_spot", host="api.binance.com", port=443, path="/api/v3/ping"),
    ProbeTarget(name="binance_fapi", host="fapi.binance.com", port=443, path="/fapi/v1/ping"),
    ProbeTarget(name="binance_ws_futures", host="fstream.binance.com", port=443, kind="tcp"),
    ProbeTarget(
        name="binance_vision",
        host="data-api.binance.vision",
        port=443,
        path="/api/v3/ping",
        hint="行情镜像 CDN，通常可直连",
    ),
    ProbeTarget(name="bybit_rest", host="api.bybit.com", port=443, path="/v5/market/time"),
    ProbeTarget(name="okx_ws", host="ws.okx.com", port=8443, kind="tcp"),
)


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    latency_ms: float
    status: int = 0
    error: str = ""
    tls_version: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "latency_ms": round(self.latency_ms, 1),
            "status": self.status,
            "error": self.error,
            "tls_version": self.tls_version,
        }


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _elapsed_ms(start: float) -> float:
    return (time.perf_counter() - start) * 1000.0


def mask_proxy_url(proxy_url: str) -> str:
    """输出前隐藏代理 URL 中的用户名/密码。"""
    raw = str(proxy_url or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = f"http://{raw}"
    try:
        parsed = urllib.parse.urlparse(raw)
        if parsed.username or parsed.password:
            host = parsed.hostname or ""
            port = f":{parsed.port}" if parsed.port else ""
            return f"{parsed.scheme}://***:***@{host}{port}"
    except ValueError:
        pass
    return raw


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context()


def _http_get(url: str, *, timeout: float, proxy_url: str | None) -> ProbeResult:
    start = time.perf_counter()
    handlers: list[Any] = []
    if proxy_url:
        handlers.append(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
    else:
        handlers.append(urllib.request.ProxyHandler({}))
    handlers.append(urllib.request.HTTPSHandler(context=_ssl_context()))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "PrismQuant-ChannelDoctor/1.0", "Accept": "*/*"},
    )
    try:
        from quant_system.venues.base import open_url_live
        fetch = open_url_live if market_proxy() else opener.open
        with fetch(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 0) or 0)
            resp.read(256)  # 只读少量响应即关闭，避免大文件
            return ProbeResult(ok=True, latency_ms=_elapsed_ms(start), status=status)
    except urllib.error.HTTPError as exc:  # 服务器有应答即视为可达（401/403/451 都算）
        return ProbeResult(ok=True, latency_ms=_elapsed_ms(start), status=int(exc.code or 0))
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        return ProbeResult(ok=False, latency_ms=_elapsed_ms(start), error=f"{type(reason).__name__}: {reason}")
    except (TimeoutError, socket.timeout) as exc:
        return ProbeResult(ok=False, latency_ms=_elapsed_ms(start), error=f"TimeoutError: {exc}")
    except Exception as exc:  # noqa: BLE001
        return ProbeResult(ok=False, latency_ms=_elapsed_ms(start), error=f"{type(exc).__name__}: {exc}")


def _tls_through_socket(raw_sock: socket.socket, host: str, timeout: float) -> tuple[ssl.SSLSocket, float]:
    ctx = _ssl_context()
    raw_sock.settimeout(timeout)
    start = time.perf_counter()
    sock = ctx.wrap_socket(raw_sock, server_hostname=host)
    return sock, _elapsed_ms(start)


def _tls_probe(host: str, port: int, *, timeout: float) -> ProbeResult:
    start = time.perf_counter()
    raw_sock: socket.socket | None = None
    try:
        raw_sock = socket.create_connection((host, port), timeout=timeout)
        sock, _ = _tls_through_socket(raw_sock, host, timeout)
        version = sock.version() or ""
        sock.close()
        return ProbeResult(ok=True, latency_ms=_elapsed_ms(start), tls_version=version)
    except Exception as exc:  # noqa: BLE001
        if raw_sock is not None:
            try:
                raw_sock.close()
            except OSError:
                pass
        return ProbeResult(ok=False, latency_ms=_elapsed_ms(start), error=f"{type(exc).__name__}: {exc}")


def _connect_via_proxy(proxy_url: str, host: str, port: int, *, timeout: float) -> socket.socket:
    raw = str(proxy_url or "").strip()
    candidate = raw if "://" in raw else f"http://{raw}"
    parsed = urllib.parse.urlparse(candidate)
    p_host = parsed.hostname or "127.0.0.1"
    p_port = int(parsed.port or 8080)
    sock = socket.create_connection((p_host, p_port), timeout=timeout)
    try:
        connect_req = (
            f"CONNECT {host}:{port} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Proxy-Connection: Keep-Alive\r\n\r\n"
        )
        sock.sendall(connect_req.encode("ascii"))
        resp = b""
        while b"\r\n\r\n" not in resp and len(resp) < 4096:
            chunk = sock.recv(1024)
            if not chunk:
                raise ConnectionError("proxy CONNECT EOF")
            resp += chunk
        first_line = resp.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
        if " 200 " not in first_line and not first_line.endswith(" 200"):
            raise ConnectionError(f"proxy CONNECT rejected: {first_line}")
        return sock
    except BaseException:
        try:
            sock.close()
        except OSError:
            pass
        raise


def _tcp_tls_via_proxy(host: str, port: int, proxy_url: str, *, timeout: float) -> ProbeResult:
    start = time.perf_counter()
    try:
        raw_sock = _connect_via_proxy(proxy_url, host, port, timeout=timeout)
        sock, _ = _tls_through_socket(raw_sock, host, timeout)
        version = sock.version() or ""
        sock.close()
        return ProbeResult(ok=True, latency_ms=_elapsed_ms(start), tls_version=version)
    except Exception as exc:  # noqa: BLE001
        return ProbeResult(ok=False, latency_ms=_elapsed_ms(start), error=f"{type(exc).__name__}: {exc}")


def probe_direct(target: ProbeTarget, *, timeout: float = DEFAULT_TIMEOUT_S) -> ProbeResult:
    if market_proxy():
        return ProbeResult(False, 0, error="已禁止直连")
    if target.kind == "tcp":
        return _tls_probe(target.host, target.port, timeout=timeout)
    scheme = "https"
    url = f"{scheme}://{target.host}:{target.port}{target.path or '/'}"
    return _http_get(url, timeout=timeout, proxy_url=None)


def probe_via_proxy(
    target: ProbeTarget,
    proxy_url: str,
    *,
    timeout: float = DEFAULT_TIMEOUT_S,
) -> ProbeResult:
    if (pin := market_proxy()) and pin != proxy_url:
        return ProbeResult(False, 0, error="行情代理不匹配")
    if target.kind == "tcp":
        return _tcp_tls_via_proxy(target.host, target.port, proxy_url, timeout=timeout)
    url = f"https://{target.host}:{target.port}{target.path or '/'}"
    return _http_get(url, timeout=timeout, proxy_url=proxy_url)


def _verdict(target: ProbeTarget, direct: ProbeResult, proxied: ProbeResult | None) -> tuple[str, str]:
    """返回 (verdict_code, 建议文案)。"""
    if direct.ok and (proxied is None or proxied.ok):
        return "ok", "直连可用" if proxied is None else "直连与代理均可用"
    if direct.ok and not proxied.ok:
        if proxied.status == 451:
            return "direct_only_proxy_451", "直连可用；代理节点返回 451（地区受限），建议直连"
        return "direct_only", "直连可用；代理不可用（检查代理进程/端口）"
    if not direct.ok and proxied is not None and proxied.ok:
        if proxied.status == 451:
            return "proxy_geo_blocked", "直连与代理都被限制（代理 451），需更换节点地区"
        return "proxy_required", "直连被阻断，需走代理（当前代理可用）"
    if not direct.ok and proxied is not None and not proxied.ok:
        return "blocked_both", "直连与代理均不可达（检查网络/代理/节点）"
    return "direct_blocked", "直连不可达且未配置代理"


_VERDICT_ZH: dict[str, str] = {
    "ok": "OK",
    "direct_only": "仅直连",
    "direct_only_proxy_451": "仅直连（代理 451）",
    "proxy_required": "需代理",
    "proxy_geo_blocked": "代理受限",
    "blocked_both": "两路不通",
    "direct_blocked": "直连不通",
    "not_probed": "未探测",
}


def _system_proxy_info() -> dict[str, Any]:
    proxies = {}
    try:
        proxies = {k: str(v) for k, v in (urllib.request.getproxies() or {}).items() if v}
    except Exception:  # noqa: BLE001
        proxies = {}
    http_proxy = str(proxies.get("https") or proxies.get("http") or "").strip()
    local_ok: bool | None = None
    if http_proxy:
        raw = http_proxy if "://" in http_proxy else f"http://{http_proxy}"
        try:
            p = urllib.parse.urlparse(raw)
            host = p.hostname or ""
            port = int(p.port or 8080)
            if host in {"127.0.0.1", "localhost", "::1"}:
                try:
                    with socket.create_connection((host, port), timeout=0.5):
                        local_ok = True
                except OSError:
                    local_ok = False
        except Exception:  # noqa: BLE001
            local_ok = None
    return {
        "env": {k: (mask_proxy_url(v) if k in {"http", "https"} else v) for k, v in proxies.items()},
        "http_proxy_env": str(__import__("os").environ.get("HTTP_PROXY") or ""),
        "https_proxy_env": str(__import__("os").environ.get("HTTPS_PROXY") or ""),
        "effective_proxy": mask_proxy_url(http_proxy),
        "local_port_reachable": local_ok,
    }


def _aggregate_recommendations(rows: list[dict[str, Any]]) -> list[str]:
    tips: list[str] = []
    by_name = {row["target"]: row for row in rows}
    crypto = [n for n in ("binance_spot", "binance_fapi", "binance_ws_futures", "bybit_rest", "okx_ws") if n in by_name]
    if crypto and all(by_name[n]["verdict"] in {"proxy_required", "proxy_geo_blocked"} for n in crypto):
        tips.append("加密渠道直连不可达/需代理：保持代理常开，并用规则把 *.binance.com 等交易域名指向可用节点（避开美国出口）。")
    if "schwab_api" in by_name and by_name["schwab_api"]["direct"]["ok"]:
        tips.append("嘉信 REST 直连可达：建议规则 api.schwabapi.com=direct，避免流量绕行代理。")
    if "yahoo_chart" in by_name and not by_name["yahoo_chart"]["direct"]["ok"]:
        tips.append("Yahoo 行情直连不可达（403/超时）：美股 L1 代理行情需要代理或改用券商行情；实盘定价请使用券商源。")
    if "binance_vision" in by_name and by_name["binance_vision"]["direct"]["ok"]:
        tips.append("data-api.binance.vision 可直连：行情镜像可作只读回退，但不承载交易/私有流。")
    if not tips:
        tips.append("未发现明显阻断；如仍有渠道失败，检查 OAuth token、鉴权与代理残留进程。")
    return tips


def run_channel_doctor(
    *,
    targets: Sequence[ProbeTarget] | None = None,
    proxy_url: str | None = None,
    timeout: float = DEFAULT_TIMEOUT_S,
    include_proxy: bool = True,
    probe_direct_fn: Callable[[ProbeTarget, float], ProbeResult] | None = None,
    probe_proxy_fn: Callable[[ProbeTarget, str, float], ProbeResult] | None = None,
) -> dict[str, Any]:
    """执行全量探测并返回结构化报告。"""
    chosen = list(targets or DEFAULT_TARGETS)
    direct_probe = probe_direct_fn or (lambda t, to: probe_direct(t, timeout=to))
    proxy_probe = probe_proxy_fn or (lambda t, p, to: probe_via_proxy(t, p, timeout=to))
    pin = market_proxy()
    sys_info = {"effective_proxy": mask_proxy_url(pin)} if pin else _system_proxy_info()
    eff_proxy = pin or str(proxy_url if proxy_url is not None else sys_info["effective_proxy"] or "").strip()
    if proxy_url is not None and not pin:
        sys_info["explicit_proxy"] = mask_proxy_url(eff_proxy)
    rows: list[dict[str, Any]] = []
    for target in chosen:
        direct = ProbeResult(False, 0, error="已禁止直连") if pin else direct_probe(target, float(timeout))
        proxied = None
        if include_proxy and eff_proxy:
            proxied = proxy_probe(target, eff_proxy, float(timeout))
        if pin and proxied is None:
            code, advice = "not_probed", "已禁止直连，代理探测未启用"
        elif pin and proxied.status == 451:
            code, advice = "proxy_geo_blocked", "指定代理收到 451，当前节点受限"
        elif pin and proxied.ok:
            code, advice = "proxy_required", "需走代理，指定代理可用"
        else:
            code, advice = _verdict(target, direct, proxied)
            if pin:
                advice = "指定代理不可达，已禁止直连"
        rows.append(
            {
                "target": target.name,
                "host": target.host,
                "port": target.port,
                "kind": target.kind,
                "hint": target.hint,
                "direct": direct.as_dict(),
                "proxy": proxied.as_dict() if proxied is not None else None,
                "verdict": code,
                "verdict_zh": _VERDICT_ZH.get(code, code),
                "advice_zh": advice,
            }
        )
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["verdict"]] = counts.get(row["verdict"], 0) + 1
    return {
        "generated_utc": _now_utc(),
        "timeout_s": float(timeout),
        "proxy_used": mask_proxy_url(eff_proxy) if eff_proxy and include_proxy else "",
        "system_proxy": sys_info,
        "rows": rows,
        "counts": counts,
        "recommendations_zh": (["仅允许指定代理，渠道不可用时请检查该入口。"]
                               if pin else _aggregate_recommendations(rows)),
    }


def parse_custom_targets(items: Sequence[str]) -> list[ProbeTarget]:
    """解析 ``--host host[:port]``。"""
    out: list[ProbeTarget] = []
    for idx, raw in enumerate(items, 1):
        text = str(raw or "").strip()
        if not text:
            continue
        if ":" in text:
            host, port_txt = text.rsplit(":", 1)
            try:
                port = int(port_txt)
            except ValueError:
                host, port = text, 443
        else:
            host, port = text, 443
        out.append(ProbeTarget(name=f"custom_{idx}", host=host, port=port))
    return out


def format_report_text(report: dict[str, Any]) -> str:
    """人类可读表格输出。"""
    lines: list[str] = []
    lines.append("PrismQuant 渠道连通性自检 (channel-doctor)")
    lines.append(f"  时间: {report.get('generated_utc', '')}   单次超时: {report.get('timeout_s', 0):.1f}s")
    sp = report.get("system_proxy", {})
    if sp:
        eff = sp.get("effective_proxy") or "(未检测到系统代理)"
        reachable = sp.get("local_port_reachable")
        reach_txt = "" if reachable is None else ("，本机端口可达" if reachable else "，本机端口不可达")
        lines.append(f"  系统代理: {eff}{reach_txt}")
    if report.get("proxy_used"):
        lines.append(f"  探测代理: {report['proxy_used']}")
    lines.append("")
    header = f"  {'目标':<20s}{'主机':<32s}{'直连':<28s}{'代理':<28s}判定"
    lines.append(header)
    lines.append("  " + "-" * 120)
    for row in report.get("rows", []):
        direct = row["direct"]
        proxied = row.get("proxy")

        def _cell(item: dict[str, Any] | None) -> str:
            if item is None:
                return "未测"
            if item["ok"]:
                status = f" HTTP{int(item['status'])}" if item.get("status") else ""
                return f"OK {item['latency_ms']:.0f}ms{status}"
            err = str(item.get("error") or "")[:18]
            return f"FAIL {item['latency_ms']:.0f}ms {err}"

        lines.append(
            f"  {row['target']:<20s}{row['host']:<32s}{_cell(direct):<28s}{_cell(proxied):<28s}"
            f"{row['verdict_zh']}"
        )
        if row.get("advice_zh"):
            lines.append(f"    → {row['advice_zh']}")
    lines.append("")
    for tip in report.get("recommendations_zh", []):
        lines.append(f"  * {tip}")
    return "\n".join(lines)


def report_json(report: dict[str, Any]) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2)
