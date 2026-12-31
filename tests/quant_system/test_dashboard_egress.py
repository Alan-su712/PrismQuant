"""只在独立进程安装网络限制。全部外部目标均用模拟审计事件。"""

import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(os.name != "nt", reason="仅适用于本机看板的进程防护")
@pytest.mark.parametrize("bound", [False, True])
def test_dashboard_egress(tmp_path, bound):
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "PATH") if k in os.environ}
    env.update(dict.fromkeys(("TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA",
                              "PRISMQUANT_RUNTIME_DIR", "PRISMQUANT_SECRETS_DIR"), str(tmp_path)))
    env.update(PRISMQUANT_VAULT_PATH=str(tmp_path / "mock"), PRISMQUANT_MARKET_PROXY_FILE=str(tmp_path / "test.pin"),
               NO_PROXY="*", HTTPS_PROXY="http://127.0.0.1:1", HTTP_PROXY="http://127.0.0.1:1")
    subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()), str(int(bound))],
                   cwd=tmp_path, env=env, check=True, timeout=30)


def _check(bound):
    import socket
    import threading
    import urllib.error
    import urllib.request
    from asyncio.windows_events import IocpProactor
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from unittest.mock import patch

    from quant_system.dashboard import server

    attempts = []

    class Reject(BaseHTTPRequestHandler):
        def do_CONNECT(self):
            attempts.append(self.path)
            self.send_error(502)

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Reject) as proxy:
        if bound:
            Path("test.pin").write_text(f"tun://Meta:{proxy.server_port}")
            from quant_system.net import market_proxy as module
            module.tunnel_ready = lambda port: port == proxy.server_port
        with patch.object(server, "create_server", side_effect=OSError("模拟监听结束")):
            assert server.serve() == 1
        for name in ("HTTP_PROXY", "HTTPS_PROXY"):
            assert os.environ.get(name) == (f"http://127.0.0.1:{proxy.server_port}" if bound else None)
        for event in ("socket.connect", "socket.sendto", "socket.bind", "socket.getnameinfo",
                      "socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"):
            for host in ("market.invalid", "192.0.2.1", "2001:db8::1"):
                target = (host, 443)
                args = (None, target) if event in {"socket.connect", "socket.sendto", "socket.bind"} else (
                    target if event == "socket.getnameinfo" else host,)
                with pytest.raises(PermissionError):
                    sys.audit(event, *args)
        for port in (8770, 8771):
            sys.audit("socket.connect", None, ("127.0.0.1", port))
        # 空对象不能建立网络连接，验证拦截早于原生解析或异步发包。
        outside = ("market.invalid", 443)
        with pytest.raises(PermissionError):
            socket.socket.connect_ex(None, outside)
        with pytest.raises(PermissionError):
            socket.socket.sendto(None, b"", outside)
        with pytest.raises(PermissionError):
            IocpProactor.connect(None, None, outside)
        with pytest.raises(PermissionError):
            IocpProactor.sendto(None, None, b"", addr=outside)
        if bound:
            proxy.timeout = 3
            thread = threading.Thread(target=proxy.handle_request)
            thread.start()
            with pytest.raises(urllib.error.URLError):
                urllib.request.urlopen("https://market.invalid/", timeout=2)
            thread.join(4)
            assert attempts == ["market.invalid:443"]
            from types import SimpleNamespace
            from quant_system.dashboard.routes_trading_settings import handle_trading_post

            results = []
            handler = SimpleNamespace(_send_json=lambda _body, status: results.append(status))
            srv = SimpleNamespace(webhook_tester=None)
            with patch("quant_system.venues.base.open_url_live") as send:
                send.return_value.__enter__.return_value.status = 200
                for target in ("market.invalid", "169.254.169.254", "10.0.0.1"):
                    handle_trading_post(handler, srv, "/api/test-webhook", {"webhook_url": "https://" + target})
                assert results == [200, 400, 400]
                send.assert_called_once()
            module.tunnel_ready = lambda port: False
            with pytest.raises(PermissionError):
                sys.audit("socket.connect", None, ("127.0.0.1", proxy.server_port))
    with server.create_server("127.0.0.1", 0, enable_background_feeds=False) as app:
        app.timeout = 3
        thread = threading.Thread(target=app.handle_request)
        thread.start()
        with urllib.request.urlopen(f"http://127.0.0.1:{app.server_port}/api/auth/status", timeout=3) as reply:
            assert reply.status == 200
        thread.join(4)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    _check(bool(int(sys.argv[1])))
