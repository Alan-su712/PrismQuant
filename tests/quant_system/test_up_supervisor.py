"""pquant up 监督工具的纯函数测试。"""

from __future__ import annotations

import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from quant_system.ops.supervisor import (
    GRACEFUL_EXIT_CODES,
    MAX_RESTARTS,
    RESTART_CAP_SECONDS,
    probe_http,
    restart_delay,
    should_restart,
)


def test_restart_delay_is_exponential_and_capped() -> None:
    assert restart_delay(0) == 2.0
    assert restart_delay(1) == 4.0
    assert restart_delay(2) == 8.0
    assert restart_delay(3) == 16.0
    assert restart_delay(4) == 32.0
    assert restart_delay(5) == 60.0
    assert restart_delay(50) == RESTART_CAP_SECONDS
    assert restart_delay(-3) == 2.0


def test_should_restart_only_on_crash() -> None:
    for code in GRACEFUL_EXIT_CODES:
        assert should_restart(code) is False
    assert should_restart(1) is True
    assert should_restart(-1) is True
    assert should_restart(None) is False


def test_should_restart_respects_budget() -> None:
    assert should_restart(1, attempts=MAX_RESTARTS - 1) is True
    assert should_restart(1, attempts=MAX_RESTARTS) is False
    assert should_restart(1, attempts=0, max_restarts=2) is True


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - http.server API
        body = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args) -> None:  # noqa: D401 - silence test server
        return


def test_probe_http_true_for_live_server() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        assert probe_http(f"http://127.0.0.1:{port}/api/status", timeout=2.0) is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3.0)


def test_probe_http_true_for_401_admin_auth_server() -> None:
    class _Auth401Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b'{"error":"ADMIN_AUTH_REQUIRED"}')

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Auth401Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        assert probe_http(f"http://127.0.0.1:{port}/api/status", timeout=2.0) is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3.0)


def test_probe_http_false_for_closed_port() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    assert probe_http(f"http://127.0.0.1:{port}/api/status", timeout=0.5) is False
