"""展示端只读本地合成期权链，和研究端首份证明分离。"""
from datetime import datetime, timezone
from types import SimpleNamespace

import pandas as pd
import pytest

from quant_system.broker import schwab_oauth
from quant_system.dashboard import routes_institutional as route


@pytest.fixture
def preview(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return state.now.astimezone(tz)

    state = SimpleNamespace(now=datetime(2026, 6, 15, 20, tzinfo=timezone.utc),
                            options_snapshots_dir=tmp_path / "snap")
    monkeypatch.setattr(route, "datetime", Clock)
    monkeypatch.setattr(route, "_compute_rv20_from_klines", lambda *args: None)
    monkeypatch.setattr(schwab_oauth, "ready", lambda: False)
    monkeypatch.setattr(schwab_oauth, "client", lambda: pytest.fail("禁止访问真实行情"))
    from quant_system.dashboard import routes_trading_terminal
    book = SimpleNamespace(get_book_and_trades=lambda *args, **kwargs: {})
    monkeypatch.setattr(routes_trading_terminal, "_service_for", lambda _: book)
    return state


def save(state, stamp, folder="", day="2026-06-15", symbol="SPY", **fields):
    path = state.options_snapshots_dir / day / folder / f"{symbol}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    row = dict(underlying=symbol, underlying_price=100, strike=100, put_call="CALL", dte=30,
               expiration="2026-07-15", captured_utc=stamp, iv=0.25)
    pd.DataFrame([{**row, **fields}]).to_parquet(path, index=False)
    return path


def read(state):
    return route.build_options_chain_payload(state, symbol="SPY", dte_days=30)


@pytest.mark.parametrize("warm", [False, True])
def test_same_day_new_capture_is_visible_immediately(preview, warm):
    save(preview, "2026-06-15T15:00:00Z")
    if warm:
        assert read(preview)["captured_utc"] == "2026-06-15T15:00:00Z"
    later = "2026-06-15T19:50:00.123456Z"
    save(preview, later, "captures/195000123456", underlying_price=120)
    result = read(preview)
    assert result["captured_utc"] == later and result["spot"] == 120


def test_release_bound_is_not_ignored(preview):
    save(preview, "2026-06-15T19:45:00Z", received_ts="2026-06-15T20:00:01Z")
    assert not read(preview)["available"]


@pytest.mark.parametrize("stamp,folder,extra", [
    ("2026-06-15T19:52:00Z", "captures/195100000000", {}),
    ("2026-06-15T19:52:00Z", "captures/195200000001", {}),
    ("2026-06-15T19:52:00.000000001Z", "captures/195200000000", {}),
    ("2026-06-15T19:52:00Z", "captures/195200000000", {"available_ts": "2026-06-15T20:00:00.01Z"}),
    ("2026-06-15T19:52:00Z", "captures/195200000000", {"received_ts": "2026-06-15T20:00:00.01Z"}),
    ("2026-06-15T19:52:00Z", "captures/195200000000", {"underlying": "QQQ"}),
    ("2026-06-15T19:52:00Z", "captures/195200000000", {"data_source": "other_broker"}),
    ("2026-06-15T19:52:00Z", "captures/195200000000", {"quote_ms": 2_000_000_000_000}),
    ("2026-06-15T20:00:01Z", "captures/200001000000", {}),
    ("2026-06-14T19:52:00Z", "captures/195200000000", {}),
])
def test_unusable_capture_does_not_hide_previous_preview(preview, stamp, folder, extra):
    save(preview, "2026-06-15T15:00:00Z")
    previous = "2026-06-15T19:50:00Z"
    save(preview, previous, "captures/195000000000")
    save(preview, stamp, folder, **extra)
    assert read(preview)["captured_utc"] == previous


def test_wait_for_every_receipt_then_invalidate_old_cache(preview):
    earlier = "2026-06-15T15:00:00Z"
    newer = "2026-06-15T19:55:30Z"
    save(preview, earlier)
    release = "2026-06-15T20:00:00.001Z"
    p = save(preview, newer, "captures/195530000000", received_ts=release)
    assert read(preview)["captured_utc"] == earlier
    preview.now = preview.now.replace(second=1)
    assert read(preview)["captured_utc"] == newer
    preview.now = preview.now.replace(second=0)
    assert read(preview)["captured_utc"] == earlier
    preview.now = preview.now.replace(second=2)
    p.write_bytes(b"bad")
    assert read(preview)["captured_utc"] == earlier


def test_utc_midnight_and_older_utc_archive(preview):
    preview.now = datetime(2026, 6, 17, tzinfo=timezone.utc)
    save(preview, "2026-06-15T23:59:00Z", "captures/235900000000")
    save(preview, "2026-06-16T00:01:00Z", "captures/000100000000")
    assert read(preview)["captured_utc"] == "2026-06-16T00:01:00Z"
    save(preview, "2026-06-16T00:02:00Z", day="2026-06-16")
    assert read(preview)["captured_utc"] == "2026-06-16T00:02:00Z"


def test_distinct_directories_and_deleted_file(preview, monkeypatch, tmp_path):
    preview.options_snapshots_dir = type(tmp_path)("raw")
    for name, px in (("one", 100), ("two", 120)):
        folder = tmp_path / name
        folder.mkdir()
        monkeypatch.chdir(folder)
        p = save(preview, "2026-06-15T15:00:00Z", underlying_price=px)
        assert read(preview)["spot"] == px
    p.unlink()
    assert not read(preview)["available"]


@pytest.mark.parametrize("extra", [
    {"captured_utc": "2026-06-14T16:00:00Z"},
    {"received_ts": "nan"},
    {"available_date": "2026-06-16"},
    {"available_ts": "2026-06-15T20:00:00.000000001Z"},
    {"spot_quote_ms": 2_000_000_000_000},
])
def test_inconsistent_primary_is_not_visible(preview, extra):
    save(preview, "2026-06-15T15:00:00Z", **extra)
    assert not read(preview)["available"]


def test_only_nested_files_and_multiple_symbols(preview):
    save(preview, "2026-06-15T19:50:00Z", "captures/195000000000")
    save(preview, "2026-06-15T19:50:01Z", "captures/195001000000", symbol="QQQ")
    result = read(preview)
    assert result["source"] == "schwab_opra_snapshot"
    assert result["available_symbols"] == ["QQQ", "SPY"]
    assert result["snapshot_date"] == "2026-06-15"


@pytest.mark.parametrize("component", ["日期", "子目录", "时间", "文件"])
def test_detour_is_never_opened(preview, tmp_path, component, monkeypatch):
    from pathlib import Path

    save(preview, "2026-06-14T18:00:00Z", day="2026-06-14")
    p = save(preview, "2026-06-15T19:50:00Z", "captures/195000000000", underlying_price=119)
    link = {"日期": p.parents[2], "子目录": p.parents[1], "时间": p.parent, "文件": p}[component]
    # 在没有符号链接权限的系统也检查目录解析越界，外部文件仍在隔离目录内。
    resolve = Path.resolve
    monkeypatch.setattr(Path, "resolve",
                        lambda self, **kw: tmp_path / "outside" if self == link else resolve(self, **kw))
    result = read(preview)
    assert result["spot"] == 100 and result["snapshot_date"] == "2026-06-14"


def test_visible_time_every_row_and_file_change(preview):
    save(preview, "2026-06-15T14:00:00Z")
    stamp = "2026-06-15T19:52:00Z"
    p = save(preview, stamp, "captures/195200000000", underlying_price=110)
    assert read(preview)["spot"] == 110
    row = pd.read_parquet(p).iloc[0].to_dict()
    df = pd.DataFrame([dict(row, received_ts=stamp), dict(row, received_ts="2026-06-15T20:00:01Z")])
    df.to_parquet(p, index=False)
    assert read(preview)["spot"] == 100


def test_relative_path_does_not_allow_symbol_escape(preview):
    invalid = route.build_options_chain_payload(preview, symbol="../../BAD")
    assert not invalid["ok"] and invalid["source"] == "invalid_symbol"


@pytest.mark.parametrize("venue", [{}, {"venue": ["schwab"]}])
def test_chain_route_keeps_latest_preview_after_first_file_restamp(preview, venue):
    save(preview, "2026-06-15T19:59:00Z")
    later = "2026-06-15T19:50:00Z"
    save(preview, later, "captures/195000000000", underlying_price=118)
    replies = []
    handler = SimpleNamespace(_send_json=lambda data, code: replies.append((code, data)))
    assert route.handle_institutional_get(handler, preview, "/api/options/chain", {"symbol": ["SPY"], **venue})
    (code, data), = replies
    assert code == 200 and data["available"] and data["venue"] == "schwab"
    assert data["captured_utc"] == later and data["spot"] == 118 and data["chain"]
    assert "opra_proof" not in data and "verified" not in data


def test_cache_tracks_content_even_if_filesystem_time_is_unchanged(preview, monkeypatch):
    import os

    original = pd.read_parquet
    reads = []
    monkeypatch.setattr(pd, "read_parquet", lambda *a, **kw: reads.append(1) or original(*a, **kw))
    stamp = "2026-06-15T19:52:00Z"
    p = save(preview, stamp)
    before = p.stat()
    assert read(preview)["spot"] == read(preview)["spot"] == 100
    assert len(reads) == 1
    save(preview, stamp, underlying_price=120)
    os.utime(p, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert read(preview)["spot"] == 120 and len(reads) == 2
