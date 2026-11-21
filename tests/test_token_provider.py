"""假令牌存储上的供给层测试。不打开本机真实令牌文件。"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(r"F:\AI Quant")
sys.path.insert(0, str(ROOT / "research"))

from live_pilot.token_provider import (
    AuthRevoked,
    LockTimeout,
    NetworkFailure,
    TokenError,
    _FileLock,
    get_access_token,
    real_store_path,
)

NOW = datetime(2024, 6, 1, tzinfo=timezone.utc)
SECRET = "SECRET-TOKEN-VALUE"
ACCOUNT = "998877665544"


def _store(path: Path, *, expired: bool) -> None:
    when = NOW - timedelta(minutes=5) if expired else NOW + timedelta(hours=1)
    path.write_text(json.dumps({
        "access_token": SECRET,
        "refresh_token": "REFRESH-SECRET",
        "expires_at": when.isoformat(),
    }), encoding="utf-8")


class TokenProviderTest(unittest.TestCase):
    def test_source_has_no_order_endpoints(self):
        text = (ROOT / "research" / "live_pilot" / "token_provider.py").read_text(encoding="utf-8")
        lowered = text.lower()
        self.assertNotIn("place_order", lowered)
        self.assertNotIn("import live_trading", lowered)
        self.assertNotIn("import schwab", lowered)
        for verb in ("post", "put", "delete"):
            self.assertNotIn(f"{verb} /orders", lowered)
            self.assertNotIn(f'"{verb}"' + ", \"/orders\"", lowered)
        self.assertNotIn("/orders", lowered)

    def test_real_store_is_refused_without_reading(self):
        with self.assertRaises(TokenError) as caught:
            get_access_token(
                real_store_path(),
                refresh=lambda token, now: {},
                now=NOW,
                log_path=Path(tempfile.gettempdir()) / "aiq-should-not-matter.jsonl",
            )
        self.assertIn("真实令牌", str(caught.exception))

    def test_failure_classes_and_reauth_records(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            store = folder / "tokens.json"
            log = folder / "reauth.jsonl"
            _store(store, expired=True)

            def fail(token, now):
                raise AuthRevoked(f"revoked {token} account {ACCOUNT}")

            with self.assertRaises(TokenError):
                get_access_token(store, refresh=fail, now=NOW, log_path=log)
            rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(rows[0]["record"], "failure")
            self.assertEqual(rows[0]["category"], "auth")
            self.assertNotIn(SECRET, log.read_text(encoding="utf-8"))
            self.assertNotIn("REFRESH-SECRET", log.read_text(encoding="utf-8"))
            self.assertNotIn(ACCOUNT, log.read_text(encoding="utf-8"))

            def ok(token, now):
                return {
                    "access_token": "NEXT-SECRET",
                    "refresh_token": "NEXT-REFRESH",
                    "expires_at": (now + timedelta(hours=2)).isoformat(),
                }

            got = get_access_token(store, refresh=ok, now=NOW + timedelta(minutes=1), log_path=log)
            self.assertEqual(got, "NEXT-SECRET")
            again = get_access_token(store, refresh=ok, now=NOW + timedelta(minutes=2), log_path=log)
            self.assertEqual(again, "NEXT-SECRET")
            rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([row["record"] for row in rows], ["failure", "success"])
            self.assertIn("time", rows[1])
            self.assertNotIn("NEXT-SECRET", log.read_text(encoding="utf-8"))

    def test_network_and_other_categories(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            store = folder / "tokens.json"
            log = folder / "reauth.jsonl"
            _store(store, expired=True)

            def network(token, now):
                raise NetworkFailure("down")

            with self.assertRaises(TokenError) as caught:
                get_access_token(store, refresh=network, now=NOW, log_path=log)
            self.assertEqual(caught.exception.category, "network")

            def boom(token, now):
                raise RuntimeError("boom")

            with self.assertRaises(TokenError) as caught:
                get_access_token(store, refresh=boom, now=NOW, log_path=folder / "other.jsonl")
            self.assertEqual(caught.exception.category, "other")

    def test_lock_timeout_does_not_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            store = folder / "tokens.json"
            log = folder / "reauth.jsonl"
            _store(store, expired=True)
            before = store.read_text(encoding="utf-8")
            holder = folder / "holder.py"
            holder.write_text(textwrap.dedent(f"""
                import sys, time
                from pathlib import Path
                sys.path.insert(0, r"{ROOT / "research"}")
                from live_pilot.token_provider import _FileLock
                lock = Path(r"{store}").with_name("tokens.json.lock")
                with _FileLock(lock, timeout_seconds=2):
                    time.sleep(1.2)
            """), encoding="utf-8")
            process = subprocess.Popen([sys.executable, str(holder)])
            time.sleep(0.2)
            try:
                with self.assertRaises(LockTimeout):
                    get_access_token(
                        store,
                        refresh=lambda token, now: {"access_token": "nope"},
                        now=NOW,
                        log_path=log,
                        lock_timeout_seconds=0.3,
                    )
            finally:
                self.assertEqual(process.wait(timeout=10), 0)
            self.assertEqual(store.read_text(encoding="utf-8"), before)
            row = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(row["category"], "lock_timeout")
            self.assertEqual(row["record"], "failure")

    def test_two_processes_do_not_clobber(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            store = folder / "tokens.json"
            log = folder / "reauth.jsonl"
            counter = folder / "count.txt"
            counter.write_text("0", encoding="utf-8")
            _store(store, expired=True)
            script = folder / "worker.py"
            script.write_text(textwrap.dedent(f"""
                import sys
                from datetime import timedelta
                from pathlib import Path
                sys.path.insert(0, r"{ROOT / "research"}")
                from live_pilot.token_provider import get_access_token
                store = Path(r"{store}")
                log = Path(r"{log}")
                counter = Path(r"{counter}")
                def refresh(token, now):
                    import time
                    time.sleep(0.4)
                    with counter.open("a", encoding="utf-8") as handle:
                        handle.write("1\\n")
                    return {{
                        "access_token": "CHILD",
                        "refresh_token": "CHILD-REFRESH",
                        "expires_at": (now + timedelta(hours=3)).isoformat(),
                    }}
                from datetime import datetime, timezone
                now = datetime(2024, 6, 1, tzinfo=timezone.utc)
                get_access_token(store, refresh=refresh, now=now, log_path=log, lock_timeout_seconds=5)
            """), encoding="utf-8")
            first = subprocess.Popen([sys.executable, str(script)])
            second = subprocess.Popen([sys.executable, str(script)])
            self.assertEqual(first.wait(timeout=20), 0)
            self.assertEqual(second.wait(timeout=20), 0)
            self.assertEqual(counter.read_text(encoding="utf-8").count("1"), 1)
            saved = json.loads(store.read_text(encoding="utf-8"))
            self.assertEqual(saved["refresh_token"], "CHILD-REFRESH")


if __name__ == "__main__":
    unittest.main()
