"""Hermetic tests for the M3 soak harness and go-live readiness gate."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from quant_system.ops import go_live, soak
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


def _config(tmp_path: Path, **overrides) -> Path:
    cfg = UserRuntimeConfig()
    cfg.execution_mode = "paper"
    cfg.live_manual_acknowledged_at = "2026-12-01T00:00:00+00:00"
    cfg.futures_live_capital_cap_usd = 100.0
    cfg.crypto_live_max_dd_stop_pct = 20.0
    cfg.crypto_reconcile_enabled = True
    cfg.crypto_reconcile_interval_seconds = 30.0
    for key, value in overrides.items():
        setattr(cfg, key, value)
    path = tmp_path / "user_config.json"
    save_runtime_config(cfg, path)
    return path


def _seed_soak(app_dir: Path, *, days: int = 30, trades: int = 1, dd: float = 2.0) -> None:
    for index in range(days):
        day = f"2026-11-{index + 1:02d}" if index < 30 else f"2026-12-{index - 29:02d}"
        record = soak.build_record(
            trading_date=day,
            equity=10_000.0 + index,
            positions=2,
            trades=trades,
            max_drawdown_pct=dd,
            source="test",
        )
        soak.write_record(record, app_dir=app_dir)


def test_build_record_validates_inputs() -> None:
    with pytest.raises(ValueError):
        soak.build_record(trading_date="2026-13-40", equity=100.0)
    with pytest.raises(ValueError):
        soak.build_record(equity=-1.0)
    record = soak.build_record(trading_date="2026-12-06", equity=10_000.0, trades=3, max_drawdown_pct=-5.0)
    assert record.max_drawdown_pct == 0.0
    assert record.trades == 3


def test_write_and_load_records_roundtrip(tmp_path: Path) -> None:
    record = soak.build_record(trading_date="2026-12-06", equity=10_123.456, trades=4, source="unit")
    path = soak.write_record(record, app_dir=tmp_path)
    assert path.is_file()
    loaded = soak.load_records(app_dir=tmp_path)
    assert len(loaded) == 1
    assert loaded[0].equity == pytest.approx(10_123.456)
    assert loaded[0].source == "unit"

    # Re-collecting the same day overwrites instead of appending.
    soak.write_record(soak.build_record(trading_date="2026-12-06", equity=10_200.0, trades=6), app_dir=tmp_path)
    loaded = soak.load_records(app_dir=tmp_path)
    assert len(loaded) == 1
    assert loaded[0].trades == 6


def test_record_from_payload_accepts_health_export() -> None:
    record = soak.record_from_payload(
        {
            "date": "2026-12-06",
            "total_equity": 12_345.6,
            "trades": [{"id": 1}, {"id": 2}],
            "positions": {"BTCUSDT": {"qty": 1}},
            "drawdown_pct": 3.5,
            "kill_events": 0,
        }
    )
    assert record.equity == pytest.approx(12_345.6)
    assert record.trades == 2
    assert record.positions == 1
    assert record.max_drawdown_pct == pytest.approx(3.5)
    with pytest.raises(ValueError):
        soak.record_from_payload({"positions": 1})


def test_collect_from_ledger_daily_equity(tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.json"
    ledger.write_text(
        json.dumps(
            {
                "cash": 1000.0,
                "daily_equity": {
                    "2026-12-04": {"equity": 10_000.0, "trade_count": 3},
                    "2026-12-05": {"equity": 10_500.0, "trade_count": 5, "drawdown_pct": 1.2},
                },
            }
        ),
        encoding="utf-8",
    )
    record = soak.collect_from_ledger(ledger)
    assert record.date == "2026-12-05"
    assert record.equity == pytest.approx(10_500.0)
    assert record.trades == 5

    ledger.write_text(json.dumps({"cash": 1.0}), encoding="utf-8")
    with pytest.raises(ValueError):
        soak.collect_from_ledger(ledger)


def test_evaluate_soak_thresholds() -> None:
    _seed_soak_records = [
        soak.build_record(trading_date=f"2026-11-{i:02d}", equity=10_000.0, trades=1, max_drawdown_pct=2.0)
        for i in range(1, 31)
    ]
    verdict = soak.evaluate_soak(_seed_soak_records, min_days=30)
    assert verdict["ok"] is True
    assert verdict["days"] == 30
    assert verdict["total_trades"] == 30

    short = soak.evaluate_soak(_seed_soak_records[:5])
    assert short["ok"] is False
    assert any("仅 5 天" in reason for reason in short["reasons"])

    risky = soak.evaluate_soak(_seed_soak_records[:1] + _seed_soak_records[:29], max_drawdown_pct=1.0)
    assert risky["ok"] is False
    assert any("回撤" in reason for reason in risky["reasons"])

    kills = list(_seed_soak_records)
    kills[-1] = soak.build_record(trading_date=kills[-1].date, equity=10_000.0, trades=1, kill_events=1)
    assert soak.evaluate_soak(kills)["ok"] is False


def test_status_text_reports_failures() -> None:
    text = soak.status_text({"ok": False, "days": 3, "total_trades": 1, "max_drawdown_pct": 4.0, "kill_events": 1, "reasons": ["仅 3 天纸交易证据"]})
    assert "NOT READY" in text
    assert "仅 3 天" in text


def _ok_credentials(cfg, secrets_path) -> go_live.Check:
    return go_live.Check("credentials", "交易所凭据齐全", True, True, "test credentials")


def test_go_live_check_ready(tmp_path: Path) -> None:
    cfg_path = _config(tmp_path)
    _seed_soak(tmp_path / "app")
    evidence = go_live.run_go_live_check(
        app_dir=tmp_path / "app",
        runtime_config_path=cfg_path,
        output_path=tmp_path / "evidence.json",
        credential_checker=_ok_credentials,
        now=datetime(2026, 12, 6, tzinfo=timezone.utc),
    )
    assert evidence["ok"] is True
    assert evidence["blocking_failures"] == []
    assert Path(evidence["evidence_path"]).is_file()
    payload = json.loads(Path(evidence["evidence_path"]).read_text(encoding="utf-8"))
    assert payload["config"]["status"] == "present"
    assert payload["config"]["sha256"]


def test_go_live_check_blocks_missing_ack_and_reconcile(tmp_path: Path) -> None:
    cfg_path = _config(tmp_path, live_manual_acknowledged_at="", crypto_reconcile_enabled=False)
    evidence = go_live.run_go_live_check(
        app_dir=tmp_path,
        runtime_config_path=cfg_path,
        output_path=tmp_path / "evidence.json",
        credential_checker=_ok_credentials,
        min_soak_days=1,
    )
    assert evidence["ok"] is False
    assert "acknowledgement" in evidence["blocking_failures"]
    assert "reconciliation" in evidence["blocking_failures"]


def test_go_live_check_blocks_risky_caps_and_missing_soak(tmp_path: Path) -> None:
    cfg_path = _config(tmp_path, futures_live_capital_cap_usd=500.0, crypto_live_max_dd_stop_pct=50.0)
    evidence = go_live.run_go_live_check(
        app_dir=tmp_path,
        runtime_config_path=cfg_path,
        output_path=tmp_path / "evidence.json",
        credential_checker=_ok_credentials,
    )
    assert evidence["ok"] is False
    assert "risk_caps" in evidence["blocking_failures"]
    assert "paper_soak" in evidence["blocking_failures"]


def test_go_live_check_blocks_when_credentials_fail(tmp_path: Path) -> None:
    cfg_path = _config(tmp_path)
    _seed_soak(tmp_path, min_soak_days=30) if False else _seed_soak(tmp_path)

    def _bad_credentials(cfg, secrets_path) -> go_live.Check:
        return go_live.Check("credentials", "交易所凭据齐全", True, False, "缺少密钥字段")

    evidence = go_live.run_go_live_check(
        app_dir=tmp_path,
        runtime_config_path=cfg_path,
        output_path=tmp_path / "evidence.json",
        credential_checker=_bad_credentials,
    )
    assert evidence["ok"] is False
    assert "credentials" in evidence["blocking_failures"]
    text = go_live.format_report_text(evidence)
    assert "NOT READY" in text


def test_credential_check_only_requires_active_venue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """只启用单一交易所（如 binance）时，不应强制要求配齐 bybit/okx 凭据。"""
    cfg = UserRuntimeConfig()
    cfg.crypto_venue = "binance"

    def fake_has_secret(name: str, path=None) -> bool:
        return name in {"binance_api_key", "binance_api_secret"}

    monkeypatch.setattr("quant_system.secrets_store.has_secret", fake_has_secret)
    monkeypatch.setattr("quant_system.secrets_store.get_vault_for_path", lambda _p: None)

    chk = go_live._credential_check(cfg, tmp_path / "secrets.json")
    assert chk.ok is True
    assert "binance" in chk.detail


def test_soak_equity_58pct_loss_must_fail_and_go_live_guards(tmp_path: Path) -> None:
    """跨日净值亏 58% 必 FAIL；go_live 校验 dd_stop > 0、interval > 0 与 kill_on_critical=True。"""
    records = [
        soak.build_record(
            trading_date=f"2026-11-{i + 1:02d}",
            equity=10_000.0 - i * 200.0,
            trades=1,
            max_drawdown_pct=0.0,
        )
        for i in range(30)
    ]
    verdict = soak.evaluate_soak(records, min_days=30, max_drawdown_pct=12.0)
    assert verdict["ok"] is False
    assert verdict["max_drawdown_pct"] == pytest.approx(58.0, abs=1e-4)

    cfg = UserRuntimeConfig()
    cfg.futures_live_capital_cap_usd = 100.0
    cfg.crypto_live_max_dd_stop_pct = 0.0
    assert go_live._risk_caps_check(cfg).ok is False  # noqa: SLF001

    cfg.crypto_reconcile_enabled = True
    cfg.crypto_reconcile_interval_seconds = 30.0
    cfg.crypto_reconcile_kill_on_critical = False
    assert go_live._reconcile_check(cfg).ok is False  # noqa: SLF001


