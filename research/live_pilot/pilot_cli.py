"""试点唯一入口。正式主机写死在只读 HTTP 模块里。这里没有改写主机的参数。"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from live_pilot.preflight import PreflightRefused, evaluate
from live_pilot.readonly_http import ReadOnlyHttp
from live_pilot.reauth_marker import append_jsonl, last_marker, marker_changed, observe_store
from live_pilot.reconcile import ReconcileRefused, _append, compare_expected, load_expected
from live_pilot.token_provider import REAUTH_HINT, TokenError, get_access_token
from live_pilot.weeks import status_from_log, v2c_sources

CLOSED = {"FILLED", "CANCELED", "CANCELLED", "REJECTED", "EXPIRED", "REPLACED"}


class PilotRefused(RuntimeError):
    pass


def account_last4(account_hash: str) -> str:
    text = str(account_hash or "").strip()
    if len(text) < 4:
        raise PilotRefused("拒绝：账户哈希不足 4 位。")
    return text[-4:]


def phrase_for(command: str, account_hash: str) -> str:
    if command == "list_account":
        return "CONNECT-READONLY-LIST"
    return "CONNECT-READONLY-" + account_last4(account_hash)


def require_phrase(expected: str, *, isatty, read_line) -> None:
    if not isatty():
        raise PilotRefused("拒绝：非交互终端不能确认。没有绕过参数。")
    typed = read_line("确认短语：")
    if str(typed).strip() != expected:
        raise PilotRefused("拒绝：确认短语不正确。")


def _positions(payload: dict) -> list[dict]:
    account = payload.get("securitiesAccount") if isinstance(payload, dict) else None
    rows = []
    if isinstance(account, dict):
        rows = account.get("positions") or []
    elif isinstance(payload, dict):
        rows = payload.get("positions") or []
    result = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        instrument = row.get("instrument") or {}
        symbol = str(instrument.get("symbol") or row.get("symbol") or "").upper()
        quantity = row.get("longQuantity", row.get("quantity", 0))
        result.append({"symbol": symbol, "quantity": quantity})
    return result


def _orders(payload: dict) -> list[dict]:
    rows = payload.get("items") if isinstance(payload, dict) else None
    if rows is None and isinstance(payload, dict):
        rows = payload.get("orders") or []
    result = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        status = str(row.get("status") or "").upper()
        if status in CLOSED:
            continue
        legs = row.get("orderLegCollection") or [row]
        leg = legs[0] if legs else {}
        instrument = leg.get("instrument") or {}
        result.append({
            "symbol": str(instrument.get("symbol") or leg.get("symbol") or "").upper(),
            "side": str(leg.get("instruction") or leg.get("side") or "").upper(),
            "quantity": leg.get("quantity", 0),
        })
    return result


def _funds(payload: dict):
    account = payload.get("securitiesAccount") if isinstance(payload, dict) else None
    balances = account.get("currentBalances") if isinstance(account, dict) else None
    if isinstance(balances, dict) and "cashAvailableForTrading" in balances:
        return balances.get("cashAvailableForTrading")
    return None


def _observed(account_payload: dict, orders_payload: dict, last4: str) -> dict:
    number = ""
    account = account_payload.get("securitiesAccount") if isinstance(account_payload, dict) else None
    if isinstance(account, dict):
        number = str(account.get("accountNumber") or "")
    return {
        "account_last4": (number[-4:] if len(number) >= 4 else last4),
        "positions": _positions(account_payload),
        "open_orders": _orders(orders_payload),
    }


def _token_line(store_path: Path, now: datetime) -> str:
    from live_pilot.token_provider import _read_store
    data = _read_store(store_path)
    raw = data.get("expires_at")
    if not raw:
        return "未验证"
    text = str(raw)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        expires = datetime.fromisoformat(text)
    except ValueError:
        return "未验证"
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    seconds = int((expires - now).total_seconds())
    if seconds >= 0:
        return f"还有 {seconds // 60} 分钟"
    return "已过期"


def _print_summary(out, *, last4: str, funds, ratio: str, observed: dict, diffs: list[str], highlight: str, token_line: str) -> None:
    out.write(f"账户末4位 {last4}\n")
    out.write(f"可用资金 {funds}\n")
    out.write(f"1股占比 {ratio}\n")
    out.write(f"持仓 {observed['positions']}\n")
    out.write(f"未成交订单 {observed['open_orders']}\n")
    out.write(f"token剩余 {token_line}\n")
    if diffs:
        out.write("与预期不一致\n")
        for item in diffs:
            out.write(item + "\n")
        out.write("下一步：停止。不要在网页上再下单，先对照预期文件。\n")
    else:
        out.write("与预期一致\n")
    out.write(highlight + "\n")


def _source_line(label: str, times: list[str]) -> str:
    if not times:
        return f"v2(c) 来源 {label} 0"
    return f"v2(c) 来源 {label} {len(times)} " + " ".join(times)


def _run_read(spec: dict) -> dict:
    evaluate(spec["task_states"], spec["command_lines"])
    require_phrase(spec["phrase"], isatty=spec["isatty"], read_line=spec["read_line"])
    allow_real = bool(spec.get("allow_real", False))
    spec["_marker_before"] = {}
    spec["_marker_before"] = observe_store(Path(spec["store_path"]), allow_real=allow_real)
    access = get_access_token(
        spec["store_path"],
        refresh=spec["refresh"],
        now=spec["now"],
        log_path=spec["reauth_log"],
        lock_timeout_seconds=spec.get("lock_timeout_seconds", 5.0),
        allow_real=allow_real,
    )
    spec["_marker_after"] = observe_store(Path(spec["store_path"]), allow_real=allow_real)
    http = ReadOnlyHttp(lambda: access, base_url=spec.get("base_url"))
    gateway = http.gateway()
    account_hash = spec["account_hash"]
    account_payload = gateway.get_account(account_hash)
    orders_payload = gateway.get_orders(account_hash)
    return {
        "http": http,
        "account_payload": account_payload,
        "orders_payload": orders_payload,
        "access": access,
    }


def list_account(spec: dict, out) -> int:
    try:
        evaluate(spec["task_states"], spec["command_lines"])
        require_phrase("CONNECT-READONLY-LIST", isatty=spec["isatty"], read_line=spec["read_line"])
        access = get_access_token(
            spec["store_path"],
            refresh=spec["refresh"],
            now=spec["now"],
            log_path=spec["reauth_log"],
            allow_real=bool(spec.get("allow_real", False)),
        )
        http = ReadOnlyHttp(lambda: access, base_url=spec.get("base_url"))
        payload = http.list_accounts()
        items = payload.get("items") if isinstance(payload, dict) else None
        items = items or []
        if len(items) > 1:
            out.write("授权范围包含多个账户，请重新授权并只勾选小账户\n")
        for index, row in enumerate(items, start=1):
            number = str(row.get("accountNumber") or "")
            digest = str(row.get("hashValue") or "")
            tail = number[-4:] if len(number) >= 4 else ""
            out.write(f"{index} 末4位 {tail} 哈希 {digest}\n")
        out.write("把哈希填入当前 PowerShell 会话的环境变量，不要 setx\n")
        return 0
    except PreflightRefused as error:
        out.write(str(error) + "\n")
        return 2
    except PilotRefused as error:
        out.write(str(error) + "\n")
        return 2
    except TokenError:
        out.write(REAUTH_HINT + "\n")
        return 1


def reconcile(spec: dict, out) -> int:
    expected_path = Path(spec["expected_path"])
    try:
        if spec.get("empty_check"):
            expected = {
                "date": spec["now"].date().isoformat(),
                "account_last4": account_last4(spec["account_hash"]),
                "symbol": "",
                "side": "",
                "quantity": 0,
                "limit_price": "",
                "expected_positions": [],
                "expected_open_orders": [],
            }
            kind = "connectivity_check"
        else:
            expected = load_expected(expected_path)
            kind = "reconcile"
        spec = dict(spec)
        spec["phrase"] = phrase_for("reconcile", spec["account_hash"])
        jsonl_path = Path(spec["jsonl"])
        fetched = _run_read(spec)
        before = spec.get("_marker_before") or {}
        detected = marker_changed(last_marker(jsonl_path), before)
        observed = _observed(
            fetched["account_payload"],
            fetched["orders_payload"],
            account_last4(spec["account_hash"]),
        )
        diffs = compare_expected(expected, observed)
        token_line = _token_line(spec["store_path"], spec["now"])
        record = {
            "time": spec["now"].isoformat(),
            "kind": kind,
            "consistent_with_expected": not diffs,
            "token_remaining": token_line if token_line != "未验证" else "未验证",
            "account": "****" + observed["account_last4"],
            "positions": observed["positions"],
            "open_orders": observed["open_orders"],
        }
        marker = spec.get("_marker_after") or before
        if marker:
            record.update(marker)
        changed = _append(jsonl_path, record)
        if detected:
            event = {
                "kind": "reauth_detected",
                "outcome": "success",
                "time": spec["now"].isoformat(),
            }
            event.update(marker)
            append_jsonl(jsonl_path, event)
        if changed is None:
            highlight = "无上一条"
        elif changed:
            highlight = "持仓或未成交订单与上一条不同"
        else:
            highlight = "与上一条相同"
        funds = _funds(fetched["account_payload"])
        ratio = "未验证"
        price = expected.get("limit_price")
        if funds not in (None, "", 0) and price not in (None, ""):
            ratio = format(Decimal(str(price)) / Decimal(str(funds)), "f")
        _print_summary(
            out,
            last4=observed["account_last4"],
            funds=funds,
            ratio=ratio,
            observed=observed,
            diffs=diffs,
            highlight=highlight,
            token_line=token_line,
        )
        if diffs:
            return 1
        return 0
    except ReconcileRefused as error:
        out.write(str(error) + "\n")
        out.write("下一步：先手写 expected_state.json，再下单。\n")
        return 2
    except PreflightRefused as error:
        out.write(str(error) + "\n")
        out.write("下一步：先停用 AIQuant-V47-Forward 和 AIQuant-Console。本工具不停用。\n")
        return 2
    except PilotRefused as error:
        out.write(str(error) + "\n")
        return 2
    except TokenError:
        jsonl_path = Path(spec["jsonl"])
        before = spec.get("_marker_before") or {}
        detected = marker_changed(last_marker(jsonl_path), before) if before else False
        if detected:
            event = {
                "kind": "reauth_detected",
                "outcome": "failure",
                "time": spec["now"].isoformat(),
            }
            event.update(before)
            append_jsonl(jsonl_path, event)
        elif before:
            append_jsonl(jsonl_path, {
                "kind": "token_baseline",
                "time": spec["now"].isoformat(),
                **before,
            })
        out.write(REAUTH_HINT + "\n")
        return 1


def empty_check(spec: dict, out) -> int:
    spec = dict(spec)
    spec["empty_check"] = True
    return reconcile(spec, out)


def status(spec: dict, out) -> int:
    expected = load_expected(Path(spec["expected_path"]))
    fill_date = str(expected.get("fill_date") or "").strip()
    if not fill_date:
        out.write("尚未成交，4 周未开始\n")
        return 0
    report = status_from_log(Path(spec["jsonl"]), fill_date, spec["today"])
    sources = v2c_sources(Path(spec["jsonl"]), spec.get("reauth_log"))
    out.write(f"连续一致周数 {report['consecutive_consistent_weeks']}\n")
    out.write(f"有失败周 {report['has_failed_week']}\n")
    out.write(f"距买入成交日已过周数 {report['elapsed_weeks']}\n")
    out.write(_source_line("失败后首次成功", sources["failure_then_success"]) + "\n")
    out.write(_source_line("检测到重授权后首次成功", sources["reauth_then_success"]) + "\n")
    return 0


def _live_refresh(token: str, now: datetime) -> dict:
    oauth = __import__("schwab_oauth")
    from live_pilot.token_provider import oauth_refresh
    client_id, client_secret = oauth.app_credentials()
    return oauth_refresh(token, client_id, client_secret)


def _option(args: list[str], name: str, default: str) -> str:
    if name not in args:
        return default
    return args[args.index(name) + 1]


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in {"list_account", "reconcile", "empty_check", "status"}:
        print("用法：list_account、reconcile、empty_check、status。不能改写主机。")
        return 2
    for arg in args[1:]:
        if arg.startswith("-") and arg not in {"--expected", "--log"}:
            print("拒绝：不能从命令行改写主机。")
            return 2
    if not sys.stdin.isatty():
        print("拒绝：非交互终端不能确认。没有绕过参数。")
        return 2
    from live_pilot.preflight import live_snapshot
    from live_pilot.token_provider import real_store_path
    states, commands = live_snapshot()
    command = args[0]
    if command == "status":
        from live_pilot.token_provider import real_store_path
        return status({
            "expected_path": _option(args, "--expected", "expected_state.json"),
            "jsonl": _option(args, "--log", "pilot_reconcile.jsonl"),
            "reauth_log": real_store_path().with_name("pilot-reauth.jsonl"),
            "today": datetime.now().date().isoformat(),
        }, sys.stdout)
    account_hash = os.environ.get("AIQ_PILOT_ACCOUNT_HASH", "")
    spec = {
        "task_states": states,
        "command_lines": commands,
        "isatty": sys.stdin.isatty,
        "read_line": input,
        "store_path": real_store_path(),
        "refresh": _live_refresh,
        "now": datetime.now(timezone.utc),
        "reauth_log": real_store_path().with_name("pilot-reauth.jsonl"),
        "jsonl": _option(args, "--log", "pilot_reconcile.jsonl"),
        "expected_path": _option(args, "--expected", "expected_state.json"),
        "account_hash": account_hash,
        "allow_real": True,
    }
    if command == "list_account":
        return list_account(spec, sys.stdout)
    if command == "empty_check":
        return empty_check(spec, sys.stdout)
    return reconcile(spec, sys.stdout)


if __name__ == "__main__":
    if __package__ in {None, ""}:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    raise SystemExit(main())
