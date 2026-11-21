"""只读对账。本模块没有发送函数，也不导入下单模块。

确认栏不是「是」时，连接函数直接拒绝。回放演练不访问网络。
报价只进入打印结果，不进入 JSONL。
"""

from __future__ import annotations

import json
import os
import sys
from decimal import Decimal
from pathlib import Path


class ReconcileRefused(RuntimeError):
    pass


def connect_readonly() -> None:
    """确认栏为否。这里没有套接字，也没有券商客户端。"""
    raise ReconcileRefused("未连接：只读确认不是「是」。不调用任何接口。")


def mask_account(account_hash: str) -> str:
    text = str(account_hash or "").strip()
    if len(text) < 4:
        return "****"
    return "****" + text[-4:]


def _append(path: Path, record: dict) -> bool | None:
    previous = None
    if path.exists():
        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        for line in reversed(lines):
            row = json.loads(line)
            if "positions" in row:
                previous = row
                break
    if previous is None:
        changed = None
    else:
        changed = (
            previous.get("positions") != record.get("positions")
            or previous.get("orders") != record.get("orders")
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    return changed


def _file_record(account_last4: str, funds: str, positions: list, orders: list) -> dict:
    return {
        "mode": "replay",
        "account": account_last4,
        "available_funds": funds,
        "positions": positions,
        "open_orders": orders,
        "token_remaining": "未验证",
    }


def _print_view(record: dict, ratio: str, changed: bool | None) -> dict:
    highlight = "无上一条" if changed is None else ("持仓或未成交订单与上一条不同" if changed else "与上一条相同")
    return {
        "account": record["account"],
        "available_funds": record["available_funds"],
        "positions": record["positions"],
        "open_orders": record["open_orders"],
        "token_remaining": record["token_remaining"],
        "share_of_funds": ratio,
        "highlight": highlight,
        "connected": False,
    }


def replay_drill(path: Path) -> list[dict]:
    """用演练常数走两步。10.00 不是行情。"""
    account = mask_account("REPLAY00001234")
    funds = "100.00"
    price = Decimal("10.00")
    ratio = format(price / Decimal(funds), "f")
    steps = [
        ([], []),
        ([{"symbol": "PLACEHOLDER", "quantity": 1}], []),
    ]
    printed = []
    for positions, orders in steps:
        record = _file_record(account, funds, positions, orders)
        changed = _append(path, record)
        printed.append(_print_view(record, ratio, changed))
    return printed


EXPECTED_FIELDS = (
    "date",
    "account_last4",
    "symbol",
    "side",
    "quantity",
    "limit_price",
    "expected_positions",
    "expected_open_orders",
)

REPLAY_OBSERVED = {
    "account_last4": "1234",
    "positions": [{"symbol": "PLACEHOLDER", "quantity": 1}],
    "open_orders": [],
}


def load_expected(path: Path) -> dict:
    """成交后人工写在 JSON 对象后面的变更说明行不参与对账。"""
    if not path.is_file():
        raise ReconcileRefused("拒绝运行：没有 expected_state.json。请先手写预期状态，再下单。")
    stripped = path.read_text(encoding="utf-8").lstrip("\ufeff").lstrip()
    if not stripped:
        raise ReconcileRefused("拒绝运行：预期状态不是对象。")
    try:
        data, _end = json.JSONDecoder().raw_decode(stripped)
    except json.JSONDecodeError:
        raise ReconcileRefused("拒绝运行：预期状态不是对象。") from None
    if not isinstance(data, dict):
        raise ReconcileRefused("拒绝运行：预期状态不是对象。")
    missing = [key for key in EXPECTED_FIELDS if key not in data]
    if missing:
        raise ReconcileRefused("拒绝运行：预期状态缺少字段。工具不补写预期。")
    return data


def _rows(rows, kind: str) -> list[tuple]:
    if not isinstance(rows, list):
        raise ReconcileRefused(f"拒绝运行：{kind}不是列表。")
    normalized = []
    for row in rows:
        if not isinstance(row, dict):
            raise ReconcileRefused(f"拒绝运行：{kind}里有非对象。")
        normalized.append((
            str(row.get("symbol") or "").upper(),
            str(row.get("side") or "").upper(),
            row.get("quantity"),
        ))
    return sorted(normalized)


def compare_expected(expected: dict, observed: dict) -> list[str]:
    diffs = []
    if str(observed.get("account_last4") or "") != str(expected.get("account_last4") or ""):
        diffs.append("账户末4位与预期不一致")
    expected_positions = _rows(expected.get("expected_positions"), "预期持仓")
    observed_positions = _rows(observed.get("positions"), "实际持仓")
    if expected_positions != observed_positions:
        diffs.append(f"持仓不符 预期 {expected_positions} 实际 {observed_positions}")
    expected_orders = _rows(expected.get("expected_open_orders"), "预期未成交订单")
    observed_orders = _rows(observed.get("open_orders"), "实际未成交订单")
    extra = [row for row in observed_orders if row not in expected_orders]
    missing_orders = [row for row in expected_orders if row not in observed_orders]
    if extra:
        diffs.append(f"多出订单 {extra}")
    if missing_orders:
        diffs.append(f"缺少订单 {missing_orders}")
    return diffs


def reconcile_expected(expected_path: Path, observed: dict, log_path: Path, *, now: str) -> dict:
    expected = load_expected(expected_path)
    diffs = compare_expected(expected, observed)
    record = {
        "time": now,
        "consistent_with_expected": not diffs,
        "token_remaining": "未验证",
        "account": mask_account(str(expected.get("account_last4") or "")),
        "positions": observed.get("positions") or [],
        "open_orders": observed.get("open_orders") or [],
    }
    changed = _append(log_path, record)
    if changed is None:
        highlight = "无上一条"
    elif changed:
        highlight = "持仓或未成交订单与上一条不同"
    else:
        highlight = "与上一条相同"
    return {
        "time": record["time"],
        "consistent_with_expected": record["consistent_with_expected"],
        "token_remaining": record["token_remaining"],
        "account": record["account"],
        "diffs": diffs,
        "highlight": highlight,
        "connected": False,
    }


def pull_readonly(gateway, account_hash: str) -> dict:
    from live_pilot.readonly_api import ReadOnlyGateway
    if not isinstance(gateway, ReadOnlyGateway):
        raise ReconcileRefused("拒绝：对账不接受完整客户端。")
    return {
        "account": gateway.get_account(account_hash),
        "orders": gateway.get_orders(account_hash),
    }


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    from live_pilot.preflight import PreflightRefused, evaluate, live_snapshot
    try:
        task_states, command_lines = live_snapshot()
        evaluate(task_states, command_lines)
    except PreflightRefused as error:
        print(error)
        return 2
    if any(arg == "--readonly-confirmed" or arg.startswith("--live") for arg in args):
        print("未连接：确认栏为否。不调用任何接口。")
        return 2
    if "--replay" not in args:
        print("未连接。回放请加 --replay。确认栏为否时不读取账户。")
        return 2
    if "--expected" in args:
        expected_path = Path(args[args.index("--expected") + 1])
    else:
        expected_path = Path("expected_state.json")
    if not expected_path.is_file():
        print("拒绝运行：没有 expected_state.json。请先手写预期状态，再下单。")
        return 2
    if "--log" in args:
        path = Path(args[args.index("--log") + 1])
    else:
        path = Path(os.environ.get("TEMP") or ".") / "aiq-pilot-reconcile-replay.jsonl"
    view = reconcile_expected(
        expected_path,
        REPLAY_OBSERVED,
        path,
        now="replay",
    )
    print(json.dumps(view, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    if __package__ in {None, ""}:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    raise SystemExit(main())
