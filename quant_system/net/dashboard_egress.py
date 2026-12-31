"""仅在看板服务进程内限制外连。对外转发交给已确认的回环隧道。"""

import os
import socket
import sys
from ipaddress import ip_address

from quant_system.net import market_proxy as routing


def _ensure_tunnel(port: int) -> None:
    # 独立启动看板时也要能使用同一个行情引擎。显式指定配置的隔离实例自行管理进程。
    if not port or "PRISMQUANT_MARKET_PROXY_FILE" in os.environ or routing.tunnel_ready(port):
        return
    import subprocess
    import time
    from pathlib import Path

    exe = Path(__file__).resolve().parents[2] / "rust/prismquant-engine/target/release/prismquant-engine.exe"
    if not exe.is_file():
        return
    try:
        proc = subprocess.Popen(
            [str(exe), "--host", "127.0.0.1", "--port", "8771"], cwd=exe.parent,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except OSError:
        return
    for _ in range(40):
        if routing.tunnel_ready(port) or proc.poll() is not None:
            break
        time.sleep(0.05)


def install_dashboard_egress(host: str, port: int) -> None:
    from asyncio.windows_events import IocpProactor

    tunnel = 0
    try:
        tunnel = routing.tunnel_port(routing.read_pin())
        _ensure_tunnel(tunnel)
        pin = routing.market_proxy()
    except ConnectionError:
        pin = ""
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        if pin:
            os.environ[key] = pin
        else:
            os.environ.pop(key, None)
    os.environ["NO_PROXY"] = "127.0.0.1,localhost,::1"

    def check(target, bind=False):
        if bind and target == (host, port):
            return
        if (tunnel and not bind and isinstance(target, tuple) and len(target) > 1 and target[1] == tunnel
                and not routing.tunnel_ready(tunnel)):
            raise PermissionError("虚拟网卡行情通道未就绪")
        name = target[0] if isinstance(target, tuple) else target
        if isinstance(name, bytes):
            name = name.decode("ascii", "replace")
        if isinstance(name, str):
            if name.lower() == "localhost":
                return
            try:
                if ip_address(name).is_loopback:
                    return
            except ValueError:
                pass
        raise PermissionError("看板禁止外部直连或解析，请使用已确认的行情隧道")

    def audit(event, args):
        if event in {"socket.connect", "socket.sendto", "socket.bind"}:
            check(args[1], event == "socket.bind")
        elif event in {"socket.getaddrinfo", "socket.getnameinfo", "socket.gethostbyname", "socket.gethostbyaddr"}:
            check(args[0])

    sys.addaudithook(audit)

    # 原生套接字可能先解析再审计，异步完成端口还会绕开常规套接字事件。
    def guard(method):
        def checked(*args, **kwargs):
            check(kwargs.get("address", kwargs.get("addr", args[-1])), method.__name__ == "bind")
            return method(*args, **kwargs)
        return checked

    for cls, methods in ((socket.socket, ("connect", "connect_ex", "sendto", "bind")),
                         (IocpProactor, ("connect", "sendto"))):
        for name in methods:
            setattr(cls, name, guard(getattr(cls, name)))
