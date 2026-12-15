"""加密/传统资产映射执行池分轨、WS 热增量订阅不掉线、自适应杠杆与英文零残留专项测试。"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from quant_system.prism_core.alpha_x.crypto_runner import (
    _resolve_alpha_x_target_universe,
    compute_adaptive_isolated_leverage,
)
from quant_system.prism_core.realtime import ws_stream
from quant_system.runtime_config import UserRuntimeConfig, load_runtime_config, save_runtime_config


def test_ws_hot_subscribe_does_not_disconnect_active_feed() -> None:
    """切传统资产映射池时必须复用现有 WS 实例并热增量追加订阅，严禁 stop() 掐断连接。"""
    with ws_stream._FEED_LOCK:
        old = ws_stream._FEEDS.pop("binance", None)
    try:
        f1 = ws_stream.get_realtime_feed("binance", symbols=["BTCUSDT", "ETHUSDT"], auto_start=False)
        assert f1 is not None
        f1._connected = True  # 模拟在线长连接

        tradfi_syms = [
            "SOXSUSDT", "SOXLUSDT", "COINUSDT", "XAUUSDT", "TSLAUSDT",
            "MSTRUSDT", "AAPLUSDT", "SPYUSDT", "SNDKUSDT", "XAGUSDT",
            "NVDAUSDT", "AMZNUSDT", "METAUSDT", "GOOGLUSDT",
        ]
        f2 = ws_stream.get_realtime_feed("binance", symbols=tradfi_syms, auto_start=False)
        assert f2 is f1, "切观察池不应重建或掐断现有 WS 连接"
        assert f2._connected is True
        assert "TSLAUSDT" in f2.symbols
        assert "XAUUSDT" in f2.symbols
        assert "BTCUSDT" in f2.symbols
        assert len(f2.symbols) <= ws_stream.MAX_WS_SUB_SYMBOLS
        assert "TSLAUSDT" in f2._pending_sub_symbols

        msgs = f2._build_sub_messages(["TSLAUSDT", "XAUUSDT"])
        assert msgs and msgs[0]["method"] == "SUBSCRIBE"
        assert any("tslausdt@markPrice@1s" in p for p in msgs[0]["params"])
    finally:
        with ws_stream._FEED_LOCK:
            ws_stream._FEEDS.pop("binance", None)
            if old is not None:
                ws_stream._FEEDS["binance"] = old


def test_adaptive_isolated_leverage_scales_by_atr_conviction_and_risk_profile() -> None:
    """自适应杠杆应在高波插针时自动降杠杆，在低波高确信度时适度提效，并严守档位硬顶。"""
    # 高波动传统映射永续：压低杠杆防跳空插针
    lev_high_vol = compute_adaptive_isolated_leverage(
        base_recommended=5,
        atr_15m_pct=2.2,
        conviction=70.0,
        risk_profile="standard",
        is_tradfi_perp=True,
    )
    assert 2 <= lev_high_vol <= 3

    # 低波动高确信度标准档：可给到上限 5x
    lev_low_vol_std = compute_adaptive_isolated_leverage(
        base_recommended=4,
        atr_15m_pct=0.25,
        conviction=86.0,
        risk_profile="standard",
    )
    assert lev_low_vol_std == 5

    # 激进档低波动高确信度：受限于 10x（未开高杠杆沙盒）
    lev_agg = compute_adaptive_isolated_leverage(
        base_recommended=8,
        atr_15m_pct=0.25,
        conviction=88.0,
        risk_profile="micro_challenge",
        allow_high_leverage_sandbox=False,
    )
    assert 8 <= lev_agg <= 10

    # 开启高杠杆沙盒后自适应上限可达 30x（严格不超过 30x）
    lev_sandbox = compute_adaptive_isolated_leverage(
        base_recommended=18,
        atr_15m_pct=0.20,
        conviction=92.0,
        risk_profile="micro_challenge",
        allow_high_leverage_sandbox=True,
    )
    assert 20 <= lev_sandbox <= 30

    # 标准档即使开启高倍沙盒也严控稳健上限 <= 10x（高倍 15x~30x 仅限 micro_challenge 进取档）
    lev_sandbox_std = compute_adaptive_isolated_leverage(
        base_recommended=18,
        atr_15m_pct=0.22,
        conviction=90.0,
        risk_profile="standard",
        allow_high_leverage_sandbox=True,
    )
    assert lev_sandbox_std == 10

    # 传统映射美股即便开启高倍沙盒也严控上限（<=10x，高波<=5x）
    lev_tf_cap = compute_adaptive_isolated_leverage(
        base_recommended=18,
        atr_15m_pct=0.25,
        conviction=90.0,
        risk_profile="micro_challenge",
        allow_high_leverage_sandbox=True,
        is_tradfi_perp=True,
    )
    assert lev_tf_cap <= 10


def test_alpha_x_trade_scope_config_persistence_and_universe_routing(tmp_path: Path) -> None:
    """crypto_trade_scope 与 crypto_leverage_mode 持久化并精准路由仅加密 / 仅传统映射 / 联合池。"""
    cfg_p = tmp_path / "user_config.json"
    cfg = UserRuntimeConfig(crypto_trade_scope="tradfi_perps", crypto_leverage_mode="auto")
    save_runtime_config(cfg, cfg_p)
    reloaded = load_runtime_config(cfg_p)
    assert reloaded.crypto_trade_scope == "tradfi_perps"
    assert reloaded.crypto_leverage_mode == "auto"

    meta = {
        "BTCUSDT": {"underlying_type": "CRYPTO"},
        "ETHUSDT": {"underlying_type": "CRYPTO"},
        "TSLAUSDT": {"underlying_type": "EQUITY"},
        "XAUUSDT": {"underlying_type": "COMMODITY"},
        "SPYUSDT": {"underlying_type": "EQUITY"},
    }
    syms_tf, scope_tf, tf_set = _resolve_alpha_x_target_universe(
        reloaded, prof="standard", meta_cache=meta, supports_tradfi_perps=True
    )
    assert scope_tf == "tradfi_perps"
    assert all(s in tf_set for s in syms_tf)
    assert "TSLAUSDT" in syms_tf

    syms_both, scope_both, _ = _resolve_alpha_x_target_universe(
        reloaded, prof="standard", meta_cache=meta, supports_tradfi_perps=True, trade_scope="both"
    )
    assert scope_both == "both"
    assert "BTCUSDT" in syms_both and "TSLAUSDT" in syms_both

    # 不支持 tradfi_perps 的交易所（如 Bybit/OKX）自动回退 crypto_major
    syms_fb, scope_fb, _ = _resolve_alpha_x_target_universe(
        reloaded, prof="standard", meta_cache=meta, supports_tradfi_perps=False
    )
    assert scope_fb == "crypto_major"
    assert "BTCUSDT" in syms_fb


def test_en_localize_backend_text_zero_cjk_on_audit_pred_and_crypto_strings() -> None:
    """实测 Node 运行 i18n.js 的 localizeBackendText，确保图 2/3/4 与 5 重门禁英文模式下零汉字残留。"""
    root = Path(__file__).resolve().parents[2]
    html = (root / "quant_system" / "dashboard" / "index.html").read_text(encoding="utf-8")
    assert 'id="btnPartTradfiPerp"' not in html, "顶栏不应再残留重复的传统资产映射按钮"
    assert 'data-lev="auto"' in html, "杠杆条应包含自适应选项"
    assert 'id="cryptoScopeBar"' in html, "应包含清晰的执行池切换条"

    script_src = (root / "quant_system" / "dashboard" / "i18n.js").read_text(encoding="utf-8")
    m_fn = re.search(r"(?s)(function localizeBackendText\(raw\) \{.*?\n\})\nconst RING_PALETTE", script_src)
    assert m_fn is not None

    probe = (
        "let _curLang = 'en';\n"
        "function toZhTW(s) { return s; }\n"
        + m_fn.group(1)
        + r"""
const samples = [
  '100x 杠杆单次双边手续费即占本金 10.00% 且反向 0.55% 毛刺即强制爆仓（模拟破产率 100.0%）；3x 逐仓 + 服务端 STOP_MARKET 定容止损兼具高资金效率与 0 破产存活优势。',
  '盯盘正常 · 扫描 16 场 5m/15m 盘口（CLOB L2: 12）· 持仓 4/4 · Brier风控 1.00×',
  '实盘门禁锁定中（已通过 2/5 项，当前安全运行于模拟盘 + EIP-712 演练预览模式）',
  '样本外到期校准满 100 笔',
  '4 / 100 笔',
  '>= 100 笔标准到期结算',
  'Brier 0.1715 vs 市场 0.2104 · 已实现 $+100.10',
  '$10.00 / 笔 · Post-Only Maker',
  '多头清算(OI-2.8%) · 空头回补 · 震荡换手',
  '空头回补(OI-1.4%) · 费率+0.0098%(+10.8%/年) · CVD量比 1.18 · 1hRSI 54 · ATR 0.85%',
  'Polymarket CLOB L2 暂不可达 · 真度铁闸已暂停自动开仓（已拦 0 笔滞后 Gamma 快照 · 持仓 2/4）',
  '本轮动作：建仓 1 · 提前平仓 1 · 到期结算 2',
  '完备集全包买 YES',
];
const cjkRe = /[\u4e00-\u9fff]/;
for (const s of samples) {
  const out = localizeBackendText(s);
  if (cjkRe.test(out)) {
    console.error('CJK_LEAK:', s, '=>', out);
    process.exit(2);
  }
}
if (!localizeBackendText('$10.00 / 笔 · Post-Only Maker').includes('$10.00 / bet')) {
  console.error('BAD_DOLLAR_CAPTURE:', localizeBackendText('$10.00 / 笔 · Post-Only Maker'));
  process.exit(3);
}
console.log('ALL_EN_LOCALIZE_OK:', samples.length);
"""
    )
    res = subprocess.run(["node"], input=probe, capture_output=True, text=True, encoding="utf-8", check=False)
    assert res.returncode == 0, f"Node EN localize check failed:\nSTDOUT:{res.stdout}\nSTDERR:{res.stderr}"
    assert "ALL_EN_LOCALIZE_OK: 13" in res.stdout


def test_precision_micro_snipe_30x_40x_corridor_and_bybit_okx_parity(tmp_path: Path) -> None:
    """验证 PRECISION_MICRO_SNIPE 体制、30x/40x 紧致止损走廊 + 0.95R 保本、Bybit/OKX 40x 锁及 1m 现货容灾。"""
    from quant_system.prediction.crypto_short_pricer import fetch_binance_1m_klines
    from quant_system.prism_core.alpha_x.execution_fsm import ConvexityExecutionFSM
    from quant_system.prism_core.alpha_x.feature_bus import MultiTimeframeFeatures
    from quant_system.prism_core.alpha_x.regime_router import AlphaXSignal, route_regime_signal
    from quant_system.venues.perps.bybit_perp import BybitOmniAdapter
    from quant_system.venues.perps.okx_perp import OKXOmniAdapter

    # 1) 体制 0 PRECISION_MICRO_SNIPE：极窄点差 + 低波动紧挤压 + 多周期强共振
    feat = MultiTimeframeFeatures(
        symbol="BTCUSDT",
        venue_id="binance",
        mark_price=100_000.0,
        min_notional_usd=5.0,
        trend_4h_bias=0.35,
        trend_1h_bias=0.28,
        ker_15m=0.45,
        atr_15m_pct=0.38,
        atr_1h_pct=0.75,
        squeeze_ratio=0.82,
        breakout_z_15m=0.55,
        rsi6_15m=58.0,
        wick_lower_atr=0.2,
        wick_upper_atr=0.2,
        funding_rate_pct=0.01,
        annualized_funding_pct=10.95,
        oi_change_pct=2.4,
        taker_cvd_ratio=1.24,
        l2_imbalance=0.25,
        l2_spread_bps=3.2,
        volume_24h_usd=5_000_000_000.0,
    )
    sig = route_regime_signal(feat, risk_profile="micro_challenge")
    assert sig.regime == "PRECISION_MICRO_SNIPE"
    assert sig.action == "LONG"
    assert 0.48 <= sig.stop_dist_pct <= 0.82
    assert sig.recommended_leverage >= 18

    # 2) FSM 30x 高倍紧致止损走廊（40x 已被 30x 硬上限拒绝）：即便输入宽止损 2.0%，也自动收窄至安全走廊并保持 30x 杠杆 + 单笔净值风险 <= 1.5%
    wide_sig = AlphaXSignal(
        symbol="BTCUSDT",
        venue_id="binance",
        regime="SQUEEZE_BREAKOUT",
        action="LONG",
        conviction=90.0,
        expected_rr=3.0,
        entry_price=100_000.0,
        maker_limit_price=100_000.0,
        stop_price=98_000.0,  # 2.0% 宽止损
        take_profit_price=106_000.0,
        stop_dist_pct=2.0,
        recommended_leverage=30,
        rationale="wide stop corridor test",
    )
    fsm = ConvexityExecutionFSM(
        venue_id="binance",
        state_path=tmp_path / "ax_30x.json",
        initial_capital_usd=10_000.0,
        breakeven_r=1.2,
    )
    rejected_40 = fsm.try_open_from_signal(
        wide_sig,
        leverage_override=40,
        max_risk_pct=1.5,
        allow_high_leverage_sandbox=True,
    )
    assert rejected_40["ok"] is False
    opened = fsm.try_open_from_signal(
        wide_sig,
        leverage_override=30,
        max_risk_pct=1.5,
        allow_high_leverage_sandbox=True,
    )
    assert opened["ok"] is True
    pos = opened["position"]
    assert pos["leverage"] == 30
    entry = float(pos["entry_price"])
    stop = float(pos["server_stop_price"])
    liq = float(pos["liquidation_price"])
    stop_dist = (entry - stop) / entry * 100.0
    liq_dist = (entry - liq) / entry * 100.0
    assert liq_dist / stop_dist >= 2.2
    assert abs(entry - stop) * float(pos["quantity"]) <= 155.0  # <= 1.55% of $10,000

    # >=25x 仓位在 0.96R（尚未达到默认 1.2R）即自动前置推保本
    r_unit = float(pos["r_unit_price"])
    evs = fsm.update_positions({"BTCUSDT": entry + r_unit * 0.96}, {"BTCUSDT": 0.4})
    assert any(e.get("event") == "BREAKEVEN_ARMED" for e in evs)
    assert float(fsm.state["positions"]["BTCUSDT"]["server_stop_price"]) > entry

    # 3) Bybit & OKX 适配器均允许至交易所合规 125x 且拦截超限 150x
    def _mock_bybit(_m: str, url: str, _h: dict, _b: bytes | None, _t: float):
        if "switch-isolated" in url or "set-leverage" in url:
            return {"retCode": 0, "retMsg": "OK", "result": {}}
        return {"retCode": 0, "result": {}}

    bybit = BybitOmniAdapter(api_key="k", api_secret="s", transport=_mock_bybit)
    assert bybit.ensure_isolated_and_leverage("BTCUSDT", 40)["leverage"] == 40
    assert bybit.ensure_isolated_and_leverage("BTCUSDT", 50)["leverage"] == 50
    try:
        bybit.ensure_isolated_and_leverage("BTCUSDT", 150)
        assert False, "bybit must reject 150x"
    except Exception as err:
        assert "125x" in str(err)

    def _mock_okx(_m: str, url: str, _h: dict, _b: bytes | None, _t: float):
        return {"code": "0", "msg": "", "data": [{"lever": "40"}]}

    okx = OKXOmniAdapter(api_key="k", api_secret="s", passphrase="p", transport=_mock_okx)
    assert okx.ensure_isolated_and_leverage("BTCUSDT", 40)["leverage"] == 40
    assert okx.ensure_isolated_and_leverage("BTCUSDT", 50)["leverage"] == 50
    try:
        okx.ensure_isolated_and_leverage("BTCUSDT", 150)
        assert False, "okx must reject 150x"
    except Exception as err:
        assert "125x" in str(err)

    # 4) 1m 现货 K 线多源容灾：币安失败 -> Bybit V5 现货成功；若 Bybit 也失败 -> OKX V5 现货成功
    def _mock_bybit_only(_m: str, url: str, _h: dict, _b: bytes | None, _t: float):
        if "binance.com" in url:
            raise RuntimeError("binance down")
        if "api.bybit.com" in url:
            return {
                "retCode": 0,
                "result": {
                    "list": [
                        ["1700000120000", "95010", "95020", "95005", "95015", "12.5"],
                        ["1700000060000", "95000", "95012", "94995", "95010", "10.0"],
                    ]
                },
            }
        raise RuntimeError("unexpected")

    bars_b = fetch_binance_1m_klines("BTCUSDT", limit=2, transport=_mock_bybit_only)
    assert len(bars_b) == 2 and bars_b[0]["open_ms"] < bars_b[1]["open_ms"] and bars_b[-1]["close"] == 95015.0

    def _mock_okx_only(_m: str, url: str, _h: dict, _b: bytes | None, _t: float):
        if "okx.com" in url:
            return {
                "code": "0",
                "data": [
                    ["1700000120000", "95110", "95125", "95100", "95120", "8.0"],
                    ["1700000060000", "95100", "95115", "95095", "95110", "7.0"],
                ],
            }
        raise RuntimeError("primary down")

    bars_o = fetch_binance_1m_klines("BTCUSDT", limit=2, transport=_mock_okx_only)
    assert len(bars_o) == 2 and bars_o[0]["open_ms"] < bars_o[1]["open_ms"] and bars_o[-1]["close"] == 95120.0
