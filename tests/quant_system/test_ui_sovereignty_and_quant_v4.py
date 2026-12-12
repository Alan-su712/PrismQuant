"""Apple 极简 UI 零 Emoji 守卫、开源自主放权契约、零未来函数定价与防 Off-By-One 结算回归测试。"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from quant_system.prediction.crypto_short_pricer import (
    _resolve_crypto_window_outcome,
    apply_online_bayesian_calibration,
    compute_student_t_jump_up_probability,
)
from quant_system.prediction.superforecaster import binary_fractional_kelly
from quant_system.runtime_config import UserRuntimeConfig

DASHBOARD_DIR = Path(__file__).resolve().parents[2] / "quant_system" / "dashboard"


def test_dashboard_zero_emoji_and_fixed_scroll_ledger() -> None:
    """全站看板 HTML/JS/CSS 必须保持 Apple 极简扁平风格（零彩色 Emoji），且已结算账本固定高度可滚动。"""
    emoji_pat = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")
    for fname in ("index.html", "app_core.js", "styles.css"):
        txt = (DASHBOARD_DIR / fname).read_text(encoding="utf-8")
        assert not emoji_pat.findall(txt), f"Unexpected emoji/symbol found in {fname}: {emoji_pat.findall(txt)}"

    panels_txt = (DASHBOARD_DIR / "app_panels.js").read_text(encoding="utf-8")
    # app_panels.js 仅允许正则表达式内剥离历史旧数据的 ⚡，界面渲染本身不允许残留彩色 Emoji
    stripped = re.sub(r"replace\([^)]*\)", "", panels_txt)
    assert not emoji_pat.findall(stripped), f"Unexpected emoji in app_panels.js: {emoji_pat.findall(stripped)}"

    css_txt = (DASHBOARD_DIR / "styles.css").read_text(encoding="utf-8")
    assert ".pred-ledger-scroll" in css_txt
    assert "max-height: 410px" in css_txt
    assert "position: sticky" in css_txt
    assert ".apple-gate-list" in css_txt
    assert ".apple-dot" in css_txt


def test_open_source_sovereignty_custom_caps_and_kelly() -> None:
    """用户可自由配置单笔下注、凯利比例与资金上限，逐仓高倍杠杆硬顶安全收紧至 30x。"""
    cfg = UserRuntimeConfig.from_dict({
        "live_tradfi_capital_cap_usd": 250_000.0,
        "futures_live_capital_cap_usd": 120_000.0,
        "futures_allow_high_leverage_sandbox": True,
        "futures_leverage": 75,
        "futures_max_risk_per_trade_pct": 8.0,
        "prediction_max_stake_usd": 500.0,
        "prediction_kelly_fraction": 0.85,
    })
    assert cfg.live_tradfi_capital_cap_usd == 250_000.0
    assert cfg.futures_live_capital_cap_usd == 120_000.0
    assert cfg.futures_leverage == 30
    assert cfg.futures_max_risk_per_trade_pct == 8.0
    assert cfg.prediction_max_stake_usd == 500.0
    assert cfg.prediction_kelly_fraction == 0.85


def test_resolve_crypto_window_outcome_no_next_minute_off_by_one() -> None:
    """严格防止 65000ms 宽容匹配把下一窗口第一根 1m K 线误当作本窗口收盘价（真实现场 Bug 回归）。"""
    start_dt = datetime(2026, 12, 1, 17, 40, 0, tzinfo=timezone.utc)
    end_dt = datetime(2026, 12, 1, 17, 45, 0, tzinfo=timezone.utc)
    s_ms = int(start_dt.timestamp() * 1000)

    def _mock_tx(_m: str, url: str, _h: dict, _b: bytes | None, _t: float) -> bytes:
        # 即使上游返回了 17:45 跌破开盘价的下一分钟 K 线，也必须精准使用 17:44 收盘价 (0.9564 > 0.9558 => True)
        bars = [
            [s_ms + 0 * 60_000, "0.9558", "0.9564", "0.9557", "0.9563", "100", s_ms + 59_999],
            [s_ms + 1 * 60_000, "0.9563", "0.9568", "0.9562", "0.9567", "100", s_ms + 119_999],
            [s_ms + 2 * 60_000, "0.9568", "0.9570", "0.9567", "0.9569", "100", s_ms + 179_999],
            [s_ms + 3 * 60_000, "0.9569", "0.9570", "0.9568", "0.9569", "100", s_ms + 239_999],
            [s_ms + 4 * 60_000, "0.9569", "0.9570", "0.9563", "0.9564", "100", s_ms + 299_999],
            # 故意混入下一分钟（17:45）大跌的 K 线，验证旧版 65000ms bug 永不再犯
            [s_ms + 5 * 60_000, "0.9565", "0.9565", "0.9550", "0.9552", "100", s_ms + 359_999],
        ]
        return json.dumps(bars).encode("utf-8")

    res = _resolve_crypto_window_outcome("XRPUSDT", start_dt, end_dt, transport=_mock_tx)
    assert res is not None
    open_px, close_px, up_won = res
    assert open_px == 0.9558
    assert close_px == 0.9564
    assert up_won is True


def test_quant_v4_zero_momentum_double_count_and_odds_damped_kelly() -> None:
    """验证 window_started=True 时不双重计入 ret_3m、逆向选择收缩生效、且高价赔率凯利自动降仓。"""
    p_low_ret3m = compute_student_t_jump_up_probability(
        spot_price=100.2,
        window_open_price=100.0,
        seconds_remaining=150,
        sigma_1m=0.0015,
        ret_3m=0.0,
        cvd_ratio=1.1,
        window_started=True,
    )
    p_high_ret3m = compute_student_t_jump_up_probability(
        spot_price=100.2,
        window_open_price=100.0,
        seconds_remaining=150,
        sigma_1m=0.0015,
        ret_3m=0.02,  # 极大 3m 历史动量不应被再次叠加到已发生的 ln(S_t/S_0) 上
        cvd_ratio=1.1,
        window_started=True,
    )
    assert abs(p_low_ret3m["prob_up"] - p_high_ret3m["prob_up"]) < 1e-6

    # 极端逆向分歧自动向市场共识锚定收缩（防毒流）
    p_shrunk = apply_online_bayesian_calibration(0.92, 0.55, temperature=1.05, pool_weight=0.72)
    assert 0.72 < p_shrunk < 0.85

    # 同等 +6% Edge 下，旧标准二元凯利在 m=0.82 会暴涨至 0.0833 (2.5x)，新版赔率阻尼必须削减 >35%
    f_mid = binary_fractional_kelly(calibrated_prob=0.61, market_price=0.55, kelly_fraction=0.25, max_event_cap=0.10)
    f_high = binary_fractional_kelly(calibrated_prob=0.88, market_price=0.82, kelly_fraction=0.25, max_event_cap=0.10)
    raw_std_kelly_high = ((0.88 - 0.82) / (1.0 - 0.82)) * 0.25
    assert f_mid > 0.0 and f_high > 0.0
    assert f_high < raw_std_kelly_high * 0.65
