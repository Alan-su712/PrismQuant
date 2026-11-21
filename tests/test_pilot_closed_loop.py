"""假服务器上的只读闭环。不打开本机真实令牌，不访问 api.schwabapi.com。"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(r"F:\AI Quant")
sys.path.insert(0, str(ROOT / "research"))

import schwab_oauth
from live_pilot.pilot_cli import empty_check, list_account, reconcile, status
from live_pilot.readonly_http import ReadOnlyHttp
from live_pilot.token_provider import NetworkFailure, oauth_refresh
from live_pilot.weeks import status_from_log

NOW = datetime(2024, 6, 1, 12, tzinfo=timezone.utc)
HASH = "ZZZZ1234"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.methods.append("GET")
        path = urllib.parse.urlparse(self.path).path
        if path.endswith("accountNumbers"):
            body = self.server.accounts
        elif path.endswith("/orders"):
            body = self.server.orders
        else:
            body = self.server.account
        raw = json.dumps(body).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or "0")
        text = self.rfile.read(length).decode("utf-8")
        form = urllib.parse.parse_qs(text)
        self.server.token_posts.append({
            "grant_type": (form.get("grant_type") or [""])[0],
            "has_authorization": bool(self.headers.get("Authorization")),
        })
        if self.server.fail_auth:
            self.send_response(self.server.fail_code)
            self.end_headers()
            return
        raw = json.dumps({
            "access_token": "REFRESHED-ACCESS",
            "refresh_token": "REFRESHED-REFRESH",
            "expires_at": "2024-06-01T18:00:00+00:00",
            "token_type": "Bearer",
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, fmt, *args):
        return


class Server(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.methods = []
        self.token_posts = []
        self.fail_auth = False
        self.fail_code = 401
        self.accounts = [{"accountNumber": "11111234", "hashValue": HASH}]
        self.account = {
            "securitiesAccount": {
                "accountNumber": "11111234",
                "currentBalances": {"cashAvailableForTrading": "100.00"},
                "positions": [{"longQuantity": 1, "instrument": {"symbol": "PLACEHOLDER"}}],
            }
        }
        self.orders = []


def _serve():
    server = Server()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def _spec(folder: Path, server: Server, **overrides):
    store = folder / "tokens.bin"
    past = "2024-06-01T10:00:00+00:00"
    schwab_oauth._write_store({
        "client_id": "cid",
        "client_secret": "csec",
        "token": {
            "access_token": "OLD-ACCESS",
            "refresh_token": "OLD-REFRESH",
            "expires_at": past,
        },
    }, store)
    base = {
        "task_states": {"AIQuant-V47-Forward": "Disabled", "AIQuant-Console": "Disabled"},
        "command_lines": [],
        "isatty": lambda: True,
        "read_line": lambda prompt: "CONNECT-READONLY-1234",
        "store_path": store,
        "refresh": lambda token, now: oauth_refresh(
            token, "cid", "csec", token_url=f"http://127.0.0.1:{server.server_port}/v1/oauth/token"
        ),
        "now": NOW,
        "reauth_log": folder / "reauth.jsonl",
        "jsonl": folder / "reconcile.jsonl",
        "expected_path": folder / "expected_state.json",
        "account_hash": HASH,
        "base_url": f"http://127.0.0.1:{server.server_port}",
        "allow_real": False,
    }
    base.update(overrides)
    return base


def _expected(folder: Path, **overrides):
    body = {
        "date": "2024-06-01",
        "account_last4": "1234",
        "symbol": "PLACEHOLDER",
        "side": "BUY",
        "quantity": 1,
        "limit_price": "10.00",
        "fill_date": "2024-01-01",
        "expected_positions": [{"symbol": "PLACEHOLDER", "quantity": 1}],
        "expected_open_orders": [],
    }
    body.update(overrides)
    path = folder / "expected_state.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


class ClosedLoopTest(unittest.TestCase):
    def test_tty_and_phrase(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            server = _serve()
            try:
                _expected(folder)
                spec = _spec(folder, server, isatty=lambda: False)
                out = io.StringIO()
                self.assertEqual(reconcile(spec, out), 2)
                self.assertIn("非交互", out.getvalue())
                self.assertEqual(server.methods, [])
                self.assertEqual(server.token_posts, [])
                spec = _spec(folder, server, read_line=lambda prompt: "NOPE")
                out = io.StringIO()
                self.assertEqual(reconcile(spec, out), 2)
                self.assertIn("不正确", out.getvalue())
                self.assertEqual(server.token_posts, [])
            finally:
                server.shutdown()

    def test_empty_check_then_match_mismatch_and_extra_order(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            server = _serve()
            try:
                server.account["securitiesAccount"]["positions"] = []
                spec = _spec(folder, server, read_line=lambda prompt: "CONNECT-READONLY-1234")
                out = io.StringIO()
                self.assertEqual(empty_check(spec, out), 0)
                text = out.getvalue()
                self.assertIn("与预期一致", text)
                saved = (folder / "reconcile.jsonl").read_text(encoding="utf-8")
                self.assertIn("connectivity_check", saved)
                self.assertNotIn(HASH, saved)
                self.assertNotIn("10.00", saved)
                self.assertEqual(server.methods, ["GET", "GET"])
                self.assertEqual(server.token_posts[0]["grant_type"], "refresh_token")
                self.assertTrue(server.token_posts[0]["has_authorization"])
                self.assertNotIn("authorization", json.dumps(server.token_posts).lower().replace("has_authorization", ""))
                value = schwab_oauth._read_store(spec["store_path"])
                self.assertEqual(value["token"]["access_token"], "REFRESHED-ACCESS")
                self.assertEqual(value["client_id"], "cid")
                server.account["securitiesAccount"]["positions"] = [
                    {"longQuantity": 1, "instrument": {"symbol": "PLACEHOLDER"}}
                ]
                _expected(folder)
                server.methods.clear()
                out = io.StringIO()
                self.assertEqual(reconcile(spec, out), 0)
                self.assertIn("1股占比 0.1", out.getvalue())
                self.assertNotIn("0.1", (folder / "reconcile.jsonl").read_text(encoding="utf-8"))
                server.account["securitiesAccount"]["positions"][0]["longQuantity"] = 2
                out = io.StringIO()
                self.assertEqual(reconcile(spec, out), 1)
                self.assertIn("持仓不符", out.getvalue())
                server.account["securitiesAccount"]["positions"][0]["longQuantity"] = 1
                server.orders = [{
                    "status": "WORKING",
                    "orderLegCollection": [{
                        "instruction": "SELL",
                        "quantity": 1,
                        "instrument": {"symbol": "PLACEHOLDER"},
                    }],
                }]
                out = io.StringIO()
                self.assertEqual(reconcile(spec, out), 1)
                self.assertIn("多出订单", out.getvalue())
            finally:
                server.shutdown()

    def test_missing_expected_and_auth_failure_then_reauth_success(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            server = _serve()
            try:
                spec = _spec(folder, server)
                out = io.StringIO()
                self.assertEqual(reconcile(spec, out), 2)
                self.assertIn("先手写", out.getvalue())
                _expected(folder)
                server.fail_auth = True
                out = io.StringIO()
                self.assertEqual(reconcile(spec, out), 1)
                self.assertIn("connect_schwab.py", out.getvalue())
                rows = [json.loads(line) for line in (folder / "reauth.jsonl").read_text(encoding="utf-8").splitlines()]
                self.assertEqual(rows[-1]["record"], "failure")
                self.assertEqual(rows[-1]["category"], "auth")
                server.fail_auth = False
                schwab_oauth.save_token({
                    "access_token": "AFTER-REAUTH",
                    "refresh_token": "AFTER-REFRESH",
                    "expires_at": "2024-06-01T11:00:00+00:00",
                }, store_path=spec["store_path"])
                out = io.StringIO()
                self.assertEqual(reconcile(spec, out), 0)
                rows = [json.loads(line) for line in (folder / "reauth.jsonl").read_text(encoding="utf-8").splitlines()]
                self.assertEqual(rows[-1]["record"], "success")
                self.assertIn("time", rows[-1])
            finally:
                server.shutdown()

    def test_non_get_never_reaches_the_server(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            server = _serve()
            try:
                http = ReadOnlyHttp(lambda: "TOKEN", base_url=f"http://127.0.0.1:{server.server_port}")
                with self.assertRaises(Exception):
                    http.as_getter()("PUT", "/trader/v1/accounts/x", None)
                self.assertEqual(server.methods, [])
                self.assertEqual(server.token_posts, [])
            finally:
                server.shutdown()

    def test_two_processes_refresh_once(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            server = _serve()
            try:
                spec = _spec(folder, server)
                script = folder / "worker.py"
                script.write_text(textwrap.dedent(f"""
                    import sys
                    from datetime import datetime, timezone
                    from pathlib import Path
                    sys.path.insert(0, r"{ROOT / "research"}")
                    from live_pilot.token_provider import get_access_token, oauth_refresh
                    now = datetime(2024, 6, 1, 12, tzinfo=timezone.utc)
                    def refresh(token, moment):
                        return oauth_refresh(token, "cid", "csec", token_url="http://127.0.0.1:{server.server_port}/v1/oauth/token")
                    get_access_token(Path(r"{spec["store_path"]}"), refresh=refresh, now=now, log_path=Path(r"{spec["reauth_log"]}"), lock_timeout_seconds=5)
                """), encoding="utf-8")
                first = subprocess.Popen([sys.executable, str(script)])
                second = subprocess.Popen([sys.executable, str(script)])
                self.assertEqual(first.wait(timeout=20), 0)
                self.assertEqual(second.wait(timeout=20), 0)
                self.assertEqual(len(server.token_posts), 1)
            finally:
                server.shutdown()

    def test_list_account_warns_and_does_not_log_the_hash(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            server = _serve()
            try:
                server.accounts = [
                    {"accountNumber": "11111234", "hashValue": HASH},
                    {"accountNumber": "99990000", "hashValue": "OTHERHASH0000"},
                ]
                spec = _spec(folder, server, read_line=lambda prompt: "CONNECT-READONLY-LIST")
                out = io.StringIO()
                self.assertEqual(list_account(spec, out), 0)
                text = out.getvalue()
                self.assertIn(HASH, text)
                self.assertIn("只勾选小账户", text)
                self.assertIn("不要 setx", text)
                log_path = folder / "reauth.jsonl"
                log = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
                self.assertNotIn(HASH, log)
                self.assertNotIn("OTHERHASH0000", log)
            finally:
                server.shutdown()

    def test_token_http_status_and_closed_port(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            server = _serve()
            try:
                server.fail_auth = True
                server.fail_code = 400
                spec = _spec(folder, server)
                _expected(folder)
                out = io.StringIO()
                self.assertEqual(reconcile(spec, out), 1)
                self.assertEqual(server.token_posts[0]["grant_type"], "refresh_token")
            finally:
                server.shutdown()
        with self.assertRaises(NetworkFailure):
            oauth_refresh("r", "id", "sec", token_url="http://127.0.0.1:9/v1/oauth/token")

    def test_missed_week_resets_the_streak(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            log = folder / "reconcile.jsonl"
            rows = [
                {"time": "2024-01-02T00:00:00+00:00", "kind": "connectivity_check", "consistent_with_expected": True},
                {"time": "2024-01-03T00:00:00+00:00", "kind": "reconcile", "consistent_with_expected": True},
                {"time": "2024-01-20T00:00:00+00:00", "kind": "reconcile", "consistent_with_expected": True},
                {"time": "2024-01-27T00:00:00+00:00", "kind": "reconcile", "consistent_with_expected": True},
            ]
            log.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            report = status_from_log(log, "2024-01-01", "2024-01-29")
            self.assertEqual(report["elapsed_weeks"], 4)
            self.assertEqual(report["failed_weeks"], [1])
            self.assertEqual(report["consecutive_consistent_weeks"], 2)
            self.assertTrue(report["has_failed_week"])
            out = io.StringIO()
            expected = folder / "expected_state.json"
            expected.write_text(json.dumps({
                "date": "2024-01-01",
                "account_last4": "1234",
                "symbol": "PLACEHOLDER",
                "side": "BUY",
                "quantity": 1,
                "limit_price": "10.00",
                "fill_date": "2024-01-01",
                "expected_positions": [],
                "expected_open_orders": [],
            }), encoding="utf-8")
            code = status({
                "expected_path": expected,
                "jsonl": log,
                "today": "2024-01-29",
            }, out)
            self.assertEqual(code, 0)
            self.assertIn("连续一致周数 2", out.getvalue())


if __name__ == "__main__":
    unittest.main()
