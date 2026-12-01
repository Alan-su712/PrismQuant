"""统一加密货币交易所协议核心（crypto_protocol.py）与全部 7 个客户端委托契约专项测试。"""

from __future__ import annotations

import ast
import base64
import hashlib
import hmac
import json
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from quant_system.broker.base import BrokerError
from quant_system.crypto_derivs import binance_omni_client
from quant_system.crypto_derivs.binance_omni_client import (
    BinanceFuturesClient,
    BinanceOptionsAndAlphaClient,
)
from quant_system.prediction import binance_prediction_client
from quant_system.prediction.binance_prediction_client import BinancePredictionClient
from quant_system.prism_core.exchanges import bybit_adapter, okx_adapter
from quant_system.prism_core.exchanges.bybit_adapter import BybitOmniAdapter
from quant_system.prism_core.exchanges.okx_adapter import OKXOmniAdapter
from quant_system.venues import binance_client, bybit_client, crypto_protocol, okx_client
from quant_system.venues.base import clear_cached_time_offset_ms, get_cached_time_offset_ms
from quant_system.venues.binance_client import BinanceSpotClient
from quant_system.venues.bybit_client import BybitSpotClient
from quant_system.venues.crypto_protocol import (
    current_exchange_timestamp_ms,
    encode_query_params,
    format_okx_iso_timestamp,
    sign_binance_hmac_sha256,
    sign_bybit_v5_hmac_sha256,
    sign_okx_v5_base64,
    sync_binance_server_time,
    sync_bybit_server_time,
    sync_okx_server_time,
)
from quant_system.venues.okx_client import OKXSpotClient


def test_official_and_rfc_cryptographic_signing_vectors() -> None:
    """验证 RFC 4231 与 Binance / Bybit V5 / OKX V5 官方标准签名向量及无损时间戳编码。"""
    # 1. RFC 4231 HMAC-SHA256 Test Case 2
    assert (
        sign_binance_hmac_sha256("what do ya want for nothing?", "Jefe")
        == "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"
    )

    # 2. Binance Spot API 官方文档标准签名测试向量
    bn_secret = "NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j"
    bn_query = (
        "symbol=LTCBTC&side=BUY&type=LIMIT&timeInForce=GTC"
        "&quantity=1&price=0.1&recvWindow=5000&timestamp=1499827319559"
    )
    assert (
        sign_binance_hmac_sha256(bn_query, bn_secret)
        == "c8db56825ae71d6d79447849e617115f4a920fa2acdcab2b053c4b2838bd6b71"
    )

    # 3. Bybit V5 标准签名（GET query 与 POST JSON body）
    bb_ts, bb_key, bb_rw, bb_sec = "1658385579423", "XXXXXXXXXX", "5000", "YYYYYYYYYY"
    bb_query = "category=linear&symbol=BTCUSDT"
    expected_bb_get = hmac.new(
        bb_sec.encode("utf-8"),
        f"{bb_ts}{bb_key}{bb_rw}{bb_query}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    assert sign_bybit_v5_hmac_sha256(bb_ts, bb_key, bb_rw, bb_query, bb_sec) == expected_bb_get

    bb_body = '{"category":"spot","symbol":"BTCUSDT","side":"Buy","orderType":"Limit","qty":"0.01","price":"60000"}'
    expected_bb_post = hmac.new(
        bb_sec.encode("utf-8"),
        f"{bb_ts}{bb_key}{bb_rw}{bb_body}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    assert sign_bybit_v5_hmac_sha256(int(bb_ts), bb_key, int(bb_rw), bb_body, bb_sec) == expected_bb_post

    # 4. OKX V5 ISO-8601 毫秒时间戳（整数毫秒与 datetime 双输入零浮点误差）与 Base64 签名
    dt_exact = datetime(2026, 11, 25, 9, 30, 0, 123000, tzinfo=timezone.utc)
    ts_ms_exact = 1_795_599_000_123
    assert format_okx_iso_timestamp(ts_ms_exact) == "2026-11-25T09:30:00.123Z"
    assert format_okx_iso_timestamp(dt_exact) == "2026-11-25T09:30:00.123Z"
    assert format_okx_iso_timestamp(1_795_599_000_007) == "2026-11-25T09:30:00.007Z"

    okx_iso = "2020-12-08T09:08:57.715Z"
    okx_path = "/api/v5/account/balance?ccy=BTC"
    okx_sec = "22582BD0CFF14C41EDBF1AB98506286D"
    expected_okx = base64.b64encode(
        hmac.new(
            okx_sec.encode("utf-8"),
            f"{okx_iso}GET{okx_path}".encode("utf-8"),
            hashlib.sha256,
        ).digest()
    ).decode("ascii")
    assert sign_okx_v5_base64(okx_iso, "get", okx_path, "", okx_sec) == expected_okx

    # 5. encode_query_params 过滤 None 与空串，但保留 0 / False 与原始顺序
    encoded = encode_query_params(
        [("symbol", "BTCUSDT"), ("empty", ""), ("none_v", None), ("isLeverage", 0), ("reduceOnly", False)]
    )
    assert encoded == "symbol=BTCUSDT&isLeverage=0&reduceOnly=False"


def test_unified_server_clock_sync_helpers_and_timestamp_cache() -> None:
    """验证三大交易所授时解析（含 RTT 中点校准）与 current_exchange_timestamp_ms 缓存命中逻辑。"""
    clear_cached_time_offset_ms()
    ticks = iter(
        [
            datetime(2026, 12, 1, 10, 0, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 1, 10, 0, 0, 100_000, tzinfo=timezone.utc),  # RTT = 100ms, mid = +50ms
        ]
    )
    base_ms = 1_796_119_200_000  # 2026-12-01T10:00:00.000Z
    srv_ms = base_ms - 1_950  # 相对 mid (+50ms) 偏移应精确为 -2000ms

    off_bn = sync_binance_server_time(
        lambda *_: {"serverTime": srv_ms},
        "https://api.binance.com",
        "/api/v3/time",
        timeout=5.0,
        cache_key="test_bn_clock",
        clock=lambda: next(ticks),
    )
    assert off_bn == -2000
    assert get_cached_time_offset_ms("test_bn_clock") == -2000

    # 命中缓存时不再触发 sync_fn
    sync_called = 0

    def _forbid_sync() -> int:
        nonlocal sync_called
        sync_called += 1
        return 9999

    fixed_clock = lambda: datetime(2026, 12, 1, 10, 0, 5, 0, tzinfo=timezone.utc)
    ts_cached = current_exchange_timestamp_ms("test_bn_clock", _forbid_sync, clock=fixed_clock)
    assert sync_called == 0
    assert ts_cached == (base_ms + 5_000) - 2_000

    # 未命中缓存时自动调用 sync_fn
    clear_cached_time_offset_ms("test_bybit_clock")
    off_bb = sync_bybit_server_time(
        lambda *_: {"retCode": 0, "result": {"timeSecond": str((base_ms + 3_000) // 1000)}},
        timeout=5.0,
        cache_key="test_bybit_clock",
        clock=lambda: datetime(2026, 12, 1, 10, 0, 0, 0, tzinfo=timezone.utc),
    )
    assert off_bb == 3000

    off_okx = sync_okx_server_time(
        lambda *_: {"code": "0", "data": [{"ts": str(base_ms - 4_500)}]},
        timeout=5.0,
        cache_key="test_okx_clock",
        clock=lambda: datetime(2026, 12, 1, 10, 0, 0, 0, tzinfo=timezone.utc),
    )
    assert off_okx == -4500
    clear_cached_time_offset_ms()


def test_clock_drift_auto_resync_and_fresh_resign_once_across_venues() -> None:
    """验证 -1021 / 10002 / 50102 网关时间戳拒签时自动校准并重新签名 1 次（含 POST 写接口与防死循环）。"""
    server_dt = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    local_drifted_dt = datetime(2026, 12, 1, 12, 0, 15, tzinfo=timezone.utc)  # 本机快 15 秒
    server_ms = 1_796_126_400_000

    # 1. Binance Futures POST: 首次 -1021 -> 调 /fapi/v1/time 校准 -15000ms -> 全新签名重试成功
    bn_sigs: list[str] = []

    def _fapi_tx(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> Any:
        if "/fapi/v1/time" in url:
            return {"serverTime": server_ms}
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        ts = int(qs["timestamp"][0])
        bn_sigs.append(qs["signature"][0])
        if abs(ts - server_ms) > 1000:
            return {"code": -1021, "msg": "Timestamp for this request was 1000ms ahead of the server's time."}
        return {"code": 200, "msg": "success"}

    fcli = BinanceFuturesClient(api_key="fk", api_secret="fs", transport=_fapi_tx, clock=lambda: local_drifted_dt)
    res_fapi = fcli._signed_request("POST", "/fapi/v1/marginType", {"symbol": "BTCUSDT", "marginType": "ISOLATED"})
    assert res_fapi["code"] == 200
    assert fcli._time_offset_ms == -15_000
    assert len(bn_sigs) == 2 and bn_sigs[0] != bn_sigs[1]  # 重试生成了全新时间戳签名

    # 2. 防死循环保护：若服务端持续返回 -1021，最多只重签重试 1 次（共 2 次业务尝试）即抛出 BrokerError
    always_1021_attempts = 0

    def _stuck_1021_tx(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> Any:
        nonlocal always_1021_attempts
        if "/api/v3/time" in url:
            return {"serverTime": server_ms}
        always_1021_attempts += 1
        return {"code": -1021, "msg": "Timestamp outside of the recvWindow."}

    scli = BinanceSpotClient(api_key="sk", api_secret="ss", transport=_stuck_1021_tx, clock=lambda: local_drifted_dt)
    with pytest.raises(BrokerError, match="-1021"):
        scli.account_snapshot()
    assert always_1021_attempts == 2

    # 3. Bybit Omni Adapter POST: 首次 retCode 10002 -> 调 /v5/market/time -> 重签成功
    bb_sigs: list[str] = []

    def _bb_tx(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> Any:
        if "/v5/market/time" in url:
            return {"retCode": 0, "result": {"timeNano": str(server_ms * 1_000_000)}}
        bb_sigs.append(headers["X-BAPI-SIGN"])
        if abs(int(headers["X-BAPI-TIMESTAMP"]) - server_ms) > 1000:
            return {"retCode": 10002, "retMsg": "invalid request, please check your server timestamp or recv_window"}
        return {"retCode": 0, "result": {"orderId": "bb-9001"}}

    badp = BybitOmniAdapter(api_key="bk", api_secret="bs", transport=_bb_tx, clock=lambda: local_drifted_dt)
    res_bb = badp._signed_request("POST", "/v5/position/set-leverage", {"category": "linear", "symbol": "BTCUSDT"})
    assert res_bb["orderId"] == "bb-9001"
    assert badp._time_offset_ms == -15_000
    assert len(bb_sigs) == 2 and bb_sigs[0] != bb_sigs[1]

    # 4. OKX Omni Adapter _signed_post: 首次 code 50102 -> 调 /api/v5/public/time -> 重签成功
    okx_sigs: list[str] = []

    def _okx_tx(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> Any:
        if "/api/v5/public/time" in url:
            return {"code": "0", "data": [{"ts": str(server_ms)}]}
        okx_sigs.append(headers["OK-ACCESS-SIGN"])
        if headers["OK-ACCESS-TIMESTAMP"].startswith("2026-12-01T12:00:15"):
            return {"code": "50102", "msg": "Timestamp request expired"}
        return {"code": "0", "data": [{"ordId": "okx-777", "sCode": "0"}]}

    oadp = OKXOmniAdapter(
        api_key="ok",
        api_secret="os",
        passphrase="op",
        transport=_okx_tx,
        clock=lambda: local_drifted_dt,
    )
    rows_okx = oadp._signed_post("/api/v5/account/set-leverage", {"instId": "BTC-USDT-SWAP", "lever": "5"})
    assert rows_okx[0]["ordId"] == "okx-777"
    assert oadp._time_offset_ms == -15_000
    assert len(okx_sigs) == 2 and okx_sigs[0] != okx_sigs[1]

    # 5. Binance Prediction Client: 已同步后中途遭遇 -1021 -> 自动强制二次校准并重签成功
    pred_calls = 0

    def _pred_tx(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> bytes:
        nonlocal pred_calls
        if "/api/v3/time" in url:
            return json.dumps({"serverTime": server_ms}).encode("utf-8")
        pred_calls += 1
        if pred_calls == 1:
            return json.dumps({"code": -1021, "msg": "Timestamp for this request was ahead"}).encode("utf-8")
        return json.dumps({"code": 0, "data": []}).encode("utf-8")

    pcli = BinancePredictionClient(api_key="pk", api_secret="ps", transport=_pred_tx)
    pcli._time_synced = True  # 模拟旧缓存失准
    out_pred = pcli.fetch_markets(now=local_drifted_dt)
    assert out_pred["ok"] is True
    assert pred_calls == 2


def test_idempotent_get_failover_vs_non_idempotent_post_never_replays() -> None:
    """GET 网络故障允许切换备用域名；POST / DELETE 在模糊网络故障后严禁跨节点重放。"""
    # 1. GET 签名请求主域名网络故障 -> 自动切备用域名并更新 base_url
    get_hosts: list[str] = []

    def _flaky_get_tx(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> Any:
        host = f"https://{urllib.parse.urlparse(url).netloc}"
        get_hosts.append(host)
        if host == "https://api.binance.com":
            raise BrokerError("network", "primary host connection reset")
        return {"balances": [{"asset": "USDT", "free": "42.0", "locked": "0"}]}

    bn_spot = BinanceSpotClient(api_key="k", api_secret="s", transport=_flaky_get_tx)
    _, cash, _ = bn_spot.account_snapshot()
    assert cash == 42.0
    assert len(get_hosts) == 2
    assert bn_spot.base_url == "https://api3.binance.com"

    # 2. POST / DELETE 非幂等写请求遇到网络超时 -> 严格只调用 1 次，绝不尝试备用域名！
    for build_and_fire in (
        lambda tx: BinanceSpotClient(api_key="k", api_secret="s", transport=tx)._signed_request(
            "POST", "/api/v3/order", {"symbol": "BTCUSDT", "side": "BUY"}
        ),
        lambda tx: BinanceSpotClient(api_key="k", api_secret="s", transport=tx)._signed_request(
            "DELETE", "/api/v3/order", {"symbol": "BTCUSDT", "orderId": "1"}
        ),
        lambda tx: BybitSpotClient(api_key="k", api_secret="s", transport=tx)._signed_request(
            "POST", "/v5/order/create", json_body={"category": "spot", "symbol": "BTCUSDT", "isLeverage": 0}
        ),
        lambda tx: BybitOmniAdapter(api_key="k", api_secret="s", transport=tx)._signed_request(
            "POST", "/v5/order/create", {"category": "linear", "symbol": "BTCUSDT"}
        ),
        lambda tx: OKXSpotClient(api_key="k", api_secret="s", passphrase="p", transport=tx)._signed_request(
            "POST", "/api/v5/trade/order", json_body={"instId": "BTC-USDT", "tdMode": "cash"}
        ),
        lambda tx: OKXOmniAdapter(api_key="k", api_secret="s", passphrase="p", transport=tx)._signed_post(
            "/api/v5/trade/order", {"instId": "BTC-USDT-SWAP", "tdMode": "isolated"}
        ),
    ):
        attempted_urls: list[str] = []

        def _timeout_tx(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> Any:
            attempted_urls.append(url)
            raise BrokerError("network", "ambiguous socket read timeout after write")

        with pytest.raises(BrokerError) as exc_info:
            build_and_fire(_timeout_tx)
        assert exc_info.value.category == "network"
        assert len(attempted_urls) == 1


def test_all_seven_client_modules_delegate_to_unified_crypto_protocol() -> None:
    """架构级断言：全部 7 个客户端共享 crypto_protocol 同一函数对象，且零本地重复实现。"""
    # 1. 签名与时间戳重导出对象同一性（Identity Check）
    assert binance_client.binance_hmac_sha256 is sign_binance_hmac_sha256
    assert binance_omni_client.binance_hmac_sha256 is sign_binance_hmac_sha256
    assert binance_prediction_client.binance_hmac_sha256 is sign_binance_hmac_sha256

    assert bybit_client.bybit_v5_hmac_sha256 is sign_bybit_v5_hmac_sha256
    assert bybit_adapter.bybit_v5_hmac_sha256 is sign_bybit_v5_hmac_sha256

    assert okx_client.okx_sign_base64 is sign_okx_v5_base64
    assert okx_adapter.okx_sign_base64 is sign_okx_v5_base64
    assert okx_client.format_okx_timestamp is format_okx_iso_timestamp
    assert okx_adapter.format_okx_timestamp is format_okx_iso_timestamp

    # 2. 7 个客户端类全部可正常实例化且均导入 crypto_protocol
    all_classes = (
        BinanceSpotClient,
        BybitSpotClient,
        OKXSpotClient,
        BinanceFuturesClient,
        BinanceOptionsAndAlphaClient,
        BybitOmniAdapter,
        OKXOmniAdapter,
        BinancePredictionClient,
    )
    for cls in all_classes:
        inst = cls(transport=lambda *_: {})
        assert inst is not None

    # 3. AST 静态门禁：7 个客户端文件严禁再自行 import hmac / hashlib / base64 重写本地签名
    repo_root = Path(crypto_protocol.__file__).resolve().parents[2]
    target_rel_paths = (
        "quant_system/venues/binance_client.py",
        "quant_system/venues/bybit_client.py",
        "quant_system/venues/okx_client.py",
        "quant_system/crypto_derivs/binance_omni_client.py",
        "quant_system/prism_core/exchanges/bybit_adapter.py",
        "quant_system/prism_core/exchanges/okx_adapter.py",
        "quant_system/prediction/binance_prediction_client.py",
    )
    forbidden_crypto_imports = {"hmac", "hashlib", "base64"}
    for rel in target_rel_paths:
        src = (repo_root / rel).read_text(encoding="utf-8")
        tree = ast.parse(src, filename=rel)
        imported_crypto_protocol = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name not in forbidden_crypto_imports, f"{rel} 不应再直接 import {alias.name}"
            elif isinstance(node, ast.ImportFrom):
                assert node.module not in forbidden_crypto_imports, f"{rel} 不应再从 {node.module} 导入"
                if node.module == "quant_system.venues.crypto_protocol":
                    imported_crypto_protocol = True
        assert imported_crypto_protocol, f"{rel} 必须委托给 quant_system.venues.crypto_protocol"
