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

    # 开启高杠杆沙盒亦绝不超过 20x 硬顶
    lev_sandbox = compute_adaptive_isolated_leverage(
        base_recommended=18,
        atr_15m_pct=0.20,
        conviction=92.0,
        risk_profile="micro_challenge",
        allow_high_leverage_sandbox=True,
    )
    assert lev_sandbox <= 15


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
    res = subprocess.run(["node", "-e", probe], capture_output=True, text=True, encoding="utf-8", check=False)
    assert res.returncode == 0, f"Node EN localize check failed:\nSTDOUT:{res.stdout}\nSTDERR:{res.stderr}"
    assert "ALL_EN_LOCALIZE_OK: 13" in res.stdout
