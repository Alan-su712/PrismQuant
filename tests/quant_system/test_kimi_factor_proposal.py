"""只用内存应答和临时目录。不能向服务商发请求。"""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier

import pytest

from scripts import kimi_factor_proposal as kimi


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    calls = []
    chat = {"model": kimi.MODEL, "choices": [{"finish_reason": "stop", "message": {
        "content": json.dumps({"rows": [[1, 0, 2, 1]] * 13}), "reasoning_content": "测试思考内容"}}],
        "usage": {"prompt_tokens": 456, "completion_tokens": 780, "total_tokens": 1236}}
    answers = {"models": {"data": [{"id": kimi.MODEL}]},
               "users/me/balance": {"data": {"available_balance": 14}},
               "tokenizers/estimate-token-count": {"data": {"total_tokens": 456}},
               "chat/completions": chat}

    def reply(path, secret, body=None):
        calls.append((path, body))
        return answers[path]

    monkeypatch.setattr(kimi, "ROOT", tmp_path / "research")
    monkeypatch.setattr(kimi, "today", lambda: date(2026, 12, 27))
    monkeypatch.setattr(kimi, "ask_key", lambda: "YOUR_API_KEY_HERE")
    monkeypatch.setattr(kimi, "request", reply)
    return calls, answers, chat


def test_free_status_and_one_shot(sandbox, monkeypatch, capsys):
    calls, _, _ = sandbox
    assert kimi.main([]) == 0 and not calls and not kimi.ROOT.exists()
    assert kimi.main(["--request"]) == 0
    assert [p for p, _ in calls] == ["models", "users/me/balance", "tokenizers/estimate-token-count", "chat/completions"]
    req = calls[-1][1]
    assert req["model"] == "kimi-k2.7-code" and req["max_completion_tokens"] == 2560
    assert calls[-2][1]["messages"] == req["messages"] and len(req["messages"]) == 1
    assert set(req) == {"model", "messages", "response_format", "max_completion_tokens", "stream"}
    assert req["response_format"] == {"type": "json_object"} and req["stream"] is False
    assert 2048 * 65 + 2560 * 270 == 824320 < 1000000
    result = kimi.cached()
    assert result["cost_units"] == 456*65 + 780*270 and len(result["rows"]) == 13
    monkeypatch.setattr(kimi, "ask_key", lambda: pytest.fail("已有结果不能重取密钥"))
    monkeypatch.setattr(kimi, "today", lambda: date(2027, 1, 3))
    assert kimi.main(["--request"]) == 0 and len(calls) == 4
    data = capsys.readouterr().out + "".join(p.read_text("utf8") for p in kimi.ROOT.iterdir())
    assert "YOUR_API_KEY_HERE" not in data and "测试思考内容" not in data


@pytest.mark.parametrize("field,value", [
    ("models", [{"id": "kimi-k2.7-code-highspeed"}]), ("models", []),
    ("users/me/balance", {"available_balance": .09}), ("users/me/balance", {"available_balance": True}),
    ("users/me/balance", {"available_balance": float("nan")}),
    ("tokenizers/estimate-token-count", {"total_tokens": 1537}), ("tokenizers/estimate-token-count", {"total_tokens": -1}),
    ("tokenizers/estimate-token-count", {"total_tokens": True}),
])
def test_preflight(sandbox, field, value):
    calls, answers, _ = sandbox
    answers[field]["data"] = value
    assert kimi.main(["--request"]) != 0
    assert "chat/completions" not in [p for p,_ in calls]
    assert not (kimi.ROOT / "reserved.json").exists()


@pytest.mark.parametrize("fault", ["length", "empty", "swap", "bad_code", "invalid", "missing", "over", "sum", "duplicate", "extra"])
def test_bad_paid_response_is_never_retried(sandbox, fault):
    calls, _, chat = sandbox
    msg = chat["choices"][0]
    if fault == "length":
        msg["finish_reason"] = "length"
    elif fault == "empty":
        chat["choices"] = []
    elif fault == "swap":
        chat["model"] += "-highspeed"
    elif fault == "bad_code":
        msg["message"]["content"] = json.dumps({"rows": [[6,0,0,0]]*13})
    elif fault == "invalid":
        msg["message"]["content"] = json.dumps({"rows": [[1,0,True,0]]*13})
    elif fault == "missing":
        del chat["usage"]
    elif fault == "over":
        chat["usage"].update(completion_tokens=2561,total_tokens=3017)
    elif fault == "sum":
        chat["usage"]["total_tokens"] = 0
    elif fault == "duplicate":
        msg["message"]["content"] = '{"rows":[],'+msg["message"]["content"][1:]
    elif fault == "extra":
        msg["message"]["content"] = json.dumps({"rows": [[0,0,0,0]]*13, "code": "拒绝"})
    for _ in range(2):
        assert kimi.main(["--request"]) != 0
    assert len(calls) == 4 and (kimi.ROOT / "reserved.json").exists()
    assert not (kimi.ROOT / "result.json").exists()


def test_timeout_is_redacted_and_locked(sandbox, monkeypatch, capsys):
    f = kimi.request

    def fail(path, secret, body=None):
        if path == "chat/completions":
            assert (kimi.ROOT / "reserved.json").exists()
            raise TimeoutError("测试思考内容")
        return f(path,secret,body)
    monkeypatch.setattr(kimi, "request", fail)
    assert kimi.main(["--request"]) != 0 and (kimi.ROOT / "reserved.json").exists()
    assert "测试思考内容" not in capsys.readouterr().out
    assert kimi.main(["--request"]) != 0 and len(sandbox[0]) == 3


def test_concurrent_never_spends_twice(sandbox, monkeypatch):
    barrier = Barrier(6)
    original = kimi.request

    def delayed(path, secret, body=None):
        if path == "tokenizers/estimate-token-count":
            barrier.wait(10)
        return original(path,secret,body)
    monkeypatch.setattr(kimi, "request", delayed)
    with ThreadPoolExecutor(max_workers=6) as pool:
        codes = list(pool.map(kimi.main, [["--request"]]*6))
    assert codes.count(0) == 1
    assert [k for k,_ in sandbox[0]].count("chat/completions") == 1


def test_expiry_and_damaged_cache(sandbox,monkeypatch):
    monkeypatch.setattr(kimi, "today", lambda: date(2027, 1, 1))
    assert kimi.main(["--request"]) != 0 and not sandbox[0]
    monkeypatch.setattr(kimi, "today", lambda: date(2026, 12, 31))
    assert kimi.main(["--request"]) == 0
    (kimi.ROOT / "result.json").write_text("{}",encoding="utf8")
    assert kimi.main(["--request"]) != 0 and len(sandbox[0])==4

@pytest.mark.parametrize("status", (200, 301, 307, 401, 403, 429, 500))
def test_transport_has_one_fixed_host_no_redirect_no_retry(monkeypatch, status):
    opened = []
    recorded = []

    class LocalConnection:
        def __init__(self, host, timeout):
            opened.append(host)

        def request(self, method, path, body, headers):
            recorded.append((method, path, body))
            assert set(headers) == {"Content-Type", "Authorization"}

        def getresponse(self):
            self.status = status
            return self

        def read(self, amount):
            assert status == 200
            return b'{"data": []}'

        def close(self):
            opened.append("closed")

    monkeypatch.setattr(kimi.http.client, "HTTPSConnection", LocalConnection)
    if status == 200:
        assert kimi.request("models", "YOUR_API_KEY_HERE") == {"data": []}
    else:
        with pytest.raises(kimi.Stop):
            kimi.request("models", "YOUR_API_KEY_HERE")
    assert opened == ["api.moonshot.cn", "closed"]
    assert recorded == [("GET", "/v1/models", None)]


def test_expiry_during_prompt(sandbox, monkeypatch):
    days = iter((date(2026, 12, 31), date(2027, 1, 1)))
    monkeypatch.setattr(kimi, "today", lambda: next(days))
    assert kimi.main(["--request"]) != 0
    assert len(sandbox[0]) == 3 and not kimi.ROOT.exists()


def test_no_text_or_cli_keys(sandbox, capsys):
    assert kimi.main(["--request", "YOUR_API_KEY_HERE"]) != 0 and not sandbox[0]
    assert "YOUR_API_KEY_HERE" not in capsys.readouterr().out


def test_invalid_maximum_blocked_before_network(sandbox, monkeypatch):
    monkeypatch.setattr(kimi, "MAX_OUT", 5000)
    assert kimi.main(["--request"]) != 0 and not sandbox[0]

def use_pro(sandbox):
    calls, answers, chat = sandbox
    answers["models"]["data"]=[{"id":"kimi-k3.1-pro"}]
    chat["model"]="kimi-k3.1-pro"
    return calls, answers, chat


def test_separate_pro_and_first_attempt(sandbox):
    calls, _, chat = use_pro(sandbox)
    kimi.ROOT.mkdir()
    old = kimi.ROOT / "reserved.json"
    kimi.save_once(old, dict(model=kimi.MODEL, day="2026-12-27", estimate=228, reserved_units=1_000_000))
    data = old.read_bytes()
    assert kimi.main([]) != 0 and not calls
    status = []
    chat["usage"].update(completion_tokens=4532, total_tokens=4988)
    result = kimi.manual("YOUR_API_KEY_HERE", status.append)
    assert result == kimi.cached(True)
    assert kimi.main(["--request"]) != 0
    assert len(calls) == 4 and calls[-1][1]["max_completion_tokens"] == 6144
    assert calls[-1][1]["model"] == calls[2][1]["model"] == "kimi-k3.1-pro"
    assert calls[-1][1]["reasoning_effort"] == "low" and "thinking" not in calls[-1][1]
    assert 2048 * 130 + 6144 * 680 == 4444160 < 5000000
    assert status and data == old.read_bytes()
    assert result["cost_units"] == 456*130+4532*680
    assert (kimi.pro_dir() / "reserved.json").exists()
    assert "YOUR_API_KEY_HERE" not in "".join(p.read_text("utf8") for p in kimi.pro_dir().iterdir())
    assert not kimi.can_submit()
    assert kimi.manual("YOUR_API_KEY_HERE", status.append) == result and len(calls)==4


def test_pro_failed_request_explains_why(sandbox):
    calls, _, reply = use_pro(sandbox)
    reply["choices"][0]["finish_reason"] = "length"
    for _ in range(2):
        with pytest.raises(kimi.Stop):
            kimi.manual("YOUR_API_KEY_HERE", lambda _: None)
    assert len(calls)==4
    record = json.loads((kimi.pro_dir()/"outcome.json").read_text("utf8"))
    assert record["status"] == "length"
    assert record["prompt_tokens"] == 456 and record["completion_tokens"] == 780
    assert set(record)=={"status","prompt_tokens","completion_tokens","cost_units"}
    assert not kimi.can_submit()


def test_pro_only_own_model(sandbox):
    calls, _, _ = sandbox
    with pytest.raises(kimi.Stop):
        kimi.manual("YOUR_API_KEY_HERE", lambda _:None)
    assert len(calls) == 1 and kimi.can_submit()


@pytest.mark.parametrize("amount",[0.49,0,True,float("inf")])
def test_pro_inadequate_balance(sandbox,amount):
    calls, answers, _ = use_pro(sandbox)
    answers["users/me/balance"]["data"]["available_balance"]=amount
    with pytest.raises(kimi.Stop):
        kimi.manual("YOUR_API_KEY_HERE", lambda _:None)
    assert len(calls)==2 and kimi.can_submit()


def test_parallel_ui_reserves_once(sandbox,monkeypatch):
    use_pro(sandbox)
    barrier = Barrier(4)
    original = kimi.request

    def synchronized(path, secret, body=None):
        if path == "tokenizers/estimate-token-count":
            barrier.wait(8)
        return original(path,secret,body)

    def attempt(_):
        try:
            kimi.manual("YOUR_API_KEY_HERE", lambda _: None)
        except (kimi.Stop,FileExistsError):
            return False
        return True
    monkeypatch.setattr(kimi,"request",synchronized)
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(attempt, range(4)))==1
    assert [path for path,_ in sandbox[0]].count("chat/completions")==1


def test_no_leak_on_bad_wire(sandbox,monkeypatch):
    def malformed(*_):
        raise OSError("内部报错不显示")
    monkeypatch.setattr(kimi, "request", malformed)
    with pytest.raises(kimi.Stop, match="连接") as err:
        kimi.manual("YOUR_API_KEY_HERE", lambda _: None)
    assert "内部报错" not in str(err.value)
    assert kimi.can_submit()
