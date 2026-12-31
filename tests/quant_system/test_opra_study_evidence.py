"""只用合成样本。回看旧日期不能移动首日，改价不能改分，不能用断点抹去持仓损失。"""
import shutil

import pytest

from quant_system.calendar import session_bounds
from quant_system.research_os import data_warehouse as wh, opra_defense as strategy
from tests.quant_system import test_opra_defense as samples

study = samples.study


@pytest.fixture
def isolated(study, tmp_path):
    path, days, all_days = study
    return shutil.copyfile(path, tmp_path / "copy.duckdb"), days, all_days


def test_asof_before_day_sixty_must_not_extend_an_existing_lock(isolated):
    db, days, all_days = isolated
    end = session_bounds(days[182])[1]
    before = strategy.evaluate(db, now=end)
    assert before["enough_for_rejection"]
    samples.load_sample(db, [samples.observation(s, all_days[119]) for s in samples.NAMES])

    def read_lock():
        with wh.warehouse_connection(db) as con:
            return con.execute("SELECT * FROM opra_study_days ORDER BY session_day").fetchall()

    frozen = read_lock()
    back = strategy.evaluate(db, now=session_bounds(days[58])[1])
    assert back["opra_days"] == 60 and not back["completed_blocks"]
    assert read_lock() == frozen
    assert strategy.evaluate(db, now=end) == before


@pytest.mark.parametrize("field,index", [("o", 62), ("c", 59), ("received_ns", 62), ("available_ts", 59)])
def test_locked_evaluation_rejects_later_input_replacement(isolated, field, index):
    db, days, _ = isolated
    end = session_bounds(days[182])[1]
    before = strategy.evaluate(db, now=end)
    assert before["enough_for_rejection"]
    earlier = session_bounds(days[58])[1]
    original = strategy.evaluate(db, now=earlier)
    change = {"o": "o=o/2,l=l/2", "c": "c=c/2,l=l/2", "received_ns": "received_ns=received_ns-1",
              "available_ts": "available_ts=available_ts+1"}[field]
    with wh.warehouse_connection(db) as con:
        con.execute(f"UPDATE opra_daily_prices SET {change} WHERE ts=? AND symbol='SPY'",
                    [samples._utc(days[index])])
    assert strategy.evaluate(db, now=earlier) == original
    for t in (end, session_bounds(days[-1])[1]):
        changed = strategy.evaluate(db, now=t)
        assert not changed["enough_for_rejection"] and not changed["eligible_for_promotion"]
        assert "primary" not in changed and "日线" in changed["reason"]


@pytest.mark.parametrize("cut", [68, 69, 72])
def test_gap_cannot_erase_an_already_open_position(isolated, cut):
    db, days, _ = isolated
    with wh.warehouse_connection(db) as con:
        con.execute("DELETE FROM options_surface_snapshots WHERE as_of_date=?", [str(days[68])])
        con.execute("UPDATE opra_daily_prices SET o=o/2, l=l/2 WHERE ts=?", [samples._utc(days[68])])
    report = strategy.evaluate(db, now=session_bounds(days[cut])[1])
    assert report["completed_blocks"] == 1 and report["opra_gap_date"] == str(days[68])
    assert not report["enough_for_rejection"] and not report["eligible_for_promotion"]
    trail = report["interrupted_exposure"]
    assert trail["first_decision"] == str(days[65]) and trail["entry"] == str(days[66])
    assert trail["last_observed"] == str(days[cut - 1])
    assert trail["observed_days"] == cut - 67
    # 跌幅只有在开盘价凭据到达后才能显示。原正式段仍与截断当日一致。
    assert (trail["opra"]["max_drawdown_pct"] > 45) is (cut >= 69)
    assert report["opra"]["max_drawdown_pct"] < 5
    assert trail["opra"]["fees_pct"] > report["opra"]["fees_pct"]


def test_late_changed_open_does_not_erase_an_earlier_loss(isolated):
    db, days, _ = isolated
    end = session_bounds(days[72])[1]
    with wh.warehouse_connection(db) as con:
        con.execute("DELETE FROM options_surface_snapshots WHERE as_of_date=?", [str(days[68])])
        con.execute("UPDATE opra_daily_prices SET o=o/2, l=l/2 WHERE ts=?", [samples._utc(days[68])])
    strategy.evaluate(db, now=end)
    with wh.warehouse_connection(db) as con:
        con.execute("UPDATE opra_daily_prices SET o=o/3, l=l/3 WHERE ts=?", [samples._utc(days[70])])
    report = strategy.evaluate(db, now=end)
    assert not report["enough_for_rejection"]
    assert "日线" in report["stopped_reason"]
    trail = report["interrupted_exposure"]
    assert trail["last_observed"] == str(days[69])
    assert 45 < trail["opra"]["max_drawdown_pct"] < 55


@pytest.mark.parametrize("offset", [0, 1])
def test_planned_and_observed_entries_are_different(isolated, offset):
    db, days, _ = isolated
    with wh.warehouse_connection(db) as con:
        con.execute("DELETE FROM options_surface_snapshots WHERE as_of_date=?", [str(days[61])])
    report = strategy.evaluate(db, now=session_bounds(days[61 + offset])[1])
    trail = report["interrupted_exposure"]
    assert trail["entry"] == str(days[61]) and trail["entry_confirmed"] is bool(offset)
    assert trail["last_observed"] == (str(days[61]) if offset else None)
    assert trail["observed_days"] == 0 and "opra" not in trail


@pytest.mark.parametrize("target", ["middle", "start", "price", "open", "all_prices", "all_days", "digest"])
def test_no_replacing_an_already_locked_record(isolated, target):
    db, days, _ = isolated
    end = session_bounds(days[182])[1]
    assert strategy.evaluate(db, now=end)["completed_blocks"] == 24
    with wh.warehouse_connection(db) as con:
        if target in ("middle", "start"):
            con.execute("DELETE FROM opra_study_days WHERE session_day=?", [days[72 if target == "middle" else 0]])
        elif target in ("price", "open"):
            key = "C" + str(days[175]) if target == "price" else "O" + str(days[72])
            con.execute("DELETE FROM opra_study_prices WHERE evidence_id=?", [key])
        elif target == "all_prices":
            con.execute("DELETE FROM opra_study_prices")
        elif target == "all_days":
            con.execute("DELETE FROM opra_study_days")
        else:
            con.execute("UPDATE opra_study_days SET digest='x' WHERE session_day=?", [days[49]])

        def snapshot(db_connection):
            return (db_connection.execute("SELECT * FROM opra_study_days ORDER BY 1").fetchall(),
                    db_connection.execute("SELECT * FROM opra_study_prices ORDER BY 1").fetchall())

        previous = snapshot(con)
    with pytest.raises(ValueError, match="锁"):
        strategy.evaluate(db, now=end)
    with wh.warehouse_connection(db) as con:
        assert previous == snapshot(con)


@pytest.mark.parametrize("value", ["2999-01-01", "bad", ""])
def test_daily_available_date_cannot_point_to_the_future(value):
    assert not strategy._same_daily_source({"available_date": value}, "SPY", "1601010100000000000")
