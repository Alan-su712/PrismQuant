"""重授权记录与空 fill_date。假服务器，不打开本机真实令牌。"""

from __future__ import annotations

import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(r"F:\AI Quant")
sys.path.insert(0, str(ROOT / "research"))
sys.path.insert(0, str(ROOT / "tests"))

import schwab_oauth
from live_pilot.pilot_cli import reconcile, status
from live_pilot.weeks import status_from_log
from test_pilot_closed_loop import NOW, _expected, _serve, _spec

T1 = "2024-05-01T00:00:00+00:00"
T2 = "2024-05-28T00:00:00+00:00"
PAST = "2024-06-01T10:00:00+00:00"
FUTURE = "2024-06-08T00:00:00+00:00"


def _fp(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


def _rows(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _install(store: Path, refresh: str, expires: str, issued: str | None = None) -> None:
    token = {
        "access_token": "ACCESS-" + _fp(refresh),
        "refresh_token": refresh,
        "expires_at": expires,
    }
    body = {
        "client_id": "cid",
        "client_secret": "csec",
        "token": token,
    }
    if issued is not None:
        token["issued_at"] = issued
        body["issued_at"] = issued
    schwab_oauth._write_store(body, store)


def _secrets(*values: str) -> list[str]:
    return list(values)


class ReauthAndFillDateTest(unittest.TestCase):
    def _assert_tokens_absent(self, text: str, secrets: list[str]) -> None:
        for secret in secrets:
            self.assertNotIn(secret, text)
            self.assertNotIn(hashlib.sha256(secret.encode("utf-8")).hexdigest(), text)

    def test_early_weekly_reauth_is_recorded(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            server = _serve()
            try:
                _expected(folder, fill_date="2024-06-01")
                spec = _spec(folder, server)
                _install(spec["store_path"], "WEEKLY-OLD-REFRESH", PAST, T1)
                out = io.StringIO()
                self.assertEqual(reconcile(spec, out), 0)
                saved = (folder / "reconcile.jsonl").read_text(encoding="utf-8")
                self.assertNotIn("reauth_detected", saved)
                stored = schwab_oauth._read_store(spec["store_path"])
                self.assertEqual(stored.get("issued_at"), T1)
                _install(spec["store_path"], "WEEKLY-NEW-REFRESH", FUTURE, T2)
                out = io.StringIO()
                self.assertEqual(reconcile(spec, out), 0)
                rows = _rows(folder / "reconcile.jsonl")
                found = [row for row in rows if row.get("kind") == "reauth_detected"]
                self.assertEqual(len(found), 1)
                self.assertEqual(found[0]["outcome"], "success")
                self.assertEqual(found[0]["time"], NOW.isoformat())
                self.assertEqual(found[0]["token_issued_at"], T2)
                self.assertNotIn("refresh_fingerprint", found[0])
                text = (folder / "reconcile.jsonl").read_text(encoding="utf-8")
                self._assert_tokens_absent(text, _secrets("WEEKLY-OLD-REFRESH", "WEEKLY-NEW-REFRESH", "REFRESHED-REFRESH", "REFRESHED-ACCESS"))
                out = io.StringIO()
                code = status({
                    "expected_path": folder / "expected_state.json",
                    "jsonl": folder / "reconcile.jsonl",
                    "reauth_log": folder / "reauth.jsonl",
                    "today": "2024-06-01",
                }, out)
                self.assertEqual(code, 0)
                report = out.getvalue()
                self.assertIn("v2(c) 来源 检测到重授权后首次成功 1", report)
                self.assertIn("v2(c) 来源 失败后首次成功 0", report)
            finally:
                server.shutdown()
                server.server_close()

    def test_reauth_after_failure_is_recorded(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            server = _serve()
            try:
                _expected(folder, fill_date="2024-06-01")
                spec = _spec(folder, server)
                server.fail_auth = True
                out = io.StringIO()
                self.assertEqual(reconcile(spec, out), 1)
                rows = _rows(folder / "reconcile.jsonl")
                self.assertEqual([row.get("kind") for row in rows], ["token_baseline"])
                self.assertEqual(rows[0]["refresh_fingerprint"], _fp("OLD-REFRESH"))
                self.assertEqual(len(rows[0]["refresh_fingerprint"]), 12)
                self.assertNotIn("outcome", rows[0])
                server.fail_auth = False
                schwab_oauth.save_token({
                    "access_token": "AFTER-ACCESS",
                    "refresh_token": "AFTER-REFRESH",
                    "expires_at": FUTURE,
                }, store_path=spec["store_path"])
                out = io.StringIO()
                self.assertEqual(reconcile(spec, out), 0)
                rows = _rows(folder / "reconcile.jsonl")
                found = [row for row in rows if row.get("kind") == "reauth_detected"]
                self.assertEqual(len(found), 1)
                self.assertEqual(found[0]["outcome"], "success")
                self.assertIn("time", found[0])
                self.assertEqual(found[0]["refresh_fingerprint"], _fp("AFTER-REFRESH"))
                auth_rows = _rows(folder / "reauth.jsonl")
                self.assertEqual([row["record"] for row in auth_rows], ["failure", "success"])
                server.fail_auth = True
                schwab_oauth.save_token({
                    "access_token": "FAIL-ACCESS",
                    "refresh_token": "FAIL-REFRESH",
                    "expires_at": PAST,
                }, store_path=spec["store_path"])
                out = io.StringIO()
                self.assertEqual(reconcile(spec, out), 1)
                found = [row for row in _rows(folder / "reconcile.jsonl") if row.get("kind") == "reauth_detected"]
                self.assertEqual([row["outcome"] for row in found], ["success", "failure"])
                self.assertEqual(found[-1]["refresh_fingerprint"], _fp("FAIL-REFRESH"))
                self.assertIn("time", found[-1])
                text = (folder / "reconcile.jsonl").read_text(encoding="utf-8")
                self._assert_tokens_absent(text, _secrets(
                    "OLD-REFRESH",
                    "OLD-ACCESS",
                    "AFTER-REFRESH",
                    "AFTER-ACCESS",
                    "FAIL-REFRESH",
                    "FAIL-ACCESS",
                    "REFRESHED-REFRESH",
                    "REFRESHED-ACCESS",
                ))
                out = io.StringIO()
                code = status({
                    "expected_path": folder / "expected_state.json",
                    "jsonl": folder / "reconcile.jsonl",
                    "reauth_log": folder / "reauth.jsonl",
                    "today": "2024-06-01",
                }, out)
                self.assertEqual(code, 0)
                report = out.getvalue()
                self.assertIn("v2(c) 来源 失败后首次成功 1", report)
                self.assertIn("v2(c) 来源 检测到重授权后首次成功 1", report)
            finally:
                server.shutdown()
                server.server_close()

    def test_empty_fill_date_does_not_start_weeks(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            log = folder / "reconcile.jsonl"
            log.write_text(json.dumps({
                "time": "2024-06-01T00:00:00+00:00",
                "kind": "reconcile",
                "consistent_with_expected": True,
            }) + "\n", encoding="utf-8")
            expected = folder / "expected_state.json"
            body = {
                "date": "2024-06-01",
                "account_last4": "1234",
                "symbol": "PLACEHOLDER",
                "side": "BUY",
                "quantity": 1,
                "limit_price": "10.00",
                "fill_date": "",
                "expected_positions": [],
                "expected_open_orders": [],
            }
            expected.write_text(json.dumps(body), encoding="utf-8")
            out = io.StringIO()
            self.assertEqual(status({
                "expected_path": expected,
                "jsonl": log,
                "today": "2024-06-29",
            }, out), 0)
            self.assertEqual(out.getvalue(), "尚未成交，4 周未开始\n")
            body["fill_date"] = "   "
            expected.write_text(json.dumps(body), encoding="utf-8")
            out = io.StringIO()
            self.assertEqual(status({
                "expected_path": expected,
                "jsonl": log,
                "today": "2024-06-29",
            }, out), 0)
            self.assertEqual(out.getvalue(), "尚未成交，4 周未开始\n")
            template = json.loads((ROOT / "expected_state.template.json").read_text(encoding="utf-8"))
            self.assertEqual(template["fill_date"], "")
            self.assertIn("尚未成交，4 周未开始", template["_comments"]["fill_date"])

    def test_change_note_after_json_still_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            expected = folder / "expected_state.json"
            body = {
                "date": "2024-06-01",
                "account_last4": "1234",
                "symbol": "PLACEHOLDER",
                "side": "BUY",
                "quantity": 1,
                "limit_price": "10.00",
                "fill_date": "2024-06-01",
                "expected_positions": [],
                "expected_open_orders": [],
            }
            expected.write_text(
                json.dumps(body) + "\n变更说明：成交后补入 fill_date。\n",
                encoding="utf-8",
            )
            out = io.StringIO()
            code = status({
                "expected_path": expected,
                "jsonl": folder / "reconcile.jsonl",
                "today": "2024-06-01",
            }, out)
            self.assertEqual(code, 0)
            self.assertIn("连续一致周数 0", out.getvalue())
            self.assertNotIn("尚未成交", out.getvalue())

    def test_missed_week_resets_the_streak(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            log = folder / "reconcile.jsonl"
            log.write_text("".join(json.dumps(row) + "\n" for row in [
                {"time": "2024-01-03T00:00:00+00:00", "kind": "reconcile", "consistent_with_expected": True},
                {
                    "time": "2024-01-10T00:00:00+00:00",
                    "kind": "reauth_detected",
                    "outcome": "success",
                    "token_issued_at": "2024-01-10T00:00:00+00:00",
                },
            ]), encoding="utf-8")
            report = status_from_log(log, "2024-01-01", "2024-01-15")
            self.assertEqual(report["elapsed_weeks"], 2)
            self.assertEqual(report["failed_weeks"], [1])
            self.assertEqual(report["consecutive_consistent_weeks"], 0)
            self.assertTrue(report["has_failed_week"])
            later = folder / "later.jsonl"
            later.write_text("".join(json.dumps(row) + "\n" for row in [
                {"time": "2024-01-02T00:00:00+00:00", "kind": "connectivity_check", "consistent_with_expected": True},
                {"time": "2024-01-03T00:00:00+00:00", "kind": "reconcile", "consistent_with_expected": True},
                {"time": "2024-01-20T00:00:00+00:00", "kind": "reconcile", "consistent_with_expected": True},
                {"time": "2024-01-27T00:00:00+00:00", "kind": "reconcile", "consistent_with_expected": True},
            ]), encoding="utf-8")
            report = status_from_log(later, "2024-01-01", "2024-01-29")
            self.assertEqual(report["elapsed_weeks"], 4)
            self.assertEqual(report["failed_weeks"], [1])
            self.assertEqual(report["consecutive_consistent_weeks"], 2)
            self.assertTrue(report["has_failed_week"])


if __name__ == "__main__":
    unittest.main()
