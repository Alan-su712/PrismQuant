"""期权链截面统一按美东股票交易日和实际收到行情的时间判定。"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

import pandas as pd

from quant_system.calendar import session_bounds, to_et
from quant_system.research_os.availability import capture_key, day_start, iso_day, snapshot_available_ts

CLOSE_WINDOW = timedelta(minutes=15)
MAX_AGE_MS = 300_000


def close_window(stamp: datetime) -> bool:
    """半日市随股票市场提前。只取收盘前最后十五分钟的报价。"""
    et = to_et(stamp)
    bounds = session_bounds(et.date())
    return bool(bounds and bounds[1] - CLOSE_WINDOW <= et < bounds[1])


def quote_milliseconds(node: dict) -> float:
    """只采信整数毫秒。双时钟冲突和精度超限都不能靠浮点转换消除。"""
    if "putCall" in node and "quoteTimeInLong" not in node:
        return math.nan
    try:
        values = {Decimal(str(node[k])) for k in ("quoteTime", "quoteTimeInLong") if k in node}
        if len(values) == 1:
            value = values.pop()
            if value.is_finite() and 10**12 <= value < 10**13 and value == int(value):
                return float(value)
    except (InvalidOperation, TypeError):
        pass
    return math.nan


def _seconds(raw) -> Decimal:
    """和入库时间兼容，比较原始时刻时保留亚秒精度。"""
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        key = capture_key(raw)
        if not key:
            raise ValueError("时间格式无效") from None
        whole, _, fraction = key[:-1].partition(".")
        seconds = int(datetime.fromisoformat(whole + "+00:00").timestamp())
        return Decimal(f"{seconds}.{fraction or '0'}")
    if not value.is_finite() or not 0 < value < 10**20:
        raise ValueError("时间越界")
    for unit in (10**9, 10**6, 1000):
        if value >= 10**9 * unit:
            return value / unit
    return value


def observation_key(frame: pd.DataFrame) -> str:
    """同一可用秒内按最后实际收到或发布的时刻排序，不按发送时刻抢先。"""
    latest = max(_seconds(t) for k in ("captured_utc", "received_ts", "available_ts")
                 if k in frame for t in frame[k].unique())
    return _order_key(latest)


def _order_key(latest: Decimal) -> str:
    seconds, _, fraction = format(latest, "f").partition(".")
    whole = datetime.fromtimestamp(int(seconds), timezone.utc).replace(tzinfo=None).isoformat()
    return whole + ("." + fraction.rstrip("0")).rstrip(".")


def receipt_order(row: dict) -> str:
    """保留已确认的较晚时钟，独立回执不能将原时间往前改。"""
    observed = row["opra_proof"].get("observed")
    timestamp = _seconds(observed + "Z" if observed is not None else row["captured_utc"])
    if "received_ts" in row:
        timestamp = max(timestamp, _seconds(row["received_ts"]))
    if row.get("available_ts") is not None:
        release = row["available_ts"]
        # 整数可见秒是入库时向上取整的界限。精确的原始时标不能被它掩盖。
        if type(release) is not int or release != math.ceil(timestamp):
            timestamp = max(timestamp, _seconds(release))
    return _order_key(timestamp)


def is_realtime_quote(captured_utc: str, *nodes: dict) -> bool:
    """上游若明示延迟，或发布与接收凭据晚于本机取得响应，禁止认证。"""
    try:
        for node in nodes:
            if node.get("delayed", False) is not False or node.get("isDelayed", False) is not False:
                return False
            if "putCall" in node:
                for side in ("bid", "ask"):
                    if side + "Size" in node:
                        size = Decimal(str(node[side + "Size"]))
                        if not size.is_finite() or size <= 0 or size != size.to_integral_value():
                            return False
                    if side + "Price" in node and Decimal(str(node[side + "Price"])) != Decimal(str(node.get(side))):
                        return False
            if "received_ts" in node:
                received = _seconds(node["received_ts"])
                if received > _seconds(captured_utc):
                    return False
                for item in nodes:
                    if "quoteTime" in item or "quoteTimeInLong" in item:
                        if not quote_milliseconds(item) <= received * 1000:
                            return False
            if "available_ts" in node and _seconds(node["available_ts"]) > _seconds(captured_utc):
                return False
            if "available_date" in node:
                day = iso_day(node["available_date"])
                if not day or day_start(day) > _seconds(captured_utc):
                    return False
        return True
    except (InvalidOperation, ValueError, OverflowError, OSError):
        return False


def _window_ms(stamp: datetime, captured_utc: str, available: int, receipts, observed=None) -> tuple[int, int]:
    close = session_bounds(to_et(stamp).date())[1]
    start = int((close - CLOSE_WINDOW).timestamp())
    # 独立接收时间也须在收盘前。向上取整的可见秒可以等于收盘秒。
    captured = _seconds(captured_utc)
    end = int(captured * 1000)
    for raw in receipts:
        actual = _seconds(raw)
        if not start <= actual < int(close.timestamp()):
            return 1, 0
        end = min(end, int(actual * 1000))
    last = max(captured, observed if observed is not None else captured)
    if available > math.ceil(last):
        last = Decimal(available)
    if last >= int(close.timestamp()):
        return 1, 0
    return max(start * 1000, math.ceil(last * 1000) - MAX_AGE_MS), end


def gamma_regime_for(net: float) -> str:
    if net >= 1.0:
        return "POSITIVE_GAMMA"
    return "NEGATIVE_GAMMA" if net <= -1.0 else "TRANSITION_ZONE"


def complete_surface(frame: pd.DataFrame) -> bool:
    """两个期限都要有接近平值的双向合约。偏度的两腿要到期日相同且接近目标。"""
    if frame.empty or frame["spot_quote_ms"].nunique() != 1:
        return False
    for target, lower, upper in ((30, 20, 45), (90, 60, 140)):
        group = frame[frame["dte"].between(lower, upper)]
        if group.empty:
            return False
        dte = group.iloc[(group["dte"] - target).abs().argmin()]["dte"]
        group = group[group["dte"] == dte]
        for side in ("PUT", "CALL"):
            leg = group[group["put_call"] == side]
            if not (leg["strike"] / leg["underlying_price"]).between(0.95, 1.05).any():
                return False
            if target == 30 and not leg["delta"].abs().between(0.20, 0.30).any():
                return False
    return True


def valid_quotes(frame: pd.DataFrame) -> pd.DataFrame:
    """同合约多条时不凭输入顺序挑选。无买盘的合约不作为可成交双边报价。"""
    if frame.empty:
        return frame
    bid, ask = frame["bid"], frame["ask"]
    good = (bid > 0) & (bid <= ask) & (ask < float("inf"))
    good &= frame["strike"].between(0, float("inf"), inclusive="neither")
    good &= frame["underlying_price"].between(0, float("inf"), inclusive="neither")
    codes = frame["contract_symbol"].astype("string").str.replace(" ", "", regex=False)
    good &= codes.notna() & codes.ne("") & ~codes.duplicated(keep=False)
    return frame.loc[good].reset_index(drop=True)


def research_rows(frame: pd.DataFrame, symbol: str, captured: datetime, available: int) -> pd.DataFrame:
    """只允许可核对身份、行情时刻和来源的标准合约进入日频样本。"""
    numeric = {"quote_ms", "spot_quote_ms", "open_interest", "volume", "iv", "gamma", "delta",
               "dte", "bid", "ask", "strike", "underlying_price"}
    if (frame.empty or not close_window(captured) or not {"captured_utc", "realtime", "standard"}.issubset(frame)
            or any(k not in frame or frame[k].dtype.kind not in "iuf" for k in numeric)):
        return frame.iloc[:0]
    receipts = frame["received_ts"].unique() if "received_ts" in frame else ()
    observed = _seconds(observation_key(frame) + "Z")
    start, end = _window_ms(captured, frame["captured_utc"].iloc[0], available, receipts, observed)
    good = frame["realtime"].map(lambda x: x is True) & frame["standard"].map(lambda x: x is True)
    for field in ("delayed", "isDelayed"):
        if field in frame:
            good &= frame[field].map(lambda x: x is False)
    for col in ("quote_ms", "spot_quote_ms"):
        stamps = frame[col]
        good &= stamps.between(start, end) & (stamps % 1 == 0)
    for col in ("open_interest", "volume"):
        good &= (frame[col] >= 0) & (frame[col] % 1 == 0)
    good &= frame["iv"].between(0.01, 5) & frame["gamma"].between(0, float("inf"), inclusive="left")
    good &= frame["delta"].between(-1, 1) & frame["dte"].gt(0)
    good &= ((frame["put_call"] == "CALL") & (frame["delta"] > 0)) | (
        (frame["put_call"] == "PUT") & (frame["delta"] < 0)
    )
    day = to_et(captured).date()

    def matches(row):
        try:
            expiry = datetime.strptime(row.expiration, "%Y-%m-%d").date()
            expected = f"{symbol}{expiry:%y%m%d}{row.put_call[0]}{round(row.strike * 1000):08d}"
            return ((expiry - day).days == row.dte and round(row.strike, 3) == row.strike
                    and row.contract_symbol.replace(" ", "") == expected)
        except (ValueError, TypeError, OverflowError, AttributeError):
            return False

    clean = frame.loc[good]
    selected = clean.loc[[matches(row) for row in clean.itertuples()]]
    return selected.sort_values(["dte", "strike", "put_call"]).reset_index(drop=True)


def eligible_snapshot(row: dict | None, symbol: str, day: str, now: datetime) -> bool:
    """文件和数据库共用一套准入条件。缺失字段和旧摘要均不能补签。"""
    if not isinstance(row, dict) or row.get("symbol") != symbol or row.get("as_of_date") != day:
        return False
    if row.get("data_source") not in {"schwab_opra_live", "schwab_opra_parquet_backfill"}:
        return False
    if row.get("delayed", False) is not False or row.get("isDelayed", False) is not False:
        return False
    proof = row.get("opra_proof")
    if (not isinstance(proof, dict) or type(proof.get("version")) is not int
            or proof["version"] != 1 or proof.get("realtime") is not True):
        return False
    try:
        available = snapshot_available_ts(row)
        stamp = datetime.fromisoformat(row["captured_utc"].replace("Z", "+00:00"))
        if not available or stamp > now or available > now.timestamp() or not close_window(stamp):
            return False
        observed = None
        if "observed" in proof or "received_ts" in row or row.get("available_ts") is not None:
            observed = _seconds(receipt_order(row) + "Z")
            if observed < _seconds(row["captured_utc"]) or math.ceil(observed) != available:
                return False
        et = to_et(stamp)
        if et.date().isoformat() != day or available > session_bounds(et.date())[1].timestamp():
            return False
        quotes = [proof[k] for k in ("min_quote_ms", "max_quote_ms", "spot_quote_ms")]
        receipts = [row["received_ts"]] if "received_ts" in row else []
        start, end = _window_ms(stamp, row["captured_utc"], available, receipts, observed)
        if quotes[0] > quotes[1] or not all(type(x) is int and start <= x <= end for x in quotes):
            return False
        if (type(proof["contracts"]) is not int or type(row.get("n_contracts")) is not int
                or proof["contracts"] != row["n_contracts"] or row["n_contracts"] < 4):
            return False
        tail = row.get("left_tail_prob")
        if type(tail) not in (int, float) or not 0 <= tail <= 1:
            return False
        fields = ("spot", "iv_30d", "iv_90d", "term_ratio_30_90", "skew_25d", "total_net_gex_m")
        if not all(type(row[k]) in (int, float) and math.isfinite(row[k]) for k in fields):
            return False
        if not (0.01 <= row["iv_30d"] <= 5 and 0.01 <= row["iv_90d"] <= 5 and abs(row["skew_25d"]) <= 4.99):
            return False
        return row["spot"] > 0 and math.isclose(
            row["term_ratio_30_90"], row["iv_30d"] / row["iv_90d"], rel_tol=1e-5,
        )
    except (ValueError, TypeError, KeyError, OverflowError, AttributeError):
        return False
