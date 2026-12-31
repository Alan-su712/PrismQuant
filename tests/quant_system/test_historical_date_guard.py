"""用合成行检查历史数据入口，不接触封存样本。"""

from datetime import date, datetime, timedelta, timezone

import duckdb
import pytest

from quant_system.calendar import (
    ET, is_trading_day, is_us_auction_buffer, next_session_info, session_bounds, us_session_phase,
)
from quant_system.data.bars import load_minute_csv
from quant_system.data.pit_guard import (
    OutOfRange,
    assert_payload_dates,
    ensure_csv_dates,
    ensure_glob_max,
    ensure_parquet_max,
    require_on_or_before,
)


@pytest.mark.parametrize("day", [date(2012, 10, 29), date(2012, 10, 30), date(2018, 12, 5)])
def test_emergency_closure_excludes_regular_bars_and_auctions(tmp_path, day):
    moment = datetime(day.year, day.month, day.day, 9, 30, tzinfo=ET)
    path = tmp_path / "bars.csv"
    path.write_text(f"time,open,high,low,close,volume\n{moment.isoformat()},1,1,1,1,1\n", encoding="utf8")
    assert len(load_minute_csv(path, "SPY", regular_only=False)) == 1
    assert not load_minute_csv(path, "SPY")
    assert not is_trading_day(day)
    assert session_bounds(day) is None
    assert not is_us_auction_buffer(moment)
    assert us_session_phase(moment) == "closed"
    assert next_session_info(moment)["current_or_next_open_et"][:10] != day.isoformat()


@pytest.mark.parametrize("day,known", [
    (date(2012, 10, 29), date(2012, 10, 29)),
    (date(2012, 10, 30), date(2012, 10, 30)),
    (date(2018, 12, 5), date(2018, 12, 2)),
])
def test_emergency_notice_not_visible_before_known_date(day, known):
    boundary = datetime(known.year, known.month, known.day, tzinfo=ET).astimezone(timezone.utc)
    before = boundary - timedelta(seconds=1)
    for when, visible in [(boundary, True), (before, False), (boundary, True)]:
        info = next_session_info(when)
        assert any(day.isoformat() in alert for alert in info["upcoming_alerts"]) == visible
        assert is_trading_day(day, as_of=when.astimezone(ET).date()) != visible
    if day == known:
        assert next_session_info(before)["current_or_next_open_et"].startswith(day.isoformat())
        assert us_session_phase(before) == "overnight"
        assert us_session_phase(boundary) == "closed"


@pytest.mark.parametrize("text", ["20250101", " 2025-01-01", "2024-02-31", "", "2024-12-31bad"])
def test_invalid_or_unverifiable_csv_dates_fail_closed(tmp_path, text):
    path = tmp_path / "prices.csv"
    path.write_text(f"date,price\n2024-12-31,1\n{text},2\n", encoding="utf8")
    with pytest.raises(OutOfRange):
        ensure_csv_dates(path, ("date",))


def test_missing_date_column_and_tighter_deadline(tmp_path):
    path = tmp_path / "prices.csv"
    path.write_text("date,price\n2024-12-31,1\n", encoding="utf8")
    ensure_csv_dates(path, ("date",))
    with pytest.raises(OutOfRange):
        ensure_csv_dates(path, ("filed",))
    with pytest.raises(OutOfRange):
        ensure_csv_dates(path, ("date",), date(2024, 12, 30))


@pytest.mark.parametrize("text", ["date,price\n", "date,date\n2025-01-01,2024-12-31\n", "date,price\n2024-01-01,2025-01-01,7\n"])
def test_empty_and_misaligned_csv_rejected(tmp_path, text):
    path = tmp_path / "prices.csv"
    path.write_text(text, encoding="utf8")
    with pytest.raises(OutOfRange):
        ensure_csv_dates(path, ("date",))


def test_empty_parquet_cannot_prove_coverage(tmp_path):
    path = tmp_path / "empty.parquet"
    with duckdb.connect() as db:
        db.execute("COPY (SELECT DATE '2024-12-31' AS date WHERE FALSE) TO ? (FORMAT PARQUET)", [str(path)])
    with pytest.raises(OutOfRange):
        ensure_parquet_max(path)


@pytest.mark.parametrize("rows", [[None], {}, [{"end": "2024-12-31", "filed": "2025-02-01"}]])
def test_invalid_or_late_financial_record_rejected(rows):
    with pytest.raises(OutOfRange):
        assert_payload_dates({"facts": {"tax": {"revenue": {"units": {"USD": rows}}}}})


def test_callers_can_only_tighten_historical_cutoff():
    with pytest.raises(OutOfRange):
        require_on_or_before(date(2025, 1, 1), date(2026, 1, 1))


@pytest.mark.parametrize("field", ["end", "filed"])
def test_financial_record_needs_both_period_and_publication_date(field):
    row = {"end": "2024-06-30", "filed": "2024-08-01"}
    payload = {"facts": {"tax": {"revenue": {"units": {"USD": [row]}}}}}
    assert_payload_dates(payload)
    del row[field]
    with pytest.raises(OutOfRange):
        assert_payload_dates(payload)


@pytest.mark.parametrize("wildcard", [True, False])
def test_null_date_cannot_hide_behind_valid_maximum(tmp_path, wildcard):
    path = tmp_path / "prices.parquet"
    with duckdb.connect() as db:
        db.execute("COPY (SELECT DATE '2024-12-31' AS date UNION ALL SELECT NULL) TO ? (FORMAT PARQUET)", [str(path)])
    with pytest.raises(OutOfRange):
        if wildcard:
            ensure_glob_max(str(tmp_path / "*.parquet"))
        else:
            ensure_parquet_max(path)
