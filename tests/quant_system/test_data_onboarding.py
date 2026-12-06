"""数据 onboarding 单元测试：演示数据仓、真实同步、保护与 CLI 契约。"""

from __future__ import annotations

import json
import time

from quant_system.__main__ import main as cli_main
from quant_system.research_os import onboarding
from quant_system.research_os.data_warehouse import get_warehouse_status, upsert_rich_bars


def test_demo_init_creates_synthetic_warehouse(tmp_path):
    db = tmp_path / "wh.duckdb"
    res = onboarding.init_demo_warehouse(market="crypto", interval="15m", bars=120, db_path=db)
    assert res["ok"] is True
    assert res["is_synthetic"] is True
    assert res["source"] == onboarding.DEMO_SOURCE
    assert len(res["written"]) == len(onboarding.DEMO_CRYPTO_SYMBOLS)
    assert db.is_file()

    status = get_warehouse_status(db_path=db)
    assert status["total_rows"] == len(res["written"]) * 120
    assert all(d["source"] == onboarding.DEMO_SOURCE for d in status["datasets"])


def test_demo_init_is_repeatable(tmp_path):
    db = tmp_path / "wh.duckdb"
    onboarding.init_demo_warehouse(market="crypto", interval="15m", bars=90, symbols=["BTCUSDT"], db_path=db)
    first = get_warehouse_status(db_path=db)["total_rows"]
    onboarding.init_demo_warehouse(market="crypto", interval="15m", bars=90, symbols=["BTCUSDT"], db_path=db)
    second = get_warehouse_status(db_path=db)["total_rows"]
    assert first == 90
    assert second == 90


def test_demo_init_preserves_real_rows_by_default(tmp_path):
    db = tmp_path / "wh.duckdb"
    real_bars = onboarding.demo_candles("BTCUSDT", "15m", 40, market="crypto")
    for bar in real_bars:
        bar["source"] = "binance_vision_rich"
    upsert_rich_bars("crypto", "BTCUSDT", "15m", real_bars, db_path=db, source="binance_vision_rich")

    res = onboarding.init_demo_warehouse(
        market="crypto", interval="15m", bars=80, symbols=["BTCUSDT", "ETHUSDT"], db_path=db
    )
    assert [s["symbol"] for s in res["skipped"]] == ["BTCUSDT"]
    assert [w["symbol"] for w in res["written"]] == ["ETHUSDT"]

    datasets = {d["symbol"]: d for d in get_warehouse_status(db_path=db)["datasets"]}
    assert datasets["BTCUSDT"]["source"] == "binance_vision_rich"

    forced = onboarding.init_demo_warehouse(
        market="crypto", interval="15m", bars=80, symbols=["BTCUSDT"], db_path=db, force=True
    )
    assert [w["symbol"] for w in forced["written"]] == ["BTCUSDT"]
    datasets = {d["symbol"]: d for d in get_warehouse_status(db_path=db)["datasets"]}
    assert datasets["BTCUSDT"]["source"] == onboarding.DEMO_SOURCE


def test_demo_tradfi_init(tmp_path):
    db = tmp_path / "wh.duckdb"
    res = onboarding.init_demo_warehouse(market="tradfi", interval="1d", bars=80, symbols=["SPY"], db_path=db)
    assert res["ok"] is True
    assert res["written"][0]["symbol"] == "SPY"
    datasets = get_warehouse_status(market="tradfi", db_path=db)["datasets"]
    assert datasets and datasets[0]["source"] == onboarding.DEMO_SOURCE


def test_sync_writes_fetched_candles(tmp_path):
    db = tmp_path / "wh.duckdb"
    calls: list[dict] = []

    def fake_fetch(**kwargs):
        calls.append(kwargs)
        return {
            "ok": True,
            "market": kwargs["market"],
            "symbol": kwargs["symbol"],
            "interval": kwargs["interval"],
            "source": "fake_live",
            "candles": onboarding.demo_candles(kwargs["symbol"], kwargs["interval"], 60),
        }

    res = onboarding.sync_rich_warehouse(
        market="crypto", interval="15m", limit=500, symbols=["BTCUSDT"], fetch=fake_fetch, db_path=db
    )
    assert res["ok"] is True
    assert res["written"][0]["bars"] == 60
    assert res["written"][0]["source"] == "fake_live"
    assert calls and calls[0]["limit"] == 500 and calls[0]["market"] == "crypto"
    assert get_warehouse_status(db_path=db)["total_rows"] == 60


def test_sync_reports_failures_and_writes_nothing(tmp_path):
    db = tmp_path / "wh.duckdb"
    res = onboarding.sync_rich_warehouse(
        symbols=["BTCUSDT", "ETHUSDT"],
        fetch=lambda **kwargs: {"ok": False, "error": "blocked_by_region"},
        db_path=db,
    )
    assert res["ok"] is False
    assert res["written"] == []
    assert {e["error"] for e in res["errors"]} == {"blocked_by_region"}
    assert res["total_written"] == 0


def test_sync_deadline_prevents_hang(tmp_path):
    db = tmp_path / "wh.duckdb"

    def slow_fetch(**kwargs):
        time.sleep(5.0)
        return {"ok": True, "candles": []}

    started = time.monotonic()
    res = onboarding.sync_rich_warehouse(symbols=["BTCUSDT"], fetch=slow_fetch, db_path=db, deadline_s=1.0)
    elapsed = time.monotonic() - started
    assert elapsed < 3.0
    assert res["ok"] is False
    assert "TimeoutError" in res["errors"][0]["error"]


def test_cli_status_json(tmp_path, capsys):
    db = tmp_path / "wh.duckdb"
    onboarding.init_demo_warehouse(market="crypto", bars=60, symbols=["BTCUSDT"], db_path=db)
    rc = cli_main(["data", "status", "--market", "crypto", "--db", str(db), "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["symbol_count"] == 1
    assert payload["datasets"][0]["source"] == onboarding.DEMO_SOURCE


def test_cli_init_requires_demo_flag(tmp_path, capsys):
    rc = cli_main(["data", "init", "--db", str(tmp_path / "wh.duckdb")])
    assert rc == 2
    assert "--demo" in capsys.readouterr().out


def test_cli_init_demo_json(tmp_path, capsys):
    db = tmp_path / "wh.duckdb"
    rc = cli_main(
        ["data", "init", "--demo", "--market", "crypto", "--bars", "60", "--symbols", "BTCUSDT", "--db", str(db), "--json"]
    )
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["is_synthetic"] is True
    assert payload["written"][0]["bars"] == 60
