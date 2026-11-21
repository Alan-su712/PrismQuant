"""Status codes fixed by the data-layer task. Do not add a code to make a year pass."""

OK = "OK"
SHARES_MISSING = "SHARES_MISSING"
MULTICLASS_PRICE_MISSING = "MULTICLASS_PRICE_MISSING"
STALE = "STALE"
CIK_GAP = "CIK_GAP"
UNRESOLVED = "UNRESOLVED"
MCAP_IMPLAUSIBLE = "MCAP_IMPLAUSIBLE"
SHARES_JUMP = "SHARES_JUMP"

# Priority for a single stock-month. First match wins.
# v2 adds SHARES_JUMP and MCAP_IMPLAUSIBLE. legacy and v1 do not emit them.
PRIORITY = (
    CIK_GAP,
    MULTICLASS_PRICE_MISSING,
    SHARES_MISSING,
    SHARES_JUMP,
    MCAP_IMPLAUSIBLE,
    STALE,
    OK,
)

COVERAGE_FAIL_TEXT = (
    "数据层不合格：后续使用市值类因子的策略暂不得使用该年份数据，需先解决"
)
OK_RATIO_FLOOR = 0.95


def year_disqualified(ok_ratio: float) -> bool:
    return ok_ratio < OK_RATIO_FLOOR
