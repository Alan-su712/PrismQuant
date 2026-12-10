"""SEC 8-K 文本解析单元测试。"""

from __future__ import annotations

from quant_system.altdata.sec_8k_reader import parse_deepseek_8k_json, strip_html_text


def test_sec_8k_html_strip_and_json_parser() -> None:
    raw = "<html><head><style>.x{}</style></head><body><p>Item 2.02 &amp; Guidance raised 15%.</p></body></html>"
    assert strip_html_text(raw) == "Item 2.02 & Guidance raised 15%."

    parsed = parse_deepseek_8k_json('```json\n{"risk_light": "YELLOW", "guidance": "down", "summary_cn": "指引下调"}\n```')
    assert parsed == {"risk_light": "yellow", "guidance": "down", "summary_cn": "指引下调"}
    fallback = parse_deepseek_8k_json("not json")
    assert fallback["risk_light"] == "yellow"
