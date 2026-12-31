"""请求与代码更新仅使用内存替身和临时配置，不连接服务或运行版本管理命令。"""
from __future__ import annotations

import io
import json
from email.message import Message
from types import SimpleNamespace

import pytest

from quant_system import github_updater as updater
from quant_system.dashboard.routes_trading_settings import handle_trading_post
from quant_system.dashboard.server import _Handler


def _request(data, fields=None):
    h = object.__new__(_Handler)
    h.headers = Message()
    h.headers["Host"] = "127.0.0.1:8080"
    for key, value in fields if fields is not None else [("Content-Length", str(len(data)))]:
        h.headers[key] = value
    h.rfile = io.BytesIO(data)
    h.server = SimpleNamespace(server_port=8080, runtime_config_path=None, secrets_path=None)
    h.path = "/api/system/github-webhook"
    h._send_json = lambda body, status=200: setattr(h, "reply", (status, body))
    return h


@pytest.mark.parametrize("webhook", [False, True])
@pytest.mark.parametrize("fields", [
    [], [("Content-Length", "")], [("Content-Length", "+2")], [("Content-Length", "-1")],
    [("Content-Length", "2_0")], [("Content-Length", "２")], [("Content-Length", "3")],
    [("Content-Length", "2"), ("content-length", "2")],
    [("Content-Length", "2"), ("Content-Length", "3")],
    [("Transfer-Encoding", "chunked"), ("Content-Length", "2")],
    [("Content-Length", "2"), ("Transfer-Encoding", "")], [("Content-Length", "1048577")],
])
def test_message_framing_never_dispatches(monkeypatch, webhook, fields):
    h = _request(b"{}", fields)
    monkeypatch.setattr(updater, "handle_github_webhook_event", lambda **kw: pytest.fail("歧义请求进入业务处理"))
    if webhook:
        h.do_POST()
        assert h.reply[0] == (413 if fields == [("Content-Length", "1048577")] else 400)
    else:
        value, err = h._read_json_body()
        assert value is None and err
    assert h.close_connection is True


@pytest.mark.parametrize("data", [
    b'{"confirm":false,"confirm":true}', b'{"x":[{"k":1,"k":2}]}',
    b'{"x":NaN}', b'{"x":-Infinity}', b'{"x":1e999}', b'{"x":"\xff"}',
    b'{"x":"private-example",}', b"[]", b"null", b" ", b"[" * 2000,
])
def test_reject_ambiguous_json_after_authentication(data, monkeypatch):
    value, err = _request(data)._read_json_body()
    assert value is None and err and "private-example" not in err
    monkeypatch.setattr(updater, "load_runtime_config", lambda *_: SimpleNamespace(github_webhook_enabled=True))
    monkeypatch.setattr(updater, "get_secret", lambda *a, **kw: "SYNTHETIC")
    monkeypatch.setattr(updater, "detect_local_git_info", lambda **kw: pytest.fail("错误体到达更新逻辑"))
    for valid in (False, True):
        received = []
        def verify(raw, *_, calls=received, accepted=valid):
            calls.append(raw)
            return accepted

        monkeypatch.setattr(updater, "verify_github_webhook_signature", verify)
        h = _request(data)
        h.do_POST()
        assert received == [data]
        assert h.reply[0] == (400 if valid else 403)
        assert "private-example" not in str(h.reply)


def test_raw_signature_and_error_privacy(monkeypatch):
    data = '  { "内容" : 1.0 }\r\n'.encode()
    assert _request(data)._read_json_body() == ({"内容": 1.0}, None)
    assert _request(b"")._read_json_body() == ({}, None)
    captured = []

    def receive(**kwargs):
        captured.append(kwargs["raw_body"])
        raise ValueError("private-example")

    monkeypatch.setattr(updater, "handle_github_webhook_event", receive)
    h = _request(data)
    h.do_POST()
    assert captured == [data]
    assert h.reply[0] == 500 and "private-example" not in str(h.reply)
    empty = _request(b"")
    empty.do_POST()
    assert empty.reply[0] == 400 and captured == [data]


@pytest.mark.parametrize("confirm", ["false", "true", 1, 0, [True], None, False, True])
def test_apply_requires_explicit_confirm(monkeypatch, confirm):
    h = _request(b"")
    called = []

    def apply(**kwargs):
        called.append(True)
        raise ValueError("private-example")

    monkeypatch.setattr(updater, "apply_github_update", apply)
    assert handle_trading_post(h, h.server, "/api/system/update/apply", {"confirm": confirm})
    assert called == ([True] if confirm is True else [])
    assert h.reply[0] == (500 if confirm is True else 400)
    assert "private-example" not in str(h.reply)


@pytest.fixture
def checkout(monkeypatch, tmp_path):
    source = "https://github.com/example/project.git"
    cfg = tmp_path / "settings.json"
    raw = dict(execution_mode="paper", live_auto_trade_enabled=False, prediction_live_enabled=False,
               github_update_repo="example/project", github_update_branch="stable/test")
    cfg.write_text(json.dumps(raw), encoding="utf-8")
    (tmp_path / ".git").mkdir()
    git = SimpleNamespace(head="a"*40, target="b"*40, branch="stable/test", dirty=False, raw=raw, path=cfg,
                          change=lambda: None, commands=[], url=source, fail="")

    def command(args, **kwargs):
        assert kwargs["cwd"] == tmp_path
        git.commands.append(list(args))
        op = args[0]
        if op == git.fail:
            return 1, "", "private-example"
        if op == "rev-parse":
            if args[-1] == "HEAD":
                return 0, git.branch if "--abbrev-ref" in args else git.head, ""
            assert args[-1].startswith("refs/prismquant/")
            return 0, git.target, ""
        if op == "remote":
            return 0, "https://invalid.example/local.git", ""
        if op == "status":
            return 0, "M changed" if git.dirty else "", ""
        if op == "ls-remote":
            assert "--get-url" in args
            return 0, git.url, ""
        if op == "fetch":
            git.change()
        if op in ("merge", "pull"):
            git.head = git.target
        return 0, "private-example", ""

    monkeypatch.setattr(updater, "get_secret", lambda *a, **kw: "")
    monkeypatch.setattr(updater, "_run_git", command)
    git.run = lambda: updater.apply_github_update(config_path=cfg, repo_root=tmp_path, state_path=tmp_path / "state.json")
    return git


def _refused(git, before_fetch=False):
    result = git.run()
    assert not result["ok"] and "private-example" not in str(result)
    assert not any(x[0] in {"merge", "pull"} for x in git.commands)
    if before_fetch:
        assert not any(x[0] == "fetch" for x in git.commands)


@pytest.mark.parametrize("key,bad", [
    ("execution_mode", "invalid"), ("execution_mode", None), ("live_auto_trade_enabled", True),
    ("live_auto_trade_enabled", 0), ("prediction_live_enabled", True), ("prediction_live_enabled", "false"),
    ("github_update_repo", "../private-example"), ("github_update_repo", "example/."),
    ("github_update_branch", "-bad"), ("github_update_branch", "foo..bar"), ("github_update_branch", ""),
    ("github_update_branch", "foo/bar.lock"), ("github_update_branch", "foo//bar"),
])
def test_raw_config_before_update(checkout, key, bad):
    config = dict(checkout.raw)
    if bad is None:
        config.pop(key)
    else:
        config[key] = bad
    checkout.path.write_text(json.dumps(config), encoding="utf-8")
    _refused(checkout, True)


@pytest.mark.parametrize("extra", ['"execution_mode":"paper"', '"z":NaN', '"z":1e999'])
def test_update_rejects_ambiguous_settings(checkout, extra):
    checkout.path.write_text(json.dumps(checkout.raw)[:-1] + "," + extra + "}", encoding="utf-8")
    _refused(checkout, True)


@pytest.mark.parametrize("what", ["execution_mode","repository","branch","prediction","configuration","head","switch","dirty","missing"])
def test_change_while_fetching_is_not_applied(checkout, what):
    def change():
        if what == "head":
            checkout.head = "c"*40
        elif what == "switch":
            checkout.branch = "another"
        elif what == "dirty":
            checkout.dirty = True
        elif what == "missing":
            checkout.path.unlink()
        else:
            change = {"execution_mode":dict(execution_mode="live"), "repository":dict(github_update_repo="new/project"),
                      "branch":dict(github_update_branch="new"), "prediction":dict(prediction_live_enabled=True),
                      "configuration":dict(updated_at="changed")}[what]
            checkout.path.write_text(json.dumps({**checkout.raw, **change}), encoding="utf-8")
    checkout.change = change
    _refused(checkout)
    assert sum(x[0]=="fetch" for x in checkout.commands)==1


@pytest.mark.parametrize("error", ["branch","head","status","target","fetch","merge-base","redirect"])
def test_updater_evidence_required(checkout, error):
    if error=="branch":
        checkout.branch="main"
    elif error=="head":
        checkout.head="missing"
    elif error=="target":
        checkout.target="private-example"
    elif error=="redirect":
        checkout.url="https://invalid.example/other"
    else:
        checkout.fail=error
    _refused(checkout, error in ("branch","status","head","redirect"))


@pytest.mark.parametrize("changed", [True,False])
def test_fetch_only_configured_branch_and_pin_commit(checkout, changed):
    if not changed:
        checkout.target = checkout.head
    result = checkout.run()
    assert result["ok"] and result["changed"] is changed
    assert "private-example" not in str(result)
    assert not any(x[0]=="pull" or "FETCH_HEAD" in " ".join(x) for x in checkout.commands)
    fetch, = [x for x in checkout.commands if x[0]=="fetch"]
    assert checkout.url in fetch and "--no-write-fetch-head" in fetch and "--no-tags" in fetch
    assert fetch[-1].startswith("refs/heads/stable/test:refs/prismquant/")
    ref = fetch[-1].split(":")[1]
    assert ["update-ref","-d",ref,checkout.target] in checkout.commands
    merges=[x for x in checkout.commands if x[0]=="merge"]
    assert len(merges)==int(changed)
    if changed:
        assert "--ff-only" in merges[0] and merges[0][-1]==checkout.target


@pytest.mark.parametrize("issue", [
    "valid", "live", "prediction", "no-config", "branch", "status", "remote",
    "wrong-repo", "wrong-branch", "invalid-mode", "dirty",
])
def test_update_preflight_matches_application(checkout, issue):
    kwargs = {}
    if issue == "live":
        checkout.raw["execution_mode"] = "live"
    elif issue == "invalid-mode":
        checkout.raw["execution_mode"] = "bad"
    elif issue == "prediction":
        checkout.raw["prediction_live_enabled"] = True
    elif issue == "no-config":
        checkout.raw.pop("github_update_repo")
    elif issue == "branch":
        checkout.branch = "other"
    elif issue == "status":
        checkout.fail = "status"
    elif issue == "remote":
        checkout.url = "https://invalid.example/other"
    elif issue == "wrong-repo":
        kwargs["repo_override"] = "other/source"
    elif issue == "wrong-branch":
        kwargs["branch_override"] = "other"
    elif issue == "dirty":
        checkout.dirty = True
    checkout.path.write_text(json.dumps(checkout.raw), encoding="utf-8")
    result = updater.get_update_status(
        config_path=checkout.path, state_path=checkout.path.parent / "state.json",
        repo_root=checkout.path.parent, **kwargs,
    )
    assert result["can_apply_update"] is (issue == "valid")
    assert bool(result["apply_block_reason"]) is (issue != "valid")
    assert not any(x[0] in {"fetch", "merge", "pull"} for x in checkout.commands)


@pytest.mark.parametrize("field", ["X-GitHub-Event", "X-Hub-Signature-256"])
def test_conflicting_webhook_identity_stops_before_dispatch(monkeypatch, field):
    h = _request(b"{}")
    h.headers[field] = "one"
    h.headers[field.lower()] = "another"
    monkeypatch.setattr(updater, "handle_github_webhook_event", lambda **kw: pytest.fail("身份有歧义"))
    h.do_POST()
    assert h.reply[0] == 400


@pytest.mark.parametrize("where", ["before", "target", "ref", "changed", "failed", "missing"])
def test_update_rechecks_commit_and_local_receipt(checkout, monkeypatch, where):
    if where == "before":
        checkout.head = "0" * 40
    elif where == "target":
        checkout.target = "0" * 40
    elif where == "ref":
        checkout.fail = "update-ref"
    elif where == "failed":
        checkout.fail = "merge"

    original = updater._run_git

    def command(args, **kwargs):
        got = original(args, **kwargs)
        if where == "changed" and args[0] == "merge-base":
            checkout.branch = "elsewhere"
        if where == "missing" and args[0] == "merge":
            checkout.head = "c" * 40
        return got

    monkeypatch.setattr(updater, "_run_git", command)
    result = checkout.run()
    assert not result["ok"] and "private-example" not in str(result)
    assert not (checkout.path.parent / "state.json").exists()
    assert any(x[0] == "merge" for x in checkout.commands) is (where in ("failed", "missing"))


@pytest.mark.parametrize("source,shown", [
    ("https://private-example@github.com/example/project.git", ""),
    ("https://github.com/example/project.git?note=private-example", ""),
    ("file:///private-example/project", ""),
    ("/private-example/project", ""),
    ("private-example/project", ""),
    ("git@github.com:example/project.git", "example/project"),
    ("https://github.com/example/project.git", "example/project"),
])
def test_update_status_hides_private_origin(checkout, monkeypatch, source, shown):
    original = updater._run_git

    def command(args, **kwargs):
        if args[0] == "remote":
            return 0, source, ""
        return original(args, **kwargs)

    monkeypatch.setattr(updater, "_run_git", command)
    result = updater.get_update_status(config_path=checkout.path, state_path=checkout.path.parent / "state.json",
                                       repo_root=checkout.path.parent)
    assert "private-example" not in json.dumps(result)
    assert result["local"]["inferred_repo"] == shown


@pytest.mark.parametrize("framing", [
    b"Content-Length: 2\r\nContent-Length: 2", b"Transfer-Encoding: chunked", b"Content-Length: 1048577", None,
])
def test_http_response_respects_refused_framing(monkeypatch, framing):
    # 直接运行标准库的请求循环，仅在内存读写。正常长连接应继续服务，体长不明时必须终止。
    header = b"POST /api/system/github-webhook HTTP/1.1\r\nHost: 127.0.0.1:8080\r\n"
    valid = header + b"Content-Length: 2\r\n\r\n{}"
    first = header + framing + b"\r\n\r\n" if framing else valid
    data = io.BytesIO(first + valid)
    reply = bytearray()
    received = []
    conn = SimpleNamespace(
        settimeout=lambda *_: None, setsockopt=lambda *_: None,
        makefile=lambda *_: data, sendall=reply.extend,
    )

    def receive(**kwargs):
        received.append(kwargs["raw_body"])
        return 200, {"ok": True}

    monkeypatch.setattr(updater, "handle_github_webhook_event", receive)
    _Handler(conn, ("127.0.0.1", 8081), _request(b"").server)
    if framing:
        assert not received and b"Connection: close" in reply
        assert reply.count(b"HTTP/1.1 ") == 1
    else:
        assert received == [b"{}", b"{}"] and reply.count(b"HTTP/1.1 200") == 2
