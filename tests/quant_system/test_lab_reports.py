"""三组报告仅用离线样例，核对界面与操作台读取同一套规则。"""
import hashlib
import json
from types import SimpleNamespace

import pytest

from quant_system.cli.console import QuantDeveloperConsole
from quant_system.dashboard.routes_research_os import handle_research_os_get
from quant_system.research_os.lab_reports import GROUPS, load_report


@pytest.fixture
def reports(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    folder = tmp_path / "PrismQuant" / "research-lab"
    folder.mkdir(parents=True)
    index = {"version": 1}
    for group in GROUPS:
        rows = [dict(label=name, unit="美元", digits=2, values=values) for name, values in
                (("毛额", [5, None]), ("费用", [5, 3]), ("净额", [0, None]))]
        rows[-1]["sum"] = [1, -2]
        case = dict(name="单一费用", period="离线", note="样例", columns=["左", "右"], rows=rows)
        study = dict(name="模拟对照", status="rejected", finding="未通过", limit="仅样例", source="示例", cases=[case])
        data = dict(group=group, version=1, as_of_utc="2024-12-31T00:00:00Z", studies=[study])
        raw = json.dumps(data, ensure_ascii=False).encode()
        (folder / f"{group}.json").write_bytes(raw)
        index[group] = hashlib.sha256(raw).hexdigest()
    (folder / "manifest.json").write_text(json.dumps(index))
    return folder


def _get(groups, host="127.0.0.1"):
    replies = []
    handler = SimpleNamespace(client_address=(host, 1), _send_json=lambda data, status=200: replies.append((status, data)))
    assert handle_research_os_get(handler, None, "/api/research/lab", {"group": groups})
    return replies[0]


@pytest.mark.parametrize("group", GROUPS)
def test_lab_console_matches_http(reports, group):
    status, data = _get([group])
    assert status == 200 and data["report"] == load_report(group)
    output = []
    cli = QuantDeveloperConsole(print_fn=output.append, initial_lang="zh-CN")
    assert cli.execute_line(f"lab {group} 1 1 --json") == 0
    assert json.loads(output[-1])[group] == data["report"]
    assert cli.execute_line(f"lab {group} 1 1") == 0
    assert "0.00 | —" in output[-1]
    assert cli.execute_line(f"lab {group} 0") == 1
    assert cli.execute_line(f"lab {group} 1 2") == 1


def test_lab_scope_and_digest(reports):
    assert _get(["us"], "192.0.2.5")[0] == 403
    for args in ([], ["../us"], ["us", "crypto"]):
        assert _get(args)[0] == 400
    (reports / "us.json").write_bytes((reports / "crypto.json").read_bytes())
    assert _get(["us"])[0] == 422
    assert _get(["crypto"])[0] == 200
    (reports / "prediction.json").unlink()
    assert _get(["prediction"])[0] == 422


@pytest.mark.parametrize("old,new", [
    ('"us"', '"crypto"'), ('"version": 1', '"version": 1, "version": 1'),
    ('"values": [0, null]', '"values": [0.01, null]'), ("[0, null]", "[0, 0]"),
    ("[1, -2]", "[1, 1]"), ("[1, -2]", "[1, 3]"), ("[1, -2]", "[1, 0]"),
    ("[0, null]", "[NaN, null]"), ("[0, null]", "[1e-13, null]"),
    ("未通过", "未通过\\u001b"), ("2024-12-31", "9999-12-31"), ("rejected", "approved"),
])
def test_lab_invalid_even_if_rehashed(reports, old, new):
    path = reports / "us.json"
    raw = path.read_bytes()
    changed = raw.replace(old.encode(), new.encode())
    assert raw != changed
    path.write_bytes(changed)
    manifest = reports / "manifest.json"
    index = json.loads(manifest.read_bytes())
    index["us"] = hashlib.sha256(changed).hexdigest()
    manifest.write_text(json.dumps(index))
    assert _get(["us"])[0] == 422
