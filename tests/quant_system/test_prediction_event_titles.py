"""回读旧扫描时保留原题，按完整句型翻译期限与方向。"""

import pytest

from quant_system.prediction.superforecaster import refresh_scan_rows_zh


@pytest.mark.parametrize(("question", "expected"), [
    ("US strike on Cuba by December 31?", "美国会在12月31日前打击古巴吗？"),
    ("Will the Fed increase interest rates by 25 bps after the January 2027 meeting?", "美联储会在2027年1月会议后加息25个基点吗？"),
    ("Will there be no change in Fed interest rates after the January 2027 meeting?", "美联储会在2027年1月会议后维持利率不变吗？"),
    ("Will Bitcoin dip to $47,500 in December?", "比特币会在12月跌至$47,500吗？"),
    ("Will Bitcoin reach $52,000 December 21-27?", "比特币会在12月21日至27日触及$52,000吗？"),
    ("US x Iran effective ceasefire continues through January 8, 2027?", "美国与伊朗的实际停火会持续至2027年1月8日吗？"),
    ("Will Liverpool FC win on 2026-12-26?", "利物浦能在2026-12-26的比赛中获胜吗？"),
    ("Will Mayfield FC win on 2026-12-26?", "MayfieldFC能在2026-12-26的比赛中获胜吗？"),
])
def test_legacy_title_refresh(question, expected):
    row = {"question": question, "question_zh": "【预测合约】" + question,
           "summary_zh": "买 YES=事件成立", "category": "Cuba"}
    refresh_scan_rows_zh({"rows": [row]})
    assert row["question_zh"].replace(" ", "") == expected
    assert row["question"] == question
    assert "YES" not in row["summary_zh"] and "Cuba" not in row["summary_zh"]
