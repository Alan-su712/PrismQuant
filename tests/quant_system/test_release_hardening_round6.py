"""第五轮加固回归：适配器注册、云端控制门禁、HMM 缓存、因子存档完整性、私有 WS 状态兜底。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from quant_system.research_os import service as service_mod
from quant_system.research_os.factor_lab import save_factor_run
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


def _candles(n: int = 40) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for i in range(n):
        base = 100.0 + i * 0.5
        out.append({
            "t": 1_733_000_000_000 + i * 900_000,
            "o": base,
            "h": base + 1.0,
            "l": base - 1.0,
            "c": base + 0.2,
            "v": 10.0 + i,
        })
    return out


def test_get_omni_adapter_rejects_unknown_venue() -> None:
    import pytest

    from quant_system.prism_core.exchanges.registry import get_omni_adapter

    with pytest.raises(ValueError):
        get_omni_adapter("schwab")


def test_cloud_push_config_blocked_until_enabled(tmp_path: Path) -> None:
    from quant_system.dashboard.server import create_server

    cfg_path = tmp_path / "user_config.json"
    save_runtime_config(UserRuntimeConfig(), cfg_path)
    server = create_server(
        "127.0.0.1",
        0,
        runtime_config_path=cfg_path,
        enable_background_feeds=False,
    )
    port = server.server_port
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()

    def _post(path: str, payload: dict) -> tuple[int, dict]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Origin": f"http://127.0.0.1:{port}",
                "X-PrismQuant-Token": server.csrf_token,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    try:
        st, out = _post("/api/cloud/push-config", {})
        assert st == 400
        assert out["ok"] is False
        assert "未启用" in out["error"]
    finally:
        server.shutdown()
        server.server_close()


def test_hmm_fit_cached_across_requests(monkeypatch) -> None:
    calls = {"n": 0}
    candles = _candles(40)

    def _fake_fit(cands, *, interval="15m", **kwargs):
        calls["n"] += 1
        return {
            "ok": True,
            "regimes": ["range"] * len(cands),
            "posteriors": [{"range": 0.7, "bull": 0.2, "bear": 0.1} for _ in cands],
            "current_regime": "range",
            "current_regime_cn": "震荡",
            "current_regime_en": "Range",
            "current_prob": 0.7,
            "segments": [],
            "regime_stats": {},
        }

    monkeypatch.setattr(service_mod, "fit_hmm_regimes", _fake_fit)
    first = service_mod.compute_kline_regime_overlay(candles, "15m")
    second = service_mod.compute_kline_regime_overlay(candles, "15m")
    assert first["ok"] is True and second["ok"] is True
    assert first["probs"] == second["probs"]
    assert calls["n"] == 1

    # K 线首尾变化必须失效缓存（避免用旧体制冒充新行情）
    changed = _candles(40)
    changed[-1]["c"] = changed[-1]["c"] + 5.0
    service_mod.compute_kline_regime_overlay(changed, "15m")
    assert calls["n"] == 2


def test_save_factor_run_marks_client_metrics_unverified(tmp_path: Path) -> None:
    entry = save_factor_run(
        {
            "formula": "ts_zscore(close, 20)",
            "name": "probe",
            "market": "CRYPTO",
            "symbol": "btcusdt",
            "interval": "15m",
            "compass_score": 250,
            "forward_horizon": 999,
            "verdict": "strong",
            "verdict_cn": "强",
            "metrics": {
                "ic": 5.0,
                "rank_ic": -3.0,
                "unknown_metric": 999.0,
                "benchmark_standard": "SPY",
                "neff_t_stat": "nan",
            },
        },
        path=tmp_path / "saved_factor_runs.json",
        lock_path=tmp_path / "saved_factor_runs.lock",
    )
    assert entry["integrity"] == "unverified"
    assert entry["metrics_source"] == "client_reported"
    assert entry["market"] == "crypto"
    assert entry["symbol"] == "BTCUSDT"
    assert entry["forward_horizon"] == 48
    assert entry["compass_score"] == 100.0
    assert entry["metrics"]["ic"] == 1.0
    assert entry["metrics"]["rank_ic"] == -1.0
    assert "unknown_metric" not in entry["metrics"]
    assert entry["metrics"]["neff_t_stat"] == 0.0
    assert entry["metrics"]["benchmark_standard"] == "SPY"


def test_bybit_order_missing_status_is_not_filled() -> None:
    from quant_system.prism_core.realtime.ws_private_exec import parse_private_ws_event

    events = parse_private_ws_event(
        "bybit",
        {
            "topic": "order",
            "creationTime": 1_733_000_000_000,
            "data": [
                {
                    "symbol": "BTCUSDT",
                    "orderId": "1",
                    "side": "Buy",
                    "cumExecQty": "0.1",
                    "avgPrice": "52000",
                }
            ],
        },
    )
    assert len(events) == 1
    assert events[0].status == "UNKNOWN"
    assert events[0].status != "FILLED"
