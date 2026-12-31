"""多模型 LLM 网关、5 大券商/加密现货通道、HMAC 签名向量与 RSS XXE 安全测试。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import time
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from quant_system.broker.base import BrokerError
from quant_system.config import Settings
from quant_system.llm.deepseek_client import (
    MODEL_NAME,
    DeepSeekClient,
    DeepSeekError,
    _estimate_reserve,
)
from quant_system.llm.news import fetch_headlines_batch, fetch_recent_headlines, news_query
from quant_system.llm.provider_gateway import (
    UnifiedLLMClient,
    strip_json_fences,
    test_llm_connection,
)
from quant_system.llm.risk_filter import LLMRiskFilter
from quant_system.runtime_config import (
    DEFAULT_CRYPTO_UNIVERSE,
    LLM_PROVIDER_PRESETS,
    VENUE_PRESETS,
    UserRuntimeConfig,
    load_runtime_config,
    save_runtime_config,
)
from quant_system.secrets_store import set_secret
from quant_system.venues import (
    BinanceSpotClient,
    BybitSpotClient,
    IBKRClient,
    MarketVenue,
    OKXSpotClient,
    SchwabVenue,
    binance_hmac_sha256,
    bybit_v5_hmac_sha256,
    create_venue_client,
    format_okx_timestamp,
    from_venue_symbol,
    okx_sign_base64,
    test_venue_connection,
    to_venue_symbol,
)


def _http_error(code: int, url: str = "https://example.com/v1/chat/completions", body: bytes = b'{"error":"bad"}'):
    return urllib.error.HTTPError(url, code, f"HTTP {code}", hdrs=None, fp=io.BytesIO(body))


def test_runtime_config_defaults_sanitization_and_persistence(tmp_path: Path) -> None:
    assert len(DEFAULT_CRYPTO_UNIVERSE) == 10
    assert DEFAULT_CRYPTO_UNIVERSE[:4] == ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT")
    assert set(LLM_PROVIDER_PRESETS) == {
        "deepseek",
        "openai",
        "openrouter",
        "gemini",
        "qwen",
        "siliconflow",
        "ollama",
        "custom",
    }
    assert set(VENUE_PRESETS) == {
        "schwab",
        "ibkr",
        "binance",
        "bybit",
        "okx",
        "bitget",
        "gateio",
        "kucoin",
        "hyperliquid",
        "alpaca",
        "tradier",
        "moomoo",
    }
    for _v in ("bitget", "gateio", "kucoin", "hyperliquid"):
        assert VENUE_PRESETS[_v]["supports_public_quotes_without_key"] is True
    for _v in ("alpaca", "tradier"):
        assert VENUE_PRESETS[_v]["supports_public_quotes_without_key"] is False
    assert VENUE_PRESETS["binance"]["supports_public_quotes_without_key"] is True
    assert VENUE_PRESETS["bybit"]["supports_public_quotes_without_key"] is True
    assert VENUE_PRESETS["okx"]["supports_public_quotes_without_key"] is True
    assert VENUE_PRESETS["schwab"]["supports_public_quotes_without_key"] is False
    assert VENUE_PRESETS["ibkr"]["supports_public_quotes_without_key"] is False

    cfg_path = tmp_path / "user_config.json"
    default_cfg = load_runtime_config(cfg_path)
    assert default_cfg.llm_provider == "deepseek"
    assert default_cfg.llm_model == "deepseek-flash"
    assert default_cfg.market_track == "us_equity"
    assert default_cfg.venue == "schwab"

    custom = UserRuntimeConfig(
        llm_provider="openrouter",
        llm_cost_cap_usd=25.5,
        venue="okx",
        paper_capital_usd=50_000.0,
        crypto_universe=("btc-usdt", "eth/usdt", "SOLUSDT"),
    )
    assert custom.market_track == "crypto_spot"
    assert custom.llm_model == "anthropic/claude-haiku-5.5"
    assert custom.crypto_universe == ("BTCUSDT", "ETHUSDT", "SOLUSDT")

    saved = save_runtime_config(custom, cfg_path)
    assert saved == cfg_path
    reloaded = load_runtime_config(cfg_path)
    assert reloaded.llm_provider == "openrouter"
    assert reloaded.llm_model == "anthropic/claude-haiku-5.5"
    assert reloaded.venue == "okx"
    assert reloaded.market_track == "crypto_spot"
    assert reloaded.paper_capital_usd == 50_000.0
    assert reloaded.updated_at != ""

    # 损坏的 JSON 自动安全回退默认值，不抛未捕获异常
    cfg_path.write_text("{broken json", encoding="utf-8")
    fallback = load_runtime_config(cfg_path)
    assert fallback.llm_provider == "deepseek"
    assert fallback.venue == "schwab"


def test_deepseek_c1_model_fix_reserve_heuristic_http400_and_stale_reconcile(tmp_path: Path) -> None:
    assert MODEL_NAME == "deepseek-flash"

    # 1000 字节 prompt 预估约 500 input tokens（而非旧版 4000 tokens）
    prompt_1k = "A" * 1000
    reserve = _estimate_reserve(prompt_1k, 500, input_usd_per_m=0.27, output_usd_per_m=1.10)
    expected = 2.0 * (500 * 0.27 + 500 * 1.10) / 1_000_000.0
    assert abs(reserve - expected) < 1e-9

    usage_path = tmp_path / "usage.json"
    lock_path = tmp_path / "usage.lock"
    now_t = datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc)

    # 模拟进程崩溃遗留了 10 分钟前的 reserved 台账项，读取时自动回收
    stale_at = (now_t - timedelta(minutes=10)).isoformat()
    fresh_at = (now_t - timedelta(minutes=1)).isoformat()
    usage_path.write_text(
        json.dumps(
            {
                "cap_usd": 10.0,
                "spent_usd": 1.25,
                "reserved_usd": 0.85,
                "requests": [
                    {"id": "stale-1", "at": stale_at, "status": "reserved", "reserved_usd": 0.75, "actual_usd": 0.0},
                    {"id": "fresh-1", "at": fresh_at, "status": "reserved", "reserved_usd": 0.10, "actual_usd": 0.0},
                ],
            }
        ),
        encoding="utf-8",
    )

    client = DeepSeekClient(
        usage_path=usage_path,
        lock_path=lock_path,
        key_provider=lambda: "sk-deepseek-test",
        http_post=lambda *_a: (_ for _ in ()).throw(_http_error(400)),
        clock=lambda: now_t,
    )
    summary = client.usage_summary()
    assert summary["reserved_usd"] == pytest.approx(0.10, abs=1e-6)
    assert summary["spent_usd"] == pytest.approx(1.25, abs=1e-6)

    # HTTP 400 请求失败：绝不产生幻影扣费（spent_usd 保持 1.25 不变）
    with pytest.raises(DeepSeekError, match="HTTP 400"):
        client.complete_json("system", "prompt")

    after = client.usage_summary()
    assert after["spent_usd"] == pytest.approx(1.25, abs=1e-6)
    assert after["reserved_usd"] == pytest.approx(0.10, abs=1e-6)


@pytest.mark.parametrize(
    ("provider", "expected_model"),
    [
        ("deepseek", "deepseek-flash"),
        ("openai", "gpt-6-luna"),
        ("openrouter", "anthropic/claude-haiku-5.5"),
        ("gemini", "gemini-3.8-flash"),
        ("qwen", "qwen3.8-flash"),
        ("siliconflow", "deepseek-ai/DeepSeek-V4.1-Flash"),
        ("ollama", "qwen3.5:9b"),
    ],
)
def test_unified_llm_client_across_all_providers_and_risk_filter(
    tmp_path: Path,
    provider: str,
    expected_model: str,
) -> None:
    secrets_file = tmp_path / "secrets.bin"
    preset = LLM_PROVIDER_PRESETS[provider]
    if preset["requires_key"]:
        set_secret(preset["secret_name"], f"sk-{provider}-secret", path=secrets_file)

    captured: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    def _mock_post(url: str, headers: dict[str, str], body: bytes, _timeout: float) -> dict[str, Any]:
        req_json = json.loads(body.decode("utf-8"))
        captured.append((url, headers, req_json))
        # OpenRouter/Gemini/Ollama 常返回 ```json ... ``` 或 <think> 包裹
        fenced = (
            "<think>Evaluating news...</think>\n```json\n"
            + json.dumps({"assessments": {"BTCUSDT": {"light": "green", "reason": "正常"}}})
            + "\n```"
        )
        return {
            "choices": [{"message": {"content": fenced}}],
            "usage": {"prompt_tokens": 400, "completion_tokens": 80},
        }

    cfg = UserRuntimeConfig(llm_provider=provider, llm_cost_cap_usd=10.0)
    llm = UnifiedLLMClient(
        cfg,
        usage_path=tmp_path / f"usage_{provider}.json",
        lock_path=tmp_path / f"usage_{provider}.lock",
        secrets_path=secrets_file,
        http_post=_mock_post,
    )
    rf = LLMRiskFilter(
        llm,
        headline_fetcher=lambda _s: ([{"title": "Bitcoin steady above support", "published_at": ""}], None),
        settings=Settings(universe=("BTCUSDT",)),
    )
    now_t = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)
    res = rf.refresh(("BTCUSDT",), now_t)
    assert res["BTCUSDT"].light == "green"
    assert len(captured) == 1
    sent_url, sent_headers, sent_payload = captured[0]
    assert sent_url == preset["base_url"]
    assert sent_payload["model"] == expected_model
    if provider == "ollama":
        assert "Authorization" not in sent_headers
        assert llm.usage_summary()["spent_usd"] == 0.0
    else:
        assert sent_headers["Authorization"] == f"Bearer sk-{provider}-secret"
        assert llm.usage_summary()["spent_usd"] > 0.0


def test_unified_llm_json_mode_fallback_and_test_connection(tmp_path: Path) -> None:
    assert strip_json_fences('```json\n{"a": 1}\n```') == '{"a": 1}'

    attempts = {"count": 0}

    def _reject_json_format_once(_url: str, _headers: dict[str, str], body: bytes, _timeout: float) -> dict:
        attempts["count"] += 1
        payload = json.loads(body.decode("utf-8"))
        if "response_format" in payload:
            raise _http_error(400, body=b'{"error":"response_format not supported"}')
        return {
            "choices": [{"message": {"content": "```json\n{\"ok\": true, \"mode\": \"fallback\"}\n```"}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
        }

    cfg = UserRuntimeConfig(llm_provider="openrouter")
    client = UnifiedLLMClient(
        cfg,
        usage_path=tmp_path / "u.json",
        lock_path=tmp_path / "u.lock",
        key_provider=lambda: "sk-or-test",
        http_post=_reject_json_format_once,
    )
    out = client.complete_json("sys", "user")
    assert out == {"ok": True, "mode": "fallback"}
    assert attempts["count"] == 2

    # test_llm_connection：有密钥时成功（且同样支持 response_format 400 自动降级），无密钥时安全提示
    conn_ok = test_llm_connection(cfg, api_key_override="sk-or-test", http_post=_reject_json_format_once)
    assert conn_ok["ok"] is True
    assert conn_ok["provider"] == "openrouter"

    conn_missing = test_llm_connection(
        UserRuntimeConfig(llm_provider="openai"),
        secrets_path=tmp_path / "empty_secrets.bin",
    )
    assert conn_missing["ok"] is False
    assert "API Key" in conn_missing["message"]


def test_ollama_oom_http500_fallback_to_native_chat_and_hard_error(tmp_path: Path) -> None:
    calls: list[tuple[str, dict]] = []

    def _oom_then_cpu_ok(url: str, _headers: dict[str, str], body: bytes, _timeout: float) -> dict:
        payload = json.loads(body.decode("utf-8"))
        calls.append((url, payload))
        if url.endswith("/v1/chat/completions"):
            raise _http_error(500, url=url, body=b'{"error":"cudaMalloc failed: out of memory"}')
        if payload.get("options", {}).get("num_gpu") == 12:
            raise _http_error(500, url=url, body=b'{"error":"failed to allocate buffer"}')
        return {
            "message": {"role": "assistant", "content": '{"ok": true, "fallback": "cpu"}'},
            "prompt_eval_count": 42,
            "eval_count": 11,
        }

    cfg = UserRuntimeConfig(llm_provider="ollama", llm_model="qwen3:8b")
    client = UnifiedLLMClient(
        cfg,
        usage_path=tmp_path / "ollama_u.json",
        lock_path=tmp_path / "ollama_u.lock",
        key_provider=lambda: "ollama-local",
        http_post=_oom_then_cpu_ok,
    )
    out = client.complete_json("sys", "user")
    assert out == {"ok": True, "fallback": "cpu"}
    assert len(calls) == 3
    assert calls[0][0].endswith("/v1/chat/completions")
    assert calls[1][0].endswith("/api/chat")
    assert calls[1][1]["options"]["num_gpu"] == 12
    assert calls[2][0].endswith("/api/chat")
    assert calls[2][1]["options"]["num_gpu"] == 0

    def _always_oom(url: str, _headers: dict[str, str], _body: bytes, _timeout: float) -> dict:
        raise _http_error(500, url=url, body=b'{"error":"unable to allocate CUDA0 buffer"}')

    failing_client = UnifiedLLMClient(
        cfg,
        usage_path=tmp_path / "ollama_fail_u.json",
        lock_path=tmp_path / "ollama_fail_u.lock",
        key_provider=lambda: "ollama-local",
        http_post=_always_oom,
    )
    with pytest.raises(DeepSeekError, match="OOM"):
        failing_client.complete_json("sys", "user")


def test_news_xxe_guard_crypto_queries_and_parallel_batch() -> None:
    assert "Bitcoin BTC crypto" in news_query("BTCUSDT")
    assert "Ethereum ETH crypto" in news_query("ETHUSDT")
    assert "Solana SOL crypto" in news_query("SOL-USDT")
    assert "S&P 500" in news_query("SPY")
    assert news_query("AAPL") == "AAPL stock when:1d"

    now_t = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)
    xxe_xml = b"""<?xml version="1.0"?>
    <!DOCTYPE lolz [
      <!ENTITY lol "lol">
      <!ENTITY lol2 "&lol;&lol;&lol;&lol;">
    ]>
    <rss><channel><item><title>&lol2;</title></item></channel></rss>"""
    items, err = fetch_recent_headlines("BTCUSDT", now=now_t, fetcher=lambda _u, _t: xxe_xml)
    assert items == []
    assert err is not None and "XXE" in err

    oversized = b"<rss>" + (b"A" * 520_000) + b"</rss>"
    items_big, err_big = fetch_recent_headlines("BTCUSDT", now=now_t, fetcher=lambda _u, _t: oversized)
    assert items_big == []
    assert err_big is not None and "512KB" in err_big

    valid_rss = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss><channel>
      <item><title>Bitcoin ETF inflows surge</title><pubDate>Wed, 25 Nov 2026 10:00:00 GMT</pubDate></item>
    </channel></rss>"""

    def _slow_fetch(_url: str, _timeout: float) -> bytes:
        time.sleep(0.03)
        return valid_rss

    t0 = time.perf_counter()
    batch_syms = [f"COIN{i:02d}USDT" for i in range(12)]
    batch_out = fetch_headlines_batch(batch_syms, now=now_t, fetcher=_slow_fetch, max_workers=6)
    elapsed = time.perf_counter() - t0
    assert len(batch_out) == 12
    assert all(len(v[0]) == 1 and v[1] is None for v in batch_out.values())
    assert elapsed < 0.30


def test_exact_hmac_and_base64_signature_vectors() -> None:
    # Binance 官方文档标准 HMAC-SHA256 测试向量
    binance_secret = "NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j"
    binance_query = (
        "symbol=LTCBTC&side=BUY&type=LIMIT&timeInForce=GTC"
        "&quantity=1&price=0.1&recvWindow=5000&timestamp=1499827319559"
    )
    assert (
        binance_hmac_sha256(binance_query, binance_secret)
        == "c8db56825ae71d6d79447849e617115f4a920fa2acdcab2b053c4b2838bd6b71"
    )

    # Bybit V5 精确签名向量: HMAC_SHA256(secret, ts + key + recv_window + payload)
    ts, key, rw, body, secret = "1700000000000", "bybit_key_1", "5000", '{"category":"spot"}', "bybit_sec_1"
    expected_bybit = hmac.new(
        secret.encode("utf-8"),
        f"{ts}{key}{rw}{body}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    assert bybit_v5_hmac_sha256(ts, key, rw, body, secret) == expected_bybit

    # OKX V5 精确签名向量: Base64(HMAC_SHA256(secret, ts + method + path + body))
    okx_ts = format_okx_timestamp(datetime(2026, 11, 25, 9, 30, 0, 123000, tzinfo=timezone.utc))
    assert okx_ts == "2026-11-25T09:30:00.123Z"
    okx_path = "/api/v5/trade/order"
    okx_body = '{"instId":"BTC-USDT","tdMode":"cash"}'
    okx_secret = "okx_secret_xyz"
    expected_okx = base64.b64encode(
        hmac.new(
            okx_secret.encode("utf-8"),
            f"{okx_ts}POST{okx_path}{okx_body}".encode("utf-8"),
            hashlib.sha256,
        ).digest()
    ).decode("ascii")
    assert okx_sign_base64(okx_ts, "POST", okx_path, okx_body, okx_secret) == expected_okx

    # 符号双向归一化校验
    assert to_venue_symbol("BTCUSDT", "okx") == "BTC-USDT"
    assert from_venue_symbol("BTC-USDT", "okx") == "BTCUSDT"
    assert to_venue_symbol("BTC-USDT", "binance") == "BTCUSDT"
    assert to_venue_symbol("SPY", "ibkr") == "SPY"


def test_ibkr_client_portal_full_workflow_and_reply_confirmation() -> None:
    calls: list[tuple[str, str, Any]] = []
    now_t = datetime(2026, 11, 25, 15, 30, tzinfo=timezone.utc)
    bar_ms = int((now_t - timedelta(days=2)).timestamp() * 1000)

    def _ibkr_transport(method: str, url: str, _headers: dict[str, str], body: bytes | None, _timeout: float) -> Any:
        parsed_body = json.loads(body.decode("utf-8")) if body else None
        calls.append((method, url, parsed_body))
        if "/iserver/auth/status" in url:
            return {"authenticated": True, "connected": True}
        if "/trsrv/stocks" in url:
            return {
                "SPY": [{"contracts": [{"conid": 756733, "exchange": "ARCA", "isUS": True}]}],
                "AAPL": [{"contracts": [{"conid": 265598, "exchange": "NASDAQ", "isUS": True}]}],
            }
        if "/iserver/marketdata/snapshot" in url:
            return [
                {"conid": 756733, "31": "C598.25", "84": "598.20", "86": "598.30", "_updated": bar_ms, "6509": "R"},
                {"conid": 265598, "31": "235.10", "84": "235.05", "86": "235.15", "_updated": bar_ms, "6509": "R"},
            ]
        if "/iserver/marketdata/history" in url:
            return {"data": [{"t": bar_ms, "o": 595.0, "h": 600.0, "l": 594.0, "c": 598.25, "v": 120000}]}
        if url.endswith("/portfolio/accounts"):
            return [{"accountId": "U998877"}]
        if "/portfolio/U998877/summary" in url:
            return {"availablefunds": {"amount": 15250.50}}
        if "/portfolio/U998877/positions/0" in url:
            return [{"ticker": "SPY", "conid": 756733, "position": 10.0, "avgPrice": 580.0, "mktValue": 5982.5}]
        if "/iserver/live_orders" in url:
            return {
                "orders": [
                    {
                        "orderId": "ib-1001",
                        "ticker": "AAPL",
                        "side": "BUY",
                        "totalSize": 5,
                        "filledQuantity": 1,
                        "price": 230.0,
                        "status": "Submitted",
                    }
                ]
            }
        if method == "POST" and "/iserver/account/U998877/orders" in url:
            return [{"id": "warn-uuid-1", "message": ["Price cap warning: confirm?"]}]
        if method == "POST" and "/iserver/reply/warn-uuid-1" in url:
            assert parsed_body == {"confirmed": True}
            return [{"order_id": "ib-2002", "order_status": "Submitted"}]
        if method == "DELETE" and "/iserver/account/U998877/order/ib-2002" in url:
            return {"msg": "cancelled"}
        if "/iserver/account/order/status/ib-2002" in url:
            return {"order_id": "ib-2002", "ticker": "AAPL", "order_status": "Filled", "cum_fill": 2.0}
        raise AssertionError(f"Unexpected IBKR request: {method} {url}")

    ibkr = IBKRClient(transport=_ibkr_transport, clock=lambda: now_t)
    assert isinstance(ibkr, MarketVenue)
    assert ibkr.test_connection()["ok"] is True

    quotes = ibkr.quotes(["SPY", "AAPL"])
    assert quotes["SPY"].last == pytest.approx(598.25)
    assert quotes["SPY"].bid == pytest.approx(598.20)
    assert quotes["AAPL"].ask == pytest.approx(235.15)

    d_bars = ibkr.daily_bars("SPY", now_t - timedelta(days=30), now_t)
    m_bars = ibkr.minute_bars("SPY", now_t - timedelta(days=3), now_t)
    assert len(d_bars) == 1 and d_bars[0].close == pytest.approx(598.25)
    assert len(m_bars) == 1

    acct, cash, positions = ibkr.account_snapshot()
    assert acct == "U998877"
    assert cash == pytest.approx(15250.50)
    assert positions["SPY"].quantity == pytest.approx(10.0)

    open_ords = ibkr.open_orders()
    assert len(open_ords) == 1 and open_ords[0].order_id == "ib-1001"

    oid = ibkr.place_limit("AAPL", "BUY", 2, 234.50)
    assert oid == "ib-2002"
    status, filled = ibkr.get_order_status(oid)
    assert status == "FILLED" and filled == pytest.approx(2.0)
    ibkr.cancel(oid)


def test_binance_spot_client_keyless_data_signed_trading_and_no_futures() -> None:
    now_t = datetime(2026, 11, 25, 16, 0, tzinfo=timezone.utc)
    now_ms = int(now_t.timestamp() * 1000)
    kline_ms = now_ms - 86_400_000
    api_key = "bin_key_abc"
    api_secret = "bin_secret_xyz"
    seen_signed: list[tuple[str, str, dict[str, str]]] = []

    def _binance_transport(method: str, url: str, headers: dict[str, str], _body: bytes | None, _timeout: float) -> Any:
        parsed = urllib.parse.urlparse(url)
        if parsed.path == "/api/v3/ticker/bookTicker":
            return [
                {"symbol": "BTCUSDT", "bidPrice": "94990.0", "askPrice": "95010.0"},
                {"symbol": "ETHUSDT", "bidPrice": "3499.0", "askPrice": "3501.0"},
            ]
        if parsed.path == "/api/v3/klines":
            return [[kline_ms, "94000", "95500", "93800", "95000", "1234.5", kline_ms + 59999]]

        # 校验所有私有接口必带 X-MBX-APIKEY 与合法 HMAC-SHA256 签名
        seen_signed.append((method, url, headers))
        assert headers.get("X-MBX-APIKEY") == api_key
        q_raw = parsed.query
        base_q, sig_part = q_raw.rsplit("&signature=", 1)
        assert sig_part == binance_hmac_sha256(base_q, api_secret)

        if parsed.path == "/api/v3/account":
            return {
                "balances": [
                    {"asset": "USDT", "free": "8500.25", "locked": "100.0"},
                    {"asset": "BTC", "free": "0.12", "locked": "0.03"},
                ]
            }
        if parsed.path == "/api/v3/openOrders":
            return [
                {
                    "orderId": 778899,
                    "symbol": "BTCUSDT",
                    "side": "BUY",
                    "origQty": "0.05",
                    "executedQty": "0.01",
                    "price": "93000",
                    "status": "PARTIALLY_FILLED",
                    "time": now_ms,
                }
            ]
        if parsed.path == "/api/v3/order" and method == "POST":
            qs = urllib.parse.parse_qs(base_q)
            assert qs["type"] == ["LIMIT"]
            assert qs["timeInForce"] == ["GTC"]
            return {"orderId": 990011, "status": "NEW"}
        if parsed.path == "/api/v3/order" and method == "GET":
            return {"orderId": 990011, "symbol": "BTCUSDT", "status": "FILLED", "executedQty": "0.02"}
        if parsed.path == "/api/v3/order" and method == "DELETE":
            return {"orderId": 990011, "status": "CANCELED"}
        raise AssertionError(f"Unexpected Binance call: {method} {url}")

    # 1. 免密钥公开行情 + 模拟盘连通性
    keyless = BinanceSpotClient(transport=_binance_transport, clock=lambda: now_t)
    assert keyless.test_connection()["ok"] is True
    q = keyless.quotes(["BTCUSDT", "ETHUSDT"])
    assert q["BTCUSDT"].mid == pytest.approx(95000.0)
    assert len(keyless.daily_bars("BTCUSDT")) == 1
    assert len(keyless.minute_bars("BTCUSDT")) == 1

    # 2. 严禁合约域名初始化
    with pytest.raises(BrokerError, match="严禁访问合约"):
        BinanceSpotClient(base_url="https://fapi.binance.com")

    # 3. 完整签名现货交易流
    authed = BinanceSpotClient(
        api_key=api_key,
        api_secret=api_secret,
        transport=_binance_transport,
        clock=lambda: now_t,
    )
    assert isinstance(authed, MarketVenue)
    authed.quotes(["BTCUSDT"])
    acct, cash, pos = authed.account_snapshot()
    assert acct == "binance-spot"
    assert cash == pytest.approx(8500.25)
    assert pos["BTCUSDT"].quantity == pytest.approx(0.15)
    assert len(authed.open_orders()) == 1

    oid = authed.place_limit("binance-spot", "BTCUSDT", "BUY", 0.02, 94500.0)
    assert oid == "990011"
    st, filled = authed.get_order_status("binance-spot", oid)
    assert st == "FILLED" and filled == pytest.approx(0.02)
    authed.cancel("binance-spot", oid)
    assert len(seen_signed) >= 4


def test_bybit_spot_v5_is_leverage_zero_locked_and_signed() -> None:
    now_t = datetime(2026, 11, 25, 16, 30, tzinfo=timezone.utc)
    ts_str = str(int(now_t.timestamp() * 1000))
    api_key = "bybit_k"
    api_secret = "bybit_s"

    def _bybit_transport(method: str, url: str, headers: dict[str, str], body: bytes | None, _timeout: float) -> Any:
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        if parsed.path == "/v5/market/tickers":
            assert qs["category"] == ["spot"]
            return {
                "retCode": 0,
                "retMsg": "OK",
                "time": int(ts_str),
                "result": {
                    "list": [{"symbol": "BTCUSDT", "bid1Price": "94980", "ask1Price": "95020", "lastPrice": "95000"}]
                },
            }
        if parsed.path == "/v5/market/kline":
            assert qs["category"] == ["spot"]
            return {
                "retCode": 0,
                "retMsg": "OK",
                "result": {
                    "list": [
                        [ts_str, "94800", "95200", "94700", "95000", "500.0"],
                        [str(int(ts_str) - 60_000), "94500", "94900", "94400", "94800", "420.0"],
                    ]
                },
            }

        # 私有接口 V5 签名校验
        payload_str = parsed.query if method == "GET" else (body.decode("utf-8") if body else "")
        expected_sig = bybit_v5_hmac_sha256(
            headers["X-BAPI-TIMESTAMP"],
            api_key,
            headers["X-BAPI-RECV-WINDOW"],
            payload_str,
            api_secret,
        )
        assert headers["X-BAPI-SIGN"] == expected_sig

        if parsed.path == "/v5/account/wallet-balance":
            return {
                "retCode": 0,
                "retMsg": "OK",
                "result": {
                    "list": [
                        {
                            "coin": [
                                {"coin": "USDT", "walletBalance": "5000", "locked": "200", "borrowAmount": "0"},
                                {"coin": "ETH", "walletBalance": "1.5", "avgPrice": "3200", "usdValue": "5250", "borrowAmount": "0"},
                            ]
                        }
                    ]
                },
            }
        if parsed.path == "/v5/order/realtime":
            if "orderId" in qs:
                return {"retCode": 0, "retMsg": "OK", "result": {"list": [
                    {"orderId": "byb-ord-99", "symbol": "ETHUSDT", "orderStatus": "Filled", "cumExecQty": "0.5"}
                ]}}
            return {
                "retCode": 0,
                "retMsg": "OK",
                "result": {
                    "category": "spot",
                    "nextPageCursor": "",
                    "list": [
                        {
                            "orderId": "byb-1",
                            "symbol": "ETHUSDT",
                            "side": "Buy",
                            "qty": "0.5",
                            "cumExecQty": "0.0",
                            "price": "3400",
                            "orderStatus": "New",
                            "createdTime": ts_str,
                        }
                    ]
                },
            }
        if parsed.path == "/v5/order/create" and method == "POST":
            order_json = json.loads(payload_str)
            assert order_json["category"] == "spot"
            assert order_json["isLeverage"] == 0
            assert order_json["orderType"] == "Limit"
            return {"retCode": 0, "retMsg": "OK", "result": {"orderId": "byb-ord-99"}}
        if parsed.path == "/v5/order/cancel" and method == "POST":
            cancel_json = json.loads(payload_str)
            assert cancel_json["category"] == "spot"
            return {"retCode": 0, "retMsg": "OK", "result": {"orderId": cancel_json["orderId"]}}
        raise AssertionError(f"Unexpected Bybit call: {method} {url}")

    bybit = BybitSpotClient(
        api_key=api_key,
        api_secret=api_secret,
        transport=_bybit_transport,
        clock=lambda: now_t,
    )
    assert isinstance(bybit, MarketVenue)
    assert bybit.test_connection()["ok"] is True
    bars = bybit.daily_bars("BTCUSDT")
    assert len(bars) == 2 and bars[0].timestamp < bars[1].timestamp  # 逆序返回必须被排成严格升序

    _acct, cash, pos = bybit.account_snapshot()
    assert cash == pytest.approx(4800.0)
    assert pos["ETHUSDT"].quantity == pytest.approx(1.5)
    assert len(bybit.open_orders()) == 1

    oid = bybit.place_limit("ETHUSDT", "BUY", 0.5, 3450.0)
    assert oid == "byb-ord-99"
    st, filled = bybit.get_order_status(oid)
    assert st == "FILLED" and filled == pytest.approx(0.5)
    bybit.cancel(oid)

    # 任何非现货或开启杠杆请求立即硬拦截
    with pytest.raises(BrokerError, match="严禁"):
        bybit._signed_request("POST", "/v5/order/create", json_body={"category": "linear", "isLeverage": 1})


def test_okx_spot_cash_only_symbol_mapping_and_factory(tmp_path: Path) -> None:
    now_t = datetime(2026, 11, 25, 17, 0, 0, 500_000, tzinfo=timezone.utc)
    now_ms = str(int(now_t.timestamp() * 1000))
    api_key, api_secret, passphrase = "okx_k", "okx_s", "okx_p"

    def _okx_transport(method: str, url: str, headers: dict[str, str], body: bytes | None, _timeout: float) -> Any:
        parsed = urllib.parse.urlparse(url)
        req_path = f"{parsed.path}?{parsed.query}" if parsed.query else parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if parsed.path == "/api/v5/market/tickers":
            assert qs["instType"] == ["SPOT"]
            return {
                "code": "0",
                "data": [{"instId": "BTC-USDT", "bidPx": "94995", "askPx": "95005", "last": "95000", "ts": now_ms}],
            }
        if parsed.path == "/api/v5/market/candles":
            assert qs["instId"] == ["BTC-USDT"]
            return {"code": "0", "data": [[str(int(now_ms) - 60_000), "94900", "95100", "94850", "95000", "88.5"]]}

        body_str = body.decode("utf-8") if body else ""
        expected_sig = okx_sign_base64(headers["OK-ACCESS-TIMESTAMP"], method, req_path, body_str, api_secret)
        assert headers["OK-ACCESS-SIGN"] == expected_sig
        assert headers["OK-ACCESS-KEY"] == api_key
        assert headers["OK-ACCESS-PASSPHRASE"] == passphrase

        if parsed.path == "/api/v5/account/balance":
            return {
                "code": "0",
                "data": [
                    {
                        "details": [
                            {"ccy": "USDT", "availBal": "12000.5", "cashBal": "12000.5", "liab": "0"},
                            {"ccy": "SOL", "cashBal": "20", "openAvgPx": "180", "eqUsd": "3800", "liab": "0"},
                        ]
                    }
                ],
            }
        if parsed.path == "/api/v5/trade/orders-pending":
            assert qs["instType"] == ["SPOT"]
            return {
                "code": "0",
                "data": [
                    {
                        "ordId": "okx-101",
                        "instId": "BTC-USDT",
                        "side": "buy",
                        "sz": "0.01",
                        "accFillSz": "0",
                        "px": "92000",
                        "state": "live",
                        "cTime": now_ms,
                    }
                ],
            }
        if parsed.path == "/api/v5/trade/order" and method == "POST":
            order_json = json.loads(body_str)
            assert order_json["instId"] == "BTC-USDT"
            assert order_json["tdMode"] == "cash"
            assert order_json["ordType"] == "limit"
            return {"code": "0", "data": [{"ordId": "okx-202", "sCode": "0", "sMsg": ""}]}
        if parsed.path == "/api/v5/trade/order" and method == "GET":
            assert qs["instId"] == ["BTC-USDT"]
            return {"code": "0", "data": [{"ordId": "okx-202", "instId": "BTC-USDT", "state": "filled", "accFillSz": "0.01"}]}
        if parsed.path == "/api/v5/trade/cancel-order" and method == "POST":
            cancel_json = json.loads(body_str)
            assert cancel_json["instId"] == "BTC-USDT"
            return {"code": "0", "data": [{"ordId": cancel_json["ordId"], "sCode": "0", "sMsg": ""}]}
        raise AssertionError(f"Unexpected OKX call: {method} {url}")

    secrets_file = tmp_path / "okx_secrets.bin"
    set_secret("okx_api_key", api_key, path=secrets_file)
    set_secret("okx_api_secret", api_secret, path=secrets_file)
    set_secret("okx_api_passphrase", passphrase, path=secrets_file)

    cfg = UserRuntimeConfig(venue="okx")
    okx = create_venue_client("okx", cfg=cfg, secrets_path=secrets_file, transport=_okx_transport, clock=lambda: now_t)
    assert isinstance(okx, OKXSpotClient)
    assert isinstance(okx, MarketVenue)

    conn = test_venue_connection("okx", cfg=cfg, secrets_path=secrets_file, transport=_okx_transport, clock=lambda: now_t)
    assert conn["ok"] is True and conn["auth_ok"] is True

    quotes = okx.quotes(["BTCUSDT"])
    assert "BTCUSDT" in quotes and quotes["BTCUSDT"].mid == pytest.approx(95000.0)
    assert okx.daily_bars("BTCUSDT")[0].symbol == "BTCUSDT"
    assert okx.minute_bars("BTCUSDT")[0].symbol == "BTCUSDT"

    _acct, cash, pos = okx.account_snapshot()
    assert cash == pytest.approx(12000.5)
    assert pos["SOLUSDT"].quantity == pytest.approx(20.0)

    open_ords = okx.open_orders()
    assert len(open_ords) == 1 and open_ords[0].symbol == "BTCUSDT"

    oid = okx.place_limit("BTCUSDT", "BUY", 0.01, 94000.0)
    assert oid == "okx-202"
    st, filled = okx.get_order_status(oid)
    assert st == "FILLED" and filled == pytest.approx(0.01)
    okx.cancel(oid)

    # 保证金或永续合约硬拦截
    with pytest.raises(BrokerError, match="严禁"):
        okx._signed_request("POST", "/api/v5/trade/order", json_body={"instId": "BTC-USDT", "tdMode": "cross"})
    with pytest.raises(BrokerError, match="严禁"):
        okx._signed_request("POST", "/api/v5/trade/order", json_body={"instId": "BTC-USDT-SWAP", "tdMode": "cash"})

    # SchwabVenue 同样符合 MarketVenue 协议
    schwab = create_venue_client("schwab")
    assert isinstance(schwab, SchwabVenue)
    assert isinstance(schwab, MarketVenue)


def test_bybit_oauth_ai_subaccount_fallback_and_dpapi_precedence(tmp_path: Path) -> None:
    """验证 Bybit OAuth AI 子账户凭据自动回退解析，以及 DPAPI 显式密钥优先级与测试隔离。"""
    from quant_system.venues.bybit_client import load_bybit_oauth_credentials

    oauth_p = tmp_path / "oauth_token.json"
    oauth_p.write_text(
        json.dumps(
            {
                "env": "mainnet",
                "ai-account": {
                    "sub_member_id": 604767503,
                    "api_key": "oauth-key-123456",
                    "api_secret": "oauth-secret-abcdef",
                },
            }
        ),
        encoding="utf-8",
    )
    parsed = load_bybit_oauth_credentials(oauth_p)
    assert parsed["api_key"] == "oauth-key-123456"
    assert parsed["api_secret"] == "oauth-secret-abcdef"
    assert parsed["sub_member_id"] == 604767503

    empty_sec = tmp_path / "empty.dpapi"
    # 隔离 secrets_path 且未传 oauth_token_path 时不泄露全局本机凭据
    c_iso = create_venue_client("bybit", secrets_path=empty_sec)
    assert c_iso.has_credentials() is False

    # 显式指定 oauth_token_path 时自动接入 AI 子账户凭据
    c_oauth = create_venue_client("bybit", secrets_path=empty_sec, oauth_token_path=oauth_p)
    assert c_oauth.has_credentials() is True
    assert c_oauth._api_key == "oauth-key-123456"

    # 若 DPAPI 已有显式密钥，则 DPAPI 优先于 OAuth 回退
    set_secret("bybit_api_key", "dpapi-key-999", path=empty_sec)
    set_secret("bybit_api_secret", "dpapi-sec-999", path=empty_sec)
    c_dpapi = create_venue_client("bybit", secrets_path=empty_sec, oauth_token_path=oauth_p)
    assert c_dpapi._api_key == "dpapi-key-999"
